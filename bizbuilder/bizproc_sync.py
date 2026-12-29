from __future__ import annotations

import hashlib
import json
import math
import re
import time
from typing import Any, Callable, Iterator

from . import bizproc, db, events, vault

UNKNOWN = "unknown"
NONE = "none"
TABS = {"instrument": "instrument", "costs": "costs", "scheme": "market", "market": "market",
        "description": "market", "pipeline": "data", "risk": "risk", "exit": "execute"}
SOURCES = tuple(TABS)
LEDGER = "positions"
HINTS = ("description",)
COSTS_LEFT_OUT = ("data", "customer_acquisition")
JUDGED_KEPT = 100
WHY_MIN, WHY_MAX = 10, 1000
FEE_SLACK, FEE_SLACK_MIN = 0.05, 0.01
MEASURED_MIN = 3
DAYS_SLACK = 0.25
DAY = 86400.0

OPERATIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "repair": ((), r"repair|refurbish|restor|recondition|fix(?!ed)"),
    "test": (("inspect",), r"test|inspect|check"),
    "grade": ((), r"grad(?:e|ing)|certif|authenticat"),
    "repack": ((), r"pack|repack|label"),
    "split": ((), r"split|break|unbundl|singles|sort"),
    "assemble": ((), r"assembl|kit|bundl|basket|combin"),
    "customize": ((), r"custom(?!er|s\b)|engrav|personali"),
    "blend": ((), r"blend|mix"),
    "produce": ((), r"produc(?!t)|manufactur|creat|make"),
    "move": (("transit", "transfer", "digital_transfer", "receive"), r"mov|ship|transfer|deliver"),
    "deliver": (("transit", "transfer", "digital_transfer"), r"deliver|ship|hand over|send|transfer"),
    "negotiate": (("negotiate",), r"negotiat|offer|agree"),
}

WORDS = {
    "label": {"instrument": "Instrument", "costs": "Cost structure", "scheme": "Scheme", "market": "Market",
              "description": "Business description", "pipeline": "Pipeline", "risk": "Risk", "exit": "Exit plan",
              LEDGER: "Positions"},
    "same": "Nothing changed since the process was last checked against it.",
    "changed": "It changed after the process was last checked against it.",
    "hint": "Its text changed after the process was last checked. Usually nothing in the process depends on it.",
    "unread": "It could not be read just now.",
    "none": "Nothing is recorded there yet.",
    "more": "{what} (and {n} more)",
    "check": {
        "lead_h": "The units can be listed {lead} after the purchase, and the instrument closes the position after "
                  "{h}: no time is left to sell.",
        "days_h": "A usual unit is sold {total} after the purchase, and the instrument closes the position after {h}.",
        "days_h_short": "The steps after the sale take {total}, and the instrument closes the position after {h}.",
        "days_timing": "The units can be listed {lead} after the purchase; the pipeline check says the first sale is "
                       "possible after {early}.",
        "days_scheme": "The units can be listed {lead} after the purchase; the scheme's timeline says {said}.",
        "order": "The process {ours}, and the instrument {its}.",
        "sell_first": "sells before it buys",
        "buy_first": "buys before it sells",
        "operation": "The instrument's route has the operation “{op}”, and none of the process's {n} steps does it.",
        "partner_fee": "{name} charges {fee} a unit ({source}); the cost structure says {rows}.",
        "measured_fee": "{name} charged {fee} a unit over the last {n} portfolios; the cost structure says {said}.",
        "no_cost": "“{step}” costs money each time, and it names none of the {n} rows of the cost structure.",
        "cost_row_gone": "“{step}” names the cost row {rows}, which the cost structure does not have.",
        "party": "{name} carries out “{step}”, and the scheme does not name it among its {n} parties.",
        "scheme_step": "“{step}” belongs to step {n} of the scheme, which has {have} steps.",
        "capacity": "“{step}”: {name} can carry {capacity} units a day, and {need} are needed.",
        "capacity_why": "“{step}”: {why}",
        "branch": "“{step}” is only for some units, and nothing ever sends units there: this app does “{before}” itself "
                  "and sends every unit on to “{next}”. Make one step of the two.",
        "closed_units": "Portfolio #{tid}: the ledger has no open unit of “{line}”{more}, and {qty} are still at "
                        "“{step}”.",
        "more": " and {n} more",
    },
    "fact": {"stated": "it says so", "documented": "its public page", "measured": "measured"},
    "no_code": "no finding “{code}” is open: {codes}",
    "no_codes": "no finding is open now",
    "why": f"why: say in {WHY_MIN} to {WHY_MAX} characters what you checked and why it is right as it is",
    "secret": "why: it holds a password, key or token. Write it without the secret.",
}



