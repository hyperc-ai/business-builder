from __future__ import annotations

import json
import math
import time
from typing import Any

from . import caller, db, events

META = "outcome_bounds"
PARAMETERS = ("max_unit_proceeds", "sell_fee_rate", "sell_fee_per_unit", "outcome_tail")
UNIT_PRICE = "unit_price"
TAILS = ("bounded", "heavy")
OWNERS = ("member", "agent")
BYS = ("robot", *OWNERS)
WHY_MIN, WHY_MAX = 10, 1000
SIGNAL = "instrument"
INSTRUMENT = "instrument"
POSTED_FIXED = "posted_fixed"
FALLING_UPDATES = ("fixed_ask", "pace_markdown", "zero_order_markdown")
DERIVED = {"max_unit_proceeds": UNIT_PRICE}
CONCENTRATION_NOTE = 0.5
EXAMPLE_KEYS = ("qty", "unit_cost", "unit_price", "profit")

WORDS = {
    "object": ("the outcome bounds are a JSON object with any of max_unit_proceeds, sell_fee_rate, sell_fee_per_unit, "
               "outcome_tail — `{}` declares none"),
    "unknown": "{keys}: not an outcome bound (they are max_unit_proceeds, sell_fee_rate, sell_fee_per_unit, outcome_tail)",
    "proceeds": ("max_unit_proceeds: \"unit_price\" (each row's own unit_price is the most a unit sells for — a fixed "
                 "ask) or a number above 0 (1 for a contract that pays at most $1), got {v!r}"),
    "rate": "sell_fee_rate: a share of the proceeds, 0 ≤ rate < 1 (0.02 for 2%), got {v!r}",
    "per_unit": "sell_fee_per_unit: a fixed fee per unit sold, a number ≥ 0, got {v!r}",
    "tail": "outcome_tail: \"bounded\" or \"heavy\", got {v!r}",
    "fees_alone": ("sell_fee_rate and sell_fee_per_unit bound the outcomes only with max_unit_proceeds: declare it "
                   "too, or leave the fees out"),
    "fees_take_all": ("the fees take all of max_unit_proceeds {p} ({p} × (1 − {r}) − {f} ≤ 0): no sale could make "
                      "anything — check the numbers"),
    "why": ("--why: why this business is an exception to the bounds its instrument gives (a heavy tail, a payout cap, "
            "a unit_price that is not the ask, fees its labels deduct), 10–1,000 characters"),
    "run": "`hcb instrument bounds set` is a robot run's command (no run id here)",
    "recorded": "Recorded: P34 is sent these bounds with every request built from the history ({what}).",
    "recorded_none": "Recorded: no outcome bound is declared — P34 is sent none.",
    "same": "Nothing changed: these are the bounds in force ({what}).",
    "back": ("These are the bounds the instrument gives ({what}): your override is removed — they follow the "
             "instrument again."),
    "member": ("Not recorded: the member chose the outcome bounds on the Instrument tab ({what}), and theirs win. If "
               "P34's findings show them wrong, tell the member."),
    "checked": "Valid: {what}. Nothing was recorded — `hcb instrument bounds set` records them.",
    "event_robot": "outcome bounds overridden by {by}: {what}",
    "event_back": "outcome bounds back to the instrument's ({by}): {what}",
    "event_member": "outcome bounds chosen by {who}: {what}",
    "saved": "Saved: {what}. P34 is sent these bounds with the next request built from the history.",
    "saved_none": "Saved: no outcome bound is declared. P34 is sent none.",
    "saved_instrument": "Saved: the bounds the instrument gives ({what}). They follow the instrument.",
}

DERIVE_WORDS = {
    "fixed_ask": "{family} posts a fixed ask{policy}: each row's unit_price is the most a unit sells for",
    "policy": " and its exit policy's price update ({update}) never raises it",
    "no_instrument": "no instrument is recorded",
    "not_fixed": "{family} does not post a fixed ask",
    "raises": "its exit policy's price update ({update}) can raise the ask",
}

