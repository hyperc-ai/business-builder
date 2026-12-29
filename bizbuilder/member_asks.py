"""What waits for the member outside the Execute tab, each as one task of the Tasks page (member_tasks.py)."""
from __future__ import annotations

import contextlib
import hashlib
import time
from typing import Any

from . import caller, config, db, events, flags, member_tasks

PAID, PLACED, ESCALATED, BUDGET = "paid_check", "placed_check", "escalation", "token_budget"
SHORT = "cart_short"
DOUBT = (PAID, PLACED, SHORT)
EXIT, SCHEDULE = "exit_build", "schedule_proposal"
SERVICE, HEALTH, STORAGE, KEY = "service_change", "service_health", "data_full", "vault_key"
SITE, FRONT = "link_site", "link_front"
FRONT_REF = "link_front:window"
FRONT_KEEP_S = 86400
SITE_KEEP_S = 3 * 86400
STORAGE_ASK_S = 3 * 3600
APP_REF = "proposal:app"
EXPIRED_ASK_S = 7 * 86400
NOTE_WORDS = 4
EVERY_S = 60

WORDS = {
    "open_pf": "Open portfolio #{id}",
    "open_task": "Open the task",
    "paid_title": "Was portfolio #{id} paid at the market?",
    "paid_body": ("A robot tried to record this order, and the app could not confirm it: {why}. The order may be paid "
                  "already, so no robot pays it again and you should not either.\n\n**Check your orders at the market "
                  "first.** Then choose:\n\n* **{yes}** if you paid all of it. The app records {what}. If you got only a "
                  "part of it, press “I placed this order” on the portfolio's card instead: there you can change the "
                  "numbers.\n"
                  "* **{no}** if you find no payment."),
    "paid_expired": "\n\nThe portfolio has expired since. If it was paid, it still has to be recorded.",
    "paid_yes": "Yes, all of it was paid",
    "paid_no": "Nothing was paid — carry on",
    "paid_what": "{n} items for {total}",
    "paid_what_plain": "its {n} items",
    "paid_dismiss": "This question stays until you choose: a second payment for the same cart is possible otherwise. "
                    "Check your orders at the market, then choose one of the two answers.",
    "paid_bell": "“{name}”: portfolio #{id} may be paid already. Check your orders at the market and say so.",
    "paid_said_yes": "Recorded: portfolio #{id} is placed.",
    "placed_title": "Did you place portfolio #{id}?",
    "placed_body": ("The app has this portfolio as {status}, but the market shows an open position for it: {ids}.\n\n"
                    "* **{yes}** if you placed it: the app follows it from now on.\n* **{no}** if the position came "
                    "from something else: it is no longer linked to this portfolio."),
    "placed_yes": "It is placed",
    "placed_no": "That position is not from this portfolio",
    "placed_no_many": "None of these positions is from this portfolio",
    "placed_bell": "“{name}”: the market shows a position of portfolio #{id}, which is marked not placed. Which is "
                   "right?",
    "placed_said_yes": "Recorded: portfolio #{id} is placed and followed.",
    "placed_said_no": "Recorded: that is not from portfolio #{id}.",
    "esc_title": {"answered": "The HyperC team answered: go on with “{name}”?",
                  "closed": "The HyperC team closed the case: go on with “{name}”?",
                  "open": "“{name}” stands still: go on without the HyperC team?"},
    "esc_body": {"answered": "P34 could not finish a fit of this business, and the HyperC team looked at it. Their "
                             "answer:\n\n> {answer}",
                 "closed": "P34 could not finish a fit of this business. The HyperC team closed the case without an "
                           "answer.",
                 "open": "P34 could not finish a fit of this business. The HyperC team has the case and has not "
                         "answered yet."},
    "esc_alone": {True: "\n\nThe business goes on by itself with a new menu when menu #{n} ends{at}. You can also go on "
                        "now:",
                  False: "\n\nThis business makes no new menu until you choose:"},
    "esc_at": " ({at})",
    "esc_tail": ("\n\n* **{resume}**: the robot goes over the "
                 "data again and then asks P34 for a new fit.\n* **{refit}**: the same data goes to P34 once more. "
                 "It costs as much as any fit. Choose it when the problem was on P34's side and is fixed."),
    "esc_resume": {"answered": "Resume with their answer", "closed": "Resume", "open": "Resume without waiting"},
    "esc_refit": "Fit again unchanged",
    "esc_link": "Open the business",
    "esc_bell": {True: "“{name}” waits after its case with the HyperC team. It goes on by itself when menu #{n} "
                       "ends{at}. You can go on now.",
                 False: "“{name}” makes no new menu until you say how it goes on after its case with the HyperC team."},
    "esc_said": "The business goes on.",
    "exit_title": "Nothing sells the positions of “{name}”: try again, or sell by hand?",
    "exit_body": ("The robot that builds the selling system could not finish it:\n\n> {why}\n\nIt does not try again by "
                  "itself.\n\n* **{rebuild}**: the robot tries once more. If you know what went wrong, type it in your "
                  "own words instead: the robot reads your note.\n* **{hand}**: you sell the positions yourself."),
    "exit_title_old": "The new selling system of “{name}” could not be built: try again?",
    "exit_body_old": ("The robot that builds the new selling system could not finish it:\n\n> {why}\n\nThe one from "
                      "before stays in use. The robot does not try again by itself.\n\n* **{rebuild}**: the robot "
                      "tries once more. If you know what went wrong, type it in your own words instead: the robot reads "
                      "your note.\n* **{hand}**: nothing changes."),
    "exit_keep": "Keep the one from before",
    "exit_bell_old": "“{name}”: the new selling system could not be built. The one from before stays in use. Try "
                     "again?",
    "exit_said_keep": "The selling system from before stays in use. “{button}” on the Execute tab starts the robot again at "
                      "any time.",
    "exit_words": "Nothing was started. Choose one of the answers ({options}), or write what went wrong in a full "
                  "sentence: the robot reads it.",
    "exit_why_tries": "It tried {n} times and its checks still fail: {items}.",
    "exit_why_gate": "Its last checks could not run for a day: the machine had too little free memory.",
    "exit_rebuild": "Rebuild it",
    "exit_hand": "I sell by hand",
    "exit_bell": "“{name}”: the system that sells your positions could not be built. Try again, or sell by hand?",
    "exit_said_rebuild": "The robot builds it again.",
    "exit_said_hand": "Recorded: you sell by hand. “{button}” on the Execute tab starts the robot "
                      "again at any time.",
    "exit_busy": "The robot is building it already.",
    "exit_secret": "This looks like a password or a key. Leave it out: the robot must never read one.",
    "exit_link": "Open the checks",
    "sched_title": "Change when “{name}” makes its menus?",
    "sched_body": "The robot proposes another schedule.\n\n{changes}\n\nIts reason: {note}\n\nUntil you choose, the "
                  "current schedule stays.",
    "sched_apply": "Apply the new schedule",
    "sched_keep": "Keep the current schedule",
    "sched_link": "Compare them",
    "sched_said_apply": "The new schedule is saved.",
    "sched_said_keep": "The current schedule stays.",
    "sched_no_note": "it gave none",
    "line_title": "Use the robot's new decision line item for “{name}”?",
    "desc_title": "Use the robot's new business description for “{name}”?",
    "budget_title": "The balance for your robots is used up",
    "budget_body": ("Every robot of every business is stopped. They start again by themselves when the balance is "
                    "topped up: the app looks every {minutes:g} minutes. After you top up, **{check}** makes it look "
                    "at once."),
    "budget_link": "Top up",
    "budget_link_own": "Open your DeepSeek account",
    "budget_check": "Check the balance now",
    "budget_bell": "The balance for your robots is used up: every robot is stopped until you top it up.",
    "budget_still": "The balance is still used up. A payment can take a few minutes to arrive.",
    "budget_said": "The balance is there again: the robots go on.",
    "budget_source": "Your balance",
    "budget_source_tip": "This is about every business. Open Home",
    "itself": "Nothing to answer here: this task closes by itself when it is done. {how}",
    "svc_title": {"waits": "Your service “{local}”: its change waits for you",
                  "asks": "Your service “{local}”: the robot that builds it asks you something",
                  "error": "Your service “{local}”: its last change went wrong",
                  "price": "Your service “{local}”: publish its new price or keep the old one"},
    "svc_waits": "The new code needs you first: {todo}. Until then the service runs the code from before.",
    "svc_asks": "It stopped and says:\n\n> {says}\n\nAnswer it with a new request under the service (“Modify with your "
                "agent”).",
    "svc_error": "What happened: {why}\n\nAsk the builder to fix it, or undo the change, under the service.",
    "svc_price": "The service has a new price that HyperC does not charge yet. Callers still pay the published one.",
    "svc_link": "Open your services",
    "svc_how": "Do it on the Services page.",
    "svc_source": "Your services",
    "svc_source_tip": "Open your services",
    "health_title": "Confirm the new health check of your service “{local}”",
    "health_body": "Your service answers its health check at a new address, {path}. HyperC asks you before it uses that "
                   "one, and still checks {old} until you confirm.\n\nThe confirmation is on HyperC's own page. A link "
                   "lasts a short time: if it is too old, get a new one under the service.",
    "health_link": "Confirm it on HyperC",
    "health_how": "Confirm it on HyperC's page.",
    "data_title": "Your storage is full: data collection is stopped",
    "data_body": "The app cleaned up what it could, and your businesses' data still fills your plan ({limit}). No data "
                 "is collected and no new business can start until it is under {restart} %.\n\nYou can:\n\n* delete a "
                 "business you no longer need: open it, then Settings, then Delete;\n* or move to a bigger plan.\n\n"
                 "Archiving a business keeps its data, so it frees nothing.",
    "data_home": "See your businesses",
    "data_plan": "See the plans",
    "data_bell": "Your storage is still full after the clean-up, and data collection is stopped. Delete a business you "
                 "no longer need, or move to a bigger plan.",
    "data_how": "Delete a business you no longer need, or move to a bigger plan.",
    "data_source": "Your storage",
    "data_source_tip": "This is about every business. Open Home",
    "key_title": "@{user} has a new key: do you trust it?",
    "key_body": "Passwords shared between you and @{user} in a group wait. A new key is normal after they installed "
                "Business Builder again, but it can also mean that somebody else pretends to be them.\n\n**Ask them "
                "for their key's fingerprint, by phone or in person**, and compare it with the one on the Passwords & "
                "Keys page. Accept it there only when both are the same.\n\n{lines}",
    "key_line": "New fingerprint: {new} (before: {old})",
    "key_link": "Compare and accept it",
    "key_how": "Compare the fingerprints on the Passwords & Keys page first, and accept the key there.",
    "key_source": "Passwords & Keys",
    "key_source_tip": "Open Passwords & Keys",
    "site_title": "Allow {site} for “{name}” on your computer ({device})?",
    "site_body": "A robot of this business needs {site}, which it opens on your own computer. Browser Link asks you there "
                 "before it opens a site for the first time.\n\nOpen Browser Link on {device} and allow the site, or refuse "
                 "it. Until then the robot does without it.",
    "site_link": "Your computer (Browser Link)",
    "site_how": "Allow or refuse the site in Browser Link on your computer.",
    "front_title": "May the robot of “{name}” use its window on your computer ({device}) now?",
    "front_body": "A tab you opened yourself is in front in the window of this business, and the robot's own tab waits "
                  "behind it. The robot sees and clicks only in its own tab, but that one has to be in front for it. "
                  "Your computer does not tell Browser Link whether you are there, so the robot does not cover your tab "
                  "without asking.\n\n"
                  "* **{yes}**: for the next {hours} hours the robot's tab may come to the front, also while you type in "
                  "yours. Your tab stays open.\n"
                  "* **{no}**: your tab stays in front. The robot does without, and may ask again after an hour.\n\n"
                  "If you close the tabs you opened in that window instead, the robot goes on the next time it tries. "
                  "When it has stopped to wait for you, it goes on once you answer here.",
    "front_dismiss": "This question stays until you choose, because the robot waits for it. “{no}” keeps your tab in "
                     "front.",
    "front_yes": "The robot may use the window",
    "front_no": "Not now",
    "front_bell": "“{name}”: the robot waits behind a tab of yours on your computer ({device}). May it use the window?",
    "front_said_yes": "The robot may use the window until {until}.",
    "front_said_no": "Your tab stays in front. The robot asks again after {until} at the earliest.",
}


