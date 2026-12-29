"""A question that only waited for a key or a login closes by itself once it is saved."""
from __future__ import annotations

import re
import time

from . import db, events

NAME_MIN = 4
_NOT_A_TASK = frozenset(("portfolio", "menu", "fit", "trade", "cart", "order", "line", "lot", "position", "attempt"))
HELD = ("paused", "archived", "budget", "resources", "escalated")

WORDS = {
    "over": "({names} {is_are} saved in the Vault: the robot goes on)",
    "over_running": "({names} {is_are} saved in the Vault, and the robot is at work again)",
    "saved": "{names} {is_are} saved in the Vault",
    "cart_login": "(the login was saved: press the button again)",
    "event": "question #{id} is closed: {names} {is_are} saved in the Vault, and the robot waited for nothing else we "
             "know of",
    "steer": "The app resumed you by itself: {names}, which you waited for, {is_are} saved in the Vault now. The "
             "member wrote no answer. {how} If you still need something else from the member, ask for exactly that.",
    "meanwhile": "Your last run ended waiting for the member, but {names} {was_were} saved in the Vault before it "
                 "ended. The member wrote no answer. {how} Continue. If you still need something else from the member, "
                 "ask for exactly that.",
}


def _say(key: str, names: list[str], **kw) -> str:
    many = len(names) > 1
    return WORDS[key].format(names=", ".join(f"“{n}”" for n in names), is_are="are" if many else "is",
                             was_were="were" if many else "was", **kw)


def _named(t: dict, said: str) -> bool:
    name = str(t.get("vault_name") or "")
    if len(name) >= NAME_MIN and re.search(rf"(?<![\w@/-])(?<!\w\.){re.escape(name)}(?![\w@-]|\.\w)", said):
        return True
    return any((m.group(1) or "").lower() not in _NOT_A_TASK
               for m in re.finditer(rf"(?:(\w+)\s+)?(?<![\w&])#{int(t['id'])}(?!\w)", said))


def of_run(bid: str, run: dict) -> list[dict]:
    start = float(run.get("started_at") or run.get("created_at") or 0)
    said = str(run.get("summary") or "")
    out = []
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND list='checklist' AND vault_name!='' AND created_at<=? "
                  "ORDER BY id", (bid, float(run.get("ended_at") or time.time()))):
        if t.get("run_id") != run["id"] and not _named(t, said):
            continue
        if t["status"] != "open":
            closed = float(t.get("updated_at") or t["created_at"] or 0)
            if closed < start or db.q1("SELECT 1 FROM vault_audit WHERE run_id=? AND ts>=? AND (name=? OR asked=?) "
                                       "LIMIT 1", (run["id"], closed, t["vault_name"], t["vault_name"])):
                continue
        out.append(t)
    return out


def _all_saved(bid: str, rows: list[dict]) -> bool:
    from . import registration, vault
    return bool(rows) and all(t["status"] == "done" and vault.request_state(t) == "saved"
                              and vault.met(t["vault_name"], bid) for t in rows) \
        and not registration.held(t["id"] for t in rows)


def _else_asked(bid: str, run: dict) -> bool:
    """Whether that run also waits for something else the app can see: an open checklist item of the member that is no Vault request, filed by the run or named by its number in its words."""
    said = str(run.get("summary") or "")
    return any(t.get("run_id") == run["id"] or _named(t, said) for t in db.q(
        "SELECT * FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND owner='user' AND "
        "COALESCE(vault_name,'')='' AND title NOT LIKE 'Optional:%'", (bid,)))


def _names(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(t["vault_name"] for t in rows))


def _how(bid: str, names: list[str]) -> str:
    """Where the robot reads each entry (vault.answer_text: the names, never a value)."""
    from . import vault
    return " ".join(vault.answer_text(n, row) for n in names if (row := vault.met(n, bid)))


def _need_user(run: dict | None) -> bool:
    """A main run that ended `hcb blocked --reason need_user` — not one that waits for the browser the member has."""
    from . import orchestrator
    return bool(run) and run.get("signal") == "blocked" and \
        str(run.get("signal_reason") or "").split(":", 1)[0].strip() == "need_user" and \
        not orchestrator.waits_for_browser(run)


def due(bid: str) -> dict | None:
    """The app's general question of this business that is over, and whether closing it resumes the robot: {q, names, resume} — None when there is none, or when anything speaks against it."""
    from . import instrument, orchestrator, risk_step, safety
    b = db.business(bid)
    if not b or b["status"] not in ("needs_user", "running"):
        return None
    waits = b["status"] == "needs_user"
    q = orchestrator.waited_question(bid) if waits else db.q1(
        "SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND created_by='supervisor' AND "
        "title=? ORDER BY id DESC LIMIT 1", (bid, risk_step.GENERIC_QUESTION))
    if not q or q.get("created_by") != "supervisor" or q.get("title") != risk_step.GENERIC_QUESTION or \
            q.get("category") or q.get("ref") or db.jload(q.get("options"), []):
        return None
    asked = float(q.get("created_at") or 0)
    run = db.q1("SELECT * FROM runs WHERE business_id=? AND kind='main' AND created_at<=? ORDER BY created_at DESC "
                "LIMIT 1", (bid, asked))
    if not _need_user(run) or float(run.get("ended_at") or run["created_at"] or 0) > asked:
        return None
    if waits and (orchestrator.last_main(bid)["id"] != run["id"] or orchestrator.main_active(bid)
                  or instrument.holds_answer(b, q) or not safety.allow("run", b)[0]):
        return None
    rows = of_run(bid, run)
    if _else_asked(bid, run):
        return None
    return {"q": q, "names": _names(rows), "resume": waits} if _all_saved(bid, rows) else None


