from __future__ import annotations

import time
from typing import Any

from . import bizproc as P, db, events, secretscan, vault

ENGINES = ("placing", "exit", "write_off")
SHOWN = ("agent", "api", "code")
LADDER = ("robot", "code", "service")
WAITS = ("member", "event", "robot")
AGAIN_MIN, AGAIN_MAX = 6 * 3600.0, 30 * 86400.0
AGAIN_DOUBLES = 5
TEXT_MIN, TEXT_MAX = 20, 2000

WORDS = {
    "why": {
        "way": "nobody has checked yet that this app can do it at this market without a person",
        "unshown": "nothing shows yet that this works without a person: {said}",
        "test": "a way without a person is found, and it is not built and tested yet",
        "failed": "the last test stopped: {needs}",
        "event": "a way without a person is found, and something has to happen at the market first: {needs}. A robot looks "
                 "again on {when}",
        "cart": "a way without a person is found. Its test waits until the portfolio in the market's cart is paid or gone",
        "person": "until now a person had to do it. A robot looks for a way without one: {said}",
    },
    "proof": {
        "placing": "a robot bought portfolio #{id} by itself on {when}",
        "exit": "the exit system set a price at the market by itself on {when}",
        "policy": "the app's own pay robot orders and pays at this market with the member's checkout code",
    },
    "todo": {
        "test": "a way is found: build it, test it up to the last click, and record it (`hcb process tried`)",
        "again": "its last test stopped ({needs}): remove the cause and test it again",
        "design": "its design describes another way of doing it: write it again for the way it is done now",
        "design_only": "its design describes another way of doing it: write only the design again, and test nothing",
        "no_design": "its design is not written",
    },
    "err": {
        "app": "only for a step this app does itself (--mode app)",
        "way": "way: for a step this app does itself (--mode app), or one of mode agent, api or code without a partner. "
               "For any other step the partner's facts say it",
        "text": "{field}: say it in a sentence or more ({lo} to {hi} characters)",
        "secret": "{field}: it holds a password, key or token. Keep it in the Vault and name the entry",
        "no_way": "first say how the step is done without a person, and what shows it: `hcb process way {key} --how \"…\" "
                  "--evidence \"…\"`",
        "waits": "waits: member (with --task: the checklist item or question that asks them), event (something at the "
                 "market has to happen first; with --again) or robot",
        "again": "again: when a robot looks again at what has to happen first, from 6h to 30d, as in 12h or 4d. When could "
                 "it have happened at the earliest?",
        "again_only": "again: only with --waits event",
        "refused": "for-good: say who refuses it for good, in which words and where they stand, and why nothing the member "
                   "can do, pay, pass or wait for changes it ({lo} to {hi} characters). What the account only has to get or "
                   "earn first (an approval, a review, a deposit, some rounds) is set-up: record the way (`hcb process way "
                   "{key}`) and what its test still needs (`hcb process tried {key} --failed --needs \"…\" --waits …`)",
        "has_way": "a way is recorded for this step: “{how}”. Something is still missing for it? That is set-up: `hcb process "
                   "tried {key} --failed --needs \"…\" --waits member --task ID` (the member does it once) or `--waits event "
                   "--again 4d` (it has to happen at the market first). The way itself is refused for good? Take it back "
                   "first: `hcb process way {key} --clear --why \"…\"`",
        "has_partner": "{name} is chosen for this step, and what is still missing there is set-up. It refuses for good? "
                       "First `hcb process choose {key} --why \"…\"`: nobody carries it",
        "way_none": "no way is recorded for this step as it is done now",
        "task": "task: the number of the open checklist item or question that asks the member for what is missing",
        "ladder": "tried: before a person is the answer, say for each of {names} why it cannot do this step "
                  "(`--tried '{{\"robot\": \"…\", \"code\": \"…\", \"service\": \"…\"}}'`, {lo} characters or more each). "
                  "robot: an AI robot in the business's own browser, signed in from the Vault, does what a person does on a "
                  "page; it is no person. code: the interface or a script. service: a company whose ordinary product it "
                  "is. One of them can do a part? Then split the step: only the rest is still open",
    },
    "label": {
        "searching": "Looking for a full-auto way", "setup": "Full auto possible", "live": "Full auto",
        "building": "Being built now", "looking": "A robot looks now", "queued": "A robot starts soon",
        "manual": "Needs a person", "switch": "Full auto ready, switched off", "mail": "Waits for your yes each time",
        "once": "To do once", "done": "Done", "limit": "Way found, its limit is not confirmed",
        "load": "Way found, what a unit earns is not known yet",
    },
    "stage": {
        "way": "A way without a person", "limit": "Enough capacity", "partner": "Set-up with {name}", "built": "Build",
        "tested": "Test", "on": "Running by itself",
    },
    "stage_text": {
        "no_way": "Not yet. A robot looks for it.",
        "partner": "Its account and your approval are still missing.",
        "approval": "It is checked. Your approval is still missing.",
        "check": "Your part of the set-up is done. The robot checks it next.",
        "check_approval": "Your part of the set-up is done. The robot's check and your approval are still missing.",
        "app": "The app has this part.",
        "test_ok": "{when}: {how}",
        "test_bad": "{when}: stopped. {needs}",
        "test_event": "Something has to happen at the market first: {needs}. A robot looks again on {when}.",
        "untested": "Not yet. A robot tests it up to the last click; it buys and sells nothing.",
        "code_untested": "The app tests it once it is written.",
        "code_next": "The app tests it next.",
        "agent": "Not yet. A robot goes through it once and reports.",
        "off_buy": "Automatic buying is off.", "off_sell": "Automatic selling is off.",
        "later": "Not yet.",
    },
    "switch": {
        "buy": ("Turn on automatic buying", "The robot then places each portfolio within the limits you set"),
        "sell": ("Turn on automatic selling", "The app then lists and prices by itself within the limits you see first"),
    },
    "said": {
        "way": "Process: “{title}” — a way without a person is found: {how}",
        "no_way": "Process: “{title}” — the way found before does not work: {why}",
        "ok": "Process: “{title}” was tested and works without a person: {how}",
        "bad": "Process: the test of “{title}” stopped: {needs}",
    },
}



