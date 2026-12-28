from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from . import caller, db, events, workflow_schema
from . import line_items as LI
from .exit_policy import js_num

router = APIRouter()

DIR = pathlib.Path(__file__).resolve().parent / "data" / "instrument"
EXPLORER = DIR / "explorer.json"
GUIDE = DIR / "guide.md"
GLOSSARY = DIR / "glossary.txt"
AUTHORING = DIR / "authoring.md"
SUPPORT = DIR / "support.json"
FILE = "research/INSTRUMENT.md"
SKILL = "skills/instrument.md"
GLOSSARY_SKILL = "skills/instrument-glossary.md"
MARKER = "<!-- hcb:instrument (written by the app from the business's recorded instrument — never edit) -->"
CATEGORY = "instrument"
SINCE_SETTING = "instrument_since"
LEVELS = ("production", "testing", "unsupported")
SOURCES = ("robot", "member", "agent", "definition", "copied")
SOURCES += ("app",)
OWNERS = ("member", "agent", "definition")
OBSERVATIONS = ("lot_size", "divisibility", "sell_liquidity", "order_book", "market_liquidity", "market_impact",
                "impact_pattern", "impact_actor")
STRUCTURAL = ("base", "buy_venues", "sell_venues", "buy_from", "sell_to", "buy_price", "sell_price", "operations",
              "leg_sequence", "close_rule", "cash_return", "family", "buy_bundle", "sell_bundle")
ALWAYS_TERMS = ("q", "quantity_increment", "H_days")
P34_DECIDES = ("q",)
ROLE_ALIAS = {"retail_marketplace": "retail", "auction_market": "auction", "market_spot": "spot",
              "service_provider": "provider"}
TEXT_MAX = 4000
PARAGRAPH_MIN = 80
WHY_MIN, WHY_MAX = 10, 1000
UNITS = (("s", "seconds", 1, False), ("min", "minutes", 60, False), ("h", "hours", 3600, True),
         ("d", "days", 86400, True), ("w", "weeks", 7 * 86400, True), ("mo", "months", 30 * 86400, True))
UNIT_S = {k: s for k, _, s, _ in UNITS}
CYCLE_FLOOR_S = 1.0
CYCLE_MIN_S = 3600.0
CYCLE_MAX_S = 24 * 30 * 86400.0
H_MIN_DAYS = CYCLE_MIN_S / 86400.0
H_MAX_DAYS = CYCLE_MAX_S / 86400.0
CYCLE_PRESETS = (3600, 6 * 3600, 86400, 3 * 86400, 7 * 86400, 14 * 86400, 30 * 86400, 90 * 86400, 180 * 86400,
                 360 * 86400)
WRITE_OFF_K = 1.1
ASSESS_TTL_S = 2 * 86400.0
AGENT_ASSESS_PER_DAY = 6
VERSIONS_KEPT = 50
VERDICTS = ("viable", "conditional", "not_viable")
PROPOSAL_MAX_AGE_S = 30 * 86400.0
ROUTES_PAGE = 60

db.register_schema("""
CREATE TABLE IF NOT EXISTS instrument_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  route TEXT NOT NULL,
  shortname TEXT NOT NULL DEFAULT '',
  family TEXT NOT NULL DEFAULT '',
  base TEXT NOT NULL DEFAULT '',
  preset TEXT NOT NULL DEFAULT '',
  params TEXT NOT NULL DEFAULT '{}',
  observations TEXT NOT NULL DEFAULT '{}',
  paragraph TEXT NOT NULL DEFAULT '',
  comment TEXT NOT NULL DEFAULT '',
  h_days REAL,
  source TEXT NOT NULL,
  chosen_by TEXT NOT NULL,
  by TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  support TEXT NOT NULL DEFAULT '',
  violation TEXT NOT NULL DEFAULT '',
  accepted_by TEXT NOT NULL DEFAULT '',
  assessment_id INTEGER,
  override INTEGER NOT NULL DEFAULT 0,
  change_id INTEGER,
  catalog_version TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS instrument_versions_business ON instrument_versions(business_id, id);
CREATE TABLE IF NOT EXISTS instrument_assessments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  route TEXT NOT NULL DEFAULT '',
  verdict TEXT NOT NULL,
  doc TEXT NOT NULL DEFAULT '{}',
  by TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS instrument_assessments_business ON instrument_assessments(business_id, fingerprint, id);
""")
db.ensure_column("businesses", "instrument", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "exit_policy", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "line_items", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "line_support", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "line_accepted_by", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "line_items_by", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("instrument_versions", "line_applied", "INTEGER NOT NULL DEFAULT 0")
db.register_post_schema(f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{SINCE_SETTING}', "
                        "CAST(ROUND((julianday('now') - 2440587.5) * 86400.0, 3) AS TEXT));")
db.register_post_schema(f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{LI.SINCE_SETTING}', "
                        "CAST(ROUND((julianday('now') - 2440587.5) * 86400.0, 3) AS TEXT));")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("instrument_versions", "instrument_assessments")
                                     if t not in workflow_schema.BUSINESS_TABLES))

LEVEL_WORDS = {"production": "Supported", "testing": "In testing", "unsupported": "Not supported yet — work in progress",
               "not_allowed": "Never allowed"}
LEVEL_TIPS = {
    "production": "HyperC's production P34 models evaluate this policy today.",
    "testing": "In testing: HyperC has not proven its P34 models on this policy yet — the business's models still "
               "decide it, and results may be less reliable. A short (short.cover) waits: the app does not send short "
               "menus yet.",
    "unsupported": "Not supported yet — work in progress: no HyperC model in production or testing evaluates this "
                   "policy yet. Read it, ask what it would mean for this business; it cannot be committed.",
    "not_allowed": "HyperC never runs this: the operator or a related party creating this market pattern is market "
                   "abuse. It can only describe what OTHER participants do.",
}
SOURCE_WORDS = {"robot": "the robot", "member": "you", "agent": "your agent", "definition": "your agent's market "
                "definition", "copied": "a copy of another business", "app": "the app"}
VERDICT_WORDS = {"viable": "Viable for this business", "conditional": "Viable with conditions",
                 "not_viable": "Not viable for this business"}
VERDICT_TONES = {"viable": "ok", "conditional": "warn", "not_viable": "bad"}

WORDS = {
    "script": "only a robot run records the instrument (`hcb instrument set` from the stage's run) — a script cannot",
    "no_route": "route: the route as F.B.S by literal ids (e.g. timed_sale.market_spot-spot-one.market_spot-spot-"
                "same_as_buy) or its instrument_shortname — `hcb instrument routes --family …` lists them",
    "unknown_route": "route: {route!r} is not a route of the grammar — {why}",
    "shortname": "shortname: {given!r} is not this route's instrument_shortname ({want}) — n = (F index × 28 + B "
                 "index) × 41 + S index in lowercase base 36, roles shortened; a route with a catalogue 2.1 entry "
                 "(F106, S41–S44) ends in x<F>_<B>_<S> instead (skills/instrument.md)",
    "preset_unknown": "preset: {key!r} is not a named preset (base/variant — `hcb instrument routes --presets`)",
    "preset_route": "preset: {key} is the route {want}, not {route}",
    "param_unknown": "params.{k}: not a deployment term of {family} (its terms: {keys})",
    "param_number": "params.{k}: a finite number{integer}",
    "param_positive": "params.{k}: must be greater than 0",
    "param_level": "params.{k}: at least 0 (the level a trigger fires at; 0 says the business has none)",
    "param_h": "params.H_days: at least 0 (calendar days from the opening commitment to the final closeout)",
    "param_entry": "params.entry_deadline_days: from 0 through H_days ({h})",
    "q_never": "params.q: P34 decides the quantity for every key at every menu — q is never bound; "
               "quantity_increment sets the step between quantity options",
    "short_change_done": "the market is rebuilt for the short up to its P34 fit, which the short holds (the app does "
                         "not send short menus to P34 yet) — the fit goes by itself once it does, or once a long route "
                         "is committed",
    "robot_comment": "comment: the member's commentary is theirs — put what the robots should know in your paragraph "
                     "or why",
    "short_hold": "the instrument is a short (short.cover): the app does not send short menus to P34 yet — fits wait "
                  "until it does",
    "fix_running": "the member asked you to choose a SUPPORTED instrument: record it with `hcb instrument set` "
                   "(business change #{seq})",
    "fix_waiting": "the member asked for a SUPPORTED instrument: the business change that re-picks it starts later — "
                   "do not record another route before it runs",
    "fix_already": "“{name}”: business change #{seq} already has the robot choose a supported instrument.",
    "variant_route": "This variant's instrument is still the COPY of its source's: the member made the variant to TRY "
                     "ANOTHER INSTRUMENT — record the route this variant implements first (`hcb instrument set`, "
                     "skills/instrument.md), then build exactly that route: the description, the decision line item, "
                     "the scheme and the data.",
    "variant_route_robot": "This variant's instrument is still the COPY of its source's, which a robot chose: record "
                           "the route this variant implements first — the same one when the evidence still supports "
                           "it (`hcb instrument set`, skills/instrument.md) — then build exactly that route.",
    "copied_why": "copied from its source business (version {seq})",
    "copied_exit_dropped": "— its exit policy was not copied: it no longer fits the route ({why})",
    "copied_why_pending": "copied from its source business (version {seq} — not built there yet: its business change "
                          "is on its way at the source; this copy builds its own market for it)",
    "setup_summary": ("Instrument changed by the robot in setup ({stage}): {old} → {new} (route {route}). The robot "
                      "recorded another route after Discover — rebuild the description, the decision line item, the "
                      "scheme and its timeline, and the data for it, as research/INSTRUMENT.md says: the route is the "
                      "directive."),
    "setup_rebuilt": "another route recorded in setup after Discover: business change #{seq} rebuilds the market for it "
                     "from Discover (the description, the decision line item, the scheme and the data)",
    "kept_replaced": ("“{name}”: the robot recorded another instrument, {new}, before the market was rebuilt for "
                      "{old}, which you kept — {old} is no longer the business's (the Instrument tab shows it)."),
    "raced_first": ("another robot recorded this business's instrument, {name}, after your run was queued — it stands "
                    "(`hcb instrument show`); change nothing and go on."),
    "legacy_short": ("this business started before instruments and has already reached Fit with long menus (buy "
                     "first, sell later): record the LONG route its menus are — the closest one, saying in --why what "
                     "differs. A short (short.cover) would hold every fit: the app does not send short menus yet. "
                     "When the business really sells first, say so after the record — `hcb instrument discrepancy "
                     "--about route --what \"…\"` (a report to the member, not a change) — and the member decides."),
    "short_recorded": ("“{name}”: the robot recorded this business's instrument as a short — {short}: it sells first, "
                       "then buys what it delivers. The business's P34 fits wait until the app sends short menus."),
    "setup_unsupported": ("recorded with business change #{seq}, which rebuilds the market for it from Discover — it "
                          "WAITS for the member's answer first, because the route is not supported: “keep” starts it, "
                          "“choose a supported instrument” replaces it with their own change (a supported route, from "
                          "Discover). Go on with this stage meanwhile: the market is still built for the route before "
                          "(`hcb instrument show`)."),
    "setup_busy": "recorded as a PROPOSAL: another route after Discover needs the market rebuilt for it, and business "
                  "change #{seq} is {status} — the member applies it or opens it on the Instrument tab once that one "
                  "ends, or dismisses it",
    "pending_check": "`hcb instrument show` says whether it still waits (`not_rebuilt_yet`); once it runs, this file "
                     "is the directive.",
    "definition_unassessed": "the market definition's instrument could not be assessed yet ({why}) — assess it on the "
                             "Instrument tab",
    "h_short": "params.H_days: {h} days is shorter than 1 hour — seconds and minutes are not supported yet; the "
               "shortest horizon is 1 hour ({min} days)",
    "h_long": "params.H_days: at most {max} days (24 months)",
    "obs_unknown": "observations.{k}: not a market observation (observations: {keys})",
    "obs_value": "observations.{k}: one of {values} ({v!r} given)",
    "not_allowed": "never allowed: {pattern} initiated by {actor} is market abuse — HyperC never runs it. An "
                   "observation of this pattern may only name OTHER participants (other_participants, "
                   "external_event or unknown) as its actor.",
    "text": "{where}: a text of at most {n} characters",
    "control": "{where}: control characters are not allowed (plain text, newlines and tabs only)",
    "secret": "{where} — never send a secret: the member keeps passwords and keys in the Vault, and the robots ask "
              "for them there",
    "why": "why: say why this route, in {lo}–{hi} characters (the evidence from the market brief)",
    "paragraph": "paragraph: the instrument in ONE paragraph in execution order ({lo}–{hi} characters) — name the "
                 "unit, opening commitment, operations, payer, exit, deadline, costs and residual on failure; leave "
                 "unsupported amounts unbound (skills/instrument.md)",
    "unknown_field": "unknown field {k!r} (allowed: {keys})",
    "no_draft": "there is no draft instrument — configure one on the Instrument tab",
    "no_draft_route": "the draft names no single route yet — keep choosing until one route remains, or pick one from "
                      "the matching routes",
    "unsupported_commit": "“{name}” is not supported yet by HyperC's models — it cannot be committed (read it, ask "
                          "what it would mean for this business, and choose a supported or in-testing policy)",
    "h_short_commit": "a horizon shorter than 1 hour is not supported yet — seconds and minutes cannot be committed; "
                      "set H to 1 hour or more",
    "assess_first": "assess this exact draft first: the assessor checks it against the business before it is "
                    "committed (it changed since the last assessment, or none was made in the last {hours} hours)",
    "needs_override": "the assessor judged this instrument not viable for this business — commit it anyway only "
                      "with an explicit override",
    "nothing": "the draft is the current instrument — nothing to commit",
    "busy": "business change #{seq} is {status} — one change at a time: wait for it to end, or cancel it on the "
            "Market tab",
    "busy_back_running": "business change #{seq} still rebuilds the market for the instrument committed before it — "
                         "going back to the one the market is built for is that change's cancel on the Market tab "
                         "(it puts the built instrument back)",
    "investigation_moot": "the instrument changed — business change #{seq} rebuilds the history for it, so a delay or "
                          "another direction chosen for the history as it was no longer applies",
    "agent_limit": "an agent may ask for {n} assessments per business a day — the member can assess on the "
                   "Instrument tab",
    "assess_failed": "the assessor could not run: {why}",
    "assess_unusable": "the assessor did not return a usable verdict — try again",
    "no_proposal": "no proposal from the robot is waiting",
    "typed_answer": "“{name}”: your answer about the unsupported instrument was kept as a note — nothing changed. The "
                    "question is asked again: choose “{fix}”, “{keep}” or “{pause}”, or commit another route on the "
                    "Instrument tab.",
    "typed_read": "“{name}”: your answer “{said}” was read as “{option}”.",
    "violation_title_robot": "The robot chose an instrument HyperC does not support yet: {title}",
    "violation_title_now": "HyperC's models no longer support this business's instrument: {title}",
    "violation_title_other": "This business's instrument is not supported by HyperC yet: {title}",
    "violation_body_robot": ("The robot recorded **{title}** (route `{route}`) as this business's instrument. HyperC's "
                             "models do not support it yet: {note}"),
    "violation_body_now": ("This business's instrument is **{title}** (route `{route}`, version {seq}). HyperC's models "
                           "supported it when it was recorded ({was}); the support this release of the app ships no "
                           "longer covers it: {note}"),
    "violation_body_other": ("This business's instrument is **{title}** (route `{route}`, version {seq}). HyperC's "
                             "models do not support it yet: {note}"),
    "violation_stopped": ("**The robot is stopped until you answer**: no menu, fit or robot run of the business starts "
                          "meanwhile (its data collection goes on)."),
    "violation_fix": ("“{fix}” — the robot chooses the SIMPLEST supported route that still expresses what the business "
                      "does and rebuilds the market for it (a business change from Discover; fits and menu cycles under "
                      "way finish first)."),
    "violation_keep": "“{keep}” — {keep_what}",
    "violation_keep_rebuild": ("business change #{seq} rebuilds the market for it from Discover (it waits for this "
                               "answer); P34 may not be able to decide for this business."),
    "violation_keep_plain": "the robot goes on with it as it is; P34 may not be able to decide for this business.",
    "violation_pause": ("“{pause}” — the business is switched off (its exit service, if it has one, goes on selling "
                        "the positions held); you are asked again when you resume it."),
    "stop_reason": "the instrument {short} is not supported by HyperC's models yet — the robot waits for your decision",
    "agents_stopped": ("the robot is STOPPED until the member decides (their question: choose a supported route, keep "
                       "it, or pause the business) — never re-pick it on your own."),
    "agents_open": ("the member decides (their question: choose a supported route, keep it, or pause the business) — "
                    "never re-pick it on your own."),
    "stop_run": "stopped: the business's instrument is not supported by HyperC's models yet — the member decides",
    "stop_notice": ("“{name}”: the robot is stopped — its instrument {short} is not supported by HyperC's models yet. "
                    "Your answer decides: choose a supported instrument, keep it, or pause the business."),
    "stopped_event": ("the instrument {short} is not supported by HyperC's models yet: the robot is stopped until the "
                      "member answers question #{q}"),
    "answer_held": ("Answer saved — the robot is stopped until you decide about the unsupported instrument (its "
                    "question on the Tasks tab): it reads your answer when it runs again"),
    "unsupported_hold": ("the instrument is not supported by HyperC's models yet — fits wait for the member's decision "
                         "(their question on the Tasks tab)"),
    "kept_steer": ("The member kept the instrument {short} although HyperC's models do not support it yet: build and "
                   "operate by it (research/INSTRUMENT.md)."),
    "fix_steer": ("The member asked for a SUPPORTED instrument: business change #{seq} re-picks it — until it starts, go "
                  "on as the business is built."),
    "fix_later_steer": ("The member asked for a SUPPORTED instrument: the business change that re-picks it starts once "
                        "the change under way ends — until then, go on as the business is built."),
    "replaced_steer": "The business's instrument is now {short}, which HyperC's models support: build and operate by it.",
    "supported_steer": ("HyperC's models support the business's instrument {short} now: build and operate by it "
                        "(research/INSTRUMENT.md)."),
    "paused_violation": ("“{name}”: paused — you are asked about the unsupported instrument again: answer it when you "
                         "resume the business."),
    "resupported": "the support HyperC ships for {short} is now “{level}” (it was “{was}” when recorded)",
    "resupported_down": ("the support HyperC ships for {short} is now “{level}” (it was “{was}” when recorded): HyperC's "
                         "models no longer support it — the member is asked"),
    "restored": "put back as version {v} was: business change #{seq} that would have rebuilt the market for the newer "
                "instrument was cancelled by {who}",
    "fix_summary": ("Choose a SUPPORTED instrument. The business's instrument “{name}” ({route}) is a policy HyperC's "
                    "models do not support yet ({note}). Re-pick the SIMPLEST supported route that still expresses "
                    "what this market's business does, by the simplest-first rule (`hcb instrument guide`) — record "
                    "it with `hcb instrument set`, and rebuild what depends on it: the description, the decision line "
                    "item, the scheme and the data. The member agreed to this fix."),
    "change_summary": ("Instrument changed by {who}: {old} → {new} (route {route}). Rebuild the market for it as "
                       "research/INSTRUMENT.md says — the route is the directive: its opening, operations, payer, exit, "
                       "close rule and cash return."),
    "terms_summary": ("Instrument terms changed by {who} on {new} (route unchanged): {what}. Rebuild what the terms "
                      "decide — the decision line item, the labels and the menus — as research/INSTRUMENT.md says."),
    "terms_timeline": " A time term changed ({terms}): record the scheme's timeline again for the new terms.",
    "exit_draft": ("the exit policy is a DRAFT — unbound: {names}. It is recorded as such and the executor does not "
                   "start on it: bind them once the evidence gives them (`hcb instrument exit` says what each is)"),
    "exit_registry": "`hcb instrument exit` lists the exit policy's profiles, choices and settings (catalogue 2.1)",
    "member_choice": ("recorded as a PROPOSAL: {what} are the member's own choices — another one is theirs to "
                      "decide (they approve it or keep theirs). The details are yours: send only those, the member's "
                      "choices as they are recorded. Until then build by the recorded instrument"),
    "details_line": ("FILL THE DETAILS the member left to you — {what}. The member chose {choices} on the Instrument "
                     "tab; record what is missing from evidence BEFORE anything else in this run, merged over the "
                     "recorded instrument (their choices stay as they are; the policy's revision is the app's): "
                     "{how}"),
    "details_lines": "line items missing {missing}",
    "details_exit": "exit-policy settings missing {missing}",
    "details_how_lines": "`hcb instrument lines set '{{…only the missing parts…}}' --why \"…\"`",
    "details_how_exit": "`hcb instrument set --route {route} --shortname {short} --exit-policy "
                        "'{{\"settings\": {{…}}}}' --why \"…\"`",
    "lines_choices": "the line items' grouping {method} and bundling {mode}",
    "exit_choices": "the exit pricing profile {profile} (price updates {update}, execution {execution})",
    "robot_fills_note": ("missing: {missing} — the business's robot fills these details from evidence before "
                         "anything is rebuilt (never a reason to judge the configuration not viable)"),
    "terms_exit": ("exit policy {old} → {new} (how the sale is priced and executed: research/INSTRUMENT.md's Exit "
                   "policy — the labels follow the new sale rule)"),
}

WORDS_UI = {
    "title": "Instrument",
    "lead": "The one executable policy this business trades by: what opens a position, what you do, who pays and how "
            "it ends. The robots build and rework the market by it.",
    "current": "Current instrument",
    "none": "No instrument recorded yet",
    "none_legacy": "This business started before instruments were recorded. The robot records the one it already runs "
                   "at its next Operate pass — recording never changes the business. You can also configure one "
                   "below: committing it rebuilds the market for it.",
    "none_setup": "The robot chooses the instrument in Discover with the authoring guide. You can configure one "
                  "yourself first.",
    "chosen_by": "Chosen by {who} · {when}",
    "recorded_by": "Recorded by {who} · {when}",
    "version": "Version {n}",
    "violation": "Not supported by HyperC's models yet — the robot is stopped until you decide. Your question on the "
                 "Tasks tab decides: choose a supported instrument, keep this one, or pause the business.",
    "attention": "The instrument {short} is not supported by HyperC's models yet — the robot is stopped until you decide",
    "attention_open": "The instrument {short} is not supported by HyperC's models yet — your decision is open",
    "attention_cta": "Decide",
    "attention_tip": "Open the Instrument tab — then answer its question on the Tasks tab: choose a supported "
                     "instrument, keep this one, or pause the business",
    "violation_open": "Not supported by HyperC's models yet — your decision is open. Your question on the Tasks tab "
                      "decides: choose a supported instrument, keep this one, or pause the business.",
    "violation_kept": "Not supported by HyperC's models yet — you chose to keep it.",
    "rebuilding": "The robots are rebuilding the market for this instrument (business change #{seq}: {status}).",
    "rebuild_wait": "Waits to start: {why}",
    "banner_lead": "Market being rebuilt for a new instrument.",
    "banner_lead_conform": "Business being rebuilt to follow its instrument.",
    "banner_conform": "You chose to rebuild the business so that it follows its instrument “{new}” — the instrument "
                      "does not change. Until the robots finish (business change #{seq}, {status}), {tabs}",
    "banner": "The instrument changed to “{new}” (was “{old}”). Until the robots finish (business change #{seq}, "
              "{status}), what the {tabs} tabs show was built for the previous instrument.",
    "banner_terms": "The instrument's terms changed on “{new}”. Until the robots finish (business change #{seq}, "
                    "{status}), what the {tabs} tabs show was built with the previous terms.",
    "banner_first": "The instrument is now “{new}”. Until the robots finish building for it (business change #{seq}, "
                    "{status}), what the {tabs} tabs show was built before it was chosen.",
    "banner_fix": "The robot is choosing a supported instrument in place of “{old}” (business change #{seq}, {status}). "
                  "Until it finishes, what the {tabs} tabs show was built for “{old}”.",
    "being_fixed": "You asked the robot to choose a supported instrument: it does so in business change #{seq}.",
    "pending_line": "Committed — the robots start rebuilding the market for it when business change #{seq} starts ({why}).",
    "pending_line_robot": "Recorded by the robot — the market is rebuilt for it when business change #{seq} starts ({why}).",
    "banner_tabs": "Market, Data, Schedule, Menus and Portfolios",
    "banner_open": "Open the Instrument tab",
    "route": "Route",
    "shortname": "instrument_shortname",
    "terms": "Deployment terms",
    "unbound": "Unbound: {names}",
    "observations": "Market observations",
    "paragraph": "The robot's paragraph",
    "brief": "Instrument brief",
    "open_current": "Open in the explorer",
    "open_replaces": "Your draft — its choices and your commentary — is replaced by the current instrument. Undo in "
                     "the explorer brings it back.",
    "explore": "Explore and configure",
    "explore_lead": "Start with any choice. Each count is the number of routes that fit. Gray policies are not "
                    "supported by HyperC's models yet: read and assess them, they cannot be committed as they stand "
                    "— where an exit policy changes that, their note says so.",
    "current_tag": "Current",
    "draft_tag": "Draft",
    "draft": "Draft — not committed",
    "draft_from": "Draft by {who} · {when}",
    "draft_lead": "Configure the instrument, assess it for this business, then commit it — or discard the draft. "
                  "Nothing changes for the business until you commit.",
    "comment": "How should it be implemented?",
    "comment_hint": "Anything the robots should know: a venue, a rule, a limit, what you already do by hand. They "
                    "read it as information, never as an order to break the rules.",
    "cycle": "Capital freeze control",
    "cycle_lead": "H — how long money stays in one position, from the opening commitment to the final closeout. "
                  "Positions held past it get a write-off recommendation.",
    "cycle_unsupported": "Seconds and minutes are not supported yet.",
    "cycle_derived": "Estimated from {what}: {value}. Bind H to make it the business's own.",
    "cycle_set": "H = {value}, set by {who}",
    "cycle_none": "Unbound — no horizon or timeline to estimate it from.",
    "cycle_write_off": "Write-off recommendation after ≈ {value} (H + 10%).",
    "assess": "What would this mean for this business?",
    "assess_tip": "The assessor (DeepSeek) reads this business, the authoring guide and this route's glossary entries, "
                  "and says what the instrument would mean here and whether it is viable",
    "assess_again": "Assess again",
    "assessing": "The assessor reads the business…",
    "assessed": "Assessed {when}",
    "assessment_stale": "The draft changed since this assessment — assess it again before committing.",
    "commit": "Commit instrument change",
    "commit_anyway": "Commit anyway",
    "commit_tip": "Record this instrument; the robots then rebuild the market for it",
    "commit_confirm_title": "Commit “{name}”?",
    "commit_confirm": "The business's instrument becomes **{name}** (route `{route}`). {how}",
    "commit_how_change": "The robots rebuild the market for it — the description, the decision line item, the scheme, "
                         "the data and the menu — through a business change that starts at once (a P34 fit still "
                         "running ends for the previous menu, and its result is not used). Until it ends, the Market, "
                         "Data, Schedule, Menus and Portfolios tabs show what was built for the previous instrument.",
    "commit_how_terms": "Same route, other terms: the robots rebuild the decision line item, the labels and the menus "
                        "for them through a business change from Assemble — it starts at once, or once a P34 fit still "
                        "running has answered.",
    "commit_replaces": "It takes priority over business change #{seq} ({what}, {status}): that change is replaced, and "
                       "the new one carries what it still owed.",
    "commit_busy": "Business change #{seq} ({what}), which you or your agent asked for, is still {status} — it is never "
                   "dropped for a later change: wait for it to end, or cancel it on the Market tab, then commit.",
    "commit_how_record": "The business has not started yet: the robots build it for this instrument from the start.",
    "commit_how_note": "Only observations or commentary change: recorded at once, nothing is rebuilt — the robots "
                       "read them at their next pass.",
    "commit_how_covered": "Business change #{seq}, which waits to rebuild the market from Discover, carries these terms "
                          "too — nothing else is filed.",
    "commit_how_revert": "Back to the instrument the market is built for: business change #{seq}, which waits to "
                         "rebuild it, is cancelled — nothing is rebuilt.",
    "testing_commit": "In testing: {note}",
    "short_commit": "This is a short (collect first, then cover): the app does not send short menus to P34 yet — the "
                    "business's fits wait until it does.",
    "q_p34": "P34 decides the quantity at every menu — never bound here",
    "cycle_pending": "It becomes {value} when business change #{seq} is done.",
    "current_assessment": "Assessment of this instrument",
    "not_assessed": "Not assessed yet",
    "override_confirm": "The assessor judged it **not viable** for this business. Commit it anyway?",
    "committed": "Instrument committed",
    "discard": "Discard changes",
    "discard_confirm": "Discard the draft? The current instrument stays as it is.",
    "discarded": "Draft discarded",
    "saved": "Draft saved",
    "not_saved": "Not saved — the connection or the server lost it; sending it again…",
    "proposal": "The robot proposes another instrument",
    "proposal_open": "Open it as a draft",
    "proposal_open_tip": "Load it into the explorer below as your draft — inspect it, assess it and commit it yourself",
    "proposal_dismiss": "Dismiss",
    "proposal_dismiss_tip": "Throw the proposal away — the instrument stays as it is",
    "proposal_replace": "The robot's proposal replaces your draft — what you set in it is not kept.",
    "proposal_apply": "Apply",
    "proposal_apply_anyway": "Apply anyway",
    "proposal_apply_tip": "Make it the business's instrument now, as your choice — no draft and no assessment; asks to "
                          "confirm what changes",
    "proposal_apply_title": "Apply “{name}”?",
    "proposal_apply_lead": "The business's instrument becomes **{name}** (route `{route}`), recorded as your choice — "
                           "what Open it as a draft and Commit would record. Against the current instrument:",
    "proposal_apply_draft": "Your draft stays as it is: committing it later replaces this instrument.",
    "proposal_applied": "Applied",
    "history": "Earlier versions",
    "verdict": "Verdict",
    "fits": "Why it fits",
    "risks": "Risks",
    "changes": "What would change",
    "data_needed": "Data it needs",
    "p34": "How P34 would decide",
    "level": LEVEL_WORDS,
    "level_tip": LEVEL_TIPS,
    "verdicts": VERDICT_WORDS,
    "close_dialog": "Close",
    "change_card": "Business change",
    "tab_waiting": "the instrument waits for your decision",
    "changes_vs": "Against the current instrument",
    "unsupported_badge": "Not supported yet — work in progress",
    "lift_others": "With any other policy or exit policy: {level} — {why}",
    "flow": "How it works",
    "caption": "{name}: {value}",
    "caption_sep": ", ",
    "commit_how_exit": "Same route, another exit policy (how the sale is priced and executed): the robots rebuild the "
                       "decision line item, the labels and the menus for it through a business change from Assemble "
                       "— two policies on one route sell, and label, differently.",
    "commit_how_terms_exit": "Same route, other terms and another exit policy: the robots rebuild the decision line "
                             "item, the labels and the menus for them through a business change from Assemble.",
    "exit_card": "Exit policy",
    "exit": {
        "title": "Exit pricing & execution",
        "pricing": "Exit pricing",
        "none_option": "None — sell as the route says",
        "none_cap": "None",
        "none": "No exit policy: the route's sell arrangement decides the sale.",
        "update": "Price updates",
        "execution": "Execution",
        "remove": "Remove the exit policy",
        "chip": "Exit pricing: {profile}",
        "status_set": "Set",
        "status_robot": "The robot sets {n} details",
        "status_robot_1": "The robot sets 1 detail",
        "status_choose": "Choose {names}",
        "status_invalid": "Not valid",
        "robot_tip": "Every number and text of this policy is the robot's: it sets them from evidence when it builds for "
                     "the policy (Full brief lists them). Where the reference price comes from, and how old it may be, "
                     "you can set on the Data tab once this policy is in force.",
        "card_details": "Details the robot set",
        "card_data": "Reference price for selling (the Data tab)",
        "card_draft": "Not set yet: {names}. The robot sets them; the sale's executor starts once they are set.",
        "proposal_draft": "Proposed with {names} not set yet: the robot sets them once it is recorded.",
        "card_choose": "Not chosen yet: {names} — yours to choose in the Exit pricing block.",
        "proposal_choose": "Proposed with {names} not chosen — yours to choose in the Exit pricing block.",
        "no_route": "Choose a route: the policy is checked against its sell arrangement.",
        "conflict": "This route cannot carry the policy:",
        "proposed": "Compatible route: {family} · sells {sell}",
        "proposed_family": "Compatible route: {family} (another policy family) · sells {sell}",
        "proposed_none": "No route of the catalogue carries this policy — change the profile or its choices.",
        "use_route": "Use compatible route",
        "use_route_tip": "Selects the compatible route, keeping your purchase and venue where it can — Undo goes back.",
        "export_off": "The configuration cannot be downloaded: {why}",
        "brief_head": "{profile} — reference: {reference}; update: {update}; execution: {execution}.",
        "brief_setting": "{label} = {value}",
        "brief_sep": " · ",
        "brief_unbound": "Unbound: {names}.",
    },
    "lines": {
        "title": "Line items",
        "required": "Required",
        "f_grouping": "Grouping",
        "f_bundling": "Bundling",
        "q_grouping": "How is line-item volume grouping established?",
        "q_bundling": "How is bundling handled?",
        "m_single_unit": "Single unit bought and sold (not supported by P34 yet)",
        "m_product_id": "Product ID exact match (ticker, UPC, ASIN or another identifier)",
        "m_features": "Selected features match + thresholds",
        "m_embedding": "Embedding distance + threshold",
        "b_none": "No bundling",
        "b_bundle": "Bundling (not supported yet)",
        "b_unbundle": "Unbundling (not supported yet)",
        "badge_none": "Not recorded",
        "badge_draft": "Draft — missing {names}",
        "badge_invalid": "Draft — not valid yet",
        "badge_robot": "The robot fills the details",
        "badge_robot_tip": "Still to record: {names}. The robot records them when it builds for this rule; the check "
                           "before the fit judges them.",
        "badge_unsupported": "Not supported yet",
        "badge_testing": "In testing",
        "badge_recorded": "Recorded",
        "badge_local": "Draft",
        "badge_local_tip": "Its status is shown once the draft has a route.",
        "badge_unsaved_tip": "Not saved yet: its status is shown once the draft is saved.",
        "rule_line": "The rule: {summary}",
        "card": "Line items",
        "card_none": "Not recorded — the instrument does not say how units are grouped or how bundling is handled.",
        "card_details": "The rule in detail",
        "miss": {
            "grouping.method": "how the items are grouped", "grouping.id.levels": "the product ID",
            "grouping.features": "the features", "grouping.combine": "how the features are combined",
            "grouping.threshold": "the limit of one line", "grouping.widen_to": "how far the limit may be widened",
            "grouping.sales_by": "how sales are matched", "grouping.embedding": "the embedding model",
            "grouping.aggregate": "one line's options", "grouping.why": "why this grouping",
            "bundling.mode": "how bundling is handled", "bundling.units": "what is joined or split",
            "bundling.ratio": "how many per line", "venues": "the venues",
            "identifiable": "whether every venue can tell the item", "identifiable_note": "which venues cannot, and why",
            "name": "the ID name", "kind": "the kind of ID", "menu_column": "the menu column",
            "sales_column": "the sales column", "type": "the type", "scale": "how it is compared",
            "tolerance": "the tolerance", "weight": "the weight", "as_of": "the decision-time value", "why": "the reason",
            "venue": "the venue's name", "side": "buys or sells", "id_column": "the id column",
            "item_id": "the venue's item id", "maps": "how a line maps to it", "order": "which items an order buys",
            "model": "the model", "model_version": "the model version", "text": "the text columns",
            "dimensions": "the vector width", "store": "the vector store", "sales_text": "the sales text columns",
            "threshold": "the limit of one line", "rule": "one line's options", "price": "the sale price of a line",
        },
        "miss_row": {"levels": "ID {n}", "features": "feature {n}", "venues": "venue {n}"},
    },
}

EXPLORER_WORDS = {
    "names": {"family": "Operating policy", "buy_bundle": "Buy arrangement", "sell_bundle": "Sell arrangement",
              "q": "Quantity (q)", "H_days": "Horizon (days)"},
    "sections": {"opening": "Opening", "policy": "Operating policy", "exit": "Exit or payment", "cover": "Cover",
                 "settlement": "Settlement", "deployment": "Deployment", "operation": "Operation",
                 "profit": "Profit calculation", "conditions": "Market conditions", "example": "Example terms",
                 "exit_policy": "Exit pricing and execution"},
    "base_short": "Collect proceeds first and take on the delivery or replacement obligation.",
    "base_attempt": "Commit the cost or deposit for one attempt or assignment.",
    "base_account": "Fund one reusable trading balance. Keep all trades and external transfers attributable to that "
                    "balance.",
    "verbs": {"asset": "Acquire the asset or right", "attempt": "Source the input or fund the attempt",
              "account": "Source the purchase legs", "short": "Make the opening sale"},
    "horizon_line": "The position has a {h}-day horizon.",
    "example_horizon": "The example horizon is {label}.",
    "context_pattern": "The modeled pattern is {pattern}{origin}.",
    "context_origin": ", initiated by {actor}",
    "context_initiates": "{actor} initiates the action.",
    "context_actor_unknown": "The initiating actor is unknown.",
    "context_none": "The policy assumes ordinary price taking.",
    "context_no_actor": "The preset identifies no initiating actor.",
    "the_horizon": "the horizon",
    "the_quantity": "the selected quantity",
    "q_p34": "P34 decides the quantity at every menu — never bound here",
    "h_meaning": "Bound the position to {label} from commitment, with the variant’s stated treatment of any remaining "
                 "exposure.",
    "override_meaning": " This allowed observation has no catalog example. It overrides the example value and keeps "
                        "the policy candidates available.",
    "applies": " Applies to this deployment.",
    "definitions": {
        "market_impact": {"no_impact": "The instrument assumes a price-taking action with negligible response at the "
                                       "selected scale and horizon."},
        "impact_actor": {"none": "The instrument identifies no material initiating actor."},
    },
    "ui": {
        "title": "Instrument explorer",
        "intro": "Start with any choice. Each count is the number of routes that fit.",
        "rules": "How routes combine",
        "selections": "Selections",
        "undo": "Undo",
        "clear": "Clear",
        "no_selections": "No selections",
        "remove": "Remove this selection. ",
        "release": "Configured route ×",
        "release_hint": "Release the configured route and keep your other selections.",
        "inspector": "Selection details",
        "choose": "Choose an option",
        "choose_text": "Select an option to read its full description.",
        "matching_route": "Matching route",
        "deployment_parameter": "Deployment parameter",
        "unit": "Unit · ",
        "buy": "Buy · ",
        "sell": "Sell · ",
        "brief": "Instrument brief",
        "status_draft": "Draft",
        "status_configured": "Configured",
        "status_current": "Current",
        "shortname": "instrument_shortname",
        "full": "Full brief",
        "copy": "Copy brief",
        "copied": "Brief copied.",
        "copy_title": "Copy instrument brief",
        "release_prompt": "Release a selection to find a route.",
        "begin_prompt": "Choose a policy, counterparty or route to begin the instrument brief.",
        "results": "Matching routes",
        "search": "Find a policy, channel or route ID",
        "search_label": "Find a matching route by policy, channel or candidate ID",
        "order": "One route per matching policy appears first.",
        "prev": "‹ Previous",
        "next": "Next ›",
        "page": "Page {n} of {pages}",
        "zero_routes": "0 routes",
        "try_search": "Try a different route ID or search term.",
        "release_more": "Release a selection to see more routes.",
        "totals": "<b>{n}</b> matching {routes} across <b>{f}</b> {policies}",
        "route_1": "route", "route_n": "routes", "policy_1": "policy", "policy_n": "policies",
        "coverage": "{buy} buy arrangements · {sell} sell arrangements",
        "opening_commitment": "Opening commitment",
        "deployment_inputs": "Deployment inputs",
        "no_matches": "No matches",
        "unbound": "Unbound",
        "configured_route": "Configured route",
        "deployment_parameters": "Deployment parameters",
        "params_note": "Set quantity and horizon in the main explorer. Numeric terms and market observations apply to "
                       "this deployment.",
        "download": "Download configuration",
        "close": "Close",
        "valid_whole": "Enter a valid whole number for {name}.",
        "valid_number": "Enter a valid number for {name}.",
        "rules_title": "How routes combine",
        "rules_1": "Each configuration combines one operating policy, one buy arrangement and one sell arrangement. An "
                   "arrangement specifies its counterparty, pricing mechanism and venue scope.",
        "rules_2": "The explorer expands {f} policies × {b} buy arrangements × {s} sell arrangements. It keeps each "
                   "triple whose arrangements meet the policy’s requirements and whose venue scopes can coexist. That "
                   "gives <b>{n} selectable routes</b>.",
        "rules_3": "For example, selling on one of several buying venues requires multiple buying venues. A policy that "
                   "transfers inventory to another market needs a different selling venue. Buying from a dealer itself "
                   "places no such restriction on the exit.",
        "rules_4": "Each option count shows how many routes can use it with your other filters. Quantity, horizon and "
                   "market observations describe the selected deployment and leave the route count unchanged.",
        "buy_req": "Buy requirements",
        "sell_req": "Sell requirements",
        "venue_rule": "Venue rule",
        "ordinary": "Ordinary purchase required",
        "any_side": "Any arrangement on this side.",
        "noscript": "This explorer needs JavaScript to evaluate instrument choices.",
    },
}

_lock = threading.Lock()
_cat: dict[str, Any] = {"key": None, "eng": None}


class Invalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class Refused(Exception):
    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code
        self.text = text



def _parse_glossary(text: str) -> list[tuple[str, str, str]]:
    """(section, term, definition) in the glossary's order."""
    out, cur = [], ""
    for line in text.split("\n"):
        if " — " in line:
            term, _, d = line.partition(" — ")
            out.append((cur, term.strip(), d.strip()))
        elif line.strip():
            cur = line.strip()
    return out


class Grammar:
    """The imported grammar, indexed (one per set of files: `grammar()`)."""

    def __init__(self, doc: dict, guide: str, glossary: str, support: dict, overlay: dict | None = None):
        self.doc = doc
        self.catalog = doc["catalog"]
        self.words = doc.get("words") or {}
        self.version = str(doc.get("version") or "")
        self.guide = guide
        self.glossary_text = glossary
        self.support = support
        spec = doc["spec"]
        self.orig = (len(spec["families"]), len(spec["buy_bundles"]), len(spec["sell_bundles"]))
        ov = overlay or {}
        app = ov.get("append") or {}
        lists = {}
        for k in ("families", "buy_bundles", "sell_bundles"):
            have = {x["id"] for x in spec[k]}
            lists[k] = [*spec[k], *(x for x in app.get(k) or [] if x["id"] not in have)]
        oc = ov.get("original_counts") or {}
        orig = (int(oc.get("families") or 0), int(oc.get("buy") or 0), int(oc.get("sell") or 0))
        if all(orig) and all(n <= len(lists[k]) for n, k in zip(orig, lists)):
            self.orig = orig
        if any(len(lists[k]) != len(spec[k]) for k in lists):
            self.version = str(ov.get("catalog_version") or self.version)
        self.spec = {**spec, **lists, "version": self.version, "orig_counts": list(self.orig)}
        for fld, add in (("operations", ov.get("operations") or {}), ("close_rule", ov.get("close_rules") or {})):
            have = (self.catalog.get("fields") or {}).get(fld)
            if add and have:
                self.catalog = {**self.catalog, "fields": {**self.catalog["fields"], fld: {
                    **have, "values": {**have["values"], **{k: v for k, v in add.items() if k not in have["values"]}}}}}
        self.families = self.spec["families"]
        self.buys = self.spec["buy_bundles"]
        self.sells = self.spec["sell_bundles"]
        self.fi = {f["id"]: i for i, f in enumerate(self.families)}
        self.bi = {b["id"]: i for i, b in enumerate(self.buys)}
        self.si = {s["id"]: i for i, s in enumerate(self.sells)}
        self.params = self.spec["parameters"]
        self.presets = {r["base"] + "/" + r["variant"]: {
            **r, "binding": {k: v for k, v in r["binding"].items() if k != "blank"}} for r in self.catalog["recipes"]}
        self.preset_routes = self.spec.get("preset_routes") or {}
        self.glossary = _parse_glossary(glossary) + self._appended_terms(ov)
        self.terms: dict[str, list[tuple[str, str]]] = {}
        for sec, term, d in self.glossary:
            self.terms.setdefault(term, []).append((sec, d))
        self.obs_values = {f: list(self.catalog["fields"][f]["values"]) for f in OBSERVATIONS}
        self._fam_routes: dict[str, list[tuple[int, int]]] = {}
        self._count: int | None = None
        vals: dict[str, set] = {k: set() for k in STRUCTURAL}
        for f in self.families:
            for k, v in f["structural_choices"].items():
                vals[k].add(v)
            vals["family"].add(f["id"])
        for b in self.buys:
            vals["buy_from"].add(b["role"]); vals["buy_price"].add(b["price"]); vals["buy_venues"].add(b["scope"])
            vals["buy_bundle"].add(b["id"])
        for s in self.sells:
            vals["sell_to"].add(s["role"]); vals["sell_price"].add(s["price"]); vals["sell_venues"].add(s["scope"])
            vals["sell_bundle"].add(s["id"])
        self.pin_values = vals
        self.steps = set(self.catalog["fields"]["operations"]["values"])

    def _appended_terms(self, ov: dict) -> list[tuple[str, str, str]]:
        if not ov:
            return []
        from . import exit_policy
        return exit_policy.glossary_entries(self.families, self.buys, self.sells, self.orig, ov)

    @staticmethod
    def fits(bundle: dict, req: dict) -> bool:
        return all(bundle.get(k) in v for k, v in (req or {}).items())

    @classmethod
    def sell_fits(cls, family: dict, sell: dict) -> bool:
        if not cls.fits(sell, family["sell_requires"]):
            return False
        alts = family.get("sell_any")
        return not alts or any(cls.fits(sell, a) for a in alts)

    @staticmethod
    def route_fits(family: dict, buy: dict, sell: dict) -> bool:
        if sell["scope"] == "one_of_buy_venues" and buy["scope"] != "multiple":
            return False
        if sell["scope"] == "same_as_buy" and buy["scope"] == "internal":
            return False
        rule = family["routing_rule"]
        if rule == "outside_buy_set":
            return sell["scope"] == "different_from_buy"
        if rule == "single_shared_market":
            return sell["scope"] == "same_as_buy" and buy["scope"] == "one"
        return rule == "as_selected"

    def why_not(self, f: dict, b: dict, s: dict) -> str:
        if not self.fits(b, f["buy_requires"]):
            return f"{b['id']} does not meet {f['id']}'s buy filter ({_req_words(f['buy_requires'])})"
        if not self.sell_fits(f, s):
            req = _req_words(f["sell_requires"]) + ("; one of: " + " | ".join(_req_words(a) for a in f["sell_any"])
                                                    if f.get("sell_any") else "")
            return f"{s['id']} does not meet {f['id']}'s sell filter ({req})"
        if not self.route_fits(f, b, s):
            return ("the venue rules exclude it (selling on one_of_buy_venues needs buy scope multiple; same_as_buy "
                    "excludes buy scope internal; " + (self.spec.get("routing_rules") or {}).get(f["routing_rule"], "")
                    + ")")
        return ""

    def family_routes(self, fid: str) -> list[tuple[int, int]]:
        if fid not in self._fam_routes:
            f = self.families[self.fi[fid]]
            bo = [i for i, b in enumerate(self.buys) if self.fits(b, f["buy_requires"])]
            so = [i for i, s in enumerate(self.sells) if self.sell_fits(f, s)]
            self._fam_routes[fid] = [(bi, si) for bi in bo for si in so
                                     if self.route_fits(f, self.buys[bi], self.sells[si])]
        return self._fam_routes[fid]

    def route_count(self) -> int:
        if self._count is None:
            self._count = sum(len(self.family_routes(f["id"])) for f in self.families)
        return self._count

    def shortname(self, fi: int, bi: int, si: int) -> str:
        of, ob, os_ = self.orig
        b, s = self.buys[bi], self.sells[si]
        tail = _base36((fi * ob + bi) * os_ + si) if fi < of and bi < ob and si < os_ else f"x{fi}_{bi}_{si}"
        return "-".join((self.families[fi]["id"], ROLE_ALIAS.get(b["role"], b["role"]),
                         ROLE_ALIAS.get(s["role"], s["role"]), tail))

    def row(self, fi: int, bi: int, si: int) -> dict:
        """A route as the explorer's candidate row."""
        f, b, s = self.families[fi], self.buys[bi], self.sells[si]
        sc = f["structural_choices"]
        return {"id": ".".join((f["id"], b["id"], s["id"])), "family": f["id"], "buy_bundle": b["id"],
                "sell_bundle": s["id"], **sc, "buy_from": b["role"], "buy_price": b["price"], "buy_venues": b["scope"],
                "sell_to": s["role"], "sell_price": s["price"], "sell_venues": s["scope"],
                "step": sc["operations"].split(" > "), "shortname": self.shortname(fi, bi, si), "F": fi, "B": bi,
                "S": si}

    def resolve(self, ref: Any) -> tuple[dict | None, str]:
        t = str(ref or "").strip()
        if not t:
            return None, "empty"
        parts = t.split(".")
        if len(parts) == 3:
            fid, bid_, sid = parts
            if fid not in self.fi:
                return None, f"no policy family {fid!r}"
            if bid_ not in self.bi:
                return None, f"no buy arrangement {bid_!r}"
            if sid not in self.si:
                return None, f"no sell arrangement {sid!r}"
            fi, bi, si = self.fi[fid], self.bi[bid_], self.si[sid]
            why = self.why_not(self.families[fi], self.buys[bi], self.sells[si])
            return (None, why) if why else (self.row(fi, bi, si), "")
        x = re.match(r"^([a-z0-9_]+)-([a-z0-9_]+)-([a-z0-9_]+)-x(\d+)_(\d+)_(\d+)$", t)
        if x:
            fi, bi, si = int(x.group(4)), int(x.group(5)), int(x.group(6))
            if fi >= len(self.families) or bi >= len(self.buys) or si >= len(self.sells) or \
                    self.shortname(fi, bi, si) != t:
                return None, "no route has this instrument_shortname"
            why = self.why_not(self.families[fi], self.buys[bi], self.sells[si])
            return (None, why) if why else (self.row(fi, bi, si), "")
        m = re.match(r"^([a-z0-9_]+)-([a-z0-9_]+)-([a-z0-9_]+)-([0-9a-z]+)$", t)
        if m:
            try:
                n = int(m.group(4), 36)
            except ValueError:
                return None, "its n is not base 36"
            of, ob, os_ = self.orig
            si = n % os_
            bi = (n // os_) % ob
            fi = n // os_ // ob
            if fi >= of or self.shortname(fi, bi, si) != t:
                return None, "no route has this instrument_shortname"
            why = self.why_not(self.families[fi], self.buys[bi], self.sells[si])
            return (None, why) if why else (self.row(fi, bi, si), "")
        return None, "neither F.B.S literal ids nor an instrument_shortname"

    def family(self, fid: str) -> dict | None:
        i = self.fi.get(fid)
        return self.families[i] if i is not None else None

    def define(self, term: str, section: str = "") -> str:
        for sec, d in self.terms.get(term, []):
            if not section or section in sec:
                return d
        return ""

    def terms_of(self, family_id: str) -> list[str]:
        f = self.family(family_id) or {}
        return list(f.get("parameter_names") or ALWAYS_TERMS)

    def support_of(self, row: dict | None, obs: dict | None = None, h_days: float | None = None,
                   policy: dict | None = None) -> dict:
        if not row:
            return {"level": "unsupported", "label": LEVEL_WORDS["unsupported"], "note": "", "caps": [],
                    "short_h": False, "not_allowed": self.not_allowed(obs)}
        fam = (self.support.get("families") or {}).get(row["family"]) or {}
        level = fam.get("level") if fam.get("level") in LEVELS else "unsupported"
        notes = [fam.get("note") or ""]
        caps = []
        lift = fam.get("policy_lift") or {}
        lifted = isinstance(policy, dict) and policy.get("update") in (lift.get("update") or [])
        for arr in (row["buy_bundle"], row["sell_bundle"]):
            cap = (self.support.get("arrangement_caps") or {}).get(arr)
            if cap and lifted and arr in (lift.get("arrangements") or []):
                cap = {"max": lift.get("max"), "why": lift.get("why") or ""}
            if cap and cap.get("max") in LEVELS and _rank(cap["max"]) > _rank(level):
                level = cap["max"]
                caps.append({"arrangement": arr, "max": cap["max"], "why": cap.get("why") or ""})
                notes.append(cap.get("why") or "")
        short_h = h_days is not None and float(h_days) < H_MIN_DAYS
        if short_h:
            level = "unsupported"
            notes.insert(0, WORDS_UI["cycle_unsupported"])
        return {"level": level, "label": LEVEL_WORDS[level], "note": " ".join(n for n in notes if n).strip(),
                "caps": caps, "short_h": short_h, "not_allowed": self.not_allowed(obs)}

    def not_allowed(self, obs: dict | None) -> str:
        rule = self.support.get("not_allowed") or {}
        o = obs or {}
        if o.get("impact_pattern") in (rule.get("patterns") or []) and o.get("impact_actor") in (rule.get("actors") or []):
            return WORDS["not_allowed"].format(pattern=o["impact_pattern"], actor=o["impact_actor"])
        return ""

    def preset_not_allowed(self, key: str) -> str:
        p = self.presets.get(key)
        return self.not_allowed((p or {}).get("params")) if p else ""

    def cfg_not_allowed(self, cfg: dict) -> str:
        return self.not_allowed(cfg.get("observations")) or self.preset_not_allowed(cfg.get("preset") or "")

    def preset_terms(self, key: str) -> tuple[dict, dict]:
        p = self.presets.get(key)
        if not p:
            return {}, {}
        raw = {"H_days": js_number(p["params"].get("H_days")), **(p.get("example_params") or {})}
        params = {}
        for k, v in raw.items():
            f = _number(v)
            if k in P34_DECIDES or f is None:
                continue
            params[k] = int(f) if f == int(f) and abs(f) < 1e15 else f
        obs = {f: p["params"][f] for f in OBSERVATIONS if p["params"].get(f) is not None}
        return params, obs


def _rank(level: Any) -> int:
    return LEVELS.index(level) if level in LEVELS else len(LEVELS)


def _req_words(req: dict) -> str:
    return "; ".join(f"{k} in {', '.join(map(str, v))}" for k, v in (req or {}).items()) or "any"


def _base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n == 0:
        return "0"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out


def grammar() -> Grammar:
    """The grammar, read again when one of its files changes."""
    key = []
    from . import exit_policy
    for p in (EXPLORER, GUIDE, GLOSSARY, SUPPORT, exit_policy.FILE):
        try:
            key.append(p.stat().st_mtime_ns)
        except OSError:
            key.append(None)
    key = tuple(key)
    with _lock:
        if _cat["eng"] is None or _cat["key"] != key:
            doc = json.loads(EXPLORER.read_text(encoding="utf-8"))
            sup = json.loads(SUPPORT.read_text(encoding="utf-8")) if SUPPORT.exists() else {}
            _cat["eng"] = Grammar(doc, GUIDE.read_text(encoding="utf-8"), GLOSSARY.read_text(encoding="utf-8"), sup,
                                  exit_policy.overlay())
            _cat["key"] = key
        return _cat["eng"]


def resolve(ref: Any) -> dict | None:
    return grammar().resolve(ref)[0]


def preset_terms(key: str) -> tuple[dict, dict]:
    return grammar().preset_terms(key)


def unbound_terms(family: str, params: dict | None) -> list[str]:
    return [t for t in grammar().terms_of(family) if t not in P34_DECIDES and t not in (params or {})]


def _without_p34(params: Any) -> dict:
    return {k: v for k, v in params.items() if k not in P34_DECIDES} if isinstance(params, dict) else {}


def title_of(row: dict | None) -> str:
    """A route's name for people: its family's title and the shortname."""
    if not row:
        return ""
    f = grammar().family(row["family"]) or {}
    return f"{f.get('title') or row['family']} ({row['shortname']})"



_JS_SPACE = "\t\n\v\f\r                " \
            "  　﻿"
_JS_DECIMAL = re.compile(r"[+-]?(?:Infinity|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", re.A)
_JS_RADIX = re.compile(r"0([xXoObB])([0-9a-zA-Z]+)")


def js_number(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        try:
            return float(v)
        except OverflowError:
            return math.inf if v > 0 else -math.inf
    if not isinstance(v, str):
        return None
    t = v.strip(_JS_SPACE)
    if not t:
        return 0.0
    m = _JS_RADIX.fullmatch(t)
    if m:
        try:
            return float(int(m.group(2), {"x": 16, "o": 8, "b": 2}[m.group(1).lower()]))
        except (ValueError, OverflowError):
            return None
    if _JS_DECIMAL.fullmatch(t):
        return float(t.replace("Infinity", "inf"))
    return None


def _human(v: Any) -> str:
    s = str(v).replace("_", " ")
    return s[:1].upper() + s[1:]


def _cap(t: str) -> str:
    return t[:1].upper() + t[1:] if t else ""


def _label(g: Grammar, f: str, v: Any) -> str:
    if f == "base":
        return (g.words.get("baseInfo", {}).get(v) or {}).get("title") or str(v)
    if f == "variant":
        return (g.presets.get(v) or {}).get("title") or str(v)
    if f == "H_days":
        return f"{v} {'day' if str(v) == '1' else 'days'}"
    if f == "operations":
        return " → ".join(_human(x) for x in str(v).split(" > "))
    return (g.words.get("valueLabels", {}).get(f) or {}).get(v) or _human(v)


def _display(g: Grammar, f: str, v: Any) -> str:
    if f == "family":
        return (g.family(v) or {}).get("title") or str(v)
    if f in ("q", "H_days"):
        return js_num(v)
    return _label(g, f, v)


def _name(g: Grammar, k: str) -> str:
    return EXPLORER_WORDS["names"].get(k) or (g.words.get("fieldNames") or {}).get(k) or _human(k)


def _with_h(text: str, days: Any) -> str:
    if not days:
        return text
    d = str(days)
    text = re.sub(r"\bH-date\b", lambda _: "Day-" + d, text, flags=re.A)
    text = re.sub(r"\bH\b", lambda _: "day " + d, text, flags=re.A)
    return re.sub(r"\bq\b", lambda _: EXPLORER_WORDS["the_quantity"], text, flags=re.A)


def _bind(text: str, params: dict) -> str:
    h = params.get("H_days")
    q = params.get("q")
    hw = EXPLORER_WORDS["the_horizon"] if h is None else "day " + js_num(h)
    qw = EXPLORER_WORDS["the_quantity"] if q is None else js_num(q)
    text = re.sub(r"\bH\b", lambda _: hw, text, flags=re.A)
    return re.sub(r"\bq\b", lambda _: qw, text, flags=re.A)


def _terms(g: Grammar, s: dict, side: str, verb: str, force: bool = False) -> str:
    w = g.words
    buy = side == "buy"
    channel = (w.get("buySource" if buy else "buyer") or {}).get(s.get("buy_from" if buy else "sell_to"))
    price = (w.get("buyMethod" if buy else "sellMethod") or {}).get(s.get("buy_price" if buy else "sell_price"))
    where = (w.get("buyWhere" if buy else "sellWhere") or {}).get(s.get("buy_venues" if buy else "sell_venues"))
    main = (" ".join(x for x in (verb, channel, price) if x) + ".") if (channel or price or force) else ""
    return " ".join(x for x in (main, where) if x)


def _field_context(g: Grammar, s: dict) -> str:
    w = g.words
    sentences = []
    for pair in ((w["capacity"].get(s.get("sell_liquidity")), w["turnover"].get(s.get("market_liquidity"))),
                 (w["book"].get(s.get("order_book")), w["impact"].get(s.get("market_impact")))):
        clauses = [c for c in pair if c]
        if clauses:
            sentences.append(_cap(" and ".join(clauses)) + ".")
    actor = w["actor"]
    if s.get("impact_pattern") and s.get("impact_pattern") != "none":
        origin = actor.get(s.get("impact_actor"))
        sentences.append(EXPLORER_WORDS["context_pattern"].format(
            pattern=str(s["impact_pattern"]).replace("_", " "),
            origin=EXPLORER_WORDS["context_origin"].format(actor=origin) if origin else ""))
    elif actor.get(s.get("impact_actor")):
        sentences.append(EXPLORER_WORDS["context_initiates"].format(actor=_cap(actor[s["impact_actor"]])))
    if s.get("impact_actor") == "unknown":
        sentences.append(EXPLORER_WORDS["context_actor_unknown"])
    if not sentences and s.get("impact_pattern") == "none":
        sentences.append(EXPLORER_WORDS["context_none"])
    if not sentences and s.get("impact_actor") == "none":
        sentences.append(EXPLORER_WORDS["context_no_actor"])
    return " ".join(sentences)


def _phases(row: dict) -> dict:
    if not row.get("operateFrom"):
        return {"opening": "", "operating": row["policy"]}
    at = int(row["operateFrom"])
    leading = row["policy"][:at].strip(_JS_SPACE)
    leading = re.sub(r"[, ]*(?:and|then)\Z", "", leading, count=1)
    leading = re.sub(r"[, .]+\Z", "", leading, count=1)
    rest = _cap(row["policy"][at:])
    rest = rest.replace(" and close at H.", ".")
    rest = re.sub(r" Close (?:unsold stock )?at H\.\Z", "", rest, count=1)
    return {"opening": leading + ".", "operating": rest}


def _preset_narrative(g: Grammar, recipe: dict) -> dict:
    """buildNarrative([preset], [variant], {base, ...preset.params}): the preset's own stages."""
    s = {"base": recipe["base"], **recipe["params"]}
    h = s.get("H_days")
    w = g.words
    vb = EXPLORER_WORDS["verbs"]
    opn: list[str] = []
    base = s["base"]
    if base == "long.asset":
        opn.append(_terms(g, s, "buy", vb["asset"], True))
    elif base == "long.attempt":
        opn += [EXPLORER_WORDS["base_attempt"], _terms(g, s, "buy", vb["attempt"])]
    elif base == "long.account":
        opn += [EXPLORER_WORDS["base_account"], _terms(g, s, "buy", vb["account"])]
    elif base == "short.cover":
        opn += [EXPLORER_WORDS["base_short"], _terms(g, s, "sell", vb["short"])]
    phase = _phases(recipe)
    if phase["opening"]:
        opening = _with_h(phase["opening"], h)
        if base == "long.asset" and re.fullmatch(r"(Buy (inventory|stock|now)|Buy from a supplier on the designated "
                                                 r"marketplace)\.", opening):
            venue = "on one buying venue" if s.get("buy_venues") == "one" else ""
            opening = " ".join(x for x in ("Buy inventory", (w.get("buySource") or {}).get(s.get("buy_from")),
                                           (w.get("buyMethod") or {}).get(s.get("buy_price")), venue) if x) + "."
        opn = [opening]
    if s.get("lot_size") and not (s.get("lot_size") == "single" and s.get("divisibility") == "whole_unit"):
        opn.append((w.get("lotText") or {}).get(s["lot_size"]) or "")
    if s.get("divisibility"):
        opn.append((w.get("sizing") or {}).get(s["divisibility"]) or "")
    operate = [_with_h(phase["operating"], h)]
    close = [_with_h(recipe["binding"]["terminal"], h)]
    try:
        said = re.search(r"\bday " + str(h) + r"\b", close[0], re.I | re.A)
    except re.error:
        said = None
    if not said:
        close.append(EXPLORER_WORDS["example_horizon"].format(label=_label(g, "H_days", h).lower()))
    stages = [" ".join(x for x in lines if x) for lines in (opn, operate, close)]
    return {"stages": stages, "context": _field_context(g, s), "economics": _with_h(recipe["binding"]["profit"], h)}


def _exit_value(f: dict | None, v: Any) -> str:
    """A setting's value as the brief writes it: an enum by its option's label, a number as JavaScript writes it."""
    if f and f.get("type") == "enum":
        return next((o["label"] for o in f.get("options") or [] if o["id"] == v), str(v))
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return js_num(v)
    return str(v)


def exit_brief(pol: dict | None) -> str:
    from . import exit_policy
    if not pol:
        return ""
    w = WORDS_UI["exit"]
    prof = exit_policy.profiles().get(pol.get("profile")) or {}
    lab = {k: (exit_policy.option(k, pol.get(k)) or {}).get("label") or str(pol.get(k) or "")
           for k in exit_policy.SELECTORS}
    out = w["brief_head"].format(profile=prof.get("label") or pol.get("profile"), **lab)
    fields = {f["id"]: f for f in exit_policy.fields()}
    sets = [w["brief_setting"].format(label=(fields.get(k) or {}).get("label") or k, value=_exit_value(fields.get(k), v))
            for k, v in (pol.get("settings") or {}).items()]
    if sets:
        out += " " + w["brief_sep"].join(sets) + "."
    miss = exit_policy.report(pol)["missing_bindings"]
    if miss:
        out += " " + w["brief_unbound"].format(names=", ".join((fields.get(k) or {}).get("label") or k for k in miss))
    return out


def brief(row: dict, params: dict | None = None, obs: dict | None = None, preset: str = "",
          pins: dict | None = None, steps: list | None = None, exit_policy: dict | None = None) -> list[list[str]]:
    g = grammar()
    params = params or {}
    obs = obs or {}
    sec = EXPLORER_WORDS["sections"]
    fam = g.family(row["family"]) or {}
    buy = g.buys[g.bi[row["buy_bundle"]]]
    sell = g.sells[g.si[row["sell_bundle"]]]
    short = row["base"] == "short.cover"
    first, last = (sell, buy) if short else (buy, sell)
    intro = ((g.words.get("baseInfo") or {}).get(row["base"]) or {}).get("blurb") or ""
    sections: list[list[str]] = []
    sections.append([sec["opening"], " ".join(x for x in (intro, first["terms"], first["routing"]) if x)])
    sections.append([sec["policy"], fam.get("policy") or ""])
    sections.append([sec["cover"] if short else sec["exit"], last["terms"] + " " + last["routing"]])
    chips = bool(pins) or bool(steps) or bool(obs) or bool(params)
    h = params.get("H_days")
    fields = g.catalog["fields"]
    if chips:
        close = [_with_h(fields["close_rule"]["values"][row["close_rule"]], js_num(h) if h is not None else None)]
        if h is not None:
            close.append(EXPLORER_WORDS["horizon_line"].format(h=js_num(h)))
        close.append(_with_h(fields["cash_return"]["values"][row["cash_return"]], js_num(h) if h is not None else None))
        sections.append([sec["settlement"], " ".join(x for x in close if x)])
    else:
        sections.append([sec["settlement"], fields["close_rule"]["values"][row["close_rule"]] + " "
                         + fields["cash_return"]["values"][row["cash_return"]]])
    bp = {k: v for k, v in params.items() if k in (fam.get("parameter_names") or [])}
    ctx = [f"{_name(g, k)} = {_display(g, k, v)}" for k, v in obs.items()]
    pp = [f"{_name(g, k)} = {js_num(v)}" for k, v in bp.items()]
    if ctx or pp:
        sections.append([sec["deployment"], " · ".join(ctx + pp) + "."])
    out = [[k, v if k == sec["deployment"] else _bind(v, bp)] for k, v in sections]
    recipe = g.presets.get(preset) if preset else None
    if recipe and g.preset_routes.get(preset) == row["id"]:
        ex = _preset_narrative(g, recipe)
        out = [[k, t] for k, t in zip((sec["opening"], sec["operation"], sec["settlement"]), ex["stages"]) if t]
        if ex["economics"]:
            out.append([sec["profit"], ex["economics"]])
        if ex["context"]:
            out.append([sec["conditions"], ex["context"]])
        if recipe.get("common"):
            out.append([sec["example"], " · ".join(f"{_name(g, k)} = {js_num(v)}" for k, v in bp.items())])
    if exit_policy:
        out.append([sec["exit_policy"], exit_brief(exit_policy)])
    return out


def brief_text(row: dict, sections: list[list[str]]) -> str:
    return "\n\n".join([row["shortname"], *[f"{k}\n{v}" for k, v in sections]])



def human(sec: float | None) -> str:
    if sec is None:
        return ""
    s = float(round(float(sec)))
    for key, _, size, _ in reversed(UNITS):
        if s >= size and (s / size >= 1.5 or key == "s" or s % size == 0):
            v = s / size
            return f"{v:.0f} {key}" if abs(v - round(v)) < 0.05 else f"{v:.1f} {key}"
    return f"{s:.0f} s"


def unit_for(sec: float) -> str:
    sec = float(round(float(sec)))
    for key, _, size, _ in reversed(UNITS):
        if sec >= size * 1.5 or (sec >= size and sec % size == 0):
            return key
    return "s"


def cycle_meta() -> dict:
    """The control's scale and units (the tab draws the slider from it; the value is H_days)."""
    return {"floor_s": CYCLE_FLOOR_S, "min_s": CYCLE_MIN_S, "max_s": CYCLE_MAX_S, "presets": list(CYCLE_PRESETS),
            "units": [{"key": k, "label": label, "seconds": s, "supported": ok} for k, label, s, ok in UNITS],
            "write_off_k": WRITE_OFF_K, "min_days": H_MIN_DAYS, "max_days": H_MAX_DAYS}


def sensed_version(bid: str) -> dict | None:
    return _built_version(bid) if _pending_change(bid) else current(bid)


def _sensed(b: dict) -> dict | None:
    note = (b.get("meta") or {}).get("instrument_change")
    if isinstance(note, dict) and note.get("id"):
        return sensed_version(b["id"])
    return brief_of(b)


def fit_hold(b: dict) -> str:
    try:
        if (_sensed(b) or {}).get("base") == "short.cover":
            return WORDS["short_hold"]
        return WORDS["unsupported_hold"] if _stop_brief(b) else ""
    except Exception:
        return ""


def cycle_of(b: dict) -> dict:
    """The business's capital freeze (H): {seconds | None, unit, source: set | timeline | horizon | none, by, words}."""
    cur = _sensed(b)
    h = (cur or {}).get("h_days")
    if h is not None and float(h) > 0:
        s = float(h) * 86400.0
        return {"seconds": s, "unit": unit_for(s), "source": "set", "by": (cur or {}).get("source") or "",
                "words": human(s)}
    try:
        from . import scheme, timeline
        row = scheme.latest(b["id"])
        tl = ((row or {}).get("doc") or {}).get("timeline")
        if tl:
            f = timeline.facts(tl)
            done = f.get("freeze") or f.get("back") or f.get("done")
            if done and done > 0:
                return {"seconds": float(done), "unit": unit_for(float(done)), "source": "timeline", "by": "",
                        "words": human(float(done))}
    except Exception:
        pass
    try:
        from . import projections
        hh, _w, _src = projections.horizon(b, None, layer="p34")
        if hh:
            s = float(hh) * 3600.0
            return {"seconds": s, "unit": unit_for(s), "source": "horizon", "by": "", "words": human(s)}
    except Exception:
        pass
    return {"seconds": None, "unit": "", "source": "none", "by": "", "words": ""}



CONFIG_KEYS = ("route", "preset", "params", "observations", "paragraph", "comment", "exit_policy", "line_items")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _text(errs: list[str], v: Any, where: str, n: int = TEXT_MAX) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str) or len(v) > n:
        errs.append(WORDS["text"].format(where=where, n=n))
        return ""
    if CONTROL_RE.search(v):
        errs.append(WORDS["control"].format(where=where))
        return ""
    return v.strip()


def _number(v: Any) -> float | None:
    if isinstance(v, str) and not v.strip(_JS_SPACE):
        return None
    f = js_number(v)
    return f if f is not None and math.isfinite(f) else None


def clean_params(g: Grammar, row: dict | None, params: Any, errs: list[str], *, strict: bool = True,
                 draft: bool = False) -> dict:
    out: dict[str, Any] = {}
    if params in (None, ""):
        return out
    if not isinstance(params, dict):
        errs.append("params: an object {term: number} of the family's deployment terms")
        return out
    names = g.terms_of(row["family"]) if row else list(g.params)
    for k, v in params.items():
        if k in P34_DECIDES:
            if strict and not draft:
                errs.append(WORDS["q_never"])
            continue
        if k not in names:
            if strict:
                errs.append(WORDS["param_unknown"].format(k=k, family=(row or {}).get("family") or "the route",
                                                          keys=", ".join(n for n in names if n not in P34_DECIDES)))
            continue
        if v is None or (isinstance(v, str) and not v.strip(_JS_SPACE)):
            continue
        spec = g.params.get(k) or {}
        f = _number(v)
        integer = spec.get("type") == "integer"
        if f is None or (integer and f != int(f)):
            errs.append(WORDS["param_number"].format(k=k, integer=" (a whole number)" if integer else ""))
            continue
        if k == "quantity_increment" and f <= 0:
            errs.append(WORDS["param_positive"].format(k=k))
            continue
        if k in ("target_fraction", "stop_fraction", "reserve_price", "limit_price") and f < 0:
            errs.append(WORDS["param_level"].format(k=k))
            continue
        if k == "H_days":
            if f < 0:
                errs.append(WORDS["param_h"])
                continue
            if f < H_MIN_DAYS and not draft:
                errs.append(WORDS["h_short"].format(h=js_num(f), min=js_num(round(H_MIN_DAYS, 6))))
                continue
            if f > H_MAX_DAYS:
                errs.append(WORDS["h_long"].format(max=js_num(H_MAX_DAYS)))
                continue
        out[k] = int(f) if (integer or (f == int(f) and abs(f) < 1e15)) else f
    e, h = out.get("entry_deadline_days"), out.get("H_days")
    if e is not None and (e < 0 or (h is not None and e > h)):
        errs.append(WORDS["param_entry"].format(h=js_num(h) if h is not None else "unbound"))
        out.pop("entry_deadline_days", None)
    return out


def clean_obs(g: Grammar, obs: Any, errs: list[str]) -> dict:
    out: dict[str, str] = {}
    if obs in (None, ""):
        return out
    if not isinstance(obs, dict):
        errs.append("observations: an object {" + ", ".join(OBSERVATIONS) + "}")
        return out
    for k, v in obs.items():
        if k not in OBSERVATIONS:
            errs.append(WORDS["obs_unknown"].format(k=k, keys=", ".join(OBSERVATIONS)))
            continue
        if v is None or v == "":
            continue
        if not isinstance(v, str) or v not in g.obs_values[k]:
            errs.append(WORDS["obs_value"].format(k=k, values=", ".join(g.obs_values[k]), v=v))
            continue
        out[k] = v
    return out


def clean(body: Any, *, extra: tuple[str, ...] = ()) -> tuple[dict, list[str]]:
    """A configuration from a request — (the configuration, every error)."""
    errs: list[str] = []
    if not isinstance(body, dict):
        return {}, ["a JSON object: {route, preset?, params?, observations?, paragraph?, comment?, exit_policy?, "
                    "line_items?}"]
    g = grammar()
    allowed = (*CONFIG_KEYS, *extra)
    errs += [WORDS["unknown_field"].format(k=k, keys=", ".join(allowed)) for k in body if k not in allowed]
    ref = str(body.get("route") or "").strip()
    row = None
    if not ref:
        errs.append(WORDS["no_route"])
    else:
        row, why = g.resolve(ref)
        if not row:
            errs.append(WORDS["unknown_route"].format(route=ref, why=why))
    out: dict[str, Any] = {"route": row["id"] if row else ref}
    preset = str(body.get("preset") or "").strip()
    own = bool(preset and row and preset in g.presets and g.preset_routes.get(preset) == row["id"])
    if preset:
        if preset not in g.presets:
            errs.append(WORDS["preset_unknown"].format(key=preset))
        elif row and not own:
            errs.append(WORDS["preset_route"].format(key=preset, want=g.preset_routes.get(preset), route=row["id"]))
    raw_p, raw_o = body.get("params"), body.get("observations")
    if own and not raw_p and not raw_o:
        raw_p, raw_o = g.preset_terms(preset)
    out["params"] = clean_params(g, row, raw_p, errs)
    out["observations"] = clean_obs(g, raw_o, errs)
    out["preset"] = preset if not own or (out["params"], out["observations"]) == g.preset_terms(preset) else ""
    na = g.cfg_not_allowed(out)
    if na:
        errs.append(na)
    out["paragraph"] = _text(errs, body.get("paragraph"), "paragraph")
    out["comment"] = _text(errs, body.get("comment"), "comment")
    _secrets(errs, [("paragraph", out["paragraph"]), ("comment", out["comment"])])
    from . import exit_policy
    fam, sell = (g.family(row["family"]), g.sells[g.si[row["sell_bundle"]]]) if row else (None, None)
    pol, rep_ = exit_policy.clean(body.get("exit_policy"), family=fam, sell=sell)
    errs += rep_["validation_errors"] + ([rep_["conflict"]] if rep_["conflict"] else [])
    out["exit_policy"] = pol or {}
    if pol:
        _exit_secrets(errs, pol)
        out["preset"] = ""
    sec, lrep = LI.clean(body.get("line_items"))
    errs += [_lines_error(e) for e in lrep["errors"]]
    out["line_items"] = sec or {}
    return out, errs


def _lines_error(e: str) -> str:
    """A line-items error with its field's path (line_items.clean names the part inside the section)."""
    return e if e.startswith("line_items") else f"line_items.{e}"


def _lines_plain(li: Any) -> dict:
    """A section without the app's own `relaxed` (what two records are compared by, what an assessment is of, what a draft shows); {} when none."""
    if not isinstance(li, dict) or not li:
        return {}
    return {k: v for k, v in li.items() if k != "relaxed"}


def _exit_secrets(errs: list[str], pol: Any) -> None:
    got = (pol.get("settings") if isinstance(pol, dict) else None) or {}
    if isinstance(got, dict):
        _secrets(errs, [(f"exit_policy.settings.{k}", v) for k, v in got.items() if isinstance(v, str)])


def _secrets(errs: list[str], texts: list[tuple[str, str]]) -> None:
    try:
        from . import secretscan
        values = secretscan.own_values()
        for where, t in texts:
            if t and secretscan.refusal(t, where, values=values):
                errs.append(WORDS["secret"].format(where=where))
    except Exception:
        pass


def fingerprint(cfg: dict) -> str:
    """What an assessment is of: the whole configuration."""
    keep = {k: cfg.get(k) or ({} if k in ("params", "observations") else "") for k in CONFIG_KEYS
            if k not in ("exit_policy", "line_items") or cfg.get(k)}
    if keep.get("line_items"):
        keep["line_items"] = _lines_plain(keep["line_items"])
    return hashlib.sha256(json.dumps(keep, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


def _of_row(r: dict) -> dict:
    return {"route": r["route"], "preset": r.get("preset") or "", "params": r.get("params") or {},
            "observations": r.get("observations") or {}, "paragraph": r.get("paragraph") or "",
            "comment": r.get("comment") or "", "exit_policy": r.get("exit_policy") or {},
            "line_items": r.get("line_items") or {}}


def difference(a: dict | None, b: dict, *, as_built: bool = False) -> str:
    """What committing `b` over `a` changes: route | terms | note | nothing."""
    if not a or a.get("route") != b.get("route"):
        return "route"
    from . import exit_policy
    if (a.get("params") or {}) != (b.get("params") or {}) or \
            not exit_policy.same_terms(a.get("exit_policy") or {}, b.get("exit_policy") or {}):
        return "terms"
    la, lb = _lines_plain(a.get("line_items")), _lines_plain(b.get("line_items"))
    lines = "nothing"
    if la != lb:
        lines = "note" if (as_built and not la) or (la and lb and LI.same(la, lb)) or not _lines_committable(lb) \
            else "terms"
    if lines == "terms":
        return "terms"
    if lines == "note" or \
            any((a.get(k) or ({} if k == "observations" else "")) != (b.get(k) or ({} if k == "observations" else ""))
                for k in ("observations", "comment", "paragraph", "preset")):
        return "note"
    return "nothing"


def _lines_complete(li: Any) -> bool:
    try:
        return bool(li) and LI.report(li).get("status") == "complete"
    except Exception:
        return False


def _lines_committable(li: Any) -> bool:
    """A section the member may commit as the business's rule: no error and both of their choices made — the robot's details may still be missing (it fills them: line_items.committable)."""
    try:
        return bool(li) and LI.committable(LI.report(li))
    except Exception:
        return False


def lines_moved(a: dict | None, b: dict | None) -> bool:
    """Two configurations (or versions) are built by different grouping rules (their rule ids differ — a missing section has none)."""
    return not LI.same(_lines_plain((a or {}).get("line_items")) or None,
                       _lines_plain((b or {}).get("line_items")) or None)


def _only_lines(prev: dict | None, cfg: dict | None) -> bool:
    try:
        if not prev or not cfg or (prev.get("line_items") or {}) == (cfg.get("line_items") or {}):
            return False
        return difference({**_of_row(prev), "line_items": cfg.get("line_items") or {}}, cfg) == "nothing"
    except Exception:
        return False



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    out = dict(r)
    out["params"] = _without_p34(db.jload(r.get("params"), {}) or {})
    out["observations"] = db.jload(r.get("observations"), {}) or {}
    out["exit_policy"] = db.jload(r.get("exit_policy"), {}) or {}
    out["line_items"] = db.jload(r.get("line_items"), {}) or {}
    return out


def current(bid: str) -> dict | None:
    return _row(db.q1("SELECT v.* FROM instrument_versions v LEFT JOIN business_changes c ON c.id=v.change_id "
                      "WHERE v.business_id=? AND (v.change_id IS NULL OR c.id IS NULL OR c.status!='cancelled') "
                      "ORDER BY v.id DESC LIMIT 1", (bid,)))


def bundle_label(g: Grammar, side: str, bid: str) -> str:
    """An arrangement as the explorer names it (bundleLabel): counterparty · pricing · venues (· its suffix)."""
    buy = side == "buy_bundle"
    a = (g.buys[g.bi[bid]] if buy else g.sells[g.si[bid]])
    kind = " · " + _human(a["kind"]) if a.get("kind") in ("seller_lead", "media_placement") else ""
    return " · ".join((_label(g, "buy_from" if buy else "sell_to", a["role"]),
                       _label(g, "buy_price" if buy else "sell_price", a["price"]),
                       _label(g, "buy_venues" if buy else "sell_venues", a["scope"]))) + kind


def exit_suggested(row: dict | None, pol: dict | None) -> dict | None:
    from . import exit_policy
    if not pol:
        return None
    g = grammar()
    if row and not exit_policy.fits(g.family(row["family"]), g.sells[g.si[row["sell_bundle"]]], pol):
        return None
    s = exit_policy.suggest(g, row, pol)
    if not s:
        return None
    return {"route": s["id"], "shortname": s["shortname"], "family": s["family"],
            "family_title": (g.family(s["family"]) or {}).get("title") or s["family"],
            "family_changes": bool(row and row["family"] != s["family"]), "sell": s["sell_bundle"],
            "sell_label": bundle_label(g, "sell_bundle", s["sell_bundle"]), "buy": s["buy_bundle"],
            "support": g.support_of(s, policy=pol)["level"]}


def exit_policy_view(row: dict | None, pol: dict | None, *, stored: bool = False) -> dict | None:
    from . import exit_policy
    if not pol:
        fam = grammar().family(row["family"]) if row else None
        if fam and fam.get("requires_exit_policy"):
            return {"binding_status": "missing", "missing_bindings": ["exit_policy"],
                    "validation_errors": [exit_policy.required_words(fam)], "lines": [],
                    "items": [], "conflict": "", "suggested": None}
        return None
    g = grammar()
    fam, sell = (g.family(row["family"]), g.sells[g.si[row["sell_bundle"]]]) if row else (None, None)
    rep = exit_policy.report(pol, family=fam, sell=sell, stored=stored)
    out = exit_policy.export(pol, rep) or {}
    out["conflict"] = rep.get("conflict") or ""
    out["suggested"] = exit_suggested(row, pol) if out["conflict"] else None
    out["lines"] = exit_policy.describe(pol)
    out["items"] = exit_policy.setting_items(pol)
    out["missing_by_owner"] = exit_policy.missing_by_owner(pol)
    out["robot_sets"] = len(out["missing_by_owner"]["agent"]) + len(out["missing_by_owner"]["data"])
    out["owners"] = {k: exit_policy.owner_of(k) for k in (pol.get("settings") or {})}
    return out


def exit_policy_of(b: dict | str) -> dict | None:
    bid = b if isinstance(b, str) else b["id"]
    cur = current(bid)
    if not cur:
        return None
    row = grammar().resolve(cur["route"])[0]
    view = exit_policy_view(row, cur.get("exit_policy"), stored=True) or {}
    pol = cur.get("exit_policy") or None
    return {"version": cur["seq"], "route": cur["route"], "shortname": cur["shortname"], "family": cur["family"],
            "sell": row["sell_bundle"] if row else "", "sell_to": row["sell_to"] if row else "",
            "sell_price": row["sell_price"] if row else "", "close_rule": row["close_rule"] if row else "",
            "h_days": cur.get("h_days"), "params": cur.get("params") or {},
            "policy": pol, "binding_status": view.get("binding_status") or ("" if not pol else "draft"),
            "missing_bindings": view.get("missing_bindings") or [],
            "validation_errors": view.get("validation_errors") or [], "lines": view.get("lines") or [],
            "items": view.get("items") or []}


def history(bid: str, limit: int = 20) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM instrument_versions WHERE business_id=? ORDER BY id DESC LIMIT ?",
                                  (bid, limit))]


REVISION_RE = re.compile(r"^r(\d{1,9})$")


def _numbered_policy(bid: str, pol: Any, prev: dict | None, *, renumber: bool = False) -> Any:
    try:
        from . import exit_policy
        if not isinstance(pol, dict) or not pol:
            return pol
        pp = (prev or {}).get("exit_policy") or {}
        if pp and exit_policy.same_terms(pp, pol):
            had = str((pp.get("settings") or {}).get(exit_policy.REVISION) or "")
            return exit_policy.number(pol, had if had or not renumber else _next_revision(bid))
        return exit_policy.number(pol, _next_revision(bid))
    except Exception:
        return pol


def _next_revision(bid: str) -> str:
    from . import exit_policy
    pols: list[dict] = []
    for r in db.q("SELECT exit_policy FROM instrument_versions WHERE business_id=? AND exit_policy!=''", (bid,)):
        p = db.jload(r.get("exit_policy"), None)
        if isinstance(p, dict) and p:
            pols.append(p)
    try:
        for r in db.q("SELECT row FROM instrument_dropped WHERE business_id=?", (bid,)):
            row = db.jload(r.get("row"), None) or {}
            p = row.get("exit_policy") if isinstance(row, dict) else None
            p = db.jload(p, None) if isinstance(p, str) else p
            if isinstance(p, dict) and p:
                pols.append(p)
    except Exception:
        pass
    revs = [int(m.group(1)) for p in pols
            for m in [REVISION_RE.match(str((p.get("settings") or {}).get(exit_policy.REVISION) or ""))] if m]
    if revs:
        return f"r{max(revs) + 1}"
    distinct = {json.dumps(exit_policy.without_revision(p), sort_keys=True, ensure_ascii=False) for p in pols}
    return f"r{len(distinct) + 1}"


def store(b: dict, cfg: dict, *, source: str, chosen_by: str, by: str = "", why: str = "", run_id: str | None = None,
          assessment_id: int | None = None, override: bool = False, change_id: int | None = None,
          accepted_by: str = "", quiet: bool = False, line_accepted_by: str = "",
          line_applied: bool | None = None, renumber: bool = False, base: int | None = None) -> dict:
    """A new version of the business's instrument (the newest VERSIONS_KEPT are kept), its file and its signals."""
    g = grammar()
    bid = b["id"]
    row, why_not = g.resolve(cfg.get("route"))
    if not row:
        raise Invalid([WORDS["unknown_route"].format(route=cfg.get("route"), why=why_not)])
    na = g.cfg_not_allowed(cfg)
    if na:
        raise Invalid([na])
    cfg = {**cfg, "route": row["id"], "params": _without_p34(cfg.get("params"))}
    with db._write_lock:
        li, lsup, lkept, lprev = _lines_for_store(bid, cfg.get("line_items"), line_accepted_by)
        if base is not None and lprev and lprev.get("id") != base:
            cfg["exit_policy"] = _data_since(bid, cfg.get("exit_policy"), lprev, base)
        cfg["exit_policy"] = _numbered_policy(bid, cfg.get("exit_policy"), lprev, renumber=renumber)
        h = (cfg.get("params") or {}).get("H_days")
        sup = g.support_of(row, cfg.get("observations"), float(h) if h is not None else None, cfg.get("exit_policy"))
        lby, lapplied = _lines_marks(b, li, lprev, source, line_applied)
        seq = max(int((db.q1("SELECT MAX(seq) m FROM instrument_versions WHERE business_id=?", (bid,)) or {})
                      .get("m") or 0),
                  int((db.q1("SELECT MAX(seq) m FROM instrument_dropped WHERE business_id=?", (bid,)) or {})
                      .get("m") or 0)) + 1
        vid = db.insert("instrument_versions", {
            "business_id": bid, "seq": seq, "route": row["id"], "shortname": row["shortname"],
            "family": row["family"], "base": row["base"], "preset": cfg.get("preset") or "",
            "params": db.jdump(cfg.get("params") or {}), "observations": db.jdump(cfg.get("observations") or {}),
            "paragraph": cfg.get("paragraph") or "", "comment": cfg.get("comment") or "",
            "exit_policy": db.jdump(cfg["exit_policy"]) if cfg.get("exit_policy") else "",
            "line_items": db.jdump(li) if li else "", "line_support": lsup, "line_accepted_by": lkept,
            "line_items_by": lby, "line_applied": lapplied,
            "h_days": float(h) if h is not None else None,
            "source": source, "chosen_by": chosen_by, "by": by or SOURCE_WORDS.get(source, source), "why": why or "",
            "run_id": run_id, "support": sup["level"],
            "violation": "unsupported" if sup["level"] == "unsupported" else "",
            "accepted_by": accepted_by if sup["level"] == "unsupported" else "",
            "assessment_id": assessment_id, "override": int(bool(override)), "change_id": change_id,
            "catalog_version": g.version, "created_at": time.time()})
        old = db.q("SELECT id FROM instrument_versions WHERE business_id=? ORDER BY id DESC LIMIT -1 OFFSET ?",
                   (bid, VERSIONS_KEPT))
        if old:
            db.x(f"DELETE FROM instrument_versions WHERE id IN ({','.join('?' * len(old))})",
                 [r["id"] for r in old])
    rec = _row(db.q1("SELECT * FROM instrument_versions WHERE id=?", (vid,)))
    _brief(rec)
    _lines_question_follows(bid, lprev, rec)
    follows = _questions_follow(bid, lprev, rec, quiet=quiet)
    if not quiet:
        keep = [f"instrument:{vid}", f"{LINES_REF}{vid}", *follows]
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND category=? AND status='open' "
             f"AND ref NOT IN ({','.join('?' * len(keep))})", (db.now(), bid, CATEGORY, *keep))
        _close_backfill_questions(bid)
    _write_files(db.business(bid) or b)
    events.emit("supervisor", f"instrument v{seq}: {title_of(row)} — by {by or SOURCE_WORDS.get(source, source)}",
                business_id=bid, data={"instrument_version": vid})
    if not rec["violation"]:
        _stop_moot(bid)
    events.state(bid, "instrument")
    events.state(bid, "market")
    return rec


def _questions_follow(bid: str, prev: dict | None, rec: dict | None, *, quiet: bool) -> list[str]:
    try:
        if not prev or not rec or not (quiet or _only_lines(prev, _of_row(rec))):
            return []
        b = db.business(bid) or {}
        meta = b.get("meta") or {}
        old, new = prev["id"], rec["id"]
        plain_old, plain_new = _lines_plain(prev.get("line_items")), _lines_plain(rec.get("line_items"))
        obs_old, obs_new = prev.get("observations") or {}, rec.get("observations") or {}
        obs_moved = bool(quiet and obs_old != obs_new)
        whole = _lines_settled(b, rec)
        left = {str(t) for t in _policy_draft(b, rec)}

        def bound(g: Any) -> bool:
            return isinstance(g, dict) and g.get("kind") == "exit_policy" and bool(g.get("terms")) and \
                not ({str(t) for t in g["terms"]} & left)
        upd: dict[str, Any] = {}
        keep: list[str] = []
        gone = None
        d = meta.get("instrument_discrepancy")
        if isinstance(d, dict) and d.get("version") == old:
            p = d.get("proposal") if isinstance(d.get("proposal"), dict) else None
            carried = p is not None and _lines_plain(p.get("line_items")) == plain_old
            lines_moot = not quiet and d.get("status") == "open" and _lines_gap_d(d) and whole
            policy_moot = d.get("status") == "open" and d.get("kind") == "gap" and bound(d.get("gap"))
            moot = lines_moot or (not quiet and d.get("status") in ("open", "held") and p is not None and not carried)
            if not moot or lines_moot:
                nd = {**d, "version": new, **({"status": "superseded"} if lines_moot or policy_moot else {})}
                if carried and plain_new != plain_old:
                    nd["proposal"] = {**p, "line_items": plain_new}
                if p is not None and obs_moved:
                    np_ = nd.get("proposal") if isinstance(nd.get("proposal"), dict) else p
                    nd["proposal"] = {**np_, "observations": _obs_follow(p.get("observations"), obs_old, obs_new)}
                pr = nd.get("prior")
                if isinstance(pr, dict) and pr.get("version") == old:
                    nd["prior"] = {**pr, "version": new}
                upd["instrument_discrepancy"] = nd
                if nd.get("status") == "open" and nd.get("task"):
                    keep.append(f"{DISCREPANCY_REF}{nd.get('n')}")
                elif policy_moot and nd.get("task"):
                    gone = nd["task"]
        c = meta.get("instrument_correction")
        if isinstance(c, dict) and c.get("version") == old and not c.get("auto"):
            job = c.get("lines") if isinstance(c.get("lines"), dict) else None
            gap = c.get("gap") if isinstance(c.get("gap"), dict) else None
            if whole and plain_new != plain_old and _lines_main(c):
                upd["instrument_correction"] = None
            elif bound(gap):
                upd["instrument_correction"] = _lines_rest(b, c)
            else:
                nc = {**c, "version": new}
                if whole and plain_new != plain_old and job and not job.get("done"):
                    nc["lines"] = {**job, "done": True}
                if gap and gap.get("kind") == "exit_policy":
                    rest = [t for t in gap.get("terms") or [] if str(t) in left]
                    if rest != list(gap.get("terms") or []):
                        nc["gap"] = {**gap, "terms": rest}
                        if isinstance(c.get("policy"), dict):
                            nc["policy"] = rec.get("exit_policy") or {}
                upd["instrument_correction"] = nc
        cf = meta.get("instrument_conform")
        if isinstance(cf, dict) and cf.get("version") == old:
            upd["instrument_conform"] = {**cf, "version": new}
        marks = _gap_marks(b)
        if any(m.get("version") == old for m in marks.values()):
            upd["instrument_gap_asked"] = {k: {**m, "version": new} if m.get("version") == old else m
                                           for k, m in marks.items()}
        pp = meta.get("instrument_proposal")
        if isinstance(pp, dict):
            np_ = dict(pp)
            card_carried = _lines_plain(pp.get("line_items")) == plain_old
            if plain_new != plain_old and card_carried:
                np_["line_items"] = plain_new
            if obs_moved:
                np_["observations"] = _obs_follow(pp.get("observations"), obs_old, obs_new)
            if pp.get("base") == old and (quiet or card_carried):
                np_["base"] = new
            if np_ != pp:
                upd["instrument_proposal"] = np_
        if upd:
            db.merge_meta(bid, **upd)
        if gone:
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (db.now(), gone))
            events.state(bid, "tasks")
        return keep
    except Exception:
        return []


def _obs_follow(mine: Any, prev: Any, now: Any) -> dict:
    mine = mine if isinstance(mine, dict) else {}
    prev = prev if isinstance(prev, dict) else {}
    now = now if isinstance(now, dict) else {}
    out: dict[str, Any] = {}
    for k in dict.fromkeys([*mine, *prev, *now]):
        v = now.get(k) if mine.get(k) == prev.get(k) else mine.get(k)
        if v not in (None, ""):
            out[k] = v
    return out


def app_observe(b: dict, obs: dict, *, by: str) -> dict:
    try:
        cur = current(b["id"])
        if not cur:
            return {"ok": False, "why": WORDS_APP["none"]}
        errs: list[str] = []
        new = clean_obs(grammar(), obs, errs)
        if errs:
            return {"ok": False, "why": "; ".join(errs)}
        mine = dict(cur.get("observations") or {})
        merged = {**new, **mine} if cur.get("chosen_by") in OWNERS else {**mine, **new}
        if merged == mine:
            return {"ok": True, "changed": False}
        cfg = {**_of_row(cur), "observations": merged}
        rec = store(db.business(b["id"]) or b, cfg, source="app", chosen_by=cur.get("chosen_by") or "robot",
                    by=by or SOURCE_WORDS["app"], why=WORDS_APP["why"], assessment_id=cur.get("assessment_id"),
                    override=bool(cur.get("override")), change_id=cur.get("change_id"),
                    accepted_by=cur.get("accepted_by") or "", quiet=True, base=cur["id"])
        return {"ok": True, "changed": True, "version": rec["seq"]}
    except Invalid as e:
        return {"ok": False, "why": "; ".join(e.errors)}
    except Exception as e:
        return {"ok": False, "why": f"{type(e).__name__}: {e}"[:300]}


WORDS_APP = {
    "none": "no instrument is recorded yet — the observations are kept with the proposal only",
    "why": "what the risk strategy step observed about how this market trades",
    "risk_size": "How much sells is unknown — order sizes are capped on the Risk tab.",
}


def _risk_size_notice(b: dict, cur: dict | None) -> str:
    try:
        if not cur or not b.get("risk_brief"):
            return ""
        if ((cur.get("observations") or {}).get("sell_liquidity") or "unknown") != "unknown":
            return ""
        from . import risk
        rule = ((risk.brief(b).get("size") or {}).get("rule")) or "p34"
        return WORDS_APP["risk_size"] if rule != "p34" else ""
    except Exception:
        return ""


def _write_files(b: dict) -> None:
    bid = b["id"]
    try:
        if current(bid):
            write_file(b)
        else:
            (pathlib.Path(b["folder"]) / FILE).unlink(missing_ok=True)
    except Exception as e:
        events.emit("error", f"writing {FILE} failed: {e}", business_id=bid)
    try:
        from . import scheme
        if scheme.latest(bid):
            scheme.write_file(b)
    except Exception as e:
        events.emit("error", f"rewriting the scheme's file after the instrument failed: {e}", business_id=bid)
    _sync_lines(b)
    _refresh_agents(bid)


def _refresh_agents(bid: str) -> None:
    try:
        from . import businesses
        businesses.refresh_agent_files(db.business(bid))
    except Exception as e:
        events.emit("error", f"rewriting AGENTS.md after the instrument failed: {e}", business_id=bid)


def _brief(rec: dict | None) -> None:
    """The business row's copy of its current version (businesses.instrument)."""
    if not rec:
        return
    db.update_business(rec["business_id"], instrument=db.jdump({
        "route": rec["route"], "shortname": rec["shortname"], "family": rec["family"], "base": rec["base"],
        "support": rec["support"], "violation": rec["violation"], "accepted": bool(rec.get("accepted_by")),
        "seq": rec["seq"], "h_days": rec.get("h_days"), "source": rec.get("source") or "",
        "chosen_by": rec.get("chosen_by") or "",
        **({"exit_update": up} if (up := (rec.get("exit_policy") or {}).get("update")) else {}),
        **({"line_support": ls} if (ls := rec.get("line_support") or "") else {})}))


def brief_of(b: dict) -> dict | None:
    """The business's current instrument in brief, from its row (no query); None when none is recorded."""
    raw = b.get("instrument")
    doc = db.jload(raw, None) if isinstance(raw, str) else raw
    return doc if isinstance(doc, dict) and doc.get("route") else None


def copy_from(src_bid: str, dst: dict) -> None:
    try:
        cur = current(src_bid)
        if not cur or not resolve(cur["route"]):
            return
        built = _built_version(src_bid)
        why = WORDS["copied_why" if built and built["id"] == cur["id"] else "copied_why_pending"].format(seq=cur["seq"])
        cfg = _of_row(cur)
        if cfg.get("exit_policy"):
            from . import exit_policy
            g = grammar()
            row = g.resolve(cfg["route"])[0]
            pol, rep = exit_policy.clean(cfg["exit_policy"], family=g.family(row["family"]),
                                         sell=g.sells[g.si[row["sell_bundle"]]])
            bad = rep["validation_errors"] + ([rep["conflict"]] if rep["conflict"] else [])
            if bad or not pol:
                cfg["exit_policy"] = {}
                why += " " + WORDS["copied_exit_dropped"].format(why="; ".join(bad[:3]) or "unreadable")
            else:
                cfg["exit_policy"] = pol
        rec = store(dst, cfg, source="copied", chosen_by=cur.get("chosen_by") or "robot",
                    by=SOURCE_WORDS["copied"], why=why, accepted_by=cur.get("accepted_by") or "")
        if rec["violation"] and not rec["accepted_by"]:
            _ask_violation(db.business(dst["id"]) or dst, rec)
    except Exception as e:
        events.emit("error", f"copying the instrument failed: {e}", business_id=dst.get("id"))


def check_definition(doc: Any) -> tuple[dict, list[str]]:
    """market_setup's `business.instrument`: {route, preset?, params?, observations?, paragraph?, comment?, why?} — (the configuration, every error)."""
    if not isinstance(doc, dict):
        return {}, ["business.instrument: an object {route, params?, observations?, paragraph?, comment?, why?}"]
    body = dict(doc)
    body.pop("why", None)
    cfg, errs = clean(body)
    if not errs:
        g = grammar()
        row = g.resolve(cfg["route"])[0]
        sup = g.support_of(row, cfg["observations"], policy=cfg.get("exit_policy"))
        if sup["level"] == "unsupported":
            errs.append(WORDS["unsupported_commit"].format(name=title_of(row)) + f" — {sup['note']}")
    return cfg, [f"business.instrument.{e}" if not e.startswith("business.") else e for e in errs]


def apply_definition(b: dict, doc: Any) -> list[str]:
    if not doc:
        return []
    why = str((doc or {}).get("why") or "") if isinstance(doc, dict) else ""
    cfg, errs = check_definition(doc)
    if errs:
        return errs
    rec = store(b, cfg, source="definition", chosen_by="definition", by=SOURCE_WORDS["definition"],
                why=why or "named in the market definition")
    if os.environ.get("HCB_INSTRUMENT_ASSESS", "on") == "off":
        return []
    try:
        _background(lambda: assess_recorded(b["id"], rec["id"]))
    except Exception as e:
        events.emit("supervisor", WORDS["definition_unassessed"].format(why=e), business_id=b["id"])
    return []


def _background(fn) -> None:
    """Run `fn` on a daemon thread (tests run it inline)."""
    threading.Thread(target=fn, daemon=True, name="instrument-assess").start()


def assess_recorded(bid: str, vid: int) -> dict | None:
    try:
        b = db.business(bid)
        rec = _row(db.q1("SELECT * FROM instrument_versions WHERE id=? AND business_id=?", (vid, bid)))
        if not b or not rec:
            return None
        a = assess(b, _of_row(rec), who="definition", limit=False)
        link_assessment(bid, vid, a["id"])
        return a
    except Exception as e:
        events.emit("supervisor", WORDS["definition_unassessed"].format(why=str(e)[:300]), business_id=bid)
        return None


def link_assessment(bid: str, vid: int, aid: int) -> None:
    """The assessment a recorded version was judged by (the tab's current card shows it)."""
    db.x("UPDATE instrument_versions SET assessment_id=? WHERE id=? AND business_id=?", (aid, vid, bid))
    events.state(bid, "instrument")



LINES_REF = "lines:"
LINES_KEEP_OPTION = "Keep it"
LINES_CHANGE_OPTION = "Change it on the Instrument tab"
LINES_REASK_S = 86400.0
LINES_BUILT_STAGES = ("assemble", "fit", "execute", "monitor")
LINES_ROBOT_OPTION = "Let a robot record how this business groups its items, as the business works today"
LINES_SELF_OPTION = "I will set it on the Instrument tab"
LINES_GAP_ALL_SETTING = "line_items_gap_all"
LINES_STATE_MAX = 64 * 1024

LINES_WORDS = {
    "required": ("say how line-item volume grouping is established and how bundling is handled: --line-items … "
                 "(`hcb instrument lines`)"),
    "required_commit": ("say how line-item volume grouping is established and how bundling is handled — the Line "
                        "items section of this draft{missing}"),
    "gate": ("the instrument does not say how line-item volume grouping is established — `hcb instrument lines`, "
             "then `hcb instrument lines set …`"),
    "gate_draft": ("the instrument's line items are a draft — missing: {missing} (`hcb instrument lines`, then `hcb "
                   "instrument lines set …`)"),
    "gate_keep": ("the instrument's line items are not supported yet ({why}) — the member is asked whether to keep "
                  "them{q}; or record a grouping that is supported (`hcb instrument lines`)"),
    "none": "no instrument is recorded yet: record it with its line items (`hcb instrument set … --line-items …`)",
    "empty": "line_items: the section as a JSON object (`hcb instrument lines` shows the choices)",
    "follow": ("the line items of this business are recorded ({summary}): FOLLOW them — build every table with "
               "tools/hcb_grouping.py. Recording another rule is not this run's: when the business groups its items "
               "otherwise, report the discrepancy (`hcb instrument discrepancy --about terms --what \"…\"`)"),
    "run": ("only the business's main run, or the robot the member asked to record the instrument, records the line "
            "items — this run does not: build with what is recorded (`hcb instrument lines` shows the choices, "
            "research/INSTRUMENT.md the record) and say in your report what you would change"),
    "not_yours": ("the line items of this business are not recorded, and this run may not record them: keep building "
                  "the tables as they are built now — the app asks the member (a robot the member asks for, or the "
                  "Instrument tab, records them). Say so in your summary; do not report it as a discrepancy"),
    "no_draft_over": ("the line items sent are a draft — missing: {missing} — and would replace a complete record "
                      "({summary}): send the whole section"),
    "incomplete": ("the Line items section of this draft is not complete — missing: {missing}. Complete it or take "
                   "it out of the draft: a half-filled section is never recorded as the business's grouping rule"),
    "incomplete_apply": "the line items are not complete — missing: {missing}: nothing is regrouped by a half rule",
    "removed": ("this draft would take the recorded line items ({summary}) out of the instrument: keep the Line "
                "items section, or change it to another complete one"),
    "gate_keep_member": ("the instrument's line items are not supported yet ({why}) — the member is asked whether "
                         "to keep them{q}; they are the member's own: this run does not change them"),
    "file_older": ("Line items: not recorded — nothing to do in this run: keep building the tables as they are built "
                   "now; never record a grouping on your own (the app asks the member)."),
    "kept": "kept the member's own line items (theirs win; propose a change in your report if they are wrong)",
    "draft": "the line items are a DRAFT — missing: {missing}. Recorded as such: complete them (`hcb instrument lines`)",
    "unsupported": ("the line items are NOT SUPPORTED YET ({why}) — nothing is held: the member is asked whether to "
                    "keep them or change them"),
    "testing": "the line items are still being proven ({why}) — say so to the member",
    "loosen_proposal": ("a looser grouping than the recorded one is the member's decision ({why}) — recorded as a "
                        "PROPOSAL"),
    "summary": ("Line items changed by {who} on {new} (route unchanged): line items: {old} → {to}. Regroup the "
                "historical menus, the task menu and the sales tape with tools/hcb_grouping.py by the rule in "
                "research/INSTRUMENT.md (data/line_items.config.json), discard every per-item outcome and rebuild "
                "the outcomes from each line's tape."),
    "terms_lines": "line items: {old} → {new}",
    "none_words": "not recorded",
    "busy": "business change #{seq} is {status} — one change at a time: the line items are applied once it ended",
    "no_instrument": "no instrument is recorded for this business",
    "applied_why": "the grouping of this business's line items",
    "ask_title": "The line items are not supported yet: {summary}",
    "ask_body": ("This business's instrument says its units are grouped like this: {summary}.\n\n{why}.\n\nNothing "
                 "is held: the robots go on building and operating by the recorded instrument.{wait}\n\n“{keep}” — "
                 "it stays as it is. “{change}” — choose another grouping on the Instrument tab (the Line items "
                 "section)."),
    "ask_wait": " Only the end of this setup stage waits for your answer.",
    "kept_note": "“{name}”: the line items stay as they are ({summary}).",
    "change_note": "“{name}”: change the line items on the Instrument tab — the Line items section.",
    "typed": "“{name}”: the question about the line items takes one of two answers — “{a}” or “{b}”. Your typed "
             "answer changed nothing.",
    "moot": "another grouping was recorded since this question was asked — nothing to decide",
    "file_head": "## Line items (how units are grouped — follow this exactly)",
    "file_built": ("- NOT REBUILT YET: the tables are still built by rule id {fp} ({summary}) — "
                   "data/line_items.config.json says that rule until business change #{seq} runs"),
    "agents": " Lines: {summary}; build every table with tools/hcb_grouping.py.",
    "agents_none": (" Its line items are NOT RECORDED: say how line-item volume grouping is established and how "
                    "bundling is handled (`hcb instrument lines`, then `hcb instrument lines set …`) before any "
                    "outcome is reconstructed."),
    "agents_draft": (" Its line items are a DRAFT — missing: {missing}: complete them (`hcb instrument lines`, then "
                     "`hcb instrument lines set …`)."),
    "relaxed_one": "The grouping was changed 1 time to offer more than one unit per line — the Risk tab shows it.",
    "regroup_same": ("the recorded grouping is the one this rebuild applies: build every table with it now "
                     "(tools/hcb_grouping.py)"),
    "relaxed_n": "The grouping was changed {n} times to offer more than one unit per line — the Risk tab shows it.",
    "tab_required": ("Line items are required: say how line-item volume grouping is established and how bundling is "
                     "handled — the setup waits for it."),
    "tab_required_draft": "Line items are a draft — choose {missing} in the Line items block. The setup waits for it.",
    "tab_required_robot": ("Line items: your choices are recorded; the robot fills the details (the ids, the venues, "
                           "whether every venue can tell the item) before the setup goes on."),
    "tab_required_robots": ("Line items: the robot's draft is recorded; it fills the details (the ids, the venues, "
                            "whether every venue can tell the item) before the setup goes on."),
    "tab_keep": ("The line items are not supported yet ({why}). Your answer to question #{q} decides: keep them, or "
                 "change them here."),
    "tab_keep_wait": "The line items are not supported yet ({why}) — keep them in the app's question, or change them here.",
    "todo": ("the line items are not recorded: `hcb instrument lines` shows the choices, `hcb instrument lines set "
             "JSON|@file --why \"…\"` records them"),
    "commit_how": ("Same route, another grouping of the line items: the robots regroup the historical menus, the "
                   "task menu and the sales with it and rebuild the outcomes through a business change from Assemble."),
    "commit_how_also": " The line items are grouped by another rule too: the tables are regrouped with it.",
    "commit_how_setup": ("The line items are recorded at once: nothing is built on them yet, so nothing is rebuilt — "
                         "the robot fills their details at Discover."),
    "commit_how_setup_whole": ("The line items are recorded at once: nothing is built on them yet, so nothing is "
                               "rebuilt."),
}


def _lines_for_store(bid: str, li: Any, accepted: str) -> tuple[dict, str, str, dict | None]:
    """store: (the section as it is recorded, its own level, who kept it, the version before)."""
    li = dict(li) if isinstance(li, dict) and li else {}
    prev = None
    try:
        prev = current(bid)
        pl = (prev or {}).get("line_items") or {}
        same = bool(li and pl and LI.same(li, pl))
        if same and "relaxed" not in li and pl.get("relaxed"):
            li = {**li, "relaxed": pl["relaxed"]}
        lsup = LI.support(li)["level"] if li else ""
        kept = ""
        if lsup == "unsupported":
            kept = accepted or (((prev or {}).get("line_accepted_by") or "") if same or _lines_filled(pl, li) else "")
        return li, lsup, kept, prev
    except Exception:
        return li, "", "", prev


def _lines_filled(old: Any, new: Any) -> bool:
    try:
        return bool(old and new) and bool(LI.report(old).get("robot_fills")) and \
            LI.member_keys(old) == LI.member_keys(new)
    except Exception:
        return False


def _lines_author(v: dict | None) -> str:
    if not v or not v.get("line_items"):
        return ""
    return str(v.get("line_items_by") or v.get("source") or "")


def _lines_marks(b: dict, li: dict, prev: dict | None, source: str, applied: bool | None) -> tuple[str, int]:
    """store: (who wrote the section, whether its rule is applied)."""
    try:
        if not li:
            return "", 0
        pl = (prev or {}).get("line_items") or {}
        was = _lines_author(prev)
        keeps = bool(pl) and (_lines_plain(pl) == _lines_plain(li) or (
            was in OWNERS and source not in OWNERS and LI.member_keys(pl) == LI.member_keys(li)))
        by = was if keeps else str(source or "")
        if pl and (LI.same(pl, li) or _lines_filled(pl, li)):
            ap = int(bool((prev or {}).get("line_applied")) or bool(applied))
        else:
            ap = int(bool(applied)) if applied is not None else int(line_items_required(b))
        return by, ap
    except Exception:
        return str(source or ""), 0


def _lines_question(bid: str) -> dict | None:
    """The member's OPEN question about line items that are not supported yet (ref lines:<version id>), or None."""
    try:
        return db.q1("SELECT * FROM tasks WHERE business_id=? AND category=? AND status='open' AND list='question' "
                     "AND ref LIKE ? ORDER BY id DESC LIMIT 1", (bid, CATEGORY, f"{LINES_REF}%"))
    except Exception:
        return None


def _lines_question_follows(bid: str, prev: dict | None, rec: dict | None) -> None:
    try:
        if not prev or not rec or rec.get("line_support") != "unsupported" or rec.get("line_accepted_by"):
            return
        if not LI.same(prev.get("line_items") or None, rec.get("line_items") or None) and \
                not _lines_filled(prev.get("line_items"), rec.get("line_items")):
            return
        old, new = f"{LINES_REF}{prev['id']}", f"{LINES_REF}{rec['id']}"
        t = db.q1("SELECT id FROM tasks WHERE business_id=? AND category=? AND status='open' AND ref=? LIMIT 1",
                  (bid, CATEGORY, old))
        asked = ((db.business(bid) or {}).get("meta") or {}).get("instrument_lines_asked")
        if t:
            db.x("UPDATE tasks SET ref=?, updated_at=? WHERE id=?", (new, db.now(), t["id"]))
        if isinstance(asked, dict) and asked.get("version") == prev["id"]:
            db.merge_meta(bid, instrument_lines_asked={**asked, "version": rec["id"]})
    except Exception:
        pass


def _lines_since() -> float:
    try:
        return float(db.get_setting(LI.SINCE_SETTING, None))
    except (TypeError, ValueError):
        return time.time()


def line_items_required(b: dict) -> bool:
    try:
        if not LI.enabled() or _operating(b):
            return False
        meta = b.get("meta") or {}
        entered = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
                   if isinstance(s, dict) and s.get("to") == "discover"]
        at = max(entered) if entered else float(b.get("created_at") or 0)
        return at >= _lines_since()
    except Exception:
        return False


def line_items_of(b: dict | str, *, built: bool = False) -> dict | None:
    try:
        bid = b if isinstance(b, str) else b["id"]
        v = sensed_version(bid) if built else current(bid)
        li = (v or {}).get("line_items") or None
        if not v or not li:
            return None
        return {"section": li, "report": LI.report(li), "fingerprint": LI.fingerprint(li), "support": LI.support(li),
                "seq": int(v["seq"]), "version": int(v["id"]), "applied": bool(v.get("line_applied")),
                "by": _lines_author(v)}
    except Exception:
        return None


def line_change_active(b: dict | str) -> bool:
    try:
        from . import business_change
        c = business_change.active(b if isinstance(b, str) else b["id"])
        return bool(c and c.get("kind") == "instrument")
    except Exception:
        return False


def _lines_built(b: dict) -> bool:
    """The business's three tables exist (it reached First menu, or is past its setup): another grouping rule regroups them — a business change from Assemble."""
    return b.get("stage") in LINES_BUILT_STAGES or _operating(b)


def _lines_view(li: Any, required: bool, **extra: Any) -> dict:
    """The tab's block of a configuration's line items (line_items.view) plus `required`."""
    try:
        out = LI.view(li if isinstance(li, dict) and li else None)
    except Exception:
        out = LI.view(None)
    return {**out, "required": bool(required), **extra}


def _lines_brief(li: Any) -> dict | None:
    if not isinstance(li, dict) or not li:
        return None
    try:
        rep, sup = LI.report(li), LI.support(li)
        return {"summary": LI.summary(li), "rule_id": LI.fingerprint(li), "status": rep.get("status") or "",
                "missing": list(rep.get("missing") or []),
                "missing_member": list(rep.get("missing_member") or []),
                "missing_agent": list(rep.get("missing_agent") or []), "support": sup.get("level") or "",
                "support_why": sup.get("why") or ""}
    except Exception:
        return None


def _lines_warnings(li: Any) -> list[str]:
    out: list[str] = []
    lb = _lines_brief(li)
    if not lb:
        return out
    if lb["status"] != "complete" and lb["missing"]:
        out.append(LINES_WORDS["draft"].format(missing=", ".join(lb["missing"])))
    if lb["support"] == "unsupported":
        out.append(LINES_WORDS["unsupported"].format(why=lb["support_why"]))
    elif lb["support"] == "testing":
        out.append(LINES_WORDS["testing"].format(why=lb["support_why"]))
    return out


def _lines_gate_member(b: dict) -> tuple[bool, str]:
    try:
        cur = current(b["id"])
        li = (cur or {}).get("line_items") or None
        if not li or _lines_author(cur) not in OWNERS or not LI.enabled():
            return True, ""
        rep_ = LI.report(li)
        if not rep_.get("robot_fills"):
            return True, ""
        ctx = authoring(b)
        if ctx not in ("change", "discover", "correction", "variant") and (ctx == "unknown" or _operating(b)):
            return True, ""
        return False, LINES_WORDS["gate_draft"].format(missing=", ".join(rep_.get("missing_agent") or
                                                                         rep_.get("missing") or ["?"]))
    except Exception:
        return True, ""


def _lines_gate(b: dict) -> tuple[bool, str]:
    try:
        if not line_items_required(b):
            return _lines_gate_member(b)
        cur = current(b["id"])
        if not cur:
            return True, ""
        li = cur.get("line_items") or None
        if not li:
            return False, LINES_WORDS["gate"]
        rep = LI.report(li)
        if rep.get("status") != "complete":
            return False, LINES_WORDS["gate_draft"].format(
                missing=", ".join(rep.get("missing") or rep.get("errors") or ["a valid value"]))
        sup = LI.support(li)
        if sup.get("level") == "unsupported" and not cur.get("line_accepted_by"):
            q = _lines_question(b["id"])
            key = "gate_keep_member" if _lines_author(cur) in OWNERS else "gate_keep"
            return False, LINES_WORDS[key].format(why=sup.get("why") or "not supported yet",
                                                  q=f" (question #{q['id']})" if q else "")
        return True, ""
    except Exception:
        return True, ""


def _ask_lines(b: dict, cur: dict | None = None) -> int | None:
    try:
        if not LI.enabled():
            return None
        bid = b["id"]
        cur = current(bid) if cur is None else cur
        li = (cur or {}).get("line_items") or None
        if not cur or not li or cur.get("line_accepted_by"):
            return None
        sup = LI.support(li)
        if sup.get("level") != "unsupported" or _lines_question(bid):
            return None
        b = db.business(bid) or b
        asked = (b.get("meta") or {}).get("instrument_lines_asked")
        need = line_items_required(b)
        if isinstance(asked, dict) and asked.get("version") == cur["id"] and not (
                need and time.time() - float(asked.get("at") or 0) > LINES_REASK_S):
            return None
        from . import orchestrator
        summary = LI.summary(li)
        body = LINES_WORDS["ask_body"].format(summary=summary, why=sup.get("why") or "It is not supported yet",
                                              wait=LINES_WORDS["ask_wait"] if need else "",
                                              keep=LINES_KEEP_OPTION, change=LINES_CHANGE_OPTION)
        tid = orchestrator.ask(bid, _clip(LINES_WORDS["ask_title"].format(summary=summary), 200), body,
                               [LINES_KEEP_OPTION, LINES_CHANGE_OPTION],
                               [{"label": WORDS_UI["title"], "url": f"#/b/{bid}/instrument"}],
                               category=CATEGORY, ref=f"{LINES_REF}{cur['id']}")
        db.merge_meta(bid, instrument_lines_asked={"version": cur["id"], "fp": LI.fingerprint(li), "task": tid,
                                                   "at": time.time()})
        events.state(bid, "instrument")
        return tid
    except Exception as e:
        events.emit("error", f"the question about the line items failed: {type(e).__name__}: {e}",
                    business_id=(b or {}).get("id"))
        return None


def _lines_answer(task: dict, answer: str) -> bool:
    b = db.business(task["business_id"])
    if not b:
        return True
    bid = b["id"]
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"the instrument question is the member's — {who}'s answer is not acted on",
                    business_id=bid)
        return True
    try:
        cur = current(bid)
        li = (cur or {}).get("line_items") or None
        try:
            vid = int(str(task.get("ref") or "").split(":", 1)[1])
        except (IndexError, ValueError):
            vid = None
        asked = db.q1("SELECT line_items FROM instrument_versions WHERE id=? AND business_id=?", (vid, bid)) \
            if vid is not None else None
        asked_li = db.jload((asked or {}).get("line_items"), None) if asked else None
        if asked_li is None:
            mark = (b.get("meta") or {}).get("instrument_lines_asked") or {}
            same = bool(li) and isinstance(mark, dict) and mark.get("fp") == LI.fingerprint(li)
        else:
            same = bool(li) and (LI.same(asked_li, li) or _lines_filled(asked_li, li))
        if not cur or not same or LI.support(li).get("level") != "unsupported":
            events.emit("supervisor", LINES_WORDS["moot"], business_id=bid)
            return True
        options = [LINES_KEEP_OPTION, LINES_CHANGE_OPTION]
        said = _option_key(answer)
        if said not in {_option_key(o) for o in options}:
            said = _option_key(named_option(answer, options))
        if said == _option_key(LINES_KEEP_OPTION):
            db.update("instrument_versions", "id", cur["id"], {"line_accepted_by": who})
            db.notify(bid, "info", LINES_WORDS["kept_note"].format(name=b["name"], summary=LI.summary(li)))
            _write_files(db.business(bid) or b)
        elif said == _option_key(LINES_CHANGE_OPTION):
            db.notify(bid, "info", LINES_WORDS["change_note"].format(name=b["name"]))
        else:
            db.notify(bid, "info", LINES_WORDS["typed"].format(name=b["name"], a=LINES_KEEP_OPTION,
                                                               b=LINES_CHANGE_OPTION))
            db.merge_meta(bid, instrument_lines_asked=None)
            _ask_lines(db.business(bid) or b, cur)
        events.state(bid, "instrument")
    except Exception as e:
        events.emit("error", f"the answer about the line items could not be read: {type(e).__name__}: {e}",
                    business_id=bid)
    return True


def _sync_lines(b: dict) -> None:
    try:
        v = sensed_version(b["id"])
        li = (v or {}).get("line_items") or None
        if li and not str((li.get("grouping") or {}).get("method") or ""):
            return
        LI.sync_kit(db.business(b["id"]) or b, li, int((v or {}).get("seq") or 0))
    except Exception:
        pass


def _relocate_own(bid: str) -> None:
    """An instrument change's rebuild is done: the stored items of the business's own placed lines are mapped to the lines of the rule now built (own_lines.relocate)."""
    try:
        fp = LI.fingerprint(((sensed_version(bid) or {}).get("line_items")) or None)
        if not fp or not LI.enabled():
            return
        from . import own_lines
        fn = getattr(own_lines, "relocate", None)
        if fn:
            fn(bid, fp)
    except Exception:
        pass


def _identity_refusal(b: dict, old: Any, new: Any, who: str) -> str:
    try:
        if not LI.enabled() or not old or not new:
            return ""
        old = LI.fill_base(old, new)
        if LI.consent_compare(old, new) not in ("looser", "other"):
            return ""
        from . import risk
        fn = getattr(risk, "identity_refusal", None)
        return str(fn(b, old, new, who) or "") if fn else ""
    except Exception:
        return ""


def _lines_recorded(b: dict, before: dict | None, rec: dict | None) -> None:
    try:
        if not rec or not LI.enabled():
            return
        old, new = _lines_plain((before or {}).get("line_items")), _lines_plain(rec.get("line_items"))
        if not new or old == new:
            return
        nb = db.business(rec["business_id"]) or b
        if rec.get("line_support") == "unsupported" and not rec.get("line_accepted_by"):
            _ask_lines(nb, rec)
        if old and (LI.fingerprint(old) != LI.fingerprint(new) or LI.bounds_compare(old, new) != "same"):
            try:
                from . import risk
                moved = getattr(risk, "on_identity_changed", None)
                if moved:
                    moved(nb, old, new, str(rec.get("by") or rec.get("chosen_by") or ""), "instrument")
            except Exception:
                pass
        try:
            from . import grouping_relax
        except ImportError:
            return
        fn = getattr(grouping_relax, "on_recorded", None)
        if fn:
            fn(nb)
    except Exception as e:
        events.emit("error", f"the line items' follow-up failed: {type(e).__name__}: {e}",
                    business_id=(b or {}).get("id"))


def _lines_run_ok(run_id: str | None) -> bool:
    if not run_id:
        return False
    try:
        r = db.q1("SELECT kind, role FROM runs WHERE id=?", (run_id,)) or {}
        return r.get("kind") == "main" or r.get("role") == "instrument"
    except Exception:
        return False


def apply_line_items(b: dict, li: dict, *, source: str, by: str, why: str, cause: str = "",
                     as_built: bool = False) -> dict:
    out: dict[str, Any] = {"status": "invalid", "version": None, "change_id": None, "errors": []}
    try:
        from . import business_change
        bid = b["id"]
        b = db.business(bid) or b
        cur = current(bid)
        if not cur or not resolve(cur["route"]):
            return {**out, "errors": [LINES_WORDS["no_instrument"]]}
        sec, rep = LI.clean(li, app=True)
        if not sec or rep.get("errors"):
            return {**out, "errors": [_lines_error(e) for e in rep.get("errors") or []] or [LINES_WORDS["empty"]]}
        old = cur.get("line_items") or {}
        if "relaxed" not in sec and old.get("relaxed") and LI.same(old, sec):
            sec = {**sec, "relaxed": old["relaxed"]}
        if old == sec:
            return {**out, "status": "unchanged", "version": cur["seq"]}
        cfg = {**_of_row(cur), "line_items": sec}
        row = resolve(cur["route"])
        moved = not LI.same(old or None, sec)
        if moved and rep.get("status") != "complete" and _lines_built(b):
            return {**out, "errors": [LINES_WORDS["incomplete_apply"].format(
                missing=", ".join(rep.get("missing") or ["a complete section"]))]}
        change_id, filed = None, False
        if moved and not as_built and _lines_built(b):
            act = business_change.active(bid)
            if act:
                return {**out, "status": "busy", "change_id": act["id"],
                        "errors": [LINES_WORDS["busy"].format(seq=act["seq"], status=act["status"])]}
            built = _built_version(bid) or cur
            summary = LINES_WORDS["summary"].format(
                who=caller.third_person(by) if source == "member" else by or SOURCE_WORDS.get(source, source),
                new=title_of(row), old=LI.summary(built.get("line_items") or None) or LINES_WORDS["none_words"],
                to=LI.summary(sec)) + (f" Why: {_clip(why, 300).rstrip('.')}." if why else "")
            body = {"summary": _clip(summary, business_change.SUMMARY_MAX), "kind": "instrument"}
            try:
                business_change.validate(b, body, internal=True)
                c = business_change.request(b, body, by or SOURCE_WORDS.get(source, source), internal=True,
                                            entry="assemble", start=False)
            except business_change.Busy as e:
                return {**out, "status": "busy", "change_id": e.change.get("id"),
                        "errors": [LINES_WORDS["busy"].format(seq=e.change["seq"], status=e.change["status"])]}
            except business_change.Invalid as e:
                return {**out, "errors": list(e.errors)}
            change_id, filed = c["id"], True
            _note_change(bid, c, built["route"], cfg["route"], terms=True)
        else:
            change_id = (_carrying_change(bid) or {}).get("id")
        member = source == "member" and caller.is_member(by)
        rec = store(db.business(bid) or b, cfg, source=source, chosen_by=cur.get("chosen_by") or "robot",
                    by=by or SOURCE_WORDS.get(source, source), why=why or LINES_WORDS["applied_why"],
                    assessment_id=cur.get("assessment_id"), override=bool(cur.get("override")), change_id=change_id,
                    accepted_by=cur.get("accepted_by") or "", line_accepted_by=by if member else "",
                    line_applied=True if filed else None)
        if filed:
            business_change.try_start(business_change.get(change_id))
        if source != "app":
            _lines_recorded(b, cur, rec)
        events.state(bid, "business")
        return {"status": "applied", "version": rec["seq"], "change_id": change_id if filed else None, "errors": []}
    except Exception as e:
        return {**out, "errors": [f"{type(e).__name__}: {e}"[:300]]}


_lines_gap_window: dict[str, float] = {"at": 0.0, "n": 0.0}
_lines_gap_lock = threading.Lock()


def _lines_gap_allowed(take: bool = False) -> bool:
    """The app's question about missing line items is paced: at most CALIBRATION `gap_per_tick` new ones per state check interval on this install — a deploy never asks every business at once."""
    try:
        from . import orchestrator
        every = float(getattr(orchestrator, "INSTRUMENT_STATE_CHECK_S", 300) or 300)
        most = int(LI.cal("gap_per_tick"))
    except Exception:
        every, most = 300.0, 2
    now = time.time()
    with _lines_gap_lock:
        if now - _lines_gap_window["at"] >= every:
            _lines_gap_window.update(at=now, n=0.0)
        if take:
            _lines_gap_window["n"] += 1
            return True
        return _lines_gap_window["n"] < most


def _lines_gap(b: dict, cur: dict | None) -> list[str]:
    try:
        if not cur or not LI.enabled():
            return []
        li = cur.get("line_items") or None
        if not li:
            return ["line items"]
        rep = LI.report(li)
        return [] if rep.get("status") == "complete" else list(rep.get("missing") or ["line items"])
    except Exception:
        return []


def _lines_settled(b: dict, cur: dict | None) -> bool:
    try:
        if not _lines_gap(b, cur):
            return True
        li = (cur or {}).get("line_items") or None
        return bool(li) and _lines_author(cur) in OWNERS and bool(LI.report(li).get("robot_fills"))
    except Exception:
        return False


def _regroup_replaces() -> bool:
    """regroup.replaces_gap — guarded (an app without it: the as-built question as before)."""
    try:
        from . import regroup
        return regroup.replaces_gap()
    except Exception:
        return False


def _regroup_on(b: dict) -> dict | None:
    """The business's RUNNING rebuild by the grouping (regroup.active_change), else None."""
    try:
        from . import regroup
        c = regroup.active_change(b)
        return c if c and c.get("status") == "running" else None
    except Exception:
        return None


_lines_wanted_cache: dict[str, tuple[float, bool]] = {}


def _lines_wanted(b: dict) -> bool:
    try:
        if str(db.get_setting(LINES_GAP_ALL_SETTING, "") or "").strip().lower() in ("1", "true", "on", "yes"):
            return True
        try:
            from . import grouping_relax
        except ImportError:
            return False
        fn = getattr(grouping_relax, "wants_record", None)
        if not fn:
            return False
        now, bid = time.time(), b["id"]
        try:
            every = float(LI.cal("tick_every_s"))
        except Exception:
            every = 900.0
        got = _lines_wanted_cache.get(bid)
        if got and now - got[0] < every:
            return got[1]
        want = bool(fn(b))
        if len(_lines_wanted_cache) > 4096:
            _lines_wanted_cache.clear()
        _lines_wanted_cache[bid] = (now, want)
        return want
    except Exception:
        return False


def _lines_tick(b: dict, cur: dict | None) -> None:
    try:
        if not LI.enabled():
            return
        if cur and cur.get("line_items"):
            _ask_lines(b, cur)
            _sync_lines(b)
        try:
            from . import line_view
            line_view.prune(db.business(b["id"]) or b)
        except Exception:
            pass
        try:
            from . import grouping_relax
        except ImportError:
            return
        fn = getattr(grouping_relax, "tick", None)
        if fn:
            fn(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"the line items' state check failed: {type(e).__name__}: {e}",
                    business_id=(b or {}).get("id"))


def _lines_notice(cur: dict | None) -> str:
    """The Instrument tab's one sentence when relaxations of the grouping stand (the Risk tab lists them)."""
    try:
        n = LI.relaxed_steps((cur or {}).get("line_items") or None)
        return "" if n <= 0 else LINES_WORDS["relaxed_one"] if n == 1 else LINES_WORDS["relaxed_n"].format(n=n)
    except Exception:
        return ""



def clean_state(raw: Any) -> dict:
    g = grammar()
    out: dict[str, Any] = {"pins": {}, "steps": [], "context": {}, "params": {}, "id": "", "preset": ""}
    if not isinstance(raw, dict):
        return out
    pins = raw.get("pins")
    for f, v in pins.items() if isinstance(pins, dict) else ():
        if f in STRUCTURAL and isinstance(v, str) and v in g.pin_values.get(f, ()):
            out["pins"][f] = v
    steps = raw.get("steps")
    for v in steps if isinstance(steps, list) else ():
        if isinstance(v, str) and v in g.steps and v not in out["steps"]:
            out["steps"].append(v)
    ctx = raw.get("context")
    for f, v in ctx.items() if isinstance(ctx, dict) else ():
        if f in OBSERVATIONS and isinstance(v, str) and v in g.obs_values[f]:
            out["context"][f] = v
    params = raw.get("params")
    for f, v in params.items() if isinstance(params, dict) else ():
        if f not in g.params or not isinstance(v, (int, float, str)) or isinstance(v, bool):
            continue
        if isinstance(v, str) and not v.strip(_JS_SPACE):
            continue
        n = js_number(v)
        if n is None or not math.isfinite(n) or (g.params[f].get("type") == "integer" and n != int(n)):
            continue
        if (f == "q" and n <= 0) or (f == "H_days" and n < 0):
            continue
        out["params"][f] = int(n) if n == int(n) and abs(n) < 1e15 else n
    rid = raw.get("id")
    if isinstance(rid, str) and rid:
        row = g.resolve(rid)[0]
        if row and row["id"] == rid:
            out["id"] = rid
    pk = raw.get("preset")
    if isinstance(pk, str) and pk in g.presets and g.preset_routes.get(pk) == out["id"]:
        out["preset"] = pk
    from . import exit_policy
    pol = exit_policy.clean_draft(raw.get("exit"))
    if pol:
        out["exit"] = pol
        out["preset"] = ""
    li = _lines_state(raw.get("line_items"))
    if li:
        out["line_items"] = li
    from . import competition
    co = competition.clean_choice(raw.get("competition"))
    if co:
        out["competition"] = co
    from . import outcome_bounds
    bo = outcome_bounds.clean_choice(raw.get("bounds"))
    if bo is not None:
        out["bounds"] = bo
    return out


def draft_competition(b: dict, d: dict | None = None) -> dict | None:
    from . import competition
    d = d if d is not None else draft_of(b)
    co = competition.clean_choice(((d or {}).get("state") or {}).get("competition"))
    if not co:
        return None
    cur = competition.current(b)
    changes = competition.choice_changes(b, co["mode"], cur)
    return {"mode": co["mode"], "changes": changes,
            "words": competition.commit_words(b, co["mode"], cur) if changes else ""}


def draft_bounds(b: dict, d: dict | None = None) -> dict | None:
    from . import outcome_bounds
    d = d if d is not None else draft_of(b)
    bo = outcome_bounds.clean_choice(((d or {}).get("state") or {}).get("bounds"))
    if bo is None:
        return None
    cur = outcome_bounds.current(b)
    changes = outcome_bounds.choice_changes(b, bo, cur)
    return {"values": bo, "changes": changes, "words": outcome_bounds.commit_words(bo, cur) if changes else ""}


def _lines_state(raw: Any) -> dict | None:
    """A draft's line items as typed: a JSON object of at most LINES_STATE_MAX — without the app's own `relaxed` — or None."""
    if not isinstance(raw, dict) or not raw:
        return None
    try:
        text = json.dumps(raw, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
    if len(text) > LINES_STATE_MAX:
        return None
    doc = json.loads(text)
    out = {k: v for k, v in doc.items() if k in LI.TOP_KEYS and k != "relaxed"}
    rows = lambda v: [x for x in v if isinstance(x, dict)] if isinstance(v, list) else v
    if "venues" in out:
        out["venues"] = rows(out["venues"])
    g = out.get("grouping")
    if isinstance(g, dict):
        if "features" in g:
            g["features"] = rows(g["features"])
        if isinstance(g.get("id"), dict) and "levels" in g["id"]:
            g["id"]["levels"] = rows(g["id"]["levels"])
    return out or None


def _lines_strings(v: Any, where: str, out: list, depth: int = 0) -> None:
    """Every text of a typed section — values and keys, at any depth — as (where, text)."""
    if isinstance(v, str):
        if v:
            out.append((where, v))
    elif isinstance(v, dict) and depth < 8:
        for k, x in v.items():
            if isinstance(k, str) and k:
                out.append((f"{where}.{k}", k))
            _lines_strings(x, f"{where}.{k}", out, depth + 1)
    elif isinstance(v, (list, tuple)) and depth < 8:
        for i, x in enumerate(v):
            _lines_strings(x, f"{where}[{i}]", out, depth + 1)


def _lines_secrets(errs: list[str], li: Any) -> None:
    if not li:
        return
    found: list[tuple[str, str]] = []
    try:
        _lines_strings(li, "line_items", found)
    except Exception:
        errs.append(LINES_WORDS["empty"])
        return
    seen: set = set()
    texts = [(w, t) for w, t in found if not ((w, t) in seen or seen.add((w, t)))]
    n = len(errs)
    _secrets(errs, texts)
    if len(errs) > n + 3:
        del errs[n + 3:]


def _route_matches(row: dict, state: dict) -> bool:
    return all(row.get(f) == v for f, v in state["pins"].items()) and all(s in row["step"] for s in state["steps"])


def _single_match(g: Grammar, state: dict) -> dict | None:
    """The one route the state's pins and steps leave, as the explorer selects it when one remains — else None."""
    pins, steps = state["pins"], state["steps"]
    if not pins and not steps:
        return None

    def side(items: list, keys: dict) -> set:
        return {i for i, x in enumerate(items) if all(pins[p] == x[k] for p, k in keys.items() if p in pins)}
    ok_b = side(g.buys, {"buy_from": "role", "buy_price": "price", "buy_venues": "scope", "buy_bundle": "id"})
    ok_s = side(g.sells, {"sell_to": "role", "sell_price": "price", "sell_venues": "scope", "sell_bundle": "id"})
    found = None
    for fi, f in enumerate(g.families):
        sc = f["structural_choices"]
        if pins.get("family", f["id"]) != f["id"] or any(pins[k] != sc[k] for k in sc if k in pins):
            continue
        ops = sc["operations"].split(" > ")
        if any(s not in ops for s in steps):
            continue
        for bi, si in g.family_routes(f["id"]):
            if bi in ok_b and si in ok_s:
                if found:
                    return None
                found = (fi, bi, si)
    return g.row(*found) if found else None


def selected_route(g: Grammar, state: dict) -> dict | None:
    """The route a draft's state selects, as the explorer's render() does: its configured id while the pins and steps allow it, else the one route they leave."""
    row = g.resolve(state["id"])[0] if state.get("id") else None
    if row and _route_matches(row, state):
        return row
    return _single_match(g, state)


def draft_of(b: dict) -> dict | None:
    d = (b.get("meta") or {}).get("instrument_draft")
    return d if isinstance(d, dict) and isinstance(d.get("state"), dict) else None


def _carry_base(b: dict, d: dict | None) -> dict:
    try:
        cur = current(b["id"]) or {}
        out = {"exit_policy": cur.get("exit_policy") or {}, "line_items": _lines_plain(cur.get("line_items")),
               "data": cur.get("exit_policy") or {}, "built": None}
        fp = (d or {}).get("from_proposal")
        if isinstance(fp, dict):
            for k in ("exit_policy", "line_items"):
                if k in fp:
                    out[k] = _lines_plain(fp[k]) if k == "line_items" else (fp[k] or {})
        if _pending_change(b["id"]):
            built = _built_version(b["id"])
            if built and cur and built.get("id") != cur.get("id"):
                out["built"] = {"exit_policy": built.get("exit_policy") or {},
                                "line_items": _lines_plain(built.get("line_items"))}
        return out
    except Exception:
        return {"exit_policy": {}, "line_items": {}, "data": {}, "built": None}


def draft_cfg(b: dict, d: dict | None = None) -> tuple[dict | None, list[str]]:
    d = d or draft_of(b)
    if not d:
        return None, [WORDS["no_draft"]]
    g = grammar()
    st = clean_state(d.get("state"))
    row = g.resolve(d.get("route"))[0] if d.get("route") else None
    if not row or not _route_matches(row, st):
        return None, [WORDS["no_draft_route"]]
    errs: list[str] = []
    preset = st["preset"] if g.preset_routes.get(st["preset"]) == row["id"] else ""
    raw_p, raw_o = _without_p34(st["params"]), dict(st["context"])
    if preset and not raw_p and not raw_o:
        raw_p, raw_o = g.preset_terms(preset)
    params = clean_params(g, row, raw_p, errs, strict=False, draft=True)
    obs = clean_obs(g, raw_o, errs)
    if preset and (params, obs) != g.preset_terms(preset):
        preset = ""
    if not preset:
        kp = (current(b["id"]) or {}).get("preset") or ""
        if kp and g.preset_routes.get(kp) == row["id"] and (params, obs) == g.preset_terms(kp):
            preset = kp
    cfg = {"route": row["id"], "preset": preset, "params": params, "observations": obs, "paragraph": "",
           "comment": d.get("comment") or "", "exit_policy": {}, "line_items": {}}
    base = _carry_base(b, d)
    from . import exit_policy
    pol_in = exit_policy.carry(st.get("exit"), base.get("exit_policy"), data=base.get("data")) \
        if st.get("exit") else None
    built = base.get("built") or {}
    if pol_in and built.get("exit_policy"):
        back_ref = exit_policy.reference_of(st.get("exit")) == exit_policy.reference_of(built["exit_policy"])
        bp = exit_policy.carry(st.get("exit"), built["exit_policy"],
                               data=built["exit_policy"] if back_ref else base.get("data")) or {}
        mine = pol_in.get("settings") or {}
        extra = {k: v for k, v in (bp.get("settings") or {}).items()
                 if (exit_policy.owner_of(k) == "agent" or (back_ref and exit_policy.owner_of(k) == "data"))
                 and k not in mine}
        if extra:
            pol_in = {**pol_in, "settings": {**mine, **extra}}
    pol, rep = exit_policy.clean(pol_in, family=g.family(row["family"]), sell=g.sells[g.si[row["sell_bundle"]]])
    bad = rep["validation_errors"] + ([rep["conflict"]] if rep["conflict"] else [])
    _exit_secrets(bad, st.get("exit"))
    errs += bad
    cfg["exit_policy"] = (pol_in if bad else pol) or {}
    if cfg["exit_policy"]:
        cfg["preset"] = ""
    if st.get("line_items"):
        sec_in = LI.carry(st["line_items"], base.get("line_items"))
        if built.get("line_items"):
            sec_in = LI.fill_base(sec_in, LI.carry(st["line_items"], built["line_items"]))
        sec, lrep = LI.clean(sec_in)
        lbad = [_lines_error(e) for e in lrep["errors"]]
        errs += lbad
        cfg["line_items"] = (sec_in if lbad else sec) or {}
    else:
        cfg["line_items"] = _lines_plain((current(b["id"]) or {}).get("line_items"))
    for v in (current(b["id"]), _built_version(b["id"]) if _pending_change(b["id"]) else None,
              d.get("from_proposal")):
        if v and v.get("route") == cfg["route"] and _without_p34(v.get("params")) == params and v.get("paragraph"):
            cfg["paragraph"] = v["paragraph"]
            break
    na = g.cfg_not_allowed(cfg)
    if na:
        errs.append(na)
    return cfg, errs


def proposal_of(b: dict) -> dict | None:
    p = (b.get("meta") or {}).get("instrument_proposal")
    if not isinstance(p, dict) or not p.get("route"):
        return None
    if time.time() - float(p.get("at") or 0) > PROPOSAL_MAX_AGE_S:
        return None
    return p


def save_draft(b: dict, body: Any, who: str) -> dict:
    errs: list[str] = []
    if not isinstance(body, dict):
        raise Invalid(["a JSON object: {state, route?, comment?, line_items?, as_built?, from_proposal?}"])
    errs += [WORDS["unknown_field"].format(k=k, keys=", ".join(DRAFT_KEYS)) for k in body if k not in DRAFT_KEYS]
    st = clean_state(body.get("state"))
    st["params"] = _without_p34(st["params"])
    comment = _text(errs, body.get("comment"), "comment")
    _secrets(errs, [("comment", comment)])
    _exit_secrets(errs, st.get("exit"))
    if "line_items" in body:
        li = _lines_state(body.get("line_items"))
        if body.get("line_items") not in (None, "", {}) and not li:
            errs.append(LINES_WORDS["empty"])
        st.pop("line_items", None)
        if li:
            st["line_items"] = li
    _lines_secrets(errs, st.get("line_items"))
    if errs:
        raise Invalid(errs)
    g = grammar()
    if st["id"] and not _route_matches(g.resolve(st["id"])[0], st):
        st["id"], st["preset"] = "", ""
    named = g.resolve(body["route"])[0] if isinstance(body.get("route"), str) and body["route"] else None
    if named and not st["id"] and _route_matches(named, st):
        st["id"] = named["id"]
    if st["preset"] and not st["params"] and not st["context"]:
        st["params"], st["context"] = g.preset_terms(st["preset"])
    row = selected_route(g, st)
    d = {"state": st, "route": row["id"] if row else "", "comment": comment, "by": who, "at": time.time()}
    prev = draft_of(b) or {}
    fp, aside = prev.get("from_proposal"), prev.get("proposal_aside")
    if body.get("from_proposal") is False and fp:
        fp, aside = None, fp
    elif body.get("from_proposal") is True and not fp and aside:
        fp, aside = aside, None
    if fp:
        d["from_proposal"] = fp
    if aside:
        d["proposal_aside"] = aside
    db.merge_meta(b["id"], instrument_draft=d)
    events.state(b["id"], "instrument")
    return d


DRAFT_KEYS = ("state", "route", "comment", "line_items", "as_built", "from_proposal")


def state_of(cfg: dict) -> dict:
    """The explorer's state that shows a configuration (its route selected, nothing pinned; its exit policy as `exit`, when it has one; its line items as `line_items`, when it has them)."""
    out = {"pins": {}, "steps": [], "context": dict(cfg.get("observations") or {}),
           "params": dict(cfg.get("params") or {}), "id": cfg["route"], "preset": cfg.get("preset") or ""}
    pol = cfg.get("exit_policy")
    if pol:
        from . import exit_policy
        out["exit"] = {k: pol[k] for k in ("version", "profile", *exit_policy.SELECTORS, "settings") if k in pol}
        out["preset"] = ""
    li = _lines_plain(cfg.get("line_items"))
    if li:
        out["line_items"] = li
    return out


def discard_draft(b: dict) -> None:
    db.merge_meta(b["id"], instrument_draft=None)
    events.state(b["id"], "instrument")


def _proposal_draft(b: dict, p: dict, who: str) -> dict:
    cfg = {k: p.get(k) for k in CONFIG_KEYS}
    cfg["params"] = _without_p34(cfg.get("params"))
    comment = (current(b["id"]) or {}).get("comment") or ""
    return {"state": state_of(cfg), "route": cfg["route"], "comment": comment, "by": who,
            "at": time.time(), "from_proposal": {"by": p.get("by"), "why": p.get("why"), "at": p.get("at"),
                                                 "route": cfg["route"], "params": cfg["params"],
                                                 "paragraph": p.get("paragraph") or "",
                                                 "exit_policy": cfg.get("exit_policy") or {},
                                                 "line_items": _lines_plain(cfg.get("line_items"))}}


def proposal_cfg(b: dict, p: dict) -> tuple[dict | None, list[str]]:
    return draft_cfg(b, _proposal_draft(b, p if isinstance(p, dict) else {}, ""))


def draft_from_proposal(b: dict, who: str) -> dict:
    p = proposal_of(b)
    if not p:
        raise Invalid([WORDS["no_proposal"]])
    d = _proposal_draft(b, p, who)
    db.merge_meta(b["id"], instrument_draft=d, instrument_proposal=None)
    _proposal_settled(db.business(b["id"]) or b, "opened", who)
    events.state(b["id"], "instrument")
    return d


def dismiss_proposal(b: dict, who: str) -> None:
    p = proposal_of(b)
    if not p:
        raise Invalid([WORDS["no_proposal"]])
    db.merge_meta(b["id"], instrument_proposal=None)
    _proposal_settled(db.business(b["id"]) or b, "keep", who)
    events.emit("user", f"the robot's instrument proposal ({p.get('route')}) dismissed by {who}", business_id=b["id"])
    events.state(b["id"], "instrument")



ASSESS_SYSTEM = """You assess a trading INSTRUMENT for one business on HyperC Business Builder, for its owner.
An instrument is one ROUTE of HyperC's P34 instrument grammar: a policy family F (the opening base, leg sequence,
ordered operations, close rule and cash return), a buy arrangement B and a sell arrangement S (role-price-scope),
plus its bound deployment terms (quantity_increment, H_days and the family's own — never q: P34 decides the quantity
at every menu), market observations, and the owner's commentary. The authoring guide (the grammar) and the glossary
entries of this route are given to you.

How HyperC's P34 decides (the facts — never contradict them):
- P34 picks, at each menu (a snapshot of the opportunities open now), which opportunities to take and HOW MANY units
  of each. It never sets a price, a trigger level, a route, an effort level or a negotiation move: those are fixed
  rules the business states in its decision line item and applies the same way to its history and today.
- It learns from the business's own history of menus and their outcomes (what each opportunity would have made by
  the horizon H, with the residual rule for whatever is left). It needs at least ~10 historical menus with outcomes
  and ~100 genuinely different opportunities per menu.
- This app sends only "long" menus today (buy or commit first, then sell). A short instrument (short.cover: collect
  first, then cover) is in testing and its fits wait until the app sends short menus. Routes "in testing" are not
  proven on HyperC's P34 models yet (results may be less reliable). Routes whose support is "unsupported" are not
  handled by any HyperC model yet.
- Market patterns like wash volume, shill bids, phantom depth, bid suppression, false scarcity, corners, squeezes or
  depressing a reference price are only ever conditions OTHER participants create; they contaminate the evidence and
  the business must never engage in them itself.

When the instrument carries `line_items` (how venue items are grouped into the lines P34 chooses among, and how
bundling is handled), judge that too: can every venue the business uses, and its owner, tell exactly which item a
line is, the same way on each venue; and are the grouped units ones buyers treat as the same item (a line groups
interchangeable units — never unlike items to pad a quantity)? Name any venue or unit where they are not, and
say what the change of grouping (against `current_instrument.line_items`, when given) does.

Judge with the business's own facts (its description, decision line item, scheme, data and venues). Be concrete:
name its venues, units and numbers where the context gives them; say plainly what is unknown or unbound. "viable":
the business can run this instrument with what it has or can readily get. "conditional": it can, if named
conditions hold (data, access, a rule, a horizon). "not_viable": it cannot — say why. Never invent data the context
lacks. Plain English for a small-business owner; no hype. Call assess_instrument exactly once."""

_ASSESS = None


def _assess_tool() -> dict:
    global _ASSESS
    if _ASSESS is None:
        from . import llm
        arr = {"type": "array", "items": {"type": "string"}}
        _ASSESS = llm.tool("assess_instrument", "Your assessment of the instrument for this business.", {
            "verdict": {"type": "string", "enum": list(VERDICTS)},
            "headline": {"type": "string", "description": "one sentence: the verdict and its main reason"},
            "meaning": {"type": "string", "description": "markdown, 120-320 words: what running this instrument would "
                                                         "mean for THIS business in execution order — the unit, the "
                                                         "opening commitment, the operations, the payer, the exit, the "
                                                         "deadline, the costs and the residual on failure — with its "
                                                         "own venues and units"},
            "fits": {**arr, "description": "up to 5 reasons it fits this business"},
            "risks": {**arr, "description": "up to 5 risks or conditions"},
            "changes": {**arr, "description": "up to 6 things that would change in this business versus now (venues, "
                                              "data, the line item, the horizon, the closeout)"},
            "data_needed": {**arr, "description": "up to 5 data the business needs for P34 to decide it"},
            "p34": {"type": "string", "description": "one or two sentences: how P34 would decide for it here, and "
                                                     "whether HyperC supports it now"},
        }, required=["verdict", "headline", "meaning", "fits", "risks", "changes", "data_needed", "p34"])
    return _ASSESS


def _clip(t: Any, n: int) -> str:
    t = str(t or "")
    return t if len(t) <= n else t[: n - 1] + "…"


def glossary_for(row: dict, params: dict | None = None, obs: dict | None = None) -> list[str]:
    g = grammar()
    out: list[str] = []
    seen: set[str] = set()

    def add(term: str, section: str = "") -> None:
        key = section + "|" + term
        if key in seen:
            return
        d = g.define(term, section)
        if d:
            seen.add(key)
            out.append(f"{term} — {d}")
    buy, sell = g.buys[row["B"]], g.sells[row["S"]]
    add(row["base"], "Opening bases")
    add(f"F{row['F']} {row['family']}")
    add(f"B{row['B']} {buy['id']}")
    add(f"S{row['S']} {sell['id']}")
    for arr in (buy, sell):
        add(arr["role"], "Counterparties")
        add(arr["price"], "Pricing")
        add(arr["scope"], "Venue scopes")
        if arr.get("kind") in ("seller_lead", "media_placement"):
            add(arr["kind"], "Arrangement suffixes")
    add(f"[{row['leg_sequence']} / {row['cash_return']}]")
    add(row["leg_sequence"], "Economic leg sequences")
    add(row["cash_return"], "Cash return rules")
    add(row["close_rule"], "Closing rules")
    chain = row["operations"].replace(" > ", ">")
    if ">" in chain:
        add(chain, "Ordered operation chains")
    for op in row["step"]:
        add(op, "Individual operations")
    for t in g.terms_of(row["family"]):
        add(t, "Numeric deployment parameters")
    for k, v in (obs or {}).items():
        add(k, f"Deployment observation · {k}")
        add(v, f"Deployment observation · {k}")
    return out


def context(b: dict) -> dict:
    """What the assessor reads of the business: its description, line item, parameters, scheme, data and current instrument — clipped, secrets masked."""
    from . import contract, schemas, scheme, secretscan
    try:
        values = secretscan.own_values()
    except Exception:
        values = []

    def m(t: Any, n: int) -> str:
        try:
            return _clip(secretscan.mask(str(t or ""), values=values), n)
        except Exception:
            return _clip(t, n)
    out: dict[str, Any] = {"business": b.get("name"), "market": b.get("market_id"), "stage": b.get("stage"),
                           "description": m(b.get("description"), 9000)}
    try:
        out["decision_line_item"] = m(contract._shown_line_item(b), 3000)
    except Exception:
        pass
    out["parameters"] = {k: m((b.get("params") or {}).get(k), 300) for k in schemas.PARAM_KEYS
                         if (b.get("params") or {}).get(k)}
    try:
        row = scheme.latest(b["id"])
        doc = (row or {}).get("doc") or {}
        if doc:
            out["scheme"] = {"summary": m(doc.get("summary"), 400),
                             "steps": [{"party": m(s.get("party"), 120), "side": s.get("side"), "what": m(s.get("what"), 240)}
                                       for s in (doc.get("steps") or [])[:12]]}
            if doc.get("timeline"):
                from . import timeline
                out["scheme"]["timeline"] = timeline.summary_line(doc["timeline"])
    except Exception:
        pass
    ds = db.q1("SELECT reported FROM data_status WHERE business_id=?", (b["id"],)) or {}
    rep = db.jload(ds.get("reported"), {}) or {}
    if isinstance(rep, dict):
        srcs = rep.get("sources") or []
        out["data_sources"] = [m(s.get("name") if isinstance(s, dict) else s, 120) for s in srcs[:12]]
        out["data_phase"] = rep.get("phase")
    try:
        out["table_columns"] = contract._columns(b)
    except Exception:
        pass
    cur = current(b["id"])
    if cur:
        out["current_instrument"] = {"route": cur["route"], "shortname": cur["shortname"],
                                     "params": cur["params"], "observations": cur["observations"],
                                     "paragraph": m(cur.get("paragraph"), 1500)}
        if cur.get("exit_policy"):
            from . import exit_policy
            out["current_instrument"]["exit_policy"] = [m(x, 400) for x in exit_policy.describe(cur["exit_policy"])]
        try:
            had = LI.summary(cur.get("line_items") or None)
            if had:
                out["current_instrument"]["line_items"] = m(had, 400)
        except Exception:
            pass
    cyc = cycle_of(b)
    if cyc.get("seconds"):
        out["capital_freeze_H"] = {"value": cyc["words"], "source": cyc["source"]}
    return out


def _instrument_ctx(cfg: dict) -> dict:
    g = grammar()
    row = g.resolve(cfg["route"])[0]
    h = (cfg.get("params") or {}).get("H_days")
    sup = g.support_of(row, cfg.get("observations"), float(h) if h is not None else None, cfg.get("exit_policy"))
    fam = g.family(row["family"]) or {}
    params = _without_p34(cfg.get("params"))
    out = {"route": row["id"], "instrument_shortname": row["shortname"], "base": row["base"],
           "family": {"id": row["family"], "title": fam.get("title"), "policy": fam.get("policy")},
           "support": {"level": sup["level"], "note": sup["note"]},
           "brief": brief(row, params, cfg.get("observations"), cfg.get("preset") or "",
                          exit_policy=cfg.get("exit_policy")),
           "bound_terms": params, "unbound_terms": unbound_terms(row["family"], params),
           "p34_decides": {k: EXPLORER_WORDS["q_p34"] for k in P34_DECIDES},
           "observations": cfg.get("observations") or {},
           "glossary": glossary_for(row, cfg.get("params"), cfg.get("observations"))}
    if cfg.get("preset"):
        p = g.presets.get(cfg["preset"]) or {}
        out["named_preset"] = {"key": cfg["preset"], "title": p.get("title"), "policy": p.get("policy"),
                               "p34_binding": p.get("binding")}
    ev = exit_policy_view(row, cfg.get("exit_policy"))
    if ev:
        out["exit_policy"] = {k: ev.get(k) for k in ("profile", "reference", "update", "execution", "settings",
                                                     "binding_status", "missing_bindings", "validation_errors",
                                                     "lines") if k in ev}
        mb = ev.get("missing_by_owner") or {}
        fill = [*(mb.get("data") or []), *(mb.get("agent") or [])]
        if fill:
            out["exit_policy"]["robot_fills"] = WORDS["robot_fills_note"].format(missing=", ".join(fill))
    if cfg.get("line_items"):
        try:
            li = cfg["line_items"]
            out["line_items"] = {**(_lines_brief(li) or {}), "lines": [_clip(x, 600) for x in LI.lines(li)][:40]}
            rep = LI.report(li)
            if rep.get("robot_fills"):
                out["line_items"]["robot_fills"] = WORDS["robot_fills_note"].format(
                    missing=", ".join(rep.get("missing_agent") or []))
        except Exception:
            pass
    if cfg.get("paragraph"):
        out["paragraph"] = cfg["paragraph"]
    if cfg.get("comment"):
        out["owner_commentary"] = cfg["comment"]
    if h is not None:
        out["capital_freeze_H"] = human(float(h) * 86400.0)
    return out


def assessment(aid: Any) -> dict | None:
    r = db.q1("SELECT * FROM instrument_assessments WHERE id=?", (aid,))
    if not r:
        return None
    out = dict(r)
    out["doc"] = db.jload(r.get("doc"), {}) or {}
    return out


def assessment_for(b: dict, cfg: dict, *, ttl: float = ASSESS_TTL_S) -> dict | None:
    """The newest assessment of exactly this configuration, while it is fresh."""
    r = db.q1("SELECT id FROM instrument_assessments WHERE business_id=? AND fingerprint=? AND created_at>=? "
              "ORDER BY id DESC LIMIT 1", (b["id"], fingerprint(cfg), time.time() - ttl))
    return assessment(r["id"]) if r else None


_assess_guard = threading.Lock()
_assess_locks: dict[tuple, threading.Lock] = {}
_agent_tries: dict[str, list[float]] = {}


def _assess_lock(key: tuple) -> threading.Lock:
    """One assessment of the same thing at a time: a second request waits for the first and gets its stored answer."""
    with _assess_guard:
        if len(_assess_locks) > 2000:
            _assess_locks.clear()
        return _assess_locks.setdefault(key, threading.Lock())


def _agent_try(bid: str) -> bool:
    now = time.time()
    with _assess_guard:
        tries = [t for t in _agent_tries.get(bid, []) if t > now - 86400]
        if max(len(tries), _agent_assessments_today(bid)) >= AGENT_ASSESS_PER_DAY:
            _agent_tries[bid] = tries
            return False
        _agent_tries[bid] = tries + [now]
        return True


def _agent_assessments_today(bid: str) -> int:
    return int((db.q1("SELECT COUNT(*) n FROM instrument_assessments WHERE business_id=? AND by NOT IN ('member', '', "
                      "'definition') AND created_at>=?", (bid, time.time() - 86400)) or {}).get("n") or 0)


def assess(b: dict, cfg: dict, *, who: str, limit: bool = True) -> dict:
    """Run the assessor on a configuration: one DeepSeek call with the business's context, the authoring guide and the route's glossary entries."""
    from . import llm
    if limit and not caller.is_member(who) and not _agent_try(b["id"]):
        raise llm.LLMError(WORDS["agent_limit"].format(n=AGENT_ASSESS_PER_DAY))
    g = grammar()
    system = ASSESS_SYSTEM + "\n\n# The authoring guide (the grammar)\n\n" + g.guide
    user = json.dumps({"business": context(b), "instrument": _instrument_ctx(cfg)}, ensure_ascii=False, default=str)
    name, args = llm.pick_action(system, user, [_assess_tool()], source="instrument", business_id=b["id"],
                                 max_tokens=1800, tries=2, timeout=90)
    args = args if isinstance(args, dict) else {}
    verdict = args.get("verdict")
    if name != "assess_instrument" or verdict not in VERDICTS or not str(args.get("meaning") or "").strip():
        raise llm.LLMError(WORDS["assess_unusable"])

    def lst(k: str, n: int) -> list[str]:
        v = args.get(k) or []
        return [_clip(x, 400) for x in v if isinstance(x, str) and x.strip()][:n] if isinstance(v, list) else []
    doc = {"headline": _clip(args.get("headline"), 400), "meaning": _clip(args.get("meaning"), 4000),
           "fits": lst("fits", 5), "risks": lst("risks", 5), "changes": lst("changes", 6),
           "data_needed": lst("data_needed", 5), "p34": _clip(args.get("p34"), 600)}
    aid = db.insert("instrument_assessments", {
        "business_id": b["id"], "fingerprint": fingerprint(cfg), "route": cfg["route"], "verdict": verdict,
        "doc": db.jdump(doc), "by": "member" if caller.is_member(who) else who, "model": _model_name(),
        "created_at": time.time()})
    llm.log_decision(b["id"], "instrument assessor", name, {"route": cfg["route"], "verdict": verdict})
    events.state(b["id"], "instrument")
    return assessment(aid)


def _model_name() -> str:
    try:
        from . import robot_models
        return str(robot_models.small_model() or "")
    except Exception:
        return ""


def current_assessment(cur: dict | None) -> dict | None:
    """The assessment a recorded version was committed or recorded with (its assessment_id), else the newest one of exactly its configuration (any age) — None when it was never assessed."""
    if not cur:
        return None
    if cur.get("assessment_id"):
        a = assessment(cur["assessment_id"])
        if a:
            return a
    r = db.q1("SELECT id FROM instrument_assessments WHERE business_id=? AND fingerprint=? ORDER BY id DESC LIMIT 1",
              (cur["business_id"], fingerprint(_of_row(cur))))
    return assessment(r["id"]) if r else None


def assessment_view(a: dict | None, *, stale: bool = False) -> dict | None:
    if not a:
        return None
    d = a.get("doc") or {}
    return {"id": a["id"], "verdict": a["verdict"], "verdict_label": VERDICT_WORDS.get(a["verdict"], a["verdict"]),
            "tone": VERDICT_TONES.get(a["verdict"], "muted"), "headline": d.get("headline") or "",
            "meaning": d.get("meaning") or "", "fits": d.get("fits") or [], "risks": d.get("risks") or [],
            "changes": d.get("changes") or [], "data_needed": d.get("data_needed") or [], "p34": d.get("p34") or "",
            "at": a["created_at"], "at_label": WORDS_UI["assessed"].format(when=_ago(a["created_at"])),
            "stale": stale, "route": a.get("route"), "model": a.get("model") or ""}



def commit_plan(b: dict, cfg: dict, *, as_built: bool = False) -> dict:
    cur = current(b["id"])
    diff = difference(_of_row(cur) if cur else None, cfg, as_built=as_built)
    if diff == "nothing":
        return {"kind": "nothing", "words": WORDS["nothing"]}
    if b.get("stage") == "define":
        return {"kind": "record", "words": WORDS_UI["commit_how_record"]}
    if diff == "terms" and cur and b.get("stage") == "discover" and not _operating(b) and \
            difference({**_of_row(cur), "line_items": cfg.get("line_items") or {}}, cfg) in ("note", "nothing") \
            and not _carrying_change(b["id"]):
        try:
            li = cfg.get("line_items") or None
            fills = bool(LI.report(li).get("robot_fills")) if li else False
        except Exception:
            fills = True
        return {"kind": "note", "words": LINES_WORDS["commit_how_setup" if fills else "commit_how_setup_whole"]}
    if diff == "note":
        return {"kind": "note", "words": WORDS_UI["commit_how_note"]}
    w = _pending_change(b["id"])
    if w:
        if diff == "terms" and w.get("entry_stage") == "discover":
            return {"kind": "covered", "words": WORDS_UI["commit_how_covered"].format(seq=w["seq"]), "change": w}
        built = _built_version(b["id"])
        bdiff = difference(_of_row(built) if built else None, cfg, as_built=as_built)
        if bdiff in ("note", "nothing"):
            return {"kind": "revert", "words": WORDS_UI["commit_how_revert"].format(seq=w["seq"]), "change": w}
        if bdiff == "terms":
            return {"kind": "terms", "words": _how_terms(built, cfg), "change": w}
        return {"kind": "change", "words": WORDS_UI["commit_how_change"], "change": w}
    if diff == "terms":
        return _with_active(b, cfg, {"kind": "terms", "words": _how_terms(cur, cfg)})
    return _with_active(b, cfg, {"kind": "change", "words": WORDS_UI["commit_how_change"]})


def _how_terms(old: dict | None, new: dict) -> str:
    from . import exit_policy
    exit_moved = not exit_policy.same_terms((old or {}).get("exit_policy"), new.get("exit_policy"))
    terms_moved = ((old or {}).get("params") or {}) != (new.get("params") or {})
    if lines_moved(old, new):
        if not exit_moved and not terms_moved:
            return LINES_WORDS["commit_how"]
        return WORDS_UI["commit_how_terms_exit" if exit_moved and terms_moved else
                        "commit_how_exit" if exit_moved else "commit_how_terms"] + LINES_WORDS["commit_how_also"]
    return WORDS_UI["commit_how_terms_exit" if exit_moved and terms_moved else
                    "commit_how_exit" if exit_moved else "commit_how_terms"]


def _built_version(bid: str) -> dict | None:
    """The newest version the market is built for: one recorded at once (no change carried it) or carried by a change that is done."""
    return _row(db.q1("SELECT v.* FROM instrument_versions v LEFT JOIN business_changes c ON c.id=v.change_id "
                      "WHERE v.business_id=? AND (v.change_id IS NULL OR c.id IS NULL OR c.status='done') "
                      "ORDER BY v.id DESC LIMIT 1", (bid,)))


def _carrying_change(bid: str) -> dict | None:
    """The instrument change on its way (running, else waiting) that a version recorded now rides with."""
    return _instrument_change(bid) or _pending_change(bid)


def _replace_waiting(change: dict, who: str) -> None:
    """Cancel the waiting instrument change a newer commit replaces (nothing is put back: the newer one is recorded next)."""
    from . import business_change
    now = business_change.get(change["id"]) or change
    if now.get("status") != "waiting":
        raise Refused("busy", WORDS["busy"].format(seq=now["seq"], status=now["status"]))
    try:
        business_change.cancel(now, who, replaced=True, only_if="waiting")
    except LookupError:
        now = business_change.get(change["id"]) or change
        raise Refused("busy", WORDS["busy"].format(seq=now["seq"], status=now["status"])) from None


def _put_back(change: dict, who: str) -> None:
    """A commit that replaced the waiting change `change` failed before recording its own: the instrument is put back as the market is built for it (as a cancel of that change does)."""
    from . import business_change
    try:
        on_change_cancelled(business_change.get(change["id"]) or change, who, replaced=False)
    except Exception as e:
        events.emit("error", f"putting the instrument back after a failed commit: {e}", business_id=change.get("business_id"))


def _unsupported_words(row: dict, sup: dict, policy: dict | None = None) -> str:
    """Why an unsupported configuration cannot be committed: its horizon (shorter than 1 hour), or its policy."""
    if sup.get("short_h") and _rank(grammar().support_of(row, policy=policy)["level"]) < _rank("unsupported"):
        return WORDS["h_short_commit"]
    return WORDS["unsupported_commit"].format(name=title_of(row))


def is_time_term(k: str) -> bool:
    """A deployment term the scheme's timeline is drawn by: timeline.TIME_TERMS (H_days, the leads, the windows…) or another family term in days, hours or seconds."""
    from . import timeline
    return k in timeline.TIME_TERMS or k.endswith(("_days", "_hours", "_seconds"))


def time_terms_changed(old: dict | None, new: dict | None) -> list[str]:
    """The time terms (is_time_term) whose bound value differs between two versions' params, sorted."""
    old, new = old or {}, new or {}
    return sorted(k for k in set(old) | set(new) if is_time_term(k) and _number(old.get(k)) != _number(new.get(k)))


def _terms_what(old: dict, new: dict) -> str:
    keys = sorted(set(old) | set(new))
    return "; ".join(f"{k} {js_num(old[k]) if k in old else 'unbound'} → {js_num(new[k]) if k in new else 'unbound'}"
                     for k in keys if old.get(k) != new.get(k))


def commit(b: dict, who: str, *, override: bool = False) -> dict:
    from . import business_change
    d = draft_of(b)
    if not d:
        raise Refused("no_draft", WORDS["no_draft"])
    base = (current(b["id"]) or {}).get("id")
    cfg, errs = draft_cfg(b, d)
    if cfg is None:
        raise Refused("no_route", errs[0])
    g = grammar()
    row = g.resolve(cfg["route"])[0]
    if errs:
        na = g.cfg_not_allowed(cfg)
        raise Refused("not_allowed", na) if na else Invalid(errs)
    plan = commit_plan(b, cfg)
    co = draft_competition(b, d)
    bo = draft_bounds(b, d)
    co_moves, bo_moves = bool(co and co["changes"]), bool(bo and bo["changes"])
    if plan["kind"] == "nothing" and (co_moves or bo_moves):
        if not bo_moves:
            return _commit_competition(b, co, who, alone=True)
        if not co_moves:
            return _commit_bounds(b, bo, who, alone=True)
        out = _commit_competition(b, co, who, alone=True)
        return {**out, "plan": "blocks", "said": f"{out['said']} {_commit_bounds(b, bo, who)['said']}"}
    h = cfg["params"].get("H_days")
    sup = g.support_of(row, cfg["observations"], float(h) if h is not None else None, cfg.get("exit_policy"))
    if sup["level"] == "unsupported":
        raise Refused("unsupported", _unsupported_words(row, sup, cfg.get("exit_policy")))
    why_not = _lines_commit_refusal(b, cfg, who)
    if why_not:
        raise Refused(*why_not)
    if plan["kind"] == "nothing":
        raise Refused("nothing", WORDS["nothing"])
    a = assessment_for(b, cfg)
    if not a and plan["kind"] in ("note", "revert"):
        a = {"id": None, "verdict": "viable"}
    if not a:
        raise Refused("assess_first", WORDS["assess_first"].format(hours=int(ASSESS_TTL_S // 3600)))
    if a["verdict"] == "not_viable" and not override:
        raise Refused("needs_override", WORDS["needs_override"])
    out = _commit(b, cfg, who, plan, why=(d.get("from_proposal") or {}).get("why") or "", assessment_id=a["id"],
                  override=override, not_viable=a["verdict"] == "not_viable", draft=True, base=base)
    if co and co["changes"]:
        out["competition"] = _commit_competition(b, co, who)
    if bo_moves:
        out["bounds"] = _commit_bounds(b, bo, who)
    return out


def _commit_competition(b: dict, co: dict, who: str, *, alone: bool = False) -> dict:
    from . import competition
    out = competition.member_set_mode(db.business(b["id"]) or b, co["mode"], who)
    ch = out.get("change") or {}
    if not alone:
        return {"said": out["said"], "change": ch.get("seq")}
    discard_draft(b)
    return {"version": None, "plan": "competition", "change_id": ch.get("id"), "said": out["said"]}


def _commit_bounds(b: dict, bo: dict, who: str, *, alone: bool = False) -> dict:
    from . import outcome_bounds
    out = outcome_bounds.member_set(db.business(b["id"]) or b, bo["values"], who)
    if not alone:
        return {"said": out["said"]}
    discard_draft(b)
    return {"version": None, "plan": "bounds", "change_id": None, "said": out["said"]}


def _lines_commit_refusal(b: dict, cfg: dict, who: str) -> tuple[str, str] | None:
    try:
        li = cfg.get("line_items") or None
        rep = LI.report(li) if li else {"status": "", "missing": [], "missing_member": []}
        ok = bool(li) and LI.committable(rep)
        if line_items_required(b):
            if not ok:
                miss = ", ".join(rep.get("missing_member") or rep.get("errors") or [])
                return "lines_required", LINES_WORDS["required_commit"].format(
                    missing=f" (missing: {miss})" if miss else "")
        had = (current(b["id"]) or {}).get("line_items") or None
        if not ok and _lines_plain(li) != _lines_plain(had):
            if li:
                return "lines_incomplete", LINES_WORDS["incomplete"].format(
                    missing=", ".join(rep.get("missing_member") or rep.get("errors") or ["a complete section"]))
            if _lines_complete(had):
                return "lines_required", LINES_WORDS["removed"].format(summary=LI.summary(had))
        if not caller.is_member(who):
            words = _identity_refusal(b, (current(b["id"]) or {}).get("line_items") or None, li, who)
            if words:
                return "lines_looser", words
        return None
    except Exception:
        return None


def commit_cfg(b: dict, cfg: Any, who: str, *, why: str = "") -> dict:
    cfg, errs = clean(cfg if isinstance(cfg, dict) else {})
    g = grammar()
    row = g.resolve(cfg.get("route"))[0] if cfg.get("route") else None
    if errs or not row:
        raise Invalid(errs or [WORDS["no_route"]])
    h = cfg["params"].get("H_days")
    sup = g.support_of(row, cfg["observations"], float(h) if h is not None else None, cfg.get("exit_policy"))
    if sup["level"] == "unsupported":
        raise Refused("unsupported", _unsupported_words(row, sup, cfg.get("exit_policy")))
    li = cfg.get("line_items") or None
    if li and not _lines_committable(li) and lines_moved(_built_version(b["id"]) or current(b["id"]), cfg):
        rep = LI.report(li)
        raise Refused("lines_incomplete", LINES_WORDS["incomplete"].format(
            missing=", ".join(rep.get("missing_member") or rep.get("errors") or rep.get("missing")
                              or ["a complete section"])))
    plan = commit_plan(b, cfg)
    if plan["kind"] == "nothing":
        raise Refused("nothing", WORDS["nothing"])
    return _commit(b, cfg, who, plan, why=why, assessment_id=None, override=False, not_viable=False, draft=False)


def _commit(b: dict, cfg: dict, who: str, plan: dict, *, why: str, assessment_id: Any, override: bool,
            not_viable: bool, draft: bool, base: int | None = None) -> dict:
    """commit / commit_cfg: `cfg` recorded as the member's instrument by its plan (commit_plan) — another route or other terms on a started business ride a business change of kind `instrument`."""
    from . import business_change
    g = grammar()
    row = g.resolve(cfg["route"])[0]
    change_id = None
    regroup = False
    if plan["kind"] == "note":
        change_id = (_carrying_change(b["id"]) or {}).get("id")
    elif plan["kind"] == "covered":
        change_id = plan["change"]["id"]
    elif plan["kind"] == "revert":
        _replace_waiting(plan["change"], who)
    elif plan["kind"] in ("change", "terms"):
        act = business_change.active(b["id"])
        replace = None
        if act and not (act.get("kind") == "instrument" and act["status"] == "waiting"):
            replace = _replaceable(b["id"], who, act)
            if not replace:
                raise Refused("busy", WORDS["busy"].format(seq=act["seq"], status=act["status"]))
            if act.get("kind") == "instrument" and act["status"] == "running":
                p2 = _against_built(b, cfg)
                if p2 is None:
                    raise Refused("busy", WORDS["busy_back_running"].format(seq=act["seq"]))
                plan = {**plan, **p2}
        built = _built_version(b["id"])
        regroup = bool(cfg.get("line_items")) and lines_moved(built, cfg)
        old_row = g.resolve(built["route"])[0] if built else None
        if plan["kind"] == "terms":
            from . import exit_policy
            old_p = (built or {}).get("params") or {}
            timed = time_terms_changed(old_p, cfg["params"])
            what = _terms_what(old_p, cfg["params"])
            if not exit_policy.same_terms((built or {}).get("exit_policy"), cfg.get("exit_policy")):
                what = "; ".join(x for x in (what, WORDS["terms_exit"].format(
                    old=exit_policy.summary((built or {}).get("exit_policy")),
                    new=exit_policy.summary(_numbered_policy(b["id"], cfg.get("exit_policy"), built)))) if x)
            if lines_moved(built, cfg):
                what = "; ".join(x for x in (what, LINES_WORDS["terms_lines"].format(
                    old=LI.summary((built or {}).get("line_items") or None) or LINES_WORDS["none_words"],
                    new=LI.summary(cfg.get("line_items") or None) or LINES_WORDS["none_words"])) if x)
            summary = WORDS["terms_summary"].format(who=caller.third_person(who), new=title_of(row),
                                                    what=what) + (
                WORDS["terms_timeline"].format(terms=", ".join(timed)) if timed else "")
            entry = "assemble"
        else:
            summary = WORDS["change_summary"].format(who=caller.third_person(who),
                                                     old=title_of(old_row) if old_row else "none",
                                                     new=title_of(row), route=row["id"])
            entry = None
        if replace:
            entry = _entry_carrying(db.business(b["id"]) or b, replace, entry)
        body = {"summary": _clip(summary, business_change.SUMMARY_MAX), "kind": "instrument",
                **({"start": "now"} if _external(who) else {})}
        try:
            business_change.validate(b, body, internal=True)
        except business_change.Invalid as e:
            raise Invalid(e.errors) from None
        if act and not replace:
            _replace_waiting(act, who)
        try:
            c = business_change.request(b, body, who, internal=True, entry=entry, start=False, replace=replace)
        except business_change.Busy as e:
            if act and not replace:
                _put_back(act, who)
            raise Refused("busy", WORDS["busy"].format(seq=e.change["seq"], status=e.change["status"])) from None
        except business_change.Invalid as e:
            if act and not replace:
                _put_back(act, who)
            raise Invalid(e.errors) from None
        change_id = c["id"]
        _note_change(b["id"], c, built["route"] if built else None, cfg["route"], terms=(plan["kind"] == "terms"))
        if _external(who):
            _investigation_moot(b, c)
    src = "member" if caller.is_member(who) else "agent"
    before = current(b["id"])
    if base is not None and before and before["id"] != base and cfg.get("exit_policy"):
        cfg = {**cfg, "exit_policy": _data_since(b["id"], cfg["exit_policy"], before, base)}
    rec = store(db.business(b["id"]) or b, cfg, source=src, chosen_by=src, by=who, base=base,
                why=why, assessment_id=assessment_id, override=override, change_id=change_id,
                line_accepted_by=who if src == "member" else "", line_applied=True if regroup else None)
    only_lines = _only_lines(before, _of_row(rec))
    db.merge_meta(b["id"], instrument_fix=None, **({} if only_lines else {"instrument_correction": None}),
                  **({"instrument_draft": None} if draft else {}))
    if not only_lines:
        _close_questions(b["id"], "the member committed another instrument")
    _lines_recorded(b, before, rec)
    if plan["kind"] in ("change", "terms"):
        business_change.try_start(business_change.get(change_id))
    events.emit("user", f"instrument committed by {who}: {title_of(row)} — {plan['kind']}"
                + (f" — business change #{(business_change.get(change_id) or {}).get('seq')}" if change_id else "")
                + (" — override of a not-viable verdict" if override and not_viable else ""),
                business_id=b["id"])
    events.state(b["id"], "business")
    return {"version": rec, "plan": plan["kind"], "change_id": change_id}



def _operating(b: dict) -> bool:
    try:
        from . import applicability
        return applicability.past_setup(b)
    except Exception:
        return b.get("stage") in ("fit", "execute", "monitor")


def _scheme_cycle(bid: str) -> str:
    try:
        from . import scheme
        tl = ((scheme.latest(bid) or {}).get("doc") or {}).get("timeline")
        return str(tl.get("cycle") or "") if isinstance(tl, dict) else ""
    except Exception:
        return ""


def _built_long(b: dict | None) -> bool:
    return True if not b else _operating(b)


def _short_refusal(b: dict, row: dict | None, cur: dict | None, *, correcting: bool, variant_pick: bool) -> str:
    if not row or row["base"] != "short.cover" or b.get("stage") in ("define", "discover") or variant_pick:
        return ""
    if cur is None:
        return WORDS["legacy_short"] if _built_long(b) else ""
    if correcting and cur.get("base") != "short.cover":
        c = correction_of(b) or {}
        if isinstance(c.get("gap"), dict):
            return FOLLOW_WORDS["gap_short"].format(route=cur["route"])
        return FOLLOW_WORDS["correction_short"] if _built_long(b) else ""
    return ""


def _tell_correction_short(b: dict, row: dict) -> None:
    try:
        c = ((db.business(b["id"]) or b).get("meta") or {}).get("instrument_correction")
        if not isinstance(c, dict) or c.get("short_told"):
            return
        from . import orchestrator
        db.merge_meta(b["id"], instrument_correction={**c, "short_told": row["id"]})
        db.notify(b["id"], "warn", FOLLOW_WORDS["correction_short_told"].format(
            name=b["name"], title=orchestrator.INSTRUMENT_CORRECTION_TITLE, short=title_of(row)))
    except Exception:
        pass


def _instrument_change(bid: str) -> dict | None:
    """The instrument change the robots carry now (running)."""
    from . import business_change
    c = business_change.running(bid)
    return c if c and c.get("kind") == "instrument" else None


def _pending_change(bid: str) -> dict | None:
    """An instrument change that WAITS to start: the route is recorded, the market not rebuilt for it yet."""
    from . import business_change
    c = business_change.active(bid)
    return c if c and c.get("kind") == "instrument" and c.get("status") == "waiting" else None


def _external(who: str | None) -> bool:
    """An action that is the member's own: the member, or their agent on their behalf (caller.py's labels) — never a robot's record (business_change.ROBOT) or the app's own."""
    from . import business_change
    return bool(who) and who not in (business_change.ROBOT, "the app")


def _replaceable(bid: str, who: str | None, act: dict | None = None) -> dict | None:
    from . import business_change
    act = act if act is not None else business_change.active(bid)
    if not act or not _external(who) or act.get("kind") not in business_change.INTERNAL_KINDS:
        return None
    if act.get("kind") == "instrument" and act.get("status") == "waiting":
        return None
    return act


def _against_built(b: dict, cfg: dict) -> dict | None:
    """While an instrument change RUNS its version is not built yet: what committing `cfg` changes is measured against what the market is built for — {kind: terms | change, words}."""
    built = _built_version(b["id"])
    bdiff = difference(_of_row(built) if built else None, cfg)
    if bdiff in ("note", "nothing"):
        return None
    if bdiff == "terms":
        return {"kind": "terms", "words": _how_terms(built, cfg)}
    return {"kind": "change", "words": WORDS_UI["commit_how_change"]}


def _entry_carrying(b: dict, old: dict, entry: str | None) -> str | None:
    from . import business_change
    if old.get("kind") != "instrument":
        return entry
    owed = business_change._owed_from(b, old)
    own = entry or business_change.ENTRY["instrument"]
    if owed in ("discover", "collect", "assemble") and business_change._stage_i(owed) < business_change._stage_i(own):
        return owed
    return entry


def _with_active(b: dict, cfg: dict, plan: dict) -> dict:
    from . import business_change
    act = business_change.active(b["id"])
    if not act:
        return plan
    info = {"id": act["id"], "seq": act["seq"], "kind": act.get("kind"), "status": act.get("status")}
    what = business_change.KIND_WORDS.get(act.get("kind"), act.get("kind"))
    status = business_change.STATUS_WORDS.get(act.get("status"), act.get("status") or "").lower()
    if act.get("kind") not in business_change.INTERNAL_KINDS:
        words = WORDS_UI["commit_busy"].format(seq=act["seq"], what=what, status=status)
        return {**plan, "busy": {**info, "words": words}}
    if act.get("kind") == "instrument" and act.get("status") == "running":
        p2 = _against_built(b, cfg)
        if p2 is None:
            return {**plan, "busy": {**info, "words": WORDS["busy_back_running"].format(seq=act["seq"])}}
        plan = {**plan, **p2}
    return {**plan, "replaces": info,
            "words": plan["words"] + " " + WORDS_UI["commit_replaces"].format(seq=act["seq"], what=what, status=status)}


def _investigation_moot(b: dict, c: dict | None) -> None:
    """The member's instrument action filed a rebuild (`c`): the investigation's open question — how the fits go on with the history as it was — is moot and withdrawn (investigation.supersede)."""
    if not c:
        return
    try:
        from . import investigation
        investigation.supersede(db.business(b["id"]) or b, WORDS["investigation_moot"].format(seq=c["seq"]))
    except Exception as e:
        events.emit("error", f"the investigation's question after the instrument change: {type(e).__name__}: {e}"[:300],
                    business_id=b.get("id"))


def fix_of(b: dict) -> dict | None:
    fix = (b.get("meta") or {}).get("instrument_fix")
    if not isinstance(fix, dict) or not fix.get("at"):
        return None
    if not fix.get("change_id"):
        return fix
    from . import business_change
    c = business_change.get(fix["change_id"])
    if c and c.get("status") in business_change.ACTIVE:
        return fix
    _fix_over(b["id"])
    return None


def _fix_over(bid: str) -> None:
    db.merge_meta(bid, instrument_fix=None, instrument_violation_asked=None)


def on_change_cancelled(c: dict, who: str, *, replaced: bool = False) -> None:
    bid = c["business_id"]
    b = db.business(bid)
    if not b:
        return
    try:
        from . import regroup
        regroup.on_change_status({**c, "status": "cancelled"})
    except Exception:
        pass
    meta = b.get("meta") or {}
    fix = meta.get("instrument_fix") or {}
    if isinstance(fix, dict) and fix.get("change_id") == c["id"]:
        _fix_over(bid)
    if (meta.get("instrument_change") or {}).get("id") == c["id"]:
        db.merge_meta(bid, instrument_change=None)
    conform = meta.get("instrument_conform") or {}
    if isinstance(conform, dict) and conform.get("change_id") == c["id"]:
        db.merge_meta(bid, instrument_conform=None)
    redo = meta.get("exit_redo") or {}
    if isinstance(redo, dict) and redo.get("kind") == "conform" and redo.get("change_id") == c["id"]:
        db.merge_meta(bid, exit_redo=None)
    if replaced:
        return
    mine = db.q1("SELECT id FROM instrument_versions WHERE business_id=? AND change_id=? ORDER BY id LIMIT 1", (bid, c["id"]))
    before = _built_version(bid) if mine else None
    if before and resolve(before["route"]):
        store(b, _of_row(before), source=before["source"], chosen_by=before["chosen_by"], by=before["by"],
              why=WORDS["restored"].format(seq=c["seq"], who=who, v=before["seq"]),
              accepted_by=before.get("accepted_by") or "")
        return
    b = db.business(bid) or b
    if mine:
        now = current(bid)
        if now:
            _brief(now)
        else:
            db.update_business(bid, instrument="")
            _close_questions(bid, "the instrument change was cancelled")
        events.state(bid, "instrument")
        events.state(bid, "market")
    _write_files(db.business(bid) or b)


def on_change_status(c: dict) -> None:
    try:
        if (c or {}).get("kind") != "instrument":
            return
        b = db.business(c["business_id"])
        if b:
            write_file(b)
            from . import scheme
            if scheme.latest(b["id"]):
                scheme.write_file(db.business(b["id"]) or b)
            _sync_lines(b)
            _refresh_agents(b["id"])
            if c.get("status") == "done":
                _relocate_own(b["id"])
            try:
                from . import regroup
                regroup.on_change_status(c)
            except Exception:
                pass
    except Exception as e:
        events.emit("error", f"rewriting {FILE} after business change #{(c or {}).get('seq')}: {e}",
                    business_id=(c or {}).get("business_id"))


def _fixing(b: dict, change: dict | None) -> bool:
    """The member's fix of an unsupported route is under way: its own business change runs (`change`, the running instrument change)."""
    fix = fix_of(b)
    return bool(fix and change and fix.get("change_id") == change["id"])


SET_KEYS = (*CONFIG_KEYS, "shortname", "why")


def _merged_policy(mine: Any, new: Any, given: bool, *, member: bool) -> tuple[Any, list[str], Any]:
    from . import exit_policy
    if not isinstance(mine, dict) or not mine:
        return None, [], None
    if not given:
        return mine, [], None
    if new in (None, "", {}):
        return (mine, [], {}) if member else (None, [], None)
    if not isinstance(new, dict):
        return None, [], None
    if new.get("profile") not in (None, "", mine.get("profile")):
        return (mine, [], new) if member else (None, [], None)
    ms = mine.get("settings") if isinstance(mine.get("settings"), dict) else {}
    ns = new.get("settings") if isinstance(new.get("settings"), dict) else {}
    head = {k: v for k, v in new.items() if k != "settings" and v not in (None, "")}
    if member:
        other = [k for k in head if k in mine and head[k] != mine[k] and k != "version"]
        theirs = [k for k in ns if exit_policy.owner_of(k) == "member" and k in ms and ns[k] != ms[k]]
        if other or theirs:
            return mine, [], {**mine, **head, "settings": {**ms, **ns}}
        kept = [f"exit_policy.settings.{k}" for k in ns
                if exit_policy.owner_of(k) == "data" and k in ms and ns[k] != ms[k]]
        settings = dict(ms)
        for k, v in ns.items():
            who = exit_policy.owner_of(k)
            if who == "agent" or (who != "app" and k not in ms):
                settings[k] = v
        return {**mine, **{k: v for k, v in head.items() if k not in mine}, "settings": settings}, kept, None
    if new.get("settings") is not None and not isinstance(new.get("settings"), dict):
        return None, [], None
    return {**mine, **head, "settings": {**ms, **ns}}, [], None


SALE_REF_META = "sale_reference_set"


def _sale_mark(b: dict, cur: dict | None) -> dict | None:
    try:
        from . import exit_policy
        mark = (b.get("meta") or {}).get(SALE_REF_META)
        pol = (cur or {}).get("exit_policy") or {}
        if not isinstance(mark, dict) or not pol:
            return None
        if mark.get("reference") and mark["reference"] != exit_policy.reference_of(pol):
            return None
        return mark
    except Exception:
        return None


def _member_data(b: dict, cur: dict | None) -> dict:
    try:
        from . import exit_policy
        mark = _sale_mark(b, cur)
        if not mark or not cur:
            return {}
        cs = ((cur.get("exit_policy") or {}).get("settings") or {})
        vals = mark.get("values")
        if not isinstance(vals, dict):
            return {k: cs[k] for k in mark.get("keys") or [] if exit_policy.owner_of(k) == "data" and k in cs}
        return {k: v for k, v in vals.items()
                if k in (mark.get("keys") or []) and exit_policy.owner_of(k) == "data" and k in cs and cs[k] == v}
    except Exception:
        return {}


def _data_since(bid: str, pol: Any, prev: dict, base: int) -> Any:
    try:
        from . import exit_policy
        if not isinstance(pol, dict) or not pol:
            return pol
        b = db.business(bid) or {}
        mark = _sale_mark(b, prev)
        if not mark or int(mark.get("version") or 0) <= int(base):
            return pol
        if exit_policy.reference_of(pol) != exit_policy.reference_of(prev.get("exit_policy")):
            return pol
        mine = _member_data(b, prev)
        s = dict(pol.get("settings") or {}) if isinstance(pol.get("settings"), dict) else {}
        if not mine or all(s.get(k) == v for k, v in mine.items()):
            return pol
        s.update(mine)
        act = {f["id"] for f in exit_policy.active_fields(pol, s)}
        order = [f["id"] for f in exit_policy.fields()]
        keep = {k: v for k, v in s.items() if k in act or k not in order}
        return {**pol, "settings": dict(sorted(keep.items(),
                                               key=lambda kv: order.index(kv[0]) if kv[0] in order else len(order)))}
    except Exception:
        return pol


def robot_set(b: dict, body: Any, *, run_id: str | None, by: str = "robot", lines_only: bool = False) -> dict:
    """The robot records the instrument (`hcb instrument set`)."""
    body = dict(body or {}) if isinstance(body, dict) else {}
    errs: list[str] = [WORDS["unknown_field"].format(k=k, keys=", ".join(x for x in SET_KEYS if x != "comment"))
                       for k in body if k not in SET_KEYS]
    if "comment" in body:
        errs.append(WORDS["robot_comment"])
        body.pop("comment")
    n_errs = len(errs)
    why = _text(errs, body.pop("why", None), "why", WHY_MAX)
    why_ok = len(errs) == n_errs
    given_short = str(body.pop("shortname", "") or "").strip()
    for k in [k for k in body if k not in CONFIG_KEYS]:
        body.pop(k)
    bid = b["id"]
    g = grammar()
    cur = current(bid)
    row = g.resolve(body.get("route"))[0] if body.get("route") else None
    if _raced_first(bid, cur, row, run_id):
        return {"status": "unchanged", "route": cur["route"], "shortname": cur["shortname"],
                "title": title_of(resolve(cur["route"])) if resolve(cur["route"]) else cur["route"],
                "support": cur.get("support") or "", "warnings": [],
                "note": WORDS["raced_first"].format(name=cur["shortname"])}
    ctx = authoring(b, run_id)
    first_lines = False
    if lines_only:
        if not cur:
            raise Invalid([LINES_WORDS["none"]])
        if not _lines_run_ok(run_id):
            raise Invalid([LINES_WORDS["run"]])
        li0 = cur.get("line_items") or None
        try:
            open_lines = not li0 or not _lines_complete(li0) or (
                line_items_required(b) and LI.support(li0).get("level") == "unsupported"
                and not cur.get("line_accepted_by") and _lines_author(cur) not in OWNERS)
        except Exception:
            open_lines = not li0
        first_lines = open_lines and not _operating(b)
        if not ctx and not first_lines:
            raise Invalid([LINES_WORDS["follow"].format(summary=LI.summary(li0)) if li0 and LI.summary(li0)
                           else LINES_WORDS["not_yours"]])
    elif not ctx:
        raise Invalid([follow_words(b, cur)])
    rg = _regroup_on(b)
    if rg:
        from . import regroup
        if not lines_only:
            raise Invalid([regroup.WORDS["lines_only"]])
        why_not = regroup.record_refusal(b, body.get("line_items"))
        if why_not:
            raise Invalid([why_not])
    correcting = ctx == "correction"
    auto_fix = correcting and bool((correction_of(b) or {}).get("auto"))
    same_route = bool(cur and row and row["id"] == cur["route"])
    variant_pick = _variant_pick(b, cur)
    member_route = bool(same_route and cur.get("chosen_by") in OWNERS and not variant_pick
                        and (not correcting or auto_fix))
    loads = bool(str(body.get("preset") or "").strip()) and not body.get("params") and not body.get("observations")
    kept: list[str] = []
    if same_route:
        mine_p, mine_o = cur.get("params") or {}, cur.get("observations") or {}
        new_p, new_o = body.get("params") or {}, body.get("observations") or {}
        new_x = body.get("exit_policy")
        if not isinstance(new_p, dict) or not isinstance(new_o, dict) or (new_x and not isinstance(new_x, dict)):
            pass
        elif member_route:
            kept = [k for k in new_p if k in mine_p and _number(new_p[k]) != _number(mine_p[k])] + \
                   [k for k in new_o if k in mine_o and new_o[k] != mine_o[k]]
            body = {**body, "params": {**new_p, **mine_p}, "observations": {**new_o, **mine_o},
                    "preset": cur.get("preset") or ""}
        elif not loads:
            body = {**body, "params": {**mine_p, **new_p}, "observations": {**mine_o, **new_o},
                    "preset": body["preset"] if "preset" in body else cur.get("preset") or ""}
        pol, pkept, pol_prop = _merged_policy(cur.get("exit_policy"), body.get("exit_policy"), "exit_policy" in body,
                                              member=member_route)
        kept += pkept
        if pol is not None:
            body = {**body, "exit_policy": pol}
    else:
        pol_prop = None
    mdata = _member_data(b, cur)
    x = body.get("exit_policy")
    from . import exit_policy as _xp
    if mdata and isinstance(x, dict) and x and isinstance(x.get("settings") or {}, dict) \
            and _xp.reference_of(x) == _xp.reference_of((cur or {}).get("exit_policy")):
        xs = dict(x.get("settings") or {})
        kept += [f"exit_policy.settings.{k}" for k, v in mdata.items() if k in xs and xs[k] != v
                 and f"exit_policy.settings.{k}" not in kept]
        body = {**body, "exit_policy": {**x, "settings": {**xs, **mdata}}}
    mine_l = _lines_plain((cur or {}).get("line_items"))
    given_l = body.get("line_items") not in (None, "", {})
    if lines_only and not given_l:
        errs.append(LINES_WORDS["empty"])
    owned_lines = bool(mine_l and _lines_author(cur) in OWNERS)
    member_lines = bool(member_route and owned_lines)
    lines_prop = None
    if mine_l and not given_l:
        body = {**body, "line_items": mine_l}
    elif mine_l and given_l and owned_lines:
        raw = body.get("line_items")
        try:
            raw = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except ValueError:
            pass
        if isinstance(raw, dict):
            other = any(g and g != m for g, m in zip(LI.member_keys(raw), LI.member_keys(mine_l)))
            if member_lines and other:
                lines_prop = raw
                body = {**body, "line_items": mine_l}
            elif not other and correcting and not auto_fix and all(LI.member_keys(raw)):
                pass
            elif not other:
                body = {**body, "line_items": LI.merge_agent(mine_l, raw)}
    if mine_l and given_l and lines_prop is None and _lines_complete(mine_l):
        got_l, got_rep = LI.clean(body.get("line_items"))
        if got_l and not got_rep.get("errors") and got_rep.get("status") != "complete" \
                and _lines_plain(got_l) != mine_l:
            errs.append(LINES_WORDS["no_draft_over"].format(
                missing=", ".join(got_rep.get("missing") or ["?"]), summary=LI.summary(mine_l)))
    body["comment"] = (cur.get("comment") or "") if same_route else ""
    cfg, cerrs = clean(body)
    errs += cerrs
    prop_cfg = None
    if lines_prop is not None or pol_prop is not None:
        pb = {**body, **({"line_items": lines_prop} if lines_prop is not None else {}),
              **({"exit_policy": pol_prop} if pol_prop is not None else {})}
        prop_cfg, perrs = clean(pb)
        errs += [e for e in perrs if e not in errs]
    if row and given_short and given_short != row["shortname"]:
        errs.append(WORDS["shortname"].format(given=given_short, want=row["shortname"]))
    if lines_only:
        cfg["paragraph"] = cur.get("paragraph") or ""
    elif not (PARAGRAPH_MIN <= len(cfg.get("paragraph") or "") <= TEXT_MAX):
        if not (same_route and not cfg.get("paragraph") and cur.get("paragraph")):
            errs.append(WORDS["paragraph"].format(lo=PARAGRAPH_MIN, hi=TEXT_MAX))
        else:
            cfg["paragraph"] = cur["paragraph"]
    if why_ok:
        if not (WHY_MIN <= len(why) <= WHY_MAX):
            errs.append(WORDS["why"].format(lo=WHY_MIN, hi=WHY_MAX))
        else:
            _secrets(errs, [("why", why)])
    short_why = _short_refusal(b, row, cur, correcting=correcting, variant_pick=variant_pick)
    if short_why:
        errs.append(short_why)
        if short_why == FOLLOW_WORDS["correction_short"]:
            _tell_correction_short(b, row)
    gap = trigger_gap(row["family"], cfg["params"]) if row and not errs else []
    if gap and not member_route and not lines_only:
        errs.append(FOLLOW_WORDS["trigger_gap"].format(terms=", ".join(gap), first=gap[0]))
    if cur is None and not errs and not cfg.get("line_items") and line_items_required(b):
        errs.append(LINES_WORDS["required"])
    if errs:
        raise Invalid(errs)
    h = cfg["params"].get("H_days")
    sup = g.support_of(row, cfg["observations"], float(h) if h is not None else None, cfg.get("exit_policy"))
    change = _instrument_change(bid)
    fixing = _fixing(b, change)
    diff = difference(_of_row(cur) if cur else None, cfg)
    loosen = ""
    choice = bool(prop_cfg is not None and cur is not None and (not correcting or auto_fix))
    if diff == "nothing" and not variant_pick and not choice:
        status = "unchanged"
    elif first_lines and not ctx:
        status = "applied"
    elif cur is None or fixing or variant_pick or correcting:
        status = "applied"
    elif cur.get("chosen_by") in OWNERS:
        status = "applied" if (member_route and (change or not _operating(b))) else "proposal"
    elif _operating(b) and not change:
        status = "proposal"
    else:
        status = "applied"
    if choice:
        status = "proposal"
    if status == "applied" and cur is not None and not correcting and not rg:
        loosen = _identity_refusal(b, cur.get("line_items") or None, cfg.get("line_items") or None, by)
        if loosen:
            status = "proposal"
    if status == "applied" and correcting and not auto_fix and not lines_only and not rg:
        since = _stale_correction(b, cur, cfg)
        if since:
            return _ask_recheck(b, cur, row, cfg, sup, why=why, run_id=run_id, since=since)
    base = cur
    own = _carrying_rebuild(cur) if cur is not None and status == "applied" and not change and not fixing and \
        row["id"] != cur["route"] else None
    if own and own["status"] == "waiting":
        from . import business_change
        try:
            _replace_waiting(own, business_change.ROBOT)
        except Refused:
            pass
        else:
            _close_questions(bid, "the robot recorded another route")
            base = _built_version(bid) or cur
            if cur.get("accepted_by"):
                db.notify(bid, "info", WORDS["kept_replaced"].format(name=b["name"], old=cur["shortname"],
                                                                     new=row["shortname"]))
    carrying = change or _pending_change(bid)
    rebuild, busy_note = None, ""
    if status == "applied" and base is not None and row["id"] != base["route"] and not carrying and not fixing \
            and not correcting and b.get("stage") in REBUILD_STAGES and not _operating(b):
        rebuild, busy_note = _file_setup_rebuild(b, base, row)
        if busy_note:
            status = "proposal"
    out = {"status": status, "route": row["id"], "shortname": row["shortname"], "title": title_of(row),
           "support": sup["level"], "warnings": []}
    if cfg.get("preset"):
        out["preset"] = cfg["preset"]
    if kept:
        out["warnings"].append("kept the member's own values for: " + ", ".join(kept) + " (theirs win; propose a "
                               "change in your report if they are wrong)")
    if sup["level"] == "unsupported":
        out["warnings"].append(f"{title_of(row)} is NOT supported by HyperC's models yet ({sup['note']}) — a violation: "
                               + ("the member asked for a SUPPORTED route: record one" if fixing else
                                  "the robot is STOPPED and the member is asked: choose a supported route (the "
                                  "simplest one that can express the business), keep it, or pause the business"))
    elif sup["level"] == "testing":
        out["warnings"].append(f"{title_of(row)} is in testing ({sup['note']}) — say so to the member"
                               + (f"; {WORDS['short_hold']}" if row["base"] == "short.cover" else ""))
    unbound = unbound_terms(row["family"], cfg["params"])
    if unbound:
        out["unbound"] = unbound
    ev = exit_policy_view(row, cfg.get("exit_policy"))
    if ev:
        out["exit_policy"] = {k: ev[k] for k in ("binding_status", "missing_bindings", "validation_errors") if k in ev}
        if ev.get("binding_status") == "draft":
            out["warnings"].append(WORDS["exit_draft"].format(names=", ".join(ev["missing_bindings"])))
    if gap and not lines_only:
        out["warnings"].append(FOLLOW_WORDS["trigger_gap"].format(terms=", ".join(gap), first=gap[0]))
    lb = _lines_brief(cfg.get("line_items"))
    if lb:
        out["line_items"] = lb
        out["warnings"] += _lines_warnings(cfg.get("line_items"))
    if status == "unchanged":
        if correcting:
            correction_done(b, cur, None)
        if rg and cur is not None:
            from . import regroup
            regroup.on_recorded(b, cur)
            out["note"] = LINES_WORDS["regroup_same"]
        waiting = robot_proposal_waiting(db.business(bid) or b)
        if waiting:
            still = FOLLOW_WORDS["withdraw_still"].format(
                q=f" (question #{waiting['question']})" if waiting.get("question") else "")
            out["note"] = f"{out['note'].rstrip('. ')}. {still}" if out.get("note") else still
        return out
    if status == "proposal":
        pcfg = prop_cfg if choice else cfg
        pcfg["paragraph"] = pcfg.get("paragraph") or cfg.get("paragraph") or ""
        db.merge_meta(bid, instrument_proposal={**pcfg, "why": why, "by": by, "run_id": run_id, "at": time.time(),
                                                "base": cur["id"] if cur else None})
        events.emit("supervisor", f"the robot proposes another instrument: {title_of(row)} — the member decides",
                    business_id=bid)
        events.state(bid, "instrument")
        asked = None
        try:
            asked = raise_discrepancy(db.business(bid) or b, what=why,
                                      about="terms" if same_route else "route", by=_robot_label(), run_id=run_id,
                                      kind="proposal", proposal={**pcfg, "why": why})
        except Invalid:
            pass
        if asked and asked.get("question"):
            out["question"] = asked["question"]
        if choice and not busy_note:
            busy_note = WORDS["member_choice"].format(what=", ".join(
                [*(["line items: grouping and bundling"] if lines_prop is not None else []),
                 *(["the exit policy's choices"] if pol_prop is not None else [])]))
        if loosen and not busy_note:
            busy_note = LINES_WORDS["loosen_proposal"].format(why=_clip(loosen, 400)) + \
                ". Until then build by the recorded instrument"
        out["note"] = busy_note or ("recorded as a PROPOSAL: the member (or their agent) chose the current instrument "
                                    "— " + ("the member is asked: they approve it, open it on the Instrument tab or "
                                            "keep theirs" if out.get("question") else
                                            "the member applies it or opens it on the Instrument tab, or dismisses "
                                            "it")
                                    + ". Until then build by the recorded instrument")
        out["withdraw"] = FOLLOW_WORDS["withdraw_hint"]
        return out
    owner = cur.get("chosen_by") if member_route else "robot"
    accepted = cur["accepted_by"] if (same_route and cur.get("accepted_by")) else ""
    carrying = rebuild or carrying
    rec = store(b, cfg, source="robot", base=(cur or {}).get("id"),
                chosen_by=(cur.get("chosen_by") or "robot") if correcting or lines_only else owner, by=by,
                why=why, run_id=run_id, accepted_by=accepted, change_id=carrying["id"] if carrying else None,
                **({"line_applied": True} if rg else {}))
    _lines_recorded(b, cur, rec)
    if rg:
        from . import regroup
        regroup.on_recorded(b, rec)
    if correcting and not _correction_lines_recorded(b, cur, rec):
        correction_done(b, cur, rec, by=by)
    elif cur is None and rec["base"] == "short.cover" and b.get("stage") not in ("define", "discover"):
        db.notify(bid, "info", WORDS["short_recorded"].format(name=b["name"], short=title_of(row)))
    if fixing and not rec["violation"]:
        db.merge_meta(bid, instrument_fix=None)
    note = (db.business(bid) or b).get("meta", {}).get("instrument_change") or {}
    if change and note.get("id") == change["id"] and note.get("new") != cfg["route"]:
        db.merge_meta(bid, instrument_change={**note, "new": cfg["route"]})
    out["version"] = rec["seq"]
    if rec["violation"] and not rec["accepted_by"] and not fixing:
        _ask_violation(db.business(bid) or b, rec)
    if rebuild:
        out["change"] = rebuild["seq"]
        out["note"] = WORDS["setup_unsupported" if rec["violation"] and not rec["accepted_by"] else
                            "setup_rebuilt"].format(seq=rebuild["seq"])
        _start_setup_rebuild(bid, rebuild, base["route"], row["id"])
    return out


REBUILD_STAGES = ("collect", "assemble", "fit", "execute")


def robot_set_lines(b: dict, body: Any, *, run_id: str | None, by: str = "robot") -> dict:
    body = dict(body) if isinstance(body, dict) else {}
    errs = [WORDS["unknown_field"].format(k=k, keys="line_items, why") for k in body if k not in ("line_items", "why")]
    cur = current(b["id"])
    if not cur:
        errs.append(LINES_WORDS["none"])
    if errs:
        raise Invalid(errs)
    return robot_set(b, {"route": cur["route"], "line_items": body.get("line_items"), "why": body.get("why")},
                     run_id=run_id, by=by, lines_only=True)


def lines_check_view(raw: Any) -> dict:
    try:
        sec, rep = LI.clean(raw)
        fp = LI.fingerprint(sec) if sec else ""
        return {"ok": bool(sec) and not rep["errors"], "report": rep, "fingerprint": fp, "rule_id": fp,
                "formula": LI.formula_text(sec) if sec else "", "support": LI.support(sec),
                "summary": LI.summary(sec), "lines": LI.lines(sec, rep) if sec else []}
    except Exception as e:
        return {"ok": False, "report": {"status": "", "missing": [], "errors": [f"line_items: {type(e).__name__}"]},
                "fingerprint": "", "rule_id": "", "formula": "", "support": {"level": "", "why": ""}, "summary": "",
                "lines": []}


def _file_setup_rebuild(b: dict, cur: dict, row: dict) -> tuple[dict | None, str]:
    from . import business_change, prompts
    act = business_change.active(b["id"])
    if act:
        return None, WORDS["setup_busy"].format(seq=act["seq"], status=business_change.STATUS_WORDS.get(
            act["status"], act["status"]).lower())
    old = resolve(cur["route"])
    summary = WORDS["setup_summary"].format(stage=prompts.STAGE_TITLES.get(b.get("stage"), b.get("stage")),
                                            old=title_of(old) if old else cur["route"], new=title_of(row),
                                            route=row["id"])
    try:
        c = business_change.request(b, {"summary": _clip(summary, business_change.SUMMARY_MAX), "kind": "instrument"},
                                    business_change.ROBOT, internal=True, start=False)
    except business_change.Busy as e:
        return None, WORDS["setup_busy"].format(seq=e.change["seq"], status=business_change.STATUS_WORDS.get(
            e.change["status"], e.change["status"]).lower())
    except business_change.Invalid as e:
        raise Invalid(e.errors) from None
    return c, ""


ASK_MARKS = ("no instrument is recorded for this business", "RECORD THE INSTRUMENT")


def _asked(run: dict | None) -> bool:
    if not run:
        return False
    if (db.jload(run.get("meta"), {}) or {}).get("backfill") == "instrument":
        return True
    p = run.get("prompt") or ""
    return any(m in p for m in ASK_MARKS)


def _raced_first(bid: str, cur: dict | None, row: dict | None, run_id: str | None) -> bool:
    try:
        if not (cur and row and run_id) or cur.get("source") != "robot" or cur.get("change_id") \
                or cur.get("run_id") in (None, "", run_id):
            return False
        if db.q1("SELECT 1 FROM instrument_versions WHERE business_id=? AND id<? LIMIT 1", (bid, cur["id"])):
            return False
        mine = db.q1("SELECT created_at, prompt, meta FROM runs WHERE id=?", (run_id,))
        return bool(mine) and _asked(mine) and float(mine["created_at"] or 0) < float(cur.get("created_at") or 0)
    except Exception:
        return False


def _close_backfill_questions(bid: str) -> None:
    try:
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND list='question' AND "
             "status='open' AND run_id IN (SELECT id FROM runs WHERE business_id=? AND role='instrument')",
             (db.now(), bid, bid))
    except Exception:
        pass


def _start_setup_rebuild(bid: str, c: dict, old_route: str | None, new_route: str) -> None:
    """Start the setup rebuild `c` (_file_setup_rebuild) once the version it carries is recorded — or record why it waits (an unsupported route: the member's answer, violation_wait)."""
    from . import business_change
    _note_change(bid, c, old_route, new_route)
    business_change.try_start(business_change.get(c["id"]))


def _robot_label() -> str:
    from . import business_change
    return business_change.ROBOT


def violation_wait(c: dict) -> bool:
    try:
        if c.get("kind") != "instrument":
            return False
        v = db.q1("SELECT violation, accepted_by FROM instrument_versions WHERE business_id=? AND change_id=? "
                  "ORDER BY id DESC LIMIT 1", (c["business_id"], c["id"]))
        if not v or not v.get("violation") or v.get("accepted_by"):
            return False
        fix = ((db.business(c["business_id"]) or {}).get("meta") or {}).get("instrument_fix") or {}
        return not (isinstance(fix, dict) and fix.get("change_id") == c["id"])
    except Exception:
        return False


def _carrying_rebuild(rec: dict | None) -> dict | None:
    """The robot's setup rebuild (_file_setup_rebuild: kind instrument, by the robot) still on its way that carries the version `rec` — None otherwise."""
    try:
        from . import business_change
        c = business_change.get(rec["change_id"]) if rec and rec.get("change_id") else None
        return c if c and c.get("kind") == "instrument" and c.get("by") == business_change.ROBOT and \
            c.get("status") in business_change.ACTIVE else None
    except Exception:
        return None


def violation_question(bid: str, rec: dict | None) -> dict | None:
    if not rec:
        return None
    try:
        for t in db.q("SELECT * FROM tasks WHERE business_id=? AND category=? AND status='open' AND list='question' "
                      "ORDER BY id DESC", (bid, CATEGORY)):
            ref = str(t["ref"] or "")
            if not ref.startswith(VIOLATION_REF):
                continue
            if ref == f"{VIOLATION_REF}{rec['id']}":
                return t
            try:
                old = db.q1("SELECT route FROM instrument_versions WHERE id=?", (int(ref.split(":", 1)[1]),))
            except (IndexError, ValueError):
                continue
            if old and old.get("route") == rec["route"]:
                return t
    except Exception:
        return None
    return None


def _ask_violation(b: dict, rec: dict) -> int | None:
    from . import orchestrator
    if violation_question(b["id"], rec):
        return None
    g = grammar()
    row = g.resolve(rec["route"])[0]
    sup = g.support_of(row, rec.get("observations"), rec.get("h_days"), rec.get("exit_policy"))
    note = sup["note"] or LEVEL_WORDS["unsupported"]
    rebuild = _carrying_rebuild(rec)
    was = _resupported_from(b, rec)
    who = "now" if was else "robot" if rec.get("source") == "robot" else "other"
    words = dict(title=title_of(row), route=rec["route"], seq=rec.get("seq"), note=note,
                 was=LEVEL_WORDS.get(was, was), fix=FIX_OPTION, keep=KEEP_OPTION, pause=PAUSE_OPTION)
    keep = (WORDS["violation_keep_rebuild"].format(seq=rebuild["seq"]) if rebuild else WORDS["violation_keep_plain"])
    body = "\n\n".join([WORDS[f"violation_body_{who}"].format(**words), WORDS["violation_stopped"],
                        WORDS["violation_fix"].format(**words), WORDS["violation_keep"].format(keep_what=keep, **words),
                        WORDS["violation_pause"].format(**words)])
    tid = orchestrator.ask(b["id"], _clip(WORDS[f"violation_title_{who}"].format(**words), 200), body,
                           [FIX_OPTION, KEEP_OPTION, PAUSE_OPTION],
                           [{"label": WORDS_UI["title"], "url": f"#/b/{b['id']}/instrument"}],
                           category=CATEGORY, ref=f"{VIOLATION_REF}{rec['id']}")
    db.merge_meta(b["id"], instrument_violation_asked=rec["id"])
    _stop_for(db.business(b["id"]) or b, rec, tid)
    events.state(b["id"], "instrument")
    return tid


VIOLATION_REF = "instrument:"
FIX_OPTION = "Choose a supported instrument"
KEEP_OPTION = "Keep it — no HyperC model supports it yet"
PAUSE_OPTION = "Pause the business"
FIX_OPTIONS_BEFORE = ("Let the robot choose a supported instrument (recommended)",
                      "Let the robot choose a supported instrument")
KEEP_OPTIONS_BEFORE = ("Keep this instrument as it is",)
STOP_STATUSES = ("running", "waiting_data")


def _option_key(t: Any) -> str:
    return re.sub(r"[\s.!]+$", "", re.sub(r"\s+", " ", str(t or "").strip())).casefold()


def _resupported_from(b: dict, rec: dict) -> str:
    note = ((db.business(b["id"]) or b).get("meta") or {}).get("instrument_resupport") or {}
    if isinstance(note, dict) and note.get("version") == rec.get("id") and note.get("now") == "unsupported":
        return str(note.get("was") or "")
    return ""


def stop_due(b: dict, cur: dict | None = None) -> bool:
    try:
        cur = current(b["id"]) if cur is None else cur
        if not cur or cur.get("accepted_by"):
            return False
        lvl = support_now(cur)
        if (lvl or ("unsupported" if cur.get("violation") else "")) != "unsupported":
            return False
        return not fix_of(b)
    except Exception:
        return False


def _stop_brief(b: dict) -> bool:
    """stop_due from the business row alone (its brief and meta — no query): the summary, the sidebar and the fit hold read it for every business."""
    cur = brief_of(b)
    if not cur or cur.get("accepted"):
        return False
    lvl = support_now(cur)
    if (lvl or ("unsupported" if cur.get("violation") else "")) != "unsupported":
        return False
    return not isinstance((b.get("meta") or {}).get("instrument_fix"), dict)


def stopped_now(b: dict) -> bool:
    st = (b.get("meta") or {}).get("instrument_stop")
    return b.get("status") == "needs_user" and isinstance(st, dict) and bool(st.get("stopped"))


def support_now(rec: dict | None) -> str:
    try:
        if not rec or not rec.get("route"):
            return ""
        g = grammar()
        row = g.resolve(rec["route"])[0]
        if not row:
            return ""
        h = rec.get("h_days")
        pol = rec.get("exit_policy") or ({"update": rec["exit_update"]} if rec.get("exit_update") else None)
        return g.support_of(row, None, float(h) if h is not None else None, pol)["level"]
    except Exception:
        return ""


def resupport(b: dict, cur: dict | None = None) -> str:
    try:
        bid = b["id"]
        cur = current(bid) if cur is None else cur
        lvl = support_now(cur)
        if not cur or not lvl or lvl == cur.get("support"):
            return ""
        viol = "unsupported" if lvl == "unsupported" else ""
        db.update("instrument_versions", "id", cur["id"], {"support": lvl, "violation": viol})
        db.merge_meta(bid, instrument_resupport={"version": cur["id"], "was": cur.get("support") or "", "now": lvl,
                                                 "at": time.time()})
        now = current(bid)
        if now:
            _brief(now)
        how = "down" if viol and not cur.get("violation") else "up" if cur.get("violation") and not viol else "level"
        events.emit("supervisor", WORDS["resupported_down" if how == "down" else "resupported"].format(
            short=cur["shortname"], level=LEVEL_WORDS.get(lvl, lvl), was=LEVEL_WORDS.get(cur.get("support"),
                                                                                       cur.get("support") or "?")),
            business_id=bid)
        if how == "up":
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND category=? AND "
                 "status='open' AND ref LIKE ?", (db.now(), bid, CATEGORY, f"{VIOLATION_REF}%"))
            events.state(bid, "tasks")
            _release_stop(db.business(bid) or b, WORDS["supported_steer"].format(short=cur["shortname"]),
                          caller.MEMBER)
        _write_files(db.business(bid) or b)
        events.state(bid, "instrument")
        return how
    except Exception as e:
        events.emit("error", f"the instrument's support could not be re-read: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return ""


def _stop_for(b: dict, rec: dict, tid: int) -> bool:
    try:
        from . import codex_runner, orchestrator, runtimes
        bid = b["id"]
        b = db.business(bid) or b
        st = (b.get("meta") or {}).get("instrument_stop")
        st = st if isinstance(st, dict) else {}
        if b["status"] == "needs_user" and st.get("stopped") and st.get("version") == rec["id"]:
            db.merge_meta(bid, instrument_stop={**st, "task": tid})
            return False
        if b.get("started") and b["status"] == "needs_user":
            db.merge_meta(bid, instrument_stop={"version": rec["id"], "task": tid, "at": time.time(), "stopped": True})
            events.emit("supervisor", WORDS["stopped_event"].format(short=rec["shortname"], q=tid), business_id=bid)
            return True
        if not b.get("started") or b["status"] not in STOP_STATUSES:
            return False
        for r in orchestrator.active_runs(bid, ("main",)):
            if (r.get("runtime") or "") not in runtimes.SENIOR:
                codex_runner.stop(r["id"], WORDS["stop_run"])
        orchestrator.set_status(bid, "needs_user", WORDS["stop_reason"].format(short=rec["shortname"]))
        db.merge_meta(bid, instrument_stop={"version": rec["id"], "task": tid, "at": time.time(), "stopped": True})
        db.notify(bid, "warn", WORDS["stop_notice"].format(name=b["name"], short=rec["shortname"]), task_id=tid)
        events.emit("supervisor", WORDS["stopped_event"].format(short=rec["shortname"], q=tid), business_id=bid)
        return True
    except Exception as e:
        events.emit("error", f"stopping the robot for the unsupported instrument failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return False


def _release_stop(b: dict, steer: str, who: str, *, change: dict | None = None) -> str:
    try:
        from . import business_change, orchestrator
        bid = b["id"]
        b = db.business(bid) or b
        st = (b.get("meta") or {}).get("instrument_stop")
        if not isinstance(st, dict) or not st.get("stopped"):
            return ""
        db.merge_meta(bid, instrument_stop={**st, "stopped": False, "released_at": time.time()})
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND category=? AND status='open' "
             "AND ref LIKE ?", (db.now(), bid, CATEGORY, f"{VIOLATION_REF}%"))
        if b["status"] != "needs_user" or orchestrator.waited_question(bid):
            return ""
        if change and change.get("status") == "waiting":
            orchestrator.set_status(bid, "running")
            if business_change.try_start(business_change.get(change["id"])):
                return "change"
        orchestrator.resume(bid, steer, who=who)
        return "resumed"
    except Exception as e:
        events.emit("error", f"resuming after the instrument decision failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return ""


def _stop_moot(bid: str) -> None:
    """store: a version that is not unsupported replaced the one the robot was stopped for — the stop ends."""
    try:
        b = db.business(bid)
        st = ((b or {}).get("meta") or {}).get("instrument_stop")
        if b and isinstance(st, dict) and st.get("stopped") and not stop_due(b):
            cur = current(bid) or {}
            _release_stop(b, WORDS["replaced_steer"].format(short=cur.get("shortname") or "?"), caller.MEMBER,
                          change=_carrying_change(bid))
    except Exception:
        pass


def holds_answer(b: dict | None, task: dict) -> bool:
    try:
        if not b or b.get("status") != "needs_user":
            return False
        if task.get("category") == CATEGORY and str(task.get("ref") or "").startswith(VIOLATION_REF):
            return False
        st = (b.get("meta") or {}).get("instrument_stop")
        if not isinstance(st, dict) or not st.get("stopped"):
            return False
        cur = current(b["id"])
        if not cur or st.get("version") != cur["id"] or not stop_due(b, cur):
            return False
        return bool(violation_question(b["id"], cur))
    except Exception:
        return False


def tick(b: dict) -> None:
    try:
        bid = b["id"]
        cur = current(bid)
        if not cur:
            return
        if held_of(b) and _apply_held(b):
            b, cur = db.business(bid) or b, current(bid)
            if not cur:
                return
        if resupport(b, cur):
            b, cur = db.business(bid) or b, current(bid)
        if cur and stop_due(b, cur):
            q = violation_question(bid, cur)
            if not q:
                if (b.get("meta") or {}).get("instrument_violation_asked") != cur["id"]:
                    _ask_violation(b, cur)
            else:
                st = (b.get("meta") or {}).get("instrument_stop") or {}
                if not (isinstance(st, dict) and st.get("task") == q["id"]):
                    _stop_for(b, cur, q["id"])
        if cur:
            ask_gap(db.business(bid) or b, cur)
            _reask_conflict(db.business(bid) or b)
            _conform_exit(db.business(bid) or b)
        _lines_tick(db.business(bid) or b, current(bid))
    except Exception as e:
        events.emit("error", f"the instrument's state check failed: {type(e).__name__}: {e}", business_id=b.get("id"))



def _close_questions(bid: str, why: str, *, lines: bool = False) -> None:
    """The instrument's open questions are moot (another instrument was committed, recorded or put back)."""
    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND category=? AND status='open'"
         + ("" if lines else " AND COALESCE(ref,'') NOT LIKE ?"),
         (db.now(), bid, CATEGORY) if lines else (db.now(), bid, CATEGORY, f"{LINES_REF}%"))


def _violation_option(answer: Any) -> str:
    said = _option_key(answer)
    for opt, alts in ((FIX_OPTION, FIX_OPTIONS_BEFORE), (KEEP_OPTION, KEEP_OPTIONS_BEFORE), (PAUSE_OPTION, ())):
        if said in {_option_key(x) for x in (opt, *alts)}:
            return opt
    return ""


def _answer_hook(task: dict, answer: str) -> bool:
    if task.get("category") != CATEGORY or not task.get("business_id"):
        return False
    if str(task.get("ref") or "").startswith(("regroup:", "regroup-accept:")):
        from . import regroup
        return regroup.on_answer(task, answer)
    if str(task.get("ref") or "").startswith(DISCREPANCY_REF):
        return _discrepancy_answer(task, answer)
    if str(task.get("ref") or "").startswith(LINES_REF):
        return _lines_answer(task, answer)
    b = db.business(task["business_id"])
    if not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"the instrument question is the member's — {who}'s answer is not acted on",
                    business_id=b["id"])
        return True
    try:
        vid = int(str(task.get("ref") or "").split(":", 1)[1])
    except (IndexError, ValueError):
        return True
    rec = _row(db.q1("SELECT * FROM instrument_versions WHERE id=?", (vid,)))
    cur = current(b["id"])
    if rec and cur and cur["id"] != rec["id"] and cur["route"] == rec["route"] and cur["violation"] \
            and not cur["accepted_by"]:
        vid, rec = cur["id"], cur
    if not rec or not cur or cur["id"] != rec["id"]:
        return True
    option = _violation_option(answer)
    if not option:
        options = [FIX_OPTION, KEEP_OPTION, PAUSE_OPTION]
        dec = read_typed(b, task, answer, options)
        if dec and dec[0] == "option":
            option = dec[1]
            db.notify(b["id"], "info", WORDS["typed_read"].format(name=b["name"], said=_clip(answer, 300),
                                                                  option=option))
            events.emit("supervisor", f"the member's typed answer to the instrument question was read as “{option}”: "
                                      f"{_clip(answer, 300)}", business_id=b["id"])
        else:
            asked = _typed_proposal(b, task, answer, cur, dec[1]) if dec and dec[0] == "propose" else None
            why = (dec[1] if dec and dec[0] == "ask" else asked if isinstance(asked, str) else "")
            if isinstance(asked, dict):
                db.notify(b["id"], "info", FOLLOW_WORDS["typed_proposed"].format(name=b["name"], q=asked["question"]))
            else:
                db.notify(b["id"], "info", WORDS["typed_answer"].format(name=b["name"], fix=FIX_OPTION,
                                                                        keep=KEEP_OPTION, pause=PAUSE_OPTION)
                          + (f" ({_clip(why, 300)})" if why else ""))
            _ask_violation(db.business(b["id"]) or b, rec)
            events.state(b["id"], "instrument")
            return True
    fix = fix_of(b)
    if option == PAUSE_OPTION:
        from . import orchestrator
        orchestrator.pause(b["id"], who=who)
        st = (db.business(b["id"]) or b).get("meta", {}).get("instrument_stop")
        if isinstance(st, dict):
            db.merge_meta(b["id"], instrument_stop={**st, "stopped": False})
        _ask_violation(db.business(b["id"]) or b, rec)
        db.notify(b["id"], "info", WORDS["paused_violation"].format(name=b["name"]))
        events.state(b["id"], "instrument")
        return True
    if option == KEEP_OPTION:
        if fix:
            from . import business_change
            c = business_change.get(fix["change_id"]) if fix.get("change_id") else None
            if c and c.get("status") in business_change.ACTIVE:
                try:
                    business_change.cancel(c, who)
                except LookupError:
                    pass
            db.merge_meta(b["id"], instrument_fix=None)
            now = current(b["id"])
            if now and now["violation"]:
                vid, rec = now["id"], now
        db.update("instrument_versions", "id", vid, {"accepted_by": who})
        now = current(b["id"])
        if now and now["id"] == vid:
            _brief(now)
        kept = _carrying_rebuild(now) if now and now["id"] == vid else None
        if kept and kept["status"] == "waiting":
            from . import business_change
            business_change.try_start(kept)
            kept = business_change.get(kept["id"]) or kept
        db.notify(b["id"], "info", f"“{b['name']}”: the instrument {rec['shortname']} is kept as it is"
                  + (f" — business change #{kept['seq']} rebuilds the market for it from Discover (fits and menu "
                     "cycles under way finish first)." if kept else "."))
        _release_stop(db.business(b["id"]) or b, WORDS["kept_steer"].format(short=rec["shortname"]), who,
                      change=kept)
        _write_files(db.business(b["id"]) or b)
        events.state(b["id"], "instrument")
        return True
    if fix and fix.get("change_id"):
        seq = _fix_seq(b)
        db.notify(b["id"], "info", WORDS["fix_already"].format(name=b["name"], seq=seq if seq is not None else "?"))
        _release_stop(db.business(b["id"]) or b, WORDS["fix_steer"].format(seq=seq if seq is not None else "?"), who)
        events.state(b["id"], "instrument")
        return True
    _file_fix(b, rec, vid, who)
    nb = db.business(b["id"]) or b
    fix = fix_of(nb) or {}
    from . import business_change
    c = business_change.get(fix["change_id"]) if fix.get("change_id") else None
    _release_stop(nb, WORDS["fix_steer"].format(seq=(c or {}).get("seq", "?")) if c else WORDS["fix_later_steer"],
                  who, change=c)
    return True



_POLITE = re.compile(r"^(?:(?:yes|ok|okay|please|sure)\s+)+|(?:\s+(?:please|thanks|thank you))+$")


def _words(t: Any) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", str(t or "").casefold()).split())


def named_option(answer: Any, options: list[str]) -> str:
    if "?" in str(answer or ""):
        return ""
    said = _POLITE.sub("", _words(answer)).strip()
    if not said:
        return ""
    hits = []
    firsts = [(_words(o).split() or [""])[0] for o in options]
    for o, first in zip(options, firsts):
        keys = {_words(o), _words(o.split(" — ")[0]), _words(o.split(" (")[0])}
        if firsts.count(first) == 1 and first not in ("the", "a", "i", "let"):
            keys.add(first)
        if said in keys:
            hits.append(o)
    return hits[0] if len(hits) == 1 else ""


ANSWER_SYSTEM = """You read the member's TYPED answer to one of the app's questions about their business's INSTRUMENT
on HyperC Business Builder: the one executable policy the business trades by — one ROUTE F.B.S of HyperC's P34
instrument grammar (a policy family F, a buy arrangement B, a sell arrangement S) with its bound deployment terms.
The question offered fixed options; the member typed words instead. Decide what the answer says and call exactly
one tool:
- choose_option(option): the answer clearly chooses one of the question's options — give that option's text
  exactly as listed. Only when it is unmistakable: never a guess, never an option the answer argues against.
- propose_instrument(route, params, why): the answer asks for ANOTHER instrument or other terms that the app can
  record — a route by its literal ids F.B.S (or its instrument_shortname) from the grammar, and the deployment terms
  the answer fixes (never q: P34 decides the quantity). The member is then asked to approve exactly that instrument,
  quoting their words — so propose only what the answer itself asks for; prefer the simplest route that expresses it
  (production support before testing, the fewest operations, a posted or spot sale before a limit, auction,
  negotiated or price-discovery mechanism). The recorded exit policy (how the sale is priced and executed:
  instrument.exit_policy, its lines in exit_policy_lines) goes with the proposed route when that route can carry it;
  give exit_policy only when the answer asks for another one (the recorded one's form, its ids).
- ask_again(why): the answer decides nothing (a question, a doubt, "later", something unrelated, both options at
  once) — say in one short sentence what is still open.
Plain English, no hype. Never invent facts the context lacks."""

OPTION_SYSTEM = """You read the member's TYPED answer to one of the app's questions on HyperC Business Builder about
{about}. The question offered fixed options; the member typed words instead. Decide what the answer says and call
exactly one tool:
- choose_option(option): the answer clearly chooses one of the question's options — give that option's text
  exactly as listed. Only when it is unmistakable: never a guess, never an option the answer argues against.
- ask_again(why): the answer decides nothing (a question, a doubt, "later", something unrelated, two options at
  once, something none of the options does) — say in one short sentence what is still open.
Plain English, no hype. Never invent facts the context lacks."""

_ANSWER_TOOLS = None


def _answer_tools() -> list[dict]:
    global _ANSWER_TOOLS
    if _ANSWER_TOOLS is None:
        from . import llm
        _ANSWER_TOOLS = [
            llm.tool("choose_option", "The answer clearly chooses this option of the question.", {
                "option": {"type": "string", "description": "the option's text exactly as listed"}},
                required=["option"]),
            llm.tool("propose_instrument", "The answer asks for another instrument or other terms: propose it.", {
                "route": {"type": "string", "description": "F.B.S by literal ids, or its instrument_shortname"},
                "params": {"type": "object", "description": "the deployment terms the answer fixes (never q)"},
                "why": {"type": "string", "description": "one or two sentences: what the member asked, in their words"},
                "exit_policy": {"type": "object", "description": (
                    "only when the answer asks for another exit policy than the recorded one: {profile, reference, "
                    "update, execution, settings} as the recorded one is written; left out, the recorded policy "
                    "goes with the proposed route when that route can carry it")}},
                required=["route", "why"]),
            llm.tool("ask_again", "The answer decides nothing: ask the question again.", {
                "why": {"type": "string", "description": "one short sentence: what is still open"}},
                required=["why"])]
    return _ANSWER_TOOLS


def _decide(b: dict, task: dict, answer: str, options: list[str], about: str = "") -> tuple[str, Any] | None:
    try:
        from . import answer_router, exit_policy, llm
        if answer_router.mode() != "model":
            return None
        question = {"title": task.get("title") or "", "body": _clip(task.get("body"), 3000), "options": options}
        if about:
            system = OPTION_SYSTEM.format(about=about)
            tools = [t for t in _answer_tools() if t["function"]["name"] != "propose_instrument"]
            user = json.dumps({"question": question, "answer": _clip(answer, 2000),
                               "business": {"name": b.get("name"), "stage": b.get("stage")}},
                              ensure_ascii=False, default=str)
        else:
            cur = current(b["id"]) or {}
            g = grammar()
            row = g.resolve(cur.get("route"))[0] if cur.get("route") else None
            fams = [{"family": f["id"], "title": f["title"],
                     "support": ((g.support.get("families") or {}).get(f["id"]) or {}).get("level") or "unsupported"}
                    for f in g.families]
            system, tools = ANSWER_SYSTEM, _answer_tools()
            pol = cur.get("exit_policy") or None
            user = json.dumps({
                "question": question,
                "answer": _clip(answer, 2000),
                "business": {"name": b.get("name"), "stage": b.get("stage")},
                "instrument": ({"route": cur.get("route"), "shortname": cur.get("shortname"), "title": title_of(row),
                                "params": cur.get("params") or {}, "support": support_now(cur) or cur.get("support"),
                                "unbound": unbound_terms(cur.get("family") or "", cur.get("params")),
                                **({"exit_policy": pol, "exit_policy_lines": exit_policy.describe(pol)}
                                   if pol else {})}
                               if cur else None),
                "families": fams}, ensure_ascii=False, default=str)
        name, args = llm.pick_action(system, user, tools, source="instrument", business_id=b["id"],
                                     max_tokens=700, tries=2, timeout=60)
        args = args if isinstance(args, dict) else {}
        llm.log_decision(b["id"], "typed answer" if about else "instrument answer", name,
                         {"answer": _clip(answer, 200), **args})
        if name == "choose_option":
            opt = next((o for o in options if _option_key(o) == _option_key(args.get("option"))), "")
            return ("option", opt) if opt else None
        if name == "propose_instrument" and not about and str(args.get("route") or "").strip():
            return ("propose", {"route": str(args["route"]).strip(),
                                "params": args.get("params") if isinstance(args.get("params"), dict) else {},
                                "why": _clip(str(args.get("why") or ""), WHY_MAX),
                                **({"exit_policy": args["exit_policy"]}
                                   if isinstance(args.get("exit_policy"), dict) else {})})
        if name == "ask_again":
            return ("ask", _clip(str(args.get("why") or ""), 300))
        return None
    except Exception as e:
        what = f"question #{task.get('id')}" if about else "the instrument question"
        events.emit("supervisor", f"the member's typed answer to {what} is asked again — the app's model could not "
                                  f"read it ({type(e).__name__})", business_id=b.get("id"))
        return None


def read_typed(b: dict, task: dict, answer: str, options: list[str], *, about: str = "") -> tuple[str, Any] | None:
    opt = named_option(answer, options)
    if opt:
        return ("option", opt)
    return _decide(b, task, answer, options, about)


def _proposal_cfg(cur: dict, doc: dict) -> tuple[dict | None, str]:
    from . import exit_policy
    g = grammar()
    prow = g.resolve(doc.get("route"))[0]
    same = bool(prow and prow["id"] == cur["route"])
    pol = cur.get("exit_policy") or {}
    if isinstance(doc.get("exit_policy"), dict):
        pol = doc["exit_policy"]
    elif pol and not same and (not prow or exit_policy.fits(g.family(prow["family"]),
                                                            g.sells[g.si[prow["sell_bundle"]]], pol)):
        pol = {}
    body = {"route": doc.get("route"),
            "params": {**((cur.get("params") or {}) if same else {}),
                       **(doc["params"] if isinstance(doc.get("params"), dict) else {})},
            "observations": {**((cur.get("observations") or {}) if same else {}),
                             **(doc["observations"] if isinstance(doc.get("observations"), dict) else {})},
            "paragraph": doc.get("paragraph") or cur.get("paragraph") or "", "preset": "",
            "comment": cur.get("comment") or "",
            **({"exit_policy": pol} if pol else {}),
            **({"line_items": lp} if (lp := doc["line_items"] if isinstance(doc.get("line_items"), dict)
                                      and doc["line_items"] else _lines_plain(cur.get("line_items"))) else {})}
    cfg, errs = clean(body)
    if not errs and not (PARAGRAPH_MIN <= len(cfg.get("paragraph") or "") <= TEXT_MAX):
        errs.append(WORDS["paragraph"].format(lo=PARAGRAPH_MIN, hi=TEXT_MAX))
    if not errs and prow and prow["base"] == "short.cover" and cur.get("base") != "short.cover" \
            and _built_long(db.business(cur.get("business_id") or "")):
        errs.append(FOLLOW_WORDS["as_built_short"])
    if not errs and prow:
        sup = g.support_of(prow, cfg.get("observations"), (cfg.get("params") or {}).get("H_days"),
                           cfg.get("exit_policy"))
        if sup["level"] == "unsupported":
            errs.append(FOLLOW_WORDS["as_built_unsupported"].format(note=sup["note"]))
    if not errs and difference(_of_row(cur), cfg) == "nothing":
        errs.append(WORDS["nothing"])
    return (None, "; ".join(errs[:4])) if errs else (cfg, "")


def _typed_proposal(b: dict, task: dict, answer: str, cur: dict, doc: dict) -> dict | str:
    cfg, why = _proposal_cfg(cur, doc)
    if not cfg:
        return FOLLOW_WORDS["typed_invalid"].format(why=_clip(why, 300))
    what = FOLLOW_WORDS["typed_what"].format(q=task.get("id"), title=_clip(task.get("title"), 160),
                                             said=_clip(answer, 900), why=_clip(doc.get("why"), 400))
    try:
        out = raise_discrepancy(b, what=_clip(what, WHAT_MAX), about="terms" if cfg["route"] == cur["route"] else "route",
                                by=FROM_ANSWER, source="member", kind="proposal",
                                proposal={**cfg, "why": _clip(doc.get("why") or answer, WHY_MAX)})
    except Invalid as e:
        return "; ".join(e.errors[:3])
    if out.get("status") != "asked":
        return out.get("note") or ""
    return out


FROM_ANSWER = "your answer"


def _file_fix(b: dict, rec: dict | None, vid: Any, who: str) -> bool:
    from . import business_change
    if not rec:
        return False
    g = grammar()
    row = g.resolve(rec["route"])[0]
    sup = g.support_of(row, rec.get("observations"), rec.get("h_days"), rec.get("exit_policy"))
    summary = WORDS["fix_summary"].format(name=title_of(row), route=rec["route"], note=sup["note"] or "not supported")
    filed = False
    robots = _carrying_rebuild(rec)
    if robots and robots["status"] == "waiting":
        try:
            business_change.cancel(robots, who, only_if="waiting")
        except LookupError:
            pass
        b = db.business(b["id"]) or b
    try:
        c = business_change.request(b, {"summary": _clip(summary, business_change.SUMMARY_MAX), "kind": "instrument"},
                                     who, internal=True)
        db.merge_meta(b["id"], instrument_fix={"change_id": c["id"], "at": time.time(), "version": vid})
        _note_change(b["id"], c, rec["route"], None)
        db.notify(b["id"], "info", f"“{b['name']}”: the robot will choose a supported instrument (business change "
                                   f"#{c['seq']}).")
        filed = True
    except business_change.Busy as e:
        linked = ((db.business(b["id"]) or b).get("meta") or {}).get("instrument_fix")
        if isinstance(linked, dict) and linked.get("change_id") == e.change["id"]:
            return False
        db.merge_meta(b["id"], instrument_fix={"change_id": None, "at": time.time(), "version": vid})
        db.notify(b["id"], "warn", f"“{b['name']}”: business change #{e.change['seq']} runs — the robot chooses a "
                                   "supported instrument once it ends.")
    events.state(b["id"], "instrument")
    return filed


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def _never_allowed_presets(g: Grammar, f: dict) -> dict:
    """A family's named presets that are never allowed as they are (marked as the presets listing marks them)."""
    na = {k: g.preset_not_allowed(k) for k in f.get("catalog_presets") or [] if g.preset_not_allowed(k)}
    return {"never_allowed_presets": na} if na else {}


MECHANISM_COMPLEXITY = {"spot": 0, "posted_fixed": 0, "firm_quote": 1, "schedule": 1, "contract_rate": 1,
                        "metered_tariff": 1, "redemption_rate": 1, "by_leg": 2, "triggered_spot": 2, "formula": 2,
                        "contingent_fee": 2, "internal_cost": 2, "limit_order": 3, "book_sweep": 3, "auction": 3,
                        "negotiated": 3, "price_discovery": 3}
SIMPLICITY_WORDS = {
    "how": ("simplest first: an exit policy last, then HyperC's support (production before testing), the fewest "
            "operations, a posted or spot purchase and sale before a quoted or contracted one, before a rule-priced or "
            "staged one, before a limit, auction, negotiated or price-discovery one, an ordinary purchase first — try "
            "the simplest applicable route first"),
    "ops": "{n} operation", "ops_n": "{n} operations",
    "sell": {0: "a posted or spot sale", 1: "a quoted or contracted sale", 2: "a rule-priced or staged sale",
             3: "a limit, auction, negotiated or price-discovery sale"},
    "family_route": "its simplest route buys and sells {how}",
    "family_how": {0: "at posted or spot prices", 1: "by quotes or contracts", 2: "by a rule, in stages or by leg",
                   3: "by a limit, an auction, a negotiation or price discovery"},
    "buy": {0: "a posted or spot purchase", 1: "a quoted or contracted purchase", 2: "a rule-priced or staged purchase",
            3: "a limit, auction, negotiated or price-discovery purchase"},
    "not_ordinary": "not an ordinary purchase",
    "policy": "under an exit policy",
}


def _ops_n(operations: Any) -> int:
    return len([o for o in str(operations or "").split(">") if o.strip()]) or 1


def _mechanism(price: Any) -> int:
    return MECHANISM_COMPLEXITY.get(str(price or ""), 2)


def _route_simplicity(g: Grammar, row: dict, level: str) -> tuple:
    fam = g.family(row["family"]) or {}
    buy = g.buys[row["B"]]
    sc, bc = _mechanism(row["sell_price"]), _mechanism(buy.get("price"))
    return (1 if fam.get("requires_exit_policy") else 0, _rank(level), _ops_n(row["operations"]), max(sc, bc),
            sc + bc, sc, bc, 0 if buy.get("ordinary_purchase") else 1, row["F"], row["B"], row["S"])


def _simplicity_words(key: tuple, level: str, *, family: bool = False) -> str:
    w = SIMPLICITY_WORDS
    parts = [LEVEL_WORDS.get(level, level), w["ops" if key[2] == 1 else "ops_n"].format(n=key[2])]
    if family:
        parts.append(w["family_route"].format(how=w["family_how"][key[3]]))
    else:
        parts += [w["buy"][key[6]] + ("" if key[7] == 0 else f" ({w['not_ordinary']})"), w["sell"][key[5]]]
    if key[0]:
        parts.append(w["policy"])
    return " · ".join(parts)


def _route_line(g: Grammar, row: dict) -> dict:
    sup = g.support_of(row)
    return {"route": row["id"], "shortname": row["shortname"], "buy": row["buy_bundle"], "sell": row["sell_bundle"],
            "support": sup["level"]}


def routes_view(*, family: str = "", base: str = "", buy: str = "", sell: str = "", preset: str = "",
                presets: bool = False, page: int = 0) -> dict:
    """What the robots and agents browse (`hcb instrument routes`): the families (no family given), a family's routes (filtered by words of the buy or sell arrangement ids), or the named presets."""
    g = grammar()
    if presets or preset:
        out = []
        for k, p in g.presets.items():
            if preset and preset not in k:
                continue
            if base and p["base"] != base:
                continue
            r = g.resolve(g.preset_routes.get(k))[0]
            if family and (not r or r["family"] != family):
                continue
            tp, to = g.preset_terms(k)
            out.append({"preset": k, "title": p["title"], "route": r["id"] if r else "",
                        "shortname": r["shortname"] if r else "", "policy": p["policy"],
                        "support": g.support_of(r, p.get("params"))["level"] if r else "unsupported",
                        "params": tp, "observations": to,
                        **({"never_allowed": g.preset_not_allowed(k)} if g.preset_not_allowed(k) else {})})
        return {"presets": out, "count": len(out)}
    if not family:
        fams = []
        for i, f in enumerate(g.families):
            if base and f["structural_choices"]["base"] != base:
                continue
            sup = (g.support.get("families") or {}).get(f["id"]) or {}
            level = sup.get("level") if sup.get("level") in LEVELS else "unsupported"
            pairs = g.family_routes(f["id"])
            easiest = min((max(_mechanism(g.sells[si]["price"]), _mechanism(g.buys[bi].get("price")))
                           for bi, si in pairs), default=2)
            key = (1 if f.get("requires_exit_policy") else 0, _rank(level),
                   _ops_n(f["structural_choices"]["operations"]), easiest, 0, i)
            fams.append({"F": i, "family": f["id"], "title": f["title"], "base": f["structural_choices"]["base"],
                         "operations": f["structural_choices"]["operations"],
                         "close_rule": f["structural_choices"]["close_rule"], "routes": len(pairs),
                         "support": sup.get("level") or "unsupported", "presets": f.get("catalog_presets") or [],
                         **_never_allowed_presets(g, f),
                         "_key": key, "simplicity": {"words": _simplicity_words(key, level, family=True)}})
        fams.sort(key=lambda x: x.pop("_key"))
        for n, x in enumerate(fams, 1):
            x["simplicity"]["rank"] = n
        return {"families": fams, "count": len(fams), "routes_total": g.route_count(),
                "order": SIMPLICITY_WORDS["how"],
                "how": "choose one family (F), then `hcb instrument routes --family <id> [--buy …] [--sell …]`"}
    f = g.family(family)
    if not f:
        raise Invalid([f"family: {family!r} is not a policy family — `hcb instrument routes` lists them"])
    fi = g.fi[family]
    rows = []
    for bi, si in g.family_routes(family):
        b, s = g.buys[bi], g.sells[si]
        if buy and buy not in b["id"]:
            continue
        if sell and sell not in s["id"]:
            continue
        row = g.row(fi, bi, si)
        line = _route_line(g, row)
        key = _route_simplicity(g, row, line["support"])
        rows.append((key, {**line, "simplicity": {"words": _simplicity_words(key, line["support"])}}))
    rows.sort(key=lambda kr: kr[0])
    rows = [line for _, line in rows]
    for n, line in enumerate(rows, 1):
        line["simplicity"]["rank"] = n
    page = max(0, int(page or 0))
    chunk = rows[page * ROUTES_PAGE:(page + 1) * ROUTES_PAGE]
    sup = (g.support.get("families") or {}).get(family) or {}
    return {"family": {"F": fi, "id": family, "title": f["title"], "policy": f["policy"],
                       "structure": f["structural_choices"], "buy_filter": f["buy_requires"],
                       "sell_filter": f["sell_requires"], "venue_rule": f["routing_rule"],
                       "terms": f["parameter_names"], "p34_decides": {k: EXPLORER_WORDS["q_p34"] for k in P34_DECIDES},
                       "support": sup.get("level") or "unsupported",
                       "support_note": sup.get("note") or "", "presets": f.get("catalog_presets") or [],
                       **_never_allowed_presets(g, f)},
            "routes": chunk, "count": len(rows), "page": page, "order": SIMPLICITY_WORDS["how"],
            "pages": (len(rows) + ROUTES_PAGE - 1) // ROUTES_PAGE}


def check_view(body: Any) -> dict:
    """`hcb instrument check`: a configuration cleaned, its shortname, support, brief and unbound terms — nothing recorded."""
    body = dict(body or {}) if isinstance(body, dict) else {}
    given_short = str(body.pop("shortname", "") or "").strip()
    werrs: list[str] = []
    why = _text(werrs, body.pop("why", None), "why", WHY_MAX)
    cfg, errs = clean(body)
    g = grammar()
    row = g.resolve(cfg.get("route"))[0] if cfg.get("route") else None
    out: dict[str, Any] = {"ok": not errs, "errors": errs, "warnings": list(werrs)}
    if not (PARAGRAPH_MIN <= len(cfg.get("paragraph") or "") <= TEXT_MAX):
        out["warnings"].append(WORDS["paragraph"].format(lo=PARAGRAPH_MIN, hi=TEXT_MAX))
    if not werrs and not (WHY_MIN <= len(why) <= WHY_MAX):
        out["warnings"].append(WORDS["why"].format(lo=WHY_MIN, hi=WHY_MAX))
    if row:
        if given_short and given_short != row["shortname"]:
            out["errors"].append(WORDS["shortname"].format(given=given_short, want=row["shortname"]))
            out["ok"] = False
        h = cfg.get("params", {}).get("H_days")
        sup = g.support_of(row, cfg.get("observations"), float(h) if h is not None else None,
                           cfg.get("exit_policy"))
        out.update({"route": row["id"], "shortname": row["shortname"], "title": title_of(row),
                    "support": sup["level"], "support_note": sup["note"], "preset": cfg.get("preset") or "",
                    "params": cfg.get("params") or {}, "observations": cfg.get("observations") or {},
                    "unbound": unbound_terms(row["family"], cfg.get("params")),
                    "brief": brief(row, cfg.get("params"), cfg.get("observations"), cfg.get("preset") or "")})
        if row["base"] == "short.cover":
            out["warnings"].append(WORDS["short_hold"])
        gap = trigger_gap(row["family"], cfg.get("params"))
        if gap:
            out["warnings"].append(FOLLOW_WORDS["trigger_gap"].format(terms=", ".join(gap), first=gap[0]))
        ev = exit_report(row, body.get("exit_policy"))
        if ev:
            out["exit_policy"] = ev
            if ev.get("binding_status") == "draft" and not ev.get("validation_errors"):
                out["warnings"].append(WORDS["exit_draft"].format(names=", ".join(ev["missing_bindings"])))
    if body.get("line_items") not in (None, "", {}):
        out["line_items"] = lines_check_view(body.get("line_items"))
        out["warnings"] += _lines_warnings(cfg.get("line_items"))
    return out


def exit_report(row: dict | None, raw: Any) -> dict | None:
    from . import exit_policy
    g = grammar()
    fam = g.family(row["family"]) if row else None
    if raw in (None, "", {}) and not (fam or {}).get("requires_exit_policy"):
        return None
    sell = g.sells[g.si[row["sell_bundle"]]] if row else None
    pol, rep = exit_policy.clean(raw, family=fam, sell=sell)
    out = exit_policy.export(pol, rep) or {"binding_status": "missing", "missing_bindings": ["exit_policy"],
                                           "validation_errors": list(rep["validation_errors"])}
    out["conflict"] = rep.get("conflict") or ""
    out["suggested"] = exit_suggested(row, pol) if out["conflict"] else None
    out["lines"] = exit_policy.describe(pol)
    return out


def define_view(term: str) -> dict:
    """`hcb instrument define`: the glossary's definitions of a term (exact first, then those that contain it)."""
    g = grammar()
    t = str(term or "").strip()
    if not t:
        raise Invalid(["term: a glossary term (an id, a filter, an operation, a value)"])
    exact = [{"term": term_, "section": sec, "definition": d} for sec, term_, d in g.glossary if term_ == t]
    near = [] if exact else [{"term": term_, "section": sec, "definition": d} for sec, term_, d in g.glossary
                             if t.lower() in term_.lower()][:30]
    return {"term": t, "exact": exact, "near": near, "glossary": GLOSSARY_SKILL}


def robot_view(b: dict, run_id: str | None = None) -> dict:
    """`hcb whoami`, `hcb instrument show`: the instrument as the robot must build it (`run_id`: the asking run — whether IT may author the instrument, `authoring`)."""
    cur = current(b["id"])
    out: dict[str, Any] = {"file": FILE, "skill": SKILL, "glossary": GLOSSARY_SKILL}
    g = grammar()
    if not cur:
        out["instrument"] = None
        out["todo"] = ("no instrument recorded: choose it with the authoring guide (`hcb instrument guide`) and `hcb "
                       "instrument set` — recording never changes the business")
    else:
        row = g.resolve(cur["route"])[0]
        out["instrument"] = {"version": cur["seq"], "route": cur["route"], "shortname": cur["shortname"],
                             "title": title_of(row), "base": cur["base"], "preset": cur.get("preset") or "",
                             "support": cur["support"], "violation": bool(cur["violation"]) and not cur["accepted_by"],
                             "chosen_by": cur["chosen_by"], "params": cur["params"],
                             "unbound": unbound_terms(cur["family"], cur["params"]) if row else [],
                             "p34_decides": {k: EXPLORER_WORDS["q_p34"] for k in P34_DECIDES},
                             "observations": cur["observations"], "paragraph": cur.get("paragraph") or "",
                             "comment": cur["comment"]}
        ev = exit_policy_view(row, cur.get("exit_policy"), stored=True) if row else None
        if ev:
            out["instrument"]["exit_policy"] = {k: x for k, x in ev.items() if k != "items"}
        lb = _lines_brief(cur.get("line_items"))
        if lb:
            out["instrument"]["line_items"] = {**lb, "lines": LI.lines(cur["line_items"]), "kit": LI.KIT_FILE,
                                               "config": LI.CONFIG_FILE}
        elif line_items_required(b):
            out["line_items_todo"] = LINES_WORDS["todo"]
        repick = variant_repick(b, cur)
        if repick:
            out["variant"] = WORDS[repick]
        gap = trigger_gap(cur["family"], cur["params"]) if row else []
        if gap:
            out["instrument"]["trigger_level_unbound"] = gap
        ctx = authoring(b, run_id)
        out["authoring"] = ctx or False
        if ctx:
            out["exit_policy_registry"] = WORDS["exit_registry"]
        fill = _details_for(b, cur, ctx, run_id)
        if fill:
            out["details_to_fill"] = fill
        out["rule"] = " ".join([FOLLOW_WORDS["agents_follow"], *state_lines(b, cur)])
        d = discrepancy_of(b)
        if d:
            out["discrepancy_with_member"] = {"question": d["task"], "by": d.get("by"), "what": d.get("what")}
            if _robot_proposal_d(d):
                out["discrepancy_with_member"]["withdraw"] = FOLLOW_WORDS["withdraw_hint"]
            elif _withdrawable_d(d):
                out["discrepancy_with_member"]["withdraw"] = FOLLOW_WORDS["dwithdraw_hint"]
        held = held_of(b)
        if held:
            out["answer_held"] = {"question": _held_words(held)["q"], "answer": _held_words(held)["option"],
                                  "until_change": held["held"].get("seq")}
            if isinstance(held.get("withdrawn"), dict):
                out["answer_held"]["withdrawn_by_robot"] = _clip(held["withdrawn"].get("why"), 300)
    cyc = cycle_of(b)
    out["capital_freeze"] = {"seconds": cyc["seconds"], "words": cyc["words"], "source": cyc["source"]}
    hold = fit_hold(b)
    if hold:
        out["fit_hold"] = hold
    p = proposal_of(b)
    if p:
        out["proposal_waiting"] = {"route": p["route"], "at": p.get("at"), "withdraw": FOLLOW_WORDS["withdraw_hint"]}
    ch = _instrument_change(b["id"]) or _pending_change(b["id"])
    if ch:
        out["rebuilding"] = {"change": ch["seq"], "status": ch["status"], "from": ch.get("entry_stage")}
        if ch["status"] == "waiting":
            out["not_rebuilt_yet"] = pending_words(b)
    fix = fix_of(b)
    if fix:
        out["fix"] = (WORDS["fix_running"].format(seq=ch["seq"]) if _fixing(b, ch if ch and ch["status"] == "running"
                                                                              else None)
                      else WORDS["fix_waiting"])
    return out


def details_to_fill(b: dict, cur: dict | None = None) -> dict | None:
    try:
        from . import exit_policy
        cur = current(b["id"]) if cur is None else cur
        if not cur:
            return None
        out: dict[str, Any] = {}
        choices: list[str] = []
        li = cur.get("line_items") or None
        if li and _lines_author(cur) in OWNERS and LI.enabled():
            rep = LI.report(li)
            if rep.get("robot_fills"):
                out["line_items"] = list(rep.get("missing_agent") or [])
                m, mode = LI.member_keys(li)
                choices.append(WORDS["lines_choices"].format(method=m, mode=mode))
        pol = cur.get("exit_policy") or None
        if pol and cur.get("chosen_by") in OWNERS:
            mb = exit_policy.missing_by_owner(pol)
            miss = [*mb["data"], *mb["agent"]]
            if miss and not mb["member"]:
                order = [f["id"] for f in exit_policy.fields()]
                out["exit_policy"] = sorted(miss, key=lambda k: order.index(k) if k in order else len(order))
                choices.append(WORDS["exit_choices"].format(profile=pol.get("profile"), update=pol.get("update"),
                                                            execution=pol.get("execution")))
        if not out:
            return None
        out["choices"] = "; ".join(choices)
        return out
    except Exception:
        return None


def _details_for(b: dict, cur: dict | None, ctx: str, run_id: str | None = None) -> dict | None:
    try:
        d = details_to_fill(b, cur)
        if not d:
            return None
        may = ctx in ("change", "discover", "correction", "variant")
        lines_ok = may or (ctx != "unknown" and not _operating(b))
        if lines_ok and run_id is not None and not _lines_run_ok(run_id):
            lines_ok = False
        exit_ok = may
        if ctx == "correction":
            c = correction_of(b) or {}
            gap = c.get("gap") if isinstance(c.get("gap"), dict) else None
            kind = "exit_policy" if c.get("auto") else (gap or {}).get("kind") if gap else None
            if kind:
                job = c.get("lines") if isinstance(c.get("lines"), dict) else None
                exit_ok = kind == "exit_policy"
                lines_ok = lines_ok and (kind == "line_items" or bool(job and not job.get("done") and
                                                                      not c.get("auto")))
        out = {k: v for k, v in d.items() if (k == "exit_policy" and exit_ok) or (k == "line_items" and lines_ok)}
        if not out:
            return None
        out["choices"] = d.get("choices") or ""
        return out
    except Exception:
        return None


def details_line(b: dict) -> str:
    try:
        cur = current(b["id"])
        d = _details_for(b, cur, authoring(b))
        if not d:
            return ""
        what, how = [], []
        if d.get("line_items"):
            what.append(WORDS["details_lines"].format(missing=", ".join(d["line_items"])))
            how.append(WORDS["details_how_lines"].format())
        if d.get("exit_policy"):
            what.append(WORDS["details_exit"].format(missing=", ".join(d["exit_policy"])))
            how.append(WORDS["details_how_exit"].format(route=cur["route"], short=cur["shortname"]))
        return WORDS["details_line"].format(what="; ".join(what), choices=d["choices"], how="; ".join(how))
    except Exception:
        return ""


def _cmd_show(ctx, body):
    from .agent_api import _b
    return robot_view(_b(ctx), ctx.get("run_id"))


def _authoring_only(ctx) -> None:
    """`hcb instrument routes | check | guide`: the authoring tools answer only while the robot may author the instrument (authoring) — with one recorded it follows it, and a discrepancy goes to the member."""
    from .agent_api import Bad
    b = ctx.get("b") if isinstance(ctx, dict) else None
    if b and not authoring(b, ctx.get("run_id")):
        raise Bad([follow_words(b)])


def _cmd_routes(ctx, body):
    from .agent_api import Bad
    _authoring_only(ctx)
    body = body or {}
    try:
        return routes_view(family=str(body.get("family") or ""), base=str(body.get("base") or ""),
                           buy=str(body.get("buy") or ""), sell=str(body.get("sell") or ""),
                           preset=str(body.get("preset") or ""), presets=bool(body.get("presets")),
                           page=int(body.get("page") or 0))
    except (Invalid, ValueError) as e:
        raise Bad(getattr(e, "errors", None) or [str(e)]) from None


def _cmd_check(ctx, body):
    _authoring_only(ctx)
    out = check_view(body)
    if isinstance(body, dict) and "comment" in body:
        out["warnings"].append(WORDS["robot_comment"])
    b = ctx.get("b") if isinstance(ctx, dict) else None
    if b and out.get("route"):
        try:
            cur = current(b["id"])
            why = _short_refusal(b, resolve(out["route"]), cur,
                                 correcting=authoring(b, ctx.get("run_id")) == "correction",
                                 variant_pick=_variant_pick(b, cur))
        except Exception:
            why = ""
        if why:
            out["errors"].append(why)
            out["ok"] = False
            if why == FOLLOW_WORDS["correction_short"]:
                _tell_correction_short(b, resolve(out["route"]))
        try:
            if not current(b["id"]) and not out.get("line_items") and line_items_required(b):
                out["errors"].append(LINES_WORDS["required"])
                out["ok"] = False
        except Exception:
            pass
    return out


def _cmd_define(ctx, body):
    from .agent_api import Bad
    try:
        return define_view((body or {}).get("term"))
    except Invalid as e:
        raise Bad(e.errors) from None


def _cmd_exit(ctx, body):
    """`hcb instrument exit`: the exit policy's registry (profiles, choices, settings with their conditions and ranges) — an authoring tool, like routes and check."""
    from . import exit_policy
    _authoring_only(ctx)
    return exit_policy.registry_view()


def _cmd_set(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    try:
        out = robot_set(b, body, run_id=ctx.get("run_id"))
    except Invalid as e:
        _emit(ctx, "error", "instrument rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"instrument {out['status']}: {out.get('title')}")
    return out


def _cmd_lines(ctx, body):
    """`hcb instrument lines`: the line items' registry — the two questions, the methods with their levels, the id kinds, the two coded forms, every choice, the column names never used to group, an example."""
    return LI.registry_view()


def _cmd_lines_check(ctx, body):
    """`hcb instrument lines check`: a section validated, its generated formula and its rule id — nothing recorded."""
    body = body if isinstance(body, dict) else {}
    return lines_check_view(body.get("line_items"))


def _cmd_lines_set(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    try:
        out = robot_set_lines(b, body, run_id=ctx.get("run_id"))
    except Invalid as e:
        _emit(ctx, "error", "line items rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"line items {out['status']}: {(out.get('line_items') or {}).get('summary') or ''}")
    return out


def _cmd_regroup_none(ctx, body):
    from . import regroup
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    body = body if isinstance(body, dict) else {}
    try:
        out = regroup.none_found(b, str(body.get("why") or ""), ctx.get("run_id"))
    except ValueError as e:
        raise Bad([str(e)]) from None
    _emit(ctx, "tool", f"no grouping with lines of several units: change #{out['change']} ended")
    return out


def _cmd_proposal_withdraw(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(FOLLOW_WORDS["withdraw_script"])
    body = body if isinstance(body, dict) else {}
    try:
        out = withdraw_proposal(b, body.get("why"), run_id=ctx.get("run_id"))
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"instrument proposal: {out['status']}"
                       + (f" (question #{out['question']})" if out.get("question") else ""))
    return out


def _cmd_discrepancy_withdraw(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(FOLLOW_WORDS["dwithdraw_script"])
    body = body if isinstance(body, dict) else {}
    try:
        out = withdraw_discrepancy(b, body.get("why"), run_id=ctx.get("run_id"))
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"instrument discrepancy: {out['status']} (question #{out['question']})")
    return out


COMMANDS = ("instrument_show", "instrument_routes", "instrument_check", "instrument_define", "instrument_set",
            "instrument_guide", "instrument_discrepancy", "instrument_exit",
            "instrument_lines", "instrument_lines_set", "instrument_lines_check", "instrument_regroup_none",
            "instrument_proposal_withdraw", "instrument_discrepancy_withdraw")


def register_agent_commands() -> None:
    from .agent_api import handler
    for name, fn in zip(COMMANDS, (_cmd_show, _cmd_routes, _cmd_check, _cmd_define, _cmd_set, _cmd_guide,
                                   _cmd_discrepancy, _cmd_exit, _cmd_lines, _cmd_lines_set, _cmd_lines_check,
                                   _cmd_regroup_none, _cmd_proposal_withdraw, _cmd_discrepancy_withdraw),
                        strict=True):
        handler(name)(fn)



TRIGGER_TERMS = ("target_fraction", "stop_fraction", "reserve_price", "limit_price")
ABOUT = ("route", "terms")
WHAT_MIN, WHAT_MAX = 40, 2000
DISCREPANCY_REF = "instrument-discrepancy:"
DISCREPANCY_QUIET_S = 3 * 86400.0
CORRECTION_MAX_AGE_S = 7 * 86400.0
STALE_RUNS_SHOWN = 4
SENIOR = "the senior review"
CHANGE_OPTION = "Change the instrument to match the business"
REBUILD_OPTION = "Rebuild the business to follow the instrument"
APPROVE_OPTION = "Change the instrument to the proposed one"
KEEP_BUILT_OPTION = "Keep the instrument as it is"
GAP_ROBOT_OPTION = "Let a robot set the level from how the business sells"
GAP_SELF_OPTION = "I will set it on the Instrument tab"
BIND_ROBOT_OPTION = "Let a robot bind the missing settings"
BIND_SELF_OPTION = "I will set them on the Instrument tab"
BIND_DATA_OPTION = "I will set the reference price on the Data tab"
BIND_LEAVE_OPTION = "Leave the exit policy a draft for now"
BIND_SELF_OPTIONS = (BIND_SELF_OPTION, BIND_DATA_OPTION, BIND_LEAVE_OPTION)
KINDS = ("mismatch", "proposal", "gap", "conflict")
PARTS = ("record", "labels", "line_item", "description", "scheme", "exit")
PART_WORDS = {"record": "the recorded instrument", "labels": "the labels", "line_item": "the decision line item",
              "description": "the business description", "scheme": "the scheme", "exit": "the exit system"}
PART_NOTES = {"labels": " (how the history's outcomes were reconstructed — what P34 learns from)",
              "exit": " (how the business sells: exit/plan.json, exit/repricer.py)"}
PART_RULE_WORDS = {"labels": "the labels' rule", "line_item": "the decision line item's rule",
                   "description": "the business description's rule", "scheme": "the scheme's rule",
                   "exit": "the exit system's rule"}
_PART_RES = tuple((p, re.compile(rx)) for p, rx in (
    ("exit", r"(?<![\w.-])exit/[\w./-]+(?::\d+(?:[-–]\d+)?)?"),
    ("labels", r"(?:research/)?LABELS\.md(?::\d+)?|(?<![\w.-])collectors/[\w./-]+(?::\d+)?|"
               r"(?<![\w.-])data/(?:raw/)?sales[\w./-]*(?::\d+)?|\b[Ss]ales tape\b"),
    ("line_item", r"(?:research/)?(?:decision_)?line_item\.md(?::\d+)?"),
    ("description", r"business_description\.md(?::\d+)?|(?:research/)?P34_DESCRIPTION\.md(?::\d+)?"),
    ("scheme", r"(?:research/)?SCHEME\.md(?::\d+)?|(?:research/)?scheme\.json(?::\d+)?"),
    ("record", r"(?:research/)?INSTRUMENT\.md(?::\d+)?")))
_RECORD_WORDS = r"(?:the\s+)?(?:recorded\s+|research/)?(?:record|instrument|INSTRUMENT|route|paragraph)"
_CONFLICT_SAID = re.compile(
    r"\bconflicting\b|\b(?:they|these|those|the\s+(?:two|three|four|files|parts|artefacts|artifacts|components))"
    r"\s+conflict\b|"
    r"\bcontradict(?:s|ing)?\s+(?:each other|one another)\b|\bcontradictory\b|"
    r"\bincompatible\b(?!\s+with\s+" + _RECORD_WORDS + r")|"
    r"\bdisagree\w*\s+(?:with\s+)?(?:each other|one another)\b|"
    r"\bdo(?:es)?\s+not\s+agree\b(?!\s+with\s+" + _RECORD_WORDS + r")|"
    r"\bno single\b|\bnot consistently\b|\bimplements? different\b|"
    r"\bbefore\s+(?:a\s+|one\s+|any\s+)?(?:precise\s+|single\s+|defensible\s+|consistent\s+)?correct(?:ed)?\s+"
    r"(?:instrument|route)\b|"
    r"\binconsistent\b(?!\s+with\s+" + _RECORD_WORDS + r")", re.I)
PART_FILES_MAX, PART_RULE_MAX = 4, 300
CONFLICT_ALTS_MAX = 2
ALT_ORDER = ("labels", "exit", "line_item", "description", "scheme")
FOLLOW_RECORD_OPTION = "Make every part follow the recorded instrument"
FOLLOW_PART_OPTION = "Make every part follow {rule}"
RECOMMENDED_SUFFIX = " — recommended"
APP = "the app"
GAP_STAGES = ("collect", "assemble", "fit", "execute", "monitor")
POLICY_GAP_STAGES = ("fit", "execute", "monitor")
SENIOR_BLOCK_RE = re.compile(r"```hcb-instrument[ \t]*\n(.*?)\n[ \t]*```", re.S)

FOLLOW_WORDS = {
    "exit_no_policy": ("Note: a route with no exit policy is not a discrepancy — its own terms bind the sale — nor is "
                       "an amount it leaves unbound per item (asking_price, quantity_increment, a limit price: the "
                       "plan decides it per item); report one only when the business must sell in a way the route "
                       "and its terms do not allow (skills/exit.md)."),
    "follow": ("an instrument is recorded for this business ({name}): FOLLOW it — research/INSTRUMENT.md is the "
               "directive (every term: skills/instrument-glossary.md, `hcb instrument define TERM`). Choosing or "
               "recording one is not this run's: when the business does not do what the instrument says, or the "
               "instrument is wrong for it, report the discrepancy — `hcb instrument discrepancy --about route|terms "
               "--what \"…\"` — and the member decides whether the instrument changes or the business is rebuilt to "
               "follow it; until then build and operate by the recorded instrument"),
    "conform": ("business change #{seq} rebuilds this business to FOLLOW its recorded instrument ({name}) — the member "
                "decided so: the instrument does not change in it. When the route cannot be built here, say so: `hcb "
                "instrument discrepancy --about route|terms --what \"…\"`, naming the simplest applicable route that "
                "can be built"),
    "none": "no instrument is recorded for this business: record it (`hcb instrument guide`, then `hcb instrument set`)",
    "what": "what: what the business does that the instrument does not say, with the file or the number that shows it "
            "({lo}–{hi} characters)",
    "about": "about: `route` (the opening commitment, the operations, the payer, the exit, the close rule or the cash "
             "return differ) or `terms` (the route fits; a bound or unbound deployment term differs)",
    "asked": ("the member is asked (question #{q}): the instrument changes to match the business, or the business is "
              "rebuilt to follow the instrument. Until they answer, build and operate by the recorded instrument"),
    "asked_already": ("the member is already asked about this business's instrument (question #{q}) — nothing more "
                      "is asked; until they answer, build and operate by the recorded instrument"),
    "decided": ("the member decided about this instrument {ago}: {what} — nothing is asked again so soon; build and "
                "operate by the recorded instrument"),
    "rebuilding": ("business change #{seq} is rebuilding the business to follow its instrument — nothing is asked; "
                   "do what the change's block says"),
    "rebuilding_change": ("business change #{seq} carries this instrument and the market is not rebuilt for it yet "
                          "(or is being rebuilt now): what does not match is what that change rebuilds — nothing is "
                          "asked; do what the change's block says, and until it starts keep the business as it is "
                          "built"),
    "trigger_gap": ("its exit is a trigger (close rule `trigger_or_h`) and the level it fires at is unbound: {terms}. "
                    "Bind what the business does — `--param {first}=0` when it has no such level (e.g. any positive "
                    "bid is accepted) — or choose a family without a trigger; never name a level in the paragraph "
                    "that the terms leave unbound"),
    "trigger_gap_file": ("⚠ The exit of this route is a trigger and its level is UNBOUND ({terms}): the record does "
                         "not say when the trigger fires. Never invent the level: when the business does not match, "
                         "`hcb instrument discrepancy --about terms --what \"…\"`."),
    "corrected": ("“{name}”: the instrument was corrected to what the business does — {old} → {new} (by {by}; you "
                  "approved it). Nothing was rebuilt."),
    "corrected_same": ("“{name}”: the robot checked the instrument again and recorded no other one — {new} already "
                       "describes the business as it reads it. To make the business follow it instead, answer the "
                       "next discrepancy question with “{rebuild}”."),
    "correcting": ("“{name}”: a “{title}” robot records the instrument the business actually runs (you chose “{change}”) "
                   "— the Instrument tab shows it once recorded; nothing is rebuilt."),
    "correcting_lines": "It records how the business groups its items too — the instrument does not say it yet.",
    "ask_change_lines": ", and how it groups its items — the instrument does not say that yet",
    "conform_summary": ("The member decided: the business is rebuilt to FOLLOW its recorded instrument — {title} "
                        "(route {route}); the instrument does not change. What did not match ({by}): {what}"),
    "conform_filed": ("“{name}”: business change #{seq} rebuilds the business to follow its instrument, from {stage} "
                      "(fits and menu cycles under way finish first)."),
    "conform_busy": ("“{name}”: business change #{seq} runs — the rebuild to the instrument cannot start beside it. "
                     "The question is asked again: answer it once that change ended."),
    "typed": ("“{name}”: the discrepancy between the business and its instrument is decided by one of the two answers "
              "— “{a}” or “{b}”. Your typed answer changed nothing."),
    "kept": "“{name}”: the instrument stays as it is — the robot's proposal ({route}) was dismissed.",
    "approved": "“{name}”: the instrument is now {new}{change}.",
    "approve_failed": "“{name}”: the proposed instrument could not be recorded — {why}. Open it on the Instrument tab.",
    "held": ("“{name}”: your answer “{option}” is kept — business change #{seq} is {status}, and one change runs at a "
             "time. It is applied as soon as that change ended; there is nothing to answer again."),
    "held_applied": "“{name}”: your answer “{option}” (question #{q}) is applied now that business change #{seq} ended.",
    "held_moot": ("“{name}”: your answer “{option}” (question #{q}) was not applied — the instrument changed while "
                  "business change #{seq} ran ({now}). A robot asks again if the business still differs from it."),
    "held_failed": ("“{name}”: your answer “{option}” (question #{q}) could not be applied after business change #{seq} "
                    "ended — {why}. The question is asked again."),
    "agents_held": ("The member answered the instrument question #{q} (“{option}”): it is applied once business change "
                    "#{seq} ended. Until then build and operate by the recorded instrument — nothing to report about "
                    "it."),
    "tab_held": "Your answer “{option}” (question #{q}) waits for business change #{seq} to end — it is applied then.",
    "held_robot": ("the member already answered the instrument question #{q} (“{option}”) — it is applied once business "
                   "change #{seq} ended; nothing more is asked meanwhile. Build and operate by the recorded instrument"),
    "withdrawn_answer": "Withdrawn by the robot: {why}",
    "withdrawn": ("“{name}”: the robot withdrew its instrument proposal ({title}){closed}: “{why}”. Nothing changes — "
                  "the robots go on building and operating by the recorded instrument."),
    "withdrawn_closed": " and closed its question #{q}",
    "withdrawn_held": ("“{name}”: the robot withdrew the instrument proposal you accepted (question #{q}, “{option}”): "
                       "“{why}”. Your answer is kept — it is applied once business change #{seq} ended. To drop it, "
                       "press Dismiss on the proposal on the Instrument tab."),
    "tab_withdrawn_held": ("The robot has since withdrawn this proposal: “{why}”. Your answer still applies when "
                           "business change #{seq} ends — Dismiss on the proposal drops it."),
    "withdraw_done": ("withdrawn: the member's question #{q} is closed with your why, and they are told — nothing "
                      "changes; build and operate by the recorded instrument"),
    "withdraw_card": ("withdrawn: the proposal is off the Instrument tab and the member is told your why — nothing "
                      "changes; build and operate by the recorded instrument"),
    "withdraw_held": ("the member already accepted this proposal (question #{q}, “{option}”): their answer stays and "
                      "is applied once business change #{seq} ended — only they can drop it. They are told you "
                      "withdrew it and why; say what is wrong with it in your summary. Build and operate by the "
                      "recorded instrument"),
    "withdraw_none": "no proposal of the robots' waits for the member — nothing to withdraw",
    "withdraw_member": ("the proposal waiting (question #{q}) is the member's own — their answer asked for it: a robot "
                        "never withdraws it"),
    "withdraw_decided": ("the member already decided about the robots' proposal (question #{q}) — nothing to withdraw; "
                         "say in your summary what is wrong with it"),
    "withdraw_why": "why: what was wrong with the proposal, for the member ({lo}–{hi} characters)",
    "withdraw_script": ("only a robot run withdraws the robots' proposal (`hcb instrument proposal withdraw` from the "
                        "run) — a script cannot"),
    "withdraw_hint": ("recorded by mistake, or shown wrong since? `hcb instrument proposal withdraw --why \"…\"` takes "
                      "it back (recording the instrument again does not)"),
    "withdraw_still": ("the robots' proposal{q} still waits for the member — recording the instrument again does not "
                       "withdraw it: `hcb instrument proposal withdraw --why \"…\"` does, when it was a mistake"),
    "agents_withdraw": (" It is the robots' proposal: one recorded by mistake, or shown wrong since, is withdrawn with "
                        "`hcb instrument proposal withdraw --why \"…\"`."),
    "dwithdrawn": ("“{name}”: the robot closed question #{q} — what {found} found is fixed, the business does what its "
                   "recorded instrument says: “{why}”. Nothing changes: the robots go on building and operating by the "
                   "recorded instrument."),
    "dwithdraw_done": ("withdrawn: the member's question #{q} is closed with your why, and they are told — nothing else "
                       "changes; build and operate by the recorded instrument"),
    "dwithdraw_none": "no discrepancy question waits for the member — nothing to withdraw",
    "dwithdraw_decided": ("the member already answered the discrepancy question #{q} — their answer stands: nothing to "
                          "withdraw"),
    "dwithdraw_proposal": ("the question that waits (#{q}) is about a proposed instrument, not a mismatch: the robots' "
                           "own proposal is taken back with `hcb instrument proposal withdraw --why \"…\"`; one the "
                           "member typed is theirs"),
    "dwithdraw_gap": ("the question that waits (#{q}) is the app's own, about a setting the instrument lacks — the "
                      "member answers it"),
    "dwithdraw_recheck": ("the question that waits (#{q}) asks the member to confirm what the correction robot read — "
                          "theirs to answer"),
    "dwithdraw_why": ("why: what you changed so that the business does what the recorded instrument says, for the member "
                      "({lo}–{hi} characters)"),
    "dwithdraw_script": ("only a robot run withdraws a discrepancy (`hcb instrument discrepancy withdraw` from the "
                         "business's robot)"),
    "dwithdraw_hint": ("fixed by your own work since — the business does what the recorded instrument says again? `hcb "
                       "instrument discrepancy withdraw --why \"…\"` closes the question (never when the record is "
                       "what is wrong: that is the member's to decide)"),
    "agents_dwithdraw": (" When your own work made the business do what the recorded instrument says — what was found "
                         "is fixed —, close it: `hcb instrument discrepancy withdraw --why \"…what you changed\"`; "
                         "never when the record is what is wrong (that is the member's to decide)."),
    "recheck_title": "Check the robot's correction of the instrument: {new}",
    "recheck_lead": "You answered “{change}”{q} about what {by} found{when}:",
    "recheck_since": ("Since then the business has changed: {n} of its runs started after that finding — {runs}. What "
                      "was found may be fixed already."),
    "recheck_read": ("The “{title}” robot read the business as it is now and would record {diff} — not recorded until "
                     "you confirm it:"),
    "recheck_options": ("“{approve}” — it is recorded as what the business does now; nothing is rebuilt. “{keep}” — "
                        "nothing changes: the business does what the recorded instrument says (what was found was fixed "
                        "since), and the robots go on building and operating by it."),
    "recheck_kept": ("“{name}”: the instrument stays {old} — you kept it over the robot's correction ({new}). Nothing "
                     "changes."),
    "recheck_asked": ("NOT recorded: the finding this correction answers is older than the business — {n} of its runs "
                      "started after it: {runs}. The member confirms it first (question #{q}): the instrument changes "
                      "to what you read, or stays. Your job is done: end the run (`hcb done --summary \"…\"`) with "
                      "what you read and why."),
    "recheck_not_asked": ("NOT recorded: the finding this correction answers is older than the business — {n} of its "
                          "runs started after it — and the member cannot be asked now ({why}). The correction is over: "
                          "end the run with what you read in your summary."),
    "recheck_told": ("“{name}”: the “{title}” robot read the business as {new} — another instrument than the recorded "
                     "{old} — but the finding you answered is older than the business ({n} of its runs started after "
                     "it), and you cannot be asked now: {why}. Nothing was recorded."),
    "tab_recheck": ("The robot's correction waits for you (question #{q}): the finding it answers is older than the "
                    "business, so the instrument changes only when you confirm it."),
    "dropped": ("“{name}”: the Rework starts from scratch — the instrument the robot chose before ({old}) is dropped; "
                "Discover records the instrument again."),
    "dropped_why": "dropped at the Rework by {who}",
    "senior_invalid": "The reviewer's proposed route could not be checked ({errors}) — it is not offered.",
    "as_built_short": ("a short (short.cover) is not recorded over a long instrument as a correction here: this "
                       "business has already reached Fit with long menus (buy first, sell later), and a short holds "
                       "every fit — a short committed on the Instrument tab rebuilds the market for it"),
    "correction_short": ("a short (short.cover) is not recorded as built over this business's long instrument: it "
                         "has already reached Fit with long menus (buy first, sell later), and a short would hold "
                         "every fit — moving it to a short is the member's own commit on the Instrument tab (the "
                         "market is rebuilt for it). The member is told now that the business reads as one that "
                         "sells first. "
                         "Record the closest LONG route — the recorded one again, unchanged, when it is the closest "
                         "— and say so in your summary."),
    "correction_short_told": ("“{name}”: the “{title}” robot reads this business as one that sells first — a short, "
                              "{short}. A short is not recorded as built on a business that has already reached Fit "
                              "with long menus (it would hold every fit), so the instrument stays a long one. To move "
                              "the business to a short, choose one on the Instrument tab and commit: the robots "
                              "rebuild the market for it, and its fits wait until the app sends short menus."),
    "proposal_short_late": ("“{name}”: the proposed instrument, {short}, is a short, and the business has reached Fit "
                            "since the question was asked — a short is not recorded as built there (it would hold "
                            "every fit). The instrument stays as it is. To move the business to a short, choose one on "
                            "the Instrument tab and commit: the robots rebuild the market for it, and its fits wait "
                            "until the app sends short menus."),
    "gap_short": ("the member asked a robot to set what is missing on the recorded route: a short (short.cover) is "
                  "never recorded over it in this run — record the SAME route ({route})"),
    "short_corrected": ("The corrected instrument is a short (it sells first, then buys what it delivers): the "
                        "business's P34 fits wait until the app sends short menus."),
    "ask_short_scheme": ("This business's scheme (the Market tab) is a short cycle — it sells first, then buys what it "
                         "delivers — so the instrument that matches it is a short. Once a short is recorded, the "
                         "business's P34 fits wait: the app does not send short menus to P34 yet."),
    "ask_short_operating": ("This business's scheme (the Market tab) is a short cycle — it sells first, then buys what "
                            "it delivers — so the instrument that matches it is a short. A short is not recorded as "
                            "built on a business that has already reached Fit with long menus (it would hold every "
                            "fit): “{change}” records the closest long route only. To move the business to a short, "
                            "choose one on the Instrument tab and commit — the robots rebuild the market for it, and "
                            "its fits wait until the app sends short menus."),
    "ask_short_proposal": ("The proposed instrument is a short (it sells first, then buys what it delivers): once it "
                           "is recorded, the business's P34 fits wait — the app does not send short menus to P34 yet."),
    "as_built_unsupported": "the route is not supported by HyperC's models yet ({note})",
    "agents_follow": ("FOLLOW it in every run — building, assembling, improving, operating, changing the description: "
                      "never drift from it and never choose it again. When the business does not do what it says, or "
                      "it is wrong for the business, report the DISCREPANCY (`hcb instrument discrepancy --about "
                      "route|terms --what \"…\"`): the member decides whether the instrument changes or the "
                      "business is rebuilt to follow it. A change of the description is never a change of the "
                      "instrument."),
    "agents_discover": ("While the business is still at Discover and nothing is built on the route, you may record a "
                        "better one when the evidence contradicts it (`hcb instrument guide`, then `hcb instrument "
                        "set`, saying why); from Collect data on it is followed."),
    "agents_discover_theirs": ("At Discover you only add to it — your paragraph, the terms left unbound (`hcb "
                               "instrument guide`, `hcb instrument set` on the same route); another route is a "
                               "proposal the member is asked about."),
    "agents_change": ("Business change #{seq} carries it: record what the change's block asks for (`hcb instrument "
                      "guide`, `hcb instrument set`)."),
    "agents_correction": ("The member decided that the INSTRUMENT is corrected to what the business does: a "
                          "“Correct the instrument” robot records it (nothing is rebuilt). In every other run — "
                          "this one, unless your instructions say CORRECT THE INSTRUMENT — build and operate by the "
                          "recorded instrument until then."),
    "agents_conform": ("Business change #{seq} rebuilds the business to follow it (the member decided so): the "
                       "instrument does not change."),
    "agents_asked": ("A discrepancy is with the member (question #{q}): until they answer, build and operate by the "
                     "recorded instrument."),
    "agents_gap": "Its trigger level is UNBOUND ({terms}): never invent one.",
    "file_follow": ("This route is the DIRECTIVE: build, rework and operate the market so that every part of it — the "
                    "description, the decision line item, the scheme and its timeline, the collectors, the tables and "
                    "the menus — implements exactly this instrument, with every term below as it is bound. You FOLLOW "
                    "it; you do not choose it again. When the business does not do what it says, or it is wrong for "
                    "the business, report the discrepancy — `hcb instrument discrepancy --about route|terms --what "
                    "\"…\"` — and the member decides whether the instrument changes or the business is rebuilt to "
                    "follow it ({skill}; every term is defined in {glossary})."),
    "tab_asked": "The business and its instrument differ ({by}) — your answer decides: change the instrument, or rebuild the business to follow it.",
    "tab_proposal": ("The robot proposes another instrument — Apply it below, open it as a draft or dismiss it, "
                     "or answer its question: either decides."),
    "tab_correction": "You chose to change the instrument to match the business: a robot records the one the business runs. Nothing is rebuilt.",
    "tab_conform": "Business change #{seq} rebuilds the business to follow this instrument.",
    "tab_gap": ("The exit is a trigger, and its level is not set ({terms}). The app asks you about it: a robot sets it "
                "from how the business sells, or you set it here (0 when the business has none)."),
    "tab_gap_setup": ("The exit is a trigger, and its level is not set ({terms}). Set it here (0 when the business has "
                      "none) — the robot that chooses the instrument binds it at Discover; after Discover the app asks "
                      "you."),
    "tab_gap_asked": ("The exit is a trigger, and its level is not set ({terms}). Your answer to question #{q} decides: a "
                      "robot sets it from how the business sells, or you set it here (0 when the business has none)."),
    "tab_gap_robot": ("The exit is a trigger, and its level is not set ({terms}). You chose to let a robot set it from how "
                      "the business sells: a “Correct the instrument” robot records it — nothing is rebuilt."),
    "tab_gap_self": ("The exit is a trigger, and its level is not set ({terms}). You chose to set it here: bind it (0 "
                     "when the business has none) and commit."),
    "tab_policy_gap": ("The exit policy is a draft: {terms} not bound — the executor does not start on a draft. The app "
                       "has a robot bind them from how the business sells; it asks you about a choice of yours, or "
                       "when the robot leaves the policy a draft."),
    "tab_policy_gap_setup": ("The exit policy is a draft: {terms} not bound — the executor does not start on a draft. "
                             "The robot that chooses the instrument fills its settings; your own choices are in the "
                             "Exit pricing block, the reference price on the Data tab."),
    "tab_policy_gap_auto": ("The exit policy is a draft: {terms} not bound. The app started a “Correct the instrument” "
                            "robot that binds them from how the business sells — nothing is rebuilt; you are asked "
                            "only if the policy is still a draft after it."),
    "tab_policy_gap_auto_wait": ("The exit policy is a draft: {terms} not bound. The app has a “Correct the "
                                 "instrument” robot to bind them from how the business sells; it has not started yet "
                                 "(the robot allowance or another instrument robot holds it) — nothing is rebuilt; you "
                                 "are asked only if the policy is still a draft after it."),
    "tab_gap_dismissed": ("The exit is a trigger, and its level is not set ({terms}). You dismissed the app's question "
                          "about it (#{q}): nothing more is asked — set it here when you are ready (0 when the business "
                          "has none)."),
    "tab_policy_gap_dismissed": ("The exit policy is a draft: {terms} not bound. You dismissed the app's question about "
                                 "it (#{q}): nothing more is asked — set them here when you are ready."),
    "tab_typed": "Your answer asks for another instrument — question #{q} shows it: approve it, or keep this one.",
    "tab_policy_gap_asked": ("The exit policy is a draft: {terms} not bound. Your answer to question #{q} decides: a "
                             "robot binds them, or you set them here."),
    "tab_policy_gap_robot": ("The exit policy is a draft: {terms} not bound. You chose to let a robot bind them: a "
                             "“Correct the instrument” robot records them — nothing is rebuilt."),
    "tab_policy_gap_self": "The exit policy is a draft: {terms} not bound. You chose to set them here.",
    "tab_policy_gap_asked_mixed": ("The exit policy is a draft: {terms} not bound. Your answer to question #{q} "
                                   "decides: a robot binds them, or you choose {mine} here — the robot of the change "
                                   "your commit files binds the rest."),
    "tab_policy_gap_self_mixed": ("The exit policy is a draft: {terms} not bound. You chose to set {mine} here "
                                  "yourself: once you commit, the robot of the change it files binds the rest."),
    "tab_policy_gap_dismissed_mixed": ("The exit policy is a draft: {terms} not bound. You dismissed the app's question "
                                       "about it (#{q}): nothing more is asked — choose {mine} here when you are ready; "
                                       "the robot of the change your commit files binds the rest."),
    "tab_policy_gap_self_old_agent": ("The exit policy is a draft: {terms} not bound. You chose to set them on this "
                                      "tab, which no longer takes the robot's own settings: the app's “Correct the "
                                      "instrument” robot binds them (once for this version) — otherwise the policy "
                                      "stays a draft and its executor does not start."),
    "tab_policy_gap_asked_data": ("The exit policy is a draft: {terms} not bound. Your answer to question #{q} "
                                  "decides: a robot binds them, or you set the reference price on the Data tab."),
    "tab_policy_gap_asked_agent": ("The exit policy is a draft: {terms} not bound. Your answer to question #{q} "
                                   "decides: a robot binds them from how the business sells, or the policy stays a "
                                   "draft for now."),
    "tab_policy_gap_self_data": ("The exit policy is a draft: {terms} not bound. You chose to set the reference "
                                 "price on the Data tab (“Data used for the fit”)."),
    "tab_policy_gap_self_agent": ("The exit policy is a draft: {terms} not bound. You chose to leave it a draft for "
                                  "now: its executor does not start, and nothing more is asked about this version."),
    "tab_policy_gap_dismissed_data": ("The exit policy is a draft: {terms} not bound. You dismissed the app's "
                                      "question about it (#{q}): nothing more is asked — set the reference price on "
                                      "the Data tab when you are ready."),
    "tab_policy_gap_dismissed_agent": ("The exit policy is a draft: {terms} not bound. You dismissed the app's "
                                       "question about it (#{q}): it stays a draft, its executor does not start, and "
                                       "nothing more is asked about this version."),
    "tab_policy_gap_revision": ("The exit policy has no revision number yet: the app numbers it itself (from Fit "
                                "on, or with the next change of the policy) — nothing else is missing."),
    "agents_policy_gap": ("Its exit policy is a DRAFT — {terms} UNBOUND: the executor does not start on it; never invent "
                          "a setting."),
    "agents_gap_asked": "The member is asked about it (question #{q}): until they answer, follow the instrument as recorded.",
    "agents_gap_robot": ("The member chose that a “Correct the instrument” robot binds it from how the business sells — "
                         "only that robot records it."),
    "agents_gap_auto": ("The app started a “Correct the instrument” robot that binds it from how the business sells — "
                        "only that robot records it."),
    "agents_gap_auto_wait": ("The app has a “Correct the instrument” robot to bind it from how the business sells; it "
                             "has not started yet (the robot allowance or another instrument robot holds it) — only "
                             "that robot records it."),
    "agents_policy_gap_self_mixed": ("The member chooses {mine} on the Instrument tab; the robot of the change their "
                                     "commit files binds the rest — never bind them yourself before."),
    "agents_policy_gap_dismissed_mixed": ("The member dismissed the app's question about it (#{q}): they choose {mine} "
                                          "on the Instrument tab, and the robot of the change their commit files binds "
                                          "the rest — never bind them yourself before."),
    "agents_policy_gap_self_old_agent": ("The member chose (before the tab stopped taking them) to set them on the "
                                         "Instrument tab: only the app's own “Correct the instrument” robot binds them "
                                         "— never bind them yourself."),
    "agents_gap_self": "The member sets it on the Instrument tab — never bind it yourself.",
    "agents_policy_gap_self_data": "The member sets them on the Data tab — never bind them yourself.",
    "agents_policy_gap_self_agent": ("The member chose to leave the policy a draft for this version — never bind them "
                                     "yourself."),
    "agents_policy_gap_dismissed_data": ("The member dismissed the app's question about it (#{q}): they set them on "
                                         "the Data tab — never bind them yourself."),
    "agents_policy_gap_dismissed_agent": ("The member dismissed the app's question about it (#{q}): the policy stays "
                                          "a draft for this version — never bind them yourself."),
    "agents_policy_gap_revision": ("Its exit policy has no revision yet: the app numbers it (never set it) — the "
                                   "executor waits until it is numbered."),
    "agents_gap_dismissed": ("The member dismissed the app's question about it (#{q}): it stays unbound until they set "
                             "it on the Instrument tab — never bind it yourself."),
    "gap_what": ("The recorded exit is a trigger (close rule `{rule}`) and the level it fires at is not set: {terms}. The "
                 "record does not say when the trigger fires."),
    "gap_policy_what": ("The recorded exit policy is a draft: {terms} not bound — the executor does not start on a draft "
                        "policy."),
    "gap_title": "The instrument's exit level is not set: {title}",
    "gap_policy_title": "The instrument's exit policy is not complete: {title}",
    "gap_lead": ("The exit of this business's instrument is a trigger, and the level it fires at is not set ({terms}): "
                 "the record does not say when the business sells. When the business has no such level — it accepts "
                 "any positive bid, say — the level is 0."),
    "gap_policy_lead": ("The exit policy of this business's instrument is a draft: {terms} are not bound, and the "
                        "executor does not start on a draft policy."),
    "gap_options": ("“{robot}” — a “Correct the instrument” robot reads how the business really sells (its description, "
                    "line item, labels and trades) and records the level — the same route, nothing is rebuilt. "
                    "“{self}” — nothing more is asked about this version: set it on the Instrument tab when you are "
                    "ready (0 when the business has none)."),
    "gap_policy_options": ("“{robot}” — a “Correct the instrument” robot reads how the business really sells and "
                           "records the missing settings — the same route, nothing is rebuilt. “{self}” — nothing more "
                           "is asked about this version: set them on the Instrument tab when you are ready."),
    "gap_self": "“{name}”: you set the instrument's exit level on the Instrument tab — nothing more is asked about it.",
    "gap_policy_self": ("“{name}”: you set the exit policy's missing settings on the Instrument tab — nothing more is "
                        "asked about it."),
    "gap_policy_self_data": ("“{name}”: you set the reference price for selling on the Data tab — nothing more is "
                             "asked about it."),
    "gap_policy_self_agent": ("“{name}”: the exit policy stays a draft for now — its executor does not start, and "
                              "nothing more is asked about this version."),
    "gap_policy_self_mixed": ("“{name}”: you choose {mine} on the Instrument tab — the robot of the change your commit "
                              "files binds the rest; nothing more is asked about it."),
    "gap_policy_self_old_agent": ("“{name}”: the Instrument tab no longer takes the robot's own settings — the app's "
                                  "“Correct the instrument” robot binds them, or the policy stays a draft; nothing more "
                                  "is asked about this version."),
    "gap_policy_options_mixed": ("“{robot}” — a “Correct the instrument” robot reads how the business really sells "
                                 "and records the missing settings — the same route, nothing is rebuilt. “{self}” — "
                                 "nothing more is asked about this version: choose {mine} on the Instrument tab when "
                                 "you are ready; the robot of the change your commit files binds the rest."),
    "gap_policy_options_data": ("“{robot}” — a “Correct the instrument” robot reads how the business really sells and "
                                "records the missing settings — the same route, nothing is rebuilt. “{self}” — "
                                "nothing more is asked about this version: set them in “Data used for the fit”, "
                                "under “Reference price for selling”, when you are ready."),
    "gap_policy_options_agent": ("“{robot}” — a “Correct the instrument” robot reads how the business really sells "
                                 "and records the missing settings — the same route, nothing is rebuilt. “{self}” — "
                                 "nothing more is asked about this version: the policy stays a draft, so its "
                                 "executor does not start."),
    "numbered_why": "the app numbers the exit policy's revision (nothing else changed)",
    "numbered": "the exit policy had no revision: the app numbered it {rev} (instrument version {seq}) — nothing else "
                "changed, nothing is rebuilt",
    "gap_correcting": ("“{name}”: a “{title}” robot reads how the business sells and records the instrument's missing "
                       "level — the Instrument tab shows it once recorded; nothing is rebuilt."),
    "gap_auto": ("the exit policy is a draft ({terms} not bound) and those settings are the robot's to fill: the app "
                 "starts a “{title}” robot itself — it binds them from how the business sells, nothing is rebuilt; "
                 "the member is asked only if the policy is still a draft after it"),
    "gap_auto_done": ("“{name}”: the robot filled the exit policy's missing settings from how the business sells — "
                      "{new} (version {seq}). Nothing was rebuilt."),
    "typed_title": "Your answer asks for another instrument: {title}",
    "typed_lead": "From your answer — the app read it as asking for another instrument:",
    "typed_what": "Question #{q} (“{title}”), you answered: “{said}” — {why}",
    "typed_proposed": ("“{name}”: your answer asks for another instrument — question #{q} shows exactly what would be "
                       "recorded: approve it, or keep the instrument as it is."),
    "typed_invalid": "the instrument your answer asks for could not be recorded: {why}",
    "conflict_title": "The parts of “{name}” sell by different rules",
    "conflict_lead": "{by} found that the parts of this business implement different rules — no one instrument "
                     "describes them all:",
    "conflict_parts": "**The parts:**",
    "conflict_same": " — the same as the recorded instrument",
    "conflict_record": ("“{option}” — the instrument stays; a business change rebuilds {rebuilt}, and the exit robot "
                        "rebuilds the exit system, so that every part implements it (fits and menu cycles under way "
                        "finish first)."),
    "conflict_part": ("{options} — a robot records the instrument that rule describes (the Instrument tab shows it), "
                      "then a business change rebuilds every other part to follow it, the exit system included — the "
                      "labels too where they differ (the history is relabelled)."),
    "conflict_rec_labels": ("Recommended: “{option}” — P34 learned from the labels: every part following them keeps "
                            "the history as it is."),
    "conflict_rec_record_labels": ("Recommended: “{option}” — the labels, what P34 learned from, already follow it: "
                                   "nothing is relabelled."),
    "conflict_rec_record": "Recommended: “{option}” — only the parts that differ from it are rebuilt.",
    "conflict_typed": ("“{name}”: which rule every part of the business follows is decided by one of the answers — "
                       "{options}. Your typed answer changed nothing."),
    "conflict_correcting": ("“{name}”: a “{title}” robot records the instrument for {rule} (you chose “{option}”); "
                            "then a business change rebuilds every other part to follow it — the exit system too."),
    "conflict_recorded": ("“{name}”: the instrument now states {rule} — {old} → {new} (by {by}); a business change "
                          "rebuilds every other part to follow it."),
    "conflict_recorded_same": ("“{name}”: the recorded instrument already states {rule} ({new}); a business change "
                               "rebuilds every other part to follow it."),
    "conflict_conform_what": "The member chose that every part follows {rule}, which the instrument now states. What "
                             "was found ({by}): {what}",
    "conflict_reasked_answer": ("Asked again as question #{q}: its finding names parts of the business that disagree "
                                "with each other — you choose the rule every part follows."),
    "conflict_reasked": ("“{name}”: question #{old} is asked again as #{q} — its finding names parts of the business "
                         "that disagree with each other: you choose the rule every part follows."),
    "tab_conflict": ("The parts of the business sell by different rules ({by}) — your answer decides which rule every "
                     "part follows."),
    "tab_correction_rule": ("You chose that every part follows {rule}: a robot records the instrument for it, then a "
                            "business change rebuilds every other part to follow it."),
    "agents_correction_rule": ("The member chose that EVERY part of the business follows {rule}: a “Correct the "
                               "instrument” robot records the instrument for it, then a business change rebuilds the "
                               "others. In every other run — this one, unless your instructions say RECORD THE "
                               "INSTRUMENT FOR THE RULE THE MEMBER CHOSE — build and operate by the recorded "
                               "instrument until then."),
    "dwithdraw_conflict": ("the question that waits (#{q}) asks the member which rule every part of the business "
                           "follows — the member answers it; a robot does not close it"),
    "correcting_rule": ("the member chose the rule every part of the business follows ({rule}): a robot records it and "
                        "the business is rebuilt to it next — nothing is asked; until then build and operate by the "
                        "recorded instrument"),
    "proposal_title": "The robot proposes another instrument: {title}",
    "proposal_policy": "Its exit policy: {brief}",
    "proposal_no_policy": "No exit policy — the recorded one does not go with this route.",
    "tab_dropped": "The instrument before ({name}) was dropped at a Rework {when}.",
    "agents_lines_gap": ("Its line items are not recorded ({terms}): keep building the tables as they are built now; "
                         "never record a grouping on your own."),
    "tab_lines_gap": ("The instrument does not say how this business groups its items ({terms}). The app asks you "
                      "about it: a robot records it as the business works today, or you set it here."),
    "tab_lines_gap_setup": ("The instrument does not say how this business groups its items ({terms}). Set it here, "
                            "in the Line items section."),
    "tab_lines_gap_asked": ("The instrument does not say how this business groups its items ({terms}). Your answer "
                            "to question #{q} decides: a robot records it as the business works today, or you set "
                            "it here."),
    "tab_lines_gap_robot": ("The instrument does not say how this business groups its items ({terms}). You chose to "
                            "let a robot record it as the business works today — nothing is rebuilt."),
    "tab_lines_gap_self": ("The instrument does not say how this business groups its items ({terms}). You chose to "
                           "set it here: fill in the Line items section and commit."),
    "tab_lines_gap_dismissed": ("The instrument does not say how this business groups its items ({terms}). You "
                                "dismissed the app's question about it (#{q}): nothing more is asked — set it here "
                                "when you are ready."),
    "gap_lines_what": ("The recorded instrument does not say how this business groups its items into lines or how "
                       "bundling is handled ({terms})."),
    "gap_lines_title": "How does this business group its items? {title}",
    "gap_lines_lead": ("This business's instrument does not say how its items are grouped into lines — which items "
                       "count as the same thing when it buys several units — or how bundling is handled ({terms}). "
                       "HyperC needs it to check that the history, today's menu and the sales are built the same "
                       "way, and to offer more than one unit per line where the history allows it."),
    "gap_lines_options": ("“{robot}” — a “Correct the instrument” robot reads how the tables are built today and "
                          "records it: the same route, nothing is rebuilt. “{self}” — nothing more is asked about "
                          "this version: fill in the Line items section of the Instrument tab when you are ready."),
    "gap_lines_self": "“{name}”: you set the line items on the Instrument tab — nothing more is asked about them.",
    "gap_lines_correcting": ("“{name}”: a “{title}” robot reads how this business groups its items today and records "
                             "it — the Instrument tab shows it once recorded; nothing is rebuilt."),
}


def state_lines(b: dict, cur: dict | None, *, robot: bool = True) -> list[str]:
    """What holds for the recorded instrument NOW, one sentence each: who may author it (authoring), an open discrepancy, a correction or a rebuild to follow it under way, a trigger level left unbound."""
    from . import exit_policy
    out: list[str] = []
    if not cur:
        return out
    w = FOLLOW_WORDS
    try:
        ctx = authoring(b)
        d = discrepancy_of(b)
        c = conform_of(b)
        gap = trigger_gap(cur["family"], cur.get("params"))
        pgap = _policy_draft(b, cur)
        gaps = [(kind, terms, base, stages, *gap_state(b, cur, kind)) for kind, terms, base, stages in
                (("trigger", gap, "gap", GAP_STAGES), ("exit_policy", pgap, "policy_gap", POLICY_GAP_STAGES))
                if terms]
        auto = bool((correction_of(b) or {}).get("auto"))
        auto_wait = auto and not (correction_of(b) or {}).get("run_id")
        lgap = _lines_gap(b, cur) if not line_items_required(b) else []
        if lgap:
            how, q = gap_state(b, cur, "line_items")
            if how:
                gaps.append(("line_items", lgap, "lines_gap", GAP_STAGES, how, q))
        if robot:
            corr0 = correction_of(b)
            if corr0 and isinstance(corr0.get("rule"), dict):
                out.append(w["agents_correction_rule"].format(
                    rule=PART_RULE_WORDS.get(corr0["rule"].get("part"), "the rule chosen")))
            elif corr0:
                out.append(w["agents_correction"])
            if ctx == "change":
                ch = _instrument_change(b["id"])
                out.append(w["agents_change"].format(seq=(ch or {}).get("seq", "?")))
            elif ctx == "discover":
                out.append(w["agents_discover_theirs" if cur.get("chosen_by") in OWNERS else "agents_discover"])
            if c:
                out.append(w["agents_conform"].format(seq=c["seq"]))
            if d and d.get("kind") != "gap":
                out.append(w["agents_asked"].format(q=d["task"])
                           + (w["agents_withdraw"] if _robot_proposal_d(d) else
                              w["agents_dwithdraw"] if _withdrawable_d(d) else ""))
            held = held_of(b)
            if held:
                out.append(w["agents_held"].format(**_held_words(held)))
            for kind, terms, base, _stages, how, q in gaps:
                if kind == "exit_policy" and _revision_only({"terms": terms}):
                    out.append(w["agents_policy_gap_revision"])
                    continue
                out.append(w[f"agents_{base}"].format(terms=", ".join(terms)))
                key = {"asked": "agents_gap_asked",
                       "robot": ("agents_gap_auto_wait" if auto_wait else "agents_gap_auto")
                       if auto and kind == "exit_policy" else "agents_gap_robot",
                       "self": "agents_gap_self", "dismissed": "agents_gap_dismissed"}.get(how)
                sub = _policy_gap_sub(terms) if kind == "exit_policy" else ""
                if how == "self" and kind == "exit_policy":
                    sub = _gap_old_self(b, cur, terms) or sub
                if key and how in ("self", "dismissed") and sub and f"agents_policy_gap_{how}{sub}" in w:
                    key = f"agents_policy_gap_{how}{sub}"
                if key:
                    out.append(w[key].format(terms=", ".join(terms), q=q,
                                             mine=_policy_gap_mine(terms) if kind == "exit_policy" else ""))
        else:
            if d and d.get("kind") != "gap":
                out.append(w["tab_typed"].format(q=d.get("task")) if d.get("kind") == "proposal" and
                           d.get("source") == "member" else w["tab_proposal"] if d.get("kind") == "proposal" else
                           w["tab_recheck"].format(q=d.get("task")) if isinstance(d.get("recheck"), dict) else
                           w["tab_conflict"].format(by=d.get("by")) if d.get("kind") == "conflict" else
                           w["tab_asked"].format(by=d.get("by")))
            held = held_of(b)
            if held:
                out.append(w["tab_held"].format(**_held_words(held)))
                wd = held.get("withdrawn")
                if isinstance(wd, dict):
                    out.append(w["tab_withdrawn_held"].format(why=_clip(wd.get("why"), 300),
                                                              seq=_held_words(held)["seq"]))
            corr = correction_of(b)
            if corr and isinstance(corr.get("rule"), dict):
                out.append(w["tab_correction_rule"].format(
                    rule=PART_RULE_WORDS.get(corr["rule"].get("part"), "the rule chosen")))
            elif corr and not isinstance(corr.get("gap"), dict):
                out.append(w["tab_correction"])
            if c:
                out.append(w["tab_conform"].format(seq=c["seq"]))
            for kind, terms, base, stages, how, q in gaps:
                gw = {"terms": ", ".join(exit_policy.label(t) if kind == "exit_policy" else t for t in terms), "q": q,
                      "mine": _policy_gap_mine(terms) if kind == "exit_policy" else ""}
                sub = _policy_gap_sub(terms) if kind == "exit_policy" else ""
                if how == "self" and kind == "exit_policy":
                    sub = _gap_old_self(b, cur, terms) or sub
                if kind == "exit_policy" and _revision_only({"terms": terms}):
                    out.append(w["tab_policy_gap_revision"])
                elif how == "robot" and auto and kind == "exit_policy":
                    out.append(w["tab_policy_gap_auto_wait" if auto_wait else "tab_policy_gap_auto"].format(**gw))
                elif how:
                    out.append(w.get(f"tab_{base}_{how}{sub}", w[f"tab_{base}_{how}"]).format(**gw))
                else:
                    out.append(w[f"tab_{base}" if b.get("stage") in stages else f"tab_{base}_setup"].format(**gw))
        out += _lines_state_lines(b, cur, robot=robot)
    except Exception:
        pass
    return out


def _lines_state_lines(b: dict, cur: dict, *, robot: bool) -> list[str]:
    try:
        if not line_items_required(b):
            return []
        li = cur.get("line_items") or None
        miss = _lines_gap(b, cur)
        if miss:
            if robot:
                return [(LINES_WORDS["agents_none"] if not li else
                         LINES_WORDS["agents_draft"].format(missing=", ".join(miss))).strip()]
            if not li:
                return [LINES_WORDS["tab_required"]]
            rep = LI.report(li)
            mm = rep.get("missing_member") or []
            if mm:
                return [LINES_WORDS["tab_required_draft"].format(
                    missing=", ".join(LI.WORDS.get(f"member.{m}", m) for m in mm))]
            if rep.get("robot_fills"):
                return [LINES_WORDS["tab_required_robot" if _lines_author(cur) in OWNERS else "tab_required_robots"]]
            return [LINES_WORDS["tab_required"]]
        sup = LI.support(li)
        if sup.get("level") == "unsupported" and not cur.get("line_accepted_by"):
            q = _lines_question(b["id"])
            if robot:
                return [LINES_WORDS["gate_keep"].format(why=sup.get("why") or "", q=f" (question #{q['id']})" if q else "")]
            return [LINES_WORDS["tab_keep"].format(why=sup.get("why") or "", q=q["id"]) if q else
                    LINES_WORDS["tab_keep_wait"].format(why=sup.get("why") or "")]
        return []
    except Exception:
        return []

db.register_schema("""
CREATE TABLE IF NOT EXISTS instrument_dropped (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  route TEXT NOT NULL,
  shortname TEXT NOT NULL DEFAULT '',
  row TEXT NOT NULL DEFAULT '{}',
  dropped_at REAL NOT NULL,
  dropped_by TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS instrument_dropped_business ON instrument_dropped(business_id, id);
""")


def trigger_gap(family: str, params: dict | None) -> list[str]:
    """The trigger levels a `trigger_or_h` family leaves unbound (TRIGGER_TERMS): its exit fires at a level, and the record does not say which."""
    fam = grammar().family(family) or {}
    if (fam.get("structural_choices") or {}).get("close_rule") != "trigger_or_h":
        return []
    return [t for t in (fam.get("parameter_names") or []) if t in TRIGGER_TERMS and t not in (params or {})]


def correction_of(b: dict) -> dict | None:
    c = (b.get("meta") or {}).get("instrument_correction")
    if not isinstance(c, dict) or not c.get("at"):
        return None
    if time.time() - float(c["at"]) > CORRECTION_MAX_AGE_S:
        return None
    try:
        cur = current(b["id"])
        if not cur:
            return None
        if c.get("version") is not None and c.get("version") != cur["id"] and not _auto_goes_on(b, c, cur):
            return None
    except Exception:
        return None
    return c


def _auto_goes_on(b: dict, c: dict, cur: dict) -> bool:
    try:
        if not c.get("auto"):
            return False
        rid = c.get("run_id")
        if rid and (db.q1("SELECT status FROM runs WHERE id=?", (rid,)) or {}).get("status") not in ("queued",
                                                                                                    "running"):
            return False
        if _carrying_change(b["id"]):
            return False
        return bool(_policy_draft(b, cur))
    except Exception:
        return False


def _correction_run(run_id: str | None) -> bool:
    if not run_id:
        return False
    try:
        r = db.q1("SELECT role, meta FROM runs WHERE id=?", (run_id,))
        return bool(r) and r.get("role") == "instrument" and "correction" in (db.jload(r.get("meta"), {}) or {})
    except Exception:
        return False


def _correction_for(c: dict, run_id: str | None) -> bool:
    try:
        r = db.q1("SELECT meta FROM runs WHERE id=?", (run_id,)) or {}
        mark = (db.jload(r.get("meta"), {}) or {}).get("correction")
        return (mark is True) == bool(c.get("auto"))
    except Exception:
        return True


def conform_of(b: dict) -> dict | None:
    """The business change that rebuilds the business to FOLLOW its recorded instrument (the member's answer to a discrepancy), while it is on its way — None once it ended (the note goes)."""
    note = (b.get("meta") or {}).get("instrument_conform")
    if not isinstance(note, dict) or not note.get("change_id"):
        return None
    from . import business_change
    c = business_change.get(note["change_id"])
    if c and c.get("status") in business_change.ACTIVE:
        return c
    try:
        db.merge_meta(b["id"], instrument_conform=None)
    except Exception:
        pass
    return None


def conforming(c: dict | None) -> bool:
    """business_change: the instrument change `c` rebuilds the business to follow its recorded instrument — it carries no version and no robot records another in it."""
    try:
        if not c or c.get("kind") != "instrument":
            return False
        note = ((db.business(c["business_id"]) or {}).get("meta") or {}).get("instrument_conform")
        return isinstance(note, dict) and note.get("change_id") == c["id"]
    except Exception:
        return False


def authoring(b: dict, run_id: str | None = None) -> str:
    try:
        bid = b["id"]
        cur = current(bid)
        if not cur:
            return "none"
        c = correction_of(b)
        if c and _correction_run(run_id) and _correction_for(c, run_id):
            return "correction"
        if _variant_pick(b, cur):
            return "variant"
        from . import business_change
        act = business_change.active(bid)
        if act and act.get("kind") == "instrument":
            return "change" if act.get("status") == "running" and not conforming(act) else ""
        if not act and b.get("stage") in ("define", "discover") and not _operating(b):
            return "discover"
        return ""
    except Exception:
        return "unknown"


def follow_words(b: dict, cur: dict | None = None) -> str:
    cur = cur or current(b["id"]) or {}
    c = conform_of(b)
    if c:
        return FOLLOW_WORDS["conform"].format(seq=c["seq"], name=cur.get("shortname") or "?")
    return FOLLOW_WORDS["follow"].format(name=cur.get("shortname") or "?")


def authoring_guide() -> str:
    g = grammar()
    own = ""
    try:
        own = AUTHORING.read_text().strip("\n")
    except OSError:
        pass
    return (own + "\n\n" if own else "") + g.guide.strip("\n") + "\n"


def discrepancy_of(b: dict) -> dict | None:
    """The business's OPEN discrepancy (its question waits for the member), or None."""
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    if not isinstance(d, dict) or d.get("status") != "open" or not d.get("task"):
        return None
    t = db.q1("SELECT status FROM tasks WHERE id=?", (d["task"],))
    return d if t and t.get("status") == "open" else None


def _terms_line(params: dict | None, family: str) -> str:
    bound = ", ".join(f"`{k}` = {js_num(v)}" for k, v in (params or {}).items()) or "no term bound"
    un = unbound_terms(family, params)
    return bound + (f"; unbound: {', '.join(f'`{t}`' for t in un)}" if un else "")


def _derive_parts(what: Any) -> list[dict]:
    try:
        text = str(what or "")
        if not _CONFLICT_SAID.search(text):
            return []
        found: dict[str, list[str]] = {}
        for part, rx in _PART_RES:
            for m in rx.finditer(text):
                f = m.group(0).strip()
                if f and f not in found.setdefault(part, []):
                    found[part].append(f)
        return [{"part": p, "files": found[p][:PART_FILES_MAX], "rule": ""} for p in PARTS if found.get(p)]
    except Exception:
        return []


def _clean_parts(raw: Any) -> list[dict]:
    """A finding's own parts (the senior's block: [{part, files[], rule}]) as kept: known parts only, one entry each (their files and rules merged), files and rules clipped."""
    out: dict[str, dict] = {}
    try:
        for x in raw if isinstance(raw, list) else []:
            if not isinstance(x, dict) or str(x.get("part") or "").strip() not in PARTS:
                continue
            p = out.setdefault(str(x["part"]).strip(), {"files": [], "rules": []})
            files = x.get("files") if isinstance(x.get("files"), list) else [x.get("files")]
            for f in files:
                f = " ".join(str(f or "").split())[:160]
                if f and f not in p["files"]:
                    p["files"].append(f)
            r = " ".join(str(x.get("rule") or "").split())
            if r and r not in p["rules"]:
                p["rules"].append(r)
    except Exception:
        return []
    return [{"part": k, "files": out[k]["files"][:PART_FILES_MAX],
             "rule": _clip("; ".join(out[k]["rules"]), PART_RULE_MAX)} for k in PARTS if k in out]


def _is_conflict(parts: Any, follows: Any = ()) -> bool:
    named = {p.get("part") for p in parts or [] if isinstance(p, dict) and p.get("part") not in (None, "record")}
    agree = {f for f in follows or () if isinstance(f, str) and f in PARTS and f != "record"}
    differ = named - agree
    return len(differ) >= 2 or (len(differ) >= 1 and len(agree) >= 1)


def _conflict_options(d: dict) -> list[tuple[str, str]]:
    """A conflict question's options as (label, key) — the record's first, then up to CONFLICT_ALTS_MAX other parts whose rule is not the record's (`follows`: the parts that do what it says), in ALT_ORDER."""
    follows = set(d.get("follows") or [])
    have = {p.get("part") for p in d.get("parts") or [] if isinstance(p, dict)}
    alts = [p for p in ALT_ORDER if p in have and p not in follows][:CONFLICT_ALTS_MAX]
    rec = _conflict_recommended(d, alts)
    out = [(FOLLOW_RECORD_OPTION, "record")] + [(FOLLOW_PART_OPTION.format(rule=PART_RULE_WORDS[p]), p) for p in alts]
    return [(label + (RECOMMENDED_SUFFIX if key == rec else ""), key) for label, key in out]


def _conflict_recommended(d: dict, alts: list[str]) -> str:
    if d.get("parts_by") != "finding":
        return ""
    if any(not p.get("rule") for p in d.get("parts") or [] if isinstance(p, dict) and p.get("part") in alts):
        return ""
    return "labels" if "labels" in alts else "record"


def _conflict_key(answer: Any, opts: list[tuple[str, str]]) -> str:
    said = _option_key(re.sub(r"\s*(?:\(recommended\)|— recommended)\s*$", "", str(answer or "").strip()))
    if said == _option_key(REBUILD_OPTION):
        return "record"
    for label, key in opts:
        if said == _option_key(re.sub(r"\s*(?:\(recommended\)|— recommended)\s*$", "", label)):
            return key
    return ""


def _ask_discrepancy(b: dict, cur: dict, d: dict) -> int:
    """The member's question about a discrepancy between the business and its instrument (it holds nothing: the robots build and operate by the recorded instrument until it is answered)."""
    from . import exit_policy, orchestrator
    g = grammar()
    row = g.resolve(cur["route"])[0]
    p = d.get("proposal") if isinstance(d.get("proposal"), dict) else None
    prow = g.resolve(p["route"])[0] if p else None
    by = d.get("by") or "the robot"
    lines = []
    if d.get("kind") == "gap":
        gap = d.get("gap") if isinstance(d.get("gap"), dict) else {}
        policy = gap.get("kind") == "exit_policy"
        lgap = gap.get("kind") == "line_items"
        w = {"title": title_of(row), "terms": ", ".join(f"{exit_policy.label(t)} (`{t}`)" if policy else
                                                       str(t) if lgap else f"`{t}`"
                                                       for t in gap.get("terms") or []) or "?",
             "robot": LINES_ROBOT_OPTION if lgap else BIND_ROBOT_OPTION if policy else GAP_ROBOT_OPTION,
             "self": LINES_SELF_OPTION if lgap else _bind_self_option(gap.get("terms")) if policy else
             GAP_SELF_OPTION, "mine": _policy_gap_mine(gap.get("terms")) if policy else ""}
        gk = "gap_lines" if lgap else "gap_policy" if policy else "gap"
        title = FOLLOW_WORDS[f"{gk}_title"].format(**w)
        lines.append(FOLLOW_WORDS[f"{gk}_lead"].format(**w))
        lines.append(f"**Recorded instrument:** {title_of(row)} (route `{cur['route']}`) — "
                     f"{_terms_line(cur.get('params'), cur['family'])}.")
        lines.append(FOLLOW_WORDS[f"{gk}_options{_policy_gap_sub(gap.get('terms')) if policy else ''}"].format(**w))
        options = [w["robot"], w["self"]]
    elif d.get("kind") == "proposal":
        mine = d.get("source") == "member"
        title = FOLLOW_WORDS["typed_title" if mine else "proposal_title"].format(title=title_of(prow))
        lines.append(FOLLOW_WORDS["typed_lead"] if mine else
                     f"{by[0].upper() + by[1:]} proposes another instrument for this business:")
        lines.append("> " + str(d.get("what") or "").replace("\n", "\n> "))
        rpol, ppol = cur.get("exit_policy") or {}, p.get("exit_policy") or {}
        said = {k: (" " + FOLLOW_WORDS["proposal_policy"].format(brief=exit_brief(x)) if x else
                    " " + FOLLOW_WORDS["proposal_no_policy"] if k == "p" and rpol else "")
                for k, x in (("r", rpol), ("p", ppol))}
        lines.append(f"**Recorded instrument:** {title_of(row)} (route `{cur['route']}`) — "
                     f"{_terms_line(cur.get('params'), cur['family'])}.{said['r']}")
        lines.append(f"**Proposed:** {title_of(prow)} (route `{p['route']}`) — "
                     f"{_terms_line(p.get('params'), prow['family'])}.{said['p']}")
        lines.append(f"“{APPROVE_OPTION}” — it is recorded as your choice and the robots rebuild the market for it (a "
                     "business change; fits and menu cycles under way finish first). "
                     f"“{KEEP_BUILT_OPTION}” — nothing changes: the robots go on building and operating by the "
                     "recorded instrument.")
        if prow["base"] == "short.cover" and cur.get("base") != "short.cover":
            lines.append(FOLLOW_WORDS["ask_short_proposal"])
        options = [APPROVE_OPTION, KEEP_BUILT_OPTION]
    elif isinstance(d.get("recheck"), dict) and p:
        rc = d["recheck"]
        title = FOLLOW_WORDS["recheck_title"].format(new=title_of(prow))
        when = _utc_words(rc.get("found_at"))
        lines.append(FOLLOW_WORDS["recheck_lead"].format(
            change=CHANGE_OPTION, q=f" (question #{rc['q']})" if rc.get("q") else "", by=rc.get("by") or "the robot",
            when=f" {when}" if when else ""))
        lines.append("> " + str(d.get("what") or "").replace("\n", "\n> "))
        lines.append(FOLLOW_WORDS["recheck_since"].format(n=rc.get("n_runs") or len(rc.get("runs") or []),
                                                          runs=_runs_words(rc)))
        lines.append(f"**Recorded instrument:** {title_of(row)} (route `{cur['route']}`) — "
                     f"{_terms_line(cur.get('params'), cur['family'])}.")
        lines.append(FOLLOW_WORDS["recheck_read"].format(
            title=orchestrator.INSTRUMENT_CORRECTION_TITLE,
            diff="another route" if p["route"] != cur["route"] else "other terms"))
        said = _clip(str(p.get("why") or ""), 1200).replace("\n", "\n> ")
        lines.append(f"**Proposed:** {title_of(prow)} (route `{p['route']}`) — "
                     f"{_terms_line(p.get('params'), prow['family'])}." + (f"\n\n> {said}" if said else ""))
        lines.append(FOLLOW_WORDS["recheck_options"].format(approve=APPROVE_OPTION, keep=KEEP_BUILT_OPTION))
        if prow["base"] == "short.cover" and cur.get("base") != "short.cover":
            lines.append(FOLLOW_WORDS["ask_short_proposal"])
        options = [APPROVE_OPTION, KEEP_BUILT_OPTION]
    elif d.get("kind") == "conflict":
        opts = _conflict_options(d)
        follows = set(d.get("follows") or [])
        title = FOLLOW_WORDS["conflict_title"].format(name=b["name"])
        lines.append(FOLLOW_WORDS["conflict_lead"].format(by=by[0].upper() + by[1:]))
        lines.append("> " + str(d.get("what") or "").replace("\n", "\n> "))
        said = []
        for part in d.get("parts") or []:
            k = part.get("part")
            files = ", ".join(f"`{f}`" for f in part.get("files") or [])
            said.append(f"- **{PART_WORDS.get(k, k)[0].upper() + PART_WORDS.get(k, k)[1:]}**{PART_NOTES.get(k, '')}"
                        + (f" — {files}" if files else "") + (f": {part['rule']}" if part.get("rule") else "")
                        + (FOLLOW_WORDS["conflict_same"] if k in follows else ""))
        if said:
            lines.append(FOLLOW_WORDS["conflict_parts"] + "\n" + "\n".join(said))
        lines.append(f"**Recorded instrument:** {title_of(row)} (route `{cur['route']}`) — "
                     f"{_terms_line(cur.get('params'), cur['family'])}.")
        rebuilt = ("the decision line item, the labels and the menus (from First menu)" if d.get("about") == "terms"
                   else "the description, the decision line item, the scheme and the data (from Discover)")
        expl = [FOLLOW_WORDS["conflict_record"].format(option=FOLLOW_RECORD_OPTION, rebuilt=rebuilt)]
        if len(opts) > 1:
            expl.append(FOLLOW_WORDS["conflict_part"].format(
                options=" or ".join(f"“{re.sub(r' — recommended$', '', label)}”" for label, _k in opts[1:])))
        lines.append(" ".join(expl))
        rec = next(((label, key) for label, key in opts if label.endswith(RECOMMENDED_SUFFIX)), None)
        if rec:
            lines.append(FOLLOW_WORDS["conflict_rec_" + ("labels" if rec[1] == "labels" else
                                                         "record_labels" if "labels" in follows else "record")]
                         .format(option=rec[0][:-len(RECOMMENDED_SUFFIX)]))
        options = [label for label, _k in opts]
    else:
        title = f"The business and its instrument differ: {title_of(row)}"
        lines.append(f"{by[0].upper() + by[1:]} found that this business does not do what its recorded instrument "
                     f"says ({'the route' if d.get('about') == 'route' else 'its terms'}):")
        lines.append("> " + str(d.get("what") or "").replace("\n", "\n> "))
        lines.append(f"**Recorded instrument:** {title_of(row)} (route `{cur['route']}`) — "
                     f"{_terms_line(cur.get('params'), cur['family'])}.")
        if p:
            lines.append(f"**Proposed correction ({by}):** {title_of(prow)} (route `{p['route']}`) — "
                         f"{_terms_line(p.get('params'), prow['family'])}."
                         + (f"\n\n> {_clip(p.get('paragraph'), 1200)}" if p.get("paragraph") else ""))
        elif d.get("invalid"):
            lines.append(FOLLOW_WORDS["senior_invalid"].format(errors=_clip(d["invalid"], 300)))
        change = ("the proposed instrument is recorded as what the business already does" if p else
                  "a robot records the instrument the business actually runs"
                  + (FOLLOW_WORDS["ask_change_lines"] if _lines_fold(b, cur) else "")
                  + " (the Instrument tab shows it)")
        rebuilt = ("the decision line item, the labels and the menus (from First menu)" if d.get("about") == "terms"
                   else "the description, the decision line item, the scheme and the data (from Discover)")
        lines.append(f"“{CHANGE_OPTION}” — {change}; nothing is rebuilt. “{REBUILD_OPTION}” — the instrument stays, "
                     f"and a business change rebuilds {rebuilt} so that the business implements it exactly (fits and "
                     "menu cycles under way finish first).")
        if cur.get("base") != "short.cover":
            if p and prow["base"] == "short.cover":
                lines.append(FOLLOW_WORDS["ask_short_proposal"])
            elif not p and _scheme_cycle(b["id"]) == "short":
                held = _built_long(b) and b.get("stage") not in ("define", "discover")
                lines.append(FOLLOW_WORDS["ask_short_operating"].format(change=CHANGE_OPTION) if held
                             else FOLLOW_WORDS["ask_short_scheme"])
        options = [CHANGE_OPTION, REBUILD_OPTION]
    lines.append("Until you answer, the robots build and operate by the recorded instrument.")
    tid = orchestrator.ask(b["id"], _clip(title, 200), "\n\n".join(lines), options,
                           [{"label": WORDS_UI["title"], "url": f"#/b/{b['id']}/instrument"}],
                           category=CATEGORY, ref=f"{DISCREPANCY_REF}{d['n']}")
    events.state(b["id"], "instrument")
    return tid


def raise_discrepancy(b: dict, *, what: Any, about: Any = "route", by: str = "", source: str = "robot",
                      run_id: str | None = None, review: str | None = None, proposal: dict | None = None,
                      kind: str = "mismatch", invalid: str = "", gap: dict | None = None,
                      recheck: dict | None = None, parts: Any = None, follows: Any = None) -> dict:
    bid = b["id"]
    cur = current(bid)
    if not cur:
        raise Invalid([FOLLOW_WORDS["none"]])
    errs: list[str] = []
    text = _text(errs, what, "what", WHAT_MAX)
    if not errs and len(text) < (WHAT_MIN if source == "robot" and kind != "proposal" else 1):
        errs.append(FOLLOW_WORDS["what"].format(lo=WHAT_MIN, hi=WHAT_MAX))
    about = str(about or "").strip().lower()
    if about not in ABOUT:
        errs.append(FOLLOW_WORDS["about"])
    if not errs:
        _secrets(errs, [("what", text)])
    if errs:
        raise Invalid(errs)
    by = by or _robot_label()
    meta = (db.business(bid) or b).get("meta") or {}
    last = meta.get("instrument_discrepancy") if isinstance(meta.get("instrument_discrepancy"), dict) else {}
    if held_of(db.business(bid) or b):
        return {"status": "held", "note": FOLLOW_WORDS["held_robot"].format(**_held_words(last))}
    rc = correction_of(db.business(bid) or b)
    if kind != "gap" and isinstance(rc, dict) and isinstance(rc.get("rule"), dict):
        return {"status": "correcting", "note": FOLLOW_WORDS["correcting_rule"].format(
            rule=PART_RULE_WORDS.get(rc["rule"].get("part"), "the rule chosen"))}
    opened = discrepancy_of(db.business(bid) or b)
    lines_q = kind == "gap" and isinstance(gap, dict) and gap.get("kind") == "line_items"
    if opened and _lines_gap_d(opened) and kind != "gap":
        said = _quiet(opened.get("prior"), cur) if source in ("robot", "app") else None
        if said:
            return said
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
             (db.now(), opened["task"]))
        _gap_mark(bid, "line_items", None)
        last = {**opened, "status": "superseded"}
        db.merge_meta(bid, instrument_discrepancy=last)
        events.emit("supervisor", f"the question about the line items (#{opened['task']}) stands aside for "
                                  f"{by}'s report — it is asked again later", business_id=bid)
        events.state(bid, "tasks")
        opened = None
    if opened:
        return {"status": "asked_already", "question": opened["task"],
                "note": FOLLOW_WORDS["asked_already"].format(q=opened["task"])}
    c = _carrying_change(bid)
    if c:
        return {"status": "rebuilding",
                "note": FOLLOW_WORDS["rebuilding" if conforming(c) else "rebuilding_change"].format(seq=c["seq"])}
    if last.get("status") == "open" and last.get("version") == cur["id"] and last.get("task"):
        t = db.q1("SELECT status FROM tasks WHERE id=?", (last["task"],)) or {}
        if t.get("status") in ("dismissed", "done"):
            _gap_decided(bid, last, "dismissed")
            last = {**last, "status": "keep", "answered_at": time.time(), "answered_by": caller.MEMBER}
            db.merge_meta(bid, instrument_discrepancy=last)
    if source in ("robot", "app"):
        said = _quiet(last.get("prior") if _lines_gap_d(last) and kind != "gap" else
                      None if lines_q and not _lines_gap_d(last) else last, cur)
        if said:
            return said
    n = int(meta.get("instrument_discrepancy_n") or 0) + 1
    before = (last.get("prior") if _lines_gap_d(last) else last) if lines_q else None
    prior = {k: before.get(k) for k in ("n", "version", "kind", "status", "answered_at", "answered_by")} \
        if isinstance(before, dict) and before.get("status") in ("change", "rebuild", "keep") else None
    kind = kind if kind in KINDS else "mismatch"
    found: dict = {}
    if kind in ("mismatch", "conflict") and not proposal and not isinstance(recheck, dict):
        own = _clean_parts(parts)
        fl = [p for p in (follows if isinstance(follows, list) else [follows] if follows else [])
              if isinstance(p, str) and p in PARTS and p != "record"] if own else []
        got = own + [{"part": p, "files": [], "rule": ""} for p in fl if p not in {x["part"] for x in own}] \
            if own else _derive_parts(text)
        kind = "conflict" if _is_conflict(got, fl) else "mismatch"
        found = {"parts": sorted(got, key=lambda x: PARTS.index(x["part"])) if kind == "conflict" else [],
                 **({"parts_by": "finding" if own else "app", "follows": fl} if kind == "conflict" else {})}
    d = {"n": n, "version": cur["id"], "kind": kind,
         "what": text, "about": about, "by": by, "source": source, "run_id": run_id, "review": review,
         "at": time.time(), "proposal": proposal, "invalid": invalid, "status": "open", **found,
         **({"gap": gap} if kind == "gap" and isinstance(gap, dict) else {}), **({"prior": prior} if prior else {}),
         **({"recheck": recheck} if kind == "mismatch" and isinstance(recheck, dict) and proposal else {})}
    d["task"] = _ask_discrepancy(b, cur, d)
    db.merge_meta(bid, instrument_discrepancy=d, instrument_discrepancy_n=n)
    _write_files(db.business(bid) or b)
    events.emit("supervisor", f"{by} reports that the business and its instrument ({cur['shortname']}) differ — the "
                              f"member decides (question #{d['task']})", business_id=bid, run_id=run_id)
    events.state(bid, "instrument")
    return {"status": "asked", "question": d["task"], "note": FOLLOW_WORDS["asked"].format(q=d["task"])}


def _policy_gap_sub(terms: Any) -> str:
    from . import exit_policy
    raw = {exit_policy.owner_of(t) for t in terms or []}
    owners = raw - {"app"}
    if not raw or owners == {"member"}:
        return ""
    if not owners:
        return "_agent"
    if "member" in owners:
        return "_mixed"
    return "_data" if owners <= {"data"} else "_agent"


def _policy_gap_mine(terms: Any) -> str:
    from . import exit_policy
    return ", ".join(exit_policy.label(t) for t in terms or [] if exit_policy.owner_of(t) == "member")


def _bind_self_option(terms: Any) -> str:
    return {"": BIND_SELF_OPTION, "_mixed": BIND_SELF_OPTION, "_data": BIND_DATA_OPTION}.get(
        _policy_gap_sub(terms), BIND_LEAVE_OPTION)


def _gap_old_self(b: dict, cur: dict, terms: Any) -> str:
    if _policy_gap_sub(terms) != "_agent":
        return ""
    a = _gap_asked(b, cur, "exit_policy") or {}
    return "_old_agent" if a.get("decided") == "self" and a.get("option") in (None, "", BIND_SELF_OPTION) else ""


def _lines_gap_d(d: Any) -> bool:
    """`d` (a discrepancy record) is the app's question about missing line items."""
    return isinstance(d, dict) and d.get("kind") == "gap" and isinstance(d.get("gap"), dict) \
        and d["gap"].get("kind") == "line_items"


def _quiet(q: Any, cur: dict) -> dict | None:
    if not isinstance(q, dict) or q.get("version") != cur["id"] or q.get("status") not in ("change", "rebuild", "keep"):
        return None
    at = float(q.get("answered_at") or 0)
    if time.time() - at >= DISCREPANCY_QUIET_S:
        return None
    said = q.get("answer_said") or {"change": CHANGE_OPTION, "rebuild": REBUILD_OPTION,
                                    "keep": KEEP_BUILT_OPTION}[q["status"]]
    return {"status": "decided", "note": FOLLOW_WORDS["decided"].format(ago=_ago(at), what=f"“{said}”")}


def _gap_marks(b: dict | None) -> dict:
    a = ((b or {}).get("meta") or {}).get("instrument_gap_asked")
    if not isinstance(a, dict):
        return {}
    if "version" in a and "kind" in a:
        return {str(a["kind"]): a}
    return {str(k): v for k, v in a.items() if isinstance(v, dict)}


def _gap_mark(bid: str, kind: str, mark: dict | None) -> None:
    marks = _gap_marks(db.business(bid))
    if mark is None:
        marks.pop(kind, None)
    else:
        marks[kind] = mark
    db.merge_meta(bid, instrument_gap_asked=marks or None)


def gap_of(b: dict, cur: dict | None = None) -> dict | None:
    got = _gaps(b, cur)
    return got[0] if got else None


def _gaps(b: dict, cur: dict | None = None) -> list[dict]:
    """Every gap of the current version the app asks about, in the order it asks: trigger, exit policy, line items (gap_of's words say each)."""
    out: list[dict] = []
    try:
        cur = current(b["id"]) if cur is None else cur
        if not cur:
            return out
        stage = b.get("stage")
        gap = trigger_gap(cur["family"], cur.get("params"))
        if gap and stage in GAP_STAGES:
            out.append({"kind": "trigger", "terms": gap})
        if stage in POLICY_GAP_STAGES and cur.get("exit_policy"):
            ep = exit_policy_of(b) or {}
            if ep.get("binding_status") == "draft":
                out.append({"kind": "exit_policy", "terms": _policy_terms(ep.get("missing_bindings"))})
        if stage in GAP_STAGES and LI.enabled() and not line_items_required(b):
            miss = [] if _lines_settled(b, cur) else _lines_gap(b, cur)
            if miss and not cur.get("line_items") and _regroup_replaces():
                miss = []
            if miss and (gap_state(b, cur, "line_items")[0] or _lines_wanted(b)):
                out.append({"kind": "line_items", "terms": miss})
        return out
    except Exception:
        return out


def _gap_next(b: dict, cur: dict | None = None, *, mark: bool = True) -> dict | None:
    cur = current(b["id"]) if cur is None else cur
    if not cur:
        return None
    for gap in _gaps(b, cur):
        how, q = gap_state(b, cur, gap["kind"])
        if how in ("asked", "robot"):
            return None
        if how in ("self", "dismissed") and gap["kind"] == "exit_policy" and _gap_auto_due(b, cur, gap, clear=mark):
            return {**gap, "decided": how}
        if how in ("self", "dismissed"):
            had = _gap_marks(b).get(gap["kind"])
            if mark and not (isinstance(had, dict) and had.get("version") == cur["id"] and had.get("decided") == how):
                _gap_mark(b["id"], gap["kind"], {**(had if isinstance(had, dict) and
                                                    had.get("version") == cur["id"] else {}),
                                                 "version": cur["id"], "kind": gap["kind"], "decided": how,
                                                 "decided_at": time.time(), **({"task": q} if q else {})})
            continue
        return None if _correction_on_way(b) else gap
    return None


def ask_gap(b: dict, cur: dict | None = None, *, auto: bool = True) -> dict | None:
    try:
        bid = b["id"]
        cur = current(bid) if cur is None else cur
        if auto and cur and b.get("stage") in POLICY_GAP_STAGES:
            pd = _policy_draft(b, cur)
            if pd and _revision_only({"terms": pd}):
                _app_number(b, cur)
                return None
        gap = _gap_next(b, cur) if cur else None
        if not cur or not gap:
            return None
        lines = gap["kind"] == "line_items"
        if lines and not _lines_gap_allowed():
            return None
        if gap["kind"] == "exit_policy":
            if _revision_only(gap):
                if auto:
                    _app_number(b, cur)
                return None
            if _gap_auto_due(b, cur, gap):
                if auto and not _gap_auto_held(b, cur):
                    _gap_auto(b, cur, gap)
                return None
        if gap.get("decided"):
            return None
        terms = ", ".join(gap["terms"]) or "?"
        what = FOLLOW_WORDS["gap_lines_what" if lines else
                            "gap_policy_what" if gap["kind"] == "exit_policy" else "gap_what"].format(
            terms=terms, rule=(resolve(cur["route"]) or {}).get("close_rule") or "trigger_or_h")
        out = raise_discrepancy(b, what=what, about="terms", by=APP, source="app", kind="gap", gap=gap)
        if lines and out.get("status") == "asked":
            _lines_gap_allowed(take=True)
        if out.get("status") == "asked":
            d = ((db.business(bid) or b).get("meta") or {}).get("instrument_discrepancy") or {}
            _gap_mark(bid, gap["kind"], {"version": cur["id"], "kind": gap["kind"], "at": time.time(),
                                         "task": out.get("question"), "n": d.get("n")})
        return out
    except Exception as e:
        events.emit("error", f"the app's question about the instrument's gap failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


GAP_AUTO_META = "instrument_gap_auto"


def _revision_only(gap: dict) -> bool:
    """A draft exit policy's gap is its revision alone (the app's: exit_policy.APP_KEYS)."""
    from . import exit_policy
    terms = [str(t) for t in gap.get("terms") or []]
    return bool(terms) and all(exit_policy.owner_of(t) == "app" for t in terms)


def _gap_auto_due(b: dict, cur: dict, gap: dict, *, clear: bool = True) -> bool:
    try:
        from . import exit_policy
        terms = [str(t) for t in gap.get("terms") or []]
        if gap.get("kind") != "exit_policy" or not terms or _revision_only(gap) or \
                any(exit_policy.owner_of(t) == "member" for t in terms):
            return False
        meta = (db.business(b["id"]) or b).get("meta") or {}
        mark = meta.get(GAP_AUTO_META)
        if isinstance(mark, dict) and (mark.get("version") == cur["id"] or
                                       set(terms) <= set(mark.get("missing") or [])):
            c = meta.get("instrument_correction")
            if clear and isinstance(c, dict) and c.get("auto") and \
                    not _gap_correcting(db.business(b["id"]) or b, "exit_policy"):
                db.merge_meta(b["id"], instrument_correction=None)
            return False
        return True
    except Exception:
        return False


def _gap_auto_held(b: dict, cur: dict) -> bool:
    try:
        bid = b["id"]
        fresh = db.business(bid) or b
        if discrepancy_of(fresh) or held_of(fresh) or _carrying_change(bid):
            return True
        meta = fresh.get("meta") or {}
        c = meta.get("instrument_correction")
        if isinstance(c, dict) and not c.get("auto") and _correction_on_way(fresh):
            return True
        last = meta.get("instrument_discrepancy") if isinstance(meta.get("instrument_discrepancy"), dict) else {}
        return bool(_quiet(last, cur) or _quiet(last.get("prior"), cur))
    except Exception:
        return True


NUMBERED_META = "instrument_numbered"


def _app_number(b: dict, cur: dict) -> dict | None:
    try:
        bid = b["id"]
        fresh = db.business(bid) or b
        if _carrying_change(bid):
            return None
        if ((fresh.get("meta") or {}).get(NUMBERED_META) or {}).get("version") == cur["id"]:
            return None
        d = discrepancy_of(fresh)
        if (d and not (d.get("kind") == "gap" and isinstance(d.get("gap"), dict) and
                       d["gap"].get("kind") == "exit_policy" and _revision_only(d["gap"]))) or held_of(fresh):
            return None
        db.merge_meta(bid, **{NUMBERED_META: {"version": cur["id"], "at": time.time()}})
        rec = store(fresh, _of_row(cur), source="app", chosen_by=cur.get("chosen_by") or "robot", by=APP,
                    why=FOLLOW_WORDS["numbered_why"], assessment_id=cur.get("assessment_id"),
                    override=bool(cur.get("override")), change_id=cur.get("change_id"),
                    accepted_by=cur.get("accepted_by") or "", quiet=True, renumber=True, base=cur["id"])
        if d:
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (db.now(), d["task"]))
            db.merge_meta(bid, instrument_discrepancy={**d, "status": "superseded"})
            events.state(bid, "tasks")
        _gap_mark(bid, "exit_policy", None)
        rev = ((rec.get("exit_policy") or {}).get("settings") or {}).get("policy_revision") or "?"
        events.emit("supervisor", FOLLOW_WORDS["numbered"].format(rev=rev, seq=rec["seq"]), business_id=bid)
        return rec
    except Exception as e:
        events.emit("error", f"the app could not number the exit policy: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def _gap_auto(b: dict, cur: dict, gap: dict) -> bool:
    try:
        from . import orchestrator
        terms = [str(t) for t in gap.get("terms") or []]
        bid = b["id"]
        db.merge_meta(bid, **{GAP_AUTO_META: {"version": cur["id"], "at": time.time(), "missing": terms}},
                      instrument_correction={"n": None, "version": cur["id"], "what": FOLLOW_WORDS[
                          "gap_policy_what"].format(terms=", ".join(terms)), "about": "terms", "by": APP,
                          "who": APP, "gap": {"kind": "exit_policy", "terms": terms}, "route": cur["route"],
                          "shortname": cur["shortname"], "at": time.time(), "auto": True,
                          "policy": cur.get("exit_policy")})
        rid = orchestrator.instrument_correction(db.business(bid) or b)
        if rid:
            db.merge_meta(bid, **{GAP_AUTO_META: {"version": cur["id"], "at": time.time(), "missing": terms,
                                                  "run": rid}})
        events.emit("supervisor", FOLLOW_WORDS["gap_auto"].format(terms=", ".join(terms),
                                                                  title=orchestrator.INSTRUMENT_CORRECTION_TITLE),
                    business_id=bid, run_id=rid)
        events.state(bid, "instrument")
        return True
    except Exception as e:
        events.emit("error", f"the app's own robot for the exit policy's settings failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return False


def _gap_asked(b: dict, cur: dict, kind: str) -> dict | None:
    """meta.instrument_gap_asked's mark of this kind when it is about this version (`_gap_marks`)."""
    a = _gap_marks(b).get(kind)
    return a if isinstance(a, dict) and a.get("version") == cur["id"] else None


def _gap_decided(bid: str, d: Any, decided: str, *, option: str = "") -> None:
    if not isinstance(d, dict) or d.get("kind") != "gap":
        return
    gk = (d.get("gap") or {}).get("kind") if isinstance(d.get("gap"), dict) else None
    a = _gap_marks(db.business(bid)).get(str(gk))
    if isinstance(a, dict) and a.get("version") == d.get("version"):
        _gap_mark(bid, str(gk), {**{k: v for k, v in a.items() if k != "option"}, "decided": decided,
                                 "decided_at": time.time(), **({"option": option} if option else {})})


def _gap_correcting(b: dict, kind: str) -> bool:
    c = _correction_on_way(b)
    if not c:
        return False
    if isinstance(c.get("gap"), dict) and c["gap"].get("kind") == kind:
        return True
    job = _lines_job(c)
    return kind == "line_items" and bool(job) and not _lines_main(c)


def _correction_on_way(b: dict) -> dict | None:
    try:
        c = correction_of(b)
        if not c:
            return None
        if c.get("auto"):
            rid = c.get("run_id")
            if not rid:
                return c
            r = db.q1("SELECT status FROM runs WHERE id=?", (rid,)) or {}
            return c if r.get("status") in ("queued", "running") or db.q1(
                "SELECT 1 FROM tasks WHERE run_id=? AND list='question' AND status='open' LIMIT 1", (rid,)) else None
        from . import orchestrator
        if int(c.get("runs") or 0) < orchestrator.INSTRUMENT_ASK_MAX:
            return c
        return c if db.q1("SELECT 1 FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') "
                          "LIMIT 1", (b["id"], orchestrator.INSTRUMENT_BACKFILL_ROLE)) else None
    except Exception:
        return None


def _lines_main(c: Any) -> bool:
    """The correction `c` is the member's answer to the app's question about missing line items (its own job)."""
    return isinstance(c, dict) and isinstance(c.get("gap"), dict) and c["gap"].get("kind") == "line_items"


def _lines_job(c: Any) -> dict | None:
    if _lines_main(c):
        return {"n": c.get("n"), "terms": list(c["gap"].get("terms") or []), "who": c.get("who"), "at": c.get("at")}
    job = c.get("lines") if isinstance(c, dict) else None
    return job if isinstance(job, dict) and not job.get("done") else None


def _lines_fold(b: dict, cur: dict | None) -> list[str]:
    try:
        if not cur:
            return []
        b = db.business(b["id"]) or b
        for gap in _gaps(b, cur):
            if gap["kind"] == "line_items":
                return list(gap["terms"]) if gap_state(b, cur, "line_items")[0] == "" else []
        return []
    except Exception:
        return []


def _correction_with(b: dict, new: dict, cur: dict, *, fold: bool = False) -> dict:
    try:
        live = _correction_on_way(db.business(b["id"]) or b)
        if _lines_main(new):
            if live and not _lines_main(live) and not live.get("auto"):
                job = {"n": new.get("n"), "terms": list(new["gap"].get("terms") or []), "who": new.get("who"),
                       "at": new.get("at")}
                return {**live, "lines": job, "queued_at": 0}
            return new
        job = _lines_job(live) if live else None
        if not job and fold:
            terms = _lines_fold(db.business(b["id"]) or b, cur)
            job = {"terms": terms, "fold": True, "at": new.get("at")} if terms else None
        return {**new, "lines": {k: v for k, v in job.items() if k != "done"}} if job else new
    except Exception:
        return new


def _lines_rest(b: dict, c: Any) -> dict | None:
    try:
        job = None if _lines_main(c) else _lines_job(c)
        cur = current(b["id"])
        miss = _lines_gap(b, cur) if job and cur and not _lines_settled(b, cur) else []
        if not miss:
            return None
        return {"n": job.get("n") or (c or {}).get("n"), "version": cur["id"],
                "what": FOLLOW_WORDS["gap_lines_what"].format(terms=", ".join(miss)), "about": "terms", "by": APP,
                "who": job.get("who") or (c or {}).get("who"), "gap": {"kind": "line_items", "terms": miss},
                "route": cur["route"], "shortname": cur["shortname"],
                "at": float(job.get("at") or (c or {}).get("at") or time.time())}
    except Exception:
        return None


def gap_state(b: dict, cur: dict, kind: str | None = None) -> tuple[str, Any]:
    kind = kind or (gap_of(b, cur) or {}).get("kind") or "trigger"
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    mine = isinstance(d, dict) and d.get("kind") == "gap" and d.get("version") == cur["id"] and \
        isinstance(d.get("gap"), dict) and d["gap"].get("kind") == kind
    if mine and d.get("status") == "open" and discrepancy_of(b):
        return "asked", d.get("task")
    if _gap_correcting(b, kind):
        return "robot", None
    a = _gap_asked(b, cur, kind)
    if a and a.get("decided") == "self":
        return "self", None
    if a and a.get("decided") == "dismissed":
        return "dismissed", a.get("task")
    if mine and d.get("status") == "keep":
        return "self", None
    if mine and d.get("status") == "open":
        t = db.q1("SELECT status FROM tasks WHERE id=?", (d.get("task"),)) or {}
        if t.get("status") in ("dismissed", "done"):
            return "dismissed", d.get("task")
    return "", None


def _policy_draft(b: dict, cur: dict) -> list[str]:
    try:
        if not cur.get("exit_policy"):
            return []
        ep = exit_policy_of(b) or {}
        return _policy_terms(ep.get("missing_bindings")) if ep.get("binding_status") == "draft" else []
    except Exception:
        return []


def _policy_terms(missing: Any) -> list[str]:
    from . import exit_policy
    terms = [str(t) for t in missing or []]
    rest = [t for t in terms if exit_policy.owner_of(t) != "app"]
    return rest or terms


def _proposal_settled(b: dict, status: str, who: str) -> None:
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    if not isinstance(d, dict) or d.get("kind") != "proposal" or d.get("status") not in ("open", "held"):
        return
    if d.get("task"):
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (db.now(), d["task"]))
        events.state(b["id"], "tasks")
    _settle(b["id"], d, status, who)


def _settle(bid: str, d: dict, status: str, who: str, *, said: str = "") -> None:
    db.merge_meta(bid, instrument_discrepancy={**d, "status": status, "answered_at": time.time(),
                                               "answered_by": who, **({"answer_said": said} if said else {})})


def _robot_proposal_d(d: Any) -> bool:
    return isinstance(d, dict) and d.get("kind") == "proposal" and (d.get("source") or "robot") == "robot"


def robot_proposal_waiting(b: dict) -> dict | None:
    """The robots' own proposal while it waits for the member: {question: its open question (None when it has none), card: whether it is on the Instrument tab} — None when none waits."""
    d = discrepancy_of(b)
    q = d["task"] if d and _robot_proposal_d(d) else None
    card = bool(proposal_of(b))
    return {"question": q, "card": card} if q or card else None


def _proposal_title(p: dict | None) -> str:
    """A proposal's route as people read it (title_of), else its id."""
    route = str((p or {}).get("route") or "")
    try:
        return title_of(resolve(route)) or route or "?"
    except Exception:
        return route or "?"


def withdraw_proposal(b: dict, why: Any, *, run_id: str | None, by: str = "") -> dict:
    bid = b["id"]
    errs: list[str] = []
    text = _text(errs, why, "why", WHY_MAX)
    if not errs and len(text) < WHY_MIN:
        errs.append(FOLLOW_WORDS["withdraw_why"].format(lo=WHY_MIN, hi=WHY_MAX))
    if not errs:
        _secrets(errs, [("why", text)])
    if errs:
        raise Invalid(errs)
    by = by or _robot_label()
    b = db.business(bid) or b
    meta = b.get("meta") or {}
    d = meta.get("instrument_discrepancy") if isinstance(meta.get("instrument_discrepancy"), dict) else {}
    card = proposal_of(b)
    mark = {"why": text, "by": by, "run_id": run_id, "at": time.time()}
    if _robot_proposal_d(d) and held_of(b):
        w = _held_words(d)
        if not isinstance(d.get("withdrawn"), dict):
            db.merge_meta(bid, instrument_discrepancy={**d, "withdrawn": mark})
            db.notify(bid, "warn", FOLLOW_WORDS["withdrawn_held"].format(name=b["name"], why=_clip(text, 400), **w))
            events.emit("supervisor", f"{by} withdrew the instrument proposal the member accepted (question #{w['q']}) "
                                      f"— their answer stays held: {_clip(text, 300)}", business_id=bid, run_id=run_id)
            events.state(bid, "instrument")
        return {"status": "held", "question": w["q"], "note": FOLLOW_WORDS["withdraw_held"].format(**w)}
    tid = None
    if _robot_proposal_d(d) and d.get("status") == "open" and d.get("task"):
        from .codex_runner import claim
        if claim("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
                 (FOLLOW_WORDS["withdrawn_answer"].format(why=text)[:500], db.now(), d["task"])):
            tid = d["task"]
        else:
            nb = db.business(bid) or b
            nd = (nb.get("meta") or {}).get("instrument_discrepancy")
            if held_of(nb) and _robot_proposal_d(nd) and nd.get("n") == d.get("n"):
                return withdraw_proposal(nb, text, run_id=run_id, by=by)
            card = proposal_of(nb)
    if tid:
        db.merge_meta(bid, instrument_discrepancy={**d, "status": "withdrawn", "answered_at": time.time(),
                                                   "answered_by": by, "withdrawn": mark}, instrument_proposal=None)
        events.state(bid, "tasks")
    elif card:
        db.merge_meta(bid, instrument_proposal=None)
    elif _robot_proposal_d(d) and d.get("status") in ("open", "change", "keep", "opened", "rebuild"):
        raise Invalid([FOLLOW_WORDS["withdraw_decided"].format(q=d.get("task") or "?")])
    elif d.get("kind") == "proposal" and d.get("source") == "member" and d.get("status") in ("open", "held"):
        raise Invalid([FOLLOW_WORDS["withdraw_member"].format(q=d.get("task") or "?")])
    else:
        raise Invalid([FOLLOW_WORDS["withdraw_none"]])
    p = (d.get("proposal") if tid and isinstance(d.get("proposal"), dict) else None) or card or {}
    db.notify(bid, "info", FOLLOW_WORDS["withdrawn"].format(
        name=b["name"], title=_proposal_title(p), why=_clip(text, 400),
        closed=FOLLOW_WORDS["withdrawn_closed"].format(q=tid) if tid else ""))
    events.emit("supervisor", f"{by} withdrew its instrument proposal ({p.get('route') or '?'})"
                              + (f" — question #{tid} closed" if tid else "") + f": {_clip(text, 300)}",
                business_id=bid, run_id=run_id)
    _write_files(db.business(bid) or b)
    events.state(bid, "instrument")
    return {"status": "withdrawn", **({"question": tid} if tid else {}),
            "note": FOLLOW_WORDS["withdraw_done"].format(q=tid) if tid else FOLLOW_WORDS["withdraw_card"]}


def _record_as_built(b: dict, cur: dict | None, cfg: dict, *, by: str, why: str, who: str,
                     run_id: str | None = None) -> dict:
    """The instrument corrected to what the business already does (the member approved it): a new version on no business change — nothing is rebuilt; whoever chose the instrument before still did."""
    if _short_over_built_long(b, cur, cfg.get("route")):
        raise Invalid([FOLLOW_WORDS["as_built_short"]])
    rec = store(b, cfg, source="robot", chosen_by=(cur or {}).get("chosen_by") or "robot", by=by, why=why,
                run_id=run_id, change_id=(_carrying_change(b["id"]) or {}).get("id"))
    _lines_recorded(b, cur, rec)
    if rec["violation"] and not rec["accepted_by"]:
        _ask_violation(db.business(b["id"]) or b, rec)
    old = (cur or {}).get("shortname") or "none"
    db.notify(b["id"], "info", FOLLOW_WORDS["corrected"].format(name=b["name"], old=old, new=rec["shortname"], by=by)
              + _short_suffix(cur, rec))
    return rec



APPLY_WORDS = {
    "member_only": ("applying the robot's proposal is the member's own decision — an agent opens it as a draft (then "
                    "assesses and commits it on their behalf) or dismisses it"),
    "replaced": "The robot changed its proposal since this page showed it — look at the new one first.",
    "stale": ("The instrument changed since the robot proposed this (it is version {now} now): applying it would undo "
              "that change. Open it as a draft to compare the two, or dismiss it."),
    "no_base": ("This proposal does not say which version of the instrument it was made for — open it as a draft to "
                "compare it with the current one, or dismiss it."),
    "held": "You already accepted it (question #{q}): it is applied when business change #{seq} ends.",
    "card_held": ("You accepted it (question #{q}): it is applied when business change #{seq} ends. Open it as a draft "
                  "or Dismiss cancels that."),
    "held_other": ("Your answer “{option}” to question #{q} waits for business change #{seq} to end — apply this once "
                   "it has been applied."),
    "busy": ("Business change #{seq} ({what}), which you or your agent asked for, is still {status} — one change "
             "runs at a time: apply this once it has ended, or cancel that change on the Market tab first."),
    "busy_hold": ("Business change #{seq} ({what}) is still {status} — one change runs at a time: your Apply is kept "
                  "and applied as soon as it ends."),
    "answered": "Question #{q} about this proposal was answered meanwhile — that answer decides.",
    "needs_override": "the assessor judged exactly this instrument not viable — apply it anyway only on purpose",
    "not_viable": "The assessor judged exactly this instrument **not viable** for this business ({when}). {headline}",
    "nothing": "the proposed instrument is the one in force already — nothing to apply (Dismiss puts it away)",
    "invalid": "It cannot be applied as it stands: {why}. Open it as a draft to see why, or dismiss it.",
    "said": "Applied — the instrument is now {new}{change}.",
    "said_change": " (business change #{seq} rebuilds the market for it)",
    "said_held": "Kept — business change #{seq} is {status}: your Apply is applied as soon as that change ends.",
    "event": "the member applied the robot's instrument proposal on the Instrument tab ({route})",
    "event_held": ("the member applied the robot's instrument proposal on the Instrument tab ({route}) — held until "
                   "business change #{seq} ended"),
    "ch_route": "**Route**: {old} → {new}",
    "ch_terms": "**Deployment terms**: {what}",
    "ch_obs": "**Market observations**: {what}",
    "ch_exit": "**Exit pricing and execution**: {old} → {new}",
    "ch_exit_settings": "**Exit settings**: {what}",
    "ch_lines": "**Line items** — {what}",
    "ch_paragraph": "**The robot's paragraph**: the proposal's replaces the current one",
    "ch_unbound": "unbound",
    "ch_none": "none",
}
_APPLY_OWN = ("no_proposal", "held", "held_other", "no_base", "stale", "busy", "nothing")


def _same_time(a: Any, b: Any) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-3
    except (TypeError, ValueError):
        return False


def _same_proposal(a: Any, b: Any) -> bool:
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    return (a.get("route") == b.get("route") and _without_p34(a.get("params")) == _without_p34(b.get("params"))
            and (a.get("observations") or {}) == (b.get("observations") or {})
            and (a.get("exit_policy") or {}) == (b.get("exit_policy") or {})
            and _lines_plain(a.get("line_items")) == _lines_plain(b.get("line_items")))


def _proposal_record(b: dict, p: dict | None) -> dict | None:
    """The question record (meta.instrument_discrepancy) of the robots' proposal `p` on the card while it is open or its answer is held — None when the record is another question's, or decided."""
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    if not p or not _robot_proposal_d(d) or d.get("status") not in ("open", "held"):
        return None
    return d if _same_proposal(d.get("proposal"), p) else None


def _proposal_gates(b: dict, cfg: dict | None, errs: list[str], who: str) -> tuple[dict, dict]:
    if cfg is None:
        raise Invalid(errs or [WORDS["no_route"]])
    g = grammar()
    row = g.resolve(cfg["route"])[0]
    if errs:
        na = g.cfg_not_allowed(cfg)
        raise Refused("not_allowed", na) if na else Invalid(errs)
    h = cfg["params"].get("H_days")
    sup = g.support_of(row, cfg["observations"], float(h) if h is not None else None, cfg.get("exit_policy"))
    if sup["level"] == "unsupported":
        raise Refused("unsupported", _unsupported_words(row, sup, cfg.get("exit_policy")))
    why_not = _lines_commit_refusal(b, cfg, who)
    if why_not:
        raise Refused(*why_not)
    plan = commit_plan(b, cfg)
    if plan["kind"] == "nothing":
        raise Refused("nothing", APPLY_WORDS["nothing"])
    return plan, sup


def _apply_val(v: Any) -> str:
    if v is None or v == "":
        return APPLY_WORDS["ch_unbound"]
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (int, float)):
        return js_num(v)
    return _clip(" ".join(str(v).split()), 120)


def _js_human(v: Any) -> str:
    """instrument.js human(): underscores as spaces, the first letter capital."""
    s = str(v).replace("_", " ")
    return s[:1].upper() + s[1:]


def _field_name(k: str) -> str:
    """A term's or an observation's name as the tab writes it (instrument.js nameOf: the explorer's field names)."""
    w = grammar().words or {}
    return {**(w.get("fieldNames") or {}), **(EXPLORER_WORDS.get("names") or {})}.get(k) or _js_human(k)


def _obs_label(k: str, v: Any) -> str:
    """An observation's value as the tab writes it (instrument.js label(): the explorer's value labels)."""
    if v is None or v == "":
        return APPLY_WORDS["ch_unbound"]
    return ((grammar().words or {}).get("valueLabels") or {}).get(k, {}).get(v) or _js_human(v)


def _lines_by_label(li: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in LI.lines(li):
        s = " ".join(str(raw).lstrip("- ").split())
        label, sep, text = s.partition(": ")
        out[label if sep else s] = text if sep else ""
    return out


def _apply_changes(cur: dict | None, cfg: dict) -> list[str]:
    try:
        from . import exit_policy
        w, old = APPLY_WORDS, (_of_row(cur) if cur else {})
        out: list[str] = []

        def name(route: Any) -> str:
            row = resolve(route) if route else None
            return title_of(row) if row else (f"`{route}`" if route else w["ch_none"])
        if old.get("route") != cfg.get("route"):
            out.append(w["ch_route"].format(old=name(old.get("route")), new=name(cfg.get("route"))))
        for key, words, same, val in (("params", "ch_terms", lambda x, y: _number(x) == _number(y),
                                       lambda k, v: _apply_val(v)),
                                      ("observations", "ch_obs", lambda x, y: x == y, _obs_label)):
            a, z = old.get(key) or {}, cfg.get(key) or {}
            moved = [k for k in sorted(set(a) | set(z)) if not same(a.get(k), z.get(k))]
            if moved:
                out.append(w[words].format(what="; ".join(
                    f"{_field_name(k)} {val(k, a.get(k))} → {val(k, z.get(k))}" for k in moved)))
        ox, nx = old.get("exit_policy") or {}, cfg.get("exit_policy") or {}
        if not exit_policy.same_terms(ox, nx):
            ox, nx = exit_policy.without_revision(ox) or {}, exit_policy.without_revision(nx) or {}
            so, sn = exit_policy.summary(ox or None), exit_policy.summary(nx or None)
            if so != sn:
                out.append(w["ch_exit"].format(old=so, new=sn))
            os_, ns_ = ox.get("settings") or {}, nx.get("settings") or {}
            moved = [k for k in dict.fromkeys([*os_, *ns_]) if os_.get(k) != ns_.get(k)]
            if moved:
                out.append(w["ch_exit_settings"].format(what="; ".join(
                    f"{exit_policy.label(k)} {_apply_val(os_.get(k))} → {_apply_val(ns_.get(k))}" for k in moved[:8])
                    + (" …" if len(moved) > 8 else "")))
        lo, ln = _lines_plain(old.get("line_items")), _lines_plain(cfg.get("line_items"))
        if lo != ln:
            if not lo or not ln:
                out.append(w["ch_lines"].format(what=f"{LI.summary(lo) or w['ch_none']} → "
                                                     f"{LI.summary(ln) or w['ch_none']}"))
            else:
                a, z = _lines_by_label(lo), _lines_by_label(ln)
                for k in dict.fromkeys([*a, *z]):
                    if k != "Rule id" and a.get(k) != z.get(k):
                        out.append(w["ch_lines"].format(what=f"{k}: {_clip(a.get(k) or w['ch_none'], 240)} → "
                                                             f"{_clip(z.get(k) or w['ch_none'], 240)}"))
        if not out and (old.get("paragraph") or "") != (cfg.get("paragraph") or ""):
            out.append(w["ch_paragraph"])
        return out
    except Exception:
        return []


def apply_state(b: dict, p: dict | None = None) -> dict:
    from . import business_change
    bid = b["id"]
    out: dict[str, Any] = {"code": "", "why": "", "busy_words": "", "changes": [], "plan": "", "plan_words": "",
                           "cfg": None, "d": None, "hold": False, "assessment": None, "needs_override": False,
                           "held": ""}
    p = p if p is not None else proposal_of(b)
    if not p:
        return {**out, "code": "no_proposal", "why": WORDS["no_proposal"]}
    try:
        cur = current(bid)
        d = _proposal_record(b, p)
        out["d"] = d
        held = held_of(b)
        if held:
            hw = _held_words(held)
            if d is not None and d.get("status") == "held":
                return {**out, "code": "held", "why": APPLY_WORDS["held"].format(**hw),
                        "held": APPLY_WORDS["card_held"].format(**hw)}
            return {**out, "code": "held_other", "why": APPLY_WORDS["held_other"].format(**hw)}
        base = p.get("base") if p.get("base") is not None else (d or {}).get("version")
        if base is None:
            return {**out, "code": "no_base", "why": APPLY_WORDS["no_base"]}
        if not cur or base != cur["id"]:
            return {**out, "code": "stale", "why": APPLY_WORDS["stale"].format(now=(cur or {}).get("seq") or "?")}
        cfg, errs = proposal_cfg(b, p)
        out["cfg"] = cfg
        try:
            plan, sup = _proposal_gates(b, cfg, errs, caller.MEMBER)
        except Refused as e:
            return {**out, "code": e.code, "why": e.text if e.code in _APPLY_OWN else
                    APPLY_WORDS["invalid"].format(why=str(e.text).rstrip(". "))}
        except Invalid as e:
            return {**out, "code": "invalid", "why": APPLY_WORDS["invalid"].format(
                why="; ".join(e.errors[:3]).rstrip(". "))}
        words = plan["words"]
        row = resolve(cfg["route"]) or {}
        if sup["level"] == "testing" and plan["kind"] in ("change", "record", "terms"):
            words += " " + WORDS_UI["testing_commit"].format(note=sup.get("note") or "")
        if row.get("base") == "short.cover" and plan["kind"] in ("change", "record"):
            words += " " + WORDS_UI["short_commit"]
        a = assessment_for(b, cfg)
        out.update(plan=plan["kind"], plan_words=words.strip(), changes=_apply_changes(cur, cfg), assessment=a,
                   needs_override=bool(a and a["verdict"] == "not_viable"))
        busy = plan.get("busy")
        if busy:
            status = business_change.STATUS_WORDS.get(busy.get("status"), busy.get("status") or "running").lower()
            what = business_change.KIND_WORDS.get(busy.get("kind"), busy.get("kind") or "")
            t = db.q1("SELECT status FROM tasks WHERE id=?", ((d or {}).get("task"),)) if d else None
            hold = bool(d and d.get("status") == "open" and (t or {}).get("status") == "open")
            waits = (_cap(busy.get("words") or "") if busy.get("kind") in business_change.INTERNAL_KINDS else
                     APPLY_WORDS["busy"].format(seq=busy["seq"], what=what, status=status))
            out.update(code="busy", hold=hold, busy_words=waits,
                       why=APPLY_WORDS["busy_hold"].format(seq=busy["seq"], what=what, status=status) if hold
                       else waits)
        return out
    except Exception as e:
        return {**out, "code": "invalid", "why": APPLY_WORDS["invalid"].format(why=_clip(str(e), 200))}


def apply_view(b: dict, p: dict) -> dict:
    st = apply_state(b, p)
    can = st["code"] == "" or (st["code"] == "busy" and st["hold"])
    a = st["assessment"] if st["needs_override"] else None
    return {"can": can, "code": st["code"], "why": "" if can else st["why"], "note": st["why"] if can else "",
            "changes": st["changes"], "plan_words": st["plan_words"], "held": st["held"],
            "needs_override": st["needs_override"],
            "verdict": APPLY_WORDS["not_viable"].format(when=_ago(a["created_at"]),
                                                       headline=(a.get("doc") or {}).get("headline") or "").strip()
            if a else "",
            "draft": bool(draft_of(b))}


_apply_guard = threading.Lock()
_apply_locks: dict[str, threading.Lock] = {}


def _apply_lock(bid: str) -> threading.Lock:
    """One Apply of a business's proposal at a time (two tabs, a double click): the second reads what the first did."""
    with _apply_guard:
        if len(_apply_locks) > 2000:
            _apply_locks.clear()
        return _apply_locks.setdefault(bid, threading.Lock())


def apply_proposal(b: dict, who: str, *, at: Any = None, override: bool = False) -> dict:
    from . import business_change
    from .codex_runner import claim
    bid = b["id"]
    if not caller.is_member(who):
        raise Refused("member_only", APPLY_WORDS["member_only"])
    with _apply_lock(bid):
        b = db.business(bid) or b
        p = proposal_of(b)
        if not p:
            raise Refused("no_proposal", WORDS["no_proposal"])
        if at is not None and not _same_time(p.get("at"), at):
            raise Refused("replaced", APPLY_WORDS["replaced"])
        st = apply_state(b, p)
        code = st["code"]
        if code and not (code == "busy" and st["hold"]):
            raise Refused(code, st["why"])
        if st["needs_override"] and not override:
            raise Refused("needs_override", APPLY_WORDS["needs_override"])
        d, task = st["d"], None
        if d and d.get("status") == "open" and d.get("task"):
            if claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=0, updated_at=? "
                     "WHERE id=? AND status='open'", (APPROVE_OPTION, who, time.time(), d["task"])):
                task = d["task"]
                events.state(bid, "tasks")
            elif (db.q1("SELECT status FROM tasks WHERE id=?", (d["task"],)) or {}).get("status") == "answered":
                raise Refused("answered", APPLY_WORDS["answered"].format(q=d["task"]))

        def reopen() -> None:
            if task and claim("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, updated_at=? WHERE id=? "
                              "AND status='answered'", (time.time(), task)):
                events.state(bid, "tasks")

        def held() -> dict:
            _hold(db.business(bid) or b, d, "approve", who)
            act = business_change.active(bid) or {}
            status = business_change.STATUS_WORDS.get(act.get("status"), act.get("status") or "running").lower()
            events.emit("user", APPLY_WORDS["event_held"].format(route=p.get("route"), seq=act.get("seq") or "?"),
                        business_id=bid)
            _write_files(db.business(bid) or b)
            events.state(bid, "instrument")
            return {"status": "held", "said": APPLY_WORDS["said_held"].format(seq=act.get("seq") or "?",
                                                                              status=status),
                    "plan": st["plan"], "change_id": None, "version": None}
        if code == "busy":
            if not task:
                raise Refused("busy", st["busy_words"])
            return held()
        try:
            out = _approve(b, d, p, who, assessment=st["assessment"], override=override)
        except Refused as e:
            if e.code == "busy" and task:
                return held()
            reopen()
            raise
        except Invalid:
            reopen()
            raise
        events.emit("user", APPLY_WORDS["event"].format(route=p.get("route")), business_id=bid)
        _write_files(db.business(bid) or b)
        events.state(bid, "instrument")
        c = business_change.get(out["change_id"]) if out.get("change_id") else None
        return {"status": "applied", "plan": out["plan"], "change_id": out["change_id"],
                "version": (out.get("version") or {}).get("seq"),
                "said": APPLY_WORDS["said"].format(new=(out.get("version") or {}).get("shortname") or "?",
                                                   change=APPLY_WORDS["said_change"].format(seq=c["seq"]) if c else "")}


def _approve(b: dict, d: dict | None, p: dict | None, who: str, *, assessment: dict | None = None,
             override: bool = False) -> dict:
    from . import business_change
    bid = b["id"]
    cur = current(bid)
    cfg, errs = proposal_cfg(b, p or {})
    plan, _sup = _proposal_gates(b, cfg, errs, who)
    nv = bool(assessment and assessment.get("verdict") == "not_viable")
    out = _commit(b, cfg, who, plan, why=str((p or {}).get("why") or (d or {}).get("what") or ""),
                  assessment_id=(assessment or {}).get("id"), override=bool(override and nv), not_viable=nv,
                  draft=False, base=(cur or {}).get("id"))
    if d:
        _settle(bid, d, "change", who)
    db.merge_meta(bid, instrument_proposal=None)
    c = business_change.get(out["change_id"]) if out.get("change_id") else None
    db.notify(bid, "info", FOLLOW_WORDS["approved"].format(
        name=b["name"], new=out["version"]["shortname"],
        change=f" — business change #{c['seq']} rebuilds the market for it" if c else ""))
    return out


HELD_OPTIONS = {"approve": APPROVE_OPTION, "rebuild": REBUILD_OPTION}


def held_of(b: dict) -> dict | None:
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    if isinstance(d, dict) and d.get("status") == "held" and isinstance(d.get("held"), dict):
        return d
    return None


def _held_words(d: dict) -> dict:
    h = d.get("held") or {}
    return {"q": h.get("task") or d.get("task") or "?",
            "option": h.get("said") or HELD_OPTIONS.get(h.get("option"), "?"), "seq": h.get("seq") or "?"}


def _hold(b: dict, d: dict, option: str, who: str, *, said: str = "") -> None:
    from . import business_change
    bid = b["id"]
    act = business_change.active(bid) or {}
    status = business_change.STATUS_WORDS.get(act.get("status"), act.get("status") or "running").lower()
    words = said or HELD_OPTIONS[option]
    nd = {**d, "status": "held", "held": {"option": option, "who": who, "at": time.time(), "task": d.get("task"),
                                          "change": act.get("id"), "seq": act.get("seq"),
                                          **({"said": said} if said else {})}}
    db.merge_meta(bid, instrument_discrepancy=nd)
    db.notify(bid, "info", FOLLOW_WORDS["held"].format(name=b["name"], option=words,
                                                       seq=act.get("seq") or "?", status=status))
    events.emit("supervisor", f"the member's answer to question #{d.get('task')} (“{words}”) is held "
                              f"until business change #{act.get('seq') or '?'} ended", business_id=bid)


def _apply_held(b: dict) -> str | None:
    from . import business_change
    bid = b["id"]
    b = db.business(bid) or b
    d = held_of(b)
    if not d:
        return None
    h, w = d["held"], _held_words(d)
    act = business_change.active(bid)
    if act and not (h.get("option") == "approve" and act.get("kind") == "instrument" and act["status"] == "waiting") \
            and not _replaceable(bid, h.get("who") or caller.MEMBER, act):
        if act.get("id") != h.get("change"):
            db.merge_meta(bid, instrument_discrepancy={**d, "held": {**h, "change": act["id"], "seq": act["seq"]}})
        return None
    cur = current(bid)
    if not cur or cur["id"] != d.get("version"):
        db.merge_meta(bid, instrument_discrepancy={**d, "status": "superseded", "answered_at": time.time(),
                                                   "answered_by": h.get("who") or caller.MEMBER})
        db.notify(bid, "info", FOLLOW_WORDS["held_moot"].format(name=b["name"], now=(cur or {}).get("shortname")
                                                                or "none", **w))
        events.state(bid, "instrument")
        return "moot"
    who = h.get("who") or caller.MEMBER
    try:
        if h.get("option") == "approve":
            _approve(b, d, d.get("proposal") if isinstance(d.get("proposal"), dict) else None, who)
        elif _file_conform(b, cur, d, who, hold=True):
            _settle(bid, d, "rebuild", who, said=h.get("said") or "")
        else:
            return None
    except Refused as e:
        if e.code == "busy":
            return None
        why = str(e)
    except Invalid as e:
        why = "; ".join(getattr(e, "errors", None) or [str(e)])
    else:
        events.emit("supervisor", FOLLOW_WORDS["held_applied"].format(name=b["name"], **w), business_id=bid)
        _write_files(db.business(bid) or b)
        events.state(bid, "instrument")
        return "applied"
    b = db.business(bid) or b
    nd = {k: v for k, v in d.items() if k != "held"}
    db.merge_meta(bid, instrument_discrepancy={**nd, "status": "open", "task": _ask_discrepancy(b, cur, nd)})
    db.notify(bid, "warn", FOLLOW_WORDS["held_failed"].format(name=b["name"], why=_clip(why, 400), **w))
    events.state(bid, "instrument")
    return "failed"


def _file_conform(b: dict, cur: dict, d: dict, who: str, *, hold: bool = False) -> dict | None:
    from . import business_change, prompts
    row = resolve(cur["route"])
    summary = FOLLOW_WORDS["conform_summary"].format(title=title_of(row), route=cur["route"], by=d.get("by") or "",
                                                     what=_clip(d.get("what"), 900))
    entry = "assemble" if d.get("about") == "terms" else None
    replace = _replaceable(b["id"], who)
    if replace:
        entry = _entry_carrying(db.business(b["id"]) or b, replace, entry)
    try:
        c = business_change.request(b, {"summary": _clip(summary, business_change.SUMMARY_MAX), "kind": "instrument",
                                        **({"start": "now"} if _external(who) else {})},
                                    who, internal=True, entry=entry, start=False, replace=replace)
    except business_change.Busy as e:
        if not hold:
            db.notify(b["id"], "warn", FOLLOW_WORDS["conform_busy"].format(name=b["name"], seq=e.change["seq"]))
        return None
    except business_change.Invalid as e:
        raise Invalid(e.errors) from None
    db.merge_meta(b["id"], instrument_conform={"change_id": c["id"], "version": cur["id"], "at": time.time(),
                                               "what": _clip(d.get("what"), 900), "about": d.get("about"),
                                               "exit_marked": True})
    from . import execution
    execution.redo_exit(db.business(b["id"]) or b, "conform", str(d.get("what") or ""), change=c)
    _note_change(b["id"], c, cur["route"], cur["route"], terms=(d.get("about") == "terms"), conform=True)
    if _external(who):
        _investigation_moot(b, c)
    business_change.try_start(business_change.get(c["id"]))
    c = business_change.get(c["id"]) or c
    db.notify(b["id"], "info", FOLLOW_WORDS["conform_filed"].format(
        name=b["name"], seq=c["seq"], stage=prompts.STAGE_TITLES.get(c.get("entry_stage") or "discover", "Discover")))
    return c


def _discrepancy_answer(task: dict, answer: str) -> bool:
    """The member's answer to a discrepancy question (_ask_discrepancy)."""
    b = db.business(task["business_id"])
    if not b:
        return True
    bid = b["id"]
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"the instrument question is the member's — {who}'s answer is not acted on",
                    business_id=bid)
        return True
    d = (b.get("meta") or {}).get("instrument_discrepancy")
    cur = current(bid)
    if not isinstance(d, dict) or str(task.get("ref") or "") != f"{DISCREPANCY_REF}{d.get('n')}" \
            or d.get("status") != "open" or not cur or cur["id"] != d.get("version"):
        return True
    if d.get("kind") == "conflict":
        return _conflict_answer(b, task, answer, d, cur, who)
    said = _option_key(answer)
    proposal = d.get("kind") == "proposal"
    recheck = d.get("kind") == "mismatch" and isinstance(d.get("recheck"), dict) and isinstance(d.get("proposal"), dict)
    gapq = d.get("kind") == "gap"
    gap = d.get("gap") if isinstance(d.get("gap"), dict) else {}
    yes, no = ((APPROVE_OPTION, KEEP_BUILT_OPTION) if proposal or recheck else
               ((BIND_ROBOT_OPTION, _bind_self_option(gap.get("terms"))) if gap.get("kind") == "exit_policy" else
                (LINES_ROBOT_OPTION, LINES_SELF_OPTION) if gap.get("kind") == "line_items" else
                (GAP_ROBOT_OPTION, GAP_SELF_OPTION)) if gapq else (CHANGE_OPTION, REBUILD_OPTION))
    picked = no
    if gap.get("kind") == "exit_policy" and said in {_option_key(o) for o in BIND_SELF_OPTIONS}:
        picked = next(o for o in BIND_SELF_OPTIONS if _option_key(o) == said)
        said = _option_key(no)
    if said not in (_option_key(yes), _option_key(no)):
        dec = read_typed(b, task, answer, [yes, no])
        if dec and dec[0] == "option":
            said = _option_key(dec[1])
            db.notify(bid, "info", WORDS["typed_read"].format(name=b["name"], said=_clip(answer, 300), option=dec[1]))
            events.emit("supervisor", f"the member's typed answer to the instrument question was read as “{dec[1]}”: "
                                      f"{_clip(answer, 300)}", business_id=bid)
        else:
            asked = _typed_proposal(b, task, answer, cur, dec[1]) if dec and dec[0] == "propose" else None
            if isinstance(asked, dict):
                db.notify(bid, "info", FOLLOW_WORDS["typed_proposed"].format(name=b["name"], q=asked["question"]))
                return True
            why = dec[1] if dec and dec[0] == "ask" else asked if isinstance(asked, str) else ""
            db.notify(bid, "info", FOLLOW_WORDS["typed"].format(name=b["name"], a=yes, b=no)
                      + (f" ({_clip(why, 300)})" if why else ""))
            db.merge_meta(bid, instrument_discrepancy={**d, "task": _ask_discrepancy(b, cur, d)})
            return True
    p = d.get("proposal") if isinstance(d.get("proposal"), dict) else None
    try:
        if gapq:
            if said == _option_key(no):
                _settle(bid, d, "keep", who)
                _gap_decided(bid, d, "self", option=picked)
                psub = _policy_gap_sub(gap.get("terms")) if gap.get("kind") == "exit_policy" else ""
                if psub == "_agent" and picked == BIND_SELF_OPTION:
                    psub = "_old" + psub
                db.notify(bid, "info", FOLLOW_WORDS["gap_policy_self" + psub
                                                    if gap.get("kind") == "exit_policy" else
                                                    "gap_lines_self" if gap.get("kind") == "line_items" else
                                                    "gap_self"].format(name=b["name"],
                                                                       mine=_policy_gap_mine(gap.get("terms"))))
            else:
                _settle(bid, d, "change", who)
                _gap_decided(bid, d, "robot")
                db.merge_meta(bid, instrument_correction=_correction_with(b, {
                    "n": d["n"], "version": cur["id"], "what": d.get("what"), "about": "terms", "by": d.get("by"),
                    "who": who, "gap": gap, "route": cur["route"], "shortname": cur["shortname"], "at": time.time(),
                    **({"policy": cur.get("exit_policy")} if gap.get("kind") == "exit_policy" else {})}, cur))
                from . import orchestrator
                orchestrator.instrument_correction(db.business(bid) or b)
                db.notify(bid, "info", FOLLOW_WORDS["gap_lines_correcting" if gap.get("kind") == "line_items" else
                                                    "gap_correcting"].format(
                    name=b["name"], title=orchestrator.INSTRUMENT_CORRECTION_TITLE))
        elif proposal:
            if said == _option_key(no):
                _settle(bid, d, "keep", who)
                db.merge_meta(bid, instrument_proposal=None)
                db.notify(bid, "info", FOLLOW_WORDS["kept"].format(name=b["name"], route=(p or {}).get("route") or "?"))
            else:
                try:
                    _approve(b, d, p, who)
                except Refused as e:
                    if e.code != "busy":
                        raise
                    _hold(b, d, "approve", who)
        elif recheck and said == _option_key(no):
            _settle(bid, d, "keep", who)
            db.notify(bid, "info", FOLLOW_WORDS["recheck_kept"].format(
                name=b["name"], old=cur["shortname"], new=_proposal_title(p)))
        elif said == _option_key(no):
            if _file_conform(b, cur, d, who, hold=True):
                _settle(bid, d, "rebuild", who)
            else:
                _hold(b, d, "rebuild", who)
        elif p and _short_over_built_long(b, cur, p.get("route")):
            _settle(bid, d, "keep", who)
            db.notify(bid, "warn", FOLLOW_WORDS["proposal_short_late"].format(
                name=b["name"], short=title_of(resolve(p.get("route")))))
        elif p:
            _settle(bid, d, "change", who)
            _record_as_built(b, cur, {k: p.get(k) for k in CONFIG_KEYS}, by=d.get("by") or _robot_label(),
                             why=_clip(str(p.get("why") or d.get("what") or ""), WHY_MAX), who=who,
                             run_id=d.get("run_id") if recheck else None)
        else:
            _settle(bid, d, "change", who)
            corr = _correction_with(b, {"n": d["n"], "version": cur["id"], "what": d.get("what"),
                                        "about": d.get("about"), "by": d.get("by"), "who": who, "at": time.time(),
                                        "found": {"at": d.get("at"), "run_id": d.get("run_id"),
                                                  "source": d.get("source"), "review": d.get("review"),
                                                  "q": d.get("task")}},
                                    cur, fold=True)
            db.merge_meta(bid, instrument_correction=corr)
            from . import orchestrator
            orchestrator.instrument_correction(db.business(bid) or b)
            db.notify(bid, "info", FOLLOW_WORDS["correcting"].format(
                name=b["name"], title=orchestrator.INSTRUMENT_CORRECTION_TITLE, change=CHANGE_OPTION)
                + (" " + FOLLOW_WORDS["correcting_lines"] if _lines_job(corr) else ""))
    except (Invalid, Refused) as e:
        why = "; ".join(getattr(e, "errors", None) or [str(e)])
        db.notify(bid, "warn", FOLLOW_WORDS["approve_failed"].format(name=b["name"], why=_clip(why, 400)))
    _write_files(db.business(bid) or b)
    events.state(bid, "instrument")
    return True


def _conflict_answer(b: dict, task: dict, answer: str, d: dict, cur: dict, who: str) -> bool:
    """The member's answer to a CONFLICT (the business disagrees with itself: _ask_discrepancy)."""
    bid = b["id"]
    opts = _conflict_options(d)
    key = _conflict_key(answer, opts)
    if not key:
        dec = read_typed(b, task, answer, [label for label, _k in opts])
        if dec and dec[0] == "option":
            key = _conflict_key(dec[1], opts)
            if key:
                db.notify(bid, "info", WORDS["typed_read"].format(name=b["name"], said=_clip(answer, 300),
                                                                  option=dec[1]))
        if not key:
            asked = _typed_proposal(b, task, answer, cur, dec[1]) if dec and dec[0] == "propose" else None
            if isinstance(asked, dict):
                db.notify(bid, "info", FOLLOW_WORDS["typed_proposed"].format(name=b["name"], q=asked["question"]))
                return True
            why = dec[1] if dec and dec[0] == "ask" else asked if isinstance(asked, str) else ""
            db.notify(bid, "info", FOLLOW_WORDS["conflict_typed"].format(
                name=b["name"], options=" or ".join(f"“{label}”" for label, _k in opts))
                + (f" ({_clip(why, 300)})" if why else ""))
            db.merge_meta(bid, instrument_discrepancy={**d, "task": _ask_discrepancy(b, cur, d)})
            return True
    try:
        if key == "record":
            if _file_conform(b, cur, d, who, hold=True):
                _settle(bid, d, "rebuild", who, said=FOLLOW_RECORD_OPTION)
            else:
                _hold(b, d, "rebuild", who, said=FOLLOW_RECORD_OPTION)
        else:
            part = next((p for p in d.get("parts") or [] if p.get("part") == key), {"part": key})
            _settle(bid, d, "change", who, said=FOLLOW_PART_OPTION.format(rule=PART_RULE_WORDS.get(key, key)))
            corr = _correction_with(b, {"n": d["n"], "version": cur["id"], "what": d.get("what"),
                                        "about": d.get("about"), "by": d.get("by"), "who": who, "at": time.time(),
                                        "route": cur["route"], "then_conform": True, "found_at": d.get("at"),
                                        "rule": {"part": key, "files": list(part.get("files") or []),
                                                 "rule": part.get("rule") or ""}}, cur)
            db.merge_meta(bid, instrument_correction=corr)
            from . import orchestrator
            orchestrator.instrument_correction(db.business(bid) or b)
            db.notify(bid, "info", FOLLOW_WORDS["conflict_correcting"].format(
                name=b["name"], title=orchestrator.INSTRUMENT_CORRECTION_TITLE, rule=PART_RULE_WORDS.get(key, key),
                option=FOLLOW_PART_OPTION.format(rule=PART_RULE_WORDS.get(key, key))))
    except (Invalid, Refused) as e:
        why = "; ".join(getattr(e, "errors", None) or [str(e)])
        db.notify(bid, "warn", FOLLOW_WORDS["approve_failed"].format(name=b["name"], why=_clip(why, 400)))
    _write_files(db.business(bid) or b)
    events.state(bid, "instrument")
    return True


def _reask_conflict(b: dict) -> bool:
    bid = b["id"]
    try:
        d = discrepancy_of(b)
        if not d or d.get("kind") != "mismatch" or "parts" in d or isinstance(d.get("proposal"), dict) \
                or isinstance(d.get("recheck"), dict) or held_of(b):
            return False
        cur = current(bid)
        if not cur or cur["id"] != d.get("version"):
            return False
        parts = _derive_parts(d.get("what"))
        if not _is_conflict(parts):
            with db._write_lock:
                fresh = ((db.business(bid) or {}).get("meta") or {}).get("instrument_discrepancy")
                if isinstance(fresh, dict) and fresh.get("n") == d.get("n") and fresh.get("status") == "open" \
                        and "parts" not in fresh:
                    db.merge_meta(bid, instrument_discrepancy={**fresh, "parts": []})
            return False
        n = int(((db.business(bid) or b).get("meta") or {}).get("instrument_discrepancy_n") or 0) + 1
        from .codex_runner import claim
        if not claim("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (db.now(), d["task"])):
            return False
        nd = {**{k: v for k, v in d.items() if k != "task"}, "n": n, "kind": "conflict", "parts": parts,
              "parts_by": "app", "follows": [], "reasked": {"q": d["task"], "at": time.time()}}
        try:
            nd["task"] = _ask_discrepancy(db.business(bid) or b, cur, nd)
        except Exception:
            db.x("UPDATE tasks SET status='open', updated_at=? WHERE id=? AND status='dismissed'",
                 (db.now(), d["task"]))
            raise
        try:
            db.merge_meta(bid, instrument_discrepancy=nd, instrument_discrepancy_n=n)
        except Exception:
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                 (db.now(), nd["task"]))
            db.x("UPDATE tasks SET status='open', updated_at=? WHERE id=? AND status='dismissed'",
                 (db.now(), d["task"]))
            raise
        db.x("UPDATE tasks SET answer=?, updated_at=? WHERE id=?",
             (FOLLOW_WORDS["conflict_reasked_answer"].format(q=nd["task"])[:500], db.now(), d["task"]))
        db.notify(bid, "info", FOLLOW_WORDS["conflict_reasked"].format(name=b["name"], old=d["task"], q=nd["task"]))
        events.emit("supervisor", f"question #{d['task']} is asked again as #{nd['task']}: its finding names parts of "
                                  f"the business that disagree with each other ({', '.join(p['part'] for p in parts)})",
                    business_id=bid)
        _write_files(db.business(bid) or b)
        events.state(bid, "tasks")
        events.state(bid, "instrument")
        return True
    except Exception as e:
        events.emit("error", f"the instrument question could not be asked again as a conflict: {type(e).__name__}: "
                             f"{e}", business_id=bid)
        return False


def _conform_exit(b: dict) -> bool:
    bid = b["id"]
    try:
        note = (b.get("meta") or {}).get("instrument_conform")
        if not isinstance(note, dict) or note.get("exit_marked") or not note.get("change_id"):
            return False
        c = conform_of(b)
        if not c:
            return False
        from . import execution
        execution.redo_exit(db.business(bid) or b, "conform", str(note.get("what") or ""), change=c)
        with db._write_lock:
            fresh = ((db.business(bid) or {}).get("meta") or {}).get("instrument_conform")
            if isinstance(fresh, dict) and fresh.get("change_id") == note.get("change_id") and \
                    not fresh.get("exit_marked"):
                db.merge_meta(bid, instrument_conform={**fresh, "exit_marked": True})
        return True
    except Exception as e:
        events.emit("error", f"the exit of the rebuild to follow the instrument could not be marked: "
                             f"{type(e).__name__}: {e}", business_id=bid)
        return False


def _conform_after(b: dict, c: dict) -> None:
    bid = b["id"]
    try:
        cur = current(bid)
        if not cur:
            return
        d = (b.get("meta") or {}).get("instrument_discrepancy")
        if not isinstance(d, dict) or d.get("n") != c.get("n"):
            d = {"n": c.get("n"), "kind": "conflict", "what": c.get("what"), "about": c.get("about"),
                 "by": c.get("by"), "source": "member", "status": "change"}
        part = (c.get("rule") or {}).get("part")
        rule = PART_RULE_WORDS.get(part, "the rule chosen")
        said = FOLLOW_PART_OPTION.format(rule=rule)
        d2 = {**d, "version": cur["id"], "about": "terms" if cur["route"] == c.get("route") else "route",
              "what": FOLLOW_WORDS["conflict_conform_what"].format(rule=rule, by=d.get("by") or "the robot",
                                                                   what=_clip(c.get("what") or d.get("what"), 700))}
        who = c.get("who") or caller.MEMBER
        if _file_conform(b, cur, d2, who, hold=True):
            _settle(bid, d2, "rebuild", who, said=said)
        else:
            _hold(db.business(bid) or b, d2, "rebuild", who, said=said)
    except (Invalid, Refused) as e:
        why = "; ".join(getattr(e, "errors", None) or [str(e)])
        db.notify(bid, "warn", FOLLOW_WORDS["approve_failed"].format(name=b.get("name") or "", why=_clip(why, 400)))
    except Exception as e:
        events.emit("error", f"the rebuild after the instrument's correction could not be filed: {type(e).__name__}: "
                             f"{e}", business_id=bid)


def _short_over_built_long(b: dict, cur: dict | None, route: Any) -> bool:
    row = resolve(route) if route else None
    return bool(row and row["base"] == "short.cover" and (cur or {}).get("base") != "short.cover"
                and _built_long(db.business(b["id"]) or b))


def _short_suffix(before: dict | None, rec: dict | None) -> str:
    """What the member's notice of a correction adds when it recorded a short over a long instrument: its fits wait."""
    if rec and rec.get("base") == "short.cover" and (before or {}).get("base") != "short.cover":
        return " " + FOLLOW_WORDS["short_corrected"]
    return ""


def close_told_correction(b: dict) -> bool:
    try:
        c = (b.get("meta") or {}).get("instrument_correction")
        if not isinstance(c, dict) or not c.get("short_told") or c.get("about") == "terms":
            return False
        db.merge_meta(b["id"], instrument_correction=_lines_rest(b, c))
        _write_files(db.business(b["id"]) or b)
        events.state(b["id"], "instrument")
        return True
    except Exception:
        return False


def _correction_lines_recorded(b: dict, before: dict | None, rec: dict | None) -> bool:
    try:
        c = ((db.business(b["id"]) or b).get("meta") or {}).get("instrument_correction")
        if not isinstance(c, dict) or _lines_main(c) or not isinstance(c.get("lines"), dict):
            return False
        if not rec or not _only_lines(before, _of_row(rec)):
            return False
        _write_files(db.business(b["id"]) or b)
        events.state(b["id"], "instrument")
        return True
    except Exception:
        return False


def correction_done(b: dict, before: dict | None, rec: dict | None, *, by: str = "") -> None:
    bid = b["id"]
    c = ((db.business(bid) or b).get("meta") or {}).get("instrument_correction")
    told = isinstance(c, dict) and bool(c.get("short_told"))
    then = isinstance(c, dict) and bool(c.get("then_conform")) and not c.get("auto") and not told
    db.merge_meta(bid, instrument_correction=_lines_rest(db.business(bid) or b, c))
    if then:
        rule = PART_RULE_WORDS.get((c.get("rule") or {}).get("part"), "the rule chosen")
        if rec:
            db.notify(bid, "info", FOLLOW_WORDS["conflict_recorded"].format(
                name=b["name"], rule=rule, old=(before or {}).get("shortname") or "none", new=rec["shortname"],
                by=by or _robot_label()) + _short_suffix(before, rec))
        else:
            db.notify(bid, "info", FOLLOW_WORDS["conflict_recorded_same"].format(
                name=b["name"], rule=rule, new=(before or {}).get("shortname") or "?"))
    elif isinstance(c, dict) and c.get("auto"):
        if rec:
            from . import exit_policy
            db.notify(bid, "info", FOLLOW_WORDS["gap_auto_done"].format(
                name=b["name"], new=exit_policy.summary(rec.get("exit_policy")), seq=rec["seq"]))
    elif rec:
        db.notify(bid, "info", FOLLOW_WORDS["corrected"].format(
            name=b["name"], old=(before or {}).get("shortname") or "none", new=rec["shortname"],
            by=by or _robot_label()) + _short_suffix(before, rec))
    elif not rec and not told:
        db.notify(bid, "info", FOLLOW_WORDS["corrected_same"].format(
            name=b["name"], new=(before or {}).get("shortname") or "?", rebuild=REBUILD_OPTION))
    _write_files(db.business(bid) or b)
    events.state(bid, "instrument")
    if then:
        _conform_after(db.business(bid) or b, c)



def finding_since(bid: str, found: Any) -> list[dict]:
    try:
        at = float(found.get("at") or 0) if isinstance(found, dict) else 0.0
        if at <= 0:
            return []
        rows = db.q("SELECT id, title, status, started_at, ended_at, summary FROM runs WHERE business_id=? AND "
                    "kind='main' AND started_at > ? ORDER BY started_at, rowid", (bid, at))
        return [dict(r) for r in rows if r["id"] != found.get("run_id")]
    except Exception:
        return []


def _utc_words(ts: Any) -> str:
    try:
        return time.strftime("on %Y-%m-%d at %H:%M UTC", time.gmtime(float(ts))) if ts else ""
    except (TypeError, ValueError, OverflowError):
        return ""


def _runs_words(rc: dict) -> str:
    runs = [r for r in (rc or {}).get("runs") or [] if isinstance(r, dict)]
    said = []
    for r in runs:
        w = f"“{_clip(str(r.get('title') or 'a run'), 120)}”"
        when = _utc_words(r.get("started_at"))
        said.append(f"{w} (started {when[3:]})" if when else w)
    more = int((rc or {}).get("n_runs") or len(runs)) - len(runs)
    if not said:
        return f"{more} runs"
    return "; ".join(said) + (f"; and {more} more" if more > 0 else "")


def _stale_correction(b: dict, cur: dict | None, cfg: dict) -> list[dict]:
    try:
        if not cur:
            return []
        c = correction_of(db.business(b["id"]) or b) or {}
        if c.get("auto") or isinstance(c.get("gap"), dict) or not isinstance(c.get("found"), dict):
            return []
        a = _of_row(cur)
        if difference(a, {**cfg, "line_items": a.get("line_items")}) not in ("route", "terms"):
            return []
        return finding_since(b["id"], c["found"])
    except Exception:
        return []


def _ask_recheck(b: dict, cur: dict, row: dict, cfg: dict, sup: dict, *, why: str, run_id: str | None,
                 since: list[dict]) -> dict:
    from . import orchestrator
    bid = b["id"]
    c = correction_of(db.business(bid) or b) or {}
    found = c.get("found") if isinstance(c.get("found"), dict) else {}
    rc = {"q": found.get("q"), "found_at": found.get("at"), "source": found.get("source"), "by": c.get("by"),
          "n_runs": len(since), "who": c.get("who"), "decided_at": c.get("at"),
          "runs": [{k: r.get(k) for k in ("id", "title", "started_at", "ended_at")}
                   for r in since[:STALE_RUNS_SHOWN]]}
    try:
        asked = raise_discrepancy(db.business(bid) or b, what=c.get("what") or why, about=c.get("about") or "route",
                                  by=_robot_label(), source="correction", run_id=run_id,
                                  proposal={**cfg, "why": why}, recheck=rc)
    except Invalid as e:
        asked = {"status": "invalid", "note": "; ".join(e.errors)}
    db.merge_meta(bid, instrument_correction=_lines_rest(db.business(bid) or b, c))
    out = {"route": row["id"], "shortname": row["shortname"], "title": title_of(row), "support": sup["level"],
           "warnings": []}
    if asked.get("status") == "asked":
        out.update(status="asked", question=asked["question"], note=FOLLOW_WORDS["recheck_asked"].format(
            n=len(since), runs=_runs_words(rc), q=asked["question"]))
        events.emit("supervisor", f"the correction robot read the business as {row['shortname']}, but the finding it "
                                  f"answers is older than the business ({len(since)} runs since) — the member "
                                  f"confirms it first (question #{asked['question']})", business_id=bid, run_id=run_id)
    else:
        st = asked.get("status")
        whynot = (f"question #{asked.get('question')} about its instrument waits for your answer first"
                  if st == "asked_already" else
                  "your answer to its last instrument question waits for another business change" if st == "held" else
                  "a business change is rebuilding it" if st == "rebuilding" else _clip(asked.get("note") or "?", 300))
        out.update(status="not_recorded", note=FOLLOW_WORDS["recheck_not_asked"].format(n=len(since), why=whynot))
        db.notify(bid, "warn", FOLLOW_WORDS["recheck_told"].format(
            name=b["name"], title=orchestrator.INSTRUMENT_CORRECTION_TITLE, new=title_of(row),
            old=cur["shortname"], n=len(since), why=whynot))
        events.emit("supervisor", f"the correction robot read the business as {row['shortname']} over a finding older "
                                  f"than the business — not recorded, the member could not be asked ({whynot})",
                    business_id=bid, run_id=run_id)
    _write_files(db.business(bid) or b)
    events.state(bid, "instrument")
    return out


def _withdrawable_d(d: Any) -> bool:
    """`d` (a discrepancy record) is a mismatch a robot may close once its work fixed it (withdraw_discrepancy) — never the member's confirmation of a correction robot's reading (`recheck`)."""
    return isinstance(d, dict) and d.get("kind") == "mismatch" and not isinstance(d.get("recheck"), dict)


def withdraw_discrepancy(b: dict, why: Any, *, run_id: str | None, by: str = "") -> dict:
    bid = b["id"]
    errs: list[str] = []
    text = _text(errs, why, "why", WHY_MAX)
    if not errs and len(text) < WHY_MIN:
        errs.append(FOLLOW_WORDS["dwithdraw_why"].format(lo=WHY_MIN, hi=WHY_MAX))
    if not errs:
        _secrets(errs, [("why", text)])
    if errs:
        raise Invalid(errs)
    by = by or _robot_label()
    b = db.business(bid) or b
    d = discrepancy_of(b)
    if not d:
        last = (b.get("meta") or {}).get("instrument_discrepancy")
        if isinstance(last, dict) and last.get("task") and last.get("status") in ("change", "rebuild", "keep", "held"):
            raise Invalid([FOLLOW_WORDS["dwithdraw_decided"].format(q=last["task"])])
        raise Invalid([FOLLOW_WORDS["dwithdraw_none"]])
    if d.get("kind") == "proposal":
        raise Invalid([FOLLOW_WORDS["dwithdraw_proposal"].format(q=d["task"])])
    if d.get("kind") == "conflict":
        raise Invalid([FOLLOW_WORDS["dwithdraw_conflict"].format(q=d["task"])])
    if d.get("kind") != "mismatch":
        raise Invalid([FOLLOW_WORDS["dwithdraw_gap"].format(q=d["task"])])
    if isinstance(d.get("recheck"), dict):
        raise Invalid([FOLLOW_WORDS["dwithdraw_recheck"].format(q=d["task"])])
    from .codex_runner import claim
    if not claim("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
                 (FOLLOW_WORDS["withdrawn_answer"].format(why=text)[:500], db.now(), d["task"])):
        raise Invalid([FOLLOW_WORDS["dwithdraw_decided"].format(q=d["task"])])
    mark = {"why": text, "by": by, "run_id": run_id, "at": time.time()}
    db.merge_meta(bid, instrument_discrepancy={**d, "status": "withdrawn", "answered_at": time.time(),
                                               "answered_by": by, "withdrawn": mark})
    db.notify(bid, "info", FOLLOW_WORDS["dwithdrawn"].format(name=b["name"], q=d["task"],
                                                             found=d.get("by") or "the robot", why=_clip(text, 400)))
    events.emit("supervisor", f"{by} withdrew the instrument discrepancy — question #{d['task']} closed, what "
                              f"{d.get('by') or 'the robot'} found is fixed: {_clip(text, 300)}",
                business_id=bid, run_id=run_id)
    _write_files(db.business(bid) or b)
    events.state(bid, "tasks")
    events.state(bid, "instrument")
    return {"status": "withdrawn", "question": d["task"], "note": FOLLOW_WORDS["dwithdraw_done"].format(q=d["task"])}


def drop(b: dict, who: str, why: str = "") -> dict | None:
    bid = b["id"]
    cur = current(bid)
    rows = db.q("SELECT * FROM instrument_versions WHERE business_id=? ORDER BY id", (bid,))
    if not rows:
        return None
    now = time.time()
    with db._write_lock:
        for r in rows:
            db.insert("instrument_dropped", {"business_id": bid, "seq": r["seq"], "route": r["route"],
                                             "shortname": r.get("shortname") or "", "row": db.jdump(dict(r)),
                                             "dropped_at": now, "dropped_by": who, "why": why})
        db.x("DELETE FROM instrument_versions WHERE business_id=?", (bid,))
    db.update_business(bid, instrument="")
    db.merge_meta(bid, instrument_proposal=None, instrument_discrepancy=None, instrument_correction=None,
                  instrument_conform=None, instrument_fix=None, instrument_change=None, instrument_asked_at=None,
                  instrument_asks=None, instrument_ask_told=None,
                  exit_redo=None)
    _close_questions(bid, "the instrument was dropped", lines=True)
    db.merge_meta(bid, instrument_lines_asked=None)
    _close_backfill_questions(bid)
    _write_files(db.business(bid) or b)
    events.emit("supervisor", "the instrument is dropped" + (f" ({cur['shortname']})" if cur else "")
                + f" — {why or 'by ' + who}: none is recorded now", business_id=bid)
    events.state(bid, "instrument")
    events.state(bid, "market")
    return cur


def drop_for_rework(b: dict, who: str) -> dict | None:
    try:
        bid = b["id"]
        cur = current(bid)
        if not cur or cur.get("chosen_by") in OWNERS or fix_of(b):
            return None
        from . import business_change
        act = business_change.active(bid)
        if act and act.get("kind") == "instrument":
            if act.get("by") != business_change.ROBOT:
                return None
            try:
                business_change.cancel(act, who, replaced=True)
            except LookupError:
                pass
        old = drop(db.business(bid) or b, who, FOLLOW_WORDS["dropped_why"].format(who=caller.third_person(who)))
        if old:
            db.notify(bid, "info", FOLLOW_WORDS["dropped"].format(name=b["name"], old=old["shortname"]))
        return old
    except Exception as e:
        events.emit("error", f"dropping the instrument for the rework failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def dropped(bid: str, limit: int = 10) -> list[dict]:
    """The versions dropped before (newest first): the tab's history says so."""
    return [{"seq": r["seq"], "route": r["route"], "shortname": r["shortname"], "dropped_at": r["dropped_at"],
             "dropped_by": r["dropped_by"], "why": r["why"]}
            for r in db.q("SELECT * FROM instrument_dropped WHERE business_id=? ORDER BY id DESC LIMIT ?",
                          (bid, limit))]


def from_senior_review(b: dict, row: dict) -> dict | None:
    try:
        m = SENIOR_BLOCK_RE.search(row.get("report") or "")
        cur = current(b["id"])
        if not m or not cur:
            return None
        doc = json.loads(m.group(1))
        if not isinstance(doc, dict) or not str(doc.get("what") or "").strip():
            return None
        about = str(doc.get("about") or "").strip().lower()
        proposal, invalid = None, ""
        if doc.get("route"):
            g = grammar()
            prow = g.resolve(doc.get("route"))[0]
            same = bool(prow and prow["id"] == cur["route"])
            body = {"route": doc.get("route"),
                    "params": {**((cur.get("params") or {}) if same else {}),
                               **(doc["params"] if isinstance(doc.get("params"), dict) else {})},
                    "observations": {**((cur.get("observations") or {}) if same else {}),
                                     **(doc["observations"] if isinstance(doc.get("observations"), dict) else {})},
                    "paragraph": doc.get("paragraph") or (cur.get("paragraph") if same else ""),
                    "preset": "", "comment": cur.get("comment") or "",
                    "exit_policy": doc["exit_policy"] if isinstance(doc.get("exit_policy"), dict) else
                    (cur.get("exit_policy") or {}) if same else {},
                    "line_items": doc["line_items"] if isinstance(doc.get("line_items"), dict) and doc["line_items"]
                    else _lines_plain(cur.get("line_items"))}
            cfg, errs = clean(body)
            if not errs and not (PARAGRAPH_MIN <= len(cfg.get("paragraph") or "") <= TEXT_MAX):
                errs.append(WORDS["paragraph"].format(lo=PARAGRAPH_MIN, hi=TEXT_MAX))
            if not errs and prow and prow["base"] == "short.cover" and cur.get("base") != "short.cover" \
                    and _built_long(b):
                errs.append(FOLLOW_WORDS["as_built_short"])
            sup = (g.support_of(prow, cfg.get("observations"), cfg.get("params", {}).get("H_days"), cfg.get("exit_policy"))
                   if prow else None)
            if not errs and sup and sup["level"] == "unsupported" and not cur.get("violation"):
                errs.append(FOLLOW_WORDS["as_built_unsupported"].format(note=sup["note"]))
            if errs:
                invalid = "; ".join(errs[:4])
            elif difference(_of_row(cur), cfg) != "nothing":
                proposal = {**cfg, "why": _clip(str(doc.get("why") or doc.get("what") or ""), WHY_MAX)}
                if about not in ABOUT:
                    about = "terms" if same else "route"
        if about not in ABOUT:
            about = "route"
        return raise_discrepancy(b, what=_clip(str(doc["what"]).strip(), WHAT_MAX),
                                 about=about, by=SENIOR, source="senior", review=row.get("id"),
                                 proposal=proposal, invalid=invalid, parts=doc.get("parts"),
                                 follows=doc.get("follows"))
    except Exception as e:
        events.emit("error", f"the senior review's instrument finding could not be read: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def _cmd_guide(ctx, body):
    from .agent_api import Bad, _b
    b = _b(ctx)
    why = authoring(b, ctx.get("run_id"))
    if not why:
        raise Bad([follow_words(b)])
    return {"guide": authoring_guide(), "glossary": GLOSSARY_SKILL, "authoring": why}


def _cmd_discrepancy(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    body = body if isinstance(body, dict) else {}
    try:
        out = raise_discrepancy(b, what=body.get("what"), about=body.get("about"), run_id=ctx.get("run_id"))
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"instrument discrepancy: {out['status']}")
    try:
        run = db.q1("SELECT role FROM runs WHERE id=?", (ctx.get("run_id"),)) or {}
        cur = current(b["id"]) or {}
        if run.get("role") == "exit" and not cur.get("exit_policy"):
            out = {**out, "note": (str(out.get("note") or "") + " " + FOLLOW_WORDS["exit_no_policy"]).strip()}
    except Exception:
        pass
    return out



def _since() -> float:
    try:
        return float(db.get_setting(SINCE_SETTING, None))
    except (TypeError, ValueError):
        return time.time()


def required(b: dict) -> bool:
    """Discover's exit needs an instrument: a business that entered Discover after this feature first started here, and not past its setup (an older business is recorded later, never held)."""
    if _operating(b):
        return False
    meta = b.get("meta") or {}
    entered = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
               if isinstance(s, dict) and s.get("to") == "discover"]
    at = max(entered) if entered else float(b.get("created_at") or 0)
    return at >= _since()


def gate(b: dict, stage: str | None = None) -> tuple[bool, str]:
    if stage in (None, "", "discover"):
        if not current(b["id"]):
            if not required(b):
                return True, ""
            return False, ("no instrument recorded — choose it with the authoring guide (`hcb instrument guide`): one policy family F, "
                           "one buy arrangement B and one sell arrangement S (`hcb instrument routes`), then `hcb instrument "
                           "set --route F.B.S --shortname … --paragraph \"…\" --why \"…\"`")
    elif stage not in ("collect", "assemble"):
        return True, ""
    return _lines_gate(b)


def agents_line(b: dict) -> str:
    try:
        cur = current(b["id"])
    except Exception:
        return ""
    if not cur:
        return (f"- `{SKILL}` — THE INSTRUMENT: none is recorded yet. Choose it with the authoring guide (`hcb "
                "instrument guide`: one policy family F, one buy arrangement B, one sell arrangement S) and record it "
                "(`hcb instrument set`). On a business that already runs, record the instrument it runs now — "
                "recording never changes the business.")
    owner = "the member's choice" if cur.get("chosen_by") in OWNERS else "recorded by the robot"
    row = resolve(cur["route"])
    repick = variant_repick(b, cur)
    if repick:
        line = (f"- `{FILE}` — THE INSTRUMENT (copied from the source business): **{title_of(row)}**, route "
                f"`{cur['route']}`. " + WORDS[repick])
    else:
        line = (f"- `{FILE}` — THE INSTRUMENT (binding, {owner}): **{title_of(row)}**, route `{cur['route']}`. Build "
                "and operate exactly this route: its opening commitment, operations, payer, exit, close rule and cash "
                "return are the directive for the description, the line item, the scheme, the data and the menus; its "
                "bound terms are fixed (never q: P34 decides the quantity at every menu). "
                + FOLLOW_WORDS["agents_follow"])
    for extra in state_lines(b, cur):
        line += " " + extra
    sensed = _sensed(b) or {}
    if sensed.get("h_days"):
        s = float(sensed["h_days"]) * 86400.0
        line += (f" H (capital freeze) = {human(s)} — positions held past {human(s * WRITE_OFF_K)} get a write-off "
                 "recommendation.")
    try:
        note = (b.get("meta") or {}).get("instrument_change")
        lv = sensed_version(b["id"]) if isinstance(note, dict) and note.get("id") else cur
        if (lv or {}).get("line_items"):
            line += LINES_WORDS["agents"].format(summary=LI.summary(lv["line_items"]))
    except Exception:
        pass
    if cur["violation"] and not cur["accepted_by"]:
        fix = fix_of(b)
        line += " Its policy is NOT supported by HyperC's models yet: " + (
            (WORDS["fix_running"].format(seq=_fix_seq(b)) if _fixing(b, _instrument_change(b["id"]))
             else WORDS["fix_waiting"]) + "." if fix else
            WORDS["agents_stopped" if stopped_now(db.business(b["id"]) or b) else "agents_open"])
    hold = fit_hold(b)
    if hold:
        line += f" Fits: {hold}."
    pend = pending_words(b)
    if pend:
        line += " " + pend
    sync_file(b, pend)
    return line


def _variant_pick(b: dict, cur: dict | None) -> bool:
    return bool(variant_repick(b, cur))


def variant_repick(b: dict, cur: dict | None = None) -> str:
    try:
        cur = current(b["id"]) if cur is None else cur
        meta = b.get("meta") or {}
        if not (cur and meta.get("variant_of") and _still_copied(b, cur)) or _operating(b):
            return ""
        if meta.get("variant_instrument"):
            return "variant_route"
        return "variant_route_robot" if (cur.get("chosen_by") or "robot") not in OWNERS else ""
    except Exception:
        return ""


def _quiet_version(v: dict) -> bool:
    return v.get("source") == "app" or (v.get("source") == "member" and v.get("why") == SALE_REF_WORDS["why"])


def _still_copied(b: dict, cur: dict) -> bool:
    try:
        if cur.get("source") == "copied":
            return True
        if not _quiet_version(cur):
            return False
        for v in db.q("SELECT id, route, source, why FROM instrument_versions WHERE business_id=? AND id<? "
                      "ORDER BY id DESC LIMIT ?", (b["id"], cur["id"], VERSIONS_KEPT)):
            if v.get("route") != cur.get("route"):
                return False
            if v.get("source") == "copied":
                return True
            if not _quiet_version(v):
                return False
        return False
    except Exception:
        return False


FILE_FOLLOW_MARK = "You FOLLOW it; you do not choose it again"


def sync_file(b: dict, pend: str | None = None) -> bool:
    try:
        pend = pending_words(b) if pend is None else pend
        path = pathlib.Path(b["folder"]) / FILE
        if path.is_file():
            head = path.read_text(encoding="utf-8", errors="replace")[:4000]
            if FILE_FOLLOW_MARK in head and ((f"**{pend}" in head) if pend else (f"**{PENDING_HEAD}" not in head)):
                return False
        elif not current(b["id"]):
            return False
        write_file(b)
        return True
    except Exception:
        return False


def _fix_seq(b: dict) -> int | None:
    fix = fix_of(b) or {}
    if not fix.get("change_id"):
        return None
    from . import business_change
    return (business_change.get(fix["change_id"]) or {}).get("seq")


PENDING_HEAD = "NOT REBUILT YET"


def pending_words(b: dict) -> str:
    """While the member's instrument change WAITS to start: the robots keep operating the market as it is built — nothing is rebuilt before the change starts."""
    try:
        c = _pending_change(b["id"])
    except Exception:
        return ""
    if not c:
        return ""
    note = (b.get("meta") or {}).get("instrument_change") or {}
    if note.get("id") == c["id"] and note.get("conform"):
        return (f"{PENDING_HEAD}: business change #{c['seq']} that rebuilds the business to FOLLOW this instrument "
                "waits to start" + (f" ({c['wait']})" if c.get("wait") else "") + " — until it starts, keep "
                "operating the business as it is built now; never rebuild it on your own.")
    old = title_of(resolve(note.get("old"))) if note.get("id") == c["id"] and note.get("old") else ""
    return (f"{PENDING_HEAD}: business change #{c['seq']} that rebuilds the market for it waits to start"
            + (f" ({c['wait']})" if c.get("wait") else "") + " — until it starts, keep operating the business as it is "
            "built now" + (f" (for “{old}”)" if old else "") + "; never rebuild it on your own.")


def write_file(b: dict) -> None:
    cur = current(b["id"])
    if not cur:
        return
    g = grammar()
    row = g.resolve(cur["route"])[0]
    if not row:
        return
    folder = pathlib.Path(b["folder"])
    path = folder / FILE
    fam = g.family(row["family"]) or {}
    buy, sell = g.buys[row["B"]], g.sells[row["S"]]
    sup = g.support_of(row, cur["observations"], cur.get("h_days"), cur.get("exit_policy"))
    pend = pending_words(b)
    lines = [MARKER, f"# The instrument — {fam.get('title')} (`{row['shortname']}`)", "",
             *([f"**{pend}** {WORDS['pending_check']}", ""] if pend else []),
             f"Version {cur['seq']}, {'chosen by ' + SOURCE_WORDS.get(cur['chosen_by'], cur['chosen_by'])}"
             f", written by {cur['by']} on {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(cur['created_at']))}. "
             f"Support: {sup['label']}" + (f" — {sup['note']}" if sup["note"] else "") + ".", "",
             FOLLOW_WORDS["file_follow"].format(skill=SKILL, glossary=GLOSSARY_SKILL), "",
             *[x for ln in state_lines(b, cur) for x in (f"**{ln}**", "")],
             "## The route", "",
             f"- Route ID (F.B.S): `{row['id']}` · instrument_shortname `{row['shortname']}`",
             f"- Base `{row['base']}` — {g.define(row['base'], 'Opening bases')}",
             f"- F{row['F']} `{row['family']}` — {g.define('F%d %s' % (row['F'], row['family']))}",
             f"  - [{row['leg_sequence']} / {row['cash_return']}] — "
             f"{g.define('[%s / %s]' % (row['leg_sequence'], row['cash_return']))}",
             f"  - operations `{row['operations'].replace(' > ', '>')}` — "
             f"{g.define(row['operations'].replace(' > ', '>')) or g.define(row['operations'], 'Individual operations')}",
             f"  - close rule `{row['close_rule']}` — {g.define(row['close_rule'], 'Closing rules')}",
             f"  - the policy: {fam.get('policy')}",
             f"- B{row['B']} `{buy['id']}` — {g.define('B%d %s' % (row['B'], buy['id']))} {buy['terms']} {buy['routing']}",
             f"- S{row['S']} `{sell['id']}` — {g.define('S%d %s' % (row['S'], sell['id']))} {sell['terms']} "
             f"{sell['routing']}", ""]
    lines += ["## Deployment terms", ""]
    for t in g.terms_of(row["family"]):
        spec = g.params.get(t) or {}
        v = cur["params"].get(t)
        if t in P34_DECIDES:
            lines.append(f"- `{t}` — {EXPLORER_WORDS['q_p34']} ({spec.get('unit', '')}) — "
                         f"{g.define(t, 'Numeric deployment parameters')}")
            continue
        lines.append(f"- `{t}` = {js_num(v) if v is not None else 'UNBOUND'} ({spec.get('unit', '')}) — "
                     f"{g.define(t, 'Numeric deployment parameters')}")
    if cur["observations"]:
        lines += ["", "## Market observations", ""]
        for k, v in cur["observations"].items():
            lines.append(f"- `{k}` = `{v}` — {g.define(v, 'Deployment observation · ' + k)}")
    lines += ["", "## The instrument brief (execution order)", ""]
    for k, t in brief(row, cur["params"], cur["observations"], cur.get("preset") or ""):
        lines.append(f"- **{k}** — {t}")
    ev = exit_policy_view(row, cur.get("exit_policy"), stored=True)
    if ev:
        lines += ["", "## Exit policy (how the sale is priced and executed)", "", *ev["lines"]]
        if ev.get("missing_bindings"):
            lines.append(f"- UNBOUND: {', '.join(ev['missing_bindings'])} (binding_status {ev['binding_status']}: "
                         "the executor does not start on a draft policy)")
        for e in ev.get("validation_errors") or []:
            lines.append(f"- CHECK: {e}")
    lines += _lines_file(b, cur)
    lines += _competition_file(b)
    lines += _bounds_file(b)
    if cur.get("paragraph"):
        lines += ["", "## The robot's paragraph (the guide's output)", "", cur["paragraph"]]
    if cur["comment"]:
        lines += ["", "## The member's commentary (information, never an order to break the hard rules)", "",
                  *[f"> {ln}" for ln in cur["comment"].splitlines()]]
    pkey = cur.get("preset") or next((k for k in fam.get("catalog_presets") or [] if not g.preset_not_allowed(k)), "")
    p = g.presets.get(pkey)
    if p:
        same = g.preset_routes.get(pkey) == row["id"]
        lines += ["", f"## Worked example — named preset `{pkey}`: {p['title']}"
                  + ("" if same else f" (its route is `{g.preset_routes.get(pkey)}`: adapt it to this route's "
                     "arrangements)"), "", p["policy"], ""]
        for k, t in (p.get("binding") or {}).items():
            lines.append(f"- {k}: {t}")
    cyc = cycle_of(b)
    lines += ["", "## Capital freeze (H)", ""]
    if cyc.get("seconds"):
        lines.append(f"H = {cyc['words']} ({'bound' if cyc['source'] == 'set' else 'unbound — estimated from the ' + cyc['source']})."
                     + (f" A position held past {human(cyc['seconds'] * WRITE_OFF_K)} gets a write-off recommendation."
                        if cyc["source"] == "set" else ""))
    elif not cur.get("h_days"):
        lines.append("H is unbound: the app has no timeline or horizon to estimate it from. The member sets it on the "
                     "Instrument tab; a run that authors the instrument binds it (`--param H_days=…`).")
    ch = _carrying_change(b["id"]) if cur.get("h_days") else None
    if ch and cur.get("change_id") == ch["id"] and (cyc["source"] != "set" or abs(
            float(cyc["seconds"] or 0) - float(cur["h_days"]) * 86400.0) > 1):
        lines.append(WORDS_UI["cycle_pending"].format(value=human(float(cur["h_days"]) * 86400.0), seq=ch["seq"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".md.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(path)


def _competition_file(b: dict) -> list[str]:
    try:
        from . import competition
        return competition.file_lines(b)
    except Exception:
        return []


def _bounds_file(b: dict) -> list[str]:
    try:
        from . import outcome_bounds
        return outcome_bounds.file_lines(b)
    except Exception:
        return []


def _lines_file(b: dict, cur: dict) -> list[str]:
    try:
        li = cur.get("line_items") or None
        if not li and not LI.enabled():
            return []
        if not li and not line_items_required(b) and _operating(b):
            return ["", LINES_WORDS["file_older"]]
        out = ["", LINES_WORDS["file_head"], "", *LI.lines(li)]
        pc = _pending_change(b["id"])
        if pc and li:
            built = _built_version(b["id"])
            if built and built["id"] != cur["id"] and lines_moved(built, cur):
                bl = built.get("line_items") or None
                out.append(LINES_WORDS["file_built"].format(fp=LI.fingerprint(bl) or "none",
                                                            summary=LI.summary(bl) or LINES_WORDS["none_words"],
                                                            seq=pc["seq"]))
        return out
    except Exception:
        return []


def dossier_lines(b: dict) -> list[str]:
    cur = current(b["id"])
    if not cur:
        return ["No instrument recorded" + (" (a business from before instruments)" if _operating(b) else "") + "."]
    g = grammar()
    row = g.resolve(cur["route"])[0]
    fam = g.family(cur["family"]) or {}
    out = [f"Instrument v{cur['seq']}: {title_of(row)}, route {cur['route']}, base {cur['base']}, support "
           f"{cur['support']}, chosen by {cur['chosen_by']}, written by {cur['by']}.",
           f"Its policy: {fam.get('policy') or '—'} Close rule: {(row or {}).get('close_rule')}; cash return: "
           f"{(row or {}).get('cash_return')}.",
           "Bound terms: " + (", ".join(f"{k}={js_num(v)}" for k, v in cur["params"].items()) or "none") + "."]
    un = unbound_terms(cur["family"], cur["params"])
    if un:
        out.append("UNBOUND terms (the record gives no value): " + ", ".join(un) + ".")
    gap = trigger_gap(cur["family"], cur["params"])
    if gap:
        out.append(f"CHECK: its close rule is trigger_or_h and the level the trigger fires at is UNBOUND "
                   f"({', '.join(gap)}) — does the business have such a level at all? What it really does is the "
                   "instrument finding to report.")
        how, q = gap_state(b, cur, "trigger")
        if how:
            out.append({"asked": f"The app asked the member about this level (question #{q}).",
                        "robot": "The member chose that a robot sets this level from how the business sells.",
                        "self": "The member chose to set this level on the Instrument tab.",
                        "dismissed": f"The member dismissed the app's question about this level (#{q})."}[how])
    ev = exit_policy_view(row, cur.get("exit_policy"), stored=True) if row else None
    if ev:
        out += list(ev.get("lines") or [])
        if ev.get("missing_bindings"):
            out.append("UNBOUND exit policy settings (binding_status " + str(ev.get("binding_status")) + "; the "
                       "executor does not start on a draft): " + ", ".join(ev["missing_bindings"]) + ".")
        for e in ev.get("validation_errors") or []:
            out.append(f"CHECK the exit policy: {e}")
    try:
        if cur.get("line_items"):
            out.append("Line items: " + LI.summary(cur["line_items"]) + f" (rule id {LI.fingerprint(cur['line_items'])})."
                       + "".join(" " + x for x in _lines_warnings(cur["line_items"])))
        elif LI.enabled():
            out.append("Line items: not recorded.")
    except Exception:
        pass
    if cur.get("paragraph"):
        out.append("The robot's paragraph: " + _clip(cur["paragraph"], 1500))
    ch = _carrying_change(b["id"])
    if ch:
        built = _built_version(b["id"])
        out.append(f"Business change #{ch['seq']} ({ch['status']}) "
                   + ("rebuilds the business to follow this instrument (the member decided so)" if conforming(ch) else
                      "carries this instrument: the market is NOT rebuilt for it yet"
                      + (f" — it is still built for {built['shortname']}" if built and built["id"] != cur["id"] else ""))
                   + ". What that change still has to rebuild is not an instrument finding.")
    d = discrepancy_of(b)
    if d:
        out.append(f"An instrument discrepancy is already with the member (question #{d['task']}, raised by "
                   f"{d.get('by')}): {_clip(d.get('what'), 400)}")
    last = (b.get("meta") or {}).get("instrument_discrepancy")
    if isinstance(last, dict) and last.get("status") in ("change", "rebuild", "keep") and not d:
        said = f"“{last['answer_said']}”" if last.get("answer_said") else \
            {"change": "the instrument changes to match the business", "rebuild": "the business is rebuilt to "
             "follow the instrument", "keep": "the instrument is kept"}[last["status"]]
        out.append(f"The member's last decision on a discrepancy ({_ago(last.get('answered_at'))}): {said}.")
    wd = last.get("withdrawn") if isinstance(last, dict) and not d else None
    if isinstance(wd, dict) and last.get("kind") == "mismatch":
        out.append(f"The robot closed the instrument discrepancy {last.get('by') or 'a robot'} reported — what was "
                   f"found is fixed ({_ago(wd.get('at'))}): {_clip(wd.get('why'), 300)}")
    elif isinstance(wd, dict):
        out.append(f"The robot withdrew its instrument proposal ({_ago(wd.get('at'))}): {_clip(wd.get('why'), 300)}")
    if cur["violation"]:
        out.append("VIOLATION: the route's policy is not supported by HyperC's models"
                   + (" (the member kept it)" if cur["accepted_by"] else " — the member has not decided"))
    cyc = cycle_of(b)
    if cyc.get("seconds"):
        out.append(f"Capital freeze H: {cyc['words']} ({cyc['source']}).")
    return out


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    cur = current(b["id"])
    if cur and support_now(cur) and support_now(cur) != cur.get("support"):
        was, lvl = cur.get("support"), support_now(cur)
        how = resupport(b, cur) if apply else ""
        out.append({"check": "instrument", "problem": f"the support HyperC ships for {cur['shortname']} changed",
                    "evidence": f"recorded {was or '?'}, now {lvl}", "fix": "record the level the app ships now",
                    "applied": bool(how)})
        if how:
            b, cur = db.business(b["id"]) or b, current(b["id"])
    if not cur and b.get("stage") not in ("define", "discover") and required(b):
        out.append({"check": "instrument", "problem": "past Discover with no instrument recorded",
                    "evidence": f"stage {b.get('stage')}", "fix": "the robot records it (`hcb instrument set`)",
                    "applied": False})
    fix = fix_of(b)
    if fix and not fix.get("change_id"):
        from . import business_change
        if not (cur and cur["violation"] and not cur["accepted_by"]):
            if apply:
                db.merge_meta(b["id"], instrument_fix=None)
        elif not business_change.active(b["id"]):
            did = False
            if apply:
                did = _file_fix(b, cur, b.get("meta", {}).get("instrument_fix", {}).get("version"), caller.MEMBER)
            out.append({"check": "instrument", "problem": "the member's fix waited for another business change",
                        "evidence": "no change runs now", "fix": "file the instrument change", "applied": did})
    held = held_of(b)
    if held:
        from . import business_change
        if not business_change.active(b["id"]):
            got = _apply_held(b) if apply else None
            out.append({"check": "instrument", "problem": "the member's answer waited for another business change",
                        "evidence": f"question #{_held_words(held)['q']}: no change runs now",
                        "fix": "apply the answer", "applied": bool(got)})
            if got:
                b, cur = db.business(b["id"]) or b, current(b["id"])
    d0 = (b.get("meta") or {}).get("instrument_discrepancy")
    mism = isinstance(d0, dict) and d0.get("kind") == "mismatch"
    if (_robot_proposal_d(d0) or mism) and d0.get("status") == "open" and d0.get("task"):
        t = db.q1("SELECT status, answer FROM tasks WHERE id=?", (d0["task"],)) or {}
        said = FOLLOW_WORDS["withdrawn_answer"].format(why="")
        if t.get("status") == "dismissed" and str(t.get("answer") or "").startswith(said):
            if apply:
                robot = _robot_label()
                db.merge_meta(b["id"], **({} if mism else {"instrument_proposal": None}), instrument_discrepancy={
                    **d0, "status": "withdrawn", "answered_at": now, "answered_by": robot,
                    "withdrawn": {"why": str(t["answer"])[len(said):], "by": robot, "run_id": None, "at": now}})
                events.state(b["id"], "instrument")
                b = db.business(b["id"]) or b
            out.append({"check": "instrument", "problem": f"the robot withdrew its {'discrepancy' if mism else 'proposal'}"
                                                          " and the record still says it is asked",
                        "evidence": f"question #{d0['task']} closed: {_clip(t.get('answer'), 160)}",
                        "fix": "settle it as withdrawn" + ("" if mism else " and take its card off the tab"),
                        "applied": bool(apply)})
    if apply and cur:
        sync_file(b)
    if cur and stop_due(b, cur) and not violation_question(b["id"], cur):
        did = False
        if apply:
            did = bool(_ask_violation(b, cur))
        out.append({"check": "instrument", "problem": f"unsupported route {cur['route']} without the member's question",
                    "evidence": f"version {cur['seq']}", "fix": "ask the member (the robot stops until they answer)",
                    "applied": did})
    gap = _gap_next(b, cur, mark=bool(apply)) if cur else None
    if gap and gap["kind"] == "exit_policy" and (_revision_only(gap) or _gap_auto_due(b, cur, gap, clear=bool(apply))):
        gap = None
    if gap and gap.get("decided"):
        gap = None
    if gap:
        res = ask_gap(b, cur, auto=False) if apply else None
        if not apply or (res or {}).get("status") == "asked":
            out.append({"check": "instrument", "problem": f"the instrument leaves {', '.join(gap['terms'])} unbound "
                                                          "and the member was not asked",
                        "evidence": f"version {cur['seq']}, {gap['kind']}", "fix": "ask the member (it holds nothing)",
                        "applied": bool(res and res.get("status") == "asked")})
    return out



def _ago(ts: float | None) -> str:
    if not ts:
        return ""
    d = max(0.0, time.time() - float(ts))
    if d < 90:
        return "just now"
    if d < 5400:
        return f"{int(d // 60)} min ago"
    if d < 36 * 3600:
        return f"{int(d // 3600)} h ago"
    return time.strftime("%-d %b %Y", time.gmtime(ts))


def _who(source: str, by: str) -> str:
    if source in ("member",):
        return "you"
    return by or SOURCE_WORDS.get(source, source)


def cfg_view(cfg: dict) -> dict:
    """A configuration as the tab draws it (its brief is the server's: the same words the robots read)."""
    g = grammar()
    row = g.resolve(cfg.get("route"))[0] if cfg.get("route") else None
    if not row:
        return {"route": cfg.get("route") or "", "title": "", "support": "unsupported"}
    h = (cfg.get("params") or {}).get("H_days")
    sup = g.support_of(row, cfg.get("observations"), float(h) if h is not None else None, cfg.get("exit_policy"))
    fam = g.family(row["family"]) or {}
    return {"route": row["id"], "shortname": row["shortname"], "title": fam.get("title") or row["family"],
            "family": row["family"], "base": row["base"], "buy": row["buy_bundle"], "sell": row["sell_bundle"],
            "F": row["F"], "B": row["B"], "S": row["S"],
            "preset": cfg.get("preset") or "", "preset_title": (g.presets.get(cfg.get("preset") or "") or {}).get("title") or "",
            "params": cfg.get("params") or {}, "observations": cfg.get("observations") or {},
            "unbound": unbound_terms(row["family"], cfg.get("params")),
            "paragraph": cfg.get("paragraph") or "", "comment": cfg.get("comment") or "",
            "support": sup["level"], "support_label": sup["label"], "support_note": sup["note"],
            "caps": sup["caps"], "short_h": sup["short_h"], "not_allowed": sup["not_allowed"],
            "brief": brief(row, cfg.get("params"), cfg.get("observations"), cfg.get("preset") or "",
                           exit_policy=cfg.get("exit_policy")),
            "exit_policy": exit_policy_view(row, cfg.get("exit_policy")),
            "line_items": _lines_view(cfg.get("line_items"), False),
            "state": state_of({**cfg, "route": row["id"]}),
            "h": ({"days": float(h), "words": human(float(h) * 86400.0)} if h is not None else None)}


def _note_change(bid: str, change: dict, old_route: str | None, new_route: str | None, *, terms: bool = False,
                 conform: bool = False) -> None:
    """The instrument change a business carries, kept in its meta so the summary finds it without a query."""
    db.merge_meta(bid, instrument_change={"id": change["id"], "old": old_route or "", "new": new_route or "",
                                          "entry": change.get("entry_stage") or "discover", "terms": bool(terms),
                                          **({"conform": True} if conform else {})})


def change_line(b: dict) -> dict | None:
    """The instrument change on its way (waiting or running): what the other tabs' banner says."""
    from . import business_change
    note = (b.get("meta") or {}).get("instrument_change")
    if not isinstance(note, dict) or not note.get("id"):
        return None
    c = business_change.get(note["id"])
    if not c or c.get("kind") != "instrument" or c.get("status") not in business_change.ACTIVE:
        try:
            db.merge_meta(b["id"], instrument_change=None)
        except Exception:
            pass
        return None
    new = title_of(resolve(note.get("new"))) if note.get("new") else ""
    old = title_of(resolve(note.get("old"))) if note.get("old") else ""
    status = business_change.STATUS_WORDS.get(c["status"], c["status"]).lower()
    key = ("banner_conform" if note.get("conform") else "banner_terms" if note.get("terms") else
           "banner" if new and old else "banner_first" if new else "banner_fix")
    return {"seq": c["seq"], "id": c["id"], "status": c["status"], "new": new or "—", "old": old,
            "terms": bool(note.get("terms")), "conform": bool(note.get("conform")),
            "lead": WORDS_UI["banner_lead_conform" if note.get("conform") else "banner_lead"],
            "text": WORDS_UI[key].format(new=new, old=old, seq=c["seq"], status=status,
                                         tabs=WORDS_UI["banner_tabs"]),
            "wait": WORDS_UI["rebuild_wait"].format(why=c["wait"]) if c.get("wait") else "",
            "open": WORDS_UI["banner_open"], "url": f"#/b/{b['id']}/instrument",
            "stale_tabs": ["market", "data", "menus", "portfolios", "history_menus"] if note.get("terms")
            else ["market", "data", "schedule", "menus", "portfolios", "history_menus"]}


def summary(b: dict) -> dict | None:
    try:
        cur = brief_of(b)
        fam = grammar().family((cur or {}).get("family") or "") or {}
        lvl = support_now(cur) if cur else ""
        violation = bool(cur and (lvl == "unsupported" if lvl else cur.get("violation")) and not cur.get("accepted"))
        fixing = isinstance((b.get("meta") or {}).get("instrument_fix"), dict)
        waiting = (1 if violation and not fixing else 0) + (1 if proposal_of(b) else 0)
        return {"route": (cur or {}).get("route"), "shortname": (cur or {}).get("shortname"),
                "title": fam.get("title"), "base": (cur or {}).get("base"),
                "support": lvl or (cur or {}).get("support"),
                "h_days": (cur or {}).get("h_days"), "violation": violation, "stop": violation and not fixing,
                "waiting": waiting, "change": change_line(b)}
    except Exception:
        return None


def view(b: dict) -> dict:
    """The Instrument tab: every word is from here or from the explorer's own words (instrument.js draws it)."""
    bid = b["id"]
    g = grammar()
    cur = current(bid)
    out: dict[str, Any] = {"words": WORDS_UI, "cycle_meta": cycle_meta(), "catalog_version": g.version}
    need = line_items_required(b)
    out["line_items_required"] = need
    out["line_items_expected"] = bool(LI.enabled())
    if cur and g.resolve(cur["route"])[0]:
        cv = cfg_view(_of_row(cur))
        cv.update({"version": cur["seq"], "at": cur["created_at"], "source": cur["source"],
                   "chosen_by": cur["chosen_by"], "why": cur["why"],
                   "by_label": (WORDS_UI["chosen_by"] if cur["chosen_by"] in OWNERS and cur["source"] == cur["chosen_by"]
                                else WORDS_UI["recorded_by"]).format(who=_who(cur["source"], cur["by"]),
                                                                     when=_ago(cur["created_at"])),
                   "violation": bool(cur["violation"]),
                   "violation_line": (WORDS_UI["violation_kept"] if cur["accepted_by"] else
                                      WORDS_UI["being_fixed"].format(seq=_fix_seq(b)) if fix_of(b) and _fix_seq(b) else
                                      WORDS_UI["violation" if stopped_now(b) else "violation_open"])
                   if cur["violation"] else ""})
        pc = _pending_change(bid)
        if pc and cur.get("change_id") == pc["id"]:
            cv["pending_line"] = WORDS_UI["pending_line_robot" if pc.get("by") == _robot_label() else
                                          "pending_line"].format(seq=pc["seq"], why=pc.get("wait") or "waiting")
        a = current_assessment(cur)
        cv["assessment"] = assessment_view(a)
        cv["assessment_title"] = WORDS_UI["current_assessment"] if a else WORDS_UI["not_assessed"]
        cv["fit_hold"] = fit_hold(b)
        cv["notices"] = state_lines(b, cur, robot=False)
        note = _risk_size_notice(b, cur)
        if note:
            cv["notices"] = [*cv["notices"], note]
        note = _lines_notice(cur)
        if note:
            cv["notices"] = [*cv["notices"], note]
        cv["line_items"] = _lines_view(cur.get("line_items"), need, accepted=bool(cur.get("line_accepted_by")))
        out["current"] = cv
        try:
            from . import regroup
            rg = regroup.tab_view(b)
        except Exception:
            rg = None
        if rg:
            out["regroup"] = rg
        out["state"] = "violation" if cur["violation"] and not cur["accepted_by"] else "current"
    else:
        out["current"] = None
        out["state"] = "none"
        out["none_line"] = WORDS_UI["none_legacy"] if _operating(b) else WORDS_UI["none_setup"]
    cyc = cycle_of(b)
    out["cycle"] = {**cyc, "line": (WORDS_UI["cycle_set"].format(who=_who(cyc["by"], ""), value=cyc["words"])
                                    if cyc["source"] == "set" else
                                    WORDS_UI["cycle_derived"].format(what={"timeline": "the scheme's timeline (cash back)",
                                                                           "horizon": "the description's horizon"}.get(cyc["source"], ""),
                                                                     value=cyc["words"])
                                    if cyc["seconds"] else WORDS_UI["cycle_none"]),
                    "write_off": (WORDS_UI["cycle_write_off"].format(value=human(cyc["seconds"] * WRITE_OFF_K))
                                  if cyc["source"] == "set" else "")}
    ch = change_line(b)
    if cur and ch and cur.get("h_days") and (cyc["source"] != "set" or abs(cyc["seconds"] - float(cur["h_days"])
                                                                           * 86400.0) > 1):
        out["cycle"]["line"] += " " + WORDS_UI["cycle_pending"].format(value=human(float(cur["h_days"]) * 86400.0),
                                                                      seq=ch["seq"])
    d = draft_of(b)
    if d:
        cfg, errs = draft_cfg(b, d)
        dv: dict[str, Any] = cfg_view(cfg) if cfg else {"route": "", "title": ""}
        if cfg:
            st = clean_state(d.get("state"))
            dv["brief"] = brief(g.resolve(cfg["route"])[0], _without_p34(st["params"]), st["context"], cfg["preset"],
                                pins=st["pins"], steps=st["steps"], exit_policy=st.get("exit"))
        a = assessment_for(b, cfg) if cfg and not errs else None
        last = None
        if cfg and not a:
            r = db.q1("SELECT id FROM instrument_assessments WHERE business_id=? AND route=? ORDER BY id DESC LIMIT 1",
                      (bid, cfg["route"]))
            last = assessment(r["id"]) if r else None
        plan = commit_plan(b, cfg) if cfg and not errs else {"kind": "nothing", "words": ""}
        try:
            co = draft_competition(b, d)
        except Exception:
            co = None
        try:
            bo = draft_bounds(b, d)
        except Exception:
            bo = None
        moves = [x for x in (co, bo) if x and x["changes"]]
        side_only = bool(cfg) and not errs and plan["kind"] == "nothing" and bool(moves)
        side_plan = "blocks" if len(moves) > 1 else "bounds" if moves and moves[0] is bo else "competition"
        lines_why = (_lines_commit_refusal(b, cfg, d.get("by") or caller.MEMBER) or ("", ""))[1] \
            if cfg and not errs else ""
        unsupported = dv.get("support") == "unsupported"
        words = plan["words"]
        if cfg and dv.get("support") == "testing" and plan["kind"] in ("change", "record", "terms"):
            words += " " + WORDS_UI["testing_commit"].format(note=dv.get("support_note") or "")
        if cfg and dv.get("base") == "short.cover" and plan["kind"] in ("change", "record"):
            words += " " + WORDS_UI["short_commit"]
        side_words = " ".join(x["words"] for x in moves if x["words"])
        if side_words:
            words = side_words if side_only else f"{words} {side_words}"
        assessed = bool(a) or plan["kind"] in ("note", "revert") or side_only
        busy_why = (plan.get("busy") or {}).get("words") or ""
        why_not = ("" if side_only else
                   errs[0] if errs else
                   _unsupported_words(grammar().resolve(cfg["route"])[0], dv, cfg.get("exit_policy")) if unsupported else
                   lines_why if lines_why else
                   WORDS["nothing"] if plan["kind"] == "nothing" else
                   busy_why if busy_why else
                   WORDS["assess_first"].format(hours=int(ASSESS_TTL_S // 3600)) if not assessed else "")
        dv.update({"draft_state": d["state"], "draft_route": d.get("route") or "", "by": d.get("by"), "at": d.get("at"),
                   "by_label": WORDS_UI["draft_from"].format(who="you" if caller.is_member(d.get("by")) else d.get("by"),
                                                             when=_ago(d.get("at"))),
                   "comment": d.get("comment") or "",
                   "errors": errs if cfg else [], "fingerprint": fingerprint(cfg) if cfg and not errs else "",
                   "assessment": assessment_view(a) or assessment_view(last, stale=True),
                   "plan": side_plan if side_only else plan["kind"], "plan_words": words.strip(),
                   "can_assess": bool(cfg) and not errs,
                   "can_commit": side_only or (bool(cfg) and not errs and not unsupported and not lines_why
                                             and plan["kind"] != "nothing" and assessed and not busy_why),
                   "replaces": plan.get("replaces"),
                   "needs_override": bool(a and a["verdict"] == "not_viable") and not side_only,
                   "commit_why": why_not, "from_proposal": d.get("from_proposal"), "competition": co,
                   "bounds": bo})
        typed = (d.get("state") or {}).get("line_items")
        dv["line_items"] = _lines_view((cfg or {}).get("line_items") or (typed if isinstance(typed, dict) else None),
                                       need, own=bool(typed))
        out["draft"] = dv
    else:
        out["draft"] = None
    p = proposal_of(b)
    out["proposal"] = ({**cfg_view({**{k: p.get(k) for k in CONFIG_KEYS}, "params": _without_p34(p.get("params"))}),
                        "why": p.get("why") or "",
                        "at": p.get("at"), "at_label": _ago(p.get("at"))} if p and resolve(p.get("route")) else None)
    if out["proposal"]:
        out["proposal"]["line_items"] = _lines_view(p.get("line_items"), need)
        out["proposal"]["apply"] = apply_view(b, p)
    out["change"] = ch
    try:
        from . import competition
        out["competition"] = competition.block_view(b)
    except Exception:
        out["competition"] = None
    try:
        from . import outcome_bounds
        out["bounds"] = outcome_bounds.block_view(b)
    except Exception:
        out["bounds"] = None
    hist = []
    for r in history(bid, 12)[1:]:
        rr = g.resolve(r["route"])[0]
        hist.append({"version": r["seq"], "route": r["route"], "shortname": r["shortname"], "title": title_of(rr),
                     "by": _who(r["source"], r["by"]), "at": r["created_at"], "at_label": _ago(r["created_at"]),
                     "support": r["support"],
                     "h": human(float(r["h_days"]) * 86400.0) if r.get("h_days") else ""})
    out["history"] = hist
    gone = dropped(bid, 1)
    if gone and not cur:
        out["none_line"] = FOLLOW_WORDS["tab_dropped"].format(name=gone[0]["shortname"],
                                                              when=_ago(gone[0]["dropped_at"])) + " " + out["none_line"]
    return out


def explorer_payload() -> dict:
    """What the Instrument tab's explorer runs on (static per deploy): the explorer's specification, catalogue and word tables as imported, its in-code words, HyperC's support overlay and the tab's words."""
    g = grammar()
    fams = {}
    for f in g.families:
        sup = (g.support.get("families") or {}).get(f["id"]) or {}
        fams[f["id"]] = {"level": sup.get("level") if sup.get("level") in LEVELS else "unsupported",
                         "note": sup.get("note") or "",
                         **({"policy_lift": sup["policy_lift"]} if sup.get("policy_lift") else {})}
    na = g.support.get("not_allowed") or {}
    from . import competition, exit_policy, outcome_bounds
    return {"version": g.version, "spec": g.spec, "catalog": g.catalog, "words": g.words,
            "explorer_words": EXPLORER_WORDS, "routes": g.route_count(),
            "exit_policy": {"version": exit_policy.VERSION, "registry": exit_policy.registry(),
                            "words": exit_policy.WORDS, "text_max": exit_policy.TEXT_MAX,
                            "scopes": list(exit_policy.SCOPES),
                            "owners": exit_policy.owners()},
            "line_items": LI.registry_view(),
            "competition": competition.registry_view(),
            "bounds": outcome_bounds.registry_view(),
            "support": {"families": fams, "caps": g.support.get("arrangement_caps") or {},
                        "not_allowed": {"patterns": na.get("patterns") or [], "actors": na.get("actors") or [],
                                        "why": na.get("why") or ""},
                        "levels": LEVEL_WORDS, "tips": LEVEL_TIPS},
            "cycle_meta": cycle_meta(), "ui": WORDS_UI}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


_wire: dict[str, Any] = {"key": None, "raw": b"", "gz": b"", "etag": ""}
_wire_lock = threading.Lock()


def _explorer_wire() -> tuple[bytes, bytes, str]:
    grammar()
    key = _cat["key"]
    with _wire_lock:
        if _wire["key"] != key:
            raw = json.dumps(explorer_payload(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            _wire.update(key=key, raw=raw, gz=gzip.compress(raw, 6),
                         etag='"' + hashlib.sha256(raw).hexdigest()[:20] + '"')
        return _wire["raw"], _wire["gz"], _wire["etag"]


@router.get("/api/instruments/explorer")
def get_explorer(request: Request = None):
    raw, gz, etag = _explorer_wire()
    headers = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
    if request is not None and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    if request is not None and "gzip" in (request.headers.get("accept-encoding") or ""):
        return Response(gz, media_type="application/json", headers={**headers, "Content-Encoding": "gzip"})
    return Response(raw, media_type="application/json", headers=headers)


@router.get("/api/instruments/guide")
def get_guide():
    """The authoring guide and where the glossary is (an agent's reading before it configures one)."""
    g = grammar()
    return {"guide": g.guide, "glossary": g.glossary_text, "version": g.version, "routes": g.route_count()}


@router.get("/api/instruments/exit")
def get_exit():
    from . import exit_policy
    return exit_policy.registry_view()


@router.get("/api/instruments/lines")
def get_lines():
    """The line items' registry (`hcb instrument lines` for the robots): what a market definition's `business.instrument.line_items` and the tab's Line items section may hold."""
    return LI.registry_view()


@router.get("/api/instruments/routes")
def get_routes(family: str = "", base: str = "", buy: str = "", sell: str = "", preset: str = "",
               presets: bool = False, page: int = 0):
    try:
        return routes_view(family=family, base=base, buy=buy, sell=sell, preset=preset, presets=presets, page=page)
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None


@router.post("/api/instruments/check")
def post_check(body: Any = Body(default=None)):
    return check_view(body)


@router.get("/api/businesses/{bid}/instrument")
def get_instrument(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/instrument/draft")
def put_draft(bid: str, body: Any = Body(default=None), request: Request = None):
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    try:
        save_draft(b, body, caller.label(request))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    return view(db.business(bid) or b)


@router.delete("/api/businesses/{bid}/instrument/draft")
def delete_draft(bid: str):
    b = _biz(bid)
    discard_draft(b)
    return view(db.business(bid) or b)


@router.post("/api/businesses/{bid}/instrument/proposal/open")
def post_open_proposal(bid: str, request: Request = None):
    b = _biz(bid)
    try:
        draft_from_proposal(b, caller.label(request))
    except Invalid as e:
        raise HTTPException(409, e.errors[0]) from None
    return view(db.business(bid) or b)


@router.delete("/api/businesses/{bid}/instrument/proposal")
def delete_proposal(bid: str, request: Request = None):
    b = _biz(bid)
    try:
        dismiss_proposal(b, caller.label(request))
    except Invalid as e:
        raise HTTPException(409, e.errors[0]) from None
    return view(db.business(bid) or b)


@router.post("/api/businesses/{bid}/instrument/proposal/apply")
def post_apply_proposal(bid: str, body: Any = Body(default=None), request: Request = None):
    """The member's Apply on the robots' proposal (apply_proposal): `{at, override?}` — `at` the proposal the page showed, `override` the member's yes over a not-viable assessment of exactly it."""
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    body = body if isinstance(body, dict) else {}
    try:
        r = apply_proposal(b, caller.label(request), at=body.get("at"), override=bool(body.get("override")))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except Refused as e:
        raise HTTPException(403 if e.code == "member_only" else 409, {"code": e.code, "detail": e.text}) from None
    return {"ok": True, **view(db.business(bid) or b), **r}


@router.post("/api/businesses/{bid}/instrument/assess")
def post_assess(bid: str, body: Any = Body(default=None), request: Request = None):
    """Run the assessor on the saved draft ({again?}) — or, with {current: true}, on the current instrument as it is recorded (the current card's button; the assessment is linked to that version)."""
    from . import archive, llm
    b = _biz(bid)
    archive.refuse_if_archived(b)
    body = body if isinstance(body, dict) else {}
    cur = current(bid) if body.get("current") else None
    if body.get("current"):
        if not cur or not resolve(cur["route"]):
            raise HTTPException(409, WORDS_UI["none"])
        cfg, errs = _of_row(cur), []
    else:
        cfg, errs = draft_cfg(b)
    if cfg is None:
        raise HTTPException(409, errs[0])
    if errs:
        raise HTTPException(422, {"errors": errs})
    fp = fingerprint(cfg)
    asked_at = time.time()
    with _assess_lock((bid, fp)):
        fresh = assessment_for(b, cfg)
        if fresh and (not body.get("again") or fresh["created_at"] >= asked_at - 1):
            if cur:
                link_assessment(bid, cur["id"], fresh["id"])
            return {"assessment": assessment_view(fresh), "cached": True}
        try:
            a = assess(b, cfg, who=caller.label(request))
        except llm.BudgetExhausted as e:
            raise HTTPException(402, WORDS["assess_failed"].format(why=f"the token budget is exhausted ({e})")) from None
        except llm.LLMError as e:
            raise HTTPException(409, WORDS["assess_failed"].format(why=str(e))) from None
    if cur:
        link_assessment(bid, cur["id"], a["id"])
    return {"assessment": assessment_view(a), "cached": False}


@router.get("/api/businesses/{bid}/instrument/assessments/{aid}")
def get_assessment(bid: str, aid: int):
    a = assessment(aid)
    if not a or a["business_id"] != bid:
        raise HTTPException(404, "unknown assessment")
    return {"assessment": assessment_view(a)}


@router.post("/api/businesses/{bid}/instrument/commit")
def post_commit(bid: str, body: Any = Body(default=None), request: Request = None):
    """Commit the draft (the member, or their agent on their behalf — caller.py records who)."""
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    body = body if isinstance(body, dict) else {}
    try:
        r = commit(b, caller.label(request), override=bool(body.get("override")))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except Refused as e:
        raise HTTPException(409, {"code": e.code, "detail": e.text}) from None
    extra = " ".join(x["said"] for x in (r.get("competition") or {}, r.get("bounds") or {}) if x.get("said"))
    said = r.get("said") or (f"{WORDS_UI['committed']} — {extra}" if extra else WORDS_UI["committed"])
    return {"ok": True, "plan": r["plan"], "change_id": r["change_id"], "version": (r.get("version") or {}).get("seq"),
            "said": said, **view(db.business(bid) or b)}



SALE_REF_FIELDS = ("source", "max_age_min", "missing_reference", "fallback_source", "lookback_days")
SALE_REF_WORDS = {
    "title": "Reference price for selling",
    "lead": ("Where the exit service finds the price it sells against, how old that price may be and what it does "
             "when the price is missing. Saving makes a new instrument version at once: nothing is rebuilt, and the "
             "sale uses it from its next decision."),
    "profile": "Exit pricing: {profile} — the reference is {reference}.",
    "placeholder": "Empty: the robot fills it",
    "empty_hint": "Leave a field empty and the robot fills it from evidence. What you save here wins over the robot's.",
    "revision": "Policy revision {rev} — the app numbers every change of the exit policy.",
    "revision_none": "No policy revision yet — the app numbers the next change of the exit policy.",
    "set_member": "Saved by {who} {when}.",
    "set_other": "Recorded with the instrument by {who} {when}.",
    "save": "Save",
    "save_tip": "Saves these settings as a new instrument version now. Nothing is rebuilt.",
    "bad_number": "{label}: type a plain number, such as 1440, with no commas, units or letters.",
    "saved": "Saved as instrument version {seq}. The sale uses it from its next decision; nothing is rebuilt.",
    "saved_plan": ("Saved as instrument version {seq}. The exit robot rebuilds its selling plan for the new reference; "
                   "nothing else is rebuilt."),
    "nothing": "Nothing changed.",
    "waiting": ("An instrument change is on its way (business change #{seq}, {status}): save these once it has "
                "ended."),
    "member_only": ("Only the member saves the reference price for selling here. A robot records these settings with "
                    "`hcb instrument set --exit-policy '{\"settings\": {…}}'`."),
    "stale": "The instrument changed since this was opened (it is version {seq} now): look at it again, then save.",
    "no_policy": "The instrument in force has no exit policy, so there is no reference price to set.",
    "body": "Send the values to save and the instrument version you saw: {\"values\": {…}, \"base\": n}.",
    "unknown": "{k}: not a setting of the reference price for selling.",
    "number": "{label}: a number.",
    "integer": "{label}: a whole number.",
    "min": "{label}: at least {lo}.",
    "positive": "{label}: more than 0.",
    "max": "{label}: at most {hi}.",
    "enum": "{label}: one of {labels}.",
    "text": "{label}: text of at most {n} characters, without control characters.",
    "secret": "{label}: never type a password, key or token here — keep them in the Vault.",
    "invalid": "{why}",
    "needed": ("{label}: the exit policy in force needs it, so it cannot be left empty here — type another value "
               "instead."),
    "needs_choice": "{label}: “{choice}” needs it — type it too, or keep “{keep}”.",
    "needs": "{label}: the exit policy in force is complete, and what you chose needs this too — type it as well.",
    "why": "the reference price for selling, saved on the Data tab",
    "event": "the reference price for selling saved by {who} (instrument version {seq}): {what}",
}


def _sale_value(f: dict, v: Any) -> tuple[Any, str]:
    from . import exit_policy
    w, lab = SALE_REF_WORDS, f.get("label") or f["id"]
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, ""
    t = f.get("type")
    if t in ("number", "integer"):
        n = exit_policy._num(v)
        if n is None:
            return None, w["number"].format(label=lab)
        if t == "integer" and not n.is_integer():
            return None, w["integer"].format(label=lab)
        if "min" in f and n < f["min"]:
            return None, (w["positive"].format(label=lab) if 0 < f["min"] < 1e-3 else
                          w["min"].format(label=lab, lo=exit_policy.js_num(f["min"])))
        if "max" in f and n > f["max"]:
            return None, w["max"].format(label=lab, hi=exit_policy.js_num(f["max"]))
        return exit_policy._plain(n), ""
    if t == "enum":
        opts = f.get("options") or []
        if v not in [o["id"] for o in opts]:
            return None, w["enum"].format(label=lab, labels=", ".join(o.get("label") or o["id"] for o in opts))
        return v, ""
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        return None, w["text"].format(label=lab, n=exit_policy.TEXT_MAX)
    s = str(v).strip()
    if len(s) > exit_policy.TEXT_MAX or CONTROL_RE.search(s.replace("\n", "").replace("\t", "")):
        return None, w["text"].format(label=lab, n=exit_policy.TEXT_MAX)
    return s, ""


def _sale_needs(fld: dict, k: str, old_s: dict, new_s: dict) -> str:
    w, f = SALE_REF_WORDS, fld.get(k) or {}
    lab = f.get("label") or k

    def word(p: str, v: Any) -> str:
        return next((o.get("label") or o["id"] for o in (fld.get(p) or {}).get("options") or [] if o["id"] == v),
                    str(v))
    for clause in f.get("when") or []:
        for p in clause:
            if p in SALE_REF_FIELDS and (fld.get(p) or {}).get("type") == "enum" and new_s.get(p) != old_s.get(p) \
                    and new_s.get(p) is not None and old_s.get(p) is not None:
                return w["needs_choice"].format(label=lab, choice=word(p, new_s[p]), keep=word(p, old_s[p]))
    return w["needs"].format(label=lab)


def sale_reference_view(b: dict) -> dict:
    w = SALE_REF_WORDS
    out: dict[str, Any] = {"present": False, "base": None, "title": w["title"], "lead": w["lead"],
                           "save_words": w["save"], "saved_words": w["saved"].format(seq="…"),
                           "save_tip": w["save_tip"], "bad_number": w["bad_number"],
                           "empty_hint": w["empty_hint"], "no_policy_words": w["no_policy"]}
    try:
        from . import exit_policy
        cur = current(b["id"])
        pol = (cur or {}).get("exit_policy") or {}
        out["base"] = cur["seq"] if cur else None
        if not cur or not pol:
            return out
        s = pol.get("settings") or {}
        fld = {f["id"]: f for f in exit_policy.fields()}
        act = {f["id"] for f in exit_policy.active_fields(pol, s)}
        prof = exit_policy.profiles().get(pol.get("profile")) or {}
        ref = exit_policy.option("reference", pol.get("reference")) or {}
        fields = []
        for k in SALE_REF_FIELDS:
            f = fld.get(k)
            if not f:
                continue
            kind = "number" if f.get("type") in ("number", "integer") else "enum" if f.get("type") == "enum" else "text"
            x: dict[str, Any] = {"id": k, "label": f.get("label") or k, "help": f.get("help") or "", "kind": kind,
                                 "integer": f.get("type") == "integer", "value": s.get(k), "active": k in act,
                                 "when": f.get("when") or [], "placeholder": w["placeholder"]}
            for m in ("min", "max"):
                if m in f:
                    x[m] = exit_policy._plain(float(f[m]))
            if kind == "enum":
                x["options"] = [{"id": o["id"], "label": o.get("label") or o["id"]} for o in f.get("options") or []]
            fields.append(x)
        rev = str(s.get(exit_policy.REVISION) or "")
        mark = _sale_mark(b, cur)
        vals = (mark or {}).get("values") if isinstance((mark or {}).get("values"), dict) else None
        if mark and mark.get("at") and (mark.get("version") == cur["id"] or (
                vals and all(s.get(k) == v for k, v in vals.items()))):
            who = "you" if caller.is_member(mark.get("by")) else str(mark.get("by") or "")
            st = {"by": mark.get("by") or "", "by_kind": mark.get("by_kind") or "member", "at": mark.get("at"),
                  "words": w["set_member"].format(who=who, when=_ago(mark.get("at")))}
        else:
            st = {"by": cur.get("by") or "", "by_kind": cur.get("source") or "", "at": cur.get("created_at"),
                  "words": w["set_other"].format(who=_who(cur.get("source") or "", cur.get("by") or ""),
                                                 when=_ago(cur.get("created_at")))}
        ch = _carrying_change(b["id"])
        from . import business_change
        out.update({"present": True,
                    "profile_words": w["profile"].format(profile=prof.get("label") or pol.get("profile"),
                                                         reference=ref.get("label") or pol.get("reference") or ""),
                    "fields": fields,
                    "revision": {"value": rev, "words": w["revision"].format(rev=rev) if rev else w["revision_none"]},
                    "set": st,
                    "waiting": w["waiting"].format(seq=ch["seq"], status=business_change.STATUS_WORDS.get(
                        ch["status"], ch["status"]).lower()) if ch else None})
        return out
    except Exception as e:
        events.emit("error", f"the reference price for selling could not be read: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return {**out, "present": False}


def save_sale_reference(b: dict, body: Any, who: str) -> dict:
    from . import exit_policy
    w = SALE_REF_WORDS
    if not caller.is_member(who):
        raise Refused("member_only", w["member_only"])
    if not isinstance(body, dict) or not isinstance(body.get("values"), dict):
        raise Invalid([w["body"]])
    bid = b["id"]
    cur = current(bid)
    pol = (cur or {}).get("exit_policy") or {}
    if not cur or not pol:
        raise Refused("no_policy", w["no_policy"])
    try:
        base = int(body.get("base"))
    except (TypeError, ValueError):
        base = None
    if base != int(cur["seq"]):
        raise Refused("stale", w["stale"].format(seq=cur["seq"]))
    ch = _carrying_change(bid)
    if ch:
        from . import business_change
        raise Refused("waiting", w["waiting"].format(seq=ch["seq"], status=business_change.STATUS_WORDS.get(
            ch["status"], ch["status"]).lower()))
    fld = {f["id"]: f for f in exit_policy.fields()}
    errs: list[str] = []
    settings = dict(pol.get("settings") or {})
    given: dict[str, Any] = {}
    for k, v in body["values"].items():
        if k not in SALE_REF_FIELDS or k not in fld:
            errs.append(w["unknown"].format(k=str(k)[:60]))
            continue
        val, why = _sale_value(fld[k], v)
        if why:
            errs.append(why)
            continue
        given[k] = val
        if isinstance(val, str):
            n = len(errs)
            _secrets(errs, [(k, val)])
            if len(errs) > n:
                errs[n:] = [w["secret"].format(label=fld[k].get("label") or k)]
    if errs:
        raise Invalid(errs)
    for k, val in given.items():
        if val is None:
            settings.pop(k, None)
        else:
            settings[k] = val
    row = resolve(cur["route"])
    g = grammar()
    new, rep = exit_policy.clean({**pol, "settings": settings}, family=g.family(row["family"]) if row else None,
                                 sell=g.sells[g.si[row["sell_bundle"]]] if row else None)
    had = exit_policy.clean(pol, family=g.family(row["family"]) if row else None,
                            sell=g.sells[g.si[row["sell_bundle"]]] if row else None)[1]
    bad = [e for e in rep["validation_errors"] + ([rep["conflict"]] if rep["conflict"] else [])
           if e not in had["validation_errors"] and e != had.get("conflict")]
    if bad or not new:
        raise Invalid([w["invalid"].format(why=e) for e in bad] or [w["no_policy"]])
    if had.get("binding_status") == "bound":
        act = {f["id"] for f in exit_policy.active_fields(pol, pol.get("settings") or {})}
        gone = [k for k, val in given.items() if val is None and k in act and not fld[k].get("optional")
                and (pol.get("settings") or {}).get(k) not in (None, "")]
        if gone:
            raise Invalid([w["needed"].format(label=fld[k].get("label") or k) for k in gone])
    old_s, new_s = pol.get("settings") or {}, new.get("settings") or {}
    if had.get("binding_status") == "bound" and rep.get("binding_status") == "draft":
        was = set(had.get("missing_bindings") or [])
        newly = [k for k in rep.get("missing_bindings") or [] if k not in was]
        if newly:
            raise Invalid([_sale_needs(fld, k, old_s, new_s) for k in newly])
    changed = [k for k in SALE_REF_FIELDS if old_s.get(k) != new_s.get(k)]
    if not changed:
        return {"said": w["nothing"], "view": sale_reference_view(db.business(bid) or b)}
    with db._write_lock:
        now_cur = current(bid)
        if not now_cur or now_cur["id"] != cur["id"]:
            raise Refused("stale", w["stale"].format(seq=(now_cur or cur)["seq"]))
        rec = store(db.business(bid) or b, {**_of_row(cur), "exit_policy": new}, source="member",
                    chosen_by=cur.get("chosen_by") or "robot", by=who, why=w["why"],
                    assessment_id=cur.get("assessment_id"), override=bool(cur.get("override")),
                    accepted_by=cur.get("accepted_by") or "", quiet=True)
        mark = _sale_mark(db.business(bid) or b, cur)
        pvals = (mark or {}).get("values") if isinstance((mark or {}).get("values"), dict) else None
        keys = {k for k in ((mark or {}).get("keys") or [])
                if pvals is None or (k in pvals and old_s.get(k) == pvals[k])}
        keys |= {k for k in changed if new_s.get(k) is not None}
        keys -= {k for k in changed if new_s.get(k) is None}
        db.merge_meta(bid, **{SALE_REF_META: {"by": who, "by_kind": "member", "at": time.time(), "keys": sorted(keys),
                                              "values": {k: new_s[k] for k in sorted(keys) if k in new_s},
                                              "reference": exit_policy.reference_of(new), "version": rec["id"]}})
    live = all(k in ("max_age_min", "missing_reference") for k in changed)
    if live:
        try:
            from . import execution
            execution.follow_live(db.business(bid) or b)
        except Exception:
            pass
    events.emit("user", w["event"].format(who=who, seq=rec["seq"], what=", ".join(
        f"{k} {new_s.get(k) if new_s.get(k) is not None else 'empty'}" for k in changed)), business_id=bid)
    events.state(bid, "data")
    events.state(bid, "exit")
    return {"said": (w["saved"] if live else w["saved_plan"]).format(seq=rec["seq"]),
            "view": sale_reference_view(db.business(bid) or b)}


@router.get("/api/businesses/{bid}/data/sale-reference")
def get_sale_reference(bid: str):
    return sale_reference_view(_biz(bid))


@router.put("/api/businesses/{bid}/data/sale-reference")
def put_sale_reference(bid: str, body: Any = Body(default=None), request: Request = None):
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    try:
        return save_sale_reference(b, body, caller.label(request))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except Refused as e:
        raise HTTPException(403 if e.code == "member_only" else 409, {"code": e.code, "detail": e.text}) from None
