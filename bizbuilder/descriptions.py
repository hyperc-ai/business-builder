from __future__ import annotations

import hashlib
import json
import pathlib
import re
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, workflow_schema

router = APIRouter()

WORKING = "business_description.md"
FILE = "research/P34_DESCRIPTION.md"
SUMMARY_FILE = "market_summary.md"
MARKER = ("<!-- hcb:p34-description — written by the app: the text P34 is sent with every fit (the decision line item "
          "and the history note follow it). Never edit it: edit business_description.md -->")
KEPT = 10
SEND_EVERY_S = 3 * 86400.0
CHURN_CHANGES, CHURN_DAYS = 3, 7
PENDING_REPORT_S = 7 * 86400.0
SUMMARY_MISSING_S = 86400.0
SHORT_MIN, SHORT_MAX, SUMMARY_MAX = 20, 200, 8000
WHY_MAX = 300
WARNINGS_MAX = 10
DRAFT_LONG_MAX = 700
CODE_CACHE = "code_cache"
QUIET_REASONS = ("carried_over", "copied")
CHURN_QUIET = (*QUIET_REASONS, "setup", "grounding_failed", "repeated_input")
_CHURN_NOT_IN = ",".join("'" + r + "'" for r in CHURN_QUIET)

db.register_schema("""
CREATE TABLE IF NOT EXISTS p34_descriptions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    sig TEXT NOT NULL,
    text TEXT NOT NULL,
    at REAL,
    recorded_at REAL NOT NULL,
    by TEXT NOT NULL DEFAULT '',
    why TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS p34_descriptions_biz ON p34_descriptions(business_id, seq);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("p34_descriptions",) if t not in workflow_schema.BUSINESS_TABLES))

REASON_LOG = {"member": "the member's edit", "setup": "sent with a fit while the business sets up",
              "schema": "sent with a fit: the data columns changed", "grounding_failed":
              "sent with a fit: the last fit failed at P34's grounding", "repeated_input":
              "P34 refused the old text as a repeated input", "send_member": "sent to P34 by the member",
              "send_robot": "sent to P34 by the robot", "carried_over": "carried over", "copied": "copied"}

WORDS = {
    "script": "only a robot run records the market summary (a script cannot)",
    "send_script": "only a robot run sends the description to P34 (a script cannot)",
    "nothing": "nothing waits: P34 already has business_description.md as it is",
    "send_limit": ("the description was sent to P34 by a robot {ago} — at most once in 3 days; it reaches P34 at the "
                   "next data-columns change, or when the member sends it (tell them why with `hcb ask`)"),
    "why": "--why: say which part of P34's grounding feedback names the description (at least 10 characters)",
    "agent_send": ("Sending the description to P34 is the member's: the next fit grounds it again, which costs money. "
                   "Ask the member to press “Send to P34 now” on the Market tab."),
    "sent": "Sent — P34 reads this text from the next fit on (it grounds it once).",
    "discarded": "Discarded — the working copy is P34's text again.",
    "not_found": "no proposal",
    "summary_saved": "Saved — the Market Store card shows it when you publish.",
    "summary_proposed": ("the member (or their agent) wrote the market summary — your text waits for them as a proposal "
                         "on the Market tab"),
    "summary_unchanged": "No change — the market summary is the same.",
    "summary_applied": "Applied — the market summary is the robot's text now.",
    "summary_rejected": "Rejected — the market summary stays as it is.",
    "listing_draft": ("the market summary is still a draft — write market_summary.md first (`hcb market summary --file "
                      "research/market_summary.md --why \"…\"`, skills/scheme.md): the store card shows it"),
    "pending_note": ("Saved in the working copy. It waits: P34 gets it at the next data-columns change, or when the "
                     "member sends it (`hcb description send --why` only when P34's grounding feedback names the "
                     "description)."),
    "pending_next": "Saved in the working copy. It goes to P34 with the next fit — {why}.",
    "moved": ("The working copy changed since this page showed it (a robot is editing it) — look at the change again "
              "before you send it."),
    "member_run": ("The robot changed the P34 description after your request for “{name}” — it waits. Send it to P34 "
                   "now on the Market tab, or discard it."),
    "robot_rule": ("business_description.md is the working copy; P34 is sent research/P34_DESCRIPTION.md. Change it only "
                   "when the economics or the data columns change — never relative times, menu ids, counts or this "
                   "session's facts. Your edits reach P34 with the next fit while the business sets up (again after a "
                   "Rework) or after a fit failed at P34's grounding; later at the next data-columns change or when the "
                   "member sends them; `hcb description send --why` only when P34's grounding feedback names the "
                   "description. Write market_summary.md only with `hcb market summary`."),
}

REASON_NEXT = {
    "setup": "the business is still setting up: no fit of this setup got past P34's grounding yet",
    "grounding_failed": "the last fit failed at P34's grounding, so there is no grounding to reuse",
    "schema": "the data columns changed since the last fit, so P34 grounds again anyway",
}

WORDS_UI = {
    "summary_title": "Market summary",
    "summary_note": "For people: the Market Store card shows it when you publish this market. Never sent to P34.",
    "summary_draft_chip": "Draft",
    "summary_draft_tip": "Not written yet — drafted from the market's own text and the scheme. The robot writes it.",
    "summary_written_chip": "Written",
    "summary_draft_line": ("A draft from the market's own text and the scheme: the robot writes the summary (at the end "
                           "of Discover, or with its next daily data check). Publishing waits for it."),
    "summary_edit": "Edit", "summary_edit_tip": "Write the market summary yourself — for people, never sent to P34",
    "summary_save": "Save", "summary_save_tip": "Save market_summary.md — the store card shows it when you publish",
    "summary_cancel": "Cancel",
    "summary_expand": "Show more", "summary_collapse": "Show less",
    "summary_hint": ("First paragraph: the card's one line (at most 200 characters). The rest: the long text. For "
                     "people — no private numbers (budget, accounts), no credentials."),
    "summary_short_label": "Card line", "summary_long_label": "Long text",
    "summary_proposal": "The robot proposes a new market summary",
    "summary_problems": "Publishing refuses this text until it is fixed:",
    "summary_apply": "Apply", "summary_apply_tip": "Use the robot's market summary (green lines added, red removed)",
    "summary_reject": "Reject", "summary_reject_tip": "Throw the proposal away — the summary stays as it is",
    "p34_title": "P34 business description — sent with every fit",
    "p34_compile": "P34 compiles the economics from this text.",
    "p34_edit": "Edit the full description",
    "p34_edit_tip": "The working copy the robots and you edit, its parameters, and what P34 is sent",
    "p34_close": "Close the editor",
    "p34_close_tip": "Close the editor without saving",
    "params_save": "Save parameters",
    "params_save_tip": ("Write these parameters into the description's “## Parameters” block — the robot and P34 use "
                        "them"),
    "save": "Save description",
    "save_tip": "Save the text to business_description.md — P34 is sent it from the next fit, the robot works from it",
    "improve": "Ask the robot to improve it",
    "improve_tip": ("A robot rewrites the description (following your comment, if any) and proposes it here for you to "
                    "apply or reject"),
    "improve_placeholder": "What should change? e.g. 'unsold units are liquidated at 40% of cost after 6 weeks'",
    "preview": "Preview", "preview_tip": "Show the description formatted, as the robot reads it",
    "preview_back": "Edit", "preview_back_tip": "Back to editing the text",
    "proposal_apply": "Apply", "proposal_reject": "Reject",
    "proposal_applied": "Applied — P34 is sent it from the next fit.",
    "proposal_rejected": "Rejected — the description stays the text P34 is sent now.",
    "params_saved": "Parameters saved into the description",
    "saved": "Saved",
    "p34_params": "Parameters",
    "pending_title": "A change waits",
    "pending_title_next": "A change goes to P34 with the next fit",
    "send": "Send to P34 now",
    "send_tip": "P34 reads the working copy from the next fit on — it grounds it again once, which costs money",
    "send_confirm_title": "Send the working copy to P34?",
    "send_confirm": ("From the next fit on P34 is sent the working copy (business_description.md) instead of the text it "
                     "has. P34 grounds a changed text again once — that costs money and time — and the economics are "
                     "compiled anew."),
    "send_agent": "Only you can send it to P34 (the next fit grounds it again, which costs money).",
    "discard": "Discard",
    "discard_tip": "Throw the waiting change away: the working copy becomes P34's text again",
    "discard_confirm_title": "Discard the waiting change?",
    "discard_confirm": ("business_description.md is rewritten with the text P34 is sent now; the robot's change is "
                        "gone (the robot is told)."),
    "line_item_title": "Decision line item — part of the P34 input",
    "working_title": ("Working copy — the robots and you edit it; it reaches P34 at the next data-columns change, or "
                      "when you send it"),
    "working_title_next": "Working copy — the robots and you edit it; the next fit sends it to P34",
    "working_banner": ("The robots and you edit this working copy. P34 is sent the accepted text: your own saves reach it "
                       "at once; a robot's change waits for the next data-columns change or for you to send it. "
                       "P34 compiles your economics from it: cadence, horizon, what happens to unsold units "
                       "(write-off), fees and the profit formula."),
    "working_banner_next": ("The robots and you edit this working copy. P34 is sent the accepted text: your own saves "
                            "reach it at once, and for now a robot's change goes with the next fit too ({why}); later "
                            "a robot's change waits for the next data-columns change or for you to send it. P34 "
                            "compiles your economics from it: cadence, horizon, what happens to unsold units "
                            "(write-off), fees and the profit formula."),
    "accepted_title": "What P34 is sent now",
    "accepted_note": "Read only — the green lines are the working copy's, the red ones P34's text.",
    "proposal_title": "The robot proposes a new description",
    "proposal_note": "Compared with what P34 is sent now — the green lines are the robot's, the red ones P34's text.",
    "proposal_also_working": ("Apply also replaces the working copy, which holds a change of its own that is not in "
                              "this proposal."),
    "proposal_same": "The proposal is the text P34 is sent now — nothing would change.",
    "proposal_apply_tip": "Use the robot's proposal: it becomes the description P34 is sent with the next fit",
    "proposal_reject_tip": "Throw the proposal away — the description stays the text P34 is sent now",
    "warnings": "Worth a look before it goes to P34",
}

LINT = (
    (re.compile(r"\b(today|tonight|yesterday|tomorrow|right now|nowadays|currently|at the moment|this (?:week|month|"
                r"morning|evening|session)|as of)\b", re.I),
     "relative time — write the rule, not the moment: the text must not change from one fit to the next"),
    (re.compile(r"\b(?:the |this |today's |the latest )?(?:current|live) menu\b|\bthis menu\b", re.I),
     "the current menu changes every menu — describe what every menu is"),
    (re.compile(r"(?:\bmenu|\bfit|\bportfolio|\bsession)\s*#\s*\d+|\bmenu\s+\d+\b|\b(?:men|fit|trd|biz|sess)_[0-9a-z]{6,}\b"
                r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),
     "an id of a menu, fit or portfolio — it changes from one fit to the next"),
    (re.compile(r"\b\d[\d,.]*\s*(?:k\s+)?(?:rows|features|columns|records)\b|\b(?:newest|latest|last|past)\s+\d[\d,]*\s+"
                r"(?:\w+\s+)?(?:sessions|menus)\b|\b\d+\s*%\s+of\s+(?:the\s+)?(?:history|menus)\b", re.I),
     "a count that restates the data, or the fit-data amount — P34 reads the tables (and the app says the amount)"),
)


class Invalid(Exception):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def sig(text: str) -> str:
    return hashlib.sha256((text or "").encode()).hexdigest()[:16]


def _now() -> float:
    return time.time()


def _utc(ts: Any, fmt: str = "%Y-%m-%d %H:%M UTC") -> str:
    try:
        return time.strftime(fmt, time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return ""


def _day(ts: Any) -> str:
    return _utc(ts, "%Y-%m-%d")


def _ago(ts: Any, now: float | None = None) -> str:
    from .datastream import _ago as ago
    try:
        return ago(float(ts), now) if ts else ""
    except (TypeError, ValueError):
        return ""


def _meta(b: dict) -> dict:
    m = b.get("meta")
    return m if isinstance(m, dict) else (db.jload(m, {}) or {})


def _read(path: pathlib.Path) -> str | None:
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return None


def working_file(b: dict) -> str | None:
    return _read(pathlib.Path(b["folder"]) / WORKING)


def who_words(by: Any) -> str:
    by = str(by or "").strip()
    low = by.lower()
    if not by or low == "carried over":
        return ""
    if low.startswith(("member's agent", "your agent")):
        return "your agent" + by.split("agent", 1)[1]
    if low.startswith(("agent that did not name itself", "an unnamed agent", "an agent")):
        return "an agent that did not name itself"
    if low.startswith(("the member", "member")):
        return "you"
    if low.startswith("robot (approved"):
        return "the robot, approved by you"
    if low.startswith(("the robot", "robot")):
        rest = by.split("robot", 1)[1].strip()
        return "the robot" + (f" {rest}" if rest else "")
    if low == "template":
        return "the app's template"
    return by


def member_side(by: Any) -> bool:
    """Whether a recorded `by` is the member's or their agent's (not a robot's, the template's, a copy)."""
    w = who_words(by)
    return w == "you" or w.startswith(("your agent", "an agent"))


def _run_label(run: dict | None) -> str:
    if not run:
        return "robot"
    title = re.sub(r"\s+", " ", str(run.get("title") or run.get("role") or run.get("kind") or "")).strip()[:60]
    return f"robot ({title})" if title else "robot"


def _run(run_id: str | None) -> dict | None:
    return db.q1("SELECT id, title, role, kind, meta FROM runs WHERE id=?", (run_id,)) if run_id else None



def current(bid: str) -> dict | None:
    return db.q1("SELECT * FROM p34_descriptions WHERE business_id=? ORDER BY seq DESC LIMIT 1", (bid,))


def accepted(b: dict) -> dict:
    """The business's current accepted text (its row) — carried over from the file at the first read."""
    return current(b["id"]) or _carry_over(b)


def accepted_text(b: dict) -> str:
    return accepted(b)["text"]


def _carry_over(b: dict) -> dict:
    text = working_file(b)
    if text is None:
        text = b.get("description") or ""
    ch = _meta(b).get("description_changed")
    ch = ch if isinstance(ch, dict) else {}
    at = ch.get("at") or None
    if at is None and not db.q1("SELECT 1 FROM fits WHERE business_id=? LIMIT 1", (b["id"],)):
        at = b.get("created_at") or None
    with db._write_lock:
        db.x("INSERT INTO p34_descriptions(business_id, sig, text, at, recorded_at, by, why, reason) "
             "SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM p34_descriptions WHERE business_id=?)",
             (b["id"], sig(text), text, at, _now(), str(ch.get("by") or ""), "", "carried_over", b["id"]))
    row = current(b["id"])
    _write_file(b, row["text"])
    return row


def file_text(text: str) -> str:
    return f"{MARKER}\n{text}"


def _write_file(b: dict, text: str) -> None:
    try:
        from .businesses import _put
        p = pathlib.Path(b["folder"]) / FILE
        if p.is_symlink():
            p.unlink()
        _put(p, file_text(text))
    except Exception as e:
        events.emit("error", f"could not write {FILE}: {e}", business_id=b.get("id"))


def _ensure_file(b: dict, row: dict) -> None:
    """The copy restored when a robot deleted or edited it (read when a request is built — rare and small)."""
    p = pathlib.Path(b["folder"]) / FILE
    if p.is_symlink() or _read(p) != file_text(row["text"]):
        _write_file(b, row["text"])


def _sync_working(bid: str, text: str) -> None:
    """businesses.description (and its parameters) follow the file text that was just promoted."""
    from . import outcome_audit
    from .businesses import sync_params_from_text
    b = db.business(bid)
    if b and (b.get("description") or "") != text:
        new = {**(b.get("params") or {}), **sync_params_from_text(text)}
        db.update_business(bid, description=text, params=new)
        outcome_audit.note_rule(bid, b.get("params"), new, "robot", member=False)


def promote(b: dict, text: str, *, by: str, reason: str, why: str = "", sync_working: bool = False) -> dict:
    """Make `text` the accepted text."""
    bid = b["id"]
    if sync_working:
        _sync_working(bid, text)
    cur = accepted(b)
    s = sig(text)
    changed = cur["sig"] != s or cur["text"] != text
    if changed:
        now = _now()
        with db._write_lock:
            db.x("INSERT INTO p34_descriptions(business_id, sig, text, at, recorded_at, by, why, reason) "
                 "VALUES(?,?,?,?,?,?,?,?)", (bid, s, text, now, now, str(by or "")[:120], str(why or "")[:WHY_MAX],
                                              reason))
            db.x("DELETE FROM p34_descriptions WHERE business_id=? AND seq NOT IN (SELECT seq FROM p34_descriptions "
                 "WHERE business_id=? ORDER BY seq DESC LIMIT ?)", (bid, bid, KEPT))
        _write_file(b, text)
        events.system(bid, f"P34 description changed — {REASON_LOG.get(reason, reason)}"
                      + (f" (by {who_words(by)})" if who_words(by) else "") + f"; sig {s}")
    fresh = db.business(bid) or b
    if (fresh.get("description") or "") == text and _meta(fresh).get("p34_pending"):
        db.merge_meta(bid, p34_pending=None)
    if changed:
        events.state(bid, "description")
    return {"changed": changed, "row": current(bid)}



def sent_schema(folder: Any) -> str | None:
    from . import datastream, p34
    info = datastream.tables(folder)
    if not info:
        return None
    drop = set(p34.NOT_SENT) | set(p34.SALE_COLS)
    menus = set((info.get("menus") or {}).get("columns") or []) | set((info.get("current_menu") or {}).get("columns")
                                                                       or [])
    canon = {"menus": sorted(menus - drop), "sales": sorted(set((info.get("sales") or {}).get("columns") or []) - drop)}
    if not canon["menus"]:
        return None
    return hashlib.sha1(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]


_LEFT_SQL = ("SELECT 1 FROM fits WHERE business_id=? AND engine='p34' AND (?<=0 OR submitted_at>?) AND "
             "(status IN ('queued','processing','done') "
             "OR (json_valid(request) AND json_extract(request, '$.left_grounding')) "
             "OR (status='failed' AND json_valid(result) AND "
             "COALESCE(json_extract(result, '$.failed_stage'), '') != 'grounding')) LIMIT 1")


def left_grounding(bid: str, since: float = 0.0) -> bool:
    return bool(db.q1(_LEFT_SQL, (bid, float(since or 0), float(since or 0))))


def _reworked_at(b: dict) -> float:
    """When the business last went back to Discover (a Rework, a return from a later stage — applicability's rule): the setup starts again there, so the fits before it no longer end it."""
    from .applicability import _reworked_at as rw
    try:
        return float(rw({**b, "meta": _meta(b)}) or 0)
    except Exception:
        return 0.0


def _failed_at_grounding(bid: str) -> bool:
    f = db.q1("SELECT status, CASE WHEN json_valid(result) THEN json_extract(result, '$.failed_stage') END stage "
              "FROM fits WHERE business_id=? AND engine='p34' ORDER BY submitted_at DESC LIMIT 1", (bid,))
    return bool(f) and f["status"] == "failed" and f["stage"] == "grounding"


def _schema_stamp(bid: str) -> str | None:
    r = db.q1("SELECT json_extract(request, '$.schema') s FROM fits WHERE business_id=? AND engine='p34' AND "
              "json_valid(request) AND json_extract(request, '$.schema') IS NOT NULL ORDER BY submitted_at DESC "
              "LIMIT 1", (bid,))
    return (r or {}).get("s") or None


def _columns_changed(b: dict) -> bool:
    stamp = _schema_stamp(b["id"])
    if not stamp:
        return False
    now = sent_schema(b["folder"])
    return bool(now and now != stamp)


def promote_reason(b: dict) -> str | None:
    bid = b["id"]
    if not left_grounding(bid, _reworked_at(b)):
        return "setup"
    if _failed_at_grounding(bid):
        return "grounding_failed"
    if _columns_changed(b):
        return "schema"
    return None


def request_text(b: dict) -> tuple[str, str | None]:
    work = working_file(b)
    if not b.get("id"):
        return work or "", None
    try:
        acc = accepted(b)
        _ensure_file(b, acc)
        if work is None or work == acc["text"]:
            return acc["text"], None
        reason = promote_reason(b)
        return (work, reason) if reason else (acc["text"], None)
    except Exception as e:
        events.emit("error", f"the accepted P34 description could not be read ({type(e).__name__}: {e}) — the working "
                             "copy was sent", business_id=b.get("id"))
        return work or "", None


def next_reason(b: dict) -> str | None:
    try:
        r = promote_reason(b) if b.get("id") else None
    except Exception:
        return None
    return r if r in REASON_NEXT else None


def pending_words(b: dict) -> str:
    """The `hcb param set` reply and `hcb whoami`'s note about a robot's change of the working copy."""
    r = next_reason(b)
    return WORDS["pending_next"].format(why=REASON_NEXT[r]) if r else WORDS["pending_note"]


def _previous_fit(bid: str) -> dict | None:
    r = db.q1("SELECT request FROM fits WHERE business_id=? AND engine='p34' AND json_valid(request) AND "
              "json_extract(request, '$.description_sig') IS NOT NULL ORDER BY submitted_at DESC LIMIT 1", (bid,))
    return db.jload((r or {}).get("request"), None)


def request_token(b: dict) -> dict | None:
    if not b.get("id"):
        return None
    try:
        pend = _meta(db.business(b["id"]) or b).get("p34_pending")
        return {"seq": accepted(b)["seq"], "at": _now(), "by": (pend or {}).get("by") if isinstance(pend, dict) else None}
    except Exception:
        return None


def _moved_on(bid: str, token: dict | None, base: str) -> str | None:
    """Why the accepted text or the working copy moved on since `token`, or the text sent, `base`, is out of date (None: neither)."""
    if not token:
        return None
    b, cur = db.business(bid) or {}, current(bid)
    if (cur or {}).get("seq") != token.get("seq"):
        return f"P34's text changed meanwhile ({REASON_LOG.get((cur or {}).get('reason'), 'a newer text')})"
    meta = _meta(b)
    disc = meta.get("p34_discarded")
    if isinstance(disc, dict) and float(disc.get("at") or 0) >= float(token.get("at") or 0):
        return "the waiting change was discarded meanwhile"
    ch = meta.get("description_changed")
    if isinstance(ch, dict) and float(ch.get("at") or 0) >= float(token.get("at") or 0) and \
            str(ch.get("by") or "") != "robot":
        return f"the working copy was edited meanwhile (by {who_words(ch.get('by')) or ch.get('by')})"
    if working_file(b) == (cur or {}).get("text"):
        return "the working copy is P34's text again"
    return "the member changed the business meanwhile" if _outdated(b, base) else None


def _outdated(b: dict, text: str) -> bool:
    from . import business_change
    prop = _meta(b).get("description_proposal")
    return isinstance(prop, dict) and _holds(b, prop.get("text"), text) and \
        bool(business_change.overtaken(b["id"], prop.get("at")))


def on_fit_submitted(b: dict, *, base: str, reason: str | None, res: dict, text_hash: str | None, mock: bool,
                     run_id: str | None = None, token: dict | None = None) -> dict:
    out: dict[str, Any] = {}
    try:
        bid = b["id"]
        prev = None if mock else _previous_fit(bid)
        out = {"description_sig": text_hash, "accepted_sig": sig(base)}
        try:
            out["schema"] = sent_schema(b["folder"])
        except Exception:
            out["schema"] = None
        if not mock:
            out["description_same"] = (prev.get("description_sig") == text_hash) if prev else None
            out["accepted_same"] = (prev.get("accepted_sig") == out["accepted_sig"]) if prev else None
            out["schema_same"] = (prev.get("schema") == out["schema"]) if prev and prev.get("schema") and \
                out["schema"] else None
        for k in ("grounding_cache_hit", "orchestration_mode"):
            if k in (res or {}):
                out[k] = res[k]
        sent_by = None
        if reason:
            pend = _meta(db.business(bid) or b).get("p34_pending") or {}
            by = pend.get("by") or (token or {}).get("by") or _run_label(_run(run_id))
            with db._write_lock:
                moved = _moved_on(bid, token, base)
                if moved:
                    sent_by = by
                    events.system(bid, f"the fit was sent the working copy ({REASON_LOG.get(reason, reason)}), but "
                                       f"{moved} — P34's text stays the newer one")
                else:
                    promote(b, base, by=by, reason=reason, why=pend.get("why") or "",
                            sync_working=working_file(b) == base)
        out["description_by"] = sent_by if sent_by is not None else (accepted(b).get("by") or "")
    except Exception as e:
        events.emit("error", f"recording the fit's P34 description failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
    return out


def on_repeated_intake(b: dict, detail: Any) -> bool:
    if not (isinstance(detail, dict) and ("failed_attempts" in detail or "prior_sessions" in detail)):
        return False
    try:
        work = working_file(b)
        acc = accepted(b)
        if work is None or work == acc["text"] or _outdated(db.business(b["id"]) or b, work):
            return False
        pend = _meta(b).get("p34_pending") or {}
        promote(b, work, by=pend.get("by") or "robot", reason="repeated_input", why=pend.get("why") or "",
                sync_working=True)
        return True
    except Exception as e:
        events.emit("error", f"could not promote the description after P34's repeated-input refusal: {e}",
                    business_id=b.get("id"))
        return False


def stamp_fit(f: dict, res: dict) -> None:
    if (f or {}).get("engine") != "p34":
        return
    req = db.jload(f.get("request"), {}) or {}
    sets: list[tuple[str, Any]] = []
    mode = (res or {}).get("orchestration_mode")
    if mode is not None and req.get("orchestration_mode") != mode:
        sets.append(("$.orchestration_mode", str(mode)[:60]))
    if (res or {}).get("status") in ("queued", "processing", "done") and not req.get("left_grounding"):
        sets.append(("$.left_grounding", True))
    if not sets:
        return
    expr, args = "COALESCE(CASE WHEN json_valid(request) THEN request END, '{}')", []
    for path, v in sets:
        expr = f"json_set({expr}, '{path}', {'json(?)' if isinstance(v, bool) else '?'})"
        args.append(json.dumps(v) if isinstance(v, bool) else v)
    db.x(f"UPDATE fits SET request={expr} WHERE id=?", (*args, f["id"]))



def lint(text: str, old: str | None = None) -> list[str]:
    """Warnings (never refusals) about volatile content on the lines `text` adds to `old` (all lines when no `old`)."""
    kept = set((old or "").splitlines()) if old is not None else set()
    out: list[str] = []
    for i, line in enumerate((text or "").splitlines(), 1):
        if not line.strip() or line in kept or line.lstrip().startswith("<!--"):
            continue
        for rx, why in LINT:
            m = rx.search(line)
            if m:
                out.append(f"line {i}: “{m.group(0).strip()[:60]}” — {why}")
                break
        if len(out) >= WARNINGS_MAX:
            break
    return out


def pending(b: dict) -> dict | None:
    """The robot's change that waits (the working copy differs from the accepted text) — its record, or a bare one."""
    acc = accepted(b)
    work = b.get("description") or ""
    if work == acc["text"]:
        return None
    rec = _meta(b).get("p34_pending")
    return rec if isinstance(rec, dict) else {"since": None, "by": "", "warnings": []}


def on_working_changed(bid: str, *, by: str, why: str = "", run: dict | None = None) -> dict | None:
    b = db.business(bid)
    if not b:
        return None
    acc = accepted(b)
    work = b.get("description") or ""
    meta = _meta(b)
    if work == acc["text"]:
        if meta.get("p34_pending"):
            db.merge_meta(bid, p34_pending=None)
        return None
    prev = meta.get("p34_pending") if isinstance(meta.get("p34_pending"), dict) else {}
    now = _now()
    rec = {"since": prev.get("since") or now, "at": now, "by": by, "sig": sig(work),
           "why": (why or prev.get("why") or "")[:WHY_MAX], "warnings": lint(work, acc["text"]),
           "run_id": (run or {}).get("id") or prev.get("run_id"), "notified": prev.get("notified") or ""}
    rmeta = (run or {}).get("meta")
    rmeta = db.jload(rmeta, {}) if isinstance(rmeta, str) else rmeta
    member_run = bool((rmeta or {}).get("member")) if isinstance(rmeta or {}, dict) else False
    if member_run and rec["notified"] != rec["sig"] and not next_reason(b):
        rec["notified"] = rec["sig"]
        db.notify(bid, "info", WORDS["member_run"].format(name=b["name"]))
    db.merge_meta(bid, p34_pending=rec)
    events.state(bid, "description")
    return rec


def send(b: dict, *, who: str, why: str = "", robot: bool = False, shown: str | None = None) -> dict:
    b = db.business(b["id"]) or b
    if robot:
        work = working_file(b)
        if work is None:
            work = b.get("description") or ""
    else:
        work = b.get("description") or ""
        if shown and shown != sig(work):
            raise Invalid([WORDS["moved"]])
    acc = accepted(b)
    if work == acc["text"]:
        raise Invalid([WORDS["nothing"]])
    meta = _meta(b)
    if robot:
        last = float(meta.get("p34_robot_sent_at") or 0)
        if _now() - last < SEND_EVERY_S:
            raise Invalid([WORDS["send_limit"].format(ago=_ago(last) or "lately")])
    pend = meta.get("p34_pending") if isinstance(meta.get("p34_pending"), dict) else {}
    by = pend.get("by") or ("robot" if robot else caller.role(who))
    note = (f"sent by {who_words(caller.role(who)) if not robot else 'the robot'}" + (f": {why}" if why else ""))
    out = promote(b, work, by=by, reason="send_robot" if robot else "send_member", why=note, sync_working=True)
    if robot:
        db.merge_meta(b["id"], p34_robot_sent_at=_now())
    else:
        from . import outcome_audit
        outcome_audit.note_rule(b["id"], None, None, who, member=True)
    events.emit("supervisor", f"P34 description sent to P34 now by {who}" + (f" — {why[:200]}" if why else "")
                + " — the next fit grounds it once", business_id=b["id"])
    return {"ok": True, "changed": out["changed"], "sig": out["row"]["sig"]}


def discard(b: dict, *, who: str) -> dict:
    from . import businesses
    b = db.business(b["id"]) or b
    acc = accepted(b)
    work = working_file(b)
    if (b.get("description") or "") == acc["text"] and (work is None or work == acc["text"]):
        raise Invalid([WORDS["nothing"]])
    pend = _meta(b).get("p34_pending") if isinstance(_meta(b).get("p34_pending"), dict) else {}
    pathlib.Path(b["folder"], WORKING).write_text(acc["text"])
    new = {**(b.get("params") or {}), **businesses.sync_params_from_text(acc["text"])}
    db.update_business(b["id"], description=acc["text"], params=new)
    from . import outcome_audit
    outcome_audit.note_rule(b["id"], b.get("params"), new, who, member=None)
    db.merge_meta(b["id"], p34_pending=None,
                  p34_discarded={"at": _now(), "by": who, "since": pend.get("since"), "robot": pend.get("by") or ""})
    events.emit("supervisor", f"the description's waiting change was discarded by {who} — the working copy is P34's "
                              "text again", business_id=b["id"])
    events.state(b["id"], "description")
    businesses.refresh_agent_files(db.business(b["id"]))
    return {"ok": True}


def propose(b: dict, text: str, why: str = "", who: str = "robot", run_id: str | None = None) -> dict:
    """A proposed description for the member to apply or reject (`meta.description_proposal` — the Market tab's card; Apply promotes at once)."""
    bid = b["id"]
    b = db.business(bid) or b
    rule = applies_itself(b, run_id=run_id) if who == "robot" else None
    if rule:
        return _apply_in_setup(b, text, why, run_id, rule=rule)
    held = (_same(text, working_file(b)) and not _same(text, accepted_text(b))
            and _back_to_accepted(b, "the robot proposed the working copy's change: it waits for the member as the "
                                     "proposal, and the working copy is P34's text again"))
    old = _meta(b).get("description_proposal") if isinstance(_meta(b).get("description_proposal"), dict) else {}
    same = bool(old) and _same(old.get("text"), text)
    db.merge_meta(bid, description_proposal={"text": text, "why": why or "", "at": _now(), "run_id": run_id,
                                             "by": who, **({"question": old["question"]}
                                                           if same and old.get("question") else {})})
    if old and not same:
        _proposal_moot(bid, None, withdrawn="the robot proposed a newer description")
    db.notify(bid, "info", f"The robot proposes a better business description for “{b['name']}” — review it on "
                           "the Market tab.")
    events.state(bid, "description")
    return {"ok": True, "warnings": lint(text, accepted_text(b)), "held": bool(held), "applied": False,
            "note": PROPOSAL_WORDS["waits_member" if _setup(b) or _waits_columns(b, run_id) else "waits_fitted"]}


def _waits_columns(b: dict, run_id: str | None) -> bool:
    try:
        return _schema_applies(b, None) and not _merge_job(run_id)
    except Exception:
        return False


def _same(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and a.strip() == b.strip()


APP = "the app"


def _setup(b: dict) -> bool:
    try:
        return promote_reason(b) == "setup"
    except Exception:
        return False


def _members_text(row: dict) -> bool:
    """Whether an accepted row is the member's own text: theirs or their agent's — or a clone's copy of such a text (copy_from keeps the source's `by` in `why`)."""
    return member_side(row.get("by")) or (row.get("reason") == "copied" and member_side(row.get("why")))


def _last_fit_at(bid: str) -> float:
    r = db.q1("SELECT MAX(submitted_at) t FROM fits WHERE business_id=? AND engine='p34'", (bid,))
    return float((r or {}).get("t") or 0)


def _schema_applies(b: dict, at: float | None) -> bool:
    if at is not None and float(at or 0) <= _last_fit_at(b["id"]):
        return False
    return _columns_changed(b)


def _merge_job(run_id: str | None) -> bool:
    from .market_updates import ROLE
    return bool(run_id) and ((_run(run_id) or {}).get("role") or "") == ROLE


def applies_itself(b: dict, at: float | None = None, run_id: str | None = None) -> str | None:
    if b.get("status") == "archived":
        return None
    try:
        rule = "setup" if _setup(b) else (
            "schema" if _schema_applies(b, at) and not _merge_job(run_id) else None)
    except Exception:
        return None
    if not rule:
        return None
    try:
        if _members_text(accepted(b)):
            return None
    except Exception:
        return None
    pend = _meta(b).get("p34_pending")
    if isinstance(pend, dict) and member_side(pend.get("by")):
        return None
    return rule


def _rule_words(key: str, rule: str | None) -> str:
    return PROPOSAL_WORDS.get(f"{key}_{rule}") or PROPOSAL_WORDS[key]


def _apply_in_setup(b: dict, text: str, why: str, run_id: str | None, *, proposed_at: float | None = None,
                    rule: str = "setup") -> dict:
    from . import businesses, outcome_audit
    bid = b["id"]
    run = _run(run_id)
    label = _run_label(run)
    params = businesses.sync_params_from_text(text)
    merged = {**(b.get("params") or {}), **params}
    if not params:
        text = businesses.replace_params_block(text, merged)
    if not (_same(working_file(b), text) and (b.get("description") or "") == text):
        pathlib.Path(b["folder"], WORKING).write_text(text)
        db.update_business(bid, description=text, params=merged)
        outcome_audit.note_rule(bid, b.get("params"), merged, label, member=False)
        businesses._description_changed(bid, "robot", previous=b, run_id=run_id, text=text)
    rec = on_working_changed(bid, by=label, why=why, run=run)
    if rec is not None:
        db.merge_meta(bid, p34_pending={**rec, "proposal": True})
    now = _now()
    db.merge_meta(bid, description_proposal=None,
                  description_applied={"at": now, "sig": sig(text), "why": (why or "")[:WHY_MAX], "run_id": run_id,
                                       "proposed_at": proposed_at or now, "rule": rule})
    answered = _answer_setup_questions(bid, rule)
    events.emit("supervisor", f"the robot's proposed business description was applied by itself — "
                f"{REASON_NEXT.get(rule) or REASON_NEXT['setup']}"
                + ("; it goes to P34 with the next fit" if rec is not None else "; it is P34's text already")
                + (f" (question {', '.join('#' + str(t) for t in answered)} answered by the app)" if answered else ""),
                business_id=bid)
    if rec is not None:
        db.notify(bid, "info", _rule_words("applied_bell", rule).format(name=b["name"]))
    events.state(bid, "description")
    businesses.refresh_agent_files(db.business(bid))
    return {"ok": True, "warnings": lint(text, accepted_text(b)), "held": False, "applied": True,
            "note": _rule_words("applied_note", rule), "answered": answered, "rule": rule}


def _answer_setup_questions(bid: str, rule: str = "setup") -> list[int]:
    from . import codex_runner
    out = []
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=?",
                  (bid, PROPOSAL_CATEGORY)):
        try:
            if not codex_runner.claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=0, "
                                      "updated_at=? WHERE id=? AND status='open'",
                                      (_rule_words("app_answer", rule), APP, time.time(), t["id"])):
                continue
            out.append(t["id"])
            events.state(bid, "tasks")
            _went_on({**t, "answered_by": APP}, _rule_words("app_steer", rule).format(tid=t["id"]))
        except Exception as e:
            events.emit("error", f"question #{t['id']} about the description proposal could not be closed: {e}",
                        business_id=bid)
    return out


def _applied_now(b: dict) -> bool:
    rec = _meta(b).get("description_applied")
    if not (isinstance(rec, dict) and rec.get("sig") == sig(b.get("description") or "")):
        return False
    try:
        if rec.get("rule") == "schema":
            return _schema_applies(b, float(rec.get("at") or 0))
        return float(rec.get("at") or 0) > _reworked_at(b) and _setup(b)
    except Exception:
        return False


def _applied_words(b: dict) -> str:
    """ask_category's refusal for a question about a proposal that applied itself, in its rule's words."""
    rec = _meta(b).get("description_applied")
    return _rule_words("applied", rec.get("rule") if isinstance(rec, dict) else None)


def setup_waiting(b: dict) -> dict | None:
    from . import business_change
    prop = _meta(b).get("description_proposal")
    if not isinstance(prop, dict) or not prop.get("text") or (prop.get("by") or "robot") != "robot":
        return None
    try:
        at = float(prop.get("at") or 0)
    except (TypeError, ValueError):
        at = 0.0
    rule = applies_itself(b, at=at, run_id=prop.get("run_id"))
    if not rule or business_change.overtaken(b["id"], at):
        return None
    pend = _meta(b).get("p34_pending")
    work = b.get("description") or ""
    if (isinstance(pend, dict) and float(pend.get("at") or 0) > at
            and not _same(work, prop["text"]) and not _same(work, accepted_text(b))):
        return None
    return {**prop, "rule": rule}


def apply_waiting(b: dict) -> dict | None:
    """setup_waiting's proposal applied (the state review's fix; the end of a robot's run)."""
    bid = b["id"]
    prop = setup_waiting(db.business(bid) or b)
    if not prop:
        return None
    with db._write_lock:
        cur = _meta(db.business(bid) or {}).get("description_proposal")
        if not isinstance(cur, dict) or cur.get("at") != prop.get("at") or not _same(cur.get("text"), prop["text"]):
            return None
        db.merge_meta(bid, description_proposal=None)
    return _apply_in_setup(db.business(bid) or b, prop["text"], prop.get("why") or "", prop.get("run_id"),
                           proposed_at=float(prop.get("at") or 0) or None, rule=prop["rule"])


def _back_to_accepted(b: dict, said: str) -> bool:
    from . import business_change, businesses
    acc = accepted_text(b)
    if _same(working_file(b), acc) and _same(b.get("description") or "", acc):
        return False
    pathlib.Path(b["folder"], WORKING).write_text(acc)
    new = {**(b.get("params") or {}), **businesses.sync_params_from_text(acc)}
    db.update_business(b["id"], description=acc, params=new)
    db.x("UPDATE business_changes SET base_sig=? WHERE business_id=? AND status='waiting' AND base_sig=?",
         (business_change._sig(acc), b["id"], business_change._sig(b.get("description"))))
    from . import outcome_audit
    outcome_audit.note_rule(b["id"], b.get("params"), new, "robot", member=None)
    db.merge_meta(b["id"], p34_pending=None)
    events.emit("supervisor", said, business_id=b["id"])
    events.state(b["id"], "description")
    businesses.refresh_agent_files(db.business(b["id"]))
    return True


def proposal_view(b: dict) -> dict | None:
    prop = _meta(b).get("description_proposal")
    if not isinstance(prop, dict) or not prop.get("text"):
        return None
    try:
        base = accepted_text(b)
    except Exception:
        base = b.get("description") or ""
    work = b.get("description") or ""
    note = WORDS_UI["proposal_same"] if _same(prop["text"], base) else WORDS_UI["proposal_note"]
    if not _same(work, base) and not _same(work, prop["text"]):
        note += " " + WORDS_UI["proposal_also_working"]
    q = proposal_question(b)
    return {**{k: prop.get(k) for k in ("text", "why", "at", "by", "run_id")}, "base": base,
            "title": WORDS_UI["proposal_title"], "note": note, "apply_tip": WORDS_UI["proposal_apply_tip"],
            "reject_tip": WORDS_UI["proposal_reject_tip"], "apply": WORDS_UI["proposal_apply"],
            "reject": WORDS_UI["proposal_reject"], "applied": WORDS_UI["proposal_applied"],
            "rejected": WORDS_UI["proposal_rejected"], "question": q["id"] if q else None}


def reject_proposal(b: dict, who: str) -> dict:
    try:
        decide_proposal(b["id"], False, who=who)
    except LookupError:
        pass
    return {"ok": True}


PROPOSAL_CATEGORY = "description_proposal"
APPLY_OPTION = "Apply the robot's proposed description"
KEEP_OPTION = "Keep the current description"
_DECIDES_RE = re.compile(r"\b(?:appl(?:y|ies|ied|ying)|approv\w*|accept(?:s|ed|ing)?|adopt\w*|reject\w*|declin\w*)\b|"
                         r"\b(?:use|switch to|keep|stay with|go with)\s+(?:the\s+|my\s+|your\s+|its\s+)?"
                         r"(?:proposed|pending|new|current|old|robot'?s|existing|p2p)\b", re.IGNORECASE)
_YES_NO_RE = re.compile(r"^\s*(?:yes|no)\b", re.IGNORECASE)
_ASKS_DECIDE_RE = re.compile(r"\b(?:appl(?:y|ies|ied|ying)|approv\w*|accept(?:s|ed|ing)?|adopt\w*)\b(?!\s+to\b)"
                             r"[^.?!\n]{0,80}?\bdescription\b", re.IGNORECASE)
_NAMES_PROPOSAL_RE = re.compile(r"\b(?:propos\w*|pending)\b", re.IGNORECASE)
_ABOUT_RE = re.compile(r"\bdescription\b", re.IGNORECASE)


def _decides(option: str) -> bool:
    return bool(_DECIDES_RE.search(option) or _YES_NO_RE.search(option))


PROPOSAL_WORDS = {
    "plain": "your description proposal waits for the member, and an answer to a plain (or applicability) question "
             "decides nothing (only the member's Apply does) — ask with `--proposal description`: the app adds the "
             f"options that apply it or keep the current one (“{APPLY_OPTION}” / “{KEEP_OPTION}”), and the member's "
             "answer does it",
    "with": "--proposal description asks about your proposed description: not with --vault, --outcomes or "
            "--applicability (the applicability check runs again once the member decided)",
    "where": "--proposal is the business's own question (its description): ask without --menu or --portfolio",
    "none": "no description proposal of yours waits for the member — `hcb description propose --file "
            "research/description_draft.md --why …` makes one",
    "ours": f"only the app's options decide the proposal (“{APPLY_OPTION}” / “{KEEP_OPTION}”, added for you) — "
            "leave out yours that apply, approve, accept, keep or reject it (others are yours)",
    "changed": "your description proposal changed while you asked — ask again about the one pending now",
    "asked": "The member's “{apply}” applies exactly the proposal pending now (P34 is sent it from the next fit); a "
             "newer `hcb description propose` withdraws the question.",
    "context": "The robot's proposed business description — {changes} compared with what P34 is sent now. Apply sends "
               "it to P34 from the next fit on; the Market tab shows the whole text and every change.",
    "link": "The proposed description and what it changes (Market tab)",
    "withdrawn": "Your question #{tid} about your description proposal was withdrawn — {why}. Ask about the pending "
                 "one with `hcb ask \"…\" --proposal description` if you still need the member's word.",
    "steer": {True: "The member applied your proposed business description (question #{tid}) — business_description.md "
                    "has it, and P34 is sent it from the next fit on.",
              False: "The member kept the current business description and rejected your proposal (question #{tid})."},
    "applied": "your description proposal was applied — the business is still setting up (no fit of this setup got "
               "past P34's grounding), so business_description.md has it and it goes to P34 with the next fit: there "
               "is nothing to ask the member",
    "applied_note": "Applied: the business is still setting up (no fit of this setup got past P34's grounding yet) and "
                    "the member did not write the current text, so business_description.md is your text now and it "
                    "goes to P34 with the next fit. The member is told and may discard it on the Market tab — do not "
                    "ask them about it.",
    "waits_member": "The member wrote the current description: yours waits for them as a proposal on the Market tab "
                    "(applied, it reaches P34 at the next fit).",
    "waits_fitted": "A fit of this setup got past P34's grounding: your text waits for the member as a proposal on the "
                    "Market tab (applied, it reaches P34 at the next fit — and P34 grounds it again).",
    "applied_bell": "The robot rewrote the business description of “{name}” while it sets up — it goes to P34 with the "
                    "next fit. See the change, or discard it, on the Market tab.",
    "app_answer": "Applied by the app: the business is still setting up, so the robot's proposal is the working copy "
                  "and goes to P34 with the next fit (discard it on the Market tab if it is wrong)",
    "app_steer": "Question #{tid} about your description proposal was answered by the app: the business is still "
                 "setting up, so your proposal is business_description.md now and goes to P34 with the next fit.",
    "applied_schema": "your description proposal was applied — the data columns changed since the last P34 fit (P34 "
                      "grounds the description again with them anyway), so business_description.md has it and it goes "
                      "to P34 with the next fit, together with the columns: there is nothing to ask the member",
    "applied_note_schema": "Applied: the data columns changed since the last P34 fit (P34 grounds the description "
                           "again with them anyway) and the member did not write the current text, so "
                           "business_description.md is your text now and it goes to P34 with the next fit, together "
                           "with the columns. The member is told and may discard it on the Market tab — do not ask "
                           "them about it.",
    "applied_bell_schema": "The robot rewrote the business description of “{name}” for its changed data columns — it "
                           "goes to P34 with the next fit, together with the columns. See the change, or discard it, "
                           "on the Market tab.",
    "app_answer_schema": "Applied by the app: the data columns changed since the last P34 fit, so the robot's proposal "
                         "is the working copy and goes to P34 with the next fit, together with the columns (discard it "
                         "on the Market tab if it is wrong)",
    "app_steer_schema": "Question #{tid} about your description proposal was answered by the app: the data columns "
                        "changed since the last P34 fit, so your proposal is business_description.md now and goes to "
                        "P34 with the next fit, together with the columns.",
}
MOOT = {"card_apply": "Applied on the Market tab", "card_reject": "The proposal was rejected on the Market tab"}


def _holds(b: dict, proposed: str | None, text: str | None) -> bool:
    from . import businesses
    new, acc, have = (set(businesses.replace_params_block(t or "", {}).splitlines())
                      for t in (proposed, accepted_text(b), text))
    add, gone = new - acc, acc - new
    return _same(proposed, text) or (add <= have if add else bool(gone) and not gone & have)


def in_force(b: dict) -> bool:
    from . import businesses
    prop = _meta(b).get("description_proposal")
    if not isinstance(prop, dict) or not prop.get("text"):
        return False
    text = prop["text"]
    if not businesses.sync_params_from_text(text):
        text = businesses.replace_params_block(text, b.get("params") or {})
    new, acc = ([x for x in t.splitlines() if x.strip()] for t in (text, accepted_text(b)))
    return new == acc


def decide_proposal(bid: str, apply: bool, *, question: int | None = None, who: str = caller.MEMBER) -> dict:
    from . import business_change, businesses
    with db._write_lock:
        b = db.business(bid)
        prop = _meta(b).get("description_proposal") if b else None
        if not isinstance(prop, dict) or not prop.get("text"):
            raise LookupError("no description proposal")
        if question is not None and prop.get("question") != question:
            raise LookupError(f"the robot's proposal changed since question #{question} was asked")
        late = business_change.overtaken(bid, prop.get("at")) if apply or who == APP else ""
        same = in_force(b) if late or who == APP else False
        if who == APP and not late and not same:
            return prop
        if same or late and _same(prop["text"], accepted_text(b)):
            late = business_change.WORDS["overtaken_same"]
        if apply and not late:
            businesses.set_description(bid, prop["text"], who="robot (approved by the member)", promote=True)
        elif _holds(b, prop["text"], working_file(b)) and not _same(prop["text"], accepted_text(b)):
            _back_to_accepted(b, "the robot's proposed description was "
                                 + ("put away" if late else f"rejected by {caller.third_person(who)}")
                                 + " — the working copy, which held it, is P34's text again")
        db.merge_meta(bid, description_proposal=None)
    if late:
        events.emit("supervisor", f"the robot's proposed business description is put away — {late}", business_id=bid)
    else:
        events.system(bid, f"the member {'applied' if apply else 'rejected'} the robot's proposed business description"
                           + (f" (question #{question})" if question is not None else ""))
    events.state(bid, "description")
    if question is None:
        _proposal_moot(bid, late or MOOT["card_apply" if apply else "card_reject"], who=APP if late else who)
    if late and apply:
        raise business_change.Overtaken(late)
    return prop


def _proposal_moot(bid: str, words: str | None, *, who: str = caller.MEMBER, withdrawn: str = "") -> None:
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=?",
                  (bid, PROPOSAL_CATEGORY)):
        try:
            if words is None:
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (time.time(), t["id"]))
                events.state(bid, "tasks")
                _went_on(t, PROPOSAL_WORDS["withdrawn"].format(tid=t["id"], why=withdrawn or "it is moot"))
            else:
                from . import app as _app
                _app._answer_task(t["id"], words, who=who)
        except Exception as e:
            events.emit("error", f"question #{t['id']} about the description proposal could not be closed: {e}",
                        business_id=bid)
    if words is not None:
        from . import contract
        contract.held_answers(bid, (APPLY_OPTION, KEEP_OPTION), "description", words, who)


