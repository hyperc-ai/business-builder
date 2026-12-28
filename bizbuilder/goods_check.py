"""The goods check: are the things a business treats as the same really the same?"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import pathlib
import sys
import threading
import time
from typing import Any

from . import db, events, workflow_schema

db.register_schema("""
CREATE TABLE IF NOT EXISTS goods_checks(
  business_id TEXT PRIMARY KEY, tables TEXT NOT NULL DEFAULT '', tables_at REAL, status TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '', sig TEXT NOT NULL DEFAULT '', check_id TEXT NOT NULL DEFAULT '', asked_at REAL,
  kept TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '', result_sig TEXT NOT NULL DEFAULT '', result_at REAL,
  explained TEXT NOT NULL DEFAULT '');
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("goods_checks",) if t not in workflow_schema.BUSINESS_TABLES))

LIVE = ("sampling", "waiting")
EVERY_S = 24 * 3600.0
OPEN_EVERY_S = 3600.0
RETRY_S = 3600.0
OFF_S = 6 * 3600.0
POLL_S = 5.0
ASK_S = 15 * 60.0
WAIT_S = 45 * 60.0
SAMPLE_WAIT_S = 3 * 3600.0
SAMPLE_TIMEOUT_S = 600.0
CHILD_MIN = 128 * 1024 * 1024
CHILD_PER_BYTE = 3
CHILD_MOST = 1024 * 1024 * 1024
CHILD_RUNS = 3
HOST_PAUSE_S = 60.0
COMMAND_WAIT_S = 600.0
GROUPS_SHOWN = 8
ROW_GROUPS = 3
PROMPT_SHOWN = 4
UNLIKE = 0.3
FEW_GAINS = 0.1
WHY_MIN, WHY_MAX = 20, 600
WORSE = 1.5

TABLES: dict[str, dict[str, str]] = {
    "sold": {"file": "* the table, a path in this folder (.parquet, .csv, .jsonl); rows alike in every column you name "
                     "are one sale",
             "where": "only these rows: {column: value or [values]}",
             "group": "* column: the price group the sale is counted in (as your pricing code names it)",
             "price": "* column: the price it really sold for",
             "paid": "column: what that same item had cost its seller, or its previous sale — the strongest evidence",
             "name": "column: its title",
             "item": "column: what is the same for two sales of one item (an id; without it: the title)",
             "at": "column: when it sold (where prices are fixed, this keeps two sales apart)"},
    "outcomes": {"file": "* the table your history's outcomes are booked from, a row an item",
                 "where": "only these rows: the items whose selling time is over (one still for sale has no outcome yet)",
                 "group": "* column: the price group its sale was looked up in",
                 "own": "* column: the item's own price: what it was offered at, before freight and fees",
                 "booked": "* column: the sale price its outcome was booked at (empty: it did not sell)",
                 "name": "column: its title", "item": "column: its id, when `sold` has the ids of its items too"},
    "lines": {"file": "* the table", "where": "only these rows",
              "key": "* column: the line's key, as in data/menus and data/current_menu",
              "group": "column: the price group its price and its outcome come from (used without `outcomes`)",
              "name": "column: its title (with it the check sees whether today offers the kinds of items your history has "
                      "outcomes for)"},
}
NEEDED = {k: tuple(f for f, what in v.items() if what.startswith("*")) for k, v in TABLES.items()}

