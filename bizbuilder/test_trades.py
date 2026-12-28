from __future__ import annotations

import math
import os
import re
import threading
import time
from typing import Any

from . import caller, db, events, workflow_schema

CATEGORY = "test_trade"
DAY = 86400.0
TEST_SHARE = 0.25
SECOND_AFTER_DAYS = 2
OPEN_MAX = 2
CAP_SHARE = 0.02
CAP_QUANTILE = 0.25
APPROVAL_DAYS = 14
REARM_WHEN = "x2"
REARM_FLOOR = 100
REARM_BACKSTOP_DAYS = 0
REF_PREFIX = "assumption:"
HISTORY_SHOWN = 4
TEXT_MAX = 300
MENU_COLS = ("key", "qty", "unit_cost")
IN_FLIGHT = ("asked", "approved", "proposed")
TRADE_LIVE = ("proposed", "cart_ready", "committed", "open", "cancel_requested")
REARMED = ("declined", "lapsed", "unplaced")
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()

WORDS = {
    "title": "“{name}”: a small test trade of an assumption only a trade can test?",
    "yes": "Yes — propose one test trade up to {cap}",
    "no": "Not now",
    "tests": ("What it tests: the assumption “{id}”{stands_for} {share} of the labelled deals rest on it "
              "({methods}); only a trade of the business can test it: {test}"),
    "tested_none": "No own trade has tested it yet.",
    "cap": "The most it can cost: {cap} — {how}.",
    "cap_budget": "{pct} of your portfolio budget of {budget}",
    "cap_cycle": "{pct} of the capital per cycle your description gives ({budget})",
    "cap_menu": ("of the current menu's {n} deals, the cheapest quarter cost at most this (unit cost × the largest "
                 "quantity)"),
    "cap_capped": "; never above your portfolio budget of {budget}",
    "expect": "What the history says of such a deal: {by}.",
    "expect_method": "{id} — {won} of its {n} labelled deals won{ret}",
    "expect_ret": "; return on cost{of}: {parts}",
    "expect_w10": "the worst tenth {r} or worse",
    "expect_w50": "half {r} or worse ({amount} at the cap of {cap})",
    "expect_b90": "the best tenth {r} or better",
    "expect_range": "the worst tenth to the best tenth between {lo} and {hi}",
    "expect_min": "the worst deal {r}",
    "expect_ret_of": " (of the {n} with a cost)",
    "expect_no_ret": "; no return on cost measured (no deal of it with a cost)",
    "expect_old_ret": "; its return on cost is not measured in this history profile yet",
    "expect_huge_ret": "; its return on cost is too large to word (a deal's cost near zero)",
    "expect_no_deal": "{id} — no labelled deal in the history",
    "expect_more": "; and {n} more method{s}: {won} of {their} {deals} labelled deals won{worst}{bad}{noret}{old}",
    "expect_more_worst": ", the worst tenth of {one} {r} or worse",
    "expect_more_bad": ", the worst deal of {one} {r}",
    "expect_more_noret": ", {k} of them with no return on cost measured",
    "expect_more_noret_one": ", with no return on cost measured",
    "expect_more_old": ", {k} of them with a return on cost not measured in this history profile yet",
    "expect_more_old_one": ", with a return on cost not measured in this history profile yet",
    "expect_more_none": "; and {n} more method{s} with no labelled deal in the history",
    "expect_none": "What the history says of such a deal: nothing measured yet (the outcome audit has no return "
                   "for {methods}).",
    "expect_unnamed": ("What the history says of such a deal: nothing measured — the assumption names no method of "
                       "your labels report."),
    "result": ("What happens with the result: the robot proposes ONE deal of the current menu, chosen to test the "
               "assumption — not to profit —, and you place it: no robot pays it, autopilot's consent never covers "
               "it, and the app never resizes it: it is placed as proposed. When it settles, its result is one of "
               "your own trades' outcomes in the history: the app compares it with what each labelling method says "
               "of that deal, and the checks that count your own trades see it."),
    "holds": ("Nothing waits for this answer: fits, menus and trades go on. “Not now” changes nothing — it is offered "
              "again only once the history grows: when the deals with an outcome double (and number at least "
              "{floor:,})."),
    "notify": "“{name}”: the app offers a small test trade of an assumption only a trade can test (question #{tid}).",
    "event_ask": "question #{tid}: a test trade of assumption “{id}” offered, up to {cap}",
    "second": ("A second question: your test trade question #{tid} (“{id}”, asked {date}) is still unanswered, so the "
               "app asks this one beside it, for another assumption. Answer either or both — one test trade at a "
               "time: a yes to one withdraws the other until its test trade is over, so never more than one cap of "
               "your money is in a test trade."),
    "event_second": ("question #{tid}: a second test trade offer — assumption “{id}”, up to {cap} — beside question "
                     "#{first}, unanswered since {date}"),
    "event_withdrawn": ("test trade of assumption “{id}”: question #{tid} withdrawn — the member said yes to the test "
                        "trade of “{other}” (question #{yes}); one test trade at a time: it is asked again once that "
                        "one is over"),
    "task_withdrawn": ("Withdrawn by the app: you said yes to the test trade of “{other}” (question #{yes}). One test "
                       "trade at a time — this question comes back once that test trade is over."),
    "event_yes": "test trade of assumption “{id}”: {who} said yes (question #{tid}) — the robot proposes one deal up "
                 "to {cap}",
    "event_no": "test trade of assumption “{id}”: not now ({how}) — offered again when the deals with an outcome "
                "change: {when}",
    "event_no_trigger": "test trade of assumption “{id}”: not now ({how}) — no re-arm trigger could be set: {why}",
    "event_agent": "the test trade question #{tid} is the member's — {who}'s answer is not acted on (asked again)",
    "event_lapsed": "test trade of assumption “{id}”: the yes of {date} lapsed — no trade was proposed in {days} days",
    "event_unplaced": "test trade of assumption “{id}”: portfolio #{trade} ended without being placed ({status})",
    "event_unplaced_cancelled": ("test trade of assumption “{id}”: portfolio #{trade} was placed, then cancelled with "
                                 "nothing bought"),
    "event_placed_late": ("test trade of assumption “{id}”: portfolio #{trade} was placed after all ({status}) — the "
                          "offer is under way again{rearm}"),
    "rearm_cancelled": ", its re-arm trigger removed",
    "event_proposed": ("test trade of assumption “{id}”: portfolio #{trade} proposed ({cost} with fees, of at most "
                       "{cap})"),
    "event_note_failed": ("the robot could not be told of the approved test trade: {why} — the app tries again at "
                          "its next pass"),
    "event_note_told": "test trade of assumption “{id}”: the robot is told of the yes now (note #{note})",
    "notify_untold": ("“{name}”: your yes to the test trade (question #{tid}) stands, but the robot could not be told "
                      "yet ({why}) — the app tries again at its next pass."),
    "how_answer": "the member's answer",
    "how_dismiss": "the question was dismissed",
    "how_done": "the question was marked done",
    "how_gone": "the question was put away",
    "event_unmatched": ("test trade question #{tid}: “{answer}” names neither option — nothing approved, nothing "
                        "declined: the question is open again"),
    "event_reopened": "test trade question #{tid} reopened by {who}: {what} — the question is asked again",
    "reopen_yes": "the yes is withdrawn (no test trade may be proposed under it)",
    "reopen_no": "the “Not now” is withdrawn (its re-arm trigger removed)",
    "answer_refused": ("Answer with one of the two options — “{yes}” or “{no}”: a test trade spends your money, so a "
                       "typed answer is never read as either."),
    "reopen_proposed": ("The test trade of this question is already proposed as portfolio #{trade}: discard or cancel "
                        "that portfolio on the Portfolios tab instead."),
    "reopen_over": "This test trade offer is over ({status}): a new one comes when the history changes.",
    "reopen_rearmed": "This offer came back since as a new question once the history changed — answer that one.",
    "reopen_busy": "Another test trade is under way on this business (offer #{id} is {status}): one at a time.",
    "reopen_withdrawn": ("This offer was withdrawn when you said yes to the test trade of “{other}” (question #{yes}): "
                         "it is asked again once that test trade is over."),
    "rearm_why": "the member said “Not now” to a test trade of assumption “{id}”: offered again once the history "
                 "changed this much",
    "note": ("The member said YES to one test trade (question #{tid}). It tests the assumption “{id}” of your labels "
             "report — {stands_for} — which {share} of the labelled deals rest on (methods: {methods}). What would "
             "test it, in your report's words: {test}\n"
             "Propose EXACTLY ONE deal of the current menu (data/current_menu.*), chosen to TEST this assumption — not "
             "to profit —, with a total cost of at most {cap} including fees (qty × (unit_cost + unit_fee)): `hcb "
             "trade propose --test --file trades/test.json` (one line, with its unit_cost above 0 and its unit_fee "
             "when the market charges one per ordered unit; no --fit: it is no P34 selection). The member places "
             "and pays it: never pay it, never commit it, never size it. When it settles, fold its result into the "
             "history as an own outcome (label_source ours), as any settled position — but never mark its rows "
             "`historically_chosen`: it was chosen to test an assumption, not by the business's policy (`hcb trade "
             "list` shows it with `test: true`). The yes lapses {until}."),
    "r_none": ("no test trade is approved: only the member's yes to the app's offer allows one — never propose a test "
               "trade on your own"),
    "r_proposed": "the approved test trade is already proposed: portfolio #{trade} — one test trade per yes",
    "r_lapsed": "the member's yes of {date} lapsed (no trade was proposed in {days} days): no test trade now",
    "r_fit": "fit: a test trade is no P34 selection — propose it without --fit",
    "r_one": "lines: a test trade is exactly one deal (one line) — this proposal has {n}",
    "r_cost": ("lines[0].unit_cost: a unit cost above 0 is required for a test trade — its cost is checked against the "
               "member's cap"),
    "r_qty": "lines[0].qty: a quantity above 0",
    "r_fee_bad": "lines[0].unit_fee: a number of 0 or more (the market's fee per ordered unit)",
    "r_fee": ("lines[0].unit_fee: required — the business's unit_fee parameter (“{param}”) is no number per ordered "
              "unit, and a test trade's cost with its fees is checked against the member's cap"),
    "r_cap": ("the test trade costs {cost} with its fees — over the member's cap of {cap}: choose a cheaper deal or a "
              "smaller quantity"),
    "cap_budget_now": "{budget} (their portfolio budget now — below the {cap} they said yes to)",
    "r_bool": "test: true (a test trade the member approved) or leave it out",
    "proposed_note": ("Test trade #{trade} proposed ({cost} with fees, of at most {cap}): the member places and pays "
                      "it — never pay it, never commit it. It is no menu's trade: this menu still needs its own "
                      "proposal or `hcb menu no-trade`."),
    "proposed_notify": "“{name}”: the test trade you said yes to is ready for you to place ({cost} with fees).",
    "title_trade": "Test trade: {id}",
}
WORDS_UI = {
    "head": "Test trades",
    "text": ("When the outcomes rest on an assumption only a trade can test, the app offers one small trade chosen "
             "to test it. It needs your yes every time and holds nothing. One test trade at a time: a second question "
             "comes only after one has waited two days unanswered, and a yes to either withdraws the other until its "
             "trade is over."),
    "open": "Question #{tid}: a test trade of “{id}”, up to {cap}",
    "asked": "asked {ago}",
    "approved": "“{id}”: {who} said yes {ago} — the robot proposes one deal up to {cap} (the yes lapses {until})",
    "approved_untold": ("“{id}”: {who} said yes {ago}, up to {cap} — the robot is not told yet ({why}): the app "
                        "tries again at its next pass (the yes lapses {until})"),
    "proposed": "“{id}”: proposed as portfolio #{trade} — {status}",
    "declined": "“{id}”: not now ({ago}) — offered again when {when}",
    "lapsed": "“{id}”: the yes of {date} lapsed: no trade was proposed — offered again when {when}",
    "unplaced": "“{id}”: portfolio #{trade} was not placed ({status}) — offered again when {when}",
    "unplaced_cancelled": ("“{id}”: portfolio #{trade} was placed, then cancelled with nothing bought — offered again "
                           "when {when}"),
    "rearmed": "“{id}”: offered again — the history changed",
    "never": "never again (its re-arm trigger was removed)",
    "void": "“{id}”: withdrawn",
    "void_other": "“{id}”: withdrawn when you said yes to “{other}” — asked again once that test trade is over",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS test_trade_offers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  assumption TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '{}',

  task_id INTEGER,
  status TEXT NOT NULL DEFAULT 'asked',
  answer TEXT NOT NULL DEFAULT '',
  answered_by TEXT NOT NULL DEFAULT '',
  answered_at REAL,
  how TEXT NOT NULL DEFAULT '',

  until REAL,
  trade_id INTEGER,
  trigger_id INTEGER,
  note_id INTEGER,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS test_trade_offers_business ON test_trade_offers(business_id, status);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("test_trade_offers",) if t not in workflow_schema.BUSINESS_TABLES))


