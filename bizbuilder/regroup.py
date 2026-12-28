from __future__ import annotations

import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events

router = APIRouter()

META = "instrument_regroup"
REF = "regroup:"
ACCEPT_REF = "regroup-accept:"
BY_APP = "the app (line items)"
SWITCH = "regroup_backfill"
PER_DAY = "regroup_per_day"
PER_DAY_DEFAULT = 1
PER_DAY_MAX = 5
STATE = "regroup_backfill_state"
QUESTION = "regroup_question"
SETTINGS = (SWITCH, PER_DAY, QUESTION)
REASK_S = 14 * 86400.0
NONE_REASK_S = 60 * 86400.0
START_GRACE_S = 30 * 60.0
TICK_S = 300.0
DAY_S = 86400.0
PREVIEW_TRIES = 4
PREVIEW_V = 2
STAGE_ORDER = {"monitor": 4, "execute": 3, "fit": 2, "assemble": 1}

OPT_YES = "Let a robot work out the grouping and rebuild (recommended)"
OPT_SELF = "I will choose the grouping on the Instrument tab"
OPT_LATER = "Not now"
ACCEPT_YES = "Use this grouping and rebuild"
ACCEPT_NO = "Stop the rebuild"

WORDS = {
    "q_title": "Let a robot work out how “{name}” groups its items, and rebuild its history with it?",
    "q_lead": "{why}",
    "q_single": ("Every line of this business's history can only be bought as one unit: P34 cannot learn order sizes "
                 "from it, and no view can show which venue items a line stands for."),
    "q_any": ("This business's tables were built before line items: no view can show which venue items a line "
              "stands for."),
    "q_evidence_fit": "P34 has already answered on this history ({fits}).",
    "q_evidence_history": "The history is large enough to judge: {menus} menus with outcomes, {deals} labelled deals.",
    "q_evidence_history_settled": ("By the app's count (each menu's latest T), the history is large enough to judge "
                                   "on its settled menus — menus with outcomes: {menus}; labelled deals: {deals}. Its "
                                   "unsettled {stay} unsettled{until}; P34 learns from settled rows only."),
    "q_evidence_history_settled_menus": ("By the app's count (each menu's latest T), the history is large enough to "
                                         "judge on its settled menus — menus with outcomes: {menus}. Its unsettled "
                                         "{stay} unsettled{until}; P34 learns from settled rows only."),
    "q_evidence_history_kept": ("The history is large enough to judge on its settled menus — menus with outcomes: "
                                "{menus}; labelled deals: {deals}. P34 leaves the unsettled {menu_s} out{until}."),
    "q_evidence_history_kept_menus": ("The history is large enough to judge on its settled menus — menus with "
                                      "outcomes: {menus}. P34 leaves the unsettled {menu_s} out{until}."),
    "q_what": ("What the rebuild does: a robot compares ways of grouping the items on the real history — the same "
               "product, a coarser product id, items of similar features or similar descriptions — and chooses one "
               "that gives lines of several units. It records it, rebuilds the past menus, the current menu and the "
               "sales with the grouping kit, and recomputes every outcome from each line's own sales. If no grouping "
               "gives more than one unit per line, nothing is rebuilt and you are told."),
    "q_cost": ("What it costs: about one First-menu run of robot time; new fits wait until it ends; open portfolios "
               "keep their items. Every per-item outcome is replaced by the line's."),
    "q_gets": ("What you get: every view shows the venue items behind each line, and P34 may learn order sizes."),
    "q_recorded": "The grouping written down today: {summary} (recorded as the business already was, never applied).",
    "q_options": ("“{yes}” — the business change starts when nothing else is running. “{self}” — the Line items "
                  "section; your commit rebuilds the business. “{later}” — asked again in {days} days."),
    "q_notice": "“{name}”: may a robot work out how it groups its items and rebuild with it? (question #{tid})",
    "summary": ("Work out how this business groups its items and rebuild its tables with the grouping kit ({who}). "
                "Step 0 at First menu: compare the candidate groupings on the real history and record one that gives "
                "lines of several units (`hcb instrument lines set`), or report that none does (`hcb instrument "
                "regroup none`). Then rebuild the historical menus, the task menu and the sales with "
                "tools/hcb_grouping.py and recompute every outcome from each line's own tape."),
    "who_member": "the member asked",
    "who_app": "the app filed it: the risk strategy says the app decides",
    "who_tab": "the member pressed “Work out the grouping again and rebuild”",
    "filed": "“{name}”: a robot works out how this business groups its items and rebuilds with it — change #{seq}.",
    "auto_filed": ("“{name}”: every line of its history offers one unit, so the app filed a rebuild that works out "
                   "how the business groups its items (change #{seq}). Your risk strategy lets the app decide; you can "
                   "cancel the change on the Market tab."),
    "busy": ("“{name}”: the rebuild by its grouping starts when business change #{seq} has ended."),
    "self_note": "“{name}”: choose the grouping on the Instrument tab — your commit rebuilds the business.",
    "later_note": "“{name}”: the rebuild by its grouping is not started; the app asks again in {days} days.",
    "typed": ("“{name}”: the question about rebuilding by the grouping takes one of three answers — “{a}”, “{b}” or "
              "“{c}”. Your typed answer changed nothing; it is asked again in {days} days."),
    "none": ("“{name}”: the robot found no grouping that gives more than one unit per line ({why}). Nothing was "
             "rebuilt; the business goes on as it is."),
    "none_note": "no grouping gives more than one unit per line: {why}",
    "none_refused": ("there is no rebuild by the grouping on its way for this business — `hcb instrument regroup none` "
                     "is only for a robot run of that change"),
    "lines_only": ("this business change rebuilds the tables by their grouping only: record the line items with `hcb "
                   "instrument lines set @research/line_items.json --why \"…\"` — the route, its terms and the exit "
                   "policy stay as they are"),
    "single_refused": ("single unit is not supported for this rebuild: choose a grouping that gives lines of several "
                       "units (the same product, a coarser product id, items of similar features or similar "
                       "descriptions) — or, when none does, report it: `hcb instrument regroup none --why \"…\"`"),
    "gate_record": ("the grouping this change works out — step 0: compare the candidates on the history, then `hcb "
                    "instrument lines set @research/line_items.json --why \"…\"` (or `hcb instrument regroup none "
                    "--why \"…\"` when no grouping gives more than one unit per line)"),
    "gate_checking": ("the app's check of the recorded grouping on the history (its preview runs now: rebuild with it "
                      "meanwhile, the exit check looks again)"),
    "gate_no_units": ("a grouping that gives lines of more than one unit — the recorded one does not ({why}): record "
                      "another, or `hcb instrument regroup none --why \"…\"`"),
    "gate_vectors": ("the stored vectors of the recorded grouping's texts — {n} have none yet: run `G.embed(items, "
                     "cfg, sales=…)` under `hcb ram run` (the app never pays for them); the app's check runs again "
                     "once the store has them"),
    "gate_store": ("the stored vectors of the recorded grouping — {why} (`G.embed` runs under `hcb ram run`); the "
                   "app's check runs again once the rule or the store changes"),
    "gate_member": "the member's yes to the recorded grouping (question #{tid}: {why})",
    "accept_title": "The grouping the robot found for “{name}” needs your yes",
    "accept_body": ("The robot recorded this grouping for the rebuild: {what}.\n\n{numbers}\n\n{why}\n\n“{yes}” — the "
                    "rebuild goes on with it. “{no}” — the rebuild is cancelled and nothing more is changed."),
    "accept_kept": "“{name}”: the rebuild goes on with the grouping the robot found.",
    "accept_moot": ("the grouping the robot found passes the app's check now: question #{tid} is withdrawn, it needs "
                    "no answer, and the rebuild goes on"),
    "accept_stopped": "“{name}”: the rebuild by the grouping is cancelled — nothing more is changed.",
    "accept_typed": ("“{name}”: the question about the grouping the robot found takes one of two answers — “{a}” or "
                     "“{b}”. Your typed answer changed nothing; it is asked again tomorrow."),
    "done": "the grouping is applied: the tables are built with rule {rule}",
    "tab_applied": "Applied: the tables are built with this grouping (rule {rule}).",
    "tab_recorded": ("Recorded only: written down as the business already was — the tables were built before line "
                     "items, so no view shows which items a line holds."),
    "tab_none": "Not recorded: the tables were built before line items.",
    "tab_button": "Work out the grouping again and rebuild",
    "tab_button_tip": ("A robot compares groupings on the real history, records one with lines of several units and "
                       "rebuilds the history, the current menu and the sales with it (a business change from First "
                       "menu)."),
    "tab_running": "A rebuild by the grouping is on its way (change #{seq}).",
    "tab_confirm_title": "Work out the grouping again and rebuild “{name}”?",
    "tab_toast": "Change #{seq} works out the grouping and rebuilds the tables — the Market tab shows it.",
    "tab_busy": "It starts when business change #{seq} has ended.",
    "started_backfill": "the app asked about rebuilding “{name}” by its grouping (the back-fill: {why})",
    "error": "the rebuild by the grouping: {what}",
}