WORDS = {
    "row": {"own": "Outcomes are the items' own sales", "today": "Today is priced by the rule of history",
            "mix": "Today offers the kinds of items history knows",
            "groups": "Price groups hold one kind of goods"},
    "own_row": ("“{item}” was offered at {own} and is booked as sold for {booked}; such an item brings about {expected}. "
                "The {gained} gains among {rows} outcomes are {gains}× what real sales of such items bring."),
    "today_row": ("Today's prices do not follow history's rule: the range that holds {inside}% of history's prices holds "
                  "{today_in}% of today's. “{title}” costs {cost} and is priced at {price}; history's rule says "
                  "{expected}."),
    "narrow_row": ("Today's prices do not follow history's rule: today they are {now_low}× to {now_high}× the cost, in "
                   "history {low}× to {high}×."),
    "always_row": ("The lines with an outcome are priced unlike the menus they come from: the range that holds {inside}% of "
                   "their prices holds {today_in}% of today's. “{title}” costs {cost} and is priced at {price}; by those "
                   "lines it would be {expected}."),
    "always_narrow_row": ("The lines with an outcome are priced unlike the menus they come from: today's prices are "
                          "{now_low}× to {now_high}× the cost, those with an outcome {low}× to {high}×."),
    "mix_row": ("Today offers other kinds of items than the history, and P34 cannot see it: it would expect {expected} per "
                "$1 spent, where the items' names say {named}. “{title}”: {one} by what P34 sees, {one_named} by its "
                "name."),
    "group_row": "“{group}”: half of its sales at {dear}, half at {cheap}.",
    "groups_row": "{n} of {tested} price groups hold different goods. {each}",
    "groups_row_more": " And {n} more.",
    "own": ("Gains are booked at other items' sales: “{item}” was itself offered at {own} and is booked as sold for "
            "{booked}; an item at that price brings about {expected}. The {gained} gains among the {rows} outcomes "
            "checked are {gains}× what real sales of items at these own prices bring (evidence {odds}, the limit is "
            "{limit})."),
    "own_do": ("Book an outcome from the item's own sale, or from sales of the same kind at its own price level (a part "
               "is not the machine, a lot of 10 is not one). Rebuild the outcomes, then `hcb p34 validate`."),
    "own_ok": "{gained} gains among {rows} outcomes checked against {pairs} items whose own price and next sale are known",
    "today": ("Today is not priced by the rule of the history P34 learns from{other}: at the same {facts}, the range "
              "that holds {inside}% of history's prices holds {today_in}% of today's. “{item}” costs {cost} and is "
              "priced at {price}, where history's rule says {expected}. (Knowing that a row is from today makes its "
              "{column} {today}× as predictable; for {menus} past menus tried the same way it was at most {worst}×.)"),
    "narrow": ("Today is not priced by the rule of the history P34 learns from{other}: most of today's prices are "
               "{now_low}× to {now_high}× the cost, most of history's {low}× to {high}×. A range this narrow is often a "
               "fallback or a fixed markup. (Knowing that a row is from today makes its {column} {today}× as "
               "predictable; for {menus} past menus tried the same way it was at most {worst}×.)"),
    "always": ("Only some kinds of lines get an outcome, and P34 learns from those alone: at the same {facts}, the range "
               "that holds {inside}% of their prices holds {today_in}% of today's. “{item}” costs {cost} and is priced at "
               "{price}, where the lines with an outcome say {expected}. Whole past menus stand out from those lines as "
               "well, so this is no new rule of today."),
    "always_narrow": ("Only some kinds of lines get an outcome, and P34 learns from those alone: most of today's prices are "
                      "{now_low}× to {now_high}× the cost, most of the prices with an outcome {low}× to {high}×. Whole past "
                      "menus stand out from those lines as well, so this is no new rule of today: the lines without an "
                      "outcome may be priced by a fallback or a fixed markup."),
    "always_do": ("Look at which lines have no outcome. One that did not sell has one too: what it brings when it is "
                  "written off or sold off. If the outcomes come from other lines or another source than the menus, price "
                  "both by one rule. Rebuild, then `hcb p34 validate`."),
    "other": ", or it holds other goods",
    "today_do": ("Price history and today by one rule, as of each menu's own day: the same source, the same statistic, "
                 "the same units, the same fallback. Rebuild both, then `hcb p34 validate`. If the rule is the same and "
                 "today simply offers other goods, bring such goods into history, or explain it."),
    "mix": ("Today offers another mix of items than the history P34 learns from, and nothing P34 is sent tells them apart: "
            "over today's {rows} lines checked it would expect {expected} per $1 spent, and with the items' names the same "
            "history says {named}. For {menus} past menus tried the same way the two were at most {worst} apart. "
            "“{title}”: {one} by what P34 sees, {one_named} by its name.{words}"),
    "mix_words": " Typical of such lines: {words}.",
    "mix_after": " Today's prices also follow another rule (finding `today`), which can cause this too: fix that first.",
    "mix_do": ("Give P34 the fact that tells these items apart as a number column in history and in the menu alike (is it a "
               "part, which brand, how many in the lot), or bring outcomes of such items into history, or offer the kinds "
               "history knows. Rebuild both, then `hcb p34 validate`."),
    "mix_ok": ("the items' names change the outcome expected for today by {today} per $1 spent; for {menus} past menus by up "
               "to {worst}"),
    "unlike": ("{share} of today's items have names unlike any item with an outcome: nothing in this history says what they "
               "bring"),
    "few_gains": ("only {gained} of the past outcomes are gains, so the items' names have little to explain: this check "
                  "would miss most differences"),
    "today_ok": "today differs from history no more than the past menus differ from each other ({menus} compared)",
    "group": ("Price group “{group}” holds different goods: the {sales} sales checked fall into two halves that really "
              "sell at {dear} and {cheap}, told apart by {by} (evidence {odds}, the limit is {limit}).{words}"),
    "group_words": " Dearer: {dear}. Cheaper: {cheap}.",
    "by": {"paid": "what was paid for the item", "name": "the item's name"},
    "group_do": ("Split the group by what tells its goods apart, or price every item from sales of its own kind — in "
                 "history and in the menu alike. Rebuild both, then `hcb p34 validate`."),
    "groups_ok": "{tested} groups checked by {facts}",
    "groups_more": "{n} more groups are mixed too: " + "{names}",
    "cannot_tell": ("{n} price group{s} sell{v} more than {spread}× apart and nothing known explains it ({names}): name "
                    "what was paid for each sold item (`paid`), or a title that says more."),
    "unreliable": ("the groups could not be judged: the test also passed with the facts mixed up ({rate} of groups; at "
                   "most 15% may)"),
    "explained": " Explained by the robot: {why}",
    "lapsed": " An earlier explanation no longer covers it: “{why}”.",
    "stale": " (checked {when}; the tables have changed since)",
    "of": "; the findings are those of {when}",
    "old": ", and the tables have changed since (`hcb goods check` looks again and waits for the answer)",
    "not_checked": "Not checked: ",
    "left_out": "{n} more price groups: P34 had no time for them",
    "as_of": " (Found on {when}: the newest check had no time to look again.)",
    "state": {"": "not checked yet: it starts by itself after `hcb p34 validate`",
              "sampling": "a check is running: taking the sample", "waiting": "a check is running: P34 has the sample",
              "done": "checked {when}", "failed": "the last check failed ({when}): {why}"},
    "off": "P34 does not offer this check yet",
    "no_key": "no P34 key with an account behind it: nothing is checked",
    "ask": ("Two parts need tables only you know. Name them once: `hcb goods tables '{{\"sold\": {{…}}, \"outcomes\": "
            "{{…}}}}'` — sold: the real sales your prices come from; outcomes: each past item's own price and the sale "
            "its outcome was booked at (or lines: which price group each line is in)."),
    "prompt": "The goods check of {when} ({old}`hcb goods`; warnings, they hold nothing) found: ",
    "prompt_old": "the tables have changed since; ",
    "prompt_more": " … and {n} more in `hcb goods`.",
    "prompt_do": "Fix the cause in this assembly, or `hcb goods explain ID --why \"…\"` when it is right for this business.",
    "cleared": "no tables are named any more: only today against history is checked",
    "stored": "named; they are checked now — `hcb goods` shows it in a few minutes",
    "stored_only": "named; {why}",
    "not_started": "no check could be started now: the findings are those of the last one",
}


def enabled() -> bool:
    return os.environ.get("HCB_GOODS", "on").strip().lower() not in ("off", "0", "false", "no")


def _bid(b: Any) -> str:
    return str(b.get("id") if isinstance(b, dict) else b or "")


def row(bid: str) -> dict:
    """The business's row, its JSON read ({} before the first)."""
    r = db.q1("SELECT * FROM goods_checks WHERE business_id=?", (bid,))
    if not r:
        return {}
    return {**r, **{k: db.jload(r.get(k), {}) or {} for k in ("tables", "result", "explained", "kept")}}


