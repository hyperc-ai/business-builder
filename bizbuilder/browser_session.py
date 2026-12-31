"""The robot's browser hand-off when the member is away: a browser SESSION the member starts when they are ready."""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

from fastapi import HTTPException

from . import browser, caller, db, events

CATEGORY = "browser_session"
HANDOFF_CATEGORY = "browser_handoff"
SEEN_S = 75
TOUCH_S = 180
WATCH_TOUCH_S = 600
READY_S = 1200
IDLE_MAX_S = 86400
REASON_MAX, REASON_FULL_MAX = 300, 4000
KEEP_S = 6 * 3600

WORDS = {
    "title": "Browser session: {reason}",
    "body": ("The robot needs you in its browser for a step only you can do — logins, 2FA, CAPTCHAs, consents and "
             "payments are yours. You were not at the screen, so it did not hand you the page: it closed its browser "
             "(your logins stay) and waits for you. When you have a few minutes, press “Start the browser session”: "
             "the robot gets the page ready again and hands it to you in the Browser tab. Do the step there, then "
             "press “Give back to the robot”."),
    "body_closed": ("The page was ready for you, and it closed because nobody used it for a while. Nothing is lost: when you have a "
                    "few minutes, press “Start the browser session”. The agent then gets the page ready again and hands it to you "
                    "in the Browser tab. Do the step there, then press “Give back to the robot”."),
    "in_full": "What to do, in the robot's words: {text}",
    "robot_in_full": "Your reason is long: the member reads all of it in the text of Question #{id}, and its start in the title.",
    "start": "Start the browser session",
    "start_tip": ("You are at the screen now: the robot gets the page ready again and hands it to you in the Browser "
                  "tab (it takes a minute)"),
    "decline": "I can't do it — continue without it",
    "start_answer": ("Start the browser session — the member is at the screen now and waits in the Browser tab: do "
                     "this first, before any other work — bring the page back to the step (open it again, type what "
                     "the Vault holds), then run `hcb browser handoff --reason \"…\"` again — it hands the page to "
                     "them at once"),
    "gave_back_answer": ("Done — the member took the browser themselves, did the step and gave it back (no session was "
                         "started): check it — `hcb browser open` the site and `hcb browser text` — and continue"),
    "said_start": "The robot is getting the page ready — it hands it to you here in a moment",
    "said_saved": "Your start is saved — the robot gets the page ready once it runs again",
    "held_idle": "no robot runs for this business right now",
    "superseded": "Replaced by Question #{id} — the robot asked for the browser again",
    "by_app": "the app",
    "said_again": "The browser session is already started — the robot is getting the page ready",
    "said_later": "Put off — the robot waits; start the browser session from its task when you are ready",
    "banner_deferred": "The robot needs you in its browser: {reason}",
    "banner_deferred_sub": ("Nothing is open yet. Press “Start the browser session” when you have a few minutes — the "
                            "robot then gets the page ready and hands it to you here."),
    "banner_ready": "The robot is getting the page ready for you: {reason}",
    "banner_ready_sub": ("It hands the page to you here in a moment — watch it below. If it takes long: “Take control”, "
                         "do the step yourself, then give the browser back."),
    "banner_queued_sub": ("The robot has not started yet: {why}. It hands the page to you here once it does — or "
                          "“Take control”, do the step yourself, then give the browser back."),
    "banner_held": "Your start is saved: {reason}",
    "banner_held_sub": ("The robot does not run now ({why}) — it gets the page ready and hands it to you once the "
                        "business runs again within {minutes} minutes; after that it asks you again."),
    "stage_closed": ("The browser is closed until you start the session — then the robot opens the page and hands it "
                     "to you here. (To do it yourself now: type an address above or “Take control”.)"),
    "attention": "The robot needs you in its browser — start the session when you're ready: {reason}",
    "home_cta": "Start the browser session",
    "banner_lead": "The robot needs you in its browser. ",
    "held_why": {"paused": "DATA is off", "budget": "the token budget is used up", "resources": "the machine is "
                 "short of resources", "limited": "a daily limit is reached", "escalated": "it waits for the HyperC "
                 "team", "archived": "the business is archived"},
    "banner_text": ("{reason} — nothing is open yet: start the session when you have a few minutes, and the robot gets "
                    "the page ready and hands it to you."),
    "later": "Not now — later",
    "later_tip": ("You cannot do it now: the robot closes its browser and waits — its task “Start the browser "
                  "session” stays for when you are ready"),
    "wait": "The robot waits for you in its browser — start the session when you have a few minutes",
    "agent_refused": ("Only the member starts or puts off a browser session — the robot needs them in its browser for "
                      "a step only they can do: {who} tells the member instead."),
    "not_open": "This browser session is no longer open ({status}) — refresh to see where the robot is",
    "no_request": "No browser session waits for you on this business",
    "not_handoff": "No page is handed to you on this business now",
    "robot_deferred": ("The member is not at the screen now, so the page is NOT handed over: Question #{id} asks them "
                       "to start a browser session when they are ready, and {closed} Now end this run: `hcb blocked "
                       "--reason need_user --explain \"waiting for the member to start the browser session: <what>\"` "
                       "— do not wait in a shell loop and do not ask again. When they press “Start the browser "
                       "session” you are resumed with their answer: they are at the screen and wait in the Browser tab "
                       "— bring the page back to this step (open it again, type what the Vault holds), then run `hcb "
                       "browser handoff --reason \"…\"` again: it hands the page to them at once. If they answer "
                       "“{decline}”, go on without that step."),
    "robot_deferred_next": ("The member is not at the screen now, so the page is NOT handed over: Question #{id} asks "
                            "them to start a browser session when they are ready, and {closed} This run is not "
                            "resumed with their answer: end it now (`hcb blocked --reason need_user --explain "
                            "\"waiting for the member to start the browser session: <what>\"`), never wait in a "
                            "loop — your next run finds the question answered (`hcb answers`) and does the step then."),
    "robot_again": "(the open request Question #{id} stands — its reason now reads yours)",
    "robot_handed_already": "The page is already handed to the member (Question #{id}, still open) — no second hand-off.",
    "robot_live": ("Now end this run: `hcb blocked --reason need_user --explain \"waiting for the member in the "
                   "browser: <what>\"`. Do not wait in a shell loop. You are resumed with the member's answer."),
    "robot_page": "The page they have now: {page}.",
    "robot_live_ready": ("The member agreed to this browser session and waits in the Browser tab — the page is theirs "
                         "now. End this run: `hcb blocked --reason need_user --explain \"waiting for the member in the "
                         "browser: <what>\"`; you are resumed when they give the browser back."),
    "member_context": ("It is open in Chrome on {device}. Finish what is on the page, submit any form you filled, "
                       "then press “Give back to the robot” in Browser Link's bar (or in the Browser tab here) — that "
                       "answers this question and the robot continues."),
    "member_signin_context": ("It opens in Chrome on {device} without the robot. Sign in there if you want to, then "
                              "press “Give back to the robot” in Browser Link's bar — the robot connects again and "
                              "continues."),
    "robot_member": ("The page is handed to the member in Chrome on their computer ({device}): they do the step there "
                     "and give it back — your browser commands are refused (exit 4) until then. Now end this run: "
                     "`hcb blocked --reason need_user --explain \"waiting for the member in the browser: <what>\"`. "
                     "Do not wait in a shell loop. You are resumed with the member's answer."),
    "signin_not_member": ("--signin is for a page on the member's own computer (Browser Link) — this business's "
                          "browser is not there: hand the page over without --signin"),
    "vault_login": ("A login whose password the vault lacks (`hcb vault list`)? Also `hcb vault request NAME --kind "
                    "login --url https://SITE --why \"…\"` (once): the member saves it, and the next time the site "
                    "logs you out you log in yourself."),
    "back_off_closed": "the browser is closed now (its cookies saved: the logins stay).",
    "back_off_none": "no browser was open (the logins stay).",
    "back_off_kept": "the browser stays open (the member drives it, a payment runs in it or another robot uses it).",
    "line_deferred": ("the member is not at the screen: the robot's browser hand-off waits for them as a browser "
                      "session (Question #{id}) — the browser is closed meanwhile"),
    "line_start": "the member started the browser session — the robot gets the page ready and hands it to them",
    "ui_start": "the member started the browser session and waits in the Browser tab",
    "ui_gave_back": "the member gave the browser back",
    "recorded": "(the app noted the sign-in steps — hosts and field kinds, never values; the member has a checklist "
                "item to save them)",
    "line_later": "the member put the browser hand-off off — it waits for them as a browser session (Question #{id})",
}

