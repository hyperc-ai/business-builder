from __future__ import annotations

import hashlib
import os
import pathlib
import re
import secrets
import shlex
import sys
import threading
import time
from typing import Any

from . import bizproc as P, caller, config, db, events

KIT_SRC = pathlib.Path(__file__).resolve().parent / "data" / "process_kit" / "hcb_process.py"
KIT_FILE = "process/hcb_process.py"
IMAGES_KIT_FILE = "process/hcb_images.py"
SCRIPT_DIR = "process/steps"
SCRIPT_PREFIX = "process:"
LEASE_KIND = "monitor"
ACTION_REF = "process-action:"

MODES = ("api", "code", "mail")
EVERY_MIN, EVERY_MAX = 5.0, 7 * 1440.0
TIMEOUT_MIN, TIMEOUT_MAX = 30, 3600
OUT_MAX = 2000
NO_KEY_EXIT, NO_KEY_LINE = 75, "NO KEY NOW "
FAILS = 3
REPAIRS = 2
REPAIR_EVERY_S = 3600.0
UNSTARTED = 2
TELL_AFTER_S = 86400.0
RESUME_WAIT_S = 600.0
RETRY_MIN_S, RETRY_FIRST_S, RETRY_MAX_S = 60.0, 900.0, 6 * 3600.0
DRAFT_WAIT_S = 120.0
AGENT_EVERY_MIN = 1440.0
SENT_MAX_S = 3600.0
ITEMS_MAX = 200
BILL_AHEAD_DAYS = 31
REPAIR_WINDOW_S = 7 * 86400.0
TICK_S = 15.0

ACTION_ENDS = ("confirmed", "failed", "unknown")
REPORT_FIELDS = ("step", "run", "dry", "health", "moves", "entries", "facts", "actions")
MOVE_FIELDS = ("flow", "line", "qty", "to", "ref", "why", "evidence", "at")
ENTRY_FIELDS = ("flow", "ref", "kind", "amount", "currency", "status", "due_at", "at", "why", "evidence")
ENTRY_KINDS = ("charge", "proceeds", "refund", "claim", "deposit", "received")
ENTRY_STATUSES = ("expected", "billed", "settled")
FACT_FIELDS = ("value", "unit", "evidence")
ACTION_FIELDS = ("id", "ref", "status", "why", "result")
ASK_FIELDS = ("step", "run", "dry", "ref", "what", "qty", "amount", "currency", "flow")
NO_CHARGE = ("lost", "cancelled", "returned")
OUT_OF_USE = ("refused", "dropped")

WORDS = {
    "health": {
        "failing": "its last run failed and is tried again: {text}",
        "setup_failing": "its runs fail: {text}",
        "late": "its last good answer is from {when}",
        "held": "its last good answer is from {when}; it waits for the machine's memory: {why}",
        "no_key": "its last good answer is from {when}. {why}",
        "stopped": "it is not checked now: {why}",
        "by_hand": "{text}. The robot checked the waiting units itself on {when}",
        "repairing": "{text}. The robot is repairing it",
        "another": "its code was written for another partner or way and does not run until a robot has written it again",
        "agent_none": "no robot has carried it out yet",
        "agent_bad": "the robot that carries it out reports: {text}",
        "agent_live": "a robot carries it out and answers",
        "mail_live": "partner mail goes out by itself",
    },
    "fail": {
        "exit": "the script ended with an error: {text}",
        "timeout": "the script did not end within {s} s",
        "memory": "the app stopped the script at its memory limit: {text}",
        "silent": "the script ended without reporting its health",
        "health": "the step's check failed: {text}",
        "refused": "the app refused what the script reported: {text}",
        "test": "the changed script did not pass its test: {text}",
        "late": "no good answer since {when}, expected every {every} minutes",
        "file": "{text}",
    },
    "file": {
        "none": "no script is registered for “{key}”: write {path} and register it",
        "missing": "the script {path} is not there",
        "link": "the script {path} must be a plain file inside the business folder",
    },
    "run": {
        "busy": "“{key}” is running already",
        "archived": "the business is archived: nothing runs for it",
        "another": "the code of “{key}” was written for another partner or way. It runs again once a robot has written it for "
                   "this one and registered it",
        "changed": "the script changed while its test ran: test it again",
        "over": "this run is over: the app no longer takes its reports",
        "dry": "a test run books and sends nothing",
        "test_ok": "The test run passed.",
        "test_waits": "The app makes this test by itself as soon as there is memory, runs the script from then on when "
                      "it passes, and asks a robot when it fails. Do not wait for it and do not ask again: finish "
                      "what else there is to do and end your run.",
        "test_no_key": "The key it reads from the Vault does not work for the moment ({why}). The app gets it again, makes this test by "
                       "itself then, and runs the script from then on when it passes. Do not ask the member for the key and do not "
                       "ask for the test again: finish what else there is to do and end your run.",
        "test_later": "There is no memory for this test now, and the app does not make it by itself yet: {why}. Finish "
                      "what else there is to do, say that the script is not tested, and end your run.",
        "later": {"partner": "it does once the step's partner is checked", "paused": "the step is paused",
                  "stopped": "the business is stopped"},
    },
    "register": {
        "every": "every: how often it runs, from {lo:g} minutes to 7 days, as in 15m, 2h or 1d",
        "timeout": "timeout: {lo} to {hi} seconds",
        "mem": "mem: a memory limit such as 256 MB, at least 64 MB",
        "mode": "the step's channel must be api, code or mail before it has a script: it is “{mode}” now",
    },
    "item": {
        "object": "an object with {fields}",
        "unknown": "unknown field(s) {bad}; known: {fields}",
        "list": "{name}: a list of at most {n} objects",
        "flow": "flow: the number `hcb process work` gave",
        "flow_over": "flow: no unit of that portfolio is on its way any more",
        "line": "line: “{line}” is not a line of portfolio {trade}",
        "qty": "qty: a number above 0",
        "ref": "ref: the event's own id, 1 to 120 characters, the same every time it is reported",
        "to": "to: a later step ({steps}) or how the units left ({ends})",
        "to_which": "to: several steps follow this one, so say which: {steps}",
        "back": "why: units that go back to an earlier step need a reason",
        "received": "evidence: a payment that arrived needs what shows it",
        "sold": "to: a sale is booked from the business's own sales record, never by a step's script",
        "is_sold": "to: units at this step are sold. Leave `to` out when the buyer has them; `returned` or `lost` when not",
        "few": "qty: {have:g} units of “{line}” are at this step, not {qty:g}",
        "ref_used": "ref: “{ref}” was reported before with {qty:g} units to {dst}; a new event needs its own ref",
        "sold_already": "{qty:g} of “{line}” were sold already, as the sales record says",
        "entry_asked": " — not owed yet: a statement of the partner may count this bill already, so the member is asked. "
                       "Do not post it again under another ref",
        "entry_there": "already recorded for {where}; a separate amount needs its own ref",
        "at": "at: when it happened, in epoch seconds, not in the future",
        "bill_at": "at: the bill's own date, in epoch seconds, at most {n} days from now",
        "secret": "{field}: it holds a password, a key or a login link; leave it out",
        "long": "{field}: at most {n} characters",
        "kind": "kind: one of {kinds}",
        "cost": "amount: what the request costs, 0 when it costs nothing",
        "currency": "currency: a code such as USD",
        "status": "status: one of {all}",
        "partner": "this step has no partner",
        "what": "what: what the partner is asked to do, in one sentence",
        "action": "ref: no request “{ref}” of this step",
        "action_state": "the request “{ref}” is “{status}”: only one that was sent has a result",
        "fact": "{name}: {{value, unit, evidence}} with a value and its evidence",
        "health": "health: {{ok: true | false, text}}",
        "health_text": "health: the first good report of this step is its test. Say in `text` what you did and what shows "
                       "that it works ({n} characters or more)",
        "same": "already recorded",
    },
    "ask": {
        "test": "a test run asks nothing",
        "waiting": "the member decides this request",
        "refused": "the member refused this request: do not send it",
        "sent": "this request was sent; its result is still to come",
        "confirmed": "this request was carried out: do not send it again",
        "failed": "the partner refused this request; a new one needs a new ref",
        "unknown": "nobody knows whether the partner carried it out: it is not sent again by itself",
        "go": "it may go out now, once",
        "no_partner": "no approved partner carries out this step",
        "task": "Approve a request to {partner}: {what}",
        "task_body": ("The step “{title}” asks {partner} for this:\n\n{what}\n\nCost: {cost}{qty}\nReference: {ref}"
                      "\n\nIt needs you because {why}.\n\n“Approve” lets the app send it, once. “Refuse” means that it "
                      "never goes out."),
        "free": "nothing",
        "unknown_title": "No answer to a request: {what}",
        "unknown_body": ("The app sent {partner} this request and got no answer, so nobody knows whether it was "
                         "carried out:\n\n{what}\n\nReference: {ref}\n{text}\n\n"
                         "Look at your account with {partner}. Then say whether it goes out again or not."),
        "member_only": "Only the member decides a request to a partner.",
        "state": "the request is “{status}”: there is nothing to decide",
        "gone": "no such request in this business",
        "lost": "the run ended before it reported how the request went",
        "changed": "the request changed since you read it: read it again, then approve it",
        "no_step": "the step “{step}” is no longer in the process, so nothing would send this request",
        "closed": "{name} is no longer used, so nothing would send this request",
        "other": "{name} does not carry out this step any more, so nothing would send this request",
        "asked_other": "{name} carries out the step now and is asked instead",
        "flow_over": "no unit of the portfolio is on its way any more, so nothing would send this request",
        "failed_title": "A partner refused a request: {what}",
        "failed_body": ("{partner} refused this request:\n\n{what}\n\nReference: {ref}\nTheir answer: {text}\n\n"
                        "The app never sends the same reference again. Find out what was wrong with it, correct the "
                        "step's code, and let it ask again with a new reference, such as {ref}-2."),
        "failed_over": "the partner carried out the request that replaces it, or the units moved on",
        "reopened": "you opened it again",
        "too_late": "“{what}” was sent already: opening its item again cannot take it back",
        "was_refused": "“{what}” was refused before: your Done did not send it. Open its item again to decide anew",
    },
    "issue": {
        "title": "A process step is down: {title}",
        "body": ("The app checks “{title}” with a script, and the script has not worked since {since}:\n\n{text}"
                 "\n\n{tried} The app keeps trying the script, and this closes by itself "
                 "when it works again. Until then nobody follows the units at this step.\n\nLook whether the partner's "
                 "account, key or contract changed, then ask the robot to repair the step on the Execute tab."),
        "tried": "The robot tried to repair it {n} times.",
        "untried": "No robot could start to repair it yet.",
        "back": "the script works again",
        "over": "the step needs its script no more",
    },
}


class _Run:
    """One run that is going on: what it may do and what it reported."""

    def __init__(self, dry: bool):
        self.token = secrets.token_urlsafe(18)
        self.dry = dry
        self.health: dict | None = None
        self.refused: list[str] = []


