from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Callable

from . import bizproc as P, bizproc_variant, db, events

TERMS, ONCE, REPLY, JOB, SWITCH = "process-terms:", "process-once:", "mail:reply:", "process-job:", "process-switch:"
GATE, VARIANT = "process-gate:", bizproc_variant.REF
PARTNER, PAY, ACTION, MAIL, ISSUE, EXIT = "partner:", "process-pay:", "process-action:", "mail:", "process:", "exit:"
CONTENT = "exit-content:"
MEMBER_REFS = (PARTNER, PAY, ACTION, MAIL, TERMS, ONCE, JOB, SWITCH, GATE, VARIANT)
DECIDED = ("action", "dispute", "statement")
MEMBER_ISSUES = (*DECIDED, "receivable")
TITLE_CUT = 90
LOG_EVERY_S = 600.0
ORDER = ("request", "mail", "setup", "approve", "answer", "login", "test", "exit", "selling", "gate", "pay", "variant", "once",
         "issue", "reply", "job", "content", "switch")

WORDS = {
    "terms": {
        "title": "Approve {name}",
        "body": "**{full}** carries out:\n\n{steps}\n\nNothing can be ordered from it before you approve it. {state}\n\n"
                "{fee}You can set two limits. A request within both goes out without asking you. With only one, or none, you "
                "are asked about every request that costs money. The app never pays anyone.",
        "checked": "It is set up, and the check passed.",
        "unchecked": "Your part of the set-up is done, and the robot checks it next. You need not wait for that.",
        "fee": "What it charges, as far as the robot knows: {fee}.\n\n",
        "bell": "“{business}”: {name} waits for your approval",
    },
    "fee": {"fee_unit": "{v} a unit", "fee_fixed_month": "{v} a month"},
    "once": {
        "title": "Do this once: {title}",
        "body": "{what}**Done when:** {done_when}\n\n{design}This step is done one time, by you. Then press “{button}”.",
        "bell": "“{business}”: a step waits for you: {title}",
        "notes": "The robot's notes:",
        "note": "the member did it",
    },
    "reply": {
        "title": "Paste the reply from {name}",
        "body": "“{subject}” was sent to {name} on {day}. The app cannot read their answer.\n\nWhen they answer, press "
                "“{button}” and paste the text. The robot goes on with it.",
    },
    "job": {
        "title": "The robot could not finish: {title}",
        "body": "The robot tried {n} times and does not start again by itself.\n\n{steps}You can start it again. The "
                "Execute tab shows where each step stands.",
        "steps": "These steps still wait for it:\n\n{steps}\n\n",
    },
    "switch": {
        "buy": ("Optional: turn on automatic buying", "Every step is ready. Only this switch is left before the business "
                "buys without you.\n\nThe robot then places each portfolio within the limits you set. You read them "
                "before you confirm."),
        "sell": ("Optional: turn on automatic selling", "Every step is ready. Only this switch is left before the business "
                 "sells without you.\n\nThe app then lists and prices each item within limits. You read them before you "
                 "confirm."),
    },
    "gate": {
        "title": "Automatic selling waits for your decision",
        "body": "Automatic selling is on, but it does not run yet. The selling code did not pass every check:\n\n"
                "{items}\n\nYou can accept a check as it stands. Until then each price waits for you.\n\n"
                "What the app measured:\n\n{measured}",
        "plain": {
            3: "The test did not find a price for enough of your items. An item without a price is not sold.",
            5: "The code lowers a price step by step, and no test shows that this works out. A price may fall too fast or "
               "too slowly.",
            6: "The code goes below the best offer for a short time. The times or amounts are not right for that. It may "
               "stay cheaper for longer than planned.",
            7: "The plan does not say how to use the dealer's price steps. You may get less than the dealer's best price.",
            8: "The plan does not say how much the market takes at a good price. A large sale may push your own price "
               "down.",
            11: "The code has not changed a real price at the market yet. The first change may go wrong.",
        },
        "bell": "“{business}”: automatic selling waits for your decision",
    },
    "press": "Nothing is decided yet. Press “{button}” instead.",
    "press2": "Nothing is decided yet. Press “{button}” or “{other}” instead.",
    "terms_away": "{name} still carries a step, so this cannot be put away. Press “{button}”, or “{other}” to have the robot "
                  "look for another partner.",
    "no_answer": "This is not a question, so it takes no written answer. Use the buttons of the task.",
    "over": "This is settled already. There is nothing to open again.",
    "open": "The same task is open already.",
    "decided": "Nothing was recorded: this is put away or settled already. The page shows how it stands now.",
    "busy": "A robot is changing this step now. Look again in a few minutes.",
    "changed": "The partner or its fee changed since you read it. Read it again, then approve.",
    "act": {
        "terms": ("Approve and set limits", "Let the robot work with this partner, within limits if you set them"),
        "limits": ("Change the limits", "Change what this partner may cost without asking you again"),
        "drop": ("Stop using it", "The robot looks for another partner for its steps"),
        "setup": ("Done", "You did your part: the robot checks it now"),
        "once": ("It is done", "This step is done and is not asked again"),
        "paid": ("I paid it", "Record exactly this amount as paid"),
        "pay_later": ("Put away", "Asked again when what you owe changes"),
        "again": ("Try again", "Send exactly this text once more"),
        "resend": ("Send it again", "The partner did not carry it out: ask once more"),
        "leave": ("Leave it", "Do not ask the partner again"),
        "entry": ("See the accounts", "Open this partner's accounts on the Execute tab"),
        "arrived": ("The money arrived", "Open the accounts and settle the entries that were paid"),
        "later": ("Remind me later", "Close this now. It comes back when it is still so"),
        "count": ("Correct the count", "Say where these units really are"),
        "repair": ("Ask the robot to repair it", "Start a robot that repairs this step (uses robot tokens)"),
        "read": ("Read the message", "Open it on the Execute tab"),
        "solved": ("It is solved", "Close this. It opens again if the app sees it once more"),
        "job": ("Start the robot again", "Start a robot that goes on with it (uses robot tokens)"),
        "not_now": ("Not now", "Not asked again until the way it is done changes"),
        "accept": ("Accept “{title}”", "Let automatic selling run although this check did not pass"),
        "gate_later": ("Not now", "Not asked again until another check fails"),
        "job_later": ("Not now", "Not asked again until the robot tried once more and stopped"),
        "reply_away": ("Put away", "Not asked again for this message"),
        "keep": ("Keep it as it is", "Make no copy. Not asked again until another step blocks this business"),
    },
    "once_ask": {"title": "“{title}” is done", "label": "How do you know? (you can leave this empty)",
                 "hint": "For example: the account is open since today.", "ok": "It is done"},
    "fee_hint": "This partner charges {fee}.",
    "waits": {"partner": "A partner waits", "robot": "The robot waits", "orders": "Orders wait", "sale": "A sale waits",
              "units": "Units wait", "process": "The process waits", "optional": "Optional",
              "later": "When they answer"},
}
WAITS = {"request": "partner", "mail": "partner", "reply": "later", "pay": "partner", "setup": "robot", "answer": "robot",
         "login": "robot", "test": "robot", "approve": "orders", "exit": "sale", "selling": "sale", "gate": "sale", "switch": "optional",
         "content": "optional"}

