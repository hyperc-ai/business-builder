from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import db, events

REF = "transition:"
BY = "the app"
STEMS = ("recon_off", "ref_off", "contradicted", "size_up")
EVERY_S = 600
MEMO_MAX = 2000
APPLIED_SHOWN = 4

db.register_schema("""
CREATE TABLE IF NOT EXISTS risk_calibration (business_id TEXT PRIMARY KEY, at REAL NOT NULL, doc TEXT NOT NULL);
""")


def _register_tables() -> None:
    """The (former) calibration table goes with its business (businesses.delete, an undone clone)."""
    from . import workflow_schema
    if "risk_calibration" not in workflow_schema.BUSINESS_TABLES:
        workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES, "risk_calibration")


_register_tables()

WORDS = {
    "title.recon_off": "Send recorded outcomes only",
    "title.ref_off": "Leave the reference history {set} out",
    "title.contradicted": "Leave the method {method} blank",
    "title.size_up": "Buy more per order: {to}",
    "why.recon_off": ("Your recorded outcomes alone are enough for P34 to learn from, and {n} own trade{s} "
                      "were compared with their reconstruction."),
    "why.ref_off": "Your own history alone is enough for P34 to learn from.",
    "why.contradicted": ("Your own trades contradict this method. It called winner or not right on {agree} of "
                         "{n} trade{s}."),
    "why.size_up": "{n} trade{s} settled since the order size was set.",
    "count.counting": "Being counted.",
    "count.unknown": "Not counted yet. It is counted after the next data profile.",
    "count.uncounted": "Not counted yet.",
    "count.own": "{have} of {need} own trades compared so far.",
    "count.settled": "{have} of {need} trades settled so far.",
    "count.last": "The order size is already P34's own quantity.",
    "state.asked": "Asked in question #{tid}.",
    "state.asked_outcome": "The question about your outcomes asks this (question #{tid}).",
    "state.asked_wait": "The question about your outcomes will ask this.",
    "state.applied": "Applied on {when}.",
    "state.kept": "You chose to keep it as it is.",
    "state.moved": "It was applied before and the setting was changed back since. It is not offered again.",
    "state.trial": "Not offered now. The app made this setting looser so that P34 finds trades.",
    "state.low": "Not offered. You chose low risk.",
    "state.data_tab": "You can leave it blank on the Data tab.",
    "apply": "Apply it",
    "apply.tip": "Change the setting as described. It applies from the next fit on.",
    "q_title": "{title} for “{name}”?",
    "q_body": ("Why now: {why}\n\nWhat changes: {what}.\n\n{said}\n\n“{keep}” changes nothing, and this step is "
               "not offered again the same way."),
    "opt_keep": "Keep as it is",
    "q_notice": "“{name}”: a next step for the risk strategy is ready for your answer (question #{tid}).",
    "asked": "risk strategy, next step “{title}”: asked the member (question #{tid})",
    "applied": "risk strategy, next step “{title}”: applied by the app (mode {mode})",
    "refused": "risk strategy, next step “{title}”: not applied — {why}",
    "blanked": "risk strategy: the method {method} is left blank — own trades contradict it (mode {mode})",
}

_workers: dict[str, threading.Thread] = {}
_looked: dict[str, float] = {}
_memo: dict[tuple, dict] = {}
_started: dict[tuple, tuple] = {}
_guard = threading.Lock()


def _risk() -> Any:
    from . import risk
    return risk


def _cal(key: str) -> Any:
    return _risk().CALIBRATION[key]


def _s(n: Any) -> str:
    return "" if n == 1 else "s"


def _err(bid: Any, what: str, e: Exception) -> None:
    try:
        events.emit("error", f"{what}: {type(e).__name__}: {e}"[:400], business_id=bid)
    except Exception:
        pass



def _own(bid: str) -> dict:
    """The STORED comparison of the own trades with the methods (outcome_own.stored) — {} before any."""
    try:
        from . import outcome_own
        got = outcome_own.stored(bid)
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _settled_since(bid: str) -> int:
    r = db.q1("SELECT MAX(at) at FROM risk_journal WHERE business_id=? AND lever='size.rule' AND version_id IS NOT "
              "NULL", (str(bid),)) or {}
    at = float(r.get("at") or 0)
    t = db.q1("SELECT COUNT(*) n FROM trades WHERE business_id=? AND status='settled' AND "
              "COALESCE(settled_at, updated_at)>=?", (str(bid), at)) or {}
    return int(t.get("n") or 0)