_lock = threading.Lock()
_running: dict[tuple[str, str], _Run | None] = {}
_held: dict[tuple[str, str], str] = {}
_since: dict[tuple[str, str], float] = {}
_seen: dict[tuple[str, str], str] = {}
_bg: dict[str, Any] = {"thread": None, "last": 0.0}



def _mask(text: Any, cap: int = OUT_MAX, *, tail: bool = False) -> str:
    from . import sizing, vault
    s = vault.redact(sizing.mask_cart_links(str(text or "")))
    return P._text(s[-cap:] if tail else s, cap)


def _when(at: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at)) if at else "the start"


def _period_s(row: dict) -> float:
    return max(60.0, float(row.get("every_minutes") or 60.0) * 60)


def _late_after(period_s: float) -> float:
    return max(3 * period_s, period_s + 1800)


def _late(bid: str, row: dict, now: float) -> bool:
    """Its heartbeat is overdue — counted only while this app could run it: a night with the app off, or a paused business, is not a script that stopped answering."""
    since = _since.get((bid, row["key"]))
    if since is None or not row.get("last_ok_at"):
        return False
    return now - max(float(row["last_ok_at"]), since) > _late_after(_period_s(row))


def _row(bid: str, key: str) -> dict:
    return P.step_rows(bid).get(key) or {}


def _repairing(bid: str, key: str, run_id: Any) -> str:
    r = db.q1("SELECT status, ended_at FROM runs WHERE id=?", (run_id,)) if run_id else None
    if r and r["status"] in ("queued", "running"):
        return str(run_id)
    for x in db.q("SELECT id, meta FROM runs WHERE business_id=? AND role='process_fix' AND status IN ('queued',"
                  "'running') ORDER BY created_at DESC", (bid,)):
        if (db.jload(x["meta"], {}) or {}).get("step") == key:
            return str(x["id"])
    cut = r and r["status"] == "interrupted" and time.time() - float(r["ended_at"] or 0) < RESUME_WAIT_S
    return str(run_id) if cut else ""


def _unchecked(row: dict, partners: dict[int, dict]) -> bool:
    """The step's partner is being set up and nobody checked yet that it works: its script has nothing to ask."""
    ps = partners.get(row.get("partner_id") or 0)
    return bool(ps) and ps["status"] in ("chosen", "setup", "checking") and not ps["checked_at"]


def _waits(row: dict, partners: dict[int, dict]) -> bool:
    """The script does not run yet."""
    return _unchecked(row, partners) and not row.get("live_at")


def script_path(key: str) -> str:
    return f"{SCRIPT_DIR}/{key}.py"


def _file(b: dict, key: str, row: dict | None = None) -> pathlib.Path:
    """The step's script, or Refused in words."""
    W, rel = WORDS["file"], script_path(key)
    if row is not None and not row.get("script"):
        raise P.Refused(W["none"].format(key=key, path=rel))
    root = pathlib.Path(b["folder"]).resolve()
    p = root / rel
    if not p.exists() and not p.is_symlink():
        raise P.Refused(W["missing"].format(path=rel))
    if p.is_symlink() or not p.is_file() or p.resolve() != p:
        raise P.Refused(W["link"].format(path=rel))
    return p


