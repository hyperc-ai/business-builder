from __future__ import annotations

import json
import math
import os
import pathlib
import re
import time
from typing import Any

from . import db, events

FILE = "research/OUTCOME_AUDIT.md"
MARKER = "<!-- hcb:outcome-audit — written by the app after every history profile; never edit it -->"
FILE_MAX = 200_000

SPLIT_MIN_DISTANCE = 0.5
ZERO_SHARE = 0.2
ZERO_MIN = 20
NO_WRITEOFF_MIN = 100
FIRST_DAY_FACT = 0.5
TEXT_RULE_MAX = 160
MIN_COMPARABLE = 30
FAILED_WINNERS_MIN = 10
FAILED_RECALL = 0.5
FAILED_SIGN = 0.75
FAILED_ERROR = 0.25
CHECK_STATUS = ("proven", "unproven", "failed")
BINS_MAX = 10_000
AUDIT_VERSION = 5
QTY_MIN_DEALS = 30
WINNERS_MIN = 100
WINNERS_SHARE = 0.005
WINNERS_FEW = 100
ONLY_SAID = 3
QTY_CAP_RE = re.compile(
    r"\b(?:one|single|1)[- ](?:sale|unit)s?\b|"
    r"\bcap(?:s|ped)?\b[^.;]{0,40}?\b(?:one|1(?![\d,.])|a single)\b[^.;]{0,20}?\b(?:units?|sales?|sold|items?|"
    r"cop(?:y|ies))\b|"
    r"\bat most (?:one|1(?![\d,.])|a single) (?:units?|sales?|items?|cop(?:y|ies))\b", re.IGNORECASE)

ITEMS = {"split": 3, "zero_fill": 2, "no_writeoffs": 13,
         "method_failed": 3, "own_contradicted": 3,
         "quantity_never_pays": 10, "few_winners": 11, "only_where": 2, "evidence_gap": 6,
         "ceiling_breach": 11, "sale_outlier": 2}
SERIOUS = ("split", "no_writeoffs", "method_failed", "own_contradicted")
ORDER = ("split", "no_writeoffs", "method_failed", "own_contradicted", "ceiling_breach", "sale_outlier",
         "quantity_never_pays", "few_winners", "evidence_gap", "only_where", "zero_fill")
CHECK_PREFIX = "audit_"
CEILING_MIN_ROWS = 20
CEILING_ROW_SHARE = 0.001
CEILING_WIN_SHARE = 0.10
OUTLIER_WIN_SHARE = 0.25

WRITEOFF_RE = re.compile(r"write[- ]?offs?|written[- ]?off|\bzero\b|(?<![\d.,])0(?:[.,]0+)?\s*%|\b100\s*%|"
                         r"\bno (?:residual |salvage |resale )?value|worthless|\bworth nothing|\bscrap|\bdiscard|"
                         r"\bdestroy|"
                         r"\bresidual(?:\s+value)?(?:\s*(?::|=)|\s+(?:of|is))?\s*(?:(?:[$€£]|usd|eur|gbp)\s*)?0+(?:[.,]0+)?\b"
                         r"(?!\s*(?:[.,]|[-–]|to)?\s*\d)",
                         re.IGNORECASE)
NO_WRITEOFF_RE = re.compile(r"\b(?:no|never|without|not)\s+(?:a\s+|be\s+|is\s+)?(?:write[- ]?offs?|written[- ]?off)",
                            re.IGNORECASE)
LIQUIDATION_RE = re.compile(r"\bliquidat\w*|\bdispos(?:e[sd]?|ing|als?)\b|\b(?:sold|sell|sells|selling)\s+"
                            r"(?:\w+\s+){0,2}?to\s+(?:(?:a|an|the|one)\s+)?(?:\w+\s+)?dealers?\b|"
                            r"\b(?:sold|sell|sells|selling)(?:\s+\w+)?[- ]off\b", re.IGNORECASE)
NO_LIQUIDATION_BEFORE_RE = re.compile(
    r"(?:\b(?:no|never|without|not|nor|cannot|unable\s+to|impossible\s+to|fail(?:s|ed|ing)?(?:\s+to)?)|n't|"
    r"\b(?:no|nobody|none|nothing)\s+(?:\w+\s+)?(?:will|would|can|could|is|are|may))\s+"
    r"(?:(?:a|an|any|the|be|been|being|ever|get|got|to|them|it|of)\s+){0,2}$", re.IGNORECASE)
NO_LIQUIDATION_AFTER_RE = re.compile(
    r"^\s+(?:(?:is|are|was|were|will|would|can|could|may|might|shall|should)\s+(?:be\s+)?)?"
    r"(?:not|never|impossible|unavailable|cannot|\w+n't)\b", re.IGNORECASE)
LIQUIDATION_VALUE_RE = re.compile(r"^\s+values?\b", re.IGNORECASE)
DISPOSAL_SALE_RE = re.compile(
    r"^(?:\s+(?!(?:at|to|for)\b)[\w'-]+){0,6}?\s+(?:at\s+(?:(?:[$€£]\s*)?[1-9]\d*(?:[.,]\d+)?\s*%|(?:a|an|the)?\s*"
    r"(?:best\s+)?(?:bid|price|market|cost)\b)|to\s+(?:(?:a|an|the|one)\s+)?(?:\w+\s+)?(?:dealers?|buyers?|"
    r"liquidators?|wholesalers?|jobbers?)\b|for\s+(?:[$€£]\s*)?[1-9]|(?:by|via|through)\s+(?:a\s+|an\s+)?"
    r"(?:sale|auction)\b)", re.IGNORECASE)
LIQUIDATION_OR_RE = re.compile(r"^\s*(?:of\s+)?,?\s*(?:or|nor)\s+$", re.IGNORECASE)
SALVAGE_NONE_RE = re.compile(r"^\s*(?:(?:[$€£]|usd|eur|gbp)\s*)?0+(?:[.,]0+)?\b(?!\s*(?:[.,]|[-–]|to)?\s*\d)|"
                             r"^\s*(?:zero|none|nothing|nil)\b", re.IGNORECASE)

WORDS = {
    "split": ("The outcomes change kind at menu {menu} (T {T}): before it {before}; from it on {after} — the evidence "
              "they rest on (their outcome class) differs by {distance} (total variation distance) over {mb} menus "
              "before and {ma} after. A history made of two kinds of evidence: P34 learns the change of labelling as "
              "a change of the market."),
    "split_evidence": ("The outcomes change kind at menu {menu} (T {T}): before it {before}; from it on {after} — the "
                       "evidence their exits rest on (the methods' exit evidence as the labels report declares it; "
                       "a deal's class stands in where no declaration describes it) differs by {distance} (total "
                       "variation distance) over {mb} menus before and {ma} after. A history made of two kinds of "
                       "evidence: P34 learns the change of labelling as a change of the market."),
    "split_declared": ("The outcomes change kind at menu {menu} (T {T}): before it {before}; from it on {after} — the "
                       "evidence they rest on (their outcome class) differs by {distance} (total variation distance) "
                       "over {mb} menus before and {ma} after. The labels report declares their exits rest on "
                       "{declared} (a {ddist} difference at this cut by its `exit_evidence`); by their outcome classes "
                       "in the tables they do not — a declaration never takes the split away: the member chooses what "
                       "P34 is sent. A history made of two kinds of evidence: P34 learns the change of labelling as a "
                       "change of the market."),
    "declared_both": "{grade} on both sides",
    "declared_sides": "{before} before it and {after} from it on",
    "zero_fill": ("{zero} labelled deals ({share} of them) have a profit of exactly 0 — a blank filled with 0 reads "
                  "to P34 as a deal that broke even."),
    "zero_fill_settled": ("{zero} labelled deals in the settled menus ({share} of them) have a profit of exactly 0 — a "
                          "blank filled with 0 reads to P34 as a deal that broke even.{late}"),
    "settled_apart": (" Settled menus only, by each menu's latest T (the app's count): {u} more labelled deals{part} "
                      "are in menus still unsettled{until} — sent, and not counted."),
    "settled_apart_part": {"few_winners": " ({n} of them win at their best quantity)",
                           "zero_fill": " ({n} of them at a profit of exactly 0)"},
    "whole_tail": (" (This counts every deal sent; by each menu's latest T — the app's count — {u} labelled deals "
                   "among them are in menus still unsettled{until}.)"),
    "whole_tail_pending": (" (This counts every deal sent, those of unsettled menus among them: how many is counted "
                           "with the next history profile.)"),
    "no_writeoffs": ("{due} None of the history's {deals} labelled deals is written off or partly sold — every one "
                     "sold in the Sales tape{amb} — though the business declares {rule}{robot_rule}. {labellers} "
                     "never say \"unsold\"{unsold}{stated}"),
    "no_writeoffs_unsold": ": either none has a branch that can, or \"always sells\" is an assumption to state.",
    "no_writeoffs_unsold_stated": ".",
    "no_writeoffs_due": ("{n} deal{s} past the latest exit declared ({at}) {have} no outcome: write off each that "
                         "found no buyer at our ask by then, also one that left the market below it, never one that "
                         "left at or above our ask. One whose days the data does not cover stays blank."),
    "no_writeoffs_stated": (" The labels report states that {methods} always sell{s} (`always_sells: true`){resting} — "
                            "the business's own write-off rule runs against that, so the member chooses what P34 is "
                            "sent."),
    "no_writeoffs_resting": ", resting on {whose} assumption{s} {list}",
    "no_writeoffs_whose": {"one": "its", "several": "their"},
    "no_writeoffs_more": "; and {n} more in the labels report's `assumptions`",
    "no_writeoffs_steer": "[the labels report states `always_sells: true` for {methods} — the member chooses] ",
    "no_writeoffs_rule_steer": ("[the robot changed {what} on {date}; the member has not set or applied it — judged on "
                                "the rule as it stood] "),
    "leans": {"flatters": "flatters the results", "hurts": "makes the results look worse",
              "unclear": "unclear which way it moves the results"},
    "no_writeoffs_by": {"method": "The methods that label them ({mix})",
                        "class": "The outcome classes they rest on ({mix})"},
    "no_writeoffs_amb": (" ({n} more on keys held in two menus or at two T, whose sales cannot be told apart, not "
                         "counted)"),
    "no_writeoffs_rule_robot": (" — as it stood before the robot changed {what} on {date}, which the member has not "
                                "set or applied since; the finding is judged on the rule as it stood"),
    "rule_keys": {"writeoff": "the write-off rule", "salvage_value": "the salvage value"},
    "rule_to": "{key} to “{text}”",
    "method_failed": ("The method {method} fails the app's cross-check: on {n} deals whose own outcome rests on better "
                      "evidence ({against}) {found}, {falses}, winner or not agrees on {sign} of the deals, and its return "
                      "on cost is off by {err} at the median — {why}. It labels {deals} of the history's labelled "
                      "deals; the deals with better evidence keep their own outcomes.{declared}{of}"),
    "failed_error_of": (" (The median error is a share of the deal's cost, or of the deal's own profit or loss where "
                        "that is larger.)"),
    "method_failed_declared": (" By the exit evidence the labels report declares ({grade} for it) it would be "
                               "{status} on {dn} deals; by the outcome classes in the tables it fails, as above — a "
                               "declaration never takes the finding away: the member chooses."),
    "declared_status": {"proven": "proven", "unproven": "unproven (too few deals with better evidence)",
                        "failed": "failed as well (with other numbers)"},
    "failed_found": "it finds {recall} of the real winners ({both} of {winners})",
    "failed_found_none": "none of them is a real winner",
    "failed_falses": "{false} of the winners it names are false",
    "failed_falses_none": "it names no winner among them",
    "failed_why": {"recall": "it finds fewer than {x} of the real winners",
                   "sign": "winner or not agrees on fewer than {x} of the deals",
                   "error": "its median error is past ±{x}"},
    "own_contradicted": ("Own trades contradict the method {method}: on {n} settled own trades whose deal it labels, "
                         "winner or not agrees on only {sign} ({agree} of {n}; fewer than {min} contradicts it) — "
                         "they realised {realized} in all where it says {labelled}, median realised ÷ labelled "
                         "{ratio}. It labels {deals} of the history's labelled deals."),
    "against": {"own_trade": "an own trade", "sale_record": "a sale record", "posted_price": "a posted price",
                "modelled": "a modelled outcome"},
    "against_or": " or ",
    "checks_unread": "the cross-check table {path} could not be read: {why}",
    "checks_cut": " — read up to {n} deal × method rows: the rest is not compared",
    "state_none": "Not measured yet: the app measures the outcomes with the next history profile.",
    "state_old": ("Not measured yet: the history is profiled again with the audit — after an update, one business at "
                  "a time."),
    "state_held": ("Not measured yet: this business is {status}, so its history is not profiled — the audit comes "
                   "with its first profile once it runs again."),
    "held_status": {"paused": "paused", "archived": "archived", "budget": "paused for its budget",
                    "resources": "held while the machine is out of resources"},
    "state_old_failed": ("Not measured yet: the latest history profile failed ({why}); the audit comes with the next "
                         "one that succeeds."),
    "state_failed": "The outcome audit could not be measured: {why}",
    "older": ("Measured on older tables: data/menus or data/sales changed since this audit — its findings are judged "
              "again with the next history profile (they are not today's: no pipeline check warns of them yet)."),
    "rule_writeoff": "a write-off (“{text}”)",
    "renamed_more": " and {n} more",
    "renamed_class": "no labelling method (label_method is gone: by class, {ids})",
    "rule_salvage": "a salvage value of nothing (“{text}”)",
    "no_tape": "no Sales tape — sold and written off are not measured",
    "tape_unread": "the Sales tape could not be matched ({why}) — sold and written off are not measured",
    "quantity_never_pays": ("Quantity never pays: {what}. {why}{methods}{assumed} This is right only if the market "
                            "never sells more of an offer than its smallest quantity; if it does, the outcomes "
                            "undercount the units sold."),
    "qty_why": ("P34's deeper analysis is expected to refuse the history (P34's `quantity_not_identified`; before "
                "P34's model change, `insufficient_historical_data`).{menus} It calibrates how much to order "
                "on the menus where ordering more would have earned more, and this history has none."),
    "qty_why_tape": ("P34 replays the outcomes from the Sales tape, which sells more than the smallest quantity of "
                     "{n} labelled deals, so its deeper analysis may still find menus where ordering more pays."
                     "{menus}"),
    "qty_methods": " These are the outcomes of {names}.",
    "qty_labels": ("every labelled deal earns most at its smallest quantity (or loses least there) — all {ladders} "
                   "labelled deals with two or more labelled quantities"),
    "qty_tape": ("the Sales tape never sells more of a deal than its smallest quantity ({sold} labelled deals with a "
                 "sale and a larger quantity; at most {units} sold of any one), and P34 replays the outcomes from the "
                 "tape, so a larger quantity only adds units nobody buys"),
    "qty_both": ("{labels}; and the Sales tape never sells more of a deal than its smallest quantity ({sold} labelled "
                 "deals with a sale and a larger quantity; at most {units} sold of any one)"),
    "qty_menus": " The history also has only {menus} menus; the deeper analysis needs {min} at the least.",
    "qty_assumed": " The labels report assumes {list}.",
    "names_more": " and {n} more",
    "few_winners": ("Opportunity is rare: {winners} of the history's {labelled} labelled deals ({share}) win at their "
                    "best quantity — under {limit}; {row} win at their largest. P34 learns which deals to buy from the "
                    "deals that won; {learn} "
                    "This is right only if the market pays this badly; if not, the outcomes count too few sales or too "
                    "many costs."),
    "few_winners_settled": ("Opportunity is rare: {winners} of the settled menus' {labelled} labelled deals ({share}) "
                            "win at their best quantity — under {limit}; {row} win at their largest. P34 learns which "
                            "deals to buy from the deals that won; {learn} "
                            "This is right only if the market pays this badly; if not, the outcomes count too few "
                            "sales or too many costs.{late}"),
    "few_winners_learn": {"few": "with this few winners it is expected to find almost nothing worth buying.",
                          "rare": "it has winners to learn from, but with wins this rare it is expected to find few "
                                  "deals worth buying."},
    "evidence_gap": ("Outcomes stop short of the history: {gap}. Ask each source of the outcome evidence for its "
                     "EARLIEST data — its start parameter at or before the history's first menu, paged by its "
                     "per-call cap, never its default window — and rebuild the Sales tape and the labels; a source "
                     "with nothing older: say so in the labels report's `unlabeled.reason`, with the request and "
                     "what came back."),
    "ceiling_breach": ("Labels above the exit's own ask: {rows} of {checked} labelled rows ({share}) earn more than "
                       "selling every unit at {ask_word} could — {win_share} of the history's winning-label profit"
                       "{methods}. Under a fixed ask no sale brings more than the ask, so a close-out, liquidation or "
                       "comparable-sale price above it is a labelling defect, not an outcome, and P34 learns profits no "
                       "trade of this business can make. Cap each label's proceeds at the ask (qty × (ask − unit_cost) "
                       "is the most a row can earn), rebuild the tables, and the next profile checks it again. Largest: "
                       "{examples}.{top}"),
    "ceiling_methods": " (by label_method: {mix})",
    "ceiling_ask": {"unit_price": "the row's own unit_price", "asking_price": "the route's asking_price {ask}"},
    "ceiling_example": "{key} (menu {menu}: qty {qty} at cost {cost}, ask {ask}, labelled {profit}, at most {ceil})",
    "plaus_top": " The top 1% of winning rows ({n}) carry {share} of the winning-label profit.",
    "sale_outlier": ("Implausible sales on the tape: {rows} of {checked} priced sales in data/{tape} are above "
                     "{mult}× their key's own unit_price (else {cmult}× its unit_cost) — {keys} key{s}{capped}. The "
                     "{labelled} labelled rows with one inside their window carry {win_share} of the history's "
                     "winning-label profit. A sale at {mult}× the item's own price is a data error far more often "
                     "than a deal: verify these rows at their source (the collector), drop the wrong ones, rebuild the "
                     "tables, and the next profile checks it again. Largest: {examples}."),
    "outlier_example": "{key} sold at {price} ({x}× its {by} {ref})",
    "outlier_capped": " (the first {n:,} matched to their windows)",
    "only_where": ("Outcomes only where {cond}: in the {menus} menus that hold deals with and without an outcome, "
                   "{how}{more}. P34 learns what a deal without an outcome would earn from the labelled deals like "
                   "it; when one column tells them apart completely it has no labelled deal like the unknown ones, and "
                   "what it predicts for them is extrapolation. This is right only if the market itself leaves exactly "
                   "those deals unobserved; a labeller that labels only part of the menu by a rule makes the same "
                   "pattern. When the deals left blank have outcomes that can be worked out from the same evidence, "
                   "label them — P34 fits a fully labelled history; leave blank only outcomes that are genuinely "
                   "unknown. Advanced Analytics (the Menus tab) compares the two groups on {col} (\"Deals with an "
                   "outcome against the others\")."),
    "only_cond": {"range": "{col} is {lab}", "known": "{col} is known", "blank": "{col} is blank"},
    "only_how": {"range": "each of the {nl} labelled deals has {col} {lab}, each of the {nb} others {blank}",
                 "known": "{col} is known for each of the {nl} labelled deals and for none of the {nb} others",
                 "blank": "{col} is blank for each of the {nl} labelled deals and known for each of the {nb} others"},
    "only_more": " ({n} more column{s} tell{v} them apart too: {names})",
    "only_range": {"one": "{lo}", "span": "from {lo} to {hi}"},
    "how": ("A DEAL is one key in one historical menu (T ≠ 0 or menu ≠ 0). Its outcome row is, among its rows "
            "with a finite profit, the most trusted class's (ours, observed, calculated, speculated, unstated), then "
            "the largest quantity — its quantity, profit, cost and `label_method` are the deal's. Its sales are the "
            "Sales rows of its key inside its window — from its decision T to the declared horizon (none declared: "
            "from its decision on) —, never more units than its largest quantity: the tape is the key's whole "
            "record, and rows outside a deal's window stay on it and never count for that deal. A key in several "
            "menus is a deal in each (P34's line items: each key and T its own), and a sale inside the windows of "
            "two of them counts for both. A labelled deal whose "
            "sales reach its quantity is sold, below it partly sold, with none written off (the P34 contract: a "
            "labelled deal without a Sales row replays as a write-off). "
            "Return on cost = profit ÷ (quantity × unit_cost). The split is the cut of the menus (by T, at least "
            "5 on each side) where the mix of outcome classes — the evidence: ours, observed, calculated, speculated, "
            "unstated — before and after differs most (total variation distance); the methods on each side are "
            "shown beside it, but a change of methods under one class is no split. \"No write-offs\" is judged over "
            "the whole history (one method may label the sales and another the write-offs), only while deals older "
            "than the declared latest exit have no outcome, more than 1% of those that have one (a history too young "
            "for a write-off, or one whose every offer sold, is no finding; none is judged before a latest exit is "
            "declared; the oldest menus, before the first with an outcome, are not counted), and never under a "
            "declared liquidation (it sells the leftovers); a method that declares `always_sells: true` (an "
            "assumption of the labels report naming it) does not take it away — the finding says the statement "
            "and the assumptions it rests on, since the business's own write-off rule runs against it. "
            "When the labels report declares the methods' exit evidence (own trade, sale record, posted price, "
            "modelled), the split is cut by it instead of the class, deal by deal: a declared method's deals of the "
            "class its report gives it take the declared grade, every other deal stands in by its own class (a "
            "method reworked under one id still splits) — while the audit keeps every menu of the history. A declaration "
            "only sharpens the split, never removes nor weakens it: when the classes split and the declared exit "
            "evidence would not, or would split less, the class split stays and says what the labels report declares. "
            "When the labels report names a cross-check table (what each other method says of a deal), each method "
            "is compared on the deals whose own outcome rests on better exit evidence than its own: winners found, "
            "false winners, winner or not agreeing, the median error of its return on cost — proven, unproven "
            "(too few such deals) or failed. "
            "Every settled own trade is compared with each method's answer for the same deal (its labelled row, else "
            "the cross-check table's): a method its own trades contradict — winner or not agreeing on fewer than "
            "half of at least 3 — is a serious finding. "
            "A deal's LABELLED QUANTITIES are the quantities of its rows with a finite profit; its BEST quantity is "
            "the one with the highest profit (on a tie, the smallest), and it is a winner at its best quantity when "
            "that profit is above 0. \"Quantity never pays\" counts the labelled deals with two or more labelled "
            "quantities whose best is above their smallest — and, on the Sales tape, the labelled deals with a sale "
            "and a quantity larger than their smallest that sold more units than that smallest quantity; at least 30 "
            "such deals and none is a finding. \"Opportunity is rare\" is fewer than 0.5% winners at the best "
            "quantity among at least 100 labelled deals (with fewer than 100 winners in all P34 is expected to find "
            "almost nothing worth buying). \"Outcomes only where\" reads each numeric "
            "feature column of data/menus.* (P34's features: the numeric columns outside the contract's, a stored "
            "pandas index left out) on each deal's row at its largest quantity — the same quantity on both sides —, "
            "in the menus holding deals with and without an outcome: a column whose values on the two sides do not "
            "overlap, or that is known on one side only, tells them apart completely (at least 30 deals a side). "
            "Under a fixed ask (the route's, or an exit policy that keeps or only marks it down) each labelled row is "
            "checked against the most it can earn, qty × (ask − unit_cost): \"Labels above the exit's own ask\" is "
            "at least 20 rows above it by more than 10% of the ask, and 0.1% of the checked rows or 10% of the "
            "winning-label profit; \"Implausible sales\" is Sales rows priced above 5× their key's own unit_price "
            "(else 10× its unit_cost) inside the windows of labelled rows carrying 25% of the winning-label profit. "
            "Every finding is a warning on the pipeline check; none holds a fit, a menu or a trade."),
}
WORDS_PLAIN = {
    "split": ("From menu {menu} on, the outcomes rest on different evidence than before it: before it {before}; from "
              "it on {after} — a {distance} difference in the mix, over {mb} menus before and {ma} after. P34 would "
              "read this change in how the outcomes were obtained as a change of the market."),
    "no_writeoffs": ("{due} deal{s} older than the latest exit this business plans {have} no outcome, and every one of "
                     "the history's {deals} deals with one is labelled as sold{amb}, though the business expects "
                     "{rule}{robot_rule}. Nothing in how the outcomes are labelled says “unsold”, so the history may "
                     "look better than the market is.{stated}"),
    "no_writeoffs_rule_robot": (" — your rule as it stood: the robot changed {what} on {date}, which you have not set "
                                "or applied, so the finding is judged on your rule"),
    "no_writeoffs_stated": " The robot states that every deal of {methods} sells{resting} — your write-off rule says "
                           "some will not.",
    "no_writeoffs_resting": ", resting on {whose} assumption{s}: {list}",
    "no_writeoffs_more": "; and {n} more under “{where}” on the Data tab",
    "no_writeoffs_amb": " ({n} more whose sales cannot be told apart are not counted)",
    "method_failed": ("The method {method} fails the app's check against better evidence: on {n} deals whose real "
                      "outcome is known better ({against}), {found} and {falses} — {why}. It gives {deals} of the history's "
                      "outcomes."
                      "{declared}"),
    "method_failed_declared": (" The robot's labels report declares exit evidence ({grade} for it) under which it "
                               "would be {status} on {dn} deals; by the outcome classes in the tables it fails, so "
                               "the finding stays and you choose."),
    "own_contradicted": ("Your own settled trades contradict the method {method}: of {n} trades on deals it labels, it "
                         "called winner or not right on only {agree} ({sign}) — they made {realized} in all where it "
                         "says {labelled}. It gives {deals} of the history's outcomes."),
    "quantity_never_pays": ("Buying more never pays in this history{methods}: {what}. {why}{assumed} That is right "
                            "only if the market never sells more of an offer than its smallest quantity; if it does, "
                            "the outcomes count too few units sold."),
    "qty_why": ("P34's deeper analysis learns how much to buy from past menus on which buying more would have earned "
                "more; this history has none, so it is expected to learn nothing about order size and to refuse the "
                "history.{menus}"),
    "qty_why_tape": ("P34 works the outcomes out from the record of sales, which shows more than the smallest quantity "
                     "sold for {n} deals with an outcome, so its deeper analysis may still find buying more paying."
                     "{menus}"),
    "qty_methods": " (outcomes worked out by {names})",
    "qty_labels": ("every deal with an outcome earns most at its smallest quantity (or loses least there) — all "
                   "{ladders} deals with an outcome at two or more quantities"),
    "qty_tape": ("the record of sales (the Sales tape) never shows more of a deal sold than its smallest quantity "
                 "({sold} deals with a sale and a larger quantity on offer; at most {units} of any one sold), and P34 "
                 "works the outcomes out from that record, so buying more only adds units nobody buys"),
    "qty_both": ("{labels}; and the record of sales (the Sales tape) never shows more of a deal sold than its smallest "
                 "quantity ({sold} deals with a sale and a larger quantity on offer; at most {units} of any one sold)"),
    "qty_menus": " The history also has only {menus} menus; the deeper analysis needs at least {min}.",
    "qty_assumed": " The robot's labels report assumes {list}.",
    "few_winners": ("Opportunity is rare: {winners} of the history's {labelled} deals with an outcome ({share}) earn "
                    "more than they cost, even at their most profitable quantity — under {limit}. P34 learns what to "
                    "buy from the deals that made money; {learn} "
                    "That is right only if the market pays this badly; otherwise the outcomes count too few sales or "
                    "too many costs."),
    "few_winners_settled": ("Opportunity is rare: {winners} of the settled menus' {labelled} deals with an outcome "
                            "({share}) earn more than they cost, even at their most profitable quantity — under "
                            "{limit}. P34 learns what to buy from the deals that made money; {learn} "
                            "That is right only if the market pays this badly; otherwise the outcomes count too few "
                            "sales or too many costs.{late}"),
    "settled_apart": (" Settled menus only, by each menu's latest T (the app's count): {u} more deals with an "
                      "outcome{part} are in menus still unsettled{until} — sent, and not counted."),
    "settled_apart_part": {"few_winners": " ({n} of them earn more than they cost at their most profitable quantity)",
                           "zero_fill": " ({n} of them at a profit of exactly 0)"},
    "whole_tail": (" (This counts every deal sent; by each menu's latest T — the app's count — {u} deals with an "
                   "outcome among them are in menus still unsettled{until}.)"),
    "whole_tail_pending": (" (This counts every deal sent, those of unsettled menus among them: how many is counted "
                           "with the next history profile.)"),
    "few_winners_learn": {"few": "with this few it is expected to find almost nothing worth buying.",
                          "rare": "it has some to learn from, but with money made this rarely it is expected to find "
                                  "few deals worth buying."},
    "ceiling_breach": ("Some outcomes earn more than the business's own asking price allows: {rows} of {checked} rows "
                       "with an outcome ({share}), carrying {win_share} of all the profit in the history. With a fixed "
                       "asking price no sale can bring more than that price, so these outcomes are wrong, and P34 "
                       "expects profits no trade can make. The robot should cap them at the asking price and rebuild "
                       "the tables."),
    "sale_outlier": ("A few recorded sales are priced far above what the items sell for: {rows} sales above {mult}× "
                     "the item's own price (for example {example}). The outcomes that rely on them carry {win_share} "
                     "of all the profit in the history. They are most likely data errors: the robot should check them "
                     "at the source and drop the wrong ones."),
    "evidence_gap": ("Outcomes stop short of the history: its {n} oldest menus (of {total}) are old enough to have "
                     "an outcome but have none, while {k} newer ones have one. Waiting will not give them one: the "
                     "robot should collect their evidence from the sources it already uses, or show that the sources "
                     "have nothing older — then P34 has up to {n} more menus to learn from."),
    "only_where": ("Outcomes exist only where {cond}: in the {menus} menus that hold deals with and without an "
                   "outcome, {how}{more}. P34 learns what a deal without an outcome would earn from the deals with "
                   "one that resemble it; when one column tells them apart completely, it has no deal with an outcome "
                   "that resembles the ones without, so what it predicts for those is a guess. That is right only if "
                   "the market itself leaves exactly those deals unobserved; a robot that works out outcomes for only "
                   "part of the menu makes the same pattern. When the outcomes of the deals left blank can be worked "
                   "out from the same evidence, they should be labelled — P34 fits a history in which every outcome "
                   "is known; only outcomes nobody can know stay blank. Advanced Analytics (on the History tab) shows "
                   "both groups for the column {col} (“Deals with an outcome against the others”)."),
    "only_how": {"range": ("each of the {nl} deals with an outcome has {col} {lab}, and each of the {nb} without one "
                           "has it {blank}"),
                 "known": ("{col} is known for each of the {nl} deals with an outcome and for none of the {nb} without "
                           "one"),
                 "blank": ("{col} is blank for each of the {nl} deals with an outcome and known for each of the {nb} "
                           "without one")},
    "only_more": " ({n} more column{s} tell{v} them apart too: {names})",
}
WORDS_PLAIN["split_evidence"] = WORDS_PLAIN["split"]
WORDS_PLAIN["split_declared"] = (
    "From menu {menu} on, the outcomes rest on different evidence than before it: by the outcome classes in the "
    "tables, before it {before}; from it on {after} — a {distance} difference in the mix, over {mb} menus before and "
    "{ma} after. The robot's labels report declares their exits rest on {declared}; by their classes in the tables "
    "they do not, so the split stays and you choose. P34 would read this change in how the outcomes were obtained as "
    "a change of the market.")
