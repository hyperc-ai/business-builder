from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import bizproc as P, bizproc_tasks, db, events

PASS_S = 60.0
ISSUE_REF = "process:"
PAY_REF = "process-pay:"
MEMBER_REFS = bizproc_tasks.MEMBER_REFS
ITEM_OPS = ("answer", "done", "reopen", "dismiss")
KEEP_DAYS = 400
DAY = 86400.0
ASK_ENDED = ("confirmed", "failed", "refused")

WORDS = {
    "closed_by": "closed by {who}",
    "pay_changed": "Nothing is recorded: the amount changed since your page showed “{shown}”. The item now says “{title}”. "
                   "If you paid the earlier amount, open the Execute tab and press “{button}” beside that entry under "
                   "“{section}”. It records exactly that entry.",
    "pay_unseen": "Nothing is recorded. Reload the page, read the amount again, then press Done.",
    "flow_version": ("A portfolio is followed by a version of the process that is gone",
                     "portfolio #{trade} (flow {flow}) names version {version}, the process is at {now}",
                     "moved to the current version"),
    "flow_lost": "none: the business has no process any more, ask the robot to write it down again",
    "no_script": ("A step is marked as running but has no script",
                  "step “{key}” is active and names no script", "set back to not started"),
    "issue_over": ("An issue of the process is open although its cause is gone",
                   "“{title}” ({key}): {why}", "closed"),
    "gone": {
        "flow": "its portfolio has left the process",
        "step": "its step is no longer in the process",
        "action": "the request was decided",
        "entry": "the amount is no longer disputed",
        "statement": "the statement is settled",
        "partner": "the partner is no longer in use",
        "incident": "the step's code works again",
        "task": "its checklist item was closed",
    },
}


def _log(bid: str | None, what: str, e: BaseException) -> None:
    events.emit("error", f"Process: {what} failed: {type(e).__name__}: {str(e)[:300]}", business_id=bid)



def put_away(b: dict) -> int:
    """What waits for the member and nobody needs any more, once no robot works on the business (bizproc_robot.busy)."""
    from . import bizproc_partner, bizproc_robot, mailplug
    if bizproc_robot.busy(b):
        return 0
    return mailplug.withdraw_unneeded(b) + bizproc_partner.withdraw_set_up(b)


def pass_business(b: dict, now: float | None = None) -> None:
    """One business with a process."""
    from . import bizproc_code, bizproc_flow, bizproc_money, bizproc_partner
    now = time.time() if now is None else now
    steps: tuple[tuple[str, Callable[[], Any]], ...] = (
        ("following the portfolios", lambda: bizproc_flow.sync(b, now)),
        ("looking for late units", lambda: bizproc_flow.overdue(b, now)),
        ("looking for old facts", lambda: bizproc_partner.stale_facts(b, now)),
        ("looking at the partners' accounts", lambda: bizproc_money.pay_tasks(b, now)),
        ("writing the kit", lambda: bizproc_code.refresh_kit(b)),
        ("putting away what nobody needs", lambda: put_away(b)),
        ("working out the state", lambda: P.settle(b)))
    for what, fn in steps:
        try:
            fn()
        except Exception as e:
            _log(b["id"], what, e)


def run_pass(now: float | None = None) -> int:
    """Every business that has a process and is not archived; how many."""
    n = 0
    for r in db.q("SELECT DISTINCT business_id FROM bizproc_versions"):
        b = db.business(r["business_id"])
        if b and b["status"] != "archived":
            pass_business(b, now)
            n += 1
    return n


_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def _guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        _log(None, "the pass", e)


def tick() -> None:
    """ops.tick: a pass in its own thread, at most every PASS_S."""
    t = _bg["thread"]
    if not P.enabled() or (t is not None and t.is_alive()) or time.time() - _bg["last"] < PASS_S:
        return
    _bg["last"] = time.time()
    _bg["thread"] = threading.Thread(target=_guarded, daemon=True, name="process-pass")
    _bg["thread"].start()



def members_ref(ref: Any) -> bool:
    """Whether a checklist item decides what only the member may decide (never an agent, never a guest)."""
    return bizproc_tasks.members_ref(ref)


def answer_refusal(t: dict) -> str:
    """app.task_op: an item of the process takes no written answer ('' = it is none)."""
    return bizproc_tasks.WORDS["no_answer"] if bizproc_tasks.is_item(t) else ""