def _name(b: dict) -> str:
    return str(b.get("name") or "")


def _alive(b: dict | None) -> bool:
    return bool(b) and b.get("status") != "archived"


def _guard(what: str, fn, *args, bid: str | None = None, **kw) -> Any:
    try:
        return fn(*args, **kw)
    except Exception as e:
        events.emit("error", f"the task for {what} could not be written: {type(e).__name__}: {str(e)[:300]}",
                    business_id=bid)
        return None



def may_be_paid(t: dict) -> dict | None:
    from . import sizing
    held = sizing.robot_refused(t)
    if held or t.get("status") != "expired":
        return held
    old = (t.get("meta") or {}).get("robot_commit_refused")
    if not isinstance(old, dict) or not old or t.get("committed_at"):
        return None
    return old if time.time() - sizing._latest_refusal(old)[1] < EXPIRED_ASK_S else None


def _paid(b: dict, t: dict, held: dict) -> dict:
    from . import portfolio, sizing
    size = sizing.active(t)
    n = len({str(ln.get("key")) for ln in t["lines"] if ln.get("key") not in (None, "")})
    total = size.get("total") if size else t.get("capital")
    n = int(size.get("n_lines") or 0) if size else n
    what = (WORDS["paid_what"].format(n=n, total=sizing.money(round(float(total), 2))) if total else
            WORDS["paid_what_plain"].format(n=n))
    why = sizing._refused_why(sizing._latest_refusal(held)[0], sizing.budget_of(b))
    gone = t["status"] not in portfolio.READY
    return {"title": WORDS["paid_title"].format(id=t["id"]),
            "body": WORDS["paid_body"].format(why=why, what=what, yes=WORDS["paid_yes"], no=WORDS["paid_no"])
            + (WORDS["paid_expired"] if gone else ""),
            "options": [WORDS["paid_yes"], WORDS["paid_no"]], "links": [_pf_link(b, t)], "level": "warn",
            "about": db.jdump([sorted(held), gone, sizing.selection_sig(t)]),
            "still": lambda: may_be_paid(portfolio._row(t["id"]) or {}) is not None}