WORDS_MD = {
    "checks_none": ("No cross-check table: the labels report names none (`cross_check`: data/label_checks.parquet or "
                    ".csv — key, menu, qty, label_method, profit: what each other method says of a deal whose own "
                    "outcome rests on better evidence)."),
    "checks_how": ("Each method is compared on the deals whose own outcome rests on better exit evidence than its own "
                   "(own trade, then sale record, then posted price, then modelled — a deal's as the labels report "
                   "declares it, else its class's; the method's own the class's, or a worse one it declares: never "
                   "a better one). A method the classes alone fail stays failed, with their numbers, whatever the "
                   "declarations say. {error} Unproven below "
                   "{min} comparable deals; failed when, with {winners} real winners or more, it finds fewer than "
                   "{recall} of them, when winner or not agrees on fewer than {sign} of the deals, or when its median "
                   "error is past ±{err}."),
    "error": ("Error = the method's return on cost less the deal's own, divided by the size of the deal's own return "
              "where that is more than 100% of its cost, gain or loss (a fee of 1,000 times the cost is judged by the "
              "fee)."),
    "error_cost": "Error = the method's return on cost less the deal's own.",
    "band": "unit cost {lo} to {hi}",
    "before": "before the split",
    "after": "from the split on",
    "bias_head": "Bias of {method} by price band and side of the split:",
}
WORDS_UI = {
    "title": "The outcome audit (measured by the app)",
    "fact_deals": "Deals with an outcome (the app's audit)",
    "fact_deals_value": "{labelled} of {deals} deals ({share}) · {unknown} without",
    "fact_sources": "Outcome sources (deals)",
    "fact_method": "Method {id}",
    "fact_class": "Outcome class {id}",
    "fact_split": "Split of the outcomes",
    "fact_split_value": "at menu {menu} (T {T}){by}: before {before} · from it on {after} · distance {distance}",
    "split_by_evidence": ", by the declared exit evidence",
    "fact_nosplit": "Largest change of the outcomes (no split)",
    "fact_nosplit_value": ("no split — the largest difference in the mix is {distance}, below {min}: at menu {menu} "
                           "(T {T}){by}, before {before} · from it on {after}"),
    "md_nosplit": ("No split: the largest difference in the mix of the outcomes is {distance}, below {min} — at menu "
                   "{menu} (T {T}){by}: before {before} · from it on {after}."),
    "md_nocut": ("No split: fewer than 10 menus, no labelled deal, or no cut with 5 menus and at least {deals} labelled "
                 "deals on each side ({rule})."),
    "md_nocut_rule_small": "the larger of {few} and a quarter of the history's {labelled} labelled deals",
    "md_nocut_rule": "the larger of {least} and 1% of the history's {labelled} labelled deals",
    "md_nocut_later": ("No split for now: the split the last profile measured has fewer than {deals} labelled deals on "
                       "a side, and the audit keeps {kept} of the history's {menus} menus — too few to cut it again "
                       "here. The next profile of the history judges the split again."),
    "split_side": "{classes} ({methods})",
    "fact_unknown": "Deals without an outcome",
    "fact_unknown_value": ("in {k} of {menus} menus (from menu {first}, the oldest of them by T, to menu {last}, the "
                           "newest)"),
    "fact_unknown_none": "none, in all {menus} menus",
    "fact_tape": "Sales tape (the audit)",
    "fact_tape_value": "{matched} of {rows} rows matched to deals · {unlabelled} on deals without an outcome{more}",
    "fact_tape_several": " · {n} inside the windows of two deals or more of their key (counted for each)",
    "fact_tape_amb": " · {n} on ambiguous keys (a profile from before each key and T was a deal of its own)",
    "m_share": "{share} of the labelled deals ({deals})",
    "m_class": "{cls}",
    "m_confidence": "confidence {c} (labels report)",
    "m_exit": "exit evidence {grade} (declared)",
    "m_always": "always sells (an assumption the labels report states)",
    "m_sold": "sold {sold} · partly {partly} · written off {wo}",
    "m_first": "{share} of its deals with a sale (sold or partly) first sold at the smallest delay ({d} T)",
    "m_winners": "winners {share}",
    "m_return": "median return on cost {r}",
    "m_check": "cross-check: {status}, {line}",
    "check_line": ("on {n} deals with {against}: finds {recall} of the real winners, {false} of its winners are "
                   "false, median error {err}"),
    "check_few": "on only {n} deals with better evidence ({against}) — {min} needed",
    "check_status": {"proven": "proven", "failed": "failed", "unproven": "unproven"},
    "evidence": "Measured by the app {line} — {status}",
    "fact_checks": "Cross-check table",
    "fact_checks_value": ("{path}: {rows} rows · {matched} on labelled deals · {comparable} compared · {unmatched} on "
                          "no deal of the history · {self} of the deal's own method{cut}"),
    "measured": "measured {when}",
    "serious": "serious",
    "warning": "worth a look",
    "item": "item {n}",
    "file": "The whole audit: {file}",
    "none": "none",
    "text": ("The app counts the history's outcomes itself, by deal, from data/menus.* and data/sales.* — after every "
             "change of the tables. What it finds is a warning on the pipeline check: nothing is held."),
    "fold": "The outcome audit — {found} · measured {when}",
    "fold_failed": "The outcome audit — not measured",
    "fold_older": "The outcome audit — {found} · measured {when}, on older tables",
    "found_none": "no finding",
    "found": "{n} finding{s}",
    "found_serious": "{n} finding{s}, {k} serious",
    "head_methods": "By method",
    "head_classes": "By outcome class",
    "head_split": "Where the outcomes change kind",
    "head_findings": "What the app found",
    "findings_none": "Nothing past a threshold: no finding.",
    "tag_asked": "asked in question #{tid} · judged again at the next audit pass",
    "asked_tail": " (The audit as read now no longer shows this; the next audit pass decides whether the question "
                  "is withdrawn.)",
    "found_asked": "{found}, {n} more asked",
    "found_asked_only": "{n} finding{s} asked about, judged again at the next pass",
    "found_asked_kept": "{n} finding{s} asked about",
    "tag_asked_unjudged": "asked in question #{tid} · not judged now",
    "tag_asked_gone": "asked in question #{tid} · gone since your answer",
    "unjudged_tail": " ({line}.)",
    "gone_tail": (" (The audit as read now no longer shows this. Your earlier answer's setting is still in force: "
                  "question #{tid} asks whether to keep it or undo it — it stays asked until you answer.)"),
    "deals_label": "{deals} deals",
    "tag": "{kind} · item {n}",
    "split_menus": "{mb} menus before it, {ma} from it on",
    "mark_label": "The outcomes change kind from menu {menu}",
    "mark_tip": "The outcomes change kind from menu {menu} (the app's audit): {line}",
    "m_best": "winners at its best labelled quantity {share}",
    "m_ladder": "best above the smallest quantity in {above} of {ladders} deals with two or more labelled quantities",
    "m_units": "the tape sells more than the smallest quantity of {above} of {sold} deals with a sale",
    "fact_quantity": "Quantity and winners (the audit)",
    "fact_quantity_value": ("{ladders} labelled deals with two or more labelled quantities, best above the smallest in "
                            "{above} (in {above_menus} of {menus} menus) · winners at the best quantity {best} ({row} "
                            "at the largest){tape}"),
    "fact_quantity_tape": (" · the Sales tape sells more than the smallest quantity of {above} of {sold} labelled "
                           "deals with a sale and a larger quantity (at most {units} of one deal)"),
    "fact_quantity_none": "Not measured yet: the app measures it with the next history profile.",
    "fact_plaus": "Labels against the exit's own ask (the audit)",
    "fact_plaus_ceiling": "{rows} of {checked} labelled rows above qty × (ask − cost) ({win} of the winning-label profit)",
    "fact_plaus_sales": "{rows} of {checked} priced sales above 5× their key's own price ({win} of the winning-label "
                        "profit in their windows)",
    "fact_plaus_top": " · the top 1% of winning rows carry {share} of it",
    "fact_only": "Deals with and without an outcome, by column (the audit)",
    "fact_only_value": ("{found} — {nl} deals with an outcome and {nb} without, in the {menus} menus holding both; "
                        "{features} numeric feature column{s} read{cut}"),
    "only_found": "{n} column{s} tell{v} them apart completely: {names}",
    "only_none": "no column tells them apart completely",
    "only_few": "not judged: fewer than {min} deals on a side in the menus holding both",
    "only_cut": " (the first {max} of {all})",
    "only_failed": "Could not be measured: {why}",
    "only_by": {"range": "its values", "known": "being known on one side only"},
    "only_blank": "blank",
    "only_cell": {"one": "{lo} ({n} deals)", "span": "{lo} to {hi} ({n} deals)"},
    "md_quantity": "Quantity and winners",
    "md_only": "Deals with and without an outcome, by column",
    "fact_unsettled": "Unsettled menus",
    "fact_unsettled_value": ("{menus} menus of the history are unsettled by their latest T (above −{h}; the app's "
                             "count): {deals} deals, {labelled} of them labelled{figs} — sent, and still "
                             "unsettled{until}. The audit's facts count every deal sent, these among them{counted}."),
    "fact_unsettled_figs": " ({parts})",
    "fact_unsettled_best": "{n} winning at their best quantity",
    "fact_unsettled_zero": "{n} at a profit of exactly 0",
    "fact_unsettled_counted": "; its findings on winners and zeros count the settled menus only",
    "fact_unsettled_learned": ("{menus} menus of the history are unsettled by their latest T (above −{h}; the app's "
                               "count): {deals} deals, {labelled} of them labelled — P34 learns unsettled menus as "
                               "open outcomes, so every fact counts them; the oldest stays unsettled {until}."),
    "fact_unsettled_pending": ("Which menus are unsettled (T above −{h}: P34 leaves them out until they are written "
                               "off) is counted with the next history profile; until then the audit's facts count "
                               "every deal sent, those of unsettled menus among them."),
    "line_unsettled": (" · {u} of the deals with an outcome are in menus still unsettled{until} (the app's count, by "
                       "each menu's latest T)"),
    "line_unsettled_learned": (" · {u} of the deals with an outcome are in unsettled menus by their latest T (the "
                               "app's count; P34 learns unsettled menus as open outcomes; the oldest stays unsettled "
                               "{until})"),
    "line_unsettled_pending": (" · how many of the deals with an outcome are in unsettled menus is counted with the "
                               "next history profile"),
    "fact_quantity_settled": (" · in the settled menus by their latest T: winners at the best quantity {best} ({row} "
                              "at the largest) of {labelled} labelled deals (+{u} in unsettled menus, not counted)"),
    "md_unsettled": "This table counts every deal sent{tail}.",
    "md_unsettled_tail": (": by each menu's latest T (the app's count), {u} labelled deals among them are in menus "
                          "still unsettled{until}"),
    "md_unsettled_learned": (": by each menu's latest T (the app's count), {u} labelled deals among them are in "
                             "unsettled menus (P34 learns unsettled menus as open outcomes; the oldest stays "
                             "unsettled {until})"),
    "md_unsettled_pending": ", those of unsettled menus among them: how many is counted with the next history profile",
}



def _count(v: Any) -> str:
    from . import profile
    return profile.count(v)


def _exact(v: Any) -> str:
    from . import profile
    return profile.exact(v)


def _pct(x: Any) -> str:
    if x is None:
        return "—"
    p = 100.0 * float(x)
    if 0 < p < 1:
        return "<1%"
    if 99 < p < 100:
        return f"{math.floor(p)}%"
    return f"{round(p)}%"


def _pct_fine(x: Any) -> str:
    if x is None:
        return "—"
    p = 100.0 * float(x)
    if 0 < p < 1:
        d = math.floor(round(p * 10, 6))
        return f"{d / 10:.1f}%" if d else "<0.1%"
    return _pct(x)


def _signed(x: Any) -> str:
    if x is None:
        return "—"
    p = round(100.0 * float(x))
    return f"+{p}%" if p > 0 else f"−{-p}%" if p < 0 else "0%"


def _tn(v: Any) -> str:
    if v is None:
        return "?"
    f = float(v)
    return f"{int(f):,}" if f.is_integer() and abs(f) < 1e15 else f"{f:.6g}"


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "never"


def _said(mid: Any) -> str:
    from .label_issues import _safe
    return _safe(mid, 200) if mid else ""


def _mix(counts: dict, total: int | None = None) -> str:
    total = total if total is not None else sum(int(v) for v in counts.values())
    if not total:
        return WORDS_UI["none"]
    top = sorted(counts.items(), key=lambda kv: (-int(kv[1]), kv[0]))
    bits = [f"{_pct(int(n) / total)} {_said(m) or '(no method)'}" for m, n in top[:4]]
    if len(top) > 4:
        bits.append(f"{_pct(sum(int(n) for _, n in top[4:]) / total)} other")
    return " · ".join(bits)


def _side(sp: dict, which: str) -> str:
    methods = sp.get(which) or {}
    ev = sp.get(f"evidence_{which}")
    if isinstance(ev, dict) and ev:
        from .labels import EVIDENCE_WORDS
        return WORDS_UI["split_side"].format(classes=_mix({EVIDENCE_WORDS.get(k, k): v for k, v in ev.items()}),
                                             methods=_mix(methods))
    classes = sp.get(f"classes_{which}")
    if not isinstance(classes, dict) or not classes or classes == methods:
        return _mix(methods)
    return WORDS_UI["split_side"].format(classes=_mix(classes), methods=_mix(methods))


def split_line(sp: dict, key: str = "fact_split_value") -> str:
    return WORDS_UI[key].format(menu=sp.get("menu"), T=_tn(sp.get("T")), before=_side(sp, "before"),
                                after=_side(sp, "after"), distance=_pct(sp.get("distance")),
                                min=_pct(SPLIT_MIN_DISTANCE),
                                by=WORDS_UI["split_by_evidence"] if sp.get("by") == "evidence" else "")


