from __future__ import annotations

import json
import math
import time
from typing import Any

from . import bizproc, db, events

EPS = 1e-6
DAY = 86400.0
BYS = ("app", "code", "robot", "member")
REF_MAX, WHY_MAX, EVIDENCE_MAX = 300, 1000, 8000
CLOCK_SLACK_S = 300.0
ROWS_MAX = 30
LINES_MAX = 100
UNPLACED_DAYS = 7
SEEN_DAYS = (1.0, 7.0)
DISPOSAL = ("liquidate", "write_off")
NOT_ENTRY = (*DISPOSAL, "returns", "settle")
HOLD_DAYS = 14.0
DELIVERY_DAYS = 14.0
END_SHARE = 0.2
STAGES = ("created", "ready", "bought", "running", "selling", "settling", "settled", "expired", "discarded")

WORDS = {
    "why": {
        "placed": "the portfolio was placed",
        "placed_before": "the portfolio was placed before the process was written down",
        "placed_listed": "its position is already listed for sale",
        "sold": "sold, as the portfolio's own record says",
        "sold_early": "sold, as the portfolio's own record says; the sale came before the report of the step “{step}”",
        "listed": "its position is listed for sale",
        "sold_on_way": "sold, as the portfolio's own record says; on the way to the buyer",
        "not_sold": "the market still shows them as held, so they were not sold",
        "not_there_yet": "for sale already; whether they arrived is not reported yet",
        "ended_on_way": "sold before the portfolio ended; nobody reported the delivery",
        "step_gone": "the step “{old}” is no longer in the process",
        "not_to_buyer": "they were sold, and the step “{old}” no longer brings units to the buyer",
        "to_buyer": "they are not sold, and the step “{old}” brings sold units to the buyer now",
        "back": "the portfolio is placed after all",
        "cancelled": "the portfolio was cancelled",
        "reverted": "the portfolio was not placed after all",
    },
    "reading": {
        "never_filled": "the app's reading: the market never filled this line",
        "part_filled": "the app's reading: the market filled only {filled} of {placed}",
        "sold": "the app's reading: the position is closed and no report says how these units were sold",
        "loss": "the app's reading: the portfolio ended and nothing came back for these units",
        "no_sale": "the app's reading: the portfolio ended and no sale of these units is on record",
    },
    "late": {
        "title": "Portfolio #{tid}: {units} late at “{step}”",
        "late": "These units should have passed “{step}” within {days}:",
        "no_limit": "These units have been at “{step}” for more than {days}, and the process sets no limit for it:",
        "near_end": "These units are still at “{step}”, and their sale has to end soon:",
        "line": "- {units} of {title}, there since {since}",
        "more": "- and {n} more items",
        "robot": "The robot asks where they are.",
        "member": "Find out where they are. If a count is wrong, correct it on the Execute tab.",
        "released": "The sale does not wait for them any longer: they may be listed now, although no report says that "
                    "they reached “{step}”.",
    },
    "over": "the units moved on",
    "held": "not listed for sale yet: {units} still before “{step}”",
    "row": {
        "ready": "P34 chose it. It waits for you to buy it.",
        "created": "A question has to be answered before you buy it.",
        "no_flow": "Bought. Its units are counted at the next check.",
        "no_process": "Bought. Its units are not counted, because this business's process is not written down yet.",
        "no_process_press": " Press “{button}” at the top of this tab to have it written down.",
        "at": "{units} at “{step}”",
        "late": "{units} late",
        "not_listed": "Nothing of it is for sale until units reach “{step}”.",
        "settling": "Every unit has left. The money is still being settled.",
        "gone": "The market no longer lists it, and these units are not reported sold.",
        "on_way": "These units are sold. Nobody reported yet that the buyer has them.",
        "expired": "Not bought in time.",
        "discarded": "Not bought.",
        "cancelled": "Cancelled after it was placed.",
        "reverted": "It was not placed after all.",
    },
    "ends": {"sold": "sold", "liquidated": "liquidated", "written_off": "written off", "lost": "lost",
             "returned": "returned", "cancelled": "cancelled"},
    "track": {"created": "Created", "bought": "Bought", "settled": "Settled"},
    "err": {
        "flow": "flow: no portfolio with the number {id} is followed in this business",
        "line": "line: “{line}” is not a line of this portfolio; its lines: {lines}",
        "place": "{field}: “{key}” is neither a step units pass nor an end; steps: {steps}; ends: {ends}",
        "enter": "frm: units enter only when a portfolio is placed; name the step they leave",
        "same": "dst: the units are at “{key}” already",
        "qty": "qty: a number of units above zero",
        "enough": "qty: only {have} of “{line}” are at “{frm}”, not {qty}",
        "ref": f"ref: the event's own id, 1 to {REF_MAX} characters; the same id is recorded once",
        "by": f"by: one of {', '.join(BYS)}",
        "at": "at: when it happened, in seconds since 1970, not in the future",
        "why": "why: a step back or out of an end is a correction; say how you know",
        "evidence": f"evidence: an object of at most {EVIDENCE_MAX} characters",
        "secret": "{field}: it contains a password or a key; leave it out",
    },
}



def _q(v: float) -> str:
    return f"{round(float(v), 6):,.6f}".rstrip("0").rstrip(".")


def _units(v: float) -> str:
    return f"{_q(v)} unit{'' if abs(v - 1) <= EPS else 's'}"


def _days(v: float) -> str:
    return f"{_q(v)} day{'' if abs(v - 1) <= EPS else 's'}"


def _date(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts or 0))


def _log(b: dict | None, what: str, e: BaseException) -> None:
    try:
        events.emit("error", f"the portfolios' way through the process: {what}: {e}", business_id=(b or {}).get("id"))
    except Exception:
        pass


def _marks(items: Any) -> str:
    return ",".join("?" * len(items))


def unit_steps(v: dict | None) -> list[dict]:
    """The steps units pass, in order: not what is done once (an account) or once a period (a statement)."""
    return [s for s in ((v or {}).get("doc") or {}).get("steps") or []
            if s["per"] not in ("once", "period") or s["kind"] in ("buy", "sell", *DISPOSAL)]


def _entry(bid: str, steps: list[dict]) -> str:
    """The step bought units start at: the first one after the purchase that every unit passes."""
    bought = next((i for i, s in enumerate(steps) if s["kind"] == "buy"), -1)
    rows = bizproc.step_rows(bid)
    while bought + 1 < len(steps) and bought >= 0 and steps[bought + 1]["kind"] == "pay" and \
            (rows.get(steps[bought + 1]["key"]) or {}).get("engine") == "placing":
        bought += 1
    rest = [s for s in steps[bought + 1:] if s["kind"] not in NOT_ENTRY]
    pick = next((s for s in rest if s["required"]), None) or (rest[0] if rest else steps[max(bought, 0)])
    return pick["key"]


def _sells_first(steps: list[dict]) -> bool:
    """The sale comes before the purchase: a recorded sale is then no sign that the units left the process."""
    kinds = [s["kind"] for s in steps]
    return "buy" in kinds and "sell" in kinds and kinds.index("sell") < kinds.index("buy")


def _after_sale(steps: list[dict]) -> list[str]:
    """The steps sold units still pass on their way to the buyer: those the document marks `to_buyer`."""
    if _sells_first(steps):
        return []
    last = max((i for i, s in enumerate(steps) if s["kind"] == "sell"), default=len(steps))
    return [s["key"] for s in steps[last + 1:] if s.get("to_buyer") and s["kind"] not in NOT_ENTRY]


def _onward(steps: list[dict]) -> str | None:
    """The step units go to when they are sold: the first `to_buyer` one that every unit passes."""
    past = _after_sale(steps)
    return next((s["key"] for s in steps if s["key"] in past and s["required"]), None)


def _next_all(steps: list[dict], i: int) -> str:
    """The step every unit takes after the i-th one, the sale at the latest."""
    return next((s for s in steps[i + 1:] if s["kind"] == "sell" or s["required"] and s["kind"] not in NOT_ENTRY),
                steps[i + 1])["key"]


def _listed_at(steps: list[dict]) -> str | None:
    """The step units are at once their position is for sale: the one after the listing."""
    last = max((i for i, s in enumerate(steps) if s["kind"] == "sell"), default=None)
    if last is None:
        return None
    lists = [i for i, s in enumerate(steps[:last]) if s["kind"] == "list"]
    return _next_all(steps, lists[-1]) if lists else next(s["key"] for s in steps if s["kind"] == "sell")


