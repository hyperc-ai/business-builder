from __future__ import annotations

import math
import os
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, workflow_schema

router = APIRouter()

DAY = 86400.0
OPEN_MAX = 12
BACKSTOP_DAYS = 30
BACKSTOP_MIN_DAYS = 1
BACKSTOP_MAX_DAYS = 365
GAP_S = {"revision": DAY, "notice": DAY}
FIRED_AT = "audit_fired_at"
HELD_AT = "audit_watch_held"
WHY_MIN, WHY_MAX = 3, 300
WHEN_MAX = 40
POINTS_MAX = 60
POINT_KEYS_MAX = 160
TICK_S = 600
FIRED_SHOWN = 5
PROJECT_MAX_S = 3 * 365 * DAY
APP = "the app"
ROBOT = "the robot ({title})"
ROBOT_BY = "a robot of this business"
ROBOT_ACTIONS = ("review", "revision", "notice")
APP_ACTIONS = ("rereview", "test_offer")
ACTIONS = (*ROBOT_ACTIONS, *APP_ACTIONS)
LIVE_MEASURES = ("own_settled", "own_compared")
SOURCE_SCOPES = ("ours", "observed", "calculated", "speculated", "unstated")
REVISION_PENDING = "audit_revision_pending"
_rev_lock = threading.RLock()
_THREADS: dict[str, threading.Thread] = {}
_eval_locks: dict[str, threading.Lock] = {}
_eval_guard = threading.Lock()
WHY_MASK_MAX = 4 * WHY_MAX
NUM = r"(\d+(?:\.\d+)?|\.\d+)"

MEASURES = {
    "deals": (None, "count", "deals in the history"),
    "labelled_deals": (None, "count", "deals with an outcome"),
    "unknown_share": (None, "share", "share of the deals without an outcome"),
    "source_deals": ("class", "count", "deals with a {scope} outcome"),
    "method_deals": ("method", "count", "deals labelled by {scope}"),
    "method_share": ("method", "share", "share of the labelled deals labelled by {scope}"),
    "method_comparable": ("method", "count", "deals where {scope} can be compared with better evidence"),
    "menus": (None, "count", "history menus"),
    "menus_after_split": (None, "count", "menus on the newer side of the split"),
    "sales_rows": (None, "count", "rows of the Sales tape"),
    "own_settled": (None, "count", "trades the app placed that settled or closed (a deal each)"),
    "own_compared": ("method", "count", "trades the app placed that settled, compared with {scope}"),
}
ACTION_WORDS = {
    "review": "a senior review of the outcomes (one a week at most, all automatic reviews together)",
    "revision": "a revision pass of the outcomes",
    "notice": "a notice to the member",
    "rereview": "a re-review of the member's choice",
    "test_offer": "the offer of a test trade",
}
ACTION_SHORT = {"review": "senior review", "revision": "revision pass", "notice": "notice",
                "rereview": "re-review of a choice", "test_offer": "test-trade offer"}