BLOCK_WORDS = {
    "title": "Outcome bounds",
    "lead": ("What bounds this business's outcomes, as P34 is told. P34 checks every label and forecast against them: "
             "a label above the most its row can make comes from a broken outcome rule (a $2,000 \"sale\" of a $15 "
             "card), and P34 names it. They follow the instrument; change them here only for an exception."),
    "proceeds_field": "Most a unit sells for",
    "proceeds_none": "Not declared",
    "proceeds_none_how": "P34 is told no ceiling: it checks the labels only against the history's own spread.",
    "proceeds_ask": "Its own unit price (a fixed ask)",
    "proceeds_ask_how": ("Each row's unit_price is the price the unit is offered at, and it never sells above it: a "
                         "fixed ask, or one that only ever comes down."),
    "proceeds_amount": "A set amount",
    "proceeds_amount_how": "No unit ever pays more than this amount, e.g. 1 for a contract that pays at most $1.",
    "amount_label": "Amount per unit",
    "fees_field": "Selling fees",
    "fees_off": "Choose the most a unit sells for first: the fees bound the outcomes only with it.",
    "rate_label": "% of the proceeds",
    "per_unit_label": "per unit",
    "tail_field": "Large outcomes",
    "tail_none": "Not declared",
    "tail_none_how": "P34 checks every label against the history's own spread of returns.",
    "tail_bounded": "Bounded",
    "tail_bounded_how": "Outcomes far beyond this business's usual return do not happen.",
    "tail_heavy": "Heavy",
    "tail_heavy_how": ("Outcomes far beyond the usual return really happen (memecoins, long-shot contracts): P34 does "
                       "not flag labels for being 10× their row's value."),
    "note_instrument": "From the instrument: {why}.",
    "note_instrument_none": "Nothing comes from the instrument: {why}. P34 still checks the labels against their own spread.",
    "note_yours": "Your choice ({when}).",
    "note_robot": "Set by the robot {when}: {why}. The instrument gives: {derived}.",
    "note_member": "Your choice ({when}). The instrument gives: {derived}.",
    "note_agent": "Set by {who} ({when}). The instrument gives: {derived}.",
    "ceiling": "Each lot can make at most {formula}.",
    "draft_line": "Your choice: {what}. Applied when you commit.",
    "draft_instrument": "Back to the instrument's: {what}. Applied when you commit.",
    "use_instrument": "Use the instrument's",
    "findings_head": "P34's last check ({when}):",
    "bad_number": "Not a valid number here.",
    "tag_instrument": "From the instrument",
    "tag_none": "Not declared",
    "tag_robot": "Set by the robot",
    "tag_member": "Your choice",
    "card": "Outcome bounds",
    "commit_title": "Commit the outcome bounds?",
    "commit_both_title": "Commit these choices?",
}

COMMIT_WORDS = {
    "set": "P34 is sent these outcome bounds from the next request: {what}. Nothing is rebuilt.",
    "none": "P34 is sent no outcome bound from the next request. Nothing is rebuilt.",
    "instrument": ("P34 is sent the bounds the instrument gives from the next request ({what}); they follow it. "
                   "Nothing is rebuilt."),
}

FINDING_WORDS = {
    "multiple": ("{rows} {which} are more than {mult:g}× their row's own value and beyond this history's spread of "
                 "returns (a return on cost above {fence}×); they hold {share} of the history's winning profit"),
    "ceiling": ("{rows} {which} are above the most their row can make under the declared bounds ({bounds}): together "
                "{excess} above it, holding {share} of the history's winning profit"),
    "sales": ("{rows} Sales rows state a price more than {mult:g}× the highest unit_price their key was ever offered at"
              "{numeric}"),
    "concentration": ("the top 0.1% of the labels hold {share} of the history's winning profit: the model learns "
                      "mostly from those few rows"),
    "forecasts": "{n} of {checked} forecasts were above their row's ceiling (together {excess}) — {action}",
    "problem": "P34 ignored a declared bound: {problem}",
    "enforced": ("P34 left {censored} of these labels out of the fit (dropped from the history it trained on) and "
                 "capped {capped} at their ceiling (its checks enforce)"),
    "report": "P34 only reports this for now (its checks report): the fit trained on them as they are",
    "eg": "e.g. {example}",
    "which_trained": "labels this fit trained on (P34's replay of the Sales tape)",
    "which_sent": "labels sent",
    "fix": ("Check the flagged labels before you change anything: P34 flags what looks implausible, it does not know "
            "the business. A label your outcome rule got wrong — a liquidation, or a sale far above the row's own "
            "price (a $2,000 \"sale\" of a $15 card) — is fixed at its source: cap a sale at the ask, drop sales far "
            "above every price the key was offered at, rebuild the labels and `hcb p34 validate` again. Outcomes that "
            "really happen are declared instead (`hcb instrument bounds set JSON --why \"…\"`, skills/instrument.md): "
            "`{\"outcome_tail\": \"heavy\"}` when far larger outcomes are real (memecoins, long shots), `{}` when the "
            "ceiling the instrument gives does not hold here (each row's unit_price is not the ask its units are "
            "offered at)."),
    "short": "P34 plausibility: {what}",
    "short_multiple": "{rows} labels 10×+ their value ({share} of winning profit)",
    "short_ceiling": "{rows} above the declared ceiling",
    "short_sales": "{rows} implausible Sales prices",
    "short_forecasts": "{n} forecasts above their ceiling",
    "prompt": "P34's plausibility check of the latest fit, in its own words: {lines}.",
}

