"""Open labelling items — the items about the history's outcomes the robot must answer by name."""
from __future__ import annotations

import os
import pathlib
import re
import sqlite3
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, workflow_schema

router = APIRouter()

KINDS = ("defect", "finding")
SOURCES = ("checkout", "senior")
STATUSES = ("open", "corrected", "not_a_defect", "fixed", "accepted", "void")
CLOSED = STATUSES[1:]
ANSWERS = {"defect": ("corrected", "not_a_defect", "pending"), "finding": ("fixed", "disputed", "pending")}
ALL_ANSWERS = ("corrected", "not_a_defect", "fixed", "disputed", "pending")
CLOSING = ("corrected", "not_a_defect", "fixed")
NEEDS = {"corrected": ("how", "where", "rows"), "fixed": ("how", "where"), "not_a_defect": ("why",),
         "disputed": ("why",), "pending": ("plan",)}
ANSWER_FIELDS = ("ids", "status", "how", "where", "rows", "why", "plan")
SEVERITIES = ("blocking", "important")
WRONG_KIND = "wrong_product"
CATEGORY = "outcomes"
REF = "label_issue:"
DAY = 86400.0
SEEN_KEPT = 20
TITLE_MAX = 200
TEXT_MAX = 1200
FIELD_MAX = 300
EXECUTE_REASON_MAX = 160
HOW_MAX = 600
WHY_MAX = 300
PLAN_MAX = 300
WHERE_MAX = 20
WHERE_ITEM_MAX = 300
IDS_MAX = 200
ENTRIES_MAX = 200
REQUIRED_MAX = 50
SHOWN_MAX = 50
CLOSED_SHOWN_S = 14 * DAY
CLOSED_SHOWN_MAX = 10
TOLD_AFTER_S = 3 * DAY
BACKFILL_DAYS = 30
BACKFILL_SETTING = "label_issues_backfill"
CHECK_ITEMS = {"defect": 7, "finding": 17}
CHECK_CODES = {"defect": "defect_open", "finding": "finding_open"}
ACCEPT = "Accept finding #{seq} as it stands: “{title}”"
ACCEPT_TITLE_MAX = 120
MUST_FIX = "The robot must fix it"

WRONG_RE = re.compile(
    r"\b(?:wrong|different|another)\s+(?:product|item|set|model|edition|variant)s?\b"
    r"|\bnot\s+the\s+same\s+(?:product|item|set|model|edition|variant)\b"
    r"|\bmis-?(?:identified|matched)\s+(?:product|item|set)s?\b"
    r"|\bnot\s+(?:an?\s+)?equivalent\b", re.I)

SEVERITY_TAGS = ("blocking", "important", "minor")
AREAS = ("outcomes", "tables", "collection", "description", "instrument", "procedure", "other")
TRACKED_AREA = "outcomes"
LABEL_TRIGGERS = ("labels", "labels_new", "labels_changed", "audit", "refused")
_FINDINGS = re.compile(r"^#{1,6}[ \t]*Findings\b[^\n]*\n?(.*?)(?=^#{1,6}\s|\Z)", re.M | re.S | re.I)
_ITEM = re.compile(r"^\s{0,3}(?:[-*+]\s+)?(\d{1,3})[.)]\s+(.*)$")
_BULLET = re.compile(r"^\s?[-*+]\s+(.*)$")
_TAG = re.compile(r"^[\s*_]*\[[\s*_]*([A-Za-z]{1,20})[\s*_]*\][\s*_:]*")
_SEVERITY_ANY = re.compile(r"\[[\s*_]*(blocking|important|minor)[\s*_]*\]", re.I)
_EVIDENCE = re.compile(r"[\s*_]*(?:[—–-]+|[.;:,])?[\s*_]*\bEvidence[\s*_]*:", re.I)
WAS_RE = re.compile(r"\(\s*was\s+(?:finding\s+)?#\s*(\d{1,6})\s*\)", re.I)
OUTCOME_WORDS = re.compile(
    r"\b(?:re|un|mis)?label(?:s|l?ed|l?ing|l?ers?)\b|\brelabel\b|\blabel_(?:source|method)\b|\bLABELS\.md\b"
    r"|\boutcome|\bsales\s+tape\b|data/sales|\bsale_source\b|\bresal|\bresell|\bsell-through\b|\bsold\b"
    r"|\bhorizon|\bwrite-?offs?\b|\breconstruct|\bequivalen|\bmatch(?:ers?|ing)\b|\bmis-?match(?:e[sd]|ing)?\b"
    r"|\bmatched(?:_as|\s+(?:as|to))\b|\bdeliver|\bfulfil|\bone[- ]hour\b", re.I)
_LOOKS_ACCEPT = re.compile(r"^\W*accept\s+(?:the\s+)?(?:senior\s+(?:review(?:'s)?\s+)?)?finding\b", re.I)