_lock = threading.Lock()
_seen: dict[str, dict] = {}
_watch: dict[tuple[str, str], float] = {}


def enabled() -> bool:
    return os.environ.get("HCB_BROWSER_SESSION", "on").strip().lower() not in ("off", "0", "false", "no")



def note(request: Any, rel: str = "") -> None:
    try:
        h = request.headers
        if h.get("x-hcb-active") != "1" or rel.startswith("/api/agent/"):
            return
        idle = h.get("x-hcb-idle")
        if idle in (None, ""):
            return
        idle_s = min(max(float(idle), 0.0), float(IDLE_MAX_S))
        if idle_s != idle_s:
            return
        if caller.of(request)["agent"]:
            return
        from . import app_access
        v = app_access.header_viewer(request)
        key = str(v["id"]) if v else ""
        now = time.time()
        with _lock:
            old = _seen.get(key)
            touch = max(now - idle_s, float(old["touch"]) if old else 0.0)
            _seen[key] = {"at": now, "touch": touch}
            for k in [k for k, s in _seen.items() if now - s["at"] > KEEP_S]:
                _seen.pop(k, None)
    except Exception:
        pass


def forget() -> None:
    """Tests, a new login: nobody is at the screen until their page's next call."""
    with _lock:
        _seen.clear()
        _watch.clear()