def _placed(b: dict, t: dict, c: dict) -> dict:
    from . import portfolio
    ids = sorted(portfolio._disp(p) for p in portfolio._live(portfolio._positions(t["id"])))
    no = WORDS["placed_no" if len(ids) == 1 else "placed_no_many"]
    return {"title": WORDS["placed_title"].format(id=t["id"]),
            "body": WORDS["placed_body"].format(status=portfolio._short(t), yes=WORDS["placed_yes"], no=no,
                                                ids=", ".join(f"`{x.replace('`', '')[:80]}`" for x in ids[:5])
                                                + (" …" if len(ids) > 5 else "")),
            "options": [WORDS["placed_yes"], no], "links": [_pf_link(b, t)], "level": "warn",
            "about": _placed_about(c), "still": lambda: portfolio.conflict(portfolio._row(t["id"]) or {}) is not None}


def _placed_about(c: dict | None) -> str:
    return member_tasks.about_of(db.jdump(sorted(str(x) for x in (c or {}).get("position_ids") or [])))


def _pf_link(b: dict, t: dict) -> dict:
    return {"title": WORDS["open_pf"].format(id=t["id"]), "url": f"#/b/{b['id']}/portfolios?p={t['id']}"}


def portfolios(b: dict | None, *, bell: bool = True) -> None:
    """The three questions about this business's portfolios as they should be now."""
    from . import cart_avail, portfolio, sizing
    if not b:
        return
    paid: dict[str, dict] = {}
    placed: dict[str, dict] = {}
    short: dict[str, dict] = {}
    marks = ",".join("?" for _ in portfolio.NOT_PLACED)
    rows = db.q(f"SELECT t.* FROM trades t WHERE t.business_id=? AND t.status IN ({marks}) AND "
                f"(json_type({sizing._meta_json()}, '$.robot_commit_refused')='object' OR "
                f"json_type({sizing._meta_json()}, '$.{cart_avail.KEY}')='object' OR EXISTS (SELECT 1 FROM "
                "positions p WHERE p.trade_id=t.id AND p.status IN ('open','pending','stale') AND p.gone_at IS NULL)) "
                "ORDER BY t.id", (b["id"], *portfolio.NOT_PLACED)) if _alive(b) else []
    for r in rows:
        try:
            t = portfolio._parse(r)
            ref = f"portfolio:{t['id']}"
            c = portfolio.conflict(t)
            if c and c.get("kind") == "not_placed":
                placed[ref] = {**_placed(b, t, c), "bell": WORDS["placed_bell"].format(name=_name(b), id=t["id"])
                               if bell else ""}
            elif held := may_be_paid(t):
                paid[ref] = {**_paid(b, t, held), "bell": WORDS["paid_bell"].format(name=_name(b), id=t["id"])
                             if bell else ""}
            elif rec := cart_avail.asks(t):
                short[ref] = {**_short(b, t, rec), "bell": cart_avail.WORDS["bell"].format(name=_name(b), id=t["id"])
                              if bell else ""}
        except Exception as e:
            events.emit("error", f"portfolio #{r['id']}: its question could not be written: {type(e).__name__}: "
                                 f"{str(e)[:200]}", business_id=b["id"])
            for cat, wanted in ((PAID, paid), (PLACED, placed), (SHORT, short)):
                if old := member_tasks.find(cat, f"portfolio:{r['id']}", b["id"]):
                    wanted[old["ref"]] = _as_is(old)
    member_tasks.sync(PLACED, b["id"], placed)
    member_tasks.sync(PAID, b["id"], paid)
    member_tasks.sync(SHORT, b["id"], short)


def _short(b: dict, t: dict, rec: dict) -> dict:
    from . import cart_avail, portfolio
    return {**cart_avail.question(b, t, rec), "links": [_pf_link(b, t)], "level": "warn",
            "still": lambda: cart_avail.asks(portfolio._row(t["id"])) is not None}


def _as_is(t: dict) -> dict:
    return {"title": t["title"], "body": t["body"], "options": db.jload(t["options"], []),
            "links": db.jload(t["links"], []), "about": t["about"]}


def paid_question(t: dict) -> int | None:
    """The open question whether portfolio `t` was paid (the bells about it lead there)."""
    q = member_tasks.find(PAID, f"portfolio:{t['id']}", t["business_id"]) or \
        member_tasks.find(PLACED, f"portfolio:{t['id']}", t["business_id"])
    return int(q["id"]) if q else None


def placed_asked(t: dict) -> bool:
    from . import portfolio
    about = _placed_about(portfolio.conflict(t))
    return any((r["about"] or "").removeprefix(member_tasks.ACTED) == about for r in db.q(
        "SELECT about FROM tasks WHERE business_id=? AND category=? AND ref=? AND created_by=?",
        (t["business_id"], PLACED, f"portfolio:{t['id']}", member_tasks.BY)))


def asked_ids() -> set[int]:
    """The portfolios an open question of these three is about (one read)."""
    return {int(r["ref"].split(":", 1)[1]) for r in db.q(
        f"SELECT ref FROM tasks WHERE list='question' AND status='open' AND category IN ({','.join('?' * len(DOUBT))}) "
        "AND created_by=? AND ref "
        "GLOB 'portfolio:[0-9]*'", (*DOUBT, member_tasks.BY))}


def _pf_of(task: dict) -> dict | None:
    from . import portfolio
    t = portfolio._row(int(str(task["ref"]).split(":", 1)[1]))
    return t if t and t["business_id"] == task["business_id"] else None


