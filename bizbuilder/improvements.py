from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, prompts, secretscan, support

router = APIRouter()

AREAS = {
    "setup": ("Setting up a market", "Defining a market and its business: the setup guide, its tools and checks"),
    "robots": ("The robots' behaviour", "What the robots do or fail to do — discovery, data, menus, questions"),
    "agent_api": ("The agent API", "The app's HTTP API and the guides your own agent reads"),
    "docs": ("Docs and guides", "Something missing, unclear or wrong in the documentation"),
    "p34": ("P34", "The P34 decision model: its fits, its answers, its docs"),
    "data": ("Data collection", "Collectors, data sources and the P34 tables"),
    "ui": ("The app's screens", "Pages, buttons and words in Business Builder"),
    "market_kit": ("A market kit", "A market's published kit: its skills, definitions and examples"),
    "other": ("Something else", "Anything no other area covers"),
}
IMPACTS = {
    "low": ("Low — a nice-to-have", "It would help; nothing waits for it"),
    "normal": ("Normal", "It costs time or attention now and then"),
    "high": ("High — it blocks work or costs money", "Work stops, or money or a trade is at stake, until it changes"),
}
SEVERITY = {"low": "low", "normal": "normal", "high": "high"}
STATUSES = ("draft", "queued", "sent", "failed", "discarded")
SENDABLE = ("draft", "queued", "failed")
CATEGORY, FALLBACK_CATEGORY = "improvement", "feature"
TITLE_MIN, TITLE_MAX = 8, 160
TEXT_MIN, TEXT_MAX = 20, 6_000
EVIDENCE_MAX = COMMENT_MAX = 6_000
DUPLICATE_DAYS = 14
SEND, DAILY = "improvements_send", "improvements_daily"
SETTINGS = (SEND, DAILY)
DAILY_DEFAULT, DAILY_MAX = 5, 50
RETRY_S = (600, 1200, 2400, 3600)
GIVE_UP_S = 86_400
STUCK_S = 3_600
AGENT_SEND_GAP_S = 600
AGENT_COMMENT_GAP_S = 600
AGENT_COMMENTS_DAILY = 10
EMAIL_BODY_MAX = 1_500
FIELDS = ("title", "problem", "proposal", "evidence", "area", "impact", "business_id")
MEMBER_FIELDS = ("email", "name")
EMAIL_RE = re.compile(r"^[^@\s<>\"'(),;:]+@[^@\s<>\"'(),;:]+\.[^@\s<>\"'(),;:]+$")
MEMBER, UNNAMED = caller.MEMBER, caller.UNNAMED
KIND_LABEL = "Improvement proposal"

db.register_schema("""
CREATE TABLE IF NOT EXISTS improvements (
  id TEXT PRIMARY KEY,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  business_id TEXT,
  source TEXT NOT NULL DEFAULT 'member',
  by TEXT NOT NULL DEFAULT 'the member',
  area TEXT NOT NULL DEFAULT 'other',
  impact TEXT NOT NULL DEFAULT 'normal',
  title TEXT NOT NULL,
  problem TEXT NOT NULL,
  proposal TEXT NOT NULL,
  evidence TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'draft',
  ticket_id TEXT,
  category_sent TEXT,
  error TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  last_attempt_at REAL,
  sent_at REAL,
  title_key TEXT NOT NULL DEFAULT '',
  hold TEXT,
  queued_at REAL,
  notified_at REAL,
  maybe_at REAL

);
CREATE INDEX IF NOT EXISTS improvements_status ON improvements(status, created_at);
CREATE INDEX IF NOT EXISTS improvements_title ON improvements(title_key, created_at);
CREATE INDEX IF NOT EXISTS improvements_ticket ON improvements(ticket_id);
CREATE TABLE IF NOT EXISTS improvement_comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  improvement_id TEXT NOT NULL,
  at REAL NOT NULL,
  by TEXT NOT NULL,
  agent INTEGER NOT NULL DEFAULT 0,
  sent INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS improvement_comments_agent ON improvement_comments(agent, at);
CREATE INDEX IF NOT EXISTS improvement_comments_of ON improvement_comments(improvement_id, at);
""")

_lock = threading.Lock()
_send_lock = threading.Lock()



def _row(iid: str) -> dict | None:
    return db.q1("SELECT * FROM improvements WHERE id=?", (iid,))


def _get(iid: str) -> dict:
    row = _row(iid)
    if not row:
        raise HTTPException(404, f"no improvement proposal {iid} on this install (GET improvements lists them)")
    return row


def _set(iid: str, **fields: Any) -> dict:
    if fields.get("status") not in (None, "failed"):
        fields.setdefault("notified_at", None)
    fields["updated_at"] = time.time()
    db.update("improvements", "id", iid, fields)
    return _row(iid)


