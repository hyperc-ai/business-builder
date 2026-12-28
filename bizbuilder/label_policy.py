from __future__ import annotations

import json
import textwrap
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34, unsettled

router = APIRouter()

TITLE = "Outcomes sent to P34"
SHORT = {"all": "all outcomes", "observed": "observed, calculated and ours only"}
PARAMS_WORDS = {"all": "outcomes: all", "observed": "outcomes: observed only"}
OPTION_LABELS = {"all": "All outcomes (default)", "observed": "Observed, calculated and ours only"}
TEXT = ("P34 learns from every history row that carries an outcome (profit) and replays its economics from the sales "
        "tape. Speculated outcomes are the robot's inferences — similar items' sales, a unique listing that vanished "
        "(inferred demand at its last posted price), unsold by the horizon (written off), reconstructions. Choose whether they "
        "reach P34 too. Nothing on "
        "disk changes: the app leaves them blank in the request, and the deals stay, without an outcome.")
WHY = "What this choice does"
CHANGE = "Change the outcomes P34 is sent"
SELECT_TIP = ("Which outcomes P34 is sent with each /validate and fit. “Observed, calculated and ours only” leaves the "
              "speculated outcomes and the ones the robot has not classified yet (no label_source) blank in the "
              "request, and leaves the speculated sales rows out.")
ACTION = {"label": "Use for the next fits",
          "tip": "Send P34 these outcomes from the next /validate and fit on (a fit already running keeps what it was "
                 "sent). The robot is told; it keeps labelling as before."}
WAIT = "Counted once the history is profiled (in the background, within 30 minutes of a change to data/menus)."
NEVER_YOURSELF = ("Never change it yourself — not through the app's HTTP API either: it is the member's, and their "
                  "agents' on their behalf.")