def _sha(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def refresh_kit(b: dict) -> bool:
    """The kit's files in process/ (hcb_process.py, and hcb_images.py of the exit kit)."""
    from . import execution
    a = _refresh_kit(b)
    return execution.write_kit(b, execution.IMAGES_KIT_SRC, IMAGES_KIT_FILE, "process_images_kit_sha") or a


def _refresh_kit(b: dict) -> bool:
    """process/hcb_process.py in the business folder: written when missing, replaced while it is still a copy the app wrote; one the robot edited stays (execution.refresh_kit's rule)."""
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return False
        dest, data = folder / KIT_FILE, KIT_SRC.read_bytes()
        new = hashlib.sha256(data).hexdigest()
        rec = (((db.business(b["id"]) or b).get("meta") or {}).get("process_kit_sha")) or ""
        if dest.is_symlink() or dest.exists():
            if dest.is_symlink() or not dest.is_file():
                return False
            cur = _sha(dest)
            if cur == new:
                if rec != new:
                    db.merge_meta(b["id"], process_kit_sha=new)
                return False
            if cur != rec:
                return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        db.merge_meta(b["id"], process_kit_sha=new)
        return True
    except Exception as e:
        events.emit("error", f"{KIT_FILE} could not be written: {type(e).__name__}: {e}", business_id=b.get("id"))
        return False



def register(b: dict, key: str, *, every: Any, timeout: Any = None, mem: Any = None, by: str,
             run_id: str | None = None) -> dict:
    """The robot wrote process/steps/<key>.py: how often it runs, how long it may take, how much memory it may use."""
    from . import ram, scheduler_scripts
    _, _, row = P.need_step(b["id"], key)
    W, errs = WORDS["register"], []
    minutes = None if isinstance(every, bool) else scheduler_scripts.parse_every(every)
    if P._num(minutes) is None or not EVERY_MIN <= float(minutes or 0) <= EVERY_MAX:
        errs.append(W["every"].format(lo=EVERY_MIN))
        minutes = 0.0
    secs = 900 if timeout in (None, "") else P._num(timeout)
    if secs is None or not TIMEOUT_MIN <= secs <= TIMEOUT_MAX:
        errs.append(W["timeout"].format(lo=TIMEOUT_MIN, hi=TIMEOUT_MAX))
        secs = 0.0
    cap = None
    try:
        cap = ram.parse_size(mem)
    except (ValueError, OverflowError):
        errs.append(W["mem"])
    if row["mode"] not in MODES:
        errs.append(W["mode"].format(mode=row["mode"] or "none"))
    try:
        path = _file(b, key)
    except P.Refused as e:
        errs.append(e.words)
    if errs:
        raise P.Invalid(errs)
    refresh_kit(b)
    sha, now = _sha(path), time.time()
    with P._lock:
        row = _row(b["id"], key)
        tested = bool(row["script_sha"]) and row["script_sha"] == sha
        fields: dict[str, Any] = {"script": script_path(key), "every_minutes": float(minutes or 0),
                                  "timeout_s": int(secs), "mem_max": cap, "slot_at": None,
                                  "script_for": row["partner_id"] or 0,
                                  "next_at": now if tested else now + DRAFT_WAIT_S}
        if row["status"] == "draft" and tested:
            fields["status"] = "active"
        P.update_step(b["id"], key, **fields)
    events.emit("system", f"Process step “{key}”: its script is registered, every {minutes:g} min ({by})",
                business_id=b["id"], run_id=run_id)
    P.settle(b)
    events.state(b["id"], P.SIGNAL)
    return code_view(b, _row(b["id"], key))


def pause(b: dict, key: str, who: str) -> dict:
    """The step's script stops running until `resume`; a run under way ends by itself."""
    _, s, row = P.need_step(b["id"], key)
    if not row["script"]:
        raise P.Refused(WORDS["file"]["none"].format(key=key, path=script_path(key)))
    return _switch(b, s, "paused", who, next_at=None)


def resume(b: dict, key: str, who: str) -> dict:
    """It runs again at once — after its test, when the script changed or never had one."""
    _, s, row = P.need_step(b["id"], key)
    if not row["script"]:
        raise P.Refused(WORDS["file"]["none"].format(key=key, path=script_path(key)))
    _since[(b["id"], key)] = time.time()
    return _switch(b, s, "active" if row["script_sha"] else "draft", who, next_at=time.time(), slot_at=None)


def _switch(b: dict, s: dict, status: str, who: str, **fields: Any) -> dict:
    P.update_step(b["id"], s["key"], status=status, **fields)
    events.emit("user", f"Process step “{s['title']}”: {'paused' if status == 'paused' else 'resumed'} by {who}",
                business_id=b["id"])
    P.settle(b)
    events.state(b["id"], P.SIGNAL)
    return code_view(b, _row(b["id"], s["key"]))


def repair(b: dict, key: str, who: str) -> dict:
    """The member (or a robot of theirs) asks for a repair now: it is not one of the app's two tries."""
    from . import bizproc_robot
    P.need_step(b["id"], key)
    rid = _run_id(bizproc_robot.queue(b, "repair", who=who, member=caller.is_member(who), step=key))
    if not rid:
        raise P.Refused("the robot cannot start now: try again in a few minutes")
    with P._lock:
        inc = _row(b["id"], key).get("incident") or {}
        if inc:
            P.update_step(b["id"], key, incident={**inc, "run_id": rid, "tried": None})
    P.settle(b)
    return {"run_id": rid}


def code_view(b: dict, row: dict) -> dict | None:
    """The tab's `code` of one step; None while it has no script."""
    from . import datastream
    if not row.get("script"):
        return None
    inc = row.get("incident") or {}
    if inc:
        busy = bool(_repairing(b["id"], row["key"], inc.get("run_id")))
        over = int(inc.get("attempts") or 0) >= REPAIRS and inc.get("tried") == inc.get("run_id")
        inc = {**inc, "repairing": busy, "gave_up": not busy and bool(inc.get("told_at") or over)}
    return {"script": row["script"], "every": row["every_minutes"], "timeout_s": row["timeout_s"],
            "last_at": row["last_at"], "last_ok_at": row["last_ok_at"], "next_at": row["next_at"],
            "status": row["status"], "running": (b["id"], row["key"]) in _running, "failures": row["failures"],
            "tested": bool(row["script_sha"]), "test": row.get("test") or None, "health": row.get("health") or None,
            "incident": inc or None, "for_another": for_another(row),
            "stopped": datastream.collecting_stopped(b), "waiting": _held.get((b["id"], row["key"])) or "",
            "output": row["last_output"]}



def step_health(b: dict, step: dict, row: dict, partner: dict | None) -> tuple[str, str]:
    if row["mode"] == "agent":
        return _agent_health(b, row)
    if row["mode"] == "mail":
        st, why = _mail_health(b)
        if st != "live" or not row["script"]:
            return st, why
    return _code_health(b, row)


def _code_health(b: dict, row: dict) -> tuple[str, str]:
    W, now, bid = WORDS["health"], time.time(), b["id"]
    if not row["script"]:
        return "setup", P._why("no_script")
    inc, bad = row.get("incident") or {}, str((row.get("health") or {}).get("fail") or "")
    if inc:
        by = inc.get("by_hand") or {}
        if by:
            return "failed", W["by_hand"].format(text=inc["text"], when=_when(by.get("at")))
        busy = _repairing(bid, row["key"], inc.get("run_id"))
        return "failed", W["repairing"].format(text=inc["text"]) if busy else inc["text"]
    if row["status"] == "paused":
        return "attention", P._why("paused")
    if for_another(row):
        return "setup", W["another"]
    if not row["script_sha"]:
        t = row.get("test") or {}
        return "setup", W["setup_failing"].format(text=t["text"]) if t and not t.get("ok") else P._why("not_tested")
    if not row["last_ok_at"]:
        return "setup", W["setup_failing"].format(text=bad) if row["failures"] and bad else P._why("waiting_run")
    from . import datastream
    stopped = datastream.collecting_stopped(b)
    if stopped:
        return "attention", W["stopped"].format(why=stopped)
    if _late(bid, row, now):
        held = _held.get((bid, row["key"]))
        when = _when(row["last_ok_at"])
        return ("attention", W["no_key" if isinstance(held, _NoKey) else "held"].format(when=when, why=held)) if held else \
            ("failed", W["late"].format(when=when))
    if row["failures"] and bad:
        return "live", W["failing"].format(text=bad)
    return "live", P._why("live_code")


def _agent_health(b: dict, row: dict) -> tuple[str, str]:
    """A step a robot carries out by hand: its own reports are its heartbeat."""
    W, h = WORDS["health"], row.get("health") or {}
    if not h.get("at"):
        return "setup", W["agent_none"]
    if not h.get("ok"):
        return "failed", W["agent_bad"].format(text=h.get("text") or "it does not work")
    period = float(row.get("every_minutes") or AGENT_EVERY_MIN) * 60
    if time.time() - float(h["at"]) > _late_after(period):
        from . import bizproc_flow
        here = bizproc_flow.waiting_at(b["id"], row["key"])
        if here and time.time() - max(float(h["at"]), float(here[0]["since"])) > _late_after(period):
            return "attention", W["late"].format(when=_when(h["at"]))
    return "live", W["agent_live"]


def _mail_health(b: dict) -> tuple[str, str]:
    """A step partner mail carries out."""
    from . import mailplug
    if mailplug.active(b)["name"] == "manual":
        return "attention", P._why("mail_plug")
    return "live", WORDS["health"]["mail_live"]



def run_step(b: dict, key: str, *, test: bool = False) -> dict:
    """Run a step's script once, now."""
    _, s, _ = P.need_step(b["id"], key)
    b = db.business(b["id"]) or b
    if b["status"] == "archived":
        raise P.Refused(WORDS["run"]["archived"])
    k = (b["id"], key)
    with _lock:
        if k in _running:
            raise P.Refused(WORDS["run"]["busy"].format(key=key))
        _running[k] = None
    try:
        row = _row(b["id"], key)
        if for_another(row):
            raise P.Refused(WORDS["run"]["another"].format(key=key))
        try:
            sha = _sha(_file(b, key, row))
        except P.Refused as e:
            if test or not row.get("script"):
                raise
            return _ended(b, s, row, {"kind": "file", "why": WORDS["fail"]["file"].format(text=e.words), "code": -1,
                                      "out": e.words, "started": time.time()})
        if test:
            return _test(b, s, row, sha, scheduled=False)
        if row["script_sha"] != sha:
            got = _test(b, s, row, sha, scheduled=True)
            if not got["ok"]:
                return got
            row = _row(b["id"], key)
        return _ended(b, s, row, _run(b, row, dry=False))
    finally:
        with _lock:
            _running.pop(k, None)
        _unanswered(b, key)


RETEST_S = 900.0


def _test(b: dict, s: dict, row: dict, sha: str, *, scheduled: bool) -> dict:
    """The dry run."""
    key = s["key"]
    got = _run(b, row, dry=True)
    if got.get("waiting"):
        out = {**_ended(b, s, row, got), "test": True} if scheduled else \
            {**_result(got, test=True), "next": _test_next(b, row)}
        soon, fresh = time.time() + RETEST_S, _row(b["id"], key)
        if fresh and (fresh.get("next_at") is None or fresh["next_at"] > soon):
            P.update_step(b["id"], key, next_at=soon)
        return out
    if not got["kind"]:
        try:
            if _sha(_file(b, key, row)) != sha:
                got.update(kind="test", why=WORDS["run"]["changed"])
        except P.Refused as e:
            got.update(kind="test", why=e.words)
    ok = not got["kind"]
    now = time.time()
    with P._lock:
        fresh = _row(b["id"], key)
        if not fresh:
            return _result(got, test=True)
        was = fresh.get("test") or {}
        fields: dict[str, Any] = {"test": {"ok": ok, "at": now, "sha": sha, "text": got["why"] if not ok else
                                           WORDS["run"]["test_ok"], "since": was.get("since") or was.get("at") or now
                                           if was.get("sha") == sha else now}}
        if ok:
            fields.update(script_sha=sha, next_at=now, slot_at=None)
            if fresh["status"] == "draft":
                fields["status"] = "active"
        P.update_step(b["id"], key, **fields)
    if not ok and scheduled:
        got["why"] = WORDS["fail"]["test"].format(text=got["why"])
        got["kind"] = "test"
        return {**_ended(b, s, fresh, got), "test": True}
    P.settle(b)
    events.state(b["id"], P.SIGNAL)
    return _result(got, test=True)


def _test_next(b: dict, row: dict) -> str:
    """What the robot hears about a test that waits for memory, or for a key: `due` makes it later, or why it does not."""
    from . import datastream
    W, held = WORDS["run"], _held.get((b["id"], row["key"]))
    if isinstance(held, _NoKey):
        return W["test_no_key"].format(why=held)
    why = "paused" if row["status"] not in ("active", "draft") else "stopped" if datastream.collecting_stopped(b) else \
        "partner" if _waits(row, P.partner_rows(b["id"])) else ""
    return W["test_later"].format(why=W["later"][why]) if why else W["test_waits"]


def _result(got: dict, *, test: bool = False) -> dict:
    out = {"ok": not got["kind"] and not got.get("waiting"), "code": got["code"], "out": got["out"],
           "kind": got["kind"], "why": got["why"], "test": test, "waiting": bool(got.get("waiting"))}
    return out


def _run(b: dict, row: dict, *, dry: bool) -> dict:
    """The process itself: memory first, then the script in its own session."""
    from . import ram, scheduler_scripts
    bid, key = b["id"], row["key"]
    k, name = (bid, key), f"{SCRIPT_PREFIX}{key}"
    cmd = f"{shlex.quote(sys.executable)} {row['script']}"
    refresh_kit(b)
    out: dict[str, Any] = {"code": -3, "out": "", "kind": "", "why": "", "started": time.time()}
    cap, most = row.get("mem_max"), ram.operation_max()
    new = cap and ram.estimate(ram.op_key(bid, LEASE_KIND, name), cmd)["need"] is None
    got = ram.lease(business_id=bid, kind=LEASE_KIND, name=name, command=cmd, cap=cap,
                    expect=min(cap, most or cap) if new else None,
                    min_need=min(cap, most or cap, ram.UNKNOWN_FLOOR) if new else None)
    if "op" not in got:
        why = str(got.get("gave_up") or got.get("too_big") or got.get("why") or "")
        wait = _period_s(row) if got.get("gave_up") else float(P._num(got.get("retry_after")) or 60.0)
        _held[k] = why
        wait = min(wait, RETEST_S) if dry else wait
        P.update_step(bid, key, next_at=time.time() + wait)
        if got.get("gave_up"):
            ram.tell_gave_up(b, LEASE_KIND, name, got, time.time() + wait)
        return {**out, "waiting": True, "why": why, "out": f"waiting for memory: {why}"}
    op, run, res = got["op"], _Run(dry), {}
    with _lock:
        _running[k] = run
    timeout = int(row.get("timeout_s") or 900)
    out["started"] = time.time()
    try:
        rid = scheduler_scripts.scheduler_run(bid)
        events.emit("command", f"[process step {key}{', test' if dry else ''}] {row['script']}", run_id=rid,
                    business_id=bid)
        root = str(pathlib.Path(b["folder"]).resolve())
        env = scheduler_scripts._env(b)
        env.update({"HCB_SCRIPT": name, "HCB_RUN": "", "HCB_PROCESS_RUN": run.token, "PYTHONUNBUFFERED": "1",
                    "HCB_PROCESS_DRY": "1" if dry else "", "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": os.pathsep.join(x for x in (f"{root}/process", env.get("PYTHONPATH")) if x)})
        res = ram.run_process(op, cmd, shell=True, cwd=root, env=env, timeout=timeout)
        code, text = res["code"], res["out"]
    except Exception as e:
        code, text = -1, f"{type(e).__name__}: {e}"
        rid = None
    end = ram.finish(op, code, maxrss=res.get("maxrss", 0), outcome="timeout" if res.get("timed_out") else None)
    if end["outcome"] in ram.STOPPED:
        text = f"{text}\n[stopped by the app: {end['reason']}]"
    out.update(code=code, out=_mask(text, tail=True), end=end, op=op)
    archived = (db.business(bid) or {}).get("status") == "archived"
    if archived or end.get("under_reserved") or end["outcome"] in ram.STOPPED and end["outcome"] != "killed_cap":
        out.update(spared=True, waiting=True, why=_mask(end.get("reason") or WORDS["run"]["archived"], 300))
        _held[k] = out["why"]
    elif end["outcome"] == "killed_cap":
        _held.pop(k, None)
        out.update(kind="memory", why=WORDS["fail"]["memory"].format(text=_mask(end.get("reason"), 300)))
    elif code == NO_KEY_EXIT and (no := _no_key(out["out"])):
        out.update(spared=True, waiting=True, why=no, again=time.time() + min(_period_s(row), RETEST_S))
        _held[k] = _NoKey(no)
    else:
        _held.pop(k, None)
        out.update(_verdict(run, code, out["out"], timeout if res.get("timed_out") else None))
    out["health"] = run.health
    events.emit("output", out["out"] or f"(no output, exit {code})", run_id=rid, business_id=bid,
                data={"exit_code": code, "seconds": round(time.time() - out["started"], 1), "script": name,
                      "memory_peak": end["peak"]})
    return out


class _NoKey(str):
    """Why a step waits, when it waits for the key of an access the app keeps (connections.py) and not for memory."""


def _no_key(text: str) -> str:
    from . import connections
    said = next((x for x in reversed(text.splitlines()) if x.startswith(NO_KEY_LINE)), "") if connections.offered() else ""
    return _mask(said.removeprefix(NO_KEY_LINE), 300)


def _verdict(run: _Run, code: int, text: str, timed_out: int | None) -> dict:
    """{kind, why} of a run that ended by itself or by its time limit: '' only when it is a heartbeat."""
    W = WORDS["fail"]
    h = run.health
    if timed_out is not None:
        return {"kind": "timeout", "why": W["timeout"].format(s=timed_out)}
    if run.refused:
        return {"kind": "refused", "why": W["refused"].format(text=_mask("; ".join(run.refused), 500))}
    if h is not None and not h["ok"]:
        return {"kind": "health", "why": W["health"].format(text=h["text"] or "no words")}
    if code != 0:
        lines = [x for x in text.splitlines() if x.strip()]
        said = next((x for x in reversed(lines) if x.startswith("ERROR ")), lines[-1] if lines else f"exit {code}")
        return {"kind": "exit", "why": W["exit"].format(text=_mask(said.removeprefix("ERROR "), 500))}
    if h is None:
        return {"kind": "silent", "why": W["silent"]}
    return {"kind": "", "why": ""}


def _retry_s(failures: int, every_s: float) -> float:
    """How long after its n-th failed run in a row it is tried again: soon at first, so that a daily script is not three days late in being noticed, then less and less often."""
    first = min(max(RETRY_MIN_S, every_s), RETRY_FIRST_S)
    return min(first * 2 ** min(20, max(0, failures - 1)), max(every_s, RETRY_MAX_S))


def _ended(b: dict, s: dict, row: dict, got: dict) -> dict:
    from . import ram, scheduler_scripts
    bid, key, now = b["id"], s["key"], time.time()
    every_s, out = _period_s(row), _result(got)
    if got.get("waiting"):
        if got.get("spared"):
            end = got["end"]
            again = got.get("again") or (ram.yielded_retry_at() if end["outcome"] == "yielded" else
                                         ram.kill_retry_at(got["op"], end))
            P.update_step(bid, key, last_at=now, last_exit=got["code"], last_output=got["out"],
                          next_at=again or now + every_s)
        return out
    opened = closed = None
    with P._lock:
        fresh = _row(bid, key)
        if not fresh:
            return out
        slot = fresh.get("slot_at") or min(float(fresh.get("next_at") or now), got["started"])
        fields: dict[str, Any] = {"last_at": now, "last_exit": got["code"], "last_output": got["out"]}
        inc = fresh["incident"]
        early = _waits(fresh, P.partner_rows(bid))
        if not got["kind"]:
            h = got["health"] or {}
            nxt, slot = scheduler_scripts.next_slot(slot, every_s, got["started"], now)
            fields.update(failures=0, last_ok_at=now, next_at=nxt, slot_at=slot, incident={},
                          health={"ok": True, "text": h.get("text") or "", "at": now})
            closed = inc or None
        else:
            n = int(fresh.get("failures") or 0) + (not early)
            fields.update(failures=n, next_at=now + _retry_s(n, every_s), slot_at=None,
                          health={"ok": False, "text": (got.get("health") or {}).get("text") or "", "at": now,
                                  "kind": got["kind"], "fail": got["why"]})
            if inc:
                inc = {**inc, "text": got["why"], "kind": got["kind"]}
                if inc.get("run_id") and not _repairing(bid, key, inc["run_id"]):
                    inc["tried"] = inc["run_id"]
                fields["incident"] = inc
            elif n >= FAILS and not early:
                opened = fields["incident"] = _incident(got["kind"], got["why"], now)
        if fresh["status"] == "paused":
            fields["next_at"] = None
        P.update_step(bid, key, **fields)
    _after(b, s, opened, closed, got)
    return out



def _incident(kind: str, text: str, now: float) -> dict:
    return {"id": db.new_id("inc"), "kind": kind, "since": now, "text": text, "attempts": 0, "run_id": None,
            "asked_at": None, "told_at": None}


def issue_key(key: str) -> str:
    return f"down:{key}"


def _after(b: dict, s: dict, opened: dict | None, closed: dict | None, got: dict | None = None) -> None:
    """What follows a run once it is booked: the words, the repair, the issue, the state."""
    bid, key = b["id"], s["key"]
    if opened:
        events.emit("error", f"Process step “{s['title']}” is down: {opened['text']}", business_id=bid)
    if closed:
        P.note(bid, "repair", f"“{s['title']}” works again after {P._text(closed.get('text'), 500)}", step=key,
               ok=True, run_id=closed.get("run_id"))
        events.emit("supervisor", f"Process step “{s['title']}” works again", business_id=bid)
        P.close_issue(b, issue_key(key), WORDS["issue"]["back"])
    P.settle(b)
    if opened or closed or (got and got["kind"]):
        events.state(bid, P.SIGNAL)
    if opened:
        _mend(b, s, _row(bid, key), time.time())


def _run_id(got: Any) -> str | None:
    return (got.get("run_id") or got.get("id")) if isinstance(got, dict) else got or None


def _write_incident(bid: str, key: str, inc: dict, change: dict, **fields: Any) -> dict | None:
    with P._lock:
        cur = _row(bid, key).get("incident") or {}
        if cur.get("id") != inc["id"]:
            return None
        cur = {**cur, **change}
        P.update_step(bid, key, incident=cur, **fields)
        return cur


def _mend(b: dict, s: dict, row: dict, now: float) -> None:
    from . import bizproc_robot
    bid, key, inc = b["id"], s["key"], row.get("incident") or {}
    if not inc or row["status"] == "paused" or _unchecked(row, P.partner_rows(bid)):
        return
    rid = inc.get("run_id")
    if busy := _repairing(bid, key, rid):
        if busy != rid:
            _write_incident(bid, key, inc, {"run_id": busy,
                                            "counted": busy if inc.get("counted") == rid else inc.get("counted")})
        return
    never = rid and db.q1("SELECT 1 FROM runs WHERE id=? AND started_at IS NULL AND status IN ('stopped','failed')",
                          (rid,))
    if never and int(inc.get("unstarted") or 0) < UNSTARTED:
        mine = inc.get("counted") == rid
        got = _write_incident(bid, key, inc, {
            "run_id": None, "tried": None, "asked_at": None, "unstarted": int(inc.get("unstarted") or 0) + 1,
            "attempts": max(0, int(inc["attempts"]) - 1) if mine else int(inc["attempts"])})
        if not got:
            return
        inc, rid = got, None
    if rid and inc.get("tried") != rid:
        if inc.get("handed") != rid:
            _write_incident(bid, key, inc, {"handed": rid}, next_at=now)
        return
    if inc["attempts"] < REPAIRS:
        if now - float(inc.get("asked_at") or 0) < REPAIR_EVERY_S:
            return
        if not inc["attempts"] and now - float(inc["since"]) < TELL_AFTER_S and _in_vain(bid, key, row, now):
            return
        try:
            new = _run_id(bizproc_robot.queue(b, "repair", who="the app", step=key))
        except (P.Refused, P.Invalid):
            new = None
        except Exception as e:
            events.emit("error", f"the repair of the process step “{s['title']}” could not be queued: "
                                 f"{type(e).__name__}: {e}", business_id=bid)
            new = None
        if new:
            _write_incident(bid, key, inc, {"run_id": new, "counted": new, "asked_at": now,
                                            "attempts": int(inc["attempts"]) + 1})
            P.settle(b)
            return
        if now - max(float(inc["since"]), float(inc.get("asked_at") or 0)) < TELL_AFTER_S:
            return
    if not inc.get("told_at"):
        _tell_down(b, s, inc, now)
        return
    last = db.q1("SELECT status, closed_at FROM bizproc_issues WHERE business_id=? AND key=? ORDER BY id DESC LIMIT 1",
                 (bid, issue_key(key)))
    if last and last["status"] == "closed":
        h, closed = row.get("health") or {}, float(last["closed_at"] or 0)
        if h.get("fail") and float(h.get("at") or 0) > closed:
            _tell_down(b, s, inc, now)
        elif inc.get("recheck") != closed:
            _write_incident(bid, key, inc, {"recheck": closed}, next_at=now)


def _in_vain(bid: str, key: str, row: dict, now: float) -> bool:
    since = max(now - REPAIR_WINDOW_S, float((row.get("test") or {}).get("since") or 0))
    asked = [db.jload(r["meta"], {}) or {} for r in db.q(
        "SELECT meta FROM runs WHERE business_id=? AND role='process_fix' AND started_at IS NOT NULL AND created_at>?",
        (bid, since))]
    return sum(1 for m in asked if m.get("step") == key and m.get("who") == "the app") >= REPAIRS


def _tell_down(b: dict, s: dict, inc: dict, now: float) -> None:
    """The member's one issue about a step whose script stays broken."""
    W, key, n = WORDS["issue"], s["key"], int(inc["attempts"])
    P.open_issue(b, issue_key(key), W["title"].format(title=s["title"]), W["body"].format(
        title=s["title"], since=_when(inc["since"]), text=inc["text"],
        tried=W["tried"].format(n=n) if n else W["untried"]), level="failed", step=key)
    if not _write_incident(b["id"], key, inc, {"told_at": now}):
        P.close_issue(b, issue_key(key), W["back"])


def for_another(row: dict) -> bool:
    return bool(row["script"]) and row.get("script_for") is not None and row["script_for"] != (row["partner_id"] or 0)


def due(b: dict, now: float | None = None) -> list[dict]:
    """The step rows whose script runs now: their time has come, or the memory they waited for is free."""
    from . import ram
    now, bid = time.time() if now is None else now, b["id"]
    woken, partners = ram.woken(bid, LEASE_KIND), P.partner_rows(bid)
    out = []
    for row in P.step_rows(bid).values():
        if not row["script"] or not row["every_minutes"] or row["mode"] not in MODES or row["done_at"] \
                or row["status"] not in ("active", "draft") or (bid, row["key"]) in _running \
                or _waits(row, partners) or for_another(row):
            continue
        if row["next_at"] is not None and row["next_at"] > now and f"{SCRIPT_PREFIX}{row['key']}" not in woken:
            continue
        if row["incident"] and _repairing(bid, row["key"], row["incident"].get("run_id")):
            try:
                if _sha(_file(b, row["key"], row)) != row["script_sha"]:
                    continue
            except P.Refused:
                continue
        out.append(row)
    return out


def _run_guarded(b: dict, key: str) -> None:
    try:
        run_step(b, key)
    except P.Refused:
        pass
    except Exception as e:
        events.emit("error", f"the process step “{key}” could not run: {type(e).__name__}: {str(e)[:300]}",
                    business_id=b["id"])


def run_pass(now: float | None = None, *, wait: bool = False) -> dict:
    """Every business with step scripts: what is due runs (each in its own thread; `wait` joins them), late heartbeats and open incidents are looked at."""
    from . import datastream
    now = time.time() if now is None else now
    out, threads = {"started": 0, "late": 0, "businesses": 0}, []
    for r in db.q("SELECT DISTINCT business_id FROM bizproc_steps WHERE retired_at IS NULL AND script!='' UNION "
                  "SELECT business_id FROM bizproc_actions WHERE status IN ('sent','waiting','allowed') UNION "
                  "SELECT business_id FROM bizproc_issues WHERE status='open' AND key LIKE 'action:%'"):
        b = db.business(r["business_id"])
        if not b or b["status"] == "archived":
            _forget(r["business_id"])
            continue
        out["businesses"] += 1
        try:
            _unanswered(b, now=now)
            _put_away(b)
            _refusals_over(b)
            stopped = bool(datastream.collecting_stopped(b))
            v, rows, partners = P.current(b["id"]), P.step_rows(b["id"]), P.partner_rows(b["id"])
            for k in [k for k in _since if k[0] == b["id"] and k[1] not in rows]:
                _since.pop(k, None)
            for key, row in rows.items():
                k, s = (b["id"], key), P.step_of(v, key)
                if not row["script"] or not s:
                    continue
                if row["done_at"] or row["mode"] not in MODES:
                    _since.pop(k, None)
                    if row["incident"]:
                        P.update_step(b["id"], key, incident={})
                        P.close_issue(b, issue_key(key), WORDS["issue"]["over"])
                    continue
                if stopped or row["status"] == "paused" or _waits(row, partners) or for_another(row):
                    _since.pop(k, None)
                    continue
                _since.setdefault(k, now)
                if not row["incident"] and k not in _running and _late(b["id"], row, now) and k not in _held:
                    out["late"] += 1
                    inc = _incident("late", WORDS["fail"]["late"].format(
                        when=_when(row["last_ok_at"]), every=f"{row['every_minutes']:g}"), now)
                    P.update_step(b["id"], key, incident=inc, next_at=now)
                    _after(b, s, inc, None)
                elif row["incident"]:
                    _mend(b, s, row, now)
            for row in [] if stopped else due(b, now):
                t = threading.Thread(target=_run_guarded, args=(b, row["key"]), daemon=True,
                                     name=f"process-{b['id']}-{row['key']}")
                t.start()
                threads.append(t)
            _settle_changed(b, v)
        except Exception as e:
            events.emit("error", f"the process steps could not be looked at: {type(e).__name__}: {str(e)[:300]}",
                        business_id=b["id"])
    out["started"] = len(threads)
    for t in threads if wait else ():
        t.join()
    return out


def _settle_changed(b: dict, v: dict | None) -> None:
    """A health that time alone changed (late, waiting for memory, the business paused) moves the state too."""
    partners, moved = P.partner_rows(b["id"]), False
    for key, row in P.step_rows(b["id"]).items():
        s = P.step_of(v, key)
        if not s or not row["script"]:
            continue
        h = step_health(b, s, row, partners.get(row["partner_id"] or 0))[0]
        moved = moved or _seen.get((b["id"], key)) != h
        _seen[(b["id"], key)] = h
    if moved:
        P.settle(b)


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"the process pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """The supervisor's beat: a pass in its own thread, at most every TICK_S."""
    if not P.enabled():
        return
    t = _bg["thread"]
    if (t is not None and t.is_alive()) or time.time() - _bg["last"] < TICK_S:
        return
    _bg["last"] = time.time()
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="process-steps")
    _bg["thread"].start()