ASSESS_KEEP_S = 900.0

_lock = threading.Lock()
_previews: dict[str, threading.Thread] = {}
_assessed: dict[str, tuple[float, dict]] = {}
_state: dict[str, Any] = {"tick": 0.0}



def enabled() -> bool:
    try:
        from . import line_items
        return bool(line_items.enabled())
    except Exception:
        return False


def _say(text: str, bid: str | None = None) -> None:
    try:
        events.emit("error", WORDS["error"].format(what=text)[:500], business_id=bid)
    except Exception:
        pass


def state(b: dict | None) -> dict:
    m = ((b or {}).get("meta") or {}).get(META)
    return dict(m) if isinstance(m, dict) else {}


def _mark(bid: str, **fields: Any) -> dict:
    """Merge `fields` into the business's META record (None removes a field) → the record."""
    with db._write_lock:
        cur = state(db.business(bid))
        for k, v in fields.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        db.merge_meta(bid, **{META: cur})
    return cur


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def switched_on() -> bool:
    return str(db.get_setting(SWITCH, "on") or "on").strip().lower() != "off"


def replaces_gap() -> bool:
    """instrument._gaps: for a business with no line-items record, this module's question replaces the as-built gap question (setting QUESTION, default on)."""
    try:
        return enabled() and str(db.get_setting(QUESTION, "on") or "on").strip().lower() != "off"
    except Exception:
        return False


def per_day() -> int:
    try:
        return max(0, min(PER_DAY_MAX, int(float(db.get_setting(PER_DAY, PER_DAY_DEFAULT)))))
    except (TypeError, ValueError):
        return PER_DAY_DEFAULT


def _gap_all() -> bool:
    try:
        from . import instrument
        return str(db.get_setting(instrument.LINES_GAP_ALL_SETTING, "") or "").strip().lower() in \
            ("1", "true", "on", "yes")
    except Exception:
        return False


def _mode(b: dict) -> str:
    try:
        from . import grouping_relax
        return grouping_relax._mode(b)
    except Exception:
        return "ask"


def _fits(bid: str) -> int:
    try:
        return int((db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND engine='p34' AND status IN "
                          "('done','failed')", (bid,)) or {}).get("n") or 0)
    except Exception:
        return 0