def note_watch(request: Any, bid: str) -> None:
    try:
        if caller.of(request)["agent"]:
            return
        from . import app_access
        v = app_access.header_viewer(request)
        key = str(v["id"]) if v else ""
        now = time.time()
        with _lock:
            _watch[(bid, key)] = now
            for k in [k for k, t in _watch.items() if now - t > KEEP_S]:
                _watch.pop(k, None)
    except Exception:
        pass


def _own_keys(keys: list[str]) -> set[str]:
    if not any(keys):
        return set(keys)
    from . import app_access
    try:
        o = app_access.owner()
    except Exception:
        o = None
    if not o or o.get("id") is None:
        return set(keys)
    return {k for k in keys if k in ("", str(o["id"]))}


def _watching(bid: str | None, now: float, own: set[str] | None = None) -> bool:
    if not bid:
        return False
    with _lock:
        polls = {k: t for (b_, k), t in _watch.items() if b_ == bid}
    keys = own if own is not None else _own_keys(list(polls))
    return any(now - t <= browser.VIEWER_TTL for k, t in polls.items() if k in keys)


def here(bid: str | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with _lock:
        seen = {k: dict(v) for k, v in _seen.items()}
    own = _own_keys(list(seen))
    fresh = [s for k, s in seen.items() if k in own and now - s["at"] <= SEEN_S]
    if not fresh:
        return {"here": False, "why": "no page of the member's is open and touched", "touched_s": None}
    touched = min(now - s["touch"] for s in fresh)
    if touched <= TOUCH_S:
        return {"here": True, "why": "at the screen", "touched_s": round(touched)}
    if touched <= WATCH_TOUCH_S and _watching(bid, now, own):
        return {"here": True, "why": "watching the live browser", "touched_s": round(touched)}
    return {"here": False, "why": f"the page was last touched {round(touched)} s ago", "touched_s": round(touched)}



def ready(bid: str, now: float | None = None) -> dict | None:
    """The member's consent to a browser session (`start`) while it lasts and no hand-off spent it: {task, at, reason, by} — else None."""
    b = db.business(bid)
    r = ((b or {}).get("meta") or {}).get("browser_session_ready")
    if not isinstance(r, dict):
        return None
    try:
        at = float(r.get("at") or 0)
    except (TypeError, ValueError):
        return None
    now = time.time() if now is None else now
    if now - at <= READY_S:
        return r
    from . import ui_slot
    began = ui_slot.started_at(bid, at)
    if began is not None:
        return r if now - began <= READY_S else None
    req = ui_slot.pending(bid, now)
    if req and int(req.get("task") or 0) == int(r.get("task") or -1) and ui_slot.waiting(bid):
        return r
    return None


def spend(bid: str) -> None:
    if ((db.business(bid) or {}).get("meta") or {}).get("browser_session_ready") is not None:
        db.merge_meta(bid, browser_session_ready=None)
    from . import ui_slot
    ui_slot.done(bid)


def at_computer(bid: str) -> bool:
    if not browser.on_member(bid):
        return False
    try:
        from . import browser_link
        return browser_link.recent_input(bid, TOUCH_S)
    except Exception:
        return False


def decide(bid: str) -> dict:
    if not enabled():
        return {"live": True, "why": "switched off"}
    if ready(bid):
        return {"live": True, "why": "ready"}
    try:
        if browser.control(bid).get("who") == "human":
            return {"live": True, "why": "driving"}
    except Exception:
        pass
    if at_computer(bid):
        return {"live": True, "why": "computer"}
    h = here(bid)
    return {"live": bool(h["here"]), "why": "here" if h["here"] else "away"}


def open_request(bid: str) -> dict | None:
    """The business's open session request (the question `browser_session`), the newest."""
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? "
                 "ORDER BY id DESC LIMIT 1", (bid, CATEGORY))