def _forget(bid: str) -> None:
    for d in (_held, _since, _seen):
        for k in [k for k in d if k[0] == bid]:
            d.pop(k, None)


def _stop(reason: str, bid: str | None = None, grace: float | None = None) -> int:
    from . import ram
    with ram._lock:
        ops = [o for o in ram._ops.values() if not o.killed and o.kind == LEASE_KIND
               and o.name.startswith(SCRIPT_PREFIX) and (bid is None or o.business_id == bid)]
    n = 0
    for o in ops:
        try:
            n += bool(ram._stop(o, "stopped", reason, grace=grace))
        except Exception as e:
            events.emit("error", f"a process script could not be stopped: {e}", business_id=o.business_id)
    return n


def stop_business(bid: str) -> int:
    """An archive, a delete: its scripts stop (no failure of theirs)."""
    n = _stop("the business was archived or deleted", bid)
    _forget(bid)
    return n


def stop_all() -> int:
    """The app stops: every script with it (each runs again at its time after the start)."""
    return _stop("the app stopped", grace=2.0)



def _next(v: dict, key: str) -> list[str]:
    """The steps units go to from here."""
    from . import bizproc_flow
    steps = bizproc_flow.unit_steps(v)
    past = bizproc_flow._after_sale(steps)
    units, out, look, seen = {s["key"] for s in steps if key in past or s["key"] not in past}, [], [key], {key}
    while look:
        at = look.pop(0)
        for s in v["doc"]["steps"]:
            if at in s["after"] and s["key"] not in seen:
                seen.add(s["key"])
                (out if s["key"] in units else look).append(s["key"])
    if key in past:
        out = [k for k in out if k in past]
        return out if any((P.step_of(v, k) or {})["required"] for k in out) else [*out, "sold"]
    return out