METHODS_SAID = 20
BLANK_WORDS = {
    "title": "Methods whose outcomes P34 is not sent",
    "text": ("Leave one labelling method's outcomes blank in what P34 is sent — for example a method the outcome audit "
             "measured badly. The rows it labels (label_method) stay in the history as deals without an outcome, "
             "and the reconstructed (speculated) sales rows it names (sale_method) are left out of the request — "
             "its recorded sales stay on the tape, the whole record; a method named only on the sales tape drops "
             "only its reconstructed sales rows. Nothing on disk changes, and the robot keeps labelling as before."),
    "none": "Every method's outcomes are sent",
    "some": "Left blank: {methods}",
    "params": "blank: {methods}",
    "method_sub": "{rows} ({cls})",
    "method_sales": ", {sales} on the sales tape",
    "method_sales_only": "{sales} on the sales tape only — no outcome is labelled by it",
    "method_gone": "not in the newest labels report",
    "unknown": ("blank: not a method of this business — neither in its newest labels report nor on its sales tape "
                "(counted by the app's profile): {ids}. Its methods: {known}"),
    "agent_also": "They also changed the methods whose outcomes P34 is not sent: {now} (was {was}).",
    "action": {"label": "Apply to the next fits",
               "tip": ("Leave the checked methods' outcomes blank from the next /validate and fit on (a fit already "
                       "running keeps what it was sent). The robot is told; it keeps labelling as before.")},
    "said_same": "Unchanged — {what}.",
    "said_set": ("From the next fit on, P34 is sent no outcome labelled by {methods}: those rows are left blank in the "
                 "request and their reconstructed sales rows left out (their recorded sales stay on the tape)."),
    "said_none": "From the next fit on, P34 is sent every method's outcomes.",
    "event": "methods left blank: {now} (was {was}) — set by {who}; from the next fit on",
    "agent": ("{Who} changed the methods whose outcomes P34 is not sent in “{name}”: {now} (was {was}). From the next "
              "fit on."),
    "nothing": "none",
    "sent": " — {methods} left blank: {n} outcome{s} left out",
    "sent_sales": " and {n} of their reconstructed sales row{s} dropped",
    "sent_short": "; {n} of {methods} left blank",
    "robot_rule": ("the app leaves the outcomes of {methods} blank in the request and drops the reconstructed "
                   "(speculated) sales rows whose sale_method is one of them — never a recorded sale; keep "
                   "labelling them as documented; never change it yourself (not through the app's HTTP API either)"),
    "agents": ("- Methods left blank (the member's setting, Data tab): the app sends P34 no outcome labelled by "
               "{methods} — those rows are blank in the request and the reconstructed (speculated) sales rows whose "
               "sale_method is one of them dropped (recorded sales stay on the tape). Keep labelling them as documented "
               "(skills/data-build.md): never relabel them under another method id, nor another method's deals under "
               "them, never drop rows for it."),
    "validate": ("The member left the outcomes of {methods} blank in what P34 is sent{also}: all {n} outcomes were "
                 "left out of this request, so P34 was sent no labelled row. It is the member's setting (Data tab), never a "
                 "reason to relabel: tell them with `hcb ask`."),
    "validate_also": " and their outcome policy sends observed, calculated and ours only",
    "moved_head": "{method}, whose outcomes you left blank, labels {now} of its {unit} now ({then} when you chose)",
    "moved_unit": {"rows": {"one": "outcome row", "many": "outcome rows"}, "deals": {"one": "deal", "many": "deals"}},
    "moved_out": "the robot relabelled {n} of them under {ids}",
    "moved_in": "the robot relabelled {n} of {ids} under it",
    "moved_dropped": {"one": "1 of them lost its outcome", "many": "{n} of them lost their outcomes"},
    "moved_absent": "it labels nothing now",
    "moved_swapped": {"one": ("in 1 menu it labels as many rows as when you chose but other ones — rows swapped with "
                              "{ids}; how many, the app cannot count"),
                      "many": ("in {n} menus it labels as many rows as when you chose but other ones — rows swapped "
                               "with {ids}; how many, the app cannot count")},
    "moved_sent": {"one": ("1 {one} you left blank is sent to P34 from the next fit on (a method you do not leave "
                           "blank labels it now — the app never changes your list on its own)"),
                   "many": ("{n} {many} you left blank are sent to P34 from the next fit on (methods you do not leave "
                            "blank label them now — the app never changes your list on its own)"),
                   "none": "no outcome you left blank is sent"},
    "moved_blanked": {"one": ("1 {one} you chose to send is left blank from the next fit on (it is labelled by a "
                              "method you left blank now)"),
                      "many": ("{n} {many} you chose to send are left blank from the next fit on (they are labelled "
                               "by a method you left blank now)"),
                      "none": "every outcome you chose to send still is"},
    "moved_swap_sent": ("some outcomes you left blank may be sent and some you chose to send left blank (the rows "
                        "swapped)"),
    "moved_sales_head": ("the reconstructed sales rows naming {method} (sale_method), which you left out, number {now} "
                         "now ({then} when you chose)"),
    "moved_sales_out": "the robot renamed {n} of them to {ids}",
    "moved_sales_in": {"one": "the robot renamed 1 sales row of {ids} to it",
                       "many": "the robot renamed {n} sales rows of {ids} to it"},
    "moved_sales_swapped": {"one": ("in 1 menu as many sales rows name it as when you chose but other ones — swapped "
                                    "with {ids}; how many, the app cannot count"),
                            "many": ("in {n} menus as many sales rows name it as when you chose but other ones — "
                                     "swapped with {ids}; how many, the app cannot count")},
    "moved_sales_sent": {"one": "1 sales row you left out is sent to P34 from the next fit on",
                         "many": "{n} sales rows you left out are sent to P34 from the next fit on"},
    "moved_sales_blanked": {"one": "1 sales row you chose to send is left out from the next fit on",
                            "many": "{n} sales rows you chose to send are left out from the next fit on"},
    "moved_back": ("the robot's labels of the methods you left blank read again as when you chose — no outcome you "
                   "left blank is sent, and every outcome you chose to send still is"),
    "moved_limit": ("leaving outcomes blank goes by method id, so a robot's relabel changes what P34 is sent until you "
                    "choose again — the app tells you at once and never holds a fit"),
    "moved_class": ("{method}, whose outcomes you left blank, labels {now} of its {unit} now ({then} when you chose): "
                    "the robot dropped label_method, so no method id labels them (the audit counts them by class: "
                    "{ids})"),
    "moved_class_sent": ("without label_method no method can be left blank; the outcome policy (Data tab) can leave "
                         "out outcome classes, or the robot can rework the labels"),
    "moved_none_id": "a blank label_method",
    "moved_sales_none_id": "a blank sale_method",
    "moved_none_sent": ("an outcome row with a blank label_method cannot be left blank by method — the robot can "
                        "restore its label_method, or the outcome policy (Data tab) can leave out outcome classes"),
    "moved_sales_none_sent": ("a sales row with a blank sale_method cannot be left out by method — the robot can "
                              "restore its sale_method"),
    "moved_notice": "“{name}”: {moved}. {ask}",
    "moved_ask": "Choose again (question #{tid}).",
    "moved_ask_held": "You are asked again once the pause ends (your answer to question #{tid} is applied first).",
    "moved_ask_tab": "Choose on the Data tab (“{title}”).",
    "moved_unseen": ("menus came and aged out of those the audit counts one by one since its last pass, so in the "
                     "oldest menus a relabel reads as lost outcomes and is not counted in what P34 is sent"),
    "event_moved": "a relabel touched a method left blank: {moved}",
    "event_quiet": ("a relabel touched a method left blank: at most {n} of the {base} outcomes P34 is sent changed "
                    "sides — too few to ask you again; your choice stands. {moved}. Change it on the Data tab, “Data "
                    "used for the fit”."),
    "event_again": ("a relabel touched a method left blank as already told on {date} — not told again (the question "
                    "asked then stands)"),
    "moved_maybe_out": ("{n} more of them are gone from menus where {ids}, which P34 is sent, gained as many or more "
                        "in the same pass — relabelled under them, or dropped while new outcomes arrived: the app "
                        "cannot tell which"),
    "moved_maybe_in": ("it labels {n} more on menus where {ids}, which P34 is sent, lost as many or more in the same "
                       "pass — relabelled from them, or new outcomes while theirs were dropped: the app cannot tell "
                       "which"),
    "moved_maybe_sent": "up to {n} more {many} you left blank may be sent to P34 from the next fit on",
    "moved_maybe_blanked": "up to {n} more {many} you chose to send may be left blank from the next fit on",
    "moved_sales_maybe_out": ("{n} more of them are gone from menus where {ids}, which P34 is sent, gained as many or "
                              "more in the same pass — renamed to them, or dropped while new sales arrived: the app "
                              "cannot tell which"),
    "moved_sales_maybe_in": ("{n} more name it on menus where {ids}, which P34 is sent, lost as many or more in the "
                             "same pass — renamed from them, or new sales while theirs were dropped: the app cannot "
                             "tell which"),
    "moved_sales_maybe_sent": "up to {n} more sales rows you left out may be sent to P34 from the next fit on",
    "moved_sales_maybe_blanked": "up to {n} more sales rows you chose to send may be left out from the next fit on",
    "moved_outside": {"more": "{n} more changed on menus outside the fit data amount, which P34 is not sent",
                      "first": "{n} changed on menus outside the fit data amount, which P34 is not sent"},
    "moved_spread": ("the robot spread them over more method ids than the app can list or leave blank one by one, so "
                     "no “leave … blank” answer can cover them: send the method's outcomes again, keep what P34 is "
                     "sent, or have the robot rework the labels"),
    "moved_known": ("{ids} labelled outcomes you chose to send already, so leaving {them} blank is not offered here "
                    "(it would leave out {their} own outcomes too) — the Data tab can"),
}
UNSETTLED_WORDS = {
    "none_settled": "No settled outcome yet",
    "none_settled_label": "none settled yet",
    "learns_none": "Leaves {blank} — P34 learns none",
    "blank_late": "{left} in unsettled menus {word}",
    "window": ("P34 is sent the {win} (the fit data amount): these are the whole history's counts of its settled "
               "menus — the unsettled ones are counted apart"),
    "note": ("Counted: the outcomes of the settled menus, which P34 learns from. {u} more in {menus} are sent with the "
             "same choice and left out{until}."),
    "note_learned": ("Counted with the outcomes of {menus}: P34 learns them as open outcomes (the oldest stays "
                     "unsettled {until})."),
    "pending": ("Which outcomes are in unsettled menus is counted with the next history profile; until then these "
                "are the whole history's counts."),
    "blank_note": ("Rows counted on the settled menus, which P34 learns from; those in unsettled menus are sent with "
                   "the same blanks and left out{until} — said apart."),
    "blank_pending": "Which rows are in unsettled menus is counted with the next history profile.",
    "blank_unmeasured": ("Which of each method's rows are in unsettled menus is not measured ({why}): these are the "
                         "whole history's counts, unsettled menus included — P34 leaves those out{until}."),
    "blank_why_failed": "the outcome audit failed",
    "blank_why_class": "the history has no label_method column",
    "blank_learned": ("Counted with the rows of {menus}: P34 learns them as open outcomes (the oldest stays "
                      "unsettled {until})."),
    "method_sub": "{rows}, {cls}",
    "robot_rule": ("the setting and the methods left blank apply to every menu sent, the unsettled ones (write-off "
                   "still ahead) too: the app sends those as they are, with the same blanks; P34 leaves them out until "
                   "they are written off, and no count of what P34 learns includes them — never drop, trim or relabel "
                   "them for it"),
    "robot_rule_learned": ("the setting and the methods left blank apply to every menu sent, the unsettled ones "
                           "(write-off still ahead) too: the app sends those as they are, with the same blanks, and P34 "
                           "learns them as open outcomes, so they count — never drop, trim or relabel them for it"),
    "validate": ("The member's choices ({what}) left {n} outcome{s} out of this request, and the {k} still in it "
                 "{are} all in the {u} unsettled menu{us} — P34 leaves those out{until}, so it learns no outcome from "
                 "this request. These are the member's settings, never a reason to relabel: tell them with `hcb ask`. "
                 "Never drop, trim or relabel the unsettled menus either: they are sent as they are."),
    "validate_until": unsettled.WORDS["until_none"],
    "validate_policy": "the outcome policy: observed, calculated and ours only",
    "validate_methods": "the methods left blank: {methods}",
    "validate_risk": "the risk settings",
}
BLANK_BASIS = "label_blank_basis"
SEEN_MAX = 8
db.register_schema("""
CREATE TABLE IF NOT EXISTS label_blank_basis (
  business_id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  basis TEXT NOT NULL,
  told TEXT,
  told_at REAL
);
""")
db.ensure_column(BLANK_BASIS, "roll", "TEXT")



