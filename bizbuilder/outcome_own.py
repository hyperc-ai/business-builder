from __future__ import annotations

import json
import math
import os
import threading
import time
from typing import Any

from . import db, events, workflow_schema

OWN_MAX = 500
OWN_MIN = 3
OWN_SIGN = 0.5
TICK_S = 600
RETRY_S = 6 * 3600
QTY_EPS = 1e-9
SETTLED = ("settled", "closed")
MENU_COLS = ("key", "T", "menu", "qty", "profit", "label_source", "label_method")
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_LOCK = threading.Lock()
_THREADS: dict[str, threading.Thread] = {}
_FAILED: dict[str, tuple[list, float]] = {}
_LAST = {"at": 0.0}

WORDS = {
    "line": "{settled} own deal{s} settled or closed · {compared} compared with a method's answer",
    "cut": " · the newest {n} read ({more} older not compared)",
    "skipped": " · not compared: {what}",
    "no_figure": "{n} on a portfolio of several lines with one result for them all (no line's own result)",
    "no_result": "{n} with no realised result recorded",
    "not_in_history": "{n} not in the history's tables",
    "ambiguous": "{n} whose menu in the history cannot be told (a key in several menus and no fit recorded for the "
                 "trade, or the menus its fit was sent no longer in the tables)",
    "no_method": "{n} that no method labels",
    "tables": "the history could not be read ({why})",
    "checks": "the cross-check table could not be read ({why})",
    "no_menus": "no data/menus table",
    "method": ("on {n} own trade{s}: winner or not agrees on {sign} ({agree} of {n}) · realised {realized} where it "
               "says {labelled} · median realised ÷ labelled {ratio}"),
    "method_scaled": " ({k} at another quantity, scaled to the one placed)",
    "assumption": ("Assumption {id} (only a trade can test it): tested by {n} own trade{s} — winner or not agrees on "
                   "{sign} ({methods})"),
    "how": ("Each settled or closed own portfolio's placed lines are deals of ours, with their realised result (a "
            "portfolio of one line: its own; a line of several: its positions'). Each is found in the history by "
            "menu id — the oldest menu holding the key newer than the newest menu the trade's fit was sent; without "
            "a fit, the menu its `ours` outcome is in, else the key's only menu — and compared with every method's "
            "answer for it: its labelled row, else the cross-check table's row, at the quantity placed (else its "
            "largest, scaled). A method its own trades contradict — winner or not agreeing on fewer than {sign} of "
            "at least {min} trades — is a serious finding. At most {max} deals, the newest."),
    "none": ("No trade the app placed has settled yet: nothing to compare the methods with (deals the history labels "
             "as own trades are the robot's labels, not the app's record)."),
    "contradicted": "contradicted",
    "not_contradicted": "—",
}
WORDS_UI = {
    "head": "Own trades against the methods",
    "fact": "Own trades (the app's comparison)",
    "m_own": "checked {line}",
    "assumptions": "Assumptions only a trade can test",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS outcome_audit_own (
  business_id TEXT PRIMARY KEY,
  at REAL NOT NULL,
  mark TEXT NOT NULL DEFAULT '[]',

  result TEXT NOT NULL DEFAULT '{}'

);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("outcome_audit_own",) if t not in workflow_schema.BUSINESS_TABLES))


def enabled() -> bool:
    return os.environ.get("HCB_OWN_TRADES", "on") != "off"


def _lock(bid: str) -> threading.Lock:
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(bid, threading.Lock())


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None



def mark(bid: str) -> list:
    from . import position_accounting
    trades = db.q("SELECT id, status, realized_pnl, COALESCE(settled_at, closed_at, 0) end_at FROM trades "
                  "WHERE business_id=? AND status IN ('settled','closed')", (bid,))
    canonical = position_accounting.snapshot()
    duplicates = position_accounting.duplicate_trade_ids(canonical)
    trades = [t for t in trades if t["id"] not in duplicates]
    reconciled = position_accounting.settled_results(trades, canonical)
    trade_values = [_num(reconciled[t["id"]] if t["id"] in reconciled else t.get("realized_pnl")) for t in trades]
    tids = {t["id"] for t in trades}
    values = [_num(p.get("realized_pnl")) for p in canonical
              if p["business_id"] == bid and p.get("trade_id") in tids]
    values = [v for v in values if v is not None]
    return [len(trades), max((float(t["end_at"] or 0) for t in trades), default=0.0),
            round(sum(v for v in trade_values if v is not None), 6), len(values),
            round(sum(values), 6)]


