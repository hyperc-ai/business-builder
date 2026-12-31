from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

from . import bizproc as P, db, events, secretscan, vault

REF = "process-variant:"
VARIANTS_MAX = 3
LABEL_MIN = 2
SAID = {"change": (20, 1200), "doubt": (10, 1000), "checked": (20, 1200), "none": (20, 1200)}
HOW = (20, 800)
EVIDENCE_MAX, EVIDENCE = 8, (10, 500)
FIELDS = ("label", "line_item", "change", "steps", "evidence", "doubt")
NUMBERS = ("capacity", "time", "economics")
WAIT_S = 20.0
STEER_ROOM = 4000

WORDS = {
    "need": "no way without a person was found for: {steps}",
    "schema": {
        "checked": "what you tried once more in this business, and why it does not work",
        "variants": "one to three paths, the most promising first: [{label, line_item, change, steps, evidence, doubt}]",
        "label": "what is different, in at most 80 characters: the name of the variant",
        "line_item": "the decision this variant puts to P34, whole: one line item, key, decision, price and cost, outcome, "
                     "constraints (40 to 8,000 characters)",
        "change": "for the member: what this variant does differently, in two or three plain sentences",
        "steps": "{\"<key of each blocked step>\": \"which machine or company does it there, or why it is not needed any "
                 "more\"}, with the numbers when the verdict is capacity, time or economics",
        "evidence": "[\"the page's address, and what it shows\"], one to eight",
        "doubt": "what could still need a person, or is not checked yet",
        "none": "instead of `variants`: why no path of this market promises more",
    },
    "item": {
        "one": "Try a variant that can run by itself: “{label}”",
        "many": "Choose a variant that can run by itself",
        "bell": "“{business}” cannot run by itself. The robot suggests a variant: “{label}”",
        "making": "**The copy is being made now.** It appears in the list of businesses, and the bell tells you.\n\n",
        "blocked": "This business cannot run by itself the way it works now:\n\n{blockers}\n\n",
        "checked": "The robot looked for another way here once more: {checked}\n\n",
        "suggests": "It suggests a variant. A variant is a copy of this business on the same market that takes another "
                    "path.\n\n",
        "suggest_many": "It suggests {n} variants. A variant is a copy of this business on the same market that takes "
                        "another path. The most promising one comes first.\n\n",
        "name": ("**“{label}”**", "**Variant {n}: “{label}”**"),
        "path": "{name}\n\n{change}\n\nIt decides: {decides}\n\nHow the blocked steps go there:\n\n{steps}\n\n"
                "Not certain yet: {doubt}\n\nWhat the robot read:\n\n{evidence}\n\n",
        "ends": "The button makes the copy with its data and starts its robot. The robot first checks that the path holds. "
                "The copy has its own costs: robot tokens and P34 fits. Automatic buying is off there until you turn it on. "
                "This business goes on as it is.",
    },
    "try": ("Try this variant", "Try variant {n}", "Make this copy of the business and start its robot (uses robot tokens)"),
    "said": {
        "made": "“{name}” is made, and its robot starts.",
        "open": "Open it",
        "making": "The copy is being made. It takes a few minutes: the bell tells you when it is there.",
        "unfinished": "“{name}” is made. The app is still setting it up, and starts its robot after that.",
        "bell": "“{business}”: the variant “{name}” is made, and its robot starts",
        "bell_failed": "“{business}”: the variant was not made: {why}",
        "not_started": "“{name}” is made, but its robot did not start: {why}. Start it on its own page.",
    },
    "note": {
        "suggests": "No way without a person was found here. Suggested instead: {labels}.",
        "none": "No way without a person was found here, and no variant promises more: {why}",
        "made": "The member chose the variant “{label}”: “{name}”.",
    },
    "err": {
        "not_red": "the process is not red now: no variant is needed. `hcb process show` says what is",
        "doc": "the suggestion: {{\"checked\": \"…\", \"variants\": [{{{fields}}}]}}, or {{\"checked\": \"…\", \"none\": "
               "\"…\"}} (`hcb process schema`)",
        "many": "variants: one to {n}, the most promising first",
        "variant": "{at}: an object with {fields}, and nothing else",
        "text": "{field}: say it in {lo} to {hi} characters",
        "steps": "{at}.steps: say for each blocked step ({keys}) how it goes there with nobody",
        "unknown": "{at}.steps.{key}: not one of the blocked steps ({keys})",
        "number": "{at}.steps.{key}: say the numbers, as its verdict does ({code})",
        "evidence": "{at}.evidence: one to {n} sentences, each with the page or the answer it comes from ({lo} to {hi} "
                    "characters)",
        "family": "{at}.label: “{label}” is there already as “{name}”. Suggest another path, or none",
        "twice": "{at}.label: two variants have this name",
        "secret": "the suggestion holds a password, key or token. Keep it in the Vault and name the entry",
        "decided": "the member has decided on a variant for exactly these steps. Suggest no other one unless they ask",
        "making": "The copy is being made already.",
        "over": "This suggestion is settled already. Reload the page.",
        "n": "n and sha: the variant as the page showed it; reload the page and read it again",
        "changed": "The suggestion changed since you read it. Read it again, then decide.",
        "failed": "The copy was not made: {why}",
    },
    "facts": {
        "blocked": "Blocked, with nobody or nothing to do it by itself:",
        "family": "The businesses of this market family (a path one of them takes is no suggestion):",
        "this": " (this business)",
        "earlier": "Suggested before:",
        "open": "waits for the member", "taking": "is being made", "taken": "was made", "away": "the member did not want it",
        "none": "no path promised more then",
    },
    "origin": "This business is a VARIANT of “{name}”, made for one reason: to run by itself. There this blocked it:",
    "origin_path": "The path it was made for: {change}",
    "origin_steps": "How the blocked steps were to go here:",
    "origin_doubt": "Not certain then: {doubt}",
    "origin_first": "Check exactly these points first. One does not hold? Look for another way for that step like for any "
                    "other, and say so with a verdict when there is none: the member made this copy for it.",
    "steer": {
        "head": "“{name}” cannot run by itself, so its process robot suggested this variant and the member chose it: "
                "“{label}”.\n{route}\nThe path: {change}",
        "blocked": "What blocked the other business, and how it goes here with nobody:",
        "step": "- {title} ({why}). Here: {how}",
        "doubt": "Not certain yet: {doubt}",
        "rule": "Choose the route and the line item so that each of these steps runs with no person. A path that needs a "
                "person each time again is not what this variant is for.",
    },
}

