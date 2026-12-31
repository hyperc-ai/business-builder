from __future__ import annotations

import math
import re
import threading
import time
import uuid
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

from . import bizproc as P, bizproc_ops, bizproc_tasks, bizproc_words, caller, db, events

router = APIRouter()

NOTES_MAX = 20
ISSUE_TEXT = 600
LOG_EVERY_S = 600.0
CELL = {"done": "passed", "now": "here", "overdue": "late", "ahead": "ahead"}
HEAD_CELLS, LAST_CELL = ("created", "bought"), "settled"
MEMBER_STEPS = ("request", "mail", "setup", "approve", "login", "pay", "once", "reply", "job", "switch", "selling",
                "gate", "variant")

WORDS = {
    "none": {
        "intro": "This tab shows every step from buying a portfolio to selling its last unit, who does each step, and "
                 "which steps can run without you.",
        "press": "“{button}” starts a robot that writes the steps down and looks for a company or a service to do each "
                 "one. It buys nothing, and it contacts nobody without your approval.",
        "soon": " The robot also starts by itself soon.",
        "main": " The robot also starts by itself when its current work on this business is done.",
        "stage": " The robot also starts by itself when this business is set up.",
        "again": "The robot tried and did not finish. Press “{button}” to start it again.",
        "start": "Start the robot of this business first. The steps are written down after that.",
        "refused": "The robot cannot start now: {why}.",
        "question": "The robot started on this and waits for your answer to its question.",
        "archived": "This business is archived. Unarchive it to have its process written down.",
    },
    "channel": {
        "app": "This app", "exit": "This app's exit system", "write_off": "This app",
        "api": "Its interface", "api_partner": "{name}, over its interface",
        "code": "The app's own code", "code_partner": "{name}, followed by code",
        "mail": "Mail", "mail_partner": "{name}, by mail",
        "agent": "An AI robot", "agent_partner": "{name}, done there by an AI robot",
        "member": "You, by hand", "member_partner": "You, with {name}",
    },
    "unlimited": "no limit, as {name} says",
    "scale": {
        "need": "A unit usually earns {profit} ({basis}), so {target} a month takes {need} a day.",
        "today": "A unit usually earns {profit} ({basis}). You already buy {need} a day, more than {target} a "
                 "month takes, so every step must carry that.",
        "none": "How many units a day that takes is not known yet: the first portfolio P34 selects says what a unit "
                "usually earns.",
        "silent": "How many units a day that takes is not known yet: the portfolios so far do not say what a unit earns. "
                  "Ask the robot to work it out.",
        "now": "Now: {per_day} a day ({basis}). At that profit a unit it is about {month} a month.",
        "plan": "Expected: {per_day} a day ({basis}). At that profit a unit it is about {month} a month.",
        "carries": "The services chosen now can carry enough for about {month} of profit a month. “{step}” carries the "
                   "least.",
    },
    "buy": {"on": "The robot places each portfolio within the limits you set.",
            "off": "The robot prepares each order and you place it."},
    "mark": {"test": "test trade", "no_money": "no real money"},
    "test_steer": "Test this step again now, up to the last click, and record it (`hcb process tried`).",
    "asked_here": "they asked the process's robot on the Execute tab",
    "asked_again": "No answer came, so nobody knows whether it was done. Approve sends it again.",
    "action": {
        "assess": "Assess the process", "ask": "Ask the robot", "review": "Look for another way",
        "answer": "Answer the robot's question",
        "request": "Decide a request to {name}",
        "mail": {"waiting": "Read the message to {name}", "manual": "Send the message to {name}",
                 "failed": "Check the message to {name}", "unconfirmed": "Check the message to {name}"},
        "setup": "Set up {name}", "approve": "Approve {name}", "pay": "Pay {name}", "issue": "Open the task",
        "login": "Save a login the robot needs", "test": "Do what the test needs", "exit": "Set a price",
        "content": "Update a listing",
        "gate": "Decide on automatic selling", "selling": "Decide how the positions are sold",
        "once": "Do a step once", "reply": "Paste the reply from {name}", "job": "Start the robot again",
        "variant": "Decide on a variant",
        "a_partner": "a partner",
    },
    "action_tip": {
        "assess": "Start a robot that writes down each step and looks for a way to run it without a person (uses robot tokens)",
        "ask": "Start a robot that goes on with what is still missing (uses robot tokens)",
        "review": "Start a robot that looks for another company or service for the step that does not scale (uses robot "
                  "tokens)",
        "tasks": "Open it on the Tasks tab",
    },
    "robot": {"queued": "{title} (waiting for its turn)"},
    "said": {
        "asked": "The robot starts on it.", "scale": "Saved. Every step is checked against it now.",
        "run": "It is running. The result appears in the step.", "pause": "Paused.", "resume": "Running again.",
        "repair": "The robot repairs it.", "rework": "Sent to the robot.",
        "find": "The robot looks for a way without a person.", "build": "The robot builds it and tests it.",
        "test": "The robot tests it again. It buys and sells nothing.",
        "approve": "Approved.", "drop": "The robot looks for another partner.", "confirm": "Confirmed.",
        "move": "The count is corrected.", "mail_sent": "Sent.", "mail_manual": "Approved. Now send it yourself.",
        "mail_dismiss": "Put away.", "mail_marked": "Marked as sent.", "mail_reply": "Saved.",
        "settle": "Recorded as paid.", "dispute": "It is out of the balance until it is agreed.",
        "resolve": "It counts again.", "void": "Cancelled.", "accept": "Their total is taken.",
        "action_approve": "Approved. It goes out once.", "action_refuse": "Refused. It does not go out.",
        "issue": "Closed. It opens again if the app sees it once more.",
        "limits": "Saved.", "once": "Recorded as done.", "setup": "Saved. The robot checks it now.",
        "setup_next": "Saved. The robot checks it now. Next: approve {name}, so that orders can go out.",
    },
    "err": {
        "agent": "Only the member decides this, on the business's Execute tab: partners, messages, requests and money.",
        "guest": "Only the owner of this app decides this: partners, messages, requests and money.",
        "gone": "It is not there any more. Reload the tab.",
        "reload": "target: the profit a month that counts as scalable. The page is older than the app: reload it",
        "body": "an object is expected",
        "steer": "steer: say what the robot should change, 1 to 4000 characters",
        "secret": "{field}: it contains a password or a key; save it in the Vault instead",
        "sha": "sha: the message as the page showed it; reload the tab and read it again",
        "action_sha": "sha: the request as the page showed it; reload the tab and read it again",
        "terms_sha": "sha: the partner as the page showed it; reload the tab and read it again",
        "shown": "{field} and currency: the amount the page showed; reload the tab and read it again",
        "amount_changed": "It is {now} now, not {shown}. Nothing was recorded. Read it again, then decide.",
        "robot_busy": "A robot already works on this process. Ask again when it is done.",
        "archived": "This business is archived. Unarchive it first.",
        "mail_failed": "It was not sent: {why}",
    },
}