def _set(bid: str, **fields: Any) -> None:
    db.x("INSERT INTO goods_checks(business_id) SELECT id FROM businesses WHERE id=? "
         "ON CONFLICT(business_id) DO NOTHING", (bid,))
    vals = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in fields.items()}
    db.x(f"UPDATE goods_checks SET {', '.join(f'{k}=?' for k in vals)} WHERE business_id=?", (*vals.values(), bid))



def check_tables(folder: Any, doc: Any) -> dict:
    """The robot's declaration, read against the files: only known fields, every file in the folder, every column in its table."""
    from .goods_child import columns_of, declared_path
    if not isinstance(doc, dict):
        raise ValueError("a JSON object: {\"sold\": {…}, \"outcomes\": {…}, \"lines\": {…}}")
    unknown = sorted(set(doc) - set(TABLES))
    if unknown:
        raise ValueError(f"unknown table {unknown[0]!r}: it takes {', '.join(TABLES)}")
    out: dict[str, dict] = {}
    for name, spec in doc.items():
        if not spec:
            continue
        if not isinstance(spec, dict):
            raise ValueError(f"{name}: an object naming the file and its columns")
        spec = {k: v for k, v in spec.items() if v not in (None, "", {})}
        unknown = sorted(set(spec) - set(TABLES[name]))
        if unknown:
            raise ValueError(f"{name}: unknown field {unknown[0]!r} (it takes {', '.join(TABLES[name])})")
        lack = [k for k in NEEDED[name] if not spec.get(k)]
        if lack:
            raise ValueError(f"{name}: {', '.join(lack)} missing — " + "; ".join(
                f"{k}: {TABLES[name][k].lstrip('* ')}" for k in lack))
        where = spec.get("where") or {}
        if not isinstance(where, dict) or len(where) > 5:
            raise ValueError(f"{name}.where: {{column: value or [values]}}, at most 5 columns")
        if any(not isinstance(v, str) for k, v in spec.items() if k != "where"):
            raise ValueError(f"{name}: every field but `where` is a text (the name of a column)")
        path = declared_path(folder, spec)
        try:
            cols = columns_of(path)
        except Exception as e:
            raise ValueError(f"{name}: {spec['file']} cannot be read: {e}"[:300]) from None
        lack = [c for c in [*(v for k, v in spec.items() if k not in ("file", "where")), *where] if c not in cols]
        if lack:
            raise ValueError(f"{name}: {spec['file']} has no column {', '.join(lack)} (it has {', '.join(cols[:30])})")
        if name == "sold" and not (spec.get("paid") or spec.get("name")):
            raise ValueError("sold: name `paid` (what the same item had cost, or its previous sale) or `name` (its "
                             "title): without either nothing can tell the goods of a group apart")
        if name == "lines" and not (spec.get("group") or spec.get("name")):
            raise ValueError("lines: name `group` (the price group of the line), `name` (its title), or both")
        out[name] = spec
    return out


REFERENCE = "data/reference_groups.members.parquet"


def found_tables(folder: Any) -> dict:
    from .p34 import table_columns
    root = pathlib.Path(folder)

    def cols(p: pathlib.Path) -> set[str]:
        return {c for c, _ in table_columns(p)} if p.is_file() else set()
    try:
        f, have = REFERENCE, cols(root / REFERENCE)
        if {"key", "role", "price", "title"} <= have:
            item = {"item": "item"} if "item" in have else {}
            return {"sold": {"file": f, "where": {"role": "sale"}, "group": "key", "price": "price", "name": "title",
                             **item},
                    **({"outcomes": {"file": f, "where": {"role": "label", **({"settled": True} if "settled" in have else {})},
                                     "group": "key", "own": "price",
                                     "booked": "credited_price", "name": "title", **item}}
                       if "credited_price" in have else {}),
                    **({"lines": {"file": f, "where": {"role": ["menu", "label"]}, "key": "item", "group": "key",
                                  "name": "title"}} if item else {})}
        for p in sorted((root / "data" / "line_members").glob("*/sales.parquet"), key=lambda q: -q.stat().st_mtime):
            if {"key", "price", "title"} <= (have := cols(p)) and _groups_goods(root):
                return {"sold": {"file": p.relative_to(root).as_posix(), "group": "key", "price": "price",
                                 "name": "title", **({"item": "sale_id"} if "sale_id" in have else {})}}
    except Exception:
        pass
    return {}


def _groups_goods(root: pathlib.Path) -> bool:
    """Whether a line of the business's menu may hold different products: grouped by features or by embedding (the app's own config file for the grouping kit says so)."""
    from . import line_items
    cfg = json.loads((root / line_items.CONFIG_FILE).read_text())
    return str((cfg.get("grouping") or {}).get("method") or "") in ("features", "embedding")


def tables_of(b: dict, r: dict | None = None) -> dict:
    """What the robot named, else what the folder shows."""
    r = row(_bid(b)) if r is None else r
    return r.get("tables") or found_tables(b["folder"])


def signature(b: dict, tables: dict) -> str:
    from . import fit_window
    from .goods_child import declared_path
    from .p34 import file_sig, horizon_of, table_path
    cur = db.business(_bid(b))
    paths = [table_path(b["folder"], t) for t in ("menus", "current_menu", "catalog")]
    for spec in tables.values():
        try:
            paths.append(declared_path(b["folder"], spec))
        except ValueError:
            paths.append(None)
    text = json.dumps([1, tables, [file_sig(p) for p in paths], *([horizon_of(cur), fit_window.of(cur), _choice(cur)] if cur else [])],
                      sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:24]



class Off(Exception):
    pass


class Busy(Exception):

    def __init__(self, why: str, wait: float):
        super().__init__(why)
        self.wait = wait


_lock = threading.Lock()
_running: dict[str, threading.Thread] = {}
_again: set[str] = set()
_off = {"until": 0.0}


def available_key() -> str:
    from . import account
    return WORDS["no_key"] if not account.p34_key() or account.is_free_key() else ""