def _refresh(task: dict) -> None:
    """The rows of this business after a click that found its thing settled: the stale one goes at once."""
    _guard("a portfolio", portfolios, db.business(task["business_id"]), bell=False, bid=task["business_id"])


def _paid_refuse(task: dict, op: str, answer: str) -> str | None:
    t = _pf_of(task)
    if not t or t["status"] not in ("proposed", "cart_ready", "expired") or not may_be_paid(t):
        _refresh(task)
        return member_tasks.WORDS["over"]
    return WORDS["paid_dismiss"] if op in ("dismiss", "done") else None


def _paid_answer(task: dict, answer: str) -> str:
    from . import portfolio
    t = _pf_of(task)
    if member_tasks.pick(task, answer) == WORDS["paid_yes"]:
        sig = (db.jload(task.get("about"), []) or [None, None, None])[2]
        portfolio.apply_op(t["id"], "commit", {"sig": sig}, who="member", bid=t["business_id"])
        return WORDS["paid_said_yes"].format(id=t["id"])
    r = portfolio.apply_op(t["id"], "size_cart", {"how": "not_paid"}, who="member", bid=t["business_id"])
    return str(r.get("said") or "")


def _short_refuse(task: dict, op: str, answer: str) -> str | None:
    from . import cart_avail
    t = _pf_of(task)
    rec = cart_avail.asks(t)
    if not rec or member_tasks.about_of(cart_avail.about(rec)) != (task.get("about") or ""):
        _refresh(task)
        return member_tasks.WORDS["over" if not rec else "changed"]
    return cart_avail.WORDS["dismiss"].format(drop=cart_avail.WORDS["drop"]) if op in ("dismiss", "done") else None


def _short_answer(task: dict, answer: str) -> str:
    from . import cart_avail, portfolio
    t = _pf_of(task)
    b = db.business(t["business_id"])
    said = member_tasks.pick(task, answer)
    if said == cart_avail.WORDS["drop"]:
        portfolio.apply_op(t["id"], "discard", {}, who="member", bid=t["business_id"])
        return cart_avail.WORDS["said_drop"].format(id=t["id"])
    acts = {words: act for act, words in cart_avail.options(b, t, cart_avail.asks(t), cart_avail._point(b, t)[0]).items()}
    if acts.get(said) == "keep":
        return cart_avail.keep_available(b, t)
    if acts.get(said) == "all":
        return cart_avail.keep_all(b, t, task.get("about") or "")
    from fastapi import HTTPException
    raise HTTPException(409, cart_avail.WORDS["changed"])


def _placed_refuse(task: dict, op: str, answer: str) -> str | None:
    from . import portfolio
    t = _pf_of(task)
    c = portfolio.conflict(t) if t else None
    if not c or c.get("kind") != "not_placed" or (op == "answer" and _placed_about(c) != (task.get("about") or "")):
        _refresh(task)
        return member_tasks.WORDS["over"]
    return None


def _placed_answer(task: dict, answer: str) -> str:
    from . import portfolio
    t = _pf_of(task)
    if member_tasks.pick(task, answer) == WORDS["placed_yes"]:
        portfolio.apply_op(t["id"], "mark_open", {}, who="member", bid=t["business_id"])
        return WORDS["placed_said_yes"].format(id=t["id"])
    portfolio.apply_op(t["id"], "not_this", {"all": True}, who="member", bid=t["business_id"])
    return WORDS["placed_said_no"].format(id=t["id"])



def _case(b: dict | None) -> tuple[str, str] | None:
    from . import orchestrator
    if not b or b.get("status") != "escalated" or not flags.run_on(b):
        return None
    e = orchestrator.last_escalation(b) or {}
    ref = f"escalation:{orchestrator.case_fit_id(e) or e.get('id') or ''}"
    if (e.get("answer") or "").strip():
        return ref, "answered"
    if e.get("state") == "closed":
        return ref, "closed"
    return None if orchestrator.p34_retry_plan(b) else (ref, "open")


def _esc_menu(b: dict) -> dict | None:
    """The open menu of the case's fit: its end moves the business on without the member (menus.expire_due)."""
    from . import menus, orchestrator
    f = orchestrator._escalated_fit(b)
    m = menus.get(f["menu_id"]) if f and f.get("menu_id") else None
    return m if m and m["status"] not in menus.CLOSED else None


def _esc_about(b: dict, case: tuple[str, str]) -> str:
    """The case and the answer the question shows (short: the answer itself may be long)."""
    from . import orchestrator
    text = str((orchestrator.last_escalation(b) or {}).get("answer") or "").strip()
    return db.jdump([*case, hashlib.sha256(text.encode()).hexdigest()[:16] if text else ""])


def escalation(bid: str, *, bell: bool = True) -> int | None:
    """The question of a business that stands still over a fit the HyperC team has; its id while it is open."""
    from . import orchestrator
    b = db.business(bid)
    case = _case(b)
    if not case:
        member_tasks.sync(ESCALATED, bid, {})
        return None
    ref, state = case
    answer = str((orchestrator.last_escalation(b) or {}).get("answer") or "").strip()
    resume = WORDS["esc_resume"][state]
    m = _esc_menu(b)
    alone = {"n": (m or {}).get("seq"), "at": WORDS["esc_at"].format(at=orchestrator._esc_clock(
        m["expires_at"], time.time())) if m and m.get("expires_at") else ""}
    member_tasks.sync(ESCALATED, bid, {ref: {
        "title": WORDS["esc_title"][state].format(name=_name(b)),
        "body": WORDS["esc_body"][state].format(answer=answer[:6000].replace("\n", "\n> "))
        + WORDS["esc_alone"][bool(m)].format(**alone) + WORDS["esc_tail"].format(resume=resume, refit=WORDS["esc_refit"]),
        "options": [resume, WORDS["esc_refit"]],
        "links": [{"title": WORDS["esc_link"], "url": f"#/b/{bid}"}], "level": "warn",
        "bell": WORDS["esc_bell"][bool(m)].format(name=_name(b), **alone) if bell else "", "about": _esc_about(b, case),
        "still": lambda: (db.business(bid) or {}).get("status") == "escalated"}})
    q = member_tasks.find(ESCALATED, ref, bid)
    return int(q["id"]) if q else None


def _esc_refuse(task: dict, op: str, answer: str) -> str | None:
    b = db.business(task["business_id"])
    case = _case(b)
    if case and case[0] == task["ref"] and (op != "answer" or _esc_about(b, case) == (task.get("about") or "")):
        return None
    if b and b.get("status") == "escalated" and not flags.run_on(b):
        return flags.RUN_OFF
    _guard("a case with the HyperC team", escalation, task["business_id"], bell=False, bid=task["business_id"])
    return member_tasks.WORDS["over"]