OP_WORDS = {">=": "≥", "<=": "≤"}
KIND_WORDS = {"member": "the member", "agent": "an agent", "robot": "a robot", "app": "the app"}
WORDS = {
    "measure": "The measure is one of {names} (got “{got}”).",
    "scope_needed": "{measure} needs a scope: {what}.",
    "scope_class": "an outcome class — {classes}",
    "scope_method": "a method id of the labels report (label_method)",
    "scope_bad_class": "{measure}: the scope is an outcome class — {classes} (got “{got}”).",
    "scope_bad_method": "{measure}: “{got}” is not a method id (lower case, digits, . _ -, at most 40 characters).",
    "scope_none": "{measure} is measured for the whole history: give no scope.",
    "when_bad": ("Not a condition: “{text}” — write a number (500 or >=500: at least), <=0.2 (at most), x2 (twice the "
                 "value now) or +500 (500 more than now)."),
    "when_baseline": "“{text}” is relative to the value now, and {measure} is not measured yet — give a number.",
    "when_zero": "“{text}” multiplies the value now, which is 0 — give a number (>=1) or +N instead.",
    "when_one": "“{text}” would be the value now — give a factor other than 1.",
    "when_percent": "“{text}”: a percentage is for a share — {measure} is a count.",
    "when_share": "{measure} is a share between 0 and 1 (or 0%–100%): “{text}” can never be reached.",
    "when_negative": "{measure} is never below 0: “{text}” can never be reached.",
    "when_met": ("{measure} is {value} now — “{text}” is already true, so it would fire at once; set a threshold the "
                 "data has not reached."),
    "action": "The action (--do) is one of {actions} (got “{got}”).",
    "action_app": "The action {got} is the app's own (it follows a member's choice): set review, revision or notice.",
    "why": "Say why (--why), in {lo}–{hi} characters.",
    "backstop": "The backstop is a whole number of days: 0 (none), or {least} to {most} (got “{got}”).",
    "full": ("{n} triggers are open already (at most {most}): remove one first (`hcb audit unwatch ID`, or the Data "
             "tab)."),
    "same": "The same trigger is open already (#{id}).",
    "script": "only a robot run sets a measure trigger (a script cannot).",
    "senior": ("the senior reviewer reviews only: recommend a measure trigger in your report — the business's robot "
               "sets it."),
    "unknown": "No open measure trigger #{id} on this business.",
    "not_yours": ("Trigger #{id} was set by {who}: a robot removes only the triggers robots set — ask the member (`hcb "
                  "ask`) if it should go."),
    "agent_app": "Trigger #{id} is the app's own {what}: only the member removes it.",
    "agent_app_what": {"rereview": "re-review of the member's choice",
                       "test_offer": "renewed offer of a test trade (it re-arms the offer the member declined)"},
    "own_revision": ("the outcomes robot does not schedule its own revision passes: say in your report what should "
                     "be revised, and when — set a review or a notice instead."),
    "line": "{measure}: {value} → {cond}",
    "cond": "{op} {threshold}",
    "rel": " (from {baseline} when set: {when})",
    "set": "set by {who} {ago} — {why}",
    "set_app": "set by the app {ago} — {why}",
    "projected": "at the recent pace about {date} (information only — it fires on the measure)",
    "projected_none": "not moving toward it lately (no projected date)",
    "projected_wait": "projected once a few audits have measured it",
    "backstop_line": ("backstop {date}: the {action} runs then anyway if the measure has not crossed — a fallback, so "
                      "a measure that never moves is not forgotten"),
    "backstop_off": "no backstop",
    "fired": "fired {ago} at {value} ({how}) — {result}",
    "fired_how": {"measure": "the measure crossed", "backstop": "the backstop passed"},
    "cancelled": "removed {ago} by {who}",
    "cancelled_group": "dropped {ago}: #{id} of its group fired",
    "not_measured": "not measured yet",
    "held": ("crossed — held: a {action} fired on this business {ago}, and at most one comes every {gap}; it fires "
             "from {date}"),
    "fire": "{measure} reached {value} ({cond}; measure trigger #{id} set by {who}: {why})",
    "fire_backstop": ("the {days}-day backstop of measure trigger #{id} passed — {measure} is {value}, its threshold "
                      "{cond} (set by {who}: {why})"),
    "notice": "“{name}”: {line}.",
    "notices": "“{name}”: {n} measure triggers fired — {lines}.",
    "r_review": "a senior review of the outcomes started",
    "r_queued": "a senior review of the outcomes is queued",
    "r_review_wait": "the senior review waits: {why} — it covers this with the next automatic review",
    "r_review_refused": "no senior review could start now — it covers this with the next automatic review",
    "r_review_next": ("a senior review started, its steer full with earlier lines — the next automatic review "
                      "covers this"),
    "r_revision": "a revision pass of the outcomes was queued",
    "r_revision_wait": "the revision pass waits: {why} — it is queued when it can start",
    "r_notice": "the member was notified",
    "r_rereview": "the member's choice was re-reviewed",
    "r_offer": "a test trade was offered",
    "r_offer_none": "re-armed: no test trade is due now — the app offers it after an audit pass once it is",
    "r_missing": "not done: {what} is not part of this app yet",
    "r_failed": "failed: {why}",
    "busy": "a revision pass is already at work",
    "busy_install": "another robot's side pass runs on this install (one at a time)",
    "robot_off": "the member switched the outcomes' revision off — a robot's trigger runs no pass then",
    "robot_period": ("a robot's trigger runs a pass no more often than the member's revision period ({days}; the last "
                     "pass {ago})"),
    "r_review_gap": ("no senior review could start {ago} (the console says why) — it is tried again from {date}, "
                     "and covers this then"),
    "event_add": "measure trigger #{id} set by {who}: {line} → {action} — {why}",
    "event_cancel": "measure trigger #{id} removed by {who}: {line}",
    "event_fire": "measure trigger #{id} fired ({how}): {line} → {result}",
    "agent_add": "{Who} set a measure trigger in “{name}”: {line} → {action} — {why}",
    "agent_cancel": "{Who} removed measure trigger #{id} in “{name}”: {line}.",
    "said_add": "Trigger #{id} set: {line} → {action}.",
    "said_cancel": "Trigger #{id} removed.",
    "robot_note": ("Recorded — the app checks it after every audit pass (and its backstop daily); it never changes "
                   "what P34 is sent. `hcb audit show` lists it."),
}
WORDS_UI = {
    "head": "Measure triggers",
    "text": ("A review, a revision pass or a notice that starts when one of the audit's measures crosses a threshold "
             "— checked after every audit. At most one revision pass and one notice a day come from them, and a "
             "review keeps the one-a-week of the automatic reviews. Nothing is held meanwhile, and none changes what "
             "P34 is sent."),
    "none": "None open.",
    "fired_head": "Fired or removed lately",
    "remove": "Remove",
    "remove_tip": "Remove this trigger — its action will not run.",
    "remove_title": "Remove measure trigger #{id}?",
    "remove_text": "{line} → {action}. Its action will not run.",
    "form": "Watch a measure",
    "f_measure": "Measure",
    "f_scope": "Of",
    "f_when": "When",
    "f_when_tip": "500 or >=500 (at least) · <=0.2 (at most) · x2 (twice the value now) · +500 (500 more than now)",
    "f_when_ph": "x2",
    "f_do": "Then",
    "f_why": "Why",
    "f_why_ph": "what you want looked at then",
    "f_backstop": "Backstop (whole days, 0 = none)",
    "f_backstop_tip": ("After this many days the action runs anyway, even if the measure never crossed — a fallback "
                       "so it is not forgotten."),
    "f_add": "Add the trigger",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS audit_triggers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  measure TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT '',
  op TEXT NOT NULL,
  threshold REAL NOT NULL,
  baseline REAL,
  when_text TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  ref TEXT,
  set_by TEXT NOT NULL DEFAULT '',
  set_kind TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  why TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  backstop_at REAL,
  status TEXT NOT NULL DEFAULT 'open',
  fired_at REAL,
  fired_value REAL,
  fired_by TEXT,
  result TEXT,
  cancelled_at REAL,
  cancelled_by TEXT,
  group_id TEXT
);
CREATE INDEX IF NOT EXISTS audit_triggers_business ON audit_triggers(business_id, status);
CREATE TABLE IF NOT EXISTS audit_measure_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  at REAL NOT NULL,
  vals TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS audit_measure_points_business ON audit_measure_points(business_id, at);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("audit_triggers", "audit_measure_points")
                                     if t not in workflow_schema.BUSINESS_TABLES))


class Invalid(ValueError):
    """A trigger refused: every reason at once (`errors`, one sentence each)."""

    def __init__(self, errors: list[str]):
        super().__init__(" ".join(errors))
        self.errors = errors



def key_of(measure: str, scope: str | None) -> str:
    return f"{measure}:{scope}" if scope else measure


def _own(bid: str) -> dict[str, float]:
    from . import outcome_own
    own = outcome_own.stored(bid) or {}
    out = {"own_settled": float(int(own.get("settled") or 0))}
    for mid, m in (own.get("methods") or {}).items():
        if isinstance(m, dict):
            out[f"own_compared:{mid}"] = float(int(m.get("n") or 0))
    return out


def measures(b: dict, a: dict | None = None) -> dict[str, float]:
    from . import outcome_audit, profile
    bid = b["id"]
    a = a if a is not None else profile.audit(bid)
    out: dict[str, float] = _own(bid)
    if not isinstance(a, dict) or a.get("error") or "deals" not in a:
        return out
    deals, lab = int(a.get("deals") or 0), int(a.get("labelled") or 0)
    sp = a.get("split")
    out.update(deals=float(deals), labelled_deals=float(lab),
               menus=float(int(a.get("menus_total") or 0)),
               menus_after_split=float(int(sp.get("menus_after") or 0)) if outcome_audit._is_split(sp) else 0.0,
               sales_rows=float(int(a.get("sales_rows") or 0)))
    if deals:
        out["unknown_share"] = float(int(a.get("unknown") or 0) / deals)
    classes = a.get("classes") or {}
    for c in SOURCE_SCOPES:
        out[f"source_deals:{c}"] = float(int(classes.get(c) or 0))
    checks = (a.get("checks") or {}).get("methods") if isinstance(a.get("checks"), dict) else None
    for mid, m in (a.get("methods") or {}).items():
        n = int((m or {}).get("deals") or 0)
        out[f"method_deals:{mid}"] = float(n)
        if lab:
            out[f"method_share:{mid}"] = float(n / lab)
        out[f"method_comparable:{mid}"] = float(int(((checks or {}).get(mid) or {}).get("comparable") or 0))
    for mid, c in (checks or {}).items():
        if f"method_comparable:{mid}" not in out and isinstance(c, dict):
            out[f"method_comparable:{mid}"] = float(int(c.get("comparable") or 0))
    return out