_making: set[int] = set()



def blockers(ev: dict) -> list[dict]:
    """The steps that make the process red: [{key, title, code (bizproc.VERDICTS), why}]."""
    if ev["state"] != "unscalable":
        return []
    return [{"key": s["key"], "title": s["title"], "code": x["reason"], "why": x["why"]}
            for s in ev["version"]["doc"]["steps"] if s["required"] and
            (x := ev["steps"][s["key"]])["state"] == "unscalable"]


def _version(b: dict) -> str:
    from . import bizproc_robot
    return bizproc_robot._version_key(b)


def _mark(b: dict, red: list[dict]) -> str:
    """The blockers' fingerprint: which steps and which verdicts, never the words (each robot writes others)."""
    target = P.target_of(b["id"]) if any(x["code"] in ("capacity", "economics") for x in red) else None
    return hashlib.sha256(db.jdump([_version(b), sorted((x["key"], x["code"]) for x in red), target]).encode()).hexdigest()[:32]


def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    red, doc = db.jload(r["blockers"], []), db.jload(r["doc"], {})
    return {**r, "blockers": red if isinstance(red, list) else [], "doc": doc if isinstance(doc, dict) else {},
            "sha": hashlib.sha256(r["doc"].encode()).hexdigest()[:32]}


def _rows(bid: str) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM bizproc_variants WHERE business_id=? ORDER BY id DESC", (bid,))]


def answer(b: dict, ev: dict) -> dict | None:
    red = blockers(ev)
    if not red:
        return None
    keys, version = {x["key"] for x in red}, _version(b)
    mark = _mark(b, red)
    for r in _rows(b["id"]):
        if r["version"] == version and (r["mark"] == mark if r["status"] == "none" else
                                        keys <= {x.get("key") for x in r["blockers"]}):
            return r
    return None