def enabled() -> bool:
    return os.environ.get("HCB_TEST_TRADES", "on").strip().lower() != "off"


def _lock(bid: str) -> threading.RLock:
    with _locks_guard:
        lk = _locks.get(bid)
        if lk is None:
            lk = _locks[bid] = threading.RLock()
        return lk



def is_test(t: dict | None) -> bool:
    """A test trade (`meta.test` — `propose`): the member's to pay, never a menu's (t: a trades row, meta parsed or not)."""
    if not t:
        return False
    m = t.get("meta")
    if not isinstance(m, dict):
        m = db.jload(m, {}) or {}
    return m.get("test") is True


def not_test_sql(col: str = "meta") -> str:
    """A SQL condition on a trades row's meta column: not a test trade (the Execute exit check, a cycle's placed portfolio — orchestrator)."""
    return f"NOT COALESCE(CASE WHEN json_valid({col}) THEN json_extract({col}, '$.test') END, 0)"



def _row(r: dict | None) -> dict | None:
    return {**r, "detail": db.jload(r.get("detail"), {}) or {}} if r else None


def get(oid: Any) -> dict | None:
    try:
        return _row(db.q1("SELECT * FROM test_trade_offers WHERE id=?", (int(oid),)))
    except (TypeError, ValueError):
        return None


def rows(bid: str) -> list[dict]:
    """The business's offers, newest first."""
    return [_row(r) for r in db.q("SELECT * FROM test_trade_offers WHERE business_id=? ORDER BY id DESC", (bid,))]


def _set(oid: int, **kw: Any) -> None:
    if "detail" in kw and not isinstance(kw["detail"], str):
        kw["detail"] = db.jdump(kw["detail"])
    db.update("test_trade_offers", "id", oid, {**kw, "updated_at": time.time()})


def _date(ts: Any) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(float(ts))) if ts else "?"


def _meta(bid: str, row: dict, state: str, **extra: Any) -> None:
    """`meta.test_trade` — the business's current test trade as the spec names it: {state, assumption, cap, …}."""
    d = row.get("detail") or {}
    db.merge_meta(bid, test_trade={"id": row["id"], "state": state, "assumption": row["assumption"],
                                   "cap": d.get("cap"), "currency": d.get("currency") or "", **extra})



def _doc(bid: str) -> dict:
    from . import labels
    return ((labels.latest(bid) or {}).get("doc") or {})


def candidates(doc: dict | None) -> list[dict]:
    """The report's assumptions only a trade can test (`trade_only: true`) carrying at least TEST_SHARE of the labelled deals — the most first."""
    asm = (doc or {}).get("assumptions") if isinstance(doc, dict) else None
    out = []
    for a in asm if isinstance(asm, list) else []:
        if not isinstance(a, dict) or a.get("trade_only") is not True or not isinstance(a.get("id"), str):
            continue
        sh = a.get("share")
        if isinstance(sh, bool) or not isinstance(sh, (int, float)) or float(sh) < TEST_SHARE - 1e-12:
            continue
        out.append(a)
    return sorted(out, key=lambda a: (-float(a["share"]), a["id"]))


