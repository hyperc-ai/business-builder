from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import bizproc, caller, db, events, secretscan, vault

DAY = 86400.0
KINDS = ("charge", "proceeds", "refund", "claim", "deposit", "paid", "received", "adjust")
SIGN = {"charge": -1, "proceeds": 1, "refund": 1, "claim": 1, "paid": 1, "received": -1}
PAYMENTS = ("paid", "received")
BILLS = {"charge": "bill", "refund": "refund", "claim": "claim"}
BILLED = ("billed", "settled", "disputed")
POST_STATUS = ("expected", "billed", "settled", "disputed")
AMOUNT_MAX = 1e9
REF_MAX, WHY_MAX, EVIDENCE_MAX = 200, 1000, 8000
CURRENCY_RE = re.compile(r"^[A-Z][A-Z0-9]{2,7}$")
OWN_REF = "app-"
PAY_REF = "process-pay:"
PAY_LEAD_S = 2 * DAY
SAME_PAYMENT_S = 14 * DAY
RECEIVABLE_S = 30 * DAY
RECEIVABLE_GRACE_S = 3 * DAY
ROBOT_FIRST_S = 2 * DAY
QUIET_S = 14 * DAY
TAKES = "fees_from_sales"
TAKEN_KINDS = ("charge", "received")
TOLERANCE_ABS, TOLERANCE = Decimal("0.01"), Decimal("0.005")
CENT = Decimal("0.01")
VIEW_ENTRIES, VIEW_STATEMENTS = 100, 20
SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP"}

WORDS = {
    "kind": {"charge": "Fee or bill", "proceeds": "Sales money", "refund": "Refund", "claim": "Claim",
             "deposit": "Deposit", "paid": "You paid", "received": "They paid you", "adjust": "Correction"},
    "status": {"expected": "Expected, not billed yet", "billed": "Open", "settled": "Settled", "disputed": "Disputed",
               "void": "Not counted", "taken": "Taken from your sales money"},
    "statement": {"matched": "Agrees with your records", "differs": "Differs from your records",
                  "accepted": "Accepted by you"},
    "sign": {"charge": "a charge is what you owe the partner: 0 or a negative number",
             "proceeds": "sales money is what the partner owes you: 0 or a positive number",
             "refund": "a refund is what the partner owes you: 0 or a positive number",
             "claim": "a claim is what the partner owes you: 0 or a positive number",
             "paid": "a payment to the partner is a positive number (it takes away what you owe)",
             "received": "a payment from the partner is a negative number (it takes away what they owe)",
             "deposit": "a deposit is positive when the partner holds your money, negative when you hold theirs",
             "adjust": "a correction is not 0"},
    "partner": "partner: this business has no partner {pid}",
    "flow": "flow_id: this business has no portfolio in its process with the id {fid}",
    "step": "step: this business's process has no step “{step}”",
    "number": "a number up to {max:,.0f}, not text, true or false",
    "when": "{field}: a date such as 2026-12-31, or a time in seconds",
    "secret": "{field}: it holds a password, key or token. Keep it in the Vault and name the entry instead",
    "ref_taken": "ref: “{ref}” is already recorded as {what}. Send a correction as kind adjust with its own ref",
    "own_ref": "ref: a ref that starts with “app-” is the app's own",
    "payment_evidence": "evidence: say where the payment is seen (a page, a message, a transaction id)",
    "covers": "evidence.covers: no expected entry with the ref {refs}",
    "member_only": "Only the member can do this.",
    "unknown_entry": "this business has no entry {id}",
    "unknown_statement": "this business has no statement {id}",
    "why": "why: say the reason",
    "left_out": "a test portfolio, or one paid without money: it is not part of a partner's account",
    "not_billed": "Only an open entry can be settled. This one is: {status}.",
    "not_a_payment": "A payment cannot be settled or disputed. If it is wrong, take it out instead.",
    "void_robot": "Only the member can take out an entry that was billed. Dispute it instead.",
    "pending": "This is the payment you are being asked for. Close its checklist item instead.",
    "already_void": "This entry is already taken out.",
    "not_disputed": "This entry is not disputed.",
    "sign_turned": "stated: the total looks turned round. A minus means you owe the partner; your own records say "
                   "{ours}",
    "statement_taken": "ref: the statement “{ref}” is already recorded with the total {stated}",
    "not_differs": "This statement needs no decision: {status}.",
    "pay_title": "Pay {name} {amount}",
    "pay_done": "Pay it yourself, then press “I paid it”. It records exactly {amount} as paid. The app never pays anyone.",
    "pay_recorded": "You paid {name} {amount}. It is recorded.",
    "pay_agent": "{who} closed “{title}”. Only you can say that a payment was made, so it is open again.",
    "pay_taken": "Nothing to pay: {name} takes its fees out of your sales money itself.",
    "pay_was": "What this asked before:",
    "pay_gone": "The item to pay {name} was already put away, so no payment was recorded.",
    "receivable": "{name} owes you {amount} and it is late",
    "receivable_body": "{name} owes you {amount} after everything you owe them. {due}. Ask them when they pay it. When "
                       "the money arrives, settle the entries under “Accounts with partners”.",
    "due": "It was due on {day}",
    "since": "It has been open since {day}",
    "receivable_over": "nothing is late any more",
    "statement_title": "The statement of {name} differs by {diff}",
    "statement_body": "Statement {ref} of {name} says {stated}. Your records say {ours}. The difference is {diff}.",
    "statement_missing": "Not in your records: {refs}.",
    "statement_disputed": "Disputed entries worth {amount} are left out of your records' total. Accepting the statement "
                          "accepts them too.",
    "statement_elsewhere": "Entries worth {amount} of this period belong to another statement already, so they are left "
                           "out here. Accepting this one adds the difference on top of them.",
    "statement_undated": "These were recorded after its period, and nobody gave them a date: {refs}. If the statement "
                         "counts one of them already, record it again with its date.",
    "statement_found": "The robot looked at it: {found}",
    "statement_next": "Accept the statement if the partner is right. If not, dispute the entry that is wrong.",
    "statement_adjust": "difference to statement {ref}",
    "statement_over": "the statement agrees",
    "statement_accepted": "accepted by the member",
    "dispute_title": "A bill of {name} is disputed: {amount}",
    "dispute_body": "{what} {ref} of {name}, {amount}. Why it is disputed: {why}. It is left out of what you pay until "
                    "it is settled with the partner.",
    "dispute_over": "the dispute is over",
    "you_owe": "you owe {amount}", "they_owe": "they owe you {amount}", "even": "nothing is owed",
    "robot_quiet": "The robot could not settle this within two days.",
    "billed_as": "billed as {ref}",
    "pay_changed": "What you owe {name} changed to {amount} before you pressed the button, so nothing was recorded. "
                   "If you paid the earlier amount, settle the entries you paid on the Execute tab.",
    "resolve_adjust": "the amount agreed for {ref}, which was paid on the spot",
    "spot_back": "{ref} was paid on the spot and taken out",
    "maybe_same": "the statement {ref} may count this {what} already. If it does, take the {what} out. If the {what} is "
                  "for something else, end the dispute",
    "dated": "its date is known now",
    "ask_again": "Nothing is changed yet. {why} once more.",
}



def _cents(v: Any) -> Decimal:
    d = Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)
    return d if d else Decimal("0.00")


def _sum(rows: list[dict], field: str = "amount") -> Decimal:
    return sum((_cents(r[field]) for r in rows), Decimal("0.00"))


def money(v: Any, currency: str = "USD") -> str:
    d = _cents(v)
    sign = "-" if d < 0 else ""
    return f"{sign}${abs(d):,.2f}" if currency == "USD" else f"{sign}{abs(d):,.2f} {currency}"