def _fp(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _plain(v: Any) -> str:
    """A name as it is compared: its case and spaces aside."""
    return " ".join(str(v or "").split()).casefold()


def _instrument(b: dict) -> str:
    from . import execution, instrument
    ex = instrument.exit_policy_of(b)
    return execution._pol_fp_live(ex) if ex else NONE


def _costs(b: dict) -> str:
    from . import cost_structure
    v = cost_structure.current(b["id"])
    if not v:
        return NONE
    return _fp(sorted([str(r.get("id")), _plain(r.get("component")), _plain(r.get("value")), r.get("kind") or ""]
                      for r in v["rows"] if r.get("kind") not in COSTS_LEFT_OUT))


def _scheme(b: dict) -> str:
    from . import business_change, scheme
    v = scheme.latest(b["id"])
    if not v:
        return NONE
    steps = [[s.get("n"), _plain(s.get("party")), s.get("side"), s.get("role"), business_change._host(s.get("url")),
              s.get("who"), s.get("next_n")] for s in v["doc"].get("steps") or []]
    tl = v["doc"].get("timeline") or {}
    phases = [{k: x for k, x in p.items() if k not in ("label", "note")} for p in tl.get("phases") or []]
    return _fp([steps, tl.get("cycle"), phases])


def _market(b: dict) -> str:
    """The market and where it is traded."""
    from . import business_change, markets
    mid = b.get("market_id") or ""
    if mid.startswith("byom-"):
        r = db.q1("SELECT * FROM byom_markets WHERE id=?", (mid,))
        m = markets.byom_market(r) if r else None
    else:
        m = markets.cached(mid)
    if m is None:
        return UNKNOWN
    ex = m.get("execution") if isinstance(m.get("execution"), dict) else {}
    ob = m.get("orderbook") if isinstance(m.get("orderbook"), dict) else {}
    return _fp([mid, ex.get("kind"), business_change._host(ex.get("url")), ob.get("provider"),
                sorted(str(x) for x in ob.get("markets") or [])])


def _description(b: dict) -> str:
    from . import descriptions
    r = descriptions.current(b["id"])
    return _fp(" ".join(str(r["text"] or "").split())) if r else NONE


def _timing(b: dict) -> dict | None:
    """The first and the last exit the pipeline check declares: {early, late, unit} — in T, with the hours one T is (None when nobody says so)."""
    from . import applicability
    t = (applicability.latest(b["id"], "pipeline") or {}).get("timing") or {}
    early, late = bizproc._num(t.get("earliest_exit_T")), bizproc._num(t.get("latest_exit_T"))
    if early is None or late is None:
        return None
    hours = bizproc._num(t.get("t_unit_hours"))
    if not hours or hours <= 0:
        plain = applicability._unit_hours(b)
        hours = plain[0] if plain and plain[0] == plain[1] else None
    return {"early": early, "late": late, "unit": hours}


def _pipeline(b: dict) -> str:
    from . import datastream
    tables = datastream.tables(b["folder"]) if b.get("folder") else {}
    if tables is None:
        return UNKNOWN
    names = sorted(r["name"] for r in db.q("SELECT name FROM collectors WHERE business_id=?", (b["id"],)))
    timing = _timing(b)
    if not tables and not names and not timing:
        return NONE
    return _fp([datastream.fingerprint(tables), names, timing])


def _risk(b: dict) -> str:
    """How much is bought: the size rule, the limits on it and the portfolio budget."""
    from . import risk
    lv = risk.levers(b)
    limits = lv.get("limits") or {}
    return _fp([lv.get("size"), {k: limits.get(k) for k in ("size_rule", "size_n", "budget")},
                b.get("portfolio_budget")])


def _exit(b: dict) -> str:
    from . import execution
    plan = execution.active_plan(b["id"])
    return _fp(["plan", execution._pol_fp_live(plan.get("policy"))]) if plan else NONE


_READERS: dict[str, Callable[[dict], str]] = {
    "instrument": _instrument, "costs": _costs, "scheme": _scheme, "market": _market, "description": _description,
    "pipeline": _pipeline, "risk": _risk, "exit": _exit}


def basis(b: dict) -> dict[str, str]:
    """{source: fingerprint} of what the process is written on, as it is now (SOURCES; UNKNOWN, NONE)."""
    out = {}
    for k in SOURCES:
        try:
            out[k] = _READERS[k](b) or UNKNOWN
        except Exception:
            out[k] = UNKNOWN
    return out


def _sync(bid: str) -> dict:
    s = bizproc._state_row(bid)["sync"]
    return s if isinstance(s, dict) else {}


def looked(b: dict, *, by: str = "", run_id: str | None = None) -> None:
    """A robot looked at every source as it is now (or wrote the process on them)."""
    now_is = basis(b)
    with bizproc._lock:
        s = _sync(b["id"])
        was = s.get("basis") or {}
        s.update(basis={k: v if v != UNKNOWN else was.get(k, UNKNOWN) for k, v in now_is.items()}, at=time.time(),
                 by=by, run_id=run_id)
        bizproc.write_state(b["id"], sync=s)
    events.state(b["id"], bizproc.SIGNAL)


def _moved(was: dict, now_is: dict) -> list[str]:
    return [k for k in SOURCES if k in was and UNKNOWN not in (was[k], now_is.get(k, UNKNOWN)) and was[k] != now_is[k]]


def changed(b: dict) -> list[str]:
    """The sources whose contents changed since a robot last looked, in SOURCES' order."""
    return [k for k in _moved(_sync(b["id"]).get("basis") or {}, basis(b)) if k not in HINTS]



def _span(doc: dict) -> dict | None:
    steps, sell_first = doc["steps"], doc["order"] == "sell_first"
    start = next((s for s in steps if s["kind"] == ("sell" if sell_first else "buy")), None)
    if not start:
        return None
    done: dict[str, float] = {}
    whole: dict[str, bool] = {}
    before: dict[str, tuple[float, bool]] = {}
    said = False
    for s in steps:
        ways = [k for k in s["after"] if k in done]
        if s is not start and not ways:
            continue
        at, full = max((done[k] for k in ways), default=0.0), all(whole[k] for k in ways)
        takes = s["days"].get("typical", s["days"].get("max"))
        counts = s["required"] and s["per"] not in ("once", "period")
        said = said or (counts and takes is not None)
        before[s["key"]] = (at, full)
        done[s["key"]] = at + (takes or 0.0 if counts else 0.0)
        whole[s["key"]] = full and (takes is not None or not counts)
    if not said:
        return None
    if sell_first:
        ends = [done[s["key"]] for s in steps if s["key"] in done and s["kind"] not in (
            "settle", "returns", "liquidate", "write_off")]
        return {"lead": None, "total": max(ends), "whole": False}
    sells = next((s for s in steps if s["kind"] == "sell" and s["key"] in done), None)
    listed = next((s for s in steps if s["sellable_from"] and s["key"] in done), sells)
    if not sells or not listed:
        return None
    return {"lead": before[listed["key"]][0], "total": done[sells["key"]], "whole": before[listed["key"]][1]}


def _days(d: float) -> str:
    if d >= 1:
        n = f"{d:.1f}".rstrip("0").rstrip(".")
        return f"{n} day" + ("" if n == "1" else "s")
    from . import timeline
    return timeline.human(round(d * DAY)) if d > 0 else "0 days"


def _apart(a: float, b: float, unit: float) -> bool:
    """Two estimates of one wait, in days, disagree: by more than one unit of the clock and DAYS_SLACK."""
    return abs(a - b) > max(unit, DAYS_SLACK * max(abs(a), abs(b))) + 1e-9



class _Desk:
    """What the checks read, read once."""

    def __init__(self, b: dict, v: dict):
        from . import cost_structure, scheme, timeline
        self.b, self.bid, self.steps = b, b["id"], v["doc"]["steps"]
        self.doc = v["doc"]
        self.rows, self.partners = bizproc.step_rows(self.bid), bizproc.partner_rows(self.bid)
        self.costs = cost_structure.current(self.bid)
        self.scheme = scheme.latest(self.bid)
        self.route = timeline.instrument_of(b)
        self.span = _span(self.doc)

    def partner(self, step: dict) -> dict | None:
        p = self.partners.get((self.rows.get(step["key"]) or {}).get("partner_id") or 0)
        return p if p and p["status"] not in ("refused", "dropped") else None

    def cost_rows(self, ids: list[str]) -> list[dict]:
        return [r for r in (self.costs or {}).get("rows") or [] if r.get("id") in ids]


def _found(code: str, source: str, what: str, *, on: Any = None, tab: str = "", step: str = "",
           partner_id: int | None = None) -> dict:
    """One finding."""
    return {"code": code, "source": source, "what": what, "step": step, "partner_id": partner_id, "tab": tab,
            "on": _fp(on)}


def _check_days(d: _Desk) -> Iterator[dict]:
    w, span, short = WORDS["check"], d.span, d.doc["order"] == "sell_first"
    route = d.route
    if route and route["short"] != short:
        yield _found("order", "instrument", w["order"].format(
            ours=w["sell_first" if short else "buy_first"], its=w["sell_first" if route["short"] else "buy_first"]),
            on=d.doc["order"])
    h = route["h"] / DAY if route and route.get("h") else None
    if not span or not h:
        return
    lead, total = span["lead"], span["total"]
    if lead is not None and lead >= h:
        yield _found("lead_h", "instrument", w["lead_h"].format(lead=_days(lead), h=_days(h)), on=[lead, h])
    elif total > h + 1e-9:
        yield _found("days_h", "instrument", w["days_h" if lead is not None else "days_h_short"].format(
            total=_days(total), h=_days(h)), on=[total, h])


def _check_timing(d: _Desk) -> Iterator[dict]:
    t = _timing(d.b)
    lead = d.span["lead"] if d.span else None
    if lead is None or not t or not t["unit"]:
        return
    unit = t["unit"] / 24.0
    early = t["early"] * unit
    if _apart(lead, early, unit) and (d.span["whole"] or lead > early):
        yield _found("days_timing", "pipeline", WORDS["check"]["days_timing"].format(
            lead=_days(lead), early=_days(early)), tab="market", on=[lead, early])


def _check_scheme(d: _Desk) -> Iterator[dict]:
    from . import business_change, timeline
    if not d.scheme:
        return
    w, parties = WORDS["check"], d.scheme["doc"].get("steps") or []
    tl = d.scheme["doc"].get("timeline")
    lead = d.span["lead"] if d.span else None
    if isinstance(tl, dict) and tl.get("cycle") != "short" and lead is not None:
        said = (timeline.facts(tl)["lead"] or 0.0) / DAY
        if _apart(lead, said, 1.0) and (d.span["whole"] or lead > said):
            yield _found("days_scheme", "scheme", w["days_scheme"].format(lead=_days(lead), said=_days(said)),
                         on=[lead, said])
    ns = {p.get("n") for p in parties}
    told: set[int] = set()
    for s in d.steps:
        if s["scheme_n"] is not None and s["scheme_n"] not in ns:
            yield _found(f"scheme_step:{s['key']}", "scheme", w["scheme_step"].format(
                step=s["title"], n=s["scheme_n"], have=len(parties)), step=s["key"], on=s["scheme_n"])
        p = d.partner(s)
        if p and p["id"] not in told:
            told.add(p["id"])
            url = p["site"] or p["contact"].get("url")
            if business_change.scheme_step({"url": url, "name": p["name"]}, parties) is None:
                yield _found(f"party:{p['id']}", "scheme", w["party"].format(
                    name=_name(p), step=s["title"], n=len(parties)), step=s["key"], partner_id=p["id"],
                    on=[p["name"], url])


_AMOUNT = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\d.,]*\s*%)(?![\d.,]*(?!usd|eur|gbp)[a-z])", re.I)