def _qty(lines: list[dict]) -> float | None:
    """A key's placed quantity over its lines (None when a line does not say)."""
    tot = 0.0
    for ln in lines:
        q = _num(ln.get("qty"))
        if q is None:
            return None
        tot += q
    return tot


def _line_positions(pos: list[dict], k: str) -> list[dict]:
    """A line's own positions among its portfolio's: those with its key, and an order's row without a key that lists this line ALONE in `detail.keys` (ledger.order_keys — a monitor reporting per order)."""
    from .ledger import order_keys
    return [p for p in pos if str(p.get("key") or "") == k or (not p.get("key") and order_keys(p) == {k})]


def deals(bid: str) -> tuple[list[dict], dict]:
    from . import portfolio, position_accounting
    from .history_menus import menu_text
    sent = "CASE WHEN json_valid(f.request) THEN json_extract(f.request, '$.sent.history_first') END"
    menu = "COALESCE(t.menu_id, CASE WHEN json_valid(t.meta) THEN json_extract(t.meta, '$.test_menu_id') END)"
    rows = db.q("SELECT t.id, t.status, t.lines, t.excluded, t.meta, t.realized_pnl, " + sent + " hf FROM trades t "
                f"LEFT JOIN menus m ON m.id={menu} LEFT JOIN fits f ON f.id=COALESCE(t.fit_id, m.fit_id) "
                "WHERE t.business_id=? AND t.status IN ('settled','closed') "
                "ORDER BY COALESCE(t.settled_at, t.closed_at, 0) DESC, t.id DESC", (bid,))
    canonical = position_accounting.snapshot()
    duplicates = position_accounting.duplicate_trade_ids(canonical)
    rows = [r for r in rows if r["id"] not in duplicates]
    tids = {r["id"] for r in rows}
    reconciled = position_accounting.settled_results(rows, canonical)
    position_rows: dict[int, list[dict]] = {}
    for p in canonical:
        if p["business_id"] == bid and p.get("trade_id") in tids:
            position_rows.setdefault(p["trade_id"], []).append(p)
    out: list[dict] = []
    counts = {"settled": 0, "trades": len(rows), "cut": 0, "no_figure": 0, "no_result": 0}
    for r in rows:
        t = portfolio._parse(r)
        by: dict[str, list[dict]] = {}
        for ln in portfolio.placement_lines(t):
            if ln.get("key") not in (None, ""):
                by.setdefault(str(ln["key"]), []).append(ln)
        counts["settled"] += len(by)
        if not by:
            continue
        room = OWN_MAX - len(out)
        if room <= 0:
            counts["cut"] += len(by)
            continue
        pos = position_rows.get(r["id"], [])
        one = len(by) == 1
        total = _num(reconciled[r["id"]] if r["id"] in reconciled else r.get("realized_pnl"))
        if total is None and r["id"] not in reconciled:
            total = portfolio._realized(pos)
        hf = r.get("hf")
        hf = menu_text(hf) if hf not in (None, "") else None
        for i, (k, lines) in enumerate(by.items()):
            if i >= room:
                counts["cut"] += 1
                continue
            got = total if one else portfolio._realized(_line_positions(pos, k))
            if got is None:
                counts["no_result" if one or total is None else "no_figure"] += 1
                continue
            out.append({"tid": int(r["id"]), "key": k, "qty": _qty(lines), "realized": float(got), "hf": hf})
    return out, counts



def _order(bt: dict, order: dict) -> None:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc

    from .analyst_child import _as_text, _floats
    if "menu" not in bt or "T" not in bt:
        return
    mt = _as_text(bt["menu"])
    tv = _floats(bt["T"])
    ok = np.isfinite(tv) & pc.fill_null(pc.not_equal(mt, ""), False).to_numpy(zero_copy_only=False)
    ok &= ~((tv == 0) & pc.fill_null(pc.equal(mt, "0"), False).to_numpy(zero_copy_only=False))
    if not ok.any():
        return
    g = pa.table({"m": pc.filter(mt, pa.array(ok)), "t": pa.array(tv[ok])}).group_by("m").aggregate([("t", "max")])
    for m, t in zip(g["m"].to_pylist(), g["t_max"].to_pylist()):
        if m not in order or t > order[m]:
            order[m] = float(t)