WORDS = {
    "excluded_defect": "Left out by the robot — not the item the history valued it as (data defect #{seq}): {reason}",
    "defect_opened": ("“{name}”: the robot left “{title}” out of portfolio #{trade} — it is not the item the history "
                      "valued it as{matched}. Data defect #{seq}: the history still holds that match; the robot's "
                      "next labels report must say how it corrected it (Data tab)."),
    "defect_reopened": ("“{name}”: the robot left “{title}” out of portfolio #{trade} again — data defect #{seq}, "
                        "which its labels report had closed ({was}), is open again; its next labels report must "
                        "answer it (Data tab)."),
    "defects_opened": ("“{name}”: the robot left {what} out of portfolio #{trade} — not the items the history valued "
                       "them as: {ids}. The history still holds those matches; the robot's next labels report must say "
                       "how it corrected each (Data tab)."),
    "defects_new": "data defect{s} {ids} (new)",
    "defects_reopened": "data defect{s} {ids} open again (its labels report had closed {them})",
    "backfill": ("“{name}”: {what} the robot left out at checkout in the last {days} days as the wrong product "
                 "{are} now tracked ({ids}) — the history still holds {them}; the robot's next labels report must "
                 "say how it corrected {them} (Data tab)."),
    "findings_opened": ("“{name}”: the senior review of {day} has {what} about the outcomes ({ids}) — the app keeps "
                        "{them} open until the robot's labels report says how it fixed {them}, or you accept {them} "
                        "as {it} {stand}, by number (Data tab).{again}"),
    "findings_again": " It also reports {ids} again, which the robot had closed: open again.",
    "findings_kept": (" It reports {ids} again, which you accepted as {it} stood — your acceptance stands; what it "
                      "says now is a new finding."),
    "findings_reopened": ("“{name}”: the senior review of {day} reports {what} again that the robot had closed ({ids}) "
                          "— open again until the robot's labels report says how it fixed {them}, or you accept "
                          "{them} as {it} {stand}, by number (Data tab)."),
    "findings_backfill": ("“{name}”: {what} of the senior reviews of the last {days} days about the outcomes {are} now "
                          "tracked ({ids}) — each stays open until the robot's labels report says how it fixed it, or "
                          "you accept it as it stands, by number (Data tab)."),
    "ev_findings": "senior review {review}: {what} about the outcomes kept open — {ids}",
    "ev_findings_again": "senior review {review} reports {ids} again — open again",
    "ev_findings_before_fix": ("senior review {review} reports {ids} again, but it ended before the robot's fix — "
                               "the fix stands; the next senior review checks {them}"),
    "ev_void": "the senior review {review} could not run: {what} void ({ids})",
    "ev_restored": "the senior review {review} could not run: {ids} closed again as before it reported {them} again",
    "ev_restored_question": ("finding #{seq} is closed again as before the senior review {review} reported it again — "
                             "the question about its dispute (#{tid}) is withdrawn"),
    "waiting": ("“{name}”: {what} {waits} for the robot's answer for over {days} days — {ids}. Its next labels "
                "report must answer {them}; the Data tab shows each{close}."),
    "waiting_close_defect": " (“Not a defect” closes a defect that is not one)",
    "waiting_close_finding": " (only you accept a finding as it stands, by its number)",
    "dispute_title": "The robot disputes finding #{seq} — accept it as it stands, or the robot must fix it?",
    "dispute_body": ("A senior review found ({severity}): “{title}”\n\nThe robot disputes it:\n> {why}\n\n"
                     "- **{accept}** — the finding closes; the robot is not asked again.\n"
                     "- **{must}** — it stays open; the robot answers it again in its next labels report.\n\n"
                     "Only you decide. Nothing waits on it: the robot goes on meanwhile."),
    "dispute_notify": "“{name}”: the robot disputes the senior review's finding #{seq} — your decision (Data tab).",
    "disputes_notify": ("“{name}”: the robot disputes {n} senior review findings ({ids}) — your decision on each, by "
                        "its number (Data tab)."),
    "ev_dispute_withdrawn": ("finding #{seq}: the robot's labels report #{rid} says it is fixed — the question about "
                             "its dispute (#{tid}) is withdrawn; the next senior review checks the fix"),
    "ev_must_fix_reopened": ("finding #{seq}: the member says the robot must fix it — open again (it was {was}); the "
                             "robot's next labels report answers it again"),
    "agent_only": ("Only the member closes a labelling item this way — on the Data tab. The robot answers it in its "
                   "labels report (`issues`)."),
    "unknown": "There is no labelling item #{seq} in this business.",
    "not_a_defect_kind": "#{seq} is a senior review's finding — accept it as it stands, or the robot fixes it.",
    "accept_kind": "#{seq} is a data defect — “Not a defect” closes it.",
    "closed_already": "#{seq} is closed already ({status}).",
    "dismissed": ("Data defect #{seq} closed: not a defect — it stays closed if the robot leaves that listing out "
                  "again."),
    "accepted": "Finding #{seq} accepted as it stands — it is closed; the robot is not asked again.",
    "check_defect": ("{n} open data defect{s} ({ids}) — listings the checkout left out as the wrong product are still "
                     "matched in the history: the robot's next labels report corrects {them} (`issues`)"),
    "check_finding": ("{n} open senior review finding{s} about the outcomes ({ids}) — fixed with evidence in the "
                      "robot's labels report, or accepted by the member by name"),
    "answer_rule": "{what}: only the member accepts it as it stands, by name",
    "answer_rule_what": "finding #{seq} of a senior review",
    "answer_rule_any": "a senior review's finding",
    "review_problem": "Labelling items wait for the robot's answer",
    "review_evidence": "{items} ({ids}) open for over {days} days with no answer from the robot, or only a plan",
    "review_fix": ("the member is told once per item; the robot's next labels report must answer them (the labelling "
                   "pass's trigger)"),
    "review_fix_told": "none — the member was told; the robot's next labels report must answer them",
}
ROBOT_WORDS = {
    "propose": ("Recorded as data defect{s} {ids}: the history still values {it} as what you said {they} {are} not. "
                "Fix the matching in your scripts (name the matcher in the method's `where`), rebuild the tables, and "
                "answer {it} in your next `hcb labels report` under `issues` ({{\"ids\": [N], \"status\": "
                "\"corrected\", \"how\", \"where\", \"rows\"}})."),
    "propose_item": ("excluded `{key}` (data defect #{seq}): no `item` — give the market's own listing id (the same "
                     "on every menu), or the app cannot recognise this listing as the same defect next time."),
    "unanswered_defect": ("issues: open data defect #{seq} ({source} as the wrong product: {label}) is not answered "
                          "— {{\"ids\": [{seq}], \"status\": \"corrected\", \"how\", \"where\", \"rows\"}} | "
                          "not_a_defect (why) | pending (plan)"),
    "unanswered_finding": ("issues: open finding #{seq} ({source}: {label}) is not answered — {{\"ids\": [{seq}], "
                           "\"status\": \"fixed\", \"how\", \"where\"}} | disputed (why: the member then decides by "
                           "name) | pending (plan)"),
    "unanswered_warn": ("issues: #{seq} is open and not answered — {why}; answer it in the next report"),
    "why_script": "a script's report cannot answer it",
    "why_during": "it opened during this run",
    "script_answer": "issues: a script's report cannot answer #{seq} — ignored; the robot answers it in its own report",
    "older": ("issues: {n} older open item{s} not answered ({ids}) — only the newest {max} are required in one "
              "report; answer the rest in the next"),
    "history": ("{p}: #{seq} — the history (data/menus.*) was not rebuilt since the listing was last left out at "
                "checkout ({at}): correct it in your scripts and rebuild before you report it corrected"),
    "nothing": ("{p}: nothing in the labelling changed since #{seq} was opened — fix it, name the script in `where`, "
                "rebuild"),
    "closed": "{p}: #{seq} is already closed ({status}) — nothing to answer",
    "rows0": "{p}: rows 0 — say how many history rows the correction of #{seq} changed (relabelled or blanked)",
    "block_head": ("\nOPEN LABELLING ITEMS — your `hcb labels report` must answer each under `issues` (it is refused "
                   "while one opened before this run is not answered; one answer may name several ids):"),
    "block_defect": ("- data defect #{seq}: {source} as the wrong product — {label}. The history still values it "
                     "so: fix the matching in your scripts (name the matcher in the method's `where`), rebuild "
                     "data/menus.*, then {{\"ids\": [{seq}], \"status\": \"corrected\", \"how\": \"…\", \"where\": "
                     "[\"…\"], \"rows\": N}} — or not_a_defect (why) | pending (plan){answer}"),
    "block_finding": ("- finding #{seq}: {source}: {label} → fixed (how, where — with the change made) | disputed "
                      "(why: the member then decides by name) | pending (plan){answer}"),
    "block_more": "- … and {n} more (`hcb labels schema` → open)",
    "block_answer": " Your last answer: {answer}.",
    "cycle": ("\nOPEN LABELLING ITEMS: {what} — {why}. Fix the matching or labelling in your scripts before you "
              "rebuild the tables, and answer {them} in your next `hcb labels report` under `issues` (`hcb labels "
              "schema` → open). They never hold this menu."),
    "cycle_defects": "listings left out at checkout as the wrong product that the history still values so",
    "cycle_findings": "senior review findings about the outcomes",
    "execute_head": ("\nOPEN DATA DEFECTS — listings the history still values as another product (left out at an "
                     "earlier checkout). If P34 selected one again, leave it out with `\"kind\": \"wrong_product\"` "
                     "and the same `item`:"),
    "source_finding": "the senior review {review} of {day}, finding {n}",
    "execute_row": "- #{seq} “{who}”{ids}{matched}",
    "execute_reason": " — left out then as: “{reason}”",
    "execute_no_item": (" — no `item` was given for it: if P34 selected this listing again, give the market's own "
                        "listing id this time"),
    "view_rule": "answer each in your next `hcb labels report` under `issues` (`hcb labels schema` → open)",
    "dossier_head": ("The robot answers each in its labels report (`issues`); a finding closes only by its fix or the "
                     "member's acceptance by name. Check every claimed correction against the files."),
    "dossier_open": "- {kind} #{seq} (open; {source}): {label}{answer}",
    "dossier_answer": " — the robot's last answer: {answer}",
    "dossier_none": " — not answered yet",
    "dossier_closed_head": "Closed in the last 30 days:",
    "dossier_closed": "- #{seq} {status} ({by}, {at}): {label}{how}{where}{why}{again}",
    "dossier_before_fix": ("; the senior review {review} — it ended before this fix — reported it again as its "
                           "finding {n}: check the fix"),
    "note_closed": " Closed: {ids}.",
    "note_open": " Still open: {ids} — the next labels report answers them again.",
    "review_head": ("FINDINGS THE APP KEEPS OPEN — {what} of this review about the outcomes ({ids}): {each} stays "
                    "open until your `hcb labels report` answers it under `issues` — fixed (how, where: after you "
                    "changed it) | disputed (why: the member then decides, by name) | pending (plan). Keeping your "
                    "approach in research/SENIOR_REVIEW_RESPONSE.md, a note or an earlier answer of the member does "
                    "not close it."),
    "review_row": "- #{seq} {label} (finding {n}){again}",
    "review_row_again": " — reported again; your last answer was: {answer}",
    "review_row_again_as": (" — this review reports it again as its finding {n}: {severity}“{title}”; your last "
                            "answer was: {answer}"),
    "feedback_keep": (" — never for a finding the app keeps open (about the outcomes: the list below): only your "
                      "labels report's `fixed` or the member's acceptance by name closes one"),
    "review_rule": ("- CONTEXT.md → “Open labelling items the app tracks”: the open items and the fixes the robot "
                    "claims. Check each claimed fix against the files; an earlier finding still not fixed is a "
                    "finding again, ending “(was #N)” (its number there) — never one the member accepted, unless it "
                    "got worse."),
    "accept_option": ("options: “Accept finding #N as it stands …” is the app's own option — only the member accepts a "
                      "finding (the Data tab, or the question the app asks when your labels report answers it "
                      "`disputed` with why). Ask without it."),
    "rule": ("issues[]: answer every open labelling item (`open`) — {\"ids\": [3, 4], \"status\": …}: a data defect "
             "corrected (how ≤ 600, where: the scripts you changed, rows: the history rows it changed — after you "
             "rebuilt data/menus.*) | not_a_defect (why ≤ 300) | pending (plan ≤ 300); a senior finding fixed (how, "
             "where) | disputed (why: the member then decides by name) | pending (plan). A report that leaves one "
             "opened before your run unanswered is refused; corrected/fixed with nothing in the labelling changed "
             "since it opened is refused — a labelling script changed (research/LABELS.md too, for a finding), never "
             "a method renamed, a file only named in `where`, SENIOR_REVIEW_RESPONSE.md, a note or a table"),
}
WORDS_UI = {
    "title": "Open labelling items",
    "text": ("Found at checkout and by senior reviews. Each stays open until the robot's labels report answers it "
             "with evidence — or you close it by its number. They never stop trading."),
    "empty": "No labelling items — none found at checkout nor by a senior review.",
    "fold": "Labelling items — {open} open",
    "more": "… and {n} more open (the robot's next labels report answers them all)",
    "defect": "Data defect #{seq}",
    "finding": "Finding #{seq}",
    "label_defect": "“{title}”{matched}",
    "matched": " — not {matched}",
    "source_defect_one": "left out at checkout of portfolio #{trades}",
    "source_defect_many": "left out at checkout of portfolios {trades} — {times} times",
    "source_defect_none": "left out at checkout — {times} time{s}",
    "source_times": " — {times} times",
    "source_finding": "finding {n} of the senior review of {day}",
    "opened": "opened {ago}",
    "reopened": "open again {ago}",
    "again": "Reported again {ago} by a later senior review (its finding {n}): {severity}“{title}”",
    "again_before_fix": ("Reported again {ago} by a senior review that ended before the robot's fix (its finding {n}): "
                         "{severity}“{title}” — the fix stands; the next senior review checks it"),
    "status": {"open": "Open", "corrected": "Corrected by the robot", "not_a_defect": "Not a defect",
               "fixed": "Fixed by the robot", "accepted": "Accepted as it stands",
               "void": "Void — its review could not run"},
    "status_by_member": {"not_a_defect": "Not a defect — closed by {who}",
                         "accepted": "Accepted as it stands by {who}"},
    "answer_none": "No answer from the robot yet — its next labels report must answer it",
    "answer": {"corrected": "The robot corrected it {ago}: {how}{rows}{where}",
               "not_a_defect": "The robot says it is not a defect {ago}: {why}",
               "fixed": "The robot fixed it {ago}: {how}{where}",
               "disputed": "The robot disputes it {ago}: {why} — your decision",
               "pending": "The robot's plan ({ago}): {plan}"},
    "rows": " — {rows} history rows",
    "where": " (where: {where})",
    "must_fix": "You said the robot must fix it {ago}",
    "step_label": "{n} open labelling item{s}",
    "step_line": "{parts} — the robot's next labels report answers {them}",
    "step_also": "{line} · {label}",
    "step_defects": "{n} data defect{s} found at checkout",
    "step_findings": "{n} senior review finding{s}",
    "not_a_defect": "Not a defect",
    "not_a_defect_tip": "The listing IS the item the history valued it as: close this defect (only you can)",
    "not_a_defect_confirm": ("Close data defect #{seq} ({label}): the listing is the item the history valued it as. "
                             "It stays closed if the robot leaves that listing out again."),
    "accept": "Accept as it stands",
    "accept_tip": "Close this finding as it stands, by its number — the robot is not asked to fix it again",
    "accept_confirm": "{accept} — the finding closes and the robot is not asked again.",
    "confirm_ok": "Close it",
    "archived": "The business is archived — unarchive it first.",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS label_issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  kind TEXT NOT NULL,
  source TEXT NOT NULL,
  ident TEXT NOT NULL,
  ref TEXT NOT NULL DEFAULT '',
  severity TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'open',
  answer TEXT NOT NULL DEFAULT '{}',
  basis_fp TEXT,
  times INTEGER NOT NULL DEFAULT 1,
  question_id INTEGER,
  opened_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_seen_at REAL,
  reopened_at REAL,
  closed_at REAL,
  closed_by TEXT NOT NULL DEFAULT '',
  closed_via TEXT NOT NULL DEFAULT '',
  told_at REAL,
  UNIQUE(business_id, kind, ident),
  UNIQUE(business_id, seq)
);
CREATE INDEX IF NOT EXISTS label_issues_open ON label_issues(business_id, status);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("label_issues",) if t not in workflow_schema.BUSINESS_TABLES))



def _safe(text: Any, n: int) -> str:
    s = " ".join(str(text if text is not None else "").split())
    if not s:
        return ""
    try:
        from . import codex_runner, secretscan
        s = secretscan.mask(codex_runner.scrub_text(s))
    except Exception:
        pass
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def norm(s: Any) -> str:
    t = " ".join(str(s if s is not None else "").lower().split())
    return t.strip(" .,;:!?\"'`()[]{}<>«»“”‘’-–—_/\\|*#~")


def ident_of(e: dict) -> str:
    """A defect's identity: the listing (its market item id, else its title, else the menu key) with what the history matched it to — the same listing left out on every menu is one defect."""
    who = norm(e.get("item")) or norm(e.get("title")) or norm(e.get("key"))
    return f"{who}|{norm(e.get('matched_as'))}"


def classify(e: Any) -> str | None:
    if not isinstance(e, dict):
        return None
    kind = e.get("kind")
    if kind == WRONG_KIND:
        return "robot"
    if kind in (None, "") and WRONG_RE.search(str(e.get("reason") or "")):
        return "words"
    return None


def _lb():
    """labelling_basis.py (fix 3's module) — None on an install without it (the evidence then falls back to the `where` files' times, filtered by NEVER_FILES / NEVER_DIRS)."""
    try:
        from . import labelling_basis
    except ImportError:
        return None
    return labelling_basis


def _basis_now(b: dict) -> tuple[dict | None, str | None]:
    lb = _lb()
    if lb is None:
        return None, None
    try:
        if not db.q1("SELECT 1 FROM label_reports WHERE business_id=? LIMIT 1", (b["id"],)):
            return None, None
        bas = lb.basis(b)
        return (bas, lb.fp(bas)) if isinstance(bas, dict) else (None, None)
    except Exception:
        return None, None


def _keep_basis(d: dict, bas: dict | None) -> None:
    """An item's detail takes the basis of its (re)opening — none at all when it is not known (an earlier one would be compared with a basis taken later: never like with like)."""
    if isinstance(bas, dict):
        d["basis"] = bas
    else:
        d.pop("basis", None)


def _current_basis(b: dict) -> dict | None:
    """The labelling's basis now, taken as it was at opening (`_basis_now`: the files and the stored report) — what `_evidence` compares an item's kept basis with."""
    lb = _lb()
    if lb is None:
        return None
    try:
        bas = lb.basis(b)
        return bas if isinstance(bas, dict) else None
    except Exception:
        return None


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else (many or one + 's')}"


def _ids(seqs: list[int], cap: int = 8) -> str:
    names = [f"#{int(s)}" for s in seqs]
    if len(names) > cap:
        return ", ".join(names[:cap]) + f" and {len(names) - cap} more"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def _ago(ts: Any, now: float | None = None) -> str:
    from .datastream import _ago as ago
    try:
        return ago(float(ts), now) if ts else ""
    except (TypeError, ValueError):
        return ""