def available() -> str:
    return available_key() or (WORDS["off"] if time.time() < _off["until"] else "")


def due(r: dict, sig: str, now: float) -> bool:
    """Whether a check by itself is due (the module's docstring)."""
    asked = float(r.get("asked_at") or 0)
    if not asked or float(r.get("tables_at") or 0) > asked:
        return True
    if r.get("status") == "done" and r.get("result_sig") == sig:
        return bool((r.get("result") or {}).get("later")) and now - asked >= EVERY_S
    if r.get("status") == "failed":
        return now - asked >= RETRY_S
    return now - asked >= (OPEN_EVERY_S if any(not f["explained"] for f in findings(r)) else EVERY_S)


def start(b: dict, *, force: bool = False) -> bool:
    """Check the business's tables in the background when that is due (`force`: now; while a check of older tables runs, right after it)."""
    bid = _bid(b)
    try:
        if not force and not enabled():
            return False
        if available():
            return False
        with _lock:
            r = row(bid)
            tables = tables_of(b, r)
            sig = signature(b, tables)
            t = _running.get(bid)
            if t is not None and t.is_alive():
                if force and r.get("sig") != sig:
                    _again.add(bid)
                return True
            if not force and not due(r, sig, time.time()):
                return False
            _set(bid, status="sampling", why="", sig=sig, check_id="", kept="", asked_at=time.time())
            t = threading.Thread(target=_run, args=(bid, str(b["folder"]), tables, sig), daemon=True,
                                 name=f"goods-{bid}")
            _running[bid] = t
            t.start()
        return True
    except Exception as e:
        events.emit("error", f"the goods check could not start: {type(e).__name__}: {e}"[:400], business_id=bid)
        return False


def follow(bid: str) -> None:
    try:
        live = ("SELECT status, check_id, sig, asked_at, kept FROM goods_checks WHERE business_id=? AND status IN "
                "('sampling', 'waiting')")
        if not db.q1(live, (bid,)):
            return
        with _lock:
            t = _running.get(bid)
            r = None if t is not None and t.is_alive() else db.q1(live, (bid,))
            if not r:
                return
            sent = (db.jload(r["kept"], {}) or {}).get("sent_at") or r.get("asked_at") or 0
            if r["status"] == "sampling" or time.time() - float(sent) > WAIT_S:
                _set(bid, status="failed", why="the app restarted while it ran")
            else:
                t = threading.Thread(target=_guarded, args=(bid, lambda: _await(bid, r["check_id"], r["sig"])),
                                     daemon=True, name=f"goods-{bid}")
                _running[bid] = t
                t.start()
        if r["status"] == "sampling" and (b := db.business(bid)):
            start(b, force=True)
    except Exception:
        pass


def _run(bid: str, folder: str, tables: dict, sig: str) -> None:
    def go() -> None:
        got = _sample(bid, {"folder": folder, **tables, **_history_sent(bid)})
        kept = {"skipped": got.get("skipped") or {}, "titles": got.get("titles") or {}, "sent_at": time.time()}
        if not got.get("request"):
            _set(bid, status="done", result={"skipped": kept["skipped"]}, result_sig=sig, result_at=time.time())
            return
        ans = _ask(got["request"])
        _set(bid, status="waiting", check_id=str(ans.get("id") or ""), kept=kept)
        _await(bid, str(ans.get("id") or ""), sig, ans)
    _guarded(bid, go)


def _choice(b: dict) -> dict:
    from . import p34
    return {"label_policy": p34.policy_of(b), "label_blank": p34.blank_of(b), "label_risk": p34.risk_of(b)}


def _history_sent(bid: str) -> dict:
    """What of the history a fit is sent: its newest N menus (None: all), the horizon before which one counts, and the member's choice of outcomes."""
    from . import label_policy, p34
    b = db.business(bid)
    try:
        newest = label_policy.sent_menus(b)
    except Exception:
        newest = None
    return {"horizon": p34.horizon_of(b), "newest": newest, **_choice(b)}


def _guarded(bid: str, fn: Any) -> None:
    try:
        fn()
    except Off as e:
        _set(bid, status="failed", why=str(e) or WORDS["off"])
    except Exception as e:
        _set(bid, status="failed", why=f"{type(e).__name__}: {e}"[:300])
    finally:
        with _lock:
            _running.pop(bid, None)
            again = bid in _again
            _again.discard(bid)
        events.state(bid, "data")
        if again and (b := db.business(bid)):
            start(b, force=True)


def _ask(request: dict) -> dict:
    import httpx
    until = time.time() + ASK_S
    while True:
        try:
            return _call("POST", "/checks/goods", request)
        except (Busy, httpx.TransportError) as e:
            wait = max(getattr(e, "wait", 0.0), 15.0)
            if time.time() + wait > until:
                raise
            time.sleep(wait)


def _await(bid: str, check_id: str, sig: str, ans: dict | None = None) -> None:
    until = time.time() + WAIT_S
    while True:
        st = str((ans or {}).get("status") or "")
        if st == "done":
            break
        if st == "failed":
            raise RuntimeError(f"P34 could not score the sample: {ans.get('error') or 'no detail'}")
        if time.time() > until:
            raise RuntimeError(f"no answer from P34 within {WAIT_S / 60:.0f} minutes")
        time.sleep(POLL_S if ans is not None else 0)
        ans = _poll(check_id, ans)
    r = row(bid)
    before = {f["key"] for f in findings(r) if not f["explained"]}
    kept = r.get("kept") or {}
    result = {**(ans.get("result") or {}), "skipped": dict(kept.get("skipped") or {})}
    for part, titles in (("sides", "today"), ("mix", "mix"), ("own", "own")):
        said = (kept.get("titles") or {}).get(titles) or {}
        for e in (result.get(part) or {}).get("examples") or []:
            e["title"] = said.get(str(e.get("item")), "")
    _still(result, r.get("result") or {}, r.get("result_at"))
    _set(bid, status="done", result=result, result_sig=sig, result_at=time.time(), kept="")
    r = row(bid)
    now = findings(r)
    told = {k: v for k, v in r["explained"].items() if k in {f["key"] for f in now} or not _judged(result, k)}
    if told != r["explained"]:
        _set(bid, explained=told)
    new = [f for f in now if not f["explained"] and f["key"] not in before]
    if new:
        events.emit("tool", "the goods check found: " + " · ".join(f["text"] for f in new)[:1500], business_id=bid)


