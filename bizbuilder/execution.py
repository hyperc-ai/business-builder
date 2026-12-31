"""The exit / execution system: how a business sells what it bought — the repricer service, its gate, its price record."""
from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, workflow_schema

router = APIRouter()


ROLE = "exit"
TITLE_BUILD, TITLE_REBUILD = "Build the exit", "Rebuild the exit"
CATEGORY = "exit"
TASK_CATEGORY = "execution"
TASK_REF = "exit:"
SCRIPT_PREFIX = "exit:"
PLAN_FILE, SCRIPT_FILE, RETRO_FILE, KIT_FILE = "exit/plan.json", "exit/repricer.py", "exit/retro.json", "exit/hcb_exit.py"
SKILL = "skills/exit.md"
KIT_SRC = pathlib.Path(__file__).resolve().parent / "data" / "exit_kit" / "hcb_exit.py"
IMAGES_KIT_SRC = KIT_SRC.with_name("hcb_images.py")
IMAGES_KIT_FILE = "exit/hcb_images.py"

STATUSES = ("building", "gated", "ready", "running", "paused", "held", "stale", "failed", "retired")
ACTIVE = ("ready", "running", "paused", "held", "stale")
DRAFT = ("building", "gated", "failed")
KINDS = ("reference", "target", "list", "reprice", "order", "accept", "fill", "cancel", "hold", "closeout", "verify",
         "revise")
ACTIONS = ("list", "reprice", "order", "accept", "cancel", "hold", "closeout", "revise")
PRICED = ("list", "reprice", "order", "accept", "closeout")
WAIT_HELD = ("list", "reprice", "order", "accept")
VENUE_ACTIONS = ("list", "reprice", "order", "accept", "cancel", "closeout", "revise")
DECISION_FIELDS = ("position", "action", "price", "qty", "reason", "reference", "venue", "data")
DECISIONS_MAX = 5000
MODES = ("auto", "checklist", "dry", "member")
EVENT_STATUSES = ("planned", "sent", "confirmed", "failed", "task", "skipped", "mismatch", "unknown")
SALE_KINDS = ("accept", "closeout")
SELLS = SALE_KINDS + ("order",)
ON_VENUE = ("confirmed", "sent", "mismatch", "unknown")
OPEN_POS = ("open", "pending", "stale")

CADENCE_MIN_S, CADENCE_MAX_S = 5.0, 30 * 86400.0
CADENCE_DEFAULT_S = 15 * 60.0
VERIFY_DEFAULT_MIN_S = 3600.0
TICK_S = 2.0
BACKOFF_MIN, BACKOFF_MAX = 10.0, 600.0
HOLD_AFTER_CRASHES = 7
STABLE_S = 600.0
STOP_GRACE_S = 5.0
MEMORY_DEFAULT_MB, MEMORY_MIN_MB, MEMORY_MAX_MB = 256, 64, 2048
LEASE_FLOOR_MB = 64
LOG_DIR = "exit-logs"
LOG_MAX_BYTES = 2_000_000
BUILD_EVERY_S = 6 * 3600.0
BUILD_ATTEMPTS = 3
BUILD_STAGES = ("fit", "execute", "monitor")
BUILD_PASS_S = 60.0
EXIT_TURN_S = 6 * 3600.0
STALE_CHECK_S = 60.0
HEALTH_KEEP_DAYS = 7
PRICES_KEEP_DAYS = 400
HEARTBEAT_ROW_S = 60.0
SENT_CONFIRM_S = 600.0
SALE_SETTLE_LAG_S = 600.0
FILL_SKEW_S = 5.0
FILL_CLOCK_SLACK_S = 300.0
FAIL_BACKOFF_MAX_S = 3600.0
ERROR_MAX = 1000
VERIFY_KEEPALIVE_S = 3600.0
VENUE_RECHECK_MAX_S = 3600.0
VENUE_QUIET_S = 600.0
VENUE_TELL_S = 6 * 3600.0
VERIFY_KEEP_DAYS = 30
TASK_TOLERANCE_PCT = 1.0
TEST_TIMEOUT_S = 120.0
RETEST_EVERY_S = 1800.0
TEST_WAIT_EVERY_S = 600.0
TEST_WAIT_MAX_S = 3600.0
RETEST_PASS_S = 30.0
DISCOVER_MAX_BYTES = 256 * 1024 * 1024
DISCOVER_MAX_ROWS = 500_000
DISCOVER_SAMPLE_MAX = 50
DISCOVER_SHARE = 0.8
RETRO_ITEMS_MIN = 3
RETRO_MAX_ERROR_PCT = 50.0
PRICE_KINDS = ("list", "reprice", "order")
SALE_ACTIONS = ("list", "reprice", "order", "accept")
TRANCHE_ACTIONS = ("order", "accept", "list")
STEP_UPDATES = ("pace_markdown", "pulse_and_pace")
REVIEWED_UPDATES = ("pulse_and_pace", "match_reference", "pace_markdown", "zero_order_markdown")
ROUTE_RESERVE = {"patient_block": SALE_ACTIONS, "incoming_offers": ("accept",), "reserve_auction": ("accept",)}
ROUTE_BOUNDS = ("benchmark_reprice", "lowest_competing_ask")
FIXED_ASK_ROUTES = ("fixed_ask_resale", "campaign_fixed_fee", "campaign_daily_spend", "sales_labor",
                    "calendar_release")
LADDER_ROUTES = ("markdown", "price_and_spend")
TRANCHE_ROUTES = ("staged_sale", "dealer_tranches")
TARGET_ROUTES = ("profit_target",)
WINDOW_ROUTES = ("calendar_release", "delivery_window", "seasonal_service_kit")
TWO_STAGE_ROUTES = ("two_channel_fallback",)
BLOCK_ROUTES = ("block_sale", "patient_block")
RELIST_ROUTES = ("reserve_auction",)
CLEAR_ROUTES = ("fee_date_clearance",)
STEP_RESERVE_ROUTES = ("incoming_offers",)
OFFSET_ROUTES = ("staged_sale",)
FINAL_SALES = ("take_available", "clearance")
STATE_LIMITS = ("floor", "cap", "tick", "max_step_pct", "reserve", "accept_reserve", "limit", "zero_cut_pct",
                "review_min", "tranche_pct", "tranche_min", "execution", "update", "terminal", "residual", "salvage",
                "close_rule", "asking_price", "ladder_pct", "route_review_min", "min_hold_min", "target_fraction",
                "restore_above_pct", "window_start_min", "window_end_min", "clear_pct", "tranche_offset",
                "pulse_minutes", "handoff_min", "whole_block", "block_min", "max_listings", "qty_step",
                "clear_lead_min")
LOG_ROTATE_CHECK_S = 10.0
EVIDENCE_ITEMS_KEPT = 50
EVIDENCE_CHARS = 1000
TEXT_MAX = 2000
EXIT_CONSENT_VERSION, EXIT_CONSENT_BASE = 2, 1
EXIT_SCOPE = ("list", "reprice", "sell", "accept_bid", "cancel_listing")
CONSENT_KEY = "autopilot_exit_consent"
HAS_PLANS = "exit_plans"
LIVE_REFERENCES = ("dealer_tiers", "executable_depth")

LEVELS = ("must", "conditional", "recommended", "warning")
VERDICTS = ("PASS", "FAIL", "UNVERIFIED", "N/A")
ITEMS = (
    (1, "must", "The instrument's exit is bound"),
    (2, "must", "The data collected covers the reference"),
    (3, "conditional", "Price discovery tested"),
    (4, "must", "The initial price is retro-tested"),
    (5, "conditional", "PID-like regulation configured"),
    (6, "conditional", "Buy Box jump-under configured"),
    (7, "conditional", "Dealer ladder configured"),
    (8, "conditional", "Book depth handling configured"),
    (9, "must", "Floor, horizon, final sale and residual bound"),
    (10, "must", "Dry run"),
    (11, "conditional", "Venue action tested"),
    (12, "must", "Health"),
    (13, "warning", "The sale follows the history's labels"),
)
ITEM = {n: {"n": n, "level": lv, "title": t} for n, lv, t in ITEMS}
CHECKLIST_ITEMS = (1, 2, 3, 4, 9, 10)
SIMILAR_METHODS = ("keywords", "embeddings")


db.register_schema("""
CREATE TABLE IF NOT EXISTS exit_plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  instrument_seq INTEGER,
  profile TEXT NOT NULL DEFAULT '',
  policy TEXT,
  plan TEXT,
  script TEXT NOT NULL DEFAULT 'exit/repricer.py',
  cadence_s REAL,
  verify_s REAL,
  status TEXT NOT NULL DEFAULT 'building',
  gate TEXT,
  created_by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  meta TEXT);
CREATE INDEX IF NOT EXISTS exit_plans_business ON exit_plans(business_id, seq);
CREATE TABLE IF NOT EXISTS exit_prices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  plan_id INTEGER,
  position_id TEXT NOT NULL,
  key TEXT NOT NULL DEFAULT '',
  venue TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  price REAL,
  prev_price REAL,
  qty REAL,
  reference REAL,
  floor REAL,
  cap REAL,
  reason TEXT NOT NULL DEFAULT '',
  policy_revision TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'planned',
  task_id INTEGER,
  data TEXT);
CREATE INDEX IF NOT EXISTS exit_prices_position ON exit_prices(business_id, position_id, id);
CREATE INDEX IF NOT EXISTS exit_prices_pos ON exit_prices(position_id, id);
CREATE INDEX IF NOT EXISTS exit_prices_task ON exit_prices(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS exit_prices_fill ON exit_prices(business_id, position_id) WHERE kind='fill';
CREATE INDEX IF NOT EXISTS exit_prices_plan ON exit_prices(plan_id, ts);
CREATE TABLE IF NOT EXISTS exit_health (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  plan_id INTEGER,
  ts REAL NOT NULL,
  source TEXT NOT NULL,
  ok INTEGER NOT NULL DEFAULT 1,
  detail TEXT NOT NULL DEFAULT '',
  cycle_ms REAL);
CREATE INDEX IF NOT EXISTS exit_health_business ON exit_health(business_id, ts);
CREATE TABLE IF NOT EXISTS exit_gate_checks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  plan_id INTEGER,
  at REAL NOT NULL,
  items TEXT NOT NULL,
  result TEXT NOT NULL,
  failing TEXT NOT NULL DEFAULT '[]',
  fingerprint TEXT NOT NULL DEFAULT '',
  accepted_at REAL,
  accepted_by TEXT,
  accepted_items TEXT);
CREATE INDEX IF NOT EXISTS exit_gate_checks_business ON exit_gate_checks(business_id, id);
""")
db.ensure_column("businesses", "autopilot_exit", "INTEGER NOT NULL DEFAULT 0")
db.ensure_column("exit_prices", "content_sha", "TEXT")
db.register_post_schema("CREATE INDEX IF NOT EXISTS exit_prices_content ON exit_prices(business_id, position_id, id) "
                        "WHERE content_sha IS NOT NULL;")
TABLES = ("exit_plans", "exit_prices", "exit_health", "exit_gate_checks")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))


_SELLER = "On a site the member allowed: skills/seller-work.md."
WORDS = {
    "no_business": "this command needs a business (HCB_BUSINESS is not set)",
    "no_instrument": ("no instrument is recorded for this business: the exit system is built from it — `hcb instrument "
                      "show`"),
    "child_only": "`hcb exit {cmd}` is the exit service's own call (its identity: X-HCB-Script exit:<business>)",
    "script_only": ("the exit service of “{name}” may call only {cmds} — `{cmd}` is not one of them (its repricer "
                    "decides, the app records; everything else is a robot's)"),
    "script_other": "this exit service belongs to another business ({script})",
    "robot_refused": ("the exit robot builds the exit system only: `{cmd}` is not its to run (it never proposes, sizes, "
                      "pays, commits, fits or changes the instrument — `hcb instrument discrepancy` reports a "
                      "difference)"),
    "plan_first": "record the plan first: `hcb exit plan --file exit/plan.json` (then `hcb exit test`, `hcb exit gate`)",
    "no_script": "{script} does not exist in the business folder: write it first (decide/act/verify, skills/exit.md)",
    "test_running": "a dry run of the repricer is running already — wait for its answer",
    "draft_stale": ("exit plan #{seq} was built for instrument version {built}; the instrument is now version {now} — "
                    "it is retired, never made ready: record the plan again for the instrument as it is (`hcb exit "
                    "plan --file exit/plan.json`, then `hcb exit test` and `hcb exit gate`)"),
    "record_off": ("“Autopilot: exit / execution” is OFF: no robot changes a price on the venue — the member sets them "
                   "from their checklist (`hcb exit record` records a {kind} only while it is ON, or as --status "
                   "planned)"),
    "file_outside": "{what}: a file inside the business folder (got {path!r})",
    "file_missing": "{what}: {path} does not exist",
    "unknown_position": "position {pid!r} is not an open position of this business",
    "kind": "kind: one of " + "|".join(KINDS),
    "status": "status: one of " + "|".join(EVENT_STATUSES),
    "price": "price: a positive number",
    "plan_object": "the plan: a JSON object (exit/plan.json — skills/exit.md \"The plan\")",
    "plan_unknown": "{k}: not a field of the plan (fields: {fields})",
    "plan_reference": "reference: {{source, tables: [{{path, fields, time_field?, max_age_min?}}], similarity?, live?}}",
    "plan_source": "reference.source: text — where the price comes from (the policy's reference: {ref})",
    "plan_tables": "reference.tables: a list of {path, fields[], time_field?, max_age_min?} (the collected data it reads)",
    "plan_table": "reference.tables[{i}]: {why}",
    "plan_similarity": ("reference.similarity: {method: keywords|embeddings|exact_key|none, terms?, fields?, "
                        "min_comps?, threshold?}"),
    "plan_text": "{k}: text of at most {n} characters",
    "plan_number": "{k}: a number ≥ 0 (or null)",
    "plan_floor_cap": "floor ({floor}) is above cap ({cap})",
    "plan_cadence": "cadence: how often the repricer looks — 5s to 30d (e.g. 30s, 5m, 2h, 1d)",
    "plan_cadence_pulse": ("cadence: at most the Buy Box pulse's time under the rival ({pm} min) — a longer one keeps "
                           "the ask under the rival until the next look (gate item 6)"),
    "plan_cadence_why": "cadence_why: why this cadence (how fast the market moves, the venue's rate limits) — text",
    "plan_verify": "verify: how often verify() compares the venue with the record — 5s to 30d, or omitted",
    "plan_memory": f"memory_mb: the service's memory, {MEMORY_MIN_MB} to {MEMORY_MAX_MB} MB",
    "plan_data_needs": "data_needs: a list of what the collectors must keep collecting for this exit (text)",
    "plan_section": "{k}: an object (skills/exit.md \"The plan\")",
    "plan_labels": "labels.{k}: the id of a method of the labels report (research/LABELS.md), or null",
    "plan_labels_identity": "labels.identity: one of {ids}",
    "plan_labels_window": "labels.window_days: a number of days ≥ 0",
    "retro_object": ("the retro test: {method, items: [{key, initial_price, comparables?, realized_price?, "
                     "realized_profit?, predicted_profit?, qty?, sold_qty?, days_to_sell?}], summary: {...}}"),
    "retro_items": f"items: at least one item (the gate wants {RETRO_ITEMS_MIN} or more)",
    "retro_item": "items[{i}]: {why}",
    "retro_summary": "summary: an object {items?, median_error_pct?, sell_through?, converged?, notes?}",
    "discover_method": "method: keywords or embeddings",
    "discover_table": "table: a CSV, JSONL or Parquet file inside the business folder",
    "discover_big": "table: {path} is {mb} MB — over {cap} MB: point it at a smaller extract",
    "discover_field": "{what} {field!r} is not a column of {path} (columns: {cols})",
    "discover_keywords": "keywords: the words every match must hold, e.g. \"{title}\" or \"near mint, -foil\"",
    "discover_items": ("no item to try it on: no open position, no placed or proposed portfolio and no data/catalog "
                       "file"),
    "table_wait": "the table is read with its own memory, which is not free now ({why}) — run it again in a minute",
    "table_unreadable": "{path}: cannot be read ({why})",
    "table_slow": "the table's read took longer than {s} s — no verdict now: it is checked again in a minute",
    "table_big_result": ("{path}: the scan's result is larger than the app reads back — ask for a smaller --sample or "
                         "narrower --keywords"),
    "table_big_result_embed": ("{path}: the documents' text is larger than the app reads back — use a shorter --field "
                               "(e.g. title) or --method keywords"),
    "data_unchecked": ("the data could not be checked for {age} ({why}) — longer than the policy lets a reference age: "
                       "no verdict is no fresh data"),
    "notice_data_unchecked": ("The data the exit reads could not be checked since {since} ({why}) — it is tried again; "
                              "automatic execution stops once the data last seen fresh is older than the policy's max "
                              "age."),
    "notice_memory_over": ("The exit plan's memory_mb ({mb} MB) is more than one operation may use here ({most} MB): "
                           "the exit service runs with {most} MB — the exit robot's next rebuild must need less."),
    "plan_memory_over": ("memory_mb: {mb} MB is more than one operation may use on this machine ({most} MB) — the "
                         "repricer must need less (memory_mb in exit/plan.json, {most} MB at most)"),
    "test_wait": ("the dry run needs its own memory, which is not free now ({why}) — the app runs it and the gate "
                  "again by itself once memory is free: end your run with `hcb done` (never `hcb blocked` for this)"),
    "next_test_wait": ("Plan #{seq}: its dry run waits for memory on the shared host — the app runs it and the gate "
                       "again by itself."),
    "gate_wait": ("the app runs this gate again by itself once that memory is free: end your run with `hcb done`, "
                  "saying the gate waits for memory (never `hcb blocked` for this)"),
    "next_gate_wait": ("Plan #{seq}: its gate waits for memory on the shared host — the app runs it again by "
                       "itself."),
    "next_gate_left": "Plan #{seq}: its gate was not run yet — the app runs it by itself.",
    "next_gate_held": "Plan #{seq}: its gate is still to run — the app runs it once the business runs again.",
    "gate_left": ("exit plan #{seq} was left without its gate (its dry run is done, no exit robot works on it): the "
                  "app runs the gate itself"),
    "gate_left_detail": "the exit robot ended before its gate was judged",
    "gate_changed": ("the repricer of exit plan #{seq} changed after its gate, which waited only for a first position "
                     "(no exit robot works on it): the app runs its dry run and its gate again itself"),
    "gate_changed_detail": "its repricer changed after its dry run",
    "gate_given_up": ("the app could not run the gate of exit plan #{seq} by itself ({why}) — the plan is the exit "
                      "robot's again"),
    "review_gate_wait": "plan #{seq}: its gate waits for the app since {since} ({tries} tries so far): {why}",
    "gate_given_up_note": ("“{name}”: the app could not run the gate of exit plan #{seq} for a day (its memory never "
                           "came) — Build the exit system again on the Execute tab when the machine is less busy."),
    "moot_memory": ("plan #{seq} only waits for its dry run, which waits for memory on the shared host — the app runs "
                    "it and the gate again by itself"),
    "moot_gate_memory": ("plan #{seq} only waits for its gate, which waits for memory on the shared host — the app "
                         "runs it again by itself"),
    "moot_passed": "plan #{seq} was built and passed its gate since",
    "moot_replaced": "plan #{seq} it was about is {status} — the exit robot builds for the plan in force",
    "moot_not_asked": "the “{title}” robot ended blocked — the member is not asked: {why}",
    "moot_put_away": "Nothing to answer now: {why}.",
    "moot_event": "question #{id} of the “{title}” robot put away: {why}",
    "embed_unavailable": "embeddings: {why}",
    "notice_checklist": ("The exit gate allows the checklist only ({wait}): the exit service computes the "
                         "prices and you set them from your checklist — automatic execution waits for the gate."),
    "notice_stale": ("The instrument changed since this exit plan was built ({why}): {then}{meanwhile} — a stale plan "
                     "is never executed automatically."),
    "stale_then": {"robot": "the exit robot rebuilds it",
                   "bind": ("it is rebuilt once the instrument's exit policy or its level is bound — the Instrument "
                            "tab says who binds what"),
                   "spent": ("the exit robot's tries for instrument version {n} are spent — “Rebuild the exit system” "
                             "tries again"),
                   "button": "“Rebuild the exit system” rebuilds it",
                   "none": "it is rebuilt once Discover records the instrument again (`hcb instrument show`)"},
    "next_stale_none": "Plan #{seq} runs in checklist mode until an instrument is recorded again: {then}.",
    "review_fix": {"regate": ("reported — the repricer changed after its gate: `hcb exit test` and `hcb exit gate` "
                              "again"),
                   "fails": "reported — the Execute tab lists what fails",
                   "rebuild": "reported — the Execute tab lists what fails; {then}",
                   "evidence_stale": "plan #{seq} ({status}): its gate is out of date — the repricer changed after it",
                   "evidence": "plan #{seq} ({status}): items {items} fail"},
    "stale_meanwhile": "; the open positions go on in checklist mode meanwhile",
    "next_stale": "Plan #{seq} runs in checklist mode until it is rebuilt for instrument version {n}: {then}.",
    "next_no_plan_trigger": ("No exit plan yet for instrument version {n}: its exit is a trigger whose level is not set "
                             "({terms}) — {where}; the exit system is built once it is set."),
    "notice_data_off": ("The business is paused (DATA is off): its data collection is stopped and no robot runs, but "
                        "the exit service goes on selling the positions it holds (a Buy Box pulse is still restored, "
                        "the close-out at the horizon still goes). Its collectors are stopped, so the reference it "
                        "reads ages: once it is older than the policy allows, the policy's “When the reference is "
                        "missing” decides. To stop selling too, press Stop."),
    "notice_script_changed": ("The repricer changed after its gate: the exit service waits for a new dry run and gate "
                              "(the exit robot's `hcb exit test`, `hcb exit gate` — or Rebuild the exit system on the "
                              "Execute tab)."),
    "notice_simulated": "This market takes no real orders (its outcomes are simulated): no venue action is sent.",
    "notice_no_positions": "No open position: the exit service starts when the first one opens.",
    "notice_first_position": ("No open position yet: when the first one opens, the app runs the exit's dry run on it "
                              "and the gate again by itself — then the service starts."),
    "simulated": "a simulated market: nothing is sent to a venue",
    "d_object": "decisions[{i}]: an object {{position, action, price, qty, reason, reference, venue}}",
    "d_action": "decisions[{i}].action: one of " + "|".join(ACTIONS),
    "d_position": "decisions[{i}].position: {pid!r} is not an open position of this business",
    "d_twice": "decisions[{i}]: a second decision for position {pid} in one cycle",
    "d_over": ("{n} decisions over the {most} of one look were not read: decide them at the next look. The first of "
               "them: {ids}"),
    "v_over": "{n} positions over the {most} of one venue check were not read. The first of them: {ids}",
    "d_price": "decisions[{i}].price: a positive finite number for {action}",
    "d_qty": "decisions[{i}].qty: more than 0 and at most the position's {qty}",
    "d_qty_filled": ("decisions[{i}].qty: more than 0 and at most the {qty} still held — {filled} of the position's "
                     "{held} sold on the venue (the fills found, the sales confirmed or still on their way) since the "
                     "ledger last counted it"),
    "d_floor": "decisions[{i}].price: {price} is below the floor {floor} (only a close-out at the horizon may be)",
    "d_cap": "decisions[{i}].price: {price} is above the cap {cap}",
    "d_reason": "decisions[{i}].reason: why — text of at most 500 characters",
    "d_step": ("decisions[{i}].price: a markdown of {pct}% in one review — the policy's max_step_pct is {max}% "
               "(the pace controller cuts at most that)"),
    "d_review": ("decisions[{i}].price: a cut {ago} after the last price change — the policy's review interval "
                 "(review_min) is {review}: the ask is cut at most once a review (the close-out at the horizon "
                 "excepted)"),
    "d_closeout": ("decisions[{i}]: a close-out before the horizon ({at}) — the policy's terminal sale is at H; before "
                   "it, list or reprice"),
    "d_reserve": ("decisions[{i}].price: {price} is below the reserve {reserve} — the instrument's minimum sale price "
                  "(a firm bid at or above it is accepted; only the final sale at the horizon may go below it)"),
    "d_limit": ("decisions[{i}].price: {price} is below the resting sell limit {limit} — the policy's limit (only the "
                "final sale at the horizon may go below it)"),
    "d_residual": ("decisions[{i}]: the policy's final sale is residual only — nothing is sold at the horizon below "
                   "the floor, the reserve or the limit; what is unsold goes to the residual ({residual}){salvage}"),
    "d_residual_salvage": ", at the salvage {salvage} at least",
    "d_at_h": ("decisions[{i}]: the instrument sells at the horizon ({at}) — no {action} before it (hold until "
               "then)"),
    "d_tranche": ("decisions[{i}].qty: {qty} is more than one tranche — the policy offers {pct}% of the position "
                  "({most}) at a time"),
    "d_tranche_gap": ("decisions[{i}].qty: {used} offered as tranches within the last {every} — the tranche interval "
                      "(tranche_min) allows {most} a tranche: {left} more now"),
    "d_tranche_first": ("decisions[{i}]: the route's first tranche is one tranche interval ({every}) after entry — "
                        "not before {at} (staged_sale: offsets from entry)"),
    "tranche_waits": ("waits: {used} offered as tranches within the last {every} — the tranche interval allows {most} "
                      "a tranche (the next one when the interval has passed)"),
    "d_window_open": ("decisions[{i}]: the route sells only in its window — no {action} before {at} "
                      "(window_start_days from entry; hold until then)"),
    "d_handoff_early": ("decisions[{i}]: the route sells retail first — no dealer sale before {at} (window_end_days "
                        "from entry); a buyer's bid taken on the retail venue: give data.channel \"retail\""),
    "d_handoff_closed": ("decisions[{i}]: the route's retail window closed at {at} (window_end_days from entry) — only "
                         "the dealer takes the balance now, no {action} on the retail venue"),
    "d_whole_block": ("decisions[{i}].qty: {qty} — the route sells the whole block ({block}) or nothing: a smaller bid "
                      "leaves it to the residual at H (hold until a bid for the whole block)"),
    "d_relists": ("decisions[{i}]: the route allows {n} auction listings (relist_count {m}) and the lot had {runs} — "
                  "it waits for the fallback at H"),
    "d_window_closed": ("decisions[{i}]: the route's window closed at {at} (window_end_days from entry) — no {action} "
                        "after it; only the close-out at the horizon sells"),
    "d_clearance": ("decisions[{i}].price: {price} is below the route's clearance ask {low} — {pct}% under the opening "
                    "ask {opening} at most (markdown_fraction), an ask or a bid accepted; only the final sale at the "
                    "horizon may go below it"),
    "d_clear_early": ("decisions[{i}].price: {price} is below the opening ask {opening} — the route's clearance "
                      "markdown goes from {at} on ({when}); until then the opening ask is kept and nothing is sold "
                      "below it (a bid accepted too)"),
    "clear_when": {"lead": "{lead} before the horizon: lead_days", "h": "the horizon itself: no lead_days is bound"},
    "d_fixed": ("decisions[{i}].price: the policy's update is a fixed ask — its opening ask {ask} (the first ask set "
                "since the fixed ask began) is kept (only the final sale at the horizon sells at another price)"),
    "d_zero_cut": ("decisions[{i}].price: a markdown of {pct}% in one review — the policy's zero-order cut "
                   "(zero_cut_pct) is {max}%"),
    "d_zero_order": ("decisions[{i}].price: an order arrived {ago} ago, within the review — the zero-order markdown "
                     "cuts only after a review without an order"),
    "d_review_route": ("decisions[{i}].price: a cut {ago} after the last price change — the route's review interval "
                       "(review_days) is {review}: the ask is cut at most once a review (the close-out at the horizon "
                       "excepted)"),
    "d_asking": ("decisions[{i}].price: {price} is not the route's fixed ask — its asking_price is {ask} (only the "
                 "final sale at the horizon sells at another price)"),
    "d_ladder": ("decisions[{i}].price: {price} is below the route's markdown ladder — {pct}% of the opening ask "
                 "{opening} a review (markdown_fraction), {k} reviews since the listing: {low} at least"),
    "d_min_hold": ("decisions[{i}].price: the ask {cur} was set {ago} ago — the route keeps an ask {hold} at least "
                   "(min_hold_days) before the next repricing"),
    "d_target": ("decisions[{i}].price: {price} is below the take-profit level {level} — the entry {entry} plus the "
                 "route's target_fraction {tf}; only the final sale at the horizon may go below it"),
    "d_sell_only": "decisions[{i}]: the exit system only sells — a buy is never one of its decisions",
    "held_title": "The exit service of “{name}” stopped after {n} crashes in a row",
    "held_body": ("The exit service (the repricer the exit robot built for this business) crashed {n} times in a row "
                  "and is held. Last: {err}\n\nNothing is repriced or listed until it runs again; what is listed on "
                  "the venue stays at its last price. Its log is on the Execute tab."),
    "opt_restart": "Start the exit service again",
    "opt_rebuild": "Rebuild the exit system",
    "opt_keep": "Keep it stopped — I sell by hand",
    "held_bell": "The exit service of “{name}” is held after {n} crashes in a row — the Execute tab says why.",
    "held_answer": ("Answer with one of the question's three options: “{a}”, “{b}” or “{c}” — the exit service stays "
                    "held until you choose."),
    "typed_read": "“{name}”: your answer “{said}” was read as “{option}”.",
    "typed_again": ("“{name}”: your answer “{said}” was not read as one of the question's options{why} — the question "
                    "is open again. {how}"),
    "about_held": ("its exit service (the repricer the exit robot built, which sells the positions the business "
                   "holds), stopped after crashing several times in a row: start it again, rebuild the exit system, or "
                   "keep it stopped while the member sells by hand"),
    "about_sale": ("a sale its exit service sent to the venue whose outcome is unknown: did it go through (when sales "
                   "the venue reported are named in the options, which one it was), or did it not"),
    "price_item_member": ("#{id} is the member's price item: they mark it set (Done, or the Execute tab's “Mark as "
                          "set”) — the exit service puts it away itself when it no longer applies"),
    "notice_live_short": ("The last dry run did not read the venue's reference for every position ({why}): automatic "
                          "execution waits for a dry run that does — the app runs one again itself (or `hcb exit "
                          "test`, then `hcb exit gate`); the exit service computes the prices and you set them from "
                          "your checklist meanwhile."),
    "notice_data_unchecked_stop": ("The data the exit reads could not be checked ({why}): automatic execution waits — "
                                   "the exit service computes the prices and you set them from your checklist until a "
                                   "check of the data succeeds."),
    "notice_data_stale": ("The data the exit reads is too old for the policy ({why}): automatic execution waits — the "
                          "exit service computes the prices and you set them from your checklist until the collectors "
                          "bring fresh data."),
    "notice_data_wait": ("The data the exit reads is too old for the policy ({why}): the policy says wait when the "
                         "reference is missing — the exit service waits for fresh data: no position is listed, repriced "
                         "or sold at a new price (no price item, no venue act) until the collectors bring it; the "
                         "close-out at the horizon still goes."),
    "notice_data_unchecked_wait": ("The data the exit reads could not be checked ({why}): the policy says wait when the "
                                   "reference is missing — the exit service waits for fresh data: no position is "
                                   "listed, repriced or sold at a new price (no price item, no venue act) until a check "
                                   "of the data succeeds; the close-out at the horizon still goes."),
    "wait_hold": "waits for fresh data: the policy says wait",
    "notice_held_business": ("The business is held ({status}): the exit service is stopped — nothing is repriced, "
                             "listed or watched. What is already listed on the venue stays listed at its last price and "
                             "can still sell. It starts again when the hold ends."),
    "restarted": "the exit service was started again ({why})",
    "watchdog": "no heartbeat for {s} s (cadence {c} s): restarted by the app's watchdog",
    "gave_back": "it gave its memory back when the shared host needed it — restarted in {s} s (not a crash)",
    "built_failed": ("The exit robot could not build an exit system that passes its gate in {n} tries for instrument "
                     "version {seq} — the Execute tab lists what fails; “Rebuild the exit system” tries again."),
    "queued": "{title} queued: {why}",
    "queue_refused": "not queued: {why}",
    "rebuild_busy": "the exit robot is at work already — its run is on the Robots tab",
    "consent_member": ("Only the member switches “Autopilot: exit / execution” on for “{name}”: with it on the app "
                       "changes prices and sells on the venue — the member's money. {who} may switch it off, never on."),
    "consent_needed": ("“Autopilot: exit / execution” is switched on from its dialog (the Execute tab or Settings): it "
                       "asks the member's consent once — send autopilot_exit_consent {v} and autopilot_exit_scope"),
    "consent_scope": "what the dialog listed changed since it was opened — open it again",
    "consent_demo": "demo mode keeps automatic execution off — stop the demo first (Settings → Demo mode)",
    "consent_plan": ("Your plan does not include executing trades automatically — the exit service computes the prices "
                     "and you set them from your checklist."),
    "said_on": ("Automatic execution is on: the exit service changes prices on the venue within the exit gate — the "
                "Execute tab shows each change."),
    "said_on_gate": ("Automatic execution is on — it starts once the exit gate passes ({why}); until then the exit "
                     "service computes the prices and you set them from your checklist."),
    "said_off": "Automatic execution is off: the exit service computes the prices and you set them from your checklist.",
    "event_on": "Autopilot: exit / execution ON (by {who}) — the exit service may {scope} on the venue",
    "event_off": "Autopilot: exit / execution OFF (by {who}) — price changes go to the member's checklist",
    "rule_on": ("Exit autopilot ON: the exit service sells through your repricer's act() within the gate; never "
                "change a price on the venue by hand. " + _SELLER),
    "rule_off": ("Exit autopilot OFF: the member sets the exit service's prices from their checklist; never list, "
                 "reprice or sell on the venue yourself. " + _SELLER),
    "guide_on": ("Autopilot: exit / execution: ON — the app's exit service lists, reprices and sells on the venue "
                 "within the exit gate (the member's switch: you may switch it off, never on)"),
    "guide_off": ("Autopilot: exit / execution: OFF — the exit service computes the prices and the member sets them "
                  "from their checklist"),
    "task_list": "List {item} at {price}",
    "task_reprice": "Change the price of {item} to {price}",
    "task_order": "Place a sell order for {qty} × {item} at {price}",
    "task_accept": "Accept the bid of {price} for {qty} × {item}",
    "task_cancel": "Take the listing of {item} down",
    "task_revise": "Update the title, text or pictures of {item}",
    "task_closeout": "Sell {qty} × {item} at {price} — the horizon is here",
    "task_closeout_any": "Sell {qty} × {item} at {price} — close the position out",
    "task_body": ("The exit service computed this for {item} ({why}).\n\n{table}\n\nSet it on {venue}, then press "
                  "Done — the price is recorded as set. Dismiss skips it; the next change comes back here."),
    "task_venue_default": "the venue",
    "task_table": {"item": "Item", "qty": "Quantity", "current": "Current price", "target": "Target",
                   "reference": "Reference", "floor": "Floor", "cap": "Cap", "predicted": "P34's predicted profit",
                   "horizon": "Horizon", "revision": "Policy revision"},
    "set_by": "set by {who}",
    "withdrawn": {"closed": "Put away by the app: the position is no longer open — there is no price to set.",
                  "auto": ("Put away by the app: automatic execution sets this position's price on the venue itself "
                           "now."),
                  "hold": "Put away by the app: the exit service holds this position now ({reason})."},
    "not_current": "this price item was replaced or put away before it was done — nothing recorded",
    "stopped_before_act": "the exit service stopped before it acted — decided again at its next look",
    "unknown_settled": "the venue check shows it happened",
    "rekeyed": ("instrument version {old} → {new}: the exit it reads is the same (its notes changed) — the plan is "
                "the one for it, its gate and evidence kept"),
    "unstale": "the instrument's exit is the one it was built for again",
    "unstale_said": ("exit plan #{seq} is current again: the instrument's exit (version {n}) is the one it was built "
                     "for — its gate stands, nothing is rebuilt"),
    "unknown_not_done": "the venue check shows it did not happen — sent again under its first key",
    "unknown_waits": ("waits for the venue check of #{id} (its outcome is unknown): nothing new is sent for this "
                      "position before it says what happened"),
    "failed_shown": "the venue check shows it done, although act() said it failed — not sent again",
    "backing_off": "act() failed: sent again in {wait} (a failure in a row doubles the wait, at most an hour)",
    "nothing_filled": "the venue took the sale with nothing filled (qty_filled 0) — nothing sold, decided again",
    "failed_sale_waits": ("waits for the venue check after #{id} (act() said the sale failed): a sale is sent again only "
                          "once verify() shows it did not happen — the exit service checks the venue again within a "
                          "minute, then less often while the venue does not answer"),
    "orphan_acts": ("{n} venue acts had no answer when their exit service ended — their outcome is unknown: the venue "
                    "check settles them (nothing new is sent for their positions meanwhile)"),
    "fill_was_member": "the sale the member marked done: counted once",
    "fill_no_ts": ("fills[{i}] of {pid}: no ts — a fill needs the venue's time of the sale (epoch seconds) to be placed "
                   "against the ledger; until it is reported again with its ts it is held off what may be sold as "
                   "sold at the position's opening quantity"),
    "notice_unsettled": ("{n} venue acts have had no answer for {age} and no venue check has settled them — their "
                         "positions are held (nothing new is sent but a sale of what is certainly held, a sale's units "
                         "stay off what may be sold) until the venue check, verify(), says what the venue holds (a "
                         "sale it cannot tell about is asked of you)"),
    "notice_venue_quiet": ("The venue has not answered since {since} — positions held waiting for it: {n}. Nothing new "
                           "is sent for them (a sale's units stay off what may be sold); the exit service checks the "
                           "venue again at least every {every} and goes on by itself once it answers"),
    "venue_quiet_fix": ("reported — nothing new is sent into the venue for the held positions; the service checks it "
                        "again (backing off to every {every}) and goes on by itself once it answers; the member is told "
                        "after {tell} (the bell), and again once it answers"),
    "venue_unread_problem": ("the venue check has read none of the {n} open positions since {since} — the record is not "
                             "checked against the venue meanwhile"),
    "venue_quiet_bell": ("“{name}”: the venue has not answered the exit service since {since} — {what}. Nothing new is "
                         "sent into it meanwhile; the service keeps checking at least every {every} and goes on by "
                         "itself once it answers (the Execute tab)."),
    "venue_quiet_held": {"one": "1 held position waits for it", "many": "{n} held positions wait for it"},
    "venue_quiet_unread": {"one": "its venue check reads the 1 open position no more",
                           "many": "its venue check reads none of the {n} open positions"},
    "venue_back_bell": ("“{name}”: the venue answers the exit service again (it had not since {since}) — the service "
                        "goes on by itself."),
    "not_acted_no_answer": ("not acted: the venue did not answer the act before it in this look — decided again at the "
                            "next look"),
    "unk_sale_title": "Did the sale of {qty} × {item} at {price} go through on {venue}?",
    "unk_sale_body": ("The exit service sent this sale (#{id}, {when}) and never got the venue's answer; the venue checks "
                      "since cannot tell — no fill of its own, and a sale after it that no act claims (it may be this "
                      "one). Until it is settled its {qty} units stay off what may be sold. Look on {venue}: did it "
                      "sell? If it is one of the sales named in the answers, pick that one — it is then counted once."),
    "opt_sold": "It went through — the units are sold",
    "opt_sold_fill": "It went through — it is the venue's sale {fill} ({qty} at {price}, {when})",
    "opt_not_sold": "It did not go through — sell them again",
    "unk_sale_answer": "Answer with one of the question's options: {opts}.",
    "act_question_settled": "settled meanwhile — {how}: nothing to answer",
    "act_late_answer": "the venue's late answer came: {status}",
    "act_settled_already": "The venue already settled this sale (#{id}: {status}) — your answer changes nothing.",
    "act_position_closed": "its position is no longer open — the ledger holds none of it",
    "unk_sale_settled": "settled by {who}: {answer}",
    "may_act_no": {"mode": "automatic execution is no longer on — the member's checklist takes it",
                   "plan": "its plan no longer runs", "event": "it was settled meanwhile",
                   "closed": "its position is no longer open — nothing to sell",
                   "wait": ("the data the exit reads is too old and the policy says wait — no new price is set from "
                            "it (decided again once the collectors bring fresh data)"),
                   "qty": ("the ledger holds less now: {qty} is more than the {may} that may still be sold — decided "
                           "again at the next look")},
    "svc_other": "another exit service process runs for this business now — this one stops",
    "orphan": "an exit service process a previous run of the app left (pid {pid}) was stopped",
    "retested": "the app ran the dry run of plan #{seq} again now that a position is open: {result}",
    "retested_memory": "the app ran the dry run of plan #{seq} its memory was refused for earlier: {result}",
    "retested_gate": "the app ran the gate of plan #{seq} that was still to run: {result}",
    "retest_short": ("the app's dry run did not read the venue's reference ({why}) — automatic execution keeps "
                     "waiting; the checklist goes on"),
    "retest_refs": "a reference for {n} of {of} positions",
    "stale_script": "its repricer was rewritten since its gate (the rebuild's work)",
    "stale_script_due": "plan #{seq}'s repricer changed after its gate",
    "redo_conform": ("the member chose to rebuild the business to follow its instrument (business change #{seq}): "
                     "the exit follows it too"),
    "redo_reworded": ("the instrument's paragraph changed (version {old} → {new}) — on this route it is where the sale "
                      "is written: the exit is rebuilt to it"),
    "redo_reworded_what": "research/INSTRUMENT.md (version {new}) states the sale in other words than the plan was built for",
    "redo_marked": "the exit is due for a rebuild: {why}",
    "redo_done": "the exit robot rebuilt the exit to follow the instrument ({why})",
    "redo_cancelled": ("business change #{seq} was cancelled: the exit is no longer rebuilt for it (the plan in force "
                       "goes on)"),
    "redo_spent": ("“{name}”: the exit robot did not finish rebuilding the exit to follow the instrument in {n} tries "
                   "({why}). Execute tab → The exit plan → “Build the exit system”, with what it should know."),
    "notice_stale_script": ("The instrument changed since this exit plan was built ({why}) and its repricer was "
                            "rewritten since its gate: no price is set or decided until the new plan passes its gate "
                            "(Rebuild the exit system on the Execute tab if no exit robot is at work)."),
    "kept_paused": "kept stopped: plan #{seq} it replaces was stopped by the member",
    "cadence_kept": "the member's schedule (every {every}) carried over from plan #{seq}",
    "cadence_not_kept": ("Your exit schedule of every {every} (plan #{seq}) is not carried over to plan #{new} — {why}: "
                         "plan #{new} runs every {robot}, the cadence its gate judged."),
    "why": {"no_plan": "no exit plan", "archived": "archived",
            "held_business": "the business is held ({status})", "plan_status": "plan #{seq} is {status}",
            "gate": "its gate does not allow it", "no_positions": "no open position",
            "other_plan": "another plan runs now",
            "draft_gate": "plan #{seq} waits for its gate (items {items})"},
    "http": {"unknown_business": "unknown business",
             "accept_member": "Only the member accepts a failing exit gate item",
             "accept_must": "only a failing item that is not a must can be accepted",
             "accept_warning": "item {n} is a warning: it holds neither the checklist nor automatic execution",
             "accept_discovery": ("item 3 cannot be accepted: the price comes from similar items, so price discovery "
                                  "is tested before any price — the exit robot runs `hcb exit discover` on the "
                                  "collected data"),
             "accept_verify": ("item 11 cannot be accepted while the repricer's verify(state) is not shown: automatic "
                               "execution needs the venue check — the exit robot adds it to exit/repricer.py and runs "
                               "`hcb exit test` (the checklist goes on without it)"),
             "accept_none": "no exit gate to accept an item of",
             "accept_not_failing": "item {n} does not fail",
             "cannot_start": "the exit service cannot start: {why}",
             "cannot_run": "the exit service cannot run: {why}",
             "op": "op: start | stop | run_once",
             "held_member": "Only the member starts a held exit service again",
             "steer_secret": "the steer looks like it holds a secret — the Vault keeps credentials",
             "item": "item: the gate item's number",
             "dry_token": "dry decisions come from `hcb exit test` only (its token)",
             "event": "event: {eid!r} is not an exit event of this business",
             "verify_items": "items: a list of {position, ok, price_seen, qty_seen, fills, note}",
             "retro_sell_through": "summary.sell_through: a share from 0 to 1",
             "retro_converged": ("summary.converged: true or false (does the pace controller converge on the past "
                                 "data)"),
             "mark_kind": "this price item takes the listing down: no price to give"},
    "ev": {
        "bound": "exit policy {profile} bound (revision {rev})",
        "missing": "missing: {keys}",
        "report": "{why} — report it: `hcb instrument discrepancy --about terms`",
        "report_draft": ("{why} — the exit policy is a draft: the app asks the member to bind it (the Instrument tab); "
                         "it is not a discrepancy to report"),
        "trigger_gap": ("the instrument's exit is a trigger and its level is not set ({terms}) — {where}; the exit "
                        "service does not start until it is bound (never set it in the plan)"),
        "trigger_where": {"asked": "the member is asked (question #{q})",
                          "robot": "a “Correct the instrument” robot sets it",
                          "self": "the member sets it on the Instrument tab",
                          "dismissed": "the member sets it on the Instrument tab",
                          "": "the app asks the member"},
        "route_needs": "the route needs an exit policy",
        "own_ok": "the route's own sale ({sell}) with its terms in the plan",
        "own_missing": "the route's own sale needs the plan's {keys}",
        "live_share": "read live by the repricer: the dry run had a reference for {n} of {positions} positions",
        "live_wait": "read live by the repricer — the dry run shows it (`hcb exit test`)",
        "t_unreadable": "{path}: cannot be read ({err})",
        "t_no_column": "{path}: no column {cols}",
        "t_no_columns": "{path}: no column at all — it holds no data",
        "t_empty": "{path}: not one row — nothing collected yet",
        "t_old": "{path}: written {age} min ago — the reference may be {lim} min old at most ({slack} min more while "
                 "its collector is late)",
        "t_old_rows": "{path}: its newest row ({field}) is {age} min old — the reference may be {lim} min old at most "
                      "({slack} min more while its collector is late)",
        "t_no_time": "{path}: no time in {field} could be read — name the column that holds each row's time",
        "t_ok": "{path} ({cols} columns, newest row {age} min old)",
        "t_ok_mtime": "{path} ({cols} columns, written {age} min ago)",
        "na_live": "the reference is a dealer's quote or the book itself",
        "no_discover": "no `hcb exit discover` yet",
        "discover": "{method}: {matched} of {sample} items with ≥ {min_comps} matches in {table}",
        "discover_lookback": " (sales of the last {days} days)",
        "discover_no_time": ("{method}: {table} has no time field — the policy's lookback of {days} days cannot be "
                             "applied (`--time-field`)"),
        "discover_must": (" — the price comes from similar items: a must, never accepted (no price, not even the "
                          "checklist's, before discovery is tested)"),
        "no_retro": "no `hcb exit retro` yet",
        "retro_few": ("{n} items retro-tested ({method}), {realized} with the price they sold for — the gate wants "
                      "{min} or more with their realized price"),
        "retro_err": ("{n} items retro-tested ({method}), {realized} with the price they sold for: the initial price "
                      "is {err}% off it (the median) — at most {max}%"),
        "retro_sell_through": ", sell-through {st}",
        "pid": "gain {gain}, acceleration {acc}, max step {step}%; the retro {conv}",
        "conv": {"yes": "converges", "no": "does not converge",
                 "unsaid": "does not say whether it converges (summary.converged)"},
        "na_update": "the update is {update}",
        "na_update_none": "not a pace markdown",
        "bb_unbound": "undercut %, restore %, time under < cycle: not all bound",
        "bb_cadence": ("the service looks every {every}, longer than the {pm} min under the rival: a pulse lasts until "
                       "the next look (up to {upto} min under), so the aggressiveness would be {real}, not {score} — "
                       "the plan's cadence must be the time under or shorter"),
        "bb": ("{u}% under for {pm} min every {cm} min, restored {r}% above — aggressiveness {score} (drop × "
               "time-under share × {ppd} pulses a day)"),
        "na_bb": "not a Buy Box exit",
        "na_bb_update": "the Buy Box update is {update}: no jump-under (the ask follows the reference)",
        "dealer": "tiers {basis}, walk {walk}, liquidated by H: {liq}",
        "dealer_residual": ("tiers {basis}, walk {walk}; no final sale at H (residual only): what is unsold goes to "
                            "the residual ({residual})"),
        "dealer_residual_liq": ("tiers {basis}, walk {walk}: the plan liquidates by H, but the policy's final sale is "
                                "residual only — nothing is sold at H (the residual: {residual})"),
        "yes": "yes", "no": "no",
        "na_dealer": "not a dealer exit",
        "book": "depth {depth}; tolerance {tol}%, limit {limit}, tranche {tranche}%",
        "na_book": "not a book exit",
        "bound9": "floor {floor}, H {h} d, final sale {final}, residual {resid}",
        "bound9_reserve": ", reserve {v}",
        "bound9_limit": ", resting limit {v}",
        "bound9_accept_reserve": ", a bid accepted at the reserve {v} at least",
        "h_levels": {"floor": "the floor", "reserve": "the reserve", "limit": "the resting limit"},
        "and": " and ",
        "bound9_h_free": ("; at H the final sale, {final}, sells what is left at the best price it can get — even "
                          "below {what}: only a final sale of “Residual only” keeps {what} at H (with a net salvage, "
                          "a close-out at its salvage price or more still may go below them)"),
        "bound9_h_keep": ("; at H nothing is sold below {what} (the final sale is “Residual only”): what is left goes "
                          "to the residual"),
        "bound9_h_salvage": ("; at H the final sale is “Residual only” with a net salvage: what is left may be closed "
                             "out at the salvage price {v} or more — even below {what} — else it goes to the residual"),
        "bound9_entry_reserve": ("; the entry reserve {v} is held until H (no reserve step is bound): no bid under it "
                                 "is accepted before H"),
        "bound9_route": "; the route's own terms: {terms}",
        "route_terms": {"asking_price": "fixed ask {v}", "fixed": "the opening ask kept",
                        "ladder_pct": "a markdown ladder of {v}% a review", "route_review_min": "a review every {v}",
                        "min_hold_min": "an ask kept {v} at least", "tranche": "tranches of {pct}% every {every}",
                        "target_fraction": "a take-profit level of entry + {v}",
                        "window": "a selling window from {a} to {b} after entry",
                        "clear_pct": ("a clearance ask {v}% under the opening ask at most, from {when}; the opening "
                                      "ask kept until then (a bid accepted held to the same)"),
                        "clear_when": {"lead": "{lead} before H (lead_days)", "h": "H itself (no lead_days bound)"},
                        "offset": "the first tranche one interval after entry",
                        "handoff": "retail until {v} after entry, then the dealer the balance",
                        "whole_block": "the whole block or nothing", "block_min": "a block of {v} at least",
                        "relists": "{v} auction listings at most", "qty_step": "quantities on a step of {v}"},
        "unbound9": "not bound: {keys}",
        "keys9": {"floor": "floor", "h": "horizon H", "final": "final sale", "resid": "residual"},
        "no_test": "no `hcb exit test` yet",
        "test_wait_mem": "the dry run waits for memory on the shared host — the app runs it again by itself",
        "test_changed": "the plan or the repricer changed since the dry run: `hcb exit test` again",
        "test_errors": "errors: {errs}",
        "test_no_pos": ("no position to decide on yet — the app runs the dry run again itself once one is open"),
        "test_missing": "no decision nor hold reason for {n} of {positions} positions: {ids}",
        "test_ok": "{decided} for {positions}{sample}, no error",
        "test_decisions": {"one": "1 decision", "many": "{n} decisions"},
        "test_positions": {"one": "1 position", "many": "{n} positions"},
        "data_stale": "{why} (the collected data, checked again {at})",
        "data_fresh": "the collected data is fresh again (checked {at})",
        "test_sample": " (a sample: no open position yet)",
        "auto_off": "automatic execution is off",
        "venue_auto": "act() changed a price on the venue (event #{id})",
        "venue_member": "the member confirmed one change on the venue (event #{id})",
        "venue_none": ("no venue action confirmed yet: act() on a test listing (`hcb exit record --status "
                       "confirmed`), or the member marks one price as set"),
        "venue_no_verify": ("automatic execution needs verify(state) in exit/repricer.py: an act whose answer is lost "
                            "is settled by the venue check only — the dry run found none (a must for automatic "
                            "execution, never accepted; the checklist needs none)"),
        "venue_verify_unknown": ("automatic execution needs verify(state) in exit/repricer.py, and no dry run says "
                                 "whether it has one (an older dry run did not look): `hcb exit test` again (a must "
                                 "for automatic execution, never accepted; the checklist needs none)"),
        "no_dry": "no dry run yet",
        "hb_ok": "the dry run's heartbeat reached the app",
        "hb_missing": "the dry run's heartbeat never reached the app (HCB_URL, the agent token)",
        "labels_none": "no labels report yet: nothing to compare the sale with",
        "labels_unsaid": ("the plan does not say which label methods its sale follows (exit/plan.json → labels: "
                          "fill, close, identity, window_days)"),
        "labels_unknown": "{names} not in the labels report (its methods: {ids})",
        "labels_window": ("the plan's window is {w} days, longer than H ({h} days) — the labels count a sale inside "
                          "the position's own window only"),
        "labels_identity": ("the labels use the exact item, but the reference searches similar items ({method}) — "
                            "a close-out may sell at another item's price"),
        "labels_missing": "the plan's labels do not say {keys}",
        "labels_ok": "fill {fill}, close {close}; {identity}, a {window}-day window (labels report of {when})",
        "labels_identities": {"exact": "the exact item", "similar": "similar items"},
        "labels_unread": "the labels report could not be read ({why})",
    },
    "next_none": "Nothing recorded yet: an exit robot builds the exit system once an instrument is recorded.",
    "next_no_plan": "No exit plan yet for instrument version {n}: {how}.",
    "next_no_plan_how": {"robot": "the exit robot builds it", "button": "press “Build the exit system”"},
    "next_no_plan_stopped": ("No exit plan yet: the business is stopped on its unsupported instrument (version {n}) "
                             "until you answer the instrument question — the exit system is built once you decide."),
    "next_no_plan_draft": ("No exit plan yet for instrument version {n}: its exit policy is a draft ({missing} not "
                           "bound) — {who}; the exit system is built once it is bound."),
    "draft_who": {"member": ("choose {mine} on the Instrument tab (its Exit pricing block); the robot of the change "
                             "your commit files binds the rest"),
                  "member_only": "choose {mine} on the Instrument tab (its Exit pricing block)",
                  "agent": "a robot binds them from how the business sells (from Fit on the app starts one itself)",
                  "data": ("set the reference price on the Data tab (“Data used for the fit”, “Reference price for "
                           "selling”), or a robot fills it"),
                  "app": "the app numbers its revision itself",
                  "asked": "your answer to the app's question #{q} decides who binds them",
                  "robot": "the “Correct the instrument” robot you chose binds them — nothing is rebuilt",
                  "auto": ("the app's “Correct the instrument” robot binds them from how the business sells — "
                           "nothing is rebuilt; you are asked only if the policy is still a draft after it"),
                  "auto_wait": ("the app's “Correct the instrument” robot is to bind them from how the business "
                                "sells; it has not started yet (the robot allowance or another instrument robot "
                                "holds it)"),
                  "ran": ("the app's “Correct the instrument” robot left them unbound: the app asks you about them "
                          "(the Tasks tab)"),
                  "self_agent": ("you chose to leave it a draft for now: its executor does not start, and nothing "
                                 "more is asked about this version"),
                  "dismissed_agent": ("you dismissed the app's question about it (#{q}): it stays a draft, its "
                                      "executor does not start, and nothing more is asked about this version"),
                  "self_old_agent": ("the app's “Correct the instrument” robot binds them once for this version "
                                     "— otherwise the policy stays a draft and its executor does not start"),
                  "self_data": ("you chose to set the reference price on the Data tab (“Data used for the fit”, "
                                "“Reference price for selling”)"),
                  "dismissed_data": ("you dismissed the app's question about it (#{q}): set the reference price on the "
                                     "Data tab when you are ready")},
    "next_stopped": "Plan #{seq}: the service does not run — {why}.",
    "next_draft": "The exit robot builds plan #{seq}: {what}",
    "next_unfinished": "Plan #{seq} was left unfinished — no exit robot works on it now: “Build the exit system” again.",
    "next_draft_asks": "Plan #{seq} waits for your answer to question #{id} — the exit robot goes on with it.",
    "asks_member": "the exit robot waits for your answer to question #{id} — it goes on with it",
    "next_gate": "Plan #{seq} waits for its gate: {what}",
    "next_ready": "Plan #{seq} is ready — the service starts when a position is open.",
    "next_first_position": ("Plan #{seq} is ready for its first position: the app runs its dry run and the gate again "
                            "once a position is open, then the service starts."),
    "next_running": "Plan #{seq} runs ({mode} mode).",
    "next_running_paused": ("Plan #{seq} runs ({mode} mode) — selling the positions held while the business is paused "
                            "(its data collection is off)."),
    "paused_said": "DATA and RUN are off: no robot runs and no data is collected — {sells}",
    "paused_sells": {"one": "the exit service goes on selling the position held (the Execute tab; its Stop stops that too)",
                     "many": ("the exit service goes on selling the {n} positions held (the Execute tab; its Stop "
                              "stops that too)")},
}
WORDS_UI = {
    "tab": "Execute",
    "tab_tip": ("How the business sells what it bought: the exit system built from the instrument, its schedule, its "
                "gate, the repricer service and the price table."),
    "intro": ("How this business sells what it holds — built by the exit robot from the recorded instrument, run by "
              "the exit service on its schedule, and recorded price by price."),
    "sections": {"instrument": "The instrument's exit", "switch": "Enable automatic execution",
                 "schedule": "Schedule", "gate": "Exit gate", "service": "Exit service", "table": "Prices",
                 "recent": "Recent price changes", "build": "Build the exit system"},
    "switches": {"enter": "Autopilot: purchase / enter", "exit": "Autopilot: exit / execution",
                 "exit_alias": "Enable automatic execution"},
    "switch_on": ("ON — the app runs the repricer and changes prices on the venue (lists, reprices, sells) within the "
                  "exit gate; every change is recorded here."),
    "switch_off": ("OFF — the repricer computes the prices; you set them on the venue from your checklist (each item "
                   "glows until you do)."),
    "switch_tip": ("The member's switch: automatic execution of the exit. Purchases follow “Autopilot: purchase / "
                   "enter”."),
    "switch_state": {"on": "{label} is ON", "off": "{label} is OFF"},
    "switch_off_tip": ("Switch automatic execution off: the exit service goes back to computing the prices for you to "
                       "set (your consent is dropped)"),
    "switch_on_tip": "Switch automatic execution on: shows what the exit service may do on the venue — your consent",
    "open_tab": "Open the Execute tab",
    "open_tab_tip": "How this business sells: its exit instrument, schedule, gate, service and price table",
    "waiting": {"one": "1 price to set on the venue (Execute tab)",
                "many": "{n} prices to set on the venue (Execute tab)"},
    "attention_tip": ("The exit system needs you: prices to set on the venue from your checklist, or its service is "
                      "down while automatic execution is on"),
    "own_sale": "The route's own sale: {sell}; it closes: {close_rule}.",
    "entry_reserve_held": ("The entry reserve {v} is held until H (no reserve step is bound): no bid under it is "
                           "accepted before H."),
    "no_instrument": "No instrument is recorded yet — the exit system is built from it.",
    "binding": {"bound": "Bound", "draft": "Draft — settings missing", "missing": "Missing — the route needs a policy",
                "": "No exit policy"},
    "version": "Instrument version {n}",
    "missing_label": "Missing settings",
    "errors_label": "Problems",
    "edit_link": "Edit the exit policy on the Instrument tab",
    "cadence": "Check every",
    "cadence_units": [["s", "seconds"], ["m", "minutes"], ["h", "hours"], ["d", "days"]],
    "cadence_tip": "How often the exit service looks at the market and the positions — 5 seconds to 30 days.",
    "recommended": "The exit robot recommends every {every}: {why}",
    "verify": "Compare with the venue every",
    "verify_tip": "How often the repricer's verify() compares the venue's prices with the record — empty: as planned.",
    "next_run": "Next look",
    "save_schedule": "Save",
    "schedule_saved": "The schedule is saved: every {every}.",
    "schedule_none": "The schedule is set once the exit robot has made a plan.",
    "schedule_now": "Now every {every}",
    "set_by": "set by {who}",
    "unit_aria": "Unit",
    "value_aria": "How many",
    "gate_intro": ("The app judges the exit system against this checklist before its service may run: every must item "
                   "has to pass, and every item that applies; a failing item that is not a must can be accepted by "
                   "you. Items 1, 2, 3, 4, 9 and 10 let it run in checklist mode (item 3 when it applies): no price, "
                   "not even your checklist's, before price discovery and the retro test — and item 3 is never "
                   "accepted when the price comes from similar items."),
    "gate_at": "Judged {at}",
    "gate_none": "The exit robot runs the gate once its plan, price discovery, retro test and dry run are recorded.",
    "gate_result": {"pass": "Passed — automatic execution may run", "checklist": "Checklist mode — {wait}",
                    "fail": "Not passed — the service does not start", "stale": "Out of date — {why}",
                    "first_position": ("Waits for a first position — its dry run needs one; the app runs it and "
                                       "this gate again by itself"),
                    "none": "Not run yet"},
    "verdict": {"PASS": "Pass", "FAIL": "Fail", "UNVERIFIED": "Unverified", "N/A": "Not applicable"},
    "level": {"must": "Must", "conditional": "If required", "recommended": "Recommended", "warning": "Warning"},
    "accept": "Accept this failing item",
    "accept_confirm": ("Accept item {n} “{title}” as it stands? The exit service may then run automatically although "
                       "it fails — you can switch automatic execution off at any time."),
    "accept_ok": "Accept it",
    "accepted": "Accepted by {who}",
    "accepted_short": "Accepted",
    "cancel": "Cancel",
    "health": {"off": "Off — no exit system yet", "building": "Building — the exit robot is at work",
               "gated": "Waiting for its gate", "ready": "Ready — starts when a position is open",
               "starting": "Starting", "ok": "Running", "degraded": "Running with problems",
               "down": "Down — restarting", "held": "Held after repeated crashes", "stale": "Out of date",
               "paused": "Stopped by you", "held_business": "Stopped — the business is held"},
    "health_venue": "Running — waiting for the venue to answer",
    "while_paused": " — selling held positions while the business is paused",
    "dot": {"off": "grey", "building": "blue", "gated": "gold", "ready": "blue", "starting": "blue", "ok": "green",
            "degraded": "gold", "down": "red", "held": "red", "stale": "gold", "paused": "grey",
            "held_business": "grey"},
    "not_runnable": ("Automatic execution is on, but no exit plan has passed its gate: nothing is being sold (the Exit "
                     "tab says what fails)"),
    "data_stale": "Automatic execution waits: the data the exit reads is too old (Execute tab)",
    "data_wait": ("Waits for fresh data: the data the exit reads is too old and the policy says wait — nothing is "
                  "repriced (Execute tab)"),
    "data_unchecked_wait": ("Waits for fresh data: the data the exit reads could not be checked and the policy says "
                            "wait — nothing is repriced (Execute tab)"),
    "live_short": "Automatic execution waits: the last dry run lacked the venue's reference (Execute tab)",
    "data_unchecked": "Automatic execution waits: the data the exit reads could not be checked (Execute tab)",
    "not_runnable_why": "Automatic execution is on, but nothing is being sold: {why} (Execute tab)",
    "last_cycle": "Last look", "errors": "Errors", "restarts": "Restarts (1 h)", "verify_line": "Venue check",
    "mode_label": "Mode", "cadence_label": "Every", "next_label": "Next look", "crashes": "Crashes in a row",
    "none": "none",
    "verify_words": {"none": "Not run yet", "ok": "The venue matches the record ({at})",
                     "mismatch": "{n} differ on the venue ({at})",
                     "partial": "The venue matches the record for {k} of {n} positions ({at})",
                     "unread": "Could not read the venue ({at}) — none of the {n} positions; last read {last}",
                     "never_read": "Could not read the venue ({at}) — none of the {n} positions, never read yet",
                     "held_unread": {"one": "Could not read the venue for the 1 held position ({at})",
                                     "many": "Could not read the venue for the {n} held positions ({at})"}},
    "start": "Start", "stop": "Stop", "run_once": "Run once", "log": "Log",
    "start_tip": ("Start the exit service now (it runs while a position is open — while the business is paused too: "
                  "it sells what is held)"),
    "stop_tip": "Stop the exit service — nothing is repriced until you start it again; what is listed stays listed",
    "run_once_tip": "The exit service looks at the market and the positions once, now",
    "log_tip": "The exit service's own log (the last lines)",
    "log_title": "The exit service's log", "log_empty": "Nothing logged yet.", "close": "Close",
    "columns": {"item": "Item", "qty": "Qty", "cost": "Cost", "predicted": "P34's predicted profit",
                "reference": "Reference", "current": "Current price", "target": "Target", "floor": "Floor",
                "cap": "Cap", "floor_cap": "Floor / cap", "action": "Action", "status": "Status", "when": "When",
                "price": "Price", "mode": "Mode", "reason": "Why"},
    "table_auto": "The exit service sets these prices on the venue itself; each change is recorded below.",
    "table_checklist": ("Set each target on the venue, then press “Mark as set” — or Done on its item in your "
                        "checklist. The items glow until you do."),
    "table_off": "The exit service computes these targets once its plan has passed the gate.",
    "mark_set": "Mark as set",
    "mark_set_tip": "You set this price on the venue: it is recorded as the position's price.",
    "mark_dialog": {"title": "Mark the price as set", "text": "The price you set on the venue for {item}:",
                    "price": "Price", "note": "Note (optional)", "ok": "Record it", "cancel": "Cancel",
                    "invalid": "The price: a positive number.", "done": "Recorded: {item} at {price}.",
                    "cancel_title": "Mark the listing as taken down",
                    "cancel_text": "You took the listing of {item} down on the venue.",
                    "cancel_done": "Recorded: {item} taken down."},
    "plots_link": "Price plots on the Positions tab",
    "plot_link": "Plot",
    "plot_tip": "This position's prices plotted on the Positions tab",
    "price_changes": "Price changes",
    "recent_empty": "No price change recorded yet.",
    "build": "Build the exit system", "rebuild": "Rebuild the exit system",
    "build_tip": ("Queue the exit robot: it reads the instrument, writes the plan and the repricer, tests price "
                  "discovery and runs the gate"),
    "build_queued": "The exit robot is queued — its run is on the Robots tab.",
    "open_run": "Open its run",
    "steer_placeholder": "What the exit robot should know (optional) — e.g. sell on eBay first, the dealer by day 20",
    "steer_aria": "What the exit robot should know",
    "building": "The exit robot is at work: {title}",
    "plans": "Plans",
    "plan": "Plan #{seq}",
    "plan_by": "by {who}, {at}",
    "plan_status": {"building": "being built", "gated": "waiting for its gate", "ready": "ready", "running": "running",
                    "paused": "stopped by you", "held": "held after crashes", "stale": "out of date",
                    "failed": "failed", "retired": "replaced"},
    "evidence": {"discover": "Price discovery", "retro": "Retro test", "test": "Dry run"},
    "evidence_none": "not yet",
    "evidence_words": {"discover": "{matched} of {sample} items matched ({method})",
                       "retro": "{items} items replayed", "test": "{decided} of {positions} positions decided"},
    "plan_details": "What the plan says",
    "plan_fields": {"reference": "Reference", "price_formula": "Price formula", "venue": "Venue", "floor": "Floor",
                    "cap": "Cap", "tick": "Tick", "cadence_why": "Why this cadence", "data_needs": "Data it needs",
                    "steer": "Your steer"},
    "plot": {"label": "Prices of {item}", "ask": "List price", "target": "Target", "reference": "Reference / market",
             "floor": "Floor", "fills": "Fills", "x": "Time", "y": "Price", "empty": "No price change recorded yet.",
             "summary": ("The list price as a step line, the target, the reference market price, the floor and the "
                         "fills of {item}.")},
    "modes": {"auto": "Automatic", "checklist": "Checklist", "dry": "Dry run", "member": "Set by you", "": ""},
    "statuses": {"planned": "Planned", "sent": "Sent", "confirmed": "Set", "failed": "Failed",
                 "task": "In your checklist", "skipped": "Skipped", "mismatch": "Differs on the venue",
                 "unknown": "No answer — the venue check settles it"},
    "actions": {"list": "List", "reprice": "Reprice", "order": "Sell order", "accept": "Accept bid",
                "cancel": "Take down", "hold": "Hold", "closeout": "Close out", "fill": "Sold",
                "revise": "Title, text and pictures",
                "reference": "Reference", "target": "Target", "verify": "Venue check"},
    "empty_table": "No open position to sell.",
    "switch_on_checklist": ("ON — but the exit gate allows the checklist only ({wait}): the repricer computes the "
                            "prices and you set them from your checklist until it passes."),
    "switch_on_stale": ("ON — but the exit plan is out of date: you set the prices from your checklist until it is "
                        "rebuilt."),
    "switch_on_none": ("ON — but no exit plan may run yet: nothing is changed on the venue until one passes its "
                       "gate."),
    "items_clause": {"one": {"wait": "item {n} waits", "fail": "item {n} fails"},
                     "many": {"wait": "items {ns} wait", "fail": "items {ns} fail"}, "and": " and "},
    "status": {
        "none": {"pill": "No instrument", "head": "No instrument yet"},
        "building": {"pill": "Building", "head": "The exit robot is building the exit plan"},
        "asks": {"pill": "Your answer", "head": "The exit plan waits for your answer",
                 "line": "The exit robot asked you question #{id}; it goes on once you answer.",
                 "action": "Open question #{id}"},
        "blocked": {"pill": "Not built", "head": "The exit plan cannot be built yet"},
        "noplan": {"pill": "Not built", "head": "No exit plan yet"},
        "unfinished": {"pill": "Not built", "head": "The exit plan was left unfinished"},
        "failed": {"pill": "Not built", "head": "The exit plan failed"},
        "gate": {"pill": "Gate failed", "head": "The exit plan did not pass its gate"},
        "gating": {"pill": "Gate", "head": "The exit plan waits for its gate"},
        "stale": {"pill": "Out of date", "head": "The exit plan is out of date"},
        "held": {"pill": "Held", "head": "The exit service is held after repeated crashes"},
        "down": {"pill": "Down", "head": "The exit service is down — it restarts by itself"},
        "paused": {"pill": "Stopped", "head": "You stopped the exit service",
                   "line": "Nothing is repriced until you start it again; what is listed stays listed."},
        "held_business": {"pill": "Stopped", "head": "The exit service is stopped while the business is held"},
        "toset": {"one": "1 price to set on the venue", "many": "{n} prices to set on the venue",
                  "line": "Set each price on the venue, then mark it as set — each glows until you do.",
                  "line_waits": ("Automatic execution is on, but the exit gate allows the checklist only ({wait}): "
                                 "set each price on the venue, then mark it as set."),
                  "line_venue": ("Automatic execution is on, but it waits for gate item 11, a venue action confirmed: "
                                 "it passes once you set one of these prices on the venue and mark it as set.")},
        "selling": {"one": "1 open position — nothing to set", "many": "{n} open positions — nothing to set",
                    "line_checklist": ("The exit service looks at the market every {every} and puts a price in your "
                                       "checklist when one should change."),
                    "line_auto": ("The exit service sets the prices on the venue itself, every {every}; each change "
                                  "is recorded here.")},
        "waits": {"head": "The exit service waits for fresh data"},
        "venue": {"head": "The exit service waits for the venue to answer"},
        "first": {"pill": "Built", "head": "Ready for the first position"},
        "ready": {"pill": "Ready", "head": "No open position to sell"},
    },
    "status_mode": {"auto": "Automatic", "checklist": "Checklist mode"},
    "more": "more", "less": "less",
    "gate_na": "{n} not applicable (items {items})",
    "limits": {"both": "Floor {floor} · cap {cap} — the plan's, for every position",
               "floor": "Floor {floor} — the plan's, for every position",
               "cap": "Cap {cap} — the plan's, for every position"},
    "schedule_change": "Change the schedule",
    "build_go": "Queue the exit robot",
    "to_set": "To set on the venue",
    "positions": "Positions",
    "how": "How this exit works",
    "folds": {"instrument": "The instrument's exit", "plan": "The exit plan", "gate": "Exit gate items",
              "service": "Exit service", "recent": "Price changes"},
    "set_at": {"list": "List at", "reprice": "Reprice to", "order": "Sell order at", "accept": "Accept the bid at",
               "closeout": "Close out at", "cancel": "Take the listing down",
               "revise": "Update title, text or pictures"},
    "facts": {"qty": "qty {v}", "cost": "cost {v}", "profit": "predicted profit {v}", "close": "close-out {v}"},
    "row_state": {"toset": "To set", "live": "At the target", "held": "Held"},
    "close_out": "Close-out",
    "ref": "ref {v}",
    "gate_count": {"all": "All {n} checks pass", "some": "{pass} of {n} checks pass", "none": "Not run yet"},
    "gate_all": "All gate items",
    "verify_every": "Venue check every {every}",
    "recent_count": {"one": "1 price change", "many": "{n} price changes"},
    "consent": {
        "title": "Enable automatic execution",
        "intro": ("With automatic execution on, the app's exit service carries out the exit system's decisions on the "
                  "venue itself, through the repricer the exit robot built and tested — within the exit gate, the "
                  "floor and cap of the policy, and the positions this business holds:"),
        "scope": {"list": "list the items you hold for sale",
                  "reprice": "change their prices as the repricer decides (never below the floor nor above the cap)",
                  "sell": "sell — place sell orders, or take a close-out sale at the horizon",
                  "accept_bid": "accept a dealer's or a buyer's bid at the reserve or above",
                  "cancel_listing": "take a listing down",
                  "content": ("put the titles, texts and pictures shown under Pictures on your listings, and update "
                              "them")},
        "never": ("It never buys, never sells what this business does not hold, never goes below the floor (except "
                  "the policy's close-out at the horizon) and never uses a manipulative pattern (no shill bids, no "
                  "wash trades, no pushing a reference price down)."),
        "ok": "Turn on automatic execution", "cancel": "Cancel",
        "off_note": "Off: the exit service computes the prices and you set them from your checklist.",
    },
}


_lock = threading.RLock()


def enabled() -> bool:
    """The supervisor's background pass (HCB_EXIT=off in tests: they run run_pass themselves)."""
    return os.environ.get("HCB_EXIT", "on").strip().lower() not in ("off", "0", "false", "no")


def cadence_min_s() -> float:
    """The shortest cadence: 5 s — tests may lower it (HCB_EXIT_MIN_CADENCE_S, e.g. 1)."""
    try:
        v = float(os.environ.get("HCB_EXIT_MIN_CADENCE_S") or CADENCE_MIN_S)
    except ValueError:
        v = CADENCE_MIN_S
    return max(0.2, v)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _plain(v: float | None) -> Any:
    if v is None:
        return None
    return int(v) if float(v).is_integer() and abs(v) < 2 ** 53 else round(float(v), 10)


def money(v: float | None) -> str:
    if v is None:
        return "—"
    if abs(v) >= 0.01 or v == 0:
        return f"{v:,.2f}"
    from .exit_policy import js_num
    return js_num(float(f"{v:.6g}"))


def _js(v: Any) -> str:
    from .exit_policy import js_num
    return js_num(v)


def _option_label(field: str, value: Any) -> str:
    from . import exit_policy
    try:
        f = next((x for x in exit_policy.fields() if x["id"] == field), {}) or {}
        lab = next((o.get("label") for o in f.get("options") or [] if o.get("id") == value), None)
    except Exception:
        lab = None
    return f"{lab} (`{value}`)" if lab and lab != value else str(value)


def seconds(v: Any) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) and f > 0 else None
    t = str(v).strip().lower()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)$", t)
    if m:
        unit = m.group(2)[0]
        return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    from . import scheduler_scripts
    mins = scheduler_scripts.parse_every(t)
    return mins * 60.0 if mins else None


def cadence_ok(s: float | None) -> bool:
    return s is not None and cadence_min_s() - 1e-9 <= s <= CADENCE_MAX_S


def every_words(s: float | None) -> str:
    if not s:
        return "—"
    for n, w in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= n and abs(s / n - round(s / n)) < 1e-9:
            return f"{int(round(s / n))} {w}"
    return f"{_plain(round(s, 3))} s"


def items_words(nums: Any, verb: str = "wait") -> str:
    ns = [str(n) for n in nums or []]
    if not ns:
        return ""
    w = WORDS_UI["items_clause"]
    if len(ns) == 1:
        return w["one"][verb].format(n=ns[0])
    return w["many"][verb].format(ns=", ".join(ns[:-1]) + w["and"] + ns[-1])


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode()).hexdigest()


_file_sha: dict[str, tuple[int, int, str]] = {}


def file_sha(path: pathlib.Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    k = str(path)
    got = _file_sha.get(k)
    if got and got[0] == st.st_mtime_ns and got[1] == st.st_size:
        return got[2]
    try:
        h = _sha(path.read_bytes())
    except OSError:
        return ""
    _file_sha[k] = (st.st_mtime_ns, st.st_size, h)
    return h


def _inside(b: dict, rel: Any, what: str, errs: list[str], *, must_exist: bool = True) -> pathlib.Path | None:
    """A path given by a robot, inside the business folder (relative to it, or absolute under it)."""
    if not isinstance(rel, str) or not rel.strip():
        errs.append(WORDS["file_outside"].format(what=what, path=rel))
        return None
    root = pathlib.Path(b["folder"]).resolve()
    p = pathlib.Path(rel.strip())
    p = (p if p.is_absolute() else root / p).resolve()
    if p != root and root not in p.parents:
        errs.append(WORDS["file_outside"].format(what=what, path=rel))
        return None
    if must_exist and not p.is_file():
        errs.append(WORDS["file_missing"].format(what=what, path=rel))
        return None
    return p


def _text(v: Any, k: str, errs: list[str], *, most: int = TEXT_MAX, required: bool = True) -> str:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs.append(WORDS["plan_text"].format(k=k, n=most))
        return ""
    if not isinstance(v, (str, int, float)) or isinstance(v, bool) or len(str(v)) > most:
        errs.append(WORDS["plan_text"].format(k=k, n=most))
        return ""
    return str(v).strip()


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, WORDS["http"]["unknown_business"])
    return b



def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    out = dict(r)
    for k, dflt in (("policy", None), ("plan", {}), ("gate", None), ("meta", {})):
        out[k] = db.jload(r.get(k), dflt) if r.get(k) else dflt
    out["meta"] = out["meta"] if isinstance(out["meta"], dict) else {}
    out["plan"] = out["plan"] if isinstance(out["plan"], dict) else {}
    return out


def plans(bid: str, limit: int = 10) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM exit_plans WHERE business_id=? ORDER BY seq DESC LIMIT ?",
                                  (bid, limit))]


def plan_by_id(pid: Any) -> dict | None:
    try:
        return _row(db.q1("SELECT * FROM exit_plans WHERE id=?", (int(pid),)))
    except (TypeError, ValueError):
        return None


def active_plan(bid: str) -> dict | None:
    """The plan the service runs: the newest ready / running / paused / held / stale one."""
    marks = ",".join("?" * len(ACTIVE))
    return _row(db.q1(f"SELECT * FROM exit_plans WHERE business_id=? AND status IN ({marks}) ORDER BY seq DESC LIMIT 1",
                      (bid, *ACTIVE)))


def draft_plan(bid: str) -> dict | None:
    """A plan on its way, newer than the active one: building, gated (its gate fails) or failed."""
    act = active_plan(bid)
    marks = ",".join("?" * len(DRAFT))
    return _row(db.q1(f"SELECT * FROM exit_plans WHERE business_id=? AND status IN ({marks}) AND seq>? "
                      "ORDER BY seq DESC LIMIT 1", (bid, *DRAFT, act["seq"] if act else 0)))


def _move(plan: dict, to: str, why: str = "", **fields: Any) -> None:
    if to not in STATUSES:
        raise ValueError(to)
    frm = plan.get("status")
    db.update("exit_plans", "id", plan["id"], {"status": to, "updated_at": time.time(), **fields})
    plan["status"] = to
    if frm != to:
        db.journal_record("exit", plan["id"], frm, to, business_id=plan["business_id"], why=why,
                          refs={"seq": plan.get("seq"), "instrument_seq": plan.get("instrument_seq")})
        events.state(plan["business_id"], "exit")


def _meta(plan: dict, **kv: Any) -> dict:
    """Merge into the plan's meta (read fresh under the lock)."""
    with db._write_lock:
        r = plan_by_id(plan["id"]) or plan
        meta = dict(r.get("meta") or {})
        for k, v in kv.items():
            if v is None:
                meta.pop(k, None)
            else:
                meta[k] = v
        db.update("exit_plans", "id", plan["id"], {"meta": db.jdump(meta), "updated_at": time.time()})
        plan["meta"] = meta
        return meta


def _instrument(b: dict) -> dict | None:
    from . import instrument
    try:
        return instrument.exit_policy_of(b)
    except Exception:
        return None


def _pol_fp(ex: dict | None) -> str:
    if not ex:
        return ""
    return _sha(json.dumps({"route": ex.get("route"), "params": ex.get("params") or {}, "policy": ex.get("policy")},
                           sort_keys=True, default=str))[:16]


def _new_plan(b: dict, ex: dict | None, by: str, *, steer: str = "", run_id: str | None = None) -> dict:
    with db._write_lock:
        seq = int((db.q1("SELECT MAX(seq) m FROM exit_plans WHERE business_id=?", (b["id"],)) or {}).get("m") or 0) + 1
        now = time.time()
        pid = db.insert("exit_plans", {
            "business_id": b["id"], "seq": seq, "instrument_seq": (ex or {}).get("version"),
            "profile": ((ex or {}).get("policy") or {}).get("profile") or "", "policy": db.jdump(ex) if ex else None,
            "plan": "{}", "script": SCRIPT_FILE, "status": "building", "created_by": by, "created_at": now,
            "updated_at": now, "meta": db.jdump({"steer": steer, "run_id": run_id, "pol_fp": _pol_fp(ex)})})
    db.journal_record("exit", pid, None, "building", business_id=b["id"], why=f"plan #{seq} by {by}")
    if not ((db.business(b["id"]) or {}).get("meta") or {}).get(HAS_PLANS):
        db.merge_meta(b["id"], **{HAS_PLANS: True})
    events.state(b["id"], "exit")
    return plan_by_id(pid)


def ensure_draft(b: dict, by: str = "the exit robot", *, steer: str = "", run_id: str | None = None) -> dict:
    """The plan the robot's evidence and `hcb exit plan` go to: the draft for the current instrument version, else a new one."""
    ex = _instrument(b)
    d = draft_plan(b["id"])
    if d and d["status"] != "failed" and (d.get("instrument_seq") == (ex or {}).get("version") or
                                          (ex and not _is_stale(b, d, ex))):
        return d
    if d and d["status"] != "failed":
        _move(d, "retired", "built for another instrument version")
    return _new_plan(b, ex, by, steer=steer, run_id=run_id)


FIELDS = ("reference", "price_formula", "floor", "cap", "tick", "cadence", "cadence_why", "verify", "data_needs",
          "venue", "memory_mb", "task_tolerance_pct", "pid", "buy_box", "dealer", "book", "terminal", "labels",
          "content", "notes")
SECTIONS = {"pid": ("gain", "acceleration", "max_step_pct", "curve"),
            "buy_box": ("undercut_pct", "restore_pct", "time_under_min", "cycle_min"),
            "dealer": ("tier_basis", "walk", "step_min", "liquidate_by_h", "reserve"),
            "book": ("tolerance_pct", "depth_terms", "limit", "tranche_pct"),
            "terminal": ("final_sale", "residual", "salvage", "terms"),
            "labels": ("fill", "close", "identity", "window_days"),
            "content": ("required", "venue", "account")}
LABEL_IDENTITIES = ("exact", "similar")


def _op_max_mb() -> int | None:
    from . import ram
    try:
        if not ram.enabled():
            return None
        most = ram.operation_max()
        return int(most / 1e6) if most else None
    except Exception:
        return None


def validate_plan(doc: Any, ex: dict | None) -> tuple[dict, list[str]]:
    """The robot's exit/plan.json → (the plan as kept, every error at once)."""
    errs: list[str] = []
    if not isinstance(doc, dict):
        return {}, [WORDS["plan_object"]]
    for k in doc:
        if k not in FIELDS:
            errs.append(WORDS["plan_unknown"].format(k=k, fields=", ".join(FIELDS)))
    out: dict[str, Any] = {}
    ref = doc.get("reference")
    pol = (ex or {}).get("policy") or {}
    if not isinstance(ref, dict):
        errs.append(WORDS["plan_reference"])
    else:
        r: dict[str, Any] = {"source": _text(ref.get("source"), "reference.source", errs, most=300)}
        if not r["source"]:
            errs[-1] = WORDS["plan_source"].format(ref=pol.get("reference") or (ex or {}).get("sell_price") or "?")
        tables = ref.get("tables", [])
        if not isinstance(tables, list):
            errs.append(WORDS["plan_tables"])
            tables = []
        r["tables"] = []
        for i, t in enumerate(tables):
            if not isinstance(t, dict) or not isinstance(t.get("path"), str) or not t["path"].strip():
                errs.append(WORDS["plan_table"].format(i=i, why="{path, fields[], time_field?, max_age_min?}"))
                continue
            fields = t.get("fields") or []
            if not isinstance(fields, list) or not all(isinstance(f, str) and f for f in fields):
                errs.append(WORDS["plan_table"].format(i=i, why="fields: a list of column names"))
                fields = []
            age = _num(t.get("max_age_min")) if t.get("max_age_min") is not None else None
            if t.get("max_age_min") is not None and (age is None or age < 0):
                errs.append(WORDS["plan_table"].format(i=i, why="max_age_min: a number of minutes ≥ 0"))
            tf = t.get("time_field")
            if tf is not None and not isinstance(tf, str):
                errs.append(WORDS["plan_table"].format(i=i, why="time_field: a column name"))
                tf = None
            r["tables"].append({"path": t["path"].strip(), "fields": list(fields), "time_field": tf or "",
                                "max_age_min": age})
        sim = ref.get("similarity")
        if sim is not None:
            if not isinstance(sim, dict) or sim.get("method") not in ("keywords", "embeddings", "exact_key", "none"):
                errs.append(WORDS["plan_similarity"])
            else:
                r["similarity"] = {"method": sim["method"],
                                   "terms": _text(sim.get("terms"), "reference.similarity.terms", errs, most=500,
                                                  required=False),
                                   "fields": [str(f) for f in (sim.get("fields") or []) if isinstance(f, str)],
                                   "min_comps": int(_num(sim.get("min_comps")) or 0) or None,
                                   "threshold": _num(sim.get("threshold"))}
        r["live"] = bool(ref.get("live"))
        if not r["tables"] and not r["live"]:
            errs.append(WORDS["plan_tables"] + " — or `live: true` when the repricer reads the venue itself (a "
                        "dealer's quote, the book)")
        out["reference"] = r
    out["price_formula"] = _text(doc.get("price_formula"), "price_formula", errs)
    for k in ("floor", "cap", "tick"):
        if doc.get(k) is not None:
            v = _num(doc.get(k))
            if v is None or v < 0:
                errs.append(WORDS["plan_number"].format(k=k))
            else:
                out[k] = _plain(v)
        else:
            out[k] = None
    if out.get("floor") is not None and out.get("cap") is not None and out["floor"] > out["cap"]:
        errs.append(WORDS["plan_floor_cap"].format(floor=out["floor"], cap=out["cap"]))
    cs = seconds(doc.get("cadence"))
    if not cadence_ok(cs):
        errs.append(WORDS["plan_cadence"])
    out["cadence"] = doc.get("cadence")
    out["cadence_s"] = cs
    out["cadence_why"] = _text(doc.get("cadence_why"), "cadence_why", errs, most=500)
    if errs and out["cadence_why"] == "" and errs[-1].startswith("cadence_why"):
        errs[-1] = WORDS["plan_cadence_why"]
    if doc.get("verify") not in (None, ""):
        vs = seconds(doc.get("verify"))
        if not cadence_ok(vs):
            errs.append(WORDS["plan_verify"])
        out["verify_s"] = vs
    needs = doc.get("data_needs", [])
    if not isinstance(needs, list) or not all(isinstance(x, str) for x in needs):
        errs.append(WORDS["plan_data_needs"])
        needs = []
    out["data_needs"] = [x.strip()[:300] for x in needs if x.strip()]
    out["venue"] = _text(doc.get("venue"), "venue", errs, most=120, required=False)
    if doc.get("memory_mb") is not None:
        mb = _num(doc.get("memory_mb"))
        most = _op_max_mb()
        if mb is None or not MEMORY_MIN_MB <= mb <= MEMORY_MAX_MB:
            errs.append(WORDS["plan_memory"])
        elif most is not None and mb > most:
            errs.append(WORDS["plan_memory_over"].format(mb=int(mb), most=most))
        else:
            out["memory_mb"] = int(mb)
    if doc.get("task_tolerance_pct") is not None:
        tol = _num(doc.get("task_tolerance_pct"))
        if tol is None or not 0 <= tol <= 50:
            errs.append(WORDS["plan_number"].format(k="task_tolerance_pct"))
        else:
            out["task_tolerance_pct"] = tol
    for sec, keys in SECTIONS.items():
        v = doc.get(sec)
        if v is None:
            continue
        if not isinstance(v, dict):
            errs.append(WORDS["plan_section"].format(k=sec))
            continue
        out[sec] = {k: v[k] for k in keys if k in v}
        for k in v:
            if k not in keys:
                errs.append(WORDS["plan_unknown"].format(k=f"{sec}.{k}", fields=", ".join(keys)))
    lab = out.get("labels")
    if isinstance(lab, dict):
        for k in ("fill", "close"):
            if lab.get(k) is not None and not (isinstance(lab[k], str) and lab[k].strip()):
                errs.append(WORDS["plan_labels"].format(k=k))
            elif isinstance(lab.get(k), str):
                lab[k] = lab[k].strip()[:120]
        if lab.get("identity") is not None and lab["identity"] not in LABEL_IDENTITIES:
            errs.append(WORDS["plan_labels_identity"].format(ids=", ".join(LABEL_IDENTITIES)))
        if lab.get("window_days") is not None:
            w = _num(lab["window_days"])
            if w is None or w < 0:
                errs.append(WORDS["plan_labels_window"])
            else:
                lab["window_days"] = _plain(w)
    if isinstance(out.get("content"), dict):
        from . import exit_content
        out["content"] = exit_content.check_plan(out["content"], errs)
    out["notes"] = _text(doc.get("notes"), "notes", errs, most=TEXT_MAX, required=False)
    return out, errs


def plan_fp(b: dict, plan: dict) -> str:
    """The gate's fingerprint: the plan as recorded, the repricer's file and the instrument's exit it was built for (_pol_fp — a notes-only version leaves it as it is)."""
    script = file_sha(pathlib.Path(b["folder"]) / (plan.get("script") or SCRIPT_FILE))
    return _sha(json.dumps({"plan": plan.get("plan"), "script": script, "pol": (plan.get("meta") or {}).get("pol_fp")},
                           sort_keys=True, default=str))[:16]


def record_plan(b: dict, doc: Any, *, by: str, run_id: str | None = None) -> dict:
    """`hcb exit plan --file exit/plan.json`: the plan on the draft (a new draft when none) — its gate is not run yet (status building)."""
    ex = _instrument(b)
    if not ex:
        raise Invalid([WORDS["no_instrument"]])
    clean, errs = validate_plan(doc, ex)
    script = pathlib.Path(b["folder"]) / SCRIPT_FILE
    if not script.is_file():
        errs.append(WORDS["no_script"].format(script=SCRIPT_FILE))
    if errs:
        raise Invalid(errs)
    d = ensure_draft(b, by, run_id=run_id)
    vs = clean.get("verify_s") or max(VERIFY_DEFAULT_MIN_S, (clean["cadence_s"] or 0) * 10)
    db.update("exit_plans", "id", d["id"], {"plan": db.jdump(clean), "cadence_s": clean["cadence_s"], "verify_s": vs,
                                           "instrument_seq": ex.get("version"),
                                           "profile": (ex.get("policy") or {}).get("profile") or "",
                                           "policy": db.jdump(ex), "updated_at": time.time()})
    d = plan_by_id(d["id"])
    _meta(d, pol_fp=_pol_fp(ex), script_sha=file_sha(script), plan_by=by, plan_at=time.time())
    if (d.get("meta") or {}).get("gate_wait") or (d.get("meta") or {}).get("gate_given_up"):
        _meta(d, gate_wait=None, gate_given_up=None)
    if d["status"] != "building":
        _move(d, "building", "the plan was recorded again")
    events.emit("supervisor", f"exit plan #{d['seq']} recorded by {by} (cadence {every_words(clean['cadence_s'])}) — "
                              "its gate is next", business_id=b["id"], run_id=run_id)
    events.state(b["id"], "exit")
    return plan_by_id(d["id"])


class Invalid(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


class TemporaryInvalid(Invalid):
    pass


class Unavailable(Invalid):

    def __init__(self, errors: list[str], *, status: int = 403, code: str = ""):
        super().__init__(errors)
        self.status, self.code = (status if status in (403, 429) else 403), code



def _lines_of(tids: list) -> dict[int, dict]:
    if not tids:
        return {}
    rows = db.q(f"SELECT id, lines, expected_profit, committed_at, menu_id, title, status, meta FROM trades WHERE id IN "
                f"({','.join('?' * len(tids))})", tids)
    return {r["id"]: {**r, "lines": db.jload(r["lines"], []) or [], "meta": db.jload(r.get("meta"), {}) or {}}
            for r in rows}


def _sized(t: dict) -> dict[str, dict]:
    from . import placing
    try:
        rows, _sized_ = placing.order_rows({**t, "lines": [ln for ln in t.get("lines") or [] if isinstance(ln, dict)],
                                            "meta": t.get("meta") or {}})
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        o = out.setdefault(str(r.get("key")), {"qty": 0.0, "profit": None})
        o["qty"] += _num(r.get("qty")) or 0.0
        if _num(r.get("expected_profit")) is not None:
            o["profit"] = (o["profit"] or 0.0) + _num(r.get("expected_profit"))
    return out


def open_positions(b: dict) -> list[dict]:
    rows = db.q(f"SELECT * FROM positions WHERE business_id=? AND status IN ({','.join('?' * len(OPEN_POS))}) "
                "AND gone_at IS NULL ORDER BY opened_at, id", (b["id"], *OPEN_POS))
    try:
        from . import bizproc_flow
        wait = bizproc_flow.held(b, rows) if rows else {}
        rows = [r for r in rows if r["id"] not in wait]
    except Exception as e:
        events.emit("error", f"exit: which positions may be sold yet could not be read: {e}", business_id=b["id"])
    trades = _lines_of(sorted({r["trade_id"] for r in rows if r.get("trade_id")}))
    sized = {tid: _sized(t) for tid, t in trades.items()}
    ex = _instrument(b) or {}
    h = _num(ex.get("h_days")) or _num((ex.get("params") or {}).get("H_days"))
    placed = _placed_items(b["id"], {r["trade_id"] for r in rows if r.get("trade_id")})
    out = []
    for p in rows:
        t = trades.get(p.get("trade_id")) or {}
        ln = next((x for x in t.get("lines") or [] if isinstance(x, dict) and x.get("key") == p.get("key")), {})
        detail = db.jload(p.get("detail"), {}) or {}
        opened = _num(p.get("opened_at")) or _num(t.get("committed_at")) or _num(p.get("updated_at"))
        sz = (sized.get(p.get("trade_id")) or {}).get(str(p.get("key") or ""))
        q0 = (sz["qty"] if sz and sz["qty"] > 0 else None) or _num(ln.get("qty")) or _num(p.get("qty"))
        predicted = sz["profit"] if sz and sz["qty"] > 0 else _num(ln.get("expected_profit"))
        out.append({
            "id": p["id"], "key": p.get("key") or "", "title": str(ln.get("title") or detail.get("title") or
                                                                  p.get("key") or p["id"])[:200],
            "status": p["status"], "qty": _num(p.get("qty")), "original_qty": q0,
            "cost_basis": _num(p.get("cost_basis")), "unit_cost": _num(ln.get("unit_cost")),
            "opened_at": opened, "h_deadline": opened + h * 86400 if opened and h else None,
            "settles_at": _num(p.get("settles_at")), "trade_id": p.get("trade_id"), "menu_id": t.get("menu_id"),
            "predicted_profit": predicted,
            "predicted_unit_price": _num(ln.get("unit_price")), "market_ref": p.get("market_ref") or "",
            "url": ln.get("url") or detail.get("url") or "", "pnl_so_far": _num(p.get("pnl_so_far")),
            "updated_at": _num(p.get("updated_at")), "detail": detail,
            **(placed.get((p.get("trade_id"), str(p.get("key") or ""))) or {})})
    return out


def _placed_items(bid: str, tids: set) -> dict:
    out: dict = {}
    try:
        from . import own_lines
        if not own_lines.enabled():
            return out
        for tid in tids:
            for k, v in own_lines.placed_view(bid, int(tid)).items():
                if v.get("rule_id") and v.get("items"):
                    out[(tid, str(k))] = {"items": v["items"], "items_identity": v.get("identity") or "planned",
                                          "line": v.get("line") or "", "venue": v.get("venue") or ""}
    except Exception:
        return {}
    return out


CLOSED_VERIFY_S = 86400.0


def recently_closed(b: dict, plan: dict | None, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    keep = max(CLOSED_VERIFY_S, 2 * float((plan or {}).get("verify_s") or VERIFY_DEFAULT_MIN_S))
    out = []
    for p in db.q(f"SELECT * FROM positions p WHERE business_id=? AND (status NOT IN "
                  f"({','.join('?' * len(OPEN_POS))}) OR gone_at IS NOT NULL) AND updated_at>? AND EXISTS (SELECT 1 "
                  f"FROM exit_prices e WHERE e.business_id=p.business_id AND e.position_id=p.id AND e.mode='auto' AND "
                  f"e.kind IN ('list','reprice','order','accept','closeout')) ORDER BY updated_at DESC LIMIT 50",
                  (b["id"], *OPEN_POS, now - keep)):
        detail = db.jload(p.get("detail"), {}) or {}
        out.append({"id": p["id"], "key": p.get("key") or "", "title": str(detail.get("title") or p.get("key") or
                                                                           p["id"])[:200],
                    "status": p["status"], "qty": _num(p.get("qty")) or 0.0, "original_qty": None, "closed": True,
                    "updated_at": _num(p.get("updated_at")), "detail": detail})
    return out


def _last_events(bid: str, pids: list[str], per: int = 20) -> dict[str, list[dict]]:
    if not pids:
        return {}
    rows = db.q(f"SELECT * FROM exit_prices WHERE business_id=? AND mode!='dry' AND kind!='revise' AND position_id IN "
                f"({','.join('?' * len(pids))}) ORDER BY id DESC LIMIT ?", (bid, *pids, per * len(pids) + 50))
    out: dict[str, list[dict]] = {}
    for r in rows:
        lst = out.setdefault(r["position_id"], [])
        if len(lst) < per:
            lst.append(_event(r))
    return out


def _event(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "ts", "kind", "price", "prev_price", "qty", "reference", "floor", "cap",
                                  "reason", "mode", "status", "task_id", "venue", "policy_revision")} | \
        {"data": db.jload(r.get("data"), {}) or {}}


def _venue_price(evs: list[dict]) -> float | None:
    for e in evs:
        if e.get("mode") == "checklist":
            continue
        if e["kind"] == "verify":
            if e.get("price") is not None:
                return _num(e["price"])
            continue
        if e["kind"] in PRICE_KINDS and e["status"] in ON_VENUE and e.get("price") is not None:
            if e["status"] == "mismatch" and (e.get("data") or {}).get("price_seen") is not None:
                return _num(e["data"]["price_seen"])
            return _num(e["price"])
        if e["kind"] == "cancel" and e["status"] == "confirmed":
            return None
    return None


DECISION_SQL = "x.kind IN ('list','reprice','order','accept','cancel','hold','closeout') AND x.mode!='member'"
PRICE_SQL = ("x.mode!='checklist' AND ((x.kind IN ('list','reprice','order') AND x.status IN ('confirmed','sent',"
             "'mismatch','unknown') AND x.price IS NOT NULL) OR (x.kind='cancel' AND x.status='confirmed'))")
SEEN_SQL = (f"(({PRICE_SQL}) OR (x.kind='verify' AND (x.price IS NOT NULL OR x.status='mismatch' OR "
            "json_extract(x.data,'$.gone') IS NOT NULL)))")
CUT_SQL = f"({PRICE_SQL}) AND x.kind!='cancel' AND (x.prev_price IS NULL OR x.price < x.prev_price - 1e-9)"
OPENING_SQL = f"({PRICE_SQL}) AND x.kind!='cancel'"
TRANCHE_SQL = ("x.kind IN ('order','accept') AND x.status IN ('sent','confirmed','mismatch','unknown') AND x.mode IN "
               "('auto','member')")


def _update_of(plan: dict) -> str:
    """The update a plan was built for: its policy's, else a fixed-ask route's own fixed ask (limits()'s, its snapshot only)."""
    return _policy(plan).get("update") or ("fixed_ask" if _route_levels(plan.get("policy"))["fixed"] else "")


def _fixed_since(bid: str, plan: dict) -> str:
    ids, start, _ = _fixed_chain(bid, plan)
    return f"(x.plan_id IN ({','.join(map(str, ids))}) OR (x.plan_id IS NULL AND x.ts>={start!r}))"


def _fixed_chain(bid: str, plan: dict) -> tuple[list[int], float, dict[str, float]]:
    ids, first_at, start = [int(plan["id"])], float(plan.get("created_at") or 0.0), 0.0
    anchors: dict[str, float] = {}
    for k, v in ((plan.get("meta") or {}).get("fixed_open") or {}).items():
        anchors[k] = v
    for r in db.q("SELECT id, policy, meta, created_at FROM exit_plans WHERE business_id=? AND seq<? ORDER BY seq DESC",
                  (bid, plan["seq"])):
        p = _row(r)
        if not p["meta"].get("ready_once"):
            continue
        if _update_of(p) != "fixed_ask":
            start = first_at
            break
        ids.append(int(p["id"]))
        first_at = float(p["created_at"] or 0.0)
        anchors.update(p["meta"].get("fixed_open") or {})
    return ids, start, anchors


def _fixed_open(bid: str, plan: dict, pids: list) -> dict[str, float]:
    rows = _latest(bid, pids, f"({OPENING_SQL}) AND {_fixed_since(bid, plan)}", first=True)
    anchors = _fixed_chain(bid, plan)[2]
    out = {}
    for pid in dict.fromkeys(str(x) for x in pids):
        a = _num(anchors.get(pid))
        o = a if a is not None else _num((rows.get(pid) or {}).get("price"))
        if o is not None:
            out[pid] = o
    return out


def _anchor_fixed(bid: str, plan: dict, kept: dict[str, float]) -> None:
    kept = {k: v for k, v in kept.items() if v is not None}
    if not kept:
        return
    have = _fixed_open(bid, plan, list(kept))
    new = {k: v for k, v in kept.items() if k not in have}
    if new:
        _meta(plan, fixed_open={**((plan_by_id(plan["id"]) or plan).get("meta") or {}).get("fixed_open", {}), **new})


def _latest(bid: str, pids: list, cond: str, *, first: bool = False) -> dict[str, dict]:
    """The newest event (not a dry one) of each position that matches `cond` (SQL on the alias x) — the oldest one with `first`."""
    pids = [str(p) for p in dict.fromkeys(pids) if p]
    if not pids:
        return {}
    rows = db.q("SELECT e.* FROM json_each(?) j JOIN exit_prices e ON e.id=(SELECT x.id FROM exit_prices x WHERE "
                f"x.business_id=? AND x.position_id=j.value AND x.mode!='dry' AND ({cond}) ORDER BY x.id "
                f"{'ASC' if first else 'DESC'} LIMIT 1)", (json.dumps(pids), bid))
    return {r["position_id"]: _event(r) for r in rows}


def _prices(bid: str, pids: list) -> dict[str, dict]:
    lp, sn = _latest(bid, pids, PRICE_SQL), _latest(bid, pids, SEEN_SQL)
    out: dict[str, dict] = {}
    for pid in dict.fromkeys(str(p) for p in pids):
        e, s = lp.get(pid), sn.get(pid)
        seen = None
        if s and s["kind"] == "verify":
            seen = _num(s["price"])
        elif s and s["kind"] != "cancel":
            ps = (s.get("data") or {}).get("price_seen")
            seen = _num(ps) if s["status"] == "mismatch" and ps is not None else _num(s["price"])
        out[pid] = {"listed": _num(e["price"]) if e and e["kind"] != "cancel" else None,
                    "listed_at": e["ts"] if e else None, "seen": seen}
    return out


def _fills(bid: str, positions: list[dict]) -> dict[str, dict]:
    by = {p["id"]: p for p in positions}
    out = {pid: {"filled": 0.0, "unbooked": 0.0, "committed": 0.0} for pid in by}
    if not by:
        return out
    marks = ",".join("?" * len(by))
    rows: dict[str, list] = {}
    for r in db.q(f"SELECT position_id, qty, ts, data FROM exit_prices WHERE business_id=? AND kind='fill' AND "
                  f"position_id IN ({marks}) AND status='confirmed' AND mode!='dry' ORDER BY id", (bid, *by)):
        rows.setdefault(r["position_id"], []).append(r)
    for pid, fs in rows.items():
        p, o = by[pid], out[pid]
        now_q = _num(p.get("qty"))
        fs = sorted(fs, key=lambda r: (0, 0.0) if (v := _num((db.jload(r.get("data"), {}) or {}).get("pos_qty")))
                    is None else (1, -v))
        qs = [_num(r["qty"]) or 0.0 for r in fs]
        o["filled"] = sum(qs)
        worst = 0.0
        for i, r in enumerate(fs):
            d = db.jload(r.get("data"), {}) or {}
            later = sum(qs[i:])
            pq = _num(d.get("pos_qty"))
            if pq is not None and now_q is not None:
                took = max(0.0, pq - now_q)
            else:
                rec = _num(d.get("recorded_at")) or _num(r["ts"]) or 0.0
                took = 0.0 if rec > (_num(p.get("updated_at")) or 0.0) else later
            worst = max(worst, later - took)
        o["unbooked"] = max(0.0, worst)
    for r in db.q(f"SELECT position_id, SUM(qty) q FROM exit_prices WHERE business_id=? AND kind IN "
                  f"('accept','closeout','order') AND status IN ('sent','unknown') AND mode='auto' AND position_id IN "
                  f"({marks}) GROUP BY position_id", (bid, *by)):
        out[r["position_id"]]["committed"] = _num(r["q"]) or 0.0
    for pid, g in _latest(bid, list(by), SEEN_SQL).items():
        gd = g.get("data") or {}
        if g["kind"] != "verify" or g.get("price") is not None or gd.get("explained") or not gd.get("gone"):
            continue
        since = _num(gd.get("gone_since")) or float(g["ts"])
        led = db.q1("SELECT COALESCE(last_seen_at, updated_at) at FROM positions WHERE id=?", (pid,)) or {}
        if (_num(led.get("at")) or 0.0) > since or float(g["ts"]) >= since + SALE_SETTLE_LAG_S:
            continue
        out[pid]["committed"] = max(out[pid]["committed"], _num(by[pid].get("qty")) or 0.0)
        out[pid]["gone_hold"] = True
    return out



def _settings(plan: dict) -> dict:
    return (((plan.get("policy") or {}).get("policy") or {}).get("settings") or {}) if plan else {}


def _h_days(ex: dict | None) -> float | None:
    return _num((ex or {}).get("h_days")) or _num(((ex or {}).get("params") or {}).get("H_days"))


def _h_deadline(plan: dict | None, p: dict) -> float | None:
    hd = p.get("h_deadline")
    if hd is None and p.get("opened_at"):
        h0 = _h_days((plan or {}).get("policy"))
        if h0:
            hd = float(p["opened_at"]) + h0 * 86400
    return hd


def _route_levels(ex: dict | None) -> dict:
    out: dict[str, Any] = {"floor": None, "cap": None, "reserve": None, "accept_reserve": None, "fixed": False,
                           "asking_price": None, "ladder_pct": None, "review_min": None, "min_hold_min": None,
                           "tranche_pct": None, "tranche_min": None, "target_fraction": None,
                           "window_start_min": None, "window_end_min": None, "clear_pct": None, "clear_lead_min": None,
                           "tranche_offset": False, "handoff_min": None, "whole_block": False, "block_min": None,
                           "max_listings": None, "qty_step": None}
    fam, prm = (ex or {}).get("family") or "", (ex or {}).get("params") or {}
    pos = lambda v: v if v is not None and v > 0 else None
    days = lambda k: (pos(_num(prm.get(k))) or 0) * 1440.0 or None
    if fam in ROUTE_RESERVE:
        out["reserve" if ROUTE_RESERVE[fam] == SALE_ACTIONS else "accept_reserve"] = pos(_num(prm.get("reserve_price")))
    if fam in ROUTE_BOUNDS:
        out["floor"], out["cap"] = pos(_num(prm.get("price_floor"))), pos(_num(prm.get("price_cap")))
        out["review_min"] = days("review_days")
        if fam == "benchmark_reprice":
            out["min_hold_min"] = days("min_hold_days")
    if fam in FIXED_ASK_ROUTES:
        out["fixed"], out["asking_price"] = True, pos(_num(prm.get("asking_price")))
    if fam in LADDER_ROUTES:
        out["review_min"] = days("review_days")
        mf = pos(_num(prm.get("markdown_fraction")))
        out["ladder_pct"] = mf * 100.0 if mf and out["review_min"] else None
    if fam in TRANCHE_ROUTES:
        tf = pos(_num(prm.get("tranche_fraction")))
        out["tranche_pct"], out["tranche_min"] = (tf * 100.0 if tf else None), days("tranche_interval_days")
    if fam in TARGET_ROUTES:
        out["target_fraction"] = pos(_num(prm.get("target_fraction")))
    if fam in WINDOW_ROUTES:
        out["window_start_min"], out["window_end_min"] = days("window_start_days"), days("window_end_days")
    if fam in CLEAR_ROUTES:
        mf = pos(_num(prm.get("markdown_fraction")))
        out["clear_pct"] = mf * 100.0 if mf else None
        out["clear_lead_min"] = (pos(_num(prm.get("lead_days"))) or 0.0) * 1440.0 if mf else None
    if fam in OFFSET_ROUTES:
        out["tranche_offset"] = bool(out["tranche_min"])
    if fam in TWO_STAGE_ROUTES:
        out["handoff_min"] = days("window_end_days")
    if fam in BLOCK_ROUTES:
        out["whole_block"], out["block_min"] = True, pos(_num(prm.get("min_block_qty")))
    rc = _num(prm.get("relist_count"))
    if fam in RELIST_ROUTES and rc is not None and rc >= 0:
        out["max_listings"] = 1 + int(rc)
    out["qty_step"] = pos(_num(prm.get("quantity_increment")))
    if (ex or {}).get("policy"):
        out.update(fixed=False, asking_price=None, ladder_pct=None, review_min=None, min_hold_min=None,
                   tranche_pct=None, tranche_min=None, target_fraction=None, window_start_min=None,
                   window_end_min=None, clear_pct=None, clear_lead_min=None, tranche_offset=False, handoff_min=None,
                   whole_block=False,
                   block_min=None, max_listings=None)
    return out


def limits(plan: dict, ex_now: dict | None = None) -> dict:
    s = _settings(plan)
    p = plan.get("plan") or {}
    ex0 = plan.get("policy") or {}
    s_now = (((ex_now or {}).get("policy") or {}).get("settings") or {}) if ex_now else {}
    lv0, lv1 = _route_levels(ex0), _route_levels(ex_now)
    dl, bk, term = (p.get("dealer") or {}), (p.get("book") or {}), (p.get("terminal") or {})

    def hi(*vs: Any) -> float | None:
        xs = [v for v in (_num(x) for x in vs) if v is not None and v > 0]
        return max(xs) if xs else None

    def lo(*vs: Any) -> float | None:
        xs = [v for v in (_num(x) for x in vs) if v is not None and v > 0]
        return min(xs) if xs else None
    floors = [v for v in (_num(s.get("floor")), _num(p.get("floor")), _num(s_now.get("floor")), lv0["floor"],
                          lv1["floor"]) if v is not None]
    caps = [v for v in (_num(s.get("cap")), _num(p.get("cap")), _num(s_now.get("cap")), lv0["cap"], lv1["cap"])
            if v is not None]
    pol = (plan.get("policy") or {}).get("policy") or {}
    route_tranche = bool(lv0["tranche_pct"] or lv1["tranche_pct"])
    execution = pol.get("execution") or ("scheduled" if route_tranche else "")
    scheduled = "scheduled" in (execution, (((ex_now or {}).get("policy") or {}).get("execution") or ""))
    reserve = hi(s.get("reserve"), s_now.get("reserve"), dl.get("reserve"), lv0["reserve"], lv1["reserve"])
    salvage = s.get("salvage") if s.get("salvage") is not None else term.get("salvage")
    return {"floor": max(floors) if floors else None, "cap": min(caps) if caps else None, "tick": _num(p.get("tick")),
            "revision": str(s.get("policy_revision") or ""), "max_step_pct": _num(s.get("max_step_pct")),
            "review_min": _num(s.get("review_min")), "pulse_below_pct": _num(s.get("pulse_below_pct")),
            "cycle_minutes": _num(s.get("cycle_minutes")),
            "update": pol.get("update") or ("fixed_ask" if lv0["fixed"] or lv1["fixed"] else ""),
            "restore_above_pct": _num(s.get("restore_above_pct")),
            "asking_price": lv1["asking_price"] or lv0["asking_price"], "ladder_pct": lo(lv0["ladder_pct"],
                                                                                         lv1["ladder_pct"]),
            "route_review_min": hi(lv0["review_min"], lv1["review_min"]),
            "min_hold_min": hi(lv0["min_hold_min"], lv1["min_hold_min"]),
            "target_fraction": hi(lv0["target_fraction"], lv1["target_fraction"]),
            "window_start_min": hi(lv0["window_start_min"], lv1["window_start_min"]),
            "window_end_min": lo(lv0["window_end_min"], lv1["window_end_min"]),
            "clear_pct": lo(lv0["clear_pct"], lv1["clear_pct"]),
            "clear_lead_min": min([v for v in (lv0["clear_lead_min"], lv1["clear_lead_min"]) if v is not None],
                                  default=None),
            "tranche_offset": bool(scheduled and (lv0["tranche_offset"] or lv1["tranche_offset"])),
            "pulse_minutes": _num(s.get("pulse_minutes")),
            "handoff_min": lo(lv0["handoff_min"], lv1["handoff_min"]),
            "whole_block": bool(lv0["whole_block"] or lv1["whole_block"]),
            "block_min": hi(lv0["block_min"], lv1["block_min"]),
            "max_listings": min([v for v in (lv0["max_listings"], lv1["max_listings"]) if v is not None], default=None),
            "qty_step": lv1["qty_step"] or lv0["qty_step"],
            "zero_cut_pct": lo(s.get("zero_cut_pct"), s_now.get("zero_cut_pct")),
            "execution": execution, "reserve": reserve,
            "accept_reserve": hi(reserve, lv0["accept_reserve"], lv1["accept_reserve"]),
            "limit": hi(s.get("limit"), s_now.get("limit"), bk.get("limit")),
            "tranche_pct": lo(s.get("tranche_pct"), s_now.get("tranche_pct"), bk.get("tranche_pct"),
                              lv0["tranche_pct"], lv1["tranche_pct"]) if scheduled else None,
            "tranche_min": hi(s.get("tranche_min"), s_now.get("tranche_min"), lv0["tranche_min"], lv1["tranche_min"])
            if scheduled else None,
            "terminal": str(s.get("terminal") or term.get("final_sale") or ""),
            "residual": str(s.get("residual") or term.get("residual") or ""), "salvage": _num(salvage),
            "close_rule": str(ex0.get("close_rule") or (ex_now or {}).get("close_rule") or ""),
            "h_days": _h_days(ex0)}


def _clear_at(plan: dict | None, p: dict, lim: dict) -> float | None:
    """fee_date_clearance's clearance date for a position: its H less the route's lead_days (H itself when none is bound) — no cut below the opening ask before it (None: no H known, no clearance before H)."""
    hd = _h_deadline(plan, p)
    return None if hd is None else hd - (lim.get("clear_lead_min") or 0.0) * 60.0


def _entry(p: dict) -> float | None:
    """A position's unit entry price (its unit cost, else its cost basis over its original quantity)."""
    q0 = _num(p.get("original_qty")) or _num(p.get("qty"))
    return _num(p.get("unit_cost")) or ((_num(p.get("cost_basis")) or 0.0) / q0 if q0 else None)


def _target_level(p: dict, lim: dict) -> float | None:
    e = _entry(p)
    if not lim.get("target_fraction") or not e:
        return None
    tk = lim.get("tick") or 0.01
    return round(math.ceil(e * (1 + lim["target_fraction"]) / tk - 1e-6) * tk, 10)


def _tranche_most(p: dict, lim: dict) -> float | None:
    """A scheduled tranche's size: tranche_pct of the position's original quantity, rounded down onto the route's quantity increment — one increment at least (one unit when the route binds none)."""
    if lim.get("execution") != "scheduled" or not lim.get("tranche_pct"):
        return None
    q0 = _num(p.get("original_qty")) or _num(p.get("qty")) or 0.0
    if not q0:
        return None
    inc = lim.get("qty_step")
    raw = q0 * lim["tranche_pct"] / 100.0
    if not inc:
        return max(raw, min(1.0, q0))
    return round(max(math.floor(raw / inc + 1e-9) * inc, min(inc, q0)), 10)


def _on_step(q: float | None, lim: dict) -> float | None:
    """A quantity the app sizes, rounded down onto the route's quantity increment (none bound: as it is)."""
    inc = lim.get("qty_step")
    if q is None or not inc:
        return q
    return round(math.floor(q / inc + 1e-9) * inc, 10)


def _tranche_room(bid: str, pid: str, p: dict, lim: dict, now: float) -> dict | None:
    if lim.get("execution") != "scheduled" or not lim.get("tranche_min"):
        return None
    gap = lim["tranche_min"] * 60.0
    used, n = 0.0, 0
    for r in db.q(f"SELECT x.* FROM exit_prices x WHERE x.business_id=? AND x.position_id=? AND x.mode!='dry' AND "
                  f"(({TRANCHE_SQL}) OR (x.kind='accept' AND x.status='failed' AND x.mode='auto')) AND x.ts>?",
                  (bid, pid, now - gap + min(60.0, gap * 0.02))):
        q, d = _num(r["qty"]) or 0.0, db.jload(r.get("data"), {}) or {}
        if r["kind"] in SALE_KINDS and r["status"] in ("confirmed", "mismatch", "failed"):
            qf = _num(d.get("qty_filled"))
            if qf is None and r["status"] != "failed" and r["mode"] == "auto":
                keys = _act_keys(r)
                marks = ",".join("?" * len(keys))
                own = _num((db.q1(f"SELECT SUM(qty) q FROM exit_prices WHERE business_id=? AND position_id=? AND "
                                  f"kind='fill' AND status='confirmed' AND (json_extract(data,'$.fill_id') IN ({marks}) "
                                  f"OR json_extract(data,'$.idem') IN ({marks}) OR json_extract(data,'$.from_event')=?)",
                                  (bid, pid, *keys, *keys, r["id"])) or {}).get("q"))
                qf = own if own else None
            q = min(q, qf) if qf is not None else (0.0 if r["status"] == "failed" else q)
        if q > 1e-9:
            used, n = used + q, n + 1
    most = _tranche_most(p, lim)
    if most is None:
        return {"used": used, "most": 0.0 if n else float("inf"), "left": 0.0 if n else float("inf")}
    return {"used": used, "most": most, "left": max(0.0, most - used)}


def _set_at(bid: str, pid: str, price: float | None, half: float) -> float | None:
    if price is None:
        return None
    at = None
    for r in db.q(f"SELECT x.kind, x.price, x.ts FROM exit_prices x WHERE x.business_id=? AND x.position_id=? AND "
                  f"x.mode!='dry' AND ({PRICE_SQL}) ORDER BY x.id DESC LIMIT 50", (bid, pid)):
        if r["kind"] == "cancel" or r["price"] is None or abs(float(r["price"]) - price) > half:
            break
        at = float(r["ts"])
    return at


def _prev_ask(bid: str, pid: str, seen: float | None) -> float | None:
    """The ask a new one is measured against (its prev_price): what the venue shows, else — taken down, or shown gone — the ask last set: a relist at the same price is no cut, one below it is (CUT_SQL)."""
    if seen is not None:
        return seen
    ls = _latest(bid, [pid], OPENING_SQL).get(str(pid))
    return _num(ls["price"]) if ls else None


def _tick(price: float, tick: float | None) -> float:
    t = tick or 0.01
    return round(math.floor(price / t + 0.5) * t, 10)



def _policy(plan: dict) -> dict:
    return ((plan.get("policy") or {}).get("policy") or {}) if plan else {}


def _ev(plan: dict, kind: str) -> dict | None:
    v = (plan.get("meta") or {}).get(kind)
    return v if isinstance(v, dict) else None


from .exit_tables import columns as _columns, epoch as _epoch, has_rows as _has_rows, read_rows as _read_rows

TABLE_IN_PROCESS_BYTES = 1_000_000
TABLE_CHILD_S = 120.0
LATE_SHARE = 0.25
LATE_MAX_MIN = 60.0
DATA_CHECK_WAIT_S = 5.0
DATA_CHECK_RUN_S = 30.0
TABLE_KEEP = 8_000_000
TEMPORARY_STOPS = ("yielded", "killed_pressure", "stopped")


def _table_job(b: dict, job: dict, size: int, *, wait: float = TABLE_CHILD_S, run_s: float = TABLE_CHILD_S,
               urgent: bool = False) -> dict:
    from . import exit_tables
    if size <= TABLE_IN_PROCESS_BYTES:
        out = exit_tables.run(job)
    else:
        from . import ram
        try:
            op = ram.wait_for(business_id=b["id"], kind="profile", name=f"exit-{job.get('job')}",
                              command=f"exit table {job.get('job')}", max_wait=wait, deadline=time.time() + wait,
                              urgent=urgent)
        except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
            raise TemporaryInvalid([WORDS["table_wait"].format(why=e)]) from None
        res: dict = {}
        try:
            res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.exit_tables"], input_text=json.dumps(job),
                                  timeout=run_s, cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                                  stderr_apart=True, keep=TABLE_KEEP)
        finally:
            end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                             outcome="timeout" if res.get("timed_out") else None if res else "failed",
                             reason="" if res else "the table could not be read")
        end = end or {}
        outcome = end.get("outcome") or ("timeout" if res.get("timed_out") else None)
        why = str(end.get("reason") or end.get("said") or "")
        if outcome in TEMPORARY_STOPS or (outcome == "failed" and end.get("under_reserved")):
            raise TemporaryInvalid([WORDS["table_wait"].format(why=why)])
        if outcome == "timeout" and run_s < TABLE_CHILD_S:
            raise TemporaryInvalid([WORDS["table_slow"].format(s=int(run_s))])
        text = res.get("out") or ""
        lines = [ln for ln in text.splitlines() if ln.strip()]
        try:
            out = json.loads(lines[-1]) if lines else None
        except ValueError:
            out = None
        if not isinstance(out, dict):
            if len(text) >= TABLE_KEEP - 1:
                raise Invalid([WORDS["table_big_result_embed" if job.get("method") == "embeddings" else
                                     "table_big_result"].format(path=job.get("rel") or job.get("path"))])
            out = {"error": (why or f"exit {res.get('code')}") + (" (timed out)" if outcome == "timeout" else "")}
    if out.get("error"):
        raise Invalid([WORDS["table_unreadable"].format(path=job.get("rel") or job.get("path"), why=out["error"])])
    return out


def late_slack(lim: float | None) -> float:
    """Minutes a reference may be past its max age before the plan calls it too old: a quarter of it, LATE_MAX_MIN at most (a collector due every `max_age_min` minutes is late by its own run)."""
    return round(min(lim * LATE_SHARE, LATE_MAX_MIN), 2) if lim and lim > 0 else 0.0


def _table_check(b: dict, t: dict, max_age_min: float | None, now: float, *,
                 wait: float | None = None, run_s: float | None = None,
                 seen: dict | None = None) -> tuple[bool | None, str]:
    errs: list[str] = []
    p = _inside(b, t.get("path"), "reference.tables.path", errs)
    if not p:
        return False, errs[0]
    E = WORDS["ev"]
    path = t["path"]
    try:
        cols = _columns(p)
        rows = _has_rows(p)
    except Exception as e:
        return False, E["t_unreadable"].format(path=path, err=type(e).__name__)
    tf = t.get("time_field") or ""
    named = list(dict.fromkeys([*(t.get("fields") or []), *([tf] if tf else [])]))
    if named and not cols:
        return False, E["t_no_columns"].format(path=path)
    missing = [f for f in named if f not in cols]
    if missing:
        return False, E["t_no_column"].format(path=path, cols=", ".join(missing))
    if not rows:
        return False, E["t_empty"].format(path=path)
    lims = [v for v in (_num(t.get("max_age_min")), max_age_min) if v is not None and v > 0]
    lim = min(lims) if lims else None
    slack = late_slack(lim)
    if tf and p.stat().st_size <= DISCOVER_MAX_BYTES:
        try:
            got = _table_job(b, {"job": "newest", "path": str(p), "rel": path, "field": tf,
                                 "max_rows": DISCOVER_MAX_ROWS}, p.stat().st_size, urgent=True,
                             **({"wait": wait} if wait is not None else {}),
                             **({"run_s": run_s} if run_s is not None else {}))
        except TemporaryInvalid as e:
            return (None if wait is not None else False), e.errors[0]
        except Invalid as e:
            return False, e.errors[0]
        except Exception as e:
            return False, E["t_unreadable"].format(path=path, err=type(e).__name__)
        if got.get("newest") is None:
            return False, E["t_no_time"].format(path=path, field=tf)
        age = max(0.0, (now - float(got["newest"])) / 60.0)
        if seen is not None and lim:
            seen[path] = float(got["newest"]) + (lim + slack) * 60.0
        if lim is not None and lim > 0 and age > lim + slack:
            return False, E["t_old_rows"].format(path=path, field=tf, age=f"{age:.0f}", lim=f"{lim:g}",
                                                 slack=f"{slack:g}")
        return True, E["t_ok"].format(path=path, cols=len(cols), age=f"{age:.0f}")
    age = (now - p.stat().st_mtime) / 60.0
    if seen is not None and lim:
        seen[path] = p.stat().st_mtime + (lim + slack) * 60.0
    if lim is not None and lim > 0 and age > lim + slack:
        return False, E["t_old"].format(path=path, age=f"{age:.0f}", lim=f"{lim:g}", slack=f"{slack:g}")
    return True, E["t_ok_mtime"].format(path=path, cols=len(cols), age=f"{age:.0f}")


def _trigger_gap(ex: dict | None) -> list[str]:
    """The trigger levels the instrument's route leaves unbound (instrument.trigger_gap) — [] when it is no trigger exit, or when it cannot be read."""
    if not ex or not ex.get("family"):
        return []
    from . import instrument
    try:
        return instrument.trigger_gap(ex["family"], ex.get("params"))
    except Exception:
        return []


def _gap_where(b: dict) -> str:
    """Where the app's question about the trigger level stands (instrument.gap_state), in words."""
    W = WORDS["ev"]["trigger_where"]
    from . import instrument
    try:
        bb = db.business(b["id"]) or b
        how, q = instrument.gap_state(bb, instrument.current(b["id"]) or {}, "trigger")
    except Exception:
        how, q = "", None
    return W.get(how, W[""]).format(q=q)


_data_at: dict[int, float] = {}


def _data_check(b: dict, plan: dict, now: float, *, force: bool = False) -> dict | None:
    tabs = (((plan.get("plan") or {}).get("reference") or {}).get("tables")) or []
    if not tabs:
        return None
    pmax = _num(_settings(plan).get("max_age_min"))
    lims = [v for v in [pmax, *(_num(t.get("max_age_min")) for t in tabs)] if v is not None and v > 0]
    every = max(60.0, min(min(lims) * 30.0, 1800.0)) if lims else 1800.0
    prev = (plan.get("meta") or {}).get("data_check")
    prev = prev if isinstance(prev, dict) else None
    if not force and now - _data_at.get(plan["id"], 0.0) < every:
        return prev
    _data_at[plan["id"]] = now
    seen: dict = {}
    res = [_table_check(b, t, pmax, now, wait=DATA_CHECK_WAIT_S, run_s=DATA_CHECK_RUN_S, seen=seen) for t in tabs]
    und = (plan.get("meta") or {}).get("data_undecided")
    und = und if isinstance(und, dict) else None
    kind = ""
    fresh_until = min(seen.values()) if seen else None
    if any(x is None for x, _ in res):
        why = "; ".join(w for x, w in res if x is None and w)[:300]
        since, n = float((und or {}).get("since") or now), int((und or {}).get("n") or 0) + 1
        _meta(plan, data_undecided={"since": since, "n": n, "why": why})
        _data_at[plan["id"]] = now - every + min(every, 60.0 * 2 ** min(n - 1, 6))
        until = _num((prev or {}).get("fresh_until")) if (prev or {}).get("ok") else None
        if until is None:
            bound = min(lims) * 60.0 if lims else 4 * every
            until = since + min(bound, every)
        if now < until:
            return prev
        ok, kind = False, "unchecked"
        words = WORDS["data_unchecked"].format(age=_age_words(now - since), why=why or "—")
        fresh_until = None
    else:
        if und:
            _meta(plan, data_undecided=None)
        ok = all(x for x, _ in res)
        words = "; ".join(w for x, w in res if not x)
    if prev and bool(prev.get("ok")) == ok and prev.get("kind", "") == kind and \
            _verdict_key(prev.get("words") or "") == _verdict_key(words):
        if ok and fresh_until is not None and _num(prev.get("fresh_until")) != fresh_until:
            _meta(plan, data_check={**prev, "fresh_until": fresh_until})
            return {**prev, "fresh_until": fresh_until}
        return prev
    cur = {"at": now, "ok": ok, "words": words, **({"kind": kind} if kind else {}),
           **({"fresh_until": fresh_until} if ok and fresh_until is not None else {})}
    _meta(plan, data_check=cur)
    if not ok and data_wait({**plan, "meta": {**(plan.get("meta") or {}), "data_check": cur}}):
        try:
            _withdraw_wait_held(b)
        except Exception as e:
            events.emit("error", f"exit data check: price items: {type(e).__name__}: {str(e)[:200]}",
                        business_id=b["id"])
    if not ok or (prev and not prev.get("ok")):
        health_row(b["id"], plan["id"], "review", ok, words or "the collected data is fresh again")
        events.emit("supervisor", (WORDS[_data_notice({**plan, "meta": {**(plan.get("meta") or {}), "data_check": cur}},
                                                     cur)].format(why=words)
                                   if not ok else f"exit plan #{plan['seq']}: the collected data is fresh again"),
            business_id=b["id"])
        events.state(b["id"], "exit")
    return cur


def waits_by_policy(policy_row: Any) -> bool:
    if isinstance(policy_row, dict):
        pol = policy_row.get("policy")
        policy_row = ((pol or {}).get("settings") or {}).get("missing_reference") if isinstance(pol, dict) else None
    return policy_row not in ("previous_valid", "fallback_source")


def data_wait(plan: dict | None) -> dict | None:
    if not plan or plan.get("status") not in ("ready", "running", "stale"):
        return None
    dc = (plan.get("meta") or {}).get("data_check")
    if not isinstance(dc, dict) or dc.get("ok") is not False or dc.get("live"):
        return None
    return dc if waits_by_policy(plan.get("policy")) else None


def _data_notice(plan: dict, dc: dict) -> str:
    """The notice of a data verdict that is not ok, in words — WORDS' key."""
    if dc.get("live"):
        return "notice_live_short"
    unchecked = dc.get("kind") == "unchecked"
    if data_wait(plan):
        return "notice_data_unchecked_wait" if unchecked else "notice_data_wait"
    return "notice_data_unchecked_stop" if unchecked else "notice_data_stale"


def _age_words(s: float) -> str:
    for n, w in ((86400, "d"), (3600, "h"), (60, "min")):
        if s >= n:
            return f"{int(round(s / n))} {w}"
    return f"{int(round(max(0.0, s)))} s"


_AGE_RE = re.compile(r"\d+(\.\d+)?\s?(s|min|h|d)\b")


def _verdict_key(words: str) -> str:
    """A data verdict's words with every age left out: the same verdict a minute older is the same verdict."""
    return _AGE_RE.sub("#", words or "")


def _item(n: int, verdict: str, evidence: str) -> dict:
    return {**ITEM[n], "verdict": verdict, "evidence": evidence[:EVIDENCE_CHARS]}


def _route_terms_words(lim: dict, ex: dict) -> str:
    if (ex or {}).get("policy"):
        return ""
    W = WORDS["ev"]["route_terms"]
    out = []
    if lim.get("asking_price"):
        out.append(W["asking_price"].format(v=money(lim["asking_price"])))
    elif lim.get("update") == "fixed_ask":
        out.append(W["fixed"])
    if lim.get("ladder_pct"):
        out.append(W["ladder_pct"].format(v=f"{lim['ladder_pct']:g}"))
    if lim.get("route_review_min"):
        out.append(W["route_review_min"].format(v=every_words(lim["route_review_min"] * 60)))
    if lim.get("min_hold_min"):
        out.append(W["min_hold_min"].format(v=every_words(lim["min_hold_min"] * 60)))
    if lim.get("tranche_pct") and lim.get("tranche_min") and not ((ex or {}).get("policy") or {}).get("execution"):
        out.append(W["tranche"].format(pct=f"{lim['tranche_pct']:g}", every=every_words(lim["tranche_min"] * 60)))
    if lim.get("target_fraction"):
        out.append(W["target_fraction"].format(v=f"{lim['target_fraction'] * 100:g}%"))
    if lim.get("window_start_min") or lim.get("window_end_min"):
        out.append(W["window"].format(a=every_words((lim.get("window_start_min") or 0) * 60) if
                                      lim.get("window_start_min") else "0 s",
                                      b=every_words(lim["window_end_min"] * 60) if lim.get("window_end_min") else "H"))
    if lim.get("clear_pct"):
        lead = lim.get("clear_lead_min") or 0.0
        out.append(W["clear_pct"].format(v=f"{lim['clear_pct']:g}", when=W["clear_when"]["lead" if lead else "h"].format(
            lead=every_words(lead * 60.0))))
    if lim.get("tranche_offset"):
        out.append(W["offset"])
    if lim.get("handoff_min"):
        out.append(W["handoff"].format(v=every_words(lim["handoff_min"] * 60)))
    if lim.get("whole_block"):
        out.append(W["whole_block"])
        if lim.get("block_min"):
            out.append(W["block_min"].format(v=_plain(lim["block_min"])))
    if lim.get("max_listings"):
        out.append(W["relists"].format(v=lim["max_listings"]))
    if lim.get("qty_step") and lim.get("tranche_pct"):
        out.append(W["qty_step"].format(v=_plain(lim["qty_step"])))
    return ", ".join(out)


def evaluate(b: dict, plan: dict, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    E = WORDS["ev"]
    ex = plan.get("policy") or {}
    pol = ex.get("policy") or {}
    s = pol.get("settings") or {}
    pdoc = plan.get("plan") or {}
    ref = pdoc.get("reference") or {}
    items: list[dict] = []
    gap = _trigger_gap(ex)
    if not ex:
        items.append(_item(1, "FAIL", WORDS["no_instrument"]))
    elif gap:
        items.append(_item(1, "FAIL", E["trigger_gap"].format(terms=", ".join(gap), where=_gap_where(b))))
    elif pol:
        errs = [*(ex.get("validation_errors") or [])]
        if ex.get("binding_status") == "bound" and not errs:
            items.append(_item(1, "PASS", E["bound"].format(profile=pol.get("profile"),
                                                            rev=s.get("policy_revision") or "—")))
        else:
            keys = ex.get("missing_bindings") or []
            miss = ", ".join(f"{lab} (`{k}`)" if lab != k else k for k, lab in zip(keys, _setting_labels(keys)))
            items.append(_item(1, "FAIL", E["report_draft" if miss and not errs else "report"].format(why="; ".join(
                [*([E["missing"].format(keys=miss)] if miss else []), *errs]))))
    elif ex.get("binding_status") == "missing":
        items.append(_item(1, "FAIL", "; ".join(ex.get("validation_errors") or [E["route_needs"]])))
    else:
        own = [k for k in ("floor",) if pdoc.get(k) is None] + \
              ([] if (pdoc.get("terminal") or {}).get("final_sale") else ["terminal.final_sale"])
        items.append(_item(1, "PASS" if not own else "FAIL",
                           E["own_ok"].format(sell=ex.get("sell") or "?") if not own else
                           E["own_missing"].format(keys=", ".join(own))))
    if not pdoc:
        items.append(_item(2, "UNVERIFIED", WORDS["plan_first"]))
    else:
        tabs = ref.get("tables") or []
        res = [_table_check(b, t, _num(s.get("max_age_min")), now, wait=TABLE_CHILD_S) for t in tabs]
        if any(x is None for x, _ in res):
            raise TemporaryInvalid([w for x, w in res if x is None])
        test = _ev(plan, "test") or {}
        if tabs and all(ok for ok, _ in res):
            items.append(_item(2, "PASS", "; ".join(w for _, w in res)))
        elif tabs:
            items.append(_item(2, "FAIL", "; ".join(w for ok, w in res if not ok)))
        elif ref.get("live") and test.get("positions"):
            share = (test.get("with_reference") or 0) / max(1, test["positions"])
            items.append(_item(2, "PASS" if share >= DISCOVER_SHARE else "FAIL",
                               E["live_share"].format(n=test.get("with_reference"), positions=test["positions"])))
        else:
            items.append(_item(2, "UNVERIFIED", E["live_wait"]))
    reference = pol.get("reference") or ""
    if reference in LIVE_REFERENCES or (not pol and (ex.get("sell_price") in ("firm_quote", "spot", "book_sweep",
                                                                               "limit_order"))):
        items.append(_item(3, "N/A", E["na_live"]))
    else:
        dv = _ev(plan, "discover")
        if not dv:
            items.append(_item(3, "UNVERIFIED", E["no_discover"]))
        elif dv.get("lookback_days") and not dv.get("lookback_applied"):
            items.append(_item(3, "FAIL", E["discover_no_time"].format(
                method=dv.get("method"), table=dv.get("table"), days=f"{_num(dv['lookback_days']) or 0:g}")))
        else:
            ok = dv.get("share", 0) >= DISCOVER_SHARE
            items.append(_item(3, "PASS" if ok else "FAIL", E["discover"].format(
                method=dv.get("method"), matched=dv.get("matched"), sample=dv.get("sample"),
                min_comps=dv.get("min_comps"), table=dv.get("table"))
                + (E["discover_lookback"].format(days=f"{_num(dv['lookback_days']) or 0:g}")
                   if dv.get("lookback_days") else "")))
        if items[-1]["verdict"] != "PASS" and _similar_items(plan):
            items[-1] = _item3_must(items[-1])
    rv = _ev(plan, "retro")
    if not rv:
        items.append(_item(4, "UNVERIFIED", E["no_retro"]))
    else:
        items.append(_item(4, *_retro_verdict(rv)))
    upd = pol.get("update") or ""
    if upd in ("pace_markdown", "pulse_and_pace"):
        pid = pdoc.get("pid") or {}
        bound_ = all(_num(s.get(k)) is not None or _num(pid.get(k2)) is not None for k, k2 in
                     (("pace_gain", "gain"), ("acceleration", "acceleration"), ("max_step_pct", "max_step_pct")))
        conv = (rv or {}).get("converged")
        verdict = "PASS" if bound_ and conv else "FAIL" if not bound_ or conv is False else "UNVERIFIED"
        items.append(_item(5, verdict, E["pid"].format(
            gain=s.get("pace_gain", pid.get("gain")), acc=s.get("acceleration", pid.get("acceleration")),
            step=s.get("max_step_pct", pid.get("max_step_pct")),
            conv=E["conv"]["yes" if conv else "no" if conv is False else "unsaid"])))
    else:
        items.append(_item(5, "N/A", E["na_update"].format(update=upd or E["na_update_none"])))
    if pol.get("profile") == "buy_box" and (pol.get("update") or "pulse_and_pace") != "pulse_and_pace":
        items.append(_item(6, "N/A", E["na_bb_update"].format(update=pol.get("update"))))
    elif pol.get("profile") == "buy_box":
        bb = pdoc.get("buy_box") or {}
        u = _num(s.get("pulse_below_pct")) if s.get("pulse_below_pct") is not None else _num(bb.get("undercut_pct"))
        r = _num(s.get("restore_above_pct")) if s.get("restore_above_pct") is not None else _num(bb.get("restore_pct"))
        pm = _num(s.get("pulse_minutes")) if s.get("pulse_minutes") is not None else _num(bb.get("time_under_min"))
        cm = _num(s.get("cycle_minutes")) if s.get("cycle_minutes") is not None else _num(bb.get("cycle_min"))
        cad = _num(plan.get("cadence_s"))
        if None in (u, r, pm, cm) or not pm < cm:
            items.append(_item(6, "FAIL", E["bb_unbound"]))
        elif cad and cad > pm * 60.0 + 1e-9:
            real = aggressiveness(u, min(cm, pm + cad / 60.0), cm)["score"]
            items.append(_item(6, "FAIL", E["bb_cadence"].format(every=every_words(cad), pm=f"{pm:g}",
                                                                upto=f"{min(cm, pm + cad / 60.0):g}",
                                                                real=f"{real:g}",
                                                                score=f"{aggressiveness(u, pm, cm)['score']:g}")))
        else:
            ag = aggressiveness(u, pm, cm)
            items.append(_item(6, "PASS", E["bb"].format(u=f"{u:g}", pm=f"{pm:g}", cm=f"{cm:g}", r=f"{r:g}",
                                                        score=f"{ag['score']:g}", ppd=f"{ag['pulses_per_day']:g}")))
    else:
        items.append(_item(6, "N/A", E["na_bb"]))
    if pol.get("profile") == "dealer" or (not pol and ex.get("sell_to") == "dealer"):
        dl = pdoc.get("dealer") or {}
        basis = s.get("tier_basis") or dl.get("tier_basis")
        walk = dl.get("walk")
        walked = bool(basis) and (basis == "whole_block" or walk in ("top_down", "from_max"))
        final = s.get("terminal") or (pdoc.get("terminal") or {}).get("final_sale") or ""
        if final == "residual_only":
            resid = s.get("residual") or (pdoc.get("terminal") or {}).get("residual") or "—"
            liq = bool(dl.get("liquidate_by_h"))
            items.append(_item(7, "PASS" if walked and not liq else "FAIL", E["dealer_residual_liq" if liq else
                                                                              "dealer_residual"].format(
                basis=basis or "—", walk=walk or "—", residual=resid)))
        else:
            ok = walked and bool(dl.get("liquidate_by_h"))
            items.append(_item(7, "PASS" if ok else "FAIL", E["dealer"].format(
                basis=basis or "—", walk=walk or "—", liq=E["yes" if dl.get("liquidate_by_h") else "no"])))
    else:
        items.append(_item(7, "N/A", E["na_dealer"]))
    if pol.get("profile") in ("deep_book", "shallow_book") or (not pol and ex.get("sell_price") in ("book_sweep",
                                                                                                    "limit_order")):
        bk = pdoc.get("book") or {}
        depth = s.get("depth_terms") or bk.get("depth_terms")
        tol = _num(bk.get("tolerance_pct"))
        limit = _num(bk.get("limit")) if bk.get("limit") is not None else _num(s.get("limit"))
        tranche = _num(bk.get("tranche_pct")) if bk.get("tranche_pct") is not None else _num(s.get("tranche_pct"))
        ok = bool(depth) and (tol is not None or limit is not None or tranche is not None or
                              pol.get("execution") in ("on_arrival",))
        from .exit_policy import js_num
        dash = lambda v: "—" if v is None else js_num(v)
        items.append(_item(8, "PASS" if ok else "FAIL", E["book"].format(depth=depth or "—", tol=dash(tol),
                                                                         limit="—" if limit is None else money(limit),
                                                                         tranche=dash(tranche))))
    else:
        items.append(_item(8, "N/A", E["na_book"]))
    lim = limits(plan)
    h = _num(ex.get("h_days")) or _num((ex.get("params") or {}).get("H_days"))
    term = pdoc.get("terminal") or {}
    final = s.get("terminal") or term.get("final_sale")
    resid = s.get("residual") or term.get("residual")
    missing = [E["keys9"][k] for k, v in (("floor", lim["floor"]), ("h", h), ("final", final), ("resid", resid))
               if v is None or v == ""]
    terms9 = (E["bound9_reserve"].format(v=money(lim["reserve"])) if lim["reserve"] is not None else "") + \
        (E["bound9_limit"].format(v=money(lim["limit"])) if lim["limit"] is not None else "")
    if lim["accept_reserve"] is not None and lim["reserve"] is None:
        terms9 += E["bound9_entry_reserve" if not pol and ex.get("family") in STEP_RESERVE_ROUTES else
                    "bound9_accept_reserve"].format(v=money(lim["accept_reserve"]))
    rt = _route_terms_words(lim, ex)
    terms9 += E["bound9_route"].format(terms=rt) if rt else ""
    held = [E["h_levels"][k] for k, v in (("floor", lim["floor"]), ("reserve", lim["reserve"] or lim["accept_reserve"]),
                                           ("limit", lim["limit"])) if v is not None]
    what = held[0] if len(held) == 1 else ", ".join(held[:-1]) + E["and"] + held[-1] if held else ""
    if what and final in FINAL_SALES:
        terms9 += E["bound9_h_free"].format(final=_option_label("terminal", final), what=what)
    elif what and final == "residual_only":
        terms9 += E["bound9_h_salvage"].format(v=money(lim["salvage"]), what=what) \
            if lim["residual"] == "net_salvage" and lim["salvage"] is not None else E["bound9_h_keep"].format(what=what)
    items.append(_item(9, "PASS" if not missing else "FAIL",
                       E["bound9"].format(floor=money(lim["floor"]), h=_js(h) if h else "—",
                                          final=_option_label("terminal", final),
                                          resid=_option_label("residual", resid)) + terms9
                       if not missing else E["unbound9"].format(keys=", ".join(missing))))
    tv = _ev(plan, "test")
    fp_now = plan_fp(b, plan)
    if not tv:
        items.append(_item(10, "UNVERIFIED", E["test_wait_mem"] if (plan.get("meta") or {}).get("test_wait") else
                           E["no_test"]))
    elif tv.get("plan_fp") and tv["plan_fp"] != fp_now:
        items.append(_item(10, "UNVERIFIED", E["test_changed"]))
    elif tv.get("errors"):
        items.append(_item(10, "FAIL", E["test_errors"].format(errs="; ".join(tv["errors"][:3]))))
    elif not tv.get("positions"):
        items.append(_item(10, "UNVERIFIED", E["test_no_pos"]))
    elif tv.get("missing"):
        items.append(_item(10, "FAIL", E["test_missing"].format(n=len(tv["missing"]), positions=tv["positions"],
                                                                ids=", ".join(tv["missing"][:5]))))
    else:
        d_, p_ = int(tv.get("decided") or 0), int(tv["positions"])
        items.append(_item(10, "PASS", E["test_ok"].format(
            decided=E["test_decisions"]["one" if d_ == 1 else "many"].format(n=d_),
            positions=E["test_positions"]["one" if p_ == 1 else "many"].format(n=p_),
            sample=E["test_sample"] if tv.get("sample") else "")))
    items.append(_venue_item(b, plan))
    if not tv:
        items.append(_item(12, "UNVERIFIED", E["no_dry"]))
    else:
        items.append(_item(12, "PASS" if tv.get("heartbeat") else "FAIL", E["hb_ok" if tv.get("heartbeat") else
                                                                            "hb_missing"]))
    items.append(_labels_item(b, plan, h))
    return items


def _labels_item(b: dict, plan: dict, h: float | None) -> dict:
    E = WORDS["ev"]
    try:
        from . import labels
        rep = labels.latest(b["id"])
        if not rep:
            return _item(13, "N/A", E["labels_none"])
        lab = ((plan.get("plan") or {}).get("labels")) or {}
        if not lab:
            return _item(13, "UNVERIFIED", E["labels_unsaid"])
        ids = {str(m.get("id")) for m in (rep.get("doc") or {}).get("methods") or [] if isinstance(m, dict)
               and m.get("id")}
        bad = [f"{k} `{lab[k]}`" for k in ("fill", "close") if lab.get(k) and str(lab[k]) not in ids]
        win = _num(lab.get("window_days"))
        why = []
        missing = [k for k in ("fill", "close", "identity", "window_days") if lab.get(k) in (None, "")]
        if missing:
            why.append(E["labels_missing"].format(keys=", ".join(f"labels.{k}" for k in missing)))
        if bad:
            why.append(E["labels_unknown"].format(names=", ".join(bad),
                                                  ids=", ".join(f"`{x}`" for x in sorted(ids)[:8]) or "none"))
        if win is not None and h and win > float(h) + 1e-9:
            why.append(E["labels_window"].format(w=_js(win), h=_js(h)))
        if lab.get("identity") == "exact" and _similar_items(plan):
            sim = (((plan.get("plan") or {}).get("reference") or {}).get("similarity") or {}).get("method") or \
                _policy(plan).get("reference") or (_ev(plan, "discover") or {}).get("method") or "similar items"
            why.append(E["labels_identity"].format(method=sim))
        if why:
            return _item(13, "FAIL", "; ".join(why))
        return _item(13, "PASS", E["labels_ok"].format(
            fill=lab["fill"], close=lab["close"],
            identity=E["labels_identities"].get(lab["identity"], lab["identity"]), window=_js(win),
            when=_when(rep.get("at"))))
    except Exception as e:
        return _item(13, "UNVERIFIED", E["labels_unread"].format(why=f"{type(e).__name__}: {str(e)[:200]}"))


def _similar_items(plan: dict) -> bool:
    sim = (((plan.get("plan") or {}).get("reference") or {}).get("similarity") or {}).get("method")
    ref = _policy(plan).get("reference")
    if ref == "comparable_sales" or sim in SIMILAR_METHODS:
        return True
    return not ref and not sim and (_ev(plan, "discover") or {}).get("method") in SIMILAR_METHODS


def _item3_must(it: dict) -> dict:
    return {**it, "level": "must", "evidence": (it["evidence"] + WORDS["ev"]["discover_must"])[:EVIDENCE_CHARS]}


def _retro_verdict(rv: dict) -> tuple[str, str]:
    E = WORDS["ev"]
    n, realized = int(rv.get("items") or 0), int(rv.get("realized") or 0)
    err = _num(rv.get("median_error_pct"))
    more = E["retro_sell_through"].format(st=rv["sell_through"]) if rv.get("sell_through") is not None else ""
    if n < RETRO_ITEMS_MIN or realized < RETRO_ITEMS_MIN or err is None:
        return "FAIL", E["retro_few"].format(n=n, method=rv.get("method") or "—", realized=realized,
                                             min=RETRO_ITEMS_MIN) + more
    words = E["retro_err"].format(n=n, method=rv.get("method") or "—", realized=realized, err=f"{err:g}",
                                  max=f"{RETRO_MAX_ERROR_PCT:g}") + more
    return ("PASS" if err <= RETRO_MAX_ERROR_PCT else "FAIL"), words


def _venue_item(b: dict, plan: dict | None = None, auto: bool | None = None) -> dict:
    E = WORDS["ev"]
    if not ((db.business(b["id"]) or b).get("autopilot_exit") if auto is None else auto):
        return _item(11, "N/A", E["auto_off"])
    hv = ((_ev(plan, "test") if plan else None) or {}).get("has_verify")
    if hv is not True:
        return {**_item(11, "FAIL", E["venue_no_verify" if hv is False else "venue_verify_unknown"]), "level": "must"}
    r = db.q1("SELECT id, mode, ts FROM exit_prices WHERE business_id=? AND kind IN ('list','reprice','order',"
              "'accept','cancel','closeout') AND status='confirmed' AND mode IN ('auto','member') ORDER BY id DESC "
              "LIMIT 1", (b["id"],))
    if r:
        return _item(11, "PASS", E["venue_auto" if r["mode"] == "auto" else "venue_member"].format(id=r["id"]))
    return _item(11, "UNVERIFIED", E["venue_none"])


def aggressiveness(undercut_pct: float, pulse_minutes: float, cycle_minutes: float) -> dict:
    share = pulse_minutes / cycle_minutes if cycle_minutes else 0.0
    per_day = 1440.0 / cycle_minutes if cycle_minutes else 0.0
    return {"drop_pct": undercut_pct, "time_under_share": round(share, 6), "pulses_per_day": round(per_day, 6),
            "score": round(undercut_pct * share * per_day, 6)}


def result_of(items: list[dict], accepted: list[int] | None = None, *, auto_on: bool = False) -> tuple[str, list[int]]:
    """(pass | checklist | fail, the failing items)."""
    acc = set(accepted or [])
    failing = []
    for it in items:
        if it["verdict"] in ("PASS", "N/A"):
            continue
        if it.get("level") == "warning":
            continue
        if it["n"] == 11 and not auto_on:
            continue
        if it["level"] != "must" and it["n"] in acc:
            continue
        failing.append(it["n"])
    if not failing:
        return "pass", []
    ck = [n for n in CHECKLIST_ITEMS if n in failing]
    return ("checklist" if not ck else "fail"), failing


def gate_of(b: dict, plan: dict | None, auto: bool | None = None) -> dict:
    if not plan or not plan.get("gate"):
        return {"at": None, "items": [], "result": "none", "failing": [], "accepted": [], "accepted_by": {},
                "stale": False, "stale_why": ""}
    g = dict(plan["gate"])
    dc = (plan.get("meta") or {}).get("data_check")
    newer = isinstance(dc, dict) and plan.get("status") in ("ready", "running") and \
        float(dc.get("at") or 0) >= float(g.get("at") or 0)
    live2 = newer and dc.get("ok") is False
    fresh2 = newer and dc.get("ok") is True
    items = [_venue_item(b, plan, auto) if it["n"] == 11 else
             _item(2, "FAIL", WORDS["ev"]["data_stale"].format(why=dc.get("words") or "", at=_when(dc.get("at"))))
             if it["n"] == 2 and live2 and not dc.get("live") else
             _item(2, "PASS", WORDS["ev"]["data_fresh"].format(at=_when(dc.get("at"))))
             if it["n"] == 2 and fresh2 and it.get("verdict") == "FAIL" else it for it in g.get("items") or []]
    if any(it["n"] == 3 and it["verdict"] in ("FAIL", "UNVERIFIED") and it["level"] != "must" for it in items) and \
            _similar_items(plan):
        items = [_item3_must(it) if it["n"] == 3 else it for it in items]
    acc = [n for n in g.get("accepted") or [] if not any(it["n"] == n and it["level"] == "must" for it in items)]
    bb = db.business(b["id"]) or b
    res, failing = result_of(items, acc, auto_on=bool(bb.get("autopilot_exit") if auto is None else auto))
    if live2 and res == "fail" and not [n for n in failing if n in CHECKLIST_ITEMS and n != 2]:
        res = "checklist"
    fp = plan_fp(bb, plan)
    stale = bool(g.get("fingerprint")) and g["fingerprint"] != fp
    return {"at": g.get("at"), "items": items, "result": res, "failing": failing, "accepted": acc,
            "accepted_by": {str(n): w for n, w in (g.get("accepted_by") or {}).items() if int(n) in acc},
            "stale": stale, "stale_why": WORDS["notice_script_changed"] if stale else ""}


def run_gate(b: dict, plan: dict | None = None, *, by: str = "the exit robot",
             accept: tuple[int, str] | None = None) -> dict:
    """`hcb exit gate`: the draft's gate (else the active plan's), recorded; the draft becomes ready (the active plan it replaces is retired) or gated."""
    bid = b["id"]
    plan = plan or draft_plan(bid) or active_plan(bid)
    if not plan or not plan.get("plan"):
        raise Invalid([WORDS["plan_first"]])
    b = db.business(bid) or b
    stale = _stale_draft(b, plan)
    if stale:
        raise Invalid([stale])
    try:
        items = evaluate(b, plan)
    except TemporaryInvalid as e:
        if plan["status"] in DRAFT and not accept:
            _gate_waits(plan, "; ".join(e.errors), count=by == "the app")
        raise
    old = dict((plan_by_id(plan["id"]) or plan).get("gate") or {})
    if accept:
        old["accepted"] = sorted({*(old.get("accepted") or []), accept[0]})
        old["accepted_by"] = {**(old.get("accepted_by") or {}), str(accept[0]): accept[1]}
    acc = [n for n in (old.get("accepted") or []) if any(it["n"] == n and it["verdict"] in ("FAIL", "UNVERIFIED") and
                                                          it["level"] != "must" for it in items)]
    res, failing = result_of(items, acc, auto_on=bool(b.get("autopilot_exit")))
    fp = plan_fp(b, plan)
    now = time.time()
    if res == "fail" and plan["status"] in ("ready", "running") and \
            [n for n in failing if n in CHECKLIST_ITEMS] == [2]:
        it2 = next((it for it in items if it["n"] == 2), {})
        live = not (((plan.get("plan") or {}).get("reference") or {}).get("tables"))
        _meta(plan, data_check={"at": now, "ok": False, "words": it2.get("evidence") or "",
                                **({"live": True} if live else {})})
        _data_at.pop(plan["id"], None)
        res = "checklist"
    elif any(it["n"] == 2 and it["verdict"] == "PASS" for it in items) and \
            isinstance((plan.get("meta") or {}).get("data_check"), dict):
        _meta(plan, data_check=None)
        _data_at.pop(plan["id"], None)
    acc_by = {str(n): w for n, w in (old.get("accepted_by") or {}).items() if int(n) in acc}
    gate = {"at": now, "items": items, "result": res, "failing": failing, "accepted": acc, "accepted_by": acc_by,
            "fingerprint": fp, "by": by}
    db.update("exit_plans", "id", plan["id"], {"gate": db.jdump(gate), "updated_at": now})
    db.insert("exit_gate_checks", {"business_id": bid, "plan_id": plan["id"], "at": now, "items": db.jdump(items),
                                   "result": res, "failing": db.jdump(failing), "fingerprint": fp,
                                   "accepted_items": db.jdump(acc),
                                   **({"accepted_at": now, "accepted_by": accept[1]} if accept else {})})
    if accept:
        events.emit("supervisor", f"exit gate item {accept[0]} “{ITEM[accept[0]]['title']}” accepted by {accept[1]}",
                    business_id=bid)
    plan = plan_by_id(plan["id"])
    if (plan.get("meta") or {}).get("gate_wait"):
        _meta(plan, gate_wait=None)
        plan = plan_by_id(plan["id"])
    if res in ("pass", "checklist") and _svc(plan).get("blocked"):
        _set_svc(plan, blocked="")
    if res in ("pass", "checklist") and plan["status"] in DRAFT + ("gated",):
        prev = active_plan(bid)
        _move(plan, "ready", f"its gate: {res}")
        _meta(plan, ready_once=True)
        if prev and prev["id"] != plan["id"]:
            _inherit(b, prev, plan)
            _move(prev, "retired", f"replaced by plan #{plan['seq']}")
    elif res == "fail" and plan["status"] in ("building", "failed"):
        if plan["status"] == "failed":
            _judged_again(b, plan)
        _move(plan, "gated", "its gate fails: items " + ", ".join(map(str, failing)))
    elif res == "fail" and plan["status"] in ("ready", "running"):
        _move(plan, "gated", "its gate fails now: items " + ", ".join(map(str, failing)))
    waits_pos = res == "fail" and waits_for_positions(b, plan_by_id(plan["id"]))
    if bool((plan_by_id(plan["id"]).get("meta") or {}).get("waits_positions")) != waits_pos:
        _meta(plan_by_id(plan["id"]), waits_positions=waits_pos)
    events.emit("supervisor", f"exit gate of plan #{plan['seq']}: {res}" + (f" — items {', '.join(map(str, failing))} "
                                                                           "wait" if failing else ""),
                business_id=bid)
    if res == "pass":
        put_away_moot_asks(bid)
    events.state(bid, "exit")
    return {"result": res, "failing": failing, "items": items, "plan": plan["seq"], "status": plan["status"]}


def _inherit(b: dict, prev: dict, plan: dict) -> None:
    pm = prev.get("meta") or {}
    pulse = _pulse_minutes(plan)
    if pm.get("cadence_by") and caller.is_member(str(pm["cadence_by"])) and prev.get("cadence_s") and \
            (not cadence_ok(prev["cadence_s"]) or (pulse and prev["cadence_s"] > pulse * 60.0 + 1e-9)):
        said = WORDS["cadence_not_kept"].format(
            every=every_words(prev["cadence_s"]), seq=prev["seq"], new=plan["seq"],
            robot=every_words(plan.get("cadence_s") or CADENCE_DEFAULT_S),
            why=WORDS["plan_cadence_pulse"].format(pm=f"{pulse:g}") if pulse else WORDS["plan_cadence"])
        events.emit("supervisor", said, business_id=b["id"])
        db.notify(b["id"], "info", said)
    elif pm.get("cadence_by") and caller.is_member(str(pm["cadence_by"])) and prev.get("cadence_s"):
        db.update("exit_plans", "id", plan["id"], {"cadence_s": prev["cadence_s"], "verify_s": prev.get("verify_s"),
                                                   "updated_at": time.time()})
        plan["cadence_s"], plan["verify_s"] = prev["cadence_s"], prev.get("verify_s")
        _meta(plan, cadence_by=pm["cadence_by"], cadence_at=pm.get("cadence_at"))
        events.emit("supervisor", WORDS["cadence_kept"].format(every=every_words(prev["cadence_s"]), seq=prev["seq"]),
                    business_id=b["id"])
    if prev["status"] == "paused":
        _move(plan, "paused", WORDS["kept_paused"].format(seq=prev["seq"]))
    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE business_id=? AND list='question' AND "
         "status='open' AND ref=?", (time.time(), b["id"], f"exit-plan:{prev['id']}"))


def accept_item(b: dict, n: int, who: str) -> dict:
    """The member accepts a failing item that is not a must (the Execute tab's Accept): automatic execution may run although it fails."""
    H = WORDS["http"]
    if not caller.is_member(who):
        raise HTTPException(403, H["accept_member"])
    if n not in ITEM or ITEM[n]["level"] == "must":
        raise HTTPException(422, H["accept_must"])
    if ITEM[n]["level"] == "warning":
        raise HTTPException(422, H["accept_warning"].format(n=n))
    plan = draft_plan(b["id"]) or active_plan(b["id"])
    if not plan or not plan.get("gate"):
        raise HTTPException(409, H["accept_none"])
    stale = _stale_draft(b, plan)
    if stale:
        raise HTTPException(409, stale)
    it = next((x for x in gate_of(b, plan)["items"] if x["n"] == n and x["verdict"] in ("FAIL", "UNVERIFIED")), None)
    if not it:
        raise HTTPException(409, H["accept_not_failing"].format(n=n))
    if it["level"] == "must":
        raise HTTPException(422, H["accept_verify" if n == 11 else "accept_discovery" if n == 3 else "accept_must"])
    return run_gate(b, plan_by_id(plan["id"]), by=who, accept=(n, who))



LIVE_SETTINGS = ("max_age_min", "missing_reference", "policy_revision")


def _pol_fp_live(ex: dict | None) -> str:
    if not isinstance(ex, dict) or not ex:
        return ""
    pol = ex.get("policy")
    if isinstance(pol, dict):
        s = pol.get("settings") if isinstance(pol.get("settings"), dict) else {}
        pol = {**pol, "settings": {k: v for k, v in s.items() if k not in LIVE_SETTINGS}}
    return _sha(json.dumps({"route": ex.get("route"), "params": ex.get("params") or {}, "policy": pol},
                           sort_keys=True, default=str))[:16]


def _live_only(plan: dict, ex: dict | None) -> bool:
    """The exit the plan was built for (its own policy snapshot — the one it was built or re-keyed for) and `ex` differ only in LIVE_SETTINGS."""
    try:
        snap = plan.get("policy")
        return bool(isinstance(snap, dict) and snap and ex) and _pol_fp_live(snap) == _pol_fp_live(ex)
    except Exception:
        return False


def _is_stale(b: dict, plan: dict, ex: Any = False) -> str:
    ex = _instrument(b) if ex is False else ex
    if not ex:
        return "no instrument is recorded now"
    pfp = (plan.get("meta") or {}).get("pol_fp") or _pol_fp(plan.get("policy"))
    if plan.get("instrument_seq") != ex.get("version"):
        if pfp and (pfp == _pol_fp(ex) or _live_only(plan, ex)):
            _rekey(b, plan, ex)
            return ""
        return f"instrument version {plan.get('instrument_seq')} → {ex.get('version')}"
    if pfp and pfp != _pol_fp(ex) and not _live_only(plan, ex):
        return "its exit policy changed"
    return ""


def follow_live(b: dict) -> int:
    n = 0
    try:
        ex = _instrument(b)
        for plan in (active_plan(b["id"]), draft_plan(b["id"])):
            if plan and ex and plan.get("instrument_seq") != ex.get("version") and not _is_stale(b, plan, ex):
                n += 1
        if n:
            events.state(b["id"], "exit")
    except Exception:
        pass
    return n


def _rekey(b: dict, plan: dict, ex: dict) -> None:
    old = plan.get("instrument_seq")
    db.update("exit_plans", "id", plan["id"], {"instrument_seq": ex.get("version"), "policy": db.jdump(ex),
                                               "updated_at": time.time()})
    plan["instrument_seq"], plan["policy"] = ex.get("version"), ex
    db.journal_record("exit", plan["id"], plan.get("status"), plan.get("status"), business_id=b["id"],
                      why=WORDS["rekeyed"].format(old=old, new=ex.get("version")),
                      refs={"seq": plan.get("seq"), "instrument_seq": ex.get("version")})
    if not ex.get("policy"):
        _reworded(b, old, ex.get("version"))


def _stale_draft(b: dict, plan: dict | None) -> str:
    if not plan or plan.get("status") not in DRAFT:
        return ""
    ex = _instrument(b)
    why = _is_stale(b, plan, ex)
    if not why:
        return ""
    _move(plan, "retired", f"built for another instrument version: {why}")
    return WORDS["draft_stale"].format(seq=plan["seq"], built=plan.get("instrument_seq") or "—",
                                       now=(ex or {}).get("version") or "—")


def _rebuild_blocker(b: dict, ex: Any = False) -> str:
    ex = _instrument(b) if ex is False else ex
    if not ex:
        return "none"
    if ex.get("binding_status") == "draft" or _trigger_gap(ex):
        return "bind"
    bb = db.business(b["id"]) or b
    meta = (bb.get("meta") or {}).get("exit_build") or {}
    if meta.get("seq") == ex.get("version") and int(meta.get("attempts") or 0) >= BUILD_ATTEMPTS:
        return "spent"
    if (bb.get("stage") not in BUILD_STAGES and not open_positions_count(b["id"])) or \
            bb.get("status") in ("paused", "archived", "budget", "resources", "limited") or not flag_data_on(bb):
        return "button"
    return "robot"


def _stale_notice(b: dict, why: str, *, waits: bool = False) -> str:
    ex = _instrument(b)
    how = _rebuild_blocker(b, ex)
    bb = db.business(b["id"]) or b
    stopped = waits or bb.get("status") in ("budget", "resources", "archived")
    return WORDS["notice_stale"].format(why=why, then=WORDS["stale_then"][how].format(n=(ex or {}).get("version")),
                                        meanwhile="" if stopped else WORDS["stale_meanwhile"])


def mode_of(b: dict, plan: dict | None) -> tuple[str | None, list[str]]:
    """(auto | checklist | None — the plan may not run, the notices)."""
    if not plan or plan["status"] not in ("ready", "running", "stale", "held", "paused"):
        return None, []
    notes: list[str] = []
    g = gate_of(b, plan)
    from . import instrument
    if plan["status"] == "stale" and not _is_stale(b, plan):
        _unstale(b, plan)
        g = gate_of(b, plan)
    br = instrument.brief_of(db.business(b["id"]) or b) or {}
    moved = "" if br.get("seq") == plan.get("instrument_seq") else \
        (_is_stale(b, plan) if br.get("seq") is not None else "no instrument is recorded now")
    if plan["status"] == "stale" or moved:
        if not (plan.get("meta") or {}).get("ready_once"):
            return None, []
        why = (plan.get("meta") or {}).get("stale_why") or moved
        if g["stale"]:
            return None, [WORDS["notice_stale_script"].format(why=why)]
        dw = data_wait(plan)
        return "checklist", [_stale_notice(b, why, waits=bool(dw)),
                             *([WORDS[_data_notice(plan, dw)].format(why=dw.get("words") or "")] if dw else [])]
    if g["stale"]:
        return None, [WORDS["notice_script_changed"]]
    if g["result"] == "fail" or g["result"] == "none":
        return None, []
    bb = db.business(b["id"]) or b
    if bb.get("autopilot_exit") and g["result"] == "pass":
        return "auto", notes
    dc = (plan.get("meta") or {}).get("data_check")
    if isinstance(dc, dict) and dc.get("ok") is False:
        notes.append(WORDS[_data_notice(plan, dc)].format(why=dc.get("words") or ""))
    if bb.get("autopilot_exit") and g["result"] == "checklist" and g["failing"] == [2] and data_wait(plan):
        return "auto", notes
    if (bb.get("autopilot_exit") or g["result"] == "checklist") and \
            not (data_wait(plan) and set(g["failing"]) <= {2}):
        notes.append(WORDS["notice_checklist"].format(wait=items_words(g["failing"]) or "—"))
    return "checklist", notes



def state(b: dict, plan: dict, mode: str, *, cycle: int = 0, dry: bool = False) -> dict:
    pos = open_positions(b)
    sample = False
    if not pos and dry:
        pos, sample = sample_positions(b), True
    pids = [p["id"] for p in pos]
    evs = _last_events(b["id"], pids)
    px = _prices(b["id"], pids)
    dec = _latest(b["id"], pids, DECISION_SQL)
    fills = _fills(b["id"], [p for p in pos if not p.get("sample")])
    memo = (plan.get("meta") or {}).get("memo") or {}
    lim = limits(plan, _instrument(b))
    now = time.time()
    for p in pos:
        f = fills.get(p["id"]) or {"filled": 0.0, "unbooked": 0.0, "committed": 0.0}
        p["events"] = evs.get(p["id"], [])
        p["price"] = (px.get(p["id"]) or {}).get("seen")
        p["listed_price"] = (px.get(p["id"]) or {}).get("listed")
        p["last_decision"] = dec.get(p["id"])
        p["filled_qty"] = f["filled"]
        p["available_qty"] = max(0.0, (p.get("qty") or 0.0) - f["unbooked"] - f.get("committed", 0.0)) \
            if p.get("qty") is not None else None
        p["memo"] = memo.get(p["id"]) or {}
        if lim.get("target_fraction"):
            p["target_level"] = _target_level(p, lim)
        if lim.get("clear_pct"):
            p["clear_at"] = _clear_at(plan, p, lim)
    content = None
    if (plan.get("plan") or {}).get("content"):
        from . import exit_content
        content = exit_content.Look(b, plan, pos, "dry" if dry else mode, {pid: x["seen"] for pid, x in px.items()})
        content.put(pos)
    ex = plan.get("policy") or {}
    vs = float(plan.get("verify_s") or VERIFY_DEFAULT_MIN_S)
    lag = _settle_lag(b)
    due = bool(pids) and not dry and bool(db.q1(
        f"SELECT 1 FROM exit_prices e WHERE e.business_id=? AND e.mode='auto' AND e.position_id IN "
        f"({','.join('?' * len(pids))}) AND e.kind IN ('list','reprice','order','accept','cancel','closeout') AND "
        "(e.status='unknown' OR (e.status='failed' AND json_extract(e.data,'$.settled') IS NULL)) AND e.ts>? AND NOT "
        "EXISTS (SELECT 1 FROM exit_prices v WHERE v.business_id=e.business_id AND v.position_id=e.position_id AND "
        "v.kind='verify' AND v.id>e.id AND (e.status!='unknown' OR e.kind NOT IN ('accept','closeout','order') OR "
        "v.ts>=e.ts+? OR e.ts+?>?)) LIMIT 1", (b["id"], *pids, now - 2 * vs - lag, lag, lag, now)))
    rc = {} if dry else _recheck(plan, _awaiting(b["id"], now, lag, pids), now)
    closed = [] if dry else recently_closed(b, plan, now)
    cpx = _prices(b["id"], [c["id"] for c in closed]) if closed else {}
    for c in closed:
        c.update(price=(cpx.get(c["id"]) or {}).get("seen"), listed_price=(cpx.get(c["id"]) or {}).get("listed"))
    return {"business": {"id": b["id"], "name": b["name"], "market_id": b["market_id"], "folder": b["folder"]},
            "now": now, "cycle": cycle, "mode": "dry" if dry else mode, "sample": sample, "verify_due": due, **rc,
            "closed_positions": [{k: c[k] for k in ("id", "key", "title", "status", "qty", "price", "listed_price",
                                                    "closed")} for c in closed],
            "plan": plan.get("plan") or {}, "plan_id": plan["id"], "plan_seq": plan["seq"],
            "policy": ex, "settings": _settings(plan), "policy_revision": lim["revision"],
            "limits": {k: lim[k] for k in STATE_LIMITS},
            "cadence_s": plan.get("cadence_s") or CADENCE_DEFAULT_S, "verify_s": plan.get("verify_s"),
            "positions": pos, "data": {"folder": b["folder"],
                                       "tables": [t.get("path") for t in ((plan.get("plan") or {}).get("reference")
                                                                          or {}).get("tables") or []]},
            "script": plan.get("script") or SCRIPT_FILE, "kit_version": 2,
            **({"content": content.head()} if content else {}),
            **({"decisions_max": DECISIONS_MAX} if content or len(pos) > 500 else {})}


def sample_positions(b: dict, n: int = 10) -> list[dict]:
    """Positions to try the repricer on before any is open: the lines of the newest placed or proposed portfolio."""
    t = db.q1("SELECT id, lines, committed_at, created_at, menu_id, status, meta FROM trades WHERE business_id=? AND "
              "lines IS NOT NULL ORDER BY (committed_at IS NULL), id DESC LIMIT 1", (b["id"],))
    if not t:
        return []
    ex = _instrument(b) or {}
    h = _num(ex.get("h_days")) or _num((ex.get("params") or {}).get("H_days"))
    now = time.time()
    lines = [ln for ln in (db.jload(t["lines"], []) or []) if isinstance(ln, dict)]
    from . import placing
    try:
        rows, _s = placing.order_rows({**t, "lines": lines, "meta": db.jload(t.get("meta"), {}) or {}})
    except Exception:
        rows = [{"key": ln.get("key"), "qty": ln.get("qty"), "expected_profit": ln.get("expected_profit")}
                for ln in lines]
    by_key = {str(ln.get("key")): ln for ln in lines if ln.get("key")}
    out = []
    for i, r in enumerate(rows[:n]):
        ln = by_key.get(str(r.get("key"))) or {}
        if not r.get("key") or not ln:
            continue
        q = _num(r.get("qty")) or 1.0
        out.append({"id": f"sample:{t['id']}:{i}", "key": ln["key"], "title": str(ln.get("title") or ln["key"])[:200],
                    "status": "open", "qty": q, "original_qty": q,
                    "cost_basis": (_num(ln.get("unit_cost")) or 0) * q, "unit_cost": _num(ln.get("unit_cost")),
                    "opened_at": now, "h_deadline": now + h * 86400 if h else None, "settles_at": None,
                    "trade_id": t["id"], "menu_id": t.get("menu_id"), "predicted_profit": _num(r.get("expected_profit")),
                    "predicted_unit_price": _num(ln.get("unit_price")), "market_ref": "", "url": ln.get("url") or "",
                    "pnl_so_far": None, "detail": {}, "sample": True})
    return out



def _tol(plan: dict) -> float:
    v = _num((plan.get("plan") or {}).get("task_tolerance_pct"))
    return TASK_TOLERANCE_PCT if v is None else v


def _moved(a: float | None, b_: float | None, tol_pct: float) -> bool:
    if a is None or b_ is None:
        return (a is None) != (b_ is None)
    return abs(a - b_) > max(abs(b_) * tol_pct / 100.0, 1e-9)


def _ago(s: float) -> str:
    return every_words(round(s)) if s >= 1 else "0 s"


def check_decisions(b: dict, plan: dict, decisions: Any, positions: list[dict],
                    content: Any = None) -> tuple[list[dict], list[dict]]:
    by_id = {p["id"]: p for p in positions}
    lim = limits(plan, _instrument(b))
    ok, bad, seen, revised = [], [], set(), set()
    now = time.time()
    if not isinstance(decisions, list):
        return [], [{"decision": decisions, "errors": [WORDS["d_object"].format(i=0)]}]
    ids = [str(d.get("position")) for d in decisions[:DECISIONS_MAX]
           if isinstance(d, dict) and str(d.get("position")) in by_id]
    real = [by_id[i] for i in dict.fromkeys(ids) if not by_id[i].get("sample")]
    px = _prices(b["id"], [p["id"] for p in real])
    fills = _fills(b["id"], real)
    tol = _tol(plan)
    cad = plan.get("cadence_s") or 0
    half = max(lim["tick"] or 0.01, 1e-9) * 0.5
    cuts: dict[str, dict] | None = None
    tranches: dict[str, dict] | None = None
    inflight = _latest(b["id"], [x["id"] for x in real], DECISION_SQL) \
        if any((fills.get(x["id"]) or {}).get("committed") for x in real) else {}
    opening: dict[str, dict] | None = None
    fixed_open: dict[str, float] | None = None
    lastset: dict[str, dict] | None = None
    for i, d in enumerate(decisions[:DECISIONS_MAX]):
        errs: list[str] = []
        if not isinstance(d, dict):
            bad.append({"decision": d, "errors": [WORDS["d_object"].format(i=i)]})
            continue
        pid = str(d.get("position") or "")
        act = d.get("action")
        p = by_id.get(pid)
        if act not in ACTIONS:
            errs.append(WORDS["d_action"].format(i=i))
        if str(d.get("side") or "sell").lower() not in ("sell", ""):
            errs.append(WORDS["d_sell_only"].format(i=i))
        if not p:
            errs.append(WORDS["d_position"].format(i=i, pid=pid))
        elif pid in (revised if act == "revise" else seen):
            errs.append(WORDS["d_twice"].format(i=i, pid=pid))
        reason = d.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 500):
            errs.append(WORDS["d_reason"].format(i=i))
        if act == "hold" and not (isinstance(reason, str) and reason.strip()):
            errs.append(WORDS["d_reason"].format(i=i))
        if act == "revise":
            from . import exit_content
            errs += exit_content.refusal(b, plan, positions, content, i, d) if p else []
            if errs:
                bad.append({"decision": d, "errors": errs})
                continue
            revised.add(pid)
            ok.append({"position": pid, "action": act, "price": None, "qty": None, "qty_given": False,
                       "reason": (reason or "").strip()[:500], "reference": None,
                       "venue": str(d.get("venue") or (plan.get("plan") or {}).get("venue") or "")[:120],
                       "key": p.get("key") or "", "data": d.get("data") if isinstance(d.get("data"), dict) else {},
                       "own": {k: v for k, v in d.items() if k not in DECISION_FIELDS}})
            continue
        price = _num(d.get("price"))
        if act in PRICED:
            if price is None or price <= 0:
                errs.append(WORDS["d_price"].format(i=i, action=act))
            else:
                price = _tick(price, lim["tick"])
        qty = _num(d.get("qty"))
        pq = (p or {}).get("qty")
        unbooked = ((fills.get(pid) or {}).get("unbooked") or 0.0) + ((fills.get(pid) or {}).get("committed") or 0.0)
        mine = inflight.get(pid)
        if mine and mine.get("status") in ("sent", "unknown") and mine["kind"] in SELLS and act == mine["kind"] and \
                price is not None and _same_target({"action": act, "price": price, "qty": qty,
                                                    "qty_given": qty is not None,
                                                    "data": d.get("data") if isinstance(d.get("data"), dict) else {}},
                                                   mine, tol):
            unbooked = max(0.0, unbooked - (_num(mine.get("qty")) or 0.0))
        avail = max(0.0, pq - unbooked) if pq is not None else None
        most = _tranche_most(p, lim) if p and act in TRANCHE_ACTIONS else None
        if act in PRICED or act == "cancel":
            given = qty is not None
            if qty is None:
                qty = avail if most is None or avail is None else min(avail, most)
                room = _tranche_room(b["id"], pid, p, lim, now) if most is not None and act in ("order", "accept") \
                    else None
                if room is not None and qty is not None and 1e-9 < room["left"] < qty:
                    qty = room["left"]
                if most is not None and qty is not None and (q_ := _on_step(qty, lim)):
                    qty = q_
            if qty is not None and (act != "cancel" or given) and \
                    (qty <= 0 or (avail is not None and qty > avail + 1e-9)):
                errs.append(WORDS["d_qty_filled"].format(i=i, qty=_plain(avail), filled=_plain(unbooked),
                                                         held=_plain(pq)) if unbooked else
                            WORDS["d_qty"].format(i=i, qty=_plain(pq)))
            if most is not None and qty is not None and qty > most + 1e-9:
                errs.append(WORDS["d_tranche"].format(i=i, qty=_plain(qty), pct=_plain(lim["tranche_pct"]),
                                                      most=_plain(round(most, 6))))
        if p and price is not None and act in PRICED:
            hd = _h_deadline(plan, p)
            at_h = act == "closeout" and hd is not None and now >= hd - cad
            residual_only = lim["terminal"] == "residual_only"
            salvage = at_h and residual_only and lim["residual"] == "net_salvage" and lim["salvage"] is not None \
                and price >= lim["salvage"] - half
            free = (at_h and not residual_only) or salvage
            before_h = hd is None or now < hd - cad
            rsv = lim["accept_reserve"] if act == "accept" else lim["reserve"]
            below = [(k, v) for k, v in (("floor", lim["floor"]), ("reserve", rsv), ("limit", lim["limit"]))
                     if v is not None and price < v - 1e-9]
            if below and not free:
                if at_h and residual_only:
                    errs.append(WORDS["d_residual"].format(i=i, residual=lim["residual"] or "—", salvage=(
                        WORDS["d_residual_salvage"].format(salvage=money(lim["salvage"]))
                        if lim["residual"] == "net_salvage" and lim["salvage"] is not None else "")))
                else:
                    for k, v in below:
                        errs.append(WORDS[f"d_{k}"].format(i=i, price=_plain(price), **{k: _plain(v)}))
            if lim["cap"] is not None and price > lim["cap"] + 1e-9:
                errs.append(WORDS["d_cap"].format(i=i, price=_plain(price), cap=_plain(lim["cap"])))
            if lim.get("target_fraction") and act in SALE_ACTIONS and before_h:
                level = _target_level(p, lim)
                if level is not None and price < level - 1e-9:
                    errs.append(WORDS["d_target"].format(i=i, price=_plain(price), level=_plain(level),
                                                         entry=_plain(_entry(p)), tf=_plain(lim["target_fraction"])))
            op0 = _num(p.get("opened_at"))
            if op0 is not None and act in SALE_ACTIONS and (lim.get("window_start_min") or lim.get("window_end_min")):
                ws, we = lim.get("window_start_min"), lim.get("window_end_min")
                if ws and now < op0 + ws * 60.0 - 60.0:
                    errs.append(WORDS["d_window_open"].format(i=i, action=act, at=time.strftime(
                        "%Y-%m-%d %H:%M UTC", time.gmtime(op0 + ws * 60.0))))
                elif we and now > op0 + we * 60.0 + 60.0:
                    errs.append(WORDS["d_window_closed"].format(i=i, action=act, at=time.strftime(
                        "%Y-%m-%d %H:%M UTC", time.gmtime(op0 + we * 60.0))))
            if lim.get("handoff_min") and op0 is not None and before_h and act in SALE_ACTIONS:
                ch = str(((d.get("data") if isinstance(d.get("data"), dict) else {}) or {}).get("channel") or "")
                leg = ch.lower() if ch.lower() in ("retail", "dealer") else ("dealer" if act == "accept" else "retail")
                sw = op0 + lim["handoff_min"] * 60.0
                at_ = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(sw))
                if leg == "dealer" and now < sw - 60.0:
                    errs.append(WORDS["d_handoff_early"].format(i=i, at=at_))
                elif leg == "retail" and now > sw + 60.0:
                    errs.append(WORDS["d_handoff_closed"].format(i=i, action=act, at=at_))
            if lim.get("whole_block") and act in SALE_ACTIONS + ("closeout",) and qty is not None and \
                    avail is not None and (qty < avail - 1e-9 or (lim.get("block_min") and
                                                                   qty < lim["block_min"] - 1e-9)):
                errs.append(WORDS["d_whole_block"].format(i=i, qty=_plain(qty), block=_plain(avail)))
            if lim.get("max_listings") and act == "list" and before_h and (px.get(pid) or {}).get("seen") is None:
                runs = _auction_runs(b["id"], pid)
                if runs >= lim["max_listings"]:
                    errs.append(WORDS["d_relists"].format(i=i, n=lim["max_listings"], runs=runs,
                                                          m=lim["max_listings"] - 1))
            op = _num(p.get("opened_at"))
            h_len = (hd - op) if hd is not None and op is not None else None
            win = max(cad, min(86400.0, 0.05 * h_len)) if h_len and h_len > 0 else max(86400.0, cad)
            if act == "closeout" and hd is not None and now < hd - win:
                errs.append(WORDS["d_closeout"].format(i=i, at=time.strftime("%Y-%m-%d %H:%M UTC",
                                                                              time.gmtime(hd))))
            at_horizon = lim["execution"] == "at_horizon" or (not lim["execution"] and lim["close_rule"] == "at_h")
            if at_horizon and act in SALE_ACTIONS and hd is not None and now < hd - win:
                errs.append(WORDS["d_at_h"].format(i=i, action=act, at=time.strftime("%Y-%m-%d %H:%M UTC",
                                                                                      time.gmtime(hd))))
            if lim["execution"] == "scheduled" and lim["tranche_min"] and act in ("order", "accept"):
                gap = lim["tranche_min"] * 60.0
                if lim.get("tranche_offset") and op0 is not None and now < op0 + gap - min(60.0, gap * 0.02):
                    errs.append(WORDS["d_tranche_first"].format(i=i, every=every_words(gap), at=time.strftime(
                        "%Y-%m-%d %H:%M UTC", time.gmtime(op0 + gap))))
                if tranches is None:
                    tranches = inflight or _latest(b["id"], [x["id"] for x in real], DECISION_SQL)
                last = tranches.get(pid)
                again = bool(last) and last["kind"] == act and \
                    last.get("status") in ("sent", "unknown", "confirmed") and \
                    _same_target(_as_resting(b["id"], {"action": act, "price": price, "qty": qty, "position": pid,
                                                       "qty_given": d.get("qty") is not None,
                                                       "data": d.get("data") if isinstance(d.get("data"), dict)
                                                       else {}}, last, tol), last, tol)
                if not again:
                    room = _tranche_room(b["id"], pid, p, lim, now)
                    if room is not None and (qty or 0.0) > room["left"] + 1e-9:
                        errs.append(WORDS["d_tranche_gap"].format(i=i, used=_plain(room["used"]),
                                                                  every=every_words(gap), most=_plain(room["most"]),
                                                                  left=_plain(room["left"])))
            if lim["update"] == "fixed_ask" and act in PRICE_KINDS:
                if lim.get("asking_price") and before_h:
                    if abs(price - lim["asking_price"]) > half:
                        errs.append(WORDS["d_asking"].format(i=i, price=_plain(price),
                                                             ask=_plain(lim["asking_price"])))
                else:
                    if fixed_open is None:
                        fixed_open = _fixed_open(b["id"], plan, [x["id"] for x in real])
                    o = fixed_open.get(pid)
                    if o is not None and abs(price - o) > half:
                        errs.append(WORDS["d_fixed"].format(i=i, ask=_plain(o)))
            pxp = px.get(pid) or {}
            cur, cur_at = pxp.get("listed"), pxp.get("listed_at")
            if cur is None and act in PRICE_KINDS:
                if lastset is None:
                    lastset = _latest(b["id"], [x["id"] for x in real], OPENING_SQL)
                ls = lastset.get(pid)
                cur, cur_at = (_num(ls["price"]), ls["ts"]) if ls else (pxp.get("seen"), None)
            if lim.get("min_hold_min") and act in PRICE_KINDS and cur and abs(price - cur) > half and before_h:
                set_at = _set_at(b["id"], pid, cur, half) or cur_at
                if set_at is not None and now - float(set_at) < lim["min_hold_min"] * 60.0 - 60.0:
                    errs.append(WORDS["d_min_hold"].format(i=i, cur=_plain(cur), ago=_ago(now - float(set_at)),
                                                           hold=every_words(lim["min_hold_min"] * 60.0)))
            if lim.get("clear_pct") and act in SALE_ACTIONS and before_h:
                if opening is None:
                    opening = _latest(b["id"], [x["id"] for x in real], OPENING_SQL, first=True)
                o = _num((opening.get(pid) or {}).get("price"))
                ca = _clear_at(plan, p, lim)
                if o and price < o - half and (ca is None or now < ca - 60.0):
                    lead = lim.get("clear_lead_min") or 0.0
                    errs.append(WORDS["d_clear_early"].format(
                        i=i, price=_plain(price), opening=_plain(o),
                        at=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ca)) if ca is not None else "—",
                        when=WORDS["clear_when"]["lead" if lead else "h"].format(lead=every_words(lead * 60.0))))
                elif o and price < o * (1 - lim["clear_pct"] / 100.0) - half:
                    errs.append(WORDS["d_clearance"].format(i=i, price=_plain(price), opening=_plain(o),
                                                            pct=_plain(lim["clear_pct"]),
                                                            low=_plain(round(o * (1 - lim["clear_pct"] / 100.0), 6))))
            if lim.get("ladder_pct") and lim.get("route_review_min") and act in PRICE_KINDS and before_h:
                if opening is None:
                    opening = _latest(b["id"], [x["id"] for x in real], OPENING_SQL, first=True)
                o = opening.get(pid)
                if o and _num(o.get("price")):
                    k = int(max(0.0, now - float(o["ts"])) // (lim["route_review_min"] * 60.0))
                    low = max(0.0, _num(o["price"]) * (1 - lim["ladder_pct"] / 100.0 * k))
                    if price < low - half:
                        errs.append(WORDS["d_ladder"].format(i=i, price=_plain(price), pct=_plain(lim["ladder_pct"]),
                                                             opening=_plain(_num(o["price"])), k=k,
                                                             low=_plain(round(low, 6))))
            if act in PRICE_KINDS and cur and price < cur - half:
                pct = (cur - price) / cur * 100.0
                ref = _num(d.get("reference"))
                tk = lim["tick"] or 0.01
                pulse = lim["update"] == "pulse_and_pace" and ref is not None and lim["pulse_below_pct"] is not None \
                    and price >= ref * (1 - lim["pulse_below_pct"] / 100.0) - tk
                restore = lim["update"] == "pulse_and_pace" and ref is not None and \
                    price >= ref * (1 + (lim.get("restore_above_pct") or 0.0) / 100.0) - tk - 1e-9

                def low_of(m: float) -> float:
                    lo_ = math.floor(cur * (1 - m / 100.0) / tk + 1e-6) * tk
                    return round(min(lo_, cur - tk), 10)
                if lim["update"] in STEP_UPDATES and lim["max_step_pct"] and not pulse and not restore and \
                        price < low_of(lim["max_step_pct"]) - 1e-9:
                    errs.append(WORDS["d_step"].format(i=i, pct=round(pct, 2), max=_plain(lim["max_step_pct"])))
                if lim["update"] == "zero_order_markdown" and lim["zero_cut_pct"] is not None and \
                        price < low_of(lim["zero_cut_pct"]) - 1e-9:
                    errs.append(WORDS["d_zero_cut"].format(i=i, pct=round(pct, 2), max=_plain(lim["zero_cut_pct"])))
                gap_min = lim["review_min"] if lim["update"] in REVIEWED_UPDATES else None
                if gap_min and lim["update"] == "pulse_and_pace" and lim["cycle_minutes"]:
                    gap_min = min(gap_min, lim["cycle_minutes"])
                route_gap = bool(lim.get("route_review_min") and (not gap_min or lim["route_review_min"] > gap_min))
                if route_gap:
                    gap_min = lim["route_review_min"]
                if restore:
                    gap_min = None
                if gap_min or lim["update"] == "zero_order_markdown":
                    if cuts is None:
                        cuts = _latest(b["id"], [x["id"] for x in real], CUT_SQL + (
                            " AND NOT (x.reference IS NOT NULL AND x.price >= x.reference - 1e-9)"
                            if lim["update"] == "pulse_and_pace" else ""))
                    last = cuts.get(pid)
                    since = now - float(last["ts"]) if last else None
                    gap = (gap_min or 0) * 60.0
                    slack = min(60.0, gap * 0.02)
                    if pulse and not route_gap and lim.get("pulse_minutes"):
                        slack = max(slack, min(gap, lim["pulse_minutes"] * 60.0))
                    if gap and since is not None and since < gap - slack:
                        errs.append(WORDS["d_review_route" if route_gap else "d_review"].format(
                            i=i, ago=_ago(since), review=every_words(gap)))
                    if lim["update"] == "zero_order_markdown":
                        start = max(float((last or {}).get("ts") or 0.0),
                                    float(_set_at(b["id"], pid, cur, half) or cur_at or 0.0), now - gap if gap else 0.0)
                        f = db.q1("SELECT ts FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' "
                                  "AND status='confirmed' AND mode!='dry' AND ts>? ORDER BY id DESC LIMIT 1",
                                  (b["id"], pid, start))
                        qd = _num((p.get("detail") or {}).get("qty_down_at"))
                        when = max(float(f["ts"]) if f else 0.0, qd if qd is not None and qd > start else 0.0)
                        if when:
                            errs.append(WORDS["d_zero_order"].format(i=i, ago=_ago(now - when)))
        if errs:
            bad.append({"decision": d, "errors": errs})
            continue
        seen.add(pid)
        ok.append({"position": pid, "action": act, "price": price, "qty": qty, "qty_given": d.get("qty") is not None,
                   "reason": (reason or "").strip()[:500], "reference": _num(d.get("reference")),
                   "venue": str(d.get("venue") or (plan.get("plan") or {}).get("venue") or "")[:120],
                   "key": (p or {}).get("key") or "", "data": d.get("data") if isinstance(d.get("data"), dict) else {},
                   "own": {k: v for k, v in d.items() if k not in DECISION_FIELDS}})
    if len(decisions) > DECISIONS_MAX:
        bad.append({"decision": None, "errors": [_over("d_over", decisions)]})
    return ok, bad


def _over(key: str, rows: list) -> str:
    """The words for what one look brought over DECISIONS_MAX: how many, and the first positions left out."""
    left = rows[DECISIONS_MAX:]
    return WORDS[key].format(n=len(left), most=DECISIONS_MAX,
                             ids=", ".join(str(d.get("position"))[:80] for d in left[:5] if isinstance(d, dict)))


def _same_target(d: dict, last: dict | None, tol: float) -> bool:
    ask = ("list", "reprice")
    if not last or not (last["kind"] == d["action"] or {last["kind"], d["action"]} <= set(ask)) or \
            _moved(d["price"], _num(last.get("price")), tol):
        return False
    if d["action"] in SELLS:
        lq = _num(last.get("qty"))
        sized = d.get("qty_given") or (d["action"] in SALE_KINDS and last.get("status") in ("confirmed", "mismatch"))
        if sized and lq is not None and d.get("qty") is not None and abs(d["qty"] - lq) > 1e-9:
            return False
        q = (d.get("data") or {}).get("quote")
        ldata = last.get("data") if isinstance(last.get("data"), dict) else (db.jload(last.get("data"), {}) or {})
        if (q or ldata.get("quote")) and str(q or "") != str(ldata.get("quote") or ""):
            return False
    return True


def _act_keys(r: dict) -> list[str]:
    """What a venue act is known by: its idempotency key (data.idem, else its id), its venue reference, its event."""
    data = r.get("data") if isinstance(r.get("data"), dict) else (db.jload(r.get("data"), {}) or {})
    keys = [str(data.get("idem") or r["id"]), str(r["id"]), f"event:{r['id']}"]
    if data.get("venue_ref") not in (None, ""):
        keys.append(str(data["venue_ref"]))
    return list(dict.fromkeys(keys))


def _own_fill(bid: str, r: dict) -> dict | None:
    """The fill of THIS act recorded after it: under its key or its venue reference (verify()'s fills[].id or fills[].idem), or booked from it — never just any fill of the position."""
    keys = _act_keys(r)
    marks = ",".join("?" * len(keys))
    return db.q1(f"SELECT id, qty FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
                 f"status='confirmed' AND id>? AND (json_extract(data,'$.fill_id') IN ({marks}) OR "
                 f"json_extract(data,'$.idem') IN ({marks}) OR json_extract(data,'$.from_event')=?) LIMIT 1",
                 (bid, r["position_id"], r["id"], *keys, *keys, r["id"]))


def _settle_lag(b: dict) -> float:
    """How long after an unknown sale a venue check showing no fill of it says it did not happen: SALE_SETTLE_LAG_S, or the plan's own `fill_lag_s` (the venue's fill history lags more) — a day at most."""
    return _plan_lag(active_plan(b["id"]) if b.get("id") else None)


def _plan_lag(plan: dict | None) -> float:
    """_settle_lag of this plan."""
    v = _num(((plan or {}).get("plan") or {}).get("fill_lag_s"))
    return min(86400.0, max(SALE_SETTLE_LAG_S, v)) if v is not None else SALE_SETTLE_LAG_S


VENUE_KINDS_SQL = "('list','reprice','order','accept','cancel','closeout')"


def _awaiting(bid: str, now: float, lag: float, pids: list | None = None) -> list[dict]:
    if pids is not None:
        pids = [str(p) for p in dict.fromkeys(pids) if p]
        if not pids:
            return []
        where, args = f"e.position_id IN ({','.join('?' * len(pids))})", pids
    else:
        where = (f"e.position_id IN (SELECT o.id FROM positions o WHERE o.business_id=e.business_id AND o.status IN "
                 f"({','.join('?' * len(OPEN_POS))}) AND o.gone_at IS NULL)")
        args = list(OPEN_POS)
    rows = db.q(f"SELECT e.id, e.position_id, e.kind, e.status, e.ts, (SELECT MAX(v.ts) FROM exit_prices v WHERE "
                f"v.business_id=e.business_id AND v.position_id=e.position_id AND v.kind='verify' AND v.id>e.id) "
                f"checked_at FROM exit_prices e WHERE e.business_id=? AND e.mode='auto' AND {where} AND e.kind IN "
                f"{VENUE_KINDS_SQL} AND (e.status='unknown' OR (e.status='failed' AND e.kind IN ('accept','closeout',"
                f"'order') AND json_extract(e.data,'$.settled') IS NULL AND json_extract(e.data,'$.resend') IS NULL "
                f"AND e.id=(SELECT MAX(x.id) FROM exit_prices x WHERE x.business_id=e.business_id AND "
                f"x.position_id=e.position_id AND x.mode='auto' AND x.kind IN {VENUE_KINDS_SQL} AND x.status NOT IN "
                f"('planned','task','skipped')))) ORDER BY e.id", (bid, *args))
    out = []
    for r in rows:
        chk = _num(r["checked_at"])
        if r["status"] == "unknown" and r["kind"] in SELLS and chk is not None:
            if chk >= float(r["ts"]) + lag:
                continue
            due = float(r["ts"]) + lag
        elif chk is not None:
            continue
        else:
            due = now
        out.append({**r, "due_at": due})
    return out


def _unread(vf: dict) -> bool:
    return bool(vf.get("open")) and "read" in vf and not vf.get("read") and _num(vf.get("read_at")) is not None


def _recheck(plan: dict, aw: list[dict], now: float, unread: bool | None = None) -> dict:
    cad = float(plan.get("cadence_s") or CADENCE_DEFAULT_S)
    if unread is None:
        unread = _unread(((plan.get("meta") or {}).get("verify")) or {})
    return {"held": len({r["position_id"] for r in aw}),
            "recheck_at": min([r["due_at"] for r in aw] + ([now] if unread else []), default=None),
            "recheck_s": min(cad, VENUE_RECHECK_MAX_S)}


def _untied_fills(bid: str, r: dict, limit: int = 1) -> list[dict]:
    return db.q("SELECT id, qty, price, ts, data FROM exit_prices WHERE business_id=? AND position_id=? AND "
                "kind='fill' AND status='confirmed' AND id>? AND ts>=? AND json_extract(data,'$.idem') IS NULL AND "
                "json_extract(data,'$.from_event') IS NULL ORDER BY id LIMIT ?",
                (bid, r["position_id"], r["id"], float(r["ts"]) - FILL_CLOCK_SLACK_S, limit))


def _put_away_act_question(bid: str, eid: Any, why: str) -> None:
    from .codex_runner import claim
    if claim("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? AND "
             "list='question' AND status='open' AND ref=?", (WORDS["act_question_settled"].format(how=why)[:500],
                                                            time.time(), bid, f"exit-act:{eid}")):
        events.state(bid, "tasks")


def _settle_unknown(b: dict, pids: list[str]) -> int:
    if not pids:
        return 0
    n = 0
    marks = ",".join("?" * len(pids))
    rows = db.q(f"SELECT * FROM exit_prices WHERE business_id=? AND status='unknown' AND mode='auto' AND kind!='revise' "
                f"AND position_id IN ({marks})", (b["id"], *pids))
    for r in rows:
        v = db.q1("SELECT price, ts FROM exit_prices WHERE business_id=? AND position_id=? AND kind='verify' AND id>? "
                  "ORDER BY id DESC LIMIT 1", (b["id"], r["position_id"], r["id"]))
        settled_by = None
        if r["kind"] in SELLS:
            own = _own_fill(b["id"], r)
            if own:
                done, settled_by = True, own["id"]
            elif r["kind"] == "order" and v and v["price"] is not None and r["price"] is not None and \
                    not _moved(_num(v["price"]), r["price"], 0.5):
                done = True
            elif _untied_fills(b["id"], r):
                continue
            elif not v or float(v["ts"]) < float(r["ts"]) + _settle_lag(b):
                continue
            else:
                done = False
        elif not v:
            continue
        elif r["kind"] == "cancel":
            done = v["price"] is None
        else:
            done = v["price"] is not None and r["price"] is not None and not _moved(_num(v["price"]), r["price"], 0.5)
        data = db.jload(r.get("data"), {}) or {}
        data.update(settled_at=time.time(), idem=data.get("idem") or r["id"],
                    **({"settled": WORDS["unknown_settled"], **({"settled_by": settled_by} if settled_by else {})}
                       if done else {"error": WORDS["unknown_not_done"], "resend": True}))
        db.update("exit_prices", "id", r["id"], {"status": "confirmed" if done else "failed", "data": db.jdump(data)})
        n += 1
        if done:
            _content_settled(b, r)
        _put_away_act_question(b["id"], r["id"], WORDS["unknown_settled"] if done else WORDS["unknown_not_done"])
    for r in db.q(f"SELECT e.* FROM exit_prices e WHERE e.business_id=? AND e.status='failed' AND e.mode='auto' AND "
                  f"e.kind IN ('list','reprice','order','cancel','accept','closeout') AND e.position_id IN ({marks}) "
                  f"AND json_extract(e.data,'$.resend') IS NULL AND json_extract(e.data,'$.settled') IS NULL AND "
                  f"e.id=(SELECT MAX(x.id) FROM exit_prices x WHERE x.business_id=e.business_id AND "
                  f"x.position_id=e.position_id AND x.mode='auto' AND x.kind IN ('list','reprice','order','accept',"
                  f"'cancel','closeout') AND x.status NOT IN ('planned','task','skipped'))", (b["id"], *pids)):
        own = _own_fill(b["id"], r) if r["kind"] in SELLS and \
            not _num((db.jload(r.get("data"), {}) or {}).get("qty_filled")) else None
        v = db.q1("SELECT price FROM exit_prices WHERE business_id=? AND position_id=? AND kind='verify' AND id>? "
                  "ORDER BY id DESC LIMIT 1", (b["id"], r["position_id"], r["id"]))
        if not v and not own:
            continue
        shown = bool(own) or (v["price"] is None if r["kind"] == "cancel" else
                              r["kind"] in PRICE_KINDS and v["price"] is not None and r["price"] is not None and
                              not _moved(_num(v["price"]), r["price"], 0.5))
        if shown:
            data = db.jload(r.get("data"), {}) or {}
            data.update(settled_at=time.time(), settled=WORDS["failed_shown"], idem=data.get("idem") or r["id"])
            db.update("exit_prices", "id", r["id"], {"status": "confirmed", "data": db.jdump(data)})
            n += 1
            _content_settled(b, r)
    return n


def _content_settled(b: dict, r: dict, eid: Any = None) -> None:
    """An act went through (`r`: its event's row; `eid`: the member's own event of it): the title, text and pictures it put on the listing are in use, a take-down ends that (exit_content.settled)."""
    if r["kind"] == "cancel" or r.get("content_sha"):
        from . import exit_content
        exit_content.settled(b, r, eid)


def _rest_of(bid: str, pid: str, r: dict, tol: float) -> list[float]:
    keys = _act_keys(r)
    marks = ",".join("?" * len(keys))
    own = db.q1(f"SELECT SUM(qty) q FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
                f"status='confirmed' AND id>? AND (json_extract(data,'$.fill_id') IN ({marks}) OR "
                f"json_extract(data,'$.idem') IN ({marks}) OR json_extract(data,'$.from_event')=?)",
                (bid, pid, r["id"], *keys, *keys, r["id"])) or {}
    out = []
    if _num(own.get("q")):
        out.append(round((_num(r.get("qty")) or 0.0) - _num(own["q"]), 9))
    v = db.q1("SELECT price, qty FROM exit_prices WHERE business_id=? AND position_id=? AND kind='verify' AND id>? "
              "ORDER BY id DESC LIMIT 1", (bid, pid, r["id"]))
    if v and v["qty"] is not None and v["price"] is not None and not _moved(_num(v["price"]), _num(r.get("price")), tol):
        out.append(_num(v["qty"]))
    return [q for q in out if q is not None and q > 0]


def _as_resting(bid: str, d: dict, last: dict | None, tol: float) -> dict:
    if d["action"] == "order" and last and last["kind"] == "order" and last.get("status") == "confirmed" and \
            d.get("qty_given") and d.get("qty") is not None and _num(last.get("qty")) is not None and \
            abs(d["qty"] - _num(last["qty"])) > 1e-9 and \
            any(abs(d["qty"] - r) < 1e-9 for r in _rest_of(bid, d["position"], last, tol)):
        return {**d, "qty": _num(last["qty"])}
    return d


def _auction_runs(bid: str, pid: str) -> int:
    runs, up, keys = 0, False, set()
    for r in db.q("SELECT x.id, x.kind, x.data FROM exit_prices x WHERE x.business_id=? AND x.position_id=? AND "
                  "x.mode!='dry' AND x.mode!='checklist' AND ((x.kind='list' AND x.status IN ('sent','confirmed',"
                  "'unknown','mismatch')) OR (x.kind='cancel' AND x.status='confirmed') OR (x.kind='verify' AND "
                  "json_extract(x.data,'$.gone') IS NOT NULL)) ORDER BY x.id", (bid, pid)):
        if r["kind"] == "list":
            k = str((db.jload(r.get("data"), {}) or {}).get("idem") or r["id"])
            if not up and k not in keys:
                runs += 1
            keys.add(k)
            up = True
        else:
            up = False
    return runs


def _same(d: dict, last: dict | None, mode: str, seen: float | None, tol: float, sim: bool, bid: str = "") -> bool:
    """Whether a decision is the position's last one again (not recorded again, nothing sent, no new item) — the same action (a list and a reprice both set the ask) at the same price within the tolerance."""
    if bid:
        d = _as_resting(bid, d, last, tol)
    if not _same_target(d, last, tol):
        return False
    if d["action"] == "hold":
        return last.get("reason") == d["reason"]
    st = last.get("status")
    if mode == "checklist":
        if st == "task" and d["action"] in SELLS and d.get("qty") is not None and _num(last.get("qty")) is not None \
                and abs(d["qty"] - _num(last["qty"])) > 1e-9:
            return False
        return st in ("task", "confirmed", "skipped", "sent", "unknown") and \
            not (st == "skipped" and (last.get("data") or {}).get("not_acted"))
    if st == "skipped" and (last.get("data") or {}).get("why_skipped") == WORDS["simulated"]:
        return sim
    if st not in ("sent", "confirmed"):
        return False
    if st == "confirmed" and d["action"] in SALE_KINDS and not (d.get("data") or {}).get("quote"):
        return False
    if d["action"] in PRICE_KINDS and d["price"] is not None:
        return seen is not None and not _moved(d["price"], seen, tol)
    return True


def _backoff_wait(b: dict, plan: dict, p: dict, d: dict, last: dict | None, tol: float, now: float) -> float:
    if not last or last.get("status") != "failed" or (last.get("data") or {}).get("resend") or \
            d["action"] not in VENUE_ACTIONS or not _same_target(d, last, tol):
        return 0.0
    n = 0
    for r in db.q("SELECT kind, price, qty, status, data FROM exit_prices WHERE business_id=? AND position_id=? AND "
                  f"{DECISION_SQL.replace('x.', '')} ORDER BY id DESC LIMIT 8", (b["id"], d["position"])):
        if r["status"] != "failed" or not _same_target(d, r, tol):
            break
        n += 1
    cad = float(plan.get("cadence_s") or CADENCE_DEFAULT_S)
    wait = min(cad * 2 ** max(0, n - 1), FAIL_BACKOFF_MAX_S)
    left = float(last["ts"]) + wait - now
    hd = _h_deadline(plan, p)
    if left <= 0 or (hd is not None and now + left >= hd - cad):
        return 0.0
    return left


def record_decisions(b: dict, plan: dict, decisions: Any, *, mode: str, cycle: int = 0, token: str = "",
                     memo: dict | None = None, content: dict | None = None) -> dict:
    """The child's decisions of one cycle: checked, then recorded as exit_prices events — unchanged ones (_same) are not recorded again."""
    dry = mode == "dry"
    positions = open_positions(b) if not dry or not token else (open_positions(b) or sample_positions(b))
    if not dry:
        _settle_unknown(b, [p["id"] for p in positions])
    look = None
    if (plan.get("plan") or {}).get("content"):
        from . import exit_content
        look = exit_content.Look(b, plan, positions, mode, saw=content)
    ok, bad = check_decisions(b, plan, decisions, positions, look)
    revise = [d for d in ok if d["action"] == "revise"]
    ok = [d for d in ok if d["action"] != "revise"]
    own = {d["position"]: d.pop("own", None) or {} for d in ok}
    if not dry and data_wait(plan):
        ok = [d if d["action"] not in WAIT_HELD else
              {**d, "action": "hold", "price": None, "qty": None, "qty_given": False, "reason": WORDS["wait_hold"],
               "data": {**(d.get("data") or {}), "held": {"action": d["action"], "price": d["price"], "qty": d["qty"]}}}
              for d in ok]
    if look:
        ok = [look.hold(d) for d in ok]
    by_id = {p["id"]: p for p in positions}
    pids = [d["position"] for d in ok]
    lastdec = {} if dry else _latest(b["id"], pids, DECISION_SQL)
    px = {} if dry else _prices(b["id"], pids)
    pr = _procs.get(b["id"])
    born = float(pr["started"]) - 1.0 if mode == "auto" and pr and _alive(pr) and pr.get("started") else None
    unk = _latest(b["id"], pids + [d["position"] for d in revise],
                  "(x.status='unknown'" + (f" OR (x.status='sent' AND x.ts<{born!r})" if born else "")
                  + ") AND x.mode='auto' AND x.kind IN ('list','reprice','order','accept','cancel','closeout')") \
        if mode == "auto" else {}
    lastact = _latest(b["id"], pids, "x.mode='auto' AND x.kind IN ('list','reprice','order','accept','cancel',"
                                     "'closeout') AND x.status NOT IN ('planned','task','skipped')") \
        if mode == "auto" else {}
    lim = limits(plan, _instrument(b))
    tol = _tol(plan)
    sim = False
    if mode == "auto":
        from . import sizing
        try:
            sim = sizing.simulated(b)
        except Exception:
            sim = False
    accepted, acts = [], []
    later: list[tuple[int, dict]] = []
    kept: dict[str, Any] = {}
    now = time.time()
    for d in ok:
        p = by_id[d["position"]]
        last = lastdec.get(d["position"])
        seen = (px.get(d["position"]) or {}).get("seen")
        u = unk.get(d["position"])
        if u and d["action"] in VENUE_ACTIONS and d["action"] != "cancel" and \
                (_same_target(d, u, tol) or not (u["kind"] in SELLS and d["action"] in SELLS)):
            waits = {} if _same_target(d, u, tol) else {"waits": WORDS["unknown_waits"].format(id=u["id"])}
            accepted.append({"event": u["id"], "unchanged": True, **d, **waits})
            continue
        la = lastact.get(d["position"])
        if la and la.get("status") == "failed" and la["kind"] in SELLS and d["action"] in SELLS and \
                not (la.get("data") or {}).get("settled") and not db.q1(
                    "SELECT 1 FROM exit_prices WHERE business_id=? AND position_id=? AND kind='verify' AND id>? LIMIT 1",
                    (b["id"], d["position"], la["id"])):
            accepted.append({"event": la["id"], "unchanged": True, **d,
                             "waits": WORDS["failed_sale_waits"].format(id=la["id"])})
            continue
        nxt = lim["execution"] == "scheduled" and lim["tranche_min"] and d["action"] in ("order", "accept") and \
            last and last["kind"] in ("order", "accept") and last.get("status") in ("confirmed", "mismatch") and \
            now - float(last["ts"]) >= lim["tranche_min"] * 60.0 - min(60.0, lim["tranche_min"] * 1.2)
        if not dry and not nxt and _same(d, last, mode, seen, tol, sim, b["id"]):
            accepted.append({"event": last["id"], "unchanged": True, **d})
            if d["action"] in PRICE_KINDS:
                kept[d["position"]] = _num(seen) if seen is not None else _num(last.get("price"))
            continue
        wait = _backoff_wait(b, plan, p, d, last, tol, now) if mode == "auto" and not sim else 0.0
        if wait:
            accepted.append({"event": last["id"], "unchanged": True, **d,
                             "backing_off": WORDS["backing_off"].format(wait=every_words(round(wait)))})
            continue
        status = "planned" if dry or d["action"] == "hold" else "task" if mode == "checklist" else \
            "skipped" if sim else "sent"
        room = _tranche_room(b["id"], d["position"], p, lim, now) \
            if status == "sent" and d["action"] in ("order", "accept") else None
        if room is not None and (d["qty"] or 0.0) > room["left"] + 1e-9:
            accepted.append({"event": (last or {}).get("id"), "unchanged": True, **d,
                             "waits": WORDS["tranche_waits"].format(used=_plain(room["used"]), most=_plain(room["most"]),
                                                                    every=every_words(lim["tranche_min"] * 60.0))})
            continue
        keys = full = None
        if look:
            keys, full, moved = look.attach(d, read=status == "sent")
            if moved:
                accepted.append({"event": (last or {}).get("id"), "unchanged": True, **d, "waits": moved})
                continue
            d["data"] = exit_content.own_data(d.get("data"))
        data = {**(d.get("data") or {}), "cycle": cycle, **({"test_token": token} if token else {}),
                **({"why_skipped": WORDS["simulated"]} if sim and status == "skipped" else {}),
                **({"ledger_qty": _num(p.get("qty"))} if not dry and p.get("qty") is not None else {}), **(keys or {})}
        eid = db.insert("exit_prices", {
            "business_id": b["id"], "plan_id": plan["id"], "position_id": d["position"], "key": d["key"],
            "venue": d["venue"], "ts": now, "kind": d["action"], "price": d["price"],
            "prev_price": seen if dry or d["price"] is None else _prev_ask(b["id"], d["position"], seen),
            "qty": d["qty"], "reference": d["reference"], "floor": lim["floor"], "cap": lim["cap"],
            "reason": d["reason"], "policy_revision": lim["revision"], "mode": mode, "status": status,
            "data": db.jdump(data), **({"content_sha": keys.get("content_sha", "")} if keys is not None else {})})
        if status == "task":
            p["price"] = seen
            tid = upsert_task(b, plan, p, d, eid, content=bool(keys))
            db.update("exit_prices", "id", eid, {"task_id": tid})
            db.x("UPDATE exit_prices SET status='skipped' WHERE task_id=? AND status='task' AND id<?", (tid, eid))
        accepted.append({"event": eid, **d})
        idem = eid
        if status == "sent" and la and la.get("status") == "failed" and (la.get("data") or {}).get("resend") and \
                _same_target(d, la, tol):
            idem = (la.get("data") or {}).get("idem") or la["id"]
            db.update("exit_prices", "id", eid, {"data": db.jdump({**data, "idem": idem})})
        if status == "sent" and d["action"] in VENUE_ACTIONS:
            a = {**own.get(d["position"], {}), "event": eid, "idem": idem, **d,
                 "position_row": {k: p.get(k) for k in (
                     "id", "key", "title", "qty", "market_ref", "url", "detail", "trade_id")}}
            if look:
                a.update(look.act(d["position"], full) if full else look.ref(d["position"]))
            if la and la.get("status") == "failed" and (la.get("data") or {}).get("resend"):
                later.append((int(la["id"]), a))
            else:
                acts.append(a)
    after: list[dict] = []
    if revise:
        down = {d["position"] for d in ok if d["action"] in ("cancel", "closeout")}
        said, after = exit_content.revises(look, revise, cycle=cycle, token=token, lim=lim, sim=sim, held=unk, down=down)
        accepted += said
    if memo and isinstance(memo, dict) and not dry:
        old = dict((plan.get("meta") or {}).get("memo") or {})
        cur = dict(old)
        for k, v in memo.items():
            if k in by_id and isinstance(v, dict) and len(json.dumps(v, default=str)) <= 20_000:
                cur[k] = v
        cur = {k: v for k, v in cur.items() if k in by_id}
        if json.dumps(cur, sort_keys=True, default=str) != json.dumps(old, sort_keys=True, default=str):
            _meta(plan, memo=cur)
    if not dry and kept and lim.get("update") == "fixed_ask" and not lim.get("asking_price"):
        _anchor_fixed(b["id"], plan, kept)
    if not dry:
        _note_decided(b["id"], pids)
        _withdraw(b, mode, set(by_id), {d["position"]: d for d in ok})
        if data_wait(plan):
            _withdraw_wait_held(b)
        if look:
            exit_content.sync(look, lim)
            if mode == "auto" and not look.allowed:
                exit_content.ask(b, plan)
        if any(not a.get("unchanged") for a in accepted):
            events.state(b["id"], "exit")
    return {"mode": mode, "accepted": accepted, "refused": bad,
            "act": acts + [a for _, a in sorted(later, key=lambda x: x[0])] + after}


def _withdraw(b: dict, mode: str | None, open_ids: set, decided: dict[str, dict]) -> int:
    rows = db.q("SELECT id, ref FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND ref LIKE "
                "'exit:%'", (b["id"],))
    n = 0
    W = WORDS["withdrawn"]
    for t in rows:
        pid = str(t["ref"])[len(TASK_REF):]
        d = decided.get(pid)
        why = W["closed"] if pid not in open_ids else \
            W["hold"].format(reason=d.get("reason") or "") if d and d.get("action") == "hold" else \
            W["auto"] if mode == "auto" and d else None
        if why and _dismiss_item(t["id"], why):
            n += 1
    if n:
        _items_moved(b["id"])
    return n


def _dismiss_item(tid: int, why: str) -> bool:
    """One open price item put away with `why` as its answer, its events skipped (a Done pressed later records nothing) — False: it was no longer open."""
    from .codex_runner import claim
    if not claim("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                 "status='open'", (why, time.time(), tid)):
        return False
    for e in db.q("SELECT id, data FROM exit_prices WHERE task_id=? AND status='task'", (tid,)):
        data = {**(db.jload(e.get("data"), {}) or {}), "why_skipped": why}
        db.update("exit_prices", "id", e["id"], {"status": "skipped", "data": db.jdump(data)})
    return True


def _items_moved(bid: str) -> None:
    events.state(bid, "tasks")
    events.state(bid, "checklist")
    events.state(bid, "exit")


def _withdraw_wait_held(b: dict) -> int:
    held = ",".join("?" * len(WAIT_HELD))
    rows = db.q("SELECT t.id FROM tasks t WHERE t.business_id=? AND t.list='checklist' AND t.status='open' AND t.ref "
                "LIKE 'exit:%' AND (SELECT e.kind FROM exit_prices e WHERE e.task_id=t.id AND e.status='task' ORDER BY "
                f"e.id DESC LIMIT 1) IN ({held})", (b["id"], *WAIT_HELD))
    why = WORDS["withdrawn"]["hold"].format(reason=WORDS["wait_hold"])
    n = sum(1 for t in rows if _dismiss_item(t["id"], why))
    if n:
        _items_moved(b["id"])
    return n


def record_result(b: dict, body: dict) -> dict:
    """The child's act() result for one event: confirmed (the venue shows the price), mismatch (it shows another), failed."""
    eid = body.get("event")
    r = db.q1("SELECT * FROM exit_prices WHERE id=? AND business_id=?", (eid, b["id"]))
    if not r:
        raise Invalid([WORDS["http"]["event"].format(eid=eid)])
    if r["status"] not in ("sent", "unknown"):
        return {"ok": True, "status": r["status"], "unchanged": True}
    data = db.jload(r.get("data"), {}) or {}
    seen = _num(body.get("price_seen"))
    data.update({k: body.get(k) for k in ("venue_ref", "price_seen", "error", "qty_filled")
                 if body.get(k) is not None})
    if data.get("error") is not None:
        data["error"] = str(data["error"])[:ERROR_MAX]
    data["result_at"] = time.time()
    if body.get("skipped") and not body.get("ok"):
        data["why_skipped"] = WORDS["not_acted_no_answer"] if body.get("why") == "no_answer" else \
            WORDS["stopped_before_act"]
        data["not_acted"] = True
        db.update("exit_prices", "id", r["id"], {"status": "skipped", "data": db.jdump(data)})
        events.state(b["id"], "exit")
        return {"ok": True, "status": "skipped"}
    filled = _num(body.get("qty_filled"))
    filled_given = body.get("qty_filled") is not None
    if not body.get("ok"):
        status = "unknown" if body.get("unknown") or ("ok" in body and body.get("ok") is None) else "failed"
    elif seen is not None and r["price"] is not None and _moved(seen, r["price"], 0.5):
        status = "mismatch"
    else:
        status = "confirmed"
    if status in ("confirmed", "mismatch") and r["kind"] in SALE_KINDS and filled_given and (filled or 0.0) <= 0:
        status = "failed"
        data.update(nothing_filled=True, error=data.get("error") or WORDS["nothing_filled"])
    if status == "unknown":
        data.update(idem=data.get("idem") or r["id"], no_answer=True)
    unsaid = ""
    if status in ("confirmed", "mismatch") and r.get("content_sha"):
        from . import exit_content
        if exit_content.unsaid(r, data, body.get("content_sha")):
            unsaid = exit_content.WORDS["unsaid"]
            r = {**r, "content_sha": ""}
            if r["kind"] == "revise":
                status = "failed"
                data["error"] = unsaid[:ERROR_MAX]
    db.update("exit_prices", "id", r["id"], {"status": status, "data": db.jdump(data),
                                             **({"content_sha": ""} if unsaid and r["kind"] != "revise" else {})})
    if r["status"] == "unknown" and status != "unknown":
        _put_away_act_question(b["id"], r["id"], WORDS["act_late_answer"].format(status=status))
    if status in ("confirmed", "mismatch"):
        _content_settled(b, r)
    if r["kind"] in SELLS and filled is not None and filled > 0:
        _book_sale(b, r, filled, seen, data.get("venue_ref"))
    elif status in ("confirmed", "mismatch") and r["kind"] in SALE_KINDS and not filled_given:
        _book_sale(b, r, None, seen, data.get("venue_ref"))
    if status in ("failed", "mismatch", "unknown") or unsaid:
        _fail_row(b["id"], r["plan_id"], f"{r['kind']} of {r['position_id']}: {status}",
                  str(body.get("error") or unsaid)[:300])
    events.state(b["id"], "exit")
    return {"ok": True, "status": status}


_fail_rows: dict[Any, dict] = {}


def _fail_row(bid: str, plan_id: Any, what: str, err: str) -> None:
    """A failed (or mismatched) act's health row: at once for the first one or another error, else at most every HEARTBEAT_ROW_S with how many came meanwhile — a venue that is down is not a row an act."""
    now = time.time()
    rec = _fail_rows.get(plan_id)
    if rec and rec.get("err") == err and now - rec["at"] < HEARTBEAT_ROW_S:
        rec["n"] += 1
        return
    more = f" (and {rec['n']} more)" if rec and rec.get("n") else ""
    health_row(bid, plan_id, "service", False, what + (f" — {err}" if err else "") + more)
    if len(_fail_rows) > 500:
        _fail_rows.clear()
    _fail_rows[plan_id] = {"at": now, "err": err, "n": 0}


def _book_sale(b: dict, r: dict, qty: Any, seen: float | None, venue_ref: Any, *, member: bool = False) -> None:
    q = _num(qty)
    q = _num(r.get("qty")) if q is None else q
    if not q or q <= 0:
        return
    rdata = db.jload(r.get("data"), {}) if isinstance(r.get("data"), str) else (r.get("data") or {})
    key = str((rdata or {}).get("idem") or r["id"])
    fid = str(venue_ref) if venue_ref not in (None, "") else key
    if db.q1("SELECT 1 FROM exit_prices e WHERE e.business_id=? AND e.position_id=? AND e.kind='fill' AND "
             "(json_extract(e.data,'$.fill_id')=? OR EXISTS (SELECT 1 FROM json_each(e.data, '$.aliases') a WHERE "
             "a.value=?))", (b["id"], r["position_id"], fid, fid)):
        return
    for v in db.q("SELECT id, qty, data FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
                  "status='confirmed' AND json_extract(data,'$.from_event') IS NULL AND "
                  "CAST(json_extract(data,'$.idem') AS TEXT)=? ORDER BY id", (b["id"], r["position_id"], key)):
        vd = db.jload(v.get("data"), {}) or {}
        t = min(q, max(0.0, (_num(v["qty"]) or 0.0) - (_num(vd.get("claimed")) or 0.0)))
        if t > 1e-9:
            db.update("exit_prices", "id", v["id"], {"data": db.jdump({**vd, "claimed": (_num(vd.get("claimed"))
                                                                                         or 0.0) + t})})
            q -= t
    if q <= 1e-9:
        return
    pos = db.q1("SELECT qty FROM positions WHERE id=?", (r["position_id"],)) or {}
    now = time.time()
    db.insert("exit_prices", {"business_id": b["id"], "plan_id": r["plan_id"], "position_id": r["position_id"],
                              "key": r.get("key") or "", "venue": r.get("venue") or "", "ts": now,
                              "kind": "fill", "price": seen if seen is not None else r.get("price"), "qty": q,
                              "policy_revision": r.get("policy_revision") or "", "mode": "member" if member else "auto",
                              "status": "confirmed",
                              "data": db.jdump({"fill_id": fid, "from_event": r["id"],
                                                "pos_qty": _pos_qty_at(rdata, pos.get("qty")), "recorded_at": now,
                                                **({"member": True, "item_ts": _num(r.get("ts"))} if member else {})})})


def _place(bid: str, pid: str, t_f: float, cur_q: float | None, qd: float | None, q0: Any,
           now: float) -> float | None:
    if qd is None or qd < t_f:
        return cur_q
    lq = db.q1("SELECT json_extract(data,'$.ledger_qty') q FROM exit_prices WHERE business_id=? AND position_id=? AND "
               "ts<=? AND ts<? AND json_extract(data,'$.ledger_qty') IS NOT NULL ORDER BY id DESC LIMIT 1",
               (bid, pid, t_f, now))
    v = _num((lq or {}).get("q"))
    if v is not None:
        return v
    base = _num(q0) if _num(q0) is not None else cur_q
    if base is None:
        return cur_q
    before = _num((db.q1("SELECT SUM(qty) q FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
                         "status='confirmed' AND mode!='dry' AND ts<?", (bid, pid, t_f)) or {}).get("q")) or 0.0
    return max(cur_q or 0.0, base - before)


def _sold_before(d: dict, t_f: float | None) -> bool:
    if t_f is None or d.get("placed") or not d.get("from_event"):
        return False
    a = db.q1("SELECT ts FROM exit_prices WHERE id=?", (d["from_event"],))
    return bool(a) and t_f < float(a["ts"]) - 1.0


def _place_booked(bid: str, pid: str, fid: str, qty: float, t_f: float | None, place) -> None:
    r = db.q1("SELECT id, qty, data FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
              "json_extract(data,'$.fill_id')=? AND json_extract(data,'$.from_event') IS NOT NULL LIMIT 1",
              (bid, pid, fid))
    if not r:
        return
    d = db.jload(r.get("data"), {}) or {}
    new = {**d, "matched": max(_num(d.get("matched")) or 0.0, min(_num(r["qty"]) or 0.0, qty))}
    if _sold_before(d, t_f) and (pq := place(t_f)) is not None:
        new.update(pos_qty=pq, placed=time.time())
    if new != d:
        db.update("exit_prices", "id", r["id"], {"data": db.jdump(new)})


def _place_unplaced(bid: str, pid: str, fid: str, t_f: float, place, tol: float) -> None:
    r = db.q1("SELECT id, qty, price, data FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' AND "
              "status='confirmed' AND json_extract(data,'$.fill_id')=? AND json_extract(data,'$.unplaced') IS NOT NULL "
              "LIMIT 1", (bid, pid, fid))
    if not r:
        return
    d = db.jload(r.get("data"), {}) or {}
    q = _num(r["qty"]) or 0.0
    took = _absorb(_member_rows(bid, pid, t_f, _num(r["price"]), tol), q, fid, t_f, place)
    d.pop("unplaced", None)
    pq = place(t_f)
    d.update(placed=time.time(), **({"pos_qty": pq} if pq is not None else {}))
    if q - took <= 1e-9:
        d["why_skipped"] = WORDS["fill_was_member"]
        db.update("exit_prices", "id", r["id"], {"status": "skipped", "ts": t_f, "data": db.jdump(d)})
    else:
        db.update("exit_prices", "id", r["id"], {"qty": q - took, "ts": t_f, "data": db.jdump(d)})


def _booked_rows(bid: str, pid: str, *, key: str) -> list[dict]:
    """The fills booked from the answers of an act's attempts under its key (its result, the member's answer)."""
    k = _num(key)
    return db.q("SELECT f.id, f.qty, f.price, f.ts, f.data, a.kind akind, json_extract(a.data,'$.result_at') aresult "
                "FROM exit_prices f JOIN exit_prices a ON a.id=json_extract(f.data,'$.from_event') WHERE "
                "f.business_id=? AND f.position_id=? AND f.kind='fill' AND f.status='confirmed' AND "
                "a.kind IN ('accept','closeout','order') AND (a.id=? OR CAST(json_extract(a.data,'$.idem') AS TEXT)=?) "
                "ORDER BY f.id", (bid, pid, int(k) if k is not None else -1, str(key)))


MEMBER_FILL_SLACK_S = 300.0


def _member_rows(bid: str, pid: str, t_f: float | None, price: float | None, tol: float) -> list[dict]:
    if t_f is None:
        return []
    out = []
    for r in db.q("SELECT id, qty, price, ts, data FROM exit_prices WHERE business_id=? AND position_id=? AND "
                  "kind='fill' AND status='confirmed' AND mode='member' ORDER BY id", (bid, pid)):
        d = db.jload(r.get("data"), {}) or {}
        lo_ = (_num(d.get("item_ts")) or float(r["ts"])) - MEMBER_FILL_SLACK_S
        if d.get("member") and lo_ <= t_f <= float(r["ts"]) + MEMBER_FILL_SLACK_S and \
                (price is None or r["price"] is None or not _moved(price, _num(r["price"]), max(tol, 0.5))):
            out.append(r)
    return out


def _absorb(rows: list[dict], qty: float, fid: str, t_f: float | None, place) -> float:
    took = 0.0
    for r in rows:
        if qty - took <= 1e-9:
            break
        if r.get("akind") == "order" and (t_f is None or t_f > (_num(r.get("aresult")) or float(r["ts"])) +
                                          FILL_SKEW_S):
            continue
        d = db.jload(r.get("data"), {}) or {}
        t = min(qty - took, max(0.0, (_num(r["qty"]) or 0.0) - (_num(d.get("matched")) or 0.0)))
        if t <= 1e-9:
            continue
        d.update(matched=(_num(d.get("matched")) or 0.0) + t, aliases=((d.get("aliases") or []) + [fid])[-50:])
        if _sold_before(d, t_f) and (pq := place(t_f)) is not None:
            d.update(pos_qty=pq, placed=time.time())
        db.update("exit_prices", "id", r["id"], {"data": db.jdump(d)})
        took += t
    return took


def _pos_qty_at(act_data: dict | None, now_qty: Any) -> float | None:
    lq, cur = _num((act_data or {}).get("ledger_qty")), _num(now_qty)
    return max(lq, cur) if lq is not None and cur is not None else (lq if lq is not None else cur)


def may_act(b: dict, plan: dict, body: dict) -> dict:
    W = WORDS["may_act_no"]
    if not _svc_ok(plan, body):
        return {"act": False, "stop": True, "why": WORDS["svc_other"]}
    r = db.q1("SELECT id, status, data, kind, qty, position_id, content_sha FROM exit_prices WHERE id=? AND "
              "business_id=?", (body.get("event"), b["id"]))
    why = W["event"] if not r or r["status"] != "sent" else \
        W["plan"] if plan["id"] != (active_plan(b["id"]) or {}).get("id") else \
        W["mode"] if mode_of(db.business(b["id"]) or b, plan)[0] != "auto" else \
        W["wait"] if r["kind"] in WAIT_HELD and data_wait(plan_by_id(plan["id"]) or plan) else None
    if why is None and r["kind"] in PRICED:
        pos = db.q1(f"SELECT * FROM positions WHERE id=? AND business_id=? AND status IN "
                    f"({','.join('?' * len(OPEN_POS))}) AND gone_at IS NULL", (r["position_id"], b["id"], *OPEN_POS))
        if not pos:
            why = W["closed"]
        elif _num(r["qty"]) is not None and _num(pos.get("qty")) is not None:
            f = _fills(b["id"], [pos])[pos["id"]]
            own = _num(r["qty"]) if r["kind"] in SELLS else 0.0
            may = max(0.0, _num(pos["qty"]) - f["unbooked"] - max(0.0, f["committed"] - own))
            if _num(r["qty"]) > may + 1e-9:
                why = W["qty"].format(qty=_plain(_num(r["qty"])), may=_plain(round(may, 6)))
    if why is None and (r["content_sha"] or r["kind"] == "revise"):
        from . import exit_content
        why = exit_content.may_not(b, plan_by_id(plan["id"]) or plan, r) or None
    if why is None:
        return {"act": True}
    if r and r["status"] == "sent":
        data = {**(db.jload(r.get("data"), {}) or {}), "why_skipped": why, "not_acted": True}
        db.x("UPDATE exit_prices SET status='skipped', data=? WHERE id=? AND status='sent'", (db.jdump(data), r["id"]))
        events.state(b["id"], "exit")
    return {"act": False, "why": why}


def record_verify(b: dict, plan: dict, items: Any) -> dict:
    if not isinstance(items, list):
        raise Invalid([WORDS["http"]["verify_items"]])
    pos = {p["id"]: p for p in open_positions(b)}
    open_ids = list(pos)
    pos.update({c["id"]: c for c in recently_closed(b, plan) if c["id"] not in pos})
    asked = [str(it.get("position")) for it in items[:DECISIONS_MAX]
             if isinstance(it, dict) and str(it.get("position")) in pos]
    px = _prices(b["id"], asked)
    last_v = _latest(b["id"], asked, "x.kind='verify'")
    unk = _latest(b["id"], asked, "x.mode='auto' AND x.kind!='revise' AND (x.status='unknown' OR (x.status='failed' "
                                  "AND x.kind IN ('list','reprice','order','accept','cancel','closeout')))")
    fl = _fills(b["id"], [pos[a] for a in dict.fromkeys(asked)])
    lastpx = _latest(b["id"], asked, PRICE_SQL)
    known_all: dict[str, set] = {}
    if asked:
        for r in db.q(f"SELECT position_id, json_extract(data,'$.fill_id') fid FROM exit_prices WHERE business_id=? "
                      f"AND kind='fill' AND position_id IN ({','.join('?' * len(set(asked)))})",
                      (b["id"], *dict.fromkeys(asked))):
            known_all.setdefault(r["position_id"], set()).add(str(r["fid"] or ""))
        for r in db.q(f"SELECT e.position_id, a.value fid FROM exit_prices e, json_each(e.data, '$.aliases') a WHERE "
                      f"e.business_id=? AND e.kind='fill' AND e.position_id IN ({','.join('?' * len(set(asked)))})",
                      (b["id"], *dict.fromkeys(asked))):
            known_all.setdefault(r["position_id"], set()).add(str(r["fid"] or ""))
    out = {"mismatch": 0, "fills": 0}
    now = time.time()
    lim = limits(plan)
    lag_s = _settle_lag(b)
    went, back = [], []
    for it in items[:DECISIONS_MAX]:
        if not isinstance(it, dict) or str(it.get("position")) not in pos:
            continue
        pid = str(it["position"])
        recorded = (px.get(pid) or {}).get("listed")
        seen = _num(it.get("price_seen"))
        lv, qs, note = last_v.get(pid), _num(it.get("qty_seen")), str(it.get("note") or "")[:500]
        f = fl.get(pid) or {}
        may = max(0.0, (_num(pos[pid].get("qty")) or 0.0) - (f.get("unbooked") or 0.0) - (f.get("committed") or 0.0))
        bad = it.get("ok") is False or (seen is not None and recorded is not None and _moved(seen, recorded, 0.5)) or \
            (qs is not None and qs > may + 1e-9 and seen is not None)
        gone = seen is None and recorded is not None and (qs or 0.0) <= 1e-9 and \
            ("price_seen" in it or it.get("ok") is False) and \
            (lastpx.get(pid) or {}).get("status") in ("confirmed", "mismatch")
        new_q = sum(_num(x.get("qty")) or 0.0 for x in (it.get("fills") or []) if isinstance(x, dict) and
                    str(x.get("id") or "") not in known_all.get(pid, set()))
        if gone:
            ask = lastpx.get(pid) or {}
            sold = new_q + (_num((db.q1("SELECT SUM(qty) q FROM exit_prices WHERE business_id=? AND position_id=? AND "
                                        "kind='fill' AND status='confirmed' AND mode!='dry' AND ts>=?",
                                        (b["id"], pid, float(ask.get("ts") or now) - FILL_CLOCK_SLACK_S)) or {})
                                 .get("q")) or 0.0)
            explained = new_q >= may - 1e-9 or bool(_num(ask.get("qty")) and sold >= _num(ask["qty"]) - 1e-9)
        lvd = (lv or {}).get("data") or {}
        since = (_num(lvd.get("gone_since")) or float(lv["ts"])) if gone and lv and lvd.get("gone") and \
            int(lv["id"]) > int((lastpx.get(pid) or {}).get("id") or 0) else now
        if gone and not lvd.get("gone"):
            went.append(pid)
        elif seen is not None and lvd.get("gone"):
            back.append(pid)
        u = unk.get(pid)
        u_lag = u is not None and u.get("status") == "unknown" and u["kind"] in SELLS and lv is not None and \
            float(lv["ts"]) < float(u["ts"]) + lag_s <= now
        if lv is None or bad or note or lv.get("status") == "mismatch" or now - float(lv["ts"]) >= VERIFY_KEEPALIVE_S \
                or (u is not None and int(u["id"]) > int(lv["id"])) or u_lag \
                or (gone and float(lv["ts"]) < since + SALE_SETTLE_LAG_S <= now) or (gone and not lvd.get("gone")) \
                or _moved(seen, _num(lv.get("price")), 0.5) or (qs is not None and _moved(qs, _num(lv.get("qty")), 0)):
            db.insert("exit_prices", {"business_id": b["id"], "plan_id": plan["id"], "position_id": pid,
                                      "key": pos[pid]["key"], "ts": now, "kind": "verify", "price": seen,
                                      "prev_price": recorded, "qty": qs, "reason": note,
                                      "policy_revision": lim["revision"], "mode": "auto",
                                      "status": "mismatch" if bad else "confirmed",
                                      "data": db.jdump({"verify": True, "ledger_qty": _num(pos[pid].get("qty")),
                                                        **({"venue_ref": str(it["venue_ref"])[:300]}
                                                           if it.get("venue_ref") and seen is not None else {}),
                                                        **({"gone": True, "gone_since": since,
                                                            **({"explained": True} if explained else {})}
                                                           if gone else {})})})
        if bad:
            out["mismatch"] += 1
        known = known_all.setdefault(pid, set())
        cur_q = _num(pos[pid].get("qty"))
        qd = _num((pos[pid].get("detail") or {}).get("qty_down_at"))
        place = lambda t: _place(b["id"], pid, t, cur_q, qd, pos[pid].get("original_qty"), now)
        for j, f in enumerate(it.get("fills") or []):
            if not isinstance(f, dict) or _num(f.get("qty")) is None:
                continue
            fid, t_f = str(f.get("id") or ""), _epoch(f.get("ts"))
            if fid in known:
                if t_f is not None:
                    _place_unplaced(b["id"], pid, fid, t_f, place, _tol(plan))
                _place_booked(b["id"], pid, fid, _num(f.get("qty")) or 0.0, t_f, place)
                continue
            idem = f.get("idem") if f.get("idem") not in (None, "") else f.get("event")
            act_row = db.q1("SELECT id, kind, data FROM exit_prices WHERE business_id=? AND position_id=? AND kind IN "
                            "('accept','closeout','order') AND (CAST(json_extract(data,'$.idem') AS TEXT)=? OR id=?) "
                            "ORDER BY id LIMIT 1", (b["id"], pid, str(idem), _num(idem) or -1)) \
                if idem not in (None, "") else None
            adata = db.jload((act_row or {}).get("data"), {}) or {}
            unplaced = False
            if t_f is not None:
                pq_ = place(t_f)
            elif act_row:
                pq_ = _pos_qty_at(adata, cur_q)
            else:
                out.setdefault("refused", []).append(WORDS["fill_no_ts"].format(i=j, pid=pid))
                pq_ = max([v for v in (_num(pos[pid].get("original_qty")), cur_q) if v is not None] or [0.0])
                unplaced = True
            qty = _num(f.get("qty")) or 0.0
            key = str(adata.get("idem") or act_row["id"]) if act_row else None
            took = _absorb(_booked_rows(b["id"], pid, key=key) if key else
                           _member_rows(b["id"], pid, t_f, _num(f.get("price")), _tol(plan)),
                           qty, fid, t_f, place)
            if qty - took > 1e-9:
                db.insert("exit_prices", {"business_id": b["id"], "plan_id": plan["id"], "position_id": pid,
                                          "key": pos[pid]["key"], "ts": t_f or now, "kind": "fill",
                                          "price": _num(f.get("price")), "qty": qty - took,
                                          "policy_revision": lim["revision"], "mode": "auto", "status": "confirmed",
                                          "data": db.jdump({"fill_id": fid, **({"idem": (key or str(idem))[:120]}
                                                                               if idem not in (None, "") else {}),
                                                            "reported_qty": qty,
                                                            "pos_qty": pq_ if pq_ is not None else cur_q,
                                                            **({"unplaced": True} if unplaced else {}),
                                                            "recorded_at": now})})
            known.add(fid)
            out["fills"] += 1
    if out.get("refused"):
        _fail_row(b["id"], plan["id"], "verify(): fills with no time", out["refused"][0])
    if len(items) > DECISIONS_MAX:
        out.setdefault("refused", []).append(_over("v_over", items))
        _fail_row(b["id"], plan["id"], "verify(): too many positions", out["refused"][-1])
    if went or back:
        from . import exit_content
        exit_content.checked(b, went, back)
    settled = _settle_unknown(b, list(dict.fromkeys(asked)))
    oset = set(open_ids)
    read = {a for a in asked if a in oset}
    n_open, n_read = len(open_ids), len(read)
    aw = _awaiting(b["id"], now, lag_s, open_ids)
    held_unread = len({r["position_id"] for r in aw if r["due_at"] <= now and r["position_id"] not in read})
    meta = (plan_by_id(plan["id"]) or plan).get("meta") or {}
    prev = meta.get("verify") or {}
    read_at = now if asked else prev.get("read_at") if "read_at" in prev else _last_read(b["id"])
    rc = _recheck(plan, aw, now, unread=bool(n_open) and not n_read and _num(read_at) is not None)
    if out["mismatch"]:
        ok, said = False, f"{out['mismatch']} differ on the venue"
    elif n_open and not n_read:
        ok, said = False, f"the venue could not be read — none of the {n_open} open positions"
    elif held_unread:
        ok, said = False, f"verify() did not read {held_unread} positions held on an act with no answer"
    elif n_read < n_open:
        ok, said = True, f"the venue matches the record for {n_read} of {n_open} positions"
    else:
        ok, said = True, "the venue matches the record"
    row_at = _num(prev.get("row_at")) or 0.0
    if not prev or any(prev.get(k) != v for k, v in (("mismatch", out["mismatch"]), ("read", n_read),
                                                       ("open", n_open), ("held_unread", held_unread))) or \
            out["fills"] or settled or now - row_at >= HEARTBEAT_ROW_S:
        health_row(b["id"], plan["id"], "verify", ok, said)
        row_at = now
    q = meta.get("venue_quiet") or {}
    if q and (n_read or not n_open):
        if q.get("told_at") and n_read:
            db.notify(b["id"], "info", WORDS["venue_back_bell"].format(name=b.get("name") or b["id"],
                                                                       since=_when(q.get("since"))))
    _meta(plan, verify={"at": now, "mismatch": out["mismatch"], "fills": out["fills"], "row_at": row_at,
                        "open": n_open, "read": n_read, "held": rc["held"], "held_unread": held_unread,
                        "read_at": read_at}, **({"venue_quiet": None} if q and (n_read or not n_open) else {}))
    events.state(b["id"], "exit")
    return {"ok": True, **out, "read": n_read, "open": n_open, "held_unread": held_unread, "settled": settled, **rc}


def _last_read(bid: str) -> float | None:
    return _num((db.q1("SELECT MAX(ts) t FROM exit_prices WHERE business_id=? AND kind='verify' AND mode!='dry'",
                       (bid,)) or {}).get("t"))


def venue_quiet(bid: str, plan: dict | None, now: float) -> dict | None:
    if not plan:
        return None
    vf = (plan.get("meta") or {}).get("verify") or {}
    if vf.get("read") or "read" not in vf:
        return None
    if vf.get("held_unread"):
        due = [r for r in _awaiting(bid, now, _plan_lag(plan)) if r["due_at"] <= now]
        since = min((float(r["ts"]) for r in due), default=now)
        if due and now - since >= VENUE_QUIET_S:
            return {"kind": "held", "since": since, "n": len({r["position_id"] for r in due})}
    if vf.get("open") and _num(vf.get("read_at")):
        return {"kind": "unread", "since": float(vf["read_at"]), "n": int(vf["open"])}
    return None


def record_event(b: dict, body: dict, *, by: str, run_id: str | None = None) -> dict:
    """`hcb exit record --position ID --price P --kind K [--status S] [--note …]` — a price the robot set itself (a test of act() on a test listing), a fill it found, a reference it read."""
    errs: list[str] = []
    pid = str(body.get("position") or "")
    pos = {p["id"]: p for p in open_positions(b)}
    if pid not in pos:
        errs.append(WORDS["unknown_position"].format(pid=pid))
    kind = body.get("kind") or ""
    if kind not in KINDS:
        errs.append(WORDS["kind"])
    status = body.get("status") or "confirmed"
    if status not in EVENT_STATUSES:
        errs.append(WORDS["status"])
    price = _num(body.get("price"))
    if kind in PRICED + ("fill", "reference") and (price is None or price <= 0):
        errs.append(WORDS["price"])
    bb = db.business(b["id"]) or b
    if kind in VENUE_ACTIONS and status in ("sent", "confirmed") and not bb.get("autopilot_exit"):
        errs.append(WORDS["record_off"].format(kind=kind))
    if errs:
        raise Invalid(errs)
    plan = active_plan(b["id"]) or draft_plan(b["id"])
    lim = limits(plan) if plan else {"floor": None, "cap": None, "revision": ""}
    now = time.time()
    data = {"by": by, "run_id": run_id, "test": bool(body.get("test"))}
    keys = None
    if kind == "revise" or ((plan or {}).get("plan") or {}).get("content") or body.get("content_sha"):
        from . import exit_content
        keys = exit_content.recorded(bb, plan, pos[pid], kind, status, body.get("content_sha"))
        data.update(keys or {})
    if kind == "fill":
        data.update(pos_qty=pos[pid].get("qty"), recorded_at=now)
    eid = db.insert("exit_prices", {"business_id": b["id"], "plan_id": plan["id"] if plan else None,
                                    "position_id": pid, "key": pos[pid]["key"], "ts": now, "kind": kind,
                                    "price": price,
                                    "prev_price": _prev_ask(b["id"], pid, _prices(b["id"], [pid])[pid]["seen"])
                                    if kind in PRICED + ("cancel",) else None,
                                    "qty": _num(body.get("qty")), "floor": lim["floor"],
                                    "cap": lim["cap"], "reason": str(body.get("note") or "")[:500],
                                    "policy_revision": lim["revision"], "mode": "auto", "status": status,
                                    "data": db.jdump(data),
                                    **({"content_sha": keys.get("content_sha", "")} if keys is not None else {})})
    if status == "confirmed" and (keys or kind == "cancel"):
        _content_settled(b, db.q1("SELECT * FROM exit_prices WHERE id=?", (eid,)))
    events.state(b["id"], "exit")
    return {"ok": True, "event": eid}



def _task_title(d: dict, p: dict, plan: dict | None = None) -> str:
    item = p.get("title") or p.get("key") or p["id"]
    if len(item) > 80:
        item = item[:77] + "…"
    key = d["action"]
    if key == "closeout":
        hd = _h_deadline(plan, p)
        if hd is None or time.time() < hd - ((plan or {}).get("cadence_s") or 0):
            key = "closeout_any"
    return WORDS[f"task_{key}"].format(item=item, price=money(d.get("price")), qty=_plain(d.get("qty")) or "")


def _task_table(plan: dict, p: dict, d: dict) -> str:
    lim = limits(plan)
    hd = _h_deadline(plan, p)
    L = WORDS["task_table"]
    rows = [(L["item"], p.get("title") or p.get("key")), (L["qty"], _plain(d.get("qty") or p.get("qty"))),
            (L["current"], money(p.get("price"))), (L["target"], money(d.get("price"))),
            (L["reference"], money(d.get("reference"))), (L["floor"], money(lim["floor"])),
            (L["cap"], money(lim["cap"])),
            (L["predicted"], money(p.get("predicted_profit"))),
            (L["horizon"], time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(hd)) if hd else "—"),
            (L["revision"], lim["revision"] or "—")]
    return "| | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in rows)


def tab_link(bid: str) -> str:
    """Where the member sees the exit system: the selling part of the Execute tab (static/js/execute.js mounts it)."""
    return f"#/b/{bid}/execute?show=selling"


def upsert_task(b: dict, plan: dict, p: dict, d: dict, eid: int, *, content: bool = False) -> int:
    """ONE open price item per position (ref exit:<position>): rewritten in place when the target moved by more than the tolerance or the action changed — never a second one."""
    ref = f"{TASK_REF}{p['id']}"
    title = _task_title(d, p, plan)
    body = WORDS["task_body"].format(item=p.get("title") or p.get("key"), why=d.get("reason") or d["action"],
                                     table=_task_table(plan, p, d),
                                     venue=d.get("venue") or (plan.get("plan") or {}).get("venue") or
                                     WORDS["task_venue_default"])
    if content:
        from . import exit_content
        body = exit_content.with_note(body, True)
    links = [{"title": WORDS_UI["tab"], "url": tab_link(b["id"])}]
    if isinstance(p.get("url"), str) and re.match(r"^https?://", p["url"]):
        links.append({"title": (p.get("title") or "the listing")[:120], "url": p["url"][:2000]})
    now = time.time()
    with db._write_lock:
        t = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND status='open' "
                  "ORDER BY id DESC LIMIT 1", (b["id"], ref))
        if t:
            db.update("tasks", "id", t["id"], {"title": title, "body": body, "links": db.jdump(links),
                                               "updated_at": now})
            tid = t["id"]
        else:
            tid = db.insert("tasks", {"business_id": b["id"], "list": "checklist", "title": title, "body": body,
                                      "links": db.jdump(links), "owner": "user", "status": "open",
                                      "created_by": "supervisor", "category": TASK_CATEGORY, "ref": ref,
                                      "created_at": now, "updated_at": now})
    events.state(b["id"], "tasks")
    events.state(b["id"], "checklist")
    return tid


def task_closed(t: dict, op: str, who: str) -> None:
    """app.task_op: a price item done (the price is recorded as set by the member) or dismissed (skipped)."""
    try:
        ref = str(t.get("ref") or "")
        if ref.startswith("exit-content:") and t.get("list") == "checklist":
            from . import exit_content
            exit_content.item_closed(t, op, who)
            return
        if not ref.startswith(TASK_REF) or t.get("list") != "checklist" or op not in ("done", "dismiss"):
            return
        bid = t["business_id"]
        e = db.q1("SELECT * FROM exit_prices WHERE business_id=? AND task_id=? AND status='task' ORDER BY id DESC "
                  "LIMIT 1", (bid, t["id"]))
        if not e:
            return
        pid = e["position_id"]
        b = db.business(bid) or {"id": bid}
        newest = _latest(bid, [pid], DECISION_SQL).get(pid)
        current = bool(newest and newest["id"] == e["id"]) and pid in {p["id"] for p in open_positions(b)}
        if op == "dismiss" or not current:
            why = "" if op == "dismiss" else WORDS["not_current"]
            for r in db.q("SELECT id, data FROM exit_prices WHERE task_id=? AND status='task'", (t["id"],)):
                data = {**(db.jload(r.get("data"), {}) or {}), **({"why_skipped": why} if why else {})}
                db.update("exit_prices", "id", r["id"], {"status": "skipped", "data": db.jdump(data)})
        else:
            _confirm_item(b, t["id"], e, e["price"], who, "")
        events.state(bid, "exit")
    except Exception as e:
        events.emit("error", f"the exit price item #{t.get('id')} could not be recorded: {type(e).__name__}: {e}",
                    business_id=t.get("business_id"))


def _confirm_item(b: dict, tid: int, e: dict, price: float | None, who: str, note: str) -> int:
    """The member set the item's target (or `price`) on the venue: the item's event is confirmed and the member's own event records what the venue shows now (its kind the item's: a take-down sets no price)."""
    pid = e["position_id"]
    keys = {}
    if e.get("content_sha") is not None:
        from . import exit_content
        keys = exit_content.keys_of(e)
    db.update("exit_prices", "id", e["id"], {"status": "confirmed"})
    eid = db.insert("exit_prices", {
        **{k: e[k] for k in ("business_id", "plan_id", "position_id", "key", "venue", "kind", "qty", "reference",
                             "floor", "cap", "policy_revision")},
        "price": None if e["kind"] == "cancel" else price,
        "prev_price": _prev_ask(b["id"], pid, _prices(b["id"], [pid])[pid]["seen"]), "ts": time.time(),
        "reason": (note or WORDS["set_by"].format(who=caller.third_person(who)))[:500], "mode": "member",
        "status": "confirmed", "task_id": tid, "data": db.jdump({"by": who, "from_event": e["id"], **keys}),
        **({"content_sha": e["content_sha"]} if e.get("content_sha") is not None else {})})
    _content_settled(b, e, eid)
    if e["kind"] in SALE_KINDS:
        _book_sale(b, e, e["qty"], price, f"member:{eid}", member=True)
    return eid


def mark_set(b: dict, pid: str, price: Any, who: str, note: str = "") -> dict:
    pos = {p["id"]: p for p in open_positions(b)}
    if pid not in pos:
        raise HTTPException(422, WORDS["unknown_position"].format(pid=pid))
    t = db.q1("SELECT * FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND status='open' ORDER BY id "
              "DESC LIMIT 1", (b["id"], f"{TASK_REF}{pid}"))
    e = db.q1("SELECT * FROM exit_prices WHERE business_id=? AND task_id=? AND status='task' ORDER BY id DESC LIMIT 1",
              (b["id"], t["id"])) if t else None
    pr = _num(price)
    if e and e["kind"] == "cancel":
        pr = None
    elif pr is None or pr <= 0:
        raise HTTPException(422, WORDS["price"])
    if e:
        eid = _confirm_item(b, t["id"], e, pr, who, note)
    else:
        plan = active_plan(b["id"])
        lim = limits(plan) if plan else {"floor": None, "cap": None, "revision": ""}
        px = _prices(b["id"], [pid])[pid]
        eid = db.insert("exit_prices", {"business_id": b["id"], "plan_id": plan["id"] if plan else None,
                                        "position_id": pid, "key": pos[pid]["key"], "ts": time.time(),
                                        "kind": "reprice" if px["listed"] is not None else "list", "price": pr,
                                        "prev_price": _prev_ask(b["id"], pid, px["seen"]), "qty": pos[pid]["qty"],
                                        "floor": lim["floor"],
                                        "cap": lim["cap"],
                                        "reason": (note or WORDS["set_by"].format(who=caller.third_person(who)))[:500],
                                        "policy_revision": lim["revision"], "mode": "member", "status": "confirmed",
                                        "task_id": t["id"] if t else None, "data": db.jdump({"by": who}),
                                        **({"content_sha": ""} if px["seen"] is None and
                                           ((plan or {}).get("plan") or {}).get("content") else {})})
    if t:
        db.x("UPDATE tasks SET status='done', updated_at=? WHERE id=? AND status='open'", (time.time(), t["id"]))
        db.x("UPDATE exit_prices SET status='skipped' WHERE task_id=? AND status='task'", (t["id"],))
        events.state(b["id"], "tasks")
        events.state(b["id"], "checklist")
    events.state(b["id"], "exit")
    return {"ok": True, "event": eid}



_beats: dict[str, dict] = {}
_decided: dict[str, dict[str, float]] = {}


def health_row(bid: str, plan_id: Any, source: str, ok: bool, detail: str, cycle_ms: float | None = None) -> None:
    try:
        db.insert("exit_health", {"business_id": bid, "plan_id": plan_id, "ts": time.time(), "source": source,
                                  "ok": int(bool(ok)), "detail": str(detail)[:1000], "cycle_ms": cycle_ms})
    except Exception:
        pass


def _note_decided(bid: str, pids: list[str]) -> None:
    now = time.time()
    d = _decided.setdefault(bid, {})
    for p in pids:
        d[p] = now


def beat(b: dict, plan: dict, body: dict, *, dry: bool = False) -> dict:
    """The child's heartbeat: kept in memory every cycle, written as a health row at most every HEARTBEAT_ROW_S (an error, or a change of ok, at once)."""
    now = time.time()
    errors = [str(e)[:500] for e in (body.get("errors") or []) if e][:10]
    ok = not errors and body.get("ok", True) is not False
    ms = _num(body.get("ms"))
    bid = b["id"]
    if dry:
        tok = str(body.get("token") or "")
        with _lock:
            t = _tests.get(bid)
            if t and t.get("token") == tok:
                t["heartbeat"] = True
        return {"ok": True}
    prev = _beats.get(bid) or {}
    same = prev.get("plan") == plan["id"]
    if body.get("progress"):
        if same:
            prev["alive_at"] = now
        else:
            _beats[bid] = {"at": None, "alive_at": now, "plan": plan["id"], "ok": True, "errors": [], "row_at": 0.0,
                           "meta_at": 0.0, "n_err": 0}
        return {"ok": True}
    m = {"at": now, "alive_at": now, "plan": plan["id"], "cycle": body.get("cycle"), "ms": ms, "ok": ok,
         "errors": errors, "row_at": prev.get("row_at", 0.0) if same else 0.0,
         "meta_at": prev.get("meta_at", 0.0) if same else 0.0,
         "n_err": (prev.get("n_err", 0) + 1) if errors else 0}
    _beats[bid] = m
    if ok != prev.get("ok", True) or errors != (prev.get("errors") or []) or now - m["row_at"] >= HEARTBEAT_ROW_S:
        health_row(bid, plan["id"], "service", ok, "; ".join(errors) or f"cycle {body.get('cycle')}", ms)
        m["row_at"] = now
    if now - m["meta_at"] >= HEARTBEAT_ROW_S:
        _meta(plan, beat_at=now, decided={k: v for k, v in (_decided.get(bid) or {}).items()})
        m["meta_at"] = now
    return {"ok": True}


def _last_beat(bid: str, plan: dict | None) -> float | None:
    """When the service last finished a cycle (its heartbeat)."""
    m = _beats.get(bid)
    if m and plan and m.get("plan") == plan["id"] and m.get("at"):
        return m["at"]
    return _num(((plan or {}).get("meta") or {}).get("beat_at"))


def _alive_at(bid: str, plan: dict | None) -> float | None:
    m = _beats.get(bid)
    last = _last_beat(bid, plan)
    if m and plan and m.get("plan") == plan["id"] and m.get("alive_at"):
        return max(last or 0.0, m["alive_at"])
    return last


def health(b: dict, *, plan: Any = False, draft: Any = False) -> dict:
    """The indicator: {state, mode, words, dot, last_cycle_at, next_at, cadence_s, errors, restarts, verify, open_tasks, notices}."""
    bid = b["id"]
    plan = active_plan(bid) if plan is False else plan
    draft = draft_plan(bid) if draft is False else draft
    now = time.time()
    st, mode, notes = "off", None, []
    if plan:
        mode, notes = mode_of(b, plan)
    p = _procs.get(bid)
    svc = ((plan or {}).get("meta") or {}).get("service") or {}
    last = _last_beat(bid, plan)
    cad = (plan or {}).get("cadence_s") or CADENCE_DEFAULT_S
    m = _beats.get(bid) or {}
    waits_pos = bool(not plan and draft and draft["status"] == "gated" and waits_for_positions(b, draft))
    if not plan:
        st = ("building" if _building(bid) or _asks_member(bid) else "off") \
            if draft and draft["status"] == "building" else \
            "ready" if waits_pos else "gated" if draft else "off"
    elif (db.business(bid) or b).get("status") in ("budget", "resources"):
        st = "held_business"
        notes = [WORDS["notice_held_business"].format(status=(db.business(bid) or b)["status"]), *notes]
    elif plan["status"] == "held":
        st = "held"
    elif plan["status"] == "paused":
        st = "paused"
    elif plan["status"] == "stale":
        st = "stale"
    elif p and _alive(p):
        if last is None or last < p["started"]:
            st = "starting"
        elif now - max(last, _alive_at(bid, plan) or 0.0) > _stale_after(cad):
            st = "down"
        elif m.get("errors") or (_num((((plan.get("meta") or {}).get("verify")) or {}).get("mismatch")) or 0) or \
                _restarts_last_hour(svc, now) >= 2:
            st = "degraded"
        else:
            st = "ok"
    elif mode is None:
        st = "gated"
    elif svc.get("next_start_at") and svc.get("state") == "crashed":
        st = "down"
    else:
        st = "ready"
    open_tasks = int((db.q1("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND list='checklist' AND status='open' "
                            "AND ref LIKE 'exit:%'", (bid,)) or {}).get("n") or 0)
    if not plan and draft and (draft.get("meta") or {}).get("test_wait") and not _building(bid):
        notes.append(WORDS["next_test_wait"].format(seq=draft["seq"]))
    elif draft and not _building(bid) and (
            (draft.get("meta") or {}).get("gate_wait") or (_ungated(b, draft) and not _asks_member(bid))):
        notes.append(_gate_wait_words(b, draft))
    if (plan or waits_pos) and not open_positions_count(bid) and st == "ready":
        notes.append(WORDS["notice_no_positions"] if plan else WORDS["notice_first_position"])
    late = _unsettled(bid, plan, now)
    vq = venue_quiet(bid, plan, now) if plan and st in ("ok", "degraded") else None
    if vq and vq["kind"] == "held":
        st = "degraded"
        notes.append(WORDS["notice_venue_quiet"].format(since=_when(vq["since"]), n=vq["n"],
                                                        every=every_words(min(cad, VENUE_RECHECK_MAX_S))))
        late = [r for r in late if r["checked"]]
    if late:
        notes.append(WORDS["notice_unsettled"].format(n=len(late), age=every_words(
            round(now - min(float(r["ts"]) for r in late)))))
    pmb = _num(((plan or {}).get("plan") or {}).get("memory_mb"))
    most = _op_max_mb() if pmb else None
    if most and pmb > most:
        notes.append(WORDS["notice_memory_over"].format(mb=int(pmb), most=most))
    dc = ((plan or {}).get("meta") or {}).get("data_check")
    if isinstance(dc, dict) and dc.get("ok") is False and \
            (st not in ("held", "paused", "held_business", "stale") or (st == "stale" and data_wait(plan))):
        st = "degraded" if st == "ok" else st
        k = _data_notice(plan, dc)
        if not any(n.startswith(WORDS[k].split("(")[0]) for n in notes):
            notes.append(WORDS[k].format(why=dc.get("words") or ""))
    du = ((plan or {}).get("meta") or {}).get("data_undecided")
    if isinstance(du, dict) and du.get("since") and not (isinstance(dc, dict) and dc.get("ok") is False) and \
            st not in ("held", "paused", "held_business", "stale"):
        notes.append(WORDS["notice_data_unchecked"].format(since=_when(du["since"]), why=du.get("why") or "—"))
    words = WORDS_UI["health"].get(st, st)
    if vq and vq["kind"] == "held" and st == "degraded":
        words = WORDS_UI["health_venue"]
    bb = db.business(bid) or b
    if plan and not flag_data_on(bb) and should_run(bb, plan)[0]:
        notes.insert(0, WORDS["notice_data_off"])
        words += WORDS_UI["while_paused"] if st in SELLING_STATES else ""
    return {"state": st, "mode": mode, "words": words, "dot": WORDS_UI["dot"].get(st, "grey"),
            "last_cycle_at": last, "next_at": (last + cad) if last and st in ("ok", "degraded") else None,
            "cadence_s": cad if plan else None, "verify_s": (plan or {}).get("verify_s"),
            "errors": m.get("errors") or [], "restarts": _restarts_last_hour(svc, now),
            "crashes": int(svc.get("crashes") or 0), "last_error": svc.get("last_error") or "",
            "verify": ((plan or {}).get("meta") or {}).get("verify"), "open_tasks": open_tasks, "notices": notes,
            "venue_quiet": vq,
            "plan": {"id": plan["id"], "seq": plan["seq"], "status": plan["status"]} if plan else None}


SELLING_STATES = ("starting", "ok", "degraded", "down")


def paused_said(b: dict, *, tail: bool = False) -> str:
    try:
        plan = active_plan(b["id"])
        n = open_positions_count(b["id"]) if plan else 0
        if not n or not should_run(db.business(b["id"]) or b, plan)[0]:
            return ""
        sells = WORDS["paused_sells"]["one" if n == 1 else "many"].format(n=n)
        return sells if tail else WORDS["paused_said"].format(sells=sells)
    except Exception:
        return ""


def open_positions_count(bid: str) -> int:
    return int((db.q1(f"SELECT COUNT(*) n FROM positions WHERE business_id=? AND status IN "
                      f"({','.join('?' * len(OPEN_POS))}) AND gone_at IS NULL", (bid, *OPEN_POS)) or {}).get("n") or 0)


def _restarts_last_hour(svc: dict, now: float) -> int:
    return sum(1 for t in svc.get("restart_times") or [] if now - float(t) < 3600)


def _stale_after(cadence_s: float) -> float:
    return max(3 * cadence_s, cadence_s + 60.0)


def flag_data_on(b: dict) -> bool:
    from . import flags
    return flags.data_on(b)


def summary(b: dict, open_tasks: list[dict] | None = None) -> dict | None:
    """The business summary's `exit` (the sidebar, Home, the header): one indexed read — None when the business has no exit plan."""
    try:
        bid = b["id"]
        waiting = sum(1 for t in open_tasks or [] if t.get("list") == "checklist" and
                      str(t.get("ref") or "").startswith(TASK_REF))
        shown = (*ACTIVE, "gated", "failed")
        r = db.q1(f"SELECT id, seq, status, cadence_s, instrument_seq, json_extract(meta,'$.service') service, "
                  f"json_extract(meta,'$.beat_at') beat_at, json_extract(meta,'$.data_check.ok') data_ok, "
                  f"json_extract(meta,'$.data_check.live') data_live, json_extract(meta,'$.data_check.kind') data_kind, "
                  f"json_extract(meta,'$.waits_positions') waits_pos, "
                  f"json_extract(policy,'$.policy.settings.missing_reference') missing_ref FROM "
                  f"exit_plans WHERE business_id=? AND status IN ({','.join('?' * len(shown))}) ORDER BY "
                  f"(status IN ('gated','failed')), seq DESC LIMIT 1", (bid, *shown)) \
            if ((b.get("meta") or {}).get(HAS_PLANS)) else None
        if not r and not waiting:
            return None
        st = "off"
        on = bool(b.get("autopilot_exit"))
        if r:
            svc = db.jload(r.get("service"), {}) or {}
            m = _beats.get(bid) or {}
            last = m.get("at") or _num(r.get("beat_at"))
            alive = max(last or 0.0, m.get("alive_at") or 0.0)
            cad = r.get("cadence_s") or CADENCE_DEFAULT_S
            p = _procs.get(bid)
            if r["status"] == "gated" and r.get("waits_pos"):
                st = "ready"
            elif r["status"] in ("gated", "failed"):
                st = "gated"
            elif b.get("status") in ("budget", "resources"):
                st = "held_business"
            elif r["status"] in ("held", "stale", "paused"):
                st = r["status"]
            elif svc.get("blocked"):
                st = "gated"
            elif p and _alive(p):
                st = "ok" if last and last >= p["started"] and time.time() - alive <= _stale_after(cad) else \
                    "starting" if not last or last < p["started"] else "down"
            elif svc.get("state") == "crashed":
                st = "down"
            else:
                st = "ready"
        not_runnable = on and st == "gated" and open_positions_count(bid) > 0
        bad = bool(r) and r.get("data_ok") == 0
        stale = bad and st not in ("gated", "held", "paused", "stale", "held_business")
        wait = bad and st not in ("gated", "held", "paused", "held_business") and not r.get("data_live") and \
            r["status"] in ("ready", "running", "stale") and waits_by_policy(r.get("missing_ref"))
        stale_data = ((on and stale) or wait) and open_positions_count(bid) > 0
        attn = (on and st in ("down", "held")) or not_runnable or stale_data or waiting > 0
        reason = ""
        if on and st in ("down", "held"):
            reason = WORDS_UI["health"][st]
        elif not_runnable:
            blocked = (db.jload(r.get("service"), {}) or {}).get("blocked") if r else ""
            reason = WORDS_UI["not_runnable_why"].format(why=blocked.rstrip(".")) if blocked else \
                WORDS_UI["not_runnable"]
        elif stale_data:
            unchecked = r.get("data_kind") == "unchecked"
            reason = WORDS_UI["live_short" if r.get("data_live") else
                              ("data_unchecked_wait" if unchecked else "data_wait") if wait else
                              "data_unchecked" if unchecked else "data_stale"]
        elif waiting:
            reason = WORDS_UI["waiting"]["one" if waiting == 1 else "many"].format(n=waiting)
        words = WORDS_UI["health"].get(st, st)
        if r and st in SELLING_STATES and not flag_data_on(b):
            words += WORDS_UI["while_paused"]
        return {"state": st, "words": words, "dot": WORDS_UI["dot"].get(st, "grey"),
                "autopilot_exit": int(on), "waiting": waiting, "attention": attn, "reason": reason,
                "plan": r["seq"] if r else None}
    except Exception:
        return None



def consent_record(b: dict | None) -> dict | None:
    c = ((b or {}).get("meta") or {}).get(CONSENT_KEY)
    return c if isinstance(c, dict) and int(c.get("version") or 0) >= EXIT_CONSENT_BASE else None


def scope_now(b: dict) -> list[str]:
    """What the dialog lists: `content` (the listings' titles, texts and pictures) only when an exit plan of the business puts them there."""
    return [*EXIT_SCOPE, *(("content",) if _puts_content(b) else ())]


def consent_version(b: dict) -> int:
    return EXIT_CONSENT_VERSION if _puts_content(b) else EXIT_CONSENT_BASE


def _puts_content(b: dict) -> bool:
    if not (b.get("meta") or {}).get(HAS_PLANS):
        return False
    from . import exit_content
    return exit_content.wanted(b)


def _switch_line(b: dict, mode: Any = False) -> tuple[str, bool]:
    if not b.get("autopilot_exit"):
        return WORDS_UI["switch_off"], False
    try:
        act = active_plan(b["id"])
        if mode is False:
            mode = mode_of(b, act)[0] if act else None
        if mode == "auto":
            return WORDS_UI["switch_on"], False
        if mode == "checklist" and act:
            if act["status"] == "stale":
                return WORDS_UI["switch_on_stale"], True
            g = gate_of(b, act)
            if g["failing"]:
                return WORDS_UI["switch_on_checklist"].format(wait=items_words(g["failing"])), True
        return WORDS_UI["switch_on_none"], True
    except Exception:
        return WORDS_UI["switch_on"], False


def consent_view(b: dict, *, mode: Any = False) -> dict:
    """The dialog's content (the Execute tab, Settings): what the service may do, what it never does, the one OK; its `version` and `scope` come back in the PATCH."""
    w = WORDS_UI["consent"]
    on = bool(b.get("autopilot_exit"))
    rec = consent_record(b)
    line, waits = _switch_line(b, mode)
    return {"title": w["title"], "intro": w["intro"], "items": [{"key": k, "text": w["scope"][k]} for k in scope_now(b)],
            "never": w["never"], "ok": w["ok"], "cancel": w["cancel"], "off_note": w["off_note"],
            "on": on, "consent": rec, "version": consent_version(b), "scope": scope_now(b),
            "patch": f"businesses/{b['id']}", "label": WORDS_UI["switches"]["exit"],
            "alias": WORDS_UI["switches"]["exit_alias"], "line": line, "waits": waits,
            "tip": WORDS_UI["switch_tip"],
            "state": WORDS_UI["switch_state"]["on" if on else "off"].format(label=WORDS_UI["switches"]["exit"]),
            "flip_tip": WORDS_UI["switch_off_tip" if on else "switch_on_tip"],
            "off_said": WORDS["said_off"], "link": tab_link(b["id"]), "link_label": WORDS_UI["open_tab"],
            "link_tip": WORDS_UI["open_tab_tip"],
            "enter_label": WORDS_UI["switches"]["enter"]}


def switch_words(b: dict) -> dict:
    """Settings' Autopilot card (business.js; GET businesses/<id> → autopilot_words): the two switches' names and the purchase / enter switch's state — the exit one draws itself from consent_view."""
    S, st = WORDS_UI["switches"], WORDS_UI["switch_state"]
    return {"enter": S["enter"], "enter_state": st["on" if b.get("autopilot") else "off"].format(label=S["enter"]),
            "exit": S["exit"], "exit_alias": S["exit_alias"]}


def check_patch(b: dict, body: dict, who: str) -> None:
    """PATCH businesses/<id> {autopilot_exit}: on — the member's alone, with the dialog's consent (exactly what it listed), not in demo mode, a plan that includes it; off — the member or their agent."""
    on = bool(body.get("autopilot_exit"))
    if not on or b.get("autopilot_exit"):
        if on and body.get("autopilot_exit_consent") is not None and not caller.is_member(who):
            raise HTTPException(403, WORDS["consent_member"].format(name=b["name"], who=who[:1].upper() + who[1:]))
        return
    from . import demo, tier
    if demo.on():
        raise HTTPException(409, WORDS["consent_demo"])
    if tier.capability("autopilot") is False:
        raise HTTPException(403, WORDS["consent_plan"])
    if not caller.is_member(who):
        raise HTTPException(403, WORDS["consent_member"].format(name=b["name"], who=who[:1].upper() + who[1:]))
    try:
        ver = int(body.get("autopilot_exit_consent") or 0)
    except (TypeError, ValueError):
        ver = 0
    if ver < consent_version(b):
        raise HTTPException(422, {"errors": [WORDS["consent_needed"].format(v=consent_version(b))],
                                  "consent": consent_view(b)})
    sent = body.get("autopilot_exit_scope")
    if not isinstance(sent, list) or [str(x) for x in sent] != scope_now(b):
        raise HTTPException(409, WORDS["consent_scope"])


def on_patch(b_old: dict, on_now: bool, body: dict, who: str) -> str | None:
    """After the write: the consent recorded (on) or dropped (off), the robots' manual rewritten; the toast's words."""
    bid = b_old["id"]
    changed = bool(on_now) != bool(b_old.get("autopilot_exit"))
    if on_now and caller.is_member(who) and body.get("autopilot_exit_consent") is not None:
        sent = body.get("autopilot_exit_scope")
        had = (consent_record(b_old) or {}).get("scope") or []
        scope = [k for k in scope_now(b_old) if k in EXIT_SCOPE or k in had or isinstance(sent, list) and k in sent]
        db.merge_meta(bid, **{CONSENT_KEY: {"version": EXIT_CONSENT_VERSION if "content" in scope else EXIT_CONSENT_BASE,
                                            "at": time.time(), "by": who,
                                            "scope": scope}})
        if "content" in scope:
            from . import exit_content
            exit_content.put_question_away(bid, "yes")
    elif not on_now:
        if changed and _puts_content(b_old):
            from . import exit_content
            exit_content.put_question_away(bid, "off")
        with db._write_lock:
            bb = db.business(bid) or {}
            meta = dict(bb.get("meta") or {})
            if meta.pop(CONSENT_KEY, None) is not None:
                db.update_business(bid, meta=meta)
    if changed:
        events.emit("supervisor", (WORDS["event_on"].format(who=who, scope=", ".join(scope_now(b_old))) if on_now else
                                   WORDS["event_off"].format(who=who)), business_id=bid)
        db.journal_record("exit", f"switch:{bid}", "on" if b_old.get("autopilot_exit") else "off",
                          "on" if on_now else "off", business_id=bid, why=f"by {who}")
        events.state(bid, "exit")
    if not changed:
        return None
    if not on_now:
        return WORDS["said_off"]
    b = db.business(bid) or b_old
    plan = active_plan(bid)
    g = gate_of(b, plan) if plan else {"result": "none", "failing": []}
    if g["result"] == "pass":
        return WORDS["said_on"]
    why = items_words(g["failing"]) if g["failing"] else "no exit plan has passed it yet"
    return WORDS["said_on_gate"].format(why=why)


def robot_rule(b: dict) -> str:
    return WORDS["rule_on" if b.get("autopilot_exit") else "rule_off"]


def robot_consent(b: dict) -> dict:
    """`hcb whoami` → autopilot_exit_consent."""
    rec = consent_record(b)
    return {"on": bool(b.get("autopilot_exit")), "autopilot_exit": "ON" if b.get("autopilot_exit") else "OFF",
            **({"given": f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(rec['at']))} by {rec.get('by')}",
                "scope": rec.get("scope")} if rec else {}), "rule": robot_rule(b)}



_procs: dict[str, dict] = {}
_stopping: set[str] = set()
_bg: dict[str, Any] = {"thread": None, "last": 0.0}
_tests: dict[str, dict] = {}


def _alive(p: dict) -> bool:
    try:
        return p["proc"].poll() is None
    except Exception:
        return False


def live(bid: str) -> bool:
    p = _procs.get(bid)
    return bool(p and _alive(p))


def log_path(bid: str) -> pathlib.Path:
    if not re.match(r"^[A-Za-z0-9_.-]{1,80}$", bid):
        raise ValueError("bad business id")
    return config.HOME / LOG_DIR / bid / "service.log"


def _open_log(bid: str):
    p = log_path(bid)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if p.is_file() and p.stat().st_size > LOG_MAX_BYTES:
            os.replace(p, p.with_suffix(".log.1"))
    except OSError:
        pass
    fh = os.fdopen(os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), "ab")
    fh.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} started by the app ---\n".encode())
    fh.flush()
    return fh


def logs(bid: str, n: int = 200) -> str:
    try:
        with open(log_path(bid), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 200_000))
            text = fh.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""
    from . import vault
    return vault.scrub("\n".join(text.splitlines()[-max(1, min(int(n), 2000)):]))


def child_env(b: dict, *, extra: dict | None = None) -> dict:
    """The repricer's environment: a collector's (scheduler_scripts._env — the same trust), with its own identity (HCB_SCRIPT exit:<bid>) and no robot run."""
    from . import scheduler_scripts
    env = scheduler_scripts._env(b)
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join([root, *[x for x in (env.get("PYTHONPATH") or "").split(os.pathsep)
                                                 if x and x != root]])
    env.update({"HCB_SCRIPT": f"{SCRIPT_PREFIX}{b['id']}", "HCB_RUN": "", "PYTHONUNBUFFERED": "1",
                "HCB_EXIT_MIN_CADENCE_S": str(cadence_min_s())})
    env.update(extra or {})
    return env


def _svc(plan: dict) -> dict:
    return dict(((plan.get("meta") or {}).get("service")) or {})


def _set_svc(plan: dict, **kv: Any) -> dict:
    s = _svc(plan_by_id(plan["id"]) or plan)
    s.update(kv)
    _meta(plan, service=s)
    return s


def should_run(b: dict | None, plan: dict | None) -> tuple[bool, str]:
    W = WORDS["why"]
    if b and not plan:
        d = draft_plan(b["id"])
        if d and d["status"] in ("gated", "failed"):
            return False, W["draft_gate"].format(seq=d["seq"], items=", ".join(
                map(str, gate_of(b, d)["failing"])) or "—")
    if not b or not plan:
        return False, W["no_plan"]
    if b.get("status") == "archived":
        return False, W["archived"]
    if b.get("status") in ("budget", "resources"):
        return False, W["held_business"].format(status=b["status"])
    if plan["status"] in ("paused", "held", "retired", "failed", "building", "gated"):
        return False, W["plan_status"].format(seq=plan["seq"], status=plan["status"])
    mode, _ = mode_of(b, plan)
    if mode is None:
        return False, W["gate"]
    if not open_positions_count(b["id"]):
        return False, W["no_positions"]
    return True, ""


def _reap_orphan(bid: str, plan: dict) -> bool:
    pid = _svc(plan).get("pid")
    if not pid:
        return False
    with _lock:
        p = _procs.get(bid)
        if p and p["proc"].pid == pid:
            return False
    try:
        env = open(f"/proc/{int(pid)}/environ", "rb").read().split(b"\0")
    except (OSError, ValueError):
        return False
    if f"HCB_SCRIPT={SCRIPT_PREFIX}{bid}".encode() not in env:
        return False
    try:
        os.killpg(int(pid), signal.SIGTERM)
    except OSError:
        return False
    events.emit("system", WORDS["orphan"].format(pid=pid), business_id=bid)
    return True


def _svc_ok(plan: dict, body: dict) -> bool:
    rec = _svc(plan).get("token")
    return not rec or str(body.get("svc") or "") == rec


def lease_name(bid: str) -> str:
    return f"exit-{bid}"


def lease_need(bid: str, cap: int) -> int:
    from . import ram
    try:
        need = ram.estimate(ram.op_key(bid, "service", lease_name(bid))).get("need")
    except Exception:
        need = None
    return int(min(cap, max(LEASE_FLOOR_MB * 1_000_000, int(need or 0))))


def start(b: dict, plan: dict, *, why: str = "") -> bool:
    """Start the business's service under one memory lease held for its life — it reserves the service's measured need (lease_need), its cap the plan's memory_mb."""
    bid = b["id"]
    with _lock:
        if live(bid):
            return True
    from . import ram
    mb = int(((plan.get("plan") or {}).get("memory_mb")) or MEMORY_DEFAULT_MB)
    most = _op_max_mb()
    cap = max(MEMORY_MIN_MB, min(mb, MEMORY_MAX_MB, *([most] if most else []))) * 1_000_000
    got = ram.lease(business_id=bid, kind="service", name=lease_name(bid), command="python -m bizbuilder.exit_child",
                    expect=lease_need(bid, cap), cap=cap)
    if "op" not in got:
        wait = float(got.get("retry_after") or 30)
        if got.get("ticket"):
            ram.cancel(got["ticket"])
        _set_svc(plan, state="waiting", next_start_at=time.time() + wait,
                 last_error=f"waiting for memory: {got.get('why') or got.get('gave_up') or got.get('too_big') or ''}")
        return False
    op = got["op"]
    fh = _open_log(bid)
    argv = [sys.executable, "-m", "bizbuilder.exit_child", bid]
    try:
        from . import ram_cgroup
        leaf = op.cgroup_path
        if leaf is not None:
            argv = ram_cgroup.wrap(argv, False, leaf)
    except Exception:
        pass
    _reap_orphan(bid, plan_by_id(plan["id"]) or plan)
    token = _sha(f"{bid}{time.time()}{os.getpid()}{os.urandom(8).hex()}")[:24]
    with _lock:
        if live(bid):
            fh.close()
            ram.finish(op, None, outcome="stopped", reason="started twice")
            return True
        _orphan_acts(bid, plan["id"])
        _set_svc(plan, token=token)
        try:
            proc = subprocess.Popen(argv, cwd=b["folder"], env=child_env(b, extra={"HCB_EXIT_SVC_TOKEN": token}),
                                    stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        except OSError as e:
            fh.close()
            ram.finish(op, None, outcome="failed", reason=str(e))
            _retry_later(b, plan, f"cannot start: {e}")
            return False
        ram.started(op, proc.pid)
        _procs[bid] = {"proc": proc, "op": op, "log": fh, "started": time.time(), "plan": plan["id"],
                       "token": token, "log_at": 0.0}
    now = time.time()
    _set_svc(plan, state="starting", pid=proc.pid, last_start=now, next_start_at=None)
    if plan["status"] in ("ready",):
        _move(plan, "running", why or "the service started")
    events.emit("system", f"exit service of plan #{plan['seq']} started" + (f" ({why})" if why else ""),
                business_id=bid)
    return True


def _end(bid: str, *, reason: str, grace: float = STOP_GRACE_S, outcome: str | None = "stopped") -> int | None:
    """Stop the child's process group (SIGTERM, SIGKILL after `grace`) and give its memory back — its exit code."""
    with _lock:
        p = _procs.pop(bid, None)
    if not p:
        return None
    proc = p["proc"]
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    code = proc.poll()
    try:
        p["log"].close()
    except (OSError, AttributeError):
        pass
    try:
        _orphan_acts(bid, p.get("plan"))
    except Exception:
        pass
    from . import ram
    try:
        ram.finish(p["op"], code, outcome=outcome, reason=reason)
    except Exception:
        pass
    _beats.pop(bid, None)
    return code


def _orphan_acts(bid: str, plan_id: Any) -> int:
    rows = db.q("SELECT id FROM exit_prices WHERE business_id=? AND status='sent' AND mode='auto' AND kind IN "
                "('list','reprice','order','accept','cancel','closeout')", (bid,))
    lost = db.q("SELECT id FROM exit_prices WHERE business_id=? AND status='sent' AND mode='auto' AND kind='revise'",
                (bid,))
    if lost:
        from . import exit_content
        exit_content.lost([r["id"] for r in lost])
    if not rows:
        return 0
    db.x(f"UPDATE exit_prices SET status='unknown' WHERE status='sent' AND id IN ({','.join('?' * len(rows))})",
         [r["id"] for r in rows])
    health_row(bid, plan_id, "watchdog", False, WORDS["orphan_acts"].format(n=len(rows)))
    events.state(bid, "exit")
    return len(rows)


def stop_business(bid: str, reason: str) -> None:
    """An archive, a delete: the service stops (it is not a crash) — never DATA off (orchestrator.pause): the positions held go on being sold."""
    try:
        with _lock:
            _stopping.add(bid)
        _end(bid, reason=reason)
        plan = active_plan(bid)
        if plan:
            _set_svc(plan, state="stopped", pid=None, last_error=reason)
            if plan["status"] == "running":
                _move(plan, "ready", reason)
    except Exception as e:
        events.emit("error", f"the exit service could not be stopped cleanly: {type(e).__name__}: {e}",
                    business_id=bid)
    finally:
        with _lock:
            _stopping.discard(bid)


def stop_all() -> None:
    """The app stops: every service with it (the first pass after the start starts them again)."""
    for bid in list(_procs):
        try:
            _end(bid, reason="the app stopped", grace=2.0)
        except Exception:
            pass


def _backoff(n: int) -> float:
    return float(min(BACKOFF_MAX, BACKOFF_MIN * (2 ** max(0, n - 1))))


def _retry_later(b: dict, plan: dict, err: str, *, crashes: int | None = None) -> None:
    """It ended by itself (or could not start, or the watchdog stopped it): restarted after the backoff — or held after HOLD_AFTER_CRASHES in a row (one member question, the attention)."""
    svc = _svc(plan_by_id(plan["id"]) or plan)
    crashes = int(svc.get("crashes") or 0) + 1 if crashes is None else crashes
    now = time.time()
    if crashes >= HOLD_AFTER_CRASHES:
        _set_svc(plan, state="crashed", crashes=crashes, pid=None, next_start_at=None, last_error=err[:500])
        _move(plan, "held", f"{crashes} crashes in a row")
        _ask_held(b, plan, crashes, err)
        events.emit("error", f"exit service: held after {crashes} crashes in a row — {err[:300]}", business_id=b["id"])
        return
    times = [t for t in svc.get("restart_times") or [] if now - float(t) < 3600]
    _set_svc(plan, state="crashed", crashes=crashes, pid=None, next_start_at=now + _backoff(crashes),
             last_error=err[:500], restart_times=[*times, now])
    health_row(b["id"], plan["id"], "watchdog", False, f"{err[:300]} — restarted in {int(_backoff(crashes))} s")
    events.emit("error", f"exit service: {err[:300]} — restarted in {int(_backoff(crashes))} s", business_id=b["id"])


MEMORY_STOPS = ("yielded", "killed_pressure")
YIELD_RESTART_S = 10.0


def _gave_back(b: dict, plan: dict, why: str) -> None:
    now = time.time()
    _set_svc(plan, state="stopped", pid=None, next_start_at=now + YIELD_RESTART_S, last_error="")
    words = WORDS["gave_back"].format(s=int(YIELD_RESTART_S))
    health_row(b["id"], plan["id"], "service", True, (words + (f" ({why[:200]})" if why else ""))[:500])
    events.emit("supervisor", f"exit service: {words}", business_id=b["id"])


def _crashed(b: dict, plan: dict, code: int | None) -> None:
    svc = _svc(plan)
    started = float(svc.get("last_start") or time.time())
    crashes = 1 if time.time() - started >= STABLE_S else int(svc.get("crashes") or 0) + 1
    err = f"it exited (code {code})" if code is not None else "it ended"
    tail = [x for x in logs(b["id"], 8).strip().splitlines() if x.strip()]
    if tail:
        err += f": {tail[-1][:300]}"
    _retry_later(b, plan, err, crashes=crashes)


def _ask_held(b: dict, plan: dict, n: int, err: str) -> None:
    from . import orchestrator
    ref = f"exit-plan:{plan['id']}"
    if db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND status='open' AND ref=?",
             (b["id"], ref)):
        return
    tid = orchestrator.ask(b["id"], WORDS["held_title"].format(name=b["name"], n=n),
                           WORDS["held_body"].format(n=n, err=err[:500]),
                           [WORDS["opt_restart"], WORDS["opt_rebuild"], WORDS["opt_keep"]],
                           [{"title": WORDS_UI["tab"], "url": tab_link(b["id"])}], category=CATEGORY, ref=ref)
    db.notify(b["id"], "error", WORDS["held_bell"].format(name=b["name"], n=n), task_id=tid)


def answer_hook(task: dict, answer: str) -> bool:
    if task.get("category") == CATEGORY and str(task.get("ref") or "").startswith("exit-act:"):
        return _unknown_sale_answer(task, answer)
    if task.get("category") == CATEGORY and task.get("ref") == "exit-content-consent":
        from . import exit_content
        return exit_content.answered(task, answer)
    if task.get("category") != CATEGORY or not str(task.get("ref") or "").startswith("exit-plan:"):
        return False
    bid = task.get("business_id")
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, updated_at=? WHERE id=?",
             (time.time(), task.get("id")))
        events.state(bid, "tasks")
        return True
    plan = plan_by_id(str(task["ref"]).split(":", 1)[1])
    b = db.business(bid) if bid else None
    if not plan or not b:
        return True
    opts = [WORDS["opt_restart"], WORDS["opt_rebuild"], WORDS["opt_keep"]]
    a, why = _typed_option(b, task, answer, opts, WORDS["about_held"])
    if not a:
        _ask_again(b, task, answer, why, _held_words())
        events.state(bid, "exit")
        return True
    plan = plan_by_id(plan["id"]) or plan
    if a == WORDS["opt_restart"]:
        _set_svc(plan, crashes=0, state="stopped", next_start_at=None)
        if plan["status"] in ("held", "paused"):
            _move(plan, "ready", f"started again by {who}")
        events.emit("supervisor", WORDS["restarted"].format(why=f"the member's answer to #{task.get('id')}"),
                    business_id=bid)
    elif a == WORDS["opt_rebuild"]:
        try:
            queue_build(b, steer=f"The exit service crashed repeatedly: {(_svc(plan).get('last_error') or '')[:400]}",
                        who=who, member=True)
        except Refused as e:
            db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, updated_at=? WHERE "
                 "id=?", (time.time(), task.get("id")))
            db.notify(bid, "info", e.words, task_id=task.get("id"))
            events.state(bid, "tasks")
    elif a == WORDS["opt_keep"]:
        if plan["status"] == "held":
            _move(plan, "paused", f"kept stopped by {who}")
    events.state(bid, "exit")
    return True


def _typed_option(b: dict, task: dict, answer: Any, options: list[str], about: str) -> tuple[str, str]:
    said = str(answer or "").strip()
    if said in options:
        return said, ""
    from . import instrument
    try:
        dec = instrument.read_typed(b, task, said, options, about=about)
    except Exception:
        dec = None
    if not dec or dec[0] != "option" or dec[1] not in options:
        return "", str(dec[1] or "") if dec and dec[0] == "ask" else ""
    db.notify(b["id"], "info", WORDS["typed_read"].format(name=b["name"], said=said[:300], option=dec[1]),
              task_id=task.get("id"))
    events.emit("supervisor", f"the member's typed answer to the exit question #{task.get('id')} was read as "
                              f"“{dec[1]}”: {said[:300]}", business_id=b["id"])
    return dec[1], ""


def _ask_again(b: dict, task: dict, answer: Any, why: str, how: str) -> None:
    db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, updated_at=? WHERE id=?",
         (time.time(), task.get("id")))
    why = str(why or "").strip()
    db.notify(b["id"], "info", WORDS["typed_again"].format(name=b["name"], said=str(answer or "").strip()[:300],
                                                           why=f" ({why[:300]})" if why else "", how=how),
              task_id=task.get("id"))
    events.state(b["id"], "tasks")


def _ask_unknown_sale(b: dict, r: dict) -> None:
    from . import orchestrator
    ref = f"exit-act:{r['id']}"
    if db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='question' AND ref=?", (b["id"], ref)):
        return
    p = next((x for x in open_positions(b) if x["id"] == r["position_id"]), None) or {}
    item = str(p.get("title") or p.get("key") or r.get("key") or r["position_id"])[:120]
    venue = r.get("venue") or WORDS["task_venue_default"]
    title = WORDS["unk_sale_title"].format(qty=_plain(r.get("qty")), item=item, price=money(r.get("price")), venue=venue)
    opts = [WORDS["opt_sold"], *(_fill_option(f) for f in _sale_fills(b["id"], r)), WORDS["opt_not_sold"]]
    tid = orchestrator.ask(b["id"], title, WORDS["unk_sale_body"].format(id=r["id"], when=_when(r["ts"]),
                                                                         qty=_plain(r.get("qty")), venue=venue),
                           opts, [{"title": WORDS_UI["tab"], "url": tab_link(b["id"])}], category=CATEGORY,
                           ref=ref)
    db.notify(b["id"], "info", title, task_id=tid)


def _sale_fills(bid: str, r: dict) -> list[dict]:
    """The fills an unknown sale may be (_untied_fills, its quantity at most) — offered to the member by name."""
    return [f for f in _untied_fills(bid, r, limit=10) if (_num(f["qty"]) or 0.0) <= (_num(r.get("qty")) or 0.0) + 1e-9][:3]


def _fill_option(f: dict) -> str:
    d = db.jload(f.get("data"), {}) or {}
    return WORDS["opt_sold_fill"].format(fill=str(d.get("fill_id") or f["id"])[:60], qty=_plain(_num(f["qty"])),
                                         price=money(_num(f["price"])), when=_when(f["ts"]))


def _act_of(task: dict) -> dict | None:
    return db.q1("SELECT * FROM exit_prices WHERE id=? AND business_id=?",
                 (str(task.get("ref") or "").split(":", 1)[-1], task.get("business_id")))


def _unknown_sale_answer(task: dict, answer: str) -> bool:
    bid = task.get("business_id")
    who = task.get("answered_by") or caller.MEMBER
    opts = db.jload(task.get("options"), None) if isinstance(task.get("options"), str) else task.get("options")
    opts = [str(o) for o in (opts or [WORDS["opt_sold"], WORDS["opt_not_sold"]])]
    if not caller.is_member(who):
        db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, updated_at=? WHERE id=?",
             (time.time(), task.get("id")))
        events.state(bid, "tasks")
        return True
    r = _act_of(task)
    b = db.business(bid) if bid else None
    if not r or not b or r["status"] != "unknown":
        if r:
            db.notify(bid, "info", WORDS["act_settled_already"].format(id=r["id"], status=r["status"]),
                      task_id=task.get("id"))
        return True
    a, why = _typed_option(b, task, answer, opts, WORDS["about_sale"])
    r = _act_of(task)
    if not r or r["status"] != "unknown":
        _settled_meanwhile(b, task, r)
        return True
    if not a:
        _ask_again(b, task, answer, why, _sale_words(opts))
        return True
    data = db.jload(r.get("data"), {}) or {}
    data.update(settled_at=time.time(), idem=data.get("idem") or r["id"],
                settled=WORDS["unk_sale_settled"].format(who=caller.third_person(who), answer=a))
    fill = next((f for f in _sale_fills(bid, r) if _fill_option(f) == a), None) \
        if a not in (WORDS["opt_sold"], WORDS["opt_not_sold"]) else None
    if a not in (WORDS["opt_sold"], WORDS["opt_not_sold"]) and not fill:
        db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, updated_at=? WHERE "
             "id=?", (time.time(), task.get("id")))
        db.notify(bid, "info", _sale_words([WORDS["opt_sold"], WORDS["opt_not_sold"]]), task_id=task.get("id"))
        events.state(bid, "tasks")
        return True
    if a == WORDS["opt_not_sold"]:
        data.update(error=data["settled"], resend=True)
    elif fill:
        data["settled_by"] = fill["id"]
    from .codex_runner import claim
    if not claim("UPDATE exit_prices SET status=?, data=? WHERE id=? AND business_id=? AND status='unknown'",
                 ("failed" if a == WORDS["opt_not_sold"] else "confirmed", db.jdump(data), r["id"], bid)):
        _settled_meanwhile(b, task, _act_of(task))
        return True
    if fill:
        fd = db.jload(fill.get("data"), {}) or {}
        db.update("exit_prices", "id", fill["id"], {"data": db.jdump({**fd, "idem": str(data["idem"]),
                                                                      "tied_by": who})})
    if a == WORDS["opt_sold"]:
        _book_sale(db.business(bid) or {"id": bid}, {**r, "data": data}, None, None, None)
    events.state(bid, "exit")
    return True


def _settled_meanwhile(b: dict | None, task: dict, r: dict | None) -> None:
    bid = task.get("business_id")
    if r:
        db.notify(bid, "info", WORDS["act_settled_already"].format(id=r["id"], status=r["status"]),
                  task_id=task.get("id"))
    from .codex_runner import claim
    how = WORDS["act_late_answer"].format(status=r["status"]) if r else WORDS["act_position_closed"]
    if claim("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status IN ('open','answered')",
             (WORDS["act_question_settled"].format(how=how)[:500], time.time(), task.get("id"))):
        events.state(bid, "tasks")
    events.state(bid, "exit")


def _sale_words(options: list | None = None) -> str:
    return WORDS["unk_sale_answer"].format(opts=" · ".join(f"“{o}”" for o in (options or [WORDS["opt_sold"],
                                                                                         WORDS["opt_not_sold"]])))


def _held_option(answer: Any) -> str:
    from . import instrument
    try:
        return instrument.named_option(answer, [WORDS["opt_restart"], WORDS["opt_rebuild"], WORDS["opt_keep"]])
    except Exception:
        return ""


def _held_words() -> str:
    return WORDS["held_answer"].format(a=WORDS["opt_restart"], b=WORDS["opt_rebuild"], c=WORDS["opt_keep"])


def answer_refusal(t: dict, answer: str) -> str | None:
    if (t or {}).get("category") == CATEGORY and str(t.get("ref") or "").startswith("exit-act:") and \
            t.get("list") == "question":
        r = _act_of(t)
        if r and r["status"] != "unknown":
            return WORDS["act_settled_already"].format(id=r["id"], status=r["status"])
        return None
    if (t or {}).get("category") != CATEGORY or not str(t.get("ref") or "").startswith("exit-plan:") or \
            t.get("list") != "question":
        return None
    if _held_option(answer) == WORDS["opt_rebuild"]:
        b = db.business(t.get("business_id"))
        return (_build_refusal(b, True) or None) if b else None
    return None


def register_hooks(hooks: list) -> None:
    if answer_hook not in hooks:
        hooks.append(answer_hook)


def _unstale(b: dict, plan: dict) -> None:
    if gate_of(b, plan)["stale"]:
        if (plan.get("meta") or {}).get("stale_why") != WORDS["stale_script"]:
            _meta(plan, stale_why=WORDS["stale_script"])
        return
    _move(plan, "running" if live(b["id"]) else "ready", WORDS["unstale"])
    _meta(plan, stale_why=None)
    _data_at.pop(plan["id"], None)
    events.emit("supervisor", WORDS["unstale_said"].format(seq=plan["seq"], n=plan.get("instrument_seq")),
                business_id=b["id"])


def _stale_check(b: dict, plan: dict) -> None:
    why = _is_stale(b, plan)
    if not why:
        if plan["status"] == "stale":
            _unstale(b, plan)
        elif (plan.get("meta") or {}).get("stale_why"):
            _meta(plan, stale_why=None)
        return
    if plan["status"] in ("ready", "running"):
        _move(plan, "stale", why)
        _meta(plan, stale_why=why, data_check=None)
        _data_at.pop(plan["id"], None)
        if not (plan.get("meta") or {}).get("ready_once"):
            return
        events.emit("supervisor", _stale_notice(b, why), business_id=b["id"])
    elif plan["status"] in ("paused", "held") and (plan.get("meta") or {}).get("stale_why") != why:
        _meta(plan, stale_why=why)


def run_pass(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    out = {"checked": 0, "started": 0, "stopped": 0, "crashed": 0, "watchdog": 0, "queued": 0}
    marks = ",".join("?" * len(ACTIVE))
    rows = db.q(f"SELECT DISTINCT business_id FROM exit_plans WHERE status IN ({marks})", ACTIVE)
    bids = {r["business_id"] for r in rows} | set(_procs)
    for bid in sorted(bids):
        try:
            _pass_one(bid, now, out)
        except Exception as e:
            events.emit("error", f"exit service pass: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
    if now - _bg.get("build_last", 0.0) >= BUILD_PASS_S:
        _bg["build_last"] = now
        out["put_away"] = put_away_moot_asks()
        try:
            out["queued"] = build_pass(now)
        except Exception as e:
            events.emit("error", f"exit robot pass: {type(e).__name__}: {str(e)[:300]}")
    if now - _bg.get("retest_last", 0.0) >= RETEST_PASS_S:
        _bg["retest_last"] = now
        try:
            out["retested"] = retest_pass(now)
        except Exception as e:
            events.emit("error", f"exit retest pass: {type(e).__name__}: {str(e)[:300]}")
    return out


def waits_for_positions(b: dict, plan: dict | None) -> bool:
    if not plan:
        return False
    tv = _ev(plan, "test")
    g = plan.get("gate") or {}
    items = g.get("items") or []
    if not tv or tv.get("errors") or tv.get("positions") or not tv.get("heartbeat") or not items:
        return False
    fp = plan_fp(b, plan)
    if tv.get("plan_fp") and tv["plan_fp"] != fp:
        return False
    if g.get("fingerprint") and g["fingerprint"] != fp:
        return False
    return _only_dry_run(g)


def _only_dry_run(g: dict) -> bool:
    items = g.get("items") or []
    if not any(it["n"] == 10 and it["verdict"] == "UNVERIFIED" for it in items):
        return False
    res, _ = result_of([{**it, "verdict": "PASS"} if it["n"] == 10 else it for it in items], g.get("accepted") or [])
    return res != "fail"


def _by_hand(b: dict, plan: dict) -> bool:
    from . import member_asks, member_tasks
    return bool(db.q1("SELECT 1 FROM tasks WHERE business_id=? AND category=? AND ref=? AND created_by=? AND "
                      "status='answered' AND about!='' LIMIT 1",
                      (b["id"], member_asks.EXIT, f"exit-build:{plan['seq']}", member_tasks.BY)))


GATE_LEFT_AFTER_S = 300.0
GATE_WAIT_REPORT_S = 6 * 3600.0
GATE_WAIT_GIVE_UP_S = 24 * 3600.0
_BOOT = time.time()
_adopt_errors: set[int] = set()


def _gate_app_runs(b: dict) -> bool:
    return bool(b) and b.get("status") not in ("archived", "budget", "resources") and flag_data_on(b)


def _ungated(b: dict, plan: dict | None) -> bool:
    if not plan or plan.get("status") not in DRAFT or not plan.get("plan"):
        return False
    tv = _ev(plan, "test")
    if not tv or tv.get("errors") or not tv.get("heartbeat"):
        return False
    fp = plan_fp(b, plan)
    meta = plan.get("meta") or {}
    if meta.get("gate_given_up") == fp:
        return False
    if tv.get("plan_fp") and tv["plan_fp"] != fp:
        return plan["status"] in ("gated", "failed") and _only_dry_run(plan.get("gate") or {}) and \
            not (plan["status"] == "failed" and _by_hand(b, plan))
    g = plan.get("gate") or {}
    judged = bool(g.get("fingerprint")) and g["fingerprint"] == fp
    if judged and plan["status"] == "building" and float(g.get("at") or 0) < float(meta.get("plan_at") or 0):
        judged = False
    return not judged


def _gate_left(b: dict, plan: dict, now: float) -> bool:
    meta = plan.get("meta") or {}
    if meta.get("test_wait") or meta.get("gate_wait") or not _ungated(b, plan):
        return False
    if now - float(plan.get("updated_at") or 0.0) < GATE_LEFT_AFTER_S or now - _BOOT < GATE_LEFT_AFTER_S:
        return False
    try:
        wrote = (pathlib.Path(b["folder"]) / (plan.get("script") or SCRIPT_FILE)).stat().st_mtime
    except OSError:
        wrote = 0.0
    if abs(now - wrote) < GATE_LEFT_AFTER_S:
        return False
    if _building(b["id"]) or _asks_member(b["id"]):
        return False
    from . import orchestrator
    if orchestrator.main_active(b["id"]):
        return False
    return not any(isinstance(e, dict) and (e.get("role") or k) == ROLE and e.get("at")
                   for k, e in ((b.get("meta") or {}).get(orchestrator.UPSTREAM_SIDE) or {}).items())


def _adopt_ungated(now: float) -> int:
    n = 0
    for r in db.q(f"SELECT id, business_id FROM exit_plans WHERE status IN ({','.join('?' * len(DRAFT))}) AND "
                  "json_extract(meta,'$.test') IS NOT NULL AND json_extract(meta,'$.gate_wait') IS NULL AND "
                  "json_extract(meta,'$.test_wait') IS NULL", DRAFT):
        try:
            b = db.business(r["business_id"])
            plan = plan_by_id(r["id"])
            if not b or not plan or not _gate_app_runs(b):
                continue
            if plan["id"] != (draft_plan(b["id"]) or {}).get("id") or not _gate_left(b, plan, now):
                continue
            if _stale_draft(b, plan):
                continue
            changed = (_ev(plan, "test") or {}).get("plan_fp") not in (None, "", plan_fp(b, plan))
            _meta(plan, gate_wait={"why": "left", "at": now, "since": now, "tries": 0,
                                   "detail": WORDS["gate_changed_detail" if changed else "gate_left_detail"]})
            events.emit("supervisor", WORDS["gate_changed" if changed else "gate_left"].format(seq=plan["seq"]),
                        business_id=b["id"])
            events.state(b["id"], "exit")
            n += 1
        except Exception as e:
            if r["id"] not in _adopt_errors:
                _adopt_errors.add(r["id"])
                events.emit("error", f"exit plan {r['id']}: whether its gate was left unrun was not judged: "
                                     f"{type(e).__name__}: {str(e)[:300]}", business_id=r["business_id"])
    return n


def retest_pass(now: float, *, wait: bool = False) -> int:
    n, threads = 0, []
    try:
        _adopt_ungated(now)
    except Exception as e:
        events.emit("error", f"exit retest pass: the drafts left without a gate: {type(e).__name__}: {str(e)[:300]}")
    for r in db.q("SELECT id, business_id FROM exit_plans WHERE status IN ('gated','failed') OR (status IN "
                  "('ready','running') AND json_extract(meta,'$.data_check.live')=1 AND "
                  "json_extract(meta,'$.data_check.ok')=0) OR (status='building' AND "
                  "(json_extract(meta,'$.test_wait') IS NOT NULL OR json_extract(meta,'$.gate_wait') IS NOT NULL))"):
        b = db.business(r["business_id"])
        plan = plan_by_id(r["id"])
        if not b or not plan or b.get("status") in ("archived", "budget", "resources"):
            continue
        live = plan["status"] in ("ready", "running")
        if (live and not b.get("autopilot_exit")) or (not live and not flag_data_on(b)):
            continue
        if not live and _stale_draft(b, plan):
            continue
        tw = ((plan.get("meta") or {}).get("test_wait") or (plan.get("meta") or {}).get("gate_wait")) \
            if not live else None
        if not live and (plan["id"] != (draft_plan(b["id"]) or {}).get("id") or
                         not (tw or waits_for_positions(b, plan))):
            continue
        if (not tw and not open_positions_count(b["id"])) or _building(b["id"]) or b["id"] in _tests:
            continue
        if not live and (plan.get("meta") or {}).get("gate_wait"):
            from . import orchestrator
            if orchestrator.main_active(b["id"]):
                continue
        every = _test_wait_every(tw) if tw else RETEST_EVERY_S
        if now - float((plan.get("meta") or {}).get("retest_at") or 0.0) < every:
            continue
        _meta(plan, retest_at=now)
        th = threading.Thread(target=_retest, args=(b["id"], plan["id"]), daemon=True, name=f"exit-retest-{b['id']}")
        th.start()
        threads.append(th)
        n += 1
    if wait:
        for th in threads:
            th.join(TEST_TIMEOUT_S + 30)
    return n


def _retest(bid: str, plan_id: int) -> None:
    try:
        plan = plan_by_id(plan_id)
        if not plan or plan["status"] not in ("gated", "failed", "ready", "running") and not (
                plan["status"] == "building" and ((plan.get("meta") or {}).get("test_wait") or
                                                  (plan.get("meta") or {}).get("gate_wait"))):
            return
        b = db.business(bid)
        if plan["status"] in ("ready", "running"):
            ev = run_test(b, plan, by="the app", record=False)
            clean = not ev.get("errors") and not ev.get("missing") and ev.get("heartbeat") and ev.get("positions") \
                and (ev.get("with_reference") or 0) / ev["positions"] >= DISCOVER_SHARE
            plan = plan_by_id(plan_id)
            if clean:
                _meta(plan, test=ev["evidence"], data_check=None)
                _data_at.pop(plan_id, None)
            else:
                words = WORDS["retest_short"].format(why="; ".join(ev.get("errors") or []) or WORDS["retest_refs"].format(
                    n=ev.get("with_reference") or 0, of=ev.get("positions") or 0))[:600]
                _meta(plan, data_check={"at": time.time(), "ok": False, "words": words, "live": True})
                health_row(bid, plan_id, "review", False, words)
            events.emit("supervisor", WORDS["retested"].format(seq=plan["seq"], result="clean" if clean else
                                                               "still short"), business_id=bid)
            events.state(bid, "exit")
            return
        tw, gw = (plan.get("meta") or {}).get("test_wait"), (plan.get("meta") or {}).get("gate_wait")
        tv = _ev(plan, "test") or {}
        gate_only = bool(gw and not tw and tv and not tv.get("errors") and tv.get("heartbeat") and
                         tv.get("plan_fp") == plan_fp(b, plan))
        try:
            if not gate_only:
                try:
                    run_test(b, plan, by="the app")
                except TemporaryInvalid:
                    return
            try:
                g = run_gate(db.business(bid), plan_by_id(plan_id), by="the app")
            except TemporaryInvalid as e:
                cur = plan_by_id(plan_id) or plan
                if _gate_waited_out(cur):
                    _gate_given_up(b, cur, "; ".join(e.errors), notify=True)
                return
            except Invalid:
                raise
            except Exception as e:
                if not gw:
                    raise
                cur = plan_by_id(plan_id) or plan
                if cur["status"] in DRAFT:
                    _gate_waits(cur, f"{type(e).__name__}: {str(e)[:200]}", count=True)
                    if _gate_waited_out(plan_by_id(plan_id) or cur):
                        _gate_given_up(b, plan_by_id(plan_id) or cur, f"{type(e).__name__}: {str(e)[:200]}",
                                       notify=True)
                raise
        except Invalid as e:
            if not gw or e.errors == [WORDS["test_running"]]:
                raise
            _gate_given_up(b, plan_by_id(plan_id), "; ".join(e.errors))
            return
        events.emit("supervisor", WORDS["retested_memory" if tw else "retested_gate" if gw else
                                        "retested"].format(seq=plan["seq"], result=g["result"]),
                    business_id=bid)
    except Exception as e:
        events.emit("error", f"exit retest of plan #{plan_id}: {type(e).__name__}: {str(e)[:300]}", business_id=bid)


_stale_at: dict[str, float] = {}


def _stale_due(b: dict, plan: dict, now: float) -> bool:
    """The full stale check (the instrument's policy read and checked) at most every STALE_CHECK_S — at once when the business row's instrument brief names another version (no query)."""
    from . import instrument
    br = instrument.brief_of(b) or {}
    if br.get("seq") != plan.get("instrument_seq") or now - _stale_at.get(b["id"], 0.0) >= STALE_CHECK_S:
        _stale_at[b["id"]] = now
        return True
    return False


def _pass_one(bid: str, now: float, out: dict) -> None:
    out["checked"] += 1
    b = db.business(bid)
    plan = active_plan(bid)
    if b and plan and _stale_due(b, plan, now):
        _stale_check(b, plan)
        plan = active_plan(bid)
    if b and plan and (plan["status"] in ("ready", "running") or
                       (plan["status"] == "stale" and (plan.get("meta") or {}).get("ready_once"))):
        try:
            _data_check(b, plan, now)
        except Exception as e:
            events.emit("error", f"exit data check: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
    with _lock:
        p = _procs.get(bid)
        stopping = bid in _stopping
    if p and p.get("plan") != (plan or {}).get("id"):
        _end(bid, reason="its plan changed")
        p = None
    if p and not _alive(p):
        gave_back = getattr(p.get("op"), "killed", None) in MEMORY_STOPS
        code = _end(bid, reason="it exited by itself", outcome=None)
        ok, _why = should_run(b, plan)
        if ok and not stopping and plan and gave_back:
            _gave_back(b, plan, str(getattr(p.get("op"), "reason", "") or ""))
            out["yielded"] = out.get("yielded", 0) + 1
        elif ok and not stopping and plan:
            _crashed(b, plan, code)
            out["crashed"] += 1
        elif plan:
            _set_svc(plan, state="stopped", pid=None)
        return
    ok, why = should_run(b, plan)
    if b and plan and plan["status"] in ("ready", "running"):
        blocked = ((mode_of(b, plan)[1] or [WORDS["why"]["gate"]])[0]) if not ok and why == WORDS["why"]["gate"] \
            else ""
        if (_svc(plan).get("blocked") or "") != blocked:
            _set_svc(plan, blocked=blocked)
            events.state(bid, "exit")
    if p:
        if not ok:
            _end(bid, reason=why)
            if plan:
                _set_svc(plan, state="stopped", pid=None, last_error=why)
                if plan["status"] == "running":
                    _move(plan, "ready", why)
            out["stopped"] += 1
            return
        cad = plan.get("cadence_s") or CADENCE_DEFAULT_S
        last = _last_beat(bid, plan)
        since = max(p["started"], _alive_at(bid, plan) or 0)
        if now - since > _stale_after(cad):
            _end(bid, reason="watchdog")
            out["watchdog"] += 1
            _retry_later(b, plan, WORDS["watchdog"].format(s=int(now - since), c=int(cad)))
            return
        _rotate_log(bid, p, now)
        svc = _svc(plan)
        if svc.get("state") != "running" and last and last >= p["started"]:
            fields: dict[str, Any] = {"state": "running", "last_error": ""}
            if now - p["started"] >= STABLE_S and svc.get("crashes"):
                fields["crashes"] = 0
            _set_svc(plan, **fields)
        elif svc.get("crashes") and now - p["started"] >= STABLE_S:
            _set_svc(plan, crashes=0)
        return
    if not ok or not plan:
        return
    svc = _svc(plan)
    if now < float(svc.get("next_start_at") or 0):
        return
    if start(b, plan, why="kept running" if svc.get("last_start") else ""):
        out["started"] += 1


def _rotate_log(bid: str, p: dict, now: float) -> None:
    if now - float(p.get("log_at") or 0.0) < LOG_ROTATE_CHECK_S:
        return
    p["log_at"] = now
    try:
        lp = log_path(bid)
        if lp.stat().st_size > LOG_MAX_BYTES:
            import shutil
            shutil.copyfile(lp, lp.with_suffix(".log.1"))
            os.truncate(lp, 0)
    except OSError:
        pass


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"exit service pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    if not enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < TICK_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="exit-supervisor")
    _bg["thread"].start()


def service_op(b: dict, op: str, who: str) -> dict:
    """The Execute tab's Start / Stop / Run once."""
    plan = active_plan(b["id"])
    if not plan:
        raise HTTPException(409, next_words(b, None, draft_plan(b["id"])))
    if op == "stop":
        _end(b["id"], reason=f"stopped by {caller.third_person(who)}")
        _set_svc(plan, state="stopped", pid=None)
        if plan["status"] in ("ready", "running", "held", "stale"):
            _move(plan, "paused", f"stopped by {caller.third_person(who)}")
    elif op == "start":
        if plan["status"] in ("paused", "held"):
            _set_svc(plan, crashes=0, next_start_at=None)
            _move(plan, "ready", f"started by {caller.third_person(who)}")
        ok, why = should_run(db.business(b["id"]), active_plan(b["id"]))
        if not ok:
            raise HTTPException(409, WORDS["http"]["cannot_start"].format(why=why))
        start(db.business(b["id"]), active_plan(b["id"]), why=f"started by {caller.third_person(who)}")
    elif op == "run_once":
        if live(b["id"]):
            try:
                os.kill(_procs[b["id"]]["proc"].pid, signal.SIGUSR1)
            except (OSError, KeyError):
                pass
        else:
            ok, why = should_run(db.business(b["id"]), plan)
            if not ok:
                raise HTTPException(409, WORDS["http"]["cannot_run"].format(why=why))
            start(db.business(b["id"]), plan, why=f"run by {caller.third_person(who)}")
    else:
        raise HTTPException(422, WORDS["http"]["op"])
    events.state(b["id"], "exit")
    return health(db.business(b["id"]))


def _pulse_minutes(plan: dict) -> float | None:
    pol = _policy(plan)
    if pol.get("profile") != "buy_box" or (pol.get("update") or "pulse_and_pace") != "pulse_and_pace":
        return None
    s = pol.get("settings") or {}
    bb = (plan.get("plan") or {}).get("buy_box") or {}
    return _num(s.get("pulse_minutes")) if s.get("pulse_minutes") is not None else _num(bb.get("time_under_min"))


def set_schedule(b: dict, body: dict, who: str) -> dict:
    plan = active_plan(b["id"]) or draft_plan(b["id"])
    if not plan:
        raise HTTPException(409, next_words(b, None, None))
    cs = seconds(body.get("cadence_s", body.get("cadence")))
    errs = [] if cadence_ok(cs) else [WORDS["plan_cadence"]]
    vs = plan.get("verify_s")
    if body.get("verify_s") is not None or body.get("verify") is not None:
        vs = seconds(body.get("verify_s", body.get("verify")))
        if not cadence_ok(vs):
            errs.append(WORDS["plan_verify"])
    pm = _pulse_minutes(plan)
    if pm and cs and cs > pm * 60.0 + 1e-9:
        errs.append(WORDS["plan_cadence_pulse"].format(pm=f"{pm:g}"))
    if errs:
        raise HTTPException(422, {"errors": errs})
    db.update("exit_plans", "id", plan["id"], {"cadence_s": cs, "verify_s": vs, "updated_at": time.time()})
    _meta(plan, cadence_by=who, cadence_at=time.time())
    events.emit("supervisor", f"exit service cadence set to every {every_words(cs)} by {who}", business_id=b["id"])
    if live(b["id"]):
        try:
            os.kill(_procs[b["id"]]["proc"].pid, signal.SIGUSR1)
        except (OSError, KeyError):
            pass
    events.state(b["id"], "exit")
    return view(db.business(b["id"]))



def _building(bid: str) -> dict | None:
    return db.q1("SELECT id, title, status FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') "
                 "ORDER BY created_at DESC LIMIT 1", (bid, ROLE))



REDO_META = "exit_redo"
REDO_KINDS = ("conform", "reworded")
REDO_ATTEMPTS = 3
REDO_WHAT_MAX = 1500


def redo_exit(b: dict, kind: str, what: str = "", *, change: dict | None = None, old: Any = None,
              new: Any = None) -> bool:
    try:
        bid = b["id"]
        if kind not in REDO_KINDS or not (active_plan(bid) or draft_plan(bid)):
            return False
        why = (WORDS["redo_conform"].format(seq=(change or {}).get("seq") or "?") if kind == "conform" else
               WORDS["redo_reworded"].format(old=old, new=new))
        now = time.time()
        mark = {"kind": kind, "why": why, "what": " ".join(str(what or "").split())[:REDO_WHAT_MAX],
                "at": now, "id": f"redo-{int(now * 1000)}", "attempts": 0,
                **({"change_id": change.get("id"), "seq": change.get("seq")} if change else {}),
                **({"old": old, "new": new} if kind == "reworded" else {})}
        with db._write_lock:
            prev = redo_of(db.business(bid) or b)
            if kind == "reworded" and prev and (prev.get("kind") == "conform" or prev.get("new") == new):
                return False
            db.merge_meta(bid, **{REDO_META: mark})
        events.emit("supervisor", WORDS["redo_marked"].format(why=why), business_id=bid)
        events.state(bid, "exit")
        return True
    except Exception as e:
        events.emit("error", f"exit: the rebuild to follow the instrument was not marked: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return False


def redo_of(b: dict | None) -> dict | None:
    """The exit rebuild the instrument asks for (redo_exit) while it is still to do, else None."""
    m = ((b or {}).get("meta") or {}).get(REDO_META)
    return m if isinstance(m, dict) and m.get("kind") in REDO_KINDS and m.get("at") else None


def _reworded(b: dict, old: Any, new: Any) -> None:
    try:
        if old is None or new is None or old == new:
            return
        rows = {r["seq"]: " ".join(str(r["paragraph"] or "").split()) for r in db.q(
            "SELECT seq, paragraph FROM instrument_versions WHERE business_id=? AND seq IN (?, ?)", (b["id"], old, new))}
        if rows.get(old) and rows.get(new) and rows[old] != rows[new]:
            redo_exit(b, "reworded", WORDS["redo_reworded_what"].format(new=new), old=old, new=new)
    except Exception:
        pass


def _redo_settle(b: dict, m: dict) -> bool:
    from . import business_change
    bid = b["id"]
    why, rid = "", None
    if m.get("id"):
        r = db.q1("SELECT id FROM runs WHERE business_id=? AND role=? AND status='done' AND signal='done' AND "
                  "json_extract(meta, '$.redo_id')=? ORDER BY rowid DESC LIMIT 1", (bid, ROLE, m["id"]))
        if r:
            why, rid = WORDS["redo_done"].format(why=m.get("why") or ""), r["id"]
    if not why and m.get("kind") == "conform" and m.get("change_id"):
        c = business_change.get(m["change_id"])
        if c and c.get("status") == "cancelled":
            why = WORDS["redo_cancelled"].format(seq=m.get("seq") or "?")
    if not why:
        return False
    with db._write_lock:
        fresh = redo_of(db.business(bid))
        if not fresh or fresh.get("id") != m.get("id"):
            return False
        db.merge_meta(bid, **{REDO_META: None})
    events.emit("supervisor", why, business_id=bid, run_id=rid)
    events.state(bid, "exit")
    return True


def _redo_due(b: dict, now: float) -> str:
    from . import instrument, orchestrator
    bid = b["id"]
    br = instrument.brief_of(b)
    if not br:
        return ""
    m = redo_of(b)
    if not m:
        for p in (active_plan(bid), draft_plan(bid)):
            if p and p.get("instrument_seq") != br.get("seq") and p.get("status") not in ("retired", "failed"):
                _is_stale(b, p)
        m = redo_of(db.business(bid) or b)
        if not m:
            return ""
    if _redo_settle(b, m):
        return ""
    if b.get("status") in ("paused", "archived", "budget", "resources", "limited") or not flag_data_on(b):
        return ""
    if _stopped(b) or _asks_member(bid) or _building(bid) or orchestrator.main_active(bid):
        return ""
    if not (active_plan(bid) or draft_plan(bid)):
        db.merge_meta(bid, **{REDO_META: None})
        return ""
    if m.get("kind") == "reworded" and b.get("stage") not in BUILD_STAGES and not open_positions_count(bid):
        return ""
    tries = int(m.get("attempts") or 0)
    if tries >= REDO_ATTEMPTS:
        if not m.get("said"):
            with db._write_lock:
                fresh = redo_of(db.business(bid))
                if fresh and fresh.get("id") == m.get("id") and not fresh.get("said"):
                    db.merge_meta(bid, **{REDO_META: {**fresh, "said": True}})
                    db.notify(bid, "warn", WORDS["redo_spent"].format(name=b.get("name") or "", n=REDO_ATTEMPTS,
                                                                      why=m.get("why") or ""))
        return ""
    if tries and now - float(m.get("last_at") or 0) < BUILD_EVERY_S:
        return ""
    ex = _instrument(b)
    if ex and (ex.get("binding_status") == "draft" or _trigger_gap(ex)):
        return ""
    return m.get("why") or WORDS["redo_conform"].format(seq="?")


def build_due(b: dict, now: float | None = None) -> str:
    return _build_due(b, now)[0]


def _build_due(b: dict, now: float | None = None) -> tuple[str, bool]:
    """build_due, and whether the reason is the rebuild the instrument asks for (queue_build counts its tries apart)."""
    now = time.time() if now is None else now
    why = _redo_due(b, now)
    if why:
        return why, True
    return _plain_due(b, now), False


def _plain_due(b: dict, now: float) -> str:
    """build_due's own reasons (no rebuild the instrument asks for): see build_due."""
    from . import instrument
    br = instrument.brief_of(b)
    if not br:
        return ""
    if b.get("status") in ("paused", "archived", "budget", "resources", "limited") or not flag_data_on(b):
        return ""
    if _stopped(b):
        return ""
    if b.get("stage") not in BUILD_STAGES and not open_positions_count(b["id"]):
        return ""
    if _asks_member(b["id"]):
        return ""
    from . import orchestrator
    if orchestrator.main_active(b["id"]):
        return ""
    act = active_plan(b["id"])
    if act and act["status"] != "stale" and act.get("instrument_seq") != br.get("seq"):
        _is_stale(b, act)
    if act and act["status"] == "stale" and not _is_stale(b, act):
        _unstale(b, act)
        act = active_plan(b["id"])
    if act and act["status"] != "stale" and act.get("instrument_seq") == br.get("seq"):
        if not gate_of(b, act)["stale"] or act["status"] in ("paused", "held"):
            return ""
        script_changed = True
    else:
        script_changed = bool(act and (act.get("meta") or {}).get("stale_why") == WORDS["stale_script"])
    d = draft_plan(b["id"])
    if d and d.get("instrument_seq") != br.get("seq"):
        _is_stale(b, d)
    if d and d.get("instrument_seq") == br.get("seq") and waits_for_positions(b, d):
        return ""
    if d and d.get("instrument_seq") == br.get("seq") and (d.get("meta") or {}).get("test_wait"):
        return ""
    if d and d.get("instrument_seq") == br.get("seq") and ((d.get("meta") or {}).get("gate_wait") or _ungated(b, d)):
        return ""
    meta = (b.get("meta") or {}).get("exit_build") or {}
    tries = int(meta.get("attempts") or 0) if meta.get("seq") == br.get("seq") else 0
    if tries >= BUILD_ATTEMPTS:
        return ""
    if now - float(meta.get("at") or 0) < BUILD_EVERY_S:
        return ""
    if _building(b["id"]):
        return ""
    ex = _instrument(b)
    if ex and (ex.get("binding_status") == "draft" or _trigger_gap(ex)):
        return ""
    return (f"instrument version {br.get('seq')} has no exit plan yet" if not act else
            WORDS["stale_script_due"].format(seq=act["seq"]) if script_changed else
            f"the exit plan was built for instrument version {act.get('instrument_seq')}, now {br.get('seq')}")


def build_pass(now: float) -> int:
    """The robots the tick queues: at most one business per pass, the attempts counted; a version whose attempts are spent marks its draft failed (once)."""
    from . import safety
    n = 0
    turn = False
    for r in db.q("SELECT r.business_id FROM runs r WHERE r.role=? AND r.status IN ('queued','running') AND "
                  "COALESCE(json_extract(r.meta,'$.member'), 0)=0 AND (r.status='running' OR r.created_at>?)",
                  (ROLE, now - EXIT_TURN_S)):
        bb = db.business(r["business_id"]) or {}
        if bb.get("status") in ("limited", "paused", "archived", "budget", "resources"):
            continue
        turn = True
        break
    for b in db.businesses():
        why, redo = ("", False) if turn else _build_due(b, now)
        if why:
            ok, _ = safety.allow("run", b)
            if ok and queue_build(b, why=why, who="the app", redo=redo):
                n += 1
                break
        else:
            _fail_spent(b)
    return n


def _judged_again(b: dict, plan: dict) -> None:
    with db._write_lock:
        meta = ((db.business(b["id"]) or b).get("meta") or {}).get("exit_build") or {}
        if meta.get("failed_said") and not _by_hand(b, plan):
            db.merge_meta(b["id"], exit_build={k: v for k, v in meta.items() if k != "failed_said"})


def _fail_spent(b: dict) -> None:
    from . import orchestrator
    meta = (b.get("meta") or {}).get("exit_build") or {}
    if int(meta.get("attempts") or 0) < BUILD_ATTEMPTS or meta.get("failed_said") or _building(b["id"]) or \
            orchestrator.main_active(b["id"]):
        return
    if redo_of(b):
        return
    d = draft_plan(b["id"])
    if d and d["status"] in ("building", "gated") and d.get("instrument_seq") == meta.get("seq") and \
            not waits_for_positions(b, d) and not (d.get("meta") or {}).get("gate_wait") and not _ungated(b, d):
        _move(d, "failed", f"{BUILD_ATTEMPTS} tries")
        db.merge_meta(b["id"], exit_build={**meta, "failed_said": True})
        from . import member_asks
        db.notify(b["id"], "warn", WORDS["built_failed"].format(n=BUILD_ATTEMPTS, seq=meta.get("seq")),
                  task_id=member_asks._guard("the selling system", member_asks.exit_build, b, bell=False, bid=b["id"]))


def _build_refusal(b: dict, member: bool) -> str:
    from . import instrument, safety
    ok, reason = safety.allow("run", b, member=member)
    if not ok:
        return WORDS["queue_refused"].format(why=reason)
    if not instrument.brief_of(b):
        return WORDS["no_instrument"]
    q = _asks_member(b["id"])
    if q:
        return WORDS["asks_member"].format(id=q)
    return _unbuildable(b, _instrument(b))


def _asks_member(bid: str) -> int | None:
    """The exit robot's own open question to the member (of any exit run of the business — one resumed and asking again too): the robot waits for the answer, which resumes it."""
    r = db.q1("SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.list='question' AND "
              "t.status='open' AND r.role=? ORDER BY t.id DESC LIMIT 1", (bid, ROLE))
    return int(r["id"]) if r else None


MOOT_MEMORY_ITEMS = {10, 12}


def moot_ask_why(b: dict, run: dict, asked_at: float | None = None) -> str:
    rmeta = run.get("meta") if isinstance(run.get("meta"), dict) else db.jload(run.get("meta"), {}) or {}
    plan = plan_by_id(int(rmeta["exit_plan"])) if str(rmeta.get("exit_plan") or "").isdigit() else None
    if not plan:
        return ""
    if asked_at is not None:
        if db.q1("SELECT 1 FROM exit_gate_checks WHERE plan_id=? AND result='pass' AND at>?",
                 (plan["id"], float(asked_at))):
            return WORDS["moot_passed"].format(seq=plan["seq"])
        if plan["status"] in ("retired", "stale"):
            return WORDS["moot_replaced"].format(seq=plan["seq"], status=plan["status"])
    g = plan.get("gate") or {}
    failing = {int(n) for n in g.get("failing") or []}
    if plan["status"] in DRAFT + ("gated",) and (plan.get("meta") or {}).get("test_wait") and failing and \
            failing <= MOOT_MEMORY_ITEMS and g.get("result") == "fail":
        return WORDS["moot_memory"].format(seq=plan["seq"])
    gw = (plan.get("meta") or {}).get("gate_wait") or {}
    tv = _ev(plan, "test") or {}
    kind = (run.get("signal_reason") or "").split(":", 1)[0].strip()
    if asked_at is None and kind == "cant" and plan["status"] in DRAFT and gw.get("why") == "memory" and \
            not (plan.get("meta") or {}).get("test_wait") and \
            float(gw.get("at") or 0) >= float(run.get("started_at") or run.get("created_at") or 0) > 0 and \
            tv and not tv.get("errors") and tv.get("heartbeat") and tv.get("plan_fp") == plan_fp(b, plan):
        return WORDS["moot_gate_memory"].format(seq=plan["seq"])
    return ""


def put_away_moot_asks(bid: str | None = None) -> int:
    """The app's questions of blocked exit robots that became moot (moot_ask_why) put away with the app's note — of one business, or of the install (`bid` None: the supervisor's pass, BUILD_PASS_S)."""
    from .codex_runner import claim
    from .orchestrator import SUBTASK_CATEGORY
    n = 0
    try:
        rows = db.q("SELECT t.id, t.business_id, t.created_at, r.id run_id, r.title, r.meta FROM tasks t JOIN runs r "
                    "ON r.id=t.run_id WHERE t.list='question' AND t.status='open' AND t.category=? AND r.role=?"
                    + (" AND t.business_id=?" if bid else ""), (SUBTASK_CATEGORY, ROLE, *((bid,) if bid else ())))
        for t in rows:
            b = db.business(t["business_id"])
            why = moot_ask_why(b, dict(t), float(t["created_at"] or 0)) if b else ""
            if not why:
                continue
            note = WORDS["moot_put_away"].format(why=why)[:500]
            if claim("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
                     (note, time.time(), t["id"])):
                n += 1
                events.emit("supervisor", WORDS["moot_event"].format(id=t["id"], title=t["title"], why=why),
                            business_id=t["business_id"], run_id=t["run_id"])
                events.state(t["business_id"], "tasks")
                events.state(t["business_id"], "exit")
    except Exception as e:
        events.emit("error", f"exit: moot questions not put away: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
    return n


def queue_build(b: dict, *, steer: str = "", why: str = "", who: str = "the app", member: bool = False,
                redo: bool = False) -> str | None:
    from . import instrument, orchestrator, prompts
    bid = b["id"]
    if _building(bid):
        return None
    why_not = _build_refusal(b, member)
    if why_not:
        raise Refused(why_not)
    br = instrument.brief_of(b)
    act = active_plan(bid)
    title = TITLE_REBUILD if act else TITLE_BUILD
    draft = ensure_draft(b, who, steer=steer)
    refresh_kit(b)
    rd = redo_of(db.business(bid) or b)
    prompt = prompts.exit_build_prompt(b, {"plan": draft, "active": act, "steer": steer, "why": why,
                                           "by": caller.third_person(who), "redo": rd})
    rid = orchestrator.queue_subtask(b, ROLE, title, prompt, member=member,
                                     meta={"exit_plan": draft["id"], **({"redo_id": rd["id"]} if rd and rd.get("id")
                                                                        else {})})
    if not rid:
        return None
    meta = (b.get("meta") or {}).get("exit_build") or {}
    same = meta.get("seq") == br.get("seq")
    tries = (int(meta.get("attempts") or 0) if same else 0) + (0 if member or redo else 1)
    db.merge_meta(bid, exit_build={"seq": br.get("seq"), "attempts": tries, "at": time.time(), "run_id": rid,
                                   "by": who,
                                   **({"failed_said": True} if same and redo and meta.get("failed_said") else {})})
    if rd:
        with db._write_lock:
            fresh = redo_of(db.business(bid))
            if fresh and fresh.get("id") == rd.get("id"):
                db.merge_meta(bid, **{REDO_META: {**fresh, "run_id": rid, "last_at": time.time(),
                                                  "attempts": int(fresh.get("attempts") or 0) + (1 if redo else 0)}})
    _meta(draft, run_id=rid, steer=steer or (draft.get("meta") or {}).get("steer") or "")
    events.emit("supervisor", WORDS["queued"].format(title=title, why=why or f"asked by {who}"), business_id=bid)
    events.state(bid, "exit")
    from . import member_asks
    member_asks._guard("the selling system", member_asks.exit_build, b, bell=False, bid=bid)
    return rid


class Refused(Exception):
    def __init__(self, words: str):
        super().__init__(words)
        self.words = words


def refresh_kit(b: dict) -> bool:
    """exit/hcb_exit.py and exit/hcb_images.py in the business folder (write_kit)."""
    a = write_kit(b, KIT_SRC, KIT_FILE, "exit_kit_sha")
    return write_kit(b, IMAGES_KIT_SRC, IMAGES_KIT_FILE, "exit_images_kit_sha") or a


def write_kit(b: dict, src: pathlib.Path, file: str, key: str) -> bool:
    """A kit's file in the business folder: written when missing, replaced while it is still a copy the app wrote (the hash the app recorded: meta `key`) — a copy the robot edited stays as it is."""
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return False
        dest = folder / file
        data = src.read_bytes()
        new = _sha(data)
        bb = db.business(b["id"]) or b
        rec = ((bb.get("meta") or {}).get(key)) or ""
        if dest.exists():
            if dest.is_symlink() or not dest.is_file():
                return False
            cur = _sha(dest.read_bytes())
            if cur == new:
                if rec != new:
                    db.merge_meta(b["id"], **{key: new})
                return False
            if cur != rec:
                return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        db.merge_meta(b["id"], **{key: new})
        return True
    except Exception as e:
        events.emit("error", f"{file} could not be written: {type(e).__name__}: {e}", business_id=b.get("id"))
        return False



def run_test(b: dict, plan: dict | None = None, *, by: str = "the exit robot", record: bool = True) -> dict:
    """`hcb exit test`: the repricer once, dry, in a child — the same child the service is, against this app: its state, its decisions (recorded as dry, never a task nor an act), its heartbeat."""
    bid = b["id"]
    plan = plan or draft_plan(bid) or active_plan(bid)
    if not plan or not plan.get("plan"):
        raise Invalid([WORDS["plan_first"]])
    stale = _stale_draft(b, plan)
    if stale:
        raise Invalid([stale])
    script = pathlib.Path(b["folder"]) / (plan.get("script") or SCRIPT_FILE)
    if not script.is_file():
        raise Invalid([WORDS["no_script"].format(script=plan.get("script") or SCRIPT_FILE)])
    token = _sha(f"{bid}{time.time()}{os.getpid()}")[:16]
    with _lock:
        if bid in _tests:
            raise Invalid([WORDS["test_running"]])
        _tests[bid] = {"token": token, "heartbeat": False}
    refresh_kit(b)
    t0 = time.time()
    from . import ram
    try:
        env = child_env(b, extra={"HCB_EXIT_TEST_TOKEN": token})
        mb = int(((plan.get("plan") or {}).get("memory_mb")) or MEMORY_DEFAULT_MB)
        cap = max(MEMORY_MIN_MB, min(mb, MEMORY_MAX_MB)) * 1_000_000
        try:
            op = ram.wait_for(business_id=bid, kind="service", name=f"exit-test-{bid}",
                              command="python -m bizbuilder.exit_child --once --dry", max_wait=TEST_TIMEOUT_S,
                              deadline=time.time() + TEST_TIMEOUT_S, expect=cap, cap=cap)
        except ram.HostRefused as e:
            if (getattr(e, "details", None) or {}).get("reason") == "too_big":
                m = ram.machine() or {}
                raise Invalid([WORDS["plan_memory_over"].format(
                    mb=mb, most=int((m.get("op_max") or 0) / 1e6) or "—")]) from None
            _test_waits(plan, record, str(e))
            raise TemporaryInvalid([WORDS["test_wait"].format(why=e)]) from None
        except (ram.Stopped, ram.PastDeadline) as e:
            _test_waits(plan, record, str(e))
            raise TemporaryInvalid([WORDS["test_wait"].format(why=e)]) from None
        res: dict = {}
        try:
            res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.exit_child", bid, "--once", "--dry", "--plan",
                                       str(plan["id"])], cwd=b["folder"], env=env, timeout=TEST_TIMEOUT_S,
                                  stderr_apart=True, keep=200_000)
        finally:
            ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                       outcome="timeout" if res.get("timed_out") else None if res else "failed",
                       reason="" if res else "the dry run could not start")
        code, out, err = res.get("code"), res.get("out") or "", res.get("err") or ""
        if res.get("timed_out"):
            code, err = -1, f"the dry run took more than {int(TEST_TIMEOUT_S)} s"
        with _lock:
            hb = bool((_tests.get(bid) or {}).get("heartbeat"))
    finally:
        with _lock:
            _tests.pop(bid, None)
    rows = db.q("SELECT * FROM exit_prices WHERE business_id=? AND mode='dry' AND ts>=? ORDER BY id", (bid, t0 - 1))
    rows = [r for r in rows if (db.jload(r.get("data"), {}) or {}).get("test_token") == token]
    report = {}
    for line in (out or "").splitlines()[::-1]:
        line = line.strip()
        if line.startswith("{") and '"exit_test"' in line:
            try:
                report = json.loads(line).get("exit_test") or {}
            except ValueError:
                pass
            break
    pos = open_positions(b) or sample_positions(b)
    decided = {r["position_id"] for r in rows if r["kind"] != "revise"}
    content = None
    if (plan.get("plan") or {}).get("content"):
        from . import exit_content
        content = exit_content.dry_run(b, plan, pos)
    errors = [str(e)[:500] for e in report.get("errors") or []]
    if content is not None and (unused := exit_content.uses_content(b, plan)):
        errors.append(unused)
    if code != 0 and not errors:
        tail = [x for x in ((err or "") + "\n" + (out or "")).strip().splitlines() if x.strip()]
        errors.append(f"exit code {code}: " + (tail[-1][:400] if tail else "no output"))
    refused = report.get("refused") or []
    errors += [f"refused: {'; '.join(r.get('errors') or [])}"[:500] for r in refused[:5]]
    ev = {"at": time.time(), "by": by, "positions": len(pos), "decided": len(decided),
          "sample": not open_positions(b), "holds": sum(1 for r in rows if r["kind"] == "hold"),
          "missing": [p["id"] for p in pos if p["id"] not in decided][:50],
          "with_reference": len({r["position_id"] for r in rows if r.get("reference") is not None}),
          "errors": errors[:10], "heartbeat": hb, "ms": report.get("ms"), "plan_fp": plan_fp(b, plan),
          **({"has_verify": bool(report["has_verify"])} if "has_verify" in report else {}),
          **({"content": {k: v for k, v in content.items() if k != "shows"}} if content else {}),
          "decisions": [{k: r[k] for k in ("position_id", "kind", "price", "qty", "reference", "reason")}
                        for r in rows[:EVIDENCE_ITEMS_KEPT]]}
    if record:
        _meta(plan, test=ev, test_wait=None)
    events.emit("supervisor", f"exit plan #{plan['seq']}: dry run — {ev['decided']} of {ev['positions']} positions "
                              f"decided, {len(errors)} errors, heartbeat {'reached the app' if hb else 'MISSING'}",
                business_id=bid)
    events.state(bid, "exit")
    return {"ok": not errors and not ev["missing"] and hb, **{k: ev[k] for k in (
        "positions", "decided", "holds", "missing", "errors", "heartbeat", "sample", "decisions",
        "with_reference")}, **({"content": content} if content else {}), **({} if record else {"evidence": ev})}


def _test_waits(plan: dict, record: bool, why: str) -> None:
    if not record:
        return
    old = ((plan_by_id(plan["id"]) or plan).get("meta") or {}).get("test_wait") or {}
    _meta(plan, test_wait={"why": "memory", "at": time.time(), "tries": int(old.get("tries") or 0) + 1,
                           "detail": why[:300]})
    events.state(plan["business_id"], "exit")


def _test_wait_every(tw: dict) -> float:
    return min(TEST_WAIT_MAX_S, TEST_WAIT_EVERY_S * 2 ** max(0, int(tw.get("tries") or 1) - 1))


def _gate_waits(plan: dict, why: str, *, count: bool = False) -> None:
    old = ((plan_by_id(plan["id"]) or plan).get("meta") or {}).get("gate_wait") or {}
    now = time.time()
    _meta(plan, gate_wait={"why": "memory", "at": now, "since": float(old.get("since") or old.get("at") or now),
                           "tries": int(old.get("tries") or 0) + (1 if count else 0), "detail": why[:300]})
    events.state(plan["business_id"], "exit")


def _gate_waited_out(plan: dict) -> bool:
    """Whether the gate the app runs for this draft has waited GATE_WAIT_GIVE_UP_S since its first refusal."""
    gw = (plan.get("meta") or {}).get("gate_wait") or {}
    return bool(gw) and time.time() - float(gw.get("since") or gw.get("at") or time.time()) >= GATE_WAIT_GIVE_UP_S


def _gate_given_up(b: dict, plan: dict | None, why: str, *, notify: bool = False) -> None:
    """The gate the app took over is given back: it cannot be run on this plan at all, or its memory never came (GATE_WAIT_GIVE_UP_S)."""
    if plan and plan["status"] in DRAFT:
        _meta(plan, gate_wait=None, gate_given_up=plan_fp(db.business(b["id"]) or b, plan))
    seq = (plan or {}).get("seq") or "?"
    events.emit("supervisor", WORDS["gate_given_up"].format(seq=seq, why=why[:300]), business_id=b["id"])
    if notify:
        from . import member_asks
        db.notify(b["id"], "warn", WORDS["gate_given_up_note"].format(name=b.get("name") or b["id"], seq=seq),
                  task_id=member_asks._guard("the selling system", member_asks.exit_build, b, bell=False, bid=b["id"]))
    events.state(b["id"], "exit")


def _gate_wait_words(b: dict, draft: dict) -> str:
    if not _gate_app_runs(db.business(b["id"]) or b):
        return WORDS["next_gate_held"].format(seq=draft["seq"])
    gw = (draft.get("meta") or {}).get("gate_wait") or {}
    return WORDS["next_gate_wait" if gw.get("why") == "memory" else "next_gate_left"].format(seq=draft["seq"])


def _items_to_try(b: dict, n: int) -> list[dict]:
    """The items price discovery is tried on: the open positions, else the newest portfolio's lines, else the catalogue's first keys."""
    pos = open_positions(b) or sample_positions(b, n)
    if pos:
        return [{"key": p["key"], "title": p["title"]} for p in pos[:n]]
    from .exit_tables import first_rows
    for name in ("catalog.csv", "catalog.parquet", "catalog.jsonl"):
        p = pathlib.Path(b["folder"]) / "data" / name
        if p.is_file():
            rows = first_rows(p, ["key", "title", "name"], max(n * 4, n + 20))
            return [{"key": str(r.get("key") or ""), "title": str(r.get("title") or r.get("name") or r.get("key"))}
                    for r in rows if r.get("key")][:n]
    return []


def _kit():
    """The kit as the app reads it (the same functions the repricer imports)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("hcb_exit_app", KIT_SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


TIME_FIELDS = ("ts", "time", "sold_at", "completed_at", "sold_time", "timestamp", "date", "T")


def _plan_time_field(b: dict, table: Any) -> str:
    want = str(table or "").strip().lstrip("./")
    for plan in (draft_plan(b["id"]), active_plan(b["id"])):
        for t in (((plan or {}).get("plan") or {}).get("reference") or {}).get("tables") or []:
            if str(t.get("path") or "").strip().lstrip("./") == want and t.get("time_field"):
                return str(t["time_field"])
    return ""


def discover(b: dict, body: dict, *, by: str = "the exit robot", run_id: str | None = None) -> dict:
    errs: list[str] = []
    p = _inside(b, body.get("table"), "table", errs)
    method = body.get("method") or "keywords"
    if method not in ("keywords", "embeddings"):
        errs.append(WORDS["discover_method"])
    if errs:
        raise Invalid(errs)
    size = p.stat().st_size
    if size > DISCOVER_MAX_BYTES:
        raise Invalid([WORDS["discover_big"].format(path=body.get("table"), mb=size // 1_000_000,
                                                    cap=DISCOVER_MAX_BYTES // 1_000_000)])
    try:
        cols = _columns(p)
    except Exception as e:
        raise Invalid([WORDS["table_unreadable"].format(path=body.get("table"),
                                                        why=f"{type(e).__name__}: {e}"[:300])]) from None
    field = body.get("field") or next((c for c in ("title", "name", "description") if c in cols), "")
    pfield = body.get("price_field") or next((c for c in ("price", "unit_price", "sold_price") if c in cols), "")
    tfield = body.get("time_field") or _plan_time_field(b, body.get("table")) or \
        next((c for c in TIME_FIELDS if c in cols), "")
    for what, f in (("field", field), ("price_field", pfield), *((("time_field", tfield),) if body.get("time_field")
                                                                  else ())):
        if not f or f not in cols:
            errs.append(WORDS["discover_field"].format(what=what, field=f, path=body.get("table"),
                                                       cols=", ".join(cols[:30])))
    if errs:
        raise Invalid(errs)
    try:
        n = max(1, min(int(body.get("sample") or 20), DISCOVER_SAMPLE_MAX))
    except (TypeError, ValueError):
        n = 20
    items = _items_to_try(b, n)
    if not items:
        raise Invalid([WORDS["discover_items"]])
    plan = ensure_draft(b, by, run_id=run_id)
    pol = (_instrument(b) or {}).get("policy") or {}
    s = pol.get("settings") or {}
    asked = int(_num(body.get("min_comps")) or 0)
    min_comps = max(asked, int(_num(s.get("min_comps")) or 0), int(_num(
        (((plan.get("plan") or {}).get("reference") or {}).get("similarity") or {}).get("min_comps")) or 0)) or 3
    lookback = _num(s.get("lookback_days"))
    applied = bool(lookback and tfield)
    terms = str(body.get("keywords") or "{title}")
    req = [w[1:] for w in re.split(r"[,\s]+", terms) if w.startswith("-") and len(w) > 1]
    extra = [w for w in re.split(r"[,\s]+", terms) if w and not w.startswith("-") and w != "{title}"]
    min_score = _num(body.get("min_score")) or (0.75 if method == "embeddings" else 1.0)
    got = _table_job(b, {"job": "scan", "path": str(p), "rel": str(body.get("table")), "max_rows": DISCOVER_MAX_ROWS,
                         "cols": list(dict.fromkeys(c for c in (field, pfield, tfield, "key") if c and c in cols)),
                         "field": field, "price_field": pfield, "time_field": tfield, "lookback_days": lookback,
                         "now": time.time(), "method": method, "items": items, "keywords": terms, "extra": extra,
                         "excluded": req, "min_score": min_score, "kit": str(KIT_SRC), "docs_max": 2000}, size)
    out = []
    vectors = None
    if method == "embeddings":
        from . import embeddings
        groups = {d["text"]: d for d in got.get("docs") or []}
        docs = list(groups)
        asked_q = [i for i, it in enumerate(items) if str(it.get("title") or "").strip()]
        try:
            dv = embeddings.embed(b, docs, purpose="exit discover", run_id=run_id) if docs else {"vectors": []}
            qv = embeddings.embed(b, [embeddings.query_text(items[i]["title"].strip()) for i in asked_q],
                                  purpose="exit discover", run_id=run_id) if asked_q else {"vectors": []}
        except embeddings.EmbedError as e:
            raise _embed_refusal(e, WORDS["embed_unavailable"].format(why=e.words)) from None
        qmap = dict(zip(asked_q, qv["vectors"]))
        vectors = (docs, dv["vectors"], qmap)
    K = _kit() if method == "embeddings" else None
    for i, it in enumerate(items):
        if method == "keywords":
            hits = got.get("items") or []
            hit = hits[i] if i < len(hits) else {}
            n_hits, est, obs = int(hit.get("hits") or 0), _num(hit.get("estimate")), hit.get("obs")
        else:
            docs, dv, qmap = vectors
            ranked = K.rank(qmap[i], dv, top_k=200, min_score=min_score) if i in qmap and dv else []
            keep = [groups[docs[r["i"]]] for r in ranked]
            n_hits, est = sum(int(d.get("n") or 0) for d in keep), _summary_median(keep)
            obs = max((d.get("obs") or 0 for d in keep), default=None) or None
        out.append({"key": it["key"], "title": it["title"][:120], "hits": n_hits, "estimate": est,
                    "observed_at": obs or None, "ok": n_hits >= min_comps})
    matched = sum(1 for x in out if x["ok"])
    ev = {"at": time.time(), "by": by, "method": method, "table": str(body.get("table")), "field": field,
          "price_field": pfield, "time_field": tfield, "keywords": terms, "min_comps": min_comps,
          "min_comps_asked": asked or None, "lookback_days": lookback, "lookback_applied": applied,
          "min_score": min_score, "rows": int(got.get("rows") or 0), "sample": len(out), "matched": matched,
          "share": round(matched / len(out), 4) if out else 0.0, "items": out[:EVIDENCE_ITEMS_KEPT],
          **({"docs_cut": int(got["docs_cut"])} if got.get("docs_cut") else {})}
    _meta(plan, discover=ev)
    events.emit("supervisor", f"exit price discovery ({method}): {matched} of {len(out)} items with ≥ {min_comps} "
                              f"matches in {body.get('table')}", business_id=b["id"], run_id=run_id)
    events.state(b["id"], "exit")
    return {"ok": True, **{k: ev[k] for k in ("method", "rows", "sample", "matched", "share", "min_comps",
                                              "lookback_days", "lookback_applied") if k in ev},
            **({"docs_cut": ev["docs_cut"]} if ev.get("docs_cut") else {}),
            "items": out[:20], "gate_item_3": "PASS" if ev["share"] >= DISCOVER_SHARE and (applied or not lookback)
            else "FAIL"}


def _summary_median(docs: list[dict]) -> float | None:
    pairs = sorted((float(v), float(w)) for d in docs for v, w in (d.get("q") or []) if w and w > 0)
    if not pairs:
        return None
    if all(abs(w - 1.0) < 1e-9 for _, w in pairs):
        xs = [v for v, _ in pairs]
        n = len(xs)
        return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
    half, acc = sum(w for _, w in pairs) / 2.0, 0.0
    for v, w in pairs:
        acc += w
        if acc >= half - 1e-9:
            return v
    return pairs[-1][0]


def retro(b: dict, doc: Any, *, by: str = "the exit robot", run_id: str | None = None) -> dict:
    errs: list[str] = []
    if not isinstance(doc, dict):
        raise Invalid([WORDS["retro_object"]])
    items = doc.get("items")
    if not isinstance(items, list) or not items:
        errs.append(WORDS["retro_items"])
        items = []
    clean = []
    for i, it in enumerate(items[:2000]):
        if not isinstance(it, dict):
            errs.append(WORDS["retro_item"].format(i=i, why="an object"))
            continue
        if not isinstance(it.get("key"), str) or not it["key"].strip():
            errs.append(WORDS["retro_item"].format(i=i, why="key: the item's key"))
        ip = _num(it.get("initial_price"))
        if ip is None or ip <= 0:
            errs.append(WORDS["retro_item"].format(i=i, why="initial_price: a positive number"))
        for k in ("comparables", "realized_price", "realized_profit", "predicted_profit", "qty", "sold_qty",
                  "days_to_sell", "sell_through"):
            if it.get(k) is not None and _num(it.get(k)) is None:
                errs.append(WORDS["retro_item"].format(i=i, why=f"{k}: a number"))
        clean.append({k: it.get(k) for k in ("key", "initial_price", "comparables", "realized_price", "realized_profit",
                                             "predicted_profit", "qty", "sold_qty", "days_to_sell", "sell_through")
                      if it.get(k) is not None})
    summ = doc.get("summary")
    if not isinstance(summ, dict):
        errs.append(WORDS["retro_summary"])
        summ = {}
    st = _num(summ.get("sell_through")) if summ.get("sell_through") is not None else None
    if summ.get("sell_through") is not None and (st is None or not 0 <= st <= 1):
        errs.append(WORDS["http"]["retro_sell_through"])
    if summ.get("converged") is not None and not isinstance(summ.get("converged"), bool):
        errs.append(WORDS["http"]["retro_converged"])
    method = _text(doc.get("method"), "method", errs, most=1000)
    if errs:
        raise Invalid(errs)
    plan = ensure_draft(b, by, run_id=run_id)
    errs_pct = sorted(abs(_num(x["initial_price"]) - _num(x["realized_price"])) / _num(x["realized_price"]) * 100
                      for x in clean if (_num(x.get("realized_price")) or 0) > 0)
    k = len(errs_pct)
    med = (errs_pct[k // 2] if k % 2 else (errs_pct[k // 2 - 1] + errs_pct[k // 2]) / 2) if k else None
    ev = {"at": time.time(), "by": by, "method": method, "items": len(clean), "realized": k,
          "median_error_pct": round(med, 2) if med is not None else None,
          "claimed_error_pct": _num(summ.get("median_error_pct")), "max_error_pct": RETRO_MAX_ERROR_PCT,
          "sell_through": st, "converged": summ.get("converged"),
          "notes": str(summ.get("notes") or "")[:1000], "sample": clean[:EVIDENCE_ITEMS_KEPT]}
    _meta(plan, retro=ev)
    events.emit("supervisor", f"exit retro test recorded: {len(clean)} items", business_id=b["id"], run_id=run_id)
    events.state(b["id"], "exit")
    verdict, words = _retro_verdict(ev)
    return {"ok": True, "items": len(clean), "realized": k, "median_error_pct": ev["median_error_pct"],
            "sell_through": st, "converged": ev["converged"], "gate_item_4": verdict, "evidence": words}



def _plan_view(b: dict, plan: dict | None) -> dict | None:
    if not plan:
        return None
    m = plan.get("meta") or {}
    return {"id": plan["id"], "seq": plan["seq"], "status": plan["status"], "instrument_seq": plan["instrument_seq"],
            "profile": plan["profile"], "cadence_s": plan.get("cadence_s"), "verify_s": plan.get("verify_s"),
            "plan": plan.get("plan") or {}, "created_by": plan["created_by"], "created_at": plan["created_at"],
            "updated_at": plan["updated_at"], "stale_why": m.get("stale_why") or "",
            "evidence": {k: ({kk: vv for kk, vv in (m.get(k) or {}).items() if kk not in ("items", "sample",
                                                                                         "decisions")}
                             if m.get(k) else None) for k in ("discover", "retro", "test")},
            "run_id": m.get("run_id"), "steer": m.get("steer") or ""}


def _stopped(b: dict) -> bool:
    from . import orchestrator
    return orchestrator.instrument_stopped(db.business(b["id"]) or b)


def _unbuildable(b: dict, ex: dict | None) -> str:
    if _stopped(b):
        return WORDS["next_no_plan_stopped"].format(n=(ex or {}).get("version") or "—")
    if not ex:
        return ""
    if ex.get("binding_status") == "draft":
        miss = _draft_missing(ex.get("missing_bindings"))
        return WORDS["next_no_plan_draft"].format(n=ex.get("version"), missing=", ".join(_setting_labels(miss)) or "—",
                                                  who=_draft_who(miss, b, ex))
    gap = _trigger_gap(ex)
    if gap:
        return WORDS["next_no_plan_trigger"].format(n=ex.get("version"), terms=", ".join(gap), where=_gap_where(b))
    return ""


def next_words(b: dict, act: dict | None, draft: dict | None) -> str:
    ex: Any = False
    if draft:
        g = gate_of(b, draft)
        if (draft.get("meta") or {}).get("test_wait") and not _building(b["id"]):
            return WORDS["next_test_wait"].format(seq=draft["seq"])
        if (draft.get("meta") or {}).get("gate_wait") and not _building(b["id"]):
            return _gate_wait_words(b, draft)
        if draft["status"] == "building":
            if _building(b["id"]):
                return WORDS["next_draft"].format(seq=draft["seq"], what="discover, retro, plan, test, gate")
            q = _asks_member(b["id"])
            if q:
                return WORDS["next_draft_asks"].format(seq=draft["seq"], id=q)
            if _ungated(b, draft):
                return _gate_wait_words(b, draft)
            ex = _instrument(b)
            return _unbuildable(b, ex) or WORDS["next_unfinished"].format(seq=draft["seq"])
        if draft["status"] == "gated" and not act and waits_for_positions(b, draft):
            return WORDS["next_first_position"].format(seq=draft["seq"])
        return WORDS["next_gate"].format(seq=draft["seq"], what=items_words(g["failing"], "fail")
                                         if g["failing"] else "its gate")
    if not act:
        ex = _instrument(b)
        if not ex:
            return WORDS["next_none"]
        return _unbuildable(b, ex) or WORDS["next_no_plan"].format(n=ex.get("version"), how=WORDS["next_no_plan_how"][
            "robot" if build_due(db.business(b["id"]) or b) else "button"])
    mode, _ = mode_of(b, act)
    if act["status"] == "running" and mode:
        return WORDS["next_running" if flag_data_on(db.business(b["id"]) or b) else "next_running_paused"].format(
            seq=act["seq"], mode=mode)
    ok, why = should_run(db.business(b["id"]) or b, act)
    if not ok and why != WORDS["why"]["no_positions"]:
        return WORDS["next_stopped"].format(seq=act["seq"], why=why)
    if act["status"] == "stale":
        ex = _instrument(b) if ex is False else ex
        how = _rebuild_blocker(b, ex)
        return WORDS["next_stale_none" if how == "none" else "next_stale"].format(
            seq=act["seq"], n=(ex or {}).get("version") or "—",
            then=WORDS["stale_then"][how].format(n=(ex or {}).get("version")))
    return WORDS["next_ready"].format(seq=act["seq"])


def robot_view(b: dict) -> dict:
    """`hcb exit show`: the instrument's exit, the plans, the gate, the service, the mode, the switch, what is next."""
    bid = b["id"]
    act, draft = active_plan(bid), draft_plan(bid)
    ex = _instrument(b)
    return {"instrument": {k: (ex or {}).get(k) for k in ("version", "route", "shortname", "family", "sell", "sell_to",
                                                         "sell_price", "close_rule", "h_days", "policy",
                                                         "binding_status", "missing_bindings", "validation_errors",
                                                         "lines")} if ex else None,
            "autopilot_exit": robot_consent(b), "active": _plan_view(b, act), "draft": _plan_view(b, draft),
            "gate": gate_of(b, draft or act), "health": health(b, plan=act, draft=draft),
            "open_positions": open_positions_count(bid), "next": next_words(b, act, draft),
            "files": {"plan": PLAN_FILE, "script": SCRIPT_FILE, "retro": RETRO_FILE, "kit": KIT_FILE, "skill": SKILL}}


def price_table(b: dict, plan: dict | None) -> list[dict]:
    pos = open_positions(b)
    pids = [p["id"] for p in pos]
    decs = _latest(b["id"], pids, DECISION_SQL)
    refs = _latest(b["id"], pids, "x.reference IS NOT NULL")
    px = _prices(b["id"], pids)
    lim = limits(plan) if plan else {"floor": None, "cap": None}
    tasks = {r["ref"][len(TASK_REF):]: r for r in db.q(
        "SELECT t.id, t.ref, e.kind, e.price FROM tasks t LEFT JOIN exit_prices e ON e.id=(SELECT x.id FROM "
        "exit_prices x WHERE x.task_id=t.id AND x.status='task' ORDER BY x.id DESC LIMIT 1) WHERE t.business_id=? "
        "AND t.list='checklist' AND t.status='open' AND t.ref LIKE 'exit:%'", (b["id"],))}
    out = []
    for p in pos:
        dec = decs.get(p["id"])
        t = tasks.get(p["id"]) or {}
        out.append({"position": p["id"], "key": p["key"], "item": p["title"], "qty": p["qty"], "cost": p["cost_basis"],
                    "predicted_profit": p["predicted_profit"], "reference": (refs.get(p["id"]) or {}).get("reference"),
                    "current": (px.get(p["id"]) or {}).get("seen"),
                    "target": (dec or {}).get("price"), "floor": lim["floor"], "cap": lim["cap"],
                    "action": (dec or {}).get("kind"), "status": (dec or {}).get("status"),
                    "reason": (dec or {}).get("reason") or "", "task_id": t.get("id"),
                    "can_mark": bool(t.get("id")) or (dec or {}).get("status") == "task",
                    "mark_kind": t.get("kind"), "mark_price": t.get("price"),
                    "h_deadline": p["h_deadline"], "url": p["url"], "trade_id": p.get("trade_id"),
                    "plot": plot_link(b["id"], p["id"], p.get("trade_id"))})
    return out


def plot_link(bid: str, pid: str, trade_id: Any) -> str:
    """The Positions tab with this position's price plot open (its portfolio's card, the position's prices)."""
    q = urllib.parse.urlencode({**({"p": str(trade_id)} if trade_id is not None else {}), "pos": pid})
    return f"#/b/{bid}/positions?{q}"


def _when(ts: Any) -> str:
    t = _num(ts)
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if t else "—"


def _plan_lines(plan: dict | None) -> dict | None:
    """A plan as the Execute tab's build section says it: its number, status, who made it, its evidence in words."""
    if not plan:
        return None
    m = plan.get("meta") or {}
    ev = {}
    for k in ("discover", "retro", "test"):
        e = m.get(k) if isinstance(m.get(k), dict) else None
        if not e:
            ev[k] = WORDS_UI["evidence_none"]
            continue
        vals = {"matched": e.get("matched"), "sample": e.get("sample"), "method": e.get("method") or "",
                "items": e.get("items"), "decided": e.get("decided"), "positions": e.get("positions")}
        try:
            ev[k] = WORDS_UI["evidence_words"][k].format(**{kk: ("—" if vv is None else vv) for kk, vv in vals.items()})
        except (KeyError, ValueError):
            ev[k] = WORDS_UI["evidence_none"]
    return {"label": WORDS_UI["plan"].format(seq=plan["seq"]), "status": plan["status"],
            "status_words": WORDS_UI["plan_status"].get(plan["status"], plan["status"]),
            "by": WORDS_UI["plan_by"].format(who=plan.get("created_by") or "—", at=_when(plan.get("created_at"))),
            "evidence": [{"key": k, "label": WORDS_UI["evidence"][k], "text": ev[k], "done": bool(m.get(k))}
                         for k in ("discover", "retro", "test")]}


def _own_sale_words(ex: dict) -> str:
    """The route's own sale as the Instrument tab says it: its sell arrangement's label, its close rule's name."""
    from . import instrument
    sell, close = ex.get("sell") or "", ex.get("close_rule") or ""
    try:
        g = instrument.grammar()
        row = (g.resolve(ex["route"]) or [None])[0] or {}
        sell = instrument.bundle_label(g, "sell_bundle", row.get("sell_bundle") or ex.get("sell"))
        close = instrument._label(g, "close_rule", row.get("close_rule") or ex.get("close_rule"))
    except Exception:
        pass
    out = WORDS_UI["own_sale"].format(sell=sell, close_rule=close)
    rsv = _route_levels(ex)["accept_reserve"] if ex.get("family") in STEP_RESERVE_ROUTES else None
    return out + (" " + WORDS_UI["entry_reserve_held"].format(v=money(rsv)) if rsv else "")


def _draft_missing(keys: Any) -> list[str]:
    from . import exit_policy
    keys = [str(k) for k in keys or []]
    return [k for k in keys if exit_policy.owner_of(k) != "app"] or keys


def _draft_who(keys: list[str], b: dict | None = None, ex: dict | None = None) -> str:
    from . import exit_policy
    try:
        said = _gap_who(b, ex) if b is not None else ""
        if said:
            return said
        owners = [exit_policy.owner_of(k) for k in keys]
        if "member" in owners:
            mine = ", ".join(_setting_labels([k for k in keys if exit_policy.owner_of(k) == "member"]))
            rest = [o for o in owners if o not in ("member", "app")]
            return WORDS["draft_who"]["member" if rest else "member_only"].format(mine=mine)
        for who in ("agent", "data", "app"):
            if who in owners:
                return WORDS["draft_who"][who]
    except Exception:
        pass
    return WORDS["draft_who"]["agent"]


def _gap_who(b: dict, ex: dict | None) -> str:
    try:
        from . import exit_policy, instrument
        b = db.business(b["id"]) or b
        cur = instrument.current(b["id"])
        if not cur or not ex or ex.get("version") != cur.get("seq"):
            return ""
        terms = instrument._policy_draft(b, cur)
        if not terms or instrument._revision_only({"terms": terms}):
            return ""
        w = WORDS["draft_who"]
        how, q = instrument.gap_state(b, cur, "exit_policy")
        c = instrument.correction_of(b) or {}
        if how == "asked":
            return w["asked"].format(q=q)
        if how == "robot":
            return w["auto" if c.get("run_id") else "auto_wait"] if c.get("auto") else w["robot"]
        if how in ("self", "dismissed"):
            sub = instrument._policy_gap_sub(terms)
            if how == "self":
                sub = instrument._gap_old_self(b, cur, terms) or sub
            return w.get(f"{how}{sub}", "").format(q=q)
        if b.get("stage") in instrument.POLICY_GAP_STAGES and \
                not any(exit_policy.owner_of(t) == "member" for t in terms):
            mark = ((b.get("meta") or {}).get(instrument.GAP_AUTO_META))
            if isinstance(mark, dict) and (mark.get("version") == cur["id"] or
                                           set(terms) <= set(mark.get("missing") or [])):
                return w["ran"]
        return ""
    except Exception:
        return ""


def _sentence(clause: str) -> str:
    c = (clause or "").strip()
    if not c:
        return ""
    c = c[0].upper() + c[1:]
    return c if c[-1] in ".!?" else c + "."


def _setting_labels(keys: list[str]) -> list[str]:
    """The exit policy's settings by their registry labels (the Instrument tab's names)."""
    from . import exit_policy
    try:
        labels = {f["id"]: f.get("label") or f["id"] for f in exit_policy.fields()}
    except Exception:
        labels = {}
    return [labels.get(k, k) for k in keys]


APP_GATE_ITEMS = frozenset({2, 10, 12})
STATUS_TONES = ("member", "app", "broken", "ok", "off")


def gate_tone(g: dict, first: bool = False) -> str:
    if first:
        return "app"
    if g.get("stale"):
        return "member"
    r = g.get("result")
    if r == "pass":
        return "ok"
    if r == "checklist":
        return "app" if set(g.get("failing") or []) <= APP_GATE_ITEMS else "member"
    return "broken" if r == "fail" else "off"


def limits_words(floor: float | None, cap: float | None) -> str:
    w = WORDS_UI["limits"]
    if floor is not None and cap is not None:
        return w["both"].format(floor=money(floor), cap=money(cap))
    if floor is not None:
        return w["floor"].format(floor=money(floor))
    return w["cap"].format(cap=money(cap)) if cap is not None else ""


def verify_words(vf: dict | None) -> str:
    W = WORDS_UI["verify_words"]
    vf = vf if isinstance(vf, dict) else {}
    if not vf.get("at"):
        return W["none"]
    at = _when(vf["at"])
    if vf.get("mismatch"):
        return W["mismatch"].format(n=vf["mismatch"], at=at)
    n, k, h = (int(_num(vf.get(x)) or 0) for x in ("open", "read", "held_unread"))
    if n and not k and "read" in vf:
        return W["unread"].format(n=n, at=at, last=_when(vf["read_at"])) if _num(vf.get("read_at")) else \
            W["never_read"].format(n=n, at=at)
    if h:
        return (W["held_unread"]["one"] if h == 1 else W["held_unread"]["many"]).format(n=h, at=at)
    if n and "read" in vf and k < n:
        return W["partial"].format(k=k, n=n, at=at)
    return W["ok"].format(at=at)


def status_of(v: dict, bid: str, *, asking: Any = None, auto_build: bool = False, stale_how: str = "",
              data_wait: bool = False) -> dict:
    """The status on top of the Execute tab (view → `status`): {state, tone, pill, head, line, action, alerts} — what the exit system does now and who it waits for."""
    W = WORDS_UI["status"]
    S, G, B = v.get("service") or {}, v.get("gate") or {}, v.get("build") or {}
    act, draft = (v.get("plans") or {}).get("active"), (v.get("plans") or {}).get("draft")
    rows = v.get("table") or []
    tasks = [r for r in rows if r.get("can_mark")]
    inst = v.get("instrument")
    nxt = v.get("next") or ""
    notices = [n for n in v.get("notices") or [] if isinstance(n, str)]
    st, mode = S.get("state") or "off", S.get("mode")
    pill_mode = WORDS_UI["status_mode"].get(mode or "", "")
    build = {"op": "build", "label": B.get("label") or WORDS_UI["build"]} if B.get("can") else None
    edit = {"op": "link", "label": WORDS_UI["edit_link"], "href": inst.get("link")} if inst else None
    start = {"op": "start", "label": WORDS_UI["start"]}
    said: list[str] = []

    def take(key: str, **fmt: Any) -> str:
        want = WORDS[key].format(**fmt) if fmt else None
        pre = WORDS[key].split("{")[0]
        for n in notices:
            if (n == want) if want is not None else (len(pre) > 12 and n.startswith(pre)):
                said.append(n)
                return n
        return ""

    def out(state: str, tone: str, head: str, line: str, action: dict | None = None, pill: str = "") -> dict:
        return {"state": state, "tone": tone, "pill": pill or (W.get(state) or {}).get("pill") or "", "head": head,
                "line": line, "action": action}

    def count(d: dict, n: int) -> str:
        return (d["one"] if n == 1 else d["many"]).format(n=n)

    if st == "held_business":
        s = out("held_business", "off", W["held_business"]["head"], take("notice_held_business") or nxt)
    elif st == "held":
        s = out("held", "broken", W["held"]["head"], S.get("last_error") or nxt, start)
    elif st == "paused":
        s = out("paused", "off", W["paused"]["head"], W["paused"]["line"], start)
    elif st == "down":
        s = out("down", "broken", W["down"]["head"], S.get("last_error") or nxt)
    elif tasks:
        failing = list(G.get("failing") or [])
        line = W["toset"]["line"]
        if (v.get("switch") or {}).get("on") and mode == "checklist" and failing:
            it11 = next((i for i in G.get("items") or [] if i.get("n") == 11), {})
            line = W["toset"]["line_venue"] if failing == [11] and it11.get("verdict") == "UNVERIFIED" else \
                W["toset"]["line_waits"].format(wait=items_words(failing))
        take("notice_checklist")
        s = out("toset", "member", count(W["toset"], len(tasks)), line, pill=pill_mode)
    elif act and act.get("status") == "stale":
        s = out("stale", "app" if stale_how in ("robot", "none") else "member", W["stale"]["head"],
                take("notice_stale") or nxt,
                build if stale_how in ("button", "spent") else edit if stale_how == "bind" else None)
    elif act and mode and rows:
        if data_wait:
            s = out("waits", "app", W["waits"]["head"],
                    take("notice_data_wait") or take("notice_data_unchecked_wait") or nxt, pill=pill_mode)
        elif (S.get("venue_quiet") or {}).get("kind") == "held":
            s = out("venue", "app", W["venue"]["head"], take("notice_venue_quiet") or nxt, pill=pill_mode)
        elif held := (v.get("content") or {}).get("held"):
            take("notice_checklist")
            s = out("content", held["tone"], held["head"], held["line"], held["action"], pill=pill_mode)
        else:
            bad = st == "degraded" and bool(S.get("errors") or _num((S.get("verify") or {}).get("mismatch")) or
                                            (S.get("restarts") or 0) >= 2)
            take("notice_checklist")
            s = out("selling", "broken" if bad else "app" if st == "degraded" else "ok", count(W["selling"], len(rows)),
                    W["selling"]["line_auto" if mode == "auto" else "line_checklist"].format(
                        every=S.get("cadence_words") or every_words(S.get("cadence_s"))), pill=pill_mode)
    elif B.get("running"):
        s = out("building", "app", W["building"]["head"], nxt,
                {"op": "run", "label": WORDS_UI["open_run"], "run_id": (B.get("running") or {}).get("id")})
    elif asking:
        s = out("asks", "member", W["asks"]["head"], W["asks"]["line"].format(id=asking),
                {"op": "link", "label": W["asks"]["action"].format(id=asking), "href": f"#/b/{bid}/tasks?q={asking}"})
    elif G.get("waits_first"):
        s = out("first", "app", W["first"]["head"], take("notice_first_position") or WORDS["notice_first_position"])
    elif draft and (take("next_test_wait", seq=draft.get("seq")) or take("next_gate_wait", seq=draft.get("seq"))
                    or take("next_gate_left", seq=draft.get("seq")) or take("next_gate_held", seq=draft.get("seq"))):
        s = out("gating", "app", W["gating"]["head"], said[-1])
    elif (draft and draft.get("status") == "gated") or st == "gated":
        s = out("gate", "broken", W["gate"]["head"], nxt, build) if G.get("result") == "fail" else \
            out("gating", "app", W["gating"]["head"], nxt)
    elif draft and draft.get("status") == "building":
        s = out("unfinished", "member", W["unfinished"]["head"], nxt, build) if B.get("can") else \
            out("blocked", "member", W["blocked"]["head"], nxt, edit)
    elif draft and draft.get("status") == "failed":
        s = out("failed", "broken", W["failed"]["head"], nxt, build)
    elif act:
        no_pos = take("notice_no_positions")
        s = out("ready", "app", W["ready"]["head"], nxt or no_pos)
    elif not inst:
        s = out("none", "off", W["none"]["head"], nxt)
    elif not B.get("can"):
        s = out("blocked", "member", W["blocked"]["head"], nxt, edit)
    else:
        s = out("noplan", "app" if auto_build else "member", W["noplan"]["head"], nxt, None if auto_build else build)
    s["alerts"] = [n for n in notices if n not in said and n != s["line"]]
    return s


def view(b: dict) -> dict:
    bid = b["id"]
    act, draft = active_plan(bid), draft_plan(bid)
    ex = _instrument(b)
    inst = None
    if ex:
        inst = {"version": ex["version"], "route": ex["route"], "shortname": ex["shortname"], "family": ex["family"],
                "lines": ex.get("lines") or [], "items": ex.get("items") or [],
                "binding_status": ex.get("binding_status") or "",
                "binding_words": WORDS_UI["binding"].get(ex.get("binding_status") or "", ""),
                "missing": _draft_missing(ex.get("missing_bindings")), "errors": ex.get("validation_errors") or [],
                "missing_words": _setting_labels(_draft_missing(ex.get("missing_bindings"))),
                "missing_who": (_sentence(_draft_who(_draft_missing(ex.get("missing_bindings")), b, ex))
                                if ex.get("binding_status") == "draft" and ex.get("missing_bindings") else ""),
                "own_sale": "" if ex.get("policy") else _own_sale_words(ex),
                "version_words": WORDS_UI["version"].format(n=ex["version"]),
                "link": f"#/b/{bid}/instrument?show=exit"}
    plan = act or draft
    pdoc = (plan or {}).get("plan") or {}
    g = gate_of(b, draft or act)
    h = health(b, plan=act, draft=draft)
    table = price_table(b, act)
    rows = {t["position"]: t for t in table}
    recent = []
    for r in db.q("SELECT * FROM exit_prices WHERE business_id=? AND mode!='dry' AND kind NOT IN ('hold','verify') "
                  "ORDER BY id DESC LIMIT 20", (bid,)):
        t = rows.get(r["position_id"]) or {}
        recent.append(_event(r) | {"position": r["position_id"], "key": r["key"],
                                   "item": t.get("item") or r["key"] or r["position_id"],
                                   "when": _when(r["ts"]),
                                   "plot": plot_link(bid, r["position_id"], t.get("trade_id"))})
    h = {**h, "cadence_words": every_words(h.get("cadence_s")) if h.get("cadence_s") else "",
         "verify_text": verify_words(h.get("verify"))}
    running = _building(bid)
    asking = None if running else _asks_member(bid)
    unbuildable = WORDS["asks_member"].format(id=asking) if asking else _unbuildable(b, ex)
    cad = (plan or {}).get("cadence_s")
    first = bool(g["result"] == "fail" and draft and draft["status"] == "gated" and not act and
                 waits_for_positions(b, draft))
    lim = {"floor": table[0]["floor"], "cap": table[0]["cap"]} if table else {"floor": None, "cap": None}
    bb = db.business(bid) or b
    dw = data_wait(act) if act else None
    v = {"words": WORDS_UI, "instrument": inst, "no_instrument": WORDS_UI["no_instrument"] if not ex else "",
         "switch": consent_view(bb, mode=h.get("mode")),
         "schedule": {"cadence_s": (plan or {}).get("cadence_s"), "verify_s": (plan or {}).get("verify_s"),
                      "recommended_s": pdoc.get("cadence_s"), "why": pdoc.get("cadence_why") or "",
                      "recommended": WORDS_UI["recommended"].format(every=every_words(pdoc.get("cadence_s")),
                                                                    why=pdoc.get("cadence_why") or "")
                      if pdoc.get("cadence_s") else "",
                      "next_at": h.get("next_at"), "min_s": cadence_min_s(), "max_s": CADENCE_MAX_S,
                      "every_words": every_words(cad) if cad else "",
                      "now_words": WORDS_UI["schedule_now"].format(every=every_words(cad)) if cad else "",
                      "verify_words": every_words((plan or {}).get("verify_s"))
                      if (plan or {}).get("verify_s") else "",
                      "set_by": ((plan or {}).get("meta") or {}).get("cadence_by") or "",
                      "set_by_words": WORDS_UI["set_by"].format(who=((plan or {}).get("meta") or {})["cadence_by"])
                      if ((plan or {}).get("meta") or {}).get("cadence_by") else "",
                      "can": bool(plan), "none": "" if plan else WORDS_UI["schedule_none"]},
         "gate": {**g, "plan": (draft or act or {}).get("seq"), "waits_first": first,
                  "tone": gate_tone(g, first),
                  "result_words": WORDS_UI["gate_result"]["first_position"] if first else
                  WORDS_UI["gate_result"].get("stale" if g["stale"] else g["result"], "").format(
                      items=", ".join(map(str, g["failing"])), wait=items_words(g["failing"]), why=g["stale_why"])},
         "service": h, "mode": h.get("mode"), "table": table, "recent": recent,
         "table_words": WORDS_UI["table_" + (h.get("mode") if h.get("mode") in ("auto", "checklist") else "off")],
         "table_limits": {**lim, "words": limits_words(lim["floor"], lim["cap"])},
         "plans": {"active": _plan_view(b, act), "draft": _plan_view(b, draft)},
         "plan_lines": [x for x in (_plan_lines(draft), _plan_lines(act)) if x],
         "build": {"running": dict(running) if running else None,
                   "running_words": WORDS_UI["building"].format(title=running["title"]) if running else "",
                   "label": WORDS_UI["rebuild" if act else "build"],
                   "can": bool(ex) and not running and not unbuildable,
                   "why_not": WORDS_UI["no_instrument"] if not ex else
                   WORDS["rebuild_busy"] if running else unbuildable},
         "next": next_words(b, act, draft), "notices": h.get("notices") or [],
         "positions_link": f"#/b/{bid}/positions"}
    if pdoc.get("content"):
        from . import exit_content
        v["content"] = exit_content.tab(bb, plan, h.get("mode"), table)
    v["status"] = status_of(v, bid, asking=asking,
                            auto_build=bool(ex and not act and not draft and not running and not unbuildable and
                                            build_due(bb)),
                            stale_how=_rebuild_blocker(b, ex) if act and act["status"] == "stale" else "",
                            data_wait=bool(dw))
    return v


def content_view(b: dict) -> dict:
    """For the Pictures tab: the plan's `content` field, whether the member allowed it, the content each listing that is up has, and how many positions wait for theirs (exit_content.view)."""
    from . import exit_content
    return exit_content.view(b)


def prices(bid: str, position: str | None = None, since: float | None = None, limit: int = 1000) -> dict:
    sql = "SELECT * FROM exit_prices WHERE business_id=? AND mode!='dry' AND kind!='verify'"
    args: list[Any] = [bid]
    if position:
        sql += " AND position_id=?"
        args.append(position)
    if since:
        sql += " AND ts>?"
        args.append(float(since))
    rows = db.q(sql + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(int(limit), 5000))))[::-1]
    evs = [_event(r) | {"position": r["position_id"], "key": r["key"]} for r in rows]
    ask = [[e["ts"], e["price"]] for e in evs if e["kind"] in ("list", "reprice", "order", "accept")
           and e["status"] in ("confirmed", "sent", "mismatch") and e["price"] is not None and e["mode"] != "checklist"]
    return {"events": evs,
            "series": {"ask": ask,
                       "target": [[e["ts"], e["price"]] for e in evs if e["kind"] in PRICED and e["price"] is not None],
                       "reference": [[e["ts"], e["reference"]] for e in evs if e.get("reference") is not None],
                       "floor": [[e["ts"], e["floor"]] for e in evs if e.get("floor") is not None and
                                 e["kind"] != "revise"],
                       "fills": [[e["ts"], e["price"], e["qty"]] for e in evs if e["kind"] == "fill"]},
            "words": {k: WORDS_UI[k] for k in ("actions", "statuses", "modes", "price_changes", "plot", "columns")}}


def summaries(bids: Any, pids: list[str]) -> dict[str, dict]:
    """Per position (the Positions tab — positions_book reads this, writing nothing): its last list price, target, reference, number of price changes, last fill, floor and cap."""
    if not pids:
        return {}
    bl = [bids] if isinstance(bids, str) else [x for x in (bids or []) if x]
    pm = ",".join("?" * len(pids))
    where = f"position_id IN ({pm}) AND mode!='dry' AND kind NOT IN ('verify','revise')"
    args: list[Any] = list(pids)
    if bl:
        where = f"business_id IN ({','.join('?' * len(bl))}) AND " + where
        args = [*bl, *pids]
    setc = "kind IN ('list','reprice','order','accept') AND status IN ('confirmed','sent','mismatch') AND " \
           "mode!='checklist'"
    agg = db.q(f"SELECT position_id, SUM(CASE WHEN {setc} THEN 1 ELSE 0 END) changes, "
               f"MAX(CASE WHEN {setc} THEN id END) list_id, "
               f"MAX(CASE WHEN kind IN ('list','reprice','order','accept','closeout') AND price IS NOT NULL AND "
               f"mode!='member' THEN id END) target_id, MAX(CASE WHEN reference IS NOT NULL THEN id END) ref_id, "
               f"MAX(CASE WHEN kind='fill' THEN id END) fill_id, "
               f"MAX(CASE WHEN floor IS NOT NULL THEN id END) floor_id, "
               f"MAX(CASE WHEN cap IS NOT NULL THEN id END) cap_id, MAX(id) last_id FROM exit_prices WHERE {where} "
               f"GROUP BY position_id", args)
    ids = {i for r in agg for k in ("list_id", "target_id", "ref_id", "fill_id", "floor_id", "cap_id", "last_id")
           if (i := r.get(k)) is not None}
    rows = {r["id"]: r for r in db.q(f"SELECT id, price, reference, qty, ts, floor, cap FROM exit_prices WHERE id IN "
                                     f"({','.join('?' * len(ids))})", list(ids))} if ids else {}
    g = lambda r, k: rows.get(r.get(k)) or {}
    out: dict[str, dict] = {}
    for r in agg:
        f = g(r, "fill_id")
        out[r["position_id"]] = {
            "list_price": g(r, "list_id").get("price"), "target": g(r, "target_id").get("price"),
            "reference": g(r, "ref_id").get("reference"), "changes": int(r["changes"] or 0),
            "last_fill": {"price": f.get("price"), "qty": f.get("qty"), "ts": f.get("ts")} if f else None,
            "floor": g(r, "floor_id").get("floor"), "cap": g(r, "cap_id").get("cap"),
            "last_at": g(r, "last_id").get("ts")}
    return out



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    bid = b["id"]
    plan = active_plan(bid)
    if (db.business(bid) or b).get("autopilot_exit") and (not plan or mode_of(b, plan)[0] is None) and \
            open_positions_count(bid):
        d = draft_plan(bid)
        pl = d or plan
        g = gate_of(b, pl) if pl else {"failing": [], "stale": False}
        ex = _instrument(b)
        RF = WORDS["review_fix"]
        current = bool(pl) and pl["status"] != "stale" and bool(ex) and pl.get("instrument_seq") == ex.get("version")
        fix = RF["regate"] if current and g.get("stale") else RF["fails"] if current else RF["rebuild"].format(
            then=WORDS["stale_then"][_rebuild_blocker(b, ex)].format(n=(ex or {}).get("version")))
        out.append({"check": "exit_not_runnable", "problem": "automatic execution is on, but no exit plan may run",
                    "evidence": (RF["evidence_stale"] if g.get("stale") else RF["evidence"]).format(
                        seq=pl["seq"], status=pl["status"], items=", ".join(map(str, g["failing"])) or "—")
                    if pl else "no exit plan", "fix": fix, "applied": False})
        health_row(bid, (d or plan or {}).get("id"), "review", False, out[-1]["problem"])
    d = draft_plan(bid)
    gw = ((d or {}).get("meta") or {}).get("gate_wait")
    if isinstance(gw, dict) and now - float(gw.get("since") or gw.get("at") or now) >= GATE_WAIT_REPORT_S:
        out.append({"check": "exit_gate_waiting", "problem": "the exit plan's gate has waited long to be run",
                    "evidence": WORDS["review_gate_wait"].format(seq=d["seq"], since=_when(gw.get("since") or gw.get("at")),
                                                                 tries=int(gw.get("tries") or 0),
                                                                 why=str(gw.get("detail") or "—")[:300]),
                    "fix": "reported — the app runs the gate again by itself when its memory is free (Resources panel)",
                    "applied": False})
    if (b.get("meta") or {}).get(HAS_PLANS):
        from . import exit_content
        out += exit_content.review(b, now, apply)
    if not plan:
        return out
    cad = plan.get("cadence_s") or CADENCE_DEFAULT_S
    if plan["status"] in ("ready", "running") or \
            (plan["status"] == "stale" and (plan.get("meta") or {}).get("ready_once")):
        try:
            dc = _data_check(b, plan, now, force=True)
        except Exception:
            dc = None
        if dc and dc.get("ok") is False:
            waits = data_wait(plan_by_id(plan["id"]) or plan)
            out.append({"check": "exit_reference_stale", "problem": "the data the exit reads is too old for the policy",
                        "evidence": dc.get("words") or "", "applied": False,
                        "fix": "reported — the policy says wait: every position is held (no new price, no price item) "
                               "until the collectors bring fresh data; the close-out at H still goes" if waits else
                               "reported — automatic execution waits (checklist mode) until the collectors bring "
                               "fresh data"})
        du = ((plan_by_id(plan["id"]) or plan).get("meta") or {}).get("data_undecided")
        if isinstance(du, dict) and du.get("since") and not (dc and dc.get("ok") is False):
            out.append({"check": "exit_reference_unchecked", "problem": "the data the exit reads could not be checked",
                        "evidence": WORDS["notice_data_unchecked"].format(since=_when(du["since"]),
                                                                        why=du.get("why") or "—"),
                        "applied": False, "fix": "reported — checked again, less often; past the policy's max age it "
                                                 "counts as data too old (checklist mode)"})
    ok, why = should_run(b, plan)
    if ok and plan["status"] == "running" and not live(bid):
        applied = False
        if apply:
            svc = _svc(plan)
            if now >= float(svc.get("next_start_at") or 0):
                applied = start(b, plan, why="the state review found it not running")
        out.append({"check": "exit_service_down", "problem": "the exit service is not running",
                    "evidence": f"plan #{plan['seq']} running, no child process", "fix": "started again",
                    "applied": applied})
    if ok and live(bid) and now - _procs[bid]["started"] > 3 * cad:
        dec = {**(((plan.get("meta") or {}).get("decided")) or {}), **(_decided.get(bid) or {})}
        late = [p["id"] for p in open_positions(b) if now - float(dec.get(p["id"]) or 0) > 3 * cad]
        if late:
            out.append({"check": "exit_undecided", "problem": f"{len(late)} open positions got no decision",
                        "evidence": f"none for 3 cadences ({every_words(3 * cad)}): {', '.join(late[:5])}",
                        "fix": "reported — the repricer must decide (or hold) every position", "applied": False})
    p = _procs.get(bid)
    child = p if p and _alive(p) and p.get("plan") == plan["id"] and \
        now - max(float(p.get("started") or 0.0), _alive_at(bid, plan) or 0.0) <= _stale_after(cad) else None
    bt = _beats.get(bid) or {}
    ended = _num(bt.get("cycle")) if child and bt.get("plan") == plan["id"] and bt.get("at") else None

    def spared(r: dict) -> bool:
        if not child or float(r["ts"]) < float(child["started"]) - 1.0:
            return False
        c = _num(r.get("cycle"))
        return ended is None or c is None or c > ended
    sent = [r for r in db.q("SELECT id, position_id, kind, ts, json_extract(data,'$.cycle') cycle FROM exit_prices "
                            "WHERE business_id=? AND status='sent' AND ts<?", (bid, now - SENT_CONFIRM_S))
            if not spared(r)]
    if lost := [r["id"] for r in sent if r["kind"] == "revise"]:
        from . import exit_content
        if apply:
            exit_content.lost(lost)
        out.append(exit_content.lost_finding(lost, apply))
        sent = [r for r in sent if r["kind"] != "revise"]
    if sent:
        if apply:
            db.x(f"UPDATE exit_prices SET status='unknown' WHERE status='sent' AND id IN ({','.join('?' * len(sent))})",
                 [r["id"] for r in sent])
            health_row(bid, plan["id"], "review", False, f"{len(sent)} venue actions with no result after "
                                                         f"{int(SENT_CONFIRM_S / 60)} min")
        out.append({"check": "exit_sent_unconfirmed", "problem": f"{len(sent)} venue actions never confirmed",
                    "evidence": ", ".join(f"#{r['id']} {r['kind']} {r['position_id']}" for r in sent[:5]),
                    "fix": "marked unknown — never sent again until the venue check (or a late result) says what "
                           "happened", "applied": bool(apply)})
    late = _unsettled(bid, plan, now)
    if apply:
        for r in _unsettled(bid, plan, now, limit=None, sells_checked=True):
            _ask_unknown_sale(b, r)
        for t in db.q("SELECT id, ref FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                      "ref LIKE 'exit-act:%'", (bid,)):
            r = db.q1("SELECT e.id, e.status, p.status pst, p.gone_at FROM exit_prices e LEFT JOIN positions p ON "
                      "p.id=e.position_id WHERE e.id=? AND e.business_id=?", (str(t["ref"]).split(":", 1)[1], bid))
            if not r or r["status"] != "unknown":
                _put_away_act_question(bid, str(t["ref"]).split(":", 1)[1], WORDS["unknown_settled"])
            elif r["pst"] not in OPEN_POS or r["gone_at"] is not None:
                _put_away_act_question(bid, r["id"], WORDS["act_position_closed"])
    vq = venue_quiet(bid, plan, now)
    told = (plan.get("meta") or {}).get("venue_quiet") or {}
    if vq:
        if vq["kind"] == "held":
            late = [r for r in late if r["checked"]]
        vf = (plan.get("meta") or {}).get("verify") or {}
        every = every_words(min(cad, VENUE_RECHECK_MAX_S))
        tell = bool(apply) and now - vq["since"] >= VENUE_TELL_S and not told.get("told_at")
        if tell:
            wq = WORDS["venue_quiet_held" if vq["kind"] == "held" else "venue_quiet_unread"]
            db.notify(bid, "info", WORDS["venue_quiet_bell"].format(
                name=b.get("name") or bid, since=_when(vq["since"]), every=every,
                what=(wq["one"] if vq["n"] == 1 else wq["many"]).format(n=vq["n"])))
            _meta(plan, venue_quiet={"since": vq["since"], "kind": vq["kind"], "told_at": now})
        out.append({"check": "exit_venue_quiet",
                    "problem": WORDS["notice_venue_quiet"].format(since=_when(vq["since"]), n=vq["n"], every=every)
                    if vq["kind"] == "held" else WORDS["venue_unread_problem"].format(n=vq["n"],
                                                                                      since=_when(vq["since"])),
                    "evidence": f"last check {_when(vf.get('at'))}; last reading {_when(vf.get('read_at'))}; the "
                                f"member told {_when(now if tell else told.get('told_at'))}",
                    "fix": WORDS["venue_quiet_fix"].format(every=every, tell=every_words(VENUE_TELL_S)),
                    "applied": tell})
    elif told and apply:
        _meta(plan, venue_quiet=None)
    if late:
        out.append({"check": "exit_unknown_unsettled", "problem": WORDS["notice_unsettled"].format(
            n=len(late), age=every_words(round(now - min(float(r["ts"]) for r in late)))),
            "evidence": ", ".join(f"#{r['id']} {r['kind']} {r['position_id']}" for r in late[:5]),
            "fix": "reported — verify() settles them (the venue check); a sale it cannot tell about is asked of the "
                   "member", "applied": False})
    shut = [r["id"] for r in db.q(f"SELECT id FROM positions WHERE business_id=? AND (status NOT IN "
                                  f"({','.join('?' * len(OPEN_POS))}) OR gone_at IS NOT NULL) AND updated_at>? "
                                  "ORDER BY updated_at DESC LIMIT 200", (bid, *OPEN_POS, now - 30 * 86400))]
    up = _asks_up(bid, shut) if shut else []
    if up:
        out.append({"check": "exit_listing_of_closed_position",
                    "problem": f"{len(up)} positions the ledger closed still have an ask on the venue",
                    "evidence": ", ".join(up[:5]), "applied": False,
                    "fix": "reported — take the listing down on the venue (the units are no longer held)"})
    open_ids = {p["id"] for p in open_positions(b)}
    gone = [t for t in db.q("SELECT id, ref, title FROM tasks WHERE business_id=? AND list='checklist' AND "
                            "status='open' AND ref LIKE 'exit:%'", (bid,)) if t["ref"][len(TASK_REF):] not in open_ids]
    if gone:
        if apply:
            _withdraw(b, None, open_ids, {})
        out.append({"check": "exit_items_of_closed_positions",
                    "problem": f"{len(gone)} price items of positions no longer open",
                    "evidence": "; ".join(f"#{t['id']} {t['title']}" for t in gone[:3]),
                    "fix": "put away (their position is no longer open)", "applied": bool(apply)})
    waiting = db.q("SELECT id, title, updated_at FROM tasks WHERE business_id=? AND list='checklist' AND status='open' "
                   "AND ref LIKE 'exit:%' AND updated_at<?", (bid, now - 2 * cad))
    if waiting:
        out.append({"check": "exit_tasks_waiting", "problem": f"{len(waiting)} prices wait for the member",
                    "evidence": "; ".join(f"#{t['id']} {t['title']}" for t in waiting[:3]),
                    "fix": "reported — the member's checklist shows them", "applied": False})
    if out:
        health_row(bid, plan["id"], "review", not any(f["check"] in ("exit_service_down", "exit_sent_unconfirmed",
                                                                     "exit_unknown_unsettled", "exit_venue_quiet")
                                                      for f in out), "; ".join(f["problem"] for f in out))
    return out


def _asks_up(bid: str, pids: list[str]) -> list[str]:
    out = []
    px = _prices(bid, pids)
    lp = _latest(bid, pids, PRICE_SQL)
    for pid, x in px.items():
        if x.get("listed") is None or x.get("seen") is None:
            continue
        at = float(x.get("listed_at") or 0.0)
        if db.q1("SELECT 1 FROM exit_prices WHERE business_id=? AND position_id=? AND kind IN ('accept','closeout') AND "
                 "status='confirmed' AND mode!='dry' AND ts>=? LIMIT 1", (bid, pid, at)):
            continue
        lq = _num((lp.get(pid) or {}).get("qty"))
        sold = _num((db.q1("SELECT SUM(qty) q FROM exit_prices WHERE business_id=? AND position_id=? AND kind='fill' "
                           "AND status='confirmed' AND mode!='dry' AND ts>=?", (bid, pid, at - FILL_CLOCK_SLACK_S))
                     or {}).get("q")) or 0.0
        if lq and sold >= lq - 1e-9:
            continue
        out.append(pid)
    return out


def withdraw_closed(b: dict) -> int:
    try:
        ids = {r["id"] for r in db.q(f"SELECT id FROM positions WHERE business_id=? AND status IN "
                                     f"({','.join('?' * len(OPEN_POS))}) AND gone_at IS NULL", (b["id"], *OPEN_POS))}
        n = _withdraw(b, None, ids, {})
        for t in db.q("SELECT t.ref, e.position_id FROM tasks t JOIN exit_prices e ON e.id=CAST(substr(t.ref, 10) AS "
                      "INTEGER) WHERE t.business_id=? AND t.list='question' AND t.status='open' AND t.ref LIKE "
                      "'exit-act:%'", (b["id"],)):
            if t["position_id"] not in ids:
                _put_away_act_question(b["id"], str(t["ref"]).split(":", 1)[1], WORDS["act_position_closed"])
        if (b.get("meta") or {}).get(HAS_PLANS):
            from . import exit_content
            exit_content.closed(b)
        return n
    except Exception as e:
        events.emit("error", f"the exit price items of closed positions were not put away: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return 0


def _unsettled(bid: str, plan: dict | None, now: float, *, limit: int | None = 20,
               sells_checked: bool = False) -> list[dict]:
    if not plan:
        return []
    cad = float(plan.get("cadence_s") or CADENCE_DEFAULT_S)
    after = max(2 * float(plan.get("verify_s") or VERIFY_DEFAULT_MIN_S), 3 * cad)
    rows = db.q("SELECT e.id, e.kind, e.position_id, e.key, e.ts, e.price, e.qty, e.venue, e.data, EXISTS (SELECT 1 "
                "FROM exit_prices v WHERE v.business_id=e.business_id AND v.position_id=e.position_id AND "
                "v.kind='verify' AND v.id>e.id) checked FROM exit_prices e JOIN positions o ON o.id=e.position_id AND "
                f"o.business_id=e.business_id AND o.status IN ({','.join('?' * len(OPEN_POS))}) AND o.gone_at IS NULL "
                "WHERE e.business_id=? AND e.status='unknown' AND e.mode='auto' AND e.kind!='revise' AND e.ts<? "
                + ("AND e.kind IN ('accept','closeout','order') AND NOT EXISTS (SELECT 1 FROM tasks t WHERE "
                   "t.business_id=e.business_id AND t.list='question' AND t.ref='exit-act:'||e.id) "
                   if sells_checked else "") + "ORDER BY e.id" + (f" LIMIT {int(limit)}" if limit else ""),
                (*OPEN_POS, bid, now - after))
    return [r for r in rows if r["checked"]] if sells_checked else rows


RETIRED_KEPT = 10


def _trim_retired(dry: bool) -> int:
    n = 0
    rows = db.q("SELECT id, business_id, meta FROM exit_plans e WHERE status='retired' AND (SELECT COUNT(*) FROM "
                "exit_plans x WHERE x.business_id=e.business_id AND x.status='retired' AND x.seq>e.seq)>=?",
                (RETIRED_KEPT,))
    for r in rows:
        meta = db.jload(r.get("meta"), {}) or {}
        heavy = bool(meta.get("memo")) or any(isinstance(meta.get(k), dict) and
                                              any(x in meta[k] for x in ("items", "sample", "decisions"))
                                              for k in ("discover", "retro", "test"))
        gates = int((db.q1("SELECT COUNT(*) n FROM exit_gate_checks WHERE plan_id=?", (r["id"],)) or {}).get("n") or 0)
        if not heavy and not gates:
            continue
        n += (1 if heavy else 0) + gates
        if dry:
            continue
        if heavy:
            meta.pop("memo", None)
            for k in ("discover", "retro", "test"):
                if isinstance(meta.get(k), dict):
                    meta[k] = {kk: vv for kk, vv in meta[k].items() if kk not in ("items", "sample", "decisions")}
            db.update("exit_plans", "id", r["id"], {"meta": db.jdump(meta)})
        if gates:
            db.x("DELETE FROM exit_gate_checks WHERE plan_id=?", (r["id"],))
    return n


def prune(now: float | None = None, dry: bool = False) -> int:
    now = time.time() if now is None else now
    n = _trim_retired(dry)
    with _lock:
        for sql, args in (("FROM exit_health WHERE ts<?", (now - HEALTH_KEEP_DAYS * 86400,)),
                          ("FROM exit_prices WHERE ts<? AND mode='dry'", (now - 7 * 86400,)),
                          ("FROM exit_prices WHERE ts<? AND kind='verify' AND status='confirmed'",
                           (now - VERIFY_KEEP_DAYS * 86400,)),
                          ("FROM exit_prices WHERE ts<? AND (status='failed' OR (status='skipped' AND "
                           "json_extract(data,'$.not_acted')))", (now - VERIFY_KEEP_DAYS * 86400,)),
                          ("FROM exit_prices WHERE ts<?", (now - PRICES_KEEP_DAYS * 86400,)),
                          ("FROM exit_gate_checks WHERE id NOT IN (SELECT id FROM exit_gate_checks g WHERE "
                           "g.plan_id=exit_gate_checks.plan_id ORDER BY id DESC LIMIT 20)", ())):
            n += int((db.q1("SELECT COUNT(*) n " + sql, args) or {}).get("n") or 0)
            if not dry:
                db.x("DELETE " + sql, args)
    return n



def agents_line(b: dict) -> str:
    return robot_rule(b)


def stage_line(b: dict) -> str:
    """The Execute and Operate prompts: the exit system's state and the rule."""
    try:
        act, draft = active_plan(b["id"]), draft_plan(b["id"])
        return f"Exit: {next_words(b, act, draft)} {robot_rule(b)} (`hcb exit show`; skills/exit.md)"
    except Exception:
        return robot_rule(b)



SCRIPT_COMMANDS = frozenset({"exit_state", "exit_decisions", "exit_result", "exit_verify", "exit_heartbeat",
                             "exit_may_act", "position_list", "vault_get", "vault_list", "embed", "datagw", "whoami",
                             "note", "listing_content", "image_hosted"})
EXIT_WRITE_COMMANDS = ("exit_plan", "exit_gate", "exit_test", "exit_record", "exit_discover", "exit_retro")
CHILD_COMMANDS = frozenset({"exit_decisions", "exit_result", "exit_verify", "exit_heartbeat", "exit_may_act"})
ROBOT_REFUSED = frozenset({"trade_propose", "trade_commit", "trade_cart", "trade_size", "pay_check", "p34_fit",
                           "menu_ready", "menu_no_trade", "instrument_set", "instrument_lines_set",
                           "instrument_competition_set", "instrument_bounds_set", "instrument_regroup_none",
                           "instrument_proposal_withdraw", "instrument_discrepancy_withdraw",
                           "groups_review", "portfolio_status",
                           "costs_set", "costs_rebuilt", "risk_paths", "risk_propose", "risk_rebuilt", "recon_score",
                           "image_create", "image_edit", "image_cutout"})


def _role(ctx: dict) -> str:
    if not ctx.get("run_id"):
        return ""
    r = db.q1("SELECT role FROM runs WHERE id=?", (ctx["run_id"],))
    return (r or {}).get("role") or ""


def is_service(ctx: dict) -> bool:
    return str(ctx.get("script") or "").startswith(SCRIPT_PREFIX)


def command_refusal(cmd: str, body: dict, ctx: dict) -> str | None:
    if is_service(ctx):
        if str(ctx.get("script")) != f"{SCRIPT_PREFIX}{ctx.get('business_id')}":
            return WORDS["script_other"].format(script=ctx.get("script"))
        if cmd not in SCRIPT_COMMANDS:
            name = ((ctx.get("b") or {}).get("name")) or ctx.get("business_id")
            return WORDS["script_only"].format(name=name, cmds=", ".join(sorted(SCRIPT_COMMANDS)), cmd=cmd)
        return None
    if cmd in CHILD_COMMANDS:
        return WORDS["child_only"].format(cmd=cmd.split("_", 1)[1])
    if cmd == "checklist_done" and ctx.get("business_id"):
        r = db.q1("SELECT ref FROM tasks WHERE id=? AND business_id=? AND list='checklist'",
                  ((body or {}).get("id"), ctx["business_id"]))
        if r and str(r.get("ref") or "").startswith((TASK_REF, "exit-content:")):
            return WORDS["price_item_member"].format(id=(body or {}).get("id"))
    if cmd in ROBOT_REFUSED and _role(ctx) == ROLE:
        return WORDS["robot_refused"].format(cmd=cmd)
    return None


def _ctx_b(ctx: dict) -> dict:
    from .agent_api import Bad
    if not ctx.get("b"):
        raise Bad(WORDS["no_business"])
    return ctx["b"]


def _by(ctx: dict) -> str:
    return "the exit service" if is_service(ctx) else f"the robot (run {ctx.get('run_id')})" if ctx.get("run_id") \
        else "a robot"


def _wrap(fn):
    def call(ctx, body):
        from .agent_api import Bad
        try:
            return fn(ctx, body or {})
        except TemporaryInvalid as e:
            from .agent_api import Temporary
            raise Temporary("; ".join(e.errors)) from None
        except Unavailable as e:
            raise HTTPException(e.status, detail={"errors": e.errors, "unavailable": True, "code": e.code}) from None
        except Invalid as e:
            raise Bad(e.errors) from None
        except Refused as e:
            raise Bad(e.words) from None
    return call


def _plan_for(b: dict, body: dict) -> dict:
    plan = plan_by_id(body.get("plan")) if body.get("plan") is not None else \
        (active_plan(b["id"]) or draft_plan(b["id"]))
    if not plan or plan["business_id"] != b["id"]:
        raise Invalid([WORDS["plan_first"]])
    return plan


def _cmd_show(ctx, body):
    return robot_view(_ctx_b(ctx))


def _cmd_plan(ctx, body):
    b = _ctx_b(ctx)
    plan = record_plan(b, body.get("doc"), by=_by(ctx), run_id=ctx.get("run_id"))
    return {"ok": True, "plan": plan["seq"], "status": plan["status"], "cadence_s": plan["cadence_s"],
            "note": "Next: `hcb exit test` (a dry run of exit/repricer.py), then `hcb exit gate`."}


def _cmd_test(ctx, body):
    b = _ctx_b(ctx)
    return run_test(b, plan_by_id(body["plan"]) if body.get("plan") else None, by=_by(ctx))


def _cmd_discover(ctx, body):
    return discover(_ctx_b(ctx), body, by=_by(ctx), run_id=ctx.get("run_id"))


def _cmd_retro(ctx, body):
    return retro(_ctx_b(ctx), body.get("doc"), by=_by(ctx), run_id=ctx.get("run_id"))


def _cmd_gate(ctx, body):
    b = _ctx_b(ctx)
    try:
        out = run_gate(b, by=_by(ctx))
    except TemporaryInvalid as e:
        d = draft_plan(b["id"])
        if d and (d.get("meta") or {}).get("gate_wait"):
            raise TemporaryInvalid([*e.errors, WORDS["gate_wait"]]) from None
        raise
    return {"ok": out["result"] != "fail", **out}


def _cmd_record(ctx, body):
    return record_event(_ctx_b(ctx), body, by=_by(ctx), run_id=ctx.get("run_id"))


def _cmd_state(ctx, body):
    b = _ctx_b(ctx)
    dry = bool(body.get("dry")) or not is_service(ctx)
    plan = _plan_for(b, body)
    if is_service(ctx) and not dry:
        if not _svc_ok(plan, body):
            return {"stop": True, "why": WORDS["svc_other"]}
        ok, why = should_run(b, plan)
        if not ok or plan["id"] != (active_plan(b["id"]) or {}).get("id"):
            return {"stop": True, "why": why or WORDS["why"]["other_plan"]}
        mode, notes = mode_of(b, plan)
        return {**state(b, plan, mode or "checklist", cycle=int(_num(body.get("cycle")) or 0)), "notices": notes}
    return state(b, plan, "dry", cycle=int(_num(body.get("cycle")) or 0), dry=True)


def _cmd_decisions(ctx, body):
    b = _ctx_b(ctx)
    plan = _plan_for(b, body)
    if body.get("dry"):
        tok = str(body.get("token") or "")
        with _lock:
            t = _tests.get(b["id"])
        if not t or t.get("token") != tok:
            raise Invalid([WORDS["http"]["dry_token"]])
        return record_decisions(b, plan, body.get("decisions"), mode="dry", cycle=int(_num(body.get("cycle")) or 0),
                                token=tok)
    mode, _ = mode_of(b, plan)
    if not mode or plan["id"] != (active_plan(b["id"]) or {}).get("id") or not _svc_ok(plan, body):
        return {"stop": True, "mode": None, "accepted": [], "refused": [], "act": []}
    return record_decisions(b, plan, body.get("decisions"), mode=mode, cycle=int(_num(body.get("cycle")) or 0),
                            memo=body.get("memo"), content=body.get("content"))


def _cmd_result(ctx, body):
    return record_result(_ctx_b(ctx), body)


def _cmd_verify(ctx, body):
    b = _ctx_b(ctx)
    return record_verify(b, _plan_for(b, body), body.get("items"))


def _cmd_may_act(ctx, body):
    b = _ctx_b(ctx)
    return may_act(b, _plan_for(b, body), body)


def _cmd_heartbeat(ctx, body):
    b = _ctx_b(ctx)
    plan = _plan_for(b, body)
    if not body.get("dry") and not _svc_ok(plan, body):
        return {"ok": False, "stop": True, "why": WORDS["svc_other"]}
    return beat(b, plan, body, dry=bool(body.get("dry")))


def _cmd_embed(ctx, body):
    from . import embeddings
    b = _ctx_b(ctx)
    try:
        return embeddings.command(b, body, run_id=ctx.get("run_id"))
    except embeddings.EmbedError as e:
        raise _embed_refusal(e, e.words) from None


def _cmd_listing_content(ctx, body):
    """{positions: [ids]} -> {position id: its title, text, pictures…} of the business's own open positions; {waiting: true} -> what the kit's prepare() reads of the exit system's state."""
    from . import exit_content
    if body.get("waiting"):
        return exit_content.pictures_state(_ctx_b(ctx))
    return exit_content.full_for(_ctx_b(ctx), body.get("positions"))


def _cmd_image_hosted(ctx, body):
    """{venue, account, images: [ids]} -> where the marketplace keeps them; with `save` the addresses it gave."""
    from . import listing_hosting
    return listing_hosting.command(_ctx_b(ctx), body)


def _embed_refusal(e: Any, words: str) -> Invalid:
    from . import embeddings
    if e.temporary:
        return TemporaryInvalid([words])
    if e.code in embeddings.UNAVAILABLE_CODES:
        return Unavailable([words], status=e.status, code=e.code)
    return Invalid([words])


COMMANDS = {"exit_show": _cmd_show, "exit_plan": _cmd_plan, "exit_test": _cmd_test, "exit_discover": _cmd_discover,
            "exit_retro": _cmd_retro, "exit_gate": _cmd_gate, "exit_record": _cmd_record, "exit_state": _cmd_state,
            "exit_decisions": _cmd_decisions, "exit_result": _cmd_result, "exit_verify": _cmd_verify,
            "exit_heartbeat": _cmd_heartbeat, "exit_may_act": _cmd_may_act, "embed": _cmd_embed,
            "listing_content": _cmd_listing_content, "image_hosted": _cmd_image_hosted}


def register_agent_commands() -> None:
    """`hcb exit …` and `hcb embed` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in COMMANDS.items():
        handler(name)(_wrap(fn))



@router.get("/api/businesses/{bid}/exit")
def get_exit(bid: str, request: Request = None):
    v = view(_biz(bid))
    if v.get("content") and request is not None:
        from . import app_access, exit_content
        if app_access.viewer(request)["guest"]:
            return exit_content.for_guest(v)
    return v


@router.get("/api/businesses/{bid}/exit/prices")
def get_prices(bid: str, position: str | None = None, since: float | None = None, limit: int = 1000):
    _biz(bid)
    return prices(bid, position, since, limit)


@router.get("/api/businesses/{bid}/exit/logs")
def get_logs(bid: str, n: int = 200):
    _biz(bid)
    return {"text": logs(bid, n)}


@router.get("/api/businesses/{bid}/exit/consent")
def get_consent(bid: str):
    return consent_view(_biz(bid))


@router.post("/api/businesses/{bid}/exit-content-consent")
def post_content_consent(bid: str, body: dict = Body(default={}), request: Request = None):
    from . import bizproc_view, exit_content
    if request is not None:
        bizproc_view.member_only(request)
    b = _biz(bid)
    on = (body or {}).get("on")
    if not isinstance(on, bool):
        raise HTTPException(422, exit_content.WORDS["err"]["on"])
    return {"said": exit_content.allow(b, on, caller.label(request))}


@router.get("/api/businesses/{bid}/exit/content/{task}")
def get_item_content(bid: str, task: int, request: Request = None):
    """What an open listing item puts on its listing: the title, the text, the pictures."""
    from . import app_access, exit_content
    if request is not None and app_access.viewer(request)["guest"]:
        raise HTTPException(403, exit_content.WORDS["err"]["guest"])
    return exit_content.item_view(_biz(bid), task)


@router.post("/api/businesses/{bid}/exit/schedule")
def post_schedule(bid: str, body: dict = Body(default={}), request: Request = None):
    return set_schedule(_biz(bid), body or {}, caller.label(request))


@router.post("/api/businesses/{bid}/exit/service/{op}")
def post_service(bid: str, op: str, request: Request = None):
    b = _biz(bid)
    who = caller.label(request)
    if op == "start" and not caller.is_member(who) and (active_plan(bid) or {}).get("status") == "held":
        raise HTTPException(403, WORDS["http"]["held_member"])
    return service_op(b, op, who)


@router.post("/api/businesses/{bid}/exit/build")
def post_build(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    who = caller.label(request)
    steer = str((body or {}).get("steer") or "").strip()[:2000]
    if steer:
        from . import secretscan
        if secretscan.find(steer):
            raise HTTPException(422, WORDS["http"]["steer_secret"])
    try:
        rid = queue_build(b, steer=steer, why=f"asked by {who}", who=who, member=True)
    except Refused as e:
        raise HTTPException(409, e.words) from None
    if not rid:
        raise HTTPException(409, WORDS["rebuild_busy"])
    return {"ok": True, "run_id": rid, "view": view(db.business(bid))}


@router.post("/api/businesses/{bid}/exit/gate/accept")
def post_accept(bid: str, body: dict = Body(default={}), request: Request = None):
    from . import bizproc_view
    if request is not None:
        bizproc_view.member_only(request)
    b = _biz(bid)
    try:
        n = int((body or {}).get("item"))
    except (TypeError, ValueError):
        raise HTTPException(422, WORDS["http"]["item"]) from None
    try:
        accept_item(b, n, caller.label(request))
    except TemporaryInvalid as e:
        raise HTTPException(503, {"errors": e.errors, "temporary": True}) from None
    from . import bizproc
    bizproc.switched(bid)
    return view(db.business(bid))


@router.post("/api/businesses/{bid}/exit/prices/set")
def post_mark_set(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    body = body or {}
    if body.get("content"):
        from . import exit_content
        t = db.q1("SELECT * FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND status='open' ORDER BY id "
                  "DESC LIMIT 1", (bid, f"{TASK_REF}{body.get('position') or ''}"))
        if t and (refusal := exit_content.item_refusal(t, "done", body)):
            raise HTTPException(409, refusal)
    out = mark_set(b, str(body.get("position") or ""), body.get("price"), caller.label(request),
                   str(body.get("note") or ""))
    return {**out, "view": view(db.business(bid))}