def needed(b: dict, ev: dict) -> str:
    """Why a robot should look for a variant now ('' = it should not)."""
    red = blockers(ev)
    return WORDS["need"].format(steps=", ".join(x["key"] for x in red)) if red and not answer(b, ev) else ""


def _put_away(bid: str, r: dict) -> bool:
    from . import bizproc_tasks
    return (bizproc_tasks._asked(bid).get(f"{REF}{r['id']}") or {}).get("sha") == r["sha"]



def _kin(b: dict) -> list[dict]:
    root = b.get("family_id") or b["id"]
    return db.q("SELECT id, name, variant_label, line_item, instrument, process, status FROM businesses WHERE id=? OR "
                "family_id=? ORDER BY created_at", (root, root))


def _name(v: Any) -> str:
    return " ".join(str(v or "").split()).casefold()


def _said(v: Any, field: str, lo: int, hi: int, errs: list[str]) -> str:
    text = P._text(v, hi + 1) if isinstance(v, str) else ""
    if not lo <= len(text) <= hi:
        errs.append(WORDS["err"]["text"].format(field=field, lo=lo, hi=hi))
    return vault.redact(text)


def clean(b: dict, raw: Any, red: list[dict]) -> dict:
    """The robot's document as it is kept; bizproc.Invalid with everything that is wrong."""
    from . import contract
    E, errs, names = WORDS["err"], [], ", ".join(FIELDS)
    if not isinstance(raw, dict) or set(raw) - {"checked", "variants", "none"} or ("none" in raw) == ("variants" in raw):
        raise P.Invalid(E["doc"].format(fields=names))
    if secretscan.find(db.jdump(raw)):
        errs.append(E["secret"])
    out: dict[str, Any] = {"checked": _said(raw.get("checked"), "checked", *SAID["checked"], errs)}
    if "none" in raw:
        out["none"] = _said(raw["none"], "none", *SAID["none"], errs)
        if errs:
            raise P.Invalid(errs)
        return out
    given = raw["variants"]
    if not isinstance(given, list) or not 1 <= len(given) <= VARIANTS_MAX:
        raise P.Invalid([*errs, E["many"].format(n=VARIANTS_MAX)])
    code = {x["key"]: x["code"] for x in red}
    keys, there = ", ".join(code), {_name(r["variant_label"]): r["name"] for r in _kin(b) if r["variant_label"]}
    seen: set[str] = set()
    out["variants"] = []
    for i, v in enumerate(given):
        at = f"variants[{i}]"
        if not isinstance(v, dict) or set(v) - set(FIELDS):
            errs.append(E["variant"].format(at=at, fields=names))
            continue
        label = _said(v.get("label"), f"{at}.label", LABEL_MIN, contract.LABEL_MAX, errs)
        errs += contract._name_errors(label, f"{at}.label", contract.LABEL_MAX)
        if _name(label) in there:
            errs.append(E["family"].format(at=at, label=label, name=there[_name(label)]))
        elif label and _name(label) in seen:
            errs.append(E["twice"].format(at=at))
        seen.add(_name(label))
        errs += contract._text_errors(v.get("line_item"), f"{at}.line_item")
        how = v.get("steps")
        how = how if isinstance(how, dict) else {}
        if missing := [k for k in code if k not in how]:
            errs.append(E["steps"].format(at=at, keys=", ".join(missing)))
        steps = {}
        for k, x in how.items():
            if k not in code:
                errs.append(E["unknown"].format(at=at, key=P._text(k, 40), keys=keys))
                continue
            steps[k] = _said(x, f"{at}.steps.{k}", *HOW, errs)
            if code[k] in NUMBERS and not any(c.isdigit() for c in steps[k]):
                errs.append(E["number"].format(at=at, key=k, code=code[k]))
        ev = v.get("evidence")
        ev = [P._text(x, EVIDENCE[1] + 1) if isinstance(x, str) else "" for x in ev] if isinstance(ev, list) else []
        if not 1 <= len(ev) <= EVIDENCE_MAX or not all(EVIDENCE[0] <= len(x) <= EVIDENCE[1] for x in ev):
            errs.append(E["evidence"].format(at=at, n=EVIDENCE_MAX, lo=EVIDENCE[0], hi=EVIDENCE[1]))
        out["variants"].append({
            "label": label, "line_item": vault.redact(str(v.get("line_item") or "").strip()),
            "change": _said(v.get("change"), f"{at}.change", *SAID["change"], errs), "steps": steps,
            "evidence": [vault.redact(x) for x in ev], "doubt": _said(v.get("doubt"), f"{at}.doubt", *SAID["doubt"], errs)})
    if errs:
        raise P.Invalid(errs)
    return out