def title_key(title: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", (title or "").lower()).split())


def send_at_once() -> bool:
    return db.get_setting(SEND, True) is not False


def daily_limit() -> int:
    try:
        v = int(db.get_setting(DAILY, DAILY_DEFAULT))
    except (TypeError, ValueError):
        v = DAILY_DEFAULT
    return max(0, min(DAILY_MAX, v))


def _agent_used(now: float) -> int:
    return db.q1("SELECT COUNT(*) n FROM improvements WHERE source='agent' AND created_at>?", (now - 86400,))["n"]


def is_agent(who: str) -> bool:
    return who != MEMBER


def _by_label(by: str) -> str:
    return "You" if not is_agent(by) else by[:1].upper() + by[1:]


def _by_hyperc(by: str) -> str:
    return caller.third_person(by)


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "—"


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def next_try_at(row: dict) -> float | None:
    if row["status"] != "queued":
        return None
    n = int(row["attempts"] or 0)
    if n <= 0 or not row["last_attempt_at"]:
        return float(row["created_at"])
    return float(row["last_attempt_at"]) + RETRY_S[min(n, len(RETRY_S)) - 1]


def give_up_at(row: dict) -> float | None:
    return float(row["queued_at"]) + GIVE_UP_S if row["status"] == "queued" and row["queued_at"] else None



HELD = "a secret saved on this install (your P34 or DeepSeek key, a vault entry, the workspace link)"
SECRET_WORDS = {"vault": HELD}
SECRET_FIX = ("remove it: nothing was sent or kept (a secret is refused, never redacted) — write a placeholder where "
              "the value was (e.g. token=<token>) and send it again")


def _secret_errors(fields: dict[str, str], values: list[str]) -> list[str]:
    out = []
    for name, text in fields.items():
        hits = secretscan.find(text, values=values)
        if hits:
            more = f" (and {len(hits) - 1} more there)" if len(hits) > 1 else ""
            out.append(f"{secretscan.words(hits[0], name, kinds=SECRET_WORDS)}{more} — {SECRET_FIX}")
    return out


def held(text: str, values: list[str] | None = None) -> bool:
    return any(h["kind"] == "vault" for h in secretscan.find(text, values=values))



TICKET_STATUS = {
    "open": ("Sent — HyperC has it", "HyperC has your proposal and answers in its thread (and by email)"),
    "waiting_on_member": ("HyperC asked you", "HyperC asked something about it — open the thread and reply"),
    "answered": ("HyperC answered", "HyperC answered — open the thread to read it, and reply if you need to"),
    "closed": ("Closed at HyperC", "HyperC closed it — reply in the thread to reopen it"),
}
ACTIONS = {
    "send": ("Send to HyperC", "Send it to the HyperC team now — they are notified by email"),
    "send_now": ("Send now", "Try to send it now instead of waiting for the next automatic try"),
    "send_again": ("Send again", "Try to send it to HyperC again"),
    "discard": ("Discard", "Withdraw it: it is never sent (asks to confirm)"),
    "thread": ("Open the thread", "Read HyperC's answers and reply — the proposal is a support ticket now"),
}


def _status_words(row: dict, ticket: dict | None) -> tuple[str, str]:
    """(label, tip) of a proposal's status — a sent one's says where its ticket stands at HyperC."""
    st = row["status"]
    if st == "draft" and row["hold"] == "email":
        return "Needs your email", "Without a P34 account HyperC answers by email: give your address, then press Send"
    if st == "draft":
        return "Waits for your OK", "Your agent proposed it; it goes to HyperC only when you press Send"
    if st == "queued":
        return "Waiting to be sent", "HyperC could not be reached; the app tries again by itself for 24 hours"
    if st == "failed" and _leak(row):
        return "Not sent", "It holds a secret: discard it and propose it again without it"
    if st == "failed" and row["maybe_at"]:
        return ("Not confirmed", "HyperC may have received it — look for its answer (your email, your tickets) "
                                 "before sending it again")
    if st == "failed":
        return "Not sent", f"Send tries again, or email it to {support.SUPPORT_EMAIL}"
    if st == "discarded":
        return "Discarded", "Withdrawn before it was sent — HyperC never saw it"
    return TICKET_STATUS.get((ticket or {}).get("status") or "open", TICKET_STATUS["open"])


def _state(row: dict) -> str:
    st = row["status"]
    if st == "draft":
        return "waiting for the member's email address" if row["hold"] == "email" else "waiting for the member's OK"
    return {"queued": "waiting to be sent (HyperC could not be reached)", "sent": f"sent as ticket {row['ticket_id']}",
            "failed": "not sent", "discarded": "discarded"}.get(st, st)


def _reason(row: dict) -> str | None:
    """Why a proposal waits or was not sent, in one sentence (None when nothing is in the way)."""
    st, err = row["status"], (row["error"] or "").strip().rstrip(".")
    if st == "draft" and row["hold"] == "email":
        return ("Give your email address to send it — without a P34 account HyperC answers you by email (Send asks "
                "for it).")
    if st == "draft" and send_at_once():
        return ("Your agent wrote it while its proposals waited for your OK: it goes to HyperC when you press Send. "
                "New proposals from your agents go at once now.")
    if st == "draft":
        return ("It waits for your OK: proposals from your agents go to HyperC only when you press Send (Settings → "
                "Improvement proposals to HyperC).")
    if st == "queued":
        return (f"Not sent yet — {err or 'HyperC did not answer'}. The app tries again by itself — after 10 minutes, "
                "then less often — for 24 hours.")
    if st == "failed":
        return f"{err or 'It was not sent'}."
    return None


def _email_body(row: dict) -> str:
    parts = [("Proposal", row["proposal"]), ("Problem", row["problem"]), ("Evidence", row["evidence"] or "None given.")]
    tail = (f"— Improvement proposal {row['id']} in Business Builder (Support → Improvement proposals), proposed by "
            f"{_by_hyperc(row['by'])}.")
    skeleton = "\n\n".join([row["title"], *(f"{name}:\n" for name, _ in parts), tail])
    room = max(120, EMAIL_BODY_MAX - len(skeleton))
    need = [len(" ".join(text.split())) for _, text in parts]
    give = [min(n, int(room * share)) for n, share in zip(need, (0.5, 0.33, 0.17))]
    spare = room - sum(give)
    for i, n in enumerate(need):
        more = min(spare, n - give[i])
        give[i], spare = give[i] + more, spare - more
    return "\n\n".join([row["title"], *(f"{name}:\n{_clip(text, max(give[i], 2))}" for i, (name, text)
                                         in enumerate(parts)), tail])


def _email(row: dict, secrets_: list[str] | None = None) -> dict | None:
    subject, body = f"[Business Builder] {_ticket(row)['subject']}", _email_body(row)
    if held(subject + "\n" + body, secrets_):
        return None
    return {"to": support.SUPPORT_EMAIL, "subject": subject, "body": body, "label": "Email it instead",
            "tip": f"Open a ready email to {support.SUPPORT_EMAIL} with this proposal in your own mail program"}


def _actions(row: dict) -> list[dict]:
    keys = {"draft": ["send", "discard"], "queued": ["send_now", "discard"], "failed": ["send_again", "discard"],
            "sent": ["thread"]}.get(row["status"], [])
    return [{"key": k, "label": ACTIONS[k][0], "tip": ACTIONS[k][1]} for k in keys]


def _ticket_view(row: dict, t: dict | None, label: str) -> dict | None:
    """A sent proposal's ticket as this install last saw it (support's own table — no hub call)."""
    if not row["ticket_id"]:
        return None
    t = t or {}
    return {"id": row["ticket_id"], "status": t.get("status"), "status_label": label,
            "unread": int(t.get("member_unread") or 0), "last_reply": t.get("last_reply"),
            "last_staff_at": t.get("last_staff_at"), "link": f"#/support?ticket={row['ticket_id']}"}


def view(row: dict, secrets_: list[str] | None = None) -> dict:
    t = support._row(row["ticket_id"]) if row["ticket_id"] else None
    b = db.business(row["business_id"]) if row["business_id"] else None
    label, tip = _status_words(row, t)
    out = {k: row[k] for k in ("id", "title", "problem", "proposal", "evidence", "area", "impact", "source", "by",
                               "business_id", "status", "ticket_id", "category_sent", "attempts", "created_at",
                               "updated_at", "last_attempt_at", "sent_at")}
    out.update({
        "area_label": AREAS.get(row["area"], (row["area"],))[0],
        "impact_label": IMPACTS.get(row["impact"], (row["impact"],))[0],
        "by_label": _by_label(row["by"]), "business_name": b["name"] if b else None,
        "status_label": label, "status_tip": tip, "reason": _reason(row),
        "waits_for": row["hold"] if row["status"] == "draft" else None,
        "next_try_at": next_try_at(row), "give_up_at": give_up_at(row),
        "ticket": _ticket_view(row, t, label), "actions": _actions(row),
        "email": _email(row, secrets_) if row["status"] in ("queued", "failed") else None,
    })
    return out


def _say(what: str, row: dict, *, agent: bool = False, outcome: str = "") -> str:
    title, by = row["title"], _by_label(row["by"])
    from_agent = row["source"] == "agent"
    whose = f"{by}'s" if from_agent else "Your"
    if what == "proposed":
        return f"Improvement proposal “{title}” ({row['id']}) by {row['by']} — {outcome or _state(row)}"
    if what == "sent":
        return (f"{by} sent an improvement proposal to HyperC: “{title}” — HyperC's answer will show in Support."
                if from_agent else f"Your improvement proposal “{title}” was sent to HyperC.")
    if what == "reached":
        return (f"{whose} improvement proposal “{title}” reached HyperC after waiting for the hub — the answer "
                "will show in Support.")
    if what == "draft":
        return (f"{by} proposed an improvement to HyperC: “{title}” — it waits in Support for your OK (Send or "
                "Discard).")
    if what == "draft_email":
        return (f"{by} proposed an improvement to HyperC: “{title}” — give your email in Support to send it "
                "(without a P34 account HyperC answers by email).")
    if what == "failed" and row["maybe_at"]:
        return (f"{whose} improvement proposal “{title}” may not have reached HyperC: "
                f"{(row['error'] or 'no answer').rstrip('.')}. It is kept in Support → Improvement proposals.")
    if what == "failed":
        head = (f"{whose} improvement proposal “{title}” was not sent to HyperC: "
                f"{(row['error'] or 'no reason given').rstrip('.')}.")
        if _leak(row):
            return head
        return (f"{head} It is kept in Support → Improvement proposals: Send tries again, or email it to "
                f"{support.SUPPORT_EMAIL} (a ready email is there).")
    if what == "comment_sent":
        return f"Added to its ticket at HyperC ({row['ticket_id']}); HyperC is notified by email."
    if what == "comment_kept":
        return "Added to its evidence: it goes to HyperC with the proposal."
    st, err = row["status"], (row["error"] or "no reason given").rstrip(".")
    if st == "sent":
        fallback = (" (as a feature request: this HyperC hub does not know improvement proposals yet)"
                    if row["category_sent"] == FALLBACK_CATEGORY else "")
        return (f"Sent to HyperC as ticket {row['ticket_id']}{fallback}. HyperC's answer comes back in "
                f"GET improvements/{row['id']} and in the member's Support page." if agent else
                f"Sent to HyperC{fallback} — they are notified by email; their answer comes back here and by email.")
    if st == "queued":
        return (f"Not sent yet — {row['error'] or 'HyperC did not answer'}. The app sends it by itself as soon as it "
                "can — for 24 hours, then it says so in Support.")
    if st == "draft" and row["hold"] == "email":
        return ("Kept as a draft: without a P34 account HyperC answers by email — the member gives their address in "
                "Support and presses Send." if agent else
                "Kept as a draft: give your email address and press Send — without a P34 account HyperC answers by "
                "email.")
    if st == "draft":
        return ("Kept as a draft: on this install the member sends proposals from agents themselves (Support → "
                "Improvement proposals → Send). The member was told.")
    if st == "failed" and _leak(row):
        return f"Not sent: {err}."
    if st == "failed" and row["maybe_at"]:
        return f"Not confirmed: {err}."
    if st == "failed":
        return f"Not sent: {err}. It is kept in Support: Send tries again, or email it to {support.SUPPORT_EMAIL}."
    return "Discarded: it was never sent to HyperC."


def _gave_up(err: str, maybe: bool = False) -> str:
    return (f"HyperC could not be reached for 24 hours (the last try: {err.rstrip('.') or 'no answer'}) — the app "
            "stopped trying" + (". HyperC may have received it all the same: look among your tickets in Support "
                                "before sending it again" if maybe else ""))


def _maybe(err: str) -> str:
    """A keyed try the hub may have stored: queued, looked for before the next try sends it."""
    return (f"{err.rstrip('.') or 'no answer'} — HyperC may have received it: before sending it again the app looks "
            "for it among your tickets")


def _maybe_keyless(err: str) -> str:
    """A keyless try the hub may have stored: the app cannot look, so it does not send it again by itself."""
    return (f"HyperC may have received it — check your email: HyperC answers there. The app did not hear back "
            f"({err.rstrip('.') or 'no answer'}) and cannot look without a P34 account, so it does not send it again by "
            "itself — Send does, if no answer comes")


def _refused(detail: Any) -> str:
    return f"HyperC refused it — {str(detail or 'no reason given').rstrip('.')}"


def _leaked() -> str:
    return (f"It holds {HELD} — one saved after the proposal was written matches its text. Nothing was sent: "
            "discard it and propose it again without it")


def _leak(row: dict) -> bool:
    return row["status"] == "failed" and (row["error"] or "") == _leaked()


def badge_tip(unread: int, drafts: int) -> str:
    parts = []
    if unread:
        parts.append(f"{unread} ticket{'s' if unread != 1 else ''} with a new reply from HyperC")
    if drafts:
        parts.append(f"{drafts} improvement proposal{'s' if drafts != 1 else ''} waiting for you (Send or Discard)")
    return " · ".join(parts)


def send_mode() -> dict:
    on = send_at_once()
    return {"mode": "at_once" if on else "review",
            "text": ("Your agents' proposals go to HyperC at once." if on else
                     "Your agents' proposals wait here for your OK (Send or Discard)."),
            "tip": ("Change it in Settings → Improvement proposals to HyperC. It holds back agents that follow their "
                    "guide — it is not a lock: whoever holds your workspace link can act as you.")}


def limits() -> dict:
    now = time.time()
    n, used = daily_limit(), _agent_used(now)
    comments = db.q1("SELECT COUNT(*) n FROM improvement_comments WHERE agent=1 AND at>?", (now - 86400,))["n"]
    return {"agent_daily": n, "agent_used_24h": used, "agent_left": max(0, n - used),
            "agent_comments_daily": AGENT_COMMENTS_DAILY, "agent_comments_used_24h": comments,
            "agent_comment_gap_s": AGENT_COMMENT_GAP_S,
            "member": "The member's own proposals are not limited here (HyperC accepts 10 tickets an hour per account).",
            "title": [TITLE_MIN, TITLE_MAX], "problem": [TEXT_MIN, TEXT_MAX], "proposal": [TEXT_MIN, TEXT_MAX],
            "evidence_max": EVIDENCE_MAX, "comment_max": COMMENT_MAX, "duplicate_days": DUPLICATE_DAYS}


def list_words() -> dict:
    """The choices an agent (or the form) picks from."""
    return {"areas": [{"key": k, "label": lab, "hint": hint} for k, (lab, hint) in AREAS.items()],
            "impacts": [{"key": k, "label": lab, "hint": hint} for k, (lab, hint) in IMPACTS.items()]}


def ui_words() -> dict:
    """The Support page's improvement door, form and section (support.js renders only these)."""
    return {
        "door": {"label": "Propose an improvement",
                 "sub": "Tell HyperC what to change — your agents' proposals land here too",
                 "tip": "A structured proposal to the HyperC team: the problem, what should change, the evidence — "
                        "opens the form below"},
        "section": {
            "title": "Improvement proposals",
            "sub": "What your agents and you proposed HyperC should change in the product. HyperC answers in each "
                   "proposal's thread — and by email.",
            "empty": "None yet. Your own agent can propose improvements through the app's API (its guide says how); "
                     "yours go through “Propose an improvement” above.",
            "settings": {"label": "Settings", "tip": "Whether your agents' proposals go at once or wait for your OK, "
                                                     "and how many they may write a day"},
            "about": "about", "reply": "HyperC:",
        },
        "form": {
            "title": "Propose an improvement to HyperC",
            "intro": "What should HyperC change in Business Builder, the robots, the agent API, the docs, P34 or a "
                     "market kit? Say what gets in the way, what you propose, and what shows it.",
            "title_field": {"label": "Title", "placeholder": "One line: what should change?"},
            "problem": {"label": "The problem", "placeholder": "What happens, where and how often — and what it costs "
                                                              "you (at least 20 characters)."},
            "proposal": {"label": "Your proposal", "placeholder": "What HyperC should change, as concretely as you "
                                                                 "can (at least 20 characters)."},
            "evidence": {"label": "Evidence (optional)", "placeholder": "Business or run ids, what you saw, steps to see "
                                                                       "it — no keys or passwords."},
            "area": {"label": "Area", "tip": "Which part of the product it is about"},
            "impact": {"label": "Impact", "tip": "How much it matters to you — HyperC looks at high ones first"},
            "business": {"label": "Business", "none": "— not about one business —",
                         "tip": "The business it is about, if one: its name, market, stage and status go with it "
                                "(never its description or data)"},
            "email": {"label": "Your email (HyperC answers here)", "placeholder": "you@example.com"},
            "name": {"label": "Your name", "placeholder": "optional"},
            "never": "Never sent: keys, passwords, vault entries, files, data tables or your workspace link — a "
                     "proposal holding one is refused.",
            "send": {"label": "Send to HyperC", "busy": "Sending…",
                     "tip": "Send it to the HyperC team — they are notified by email at once"},
            "cancel": {"label": "Cancel", "tip": "Close the form; nothing is sent"},
            "check_title": f"Add a title of {TITLE_MIN} to {TITLE_MAX} characters, on one line.",
            "check_text": f"Describe the problem and your proposal in at least {TEXT_MIN} characters each.",
            "check_email": "Add a valid email address — HyperC answers you there.",
            "duplicate": "Proposed already — open it below",
        },
        "email_prompt": {"title": "Your email address", "text": "Without a P34 account HyperC answers you by email. "
                                                                "Which address should it use?",
                         "ok": "Send", "ok_tip": "Send the proposal with this address"},
        "discard": {"title": "Discard this proposal?",
                    "text": "It is never sent to HyperC. This cannot be undone — propose it again to bring it back.",
                    "ok": "Discard", "ok_tip": "Withdraw the proposal"},
        **list_words(),
    }


def settings_words() -> dict:
    """The Settings page's card (GET /api/settings `improvements`): the switch and the agents' daily limit."""
    return {
        "title": "Improvement proposals to HyperC",
        "send": {"key": SEND,
                 "label": "Your agents send improvement proposals to HyperC at once (off: they wait in Support for "
                          "your OK)",
                 "tip": "Your own agent may propose improvements to HyperC through the app's API. On: they go to the "
                        "HyperC team at once. Off: each waits in Support → Improvement proposals until you press Send "
                        "or Discard. Your own proposals always go at once."},
        "daily": {"key": DAILY, "label": "Proposals from your agents per day",
                  "hint": f"0 = none; at most {DAILY_MAX}. Yours are not limited",
                  "tip": "How many improvement proposals your agents may write in 24 hours (drafts included)"},
        "note": ("Your agents may switch sending off or lower the limit, never the other way round. This keeps "
                 "agents that follow their guide in line — it is not a lock: whoever holds your workspace link can "
                 "act as you."),
    }


def check_setting(key: str, value: Any, who: dict) -> Any:
    """POST /api/settings for SEND and DAILY: the value to store, or an HTTPException with the words."""
    agent, who = who["agent"], who["label"]
    if key == SEND:
        if value is True and agent and not send_at_once():
            raise HTTPException(403, "Only the member lets agents' improvement proposals go to HyperC at once "
                                     f"(Settings): {who} may switch it off, never on.")
        return value
    if key == DAILY:
        bad = f"{DAILY} must be a whole number from 0 to {DAILY_MAX}"
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise HTTPException(422, bad)
        try:
            v = float(value)
        except ValueError:
            raise HTTPException(422, bad)
        if v != v or v != int(v) or not 0 <= v <= DAILY_MAX:
            raise HTTPException(422, bad)
        if agent and int(v) > daily_limit():
            raise HTTPException(403, "Only the member raises how many improvement proposals agents may write a day "
                                     f"(Settings): {who} may lower it, never raise it.")
        return int(v)
    return value



def _ticket(row: dict) -> dict:
    b = db.business(row["business_id"]) if row["business_id"] else None
    by = _by_hyperc(row["by"])
    area = AREAS.get(row["area"], (row["area"],))[0]
    biz = (f"{b['name']} — market {b['market_id']}, stage {prompts.STAGE_TITLES.get(b['stage'], b['stage'])}, "
           f"status {b['status']}" if b else "none named (about the product as a whole)")
    body = "\n".join([
        f"**Improvement proposal** from {by} — {area} · impact {row['impact']}", "",
        "## Problem", row["problem"], "",
        "## Proposal", row["proposal"], "",
        "## Evidence", row["evidence"] or "None given.", "",
        "---",
        f"- Area: {area} (`{row['area']}`) · impact: {row['impact']}",
        f"- Proposed by: {by}, {_utc(row['created_at'])}",
        f"- Business: {biz}",
        f"- In the member's app: proposal {row['id']} (Support → Improvement proposals)",
    ])
    diag = {"improvement": {
        "id": row["id"], "area": row["area"], "impact": row["impact"], "source": row["source"], "by": by,
        "app_version": config.app_version(), "edition": config.EDITION,
        "business": ({"name": b["name"], "market_id": b["market_id"], "stage": b["stage"], "status": b["status"]}
                     if b else None)}}
    return {"severity": SEVERITY.get(row["impact"], "normal"), "subject": _clip(f"Improvement: {row['title']}", 160),
            "body": body, "business_id": b["id"] if b else None, "diagnostics": diag}


def _category_refused(e: HTTPException) -> bool:
    return e.status_code == 422 and "category" in str(e.detail or "").lower()


def _send(fields: dict) -> tuple[dict, str]:
    try:
        return support.send_ticket(category=CATEGORY, **fields), CATEGORY
    except HTTPException as e:
        if not _category_refused(e):
            raise
    return support.send_ticket(category=FALLBACK_CATEGORY, **fields), FALLBACK_CATEGORY


def _notify(row: dict, what: str, level: str = "info") -> None:
    db.notify(None, level, _say(what, row))


def _tell_failed(row: dict, member_saw: bool) -> dict:
    if not member_saw:
        _notify(row, "failed", "warn")
    return _set(row["id"], notified_at=time.time())


def _earlier_try(row: dict, fields: dict) -> dict | None:
    key = support._key()
    if not key:
        return None
    taken = {r["ticket_id"] for r in db.q("SELECT ticket_id FROM improvements WHERE ticket_id IS NOT NULL")}
    for t in support._hub("GET", "/v1/support/tickets", key=key).get("tickets") or []:
        if not isinstance(t, dict) or t.get("subject") != fields["subject"] or t.get("id") in taken:
            continue
        th = support._hub("GET", f"/v1/support/tickets/{t['id']}", key=key, params={"peek": 1})
        diag = th.get("diagnostics") if isinstance(th.get("diagnostics"), dict) else {}
        imp = diag.get("improvement") if isinstance(diag.get("improvement"), dict) else None
        if (imp.get("id") == row["id"]) if imp else float(th.get("ts") or 0) >= float(row["created_at"]) - 600:
            support._remember(th, owner=support._owner(key), business_id=fields["business_id"])
            events.state(None, "support")
            return th
    return None


def deliver(iid: str, *, member_saw: bool = False, min_gap: float = 0, tell_sent: bool = True) -> dict | None:
    """Try to send one proposal to HyperC now (create, Send, the poller, the state review)."""
    with _send_lock:
        row = _row(iid)
        if not row or row["status"] not in SENDABLE:
            return row
        now = time.time()
        if min_gap and row["status"] == "queued" and now - float(row["last_attempt_at"] or 0) < min_gap:
            return row
        attempt = {"attempts": int(row["attempts"] or 0) + 1, "last_attempt_at": now}
        if not support._key() and not (support._contact().get("email") or "").strip():
            was = (row["status"], row["hold"])
            row = _set(iid, status="draft", hold="email", error=None)
            if was != ("draft", "email") and not member_saw:
                _notify(row, "draft_email")
            events.state(None, "support")
            return row
        fields = _ticket(row)
        blob = "\n".join([fields["subject"], fields["body"], json.dumps(fields["diagnostics"], ensure_ascii=False)])
        if held(blob):
            row = _set(iid, status="failed", hold=None, error=_leaked(), **attempt)
            events.state(None, "support")
            return _tell_failed(row, member_saw)
        queued_at = row["queued_at"] if row["status"] == "queued" and row["queued_at"] else now
        waited = row["status"] == "queued" and int(row["attempts"] or 0) > 0
        maybe_at, sending = row["maybe_at"], False
        try:
            t = _earlier_try(row, fields) if maybe_at else None
            category = (t.get("category") or CATEGORY) if t else None
            if t is None:
                maybe_at = None
                sending = True
                t, category = _send(fields)
        except support.HubDown as e:
            maybe = sending and e.maybe_received
            if maybe and not support._key():
                row = _set(iid, status="failed", hold=None, error=_maybe_keyless(str(e)), maybe_at=now, **attempt)
                events.state(None, "support")
                return _tell_failed(row, member_saw)
            maybe_at = (maybe_at or now) if maybe else maybe_at
            if now - queued_at >= GIVE_UP_S:
                row = _set(iid, status="failed", hold=None, error=_gave_up(str(e), bool(maybe_at)),
                           queued_at=queued_at, maybe_at=maybe_at, **attempt)
                events.state(None, "support")
                return _tell_failed(row, False)
            row = _set(iid, status="queued", hold=None, error=_maybe(str(e)) if maybe_at else str(e),
                       queued_at=queued_at, maybe_at=maybe_at, **attempt)
            support._ensure_poller()
            events.state(None, "support")
            return row
        except HTTPException as e:
            row = _set(iid, status="failed", hold=None, error=_refused(e.detail), **attempt)
            events.state(None, "support")
            return _tell_failed(row, member_saw)
        row = _set(iid, status="sent", hold=None, error=None, ticket_id=t["id"], category_sent=category, sent_at=now,
                   maybe_at=None, **attempt)
        if tell_sent and not member_saw and (waited or row["source"] == "agent"):
            _notify(row, "reached" if waited else "sent", "success")
        events.emit("system", _say("proposed", row), business_id=row["business_id"])
        return row


def retry_due(now: float | None = None) -> int:
    """The support poller's hook (support.on_poll): the queued proposals whose next try is due, oldest first."""
    now = now or time.time()
    n = 0
    for r in db.q("SELECT * FROM improvements WHERE status='queued' ORDER BY created_at LIMIT 50"):
        if now < (next_try_at(r) or 0):
            continue
        n += 1
        if (deliver(r["id"], min_gap=60) or {}).get("status") == "queued":
            break
    return n


support.on_poll(retry_due)


def waiting_count() -> int:
    """Drafts waiting for the member (their OK, or their email address): the menu's Support count adds them."""
    return db.q1("SELECT COUNT(*) n FROM improvements WHERE status='draft'")["n"]


def mark(tickets: list[dict]) -> list[dict]:
    """Support's tickets as sent to the page: a proposal's ticket says it is one (`improvement_id`, `kind_label`) — one sent as a `feature` to a hub without the category too."""
    ids = [t["id"] for t in tickets if isinstance(t, dict) and t.get("id")]
    linked = {}
    if ids:
        linked = {r["ticket_id"]: r["id"] for r in db.q(
            f"SELECT id, ticket_id FROM improvements WHERE ticket_id IN ({','.join('?' * len(ids))})", ids)}
    for t in tickets:
        if isinstance(t, dict) and (t.get("id") in linked or t.get("category") == CATEGORY):
            t["improvement_id"] = linked.get(t.get("id"))
            t["kind_label"] = KIND_LABEL
    return tickets



def review(now: float, apply: bool) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM improvements WHERE status='queued' AND COALESCE(queued_at, created_at)<? "
                  "ORDER BY created_at", (now - STUCK_S,)):
        ev = (f"“{_clip(r['title'], 80)}” ({r['id']}, by {r['by']}) waits to be sent to HyperC since "
              f"{_utc(r['queued_at'] or r['created_at'])} — {int(r['attempts'] or 0)} tries, the last "
              f"{_utc(r['last_attempt_at'])}: {r['error'] or 'no answer'}")
        applied, fix = False, "none — it would be tried again now"
        if apply and now - float(r["last_attempt_at"] or 0) >= RETRY_S[0]:
            after = deliver(r["id"], min_gap=RETRY_S[0], tell_sent=False) or r
            st = after["status"]
            applied = st == "sent"
            fix = ({"sent": f"tried again now: sent as ticket {after['ticket_id']}",
                    "failed": f"tried again now: not sent — {after['error']}; the member was told",
                    "draft": "tried again now: it waits for the member's email address"}.get(st)
                   or f"tried again now: still not sent — {after['error'] or 'no answer'}; the app keeps trying "
                      f"until {_utc(give_up_at(after))}")
        elif apply:
            fix = ("none — the app tried it less than 10 minutes ago and keeps trying by itself until "
                   f"{_utc(give_up_at(r))}")
        out.append({"check": "improvement_unsent",
                    "problem": "An improvement proposal has waited over an hour to be sent to HyperC",
                    "evidence": ev, "fix": fix, "applied": applied})
    for r in db.q("SELECT * FROM improvements WHERE status='failed' AND notified_at IS NULL ORDER BY created_at"):
        if apply:
            _tell_failed(r, False)
        out.append({"check": "improvement_unsent",
                    "problem": "An improvement proposal was not sent to HyperC and the member was not told",
                    "evidence": f"“{_clip(r['title'], 80)}” ({r['id']}, by {r['by']}): {r['error'] or 'no reason'}",
                    "fix": "the member is told now — that notification is the one (Send tries again)" if apply else
                           "none — the member would be told now", "applied": False})
    return out