def methods_of(a: dict, doc: dict | None) -> list[str]:
    """The method ids an assumption rests on (its `methods`, or named in its id / stands_for — outcome_own)."""
    from . import labels, outcome_own
    ids = {m["id"] for m in labels._method_dicts(doc)}
    return sorted(outcome_own._assumption_methods(a, ids))


def tested(bid: str, doc: dict | None) -> dict[str, int]:
    """{assumption id: own trades compared with its methods} — the assumptions an own trade already bears on (outcome_own.assumptions over the stored comparison)."""
    from . import outcome_own
    return {x["id"]: int(x["n"]) for x in outcome_own.assumptions(doc, outcome_own.stored(bid))}


def _stage_why(b: dict) -> str | None:
    """Why no test trade can be offered at this point of the business (None: it can) — it operates, or is at First menu with a menu open."""
    from . import menus
    if b.get("status") == "archived" or not b.get("started"):
        return f"the business is {b.get('status') or 'not started'}"
    if menus.operating(b):
        return None
    if b.get("stage") == "assemble" and menus.current(b["id"]):
        return None
    return "the business neither operates nor has a menu open at First menu"


def _trigger(tid: Any) -> dict | None:
    from . import audit_watch
    return db.q1("SELECT * FROM audit_triggers WHERE id=?", (tid,)) if tid else None


def _rearmed(r: dict) -> bool:
    """A declined (lapsed, unplaced) offer re-armed: its trigger fired — the data changed since."""
    t = _trigger(r.get("trigger_id"))
    return bool(t) and t["status"] == "fired"


def due(b: dict, now: float | None = None, *, only: str | None = None) -> tuple[dict | None, str]:
    bid = b["id"]
    why = _stage_why(b)
    if why:
        return None, why
    doc = _doc(bid)
    cands = candidates(doc)
    offers = rows(bid)
    ms = {a["id"]: methods_of(a, doc) for a in cands}
    ids = _ids(doc)
    if only:
        prev = next((r for r in offers if r["assumption"] == only), None)
        cands = [a for a in cands if a["id"] == only or (prev is not None and _same(a, ms[a["id"]], prev, ids))]
    if not cands:
        return None, (f"no assumption “{only}” only a trade can test carries {round(TEST_SHARE * 100)}% of the "
                      "labelled deals" if only else
                      f"no assumption only a trade can test carries {round(TEST_SHARE * 100)}% of the labelled deals")
    busy = [r for r in offers if r["status"] in IN_FLIGHT and not _done_trade(r)]
    live = _live_test_trade(bid)
    waiting = None
    if busy or live:
        waiting = _waiting(busy, live, now or time.time())
        if waiting is None:
            if busy:
                return None, f"test trade offer #{busy[0]['id']} is {busy[0]['status']}"
            return None, f"test trade #{live['id']} is {live['status']}"
    done = tested(bid, doc)
    for a in cands:
        if done.get(a["id"]):
            continue
        if waiting is not None and _same(a, ms[a["id"]], waiting, ids):
            continue
        last = next((r for r in offers if _same(a, ms[a["id"]], r, ids)), None)
        if last is None or last["status"] == "void":
            return a, ""
        if last["status"] in REARMED and _rearmed(last):
            return a, ""
    if waiting is not None:
        return None, f"test trade offer #{waiting['id']} is {waiting['status']}"
    return None, "every such assumption was offered already (or own trades tested it)"


def _ids(doc: dict | None) -> set[str]:
    """Every assumption id of the labels report (`_same`: an offer whose assumption is still among them is that one)."""
    asm = (doc or {}).get("assumptions") if isinstance(doc, dict) else None
    return {a["id"] for a in (asm if isinstance(asm, list) else []) if isinstance(a, dict)
            and isinstance(a.get("id"), str)}


def _waiting(busy: list[dict], live: dict | None, now: float) -> dict | None:
    if live is not None or len(busy) != 1 or len(busy) + 1 > OPEN_MAX:
        return None
    w = busy[0]
    if w["status"] != "asked" or not w.get("task_id"):
        return None
    t = db.q1("SELECT status FROM tasks WHERE id=?", (w["task_id"],))
    if (t or {}).get("status") != "open":
        return None
    since = float(w.get("updated_at") or w.get("created_at") or now)
    return w if now - since >= SECOND_AFTER_DAYS * DAY else None


def _same(a: dict, ms: list[str], r: dict, ids: set[str] | None = None) -> bool:
    """Was offer `r` made for assumption `a`?"""
    if r.get("assumption") == a.get("id"):
        return True
    d = r.get("detail") or {}
    kept = ids is not None and r.get("assumption") in ids
    if ms and not kept and set(ms) & {m for m in d.get("methods") or [] if isinstance(m, str)}:
        return True
    for k in ("stands_for", "test"):
        w = _norm(_robot_words(a.get(k)))
        if w and w == _norm(d.get(k)):
            return True
    return False


def _live_test_trade(bid: str) -> dict | None:
    """A test trade of the business still at work (proposed, ready, placed, being cancelled) — whatever its offer's record says (a portfolio the member marked placed after it expired: COMMIT_FROM)."""
    marks = ",".join("?" for _ in TRADE_LIVE)
    return db.q1(f"SELECT id, status FROM trades WHERE business_id=? AND status IN ({marks}) "
                 f"AND NOT ({not_test_sql()}) ORDER BY id LIMIT 1", (bid, *TRADE_LIVE))


def trade_state(t: dict | None) -> str:
    if not t:
        return "unplaced"
    st = t.get("status")
    if st in ("settled", "closed"):
        return "over"
    if st in ("expired", "reverted"):
        return "unplaced"
    if st == "cancelled":
        if t.get("committed_at") and (t.get("realized_pnl") is not None or
                                      db.q1("SELECT 1 FROM positions WHERE trade_id=? LIMIT 1", (t["id"],))):
            return "over"
        return "unplaced"
    return "live"


def _trade(tid: Any) -> dict | None:
    return db.q1("SELECT id, status, committed_at, realized_pnl FROM trades WHERE id=?", (tid,)) if tid else None


def _done_trade(r: dict) -> bool:
    """A proposed offer whose test trade is no longer at work (settled, closed, cancelled, expired, reverted, gone — `trade_state`): the next may come (`sync` re-arms one that bought nothing)."""
    if r["status"] != "proposed" or not r.get("trade_id"):
        return False
    return trade_state(_trade(r["trade_id"])) != "live"



def _menu_values(b: dict) -> list[float] | None:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc

    from . import p34, profile_child
    from .analyst_child import _as_text, _floats
    folder = b.get("folder") or ""
    path = p34.table_path(folder, "current_menu") if folder else None
    if not path:
        return None
    best: dict[str, float] = {}
    gated = p34._measure_gate.acquire(timeout=p34.GATE_WAIT_S)
    try:
        for bt in profile_child._batches(path, MENU_COLS, need=MENU_COLS):
            v = _floats(bt["qty"]) * _floats(bt["unit_cost"])
            ok = np.isfinite(v) & (v > 0)
            if not ok.any():
                continue
            g = pa.table({"k": pc.filter(_as_text(bt["key"]), pa.array(ok)), "v": pa.array(v[ok])}) \
                .group_by("k").aggregate([("v", "max")])
            for k, x in zip(g["k"].to_pylist(), g["v_max"].to_pylist()):
                if x > best.get(k, 0.0):
                    best[k] = float(x)
    except Exception:
        return None
    finally:
        if gated:
            p34._measure_gate.release()
    return list(best.values()) or None


def money(v: Any, currency: str = "") -> str:
    from . import sizing
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if round(f, 2) == 0:
        f = 0.0
    c = (currency or "").strip()
    if _is_usd(c):
        return sizing.cents(f).replace("-", "−")
    return f"{f:,.2f} {c}".replace("-", "−")