def _esc_answer(task: dict, answer: str) -> str:
    from . import orchestrator
    bid = task["business_id"]
    orchestrator.restart_window(bid, f"{caller.third_person(caller.MEMBER)} resumed the business")
    orchestrator.resume(bid, None, refit=member_tasks.pick(task, answer) == WORDS["esc_refit"], who=caller.MEMBER)
    escalation(bid, bell=False)
    return WORDS["esc_said"]



def exit_failed(b: dict | None) -> tuple[dict, list[dict]] | None:
    """(the plan, the checks that fail) while the robot that builds the selling system gave up on it: never while it works or asks, or will try again itself."""
    from . import execution, instrument
    if not _alive(b) or not (b.get("meta") or {}).get(execution.HAS_PLANS) or execution._building(b["id"]) or \
            execution._asks_member(b["id"]):
        return None
    meta = (b["meta"]).get("exit_build") or {}
    seq = (instrument.brief_of(b) or {}).get("seq")
    d = execution.draft_plan(b["id"])
    if not d or d.get("instrument_seq") != seq or meta.get("seq") != seq or \
            int(meta.get("attempts") or 0) < execution.BUILD_ATTEMPTS:
        return None
    if d["status"] == "failed" or (d.get("meta") or {}).get("gate_given_up") == execution.plan_fp(b, d):
        return d, [it for it in execution.gate_of(b, d)["items"] if it["n"] in (d.get("gate") or {}).get("failing", [])]
    return None


def _sells_already(bid: str) -> bool:
    """A selling system from before is in force while the new one could not be built."""
    from . import execution
    act = execution.active_plan(bid)
    return bool(act) and act["status"] != "stale"


def exit_build(b: dict | None, *, bell: bool = True) -> int | None:
    """The one question about the business's selling system; its id while it is open."""
    from . import execution
    b = db.business(b["id"]) if b else None
    if not b:
        return None
    case = exit_failed(b)
    if not case:
        member_tasks.sync(EXIT, b["id"], {})
        return None
    plan, items = case
    given_up = (plan.get("meta") or {}).get("gate_given_up")
    why = WORDS["exit_why_gate"] if given_up and plan["status"] != "failed" else WORDS["exit_why_tries"].format(
        n=execution.BUILD_ATTEMPTS, items="; ".join(execution.ITEM[it["n"]]["title"] for it in items) or "—")
    ref = f"exit-build:{plan['seq']}"
    old = "_old" if _sells_already(b["id"]) else ""
    no, at = WORDS["exit_keep" if old else "exit_hand"], ((b["meta"]).get("exit_build") or {}).get("at")
    member_tasks.sync(EXIT, b["id"], {ref: {
        "title": WORDS["exit_title" + old].format(name=_name(b)), "options": [WORDS["exit_rebuild"], no],
        "body": WORDS["exit_body" + old].format(why=why, rebuild=WORDS["exit_rebuild"], hand=no),
        "about": db.jdump(["failed", at]), "level": "warn",
        "links": [{"title": WORDS["exit_link"], "url": execution.tab_link(b["id"])}],
        "bell": WORDS["exit_bell" + old].format(name=_name(b)) if bell else "",
        "still": lambda: not execution._building(b["id"]) and at == (((db.business(b["id"]) or {}).get("meta") or {})
                                                                     .get("exit_build") or {}).get("at")}})
    q = member_tasks.find(EXIT, ref, b["id"])
    return int(q["id"]) if q else None


def _exit_refuse(task: dict, op: str, answer: str) -> str | None:
    from . import execution, secretscan
    b = db.business(task["business_id"])
    case = exit_failed(b)
    if not case or f"exit-build:{case[0]['seq']}" != task["ref"]:
        _guard("the selling system", exit_build, b, bell=False, bid=task["business_id"])
        return member_tasks.WORDS["over"]
    if op != "answer":
        return None
    said = member_tasks.pick(task, answer)
    if said in (WORDS["exit_hand"], WORDS["exit_keep"]):
        return None
    if not said and secretscan.find(answer):
        return WORDS["exit_secret"]
    if not said and len(answer.split()) < NOTE_WORDS:
        return WORDS["exit_words"].format(options=" / ".join(f"“{o}”" for o in member_tasks.options(task)))
    return execution._build_refusal(b, True) or None


def _exit_answer(task: dict, answer: str) -> str:
    from . import execution
    b = db.business(task["business_id"])
    said = member_tasks.pick(task, answer)
    if said in (WORDS["exit_hand"], WORDS["exit_keep"]):
        button = execution.WORDS_UI["rebuild" if execution.active_plan(b["id"]) else "build"]
        return WORDS["exit_said_hand" if said == WORDS["exit_hand"] else "exit_said_keep"].format(button=button)
    if not execution.queue_build(b, steer="" if said else answer.strip()[:2000], why=f"asked by {caller.MEMBER}",
                                 who=caller.MEMBER, member=True):
        raise ValueError(WORDS["exit_busy"])
    return WORDS["exit_said_rebuild"]



def _schedule_prop(b: dict | None) -> dict | None:
    p = (b.get("meta") or {}).get("schedule_proposal") if _alive(b) else None
    return p if isinstance(p, dict) and isinstance(p.get("doc"), dict) else None


def schedule_change(b: dict) -> int | None:
    """The question about the robot's pending change of the schedule; its id while it is open."""
    from . import schedule
    from .ugs import md_plain
    b = db.business(b["id"])
    if not b:
        return None
    p = _schedule_prop(b)
    if not p:
        member_tasks.sync(SCHEDULE, b["id"], {})
        return None
    v = schedule._proposal_view(b, (schedule.current(b["id"]) or {}).get("doc")) or {}
    member_tasks.sync(SCHEDULE, b["id"], {SCHEDULE: {
        "title": WORDS["sched_title"].format(name=_name(b)),
        "body": WORDS["sched_body"].format(changes="\n".join(f"* {md_plain(c, 300)}" for c in
                                                             (v.get("changes") or [])[:20]),
                                           note=md_plain(p.get("note"), 600) or WORDS["sched_no_note"]),
        "options": [WORDS["sched_apply"], WORDS["sched_keep"]],
        "links": [{"title": WORDS["sched_link"], "url": f"#/b/{b['id']}/schedule"}], "about": str(p.get("at")),
        "still": lambda: str((_schedule_prop(db.business(b["id"])) or {}).get("at")) == str(p.get("at"))}})
    q = member_tasks.find(SCHEDULE, SCHEDULE, b["id"])
    return int(q["id"]) if q else None