def value_of(vals: dict[str, float], measure: str, scope: str | None) -> float | None:
    k = key_of(measure, scope)
    if k in vals:
        return vals[k]
    if measure in LIVE_MEASURES:
        return 0.0
    sc, kind, _w = MEASURES.get(measure, (None, "count", ""))
    if sc and "deals" in vals and (kind == "count" or vals.get("labelled_deals")):
        return 0.0
    return None


def _num(v: float | None, kind: str) -> str:
    from . import outcome_audit
    if v is None:
        return WORDS["not_measured"]
    if kind == "share":
        return outcome_audit._pct(v)
    f = float(v)
    return f"{int(round(f)):,}" if abs(f - round(f)) < 1e-9 else f"{f:,.2f}"


def measure_words(measure: str, scope: str | None = None) -> str:
    sc, _kind, w = MEASURES[measure]
    return w.format(scope=scope or "?") if sc else w



def parse_when(text: str, baseline: float | None, *, share: bool = False,
               measure: str = "the measure") -> tuple[str, float]:
    raw = " ".join(str(text or "").split())
    t = raw.replace("≥", ">=").replace("≤", "<=").replace("×", "x").replace("*", "x").replace(" ", "").replace(",", "")
    if not t or len(raw) > WHEN_MAX:
        raise ValueError(WORDS["when_bad"].format(text=raw[:WHEN_MAX]))

    def val(s: str, pct: str) -> float:
        v = float(s)
        if pct:
            if not share:
                raise ValueError(WORDS["when_percent"].format(text=raw, measure=measure))
            v /= 100.0
        return v

    m = re.fullmatch(rf"(>=|<=|=>|=<)?{NUM}(%?)", t)
    if m:
        op = {"=>": ">=", "=<": "<="}.get(m.group(1) or ">=", m.group(1) or ">=")
        return op, val(m.group(2), m.group(3))
    m = re.fullmatch(rf"(?:x{NUM}|{NUM}x)", t, re.IGNORECASE)
    if m:
        f = float(m.group(1) or m.group(2))
        if baseline is None:
            raise ValueError(WORDS["when_baseline"].format(text=raw, measure=measure))
        if baseline <= 0:
            raise ValueError(WORDS["when_zero"].format(text=raw))
        if f <= 0 or f == 1:
            raise ValueError(WORDS["when_one" if f == 1 else "when_bad"].format(text=raw))
        return (">=" if f > 1 else "<="), baseline * f
    m = re.fullmatch(rf"([+-]){NUM}(%?)", t)
    if m:
        if baseline is None:
            raise ValueError(WORDS["when_baseline"].format(text=raw, measure=measure))
        d = val(m.group(2), m.group(3))
        if d == 0:
            raise ValueError(WORDS["when_bad"].format(text=raw))
        return (">=", baseline + d) if m.group(1) == "+" else ("<=", baseline - d)
    raise ValueError(WORDS["when_bad"].format(text=raw))


def crossed(op: str, value: float | None, threshold: float) -> bool:
    if value is None:
        return False
    return value >= threshold - 1e-12 if op == ">=" else value <= threshold + 1e-12



def _kind(who: str, kind: str | None) -> str:
    if kind:
        return kind
    if who == APP:
        return "app"
    return "member" if caller.is_member(who) else "agent"


def _open(bid: str) -> list[dict]:
    return db.q("SELECT * FROM audit_triggers WHERE business_id=? AND status='open' ORDER BY id", (bid,))


def _clean_scope(measure: str, scope: Any, errs: list[str]) -> str:
    from . import labels
    sc = MEASURES[measure][0]
    s = " ".join(str(scope or "").split())
    if not sc:
        if s:
            errs.append(WORDS["scope_none"].format(measure=measure))
        return ""
    if not s:
        errs.append(WORDS["scope_needed"].format(
            measure=measure, what=WORDS["scope_class"].format(classes=", ".join(SOURCE_SCOPES)) if sc == "class"
            else WORDS["scope_method"]))
        return ""
    if sc == "class" and s not in SOURCE_SCOPES:
        errs.append(WORDS["scope_bad_class"].format(measure=measure, classes=", ".join(SOURCE_SCOPES), got=s[:60]))
    if sc == "method" and not labels.METHOD_ID.match(s):
        errs.append(WORDS["scope_bad_method"].format(measure=measure, got=s[:60]))
    return s