_logged: dict[tuple[str, str], float] = {}
_mending: set[str] = set()


def _log(bid: str, what: str, e: BaseException) -> None:
    """One broken row, one line every ten minutes: settle runs after each write."""
    if time.time() - _logged.get((bid, what), 0.0) > LOG_EVERY_S:
        _logged[(bid, what)] = time.time()
        events.emit("error", f"Process: {what} failed: {type(e).__name__}: {str(e)[:300]}", business_id=bid)


def _sha(*parts: Any) -> str:
    return hashlib.sha256(db.jdump(list(parts)).encode()).hexdigest()[:32]


def _line(text: Any, cap: int) -> str:
    from . import bizproc_money
    return bizproc_money._quote(text, cap)


def _notes(text: Any) -> str:
    """A robot's longer text as it wrote it, shown and never read as our words: no link, no heading ('' : none)."""
    from . import vault
    t = str(vault.redact(str(text or ""))).strip()[:12000]
    t = re.sub(r"(?m)^(\s*)`{3,}", r"\1", t)
    return f"```text\n{t}\n```" if t.strip() else ""


def _cut(text: str, cap: int = TITLE_CUT) -> str:
    return text if len(text) <= cap else text[:cap].rsplit(" ", 1)[0].rstrip(" ,;:.-") + " …"


def _button(name: str) -> str:
    return WORDS["act"][name][0]



def mend(b: dict) -> None:
    """bizproc.settle, under its lock: what waits for the member and has no open item gets it (back)."""
    from . import bizproc_code, bizproc_money, bizproc_partner, mailplug
    bid = b["id"]
    if b.get("status") == "archived" or bid in _mending:
        return
    _mending.add(bid)
    try:
        for what, part in (("letters", mailplug), ("requests", bizproc_code), ("accounts", bizproc_money),
                           ("set-ups", bizproc_partner), ("variants", bizproc_variant), ("issues", None)):
            try:
                part.mend(b) if part else _mend_issues(b)
            except Exception as e:
                _log(bid, f"bringing back the items of the {what}", e)
    finally:
        _mending.discard(bid)


def _mend_issues(b: dict) -> None:
    for i in P.open_issues(b["id"]):
        if i["waits"] == "member" and i["key"].split(":")[0] in DECIDED and not db.q1(
                "SELECT 1 FROM tasks WHERE id=? AND status='open'", (i["task_id"] or 0,)):
            db.update("bizproc_issues", "id", i["id"], {
                "task_id": P.upsert_task(b, f"{ISSUE}{i['id']}", i["title"], i["body"] or i["title"])})



def _steps(ev: dict) -> list[dict]:
    return ((ev["version"] or {}).get("doc") or {}).get("steps") or []


def _fee(p: dict) -> str:
    from . import bizproc_partner
    out = []
    for name, words in WORDS["fee"].items():
        f = p["facts"].get(name)
        if isinstance(f, dict) and P._num(f.get("value")) is not None:
            v = bizproc_partner._say(f).split(" a ")[0]
            out.append(words.format(v=_line(v, 40)))
    return ", ".join(out)


def _carried(b: dict, p: dict) -> list[dict]:
    from . import bizproc_partner
    return bizproc_partner._carried(b["id"], p["id"])


def terms_sha(b: dict, p: dict) -> str:
    """What the member approves: who it is, what it does and what it charges."""
    return _sha(p["id"], p["name"], p["contact"], p["site"], sorted(s["key"] for s in _carried(b, p)), _fee(p))


def waits_approval(b: dict, p: dict) -> bool:
    """Its set-up is done (or it works already), it carries a step, and the member has not approved it."""
    from . import bizproc_partner
    return p["status"] in bizproc_partner.IN_USE and not p["approved_at"] and \
        (p["status"] in ("checking", "live") or bool(p["checked_at"])) and bool(_carried(b, p)) and \
        not bizproc_partner._nothing_to_set_up(b, p)


def _terms(b: dict, ev: dict) -> dict[str, dict]:
    from . import bizproc_partner
    W, out, names = WORDS["terms"], {}, bizproc_partner.short_names(b["id"])
    for p in P.partner_rows(b["id"]).values():
        if not waits_approval(b, p):
            continue
        fee, name = _fee(p), names[p["id"]]
        out[f"{TERMS}{p['id']}"] = {
            "title": W["title"].format(name=name), "sha": terms_sha(b, p),
            "bell": W["bell"].format(business=b.get("name"), name=name),
            "body": W["body"].format(full=_line(p["name"], 200), state=W["checked" if p["checked_at"] else "unchecked"],
                                     steps="\n".join(f"- {_line(s['title'], 200)}" for s in _carried(b, p)),
                                     fee=W["fee"].format(fee=fee) if fee else "")}
    return out