def proposal_question(b: dict) -> dict | None:
    qid = ((_meta(b).get("description_proposal") or {}) if isinstance(_meta(b).get("description_proposal"), dict)
           else {}).get("question")
    return db.q1("SELECT * FROM tasks WHERE id=? AND list='question' AND status='open'", (qid,)) if qid else None


def tag_question(b: dict, tid: int) -> int | None:
    seen = (_meta(b).get("description_proposal") or {}).get("at")
    keep = None
    with db._write_lock:
        cur = db.business(b["id"]) or b
        prop = _meta(cur).get("description_proposal") or {}
        if prop and seen is not None and prop.get("at") == seen:
            other = prop.get("question")
            if other and other != tid and db.q1("SELECT 1 FROM tasks WHERE id=? AND status='open'", (other,)):
                keep = other
            else:
                db.merge_meta(b["id"], description_proposal={**prop, "question": tid})
                return tid
    db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (time.time(), tid))
    events.state(b["id"], "tasks")
    return keep


def ask_category(ctx: dict, b: dict, body: dict, errs: list[str]) -> str | None:
    from . import business_change
    prop = _meta(b).get("description_proposal") if isinstance(_meta(b).get("description_proposal"), dict) else None
    opts = [str(o) for o in body.get("options")] if isinstance(body.get("options"), list) else []
    flag = body.get("proposal")
    if flag != "description":
        if flag:
            return None
        said = " ".join([str(body.get("question") or ""), str(body.get("context") or ""), *opts])
        q = str(body.get("question") or "")
        if (prop or _applied_now(b)) and (
                (_ASKS_DECIDE_RE.search(q) and _NAMES_PROPOSAL_RE.search(q))
                or (_ABOUT_RE.search(said) and any(_decides(o) and _ABOUT_RE.search(o) for o in opts))):
            errs.append(PROPOSAL_WORDS["plain"] if prop else _applied_words(b))
        return None
    if body.get("vault") or body.get("outcomes") or body.get("applicability"):
        errs.append(PROPOSAL_WORDS["with"])
    elif body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
        errs.append(PROPOSAL_WORDS["where"])
    elif (not prop or not prop.get("text")) and _applied_now(b):
        errs.append(_applied_words(b))
    elif not prop or not prop.get("text"):
        errs.append(PROPOSAL_WORDS["none"])
    elif late := business_change.overtaken(b["id"], prop.get("at")):
        errs.append(late)
    elif any(_decides(o) for o in opts):
        errs.append(PROPOSAL_WORDS["ours"])
    else:
        register_hooks()
        return PROPOSAL_CATEGORY
    return None