def _currency(b: dict) -> str:
    return " ".join(str((b.get("params") or {}).get("currency") or "").split())[:12]


USD_NAMES = ("USD", "$", "US$")


def _is_usd(currency: str) -> bool:
    c = (currency or "").strip()
    return not c or c.upper() in USD_NAMES


def cycle_capital(text: str, currency: str = "") -> float | None:
    from . import sizing
    if _is_usd(currency):
        return sizing.suggest_budget(text)
    t = (text or "").strip()
    if not t:
        return None
    cur = re.escape(currency.strip())
    hits = [m for rx in (re.compile(rf"(?i)(?<![\w$]){cur}\s?(\d[\d,]*(?:\.\d+)?)\s*(k)?(?!\w)"),
                         re.compile(rf"(?i)(?<![\w.,$])(\d[\d,]*(?:\.\d+)?)\s*(k)?\s*{cur}(?![\w])"))
            for m in [rx.search(t)] if m]
    v = None
    if hits:
        m = min(hits, key=lambda h: h.start())
        v = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
    elif sizing._BARE_RE.match(t):
        v = float(t.replace(",", ""))
    return v if v is not None and 0 < v <= sizing.BUDGET_MAX else None


def cap(b: dict) -> tuple[float | None, str]:
    import numpy as np

    from . import sizing
    cur = _currency(b)
    pct = f"{round(CAP_SHARE * 100)}%"
    budget = sizing.budget_of(b)
    if budget is not None:
        return round(CAP_SHARE * budget, 2), WORDS["cap_budget"].format(pct=pct, budget=money(budget, cur))
    cyc = cycle_capital(str((b.get("params") or {}).get("budget_per_cycle") or ""), cur)
    if cyc is not None:
        return round(CAP_SHARE * cyc, 2), WORDS["cap_cycle"].format(pct=pct, budget=money(cyc, cur))
    vals = _menu_values(b)
    if not vals:
        return None, "no budget, no capital per cycle and no current menu with unit costs to set the cap from"
    c = float(np.quantile(np.array(vals), CAP_QUANTILE))
    if c <= 0:
        return None, "the current menu's deals cost nothing"
    return round(c, 2), WORDS["cap_menu"].format(n=f"{len(vals):,}")


EXPECT_SAID = 3


def expect(b: dict, methods: list[str], c: float) -> dict | None:
    from . import outcome_audit
    f = outcome_audit.facts(b) or {}
    have = {m.get("id"): m for m in f.get("methods") or [] if m.get("id")}
    if not any(i in have for i in methods):
        return None

    def num(v: Any) -> float | None:
        return None if v is None else float(v)
    by = []
    for i in dict.fromkeys(methods):
        m = have.get(i) or {}
        med = num(m.get("median_return"))
        w50 = num(m.get("worst_half"))
        by.append({"id": i, "deals": int(m.get("deals") or 0), "winners": int(m.get("winners") or 0),
                   "winners_share": m.get("winners_share"), "n": int(m.get("returns") or 0) if med is not None else 0,
                   "median": med, "w10": num(m.get("worst_tenth")), "w50": w50, "b90": num(m.get("best_tenth")),
                   "min": num(m.get("worst_return")), "amount": None if w50 is None else w50 * c})
    by.sort(key=lambda x: (0 if x["median"] is not None else 1 if x["deals"] else 2, -x["deals"], x["id"]))
    got = [x for x in by if x["median"] is not None and x["n"] > 0]
    w = sum(x["n"] for x in got)
    r = sum(x["median"] * x["n"] for x in got) / w if w > 0 else None
    return {"ret": r, "amount": None if r is None else r * c, "by": by}


HUGE_RETURN = 1e7


def _wordable(*vs: float | None) -> bool:
    """Every return given is finite and within HUGE_RETURN (None: not given)."""
    return all(v is None or (math.isfinite(v) and abs(v) <= HUGE_RETURN) for v in vs)


def _round_to(x: float, up: bool) -> float:
    v = round(100.0 * x, 9)
    k = 10 if abs(v) < 10 else 1
    return (math.ceil(v * k) if up else math.floor(v * k)) / k


def _pc(v: float) -> str:
    t = f"{abs(v):.1f}".rstrip("0").rstrip(".") if v != round(v) else f"{abs(round(v))}"
    return f"+{t}%" if v > 0 else f"−{t}%" if v < 0 else "0%"


def _toward(x: float, worse: bool) -> str:
    return _pc(_round_to(x, worse))


def _cents_up(v: float) -> float:
    return math.ceil(round(v * 100.0, 9)) / 100.0


def _expect_words(ex: dict, cap_words: str, cur: str, cap: float | None = None) -> str:
    from .outcome_audit import _exact, _pct
    by = ex.get("by") or []

    def one(x: dict) -> str:
        if not x["deals"]:
            return WORDS["expect_no_deal"].format(id=x["id"])
        if x["median"] is None:
            ret = WORDS["expect_no_ret"]
        elif x["w50"] is None:
            ret = WORDS["expect_old_ret"]
        elif not _wordable(x["w10"], x["w50"], x["b90"], x["min"]):
            ret = WORDS["expect_huge_ret"]
        else:
            h = _round_to(x["w50"], True)
            c = cap if cap is not None else (x["amount"] / x["w50"] if x["w50"] else None)
            amount = _cents_up(h / 100.0 * c) if c is not None else x["amount"]
            half = WORDS["expect_w50"].format(r=_pc(h), amount=money(amount, cur), cap=cap_words)
            lo = _round_to(x["w10"], True) if x["w10"] is not None else None
            hi = _round_to(x["b90"], False) if x["b90"] is not None else None
            if hi is not None and (lo is not None and hi < lo or h > hi):
                parts = [WORDS["expect_range"].format(lo=_pc(_round_to(x["w10"], False)),
                                                      hi=_pc(_round_to(x["b90"], True))), half]
            else:
                parts = ([WORDS["expect_w10"].format(r=_pc(lo))] if lo is not None else []) + [half] + \
                    ([WORDS["expect_b90"].format(r=_pc(hi))] if hi is not None else [])
            if x["min"] is not None and x["w10"] is not None and x["min"] < x["w10"] \
                    and _round_to(x["min"], False) < (lo if lo is not None else 0):
                parts.append(WORDS["expect_min"].format(r=_toward(x["min"], False)))
            ret = WORDS["expect_ret"].format(
                of=WORDS["expect_ret_of"].format(n=_exact(x["n"])) if 0 < x["n"] < x["deals"] else "",
                parts=", ".join(parts))
        return WORDS["expect_method"].format(id=x["id"], won=_pct(x["winners_share"]), n=_exact(x["deals"]), ret=ret)
    said = [one(x) for x in by[:EXPECT_SAID]]
    rest = by[EXPECT_SAID:]
    dealt = [x for x in rest if x["deals"]]
    none = [x for x in rest if not x["deals"]]
    more = ""
    if dealt:
        deals = sum(x["deals"] for x in dealt)
        won = sum(x["winners"] for x in dealt)
        single = len(dealt) == 1
        who = "it" if single else "one of them"
        ok = [x for x in dealt if x["median"] is not None and x["w50"] is not None
              and _wordable(x["w10"], x["w50"], x["b90"], x["min"])]
        w10s = [x["w10"] for x in ok if x.get("w10") is not None]
        mins = [x["min"] for x in ok if x.get("min") is not None]
        worst = WORDS["expect_more_worst"].format(one=who, r=_toward(min(w10s), True)) if w10s else ""
        bad = WORDS["expect_more_bad"].format(one=who, r=_toward(min(mins), False)) \
            if mins and (not w10s or (min(mins) < min(w10s)
                                      and _round_to(min(mins), False) < _round_to(min(w10s), True))) else ""
        k = sum(1 for x in dealt if x["median"] is None)
        noret = (WORDS["expect_more_noret_one"] if single else WORDS["expect_more_noret"].format(k=k)) if k else ""
        ko = sum(1 for x in dealt if x["median"] is not None and x not in ok)
        old = (WORDS["expect_more_old_one"] if single else WORDS["expect_more_old"].format(k=ko)) if ko else ""
        more += WORDS["expect_more"].format(n=len(dealt), s="" if single else "s", won=_pct(won / deals),
                                            their="its" if single else "their", deals=_exact(deals), worst=worst,
                                            bad=bad, noret=noret, old=old)
    if none:
        more += WORDS["expect_more_none"].format(n=len(none), s="s" if len(none) > 1 else "")
    return WORDS["expect"].format(by="; ".join(said) + more)