def work(b: dict, key: str, script: bool = True) -> dict:
    """What waits at a step: {step, partner, flows: [{flow, portfolio, lines: [{line, title, qty, since, items}]}], actions}."""
    from . import bizproc_flow, execution
    v, s, _ = P.need_step(b["id"], key)
    row = _row(b["id"], key)
    ps = P.partner_rows(b["id"]).get(row["partner_id"] or 0)
    waiting = bizproc_flow.waiting_at(b["id"], key)
    tids = {w["trade_id"] for w in waiting}
    trades = {t["id"]: t for t in db.q("SELECT id, title, lines, committed_at FROM trades WHERE business_id=? AND id "
                                       f"IN ({','.join('?' * len(tids))})", (b["id"], *tids))} if tids else {}
    items = execution._placed_items(b["id"], tids) if tids else {}
    flows: dict[int, dict] = {}
    for w in waiting:
        t = trades.get(w["trade_id"]) or {}
        ln = next((x for x in db.jload(t.get("lines"), []) or [] if isinstance(x, dict)
                   and str(x.get("key")) == w["line"]), {})
        f = flows.setdefault(w["flow"], {"flow": w["flow"], "portfolio": {
            "trade_id": w["trade_id"], "title": t.get("title") or "", "committed_at": t.get("committed_at")},
            "lines": []})
        f["lines"].append({"line": w["line"], "title": ln.get("title") or w["line"], "qty": w["qty"],
                           "since": w["since"], "items": (items.get((w["trade_id"], w["line"])) or {}).get("items")
                           or []})
    out: dict[str, Any] = {
        "step": {**{x: s[x] for x in ("key", "kind", "title", "what", "done_when", "per", "days")},
                 "next": _next(v, key), "every_minutes": row["every_minutes"]},
        "partner": {x: ps[x] for x in ("id", "name", "kind", "status", "site", "contact", "location", "vault",
                                       "terms")} if ps else None,
        "flows": list(flows.values()),
        "actions": [{x: a[x] for x in ("id", "ref", "what", "qty", "amount", "currency", "status", "why", "flow_id")}
                    for a in db.q("SELECT * FROM bizproc_actions WHERE business_id=? AND step=? ORDER BY id DESC "
                                  "LIMIT 100", (b["id"], key))]}
    if not script:
        out.update(design=row["design"], incident=row["incident"] or None, code=code_view(b, row))
    return out



def _secret(v: Any) -> bool:
    from . import secretscan
    return bool(secretscan.find(v if isinstance(v, str) else db.jdump(v)))


def _clean(item: dict, field: str, cap: int, errs: list[str]) -> str:
    raw = item.get(field)
    if raw is not None and _secret(raw):
        errs.append(WORDS["item"]["secret"].format(field=field))
        return ""
    return _mask(raw if isinstance(raw, str) or raw is None else db.jdump(raw), cap)


def _evidence(item: dict, errs: list[str]) -> dict:
    raw = item.get("evidence")
    if raw in (None, ""):
        return {}
    if _secret(raw):
        errs.append(WORDS["item"]["secret"].format(field="evidence"))
        return {}
    if len(db.jdump(raw)) > 4000:
        errs.append(WORDS["item"]["long"].format(field="evidence", n=4000))
        return {}
    return raw if isinstance(raw, dict) else {"text": raw}


def _fields(item: Any, known: tuple[str, ...], errs: list[str]) -> bool:
    W = WORDS["item"]
    if not isinstance(item, dict):
        errs.append(W["object"].format(fields=", ".join(known)))
        return False
    bad = sorted(set(map(str, item)) - set(known))
    if bad:
        errs.append(W["unknown"].format(bad=", ".join(bad), fields=", ".join(known)))
    return True


def _ref(item: dict, errs: list[str]) -> str:
    raw = item.get("ref")
    if isinstance(raw, bool) or not isinstance(raw, (str, int)) or not 1 <= len(str(raw).strip()) <= 120 \
            or re.search(r"[\x00-\x1f\x7f]", str(raw)):
        errs.append(WORDS["item"]["ref"])
        return ""
    if _secret(str(raw)):
        errs.append(WORDS["item"]["secret"].format(field="ref"))
        return ""
    return str(raw).strip()


def _flow(b: dict, raw: Any, errs: list[str]) -> dict | None:
    f = None
    if isinstance(raw, int) and not isinstance(raw, bool):
        f = db.q1("SELECT * FROM bizproc_flows WHERE id=? AND business_id=?", (raw, b["id"]))
    if not f:
        errs.append(WORDS["item"]["flow"])
    return f


def _at(item: dict, field: str, errs: list[str], *, ahead: float = 300.0, words: str = "") -> float | None:
    if item.get(field) is None:
        return None
    n = P._num(item[field])
    if n is None or n < 1e9 or n > time.time() + ahead:
        errs.append(words or WORDS["item"]["at"])
        return None
    return n


def _sold_early(v: dict, s: dict, f: dict, line: str, dst: str, early: dict) -> float:
    """Units of the line the app booked as sold before this step's report of them came (bizproc_flow._book_sales): they passed this step too, so the step's next reports count them."""
    from . import bizproc_flow
    order = {x["key"]: i for i, x in enumerate(bizproc_flow.unit_steps(v))}
    here = order.get(s["key"])
    if here is None:
        return 0.0
    n = 0.0
    for m in db.q("SELECT frm, dst, qty FROM bizproc_moves WHERE flow_id=? AND line=? AND by='app' AND ref LIKE "
                  "'sold:%' UNION ALL SELECT dst, frm, -qty FROM bizproc_moves WHERE flow_id=? AND line=? AND by='app' "
                  "AND ref LIKE 'unsold:%'", (f["id"], line, f["id"], line)):
        at = order.get(m["frm"])
        if dst in P.ENDS:
            n += float(m["qty"]) if at == here and m["dst"] == dst else 0.0
        elif at is not None and (at == here or at < here and s["required"]) \
                and order.get(m["dst"], len(order)) > here:
            n += float(m["qty"])
    mine = f"{s['key']}:"
    return n - sum(float(x["early"]) for k, x in (early.get(line) or {}).items() if k.startswith(mine) and
                   (x["to"] in P.ENDS) == (dst in P.ENDS))