def open_handoff(bid: str) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=? "
                 "ORDER BY id DESC LIMIT 1", (bid, HANDOFF_CATEGORY))


def reason_of(title: str | None) -> str:
    t = str(title or "").strip()
    for head in (WORDS["title"].split("{", 1)[0], "Browser: "):
        if t.startswith(head):
            return t[len(head):].strip()
    return t


def short(text: str) -> str:
    return text if len(text) <= REASON_MAX else text[:REASON_MAX].rsplit(" ", 1)[0].rstrip(" ,;:") + " …"


def full_of(body: str | None) -> str:
    """The first part of a question's text when it holds the robot's whole reason, else ''."""
    head, _, _ = str(body or "").partition("\n\n")
    return head if head.startswith(WORDS["in_full"].split("{", 1)[0]) else ""


def in_full(tid: int, text: str) -> bool:
    """The robot's whole reason at the top of question `tid`'s text, in place of an earlier one; none when the title says it all."""
    row = db.q1("SELECT business_id, title, body FROM tasks WHERE id=? AND status='open'", (int(tid),))
    said = reason_of(row["title"]) if row else ""
    if not row or short(text).strip() not in (said, said.partition(" Then: ")[2].strip()):
        return False
    from . import vault
    long, had = len(text) > REASON_MAX, full_of(row["body"])
    if long or had:
        rest = str(row["body"] or "")[len(had):].lstrip("\n")
        db.x("UPDATE tasks SET body=? WHERE id=? AND status='open'",
             ("\n\n".join(x for x in (WORDS["in_full"].format(text=vault.redact(text)) if long else "", rest) if x), int(tid)))
        events.state(row["business_id"], "tasks")
    return long


def href(bid: str, tid: int) -> str:
    """The session request's button: the Browser tab, which starts the session (`start`) when it opens."""
    return f"#/b/{bid}/browser?session={int(tid)}"


def action(t: dict) -> dict:
    """An open session request's primary button on its card (task_views.decorate)."""
    return {"label": WORDS["start"], "url": href(t["business_id"], t["id"]), "tip": WORDS["start_tip"]}


def _run_live(run_id: str | None) -> bool:
    """Whether a run is queued or running (a request of a robot that still works is that robot's)."""
    if not run_id:
        return False
    r = db.q1("SELECT status FROM runs WHERE id=?", (run_id,))
    return bool(r and r["status"] in ("queued", "running"))


def _reusable(b: dict, cur: dict, run_id: str | None) -> bool:
    mine = str(cur.get("run_id") or "")
    if not mine or mine == str(run_id or ""):
        return True
    if _run_live(mine):
        return False
    if b.get("status") == "needs_user":
        from . import orchestrator
        w = orchestrator.waited_question(b["id"])
        if w and int(w["id"]) == int(cur["id"]):
            return False
        r = db.q1("SELECT kind, signal FROM runs WHERE id=?", (mine,)) or {}
        if r.get("kind") in ("subtask", "publish") and r.get("signal") == "blocked":
            return False
    return True