def sign(row: dict) -> str:
    """The way a step is done now: what is recorded about another one says nothing about it."""
    return f"{row.get('mode') or ''}|{row.get('engine') or ''}|{row.get('partner_id') or 0}"


def _own(row: dict, field: str) -> dict | None:
    d = (row.get("auto") or {}).get(field)
    return d if isinstance(d, dict) and d.get("for") == sign(row) else None


def _day(at: Any) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(float(at or 0)))


def proven(b: dict, row: dict) -> tuple[str, float] | None:
    """(what the app itself did at this market with nobody's help, when): the best test there is."""
    if row.get("engine") == "placing":
        r = db.q1("SELECT id, committed_at at FROM trades WHERE business_id=? AND committed_at IS NOT NULL AND "
                  "json_extract(meta, '$.committed_by')='robot' ORDER BY committed_at DESC LIMIT 1", (b["id"],))
        return (WORDS["proof"]["placing"].format(id=r["id"], when=_day(r["at"])), float(r["at"])) if r else None
    if row.get("engine") == "exit":
        from . import execution
        acts = ",".join(f"'{k}'" for k in execution.VENUE_ACTIONS if k != "revise")
        r = db.q1(f"SELECT ts at FROM exit_prices WHERE business_id=? AND kind IN ({acts}) AND mode='auto' AND "
                  "status='confirmed' AND COALESCE(json_extract(data, '$.test'), 0)=0 ORDER BY id DESC LIMIT 1", (b["id"],))
        return (WORDS["proof"]["exit"].format(when=_day(r["at"])), float(r["at"])) if r else None
    return None