def file(b: dict, raw: Any, *, by: str, run_id: str | None = None, asked: bool = False) -> dict:
    """What the robot found for a red process: paths the member may try, or none."""
    bid, E = b["id"], WORDS["err"]
    if not blockers(P.evaluate(b)):
        raise P.Refused(E["not_red"])
    with P._lock:
        ev = P.evaluate(b)
        red = blockers(ev)
        if not red:
            raise P.Refused(E["not_red"])
        doc = clean(b, raw, red)
        was = answer(b, ev)
        if was and was["status"] == "taking":
            raise P.Refused(E["making"])
        if was and not asked and (was["status"] == "taken" or was["status"] == "open" and _put_away(bid, was)):
            raise P.Refused(E["decided"])
        now = time.time()
        fields = {"version": _version(b), "mark": _mark(b, red), "blockers": db.jdump(red), "doc": db.jdump(doc),
                  "status": "none" if "none" in doc else "open", "by": by, "run_id": run_id, "updated_at": now}
        if was and was["status"] in ("open", "none"):
            vid = was["id"]
            db.update("bizproc_variants", "id", vid, fields)
        else:
            vid = db.insert("bizproc_variants", {"business_id": bid, "created_at": now, **fields})
    N = WORDS["note"]
    text = N["none"].format(why=doc["none"]) if "none" in doc else N["suggests"].format(
        labels=", ".join(f"“{v['label']}”" for v in doc["variants"]))
    P.note(bid, "job", text, run_id=run_id)
    events.emit("supervisor", f"Process: {text}", business_id=bid, run_id=run_id)
    now_ev = P.settle(b)
    events.state(bid, P.SIGNAL)
    return {"ok": True, "suggestion": vid, "variants": len(doc.get("variants") or []),
            "process": {"state": now_ev["state"], "reason": now_ev["reason"]}}



def _to_decide(b: dict, ev: dict) -> dict | None:
    r = answer(b, ev)
    return r if r and r["status"] in ("open", "taking") and r["doc"].get("variants") else None


def items(b: dict, ev: dict) -> dict[str, dict]:
    """bizproc_tasks.KINDS: {ref: {title, body, sha, bell}} — the suggestion while the process is red for what it is about."""
    from . import contract
    from .bizproc_tasks import _line
    r = _to_decide(b, ev)
    if not r:
        return {}
    W, doc = WORDS["item"], r["doc"]
    title = {x["key"]: _line(x["title"], 200) for x in r["blockers"]}
    red = "\n".join(f"- **{_line(x['title'], 200)}**: {_line(x['why'], 600)}" for x in blockers(ev))
    many = len(doc["variants"]) > 1
    paths = "".join(W["path"].format(
        name=W["name"][many].format(n=n, label=_line(v["label"], 80)), change=_line(v["change"], 1200),
        decides=_line(contract.line_item_excerpt(v["line_item"], 300), 300),
        steps="\n".join(f"- **{title.get(k) or _line(k, 40)}**: {_line(x, 800)}" for k, x in v["steps"].items()),
        doubt=_line(v["doubt"], 1000), evidence="\n".join(f"- {_line(x, 500)}" for x in v["evidence"]))
        for n, v in enumerate(doc["variants"], 1))
    n, first = len(doc["variants"]), _line(doc["variants"][0]["label"], 80)
    return {f"{REF}{r['id']}": {
        "title": W["one"].format(label=first) if n == 1 else W["many"], "sha": r["sha"],
        "bell": W["bell"].format(business=b.get("name"), label=first),
        "body": (W["making"] if r["status"] == "taking" else "") + W["blocked"].format(blockers=red) +
        W["checked"].format(checked=_line(doc["checked"], 1200)) +
        (W["suggests"] if n == 1 else W["suggest_many"].format(n=n)) + paths + W["ends"]}}