_logged: dict[tuple[str, str], float] = {}


def _part(b: dict, name: str, fn: Callable[[], Any], empty: Any) -> Any:
    try:
        return fn()
    except Exception as e:
        k = (b["id"], name)
        if time.time() - _logged.get(k, 0) > LOG_EVERY_S:
            _logged[k] = time.time()
            events.emit("error", f"Execute tab: {name} could not be read: {type(e).__name__}: {str(e)[:300]}",
                        business_id=b["id"])
        return empty


def _finite(v: Any) -> Any:
    """JSON has no NaN: one bad number in a row must not take the whole answer down."""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _finite(x) for k, x in v.items()}
    return [_finite(x) for x in v] if isinstance(v, (list, tuple)) else v


def _short(text: Any, cap: int) -> str:
    s = str(text or "").strip()
    return s if len(s) <= cap else s[:cap].rsplit(" ", 1)[0].rstrip(",.;: ") + " …"


def _plain(md: Any) -> str:
    """A markdown text as one line of sentences."""
    lines = (re.sub(r"[*`#>|]+", "", x).strip(" -") for x in str(md or "").split("\n"))
    return " ".join(x if x[-1] in ".:!?" else f"{x}." for x in lines if x)


def _n(v: float) -> str:
    if 0 < v < 0.001:
        return "less than 0.001"
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.1f}".rstrip("0").rstrip(".") if abs(v) >= 1 else f"{v:.2g}"


def _of_units(v: float) -> str:
    n = _n(v)
    return f"{n} unit" if n == "1" else f"{n} units"


def view(b: dict, guest: bool = False) -> dict:
    """The whole tab."""
    from . import bizproc_flow, bizproc_money, bizproc_partner, bizproc_sync, mailplug
    bid, archived = b["id"], b.get("status") == "archived"
    ev = _part(b, "the state", lambda: P.evaluate(b), None) or _stored(b)
    sr = _part(b, "the state's row", lambda: P._state_row(bid), {})
    load = _part(b, "the volume", lambda: bizproc_partner.design_load(b), None)
    partners = _part(b, "partners", lambda: bizproc_partner.view(b), {"rows": []})
    flows = _part(b, "portfolios", lambda: bizproc_flow.view(b), {"rows": [], "more": 0})
    mail = _part(b, "mail", lambda: mailplug.view(b), {"plug": None, "waiting": [], "recent": [], "unknown": []})
    books = _part(b, "accounts", lambda: bizproc_money.view(b), {"rows": [], "statements": [], "entries": []})
    names = _part(b, "the partners' names", lambda: bizproc_partner.short_names(bid), {})
    actions = _part(b, "requests", lambda: _actions(bid, names), [])
    letters = [m for k in ("waiting", "recent", "unknown") for m in mail[k]]
    for r in ([*partners["rows"], *letters, *actions] if guest or archived else []) + \
            ([*books["entries"], *books["statements"]] if guest else []):
        r["can"] = []
        r.pop("approve", None)
    tasks = _part(b, "tasks", lambda: bizproc_tasks.shortlist(b), [])
    robot = _part(b, "the robot", lambda: _robot(b), None)
    issues = [{**{k: i[k] for k in ("id", "key", "level", "waits", "step", "partner_id", "flow_id", "title", "task_id",
                                    "opened_at")}, "body": _short(re.sub(r"\n{2,}", "\n", i["body"]), ISSUE_TEXT)}
              for i in ev["issues"]]
    same = sr.get("state") == ev["state"]
    buys = {s["key"] for s in ((ev["version"] or {}).get("doc") or {}).get("steps") or [] if s["kind"] == "buy"}
    if ev["state"] == "none":
        reason, action = _part(b, "the first view", lambda: _none(b), ("", None))
    else:
        reason, action = ev["reason"], _part(b, "the next step", lambda: _action(b, ev, robot, tasks), None)
    status = {"state": ev["state"], "dot": ev["dot"], **P.said(ev["state"], ev["by_hand"], ev["partly"]),
              "intro": WORDS["none"]["intro"] if ev["state"] == "none" else "",
              "reason": reason, "since": sr.get("since") if same else None, "established": ev["established"],
              "robot": robot, "action": None if guest and (action or {}).get("op") in MEMBER_STEPS else action,
              "ask": _part(b, "the robot's button", lambda: _ask(b, ev, robot, action), ""),
              **_part(b, "why no robot starts", lambda: _held(b, ev, robot, action), {"question": None, "held": ""}),
              "note": WORDS["err"]["guest"] if guest else ""}
    return _finite({
        "status": status,
        "scale": _part(b, "the scale", lambda: _scale(b, sr, ev, load), {"target": None}),
        "process": _part(b, "the steps", lambda: _process(b, ev, load, guest, tasks), None),
        "portfolios": {"buy": _part(b, "automatic buying", lambda: _buy(b), None),
                       "rows": _part(b, "portfolio rows", lambda: [_portfolio(r, buys) for r in flows["rows"]], []),
                       "places": _part(b, "the steps units pass", lambda: [
                           {"key": s["key"], "title": s["title"]} for s in bizproc_flow.unit_steps(ev["version"])], []),
                       "more": flows["more"]},
        "partners": {**partners, "currency": _part(b, "the currency", lambda: bizproc_partner.currency_of(b), "USD")},
        "money": books,
        "mail": mail,
        "actions": actions,
        "sync": _part(b, "the comparison", lambda: bizproc_sync.view(b),
                      {"in_sync": None, "sources": [], "checks": []}),
        "issues": issues,
        "notes": _part(b, "notes", lambda: db.q(
            "SELECT id, kind, step, ok, text, run_id, at FROM bizproc_notes WHERE business_id=? ORDER BY id DESC LIMIT "
            "?", (bid, NOTES_MAX)), []),
        "tasks": tasks,
        "words": bizproc_words.UI})