def way(b: dict, row: dict) -> dict | None:
    """{how, evidence, at}: how the app does this step here, or None while nobody looked."""
    if w := _own(row, "way"):
        return w
    if done := proven(b, row):
        return {"how": done[0], "evidence": "", "at": None}
    if row.get("engine") == "placing":
        from . import autopay
        if autopay.policy(b):
            return {"how": WORDS["proof"]["policy"], "evidence": "", "at": None}
    return None


def test(b: dict, row: dict) -> dict | None:
    """{ok, how, needs, waits, task, at} of the last test of the way it is done now."""
    t, done = _own(row, "test"), proven(b, row)
    if done and done[1] <= float(((row.get("auto") or {}).get("since") or {}).get(sign(row)) or 0):
        done = None
    if t and (t.get("ok") or not done or done[1] <= float(t.get("at") or 0)):
        return t
    return {"ok": True, "how": done[0], "at": None} if done else None


def gap(b: dict, row: dict) -> tuple[str, str, str] | None:
    """(state, why, reason) of a step that is not known to work here without a person; None: it is."""
    W = WORDS["why"]
    if row.get("mode") in SHOWN and not row.get("partner_id") and not row.get("live_at") and not _own(row, "way"):
        return "searching", W["unshown"].format(said=row.get("channel_why") or ""), "way"
    if row.get("mode") != "app" or row.get("engine") not in ENGINES:
        return None
    if not way(b, row):
        return "searching", W["way"], "way"
    t = test(b, row)
    if waiting(t):
        return "setup", W["event"].format(needs=str(t.get("needs") or "").rstrip("."), when=_day(t["again"])), "test"
    if not (t or {}).get("ok") and row["engine"] == "placing" and not asks_member(t) and in_cart(b):
        return "setup", W["cart"], "test"
    if not t:
        return "setup", W["test"], "test"
    return None if t.get("ok") else ("setup", W["failed"].format(needs=str(t.get("needs") or "").rstrip(".")), "test")


def waiting(t: dict | None, now: float | None = None) -> bool:
    return bool(t) and not t.get("ok") and t.get("waits") == "event" and \
        (time.time() if now is None else now) < float(t.get("again") or 0)


def asks_member(t: dict | None) -> bool:
    """A test that stopped at something the member has to do, and their task is still open."""
    return bool(t) and not t.get("ok") and t.get("waits") == "member" and \
        bool(db.q1("SELECT 1 FROM tasks WHERE id=? AND status='open'", (t.get("task"),)))


def looked(row: dict) -> bool:
    """Every machine was looked at before this step was called a person's."""
    return isinstance((row.get("auto") or {}).get("ladder"), dict)


def touches_cart(steps: list[dict], step: dict, row: dict) -> bool:
    """Testing this step fills the market's cart: the purchase, by this app or by a robot nobody has seen do it yet."""
    return P._buys(steps, step) and (row.get("engine") == "placing" or row.get("mode") == "agent" and
                                     not (row.get("health") or {}).get("ok"))


def buying(b: dict) -> bool:
    """in_cart, or the business's own robot buys now (sizing._busy: it may work on the same account)."""
    return in_cart(b) or bool(db.q1("SELECT 1 FROM runs WHERE business_id=? AND kind='main' AND stage='execute' AND "
                                    "status IN ('queued','running')", (b["id"],)))


def in_cart(b: dict) -> bool:
    """A portfolio waits in the market's cart to be paid, or a robot fills or pays one: a test would touch it."""
    return bool(db.q1("SELECT 1 FROM trades WHERE business_id=? AND (status='cart_ready' OR status='proposed' AND "
                      "(COALESCE(cart_url,'')!='' OR COALESCE(checkout_url,'')!='' OR json_extract(meta, '$.cart') IS NOT "
                      "NULL))", (b["id"],)) or db.q1(
        "SELECT 1 FROM runs WHERE business_id=? AND status IN ('queued','running') AND role LIKE 'cart_%'", (b["id"],)))


def answered(b: dict, row: dict, since: float, now: float | None = None) -> bool:
    t = _own(row, "test") or {}
    if not t.get("ok") and t.get("waits") == "event":
        return since < float(t.get("again") or 0) <= (time.time() if now is None else now)
    return not t.get("ok") and t.get("waits") == "member" and bool(db.q1(
        "SELECT 1 FROM tasks WHERE id=? AND status!='open' AND updated_at>?", (t.get("task"), since)))