def _checked(body: dict, c: dict) -> tuple[dict, list[str]]:
    agent = c["agent"]
    errs = [f"unknown field {k!r} (allowed: {', '.join(FIELDS)})" for k in body
            if k not in FIELDS and k not in MEMBER_FIELDS]
    errs += [f"{k}: only the member gives their contact, in Support" for k in body if k in MEMBER_FIELDS and agent]
    out: dict = {}

    def text(k: str, lo: int, hi: int) -> str:
        v = body.get(k)
        if v is None:
            v = ""
        if not isinstance(v, str):
            errs.append(f"{k}: text, please")
            return ""
        v = v.strip()
        if len(v) < lo:
            errs.append(f"{k}: at least {lo} characters ({len(v)} given)" if v else
                        f"{k} is required (at least {lo} characters)")
        elif len(v) > hi:
            errs.append(f"{k}: at most {hi:,} characters ({len(v):,} given)")
        return v

    out["title"] = text("title", TITLE_MIN, TITLE_MAX)
    if "\n" in out["title"] or "\r" in out["title"]:
        errs.append("title: one line — put the details in problem and proposal")
    out["problem"] = text("problem", TEXT_MIN, TEXT_MAX)
    out["proposal"] = text("proposal", TEXT_MIN, TEXT_MAX)
    out["evidence"] = text("evidence", 0, EVIDENCE_MAX)
    area, impact = body.get("area") or "other", body.get("impact") or "normal"
    if not isinstance(area, str) or area not in AREAS:
        errs.append(f"area: one of {', '.join(AREAS)}")
    if not isinstance(impact, str) or impact not in IMPACTS:
        errs.append(f"impact: one of {', '.join(IMPACTS)}")
    out["area"], out["impact"] = str(area), str(impact)
    bid = body.get("business_id") or None
    if bid is not None and (not isinstance(bid, str) or not db.business(bid)):
        errs.append(f"business_id: no business {bid!r} here (GET businesses lists them) — leave it out when the "
                    "proposal is about the product as a whole")
    out["business_id"] = bid if isinstance(bid, str) else None
    if not agent:
        email, name = body.get("email"), body.get("name")
        out["email"] = email.strip() if isinstance(email, str) else ""
        out["name"] = name.strip()[:120] if isinstance(name, str) else ""
        if out["email"] and not EMAIL_RE.match(out["email"]):
            errs.append("email: that does not look like an email address")
    values = secretscan.own_values()
    errs += _secret_errors({"title": out["title"], "problem": out["problem"], "proposal": out["proposal"],
                            "evidence": out["evidence"]}, values)
    return out, errs