def of(b: dict | str | None) -> str:
    if isinstance(b, str):
        row = db.q1("SELECT label_policy FROM businesses WHERE id=?", (b,))
        return p34.norm_policy((row or {}).get("label_policy"))
    return p34.policy_of(b)


def blank(b: dict | str | None) -> list[str]:
    if isinstance(b, str):
        row = db.q1("SELECT label_blank FROM businesses WHERE id=?", (b,))
        return p34.norm_blank((row or {}).get("label_blank"))
    return p34.blank_of(b)


def parse(body: Any) -> tuple[dict | None, list[str]]:
    from .labels import METHOD_ID, METHODS_MAX
    if not isinstance(body, dict):
        return None, ['the body must be a JSON object: {"policy": "all"}, {"policy": "observed"} or '
                      '{"blank": ["<method id>", …]}']
    errs = [f"unknown field {k!r} (allowed: policy, blank)" for k in body if k not in ("policy", "blank")]
    out: dict[str, Any] = {}
    if "policy" in body or "blank" not in body:
        v = body.get("policy")
        if not isinstance(v, str) or v.strip().lower() not in p34.POLICIES:
            errs.append(f"policy: one of {', '.join(p34.POLICIES)} (got {str(v)[:40]!r})")
        else:
            out["policy"] = v.strip().lower()
    if "blank" in body:
        v = body["blank"]
        if not isinstance(v, list):
            errs.append("blank: a list of method ids (the labels report's methods[].id); [] for none")
        else:
            bad = [x for x in v if not isinstance(x, str) or not METHOD_ID.match(x.strip())]
            if bad:
                errs.append(f"blank: not a method id: {', '.join(repr(str(x)[:60]) for x in bad[:5])}")
            elif len({x.strip() for x in v}) > METHODS_MAX:
                errs.append(f"blank: at most {METHODS_MAX} methods")
            else:
                out["blank"] = p34.norm_blank(v)
    if errs:
        return None, errs
    return out, []


def said(old: str, new: str) -> str:
    """The toast after PUT …/data/label-policy."""
    if new == old:
        return f"Unchanged — P34 is already sent {SHORT[new]}."
    if new == "observed":
        return ("From the next fit on, P34 is sent observed, calculated and our own outcomes only — speculated and "
                "unclassified outcomes are left blank in the request.")
    return "From the next fit on, P34 is sent every outcome — speculated ones too."


def store(b: dict, policy: str, who: str = caller.MEMBER, *, notify: bool = True) -> str:
    from . import businesses
    old, new = of(b), p34.norm_policy(policy)
    if new == old:
        return said(old, new)
    db.update_business(b["id"], label_policy="" if new == "all" else new)
    db.merge_meta(b["id"], label_policy_set={"by": who, "at": time.time(), "was": old})
    cur = db.business(b["id"]) or b
    told = (blank_basis(cur) or {}).get("told")
    if blank(cur) and (not told or told.get("quiet")):
        stamp_basis(cur, answer=True)
    events.emit("user", f"outcome policy: {SHORT[new]} (was {SHORT[old]}) — set by {who}; from the next fit on",
                business_id=b["id"])
    fresh = db.business(b["id"]) or b
    try:
        businesses.write_agents_md(fresh)
    except Exception as e:
        events.emit("error", f"could not rewrite AGENTS.md after the outcome policy changed: {e}", business_id=b["id"])
    events.state(b["id"], "datastream")
    events.state(b["id"], "data")
    if notify and not caller.is_member(who):
        try:
            db.notify(b["id"], "info", agent_change_words(fresh, who, old, new))
        except Exception as e:
            events.emit("error", f"could not notify the member of the outcome policy change: {e}", business_id=b["id"])
    _risk_hook("on_policy_changed", fresh, old, new, who)
    return said(old, new)


def _risk_hook(name: str, *args: Any) -> None:
    """Tell the risk record a setting that is one of its levers changed here (risk.on_policy_changed / on_blank_changed: a version and a journal row; nothing when the record's own store made the change)."""
    try:
        from . import risk
        getattr(risk, name)(*args)
    except Exception as e:
        events.emit("error", f"the risk journal could not record the change ({name}): {type(e).__name__}: {e}"[:400],
                    business_id=(args[0] or {}).get("id") if args and isinstance(args[0], dict) else None)


def _methods_words(ids: list[str]) -> str:
    return ", ".join(ids) if ids else BLANK_WORDS["nothing"]


def blank_params_words(ids: list[str]) -> str:
    return BLANK_WORDS["params"].format(methods=", ".join(ids))


def said_blank(old: list[str], new: list[str]) -> str:
    """The toast after a PUT …/data/label-policy with `blank`."""
    if new == old:
        what = BLANK_WORDS["some"].format(methods=", ".join(new)) if new else BLANK_WORDS["none"]
        return BLANK_WORDS["said_same"].format(what=what[:1].lower() + what[1:])
    if new:
        return BLANK_WORDS["said_set"].format(methods=", ".join(new))
    return BLANK_WORDS["said_none"]


def store_blank(b: dict, methods: Any, who: str = caller.MEMBER, *, notify: bool = True, stamp: bool = True,
                cause: str = "policy") -> str:
    from . import businesses
    old, new = blank(b), p34.norm_blank(list(methods) if isinstance(methods, (list, tuple, set, frozenset))
                                        else methods)
    if new == old:
        return said_blank(old, new)
    cur = (blank_basis(b) or {}) if stamp else {}
    told = cur.get("told")
    carry = {**told, "_at": cur.get("told_at")} if told and not touches(told, old, new) and new else None
    db.update_business(b["id"], label_blank=json.dumps(new) if new else "")
    db.merge_meta(b["id"], label_blank_set={"by": who, "at": time.time(), "was": old})
    if stamp:
        stamp_basis(db.business(b["id"]) or b, answer=True, before=old, carry=carry)
        if told and not carry:
            from . import outcome_choice
            try:
                outcome_choice.tab_changed(db.business(b["id"]) or b, told, old, new, who)
            except Exception as e:
                events.emit("error", f"the outcome question about a relabel could not be asked anew after the methods "
                                     f"left blank changed: {type(e).__name__}: {e}"[:600], business_id=b["id"])
    events.emit("user", BLANK_WORDS["event"].format(now=_methods_words(new), was=_methods_words(old), who=who),
                business_id=b["id"])
    fresh = db.business(b["id"]) or b
    try:
        businesses.write_agents_md(fresh)
    except Exception as e:
        events.emit("error", f"could not rewrite AGENTS.md after the methods left blank changed: {e}",
                    business_id=b["id"])
    events.state(b["id"], "datastream")
    events.state(b["id"], "data")
    if notify and not caller.is_member(who):
        try:
            db.notify(b["id"], "info", blank_agent_words(fresh, who, old, new))
        except Exception as e:
            events.emit("error", f"could not notify the member of the methods left blank: {e}", business_id=b["id"])
    _risk_hook("on_blank_changed", fresh, old, new, who, cause)
    return said_blank(old, new)