def _amounts(text: Any) -> list[float]:
    return [float(a.replace(",", "") + (c or "")) for a, c in _AMOUNT.findall(str(text or ""))]


def _agrees(fee: float, rows: list[dict]) -> bool | None:
    """Whether the rows say this fee: one of their amounts, or their first amounts together."""
    said = [a for a in (_amounts(r.get("value")) for r in rows) if a]
    if not said:
        return None
    near = max(FEE_SLACK_MIN, FEE_SLACK * abs(fee)) + 1e-9
    return any(abs(fee - x) <= near for a in said for x in a) or abs(fee - sum(a[0] for a in said)) <= near


def _rows_say(rows: list[dict]) -> str:
    return "; ".join(f"“{bizproc._text(r.get('component'), 60)}: {bizproc._text(r.get('value'), 100)}”"
                     for r in rows[:3])


def _name(p: dict) -> str:
    return vault.redact(bizproc._text(p["name"], 80))


def _money(v: float, unit: Any = "") -> str:
    n = f"{v:,.4f}".rstrip("0").rstrip(".") if v < 1 else f"{v:,.2f}"
    return " ".join(x for x in (n, str(unit or "").split("/")[0].strip()) if x)


def _count(v: float) -> str:
    return f"{v:,.1f}".removesuffix(".0")