def _still(result: dict, old: dict, at: Any) -> None:
    for part in ("own", "sides", "mix"):
        new, had = result.get(part) or {}, old.get(part) or {}
        if (new.get("later") or new.get("error")) and had.get("flag"):
            result["skipped"][part] = new.get("why") or new["error"]
            result[part] = {**had, "as_of": had.get("as_of") or at}
    new, had = result.get("groups") or {}, old.get("groups") or {}
    left = None if new.get("later") or new.get("error") else set(new.get("left") or ())
    if (left is None or left) and had.get("reliable"):
        rows = [{**x, "as_of": x.get("as_of") or at} for x in had.get("groups") or []
                if x.get("verdict") == "mixed" and (left is None or x.get("group") in left)]
        if rows:
            why = new.get("why") or new.get("error")
            if why and not new.get("tested"):
                result["skipped"]["groups"] = why
                new = {k: v for k, v in new.items() if k not in ("why", "error")}
            result["groups"] = {**new, "tested": new.get("tested") or had.get("tested"), "groups": [*(new.get("groups") or []), *rows], "reliable": new.get("reliable", True)}


def _judged(result: dict, key: str) -> bool:
    """Whether this answer says anything about the finding `key`: only then its absence means that it is gone."""
    if key.startswith("group:"):
        g = result.get("groups") or {}
        return bool(g.get("tested") and g.get("reliable")) and not g.get("left") and "groups" not in result["skipped"]
    part, fact = {"own": ("own", "bits"), "today": ("sides", "today"), "mix": ("mix", "today")}[key]
    return (result.get(part) or {}).get(fact) is not None


def _poll(check_id: str, last: dict | None) -> dict:
    """One look at the check."""
    import httpx
    try:
        return _call("GET", f"/checks/goods/{check_id}")
    except (Busy, httpx.TransportError):
        return last or {}


def _call(method: str, path: str, body: dict | None = None) -> dict:
    from . import outbound, p34
    r = outbound.request(method, f"{p34.base_url(p34.API_V1)}{path}", json=body, headers=p34._headers(), timeout=60)
    try:
        data = r.json()
    except ValueError:
        data = {}
    detail = data.get("detail") if isinstance(data, dict) else None
    code = detail.get("code") if isinstance(detail, dict) else ""
    if code == "goods_check_off" or r.status_code in (404, 405) and not code:
        _off["until"] = time.time() + OFF_S
        raise Off(WORDS["off"])
    if r.status_code >= 400:
        said = detail.get("message") if isinstance(detail, dict) else detail
        why = f"P34 answered {r.status_code}: {said or r.text[:200]}"
        if r.status_code == 429 or r.status_code >= 500:
            wait = r.headers.get("Retry-After") or ""
            raise Busy(why, float(wait) if wait.isdigit() else 30.0)
        raise RuntimeError(why)
    return data


def _sample(bid: str, job: dict) -> dict:
    """goods_child's answer."""
    from .p34 import table_path
    return child(bid, "goods_child", "goods-sample", job, [job[k] for k in TABLES if job.get(k)],
                 [p for n in ("menus", "current_menu") if (p := table_path(job["folder"], n))])


def _room(until: float, **kw) -> Any:
    """ram.wait_for until `until`."""
    from . import ram
    while True:
        try:
            return ram.wait_for(max_wait=max(0.0, until - time.time()), deadline=until, **kw)
        except ram.HostRefused as e:
            if e.details.get("reason") == "too_big" or time.time() + HOST_PAUSE_S >= until:
                raise
        time.sleep(HOST_PAUSE_S)


def limited(bid: str | None, name: str, args: list[str], *, guess: int, wait: float, timeout: float, cwd: str,
            env: dict | None = None, input_text: str | None = None, urgent: bool = False) -> tuple[dict, dict]:
    """A child under the RAM broker, within a limit of its own (ram.wait_for → run_process → finish, kind profile): what run_process and finish answered."""
    from . import ram
    from .profile import _more
    kw: dict = {"guess": guess}
    if urgent:
        kw["urgent"] = True
    asked = time.time()
    until = asked + wait
    for n in range(CHILD_RUNS):
        op = _room(until, business_id=bid, kind="profile", name=name, command=name.replace("-", " "),
                   asked_since=asked, **kw)
        res: dict = {}
        try:
            res = ram.run_process(op, args, input_text=input_text, timeout=timeout, cwd=cwd, env=env,
                                  stderr_apart=True, keep=None)
        finally:
            end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                             outcome="timeout" if res.get("timed_out") else None if res else "failed",
                             reason="" if res else f"{name} could not start")
        more = _more(op, res, end) if n < CHILD_RUNS - 1 and time.time() < until else None
        if not more:
            break
        kw.pop("guess", None)
        kw["expect"] = more
    return res, end


def child(bid: str, module: str, name: str, job: dict, specs: list[dict], files: list[pathlib.Path] = (),
          wait: float = SAMPLE_WAIT_S, timeout: float = SAMPLE_TIMEOUT_S) -> dict:
    """The answer of a child that reads the business's tables (`specs`, `files`: which), run under the RAM broker as the data profile is."""
    from .goods_child import declared_path
    files = set(files)
    for spec in specs:
        with contextlib.suppress(Exception):
            files.add(declared_path(job["folder"], spec))
    size = sum(p.stat().st_size for p in files)
    res, _end = limited(bid, name, [sys.executable, "-m", f"bizbuilder.{module}"], input_text=json.dumps(job),
                        guess=min(CHILD_MIN + CHILD_PER_BYTE * size, CHILD_MOST), wait=wait, timeout=timeout,
                        cwd=str(pathlib.Path(__file__).resolve().parent.parent))
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        raise RuntimeError(f"the sample could not be taken (exit {res.get('code')}): {(res.get('err') or '')[-200:]}")
    if out.get("error"):
        raise RuntimeError(f"the sample could not be taken: {out['error']}")
    return out



