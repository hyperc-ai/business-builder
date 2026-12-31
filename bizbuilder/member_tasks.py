"""One open task per thing that waits for the member — the helper every such row of the app is written with."""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Callable

from . import db, events

BY = "supervisor"
ACTED = "acted:"
ACT_S = 120.0
ABOUT_MAX = 1000
TRIGGERS = {
    "autopay_needs": "the login and the checkout code of their market account",
    "paid_check": "whether a portfolio was paid at the market",
    "placed_check": "whether a position at the market belongs to a portfolio",
    "cart_short": "what happens to a portfolio whose cart the market will not sell in full",
    "escalation": "how the business goes on after the HyperC team looked at its fit",
    "token_budget": "the balance that pays for the robots",
    "exit_build": "what happens to the system that sells their positions",
    "schedule_proposal": "how often the business makes its next menu",
    "service_change": "a change of their own service",
    "service_health": "a change of their own service",
    "data_full": "the storage of their plan",
    "vault_key": "who may read the passwords of their group",
    "link_site": "which sites open on their own computer",
    "link_front": "when a robot's tab may cover theirs on their own computer",
    "listing_site": "whether a robot may fill in listings on a website in its browser",
    "content_rights": "the written permission to use a supplier's photos and texts",
    "image_origin": "whose the pictures are that the robots added",
    "image_key": "the key that pays for product pictures",
    "image_credit": "the account that pays for product pictures",
    "image_limit": "how much product pictures may cost today",
    "listing_review": "whether the listings the robots prepared are right",
    "listing_shop": "where their shop sells",
    "listing_missing": "whether a robot makes the pictures and texts of the goods that are not listed yet",
    "listing_picture": "a picture their marketplace does not take",
    "register_need": "what an agent needs to open an account for them",
    "live_watch": "whether what the robots put online on websites is still right",
    "register_ask": "what an agent may enter and agree to on a website in their name",
}
CATEGORIES = tuple(TRIGGERS)
STOPS = {"escalation": "escalated"}
KINDS: dict[str, dict[str, Any]] = {}
WORDS = {
    "pick": "Choose one of this question's answers: {options}. Nothing else is taken as an answer.",
    "over": "Nothing was changed: this is already settled. The page shows how it stands now.",
    "changed": "Nothing was changed: this task is not the same any more as when you opened it. Read it again, then choose.",
    "unseen": "Open this task and choose there: your click counts for what you read on it.",
    "away": ("Put away", "Not asked again until something about it changes"),
    "failed": "That did not work: {why}. Nothing was changed, and the question is open again.",
    "guest": "Only the owner of this app may decide this.",
    "meanwhile": "Question #{id} (“{title}”) was answered while you were ending: {answer}. Go on with what waited for it.",
    "went_on": "(put away by the app: the robot waited for another answer, which is here, and goes on now)",
}


def register(category: str, **kind: Any) -> None:
    if category not in TRIGGERS:
        raise KeyError(category)
    KINDS[category] = kind


def trigger(category: str) -> str:
    return TRIGGERS.get(category, "")


def kind(t: dict | None) -> dict | None:
    """The KINDS entry of a row the app wrote itself; None for any other task (a robot's with the same words too)."""
    if not t or (t.get("created_by") or BY) != BY:
        return None
    return KINDS.get(t.get("category") or "")



def _where(category: str, ref: str, bid: str | None) -> tuple[str, tuple]:
    return "business_id IS ? AND category=? AND ref=? AND created_by=?", (bid, category, ref, BY)


def _signal(bid: str | None) -> None:
    events.state(bid, "tasks")
    if bid:
        events.state(bid, "checklist")


def find(category: str, ref: str, bid: str | None = None) -> dict | None:
    """The open row of this thing, if there is one."""
    w, a = _where(category, ref, bid)
    return db.q1(f"SELECT * FROM tasks WHERE {w} AND status='open' ORDER BY id DESC LIMIT 1", a)