def buttons(b: dict, vid: int) -> list[dict]:
    """The buttons of the suggestion that make a copy: [{n, label, tip, path, body}]; [] when there is nothing to try now."""
    r = _to_decide(b, P.evaluate(b))
    if not r or r["id"] != vid or r["status"] != "open":
        return []
    one, each, tip = WORDS["try"]
    count = len(r["doc"]["variants"])
    return [{"n": n, "label": one if count == 1 else each.format(n=n + 1), "tip": tip,
             "path": f"process/variant/{vid}/try", "body": {"n": n, "sha": r["sha"]}} for n in range(count)]


def taken(bid: str, vid: int) -> bool:
    return bool(db.q1("SELECT 1 FROM bizproc_variants WHERE id=? AND business_id=? AND status='taken'", (vid, bid)))


def waits(bid: str, vid: int) -> bool:
    """Nobody decided on it yet: it stays while a robot is changing the steps (bizproc_tasks._moving)."""
    return bool(db.q1("SELECT 1 FROM bizproc_variants WHERE id=? AND business_id=? AND status IN ('open','taking')",
                      (vid, bid)))



class _Job:
    """One copy being made: what came of it, and whether the page has stopped waiting."""

    def __init__(self) -> None:
        self.lock, self.done = threading.Lock(), threading.Event()
        self.made: dict | None = None
        self.words, self.error, self.late = "", None, False


def take(b: dict, vid: int, n: Any, sha: Any, who: str, wait: float | None = None, accesses: bool = False) -> dict:
    """The member chose path `n` of the suggestion they read (`sha`): the copy is made and started."""
    from . import ops
    bid, E = b["id"], WORDS["err"]
    if isinstance(n, bool) or not isinstance(n, int) or not isinstance(sha, str) or not sha:
        raise P.Invalid(E["n"])
    if full := ops.capacity_refusal():
        raise P.Refused(full)
    with P._lock:
        r = _to_decide(b, P.evaluate(b))
        if not r or r["id"] != vid:
            raise P.Refused(E["over"])
        if r["status"] == "taking":
            raise P.Refused(E["making"])
        if r["sha"] != sha or not 0 <= n < len(r["doc"]["variants"]):
            raise P.Refused(E["changed"])
        now = time.time()
        db.update("bizproc_variants", "id", vid, {"status": "taking", "chosen": n, "taken_at": now, "taken_by": who,
                                                  "updated_at": now})
        _making.add(vid)
    job = _Job()
    threading.Thread(target=_run, args=(job, bid, vid, who, accesses), daemon=True, name=f"process-variant-{vid}").start()
    job.done.wait(WAIT_S if wait is None else wait)
    with job.lock:
        if not job.done.is_set():
            job.late = True
    if job.late:
        P.settle(b)
        return {"said": WORDS["said"]["making"]}
    if job.error:
        raise job.error
    return {"said": job.words, "link": {"label": WORDS["said"]["open"], "href": f"#/b/{job.made['id']}"}}


def _run(job: _Job, bid: str, vid: int, who: str, accesses: bool = False) -> None:
    from . import appstore, businesses, contract
    try:
        r = _row(db.q1("SELECT * FROM bizproc_variants WHERE id=?", (vid,)))
        v = r["doc"]["variants"][r["chosen"]]
        nb = contract.create_variant(bid, accesses, variant_label=v["label"], line_item=v["line_item"], copy_data=True, start=False,
                                     steer=steer(db.business(bid), r, v), try_instrument=True)
        try:
            job.made, job.words = _finish(bid, vid, nb["id"], who)
        except Exception as e:
            events.emit("error", f"Process: the variant was not finished: {type(e).__name__}: {str(e)[:300]}",
                        business_id=bid)
            job.made, job.words = nb, WORDS["said"]["unfinished"].format(name=nb["name"])
    except appstore.NotEntitled as e:
        job.error = e
    except contract.Invalid as e:
        job.error = P.Refused(WORDS["err"]["failed"].format(why="; ".join(e.errors)))
    except businesses.NoRoom as e:
        job.error = P.Refused(str(e))
    except Exception as e:
        why = vault.redact(f"{type(e).__name__}: {str(e)[:300]}")
        events.emit("error", f"Process: the variant was not made: {why}", business_id=bid)
        job.error = P.Refused(WORDS["err"]["failed"].format(why=why))
    if job.error:
        _again(bid, vid)
    else:
        _making.discard(vid)
    with job.lock:
        job.done.set()
    if job.late:
        _tell(bid, job.made, job.words, str(job.error or ""))