def _sale_from(steps: list[dict]) -> int | None:
    """The index of the first step whose units may be listed for sale; None when the process names none."""
    named = next((i for i, s in enumerate(steps) if s["sellable_from"]), None)
    if named is None:
        return None
    bought = next((i for i, s in enumerate(steps) if s["kind"] == "buy"), -1)
    return min(named, next((i for i, s in enumerate(steps) if i > bought and s["kind"] in ("list", "sell")), named))



def _balances(where: str, args: Any) -> dict[int, dict[str, dict[str, float]]]:
    """{flow: {line: {step or end: units}}} of the moves `where` picks (SQL on bizproc_moves)."""
    out: dict[int, dict[str, dict[str, float]]] = {}
    for r in db.q(f"SELECT flow_id, line, place, SUM(q) q FROM (SELECT flow_id, line, dst place, qty q FROM "
                  f"bizproc_moves WHERE {where} UNION ALL SELECT flow_id, line, frm place, -qty q FROM bizproc_moves "
                  f"WHERE frm!='' AND {where}) GROUP BY flow_id, line, place", (*args, *args)):
        places = out.setdefault(r["flow_id"], {}).setdefault(r["line"], {})
        if r["q"] > EPS:
            places[r["place"]] = round(r["q"], 9)
    return out


def balances(flow_id: int) -> dict[str, dict[str, float]]:
    """{line: {step key or end: units there}}: where a portfolio's units are now."""
    return _balances("flow_id=?", (flow_id,)).get(flow_id, {})


OPEN_FLOWS = "flow_id IN (SELECT id FROM bizproc_flows WHERE business_id=? AND status='open')"


def open_balances(bid: str) -> dict[int, dict[str, dict[str, float]]]:
    """{flow: balances} of every open flow, in one query."""
    return _balances(OPEN_FLOWS, (bid,))


def _waiting(bid: str) -> dict[tuple[int, str, str], list[list[float]]]:
    """`_there` of the open flows."""
    return _there(OPEN_FLOWS, (bid,))


def _there(where: str, args: Any) -> dict[tuple[int, str, str], list[list[float]]]:
    """{(flow, line, place): [[since, units], …]} of the moves `where` picks: what is still there, the earliest arrival first."""
    out: dict[tuple[int, str, str], list[list[float]]] = {}
    for m in db.q(f"SELECT flow_id, line, frm, dst, qty, at FROM bizproc_moves WHERE {where} ORDER BY id", args):
        left = m["qty"]
        here = out.get((m["flow_id"], m["line"], m["frm"])) or []
        while here and left > EPS:
            took = min(left, here[0][1])
            here[0][1] -= took
            left -= took
            if here[0][1] <= EPS:
                here.pop(0)
        to = out.setdefault((m["flow_id"], m["line"], m["dst"]), [])
        to.append([m["at"], m["qty"]])
        to.sort(key=lambda x: x[0])
    return {k: v for k, v in out.items() if v}


def waiting_at(bid: str, step_key: str) -> list[dict]:
    """The units at a step: [{flow, trade_id, line, qty, since}], the longest waiting first."""
    trades = {r["id"]: r["trade_id"] for r in db.q(
        "SELECT id, trade_id FROM bizproc_flows WHERE business_id=? AND status='open'", (bid,))}
    out = [{"flow": f, "trade_id": trades[f], "line": line, "qty": round(sum(q for _, q in xs), 9), "since": xs[0][0]}
           for (f, line, place), xs in _waiting(bid).items() if place == step_key and f in trades]
    return sorted(out, key=lambda r: (r["since"], r["flow"], r["line"]))



def _write(b: dict, f: dict, line: str, frm: str, dst: str, qty: float, kind: str, ref: str, *, by: str = "app",
           why: str = "", evidence: dict | None = None, run_id: str | None = None, at: float | None = None) -> dict:
    now = time.time()
    mid = db.insert("bizproc_moves", {
        "business_id": b["id"], "flow_id": f["id"], "line": line, "frm": frm, "dst": dst, "qty": qty, "kind": kind,
        "ref": ref, "by": by, "run_id": run_id, "why": why, "evidence": db.jdump(evidence or {}),
        "at": now if at is None else at, "created_at": now})
    return _move_row(db.q1("SELECT * FROM bizproc_moves WHERE id=?", (mid,)) or {})


def _move_row(r: dict) -> dict:
    return {**r, "evidence": db.jload(r.get("evidence"), {}) or {}}


def _moves(flow_id: int) -> list[dict]:
    return db.q("SELECT line, frm, dst, qty, ref, by, created_at FROM bizproc_moves WHERE flow_id=? ORDER BY id", (flow_id,))


def _last_id(flow_id: int) -> int:
    return int((db.q1("SELECT MAX(id) n FROM bizproc_moves WHERE flow_id=?", (flow_id,)) or {}).get("n") or 0)


def _settle_flow(f: dict, status: str = "done", at: float | None = None) -> None:
    """A flow is open while any unit is at a step."""
    inside = any(p not in bizproc.ENDS for places in balances(f["id"]).values() for p in places)
    if inside or (status == "done" and _entering(f)):
        if f["status"] != "open":
            db.update("bizproc_flows", "id", f["id"], {"status": "open", "ended_at": None})
            f["status"] = "open"
    elif f["status"] == "open":
        db.update("bizproc_flows", "id", f["id"], {"status": status, "ended_at": time.time() if at is None else at})
        f["status"] = status


def _secret(field: str, text: str) -> list[str]:
    from . import secretscan
    return [WORDS["err"]["secret"].format(field=field)] if text and secretscan.find(text) else []


def move(b: dict, flow_id: Any, line: Any, frm: Any, dst: Any, qty: Any, *, ref: Any, by: str, why: Any = "",
         evidence: Any = None, run_id: str | None = None, at: Any = None) -> dict:
    """`qty` units of a line went from a step to a later step or an end (bizproc.ENDS)."""
    W, bid = WORDS["err"], b["id"]
    with bizproc._lock:
        f = None if isinstance(flow_id, bool) else db.q1(
            "SELECT * FROM bizproc_flows WHERE id=? AND business_id=?", (flow_id, bid))
        if not f:
            raise bizproc.Invalid(W["flow"].format(id=str(flow_id)[:40]))
        errs: list[str] = []
        ref = ref.strip() if isinstance(ref, str) else str(ref) if isinstance(ref, int) and ref is not True else ""
        line = str(line) if isinstance(line, (str, int)) and not isinstance(line, bool) else ""
        if not 0 < len(ref) <= REF_MAX:
            errs.append(W["ref"])
        else:
            same = db.q1("SELECT * FROM bizproc_moves WHERE flow_id=? AND line=? AND ref=?", (f["id"], line, ref))
            if same:
                return {**_move_row(same), "repeated": True}
        v = bizproc.current(bid)
        _conform(b, f, v)
        steps = unit_steps(v)
        keys = [s["key"] for s in steps]
        where = balances(f["id"])
        if line not in where:
            errs.append(W["line"].format(line=line[:80], lines=", ".join(list(where)[:20])))
        for field, key in (("frm", frm), ("dst", dst)):
            if field == "frm" and key in (None, ""):
                errs.append(W["enter"])
            elif not isinstance(key, str) or key not in (*keys, *bizproc.ENDS):
                errs.append(W["place"].format(field=field, key=str(key)[:40], steps=", ".join(keys),
                                              ends=", ".join(bizproc.ENDS)))
        known = all(isinstance(k, str) and k in (*keys, *bizproc.ENDS) for k in (frm, dst))
        if known and frm == dst:
            errs.append(W["same"].format(key=dst))
        n = bizproc._num(qty) if isinstance(qty, (int, float)) else None
        if n is None or n <= EPS:
            errs.append(W["qty"])
        elif known and line in where:
            have = where[line].get(frm, 0.0)
            if abs(n - have) <= max(EPS, 1e-9 * have):
                n = have
            elif n > have:
                errs.append(W["enough"].format(have=_q(have), line=line[:80], frm=frm, qty=_q(n)))
        if by not in BYS:
            errs.append(W["by"])
        when = time.time() if at is None else bizproc._num(at) if isinstance(at, (int, float)) else None
        if when is None or not 0 < when <= time.time() + CLOCK_SLACK_S:
            errs.append(W["at"])
        text = bizproc._text(why, WHY_MAX)
        kind = "advance"
        if known and (frm in bizproc.ENDS or (dst in keys and keys.index(dst) < keys.index(frm))):
            kind = "adjust"
            if not text:
                errs.append(W["why"])
        elif known and dst in bizproc.ENDS:
            kind = "end"
        try:
            ev = json.dumps(evidence, default=str, allow_nan=False) if isinstance(evidence, dict) else ""
        except (ValueError, TypeError):
            ev = ""
        if evidence is not None and (not ev or len(ev) > EVIDENCE_MAX):
            errs.append(W["evidence"])
        for field, x in (("ref", ref), ("why", text), ("evidence", ev)):
            errs += _secret(field, x)
        if errs:
            raise bizproc.Invalid(errs)
        out = _write(b, f, line, frm, dst, n, kind, ref, by=by, why=text, evidence=evidence, run_id=run_id, at=when)
        _settle_flow(f)
    if db.q1("SELECT 1 FROM bizproc_issues WHERE business_id=? AND key=? AND status='open'",
             (bid, f"overdue:{f['id']}:{frm}")):
        overdue(b)
    events.state(bid, bizproc.SIGNAL)
    return {**out, "repeated": False}