def assess(b: dict) -> dict:
    out: dict[str, Any] = {"eligible": False, "reason": "off", "single": False, "adequate": False, "fits": 0,
                           "menus": None, "labelled": None, "events": None, "shape": {}, "summary": "",
                           "menus_unsettled": None, "labelled_unsettled": None, "unsettled_until": ""}
    try:
        if not enabled() or not b:
            return out
        from . import grouping_relax, instrument, line_view
        if not b.get("started") or b.get("status") in ("archived", "paused"):
            return {**out, "reason": "not_running"}
        if instrument.line_items_required(b):
            return {**out, "reason": "setup"}
        if not instrument._lines_built(b):
            return {**out, "reason": "stage"}
        cur = instrument.current(b["id"])
        if not cur:
            return {**out, "reason": "no_instrument"}
        if line_view.trace(b)["format"] != "legacy":
            return {**out, "reason": "built"}
        li = cur.get("line_items") or None
        if li:
            from . import line_items
            out["summary"] = line_items.summary(li)
            if instrument._lines_author(cur) in instrument.OWNERS:
                return {**out, "reason": "member"}
        st = grouping_relax._state(b)
        n_fits = _fits(b["id"])
        out.update(single=bool(st.get("single")), adequate=bool(st.get("adequate")), fits=n_fits,
                   menus=st.get("menus"), labelled=st.get("labelled"), events=st.get("events"),
                   shape=st.get("shape") or {}, menus_unsettled=st.get("menus_unsettled"),
                   labelled_unsettled=st.get("labelled_unsettled"), unsettled_until=st.get("unsettled_until") or "")
        if st.get("menus_unsettled") or st.get("labelled_unsettled"):
            out["source"] = "kept" if _kept_count(b) else "measure"
        if not out["single"] and not _gap_all():
            return {**out, "reason": "not_single"}
        floor = int(grouping_relax._cal("intake_menus_min", 3))
        if not (out["adequate"] or (n_fits and int(out["menus"] or 0) >= floor)):
            return {**out, "reason": "evidence"}
        return {**out, "eligible": True, "reason": ""}
    except Exception as e:
        _say(f"the assessment failed: {type(e).__name__}: {e}", (b or {}).get("id"))
        return {**out, "reason": "error"}


def _kept_count(b: dict) -> bool:
    try:
        from . import risk
        sent = (risk.preview(b) or {}).get("sent") or {}
        v = sent.get("menus_with_outcomes") if isinstance(sent, dict) else None
        return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v
    except Exception:
        return False


def _change(bid: str) -> dict | None:
    try:
        from . import business_change
        return business_change.active(bid)
    except Exception:
        return None


def regrouping(c: dict | None) -> bool:
    """business_change / instrument: the instrument change `c` is a regroup (its META record names it)."""
    try:
        if not c or c.get("kind") != "instrument":
            return False
        return state(db.business(c["business_id"])).get("change_id") == c["id"]
    except Exception:
        return False


def active_change(b: dict | str) -> dict | None:
    """The business's regroup change while it waits or runs, else None."""
    bid = b if isinstance(b, str) else b["id"]
    c = _change(bid)
    return c if regrouping(c) else None


def _question_open(task_id: Any) -> bool:
    if not task_id:
        return False
    try:
        return bool(db.q1("SELECT 1 FROM tasks WHERE id=? AND status='open'", (task_id,)))
    except Exception:
        return False


def classify(b: dict, now: float | None = None) -> dict:
    """Where one business stands for the back-fill: {state: skip | wait | queue, key}."""
    now = time.time() if now is None else now
    try:
        st = state(b)
        status = st.get("status")
        if status in ("filed", "pending") and _change(b["id"]):
            return {"state": "wait", "key": "flight"}
        if status == "asked" and _question_open(st.get("task")):
            return {"state": "wait", "key": "asked"}
        if status == "asked":
            _mark(b["id"], status="later", next_at=float(st.get("at") or now) + REASK_S)
            return {"state": "wait", "key": "later"}
        if status in ("later", "self", "cancelled", "none", "done") and now < float(st.get("next_at") or 0):
            return {"state": "wait", "key": status}
        if _change(b["id"]):
            return {"state": "wait", "key": "change"}
        hit = _assessed.get(b["id"])
        if hit and now - hit[0] < ASSESS_KEEP_S:
            a = hit[1]
        else:
            a = assess(b)
            if len(_assessed) > 4096:
                _assessed.clear()
            _assessed[b["id"]] = (now, a)
        if not a["eligible"]:
            return {"state": "skip", "key": a["reason"]}
        from . import instrument
        d = instrument.discrepancy_of(b)
        if d and not instrument._lines_gap_d(d):
            return {"state": "wait", "key": "question"}
        return {"state": "queue", "key": "single" if a["single"] else "all", "assess": a}
    except Exception as e:
        _say(f"the back-fill could not place a business: {type(e).__name__}: {e}", (b or {}).get("id"))
        return {"state": "skip", "key": "error"}



def _supersede_gap(b: dict) -> None:
    """The open as-built question about the line items (instrument's gap question of kind line_items) is replaced by this one: closed as superseded, its task dismissed."""
    try:
        from . import instrument
        d = (db.business(b["id"]) or b).get("meta", {}).get("instrument_discrepancy")
        if isinstance(d, dict) and d.get("status") == "open" and instrument._lines_gap_d(d):
            db.merge_meta(b["id"], instrument_discrepancy={**d, "status": "superseded"})
            if d.get("task"):
                db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                     (db.now(), d["task"]))
    except Exception:
        pass


