from __future__ import annotations

import math
import re
import statistics
import time
import unicodedata
from typing import Any

from . import bizproc, caller, db, events, secretscan, vault

DAY = 86400.0
WINDOW_DAYS = 90
WINDOW_MIN_DAYS = 30
SELECTED_MAX = 20
MEASURE_MIN = 2
MONTH_DAYS = 30.0
STALE_S = 90 * DAY
MONEY_RATE_YEAR = 0.15
BRIEF_MAX = 20000
TASK_REF = "partner:"
TASK_CATEGORY = "registration"

IN_USE = ("chosen", "setup", "checking", "live")
CLOSED = ("refused", "dropped")
SOURCES = ("stated", "documented", "measured")
SPENT = ("allowed", "sent", "confirmed", "unknown")
PARTNER_FIELDS = ("name", "kind", "site", "contact", "location", "steps", "facts", "legs", "why", "vault")
CONTACT_FIELDS = ("email", "url", "phone", "person")
FACT_FIELDS = ("value", "unit", "source", "evidence", "at")
LEG_FIELDS = ("leg", "cost_unit", "days", "km", "evidence")
TERM_FIELDS = ("max_unit", "max_month", "currency")
LEGS_MAX = 12

FACTS: dict[str, dict[str, str]] = {
    "capacity_per_day": {"type": "per_day", "label": "Units a day", "help": "units of ours it can take a day; measured "
                         "only when it was at its limit, never the most we happened to send"},
    "capacity_per_month": {"type": "per_month", "label": "Units a month", "help": "units of ours it can take a month"},
    "unlimited": {"type": "bool", "label": "No limit", "help": "true when its terms or its size leave no limit that "
                  "matters here; a number recorded beside it wins"},
    "lead_days": {"type": "days", "label": "Usual days", "help": "calendar days it usually takes"},
    "lead_days_max": {"type": "days", "label": "Longest days", "help": "calendar days it takes at most"},
    "min_units": {"type": "units", "label": "Smallest order", "help": "the fewest units it takes at a time"},
    "min_monthly": {"type": "money", "label": "Least monthly bill", "help": "the least it bills in a month, all fees "
                    "together"},
    "fee_unit": {"type": "money", "label": "Fee a unit", "help": "all it charges for one unit in the steps it carries"},
    "fee_fixed_month": {"type": "money", "label": "Fixed monthly fee", "help": "what it charges each month whatever "
                        "the volume"},
    "accepts": {"type": "list", "label": "Takes", "help": "the goods it takes, a list of short names"},
    "refuses": {"type": "list", "label": "Does not take", "help": "the goods it refuses, a list of short names"},
    "api": {"type": "text", "label": "API", "help": "its API: the documentation's address, or what it can do"},
    "mail": {"type": "text", "label": "Orders by mail", "help": "how orders are sent to it by mail"},
    "terms_days": {"type": "days", "label": "Days to pay", "help": "days until its bill is due"},
    "fees_from_sales": {"type": "bool", "label": "Fees out of your sales", "help": "true when it takes its fees out of "
                        "the sales money it holds for you, as most marketplaces do: the app books them as paid (a "
                        "credit it put there already is reported as settled). false when it sends a bill that somebody "
                        "has to pay"},
    "statement_days": {"type": "days", "label": "Days between statements", "help": "how often it sends a statement"},
    "insured_limit": {"type": "money", "label": "Insured up to", "help": "what it pays at most for goods it loses"},
    "countries": {"type": "list", "label": "Countries", "help": "the countries it works in"},
}
_UNITS = {"per_day": (re.compile(r"^(units?|items?|pieces?|pcs)(\s*(/|a|per)\s*day)?$", re.I), "units/day"),
          "per_month": (re.compile(r"^(units?|items?|pieces?|pcs)(\s*(/|a|per)\s*month)?$", re.I), "units/month"),
          "units": (re.compile(r"^(units?|items?|pieces?|pcs)$", re.I), "units"),
          "days": (re.compile(r"^(calendar )?days?$", re.I), "days")}
_MONEY_PER = {"fee_unit": "unit", "fee_fixed_month": "month", "min_monthly": "month", "insured_limit": ""}
_CURRENCY = re.compile(r"^[A-Z][A-Z0-9]{2,7}$")
_EMAIL = re.compile(r"^[^@\s<>,;:\"()]+@[^@\s<>,;:\"()]+\.[^@\s<>,;:\"().]+$")
_URL = re.compile(r"^https?://[^\s<>\"']+$")

WORDS = {
    "status": {"candidate": "Compared", "chosen": "Chosen", "setup": "Being set up", "checking": "Being checked",
               "live": "Working", "refused": "Not suitable", "dropped": "No longer used"},
    "waits_approval": "Checked, waits for your approval",
    "waits_check": "Waits for the robot's check", "waits_both": "Waits for the robot's check and your approval",
    "task_away": "Being set up; you put its task away",
    "source": {"stated": "they said so", "documented": "from a public page", "measured": "measured on your portfolios"},
    "unknown_partner": "no partner #{id} in this business — list them with `hcb process partner list`",
    "member_only": "only the member may approve a partner and what it may cost",
    "member_closed": "the member stopped using {name}: only the member may bring it back",
    "closed": "{name} is not used ({status}): {why}",
    "carries": "{name} carries {steps}: drop it, or choose another partner for the step first",
    "not_chosen": "{name} is not chosen for any step yet: choose it first",
    "by_hand": "{name} needs no set-up task: a person does each of its steps every time, or it was given up ({steps}). "
               "Write how the person does it in the step's design (`hcb process design STEP`)",
    "evidence": "evidence — say where it comes from: the page's address, or what they wrote and when",
    "why": "why — say it in a sentence",
    "fit": {
        "once": "done once: no volume to carry",
        "ok": "{name} carries {cap}; {need} units a day are needed{lead}",
        "ok_free": "{name} has no limit that matters here{lead}",
        "short": "{name} carries {cap}, about {can} of profit a month; {target} a month takes {need} units a day",
        "short_today": "{name} carries {cap}; {need} units a day are bought already",
        "none": "{name} takes no more units",
        "slow_step": "{name} takes {lead} days; the step allows {limit}",
        "slow_h": "{name} takes {lead} days; the instrument gives {limit} from the purchase to the last sale",
        "capacity_unknown": "how much {name} can carry is not confirmed",
        "load_silent": "{name} carries {cap}, but the portfolios so far do not say what a unit of this business earns: "
                       "ask the robot to work it out",
        "load_unknown": "{name} carries {cap}, but what a unit of this business usually earns is not known yet: the "
                        "first portfolio P34 selects says it",
        "lead_unknown": "how many days {name} takes is not confirmed; the step allows {limit}",
        "lead": ", in {lead} days at most",
        "lead_usual": ", usually in {lead} days",
    },
    "basis": {
        "measured": "{n} portfolios placed in the last {days} days",
        "selected": "the middle size of the last {n} portfolios P34 selected",
        "selected_one": "the size of the one portfolio P34 selected",
        "pace_process": "as often as the process document says",
        "pace_menus": "{n} selected in the last {days} days",
        "process": "the process document: {basis}",
        "process_bare": "the process document",
    },
    "profit": {
        "measured": "what P34 predicted for the {n} portfolios placed in the last {days} days",
        "selected": "the middle one of the last {n} portfolios P34 selected",
        "selected_one": "the one portfolio P34 selected",
    },
    "rank": {
        "refuses": "it does not take “{what}”",
        "accepts_unknown": "whether it takes these goods is not recorded",
        "accepts_other": "it says it takes {what}: confirm that these goods are among them",
        "min_units": "it takes {min} units at least; a portfolio has {has}",
        "min_later": "it takes {min} units at least; a portfolio has {has} now, and about {then} at the profit target: "
                     "ask it for a smaller first order",
        "min_unknown": "it takes {min} units at least, and the size of a portfolio is not known yet",
        "fee_unknown": "its fee a unit is not recorded",
        "leg_unknown": "the cost of “{leg}” is not recorded",
        "legs_unknown": "what the transport to and from it costs is not recorded, and it is for the others",
        "days_unknown": "how many days it takes is not recorded",
        "volume_unknown": "the monthly fees cannot be shared out: the volume is not known yet",
        "currency": "its fees are in {has}, the business counts in {want}: record them in {want}",
        "good": "{cost} a unit in total, {days} days",
    },
    "part": {
        "fee_unit": "Its fee", "fixed": "Share of the monthly fee", "minimum": "Share of the least monthly bill",
        "money": "Cost of money",
        "fixed_words": "{fee} a month over {units} units", "minimum_words": "the bill is at least {fee} a month; "
        "{units} units", "at_target": ", what {target} a month takes",
        "money_words": "{days} days at an assumed {rate:.0%} a year on {cost} a unit",
        "money_unknown": "not counted: what a unit costs to buy is not known yet",
        "leg_words": "{days} days",
    },
    "allow": {
        "not_approved": "{name} is not approved yet",
        "closed": "{name} is no longer used",
        "bad": "what the request costs is not said as a number",
        "qty": "for how many units the request is, is not said",
        "free": "it costs nothing",
        "currency": "the request is in {has}, your limits are in {want}",
        "no_unit": "you set no limit a unit: every request that costs money is asked",
        "no_month": "you set no limit a month: every request that costs money is asked",
        "unit": "{has} a unit is over your limit of {max}",
        "month": "it would make {total} in 30 days, over your limit of {max}",
        "ok": "within the limits you approved: {unit} a unit, {total} of {max} in 30 days",
    },
    "task": {
        "title": "Set up {name}",
        "steps": "**{name}** carries out: {steps}.\n\n",
        "failed": "**The check did not pass yet:** {why}",
        "approve": "---\nAfter Done, a second task asks you to approve {name} and what it may cost. Nothing is ordered "
                   "from it before that.",
        "approve_was": "---\nBefore anything is ordered from {name}, approve it and what it may cost on the Execute tab.",
        "bell": "“{business}”: {name} waits for you to set it up",
        "link": "Execute",
    },
    "stale": {
        "title": "Ask {name} again: {n} facts are over 90 days old",
        "title1": "Ask {name} again: “{fact}” is over 90 days old",
        "body": "Confirm each one with the partner or its page and record it again with the evidence:\n{rows}",
        "row": "- {label}: {value} ({source}, {when})",
        "closed": "the facts are fresh again",
        "unused": "it carries no step now",
    },
    "approved": "{name} is approved by the member. {terms}",
    "terms": {
        "both": "Requests go out without asking you up to {unit} a unit and {month} in any 30 days. A request over "
                "either limit, in another currency than {currency}, or that does not say for how many units it is, "
                "waits for you.",
        "none": "You set no limits: every request that costs money waits for you.",
        "no_unit": "You set {month} in 30 days, but no limit a unit: every request that costs money waits for you.",
        "no_month": "You set {unit} a unit, but no limit for 30 days: every request that costs money waits for you.",
        "zero": "Your limit is zero: every request that costs money waits for you.",
        "not_yet": "You have not approved this partner yet: every request to it waits for you.",
    },
    "checked": "{name} works: {evidence}",
    "check_failed": "{name} does not work yet: {evidence}",
    "member_says": "the member says it works",
    "chosen": "{name} carries “{step}”: {why}",
    "unchosen": "No partner carries “{step}” now: {why}",
    "dropped": "{name} is no longer used: {why}",
    "refused": "{name} is not suitable: {why}",
    "once_done": "this step is done",
}
CLEAN: dict[str, Any] = {"incident": {}, "failures": 0, "health": {}}
UNTESTED: dict[str, Any] = {"test": {}, "script_sha": "", "live_at": None, "last_ok_at": None}