def todo(b: dict, row: dict, now: float | None = None) -> str:
    """What a robot can do now about a step of the app's that is being set up ('' = nothing: it waits for the member, for something at the market, or for the cart to be paid)."""
    t = test(b, row)
    if row.get("engine") == "placing" and not (t or {}).get("ok") and buying(b):
        return ""
    if not t:
        return WORDS["todo"]["test"]
    if t.get("ok"):
        return ""
    if waiting(t, now) or asks_member(t):
        return ""
    return WORDS["todo"]["again"].format(needs=P._text(t.get("needs"), 200).rstrip("."))


def design_behind(row: dict) -> bool:
    return bool(row.get("design")) and (row.get("auto") or {}).get("design_for") != sign(row)



def _said(value: Any, field: str, errs: list[str]) -> str:
    text = P._text(value, TEXT_MAX + 1) if isinstance(value, str) else ""
    if not TEXT_MIN <= len(text) <= TEXT_MAX:
        errs.append(WORDS["err"]["text"].format(field=field, lo=TEXT_MIN, hi=TEXT_MAX))
    elif secretscan.find(text):
        errs.append(WORDS["err"]["secret"].format(field=field))
    return vault.redact(text)


def keep(b: dict, key: str, **fields: Any) -> None:
    """Merge into the step's `auto` document (a value None takes the field away)."""
    with P._lock:
        doc = {**(P.need_step(b["id"], key)[2].get("auto") or {}), **fields}
        P.update_step(b["id"], key, auto={k: v for k, v in doc.items() if v is not None})


def set_way(b: dict, key: Any, how: Any, evidence: Any, *, by: str, run_id: str | None = None) -> str:
    """How the step is done with nobody's help, and what shows it."""
    _, s, row = P.need_step(b["id"], key)
    errs: list[str] = []
    if not (row["mode"] == "app" and row["engine"] in ENGINES or row["mode"] in SHOWN and not row["partner_id"]):
        errs.append(WORDS["err"]["way"])
    how, evidence = _said(how, "how", errs), _said(evidence, "evidence", errs)
    if errs:
        raise P.Invalid(errs)
    record_way(b, row, how, evidence, by)
    if row["verdict"] in ("access", P.AGAIN_ACCESS):
        P.update_step(b["id"], s["key"], verdict="", verdict_why="", verdict_at=None)
        keep(b, s["key"], refused=None)
    events.emit("supervisor", WORDS["said"]["way"].format(title=s["title"], how=how[:400]), business_id=b["id"],
                run_id=run_id)
    return s["key"]


def clear_way(b: dict, key: Any, why: Any, *, by: str, run_id: str | None = None) -> str:
    """The way recorded before does not work at this market: it goes, and its test with it."""
    _, s, row = P.need_step(b["id"], key)
    if not _own(row, "way"):
        raise P.Refused(WORDS["err"]["way_none"])
    errs: list[str] = []
    text = _said(why, "why", errs)
    if errs:
        raise P.Invalid(errs)
    since = {**((row.get("auto") or {}).get("since") or {}), sign(row): time.time()}
    keep(b, s["key"], way=None, test=None, since=since)
    if row["mode"] in SHOWN:
        untested(b, row)
    said = WORDS["said"]["no_way"].format(title=s["title"], why=text[:400])
    P.note(b["id"], "job", said.removeprefix("Process: "), step=s["key"], ok=False, run_id=run_id)
    events.emit("supervisor", said, business_id=b["id"], run_id=run_id)
    return s["key"]