def _scales() -> bool:
    try:
        from . import risk_size
        return bool(risk_size.scales())
    except Exception:
        return False


def _next_size(size: dict) -> dict | None:
    risk = _risk()
    one = bool((size or {}).get("one_lot"))
    now = risk._size_rank(size)
    scaled = one and _scales()
    for rule, n in _cal("size_steps"):
        if one and (rule == "p34" or (rule == "times" and not scaled)):
            continue
        step = {"rule": rule, "n": n, "one_lot": one}
        if risk._size_rank(step) > now:
            return step
    return None


def _steps(b: dict, lv: dict, own: dict) -> list[dict]:
    from . import outcome_own, p34
    risk = _risk()
    out: list[dict] = []
    rc = lv.get("recon") or {}
    on = bool(rc.get("on", True))
    if on:
        have, need = int(own.get("compared") or 0), int(_cal("own_compared_min"))
        out.append({"id": "recon_off", "stem": "recon_off", "title": WORDS["title.recon_off"],
                    "direction": "tighter", "lever": "recon.on", "change": {"recon": {"on": False}},
                    "why": WORDS["why.recon_off"].format(n=have, s=_s(have)), "ready": have >= need, "have": have,
                    "need": need, "wait": WORDS["count.own"].format(have=have, need=need), "counted": True})
    for k in sorted(lv.get("refs") or {}):
        if lv["refs"][k] is not False:
            out.append({"id": f"ref_off:{k}", "stem": "ref_off", "title": WORDS["title.ref_off"].format(set=k),
                        "direction": "tighter", "lever": f"refs.{k}", "change": {"refs": {k: False}},
                        "why": WORDS["why.ref_off"], "ready": True, "counted": True})
    blank = list(p34.blank_of(b))
    from .labels import METHOD_ID
    for m, c in sorted((own.get("methods") or {}).items()):
        if not isinstance(c, dict) or not outcome_own.contradicted(c) or m in blank or not METHOD_ID.match(str(m)):
            continue
        n, agree = int(c.get("n") or 0), int(c.get("agree") or 0)
        out.append({"id": f"contradicted:{m}", "stem": "contradicted", "method": m,
                    "title": WORDS["title.contradicted"].format(method=m), "direction": "tighter",
                    "lever": "recon.blank", "blank": sorted({*blank, m}), "change": {},
                    "why": WORDS["why.contradicted"].format(agree=agree, n=n, s=_s(n)), "ready": True,
                    "counted": True})
    size = lv.get("size") or {}
    nxt = _next_size(size)
    if nxt is not None:
        have, need = _settled_since(b["id"]), int(_cal("size_up_settled"))
        to = risk.value_words("size.rule", nxt)
        out.append({"id": "size_up", "stem": "size_up", "title": WORDS["title.size_up"].format(to=to),
                    "direction": "looser", "lever": "size.rule", "change": {"size": nxt},
                    "why": WORDS["why.size_up"].format(n=have, s=_s(have)),
                    "ready": have >= need, "have": have, "need": need,
                    "wait": WORDS["count.settled"].format(have=have, need=need), "counted": False})
    return out


def _target(b: dict, lv: dict, t: dict) -> tuple[dict, dict, Any]:
    """(the business as the step's count reads it, the whole candidate record, the lever's value after it)."""
    risk = _risk()
    if t["stem"] == "contradicted":
        return {**b, "label_blank": json.dumps(t["blank"])}, lv, t["blank"]
    new, errs = risk.norm_levers(t["change"], base=lv)
    if errs:
        raise ValueError("; ".join(errs))
    return b, new, risk._lever_value(new, t["lever"])


def _mark(to: Any) -> Any:
    if isinstance(to, (int, float)) and not isinstance(to, bool):
        return round(float(to), 4)
    return json.dumps(to, sort_keys=True, default=str)