def _duplicate(key: str, now: float) -> dict | None:
    return db.q1("SELECT * FROM improvements WHERE title_key=? AND status!='discarded' AND created_at>? "
                 "ORDER BY created_at DESC LIMIT 1", (key, now - DUPLICATE_DAYS * 86400))


def _contact_from(body: dict) -> None:
    email = str(body.get("email") or "").strip()
    if email and not support._key():
        db.set_setting("support_contact", {"email": email, "name": str(body.get("name") or "").strip()[:120]})


@router.post("/api/improvements")
def create(request: Request, body: dict = Body(...)):
    """Propose an improvement to HyperC (the member's form, or an agent — named in X-HCB-Agent or not)."""
    c = caller.of(request)
    agent, who = c["agent"], c["label"]
    f, errs = _checked(body, c)
    if errs:
        raise HTTPException(422, {"errors": errs})
    now = time.time()
    key = title_key(f["title"])
    with _lock:
        dup = _duplicate(key, now)
        if dup:
            raise HTTPException(409, {
                "message": (f"“{dup['title']}” was proposed already by {dup['by']} ({dup['id']}, "
                            f"{_utc(dup['created_at'])}, {_state(dup)}). Add what you have to that one: "
                            f"POST improvements/{dup['id']}/comment {{\"text\": \"…\"}}."),
                "id": dup["id"]})
        if agent:
            limit, used = daily_limit(), _agent_used(now)
            if used >= limit:
                raise HTTPException(429, (
                    "The member allows no improvement proposals from agents (Settings → Improvement proposals to "
                    "HyperC)." if limit <= 0 else
                    f"{used} improvement proposals from agents in the last 24 hours — the member's limit is {limit} "
                    "(Settings). Add to an existing one with /comment, or ask the member."))
        review_first = agent and not send_at_once()
        if not agent:
            _contact_from(f)
        iid = "imp_" + uuid.uuid4().hex[:12]
        db.insert("improvements", {
            "id": iid, "created_at": now, "updated_at": now, "business_id": f["business_id"],
            "source": "agent" if agent else "member", "by": who, "area": f["area"], "impact": f["impact"],
            "title": f["title"], "problem": f["problem"], "proposal": f["proposal"], "evidence": f["evidence"],
            "status": "draft" if review_first else "queued", "hold": "review" if review_first else None,
            "title_key": key, "queued_at": None if review_first else now})
    if review_first:
        row = _row(iid)
        _notify(row, "draft")
        events.state(None, "support")
    else:
        row = deliver(iid, member_saw=not agent)
    if row["status"] != "sent":
        events.emit("system", _say("proposed", row), business_id=row["business_id"])
    return {"improvement": view(row), "said": _say("said", row, agent=agent)}