def with_proposal_options(opts: list | None) -> list:
    """The app's Apply / Keep first, then the robot's own options (none of which decides it: ask_category)."""
    return [APPLY_OPTION, KEEP_OPTION] + list(opts or [])


def _changes(old: str, new: str) -> tuple[int, int]:
    import difflib
    added = removed = 0
    for line in difflib.unified_diff((old or "").splitlines(), (new or "").splitlines(), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def proposal_context(b: dict, context: str) -> str:
    """The question's text: the robot's context, then what the proposal changes and its reason (the whole text is on the Market tab — proposal_links)."""
    from .schemas import TASK_TEXT_MAX
    prop = _meta(b).get("description_proposal") or {}
    try:
        base = accepted_text(b)
    except Exception:
        base = b.get("description") or ""
    a, r = _changes(base, prop.get("text") or "")
    out = (context.strip() + "\n\n" if context.strip() else "") + PROPOSAL_WORDS["context"].format(
        changes=f"+{a} / −{r} lines") + (f"\nThe robot's reason: {prop['why']}" if prop.get("why") else "")
    return out[:TASK_TEXT_MAX]


def proposal_href(bid: str) -> str:
    return f"#/b/{bid}/market?show=description"


def proposal_links(b: dict, links: list | None) -> list:
    """The question's links: the proposal on the Market tab first, then the robot's own."""
    return [{"title": PROPOSAL_WORDS["link"], "url": proposal_href(b["id"])}] + [
        x for x in (links or []) if not (isinstance(x, dict) and x.get("url") == proposal_href(b["id"]))]


def _went_on(task: dict, steer: str) -> None:
    """A business at needs_user that waited on this proposal question goes on (contract._went_on's rule)."""
    from . import contract
    contract._went_on(task, steer)


def _answer_hook(task: dict, answer: str) -> bool:
    """Answers to a robot's `hcb ask --proposal description` question (the member's own: watch.answer_rule)."""
    if (task.get("category") or "") != PROPOSAL_CATEGORY or not task.get("business_id"):
        return False
    from . import business_change, contract
    words = " ".join(str(answer or "").split())
    bid, tid = task["business_id"], task.get("id")
    who = task.get("answered_by") or caller.MEMBER
    if words in MOOT.values() or who == APP:
        _went_on(task, f"Question #{tid} about your description proposal: {words.rstrip('.')}.")
        return True
    if words not in (APPLY_OPTION, KEEP_OPTION):
        return False
    if not caller.is_member(who):
        events.emit("supervisor", f"the robot's proposed description is the member's to apply — {who}'s answer to "
                                  f"question #{tid} is not acted on", business_id=bid)
        return True
    apply = words == APPLY_OPTION
    try:
        decide_proposal(bid, apply, question=tid, who=who)
    except (LookupError, business_change.Overtaken) as e:
        late, b = contract._put_away(task, e), db.business(bid)
        if apply and late:
            contract._not_applied(task, "description", late)
            return True
        if not apply and (late or b and not _meta(b).get("description_proposal")):
            _went_on(task, PROPOSAL_WORDS["steer"][False].format(tid=tid))
            return True
        events.emit("supervisor", f"question #{tid}: the robot's description proposal was not "
                                  f"{'applied' if apply else 'rejected'} — {e}", business_id=bid)
        return False
    events.emit("supervisor", f"question #{tid}: the member {'applied' if apply else 'rejected'} the robot's "
                              "proposed business description", business_id=bid)
    _went_on(task, PROPOSAL_WORDS["steer"][apply].format(tid=tid))
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)