def _stored(b: dict) -> dict:
    """What `settle` last kept, when the state cannot be worked out now: the steps are shown without a state."""
    s = P.summary(b)
    return {"state": s["state"], "dot": s["dot"], "reason": s["reason"], "steps": {}, "established": False,
            "by_hand": False, "partly": False,
            "issues": _part(b, "issues", lambda: P.open_issues(b["id"]), []),
            "version": _part(b, "the record", lambda: P.current(b["id"]), None)}


def _scale(b: dict, sr: dict, ev: dict, load: dict | None) -> dict:
    from . import bizproc_partner as part
    W, d, cur = WORDS["scale"], load or {}, part.currency_of(b)
    money, whole = (lambda v: part._money(v, cur)), (lambda v: part.amount(v, cur))
    target, general = P.target_of(b["id"]), P.general_target()
    earns, need = d.get("profit_unit"), d.get("need_per_day")
    said = [W["today" if d["by"] == "today" else "need"].format(
        profit=money(earns), basis=d["profit_basis"], target=whole(target), need=_of_units(need))] if need else [
            W["silent" if d.get("silent") else "none"]]
    if d.get("profit_month") is not None:
        said.append(W["now" if d["measured"] else "plan"].format(per_day=_of_units(d["per_day"]), basis=d["basis"],
                                                                month=part.about(d["profit_month"], cur)))
    carries, step = _narrowest(b, ev) if earns else (None, None)
    if carries is not None:
        carries = carries * part.MONTH_DAYS * earns
        said.append(W["carries"].format(month=part.about(carries, cur), step=step["title"]))
    return {"target": target, "own": sr.get("profit_target") is not None, "general": general, "currency": cur,
            "general_words": whole(general), "need_per_day": need, "per_day": d.get("per_day"), "profit_unit": earns,
            "carries_month": carries, "words": " ".join(said)}


def _narrowest(b: dict, ev: dict) -> tuple[float | None, dict | None]:
    from . import bizproc_partner as part
    rows, partners = P.step_rows(b["id"]), P.partner_rows(b["id"])
    got = []
    for s in ((ev["version"] or {}).get("doc") or {}).get("steps") or []:
        if not s["required"] or s["per"] == "once":
            continue
        x, row = ev["steps"].get(s["key"]) or {}, rows.get(s["key"]) or {}
        if x.get("state") in (None, "searching") or row.get("verdict") or row.get("mode") == "member":
            return None, None
        p = partners.get(row.get("partner_id") or 0)
        if p and (cap := part._capacity(p)) is not None:
            got.append((cap, s))
    return min(got, key=lambda x: x[0]) if got else (None, None)