def _sig2(n: int) -> int:
    """A count to 2 significant digits (a finding's sig: a material change, never a few deals more)."""
    n = int(n)
    if abs(n) < 100:
        return n
    k = 10 ** (len(str(abs(n))) - 2)
    return int(round(n / k) * k)


def _sig(code: str, scope: str, numbers: dict) -> str:
    parts = []
    for k in sorted(numbers):
        v = numbers[k]
        if isinstance(v, bool) or v is None or isinstance(v, str):
            parts.append(f"{k}={v}")
        elif isinstance(v, int):
            parts.append(f"{k}={_sig2(v)}")
        else:
            parts.append(f"{k}={round(round(float(v) / 0.05) * 0.05, 2)}")
    return f"{code}:{scope}|" + ";".join(parts)



def _stored(bid: str) -> dict | None:
    from . import profile
    return profile.audit(bid)


def state(b: dict, a: dict | None = None) -> dict:
    from . import profile
    if a is not None:
        if a.get("error"):
            return {"state": "failed", "why": WORDS["state_failed"].format(why=str(a["error"])[:300]),
                    "at": a.get("at")}
        return {"state": "measured", "why": "", "at": a.get("at")}
    h = profile.audit_head(b["id"])
    held = WORDS["held_status"].get(str(b.get("status") or ""))
    if h is None:
        return {"state": "none", "why": WORDS["state_held"].format(status=held) if held else WORDS["state_none"],
                "at": None}
    if h["has"]:
        if h["error"]:
            return {"state": "failed", "why": WORDS["state_failed"].format(why=str(h["error"])[:300]), "at": h["at"]}
        return {"state": "measured", "why": "", "at": h["at"]}
    if h["v"] < AUDIT_VERSION:
        if h["last_error"]:
            return {"state": "old", "why": WORDS["state_old_failed"].format(why=_clip(str(h["last_error"]), 300)),
                    "at": None}
        return {"state": "old", "why": WORDS["state_held"].format(status=held) if held else WORDS["state_old"],
                "at": None}
    return {"state": "none", "why": WORDS["state_none"], "at": None}


def profile_current(b: dict) -> bool:
    from . import applicability, profile
    return applicability._profile_current(profile.totals(b["id"]), b.get("folder") or ".")


def _report_methods(bid: str, doc: dict | None = None) -> dict:
    """The latest labels report's methods by id: {id: {class, confidence, exit_evidence (declared, else None), always_sells (declared AND named by an assumption: labels.always_sells)}} ({} without a report)."""
    from . import labels
    if doc is None:
        doc = (labels.latest(bid) or {}).get("doc") or {}
    always = labels.always_sells(doc)
    out = {}
    for m in labels._method_dicts(doc):
        out[m["id"]] = {"class": m.get("class"), "confidence": m.get("confidence"),
                        "exit_evidence": m.get("exit_evidence") if m.get("exit_evidence") in labels.EXIT_EVIDENCE
                        else None, "always_sells": m["id"] in always}
    return out



def _menu_classes(m: dict, methods: dict, rep_cls: dict) -> dict[str, dict[str, int]]:
    bc = m.get("by_class") if isinstance(m.get("by_class"), dict) else {}
    out: dict[str, dict[str, int]] = {}
    for mid, n in (m.get("methods") or {}).items():
        x = bc.get(mid)
        if isinstance(x, dict) and x:
            out[mid] = {str(c): int(k or 0) for c, k in x.items()}
        else:
            out[mid] = {(methods.get(mid) or {}).get("class") or rep_cls.get(mid) or "unstated": int(n or 0)}
    return out


def method_grades(a: dict | None, doc: dict | None) -> dict[str, dict] | None:
    from . import labels
    if not isinstance(a, dict) or a.get("by") != "method":
        return None
    methods = a.get("methods") if isinstance(a.get("methods"), dict) else {}
    declared = labels.exit_grades(doc)
    if not any(mid in declared for mid in methods):
        return None
    rep_cls = {m["id"]: m.get("class") for m in labels._method_dicts(doc)}
    seen: dict[str, set] = {}
    for m in a.get("menus") or []:
        if isinstance(m, dict):
            for mid, cs in _menu_classes(m, methods, rep_cls).items():
                seen.setdefault(mid, set()).update(c for c, k in cs.items() if k)
    out = {}
    for mid, m in methods.items():
        own = (m or {}).get("class") or rep_cls.get(mid) or "unstated"
        rc = rep_cls.get(mid)
        out[mid] = {"grade": declared.get(mid), "cls": rc if rc and rc in seen.get(mid, ()) else own}
    return out


def menu_grades(m: dict, mg: dict, a: dict, rep_cls: dict | None = None) -> dict[str, int]:
    from . import labels
    out = {k: 0 for k in labels.EXIT_EVIDENCE}
    for mid, cs in _menu_classes(m, a.get("methods") or {}, rep_cls or {}).items():
        r = mg.get(mid) or {}
        for c, k in cs.items():
            out[r["grade"] if r.get("grade") and c == r.get("cls") else labels.grade_of(c)] += int(k or 0)
    return out


MG_UNSET = object()


def _graded(a: dict, doc: dict | None, mg: Any = MG_UNSET) -> list[dict[str, int]] | None:
    from . import labels
    ms = a.get("menus") if isinstance(a.get("menus"), list) else []
    if not ms or len(ms) != int(a.get("menus_total") or 0):
        return None
    mg = method_grades(a, doc) if mg is MG_UNSET else mg
    if not mg:
        return None
    rep_cls = {m["id"]: m.get("class") for m in labels._method_dicts(doc)}
    return [menu_grades(m if isinstance(m, dict) else {}, mg, a, rep_cls) for m in ms]


def by_evidence(a: dict, doc: dict | None, mg: Any = MG_UNSET, *, rows: Any = MG_UNSET) -> dict:
    import numpy as np

    from .labels import EXIT_EVIDENCE
    from .profile_child import _split
    rows = _graded(a, doc, mg) if rows is MG_UNSET else rows
    if rows is None:
        return a
    ms = a["menus"]
    mat = np.array([[r[k] for k in EXIT_EVIDENCE] for r in rows], dtype="int64").reshape(len(rows), len(EXIT_EVIDENCE))
    cut = _split(mat)
    old = a.get("split") if isinstance(a.get("split"), dict) else {}
    out = dict(a)
    if _is_split(old) and not _sharper(cut, old):
        out["split"] = {**old, "declared": _declared_at(mat, old, EXIT_EVIDENCE, ms)}
        return out
    same = bool(cut) and old.get("i") == cut[0]
    if cut:
        c, dist = cut
        bm: dict[str, int] = {}
        am: dict[str, int] = {}
        for i, m in enumerate(ms):
            side = bm if i < c else am
            for mid, n in ((m or {}).get("methods") or {}).items():
                side[mid] = side.get(mid, 0) + int(n or 0)
        eb, ea = mat[:c].sum(axis=0), mat[c:].sum(axis=0)
        out["split"] = {"i": int(c), "menu": ms[c].get("menu"), "T": ms[c].get("T"), "by": "evidence",
                        "distance": round(float(dist), 4),
                        "before": {k: v for k, v in bm.items() if v}, "after": {k: v for k, v in am.items() if v},
                        "evidence_before": {EXIT_EVIDENCE[j]: int(eb[j]) for j in range(len(EXIT_EVIDENCE)) if eb[j]},
                        "evidence_after": {EXIT_EVIDENCE[j]: int(ea[j]) for j in range(len(EXIT_EVIDENCE)) if ea[j]},
                        "menus_before": int(c), "menus_after": int(len(ms) - c),
                        "class_distance": old.get("distance"),
                        **({k: old[k] for k in ("classes_before", "classes_after") if k in old} if same else {})}
    else:
        out["split"] = None
    if not same and any(isinstance(m, dict) and "sides" in m for m in (a.get("methods") or {}).values()):
        out["methods"] = {k: ({x: y for x, y in m.items() if x != "sides"} if isinstance(m, dict) else m)
                          for k, m in (a.get("methods") or {}).items()}
    return out


def split_sides(sp: dict) -> tuple[int, int]:
    """(labelled deals before the cut, from it on) of a stored split — its classes' (a class split), its grades' (one by exit evidence), else its methods'."""
    for b, a in (("classes_before", "classes_after"), ("evidence_before", "evidence_after"), ("before", "after")):
        if isinstance(sp.get(b), dict) or isinstance(sp.get(a), dict):
            return (sum(int(v or 0) for v in (sp.get(b) or {}).values()),
                    sum(int(v or 0) for v in (sp.get(a) or {}).values()))
    return 0, 0


def split_short(sp: Any) -> bool:
    from .profile_child import split_floor
    if not isinstance(sp, dict):
        return False
    nb, na = split_sides(sp)
    return bool(nb + na) and min(nb, na) < split_floor(nb + na)


def judged_split(a: dict) -> dict:
    import numpy as np

    from .profile_child import CLASSES, _split
    sp = a.get("split")
    if not split_short(sp):
        return a
    out = dict(a)
    ms = a.get("menus") if isinstance(a.get("menus"), list) else []
    new = None
    if ms and len(ms) == int(a.get("menus_total") or 0):
        methods = a.get("methods") if isinstance(a.get("methods"), dict) else {}
        per = [_menu_classes(m if isinstance(m, dict) else {}, methods, {}) for m in ms]
        idx = {c: j for j, c in enumerate(CLASSES)}
        mat = np.zeros((len(ms), len(CLASSES)), dtype="int64")
        for i, row in enumerate(per):
            for cs in row.values():
                for c, k in cs.items():
                    mat[i, idx.get(c, idx["unstated"])] += int(k or 0)
        cut = _split(mat)
        if cut:
            c, dist = cut
            bm: dict[str, int] = {}
            am: dict[str, int] = {}
            for i, m in enumerate(ms):
                side = bm if i < c else am
                for mid, n in ((m or {}).get("methods") or {}).items():
                    side[mid] = side.get(mid, 0) + int(n or 0)
            cb, ca = mat[:c].sum(axis=0), mat[c:].sum(axis=0)
            new = {"i": int(c), "menu": ms[c].get("menu"), "T": ms[c].get("T"), "by": "class",
                   "distance": round(float(dist), 4),
                   "before": {k: v for k, v in bm.items() if v}, "after": {k: v for k, v in am.items() if v},
                   "classes_before": {CLASSES[j]: int(cb[j]) for j in range(len(CLASSES)) if cb[j]},
                   "classes_after": {CLASSES[j]: int(ca[j]) for j in range(len(CLASSES)) if ca[j]},
                   "menus_before": int(c), "menus_after": int(len(ms) - c),
                   "rejudged": {"i": sp.get("i"), "distance": sp.get("distance")}}
    out["split"] = new
    if new is None and not (ms and len(ms) == int(a.get("menus_total") or 0)):
        out["split_dropped"] = True
    if not (new and new["i"] == sp.get("i")) and any(isinstance(m, dict) and "sides" in m
                                                    for m in (a.get("methods") or {}).values()):
        out["methods"] = {k: ({x: y for x, y in m.items() if x != "sides"} if isinstance(m, dict) else m)
                          for k, m in (a.get("methods") or {}).items()}
    return out


def _sharper(cut: tuple | None, old: dict) -> bool:
    if not cut:
        return False
    d, od = round(float(cut[1]), 4), round(float(old.get("distance") or 0), 4)
    return d > od or (d == od and old.get("i") == cut[0])


def _declared_at(mat: Any, sp: dict, grades: tuple, ms: list) -> dict:
    c = int(sp.get("i") or 0)
    c = c if 0 < c < len(ms) else 0
    eb, ea = mat[:c].sum(axis=0), mat[c:].sum(axis=0)
    nb, na = int(eb.sum()), int(ea.sum())
    dist = 0.5 * sum(abs(int(eb[j]) / nb - int(ea[j]) / na) for j in range(len(grades))) if nb and na else 0.0
    return {"distance": round(float(dist), 4),
            "evidence_before": {grades[j]: int(eb[j]) for j in range(len(grades)) if eb[j]},
            "evidence_after": {grades[j]: int(ea[j]) for j in range(len(grades)) if ea[j]}}


def evidence_menus(bid: str) -> tuple[dict[str, dict], dict] | None:
    from . import labels, profile
    if not labels.declares_grades(bid):
        return None
    j = profile.audit_graded(bid)
    if not j:
        return None
    a, rows = j
    if a.get("error") or rows is None:
        return None
    out: dict[str, dict] = {}
    for m, c in zip(a["menus"], rows):
        out[str((m or {}).get("menu"))] = {**c, "none": int((m or {}).get("unknown") or 0)}
    return out, a



def _int(v: Any) -> int:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0