def _fee_of(p: dict) -> tuple[float, str, str] | None:
    """What the partner charges a unit as a fact: (value, its unit, its source)."""
    f = p["facts"].get("fee_unit")
    v = bizproc._num(f.get("value")) if isinstance(f, dict) else None
    return (v, str(f.get("unit") or ""), str(f.get("source") or "")) if v is not None and v >= 0 else None


def _check_costs(d: _Desk) -> Iterator[dict]:
    if not d.costs:
        return
    w, have = WORDS["check"], {r.get("id") for r in d.costs["rows"]}
    linked: dict[int, list[str]] = {}
    for s in d.steps:
        gone = [x for x in s["cost_rows"] if x not in have]
        p = d.partner(s)
        if gone:
            yield _found(f"cost_row_gone:{s['key']}", "costs", w["cost_row_gone"].format(
                step=s["title"], rows=", ".join(gone)), step=s["key"], on=gone)
        elif not s["cost_rows"] and (s["spends"] or (p and (_fee_of(p) or (0,))[0] > 0)):
            yield _found(f"no_cost:{s['key']}", "costs", w["no_cost"].format(step=s["title"], n=len(have)),
                         step=s["key"], on=s["spends"])
        if p:
            linked.setdefault(p["id"], []).extend(s["cost_rows"])
    for pid, ids in linked.items():
        p, rows = d.partners[pid], d.cost_rows(ids)
        fee = _fee_of(p)
        if fee and _agrees(fee[0], rows) is False:
            yield _found(f"partner_fee:{pid}", "costs", w["partner_fee"].format(
                name=_name(p), fee=_money(fee[0], fee[1]), source=WORDS["fact"].get(fee[2], fee[2] or "a fact"),
                rows=_rows_say(rows)), partner_id=pid, on=fee[0])