def _once(b: dict, ev: dict) -> dict[str, dict]:
    W, out, rows = WORDS["once"], {}, P.step_rows(b["id"])
    for s in _steps(ev):
        r = rows.get(s["key"]) or {}
        if s["per"] != "once" or r.get("mode") != "member" or r.get("done_at") or r.get("partner_id") or r.get("verdict"):
            continue
        what, design = _line(s.get("what"), 4000), _notes(r.get("design"))
        out[f"{ONCE}{s['key']}"] = {
            "title": W["title"].format(title=_line(s["title"], 160)), "sha": _sha(s["title"], what, s["done_when"], design),
            "bell": W["bell"].format(business=b.get("name"), title=_line(s["title"], 160)),
            "body": W["body"].format(what=f"{what}\n\n" if what else "", done_when=_line(s["done_when"], 2000),
                                     button=_button("once"), design=f"{W['notes']}\n\n{design}\n\n" if design else "")}
    return out


def _replies(b: dict, ev: dict) -> dict[str, dict]:
    from . import bizproc_partner, bizproc_words, mailplug
    W, out, names = WORDS["reply"], {}, bizproc_partner.short_names(b["id"])
    for r in mailplug.unread(b):
        name = names.get(r["partner_id"]) or mailplug._name(b, r["partner_id"])
        out[f"{REPLY}{r['thread']}"] = {
            "title": W["title"].format(name=name), "sha": str(r["id"]), "bell": "",
            "body": W["body"].format(subject=_line(r["subject"], 200), name=_line(mailplug._name(b, r["partner_id"]), 200),
                                     day=time.strftime("%Y-%m-%d", time.gmtime(r["sent_at"] or r["created_at"])),
                                     button=bizproc_words.UI["mail"]["ops"]["reply"][0])}
    return out


def _jobs(b: dict, ev: dict) -> dict[str, dict]:
    from . import bizproc_robot as robot
    W, out, sr = WORDS["job"], {}, P._state_row(b["id"])
    key, needs = robot._version_key(b), None
    for job in robot.JOBS:
        t = robot._tried(sr, job, key)
        if not t["told"] or t["n"] < robot.TRIES:
            continue
        needs = robot.needs(b, time.time()) if needs is None else needs
        if job in needs:
            title, wait = robot.WORDS["title"][job], {x.split(":")[0] for x in robot._job_steps(b, job)}
            steps = "\n".join(f"- {_line(s['title'], 200)}" for s in _steps(ev) if s["key"] in wait)
            out[f"{JOB}{job}"] = {
                "title": W["title"].format(title=title), "sha": str(t.get("run_id") or t["at"]), "level": "warn",
                "body": W["body"].format(n=t["n"], steps=W["steps"].format(steps=steps) if steps else ""),
                "bell": robot.WORDS["spent"].format(name=b.get("name"), n=t["n"], title=title)}
    return out


def _switches(b: dict, ev: dict) -> dict[str, dict]:
    """Only when every step is ready and the member's own switch is all that is left."""
    from . import bizproc_auto
    out: dict[str, dict] = {}
    if not ev.get("by_hand"):
        return out
    rows = P.step_rows(b["id"])
    for s in _steps(ev):
        x = bizproc_auto.switch(s, ev["steps"][s["key"]])
        if x:
            title, body = WORDS["switch"][x["op"]]
            was = out.get(f"{SWITCH}{x['op']}") or {"sha": ""}
            out[f"{SWITCH}{x['op']}"] = {"title": title, "body": body, "bell": "", "sha": _sha(
                was["sha"], s["key"], bizproc_auto.sign(rows.get(s["key"]) or {}))}
    return out


def _to_accept(b: dict) -> tuple[dict | None, list[dict]]:
    """(the exit plan, the failed checks only the member's word can pass), while automatic selling is on and nothing but those holds it: execution.accept_item takes each."""
    from . import execution as X, instrument, member_asks
    bid = b["id"]
    if not b.get("autopilot_exit") or b.get("status") == "archived" or not (b.get("meta") or {}).get(X.HAS_PLANS):
        return None, []
    draft = X.draft_plan(bid)
    plan = draft or X.active_plan(bid)
    if not plan or not plan.get("gate") or plan["status"] in ("paused", "stale") or X._building(bid) or \
            X._asks_member(bid) or member_asks.exit_failed(b):
        return None, []
    if draft and draft.get("instrument_seq") != (instrument.brief_of(b) or {}).get("seq"):
        return None, []
    g = X.gate_of(b, plan)
    if g["stale"] or g["result"] not in ("checklist", "fail"):
        return None, []
    left = [x for x in g["items"] if x["n"] in g["failing"] and x["level"] not in ("must", "warning")]
    return (plan, left) if {x["n"] for x in left} | X.APP_GATE_ITEMS >= set(g["failing"]) else (None, [])


def _gates(b: dict, ev: dict) -> dict[str, dict]:
    from . import execution as X
    plan, left = _to_accept(b)
    W = WORDS["gate"]
    return {f"{GATE}{plan['id']}": {
        "title": W["title"], "bell": W["bell"].format(business=b.get("name")), "sha": _sha(plan["id"], [x["n"] for x in left]),
        "body": W["body"].format(
            items="\n".join(f"- **{X.ITEM[x['n']]['title']}.** {W['plain'].get(x['n'], '')}".rstrip() for x in left),
            measured="\n".join(f"- {X.ITEM[x['n']]['title']}: {_line(x.get('evidence') or '—', 400)}" for x in left))}} \
        if left else {}


KINDS: dict[str, Callable[[dict, dict], dict[str, dict]]] = {
    TERMS: _terms, ONCE: _once, REPLY: _replies, JOB: _jobs, SWITCH: _switches,
    GATE: _gates, VARIANT: bizproc_variant.items}


def _over(b: dict, ref: str) -> str:
    """How an item nothing asks for any more is closed: `done` when the thing was decided, else put away."""
    head, _, rest = ref.rpartition(":")
    bid, kind = b["id"], f"{head}:"
    if kind == TERMS:
        p = P.partner_rows(bid).get(int(rest)) if rest.isdigit() else None
        return "done" if p and p["approved_at"] else "dismissed"
    if kind == ONCE:
        return "done" if (P.step_rows(bid).get(rest) or {}).get("done_at") else "dismissed"
    if kind == REPLY:
        return "done" if db.q1("SELECT 1 FROM bizproc_mail WHERE business_id=? AND thread=? AND direction='in'",
                               (bid, int(rest) if rest.isdigit() else 0)) else "dismissed"
    if kind == SWITCH:
        return "done" if b.get("autopilot" if rest == "buy" else "autopilot_exit") else "dismissed"
    if kind == GATE:
        from . import execution
        plan = execution.plan_by_id(int(rest)) if rest.isdigit() else None
        g = execution.gate_of(b, plan) if plan and plan.get("gate") else {}
        return "done" if g.get("accepted") or g.get("result") == "pass" else "dismissed"
    if kind == VARIANT:
        return "done" if rest.isdigit() and bizproc_variant.taken(bid, int(rest)) else "dismissed"
    return "done"