db.ensure_column("bizproc_partners", "closed_by", "TEXT NOT NULL DEFAULT ''")



def _line(v: Any, cap: int) -> str:
    return " ".join(bizproc._text(v, cap * 2).split())[:cap]


NAME_MAX = 46


def _bare(name: str) -> str:
    return re.sub(r"\s*[(\[][^()\[\]]*[)\]]?\s*$", "", name).strip(" ,;:-") or name


def _fits(name: str, cap: int = NAME_MAX) -> str:
    if len(name) <= cap:
        return name
    cut = name[:cap].rsplit(" ", 1)[0]
    return re.sub(r"(?:\s+(?:of|and|the|for|in|at|to|with|&))+$", "", cut, flags=re.I).rstrip(" ,;:-(") + " …"


def short(name: Any) -> str:
    """A partner's name for a button, a title or a short sentence; the whole one stands on its card."""
    return _fits(_bare(_line(name, 300)))


def short_names(bid: str) -> dict[int, str]:
    """{partner id: its short name}."""
    full = {r["id"]: _line(r["name"], 300) for r in db.q("SELECT id, name FROM bizproc_partners WHERE business_id=?",
                                                         (bid,))}
    out = {i: short(n) for i, n in full.items()}
    same = {n for n in out.values() if sum(1 for x in out.values() if x == n) > 1}
    for i, n in out.items():
        if n in same:
            rest = full[i][len(_bare(full[i])):].strip(" ()[]")
            out[i] = f"{_fits(_bare(full[i]), 26)} ({_fits(rest, 16)})" if rest else f"{_fits(_bare(full[i]), 38)} #{i}"
    return out


def _n(v: float) -> str:
    if 0 < v < 0.001:
        return "less than 0.001"
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) >= 1 else f"{v:,.4g}"


def _money(v: float, currency: str) -> str:
    """An amount for a sentence; a small one keeps the digits it needs."""
    if 0 < abs(v) < 0.1:
        digits = max(4, 2 - math.floor(math.log10(abs(v))))
        return ("$" if currency == "USD" else f"{currency} ") + f"{v:.{digits}f}".rstrip("0")
    return ("$" if currency == "USD" else f"{currency} ") + f"{v:,.2f}"


def amount(v: float, currency: str) -> str:
    """_money without the cents of a whole number: a target is a round one."""
    return _money(v, currency).removesuffix(".00")


def about(v: float, currency: str) -> str:
    return amount(float(f"{v:.3g}"), currency)


def currency_of(b: dict) -> str:
    """The currency the business counts in (params.currency; USD without one)."""
    params = b.get("params")
    params = db.jload(params, {}) if isinstance(params, str) else params
    c = str((params or {}).get("currency") or "").strip()
    code = re.search(r"\b[A-Z]{3,5}\b", c)
    return {"": "USD", "$": "USD", "US$": "USD", "€": "EUR", "£": "GBP"}.get(c.upper()) or \
        (code.group(0) if code else c.upper()[:8])


def _secrets(texts: dict[str, Any]) -> list[str]:
    """One error for each text that holds a credential (it is refused, never stored)."""
    values = secretscan.own_values()
    return [e for field, t in texts.items() if t and (e := secretscan.refusal(str(t), field, values=values))]


def get(b: dict, partner_id: Any) -> dict:
    """One partner of THIS business with its JSON parsed, or Invalid in words."""
    ok = isinstance(partner_id, int) and not isinstance(partner_id, bool) or (isinstance(partner_id, str) and
                                                                              partner_id.isascii() and
                                                                              partner_id.isdigit())
    p = bizproc.partner_rows(b["id"]).get(int(partner_id)) if ok else None
    if not p:
        raise bizproc.Invalid(WORDS["unknown_partner"].format(id=_line(partner_id, 20)))
    return p


def _open(b: dict, partner_id: Any) -> dict:
    p = get(b, partner_id)
    if p["status"] in CLOSED:
        raise bizproc.Refused(WORDS["closed"].format(name=p["name"], status=WORDS["status"][p["status"]].lower(),
                                                     why=p["why"]))
    return p