def _key(b: dict, bc: dict, seq: int) -> str:
    return json.dumps([_risk()._table_sigs(b.get("folder")), int(seq), bc.get("label_blank") or "",
                       b.get("fit_data") or "", b.get("label_policy") or "", *_settle(bc)], sort_keys=True,
                      default=str)


def _settle(bc: dict) -> tuple[Any, bool]:
    try:
        from . import p34, unsettled
        h = p34.horizon_of(bc)
        return h, (bool(unsettled.learned(bc)) if h else False)
    except Exception:
        return None, False


def _past(bid: str, seq: int) -> dict:
    from . import risk_journal
    risk = _risk()
    failed = {(str(r.get("lever")), _mark(r.get("to"))) for r in risk_journal.failed(bid)}
    asked = {r["ref"]: int(r["id"]) for r in db.q(
        "SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND category=? AND "
        "status='open' AND COALESCE(ref,'') LIKE ?", (bid, risk.CATEGORY, REF + "%"))}
    seen = set()
    for r in db.q("SELECT ref, doc FROM risk_proposals WHERE business_id=? AND kind='transition' ORDER BY id DESC "
                  "LIMIT 60", (bid,)):
        try:
            if int((json.loads(r.get("doc") or "{}") or {}).get("seq", -1)) == int(seq):
                seen.add(str(r.get("ref") or ""))
        except (TypeError, ValueError):
            continue
    applied = [r for r in risk_journal.rows(bid, limit=60)
               if str(r.get("cause") or "").startswith(REF) and r.get("version_id")
               and r.get("verdict") in ("", "helped")]
    done: dict[tuple, set] = {}
    blanked: set = set()
    for r in db.q("SELECT lever, frm, dst, cause FROM risk_journal WHERE business_id=? AND version_id IS NOT NULL AND "
                  "cause LIKE ? ORDER BY id DESC LIMIT 500", (bid, REF + "%")):
        to = risk_journal._load(r.get("dst"))
        done.setdefault((str(r.get("cause")), str(r.get("lever"))), set()).add(_mark(to))
        if r.get("cause") == REF + "contradicted" and r.get("lever") == "recon.blank":
            was = risk_journal._load(r.get("frm"))
            blanked |= {str(m) for m in (to if isinstance(to, list) else [])} \
                - {str(m) for m in (was if isinstance(was, list) else [])}
    trial = {str(r["lever"]) for r in db.q(
        "SELECT lever, direction, who_kind, verdict FROM risk_journal WHERE id IN (SELECT MAX(id) FROM risk_journal "
        "WHERE business_id=? AND version_id IS NOT NULL GROUP BY lever)", (bid,))
        if r.get("direction") == "looser" and r.get("who_kind") != "member" and r.get("verdict") in ("", "helped")}
    return {"failed": failed, "asked": asked, "seen": seen, "applied": applied, "done": done, "blanked": blanked,
            "trial": trial}


def _outcome_question(bid: str, method: str) -> int | None:
    """The open outcome question (outcome_choice) that asks about `method` — its task id, None without one."""
    try:
        from . import outcome_choice
        for r in outcome_choice.rows(bid, "asked"):
            if method in ((r.get("finding") or {}).get("methods") or []) and r.get("task_id"):
                t = db.q1("SELECT id FROM tasks WHERE id=? AND status='open'", (int(r["task_id"]),))
                if t:
                    return int(t["id"])
    except Exception:
        return None
    return None


def _kept(bid: str) -> set:
    try:
        from . import outcome_choice
        return set(outcome_choice.kept(bid))
    except Exception:
        return {"*"}


def _state(b: dict, lv: dict, t: dict, past: dict, kept: set) -> tuple[str, int | None]:
    ref = REF + t["id"]
    if ref in past["asked"]:
        return "asked", past["asked"][ref]
    if t["stem"] == "contradicted":
        if "*" in kept or t["method"] in kept:
            return "kept", None
        if t["method"] in past.get("blanked", ()):
            return "moved", None
        tid = _outcome_question(b["id"], t["method"]) if lv["mode"] == "ask" else None
        return ("asked", tid) if tid else ("open", None)
    try:
        _bc, _new, to = _target(b, lv, t)
    except Exception:
        return "kept", None
    if (t["lever"], _mark(to)) in past["failed"]:
        return "kept", None
    was = past.get("done", {}).get((ref, t["lever"]))
    if was and (t["stem"] != "size_up" or _mark(to) in was):
        return "moved", None
    if t["direction"] != "looser" and t["lever"] in past.get("trial", ()):
        return "trial", None
    return "open", None