def _process(b: dict, ev: dict, load: dict | None, guest: bool = False, tasks: list[dict] = ()) -> dict | None:
    from . import bizproc_auto, bizproc_code, bizproc_flow, bizproc_partner, bizproc_robot
    v = ev["version"]
    if not v:
        return None
    bid, now = b["id"], time.time()
    rows, partners = P.step_rows(bid), P.partner_rows(bid)
    units = _part(b, "the steps' units", lambda: _units(bid), {})
    late: dict[str, float] = {}
    for x in _part(b, "late units", lambda: bizproc_flow._late(bid, v, now), []):
        late[x["step"]] = late.get(x["step"], 0.0) + x["qty"]
    out = []
    at_work = _part(b, "the robot at work", lambda: bizproc_robot.working(b), None)
    free = _part(b, "whether a robot may start", lambda: _may_ask(b, at_work), True)
    buying = _part(b, "the market's cart", lambda: bizproc_auto.buying(b), False)
    work = _part(b, "what is to build", lambda: bizproc_robot._work(b, ev, rows, partners), [])
    todo = {k for k, _, _ in work if ev["steps"][k]["state"] not in ("live", "attention")}
    names = _part(b, "the partners' names", lambda: bizproc_partner.short_names(bid), {})
    mine = {} if guest else {t["ref"]: t for t in tasks}
    for s in v["doc"]["steps"]:
        r, x = rows.get(s["key"]) or {}, ev["steps"].get(s["key"]) or {}
        now = bizproc_auto.busy(s, x, at_work, todo)
        p = partners.get(r.get("partner_id") or 0)
        code = bizproc_code.code_view(b, r) if r else None
        here, passed = units.get(s["key"], (0.0, 0.0))
        out.append({
            **{k: s[k] for k in ("key", "kind", "title", "what", "done_when", "required", "per", "days", "needs")},
            "state": x.get("state") or "", "dot": P.STEP_DOT.get(x.get("state") or "", "gray"),
            "label": bizproc_auto.label(s, r, x, now), "why": x.get("why") or "",
            "reason": x.get("reason") or "", "working": now, "run_id": at_work["run_id"] if now else None,
            "stages": _part(b, "the stages of a step", lambda s=s, r=r, x=x, p=p: bizproc_auto.stages(b, s, r, x, p), []),
            "switch": None if guest or b.get("status") == "archived" else bizproc_auto.switch(s, x),
            "task": _step_task(s, p, names, mine),
            "check": s["key"] in todo and {w for k, w, _ in work if k == s["key"]} == {"check"},
            "channel": {"mode": r.get("mode") or "", "words": _channel(r, p, names),
                        "partner": {"id": p["id"], "name": names.get(p["id"]) or p["name"]} if p else None,
                        "why": r.get("channel_why") or ""},
            "capacity": _capacity(bizproc_partner.fit(b, s, p, load), p) if p and s["per"] != "once" else None,
            "units": {"here": round(here, 9), "overdue": round(late.get(s["key"], 0.0), 9), "passed": round(passed, 9)},
            "code": code, "design": r.get("design") or "", "can": _step_ops(
                b, x, code, r, s["key"] in todo, free, buying and
                bizproc_auto.touches_cart(v["doc"]["steps"], s, r), bool((load or {}).get("silent")))})
    return {"seq": v["seq"], "summary": v["doc"]["summary"], "goods": v["doc"]["goods"], "order": v["doc"]["order"],
            "by": v["by"], "at": v["created_at"], "steps": out}


def _step_task(s: dict, p: dict | None, names: dict[int, str], mine: dict[str, dict]) -> dict | None:
    """The member's own task a step waits for: its partner's approval, or the step they do once: {label, tip, href}."""
    t = mine.get(f"{bizproc_tasks.TERMS}{p['id']}") if p else None
    if t:
        label = WORDS["action"]["approve"].format(name=names.get(p["id"]) or p["name"])
    elif t := mine.get(f"{bizproc_tasks.ONCE}{s['key']}"):
        label = WORDS["action"]["issue"]
    return {"label": label, "tip": WORDS["action_tip"]["tasks"], "href": t["href"]} if t else None


def _channel(r: dict, p: dict | None, names: dict[int, str]) -> str:
    W, mode = WORDS["channel"], r.get("mode") or ""
    p = p and {**p, "name": names.get(p["id"]) or p["name"]}
    if not mode:
        return p["name"] if p else ""
    if mode == "app":
        return W.get(r["engine"]) or W["app"]
    return W[f"{mode}_partner"].format(name=p["name"]) if p else W[mode]


def _capacity(fit: dict, p: dict) -> dict:
    return {"has": fit["capacity"], "need": fit["need"],
            "words": WORDS["unlimited"].format(name=p["name"]) if fit["unlimited"] else ""}


def _may_ask(b: dict, at_work: dict | None) -> bool:
    """A click that asks the robot would be taken now: none works (one the app only queued gives way), it waits for no answer, and robots may start here."""
    from . import bizproc_robot, safety
    if at_work and (at_work["status"] != "queued" or at_work["member"]):
        return False
    return bool(safety.allow("run", b, member=True)[0]) and not bizproc_robot._asks_member(b["id"], bizproc_robot.ROLE)


def _step_ops(b: dict, x: dict, code: dict | None, row: dict, to_build: bool, free: bool, cart: bool,
              silent: bool) -> list[str]:
    """What the member can press at a step."""
    from . import bizproc_auto, bizproc_partner
    if b.get("status") == "archived":
        return []
    ops = []
    if x.get("state") and free:
        if x["state"] in ("searching", "unscalable"):
            ops += [] if x.get("reason") == bizproc_partner.NO_LOAD and not silent else ["find"]
        elif cart:
            pass
        elif to_build:
            ops.append("build")
        elif row.get("mode") == "app" and row.get("engine") in bizproc_auto.ENGINES and x["state"] in ("setup", "live"):
            ops.append("test")
    if code:
        if x.get("state") == "failed" or code["incident"] or (code["failures"] and not code["running"]):
            ops.append("repair")
        if code["status"] == "paused":
            ops.append("resume")
        else:
            ops += [] if code["running"] or code["for_another"] else ["run"]
            ops.append("pause")
    return [*ops, "rework"]


def _units(bid: str) -> dict[str, tuple[float, float]]:
    """{step: (units there now in portfolios still on their way, units that went on from it)}."""
    here: dict[str, float] = {}
    passed: dict[str, float] = {}
    for r in db.q("SELECT m.frm, m.dst, m.kind, f.status='open' AS open, SUM(m.qty) AS q FROM bizproc_moves m JOIN "
                  "bizproc_flows f ON f.id=m.flow_id WHERE m.business_id=? GROUP BY m.frm, m.dst, m.kind, open",
                  (bid,)):
        if r["open"]:
            here[r["dst"]] = here.get(r["dst"], 0.0) + r["q"]
            here[r["frm"]] = here.get(r["frm"], 0.0) - r["q"]
        if r["kind"] == "adjust":
            passed[r["dst"]] = passed.get(r["dst"], 0.0) - r["q"]
        else:
            passed[r["frm"]] = passed.get(r["frm"], 0.0) + r["q"]
    return {k: (max(0.0, here.get(k, 0.0)), max(0.0, passed.get(k, 0.0))) for k in {*here, *passed}}