def _schedule_refuse(task: dict, op: str, answer: str) -> str | None:
    b = db.business(task["business_id"])
    p = _schedule_prop(b)
    if not p or (op == "answer" and str(p.get("at")) != task.get("about")):
        if b:
            _guard("the schedule", schedule_change, b, bid=b["id"])
        return member_tasks.WORDS["over"]
    return None


def _schedule_answer(task: dict, answer: str) -> str:
    from . import schedule
    apply = member_tasks.pick(task, answer) == WORDS["sched_apply"]
    schedule.proposal_route(task["business_id"], {"apply": apply})
    return WORDS["sched_said_apply" if apply else "sched_said_keep"]


def proposals(b: dict) -> None:
    from . import business_change, contract, descriptions
    schedule_change(b)
    b = db.business(b["id"])
    if not _alive(b):
        return
    for mod, key, title in ((contract, "line_item_proposal", WORDS["line_title"]),
                            (descriptions, "description_proposal", WORDS["desc_title"])):
        if not (b := db.business(b["id"])):
            return
        p = b["meta"].get(key)
        p = p if isinstance(p, dict) and p.get("text") else {}
        asked = p.get("question")
        mine = [r["id"] for r in db.q(
            "SELECT id FROM tasks WHERE business_id=? AND category=? AND ref=? AND created_by=? AND status='open' ORDER BY "
            "id DESC", (b["id"], mod.PROPOSAL_CATEGORY, APP_REF, member_tasks.BY))]
        keep = asked if asked or not p else next(iter(mine), None)
        for tid in mine:
            if tid != keep:
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (time.time(), tid))
                events.state(b["id"], "tasks")
        if not p:
            continue
        if business_change.overtaken(b["id"], p.get("at")) or mod is descriptions and descriptions.in_force(b):
            if not (b["status"] in ("needs_user", "budget", "resources") and db.q1(
                    "SELECT 1 FROM tasks WHERE id=? AND status='open' AND ref!=?", (asked, APP_REF))):
                with contextlib.suppress(LookupError):
                    mod.decide_proposal(b["id"], False, who=mod.APP)
                continue
        if asked:
            _unanswered(b, mod, key, asked)
            continue
        run = db.q1("SELECT status FROM runs WHERE id=?", (p["run_id"],)) if p.get("run_id") else None
        if run and run["status"] in ("queued", "running"):
            continue
        if mod is descriptions and descriptions.setup_waiting(b):
            continue
        now = time.time()
        mod.register_hooks()
        links = descriptions.proposal_links(b, []) if mod is descriptions else \
            [{"title": WORDS["sched_link"], "url": f"#/b/{b['id']}/market"}]
        row = {"title": title.format(name=_name(b)), "body": mod.proposal_context(b, ""),
               "options": db.jdump(mod.with_proposal_options([])), "links": db.jdump(links), "updated_at": now}
        if keep:
            db.update("tasks", "id", keep, row)
        tid = keep or db.insert("tasks", {
            **row, "business_id": b["id"], "list": "question", "owner": "user", "status": "open", "category":
            mod.PROPOSAL_CATEGORY, "ref": APP_REF, "holds": "nothing", "created_by": member_tasks.BY, "created_at": now})
        if mod.tag_question(b, tid) == tid:
            events.state(b["id"], "tasks")


def _unanswered(b: dict, mod: Any, key: str, tid: int) -> None:
    with db._write_lock:
        t = db.q1("SELECT * FROM tasks WHERE id=? AND ref=? AND created_by=? AND status='answered'",
                  (tid, APP_REF, member_tasks.BY))
        now, cur = time.time(), db.business(b["id"])
        if not t or not cur or now - float(t["updated_at"] or 0) <= member_tasks.ACT_S or \
                " ".join(str(t["answer"] or "").split()) not in (mod.APPLY_OPTION, mod.KEEP_OPTION) or \
                cur["status"] in ("budget", "resources", "archived") or tid in (cur["meta"].get("answers_held") or []) or \
                (cur["meta"].get(key) or {}).get("question") != tid:
            return
        db.update("tasks", "id", tid, {"status": "open", "answer": None, "answered_by": None, "answer_seen": 0,
                                       "routed": None, "updated_at": now})
    events.state(b["id"], "tasks")


def taken_over(q: dict, title: str, body: str, options: list, links: list, holds: str, run_id: str | None) -> bool:
    """agent_api.ask: the robot asks about its proposal itself, and the app's question about it is open: that one becomes the robot's — its words, and the business may wait on it now."""
    if q.get("ref") != APP_REF:
        return False
    db.update("tasks", "id", q["id"], {"title": title, "body": body, "options": db.jdump([str(o) for o in options]),
                                       "links": db.jdump(links), "holds": holds, "ref": "", "created_by": "agent",
                                       "run_id": run_id, "updated_at": time.time()})
    events.state(q["business_id"], "tasks")
    return True



def _budget_state() -> dict:
    st = db.get_setting("budget_state", {}) or {}
    return st if st.get("paused") else {}


def budget(*, bell: bool = True) -> int | None:
    """The one question while the balance that pays for every robot is used up; its id while it is open."""
    from . import account
    st = _budget_state()
    if not st:
        member_tasks.sync(BUDGET, None, {})
        return None
    own = account.llm_provider() != "hub"
    link = {"title": WORDS["budget_link_own"], "url": "https://platform.deepseek.com/usage"} if own else \
        {"title": WORDS["budget_link"], "url": config.CONSOLE_URL}
    member_tasks.sync(BUDGET, None, {BUDGET: {
        "title": WORDS["budget_title"], "links": [link], "options": [WORDS["budget_check"]], "level": "error",
        "body": WORDS["budget_body"].format(minutes=float(db.get_setting("budget_poll_minutes", 10)),
                                            check=WORDS["budget_check"]),
        "bell": WORDS["budget_bell"] if bell else "", "about": str(st.get("since") or "paused")}})
    q = member_tasks.find(BUDGET, BUDGET)
    return int(q["id"]) if q else None


def budget_view() -> dict:
    """The pause as the pages read it, with its open task: their banner links there."""
    st = db.get_setting("budget_state", {}) or {}
    q = member_tasks.find(BUDGET, BUDGET) if st.get("paused") else None
    return {**st, "task": q["id"], "task_label": WORDS["open_task"]} if q else st


def _budget_refuse(task: dict, op: str, answer: str) -> str | None:
    if _budget_state():
        return None
    _guard("the balance", budget, bell=False)
    return member_tasks.WORDS["over"]


def _budget_answer(task: dict, answer: str) -> str:
    from . import orchestrator
    orchestrator.check_budget_recovery(now=True)
    if _budget_state():
        raise ValueError(WORDS["budget_still"])
    return WORDS["budget_said"]