def _check_capacity(d: _Desk) -> Iterator[dict]:
    from . import bizproc_partner
    w = WORDS["check"]
    load = bizproc_partner.design_load(d.b) if any(d.partner(s) for s in d.steps) else None
    for s in d.steps:
        p = d.partner(s)
        if not p:
            continue
        fit = bizproc_partner.fit(d.b, s, p, load)
        if fit.get("state") != "short":
            continue
        cap, need = bizproc._num(fit.get("capacity")), bizproc._num(fit.get("need"))
        what = (w["capacity"].format(step=s["title"], name=_name(p), capacity=_count(cap), need=_count(need))
                if cap is not None and need is not None else
                w["capacity_why"].format(step=s["title"], why=fit.get("why") or _name(p)))
        yield _found(f"capacity:{s['key']}", "risk", what, tab="execute", step=s["key"], partner_id=p["id"], on=cap)


def _check_operations(d: _Desk) -> Iterator[dict]:
    for op in (d.route or {}).get("ops") or []:
        if op not in OPERATIONS:
            continue
        kinds, words = OPERATIONS[op]
        rx = re.compile(rf"\b(?:{words})", re.I)
        if not any(s["kind"] in kinds or rx.search(" ".join((s["key"].replace("_", " "), s["title"], s["what"],
                                                             (s["needs"] or {}).get("service", ""))))
                   for s in d.steps):
            yield _found(f"operation:{op}", "instrument", WORDS["check"]["operation"].format(op=op, n=len(d.steps)),
                         on=[s["key"] for s in d.steps])