def _flt(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else 0.0


def _band(p: dict, k: int) -> dict | None:
    bs = p.get("bands")
    return bs[k] if isinstance(bs, list) and k < len(bs) and isinstance(bs[k], dict) else None


def _dense(h: Any, nb: int) -> list[int]:
    """A child's compact histogram ([first bin, counts] — profile_child._compact) as `nb` counts (malformed: none)."""
    out = [0] * nb
    if isinstance(h, list) and len(h) == 2 and isinstance(h[1], list):
        lo = _int(h[0])
        for i, c in enumerate(h[1]):
            if 0 <= lo + i < nb:
                out[lo + i] += _int(c)
    return out


def _hq(acc: list[int], q: float, bw: float, span: float) -> float | None:
    """The value at quantile `q` of a histogram of errors (bin 0: below −span; then `bw` wide; the last: span and above) — its bin's middle (±bw/2), the tails at ±span."""
    tot = sum(acc)
    if not tot or not bw:
        return None
    pos, run = q * (tot - 1), 0
    for k, c in enumerate(acc):
        run += c
        if run > pos:
            if k == 0:
                return -span
            if k == len(acc) - 1:
                return span
            return round(-span + (k - 0.5) * bw, 4)
    return span


def _tally(rows: list[dict], nb: int) -> dict:
    """Pairs' counts and histograms added up (a pair, a band or a side of one): {n, sign, winners, predicted, both, hist}."""
    t = {"n": 0, "sign": 0, "winners": 0, "predicted": 0, "both": 0, "hist": [0] * nb}
    for r in rows:
        if not isinstance(r, dict):
            continue
        for k in ("n", "sign", "winners", "predicted", "both"):
            t[k] += _int(r.get(k))
        for i, c in enumerate(_dense(r.get("hist"), nb)):
            t["hist"][i] += c
    return t


def _judged(t: dict, bw: float, span: float) -> dict:
    n = t["n"]
    return {"comparable": n, "winners": t["winners"], "predicted": t["predicted"], "both": t["both"],
            "sign_agree": t["sign"] / n if n else None,
            "recall": t["both"] / t["winners"] if t["winners"] else None,
            "false_share": 1 - t["both"] / t["predicted"] if t["predicted"] else None,
            "median_error": _hq(t["hist"], 0.5, bw, span), "q10": _hq(t["hist"], 0.1, bw, span),
            "q90": _hq(t["hist"], 0.9, bw, span)}


def status_of(c: dict) -> tuple[str, list[str]]:
    if int(c.get("comparable") or 0) < MIN_COMPARABLE:
        return "unproven", []
    why = []
    if int(c.get("winners") or 0) >= FAILED_WINNERS_MIN and c.get("recall") is not None \
            and c["recall"] < FAILED_RECALL:
        why.append("recall")
    if c.get("sign_agree") is not None and c["sign_agree"] < FAILED_SIGN:
        why.append("sign")
    if c.get("median_error") is not None and abs(c["median_error"]) > FAILED_ERROR:
        why.append("error")
    return ("failed" if why else "proven"), why


def cross_check(a: dict, doc: dict | None, mg: Any = MG_UNSET) -> dict[str, dict]:
    from . import labels
    ch = a.get("checks") if isinstance(a.get("checks"), dict) else {}
    pairs = [p for p in ch.get("pairs") or [] if isinstance(p, dict)] if isinstance(ch.get("pairs"), list) else []
    nb, bw, span = min(_int(ch.get("bins")), BINS_MAX), _flt(ch.get("bin")), _flt(ch.get("span"))
    methods = a.get("methods") if isinstance(a.get("methods"), dict) else {}
    rep_cls = {m["id"]: m.get("class") for m in labels._method_dicts(doc)}
    declared = labels.exit_grades(doc)
    mg = (method_grades(a, doc) if mg is MG_UNSET else mg) or {}
    rank = {g: i for i, g in enumerate(labels.EXIT_EVIDENCE)}
    sp = a.get("split")
    sides_ok = _is_split(sp) and ch.get("split_i") is not None and sp.get("i") == ch.get("split_i")
    bands = ch.get("bands") if isinstance(ch.get("bands"), list) else []

    def worse(g: str | None, k: str) -> str:
        """The worse of a declared grade and the class's (a judged method's own grade is never better than its class's: the robot's word may only sharpen — a method cannot declare its way out of a comparison)."""
        return g if g and rank.get(g, len(rank)) > rank.get(k, len(rank)) else k

    def tally(by_class: bool) -> tuple[dict[str, dict], dict[str, set]]:
        """({method: {grade, seen, worse, against, pairs}}, {method: the indexes of the pairs compared})."""
        acc: dict[str, dict] = {}
        used: dict[str, set] = {}
        for i, p in enumerate(pairs):
            mid = str(p.get("method") or "")
            if not mid:
                continue
            k = labels.grade_of((methods.get(mid) or {}).get("class") or rep_cls.get(mid))
            grade = k if by_class else worse(declared.get(mid), k)
            own, cls = str(p.get("own") or ""), str(p.get("class") or "")
            r = mg.get(own) or {}
            og = labels.grade_of(cls)
            if not by_class and r.get("grade") and cls == r.get("cls"):
                og = r["grade"]
            x = acc.setdefault(mid, {"grade": grade, "seen": 0, "worse": 0, "against": {}, "pairs": []})
            used.setdefault(mid, set())
            n = _int(p.get("n"))
            x["seen"] += n
            if rank.get(og, len(rank)) >= rank.get(grade, len(rank)):
                x["worse"] += n
                continue
            x["against"][og] = x["against"].get(og, 0) + n
            x["pairs"].append(p)
            used[mid].add(i)
        return acc, used

    acc, used = tally(False)
    out = rows_of(acc, nb, bw, span, bands, sides_ok)
    if declared or mg:
        cacc, cused = tally(True)
        for mid, row in rows_of(cacc, nb, bw, span, bands, sides_ok).items():
            d = out.get(mid) or {}
            if row["status"] != "failed" or (d.get("status") == "failed" and used.get(mid, set()) >= cused[mid]):
                continue
            out[mid] = {**row, "by": "class",
                        "declared": {"grade": d.get("grade") or worse(declared.get(mid), row["grade"]),
                                     "status": d.get("status") or "unproven",
                                     "comparable": int(d.get("comparable") or 0)}}
    return out


def rows_of(acc: dict[str, dict], nb: int, bw: float, span: float, bands: list, sides_ok: bool) -> dict[str, dict]:
    """cross_check's methods judged from their pairs as tallied (`acc`: {method: {grade, seen, worse, against, pairs}}) — one row each (cross_check's docstring)."""
    out = {}
    for mid, x in acc.items():
        ps = x.pop("pairs")
        row = {"grade": x["grade"], **_judged(_tally(ps, nb), bw, span), "seen": x["seen"], "worse": x["worse"],
               "against": dict(sorted(x["against"].items(), key=lambda kv: (-kv[1], kv[0])))}
        bl = []
        for k, bd in enumerate(bands):
            t = _tally([_band(p, k) for p in ps], nb)
            if t["n"]:
                bl.append({"lo": (bd or {}).get("lo"), "hi": (bd or {}).get("hi"), **_judged(t, bw, span)})
        row["bands"] = bl
        row["sides"] = None
        if sides_ok:
            sd = {w: _tally([(p.get("sides") or {}).get(w) if isinstance(p.get("sides"), dict) else None
                             for p in ps], nb) for w in ("before", "after")}
            if any(t["n"] for t in sd.values()):
                row["sides"] = {w: _judged(t, bw, span) for w, t in sd.items()}
        row["status"], row["why"] = status_of(row)
        out[mid] = row
    return out


def _check_methods(b: dict, a: dict) -> dict[str, dict]:
    ch = a.get("checks") if isinstance(a.get("checks"), dict) else None
    if not ch or ch.get("error") or not ch.get("pairs"):
        return {}
    cm = ch.get("methods")
    if isinstance(cm, dict):
        return cm
    from . import labels
    return cross_check(a, (labels.latest(b["id"]) or {}).get("doc"))


def _against(c: dict) -> str:
    ks = list((c.get("against") or {}).keys())
    return WORDS["against_or"].join(WORDS["against"].get(k, k) for k in ks) or "—"


def check_line(c: dict | None) -> str | None:
    """A method's cross-check in words — None when it was compared on no deal with better evidence."""
    if not c or not int(c.get("comparable") or 0):
        return None
    n = int(c["comparable"])
    if n < MIN_COMPARABLE:
        return WORDS_UI["check_few"].format(n=_exact(n), against=_against(c), min=MIN_COMPARABLE)
    return WORDS_UI["check_line"].format(n=_exact(n), against=_against(c), recall=_pct(c.get("recall")),
                                         false=_pct(c.get("false_share")), err=_signed(c.get("median_error")))


def check_status(c: dict | None) -> str:
    return WORDS_UI["check_status"].get((c or {}).get("status") or "unproven", "unproven")


def check_views(f: dict | None) -> dict[str, dict]:
    out = {}
    for mid, c in (((f or {}).get("checks") or {}).get("methods") or {}).items():
        line = check_line(c)
        if line:
            out[mid] = {"status": c.get("status"), "status_label": check_status(c),
                        "comparable": int(c.get("comparable") or 0), "line": line,
                        "evidence": WORDS_UI["evidence"].format(line=line, status=check_status(c))}
    return out


def facts(b: dict, a: dict | None = None) -> dict | None:
    from . import labels, outcome_own
    a = a if a is not None else _stored(b["id"])
    if a is None or a.get("error"):
        return None
    deals, lab = int(a.get("deals") or 0), int(a.get("labelled") or 0)
    own = outcome_own.stored(b["id"])
    tested = bool((own or {}).get("methods"))
    doc = ((labels.latest(b["id"]) or {}).get("doc") or {}) if a.get("by") == "method" or tested else None
    rep = _report_methods(b["id"], doc) if a.get("by") == "method" else {}
    from .test_trades import _currency
    cur = _currency(b)
    of = outcome_own.facts_of(own, doc, cur)
    om = (of or {}).get("methods") or {}
    cm = _check_methods(b, a)
    ch = a.get("checks") if isinstance(a.get("checks"), dict) else None
    methods = []
    for mid, m in (a.get("methods") or {}).items():
        fd = m.get("first_delay") or {}
        ret = m.get("ret") or {}
        n = int(m.get("deals") or 0)
        methods.append({
            "id": mid, "class": m.get("class"), "deals": n, "share": n / lab if lab else None,
            "confidence": (rep.get(mid) or {}).get("confidence"),
            "exit_evidence": (rep.get(mid) or {}).get("exit_evidence"),
            "always_sells": bool((rep.get(mid) or {}).get("always_sells")),
            "sold": m.get("sold"), "partly": m.get("partly"), "written_off": m.get("written_off"),
            "ambiguous": m.get("ambiguous"), "winners": int(m.get("winners") or 0),
            "winners_share": int(m.get("winners") or 0) / n if n else None, "zero": int(m.get("zero") or 0),
            "median_return": ret.get("q50"), "q90_return": ret.get("q90"),
            "worst_tenth": ret.get("w10"), "worst_half": ret.get("w50"), "best_tenth": ret.get("b90"),
            "worst_return": ret.get("min"), "returns": int(ret.get("n") or 0),
            "first_n": int(fd.get("n") or 0), "first_min": fd.get("min"), "first_at_min": int(fd.get("at_min") or 0),
            "first_share": (int(fd.get("at_min") or 0) / int(fd["n"])) if fd.get("n") else None,
            "sides": m.get("sides"), "check": cm.get(mid), "own": om.get(mid), "quantity": _mq(m.get("quantity"), n)})
    methods.sort(key=lambda m: (-m["deals"], m["id"]))
    qty = _mq(a.get("quantity"), lab)
    if qty is not None:
        rw = sum(int(m.get("winners") or 0) for m in (a.get("methods") or {}).values())
        qty.update(row_winners=rw, row_share=rw / lab if lab else None)
    return {"at": a.get("at"), "sig": a.get("sig"), "by": a.get("by") or "class", "deals": deals, "labelled": lab,
            "unknown": int(a.get("unknown") or 0), "labelled_share": lab / deals if deals else None,
            "ambiguous": int(a.get("ambiguous") or 0), "zero": int(a.get("zero") or 0),
            "zero_share": int(a.get("zero") or 0) / lab if lab else None, "tape": bool(a.get("tape")),
            "tape_why": a.get("tape_why"), "classes": a.get("classes") or {}, "methods": methods,
            "split": a.get("split"), "menus_total": int(a.get("menus_total") or 0),
            "menus_with_unknown": int(a.get("menus_with_unknown") or 0),
            "first_unknown_menu": a.get("first_unknown_menu"), "last_unknown_menu": a.get("last_unknown_menu"),
            "sales": {"rows": int(a.get("sales_rows") or 0), "matched": int(a.get("sales_matched") or 0),
                      "unmatched": int(a.get("sales_unmatched") or 0),
                      "unlabelled": int(a.get("sales_unlabelled") or 0),
                      "ambiguous": int(a.get("sales_ambiguous") or 0),
                      "several": int(a.get("sales_several_windows") or 0)},
            "checks": ({**{k: ch.get(k) for k in ("path", "error", "rows", "matched", "unmatched", "unlabelled",
                                                  "comparable", "self", "cut", "by_result")}, "methods": cm}
                       if ch else None),
            "own": of, "currency": cur, "quantity": qty,
            "only_where": a.get("only_where") if isinstance(a.get("only_where"), dict) else None,
            "plausibility": a.get("plausibility") if isinstance(a.get("plausibility"), dict) else None,
            "unsettled": a.get("unsettled") if isinstance(a.get("unsettled"), dict) else None,
            "overdue": overdue(b, a)}


def _mq(q: Any, n: int) -> dict | None:
    if not isinstance(q, dict):
        return None
    w = int(q.get("best_winners") or 0)
    return {**q, "best_share": w / n if n else None}


def declared_writeoff(params: dict | None) -> str | None:
    p = params or {}
    wo = " ".join(str(p.get("writeoff") or "").split())
    if wo and WRITEOFF_RE.search(wo) and not NO_WRITEOFF_RE.search(wo):
        return WORDS["rule_writeoff"].format(text=_clip(wo))
    sv = " ".join(str(p.get("salvage_value") or "").split())
    if sv and SALVAGE_NONE_RE.search(sv):
        return WORDS["rule_salvage"].format(text=_clip(sv))
    return None


def declared_liquidation(params: dict | None) -> bool:
    t = " ".join(str((params or {}).get("writeoff") or "").split())
    end, denied = None, False
    for m in LIQUIDATION_RE.finditer(t):
        before, after = t[:m.start()], t[m.end():]
        carried = denied and end is not None and LIQUIDATION_OR_RE.search(t[end:m.start()]) is not None
        denied = bool(carried or NO_LIQUIDATION_BEFORE_RE.search(before) or NO_LIQUIDATION_AFTER_RE.search(after)
                      or (m.group(0).lower().startswith("liquidat") and LIQUIDATION_VALUE_RE.search(after)))
        end = m.end()
        if not denied and (not m.group(0).lower().startswith("dispos") or DISPOSAL_SALE_RE.search(after)):
            return True
    return False


RULE_KEYS = ("writeoff", "salvage_value")
RULE_META = "rule_changes"


def _rule_value(v: Any) -> str:
    return " ".join(str(v or "").split())


def note_rule(bid: str, old: dict | None, new: dict | None, by: str, *, member: bool | None,
              keys: Any = None) -> None:
    try:
        o, n = old or {}, new or {}
        b = db.business(bid)
        if not b:
            return
        meta = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
        cur = meta.get(RULE_META) if isinstance(meta.get(RULE_META), dict) else {}
        out = {k: v for k, v in cur.items() if k in RULE_KEYS and isinstance(v, dict)}
        if member:
            for k in (RULE_KEYS if keys is None else [k for k in keys if k in RULE_KEYS]):
                out.pop(k, None)
        else:
            for k in RULE_KEYS:
                was, now = _rule_value(o.get(k)), _rule_value(n.get(k))
                if was == now:
                    continue
                rec = out.get(k)
                if rec is None and member is None:
                    continue
                frm = _rule_value(rec["from"]) if rec else was
                held = rec.get("held") if rec else None
                if member is False and declared_writeoff(o) and not declared_liquidation(o):
                    held = was
                if now == frm and (member is None or held is None or _rule_value(held) == now):
                    out.pop(k, None)
                elif member is None:
                    out[k] = {**rec, "to": now}
                else:
                    out[k] = {"from": frm, "to": now, "at": time.time(), "by": str(by or "robot")[:120],
                              **({"held": held} if held is not None else {})}
        if out != cur:
            db.merge_meta(bid, **{RULE_META: out or None})
    except Exception as e:
        events.emit("error", f"could not record who changed the write-off rule: {type(e).__name__}: {e}"[:600],
                    business_id=bid)


MEMBER_REASONS = ("member", "send_member")


def _member_applied(bid: str, held: dict) -> set[str]:
    from .businesses import sync_params_from_text
    try:
        rows = db.q("SELECT text, recorded_at, reason FROM p34_descriptions WHERE business_id=? ORDER BY seq", (bid,))
    except Exception:
        return set()
    out: set[str] = set()
    prev: dict = {}
    for r in rows:
        ps = sync_params_from_text(str(r.get("text") or ""))
        for k, v in held.items():
            to = _rule_value(v.get("to"))
            if (r.get("reason") in MEMBER_REASONS and float(r.get("recorded_at") or 0) > float(v.get("at") or 0)
                    and _rule_value(ps.get(k)) == to and _rule_value(prev.get(k)) != to):
                out.add(k)
        prev = ps
    return out


def rule_held(b: dict) -> dict:
    """The robot's changes of the write-off rule the member has not set or applied (note_rule) whose value is still the parameter's: {key: {from, to, at, by}} — {} for none."""
    meta = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
    rec = meta.get(RULE_META) if isinstance(meta.get(RULE_META), dict) else {}
    p = b.get("params") or {}
    out = {k: v for k, v in rec.items() if k in RULE_KEYS and isinstance(v, dict)
           and _rule_value(v.get("to")) == _rule_value(p.get(k))
           and (_rule_value(v.get("from")) != _rule_value(v.get("to"))
                or (v.get("held") is not None and _rule_value(v["held"]) != _rule_value(v.get("to"))))}
    if out and b.get("id"):
        for k in _member_applied(str(b["id"]), out):
            out.pop(k, None)
    return out


def declared_rule(b: dict) -> tuple[str | None, dict]:
    p = b.get("params") or {}
    rule = declared_writeoff(p)
    if rule and not declared_liquidation(p):
        return rule, {}
    held = rule_held(b)
    if not held:
        return None, {}
    for pick in (lambda v: v.get("from"), lambda v: v.get("held") if v.get("held") is not None else v.get("from")):
        was = {**p, **{k: pick(v) or "" for k, v in held.items()}}
        rule = declared_writeoff(was)
        if rule and not declared_liquidation(was):
            return rule, held
    return None, {}


def _rule_to(v: dict) -> str:
    from .label_issues import _safe
    return _safe(_rule_value(v.get("to")), 400)


def _rule_robot(held: dict, words: dict, key: str = "no_writeoffs_rule_robot") -> str:
    if not held:
        return ""
    what = " and ".join(WORDS["rule_to"].format(key=WORDS["rule_keys"].get(k, k),
                                                text=_clip(_rule_to(v), 80) or "(empty)")
                        for k, v in sorted(held.items()))
    at = max(float(v.get("at") or 0) for v in held.values())
    return words[key].format(what=what, date=time.strftime("%Y-%m-%d", time.gmtime(at)))


def _clip(s: str, n: int = TEXT_RULE_MAX) -> str:
    """Cut at a word (task_views.clip_words): the member reads these lines."""
    from .task_views import clip_words
    return clip_words(s, n)


def _finding(code: str, scope: str, numbers: dict, *, words: str | None = None, plain: dict | None = None,
             **fields: Any) -> dict:
    text = WORDS[words or code].format(**fields)
    key = words or code
    return {"id": f"{code}:{scope}", "code": code, "scope": scope, "item": ITEMS[code], "serious": code in SERIOUS,
            "text": text, "plain": WORDS_PLAIN[key].format(**{**fields, **(plain or {})}) if key in WORDS_PLAIN
            else text, "numbers": numbers, "sig": _sig(code, scope, numbers)}


def plain(x: dict) -> str:
    return str(x.get("plain") or x.get("text") or "")


def overdue(b: dict, a: dict) -> dict | None:
    try:
        from . import unsettled
        h, ms, u = unsettled.horizon(b), a.get("menus") or [], a.get("unsettled") or {}
        if not h or not ms:
            return None

        def count(rows: Any) -> tuple[int, int]:
            blank = sum(int(m.get("unknown") or 0) for m in rows)
            return blank, sum(int(m.get("deals") or 0) for m in rows) - blank
        late = [m for m, x in zip(ms, unsettled.mask([m.get("T") for m in ms], h)) if x]
        today = [m for m in ms if not m.get("T")]
        if u.get("h") == h:
            wait = int(u["deals"]) - int(u["labelled"]), int(u["labelled"])
        elif len(late) + len(today) == len(ms):
            return {"h": h, "deals": 0, "labelled": 0, "since": None}
        else:
            wait = count(late)
        first = min((m["T"] for m in ms if m.get("T") and count([m])[1]), default=0)
        older, known = (int(a.get(k) or 0) - n for k, n in zip(("unknown", "labelled"), count(ms)))
        early = 0 if known else older + count([m for m in ms if m.get("T") and m["T"] < first and m not in late])[0]
        deals, labelled = (int(a.get(k) or 0) - w - t for k, w, t in zip(("unknown", "labelled"), wait, count(today)))
        return {"h": h, "deals": max(0, deals - early), "labelled": labelled, "since": first if early else None}
    except Exception:
        return None


def _due_at(o: dict) -> str:
    h = _exact(o["h"])
    return f"T ≤ -{h}" if o.get("since") is None else f"T {_tn(o['since'])} to -{h}"


def _asked(b: dict, code: str) -> bool:
    """Whether the business's open question asks about a finding of this code (outcome_choice)."""
    from . import outcome_choice
    try:
        return any(x.get("code") == code for x in outcome_choice.asked_findings(b["id"]))
    except Exception:
        return False


def stated_methods(f: dict, ms: list[dict] | None = None) -> list[str]:
    if f.get("by") != "method":
        return []
    return [m["id"] for m in (f.get("methods") or [] if ms is None else ms)
            if m.get("always_sells") and int(m.get("deals") or 0) and m.get("id")]


ASSUMPTIONS_SAID = 3
ASSUMPTION_CHARS = 140


def _assumption_quotes(doc: dict, ids: list[str], keep: Any = None) -> list[str]:
    from . import label_issues, labels
    from .task_views import clip_words
    ids = [i for i in ids if i]
    if not ids:
        return []
    said = []
    for a in (doc.get("assumptions") if isinstance(doc.get("assumptions"), list) else []):
        if not isinstance(a, dict) or not (labels.assumed_methods({"methods": [{"id": i} for i in ids],
                                                                   "assumptions": [a]}) & set(ids)):
            continue
        if keep is not None and not keep(a):
            continue
        what = clip_words(label_issues._safe(a.get("stands_for") or a.get("id"), labels.SOURCE_TEXT_MAX),
                          ASSUMPTION_CHARS)
        if what:
            lean = WORDS["leans"].get(str(a.get("leans") or ""))
            said.append(f"“{what}”" + (f" ({lean})" if lean else ""))
    return list(dict.fromkeys(said))


def stated_always(b: dict, ids: list[str]) -> tuple[str, str]:
    from . import labels
    ids = [i for i in dict.fromkeys(ids or []) if i]
    if not ids:
        return "", ""
    doc = ((labels.latest(b["id"]) or {}).get("doc") or {}) if b.get("id") else {}
    said = _assumption_quotes(doc, ids)
    more = len(said) - ASSUMPTIONS_SAID
    shown = said[:ASSUMPTIONS_SAID]
    said_ids = [_said(i) for i in ids]
    names = said_ids[0] if len(ids) == 1 else ", ".join(said_ids[:-1]) + " and " + said_ids[-1]
    whose = WORDS["no_writeoffs_whose"]["one" if len(ids) == 1 else "several"]
    kw = {"methods": names, "s": "" if len(ids) > 1 else "s"}
    out = []
    for words in (WORDS, WORDS_PLAIN):
        lst = "; ".join(shown) + (words["no_writeoffs_more"].format(n=more, where=labels.REPORT_TITLE)
                                  if more > 0 else "")
        rest = words["no_writeoffs_resting"].format(whose=whose, s="s" if len(said) > 1 else "", list=lst) \
            if said else ""
        out.append(words["no_writeoffs_stated"].format(**kw, resting=rest))
    return out[0], out[1]


def compact_text(x: dict) -> str:
    text, st = str(x.get("text") or ""), str(x.get("stated_text") or "")
    lead = ""
    if x.get("stated") and st and text.endswith(st):
        lead, text = WORDS["no_writeoffs_steer"].format(methods=", ".join(_said(i) for i in x["stated"])), \
            text[:-len(st)]
    rr = str(x.get("robot_rule") or "")
    if rr and x.get("rule_steer") and rr in text:
        lead, text = str(x["rule_steer"]) + lead, text.replace(rr, "", 1)
    return lead + text


def _failed_declared(c: dict, words: dict) -> str:
    d = c.get("declared") if c.get("by") == "class" else None
    if not isinstance(d, dict):
        return ""
    from .labels import EVIDENCE_WORDS
    st = str(d.get("status") or "unproven")
    return words["method_failed_declared"].format(grade=EVIDENCE_WORDS.get(d.get("grade"), d.get("grade") or "?"),
                                                  status=WORDS["declared_status"].get(st, st),
                                                  dn=_exact(d.get("comparable") or 0))


def _declared_words(dec: dict | None) -> str:
    from .labels import EVIDENCE_WORDS
    if not dec:
        return ""
    eb, ea = dec.get("evidence_before") or {}, dec.get("evidence_after") or {}
    if len(eb) == 1 and set(eb) == set(ea):
        g = next(iter(eb))
        return WORDS["declared_both"].format(grade=WORDS["against"].get(g, g))
    return WORDS["declared_sides"].format(before=_mix({EVIDENCE_WORDS.get(k, k): v for k, v in eb.items()}),
                                          after=_mix({EVIDENCE_WORDS.get(k, k): v for k, v in ea.items()}))


def findings(b: dict, f: dict | None = None) -> list[dict]:
    f = f if f is not None else facts(b)
    if not f:
        return []
    out = []
    late = settled_part(b, f)
    until: list[str] = []
    tails: list[tuple[str, str]] = []

    def apart(code: str, n: Any) -> tuple[str, str]:
        """(the robot's, the member's) unsettled part of a finding judged on the settled menus — its own count among them left out when 0."""
        if not until:
            until.append(_until_first(b))
        k = int(n)
        return tuple(w["settled_apart"].format(u=_exact(int(late["labelled"])), until=_out(until[0], late.get("menus")),
                                               part=w["settled_apart_part"][code].format(n=_exact(k)) if k else "")
                     for w in (WORDS, WORDS_PLAIN))

    def whole(x: dict) -> dict:
        """A WHOLE_FINDINGS finding judged on the whole history, with what it counts of unsettled menus."""
        if not tails:
            tails.append(whole_tail(b, f.get("unsettled")))
        t, tp = tails[0]
        if t:
            x.update(text=x["text"] + t, plain=x["plain"] + tp, counted="whole")
        return x
    sp = f.get("split")
    if sp and float(sp.get("distance") or 0) >= SPLIT_MIN_DISTANCE:
        nb, na = sum(sp["before"].values()), sum(sp["after"].values())
        dec = sp.get("declared") if isinstance(sp.get("declared"), dict) else None
        out.append(_finding("split", "", {"distance": float(sp["distance"]), "menus_before": int(sp["menus_before"]),
                                          "menus_after": int(sp["menus_after"]), "deals_before": int(nb),
                                          "deals_after": int(na), "menu": str(sp["menu"])},
                            words="split_declared" if dec else "split_evidence" if sp.get("by") == "evidence"
                            else None, menu=sp["menu"],
                            T=_tn(sp.get("T")), before=_side(sp, "before"), after=_side(sp, "after"),
                            distance=_pct(sp["distance"]), mb=_exact(sp["menus_before"]),
                            ma=_exact(sp["menus_after"]), declared=_declared_words(dec),
                            ddist=_pct((dec or {}).get("distance"))))
        if dec:
            out[-1]["declares"] = ["split", *(f"before:{g}" for g in sorted(dec.get("evidence_before") or {})),
                                   *(f"after:{g}" for g in sorted(dec.get("evidence_after") or {}))]
    rule, held = declared_rule(b)
    if rule and f["tape"]:
        ms = [m for m in f["methods"] if m["written_off"] is not None]
        amb = sum(int(m["ambiguous"] or 0) for m in ms)
        n = sum(m["deals"] for m in ms) - amb
        sold = sum(int(m["sold"] or 0) for m in ms)
        unsold = sum(int(m["written_off"]) + int(m["partly"] or 0) for m in ms)
        over = f.get("overdue") or {}
        due = int(over.get("deals") or 0)
        few = due <= QUIET_SHARE * max(NO_WRITEOFF_MIN, int(over.get("labelled") or 0))
        if ms and n >= NO_WRITEOFF_MIN and sold > 0 and sold == n and unsold == 0 and due > 0 and (
                not few or _asked(b, "no_writeoffs")):
            stated = stated_methods(f, ms)
            st, st_plain = stated_always(b, stated)
            many = {"s": "" if due == 1 else "s", "have": "has" if due == 1 else "have"}
            x = _finding("no_writeoffs", "", {"deals": n, "sold": sold, "written_off": 0, "ambiguous": amb},
                         deals=_exact(n), rule=rule,
                         labellers=WORDS["no_writeoffs_by"]["method" if f["by"] == "method" else "class"]
                         .format(mix=_mix({m["id"] or "(no method)": int(m["sold"] or 0) for m in ms if m["sold"]})),
                         amb=WORDS["no_writeoffs_amb"].format(n=_exact(amb)) if amb else "", stated=st,
                         unsold=WORDS["no_writeoffs_unsold_stated" if stated else "no_writeoffs_unsold"],
                         due=WORDS["no_writeoffs_due"].format(n=_exact(due), at=_due_at(over), **many),
                         robot_rule=_rule_robot(held, WORDS),
                         plain={"amb": WORDS_PLAIN["no_writeoffs_amb"].format(n=_exact(amb)) if amb else "",
                                "due": _exact(due), **many,
                                "stated": st_plain, "robot_rule": _rule_robot(held, WORDS_PLAIN)})
            if stated:
                x.update(stated=stated, stated_text=st, stated_plain=st_plain)
            if held:
                x["declares"] = ["rule", *(f"{k}={_rule_to(v)[:80]}" for k, v in sorted(held.items()))]
                x.update(robot_rule=_rule_robot(held, WORDS),
                         rule_steer=_rule_robot(held, WORDS, "no_writeoffs_rule_steer"))
            out.append(x)
    from .profile_child import OTHER
    deals_of = {m["id"]: m["deals"] for m in f["methods"]}
    for mid, c in sorted(((f.get("checks") or {}).get("methods") or {}).items()):
        if c.get("status") != "failed" or not mid or mid == OTHER or not int(deals_of.get(mid) or 0):
            continue
        why = [WORDS["failed_why"][k].format(x=_pct({"recall": FAILED_RECALL, "sign": FAILED_SIGN,
                                                       "error": FAILED_ERROR}[k])) for k in c.get("why") or []]
        out.append(_finding("method_failed", mid,
                            {"comparable": int(c["comparable"]), "winners": int(c.get("winners") or 0),
                             "recall": c.get("recall"), "false_share": c.get("false_share"),
                             "sign_agree": c.get("sign_agree"), "median_error": c.get("median_error")},
                            method=_said(mid), n=_exact(c["comparable"]), against=_against(c), recall=_pct(c.get("recall")),
                            found=(WORDS["failed_found"].format(recall=_pct(c.get("recall")), both=_exact(c.get("both") or 0),
                                                                winners=_exact(c.get("winners") or 0))
                                   if int(c.get("winners") or 0) and c.get("recall") is not None
                                   else WORDS["failed_found_none"]),
                            falses=(WORDS["failed_falses"].format(false=_pct(c.get("false_share")))
                                    if c.get("false_share") is not None else WORDS["failed_falses_none"]),
                            both=_exact(c.get("both") or 0), winners=_exact(c.get("winners") or 0),
                            false=_pct(c.get("false_share")), sign=_pct(c.get("sign_agree")),
                            err=_signed(c.get("median_error")), why="; ".join(why),
                            of=WORDS["failed_error_of"] if f["checks"].get("by_result") else "",
                            deals=_exact(deals_of.get(mid) or 0), declared=_failed_declared(c, WORDS),
                            plain={"declared": _failed_declared(c, WORDS_PLAIN)}))
        if c.get("by") == "class" and isinstance(c.get("declared"), dict):
            out[-1]["declares"] = ["method_failed", f"grade:{c['declared'].get('grade')}",
                                   f"status:{c['declared'].get('status')}"]
    from .outcome_own import OWN_SIGN, _money, _ratio, contradicted
    for mid, c in sorted((((f.get("own") or {}).get("methods")) or {}).items()):
        if not contradicted(c) or not mid or mid == OTHER or not int(deals_of.get(mid) or 0):
            continue
        out.append(_finding("own_contradicted", mid,
                            {"compared": int(c["n"]), "agree": int(c.get("agree") or 0),
                             "sign_agree": float(c.get("sign_agree") or 0), "median_ratio": c.get("median_ratio")},
                            method=_said(mid), n=_exact(c["n"]), sign=_pct(c.get("sign_agree")),
                            agree=_exact(c.get("agree") or 0), min=_pct(OWN_SIGN),
                            realized=_money(c.get("realized"), f.get("currency")),
                            labelled=_money(c.get("labelled"), f.get("currency")), ratio=_ratio(c.get("median_ratio")),
                            deals=_exact(deals_of.get(mid) or 0)))
    pl = f.get("plausibility") if isinstance(f.get("plausibility"), dict) else None
    if pl and pl.get("fixed") and not pl.get("error"):
        for x in (ceiling_finding(pl), outlier_finding(pl, f)):
            if x:
                out.append(x)
    q = f.get("quantity") if isinstance(f.get("quantity"), dict) else None
    if q:
        by_l = int(q.get("ladders") or 0) >= QTY_MIN_DEALS and int(q.get("above") or 0) == 0
        by_t = bool(f.get("tape")) and q.get("tape_deals") is not None \
            and int(q["tape_deals"]) >= QTY_MIN_DEALS and int(q.get("tape_above") or 0) == 0
        if by_l or by_t:
            out.append(_quantity_finding(b, f, q, by_l, by_t))
        lw = late if _has_figures(late, "best_winners", "winners") else None
        lab, w, row = _settled_quantity(f, lw) if lw else (int(f.get("labelled") or 0),
                                                           int(q.get("best_winners") or 0), q.get("row_share"))
        if lab >= WINNERS_MIN and w / lab < WINNERS_SHARE:
            learn = "few" if w < WINNERS_FEW else "rare"
            said = apart("few_winners", lw["best_winners"]) if lw else ("", "")
            x = _finding("few_winners", "", {"labelled": lab, "winners": w, "share": w / lab,
                                             **({"unsettled": int(lw["labelled"])} if lw else {})},
                         winners=_exact(w), labelled=_exact(lab), share=_pct_fine(w / lab),
                         limit=_pct_fine(WINNERS_SHARE), row=_pct(row),
                         learn=WORDS["few_winners_learn"][learn], words="few_winners_settled" if lw else None,
                         late=said[0], plain={"learn": WORDS_PLAIN["few_winners_learn"][learn], "late": said[1]})
            if lw:
                x["counted"] = "settled"
            out.append(x if lw else whole(x))
    from . import fit_evidence
    gap = fit_evidence.coverage_gap(b)
    if gap:
        out.append(_finding("evidence_gap", "", {"menus": int(gap["menus"])}, gap=fit_evidence.gap_words(gap),
                            n=_exact(gap["menus"]), total=_exact(gap["history_menus"]),
                            k=_exact(gap["labelled_menus"])))
    ow = f.get("only_where") if isinstance(f.get("only_where"), dict) else None
    if ow and not ow.get("error"):
        cols = [c for c in ow.get("columns") or [] if _only_ok(c, ow)]
        if cols:
            out.append(_only_finding(f, ow, cols))
    lab, zero, share = f["labelled"], f["zero"], f.get("zero_share")
    lz = late if _has_figures(late, "zero") else None
    if lz:
        lab, zero = max(0, int(lab) - int(lz["labelled"])), max(0, int(zero) - int(lz["zero"]))
        share = zero / lab if lab else None
    if lab and zero >= ZERO_MIN and zero >= ZERO_SHARE * lab:
        x = _finding("zero_fill", "", {"zero": zero, "share": share,
                                       **({"unsettled": int(lz["labelled"])} if lz else {})},
                     zero=_exact(zero), share=_pct(share), words="zero_fill_settled" if lz else None,
                     late=apart("zero_fill", lz["zero"])[0] if lz else "")
        if lz:
            x["counted"] = "settled"
        out.append(x if lz else whole(x))
    out.sort(key=lambda x: (ORDER.index(x["code"]), x["scope"]))
    return out


WHOLE_FINDINGS = ("few_winners", "zero_fill")


def _settled_quantity(f: dict, lw: dict) -> tuple[int, int, float | None]:
    q = f.get("quantity") if isinstance(f.get("quantity"), dict) else {}
    lab = max(0, int(f.get("labelled") or 0) - int(lw["labelled"]))
    w = max(0, int(q.get("best_winners") or 0) - int(lw["best_winners"]))
    rw = q.get("row_winners")
    row = max(0, int(rw) - int(lw["winners"])) / lab if lab and isinstance(rw, int) else None
    return lab, w, row


_READ = object()


def _late(b: dict, part: Any) -> dict:
    try:
        from . import unsettled
        h = unsettled.horizon(b)
    except Exception:
        h = None
    if not h:
        return {"state": "none", "h": None, "part": None}
    try:
        from . import unsettled
        ok = isinstance(part, dict) and part.get("h") == h
        if unsettled.learned(b):
            return {"state": "learned", "h": h, "part": part if ok else None}
        return {"state": "known", "h": h, "part": part} if ok else {"state": "pending", "h": h, "part": None}
    except Exception:
        return {"state": "pending", "h": h, "part": None}


def whole_tail(b: dict, part: Any = _READ) -> tuple[str, str]:
    try:
        if part is _READ:
            from . import profile
            part = profile.audit_unsettled(b["id"])
        st = _late(b, part)
        if st["state"] == "pending":
            return WORDS["whole_tail_pending"], WORDS_PLAIN["whole_tail_pending"]
        n = int((st["part"] or {}).get("labelled") or 0) if st["state"] == "known" else 0
        if not n:
            return "", ""
        u, until = _exact(n), _out(_until_first(b), (st["part"] or {}).get("menus"))
        return WORDS["whole_tail"].format(u=u, until=until), WORDS_PLAIN["whole_tail"].format(u=u, until=until)
    except Exception:
        return "", ""


def settled_part(b: dict, f: dict | None) -> dict | None:
    try:
        st = _late(b, (f or {}).get("unsettled"))
        part = st["part"]
        return part if st["state"] == "known" and int(part.get("labelled") or 0) else None
    except Exception:
        return None


def _has_figures(part: dict | None, *keys: str) -> bool:
    return isinstance(part, dict) and all(isinstance(part.get(k), int) and not isinstance(part.get(k), bool)
                                          for k in ("labelled", *keys))


def _horizon(b: dict) -> int | None:
    """The business's write-off horizon (unsettled.horizon) — None without one, or unreadable."""
    try:
        from . import unsettled
        return unsettled.horizon(b)
    except Exception:
        return None


def _until_first(b: dict) -> str:
    try:
        from . import profile
        return profile.until_first(b["id"], profile.block(b["id"], b))
    except Exception:
        return ""


def _out(until: str, n: Any = 2) -> str:
    from . import unsettled
    return unsettled.out_until(until, n)


def _stay(until: str) -> str:
    return _out(until, 1).strip()


def _amt(v: Any) -> str:
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return "?"


def ceiling_raised(c: dict | None) -> bool:
    if not isinstance(c, dict) or c.get("why"):
        return False
    rows, chk = int(c.get("rows") or 0), int(c.get("checked") or 0)
    if rows < CEILING_MIN_ROWS or not chk:
        return False
    return rows / chk >= CEILING_ROW_SHARE or float(c.get("win_share") or 0) >= CEILING_WIN_SHARE


def outlier_raised(o: dict | None) -> bool:
    """Whether the implausible sales (the plausibility measure's `outliers`) are a finding: one at least, inside the windows of labelled rows carrying OUTLIER_WIN_SHARE of the winning-label profit."""
    if not isinstance(o, dict) or o.get("why"):
        return False
    return int(o.get("rows") or 0) > 0 and float(o.get("win_share") or 0) >= OUTLIER_WIN_SHARE


def _plaus_top(pl: dict) -> str:
    t = pl.get("top") if isinstance(pl.get("top"), dict) else {}
    return WORDS["plaus_top"].format(n=_exact(t.get("rows") or 0), share=_pct(t.get("share"))) \
        if t.get("share") is not None else ""


def ceiling_finding(pl: dict) -> dict | None:
    c = pl.get("ceiling")
    if not ceiling_raised(c):
        return None
    ex = "; ".join(WORDS["ceiling_example"].format(
        key=x.get("key"), menu=x.get("menu") if x.get("menu") is not None else "?", qty=_tn(x.get("qty")),
        cost=_amt(x.get("unit_cost")), ask=_amt(x.get("ask")), profit=_amt(x.get("profit")),
        ceil=_amt(x.get("ceiling"))) for x in (c.get("top") or [])[:3]) or "—"
    ms = c.get("methods") or {}
    ask = pl.get("ask") or "unit_price"
    return _finding("ceiling_breach", "",
                    {"rows": int(c["rows"]), "checked": int(c["checked"]), "win_share": float(c.get("win_share") or 0)},
                    rows=_exact(c["rows"]), checked=_exact(c["checked"]), share=_pct_fine(c.get("share")),
                    win_share=_pct(c.get("win_share")),
                    ask_word=WORDS["ceiling_ask"].get(ask, ask).format(ask=_amt((c.get("top") or [{}])[0].get("ask"))),
                    methods=WORDS["ceiling_methods"].format(mix=_mix({k or "(no method)": v for k, v in ms.items()}))
                    if ms else "", examples=ex, top=_plaus_top(pl))


def outlier_finding(pl: dict, f: dict) -> dict | None:
    from .profile_child import OUTLIER_COST, OUTLIER_SALES_MAX
    o = pl.get("outliers")
    if not outlier_raised(o):
        return None
    tops = o.get("top") or []
    ex = "; ".join(WORDS["outlier_example"].format(key=x.get("key"), price=_amt(x.get("price")),
                                                   x=_tn(x.get("multiple")), by=x.get("ref_by") or "unit_price",
                                                   ref=_amt(x.get("ref"))) for x in tops[:3]) or "—"
    tape = "sales.*"
    keys = int(o.get("keys") or 0)
    return _finding("sale_outlier", "",
                    {"rows": int(o["rows"]), "keys": keys, "win_share": float(o.get("win_share") or 0)},
                    rows=_exact(o["rows"]), checked=_exact(o.get("checked") or 0), tape=tape,
                    mult=_tn(pl.get("multiple") or 5), cmult=_tn(OUTLIER_COST), keys=_exact(keys),
                    s="" if keys == 1 else "s",
                    capped=WORDS["outlier_capped"].format(n=OUTLIER_SALES_MAX) if o.get("capped") else "",
                    labelled=_exact(o.get("labelled") or 0), win_share=_pct(o.get("win_share")), examples=ex,
                    plain={"example": ex.split("; ")[0]})


def _names(counts: dict[str, int]) -> str:
    ids = [k for k, _ in sorted(counts.items(), key=lambda kv: (-int(kv[1]), kv[0]))]
    said = [_said(i) or "(no method)" for i in ids[:3]]
    if len(ids) > 3:
        return ", ".join(said) + WORDS["names_more"].format(n=_exact(len(ids) - 3))
    return said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]