def _member_set(lv: dict, lever: str) -> bool:
    """Whether the lever's value in force is the member's own (the record's `set`: the Risk tab, an answered question, the Data tab)."""
    e = (lv.get("set") or {}).get(lever)
    return isinstance(e, dict) and e.get("by_kind") == "member"


def _count(b: dict, lv: dict, t: dict, seq: int, *, start: bool) -> tuple[dict | None, str]:
    risk = _risk()
    bc, new, _to = _target(b, lv, t)
    key = _key(b, bc, seq)
    pv = risk.checked(bc, new)
    at = (b["id"], t["id"])
    with _guard:
        if pv is None:
            m = _memo.get(at)
            pv = m["pv"] if m and m["key"] == key else None
        else:
            if len(_memo) >= MEMO_MAX:
                _memo.clear()
            _memo[at] = {"key": key, "pv": pv}
    if pv is not None:
        return pv, "exact"
    g = risk.preview(bc, new)
    if g.get("source") == "grid" and g.get("ok") is False:
        return g, "grid"
    if t["stem"] == "recon_off" and risk.grid(b) is None:
        return None, "unknown"
    if start:
        if _may_start(at, key):
            risk.check_start(bc, [{"levers": new}], purpose="transition")
            return (g if g.get("source") == "grid" else None), "counting"
    return (g if g.get("source") == "grid" else None), "counting" if risk._live_check(b["id"]) else "uncounted"


def _may_start(at: tuple, key: str) -> bool:
    now = time.time()
    with _guard:
        had = _started.get(at)
        if had and had[0] == key and now - had[1] < float(_cal("exact_cache_s")):
            return False
        if len(_started) >= MEMO_MAX:
            _started.clear()
        _started[at] = (key, now)
        return True


def _floor(pv: dict | None) -> tuple[Any, Any]:
    """(have, need) of the first hard floor a count misses — of the first hard floor when none is missed."""
    hard = [f for f in (pv or {}).get("floors") or [] if f.get("hard")]
    pick = next((f for f in hard if f.get("ok") is not True), hard[0] if hard else None)
    return (pick.get("have"), pick.get("need")) if pick else (None, None)



def list_for(b: dict, *, edit: bool = True, loosen: bool = True) -> list[dict]:
    try:
        return _list(b, edit=edit, loosen=loosen)
    except Exception as e:
        _err((b or {}).get("id"), "the risk strategy's next steps could not be listed", e)
        return []