def _body(b: dict, a: dict) -> str:
    lines = [WORDS["q_single"] if a.get("single") else WORDS["q_any"]]
    if a.get("fits"):
        lines.append(WORDS["q_evidence_fit"].format(fits=f"{a['fits']} fit{'s' if a['fits'] != 1 else ''}"))
    elif a.get("adequate"):
        lines.append(_evidence_history(a))
    if a.get("summary"):
        lines.append(WORDS["q_recorded"].format(summary=a["summary"]))
    lines += [WORDS["q_what"], WORDS["q_cost"], WORDS["q_gets"],
              WORDS["q_options"].format(yes=OPT_YES, self=OPT_SELF, later=OPT_LATER, days=int(REASK_S // DAY_S))]
    return "\n\n".join(lines)


def _evidence_history(a: dict) -> str:
    menus, deals = int(a.get("menus") or 0), int(a.get("labelled") or 0)
    plain = WORDS["q_evidence_history"].format(menus=f"{menus:,}", deals=f"{deals:,}")
    try:
        mu, lu = int(a.get("menus_unsettled") or 0), int(a.get("labelled_unsettled") or 0)
        if not (mu > 0 or lu > 0):
            return plain
        from . import unsettled
        until = unsettled.out_until(str(a.get("unsettled_until") or ""), mu if mu > 0 else 2)
        shape = a.get("shape") if isinstance(a.get("shape"), dict) else {}
        every = int(shape.get("deals") or 0)
        key = "q_evidence_history_" + ("kept" if a.get("source") == "kept" else "settled") + \
            ("_menus" if every > 0 and deals >= every else "")
        return WORDS[key].format(menus=unsettled.count_words(menus, max(0, mu)),
                                 deals=unsettled.count_words(deals, max(0, lu)), until=until,
                                 stay="menu stays" if mu == 1 else "menus stay", menu_s="menu" if mu == 1 else "menus")
    except Exception:
        return plain


def ask(b: dict, a: dict | None = None) -> int | None:
    try:
        from . import instrument, orchestrator
        st = state(b)
        if st.get("status") == "asked" and _question_open(st.get("task")):
            return None
        a = a or assess(b)
        n = int(st.get("n") or 0) + 1
        _supersede_gap(b)
        tid = orchestrator.ask(b["id"], WORDS["q_title"].format(name=b["name"])[:200], _body(b, a),
                               [OPT_YES, OPT_SELF, OPT_LATER],
                               [{"label": "Instrument", "url": f"#/b/{b['id']}/instrument"}],
                               category=instrument.CATEGORY, ref=f"{REF}{n}")
        _mark(b["id"], status="asked", n=n, task=tid, at=time.time(), next_at=None)
        events.emit("supervisor", WORDS["q_notice"].format(name=b["name"], tid=tid), business_id=b["id"])
        events.state(b["id"], "instrument")
        return tid
    except Exception as e:
        _say(f"the question could not be asked: {type(e).__name__}: {e}", (b or {}).get("id"))
        return None


def _key(s: Any) -> str:
    return " ".join(str(s or "").replace("’", "'").split()).strip().rstrip(".").casefold()


def on_answer(task: dict, answer: str) -> bool:
    """instrument._answer_hook: the member's answer to the question (ref regroup:<n>) or to the yes the app's gates ask for (ref regroup-accept:<n>)."""
    ref = str(task.get("ref") or "")
    if not (ref.startswith(REF) or ref.startswith(ACCEPT_REF)) or not task.get("business_id"):
        return False
    try:
        b = db.business(task["business_id"])
        if not b:
            return True
        who = task.get("answered_by") or caller.MEMBER
        if not caller.is_member(who):
            events.emit("supervisor", f"the question about the grouping is the member's — {who}'s answer is not "
                        "acted on", business_id=b["id"])
            return True
        said = _key(answer)
        now = time.time()
        if ref.startswith(ACCEPT_REF):
            return _accept_answer(b, task, said)
        if said in (_key(OPT_YES), _key("Let a robot work out the grouping and rebuild")):
            got = start(b, by=who, source="member")
            if got["status"] == "invalid":
                db.notify(b["id"], "warn", WORDS["error"].format(what="; ".join(got.get("errors") or ["?"])))
            return True
        if said == _key(OPT_SELF):
            _mark(b["id"], status="self", next_at=now + REASK_S, answered_at=now)
            db.notify(b["id"], "info", WORDS["self_note"].format(name=b["name"]))
            return True
        days = int(REASK_S // DAY_S)
        if said == _key(OPT_LATER):
            _mark(b["id"], status="later", next_at=now + REASK_S, answered_at=now)
            db.notify(b["id"], "info", WORDS["later_note"].format(name=b["name"], days=days))
            return True
        _mark(b["id"], status="later", next_at=now + REASK_S, answered_at=now)
        db.notify(b["id"], "info", WORDS["typed"].format(name=b["name"], a=OPT_YES, b=OPT_SELF, c=OPT_LATER,
                                                         days=days))
        return True
    except Exception as e:
        _say(f"the answer could not be applied: {type(e).__name__}: {e}", task.get("business_id"))
        return True



def start(b: dict, *, by: str, source: str) -> dict:
    """File the regroup — the business change `instrument` from Assemble, noted in META — and start it when it can."""
    out: dict[str, Any] = {"status": "invalid", "change_id": None, "seq": None, "errors": []}
    try:
        from . import business_change, instrument, line_view
        bid = b["id"]
        b = db.business(bid) or b
        cur = instrument.current(bid)
        if not cur:
            return {**out, "errors": ["no instrument is recorded for this business"]}
        if source != "tab" and line_view.trace(b)["format"] != "legacy":
            _mark(bid, status="done", next_at=time.time() + REASK_S)
            return {**out, "status": "built"}
        act = business_change.active(bid)
        if act:
            if regrouping(act):
                return {**out, "status": "filed", "change_id": act["id"], "seq": act["seq"]}
            _mark(bid, status="pending", by=by, source=source, at=time.time())
            db.notify(bid, "info", WORDS["busy"].format(name=b["name"], seq=act["seq"]))
            return {**out, "status": "busy", "change_id": act["id"], "seq": act["seq"]}
        who = WORDS[{"app": "who_app", "tab": "who_tab"}.get(source, "who_member")]
        body = {"summary": WORDS["summary"].format(who=who)[:business_change.SUMMARY_MAX], "kind": "instrument"}
        try:
            c = business_change.request(b, body, by, internal=True, entry="assemble", start=False)
        except business_change.Busy as e:
            _mark(bid, status="pending", by=by, source=source, at=time.time())
            return {**out, "status": "busy", "change_id": e.change.get("id"), "seq": e.change.get("seq")}
        except business_change.Invalid as e:
            return {**out, "errors": list(e.errors)}
        _mark(bid, status="filed", change_id=c["id"], at=time.time(), by=by, source=source, recorded=None,
              preview=None, accepted_rule=None, accept_task=None, next_at=None)
        instrument._note_change(bid, c, cur["route"], cur["route"], terms=True)
        business_change.try_start(business_change.get(c["id"]))
        st = state(db.business(bid))
        if st.get("task") and _question_open(st["task"]):
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                 (db.now(), st["task"]))
        _supersede_gap(b)
        c = business_change.get(c["id"]) or c
        db.notify(bid, "info", WORDS["auto_filed" if source == "app" else "filed"].format(name=b["name"],
                                                                                         seq=c["seq"]))
        events.state(bid, "instrument")
        return {**out, "status": "filed", "change_id": c["id"], "seq": c["seq"]}
    except Exception as e:
        _say(f"the rebuild could not be filed: {type(e).__name__}: {e}", (b or {}).get("id"))
        return {**out, "errors": [f"{type(e).__name__}: {e}"[:300]]}


def record_refusal(b: dict, raw: Any) -> str:
    try:
        import json as _json
        li = _json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        method = str(((li or {}).get("grouping") or {}).get("method") or "") if isinstance(li, dict) else ""
        return WORDS["single_refused"] if method == "single_unit" else ""
    except Exception:
        return ""


def on_recorded(b: dict, rec: dict | None) -> None:
    """instrument.robot_set: the regroup's robot recorded (or confirmed) the rule — kept with its time, and the app's preview of it starts in a thread of its own."""
    try:
        from . import line_items
        li = (rec or {}).get("line_items") or None
        if not li:
            return
        fp = line_items.fingerprint(li)
        _mark(b["id"], recorded={"rule": fp, "at": time.time(), "version": (rec or {}).get("id")})
        _start_preview(b["id"], li, fp)
    except Exception as e:
        _say(f"the recorded grouping could not be followed up: {type(e).__name__}: {e}", (b or {}).get("id"))


def _start_preview(bid: str, li: dict, fp: str) -> None:
    """The app's preview in a thread of its own — nothing while one runs, nor while the business is switched off (the memory broker starts nothing for it: the gate asks again)."""
    from . import ram
    if ram._held_off(bid):
        return
    with db._write_lock, _lock:
        t = _previews.get(bid)
        if t is not None and t.is_alive():
            return
        old = (state(db.business(bid) or {}) or {}).get("preview") or {}
        old = old if old.get("rule") == fp else {}
        tries = int(old.get("tries") or 0) + 1 if old.get("again") else 1
        recount = {"recount": True, "why": old.get("why") or []} if old.get("recount") or _old_measure(old) else {}
        _mark(bid, preview={"rule": fp, "pending": True, "at": time.time(), "tries": tries, "v": PREVIEW_V, **recount})
        t = threading.Thread(target=_preview, args=(bid, li, fp, tries, recount), name=f"regroup-preview-{bid}",
                             daemon=True)
        _previews[bid] = t
        t.start()


def _old_measure(pv: dict) -> bool:
    from . import line_items
    share = _num((pv.get("numbers") or {}).get("saturated_share"))
    return bool(pv.get("counted") and pv.get("offer", True) and not pv.get("ok") and int(pv.get("v") or 1) < PREVIEW_V
                and share is not None and share > float(line_items.cal("saturated_max")))


def _preview(bid: str, li: dict, fp: str, tries: int = 1, recount: dict | None = None) -> None:
    try:
        from . import grouping_relax
        b = db.business(bid)
        if not b:
            return
        store = grouping_relax.store_sig(b, li)
        pv = grouping_relax.preview(b, li) or {}
        keep = {k: pv.get(k) for k in ("lines_per_menu_median", "deals_2q", "single_share", "saturated_share",
                                       "cost_spread_p90", "distinct_sale_events")}
        mark = {"rule": fp, "ok": bool(pv.get("ok")), "offer": bool(pv.get("offer", True)),
                "counted": bool(pv.get("counted")), "why": list(pv.get("why") or [])[:6],
                "numbers": keep, "words": grouping_relax.report_words(pv) if pv else "", "at": time.time(),
                "v": PREVIEW_V}
        if pv.get("vectors_missing"):
            mark.update(vectors_missing=int(pv["vectors_missing"]), store=store)
        elif pv.get("store_problem"):
            mark.update(store_problem=str(pv["store_problem"])[:600], store=store)
        elif pv.get("again") or (recount and not mark["counted"]):
            from . import ram
            tries -= bool(pv.get("again") and ram._held_off(bid))
            if tries < PREVIEW_TRIES:
                mark.update(again=True, tries=tries, **(recount or {}))
        st = _mark(bid, preview=mark)
        try:
            if mark["ok"]:
                _withdraw_accept(bid)
            elif recount and mark["counted"] and st.get("accept_rule") == fp:
                db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=? AND status='open'",
                     (_accept_body(mark, fp, li), db.now(), st.get("accept_task")))
        except Exception as e:
            _say(f"the question about the grouping could not follow its new count: {type(e).__name__}: {e}", bid)
    except Exception as e:
        _mark(bid, preview={"rule": fp, "ok": False, "offer": True, "counted": False, "at": time.time(),
                            "why": [f"the preview failed: {type(e).__name__}"], "v": PREVIEW_V})
    finally:
        try:
            events.state(bid, "changes")
        except Exception:
            pass


def gate_missing(b: dict, c: dict) -> list[str]:
    try:
        if not regrouping(c) or b.get("stage") != "assemble":
            return []
        from . import instrument, line_items
        st = state(b)
        li = (instrument.current(b["id"]) or {}).get("line_items") or None
        fp = line_items.fingerprint(li) if li else ""
        rec = st.get("recorded") if isinstance(st.get("recorded"), dict) else {}
        if not fp or rec.get("rule") != fp or float(rec.get("at") or 0) < float(c.get("started_at") or 0):
            return [WORDS["gate_record"]]
        pv = st.get("preview") if isinstance(st.get("preview"), dict) else {}
        recount = pv.get("rule") == fp and bool(pv.get("recount") or _old_measure(pv))
        if recount and st.get("accepted_rule") == fp:
            return []
        if recount or pv.get("rule") != fp or pv.get("pending") or pv.get("again"):
            if not (recount and pv.get("again") and time.time() - float(pv.get("at") or 0) < TICK_S):
                _start_preview(b["id"], li, fp)
            if recount and st.get("accept_rule") == fp and st.get("accept_task"):
                return [_gate_member(st["accept_task"], pv)]
            return [WORDS["gate_checking"]]
        if pv.get("vectors_missing"):
            from . import grouping_relax
            if grouping_relax.store_sig(b, li) != str(pv.get("store") or ""):
                _start_preview(b["id"], li, fp)
                return [WORDS["gate_checking"]]
            return [WORDS["gate_vectors"].format(n=f"{int(pv['vectors_missing']):,}")]
        if pv.get("store_problem"):
            from . import grouping_relax
            if grouping_relax.store_sig(b, li) != str(pv.get("store") or ""):
                _start_preview(b["id"], li, fp)
                return [WORDS["gate_checking"]]
            return [WORDS["gate_store"].format(why=str(pv["store_problem"])[:600])]
        if not pv.get("offer", True):
            return [WORDS["gate_no_units"].format(why="; ".join(pv.get("why") or []) or "no line of two units")]
        if not pv.get("ok") and st.get("accepted_rule") != fp:
            return [_gate_member(_ask_accept(b, pv, fp, li), pv)]
        if _passes(st, st.get("accept_rule")):
            _withdraw_accept(b["id"])
        return []
    except Exception as e:
        _say(f"the gate could not be read: {type(e).__name__}: {e}", (b or {}).get("id"))
        return []


def _gate_member(tid: Any, pv: dict) -> str:
    return WORDS["gate_member"].format(tid=tid or "?", why="; ".join(pv.get("why") or [])[:400])


def _accept_body(pv: dict, fp: str, li: dict) -> str:
    from . import line_items
    return WORDS["accept_body"].format(what=line_items.summary(li) or fp, numbers=pv.get("words") or "",
                                       why="\n\n".join(pv.get("why") or []), yes=ACCEPT_YES, no=ACCEPT_NO)


def _ask_accept(b: dict, pv: dict, fp: str, li: dict) -> int | None:
    """The member's yes to the rule the app's gates refuse — once per rule (ref regroup-accept:<n>)."""
    st = state(b)
    if st.get("accept_rule") == fp and (_question_open(st.get("accept_task")) or
                                        time.time() - float(st.get("accept_at") or 0) < DAY_S):
        return st.get("accept_task")
    try:
        from . import instrument, orchestrator
        n = int(st.get("accept_n") or 0) + 1
        tid = orchestrator.ask(b["id"], WORDS["accept_title"].format(name=b["name"])[:200], _accept_body(pv, fp, li),
                               [ACCEPT_YES, ACCEPT_NO], [{"label": "Instrument", "url": f"#/b/{b['id']}/instrument"}],
                               category=instrument.CATEGORY, ref=f"{ACCEPT_REF}{n}")
        _mark(b["id"], accept_n=n, accept_task=tid, accept_rule=fp, accept_at=time.time())
        return tid
    except Exception as e:
        _say(f"the member's yes could not be asked: {type(e).__name__}: {e}", b.get("id"))
        return None


WAIT_ACCEPT = "Waiting for your decision on the recorded grouping in question #{tid}."


def _passes(st: dict, rule: Any) -> bool:
    """The app's count of `rule` passes: the rebuild needs nobody's yes to it."""
    pv = st.get("preview") if isinstance(st.get("preview"), dict) else {}
    return bool(rule and pv.get("rule") == rule and pv.get("ok") and not pv.get("pending"))


def _withdraw_accept(bid: str) -> None:
    from . import codex_runner, orchestrator
    with db._write_lock:
        b = db.business(bid) or {}
        st = state(b)
        tid, rule = st.get("accept_task"), st.get("accept_rule")
        if not _passes(st, rule) or rule != (st.get("recorded") or {}).get("rule") or not _question_open(tid) or \
                (active_change(bid) or {}).get("status") != "running":
            return
        parked = b.get("status") == "needs_user" and (orchestrator.waited_question(bid) or {}).get("id") == tid
        if not codex_runner.claim("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                                  (db.now(), tid)):
            return
        if parked:
            orchestrator.set_status(bid, "needs_user", WAIT_ACCEPT.format(tid=tid))
        events.emit("supervisor", WORDS["accept_moot"].format(tid=tid), business_id=bid)
    events.state(bid, "tasks")


def wait_for_acceptance(b: dict, missing: str) -> bool:
    from . import orchestrator
    if not missing or WORDS["gate_member"].split("{tid}")[0] not in missing:
        return False
    bid = b["id"]
    with db._write_lock:
        cur = db.business(bid)
        st = state(cur)
        tid = st.get("accept_task")
        change = active_change(bid)
        if not (tid and f"question #{tid}:" in missing and change and change["status"] == "running"
                and cur["status"] == "running" and cur["stage"] == "assemble"
                and st.get("accept_rule") == (st.get("recorded") or {}).get("rule")):
            return False
        orchestrator.set_status(bid, "needs_user", WAIT_ACCEPT.format(tid=tid))
        return True


def resume_accepted(b: dict) -> bool:
    """The supervisor tick also recovers a decision recorded before a restart or while a second question was still open."""
    from . import flags, menus, orchestrator
    bid = b["id"]
    if not state(b).get("accept_task"):
        return False
    with db._write_lock:
        cur = db.business(bid)
        st = state(cur)
        tid, rule = st.get("accept_task"), st.get("accept_rule")
        if not (tid and rule and cur["status"] == "needs_user" and cur["stage"] == "assemble"
                and cur["started"] and flags.run_on(cur) and not orchestrator.main_active(bid)
                and not orchestrator.deciding(bid)):
            return False
        reason = orchestrator.status_reason_full(cur) or cur["status_reason"] or ""
        if reason != WAIT_ACCEPT.format(tid=tid) and not (
                "grouping" in reason.lower() and re.search(rf"\bopen question #{tid}\b", reason, re.I)):
            return False
        change = active_change(bid)
        if not (change and change["status"] == "running" and rule == (st.get("recorded") or {}).get("rule")
                and rule == (st.get("preview") or {}).get("rule")):
            return False
        passes = _passes(st, rule)
        if passes:
            _withdraw_accept(bid)
        elif st.get("accepted_rule") != rule:
            if time.time() - float(st.get("accept_at") or 0) >= DAY_S and not _question_open(tid):
                missing = gate_missing(cur, change)
                new = state(db.business(bid)).get("accept_task")
                if missing and new and new != tid:
                    orchestrator.set_status(bid, "needs_user", WAIT_ACCEPT.format(tid=new))
            return False
        task = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND status='answered' AND "
                     "list='question' AND category='instrument' AND ref=?", (tid, bid, f"{ACCEPT_REF}{st.get('accept_n')}"))
        said = _key(task["answer"]) if task and caller.is_member(task.get("answered_by")) else ""
        if said == _key(ACCEPT_NO) or (said != _key(ACCEPT_YES) and not passes):
            return False
        if orchestrator.waited_question(bid) or gate_missing(cur, change):
            return False
        menu = menus.current(bid)
        if menu and menu["status"] not in ("assembling", "ready"):
            return False
        orchestrator.set_status(bid, "running")
    cur = db.business(bid)
    why, who = ("Grouping approved", "The member approved the grouping") if said == _key(ACCEPT_YES) else \
        ("Grouping passes the check", "The grouping passes the app's check now")
    if menu and not menus.expired_for_fit(menu) and orchestrator.exit_check(cur)[0]:
        orchestrator.advance(cur, why)
    else:
        menus.on_stage(cur, "assemble", why)
        orchestrator.continue_business(bid, who=who)
    return True


def _accept_answer(b: dict, task: dict, said: str) -> bool:
    st = state(b)
    if st.get("accept_task") != task.get("id"):
        return True
    if said == _key(ACCEPT_YES):
        _mark(b["id"], accepted_rule=st.get("accept_rule"))
        db.notify(b["id"], "info", WORDS["accept_kept"].format(name=b["name"]))
        return True
    if said == _key(ACCEPT_NO):
        _cancel(active_change(b), caller.MEMBER)
        _mark(b["id"], status="cancelled", next_at=time.time() + REASK_S)
        db.notify(b["id"], "info", WORDS["accept_stopped"].format(name=b["name"]))
        return True
    db.notify(b["id"], "info", WORDS["accept_typed"].format(name=b["name"], a=ACCEPT_YES, b=ACCEPT_NO))
    return True


def _cancel(c: dict | None, who: str) -> None:
    """Cancel the regroup change as the member's cancel does (business_change.cancel: the instrument is put back as the market is built for it — the rule this change recorded goes with it)."""
    if not c:
        return
    try:
        from . import business_change
        business_change.cancel(c, who)
    except LookupError:
        pass
    except Exception as e:
        _say(f"the change could not be cancelled: {type(e).__name__}: {e}", c.get("business_id"))


def none_found(b: dict, why: str, run_id: str | None) -> dict:
    c = active_change(b)
    if not c or c.get("status") != "running":
        raise ValueError(WORDS["none_refused"])
    if run_id:
        r = db.q1("SELECT business_id, kind FROM runs WHERE id=?", (run_id,)) or {}
        if r.get("business_id") != b["id"] or r.get("kind") != "main":
            raise ValueError(WORDS["none_refused"])
    why = " ".join(str(why or "").split())[:600]
    if len(why) < 10:
        raise ValueError("--why: what you compared and why no grouping gives more than one unit per line "
                         "(10–600 characters)")
    _cancel(c, f"the robot ({WORDS['none_note'].format(why=why)})")
    _mark(b["id"], status="none", why=why, next_at=time.time() + NONE_REASK_S)
    db.notify(b["id"], "info", WORDS["none"].format(name=b["name"], why=why))
    return {"status": "ended", "change": c["seq"], "note": WORDS["none_note"].format(why=why)}


def _apply_recorded(bid: str, st: dict) -> None:
    try:
        from . import instrument, line_items
        rec = st.get("recorded") if isinstance(st.get("recorded"), dict) else {}
        cur = instrument.current(bid)
        if not rec or not cur or cur.get("line_applied"):
            return
        if line_items.fingerprint(cur.get("line_items") or None) == rec.get("rule"):
            db.x("UPDATE instrument_versions SET line_applied=1 WHERE id=?", (cur["id"],))
    except Exception as e:
        _say(f"the applied rule could not be marked: {type(e).__name__}: {e}", bid)


def on_change_status(c: dict) -> None:
    try:
        if not regrouping(c) or c.get("status") not in ("done", "cancelled"):
            return
        st = state(db.business(c["business_id"]))
        now = time.time()
        if c["status"] == "done":
            _apply_recorded(c["business_id"], st)
            _mark(c["business_id"], status="done", done_at=now, next_at=now + REASK_S)
        elif st.get("status") != "none":
            _mark(c["business_id"], status="cancelled", next_at=now + REASK_S)
    except Exception as e:
        _say(f"the end of the change could not be followed up: {type(e).__name__}: {e}", (c or {}).get("business_id"))



def _ledger() -> list[float]:
    got = db.get_setting(STATE, {}) or {}
    return [float(x) for x in (got.get("starts") or []) if _num(x) is not None] if isinstance(got, dict) else []


def _ledger_add(now: float) -> None:
    keep = [x for x in _ledger() if now - x < DAY_S] + [now]
    db.set_setting(STATE, {"starts": keep[-50:]})


def started_24h(now: float | None = None) -> int:
    now = time.time() if now is None else now
    return sum(1 for x in _ledger() if now - x < DAY_S)


def _rank(b: dict) -> tuple:
    try:
        traded = bool(db.q1("SELECT 1 FROM trades WHERE business_id=? AND committed_at IS NOT NULL LIMIT 1",
                            (b["id"],)))
    except Exception:
        traded = False
    return (traded, -STAGE_ORDER.get(str(b.get("stage") or ""), 0), -min(_fits(b["id"]), 1),
            float(b.get("created_at") or 0))


def _robots_free(b: dict) -> bool:
    """An auto start only inside the robot budget, with a free regular robot slot (as risk_backfill holds its own — the trade's own slot is never this work's: orchestrator.SlotUse)."""
    try:
        from . import codex_runner, ops, orchestrator, pacing, safety
        if not safety.setting("robots_enabled") or (db.get_setting("budget_state", {}) or {}).get("paused") \
                or pacing.paced_now(time.time()) or not ops.work_allowed():
            return False
        if orchestrator.SlotUse(codex_runner.running()).regular_free() <= 0:
            return False
        return bool(safety.allow("run", b)[0])
    except Exception:
        return False


def _retry_pending(now: float) -> None:
    """The member's yes (or the tab's) kept while another change ran: filed once that change ended — never paced."""
    for b in db.businesses():
        st = state(b)
        if st.get("status") == "pending" and not _change(b["id"]):
            start(b, by=str(st.get("by") or caller.MEMBER), source=str(st.get("source") or "member"))


def _recount_old() -> None:
    """The rules refused by an older measure (_old_measure) are counted again now, not first when their run ends: the member is not to answer a question nobody needs."""
    for b in db.businesses():
        st = state(b)
        pv = st.get("preview") if isinstance(st.get("preview"), dict) else {}
        if st.get("status") != "filed" or st.get("accepted_rule") == pv.get("rule"):
            continue
        if _passes(st, st.get("accept_rule")):
            _withdraw_accept(b["id"])
        elif pv.get("recount") or _old_measure(pv):
            c = active_change(b)
            if c:
                gate_missing(b, c)


def tick(now: float | None = None, *, force: bool = False) -> str | None:
    try:
        now = time.time() if now is None else now
        if not force and now - float(_state["tick"]) < TICK_S:
            return None
        _state["tick"] = now
        if not enabled():
            return None
        _retry_pending(now)
        _recount_old()
        if not switched_on():
            return None
        from . import schedule
        if not force and now - float(getattr(schedule, "STARTED_AT", 0) or 0) < START_GRACE_S:
            return None
        if started_24h(now) >= per_day():
            return None
        queue = []
        for b in db.businesses():
            got = classify(b, now)
            if got["state"] == "queue":
                queue.append((b, got))
        queue.sort(key=lambda x: _rank(x[0]))
        for b, got in queue:
            a = assess(b)
            if not a["eligible"]:
                continue
            if _mode(b) == "auto":
                if not _robots_free(b):
                    continue
                res = start(b, by=BY_APP, source="app")
                if res["status"] != "filed":
                    continue
            else:
                if ask(b, a) is None:
                    continue
            _ledger_add(now)
            events.emit("supervisor", WORDS["started_backfill"].format(
                name=b.get("name") or b["id"], why=got["key"]), business_id=b["id"])
            return b["id"]
        return None
    except Exception as e:
        _say(f"the back-fill's tick failed: {type(e).__name__}: {e}")
        return None



def tab_view(b: dict) -> dict | None:
    try:
        if not enabled() or not b:
            return None
        from . import instrument, line_view
        if not instrument._lines_built(b) or instrument.line_items_required(b):
            return None
        tr = line_view.trace(b)
        cur = instrument.current(b["id"]) or {}
        if tr["format"] != "legacy":
            out = {"state": "applied", "label": WORDS["tab_applied"].format(rule=tr["rule_id"])}
        elif cur.get("line_items"):
            out = {"state": "recorded", "label": WORDS["tab_recorded"]}
        else:
            out = {"state": "none", "label": WORDS["tab_none"]}
        c = _change(b["id"])
        if c and regrouping(c):
            out["running"] = WORDS["tab_running"].format(seq=c["seq"])
            out["button"] = None
        elif cur and not c:
            out["button"] = {"label": WORDS["tab_button"], "tip": WORDS["tab_button_tip"],
                             "confirm_title": WORDS["tab_confirm_title"].format(name=b.get("name") or ""),
                             "confirm": WORDS["tab_button_tip"] + " " + WORDS["q_cost"]}
        else:
            out["button"] = None
        return out
    except Exception:
        return None


@router.post("/api/businesses/{bid}/instrument/regroup")
def post_regroup(bid: str, body: Any = Body(default=None), request: Request = None):
    from . import archive
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    archive.refuse_if_archived(b)
    if not enabled():
        raise HTTPException(409, {"code": "off", "detail": "line items are switched off on this install"})
    got = start(b, by=caller.label(request), source="tab")
    if got["status"] == "invalid":
        raise HTTPException(422, {"errors": got["errors"]})
    toast = (WORDS["tab_toast"] if got["status"] == "filed" else WORDS["tab_busy"]).format(seq=got.get("seq") or "?")
    return {"ok": True, **got, "toast": toast, "line": tab_view(db.business(bid) or b)}