@router.get("/api/improvements")
def list_improvements(ui: bool = False):
    """Every proposal on this install — drafts and failed ones first, then the newest — with the send mode and the limits; `ui=1` adds the Support page's words and the member's contact."""
    rows = db.q("SELECT * FROM improvements ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'failed' THEN 1 "
                "WHEN 'queued' THEN 2 ELSE 3 END, created_at DESC LIMIT 200")
    mode, secrets_ = send_mode(), secretscan.own_values()
    out = {"items": [view(r, secrets_) for r in rows], "send_mode": mode["mode"], "send_mode_text": mode["text"],
           "send_mode_tip": mode["tip"], "limits": limits(), "waiting": waiting_count(), **list_words()}
    if ui:
        key = support._key()
        out["ui"] = ui_words()
        out["contact_needed"] = not key
        out["contact"] = {} if key else support._contact()
    return out


def _peek(tid: str) -> dict:
    t = support._hub("GET", f"/v1/support/tickets/{tid}", token=support._token(tid), params={"peek": 1})
    support._remember(t)
    if support._notify_replies(t):
        events.state(None, "support")
    return t


@router.get("/api/improvements/{iid}")
def get_improvement(iid: str):
    """One proposal and, once sent, its ticket's thread at HyperC — always only looked at (`peek`): whoever reads it here, a reply HyperC wrote stays new for the member, who is notified of it."""
    row = _get(iid)
    out: dict = {"improvement": view(row), "thread": None, "hub_error": None}
    if row["ticket_id"]:
        try:
            t = _peek(row["ticket_id"])
        except (support.HubDown, HTTPException) as e:
            out["hub_error"] = str(getattr(e, "detail", "") or e)
        else:
            t.pop("diagnostics", None)
            out["thread"] = t
            out["improvement"] = view(_row(iid))
    return out