def request(ctx: dict, b: dict, reason: str, ask: Callable[..., int], body: str = "") -> tuple[int, bool]:
    title = WORDS["title"].format(reason=reason)
    cur = next((q for q in db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                                "category=? ORDER BY id DESC", (b["id"], CATEGORY)) if _reusable(b, q, ctx.get("run_id"))),
               None)
    if cur:
        db.x("UPDATE tasks SET title=?, run_id=COALESCE(NULLIF(?, ''), run_id), updated_at=? WHERE id=?",
             (title, ctx.get("run_id") or "", time.time(), cur["id"]))
        events.state(b["id"], "tasks")
        return int(cur["id"]), False
    tid = ask(ctx, b, title, context=body or WORDS["body"], options=[WORDS["decline"]], category=CATEGORY)
    events.emit("supervisor", WORDS["line_deferred"].format(id=tid), run_id=ctx.get("run_id"), business_id=b["id"])
    return int(tid), True


def supersede(bid: str, category: str, run_id: str | None, by: int) -> list[int]:
    gone = []
    from . import codex_runner
    for q in db.q("SELECT id, run_id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND "
                  "category=? AND id<>?", (bid, category, int(by))):
        mine = str(q.get("run_id") or "")
        if mine and mine != str(run_id or "") and _run_live(mine):
            continue
        if codex_runner.claim("UPDATE tasks SET status='dismissed', answer=?, answered_by=?, answer_seen=1, "
                              "updated_at=? WHERE id=? AND status='open'",
                              (WORDS["superseded"].format(id=int(by)), WORDS["by_app"], time.time(), q["id"])):
            gone.append(int(q["id"]))
    if gone:
        events.state(bid, "tasks")
        events.state(bid, "browser")
    return gone


def back_off(bid: str, run_id: str | None) -> str:
    try:
        if not browser.open_state(bid).get("open"):
            return WORDS["back_off_none"]
        if browser.control(bid).get("who") == "human" or browser.pay_state(bid) or open_handoff(bid) or \
                browser.robot_used(bid, 120, skip=lambda r: r == run_id):
            return WORDS["back_off_kept"]
    except Exception:
        return WORDS["back_off_kept"]
    browser.handoff_pin(bid, on=False)

    def run() -> None:
        try:
            browser.call("close", business_id=bid, timeout=60)
        except Exception as e:
            print(f"[browser-session] {bid}: the browser was not closed after a deferred hand-off: "
                  f"{type(e).__name__}", flush=True)

    threading.Thread(target=run, daemon=True, name="browser-session-close").start()
    return WORDS["back_off_closed"]


def _member_only(who: dict) -> None:
    if who.get("agent"):
        raise HTTPException(403, WORDS["agent_refused"].format(who=who.get("label") or caller.UNNAMED))


def start(bid: str, tid: int | None, who: dict, answer: Callable[[int, str], str]) -> dict:
    _member_only(who)
    t = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND list='question' AND category=?",
              (int(tid), bid, CATEGORY)) if tid else open_request(bid)
    if not t:
        raise HTTPException(404, WORDS["no_request"])
    r = ready(bid)
    if t["status"] != "open":
        if r and int(r.get("task") or 0) == int(t["id"]):
            return {"ok": True, "said": WORDS["said_again"], "session": view(bid)}
        raise HTTPException(409, WORDS["not_open"].format(status=t["status"]))
    now = time.time()
    db.merge_meta(bid, browser_session_ready={"task": int(t["id"]), "at": now, "reason": reason_of(t["title"]),
                                              "by": who.get("label") or caller.MEMBER})
    from . import ui_slot
    ui_slot.request_for_run(bid, WORDS["ui_start"], t.get("run_id"), task=int(t["id"]))
    since = time.time()
    said = answer(int(t["id"]), WORDS["start_answer"])
    if not said and (db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],)) or {}).get("status") == "open":
        db.merge_meta(bid, browser_session_ready=None)
        ui_slot.cancel(bid)
        raise HTTPException(409, WORDS["not_open"].format(status="open"))
    ui_slot.settle(bid)
    events.emit("user", WORDS["line_start"], business_id=bid)
    events.state(bid, "browser")
    resumed = _went_on(bid, since)
    return {"ok": True, "said": WORDS["said_start"] if resumed else (said or WORDS["said_saved"]),
            "session": view(bid)}


def held_why(b: dict) -> str | None:
    st = b.get("status") or ""
    if st == "limited":
        from . import safety
        held = safety.fit_cap_held(b.get("status_reason"))
        if held:
            return f"the business waits for {held}"
    return WORDS["held_why"].get(st)