def _rows(path: Any, wanted: tuple, need: tuple, keys: list[str], order: dict | None = None) -> list[dict]:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc

    from . import profile_child
    from .analyst_child import _as_text, _floats
    want = pa.array(sorted(set(keys)), type=pa.string())
    out: list[dict] = []
    for bt in profile_child._batches(path, wanted, need=need):
        if order is not None:
            _order(bt, order)
        kt = _as_text(bt["key"])
        hit = pc.fill_null(pc.is_in(kt, value_set=want), False).to_numpy(zero_copy_only=False)
        idx = np.flatnonzero(hit)
        if not len(idx):
            continue
        ix = pa.array(idx)
        cols: dict[str, list] = {"key": pc.take(kt, ix).to_pylist()}
        for c in wanted:
            if c == "key" or c not in bt:
                continue
            a = pc.take(bt[c], ix)
            if c in ("T", "qty", "profit"):
                cols[c] = [None if not math.isfinite(v) else float(v) for v in _floats(a)]
            else:
                cols[c] = _as_text(a).to_pylist()
        n = len(idx)
        out += [{c: v[i] for c, v in cols.items()} for i in range(n)]
    return out


def _word(v: Any) -> str:
    from .profile_child import AUDIT_WORD_MAX
    return " ".join(str(v or "").split())[:AUDIT_WORD_MAX]


def _cls(v: Any) -> str:
    from .p34 import LABEL_CLASSES, UNSTATED
    w = str(v or "").strip().lower()
    return w if w in LABEL_CLASSES else UNSTATED


def _menu(r: dict) -> str:
    m = r.get("menu")
    if m not in (None, ""):
        return str(m)
    t = r.get("T")
    if t is None:
        return ""
    return str(int(t)) if float(t).is_integer() else str(t)


def read(b: dict, keys: list[str]) -> dict:
    from . import p34, profile, profile_child
    folder = b.get("folder") or ""
    out: dict = {"menus": {}, "order": {}, "checks": {}, "tables": None, "checks_why": None}
    mp = p34.table_path(folder, "menus") if folder else None
    if not mp:
        out["tables"] = WORDS["no_menus"]
        return out
    gated = p34._measure_gate.acquire(timeout=p34.GATE_WAIT_S)
    try:
        try:
            for r in _rows(mp, MENU_COLS, ("key",), keys, out["order"]):
                t, m = r.get("T"), r.get("menu")
                if t == 0 and str(m) == "0":
                    continue
                out["menus"].setdefault(r["key"], []).append(r)
        except Exception as e:
            out["tables"] = f"{type(e).__name__}: {e}"[:300]
        rel = profile.checks_rel(b["id"])
        if rel and not out["tables"]:
            p, why = profile_child.checks_table(folder, rel)
            if not p:
                out["checks_why"] = why
            else:
                try:
                    for r in _rows(p, profile_child.CHECK_COLS, profile_child.CHECK_NEED, keys):
                        out["checks"].setdefault(r["key"], []).append(r)
                except Exception as e:
                    out["checks_why"] = f"{type(e).__name__}: {e}"[:300]
    finally:
        if gated:
            p34._measure_gate.release()
    return out



def _rank(m: str, t: float) -> tuple:
    try:
        return (t, 0, float(m), "")
    except ValueError:
        return (t, 1, 0.0, m)


def locate(rows: list[dict], hf: str | None, order: dict | None = None) -> tuple[str | None, str]:
    menus: dict[str, float] = {}
    for r in rows:
        m = _menu(r)
        t = r.get("T")
        menus[m] = max(menus.get(m, -math.inf), t if t is not None else -math.inf)
    if order is None:
        order = dict(menus)
    menus = {m: order.get(m, t) for m, t in menus.items()}
    if hf is not None:
        if hf not in order:
            return None, "ambiguous"
        h = _rank(hf, order[hf])
        newer = [m for m in menus if _rank(m, menus[m]) > h]
        if not newer:
            return None, "not_in_history"
        return min(newer, key=lambda m: _rank(m, menus[m])), ""
    ours = {_menu(r) for r in rows if _num(r.get("profit")) is not None and _cls(r.get("label_source")) == "ours"}
    cand = ours or set(menus)
    if len(cand) == 1:
        return next(iter(cand)), ""
    return None, "ambiguous"