def _asked(bid: str) -> dict[str, dict]:
    d = db.jload(P._state_row(bid).get("asked") or "{}", {})
    return d if isinstance(d, dict) else {}


def _put_away(bid: str, ref: str, sha: str | None) -> None:
    """Remember what the member put away (sha None: they want it back)."""
    with P._lock:
        doc = _asked(bid)
        was = doc.pop(ref, None)
        if sha is not None:
            doc[ref] = {"sha": sha, "at": time.time()}
        if was or sha is not None:
            P.write_state(bid, asked=dict(sorted(doc.items(), key=lambda x: -float(x[1].get("at") or 0))[:200]))


def sync(b: dict, ev: dict) -> list[int]:
    """bizproc.settle, under its lock: this module's items as they should be now."""
    if b.get("status") == "archived":
        return []
    bid = b["id"]
    try:
        have, asked = _have(bid), _asked(bid)
        for prefix, fn in KINDS.items():
            try:
                _bring(b, prefix, fn(b, ev), have, asked)
            except Exception as e:
                _log(bid, f"the items {prefix}", e)
        return sorted(_others(b))
    except Exception as e:
        _log(bid, "the member's items", e)
        return []


def _have(bid: str) -> dict[str, list[int]]:
    have: dict[str, list[int]] = {}
    for t in db.q("SELECT id, ref FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND (ref LIKE "
                  "'process-%' OR ref LIKE 'mail:reply:%') ORDER BY id DESC", (bid,)):
        have.setdefault(t["ref"], []).append(t["id"])
    return have


def gates(b: dict | None) -> None:
    """The item about a check of automatic selling as it should be now, whether or not the business has a process."""
    if not b:
        return
    bid = b["id"]
    try:
        with P._lock:
            if b := db.business(bid):
                _bring(b, GATE, _gates(b, {}), _have(bid), _asked(bid))
    except Exception as e:
        _log(bid, f"the items {GATE}", e)


def _bring(b: dict, prefix: str, want: dict[str, dict], have: dict[str, list[int]], asked: dict[str, dict]) -> None:
    bid = b["id"]
    for ref, w in want.items():
        if (asked.get(ref) or {}).get("sha") == w["sha"]:
            continue
        try:
            tid = P.upsert_task(b, ref, w["title"], w["body"])
            if ref not in have and w["bell"]:
                db.notify(bid, w.get("level") or "info", w["bell"], task_id=tid)
            for old in have.get(ref, []):
                if old != tid:
                    P.close_task(bid, old, "dismissed")
        except Exception as e:
            _log(bid, f"the item {ref}", e)
    for ref, ids in have.items():
        if ref.startswith(prefix) and ref not in want and not _moving(b, ref):
            for tid in ids:
                P.close_task(bid, tid, _over(b, ref))


def _moving(b: dict, ref: str) -> bool:
    """An item that nothing asks for only while a robot works on the business: it gives the step to nobody, or to another partner, and back."""
    from . import bizproc_partner, bizproc_robot
    if ref.startswith(TERMS):
        p = P.partner_rows(b["id"]).get(int(ref[len(TERMS):])) if ref[len(TERMS):].isdigit() else None
        return bool(p) and not p["approved_at"] and p["status"] not in bizproc_partner.CLOSED and bizproc_robot.busy(b)
    if ref.startswith(ONCE):
        r = P.step_rows(b["id"]).get(ref[len(ONCE):])
        return bool(r) and not r.get("done_at") and not r.get("verdict") and bizproc_robot.busy(b)
    if ref.startswith(VARIANT) and ref[len(VARIANT):].isdigit():
        return bizproc_variant.waits(b["id"], int(ref[len(VARIANT):])) and bizproc_robot.busy(b)
    return False


def _others(b: dict) -> set[int]:
    """Open tasks the process waits for that are not its own items: what its robots ask (a login too), what a test needs."""
    from . import bizproc_auto, bizproc_robot
    marks = ",".join("?" * len(bizproc_robot.ROLES))
    out = {r["id"] for r in db.q(
        f"SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.business_id=? AND t.status='open' AND "
        f"COALESCE(t.ref, '')='' AND r.role IN ({marks})", (b["id"], *bizproc_robot.ROLES))}
    out |= {t["task"] for t in _tests(b, bizproc_auto) if db.q1("SELECT 1 FROM tasks WHERE id=? AND business_id=? AND "
                                                               "status='open'", (t["task"], b["id"]))}
    return out


def _tests(b: dict, auto: Any) -> list[dict]:
    """The steps' last tests that stopped at something the member has to do (each names its task)."""
    return [t for r in P.step_rows(b["id"]).values() if (r.get("auto") or {}).get("test") and
            (t := auto._own(r, "test")) and not t.get("ok") and t.get("waits") == "member" and type(t.get("task")) is int]


SELLING = ("exit_build", "exit")


def _selling(t: dict) -> bool:
    return t.get("list") == "question" and t.get("category") in SELLING and t.get("created_by") == "supervisor"


def counts(t: dict, also: Any = ()) -> bool:
    ref = str(t.get("ref") or "")
    return t.get("list") == "checklist" and ref.startswith((*MEMBER_REFS, ISSUE)) or _selling(t) or \
        t.get("id") in (also or ())



def is_item(t: dict) -> bool:
    return t.get("list") == "checklist" and str(t.get("ref") or "").startswith((*MEMBER_REFS, ISSUE))


def _issue(ref: str) -> dict | None:
    rest = ref[len(ISSUE):]
    return db.q1("SELECT * FROM bizproc_issues WHERE id=?", (int(rest),)) if ref.startswith(ISSUE) and rest.isdigit() \
        else None