def copy_from(src: dict, dst: dict, *, with_accepted: bool = True) -> None:
    if with_accepted:
        try:
            row = accepted(src)
            with db._write_lock:
                db.x("DELETE FROM p34_descriptions WHERE business_id=?", (dst["id"],))
                db.x("INSERT INTO p34_descriptions(business_id, sig, text, at, recorded_at, by, why, reason) "
                     "VALUES(?,?,?,?,?,?,?,?)", (dst["id"], row["sig"], row["text"], row.get("at"), _now(),
                                                 f"copied from {src['name']}"[:120], row.get("by") or "", "copied"))
            _write_file(dst, row["text"])
        except Exception as e:
            events.emit("error", f"could not copy the accepted P34 description: {e}", business_id=dst.get("id"))
    else:
        try:
            _write_file(dst, accepted(dst)["text"])
        except Exception as e:
            events.emit("error", f"could not write the clone's {FILE}: {e}", business_id=dst.get("id"))
    try:
        text = _read(pathlib.Path(src["folder"]) / SUMMARY_FILE)
        if text is not None:
            pathlib.Path(dst["folder"], SUMMARY_FILE).write_text(text)
            ms = _meta(src).get("market_summary") or {}
            db.merge_meta(dst["id"], market_summary={**ms, "sig": sig(text), "copied_from": src["name"]})
    except Exception as e:
        events.emit("error", f"could not copy the market summary: {e}", business_id=dst.get("id"))