def _pick(rows: list[dict], qty: float | None) -> tuple[float, bool]:
    """(a method's profit for the deal at the quantity placed, scaled): its row at that quantity, else its largest quantity's scaled to it (per unit — False when a quantity is missing: its profit as it is)."""
    if qty is not None:
        for r in rows:
            q = _num(r.get("qty"))
            if q is not None and abs(q - qty) < QTY_EPS:
                return float(r["profit"]), False
    r = max(rows, key=lambda x: _num(x.get("qty")) or 0.0)
    q = _num(r.get("qty"))
    if qty is not None and q and q > 0 and qty > 0:
        return float(r["profit"]) * qty / q, True
    return float(r["profit"]), False


def answers(deal: dict, menu: str, rows: list[dict], checks: list[dict]) -> dict[str, tuple[float, bool, str]]:
    lab = [r for r in rows if _menu(r) == menu and _num(r.get("profit")) is not None]
    own = {_word(r.get("label_method")) or "ours" for r in lab if _cls(r.get("label_source")) == "ours"}
    by: dict[str, list[dict]] = {}
    for r in lab:
        c = _cls(r.get("label_source"))
        if c == "ours":
            continue
        by.setdefault(_word(r.get("label_method")) or c, []).append(r)
    out = {m: (*_pick(rs, deal["qty"]), "menus") for m, rs in by.items() if m not in own}
    cb: dict[str, list[dict]] = {}
    for r in checks:
        m = _word(r.get("label_method"))
        if not m or m in own or m in out or _num(r.get("profit")) is None:
            continue
        if r.get("menu") not in (None, "") and str(r["menu"]) != menu:
            continue
        cb.setdefault(m, []).append(r)
    out.update({m: (*_pick(rs, deal["qty"]), "checks") for m, rs in cb.items()})
    return out


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def compare(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    ds, counts = deals(bid)
    res = {"v": 1, "at": now, "settled": counts["settled"], "trades": counts["trades"], "read": len(ds) +
           counts["no_figure"] + counts["no_result"], "cut": counts["cut"], "compared": 0,
           "skipped": {"no_figure": counts["no_figure"], "no_result": counts["no_result"], "not_in_history": 0,
                       "ambiguous": 0, "no_method": 0},
           "tables": None, "checks": None, "methods": {}}
    if not ds:
        return res
    got = read(b, [d["key"] for d in ds])
    res["tables"], res["checks"] = got["tables"], got["checks_why"]
    if got["tables"]:
        return res
    acc: dict[str, dict] = {}
    for d in ds:
        rows = got["menus"].get(d["key"]) or []
        if not rows:
            res["skipped"]["not_in_history"] += 1
            continue
        menu, why = locate(rows, d["hf"], got["order"])
        if menu is None:
            res["skipped"][why] += 1
            continue
        ans = answers(d, menu, rows, got["checks"].get(d["key"]) or [])
        if not ans:
            res["skipped"]["no_method"] += 1
            continue
        res["compared"] += 1
        r = d["realized"]
        for m, (lab, scaled, src) in ans.items():
            x = acc.setdefault(m, {"n": 0, "agree": 0, "winners": 0, "predicted": 0, "both": 0, "ratios": [],
                                   "realized": 0.0, "labelled": 0.0, "scaled": 0, "from_checks": 0, "trades": []})
            x["n"] += 1
            x["agree"] += (r > 0) == (lab > 0)
            x["winners"] += r > 0
            x["predicted"] += lab > 0
            x["both"] += r > 0 and lab > 0
            if lab:
                x["ratios"].append(r / lab)
            x["realized"] += r
            x["labelled"] += lab
            x["scaled"] += scaled
            x["from_checks"] += src == "checks"
            if d["tid"] not in x["trades"] and len(x["trades"]) < 20:
                x["trades"].append(d["tid"])
    for m, x in sorted(acc.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        rs = x.pop("ratios")
        res["methods"][m] = {**x, "sign_agree": x["agree"] / x["n"], "median_ratio": _median(rs), "ratios": len(rs),
                             "realized": round(x["realized"], 6), "labelled": round(x["labelled"], 6)}
    return res


def contradicted(m: dict) -> bool:
    """Own trades contradict the method: OWN_MIN compared or more, winner or not agreeing on fewer than OWN_SIGN."""
    n = int((m or {}).get("n") or 0)
    return n >= OWN_MIN and float(m.get("sign_agree") or 0) < OWN_SIGN



def stored(bid: str) -> dict | None:
    """The newest comparison ({…compare's, at, mark}) — None before any."""
    r = db.q1("SELECT at, mark, result FROM outcome_audit_own WHERE business_id=?", (bid,))
    if not r:
        return None
    res = db.jload(r.get("result"), {}) or {}
    return {**res, "at": r["at"], "mark": db.jload(r.get("mark"), [])} if isinstance(res, dict) else None


def due(bid: str, old: dict | None = None) -> bool:
    old = old if old is not None else stored(bid)
    now = mark(bid)
    failed = _FAILED.get(bid)
    if failed and failed[0] == now and time.time() - failed[1] < RETRY_S:
        return False
    if old is None:
        return now[0] > 0
    return list(old.get("mark") or []) != now


def _essence(res: dict | None) -> str:
    if not res:
        return ""
    return json.dumps({k: v for k, v in res.items() if k not in ("at", "mark")}, sort_keys=True, default=str)


def refresh(b: dict, now: float | None = None, *, force: bool = False) -> bool:
    bid = b.get("id")
    if not bid:
        return False
    with _lock(bid):
        m = None
        try:
            old = stored(bid)
            if not force and not due(bid, old):
                return False
            m = mark(bid)
            res = compare(db.business(bid) or b, now)
            db.x("INSERT INTO outcome_audit_own(business_id, at, mark, result) VALUES(?,?,?,?) "
                 "ON CONFLICT(business_id) DO UPDATE SET at=excluded.at, mark=excluded.mark, result=excluded.result",
                 (bid, res["at"], db.jdump(m), db.jdump(res)))
            _FAILED.pop(bid, None)
            return _essence(res) != _essence(old)
        except Exception as e:
            if m is not None:
                _FAILED[bid] = (m, time.time())
            events.emit("error", f"the own trades could not be compared with the methods: {type(e).__name__}: {e}"
                        [:600], business_id=bid)
            return False


def _run(b: dict, force: bool) -> None:
    from . import outcome_audit
    try:
        if refresh(b, force=force):
            outcome_audit.after_own(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"the own trades' follow-up failed: {type(e).__name__}: {e}"[:600],
                    business_id=b.get("id"))


def _spawn(b: dict, *, force: bool, skip_live: bool = False) -> bool:
    bid = b["id"]
    live = _THREADS.get(bid)
    if skip_live and live and live.is_alive():
        return False
    t = threading.Thread(target=_run, args=(b, force), daemon=True, name=f"outcome-own-{bid}")
    _THREADS[bid] = t
    t.start()
    return True


def after_pass(b: dict) -> bool:
    """outcome_audit.after_pass (a stored profile: the tables changed): the comparison again, off the profile's thread (`outcome-own-<bid>`) — only when a portfolio ever settled."""
    if not enabled() or not b or not b.get("id"):
        return False
    if not mark(b["id"])[0] and stored(b["id"]) is None:
        return False
    return _spawn(b, force=True)


def tick(now: float | None = None) -> None:
    """ops.tick: at most every TICK_S — the businesses whose settled trades moved since their comparison (a position settled, a portfolio closed by hand), each in its own thread."""
    from . import ops
    if not enabled() or not ops.work_allowed():
        return
    now = now or time.time()
    if now - _LAST["at"] < TICK_S:
        return
    _LAST["at"] = now
    run_tick(now)


def run_tick(now: float | None = None) -> list[str]:
    """One tick (without its switch and throttle): the businesses whose comparison was started."""
    have = {r["business_id"] for r in db.q("SELECT DISTINCT business_id FROM trades WHERE status IN "
                                           "('settled','closed')")}
    have |= {r["business_id"] for r in db.q("SELECT business_id FROM outcome_audit_own")}
    out = []
    for bid in sorted(have):
        try:
            b = db.business(bid)
            if not b or b.get("status") == "archived" or not due(bid):
                continue
            if _spawn(b, force=False, skip_live=True):
                out.append(bid)
        except Exception as e:
            events.emit("error", f"the own trades' tick failed: {type(e).__name__}: {e}"[:600], business_id=bid)
    return out



def _money(v: Any, currency: Any = "") -> str:
    from .test_trades import _is_usd
    f = _num(v) or 0.0
    c = " ".join(str(currency or "").split())
    sign = "+" if f > 0 else "−" if f < 0 else ""
    return f"{sign}${abs(f):,.2f}" if _is_usd(c) else f"{sign}{abs(f):,.2f} {c}"


def _ratio(v: Any) -> str:
    f = _num(v)
    return "—" if f is None else f"{f:.2f}"


def method_line(m: dict | None, currency: str = "") -> str | None:
    """A method's comparison in words — None when no own trade was compared with it."""
    from .outcome_audit import _exact, _pct
    n = int((m or {}).get("n") or 0)
    if not n:
        return None
    line = WORDS["method"].format(n=_exact(n), s="" if n == 1 else "s", sign=_pct(m.get("sign_agree")),
                                  agree=_exact(m.get("agree") or 0),
                                  realized=_money(m.get("realized"), currency),
                                  labelled=_money(m.get("labelled"), currency), ratio=_ratio(m.get("median_ratio")))
    if int(m.get("scaled") or 0):
        line += WORDS["method_scaled"].format(k=_exact(m["scaled"]))
    return line


def summary(own: dict) -> str:
    """The comparison's line: settled, compared, and what was not compared and why."""
    from .outcome_audit import _exact
    n = int(own.get("settled") or 0)
    line = WORDS["line"].format(settled=_exact(n), s="" if n == 1 else "s", compared=_exact(own.get("compared") or 0))
    if int(own.get("cut") or 0):
        line += WORDS["cut"].format(n=_exact(OWN_MAX), more=_exact(own["cut"]))
    sk = own.get("skipped") or {}
    what = [WORDS[k].format(n=_exact(sk[k])) for k in ("no_figure", "no_result", "not_in_history", "ambiguous",
                                                       "no_method")
            if int(sk.get(k) or 0)]
    if own.get("tables"):
        what.append(WORDS["tables"].format(why=own["tables"]))
    if own.get("checks"):
        what.append(WORDS["checks"].format(why=own["checks"]))
    if what:
        line += WORDS["skipped"].format(what="; ".join(what))
    return line


def _assumption_methods(a: dict, ids: set[str]) -> set[str]:
    """The methods one assumption names (labels.assumed_methods, one assumption at a time)."""
    import re
    out = {v for v in (a.get("methods") if isinstance(a.get("methods"), list) else []) if isinstance(v, str)}
    text = f"{a.get('id') or ''} {a.get('stands_for') or ''}"
    return out | {i for i in ids if re.search(rf"(?<![\w.:-]){re.escape(i)}(?![\w.-])", text)}


def assumptions(doc: dict | None, own: dict | None) -> list[dict]:
    from . import labels
    from .outcome_audit import _exact, _pct
    ms = (own or {}).get("methods") or {}
    if not ms or not isinstance(doc, dict) or not isinstance(doc.get("assumptions"), list):
        return []
    ids = {m["id"] for m in labels._method_dicts(doc)} | set(ms)
    out = []
    for a in doc["assumptions"]:
        if not isinstance(a, dict) or a.get("trade_only") is not True or not isinstance(a.get("id"), str):
            continue
        hit = sorted(m for m in _assumption_methods(a, ids) if int((ms.get(m) or {}).get("n") or 0))
        if not hit:
            continue
        top = max(hit, key=lambda m: (int(ms[m]["n"]), m))
        n, agree = int(ms[top]["n"]), int(ms[top].get("agree") or 0)
        out.append({"id": a["id"], "stands_for": str(a.get("stands_for") or "")[:300], "methods": hit, "n": n,
                    "agree": agree, "sign_agree": agree / n,
                    "line": WORDS["assumption"].format(id=a["id"], n=_exact(n), s="" if n == 1 else "s",
                                                       sign=_pct(agree / n), methods=", ".join(hit))})
    return out


def facts_of(own: dict | None, doc: dict | None, currency: str = "") -> dict | None:
    if not own or not int(own.get("settled") or 0):
        return None
    return {**{k: own.get(k) for k in ("at", "settled", "trades", "read", "cut", "compared", "skipped", "tables",
                                       "checks")},
            "line": summary(own),
            "methods": {m: {**x, "line": method_line(x, currency)} for m, x in (own.get("methods") or {}).items()},
            "assumptions": assumptions(doc, own)}