def _money(v: Any) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "?"
    return f"${v:,.0f}" if abs(v) >= 100 else f"${v:,.2f}" if abs(v) >= 0.1 else f"${v:.4g}"


def _times(v: Any) -> str:
    try:
        return f"{float(v):.2f}" if float(v) < 10 else f"{float(v):.0f}"
    except (TypeError, ValueError):
        return "?"


def _odds(bits: Any) -> str:
    v = 2.0 ** min(float(bits or 0), 20.0)
    return "over 1,000,000 to 1" if v >= 1e6 else f"{float(f'{v:.3g}'):,.0f} to 1"


def _pct(v: Any) -> str:
    return f"{100 * float(v):.0f}" if v is not None else "?"


def _return(v: Any) -> str:
    v = float(v or 0)
    return f"a {'gain' if v >= 0 else 'loss'} of ${abs(v):.2f}"


def _line(v: Any, most: int) -> str:
    """A text of the business's tables, on one line: these stand in robots' prompts."""
    t = " ".join(str(v or "").split())
    return t if len(t) <= most else t[:most - 1].rstrip() + "…"


def _apart(e: dict) -> float:
    """How many times an example's price and the one history's rule says are apart."""
    try:
        r = float(e["price"]) / float(e["expected"])
        return max(r, 1 / r)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return 1.0


def _gid(group: str) -> str:
    """A mixed group's id, made of its name: its place in the list changes from check to check."""
    return "g" + hashlib.sha1(group.encode()).hexdigest()[:6]


def _group_words(g: dict) -> str:
    def side(d: dict) -> str:
        w = _line(", ".join(d.get("words") or []), 120)
        e = _line(d.get("example"), 70)
        return f"{w} (e.g. “{e}”)" if w and e else w or (f"e.g. “{e}”" if e else "")
    a, c = side(g.get("dear") or {}), side(g.get("cheap") or {})
    return WORDS["group_words"].format(dear=a, cheap=c) if a and c else ""


def findings(r: dict) -> list[dict]:
    """What the newest check found: {id, key, part, text, do, row, size, kind, explained} — `text` and `do` for the robot, `row` for the member."""
    res = r.get("result") or {}
    limit = _odds((res.get("limits") or {}).get("evidence", 4.3))
    told = r.get("explained") or {}
    out: list[dict] = []

    def add(part: str, form: str, size: Any, kind: str = "", fid: str = "", key: str = "", as_of: Any = None,
            **said: Any) -> None:
        key, size = key or part, float(size or 1.0)
        when = WORDS["as_of"].format(when=_when(as_of)) if as_of else ""
        t = told.get(key) or {}
        holds = bool(t.get("why")) and t.get("kind", kind) == kind and size <= WORSE * float(t.get("size") or size)
        out.append({"id": fid or part, "key": key, "part": part, "size": round(size, 3), "kind": kind,
                    "text": WORDS[form].format(**said) + when + (
                        WORDS["lapsed"].format(why=t["why"]) if t.get("why") and not holds else ""),
                    "do": WORDS[{"group": "group_do", "always_narrow": "always_do"}.get(
                        form, f"{form if f'{form}_do' in WORDS else part}_do")],
                    "row": WORDS[f"{form}_row"].format(**said) + when, "explained": str(t["why"]) if holds else ""})
    own = res.get("own") or {}
    if own.get("flag"):
        e = (own.get("examples") or [{}])[0]
        add("own", "own", own.get("gains"), as_of=own.get("as_of"), item=_line(e.get("title") or f"an item of {e.get('group') or 'the history'}", 80),
            own=_money(e.get("own")), booked=_money(e.get("booked")), expected=_money(e.get("expected")),
            gains=_times(own.get("gains")), gained=own.get("gained"), rows=own.get("rows"), odds=_odds(own.get("bits")),
            limit=limit)
    s = res.get("sides") or {}
    if s.get("flag"):
        shown, inside, facts = s.get("examples") or [{}], s.get("inside") or {}, s.get("facts") or ["cost"]
        e, span = shown[0], s.get("price_over_cost_range") or {}
        (low, high), (now_low, now_high) = (span.get(k) or (None, None) for k in ("history", "today"))
        narrow = bool(low and now_low) and (inside.get("today") or 0) >= (inside.get("history") or 1)
        since = "always" if s.get("since") == "always" else ""
        form = "_".join(filter(None, [since, "narrow" if narrow else ""])) or "today"
        add("today", form, 2.0 ** float(s.get("today") or 0) if narrow else max(map(_apart, shown)),
            kind=", ".join(filter(None, [str(s.get("column") or "price"), since, "narrow" if narrow else ""])),
            as_of=s.get("as_of"),
            other="" if "name" in facts else WORDS["other"], inside=_pct(inside.get("history")),
            facts=" and ".join(filter(None, [", ".join(facts[:-1]), facts[-1]])), today_in=_pct(inside.get("today")),
            low=_times(low), high=_times(high), now_low=_times(now_low), now_high=_times(now_high),
            item=_line(e.get("item") or "a line", 80), title=_line(e.get("title") or e.get("item") or "a line", 80),
            cost=_money(e.get("cost")), price=_money(e.get("price")), expected=_money(e.get("expected")),
            column=s.get("column") or "price", today=_times(2.0 ** float(s.get("today") or 0)), menus=s.get("menus"),
            worst=_times(2.0 ** max(0.0, float(s.get("worst") or 0))))
    m = res.get("mix") or {}
    if m.get("flag"):
        e = (m.get("examples") or [{}])[0]
        words = _line(", ".join(m.get("words") or []), 120)
        add("mix", "mix", abs(float(m.get("today") or 0)) / 0.1, kind="dearer" if (m.get("today") or 0) > 0 else "cheaper",
            as_of=m.get("as_of"),
            rows=m.get("rows"), expected=_return(m.get("expected")), named=_return(m.get("named")), menus=m.get("menus"),
            worst=f"${float(m.get('worst') or 0):.2f}", title=_line(e.get("title") or e.get("item") or "a line", 80),
            one=_return(e.get("expected")), one_named=_return(e.get("named")),
            words=(WORDS["mix_words"].format(words=words) if words else "")
            + (WORDS["mix_after"] if s.get("flag") and s.get("since") != "always" else ""))
    g = res.get("groups") or {}
    if g.get("reliable"):
        for x in [x for x in g.get("groups") or [] if x.get("verdict") == "mixed"][:GROUPS_SHOWN]:
            add("groups", "group", x.get("gap"), fid=_gid(str(x["group"])), key=f"group:{x['group']}", as_of=x.get("as_of"),
                group=_line(x["group"], 90), sales=x.get("sales"), dear=_money((x.get("dear") or {}).get("price")),
                cheap=_money((x.get("cheap") or {}).get("price")), by=WORDS["by"].get(x.get("by"), x.get("by")),
                odds=_odds(x.get("bits")), limit=limit, words=_group_words(x))
    return out