def add(b: dict, measure: str, scope: str | None, when: str, action: str, why: str, who: str,
        backstop_days: Any = BACKSTOP_DAYS, ref: str | None = None, group: str | None = None, *,
        kind: str | None = None, run_id: str | None = None, now: float | None = None) -> dict:
    """Set one measure trigger — its row as `list_view` shows it."""
    now = now or time.time()
    bid = b["id"]
    kind = _kind(who, kind)
    errs: list[str] = []
    measure = " ".join(str(measure or "").split())
    if ":" in measure and not scope:
        measure, scope = measure.split(":", 1)
    if measure not in MEASURES:
        raise Invalid([WORDS["measure"].format(names=", ".join(MEASURES), got=measure[:60])])
    scope = _clean_scope(measure, scope, errs)
    action = " ".join(str(action or "").split())
    if action not in ACTIONS:
        errs.append(WORDS["action"].format(actions=" | ".join(ROBOT_ACTIONS), got=action[:40]))
    elif action in APP_ACTIONS and kind != "app":
        errs.append(WORDS["action_app"].format(got=action))
    why = " ".join(str(why or "").split())
    if kind == "robot":
        from . import label_issues
        why = label_issues._safe(why, WHY_MASK_MAX)
    if kind != "app" and not (WHY_MIN <= len(why) <= WHY_MAX):
        errs.append(WORDS["why"].format(lo=WHY_MIN, hi=WHY_MAX))
    from .task_views import clip_words
    why = clip_words(why, WHY_MAX)
    try:
        days = float(BACKSTOP_DAYS if backstop_days in (None, "") else backstop_days)
        if math.isnan(days) or days != int(days) or not (days == 0 or BACKSTOP_MIN_DAYS <= days <= BACKSTOP_MAX_DAYS):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        errs.append(WORDS["backstop"].format(least=BACKSTOP_MIN_DAYS, most=BACKSTOP_MAX_DAYS,
                                             got=str(backstop_days)[:20]))
        days = 0.0
    sc_kind, mkind, _w = MEASURES[measure]
    vals = measures(b)
    base = value_of(vals, measure, scope) if (scope or not sc_kind) else None
    op, th = ">=", 0.0
    when_text = " ".join(str(when or "").split())[:WHEN_MAX]
    try:
        op, th = parse_when(when, base, share=mkind == "share", measure=measure)
    except ValueError as e:
        errs.append(str(e))
    else:
        if th < 0:
            errs.append(WORDS["when_negative"].format(measure=measure, text=when_text))
        elif mkind == "share" and th > 1:
            errs.append(WORDS["when_share"].format(measure=measure, text=when_text))
        elif kind != "app" and base is not None and crossed(op, base, th):
            errs.append(WORDS["when_met"].format(measure=measure_words(measure, scope),
                                                 value=_num(base, mkind), text=when_text))
    opened = _open(bid)
    if kind != "app" and not errs:
        mine = [t for t in opened if t["set_kind"] != "app"]
        if len(mine) >= OPEN_MAX:
            errs.append(WORDS["full"].format(n=len(mine), most=OPEN_MAX))
        same = [t for t in mine if (t["measure"], t["scope"], t["op"], t["action"]) == (measure, scope, op, action)
                and abs(float(t["threshold"]) - th) < 1e-9]
        if same:
            errs.append(WORDS["same"].format(id=same[0]["id"]))
    if errs:
        raise Invalid(errs)
    tid = db.insert("audit_triggers", {
        "business_id": bid, "measure": measure, "scope": scope, "op": op, "threshold": float(th),
        "baseline": base, "when_text": when_text, "action": action, "ref": ref, "set_by": who, "set_kind": kind,
        "run_id": run_id, "why": why, "created_at": now, "backstop_at": now + days * DAY if days > 0 else None,
        "status": "open", "group_id": group})
    row = db.q1("SELECT * FROM audit_triggers WHERE id=?", (tid,))
    v = _row_view(row, vals, now, _points(bid))
    line = v["line"]
    if kind != "robot":
        events.emit("supervisor" if kind == "app" else "user",
                    WORDS["event_add"].format(id=tid, who=who, line=line, action=ACTION_SHORT[action], why=why or "—"),
                    business_id=bid)
    if kind == "agent":
        from .task_views import end_stop
        _tell_member(bid, WORDS["agent_add"].format(Who=_cap(who), name=b.get("name") or bid, line=line,
                                                    action=ACTION_WORDS[action], why=end_stop(why) or "—."))
    events.state(bid, "data")
    return v


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _relative(when: str | None) -> bool:
    return bool(re.match(r"\s*([x×*+-]|[\d.,]+\s*x\s*$)", when or "", re.IGNORECASE))


def _tell_member(bid: str, text: str) -> None:
    try:
        db.notify(bid, "info", text)
    except Exception as e:
        events.emit("error", f"could not notify the member of a measure trigger change: {e}", business_id=bid)


def cancel(b: dict, tid: Any, who: str, *, kind: str | None = None, now: float | None = None) -> dict:
    """Remove an open trigger (its action will not run)."""
    now = now or time.time()
    bid = b["id"]
    kind = _kind(who, kind)
    try:
        t = db.q1("SELECT * FROM audit_triggers WHERE id=? AND business_id=? AND status='open'", (int(tid), bid))
    except (TypeError, ValueError):
        t = None
    if not t:
        raise LookupError(WORDS["unknown"].format(id=str(tid)[:20]))
    if kind == "robot" and t["set_kind"] != "robot":
        raise PermissionError(WORDS["not_yours"].format(id=t["id"], who=t["set_by"] or "?"))
    if kind == "agent" and t["set_kind"] == "app":
        raise PermissionError(WORDS["agent_app"].format(
            id=t["id"], what=WORDS["agent_app_what"].get(t["action"], ACTION_WORDS.get(t["action"], t["action"]))))
    if not _changed("UPDATE audit_triggers SET status='cancelled', cancelled_at=?, cancelled_by=? WHERE id=? AND "
                    "status='open'", (now, who, t["id"])):
        raise LookupError(WORDS["unknown"].format(id=t["id"]))
    row = db.q1("SELECT * FROM audit_triggers WHERE id=?", (t["id"],))
    v = _row_view(row, measures(b), now)
    if kind != "robot":
        events.emit("user" if kind in ("member", "agent") else "supervisor",
                    WORDS["event_cancel"].format(id=t["id"], who=who, line=v["line"]), business_id=bid)
    if kind == "agent":
        _tell_member(bid, WORDS["agent_cancel"].format(Who=_cap(who), id=t["id"], name=b.get("name") or bid,
                                                       line=v["line"]))
    events.state(bid, "data")
    return v


def _changed(sql: str, args: tuple) -> bool:
    """One conditional UPDATE; True when it changed a row (a trigger fires or goes once, whoever asks)."""
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount > 0


def _points(bid: str) -> list[tuple[float, dict]]:
    return [(float(r["at"]), db.jload(r["vals"], {}) or {}) for r in
            db.q("SELECT at, vals FROM audit_measure_points WHERE business_id=? ORDER BY at DESC LIMIT ?",
                 (bid, POINTS_MAX))][::-1]


_POINT_ORDER = ("source_deals", "method_deals", "method_share", "own_compared", "method_comparable")


def _point_rank(k: str, watched: set[str]) -> tuple:
    m = k.split(":", 1)[0]
    return (k not in watched, ":" in k, _POINT_ORDER.index(m) if m in _POINT_ORDER else len(_POINT_ORDER), k)


def record(b: dict, vals: dict[str, float], now: float | None = None) -> None:
    now = now or time.time()
    watched = {key_of(t["measure"], t["scope"]) for t in _open(b["id"])}
    keys = sorted((k for k in vals if k in watched or not (k.startswith("method_comparable:") and not vals[k])),
                  key=lambda k: _point_rank(k, watched))[:POINT_KEYS_MAX]
    db.insert("audit_measure_points", {"business_id": b["id"], "at": now,
                                       "vals": db.jdump({k: round(float(vals[k]), 6) for k in keys})})
    db.x("DELETE FROM audit_measure_points WHERE business_id=? AND id NOT IN (SELECT id FROM audit_measure_points "
         "WHERE business_id=? ORDER BY at DESC, id DESC LIMIT ?)", (b["id"], b["id"], POINTS_MAX))


def projected(points: list[tuple[float, dict]], key: str, op: str, threshold: float, value: float | None,
              now: float) -> float | None:
    xs = [(at, float(v[key])) for at, v in points if isinstance(v.get(key), (int, float))]
    if value is not None and (not xs or now > xs[-1][0]):
        xs.append((now, float(value)))
    if len(xs) < 2 or xs[-1][0] - xs[0][0] <= 0:
        return None
    n = len(xs)
    mt, mv = sum(x for x, _ in xs) / n, sum(y for _, y in xs) / n
    den = sum((x - mt) ** 2 for x, _ in xs)
    if den <= 0:
        return None
    slope = sum((x - mt) * (y - mv) for x, y in xs) / den
    cur = xs[-1][1]
    if slope == 0 or (op == ">=" and slope < 0) or (op == "<=" and slope > 0):
        return None
    at = xs[-1][0] + (threshold - cur) / slope
    if at < now:
        at = now
    return at if at - now <= PROJECT_MAX_S else None