SOURCE_WORDS = {
    "instrument": "derived from the instrument: {why}",
    "instrument_none": "nothing derived from the instrument: {why}",
    "member_too": " (the member's choice: a robot cannot override it)",
    "robot": "a robot's override {when}",
    "member": "the member's choice — a robot cannot override it",
    "agent": "set by the member's agent {who} — a robot cannot override it",
    "how": ("They follow the instrument: {\"max_unit_proceeds\": \"unit_price\"} when it posts a fixed ask, none "
            "otherwise. Override them only for an exception, with `hcb instrument bounds set JSON --why \"…\"` "
            "(skills/instrument.md): {\"outcome_tail\": \"heavy\"} when far larger outcomes really happen (memecoins), "
            "{\"max_unit_proceeds\": 1} for a contract paying at most $1, {} to switch the instrument's ceiling off "
            "where unit_price is not the ask, fees only when your labels deduct them. Setting what the instrument "
            "gives removes your override; the member's choice wins."),
}


class Invalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors



def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _plain(f: float) -> int | float:
    f = float(f"{f:.12g}")
    return int(f) if f.is_integer() and abs(f) < 1e15 else f


def clean(raw: Any) -> tuple[dict, list[str]]:
    if not isinstance(raw, dict):
        return {}, [WORDS["object"]]
    errs: list[str] = []
    unknown = sorted(str(k) for k in raw if k not in PARAMETERS)
    if unknown:
        errs.append(WORDS["unknown"].format(keys=", ".join(unknown)))
    out: dict[str, Any] = {}
    p = raw.get("max_unit_proceeds")
    if p not in (None, ""):
        if isinstance(p, str) and p.strip().lower() == UNIT_PRICE:
            out["max_unit_proceeds"] = UNIT_PRICE
        else:
            n = _num(p)
            if n is None or n <= 0:
                errs.append(WORDS["proceeds"].format(v=p))
            else:
                out["max_unit_proceeds"] = _plain(n)
    r = raw.get("sell_fee_rate")
    if r not in (None, ""):
        n = _num(r)
        if n is None or not 0.0 <= n < 1.0:
            errs.append(WORDS["rate"].format(v=r))
        elif n:
            out["sell_fee_rate"] = _plain(n)
    f = raw.get("sell_fee_per_unit")
    if f not in (None, ""):
        n = _num(f)
        if n is None or n < 0:
            errs.append(WORDS["per_unit"].format(v=f))
        elif n:
            out["sell_fee_per_unit"] = _plain(n)
    t = raw.get("outcome_tail")
    if t not in (None, ""):
        s = t.strip().lower() if isinstance(t, str) else None
        if s not in TAILS:
            errs.append(WORDS["tail"].format(v=t))
        else:
            out["outcome_tail"] = s
    if not errs and ("sell_fee_rate" in out or "sell_fee_per_unit" in out) and "max_unit_proceeds" not in out:
        errs.append(WORDS["fees_alone"])
    proceeds = out.get("max_unit_proceeds")
    if not errs and isinstance(proceeds, (int, float)):
        rate, per = float(out.get("sell_fee_rate") or 0), float(out.get("sell_fee_per_unit") or 0)
        if proceeds * (1.0 - rate) - per <= 0:
            errs.append(WORDS["fees_take_all"].format(p=proceeds, r=rate, f=per))
    return ({}, errs) if errs else (out, [])