def _check_branches(d: _Desk) -> Iterator[dict]:
    """A branch only some units take, behind steps the app does itself: those send every unit to the next required step, so its code would never see one, and what it should notice is noticed by nobody."""
    steps = [s for s in d.steps if s["per"] not in ("once", "period")]
    for i, s in enumerate(steps):
        before = [x for x in steps[:i] if x["key"] in s["after"]]
        if s["required"] or not before or any(
                x["kind"] not in ("buy", "pay", "list") or (d.rows.get(x["key"]) or {}).get("mode") != "app"
                for x in before):
            continue
        on = next((x for x in steps[steps.index(before[-1]) + 1:] if x["required"]), None)
        if on and on["kind"] == s["kind"]:
            yield _found(f"branch:{s['key']}", "scheme", WORDS["check"]["branch"].format(
                step=s["title"], before=before[-1]["title"], next=on["title"]), tab="execute", step=s["key"],
                on=[s["after"], on["key"]])


def _check_ledger(d: _Desk) -> Iterator[dict]:
    """Units the process still has before the sale, of a line whose every position the ledger closed: they were lost, or the source stopped listing them because they moved on."""
    from . import bizproc_flow, ledger
    titles: dict[str, str] = {}
    for s in d.steps:
        if s["kind"] in ("list", "sell"):
            break
        titles[s["key"]] = s["title"]
    flows = db.q("SELECT id, trade_id FROM bizproc_flows WHERE business_id=? AND status='open' ORDER BY id", (d.bid,))
    if not flows:
        return
    alive: dict[int, dict[str, bool]] = {}
    for p in db.q("SELECT trade_id, key, status, gone_at FROM positions WHERE business_id=? AND trade_id IN "
                  "(SELECT trade_id FROM bizproc_flows WHERE business_id=? AND status='open')", (d.bid, d.bid)):
        of, k = alive.setdefault(p["trade_id"], {}), str(p["key"] or "")
        of[k] = of.get(k, False) or (p["status"] in ledger.LIVE and not p["gone_at"])
    units = bizproc_flow.open_balances(d.bid)
    for f in flows:
        live = alive.get(f["trade_id"]) or {}
        if not live or all(live.values()):
            continue
        left = [(line, step, qty) for line, at in sorted((units.get(f["id"]) or {}).items())
                if live.get(line) is False for step, qty in at.items() if step in titles and qty > 1e-9]
        if not left:
            continue
        line, step, _ = left[0]
        lines = db.jload((db.q1("SELECT lines FROM trades WHERE id=?", (f["trade_id"],)) or {}).get("lines"), []) or []
        title = next((x.get("title") for x in lines if isinstance(x, dict) and str(x.get("key")) == line), "") or line
        w, n = WORDS["check"], len({x[0] for x in left}) - 1
        what = w["closed_units"].format(
            tid=f["trade_id"], line=vault.redact(bizproc._text(title, 80)), more=w["more"].format(n=n) if n else "",
            qty=_count(sum(x[2] for x in left)), step=titles[step])
        yield _found(f"closed_units:{f['id']}", LEDGER, what, step=step, on=left)