def _here(category: str, ref: str, want: dict | None) -> int | None:
    """One thing's row as it should be now (`want`: put()'s arguments, None: nothing waits); its id while open."""
    if want is None:
        member_tasks.close(category, ref)
        return None
    return member_tasks.put(category, ref, **want)


def _service_want(r: dict) -> dict | None:
    from . import ugs, ugs_builder
    local, b = r["local_name"], r.get("builder") or {}
    if ugs_builder.live_run(local):
        return None
    link = {"links": [{"title": WORDS["svc_link"], "url": "#/services"}]}
    price = ugs.price_proposal(local, r)
    price = None if price and price.get("waiting") else price
    parts: list[tuple[str, str]] = []
    if b.get("done"):
        waits = ugs_builder.waiting(local, r) if b.get("deferred") else []
        if waits:
            parts.append(("waits", WORDS["svc_waits"].format(todo=ugs.md_plain(ugs.vault_wait_words(waits), 600))))
        if b.get("asks") and b.get("result") != "undone":
            parts.append(("asks", WORDS["svc_asks"].format(says=ugs.md_plain(b.get("summary"), 800) or "—")))
        if b.get("result") == "error":
            parts.append(("error", WORDS["svc_error"].format(why=ugs.md_plain(b.get("why"), 400) or "—")))
    if price:
        parts.append(("price", WORDS["svc_price"]))
    if not parts:
        return None
    about = [b.get("run_id") if any(k != "price" for k, _ in parts) else None, [k for k, _ in parts],
             ugs._pricing_key(price["raw"]) if price else None]
    return {**link, "title": WORDS["svc_title"][parts[0][0]].format(local=local),
            "body": "\n\n".join(text for _, text in parts), "about": db.jdump(about)}


def service_change(local: str) -> int | None:
    """The one task about what the builder of this service left the member to do: Passwords & Keys its change needs, its question, a change that went wrong, a new price; its id while it is open."""
    from . import ugs
    r = ugs.row(local)
    return _here(SERVICE, f"ugs-builder:{local}", _service_want(r) if r else None)


def service_health(local: str) -> int | None:
    """The one task while HyperC asks the member to confirm a moved health check of this service."""
    from . import ugs
    r = ugs.row(local)
    hc = None
    if r and r.get("published"):
        doc = ugs.read_manifest(local) or {}
        hc = ugs.health_confirm_of(r, want=doc.get("health") or "/health", expired=True)
    return _here(HEALTH, f"ugs-health-path:{local}", {
        "title": WORDS["health_title"].format(local=local),
        "body": WORDS["health_body"].format(path=ugs.md_plain(hc["path"]), old=ugs.md_plain(hc["old"])),
        "links": [{"title": WORDS["svc_link"], "url": "#/services"},
                  *([{"title": WORDS["health_link"], "url": hc["url"]}] if hc.get("url") else [])],
        "about": f"{hc['id']} {hc['path']}"} if hc else None)


def services() -> None:
    from . import ugs
    here = [r["local_name"] for r in ugs.rows() if r]
    for local in here:
        _guard("a service", service_change, local)
        _guard("a service's health check", service_health, local)
    for q in db.q("SELECT category, ref FROM tasks WHERE business_id IS NULL AND category IN (?,?) AND created_by=? "
                  "AND (status='open' OR about!='')", (SERVICE, HEALTH, member_tasks.BY)):
        if q["ref"].partition(":")[2] not in here:
            member_tasks.close(q["category"], q["ref"])


def storage(now: float | None = None) -> int | None:
    """The one task while the plan's storage is full although the app cleaned up; its id while it is open."""
    from . import data_quota
    now = time.time() if now is None else now
    m = data_quota.measure() if data_quota.applies() else {"level": "none"}
    if m["level"] != "full":
        return _here(STORAGE, STORAGE, None)
    since = float(data_quota._state().get("since") or 0)
    if not member_tasks.find(STORAGE, STORAGE):
        last = db.q1("SELECT MAX(ended_at) t FROM maintenance_passes WHERE trigger='data' AND status!='running'")
        if float((last or {}).get("t") or 0) < since and now - since < STORAGE_ASK_S:
            return None
    kv = data_quota._fmt_kv(m)
    return _here(STORAGE, STORAGE, {
        "title": WORDS["data_title"], "body": WORDS["data_body"].format(limit=kv["limit"], restart=kv["restart"]),
        "links": [{"title": WORDS["data_home"], "url": "#/"},
                  {"title": WORDS["data_plan"], "url": f"{config.CONSOLE_URL}/upgrade?plan=base"}],
        "about": str(since), "bell": WORDS["data_bell"], "level": "warn"})


def vault_key(account_id: Any) -> int | None:
    """The one task while a changed key of this person waits for the member's own comparison; its id while open."""
    rows = db.q("SELECT * FROM group_vault_pins WHERE account_id=? AND pending_ed25519 IS NOT NULL AND "
                "pending_ed25519!='' ORDER BY install_id", (account_id,))
    from .ugs import md_plain
    user = md_plain((rows[0]["username"] if rows else "") or account_id, 60)
    return _here(KEY, f"vault-key:{account_id}", {
        "title": WORDS["key_title"].format(user=user), "body": WORDS["key_body"].format(user=user, lines="\n".join(
            "* " + WORDS["key_line"].format(new=md_plain(r["pending_fingerprint"], 200),
                                            old=md_plain(r["fingerprint"], 200)) for r in rows)),
        "links": [{"title": WORDS["key_link"], "url": "#/vault"}],
        "about": db.jdump([[r["install_id"], r["pending_ed25519"], r["pending_x25519"]] for r in rows])}
        if rows else None)


def vault_keys() -> None:
    ids = {str(r["account_id"]) for r in db.q("SELECT DISTINCT account_id FROM group_vault_pins WHERE "
                                              "pending_ed25519 IS NOT NULL AND pending_ed25519!=''")}
    ids |= {r["ref"].partition(":")[2] for r in db.q(
        "SELECT ref FROM tasks WHERE business_id IS NULL AND category=? AND created_by=? AND (status='open' OR "
        "about!='')", (KEY, member_tasks.BY))}
    for i in sorted(ids):
        _guard("a key", vault_key, i)


def link_site(bid: str, site: str, device: str, bell: str) -> int | None:
    from . import browser_link
    b = db.business(bid)
    return member_tasks.put(
        SITE, f"link_site:{site}", WORDS["site_title"].format(site=site, name=_name(b), device=device),
        WORDS["site_body"].format(site=site, device=device), bid=bid, about=browser_link._serving(bid), bell=bell,
        links=[{"title": WORDS["site_link"], "url": browser_link.SETTINGS_HREF}]) if _alive(b) else None