def members_ref(ref: Any) -> bool:
    """Whether an item decides what only the member may decide (never an agent, never a guest)."""
    ref = str(ref or "")
    if ref.startswith(MEMBER_REFS):
        return True
    i = _issue(ref)
    return bool(i) and i["key"].split(":")[0] in MEMBER_ISSUES


def undecided(i: dict) -> bool:
    """An issue about a request, a dispute or a statement that nobody decided yet."""
    kind, _, rest = i["key"].partition(":")
    table, st = {"action": ("bizproc_actions", "unknown"), "dispute": ("bizproc_entries", "disputed"),
                 "statement": ("bizproc_statements", "differs")}.get(kind, ("", ""))
    return bool(table) and rest.isdigit() and bool(db.q1(
        f"SELECT 1 FROM {table} WHERE id=? AND business_id=? AND status=?", (int(rest), i["business_id"], st)))


def _may_resend(i: dict) -> bool:
    """A request without an answer can go out once more: its step, its partner and its units are still there."""
    from . import bizproc_code
    a = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND business_id=?", (int(i["key"].split(":")[1]), i["business_id"]))
    return bool(a) and not bizproc_code._dead(db.business(i["business_id"]) or {"id": i["business_id"]}, a)


def issue_refusal(i: dict) -> str:
    from . import bizproc_words
    U, kind = bizproc_words.UI, i["key"].split(":")[0]
    if i["status"] != "open" or not undecided(i):
        return ""
    if kind == "action" and not _may_resend(i):
        return WORDS["press"].format(button=_button("leave"))
    one, other = {"action": (_button("resend"), _button("leave")),
                  "dispute": (U["money"]["ops"]["resolve"][0], U["money"]["ops"]["void"][0]),
                  "statement": (U["money"]["ops"]["accept"][0], "")}[kind]
    return WORDS["press2" if other else "press"].format(button=one, other=other)


def refusal(b: dict, t: dict, op: str, body: Any) -> str:
    """bizproc_ops.item_refusal, under bizproc._lock: why this click on one of the process's items decides nothing ('' = it may)."""
    from . import bizproc_partner, bizproc_robot, bizproc_words, mailplug, secretscan
    U, ref = bizproc_words.UI, str(t.get("ref") or "")
    press = lambda one, other="": WORDS["press2" if other else "press"].format(button=one, other=other)
    if op == "reopen":
        if t["status"] != "open" and db.q1("SELECT 1 FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND "
                                           "status='open'", (b["id"], ref)):
            return WORDS["open"]
        return "" if _may_reopen(b, ref) else WORDS["over"]
    if i := _issue(ref):
        if op == "done" and i["status"] == "open" and i["key"].startswith("receivable:"):
            return press(_button("arrived"), _button("later"))
        return issue_refusal(i)
    if ref.startswith(REPLY):
        return press(U["mail"]["ops"]["reply"][0]) if op == "done" else ""
    if ref.startswith(MAIL) and op == "done" and ref[len(MAIL):].isdigit():
        r = db.q1("SELECT * FROM bizproc_mail WHERE id=? AND business_id=?", (int(ref[len(MAIL):]), b["id"]))
        hand = mailplug.by_hand(b, r) if r else False
        return press(U["mail"]["ops"]["sent" if hand else "approve"][0], U["mail"]["ops"]["dismiss"][0]) \
            if r and r["status"] == "waiting" else ""
    if ref.startswith(TERMS) and ref[len(TERMS):].isdigit():
        p = P.partner_rows(b["id"]).get(int(ref[len(TERMS):]))
        if not p or not waits_approval(b, p):
            return WORDS["busy"] if op == "done" and _moving(b, ref) else ""
        return press(_button("terms")) if op == "done" else WORDS["terms_away"].format(
            name=bizproc_partner.short_names(b["id"])[p["id"]], button=_button("terms"), other=_button("drop"))
    if ref.startswith(ACTION) and op == "done" and ref[len(ACTION):].isdigit():
        O = U["mail"]["request_ops"]
        return press(O["approve"][0], O["refuse"][0]) if db.q1(
            "SELECT 1 FROM bizproc_actions WHERE id=? AND business_id=? AND status='waiting'",
            (int(ref[len(ACTION):]), b["id"])) else ""
    if ref.startswith(ONCE) and op == "done":
        note = _note(body)
        if note and secretscan.find(note):
            return bizproc_robot.WORDS["secret"].format(field="note")
        s = P.step_of(P.current(b["id"]), ref[len(ONCE):])
        return "" if s and s["per"] == "once" else WORDS["over"]
    if ref.startswith(GATE) and op == "done" and (left := _to_accept(b)[1]):
        return press(_accept(left[0])[0], _button("gate_later"))
    if ref.startswith(VARIANT) and op == "done" and ref[len(VARIANT):].isdigit():
        ways = bizproc_variant.buttons(b, int(ref[len(VARIANT):]))
        return press(ways[0]["label"], _button("keep")) if ways else WORDS["busy"] if _moving(b, ref) else ""
    if ref.startswith((JOB, SWITCH)) and op == "done":
        return press(_button("job")) if ref.startswith(JOB) else press(_switch_words(ref)[0], _button("not_now"))
    return ""


def _note(body: Any) -> str:
    v = body.get("note") if isinstance(body, dict) else None
    return P._text(v, 1000) if isinstance(v, str) else ""


def _accept(x: dict) -> tuple[str, str]:
    from . import execution
    label, tip = WORDS["act"]["accept"]
    return label.format(title=execution.ITEM[x["n"]]["title"]), tip


def _switch_words(ref: str) -> tuple[str, str]:
    from . import bizproc_auto
    return bizproc_auto.WORDS["switch"]["buy" if ref == f"{SWITCH}buy" else "sell"]


def _may_reopen(b: dict, ref: str) -> bool:
    """Whether opening an item again brings back something to decide."""
    if i := _issue(ref):
        return i["key"].split(":")[0] not in DECIDED or undecided(i)
    prefix = next((k for k in KINDS if ref.startswith(k)), "")
    if not prefix:
        return True
    if prefix == ONCE and (P.step_rows(b["id"]).get(ref[len(ONCE):]) or {}).get("done_at"):
        s = P.step_of(P.current(b["id"]), ref[len(ONCE):])
        return bool(s) and s["per"] == "once"
    return ref in KINDS[prefix](b, P.evaluate(b))