def _went_on(bid: str, since: float) -> bool:
    """A robot of the business was queued or started since `since` (the answer resumed one), or its main robot is at work (it hears the answer: answer_router.notice)."""
    from . import orchestrator
    if ((db.business(bid) or {}).get("status") or "") in WORDS["held_why"]:
        return False
    runs = orchestrator.active_runs(bid)
    return any(float(r.get("created_at") or 0) >= since - 1 or r["kind"] == "main" for r in runs)


def later(bid: str, tid: int | None, who: dict, ask: Callable[..., int]) -> dict:
    _member_only(who)
    t = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND list='question' AND category=?",
              (int(tid), bid, HANDOFF_CATEGORY)) if tid else open_handoff(bid)
    if not t:
        raise HTTPException(404, WORDS["not_handoff"])
    if t["status"] != "open":
        raise HTTPException(409, WORDS["not_open"].format(status=t["status"]))
    b = db.business(bid)
    if not b:
        raise HTTPException(404)
    qid = put_off(t, b, who.get("label") or caller.MEMBER, ask)
    if not qid:
        raise HTTPException(409, WORDS["not_open"].format(status="answered"))
    events.emit("user", WORDS["line_later"].format(id=qid), business_id=bid)
    return {"ok": True, "said": WORDS["said_later"], "id": qid}


def put_off(t: dict, b: dict, by: str, ask: Callable[..., int], body: str = "") -> int | None:
    from . import codex_runner
    bid = b["id"]
    if not codex_runner.claim("UPDATE tasks SET status='dismissed', answered_by=?, updated_at=? WHERE id=? AND "
                              "status='open'", (by, time.time(), t["id"])):
        return None
    spend(bid)
    if browser.control(bid).get("who") == "human":
        browser.release(bid, reason="put off by the member", note=False)
    browser.handoff_pin(bid, on=False)
    ctx = {"run_id": t.get("run_id"), "business_id": bid}
    qid, _new = request(ctx, b, reason_of(t["title"]), ask, body)
    from . import signin_runner
    signin_runner.disown(bid, qid)
    signin_runner.disown(bid, t["id"], to=qid)
    if whole := full_of(t.get("body")):
        in_full(qid, whole[len(WORDS["in_full"].split("{", 1)[0]):])
    back_off(bid, t.get("run_id"))
    events.state(bid, "browser")
    events.state(bid, "tasks")
    return qid



def view(bid: str) -> dict | None:
    if open_handoff(bid):
        return None
    q = open_request(bid)
    if q:
        reason = reason_of(q["title"])
        return {"state": "deferred", "task": int(q["id"]), "reason": reason,
                "title": WORDS["banner_deferred"].format(reason=reason), "text": WORDS["banner_deferred_sub"],
                "button": WORDS["start"], "button_tip": WORDS["start_tip"], "href": href(bid, q["id"]),
                "stage": WORDS["stage_closed"]}
    r = ready(bid)
    if r:
        reason = str(r.get("reason") or "")
        b = db.business(bid) or {}
        status = b.get("status") or ""
        why = held_why(b)
        if not why and status == "running":
            from . import flags, orchestrator
            if not orchestrator.active_runs(bid):
                try:
                    why = flags.holding(b) or WORDS["held_idle"]
                except Exception:
                    why = WORDS["held_idle"]
        if why:
            return {"state": "ready", "held": True, "task": int(r.get("task") or 0), "reason": reason,
                    "title": WORDS["banner_held"].format(reason=reason),
                    "text": WORDS["banner_held_sub"].format(why=why, minutes=READY_S // 60)}
        text = WORDS["banner_ready_sub"]
        if status == "running":
            from . import orchestrator
            wait = orchestrator.robot_wait(bid)
            if wait and wait.get("why") and wait.get("kind") != "next":
                text = WORDS["banner_queued_sub"].format(why=wait["why"])
        return {"state": "ready", "task": int(r.get("task") or 0), "reason": reason,
                "title": WORDS["banner_ready"].format(reason=reason), "text": text}
    return None


def attention(bid: str, title: str) -> tuple[str, dict]:
    q = open_request(bid)
    reason = reason_of(title)
    link = {"label": WORDS["home_cta"], "tip": WORDS["start_tip"],
            "href": href(bid, q["id"]) if q else f"#/b/{bid}/browser",
            "lead": WORDS["banner_lead"], "text": WORDS["banner_text"].format(reason=reason[:1].upper() + reason[1:])}
    return WORDS["attention"].format(reason=reason), link