def _trade(b: dict, tid: Any) -> dict | None:
    from . import portfolio
    t = portfolio._row(tid)
    return t if t and t["business_id"] == b["id"] else None


def _placed(t: dict) -> dict[str, float]:
    """{line key: units placed} (two lines may share a key)."""
    from . import portfolio, sizing
    out: dict[str, float] = {}
    for ln in portfolio.placement_lines(t):
        q = sizing._loose(ln.get("qty"))
        if ln.get("key") not in (None, "") and q and q > EPS:
            out[str(ln["key"])] = out.get(str(ln["key"]), 0.0) + q
    return out


def _positions(tid: int) -> list[dict]:
    return db.q("SELECT id, key, status, qty, cost_basis, realized_pnl, gone_at, detail FROM positions WHERE "
                "trade_id=? ORDER BY id", (tid,))


def _lines_of(p: dict, lines: Any) -> list[str]:
    """The portfolio's lines a position stands for: its key, the lines its order lists, or the only one there is."""
    from .ledger import order_keys
    if str(p.get("key") or "") in lines:
        return [str(p["key"])]
    if p.get("key"):
        return []
    return sorted(order_keys(p) & set(lines)) or (list(lines) if len(lines) == 1 else [])


def _asked(bid: str, pids: list[str]) -> set[str]:
    """The positions with an ask on their venue, as the exit system recorded it (one taken down has none)."""
    from . import execution
    return {pid for pid, e in execution._latest(bid, pids, execution.PRICE_SQL).items() if e["kind"] != "cancel"}


def _listed(bid: str, tid: int, lines: Any) -> set[str]:
    pos = _positions(tid)
    up = _asked(bid, [p["id"] for p in pos]) if pos else set()
    return {k for p in pos if p["id"] in up for k in _lines_of(p, lines)}


def _first_recorded(bid: str) -> float:
    """When the process was first written down: its step rows are never deleted, its oldest versions are."""
    r = db.q1("SELECT MIN(created_at) at FROM bizproc_steps WHERE business_id=?", (bid,))
    return float((r or {}).get("at") or 0)


def _entering(f: dict) -> bool:
    """Its lines have not all come in: the app was stopped, or a write failed, while the flow was made."""
    return bool((db.jload(f.get("meta"), {}) or {}).get("entering"))


def _open_flow(b: dict, v: dict, t: dict, now: float, f: dict | None = None) -> tuple[dict | None, int]:
    """(the portfolio's flow, the lines that entered it now): every placed line's units at their first step, each line once (its move's ref is `placed`)."""
    from . import autopay, test_trades
    bid, tid = b["id"], t["id"]
    if f and not _entering(f):
        return f, 0
    placed = _placed(t)
    if not placed:
        return f, 0
    have = {r["line"] for r in db.q("SELECT line FROM bizproc_moves WHERE flow_id=? AND ref='placed'", (f["id"],))} \
        if f else set()
    steps = unit_steps(v)
    entry = _entry(bid, steps)
    sell = _listed_at(steps) or entry
    at = float(t.get("committed_at") or now)
    before = at < _first_recorded(bid)
    listed = _listed(bid, tid, placed)
    meta = {k: True for k, yes in (("test", test_trades.is_test(t)), ("no_money", autopay.no_money(t))) if yes}
    if not f:
        fid = db.insert("bizproc_flows", {
            "business_id": bid, "trade_id": tid, "version_id": v["id"], "status": "open", "started_at": at,
            "meta": db.jdump({**meta, "entering": True})})
        f = db.q1("SELECT * FROM bizproc_flows WHERE id=?", (fid,)) or {}
    placed = {line: q for line, q in placed.items() if line not in have}
    for line, q in placed.items():
        up = line in listed
        _write(b, f, line, "", sell if up else entry, q, "enter", "placed", at=now if before else at,
               why=WORDS["why"]["placed_listed" if up else "placed_before" if before else "placed"],
               evidence={"guess": True} if before and not up else None)
    f["meta"] = db.jdump(meta)
    db.update("bizproc_flows", "id", f["id"], {"meta": f["meta"]})
    return f, len(placed)


def _not_arrived(b: dict, f: dict, v: dict) -> int:
    steps = unit_steps(v)
    at, idx = _listed_at(steps), {s["key"]: i for i, s in enumerate(steps)}
    if at is None or steps[idx[at]]["kind"] == "sell":
        return 0
    where, n = balances(f["id"]), 0
    for m in db.q("SELECT line, dst, qty, at FROM bizproc_moves WHERE flow_id=? AND by='app' AND ref='placed' AND why=? "
                  "AND NOT EXISTS (SELECT 1 FROM bizproc_moves x WHERE x.flow_id=bizproc_moves.flow_id AND "
                  "x.line=bizproc_moves.line AND x.id!=bizproc_moves.id)", (f["id"], WORDS["why"]["placed_listed"])):
        if idx.get(m["dst"], -1) > idx[at] and where.get(m["line"], {}).get(m["dst"], 0.0) >= m["qty"] - EPS:
            _write(b, f, m["line"], m["dst"], at, m["qty"], "adjust", f"arrival:{_last_id(f['id'])}", at=m["at"],
                   why=WORDS["why"]["not_there_yet"])
            n += 1
    return n


def _conform(b: dict, f: dict, v: dict | None) -> int:
    """No unit stays at a step the process does not have (a new version of it, a portfolio placed after all): it goes to the step that took its place, `_heir`."""
    if not v:
        return 0
    steps = unit_steps(v)
    keys = [s["key"] for s in steps]
    n = 0
    gone = [(line, place, q) for line, places in balances(f["id"]).items() for place, q in places.items()
            if place not in keys and place not in bizproc.ENDS]
    last = _last_id(f["id"]) if gone else 0
    for line, place, q in gone:
        dst, title = _heir(b["id"], place, v, steps)
        _write(b, f, line, place, dst, q, "adjust", f"version:{v['id']}:{place}:{last}",
               why=WORDS["why"]["step_gone"].format(old=title), evidence={"version": v["seq"]})
        n += 1
    if f.get("version_id") != v["id"]:
        past = _after_sale(steps)
        old = {"doc": db.jload((db.q1("SELECT doc FROM bizproc_versions WHERE id=?", (f.get("version_id"),)) or
                                {}).get("doc"), {}) or {}}
        was = _after_sale(unit_steps(old))
        for s in unit_steps(old):
            key, last = s["key"], _last_id(f["id"])
            if key not in keys or (key in was) == (key in past):
                continue
            dst, kind, why = ("sold", "end", "not_to_buyer") if key in was else \
                (_heir(b["id"], key, v, steps, int(f["version_id"]) + 1)[0], "adjust", "to_buyer")
            for line, places in balances(f["id"]).items():
                if key in places:
                    _write(b, f, line, key, dst, places[key], kind, f"version:{v['id']}:{key}:{last}",
                           why=WORDS["why"][why].format(old=s["title"]), evidence={"version": v["seq"]})
                    n += 1
        db.update("bizproc_flows", "id", f["id"], {"version_id": v["id"]})
        f["version_id"] = v["id"]
    return n


def _heir(bid: str, gone: str, v: dict, steps: list[dict], upto: int | None = None) -> tuple[str, str]:
    for r in db.q("SELECT doc FROM bizproc_versions WHERE business_id=? AND id<? ORDER BY id DESC",
                  (bid, upto or v["id"])):
        doc = {"doc": db.jload(r["doc"], {}) or {}}
        old = doc["doc"].get("steps") or []
        i = next((i for i, s in enumerate(old) if s["key"] == gone), None)
        if i is None:
            continue
        past, on_way = _after_sale(steps), gone in _after_sale(unit_steps(doc))
        was, now_ = {s["key"] for s in old}, {s["key"]: s for s in steps if (s["key"] in past) == on_way}
        kind, title = old[i]["kind"], old[i]["title"]
        for x, branch in [(x, branch) for branch in (False, True) for x in old[i:]]:
            branch = branch or x is old[i] and not x["required"]
            to = x["key"] if x["key"] in now_ else next((k for k, s in now_.items() if s["kind"] == x["kind"] and
                                                         k not in was and (branch or s["required"])), None)
            if to and not branch and not now_[to]["required"]:
                continue
            if to and (x is old[i] or kind in DISPOSAL or now_[to]["kind"] not in NOT_ENTRY):
                return to, title
        if on_way:
            return "sold", title
        back = [s["key"] for s in reversed(old[:i]) if s["key"] in now_ and
                now_[s["key"]]["kind"] not in (*NOT_ENTRY, "buy")]
        back.sort(key=lambda k: now_[k]["kind"] != kind)
        return back[0] if back else _entry(bid, steps), title
    return _entry(bid, steps), gone