def _robot_words(v: Any) -> str:
    from . import label_issues
    return label_issues._safe(v, TEXT_MAX)


def _detail(b: dict, a: dict, doc: dict) -> dict | None:
    """What the question says of this assumption (its record), or None without a cap."""
    c, how = cap(b)
    if c is None or c <= 0:
        return None
    from . import sizing
    cur = _currency(b)
    budget = sizing.budget_of(b)
    if budget is not None and c > budget:
        c, how = round(budget, 2), how + WORDS["cap_capped"].format(budget=money(budget, cur))
    ms = methods_of(a, doc)
    ex = expect(b, ms, c)
    capw = money(c, cur)
    return {"stands_for": _robot_words(a.get("stands_for")), "test": _robot_words(a.get("test")),
            "share": float(a.get("share") or 0),
            "methods": ms, "cap": c, "cap_how": how, "currency": cur, "expect": ex,
            "options": [WORDS["yes"].format(cap=capw), WORDS["no"]]}


def _body(d: dict, aid: str) -> str:
    from .outcome_audit import _pct
    cur = d.get("currency") or ""
    ms = ", ".join(d["methods"]) or "no method named"
    capw = money(d["cap"], cur)
    from .task_views import end_stop
    sf = end_stop(d["stands_for"])
    parts = [WORDS["tests"].format(id=aid, stands_for=f" — {sf}" if sf else ".", share=_pct(d["share"]),
                                   methods=ms, test=end_stop(d["test"]) or "—."),
             WORDS["tested_none"],
             WORDS["cap"].format(cap=capw, how=d["cap_how"]),
             (_expect_words(d["expect"], capw, cur, d["cap"]) if (d.get("expect") or {}).get("by") else
              WORDS["expect_none"].format(methods=ms) if d["methods"] else WORDS["expect_unnamed"]),
             WORDS["result"], WORDS["holds"].format(floor=REARM_FLOOR)]
    return "\n\n".join(parts)


def _ref_id(ref: str | None) -> str | None:
    if isinstance(ref, str) and ref.startswith(REF_PREFIX):
        return ref[len(REF_PREFIX):] or None
    return None


def offer(b: dict, ref: str | None = None, now: float | None = None) -> int | None:
    now = now or time.time()
    bid = b["id"]
    only = _ref_id(ref)
    with _lock(bid):
        b = db.business(bid) or b
        if b.get("status") == "archived":
            return None
        sync(b, now)
        a, _why = due(b, now, only=only)
        if a is None:
            return None
    d = _detail(b, a, _doc(bid))
    if d is None:
        return None
    with _lock(bid):
        b = db.business(bid) or b
        again, _why = due(b, now, only=only)
        if b.get("status") == "archived" or again is None or again["id"] != a["id"]:
            return None
        beside = next((r for r in rows(bid) if r["status"] == "asked"), None)
        body, since = _body(d, a["id"]), ""
        if beside is not None:
            d = {**d, "beside": beside["id"]}
            since = _date(beside.get("updated_at") or beside.get("created_at"))
            body = "\n\n".join([WORDS["second"].format(tid=beside.get("task_id"), id=beside["assumption"],
                                                       date=since), body])
        oid = db.insert("test_trade_offers", {"business_id": bid, "assumption": a["id"], "detail": db.jdump(d),
                                              "status": "asked", "created_at": now, "updated_at": now})
        title = WORDS["title"].format(name=b.get("name") or bid)
        tid = db.insert("tasks", {"business_id": bid, "list": "question", "title": title, "body": body,
                                  "options": db.jdump(d["options"]), "links": db.jdump([]), "owner": "user",
                                  "status": "open", "created_by": "supervisor", "category": CATEGORY,
                                  "ref": f"{CATEGORY}:{oid}", "holds": "nothing", "created_at": now,
                                  "updated_at": now})
        _set(oid, task_id=tid)
    capw = money(d["cap"], d["currency"])
    try:
        db.notify(bid, "info", WORDS["notify"].format(name=b.get("name") or bid, tid=tid), task_id=tid)
    except Exception as e:
        events.emit("error", f"could not notify the member of the test trade offer: {e}", business_id=bid)
    events.emit("supervisor", WORDS["event_second"].format(tid=tid, id=a["id"], cap=capw, first=beside.get("task_id"),
                                                           date=since) if beside is not None else
                WORDS["event_ask"].format(tid=tid, id=a["id"], cap=capw), business_id=bid)
    events.state(bid, "tasks")
    events.state(bid, "data")
    return tid


def offer_for_risk(b: dict) -> int | None:
    try:
        return offer(b)
    except Exception as e:
        events.emit("error", f"the test trade offer for a low-risk business failed: {type(e).__name__}: {e}"[:300],
                    business_id=(b or {}).get("id"))
        return None



def _known_labelled(b: dict) -> float | None:
    from . import audit_watch
    try:
        for _at, vals in reversed(audit_watch._points(b["id"])):
            v = vals.get("labelled_deals") if isinstance(vals, dict) else None
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    except Exception:
        pass
    counts = _doc(b["id"]).get("counts")
    if isinstance(counts, dict):
        n = sum(float(v) for k, v in counts.items() if k != "none" and isinstance(v, (int, float))
                and not isinstance(v, bool) and v > 0)
        return n or None
    return None


def _rearm(b: dict, r: dict, now: float) -> tuple[int | None, str]:
    import math

    from . import audit_watch
    why = WORDS["rearm_why"].format(id=r["assumption"])
    vals = audit_watch.measures(b)
    base = audit_watch.value_of(vals, "labelled_deals", None)
    if base and base > 0:
        when = REARM_WHEN
    else:
        known = _known_labelled(b)
        when = f">={int(math.ceil(max(REARM_FLOOR, 2 * known if known else 0)))}"
    try:
        t = audit_watch.add(b, "labelled_deals", None, when, "test_offer", why, audit_watch.APP,
                            backstop_days=REARM_BACKSTOP_DAYS, ref=f"{REF_PREFIX}{r['assumption']}", now=now)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"[:300]
    return int(t["id"]), str(t.get("line") or when)


def _decline(b: dict, r: dict, now: float, *, how: str, who: str = "", answer: str = "") -> None:
    """The offer declined (or lapsed / never placed / placed and cancelled with nothing bought: `how`): the re-arm trigger, meta.test_trade and the console."""
    bid = b["id"]
    status = {"lapsed": "lapsed", "unplaced": "unplaced", "cancelled": "unplaced"}.get(how, "declined")
    tid, line = _rearm(b, r, now)
    kw: dict = {"status": status, "how": how, "trigger_id": tid}
    if status == "declined":
        kw.update(answered_by=who, answered_at=now, answer=answer[:300])
    _set(r["id"], **kw)
    _meta(bid, {**r, "status": status}, status)
    hw = WORDS.get(f"how_{how}", how)
    events.emit("supervisor", (WORDS["event_no"].format(id=r["assumption"], how=hw, when=line) if tid else
                               WORDS["event_no_trigger"].format(id=r["assumption"], how=hw, why=line)),
                business_id=bid)
    events.state(bid, "data")