def about_of(text: str) -> str:
    """`about` as a row keeps it: whole, or its hash when it is long."""
    return text if len(text) <= ABOUT_MAX else "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def put(category: str, ref: str, title: str, body: str, *, bid: str | None = None, checklist: bool = False,
        options: list | tuple = (), links: list | tuple = (), about: str = "", bell: str = "",
        level: str = "info", still: Callable[[], bool] | None = None) -> int | None:
    """The thing `ref` waits for the member: its one open row, new or rewritten in place."""
    now = time.time()
    w, a = _where(category, ref, bid)
    row = {"title": title[:1000], "body": body[:20000], "options": db.jdump(list(options)),
           "links": db.jdump(list(links)), "about": about_of(about)}
    with db._write_lock:
        rows = db.q(f"SELECT * FROM tasks WHERE {w} AND (status='open' OR about!='') ORDER BY id DESC", a)
        opened = [r for r in rows if r["status"] == "open"]
        if opened:
            t, extra = opened[0], opened[1:]
            same = all((t.get(k) or "") == v for k, v in row.items())
            if same and not extra:
                return t["id"]
            if not same:
                db.update("tasks", "id", t["id"], {**row, "updated_at": now})
            for x in extra:
                db.update("tasks", "id", x["id"], {"status": "dismissed", "about": "", "updated_at": now})
            tid, new = t["id"], False
        else:
            asked = [r for r in rows if row["about"] and (r.get("about") or "").removeprefix(ACTED) == row["about"]]
            lost = asked and all(r["status"] == "answered" and r["about"] == row["about"] for r in asked)
            if asked and not (lost and now - float(asked[0]["updated_at"] or 0) > ACT_S):
                return None
            if still and not still() or bid and not db.q1("SELECT 1 FROM businesses WHERE id=?", (bid,)):
                return None
            if lost:
                tid = asked[0]["id"]
                db.update("tasks", "id", tid, {**row, "status": "open", "answer": None, "answered_by": None,
                                               "answer_seen": 0, "routed": None, "updated_at": now})
            else:
                tid = db.insert("tasks", {**row, "business_id": bid, "list": "checklist" if checklist else "question",
                                          "owner": "user", "category": category, "ref": ref, "status": "open",
                                          "created_by": BY, "created_at": now, "updated_at": now})
            new = True
    if new and bell:
        db.notify(bid, level, bell, task_id=tid)
    _signal(bid)
    return tid


def close(category: str, ref: str, bid: str | None = None, note: str = "", *, done: bool = False) -> int:
    w, a = _where(category, ref, bid)
    with db._write_lock:
        rows = db.q(f"SELECT id, status FROM tasks WHERE {w} AND (status='open' OR about!='')", a)
        n = 0
        for r in rows:
            if r["status"] == "open":
                db.x("UPDATE tasks SET status=?, answer=COALESCE(answer, ?), about='', updated_at=? WHERE id=?",
                     ("done" if done else "dismissed", None if done else (note or None), time.time(), r["id"]))
                n += 1
            else:
                db.x("UPDATE tasks SET about='' WHERE id=?", (r["id"],))
    if n:
        _signal(bid)
    return n


def sync(category: str, bid: str | None, wanted: dict[str, dict], *, note: str = "", done: bool = False) -> None:
    """The rows of `category` as they should be now: one per wanted ref ({ref: put()'s arguments}), the others closed."""
    for ref, kw in wanted.items():
        put(category, ref, bid=bid, **kw)
    for r in db.q("SELECT DISTINCT ref FROM tasks WHERE business_id IS ? AND category=? AND created_by=? AND "
                  "(status='open' OR about!='')", (bid, category, BY)):
        if r["ref"] not in wanted:
            close(category, r["ref"], bid, note, done=done)


def again(t: dict, words: str) -> None:
    """An answer nothing could act on: the question is open again and says why (app.asked_again_said reads the bell)."""
    db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, answer_seen=0, routed=NULL, updated_at=? "
         "WHERE id=?", (time.time(), t["id"]))
    db.notify(t.get("business_id"), "warn", words, task_id=t["id"])
    _signal(t.get("business_id"))



def options(t: dict) -> list[str]:
    o = t.get("options")
    return [str(x) for x in ((db.jload(o, []) if isinstance(o, str) or o is None else o) or [])]


def _plain(words: Any) -> str:
    return " ".join(str(words or "").split()).strip(" .!?,;:“”\"'").casefold()


def pick(t: dict, answer: str) -> str:
    said = " ".join(str(answer or "").split())
    return next((o for o in options(t) if " ".join(o.split()) == said), "") or (next(
        (o for o in options(t) if _plain(o) == _plain(said)), "") if (kind(t) or {}).get("typed") else "")