def _write(p: dict, **fields: Any) -> None:
    clean = {k: db.jdump(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}
    db.update("bizproc_partners", "id", p["id"], {**clean, "updated_at": time.time()})
    p.update(fields)


def _carried(bid: str, pid: int) -> list[dict]:
    """The steps of the current process this partner carries now: [{key, title, per}], in the process's order."""
    rows = bizproc.step_rows(bid)
    return [{"key": s["key"], "title": s["title"], "per": s["per"]}
            for s in ((bizproc.current(bid) or {}).get("doc") or {}).get("steps") or []
            if (rows.get(s["key"]) or {}).get("partner_id") == pid]


def _finish(b: dict, *, files: bool = False) -> None:
    if files:
        bizproc.write_files(db.business(b["id"]) or b)
    bizproc.settle(b)
    events.state(b["id"], bizproc.SIGNAL)



def _clean_value(name: str, value: Any, unit: Any, currency: str, errs: list[str], at: str) -> tuple[Any, str]:
    kind = FACTS[name]["type"]
    unit = _line(unit, 40)
    if kind == "bool":
        if not isinstance(value, bool):
            errs.append(f"{at}: value — true or false")
        return value, ""
    if kind == "text":
        text = _line(value, 500) if isinstance(value, str) else ""
        if not text:
            errs.append(f"{at}: value — a short text")
        return text, ""
    if kind == "list":
        items = [_line(x, 80) for x in value if isinstance(x, str)] if isinstance(value, list) else []
        if not items or len(items) != len(value) or not all(items) or len(items) > 40:
            errs.append(f"{at}: value — a list of 1 to 40 short names")
        return list(dict.fromkeys(items)), ""
    n = bizproc._num(value)
    top = 3650 if kind == "days" else 1e12
    if n is None or n < 0 or n > top:
        errs.append(f"{at}: value — a number from 0 to {top:,.0f}")
        n = 0.0
    if kind == "money":
        per = _MONEY_PER[name]
        m = re.match(r"^([A-Za-z$]{1,8})(?:\s*(?:/|a|per)\s*(\w+))?$", unit) if unit else None
        cur = (m.group(1).upper().replace("US$", "USD").replace("$", "USD") if m else currency)
        if unit and (not m or (m.group(2) and m.group(2).lower() != per)) or not _CURRENCY.match(cur):
            errs.append(f"{at}: unit — the currency" + (f" of the amount for one {per}" if per else "") +
                        f", such as {currency}")
        return n, cur
    rx, canon = _UNITS[kind]
    if unit and not rx.match(unit):
        errs.append(f"{at}: unit — {canon.replace('/', ' a ')} only (convert it, and say how in the evidence): "
                    f"“{unit}” is something else")
    return n, canon


def _clean_facts(raw: Any, currency: str, source: str | None, now: float, errs: list[str]) -> dict[str, dict | None]:
    """{fact: its entry, or None to take it back}."""
    out: dict[str, dict | None] = {}
    if not isinstance(raw, dict):
        errs.append("facts: an object {fact: {value, unit, source, evidence}}")
        return out
    for name, f in raw.items():
        at = f"facts.{_line(name, 40)}"
        if name not in FACTS:
            errs.append(f"{at}: unknown — known: {', '.join(FACTS)}")
            continue
        if f is None:
            out[name] = None
            continue
        if not isinstance(f, dict):
            errs.append(f"{at}: an object {{value, unit, source, evidence}}, or null to take the fact back")
            continue
        bad = sorted(str(k) for k in set(f) - set(FACT_FIELDS))
        if bad:
            errs.append(f"{at}: unknown field(s) {', '.join(bad)} — known: {', '.join(FACT_FIELDS)}")
        value, unit = _clean_value(name, f.get("value"), f.get("unit"), currency, errs, at)
        src = f.get("source") or source
        if src not in SOURCES:
            errs.append(f"{at}: source — one of {', '.join(SOURCES)}")
        evidence = bizproc._text(f.get("evidence"), 2000) if isinstance(f.get("evidence"), str) else ""
        if not evidence:
            errs.append(f"{at}: {WORDS['evidence']}")
        when = now
        if f.get("at") is not None:
            when = bizproc._num(f["at"]) or 0.0
            if not 0 < when <= now + 300:
                errs.append(f"{at}: at — when it was learned, in seconds since 1970, not in the future")
        errs += _secrets({f"{at}.evidence": evidence, f"{at}.value": value if isinstance(value, str) else
                          ", ".join(value) if isinstance(value, list) else ""})
        out[name] = {"value": value, "unit": unit, "source": src, "evidence": vault.redact(evidence),
                     "at": min(when, now)}
    lo, hi = ((out.get(k) or {}).get("value") for k in ("lead_days", "lead_days_max"))
    if lo is not None and hi is not None and hi < lo:
        errs.append("facts.lead_days_max: below lead_days")
    if (out.get("unlimited") or {}).get("value") is True and any(out.get(k) for k in ("capacity_per_day",
                                                                                      "capacity_per_month")):
        errs.append("facts.unlimited: a capacity in numbers was sent with it — send one of the two")
    return out


def _merge_facts(had: dict, new: dict[str, dict | None], now: float) -> tuple[dict, list[str]]:
    """(the facts, the names whose new entry is overruled by a stronger one)."""
    facts, overruled = dict(had), []
    for name, f in new.items():
        if f is None:
            facts.pop(name, None)
            continue
        was = facts.get(name) if isinstance(facts.get(name), dict) else {}
        slots = {x["source"]: {k: x.get(k) for k in FACT_FIELDS} for x in [was, *(was.get("also") or [])]
                 if x.get("source") in SOURCES}
        slots[f["source"]] = f
        order = sorted(slots.values(), reverse=True, key=lambda x: (now - float(x["at"] or 0) <= STALE_S,
                                                                    SOURCES.index(x["source"])))
        facts[name] = {**order[0], **({"also": order[1:]} if len(order) > 1 else {})}
        if order[0] is not f:
            overruled.append(name)
    return facts, overruled


def _fact(p: dict, name: str) -> Any:
    """A fact's value as the checks read it (None: not known, or a row that cannot be read)."""
    f = p.get("facts")
    f = f.get(name) if isinstance(f, dict) else None
    v = f.get("value") if isinstance(f, dict) else None
    kind = FACTS[name]["type"]
    if kind == "bool":
        return v if isinstance(v, bool) else None
    if kind == "list":
        return [str(x) for x in v] if isinstance(v, list) else None
    if kind == "text":
        return v if isinstance(v, str) else None
    n = bizproc._num(v)
    return n if n is not None and n >= 0 else None


def set_facts(b: dict, partner_id: Any, facts: Any, *, by: str, source: str | None = None,
              run_id: str | None = None) -> dict:
    """Record what is known of a partner: {fact: {value, unit, source, evidence[, at]}}, null takes a fact back."""
    errs: list[str] = []
    now = time.time()
    with bizproc._lock:
        p = get(b, partner_id)
        clean = _clean_facts(facts, currency_of(b), source, now, errs)
        if errs:
            raise bizproc.Invalid(errs)
        merged, overruled = _merge_facts(p["facts"], clean, now)
        _write(p, facts=merged, run_id=run_id or p["run_id"])
    if p["status"] in IN_USE:
        _check_stale(b, p, now)
    _finish(b)
    return {"partner": get(b, p["id"]), "overruled": overruled}


def _stale_names(p: dict, now: float) -> list[str]:
    return [n for n in FACTS if isinstance(f := p["facts"].get(n), dict) and now - (bizproc._num(f.get("at")) or 0)
            > STALE_S]


def _say(f: dict) -> str:
    v = f.get("value")
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    if isinstance(v, (int, float)):
        n = f"{v:.{3 - math.floor(math.log10(v))}f}".rstrip("0") if 0 < v < 0.001 else _n(v)
        return f"{n} {str(f.get('unit') or '').replace('/', ' a ')}".strip()
    return str(v or "")


def _check_stale(b: dict, p: dict, now: float) -> list[str]:
    key = f"stale_facts:{p['id']}"
    names = _stale_names(p, now) if p["status"] in IN_USE else []
    if not names:
        bizproc.close_issue(b, key, WORDS["stale"]["closed"])
        return []
    w = WORDS["stale"]
    rows = [w["row"].format(label=FACTS[n]["label"], value=_say(p["facts"][n]),
                            source=WORDS["source"].get(p["facts"][n].get("source"), ""),
                            when=time.strftime("%Y-%m-%d", time.gmtime(bizproc._num(p["facts"][n].get("at")) or 0)))
            for n in names]
    title = w["title1"].format(name=p["name"], fact=FACTS[names[0]]["label"]) if len(names) == 1 else \
        w["title"].format(name=p["name"], n=len(names))
    bizproc.open_issue(b, key, title, w["body"].format(rows="\n".join(rows)), waits="robot", partner_id=p["id"])
    return names


def stale_facts(b: dict, now: float | None = None) -> list[dict]:
    now = now or time.time()
    out = []
    try:
        for p in bizproc.partner_rows(b["id"]).values():
            if names := _check_stale(b, p, now):
                out.append({"partner_id": p["id"], "name": p["name"], "facts": names})
    except Exception as e:
        events.emit("error", f"the partners' facts could not be checked: {type(e).__name__}: {e}", business_id=b["id"])
    return out



def _twice(bid: str, ids: list[int]) -> set[int]:
    """Of these portfolios, those whose every position belongs to another one: the same purchase recorded twice."""
    from . import position_accounting
    seen: list[dict] = []
    for i in range(0, len(ids) if len(ids) > 1 else 0, 500):
        part = ids[i:i + 500]
        seen += db.q(f"SELECT {position_accounting.COLS} FROM positions WHERE trade_id IN "
                     f"({','.join('?' * len(part))})", part)
    if not seen:
        return set()
    who = sorted({p["business_id"] for p in seen} | {bid})
    bs = {r["id"]: r for r in db.q("SELECT id, name, market_id, created_at FROM businesses WHERE id IN "
                                   f"({','.join('?' * len(who))})", who)}
    return set(position_accounting.duplicate_trade_ids(position_accounting.dedupe(
        seen, businesses=bs, trades={t: {"id": t, "business_id": bid} for t in ids})))


def _profit(t: dict, lines: list[dict]) -> float | None:
    each: dict[str, list[float | None]] = {}
    for x in t["lines"]:
        q, p = bizproc._num(x.get("qty")) or 0.0, bizproc._num(x.get("expected_profit"))
        if q > 0:
            units, was = each.get(str(x.get("key")), (0.0, 0.0))
            each[str(x.get("key"))] = [units + q, None if p is None or was is None else was + p]
    out = 0.0
    for x in lines:
        q = bizproc._num(x.get("qty")) or 0.0
        if q > 0:
            units, p = each.get(str(x.get("key")), (0.0, None))
            if p is None:
                return None
            out += p * q / units
    return out


def _placed(bid: str, since: float) -> list[dict]:
    """The business's placed portfolios since then: [{at, units, cost, profit}] at the quantities really placed."""
    from . import portfolio, shadow, test_trades
    marks = ",".join("?" * len(shadow.PLACED))
    rows = [t for t in db.q(f"SELECT id, business_id, lines, meta, COALESCE(committed_at, created_at) at FROM trades "
                            f"WHERE business_id=? AND status IN ({marks}) AND COALESCE(committed_at, created_at)>=? "
                            "ORDER BY at, id", (bid, *shadow.PLACED, since)) if not test_trades.is_test(t)]
    twice = _twice(bid, [t["id"] for t in rows])
    rows = [t for t in rows if t["id"] not in twice]
    out = []
    for t in rows:
        units = cost = 0.0
        priced = True
        full = portfolio._parse(t)
        lines = portfolio.placement_lines(full)
        for ln in lines:
            q, c = bizproc._num(ln.get("qty")) or 0.0, bizproc._num(ln.get("unit_cost"))
            if q > 0:
                units += q
                priced = priced and c is not None and c >= 0
                cost += q * (c or 0.0)
        if units > 0:
            out.append({"at": float(t["at"]), "units": units, "cost": cost if priced else None,
                        "profit": _profit(full, lines)})
    return out


def _selected(bid: str, since: float) -> tuple[list[float], list[float | None], list[float]]:
    from . import portfolio, sizing, test_trades
    rows, menus = [], set()
    for t in db.q("SELECT t.id, t.menu_id, t.meta, t.created_at FROM trades t JOIN fits f ON f.id=t.fit_id WHERE "
                  "t.business_id=? AND t.created_at>=? AND f.engine='p34' ORDER BY t.id DESC", (bid, since)):
        if test_trades.is_test(t) or portfolio.replaced_by(t) or (t["menu_id"] and t["menu_id"] in menus):
            continue
        menus.add(t["menu_id"])
        rows.append(t)
    twice = _twice(bid, [t["id"] for t in rows])
    rows = [t for t in rows if t["id"] not in twice]
    sizes: list[float] = []
    profits: list[float | None] = []
    when: list[float] = []
    for i, t in enumerate(rows):
        if len(sizes) < SELECTED_MAX:
            full = portfolio._parse(db.q1("SELECT * FROM trades WHERE id=?", (t["id"],)))
            lines = portfolio.placement_lines(full) if sizing.is_placed(full) else \
                (sizing.active(full) or {}).get("lines") or full["lines"]
            units = sum(q for x in lines if (q := bizproc._num(x.get("qty")) or 0.0) > 0)
            if units <= 0:
                continue
            sizes.append(units)
            profits.append(_profit(full, lines))
        when.append(float(t["created_at"]))
    return sizes, profits, sorted(when)


def _sig(v: float) -> float:
    """Six digits that count: a unit may be a house or a millionth of a coin."""
    return float(f"{v:.6g}")


def design_load(b: dict) -> dict | None:
    """What every channel is checked against."""
    now, W, WP = time.time(), WORDS["basis"], WORDS["profit"]
    placed = _placed(b["id"], now - WINDOW_DAYS * DAY)
    vol = ((bizproc.current(b["id"]) or {}).get("doc") or {}).get("volume") or {}
    per_portfolio, per_month, earns = (bizproc._num(vol.get(k)) for k in (
        "units_per_portfolio", "portfolios_per_month", "profit_per_unit"))
    said = W["process"].format(basis=vol["basis"]) if vol.get("basis") else W["process_bare"]
    earns_by = said if earns else ""
    sizes, profits, when = _selected(b["id"], now - WINDOW_DAYS * DAY)

    def pace(at: list[float]) -> tuple[float, int]:
        days = min(WINDOW_DAYS, max(WINDOW_MIN_DAYS, (now - at[0]) / DAY))
        return len(at) / days * MONTH_DAYS, round(days)

    if told := [(q, p) for q, p in zip(sizes, profits) if p is not None]:
        usual = statistics.median(p / q for q, p in told)
        if usual > 0:
            earns, earns_by = usual, WP["selected"].format(n=len(told)) if len(told) > 1 else WP["selected_one"]
    measured, basis = len(placed) >= MEASURE_MIN, ""
    if measured:
        per_portfolio = sum(t["units"] for t in placed) / len(placed)
        per_month, days = pace([t["at"] for t in placed])
        basis = W["measured"].format(n=len(placed), days=days)
        known = [t for t in placed if t["profit"] is not None]
        if len(known) >= MEASURE_MIN and (total := sum(t["profit"] for t in known)) > 0:
            earns, earns_by = total / sum(t["units"] for t in known), WP["measured"].format(n=len(known), days=days)
    elif sizes:
        per_portfolio = statistics.median(sizes)
        size = W["selected"].format(n=len(sizes)) if len(sizes) > 1 else W["selected_one"]
        if per_month:
            often = W["pace_process"]
        else:
            per_month, days = pace(when)
            often = W["pace_menus"].format(n=len(when), days=days)
        basis = f"{size}, {often}"
    elif per_portfolio and per_month:
        basis = said
    else:
        per_portfolio = per_month = None
    if not basis and not earns:
        return None
    per_day = per_portfolio * per_month / MONTH_DAYS if basis else None
    target = bizproc.target_of(b["id"])
    need, by = (target / earns / MONTH_DAYS, "target") if earns else (None, "")
    if need is not None and measured and per_day > need:
        need, by = per_day, "today"
    return {"need_per_day": None if need is None else _sig(need), "by": by, "target": target,
            "profit_unit": _sig(earns) if earns else None, "profit_basis": earns_by,
            "profit_month": _sig(per_day * MONTH_DAYS * earns) if basis and earns else None,
            "per_day": _sig(per_day) if basis else None,
            "units_per_portfolio": _sig(per_portfolio) if basis else None,
            "portfolios_per_month": _sig(per_month) if basis else None, "basis": basis, "measured": measured,
            "silent": not earns and bool(measured or sizes)}


def _capacity(p: dict) -> float | None:
    """Units a day: the lower of what is known a day and a month (None: no number is known)."""
    day, month = _fact(p, "capacity_per_day"), _fact(p, "capacity_per_month")
    known = [x for x in (day, None if month is None else month / MONTH_DAYS) if x is not None]
    return min(known) if known else None


def _lead(p: dict, *, longest: bool = True) -> float | None:
    """Its days: the longest known (a measured usual time above the stated longest one counts), or the usual ones."""
    usual, most = _fact(p, "lead_days"), _fact(p, "lead_days_max")
    if longest:
        known = [x for x in (usual, most) if x is not None]
        return max(known) if known else None
    return usual if usual is not None else most


def _horizon(b: dict) -> float | None:
    from . import instrument
    h = bizproc._num((instrument.brief_of(b) or {}).get("h_days"))
    return h if h and h > 0 else None


_ASK = object()


NO_LOAD = "load"


def fit(b: dict, step: dict, partner: dict, load: Any = _ASK) -> dict:
    w, name = WORDS["fit"], short(partner.get("name")) or "the partner"
    if step.get("per") == "once":
        return {"state": "ok", "why": w["once"], "capacity": None, "need": None, "unlimited": False,
                "lead_days": _lead(partner)}
    d = design_load(b) if load is _ASK else load
    need = d["need_per_day"] if d else None
    cap = _capacity(partner)
    free = cap is None and _fact(partner, "unlimited") is True
    lead, step_max, h = _lead(partner), bizproc._num((step.get("days") or {}).get("max")), _horizon(b)
    said = f"{_n(cap)} units a day" if cap is not None else ""
    out = {"capacity": cap, "need": need, "unlimited": free, "lead_days": lead}

    def is_(state: str, key: str, **kw: Any) -> dict:
        return {"state": state, "why": w[key].format(name=name, **kw), **out}

    if cap == 0:
        return is_("short", "none")
    now = d["per_day"] if d and d["measured"] else None
    near = 1 - 1e-5
    if cap is not None and now is not None and cap < now * near:
        return {**is_("short", "short_today", cap=said, need=_n(now)), "need": max(now, need or 0.0)}
    if cap is not None and need is not None and cap < need * near:
        cur = currency_of(b)
        return is_("short", "short", cap=said, need=_n(need), target=amount(d["target"], cur),
                   can=about(cap * MONTH_DAYS * d["profit_unit"], cur))
    if lead is not None and step_max is not None and lead > step_max:
        return is_("slow", "slow_step", lead=_n(lead), limit=_n(step_max))
    if lead is not None and h is not None and lead >= h:
        return is_("slow", "slow_h", lead=_n(lead), limit=_n(h))
    if cap is None and not free:
        return is_("unknown", "capacity_unknown")
    if lead is None and step_max is not None:
        return is_("unknown", "lead_unknown", limit=_n(step_max))
    if cap is not None and need is None:
        return {**is_("unknown", "load_silent" if d and d["silent"] else "load_unknown", cap=said), "gap": NO_LOAD}
    tail = "" if lead is None else w["lead" if _fact(partner, "lead_days_max") is not None else "lead_usual"].format(
        lead=_n(lead))
    return is_("ok", "ok_free", lead=tail) if free else is_("ok", "ok", cap=said, need=_n(need), lead=tail)



_NOT_THESE = re.compile(r"\b(?:no|not|without|never|except|excluding)\b.*$|\bnon-\w+|\b\w+-free\b", re.I | re.S)
_FILLER = {"a", "an", "and", "any", "of", "or", "the", "all", "with", "goods", "items", "products", "good", "item",
           "product"}


def _stems(text: str) -> set[str]:
    out = set()
    for x in re.findall(r"[^\W_]+", text.lower()):
        if x not in _FILLER:
            out.add(x[:-3] + "y" if x.endswith("ies") and len(x) > 4 else x[:-1] if x.endswith("s") and
                    not x.endswith("ss") and len(x) > 3 else x)
    return out


def _clauses(goods: str) -> list[set[str]]:
    said = [_NOT_THESE.sub("", x) for x in re.split(r"[;()\n]|\.(?!\d)", goods)]
    return [s for x in said for part in x.split(",") if (s := _stems(part))]


def _unit_cost(b: dict) -> float | None:
    """What a unit costs to buy: the placed portfolios of the window, else the newest proposed one."""
    from . import portfolio, test_trades
    priced = [t for t in _placed(b["id"], time.time() - WINDOW_DAYS * DAY) if t["cost"] is not None]
    if priced:
        return sum(t["cost"] for t in priced) / sum(t["units"] for t in priced)
    for t in db.q("SELECT id, lines, meta FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 5", (b["id"],)):
        if test_trades.is_test(t):
            continue
        ls = [(bizproc._num(x.get("qty")), bizproc._num(x.get("unit_cost"))) for x in portfolio._parse(t)["lines"]]
        ls = [(q, c) for q, c in ls if q and q > 0 and c is not None and c >= 0]
        if ls:
            return sum(q * c for q, c in ls) / sum(q for q, _ in ls)
    return None


def _cost(b: dict, p: dict, load: dict | None, unit_cost: float | None, legs_known: bool) -> tuple[list, list, float]:
    """(parts, what is missing for a total, the days it adds)."""
    w, r, cur = WORDS["part"], WORDS["rank"], currency_of(b)
    parts: list[dict] = []
    missing: list[str] = []

    def part(key: str, label: str, amount: float | None, words: str = "") -> None:
        parts.append({"key": key, "label": label, "amount": None if amount is None else round(amount, 4),
                      "words": words})

    fee, fixed, least = (_fact(p, k) for k in ("fee_unit", "fee_fixed_month", "min_monthly"))
    for k, v in (("fee_unit", fee), ("fee_fixed_month", fixed), ("min_monthly", least)):
        has = str((p["facts"].get(k) or {}).get("unit") or cur) if v else cur
        if has != cur:
            missing.append(r["currency"].format(has=has, want=cur))
            return parts, missing, _days(p)
    part("fee_unit", w["fee_unit"], fee, "" if fee is not None else r["fee_unknown"])
    if fee is None:
        missing.append(r["fee_unknown"])
    d = load or {}
    need, now = d.get("need_per_day"), d.get("per_day")
    units = need * MONTH_DAYS if need else now * MONTH_DAYS if now else None
    over = w["at_target"].format(target=amount(d["target"], cur)) if need and d["by"] == "target" else ""
    if (fixed or least) and not units:
        missing.append(r["volume_unknown"])
    elif units:
        if fixed:
            part("fixed", w["fixed"], fixed / units, w["fixed_words"].format(fee=_money(fixed, cur), units=_n(units)) + over)
        gap = (least or 0.0) - (fee or 0.0) * units - (fixed or 0.0)
        if least and gap > 0:
            part("minimum", w["minimum"], gap / units,
                 w["minimum_words"].format(fee=_money(least, cur), units=_n(units)) + over)
    for leg in p["legs"]:
        c, d = bizproc._num(leg.get("cost_unit")), bizproc._num(leg.get("days"))
        part("leg", str(leg.get("leg") or ""), c, w["leg_words"].format(days=_n(d)) if d is not None else "")
        if c is None:
            missing.append(r["leg_unknown"].format(leg=leg.get("leg")))
    if legs_known and not p["legs"]:
        missing.append(r["legs_unknown"])
    days = _days(p)
    if _lead(p) is None:
        missing.append(r["days_unknown"])
    if unit_cost is None:
        part("money", w["money"], None, w["money_unknown"])
    else:
        part("money", w["money"], unit_cost * MONEY_RATE_YEAR * days / 365,
             w["money_words"].format(days=_n(days), rate=MONEY_RATE_YEAR, cost=_money(unit_cost, cur)))
    return parts, missing, days


def _days(p: dict) -> float:
    return (_lead(p, longest=False) or 0.0) + sum(bizproc._num(x.get("days")) or 0.0 for x in p["legs"])


def rank(b: dict, step_key: str) -> list[dict]:
    """The partners that could carry a step, the best first: [{partner, name, ok, why, cost_unit, days, parts, open}]."""
    v, step, row = bizproc.need_step(b["id"], str(step_key or ""))
    cands = [p for p in bizproc.partner_rows(b["id"]).values() if p["status"] not in CLOSED and
             (step["key"] in p["steps"] or p["id"] == row["partner_id"])]
    load, unit_cost, r = design_load(b), _unit_cost(b), WORDS["rank"]
    clauses = _clauses("; ".join(x for x in ((step.get("needs") or {}).get("goods"), v["doc"].get("goods")) if x))
    legs_known = any(p["legs"] for p in cands)
    cur = currency_of(b)
    out = []
    for p in cands:
        bad: list[str] = []
        todo: list[str] = []
        for term in _fact(p, "refuses") or []:
            if (words := _stems(term)) and any(words <= c for c in clauses):
                bad.append(r["refuses"].format(what=term))
        if clauses and step["needs"]:
            takes = _fact(p, "accepts")
            if takes is None:
                todo.append(r["accepts_unknown"])
            elif not any(_stems(t) & c for t in takes for c in clauses):
                todo.append(r["accepts_other"].format(what=", ".join(takes)))
        f = fit(b, step, p, load)
        if f["state"] in ("short", "slow"):
            bad.append(f["why"])
        elif f["state"] == "unknown":
            todo.append(f["why"])
        least = _fact(p, "min_units")
        has = (load or {}).get("units_per_portfolio")
        if least and has is not None and least > has:
            then = (load["need_per_day"] or 0.0) * MONTH_DAYS / load["portfolios_per_month"]
            if least <= then:
                todo.append(r["min_later"].format(min=_n(least), has=_n(has), then=_n(then)))
            else:
                bad.append(r["min_units"].format(min=_n(least), has=_n(has)))
        elif least and has is None:
            todo.append(r["min_unknown"].format(min=_n(least)))
        parts, missing, days = _cost(b, p, load, unit_cost, legs_known)
        todo += missing
        cost = None if missing else round(sum(x["amount"] or 0.0 for x in parts), 4)
        why = "; ".join(bad or todo) or r["good"].format(cost=_money(cost or 0.0, cur), days=_n(days))
        out.append({"partner": p["id"], "name": p["name"], "ok": False if bad else None if todo else True,
                    "why": why, "cost_unit": cost, "days": round(days, 2), "parts": parts, "open": todo})
    out.sort(key=lambda x: ({True: 0, None: 1, False: 2}[x["ok"]], x["cost_unit"] is None, x["cost_unit"] or 0.0,
                            x["days"], x["name"]))
    return out



def _slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.lower())
    s = re.sub(r"[^\w]+", "_", "".join(c for c in text if not unicodedata.combining(c))).strip("_")
    return s[:60] or "partner"