def _money(v: float) -> str:
    return f"{v:,.2f}" if abs(v) >= 0.01 or v == 0 else f"{v:.6g}"


def _pct(v: Any) -> str:
    n = _num(v)
    return "?" if n is None else f"{100.0 * n:.1f}%"


def _rate_pct(rate: Any) -> str:
    n = _num(rate)
    return "?" if n is None else f"{float(f'{100.0 * n:.10g}'):g}"


def words(values: dict | None) -> str:
    v = values or {}
    parts = []
    p = v.get("max_unit_proceeds")
    if p == UNIT_PRICE:
        parts.append("the most a unit sells for is its own unit price (a fixed ask)")
    elif p is not None:
        parts.append(f"the most a unit sells for is {_money(float(p))}")
    fees = []
    if v.get("sell_fee_rate"):
        fees.append(f"{_rate_pct(v['sell_fee_rate'])}% of the proceeds")
    if v.get("sell_fee_per_unit"):
        fees.append(f"{_money(float(v['sell_fee_per_unit']))} a unit")
    if fees:
        parts.append("selling fees " + " + ".join(fees))
    if v.get("outcome_tail"):
        parts.append(f"outcomes {v['outcome_tail']}")
    return "; ".join(parts) if parts else "none declared"


def formula(values: dict | None) -> str:
    v = values or {}
    p = v.get("max_unit_proceeds")
    if p is None:
        return ""
    proceeds = "unit_price" if p == UNIT_PRICE else _money(float(p))
    if v.get("sell_fee_rate"):
        proceeds += f" × (1 − {_rate_pct(v['sell_fee_rate'])}%)"
    fee = f" − {_money(float(v['sell_fee_per_unit']))}" if v.get("sell_fee_per_unit") else ""
    return f"qty × ({proceeds}{fee} − unit_cost)"



def _bid(b: dict | str | None) -> str | None:
    return b if isinstance(b, str) else (b or {}).get("id")


def derivation(b: dict | str | None) -> dict:
    try:
        from . import instrument
        bid = _bid(b)
        row = instrument.current(bid) if bid else None
        if not row:
            return {"values": {}, "why": DERIVE_WORDS["no_instrument"]}
        fid = str(row.get("family") or "")
        fam = instrument.grammar().family(fid) or {}
        name = f"{fam.get('title') or fid} ({fid})"
        prices = (fam.get("sell_requires") or {}).get("price") or []
        if not prices or any(p != POSTED_FIXED for p in prices):
            return {"values": {}, "why": DERIVE_WORDS["not_fixed"].format(family=name)}
        pol = row.get("exit_policy") if isinstance(row.get("exit_policy"), dict) else {}
        upd = str(pol.get("update") or "")
        if upd and upd not in FALLING_UPDATES:
            return {"values": {}, "why": DERIVE_WORDS["raises"].format(update=upd)}
        return {"values": dict(DERIVED), "why": DERIVE_WORDS["fixed_ask"].format(
            family=name, policy=DERIVE_WORDS["policy"].format(update=upd) if upd else "")}
    except Exception:
        return {"values": {}, "why": ""}


def _meta(b: dict | str) -> dict:
    bid = _bid(b)
    row = db.business(bid) if bid else None
    return (row or (b if isinstance(b, dict) else {}) or {}).get("meta") or {}


def stored(b: dict | str) -> dict:
    """The override as stored ({} when there is none)."""
    s = _meta(b).get(META)
    return dict(s) if isinstance(s, dict) else {}


def current(b: dict | str) -> dict:
    s = stored(b)
    d = derivation(b)
    by = s.get("by") if s.get("by") in BYS else None
    follows = by in OWNERS and s.get(INSTRUMENT) is True
    vals: dict = {}
    if by and not follows:
        vals, errs = clean(s.get("values"))
        if errs:
            by, vals = None, {}
    if by is None or follows:
        vals = dict(d["values"])
    return {"values": vals, "source": INSTRUMENT if by is None or follows else by, "by": by,
            "who": str(s.get("who") or "") if by else "", "at": s.get("at") if by else None,
            "why": str(s.get("why") or "") if by else "", "derived": d}


def parameters(b: dict | None) -> dict:
    """What a request built from the history declares in `market_type.parameters` besides the horizon — {} for none (or an unreadable record: the request is the one from before the bounds)."""
    try:
        return dict(current(b)["values"]) if b else {}
    except Exception:
        return {}