def link_sites(bid: str | None = None) -> None:
    """The tasks of link_site that are over go: answered on the computer, another computer or none, long ago."""
    for r in db.q("SELECT * FROM tasks WHERE category=? AND created_by=? AND (status='open' OR about!='') AND "
                  "(? IS NULL OR business_id=?)", (SITE, member_tasks.BY, bid, bid)):
        if not _site_waits(r):
            member_tasks.close(SITE, r["ref"], r["business_id"])


def _site_waits(t: dict) -> bool:
    from . import browser_link
    if t["status"] == "open" and time.time() - float(t["created_at"] or 0) > SITE_KEEP_S or \
            not _alive(db.business(t["business_id"])):
        return False
    return browser_link.undecided(t["business_id"], _of(t), t["about"])


def link_front(bid: str, device: str) -> int | None:
    """The one task while a robot's tab waits behind a tab of the member's and only they can end it (browser_link._ask_front); its id while it is open."""
    from . import browser_link
    b = db.business(bid)
    if not _alive(b):
        return None
    yes, no = WORDS["front_yes"], WORDS["front_no"]
    return member_tasks.put(
        FRONT, FRONT_REF, WORDS["front_title"].format(name=_name(b), device=device),
        WORDS["front_body"].format(yes=yes, no=no, hours=browser_link.FRONT_YES_S // 3600), bid=bid, options=[yes, no],
        about=browser_link.front_about(bid), bell=WORDS["front_bell"].format(name=_name(b), device=device),
        still=lambda: browser_link.front_waits(bid))


def link_fronts() -> None:
    from . import browser_link
    browser_link.ask_fronts()
    for r in db.q("SELECT * FROM tasks WHERE category=? AND created_by=? AND status='open'", (FRONT, member_tasks.BY)):
        if not _front_waits(r):
            _front_end(r)


def _front_end(t: dict) -> None:
    """Over with no answer: the task goes first (an open question of its own is what a stopped business waits on)."""
    from . import browser_link
    member_tasks.close(FRONT, t["ref"], t["business_id"])
    browser_link.front_over(t["business_id"])


def front_task(bid: str) -> dict | None:
    return member_tasks.find(FRONT, FRONT_REF, bid)


def link_front_over(bid: str) -> None:
    """The robot's page was painted: the question is over (the member closed their tab, or let the robot past it)."""
    if front_task(bid):
        member_tasks.close(FRONT, FRONT_REF, bid)


def _front_waits(t: dict) -> bool:
    """The question still stands: the same computer, on which nothing but the member's answer ends the wait (while it is off, too), and a robot that tried within a day or stopped for it."""
    from . import browser_link
    bid = t["business_id"]
    dev = browser_link.device_for(bid)
    if not _alive(db.business(bid)) or not browser_link.enabled() or \
            not dev or dev["id"] != str(t["about"]).partition(" ")[0] or \
            time.time() - float(t["updated_at"] or 0) > FRONT_KEEP_S and not browser_link.front_parked(bid):
        return False
    return browser_link.front_waits(bid) if dev["online"] and dev["presence_known"] else True


def _front_refuse(task: dict, op: str, answer: str) -> str | None:
    if op == "reopen":
        return None
    if not _front_waits(task):
        _front_end(task)
        return member_tasks.WORDS["over"]
    return WORDS["front_dismiss"].format(no=WORDS["front_no"]) if op == "dismiss" else None


def _front_said(task: dict, answer: str) -> str:
    from . import browser_link
    ok = member_tasks.pick(task, answer) == WORDS["front_yes"]
    until = browser_link.answer_front(task["business_id"], ok)
    return WORDS["front_said_yes" if ok else "front_said_no"].format(until=time.strftime("%H:%M", time.localtime(until)))


def _links_only(how: str, look) -> dict:
    """A row whose act is on its own page: nothing typed or ticked here settles it, only the state itself does."""
    def refuse(task: dict, op: str, answer: str) -> str | None:
        if op in ("dismiss", "reopen"):
            return None
        if look(task) is None:
            return member_tasks.WORDS["over"]
        return WORDS["itself"].format(how=WORDS[how])
    return {"refuse": refuse, "page": True}


def _of(task: dict) -> str:
    return str(task.get("ref") or "").partition(":")[2]


def _source(href: str, key: str):
    return lambda t: {"href": href, "label": WORDS[key], "tip": WORDS[key + "_tip"]}


member_tasks.register(SERVICE, source=_source("#/services", "svc_source"),
                      **_links_only("svc_how", lambda t: service_change(_of(t))))
member_tasks.register(HEALTH, source=_source("#/services", "svc_source"),
                      **_links_only("health_how", lambda t: service_health(_of(t))))
member_tasks.register(STORAGE, source=_source("#/", "data_source"), **_links_only("data_how", lambda t: storage()))
member_tasks.register(KEY, source=_source("#/vault", "key_source"),
                      **_links_only("key_how", lambda t: vault_key(_of(t))))
member_tasks.register(SITE, **_links_only("site_how", lambda t: t["id"] if _site_waits(t) else link_sites(t["business_id"])))
member_tasks.register(FRONT, refuse=_front_refuse, answer=_front_said)
member_tasks.register(PAID, refuse=_paid_refuse, answer=_paid_answer)
member_tasks.register(SHORT, refuse=_short_refuse, answer=_short_answer, stays=True)
member_tasks.register(PLACED, refuse=_placed_refuse, answer=_placed_answer)
member_tasks.register(ESCALATED, refuse=_esc_refuse, answer=_esc_answer)
member_tasks.register(EXIT, refuse=_exit_refuse, answer=_exit_answer, typed=True)
member_tasks.register(SCHEDULE, refuse=_schedule_refuse, answer=_schedule_answer)
member_tasks.register(BUDGET, refuse=_budget_refuse, answer=_budget_answer,
                      source=_source("#/", "budget_source"))



_tick_at = 0.0


def tick(now: float | None = None) -> None:
    """ops.tick, once a minute: every part above as it should be now."""
    global _tick_at
    now = time.time() if now is None else now
    if now - _tick_at < EVERY_S:
        return
    _tick_at = now
    run()


def run() -> None:
    from . import bizproc_tasks, registration_consent
    _guard("the balance", budget)
    _guard("the services", services)
    _guard("the storage", storage)
    _guard("a key", vault_keys)
    _guard("a site on the member's computer", link_sites)
    _guard("a tab on the member's computer", link_fronts)
    _guard("a registration on a website", registration_consent.sync)
    for b in db.businesses(include_archived=True):
        _guard("a portfolio", portfolios, b, bid=b["id"])
        _guard("a case with the HyperC team", escalation, b["id"], bid=b["id"])
        _guard("the selling system", exit_build, b, bid=b["id"])
        bizproc_tasks.gates(b)
        _guard("a robot's proposal", proposals, b, bid=b["id"])