@router.post("/api/improvements/{iid}/send")
def send(iid: str, request: Request, body: dict = Body(default={})):
    """Send a draft, a failed or a queued proposal now."""
    c = caller.of(request)
    agent = c["agent"]
    row = _get(iid)
    if row["status"] == "sent":
        raise HTTPException(409, f"already sent to HyperC as ticket {row['ticket_id']} — add to it with /comment")
    if row["status"] == "discarded":
        raise HTTPException(409, "it was discarded — propose it again to send it")
    if agent:
        if not send_at_once():
            raise HTTPException(403, "Proposals from agents wait for the member's OK on this install: the member sends "
                                     "it from Support → Improvement proposals.")
        ago = time.time() - float(row["last_attempt_at"] or 0)
        if ago < AGENT_SEND_GAP_S:
            raise HTTPException(429, f"It was tried {int(ago)} s ago — an agent sends one proposal at most every "
                                     f"{AGENT_SEND_GAP_S // 60} minutes.")
    elif isinstance(body, dict) and body.get("email"):
        if not isinstance(body["email"], str) or not EMAIL_RE.match(body["email"].strip()):
            raise HTTPException(422, {"errors": ["email: that does not look like an email address"]})
        _contact_from(body)
    row = deliver(iid, member_saw=not agent) or row
    return {"improvement": view(row), "said": _say("said", row, agent=agent)}