def _buy(b: dict) -> dict:
    from . import execution
    on = bool(b.get("autopilot"))
    return {"switch": execution.switch_words(b)["enter_state"], "on": on, "words": WORDS["buy"]["on" if on else "off"]}


def _portfolio(r: dict, buys: set[str]) -> dict:
    """One portfolio of bizproc_flow.view in the page's terms: the page draws created, bought, the ends and settled itself, so only the steps' cells go."""
    cells = list(r["track"])
    for k in HEAD_CELLS:
        if cells and cells[0]["key"] == k:
            cells.pop(0)
    if cells and cells[-1]["key"] == LAST_CELL:
        cells.pop()
    track = [{**c, "state": CELL[c["state"]]} for c in cells]
    mark = "test" if r["test"] else "no_money" if r["no_money"] else ""
    moved = any(c["qty"] and c["key"] not in buys for c in track)
    stage = "running" if r["stage"] == "bought" and moved else r["stage"]
    return {**{k: v for k, v in r.items() if k not in ("flow_id", "test", "no_money", "can")}, "flow": r["flow_id"],
            "stage": stage, "track": track, "mark": mark, "mark_words": WORDS["mark"].get(mark, "")}


def _actions(bid: str, names: dict[int, str]) -> list[dict]:
    """The requests to partners that wait for the member: not within the approved terms, or sent with no answer."""
    from . import bizproc_code
    out = []
    for a in db.q("SELECT * FROM bizproc_actions WHERE business_id=? AND status IN ('waiting','unknown') ORDER BY id",
                  (bid,)):
        why = f"{a['why']}. {WORDS['asked_again']}" if a["why"] and a["status"] == "unknown" else \
            WORDS["asked_again"] if a["status"] == "unknown" else a["why"]
        out.append({"id": a["id"], "step": a["step"], "partner": {"id": a["partner_id"], "name": names.get(
            a["partner_id"], "")} if a["partner_id"] else None, "what": a["what"], "qty": a["qty"],
            "amount": a["amount"], "currency": a["currency"], "why": why, "status": a["status"], "at": a["created_at"],
            "sha": bizproc_code.action_sha(a), "can": ["approve", "refuse"]})
    return out


def _robot(b: dict) -> dict | None:
    """What a robot of the process does now: the one running, else the one waiting for its turn."""
    from . import bizproc_robot
    r = bizproc_robot.working(b)
    return r and {"job": r["job"], "run_id": r["run_id"], "words": WORDS["robot"].get(r["status"], "{title}").format(
        title=r["words"])}


def _question(b: dict) -> dict | None:
    """The robot's own open question: only its answer goes on, no click starts another robot (bizproc_robot.queue)."""
    from . import bizproc_robot as robot
    q = robot._asks_member(b["id"], robot.ROLE)
    return {"op": "answer", "label": WORDS["action"]["answer"], "tip": WORDS["action_tip"]["tasks"],
            "href": f"#/b/{b['id']}/tasks?q={q}"} if q else None


def _robot_op(b: dict, name: str) -> dict | None:
    """A button that starts a robot (post_assess finds the job that is needed), or the way to the question it waits for; None when none may start now, also not for the member's click."""
    from . import safety
    if q := _question(b):
        return q
    return {"op": "assess", "label": WORDS["action"][name], "tip": WORDS["action_tip"][name]} if \
        safety.allow("run", b, member=True)[0] else None


def _ask(b: dict, ev: dict, robot: dict | None, action: dict | None) -> str:
    if not ev["version"] or robot or b.get("status") == "archived" or (action or {}).get("op") in ("assess", "answer"):
        return ""
    return (_robot_op(b, "ask") or {}).get("op", "").replace("answer", "")


def _held(b: dict, ev: dict, robot: dict | None, action: dict | None) -> dict:
    from . import safety
    out: dict[str, Any] = {"question": None, "held": ""}
    if not ev["version"] or robot or b.get("status") == "archived":
        return out
    ok, why = safety.allow("run", b, member=True)
    out["held"] = "" if ok else WORDS["none"]["refused"].format(why=why.rstrip("."))
    if (action or {}).get("op") != "answer":
        out["question"] = _question(b)
    return out


def _none(b: dict) -> tuple[str, dict | None]:
    from . import bizproc_robot as robot, instrument, safety
    W, N = WORDS["none"], robot.WORDS["not_now"]
    if b.get("status") == "archived":
        return W["archived"], None
    if not b.get("started"):
        return W["start"], None
    ok, why = safety.allow("run", b, member=True)
    if not ok:
        return W["refused"].format(why=why.rstrip(".")), None
    if q := _question(b):
        return W["question"], q
    held = robot.not_now(b) if P.enabled() else N["old"]
    if held == N["stage"] and instrument.current(b["id"]) and robot.not_now({**b, "stage": "monitor"}) == N["old"]:
        held = N["old"]
    say = W["press"] + {"": W["soon"], N["main"]: W["main"], N["stage"]: W["stage"]}.get(held, "")
    if not held and not robot.next_job(b):
        say = W["again"]
    return say.format(button=WORDS["action"]["assess"]), _robot_op(b, "assess")