def _quantity_finding(b: dict, f: dict, q: dict, by_l: bool, by_t: bool) -> dict:
    by = "both" if by_l and by_t else "labels" if by_l else "tape"
    key = "tape_deals" if by == "tape" else "ladders"
    counts = {m["id"]: int((m.get("quantity") or {}).get(key) or 0) for m in f.get("methods") or []}
    counts = {k: v for k, v in counts.items() if v > 0}
    names = _names(counts) if counts and f.get("by") == "method" else ""
    menus = int(f.get("menus_total") or 0)
    assumed = []
    if names:
        from . import labels
        doc = ((labels.latest(b["id"]) or {}).get("doc") or {}) if b.get("id") else {}
        assumed = _assumption_quotes(doc, list(counts), keep=lambda a: bool(QTY_CAP_RE.search(
            f"{a.get('id') or ''} {a.get('stands_for') or ''}")))
    tape = {"sold": _exact(q.get("tape_deals") or 0), "units": _tn(q.get("tape_units") or 0)}
    sells_more = by == "labels" and bool(f.get("tape")) and int(q.get("tape_above") or 0) > 0
    from .p34 import DEEP_MENUS_MIN
    pieces = []
    for words in (WORDS, WORDS_PLAIN):
        lab = words["qty_labels"].format(ladders=_exact(q.get("ladders") or 0))
        what = (lab if by == "labels" else words["qty_tape"].format(**tape) if by == "tape" else
                words["qty_both"].format(labels=lab, **tape))
        few = (words["qty_menus"].format(menus=_exact(menus), min=DEEP_MENUS_MIN)
               if 0 < menus < DEEP_MENUS_MIN else "")
        why = (words["qty_why_tape"].format(n=_exact(q.get("tape_above") or 0), menus=few) if sells_more else
               words["qty_why"].format(menus=few))
        pieces.append({"methods": words["qty_methods"].format(names=names) if names else "", "what": what,
                       "why": why,
                       "assumed": words["qty_assumed"].format(list="; ".join(assumed)) if assumed else ""})
    return _finding("quantity_never_pays", "",
                    {"ladders": int(q.get("ladders") or 0), "above": int(q.get("above") or 0),
                     "tape_deals": int(q.get("tape_deals") or 0), "tape_above": int(q.get("tape_above") or 0),
                     "by": by}, **pieces[0], plain=pieces[1])


def _rng(v: Any) -> str:
    lo, hi = (v or [None, None])[:2]
    return (WORDS["only_range"]["one"].format(lo=_tn(lo)) if lo == hi else
            WORDS["only_range"]["span"].format(lo=_tn(lo), hi=_tn(hi)))


def _only_ok(c: Any, ow: dict) -> bool:
    from .profile_child import ONLY_MIN
    if not isinstance(c, dict) or not c.get("name"):
        return False
    if c.get("how") == "range":
        return int(c.get("n_lab") or 0) >= ONLY_MIN and int(c.get("n_blank") or 0) >= ONLY_MIN
    if c.get("how") == "known":
        return int(ow.get("labelled") or 0) >= ONLY_MIN and int(ow.get("blank") or 0) >= ONLY_MIN
    return False


def _only_finding(f: dict, ow: dict, cols: list[dict]) -> dict:
    from .label_issues import _safe
    c = cols[0]
    col = _safe(c["name"], 80)
    rng = c.get("how") == "range"
    key = "range" if rng else "known" if c.get("side") == "labelled" else "blank"
    nl = int(c.get("n_lab") or 0) if rng else int(ow.get("labelled") or 0)
    nb = int(c.get("n_blank") or 0) if rng else int(ow.get("blank") or 0)
    others = [_safe(x["name"], 80) for x in cols[1:]]
    n = len(others) + max(0, int(ow.get("n") or 0) - len(ow.get("columns") or []))
    shown = others[:ONLY_SAID]
    names = ", ".join(shown) + (", …" if n > len(shown) and shown else "…" if n > len(shown) else "")
    lab, blank = _rng(c.get("lab")), _rng(c.get("blank"))
    cond = WORDS["only_cond"][key].format(col=col, lab=lab)
    pieces = []
    for words in (WORDS, WORDS_PLAIN):
        pieces.append({"how": words["only_how"][key].format(nl=_exact(nl), nb=_exact(nb), col=col, lab=lab,
                                                            blank=blank),
                       "more": words["only_more"].format(n=_exact(n), s="" if n == 1 else "s",
                                                         v="s" if n == 1 else "", names=names) if n else ""})
    return _finding("only_where", "", {"columns": int(ow.get("n") or 0), "labelled": int(ow.get("labelled") or 0),
                                       "blank": int(ow.get("blank") or 0), "column": str(c["name"])[:60]},
                    cond=cond, menus=_exact(ow.get("menus") or 0), col=col, **pieces[0], plain=pieces[1])


NOT_JUDGED =("unnamed", "unread", "few", "own", "renamed")
RENAMED_SHARE = 0.5
RENAMED_IDS = 5


def _menu_t(m: dict) -> float | None:
    try:
        t = float(m.get("T"))
    except (TypeError, ValueError):
        return None
    return t if math.isfinite(t) else None


def _span(a: dict | None, t0: float, t1: float, *, after: bool = False) -> dict[str, int]:
    out: dict[str, int] = {}
    for m in (a or {}).get("menus") or []:
        t = _menu_t(m) if isinstance(m, dict) else None
        if t is None or (t <= t0 if after else not t0 <= t <= t1):
            continue
        for k, v in (m.get("methods") or {}).items():
            out[k] = out.get(k, 0) + int(v or 0)
    return out


def _kept(a: dict | None) -> list[float] | None:
    ts = [t for m in (a or {}).get("menus") or [] if isinstance(m, dict) and (t := _menu_t(m)) is not None]
    return [min(ts), max(ts)] if ts else None


def _totals(a: dict | None) -> dict[str, int]:
    return {str(k): int((v or {}).get("deals") or 0) for k, v in ((a or {}).get("methods") or {}).items()
            if isinstance(v, dict) and int(v.get("deals") or 0)}


def method_where(a: dict | None, mid: str) -> dict | None:
    if not isinstance(a, dict) or a.get("error") or not mid:
        return None
    deals = int(((a.get("methods") or {}).get(mid) or {}).get("deals") or 0)
    ts = [t for m in a.get("menus") or [] if isinstance(m, dict) and int((m.get("methods") or {}).get(mid) or 0)
          and (t := _menu_t(m)) is not None]
    if not ts and not deals:
        return None
    t0, t1 = (min(ts), max(ts)) if ts else (None, None)
    return {"deals": deals, "t0": t0, "t1": t1, "span": _span(a, t0, t1) if ts else {}, "totals": _totals(a),
            "kept": _kept(a), "by": a.get("by") or "class"}


def _then_now(a: dict, where: dict) -> tuple[dict[str, int], dict[str, int]] | None:
    kept = _kept(a)
    t0, t1 = where.get("t0"), where.get("t1")
    tot = where.get("totals") if isinstance(where.get("totals"), dict) else None
    capped = int(a.get("menus_total") or 0) > len(a.get("menus") or [])
    if t0 is not None and t1 is not None and (tot is None or not capped or (kept and float(t0) >= kept[0])):
        return ({str(k): int(v or 0) for k, v in (where.get("span") or {}).items()},
                _span(a, float(t0), float(t1)))
    if tot is None:
        return None
    k = where.get("kept") if isinstance(where.get("kept"), list) and len(where.get("kept")) == 2 else None
    newer = _span(a, float(k[1]), 0.0, after=True) if k else {}
    now = {m: max(0, v - newer.get(m, 0)) for m, v in _totals(a).items()}
    return {str(m): int(v or 0) for m, v in tot.items()}, now


def relabelled(a: dict | None, mid: str, where: dict | None, skip: Any = (), *,
               share: float = RENAMED_SHARE) -> dict | None:
    if not isinstance(a, dict) or a.get("error") or not isinstance(where, dict):
        return None
    try:
        tn = _then_now(a, where)
    except (KeyError, TypeError, ValueError):
        return None
    if tn is None:
        return None
    then, now = tn
    mine = then.get(mid, 0)
    lost = mine - now.get(mid, 0)
    if mine <= 0 or lost <= 0 or lost < mine * share:
        return None
    gain = {k: v - then.get(k, 0) for k, v in now.items() if k != mid and v > then.get(k, 0)}
    if not gain or sum(gain.values()) < lost * share:
        return None
    ids = [k for k, _v in sorted(gain.items(), key=lambda kv: (-kv[1], kv[0])) if k not in set(skip or ())]
    return {"ids": ids[:RENAMED_IDS], "more": max(0, len(ids) - RENAMED_IDS), "gained": int(sum(gain.values())),
            "mine": int(mine), "lost": int(lost), "by": a.get("by") or "class"}


WHERE_SLACK = 0.05


def where_now(a: dict | None, mid: str, where: dict | None) -> dict | None:
    if not isinstance(a, dict) or a.get("error"):
        return None
    if isinstance(where, dict):
        then = int(where.get("deals") or 0)
        now = int(((a.get("methods") or {}).get(mid) or {}).get("deals") or 0)
        if then and now < then * (1 - WHERE_SLACK):
            return None
    return method_where(a, mid)



SIDES = ("m", "s")


def _menu_key(m: dict) -> str | None:
    """A kept menu's key in a snapshot: its name (it stays as the history grows and its T shift), else its T."""
    if m.get("menu") not in (None, ""):
        return str(m["menu"])
    t = _menu_t(m)
    return None if t is None else f"T:{t!r}"


def _unit(a: dict | None) -> str:
    return "rows" if isinstance((a or {}).get("method_rows"), dict) else "deals"


POLICY_ID = " policy"


def _observed(policy: Any) -> bool:
    return str(policy or "").strip().lower() == "observed"


def _policy_of(a: dict, unit: str, policy: Any) -> str:
    return "observed" if _observed(policy) and unit == "rows" and isinstance(a.get("method_prows"), dict) else "all"


def _less(c: dict[str, int], pc: Any) -> dict[str, int]:
    """Counts `c` less the policy's rows `pc` (by id), those together as POLICY_ID."""
    pc = _ints(pc)
    out = {i: v - pc.get(i, 0) for i, v in c.items()}
    out = {i: v for i, v in out.items() if v > 0}
    if (t := sum(v for v in pc.values() if v > 0)):
        out[POLICY_ID] = t
    return out


def _hexint(v: Any) -> int:
    try:
        return int(str(v), 16)
    except ValueError:
        return 0