def _check_measured(d: _Desk) -> Iterator[dict]:
    """What the partners really charged (bizproc_money) against the cost rows of the step."""
    from . import bizproc_money
    if not d.costs:
        return
    for m in bizproc_money.measured_fees(d.b) or []:
        s = next((x for x in d.steps if x["key"] == m.get("step")), None)
        p = d.partners.get(m.get("partner_id") or 0)
        fee = bizproc._num(m.get("fee_unit"))
        rows = d.cost_rows(s["cost_rows"]) if s else []
        if not p or fee is None or (m.get("portfolios") or 0) < MEASURED_MIN or _agrees(fee, rows) is not False:
            continue
        yield _found(f"measured_fee:{p['id']}:{s['key']}", "costs", WORDS["check"]["measured_fee"].format(
            name=_name(p), fee=_money(fee, m.get("currency")), n=m.get("portfolios"), said=_rows_say(rows)),
            step=s["key"], partner_id=p["id"], on=round(math.log(fee, 1.25)) if fee > 0 else 0)


_CHECKS: tuple[tuple[str, Callable[[_Desk], Iterator[dict]]], ...] = (
    ("instrument", _check_days), ("pipeline", _check_timing), ("scheme", _check_scheme), ("costs", _check_costs),
    ("costs", _check_measured), ("risk", _check_capacity), ("instrument", _check_operations), ("scheme", _check_branches),
    (LEDGER, _check_ledger))


def _waits_for_member(b: dict) -> set[str]:
    """The sources whose existing discrepancy question is open: the member decides there, no robot is needed."""
    from . import cost_structure, instrument
    out = set()
    for source, m in (("costs", cost_structure), ("instrument", instrument)):
        try:
            if m.discrepancy_of(b):
                out.add(source)
        except Exception:
            pass
    return out


def _run(b: dict) -> tuple[list[dict], set[str]]:
    """(every finding as it is now, the sources that could not be compared)."""
    v = bizproc.current(b["id"])
    if not v:
        return [], set()
    try:
        desk = _Desk(b, v)
    except Exception:
        return [], set(SOURCES)
    out: list[dict] = []
    unread: set[str] = set()
    for source, check in _CHECKS:
        try:
            out += list(check(desk))
        except Exception:
            unread.add(source)
    member = _waits_for_member(b) if out else set()
    for f in out:
        f["who"] = "member" if f["source"] in member else "robot"
        f["link"] = f"#/b/{b['id']}/{f.pop('tab') or TABS.get(f['source'], f['source'])}"
    fees = {f["partner_id"]: f["link"] for f in out if f["who"] == "member" and f["code"].startswith("partner_fee:")}
    for f in out:
        if f["code"].startswith("party:") and f["partner_id"] in fees:
            f.update(who="member", link=fees[f["partner_id"]])
    return out, unread


def _quiet(f: dict, j: dict | None, now_is: dict) -> bool:
    """The finding was judged right, and nothing it was judged on changed since."""
    if not j or j.get("on") != f["on"]:
        return False
    return not _moved(j.get("basis") or {}, now_is)


def _split(b: dict) -> tuple[list[dict], list[dict], set[str], dict]:
    """(the open findings, the judged ones with their judgement, the sources not compared, the basis now)."""
    found, unread = _run(b)
    now_is, marks = basis(b), _sync(b["id"]).get("judged") or {}
    still, quiet = [], []
    for f in found:
        j = marks.get(f["code"])
        if _quiet(f, j, now_is):
            quiet.append({**f, **{k: j.get(k) for k in ("why", "by", "at")}})
        else:
            still.append(f)
    return still, quiet, unread, now_is