def _summary_path(b: dict) -> pathlib.Path:
    return pathlib.Path(b["folder"]) / SUMMARY_FILE


def parse_summary(text: str) -> tuple[str, str, str]:
    lines = (text or "").replace("\r\n", "\n").strip().split("\n")
    title = ""
    if lines and re.match(r"#\s+\S", lines[0]):
        title = lines.pop(0)[1:].strip()
    rest = "\n".join(lines).strip()
    parts = re.split(r"\n\s*\n", rest, maxsplit=1)
    short = re.sub(r"\s+", " ", parts[0]).strip() if parts and parts[0] else ""
    long = parts[1].strip() if len(parts) > 1 else ""
    return title, short, long


_NUM = re.compile(r"(?<![\d.,])\d{1,3}(?:[,.\u00a0\u202f' ]\d{3})+(?:\.\d+)?(?![\d])|(?<![\d.,])\d+(?:[.,]\d+)?(?![\d])")
_CURRENCY = r"(?:[$€£¥]|US\$|\b(?:USD|EUR|GBP|CHF|JPY|CAD|AUD|dollars?|euros?|pounds?)\b)"
_MONEY_WORDS = re.compile(r"\b(?:budget|capital|bankroll|invest\w*|spend\w*|stake|commit\w*|fund(?:s|ed|ing)?|wallet|"
                          r"balance|per cycle|a cycle)\b", re.I)