def release(bid: str) -> int | None:
    """Close the business's general question when all it waited for is saved (due), and resume the robot that stands still on it; the question's id, or None."""
    from . import codex_runner, orchestrator, warmup
    d = due(bid)
    if not d:
        return None
    q, names = d["q"], d["names"]
    if not codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, answer_seen=1, "
                              "updated_at=? WHERE id=? AND status='open'",
                              (_say("over" if d["resume"] else "over_running", names), time.time(), q["id"])):
        return None
    events.state(bid, "tasks")
    if d["resume"] and (db.business(bid) or {}).get("status") == "needs_user":
        orchestrator.resume(bid, _say("steer", names, how=_how(bid, names)), who=warmup.APP)
    return q["id"]


def saved_meanwhile(bid: str, run: dict) -> str:
    try:
        rows = of_run(bid, run) if _need_user(run) else []
        if not _all_saved(bid, rows) or _else_asked(bid, run):
            return ""
        names = _names(rows)
        return _say("meanwhile", names, how=_how(bid, names))
    except Exception as e:
        _log(bid, e)
        return ""


def cart_logins(bid: str | None = None) -> list[dict]:
    from . import orchestrator, placing, portfolio, sizing, vault
    out = []
    for q in db.q("SELECT q.id, q.business_id, q.created_at, r.role, r.signal, r.signal_reason, r.summary, r.meta FROM "
                  "tasks q JOIN runs r ON r.id=q.run_id WHERE q.list='question' AND q.status='open' AND q.category=? "
                  "AND r.role LIKE ?" + (" AND q.business_id=?" if bid else "") + " ORDER BY q.id",
                  (orchestrator.SUBTASK_CATEGORY, f"{sizing.CART_ROLE}:%", *([bid] if bid else []))):
        tid = q["role"].partition(":")[2]
        t = portfolio._row(int(tid)) if tid.isdigit() else None
        b = db.business(q["business_id"])
        if not t or not b or b["status"] in HELD or t["business_id"] != b["id"] or not sizing._no_login_run(q, t):
            continue
        since = [e for e in vault.list_entries(business_id=b["id"])
                 if e["has_secret"] and vault.saved_at(e) > float(q["created_at"] or 0)]
        site = placing.site_for(b, t)[0] if since else ""
        entry = placing.vault_entry(b, site, since) if site else None
        if entry:
            out.append({"id": q["id"], "business_id": b["id"], "trade": t["id"], "entry": entry["name"]})
    return out


def put_away_cart_logins(bid: str | None = None) -> list[dict]:
    """Those questions put away."""
    from . import codex_runner
    done = [q for q in cart_logins(bid) if codex_runner.claim(
        "UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, answer_seen=1, updated_at=? WHERE id=? AND "
        "status='open'", (WORDS["cart_login"], time.time(), q["id"]))]
    for one in dict.fromkeys(q["business_id"] for q in done):
        events.state(one, "tasks")
    return done


def after_save(bids: set[str], only: str | None = None) -> set[str]:
    went = set()
    for bid in sorted(b for b in bids if b):
        try:
            d = due(bid)
            tid = release(bid) if d else None
            if tid:
                events.emit("supervisor", _say("event", d["names"], id=tid), business_id=bid)
                if d["resume"]:
                    went.add(bid)
        except Exception as e:
            _log(bid, e)
    try:
        put_away_cart_logins(only)
    except Exception as e:
        _log(only, e)
    return went


def _log(bid: str | None, e: Exception) -> None:
    print(f"[vault] what waited for a saved entry ({bid or 'every business'}): {type(e).__name__}", flush=True)


def review(b: dict, apply: bool) -> list[dict]:
    out = []
    d = due(b["id"])
    if d and (not apply or release(b["id"])):
        out.append({"check": "vault_wait_over", "problem": "A question that only waited for a Vault entry is still "
                    "open", "evidence": f"question #{d['q']['id']}; {_say('saved', d['names'])}",
                    "fix": "closed the question and resumed the robot" if d["resume"] else
                           "closed the question (the business runs already)", "applied": apply})
    for q in (put_away_cart_logins if apply else cart_logins)(b["id"]):
        out.append({"check": "vault_cart_login_saved", "problem": "A cart robot's question about a missing login is "
                    "still open", "evidence": f"question #{q['id']} of portfolio #{q['trade']}; “{q['entry']}” was "
                    "saved since",
                    "fix": "put the question away (the cart's button starts a robot again)", "applied": apply})
    return out