def _said(f: dict) -> dict:
    return {k: f[k] for k in ("code", "source", "what", "who", "link", "step", "partner_id")}


def checks(b: dict) -> list[dict]:
    """What disagrees now and nobody judged right: [{code, source, what, who: robot | member, link, step, partner_id}]."""
    try:
        return [_said(f) for f in _split(b)[0]]
    except Exception as e:
        events.emit("error", f"the process could not be compared with the business: {e}", business_id=b.get("id"))
        return []


def judged(b: dict, code: str, why: str, by: str, run_id: str | None = None) -> dict:
    """A robot looked at a finding and it is right as it is: it stays quiet until a source it was judged on, or the process's own side of it, changes."""
    from . import secretscan
    found, _ = _run(b)
    f = next((x for x in found if x["code"] == code), None)
    why = bizproc._text(why, WHY_MAX + 1)
    errs = []
    if not f:
        errs.append(WORDS["no_code"].format(code=bizproc._text(code, 80), codes=", ".join(x["code"] for x in found) or
                                            WORDS["no_codes"]))
    if not WHY_MIN <= len(why) <= WHY_MAX:
        errs.append(WORDS["why"])
    if secretscan.find(why):
        errs.append(WORDS["secret"])
    if errs:
        raise bizproc.Invalid(errs)
    now_is = basis(b)
    mark = {"why": why, "by": by, "run_id": run_id, "at": time.time(), "on": f["on"],
            "basis": {k: x for k, x in now_is.items() if k == f["source"]}}
    with bizproc._lock:
        s = _sync(b["id"])
        marks = {**(s.get("judged") or {}), code: mark}
        s["judged"] = dict(sorted(marks.items(), key=lambda x: x[1].get("at") or 0)[-JUDGED_KEPT:])
        bizproc.write_state(b["id"], sync=s)
    bizproc.note(b["id"], "sync", f"{f['what']} Judged right as it is: {why}", step=f["step"], ok=True, run_id=run_id)
    events.state(b["id"], bizproc.SIGNAL)
    return {"code": code, "what": f["what"], "why": why, "by": by, "at": mark["at"]}



def view(b: dict) -> dict:
    """The tab's `sync`: {in_sync, at, by, sources: [{key, label, state: same | changed | differs, what, who, link, unread}], checks: [as `checks`], judged: [{code, what, why, by, at}]}."""
    empty = {"in_sync": None, "at": None, "by": "", "sources": [], "checks": [], "judged": []}
    try:
        bid = b["id"]
        if not bizproc.current(bid):
            return empty
        s = _sync(bid)
        found, quiet, unread, now_is = _split(b)
        moved = _moved(s.get("basis") or {}, now_is)
        rows = []
        for k in (*SOURCES, LEDGER):
            mine = [f for f in found if f["source"] == k]
            lost = k in unread or now_is.get(k) == UNKNOWN
            if mine:
                state, what = "differs", mine[0]["what"]
                if len(mine) > 1:
                    what = WORDS["more"].format(what=what, n=len(mine) - 1)
            elif k in moved:
                state, what = "changed", WORDS["hint" if k in HINTS else "changed"]
            elif k == LEDGER and not lost:
                continue
            else:
                state, what = "same", WORDS["unread" if lost else "none" if now_is.get(k) == NONE else "same"]
            rows.append({"key": k, "label": WORDS["label"][k], "state": state, "what": what, "unread": lost,
                         "who": mine[0]["who"] if mine else "robot" if state == "changed" and k not in HINTS else "",
                         "link": mine[0]["link"] if mine else f"#/b/{bid}/{TABS.get(k, k)}"})
        return {"in_sync": not found and not [k for k in moved if k not in HINTS], "at": s.get("at"),
                "by": s.get("by") or "", "sources": rows, "checks": [_said(f) for f in found],
                "judged": [{k: f[k] for k in ("code", "what", "why", "by", "at")} for f in quiet]}
    except Exception as e:
        events.emit("error", f"the process could not be compared with the business: {e}", business_id=b.get("id"))
        return empty