def _tell(bid: str, made: dict | None, words: str, why: str) -> None:
    """The bell, for a member whose page did not wait."""
    S, name = WORDS["said"], (db.business(bid) or {}).get("name")
    if made:
        ok = words == S["made"].format(name=made["name"])
        db.notify(bid, "info" if ok else "warn", S["bell"].format(business=name, name=made["name"]) if ok else words)
    else:
        db.notify(bid, "error", S["bell_failed"].format(business=name, why=why)[:500])


def _again(bid: str, vid: int) -> None:
    """Nothing was made: the suggestion waits for the member as before."""
    with P._lock:
        db.x("UPDATE bizproc_variants SET status='open', chosen=NULL, taken_at=NULL, taken_by='', updated_at=? WHERE id=? AND "
             "status='taking'", (time.time(), vid))
        _making.discard(vid)
    if b := db.business(bid):
        P.settle(b)


def _finish(bid: str, vid: int, nid: str, who: str) -> tuple[dict, str]:
    """The copy stands: it knows what it was made for, starts without the process that came with it, and its robot starts."""
    from . import businesses, orchestrator
    src, r = db.business(bid), _row(db.q1("SELECT * FROM bizproc_variants WHERE id=?", (vid,)))
    v, S = r["doc"]["variants"][r["chosen"]], WORDS["said"]
    title = {x["key"]: x for x in r["blockers"]}
    db.merge_meta(nid, variant_path={
        "from": bid, "name": src["name"], "change": v["change"], "doubt": v["doubt"], "evidence": v["evidence"],
        "steps": [{"title": title[k]["title"], "why": title[k]["why"][:600], "how": how}
                  for k, how in v["steps"].items() if k in title]})
    P.forget_copied(db.business(nid))
    businesses.refresh_agent_files(db.business(nid))
    nb = db.business(nid)
    words = S["made"].format(name=nb["name"])
    if not nb.get("started"):
        try:
            orchestrator.start_robot(nid, None, who=who)
        except Exception as e:
            why = vault.redact(f"{type(e).__name__}: {str(e)[:200]}")
            events.emit("error", f"Process: the variant's robot did not start: {why}", business_id=nid)
            words = S["not_started"].format(name=nb["name"], why=why)
    now = time.time()
    db.update("bizproc_variants", "id", vid, {"status": "taken", "variant_bid": nid, "updated_at": now})
    text = WORDS["note"]["made"].format(label=v["label"], name=nb["name"])
    P.note(bid, "job", text)
    events.emit("user", f"Process: {text}", business_id=bid)
    P.settle(src)
    events.state(bid, P.SIGNAL)
    return db.business(nid), words


def mend(b: dict) -> None:
    """bizproc_tasks.mend: a copy that was being made when the app stopped."""
    with P._lock:
        for r in db.q("SELECT * FROM bizproc_variants WHERE business_id=? AND status='taking'", (b["id"],)):
            if r["id"] in _making:
                continue
            nb = _made(b["id"], _row(r))
            if not nb:
                db.update("bizproc_variants", "id", r["id"], {"status": "open", "chosen": None, "taken_at": None,
                                                              "taken_by": "", "updated_at": time.time()})
                continue
            _making.add(r["id"])
            threading.Thread(target=_mended, args=(b["id"], r["id"], nb["id"], r["taken_by"]), daemon=True,
                             name=f"process-variant-{r['id']}").start()


def _mended(bid: str, vid: int, nid: str, who: str) -> None:
    try:
        _tell(bid, *_finish(bid, vid, nid, who), "")
    except Exception as e:
        events.emit("error", f"Process: the variant was not finished: {type(e).__name__}: {str(e)[:300]}", business_id=bid)
    finally:
        _making.discard(vid)