def item_refusal(tid: int, op: str, body: Any) -> str:
    """app.task_op, under bizproc._lock and before the item is written: why this click decides nothing ('' = it may)."""
    from . import bizproc_view, bizproc_words
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,)) or {}
    if op in ("done", "dismiss") and t.get("status") != "open":
        return bizproc_tasks.WORDS["decided"]
    if not str(t.get("ref") or "").startswith(PAY_REF):
        b = db.business(t.get("business_id") or "")
        if not b:
            return ""
        return bizproc_view.WORDS["err"]["archived"] if b["status"] == "archived" else \
            bizproc_tasks.refusal(b, t, op, body)
    if op != "done":
        return ""
    shown = body.get("shown") if isinstance(body, dict) else None
    if not isinstance(shown, str) or not shown.strip():
        return WORDS["pay_unseen"]
    if shown.strip() == t["title"].strip():
        from . import bizproc_money
        return "" if db.q1("SELECT 1 FROM bizproc_entries WHERE business_id=? AND ref=? AND kind='paid' AND "
                           "status='expected'", (t["business_id"], f"{bizproc_money.OWN_REF}pay:{tid}")) else \
            bizproc_tasks.WORDS["decided"]
    U = bizproc_words.UI
    return WORDS["pay_changed"].format(shown=shown.strip()[:200], title=t["title"], section=U["sections"]["money"],
                                       button=U["money"]["ops"]["settle"][0])


def task_closed(t: dict, op: str, who: str, body: Any = None) -> dict:
    """app.task_op: a checklist item was ticked, put away or opened again."""
    from . import bizproc_code, bizproc_money, bizproc_partner, mailplug
    for fn in (bizproc_partner.task_closed, bizproc_money.task_closed, bizproc_code.task_closed, mailplug.task_closed,
               _issue_task):
        try:
            fn(t, op, who)
        except Exception as e:
            _log(t.get("business_id"), f"checklist item #{t.get('id')}", e)
    if not bizproc_tasks.is_item(t):
        return {}
    try:
        bizproc_tasks.task_closed(t, op, who, body)
        if b := db.business(t.get("business_id") or ""):
            P.settle(b)
        now = db.q1("SELECT status FROM tasks WHERE id=?", (t.get("id"),)) or {}
        return bizproc_tasks.after(t, op) if now.get("status") == "done" else {}
    except Exception as e:
        _log(t.get("business_id"), f"checklist item #{t.get('id')}", e)
        return {}


def _issue_task(t: dict, op: str, who: str) -> None:
    ref = str(t.get("ref") or "")
    if not ref.startswith(ISSUE_REF) or t.get("list") != "checklist" or not ref[len(ISSUE_REF):].isdigit():
        return
    b = db.business(t["business_id"])
    r = db.q1("SELECT * FROM bizproc_issues WHERE id=? AND business_id=?", (int(ref[len(ISSUE_REF):]),
                                                                            t["business_id"]))
    if not b or not r:
        return
    if op in ("done", "dismiss"):
        close_issue(b, r, who)
    elif op == "reopen" and r["status"] == "closed":
        with P._lock:
            if db.q1("SELECT 1 FROM bizproc_issues WHERE business_id=? AND key=? AND status='open'",
                     (b["id"], r["key"])):
                return
            db.update("bizproc_issues", "id", r["id"], {"status": "open", "closed_at": None, "closed_why": "",
                                                        "task_id": t["id"], "updated_at": time.time()})
        P.settle(b)
        events.state(b["id"], P.SIGNAL)


def close_issue(b: dict, issue: dict, who: str) -> bool:
    """The member (or their agent) says it is solved."""
    if issue["status"] != "open":
        return False
    done = P.close_issue(b, issue["key"], WORDS["closed_by"].format(who=who))
    events.emit("user", f"Execute: “{issue['title']}” closed by {who}", business_id=b["id"])
    events.state(b["id"], P.SIGNAL)
    return done


def stop_business(bid: str) -> None:
    """An archive, a delete: the step scripts stop (the robots' runs stop with every other run of the business)."""
    from . import bizproc_code
    try:
        bizproc_code.stop_business(bid)
    except Exception as e:
        _log(bid, "stopping the step scripts", e)


def stop_all() -> None:
    """The app stops."""
    from . import bizproc_code
    try:
        bizproc_code.stop_all()
    except Exception as e:
        _log(None, "stopping the step scripts", e)



def _finding(check: str, words: tuple[str, str, str], fixed: bool, otherwise: str = "none", **kw: Any) -> dict:
    return {"check": f"process_{check}", "problem": words[0], "evidence": words[1].format(**kw),
            "fix": words[2] if fixed else otherwise, "applied": fixed}