def _action(b: dict, ev: dict, robot: dict | None, tasks: list[dict]) -> dict | None:
    """The member's one next step: the first of their tasks, else — when no robot works — asking one, or None when nothing is left to do."""
    st = ev["state"]
    if b.get("status") == "archived" or st == "assessing" and not tasks:
        return None
    tasks = [t for t in tasks if t["kind"] != "reply"]
    if tasks:
        t = tasks[0]
        return {"op": t["kind"], "label": _label(b, t), "tip": WORDS["action_tip"]["tasks"], "href": t["href"]}
    if robot:
        return None
    if st == "unscalable":
        return _robot_op(b, "review")
    return _robot_op(b, "ask") if st in ("sourcing", "setup") and not ev.get("by_hand") else _question(b)


def _label(b: dict, t: dict) -> str:
    """The button of a task: what the member does there, with the partner's short name."""
    from . import bizproc_partner
    W, kind, ref = WORDS["action"], t["kind"], t["ref"]
    if kind == "switch":
        return bizproc_tasks._switch_words(ref)[0]
    n = next((int(x) for x in ref.split(":") if x.isdigit()), 0)
    row: dict = {}
    if kind in ("request", "mail"):
        row = db.q1(f"SELECT partner_id, status FROM {'bizproc_actions' if kind == 'request' else 'bizproc_mail'} WHERE "
                    "id=?", (n,)) or {}
        n = row.get("partner_id") or 0
    elif kind == "reply":
        n = (db.q1("SELECT partner_id FROM bizproc_mail WHERE id=?", (n,)) or {}).get("partner_id") or 0
    words = W["mail"].get(row.get("status") or "") or W["mail"]["waiting"] if kind == "mail" else W[kind]
    return words.format(name=bizproc_partner.short_names(b["id"]).get(n) or W["a_partner"])



def _say(fn: Callable[[], Any]) -> Any:
    """Do it, with the subsystem's two errors as the app's own answers."""
    try:
        return fn()
    except P.Invalid as e:
        raise HTTPException(422, {"errors": e.errors})
    except P.Refused as e:
        raise HTTPException(409, e.words)


def _member(request: Request) -> str:
    from . import app_access
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, WORDS["err"]["agent"])
    if app_access.viewer(request)["guest"]:
        raise HTTPException(403, WORDS["err"]["guest"])
    return who


def member_only(request: Request) -> None:
    from . import app_access
    try:
        app_access._member_only(request)
    except HTTPException as e:
        raise HTTPException(e.status_code, WORDS["err"]["agent" if caller.of(request)["agent"] else "guest"])


def _alive(bid: str) -> dict:
    b = P.biz(bid)
    if b["status"] == "archived":
        raise HTTPException(409, WORDS["err"]["archived"])
    return b


def _own(table: str, bid: str, rid: int) -> dict:
    r = db.q1(f"SELECT * FROM {table} WHERE id=? AND business_id=?", (rid, bid))
    if not r:
        raise HTTPException(404, WORDS["err"]["gone"])
    return r


def _as_shown(r: dict, field: str, body: dict) -> None:
    """The member's click is about the amount they read: a row that says another one since (a corrected total, the partner's own bill) is not decided by it."""
    from . import bizproc_money as money
    v, cur = body.get(field), body.get("currency")
    if P._num(v) is None or isinstance(v, str) or not isinstance(cur, str):
        raise HTTPException(422, {"errors": [WORDS["err"]["shown"].format(field=field)]})
    if (money._cents(v), cur) != (money._cents(r[field]), r["currency"]):
        raise HTTPException(409, WORDS["err"]["amount_changed"].format(now=money.money(r[field], r["currency"]),
                                                                       shown=money.money(v, cur)))


def _step(b: dict, key: str) -> None:
    if not P.step_of(P.current(b["id"]), key):
        raise HTTPException(404, WORDS["err"]["gone"])


def _done(bid: str, said: str, **more: Any) -> dict:
    events.state(bid, P.SIGNAL)
    return {"ok": True, "said": WORDS["said"].get(said, said), **more}


def _first(b: dict, who: str, role: str, queue: Callable[[], Any]) -> Any:
    """Queue a robot; the member's own click goes to the robot slot kept for them, an agent's waits its turn."""
    from . import ui_slot
    return ui_slot.start_robot(b["id"], WORDS["asked_here"], role, queue) if caller.is_member(who) else queue()


def _queue(b: dict, job: str, who: str, *, steer: str = "", step: str = "", test: bool = True) -> str:
    """Ask the process's robot, as the member's click (or their agent's): its run's id."""
    from . import bizproc_code, bizproc_robot
    rid = _first(b, who, bizproc_robot.ROLE_OF[job], lambda: _say(lambda: bizproc_code._run_id(
        bizproc_robot.queue(b, job, who=who, steer=steer, step=step, member=True, test=test))))
    if not rid:
        raise HTTPException(409, WORDS["err"]["robot_busy"])
    return rid


@router.get("/api/businesses/{bid}/process")
def get_process(bid: str, request: Request):
    from . import app_access
    return view(P.biz(bid), guest=bool(app_access.viewer(request)["guest"]))