def _made(bid: str, r: dict) -> dict | None:
    """The copy this row's click made (contract.create_variant writes meta.variant_of once it is whole)."""
    try:
        label = r["doc"]["variants"][r["chosen"]]["label"]
    except (KeyError, IndexError, TypeError):
        return None
    for x in db.q("SELECT id FROM businesses WHERE variant_label=? AND created_at>=? ORDER BY created_at DESC",
                  (label.strip(), float(r["taken_at"] or 0))):
        nb = db.business(x["id"])
        if nb and (nb.get("meta") or {}).get("variant_of") == bid:
            return nb
    return None


def steer(src: dict, r: dict, v: dict) -> str:
    from . import instrument
    W = WORDS["steer"]
    line = lambda x, cap: " ".join(str(x or "").split())[:cap]
    head = W["head"].format(name=line(src["name"], 80), label=v["label"], change=line(v["change"], 700),
                            route=instrument.WORDS["variant_route"])
    steps = [W["step"].format(title=line(x["title"], 80), why=line(x["why"], 160), how=line(v["steps"].get(x["key"]), 260))
             for x in r["blockers"] if x["key"] in v["steps"]]
    end = "\n".join((W["doubt"].format(doubt=line(v["doubt"], 400)), W["rule"]))
    while steps and len("\n".join((head, W["blocked"], *steps, end))) > STEER_ROOM:
        steps.pop()
    return "\n".join((head, *([W["blocked"], *steps] if steps else []), end))[:STEER_ROOM]



def facts(b: dict, ev: dict) -> list[str]:
    """For the robot that looks for a variant: what blocks the process, what the market family tries already, and what was suggested before."""
    from . import contract, instrument
    from .bizproc_robot import _line
    F = WORDS["facts"]
    out = [F["blocked"], *(f"- `{x['key']}` ({x['code']}) {_line(x['title'], 80)}: {_line(x['why'], 600)}"
                           for x in blockers(ev)), F["family"]]
    kin, before = _kin(b)[:20], []
    for k in kin:
        br = db.jload(k["process"], {}) if k["process"] else {}
        br = br if isinstance(br, dict) else {}
        route = (instrument.brief_of(k) or {}).get("shortname") or "no instrument"
        out.append(f"- “{_line(k['name'], 80)}”{F['this'] if k['id'] == b['id'] else ''}"
                   f"{' [' + _line(k['variant_label'], 80) + ']' if k['variant_label'] else ''}: {_line(route, 80)}; "
                   f"decides: {_line(contract.line_item_excerpt(k), 160)}; Execute: "
                   f"{P.WORDS['short'].get(br.get('state') or 'none', '')} {_line(br.get('reason'), 160)}".rstrip())
        for r in _rows(k["id"])[:5]:
            how = F["away"] if r["status"] == "open" and _put_away(k["id"], r) else F[r["status"]]
            chosen = r["chosen"] if r["status"] in ("taking", "taken") else None
            names = [v["label"] for n, v in enumerate(r["doc"].get("variants") or []) if chosen in (None, n)]
            before.append(f"- for “{_line(k['name'], 80)}”: {', '.join(f'“{_line(x, 80)}”' for x in names) or '—'} ({how})" +
                          (f": {_line(r['doc'].get('none'), 300)}" if r["status"] == "none" else ""))
    return [*out, *([F["earlier"], *before[:20]] if before else [])]


def origin(b: dict) -> str:
    """For the process robot of a copy that was made here: the path it was made for ('' for every other business)."""
    from .bizproc_robot import _line
    p = (b.get("meta") or {}).get("variant_path")
    if not isinstance(p, dict) or not isinstance(p.get("steps"), list):
        return ""
    steps = [x for x in p["steps"] if isinstance(x, dict)]
    return "\n".join((
        WORDS["origin"].format(name=_line(p.get("name"), 80)),
        *(f"- {_line(x.get('title'), 80)}: {_line(x.get('why'), 600)}" for x in steps),
        WORDS["origin_path"].format(change=_line(p.get("change"), 1200)), WORDS["origin_steps"],
        *(f"- {_line(x.get('title'), 80)}: {_line(x.get('how'), 800)}" for x in steps),
        WORDS["origin_doubt"].format(doubt=_line(p.get("doubt"), 1000)),
        *(f"- {_line(x, 500)}" for x in p.get("evidence") or [] if isinstance(x, str)), WORDS["origin_first"]))


def schema() -> dict:
    """`hcb process schema` → variant."""
    return WORDS["schema"]