def _cause_gone(i: dict, *, steps: dict, flows: dict, actions: dict, entries: dict, statements: dict,
                partners: dict, tasks: dict) -> str:
    """Why an open issue is about nothing any more ('' = it may still be): read from the row its key names."""
    kind, _, rest = i["key"].partition(":")
    head = rest.split(":")[0]
    n = int(head) if head.isdigit() else 0
    if kind == "overdue" and flows.get(n) != "open":
        return "flow"
    if kind == "action" and actions.get(n) != "unknown":
        return "action"
    if kind == "dispute" and entries.get(n) != "disputed":
        return "entry"
    if kind == "statement" and statements.get(n) != "differs":
        return "statement"
    if kind == "stale_facts" and partners.get(n, {}).get("status") in (None, "refused", "dropped"):
        return "partner"
    if kind == "down" and rest in steps and not steps[rest]["incident"]:
        return "incident"
    if i["step"] and i["step"] not in steps and not (kind in bizproc_tasks.DECIDED and bizproc_tasks.undecided(i)):
        return "step"
    if i["waits"] == "member" and i["task_id"] and tasks.get(i["task_id"]) in ("done", "dismissed", "answered") and not (
            kind in bizproc_tasks.DECIDED and bizproc_tasks.undecided(i)):
        return "task"
    return ""


def review(b: dict, now: float, apply: bool = True) -> list[dict]:
    """reconcile.check_process: [{check, problem, evidence, fix, applied}] of what no pass put right — an open flow on a version that is gone, a step active with no script, an open issue whose cause is gone."""
    from . import bizproc_flow
    bid = b["id"]
    flows = db.q("SELECT f.*, v.id AS known FROM bizproc_flows f LEFT JOIN bizproc_versions v ON v.id=f.version_id AND "
                 "v.business_id=f.business_id WHERE f.business_id=? AND f.status='open'", (bid,))
    issues, steps = P.open_issues(bid), P.step_rows(bid)
    if not flows and not issues and not steps:
        return []
    out: list[dict] = []
    v = P.current(bid)
    lost = [f for f in flows if not f["known"]]
    if lost and v and apply:
        bizproc_flow.sync(b, now)
    for f in lost:
        out.append(_finding("flow_version", WORDS["flow_version"], bool(v and apply),
                            "none" if v else WORDS["flow_lost"], trade=f["trade_id"], flow=f["id"],
                            version=f["version_id"] or "none", now=v["seq"] if v else "none"))
    for key, r in steps.items():
        if r["status"] == "active" and not r["script"]:
            if apply:
                P.update_step(bid, key, status="draft", next_at=None)
            out.append(_finding("no_script", WORDS["no_script"], apply, key=key))
    if issues:
        state = lambda table: {r["id"]: r["status"] for r in db.q(
            f"SELECT id, status FROM {table} WHERE business_id=?", (bid,))}
        have = {"steps": steps, "flows": {f["id"]: "open" for f in flows}, "partners": P.partner_rows(bid),
                "actions": state("bizproc_actions"), "entries": state("bizproc_entries"),
                "statements": state("bizproc_statements"), "tasks": {r["id"]: r["status"] for r in db.q(
                    "SELECT id, status FROM tasks WHERE business_id=? AND ref LIKE ?", (bid, ISSUE_REF + "%"))}}
        for i in issues:
            why = _cause_gone(i, **have)
            if not why:
                continue
            if apply:
                P.close_issue(b, i["key"], WORDS["gone"][why])
            out.append(_finding("issue_over", WORDS["issue_over"], apply, title=i["title"], key=i["key"],
                                why=WORDS["gone"][why]))
    if apply and out:
        P.settle(b)
        events.state(bid, P.SIGNAL)
    return out



def prune(now: float | None = None, dry: bool = False) -> int:
    from . import mailplug
    before = (time.time() if now is None else now) - KEEP_DAYS * DAY
    ended = "flow_id IN (SELECT id FROM bizproc_flows WHERE status!='open' AND ended_at<?)"
    n = 0
    with P._lock:
        for table in (*P.TABLES, *mailplug.TABLES):
            n += _drop(table, "business_id NOT IN (SELECT id FROM businesses)", (), dry)
        n += _drop("bizproc_moves", "flow_id NOT IN (SELECT id FROM bizproc_flows)", (), dry)
        n += _drop("bizproc_notes", "at<?", (before,), dry)
        n += _drop("bizproc_issues", "status='closed' AND closed_at<?", (before,), dry)
        n += _drop("bizproc_actions", f"status IN ({','.join('?' * len(ASK_ENDED))}) AND {ended}",
                   (*ASK_ENDED, before), dry)
        where = f"evidence!='{{}}' AND {ended}"
        n += int((db.q1(f"SELECT COUNT(*) n FROM bizproc_moves WHERE {where}", (before,)) or {}).get("n") or 0)
        if not dry:
            db.x(f"UPDATE bizproc_moves SET evidence='{{}}' WHERE {where}", (before,))
    return n


def _drop(table: str, where: str, args: tuple, dry: bool) -> int:
    n = int((db.q1(f"SELECT COUNT(*) n FROM {table} WHERE {where}", args) or {}).get("n") or 0)
    if n and not dry:
        db.x(f"DELETE FROM {table} WHERE {where}", args)
    return n