def _clean_legs(raw: Any, errs: list[str]) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > LEGS_MAX:
        errs.append(f"legs: a list of at most {LEGS_MAX} {{{', '.join(LEG_FIELDS)}}}")
        return []
    out = []
    for i, x in enumerate(raw):
        at = f"legs[{i}]"
        if not isinstance(x, dict) or set(x) - set(LEG_FIELDS):
            errs.append(f"{at}: an object with {', '.join(LEG_FIELDS)}")
            continue
        leg: dict[str, Any] = {"leg": _line(x.get("leg"), 120), "evidence": bizproc._text(x.get("evidence"), 1000)}
        if not leg["leg"]:
            errs.append(f"{at}: leg — from where to where")
        if not leg["evidence"]:
            errs.append(f"{at}: {WORDS['evidence']}")
        for k in ("cost_unit", "days", "km"):
            n = bizproc._num(x.get(k)) if x.get(k) is not None else None
            if x.get(k) is not None and (n is None or n < 0):
                errs.append(f"{at}: {k} — a number, 0 or more, or null when it is not known")
            leg[k] = n
        errs += _secrets({f"{at}.leg": leg["leg"], f"{at}.evidence": leg["evidence"]})
        out.append({**leg, "evidence": vault.redact(leg["evidence"])})
    return out