def notes(r: dict) -> list[str]:
    """What the newest check could not say, and why."""
    res = r.get("result") or {}
    out = []
    g = res.get("groups") or {}
    rows = g.get("groups") or []
    mixed = [x for x in rows if x.get("verdict") == "mixed"]
    if g.get("tested") and not g.get("reliable"):
        out.append(WORDS["unreliable"].format(rate=f"{float(g.get('shuffled_rate') or 0):.0%}"))
    elif len(mixed) > GROUPS_SHOWN:
        out.append(WORDS["groups_more"].format(n=len(mixed) - GROUPS_SHOWN, names=", ".join(
            f"“{_line(x['group'], 50)}”" for x in mixed[GROUPS_SHOWN:GROUPS_SHOWN + 10])))
    dim = [x for x in rows if x.get("verdict") == "cannot_tell"]
    if dim:
        out.append(WORDS["cannot_tell"].format(
            n=len(dim), s="" if len(dim) == 1 else "s", v="s" if len(dim) == 1 else "",
            spread=f"{float((res.get('limits') or {}).get('spread') or 3):g}",
            names=", ".join(f"“{_line(x['group'], 50)}”" for x in dim[:4]) + (" …" if len(dim) > 4 else "")))
    m = res.get("mix") or {}
    if float(m.get("unlike") or 0) >= UNLIKE and not m.get("why"):
        out.append(WORDS["unlike"].format(share=f"{float(m['unlike']):.0%}"))
    if m.get("today") is not None and not m.get("flag") and float(m.get("gained") or 0) < FEW_GAINS:
        out.append(WORDS["few_gains"].format(gained=f"{float(m.get('gained') or 0):.0%}"))
    names = {"own": "own", "sides": "today", "mix": "mix", "groups": "groups"}
    left = WORDS["left_out"].format(n=g["left_out"]) if g.get("tested") and g.get("left_out") else ""
    for k, why in [*((k, v.get("why") or v.get("error")) for k, v in res.items() if k in names and isinstance(v, dict)),
                   *(res.get("skipped") or {}).items(), ("groups", left)]:
        if why:
            out.append(WORDS["not_checked"] + f"“{WORDS['row'][names.get(k, k)]}” — {why}")
    return out


def _when(ts: Any) -> str:
    return time.strftime("%d %b %H:%M UTC", time.gmtime(float(ts or 0)))


def _old(b: Any, r: dict) -> bool:
    """Whether the tables changed after the newest answer: its findings may be fixed already."""
    if not r.get("result"):
        return False
    me = b if isinstance(b, dict) and b.get("folder") else db.business(_bid(b)) or {}
    return bool(me.get("folder")) and signature(me, tables_of(me, r)) != r.get("result_sig")


def _row_text(part: str, found: list[dict], groups: dict) -> str:
    """One part's findings as the member reads them, each with the robot's explanation."""
    said = [f["row"] + (WORDS["explained"].format(why=f["explained"]) if f["explained"] else "") for f in found]
    if part != "groups":
        return said[0]
    n = sum(x.get("verdict") == "mixed" for x in groups.get("groups") or [])
    return WORDS["groups_row"].format(n=n, tested=groups.get("tested"), each=" ".join(said[:ROW_GROUPS])) + (
        WORDS["groups_row_more"].format(n=n - ROW_GROUPS) if n > ROW_GROUPS else "")


def readiness_rows(b: Any) -> list[dict]:
    """The Data tab's rows for what the newest check could judge: pass, or a warning in words — never a failure (they hold nothing)."""
    try:
        r = row(_bid(b))
        res = r.get("result") or {}
        if not res:
            return []
        by: dict[str, list[dict]] = {}
        for f in findings(r):
            by.setdefault(f["part"], []).append(f)
        fine = {}
        own, s, m, g = (res.get(k) or {} for k in ("own", "sides", "mix", "groups"))
        if own.get("bits") is not None:
            fine["own"] = WORDS["own_ok"].format(gained=own.get("gained"), rows=own.get("rows"), pairs=own.get("pairs"))
        if s.get("today") is not None:
            fine["today"] = WORDS["today_ok"].format(menus=s.get("menus"))
        if m.get("today") is not None and float(m.get("gained") or 0) >= FEW_GAINS:
            fine["mix"] = WORDS["mix_ok"].format(today=f"${abs(float(m['today'])):.2f}", menus=m.get("menus"),
                                                 worst=f"${float(m.get('worst') or 0):.2f}")
        if g.get("tested") and g.get("reliable"):
            fine["groups"] = WORDS["groups_ok"].format(tested=g["tested"], facts=" and ".join(
                WORDS["by"].get(f, f) for f in g.get("facts") or []))
        old = WORDS["stale"].format(when=_when(r.get("result_at"))) if _old(b, r) else ""
        out = []
        for part, name in WORDS["row"].items():
            if part in by:
                out.append({"check": name, "state": "warn", "detail": _row_text(part, by[part], g) + old})
            elif part in fine:
                out.append({"check": name, "state": "pass", "detail": fine[part] + old})
        return out
    except Exception:
        return []


def open_lines(b: Any) -> list[str]:
    try:
        return [f"[{f['id']}] {f['text']} {f['do']}" for f in findings(row(_bid(b))) if not f["explained"]]
    except Exception:
        return []