def _move(b: dict, v: dict, s: dict, ps: dict | None, item: Any, *, by: str, run_id: str | None, dry: bool,
          spent: dict) -> str:
    """Units through this step."""
    from . import bizproc_flow, bizproc_money
    W, errs = WORDS["item"], []
    if not _fields(item, MOVE_FIELDS, errs):
        raise P.Invalid(errs)
    key, keys = s["key"], [x["key"] for x in bizproc_flow.unit_steps(v)]
    f, ref = _flow(b, item.get("flow"), errs), _ref(item, errs)
    qty = P._num(item.get("qty"))
    if qty is None or qty <= 0:
        errs.append(W["qty"])
    why, ev, at = _clean(item, "why", 500, errs), _evidence(item, errs), _at(item, "at", errs)
    dst, follow, line = item.get("to") or "", _next(v, key), item.get("line")
    on_way = key in bizproc_flow._after_sale(bizproc_flow.unit_steps(v))
    bal: dict = {}
    if f:
        bal = bizproc_flow.balances(f["id"])
        if not isinstance(line, str) or line not in bal:
            errs.append(W["line"].format(line=_mask(line, 80), trade=f["trade_id"]))
    ref = f"{key}:{ref}"
    early: dict = {}
    done: dict | None = None
    if not errs:
        early = (db.jload(f["meta"], {}) or {}).get("early") or {}
        done = (early.get(line) or {}).get(ref)
        old = db.q1("SELECT * FROM bizproc_moves WHERE flow_id=? AND line=? AND ref=?", (f["id"], line, ref))
        if old or done:
            was, to = (done or old)["qty"], old["dst"] if old else done["to"]
            if abs(was - qty) > 1e-9 or dst and dst != to:
                raise P.Invalid(W["ref_used"].format(ref=item["ref"], qty=was, dst=to))
            if old or done["early"] >= qty - 1e-9:
                return W["same"]
    if not dst:
        main = [k for k in follow if k != "sold" and (P.step_of(v, k) or {})["required"]]
        if on_way:
            dst = (main or ["sold"])[0]
        elif len(follow) == 1 or len(main) == 1:
            dst = (main or follow)[0]
        else:
            errs.append(W["to_which"].format(steps=", ".join(follow) or ", ".join(P.ENDS)))
    elif not on_way and (dst == "sold" or dst in bizproc_flow._after_sale(bizproc_flow.unit_steps(v))):
        errs.append(W["sold"])
    elif on_way and (dst in ("liquidated", "written_off") or
                     (P.step_of(v, dst) or {"kind": ""})["kind"] in bizproc_flow.DISPOSAL):
        errs.append(W["is_sold"])
    elif not isinstance(dst, str) or dst not in P.ENDS and (dst not in keys or dst == key):
        errs.append(W["to"].format(steps=", ".join(k for k in keys if k != key), ends=", ".join(P.ENDS[1:])))
    if dst in keys and key in keys and keys.index(dst) < keys.index(key) and not why:
        errs.append(W["back"])
    if errs:
        raise P.Invalid(errs)
    on = key in keys and dst in keys and keys.index(dst) > keys.index(key)
    gone, k, ke = 0.0, (f["id"], line), ("early", f["id"], line)
    if done:
        gone = float(done["early"])
    elif on or dst in P.ENDS:
        gone = max(0.0, min(qty, _sold_early(v, s, f, line, dst, early) - spent.get(ke, 0.0)))
    left = qty - gone if qty - gone > 1e-9 else 0.0
    have = float(bal[line].get(key) or 0) - spent.get(k, 0.0)
    if left:
        if f["status"] != "open":
            raise P.Invalid(W["flow_over"])
        if left > have + 1e-9:
            raise P.Invalid(W["few"].format(have=max(0.0, have) + gone, line=line, qty=qty))
    if dry:
        spent[k], spent[ke] = spent.get(k, 0.0) + left, spent.get(ke, 0.0) + gone
    else:
        if gone and not done:
            _count_early(f, line, ref, {"qty": qty, "early": gone, "to": dst})
        if left:
            try:
                bizproc_flow.move(b, f["id"], line, key, dst, left, ref=ref, by=by, why=why, evidence=ev,
                                  run_id=run_id, at=at)
            except (P.Invalid, P.Refused):
                if gone and not done:
                    _count_early(f, line, ref, None)
                raise
        if ps and dst not in NO_CHARGE and (dst in P.ENDS or on):
            bizproc_money.expect_step(b, s, ps, f, line, qty, ref, at=at)
    return " and ".join(([f"{left:g} of “{line}” to {dst}"] if left else []) +
                        ([W["sold_already"].format(qty=gone, line=line)] if gone else []))


def _count_early(f: dict, line: str, ref: str, x: dict | None) -> None:
    """Keep (or take back) on the flow what one report counted of the units sold early."""
    meta = db.jload((db.q1("SELECT meta FROM bizproc_flows WHERE id=?", (f["id"],)) or {}).get("meta"), {}) or {}
    refs = {k: v for k, v in ((meta.get("early") or {}).get(line) or {}).items() if k != ref}
    meta["early"] = {**(meta.get("early") or {}), line: {**refs, **({ref: x} if x else {})}}
    db.update("bizproc_flows", "id", f["id"], {"meta": db.jdump(meta)})


def _entry(b: dict, s: dict, ps: dict | None, item: Any, *, by: str, dry: bool) -> str:
    from . import bizproc_money
    W, errs = WORDS["item"], []
    if not _fields(item, ENTRY_FIELDS, errs):
        raise P.Invalid(errs)
    if not ps:
        errs.append(W["partner"])
    ref = _ref(item, errs)
    f = _flow(b, item["flow"], errs) if item.get("flow") is not None else None
    kind, status = item.get("kind") or "charge", item.get("status") or "billed"
    amount = bizproc_money._amount(str(kind), item.get("amount"), errs)
    if kind not in ENTRY_KINDS:
        errs.append(W["kind"].format(kinds=", ".join(ENTRY_KINDS)))
    if status not in ENTRY_STATUSES:
        errs.append(W["status"].format(all=", ".join(ENTRY_STATUSES)))
    cur = _currency(b, ps, item, errs)
    why, ev = _clean(item, "why", 500, errs), _evidence(item, errs)
    if kind == "received" and not ev:
        errs.append(W["received"])
    at = _at(item, "at", errs, ahead=BILL_AHEAD_DAYS * 86400, words=W["bill_at"].format(n=BILL_AHEAD_DAYS))
    due_at = _at(item, "due_at", errs, ahead=3650 * 86400, words="due_at: a date in epoch seconds")
    if errs:
        raise P.Invalid(errs)
    if not dry:
        e = bizproc_money.post(b, ps["id"], kind=kind, amount=float(amount), ref=ref, status=status, currency=cur,
                               flow_id=f["id"] if f else None, step=s["key"], due_at=due_at, by=by, why=why,
                               evidence=ev or None, at=at)
        if e.get("new") is False:
            if (e.get("step") or s["key"]) != s["key"]:
                return W["entry_there"].format(where=f"the step “{e['step']}”")
            if f and e.get("flow_id") not in (None, f["id"]):
                return W["entry_there"].format(where="another portfolio")
        if e["status"] == "disputed":
            return f"{kind} {float(amount):,.2f} {cur} ({ref})" + W["entry_asked"]
    return f"{kind} {float(amount):,.2f} {cur} ({ref})"


def default_currency(b: dict, ps: dict | None) -> str:
    """What an amount that names no currency is in: what the partner's terms say, then its fee, then the business's."""
    from . import bizproc_money, bizproc_partner
    ps = ps or {}
    if said := str((ps.get("terms") or {}).get("currency") or "").strip().upper():
        return said
    unit = str(((ps.get("facts") or {}).get("fee_unit") or {}).get("unit") or "")
    code = re.match(r"\s*([A-Z][A-Z0-9]{2,7})\b", unit)
    return code.group(1) if code else next((c for x, c in bizproc_money.SYMBOLS.items() if x in unit), "") or \
        bizproc_partner.currency_of(b)


def _currency(b: dict, ps: dict | None, item: dict, errs: list[str]) -> str:
    from . import bizproc_partner
    cur = item.get("currency")
    if cur in (None, ""):
        return default_currency(b, ps)
    if not isinstance(cur, str) or not bizproc_partner._CURRENCY.match(cur):
        errs.append(WORDS["item"]["currency"])
        return ""
    return cur


def _fact(b: dict, ps: dict | None, name: str, item: Any, *, by: str, run_id: str | None, dry: bool) -> str:
    from . import bizproc_partner
    W, errs = WORDS["item"], []
    if not ps:
        errs.append(W["partner"])
    if not isinstance(item, dict) or set(item) - set(FACT_FIELDS) or item.get("value") is None or \
            not item.get("evidence"):
        errs.append(W["fact"].format(name=_mask(name, 60)))
    elif _secret(item):
        errs.append(W["secret"].format(field=_mask(name, 60)))
    if not errs:
        one = {name: {**item, "source": "measured"}}
        if dry:
            bizproc_partner._clean_facts(one, bizproc_partner.currency_of(b), "measured", time.time(), errs)
        else:
            bizproc_partner.set_facts(b, ps["id"], one, by=by, run_id=run_id)
    if errs:
        raise P.Invalid(errs)
    return f"{name} = {_mask(item['value'], 80)}"


def _action_result(b: dict, s: dict, item: Any, *, dry: bool) -> str:
    """How a request ended."""
    W, errs = WORDS["item"], []
    if not _fields(item, ACTION_FIELDS, errs):
        raise P.Invalid(errs)
    status = item.get("status")
    if status not in ACTION_ENDS:
        errs.append(W["status"].format(all=", ".join(ACTION_ENDS)))
    why, result = _clean(item, "why", 500, errs), item.get("result")
    if result is not None and _secret(result):
        errs.append(W["secret"].format(field="result"))
    a = None
    if item.get("ref") is not None or item.get("id") is None:
        ref = _ref(item, errs)
        a = db.q1("SELECT * FROM bizproc_actions WHERE business_id=? AND step=? AND ref=?", (b["id"], s["key"], ref))
    elif isinstance(item["id"], int) and not isinstance(item["id"], bool):
        a = db.q1("SELECT * FROM bizproc_actions WHERE business_id=? AND step=? AND id=?",
                  (b["id"], s["key"], item["id"]))
    if not a and not errs:
        errs.append(W["action"].format(ref=_mask(item.get("ref") or item.get("id"), 120)))
    if errs:
        raise P.Invalid(errs)
    if a["status"] == status:
        return W["same"]
    if a["status"] not in ("sent", "unknown"):
        raise P.Invalid(W["action_state"].format(ref=a["ref"], status=a["status"]))
    if not dry:
        text = _mask(result if isinstance(result, str) or result is None else db.jdump(result), 2000)
        _set_action(a, status, why, answer=text, result_at=time.time())
        if status == "unknown":
            _tell_unknown(b, a, why)
        elif status == "failed":
            _tell_failed(b, a, why)
        else:
            P.close_issue(b, f"action:{a['id']}", f"the request is {status}")
            _refusals_over(b, a)
    return f"{a['what']}: {status}"


def report(b: dict, key: str, body: dict, *, by: str, run_id: str | None = None) -> dict:
    """A step's report: {health: {ok, text}, moves: […], entries: […], facts: {name: {value, unit, evidence}}, actions: [{ref, status, why, result}]}."""
    v, s, _ = P.need_step(b["id"], key)
    run = _of_run(b, key, body)
    try:
        return _report(b, v, s, body, run, by=by, run_id=run_id)
    except P.Invalid as e:
        if run:
            run.refused.extend(e.errors)
        raise


def _of_run(b: dict, key: str, body: Any) -> _Run | None:
    """The app's run a call belongs to; None: made by hand."""
    if not isinstance(body, dict):
        raise P.Invalid("the body must be a JSON object")
    token = body.get("run")
    if not token:
        return None
    run = _running.get((b["id"], key))
    if run is None or not isinstance(token, str) or not secrets.compare_digest(run.token.encode(), token.encode()):
        raise P.Refused(WORDS["run"]["over"])
    return run


