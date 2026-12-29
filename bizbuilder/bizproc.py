"""The execution process of a business (the Execute tab): the record, its tables and its state machine."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events, workflow_schema

router = APIRouter()

SIGNAL = "process"
CATEGORY = "process"
SINCE_SETTING = "bizproc_since"
PROFIT_TARGET = 1000.0
TARGET_SETTING = "process_profit_target"
TARGET_MAX = 1e9
FILE = "process/process.json"
DOC_FILE = "process/PROCESS.md"
VERSIONS_KEPT = 50
STEPS_MAX = 24

KINDS = ("onboard", "buy", "pay", "notify", "transit", "receive", "inspect", "transform", "transfer",
         "digital_transfer", "list", "sell", "returns", "liquidate", "write_off", "settle", "negotiate", "other")
MODES = ("app", "api", "code", "mail", "agent", "member")
ENGINES = ("placing", "exit", "write_off")
ENGINE_KINDS = {"placing": ("buy", "pay"), "exit": ("list", "sell", "liquidate"), "write_off": ("write_off",)}
EXIT_WORKS = ("ok", "starting", "ready")
PER = ("portfolio", "line", "unit", "period", "once")
VERDICTS = ("no_channel", "manual", "capacity", "time", "economics", "access")

ENDS = ("sold", "liquidated", "written_off", "lost", "returned", "cancelled")

STEP_STATES = ("searching", "unscalable", "setup", "live", "failed", "attention")
STATES = ("none", "assessing", "sourcing", "unscalable", "setup", "live", "failed", "attention")
DOT = {"none": "gray", "assessing": "gray-blink", "sourcing": "yellow-blink", "unscalable": "red",
       "setup": "green-blink", "live": "green", "failed": "green-red", "attention": "green-yellow"}
STEP_DOT = {"searching": "yellow-blink", "unscalable": "red", "setup": "green-blink", "live": "green",
            "failed": "green-red", "attention": "green-yellow"}

WORDS = {
    "state": {
        "none": "Not assessed yet",
        "assessing": "The robot is working out the business process",
        "sourcing": "Finding who or what carries out each step",
        "unscalable": "Not scalable: part of the process has no automatic channel",
        "setup": "Full auto is possible: every step has a way to run without a person, and some are not running yet",
        "live": "Full auto: every step runs without a person and answers its health check",
        "failed": "A step of the process stopped answering",
        "attention": "The process needs your attention",
    },
    "short": {"none": "Not assessed", "assessing": "Assessing", "sourcing": "Finding channels",
              "unscalable": "Not scalable", "setup": "Full auto possible", "live": "Full auto", "failed": "Step down",
              "attention": "Needs attention"},
    "by_hand": {"short": "Full auto ready",
                "state": "Every step is built and tested. The member's switch is all that is left"},
    "partly": {"short": "Mostly full auto possible",
               "state": "Every main step has a way to run without a person. One that only some units take still needs a "
                        "person"},
    "step": {"unscalable": "Not scalable", "failed": "Not answering", "attention": "Needs attention"},
    "verdict": {
        "no_channel": "no standard service or interface does this step for these goods and places",
        "manual": "someone has to do it by hand every time",
        "capacity": "the channel cannot carry the planned volume",
        "time": "it takes longer than the instrument leaves for it",
        "economics": "its cost leaves no profit",
        "access": "the account, licence or terms refuse it for good and no other way is allowed",
    },
    "why": {
        "no_mode": "no channel is chosen yet",
        "no_partner": "it needs a partner and none is chosen yet",
        "capacity_unknown": "how much {name} can carry is not confirmed",
        "partner_setup": "{name} is not confirmed yet",
        "partner_approval": "{name} is checked and waits for your approval",
        "partner_check": "your part of the set-up of {name} is done, and the robot checks it next",
        "partner_check_approval": "your part of the set-up of {name} is done. The robot checks it next, and it waits for your "
                                  "approval",
        "no_script": "its code is not written yet",
        "not_tested": "its code has not passed a test run yet",
        "waiting_run": "its first scheduled run is still to come",
        "paused": "it is paused",
        "manual_watch": "its code is being repaired; the robot checks it itself meanwhile",
        "live_app": "done by this app",
        "buy_off": "it is tested and ready, and automatic buying is off: until it is on, the member places each order",
        "again": "the profit target is another one now, and a robot looks at this again. For the target before: {said}",
        "again_access": "it was called refused, and not whether for good or only until something is set up. A robot looks "
                        "at it again. What was said: {said}",
        "order_mail": "it works by letter, and each letter about money waits for the member's approval. A robot looks for a "
                      "way that needs none",
        "sell_more": "automatic selling is off. Once it is on, each price still waits for the member until its own checks "
                     "pass: {items}",
        "sell_off": "it is tested and ready, and automatic selling is off: until it is on, the member lists and prices",
        "live_code": "its code answers",
        "live_partner": "{name}, by {how}",
        "once": "done once, on {when}",
        "once_member": "you do this once; it is not done yet",
        "engine_place": "it is not chosen yet who makes this payment: only one made with the purchase itself is part "
                        "of placing the order",
        "mail_plug": "partner mail is sent by you: no mail account is connected",
        "warn_only": "This never stops you from buying: it only tells you how far the business runs by itself.",
    },
    "back": "the step is in the process again and its code runs from the start",
    "unknown_step": "no step “{key}” in the process — its steps: {keys}",
    "no_process": "this business has no process yet — record it first: `hcb process set --file process/process.json`",
    "target": "the profit a month must be a number between 1 and {max:,.0f}",
}


class Invalid(ValueError):

    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


class Refused(ValueError):

    def __init__(self, words: str):
        self.words = words
        super().__init__(words)



db.register_schema("""
CREATE TABLE IF NOT EXISTS bizproc_state (
  business_id TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'none',
  reason TEXT NOT NULL DEFAULT '',
  since REAL,
  established_at REAL,
  scale REAL NOT NULL DEFAULT 10,
  job TEXT NOT NULL DEFAULT '{}',
  sync TEXT NOT NULL DEFAULT '{}',
  reviewed_at REAL,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS bizproc_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  doc TEXT NOT NULL,
  basis TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL DEFAULT 'robot',
  by TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bizproc_versions_business ON bizproc_versions(business_id, id);
CREATE TABLE IF NOT EXISTS bizproc_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  key TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT '',
  engine TEXT NOT NULL DEFAULT '',
  partner_id INTEGER,
  channel_why TEXT NOT NULL DEFAULT '',
  design TEXT NOT NULL DEFAULT '',
  verdict TEXT NOT NULL DEFAULT '',
  verdict_why TEXT NOT NULL DEFAULT '',
  verdict_at REAL,
  script TEXT NOT NULL DEFAULT '',
  every_minutes REAL,
  timeout_s INTEGER NOT NULL DEFAULT 900,
  mem_max INTEGER,
  status TEXT NOT NULL DEFAULT 'draft',
  next_at REAL,
  slot_at REAL,
  last_at REAL,
  last_ok_at REAL,
  last_exit INTEGER,
  last_output TEXT NOT NULL DEFAULT '',
  health TEXT NOT NULL DEFAULT '{}',
  failures INTEGER NOT NULL DEFAULT 0,
  script_sha TEXT NOT NULL DEFAULT '',
  test TEXT NOT NULL DEFAULT '{}',
  incident TEXT NOT NULL DEFAULT '{}',
  live_at REAL,
  done_at REAL,
  retired_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_steps_key ON bizproc_steps(business_id, key);
CREATE TABLE IF NOT EXISTS bizproc_partners (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  slug TEXT NOT NULL,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL DEFAULT '',
  contact TEXT NOT NULL DEFAULT '{}',
  location TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'candidate',
  steps TEXT NOT NULL DEFAULT '[]',
  facts TEXT NOT NULL DEFAULT '{}',
  legs TEXT NOT NULL DEFAULT '[]',
  score TEXT NOT NULL DEFAULT '{}',
  brief TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  terms TEXT NOT NULL DEFAULT '{}',
  approved_at REAL,
  approved_by TEXT NOT NULL DEFAULT '',
  task_id INTEGER,
  vault TEXT NOT NULL DEFAULT '',
  checked_at REAL,
  created_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_partners_slug ON bizproc_partners(business_id, slug);
CREATE TABLE IF NOT EXISTS bizproc_flows (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  trade_id INTEGER NOT NULL,
  version_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  started_at REAL,
  ended_at REAL,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_flows_trade ON bizproc_flows(trade_id);
CREATE INDEX IF NOT EXISTS bizproc_flows_business ON bizproc_flows(business_id, status);
CREATE TABLE IF NOT EXISTS bizproc_moves (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  flow_id INTEGER NOT NULL,
  line TEXT NOT NULL,
  frm TEXT NOT NULL,
  dst TEXT NOT NULL,
  qty REAL NOT NULL,
  kind TEXT NOT NULL,
  ref TEXT NOT NULL,
  by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  why TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '{}',
  at REAL NOT NULL,
  created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_moves_ref ON bizproc_moves(flow_id, line, ref);
CREATE INDEX IF NOT EXISTS bizproc_moves_business ON bizproc_moves(business_id, id);
CREATE TABLE IF NOT EXISTS bizproc_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  step TEXT NOT NULL,
  partner_id INTEGER,
  flow_id INTEGER,
  ref TEXT NOT NULL,
  what TEXT NOT NULL DEFAULT '',
  qty REAL,
  amount REAL,
  currency TEXT NOT NULL DEFAULT 'USD',
  status TEXT NOT NULL,
  why TEXT NOT NULL DEFAULT '',
  task_id INTEGER,
  result TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_actions_ref ON bizproc_actions(business_id, step, ref);
CREATE TABLE IF NOT EXISTS bizproc_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  partner_id INTEGER NOT NULL,
  flow_id INTEGER,
  step TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  amount REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'USD',
  status TEXT NOT NULL,
  ref TEXT NOT NULL,
  due_at REAL,
  statement_id INTEGER,
  by TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '{}',
  at REAL NOT NULL,
  settled_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_entries_ref ON bizproc_entries(partner_id, ref);
CREATE INDEX IF NOT EXISTS bizproc_entries_business ON bizproc_entries(business_id, partner_id, status);
CREATE TABLE IF NOT EXISTS bizproc_statements (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  partner_id INTEGER NOT NULL,
  ref TEXT NOT NULL,
  period_from REAL,
  period_to REAL,
  currency TEXT NOT NULL DEFAULT 'USD',
  stated REAL NOT NULL,
  ours REAL NOT NULL,
  status TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '{}',
  by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS bizproc_statements_ref ON bizproc_statements(partner_id, ref);
CREATE TABLE IF NOT EXISTS bizproc_issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  key TEXT NOT NULL,
  level TEXT NOT NULL DEFAULT 'attention',
  waits TEXT NOT NULL DEFAULT 'member',
  step TEXT NOT NULL DEFAULT '',
  partner_id INTEGER,
  flow_id INTEGER,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  task_id INTEGER,
  by TEXT NOT NULL DEFAULT '',
  closed_why TEXT NOT NULL DEFAULT '',
  opened_at REAL NOT NULL,
  closed_at REAL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bizproc_issues_business ON bizproc_issues(business_id, status, key);
CREATE TABLE IF NOT EXISTS bizproc_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  step TEXT NOT NULL DEFAULT '',
  ok INTEGER,
  text TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bizproc_notes_business ON bizproc_notes(business_id, id);
CREATE TABLE IF NOT EXISTS bizproc_variants (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  version TEXT NOT NULL DEFAULT '',
  mark TEXT NOT NULL,
  blockers TEXT NOT NULL DEFAULT '[]',
  doc TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL,
  chosen INTEGER,
  variant_bid TEXT NOT NULL DEFAULT '',
  by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  taken_by TEXT NOT NULL DEFAULT '',
  taken_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bizproc_variants_business ON bizproc_variants(business_id, id);
""")
TABLES = ("bizproc_state", "bizproc_versions", "bizproc_steps", "bizproc_partners", "bizproc_flows", "bizproc_moves",
          "bizproc_actions", "bizproc_entries", "bizproc_statements", "bizproc_issues", "bizproc_notes",
          "bizproc_variants")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))
db.ensure_column("businesses", "process", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("bizproc_state", "told", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("bizproc_state", "profit_target", "REAL")
db.ensure_column("bizproc_state", "asked", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("bizproc_steps", "script_for", "INTEGER")
db.ensure_column("bizproc_steps", "auto", "TEXT NOT NULL DEFAULT '{}'")
db.register_post_schema(f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{SINCE_SETTING}', "
                        "CAST(ROUND((julianday('now') - 2440587.5) * 86400.0, 3) AS TEXT));")
TARGET_SINCE = "bizproc_target_since"
AGAIN = "again"
AGAIN_ACCESS = "again_access"
LOOK_AGAIN = (AGAIN, AGAIN_ACCESS)
db.register_post_schema(f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{TARGET_SINCE}', "
                        "CAST(ROUND((julianday('now') - 2440587.5) * 86400.0, 3) AS TEXT));"
                        f"UPDATE bizproc_steps SET verdict='{AGAIN}' WHERE verdict IN "
                        "('capacity','economics') AND verdict_at < (SELECT CAST(value AS REAL) FROM settings WHERE "
                        f"key='{TARGET_SINCE}');")
db.register_post_schema(
    "UPDATE bizproc_steps SET verdict='', verdict_why='', verdict_at=NULL WHERE verdict='access' AND "
    "json_valid(auto) AND json_extract(auto, '$.refused') IS NULL AND json_extract(auto, '$.way.for')=mode||'|'||engine||'|'||"
    "COALESCE(partner_id, 0);"
    f"UPDATE bizproc_steps SET verdict='{AGAIN_ACCESS}' WHERE verdict='access' AND json_valid(auto) AND "
    "json_extract(auto, '$.refused') IS NULL;")

_lock = threading.RLock()


def enabled() -> bool:
    """HCB_PROCESS=off: no supervisor, no robot, no script (tests; the tab still shows what is recorded)."""
    return os.environ.get("HCB_PROCESS", "on").strip().lower() not in ("off", "0", "false", "no")



KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
DOC_FIELDS = ("summary", "goods", "order", "volume", "steps")
ORDERS = ("buy_first", "sell_first")
STEP_FIELDS = ("key", "kind", "title", "what", "done_when", "after", "required", "per", "days", "needs", "spends",
               "sellable_from", "to_buyer", "scheme_n", "cost_rows")
TO_BUYER_NOT = ("buy", "sell", "liquidate", "write_off", "returns", "settle")
NEEDS_FIELDS = ("service", "goods", "place", "must")
VOLUME_FIELDS = ("units_per_portfolio", "portfolios_per_month", "profit_per_unit", "basis")


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _text(v: Any, cap: int) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", str(v or "")).strip()[:cap]


def schema_text() -> dict:
    """What `hcb process schema` prints: the document's fields, in words a robot can follow."""
    return {
        "file": FILE,
        "document": {
            "summary": "the whole process in 1-3 sentences, as the member would say it",
            "goods": "what moves through it (goods class, size, value, limits such as hazmat or lithium)",
            "order": "buy_first (inventory: buy, then sell) | sell_first (the sale comes before the purchase)",
            "volume": {"units_per_portfolio": "units a usual portfolio buys", "portfolios_per_month": "number",
                       "profit_per_unit": "what a usual unit earns after every cost of the cost structure, in the "
                                          "business's currency: how many units a channel must carry follows from it",
                       "basis": "where the numbers come from (used until P34 has selected portfolios for this "
                                "business). Leave a number out when nothing says it: unknown is better than a guess. "
                                "Never the whole menu or its capacity: P34 selects a small part of it"},
            "steps": f"2-{STEPS_MAX} steps in the order the units pass them",
        },
        "step": {
            "key": "a short id that never changes, e.g. prep_receive (letters, digits, _)",
            "kind": " | ".join(KINDS),
            "title": "what the member reads, at most 80 characters",
            "what": "what happens, to what standard",
            "done_when": "the check code can make that a unit passed it (a scan, a count, an order state)",
            "after": "keys of the steps before it (default: the step above; [] for the first)",
            "required": "false for a branch only some units take. The code or the robot of the step before it sends "
                        "them there; a step this app does itself (the purchase, the listing) sends every unit to the "
                        "next required step. Two ways goods can arrive after such a step are one step, with the "
                        "longer days",
            "per": " | ".join(PER) + " (once: set up one time, such as an account)",
            "days": {"typical": "number", "max": "number: later than this is overdue"},
            "needs": {"service": "what a partner must do for it, or null when no partner is needed",
                      "goods": "what it must accept", "place": "where", "must": "hard requirements"},
            "spends": "true when carrying it out costs money each time (labels, inbound fees)",
            "sellable_from": "true on the first step at which the units may be listed for sale: the list step, or the "
                             "sell step when there is none, or a step before them",
            "to_buyer": "true only on a step after the sale that brings SOLD units to the buyer (the shipment of an "
                        "order). The app puts units there when they are sold, and they leave it as sold. A step for "
                        "units nobody bought (a removal, a return to a warehouse) is not one",
            "scheme_n": "the step of research/scheme.json it belongs to, or null",
            "cost_rows": "ids of the cost structure's rows it pays (`hcb costs show`)",
        },
        "ends": "units leave the process as " + ", ".join(ENDS),
        "rules": ["record only what must happen — who does it and how it goes is `hcb process channel` / `partner`",
                  "end with a sell step and with what happens to what is left at the horizon (liquidate, write_off)",
                  "a purely digital business has a short process; do not invent physical steps",
                  "a time in which nobody does anything (holding, waiting for a price or a date) is no step: it needs no "
                  "channel. Say it in `what` of the step that follows it, and count it in that step's days"],
    }


def validate(raw: Any) -> dict:
    """The process document, cleaned — or Invalid with every error at once."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        raise Invalid("the process must be a JSON object (see `hcb process schema`)")
    unknown = sorted(set(raw) - set(DOC_FIELDS))
    if unknown:
        errs.append(f"unknown field(s): {', '.join(unknown)} — known: {', '.join(DOC_FIELDS)}")
    out: dict[str, Any] = {"summary": _text(raw.get("summary"), 1000), "goods": _text(raw.get("goods"), 500),
                           "order": raw.get("order") or "buy_first", "volume": {}, "steps": []}
    if not out["summary"]:
        errs.append("summary: 1-3 sentences that say how a portfolio is executed")
    if out["order"] not in ORDERS:
        errs.append(f"order: {' or '.join(ORDERS)}")
    vol = raw.get("volume") or {}
    if not isinstance(vol, dict) or set(vol) - set(VOLUME_FIELDS):
        errs.append(f"volume: an object with {', '.join(VOLUME_FIELDS)}")
    else:
        for k in VOLUME_FIELDS[:3]:
            if vol.get(k) is not None:
                n = _num(vol[k])
                if n is None or n <= 0:
                    errs.append(f"volume.{k}: a positive number")
                else:
                    out["volume"][k] = n
        if vol.get("basis"):
            out["volume"]["basis"] = _text(vol["basis"], 500)
    steps = raw.get("steps")
    if not isinstance(steps, list) or not 2 <= len(steps) <= STEPS_MAX:
        errs.append(f"steps: a list of 2 to {STEPS_MAX} steps, in the order the units pass them")
        raise Invalid(errs)
    seen: list[str] = []
    for i, s in enumerate(steps):
        at = f"steps[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{at}: an object")
            continue
        bad = sorted(set(s) - set(STEP_FIELDS))
        if bad:
            errs.append(f"{at}: unknown field(s) {', '.join(bad)} — known: {', '.join(STEP_FIELDS)}")
        key = str(s.get("key") or "")
        at = f"steps[{i}] ({key or '?'})"
        if not KEY_RE.match(key):
            errs.append(f"{at}: key — 2 to 40 lower-case letters, digits or _, starting with a letter")
        elif key in ENDS:
            errs.append(f"{at}: key — “{key}” is how a unit leaves the process, not a step")
        elif key in seen:
            errs.append(f"{at}: the key is used twice")
        if s.get("kind") not in KINDS:
            errs.append(f"{at}: kind — one of {', '.join(KINDS)}")
        title = _text(s.get("title"), 80)
        if not title:
            errs.append(f"{at}: title — what the member reads")
        done = _text(s.get("done_when"), 500)
        if not done:
            errs.append(f"{at}: done_when — the check that says a unit passed it")
        after = s.get("after")
        if after is None:
            after = seen[-1:]
        if not isinstance(after, list) or not all(isinstance(k, str) for k in after):
            errs.append(f"{at}: after — a list of step keys")
            after = []
        for k in after:
            if k not in seen:
                errs.append(f"{at}: after — “{k}” is not a step above it")
        per = s.get("per") or "portfolio"
        if per not in PER:
            errs.append(f"{at}: per — one of {', '.join(PER)}")
        days_raw = s.get("days") or {}
        days: dict[str, float] = {}
        if not isinstance(days_raw, dict) or set(days_raw) - {"typical", "max"}:
            errs.append(f"{at}: days — {{typical, max}}")
        else:
            for k in ("typical", "max"):
                if days_raw.get(k) is not None:
                    n = _num(days_raw[k])
                    if n is None or n < 0 or n > 3650:
                        errs.append(f"{at}: days.{k} — a number of days, 0 or more")
                    else:
                        days[k] = n
            if "typical" in days and "max" in days and days["max"] < days["typical"]:
                errs.append(f"{at}: days — max is below typical")
        needs = s.get("needs")
        if needs is not None:
            if not isinstance(needs, dict) or set(needs) - set(NEEDS_FIELDS) or not _text(needs.get("service"), 300):
                errs.append(f"{at}: needs — null, or {{service, goods, place, must}} with a service")
                needs = None
            else:
                needs = {k: _text(needs.get(k), 300) for k in NEEDS_FIELDS if _text(needs.get(k), 300)}
        rows = s.get("cost_rows") or []
        if not isinstance(rows, list) or not all(isinstance(x, str) for x in rows):
            errs.append(f"{at}: cost_rows — a list of row ids (`hcb costs show`)")
            rows = []
        n = s.get("scheme_n")
        if n is not None and (isinstance(n, bool) or not isinstance(n, int)):
            errs.append(f"{at}: scheme_n — the number of a scheme step, or null")
            n = None
        for k in ("required", "spends", "sellable_from", "to_buyer"):
            if s.get(k) is not None and not isinstance(s[k], bool):
                errs.append(f"{at}: {k} — true or false")
        out["steps"].append({"key": key, "kind": s.get("kind"), "title": title, "what": _text(s.get("what"), 2000),
                             "done_when": done, "after": after, "required": s.get("required") is not False,
                             "per": per, "days": days, "needs": needs, "spends": s.get("spends") is True,
                             "sellable_from": s.get("sellable_from") is True, "to_buyer": s.get("to_buyer") is True,
                             "scheme_n": n,
                             "cost_rows": [_text(x, 40) for x in rows][:20]})
        seen.append(key)
    good = out["steps"]
    if not any(s["kind"] == "sell" for s in good):
        errs.append("steps: one step of kind sell — how the units are sold (the exit system's repricer does it)")
    if out["order"] == "buy_first" and not any(s["kind"] == "buy" for s in good):
        errs.append("steps: one step of kind buy — how the portfolio is bought")
    if not any(s["kind"] in ("liquidate", "write_off") for s in good):
        errs.append("steps: a liquidate or write_off step — what happens to what is left at the horizon")
    if sum(1 for s in good if s["sellable_from"]) > 1:
        errs.append("steps: sellable_from on one step only — the first one at which the units may be listed")
    bought = next((i for i, s in enumerate(good) if s["kind"] == "buy"), -1)
    offer = next((s for i, s in enumerate(good) if i > bought and s["kind"] in ("list", "sell")), None)
    if offer and any(s["sellable_from"] for s in good[good.index(offer) + 1:]):
        errs.append(f"steps: sellable_from comes too late — units are listed for sale at “{offer['key']}” already; "
                    "mark that step or one before it")
    last = max((i for i, s in enumerate(good) if s["kind"] == "sell"), default=-1)
    for i, s in enumerate(good):
        if not s["to_buyer"]:
            continue
        if out["order"] == "sell_first":
            errs.append(f"steps[{i}] ({s['key']}): to_buyer — leave it out: when the sale comes first, every unit bought "
                        "goes to its buyer")
        elif i < last or s["kind"] in TO_BUYER_NOT or s["per"] in ("once", "period"):
            errs.append(f"steps[{i}] ({s['key']}): to_buyer — only a step after the last sell step that carries each sold "
                        "unit to its buyer, and none that disposes of what is left")
    if errs:
        raise Invalid(errs)
    return out


def _version(r: dict | None) -> dict | None:
    if not r:
        return None
    return {**r, "doc": db.jload(r["doc"], {}) or {}, "basis": db.jload(r.get("basis"), {}) or {}}


def current(bid: str) -> dict | None:
    """The process as last recorded: {id, seq, doc, basis, source, by, why, created_at}."""
    return _version(db.q1("SELECT * FROM bizproc_versions WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,)))


def step_of(v: dict | None, key: str) -> dict | None:
    return next((s for s in ((v or {}).get("doc") or {}).get("steps") or [] if s["key"] == key), None)


def need_step(bid: str, key: Any) -> tuple[dict, dict, dict]:
    """(version, the step, its row with its JSON parsed, as `step_rows` has it) — or Invalid in words."""
    v = current(bid)
    if not v:
        raise Invalid(WORDS["no_process"])
    s = step_of(v, str(key or ""))
    row = step_rows(bid).get(s["key"]) if s else None
    if not s or not row:
        raise Invalid(WORDS["unknown_step"].format(key=key, keys=", ".join(x["key"] for x in v["doc"]["steps"])))
    return v, s, row


def engine_fits(steps: list[dict], step: dict, engine: str) -> bool:
    """This part of the app can do this step."""
    if step["kind"] not in ENGINE_KINDS.get(engine, ()):
        return False
    if step["kind"] != "pay":
        return True
    keys = [s["key"] for s in steps]
    bought = next((i for i, s in enumerate(steps) if s["kind"] == "buy"), None)
    at = keys.index(step["key"]) if step["key"] in keys else -1
    return bought is not None and at > bought and all(
        s["kind"] == "pay" or s["per"] in ("once", "period") for s in steps[bought + 1:at])


def _same(a: dict, b: dict) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def record(b: dict, raw: Any, *, by: str, source: str = "robot", why: str = "", run_id: str | None = None) -> dict:
    """Record the process (a new version; the same document again is no version)."""
    from . import bizproc_sync
    doc = validate(raw)
    bid = b["id"]
    now = time.time()
    _entry_first(b)
    with _lock:
        prev = current(bid)
        basis = bizproc_sync.basis(b)
        if prev and _same(prev["doc"], doc):
            db.update("bizproc_versions", "id", prev["id"], {"basis": db.jdump(basis)})
            _rows_follow(b, doc, doc, now)
            bizproc_sync.looked(b, by=by, run_id=run_id)
            settle(b)
            return {**(current(bid) or prev), "unchanged": True}
        seq = (prev["seq"] if prev else 0) + 1
        vid = db.insert("bizproc_versions", {
            "business_id": bid, "seq": seq, "doc": db.jdump(doc), "basis": db.jdump(basis), "source": source,
            "by": by, "why": _text(why, 1000), "run_id": run_id, "created_at": now})
        db.x("DELETE FROM bizproc_versions WHERE business_id=? AND id NOT IN (SELECT id FROM bizproc_versions WHERE "
             "business_id=? ORDER BY id DESC LIMIT ?)", (bid, bid, VERSIONS_KEPT))
        _rows_follow(b, doc, (prev or {}).get("doc") or {}, now)
        bizproc_sync.looked(b, by=by, run_id=run_id)
    events.emit("system", f"The execution process is recorded (version {seq}, {len(doc['steps'])} steps, by {by})",
                business_id=bid, run_id=run_id)
    write_files(b)
    settle(b)
    return {**(current(bid) or {}), "unchanged": False, "id": vid}


def _rows_follow(b: dict, doc: dict, before: dict, now: float) -> None:
    """The steps' rows after a recording: one for each step of `doc`; the others are retired."""
    from . import bizproc_code, bizproc_partner
    bid, back = b["id"], []
    old = {s["key"]: s for s in before.get("steps") or []}
    rows = {r["key"]: r for r in db.q("SELECT * FROM bizproc_steps WHERE business_id=?", (bid,))}
    for s in doc["steps"]:
        r = rows.pop(s["key"], None)
        if not r:
            db.insert("bizproc_steps", {"business_id": bid, "key": s["key"], "created_at": now, "updated_at": now})
            continue
        fields: dict[str, Any] = {}
        if r["retired_at"]:
            fields.update(retired_at=None, incident="{}", failures=0, slot_at=None,
                          next_at=now if r["script"] and r["status"] != "paused" else None)
            back.append(s["key"])
            p = db.q1("SELECT * FROM bizproc_partners WHERE id=? AND business_id=?",
                      (r["partner_id"], bid)) if r["partner_id"] else None
            if p and p["status"] == "candidate":
                db.update("bizproc_partners", "id", p["id"], {"updated_at": now,
                                                              "status": bizproc_partner.back_status(p)})
            elif p and p["status"] in ("refused", "dropped"):
                fields.update(partner_id=None)
        was = old.get(s["key"])
        if was and any(was.get(k) != s.get(k) for k in ("kind", "needs", "days", "done_when")):
            fields.update(verdict="", verdict_why="", verdict_at=None)
        if r["mode"] == "app" and not engine_fits(doc["steps"], s, r["engine"]):
            fields.update(mode="", engine="", channel_why="", live_at=None)
        if fields:
            db.update("bizproc_steps", "id", r["id"], {**fields, "updated_at": now})
    for r in rows.values():
        if not r["retired_at"]:
            db.update("bizproc_steps", "id", r["id"], {"retired_at": now, "updated_at": now})
    for key in back:
        bizproc_code._since[(bid, key)] = now
        close_issue(b, bizproc_code.issue_key(key), WORDS["back"])


def copy_from(src_bid: str, dst: dict) -> None:
    """A clone starts with its source's process — what must happen, never its partners, code or states: those are the source's accounts and money."""
    try:
        v = current(src_bid)
        if v:
            record(dst, v["doc"], by="the app", source="copied", why="copied with the business")
    except Exception as e:
        events.emit("error", f"the process was not copied: {e}", business_id=dst.get("id"))


def forget_copied(b: dict) -> bool:
    """A copy made to take another path (bizproc_variant) starts without the process copied with it: that one describes the path that is blocked."""
    from pathlib import Path
    bid = b["id"]
    with _lock:
        if not current(bid) or any(db.q1(f"SELECT 1 FROM {t} WHERE business_id=? {more} LIMIT 1", (bid,)) for t, more in (
                ("bizproc_versions", "AND source!='copied'"), ("bizproc_partners", ""), ("bizproc_flows", ""))):
            return False
        for t in TABLES:
            db.x(f"DELETE FROM {t} WHERE business_id=?", (bid,))
        db.update_business(bid, process="")
    for name in (FILE, DOC_FILE):
        try:
            (Path(b["folder"]) / name).unlink(missing_ok=True)
        except OSError as e:
            events.emit("error", f"{name} of the copied process was not removed: {e}", business_id=bid)
    events.emit("system", "The process copied with this business was taken away: this copy takes another path, and its "
                          "robot writes its own", business_id=bid)
    events.state(bid, SIGNAL)
    return True



def step_rows(bid: str) -> dict[str, dict]:
    """The current version's step rows by key, their JSON parsed."""
    out = {}
    for r in db.q("SELECT * FROM bizproc_steps WHERE business_id=? AND retired_at IS NULL ORDER BY id", (bid,)):
        for k in ("health", "test", "incident", "auto"):
            v = db.jload(r.get(k), {})
            r[k] = v if isinstance(v, dict) else {}
        out[r["key"]] = r
    return out


def update_step(bid: str, key: str, **fields: Any) -> None:
    """Write a step's runtime fields (dicts become JSON)."""
    clean = {k: db.jdump(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    r = db.q1("SELECT id FROM bizproc_steps WHERE business_id=? AND key=?", (bid, key))
    if r:
        db.update("bizproc_steps", "id", r["id"], {**clean, "updated_at": time.time()})


def partner_rows(bid: str) -> dict[int, dict]:
    """Every partner of the business by id, its JSON parsed."""
    out = {}
    for r in db.q("SELECT * FROM bizproc_partners WHERE business_id=? ORDER BY id", (bid,)):
        for k, empty in (("contact", {}), ("steps", []), ("facts", {}), ("legs", []), ("score", {}), ("terms", {})):
            r[k] = db.jload(r.get(k), empty) or empty
        out[r["id"]] = r
    return out


def open_issues(bid: str) -> list[dict]:
    return db.q("SELECT * FROM bizproc_issues WHERE business_id=? AND status='open' ORDER BY level DESC, id", (bid,))


def open_issue(b: dict, key: str, title: str, body: str = "", *, level: str = "attention", waits: str = "member",
               step: str = "", partner_id: int | None = None, flow_id: int | None = None, by: str = "the app") -> dict:
    """Something is not going well: ONE row per `key` while it is open, rewritten in place."""
    if level not in ("attention", "failed") or waits not in ("member", "robot"):
        raise ValueError((level, waits))
    bid, now = b["id"], time.time()
    title, body = _text(title, 200), _text(body, 8000)
    with _lock:
        r = db.q1("SELECT * FROM bizproc_issues WHERE business_id=? AND key=? AND status='open'", (bid, key))
        fields = {"title": title, "body": body, "level": level, "waits": waits, "step": step, "partner_id": partner_id,
                  "flow_id": flow_id, "updated_at": now}
        new = not r
        if r:
            if all(r.get(k) == v for k, v in fields.items() if k != "updated_at"):
                return r
            db.update("bizproc_issues", "id", r["id"], fields)
            iid = r["id"]
        else:
            iid = db.insert("bizproc_issues", {"business_id": bid, "key": key, "status": "open", "by": by,
                                               "opened_at": now, **fields})
        row = db.q1("SELECT * FROM bizproc_issues WHERE id=?", (iid,)) or {}
        if waits == "member":
            tid = upsert_task(b, f"process:{iid}", title, body or title)
            if tid != row.get("task_id"):
                db.update("bizproc_issues", "id", iid, {"task_id": tid})
                row["task_id"] = tid
        elif row.get("task_id"):
            close_task(bid, row["task_id"])
            db.update("bizproc_issues", "id", iid, {"task_id": None})
    if new:
        events.emit("supervisor", f"Process: {title}", business_id=bid)
        if waits == "member":
            db.notify(bid, "error" if level == "failed" else "warn", f"“{b.get('name')}”: {title}",
                      task_id=row.get("task_id"))
    settle(b)
    return row


def close_issue(b: dict, key: str, why: str = "") -> bool:
    """The thing is over (every open row of `key`); its checklist item goes with it."""
    bid, now = b["id"], time.time()
    rows = db.q("SELECT * FROM bizproc_issues WHERE business_id=? AND key=? AND status='open'", (bid, key))
    for r in rows:
        db.update("bizproc_issues", "id", r["id"], {"status": "closed", "closed_at": now, "updated_at": now,
                                                    "closed_why": _text(why, 500)})
        if r.get("task_id"):
            close_task(bid, r["task_id"])
    if rows:
        settle(b)
    return bool(rows)


def upsert_task(b: dict, ref: str, title: str, body: str, *, links: list | None = None,
                category: str = CATEGORY) -> int:
    """One open checklist item per `ref`, rewritten in place (execution.upsert_task's pattern)."""
    now, bid = time.time(), b["id"]
    links = links or [{"title": "Execute", "url": f"#/b/{bid}/execute{_section(ref)}"}]
    with db._write_lock:
        t = db.q1("SELECT * FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND status='open' "
                  "ORDER BY id DESC LIMIT 1", (bid, ref))
        if t:
            tid = t["id"]
            if (t["title"], t["body"], t["links"]) == (title[:1000], body[:20000], db.jdump(links)):
                return tid
            db.update("tasks", "id", tid, {"title": title[:1000], "body": body[:20000], "links": db.jdump(links),
                                           "updated_at": now})
        else:
            tid = db.insert("tasks", {
                "business_id": bid, "list": "checklist", "title": title[:1000], "body": body[:20000],
                "links": db.jdump(links), "options": "[]", "owner": "user", "category": category, "status": "open",
                "created_by": "supervisor", "ref": ref, "created_at": now, "updated_at": now})
    events.state(bid, "tasks")
    events.state(bid, "checklist")
    return tid


SECTION = {"partner": "partners", "process-terms": "partners", "process-pay": "money", "process-action": "mail",
           "mail": "mail", "process-once": "process", "process-switch": "process",
           "process-gate": "selling", "process-variant": "process"}


def _section(ref: str) -> str:
    """The part of the Execute tab an item is about: its link opens the tab there."""
    kind, _, iid = ref.partition(":")
    if kind == "process" and iid.isdigit():
        i = db.q1("SELECT key FROM bizproc_issues WHERE id=?", (int(iid),)) or {}
        kind = {"dispute": "process-pay", "statement": "process-pay", "receivable": "process-pay", "action": "mail",
                "talk": "mail", "mail": "mail", "stale_facts": "partner"}.get(str(i.get("key") or "").split(":")[0], "")
    return f"?show={SECTION[kind]}" if kind in SECTION else ""


def close_task(bid: str, tid: int | None, status: str = "done") -> None:
    """The app puts one of its own items away (nothing is left to do)."""
    if tid and db.q1("SELECT 1 FROM tasks WHERE id=? AND business_id=? AND status='open'", (tid, bid)):
        db.update("tasks", "id", tid, {"status": status, "updated_at": time.time()})
        events.state(bid, "tasks")
        events.state(bid, "checklist")


def note(bid: str, kind: str, text: str, *, step: str = "", ok: bool | None = None, run_id: str | None = None) -> None:
    db.insert("bizproc_notes", {"business_id": bid, "kind": kind, "step": step, "ok": None if ok is None else int(ok),
                                "text": _text(text, 4000), "run_id": run_id, "at": time.time()})
    db.x("DELETE FROM bizproc_notes WHERE business_id=? AND id NOT IN (SELECT id FROM bizproc_notes WHERE "
         "business_id=? ORDER BY id DESC LIMIT 200)", (bid, bid))



def _state_row(bid: str) -> dict:
    r = db.q1("SELECT * FROM bizproc_state WHERE business_id=?", (bid,))
    if not r:
        return {"business_id": bid, "state": "none", "reason": "", "since": None, "established_at": None,
                "profit_target": None, "job": {}, "sync": {}, "reviewed_at": None}
    return {**r, "job": db.jload(r.get("job"), {}) or {}, "sync": db.jload(r.get("sync"), {}) or {}}


def write_state(bid: str, **fields: Any) -> None:
    """Merge fields into the business's process row (made on first use; `job` and `sync` are whole JSON documents)."""
    clean = {k: db.jdump(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    clean["updated_at"] = time.time()
    with db._write_lock:
        if not db.q1("SELECT 1 FROM bizproc_state WHERE business_id=?", (bid,)):
            db.insert("bizproc_state", {"business_id": bid})
        db.update("bizproc_state", "business_id", bid, clean)


def clean_target(value: Any) -> float:
    n = _num(value)
    if n is None or not 1 <= n <= TARGET_MAX:
        raise Invalid(WORDS["target"].format(max=TARGET_MAX))
    return n


def general_target() -> float:
    """The profit a month that counts as scalable, for every business without its own (Settings)."""
    n = _num(db.get_setting(TARGET_SETTING, None))
    return n if n and 1 <= n <= TARGET_MAX else PROFIT_TARGET


def target_of(bid: str) -> float:
    """The profit a month a business's process must be able to carry, in the currency the business counts in."""
    return _num(_state_row(bid).get("profit_target")) or general_target()


def _look_again(was: float, now: float, where: str, *args: Any) -> None:
    if now != was:
        db.x(f"UPDATE bizproc_steps SET verdict='{AGAIN}' WHERE verdict=? AND business_id {where}",
             ("capacity" if now < was else "economics", *args))


def set_target(b: dict, value: Any, who: str) -> dict:
    """The business's own profit target a month; None: the general one again."""
    from . import bizproc_partner
    was, n = target_of(b["id"]), None if value is None else clean_target(value)
    write_state(b["id"], profit_target=n)
    now = target_of(b["id"])
    _look_again(was, now, "=?", b["id"])
    events.emit("user", f"Execute: scalable means {bizproc_partner.amount(now, bizproc_partner.currency_of(b))} of "
                f"profit a month{' (the general setting)' if n is None else ''} (set by {who})", business_id=b["id"])
    settle(b)
    return {"target": now, "own": n is not None}


def target_words() -> dict:
    """The field in Settings: {title, label, hint, tip}."""
    return {"title": "Scalable businesses", "label": "Profit a month that counts as scalable",
            "hint": f"Usually {PROFIT_TARGET:,.0f}. In dollars, or in the currency the business counts in.",
            "tip": "The Execute tab calls a business scalable when every step of its process can carry enough units to "
                   "earn this much a month without work by hand. A business can have its own amount on its Execute tab. "
                   "It only informs: it never stops a purchase."}


def general_target_changed(was: float) -> None:
    """Settings saved another general target."""
    _look_again(was, general_target(), "NOT IN (SELECT business_id FROM bizproc_state WHERE profit_target IS NOT NULL)")


def _why(key: str, **kw: Any) -> str:
    return WORDS["why"][key].format(**kw)


def _once(row: dict) -> str:
    return _why("once", when=time.strftime("%Y-%m-%d", time.gmtime(row["done_at"])))


SWITCH = "switch"
APPROVAL = "approval"


CHECKS = "checks"


def _buys(steps: list[dict], step: dict) -> bool:
    """The purchase, and a payment made with it: what the member's switch for automatic buying is about."""
    return step["kind"] in ENGINE_KINDS["placing"] and engine_fits(steps, step, "placing")


def _exit_waits(b: dict, on: bool = True) -> str:
    """Why the member still sets each price with automatic selling on ('' = the exit system does)."""
    from . import execution
    act = execution.active_plan(b["id"])
    if act and on:
        mode = execution.mode_of(b, act)[0]
        return "" if mode == "auto" else execution._switch_line(b, mode)[0]
    left = execution.gate_of(b, act or execution.draft_plan(b["id"]), auto=True)["failing"]
    if act and left == [2] and execution.data_wait(act):
        return ""
    if not act:
        left = [n for n in left if n != 10]
    return "" if not left else execution._switch_line(b, None)[0] if on else \
        _why("sell_more", items=execution.items_words(left))


def _engine(b: dict, step: dict, row: dict) -> tuple[str, str]:
    """(state, why) of a step this app does itself; SWITCH: it is set up, and a person still does it because the member's switch is off."""
    if row["engine"] == "exit":
        from . import execution
        ex = execution.summary(b, [])
        if not ex or ex["state"] in ("gated", "stale"):
            return "setup", (ex or {}).get("words") or "the exit system is not built yet"
        on = bool(ex.get("autopilot_exit"))
        if ex["state"] == "down" and not (on and execution.open_positions_count(b["id"])):
            if on:
                return (CHECKS, more) if (more := _exit_waits(b)) else ("live", _why("live_app"))
            return ("attention", ex.get("reason") or ex["words"]) if ex.get("attention") else (SWITCH, _why("sell_off"))
        if ex["state"] in ("down", "held"):
            return "failed", ex["words"]
        if ex["state"] not in EXIT_WORKS:
            return "attention", ex["words"]
        if ex.get("attention"):
            return "attention", ex.get("reason") or ex["words"]
        if not on:
            return SWITCH, _why("sell_off")
        return (CHECKS, more) if (more := _exit_waits(b)) else ("live", ex["words"])
    if row["engine"] == "placing" and not b.get("autopilot"):
        return SWITCH, _why("buy_off")
    return "live", _why("live_app")


def step_state(b: dict, step: dict, row: dict, partners: dict[int, dict], issues: list[dict],
               steps: list[dict], load: dict | None = None) -> dict:
    """One step: {state, why, reason, works}."""
    from . import bizproc_auto, bizproc_code, bizproc_partner
    ps = partners.get(row["partner_id"]) if row.get("partner_id") else None

    def out(state: str, why: str, reason: str = "") -> dict:
        return {"state": state, "why": why, "reason": reason, "works": state == "live"}

    if row["verdict"] in LOOK_AGAIN:
        return out("searching", _why(row["verdict"], said=row["verdict_why"]))
    person = row["verdict"] == "manual" or row["mode"] == "member" and step["per"] != "once" and not row["verdict"]
    if person and not bizproc_auto.looked(row):
        said = row["verdict_why"] or row["channel_why"] or WORDS["verdict"]["manual"]
        return out("searching", bizproc_auto.WORDS["why"]["person"].format(said=said), "person")
    if row["verdict"]:
        return out("unscalable", row["verdict_why"] or WORDS["verdict"][row["verdict"]], row["verdict"])
    if row["mode"] == "member" and step["per"] == "once":
        return out("live", _once(row)) if row["done_at"] else out("setup", _why("once_member"))
    if row["mode"] == "member":
        return out("unscalable", row["channel_why"] or WORDS["verdict"]["manual"], "manual")
    if not row["mode"]:
        return out("searching", _why("no_mode"))
    if row["mode"] == "app" and not engine_fits(steps, step, row["engine"]):
        return out("searching", _why("engine_place" if step["kind"] == "pay" else "no_mode"))
    if step["needs"] and row["mode"] != "app" and not ps:
        return out("searching", _why("no_partner"))
    if ps:
        fit = bizproc_partner.fit(b, step, ps, load)
        if fit["state"] == "short":
            return out("unscalable", fit["why"], "capacity")
        if fit["state"] == "slow":
            return out("unscalable", fit["why"], "time")
        if fit["state"] == "unknown":
            return out("searching", fit["why"] or _why("capacity_unknown", name=ps["name"]), fit.get("gap") or "")
    if step["per"] == "once" and row["done_at"]:
        return out("live", _once(row))
    letters = row["mode"] == "mail" and step["kind"] in ("buy", "pay") and step["per"] != "once"
    if ps and ps["status"] != "live":
        why = _why(("partner_setup" if ps["status"] != "checking" else "partner_check" if ps.get("approved_at") else
                    "partner_approval" if ps.get("checked_at") else "partner_check_approval"),
                   name=bizproc_partner.short(ps["name"]))
        return out("searching", f"{why}; {_why('order_mail')}", APPROVAL) if letters else out("setup", why)
    if step["per"] == "once":
        return out("setup", _why("partner_setup", name=bizproc_partner.short(ps["name"]) if ps else step["title"]))
    if row["mode"] == "app":
        st, why = _engine(b, step, row)
    else:
        st, why = bizproc_code.step_health(b, step, row, ps)
        if st == "live" and row["mode"] != "mail" and not b.get("autopilot") and _buys(steps, step):
            st, why = SWITCH, _why("buy_off")
    bad = [i for i in issues if i["step"] == step["key"]]
    broken = next((i["title"] for i in bad if i["level"] == "failed"), "")
    works = st in ("live", SWITCH, CHECKS)
    if (works or st == "setup" or not row["live_at"]) and (gap := bizproc_auto.gap(b, row)):
        if works and broken and row["live_at"]:
            return {**out("failed", broken), "works": True}
        return {**out(*gap), "works": works}
    if st == CHECKS:
        st = "setup"
    if st == "live" and letters:
        st, why = APPROVAL, _why("order_mail")
    if st in ("failed", "attention") and not row["live_at"]:
        st = "setup"
    if works and (broken or bad):
        return {**out("failed" if broken else "attention", broken or bad[0]["title"]), "works": True}
    if st == "setup" and letters:
        return out("searching", f"{why}; {_why('order_mail')}", APPROVAL)
    if st == "setup" and bizproc_auto.touches_cart(steps, step, row) and bizproc_auto.in_cart(b):
        why = bizproc_auto.WORDS["why"]["cart"]
    if st == SWITCH and row["engine"] == "exit" and (more := _exit_waits(b, on=False)):
        return {**out("setup", more, SWITCH), "works": True, "more": True}
    if st in (SWITCH, APPROVAL):
        return {**out("setup" if st == SWITCH else "searching", why, st), "works": True}
    return {**out(st, why), "works": works}


def evaluate(b: dict) -> dict:
    """{state, reason, dot, steps: {key: {state, why, reason}}, established, issues}: what the process is now."""
    bid = b["id"]
    from . import bizproc_partner, bizproc_robot
    v, sr = current(bid), _state_row(bid)
    if not v:
        busy = bizproc_robot.assessing(b, sr)
        st = "assessing" if busy else "none"
        return {"state": st, "reason": WORDS["state"][st], "dot": DOT[st], "steps": {}, "established": False,
                "by_hand": False, "partly": False, "lost": False, "issues": open_issues(bid), "version": None}
    rows, partners, issues = step_rows(bid), partner_rows(bid), open_issues(bid)
    steps: dict[str, dict] = {}
    load = bizproc_partner.design_load(b) if any(r.get("partner_id") for r in rows.values()) else None
    for s in v["doc"]["steps"]:
        r = rows.get(s["key"])
        steps[s["key"]] = step_state(b, s, r, partners, issues, v["doc"]["steps"], load) if r else {"state": "searching",
                                                                            "why": _why("no_mode"), "reason": "",
                                                                            "works": False}
    need = [(s, steps[s["key"]]) for s in v["doc"]["steps"] if s["required"]]
    by = {st: [(s, x) for s, x in need if x["state"] == st and x["reason"] != SWITCH] for st in STEP_STATES}
    by[SWITCH] = [(s, steps[s["key"]]) for s in v["doc"]["steps"] if steps[s["key"]]["reason"] == SWITCH]
    side = {st: [(s, steps[s["key"]]) for s in v["doc"]["steps"] if not s["required"] and
                 steps[s["key"]]["state"] == st and steps[s["key"]]["reason"] != SWITCH] for st in STEP_STATES}

    def first(some: list) -> str:
        s, x = some[0]
        return f"{s['title']}: {x['why']}" + (f" (and {len(some) - 1} more)" if len(some) > 1 else "")

    unsure = {k for k, x in steps.items() if x.get("works") and x["state"] in ("searching", "setup")}
    loose = [i for i in issues if not i["step"] or i["step"] in unsure]
    down = next((i["title"] for i in loose if i["level"] == "failed"), "")
    side_bad, rest = side["failed"] + side["attention"], []
    lost = any(x["state"] == "unscalable" or x["state"] == "searching" and not x.get("works") and not (
        x["reason"] == APPROVAL or x["reason"] == "way" and (rows.get(s["key"]) or {}).get("live_at")) for s, x in need)
    ready = not down and all(x["state"] != "failed" and (x.get("works") or x["state"] in ("live", "attention"))
                             for _, x in need)
    est = (bool(sr.get("established_at")) or ready) and not lost
    open_ = any(x["state"] in ("searching", "setup") and not x.get("works") for _, x in need)
    if by["unscalable"]:
        st, why = "unscalable", first(by["unscalable"])
    elif est and (by["failed"] or down):
        st, why = "failed", first(by["failed"]) if by["failed"] else down
    elif est and not open_ and (by["attention"] or loose or side_bad):
        st = "attention"
        why = first(by["attention"]) if by["attention"] else loose[0]["title"] if loose else first(side_bad)
    elif by["searching"]:
        st, why = "sourcing", first(by["searching"])
    elif side["searching"]:
        st, why = "sourcing", first(side["searching"])
    elif by["setup"] or by["failed"]:
        st, why = "setup", first(by["setup"] or by["failed"])
    elif down:
        st, why = "failed", down
    elif by["attention"] or loose:
        st, why = "attention", first(by["attention"]) if by["attention"] else loose[0]["title"]
    elif rest := side["setup"] or side_bad or side["unscalable"]:
        st, why = "setup", first(rest)
    elif by[SWITCH]:
        st, why = "setup", first(by[SWITCH])
    else:
        st, why = "live", WORDS["state"]["live"]
    by_hand = st == "setup" and not by["setup"] and not by["failed"] and not rest and not any(
        x.get("more") for _, x in by[SWITCH])
    return {"state": st, "reason": why, "dot": DOT[st], "steps": steps, "established": est,
            "by_hand": by_hand, "partly": st == "setup" and bool(side["unscalable"]), "lost": lost, "issues": issues,
            "version": v}


def said(state: str, by_hand: bool = False, partly: bool = False) -> dict:
    """The state in words: {label, words}."""
    if state == "setup" and (by_hand or partly):
        W = WORDS["by_hand" if by_hand else "partly"]
        return {"label": W["short"], "words": W["state"]}
    return {"label": WORDS["short"][state], "words": WORDS["state"][state]}


def _entry_first(b: dict) -> None:
    from . import autopay
    try:
        autopay.policy(b)
    except Exception:
        pass


def settle(b: dict) -> dict:
    """Work the state out and keep it: the one writer of bizproc_state.state, the steps' live_at and the brief on the business's row."""
    from . import bizproc_tasks
    bid = b["id"]
    _entry_first(b)
    with _lock:
        b = db.business(bid) or b
        bizproc_tasks.mend(b)
        ev = evaluate(b)
        sr = _state_row(bid)
        now = time.time()
        for key, x in ev["steps"].items():
            if x.get("works", x["state"] == "live"):
                db.x("UPDATE bizproc_steps SET live_at=? WHERE business_id=? AND key=? AND live_at IS NULL",
                     (now, bid, key))
        moved = ev["state"] != sr["state"]
        fields: dict[str, Any] = {}
        if moved:
            fields.update(state=ev["state"], since=now)
        if ev["reason"] != sr["reason"]:
            fields["reason"] = ev["reason"]
        if ev["established"] and not sr.get("established_at"):
            fields["established_at"] = now
        elif sr.get("established_at") and ev["lost"]:
            fields.update(established_at=None, told="")
        ring = moved and (ev["state"] in ("unscalable", "failed") or
                          (ev["state"] == "live" and (fields.get("told", sr.get("told")) or "") != "live"))
        if ring:
            fields["told"] = ev["state"]
        if fields:
            write_state(bid, **fields)
        also = bizproc_tasks.sync(b, ev)
        brief = {"state": ev["state"], "reason": ev["reason"][:200], "member": sum(
            1 for i in ev["issues"] if i["waits"] == "member"), **({"also": also} if also else {}),
                 **{k: True for k in ("by_hand", "partly") if ev[k]}} \
            if ev["version"] or ev["state"] != "none" else None
        text = db.jdump(brief) if brief else ""
        if text != (b.get("process") or ""):
            db.update_business(bid, process=text)
    if moved:
        db.journal_record("process", bid, sr["state"], ev["state"], business_id=bid, why=ev["reason"][:300])
        events.emit("supervisor", f"Process: {said(ev['state'], ev['by_hand'], ev['partly'])['words']} — {ev['reason']}",
                    business_id=bid)
        if ring:
            db.notify(bid, "info" if ev["state"] == "live" else "warn" if ev["state"] == "unscalable" else "error",
                      f"“{b.get('name')}”: {WORDS['state'][ev['state']]} — {ev['reason']}"[:500])
    if moved or fields:
        events.state(bid, SIGNAL)
    return ev


def switched(bid: str) -> None:
    """The member turned automatic buying or selling on or off: the process says so at once."""
    try:
        b = db.business(bid)
        if b and b.get("process"):
            settle(b)
        elif b:
            from . import bizproc_tasks
            bizproc_tasks.gates(b)
    except Exception as e:
        events.emit("error", f"the process state after a switch: {type(e).__name__}: {e}", business_id=bid)


def summary(b: dict, open_tasks: list[dict] | None = None) -> dict:
    """The business summary's `process`: the menu's dot and Home — read from the business's own row, no query."""
    raw = b.get("process")
    br = (db.jload(raw, None) if isinstance(raw, str) and raw else raw) or {}
    st = br.get("state") if br.get("state") in STATES else "none"
    from . import bizproc_tasks
    mine = [t for t in open_tasks or () if bizproc_tasks.counts(t, br.get("also"))]
    n = int(br.get("member") or 0) if open_tasks is None else len(mine)
    return {"state": st, "dot": DOT[st], **said(st, bool(br.get("by_hand")), bool(br.get("partly"))),
            "reason": br.get("reason") or "", "waiting": n,
            "optional": sum(1 for t in mine if str(t.get("ref") or "").startswith((bizproc_tasks.SWITCH,
                                                                                         bizproc_tasks.REPLY))),
            "attention": st in ("failed", "attention") and bool(br.get("member"))}



def write_files(b: dict) -> None:
    from pathlib import Path
    try:
        v = current(b["id"])
        if not v or not b.get("folder"):
            return
        rows, ps = step_rows(b["id"]), partner_rows(b["id"])
        d = v["doc"]
        lines = [f"# The execution process of {b.get('name')}", "",
                 f"Written by the app from version {v['seq']} (`hcb process show`). Do not edit it: "
                 f"`hcb process set --file {FILE}`.", "", d["summary"], ""]
        for i, s in enumerate(d["steps"], 1):
            r = rows.get(s["key"]) or {}
            p = ps.get(r.get("partner_id") or 0)
            how = r.get("mode") or "no channel yet"
            lines += [f"{i}. **{s['title']}** (`{s['key']}`, {s['kind']}) — {how}" + (f", {p['name']}" if p else ""),
                      f"   {s['what']}" if s["what"] else "", f"   Done when: {s['done_when']}"]
        path = Path(b["folder"]) / DOC_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(x for x in lines if x is not None) + "\n", encoding="utf-8")
    except Exception as e:
        events.emit("error", f"process/PROCESS.md was not written: {e}", business_id=b.get("id"))


def agents_line(b: dict) -> str:
    s = summary(b)
    if s["state"] == "none":
        return ""
    return (f"Execution process: {s['words']}" + (f" ({s['reason']})" if s["reason"] and s["state"] != "live" else "") +
            f" — {DOC_FILE}, `hcb process show`, skills/process.md.")


def biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b