def task_closed(t: dict, op: str, who: str, body: Any = None) -> None:
    """The member closed or opened again one of this module's items (bizproc_ops.task_closed, after `refusal`)."""
    from . import bizproc_robot
    ref = str(t.get("ref") or "")
    prefix = next((k for k in KINDS if ref.startswith(k)), "")
    b = db.business(t.get("business_id") or "")
    if not prefix or not b:
        return
    with P._lock:
        if op == "dismiss":
            w = KINDS[prefix](b, P.evaluate(b)).get(ref)
            if w:
                _put_away(b["id"], ref, w["sha"])
        elif op == "reopen":
            _put_away(b["id"], ref, None)
            if prefix == ONCE:
                P.update_step(b["id"], ref[len(ONCE):], done_at=None)
        elif op == "done" and prefix == ONCE:
            try:
                bizproc_robot.set_done(b, ref[len(ONCE):], _note(body) or WORDS["once"]["note"], by=who)
            except (P.Invalid, P.Refused):
                db.update("tasks", "id", t["id"], {"status": t["status"], "updated_at": time.time()})
                raise


def after(t: dict, op: str) -> dict:
    from . import bizproc_partner, bizproc_view
    ref = str(t.get("ref") or "")
    if op != "done" or not is_item(t):
        return {}
    S = bizproc_view.WORDS["said"]
    if ref.startswith(PARTNER) and ref[len(PARTNER):].isdigit():
        pid = int(ref[len(PARTNER):])
        nxt = db.q1("SELECT id FROM tasks WHERE business_id=? AND ref=? AND status='open'",
                    (t["business_id"], f"{TERMS}{pid}"))
        if nxt:
            name = bizproc_partner.short_names(t["business_id"]).get(pid) or ""
            return {"said": S["setup_next"].format(name=name), "link": {
                "label": WORDS["terms"]["title"].format(name=name), "href": href(t["business_id"], nxt["id"])}}
        return {"said": S["setup"]}
    if ref.startswith(PAY):
        from . import bizproc_money
        paid = db.q1("SELECT 1 FROM bizproc_entries WHERE business_id=? AND ref=? AND kind='paid' AND status NOT IN "
                     "('expected','void')", (t["business_id"], f"{bizproc_money.OWN_REF}pay:{t['id']}"))
        return {"said": S["settle"]} if paid else {}
    return {"said": S["once"]} if ref.startswith(ONCE) else {}


def href(bid: str, tid: int) -> str:
    return f"#/b/{bid}/tasks?q={tid}"



def _act(op: str, words: tuple[str, str], **more: Any) -> dict:
    """One button: {op, label, tip} and what it does — `path` with `body` (and `ask`: the dialog whose fields go with it), or `href`, `dialog` (the switches' own consent), `copy`."""
    return {"op": op, "label": words[0], "tip": words[1], **more}


def _field(name: str, label: str, type_: str = "text", hint: str = "", **more: Any) -> dict:
    return {"name": name, "label": label, "type": type_, "hint": hint, **more}


def _why(D: dict, name: str = "why", need: bool = True, /, **vals: Any) -> dict:
    """The dialog that asks for one text, from the module's words (title, label, hint, ok, missing)."""
    return {"title": D["title"].format(**vals), "ok": D["ok"], "missing": D.get("missing") or "",
            "fields": [_field(name, D["label"], "text", D.get("hint") or "", need=need)]}


def terms_action(b: dict, p: dict, name: str) -> dict:
    from . import bizproc_partner, bizproc_words
    T, fee, now = bizproc_words.UI["terms"], _fee(p), p["terms"] or {}
    again = bool(p["approved_at"])
    return _act("approve", WORDS["act"]["limits" if again else "terms"], main=not again,
                path=f"process/partner/{p['id']}/approve", body={"sha": terms_sha(b, p)}, wrap="terms", ask={
                    "title": T["retitle" if again else "title"].format(name=name), "ok": T["reok" if again else "ok"],
                    "intro": " ".join(x for x in (T["intro"], WORDS["fee_hint"].format(fee=fee) if fee else "") if x),
                    "missing": T["bad"], "hint": T["hint"], "fields": [
                        _field("max_unit", T["max_unit"], "number", value=P._num(now.get("max_unit"))),
                        _field("max_month", T["max_month"], "number", value=P._num(now.get("max_month"))),
                        _field("currency", T["currency"], "currency",
                               value=str(now.get("currency") or bizproc_partner.currency_of(b)), need=True)]})


def drop_action(p: dict, name: str) -> dict:
    from . import bizproc_words
    return _act("drop", WORDS["act"]["drop"], quiet=True, path=f"process/partner/{p['id']}/drop", body={},
                ask=_why(bizproc_words.UI["drop"], name=name))


def _done(t: dict, name: str, op: str = "done", **more: Any) -> dict:
    return _act(op, WORDS["act"][name], task=True, path=f"tasks/{t['id']}/{op}", body={}, **more)


def _letter_actions(b: dict, r: dict, name: str) -> list[dict]:
    from . import bizproc_words, mailplug
    M = bizproc_words.UI["mail"]
    x, hand = mailplug.item(b, r, mailplug.active(b)["name"]), mailplug.by_hand(b, r)
    main = {"waiting": "approve", "failed": "approve"}.get(r["status"], "sent")
    out = []
    for op in x["can"]:
        words = WORDS["act"]["again"] if op == "approve" and r["status"] == "failed" else \
            M["ops"]["approve_by_hand"] if op == "approve" and hand else M["ops"][op]
        more: dict[str, Any] = {"main": op == main, "path": f"process/mail/{r['id']}/{op}", "body": {}}
        if op == "approve":
            more["body"] = {"sha": r["sha"]}
        elif op == "dismiss":
            more["quiet"] = True
        elif op == "reply":
            more["ask"] = _reply_ask(name)
        out.append(_act(op, words, **more))
    if hand or r["status"] != "waiting":
        out.insert(-1 if out else 0, _act("copy", (M["copy"], M["copy"]), quiet=True, said=M["copied"],
                                          copy=f"{r['subject'] or ''}\n\n{r['body'] or ''}"))
    return out