def sync(b: dict, now: float | None = None) -> None:
    now = now or time.time()
    bid = b["id"]
    try:
        for r in rows(bid):
            if r["status"] == "asked" and r.get("task_id"):
                t = db.q1("SELECT status FROM tasks WHERE id=?", (r["task_id"],))
                st = (t or {}).get("status") or "gone"
                if st not in ("open", "answered"):
                    _decline(b, r, now, how={"dismissed": "dismiss", "done": "done"}.get(st, "gone"))
            elif r["status"] == "approved" and r.get("until") and now > float(r["until"]):
                _decline(b, r, now, how="lapsed")
                events.emit("supervisor", WORDS["event_lapsed"].format(id=r["assumption"], date=_date(r.get(
                    "answered_at")), days=APPROVAL_DAYS), business_id=bid)
            elif r["status"] == "approved" and not r.get("note_id"):
                _retell(b, r)
            elif r["status"] == "proposed" and r.get("trade_id"):
                t = _trade(r["trade_id"])
                if trade_state(t) == "unplaced":
                    after = bool(t and t["status"] == "cancelled" and t.get("committed_at"))
                    _decline(b, r, now, how="cancelled" if after else "unplaced")
                    events.emit("supervisor", (WORDS["event_unplaced_cancelled"] if after else
                                               WORDS["event_unplaced"]).format(
                        id=r["assumption"], trade=r["trade_id"], status=(t or {}).get("status") or "gone"),
                        business_id=bid)
            elif r["status"] == "unplaced" and r.get("trade_id"):
                t = _trade(r["trade_id"])
                if trade_state(t) != "unplaced":
                    _placed_late(b, r, t, now)
    except Exception as e:
        events.emit("error", f"the test trade offers could not be brought up to date: {type(e).__name__}: {e}"[:600],
                    business_id=bid)


def _placed_late(b: dict, r: dict, t: dict, now: float) -> None:
    bid = b["id"]
    tr = _trigger(r.get("trigger_id"))
    gone = bool(tr and tr["status"] == "open")
    if gone:
        db.x("UPDATE audit_triggers SET status='cancelled', cancelled_at=?, cancelled_by=? WHERE id=? "
             "AND status='open'", (now, f"test trade #{t['id']} placed after all", tr["id"]))
    _set(r["id"], status="proposed", how="", **({"trigger_id": None} if gone else {}))
    _meta(bid, r, "proposed", trade_id=t["id"])
    events.emit("supervisor", WORDS["event_placed_late"].format(id=r["assumption"], trade=t["id"], status=t["status"],
                                                                rearm=WORDS["rearm_cancelled"] if gone else ""),
                business_id=bid)
    events.state(bid, "data")



def _norm(s: Any) -> str:
    return " ".join(str(s or "").split()).lower()


def answer_refusal(t: dict, answer: str) -> str | None:
    if (t or {}).get("category") != CATEGORY or t.get("created_by") != "supervisor":
        return None
    r = _row(db.q1("SELECT * FROM test_trade_offers WHERE task_id=? AND status='asked'", (t.get("id"),)))
    opts = ((r or {}).get("detail") or {}).get("options") or []
    if len(opts) < 2 or _norm(answer) in (_norm(o) for o in opts):
        return None
    return WORDS["answer_refused"].format(yes=opts[0], no=opts[1])


def _answer_hook(task: dict, answer: str) -> bool:
    if task.get("category") != CATEGORY or task.get("created_by") != "supervisor" or not task.get("business_id"):
        return False
    now = time.time()
    bid = task["business_id"]
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, updated_at=? WHERE id=?",
             (now, task.get("id")))
        events.emit("supervisor", WORDS["event_agent"].format(tid=task.get("id"), who=who), business_id=bid)
        events.state(bid, "tasks")
        return True
    with _lock(bid):
        r = _row(db.q1("SELECT * FROM test_trade_offers WHERE task_id=? AND status='asked'", (task.get("id"),)))
        b = db.business(bid)
        if not r or not b:
            return True
        opts = (r["detail"] or {}).get("options") or []
        if opts and _norm(answer) == _norm(opts[0]):
            _approve(b, r, who, task, now)
        elif opts[1:] and _norm(answer) == _norm(opts[1]):
            _decline(b, r, now, how="answer", who=who, answer=str(answer or ""))
        else:
            db.x("UPDATE tasks SET status='open', answer=NULL, answered_by=NULL, updated_at=? WHERE id=?",
                 (now, task.get("id")))
            events.emit("supervisor", WORDS["event_unmatched"].format(
                tid=task.get("id"), answer=" ".join(str(answer or "").split())[:120]), business_id=bid)
    events.state(bid, "tasks")
    return True


def _approve(b: dict, r: dict, who: str, task: dict, now: float) -> None:
    bid = b["id"]
    d = r["detail"] or {}
    until = now + APPROVAL_DAYS * DAY
    _withdraw_beside(b, r, task.get("id"), now)
    _set(r["id"], status="approved", answered_by=who, answered_at=now, answer=str(task.get("answer") or "")[:300],
         how="answer", until=until)
    _meta(bid, r, "approved", by=who, at=now, until=until)
    capw = money(d.get("cap"), d.get("currency") or "")
    nid, why = _tell(b, r, task.get("id"), until)
    if nid:
        _set(r["id"], note_id=nid)
    else:
        _set(r["id"], detail={**d, "note_failed": why})
        events.emit("error", WORDS["event_note_failed"].format(why=why), business_id=bid)
        try:
            db.notify(bid, "warn", WORDS["notify_untold"].format(name=b.get("name") or bid, tid=task.get("id"),
                                                                 why=why), task_id=task.get("id"))
        except Exception:
            pass
    events.emit("supervisor", WORDS["event_yes"].format(id=r["assumption"], who=who, tid=task.get("id"), cap=capw),
                business_id=bid)
    events.state(bid, "data")


def _withdraw_beside(b: dict, r: dict, tid: Any, now: float) -> None:
    bid = b["id"]
    for o in rows(bid):
        if o["id"] == r["id"] or o["status"] != "asked":
            continue
        t = db.q1("SELECT status, answer, answered_by FROM tasks WHERE id=?", (o["task_id"],)) \
            if o.get("task_id") else None
        opts = (o["detail"] or {}).get("options") or []
        who = (t or {}).get("answered_by") or caller.MEMBER
        if (t or {}).get("status") == "answered" and opts[1:] and _norm(t.get("answer")) == _norm(opts[1]) \
                and caller.is_member(who):
            _decline(b, o, now, how="answer", who=who, answer=str(t.get("answer") or ""))
            continue
        _set(o["id"], status="void", how="other_yes",
             detail={**(o["detail"] or {}), "withdrawn_for": r["id"], "withdrawn_task": tid,
                     "withdrawn_assumption": r["assumption"]})
        if o.get("task_id"):
            db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(NULLIF(answer, ''), ?), updated_at=? "
                 "WHERE id=? AND status IN ('open','answered')",
                 (WORDS["task_withdrawn"].format(other=r["assumption"], yes=tid), now, o["task_id"]))
        events.emit("supervisor", WORDS["event_withdrawn"].format(id=o["assumption"], tid=o.get("task_id"),
                                                                  other=r["assumption"], yes=tid), business_id=bid)
        events.state(bid, "tasks")


def _tell(b: dict, r: dict, tid: Any, until: Any) -> tuple[int | None, str]:
    from . import watch
    from .outcome_audit import _pct
    d = r.get("detail") or {}
    from .task_views import end_stop, no_stop
    text = WORDS["note"].format(tid=tid, id=r["assumption"], stands_for=no_stop(d.get("stands_for")) or "—",
                                share=_pct(d.get("share")), methods=", ".join(d.get("methods") or []) or "—",
                                test=end_stop(d.get("test")) or "—.", cap=money(d.get("cap"), d.get("currency") or ""),
                                until=f"on {_date(until)}")
    try:
        got = watch.add_note(b, {"text": text[:watch.NOTE_MAX]}, "the app")
        nid = ((got or {}).get("note") or {}).get("id")
        if nid:
            return int(nid), ""
        why: Any = "the note was not recorded"
    except Exception as e:
        det = getattr(e, "detail", None)
        if isinstance(det, dict) and det.get("note_id"):
            return int(det["note_id"]), ""
        why = det.get("errors") if isinstance(det, dict) else (det or f"{type(e).__name__}: {e}")
        why = "; ".join(map(str, why)) if isinstance(why, list) else why
    return None, _robot_words(why) or "the note was refused"