def _menu_side(m: dict, unit: str, side: str, policy: str) -> tuple[dict[str, int], dict[str, str]]:
    if side == "s":
        c = {str(i): int(v or 0) for i, v in (m.get("sprows") or {}).items() if int(v or 0) > 0}
        rk = {str(i): str(v) for i, v in m["sprk"].items()} if isinstance(m.get("sprk"), dict) else {}
        if policy == "observed" and c:
            c, rk = ({POLICY_ID: sum(c.values())},
                     {POLICY_ID: f"{sum(_hexint(v) for v in rk.values()) & 0xFFFFFFFF:08x}"})
        return c, rk
    src = m.get("rows") if unit == "rows" and isinstance(m.get("rows"), dict) else m.get("methods")
    rk, pk, pd_ = m.get("rk"), m.get("prows"), m.get("prk")
    c = {str(i): int(v or 0) for i, v in (src or {}).items() if int(v or 0) > 0}
    rk = {str(i): str(v) for i, v in rk.items()} if isinstance(rk, dict) else {}
    if policy == "observed" and isinstance(pk, dict) and pk:
        c = _less(c, pk)
        pd_ = pd_ if isinstance(pd_, dict) else {}
        rk = {i: f"{(_hexint(v) - _hexint(pd_.get(i, '0'))) & 0xFFFFFFFF:08x}" for i, v in rk.items() if c.get(i)}
        rk[POLICY_ID] = f"{sum(_hexint(v) for v in pd_.values()) & 0xFFFFFFFF:08x}"
    return c, rk


def _menu_counts(a: dict, *, every: bool = False, unit: str = "deals", side: str = "m",
                 policy: str = "all") -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for m in a.get("menus") or []:
        if isinstance(m, dict) and (k := _menu_key(m)) is not None:
            c = _menu_side(m, unit, side, policy)[0]
            if c or every:
                out[k] = c
    return out


def _menu_rk(a: dict, side: str = "m", policy: str = "all") -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for m in a.get("menus") or []:
        if isinstance(m, dict) and (k := _menu_key(m)) is not None:
            d = _menu_side(m, "rows", side, policy)[1]
            if d:
                out[k] = d
    return out


def _side_totals(a: dict, unit: str, side: str, policy: str = "all") -> dict[str, int]:
    if side == "s":
        t = {str(i): v for i, v in _ints(a.get("sale_spec")).items() if v > 0}
        return _less(t, t) if policy == "observed" else t
    if unit != "rows":
        return _totals(a)
    t = {i: v for i, v in _ints(a.get("method_rows")).items() if v}
    return _less(t, a.get("method_prows")) if policy == "observed" else t


def _newest_key(a: dict) -> str | None:
    """The key of the newest kept menu (the largest T) — None without one."""
    best: tuple[float, str] | None = None
    for m in a.get("menus") or []:
        if isinstance(m, dict) and (k := _menu_key(m)) is not None and (t := _menu_t(m)) is not None:
            if best is None or t > best[0]:
                best = (t, k)
    return best[1] if best else None


def snapshot(a: dict | None, policy: Any = "all") -> dict | None:
    if not isinstance(a, dict) or a.get("error") or not isinstance(a.get("methods"), dict):
        return None
    unit = _unit(a)
    pol = _policy_of(a, unit, policy)
    sales = {"menus": _menu_counts(a, unit=unit, side="s", policy=pol), "rk": _menu_rk(a, "s", pol),
             "totals": _side_totals(a, unit, "s", pol)} if unit == "rows" else None
    return {"by": a.get("by") or "class", "unit": unit, "policy": pol, "menus": _menu_counts(a, unit=unit, policy=pol),
            "rk": _menu_rk(a, "m", pol) if unit == "rows" else {}, "totals": _side_totals(a, unit, "m", pol),
            "sales": sales, "kept": _kept(a), "newest": _newest_key(a), "at": a.get("at")}


def _ranked(w: dict[str, int]) -> list[str]:
    return [k for k, _v in sorted(w.items(), key=lambda kv: (-kv[1], kv[0]))]


def _ints(d: Any) -> dict[str, int]:
    return {str(i): int(v or 0) for i, v in (d or {}).items()} if isinstance(d, dict) else {}


def _r0() -> dict:
    return {"lost": 0, "out": 0, "in": 0, "to": {}, "from": {}, "swap": 0, "sw": {}, "maybe_out": 0, "maybe_in": 0,
            "maybe_to": {}, "maybe_from": {}, "outside": 0}


def _acc0() -> dict:
    return {"m": {}, "sent": 0, "blanked": 0, "maybe_sent": 0, "maybe_blanked": 0}


_COUNTS = ("lost", "out", "in", "swap", "maybe_out", "maybe_in", "outside")
_IDS = ("to", "from", "sw", "maybe_to", "maybe_from")
_TOTALS = ("sent", "blanked", "maybe_sent", "maybe_blanked")


def _acc_add(acc: dict, more: dict | None) -> dict:
    """`more` (an accumulator: _pair's) added into `acc` — in place; `acc`."""
    for m, r in ((more or {}).get("m") or {}).items():
        x = acc["m"].setdefault(m, _r0())
        for k in _COUNTS:
            x[k] = int(x.get(k) or 0) + int(r.get(k) or 0)
        for k in _IDS:
            x.setdefault(k, {})
            for i, v in (r.get(k) or {}).items():
                x[k][i] = x[k].get(i, 0) + int(v or 0)
    for k in _TOTALS:
        acc[k] = int(acc.get(k) or 0) + int((more or {}).get(k) or 0)
    return acc


M32 = 0xFFFFFFFF


def _dig(rk: dict | None, i: str) -> int:
    return _hexint((rk or {}).get(i, "0")) & M32


def _proof(rows: int, digest: int, cand: dict[str, int], digs: dict[str, int]) -> list[str] | None:
    if rows <= 0:
        return None
    for i in sorted(cand):
        if cand[i] == rows and digs[i] == digest:
            return [i]
    if len(cand) > 1 and sum(cand.values()) == rows and (sum(digs[i] for i in cand) & M32) == digest:
        return sorted(cand)
    return None


def _pair(t: dict[str, int], n: dict[str, int], B: set[str], acc: dict, *, paired: bool = True,
          rt: dict | None = None, rn: dict | None = None, known: set[str] | None = None) -> set[str]:
    pol = max(0, n.get(POLICY_ID, 0) - t.get(POLICY_ID, 0))
    d = {i: n.get(i, 0) - t.get(i, 0) for i in {*t, *n} if i != POLICY_ID}
    up = {i: v for i, v in d.items() if v > 0}
    down = {i: -v for i, v in d.items() if v < 0}
    dig = isinstance(rt, dict) and isinstance(rn, dict)
    gain_d = {i: (_dig(rn, i) - _dig(rt, i)) & M32 for i in up} if dig else {}
    loss_d = {i: (_dig(rt, i) - _dig(rn, i)) & M32 for i in down} if dig else {}
    foreign = any(v > 0 for i, v in down.items() if i not in B)
    whole: set[str] = set()
    room, lroom = dict(up), dict(down)

    def take(pool: dict[str, int], ids, n: int, into: dict[str, int]) -> int:
        """`n` rows from the ids `ids` of `pool` (the most first), recorded in `into`: those not left blank."""
        sent_ = 0
        for i in sorted(ids, key=lambda i: (-pool[i], i)):
            k = min(pool[i], n)
            if k <= 0:
                continue
            pool[i] -= k
            n -= k
            into[i] = into.get(i, 0) + k
            sent_ += k if i not in B else 0
        return sent_

    for m in sorted(B):
        gainers = {i: v for i, v in room.items() if i != m and v > 0}
        out, cert = 0, []
        if paired and dig and gainers:
            ids = _proof(down.get(m, 0), loss_d.get(m, 0), gainers, gain_d) if down.get(m) else None
            if ids:
                out = down[m]
            elif t.get(m) and n.get(m, 0) > t[m] and _dig(rn, m) != _dig(rt, m):
                ids = _proof(t[m], _dig(rt, m), gainers, gain_d)
                if ids:
                    out = t[m]
                    whole.add(m)
            cert = ids or []
        if paired and not cert and down.get(m) and known is not None and (not dig or not foreign):
            cert = [i for i in gainers if i not in known]
            out = min(down[m], sum(gainers[i] for i in cert))
        if not (down.get(m) or up.get(m) or out):
            continue
        r = acc["m"].setdefault(m, _r0())
        lost = max(down.get(m, 0), out)
        maybe = 0
        if out:
            r["out"] += out
            acc["sent"] += take(room, cert, out, r["to"])
        if paired:
            rest = max(0, down.get(m, 0) - out)
            unsure = [i for i, v in room.items() if i != m and v > 0 and i not in cert and i not in B]
            maybe = min(rest, sum(room[i] for i in unsure))
            if maybe:
                r["maybe_out"] += maybe
                acc["maybe_sent"] += take(room, unsure, maybe, r["maybe_to"])
        gone = min(max(0, lost - out - maybe), pol)
        pol -= gone
        r["lost"] += lost - gone
        if up.get(m) and paired:
            losers = {i: v for i, v in lroom.items() if i != m and v > 0}
            ids = _proof(up[m], gain_d.get(m, 0), losers, loss_d) if dig and losers else None
            got = up[m] if ids else 0
            if got:
                r["in"] += got
                acc["blanked"] += take(lroom, ids, got, r["from"])
            unsure = [i for i, v in lroom.items() if i != m and v > 0 and i not in (ids or ()) and i not in B]
            mi = min(up[m] - got, sum(lroom[i] for i in unsure))
            if mi:
                r["maybe_in"] += mi
                acc["maybe_blanked"] += take(lroom, unsure, mi, r["maybe_from"])
    return whole


def _swaps(t: dict[str, int], n: dict[str, int], rt: dict | None, rn: dict | None, B: set[str], acc: dict,
           skip: set[str] = frozenset()) -> bool:
    if not isinstance(rt, dict) or not isinstance(rn, dict):
        return False
    hit = False
    for m in B:
        if m in skip or not t.get(m) or t.get(m) != n.get(m) or rt.get(m) == rn.get(m):
            continue
        with_ = [i for i in {*rt, *rn} if i not in B and i != POLICY_ID and rt.get(i) != rn.get(i)]
        if not with_:
            continue
        r = acc["m"].setdefault(m, _r0())
        r["swap"] += 1
        for i in with_:
            r["sw"][i] = r["sw"].get(i, 0) + 1
        hit = True
    return hit


def _outside(t: dict[str, int], n: dict[str, int], B: set[str], acc: dict) -> None:
    for m in B:
        if (v := abs(n.get(m, 0) - t.get(m, 0))):
            r = acc["m"].setdefault(m, _r0())
            r["outside"] += v


def _side0(snap: dict | None, side: str) -> dict | None:
    """The basis of one side of a snapshot: {menus, rk, totals} — None when the snapshot has none (sales counted in deals)."""
    snap = snap if isinstance(snap, dict) else {}
    if side == "s":
        s = snap.get("sales")
        return s if isinstance(s, dict) else None
    return {"menus": snap.get("menus"), "rk": snap.get("rk"), "totals": snap.get("totals")}


def _known(snap: dict | None, side: str) -> set[str]:
    base = _side0(snap, side) or {}
    out = {i for i, v in _ints(base.get("totals")).items() if v > 0}
    for c in (base.get("menus") or {}).values():
        out |= {i for i, v in _ints(c).items() if v > 0}
    return out


def _roll_side(base: dict) -> dict:
    menus = {str(k): _ints(c) for k, c in (base.get("menus") or {}).items() if isinstance(c, dict)}
    inm: dict[str, int] = {}
    for c in menus.values():
        for i, v in c.items():
            inm[i] = inm.get(i, 0) + v
    rk = {str(k): dict(v) for k, v in (base.get("rk") or {}).items() if isinstance(v, dict)}
    return {"menus": menus, "rk": rk, "rem": {i: max(0, v - inm.get(i, 0)) for i, v in _ints(base.get("totals")).items()},
            "acc": _acc0()}


def roll_of(snap: dict | None) -> dict:
    snap = snap if isinstance(snap, dict) else {}
    out = _roll_side(_side0(snap, "m") or {})
    s = _side0(snap, "s")
    return {**out, "unit": snap.get("unit") or "deals", "policy": snap.get("policy") or "all",
            "newest": snap.get("newest"), "sales": _roll_side(s) if s is not None else None}


def _window_keys(a: dict, window: int | None) -> tuple[set[str] | None, bool]:
    if window is None:
        return None, True
    keys = [k for m in a.get("menus") or [] if isinstance(m, dict) and (k := _menu_key(m)) is not None]
    total = max(int(a.get("menus_total") or 0), len(keys))
    if window >= total:
        return None, True
    return (set(keys[-window:]) if window > 0 else set()), window > len(keys)


def _walk(a: dict, ref: dict, B: set[str], *, unit: str, side: str, limited: bool, policy: str = "all",
          known: set[str] | None = None, window: int | None = None) -> dict:
    now_all = _menu_counts(a, every=True, unit=unit, side=side, policy=policy)
    rk_now = _menu_rk(a, side, policy) if unit == "rows" else {}
    sent_keys, pool_sent = _window_keys(a, window)
    acc, menus, rk = _acc0(), {}, {}
    rem_ref = dict(_ints(ref.get("rem")))
    ref_menus = {str(k): _ints(c) for k, c in (ref.get("menus") or {}).items() if isinstance(c, dict)}
    rk_ref = ref.get("rk") if isinstance(ref.get("rk"), dict) else {}
    for k, r in ref_menus.items():
        if k in now_all:
            n = now_all[k]
            into = acc if sent_keys is None or k in sent_keys else _acc0()
            if into is not acc:
                _outside(r, n, B, acc)
            whole = _pair(r, n, B, into, rt=rk_ref.get(k), rn=rk_now.get(k), known=known)
            swapped = _swaps(r, n, rk_ref.get(k), rk_now.get(k), B, into, whole)
            hold = swapped or bool(whole) or any(n.get(i, 0) < v for i, v in r.items())
            menus[k] = r if hold else n
            if (rk_ref.get(k) if hold else rk_now.get(k)):
                rk[k] = rk_ref.get(k) if hold else rk_now.get(k)
        else:
            for i, v in r.items():
                rem_ref[i] = rem_ref.get(i, 0) + v
    for k, n in now_all.items():
        if k not in ref_menus and n:
            menus[k] = n
            if rk_now.get(k):
                rk[k] = rk_now[k]
    kept_now: dict[str, int] = {}
    for c in now_all.values():
        for i, v in c.items():
            kept_now[i] = kept_now.get(i, 0) + v
    rem_now = {i: max(0, v - kept_now.get(i, 0)) for i, v in _side_totals(a, unit, side, policy).items()}
    pool = _acc0()
    if pool_sent:
        _pair(rem_ref, rem_now, B, pool, paired=not limited, known=known)
    else:
        _outside(rem_ref, rem_now, B, pool)
    _acc_add(acc, pool)
    return {"acc": acc, "pool": pool, "menus": menus, "rk": rk, "rem": rem_now}


def _roll(snap: dict, roll: Any) -> dict:
    return roll if isinstance(roll, dict) and isinstance(roll.get("menus"), dict) else roll_of(snap)


def _measurable(a: Any, snap: Any) -> bool:
    return isinstance(a, dict) and not a.get("error") and isinstance(snap, dict) and \
        not ((snap.get("unit") or "deals") == "rows" and _unit(a) != "rows")


def _pol(snap: dict, roll: dict) -> str:
    return "observed" if _observed(roll.get("policy") or snap.get("policy")) else "all"


def known_ids(snap: dict | None) -> set[str]:
    return _known(snap, "m") | _known(snap, "s")


def _walks(a: dict, snap: dict, roll: dict, B: set[str], window: int | None = None) -> tuple[dict, dict | None, bool]:
    unit = roll.get("unit") or snap.get("unit") or "deals"
    pol = _pol(snap, roll)
    limited = bool(roll.get("newest")) and str(roll["newest"]) not in _menu_counts(a, every=True)
    known = known_ids(snap)
    wm = _walk(a, roll, B, unit=unit, side="m", limited=limited, policy=pol, known=known, window=window)
    s = roll.get("sales")
    ws = _walk(a, s, B, unit=unit, side="s", limited=limited, policy=pol, known=known,
               window=None) if isinstance(s, dict) else None
    return wm, ws, limited


def blank_roll(a: dict | None, snap: dict | None, blank: Any, roll: Any = None, *,
               window: int | None = None) -> dict | None:
    if not _measurable(a, snap):
        return None
    roll = _roll(snap, roll)
    wm, ws, _lim = _walks(a, snap, roll, {str(x) for x in blank or ()}, window)

    def side(w: dict, was: dict) -> dict:
        return {"menus": w["menus"], "rk": w["rk"], "rem": w["rem"],
                "acc": _acc_add(_acc_add(_acc0(), was.get("acc")), w["pool"])}
    return {**side(wm, roll), "unit": roll.get("unit") or snap.get("unit") or "deals", "policy": _pol(snap, roll),
            "newest": _newest_key(a) or roll.get("newest"),
            "sales": side(ws, roll["sales"]) if ws is not None else None}


def _side_out(acc: dict, B: set[str], then_t: dict[str, int], now_t: dict[str, int], *, sales: bool,
              known: set[str]) -> tuple[dict, bool]:
    out, change = {}, False
    for m in sorted(B):
        r = {**_r0(), **(acc["m"].get(m) or {})}
        then, now = then_t.get(m, 0), now_t.get(m, 0)
        if not then and not now and not r["in"] and not r["maybe_in"]:
            continue
        maybe_out = int(r.get("maybe_out") or 0)
        dropped = max(0, r["lost"] - r["out"] - maybe_out)
        to = _ranked(r["to"]) if r["out"] else []
        with_ = _ranked(r["sw"]) if r["swap"] else []
        x = {"then": then, "now": now, "out": r["out"], "to": to, "in": r["in"],
             "from": _ranked(r["from"]) if r["in"] else [], "dropped": dropped, "absent": bool(then and not now),
             "swapped": int(r["swap"]), "with": with_, "maybe_out": maybe_out,
             "maybe_to": _ranked(r["maybe_to"]) if maybe_out else [], "maybe_in": int(r.get("maybe_in") or 0),
             "maybe_from": _ranked(r["maybe_from"]) if r.get("maybe_in") else [],
             "outside": int(r.get("outside") or 0),
             "new": [i for i in dict.fromkeys([*to, *with_]) if i not in known]}
        if sales:
            x["dropped"], x["absent"] = 0, False
        out[m] = x
        slack = WHERE_SLACK * max(then, 1)
        if r["out"] or r["in"] or r["swap"] or x["maybe_in"] > slack or \
                (not sales and (dropped + maybe_out > WHERE_SLACK * then or (then and not now))) or \
                (sales and maybe_out > WHERE_SLACK * then):
            change = True
    return out, change


def blank_changes(a: dict | None, snap: dict | None, blank: Any, roll: Any = None, *,
                  window: int | None = None) -> dict | None:
    if not _measurable(a, snap):
        return None
    B = {str(x) for x in blank or ()}
    roll = _roll(snap, roll)
    unit = roll.get("unit") or snap.get("unit") or "deals"
    wm, ws, limited = _walks(a, snap, roll, B, window)
    acc = _acc_add(wm["acc"], roll.get("acc"))
    pol = _pol(snap, roll)
    out, change = _side_out(acc, B, _ints((_side0(snap, "m") or {}).get("totals")),
                            _side_totals(a, unit, "m", pol), sales=False, known=known_ids(snap))
    sales, s_acc = {}, _acc0()
    if ws is not None:
        s_acc = _acc_add(ws["acc"], (roll.get("sales") or {}).get("acc"))
        sales, s_change = _side_out(s_acc, B, _ints((_side0(snap, "s") or {}).get("totals")),
                                    _side_totals(a, unit, "s", pol), sales=True, known=known_ids(snap))
        change = change or s_change
    return {"unit": unit, "blank": sorted(B), "methods": out, "sales": sales, "sent": int(acc["sent"]),
            "blanked": int(acc["blanked"]), "maybe_sent": int(acc.get("maybe_sent") or 0),
            "maybe_blanked": int(acc.get("maybe_blanked") or 0), "sales_sent": int(s_acc["sent"]),
            "sales_blanked": int(s_acc["blanked"]), "sales_maybe_sent": int(s_acc.get("maybe_sent") or 0),
            "sales_maybe_blanked": int(s_acc.get("maybe_blanked") or 0), "by": a.get("by") or "class",
            "change": change, "limited": bool(limited)}


def _touched(x: dict) -> bool:
    return bool(x["out"] or x["in"] or x["dropped"] or x["absent"] or x.get("swapped") or x.get("maybe_out")
                or x.get("maybe_in"))


def _sig_side(d: dict | None) -> dict:
    ms = {}
    for m, x in (d or {}).items():
        if _touched(x):
            ms[m] = {"then": x["then"], "out": x["out"], "to": sorted(x["to"]), "in": x["in"],
                     "from": sorted(x["from"]), "dropped": x["dropped"], "absent": bool(x["absent"]),
                     "swapped": bool(x.get("swapped")), "with": sorted(x.get("with") or []),
                     "maybe_out": int(x.get("maybe_out") or 0), "maybe_to": sorted(x.get("maybe_to") or []),
                     "maybe_in": int(x.get("maybe_in") or 0), "maybe_from": sorted(x.get("maybe_from") or [])}
    return ms


_SIG_TOTALS = ("sent", "blanked", "maybe_sent", "maybe_blanked", "sales_sent", "sales_blanked", "sales_maybe_sent",
               "sales_maybe_blanked")


def blank_sig(c: dict | None) -> dict:
    c = c or {}
    return {"m": _sig_side(c.get("methods")), "s": _sig_side(c.get("sales")),
            **{k: int(c.get(k) or 0) for k in _SIG_TOTALS}}


def _near(x: int, y: int) -> bool:
    """Two counts the member reads alike: both none, or apart by WHERE_SLACK of the larger at most."""
    return (x == 0) == (y == 0) and abs(x - y) <= WHERE_SLACK * max(x, y)