def _clean_partner(b: dict, raw: Any, now: float) -> tuple[dict, dict]:
    """(the fields that were sent, cleaned; the facts) — or Invalid with every error."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        raise bizproc.Invalid(f"a partner is a JSON object with {', '.join(PARTNER_FIELDS)}")
    if bad := sorted(str(k) for k in set(raw) - set(PARTNER_FIELDS)):
        errs.append(f"unknown field(s): {', '.join(bad)} — known: {', '.join(PARTNER_FIELDS)}")
    out: dict[str, Any] = {"name": _line(raw.get("name"), 120) if isinstance(raw.get("name"), str) else ""}
    if not re.search(r"\w", out["name"]):
        errs.append("name: the partner's name")
    for k, cap in (("kind", 40), ("location", 200), ("why", 1000), ("vault", 80), ("site", 500)):
        if raw.get(k) is not None:
            if not isinstance(raw[k], str):
                errs.append(f"{k}: a text")
                continue
            out[k] = _line(raw[k], cap)
    if out.get("site") and not _URL.match(out["site"]):
        errs.append("site: an address that starts with https://")
    if raw.get("contact") is not None:
        c = raw["contact"]
        if not isinstance(c, dict) or set(c) - set(CONTACT_FIELDS) or not all(
                v is None or isinstance(v, str) for v in c.values()):
            errs.append(f"contact: an object with {', '.join(CONTACT_FIELDS)}, each a text")
        else:
            out["contact"] = {k: _line(c[k], 254) for k in CONTACT_FIELDS if _line(c.get(k), 254)}
            if (e := out["contact"].get("email")) and not _EMAIL.match(e):
                errs.append("contact.email: one mail address")
            if (u := out["contact"].get("url")) and not _URL.match(u):
                errs.append("contact.url: an address that starts with https://")
    if raw.get("steps") is not None:
        v = bizproc.current(b["id"])
        known = [s["key"] for s in ((v or {}).get("doc") or {}).get("steps") or []]
        if not v:
            errs.append(bizproc.WORDS["no_process"])
        elif not isinstance(raw["steps"], list) or not all(isinstance(k, str) for k in raw["steps"]):
            errs.append("steps: a list of step keys")
        else:
            errs += [bizproc.WORDS["unknown_step"].format(key=_line(k, 40), keys=", ".join(known))
                     for k in raw["steps"] if k not in known]
            out["steps"] = list(dict.fromkeys(raw["steps"]))
    if raw.get("legs") is not None:
        out["legs"] = _clean_legs(raw["legs"], errs)
    facts = _clean_facts(raw.get("facts") or {}, currency_of(b), None, now, errs)
    errs += _secrets({**{k: out.get(k) for k in ("name", "kind", "location", "why", "vault", "site")},
                      **{f"contact.{k}": v for k, v in (out.get("contact") or {}).items()}})
    if errs:
        raise bizproc.Invalid(errs)
    if out.get("why"):
        out["why"] = vault.redact(out["why"])
    return out, facts


def add(b: dict, raw: Any, *, by: str, run_id: str | None = None) -> dict:
    """Record a possible partner (an object with PARTNER_FIELDS)."""
    now = time.time()
    clean, facts = _clean_partner(b, raw, now)
    bid, slug = b["id"], _slug(clean["name"])
    with bizproc._lock:
        p = next((x for x in bizproc.partner_rows(bid).values() if x["slug"] == slug), None)
        if p and p["status"] in CLOSED and caller.is_member(p["closed_by"]) and not caller.is_member(by):
            raise bizproc.Refused(WORDS["member_closed"].format(name=p["name"]))
        new = not p
        if p:
            clean["name"] = p["name"]
            clean["steps"] = list(dict.fromkeys([*p["steps"], *clean.get("steps", [])]))
            clean["contact"] = {**p["contact"], **clean.get("contact", {})}
            if p["status"] in CLOSED:
                clean.update(status="candidate", closed_by="", why=clean.get("why", ""))
            _write(p, **clean, facts=_merge_facts(p["facts"], facts, now)[0], run_id=run_id or p["run_id"])
            pid = p["id"]
        else:
            row = {"business_id": bid, "slug": slug, "status": "candidate", **clean,
                   "facts": _merge_facts({}, facts, now)[0], "created_by": by, "run_id": run_id, "created_at": now,
                   "updated_at": now}
            pid = db.insert("bizproc_partners", {k: db.jdump(v) if isinstance(v, (dict, list)) else v
                                                 for k, v in row.items()})
    p = get(b, pid)
    if p["status"] in IN_USE:
        _check_stale(b, p, now)
    _finish(b)
    return {**p, "new": new}


def _why(why: Any) -> str:
    text = bizproc._text(why, 1000) if isinstance(why, str) else ""
    errs = [] if text else [WORDS["why"]]
    errs += _secrets({"why": text})
    if errs:
        raise bizproc.Invalid(errs)
    return vault.redact(text)


def reject(b: dict, partner_id: Any, why: str, *, by: str, run_id: str | None = None) -> dict:
    """A candidate that does not suit, with the reason (the search's evidence)."""
    text = _why(why)
    with bizproc._lock:
        p = _open(b, partner_id)
        if steps := _carried(b["id"], p["id"]):
            raise bizproc.Refused(WORDS["carries"].format(name=p["name"], steps=_titles(steps)))
        _take_back(b, p, "refused")
        _write(p, why=text, closed_by=by, run_id=run_id or p["run_id"])
    events.emit("supervisor", "Process: " + WORDS["refused"].format(name=p["name"], why=text), business_id=b["id"],
                run_id=run_id)
    _finish(b)
    return get(b, p["id"])


def _titles(steps: list[dict]) -> str:
    return ", ".join(s["title"] for s in steps)


def _take_back(b: dict, p: dict, status: str) -> None:
    """The app puts its open set-up task away."""
    t = _task(p)
    if t and t["status"] == "open":
        bizproc.close_task(b["id"], t["id"])
        _write(p, status=status, brief="")
    else:
        _write(p, status=status)


def _leave(b: dict, p: dict) -> None:
    """A partner that carries no step any more is a candidate again; its approval and its check stay on record."""
    if p["status"] in IN_USE and not _carried(b["id"], p["id"]):
        _take_back(b, p, "candidate")
        bizproc.close_issue(b, f"stale_facts:{p['id']}", WORDS["stale"]["unused"])


def leave(b: dict, partner_id: int) -> None:
    """A step this partner carried is carried out another way now."""
    if p := bizproc.partner_rows(b["id"]).get(partner_id):
        _leave(b, p)
        _refresh_task(b, p)


def _once_done(b: dict, p: dict, now: float) -> None:
    """The steps done one time (an account) are done when the partner that carries them works."""
    rows = bizproc.step_rows(b["id"])
    for s in _carried(b["id"], p["id"]):
        if s["per"] == "once" and not rows[s["key"]]["done_at"]:
            bizproc.update_step(b["id"], s["key"], done_at=now, **CLEAN)
            bizproc.close_issue(b, f"down:{s['key']}", WORDS["once_done"])


def choose(b: dict, step_key: str, partner_id: Any, why: str, *, by: str, run_id: str | None = None) -> dict:
    """Give a step to a partner (None: to nobody)."""
    text = _why(why)
    bid = b["id"]
    with bizproc._lock:
        _, step, row = bizproc.need_step(bid, str(step_key or ""))
        p = _open(b, partner_id) if partner_id is not None else None
        was = bizproc.partner_rows(bid).get(row["partner_id"] or 0)
        fields: dict[str, Any] = {"partner_id": p["id"] if p else None, "channel_why": text}
        if (p or {}).get("id") != (was or {}).get("id"):
            fields.update(done_at=None, **CLEAN)
            if p:
                fields.update(verdict="", verdict_why="", verdict_at=None)
            if was or p and row["script"] and row["script_for"] != p["id"]:
                fields.update(UNTESTED)
        bizproc.update_step(bid, step["key"], **fields)
        if p:
            table = [{k: x[k] for k in ("partner", "name", "ok", "why", "cost_unit", "days", "parts")}
                     for x in rank(b, step["key"])]
            _write(p, steps=list(dict.fromkeys([*p["steps"], step["key"]])), why=text, run_id=run_id or p["run_id"],
                   status=p["status"] if p["status"] in IN_USE else back_status(p),
                   score={**p["score"], step["key"]: {"at": time.time(), "rate_year": MONEY_RATE_YEAR, "rows": table}})
            if p["status"] == "live":
                _once_done(b, p, time.time())
            _refresh_task(b, p)
        if was and was["id"] != (p or {}).get("id"):
            _leave(b, was)
            _refresh_task(b, was)
        if "incident" in fields:
            bizproc.close_issue(b, f"down:{step['key']}", text)
    events.emit("supervisor", "Process: " + (WORDS["chosen"].format(name=p["name"], step=step["title"], why=text) if p
                                              else WORDS["unchosen"].format(step=step["title"], why=text)),
                business_id=bid, run_id=run_id)
    _finish(b, files=True)
    return {"step": step["key"], "partner": get(b, p["id"]) if p else None, "was": was["id"] if was else None}


def drop(b: dict, partner_id: Any, why: str, *, by: str, run_id: str | None = None) -> dict:
    """Stop using a partner: every step it carried has no partner again, its set-up task goes, and the member's approval ends with it (brought back, it is approved again)."""
    text = _why(why)
    bid = b["id"]
    with bizproc._lock:
        p = get(b, partner_id)
        if p["status"] == "dropped":
            return {"partner": p, "steps": []}
        keys = [r["key"] for r in db.q("SELECT key FROM bizproc_steps WHERE business_id=? AND partner_id=? ORDER BY id",
                                       (bid, p["id"]))]
        for k in keys:
            bizproc.update_step(bid, k, partner_id=None, channel_why=text, done_at=None, **UNTESTED, **CLEAN)
            bizproc.close_issue(b, f"down:{k}", text)
        _write(p, status="dropped", why=text, closed_by=by, terms={}, approved_at=None, approved_by="",
               checked_at=None, run_id=run_id or p["run_id"])
        bizproc.close_task(bid, p["task_id"])
        bizproc.close_issue(b, f"stale_facts:{p['id']}", text)
    events.emit("user" if caller.is_member(by) else "supervisor",
                "Process: " + WORDS["dropped"].format(name=p["name"], why=text), business_id=bid, run_id=run_id)
    _finish(b, files=True)
    return {"partner": get(b, p["id"]), "steps": keys}



def _task(p: dict) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE id=? AND business_id=?", (p["task_id"], p["business_id"])) \
        if p["task_id"] else None


def back_status(p: dict) -> str:
    """Where a partner stands that carries a step again."""
    if p["checked_at"]:
        return "live" if p["approved_at"] else "checking"
    return "checking" if p["brief"] and (_task(p) or {}).get("status") == "done" else "chosen"


def _write_task(b: dict, p: dict, *, problem: str = "") -> int:
    """The partner's one task, open, with its brief."""
    from . import bizproc_money
    w, t = WORDS["task"], _task(p)
    if t and t["status"] == "dismissed":
        return t["id"]
    steps, name = _carried(b["id"], p["id"]), short_names(b["id"])[p["id"]]
    plain = bizproc_money._quote
    head = (w["steps"].format(name=plain(p["name"], 200), steps="; ".join(plain(s["title"], 200) for s in steps))
            if steps else "") + (
        w["failed"].format(why=problem) + "\n\n" if problem else "")
    foot = "" if p["approved_at"] else "\n\n" + w["approve"].format(name=name)
    body = p["brief"]
    if len(head) + len(body) <= BRIEF_MAX:
        body = head + body
    if len(body) + len(foot) <= BRIEF_MAX:
        body += foot
    fresh = not t or t["status"] != "open"
    if t and fresh:
        db.update("tasks", "id", t["id"], {"status": "open", "updated_at": time.time()})
    links = [{"title": w["link"], "url": f"#/b/{b['id']}/execute?show=partners"}]
    if p["site"]:
        links.append({"title": name, "url": p["site"]})
    tid = bizproc.upsert_task(b, f"{TASK_REF}{p['id']}", w["title"].format(name=name), body, links=links,
                              category=TASK_CATEGORY)
    if tid != p["task_id"]:
        _write(p, task_id=tid)
    if fresh:
        db.notify(b["id"], "info", w["bell"].format(business=b.get("name"), name=name), task_id=tid)
    return tid


def mend(b: dict) -> None:
    for p in bizproc.partner_rows(b["id"]).values():
        if p["status"] == "chosen" and (now := back_status(p)) == "checking" and _carried(b["id"], p["id"]) and \
                not _nothing_to_set_up(b, p):
            _write(p, status=now)
            continue
        t = _task(p) if p["status"] == "setup" and p["brief"] else None
        if t and t["status"] in ("answered", "done") and _carried(b["id"], p["id"]) and not _nothing_to_set_up(b, p):
            _write_task(b, p)
        elif t and t["status"] == "open" and (old := "\n\n" + WORDS["task"]["approve_was"].format(name=p["name"])) and \
                str(t["body"]).endswith(old):
            _write_task(b, p)


def _refresh_task(b: dict, p: dict) -> None:
    """Its open task follows what changed around it (the steps it carries, the approval)."""
    if (t := _task(p)) and t["status"] == "open" and p["brief"]:
        _write_task(b, p)


def _nothing_to_set_up(b: dict, p: dict) -> list[dict]:
    """The steps it carries, when none of them is ever carried out by itself: a person does each one every time, or it was given up."""
    rows, steps = bizproc.step_rows(b["id"]), _carried(b["id"], p["id"])
    return steps if all(s["per"] != "once" and (rows[s["key"]]["mode"] == "member" or rows[s["key"]]["verdict"] not in
                                                         ("", *bizproc.LOOK_AGAIN))
                        for s in steps) else []


def withdraw_set_up(b: dict) -> int:
    n = 0
    try:
        if not db.q1("SELECT 1 FROM tasks WHERE business_id=? AND status='open' AND ref LIKE ? LIMIT 1",
                     (b["id"], f"{TASK_REF}%")) or not bizproc.current(b["id"]):
            return 0
        with bizproc._lock:
            for p in bizproc.partner_rows(b["id"]).values():
                t = _task(p)
                if not t or t["status"] != "open" or not p["brief"] or p["status"] not in IN_USE:
                    continue
                none = not _carried(b["id"], p["id"])
                if none or p["status"] != "live" and _nothing_to_set_up(b, p):
                    _take_back(b, p, p["status"] if p["status"] == "live" else "candidate" if none else
                               "checking" if p["checked_at"] else "chosen")
                    n += 1
    except Exception as e:
        events.emit("error", f"a set-up task nobody needs was not put away: {type(e).__name__}: {e}",
                    business_id=b["id"])
    return n


def set_up(b: dict, partner_id: Any, brief: str, *, by: str, run_id: str | None = None) -> dict:
    """The robot's set-up task for the member, as markdown: what to open, sign and send, and what to say when done."""
    text = bizproc._text(brief, BRIEF_MAX + 1) if isinstance(brief, str) else ""
    errs = [] if text else ["brief: what the member has to do, step by step"]
    if len(text) > BRIEF_MAX:
        errs.append(f"brief: at most {BRIEF_MAX:,} characters")
    errs += _secrets({"brief": text})
    if errs:
        raise bizproc.Invalid(errs)
    text = vault.redact(text)[:BRIEF_MAX]
    with bizproc._lock:
        p = _open(b, partner_id)
        if p["status"] not in IN_USE or not _carried(b["id"], p["id"]):
            raise bizproc.Refused(WORDS["not_chosen"].format(name=p["name"]))
        if p["status"] != "live" and (hand := _nothing_to_set_up(b, p)):
            raise bizproc.Refused(WORDS["by_hand"].format(name=p["name"], steps=_titles(hand)))
        same, t = text == p["brief"], _task(p)
        if not (same and p["status"] in ("checking", "live")):
            _write(p, brief=text, run_id=run_id or p["run_id"])
            if not (t and t["status"] == "dismissed") and p["status"] != "live":
                _write(p, status="setup", checked_at=None)
            _write_task(b, p)
        t = _task(p)
    _finish(b)
    return {**get(b, p["id"]), "task": t["status"] if t else ""}


def confirm(b: dict, partner_id: Any, evidence: str, *, by: str, ok: bool = True, run_id: str | None = None) -> dict:
    """The partner was checked: it works (`ok`), with what shows it."""
    if not isinstance(ok, bool):
        raise bizproc.Invalid("ok: true or false")
    if caller.is_member(by) and ok and not (isinstance(evidence, str) and evidence.strip()):
        evidence = WORDS["member_says"]
    text = bizproc._text(evidence, 2000) if isinstance(evidence, str) else ""
    errs = ([] if text else [WORDS["evidence"]]) + _secrets({"evidence": text})
    if errs:
        raise bizproc.Invalid(errs)
    text, now = vault.redact(text), time.time()
    with bizproc._lock:
        p = _open(b, partner_id)
        if p["status"] not in IN_USE:
            raise bizproc.Refused(WORDS["not_chosen"].format(name=p["name"]))
        if ok:
            _write(p, checked_at=now, status="live" if p["approved_at"] else "checking", run_id=run_id or p["run_id"])
            bizproc.close_task(b["id"], p["task_id"])
            if p["status"] == "live":
                _once_done(b, p, now)
        else:
            if not _carried(b["id"], p["id"]) or _nothing_to_set_up(b, p):
                _take_back(b, p, "chosen")
                _write(p, checked_at=None, brief="", run_id=run_id or p["run_id"])
            else:
                _write(p, checked_at=None, status="setup", run_id=run_id or p["run_id"])
                if p["brief"]:
                    _write_task(b, p, problem=text)
    said = WORDS["checked" if ok else "check_failed"].format(name=p["name"], evidence=text)
    bizproc.note(b["id"], "job", said, ok=ok, run_id=run_id)
    events.emit("supervisor", f"Process: {said}", business_id=b["id"], run_id=run_id)
    _finish(b, files=True)
    return get(b, p["id"])


def approve(b: dict, partner_id: Any, terms: Any, who: str) -> dict:
    """The member approves the partner and what a standing request may cost without asking again: {max_unit, max_month, currency}."""
    if not caller.is_member(who):
        raise bizproc.Refused(WORDS["member_only"])
    errs: list[str] = []
    terms = {} if terms is None else terms
    clean: dict[str, Any] = {"currency": currency_of(b)}
    if not isinstance(terms, dict) or set(terms) - set(TERM_FIELDS):
        raise bizproc.Invalid(f"terms: an object with {', '.join(TERM_FIELDS)}")
    for k in ("max_unit", "max_month"):
        if terms.get(k) is not None:
            n = bizproc._num(terms[k])
            if n is None or not 0 <= n <= 1e9:
                errs.append(f"{k}: an amount, 0 or more")
            clean[k] = n
    if terms.get("currency") is not None:
        clean["currency"] = str(terms["currency"]).strip().upper()
        if not _CURRENCY.match(clean["currency"]):
            errs.append(f"currency: its code, such as {currency_of(b)}")
    if errs:
        raise bizproc.Invalid(errs)
    now = time.time()
    with bizproc._lock:
        p = _open(b, partner_id)
        _write(p, terms=clean, approved_at=now, approved_by=who,
               status="live" if p["status"] in IN_USE and p["checked_at"] else p["status"])
        if p["status"] == "live":
            _once_done(b, p, now)
        _refresh_task(b, p)
    events.emit("user", "Execute: " + WORDS["approved"].format(name=p["name"], terms=terms_words(b, p)),
                business_id=b["id"])
    _finish(b, files=True)
    return get(b, p["id"])


def terms_words(b: dict, p: dict) -> str:
    """What the member approved for a partner and what still waits for the member: `allowance` in one or two plain sentences."""
    w, t = WORDS["terms"], p["terms"] or {}
    if not p["approved_at"]:
        return w["not_yet"]
    cur = str(t.get("currency") or currency_of(b))
    unit, month = bizproc._num(t.get("max_unit")), bizproc._num(t.get("max_month"))
    key = "none" if unit is None and month is None else "no_unit" if unit is None else "no_month" if month is None \
        else "both" if unit > 0 and month > 0 else "zero"
    return w[key].format(unit=_money(unit or 0, cur), month=_money(month or 0, cur), currency=cur)


def month_spend(b: dict, partner_id: int, currency: str, now: float | None = None, *,
                skip_action: int | None = None) -> float:
    since = (now or time.time()) - MONTH_DAYS * DAY
    r = db.q1(f"SELECT COALESCE(SUM(amount), 0) n FROM bizproc_actions WHERE business_id=? AND partner_id=? AND "
              f"status IN ({','.join('?' * len(SPENT))}) AND UPPER(currency)=? AND id!=? AND COALESCE(NULLIF(MAX("
              "COALESCE(json_extract(result, '$.sent_at'), 0), COALESCE(json_extract(result, '$.approved_at'), 0)), 0), "
              "created_at)>=?",
              (b["id"], partner_id, *SPENT, currency, skip_action or 0, since))
    return float((r or {}).get("n") or 0.0)


def allowance(b: dict, partner: Any, amount: Any, qty: Any, *, currency: str | None = None,
              action_id: int | None = None) -> tuple[bool, str]:
    """May a standing request of this cost go to the partner without asking the member?"""
    w = WORDS["allow"]
    try:
        p = get(b, partner.get("id") if isinstance(partner, dict) else partner)
    except bizproc.Invalid as e:
        return False, "; ".join(e.errors)
    if p["status"] in CLOSED:
        return False, w["closed"].format(name=p["name"])
    if not p["approved_at"]:
        return False, w["not_approved"].format(name=p["name"])
    n = bizproc._num(amount)
    if n is None or n < 0:
        return False, w["bad"]
    if n == 0:
        return True, w["free"]
    t = p["terms"]
    cur = str(t.get("currency") or currency_of(b))
    if currency is not None and str(currency).strip().upper() != cur:
        return False, w["currency"].format(has=_line(currency, 8), want=cur)
    units = bizproc._num(qty)
    if units is None or units <= 0:
        return False, w["qty"]
    top_unit, top_month = bizproc._num(t.get("max_unit")), bizproc._num(t.get("max_month"))
    if top_unit is None:
        return False, w["no_unit"]
    if top_month is None:
        return False, w["no_month"]
    if n / units > top_unit + 1e-9:
        return False, w["unit"].format(has=_money(n / units, cur), max=_money(top_unit, cur))
    total = month_spend(b, p["id"], cur, skip_action=action_id) + n
    if total > top_month + 1e-6:
        return False, w["month"].format(total=_money(total, cur), max=_money(top_month, cur))
    return True, w["ok"].format(unit=_money(n / units, cur), total=_money(total, cur), max=_money(top_month, cur))


def _brief_of(b: dict, p: dict, body: str) -> str:
    """The robot's own text of a set-up item: without what the app put above and below it."""
    W = WORDS["task"]
    for foot in (W["approve"].format(name=short_names(b["id"])[p["id"]]), W["approve_was"].format(name=p["name"])):
        body = body.removesuffix("\n\n" + foot)
    head = W["steps"].format(name=p["name"], steps="\n").split("\n")[0]
    return body.split("\n\n", 1)[1] if body.startswith(head) and "\n\n" in body else body


def task_closed(t: dict, op: str, who: str) -> None:
    """app.task_op: a partner's set-up task done (the partner is checked now), opened again, or put away (it stays put away; the partner waits as it is)."""
    try:
        ref = str(t.get("ref") or "")
        if not ref.startswith(TASK_REF) or t.get("list") != "checklist" or op not in ("done", "reopen", "dismiss"):
            return
        b = db.business(t["business_id"])
        if not b:
            return
        with bizproc._lock:
            p = bizproc.partner_rows(b["id"]).get(int(ref[len(TASK_REF):]))
            if not p or p["task_id"] != t["id"]:
                return
            if not caller.is_member(who):
                db.update("tasks", "id", t["id"], {"status": t["status"], "updated_at": time.time()})
                events.state(b["id"], "tasks")
                return
            if op == "reopen" and not p["brief"] and p["status"] in IN_USE and _carried(b["id"], p["id"]) and \
                    not _nothing_to_set_up(b, p):
                _write(p, brief=_brief_of(b, p, str(t.get("body") or ""))[:BRIEF_MAX],
                       status="setup" if p["status"] != "live" else "live")
            elif op == "done" and p["status"] in ("chosen", "setup"):
                _write(p, status="checking", checked_at=None)
            elif op == "reopen" and p["status"] == "checking":
                _write(p, status="setup", checked_at=None)
        _finish(b)
    except Exception as e:
        events.emit("error", f"the partner's set-up task #{t.get('id')} could not be recorded: {type(e).__name__}: {e}",
                    business_id=t.get("business_id"))



def _facts_view(p: dict, now: float) -> dict:
    old = set(_stale_names(p, now))
    return {n: {**p["facts"][n], "label": FACTS[n]["label"], "words": _say(p["facts"][n]),
                "source_words": WORDS["source"].get(p["facts"][n].get("source"), ""), "stale": n in old}
            for n in FACTS if isinstance(p["facts"].get(n), dict)}


def view(b: dict) -> dict:
    from . import bizproc_tasks
    bid, now, names = b["id"], time.time(), short_names(b["id"])
    ps = bizproc.partner_rows(bid)
    steps = ((bizproc.current(bid) or {}).get("doc") or {}).get("steps") or []
    rows = bizproc.step_rows(bid) if ps else {}
    tasks = {t["id"]: t["status"] for t in db.q("SELECT id, status FROM tasks WHERE business_id=? AND ref LIKE ?",
                                                (bid, f"{TASK_REF}%"))} if ps else {}
    out = []
    for p in ps.values():
        st, task = p["status"], tasks.get(p["task_id"] or 0, "")
        label = WORDS["waits_approval"] if st == "checking" and p["checked_at"] and not p["approved_at"] else \
            WORDS["waits_check" if p["approved_at"] else "waits_both"] if st == "checking" and not p["checked_at"] else \
            WORDS["task_away"] if st == "setup" and task == "dismissed" else WORDS["status"].get(st, st)
        can = [] if st in CLOSED else (["approve"] if st in IN_USE else []) + \
            (["confirm"] if st in ("chosen", "setup", "checking") and not p["checked_at"] else []) + ["drop"]
        out.append({"id": p["id"], "name": p["name"], "short": names[p["id"]],
                    "approve": bizproc_tasks._whole(b, bizproc_tasks.terms_action(b, p, names[p["id"]]))
                    if "approve" in can else None, "kind": p["kind"], "status": st, "label": label,
                    "steps": p["steps"], "carries": [{"key": s["key"], "title": s["title"]} for s in steps if
                                                     (rows.get(s["key"]) or {}).get("partner_id") == p["id"]],
                    "location": p["location"], "site": p["site"], "contact": p["contact"], "why": p["why"],
                    "facts": _facts_view(p, now), "legs": p["legs"], "score": p["score"], "terms": p["terms"],
                    "terms_words": terms_words(b, p),
                    "approved": bool(p["approved_at"]), "checked_at": p["checked_at"], "task_id": p["task_id"],
                    "task": task, "brief": p["brief"], "can": can})
    order = {s: i for i, s in enumerate(("live", "checking", "setup", "chosen", "candidate", "refused", "dropped"))}
    out.sort(key=lambda r: (order.get(r["status"], 9), r["name"].lower()))
    return {"rows": vault.redact_deep(out)}