def _save(b: dict, rec: dict | None) -> dict:
    db.merge_meta(b["id"], **{META: rec})
    fresh = db.business(b["id"]) or b
    _files(fresh)
    events.state(b["id"], SIGNAL)
    return current(fresh)


def _files(b: dict) -> None:
    try:
        from . import instrument
        if instrument.current(b["id"]):
            instrument.write_file(b)
    except Exception as e:
        events.emit("error", f"rewriting research/INSTRUMENT.md after the outcome bounds failed: {e}",
                    business_id=b.get("id"))


def _why(why: Any) -> str:
    return " ".join(why.split()) if isinstance(why, str) else ""


def robot_set(b: dict, doc: Any, *, why: Any, run_id: str | None, by: str = "the robot") -> dict:
    """`hcb instrument bounds set`: the robot's override of what the instrument gives — for an exception."""
    vals, errs = clean(doc)
    w = _why(why)
    if not WHY_MIN <= len(w) <= WHY_MAX:
        errs.append(WORDS["why"])
    if errs:
        raise Invalid(errs)
    cur = current(b)
    what = words(vals)
    if cur["by"] in OWNERS:
        return {"ok": True, "status": "member", "values": cur["values"],
                "note": WORDS["member"].format(what=words(cur["values"]))}
    if vals == cur["derived"]["values"]:
        if cur["by"] is None:
            return {"ok": True, "status": "same", "values": vals, "note": WORDS["same"].format(what=what)}
        _save(b, None)
        events.emit("supervisor", WORDS["event_back"].format(by=by, what=what), business_id=b["id"], run_id=run_id)
        return {"ok": True, "status": INSTRUMENT, "values": vals, "note": WORDS["back"].format(what=what)}
    if cur["by"] == "robot" and vals == cur["values"]:
        return {"ok": True, "status": "same", "values": vals, "note": WORDS["same"].format(what=what)}
    _save(b, {"values": vals, "by": "robot", "who": by, "at": time.time(), "why": w, "run": run_id})
    events.emit("supervisor", WORDS["event_robot"].format(by=by, what=what), business_id=b["id"], run_id=run_id)
    return {"ok": True, "status": "recorded", "values": vals,
            "note": WORDS["recorded"].format(what=what) if vals else WORDS["recorded_none"]}


def robot_check(doc: Any) -> dict:
    """`hcb instrument bounds check`: validated, in words, with the ceiling it gives — nothing recorded."""
    vals, errs = clean(doc)
    if errs:
        raise Invalid(errs)
    return {"ok": True, "values": vals, "ceiling": formula(vals), "note": WORDS["checked"].format(what=words(vals))}


def member_set(b: dict, choice: Any, who: str) -> dict:
    by = "member" if caller.is_member(who) else "agent"
    cur = current(b)
    if choice == INSTRUMENT:
        what = words(cur["derived"]["values"])
        said = WORDS["saved_instrument"].format(what=what)
        if cur["by"] in OWNERS and cur["source"] == INSTRUMENT:
            return {"status": "same", "said": said}
        _save(b, {INSTRUMENT: True, "by": by, "who": who, "at": time.time()})
        events.emit("supervisor", WORDS["event_member"].format(who=who, what="the instrument's — " + what),
                    business_id=b["id"])
        return {"status": "saved", "said": said}
    vals, errs = clean(choice)
    if errs:
        raise Invalid(errs)
    said = WORDS["saved"].format(what=words(vals)) if vals else WORDS["saved_none"]
    if cur["by"] in OWNERS and cur["source"] != INSTRUMENT and vals == cur["values"]:
        return {"status": "same", "said": said}
    _save(b, {"values": vals, "by": by, "who": who, "at": time.time()})
    events.emit("supervisor", WORDS["event_member"].format(who=who, what=words(vals)), business_id=b["id"])
    return {"status": "saved", "said": said}



def _ago(ts: Any) -> str:
    try:
        from .instrument import _ago as ago
        return ago(float(ts)) if ts else ""
    except Exception:
        return ""