def blank_differs(c: dict | None, said: Any) -> bool:
    if c is None:
        return False
    if not isinstance(said, dict) or not isinstance(said.get("m"), dict):
        return True
    s = blank_sig(c)
    for k in _SIG_TOTALS:
        if not _near(s[k], int(said.get(k) or 0)):
            return True
    z = {"then": 0, "out": 0, "to": [], "in": 0, "from": [], "dropped": 0, "absent": False, "swapped": False,
         "with": [], "maybe_out": 0, "maybe_to": [], "maybe_in": 0, "maybe_from": []}
    for side in ("m", "s"):
        now_s, was_s = s[side], said.get(side) if isinstance(said.get(side), dict) else {}
        for m in {*now_s, *was_s}:
            x, y = {**z, **(now_s.get(m) or {})}, {**z, **(was_s.get(m) or {})}
            if any(sorted(x[k]) != sorted(y[k]) for k in ("to", "from", "with", "maybe_to", "maybe_from")) or \
                    bool(x["absent"]) != bool(y["absent"]) or bool(x["swapped"]) != bool(y["swapped"]) or \
                    any(not _near(int(x[k]), int(y[k])) for k in ("out", "in", "maybe_out", "maybe_in")) or \
                    abs(int(x["dropped"]) - int(y["dropped"])) > WHERE_SLACK * max(int(x["then"]), int(y["then"]), 1):
                return True
    return False


def told_differs(a: dict | None, snap: dict | None, blank: Any, roll: Any, told: Any, *,
                 window: int | None = None, c: dict | None = None) -> bool:
    if not isinstance(told, dict):
        return True
    c = blank_changes(a, snap, blank, roll, window=window) if c is None else c
    if not blank_differs(c, told.get("said")):
        return False
    every = told.get("said_all")
    if not isinstance(every, dict) or not isinstance(every.get("m"), dict):
        return True
    return blank_differs(blank_changes(a, snap, blank, roll, window=None), every)


def told_seen(a: dict | None, snap: dict | None, blank: Any, roll: Any, told: Any, *,
              window: int | None = None, c: dict | None = None) -> dict | None:
    seen = told.get("seen") if isinstance(told, dict) else None
    if not isinstance(seen, list) or not seen:
        return None
    c = blank_changes(a, snap, blank, roll, window=window) if c is None else c
    if c is None:
        return None
    every_c: list = []
    for s in reversed(seen):
        if not isinstance(s, dict) or not isinstance(s.get("said"), dict):
            continue
        if not blank_differs(c, s["said"]):
            return s
        every = s.get("said_all")
        if not isinstance(every, dict) or not isinstance(every.get("m"), dict):
            continue
        if not every_c:
            every_c.append(blank_changes(a, snap, blank, roll, window=None))
        if not blank_differs(every_c[0], every):
            return s
    return None


QUIET_SHARE = 0.01


def blank_quiet(a: dict | None, snap: dict | None, roll: Any, c: dict | None, blank: Any,
                window: int | None = None) -> tuple[int, int] | None:
    if not isinstance(c, dict) or not _measurable(a, snap) or c.get("by") == "class" or c.get("limited"):
        return None
    if any(x.get("swapped") for x in c["methods"].values()) or \
            any(x["out"] + x["maybe_out"] > WHERE_SLACK * x["then"]
                for d in (c["methods"], c["sales"]) for x in d.values()):
        return None
    B, roll = {str(x) for x in blank or ()}, _roll(snap, roll)
    unit, pol = roll.get("unit") or snap.get("unit") or "deals", _pol(snap, roll)
    keys, pool = _window_keys(a, window)
    if keys is None:
        totals = [_side_totals(a, unit, "m", pol)]
    elif pool:
        return None
    else:
        totals = [n for k, n in _menu_counts(a, unit=unit, policy=pol).items() if k in keys]

    def sent(counts: list[dict[str, int]]) -> int:
        return sum(v for t in counts for i, v in t.items() if i not in B and i != POLICY_ID)
    base = sent(totals)
    n, sales = (sum(int(c.get(side + k) or 0) for k in _TOTALS) for side in ("", "sales_"))
    if not base or n > QUIET_SHARE * base or sales > QUIET_SHARE * sent([_side_totals(a, unit, "s", pol)]):
        return None
    return n, base


def renamed_detail(rel: dict) -> str:
    """The ids that label a renamed method's deals now, in words (not_judged's `detail`)."""
    from .label_issues import _safe
    ids = [_safe(i, 60) for i in rel.get("ids") or []]
    names = ", ".join(ids) + (WORDS["renamed_more"].format(n=rel["more"]) if rel.get("more") else "")
    return WORDS["renamed_class"].format(ids=names) if rel.get("by") == "class" else names


def not_judged(f: dict | None, x: dict, a: dict | None = None) -> dict | None:
    from .outcome_own import OWN_MIN
    code, mid = x.get("code"), str(x.get("scope") or "")
    if not f or not mid or code not in ("method_failed", "own_contradicted"):
        return None
    if not any(isinstance(m, dict) and m.get("id") == mid and int(m.get("deals") or 0)
               for m in (f.get("methods") if isinstance(f.get("methods"), list) else [])):
        rel = relabelled(a, mid, x.get("where"))
        return {"why": "renamed", "n": rel["gained"], "detail": renamed_detail(rel), "ids": rel["ids"],
                "by": rel["by"]} if rel else None
    if code == "method_failed":
        ch = f.get("checks")
        if not isinstance(ch, dict):
            return {"why": "unnamed", "n": 0, "detail": ""}
        if ch.get("error"):
            return {"why": "unread", "n": 0, "detail": _clip(" ".join(str(ch["error"]).split()), 160)}
        c = (ch.get("methods") or {}).get(mid) or {}
        n = int(c.get("comparable") or 0)
        return None if n >= MIN_COMPARABLE else {"why": "few", "n": n, "detail": ""}
    if code == "own_contradicted":
        c = (((f.get("own") or {}).get("methods")) or {}).get(mid) or {}
        n = int(c.get("n") or 0)
        return None if n >= OWN_MIN else {"why": "own", "n": n, "detail": ""}
    return None


def unnamed_since(bid: str) -> float | None:
    """When the labels reports stopped naming a cross-check table: the time of the oldest report of the newest run of reports without `cross_check` — None when the newest names one (or there is none)."""
    since = None
    for r in db.q("SELECT at, CASE WHEN json_valid(doc) THEN json_type(doc, '$.cross_check') END AS cc "
                  "FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT 500", (bid,)):
        if r["cc"] is not None and r["cc"] != "null":
            break
        since = r["at"]
    return float(since) if since else None


def check_lines(b: dict, f: dict | None = None) -> list[dict]:
    return [{"item": x["item"], "code": CHECK_PREFIX + x["code"], "text": x["text"]} for x in findings(b, f)]


def check_facts(b: dict, f: dict | None = None, *, current: bool = True) -> dict:
    f = f if f is not None else facts(b)
    if not f:
        st = state(b)
        return {"state": st["state"], "why": st["why"]}
    sp = f.get("split")
    out = {"state": "measured", "at": f["at"], "deals": f["deals"], "labelled": f["labelled"],
           "unknown": f["unknown"], "share": f["labelled_share"], "split": None, "findings": None, "serious": None,
           "current": bool(current)}
    if current:
        fs = findings(b, f)
        out.update(split={"menu": str(sp["menu"])[:40], "T": sp.get("T"), "distance": sp["distance"]}
                   if _is_split(sp) else None,
                   findings=len(fs), serious=sum(1 for x in fs if x["serious"]))
    late = unsettled_line(b, f)
    if late:
        out["unsettled"] = late
    return out


def _is_split(sp: Any) -> bool:
    """A stored split that is a change of kind (SPLIT_MIN_DISTANCE: a smaller one is the best cut of a history without one — the card, the chart, the digest and the check draw only this)."""
    return isinstance(sp, dict) and float(sp.get("distance") or 0) >= SPLIT_MIN_DISTANCE


def chart_split(bid: str, menus: list, a: dict | None = None) -> dict | None:
    from . import profile
    sp = a.get("split") if isinstance(a, dict) else profile.audit_split(bid)
    if not sp or float(sp.get("distance") or 0) < SPLIT_MIN_DISTANCE or not isinstance(sp.get("before"), dict):
        return None
    menu = str(sp.get("menu"))
    ids = [str(m) for m in menus]
    if menu not in ids:
        return None
    line = split_line(sp)
    return {"i": ids.index(menu), "menu": menu, "T": sp.get("T"), "label": WORDS_UI["mark_label"].format(menu=menu),
            "tip": WORDS_UI["mark_tip"].format(menu=menu, line=line)}



def _method_value(m: dict, tape: bool) -> str:
    bits = [WORDS_UI["m_share"].format(share=_pct(m["share"]), deals=_count(m["deals"])),
            WORDS_UI["m_class"].format(cls=m["class"] or "?")]
    if m.get("confidence"):
        bits.append(WORDS_UI["m_confidence"].format(c=m["confidence"]))
    if m.get("exit_evidence"):
        from .labels import EVIDENCE_WORDS
        bits.append(WORDS_UI["m_exit"].format(grade=EVIDENCE_WORDS.get(m["exit_evidence"], m["exit_evidence"])))
    if m.get("always_sells"):
        bits.append(WORDS_UI["m_always"])
    if tape and m.get("written_off") is not None:
        bits.append(WORDS_UI["m_sold"].format(sold=_count(m["sold"]), partly=_count(m["partly"]),
                                              wo=_count(m["written_off"])))
        if m["first_share"] is not None and m["first_share"] >= FIRST_DAY_FACT:
            bits.append(WORDS_UI["m_first"].format(share=_pct(m["first_share"]), d=_tn(m["first_min"])))
    bits.append(WORDS_UI["m_winners"].format(share=_pct(m["winners_share"])))
    if m.get("median_return") is not None:
        bits.append(WORDS_UI["m_return"].format(r=_signed(m["median_return"])))
    line = check_line(m.get("check"))
    if line:
        bits.append(WORDS_UI["m_check"].format(status=check_status(m["check"]), line=line))
    if (m.get("own") or {}).get("line"):
        from .outcome_own import WORDS_UI as OWN_UI
        bits.append(OWN_UI["m_own"].format(line=m["own"]["line"]))
    q = m.get("quantity") or {}
    if q.get("best_share") is not None and _pct(q["best_share"]) != _pct(m.get("winners_share")):
        bits.append(WORDS_UI["m_best"].format(share=_pct(q["best_share"])))
    if int(q.get("ladders") or 0) > 0:
        bits.append(WORDS_UI["m_ladder"].format(above=_count(q.get("above")), ladders=_count(q["ladders"])))
    if tape and int(q.get("tape_deals") or 0) > 0 and int(q.get("tape_above") or 0) == 0:
        bits.append(WORDS_UI["m_units"].format(above=_count(0), sold=_count(q["tape_deals"])))
    return " · ".join(bits)


def fact_lines(b: dict, f: dict | None = None) -> list[tuple[str, str]]:
    from . import profile
    f = f if f is not None else facts(b)
    if not f:
        return [(WORDS_UI["fact_deals"], state(b)["why"])]
    out = [(WORDS_UI["fact_deals"], WORDS_UI["fact_deals_value"].format(
        labelled=_count(f["labelled"]), deals=_count(f["deals"]), share=_pct(f["labelled_share"]),
        unknown=_count(f["unknown"])))]
    late = unsettled_line(b, f)
    if late:
        out.append((WORDS_UI["fact_unsettled"], late))
    out.append((WORDS_UI["fact_sources"], " · ".join(profile.split(f["classes"]))))
    key = "fact_method" if f["by"] == "method" else "fact_class"
    for m in f["methods"]:
        out.append((WORDS_UI[key].format(id=m["id"] or "(no method)"), _method_value(m, f["tape"])))
    out.append((WORDS_UI["fact_quantity"], quantity_line(f, settled_part(b, f))))
    sp = f.get("split")
    if sp:
        out.append((WORDS_UI["fact_split"], split_line(sp)) if _is_split(sp) else
                   (WORDS_UI["fact_nosplit"], split_line(sp, "fact_nosplit_value")))
    if f["menus_total"]:
        out.append((WORDS_UI["fact_unknown"], WORDS_UI["fact_unknown_value"].format(
            k=_exact(f["menus_with_unknown"]), menus=_exact(f["menus_total"]), first=f["first_unknown_menu"],
            last=f["last_unknown_menu"]) if f["menus_with_unknown"] else
            WORDS_UI["fact_unknown_none"].format(menus=_exact(f["menus_total"]))))
    out.append((WORDS_UI["fact_only"], only_line(f)))
    if isinstance(f.get("plausibility"), dict):
        out.append((WORDS_UI["fact_plaus"], plaus_line(f["plausibility"])))
    ch = f.get("checks")
    if ch:
        out.append((WORDS_UI["fact_checks"], _checks_value(ch)))
        known = {m["id"] for m in f["methods"]}
        for mid, c in (ch.get("methods") or {}).items():
            line = check_line(c)
            if mid not in known and line:
                out.append((WORDS_UI["fact_method"].format(id=mid),
                            WORDS_UI["m_check"].format(status=check_status(c), line=line)))
    own = f.get("own")
    if own:
        from .outcome_own import WORDS_UI as OWN_UI
        out.append((OWN_UI["fact"], own["line"]))
        known = {m["id"] for m in f["methods"]}
        for mid, c in (own.get("methods") or {}).items():
            if mid not in known and c.get("line"):
                out.append((WORDS_UI["fact_method"].format(id=mid), OWN_UI["m_own"].format(line=c["line"])))
        for x in own.get("assumptions") or []:
            out.append((OWN_UI["assumptions"], x["line"]))
    s = f["sales"]
    out.append((WORDS_UI["fact_tape"],
                WORDS_UI["fact_tape_value"].format(matched=_count(s["matched"]), rows=_count(s["rows"]),
                                                   unlabelled=_count(s["unlabelled"]),
                                                   more="".join(WORDS_UI[f"fact_tape_{w}"].format(n=_count(s[k]))
                                                                for w, k in (("several", "several"),
                                                                             ("amb", "ambiguous")) if s.get(k)))
                if f["tape"] else
                WORDS["tape_unread"].format(why=f["tape_why"]) if f.get("tape_why") else WORDS["no_tape"]))
    return out


def plaus_line(pl: dict) -> str:
    """The labels against the exit's own ask in one line (the fact line, the file, the portfolio review's dossier)."""
    if pl.get("error"):
        return WORDS_UI["only_failed"].format(why=str(pl["error"])[:300])
    c, o = pl.get("ceiling") or {}, pl.get("outliers") or {}
    ceil = (WORDS_UI["fact_plaus_ceiling"].format(rows=_exact(c.get("rows") or 0), checked=_exact(c.get("checked") or 0),
                                                  win=_pct(c.get("win_share")))
            if not c.get("why") else c["why"])
    sales = (WORDS_UI["fact_plaus_sales"].format(rows=_exact(o.get("rows") or 0), checked=_exact(o.get("checked") or 0),
                                                 win=_pct(o.get("win_share")))
             if not o.get("why") else o["why"])
    t = pl.get("top") if isinstance(pl.get("top"), dict) else {}
    top = WORDS_UI["fact_plaus_top"].format(share=_pct(t.get("share"))) if t.get("share") is not None else ""
    return f"{ceil} · {sales}{top}"


def quantity_line(f: dict, late: dict | None = None) -> str:
    q = f.get("quantity")
    if not isinstance(q, dict):
        return WORDS_UI["fact_quantity_none"]
    tape = (WORDS_UI["fact_quantity_tape"].format(above=_exact(q.get("tape_above") or 0),
                                                  sold=_exact(q.get("tape_deals") or 0),
                                                  units=_tn(q.get("tape_units") or 0))
            if f.get("tape") and q.get("tape_deals") is not None else "")
    settled = ""
    if _has_figures(late, "best_winners", "winners"):
        lab, w, row = _settled_quantity(f, late)
        settled = WORDS_UI["fact_quantity_settled"].format(best=_pct(w / lab) if lab else _pct(None), row=_pct(row),
                                                           labelled=_exact(lab), u=_exact(int(late["labelled"])))
    return WORDS_UI["fact_quantity_value"].format(
        ladders=_exact(q.get("ladders") or 0), above=_exact(q.get("above") or 0),
        above_menus=_exact(q.get("above_menus") or 0), menus=_exact(f.get("menus_total") or 0),
        best=_pct(q.get("best_share")), row=_pct(q.get("row_share")), tape=tape) + settled


def unsettled_line(b: dict, f: dict | None) -> str | None:
    try:
        st = _late(b, (f or {}).get("unsettled"))
        h, part = st["h"], st["part"]
        if st["state"] == "pending":
            return WORDS_UI["fact_unsettled_pending"].format(h=h)
        if st["state"] not in ("known", "learned") or not part or not int(part.get("menus") or 0):
            return None
        n = {k: _exact(int(part.get(k) or 0)) for k in ("menus", "deals", "labelled")}
        if st["state"] == "learned":
            return WORDS_UI["fact_unsettled_learned"].format(h=h, **n, until=_stay(_until_first(b)))
        figs = [WORDS_UI[f"fact_unsettled_{w}"].format(n=_exact(part[k]))
                for w, k in (("best", "best_winners"), ("zero", "zero")) if _has_figures(part, k) and part[k]]
        return WORDS_UI["fact_unsettled_value"].format(
            h=h, **n, figs=WORDS_UI["fact_unsettled_figs"].format(parts=", ".join(figs)) if figs else "",
            until=_out(_until_first(b), part.get("menus")), counted=WORDS_UI["fact_unsettled_counted"]
            if _has_figures(settled_part(b, f), "best_winners", "winners", "zero") else "")
    except Exception:
        return None


def _inventory_tail(b: dict, f: dict | None, known: str, learned: str, pending: str) -> str:
    try:
        st = _late(b, (f or {}).get("unsettled"))
        if st["state"] == "pending":
            return WORDS_UI[pending]
        u = int((st["part"] or {}).get("labelled") or 0) if st["state"] in ("known", "learned") else 0
        if not u:
            return ""
        until = _until_first(b)
        return (WORDS_UI[learned].format(u=_exact(u), until=_stay(until)) if st["state"] == "learned" else
                WORDS_UI[known].format(u=_exact(u), until=_out(until, (st["part"] or {}).get("menus"))))
    except Exception:
        return ""


def only_line(f: dict) -> str:
    from .profile_child import ONLY_MIN
    ow = f.get("only_where")
    if not isinstance(ow, dict):
        return WORDS_UI["fact_quantity_none"]
    if ow.get("error"):
        return WORDS_UI["only_failed"].format(why=str(ow["error"])[:300])
    nl, nb = int(ow.get("labelled") or 0), int(ow.get("blank") or 0)
    cols = [c for c in ow.get("columns") or [] if _only_ok(c, ow)]
    if min(nl, nb) < ONLY_MIN:
        found = WORDS_UI["only_few"].format(min=ONLY_MIN)
    elif cols:
        from .label_issues import _safe
        n = len(cols) + max(0, int(ow.get("n") or 0) - len(ow.get("columns") or []))
        names = ", ".join(f"{_safe(c['name'], 80)} ({WORDS_UI['only_by'].get(c.get('how'), '?')})" for c in cols)
        found = WORDS_UI["only_found"].format(n=_exact(n), s="" if n == 1 else "s", v="s" if n == 1 else "",
                                              names=names + (", …" if n > len(cols) else ""))
    else:
        found = WORDS_UI["only_none"]
    k, kall = int(ow.get("features") or 0), int(ow.get("features_all") or 0)
    return WORDS_UI["fact_only_value"].format(
        found=found, nl=_exact(nl), nb=_exact(nb), menus=_exact(ow.get("menus") or 0), features=_exact(k),
        s="" if k == 1 else "s", cut=WORDS_UI["only_cut"].format(max=_exact(k), all=_exact(kall)) if kall > k else "")


def _checks_value(ch: dict) -> str:
    """The cross-check table's line: what was read and matched — or why it could not be read."""
    from .profile_child import CHECK_ROWS_MAX
    if ch.get("error"):
        return WORDS["checks_unread"].format(path=ch.get("path"), why=ch["error"])
    return WORDS_UI["fact_checks_value"].format(
        path=ch.get("path"), rows=_count(ch.get("rows") or 0), matched=_count(ch.get("matched") or 0),
        comparable=_count(ch.get("comparable") or 0), unmatched=_count(ch.get("unmatched") or 0),
        self=_count(ch.get("self") or 0), cut=WORDS["checks_cut"].format(n=_exact(CHECK_ROWS_MAX)) if ch.get("cut")
        else "")


def _finding_line(x: dict) -> str:
    tag = WORDS_UI["serious"] if x["serious"] else WORDS_UI["warning"]
    return f"[{tag}, {WORDS_UI['item'].format(n=x['item'])}] {x['text']}"


def dossier_lines(b: dict) -> str:
    f = facts(b)
    out = [f"- {k}: {v}" for k, v in fact_lines(b, f)]
    cur = profile_current(b) if f else True
    if f:
        out.insert(0, f"- {WORDS_UI['measured'].format(when=_utc(f['at']))}")
        if not cur:
            out.insert(1, f"- {WORDS['older']}")
    out += [f"- {_finding_line(x)}" for x in findings(b, f)] if cur else []
    out.append(f"- {WORDS_UI['file'].format(file=f'`{FILE}`')}")
    return "\n".join(out)


def digest(b: dict) -> dict | None:
    st = state(b)
    if st["state"] == "none" and not _watching(b):
        return None
    a = _stored(b["id"]) if st["state"] == "measured" else None
    f = facts(b, a) if a is not None else None
    w = _watch(b, None, a)
    watch = [{k: t.get(k) for k in ("id", "measure", "scope", "line", "action", "set_by", "set_kind", "why",
                                    "projected", "backstop_at")} for t in (w or {}).get("open") or []]
    held = _held_line(b)
    if not f:
        return {"state": st["state"], "why": st["why"], "at": st["at"], "file": FILE, "watch": watch,
                **({"review": held} if held else {})}
    sp = f.get("split")
    cur = profile_current(b)
    return {"state": st["state"], "at": f["at"], "current": cur, **({} if cur else {"older": WORDS["older"]}),
            "deals": f["deals"], "labelled": f["labelled"], "labelled_share": f["labelled_share"],
            "methods": [{"id": m["id"][:40], "class": m["class"], "deals": m["deals"], "share": m["share"],
                         "sold": m["sold"], "written_off": m["written_off"],
                         **({"check": {k: (m.get("check") or {}).get(k) for k in
                                       ("status", "comparable", "recall", "false_share", "median_error")}}
                            if (m.get("check") or {}).get("comparable") else {}),
                         **({"own": {k: m["own"].get(k) for k in ("n", "agree", "sign_agree", "median_ratio")}}
                            if (m.get("own") or {}).get("n") else {})} for m in f["methods"][:10]],
            "own": ({k: f["own"].get(k) for k in ("settled", "compared")} if f.get("own") else None),
            "split": {"menu": str(sp["menu"])[:40], "T": sp.get("T"), "distance": sp["distance"]} if _is_split(sp)
            else None,
            "findings": [{**{k: x[k] for k in ("id", "code", "scope", "item", "serious", "text")},
                          **({"brief": compact_text(x)} if compact_text(x) != x["text"] else {})}
                         for x in findings(b, f)], "file": FILE, "watch": watch,
            **({"review": held} if held else {})}