MONEY_NEAR = 40
LONG_PRIVATE = 5


def _int_digits(tok: str) -> str:
    t = re.sub(r"[\u00a0\u202f' ]", "", tok)
    if re.fullmatch(r"\d{1,3}(?:[,.]\d{3})+", t):
        return re.sub(r"\D", "", t)
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+\.\d+", t):
        return re.sub(r"\D", "", t.split(".")[0])
    return re.split(r"[.,]", t)[0]


def _names_private(text: str, digits: str) -> bool:
    for line in (text or "").splitlines():
        for m in _NUM.finditer(line):
            if _int_digits(m.group(0)) != digits:
                continue
            if len(digits) >= LONG_PRIVATE:
                return True
            before, after = line[max(0, m.start() - MONEY_NEAR):m.start()], line[m.end():m.end() + MONEY_NEAR]
            if (re.search(_CURRENCY + r"\s*$", before) or re.match(r"\s*" + _CURRENCY, after)
                    or _MONEY_WORDS.search(before) or _MONEY_WORDS.search(after)):
                return True
    return False


def _private_numbers(b: dict) -> list[tuple[str, str]]:
    """(what, digits) the member keeps private: the portfolio budget and the capital per cycle (≥ 3 digits)."""
    out = []
    for what, v in (("the portfolio budget", b.get("portfolio_budget")),
                    ("the capital per cycle", (b.get("params") or {}).get("budget_per_cycle"))):
        for m in re.finditer(r"\d[\d,.]*", str(v or "")):
            digits = _int_digits(m.group(0))
            if len(digits) >= 3 and int(digits) > 0:
                out.append((what, digits))
    return out


def summary_errors(text: Any, b: dict) -> list[str]:
    """Every problem of a market summary at once."""
    if not isinstance(text, str) or not text.strip():
        return ["the market summary: markdown — an optional “# ” heading, then the card's one line (a paragraph), then "
                "the long text"]
    errs = []
    if len(text) > SUMMARY_MAX:
        errs.append(f"the market summary has {len(text):,} characters — at most {SUMMARY_MAX:,}")
    _, short, _long = parse_summary(text)
    if len(short) < SHORT_MIN:
        errs.append(f"the first paragraph (the store card's line) has {len(short)} characters — at least {SHORT_MIN}: "
                    "what this market is, in one sentence for people")
    elif len(short) > SHORT_MAX:
        errs.append(f"the first paragraph (the store card's line) has {len(short)} characters — at most {SHORT_MAX}; "
                    "the rest goes into the paragraphs after it")
    if "<!-- hcb:" in text:
        errs.append("remove the <!-- hcb:… --> comments — the app writes those itself")
    from . import secretscan
    try:
        why = secretscan.refusal(text, "the market summary", values=secretscan.own_values())
    except Exception:
        why = "the market summary could not be checked for credentials — try again"
    if why:
        errs.append(why)
    for what, digits in _private_numbers(b):
        if _names_private(text, digits):
            errs.append(f"the market summary names {what} ({digits}) — it is the member's private number and the "
                        "summary becomes public when published: leave it out")
            break
    return errs


def _draft(b: dict) -> tuple[str, str]:
    from . import businesses, markets, scheme
    m = markets.get(b["market_id"]) or {}
    row = scheme.latest(b["id"])
    sch = ((row or {}).get("doc") or {}).get("summary") or ""
    short = businesses._plain(m.get("short") or "") or businesses._plain(sch) or b.get("name") or ""
    long = (m.get("long") or "").strip()
    if sch and businesses._plain(sch) not in businesses._plain(long):
        long = (long + "\n\n" + sch).strip()
    return businesses._clip(short, SHORT_MAX), businesses._clip(long, DRAFT_LONG_MAX)


def _ms(b: dict) -> dict:
    ms = _meta(b).get("market_summary")
    return ms if isinstance(ms, dict) else {}


def _member_owned(by: Any) -> bool:
    """A summary the member (or their agent) wrote or approved: a robot's rewrite of it is a proposal."""
    return member_side(by) or str(by or "").lower().startswith("robot (approved")


def _kept_text(ms: dict) -> str | None:
    t = ms.get("text")
    return t if isinstance(t, str) and t.strip() and _member_owned(ms.get("by")) else None