def registry_view() -> dict:
    """The block's static part (instrument.explorer_payload `bounds`): its fields' options and words."""
    w = BLOCK_WORDS
    return {"proceeds": [{"id": "", "label": w["proceeds_none"], "how": w["proceeds_none_how"]},
                         {"id": UNIT_PRICE, "label": w["proceeds_ask"], "how": w["proceeds_ask_how"]},
                         {"id": "amount", "label": w["proceeds_amount"], "how": w["proceeds_amount_how"]}],
            "tails": [{"id": "", "label": w["tail_none"], "how": w["tail_none_how"]},
                      *({"id": t, "label": w[f"tail_{t}"], "how": w[f"tail_{t}_how"]} for t in TAILS)],
            "parameters": list(PARAMETERS), "words": w}


def clean_choice(raw: Any) -> dict | str | None:
    if raw == INSTRUMENT:
        return INSTRUMENT
    if not isinstance(raw, dict):
        return None
    vals, errs = clean(raw)
    return None if errs else vals


def choice_changes(b: dict, choice: dict | str, cur: dict | None = None) -> bool:
    """Committing `choice` changes the business: the instrument's where it is not already the member's choice, other bounds than those in force, or a robot's override taken as the member's own."""
    cur = cur or current(b)
    if choice == INSTRUMENT:
        return not (cur["by"] in OWNERS and cur["source"] == INSTRUMENT)
    return choice != cur["values"] or cur["by"] == "robot"


def commit_words(choice: dict | str, cur: dict | None = None) -> str:
    if choice == INSTRUMENT:
        return COMMIT_WORDS["instrument"].format(what=words(((cur or {}).get("derived") or {}).get("values")))
    return COMMIT_WORDS["set"].format(what=words(choice)) if choice else COMMIT_WORDS["none"]


def block_view(b: dict) -> dict:
    cur = current(b)
    w = BLOCK_WORDS
    d = cur["derived"]
    when = _ago(cur["at"])
    if cur["source"] == INSTRUMENT:
        note = (w["note_instrument"] if d["values"] else w["note_instrument_none"]).format(why=d["why"] or "—")
        if cur["by"] in OWNERS:
            note += " " + w["note_yours"].format(when=when)
    elif cur["source"] == "robot":
        note = w["note_robot"].format(when=when, derived=words(d["values"]), why=cur["why"].rstrip(". ") or "—")
    elif cur["source"] == "member":
        note = w["note_member"].format(when=when, derived=words(d["values"]))
    else:
        note = w["note_agent"].format(who=cur["who"] or "your agent", when=when, derived=words(d["values"]))
    f = formula(cur["values"])
    latest = latest_findings(b)
    return {"values": cur["values"], "source": cur["source"], "by": cur["by"], "derived": d["values"],
            "words": words(cur["values"]), "note": note, "ceiling": w["ceiling"].format(formula=f) if f else "",
            "findings": ({"head": w["findings_head"].format(when=_ago(latest["at"]) or "?"),
                          "lines": latest["lines"]} if latest and latest["lines"] else None)}


def _source_words(cur: dict) -> str:
    """Where the bounds in force come from, in the robot's words."""
    s = SOURCE_WORDS
    if cur["source"] == INSTRUMENT:
        d = cur["derived"]
        out = (s["instrument"] if d["values"] else s["instrument_none"]).format(why=d["why"] or "—")
        return out + (s["member_too"] if cur["by"] in OWNERS else "")
    if cur["source"] == "robot":
        return s["robot"].format(when=_ago(cur["at"]))
    return s["member"] if cur["source"] == "member" else s["agent"].format(who=cur["who"] or "")


def file_lines(b: dict) -> list[str]:
    try:
        cur = current(b)
        out = ["", "## Outcome bounds (what P34 checks the labels and forecasts against — `hcb instrument bounds`)", "",
               f"- In force: {words(cur['values'])} — {_source_words(cur)}."]
        f = formula(cur["values"])
        if f:
            out.append(f"- Every long label is at most {f}.")
        if cur["values"]:
            out.append(f"- Sent as `market_type.parameters`: `{json.dumps(cur['values'], sort_keys=True)}`.")
        if cur["why"]:
            out.append(f"- Why: {cur['why']}")
        return out
    except Exception:
        return []


def robot_view(b: dict) -> dict:
    cur = current(b)
    latest = latest_findings(b)
    return {"values": cur["values"], "words": words(cur["values"]), "source": cur["source"], "by": cur["by"],
            "from": _source_words(cur), "why": cur["why"], "ceiling": formula(cur["values"]),
            "derived": cur["derived"]["values"], "p34": latest["lines"] if latest else [], "how": SOURCE_WORDS["how"]}