def _utc(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def _day(ts: Any) -> str:
    try:
        t = time.gmtime(float(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"
    return f"{t.tm_mday} {time.strftime('%b', t)}"


def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    return {**r, "detail": db.jload(r.get("detail"), {}) or {}, "answer": db.jload(r.get("answer"), {}) or {}}


def noticed_at(it: dict) -> float:
    d = it.get("detail") if isinstance(it.get("detail"), dict) else db.jload(it.get("detail"), {}) or {}
    return max(float(it.get("opened_at") or 0), float(it.get("reopened_at") or 0), float(d.get("noticed_at") or 0))


_NOTICED = ("MAX(opened_at, COALESCE(reopened_at, 0), COALESCE(CASE WHEN json_valid(detail) THEN "
            "json_extract(detail, '$.noticed_at') END, 0))")


def get(bid: str, seq: int) -> dict | None:
    return _row(db.q1("SELECT * FROM label_issues WHERE business_id=? AND seq=?", (bid, int(seq))))


def by_id(iid: int) -> dict | None:
    return _row(db.q1("SELECT * FROM label_issues WHERE id=?", (int(iid),)))


def open_items(bid: str, limit: int | None = None) -> list[dict]:
    """The business's open items, the newest noticed first."""
    sql = f"SELECT * FROM label_issues WHERE business_id=? AND status='open' ORDER BY {_NOTICED} DESC, seq DESC"
    rows = db.q(sql + (" LIMIT ?" if limit else ""), (bid, int(limit)) if limit else (bid,))
    return [_row(r) for r in rows]


def counts(bid: str) -> dict:
    """{open, defects, findings} — the open items by kind (the digest, the state review's screen, step 2)."""
    rows = db.q("SELECT kind, COUNT(*) n FROM label_issues WHERE business_id=? AND status='open' GROUP BY kind", (bid,))
    by = {r["kind"]: int(r["n"]) for r in rows}
    return {"open": sum(by.values()), "defects": by.get("defect", 0), "findings": by.get("finding", 0)}


def due(bid: str, since: float) -> bool:
    return bool(db.q1(f"SELECT 1 FROM label_issues WHERE business_id=? AND status='open' AND {_NOTICED} > ? LIMIT 1",
                      (bid, float(since or 0))))


def _menu_seq(menu_id: str | None) -> int | None:
    if not menu_id:
        return None
    r = db.q1("SELECT seq FROM menus WHERE id=?", (menu_id,))
    return int(r["seq"]) if r and r.get("seq") is not None else None


def _trades(it: dict) -> list[int]:
    """A defect's portfolios, oldest first (its sightings are kept newest first)."""
    out: list[int] = []
    for s in reversed((it.get("detail") or {}).get("seen") or []):
        t = s.get("trade_id") if isinstance(s, dict) else None
        if isinstance(t, int) and t not in out:
            out.append(t)
    return out


def source_label(it: dict) -> str:
    d = it.get("detail") or {}
    if it.get("kind") == "finding":
        return WORDS_UI["source_finding"].format(n=d.get("n") or "?", day=_day(d.get("review_ended_at")
                                                                                or it.get("opened_at")))
    trades, times = _trades(it), int(it.get("times") or 1)
    if not trades:
        return WORDS_UI["source_defect_none"].format(times=times, s="" if times == 1 else "s")
    if len(trades) == 1:
        return WORDS_UI["source_defect_one"].format(trades=trades[0]) + (
            WORDS_UI["source_times"].format(times=times) if times > 1 else "")
    shown = ", ".join(f"#{t}" for t in trades[-5:])
    return WORDS_UI["source_defect_many"].format(trades=("… " if len(trades) > 5 else "") + shown, times=times)


def label_of(it: dict) -> str:
    if it.get("kind") == "finding":
        sev = f"[{it['severity']}] " if it.get("severity") else ""
        return f"{sev}“{it.get('title') or it.get('text') or '?'}”"
    d = it.get("detail") or {}
    title = d.get("title") or d.get("item") or d.get("key") or it.get("title") or "?"
    matched = d.get("matched_as") or ""
    return WORDS_UI["label_defect"].format(
        title=title, matched=WORDS_UI["matched"].format(matched=f"“{matched}”") if matched else
        (f" — {d['reason']}" if d.get("reason") else ""))


def accept_option(it: dict) -> str:
    title = str(it.get("title") or it.get("text") or "")
    if len(title) > ACCEPT_TITLE_MAX:
        title = title[:ACCEPT_TITLE_MAX - 1].rstrip() + "…"
    return ACCEPT.format(seq=int(it["seq"]), title=title)


def _changed(sql: str, args: tuple | list = ()) -> bool:
    """One conditional UPDATE; True when it changed a row (codex_runner.claim's way, without its import)."""
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(sql, tuple(args))
        conn.commit()
        return cur.rowcount > 0


def _next_seq(bid: str) -> int:
    r = db.q1("SELECT COALESCE(MAX(seq), 0) + 1 n FROM label_issues WHERE business_id=?", (bid,))
    return int(r["n"]) if r else 1



def open_item(b: dict, *, kind: str, source: str, ident: str, ref: str = "", severity: str = "", title: str = "",
              text: str = "", detail: dict | None = None, at: float | None = None,
              basis_fp: str | None = None, basis: dict | None = None) -> dict | None:
    """Open an item (idempotent: an item of the same kind and ident is returned as it is, None never raised for it) — the next number of the business, under the write lock with UNIQUE as the backstop."""
    if kind not in KINDS or source not in SOURCES:
        raise ValueError(f"kind {kind!r} / source {source!r}")
    now = time.time()
    at = float(at or now)
    bid = b["id"]
    d = {**(detail or {}), "noticed_at": now, **({"basis": basis} if isinstance(basis, dict) else {})}
    if not isinstance(basis, dict) and "known_scripts" not in d:
        try:
            snap = _known_at(b, at)
            d["known_scripts"] = (snap if snap is not None else
                                  [] if at >= now else (_known_at(b, now) or []))
        except Exception:
            pass
    with db._write_lock:
        if db.q1("SELECT 1 FROM label_issues WHERE business_id=? AND kind=? AND ident=?", (bid, kind, ident)):
            return None
        seq = _next_seq(bid)
        try:
            iid = db.insert("label_issues", {
                "business_id": bid, "seq": seq, "kind": kind, "source": source, "ident": ident, "ref": ref,
                "severity": severity if severity in SEVERITIES else "", "title": _safe(title, TITLE_MAX),
                "text": _safe(text, TEXT_MAX), "detail": db.jdump(d), "status": "open", "answer": "{}",
                "basis_fp": basis_fp, "times": 1, "opened_at": at, "updated_at": now, "last_seen_at": at})
        except sqlite3.IntegrityError:
            return None
    events.state(bid, "data")
    return by_id(iid)


def record_defect(b: dict, entry: dict, *, trade_id: int | None = None, menu_id: str | None = None,
                  run_id: str | None = None, stated: str | None = None, at: float | None = None,
                  notify: bool = True) -> dict | None:
    how = stated or classify(entry)
    if not how or not isinstance(entry, dict):
        return None
    now = time.time()
    at = float(at or now)
    bid = b["id"]
    key = _safe(entry.get("key"), FIELD_MAX)
    fields = {"key": key, "item": _safe(entry.get("item"), FIELD_MAX), "title": _safe(entry.get("title"), FIELD_MAX),
              "matched_as": _safe(entry.get("matched_as"), FIELD_MAX), "reason": _safe(entry.get("reason"), FIELD_MAX)}
    if fields["item"] and key:
        try:
            from . import line_view
            where = line_view.position_of(b, "current_menu", key, fields["item"]) if line_view.grouped(b) else ""
        except Exception:
            where = ""
        if where:
            fields["in_line"] = _safe(where, FIELD_MAX)
    ident = ident_of(entry)
    sight = {"trade_id": trade_id, "menu_id": menu_id, "menu_seq": _menu_seq(menu_id), "key": key, "at": at,
             "run_id": run_id}
    with db._write_lock:
        row = _row(db.q1("SELECT * FROM label_issues WHERE business_id=? AND kind='defect' AND ident=?", (bid, ident)))
        if row is None:
            bas, fp = _basis_now(b)
            it = open_item(b, kind="defect", source="checkout", ident=ident,
                           ref=f"trade:{trade_id}" if trade_id is not None else "",
                           title=fields["title"] or fields["item"] or key, text=fields["reason"],
                           detail={**fields, "stated": how, "seen": [sight]}, at=at, basis_fp=fp, basis=bas)
            if it is not None:
                state = "new"
                row = it
            else:
                row = _row(db.q1("SELECT * FROM label_issues WHERE business_id=? AND kind='defect' AND ident=?",
                                 (bid, ident)))
                state = None
        else:
            state = None
        if state is None:
            d = dict(row["detail"])
            seen = [s for s in d.get("seen") or [] if isinstance(s, dict)]
            if trade_id is not None and any(s.get("trade_id") == trade_id for s in seen):
                return _result(row, "again" if row["status"] == "open" else "dismissed"
                               if _member_closed(row) else "again")
            d.update({k: v for k, v in fields.items() if v}, seen=[sight, *seen][:SEEN_KEPT])
            upd: dict[str, Any] = {"times": int(row["times"] or 1) + 1, "updated_at": now,
                                   "last_seen_at": max(float(row.get("last_seen_at") or 0), at)}
            if row["status"] == "open":
                state = "again"
            elif _member_closed(row):
                state = "dismissed"
            else:
                state = "reopened"
                d.update(reopened_from=row["status"], noticed_at=now)
                bas, fp = _basis_now(b)
                _keep_basis(d, bas)
                upd.update(status="open", reopened_at=now, closed_at=None, closed_by="", closed_via="", told_at=None,
                           basis_fp=fp)
            upd["detail"] = db.jdump(d)
            db.update("label_issues", "id", row["id"], upd)
            row = by_id(row["id"])
    if state in ("new", "reopened"):
        events.emit("supervisor", f"data defect #{row['seq']} {'opened' if state == 'new' else 'open again'}: "
                                  f"{label_of(row)} — {source_label(row)}", business_id=bid, run_id=run_id)
        if notify:
            _tell_defect(b, row, state, trade_id)
    events.state(bid, "data")
    return _result(row, state)


def _member_closed(it: dict) -> bool:
    return it.get("status") in CLOSED and caller.is_member(it.get("closed_by"))


def _result(it: dict, state: str) -> dict:
    d = it.get("detail") or {}
    return {"id": it["id"], "seq": int(it["seq"]), "state": state, "times": int(it.get("times") or 1),
            "status": it["status"], "label": label_of(it), "item": d.get("item") or ""}


def _tell_defect(b: dict, it: dict, state: str, trade_id: int | None) -> None:
    d = it.get("detail") or {}
    title = d.get("title") or d.get("item") or d.get("key") or "?"
    trade = trade_id if trade_id is not None else "?"
    if state == "new":
        text = WORDS["defect_opened"].format(name=b["name"], title=title, trade=trade, seq=it["seq"],
                                             matched=f" ({d['matched_as']})" if d.get("matched_as") else "")
    else:
        was = WORDS_UI["status"].get(d.get("reopened_from") or "", "closed").lower()
        text = WORDS["defect_reopened"].format(name=b["name"], title=title, seq=it["seq"], trade=trade, was=was)
    db.notify(b["id"], "warn", text)


def tell_defects(b: dict, found: list[dict], trade_id: int | None) -> None:
    new = sorted({int(d["seq"]) for d in found if d and d.get("state") == "new"})
    again = sorted({int(d["seq"]) for d in found if d and d.get("state") == "reopened"} - set(new))
    if not new and not again:
        return
    if len(new) + len(again) == 1:
        d = next(x for x in found if x and x.get("state") in ("new", "reopened"))
        it = by_id(d["id"])
        if it:
            _tell_defect(b, it, d["state"], trade_id)
        return
    k = len(new) + len(again)
    parts = [x for x in (WORDS["defects_new"].format(s="" if len(new) == 1 else "s", ids=_ids(new)) if new else "",
                         WORDS["defects_reopened"].format(s="" if len(again) == 1 else "s", ids=_ids(again),
                                                          them="it" if len(again) == 1 else "them") if again else "")
             if x]
    db.notify(b["id"], "warn", WORDS["defects_opened"].format(
        name=b["name"], what=_plural(k, "listing"), trade=trade_id if trade_id is not None else "?",
        ids="; ".join(parts)))


def propose_reply(found: list[dict]) -> dict:
    live = [d for d in found if d and d.get("state") != "dismissed"]
    if not live:
        return {}
    seqs = sorted({d["seq"] for d in live})
    n = len(seqs)
    warns = [ROBOT_WORDS["propose"].format(ids=_ids(seqs, 20), s="" if n == 1 else "s", it="it" if n == 1 else "them",
                                           they="it" if n == 1 else "they", are="is" if n == 1 else "are")]
    for d in live:
        if not str(d.get("item") or "").strip():
            warns.append(ROBOT_WORDS["propose_item"].format(key=d.get("key") or "?", seq=d["seq"]))
    return {"defects": [{k: d[k] for k in ("seq", "label", "state", "times")} for d in live], "warnings": warns}



_BACKFILL = {"started": False}
_backfill_lock = threading.Lock()


def backfill_defects(now: float | None = None) -> dict:
    now = now or time.time()
    with _backfill_lock:
        st = db.get_setting(BACKFILL_SETTING, {}) or {}
        if st.get("defects_at"):
            return {}
        rows = db.q("SELECT t.id trade_id, t.business_id, t.menu_id, t.created_at, j.value entry FROM trades t, "
                    "json_each(CASE WHEN json_valid(t.excluded) THEN t.excluded ELSE '[]' END) j "
                    "WHERE t.created_at>? AND json_type(j.value)='object' AND json_extract(j.value, '$.why')='robot' "
                    "ORDER BY t.created_at, t.id", (now - BACKFILL_DAYS * DAY,))
        opened: dict[str, list[int]] = {}
        n = 0
        for r in rows:
            e = db.jload(r["entry"], {}) or {}
            if e.get("kind") not in (None, "") or not WRONG_RE.search(str(e.get("reason") or "")):
                continue
            b = db.business(r["business_id"])
            if not b or b.get("status") == "archived":
                continue
            try:
                out = record_defect(b, e, trade_id=int(r["trade_id"]), menu_id=r.get("menu_id"), stated="backfill",
                                    at=float(r["created_at"] or now), notify=False)
            except Exception as ex:
                events.emit("error", f"a left-out row could not be recorded as a data defect: {ex}",
                            business_id=r["business_id"])
                continue
            if out and out["state"] == "new":
                n += 1
                opened.setdefault(b["id"], []).append(out["seq"])
        for bid, seqs in opened.items():
            b = db.business(bid) or {"name": "?"}
            k = len(seqs)
            db.notify(bid, "warn", WORDS["backfill"].format(
                name=b["name"], what=_plural(k, "listing"), days=BACKFILL_DAYS, are="is" if k == 1 else "are",
                ids=("data defect " if k == 1 else "data defects ") + _ids(seqs), them="it" if k == 1 else "them"))
        db.set_setting(BACKFILL_SETTING, {**st, "defects_at": now, "defects": n})
    return {"businesses": len(opened), "defects": n}



def _tags(line: str) -> tuple[str, str, str]:
    sev = area = ""
    rest = line
    for _ in range(3):
        m = _TAG.match(rest)
        if not m:
            break
        w = m.group(1).lower()
        if w in SEVERITY_TAGS and not sev:
            sev = w
        elif w in AREAS and not area:
            area = w
        else:
            break
        rest = rest[m.end():]
    if not sev:
        m = _SEVERITY_ANY.search(line)
        sev = m.group(1).lower() if m else ""
    return sev, area, rest.strip()


def _finding_title(text: str) -> str:
    m = _EVIDENCE.search(text)
    t = text[:m.start()] if m and m.start() > 0 else text
    t = re.sub(r"\*\*|__", "", WAS_RE.sub("", t))
    t = " ".join(t.split()).strip(" —–-.;:,*_")
    return t if len(t) <= TITLE_MAX else t[:TITLE_MAX - 1].rstrip() + "…"


def parse_findings(report: str, trigger: str = "") -> list[dict]:
    """A senior review's findings that matter — [blocking] and [important] (a [minor] one, or one without a severity, is left out): [{n, severity, area, area_by, title, text, was}] in the report's order."""
    m = _FINDINGS.search(report or "")
    if not m:
        return []
    lines = m.group(1).splitlines()
    numbered = any(_ITEM.match(ln) for ln in lines)
    items: list[list] = []
    for ln in lines:
        im = _ITEM.match(ln) if numbered else None
        bm = None if numbered else _BULLET.match(ln)
        if im:
            items.append([int(im.group(1)), im.group(2), []])
        elif bm:
            items.append([len(items) + 1, bm.group(1), []])
        elif items and ln.strip():
            items[-1][2].append(ln.strip())
    nums = [it[0] for it in items]
    if len(set(nums)) != len(nums):
        for i, it in enumerate(items, 1):
            it[0] = i
    out = []
    for n, first, cont in items:
        sev, area, rest = _tags(first)
        if sev not in SEVERITIES:
            continue
        text = " ".join([rest, *cont]).strip()
        wrapped = []
        for ln in cont:
            if _BULLET.match(ln) or _ITEM.match(ln):
                break
            wrapped.append(ln)
        title = _finding_title(" ".join([rest, *wrapped]).strip() or text)
        if area:
            by = "reviewer"
        elif (trigger or "") in LABEL_TRIGGERS:
            area, by = TRACKED_AREA, "trigger"
        else:
            area, by = (TRACKED_AREA if OUTCOME_WORDS.search(f"{title} {text}") else "other"), "words"
        w = WAS_RE.search(text)
        out.append({"n": n, "severity": sev, "area": area, "area_by": by, "title": title, "text": text,
                    "was": int(w.group(1)) if w else None})
    return out


def tracked(report: str, trigger: str = "") -> list[dict]:
    return [f for f in parse_findings(report, trigger)
            if f["area_by"] == "reviewer" and f["area"] == TRACKED_AREA]


def _again_state(cur: dict, ident: str, row: dict) -> str:
    d = cur.get("detail") if isinstance(cur.get("detail"), dict) else {}
    if any(isinstance(a, dict) and a.get("ident") == ident for a in d.get("again") or []):
        return "seen"
    if cur["status"] != "open" and _member_closed(cur):
        return "worse" if float(cur.get("closed_at") or 0) < float(row.get("created_at") or 0) else "kept"
    if cur["status"] == "fixed" and cur.get("closed_by") == "robot" and \
            float(cur.get("closed_at") or 0) >= float(row.get("ended_at") or row.get("created_at") or 0):
        return "after_fix"
    return "again" if cur["status"] == "open" else "reopened"


def _seen_again(b: dict, it: dict, ident: str, rev: str, f: dict, row: dict) -> str:
    now = time.time()
    with db._write_lock:
        cur = by_id(it["id"]) or it
        state = _again_state(cur, ident, row)
        if state in ("seen", "worse", "kept"):
            return state
        d = dict(cur.get("detail") or {})
        again = [a for a in d.get("again") or [] if isinstance(a, dict)]
        d["again"] = [{"ident": ident, "review": rev, "n": f["n"], "at": now,
                       "severity": f.get("severity") if f.get("severity") in SEVERITIES else "",
                       "title": _safe(f.get("title"), TITLE_MAX), "text": _safe(f.get("text"), TEXT_MAX),
                       **({"before_fix": True} if state == "after_fix" else {})},
                      *again][:SEEN_KEPT]
        upd: dict[str, Any] = {"times": int(cur.get("times") or 1) + 1, "updated_at": now, "last_seen_at": now}
        if state == "reopened":
            d.update(reopened_from=cur["status"], reopened_by=ident, noticed_at=now,
                     reopened_close={**{k: cur.get(k) for k in ("status", "closed_at", "closed_by", "closed_via",
                                                                 "reopened_at", "basis_fp")},
                                     "basis": d.get("basis"), "answer": cur.get("answer") or {}})
            bas, fp = _basis_now(b)
            _keep_basis(d, bas)
            upd.update(status="open", reopened_at=now, closed_at=None, closed_by="", closed_via="", told_at=None,
                       basis_fp=fp)
        upd["detail"] = db.jdump(d)
        db.update("label_issues", "id", cur["id"], upd)
    events.state(cur["business_id"], "data")
    return state


def open_findings(row: dict, *, at: float | None = None, notify: bool = True, basis: bool = True) -> dict:
    out: dict[str, list[int]] = {"opened": [], "reopened": [], "again": [], "kept": []}
    worse: list[int] = []
    before_fix: list[int] = []
    if not row or row.get("status") != "done":
        return out
    b = db.business(row.get("business_id") or "")
    if not b or b.get("status") == "archived":
        return out
    found = tracked(row.get("report") or "", row.get("trigger") or "")
    if not found:
        return out
    rev = row["id"]
    ended = float(row.get("ended_at") or row.get("created_at") or time.time())
    bas, fp = _basis_now(b) if basis else (None, None)
    for f in found:
        ident = f"{rev}#{f['n']}"
        if db.q1("SELECT 1 FROM label_issues WHERE business_id=? AND kind='finding' AND ident=?", (b["id"], ident)):
            continue
        prev = get(b["id"], f["was"]) if f.get("was") else None
        if prev and prev["kind"] == "finding" and prev["ident"] != ident:
            state = _seen_again(b, prev, ident, rev, f, row)
            if state in ("kept", "worse"):
                out["kept"].append(int(prev["seq"]))
            elif state == "after_fix":
                before_fix.append(int(prev["seq"]))
            elif state in out:
                out[state].append(int(prev["seq"]))
            if state != "worse":
                continue
            worse.append(int(prev["seq"]))
        it = open_item(b, kind="finding", source="senior", ident=ident, ref=ident, severity=f["severity"],
                       title=f["title"], text=f["text"], at=at, basis_fp=fp, basis=bas,
                       detail={"review": rev, "n": f["n"], "trigger": row.get("trigger") or "",
                               "review_ended_at": ended, "area_by": f["area_by"],
                               **({"was": f["was"]} if f.get("was") else {})})
        if it is not None:
            out["opened"].append(int(it["seq"]))
    opened, reopened = out["opened"], out["reopened"]
    kept = worse
    if opened:
        events.emit("supervisor", WORDS["ev_findings"].format(review=rev, what=_plural(len(opened), "finding"),
                                                              ids=_ids(opened)), business_id=b["id"])
    if reopened:
        events.emit("supervisor", WORDS["ev_findings_again"].format(review=rev, ids=_ids(reopened)),
                    business_id=b["id"])
    if before_fix:
        events.emit("supervisor", WORDS["ev_findings_before_fix"].format(
            review=rev, ids=_ids(before_fix), them="it" if len(before_fix) == 1 else "them"), business_id=b["id"])
    if notify and (opened or reopened):
        k = len(opened or reopened)
        one = {"them": "it" if k == 1 else "them", "it": "it" if k == 1 else "they",
               "stand": "stands" if k == 1 else "stand", "name": b["name"], "day": _day(ended)}
        if opened:
            text = WORDS["findings_opened"].format(
                what="a finding" if k == 1 else f"{k} findings", ids=_ids(opened),
                again=(WORDS["findings_again"].format(ids=_ids(reopened)) if reopened else "")
                + (WORDS["findings_kept"].format(ids=_ids(kept), it="it" if len(kept) == 1 else "they")
                   if kept else ""), **one)
        else:
            text = WORDS["findings_reopened"].format(what="a finding" if k == 1 else f"{k} findings",
                                                     ids=_ids(reopened), **one)
        db.notify(b["id"], "warn", text)
    return out


def review_items(bid: str, rev: str) -> list[dict]:
    head = f"{rev}#"
    out = []
    for it in sorted(open_items(bid), key=lambda x: int(x["seq"])):
        if it["kind"] != "finding":
            continue
        again = (it.get("detail") or {}).get("again") or []
        if str(it.get("ident") or "").startswith(head) or any(
                isinstance(a, dict) and str(a.get("ident") or "").startswith(head) for a in again):
            out.append(it)
    return out


def _again_of(it: dict, rev: str | None = None) -> dict | None:
    again = [a for a in (it.get("detail") or {}).get("again") or [] if isinstance(a, dict)]
    if rev is not None:
        again = [a for a in again if str(a.get("ident") or "").startswith(f"{rev}#")]
    return again[0] if again else None


def review_block(bid: str, rev: str) -> str:
    items = review_items(bid, rev)
    if not items:
        return ""
    k = len(items)
    out = [ROBOT_WORDS["review_head"].format(what=_plural(k, "finding"), ids=_ids([int(i["seq"]) for i in items]),
                                             each="it" if k == 1 else "each")]
    for it in items[:SHOWN_MAX]:
        d = it.get("detail") or {}
        ans = _answer_words(it.get("answer") or {}) or "none"
        tail = ""
        if not str(it.get("ident") or "").startswith(f"{rev}#"):
            a = _again_of(it, rev) or {}
            tail = (ROBOT_WORDS["review_row_again_as"].format(
                n=a.get("n") or "?", severity=f"[{a['severity']}] " if a.get("severity") else "", title=a["title"],
                answer=ans) if a.get("title") else ROBOT_WORDS["review_row_again"].format(answer=ans))
        out.append(ROBOT_WORDS["review_row"].format(seq=it["seq"], label=label_of(it), n=d.get("n") or "?",
                                                    again=tail))
    return "\n".join(out)


def lists_findings(row: dict) -> bool:
    if not row or row.get("status") != "done":
        return False
    b = db.business(row.get("business_id") or "")
    if not b or b.get("status") == "archived":
        return False
    rev = row["id"]
    if review_items(b["id"], rev):
        return True
    for f in tracked(row.get("report") or "", row.get("trigger") or ""):
        ident = f"{rev}#{f['n']}"
        if db.q1("SELECT 1 FROM label_issues WHERE business_id=? AND kind='finding' AND ident=?", (b["id"], ident)):
            continue
        prev = get(b["id"], f["was"]) if f.get("was") else None
        if prev and prev["kind"] == "finding" and prev["ident"] != ident and \
                _again_state(prev, ident, row) in ("seen", "kept", "after_fix"):
            continue
        return True
    return False


def _drop_sightings(d: dict, head: str) -> int:
    again = [a for a in d.get("again") or [] if isinstance(a, dict)]
    keep = [a for a in again if not str(a.get("ident") or "").startswith(head)]
    d["again"] = keep
    return len(again) - len(keep)


def void_review(rev: str) -> dict:
    out: dict[str, list[int]] = {"void": [], "restored": []}
    if not rev:
        return out
    now = time.time()
    head = f"{rev}#"
    rows = [_row(r) for r in db.q(
        "SELECT * FROM label_issues WHERE kind='finding' AND status='open' AND (substr(ident, 1, ?)=? OR "
        "substr(COALESCE(CASE WHEN json_valid(detail) THEN json_extract(detail, '$.reopened_by') END, ''), 1, ?)=?) "
        "ORDER BY seq", (len(head), head, len(head), head))]
    rv = db.q1("SELECT business_id FROM senior_reviews WHERE id=?", (rev,))
    bid = rv["business_id"] if rv else None
    for it in rows:
        bid = it["business_id"]
        d = dict(it.get("detail") or {})
        was = d.get("reopened_close") if not str(it["ident"]).startswith(head) else None
        if isinstance(was, dict) and was.get("status") in CLOSED:
            d = {k: v for k, v in d.items() if k not in ("reopened_by", "reopened_close", "reopened_from")}
            gone = _drop_sightings(d, head)
            _keep_basis(d, was.get("basis"))
            ans = db.jdump(was["answer"]) if isinstance(was.get("answer"), dict) else None
            if _changed("UPDATE label_issues SET status=?, closed_at=?, closed_by=?, closed_via=?, reopened_at=?, "
                        "basis_fp=?, detail=?, answer=COALESCE(?, answer), times=MAX(1, times-?), updated_at=? "
                        "WHERE id=? AND status='open'",
                        (was["status"], was.get("closed_at") or now, was.get("closed_by") or "",
                         was.get("closed_via") or "", was.get("reopened_at"), was.get("basis_fp"), db.jdump(d), ans,
                         gone, now, it["id"])):
                out["restored"].append(int(it["seq"]))
                if it.get("question_id") and _changed(
                        "UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                        (now, it["question_id"])):
                    events.emit("supervisor", WORDS["ev_restored_question"].format(
                        seq=it["seq"], review=rev, tid=it["question_id"]), business_id=bid)
                    events.state(bid, "tasks")
            continue
        if _changed("UPDATE label_issues SET status='void', closed_at=?, closed_by='', closed_via=?, updated_at=? "
                    "WHERE id=? AND status='open'", (now, f"blind:{rev}", now, it["id"])):
            out["void"].append(int(it["seq"]))
            if it.get("question_id"):
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (now, it["question_id"]))
                events.state(bid, "tasks")
    done = {int(s) for s in out["restored"]} | {int(s) for s in out["void"]}
    for it in ([_row(r) for r in db.q(
            "SELECT * FROM label_issues WHERE business_id=? AND kind='finding' AND EXISTS (SELECT 1 FROM json_each("
            "CASE WHEN json_valid(detail) THEN detail ELSE '{}' END, '$.again') j WHERE json_type(j.value)='object' "
            "AND substr(COALESCE(json_extract(j.value, '$.ident'), ''), 1, ?)=?) ORDER BY seq",
            (bid, len(head), head))] if bid else []):
        if int(it["seq"]) in done:
            continue
        d = dict(it.get("detail") or {})
        gone = _drop_sightings(d, head)
        if gone:
            db.x("UPDATE label_issues SET detail=?, times=MAX(1, times-?), updated_at=? WHERE id=?",
                 (db.jdump(d), gone, now, it["id"]))
    if bid and out["void"]:
        events.emit("supervisor", WORDS["ev_void"].format(review=rev, what=_plural(len(out["void"]), "finding"),
                                                          ids=_ids(out["void"])), business_id=bid)
    if bid and out["restored"]:
        events.emit("supervisor", WORDS["ev_restored"].format(review=rev, ids=_ids(out["restored"]),
                                                              them="it" if len(out["restored"]) == 1 else "them"),
                    business_id=bid)
    if bid:
        events.state(bid, "data")
    return out


def option_refusal(options: Any) -> str | None:
    if isinstance(options, list) and any(_LOOKS_ACCEPT.match(" ".join(str(o or "").split())) for o in options):
        return ROBOT_WORDS["accept_option"]
    return None


def reviewer_rule(bid: str) -> str:
    r = db.q1("SELECT 1 FROM label_issues WHERE business_id=? AND (status='open' OR closed_at>?) LIMIT 1",
              (bid, time.time() - 30 * DAY))
    return ROBOT_WORDS["review_rule"] if r else ""


def backfill_findings(now: float | None = None) -> dict:
    now = now or time.time()
    with _backfill_lock:
        st = db.get_setting(BACKFILL_SETTING, {}) or {}
        if st.get("findings_at"):
            return {}
        rows = db.q("SELECT * FROM senior_reviews WHERE status='done' AND COALESCE(ended_at, created_at)>? "
                    "ORDER BY COALESCE(ended_at, created_at), id", (now - BACKFILL_DAYS * DAY,))
        opened: dict[str, list[int]] = {}
        n = 0
        for r in rows:
            b = db.business(r["business_id"])
            if not b or b.get("status") == "archived":
                continue
            meta = db.jload(r.get("meta"), {}) or {}
            handed = bool(r.get("handed_at")) or bool(meta.get("hand")) or (r.get("trigger") or "") in (
                "pre_fit", *LABEL_TRIGGERS) or (b.get("meta") or {}).get("senior_review_handoff") == r["id"]
            if not handed:
                continue
            try:
                got = open_findings(r, at=float(r.get("ended_at") or r.get("created_at") or now), notify=False,
                                    basis=False)
            except Exception as ex:
                events.emit("error", f"a senior review's findings could not be opened: {ex}", business_id=b["id"])
                continue
            if got["opened"]:
                n += len(got["opened"])
                opened.setdefault(b["id"], []).extend(got["opened"])
        for bid, seqs in opened.items():
            b = db.business(bid) or {"name": "?"}
            k = len(seqs)
            db.notify(bid, "warn", WORDS["findings_backfill"].format(
                name=b["name"], what=_plural(k, "finding"), days=BACKFILL_DAYS, are="is" if k == 1 else "are",
                ids=_ids(seqs)))
        db.set_setting(BACKFILL_SETTING, {**st, "findings_at": now, "findings": n})
    return {"businesses": len(opened), "findings": n}


def _backfill_quietly() -> None:
    for what, fn in (("data defects", backfill_defects), ("senior findings", backfill_findings)):
        try:
            fn()
        except Exception as e:
            events.emit("error", f"the backfill of {what} failed: {type(e).__name__}: {e}")


def tick() -> None:
    if _BACKFILL["started"] or os.environ.get("HCB_LABEL_ISSUES_BACKFILL", "on") == "off":
        return
    _BACKFILL["started"] = True
    st = db.get_setting(BACKFILL_SETTING, {}) or {}
    if st.get("defects_at") and st.get("findings_at"):
        return
    threading.Thread(target=_backfill_quietly, daemon=True, name="label-issues-backfill").start()



def strict(ctx: dict | None, run: dict | None = None) -> bool:
    if (ctx or {}).get("script"):
        return False
    if run is None and ctx and ctx.get("run_id"):
        run = db.q1("SELECT kind FROM runs WHERE id=?", (ctx["run_id"],))
    return (run or {}).get("kind") != "scheduler"


def for_report(b: dict, ctx: dict | None = None) -> dict:
    bid = b["id"]
    run = None
    if ctx and ctx.get("run_id"):
        run = db.q1("SELECT kind, started_at, created_at FROM runs WHERE id=?", (ctx["run_id"],))
    since = float((run or {}).get("started_at") or (run or {}).get("created_at") or time.time())
    known = {int(r["seq"]): r["status"] for r in db.q("SELECT seq, status FROM label_issues WHERE business_id=?",
                                                       (bid,))}
    items = open_items(bid)
    return {"open": items, "known": known, "since": since, "strict": strict(ctx, run or {}),
            "basis_now": _current_basis(b) if items else None, "folder": b.get("folder")}


def _norm_ctx(issues: Any) -> dict | None:
    if issues is None:
        return None
    if isinstance(issues, list):
        return {"open": issues, "known": {int(i["seq"]): i["status"] for i in issues}, "since": time.time(),
                "strict": True, "basis_now": None, "folder": None}
    return issues


_TOKEN = re.compile(r"[^\s()\[\],;]+")
LABELS_FILE = "research/LABELS.md"
NEVER_FILES = ("AGENTS.md", "CLAUDE.md", "CONNECT_AGENT.md", "business_description.md", "research/HANDOFF.md",
               "research/APPLICABILITY.md", "research/OUTCOME_AUDIT.md", "research/SCHEME.md",
               "research/INSTRUMENT.md", "research/COST_STRUCTURE.md", "research/RISK.md",
               "POSITIONS.md", "SCHEDULE.md", "FIT_ATTEMPTS.md", "HYPERC_ANSWERS.md",
               "research/hyperc-answers-archive.md", "research/SENIOR_REVIEW.md", "research/SENIOR_REVIEW_RESPONSE.md",
               "research/SENIOR_FIX.md", "research/INVESTIGATION.md", "research/INVESTIGATIONS.md",
               "research/P34_DESCRIPTION.md", "decision_line_item.md")
NEVER_DIRS = ("data", "skills", "menu_runs", "ledger", "memory", "research/reviews")


def _where_file(folder: pathlib.Path, w: Any) -> pathlib.Path | None:
    if not isinstance(w, str) or "://" in w:
        return None
    m = _TOKEN.match(w.strip())
    if not m:
        return None
    tok = re.sub(r"#.*$", "", m.group(0))
    tok = re.sub(r":\d+(?:[-:]\d+)*$", "", tok)
    if not tok:
        return None
    try:
        root = folder.resolve()
        p = pathlib.Path(tok)
        rp = (p if p.is_absolute() else root / p).resolve()
        rp.relative_to(root)
        return rp if rp.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _never(rel: str) -> bool:
    """A folder-relative path that is never evidence of a fix (NEVER_FILES, under NEVER_DIRS, a hidden part)."""
    return (rel in NEVER_FILES or any(rel == d or rel.startswith(d + "/") for d in NEVER_DIRS)
            or any(x.startswith(".") for x in rel.split("/")))


PROSE_SUFFIXES = ("", ".md")


def _prose(rel: str) -> bool:
    return pathlib.PurePosixPath(rel).suffix.lower() in PROSE_SUFFIXES


def evidence_files(folder: Any, where: Any, kind: str, known: Any = ()) -> list[pathlib.Path]:
    if not folder or not isinstance(where, list):
        return []
    root = pathlib.Path(folder).resolve()
    lb = _lb()
    known = {str(k) for k in known or ()}
    out: list[pathlib.Path] = []
    for w in where[:WHERE_MAX]:
        if not isinstance(w, str):
            continue
        p = _where_file(root, w)
        rel = p.relative_to(root).as_posix() if p is not None else ""
        if rel == LABELS_FILE and kind == "finding":
            out.append(p)
        if lb is not None:
            try:
                rels = lb.where_scripts(str(root), [w]) or []
            except Exception:
                rels = []
            out += [root / r for r in rels if not _never(r) and (not _prose(r) or r in known)
                    and lb.is_labelling_file(str(root), r)]
        elif p is not None and rel != LABELS_FILE and not _never(rel) and (not _prose(rel) or rel in known):
            out.append(p)
    return out


def _touched(folder: str | pathlib.Path | None, where: Any, since: float, kind: str, known: Any = ()) -> bool:
    """A file of the answer's `where` that can show a fix (`evidence_files`, `known`: its prose rules files) was modified after `since` (a stat each)."""
    for p in evidence_files(folder, where, kind, known):
        try:
            if p.stat().st_mtime > since:
                return True
        except OSError:
            continue
    return False


def _labelling_changed(old: Any, new: Any, *, labels_md: bool) -> bool:
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    osc = old.get("scripts") if isinstance(old.get("scripts"), dict) else {}
    nsc = new.get("scripts") if isinstance(new.get("scripts"), dict) else {}
    if any(osc[k] != nsc[k] and nsc[k] != "missing" for k in set(osc) & set(nsc)):
        return True
    return bool(labels_md and old.get("labels_md") and new.get("labels_md")
                and old["labels_md"] != new["labels_md"])


def _evidence(it: dict, e: dict, ctx: dict, folder: Any, p: str) -> list[str]:
    errs: list[str] = []
    if not folder:
        return errs
    seq = int(it["seq"])
    if it["kind"] == "defect" and e.get("status") == "corrected":
        from . import p34
        seen = float(it.get("last_seen_at") or it.get("opened_at") or 0)
        menus = p34.table_path(folder, "menus")
        try:
            mt = menus.stat().st_mtime if menus else None
        except OSError:
            mt = None
        if mt is None or mt <= seen:
            errs.append(ROBOT_WORDS["history"].format(p=p, seq=seq, at=_utc(seen)))
    kept = (it.get("detail") or {}).get("basis")
    changed = _labelling_changed(kept, ctx.get("basis_now"), labels_md=it["kind"] == "finding")
    since = max(float(it.get("opened_at") or 0), float(it.get("reopened_at") or 0))
    if not changed and not _touched(folder, e.get("where"), since, it["kind"], _known(it, ctx, since)):
        errs.append(ROBOT_WORDS["nothing"].format(p=p, seq=seq))
    return errs


def _scripts_of(bas: Any) -> set[str]:
    sc = bas.get("scripts") if isinstance(bas, dict) else None
    return {str(k) for k in sc} if isinstance(sc, dict) else set()


def _named_by(b: dict | None, doc: Any) -> set[str]:
    lb = _lb()
    if lb is None or not b or not isinstance(doc, dict):
        return set()
    ws = [w for m in doc.get("methods") or [] if isinstance(m, dict)
          for w in (m.get("where") if isinstance(m.get("where"), list) else []) if isinstance(w, str)]
    try:
        return set(lb.where_scripts(b.get("folder"), ws) or [])
    except Exception:
        return set()


def _known_at(b: dict, at: float) -> list[str] | None:
    r = db.q1("SELECT doc FROM label_reports WHERE business_id=? AND at<=? ORDER BY at DESC, id DESC LIMIT 1",
              (b["id"], float(at)))
    return sorted(_named_by(b, db.jload(r["doc"], {}) or {})) if r else None


def _known(it: dict, ctx: dict, since: float) -> set[str]:
    d = it.get("detail") or {}
    kept = d.get("basis")
    if isinstance(kept, dict):
        return _scripts_of(kept)
    if isinstance(d.get("known_scripts"), list):
        return {str(x) for x in d["known_scripts"]}
    if _lb() is None or not it.get("business_id"):
        return set()
    r = db.q1("SELECT id, doc FROM label_reports WHERE business_id=? AND at<=? ORDER BY at DESC, id DESC LIMIT 1",
              (it["business_id"], float(since)))
    if not r:
        return set()
    cache = ctx.setdefault("known_by_report", {})
    if r["id"] not in cache:
        cache[r["id"]] = _named_by(db.business(it["business_id"]), db.jload(r["doc"], {}) or {})
    return set(cache[r["id"]])


def _text_field(e: dict, k: str, n: int, p: str, errs: list[str]) -> str:
    v = e.get(k)
    if v is None:
        return ""
    if not isinstance(v, str):
        errs.append(f"{p}.{k}: text")
        return ""
    if len(v.strip()) > n:
        errs.append(f"{p}.{k}: at most {n} characters ({len(v.strip())})")
    return v.strip()


def validate_answers(raw: Any, issues: Any = None, *, folder: Any = None) -> tuple[list[str], list[str]]:
    """(errors, warnings) of a labels report's `issues` — every error at once."""
    errs: list[str] = []
    warns: list[str] = []
    ctx = _norm_ctx(issues)
    folder = folder if folder is not None else (ctx or {}).get("folder")
    entries: list = []
    if raw is not None:
        if not isinstance(raw, list):
            errs.append("issues: a list of answers [{ids, status, …}] — one per group of open items (`hcb labels "
                        "schema` → open)")
        elif len(raw) > ENTRIES_MAX:
            errs.append(f"issues: at most {ENTRIES_MAX} answers — one answer may name several ids")
        else:
            entries = raw
    open_by = {int(it["seq"]): it for it in (ctx or {}).get("open") or []}
    known = (ctx or {}).get("known") or {}
    answered: dict[int, int] = {}
    for i, e in enumerate(entries):
        p = f"issues[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{p}: an object {{ids, status, how, where, rows, why, plan}}")
            continue
        for k in sorted(set(e) - set(ANSWER_FIELDS)):
            errs.append(f"{p}.{k}: unknown field (allowed: {', '.join(ANSWER_FIELDS)})")
        ids = e.get("ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(x, int) and not isinstance(x, bool) and x > 0
                                                           for x in ids):
            errs.append(f"{p}.ids: the items' numbers, e.g. [3, 4] (`hcb labels schema` → open)")
            ids = []
        elif len(ids) > IDS_MAX:
            errs.append(f"{p}.ids: at most {IDS_MAX} in one answer")
            ids = ids[:IDS_MAX]
        status = e.get("status") if isinstance(e.get("status"), str) else None
        if status not in ALL_ANSWERS:
            errs.append(f"{p}.status: corrected | not_a_defect | pending (a data defect) — fixed | disputed | pending "
                        "(a senior finding)")
        how = _text_field(e, "how", HOW_MAX, p, errs)
        why = _text_field(e, "why", WHY_MAX, p, errs)
        plan = _text_field(e, "plan", PLAN_MAX, p, errs)
        where = e.get("where")
        where_ok = isinstance(where, list) and bool(where) and all(isinstance(w, str) and w.strip() for w in where)
        if where is not None and not where_ok:
            errs.append(f"{p}.where: a list of the scripts and files you changed")
        elif where_ok and (len(where) > WHERE_MAX or any(len(w) > WHERE_ITEM_MAX for w in where)):
            errs.append(f"{p}.where: at most {WHERE_MAX} entries of {WHERE_ITEM_MAX} characters")
        rows = e.get("rows")
        rows_ok = isinstance(rows, int) and not isinstance(rows, bool) and rows >= 0
        if rows is not None and not rows_ok:
            errs.append(f"{p}.rows: a whole number ≥ 0 (the history rows the correction changed)")
        have = {"how": bool(how), "why": bool(why), "plan": bool(plan), "where": where_ok, "rows": rows_ok}
        if status in NEEDS:
            missing = [k for k in NEEDS[status] if not have[k]]
            if missing:
                errs.append(f"{p}: {status} needs " + ", ".join(missing))
        if ctx is None:
            continue
        if not ctx.get("strict", True):
            for seq in ids:
                if seq not in answered:
                    answered[seq] = i
                    warns.append(ROBOT_WORDS["script_answer"].format(seq=seq))
            continue
        for seq in ids:
            if seq in answered:
                errs.append(f"{p}.ids: #{seq} is answered twice (also issues[{answered[seq]}])")
                continue
            answered[seq] = i
            it = open_by.get(seq)
            if it is None:
                if seq in known:
                    warns.append(ROBOT_WORDS["closed"].format(p=p, seq=seq, status=WORDS_UI["status"].get(
                        known[seq], known[seq]).lower()))
                else:
                    errs.append(f"{p}.ids: #{seq} is not an item of this business (`hcb labels schema` → open)")
                continue
            kind = it["kind"]
            if status in ALL_ANSWERS and status not in ANSWERS[kind]:
                errs.append(f"{p}.status: #{seq} is a {'data defect' if kind == 'defect' else 'senior finding'} — "
                            + " | ".join(ANSWERS[kind]))
            elif status in ("corrected", "fixed") and not [k for k in NEEDS[status] if not have[k]]:
                errs += _evidence(it, e, ctx, folder, p)
            if status == "corrected" and rows_ok and rows == 0:
                warns.append(ROBOT_WORDS["rows0"].format(p=p, seq=seq))
    if ctx is None:
        return errs, warns
    since = float(ctx.get("since") or time.time())
    ranked = sorted(open_by.values(), key=lambda x: (noticed_at(x), int(x["seq"])), reverse=True)
    top = {int(x["seq"]) for x in ranked[:REQUIRED_MAX]}
    older: list[int] = []
    for it in ranked:
        seq = int(it["seq"])
        if seq in answered:
            continue
        if noticed_at(it) >= since:
            warns.append(ROBOT_WORDS["unanswered_warn"].format(seq=seq, why=ROBOT_WORDS["why_during"]))
        elif seq not in top:
            older.append(seq)
        elif not ctx.get("strict", True):
            warns.append(ROBOT_WORDS["unanswered_warn"].format(seq=seq, why=ROBOT_WORDS["why_script"]))
        else:
            errs.append(ROBOT_WORDS["unanswered_" + it["kind"]].format(seq=seq, source=_robot_source(it),
                                                                       label=label_of(it)))
    if older:
        warns.append(ROBOT_WORDS["older"].format(n=len(older), s="" if len(older) == 1 else "s",
                                                 ids=_ids(sorted(older)), max=REQUIRED_MAX))
    return errs, warns


def _robot_source(it: dict) -> str:
    if it.get("kind") == "finding":
        d = it.get("detail") or {}
        return ROBOT_WORDS["source_finding"].format(review=d.get("review") or "?", n=d.get("n") or "?",
                                                    day=_day(d.get("review_ended_at") or it.get("opened_at")))
    return source_label(it)


def _answer(e: dict, rid: int, now: float) -> dict:
    a = {k: e[k] for k in ("status", "how", "where", "rows", "why", "plan") if e.get(k) not in (None, "", [])}
    for k in ("how", "why", "plan"):
        if k in a:
            a[k] = _safe(a[k], HOW_MAX if k == "how" else WHY_MAX)
    if "where" in a:
        a["where"] = [_safe(w, WHERE_ITEM_MAX) for w in a["where"][:WHERE_MAX]]
    return {**a, "report_id": rid, "at": now}


def apply_report(b: dict, rid: int, doc: dict, *, run_id: str | None = None, strict: bool = True) -> dict:
    now = time.time()
    bid = b["id"]
    closed: list[int] = []
    answered: list[int] = []
    asked: list[tuple[int, int]] = []
    withdrawn = False
    for e in ((doc or {}).get("issues") or []) if strict else []:
        if not isinstance(e, dict) or e.get("status") not in ALL_ANSWERS:
            continue
        for seq in e.get("ids") or []:
            if not isinstance(seq, int) or isinstance(seq, bool):
                continue
            it = get(bid, seq)
            if not it or it["status"] != "open" or e["status"] not in ANSWERS[it["kind"]]:
                continue
            ans = _answer(e, rid, now)
            if e["status"] in CLOSING:
                if not _changed("UPDATE label_issues SET status=?, answer=?, closed_at=?, closed_by='robot', "
                                "closed_via=?, updated_at=?, told_at=NULL WHERE id=? AND status='open'",
                                (e["status"], db.jdump(ans), now, f"report:{rid}", now, it["id"])):
                    continue
                closed.append(seq)
                if it.get("question_id") and _changed(
                        "UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                        (now, it["question_id"])):
                    withdrawn = True
                    events.emit("supervisor", WORDS["ev_dispute_withdrawn"].format(
                        seq=seq, rid=rid, tid=it["question_id"]), business_id=bid, run_id=run_id)
            else:
                db.x("UPDATE label_issues SET answer=?, updated_at=? WHERE id=? AND status='open'",
                     (db.jdump(ans), now, it["id"]))
                answered.append(seq)
                if e["status"] == "disputed":
                    try:
                        tid = _ask_member(b, by_id(it["id"]) or it, ans, notify=False)
                    except Exception as ex:
                        events.emit("error", f"the question about finding #{seq} could not be asked: {ex}",
                                    business_id=bid)
                    else:
                        if tid is not None:
                            asked.append((seq, tid))
    if asked:
        _tell_disputes(b, asked)
    if withdrawn:
        events.state(bid, "tasks")
    if closed or answered:
        events.emit("supervisor", "labels report " + "; ".join(
            x for x in (f"closed {_ids(closed)}" if closed else "", f"answered {_ids(answered)}" if answered else "")
            if x), business_id=bid, run_id=run_id)
        events.state(bid, "data")
    return {"closed": closed, "answered": answered, "open": [int(i["seq"]) for i in open_items(bid)]}


def note(applied: dict | None) -> str:
    """The labels report's note's tail: the items the report closed and those still open."""
    if not applied:
        return ""
    out = ""
    if applied.get("closed"):
        out += ROBOT_WORDS["note_closed"].format(ids=_ids(applied["closed"], 20))
    if applied.get("open"):
        out += ROBOT_WORDS["note_open"].format(ids=_ids(applied["open"], 20))
    return out



def _ask_member(b: dict, it: dict, ans: dict, *, notify: bool = True) -> int | None:
    if it.get("question_id"):
        q = db.q1("SELECT status FROM tasks WHERE id=?", (it["question_id"],))
        if q and q["status"] == "open":
            return None
    now = time.time()
    bid = b["id"]
    accept = accept_option(it)
    from . import labels
    labels.register_hooks()
    tid = db.insert("tasks", {"business_id": bid, "list": "question",
                              "title": WORDS["dispute_title"].format(seq=it["seq"]),
                              "body": WORDS["dispute_body"].format(severity=it.get("severity") or "a finding",
                                                                   title=it.get("title") or it.get("text") or "?",
                                                                   why=str(ans.get("why") or "").replace("\n", "\n> "),
                                                                   accept=accept, must=MUST_FIX),
                              "options": db.jdump([accept, MUST_FIX]), "links": db.jdump([]), "owner": "user",
                              "status": "open", "created_by": "supervisor", "category": CATEGORY,
                              "ref": f"{REF}{it['id']}", "holds": "nothing", "created_at": now, "updated_at": now})
    db.x("UPDATE label_issues SET question_id=?, updated_at=? WHERE id=?", (tid, now, it["id"]))
    if notify:
        db.notify(bid, "warn", WORDS["dispute_notify"].format(name=b["name"], seq=it["seq"]), task_id=tid)
    events.emit("supervisor", f"question #{tid}: {WORDS['dispute_title'].format(seq=it['seq'])}", business_id=bid)
    events.state(bid, "tasks")
    return tid


def _tell_disputes(b: dict, asked: list[tuple[int, int]]) -> None:
    if len(asked) == 1:
        seq, tid = asked[0]
        db.notify(b["id"], "warn", WORDS["dispute_notify"].format(name=b["name"], seq=seq), task_id=tid)
        return
    seqs = sorted(s for s, _ in asked)
    db.notify(b["id"], "warn", WORDS["disputes_notify"].format(name=b["name"], n=len(seqs), ids=_ids(seqs)))


def is_question(t: dict) -> bool:
    return str((t or {}).get("ref") or "").startswith(REF)


def _item_of(t: dict) -> dict | None:
    try:
        return by_id(int(str(t.get("ref") or "")[len(REF):]))
    except (TypeError, ValueError):
        return None


def answer_rule(t: dict) -> tuple[str, str]:
    it = _item_of(t)
    what = WORDS["answer_rule_what"].format(seq=it["seq"]) if it else WORDS["answer_rule_any"]
    return "label_issue", WORDS["answer_rule"].format(what=what)


def close(b: dict, it: dict, status: str, who: str, via: str) -> bool:
    if not caller.is_member(who):
        raise PermissionError(WORDS["agent_only"])
    now = time.time()
    with db._write_lock:
        cur = db.q1("SELECT status FROM label_issues WHERE id=?", (it["id"],))
        if not cur or cur["status"] != "open":
            return False
        db.x("UPDATE label_issues SET status=?, closed_at=?, closed_by=?, closed_via=?, updated_at=? WHERE id=? AND "
             "status='open'", (status, now, who, via, now, it["id"]))
    events.emit("user", f"{'data defect' if it['kind'] == 'defect' else 'finding'} #{it['seq']} closed by {who}: "
                        f"{WORDS_UI['status'].get(status, status).lower()}", business_id=b["id"])
    events.state(b["id"], "data")
    return True


def answer_hook(task: dict, answer: str) -> bool:
    it = _item_of(task)
    bid = task.get("business_id")
    b = db.business(bid) if bid else None
    if not it or not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    if it["status"] != "open":
        if (it.get("closed_by") == "robot" and caller.is_member(who)
                and " ".join((answer or "").split()) == MUST_FIX):
            _reopen_must_fix(b, it, answer)
        return True
    if not caller.is_member(who):
        events.emit("supervisor", f"finding #{it['seq']} is the member's to accept — {who}'s answer is not acted on",
                    business_id=bid)
        return True
    if (answer or "").strip() == accept_option(it):
        close(b, it, "accepted", who, f"question:{task.get('id')}")
        return True
    now = time.time()
    ans = dict(it.get("answer") or {})
    ans.update(member="must_fix", member_at=now, member_words=_safe(answer, WHY_MAX), status="")
    d = dict(it.get("detail") or {})
    d["noticed_at"] = now
    db.x("UPDATE label_issues SET answer=?, detail=?, updated_at=?, told_at=NULL WHERE id=?",
         (db.jdump(ans), db.jdump(d), now, it["id"]))
    events.emit("supervisor", f"finding #{it['seq']}: the member says the robot must fix it", business_id=bid)
    events.state(bid, "data")
    return True


def _reopen_must_fix(b: dict, it: dict, answer: str) -> bool:
    now = time.time()
    d = dict(it.get("detail") or {})
    d.update(reopened_from=it["status"], noticed_at=now)
    bas, fp = _basis_now(b)
    _keep_basis(d, bas)
    ans = dict(it.get("answer") or {})
    ans.update(member="must_fix", member_at=now, member_words=_safe(answer, WHY_MAX), status="")
    if not _changed("UPDATE label_issues SET status='open', reopened_at=?, closed_at=NULL, closed_by='', "
                    "closed_via='', told_at=NULL, basis_fp=?, answer=?, detail=?, updated_at=? WHERE id=? AND "
                    "status=? AND closed_by='robot'", (now, fp, db.jdump(ans), db.jdump(d), now, it["id"],
                                                       it["status"])):
        return False
    events.emit("supervisor", WORDS["ev_must_fix_reopened"].format(
        seq=it["seq"], was=WORDS_UI["status"].get(it["status"], it["status"]).lower()), business_id=b["id"])
    events.state(b["id"], "data")
    return True



def _answer_words(a: dict) -> str:
    if not a:
        return ""
    if a.get("member") == "must_fix":
        return "the member said you must fix it" + (f" (“{a['member_words']}”)" if a.get("member_words") else "")
    st = a.get("status")
    if not st:
        return ""
    words = {"pending": a.get("plan"), "disputed": a.get("why"), "not_a_defect": a.get("why"),
             "corrected": a.get("how"), "fixed": a.get("how")}.get(st) or ""
    return f"{st}" + (f" — {words}" if words else "")


def robot_items(bid: str, limit: int = 200) -> list[dict]:
    """`hcb labels schema` → open: each open item as the robot answers it — {id (the number to answer), kind, severity, label, source, opened, answer, answers (the statuses it takes)}."""
    out = []
    for it in open_items(bid, limit):
        d = it.get("detail") or {}
        row = {"id": int(it["seq"]), "kind": it["kind"], "label": label_of(it), "source": _robot_source(it),
               "opened": _utc(noticed_at(it)), "answers": list(ANSWERS[it["kind"]])}
        if it["kind"] == "defect":
            row.update(item=d.get("item") or None, keys=sorted({s.get("key") for s in d.get("seen") or []
                                                                if isinstance(s, dict) and s.get("key")})[:10],
                       times=int(it.get("times") or 1))
        else:
            row["severity"] = it.get("severity") or None
        if _answer_words(it.get("answer") or {}):
            row["answer"] = _answer_words(it["answer"])
        out.append(row)
    return out


def robot_view(b: dict) -> dict:
    c = counts(b["id"])
    if not c["open"]:
        return {"count": 0}
    seqs = [int(i["seq"]) for i in open_items(b["id"], 20)]
    return {"count": c["open"], "defects": c["defects"], "findings": c["findings"], "ids": seqs,
            "rule": ROBOT_WORDS["view_rule"]}


def robot_block(bid: str) -> str:
    items = open_items(bid)
    if not items:
        return ""
    out = [ROBOT_WORDS["block_head"]]
    for it in items[:SHOWN_MAX]:
        ans = _answer_words(it.get("answer") or {})
        tail = ROBOT_WORDS["block_answer"].format(answer=ans) if ans else ""
        d = it.get("detail") or {}
        extra = ""
        if it["kind"] == "defect":
            keys = sorted({s.get("key") for s in d.get("seen") or [] if isinstance(s, dict) and s.get("key")})
            extra = " (" + "; ".join(x for x in (f"item {d['item']}" if d.get("item") else "",
                                                 "keys " + ", ".join(f"`{k}`" for k in keys[:5]) if keys else "")
                                     if x) + ")" if (d.get("item") or keys) else ""
        out.append(ROBOT_WORDS["block_" + it["kind"]].format(seq=it["seq"], source=_robot_source(it),
                                                             label=label_of(it) + extra, answer=tail))
    if len(items) > SHOWN_MAX:
        out.append(ROBOT_WORDS["block_more"].format(n=len(items) - SHOWN_MAX))
    return "\n".join(out) + "\n"


def cycle_line(b: dict) -> str:
    c = counts(b["id"])
    if not c["open"]:
        return ""
    seqs = sorted(int(i["seq"]) for i in open_items(b["id"], 20))
    parts, why = [], []
    if c["defects"]:
        parts.append(_plural(c["defects"], "data defect"))
        why.append(ROBOT_WORDS["cycle_defects"])
    if c["findings"]:
        parts.append(_plural(c["findings"], "senior finding"))
        why.append(ROBOT_WORDS["cycle_findings"])
    return ROBOT_WORDS["cycle"].format(what=" and ".join(parts) + f" ({_ids(seqs)})", why="; ".join(why),
                                       them="it" if c["open"] == 1 else "them")


def execute_context(b: dict, limit: int = 20) -> list[dict]:
    out = []
    for it in open_items(b["id"]):
        if it["kind"] != "defect":
            continue
        d = it.get("detail") or {}
        keys = sorted({s.get("key") for s in d.get("seen") or [] if isinstance(s, dict) and s.get("key")})
        out.append({"seq": int(it["seq"]), "item": d.get("item") or "", "title": d.get("title") or "",
                    "matched_as": d.get("matched_as") or "", "keys": keys[:5],
                    "reason": _safe(d.get("reason") or it.get("text"), EXECUTE_REASON_MAX)})
        if len(out) >= limit:
            break
    return out


def execute_block(rows: list[dict]) -> str:
    if not rows:
        return ""
    lines = [ROBOT_WORDS["execute_head"]]
    for r in rows:
        who = r.get("title") or r.get("item") or (r.get("keys") or ["?"])[0]
        ids = "; ".join(x for x in (f"item {r['item']}" if r.get("item") else "",
                                    "keys " + ", ".join(f"`{k}`" for k in r.get("keys") or []) if r.get("keys") else "")
                        if x)
        tail = ""
        if not r.get("title") and not r.get("item") and r.get("reason"):
            tail += ROBOT_WORDS["execute_reason"].format(reason=r["reason"])
        if not r.get("item"):
            tail += ROBOT_WORDS["execute_no_item"]
        lines.append(ROBOT_WORDS["execute_row"].format(seq=r["seq"], who=who, ids=f" ({ids})" if ids else "",
                                                       matched=f" — not “{r['matched_as']}”" if r.get("matched_as")
                                                       else "") + tail)
    return "\n".join(lines) + "\n"


def check_lines(b: dict) -> list[dict]:
    out = []
    items = open_items(b["id"])
    for kind in KINDS:
        seqs = sorted(int(i["seq"]) for i in items if i["kind"] == kind)
        if seqs:
            out.append({"item": CHECK_ITEMS[kind], "code": CHECK_CODES[kind],
                        "text": WORDS[f"check_{kind}"].format(n=len(seqs), s="" if len(seqs) == 1 else "s",
                                                              ids=_ids(seqs), them="it" if len(seqs) == 1 else "them")})
    return out


def open_facts(b: dict) -> dict:
    items = open_items(b["id"])
    return {"defects": sorted(int(i["seq"]) for i in items if i["kind"] == "defect"),
            "findings": sorted(int(i["seq"]) for i in items if i["kind"] == "finding")}


def _dossier_before_fix(it: dict) -> str:
    a = _again_of(it) if it.get("kind") == "finding" and it.get("status") == "fixed" else None
    if not a or not a.get("before_fix"):
        return ""
    return ROBOT_WORDS["dossier_before_fix"].format(review=a.get("review") or "?", n=a.get("n") or "?")


def dossier_lines(b: dict, now: float | None = None) -> str:
    now = now or time.time()
    bid = b["id"]
    items = open_items(bid)
    closed = [_row(r) for r in db.q("SELECT * FROM label_issues WHERE business_id=? AND status!='open' AND "
                                    "closed_at>? ORDER BY closed_at DESC LIMIT 20", (bid, now - 30 * DAY))]
    if not items and not closed:
        return ""
    out = [ROBOT_WORDS["dossier_head"]]
    for it in items[:SHOWN_MAX]:
        ans = _answer_words(it.get("answer") or {})
        out.append(ROBOT_WORDS["dossier_open"].format(
            kind="data defect" if it["kind"] == "defect" else "finding", seq=it["seq"], source=_robot_source(it),
            label=label_of(it), answer=ROBOT_WORDS["dossier_answer"].format(answer=ans) if ans else
            ROBOT_WORDS["dossier_none"]))
    if closed:
        out.append(ROBOT_WORDS["dossier_closed_head"])
        for it in closed:
            a = it.get("answer") or {}
            out.append(ROBOT_WORDS["dossier_closed"].format(
                seq=it["seq"], status=WORDS_UI["status"].get(it["status"], it["status"]).lower(),
                by={"robot": "the robot", "": "the app"}.get(it.get("closed_by") or "",
                                                             caller.third_person(it.get("closed_by"))),
                at=_utc(it.get("closed_at")), label=label_of(it), how=f" — how: {a['how']}" if a.get("how") else "",
                where=f"; where: {', '.join(a['where'])}" if a.get("where") else "",
                why=f"; why: {a['why']}" if a.get("why") else "", again=_dossier_before_fix(it)))
    return "\n".join(out)



def step_words(bid: str) -> tuple[str, str] | None:
    """Step 2's attention (labels._steps) while items are open: (label, line) — the counts only, the app's words."""
    c = counts(bid)
    if not c["open"]:
        return None
    parts = [x for x in (WORDS_UI["step_defects"].format(n=c["defects"], s="" if c["defects"] == 1 else "s")
                         if c["defects"] else "",
                         WORDS_UI["step_findings"].format(n=c["findings"], s="" if c["findings"] == 1 else "s")
                         if c["findings"] else "") if x]
    return (WORDS_UI["step_label"].format(n=c["open"], s="" if c["open"] == 1 else "s"),
            WORDS_UI["step_line"].format(parts=" · ".join(parts), them="it" if c["open"] == 1 else "them"))


def _answer_label(it: dict, now: float) -> str | None:
    a = it.get("answer") or {}
    if a.get("member") == "must_fix":
        return WORDS_UI["must_fix"].format(ago=_ago(a.get("member_at"), now))
    st = a.get("status")
    if st in WORDS_UI["answer"]:
        where = a.get("where") or []
        return WORDS_UI["answer"][st].format(
            ago=_ago(a.get("at"), now), how=a.get("how") or "", why=a.get("why") or "", plan=a.get("plan") or "",
            rows=WORDS_UI["rows"].format(rows=f"{int(a['rows']):,}") if isinstance(a.get("rows"), int) else "",
            where=WORDS_UI["where"].format(where=", ".join(where)) if where else "")
    return WORDS_UI["answer_none"] if it["status"] == "open" else None


def _again_label(it: dict, now: float) -> str | None:
    a = _again_of(it) if it.get("kind") == "finding" else None
    if not a or not a.get("title"):
        return None
    before = bool(a.get("before_fix")) and it.get("status") == "fixed"
    return WORDS_UI["again_before_fix" if before else "again"].format(
        ago=_ago(a.get("at"), now), n=a.get("n") or "?", title=a["title"],
        severity=f"[{a['severity']}] " if a.get("severity") else "")


def _actions(b: dict, it: dict) -> list[dict]:
    if it["status"] != "open":
        return []
    bid = b["id"]
    off = WORDS_UI["archived"] if b.get("status") == "archived" else None
    seq = int(it["seq"])
    if it["kind"] == "defect":
        return [{"action": "not_a_defect", "label": WORDS_UI["not_a_defect"], "tip": WORDS_UI["not_a_defect_tip"],
                 "route": f"businesses/{bid}/labels/issues/{seq}/not-a-defect", "member_only": True,
                 "confirm": {"title": f"{WORDS_UI['not_a_defect']}?",
                             "text": WORDS_UI["not_a_defect_confirm"].format(seq=seq, label=label_of(it)),
                             "ok": WORDS_UI["confirm_ok"]},
                 "done": WORDS["dismissed"].format(seq=seq), "disabled": bool(off), "why": off}]
    accept = accept_option(it)
    return [{"action": "accept", "label": WORDS_UI["accept"], "tip": WORDS_UI["accept_tip"],
             "route": f"businesses/{bid}/labels/issues/{seq}/accept", "member_only": True,
             "confirm": {"title": f"{WORDS_UI['accept']}?", "text": WORDS_UI["accept_confirm"].format(accept=accept),
                         "ok": WORDS_UI["confirm_ok"]},
             "done": WORDS["accepted"].format(seq=seq), "disabled": bool(off), "why": off}]


def _status_label(it: dict) -> str:
    st = it["status"]
    if st in WORDS_UI["status_by_member"] and caller.is_member(it.get("closed_by")):
        return WORDS_UI["status_by_member"][st].format(who="you")
    return WORDS_UI["status"].get(st, st)


def view(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    items = open_items(bid)
    closed = [_row(r) for r in db.q("SELECT * FROM label_issues WHERE business_id=? AND status!='open' AND "
                                    "closed_at>? ORDER BY closed_at DESC LIMIT ?",
                                    (bid, now - CLOSED_SHOWN_S, CLOSED_SHOWN_MAX))]
    shown = []
    for it in [*items[:SHOWN_MAX], *closed]:
        d = it.get("detail") or {}
        name = WORDS_UI[it["kind"]].format(seq=it["seq"])
        text = it.get("text") or ""
        if it["kind"] == "defect":
            text = d.get("reason") or text
        shown.append({"seq": int(it["seq"]), "kind": it["kind"], "name": name, "label": f"{name}: {label_of(it)}",
                      "severity": it.get("severity") or None, "text": text or None,
                      "source_label": source_label(it), "status": it["status"], "open": it["status"] == "open",
                      "status_label": _status_label(it), "answer_label": _answer_label(it, now),
                      "again_label": _again_label(it, now),
                      "ago": (WORDS_UI["reopened"] if it.get("reopened_at") else WORDS_UI["opened"]).format(
                          ago=_ago(it.get("reopened_at") or it.get("opened_at"), now)),
                      "actions": _actions(b, it)})
    n = len(items)
    return {"title": WORDS_UI["title"], "text": WORDS_UI["text"], "items": shown, "open_count": n,
            "fold_label": WORDS_UI["fold"].format(open=n),
            "more": WORDS_UI["more"].format(n=n - SHOWN_MAX) if n > SHOWN_MAX else None,
            "empty": None if shown else WORDS_UI["empty"]}


REVIEW_CHECK = "label_issues_open"


def review(b: dict, now: float, apply: bool) -> list[dict]:
    if b.get("status") == "archived" or not b.get("started"):
        return []
    bid = b["id"]
    waiting = []
    for it in open_items(bid):
        a = it.get("answer") or {}
        if now - noticed_at(it) <= TOLD_AFTER_S or a.get("status") not in (None, "", "pending"):
            continue
        waiting.append(it)
    if not waiting:
        return []
    new = [it for it in waiting if not it.get("told_at")]
    told_now = False
    if apply and new:
        for kind in KINDS:
            ks = [it for it in new if it["kind"] == kind]
            if not ks:
                continue
            k = len(ks)
            what = ("data defect" if kind == "defect" else "senior finding") + ("s" if k > 1 else "")
            db.notify(bid, "warn", WORDS["waiting"].format(
                name=b["name"], what=f"{k} {what}" if k > 1 else f"a {what}", waits="wait" if k > 1 else "waits",
                days=int(TOLD_AFTER_S / DAY), ids=_ids([int(i["seq"]) for i in ks]), them="them" if k > 1 else "it",
                close=WORDS[f"waiting_close_{kind}"]))
        marks = ",".join("?" * len(new))
        db.x(f"UPDATE label_issues SET told_at=? WHERE id IN ({marks})", [now, *[it["id"] for it in new]])
        told_now = True
    seqs = [int(i["seq"]) for i in waiting]
    return [{"check": REVIEW_CHECK, "problem": WORDS["review_problem"],
             "evidence": WORDS["review_evidence"].format(items=_plural(len(waiting), "open item"), ids=_ids(seqs),
                                                         days=int(TOLD_AFTER_S / DAY)),
             "fix": WORDS["review_fix"] if told_now else WORDS["review_fix_told"], "applied": told_now}]



def _member_item(bid: str, seq: int, request: Request) -> tuple[dict, dict, dict]:
    from . import archive
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    archive.refuse_if_archived(b)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent_only"])
    it = get(bid, seq)
    if not it:
        raise HTTPException(404, WORDS["unknown"].format(seq=seq))
    return b, it, c


@router.post("/api/businesses/{bid}/labels/issues/{seq}/not-a-defect")
def post_not_a_defect(bid: str, seq: int, request: Request, body: Any = Body(default={})):
    b, it, c = _member_item(bid, seq, request)
    if it["kind"] != "defect":
        raise HTTPException(422, WORDS["not_a_defect_kind"].format(seq=seq))
    if it["status"] != "open" or not close(b, it, "not_a_defect", c["label"], "card"):
        raise HTTPException(409, WORDS["closed_already"].format(
            seq=seq, status=WORDS_UI["status"].get(it["status"], it["status"]).lower()))
    return {"ok": True, "said": WORDS["dismissed"].format(seq=seq)}


@router.post("/api/businesses/{bid}/labels/issues/{seq}/accept")
def post_accept(bid: str, seq: int, request: Request, body: Any = Body(default={})):
    b, it, c = _member_item(bid, seq, request)
    if it["kind"] != "finding":
        raise HTTPException(422, WORDS["accept_kind"].format(seq=seq))
    if it["status"] != "open" or not close(b, it, "accepted", c["label"], "card"):
        raise HTTPException(409, WORDS["closed_already"].format(
            seq=seq, status=WORDS_UI["status"].get(it["status"], it["status"]).lower()))
    if it.get("question_id"):
        db.x("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=1, updated_at=? WHERE id=? AND "
             "status='open'", (accept_option(it), c["label"], time.time(), it["question_id"]))
        events.state(bid, "tasks")
    return {"ok": True, "said": WORDS["accepted"].format(seq=seq)}