def _reopen(b: dict, f: dict) -> int:
    """A portfolio that ended is placed after all: what its end put away goes back to where it was."""
    done = {r["ref"] for r in db.q("SELECT ref FROM bizproc_moves WHERE flow_id=? AND ref LIKE 'reopened:%'",
                                   (f["id"],))}
    n = 0
    for m in db.q("SELECT * FROM bizproc_moves WHERE flow_id=? AND by='app' AND ref LIKE 'ended:%' ORDER BY id",
                  (f["id"],)):
        ref = f"reopened:{m['id']}"
        have = balances(f["id"]).get(m["line"], {}).get(m["dst"], 0.0)
        if ref in done or have <= EPS:
            continue
        _write(b, f, m["line"], m["dst"], m["frm"], min(m["qty"], have), "adjust", ref, why=WORDS["why"]["back"])
        n += 1
    return n


def _sales(bid: str, t: dict, lines: Any) -> dict[str, dict]:
    """{line: {units, lost, at, price, venue, most}} sold so far, as own_lines keeps it (the exit system's fills and the position reports)."""
    from . import own_lines
    pos: dict[str, dict] | None = None
    key_of: dict[str, list[str]] = {}
    out: dict[str, dict] = {}
    rows = [r for r in own_lines.lines(bid, trade_id=t["id"], limit=5000) if not r.get("withdrawn_at")]
    of: dict[str, list[dict]] = {}
    for r in rows:
        for e in r["sold"]:
            if isinstance(e, dict) and e.get("kind") != "gone":
                of.setdefault(str(e.get("position_id")), []).append(e)
    for r in rows:
        for e in r["sold"]:
            u = own_lines._f(e.get("units")) if isinstance(e, dict) else None
            if not u or u <= EPS or e.get("kind") == "gone":
                continue
            if pos is None:
                pos = {p["id"]: p for p in _positions(t["id"])}
                key_of = {k: _lines_of(p, lines) for k, p in pos.items()}
            line = next((k for k in (*(key_of.get(e.get("position_id")) or []), *map(str, r["trade_keys"]), r["key"])
                         if k in lines), None)
            if line is None:
                continue
            o = out.setdefault(line, {"units": 0.0, "lost": 0.0, "at": None, "price": None, "venue": "", "filled": 0.0})
            o["filled"] += u if e.get("fill_id") else 0.0
            last = e.get("last") or e
            p = pos.get(e.get("position_id")) or {}
            if not e.get("fill_id") and p.get("status") in ("settled", "closed") and p.get("gone_at") is None and \
                    _worthless(t, line, list(pos.values()), lines, e, of[str(e.get("position_id"))]):
                lost = min(u, own_lines._f(last.get("units")) or u)
                o["lost"] += lost
                u -= lost
            if u <= EPS:
                continue
            o["units"] += u
            at = own_lines._f(last.get("at"))
            if at is not None and (o["at"] is None or at >= o["at"]):
                o.update(at=at, price=own_lines._f(e.get("price")), venue=str(e.get("venue") or "")[:200])
    placed = _placed(t) if out else {}
    for line, o in out.items():
        held_ = sum(own_lines._f(p.get("qty")) or 0.0 for pid, p in (pos or {}).items() if key_of[pid] == [line] and
                    p["status"] not in ("settled", "closed", "cancelled") and p.get("gone_at") is None)
        rest = placed.get(line, 0.0) - held_
        o["most"] = max(o["filled"], rest) if held_ > EPS and rest > -EPS else None
    return out


def _unit_cost(t: dict, line: str) -> float:
    from . import own_lines
    rows = [(own_lines._f(x.get("qty")) or 0.0, own_lines._f(x.get("unit_cost")) or 0.0) for x in t["lines"]
            if str(x.get("key")) == line]
    units = sum(q for q, _ in rows)
    return sum(q * c for q, c in rows) / units if units > EPS else 0.0


def _result(t: dict, line: str, pos: list[dict], lines: Any) -> tuple[float, float, bool] | None:
    from . import own_lines
    whole, placed = own_lines._f(t.get("realized_pnl")), _placed(t)

    def cost(keys: Any) -> float:
        return sum(_unit_cost(t, k) * placed.get(k, 0.0) for k in keys)
    own, others, own_keys, told = 0.0, 0.0, set(), set()
    for p in pos:
        pnl, keys = own_lines._f(p.get("realized_pnl")), _lines_of(p, lines)
        if pnl is None:
            continue
        if line in keys:
            own += pnl
            own_keys |= set(keys)
        else:
            others += pnl
            told |= set(keys)
    if own_keys and (whole is None or abs(own - whole) > 1e-9 * max(1.0, abs(whole)) or not set(placed) - own_keys):
        return own, cost(own_keys), own_keys == {line}
    if whole is None:
        return None
    return whole - others, (own_lines._f(t.get("capital")) or cost(placed)) - cost(told), False


def _nothing_back(cost: float, pnl: float) -> bool:
    return cost + pnl <= 0.01 * cost


def _worthless(t: dict, line: str, pos: list[dict], lines: Any, e: dict, entries: list[dict]) -> bool:
    """Nothing came back for the units a position held when it closed (`e`, its sale without a fill id; `entries`: all its sales)."""
    from . import own_lines
    f = own_lines._f
    last, unit = e.get("last") or e, _unit_cost(t, line)
    price, n = f(last.get("price")), f(last.get("units")) or 0.0
    derived = last["derived"] if "derived" in last else e.get("price_basis") == "derived"
    if price is not None and not derived:
        return price <= 0.01 * unit
    earlier = max(0.0, (f(e.get("units")) or 0.0) - n)
    filled = [x for x in entries if x.get("fill_id")]
    said = _result(t, line, pos, lines)
    if unit <= 0 or said is None:
        return price is not None and abs(price) <= EPS and earlier <= EPS and not filled
    pnl, cost, own = said
    if not own or sum(1 for x in pos if line in _lines_of(x, lines)) != 1:
        return cost > 0 and _nothing_back(cost, pnl)
    if cost > 0 and _nothing_back(cost, pnl):
        return True
    cost = unit * sum(f(x.get("units")) or 0.0 for x in entries)
    brought = 0.0
    for units, each in ((earlier, last.get("before")), *((f(x.get("units")) or 0.0, x.get("price")) for x in filled)):
        if units > EPS:
            if f(each) is None:
                return False
            brought += units * f(each)
    return abs(cost + pnl - brought) <= 0.01 * unit * n


_past: dict[tuple, set[str]] = {}


def _crossed(bid: str, moves: list[dict]) -> list[tuple[dict, bool, bool]]:
    vs = db.q("SELECT id, created_at FROM bizproc_versions WHERE business_id=? ORDER BY id", (bid,)) if moves else []
    if len(_past) > 5000:
        _past.clear()
    for k in ((v["id"], v["created_at"]) for v in vs):
        if k not in _past:
            doc = (db.q1("SELECT doc FROM bizproc_versions WHERE id=?", (k[0],)) or {}).get("doc")
            _past[k] = set(_after_sale(unit_steps({"doc": db.jload(doc, {}) or {}})))
    out = []
    for m in moves:
        v = next((v for v in reversed(vs) if v["created_at"] <= m["created_at"]), vs[0] if vs else None)
        sold = {"sold", "liquidated", *(_past.get((v["id"], v["created_at"])) or () if v else ())}
        to = m["dst"] in sold
        out.append((m, to if m["by"] == "app" and m["ref"].startswith("version:") else m["frm"] in sold, to))
    return out