def blank_basis(b: dict) -> dict:
    r = db.q1(f"SELECT * FROM {BLANK_BASIS} WHERE business_id=?", (b["id"],))
    basis = db.jload((r or {}).get("basis"), None)
    if not isinstance(basis, dict):
        return {}
    told, roll = db.jload(r.get("told"), None), db.jload(r.get("roll"), None)
    return {"at": r["at"], "basis": basis, "roll": roll if isinstance(roll, dict) else None,
            "told": told if isinstance(told, dict) else None, "told_at": r.get("told_at")}


def stamp_basis(b: dict, a: dict | None = None, *, answer: bool = False, asked_at: float | None = None,
                before: Any = None, carry: dict | None = None) -> dict:
    from . import outcome_audit, profile
    try:
        bid = b["id"]
        ids = blank(db.business(bid) or b)
        if not ids:
            db.x(f"DELETE FROM {BLANK_BASIS} WHERE business_id=?", (bid,))
            return {}
        cur = blank_basis(b)
        if cur and not answer:
            return cur
        a = profile.audit(bid) if a is None else a
        snap = outcome_audit.snapshot(a, p34.policy_of(db.business(bid) or b))
        if snap is None:
            return cur
        if cur:
            told, asked = cur.get("told"), time.time() if asked_at is None else float(asked_at)
            was = list(ids) if before is None else [str(m) for m in before or ()]
            if told is not None and not told.get("quiet") and float(cur.get("told_at") or 0) > asked:
                if told.get("held"):
                    db.x(f"UPDATE {BLANK_BASIS} SET told=NULL, told_at=NULL WHERE business_id=?", (bid,))
                return blank_basis(b)
            win = sent_menus(b)
            if told is not None:
                untold = outcome_audit.told_differs(a, cur["basis"], was, cur.get("roll"), told, window=win) and \
                    outcome_audit.told_seen(a, cur["basis"], was, cur.get("roll"), told, window=win) is None
            else:
                untold = bool((outcome_audit.blank_changes(a, cur["basis"], set(was) & set(ids), cur.get("roll"),
                                                           window=win) or {}).get("change"))
            if untold:
                db.x(f"UPDATE {BLANK_BASIS} SET told=NULL, told_at=NULL WHERE business_id=?", (bid,))
                return blank_basis(b)
        db.x(f"INSERT INTO {BLANK_BASIS} (business_id, at, basis, roll, told, told_at) VALUES (?,?,?,?,NULL,NULL) "
             "ON CONFLICT(business_id) DO UPDATE SET at=excluded.at, basis=excluded.basis, roll=excluded.roll, "
             "told=NULL, told_at=NULL",
             (bid, time.time(), db.jdump(snap), db.jdump(outcome_audit.roll_of(snap))))
        if isinstance(carry, dict) and carry.get("why") and isinstance(carry.get("moved"), dict):
            said = outcome_audit.blank_sig(outcome_audit.blank_changes(a, snap, ids, None, window=sent_menus(b)))
            every = outcome_audit.blank_sig(outcome_audit.blank_changes(a, snap, ids, None, window=None))
            kept = {k: v for k, v in carry.items() if k not in ("held", "_at", "seen", "again", "shut", "stay")}
            db.x(f"UPDATE {BLANK_BASIS} SET told=?, told_at=? WHERE business_id=?",
                 (db.jdump({**kept, "said": said, "said_all": every, "carried": True}),
                  float(carry.get("_at") or time.time()), bid))
        return blank_basis(b)
    except Exception as e:
        events.emit("error", f"could not record what the methods left blank label: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))
        return blank_basis(b)


def sent_menus(b: dict) -> int | None:
    from . import fit_window
    try:
        folder = b.get("folder") or "."
        cur = db.business(b["id"]) or b
        win = p34.resolve_window(folder, fit_window.of(cur), p34.horizon_of(cur))
        if not win:
            return None
        if "menus" in win:
            return int(win["menus"])
        if p34.cap_horizon(win):
            return None
        hit = p34._history_index(folder)
        return None if hit is None or not len(hit[0]) else int(p34.window_menus(win, hit[0], hit[1]))
    except Exception:
        return None


def touches(told: dict | None, old: Any, new: Any) -> bool:
    if not isinstance(told, dict):
        return False
    changed = set(old or ()) ^ set(new or ())
    ids: set[str] = set()
    for m, v in (told.get("moved") or {}).items():
        ids |= {str(m), *(str(i) for i in v or ())}
    said = told.get("said") if isinstance(told.get("said"), dict) else {}
    for side in ("m", "s"):
        for m, x in (said.get(side) or {}).items():
            ids.add(str(m))
            for k in ("to", "from", "with", "maybe_to", "maybe_from"):
                ids |= {str(i) for i in (x or {}).get(k) or ()}
    return bool(changed & ids)


def roll_basis(b: dict, roll: dict | None) -> None:
    if roll is not None:
        db.x(f"UPDATE {BLANK_BASIS} SET roll=? WHERE business_id=?", (db.jdump(roll), b["id"]))


def mark_told(b: dict, now: float, said: dict, held: int | None = None, words: dict | None = None,
              said_all: dict | None = None, seen: list | None = None) -> None:
    db.x(f"UPDATE {BLANK_BASIS} SET told=?, told_at=? WHERE business_id=?",
         (db.jdump({"said": said, **({"said_all": said_all} if isinstance(said_all, dict) else {}), **(words or {}),
                    **({"held": int(held)} if held else {}), **({"seen": seen[-SEEN_MAX:]} if seen else {})}),
          now, b["id"]))


def seen_of(told: Any, told_at: Any) -> list[dict]:
    if not isinstance(told, dict):
        return []
    out = [s for s in told.get("seen") or [] if isinstance(s, dict) and isinstance(s.get("said"), dict)]
    if isinstance(told.get("said"), dict):
        out.append({"said": told["said"], **({"said_all": told["said_all"]}
                                             if isinstance(told.get("said_all"), dict) else {}),
                    "at": float(told_at or 0)})
    return out[-SEEN_MAX:]


def mark_again(b: dict, told_at: Any, at: float | None) -> None:
    r = db.q1(f"SELECT told, told_at FROM {BLANK_BASIS} WHERE business_id=?", (b["id"],))
    told = db.jload((r or {}).get("told"), None)
    if not isinstance(told, dict) or r.get("told_at") != told_at:
        return
    if at is None:
        told.pop("again", None)
    else:
        told["again"] = float(at)
    db.x(f"UPDATE {BLANK_BASIS} SET told=? WHERE business_id=? AND told_at=?", (db.jdump(told), b["id"], told_at))


def blank_agent_words(b: dict, who: str, old: list[str], new: list[str]) -> str:
    return BLANK_WORDS["agent"].format(Who=who[:1].upper() + who[1:], name=b.get("name") or b.get("id"),
                                       now=_methods_words(new), was=_methods_words(old))


def agent_change_words(b: dict, who: str, old: str, new: str) -> str:
    """The member's notification when their agent changed the policy (store)."""
    tail = (" Speculated outcomes now reach P34." if new == "all" else
            " Speculated and unclassified outcomes are now left out of every fit.")
    return (f"{who[:1].upper() + who[1:]} changed the outcome policy of “{b.get('name') or b.get('id')}”: "
            f"{SHORT[new]} (was {SHORT[old]}).{tail}")



def _short(n: Any) -> str:
    from .profile import count
    return count(n)


def _plural(n: Any, word: str) -> str:
    n = int(n or 0)
    return f"{_short(n)} {word}" + ("" if n == 1 else "s")


def kept(labels: dict) -> tuple[int, int, int]:
    keep = sum(int(labels.get(k) or 0) for k in ("observed", "calculated", "ours"))
    return keep, int(labels.get("speculated") or 0), int(labels.get("unstated") or 0)


def _left(spec: int, unst: int) -> str:
    return " and ".join(x for x in (f"{_short(spec)} speculated" if spec else "",
                                    f"{_short(unst)} not classified" if unst else "") if x)


def _sales_spec(t: dict | None) -> int:
    return int(((t or {}).get("sales") or {}).get("speculated") or 0)


def _late(t: dict | None) -> tuple[int, int]:
    u = (t or {}).get("unsettled") if (t or {}).get("split") == "apart" else None
    if not isinstance(u, dict):
        return 0, 0
    return int(u.get("labelled") or 0), int((u.get("sales") or {}).get("speculated") or 0)


def _late_labels(t: dict | None) -> tuple[int, int, int]:
    u = (t or {}).get("unsettled") if (t or {}).get("split") == "apart" else None
    if not isinstance(u, dict):
        return 0, 0, 0
    lab = u.get("labels")
    return kept(lab) if isinstance(lab, dict) else (int(u.get("labelled") or 0), 0, 0)


def _apart(u: Any, word: str = "") -> str:
    return unsettled.apart((_plural(u, word) if word else _short(u)) if u else "")


def _blank_words(spec: int, unst: int, u_spec: int = 0, u_unst: int = 0, word: str = "blank") -> str:
    if spec + unst:
        return f"{_left(spec, unst)} {word}{_apart(u_spec + u_unst)}"
    if u_spec + u_unst:
        return UNSETTLED_WORDS["blank_late"].format(left=_left(u_spec, u_unst), word=word)
    return ""


def _whole(t: dict | None) -> dict | None:
    """The whole history's counts (every menu sent — what the choice changes in the request) of `counts`' answer: its `total` part when the counts are the settled menus' alone, else the counts themselves."""
    return (t or {}).get("total") if isinstance((t or {}).get("total"), dict) else t


def _option_sub(policy: str, t: dict | None) -> str:
    if not t or not isinstance(t.get("labels"), dict):
        return WAIT
    keep, spec, unst = kept(t["labels"])
    u, u_sales = _late(t)
    sales_spec = _sales_spec(t)
    drops = (f"; drops {_plural(sales_spec, 'speculated sales row')}{_apart(u_sales)}" if sales_spec or u_sales
             else "")
    if policy == "all":
        ap = _apart(u, "outcome")
        if not keep + spec + unst:
            return UNSETTLED_WORDS["none_settled"] + ap if u else "The history has no outcome yet"
        return f"Sends all {_short(keep + spec + unst)} outcomes{ap}" + (f", the {_left(spec, unst)} too" if spec + unst
                                                                         else "")
    uk, us, uu = _late_labels(t)
    ap = _apart(uk, "outcome")
    blank = _blank_words(spec, unst, us, uu)
    if not keep + spec + unst:
        if not u:
            return "The history has no outcome yet" + drops
        return UNSETTLED_WORDS["none_settled"] + ap + (f"; leaves {blank}" if blank else "") + drops
    if not spec + unst + us + uu:
        return f"Sends all {_short(keep)} outcomes{ap} — none is speculated" + drops
    if not keep:
        return (UNSETTLED_WORDS["learns_none"].format(blank=blank) + ap if u else
                f"Leaves {_left(spec, unst)} blank — P34 is sent none") + drops
    return f"Sends {_short(keep)} outcomes{ap}; leaves {blank}" + drops


def _warning(policy: str, t: dict | None) -> str | None:
    if policy != "observed" or not t or not isinstance(t.get("labels"), dict):
        return None
    keep, spec, unst = kept(t["labels"])
    if keep or not spec + unst:
        return None
    return ("P34 refuses a fit without an outcome: choose “All outcomes”, or ask the robot to classify its outcomes "
            "(label_source) and to find observed ones.")


def validate_note(sent: dict | None, block: dict | None = None, *, at: Any = None, until: str = "") -> str | None:
    if not isinstance(sent, dict):
        return None
    lab, bl = sent.get("labels") or {}, sent.get("blanked") or {}
    methods = bl.get("methods") if isinstance(bl.get("methods"), dict) else {}
    from . import risk_cut
    cut = int(bl.get("risk") or 0) + risk_cut.ref_outcomes(sent) if isinstance(sent.get("risk"), dict) else 0
    if sent.get("policy") != "observed" and not methods and not cut:
        return None
    pol = int(bl.get("speculated") or 0) + int(bl.get("unstated") or 0) if sent.get("policy") == "observed" else 0
    meth = sum(int(n or 0) for n in methods.values())
    left = sum(int(lab.get(k) or 0) for k in (*p34.LABEL_CLASSES, p34.UNSTATED))
    if left:
        return _validate_unsettled(sent, block, pol, meth, cut, left, sorted(methods), at, until)
    if not pol + meth + cut:
        return None
    if cut:
        return risk_cut.validate_words(sent, pol + meth + cut, bool(pol + meth), _short)
    if meth:
        return BLANK_WORDS["validate"].format(methods=", ".join(sorted(methods)), n=_short(pol + meth),
                                              also=BLANK_WORDS["validate_also"] if pol else "")
    out = pol
    return (f"The member's outcome policy (observed, calculated and ours only) left all {_short(out)} outcomes out of "
            "this request — they are speculated or carry no label_source — so P34 was sent no labelled row. It is "
            "the member's setting (Data tab), never a reason to relabel: tell them with `hcb ask`, and classify the "
            "outcomes (label_source) or find observed ones (skills/data-build.md).")


def _validate_unsettled(sent: dict, block: dict | None, pol: int, meth: int, cut: int, left: int,
                        methods: list[str], at: Any = None, fallback: str = "") -> str | None:
    d = sent.get("dates") if isinstance(sent.get("dates"), dict) else None
    if not d or not d.get("horizon") or (block or {}).get("learned"):
        return None
    try:
        late, dated = int(d.get("unsettled_menus") or 0), int(d.get("labelled") or 0)
    except (TypeError, ValueError):
        return None
    if not late or dated or not pol + meth + cut:
        return None
    until = ""
    try:
        if d.get("unsettled_first_T") is not None:
            until = unsettled.until_words(d["unsettled_first_T"], d["horizon"], at if at is not None else
                                          sent.get("at"), (block or {}).get("t_hours"))
    except Exception:
        until = ""
    until = until or (fallback if isinstance(fallback, str) else "")
    what = [w for w in (UNSETTLED_WORDS["validate_policy"] if pol else "",
                        UNSETTLED_WORDS["validate_methods"].format(methods=", ".join(methods)) if meth else "",
                        UNSETTLED_WORDS["validate_risk"] if cut else "") if w]
    n = pol + meth + cut
    from .fit_window import oldest
    return UNSETTLED_WORDS["validate"].format(what="; ".join(what), n=_short(n), s="" if n == 1 else "s",
                                              k=_short(left), are="is" if left == 1 else "are", u=_short(late),
                                              us="" if late == 1 else "s", until=oldest(until, late))


def _set_by(b: dict, key: str = "label_policy_set") -> dict | None:
    m = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
    s = m.get(key)
    if not isinstance(s, dict) or not s.get("by"):
        return None
    return {"label": f"Set by {s['by']}", "at": s.get("at")}


def _last_request(b: dict, sp: dict | None = None) -> dict | None:
    from .fit_window import NOT_SENT, outcome_words, past
    m = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
    last = m.get("last_request")
    if not isinstance(last, dict):
        return None
    try:
        d = last.get("dates") if isinstance(last.get("dates"), dict) else {}
        until = ((sp or {}).get("until") or "") if d.get("settled_menus") and d.get("unsettled_menus") else ""
        words = outcome_words(last, until=until, **past(b, last, base=(sp or {}).get("block")))["label"]
    except Exception:
        words = outcome_words(last)["label"]
    if not words:
        return None
    if last.get("answer") in NOT_SENT:
        words = words.replace("outcomes sent:", "outcomes in it (not sent):", 1)
    return {"label": f"Last request ({'a fit' if last.get('path') == '/fit' else 'a validate'}): {words}",
            "at": last.get("at")}


def counts(b: dict, cl: dict | None = None, sp: Any = None) -> dict | None:
    from . import labels, profile
    cl = cl if cl is not None else labels.classes(b)
    if cl.get("source") not in ("measured", "report"):
        return None
    t = profile.totals(b["id"]) or {}
    sp = sp if isinstance(sp, dict) else labels.unsettled_split(b, t or None)
    st = sp.get("state") or "none"
    out = {"labels": dict(cl["counts"]), "sales": t.get("sales"), "at": cl.get("at"), "source": cl["source"]}
    if not sp.get("horizon"):
        return out
    out.update(split=st, unsettled=None, total=None)
    un = sp.get("unsettled") if isinstance(sp.get("unsettled"), dict) else None
    if st in ("apart", "learned", "settled") and cl["source"] != "measured":
        out["split"] = "pending"
    elif st in ("apart", "learned") and un:
        ss = sp.get("sales") if isinstance(sp.get("sales"), dict) else None
        out["unsettled"] = {"labels": dict(un.get("labels") or {}), "labelled": int(un.get("labelled") or 0),
                            "menus": int(un.get("menus") or 0), "sales": ss, "until": sp.get("until") or ""}
        if st == "apart":
            out["total"] = {"labels": dict(cl["counts"]), "sales": t.get("sales")}
            out["labels"] = {k: max(0, int(v or 0) - int((un.get("labels") or {}).get(k) or 0))
                             for k, v in cl["counts"].items()}
            sales = t.get("sales") if isinstance(t.get("sales"), dict) else None
            if ss is not None and sales is not None:
                out["sales"] = {"rows": max(0, int(sales.get("rows") or 0) - ss["rows"]),
                                "speculated": max(0, int(sales.get("speculated") or 0) - ss["speculated"])}
    return out


_READ = object()


def _late_methods(b: dict, sp: dict | None, cl: dict | None = None) -> dict | None:
    pending = {"state": "pending", "rows": {}, "sales": {}}
    try:
        st = (sp or {}).get("state")
        if st in ("apart", "learned", "settled") and (cl or {}).get("source") == "report":
            return pending
        if st == "pending":
            return pending
        if st == "learned":
            un = (sp or {}).get("unsettled") or {}
            return ({"state": "learned", "rows": {}, "sales": {}, "menus": int(un.get("menus") or 0)}
                    if un.get("rows") or un.get("menus") else None)
        if st != "apart":
            return None
        from . import profile
        from .labels import COUNT_KEYS
        blk = sp.get("block")
        raw = profile.method_rows_unsettled(b["id"])
        if raw is None:
            raw = profile.audit_unsettled(b["id"])
        au = profile.known(raw, blk)
        sm = profile.known(profile.sale_methods_unsettled(b["id"]), blk)
    except Exception:
        return pending

    def ints(d: Any) -> dict[str, int]:
        return {str(k): int(v) for k, v in (d or {}).items()
                if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    sales = ints((sm or {}).get("sale_methods"))
    if au is None:
        try:
            failed = raw is None and bool((profile.audit_head(b["id"]) or {}).get("error"))
        except Exception:
            failed = False
        return ({"state": "unmeasured", "why": UNSETTLED_WORDS["blank_why_failed"], "rows": {}, "sales": sales}
                if failed else pending)
    rows = ints(au.get("method_rows"))
    if rows and set(rows) <= set(COUNT_KEYS):
        return {"state": "unmeasured", "why": UNSETTLED_WORDS["blank_why_class"], "rows": {}, "sales": sales}
    return {"state": "apart", "rows": rows, "sales": sales}


def methods(b: dict, ids: list[str] | None = None, rep: Any = _READ, late: dict | None = None) -> list[dict]:
    from . import labels, profile
    from .labels import METHOD_ID
    ids = blank(b) if ids is None else ids
    rep = (labels.latest(b["id"]) if rep is _READ else rep) or {}
    try:
        sales = profile.audit_sale_methods(b["id"])
    except Exception:
        sales = {}
    lst = (late or {}).get("state")
    apart = lst in ("apart", "unmeasured")
    l_rows, l_sales = ((late.get("rows") or {}), (late.get("sales") or {})) if apart else ({}, {})
    out, seen = [], set()

    def marks(u: int, su: int) -> dict:
        return {"unsettled_rows": u if lst == "apart" else None, "unsettled_sales": su} if apart else {}
    ms = (rep.get("doc") or {}).get("methods") if isinstance(rep.get("doc"), dict) else None
    for m in sorted([m for m in ms or [] if isinstance(m, dict) and isinstance(m.get("id"), str)],
                    key=lambda m: -int(m.get("rows") or 0) if isinstance(m.get("rows"), int) else 0):
        mid = m["id"].strip()
        if mid in seen:
            continue
        seen.add(mid)
        rows = int(m["rows"]) if isinstance(m.get("rows"), int) and not isinstance(m.get("rows"), bool) else 0
        cls = m.get("class") if isinstance(m.get("class"), str) else None
        n = int(sales.get(mid) or 0)
        u, su = min(int(l_rows.get(mid) or 0), rows), min(int(l_sales.get(mid) or 0), n)
        if u or su:
            sub = UNSETTLED_WORDS["method_sub"].format(rows=_plural(rows - u, "row") + _apart(u), cls=cls or "?") \
                + (BLANK_WORDS["method_sales"].format(sales=_plural(n - su, "sales row") + _apart(su)) if n else "")
        else:
            sub = BLANK_WORDS["method_sub"].format(rows=_plural(rows, "row"), cls=cls or "?") \
                + (BLANK_WORDS["method_sales"].format(sales=_plural(n, "sales row")) if n else "")
        out.append({"id": mid, "class": cls, "rows": rows, "sales": n, "blanked": mid in ids, "sub": sub,
                    "sales_only": False, **marks(u, su)})
    for mid, n in sales.items():
        if mid in seen or not METHOD_ID.match(mid):
            continue
        seen.add(mid)
        su = min(int(l_sales.get(mid) or 0), int(n))
        out.append({"id": mid, "class": None, "rows": 0, "sales": int(n), "blanked": mid in ids,
                    "sub": BLANK_WORDS["method_sales_only"].format(sales=_plural(int(n) - su, "sales row")
                                                                   + _apart(su)),
                    "sales_only": True, **marks(0, su)})
    for mid in ids:
        if mid not in seen:
            out.append({"id": mid, "class": None, "rows": 0, "sales": 0, "blanked": True,
                        "sub": BLANK_WORDS["method_gone"], "sales_only": False, **marks(0, 0)})
    return out


def blank_view(b: dict, rep: Any = _READ, sp: Any = None, cl: dict | None = None) -> dict:
    from . import labels
    ids = blank(b)
    sp = sp if isinstance(sp, dict) else labels.unsettled_split(b)
    late = _late_methods(b, sp, cl)
    ms = methods(b, ids, rep, late=late)
    note = None
    try:
        from .fit_window import oldest
        st = (late or {}).get("state")
        until = sp.get("until") or labels.UNSETTLED_UI["until_none"]
        many = oldest(until, (sp.get("unsettled") or {}).get("menus"))
        if st == "pending" and ms:
            note = {"label": UNSETTLED_WORDS["blank_pending"], "tip": unsettled.WORDS["band"]}
        elif st == "unmeasured" and ms and int(((sp.get("unsettled") or {}).get("labelled")) or 0):
            note = {"label": UNSETTLED_WORDS["blank_unmeasured"].format(why=late.get("why") or "", until=many),
                    "tip": unsettled.WORDS["band"]}
        elif st == "learned" and ms:
            note = {"label": UNSETTLED_WORDS["blank_learned"].format(menus=labels._unit("menus", late.get("menus")),
                                                                     until=until),
                    "tip": unsettled.WORDS["learned"]}
        elif st in ("apart", "unmeasured") and any(m.get("unsettled_rows") or m.get("unsettled_sales") for m in ms):
            note = {"label": UNSETTLED_WORDS["blank_note"].format(until=many), "tip": unsettled.WORDS["band"]}
    except Exception:
        note = None
    return {"title": BLANK_WORDS["title"], "text": BLANK_WORDS["text"], "setting": ids,
            "label": BLANK_WORDS["some"].format(methods=", ".join(ids)) if ids else BLANK_WORDS["none"],
            "methods": ms, "action": dict(BLANK_WORDS["action"]),
            "set_by": _set_by(b, "label_blank_set"), "open": bool(ids),
            **({"unsettled": sp.get("block"), "unsettled_note": note} if sp.get("horizon") else {})}


def view(b: dict, cl: dict | None = None, rep: Any = _READ, sp: Any = None) -> dict:
    from . import fit_window, labels
    pol = of(b)
    sp = sp if isinstance(sp, dict) else labels.unsettled_split(b)
    cl = cl if cl is not None else labels.classes(b)
    t = counts(b, cl, sp)
    opts = [{"id": p, "body": {"policy": p}, "label": OPTION_LABELS[p], "sub": _option_sub(p, t),
             "selected": p == pol} for p in p34.POLICIES]
    win = fit_window.of(b)
    part = f" of the {fit_window.short(win)} (the fit data amount)" if win else ""
    keep, spec, unst = kept((t or {}).get("labels") or {})
    u, _u_sales = _late(t)
    ap = _apart(u, "outcome")
    whole = _whole(t)
    w_keep, w_spec, w_unst = kept((whole or {}).get("labels") or {})
    short = bool(t) and isinstance(t.get("labels"), dict) and not w_spec + w_unst + _sales_spec(whole)
    line = None
    if not t:
        label = f"P34 is sent {SHORT[pol]}{part} — {WAIT[:1].lower() + WAIT[1:]}"
    elif pol == "all":
        if keep + spec + unst:
            n_words = f"{_short(keep + spec + unst)} outcomes{ap}" + (f", {_left(spec, unst)} among them"
                                                                       if spec + unst else "")
        else:
            n_words = UNSETTLED_WORDS["none_settled_label"] + ap if u else "none yet"
        label = f"P34 is sent every outcome{part}" + (". The whole history: " if win else ": ") + n_words
    else:
        uk, us, uu = _late_labels(t)
        ap = unsettled.apart(f"{_short(uk)} of {_short(u)}") if u else ""
        blank = _blank_words(spec, unst, us, uu, "left blank")
        n_words = (f"{_short(keep)} of {_short(keep + spec + unst)}{ap}" if keep + spec + unst or not u else
                   UNSETTLED_WORDS["none_settled_label"] + ap)
        label = (f"P34 is sent observed, calculated and our own outcomes only{',' if win else ''}{part}"
                 + (". The whole history: " if win else ": ") + n_words + (f" — {blank}" if blank else ""))
    if short:
        line = ("Every outcome is observed, calculated or ours — the choice changes nothing now" if w_keep else
                "The history has no outcome yet — the choice changes nothing now")
    window = ((UNSETTLED_WORDS["window"].format(win=fit_window.short(win)) if u else
               f"P34 is sent the {fit_window.short(win)} (the fit data amount): these are the whole history's counts")
              if win and t and keep + spec + unst + u else None)
    warn = _warning(pol, t)
    fold = f"{TITLE}: {SHORT[pol]}" + (" — the choice changes nothing now" if short else
                                       " — leaves P34 no outcome" if warn else "")
    bv = blank_view(b, rep, sp, cl)
    if bv["setting"]:
        label += f". {bv['label']}"
        fold += f" · {bv['label'][:1].lower() + bv['label'][1:]}"
    return {"title": TITLE, "tip": TEXT, "label": label, "short": short, "line": line, "window": window,
            "fold_label": fold, "text": TEXT, "why": WHY, "change": CHANGE, "warning": warn, "options": opts,
            "action": dict(ACTION), "select_tip": SELECT_TIP, "setting": pol, "counts": t,
            "set_by": _set_by(b), "last_request": _last_request(b, sp), "methods": bv["methods"], "blank": bv,
            **({"unsettled": sp.get("block"), "unsettled_note": _unsettled_note(t)} if sp.get("horizon") else {})}


def _unsettled_note(t: dict | None) -> dict | None:
    try:
        from . import labels
        from .fit_window import oldest
        un = (t or {}).get("unsettled") if isinstance((t or {}).get("unsettled"), dict) else {}
        st = (t or {}).get("split")
        if st == "apart" and un.get("labelled"):
            return {"label": UNSETTLED_WORDS["note"].format(u=_short(un["labelled"]),
                                                            menus=labels._unit("menus", un.get("menus")),
                                                            until=oldest(un.get("until"), un.get("menus"))),
                    "tip": unsettled.WORDS["band"]}
        if st == "learned" and un.get("labelled"):
            until = un.get("until") or labels.UNSETTLED_UI["until_none"]
            return {"label": UNSETTLED_WORDS["note_learned"].format(menus=labels._unit("menus", un.get("menus")),
                                                                    until=until),
                    "tip": unsettled.WORDS["learned"]}
        if st == "pending" and t:
            return {"label": UNSETTLED_WORDS["pending"], "tip": unsettled.WORDS["band"]}
    except Exception:
        return None
    return None


def agents_line(b: dict) -> str:
    if of(b) == "all":
        text = ("- Outcome policy (the member's setting, Data tab): ALL outcomes go to P34 — observed, calculated, "
                "speculated and ours. The member may limit it to observed, calculated and ours; the app then blanks "
                "the others in the request itself — never relabel or drop rows for it.")
    else:
        text = ("- Outcome policy (the member's setting, Data tab): the app sends P34 only **observed, calculated and "
                "ours** outcomes — speculated outcomes and those without a label_source are left blank in the request "
                "and speculated sales rows dropped. Keep labelling as documented (skills/data-build.md): never "
                "relabel a speculated outcome as observed without evidence, never drop rows for it.")
    out = textwrap.fill(f"{text} {NEVER_YOURSELF}", width=115, subsequent_indent="  ", break_long_words=False,
                        break_on_hyphens=False)
    ids = blank(b)
    if ids:
        out += "\n" + textwrap.fill(f"{BLANK_WORDS['agents'].format(methods=', '.join(ids))} {NEVER_YOURSELF}",
                                    width=115, subsequent_indent="  ", break_long_words=False,
                                    break_on_hyphens=False)
    return out


def robot_view(b: dict) -> dict:
    out = _robot_view(b)
    try:
        h = unsettled.horizon(b)
        if h:
            out["unsettled"] = {"horizon": h, "rule": UNSETTLED_WORDS["robot_rule_learned" if unsettled.learned(b)
                                                                       else "robot_rule"]}
    except Exception:
        pass
    return out


def _robot_view(b: dict) -> dict:
    pol = of(b)
    m = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {}) or {}
    s = m.get("label_policy_set")
    rule = ("every outcome goes to P34" if pol == "all" else
            "the app blanks speculated and unclassified outcomes in the request and drops speculated sales rows")
    out = {"setting": pol, "label": SHORT[pol],
           "rule": rule + "; never change it yourself (not through the app's HTTP API either)",
           "set_by": caller.third_person(s["by"]) if isinstance(s, dict) and s.get("by") else None}
    ids = blank(b)
    if ids:
        sb = m.get("label_blank_set")
        out["blank"] = {"methods": ids, "rule": BLANK_WORDS["robot_rule"].format(methods=", ".join(ids)),
                        "set_by": caller.third_person(sb["by"]) if isinstance(sb, dict) and sb.get("by") else None}
    return out


def screen(b: dict, cl: dict | None = None, sp: Any = None) -> dict | None:
    if of(b) == "all" and not blank(b):
        return None
    v = view(b, cl, sp=sp)
    return {"label": v["label"], "warning": v["warning"], "set_by": (v["set_by"] or {}).get("label")}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/data/label-policy")
def get_label_policy(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/data/label-policy")
def put_label_policy(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    got, errs = parse(body)
    if errs:
        raise HTTPException(422, {"errors": errs})
    who = caller.label(request)
    from . import risk
    why = risk.policy_refusal(b, who, policy=got.get("policy"), blank=got.get("blank"))
    if why:
        raise HTTPException(403, why)
    if "blank" in got:
        known = [m["id"] for m in methods(b, [])]
        unknown = [x for x in got["blank"] if x not in known and x not in blank(b)]
        if unknown:
            raise HTTPException(422, {"errors": [BLANK_WORDS["unknown"].format(
                ids=", ".join(unknown[:10]), known=", ".join(known[:METHODS_SAID]) or BLANK_WORDS["nothing"])]})
    both = "policy" in got and "blank" in got and not caller.is_member(who)
    old_pol, old_blank = of(b), blank(b)
    said_ = []
    if "policy" in got:
        said_.append(store(b, got["policy"], who=who, notify=not both))
    if "blank" in got:
        said_.append(store_blank(db.business(bid) or b, got["blank"], who=who, notify=not both))
    fresh = db.business(bid) or b
    if both:
        new_pol, new_blank = of(fresh), blank(fresh)
        parts = []
        if new_pol != old_pol:
            parts.append(agent_change_words(fresh, who, old_pol, new_pol))
        if new_blank != old_blank:
            parts.append(BLANK_WORDS["agent_also"].format(now=_methods_words(new_blank), was=_methods_words(old_blank))
                         if parts else blank_agent_words(fresh, who, old_blank, new_blank))
        if parts:
            try:
                db.notify(bid, "info", " ".join(parts))
            except Exception as e:
                events.emit("error", f"could not notify the member of the outcome settings change: {e}",
                            business_id=bid)
    return {"ok": True, "said": " ".join(said_), **view(fresh)}