def prompt_line(b: dict) -> str:
    try:
        latest = latest_findings(b)
        if not (latest and latest["flagged"]):
            return ""
        return FINDING_WORDS["prompt"].format(lines="; ".join(latest["lines"])) + " " + FINDING_WORDS["fix"]
    except Exception:
        return ""



def _obj(v: Any) -> dict:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


def _count(v: Any) -> int:
    n = _num(v)
    return int(n) if n is not None and n > 0 else 0


def _example(e: Any) -> str:
    if not isinstance(e, dict):
        return ""
    head = []
    if e.get("key") is not None:
        head.append(f"key {e['key']!r}")
    if e.get("T") is not None:
        head.append(f"at T={e['T']}")
    nums = ", ".join(f"{k} {e[k]}" for k in EXAMPLE_KEYS if e.get(k) is not None)
    if e.get("price") is not None:
        nums = ", ".join(x for x in (nums, f"price {e['price']}", f"highest unit_price {e.get('highest_unit_price')}")
                         if x)
    tail = (f" ({e['multiple']}× its value)" if e.get("multiple") is not None else
            f" (ceiling {e['ceiling']})" if e.get("ceiling") is not None else "")
    return " ".join(head) + (": " if head and nums else "") + nums + tail


def findings(sent: Any, result: Any = None) -> dict | None:
    try:
        s, r = _obj(sent), _obj(result)
        if not (s.get("version") or r.get("version")):
            return None
        mode = str(r.get("mode") or s.get("mode") or "report")
        if mode == "off":
            return None
        trained = isinstance(r.get("labels"), dict)
        labels = r.get("labels") if trained else s.get("labels") if isinstance(s.get("labels"), dict) else {}
        which = FINDING_WORDS["which_trained"] if trained else FINDING_WORDS["which_sent"]
        declared = r.get("declared") if isinstance(r.get("declared"), dict) else s.get("declared")
        lines, short = [], []
        flagged = False
        a = labels.get("implausible_multiple") if isinstance(labels.get("implausible_multiple"), dict) else {}
        if _count(a.get("rows")):
            flagged = True
            ex = _example((a.get("examples") or [None])[0])
            share = _pct(a.get("share_of_positive_profit"))
            lines.append(FINDING_WORDS["multiple"].format(
                rows=f"{_count(a['rows']):,}", which=which, mult=_num(a.get("value_multiple")) or 10.0,
                fence=a.get("fence_return_on_cost"), share=share)
                + (", " + FINDING_WORDS["eg"].format(example=ex) if ex else ""))
            short.append(FINDING_WORDS["short_multiple"].format(rows=f"{_count(a['rows']):,}", share=share))
        c = labels.get("above_declared_ceiling") if isinstance(labels.get("above_declared_ceiling"), dict) else {}
        if _count(c.get("rows")):
            flagged = True
            ex = _example((c.get("examples") or [None])[0])
            excess = _num(c.get("excess"))
            lines.append(FINDING_WORDS["ceiling"].format(
                rows=f"{_count(c['rows']):,}", which=which, bounds=words(declared if isinstance(declared, dict) else {}),
                excess=_money(excess) if excess is not None else "?", share=_pct(c.get("share_of_positive_profit")))
                + (", " + FINDING_WORDS["eg"].format(example=ex) if ex else ""))
            short.append(FINDING_WORDS["short_ceiling"].format(rows=f"{_count(c['rows']):,}"))
        sales = ((s.get("sales") or {}).get("implausible_price") if isinstance(s.get("sales"), dict) else None) or {}
        if isinstance(sales, dict) and _count(sales.get("rows")):
            flagged = True
            ex = _example((sales.get("examples") or [None])[0])
            numeric = isinstance((declared or {}).get("max_unit_proceeds") if isinstance(declared, dict) else None,
                                 (int, float))
            lines.append(FINDING_WORDS["sales"].format(
                rows=f"{_count(sales['rows']):,}", mult=_num(sales.get("value_multiple")) or 10.0,
                numeric=" or above the declared max_unit_proceeds" if numeric else "")
                + (", " + FINDING_WORDS["eg"].format(example=ex) if ex else ""))
            short.append(FINDING_WORDS["short_sales"].format(rows=f"{_count(sales['rows']):,}"))
        fc = r.get("forecasts") if isinstance(r.get("forecasts"), dict) else None
        byu = [x for x in (r.get("forecasts_by_update") or []) if isinstance(x, dict)] \
            if isinstance(r.get("forecasts_by_update"), list) else []
        if fc is None and byu:
            fc = byu[-1]
        if fc and _count(fc.get("above_ceiling")):
            flagged = True
            excess = _num(fc.get("excess"))
            lines.append(FINDING_WORDS["forecasts"].format(
                n=f"{_count(fc['above_ceiling']):,}", checked=f"{_count(fc.get('checked')):,}",
                excess=_money(excess) if excess is not None else "?",
                action=("P34 capped them" if str(fc.get("action") or "").startswith("capped") else
                        "P34 served them as they are (its checks report)")))
            short.append(FINDING_WORDS["short_forecasts"].format(n=f"{_count(fc['above_ceiling']):,}"))
        top = _num(labels.get("top_0_1pct_share"))
        if top is not None and top >= CONCENTRATION_NOTE:
            lines.append(FINDING_WORDS["concentration"].format(share=_pct(top)))
        for p in [*(s.get("problems") or []), *(r.get("problems") or [])]:
            if isinstance(p, str) and p.strip():
                text = FINDING_WORDS["problem"].format(problem=" ".join(p.split()))
                if text not in lines:
                    lines.append(text)
        enf = labels.get("enforced") if isinstance(labels.get("enforced"), dict) else {}
        if flagged and (_count(enf.get("censored")) or _count(enf.get("capped"))):
            lines.append(FINDING_WORDS["enforced"].format(censored=f"{_count(enf.get('censored')):,}",
                                                          capped=f"{_count(enf.get('capped')):,}"))
        elif flagged and mode == "report":
            lines.append(FINDING_WORDS["report"])
        if not lines:
            return {"mode": mode, "lines": [], "short": "", "flagged": False}
        return {"mode": mode, "lines": lines, "flagged": flagged,
                "short": FINDING_WORDS["short"].format(what=", ".join(short)) if short else ""}
    except Exception:
        return None