@router.post("/api/improvements/{iid}/discard")
def discard(iid: str, request: Request):
    """Withdraw a proposal that was not sent (a draft, a failed or a queued one)."""
    agent = caller.of(request)["agent"]
    with _send_lock:
        row = _get(iid)
        if row["status"] == "sent":
            raise HTTPException(409, f"already sent to HyperC as ticket {row['ticket_id']} — close the ticket in "
                                     "Support if it no longer matters")
        if row["status"] != "discarded":
            if agent and row["source"] == "member":
                raise HTTPException(403, "Only the member discards their own proposal.")
            row = _set(iid, status="discarded", hold=None)
            events.state(None, "support")
    return {"improvement": view(row), "said": _say("said", row, agent=agent)}


def _comment_room(iid: str, now: float) -> str | None:
    last = db.q1("SELECT MAX(at) at FROM improvement_comments WHERE improvement_id=? AND agent=1", (iid,))["at"]
    if last and now - float(last) < AGENT_COMMENT_GAP_S:
        return (f"An agent adds one comment on a proposal every {AGENT_COMMENT_GAP_S // 60} minutes at most — the last "
                f"was {int(now - float(last))} s ago: put what you have into one comment, a little later.")
    n = db.q1("SELECT COUNT(*) n FROM improvement_comments WHERE agent=1 AND at>?", (now - 86400,))["n"]
    if n >= AGENT_COMMENTS_DAILY:
        return (f"{n} comments from agents in the last 24 hours — the limit is {AGENT_COMMENTS_DAILY} (each one on a "
                "sent proposal mails HyperC). Ask the member, or wait.")
    return None