def _list(b: dict, *, edit: bool, loosen: bool) -> list[dict]:
    risk = _risk()
    bid = b["id"]
    cur = risk.current(bid)
    seq = int(cur["seq"])
    lv = risk._levers(b, cur)
    own = _own(bid)
    past = _past(bid, seq)
    kept = _kept(bid)
    start = bool(edit and risk.enabled() and risk.brief(b) and b.get("status") != "archived")
    out = []
    for t in _steps(b, lv, own):
        state, tid = _state(b, lv, t, past, kept)
        waits = state == "trial"
        moved = state == "moved"
        state = "open" if state in ("trial", "moved") else state
        have, need, words, enabled = t.get("have"), t.get("need"), [], False
        if not t["ready"]:
            words.append(t.get("wait") or "")
        elif waits:
            words.append(WORDS["state.trial"])
        elif t["counted"] and state != "kept":
            try:
                pv, how = _count(b, lv, t, seq, start=start and state == "open" and not moved)
            except Exception:
                pv, how = None, "unknown"
            if how == "counting":
                words.append(WORDS["count.counting"])
            elif how in ("unknown", "uncounted") or pv is None:
                words.append(WORDS["count.unknown" if how == "unknown" else "count.uncounted"])
            else:
                have, need = _floor(pv)
                enabled = how == "exact" and pv.get("ok") is True
                words.append(". ".join(x for x in (pv.get("said"), "" if enabled else pv.get("warning")) if x) + ".")
        elif not t["counted"]:
            enabled = True
            words.append(t["why"])
        if state == "asked":
            words.append(WORDS["state.asked_outcome" if t["stem"] == "contradicted" else "state.asked"]
                         .format(tid=tid))
        elif state == "kept":
            words.append(WORDS["state.kept"])
        elif moved:
            words.append(WORDS["state.moved"])
            if t["stem"] == "contradicted":
                words.append(WORDS["state.data_tab"])
        elif t["stem"] == "contradicted":
            words.append(WORDS["state.asked_wait" if lv["mode"] == "ask" else "state.data_tab"])
        elif t["direction"] == "looser" and lv["mode"] == "low":
            words.append(WORDS["state.low"])
        action = None
        if enabled and state == "open" and not waits and edit and t["stem"] != "contradicted" \
                and (loosen or t["direction"] != "looser"):
            action = risk._action(f"next:{t['id']}", WORDS["apply"], WORDS["apply.tip"], "PUT",
                                  f"businesses/{bid}/risk", {"levers": t["change"], "base": seq})
        out.append({"id": t["id"], "title": t["title"], "direction": t["direction"], "enabled": bool(enabled),
                    "state": state, "count": {"have": have, "need": need, "words": " ".join(w for w in words if w)},
                    "help": f"next.{t['stem']}", "action": action})
    live = {r["id"] for r in out}
    for r in past["applied"][:APPLIED_SHOWN]:
        tid_ = str(r["cause"])[len(REF):]
        stem = tid_.split(":", 1)[0]
        if tid_ in live or stem not in STEMS:
            continue
        live.add(tid_)
        out.append({"id": tid_, "title": risk.change_words_of(r["lever"], r.get("frm"), r.get("to")),
                    "direction": r.get("direction") or "tighter", "enabled": False, "state": "applied",
                    "count": {"have": None, "need": None,
                              "words": WORDS["state.applied"].format(when=risk.day_words(r.get("at")))},
                    "help": f"next.{stem}", "action": None})
    return out



def on_tick(b: dict, event: str, **kw: Any) -> None:
    try:
        risk = _risk()
        bid = (b or {}).get("id")
        if not bid or event not in ("tick", "trade", "profile") or not risk.enabled() or not risk.brief(b) \
                or b.get("status") == "archived":
            return
        now = time.time()
        if event == "tick" and now - _looked.get(bid, 0) < EVERY_S:
            return
        t = _workers.get(bid)
        if t is not None and t.is_alive():
            return
        _looked[bid] = now
        t = threading.Thread(target=_run, args=(bid,), daemon=True, name=f"risk-transition-{bid}")
        _workers[bid] = t
        t.start()
    except Exception as e:
        _err((b or {}).get("id"), "the risk strategy's next steps could not be looked at", e)


def _run(bid: str) -> None:
    try:
        run(bid)
    except Exception as e:
        _err(bid, "the risk strategy's next steps failed", e)


def run(bid: str, _again: bool = True) -> str:
    from . import p34
    risk = _risk()
    b = db.business(bid)
    if not b or not risk.enabled() or not risk.brief(b) or b.get("status") == "archived":
        return ""
    own = _own(bid)
    cur = risk.current(bid)
    seq = int(cur["seq"])
    lv = risk._levers(b, cur)
    mode = lv["mode"]
    past = _past(bid, seq)
    kept = _kept(bid)
    for t in _steps(b, lv, own):
        if not t["ready"]:
            continue
        state, _tid = _state(b, lv, t, past, kept)
        if state != "open" or REF + t["id"] in past["seen"]:
            continue
        looser = t["direction"] == "looser"
        if (looser and mode == "low") or (t["stem"] == "contradicted" and mode == "ask"):
            continue
        check, pv = None, None
        if t["counted"]:
            pv, how = _count(b, lv, t, seq, start=False)
            if how == "unknown" or (how == "grid" and pv is not None):
                continue
            if how != "exact":
                bc, new, _to = _target(b, lv, t)
                if how != "counting" and not _may_start((bid, t["id"]), _key(b, bc, seq)):
                    continue
                st = risk.check_start(bc, [{"levers": new}], purpose="transition")
                risk.check_wait(bid, st["id"], float(_cal("check_timeout_s")) + 60)
                pv = risk.checked(bc, new, st["id"])
                check = st["id"]
                if pv is not None and not pv.get("stale"):
                    with _guard:
                        _memo[(bid, t["id"])] = {"key": _key(b, bc, seq), "pv": pv}
            if pv is None or pv.get("ok") is not True:
                continue
        fresh = db.business(bid) or b
        cur2 = risk.current(bid)
        if int(cur2["seq"]) != seq or risk._levers(fresh, cur2)["mode"] != mode \
                or list(p34.blank_of(fresh)) != list(p34.blank_of(b)) or p34.policy_of(fresh) != p34.policy_of(b) \
                or fresh.get("status") == "archived":
            return run(bid, False) if _again else ""
        done = _act(fresh, lv, t, mode, pv, check, seq)
        if done:
            return done
    return ""