def for_good(b: dict, row: dict, text: Any, errs: list[str]) -> str:
    """What shows that a step is refused for good (the verdict `access`)."""
    E = WORDS["err"]
    if w := _own(row, "way"):
        errs.append(E["has_way"].format(key=row["key"], how=P._text(w["how"], 200)))
    if ps := P.partner_rows(b["id"]).get(row.get("partner_id") or 0):
        errs.append(E["has_partner"].format(key=row["key"], name=ps["name"]))
    said = P._text(text, TEXT_MAX + 1) if isinstance(text, str) else ""
    if not TEXT_MIN <= len(said) <= TEXT_MAX:
        errs.append(E["refused"].format(key=row["key"], lo=TEXT_MIN, hi=TEXT_MAX))
    elif secretscan.find(said):
        errs.append(E["secret"].format(field="for-good"))
    return vault.redact(said)


def record_way(b: dict, row: dict, how: str, evidence: str, by: str) -> None:
    """The way as it is now."""
    auto = row.get("auto") or {}
    was, t, now = _own(row, "way") or {}, _own(row, "test") or {}, time.time()
    same = was.get("how") == how
    since = dict(auto.get("since") or {})
    if not same and (auto.get("way") or t and not t.get("ok")):
        since[sign(row)] = now
    keep(b, row["key"], since=since or None, way={"how": how, "evidence": evidence, "at": now, "by": by, "for": sign(row)},
         **({} if same or not t else {"test": None}))
    if row["mode"] in SHOWN and spoken(row) != how:
        untested(b, row)


def spoken(row: dict) -> str:
    return (_own(row, "way") or {}).get("how") or row.get("channel_why") or ""


def untested(b: dict, row: dict) -> None:
    """The step goes another way now."""
    from . import bizproc_code, bizproc_partner
    _, s, row = P.need_step(b["id"], row["key"])
    old = {"script_for": -1} if row["script"] and s["kind"] in ("buy", "pay") else {}
    P.update_step(b["id"], row["key"], **bizproc_partner.UNTESTED, **bizproc_partner.CLEAN, **old)
    if row.get("incident"):
        P.close_issue(b, bizproc_code.issue_key(row["key"]), "it is done in another way now")


def set_tried(b: dict, key: Any, *, ok: bool, how: Any, evidence: Any = "", needs: Any = "", waits: Any = "",
              task: Any = None, again: Any = None, by: str, run_id: str | None = None) -> str:
    _, s, row = P.need_step(b["id"], key)
    E, errs = WORDS["err"], []
    if row["mode"] != "app" or row["engine"] not in ENGINES:
        errs.append(E["app"])
    elif not way(b, row):
        errs.append(E["no_way"].format(key=s["key"]))
    out: dict[str, Any] = {"ok": ok, "how": _said(how, "how", errs)}
    if ok:
        out["evidence"] = _said(evidence, "evidence", errs)
    else:
        out["needs"], out["waits"] = _said(needs, "needs", errs), waits or "robot"
        if out["waits"] not in WAITS:
            errs.append(E["waits"])
        elif out["waits"] == "event":
            from . import scheduler_scripts
            wait = None if isinstance(again, bool) else P._num(scheduler_scripts.parse_every(again))
            if wait is None or not AGAIN_MIN <= wait * 60 <= AGAIN_MAX:
                errs.append(E["again"])
            else:
                was = _own(row, "test") or {}
                out["looks"] = int(was.get("looks") or 0) + 1 if was.get("waits") == "event" else 0
                out["again"] = time.time() + max(wait * 60, AGAIN_MIN * 2 ** min(out["looks"], AGAIN_DOUBLES))
        elif out["waits"] == "member":
            t = db.q1("SELECT id FROM tasks WHERE id=? AND business_id=? AND status='open'", (task, b["id"])) \
                if type(task) is int else None
            if not t:
                errs.append(E["task"])
            out["task"] = task
    if again is not None and out.get("waits") != "event":
        errs.append(E["again_only"])
    if errs:
        raise P.Invalid(errs)
    keep(b, s["key"], test={**out, "at": time.time(), "by": by, "run_id": run_id, "for": sign(row)})
    text = WORDS["said"]["ok" if ok else "bad"].format(title=s["title"], how=out["how"][:400],
                                                       needs=str(out.get("needs") or "")[:400])
    P.note(b["id"], "job", text.removeprefix("Process: "), step=s["key"], ok=ok, run_id=run_id)
    events.emit("supervisor", text, business_id=b["id"], run_id=run_id)
    return s["key"]