@router.post("/api/businesses/{bid}/process/assess")
def post_assess(bid: str, request: Request, body: dict = Body(default={})):
    from . import bizproc_robot
    b = _alive(bid)
    steer = _steer(body, empty=True)
    ev, needs, want = P.evaluate(b), bizproc_robot.needs(b), body.get("job")
    if isinstance(want, str) and want in needs:
        job, step = want, ""
    elif ev["state"] == "unscalable":
        red = [s["key"] for s in ev["version"]["doc"]["steps"] if s["required"] and
               ev["steps"][s["key"]]["state"] == "unscalable"]
        job, step = "source", red[0] if len(red) == 1 else ""
    else:
        job, step = next((j for j in needs if j != "talk" or not steer), "review"), ""
    return _done(bid, "asked", run_id=_queue(b, job, caller.label(request), steer=steer, step=step))


@router.post("/api/businesses/{bid}/process/check")
def post_check(bid: str, request: Request):
    b = _alive(bid)
    return _done(bid, "asked", run_id=_queue(b, "sync", caller.label(request)))


@router.post("/api/businesses/{bid}/process/review")
def post_review(bid: str, request: Request):
    b = _alive(bid)
    return _done(bid, "asked", run_id=_queue(b, "review", caller.label(request)))


@router.post("/api/businesses/{bid}/process/scale")
def post_scale(bid: str, request: Request, body: dict = Body(default={})):
    b = _alive(bid)
    if "target" not in body:
        raise HTTPException(422, WORDS["err"]["reload"])
    return _done(bid, "scale", **_say(lambda: P.set_target(b, body["target"], caller.label(request))))


@router.post("/api/businesses/{bid}/process/step/{key}/run")
def post_run(bid: str, key: str, request: Request):
    """Run now: started here, and done in its own thread (a script may take an hour)."""
    from . import bizproc_code as code
    b = _alive(bid)
    _step(b, key)

    def start() -> None:
        row = P.need_step(bid, key)[2]
        if not row["script"]:
            raise P.Refused(code.WORDS["file"]["none"].format(key=key, path=code.script_path(key)))
        if code.for_another(row):
            raise P.Refused(code.WORDS["run"]["another"].format(key=key))
        if (bid, key) in code._running:
            raise P.Refused(code.WORDS["run"]["busy"].format(key=key))
    _say(start)
    events.emit("user", f"Execute: the step “{key}” is run now, asked by {caller.label(request)}", business_id=bid)
    threading.Thread(target=code._run_guarded, args=(b, key), daemon=True, name=f"process-{bid}-{key}").start()
    return _done(bid, "run")


@router.post("/api/businesses/{bid}/process/step/{key}/{op}")
def post_step(bid: str, key: str, op: str, request: Request, body: dict = Body(default={})):
    from . import bizproc_code as code, bizproc_robot
    if op not in ("pause", "resume", "repair", "rework", "find", "build", "test"):
        raise HTTPException(404, WORDS["err"]["gone"])
    b, who = _alive(bid), caller.label(request)
    _step(b, key)
    if op == "rework":
        steer = _steer(body)
        x = P.evaluate(b)["steps"].get(key) or {}
        job = "source" if x.get("state") in ("searching", "unscalable") else "build"
        return _done(bid, "rework", run_id=_queue(b, job, who, steer=steer, step=key, test=False))
    if op in ("find", "build", "test"):
        return _done(bid, op, run_id=_queue(b, "source" if op == "find" else "build", who, step=key,
                                            steer=WORDS["test_steer"] if op == "test" else ""))
    if op == "repair":
        _first(b, who, bizproc_robot.FIX_ROLE, lambda: _say(lambda: code.repair(b, key, who))["run_id"])
    else:
        _say(lambda: {"pause": code.pause, "resume": code.resume}[op](b, key, who))
    return _done(bid, op)


def _steer(body: dict, empty: bool = False) -> str:
    """What the member typed for the robot; `empty`: it may be left out."""
    raw = body.get("steer")
    steer = raw.strip() if isinstance(raw, str) else ""
    errs = [] if 0 < len(steer) <= 4000 or empty and not steer and (raw is None or isinstance(raw, str)) else [
        WORDS["err"]["steer"]]
    if errs or (errs := _secret("steer", steer)):
        raise HTTPException(422, {"errors": errs})
    return steer


def _secret(field: str, text: str) -> list[str]:
    from . import secretscan
    return [WORDS["err"]["secret"].format(field=field)] if secretscan.find(text) else []


@router.post("/api/businesses/{bid}/process/partner/{pid}/{op}")
def post_partner(bid: str, pid: int, op: str, request: Request, body: dict = Body(default={})):
    from . import bizproc_partner as partner
    who = _member(request)
    b = _alive(bid)
    _own("bizproc_partners", bid, pid)
    if op == "approve":
        sha = body.get("sha")
        if not isinstance(sha, str) or not sha:
            raise HTTPException(422, {"errors": [WORDS["err"]["terms_sha"]]})
        with P._lock:
            p = P.partner_rows(bid)[pid]
            if sha != bizproc_tasks.terms_sha(b, p):
                raise HTTPException(409, bizproc_tasks.WORDS["changed"])
            _say(lambda: partner.approve(b, pid, body.get("terms"), who))
        said = _done(bid, "limits" if p["approved_at"] else "approve")
        now = P.partner_rows(bid)[pid]
        one = (P._num(now["terms"].get("max_unit")) is None) != (P._num(now["terms"].get("max_month")) is None)
        return {**said, "said": f"{said['said']} {partner.terms_words(b, now)}"} if one else said
    elif op == "drop":
        _say(lambda: partner.drop(b, pid, body.get("why"), by=who))
    elif op == "confirm":
        _say(lambda: partner.confirm(b, pid, body.get("why"), by=who))
    else:
        raise HTTPException(404, WORDS["err"]["gone"])
    return _done(bid, op)