def _when(v: Any, *, end: bool = False) -> float | None:
    """A date (its last second with `end`) or a time in seconds; None for anything else."""
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.strip()):
        try:
            t = datetime.strptime(v.strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            return None
        return t + DAY - 0.001 if end else t
    n = bizproc._num(v)
    return n if n is not None and 0 < n < 4102444800 else None


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _quote(text: Any, cap: int = 120) -> str:
    s = re.sub(r"[`<>\[\]*|]|\s+", " ", str(vault.redact(str(text or ""))))
    s = re.sub(r" +", " ", s.replace("://", ": //")).strip()
    return re.sub(r"^(?:(?:#+|[-+]) )+", "", s)[:cap]


def _errors_of(fields: dict[str, Any]) -> list[str]:
    return [WORDS["secret"].format(field=k) for k, v in fields.items() if v and secretscan.find(str(v))]


def _clean_evidence(raw: Any, errs: list[str]) -> dict:
    if raw is None or raw == "":
        return {}
    ev = {"text": raw} if isinstance(raw, str) else raw
    if not isinstance(ev, dict):
        errs.append("evidence: an object or a sentence")
        return {}
    if "app" in ev:
        errs.append("evidence.app: the app's own")
    try:
        text = json.dumps(ev, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError):
        errs.append("evidence: plain JSON with finite numbers")
        return {}
    if len(text) > EVIDENCE_MAX:
        errs.append(f"evidence: at most {EVIDENCE_MAX} characters. Name the file instead")
    errs += _errors_of({"evidence": text})
    return json.loads(text)


def _member(who: str) -> None:
    if not caller.is_member(who):
        raise bizproc.Refused(WORDS["member_only"])



def _entry(r: dict | None) -> dict | None:
    return {**r, "evidence": db.jload(r.get("evidence"), {}) or {}} if r else None


def _rows(where: str, args: tuple | list) -> list[dict]:
    return [_entry(r) for r in db.q(f"SELECT * FROM bizproc_entries WHERE {where} ORDER BY id", args)]


def _app(r: dict) -> dict:
    return dict((r["evidence"] or {}).get("app") or {})


def _write(r: dict, *, app: dict | None = None, **fields: Any) -> None:
    """Change an entry, in the table and in `r`."""
    if app is not None:
        fields["evidence"] = {**{k: v for k, v in r["evidence"].items() if k != "app"}, **({"app": app} if app else {})}
    r.update(fields, updated_at=time.time())
    db.update("bizproc_entries", "id", r["id"], {
        **{k: db.jdump(v) if k == "evidence" else v for k, v in fields.items()}, "updated_at": r["updated_at"]})


def _insert(bid: str, partner_id: int, **fields: Any) -> dict:
    now = time.time()
    row = {"business_id": bid, "partner_id": partner_id, "at": now, "created_at": now, "updated_at": now, **fields}
    row["evidence"] = db.jdump(row.get("evidence") or {})
    return _entry(db.q1("SELECT * FROM bizproc_entries WHERE id=?", (db.insert("bizproc_entries", row),)))


def _need(b: dict, entry_id: Any) -> dict:
    n = entry_id if isinstance(entry_id, int) and not isinstance(entry_id, bool) else None
    r = _rows("id=? AND business_id=?", (n, b["id"]))
    if not r:
        raise bizproc.Invalid(WORDS["unknown_entry"].format(id=entry_id))
    if _pending(r[0]):
        raise bizproc.Refused(WORDS["pending"])
    return r[0]


def _pending(r: dict) -> bool:
    return r["ref"].startswith(OWN_REF + "pay:") and r["status"] in ("expected", "void")


def _partner(b: dict, partner_id: Any) -> dict | None:
    if isinstance(partner_id, bool) or not isinstance(partner_id, int):
        return None
    return bizproc.partner_rows(b["id"]).get(partner_id)


def _fact(partner: dict, key: str) -> float | None:
    f = (partner.get("facts") or {}).get(key)
    n = bizproc._num(f.get("value")) if isinstance(f, dict) else None
    return n if n is not None and n >= 0 else None


def _left_out(flow: dict | None) -> bool:
    """A test portfolio, or one paid with a checkout code: its units are followed, its money is nobody's."""
    if not flow:
        return False
    from . import autopay, test_trades
    t = db.q1("SELECT * FROM trades WHERE id=?", (flow["trade_id"],))
    return bool(t and (test_trades.is_test(t) or autopay.no_money(t)))


def _balance_rows(partner_id: int, currency: str) -> list[dict]:
    return _rows("partner_id=? AND currency=? AND status='billed'", (partner_id, currency))



def _square(rows: list[dict]) -> bool:
    """These open entries sum to exactly nothing: they are settled together."""
    if not rows or _sum(rows) or any(r["status"] != "billed" for r in rows):
        return False
    group, now = max(r["id"] for r in rows), time.time()
    for r in rows:
        _write(r, status="settled", settled_at=now, app={**_app(r), "group": group})
    return True


def _unsquare(r: dict) -> list[int]:
    """One entry of a settled group changes: the whole group is open again, for the group no longer sums to nothing."""
    group = _app(r).get("group")
    if group is None:
        return []
    ids = []
    for x in _rows("partner_id=? AND currency=? AND status='settled'", (r["partner_id"], r["currency"])):
        if _app(x).get("group") == group:
            _write(x, status="billed", settled_at=None, app={k: v for k, v in _app(x).items() if k != "group"})
            ids.append(x["id"])
    r.update(_rows("id=?", (r["id"],))[0])
    return ids


def _claim(b: dict, bill: dict, rows: list[dict], dated: float | None) -> None:
    """A bill takes the place of what stood for it: what was expected, what a statement billed already, and the part of an accepted statement's correction that was for it."""
    parts, opened, held, news = _cover(b, bill, rows)
    if news and _app(bill).get("undated"):
        _write(bill, at=max(at for at, _ in news), app={k: v for k, v in _app(bill).items() if k != "undated"})
    _correct(b, bill, parts, news, dated, opened, held)


def _cover(b: dict, bill: dict, rows: list[dict]) -> tuple[dict[int, Decimal], set[int], str,
                                                                    list[tuple[float, Decimal]]]:
    """A bill takes the place of what was expected."""
    app = _app(bill)
    had = app.get("expected") or {"amount": 0.0, "refs": []}
    amount, refs, matched = _cents(had["amount"]), list(had["refs"]), float(app.get("matched") or 0)
    declared = app.get("qty")
    parts: dict[int, Decimal] = {}
    opened: set[int] = set()
    held, news = "", []
    for e in rows:
        e = _rows("id=?", (e["id"],))[0]
        q = bizproc._num(_app(e).get("qty"))
        room = float("inf") if declared is None else declared - matched
        if room <= 1e-9:
            break
        opened |= set(_unsquare(e))
        ea, sid = _app(e), _app(e).get("by_statement")
        whole = _cents(e["amount"])
        take = q if q is None or q <= room + 1e-9 else room
        part = whole if take == q else _cents(whole * Decimal(str(take)) / Decimal(str(q)))
        left, done = whole - part, take == q
        by = {**(ea.get("covered_by") or {}), str(bill["id"]): {
            "qty": take, "amount": float(part), "was": "billed" if sid else "expected"}}
        ea = {**ea, "covered_by": by, **({} if q is None else {"qty": 0 if done else q - take})}
        if sid:
            parts[sid] = parts.get(sid, Decimal("0.00")) + part
            ea = {**ea, "expected": {**ea["expected"], "amount": float(left)}, **(
                {} if q is None else {"matched": ea["qty"]})}
        else:
            news.append((e["at"], part))
        if e["status"] == "disputed":
            held = held or str((ea.get("dispute") or {}).get("why") or "")
        _write(e, amount=float(left), status="void" if done else e["status"],
               why=WORDS["billed_as"].format(ref=bill["ref"]) if done else e["why"], app=ea)
        if done:
            bizproc.close_issue(b, f"dispute:{e['id']}", WORDS["billed_as"].format(ref=_quote(bill["ref"])))
        amount += part
        refs.append(e["ref"])
        matched += take or 0
    if len(refs) > len(had["refs"]):
        _write(bill, app={**app, "matched": matched, "expected": {
            "amount": float(amount), "difference": float(_cents(bill["amount"]) - amount), "refs": refs}})
    return parts, opened, held, news


def _correct(b: dict, bill: dict, parts: dict[int, Decimal], news: list[tuple[float, Decimal]], dated: float | None,
             opened: set[int], held: str) -> None:
    whole, zero = _cents(bill["amount"]), Decimal("0.00")
    done_before = whole if bill["statement_id"] is not None else _cents(_app(bill).get("agreed") or 0)
    agreed = done_before + sum(parts.values(), zero)
    rest, listed, sids = whole - agreed, None, []
    for c in _rows("partner_id=? AND currency=? AND kind='adjust' AND ref LIKE ? AND "
                   "json_extract(evidence, '$.app.void_by') IS NULL",
                   (bill["partner_id"], bill["currency"], OWN_REF + "statement:%")):
        c = _rows("id=?", (c["id"],))[0]
        s = _statement(db.q1("SELECT * FROM bizproc_statements WHERE id=?", (c["statement_id"],)))
        if not s:
            continue
        missing, mine = _app(c).get("missing") or [], _cents(c["amount"])
        by_period = not s["evidence"].get("refs")
        newer = sum((x for at, x in news if not (by_period and _in_period(s, dated or at))), zero)
        unclaimed = _sum(_rows("partner_id=? AND currency=? AND status!='void' AND "
                               "json_extract(evidence, '$.app.by_statement')=?",
                               (bill["partner_id"], bill["currency"], s["id"])))
        room = mine + unclaimed
        its = by_period and (s["status"] == "accepted" or not unclaimed) and any(
            _in_period(s, t) for t in ([dated] if dated else [at for at, _ in news]))
        had, over = parts.get(s["id"], zero), rest - newer
        if bill["ref"] in missing:
            part, listed = whole, s["id"]
        elif over and (s["id"] in parts or its) and (had + over) * (had + room) > 0:
            part = min(had + over, had + room, key=abs) - had
            part = max(min(part, max(over, zero)), min(over, zero))
            if not part:
                continue
            rest, agreed = rest - part, agreed + part
        else:
            continue
        opened |= set(_unsquare(c))
        app, left = _app(c), mine - part
        missing = [x for x in missing if x != bill["ref"]]
        done = not left and not missing
        app["covered_by"] = {**(app.get("covered_by") or {}), str(bill["id"]): {
            "qty": None, "amount": float(part), "was": "billed", **({"ref": bill["ref"]} if listed == s["id"] else {})}}
        if c["status"] == "disputed":
            held = held or str((app.get("dispute") or {}).get("why") or "")
        _write(c, amount=float(left), status="void" if done else "billed" if c["status"] == "void" else c["status"],
               app={**app, "missing": missing}, why=WORDS["billed_as"].format(ref=bill["ref"]) if done else
               WORDS["statement_adjust"].format(ref=s["ref"]))
        if done:
            bizproc.close_issue(b, f"dispute:{c['id']}", WORDS["billed_as"].format(ref=_quote(bill["ref"])))
        sids.append(s["id"])
    sids = [listed] if listed else [*parts, *sids]
    if sids and (listed or agreed == whole or parts and not news):
        _write(bill, statement_id=bill["statement_id"] or sids[0])
    elif sids:
        _write(bill, app={**_app(bill), "agreed": float(agreed)})
    if held and bill["status"] == "billed":
        _write(bill, status="disputed", app={**_app(bill), "dispute": {"why": held, "by": "the app",
                                                                       "at": time.time()}})
        _dispute_issue(b, bill, held)
    if opened:
        _square([r for i in sorted(opened | {bill["id"]}) for r in _rows("id=?", (i,)) if r["status"] != "void"])
        bill.update(_rows("id=?", (bill["id"],))[0])


def _uncover(b: dict, bill: dict) -> None:
    """The bill was wrong: what it stood for is expected again, or owed again where a statement had billed it."""
    for e in _rows("partner_id=? AND json_extract(evidence, '$.app.covered_by') IS NOT NULL", (bill["partner_id"],)):
        mine = _app(e)["covered_by"].get(str(bill["id"]))
        was = (mine or {}).get("was") or "expected"
        if not mine or _app(e).get("void_by") or e["status"] != "void" and (e["status"] == "expected") != (
                was == "expected"):
            continue
        _unsquare(e)
        ea = _app(e)
        by = {k: v for k, v in ea.pop("covered_by").items() if k != str(bill["id"])}
        amount = _cents(e["amount"]) + _cents(mine["amount"])
        if by:
            ea["covered_by"] = by
        if mine["qty"] is not None:
            ea["qty"] = (ea.get("qty") or 0) + mine["qty"]
        if mine.get("ref"):
            ea["missing"] = [*(ea.get("missing") or []), mine["ref"]]
        if ea.get("by_statement"):
            ea["expected"] = {**ea["expected"], "amount": float(amount)}
            ea.update({"matched": ea["qty"]} if mine["qty"] is not None else {})
        _write(e, amount=float(amount), status=was if e["status"] == "void" else e["status"],
               why="" if e["status"] == "void" else e["why"], app=ea)


def _same_step(r: dict, statuses: tuple[str, ...]) -> list[dict]:
    """The other charges for the same portfolio and step (and line, when both name one)."""
    marks = ",".join("?" for _ in statuses)
    line = r["evidence"].get("line")
    return [x for x in _rows(f"partner_id=? AND currency=? AND kind='charge' AND flow_id=? AND step=? AND id!=? AND "
                             f"status IN ({marks})",
                             (r["partner_id"], r["currency"], r["flow_id"], r["step"], r["id"], *statuses))
            if not line or not x["evidence"].get("line") or x["evidence"]["line"] == line]


def _fits(bill: dict, dated: float | None, r: dict) -> tuple[bool, bool, bool]:
    """How well a bill and an expected charge go together, the best first: the same day; what the statement of the bill's date billed already, before other work; the same units."""
    return (bool(dated) and abs(r["at"] - (dated or 0)) > DAY / 2, bool(dated) and not _app(r).get("by_statement"),
            _app(bill).get("qty") != _app(r).get("qty"))


def _stood_for(bill: dict, dated: float | None) -> tuple[list[dict], dict | None]:
    """What a bill for a portfolio's step is the bill of: what was expected of it, and what a statement billed before any bill came."""
    exp, old, other = _same_step(bill, ("expected",)), [], None
    for r in _same_step(bill, BILLED):
        if sid := _app(r).get("by_statement"):
            s = _statement(db.q1("SELECT * FROM bizproc_statements WHERE id=?", (sid,)))
            if not dated or not s or _in_period(s, dated):
                old.append(r)
            else:
                other = s
    if not (exp and old) or _app(bill).get("qty") is not None:
        return sorted(old + exp, key=lambda r: _fits(bill, dated, r)), None if old or exp else other
    return min((old, exp, old + exp), key=lambda rows: abs(_sum(rows) - _cents(bill["amount"]))), None


def _sold_at(bid: str) -> list[str]:
    """The sites where the business sells and its money comes in, by its scheme."""
    from . import scheme
    steps = ((scheme.latest(bid) or {}).get("doc") or {}).get("steps") or []
    return [h for s in steps if s.get("side") in ("sell", "both") and
            s.get("role") in ("liquidation", "payment", "deals") and (h := scheme.host(s.get("url")))]


def _own_way(bid: str, partner_id: int) -> str:
    """Does this partner take its fees out of the sales money it holds for us?"""
    from . import scheme
    p = bizproc.partner_rows(bid).get(partner_id) or {}
    f = (p.get("facts") or {}).get(TAKES)
    if isinstance(f, dict) and isinstance(f.get("value"), bool):
        return "said" if f["value"] else "no"
    site = scheme.host(p.get("site"))
    return "sells" if site and any(scheme._same_site(site, h) for h in _sold_at(bid)) else ""


def _by_itself(way: str, r: dict) -> bool:
    """The partner sets this entry off against our sales money: nobody pays it by hand."""
    if way not in ("said", "sells") or not (r["kind"] in TAKEN_KINDS or r["kind"] == "adjust" and r["amount"] < 0):
        return False
    return way == "said" or not r["due_at"] or r["due_at"] - r["at"] <= DAY


def _take(b: dict, partner_id: int, ccy: str) -> bool:
    """Book what a partner took out of our sales money as paid."""
    way = _own_way(b["id"], partner_id)
    if not way:
        return False
    rows = _rows("partner_id=? AND currency=? AND status IN ('billed','settled','disputed')", (partner_id, ccy))
    counted = [r for r in rows if r["status"] != "settled" or _app(r).get("group") is not None]
    money_in = [r["at"] for r in counted if r["kind"] == "proceeds" or r["kind"] == "deposit" and not r["due_at"]]
    since, now, changed = min(money_in) - DAY if money_in else float("inf"), time.time(), False
    owed = any(r["amount"] > 0 for r in counted)
    for r in rows:
        app = _app(r)
        alone = r["at"] < since and not (owed and r["kind"] == "received")
        if r["status"] == "billed" and alone and _by_itself(way, r):
            _write(r, status="settled", settled_at=now, app={**app, "taken": True})
        elif r["status"] == "settled" and app.get("taken") and (way == "no" or not alone):
            _write(r, status="billed", settled_at=None, app={k: v for k, v in app.items() if k != "taken"})
        else:
            continue
        changed = True
    return changed


def _to_pay(way: str, rows: list[dict], now: float) -> dict:
    """The account (`_account`), where what a partner takes by itself is never something to pay."""
    a = _account(rows, now)
    if way in ("said", "sells") and a["pay"]:
        own = _account([r for r in rows if not _by_itself(way, r)], now)
        if own["pay"] < a["pay"]:
            a.update(pay=own["pay"], covers=own["covers"])
    return a


def _after(b: dict, partner_id: int, currency: str) -> None:
    """After every write to an account: book what the partner took by itself, settle the account when it is even, keep the open payment item true, redraw the tab."""
    now = time.time()
    _take(b, partner_id, currency)
    _square([r for r in _balance_rows(partner_id, currency) if not _held(r, now)])
    if db.q1("SELECT 1 FROM bizproc_entries WHERE partner_id=? AND currency=? AND kind='paid' AND status='expected'",
             (partner_id, currency)):
        _pay_item(b, partner_id, currency, now)
    events.state(b["id"], bizproc.SIGNAL)



def _amount(kind: str, raw: Any, errs: list[str], field: str = "amount") -> Decimal:
    n = bizproc._num(raw)
    if n is None or abs(n) > AMOUNT_MAX:
        errs.append(f"{field}: " + WORDS["number"].format(max=AMOUNT_MAX))
        return Decimal("0.00")
    d = _cents(n)
    if kind in KINDS and (d * SIGN.get(kind, 0) < 0 or (not d and kind in ("paid", "received", "deposit", "adjust"))):
        errs.append(f"{field}: {WORDS['sign'][kind]}")
    return d


def _currency(b: dict, raw: Any, errs: list[str]) -> str:
    c = _own_currency(b) if raw is None else str(raw).strip().upper()
    if not CURRENCY_RE.match(c):
        errs.append("currency: a code such as USD")
    return c


def _own_currency(b: dict) -> str:
    from . import bizproc_partner
    return bizproc_partner.currency_of(b)


def _ref(raw: Any, errs: list[str]) -> str:
    ref = re.sub(r"\s+", " ", str(raw if raw is not None else "")).strip()
    if isinstance(raw, bool) or not ref or len(ref) > REF_MAX or re.search(r"[\x00-\x1f\x7f]", ref):
        errs.append(f"ref: the bill's or event's own id, 1 to {REF_MAX} characters")
    elif ref.startswith(OWN_REF):
        errs.append(WORDS["own_ref"])
    return ref[:REF_MAX]


def post(b: dict, partner_id: int, *, kind: str, amount: Any, ref: str, status: str = "billed", currency: str | None = None,
         flow_id: int | None = None, step: str = "", due_at: Any = None, by: str, why: str = "", evidence: Any = None,
         at: Any = None) -> dict:
    """Record one entry of a partner's account; the entry comes back, with `new`: whether this call made it."""
    errs: list[str] = []
    bid = b["id"]
    if kind not in KINDS:
        errs.append(f"kind: one of {', '.join(KINDS)}")
    if status not in POST_STATUS:
        errs.append(f"status: one of {', '.join(POST_STATUS)}")
    amt, ccy, ref = _amount(kind, amount, errs), _currency(b, currency, errs), _ref(ref, errs)
    p = _partner(b, partner_id)
    if not p:
        errs.append(WORDS["partner"].format(pid=str(partner_id)[:40]))
    flow = None
    if flow_id is not None:
        flow = None if isinstance(flow_id, bool) or not isinstance(flow_id, int) else db.q1(
            "SELECT * FROM bizproc_flows WHERE id=? AND business_id=?", (flow_id, bid))
        if not flow:
            errs.append(WORDS["flow"].format(fid=str(flow_id)[:40]))
    step = str(step or "")
    if step and not db.q1("SELECT 1 FROM bizproc_steps WHERE business_id=? AND key=?", (bid, step)):
        errs.append(WORDS["step"].format(step=step[:40]))
    due, when = _when(due_at, end=True), _when(at)
    if due_at is not None and due is None:
        errs.append(WORDS["when"].format(field="due_at"))
    if at is not None and when is None:
        errs.append(WORDS["when"].format(field="at"))
    why = bizproc._text(why, WHY_MAX)
    ev = _clean_evidence(evidence, errs)
    errs += _errors_of({"ref": ref, "why": why})
    if (kind == "adjust" or status == "disputed") and not why:
        errs.append(WORDS["why"])
    if kind in PAYMENTS:
        if status in ("expected", "disputed"):
            errs.append("status: a payment is recorded when it happened (billed)")
        if not ev and not (caller.is_member(by) or by in ("app", "the app")):
            errs.append(WORDS["payment_evidence"])
    qty = ev.get("qty")
    if qty is not None and not ((q := bizproc._num(qty)) is not None and 0 < q <= AMOUNT_MAX):
        errs.append("evidence.qty: the units it is for, more than 0")
    covers = ev.get("covers")
    if covers is not None and not (isinstance(covers, list) and all(isinstance(x, str) for x in covers)):
        errs.append("evidence.covers: a list of refs")
        covers = None
    if errs:
        raise bizproc.Invalid(errs)
    status = "billed" if kind in PAYMENTS else status
    if due is None and status == "billed" and kind not in PAYMENTS and kind != "deposit":
        terms = _fact(p, "terms_days")
        due = (when or time.time()) + terms * DAY if terms is not None else None
    if qty is not None:
        ev["qty"] = bizproc._num(qty)
    with bizproc._lock:
        old = _entry(db.q1("SELECT * FROM bizproc_entries WHERE partner_id=? AND ref=?", (partner_id, ref)))
        if old:
            return _again(b, old, kind=kind, amt=amt, ccy=ccy, status=status, due=due, by=by, why=why, ev=ev,
                          flow_id=flow_id, step=step, dated=when)
        if kind in PAYMENTS and (seen := _seen_payment(partner_id, kind, amt, ccy, ref, when)):
            return {**seen, "new": False}
        exp = []
        if covers and status != "expected":
            exp = [r for r in _rows("partner_id=? AND currency=? AND kind=? AND status!='void'", (partner_id, ccy, kind))
                   if r["ref"] in covers and (r["status"] == "expected" or _app(r).get("by_statement"))]
            if gone := sorted(set(covers) - {r["ref"] for r in exp}):
                raise bizproc.Invalid(WORDS["covers"].format(refs=", ".join(gone)[:300]))
        app: dict[str, Any] = {**({"qty": ev["qty"]} if qty is not None else {}),
                               **({"undated": True} if when is None and kind in BILLS and status != "expected" else {})}
        if _left_out(flow):
            status, why, app = "void", why or WORDS["left_out"], {**app, "left_out": True}
        row = _insert(bid, partner_id, flow_id=flow_id, step=step, kind=kind, amount=float(amt), currency=ccy,
                      status=status, ref=ref, due_at=due, by=str(by or "")[:80], why=why,
                      evidence={**ev, **({"app": app} if app else {})}, **({"at": when} if when else {}),
                      settled_at=time.time() if status == "settled" else None)
        if status in ("billed", "settled", "disputed"):
            other = None
            if not covers and kind == "charge" and flow_id and step:
                exp, other = _stood_for(row, when)
            _place(b, row, exp, when, other)
        elif status == "expected" and kind == "charge" and flow_id and step:
            bills = [x for x in _same_step(row, (*BILLED, "void")) if x["status"] != "void" or _in_statement(x)]
            own = {x["id"]: None if _app(x).get("undated") else x["at"] for x in bills}
            for bill in sorted(bills, key=lambda x: _fits(x, own[x["id"]], row)):
                a = _app(bill)
                if row["status"] == "expected" and (a.get("qty") is not None or not a.get("expected")):
                    if bill["status"] == "void":
                        _cover(b, bill, [row])
                    else:
                        _claim(b, bill, [row], own[bill["id"]])
                    row = _rows("id=?", (row["id"],))[0]
        if status == "disputed":
            _dispute_issue(b, row, why)
        _after(b, partner_id, ccy)
        return {**_rows("id=?", (row["id"],))[0], "new": True}


def _in_statement(r: dict) -> bool:
    """The member took this bill out because a statement counts it already."""
    d = _app(r).get("dispute") or {}
    return r["status"] == "void" and bool(d.get("statement") and not d.get("over") and _app(r).get("void_by"))


def _place(b: dict, bill: dict, rows: list[dict], dated: float | None, other: dict | None = None) -> None:
    """A bill takes the place of what stood for it, or asks whether a statement has it already."""
    _claim(b, bill, rows, dated)
    if bill["status"] == "billed" and bill["statement_id"] is None and "agreed" not in _app(bill):
        late = _late_bill(bill, dated)
        if late or not _app(bill).get("expected"):
            _doubt(b, bill, late or other)


def _left_in(s: dict) -> tuple[Decimal, Decimal]:
    """What a statement that stands counted and no bill explains yet: (the work it billed, its own correction)."""
    rows = _rows("partner_id=? AND currency=? AND status IN ('billed','settled','disputed') AND (ref=? OR "
                 "json_extract(evidence, '$.app.by_statement')=?)",
                 (s["partner_id"], s["currency"], f"{OWN_REF}statement:{s['id']}", s["id"]))
    own = [r for r in rows if r["ref"].startswith(OWN_REF)]
    return _sum([r for r in rows if r not in own]), _sum(own)


def _late_bill(bill: dict, dated: float | None) -> dict | None:
    """The statement a bill of its period may belong to although we agreed without it: our side was even only because it counted work that has no bill to this day, for as much as this bill or more."""
    if not dated or bill["kind"] != "charge":
        return None
    for s in map(_statement, db.q("SELECT * FROM bizproc_statements WHERE partner_id=? AND currency=? AND status IN "
                                  "('matched','accepted') ORDER BY id", (bill["partner_id"], bill["currency"]))):
        if s and not s["evidence"].get("refs") and _in_period(s, dated):
            work, own = _left_in(s)
            if work and min(work, work + own) <= _cents(bill["amount"]):
                return s
    return None


def _undated_bill(bill: dict, asked: Any = ()) -> dict | None:
    if not _app(bill).get("undated") or _app(bill).get("expected"):
        return None
    pid, ccy, amount = bill["partner_id"], bill["currency"], _cents(bill["amount"])
    for s in map(_statement, db.q("SELECT * FROM bizproc_statements WHERE partner_id=? AND currency=? AND status IN "
                                  "('matched','accepted') ORDER BY id DESC", (pid, ccy))):
        if not s or s["evidence"].get("refs") or s["id"] in asked:
            continue
        work, own = _left_in(s)
        told = _sum([r for r in _rows("partner_id=? AND currency=? AND status='void' AND id!=? AND "
                                      "json_extract(evidence, '$.app.dispute.statement')=?",
                                      (pid, ccy, bill["id"], s["id"])) if _in_statement(r)])
        room = work + own - told
        if room and (s["status"] == "accepted" and own or min(room, room - own) <= amount < 0):
            return s
    return None


def _doubt(b: dict, bill: dict, other: dict | None) -> None:
    """A bill that may be in a statement already: `other` may have counted it (it billed the same step's work and the bill has a later date, or `_late_bill`), or it has no date (`_undated_bill`)."""
    asked = _asked(bill)
    other = other or _undated_bill(bill, asked)
    if other:
        spot = bill["status"] == "settled" and _app(bill).get("group") is None
        _unsquare(bill)
        why = _maybe_same(bill, other)
        _write(bill, status="disputed", settled_at=None, app={**_app(bill), "dispute": {
            "why": why, "by": "the app", "at": time.time(), "statement": other["id"],
            **({"asked": asked} if asked else {}), **({"on_the_spot": True} if spot else {})}})
        _dispute_issue(b, bill, why)


def _asked(r: dict) -> list[int]:
    d = _app(r).get("dispute") or {}
    return sorted({x for x in (d.get("statement"), *(d.get("asked") or [])) if x})


def _maybe_same(bill: dict, s: dict) -> str:
    return WORDS["maybe_same"].format(ref=_quote(s["ref"]), what=BILLS[bill["kind"]])


def _after_period(s: dict) -> list[dict]:
    """The bills nobody gave a date that were recorded after the period of a statement: they are outside our side of it although it may count them."""
    if s["evidence"].get("refs") or not s["period_to"]:
        return []
    return [r for r in _rows("partner_id=? AND currency=? AND status IN ('billed','settled') AND statement_id IS NULL AND "
                             "json_extract(evidence, '$.app.undated') AND at>?",
                             (s["partner_id"], s["currency"], s["period_to"]))
            if not {"expected", "agreed"} & set(_app(r))]


def _dated(b: dict, r: dict, at: float) -> None:
    """The same bill once more, now with its date: that places it, and ends the question which statement has it."""
    d = _app(r).get("dispute") or {}
    _write(r, at=at, app={k: v for k, v in _app(r).items() if k != "undated"})
    if r["status"] == "disputed" and d.get("statement"):
        _undispute(b, r, "the app", WORDS["dated"])
    if "over" not in d:
        _place(b, r, [], at)
    _after(b, r["partner_id"], r["currency"])
    _rematch(b)


def _again(b: dict, old: dict, *, kind: str, amt: Decimal, ccy: str, status: str, due: float | None, by: str, why: str,
           ev: dict, flow_id: int | None, step: str, dated: float | None) -> dict:
    """The same ref once more: a bill (or a better guess) for what was expected, or nothing new."""
    same = old["kind"] == kind and old["currency"] == ccy
    stood = same and status != "expected" and old["status"] != "void" and _app(old).get("by_statement")
    if stood:
        opened, was = set(_unsquare(old)), _cents(old["amount"])
        app = {k: v for k, v in _app(old).items() if k != "by_statement"}
        old["evidence"].update(ev)
        _write(old, amount=float(amt), status=old["status"] if old["status"] == "disputed" else status,
               settled_at=time.time() if status == "settled" and old["status"] != "disputed" else None,
               by=str(by or "")[:80], why=why or old["why"],
               app={**app, "expected": {"amount": float(was), "difference": float(amt - was), "refs": [old["ref"]]}})
        _correct(b, old, {stood: was}, [], dated, opened, "")
        if status == "disputed":
            _dispute_issue(b, old, why)
        _after(b, old["partner_id"], ccy)
        return {**_rows("id=?", (old["id"],))[0], "new": False}
    if old["status"] != "expected" or not same:
        if dated and same and status != "expected" and old["status"] != "void" and _cents(old["amount"]) == amt and \
                _app(old).get("undated"):
            _dated(b, old, dated)
            return {**_rows("id=?", (old["id"],))[0], "new": False}
        if status == "expected" and same or old["status"] == "void" or (same and _cents(old["amount"]) == amt):
            return {**old, "new": False}
        raise bizproc.Invalid(WORDS["ref_taken"].format(ref=old["ref"], what=f"{WORDS['kind'][old['kind']]} of "
                                                        f"{money(old['amount'], old['currency'])}"))
    app = _app(old)
    if status == "expected":
        if _cents(old["amount"]) != amt and not app.get("covered_by"):
            _write(old, amount=float(amt), due_at=due or old["due_at"])
            _after(b, old["partner_id"], ccy)
        return {**old, "new": False}
    qty = ev.get("qty", app.get("qty"))
    app = {**app, **({"qty": qty, "matched": qty} if qty is not None else {}),
           "expected": {"amount": old["amount"], "difference": float(amt - _cents(old["amount"])),
                        "refs": [old["ref"]]}}
    _write(old, amount=float(amt), status=status, due_at=due or old["due_at"], by=str(by or "")[:80],
           why=why or old["why"], flow_id=old["flow_id"] or flow_id, step=old["step"] or step,
           settled_at=time.time() if status == "settled" else None)
    old["evidence"].update(ev)
    _write(old, app=app)
    _correct(b, old, {}, [(old["at"], _cents(app["expected"]["amount"]))], dated, set(), "")
    if status == "disputed":
        _dispute_issue(b, old, why)
    _after(b, old["partner_id"], ccy)
    return {**_rows("id=?", (old["id"],))[0], "new": False}


def _seen_payment(partner_id: int, kind: str, amt: Decimal, ccy: str, ref: str, when: float | None) -> dict | None:
    """The partner's own report of a payment the member already recorded: the same payment, never a second one."""
    at = when or time.time()
    own = _rows("partner_id=? AND kind=? AND currency=? AND status IN ('billed','settled') AND ref LIKE ?",
                (partner_id, kind, ccy, OWN_REF + "%"))
    if r := next((r for r in own if _app(r).get("seen") == ref), None):
        return r
    r = next((r for r in own if not _app(r).get("seen") and _cents(r["amount"]) == amt and
              abs(r["at"] - at) <= SAME_PAYMENT_S), None)
    if r:
        _write(r, app={**_app(r), "seen": ref})
    return r


def _passed(flow_id: int, key: str, line: str | None = None) -> float:
    """How many units passed a step by the flow's journal and its reports, those moved back taken off."""
    from . import bizproc_code
    f = db.q1("SELECT business_id, meta FROM bizproc_flows WHERE id=?", (flow_id,)) or {}
    v = bizproc.current(f.get("business_id") or "")
    at = {s["key"]: i for i, s in enumerate(((v or {}).get("doc") or {}).get("steps") or [])}
    at |= {e: len(at) for e in bizproc.ENDS if e not in bizproc_code.NO_CHARGE}
    if key not in at:
        return 0.0
    n: dict[str, float] = {}
    here: dict[str, float] = {}
    for m in db.q("SELECT line, frm, dst, qty, by, ref FROM bizproc_moves WHERE flow_id=? AND (? IS NULL OR line=?) "
                  "ORDER BY id", (flow_id, line, line)):
        frm, dst = at.get(m["frm"]), at.get(m["dst"])
        if m["frm"] == key and m["by"] == "app" and m["ref"].startswith("sold:"):
            here[m["line"]] = here.get(m["line"], 0.0) + m["qty"]
        elif m["dst"] == key and m["by"] == "app" and m["ref"].startswith("unsold:"):
            here[m["line"]] = here.get(m["line"], 0.0) - m["qty"]
        if m["frm"] == key and dst is not None and dst > at[key]:
            n[m["line"]] = n.get(m["line"], 0.0) + m["qty"]
        elif frm is not None and dst is not None and dst <= at[key] < frm:
            n[m["line"]] = max(0.0, n.get(m["line"], 0.0) - m["qty"])
    for ln, refs in ((db.jload(f.get("meta"), {}) or {}).get("early") or {}).items():
        told = sum(float(x.get("early") or 0) for r, x in refs.items() if r.startswith(f"{key}:") and
                   x.get("to") not in bizproc_code.NO_CHARGE)
        if line is None or ln == line:
            n[ln] = n.get(ln, 0.0) + max(0.0, told - here.get(ln, 0.0))
    return sum(n.values())


def expect_step(b: dict, step: dict, partner: dict | None, flow: dict, line: str, qty: Any, ref: str,
                at: Any = None) -> dict | None:
    """Units completed a step whose partner has a known fee: an expected charge, or None."""
    try:
        n = bizproc._num(qty)
        if not partner or n is None or n <= 0 or step["per"] in ("once", "period") or _left_out(flow):
            return None
        fee = _fact(partner, "fee_unit")
        unit = str(partner["facts"]["fee_unit"].get("unit") or "") if fee else ""
        if not fee or "%" in unit:
            return None
        v, rows = bizproc.current(b["id"]), bizproc.step_rows(b["id"])
        own = [s for s in ((v or {}).get("doc") or {}).get("steps") or []
               if s["per"] not in ("once", "period") and
               (rows.get(s["key"]) or {}).get("partner_id") == partner["id"]]
        first = next((s for s in own if s["required"]), own[0] if own else step)
        if first["key"] != step["key"]:
            return None
        code = re.match(r"\s*([A-Z][A-Z0-9]{2,7})\b", unit)
        ccy = (code.group(1) if code else next((c for s, c in SYMBOLS.items() if s in unit), "") or
               str((partner.get("terms") or {}).get("currency") or _own_currency(b)))
        whole = f"step:{flow['id']}:{step['key']}:{line}:{ref}"
        if len(whole) > REF_MAX:
            whole = f"step:{flow['id']}:{step['key']}:{hashlib.sha256(whole.encode()).hexdigest()[:32]}"
        move = db.q1("SELECT at FROM bizproc_moves WHERE flow_id=? AND line=? AND ref=?", (flow["id"], str(line), str(ref)))
        if move:
            at = at if at is not None else move["at"]
            had = sum(bizproc._num(r["evidence"].get("qty")) or 0 for r in _rows(
                "flow_id=? AND step=? AND kind='charge' AND ref LIKE 'step:%' AND ref!=?",
                (flow["id"], step["key"], whole)) if r["evidence"].get("line") == str(line))
            n = min(n, _passed(flow["id"], step["key"], str(line)) - had)
            if n <= 1e-9:
                return None
        return post(b, partner["id"], kind="charge", amount=-(Decimal(str(fee)) * Decimal(str(n))), ref=whole, at=at,
                    status="expected", currency=ccy, flow_id=flow["id"], step=step["key"], by="app",
                    evidence={"line": str(line), "qty": n, "fee_unit": fee, "event": str(ref)[:REF_MAX]})
    except Exception as e:
        events.emit("error", f"the expected fee of a step was not recorded: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def settle_entry(b: dict, entry_id: int, who: str) -> dict:
    """The member says this one was paid (or its money arrived): the payment is recorded beside it, both are settled."""
    _member(who)
    with bizproc._lock:
        r = _need(b, entry_id)
        if r["kind"] in PAYMENTS:
            raise bizproc.Refused(WORDS["not_a_payment"])
        if r["status"] != "billed" or not _cents(r["amount"]):
            raise bizproc.Refused(WORDS["not_billed"].format(status=WORDS["status"][r["status"]].lower()))
        amt = -_cents(r["amount"])
        again = db.q1("SELECT COUNT(*) AS n FROM bizproc_entries WHERE partner_id=? AND ref LIKE ?",
                      (r["partner_id"], f"{OWN_REF}settle:{r['id']}:%"))["n"]
        pay = _insert(b["id"], r["partner_id"], flow_id=r["flow_id"], step=r["step"],
                      kind="paid" if amt > 0 else "received", amount=float(amt), currency=r["currency"],
                      status="billed", ref=f"{OWN_REF}settle:{r['id']}:{again + 1}", by=who, evidence={})
        _square([r, pay])
        _after(b, r["partner_id"], r["currency"])
        return _rows("id=?", (r["id"],))[0]


def void_entry(b: dict, entry_id: int, who: str, why: str = "") -> dict:
    """The entry is wrong and never counted."""
    with bizproc._lock:
        r = _need(b, entry_id)
        if r["status"] == "void":
            raise bizproc.Refused(WORDS["already_void"])
        if r["status"] != "expected" and not caller.is_member(who):
            raise bizproc.Refused(WORDS["void_robot"])
        why = _reason(why, need=False)
        _unsquare(r)
        dispute = (_app(r).get("dispute") or {}) if r["status"] == "disputed" else {}
        if dispute.get("on_the_spot") and _cents(r["amount"]):
            for x in _rows("partner_id=? AND ref LIKE ? AND status!='void'",
                           (r["partner_id"], f"{OWN_REF}resolve:{r['id']}:%")):
                x = _rows("id=?", (x["id"],))[0]
                _unsquare(x)
                _write(x, status="void", settled_at=None, app={**_app(x), "void_by": who})
            _insert(b["id"], r["partner_id"], kind="adjust", amount=float(-_cents(r["amount"])), currency=r["currency"],
                    status="billed", ref=f"{OWN_REF}resolve:{r['id']}:void", by=who,
                    why=WORDS["spot_back"].format(ref=r["ref"]))
        _write(r, status="void", settled_at=None, why=why or r["why"], app={**_app(r), "void_by": who})
        if not dispute.get("statement"):
            _uncover(b, r)
        bizproc.close_issue(b, f"dispute:{r['id']}", WORDS["dispute_over"])
        _after(b, r["partner_id"], r["currency"])
        return _rows("id=?", (r["id"],))[0]


def dispute_entry(b: dict, entry_id: int, who: str, why: str) -> dict:
    """The entry is not agreed: it leaves the balance, and what is owed is settled with the partner first."""
    with bizproc._lock:
        r = _need(b, entry_id)
        why = _reason(why)
        if r["kind"] in PAYMENTS:
            raise bizproc.Refused(WORDS["not_a_payment"])
        if r["status"] == "disputed":
            return r
        if r["status"] not in ("billed", "settled"):
            raise bizproc.Refused(WORDS["not_billed"].format(status=WORDS["status"][r["status"]].lower()))
        spot = r["status"] == "settled" and _app(r).get("group") is None
        _unsquare(r)
        asked = _asked(r)
        _write(r, status="disputed", settled_at=None, app={**_app(r), "dispute": {
            "why": why, "by": who, "at": time.time(), **({"asked": asked} if asked else {}),
            **({"on_the_spot": True} if spot else {})}})
        _dispute_issue(b, r, why)
        _after(b, r["partner_id"], r["currency"])
        return _rows("id=?", (r["id"],))[0]


def resolve_entry(b: dict, entry_id: int, who: str, why: str = "", amount: Any = None) -> dict:
    """The dispute is over and the entry counts again, at the amount agreed when one is given."""
    _member(who)
    with bizproc._lock:
        r = _need(b, entry_id)
        if r["status"] != "disputed":
            raise bizproc.Refused(WORDS["not_disputed"])
        why = _reason(why, need=False)
        errs: list[str] = []
        amt = None if amount is None else _amount(r["kind"], amount, errs)
        if errs:
            raise bizproc.Invalid(errs)
        app = _app(r)
        d = app.get("dispute") or {}
        asked = _asked(r)
        late = None
        if r["statement_id"] is None and "agreed" not in app:
            late = _undated_bill(r, asked) if app.get("undated") else _late_bill(r, r["at"])
        if late and late["id"] not in asked:
            words = _maybe_same(r, late)
            _write(r, app={**app, "dispute": {**d, "why": words, "by": "the app", "statement": late["id"],
                                              "asked": asked}})
            _dispute_issue(b, r, words)
            events.state(b["id"], bizproc.SIGNAL)
            raise bizproc.Refused(WORDS["ask_again"].format(why=words[0].upper() + words[1:]))
        _undispute(b, r, who, why, amt)
        _after(b, r["partner_id"], r["currency"])
        return _rows("id=?", (r["id"],))[0]


def _undispute(b: dict, r: dict, who: str, why: str, amt: Decimal | None = None) -> None:
    app, now = _app(r), time.time()
    d, more = app.get("dispute") or {}, []
    if d.get("on_the_spot"):
        more = _rows("partner_id=? AND ref LIKE ?", (r["partner_id"], f"{OWN_REF}resolve:{r['id']}:%"))
    agreed = _cents(r["amount"]) + _sum([x for x in more if x["status"] != "void"])
    amt = agreed if amt is None else amt
    app["dispute"] = {**d, "was": float(agreed), "over": why, "over_at": now}
    if app.get("expected"):
        app["expected"] = {**app["expected"], "difference": float(amt - _cents(app["expected"]["amount"]))}
    if d.get("on_the_spot"):
        _write(r, status="settled", settled_at=now, app=app)
        if amt != agreed:
            _insert(b["id"], r["partner_id"], flow_id=r["flow_id"], step=r["step"], kind="adjust",
                    amount=float(amt - agreed), currency=r["currency"], status="billed", by=who,
                    ref=f"{OWN_REF}resolve:{r['id']}:{len(more) + 1}", why=WORDS["resolve_adjust"].format(ref=r["ref"]))
    else:
        _write(r, status="billed", amount=float(amt), app=app)
    bizproc.close_issue(b, f"dispute:{r['id']}", WORDS["dispute_over"])


def _reason(why: Any, *, need: bool = True) -> str:
    why = bizproc._text(why, WHY_MAX)
    errs = _errors_of({"why": why}) + ([WORDS["why"]] if need and not why else [])
    if errs:
        raise bizproc.Invalid(errs)
    return why


def _name(b: dict, partner_id: int) -> str:
    from . import bizproc_partner
    return _quote(bizproc_partner.short_names(b["id"]).get(partner_id) or f"partner {partner_id}", 80)


def _names(bid: str) -> dict[int, str]:
    from . import bizproc_partner
    return {k: _quote(v, 80) for k, v in bizproc_partner.short_names(bid).items()}


def _owed(amount: Any, ccy: str) -> str:
    """A signed amount as a person says it: who owes it, never a minus sign."""
    a = float(amount or 0)
    return WORDS["you_owe" if a < 0 else "they_owe" if a > 0 else "even"].format(amount=money(abs(a), ccy))


def mend(b: dict) -> None:
    """bizproc_tasks.mend, under bizproc._lock: a dispute or a statement nobody decided keeps its issue."""
    bid = b["id"]
    told = {i["key"] for i in bizproc.open_issues(bid)}
    for r in _rows("business_id=? AND status='disputed'", (bid,)):
        if (key := f"dispute:{r['id']}") not in told:
            _dispute_issue(b, r, str((_app(r).get("dispute") or {}).get("why") or r["why"] or ""),
                           waits="member" if _was_told(bid, key) else "robot")
    for s in db.q("SELECT * FROM bizproc_statements WHERE business_id=? AND status='differs'", (bid,)):
        if (key := f"statement:{s['id']}") not in told and _was_told(bid, key):
            _match(b, _statement(s))


def _was_told(bid: str, key: str) -> bool:
    return bool(db.q1("SELECT 1 FROM bizproc_issues WHERE business_id=? AND key=? AND status='closed'", (bid, key)))


def _dispute_issue(b: dict, r: dict, why: str, waits: str = "robot") -> None:
    name, amount = _name(b, r["partner_id"]), money(abs(r["amount"]), r["currency"])
    bizproc.open_issue(b, f"dispute:{r['id']}", WORDS["dispute_title"].format(name=name, amount=amount),
                       WORDS["dispute_body"].format(what=WORDS["kind"][r["kind"]], ref=_quote(r["ref"]), name=name,
                                                    amount=amount, why=_quote(why, 500).rstrip(".")),
                       waits=waits, partner_id=r["partner_id"], flow_id=r["flow_id"])



def _held(r: dict, now: float) -> bool:
    """A deposit with a day it comes back on is not money to set off before that day."""
    return r["kind"] == "deposit" and bool(r["due_at"]) and r["due_at"] > now


def _uncovered(rows: list[dict], side: int) -> dict | None:
    """The oldest due entry of one side that the other side does not cover: what makes the balance due."""
    pool = abs(_sum([r for r in rows if _cents(r["amount"]) * side < 0]))
    for r in sorted((r for r in rows if _cents(r["amount"]) * side > 0), key=lambda r: r["due_at"] or r["at"]):
        pool -= abs(_cents(r["amount"]))
        if pool < 0:
            return r
    return None


def _account(rows: list[dict], now: float) -> dict:
    """One partner and currency: {we_owe, owed_to_us, net, pay, covers, late, held} from its billed entries."""
    rows, held = [r for r in rows if not _held(r, now)], [r for r in rows if _held(r, now)]
    we = -_sum([r for r in rows if r["kind"] == "paid" or r["kind"] != "received" and r["amount"] < 0])
    us = _sum([r for r in rows if r["kind"] == "received" or r["kind"] != "paid" and r["amount"] > 0])
    we, us = max(we, Decimal(0)) + max(-us, Decimal(0)), max(us, Decimal(0)) + max(-we, Decimal(0))
    net, due = _sum(rows), [r for r in rows if not r["due_at"] or r["due_at"] <= now + PAY_LEAD_S]
    d = _sum(due)
    pay = max(Decimal("0.00"), min(-net, -d))
    return {"we_owe": we, "owed_to_us": us, "net": net, "pay": pay, "covers": due if d >= net else rows,
            "first": _uncovered(rows, 1 if net > 0 else -1) if net else None, "held": _sum(held)}


def net(bid: str, now: float | None = None) -> list[dict]:
    """The accounts with something open, one row per partner and currency."""
    now = time.time() if now is None else now
    groups: dict[tuple[int, str], list[dict]] = {}
    for r in _rows("business_id=? AND status IN ('expected','billed','disputed') AND NOT (kind='paid' AND "
                   "status='expected')", (bid,)):
        groups.setdefault((r["partner_id"], r["currency"]), []).append(r)
    names = _names(bid) if groups else {}
    ways = {pid: _own_way(bid, pid) for pid in {k[0] for k in groups}}
    out = []
    for (pid, ccy), rows in groups.items():
        billed = [r for r in rows if r["status"] == "billed"]
        a = _to_pay(ways[pid], billed, now)
        exp, dis = ([r for r in rows if r["status"] == st] for st in ("expected", "disputed"))
        first, late = a["first"], a["net"]
        overdue = bool(first and _late(first, late, now)) and not (late < 0 and first and _by_itself(ways[pid], first))
        if late > 0:
            due = [r for r in billed if not _held(r, now) and (r["kind"] != "deposit" or r["due_at"])]
            late, old = min(late, _sum(due)), _uncovered(due, 1)
            overdue = bool(late > 0 and old and _late(old, late, now))
            first = old if overdue else first
        out.append({
            "partner": {"id": pid, "name": names.get(pid) or f"partner {pid}"},
            "partner_id": pid, "currency": ccy, "owed_to_us": float(a["owed_to_us"]), "we_owe": float(a["we_owe"]),
            "net": float(a["net"]), "expected": float(_sum(exp)), "disputed": float(_sum(dis)),
            "held": float(a["held"]), "pay_now": float(a["pay"]), "due_at": first["due_at"] if first else None,
            "since": first["at"] if first else None,
            "overdue": overdue, "overdue_amount": float(abs(late)) if overdue else 0.0, "entries": len(rows)})
    return sorted(out, key=lambda x: (x["net"], x["partner"]["name"].lower(), x["currency"]))


def _late(first: dict, balance: Decimal, now: float) -> bool:
    if balance > 0:
        return (first["due_at"] or first["at"] + RECEIVABLE_S) + RECEIVABLE_GRACE_S < now
    return bool(first["due_at"]) and first["due_at"] < now



def _pay_body(name: str, ccy: str, a: dict, disputed: Decimal) -> str:
    def lines(rows: list[dict]) -> list[str]:
        out = [f"- {WORDS['kind'][r['kind']]} {_quote(r['ref'])}: {money(r['amount'], ccy)}"
               + (f", due {_day(r['due_at'])}" if r["due_at"] else "") for r in rows[:20]]
        return out + ([f"- and {len(rows) - 20} more"] if len(rows) > 20 else [])

    amount = money(a["pay"], ccy)
    owe = [r for r in a["covers"] if _cents(r["amount"]) < 0]
    less = [r for r in a["covers"] if _cents(r["amount"]) > 0]
    out = [f"You owe {name} **{amount}**.", "", "What it is made of (a minus is what you owe them):", *lines(owe)]
    if less:
        out += ["", "Taken off:", *lines(less)]
    if disputed:
        out += ["", f"Not included, because it is disputed: {money(disputed, ccy)}."]
    return "\n".join([*out, "", WORDS["pay_done"].format(amount=amount)])


def _pay_item(b: dict, partner_id: int, ccy: str, now: float) -> dict | None:
    """The one open item for this account, made, rewritten or put away; what it asks for, or None."""
    bid, way = b["id"], _own_way(b["id"], partner_id)
    if _take(b, partner_id, ccy):
        events.state(bid, bizproc.SIGNAL)
    a = _to_pay(way, _balance_rows(partner_id, ccy), now)
    asked = _rows("partner_id=? AND currency=? AND kind='paid' AND ref LIKE ?", (partner_id, ccy, OWN_REF + "pay:%"))
    waiting = [r for r in asked if r["status"] == "expected"]
    ref, ids = f"{PAY_REF}{partner_id}:{ccy}", sorted(r["id"] for r in a["covers"])
    last = asked[-1] if asked else None
    refused = bool(last and last["status"] == "void" and _app(last).get("dismissed") and
                   _cents(last["amount"]) == a["pay"] and _app(last).get("entries") == ids)
    if not a["pay"] or refused:
        what = {i for r in waiting for i in _app(r).get("entries") or []}
        took = not refused and any(r["id"] in what and (_app(r).get("taken") or _by_itself(way, r)) for r in _rows(
            "partner_id=? AND currency=? AND status IN ('billed','settled')", (partner_id, ccy)))
        for r in waiting:
            _write(r, status="void")
        for t in db.q("SELECT id, title, body FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND "
                      "status='open'", (bid, ref)):
            if took:
                said = WORDS["pay_taken"].format(name=_name(b, partner_id))
                if not t["body"].startswith(said):
                    db.update("tasks", "id", t["id"], {
                        "body": f"{said}\n\n{WORDS['pay_was']}\n\n{t['body']}"})
                    events.emit("supervisor", f"“{t['title']}” is put away. {said}", business_id=bid)
            bizproc.close_task(bid, t["id"], "dismissed")
        return None
    name = _name(b, partner_id)
    disputed = _sum(_rows("partner_id=? AND currency=? AND status='disputed'", (partner_id, ccy)))
    title = WORDS["pay_title"].format(name=name, amount=money(a["pay"], ccy))
    body = _pay_body(name, ccy, a, disputed)
    old = [t["id"] for t in db.q("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND ref=? AND "
                                 "status='open' ORDER BY id", (bid, ref))]
    recorded = {r["ref"] for r in asked if r["status"] not in ("expected", "void")}
    for tid in [t for t in old if f"{OWN_REF}pay:{t}" in recorded]:
        bizproc.close_task(bid, tid)
        old.remove(tid)
    for tid in old[:-1]:
        bizproc.close_task(bid, tid, "dismissed")
    same = old and db.q1("SELECT 1 FROM tasks WHERE id=? AND title=? AND body=?", (old[-1], title, body))
    tid = old[-1] if same else bizproc.upsert_task(b, ref, title, body)
    mine = next((r for r in asked if r["ref"] == f"{OWN_REF}pay:{tid}"), None)
    for r in waiting:
        if r is not mine:
            _write(r, status="void")
    if not mine:
        _insert(bid, partner_id, kind="paid", amount=float(a["pay"]), currency=ccy, status="expected",
                ref=f"{OWN_REF}pay:{tid}", by="app", evidence={"app": {"entries": ids}})
        db.notify(bid, "warn", f"“{b.get('name')}”: {title}", task_id=tid)
    elif mine["status"] != "expected" or _cents(mine["amount"]) != a["pay"] or _app(mine).get("entries") != ids:
        _write(mine, status="expected", amount=float(a["pay"]), app={"entries": ids})
    return {"partner_id": partner_id, "currency": ccy, "amount": float(a["pay"]), "task_id": tid}


def pay_tasks(b: dict, now: float | None = None) -> list[dict]:
    """The pass: one checklist item per partner and currency with a net sum due, late money owed to us, statements that agree by now, and what a robot did not settle in time."""
    now = time.time() if now is None else now
    out: list[dict] = []
    accounts = db.q("SELECT DISTINCT partner_id, currency FROM bizproc_entries WHERE business_id=? AND (status IN "
                    "('billed','expected') OR status='settled' AND json_extract(evidence, '$.app.taken') IS NOT NULL)",
                    (b["id"],))
    jobs = [lambda a=a: _pay_item(b, a["partner_id"], a["currency"], now) for a in accounts]
    jobs += [lambda: _receivables(b, now), lambda: _rematch(b), lambda: _escalate(b, now)]
    for job in jobs:
        try:
            with bizproc._lock:
                if r := job():
                    out.append(r)
        except Exception as e:
            events.emit("error", f"partner accounts: {type(e).__name__}: {e}", business_id=b.get("id"))
    return out


def _receivables(b: dict, now: float) -> None:
    late = {}
    for r in net(b["id"], now):
        if r["net"] > 0 and r["overdue"]:
            late[f"receivable:{r['partner_id']}:{r['currency']}"] = r
    have = {i["key"]: i for i in bizproc.open_issues(b["id"]) if i["key"].startswith("receivable:")}
    for key in set(have) - set(late):
        bizproc.close_issue(b, key, WORDS["receivable_over"])
    for key, r in late.items():
        last = db.q1("SELECT * FROM bizproc_issues WHERE business_id=? AND key=? AND status='closed' ORDER BY id DESC "
                     "LIMIT 1", (b["id"], key))
        if key not in have and last and last["closed_why"] != WORDS["receivable_over"] and \
                (last["closed_at"] or 0) > now - QUIET_S:
            continue
        name, amount = r["partner"]["name"], money(r["overdue_amount"], r["currency"])
        waits = have[key]["waits"] if key in have else "robot"
        body = WORDS["receivable_body"].format(name=name, amount=amount, due=WORDS["due"].format(
            day=_day(r["due_at"])) if r["due_at"] else WORDS["since"].format(day=_day(r["since"])))
        if waits == "member":
            body += "\n\n" + WORDS["robot_quiet"]
        bizproc.open_issue(b, key, WORDS["receivable"].format(name=name, amount=amount), body, waits=waits,
                           partner_id=r["partner_id"])


def _escalate(b: dict, now: float) -> None:
    for i in bizproc.open_issues(b["id"]):
        if i["waits"] == "robot" and i["key"].split(":")[0] in ("receivable", "statement", "dispute") and \
                i["opened_at"] < now - ROBOT_FIRST_S:
            _to_member(b, i, WORDS["robot_quiet"])


def _to_member(b: dict, i: dict, more: str) -> None:
    bizproc.open_issue(b, i["key"], i["title"], f"{i['body']}\n\n{more}", level=i["level"], waits="member",
                       step=i["step"], partner_id=i["partner_id"], flow_id=i["flow_id"])


def task_closed(t: dict, op: str, who: str) -> None:
    """The member closed (or opened again) the item that asks them to pay a partner."""
    if not str(t.get("ref") or "").startswith(PAY_REF) or op not in ("done", "dismiss", "reopen"):
        return
    try:
        b = db.business(t["business_id"])
        if not b:
            return
        with bizproc._lock:
            found = _rows("business_id=? AND ref=? AND kind='paid'", (b["id"], f"{OWN_REF}pay:{t['id']}"))
            r = found[0] if found else None
            if not caller.is_member(who):
                db.update("tasks", "id", t["id"], {"status": t["status"], "updated_at": time.time()})
                if t["status"] == "open":
                    events.emit("supervisor", WORDS["pay_agent"].format(who=who, title=t["title"]), business_id=b["id"])
                return
            if not r:
                return
            name, amount = _name(b, r["partner_id"]), money(r["amount"], r["currency"])
            if op == "done" and r["status"] == "expected" and t.get("title") and not t["title"].endswith(f" {amount}"):
                db.update("tasks", "id", t["id"], {"status": "open", "updated_at": time.time()})
                events.emit("supervisor", WORDS["pay_changed"].format(name=name, amount=amount), business_id=b["id"])
            elif op == "done" and r["status"] == "expected":
                ids, now = set(_app(r).get("entries") or []), time.time()
                _write(r, status="billed", at=now, by=who)
                _square([x for x in _balance_rows(r["partner_id"], r["currency"]) if x["id"] in ids | {r["id"]}])
                events.emit("user", WORDS["pay_recorded"].format(name=name, amount=amount), business_id=b["id"])
            elif op == "done" and r["status"] == "void":
                events.emit("supervisor", WORDS["pay_gone"].format(name=name), business_id=b["id"])
            elif op == "dismiss" and r["status"] == "expected":
                _write(r, status="void", app={**_app(r), "dismissed": True})
            elif op == "reopen" and r["status"] != "expected":
                _unsquare(r)
                _write(r, status="expected", settled_at=None,
                       app={k: v for k, v in _app(r).items() if k not in ("dismissed", "seen")})
            _after(b, r["partner_id"], r["currency"])
    except Exception as e:
        events.emit("error", f"the payment item #{t.get('id')} was not recorded: {type(e).__name__}: {e}",
                    business_id=t.get("business_id"))



def _statement(r: dict | None) -> dict | None:
    return {**r, "evidence": db.jload(r.get("evidence"), {}) or {}} if r else None


def _need_statement(b: dict, statement_id: Any) -> dict:
    n = statement_id if isinstance(statement_id, int) and not isinstance(statement_id, bool) else None
    s = _statement(db.q1("SELECT * FROM bizproc_statements WHERE id=? AND business_id=?", (n, b["id"])))
    if not s:
        raise bizproc.Invalid(WORDS["unknown_statement"].format(id=statement_id))
    return s


def _in_period(s: dict, t: float) -> bool:
    """A statement covers what happened in its period, and nothing after it was recorded."""
    return (s["period_from"] or 0) <= t <= min(s["period_to"] or float("inf"), s["created_at"])


def _scope(s: dict) -> dict:
    """Our side of a statement: {ours, rows, disputed, missing, elsewhere}."""
    rows = _rows("partner_id=? AND currency=? AND status!='void' AND kind NOT IN ('paid','received')",
                 (s["partner_id"], s["currency"]))
    refs, missing, other = list(dict.fromkeys(s["evidence"].get("refs") or [])), [], []
    if refs:
        mine = [r for r in rows if r["ref"] in refs]
        missing = [x for x in refs if x not in {r["ref"] for r in mine}]
        for c in rows:
            if c["statement_id"] not in (None, s["id"]) and (gone := _app(c).get("missing")) and set(gone) <= set(
                    missing):
                mine.append(c)
                missing = [x for x in missing if x not in gone]
        rows = mine
    else:
        rows = [r for r in rows if (s["period_from"] or 0) <= r["at"] <= (s["period_to"] or float("inf"))]
        other = [r for r in rows if r["statement_id"] not in (None, s["id"])]
        rows = [{**r, "amount": float(_cents(r["amount"]) - _cents(_app(r).get("agreed") or 0))} for r in rows
                if r["statement_id"] in (None, s["id"])]
    ok, dis = ([r for r in rows if (r["status"] == "disputed") == d] for d in (False, True))
    return {"ours": _sum(ok), "rows": ok, "disputed": _sum(dis), "disputes": dis, "missing": missing,
            "elsewhere": _sum(other)}


def _near(stated: Decimal, ours: Decimal) -> bool:
    return abs(stated - ours) <= max(TOLERANCE_ABS, abs(stated) * TOLERANCE)


def _agree(b: dict, s: dict, scope: dict, status: str, by: str) -> None:
    """The statement stands: what was expected is billed by it, what was disputed is agreed when the member accepts it, and the last difference is booked, so that the member pays the partner's own total."""
    now, p = time.time(), bizproc.partner_rows(b["id"]).get(s["partner_id"]) or {}
    terms = _fact(p, "terms_days")
    due = now + terms * DAY if terms is not None else None
    ours = scope["ours"]
    if status == "accepted":
        ours += scope["disputed"]
        for x in scope["disputes"]:
            r = _rows("id=?", (x["id"],))[0]
            _undispute(b, r, by, WORDS["statement_accepted"])
            _write(r, statement_id=r["statement_id"] or s["id"])
    for x in scope["rows"]:
        r = _rows("id=?", (x["id"],))[0]
        fields: dict[str, Any] = {"statement_id": r["statement_id"] or s["id"]}
        if r["status"] == "expected":
            app = _app(r)
            fields.update(status="billed", due_at=r["due_at"] or due, app={
                **app, "by_statement": s["id"], **({"matched": app["qty"]} if app.get("qty") else {}),
                "expected": {"amount": r["amount"], "difference": 0.0, "refs": [r["ref"]]}})
        _write(r, **fields)
    diff = _cents(s["stated"]) - ours
    if diff or scope["missing"]:
        _insert(b["id"], s["partner_id"], kind="adjust", amount=float(diff), currency=s["currency"], status="billed",
                ref=f"{OWN_REF}statement:{s['id']}", due_at=due, by=by, statement_id=s["id"],
                why=WORDS["statement_adjust"].format(ref=s["ref"]),
                evidence={"app": {"missing": scope["missing"]}} if scope["missing"] else {})
    db.update("bizproc_statements", "id", s["id"], {"status": status, "ours": float(ours)})
    for r in _after_period(s):
        _doubt(b, _rows("id=?", (r["id"],))[0], None)
    bizproc.close_issue(b, f"statement:{s['id']}",
                        WORDS["statement_accepted" if status == "accepted" else "statement_over"])
    _after(b, s["partner_id"], s["currency"])


def _match(b: dict, s: dict) -> dict:
    """Compare a statement with our entries: agreed, or an issue for the robot (then the member)."""
    scope = _scope(s)
    stated = _cents(s["stated"])
    diff = stated - scope["ours"]
    if _near(stated, scope["ours"]) and not scope["missing"]:
        _agree(b, s, scope, "matched", "app")
    else:
        if s["ours"] != float(scope["ours"]):
            db.update("bizproc_statements", "id", s["id"], {"ours": float(scope["ours"])})
            events.state(b["id"], bizproc.SIGNAL)
        key = f"statement:{s['id']}"
        issue = next((i for i in bizproc.open_issues(b["id"]) if i["key"] == key), None)
        name, ccy = _name(b, s["partner_id"]), s["currency"]
        body = [WORDS["statement_body"].format(ref=_quote(s["ref"]), name=name, stated=_owed(stated, ccy),
                                               ours=_owed(scope["ours"], ccy), diff=money(abs(diff), ccy))]
        if scope["missing"]:
            body.append(WORDS["statement_missing"].format(refs=", ".join(_quote(x) for x in scope["missing"][:20])))
        if scope["disputed"]:
            body.append(WORDS["statement_disputed"].format(amount=money(abs(scope["disputed"]), ccy)))
        if scope["elsewhere"]:
            body.append(WORDS["statement_elsewhere"].format(amount=money(abs(scope["elsewhere"]), ccy)))
        if late := _after_period(s):
            body.append(WORDS["statement_undated"].format(refs=", ".join(
                f"{_quote(r['ref'])} ({money(r['amount'], ccy)})" for r in late[:20])))
        waits = issue["waits"] if issue else "member" if _was_told(b["id"], key) else "robot"
        if found := s["evidence"].get("found"):
            body.append(WORDS["statement_found"].format(found=_quote(found, 2000)))
            waits = "member"
        body.append(WORDS["statement_next"])
        if waits == "member" and not found:
            body.append(WORDS["robot_quiet"])
        bizproc.open_issue(b, key, WORDS["statement_title"].format(name=name, diff=money(abs(diff), ccy)),
                           "\n\n".join(body), waits=waits, partner_id=s["partner_id"])
    return _statement_view(_need_statement(b, s["id"]))


def statement(b: dict, partner_id: int, *, ref: str, stated: Any, currency: str | None = None, period_from: Any = None,
              period_to: Any = None, evidence: Any = None, by: str) -> dict:
    """A partner's statement against our entries."""
    errs: list[str] = []
    total, ccy, ref = _amount("", stated, errs, "stated"), _currency(b, currency, errs), _ref(ref, errs)
    if not _partner(b, partner_id):
        errs.append(WORDS["partner"].format(pid=str(partner_id)[:40]))
    start, end = _when(period_from), _when(period_to, end=True)
    for field, raw, v in (("period_from", period_from, start), ("period_to", period_to, end)):
        if raw is not None and v is None:
            errs.append(WORDS["when"].format(field=field))
    if start and end and start > end:
        errs.append("period_to: it is before period_from")
    ev = _clean_evidence(evidence, errs)
    refs = ev.get("refs")
    if refs is not None and not (isinstance(refs, list) and all(isinstance(x, str) and x for x in refs)):
        errs.append("evidence.refs: a list of refs")
    ev.pop("found", None)
    errs += _errors_of({"ref": ref})
    if errs:
        raise bizproc.Invalid(errs)
    with bizproc._lock:
        old = _statement(db.q1("SELECT * FROM bizproc_statements WHERE partner_id=? AND ref=?", (partner_id, ref)))
        if old and old["status"] != "differs":
            if _cents(old["stated"]) == total and old["currency"] == ccy:
                return {**_statement_view(old), "new": False}
            raise bizproc.Invalid(WORDS["statement_taken"].format(ref=ref,
                                                                  stated=money(old["stated"], old["currency"])))
        fields: dict[str, Any] = {"period_from": start, "period_to": end, "currency": ccy, "stated": float(total)}
        probe = _scope({**fields, "id": (old or {}).get("id") or 0, "partner_id": partner_id, "evidence": ev})
        if abs(probe["ours"]) > TOLERANCE_ABS and _near(total, -probe["ours"]) and not probe["missing"]:
            raise bizproc.Invalid(WORDS["sign_turned"].format(ours=money(probe["ours"], ccy)))
        if old:
            sid = old["id"]
            db.update("bizproc_statements", "id", sid, {**fields, "evidence": db.jdump({**old["evidence"], **ev})})
        else:
            sid = db.insert("bizproc_statements", {
                "business_id": b["id"], "partner_id": partner_id, "ref": ref, **fields, "ours": float(probe["ours"]),
                "status": "differs", "evidence": db.jdump(ev), "by": str(by or "")[:80], "created_at": time.time()})
        events.state(b["id"], bizproc.SIGNAL)
        return {**_match(b, _need_statement(b, sid)), "new": not old}


def statement_looked(b: dict, statement_id: int, *, found: str, by: str, run_id: str | None = None) -> dict:
    """The robot looked at a statement that differs and says what it found: now the member decides."""
    found = bizproc._text(found, 2000)
    errs = _errors_of({"found": found}) + ([] if found else ["found: say what makes the difference"])
    if errs:
        raise bizproc.Invalid(errs)
    with bizproc._lock:
        s = _need_statement(b, statement_id)
        if s["status"] != "differs":
            return _statement_view(s)
        s["evidence"] = {**s["evidence"], "found": found, "found_by": str(by or "")[:80], "found_run": run_id}
        db.update("bizproc_statements", "id", s["id"], {"evidence": db.jdump(s["evidence"])})
        return _match(b, s)


def accept_statement(b: dict, statement_id: int, who: str) -> dict:
    """The member takes the partner's total: the difference is booked as a correction."""
    _member(who)
    with bizproc._lock:
        s = _need_statement(b, statement_id)
        if s["status"] != "differs":
            raise bizproc.Refused(WORDS["not_differs"].format(status=WORDS["statement"][s["status"]].lower()))
        _agree(b, s, _scope(s), "accepted", who)
        return _statement_view(_need_statement(b, s["id"]))


def _rematch(b: dict) -> None:
    """Statements that differed: a bill or a correction since may have made them agree."""
    for r in db.q("SELECT * FROM bizproc_statements WHERE business_id=? AND status='differs' ORDER BY id DESC LIMIT ?",
                  (b["id"], VIEW_STATEMENTS)):
        _match(b, _statement(r))



def measured_fees(b: dict) -> list[dict]:
    """The fee a unit was really billed, per partner, step and currency: [{partner_id, partner, step, currency, fee_unit, units, portfolios, amount, stated_fee}] (positive numbers)."""
    groups: dict[tuple, dict] = {}
    for r in _rows("business_id=? AND step!='' AND kind IN ('charge','adjust') AND status IN ('billed','settled')",
                   (b["id"],)):
        a = _app(r)
        units = bizproc._num(a["qty"] if a.get("qty") is not None else a.get("matched")) if r["kind"] == "charge" else 0
        g = groups.setdefault((r["partner_id"], r["step"], r["currency"]), {})
        x = g.setdefault(r["flow_id"], [0.0, Decimal("0.00")])
        x[0] += units or 0
        x[1] -= _cents(r["amount"])
    partners = bizproc.partner_rows(b["id"]) if groups else {}
    wait: dict[tuple, float] = {}
    for r in _rows("business_id=? AND step!='' AND flow_id IS NOT NULL AND kind='charge' AND status='expected'",
                   (b["id"],)):
        key = (r["partner_id"], r["step"], r["currency"], r["flow_id"])
        wait[key] = wait.get(key, 0.0) + (bizproc._num(_app(r).get("qty")) or 0)
    out = []
    for (pid, step, ccy), flows in groups.items():
        for fid, x in flows.items():
            if fid is not None and x[0] > 0 and (n := _passed(fid, step)) > 0:
                x[0] = min(x[0], max(0.0, n - wait.get((pid, step, ccy, fid), 0.0)) or x[0])
        known = [(u, a) for u, a in flows.values() if u > 0]
        if not known:
            continue
        units, amount = sum(u for u, _ in known), sum(a for _, a in known)
        p = partners.get(pid) or {}
        out.append({"partner_id": pid, "partner": _quote(p.get("name") or f"partner {pid}", 80), "step": step,
                    "currency": ccy, "fee_unit": round(float(amount) / units, 6), "units": units,
                    "portfolios": sum(1 for f, (u, _) in flows.items() if f is not None and u > 0),
                    "amount": float(amount), "stated_fee": _fact(p, "fee_unit")})
    return out


def portfolio_costs(flow_id: int) -> list[dict]:
    """What a portfolio's way through the partners cost against what was expected of it, per currency (positive = a cost): [{currency, cost, pending, disputed, plan, difference, entries}]."""
    groups: dict[str, list[dict]] = {}
    for r in _rows("flow_id=? AND status!='void' AND kind IN ('charge','refund','claim','adjust')", (flow_id,)):
        groups.setdefault(r["currency"], []).append(r)
    out = []
    for ccy, rows in sorted(groups.items()):
        cost = -_sum([r for r in rows if r["status"] in ("billed", "settled")])
        pending = -_sum([r for r in rows if r["status"] == "expected"])
        plan = pending - sum((_cents((_app(r).get("expected") or {}).get("amount") or 0) for r in rows), Decimal(0))
        out.append({"currency": ccy, "cost": float(cost), "pending": float(pending),
                    "disputed": float(-_sum([r for r in rows if r["status"] == "disputed"])), "plan": float(plan),
                    "difference": float(cost + pending - plan), "entries": len(rows)})
    return out



def _statement_view(s: dict) -> dict:
    return {"id": s["id"], "partner_id": s["partner_id"], "ref": vault.redact(s["ref"]), "currency": s["currency"],
            "stated": s["stated"], "ours": s["ours"],
            "difference": 0.0 if s["status"] == "matched" else float(_cents(s["stated"]) - _cents(s["ours"])),
            "period_from": s["period_from"], "period_to": s["period_to"], "status": s["status"],
            "words": WORDS["statement"][s["status"]], "found": vault.redact(s["evidence"].get("found") or ""),
            "by": s["by"], "at": s["created_at"], "can": ["accept"] if s["status"] == "differs" else []}


def _can(r: dict) -> list[str]:
    if r["status"] == "void":
        return []
    if r["kind"] in PAYMENTS or r["status"] == "expected":
        return ["void"]
    if r["status"] == "disputed":
        return ["resolve", "void"]
    return (["settle"] if r["status"] == "billed" and _cents(r["amount"]) else []) + ["dispute", "void"]


def view(b: dict) -> dict:
    """The tab's `money`: {rows, statements, entries}."""
    bid = b["id"]
    partners = {k: {"id": k, "name": n} for k, n in _names(bid).items()}
    tasks = {t["ref"]: t["id"] for t in db.q("SELECT id, ref FROM tasks WHERE business_id=? AND list='checklist' AND "
                                             "status='open' AND ref LIKE ? ORDER BY id", (bid, PAY_REF + "%"))}
    trades = {f["id"]: f["trade_id"]
              for f in db.q("SELECT id, trade_id FROM bizproc_flows WHERE business_id=?", (bid,))}
    rows = [{**r, "task_id": tasks.get(f"{PAY_REF}{r['partner_id']}:{r['currency']}")} for r in net(bid)]
    entries = []
    for r in reversed(_rows(
            "id IN (SELECT id FROM bizproc_entries WHERE business_id=? AND NOT (ref LIKE ? AND status IN "
            "('expected','void')) AND NOT (status='void' AND json_extract(evidence, '$.app.covered_by') IS NOT NULL) "
            "ORDER BY id DESC LIMIT ?)", (bid, OWN_REF + "pay:%", VIEW_ENTRIES))):
        app = _app(r)
        entries.append({
            "id": r["id"], "partner": partners.get(r["partner_id"]) or {"id": r["partner_id"], "name": ""},
            "kind": r["kind"], "label": WORDS["kind"][r["kind"]], "amount": r["amount"], "currency": r["currency"],
            "status": r["status"], "ref": vault.redact(r["ref"]),
            "words": WORDS["status"]["taken" if r["status"] == "settled" and app.get("taken") else r["status"]],
            "step": r["step"], "flow_id": r["flow_id"], "trade_id": trades.get(r["flow_id"]), "due_at": r["due_at"],
            "at": r["at"], "settled_at": r["settled_at"], "statement_id": r["statement_id"], "by": r["by"],
            "why": vault.redact((app.get("dispute") or {}).get("why") if r["status"] == "disputed" else r["why"]) or "",
            "units": app.get("qty"), "difference": (app.get("expected") or {}).get("difference"), "can": _can(r)})
    sts = [{**_statement_view(_statement(s)), "partner": partners.get(s["partner_id"])}
           for s in db.q("SELECT * FROM bizproc_statements WHERE business_id=? ORDER BY id DESC LIMIT ?",
                         (bid, VIEW_STATEMENTS))]
    return {"rows": rows, "statements": sts, "entries": entries}