def _report(b: dict, v: dict, s: dict, body: dict, run: _Run | None, *, by: str, run_id: str | None) -> dict:
    from . import bizproc_auto
    W, errs = WORDS["item"], []
    _fields(body, REPORT_FIELDS, errs)
    for name in ("moves", "entries", "actions"):
        x = body.get(name)
        if x is not None and (not isinstance(x, list) or len(x) > ITEMS_MAX):
            errs.append(W["list"].format(name=name, n=ITEMS_MAX))
    facts = body.get("facts")
    if facts is not None and (not isinstance(facts, dict) or len(facts) > ITEMS_MAX):
        errs.append("facts: an object of {name: {value, unit, evidence}}")
    if body.get("dry") is not None and not isinstance(body["dry"], bool):
        errs.append("dry: true or false")
    h = body.get("health")
    if h is not None and (not isinstance(h, dict) or set(h) - {"ok", "text"} or not isinstance(h.get("ok"), bool)):
        errs.append(W["health"].format())
    elif h and h["ok"] and not run and (row := _row(b["id"], s["key"]))["mode"] == "agent" and not row["live_at"] and \
            len(P._text(h.get("text"), 500)) < bizproc_auto.TEXT_MIN:
        errs.append(W["health_text"].format(n=bizproc_auto.TEXT_MIN))
    if errs:
        raise P.Invalid(errs)
    dry = bool(body.get("dry")) or bool(run and run.dry)
    who = "code" if run else "member" if caller.is_member(by) else "robot"
    accepted: list[dict] = []
    refused: list[dict] = []

    def each(what: str, ref: Any, fn: Any) -> None:
        try:
            accepted.append({"what": what, "ref": ref, "words": fn()})
        except P.Invalid as e:
            refused.append({"what": what, "ref": ref, "errors": [_mask(x, 500) for x in e.errors]})
        except P.Refused as e:
            refused.append({"what": what, "ref": ref, "errors": [_mask(e.words, 500)]})

    def ref_of(x: Any) -> str:
        return _mask(x.get("ref"), 120) if isinstance(x, dict) else ""

    if h is not None:
        health = {"ok": h["ok"], "text": _mask(h.get("text"), 500), "at": time.time()}
        if run:
            run.health = health
        elif not dry:
            _by_hand(b, s, health)
        accepted.append({"what": "health", "ref": "", "words": "ok" if h["ok"] else f"not ok: {health['text']}"})
    with P._lock:
        ps = P.partner_rows(b["id"]).get(_row(b["id"], s["key"]).get("partner_id") or 0)
        spent: dict = {}
        for i, x in enumerate(body.get("moves") or []):
            each(f"moves[{i}]", ref_of(x),
                 lambda x=x: _move(b, v, s, ps, x, by=who, run_id=run_id, dry=dry, spent=spent))
        for i, x in enumerate(body.get("entries") or []):
            each(f"entries[{i}]", ref_of(x), lambda x=x: _entry(b, s, ps, x, by=who, dry=dry))
        for i, x in enumerate(body.get("actions") or []):
            each(f"actions[{i}]", ref_of(x), lambda x=x: _action_result(b, s, x, dry=dry))
    for name, x in (facts or {}).items():
        each(f"facts.{_mask(name, 60)}", "", lambda name=name, x=x: _fact(b, ps, name, x, by=who, run_id=run_id,
                                                                            dry=dry))
    if run and refused:
        run.refused.extend(f"{r['what']}: {'; '.join(r['errors'])}" for r in refused)
    if not dry and (len(accepted) > (h is not None) or (h is not None and not run)):
        P.settle(b)
        events.state(b["id"], P.SIGNAL)
    return {"ok": not refused, "dry": dry, "accepted": accepted, "refused": refused}


def _by_hand(b: dict, s: dict, health: dict) -> None:
    """A robot's own word on the step: the heartbeat of a step a robot carries out; of a broken script, that somebody looked — never that its code works."""
    key = s["key"]
    with P._lock:
        row = _row(b["id"], key)
        if row["mode"] == "agent":
            P.update_step(b["id"], key, health=health, last_at=health["at"],
                          **({"last_ok_at": health["at"]} if health["ok"] else {}))
        elif row["incident"]:
            P.update_step(b["id"], key, incident={**row["incident"], "by_hand": health})



SHOWN = ("what", "qty", "amount", "currency", "partner_id", "flow_id")


def action_sha(row: dict) -> str:
    """The request as it is shown: the page sends it back with the member's yes (approve_action)."""
    num = lambda v: None if v is None else round(float(v), 9)
    return hashlib.sha256(db.jdump([num(row.get(k)) if k in ("qty", "amount") else row.get(k) for k in SHOWN])
                          .encode()).hexdigest()[:32]


def _set_action(a: dict, status: str, why: str = "", **result: Any) -> None:
    db.update("bizproc_actions", "id", a["id"], {
        "status": status, "why": P._text(why, 500), "updated_at": time.time(),
        "result": db.jdump({**(db.jload(a.get("result"), {}) or {}), **result})})


def ask(b: dict, key: str, body: dict, *, by: str = "code", run_id: str | None = None) -> dict:
    """May this request go out?"""
    from . import bizproc_partner
    W, A, errs = WORDS["item"], WORDS["ask"], []
    _, s, row = P.need_step(b["id"], key)
    run = _of_run(b, key, body)
    try:
        _fields(body, ASK_FIELDS, errs)
        ref, what = _ref(body, errs), _clean(body, "what", 500, errs)
        if not what and not any(e.startswith("what") for e in errs):
            errs.append(W["what"])
        amount = P._num(body.get("amount"))
        if amount is None or amount < 0:
            errs.append(W["cost"])
        qty = P._num(body.get("qty")) if body.get("qty") is not None else None
        if body.get("qty") is not None and (qty is None or qty <= 0):
            errs.append(W["qty"])
        cur = _currency(b, P.partner_rows(b["id"]).get(row["partner_id"] or 0), body, errs)
        f = _flow(b, body["flow"], errs) if body.get("flow") is not None else None
        if f and f["status"] != "open":
            errs.append(W["flow_over"])
        if errs:
            raise P.Invalid(errs)
    except P.Invalid as e:
        if run:
            run.refused.extend(e.errors)
        raise
    if (run and run.dry) or body.get("dry"):
        return {"id": None, "status": "dry", "go": False, "why": A["test"]}
    now = time.time()
    with P._lock:
        ps = P.partner_rows(b["id"]).get(row["partner_id"] or 0)
        shown = {"what": what, "qty": qty, "amount": amount, "currency": cur, "partner_id": ps["id"] if ps else None,
                 "flow_id": f["id"] if f else None}
        a = db.q1("SELECT * FROM bizproc_actions WHERE business_id=? AND step=? AND ref=?", (b["id"], key, ref))
        put = bool(a) and bool((db.jload(a["result"], {}) or {}).get("put_away"))
        if a and ps and a["partner_id"] != ps["id"]:
            own = db.q1("SELECT * FROM bizproc_actions WHERE business_id=? AND step=? AND partner_id=? AND "
                        "ref=? || ' (#' || id || ')' ORDER BY id DESC", (b["id"], key, ps["id"], ref[:100]))
            if own or a["status"] not in ("waiting", "allowed") and not put:
                _of_the_past(b, a, ps)
                a, put = _asked_again(b, own, ref) if own else None, False
        if a and a["status"] not in ("waiting", "allowed") and not put:
            return {"id": a["id"], "status": a["status"], "go": False, "why": A[a["status"]]}
        if none := _dead(b, {"step": key, **shown}):
            return {"id": a["id"] if a else None, "status": "refused" if put else "waiting", "go": False, "why": none}
        approved = bool(a) and a["status"] == "allowed" and all(a[k] == x for k, x in shown.items())
        no = ""
        if not approved:
            yes, said = bizproc_partner.allowance(b, ps, amount, qty, currency=cur, action_id=a["id"] if a else None)
            no = "" if yes else said
        if a:
            if action_sha(a) != action_sha(shown):
                P.close_task(b["id"], a["task_id"])
            db.update("bizproc_actions", "id", a["id"], {**shown, "updated_at": now, "result": db.jdump(
                {k: x for k, x in (db.jload(a["result"], {}) or {}).items() if k != "put_away"})})
        else:
            aid = db.insert("bizproc_actions", {"business_id": b["id"], "step": key, "ref": ref, **shown,
                                                "status": "waiting", "created_at": now, "updated_at": now})
            a = {"id": aid, "task_id": None}
        a = db.q1("SELECT * FROM bizproc_actions WHERE id=?", (a["id"],)) or {}
        if not no:
            _set_action(a, "sent", "", sent_at=now, by=by, run=run.token[:8] if run else "")
            P.close_task(b["id"], a["task_id"])
            events.emit("system", f"Process step “{s['title']}” asks {ps['name']}: {what}",
                        business_id=b["id"], run_id=run_id)
            return {"id": a["id"], "status": "sent", "go": True, "why": A["go"]}
        db.update("bizproc_actions", "id", a["id"], {"status": "waiting", "why": P._text(no, 500)})
        tid, title = _item(b, {**a, "why": P._text(no, 500)}, s, ps)
        if tid != a["task_id"]:
            db.notify(b["id"], "info", f"“{b.get('name')}”: {title}", task_id=tid)
            events.state(b["id"], P.SIGNAL)
        return {"id": a["id"], "status": "waiting", "go": False, "why": f"{A['waiting']}: {no}"}


def _item(b: dict, a: dict, s: dict, ps: dict) -> tuple[int, str]:
    """The one checklist item of a request that waits for the member: (its id, its title)."""
    from . import bizproc_partner
    A = WORDS["ask"]
    title = A["task"].format(partner=bizproc_partner.short_names(b["id"])[ps["id"]], what=a["what"][:150])
    tid = P.upsert_task(b, f"{ACTION_REF}{a['id']}", title, A["task_body"].format(
        title=s["title"], partner=ps["name"], what=a["what"], ref=a["ref"], why=a["why"],
        cost=f"{a['amount']:,.2f} {a['currency']}" if a["amount"] else A["free"],
        qty=f"\nUnits: {a['qty']:g}" if a["qty"] else ""))
    if tid != a["task_id"]:
        db.update("bizproc_actions", "id", a["id"], {"task_id": tid})
    return tid, title


def mend(b: dict) -> None:
    """bizproc_tasks.mend, under bizproc._lock: a request that waits has its item, one without an answer its issue."""
    for t in db.q("SELECT t.id, a.status FROM tasks t JOIN bizproc_actions a ON t.ref=? || a.id AND a.business_id="
                  "t.business_id WHERE t.business_id=? AND t.status='open' AND a.status!='waiting'", (ACTION_REF, b["id"])):
        P.close_task(b["id"], t["id"], "dismissed" if t["status"] == "refused" else "done")
    rows = db.q("SELECT * FROM bizproc_actions WHERE business_id=? AND status IN ('waiting','unknown')", (b["id"],))
    if not rows:
        return
    told = {i["key"] for i in P.open_issues(b["id"])}
    v, partners = P.current(b["id"]), P.partner_rows(b["id"])
    for a in rows:
        if a["status"] == "unknown":
            if f"action:{a['id']}" not in told:
                _tell_unknown(b, a, a["why"])
        elif not _dead(b, a):
            _item(b, a, P.step_of(v, a["step"]), partners[a["partner_id"]])