def _retell(b: dict, r: dict) -> None:
    """An approved offer whose robot's note could not be added (`_approve`): added now — or the newest why kept."""
    d = r.get("detail") or {}
    nid, why = _tell(b, r, r.get("task_id"), r.get("until"))
    if nid:
        _set(r["id"], note_id=nid, detail={k: v for k, v in d.items() if k != "note_failed"})
        events.emit("supervisor", WORDS["event_note_told"].format(id=r["assumption"], note=nid), business_id=b["id"])
        events.state(b["id"], "data")
    elif why != d.get("note_failed"):
        _set(r["id"], detail={**d, "note_failed": why})


def reopen_refusal(t: dict) -> str | None:
    if (t or {}).get("category") != CATEGORY or not t.get("business_id"):
        return None
    r = _row(db.q1("SELECT * FROM test_trade_offers WHERE task_id=? ORDER BY id DESC LIMIT 1", (t.get("id"),)))
    if not r or r["status"] in ("asked", "approved"):
        return None
    if r["status"] == "proposed":
        return WORDS["reopen_proposed"].format(trade=r.get("trade_id"))
    if r["status"] == "void" and r.get("how") == "other_yes":
        d = r["detail"] or {}
        return WORDS["reopen_withdrawn"].format(other=d.get("withdrawn_assumption") or "?",
                                                yes=d.get("withdrawn_task") or "?")
    if r["status"] != "declined":
        return WORDS["reopen_over"].format(status=r["status"])
    if _rearmed(r):
        return WORDS["reopen_rearmed"]
    other = next((x for x in rows(t["business_id"]) if x["id"] != r["id"] and x["status"] in IN_FLIGHT
                  and not _done_trade(x)), None)
    if other:
        return WORDS["reopen_busy"].format(id=other["id"], status=other["status"])
    return None


def _withdraw_note(b: dict, r: dict) -> None:
    """The robot's note of a withdrawn yes, withdrawn while it waits (read already: `hcb trade propose --test` is refused from now on — no approved offer)."""
    from . import watch
    if not r.get("note_id"):
        return
    try:
        watch.withdraw(b, int(r["note_id"]), "the app")
    except Exception:
        pass


def task_closed(t: dict, op: str, who: str = "") -> None:
    if (t or {}).get("category") != CATEGORY or not t.get("business_id"):
        return
    bid = t["business_id"]
    try:
        b = db.business(bid)
        if not b:
            return
        now = time.time()
        with _lock(bid):
            if op in ("dismiss", "done"):
                r = _row(db.q1("SELECT * FROM test_trade_offers WHERE task_id=? AND status='asked'", (t["id"],)))
                if r:
                    _decline(b, r, now, how=op, who=who)
            elif op == "reopen" and not reopen_refusal(t):
                r = _row(db.q1("SELECT * FROM test_trade_offers WHERE task_id=? AND status IN ('declined','approved') "
                               "ORDER BY id DESC LIMIT 1", (t["id"],)))
                if r:
                    tr = _trigger(r.get("trigger_id"))
                    if tr and tr["status"] == "open":
                        db.x("UPDATE audit_triggers SET status='cancelled', cancelled_at=?, cancelled_by=? WHERE id=? "
                             "AND status='open'", (now, f"question #{t['id']} reopened", tr["id"]))
                    if r["status"] == "approved":
                        _withdraw_note(b, r)
                    _set(r["id"], status="asked", how="", trigger_id=None, answered_by="", answered_at=None,
                         answer="", until=None, note_id=None,
                         detail={k: v for k, v in (r["detail"] or {}).items() if k != "note_failed"})
                    _meta(bid, r, "asked")
                    events.emit("supervisor", WORDS["event_reopened"].format(
                        tid=t["id"], who=who or caller.MEMBER,
                        what=WORDS["reopen_yes" if r["status"] == "approved" else "reopen_no"]), business_id=bid)
                    events.state(bid, "data")
    except Exception as e:
        events.emit("error", f"the test trade question #{t.get('id')} could not follow its {op}: "
                             f"{type(e).__name__}: {e}"[:600], business_id=bid)


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


NO_FEE_RE = re.compile(r"(?i)^\s*(?:none|nil|free|n/?a|-+|—|0+(?:\.0+)?\s*%?|no(?:\s+[\w'-]+){0,3}?\s+fees?"
                       r"(?:\s+(?:per|on)\s+(?:an?\s+)?(?:ordered\s+)?unit)?)\.?\s*$")


def unit_fee(b: dict, ln: dict) -> tuple[float | None, str | None]:
    from . import sizing
    if "unit_fee" in ln and ln.get("unit_fee") is not None:
        f = _num(ln.get("unit_fee"))
        return (f, None) if f is not None and f >= 0 else (None, WORDS["r_fee_bad"])
    param = (b.get("params") or {}).get("unit_fee")
    src, pf, _bad = sizing.fee_basis([], param)
    if src == "parameter" and pf is not None:
        return float(pf), None
    txt = " ".join(str(param or "").split())
    if not txt or NO_FEE_RE.match(txt):
        return 0.0, None
    return None, WORDS["r_fee"].format(param=txt[:80])


def cap_now(b: dict, d: dict) -> tuple[float, str]:
    from . import sizing
    cur = d.get("currency") or ""
    c = float(d.get("cap") or 0)
    budget = sizing.budget_of(b)
    if budget is not None and budget < c - 1e-9:
        return float(budget), WORDS["cap_budget_now"].format(budget=money(budget, cur), cap=money(c, cur))
    return c, money(c, cur)


def propose_errors(b: dict, body: dict, lines: Any, now: float | None = None) -> tuple[list[str], dict | None]:
    now = now or time.time()
    if body.get("test") is not True:
        return [WORDS["r_bool"]], None
    errs: list[str] = []
    r = _row(db.q1("SELECT * FROM test_trade_offers WHERE business_id=? AND status IN ('approved','proposed') "
                   "ORDER BY id DESC LIMIT 1", (b["id"],)))
    if r is None or (r["status"] == "proposed" and _done_trade(r)):
        lapsed = _row(db.q1("SELECT * FROM test_trade_offers WHERE business_id=? ORDER BY id DESC LIMIT 1",
                            (b["id"],)))
        if lapsed and lapsed["status"] == "lapsed":
            errs.append(WORDS["r_lapsed"].format(date=_date(lapsed.get("answered_at")), days=APPROVAL_DAYS))
        else:
            errs.append(WORDS["r_none"])
        r = None
    elif r["status"] == "proposed":
        errs.append(WORDS["r_proposed"].format(trade=r["trade_id"]))
        r = None
    elif r.get("until") and now > float(r["until"]):
        errs.append(WORDS["r_lapsed"].format(date=_date(r.get("answered_at")), days=APPROVAL_DAYS))
        r = None
    if body.get("fit") not in (None, ""):
        errs.append(WORDS["r_fit"])
    ls = [ln for ln in lines if isinstance(ln, dict)] if isinstance(lines, list) else []
    if not isinstance(lines, list) or len(lines) != 1 or len(ls) != 1:
        errs.append(WORDS["r_one"].format(n=len(lines) if isinstance(lines, list) else 0))
    else:
        q, uc = _num(ls[0].get("qty")), _num(ls[0].get("unit_cost"))
        fee, fee_err = unit_fee(b, ls[0])
        if q is None or q <= 0:
            errs.append(WORDS["r_qty"])
        elif uc is None or uc <= 0:
            errs.append(WORDS["r_cost"])
        elif fee_err:
            errs.append(fee_err)
        elif r is not None and fee is not None:
            d = r["detail"] or {}
            cost = q * (uc + fee)
            c, capw = cap_now(b, d)
            if cost > c + 1e-9:
                errs.append(WORDS["r_cap"].format(cost=money(cost, d.get("currency") or ""), cap=capw))
    return errs, r