def pick_words(t: dict) -> str:
    return WORDS["pick"].format(options=" / ".join(f"“{o}”" for o in options(t)))


def stamp(t: dict) -> str:
    """What the card says, in short: the page sends it back with the click (`read`)."""
    return hashlib.sha256(db.jdump([t.get("title") or "", t.get("body") or "", options(t), t.get("about") or ""])
                          .encode()).hexdigest()[:16]


def _bare(t: dict) -> dict:
    """The row with its `about` as the state was written (an answered one opened again still has its mark)."""
    return {**t, "about": (t.get("about") or "").removeprefix(ACTED)}


def refusal(t: dict, op: str, answer: str = "", read: Any = None) -> str | None:
    """Why this click is not taken, in words (nothing is written then); None when it is."""
    k = kind(t)
    if not k:
        return None
    f: Callable | None = k.get("refuse")
    no = f(_bare(t), op, answer) if f else None
    if no == WORDS["over"]:
        return no
    if read is not None and read != stamp(t) and (op == "answer" and k.get("answer") or op == "dismiss" and read):
        return WORDS["changed" if read else "unseen"]
    if options(t) and (op == "done" and not no or op == "answer" and not k.get("typed") and not pick(t, answer)):
        return pick_words(t)
    return no


_said: dict[int, str] = {}


def answer_hook(t: dict, answer: str) -> bool:
    """app.ANSWER_HOOKS: an answer to one of these rows."""
    k = kind(t)
    if not k:
        return False
    from . import caller
    try:
        if t.get("answered_by") and not caller.is_member(t["answered_by"]):
            again(t, WORDS["guest"])
            return True
        no = refusal(t, "answer", answer)
        if no == WORDS["over"]:
            _said[int(t["id"])] = no
            return True
        if no:
            again(t, no)
            return True
        f = k.get("answer")
        _said[int(t["id"])] = str((f(_bare(t), answer) if f else "") or "")
        db.x("UPDATE tasks SET about=? WHERE id=? AND status='answered' AND about=? AND about!=''",
             (ACTED + _bare(t)["about"], t["id"], t.get("about") or ""))
    except Exception as e:
        why = str(getattr(e, "detail", "") or e or type(e).__name__)
        events.emit("error", f"the answer to task #{t.get('id')} was not carried out: {type(e).__name__}: {why[:300]}",
                    business_id=t.get("business_id"), data={"task_id": t.get("id"), "category": t.get("category") or ""})
        again(t, WORDS["failed"].format(why=why.rstrip(". ")[:600]))
    return True


def tell(tid: int, words: str) -> None:
    _said[int(tid)] = words


def said(tid: int) -> str:
    return _said.pop(int(tid), "")


def go_on(bid: str, waited: Callable[[dict], bool], steer: str, over: str) -> bool:
    from . import browser_link, caller, codex_runner, orchestrator
    b, last = db.business(bid), orchestrator.last_main(bid)
    if not b or b["status"] != "needs_user" or not last or last.get("signal") != "blocked" or not waited(last):
        return False
    q = orchestrator.waited_question(bid)
    if q:
        if not browser_link._general_question(bid, q) or not codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, answer_seen=1, updated_at=? WHERE id=? AND "
                "status='open'", (over, time.time(), q["id"])):
            return False
        events.state(bid, "tasks")
    orchestrator.resume(bid, steer, who=caller.MEMBER)
    return True


_WAITS = frozenset("""i we am is are was were be a an the to for of on in at and or if it its this that them they there then so no not my our your
    their his her have has had do does did can could may must might will would should now here until before after when whether first
    please member members user owner you wait waits waiting waited asked ask asking answer answers answered question questions reply decide
    decides decision say says said tell tells yes permission approval approve allow allows allowed consent need needs needed input continue
    proceed go goes going on further next step steps more nothing else other work left done finished all everything task tasks
    robot robots agent site website business cannot unable able finish complete start prepared ready texts drafts draft shop store still only
    just also blocked open""".split())


def waits_on(said: str, tid: int) -> bool:
    """A robot's last words begin with the wait for this very question, named by its number, and with nothing about money."""
    from . import watch
    first = watch.first_sentence(said)
    return bool(re.search(r"(?i)\bwait(?:s|ing|ed)?\b", first)) and not re.search(r"[$€£]", first) and \
        [int(n) for n in re.findall(r"#(\d{1,9})\b", first)] == [int(tid)]