def _of_the_past(b: dict, a: dict, ps: dict) -> None:
    """A request to the partner before: it stays on record under a ref of its own, and nobody has to decide it."""
    why = WORDS["ask"]["asked_other"].format(name=ps["name"])
    db.update("bizproc_actions", "id", a["id"], {"ref": f"{a['ref'][:100]} (#{a['id']})"})
    if a["status"] not in ("confirmed", "failed", "refused"):
        _set_action(a, "refused", why, put_away=True, was=a["why"])
        P.close_task(b["id"], a["task_id"])
    P.close_issue(b, f"action:{a['id']}", why)


def _asked_again(b: dict, a: dict, ref: str) -> dict:
    res = db.jload(a["result"], {}) or {}
    db.update("bizproc_actions", "id", a["id"], {"ref": ref})
    if res.get("put_away") and res.get("sent_at"):
        why = res.get("was") or WORDS["ask"]["lost"]
        _set_action(a, "unknown", why, put_away=False)
        _tell_unknown(b, {**a, "ref": ref}, why)
    return db.q1("SELECT * FROM bizproc_actions WHERE id=?", (a["id"],)) or {}


def _tell_unknown(b: dict, a: dict, text: str) -> None:
    A = WORDS["ask"]
    ps = P.partner_rows(b["id"]).get(a["partner_id"] or 0)
    name = ps["name"] if ps else "the partner"
    P.open_issue(b, f"action:{a['id']}", A["unknown_title"].format(what=a["what"][:150]), A["unknown_body"].format(
        partner=name, what=a["what"], ref=a["ref"], text=text), step=a["step"], partner_id=a["partner_id"],
        flow_id=a["flow_id"])


def _tell_failed(b: dict, a: dict, text: str) -> None:
    A, ps = WORDS["ask"], P.partner_rows(b["id"]).get(a["partner_id"] or 0)
    P.open_issue(b, f"action:{a['id']}", A["failed_title"].format(what=a["what"][:150]), A["failed_body"].format(
        partner=ps["name"] if ps else "The partner", what=a["what"], ref=a["ref"], text=text or "no reason given"),
        waits="robot", step=a["step"], partner_id=a["partner_id"], flow_id=a["flow_id"])


def _replaces(new: dict, old: dict) -> bool:
    def follows(ref: str) -> bool:
        return bool(re.fullmatch(re.escape(ref) + r"-\d{1,2}", new["ref"]))
    base = re.sub(r"-\d{1,2}$", "", old["ref"])
    return follows(old["ref"]) or (base != old["ref"] and follows(base) and bool(db.q1(
        "SELECT 1 FROM bizproc_actions WHERE business_id=? AND step=? AND flow_id IS ? AND ref=? AND status='failed'",
        (old["business_id"], old["step"], old["flow_id"], base))))


def _refusals_over(b: dict, done: dict | None = None) -> None:
    from . import bizproc_flow
    for i in P.open_issues(b["id"]):
        if not i["key"].startswith("action:") or i["waits"] != "robot" or \
                done and (done["step"], done["flow_id"]) != (i["step"], i["flow_id"]):
            continue
        if done:
            old = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND business_id=?",
                        (int(i["key"].split(":", 1)[1]), b["id"]))
            if not old or done["id"] <= old["id"] or not _replaces(done, old):
                continue
        if done or i["flow_id"] and not any(i["step"] in places for places in
                                            bizproc_flow.balances(i["flow_id"]).values()):
            P.close_issue(b, i["key"], WORDS["ask"]["failed_over"])


def _unanswered(b: dict, key: str = "", now: float | None = None) -> None:
    """Requests that were sent and whose result will not come any more — the run that sent them is over, or (sent by hand, or before the app started again) SENT_MAX_S have passed: unknown."""
    now = time.time() if now is None else now
    for a in db.q("SELECT * FROM bizproc_actions WHERE business_id=? AND status='sent' AND (step=? OR ?='')",
                  (b["id"], key, key)):
        res = db.jload(a["result"], {}) or {}
        live = _running.get((b["id"], a["step"]))
        if live and res.get("run") == live.token[:8]:
            continue
        if not (key and res.get("run")) and now - float(res.get("sent_at") or a["updated_at"]) < SENT_MAX_S:
            continue
        with P._lock:
            cur = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND status='sent'", (a["id"],))
            if cur:
                _set_action(cur, "unknown", WORDS["ask"]["lost"])
                _tell_unknown(b, cur, WORDS["ask"]["lost"])


def _decidable(b: dict, aid: Any, who: str, states: tuple[str, ...]) -> dict:
    A = WORDS["ask"]
    if not caller.is_member(who):
        raise P.Refused(A["member_only"])
    a = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND business_id=?", (aid, b["id"])) \
        if isinstance(aid, int) and not isinstance(aid, bool) else None
    if not a:
        raise P.Invalid(A["gone"])
    if a["status"] not in states:
        raise P.Refused(A["state"].format(status=a["status"]))
    return a


def _dead(b: dict, a: dict) -> str:
    """Why nothing would send this request any more ('' = something may): its step, its partner or its portfolio's units are gone, or another partner carries out the step."""
    A = WORDS["ask"]
    if not P.step_of(P.current(b["id"]), a["step"]):
        return A["no_step"].format(step=a["step"])
    ps = P.partner_rows(b["id"]).get(a["partner_id"] or 0)
    if not ps:
        return A["no_partner"]
    if ps["status"] in OUT_OF_USE:
        return A["closed"].format(name=ps["name"])
    if _row(b["id"], a["step"]).get("partner_id") != ps["id"]:
        return A["other"].format(name=ps["name"])
    f = db.q1("SELECT status FROM bizproc_flows WHERE id=?", (a["flow_id"],)) if a["flow_id"] else None
    return A["flow_over"] if f and f["status"] != "open" else ""


def _put_away(b: dict) -> None:
    """Requests nothing would send any more leave the member's list, with the reason."""
    for a in db.q("SELECT * FROM bizproc_actions WHERE business_id=? AND status IN ('waiting','allowed')", (b["id"],)):
        with P._lock:
            a = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND status IN ('waiting','allowed')", (a["id"],))
            why = _dead(b, a) if a else ""
            if not why:
                continue
            _set_action(a, "refused", why, put_away=True)
            P.close_task(b["id"], a["task_id"])
        events.emit("system", f"Request to a partner put away: {a['what']}. {why}", business_id=b["id"])
        events.state(b["id"], P.SIGNAL)


def approve_action(b: dict, aid: int, who: str, sha: str | None = None) -> dict:
    """The member's yes to one request, exactly as it was shown (`sha`: action_sha of what they read; another one is refused); on an unknown one: send it again."""
    with P._lock:
        a = _decidable(b, aid, who, ("waiting", "unknown"))
        if sha is not None and sha != action_sha(a):
            raise P.Refused(WORDS["ask"]["changed"])
        if why := _dead(b, a):
            raise P.Refused(why)
        _set_action(a, "allowed", "", approved_at=time.time())
        P.close_task(b["id"], a["task_id"])
        if _row(b["id"], a["step"]).get("status") == "active":
            P.update_step(b["id"], a["step"], next_at=time.time())
    return _decided(b, a, "approved")


def refuse_action(b: dict, aid: int, who: str, why: str = "") -> dict:
    """The member's no (or, to an unknown one: leave it): this ref never goes out."""
    with P._lock:
        a = _decidable(b, aid, who, ("waiting", "allowed", "unknown"))
        _set_action(a, "refused", _mask(why, 500), refused_at=time.time())
        P.close_task(b["id"], a["task_id"], "dismissed")
    return _decided(b, a, "refused")


def _decided(b: dict, a: dict, word: str) -> dict:
    P.close_issue(b, f"action:{a['id']}", f"the member {word} it")
    events.emit("user", f"Request to a partner {word}: {a['what']}", business_id=b["id"])
    P.settle(b)
    events.state(b["id"], P.SIGNAL)
    return db.q1("SELECT * FROM bizproc_actions WHERE id=?", (a["id"],)) or {}


def task_closed(t: dict, op: str, who: str) -> None:
    """The member ticked, put away or opened again a request's checklist item (anyone else is refused before: bizproc_ops.members_ref)."""
    try:
        ref = str(t.get("ref") or "")
        if not ref.startswith(ACTION_REF) or op not in ("done", "dismiss", "reopen") or not caller.is_member(who):
            return
        b = db.business(t["business_id"])
        if not b:
            return
        with P._lock:
            a = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND business_id=?", (int(ref[len(ACTION_REF):]),
                                                                                     b["id"]))
            if not a or a["task_id"] != t["id"]:
                P.close_task(b["id"], t["id"])
                return
            if op == "reopen":
                _reopened(b, a, t)
                return
            try:
                (approve_action if op == "done" else refuse_action)(b, a["id"], who)
            except P.Refused as e:
                _show_status(b, a, t)
                if op == "done" and a["status"] in ("refused", "waiting"):
                    db.notify(b["id"], "warn", f"“{b.get('name')}”: " + (WORDS["ask"]["was_refused"].format(
                        what=a["what"][:150]) if a["status"] == "refused" else e.words), task_id=t["id"])
    except Exception as e:
        events.emit("error", f"the request of item #{t.get('id')} was not decided: {type(e).__name__}: {e}",
                    business_id=t.get("business_id"))


def _show_status(b: dict, a: dict, t: dict) -> None:
    """The item's own status follows the request's, whatever was clicked."""
    st = {"waiting": "open", "refused": "dismissed"}.get(a["status"], "done")
    if (db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],)) or {}).get("status") not in (None, st):
        db.update("tasks", "id", t["id"], {"status": st, "updated_at": time.time()})
        for x in ("tasks", "checklist"):
            events.state(b["id"], x)


def _reopened(b: dict, a: dict, t: dict) -> None:
    """The member opened the item again: what was not sent waits for them again; what was, cannot be taken back."""
    A, res = WORDS["ask"], db.jload(a["result"], {}) or {}
    if a["status"] == "waiting":
        return
    if a["status"] in ("allowed", "refused") and not res.get("sent_at") and not res.get("put_away"):
        _set_action(a, "waiting", A["reopened"], approved_at=None, refused_at=None)
        _decided(b, a, "opened again")
        return
    if a["status"] == "allowed" and res.get("sent_at"):
        _set_action(a, "unknown", A["reopened"])
        _tell_unknown(b, a, A["reopened"])
        P.settle(b)
    P.close_task(b["id"], t["id"])
    if res.get("sent_at"):
        db.notify(b["id"], "info", f"“{b.get('name')}”: {A['too_late'].format(what=a['what'][:150])}")
    events.state(b["id"], P.SIGNAL)