def prompt_line(b: Any) -> str:
    try:
        lines, r = open_lines(b), row(_bid(b))
        more = WORDS["prompt_more"].format(n=len(lines) - PROMPT_SHOWN) if len(lines) > PROMPT_SHOWN else ""
        return WORDS["prompt"].format(when=_when(r.get("result_at")), old=WORDS["prompt_old"] if _old(b, r) else "") + \
            " ".join(lines[:PROMPT_SHOWN]) + more + " " + WORDS["prompt_do"] if lines else ""
    except Exception:
        return ""


def after_validate(b: dict) -> dict | None:
    try:
        lines = open_lines(b)
        running = start(b)
        if not lines and not running:
            return None
        r = row(_bid(b))
        return {**({"warnings": lines} if lines else {}), "state": state_words(r, _old(b, r)),
                "see": "`hcb goods` (warnings only: they hold nothing)"}
    except Exception:
        return None


def state_words(r: dict, old: bool = False) -> str:
    """Where the check stands and which one the findings are of; `old`: the tables have changed since that one."""
    st = str(r.get("status") or "")
    off = "" if st in LIVE else available()
    said = off or WORDS["state"].get(st, st).format(
        when=_when(r.get("result_at") if st == "done" else r.get("asked_at")), why=r.get("why") or "")
    if r.get("result") and (off or st != "done"):
        said += WORDS["of"].format(when=_when(r.get("result_at")))
    return said + (WORDS["old"] if old else "")



def robot_view(b: dict) -> dict:
    r = row(_bid(b))
    tables = tables_of(b, r)
    lack = [k for k in ("sold", "outcomes") if not tables.get(k) and not (k == "outcomes" and (
        tables.get("lines") or {}).get("group"))]
    return {"state": state_words(r, _old(b, r)), "findings": [{k: f[k] for k in ("id", "text", "do", "explained")}
                                                  for f in findings(r)],
            "notes": notes(r), "tables": tables or None,
            **({"tables_from": "named by a robot" if r.get("tables") else "found in this folder"} if tables else {}),
            **({"ask": WORDS["ask"].format(), "fields": {k: TABLES[k] for k in TABLES if not tables.get(k)}}
               if lack else {})}


def set_tables(b: dict, doc: Any) -> dict:
    """The robot's tables, stored when they can be read; the check of them starts."""
    tables = check_tables(b["folder"], doc)
    _set(_bid(b), tables=tables or "", tables_at=time.time())
    begun = start(b, force=bool(tables))
    return {"tables": tables, "note": WORDS["cleared"] if not tables else WORDS["stored"] if begun else
            WORDS["stored_only"].format(why=available() or WORDS["not_started"])}


def check_now(b: dict, wait: float = COMMAND_WAIT_S) -> dict:
    """A check of the tables as they are now, waited for — not the end of one that read older tables."""
    from . import ram
    bid, asked, sig, gone = _bid(b), time.time(), signature(b, tables_of(b)), 0
    ram.urge(bid, "profile", "goods-sample", wait)
    begun = start(b, force=True)
    while begun and gone < 3 and time.time() < asked + wait:
        r = row(bid)
        if r.get("status") not in LIVE and (float(r.get("asked_at") or 0) >= asked or r.get("sig") == sig):
            break
        with _lock:
            gone = 0 if bid in _running or bid in _again else gone + 1
        time.sleep(1.0)
    return {**robot_view(b), **({} if begun and gone < 3 else {"note": WORDS["not_started"]})}


def explain(b: dict, fid: Any, why: Any, by: str = "") -> dict:
    """A finding that is right for this business: the explanation stands beside it until a check no longer finds it, or finds it WORSE times as large or of another kind."""
    r = row(_bid(b))
    f = next((f for f in findings(r) if f["id"] == str(fid or "").strip().strip("[]")), None)
    if f is None:
        raise ValueError(f"no finding {fid!r}: `hcb goods` lists them")
    why = " ".join(str(why or "").split())
    if not WHY_MIN <= len(why) <= WHY_MAX:
        raise ValueError(f"--why: what you checked and why this is right here ({WHY_MIN}–{WHY_MAX} characters)")
    _set(_bid(b), explained={**(r.get("explained") or {}), f["key"]: {
        "why": why, "at": time.time(), "by": by, "size": f["size"], "kind": f["kind"]}})
    events.state(_bid(b), "data")
    return {"explained": f["id"], "why": why, "note": "the member still sees the finding, with your explanation"}


def _cmd_show(ctx: dict, body: Any) -> dict:
    from .agent_api import _b
    return robot_view(_b(ctx))


def _cmd_tables(ctx: dict, body: Any) -> dict:
    from .agent_api import Bad, _b, _emit
    try:
        out = set_tables(_b(ctx), (body or {}).get("tables"))
    except ValueError as e:
        raise Bad(str(e)) from None
    _emit(ctx, "tool", "goods check: " + ("tables named: " + ", ".join(
        f"{k} = {v['file']}" for k, v in out["tables"].items()) if out["tables"] else "no tables named"))
    return out


def _cmd_check(ctx: dict, body: Any) -> dict:
    from .agent_api import Bad, _b
    why = available()
    if why:
        raise Bad(f"nothing can be checked: {why}")
    return check_now(_b(ctx))


def _cmd_explain(ctx: dict, body: Any) -> dict:
    from .agent_api import Bad, _b, _emit
    body = body if isinstance(body, dict) else {}
    try:
        out = explain(_b(ctx), body.get("id"), body.get("why"), by=str(ctx.get("run_id") or ctx.get("who") or ""))
    except ValueError as e:
        raise Bad(str(e)) from None
    _emit(ctx, "tool", f"goods check: finding {out['explained']} explained: {out['why']}")
    return out


COMMANDS = {"goods": _cmd_show, "goods_tables": _cmd_tables, "goods_check": _cmd_check, "goods_explain": _cmd_explain}


def register_agent_commands() -> None:
    """`hcb goods [tables | check | explain]` (app.py calls it once)."""
    from .agent_api import handler
    for name, fn in COMMANDS.items():
        handler(name)(fn)