def _reply_ask(name: str) -> dict:
    from . import bizproc_words
    M = bizproc_words.UI["mail"]
    return _why({k: M[f"reply_{k}"] for k in ("title", "label", "hint", "ok", "missing")}, "text", name=name)


def _count_action(b: dict, i: dict) -> dict | None:
    from . import bizproc_flow, bizproc_words
    U = bizproc_words.UI
    M, parts = U["move"], i["key"].split(":")
    if len(parts) != 3 or not parts[1].isdigit():
        return None
    fid, frm = int(parts[1]), parts[2]
    f = db.q1("SELECT f.id, t.lines FROM bizproc_flows f JOIN trades t ON t.id=f.trade_id WHERE f.id=? AND f.business_id=? "
              "AND f.status='open'", (fid, b["id"]))
    here = {k: v[frm] for k, v in bizproc_flow.balances(fid).items() if v.get(frm)} if f else {}
    if not here:
        return None
    titles = bizproc_flow._titles(db.jload(f["lines"], []) or [])
    places = [[s["key"], s["title"]] for s in bizproc_flow.unit_steps(P.current(b["id"]))] + \
        [[k, v] for k, v in U["portfolios"]["ends"].items()]
    lines = [[k, f"{_line(titles.get(k) or k, 80)} ({bizproc_flow._units(q)})"] for k, q in here.items()]
    where = (P.step_of(P.current(b["id"]), frm) or {}).get("title") or frm
    most = {"by": "line", "max": {k: round(q, 9) for k, q in here.items()},
            "over": {k: M["too_many"].format(n=f"{round(q, 9):g}", place=where) for k, q in here.items()}}
    return _act("move", WORDS["act"]["count"], main=True, path=f"process/flow/{fid}/move", body={"frm": frm}, ask={
        "title": M["title"], "intro": M["intro"], "ok": M["ok"], "missing": M["missing"], "fields": [
            _field("line", M["line"], "choice", options=lines, value=lines[0][0], need=True),
            _field("dst", M["to"], "choice", options=[["", M["choose"]], *(x for x in places if x[0] != frm)], value="",
                   need=True),
            _field("qty", M["qty"], "number", value=round(next(iter(here.values())), 9), need=True, most=most),
            _field("why", M["why"], "text", need=True)]})


def _issue_actions(b: dict, t: dict, i: dict) -> list[dict]:
    from . import bizproc_code, bizproc_words
    A, M, bid = WORDS["act"], bizproc_words.UI["money"], b["id"]
    kind, _, rest = i["key"].partition(":")
    n = int(rest) if rest.isdigit() else 0
    solved = _act("close", A["solved"], path=f"process/issue/{i['id']}/close", body={})
    look = _act("entry", A["entry"], href=f"#/b/{bid}/execute?show=money")
    row = lambda table: db.q1(f"SELECT * FROM {table} WHERE id=? AND business_id=?", (n, bid))
    if kind in DECIDED and undecided(i):
        r = row({"action": "bizproc_actions", "dispute": "bizproc_entries", "statement": "bizproc_statements"}[kind])
        if kind == "action":
            again = _may_resend(i)
            return [*([_act("approve", A["resend"], main=True, path=f"process/action/{n}/approve",
                            body={"sha": bizproc_code.action_sha(r)})] if again else []),
                    _act("refuse", A["leave"], quiet=True, path=f"process/action/{n}/refuse", body={})]
        if kind == "statement":
            return [_act("accept", M["ops"]["accept"], main=True, path=f"process/statement/{n}/accept",
                         body={"stated": r["stated"], "currency": r["currency"]}), look]
        from . import bizproc_money, bizproc_partner
        shown = {"amount": r["amount"], "currency": r["currency"]}
        vals = {"amount": bizproc_money.money(r["amount"], r["currency"]),
                "name": bizproc_partner.short_names(bid).get(r["partner_id"]) or ""}

        def ask(op: str) -> dict:
            return _why({"title": M["why_title"], "label": M["why_label"], "hint": M["why_hint"], "ok": M["ops"][op][0],
                         "missing": M["why_missing"]}, op=M["ops"][op][0], **vals)
        return [_act("resolve", M["ops"]["resolve"], main=True, path=f"process/entry/{n}/resolve", body=shown,
                     ask=ask("resolve")),
                _act("void", M["ops"]["void"], path=f"process/entry/{n}/void", body=shown, ask=ask("void")), look]
    if kind == "receivable":
        return [_act("arrived", A["arrived"], main=True, href=look["href"]), _done(t, "later", "dismiss", quiet=True)]
    if kind == "overdue" and (move := _count_action(b, i)):
        return [move, _done(t, "later", "dismiss", quiet=True)]
    if kind == "down" and P.step_of(P.current(bid), rest):
        return [_act("repair", A["repair"], main=True, path=f"process/step/{rest}/repair", body={}),
                {**solved, "quiet": True}]
    if kind == "talk":
        return [_act("read", A["read"], main=True, href=f"#/b/{bid}/execute?show=mail"), {**solved, "quiet": True}]
    return [{**solved, "main": True}]


def actions(b: dict | None, t: dict) -> list[dict]:
    """The buttons of one open item, for the member's own page: [] for a closed one, one that is no item of the process, or one of an archived business."""
    if not b or t.get("status") != "open" or not is_item(t) or b.get("status") == "archived":
        return []
    try:
        return [_whole(b, a) for a in _actions(b, t)]
    except Exception as e:
        _log(b["id"], f"the buttons of item {str(t.get('ref'))[:60]}", e)
        return []


def _whole(b: dict, a: dict) -> dict:
    """The route in full (api/…): the business's own, or the task's."""
    from . import bizproc_words
    a = {k: v for k, v in a.items() if v is not False and v != ""}
    if a.get("ask"):
        a["ask"] = {**a["ask"], "cancel": bizproc_words.UI["dialog"]["cancel"]}
    if a.get("dialog"):
        a["about"] = f"businesses/{b['id']}"
    if a.get("path") and not a.pop("task", False):
        a["path"] = f"businesses/{b['id']}/{a['path']}"
    return a