def ladder(raw: Any, errs: list[str]) -> dict:
    """The robot's word that no robot, no code and no service does the step, one reason for each."""
    d = raw if isinstance(raw, dict) else {}
    said = {k: P._text(d.get(k), 1000) if isinstance(d.get(k), str) else "" for k in LADDER}
    if set(d) - set(LADDER) or any(len(x) < TEXT_MIN for x in said.values()):
        errs.append(WORDS["err"]["ladder"].format(names=", ".join(LADDER), lo=TEXT_MIN))
    elif secretscan.find(" ".join(said.values())):
        errs.append(WORDS["err"]["secret"].format(field="tried"))
    return {k: vault.redact(x) for k, x in said.items()}


def execute_line(b: dict) -> str:
    """The Execute stage's robot, when it buys by itself: the way that was tested for this business."""
    try:
        from . import bizproc_code
        v, rows = P.current(b["id"]), P.step_rows(b["id"])
        for s in ((v or {}).get("doc") or {}).get("steps") or []:
            row = rows.get(s["key"]) or {}
            if s["kind"] != "buy":
                continue
            how = ""
            if row.get("engine") == "placing" and (t := _own(row, "test")) and t.get("ok") and (w := way(b, row)):
                how = w["how"]
            elif row.get("mode") in SHOWN and row.get("live_at") and bizproc_code.step_health(
                    b, s, row, P.partner_rows(b["id"]).get(row.get("partner_id") or 0))[0] == "live":
                how = spoken(row)
            if how:
                return (f" The way tested for “{P._text(s['title'], 80)}”: {P._text(how, 600)} (`hcb process show --step "
                        f"{s['key']}`). Go this way, also on a page: after `ready_to_pay` you may press its last button, "
                        "with our balance or a method saved there, including on the member's own computer (Browser Link) when "
                        "autopilot is on. Card fields, a code, a CAPTCHA and ordinary terms are steps to complete; hand "
                        "over only what the tools cannot finish.")
    except Exception as e:
        events.emit("error", f"the tested way to buy was not read: {type(e).__name__}: {e}", business_id=b.get("id"))
    return ""



def busy(step: dict, x: dict, robot: dict | None, building: set[str]) -> str:
    """building | looking | queued: a process robot is on this step now ('' = none is)."""
    if not robot or robot["job"] not in ("source", "build") or robot["step"] not in ("", step["key"]):
        return ""
    mine = robot["step"] == step["key"] or (x.get("state") == "searching" if robot["job"] == "source"
                                            else step["key"] in building)
    if not mine:
        return ""
    return "queued" if robot["status"] != "running" else "looking" if robot["job"] == "source" else "building"


def _limit(row: dict, x: dict) -> bool:
    """Somebody is chosen for the step, and only what they can carry is open."""
    return x.get("state") == "searching" and bool(row.get("partner_id")) and bool(row.get("mode")) and \
        x.get("reason") not in ("person", "way", P.APPROVAL) and not row.get("verdict")


def label(step: dict, row: dict, x: dict, now: str = "") -> str:
    """The step's few words beside its dot."""
    W, st = WORDS["label"], x.get("state") or ""
    if st in ("searching", "setup", "unscalable") and now:
        return W[now]
    if _limit(row, x):
        from . import bizproc_partner
        return W["load" if x["reason"] == bizproc_partner.NO_LOAD else "limit"]
    if x.get("more"):
        return W["setup"]
    if x.get("reason") in (P.SWITCH, P.APPROVAL):
        return W["switch" if x["reason"] == P.SWITCH else "mail"]
    if step["per"] == "once" and st in ("setup", "live"):
        return W["done" if st == "live" else "once"]
    if st == "unscalable" and x.get("reason") == "manual":
        return W["manual"]
    return W.get(st) or P.WORDS["step"].get(st, "")