def _book_sales(b: dict, f: dict, v: dict, t: dict, *, ended: bool = False) -> int:
    steps = unit_steps(v)
    if _sells_first(steps) and not ended:
        return 0
    where, journal = balances(f["id"]), _moves(f["id"])
    if not any(p not in bizproc.ENDS for places in where.values() for p in places) and \
            not any(m["by"] == "app" and m["ref"].startswith("sold:") for m in journal):
        return 0
    sales = _sales(b["id"], t, where)
    if not sales:
        return 0
    idx = {s["key"]: i for i, s in enumerate(steps)}
    sells = [s["key"] for s in steps if s["kind"] == "sell"]
    last = max(idx[k] for k in sells)
    past = _after_sale(steps)
    onward = _onward(steps)
    order = [*sells, *(s["key"] for s in reversed(steps[:last]) if s["key"] not in sells),
             *(s["key"] for s in sorted(steps[last + 1:], key=lambda s: s["kind"] in NOT_ENTRY)
               if s["key"] not in past)]
    moves = _crossed(b["id"], journal)
    n = 0
    for line, s in sales.items():
        mine = [x for x in moves if x[0]["line"] == line]
        own = [m for m, _, _ in mine if m["by"] == "app" and m["ref"].startswith("sold:")]
        booked = sum(m["qty"] for m in own) - sum(m["qty"] for m, _, _ in mine if m["by"] == "app" and
                                                  m["ref"].startswith("unsold:"))
        most = math.inf if s["most"] is None or ended else s["most"]
        gone = sum(where[line].get(k, 0.0) for k in (*past, "sold", "liquidated"))
        for m in reversed(own):
            q = min(booked - most, gone - most, m["qty"], where[line].get(m["dst"], 0.0))
            if q > EPS:
                back = m["frm"] if m["frm"] in idx else sells[0]
                if back in sells and not any(x["by"] != "app" for x, _, _ in mine):
                    back = _listed_at(steps) or back
                _write(b, f, line, m["dst"], back, q, "adjust", f"unsold:{_last_id(f['id'])}",
                       why=WORDS["why"]["not_sold"])
                where[line][m["dst"]] -= q
                where[line][back] = where[line].get(back, 0.0) + q
                booked, gone, n = booked - q, gone - q, n + 1
        told = sum(m["qty"] for m, was, to in mine if to and not was and
                   not (m["by"] == "app" and m["ref"].startswith("sold:")))
        told -= sum(m["qty"] for m, was, to in mine if was and not to and m["by"] == "app" and
                    m["ref"].startswith("reopened:"))
        left = min(s["units"] - booked - told, most - gone)
        at = min(s["at"] or time.time(), time.time())
        for key in order:
            q = min(left, where[line].get(key, 0.0))
            if q <= EPS:
                continue
            step = steps[idx[key]]
            early = idx[key] < last and step["kind"] not in ("sell", "list")
            booked += q
            left -= q
            to, ref = "liquidated" if step["kind"] == "liquidate" else onward or "sold", f"sold:{round(booked, 6)!r}"
            if any(m["ref"] == ref for m in own):
                ref = f"{ref}:{_last_id(f['id'])}"
            _write(b, f, line, key, to, q, "adjust" if early else "advance" if to == onward else "end", ref, at=at,
                   why=WORDS["why"]["sold_early" if early else "sold_on_way" if to == onward else "sold"].format(
                       step=step["title"]),
                   evidence={"sold_on_record": round(s["units"], 6), "price": s["price"], "venue": s["venue"]})
            n += 1
    return n


def _advance_listed(b: dict, f: dict, v: dict) -> int:
    """A listing step the exit system does has no code of its own: units pass it once their position has an ask on the venue."""
    steps = unit_steps(v)
    lists = [i for i, s in enumerate(steps[:-1]) if s["kind"] == "list"]
    if not lists:
        return 0
    where, rows = balances(f["id"]), bizproc.step_rows(b["id"])
    up: set[str] | None = None
    n = 0
    for i in lists:
        key = steps[i]["key"]
        here = {line: p[key] for line, p in where.items() if key in p}
        if not here or (rows.get(key) or {}).get("engine") != "exit":
            continue
        up = _listed(b["id"], f["trade_id"], where) if up is None else up
        for line, q in here.items():
            if line in up:
                _write(b, f, line, key, _next_all(steps, i), q, "advance", f"listed:{_last_id(f['id'])}",
                       why=WORDS["why"]["listed"])
                n += 1
    return n


def _reading(t: dict, line: str, pos: list[dict], sale: dict, before_sale: bool,
             reported: bool) -> tuple[str, str] | None:
    """(end, words): what became of the units of a line nobody reported when its portfolio settled or closed."""
    lines = {str(x.get("key")) for x in t["lines"]}
    mine = [p for p in pos if line in _lines_of(p, lines)]
    if mine and all(p["status"] == "cancelled" for p in mine):
        return "cancelled", "never_filled"
    if not mine and pos and not reported and all(_lines_of(p, lines) for p in pos):
        return "cancelled", "never_filled"
    if sale.get("lost"):
        return "written_off", "loss"
    if sale.get("units"):
        return "written_off", "no_sale"
    closed = [p for p in mine if p["status"] in ("settled", "closed") and p.get("gone_at") is None]
    said = _result(t, line, pos, lines)
    if said and said[1] > 0:
        return ("written_off", "loss") if _nothing_back(said[1], said[0]) else ("sold", "sold")
    if closed:
        return "sold", "sold"
    if t["status"] == "settled" and before_sale and any(p.get("gone_at") is not None for p in mine):
        return None
    return "written_off", "no_sale"


def _unfilled(bid: str, fid: int, line: str, pos: list[dict], sale: dict, steps: list[dict]) -> tuple[float, float]:
    from . import own_lines
    placed = float((db.q1("SELECT SUM(qty) n FROM bizproc_moves WHERE flow_id=? AND line=? AND kind='enter'",
                          (fid, line)) or {}).get("n") or 0)
    where, sold, lost = balances(fid), sale.get("units") or 0.0, sale.get("lost") or 0.0
    mine, ends = [p for p in pos if line in _lines_of(p, where)], where.get(line, {})
    if sold + lost <= EPS or not any(own_lines._f(p.get("qty")) is not None for p in mine):
        return 0.0, placed
    held_ = sum(own_lines._f(p.get("qty")) or 0.0 for p in mine if p["status"] != "cancelled" and
                (p["status"] not in ("settled", "closed") or p.get("gone_at") is not None))
    sold = max(sold, sum(ends.get(k, 0.0) for k in ("sold", "liquidated")))
    others = [k for k in bizproc.ENDS if k not in ("sold", "liquidated")]
    behind = {s["key"] for s in steps[next((i for i, s in enumerate(steps) if s["kind"] == "sell"), len(steps)):]}
    left_by = [x for x in _crossed(bid, _moves(fid)) if x[0]["line"] == line and x[0]["dst"] in others]
    twice = sum(m["qty"] for m, was, _ in left_by if was) + \
        min(lost, sum(m["qty"] for m, was, _ in left_by if m["frm"] in behind and not was))
    left = placed - sold - lost - held_ - max(0.0, sum(ends.get(k, 0.0) for k in others) - twice)
    return (left if left > max(EPS, 1e-9 * placed) else 0.0), placed


def _end(b: dict, f: dict, v: dict, t: dict, now: float) -> int:
    """The portfolio ended: the sales on record first, then what the market never filled, then the rest by the evidence there is, marked as the app's reading."""
    n = _book_sales(b, f, v, t, ended=True)
    where = balances(f["id"])
    rest = {(line, p): q for line, places in where.items() for p, q in places.items() if p not in bizproc.ENDS}
    if not rest:
        _settle_flow(f, "done" if where and not _entering(f) else "closed")
        return n
    at = min(float(t.get("closed_at") or t.get("settled_at") or t.get("reverted_at") or now), now)
    dropped = t["status"] in ("cancelled", "reverted")
    pos = [] if dropped else _positions(t["id"])
    sales = {} if dropped else _sales(b["id"], t, where)
    reported = {m["line"] for m in _moves(f["id"]) if m["by"] != "app"}
    steps = unit_steps(v)
    sale = next((i for i, s in enumerate(steps) if s["sellable_from"] or s["kind"] in ("list", "sell")), len(steps))
    before, past = {s["key"] for s in steps[:sale]}, set(_after_sale(steps))
    there = _there("flow_id=?", (f["id"],)) if any(p in past for _, p in rest) else {}
    limit = {s["key"]: s["days"].get("max") or 0.0 for s in steps}
    end, onward = at, _onward(steps)
    last = _last_id(f["id"])
    if not dropped:
        place_of = {s["key"]: i for i, s in enumerate(steps)}
        for line in dict.fromkeys(line for line, _ in rest):
            never, placed = _unfilled(b["id"], f["id"], line, pos, sales.get(line) or {}, steps)
            filled = placed - never
            for key in sorted((k for x, k in rest if x == line and k not in past), key=lambda k: place_of.get(k, 0)):
                q = min(never, rest[(line, key)])
                if q <= EPS:
                    break
                _write(b, f, line, key, "cancelled", q, "end", f"ended:{t['status']}:{key}:unfilled:{last}", at=at,
                       why=WORDS["reading"]["part_filled"].format(filled=_q(filled), placed=_units(placed)),
                       evidence={"portfolio": t["status"], "reading": True})
                never -= q
                rest[(line, key)] -= q
                n += 1
    for (line, place), q in rest.items():
        if q <= EPS:
            continue
        when = at
        if place in past:
            old = now - (limit[place] + DELIVERY_DAYS) * DAY
            q = min(q, sum(units for since, units in there.get((f["id"], line, place)) or [] if since < old))
            if q <= EPS:
                continue
            to, why, when = "sold", WORDS["why"]["ended_on_way"], now
        elif dropped:
            to, why = "cancelled", WORDS["why"][t["status"]]
        else:
            got = _reading(t, line, pos, sales.get(line) or {}, place in before, line in reported)
            if got is None:
                continue
            to, why = got[0], WORDS["reading"][got[1]]
            to = onward if to == "sold" and onward else to
        end = max(end, when)
        _write(b, f, line, place, to, q, "advance" if to == onward else "end",
               f"ended:{t['status']}:{place}:{last}", at=when, why=why,
               evidence={"portfolio": t["status"], **({} if dropped else {"reading": True})})
        n += 1
    _settle_flow(f, "closed", end)
    return n