def _act(b: dict, lv: dict, t: dict, mode: str, pv: dict | None, check: str | None, seq: int) -> str:
    risk = _risk()
    bid = b["id"]
    if t["stem"] == "contradicted":
        from . import label_policy, p34
        now = list(p34.blank_of(b))
        kept = _kept(bid)
        if t["method"] in now or "*" in kept or t["method"] in kept:
            return ""
        label_policy.store_blank(b, sorted({*now, t["method"]}), BY, cause="transition:contradicted")
        events.emit("supervisor", WORDS["blanked"].format(method=t["method"], mode=mode), business_id=bid)
        events.state(bid, risk.SIGNAL)
        return f"applied:{t['id']}"
    if mode in ("auto", "low") and (t["direction"] != "looser" or mode == "auto") \
            and not (t["direction"] != "looser" and _member_set(lv, t["lever"])):
        try:
            out = risk.store(b, t["change"], source="app", by=BY, cause=REF + t["id"], check=check, base=seq,
                             evidence=t["why"][:400], why=t["title"])
        except risk.Conflict:
            return ""
        if out.get("status") in ("ok", "unchanged"):
            events.emit("supervisor", WORDS["applied"].format(title=t["title"], mode=mode), business_id=bid)
            return f"applied:{t['id']}"
        if t["direction"] != "looser" or out.get("journal") or out.get("floor") or out.get("retry"):
            events.emit("supervisor", WORDS["refused"].format(title=t["title"], why=out.get("why") or ""),
                        business_id=bid)
            return ""
    return _ask(b, lv, t, pv, seq)


def _ask(b: dict, lv: dict, t: dict, pv: dict | None, seq: int) -> str:
    risk = _risk()
    name = b.get("name") or b["id"]
    _bc, new, to = _target(b, lv, t)
    what = risk.change_words_of(t["lever"], risk._lever_value(lv, t["lever"]), to)
    said = ((pv or {}).get("said") or "").strip()
    body = WORDS["q_body"].format(why=t["why"], what=what[:1].upper() + what[1:],
                                  said=(said + ".") if said and not said.endswith(".") else said,
                                  keep=WORDS["opt_keep"])
    body = "\n\n".join(p for p in body.split("\n\n") if p.strip())
    options = [{"label": t["title"] + risk.RECOMMENDED, "action": "apply", "levers": t["change"],
                "cause": REF + t["id"], "preview": pv},
               {"label": WORDS["opt_keep"], "action": "keep"}]
    tid = risk.offer(b, kind="transition", ref=REF + t["id"], title=WORDS["q_title"].format(title=t["title"], name=name),
                     body=body, options=options, doc={"why": t["why"], "what": what, "seq": seq, "id": t["id"],
                                                      "lever": t["lever"], "to": to})
    events.emit("supervisor", WORDS["asked"].format(title=t["title"], tid=tid), business_id=b["id"])
    try:
        db.notify(b["id"], "info", WORDS["q_notice"].format(name=name, tid=tid), task_id=tid)
    except Exception:
        pass
    return f"asked:{t['id']}"


def on_answer(b: dict, proposal: dict, option: dict, task: dict) -> bool:
    return True