def stages(b: dict, step: dict, row: dict, x: dict, partner: dict | None) -> list[dict]:
    if step["per"] == "once" or not row:
        return []
    T, W, out = WORDS["stage_text"], WORDS["stage"], []
    st, mode, app = x.get("state") or "", row.get("mode") or "", row.get("mode") == "app"

    def add(key: str, done: bool, text: str, **kw: Any) -> None:
        out.append({"key": key, "label": W[key].format(**kw), "done": done, "text": text})
    w = way(b, row) if app else None
    shown = _own(row, "way") if mode in SHOWN else None
    limit = _limit(row, x) or bool(x.get("reason") == "capacity" and partner and not row.get("verdict"))
    partner = None if mode == "member" or x.get("reason") in ("person", "manual") else partner
    found = bool(w) if app else limit or st not in ("searching", "unscalable")
    known = w or shown
    add("way", found, (" ".join(p for p in (known["how"], known["evidence"]) if p) if known else row.get("channel_why") or "")
        if found else x.get("why") or T["no_way"])
    if partner and found:
        add("limit", not limit, x.get("why") or "" if limit else "")
    if app:
        if row["engine"] == "exit":
            from . import execution
            ex = execution.summary(b, [])
            add("built", bool(ex) and ex["state"] not in ("gated", "stale"), (ex or {}).get("words") or T["later"])
        t = test(b, row)
        text = T["untested"] if not t else T["test_ok"].format(when=_day(t["at"]), how=t["how"]) if t.get("ok") and t["at"] \
            else t["how"] if t.get("ok") else T["test_event"].format(
                when=_day(t["again"]), needs=str(t.get("needs") or "").rstrip(".")) if waiting(t) else \
            T["test_bad"].format(when=_day(t["at"]), needs=t.get("needs") or "")
        add("tested", bool(t and t.get("ok")), text)
    else:
        if partner:
            from . import bizproc_partner
            checked, yes = partner.get("checked_at"), partner.get("approved_at")
            add("partner", partner["status"] == "live", "" if partner["status"] == "live" else
                T["approval" if checked and not yes else "partner" if partner["status"] != "checking" else
                  "check" if yes else "check_approval"], name=bizproc_partner.short(partner["name"]))
        h, t = row.get("health") or {}, row.get("test") or {}
        if mode == "agent":
            add("tested", bool(h.get("ok")), T["agent"] if not h.get("at") else T["test_ok" if h.get("ok") else "test_bad"]
                .format(when=_day(h["at"]), how=h.get("text") or "", needs=h.get("text") or ""))
        elif mode in ("api", "code") or row.get("script"):
            add("built", bool(row.get("script")), "")
            add("tested", bool(row.get("script_sha")), "" if row.get("script_sha") else T["code_untested"] if
                not row.get("script") else T["code_next"] if not t or t.get("ok") else
                T["test_bad"].format(when=_day(t.get("at")), needs=t.get("text") or ""))
    ran = st in ("failed", "attention")
    add("on", st == "live" or st == "attention" and bool(x.get("works")) and not app and mode != "mail",
        "" if st == "live" else x.get("why") or "" if ran or x.get("reason") == P.APPROVAL or x.get("more") else
        T["off_buy" if _buying(step) else "off_sell"] if x.get("reason") == P.SWITCH else T["later"])
    first = next((i for i, o in enumerate(out) if not o["done"]), len(out))
    return [{"key": o["key"], "label": o["label"], "text": P._text(o["text"], 1200),
             "state": "done" if o["done"] else "now" if i == first else "later"} for i, o in enumerate(out)]


def _buying(step: dict) -> bool:
    return step["kind"] in P.ENGINE_KINDS["placing"]


def switch(step: dict, x: dict) -> dict | None:
    """The member's own last step, when it is all that is missing: {op: buy | sell, label, tip}."""
    if x.get("reason") != P.SWITCH:
        return None
    op = "buy" if _buying(step) else "sell"
    return {"op": op, "label": WORDS["switch"][op][0], "tip": WORDS["switch"][op][1]}