def _follow(b: dict, t: dict, now: float) -> dict[str, int]:
    """One portfolio brought up to date: {made, moved, sold, ended}."""
    from . import portfolio
    out = {"made": 0, "moved": 0, "sold": 0, "ended": 0}
    with bizproc._lock:
        v = bizproc.current(b["id"])
        if not v:
            return out
        f = db.q1("SELECT * FROM bizproc_flows WHERE trade_id=?", (t["id"],))
        live = t["status"] in portfolio.LIVE
        if live or t["status"] in ("settled", "closed"):
            new = not f
            f, n = _open_flow(b, v, t, now, f)
            out["made"] = int(new and bool(f))
            out["moved"] += 0 if new else n
        if not f:
            return out
        if live:
            out["moved"] += _reopen(b, f)
        out["moved"] += _conform(b, f, v)
        if live:
            out["moved"] += _not_arrived(b, f, v)
        if live:
            _settle_flow(f)
        out["moved"] += _advance_listed(b, f, v)
        if t["status"] in portfolio.DONE:
            out["ended"] = _end(b, f, v, t, now)
        elif live:
            out["sold"] = _book_sales(b, f, v, t)
            _settle_flow(f)
    return out


def _told(b: dict, done: dict[str, int]) -> dict[str, int]:
    if any(done.values()):
        events.state(b["id"], bizproc.SIGNAL)
    return done


def on_committed(b: dict, tid: int) -> None:
    """A portfolio was placed (portfolio.on_committed): its units enter the process."""
    try:
        t = _trade(b, tid) if bizproc.current(b["id"]) else None
        if t:
            _told(b, _follow(b, t, time.time()))
    except Exception as e:
        _log(b, f"portfolio #{tid} was not taken in", e)


def on_moved(b: dict, tid: int, to: str) -> None:
    """A portfolio's status moved (portfolio._moved): one that ended takes its units out, one that is placed after all gets them back."""
    from . import portfolio
    try:
        if to in portfolio.DONE and not db.q1("SELECT 1 FROM bizproc_flows WHERE trade_id=?", (tid,)):
            return
        if to in portfolio.DONE or to in portfolio.LIVE:
            on_committed(b, tid)
    except Exception as e:
        _log(b, f"portfolio #{tid} ({to}) was not followed", e)


def sync(b: dict, now: float | None = None) -> dict[str, int]:
    from . import portfolio
    now = time.time() if now is None else now
    out = {"made": 0, "moved": 0, "sold": 0, "ended": 0, "failed": 0}
    try:
        bid = b["id"]
        if not bizproc.current(bid):
            return out
        L = portfolio.LIVE
        todo = db.q(f"SELECT t.id FROM trades t LEFT JOIN bizproc_flows f ON f.trade_id=t.id WHERE t.business_id=? AND "
                    f"(f.status='open' OR (f.status!='open' AND t.status IN ({_marks(L)})) OR (f.id IS NULL AND "
                    f"(t.status IN ({_marks(L)}) OR (t.status IN ('settled','closed') AND t.committed_at>=?)))) "
                    "ORDER BY t.id", (bid, *L, *L, _first_recorded(bid)))
    except Exception as e:
        _log(b, "the pass", e)
        return {**out, "failed": 1}
    for r in todo:
        try:
            t = _trade(b, r["id"])
            if t:
                for k, n in _follow(b, t, now).items():
                    out[k] += n
        except Exception as e:
            out["failed"] += 1
            _log(b, f"portfolio #{r['id']}", e)
    return _told(b, out)



def _late(bid: str, v: dict, now: float) -> list[dict]:
    """The units past their step's days.max: [{flow, step, line, qty, since}]."""
    limit = {s["key"]: s["days"]["max"] for s in unit_steps(v) if s["days"].get("max") is not None}
    if not limit:
        return []
    out = []
    for (f, line, place), xs in _waiting(bid).items():
        if place not in limit:
            continue
        due = now - max(limit[place] * DAY, 3600.0)
        old = [x for x in xs if x[0] < due]
        if old:
            out.append({"flow": f, "step": place, "line": line, "qty": round(sum(q for _, q in old), 9),
                        "since": old[0][0]})
    return out


def _seen(bid: str, key: str, days: float, now: float) -> bool:
    """The member closed this lateness a short while ago: they know."""
    r = db.q1("SELECT status, closed_at, closed_why FROM bizproc_issues WHERE business_id=? AND key=? ORDER BY id DESC "
              "LIMIT 1", (bid, key))
    return bool(r) and r["status"] == "closed" and r["closed_why"] != WORDS["over"] and \
        now - float(r["closed_at"] or 0) < min(max(days, SEEN_DAYS[0]), SEEN_DAYS[1]) * DAY


def _freed(b: dict, v: dict, now: float) -> list[dict]:
    """The units whose sale waited for them long enough: `_holds`' second answer, for every open position."""
    from . import execution
    if _sale_from(unit_steps(v)) is None:
        return []
    marks = _marks(execution.OPEN_POS)
    pos = db.q("SELECT id, key, trade_id, opened_at, settles_at, detail FROM positions WHERE business_id=? AND "
               f"status IN ({marks}) AND gone_at IS NULL", (b["id"], *execution.OPEN_POS))
    return _holds(b, pos, now)[1]


def overdue(b: dict, now: float | None = None) -> list[str]:
    """One issue per portfolio and step whose units are past the step's days.max (`overdue:<flow>:<step>`); it closes when they move on."""
    now = time.time() if now is None else now
    try:
        bid, W = b["id"], WORDS["late"]
        v = bizproc.current(bid)
        late: dict[tuple[int, str], list[dict]] = {}
        for x in _late(bid, v, now) if v else []:
            late.setdefault((x["flow"], x["step"]), []).append({**x, "why": "late"})
        freed = _freed(b, v, now) if v else []
        for x in freed:
            if x["why"] != "late":
                late.setdefault((x["flow"], x["step"]), []).append(x)
        released = {(x["flow"], x["step"]) for x in freed}
        flows, asked, rows = {}, set(), {}
        if late:
            ids = sorted({f for f, _ in late})
            flows = {r["id"]: r for r in db.q(
                f"SELECT f.id, f.trade_id, t.lines FROM bizproc_flows f JOIN trades t ON t.id=f.trade_id WHERE f.id IN "
                f"({_marks(ids)})", ids)}
            asked = {r["ref"] for r in db.q("SELECT ref FROM tasks WHERE business_id=? AND category='write_off' AND "
                                            "status='open'", (bid,))}
            rows = bizproc.step_rows(bid)
        keep = []
        for (fid, key), xs in late.items():
            f, step, row = flows.get(fid), bizproc.step_of(v, key), rows.get(key) or {}
            if not f or not step:
                continue
            if step["kind"] in ("list", "sell", *DISPOSAL) and f"portfolio:{f['trade_id']}" in asked:
                continue
            ref = f"overdue:{fid}:{key}"
            days = step["days"].get("max")
            days = HOLD_DAYS if days is None else days
            if _seen(bid, ref, days, now):
                continue
            keep.append(ref)
            titles = _titles(db.jload(f["lines"], []) or [])
            robot = bool(row.get("script") or row.get("partner_id"))
            body = []
            for why in ("late", "no_limit", "near_end"):
                some = [x for x in xs if x["why"] == why]
                if some:
                    body += [W[why].format(step=step["title"], days=_days(days)), "",
                             *(W["line"].format(units=_units(x["qty"]), title=titles.get(x["line"]) or x["line"],
                                                since=_date(x["since"])) for x in some[:20]),
                             *([W["more"].format(n=len(some) - 20)] if len(some) > 20 else []), ""]
            if (fid, key) in released:
                body += [W["released"].format(step=unit_steps(v)[_sale_from(unit_steps(v)) or 0]["title"]), ""]
            bizproc.open_issue(b, ref, W["title"].format(tid=f["trade_id"], step=step["title"],
                                                         units=_units(sum(x["qty"] for x in xs))),
                               "\n".join([*body, W["robot" if robot else "member"]]),
                               waits="robot" if robot else "member", step=key, flow_id=fid,
                               partner_id=row.get("partner_id"))
        for r in db.q("SELECT key FROM bizproc_issues WHERE business_id=? AND status='open' AND key LIKE 'overdue:%'",
                      (bid,)):
            if r["key"] not in keep:
                bizproc.close_issue(b, r["key"], WORDS["over"])
        return keep
    except Exception as e:
        _log(b, "the late units", e)
        return []