def _held_line(b: dict) -> str | None:
    from . import labels
    try:
        h = labels.held_review(b)
    except Exception:
        return None
    return h["line"] if h else None


def _watching(b: dict) -> bool:
    from . import audit_watch, outcome_choice, test_trades
    return bool(db.q1("SELECT 1 FROM audit_triggers WHERE business_id=? AND status='open' LIMIT 1", (b["id"],))
                or db.q1("SELECT 1 FROM outcome_choices WHERE business_id=? AND status='asked' LIMIT 1", (b["id"],))
                or test_trades.asked(b["id"]))


def _watch(b: dict, now: float | None, a: dict | None) -> dict | None:
    from . import audit_watch
    try:
        return audit_watch.list_view(b, now, a if a is not None else {})
    except Exception as e:
        events.emit("error", f"the measure triggers could not be read: {type(e).__name__}: {e}"[:600],
                    business_id=b["id"])
        return None


def _choice_card(b: dict, now: float | None, a: dict | None) -> dict | None:
    """outcome_choice.card for the card — the member's open question and their answers with their re-reviews; None without one (or when it cannot be read: an error event)."""
    from . import audit_watch, outcome_choice
    try:
        return outcome_choice.card(b, now, audit_watch.measures(b, a if a is not None else {}))
    except Exception as e:
        events.emit("error", f"the member's choices on the audit could not be read: {type(e).__name__}: {e}"[:600],
                    business_id=b["id"])
        return None


def _test_card(b: dict, now: float | None) -> dict | None:
    """test_trades.card for the card — the test trade offered, its answer and its trade; None without one (or when it cannot be read: an error event)."""
    from . import test_trades
    try:
        return test_trades.card(b, now)
    except Exception as e:
        events.emit("error", f"the test trades could not be read: {type(e).__name__}: {e}"[:600], business_id=b["id"])
        return None


def view(b: dict, now: float | None = None) -> dict | None:
    from . import labels
    st = state(b)
    if st["state"] in ("none", "old") and not _watching(b):
        return None
    a = _stored(b["id"]) if st["state"] == "measured" else None
    f = facts(b, a) if a is not None else None
    base = {"state": st["state"], "why": st["why"], "at": st["at"], "title": WORDS_UI["title"],
            "text": WORDS_UI["text"], "file": FILE,
            "words": {k: WORDS_UI[k] for k in ("serious", "warning", "item", "file")},
            "file_label": WORDS_UI["file"].format(file=FILE), "watch": _watch(b, now, a),
            "choice": _choice_card(b, now, a), "test": _test_card(b, now), "review": _held_line(b)}
    if not f:
        return {**base, "when": "", "line": st["why"], "current": None, "older": None,
                "fold_label": WORDS_UI["fold_failed"], "heads": {},
                "methods": [], "split": None, "findings": [], "findings_none": None, "checks": {}, "own": None}
    sp = f.get("split")
    fs = findings(b, f)
    k = sum(1 for x in fs if x["serious"])
    found = (WORDS_UI["found_none"] if not fs else
             WORDS_UI["found_serious" if k else "found"].format(n=_exact(len(fs)), s="" if len(fs) == 1 else "s", k=k))
    pend = _asked_only(b, fs)
    if pend:
        only = "found_asked_only" if any(_asked_state(x) == "asked" for x in pend) else "found_asked_kept"
        found = (WORDS_UI["found_asked"].format(found=found, n=_exact(len(pend))) if fs else
                 WORDS_UI[only].format(n=_exact(len(pend)), s="" if len(pend) == 1 else "s"))
    when = labels._ago(f["at"], now)
    tape = f["tape"]
    cur = profile_current(b)
    return {**base, "when": when, "current": cur, "older": None if cur else WORDS["older"],
            "line": WORDS_UI["fact_deals_value"].format(labelled=_count(f["labelled"]), deals=_count(f["deals"]),
                                                       share=_pct(f["labelled_share"]), unknown=_count(f["unknown"])) +
            _inventory_tail(b, f, "line_unsettled", "line_unsettled_learned", "line_unsettled_pending"),
            **({"unsettled": unsettled_line(b, f)} if _horizon(b) else {}),
            "fold_label": WORDS_UI["fold" if cur else "fold_older"].format(found=found, when=when or "?"),
            "heads": {"methods": WORDS_UI["head_methods" if f["by"] == "method" else "head_classes"],
                      "split": WORDS_UI["head_split"], "findings": WORDS_UI["head_findings"]},
            "methods": [{**{k: m.get(k) for k in ("id", "class", "deals", "share", "confidence", "sold", "partly",
                                                   "written_off", "winners_share", "median_return", "first_share")},
                         "check": (m.get("check") or {}).get("status") if check_line(m.get("check")) else None,
                         "label": m["id"] or "(no method)",
                         "deals_label": WORDS_UI["deals_label"].format(deals=_count(m["deals"])),
                         "line": _method_value(m, tape)} for m in f["methods"]],
            "split": ({"menu": sp["menu"], "T": sp.get("T"), "distance": sp["distance"], "before": sp["before"],
                       "after": sp["after"],
                       "line": split_line(sp),
                       "menus": WORDS_UI["split_menus"].format(mb=_exact(sp["menus_before"]),
                                                               ma=_exact(sp["menus_after"]))}
                      if _is_split(sp) else None),
            "findings": [{**{k: x[k] for k in ("id", "code", "item", "serious")}, "text": plain(x),
                          "tag": WORDS_UI["tag"].format(kind=WORDS_UI["serious" if x["serious"] else "warning"],
                                                        n=x["item"]),
                          "choice_label": ((base["choice"] or {}).get("by_finding") or {}).get(x["id"])} for x in fs] +
                        [{**{k: x.get(k) for k in ("id", "code", "item", "serious")}, "asked": True,
                          **_asked_words(x), "choice_label": None} for x in pend],
            "findings_none": WORDS_UI["findings_none"],
            "checks": check_views(f),
            "own": _own_view(f)}



def _asked_state(x: dict) -> str:
    if isinstance(x.get("unjudged"), dict) and x["unjudged"].get("why"):
        return "unjudged"
    return "gone" if x.get("gone") else "asked"


def _asked_words(x: dict) -> dict:
    from . import outcome_choice
    st, tid = _asked_state(x), x.get("task_id")
    if st == "unjudged":
        line = outcome_choice.unjudged_line(x) + outcome_choice._tail(x)
        return {"text": plain(x) + (WORDS_UI["unjudged_tail"].format(line=line) if line else ""),
                "tag": WORDS_UI["tag_asked_unjudged"].format(tid=tid)}
    if st == "gone":
        return {"text": plain(x) + WORDS_UI["gone_tail"].format(tid=tid),
                "tag": WORDS_UI["tag_asked_gone"].format(tid=tid)}
    return {"text": plain(x) + WORDS_UI["asked_tail"], "tag": WORDS_UI["tag_asked"].format(tid=tid)}


def _asked_only(b: dict, fs: list[dict]) -> list[dict]:
    from . import outcome_choice
    ids = {x["id"] for x in fs}
    try:
        return [x for x in outcome_choice.asked_findings(b["id"]) if x.get("code") in ITEMS and x["id"] not in ids]
    except Exception:
        return []


def _own_view(f: dict) -> dict | None:
    own = f.get("own")
    if not own:
        return None
    from .outcome_own import WORDS_UI as OWN_UI
    known = {m["id"] for m in f.get("methods") or []}
    return {"head": OWN_UI["head"], "line": own["line"],
            "methods": [{"id": mid, "line": c["line"]} for mid, c in (own.get("methods") or {}).items()
                        if c.get("line") and mid not in known],
            "assumptions_head": OWN_UI["assumptions"],
            "assumptions": [{"id": x["id"], "line": x["line"]} for x in own.get("assumptions") or []]}


def _winners(side: dict) -> str:
    """One side of the split's winners as a share of its deals."""
    n = int(side.get("deals") or 0)
    return _pct(int(side.get("winners") or 0) / n) if n else "—"


def _cell(v: Any) -> str:
    return "—" if v is None else str(v).replace("|", "\\|").replace("\n", " ")


def file_text(b: dict) -> str:
    from . import prompts
    a = _stored(b["id"])
    st = state(b, a)
    out = [f"<!-- {prompts.GENERATED}; rewritten by the app after every history profile — keep your own notes in "
           "another file -->", MARKER, f"# The outcome audit — {b.get('name') or b['id']}", "",
           "The app measures the history's outcomes itself, from data/menus.* and data/sales.* (never from the labels "
           "report), after every change of the tables, counting deals. Findings are warnings on the pipeline check: "
           "none holds a fit, a menu or a trade.", ""]
    f = facts(b, a) if a is not None else None
    if not f:
        out += [f"**{st['why']}**", "", "## How the app counts", "", WORDS["how"], ""]
        return "\n".join(out).rstrip() + "\n"
    sig = a.get("sig") if isinstance(a.get("sig"), list) else []
    tables = ", ".join(f"data/{s[0]} ({_exact(s[2])} bytes, modified {_utc(int(s[1]) / 1e9)})"
                       for s in sig if isinstance(s, list) and len(s) >= 3) or "?"
    out += [f"Measured {_utc(f['at'])} from {tables}.", "", "## What the app measured", ""]
    out += [f"- {k}: {v}" for k, v in fact_lines(b, f)] + [""]
    fs = findings(b, f)
    out += ["## Findings (warnings on the pipeline check — never failing)", ""]
    out += ([f"- {_finding_line(x)}" for x in fs] or ["- None."]) + [""]
    word = "Method" if f["by"] == "method" else "Class"
    out += [f"## By {word.lower()}", "",
            f"| {word} | Class | Deals | Share | Confidence | Sold | Partly | Written off | First sale at the smallest "
            "delay | Winners | Median return |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for m in f["methods"]:
        first = (f"{_pct(m['first_share'])} ({_tn(m['first_min'])} T)" if m["first_share"] is not None else None)
        out.append(f"| {_cell(m['id'] or '(no method)')} | {_cell(m['class'])} | {_exact(m['deals'])} | "
                   f"{_pct(m['share'])} | {_cell(m['confidence'])} | "
                   f"{_cell(None if m['sold'] is None else _exact(m['sold']))} | "
                   f"{_cell(None if m['partly'] is None else _exact(m['partly']))} | "
                   f"{_cell(None if m['written_off'] is None else _exact(m['written_off']))} | {_cell(first)} | "
                   f"{_pct(m['winners_share'])} | {_signed(m['median_return'])} |")
    tail = _inventory_tail(b, f, "md_unsettled_tail", "md_unsettled_learned", "md_unsettled_pending")
    note = ["", WORDS_UI["md_unsettled"].format(tail=tail)] if tail else []
    out += [*note, ""]
    out += [*_quantity_md(f, word, settled_part(b, f), note), "", *_only_md(f), ""]
    sp = f.get("split")
    out += ["## The split", ""]
    if sp and not _is_split(sp):
        out.append(split_line(sp, "md_nosplit"))
    elif sp:
        out.append(split_line(sp) + f" ({_exact(sp['menus_before'])} menus before, {_exact(sp['menus_after'])} from it "
                                    "on).")
        rows = [(m["id"], (m.get("sides") or {})) for m in f["methods"] if m.get("sides")]
        if rows:
            out += ["", "| " + word + " | Deals before | Winners before | Median return before | Deals after | "
                    "Winners after | Median return after |", "|---|---|---|---|---|---|---|"]
            for mid, s in rows:
                bf, af = s.get("before") or {}, s.get("after") or {}
                out.append(f"| {_cell(mid or '(no method)')} | {_exact(bf.get('deals'))} | {_winners(bf)} | "
                           f"{_signed((bf.get('ret') or {}).get('q50'))} | {_exact(af.get('deals'))} | "
                           f"{_winners(af)} | {_signed((af.get('ret') or {}).get('q50'))} |")
    else:
        out.append(nocut_line(f, a))
    out += ["", *_checks_md(f, word)]
    out += ["", *_own_md(f, word)]
    out += ["", "## How the app counts", "", WORDS["how"], ""]
    return "\n".join(out).rstrip() + "\n"


def _quantity_md(f: dict, word: str, late: dict | None = None, note: list[str] | None = None) -> list[str]:
    out = [f"## {WORDS_UI['md_quantity']}", "", quantity_line(f, late)]
    if not isinstance(f.get("quantity"), dict):
        return out
    out += ["", f"| {word} | Deals with 2+ labelled quantities | Best above the smallest | Winners at the best "
            "quantity | Winners at the largest | Deals with a sale and a larger quantity | Sold more than the "
            "smallest | Most sold of one deal |", "|---|---|---|---|---|---|---|---|"]
    for m in f["methods"]:
        q = m.get("quantity") or {}
        tape = q.get("tape_deals") is not None and f.get("tape")
        out.append(f"| {_cell(m['id'] or '(no method)')} | {_cell(_exact(q['ladders']) if q else None)} | "
                   f"{_cell(_exact(q['above']) if q else None)} | {_cell(_pct(q['best_share']) if q else None)} | "
                   f"{_pct(m['winners_share'])} | {_cell(_exact(q['tape_deals']) if tape else None)} | "
                   f"{_cell(_exact(q['tape_above']) if tape else None)} | "
                   f"{_cell(_tn(q['tape_units']) if tape else None)} |")
    return out + list(note or [])


def _only_md(f: dict) -> list[str]:
    out = [f"## {WORDS_UI['md_only']}", "", only_line(f)]
    ow = f.get("only_where")
    cols = [c for c in (ow.get("columns") or []) if _only_ok(c, ow)] if isinstance(ow, dict) and \
        not ow.get("error") else []
    if not cols:
        return out
    from .label_issues import _safe

    def side(v: Any, n: Any) -> str:
        lo, hi = (v or [None, None])[:2]
        return WORDS_UI["only_cell"]["one" if lo == hi else "span"].format(
            lo=_tn(lo) if v else WORDS_UI["only_blank"], hi=_tn(hi), n=_exact(n))
    out += ["", "| Column | Tells them apart by | Deals with an outcome | Deals without |", "|---|---|---|---|"]
    for c in cols:
        rng = c.get("how") == "range"
        out.append(f"| {_cell(_safe(c['name'], 80))} | {WORDS_UI['only_by'].get(c.get('how'), '?')} | "
                   f"{_cell(side(c.get('lab'), c.get('n_lab') if rng else ow.get('labelled')))} | "
                   f"{_cell(side(c.get('blank'), c.get('n_blank') if rng else ow.get('blank')))} |")
    return out


def nocut_line(f: dict, a: dict) -> str:
    from .profile_child import SPLIT_MIN_DEALS, SPLIT_MIN_FEW, split_floor
    lab = int(f.get("labelled") or 0)
    floor = split_floor(lab)
    if a.get("split_dropped"):
        return WORDS_UI["md_nocut_later"].format(deals=_exact(floor), kept=_exact(len(a.get("menus") or [])),
                                                 menus=_exact(int(a.get("menus_total") or 0)))
    rule = (WORDS_UI["md_nocut_rule_small"].format(labelled=_exact(lab), few=_exact(SPLIT_MIN_FEW))
            if lab < 4 * SPLIT_MIN_DEALS else
            WORDS_UI["md_nocut_rule"].format(least=_exact(SPLIT_MIN_DEALS), labelled=_exact(lab)))
    return WORDS_UI["md_nocut"].format(deals=_exact(floor), rule=rule)


def _checks_md(f: dict, word: str) -> list[str]:
    """The file's cross-check section: the table read, each method judged (its numbers, its bias by price band and by side of the split)."""
    ch = f.get("checks")
    out = ["## The method cross-check", ""]
    if not ch:
        return out + [WORDS_MD["checks_none"]]
    out.append(f"- {WORDS_UI['fact_checks']}: {_checks_value(ch)}")
    cm = ch.get("methods") or {}
    if ch.get("error") or not cm:
        return out
    out += ["", WORDS_MD["checks_how"].format(min=MIN_COMPARABLE, winners=FAILED_WINNERS_MIN,
                                               recall=_pct(FAILED_RECALL), sign=_pct(FAILED_SIGN),
                                               err=_pct(FAILED_ERROR),
                                               error=WORDS_MD["error" if ch.get("by_result") else "error_cost"]), "",
            f"| {word} | Its exit evidence | Compared on | Deals | Winner or not agrees | Real winners found | "
            "False winners | Median error (q10 … q90) | Not counted (no better evidence) | Status |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    from .labels import EVIDENCE_WORDS
    for mid, c in cm.items():
        out.append(f"| {_cell(mid)} | {_cell(EVIDENCE_WORDS.get(c.get('grade'), c.get('grade')))} | "
                   f"{_cell(_against(c) if c.get('comparable') else None)} | {_exact(c.get('comparable') or 0)} | "
                   f"{_pct(c.get('sign_agree'))} | {_pct(c.get('recall'))} | {_pct(c.get('false_share'))} | "
                   f"{_signed(c.get('median_error'))} ({_signed(c.get('q10'))} … {_signed(c.get('q90'))}) | "
                   f"{_exact(c.get('worse') or 0)} | {check_status(c)} |")
    for mid, c in cm.items():
        rows = [(WORDS_MD["band"].format(lo=_tn(x.get("lo")), hi=_tn(x.get("hi"))), x) for x in c.get("bands") or []]
        rows += [(WORDS_MD[w], x) for w, x in (c.get("sides") or {}).items() if x.get("comparable")]
        if not rows:
            continue
        out += ["", WORDS_MD["bias_head"].format(method=mid), "",
                "| Part | Deals | Real winners found | False winners | Median error |", "|---|---|---|---|---|"]
        out += [f"| {_cell(k)} | {_exact(x.get('comparable') or 0)} | {_pct(x.get('recall'))} | "
                f"{_pct(x.get('false_share'))} | {_signed(x.get('median_error'))} |" for k, x in rows]
    return out


def _own_md(f: dict, word: str) -> list[str]:
    """The file's own-trades section (P5a): the comparison's line, each method's numbers, the assumptions tested."""
    from .outcome_own import OWN_MAX, OWN_MIN, OWN_SIGN, _money, _ratio
    from .outcome_own import WORDS as OWN_WORDS
    from .outcome_own import WORDS_UI as OWN_UI
    own = f.get("own")
    out = [f"## {OWN_UI['head']}", ""]
    if not own:
        return out + [OWN_WORDS["none"]]
    out += [own["line"] + ".", "", OWN_WORDS["how"].format(sign=_pct(OWN_SIGN), min=OWN_MIN, max=_exact(OWN_MAX))]
    ms = own.get("methods") or {}
    if ms:
        out += ["", f"| {word} | Own trades compared | Winner or not agrees | Real winners | It says winners | "
                "Realised | It says | Median realised ÷ labelled | From the cross-check table | Status |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        from .outcome_own import contradicted
        for mid, c in ms.items():
            out.append(f"| {_cell(mid)} | {_exact(c.get('n'))} | {_pct(c.get('sign_agree'))} | "
                       f"{_exact(c.get('winners'))} | {_exact(c.get('predicted'))} | {_money(c.get('realized'), f.get('currency'))} | "
                       f"{_money(c.get('labelled'), f.get('currency'))} | {_ratio(c.get('median_ratio'))} | "
                       f"{_exact(c.get('from_checks'))} | "
                       f"{OWN_WORDS['contradicted'] if contradicted(c) else OWN_WORDS['not_contradicted']} |")
    for x in own.get("assumptions") or []:
        out += ["", f"- {x['line']}"]
    return out


def write_file(b: dict) -> None:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or not folder.is_dir():
        return
    p = folder / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    text = file_text(b)
    if len(text.encode()) > FILE_MAX:
        text = text.encode()[:FILE_MAX - 200].decode(errors="ignore").rstrip() + "\n\n(cut at the file's size limit)\n"
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, p)


def forget_copied(b: dict) -> None:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or not folder.is_dir():
        return
    try:
        if (folder / FILE).exists() or (folder / FILE).is_symlink():
            write_file(b)
    except Exception as e:
        events.emit("error", f"the copied {FILE} could not be replaced: {e}", business_id=b["id"])



def _review(b: dict) -> None:
    from . import labels
    labels.review_after_audit(b)


def _watch_pass(b: dict) -> None:
    from . import audit_watch
    audit_watch.after_pass(b)


def _choice(b: dict) -> None:
    """The member's question on the serious findings (outcome_choice.after_pass: one question a business, holding nothing; HCB_OUTCOME_CHOICE) — off this thread."""
    from . import outcome_choice
    outcome_choice.after_pass(b)


def _own(b: dict) -> None:
    from . import outcome_own
    outcome_own.after_pass(b)


def _test(b: dict) -> None:
    from . import test_trades
    test_trades.after_pass(b)


def _hooks() -> list[tuple[str, Any]]:
    """What follows a stored pass, in order: (name, fn(b)) — each guarded on its own."""
    return [("file", write_file), ("own", _own), ("watch", _watch_pass), ("review", _review), ("choice", _choice),
            ("test", _test), ("risk", _risk_profile)]


def _risk_profile(b: dict) -> Any:
    from . import risk
    return risk.tick(b, "profile")


def _risk_trade(b: dict) -> Any:
    from . import risk
    return risk.tick(b, "trade")


def _own_hooks() -> list[tuple[str, Any]]:
    from . import audit_watch
    return [("file", write_file), ("watch", audit_watch.after_own), ("review", _review), ("choice", _choice),
            ("risk", _risk_trade)]


def after_own(b: dict, *, watch: bool = True) -> None:
    if not b or not b.get("id"):
        return
    for name, fn in _own_hooks():
        if name == "watch" and not watch:
            continue
        try:
            fn(b)
        except Exception as e:
            events.emit("error", f"the own trades' {name} step failed: {type(e).__name__}: {e}"[:600],
                        business_id=b["id"])


def after_pass(b: dict) -> None:
    if not b or not b.get("id"):
        return
    for name, fn in _hooks():
        try:
            fn(b)
        except Exception as e:
            events.emit("error", f"the outcome audit's {name} step failed: {type(e).__name__}: {e}"[:600],
                        business_id=b["id"])


def as_json(b: dict) -> str:
    """The facts and findings as one JSON text (tests, the dry run)."""
    return json.dumps({"state": state(b), "facts": facts(b), "findings": findings(b)}, default=str)