@router.post("/api/businesses/{bid}/process/flow/{fid}/move")
def post_move(bid: str, fid: int, request: Request, body: dict = Body(default={})):
    """A count corrected by the member, or by their agent (kept as a robot's, with its name)."""
    from . import bizproc_flow
    b, who = P.biz(bid), caller.label(request)
    _own("bizproc_flows", bid, fid)
    why = P._text(body["why"], 1000) if isinstance(body.get("why"), str) else ""
    if not why:
        raise HTTPException(422, {"errors": [bizproc_flow.WORDS["err"]["why"]]})
    mv = _say(lambda: bizproc_flow.move(b, fid, body.get("line"), body.get("frm"), body.get("dst"), body.get("qty"),
                                        ref=f"by-hand:{uuid.uuid4().hex}", evidence={"who": who}, why=why,
                                        by="member" if caller.is_member(who) else "robot"))
    P.settle(b)
    return _done(bid, "move", move=mv)


@router.post("/api/businesses/{bid}/process/mail/{mid}/{op}")
def post_mail(bid: str, mid: int, op: str, request: Request, body: dict = Body(default={})):
    from . import mailplug
    who = _member(request)
    b = _alive(bid)
    _own("bizproc_mail", bid, mid)
    if op == "approve":
        sha = body.get("sha")
        if not isinstance(sha, str) or not sha:
            raise HTTPException(422, {"errors": [WORDS["err"]["sha"]]})
        m = _say(lambda: mailplug.approve(b, mid, who, sha=sha))
        said = {"manual": "mail_manual", "sent": "mail_sent"}.get(m["status"]) or \
            (WORDS["err"]["mail_failed"].format(why=m["why"]) if m["status"] == "failed" else m["label"])
    elif op == "dismiss":
        m, said = _say(lambda: mailplug.dismiss(b, mid, who)), "mail_dismiss"
    elif op == "sent":
        m, said = _say(lambda: mailplug.sent(b, mid, who)), "mail_marked"
    elif op == "reply":
        m, said = _say(lambda: mailplug.reply(b, mid, body.get("text"), who)), "mail_reply"
    else:
        raise HTTPException(404, WORDS["err"]["gone"])
    P.settle(b)
    return _done(bid, said, status=m["status"])


@router.post("/api/businesses/{bid}/process/entry/{eid}/{op}")
def post_entry(bid: str, eid: int, op: str, request: Request, body: dict = Body(default={})):
    from . import bizproc_money as money
    who = _member(request)
    b = P.biz(bid)
    why = body.get("why")
    with P._lock:
        r = _own("bizproc_entries", bid, eid)
        if op in ("settle", "resolve", "void"):
            _as_shown(r, "amount", body)
        if op == "settle":
            _say(lambda: money.settle_entry(b, eid, who))
        elif op in ("dispute", "resolve", "void"):
            _say(lambda: {"dispute": money.dispute_entry, "resolve": money.resolve_entry, "void": money.void_entry}[op](
                b, eid, who, why))
        else:
            raise HTTPException(404, WORDS["err"]["gone"])
    return _done(bid, op)


@router.post("/api/businesses/{bid}/process/statement/{sid}/accept")
def post_statement(bid: str, sid: int, request: Request, body: dict = Body(default={})):
    from . import bizproc_money
    who = _member(request)
    b = P.biz(bid)
    with P._lock:
        _as_shown(_own("bizproc_statements", bid, sid), "stated", body)
        _say(lambda: bizproc_money.accept_statement(b, sid, who))
    return _done(bid, "accept")


@router.post("/api/businesses/{bid}/process/action/{aid}/{op}")
def post_action(bid: str, aid: int, op: str, request: Request, body: dict = Body(default={})):
    from . import bizproc_code
    who = _member(request)
    b = _alive(bid)
    _own("bizproc_actions", bid, aid)
    if op == "approve":
        sha = body.get("sha")
        if not isinstance(sha, str) or not sha:
            raise HTTPException(422, {"errors": [WORDS["err"]["action_sha"]]})
        a = _say(lambda: bizproc_code.approve_action(b, aid, who, sha=sha))
    elif op == "refuse":
        a = _say(lambda: bizproc_code.refuse_action(b, aid, who, P._text(body.get("why"), 500)))
    else:
        raise HTTPException(404, WORDS["err"]["gone"])
    return _done(bid, f"action_{op}", status=a["status"])


@router.post("/api/businesses/{bid}/process/variant/{vid}/try")
def post_variant(bid: str, vid: int, request: Request, body: dict = Body(default={})):
    """The copy of this business on the path the member chose ({n, sha}: the one the page showed)."""
    from . import appstore, bizproc_variant, connections
    who = _member(request)
    b = _alive(bid)
    _own("bizproc_variants", bid, vid)
    accesses = connections.owner_refusal(request) is None
    try:
        got = _say(lambda: bizproc_variant.take(b, vid, body.get("n"), body.get("sha"), who, accesses=accesses))
    except appstore.NotEntitled as e:
        raise appstore.refusal(e, request)
    return _done(bid, **got)


@router.post("/api/businesses/{bid}/process/issue/{iid}/close")
def post_issue(bid: str, iid: int, request: Request):
    from . import bizproc_ops
    b, i = P.biz(bid), _own("bizproc_issues", bid, iid)
    if bizproc_ops.members_ref(f"{bizproc_ops.ISSUE_REF}{iid}"):
        member_only(request)
    with P._lock:
        if refusal := bizproc_tasks.issue_refusal(i):
            raise HTTPException(409, refusal)
        bizproc_ops.close_issue(b, i, caller.label(request))
    return _done(bid, "issue")