FIT_COLS = ("CASE WHEN json_valid(request) THEN json_extract(request, '$.parse_report.plausibility') END p34_plaus_sent, "
            "CASE WHEN json_valid(result) THEN json_extract(result, '$.plausibility') END p34_plaus_result")


def fit_findings(f: dict | None) -> dict | None:
    """findings() of a fits row read with FIT_COLS (attempts) — None without them."""
    if not f:
        return None
    return findings(f.get("p34_plaus_sent"), f.get("p34_plaus_result"))


def latest_findings(b: dict) -> dict | None:
    try:
        f = db.q1(f"SELECT id, submitted_at, {FIT_COLS} FROM fits WHERE business_id=? AND engine='p34' "
                  "ORDER BY submitted_at DESC LIMIT 1", (b["id"],))
        got = fit_findings(f)
        return {**got, "at": f.get("submitted_at"), "fit": f.get("id")} if got else None
    except Exception:
        return None



def _cmd_show(ctx, body):
    from .agent_api import _b
    return robot_view(_b(ctx))


def _cmd_check(ctx, body):
    from .agent_api import Bad
    try:
        return robot_check((body or {}).get("bounds") if isinstance(body, dict) else None)
    except Invalid as e:
        raise Bad(e.errors) from None


def _cmd_set(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["run"])
    body = body if isinstance(body, dict) else {}
    try:
        out = robot_set(b, body.get("bounds"), why=body.get("why"), run_id=ctx.get("run_id"),
                        by=str(ctx.get("who") or "the robot"))
    except Invalid as e:
        _emit(ctx, "error", "outcome bounds rejected:\n" + "\n".join(e.errors[:20]))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"outcome bounds {out['status']}: {words(out['values'])}")
    return out


COMMANDS = ("instrument_bounds", "instrument_bounds_check", "instrument_bounds_set")
WRITE_COMMANDS = ("instrument_bounds_set",)


def register_agent_commands() -> None:
    """`hcb instrument bounds [check | set]` (app.py calls it once)."""
    from .agent_api import handler
    for name, fn in zip(COMMANDS, (_cmd_show, _cmd_check, _cmd_set), strict=True):
        handler(name)(fn)