def propose(ctx: dict, b: dict, body: dict, lines: Any, before: list[str] | None = None) -> dict:
    from . import menus, sizing
    from .agent_api import Bad, _emit
    bid = b["id"]
    now = time.time()
    with _lock(bid):
        b = db.business(bid) or b
        errs, r = propose_errors(b, body, lines, now)
        errs = [*(before or []), *errs]
        if errs:
            raise Bad(errs)
        d = r["detail"] or {}
        lines, _n = sizing.clean_line_urls(lines, {"cart_url": body.get("cart_url"),
                                                   "checkout_url": body.get("checkout_url")})
        ln = lines[0]
        capital = float(ln["qty"]) * float(ln["unit_cost"])
        cost = float(ln["qty"]) * (float(ln["unit_cost"]) + float(unit_fee(b, ln)[0] or 0.0))
        cur = menus.current(bid)
        meta = {"test": True, "test_offer": r["id"], "assumption": r["assumption"], "test_cap": d.get("cap"),
                "test_cost": round(cost, 6),
                **({"test_menu_id": cur["id"]} if cur else {}),
                **({"valid_until": body["valid_until"]} if body.get("valid_until") not in (None, "") else {})}
        tid = db.insert("trades", {"business_id": bid, "fit_id": None,
                                   "status": "cart_ready" if body.get("checkout_url") else "proposed",
                                   "title": body.get("title") or WORDS["title_trade"].format(id=r["assumption"]),
                                   "lines": db.jdump(lines), "capital": capital,
                                   "expected_profit": float(ln.get("expected_profit") or 0),
                                   "cart_url": body.get("cart_url"), "checkout_url": body.get("checkout_url"),
                                   "note": body.get("note") or "", "created_at": now, "updated_at": now,
                                   "meta": db.jdump(meta)})
        _set(r["id"], status="proposed", trade_id=tid)
        _meta(bid, r, "proposed", trade_id=tid, by=r.get("answered_by"), at=r.get("answered_at"))
    capw, costw = cap_now(b, d)[1], money(cost, d.get("currency") or "")
    _emit(ctx, "tool", WORDS["event_proposed"].format(id=r["assumption"], trade=tid, cost=costw, cap=capw))
    out: dict[str, Any] = {"ok": True, "id": tid, "stored": "applied", "test": True,
                           "note": WORDS["proposed_note"].format(trade=tid, cost=costw, cap=capw)}
    try:
        sizing.on_proposed(b, tid, run_id=ctx.get("run_id"))
    except Exception as e:
        _emit(ctx, "error", f"test trade #{tid}: its size was not checked: {e}")
    db.notify(bid, "success", WORDS["proposed_notify"].format(name=b.get("name") or bid, cost=costw))
    events.state(bid, "trades")
    events.state(bid, "portfolios")
    events.state(bid, "data")
    return out



def _pass(b: dict) -> None:
    try:
        offer(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"the test trade could not be offered: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))


def after_pass(b: dict) -> bool:
    """outcome_audit.after_pass: a test trade offered when one is due — off the profile's thread (`test-trade-<bid>`: the cap may read the current menu)."""
    if not enabled() or not b or not b.get("id"):
        return False
    threading.Thread(target=_pass, args=(b,), daemon=True, name=f"test-trade-{b['id']}").start()
    return True


def asked(bid: str) -> bool:
    return bool(db.q1("SELECT 1 FROM test_trade_offers WHERE business_id=? AND status='asked' LIMIT 1", (bid,)))


def card(b: dict, now: float | None = None) -> dict | None:
    from . import labels, portfolio
    now = now or time.time()
    bid = b["id"]
    rs = rows(bid)
    if not rs:
        return None
    op = None
    more = []
    lines = []
    for r in rs[:HISTORY_SHOWN]:
        d = r["detail"] or {}
        capw = money(d.get("cap"), d.get("currency") or "")
        st, aid = r["status"], r["assumption"]
        if st == "asked":
            if r.get("task_id"):
                o = {"task_id": r["task_id"], "link": f"#/b/{bid}/tasks?q={r['task_id']}",
                     "label": WORDS_UI["open"].format(tid=r["task_id"], id=aid, cap=capw),
                     "asked": WORDS_UI["asked"].format(ago=labels._ago(r["created_at"], now))}
                if op is None:
                    op = o
                else:
                    more.append(o)
            continue
        if st == "approved":
            untold = not r.get("note_id") and d.get("note_failed")
            line = WORDS_UI["approved_untold" if untold else "approved"].format(
                id=aid, who=r.get("answered_by") or caller.MEMBER, ago=labels._ago(r.get("answered_at"), now),
                cap=capw, until=f"on {_date(r.get('until'))}", why=d.get("note_failed") or "")
        elif st == "proposed":
            t = db.q1("SELECT * FROM trades WHERE id=?", (r.get("trade_id"),))
            line = WORDS_UI["proposed"].format(id=aid, trade=r.get("trade_id"),
                                               status=portfolio.STATUS_LABELS.get((t or {}).get("status"),
                                                                                  (t or {}).get("status") or "gone"))
        elif st in REARMED:
            tr = _trigger(r.get("trigger_id"))
            if tr and tr["status"] == "fired":
                line = WORDS_UI["rearmed"].format(id=aid)
            else:
                when = (_trigger_line(b, tr) if tr and tr["status"] == "open" else WORDS_UI["never"])
                if st == "declined":
                    line = WORDS_UI["declined"].format(id=aid, ago=labels._ago(r.get("answered_at") or r["updated_at"],
                                                                               now), when=when)
                elif st == "lapsed":
                    line = WORDS_UI["lapsed"].format(id=aid, date=_date(r.get("answered_at")), when=when)
                else:
                    t = db.q1("SELECT status FROM trades WHERE id=?", (r.get("trade_id"),))
                    line = WORDS_UI["unplaced_cancelled" if r.get("how") == "cancelled" else "unplaced"].format(
                        id=aid, trade=r.get("trade_id"), when=when, status=(t or {}).get("status") or "gone")
        elif r.get("how") == "other_yes":
            line = WORDS_UI["void_other"].format(id=aid, other=d.get("withdrawn_assumption") or "?")
        else:
            line = WORDS_UI["void"].format(id=aid)
        lines.append({"id": r["id"], "status": st, "line": line})
    return {"head": WORDS_UI["head"], "text": WORDS_UI["text"], "open": op, "more_open": more, "lines": lines}


REVIEW_WORDS = {
    "problem": "More than one test trade of this business is under way, or a question is open beside one",
    "item": "offer #{id} (“{aid}”) is {status}",
    "trade": " as portfolio #{trade}",
    "fix": ("none — one test trade at a time: the member places or discards it on the Portfolios tab, and a yes to "
            "one question withdraws the others; the app offers no other meanwhile"),
}


def review(b: dict, now: float | None = None) -> list[dict]:
    if not b or b.get("status") == "archived" or not b.get("started"):
        return []
    rs = rows(b["id"])
    money_rows = [r for r in rs if r["status"] == "approved" or (r["status"] == "proposed" and not _done_trade(r))]
    beside = [r for r in rs if r["status"] == "asked"] if money_rows else []
    if len(money_rows) < 2 and not beside:
        return []
    ev = "; ".join(REVIEW_WORDS["item"].format(id=r["id"], aid=r["assumption"], status=r["status"])
                   + (REVIEW_WORDS["trade"].format(trade=r["trade_id"]) if r.get("trade_id") else "")
                   for r in money_rows + beside)
    return [{"check": "test_trades_one_at_a_time", "problem": REVIEW_WORDS["problem"], "evidence": ev,
             "fix": REVIEW_WORDS["fix"], "applied": False}]


def _trigger_line(b: dict, tr: dict) -> str:
    from . import audit_watch
    try:
        return str(audit_watch._row_view(tr, audit_watch.measures(b), time.time()).get("line") or "")
    except Exception:
        return f"trigger #{tr['id']} fires"