def _actions(b: dict, t: dict) -> list[dict]:
    from . import bizproc_code, bizproc_partner, bizproc_words, mailplug
    ref, bid = str(t["ref"]), b["id"]
    head, _, rest = ref.rpartition(":")
    kind, n = f"{head}:", int(rest) if rest.isdigit() else 0
    if ref.startswith(ISSUE):
        i = _issue(ref)
        return _issue_actions(b, t, i) if i and i["status"] == "open" and i["business_id"] == bid else []
    if ref.startswith(PAY):
        return [_act("done", WORDS["act"]["paid"], main=True, task=True, path=f"tasks/{t['id']}/done",
                     body={"shown": t["title"]}), _done(t, "pay_later", "dismiss", quiet=True)]
    names = bizproc_partner.short_names(bid)
    if kind in (PARTNER, TERMS):
        p = P.partner_rows(bid).get(n)
        if not p:
            return []
        first = _done(t, "setup", main=True) if kind == PARTNER else \
            terms_action(b, p, names[n]) if waits_approval(b, p) else None
        return [*([first] if first else []), *([drop_action(p, names[n])] if p["status"] in bizproc_partner.IN_USE else [])]
    if kind == ACTION:
        a = db.q1("SELECT * FROM bizproc_actions WHERE id=? AND business_id=? AND status='waiting'", (n, bid))
        O = bizproc_words.UI["mail"]["request_ops"]
        return [_act("approve", O["approve"], main=True, path=f"process/action/{n}/approve",
                     body={"sha": bizproc_code.action_sha(a)}),
                _act("refuse", O["refuse"], quiet=True, path=f"process/action/{n}/refuse", body={})] if a else []
    if kind == REPLY:
        r = next((r for r in mailplug.unread(b) if r["thread"] == n), None)
        return [_act("reply", bizproc_words.UI["mail"]["ops"]["reply"], main=True, path=f"process/mail/{r['id']}/reply",
                     body={}, ask=_reply_ask(names.get(r["partner_id"]) or "")),
                _done(t, "reply_away", "dismiss", quiet=True)] if r else []
    if kind == MAIL:
        r = mailplug._row(db.q1("SELECT * FROM bizproc_mail WHERE id=? AND business_id=?", (n, bid)))
        return _letter_actions(b, r, names.get(r["partner_id"]) or "") if r else []
    if kind == ONCE:
        s = P.step_of(P.current(bid), rest)
        return [_done(t, "once", main=True, ask=_why(WORDS["once_ask"], "note", False, title=s["title"]))] if s else []
    if kind == JOB:
        return [_act("job", WORDS["act"]["job"], main=True, path="process/assess", body={"job": rest}),
                _done(t, "job_later", "dismiss", quiet=True)]
    if kind == GATE:
        from . import execution
        U = execution.WORDS_UI
        return [*(_act("accept", _accept(x), path="exit/gate/accept", body={"item": x["n"]}, ask={
            "title": U["accept"], "intro": " ".join((WORDS["gate"]["plain"].get(x["n"], ""), U["accept_confirm"].format(
                n=x["n"], title=execution.ITEM[x["n"]]["title"]))).strip(),
            "ok": U["accept_ok"], "missing": "", "fields": []}) for x in _to_accept(b)[1]),
            _done(t, "gate_later", "dismiss", quiet=True)]
    if kind == SWITCH:
        return [_act("switch", _switch_words(ref), main=True, dialog="buy" if rest == "buy" else "sell"),
                _done(t, "not_now", "dismiss", quiet=True)]
    if kind == VARIANT:
        ways = bizproc_variant.buttons(b, n)
        return [*(_act(f"try{x['n']}", (x["label"], x["tip"]), main=not x["n"], path=x["path"], body=x["body"])
                  for x in ways), *([_done(t, "keep", "dismiss", quiet=True)] if ways else [])]
    return []



def _kind(t: dict, tests: set[int]) -> str:
    ref = str(t["ref"] or "")
    if _selling(t):
        return "selling"
    for prefix, kind in ((REPLY, "reply"), (MAIL, "mail"), (PARTNER, "setup"), (TERMS, "approve"), (PAY, "pay"),
                         (ACTION, "request"), (ONCE, "once"), (JOB, "job"), (SWITCH, "switch"), (GATE, "gate"), (VARIANT, "variant"),
                         (ISSUE, "issue"), (EXIT, "exit"), (CONTENT, "content")):
        if ref.startswith(prefix):
            return kind
    return "login" if t["vault_name"] else "test" if t["id"] in tests else "answer"


def shortlist(b: dict) -> list[dict]:
    from . import bizproc_auto
    bid = b["id"]
    others = _others(b)
    tests = {t["task"] for t in _tests(b, bizproc_auto)}
    marks = ",".join("?" * len(others))
    level = {i["id"]: i for i in P.open_issues(bid)}
    out = []
    for t in db.q("SELECT id, list, ref, title, vault_name, category, created_by FROM tasks WHERE business_id=? AND status='open' AND "
                  "(list='checklist' AND (ref LIKE 'partner:%' OR ref LIKE 'process-%' OR ref LIKE 'process:%' OR ref LIKE "
                  "'mail:%' OR ref LIKE 'exit:%' OR ref LIKE 'exit-content:%') OR list='question' AND category IN (?,?) AND created_by='supervisor' OR "
                  f"id IN ({marks})) ORDER BY id", (bid, *SELLING, *others)):
        kind = _kind(t, tests)
        i = level.get(int(t["ref"][len(ISSUE):])) if kind == "issue" and t["ref"][len(ISSUE):].isdigit() else None
        waits = WAITS.get(kind) or ("units" if i and i["key"].startswith("overdue:") else "partner" if i and
                                    i["key"].split(":")[0] in MEMBER_ISSUES else "process")
        out.append({"id": t["id"], "ref": t["ref"] or "", "kind": kind, "title": _cut(re.sub(r"\s+", " ", t["title"])),
                    "waits": WORDS["waits"][waits], "level": (i or {}).get("level") or "", "href": href(bid, t["id"])})
    out.sort(key=lambda x: (ORDER.index(x["kind"]), x["level"] != "failed", x["id"]))
    return out