def _date(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _gap_until(b: dict, now: float) -> dict[str, float]:
    """{action: until when GAP_S holds its next fired trigger} — only the actions held now."""
    fa = (b.get("meta") or {}).get(FIRED_AT) or {}
    out = {}
    for act, gap in GAP_S.items():
        try:
            last = float((fa if isinstance(fa, dict) else {}).get(act) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if last and now - last < gap:
            out[act] = last + gap
    return out


def _held(t: dict, gaps: dict[str, float]) -> float | None:
    """When GAP_S lets this trigger fire (None: it is not held — the app's own never are)."""
    return gaps.get(t["action"]) if t.get("set_kind") != "app" else None


def _gap_words(s: float) -> str:
    return "day" if s == DAY else f"{s / 3600:g} hours"


def _row_view(t: dict, vals: dict[str, float], now: float, points: list | None = None,
              gaps: dict[str, float] | None = None) -> dict:
    from . import labels
    m = t["measure"]
    mkind = MEASURES.get(m, (None, "count", m))[1]
    sc = t["scope"] or ""
    value = value_of(vals, m, sc) if m in MEASURES else None
    cond = WORDS["cond"].format(op=OP_WORDS.get(t["op"], t["op"]), threshold=_num(t["threshold"], mkind))
    mw = measure_words(m, sc) if m in MEASURES else m
    line = WORDS["line"].format(measure=_cap(mw), value=_num(value, mkind), cond=cond)
    if _relative(t["when_text"]) and t["baseline"] is not None:
        line += WORDS["rel"].format(baseline=_num(t["baseline"], mkind), when=t["when_text"])
    ago = labels._ago(t["created_at"], now)
    who = t["set_by"] or KIND_WORDS.get(t["set_kind"], "?")
    out = {"id": t["id"], "measure": m, "scope": sc, "measure_label": mw, "op": t["op"], "threshold": t["threshold"],
           "baseline": t["baseline"], "when": t["when_text"], "value": value, "value_label": _num(value, mkind),
           "cond": cond, "line": line, "action": t["action"],
           "action_label": ACTION_WORDS.get(t["action"], t["action"]),
           "action_short": ACTION_SHORT.get(t["action"], t["action"]), "ref": t["ref"], "set_by": who,
           "set_kind": t["set_kind"], "why": t["why"], "created_at": t["created_at"],
           "set_label": WORDS["set"].format(who=who, ago=ago or "now", why=t["why"] or "—"),
           "status": t["status"], "group": t["group_id"], "backstop_at": t["backstop_at"]}
    if t["status"] == "open":
        p, said = None, None
        if points is not None:
            k = key_of(m, sc)
            p = projected(points, k, t["op"], float(t["threshold"]), value, now)
            said = (WORDS["projected"].format(date=_date(p)) if p else
                    WORDS["projected_wait"] if not any(k in v for _at, v in points) else WORDS["projected_none"])
        out["projected"], out["projected_label"] = p, said
        out["remove"] = {"label": WORDS_UI["remove"], "tip": WORDS_UI["remove_tip"],
                         "title": WORDS_UI["remove_title"].format(id=t["id"]),
                         "text": WORDS_UI["remove_text"].format(line=line, action=out["action_short"])}
        out["backstop_label"] = (WORDS["backstop_line"].format(date=_date(t["backstop_at"]),
                                                               action=ACTION_SHORT.get(t["action"], t["action"]))
                                 if t["backstop_at"] else WORDS["backstop_off"])
        until = _held(t, gaps or {})
        gap = GAP_S.get(t["action"], 0)
        out["held_label"] = (WORDS["held"].format(action=out["action_short"], ago=labels._ago(until - gap, now) or "now",
                                                  gap=_gap_words(gap), date=labels._clock(until))
                             if until and _due(t, vals, now)[0] else None)
    elif t["status"] == "fired":
        out.update(fired_at=t["fired_at"], fired_value=t["fired_value"], fired_by=t["fired_by"], result=t["result"],
                   state_label=WORDS["fired"].format(ago=labels._ago(t["fired_at"], now) or "now",
                                                     value=_num(t["fired_value"], mkind),
                                                     how=WORDS["fired_how"].get(t["fired_by"] or "", "?"),
                                                     result=t["result"] or "—"))
    else:
        by = t["cancelled_by"] or "?"
        out.update(cancelled_at=t["cancelled_at"], cancelled_by=by,
                   state_label=(WORDS["cancelled_group"].format(ago=labels._ago(t["cancelled_at"], now) or "now",
                                                                id=by[1:]) if by.startswith("#") else
                                WORDS["cancelled"].format(ago=labels._ago(t["cancelled_at"], now) or "now", who=by)))
    return out


def list_view(b: dict, now: float | None = None, a: dict | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    vals = measures(b, a)
    pts = _points(bid)
    gaps = _gap_until(db.business(bid) or b, now)
    opened = [_row_view(t, vals, now, pts, gaps) for t in _open(bid)]
    recent = [_row_view(t, vals, now) for t in db.q(
        "SELECT * FROM audit_triggers WHERE business_id=? AND status!='open' ORDER BY COALESCE(fired_at, "
        "cancelled_at) DESC, id DESC LIMIT ?", (bid, FIRED_SHOWN))]
    from . import labels
    methods = sorted({m for k in vals if k.startswith("method_deals:")
                      for m in [k.split(":", 1)[1]] if labels.METHOD_ID.match(m)})
    ms = []
    for name, (sc, mkind, _w) in MEASURES.items():
        scopes = list(SOURCE_SCOPES) if sc == "class" else methods if sc == "method" else []
        if sc == "method" and not scopes:
            continue
        ms.append({"id": name, "label": measure_words(name, "…") if sc else measure_words(name), "scope": sc,
                   "scopes": [{"id": s, "value_label": _num(value_of(vals, name, s), mkind)} for s in scopes],
                   "kind": mkind, "value_label": "" if sc else _num(value_of(vals, name, None), mkind)})
    return {"head": WORDS_UI["head"], "text": WORDS_UI["text"], "none": WORDS_UI["none"], "open": opened,
            "recent": recent, "measures": ms,
            "actions": [{"id": x, "label": ACTION_WORDS[x], "short": ACTION_SHORT[x]} for x in ROBOT_ACTIONS],
            "backstop_days": BACKSTOP_DAYS, "words": dict(WORDS_UI), "route": f"businesses/{bid}/audit/triggers"}


def digest(b: dict, a: dict | None = None, now: float | None = None) -> list[dict]:
    """The open triggers for the member's agent (outcome_audit.digest's `watch`): [{id, measure, scope, line, action, set_by, why, projected, backstop_at}]."""
    v = list_view(b, now, a)
    return [{k: t.get(k) for k in ("id", "measure", "scope", "line", "action", "set_by", "set_kind", "why",
                                   "projected", "backstop_at")} for t in v["open"]]



def _due(t: dict, vals: dict[str, float], now: float) -> tuple[str | None, float | None]:
    """(fired_by: measure | backstop | None, the value now)."""
    v = value_of(vals, t["measure"], t["scope"]) if t["measure"] in MEASURES else None
    if crossed(t["op"], v, float(t["threshold"])):
        return "measure", v
    if t["backstop_at"] and now >= float(t["backstop_at"]):
        return "backstop", v
    return None, v


def _fire_line(t: dict, value: float | None, how: str, *, robot: bool = False) -> str:
    mkind = MEASURES.get(t["measure"], (None, "count", ""))[1]
    mw = measure_words(t["measure"], t["scope"]) if t["measure"] in MEASURES else t["measure"]
    cond = WORDS["cond"].format(op=OP_WORDS.get(t["op"], t["op"]), threshold=_num(t["threshold"], mkind))
    who = t["set_by"] or KIND_WORDS.get(t["set_kind"], "?")
    if robot and t["set_kind"] in ("member", "agent"):
        who = caller.third_person(who)
    if how == "backstop":
        days = round((float(t["backstop_at"]) - float(t["created_at"])) / DAY)
        return WORDS["fire_backstop"].format(days=days, id=t["id"], measure=mw, value=_num(value, mkind),
                                             cond=cond, who=who, why=t["why"] or "—")
    return WORDS["fire"].format(measure=mw, value=_num(value, mkind), cond=cond, id=t["id"], who=who,
                                why=t["why"] or "—")


def evaluate(b: dict, now: float | None = None, a: dict | None = None) -> list[int]:
    now = now or time.time()
    bid = b["id"]
    with _eval_lock(bid):
        fired = _fire(b, now, a)
    if not fired:
        return []
    b = db.business(bid) or b
    results: dict[int, str] = {}
    for action in ACTIONS:
        mine = [f for f in fired if f[0]["action"] == action]
        if not mine:
            continue
        try:
            res = _act(b, action, mine, now)
        except Exception as e:
            events.emit("error", f"the measure trigger's {action} failed: {type(e).__name__}: {e}"[:600],
                        business_id=bid)
            res = {f[0]["id"]: WORDS["r_failed"].format(why=f"{type(e).__name__}: {e}"[:200]) for f in mine}
        results.update(res)
    for t, v, how, line in fired:
        res = results.get(t["id"]) or "—"
        db.x("UPDATE audit_triggers SET result=? WHERE id=?", (res[:500], t["id"]))
        events.emit("supervisor", WORDS["event_fire"].format(id=t["id"], how=WORDS["fired_how"][how], line=line,
                                                             result=res)[:1000], business_id=bid)
    events.state(bid, "data")
    return [f[0]["id"] for f in fired]


def _eval_lock(bid: str) -> threading.Lock:
    with _eval_guard:
        lk = _eval_locks.get(bid)
        if lk is None:
            lk = _eval_locks[bid] = threading.Lock()
        return lk


def _fire(b: dict, now: float, a: dict | None) -> list[tuple[dict, float | None, str, str]]:
    bid = b["id"]
    b = db.business(bid) or b
    meta = b.get("meta") or {}
    opened = _open(bid)
    vals = measures(b, a) if opened else {}
    gaps = _gap_until(b, now)
    fired: list[tuple[dict, float | None, str, str]] = []
    held: list[float] = []
    for t in opened:
        how, v = _due(t, vals, now)
        if not how:
            continue
        until = _held(t, gaps)
        if until:
            held.append(until)
            continue
        if not _changed("UPDATE audit_triggers SET status='fired', fired_at=?, fired_value=?, fired_by=? WHERE id=? "
                        "AND status='open'", (now, v, how, t["id"])):
            continue
        if t["group_id"]:
            _changed("UPDATE audit_triggers SET status='cancelled', cancelled_at=?, cancelled_by=? WHERE "
                     "business_id=? AND group_id=? AND status='open' AND id!=?",
                     (now, f"#{t['id']}", bid, t["group_id"], t["id"]))
        fired.append((t, v, how, _fire_line(t, v, how)))
    stamp: dict[str, Any] = {}
    if (min(held) if held else None) != meta.get(HELD_AT):
        stamp[HELD_AT] = min(held) if held else None
    gapped = {f[0]["action"] for f in fired if f[0]["action"] in GAP_S and f[0]["set_kind"] != "app"}
    if gapped:
        fa = meta.get(FIRED_AT) if isinstance(meta.get(FIRED_AT), dict) else {}
        stamp[FIRED_AT] = {**fa, **{act: now for act in gapped}}
    if stamp:
        db.merge_meta(bid, **stamp)
    return fired


def _refused_lately(b: dict, now: float) -> float | None:
    from . import labels
    try:
        at = float((b.get("meta") or {}).get("labels_review_refused_at") or 0)
    except (TypeError, ValueError):
        return None
    return at if at and now - at < labels.AUTO_REVIEW_RETRY_S else None


def _act(b: dict, action: str, fired: list[tuple[dict, float | None, str, str]], now: float) -> dict[int, str]:
    """Run one action for the triggers that fired with it — {trigger id: what it did, in words}."""
    bid = b["id"]
    ids = [f[0]["id"] for f in fired]
    if action == "review":
        from . import labels
        for t, v, h, _line in fired:
            labels.pend_audit_line(bid, {"id": f"trigger:{t['id']}", "line": _fire_line(t, v, h, robot=True),
                                         "at": now})
        why = labels.auto_review_due(b, now)
        if why:
            return {i: WORDS["r_review_wait"].format(why=why) for i in ids}
        refused = _refused_lately(db.business(bid) or b, now)
        if refused:
            return {i: _gap_said(refused) for i in ids}
        rev = labels.auto_review(b, {}, now)
        if not rev:
            return {i: WORDS["r_review_refused"] for i in ids}
        left = {p.get("id") for p in labels._pending_audit(db.business(bid) or b)}
        from . import senior
        request = db.jload((senior.review_row(rev) or {}).get("meta"), {}).get("request") or {}
        return {i: (WORDS["r_queued"] if f"trigger:{i}" in request.get("pending", []) else
                    WORDS["r_review_next"] if f"trigger:{i}" in left else WORDS["r_review"]) for i in ids}
    if action == "revision":
        with _rev_lock:
            cur = db.business(bid) or b
            pend = [*((cur.get("meta") or {}).get(REVISION_PENDING) or []),
                    *({"id": f"trigger:{t['id']}", "line": _fire_line(t, v, h, robot=True), "at": now,
                       "by": t["set_by"], "kind": t["set_kind"]} for t, v, h, _line in fired)]
            db.merge_meta(bid, **{REVISION_PENDING: pend[-OPEN_MAX:]})
            why = _revise(db.business(bid) or b, now)
        return {i: WORDS["r_revision"] if why is None else WORDS["r_revision_wait"].format(why=why) for i in ids}
    if action == "notice":
        name = b.get("name") or bid
        lines = [line for _t, _v, _h, line in fired]
        db.notify(bid, "info", WORDS["notice"].format(name=name, line=lines[0]) if len(lines) == 1 else
                  WORDS["notices"].format(name=name, n=len(lines), lines="; ".join(lines)))
        return {i: WORDS["r_notice"] for i in ids}
    if action == "rereview":
        try:
            from . import outcome_choice
        except ImportError:
            events.emit("error", "a measure trigger's re-review fired, but outcome_choice is not part of this app yet",
                        business_id=bid)
            return {i: WORDS["r_missing"].format(what="the member's choice (outcome_choice)") for i in ids}
        out = {}
        for t, _v, _h, _line in fired:
            said = outcome_choice.rereview(b, t["ref"])
            out[t["id"]] = said if isinstance(said, str) and said else WORDS["r_rereview"]
        return out
    if action == "test_offer":
        try:
            from . import test_trades
        except ImportError:
            events.emit("error", "a measure trigger's test-trade offer fired, but test_trades is not part of this app "
                                 "yet", business_id=bid)
            return {i: WORDS["r_missing"].format(what="the test trades (test_trades)") for i in ids}
        out = {}
        for t, _v, _h, _line in fired:
            out[t["id"]] = WORDS["r_offer"] if test_trades.offer(b, ref=t["ref"]) else WORDS["r_offer_none"]
        return out
    return {}


def _gap_said(refused: float) -> str:
    from . import labels
    return WORDS["r_review_gap"].format(ago=labels._ago(refused) or "just now",
                                        date=labels._clock(refused + labels.AUTO_REVIEW_RETRY_S))


def _done(bid: str, ids: list[str], said: str) -> None:
    tids = [int(i.split(":", 1)[1]) for i in ids if i.startswith("trigger:") and i.split(":", 1)[1].isdigit()]
    for tid in tids:
        db.x("UPDATE audit_triggers SET result=? WHERE id=? AND business_id=? AND status='fired'", (said, tid, bid))
    if tids:
        events.state(bid, "data")


def reviewed(bid: str, ids: list[str]) -> None:
    """labels._start_auto: the review that covers these held lines started."""
    _done(bid, ids, WORDS["r_review"])


def _setters(pend: list[dict]) -> str:
    names = []
    for p in pend:
        k = p.get("kind")
        n = (caller.third_person(p.get("by")) if k in ("member", "agent") else ROBOT_BY if k == "robot" else APP)
        if n not in names:
            names.append(n)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _robot_wait(b: dict, now: float) -> str | None:
    from . import labels
    bid = b["id"]
    days = labels.period_days(bid)
    if not days:
        return WORDS["robot_off"]
    last = labels.state(bid).get("run_at")
    if last and now - float(last) < days * DAY:
        return WORDS["robot_period"].format(days=labels._days_words(days), ago=labels._ago(float(last), now))
    if labels._busy_install():
        return WORDS["busy_install"]
    return None


def _revise(b: dict, now: float) -> str | None:
    from . import labels
    bid = b["id"]
    with _rev_lock:
        b = db.business(bid) or b
        pend = [p for p in ((b.get("meta") or {}).get(REVISION_PENDING) or []) if isinstance(p, dict) and p.get("line")]
        if not pend:
            return None
        asked = any(p.get("kind") in ("member", "agent") for p in pend)
        why = labels.base_refusal(b, scheduled=True) or labels.gate(b, scheduled=True)
        if not why and not asked:
            why = _robot_wait(b, now)
        if not why and labels.active_pass(bid):
            why = WORDS["busy"]
        if why:
            return why
        member = all(caller.is_member(p.get("by")) for p in pend)
        rid = labels.queue_pass(b, "measure" if asked else "measure_robot", member=member, by=_setters(pend),
                                why="\n".join(p["line"] for p in pend))
        if not rid:
            return WORDS["busy"]
        done = {p.get("id") for p in pend}
        rest = [p for p in (((db.business(bid) or {}).get("meta") or {}).get(REVISION_PENDING) or [])
                if isinstance(p, dict) and p.get("id") not in done]
        db.merge_meta(bid, **{REVISION_PENDING: rest or None})
    _done(bid, [str(i or "") for i in done], WORDS["r_revision"])
    return None


def retry(b: dict, now: float | None = None) -> None:
    from . import labels
    now = now or time.time()
    bid = b["id"]
    meta = b.get("meta") or {}
    try:
        if labels._pending_audit(b) and not labels.auto_review_due(b, now) and not _refused_lately(b, now):
            labels.auto_review(b, {}, now)
    except Exception as e:
        events.emit("error", f"the held review of a measure trigger could not start: {type(e).__name__}: {e}"[:600],
                    business_id=bid)
    try:
        if meta.get(REVISION_PENDING):
            _revise(db.business(bid) or b, now)
    except Exception as e:
        events.emit("error", f"the held revision of a measure trigger could not start: {type(e).__name__}: {e}"[:600],
                    business_id=bid)



def _pass(b: dict, now: float | None = None, *, evaluate_it: bool = True) -> None:
    from . import outcome_own
    try:
        now = now or time.time()
        b = db.business(b["id"]) or b
        if evaluate_it:
            if outcome_own.enabled() and outcome_own.refresh(b):
                from . import outcome_audit
                outcome_audit.after_own(b, watch=False)
            evaluate(b, now)
        retry(db.business(b["id"]) or b, now)
    except Exception as e:
        events.emit("error", f"the measure triggers could not be checked: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))


def _spawn(b: dict, now: float | None = None, *, evaluate_it: bool = True, skip_live: bool = False) -> bool:
    bid = b["id"]
    live = _THREADS.get(bid)
    if skip_live and live and live.is_alive():
        return False
    t = threading.Thread(target=_pass, args=(b, now), kwargs={"evaluate_it": evaluate_it}, daemon=True,
                         name=f"audit-watch-{bid}")
    _THREADS[bid] = t
    t.start()
    return True


def after_pass(b: dict) -> None:
    from . import labels, profile
    if not b or not b.get("id"):
        return
    bid = b["id"]
    a = profile.audit(bid)
    if isinstance(a, dict) and not a.get("error") and "deals" in a:
        record(b, measures(b, a))
    meta = (db.business(bid) or b).get("meta") or {}
    if _open(bid) or meta.get(REVISION_PENDING) or meta.get(labels.AUDIT_PENDING_KEY):
        _spawn(b)


def after_own(b: dict) -> None:
    from . import labels
    if not b or not b.get("id"):
        return
    meta = (db.business(b["id"]) or b).get("meta") or {}
    if _open(b["id"]) or meta.get(REVISION_PENDING) or meta.get(labels.AUDIT_PENDING_KEY):
        _spawn(b)


_LAST = {"at": 0.0}


def tick(now: float | None = None) -> None:
    from . import ops
    if os.environ.get("HCB_AUDIT_WATCH", "on") == "off" or not ops.work_allowed():
        return
    now = now or time.time()
    if now - _LAST["at"] < TICK_S:
        return
    _LAST["at"] = now
    run_tick(now)


def run_tick(now: float | None = None) -> list[str]:
    from . import labels
    now = now or time.time()
    due = {r["business_id"] for r in db.q(
        "SELECT DISTINCT business_id FROM audit_triggers WHERE status='open' AND ((backstop_at IS NOT NULL AND "
        f"backstop_at<=?) OR measure IN ({','.join('?' * len(LIVE_MEASURES))}))", (now, *LIVE_MEASURES))}
    seen = []
    for b in db.businesses():
        meta = b.get("meta") or {}
        try:
            gap_due = bool(meta.get(HELD_AT)) and float(meta[HELD_AT]) <= now
        except (TypeError, ValueError):
            gap_due = True
        if b["id"] not in due and not gap_due and not meta.get(REVISION_PENDING) and \
                not meta.get(labels.AUDIT_PENDING_KEY):
            continue
        try:
            if _spawn(b, now, evaluate_it=b["id"] in due or gap_due, skip_live=True):
                seen.append(b["id"])
        except Exception as e:
            events.emit("error", f"the measure triggers' tick failed: {type(e).__name__}: {e}"[:600],
                        business_id=b["id"])
    return seen



def show(b: dict, now: float | None = None) -> dict:
    from . import outcome_audit, profile
    now = now or time.time()
    st = outcome_audit.state(b)
    a = profile.audit(b["id"]) if st["state"] == "measured" else None
    f = outcome_audit.facts(b, a) if a is not None else None
    cur = outcome_audit.profile_current(b) if f else None
    vals = measures(b, a)
    w = list_view(b, now, a)
    return {"state": st["state"], "why": st["why"], "at": st["at"], "file": outcome_audit.FILE, "current": cur,
            **({"older": outcome_audit.WORDS["older"]} if cur is False else {}),
            "facts": [f"{k}: {v}" for k, v in outcome_audit.fact_lines(b, f)],
            "findings": [{k: x[k] for k in ("id", "code", "item", "serious", "text")}
                         for x in outcome_audit.findings(b, f)] if f and cur else [],
            "measures": {k: round(v, 6) for k, v in sorted(vals.items())},
            "measure_names": {k: MEASURES[k][2] for k in MEASURES},
            "triggers": w["open"], "recent": w["recent"]}


def _robot(ctx: dict) -> tuple[str, dict]:
    """(the robot's label, its run) — Bad for a script, a senior reviewer or a run of another business."""
    from .agent_api import Bad
    if not ctx.get("run_id") or ctx.get("script"):
        raise Bad(WORDS["script"])
    r = db.q1("SELECT id, role, title, business_id FROM runs WHERE id=?", (ctx["run_id"],))
    if not r or r.get("business_id") != ctx.get("business_id"):
        raise Bad(WORDS["script"])
    if (r.get("role") or "").startswith("senior_review"):
        raise Bad(WORDS["senior"])
    return ROBOT.format(title=(r.get("title") or r.get("role") or "main")[:60]), r


def _cmd_show(ctx, body):
    from .agent_api import _b
    return {"ok": True, **show(_b(ctx))}


def _cmd_watch(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    who, run = _robot(ctx)
    body = body or {}
    from . import labels
    if (run.get("role") or "") == labels.ROLE and (body.get("do") or body.get("action")) == "revision":
        raise Bad(WORDS["own_revision"])
    try:
        t = add(b, body.get("measure"), body.get("scope") or body.get("method"), body.get("when"),
                body.get("do") or body.get("action"), body.get("why"), who,
                backstop_days=body.get("backstop"), kind="robot", run_id=run["id"])
    except Invalid as e:
        raise Bad(e.errors)
    _emit(ctx, "tool", f"audit watch #{t['id']}: {t['line']} → {t['action_short']}")
    return {"ok": True, "id": t["id"], "trigger": t, "note": WORDS["robot_note"]}


def _cmd_unwatch(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    who, _run = _robot(ctx)
    try:
        t = cancel(b, (body or {}).get("id"), who, kind="robot")
    except (LookupError, PermissionError) as e:
        raise Bad(str(e.args[0] if e.args else e))
    _emit(ctx, "tool", f"audit unwatch #{t['id']}: {t['line']}")
    return {"ok": True, "id": t["id"], "trigger": t, "note": WORDS["said_cancel"].format(id=t["id"])}


def register_agent_commands() -> None:
    from .agent_api import handler
    for name, fn in (("audit_show", _cmd_show), ("audit_watch", _cmd_watch), ("audit_unwatch", _cmd_unwatch)):
        handler(name)(fn)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def audit_view(b: dict, now: float | None = None) -> dict:
    from . import outcome_audit
    now = now or time.time()
    v = outcome_audit.view(b, now)
    return {"audit": {k: x for k, x in v.items() if k != "watch"} if v else v, **show(b, now),
            "watch": list_view(b, now)}


@router.get("/api/businesses/{bid}/audit")
def get_audit(bid: str):
    return audit_view(_biz(bid))


@router.post("/api/businesses/{bid}/audit/triggers")
def post_trigger(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": ["the body must be a JSON object"]})
    who = caller.label(request)
    try:
        t = add(b, body.get("measure"), body.get("scope"), body.get("when"), body.get("action") or body.get("do"),
                body.get("why"), who, backstop_days=body.get("backstop_days", body.get("backstop")))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors})
    return {"ok": True, "trigger": t,
            "said": WORDS["said_add"].format(id=t["id"], line=t["line"], action=t["action_short"])}


@router.delete("/api/businesses/{bid}/audit/triggers/{tid}")
def delete_trigger(bid: str, tid: str, request: Request):
    b = _biz(bid)
    try:
        t = cancel(b, tid, caller.label(request))
    except LookupError as e:
        raise HTTPException(404, str(e.args[0] if e.args else e))
    except PermissionError as e:
        raise HTTPException(403, str(e.args[0] if e.args else e))
    return {"ok": True, "trigger": t, "said": WORDS["said_cancel"].format(id=t["id"])}