def _titles(lines: list) -> dict[str, str]:
    return {str(x.get("key")): bizproc._text(x.get("title"), 200) for x in reversed(lines) if isinstance(x, dict)}



def held(b: dict, positions: list[dict], now: float | None = None) -> dict[str, str]:
    """{position id: why} of the positions that may not be listed for sale yet (`_holds`)."""
    out = _holds(b, positions, time.time() if now is None else now)[0]
    for pid in _asked(b["id"], list(out)) if out else ():
        out.pop(pid, None)
    return out


def _reports(step: dict, steps: list[dict], row: dict | None) -> bool:
    """Something tells the app that units left this step: it worked once, and it is not given up, done by a person, paused or without a channel."""
    return bool(row and row["live_at"] and not row["verdict"] and row["mode"] not in ("", "member") and
                row["status"] != "paused" and
                (row["mode"] != "app" or bizproc.engine_fits(steps, step, row["engine"])))


def _ends_soon(b: dict, p: dict, started: float | None, now: float) -> bool:
    """The position is within END_SHARE of its time (H) of its end: from here on the sale waits for nothing."""
    from . import instrument, ledger
    h = bizproc._num((instrument.brief_of(b) or {}).get("h_days"))
    opened = ledger._ts(p.get("opened_at")) or started
    ends = [x for x in (ledger._ts(p.get("settles_at")), opened + h * DAY if opened and h else None) if x]
    if not ends:
        return False
    whole = h * DAY if h else max(0.0, min(ends) - opened) if opened else 0.0
    return now >= min(ends) - END_SHARE * whole