def _mtime(path: pathlib.Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def summary_source(b: dict) -> dict:
    """The market summary's text and its author: {text (None: not written), by, at, recorded}."""
    path = _summary_path(b)
    text = _read(path)
    text = text if text is not None and text.strip() else None
    ms = _ms(b)
    if text is not None and ms.get("sig") == sig(text):
        return {"text": text, "by": ms.get("by") or "robot", "at": ms.get("at") or _mtime(path), "recorded": True}
    kept = _kept_text(ms)
    if kept is not None:
        return {"text": kept, "by": ms.get("by"), "at": ms.get("at"), "recorded": True}
    if text is None:
        return {"text": None, "by": "", "at": None, "recorded": False}
    return {"text": text, "by": "robot", "at": _mtime(path), "recorded": False}


def market_summary(b: dict) -> dict:
    """{short, long, at, by, draft} — the written summary (summary_source), else a draft (never published)."""
    src = summary_source(b)
    if src["text"] is not None:
        _, short, long = parse_summary(src["text"])
        return {"short": short, "long": long, "at": src["at"], "by": src["by"] or "robot", "draft": False}
    short, long = _draft(b)
    return {"short": short, "long": long, "at": None, "by": "", "draft": True}


def _summary_md(b: dict, short: str, long: str) -> str:
    return f"# {b['name']}\n\n{short}\n" + (f"\n{long}\n" if long else "")


def set_market_summary(b: dict, text: str, who: str, *, robot: bool = False, why: str = "",
                       run_id: str | None = None) -> dict:
    b = db.business(b["id"]) or b
    text = (text or "").replace("\r\n", "\n").strip() + "\n"
    errs = summary_errors(text, b)
    if errs:
        raise Invalid(errs)
    old = summary_source(b)["text"]
    if old is not None and old.strip() == text.strip() and _read(_summary_path(b)) == old:
        return {"stored": "unchanged", "note": WORDS["summary_unchanged"], "summary": market_summary(b)}
    ms = _ms(b)
    if robot and old is not None and old.strip() and _member_owned(ms.get("by")):
        db.merge_meta(b["id"], market_summary_proposal={"text": text, "why": (why or "")[:WHY_MAX], "at": _now(),
                                                        "run_id": run_id})
        db.notify(b["id"], "info", f"The robot proposes a new market summary for “{b['name']}” — review it on the "
                                   "Market tab.")
        events.state(b["id"], "market")
        return {"stored": "proposal", "note": WORDS["summary_proposed"], "summary": market_summary(b)}
    from .businesses import _put
    _put(_summary_path(b), text)
    by = "robot" if robot else who
    rec: dict[str, Any] = {"at": _now(), "by": by, "sig": sig(text), "robot": robot}
    if _member_owned(by):
        rec["text"] = text
    kv: dict[str, Any] = {"market_summary": rec}
    if not robot:
        kv["market_summary_proposal"] = None
    db.merge_meta(b["id"], **kv)
    events.emit("system", f"market summary written by {'the robot' if robot else who}"
                + (f" — {why[:200]}" if why else ""), business_id=b["id"], run_id=run_id)
    events.state(b["id"], "market")
    return {"stored": "applied", "summary": market_summary(db.business(b["id"]) or b)}


def listing(b: dict) -> dict:
    src = summary_source(b)
    if src["text"] is None:
        raise Invalid([WORDS["listing_draft"]])
    errs = summary_errors(src["text"], b)
    if errs:
        raise Invalid(errs)
    _, short, long = parse_summary(src["text"])
    return {"short": short, "long": long}


def check_summary_file(bid: str, run: dict | None = None) -> str | None:
    b = db.business(bid)
    if not b or not b.get("folder"):
        return None
    from .businesses import _put
    path = _summary_path(b)
    text = _read(path)
    text = text if text is not None and text.strip() else None
    ms = _ms(b)
    if text is not None and ms.get("sig") == sig(text):
        return None
    kept = _kept_text(ms)
    label = _run_label(run)
    if text is None:
        if kept is None:
            return None
        _put(path, kept)
        events.system(bid, f"{label} removed market_summary.md — the member's market summary was put back")
        return "restored"
    errs = summary_errors(text, b)
    if kept is not None:
        _put(path, kept)
        if not errs and text.strip() != kept.strip():
            db.merge_meta(bid, market_summary_proposal={"text": text.strip() + "\n", "at": _now(),
                                                        "why": "the robot edited market_summary.md directly",
                                                        "run_id": (run or {}).get("id")})
            db.notify(bid, "info", f"The robot proposes a new market summary for “{b['name']}” — review it on the "
                                   "Market tab.")
        events.system(bid, f"{label} wrote market_summary.md directly — the member's text stays"
                      + ("; the robot's waits as a proposal" if not errs else f"; the robot's was refused: {errs[0]}"))
        events.state(bid, "market")
        return "refused" if errs else "proposal"
    db.merge_meta(bid, market_summary={"at": _now(), "by": label, "sig": sig(text), "robot": True, "direct": True,
                                       "errors": errs[:5]})
    events.system(bid, f"{label} wrote market_summary.md directly (not with `hcb market summary`)"
                  + (f" — publishing refuses it until fixed: {'; '.join(errs[:3])}" if errs else ""))
    events.state(bid, "market")
    return "recorded"


def mark_asked(bid: str) -> None:
    db.merge_meta(bid, market_summary_asked=_now())


def refresh_line(b: dict) -> str:
    meta = _meta(b)
    if meta.get("market_summary_asked") or not market_summary(b)["draft"]:
        return ""
    return ("Also: this business has no market summary yet — write it for people (what the market is, the store "
            "card's one line first): `hcb market summary --file research/market_summary.md --why \"…\"` "
            "(skills/scheme.md). It is never sent to P34.")



def _fits_of(bid: str, accepted_sig: str) -> tuple[int, int]:
    r = db.q1("SELECT COUNT(*) n, SUM(CASE WHEN json_extract(request, '$.orchestration_mode')=? THEN 1 ELSE 0 END) m "
              "FROM fits WHERE business_id=? AND engine='p34' AND json_valid(request) AND "
              "json_extract(request, '$.accepted_sig')=?", (CODE_CACHE, bid, accepted_sig)) or {}
    return int(r.get("n") or 0), int(r.get("m") or 0)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _since_line(row: dict, n: int, m: int) -> str:
    who = who_words(row.get("by"))
    if row.get("at"):
        head = f"Unchanged since {_day(row['at'])}"
    else:
        head = f"Unchanged since before {_day(row.get('recorded_at'))}"
    parts = [head]
    if who:
        parts.append(f"by {who}")
    if n:
        parts.append(f"used by {_plural(n, 'fit')} (P34 reused its grounding on {m})")
    else:
        parts.append("not sent with a fit yet")
    return " · ".join(parts)


def _actions(member: bool = True, send: bool = True, cache: str | None = None) -> dict:
    """The waiting change's buttons — no Send while a rule sends the change with the next fit anyway."""
    out = {"discard": {"op": "discard", "label": WORDS_UI["discard"], "tip": WORDS_UI["discard_tip"],
                       "confirm_title": WORDS_UI["discard_confirm_title"], "confirm": WORDS_UI["discard_confirm"]}}
    if send:
        out = {"send": {"op": "send", "label": WORDS_UI["send"], "tip": WORDS_UI["send_tip"],
                        "confirm_title": WORDS_UI["send_confirm_title"],
                        "confirm": WORDS_UI["send_confirm"] + (f" {cache}" if cache else ""),
                        "refusal": None if member else WORDS_UI["send_agent"]}, **out}
    return out


def _cache_warning(b: dict) -> str | None:
    try:
        from . import p34_context
        return p34_context.cache_warning(b)
    except Exception:
        return None


def _cache_rule(b: dict) -> str | None:
    try:
        from . import p34_context
        return p34_context.churn_rule(b)
    except Exception:
        return None


def saved_words(b: dict, before_sig: str | None) -> str | None:
    try:
        cur = db.business(b["id"]) or b
        if not before_sig or accepted(cur)["sig"] == before_sig:
            return None
        warn = _cache_warning(cur)
        return f"Saved — P34 is sent the new text from the next fit on. {warn}" if warn else None
    except Exception:
        return None


def pending_view(b: dict, now: float | None = None) -> dict | None:
    p = pending(b)
    if p is None:
        return None
    now = now or _now()
    who = who_words(p.get("by")) or "the robot"
    when = f" {_ago(p['since'], now)}" if p.get("since") else ""
    reason = next_reason(b)
    if reason and p.get("proposal"):
        line = f"{who[0].upper()}{who[1:]} proposed this working copy{when} and it applied itself — it goes to P34 " \
               f"with the next fit: {REASON_NEXT[reason]}. Discard puts P34's text back."
    elif reason:
        line = f"{who[0].upper()}{who[1:]} changed the working copy{when} — it goes to P34 with the next fit: " \
               f"{REASON_NEXT[reason]}."
    else:
        line = (f"{who[0].upper()}{who[1:]} changed the working copy{when} — it waits: P34 gets it at the next "
                "data-columns change, or when you send it.")
    return {"title": WORDS_UI["pending_title_next" if reason else "pending_title"], "line": line,
            "since": p.get("since"), "by_label": who, "reason": reason,
            "sig": sig(b.get("description") or ""),
            "warnings_label": WORDS_UI["warnings"], "warnings": list(p.get("warnings") or [])[:WARNINGS_MAX],
            "actions": _actions(send=not reason, cache=_cache_warning(b) if not reason else None)}


def _p34_view(b: dict, now: float) -> dict:
    from . import businesses, schemas
    row = accepted(b)
    n, m = _fits_of(b["id"], row["sig"])
    params = businesses.sync_params_from_text(row["text"])
    disc = _meta(b).get("p34_discarded") if isinstance(_meta(b).get("p34_discarded"), dict) else None
    return {"title": WORDS_UI["p34_title"], "compile": WORDS_UI["p34_compile"],
            "paragraph": businesses.summary({**b, "description": row["text"]}),
            "params_label": WORDS_UI["p34_params"],
            "params": [{"key": k, "label": label, "value": str(params.get(k) or "")} for k, label, _ in schemas.PARAMS],
            "line": _since_line(row, n, m), "sig": row["sig"], "at": row.get("at"), "fits": n, "reused": m,
            "pending": pending_view(b, now),
            "discarded_line": _discarded_line(disc, now),
            "edit": {"label": WORDS_UI["p34_edit"], "tip": WORDS_UI["p34_edit_tip"]},
            "close": {"label": WORDS_UI["p34_close"], "tip": WORDS_UI["p34_close_tip"]},
            "params_save": {"label": WORDS_UI["params_save"], "tip": WORDS_UI["params_save_tip"]},
            "save": {"label": WORDS_UI["save"], "tip": WORDS_UI["save_tip"]},
            "improve": {"label": WORDS_UI["improve"], "tip": WORDS_UI["improve_tip"],
                        "placeholder": WORDS_UI["improve_placeholder"]},
            "preview": {"label": WORDS_UI["preview"], "tip": WORDS_UI["preview_tip"],
                        "back": WORDS_UI["preview_back"], "back_tip": WORDS_UI["preview_back_tip"]},
            "saved": {"params": WORDS_UI["params_saved"], "text": WORDS_UI["saved"]},
            "file": FILE}


def _discarded_line(disc: dict | None, now: float) -> str | None:
    if not disc or now - float(disc.get("at") or 0) >= 7 * 86400:
        return None
    who = who_words(caller.role(disc.get("by"))) or "someone"
    return f"{who[0].upper()}{who[1:]} discarded the robot's change {_ago(disc.get('at'), now)}."


def _summary_view(b: dict) -> dict:
    s = market_summary(b)
    meta = _meta(b)
    prop = meta.get("market_summary_proposal") if isinstance(meta.get("market_summary_proposal"), dict) else None
    src = summary_source(b)
    text = src["text"] if not s["draft"] else _summary_md(b, s["short"], s["long"])
    ms = _ms(b)
    recorded = not s["draft"] and src["text"] is not None and ms.get("sig") == sig(src["text"])
    problems = [str(x) for x in (ms.get("errors") or [])][:5] if recorded else []
    who = who_words(s["by"]) if not s["draft"] else ""
    by_label = ("" if s["draft"] else (f"Copied from {ms['copied_from']}" if recorded and ms.get("copied_from") else
                                       f"Written by {who}" if who else "Written"))
    return {"title": WORDS_UI["summary_title"], "note": WORDS_UI["summary_note"], "draft": s["draft"],
            "chip": WORDS_UI["summary_draft_chip"] if s["draft"] else WORDS_UI["summary_written_chip"],
            "chip_tip": WORDS_UI["summary_draft_tip"] if s["draft"] else "",
            "draft_line": WORDS_UI["summary_draft_line"] if s["draft"] else "",
            "short": s["short"], "long": s["long"], "at": s["at"], "by_label": by_label, "text": text or "",
            "expand_label": WORDS_UI["summary_expand"], "collapse_label": WORDS_UI["summary_collapse"],
            "problems_label": WORDS_UI["summary_problems"] if problems else "", "problems": problems,
            "short_label": WORDS_UI["summary_short_label"], "long_label": WORDS_UI["summary_long_label"],
            "hint": WORDS_UI["summary_hint"],
            "edit": {"label": WORDS_UI["summary_edit"], "tip": WORDS_UI["summary_edit_tip"]},
            "save": {"label": WORDS_UI["summary_save"], "tip": WORDS_UI["summary_save_tip"]},
            "cancel": {"label": WORDS_UI["summary_cancel"]},
            "proposal": ({"label": WORDS_UI["summary_proposal"], "why": prop.get("why") or "", "at": prop.get("at"),
                          "text": prop.get("text") or "", "old": text or "",
                          "apply": {"label": WORDS_UI["summary_apply"], "tip": WORDS_UI["summary_apply_tip"]},
                          "reject": {"label": WORDS_UI["summary_reject"], "tip": WORDS_UI["summary_reject_tip"]}}
                         if prop else None)}


def view(b: dict, now: float | None = None) -> dict:
    now = now or _now()
    b = db.business(b["id"]) or b
    return {"summary": _summary_view(b), "p34": _p34_view(b, now), "line_item_title": WORDS_UI["line_item_title"]}


def description_tab(b: dict, now: float | None = None) -> dict:
    now = now or _now()
    try:
        row = accepted(b)
        p = pending_view(b, now)
        reason = next_reason(b)
    except Exception as e:
        events.emit("error", f"the description editor's P34 words failed: {e}", business_id=b.get("id"))
        return {"title": WORDS_UI["working_title"], "banner": WORDS_UI["working_banner"], "differs": False}
    title = WORDS_UI["working_title_next"] if reason else WORDS_UI["working_title"]
    banner = WORDS_UI["working_banner_next"].format(why=REASON_NEXT[reason]) if reason else WORDS_UI["working_banner"]
    return {"title": title, "banner": banner, "differs": p is not None,
            "accepted_title": WORDS_UI["accepted_title"], "accepted_note": WORDS_UI["accepted_note"],
            "accepted_text": row["text"] if p is not None else None, "pending": p,
            "line": _since_line(row, *_fits_of(b["id"], row["sig"])),
            "cache_warning": _cache_warning(b)}


def attempt_words(req: Any, engine: str | None = None) -> tuple[str, str]:
    req = db.jload(req, None) if isinstance(req, str) else req
    if engine not in (None, "p34") or not isinstance(req, dict) or not req.get("description_sig"):
        return "", ""
    def flag(k: str) -> bool | None:
        v = req.get(k)
        return None if v is None else bool(v)

    mode = req.get("orchestration_mode")
    reused = mode == CODE_CACHE
    same, acc_same = flag("description_same"), flag("accepted_same")
    who = who_words(req.get("description_by")) or "the robot"
    if same is None:
        head, short = "P34 description: the first fit with it recorded", "first recorded"
        tail = "P34 reused an earlier grounding" if reused else "P34 grounded it"
    elif same:
        head, short = "P34 description: same as the previous fit", "same as before"
        tail = ("P34 reused its grounding" if reused else "P34 grounded it again (its data columns changed)"
                if flag("schema_same") is False else "P34 grounded it again (P34 did not reuse it)")
    else:
        if acc_same:
            head, short = "P34 description: the decision line item or the history note changed", "line item changed"
        else:
            head, short = f"P34 description: changed by {who}", "changed"
            if flag("schema_same") is False:
                head, short = head + " together with the data columns", "changed with the data columns"
        tail = "P34 reused an earlier grounding" if reused else "P34 grounded it again"
    return f"description {short} — {'grounding reused' if reused else 'grounded'}", f"{head} — {tail}"


def robot_view(b: dict) -> dict:
    row = accepted(b)
    meta = _meta(b)
    p = pending(b)
    disc = meta.get("p34_discarded") if isinstance(meta.get("p34_discarded"), dict) else None
    out = {"file": FILE, "sig": row["sig"], "since": _utc(row.get("at")) or f"before {_day(row.get('recorded_at'))}",
           "by": who_words(row.get("by")) or "carried over", "rule": WORDS["robot_rule"]}
    cache = _cache_rule(b)
    if cache:
        out["rule"] += " " + cache
    if p is not None:
        out["waiting"] = {"since": _utc(p.get("since")), "by": who_words(p.get("by")) or "a robot",
                          "warnings": list(p.get("warnings") or [])[:WARNINGS_MAX], "note": pending_words(b)}
    if disc and _now() - float(disc.get("at") or 0) < 7 * 86400:
        out["discarded"] = (f"{caller.third_person(disc.get('by'))} discarded the description edit of "
                            f"{_utc(disc.get('since')) or 'earlier'} at {_utc(disc.get('at'))}")
    s = market_summary(b)
    out["market_summary"] = ("not written yet — `hcb market summary --file research/market_summary.md --why \"…\"` "
                             "(skills/scheme.md)" if s["draft"] else
                             f"written {_utc(s['at'])} by {who_words(s['by']) or 'the robot'}")
    return out


def agents_line(b: dict) -> str:
    import textwrap
    text = ("- `business_description.md` — the working copy (you and the member edit it: `hcb param set` for its "
            "`## Parameters`, `hcb description propose --file research/description_draft.md` for the rest — a whole draft, "
            "never this file). P34 is sent `research/P34_DESCRIPTION.md` "
            "(the app's — never edit it): change the economics or the data dictionary only, never relative times, "
            "menu ids or counts; your edits reach P34 with the next fit during setup, later at a data-columns change "
            "or when the member sends them. `market_summary.md` is for people (the store card), never P34 — write it "
            "only with `hcb market summary`.")
    try:
        p = pending(b)
        disc = _meta(b).get("p34_discarded") if isinstance(_meta(b).get("p34_discarded"), dict) else None
        if p is not None:
            r = next_reason(b)
            text += (f" Now: the edit of {_utc(p.get('since')) or 'earlier'} goes to P34 with the next fit "
                     f"({REASON_NEXT[r]})." if r else
                     f" Now: an edit of {_utc(p.get('since')) or 'earlier'} waits for the member.")
        elif disc and _now() - float(disc.get("at") or 0) < 7 * 86400:
            text += (f" Now: {caller.third_person(disc.get('by'))} discarded the edit of "
                     f"{_utc(disc.get('since')) or 'earlier'}.")
    except Exception:
        pass
    return textwrap.fill(text, width=115, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False)


def dossier_lines(b: dict) -> str:
    row = accepted(b)
    p = pending(b)
    out = [f"- P34 is sent `{FILE}` (sig {row['sig']}, since {_utc(row.get('at')) or 'before ' + _day(row['recorded_at'])}"
           f"{', by ' + who_words(row.get('by')) if who_words(row.get('by')) else ''}) — plus the decision line item "
           "and the history note."]
    if p is not None:
        r = next_reason(b)
        out.append(f"- The working copy `{WORKING}` differs since {_utc(p.get('since')) or 'earlier'} "
                   + (f"(a robot's change that goes to P34 with the next fit: {REASON_NEXT[r]}): P34 compiled the "
                      "accepted text so far, not the working copy." if r else
                      "(a robot's change that waits for the member or the next data-columns change): P34 compiled the "
                      "accepted text, not the working copy."))
    else:
        out.append(f"- The working copy `{WORKING}` is the same text.")
    return "\n".join(out)



def _stage_i(b: dict) -> int:
    from .prompts import STAGES
    return STAGES.index(b["stage"]) if b.get("stage") in STAGES else 0


def screen(b: dict, now: float | None = None) -> dict | None:
    if not b.get("started"):
        return None
    now = now or _now()
    row = accepted(b)
    p = pending(b)
    changes = (db.q1("SELECT COUNT(*) n FROM p34_descriptions WHERE business_id=? AND recorded_at>=? AND reason NOT IN "
                     f"({_CHURN_NOT_IN})", (b["id"], now - CHURN_DAYS * 86400)) or {}).get("n") or 0
    fits_since = 0
    if p is not None and p.get("since"):
        fits_since = (db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND engine='p34' AND submitted_at>=?",
                            (b["id"], float(p["since"]))) or {}).get("n") or 0
    s = market_summary(b)
    inv = _invalidations(b, now - CHURN_DAYS * 86400)
    prop = _meta(b).get("description_proposal") if isinstance(_meta(b).get("description_proposal"), dict) else None
    applied = _meta(b).get("description_applied") if isinstance(_meta(b).get("description_applied"), dict) else None
    return {"sig": row["sig"], "at": _utc(row.get("at")) or None, "by": who_words(row.get("by")),
            **({"proposal": {"since": _utc(prop.get("at")),
                             "applies_itself": bool(applies_itself(b, at=prop.get("at"), run_id=prop.get("run_id")))}}
               if prop else {}),
            **({"applied_in_setup": _utc(applied.get("at")), "applied_rule": applied.get("rule") or "setup"}
               if applied else {}),
            "line": _since_line(row, *_fits_of(b["id"], row["sig"])), "changes_7d": int(changes),
            **({"context_rebuilds_7d": inv} if inv else {}),
            "pending": ({"since": _utc(p.get("since")), "by": who_words(p.get("by")), "warnings": len(p.get(
                "warnings") or []), "fits_since": int(fits_since)} if p else None),
            "market_summary": {"draft": s["draft"], "at": _utc(s["at"]) or None,
                               "proposal": bool(_meta(b).get("market_summary_proposal"))}}