def asks_for(said: str, tid: int) -> bool:
    """A robot's last words ask for the answer to this very question, named by its number, in whatever sentence: it reports first where things stand."""
    return any(re.search(rf"#{int(tid)}\b", s) and
               re.search(r"(?i)\b(?:wait\w*|asks?|asking|asked|answer|please|needs?|needed|open|approv\w+|allow)\b", s) and
               not re.search(r"(?i)(?<!not )(?<!not yet )(?<!not been )\banswered\b", s)
               for s in re.split(r"(?<=[.!?;])\s+|\n", str(said or "")))


def answered_meanwhile(bid: str, run: dict, explain: str) -> str:
    """A run ends asking for a question of the app's that the member answered while it was ending: what to tell it, else ''."""
    from . import applicability
    cats = (*CATEGORIES, applicability.CATEGORY)
    marks = ",".join("?" for _ in cats)
    for t in db.q(f"SELECT * FROM tasks WHERE business_id=? AND status='answered' AND updated_at>=? AND category IN ({marks}) "
                  "ORDER BY updated_at DESC LIMIT 10", (bid, run.get("started_at") or 0, *cats)):
        if asks_for(explain, t["id"]):
            return WORDS["meanwhile"].format(id=t["id"], title=t["title"], answer=t.get("answer") or "")
    return ""


def answered_for(bid: str, category: str, ref: str, name: str, about: str, steer: str) -> bool:
    t = db.q1("SELECT id, created_at FROM tasks WHERE business_id=? AND category=? AND ref=? ORDER BY id DESC", (bid, category, ref))

    def waited(last: dict) -> bool:
        if t and waits_on(last.get("summary"), t["id"]):
            return True
        said = str(last.get("summary") or "").lower()
        asked = t and float(t["created_at"] or 0) >= float(last.get("started_at") or time.time())
        mine, rest = {*about.split(), *name.lower().split(".")}, said.replace(name.lower(), " ")
        if not asked and rest == said or re.search(r"[$€£]|\d+(?!\d|\s*(?:listings?|pictures?|photos?)\b)", rest):
            return False
        return all(w in _WAITS or w in mine for w in re.findall(r"[^\W\d_]+", re.sub(r"['’]\w+", "", said)))
    return go_on(bid, waited, steer, WORDS["went_on"])


def register_hooks(hooks: list) -> None:
    if answer_hook not in hooks:
        hooks.insert(0, answer_hook)


def _own_actions(k: dict, t: dict) -> list[dict]:
    try:
        return list(k["actions"](t) or []) if k.get("actions") else []
    except Exception as e:
        events.emit("error", f"the buttons of task #{t.get('id')} could not be made: {type(e).__name__}: {e}"[:400],
                    business_id=t.get("business_id"))
        return []


def card(t: dict, member: bool = False) -> dict:
    k = kind(t)
    if not k or t.get("status") != "open":
        return {}
    out: dict[str, Any] = {"owner_only": True, "stamp": stamp(t)}
    if not k.get("typed"):
        out["pick_only"] = True
    if k.get("stays") and options(t):
        out["stays"] = True
    acts = _own_actions(k, t) if member else []
    if member and k.get("away"):
        acts.append({"op": "dismiss", "label": WORDS["away"][0], "tip": WORDS["away"][1], "quiet": True,
                     "path": f"tasks/{t['id']}/dismiss", "body": {"read": out["stamp"]}})
    if acts:
        out["actions"] = acts
    link = next(iter(t.get("links") or []), None)
    if k.get("page") and isinstance(link, dict) and str(link.get("url") or "").startswith("#/"):
        out["action"] = {"label": link["title"], "url": link["url"], "tip": link["title"]}
    return out


def source(t: dict) -> dict | None:
    """Where a machine-wide row leads (task_views.source); None: the machine's own resources, as before."""
    k = kind(t)
    f = k.get("source") if k and not t.get("business_id") else None
    if not f:
        return None
    try:
        return {"business_id": None, "business_name": "", "market_name": "", "variant_label": "", "ref_label": "",
                **f(t)}
    except Exception:
        return None