def _holds(b: dict, positions: list[dict], now: float) -> tuple[dict[str, str], list[dict]]:
    """({position id: why it may not be listed for sale yet}, [{flow, step, line, qty, since, why}] of the units whose sale no longer waits for them; why: late | no_limit | near_end)."""
    from . import datastream
    if b.get("process") == "" or not bizproc.enabled() or datastream.collecting_stopped(b):
        return {}, []
    tids = sorted({p["trade_id"] for p in positions if p.get("trade_id")})
    if not tids:
        return {}, []
    got = db.q(
        "SELECT * FROM (SELECT doc x, NULL flow, NULL trade_id, NULL started, '' line, NULL frm, NULL dst, NULL qty, "
        "NULL guess, NULL said FROM bizproc_versions WHERE business_id=? ORDER BY id DESC LIMIT 1) UNION ALL "
        "SELECT json_object('mode', mode, 'engine', engine, 'verdict', verdict, 'status', status, 'live_at', live_at), "
        "NULL, NULL, NULL, key, NULL, NULL, NULL, NULL, NULL FROM bizproc_steps WHERE business_id=? AND retired_at IS "
        "NULL UNION ALL SELECT NULL, f.id, f.trade_id, f.started_at, m.line, m.frm, m.dst, SUM(m.qty), "
        "MAX(m.kind='enter' AND json_extract(m.evidence, '$.guess') IS NOT NULL), MAX(m.by!='app') FROM bizproc_flows "
        "f JOIN bizproc_moves m ON m.flow_id=f.id WHERE f.business_id=? AND f.status='open' AND f.trade_id IN (SELECT "
        "value FROM json_each(?)) GROUP BY f.id, m.line, m.frm, m.dst", (b["id"], b["id"], b["id"], json.dumps(tids)))
    steps = unit_steps({"doc": next((db.jload(r["x"], {}) for r in got if r["x"] and not r["line"]), None)})
    first = _sale_from(steps)
    if first is None:
        return {}, []
    rows = {r["line"]: db.jload(r["x"], {}) for r in got if r["x"] and r["line"]}
    tells = {s["key"] for s in steps[:first] if _reports(s, steps, rows.get(s["key"]))}
    if any(s["required"] and s["key"] not in tells for s in steps[:first]):
        return {}, []
    there = {s["key"] for s in steps[first:]}
    lines: dict[int, dict[str, dict[str, float]]] = {}
    flow_of: dict[int, dict] = {}
    marks: dict[str, set] = {"guess": set(), "said": set()}
    for r in got:
        if r["trade_id"] is None:
            continue
        flow_of[r["trade_id"]] = r
        places = lines.setdefault(r["trade_id"], {}).setdefault(r["line"], {})
        places[r["dst"]] = places.get(r["dst"], 0.0) + r["qty"]
        if r["frm"]:
            places[r["frm"]] = places.get(r["frm"], 0.0) - r["qty"]
        for k, at in marks.items():
            if r[k]:
                at.add((r["trade_id"], r["line"]))
    guessed = marks["guess"] - marks["said"]
    wait: dict[str, tuple[dict, list[tuple[str, str, float]]]] = {}
    for p in positions:
        tid = p.get("trade_id")
        flow = lines.get(tid) or {}
        mine = _lines_of(p, flow) or ([] if p.get("key") else list(flow))
        units = [(line, k, q) for line in mine for k, q in flow[line].items() if q > EPS]
        inside = [x for x in units if x[1] not in bizproc.ENDS]
        if not inside or any(k in there or k == "sold" for _, k, _ in units) or \
                any((tid, line) in guessed or k not in tells for line, k, _ in inside):
            continue
        wait[p["id"]] = (p, inside)
    if not wait:
        return {}, []
    ids = sorted({flow_of[p["trade_id"]]["flow"] for p, _ in wait.values()})
    since = _there("flow_id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))
    limit = {s["key"]: s["days"].get("max") for s in steps}
    out: dict[str, str] = {}
    freed: dict[tuple, dict] = {}
    for pid, (p, inside) in wait.items():
        f = flow_of[p["trade_id"]]
        over = []
        for line, k, _ in inside:
            days = HOLD_DAYS if limit[k] is None else limit[k]
            old = [x for x in since.get((f["flow"], line, k)) or [] if x[0] < now - max(days * DAY, 3600.0)]
            if old:
                over.append((line, k, old, "no_limit" if limit[k] is None else "late"))
        if not over and _ends_soon(b, p, f["started"], now):
            over = [(line, k, since.get((f["flow"], line, k)) or [[now, q]], "near_end") for line, k, q in inside]
        for line, k, xs, why in over:
            freed[(f["flow"], line, k)] = {"flow": f["flow"], "step": k, "line": line, "since": xs[0][0], "why": why,
                                           "qty": round(sum(q for _, q in xs), 9)}
        if not over:
            out[pid] = WORDS["held"].format(units=_units(sum(q for _, _, q in inside)), step=steps[first]["title"])
    return out, list(freed.values())


def sellable(b: dict, position: dict) -> tuple[bool, str]:
    """(may the exit system sell this position now, why not)."""
    try:
        why = held(b, [position]).get(position.get("id"))
        return why is None, why or ""
    except Exception as e:
        _log(b, "may it be listed", e)
        return True, ""



def view(b: dict, now: float | None = None) -> dict:
    """The portfolios of the tab's JSON: {rows, more}."""
    from . import archive, orchestrator, portfolio
    now = time.time() if now is None else now
    bid, v = b["id"], bizproc.current(b["id"])
    R, L = portfolio.READY, portfolio.LIVE
    where = (f"t.business_id=? AND (t.status IN ({_marks((*R, *L))}) OR f.id IS NOT NULL OR (t.status IN ('expired',"
             "'cancelled') AND t.updated_at>?))")
    args = (bid, *R, *L, now - UNPLACED_DAYS * DAY)
    join = "FROM trades t LEFT JOIN bizproc_flows f ON f.trade_id=t.id"
    trades = db.q(f"SELECT t.*, f.id flow, f.status flow_status, f.ended_at flow_ended, f.meta flow_meta {join} WHERE "
                  f"{where} ORDER BY CASE WHEN t.status IN ({_marks(R)}) THEN 0 WHEN t.status IN ({_marks(L)}) OR "
                  "f.status='open' THEN 1 ELSE 2 END, COALESCE(f.ended_at, t.committed_at, t.updated_at) DESC, t.id "
                  "DESC LIMIT ?", (*args, *R, *L, ROWS_MAX))
    total = int((db.q1(f"SELECT COUNT(*) n {join} WHERE {where}", args) or {}).get("n") or 0)
    ids = [t["flow"] for t in trades if t["flow"]]
    pick = f"flow_id IN ({_marks(ids)})"
    bal = _balances(pick, ids) if ids else {}
    passed: dict[int, dict[str, float]] = {}
    for r in db.q(f"SELECT flow_id, frm, dst, SUM(qty) q FROM bizproc_moves WHERE {pick} AND kind!='adjust' GROUP BY "
                  "flow_id, frm, dst", ids) if ids else []:
        for k in (r["frm"], r["dst"]):
            passed.setdefault(r["flow_id"], {})[k] = 1.0
    owed = {r["flow_id"] for r in db.q(f"SELECT DISTINCT flow_id FROM bizproc_entries WHERE {pick} AND status IN "
                                       "('expected','billed','disputed')", ids)} if ids else set()
    late: dict[int, dict[str, float]] = {}
    for x in _late(bid, v, now) if v and ids else []:
        o = late.setdefault(x["flow"], {})
        o[x["step"]] = o.get(x["step"], 0.0) + x["qty"]
    ready = any(t["status"] in R for t in trades)
    holds = orchestrator.portfolio_holds(b) if ready else {}
    can = ready and not archive.archived(b)
    steps, waits = unit_steps(v), _sale_waits(b, [t["id"] for t in trades if t["flow"] and t["status"] in L], now)
    uncounted = WORDS["row"]["no_flow"] if v or not any(t["status"] in L for t in trades) else _no_process(b)
    rows = [_row(b, portfolio._parse(t), steps, bal.get(t["flow"]) or {}, passed.get(t["flow"]) or {},
                 late.get(t["flow"]) or {}, t["flow"] in owed, t["id"] in holds, can, t["id"] in waits, uncounted)
            for t in trades]
    return {"rows": rows, "more": max(0, total - len(rows))}


def _no_process(b: dict) -> str:
    """What a bought portfolio says while no process is written down: no pass counts its units (`sync`)."""
    from . import bizproc_robot, bizproc_view as tab
    W = WORDS["row"]
    a = tab._part(b, "the first view", lambda: None if bizproc_robot.assessing(b, {}) else tab._none(b)[1], None) or {}
    return W["no_process"] + (W["no_process_press"].format(button=a["label"]) if a.get("op") == "assess" else "")


def _sale_waits(b: dict, tids: list[int], now: float) -> set[int]:
    """The portfolios of which the process holds every open position back from the sale (`held`)."""
    from . import execution
    if not tids:
        return set()
    pos = db.q("SELECT id, key, trade_id, opened_at, settles_at, detail FROM positions WHERE business_id=? AND "
               f"status IN ({_marks(execution.OPEN_POS)}) AND gone_at IS NULL AND trade_id IN ({_marks(tids)})",
               (b["id"], *execution.OPEN_POS, *tids))
    no = held(b, pos, now) if pos else {}
    return {p["trade_id"] for p in pos} - {p["trade_id"] for p in pos if p["id"] not in no}


def _row(b: dict, t: dict, steps: list[dict], bal: dict, touched: dict, late: dict, owed: bool, asked: bool,
         can: bool, waits: bool, uncounted: str) -> dict:
    from . import autopay, portfolio, sizing, test_trades
    W = WORDS["row"]
    to_buy = t["status"] in portfolio.READY
    at: dict[str, float] = {}
    for places in bal.values():
        for k, q in places.items():
            at[k] = round(at.get(k, 0.0) + q, 9)
    here = {k: q for k, q in at.items() if k not in bizproc.ENDS}
    ends = {k: at[k] for k in bizproc.ENDS if k in at}
    lines = portfolio.placement_lines(t) if t.get("committed_at") else t["lines"]
    units = sum(at.values()) or sum(q for q in (sizing._loose(x.get("qty")) for x in lines) if q)
    stage = _stage(t, steps, here, touched, owed, asked)
    track = _track(t, steps, here, touched, late, stage, units)
    title_of = {s["key"]: s["title"] for s in steps}
    if stage in ("ready", "created", "expired"):
        words = W[stage]
    elif here:
        bits = [W["at"].format(units=_units(q), step=title_of.get(k, k)) for k, q in here.items()]
        if late:
            bits.append(W["late"].format(units=_units(sum(late.values()))))
        words = ", ".join(bits) + "."
        if t["status"] in portfolio.DONE:
            words += " " + W["on_way" if set(here) <= set(_after_sale(steps)) else "gone"]
        elif waits:
            words += " " + W["not_listed"].format(step=steps[_sale_from(steps) or 0]["title"])
    elif stage == "settling":
        words = W["settling"]
    elif t["status"] == "reverted" or t["status"] == "cancelled":
        words = W["discarded" if not t.get("committed_at") else t["status"]]
    elif ends:
        words = ", ".join(f"{_units(q) if i == 0 else _q(q)} {WORDS['ends'][k]}"
                          for i, (k, q) in enumerate(ends.items())) + "."
    else:
        words = uncounted
    titles = _titles(t["lines"])
    no_money = autopay.no_money(t)
    return {"trade_id": t["id"], "flow_id": t["flow"], "title": bizproc._text(t.get("title"), 200), "stage": stage,
            "units": round(units, 9), "capital": None if no_money else t.get("capital"),
            "at": t.get("committed_at") or t.get("created_at"), "href": f"#/b/{b['id']}/portfolios?p={t['id']}",
            "can_buy": bool(to_buy and can and not asked), "track": track, "ends": ends,
            "overdue": round(sum(late.values()), 9), "words": words, "test": test_trades.is_test(t),
            "no_money": no_money, "can": ["move"] if t["flow"] else [],
            "lines": [{"line": k, "title": titles.get(k) or k, "at": places}
                      for k, places in list(bal.items())[:LINES_MAX]]}


def _track(t: dict, steps: list[dict], here: dict, touched: dict, late: dict, stage: str, units: float) -> list[dict]:
    """The portfolio's way as cells {key, title, qty, state: done | now | overdue | ahead}: created, bought, the steps after the purchase, settled (the page puts the ends in before it)."""
    W = WORDS["track"]
    to_buy, unbought = stage in ("created", "ready"), not t["flow"] and stage != "bought"
    far = max((i for i, s in enumerate(steps) if s["key"] in touched or s["key"] in here), default=-1)
    out = [{"key": "created", "title": W["created"], "qty": round(units, 9) if to_buy else 0,
            "state": "now" if to_buy else "done"},
           {"key": "bought", "title": W["bought"], "qty": 0, "state": "ahead" if unbought else "done"}]
    for i, s in enumerate(steps):
        k = s["key"]
        if s["kind"] == "buy" and k not in here:
            continue
        state = "overdue" if late.get(k) else "now" if here.get(k) else \
            "done" if t["flow"] and (i < far or k in touched) else "ahead"
        out.append({"key": k, "title": s["title"], "qty": here.get(k, 0), "state": state})
    return [*out, {"key": "settled", "title": W["settled"], "qty": 0,
                   "state": "done" if stage == "settled" else "now" if stage == "settling" else "ahead"}]


def _stage(t: dict, steps: list[dict], here: dict, touched: dict, owed: bool, asked: bool) -> str:
    """One of STAGES: where the portfolio as a whole is."""
    from . import portfolio
    st = t["status"]
    if st in portfolio.READY:
        return "created" if asked else "ready"
    if st == "expired":
        return "expired"
    if here:
        if set(here) <= set(_after_sale(steps)):
            return "settling"
        if any(s["key"] in here for s in steps if s["kind"] in ("list", "sell", *DISPOSAL)):
            return "selling"
        return "running" if sum(1 for k in touched if k and k not in bizproc.ENDS) > 1 else "bought"
    if st in ("cancelled", "reverted"):
        return "discarded"
    if st in portfolio.LIVE:
        return "settling" if t["flow"] else "bought"
    return "settling" if owed else "settled"