def _invalidations(b: dict, since: float) -> dict:
    try:
        from . import p34_context
        return p34_context.invalidations(b, since)
    except Exception:
        return {}


def _invalidation_words(inv: dict) -> str:
    from . import p34_context
    return p34_context.invalidation_words(inv)


def _left_discover_at(b: dict) -> float:
    meta = _meta(b)
    return max([0.0, *(float(s.get("at") or 0) for s in meta.get("stage_history") or []
                       if isinstance(s, dict) and s.get("from") == "discover")])


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    if b.get("status") == "archived" or not b.get("started"):
        return out
    rows = db.q("SELECT recorded_at, by, reason FROM p34_descriptions WHERE business_id=? AND recorded_at>=? AND "
                f"reason NOT IN ({_CHURN_NOT_IN}) ORDER BY seq", (b["id"], now - CHURN_DAYS * 86400))
    inv = _invalidations(b, now - CHURN_DAYS * 86400)
    if len(rows) >= CHURN_CHANGES:
        out.append({"check": "p34_description_churn",
                    "problem": f"P34's business description changed {len(rows)} times in {CHURN_DAYS} days — each "
                               "change is a full grounding at P34 (cost, time, a new compile of the economics)",
                    "evidence": "; ".join(f"{_utc(r['recorded_at'])} {REASON_LOG.get(r['reason'], r['reason'])}"
                                          + (f" ({who_words(r['by'])})" if who_words(r["by"]) else "")
                                          for r in rows[-6:]) + (f"; P34's kept context was rebuilt for "
                                                                 f"{_invalidation_words(inv)}" if inv else ""),
                    "fix": "none — reported: look at what keeps changing (the Market tab's P34 card); the robots' "
                           "edits wait unless a rule sends them",
                    "applied": False})
    if sum(inv.values()) >= CHURN_CHANGES:
        out.append({"check": "p34_context_churn",
                    "problem": f"P34's kept context was dropped {sum(inv.values())} times in {CHURN_DAYS} days by "
                               "changes of what it was built from — each one a full fit (slower and dearer) instead "
                               "of a menu-only one",
                    "evidence": f"rebuilt for {_invalidation_words(inv)} (the menus' P34 context decisions)",
                    "fix": "none — reported: keep the description, the decision line item, the fit data amount and "
                           "the data's columns stable; a refresh hours before a menu brings new data in",
                    "applied": False})
    p = pending(b)
    if p is not None and p.get("since") and now - float(p["since"]) > PENDING_REPORT_S:
        n = (db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND engine='p34' AND submitted_at>=?",
                   (b["id"], float(p["since"]))) or {}).get("n") or 0
        if n:
            out.append({"check": "p34_description_waiting",
                        "problem": "A robot's change of the P34 description has waited over 7 days while P34 fits ran "
                                   "on the old text",
                        "evidence": f"waiting since {_utc(p['since'])} (by {who_words(p.get('by')) or 'a robot'}); "
                                    f"{n} P34 fits since",
                        "fix": "none — reported: the member sends it (“Send to P34 now”) or discards it on the Market "
                               "tab",
                        "applied": False})
    if _stage_i(b) > 1 and market_summary(b)["draft"]:
        since = _left_discover_at(b) or float(b.get("created_at") or now)
        if now - since > SUMMARY_MISSING_S:
            out.append({"check": "market_summary_missing",
                        "problem": "The business is past Discover without a market summary (the text for people the "
                                   "store card shows) — publishing waits for it",
                        "evidence": f"no {SUMMARY_FILE}; past Discover since {_ago(since, now) or 'long ago'}",
                        "fix": "none — reported: the daily data-status robot is asked once to write it; the member can "
                               "write it on the Market tab",
                        "applied": False})
    return out



def _cmd_send(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["send_script"])
    why = str((body or {}).get("why") or "").strip()
    if len(why) < 10:
        raise Bad(WORDS["why"])
    try:
        out = send(b, who="the robot", why=why[:WHY_MAX], robot=True)
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"description sent to P34 now — {why[:200]}")
    cache = _cache_warning(b)
    return {**out, "note": "P34 reads business_description.md from the next fit on; it grounds it once."
            + (f" {cache}" if cache else ""), "warnings": lint(working_file(b) or "", None)[:WARNINGS_MAX]}


def _cmd_summary(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    body = body or {}
    try:
        out = set_market_summary(b, body.get("text") or "", "robot", robot=True, why=str(body.get("why") or ""),
                                 run_id=ctx.get("run_id"))
    except Invalid as e:
        _emit(ctx, "error", "market summary rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"market summary {out['stored']}")
    return {"ok": True, "stored": out["stored"], "note": out.get("note") or "The Market tab shows it; the store card "
                                                                              "uses it when the member publishes."}


def register_agent_commands() -> None:
    """`hcb description send --why` and `hcb market summary --file F --why` (app.py calls it once)."""
    from .agent_api import handler
    for name, fn in (("description_send", _cmd_send), ("market_summary", _cmd_summary)):
        handler(name)(fn)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/descriptions")
def get_descriptions(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/market-summary")
def put_market_summary(bid: str, body: dict = Body(...), request: Request = None):
    """The member's (or their agent's) market summary {text} — prose for people: either may write it."""
    b = _biz(bid)
    text = (body or {}).get("text")
    try:
        out = set_market_summary(b, text if isinstance(text, str) else "", caller.label(request))
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    said = WORDS["summary_unchanged"] if out["stored"] == "unchanged" else WORDS["summary_saved"]
    return {"ok": True, "stored": out["stored"], "said": said, **view(db.business(bid))}


@router.post("/api/businesses/{bid}/market-summary/proposal")
def post_summary_proposal(bid: str, body: dict = Body(default={}), request: Request = None):
    """Apply or reject the robot's proposed market summary {apply: bool} (the member or their agent)."""
    b = _biz(bid)
    prop = _meta(b).get("market_summary_proposal")
    if not isinstance(prop, dict):
        raise HTTPException(404, WORDS["not_found"])
    if (body or {}).get("apply"):
        try:
            from .businesses import _put
            errs = summary_errors(prop.get("text") or "", b)
            if errs:
                raise Invalid(errs)
            _put(_summary_path(b), prop["text"])
            db.merge_meta(bid, market_summary={"at": _now(), "by": "robot (approved by the member)",
                                               "sig": sig(prop["text"]), "robot": True, "approved_by":
                                               caller.label(request), "text": prop["text"]},
                          market_summary_proposal=None)
        except Invalid as e:
            raise HTTPException(422, {"errors": e.errors}) from None
        said = WORDS["summary_applied"]
    else:
        db.merge_meta(bid, market_summary_proposal=None)
        said = WORDS["summary_rejected"]
    events.state(bid, "market")
    return {"ok": True, "said": said, **view(db.business(bid))}


@router.post("/api/businesses/{bid}/p34-description/send")
def post_send(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent_send"])
    shown = (body or {}).get("sig")
    try:
        send(b, who=c["label"], why=str((body or {}).get("why") or "")[:WHY_MAX],
             shown=shown if isinstance(shown, str) else None)
    except Invalid as e:
        raise HTTPException(409, e.errors[0]) from None
    from . import businesses
    businesses.refresh_agent_files(db.business(bid))
    return {"ok": True, "said": WORDS["sent"], **view(db.business(bid))}


@router.post("/api/businesses/{bid}/p34-description/discard")
def post_discard(bid: str, request: Request = None):
    b = _biz(bid)
    try:
        discard(b, who=caller.label(request))
    except Invalid as e:
        raise HTTPException(409, e.errors[0]) from None
    return {"ok": True, "said": WORDS["discarded"], **view(db.business(bid))}