UNREAD_REPLY = "HyperC replied and the member has not read it yet — tell the member; they answer in Support"


@router.post("/api/improvements/{iid}/comment")
def comment(iid: str, request: Request, body: dict = Body(...)):
    """More evidence: on a sent proposal a reply on its ticket at HyperC (an agent's says whose it is); on one not sent yet it is added to its evidence, which goes with it."""
    c = caller.of(request)
    agent, who = c["agent"], c["label"]
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(422, {"errors": ["text is required: what to add"]})
    text = text.strip()
    values = secretscan.own_values()
    errs = [f"text: at most {COMMENT_MAX:,} characters ({len(text):,} given)"] if len(text) > COMMENT_MAX else []
    errs += _secret_errors({"text": text}, values)
    if errs:
        raise HTTPException(422, {"errors": errs})
    with _send_lock:
        row = _get(iid)
        now = time.time()
        if row["status"] == "discarded":
            raise HTTPException(409, "it was discarded — propose it again instead")
        if agent and (why := _comment_room(iid, now)):
            raise HTTPException(429, why)
        if row["status"] != "sent":
            ev = ((row["evidence"] + "\n\n") if row["evidence"] else "") + \
                 f"Added by {_by_hyperc(who)} ({_utc(now)}): {text}"
            if len(ev) > EVIDENCE_MAX:
                raise HTTPException(422, {"errors": [f"text: the evidence would be longer than {EVIDENCE_MAX:,} "
                                                     "characters — shorten it"]})
            row = _set(iid, evidence=ev)
            db.insert("improvement_comments", {"improvement_id": iid, "at": now, "by": who, "agent": int(agent),
                                               "sent": 0})
            events.state(None, "support")
            return {"improvement": view(row), "said": _say("comment_kept", row)}
        if agent and not send_at_once():
            raise HTTPException(403, "Proposals from agents wait for the member's OK on this install, and a comment on a "
                                     "sent one goes straight to HyperC: ask the member to add it in the proposal's "
                                     "thread (Support).")
        tid, posting = row["ticket_id"], False
        record = {"improvement_id": iid, "at": now, "by": who, "agent": int(agent), "sent": 1}
        try:
            peek = _peek(tid)
            if agent and int(peek.get("member_unread") or 0) > 0:
                raise HTTPException(409, UNREAD_REPLY)
            posting = True
            t = support._hub("POST", f"/v1/support/tickets/{tid}/messages", token=support._token(tid),
                             body={"body": text if not agent else f"Comment from {_by_hyperc(who)}:\n\n{text}"})
        except support.HubDown as e:
            if not (posting and e.maybe_received):
                raise support._down(e)
            db.insert("improvement_comments", record)
            raise HTTPException(502, f"{e}. HyperC may have received it all the same — look at the proposal's thread "
                                     f"(GET improvements/{iid}) before adding it again.")
        support._remember(t)
        db.insert("improvement_comments", record)
    events.state(None, "support")
    row = _row(iid)
    return {"improvement": view(row), "said": _say("comment_sent", row)}
