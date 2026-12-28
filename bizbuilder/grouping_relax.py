from __future__ import annotations

import copy
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
from typing import Any

from . import db, events, line_items

LEVER = "grouping"
CAUSE = "ladder:0"
COST = "rebuild"
REF, REF_FIRST = "ladder:grouping", "ladder-first:grouping"
REF_UNDO = "undo:"
PENDING = "grouping_pending"
NOT_OFFERED = "grouping_not_offered"
BY = "the app"
SIGNALS = ("intake", "quantity_not_identified", "insufficient_historical_data", "declined", "empty")
TICK_SIGNALS = ("intake", "quantity_not_identified", "insufficient_historical_data")
PREVIEW_TIMEOUT_S = 300.0
PREVIEW_S_PER_MB = 30.0
PREVIEW_TIMEOUT_MAX_S = 1800.0
PREVIEW_ROWS = 250_000
PREVIEW_NAME = "grouping-preview"
PREVIEW_WAIT_S = 1800.0
PREVIEW_DEFERRALS = 3
PREVIEW_WAIT_SHORT_S = 60.0
PREVIEW_THREADS = ("regroup-preview-", "grouping-relax-")
PREVIEW_BASE, PREVIEW_PER_ROW = 160 << 20, 3000
METHOD_INV = "grouping_method_inv"
PREVIEW_KEEP_S = 6 * 3600.0
PENDING_STALE_S = 86400.0
ROW_STALE_S = 14 * 86400.0
PREVIEW_KEYS = ("lines_per_menu_min", "lines_per_menu_median", "rows_after", "deals_2q", "single_share",
                "saturated_share", "gain_share", "cost_spread_p90", "distinct_sale_events", "rows_per_event",
                "ungroupable", "unassigned_share", "new_line_share")

WORDS = {
    "why.intake": "every line of the history can only be bought as one unit, so P34 cannot learn order sizes from it",
    "why.quantity_not_identified": ("P34 found that a larger order never earned more than the smallest one: nearly "
                                    "every line of the history offers one unit"),
    "why.insufficient_historical_data": ("P34 found too little to learn from although the history is large: nearly "
                                         "every line offers one unit"),
    "why.declined": "P34 declined to trade, and nearly every line of the history offers one unit",
    "why.empty": "P34 selected nothing, and nearly every line of the history offers one unit",
    "q_title": "P34 cannot learn order sizes for “{name}”. Group the items differently?",
    "q_body": ("Why now: {why}.\n\nThe step: {what}. {numbers}\n\n{gates}\n\nWhat it costs: {cost}.\n\n“{keep}” "
               "changes nothing, and this step is not offered again. “{investigate}” starts your robot's search for "
               "another way instead."),
    "q_first": "The first menu waits for your answer.",
    "q_notice": "“{name}”: the items can be grouped differently so that P34 can learn order sizes (question #{tid}).",
    "opt_regroup": "Group the items differently",
    "opt_keep": "Keep the grouping",
    "opt_investigate": "Look into it first",
    "cost.rebuild": "the tables are rebuilt and fitted again — about one Assemble run",
    "numbers": ("It would leave about {lines} lines per menu, {deals} of all lines with more than one unit to buy; "
                "{events} separate sales stand behind the outcomes."),
    "numbers.no_sales": "It would leave about {lines} lines per menu, {deals} of all lines with more than one unit to buy.",
    "numbers.sampled": "Counted on {n} of the {of} past menus, spread over the whole history.",
    "gate.lines": ("This leaves about {n} lines per menu; the checklist asks for {floor} — the check of item 5 will "
                   "fail and is yours to accept. Grouping this way costs breadth: fewer different lines to choose "
                   "from. Keeping the grouping costs order sizes: P34 cannot learn them."),
    "gate.saturated": ("{share} of the lines that sold and offer several units would sell out their largest option. "
                       "P34 may then find every best order the largest one, which it refuses as it refuses “always the "
                       "smallest”."),
    "gate.rows": ("It would make {rows} rows and P34 takes {cap} in one request: it would learn from the newest {sent} "
                  "menus, not {had}."),
    "gate.gain": ("The share of lines that made money would rise from {a} to {b} while only {n} more separate sales "
                  "stand behind it: the same sales would count for more lines."),
    "gate.gain.sampled": ("The share of lines that made money would rise from {a} to {b} without as many more separate "
                          "sales behind it: the same sales would count for more lines."),
    "gate.spread": ("Items in one line would cost up to {x} times the cheapest one: the cheap options of such a line "
                    "would be judged by the dear items' sales."),
    "gate.uncounted": ("What this grouping gives could not be counted before the rebuild ({why}): the numbers are "
                       "known after it."),
    "uncounted.memory": "this machine had no memory free for it",
    "uncounted.killed": "it needs more memory than this machine can give it",
    "uncounted.stopped": "it was stopped: {why}",
    "uncounted.vectors": "{n} texts have no stored vector — the robot embeds them first",
    "uncounted.vector": "1 text has no stored vector — the robot embeds it first",
    "uncounted.store": ("the stored vectors the grouping reads are missing or are not the ones it was recorded with — "
                        "the robot fixes it first"),
    "deferred": "Another grouping ({what}) could not be counted now — no memory was free: looked at again later.",
    "no.deals": "it still gives no line with more than one unit to buy",
    "no.rows": "it would make more rows ({rows}) than P34 takes in one request ({cap})",
    "no.failed": "this grouping failed before, or the member declined it",
    "no.page": "a grouping step is never counted inside a page's request: not this time",
    "stepped": "P34 cannot learn order sizes ({why}) — the app grouped the items differently: {what}",
    "asked": "P34 cannot learn order sizes ({why}) — the member is asked about another grouping (question #{tid}): {what}",
    "not_offered": "another grouping ({what}) is not offered: {why_not}",
    "superseded": "the grouping of the items can be relaxed instead",
    "applied": ("“{name}”: the items are grouped differently now ({what}). The tables are rebuilt and fitted again; "
                "the first portfolio after it waits for you."),
    "applied_setup": "“{name}”: the items are grouped differently now ({what}).",
    "pending": "“{name}”: the new grouping ({what}) will be applied when change #{n} is done.",
    "pending_plain": "“{name}”: the new grouping ({what}) will be applied when the change now under way is done.",
    "pending_applied": "“{name}”: the change before it is done — the new grouping ({what}) is applied now.",
    "invalid": "“{name}”: the grouping was not changed ({what}): {why}",
    "kept_dropped": ("“{name}”: the new grouping that waited for a change to end ({what}) was not applied — {why}."),
    "dropped.moved": "the grouping changed meanwhile",
    "dropped.mode": "the risk strategy is no longer automatic",
    "dropped.off": "relaxing the grouping is switched off",
    "dropped.not_due": "the grouping is no longer due to be relaxed",
    "changed_since": "the grouping was changed since this was asked — nothing is changed now",
    "selected_since": "a portfolio was selected with this grouping since — nothing is changed",
    "undo_moot": "P34 selected a portfolio with the new grouping: it stands",
    "low_note": ("The grouping is due to be relaxed, and nothing is done about it in this mode: it is proposed in "
                 "your robot's investigation, where you decide."),
    "unavailable": "the instrument cannot record a grouping rule here yet",
    "what.change": "{frm} → {to}",
    "what.undo": "back to {to} from {frm}",
    "trial.question": "the question about another grouping waits for the member",
    "trial.pending": "another grouping waits for a change under way to end",
    "trial.rebuild": "the tables are being rebuilt with another grouping",
    "trial.row": "another grouping was tried on {n} of {of} menus",
    "undo_title": "Grouping the items differently did not help “{name}”. Go back?",
    "undo_body": ("{what}. P34 answered {n} menus since and selected nothing.\n\n“{undo}” rebuilds the tables with "
                  "the grouping before — about one Assemble run. “{keep}” leaves it."),
    "undo_opt": "Go back to the grouping before",
    "undo_keep": "Keep it",
    "undo_gone": "the grouping before is no longer on record",
    "hint": ("The GROUPING is due: the history is large enough, but its lines offer one unit ({why}). The grouping "
             "rule may be relaxed — {next}. Direction `regroup`: put the new rule in `line_items` (`hcb instrument "
             "lines check` validates it) and the numbers of tools/hcb_grouping.py `preview` in `preview`."),
    "hint.next": "the next step would be: {what}",
    "hint.method": "the record offers no further coded step: write another rule (a coarser exact id the record does "
                   "not list, a feature formula, a wider tolerance, similar descriptions by embedding distance)",
    "review_pending": "an answer to regroup the items has waited {hours} hours for a change to end",
    "review_stale": "another grouping has waited {days} days for a menu to be judged on",
}

_lock = threading.Lock()
_ticked: dict[str, float] = {}
_workers: dict[str, threading.Thread] = {}
_applying: set = set()
_previews: dict[tuple, tuple[float, Any, dict]] = {}
_deferred: dict[str, int] = {}



def _err(bid: Any, what: str, e: Exception) -> None:
    try:
        events.emit("error", f"{what}: {type(e).__name__}: {e}"[:400], business_id=bid)
    except Exception:
        pass


def _mod(name: str) -> Any:
    try:
        import importlib
        return importlib.import_module(f"{__package__}.{name}")
    except Exception:
        return None


def _cal(key: str, default: Any = None) -> Any:
    try:
        return line_items.cal(key)
    except Exception:
        return default


def enabled() -> bool:
    """Both switches: HCB_LINE_ITEMS (nothing is relaxed with it off) and HCB_RISK (the step is the risk strategy's: its modes, its journal, its questions)."""
    try:
        risk = _mod("risk")
        return bool(line_items.enabled() and risk is not None and risk.enabled())
    except Exception:
        return False


def _li(b: dict, *, built: bool = False) -> dict | None:
    """instrument.line_items_of — None when there is no record, or the instrument cannot say yet."""
    try:
        ins = _mod("instrument")
        fn = getattr(ins, "line_items_of", None)
        out = fn(b, built=built) if fn is not None else None
        return out if isinstance(out, dict) and isinstance(out.get("section"), dict) and out["section"] else None
    except Exception:
        return None


def _change_active(b: dict) -> bool:
    try:
        fn = getattr(_mod("instrument"), "line_change_active", None)
        return bool(fn(b)) if fn is not None else False
    except Exception:
        return False


def _built_fp(b: dict) -> str:
    return str((_li(b, built=True) or {}).get("fingerprint") or "")


def _mode(b: dict) -> str:
    try:
        return str(_mod("risk").levers(b).get("mode") or "ask")
    except Exception:
        return "ask"


def _page_thread() -> bool:
    return threading.current_thread().name.startswith("AnyIO worker")



def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def _settled(b: dict, m: dict, h: dict, key: str) -> int | None:
    n = _int(h.get(key))
    if n is None:
        return None
    blk = m.get("unsettled") if isinstance(m.get("unsettled"), dict) else None
    if blk is not None and blk.get("learned"):
        return n
    u = _int(h.get(f"{key}_unsettled"))
    if u is not None:
        return max(0, n - u)
    if blk is not None:
        hz = blk.get("horizon")
    else:
        us = _mod("unsettled")
        hz = us.horizon(b) if us is not None else None
    return None if hz else n


def _left_out(m: dict, h: dict, key: str) -> int | None:
    blk = m.get("unsettled") if isinstance(m.get("unsettled"), dict) else None
    if blk is not None and blk.get("learned"):
        return None
    return _int(h.get(f"{key}_unsettled"))


def _state(b: dict) -> dict:
    out: dict[str, Any] = {"menus": None, "labelled": None, "events": None, "deals_2q": None, "shape": {},
                           "adequate": False, "single": False, "menus_unsettled": None, "labelled_unsettled": None,
                           "unsettled_until": ""}
    try:
        folder = str((b or {}).get("folder") or "")
        if not folder or not pathlib.Path(folder).is_dir():
            return out
        p34 = _mod("p34")
        m = p34.measure(folder, bid=b.get("id")) if p34 is not None else {}
        m = m if isinstance(m, dict) else {}
        h = m.get("history") if isinstance(m.get("history"), dict) else {}
        shape = dict(m["grouping_shape"]) if isinstance(m.get("grouping_shape"), dict) else {}
        if shape.get("max_options") is None and _int(h.get("qty_options")) is not None \
                and int(h["qty_options"]) <= 1 and _int(h.get("rows")):
            shape = {**shape, "max_options": 1, "single_share": 1.0, "deals": _int(h.get("keys")) or 0,
                     "single_option_deals": _int(h.get("keys")) or 0}
        sent: dict = {}
        try:
            sent = (_mod("risk").preview(b) or {}).get("sent") or {}
        except Exception:
            sent = {}
        kept = sent.get("unsettled") if isinstance(sent.get("unsettled"), dict) else None
        kept = kept if kept is not None and not kept.get("counted") else None
        menus = _int(sent.get("menus_with_outcomes"))
        if menus is None:
            menus = _settled(b, m, h, "labeled_menus")
            menus_u = _left_out(m, h, "labeled_menus") if menus is not None else None
        else:
            menus_u = _int((kept or {}).get("menus_with_outcomes"))
        labelled = _int(sent.get("rows"))
        if labelled is None:
            labelled = _settled(b, m, h, "labeled_rows")
            labelled_u = _left_out(m, h, "labeled_rows") if labelled is not None else None
        else:
            labelled_u = _int((kept or {}).get("rows"))
        until = ""
        if menus_u or labelled_u:
            until = str((kept or {}).get("until") or "")
            if not until:
                try:
                    until = p34._left_until(h, m)
                except Exception:
                    until = ""
        out.update(menus_unsettled=menus_u, labelled_unsettled=labelled_u, unsettled_until=until)
        deals = _int(shape.get("deals"))
        if labelled is not None and deals:
            labelled = min(labelled, deals)
        man = line_items.read_manifest(folder) or {}
        sales = (man.get("tables") or {}).get("sales") if isinstance(man.get("tables"), dict) else None
        ev = _int((sales or {}).get("distinct_sale_events")) if isinstance(sales, dict) else None
        deep = int(getattr(p34, "DEEP_MENUS", 20))
        adequate = bool(menus is not None and menus >= deep and labelled is not None
                        and labelled >= int(_cal("adequate_deals", 1000))
                        and (ev is None or ev >= int(_cal("adequate_events", 300))))
        d2 = _int(sent.get("deals_2q"))
        share = shape.get("single_share")
        single = bool(d2 == 0 or _int(shape.get("max_options")) == 1
                      or (isinstance(share, (int, float)) and not isinstance(share, bool)
                          and float(share) >= float(_cal("single_share_max", 0.9))))
        out.update(menus=menus, labelled=labelled, events=ev, deals_2q=d2, shape=shape, adequate=adequate,
                   single=single)
    except Exception as e:
        _err((b or {}).get("id"), "the history's shape could not be read for the grouping", e)
    return out


def _last_fit(b: dict) -> dict | None:
    try:
        return db.q1("SELECT * FROM fits WHERE business_id=? AND engine='p34' AND status IN ('done','failed') ORDER "
                     "BY submitted_at DESC LIMIT 1", (b["id"],))
    except Exception:
        return None


def _codes(f: dict) -> set:
    out: set = set()
    try:
        p34 = _mod("p34")
        e = p34._end(f)
        out |= {str(s.get("error_code") or "") for s in e.get("steps") or [] if isinstance(s, dict)}
        out |= {str(m.get("failure") or "") for m in p34._models(e.get("models")).values()}
        out.add(str(e.get("hold_code") or ""))
    except Exception:
        pass
    out.add(str((f or {}).get("error_code") or ""))
    return out - {""}


def _signal(li: dict, st: dict, f: dict | None) -> str:
    method = ((li.get("section") or {}).get("grouping") or {}).get("method")
    if method in ("product_id", "single_unit") and _int((st.get("shape") or {}).get("max_options")) == 1:
        return "intake"
    if not f:
        return ""
    p34 = _mod("p34")
    if p34 is None:
        return ""
    codes = _codes(f)
    if getattr(p34, "QUANTITY_NOT_IDENTIFIED", "quantity_not_identified") in codes:
        return "quantity_not_identified"
    if getattr(p34, "TOO_SMALL", "insufficient_historical_data") in codes:
        return "insufficient_historical_data"
    try:
        if p34.declined(f):
            return "declined"
        if f.get("status") == "done" and not int(p34.selection(
                f if "result" in f else (db.q1("SELECT * FROM fits WHERE id=?", (f.get("id"),)) or f)
        ).get("n_selected") or 0):
            return "empty"
    except Exception:
        return ""
    return ""


def due(b: dict, f: dict | None = None) -> dict | None:
    try:
        if not enabled() or not (b or {}).get("id"):
            return None
        li = _li(b)
        if not li or _change_active(b):
            return None
        st = _state(b)
        if not st["single"]:
            return None
        sig = _signal(li, st, f)
        if not sig:
            return None
        if sig == "intake":
            if not int((st.get("shape") or {}).get("deals") or 0) \
                    or int(st.get("menus") or 0) < int(_cal("intake_menus_min", 3)):
                return None
        elif not st["adequate"]:
            return None
        return {"signal": sig, "shape": st["shape"], "next": line_items.relax_next(li["section"]),
                "words": WORDS[f"why.{sig}"]}
    except Exception as e:
        _err((b or {}).get("id"), "whether the grouping is due could not be read", e)
        return None


def wants_record(b: dict) -> bool:
    """A business from before with NO line-items record whose history is adequate and single in shape: the instrument's gap question comes first (instrument.gap_of)."""
    try:
        if not line_items.enabled() or not (b or {}).get("id") or _li(b):
            return False
        st = _state(b)
        return bool(st["adequate"] and st["single"])
    except Exception:
        return False



_CHILD = r'''
import importlib.util, json, pathlib, sys


def _kit(path):
    spec = importlib.util.spec_from_file_location("hcb_grouping_preview", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pairs(cfg):
    """(menu column, sales column) of every column the rule reads: on the menu side the first, on the sales side the
    second (a sale given its line's values takes the menu column's)."""
    g = cfg.get("grouping") or {}
    out = []
    if g.get("method") == "product_id":
        idp = g.get("id") or {}
        levels = idp.get("levels") or [{}]
        lv = levels[min(int(idp.get("level") or 0), len(levels) - 1)]
        out.append((lv.get("menu_column"), lv.get("sales_column") or lv.get("menu_column")))
    elif g.get("method") == "features":
        for f in g.get("features") or []:
            out.append((f.get("menu_column"), f.get("sales_column") or f.get("menu_column")))
    elif g.get("method") == "embedding":
        e = g.get("embedding") or {}
        text = [c for c in e.get("text") or [] if c]
        out += [(c, c) for c in text]
        if g.get("sales_by") == "embedding" and text:
            # the sales' own text columns (blank: the menu's); one the menu lacks takes the menu text in its place
            for i, s in enumerate(e.get("sales_text") or []):
                if s and s not in text:
                    out.append((text[min(i, len(text) - 1)], s))
    for w in g.get("within") or []:
        out.append((w, w))
    return [(m, s) for m, s in out if m]


def _sales_needs(cfg):
    """The columns the rule reads from the raw sales themselves (a source that hands the raw sales over as they are
    must carry them): the id, the features or the text with the `within` gates — none when a sale is matched by the
    venue item it names (sales_by member: the kit says which id it lacks)."""
    g = cfg.get("grouping") or {}
    m = g.get("method")
    if m == "product_id" or (m == "features" and (g.get("sales_by") or "features") == "features"):
        return [s for _m, s in _pairs(cfg) if s]
    if m == "embedding" and g.get("sales_by") == "embedding":
        e = g.get("embedding") or {}
        cols = [c for c in (e.get("sales_text") or e.get("text") or []) if c]
        return list(dict.fromkeys([*cols, *(w for w in g.get("within") or [] if w)]))
    return []


def _own_cols(cfg, taped):
    """The features or the text the rule reads from a sale, as far as the taped sales carry them: a sale keeps its own
    values there (it was matched to ONE offer of its line, not to the line's first item) and takes the others from
    its line."""
    g = cfg.get("grouping") or {}
    cols = []
    if g.get("method") == "features":
        cols = [s for _m, s in _pairs(cfg)]
    elif g.get("method") == "embedding" and g.get("sales_by") == "embedding":
        e = g.get("embedding") or {}
        cols = e.get("sales_text") or e.get("text") or []
    return [c for c in cols if c and c in taped.columns]


def _item_id(cfg):
    for v in cfg.get("venues") or []:
        if v.get("side") in ("buy", "both") and v.get("id_column"):
            return v["id_column"]
    return "venue_item_id"


def _parts(G, p, cols=None, only=None):
    """A table in batches, each a frame (a csv's cells as their text); `only` = (column, names): the rows whose column
    names one of them. A parquet file is read a row group at a time by one thread and cut down before it is a frame:
    read whole, 5.9 million rows took 1.1 GB to give 205,000."""
    col, names = only or (None, ())
    text = G._menu_text if col == "menu" else str
    if p.name.endswith(".parquet"):
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        f = pq.ParquetFile(p)
        have = f.schema_arrow.names
        if col and col not in have:
            raise ValueError("the tables have no `%s` column" % col)
        want = None if cols is None else [c for c in dict.fromkeys([*cols, col]) if c in have]
        for i in range(f.metadata.num_row_groups):
            for b in f.iter_batches(batch_size=65536, row_groups=[i], columns=want, use_threads=False):
                if any(str(t) == "string_view" for t in b.schema.types):      # (Arrow does not filter these)
                    b = pa.record_batch([c.cast(pa.large_string()) if str(c.type) == "string_view" else c
                                         for c in b.columns], names=b.schema.names)
                if col:
                    v = b.column(b.schema.get_field_index(col))
                    if pa.types.is_dictionary(v.type):
                        v = v.dictionary_decode()
                    took = [x for x in v.unique().to_pylist() if x is not None and text(x) in names]
                    b = b.filter(pc.is_in(v, value_set=pa.array(took, type=v.type)))
                if b.num_rows:
                    yield b.to_pandas()
    elif p.name.endswith((".csv", ".csv.gz")):
        import pandas as pd
        for d in pd.read_csv(p, dtype=str, na_filter=False, chunksize=65536,
                             usecols=None if cols is None else lambda c: c in cols or c == col):
            if col:
                if col not in d.columns:
                    raise ValueError("the tables have no `%s` column" % col)
                d = d[d[col].map({x: text(x) in names for x in d[col].unique()}).astype(bool)]
            if len(d):
                yield d
    else:
        raise ValueError("the tables are in a format the preview does not read")


def _spread(G, path, most):
    """The menus a table of more than `most` rows is counted on: the task menu and every n-th past menu, the newest
    first, as many as hold about `most` rows (three at least) → (their names, {"menus", "of"}: the past menus read and
    there are, {"rows", "of_rows"}: the table's rows read and there are) — (None, None): the whole table."""
    import pandas as pd
    p = pathlib.Path(path)
    if not most:
        return None, None
    if p.name.endswith(".parquet"):
        import pyarrow.parquet as pq
        if pq.ParquetFile(p).metadata.num_rows <= most:
            return None, None
    n, at = {}, {}
    for d in _parts(G, p, ["menu", "T"]):
        if "menu" not in d.columns:
            return None, None
        t = pd.to_numeric(d["T"], errors="coerce") if "T" in d.columns else pd.Series(0.0, index=d.index)
        g = t.groupby(d["menu"].map({m: G._menu_text(m) for m in d["menu"].unique()}), sort=False)
        for m, c, first in zip(g.size().index, g.size(), g.min()):
            n[m] = n.get(m, 0) + int(c)
            at[m] = min(at.get(m, first), first) if first == first else at.get(m, first)
    past = sorted((m for m in n if not G._is_task(m)), key=lambda m: at[m] if at[m] == at[m] else float("inf"))
    rows = sum(n[m] for m in past)
    if sum(n.values()) <= most or not past:
        return None, None
    step = min(-(-rows // most), max(1, len(past) // 3))
    took = past[::-1][::step]
    if len(took) == len(past):
        return None, None
    names = {*took, *(m for m in n if G._is_task(m))}
    return names, {"menus": len(took), "of": len(past), "rows": sum(n[m] for m in names), "of_rows": sum(n.values())}


def _read_some(G, p, cols, only):
    """The rows of a table whose `only` = (column, names) names one of them, with the types the whole table has."""
    import io
    import pandas as pd
    got = list(_parts(G, p, cols, only))
    out = pd.concat(got, ignore_index=True) if got else pd.DataFrame(columns=cols or [only[0]])
    if p.name.endswith(".parquet"):
        return out
    buf = io.StringIO()                                     # (a csv's types are told from its cells, as _read does)
    buf.name = "some.csv"
    out.to_csv(buf, index=False)
    buf.seek(0)
    return G._read_frame(buf) if cols is None else pd.read_csv(buf)


def _read(G, path, cols=None, only=None):
    import pandas as pd
    p = pathlib.Path(path)
    if only is not None:
        return _read_some(G, p, cols, only)
    if cols is None:
        return G._read_frame(p)
    if p.name.endswith(".parquet"):
        import pyarrow.parquet as pq
        have = set(pq.ParquetFile(p).schema.names)
        return pd.read_parquet(p, columns=[c for c in cols if c in have])
    if p.name.endswith((".csv", ".csv.gz")):
        have = set(pd.read_csv(p, nrows=0).columns)
        return pd.read_csv(p, usecols=[c for c in cols if c in have])
    raise ValueError("the tables are in a format the preview does not read")


def _mtext(G, s):
    return s.map(G._menu_text)


def _sales_of(G, taped, first, cfgs, own):
    """Raw sales from rows that name a line each: every sale takes the rule columns of the item `first` holds for
    its (menu, line); the columns of `own` stay the sale's."""
    import pandas as pd
    a = taped.copy()
    a["_m"] = _mtext(G, a["menu"])
    f = first.copy()
    f["_m"] = _mtext(G, f["menu"])
    f = f.rename(columns={"T": "_Tm"})
    j = a.merge(f.drop(columns=["menu"]), on=["_m", "li_line"], how="inner", suffixes=("", "_item"))
    if not len(j):
        return None, 0.0
    raw = pd.DataFrame({"sale_id": j["sale_id"].astype(str), "T": pd.to_numeric(j["T"], errors="coerce"),
                        "qty": pd.to_numeric(j["qty"], errors="coerce") if "qty" in j.columns else 1.0})
    for c in ("price", "venue", "sale_source", "sale_method"):
        if c in a.columns:
            raw[c] = j[c].to_numpy()
    for cfg in cfgs:
        for m, s in _pairs(cfg):
            if s in raw.columns:
                continue
            if s in own and s in j.columns:
                raw[s] = j[s].to_numpy()
            elif m in j.columns:
                raw[s] = j[m].to_numpy()
            elif m + "_item" in j.columns:
                raw[s] = j[m + "_item"].to_numpy()
        col = _item_id(cfg)
        for c in (col, "venue_item_id"):
            if c not in raw.columns and "venue_item_id" in j.columns:
                raw[c] = j["venue_item_id"].to_numpy()
    span = (raw["T"] - pd.to_numeric(j["_Tm"], errors="coerce").to_numpy()).max()
    raw = raw.dropna(subset=["T", "qty"]).drop_duplicates("sale_id").reset_index(drop=True)
    return raw, float(span) if span == span else 0.0


def _from_members(G, job):
    import pandas as pd
    menus, some = _spread(G, job["members"][0], job.get("rows_max"))
    only = ("menu", menus) if some else None
    items = pd.concat([_read(G, p, only=None if n else only) for n, p in enumerate(job["members"])], ignore_index=True)
    if some:
        some["apart"] = len(items) - some["rows"]
    sales, span = None, 0.0
    if job.get("sales_members"):
        taped = _read(G, job["sales_members"], only=only)
        if len(taped) and {"menu", "li_line", "sale_id", "T"} <= set(taped.columns):
            rank = pd.to_numeric(items["li_rank"], errors="coerce") if "li_rank" in items.columns else 0
            first = items.assign(_r=rank).sort_values("_r", kind="stable").drop_duplicates(["menu", "li_line"])
            first = first.drop(columns=[c for c in ("_r", "key", "qty", "li_rank", "li_distance") if c in first])
            cfgs = [job["cfg"], job.get("cfg_old") or {}]
            own = {"price", *(c for cfg in cfgs for c in _own_cols(cfg, taped))}
            sales, span = _sales_of(G, taped, first, cfgs, own)
    return items, sales, span, some


def _from_line_preview(G, job):
    """The items and raw sales a robot saved with the kit's save_preview — handed to the preview as they are."""
    lp = job["line_preview"]
    menus, some = _spread(G, lp["items"], job.get("rows_max"))
    items = _read(G, lp["items"], only=("menu", menus) if some else None)
    sales = _read(G, lp["sales"]) if lp.get("sales") else None
    return items, sales, 0.0, some


def _from_tables(G, job):
    import pandas as pd
    t = job["tables"]
    want = {"menu", "T", "key", "qty", "unit_cost", "unit_price", "unit_fee", "venue", "title", "url"}
    for cfg in (job["cfg"], job.get("cfg_old") or {}):
        want |= {m for m, _s in _pairs(cfg)}
    menus, some = _spread(G, t["menus"], job.get("rows_max"))
    frames = [_read(G, t["menus"], sorted(want), ("menu", menus) if some else None)]
    if t.get("current_menu"):
        cur = _read(G, t["current_menu"], sorted(want))
        for c in ("menu", "T"):
            if c not in cur.columns:
                cur[c] = 0
        frames.append(cur)
        if some:
            some["apart"] = len(cur)
    d = pd.concat(frames, ignore_index=True)
    for c in ("menu", "T", "key", "qty", "unit_cost"):
        if c not in d.columns:
            raise ValueError("the tables have no `%s` column" % c)
    for m, _s in _pairs(job["cfg"]):
        if m not in d.columns:
            raise ValueError("the tables do not carry the column `%s` the new rule reads" % m)
    d["qty"] = pd.to_numeric(d["qty"], errors="coerce")
    d = d.dropna(subset=["qty"]).sort_values("qty", kind="stable")
    units = d.groupby(["menu", "key"], sort=False)["qty"].max()
    items = d.drop_duplicates(["menu", "key"]).copy()
    items["units"] = units.reindex(pd.MultiIndex.from_frame(items[["menu", "key"]])).to_numpy()
    items["venue_item_id"] = items["key"].astype(str)
    col = _item_id(job["cfg"])
    if col not in items.columns:
        items[col] = items["venue_item_id"]
    items["li_line"] = items["venue_item_id"]
    sales, span = None, 0.0
    if t.get("sales"):
        s = _read(G, t["sales"], ["key", "T", "qty", "price", "venue", "sale_source", "sale_method"],
                  ("key", set(items["key"].astype(str))) if some else None)
        if len(s) and {"key", "T"} <= set(s.columns):
            hist = items[~items["menu"].map(G._is_task)]
            s = s.assign(key=s["key"].astype(str))
            taped = s.merge(hist[["key", "menu"]].assign(key=hist["key"].astype(str)), on="key", how="inner")
            if len(taped):
                taped = taped.assign(li_line=taped["key"].astype(str), sale_id=[str(n) for n in range(len(taped))])
                first = hist.drop(columns=[c for c in ("key", "qty") if c in hist.columns])
                sales, span = _sales_of(G, taped, first, [job["cfg"], job.get("cfg_old") or {}], ("price",))
                if sales is not None:
                    # the same sale told once per item it was copied to is ONE sale: the new rule's own columns,
                    # the moment, the quantity and the price name it
                    by = [c for c in ["T", "qty", "price", "venue", *(x for _m, x in _pairs(job["cfg"]))]
                          if c in sales.columns]
                    sales = sales.drop_duplicates(list(dict.fromkeys(by))).reset_index(drop=True)
    items = items.drop(columns=["li_line"])
    return items, sales, span, some


def _whole(pv, some):
    """The numbers of a count on some of the menus, for the whole history: what adds up over the menus grows with their
    rows; what only every menu tells is left out (the menus a sale is on, the sales on none, lines never seen before).
    `distinct_sale_events` stays the menus' own: it is compared with the other rule's, never said (preview). `apart`:
    the rows of the task menu's own file, all of them read."""
    if not some or not pv:
        return pv
    k = (some["of_rows"] + some.get("apart", 0)) / max(1, some["rows"] + some.get("apart", 0))
    return {**pv, **{c: int(round(pv[c] * k)) for c in ("rows_after", "deals_2q", "ungroupable") if pv.get(c)},
            "rows_per_event": None, "unassigned_share": None, "new_line_share": None}


def _source(job):
    return job.get("source") or ("members" if job.get("members") else "line_preview" if job.get("line_preview")
                                 else "tables")


def run(job):
    import os
    had = os.environ.get("HCB_TEXT_KIT")
    if job.get("text_kit"):
        os.environ["HCB_TEXT_KIT"] = str(job["text_kit"])      # (the app's own text kit: never the folder's copy)
    try:
        G = _kit(job["kit"])
        source = _source(job)
        read = {"members": _from_members, "line_preview": _from_line_preview}.get(source, _from_tables)
        items, sales, span, some = read(G, job)
        horizon = float(job.get("horizon") or 0) or (span if span and span > 0 else 0.0) \
            or float((job.get("line_preview") or {}).get("horizon") or 0) or 1.0
        kw = {"folder": job["folder"]} if job.get("folder") else {}
        delivery = float((job.get("line_preview") or {}).get("delivery") or 0) if source == "line_preview" else 0.0
        delivery = delivery if 0 <= delivery <= horizon else 0.0
        out = {"source": source, "horizon": horizon, "menus": int(items["menu"].nunique()), "items": int(len(items))}
        if some:
            out["menus"] += some["of"] - some["menus"]
            out["items"] += some["of_rows"] - some["rows"]
            out["sampled"] = {"menus": some["menus"], "of": some["of"]}
        out["preview"] = _whole(G.preview(items, sales, job["cfg"], horizon=horizon, delivery=delivery, **kw), some)
        if job.get("cfg_old"):
            try:
                out["before"] = _whole(G.preview(items, sales, job["cfg_old"], horizon=horizon, delivery=delivery,
                                                 **kw), some)
            except Exception as e:
                out["before_error"] = "%s: %s" % (type(e).__name__, e)
        return out
    finally:
        if job.get("text_kit"):
            if had is None:
                os.environ.pop("HCB_TEXT_KIT", None)
            else:
                os.environ["HCB_TEXT_KIT"] = had


def answer(job):
    """run(job) as the parent reads it: {"ok": True, …} | {"ok": False, "error"} — and, when the new rule's texts
    have no stored vector (the kit's MissingVectors), `missing_vectors` {n, store}: the robot embeds them first; when
    its store is not there or is not the rule's (the kit's StoreProblem), `store_problem`: the robot's to fix."""
    try:
        return {"ok": True, **run(job)}
    except Exception as e:
        res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "source": _source(job)}
        if any(k.__name__ == "MissingVectors" for k in type(e).__mro__):
            res["missing_vectors"] = {"n": int(getattr(e, "n", 0) or 0), "store": str(getattr(e, "store", "") or "")}
        elif any(k.__name__ == "StoreProblem" for k in type(e).__mro__):
            res["store_problem"] = str(e)[:600]             # (no store, or another pin: the rule or store to fix)
        return res


if __name__ == "__main__":
    try:
        with open(sys.argv[1], encoding="utf-8") as fh:
            res = answer(json.load(fh))
    except Exception as e:
        res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    sys.stdout.write(json.dumps(res, default=float))
'''


def _child_off() -> bool:
    return os.environ.get("HCB_GROUPING_CHILD", "").strip().lower() == "off"


def _timeout(sig: Any) -> float:
    try:
        mb = sum(float(x[2]) for x in sig or ()) / 1e6
        return min(PREVIEW_TIMEOUT_MAX_S, PREVIEW_TIMEOUT_S + PREVIEW_S_PER_MB * mb)
    except Exception:
        return PREVIEW_TIMEOUT_S


def _child_ns() -> dict:
    """The child's program as a namespace of this process (its functions only: nothing runs on load)."""
    ns: dict[str, Any] = {"__name__": "hcb_grouping_child"}
    exec(compile(_CHILD, "<grouping preview>", "exec"), ns)
    return ns


_CHILD_FNS: dict[str, Any] = {}


def _child_fn(name: str) -> Any:
    fn = _CHILD_FNS.get(name)
    if fn is None:
        fn = _CHILD_FNS[name] = _child_ns()[name]
    return fn


def _run_child(job: dict, timeout: float | None = None) -> dict:
    from . import ram
    from .goods_check import limited
    timeout = float(timeout or PREVIEW_TIMEOUT_S)
    if _child_off():
        try:
            return _child_ns()["answer"](job)
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", prefix="hcb-grouping-", delete=False,
                                         encoding="utf-8") as fh:
            json.dump(job, fh, default=str)
            tmp = fh.name
        wait = PREVIEW_WAIT_S if threading.current_thread().name.startswith(PREVIEW_THREADS) else PREVIEW_WAIT_SHORT_S
        res, end = limited(job.get("business"), PREVIEW_NAME, [sys.executable, "-I", "-c", _CHILD, tmp],
                           guess=PREVIEW_BASE + PREVIEW_PER_ROW * int(job.get("rows") or 0), wait=wait,
                           timeout=timeout, cwd=tempfile.gettempdir(), urgent=True,
                           env={**os.environ, "ARROW_DEFAULT_MEMORY_POOL": "system"})
        if res.get("timed_out"):
            return {"ok": False, "error": f"the count took longer than {int(timeout)} seconds"}
        try:
            out = json.loads(res.get("out") or "")
        except ValueError:
            out = None
        if isinstance(out, dict):
            return out
        if end.get("outcome") in ("yielded", "killed_pressure", "stopped") or end.get("under_reserved"):
            return {"ok": False, "again": True, "error": WORDS["uncounted.memory"]}
        if end.get("outcome") == "killed_cap" or res.get("code") in (-9, 137):
            return {"ok": False, "error": WORDS["uncounted.killed"]}
        tail = " ".join((res.get("err") or res.get("out") or "no output").split())[-300:]
        return {"ok": False, "error": f"the count ended without an answer ({tail})"}
    except ram.Stopped as e:
        return {"ok": False, "again": True, "error": WORDS["uncounted.stopped"].format(why=str(e) or "stopped")}
    except (ram.PastDeadline, ram.HostRefused) as e:
        if getattr(e, "details", {}).get("reason") == "too_big":
            return {"ok": False, "error": WORDS["uncounted.killed"]}
        return {"ok": False, "again": True, "error": WORDS["uncounted.memory"]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


LINE_PREVIEW_DIR = "data/line_preview"
LINE_PREVIEW_SUFFIXES = (".parquet", ".csv.gz")
STORES_DIR = "text/stores"
META_BYTES_MAX = 1 << 20


def _file_columns(p: Any) -> set | None:
    """The column names of a parquet or csv(.gz) file, read from its footer or its header line only — None when it cannot be read."""
    try:
        p = pathlib.Path(p)
        if p.name.endswith(".parquet"):
            import pyarrow.parquet as pq
            return {str(c) for c in pq.read_schema(p).names}
        if p.name.endswith((".csv", ".csv.gz")):
            import csv
            import gzip
            opener = gzip.open if p.name.endswith(".gz") else open
            with opener(p, "rt", encoding="utf-8", newline="") as fh:
                return {str(c) for c in next(csv.reader(fh), [])}
    except Exception:
        return None
    return None


def _file_rows(p: Any) -> int:
    """How many rows a parquet file has, by its footer — PREVIEW_ROWS where that is not known (a csv)."""
    try:
        import pyarrow.parquet as pq
        return int(pq.read_metadata(p).num_rows)
    except Exception:
        return PREVIEW_ROWS


def _carries(paths: Any, cols: Any) -> bool:
    """Every file of `paths` has every column of `cols`."""
    need = {c for c in cols if c}
    for p in paths:
        have = _file_columns(p)
        if have is None or not need <= have:
            return False
    return True


def _reads(cfg: dict) -> tuple[list, list]:
    """(the columns a rule reads from the menu items, the columns it reads from the raw sales themselves) — the child's own `_pairs` / `_sales_needs`."""
    menu = list(dict.fromkeys(m for m, _s in _child_fn("_pairs")(cfg) if m))
    return menu, list(_child_fn("_sales_needs")(cfg))


def _line_preview(folder: pathlib.Path) -> dict | None:
    base = folder / LINE_PREVIEW_DIR
    try:
        if base.is_symlink() or not base.is_dir():
            return None
        real = base.resolve()
    except OSError:
        return None
    meta: Any = None
    mp = base / "meta.json"
    try:
        if mp.is_file() and not mp.is_symlink() and mp.stat().st_size <= META_BYTES_MAX:
            meta = json.loads(mp.read_text(encoding="utf-8"))
    except Exception:
        meta = None
    meta = meta if isinstance(meta, dict) else None

    def find(stem: str) -> pathlib.Path | None:
        if meta is not None:
            rel = str(meta.get(stem) or "")
            cands = [folder / rel] if rel else []
        else:
            cands = [base / f"{stem}{s}" for s in LINE_PREVIEW_SUFFIXES]
        for p in cands:
            try:
                if p.name.endswith((*LINE_PREVIEW_SUFFIXES, ".csv")) and not p.is_symlink() and p.is_file() \
                        and p.resolve().parent == real:
                    return p
            except OSError:
                continue
        return None

    items = find("items")
    if items is None:
        return None
    h = (meta or {}).get("horizon")
    h = float(h) if isinstance(h, (int, float)) and not isinstance(h, bool) and h == h and h > 0 else None
    dl = (meta or {}).get("delivery")
    dl = float(dl) if isinstance(dl, (int, float)) and not isinstance(dl, bool) and dl == dl and dl >= 0 else None
    if dl is not None and h is not None and dl > h:
        dl = None
    return {"items": items, "sales": find("sales"), "horizon": h, "delivery": dl}


def _store_entry(folder: pathlib.Path, cfg: dict | None) -> tuple | None:
    """An embedding rule's store as the preview's signature sees it — (its manifest, when it changed, about how many bytes of vectors it holds) — None for another rule."""
    g = (cfg or {}).get("grouping") or {}
    if g.get("method") != "embedding":
        return None
    name = str((g.get("embedding") or {}).get("store") or "grouping")
    if not line_items.STORE_RE.match(name):
        return None
    p = folder / STORES_DIR / name / "manifest.json"
    try:
        st = p.stat()
    except OSError:
        return (str(p), 0, 0)
    size = st.st_size
    try:
        m = json.loads(p.read_text(encoding="utf-8")) if st.st_size <= META_BYTES_MAX else {}
        size = int(m.get("vectors") or 0) * (8 + 2 * int(m.get("dimensions") or 0)) or size
    except Exception:
        pass
    return (str(p), st.st_mtime_ns, int(size))


def store_sig(b: dict, section: dict | None) -> str:
    try:
        e = _store_entry(pathlib.Path(str((b or {}).get("folder") or "")), section)
        return f"{e[1]}:{e[2]}" if e else ""
    except Exception:
        return ""


def _text_kit_src() -> str:
    try:
        src = getattr(_mod("text_features"), "KIT_SRC", None)
        return str(src) if src and pathlib.Path(src).is_file() else ""
    except Exception:
        return ""


def _job(b: dict, old: dict | None, new_li: dict) -> tuple[dict | None, Any, str]:
    """(the child's job, what the files it reads looked like, why there is none)."""
    folder = pathlib.Path(str(b.get("folder") or ""))
    if not b.get("folder") or not folder.is_dir():
        return None, None, "the business has no folder"
    seq = int((old or {}).get("seq") or 0)
    job: dict[str, Any] = {"kit": str(line_items.KIT_SRC), "cfg": line_items.kit_config(new_li, seq),
                           "folder": str(folder), "business": b.get("id"), "rows_max": PREVIEW_ROWS}
    if old and isinstance(old.get("section"), dict):
        job["cfg_old"] = line_items.kit_config(old["section"], seq)
    tk = _text_kit_src()
    if tk:
        job["text_kit"] = tk
    stores = [e for e in (_store_entry(folder, job["cfg"]), _store_entry(folder, job.get("cfg_old"))) if e]
    menu_cols, sales_cols = _reads(job["cfg"])
    fp = _built_fp(b) or str((old or {}).get("fingerprint") or "")
    members = [p for p in (line_items.members_path(folder, fp, t) for t in ("menus", "current_menu")) if p]
    if members and line_items.members_path(folder, fp, "menus") and _carries(members, menu_cols):
        job["source"] = "members"
        job["members"] = [str(p) for p in members]
        sm = line_items.members_path(folder, fp, "sales")
        job["sales_members"] = str(sm) if sm else None
        files = [*members, *([sm] if sm else [])]
    elif (lp := _line_preview(folder)) is not None \
            and _carries([lp["items"]], [*menu_cols, "menu", "T", "unit_cost"]) \
            and (lp["sales"] is None or _carries([lp["sales"]], sales_cols)):
        job["source"] = "line_preview"
        job["line_preview"] = {"items": str(lp["items"]), "sales": str(lp["sales"]) if lp["sales"] else None}
        h = lp["horizon"]
        if h is None:
            try:
                h = _mod("p34").horizon_of(b)
            except Exception:
                h = None
        if h:
            job["line_preview"]["horizon"] = float(h)
            if lp.get("delivery") is not None and lp["horizon"] is not None:
                job["line_preview"]["delivery"] = float(lp["delivery"])
        files = [p for p in (lp["items"], lp["sales"]) if p]
    else:
        p34 = _mod("p34")
        if p34 is None:
            return None, None, "the tables cannot be found"
        paths = {t: p34.table_path(folder, t) for t in ("menus", "current_menu", "sales")}
        if not paths["menus"]:
            return None, None, "there is no menus table yet"
        job["source"] = "tables"
        job["tables"] = {t: (str(p) if p else None) for t, p in paths.items()}
        files = [p for p in paths.values() if p]
    sig = []
    for p in files:
        try:
            st = pathlib.Path(p).stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((str(p), 0, 0))
    sig += list(dict.fromkeys(stores))
    job["rows"] = sum(min(_file_rows(p), PREVIEW_ROWS) for p in files)
    return job, tuple(sig), ""


def _pct(v: Any) -> str:
    try:
        return f"{float(v):.0%}"
    except (TypeError, ValueError):
        return "—"


def _n(v: Any) -> str:
    try:
        f = float(v)
        return f"{int(round(f)):,}"
    except (TypeError, ValueError):
        return "—"


def _judge(pv: dict, before: dict | None, menus: int | None = None, items: int | None = None,
           sampled: bool = False) -> dict:
    why: list[str] = []
    offer = True
    no = kind = ""
    floor = 100
    try:
        floor = int(getattr(_mod("applicability"), "MIN_CHOICES", 100))
    except Exception:
        floor = 100
    if not int(pv.get("deals_2q") or 0):
        offer, no, kind = False, WORDS["no.deals"], "deals"
    cap = getattr(_mod("p34"), "AUTO_CAP_ROWS", None)
    rows = int(pv.get("rows_after") or 0)
    if offer and isinstance(cap, int) and rows > cap:
        n, now = int(menus or 0), int((before or {}).get("rows_after") or items or 0)
        sent, had = int(n * cap / rows), min(n, int(n * cap / max(1, now)))
        if sent < int(getattr(_mod("p34"), "WINDOW_MIN_MENUS", 10)):
            offer, no, kind = False, WORDS["no.rows"].format(rows=_n(rows), cap=_n(cap)), "rows"
        elif sent < 0.9 * had:
            why.append(WORDS["gate.rows"].format(rows=_n(rows), cap=_n(cap), sent=_n(sent), had=_n(had)))
    if float(pv.get("lines_per_menu_median") or 0) < floor:
        why.append(WORDS["gate.lines"].format(n=_n(pv.get("lines_per_menu_median")), floor=_n(floor)))
    if float(pv.get("saturated_share") or 0) > float(_cal("saturated_max", 0.5)):
        why.append(WORDS["gate.saturated"].format(share=_pct(pv.get("saturated_share"))))
    spread = float(pv.get("cost_spread_p90") or 0)
    if spread > float(_cal("cost_spread_max", 0.5)):
        why.append(WORDS["gate.spread"].format(x=f"{1 + spread:,.1f}"))
    if isinstance(before, dict):
        a, bb = float(before.get("gain_share") or 0), float(pv.get("gain_share") or 0)
        ev_a, ev_b = int(before.get("distinct_sale_events") or 0), int(pv.get("distinct_sale_events") or 0)
        grew = ev_a > 0 and ev_b >= ev_a * (1 + (bb - a))
        if bb - a > float(_cal("gain_jump_max", 0.15)) and not grew:
            why.append(WORDS["gate.gain.sampled" if sampled else "gate.gain"].format(
                a=_pct(a), b=_pct(bb), n=_n(max(0, ev_b - ev_a))))
    out = {"offer": offer, "ok": bool(offer and not why), "why": why if offer else [no]}
    if not offer:
        out["no_offer"] = kind
    return out


def preview(b: dict, new_li: dict) -> dict | None:
    try:
        if not line_items.enabled() or not isinstance(new_li, dict) or not new_li or not (b or {}).get("id"):
            return None
        old = _li(b)
        job, sig, no = _job(b, old, new_li)
        if job is None:
            return {"ok": False, "offer": True, "counted": False, "why": [WORDS["gate.uncounted"].format(why=no)]}
        key = (b["id"], line_items.fingerprint(new_li), str((old or {}).get("fingerprint") or ""))
        now = time.time()
        with _lock:
            hit = _previews.get(key)
        if hit and hit[1] == sig and now - hit[0] < PREVIEW_KEEP_S:
            return copy.deepcopy(hit[2])
        res = _run_child(job, _timeout(sig))
        mv = res.get("missing_vectors") if isinstance(res.get("missing_vectors"), dict) else None
        if not res.get("ok") and mv is not None:
            n = _int(mv.get("n")) or 0
            why = WORDS["uncounted.vector"] if n == 1 else WORDS["uncounted.vectors"].format(n=_n(n))
            out = {"ok": False, "offer": True, "counted": False, "vectors_missing": n,
                   "source": str(res.get("source") or job.get("source") or ""),
                   "why": [WORDS["gate.uncounted"].format(why=why)]}
        elif not res.get("ok") and res.get("store_problem"):
            out = {"ok": False, "offer": True, "counted": False, "store_problem": str(res["store_problem"])[:600],
                   "source": str(res.get("source") or job.get("source") or ""),
                   "why": [WORDS["gate.uncounted"].format(why=WORDS["uncounted.store"])]}
        elif not res.get("ok") or not isinstance(res.get("preview"), dict):
            why = " ".join(str(res.get("error") or "no answer").split())[:240]
            out = {"ok": False, "offer": True, "counted": False, "why": [WORDS["gate.uncounted"].format(why=why)]}
            if res.get("again"):
                return {**out, "again": True}
        else:
            pv = {k: res["preview"].get(k) for k in PREVIEW_KEYS}
            before = res.get("before") if isinstance(res.get("before"), dict) else None
            some = res.get("sampled") if isinstance(res.get("sampled"), dict) else None
            out = {**pv, **_judge(pv, before, _int(res.get("menus")), _int(res.get("items")), bool(some)),
                   "counted": True, "source": res.get("source") or "",
                   "before": {k: before.get(k) for k in PREVIEW_KEYS} if before else None}
            if some:
                out["sampled"] = some
                for x in (out, out["before"] or {}):
                    x["distinct_sale_events"] = None
            if "unembedded" in res["preview"]:
                out["unembedded"] = res["preview"].get("unembedded")
        with _lock:
            if len(_previews) > 200:
                _previews.clear()
            _previews[key] = (now, sig, copy.deepcopy(out))
        return out
    except Exception as e:
        _err((b or {}).get("id"), "another grouping could not be previewed", e)
        return {"ok": False, "offer": True, "counted": False,
                "why": [WORDS["gate.uncounted"].format(why=type(e).__name__)]}


def _numbers(pv: dict | None) -> dict:
    """The preview's numbers alone (the journal's `preview`, the question's block)."""
    return {k: pv.get(k) for k in PREVIEW_KEYS if k in pv} if isinstance(pv, dict) else {}


def _numbers_words(pv: dict | None) -> str:
    if not isinstance(pv, dict) or pv.get("counted") is False or pv.get("lines_per_menu_median") is None:
        return ""
    lines, deals = _n(pv.get("lines_per_menu_median")), _n(pv.get("deals_2q"))
    if pv.get("distinct_sale_events"):
        return WORDS["numbers"].format(lines=lines, deals=deals, events=_n(pv["distinct_sale_events"]))
    said = WORDS["numbers.no_sales"].format(lines=lines, deals=deals)
    some = pv.get("sampled")
    return said + " " + WORDS["numbers.sampled"].format(n=_n(some.get("menus")), of=_n(some.get("of"))) \
        if isinstance(some, dict) else said


def report_words(pv: Any) -> str:
    try:
        if not isinstance(pv, dict):
            return ""
        nums = {k: pv.get(k) for k in PREVIEW_KEYS if isinstance(pv.get(k), (int, float))
                and not isinstance(pv.get(k), bool)}
        if "lines_per_menu_median" not in nums or "deals_2q" not in nums:
            return ""
        v = _judge({**{k: 0 for k in ("saturated_share", "rows_after")}, **nums}, None)
        cost = WORDS["cost.rebuild"]
        return " ".join([_numbers_words({**nums, "counted": True, "sampled": pv.get("sampled")}),
                         *(v["why"] if v["offer"] else []),
                         f"What it costs: {cost}."]).strip()
    except Exception:
        return ""



def _rows(bid: str, n: int = 40) -> list[dict]:
    """The journal's grouping rows, newest first — this module's own query (risk_ladder._ladder_rows leaves them out: a grouping row may have no version behind it)."""
    try:
        rj = _mod("risk_journal")
        return [rj._dec(r) for r in db.q("SELECT * FROM risk_journal WHERE business_id=? AND lever=? ORDER BY id DESC "
                                         "LIMIT ?", (str(bid), LEVER, max(1, int(n))))]
    except Exception:
        return []


def has_rows(bid: str) -> bool:
    """One small query: the business has a grouping row at all (risk.tick: such a row is followed and judged also for a business with no risk record)."""
    try:
        return bool(db.q1("SELECT 1 FROM risk_journal WHERE business_id=? AND lever=? LIMIT 1", (str(bid), LEVER)))
    except Exception:
        return False


def _failed(bid: str) -> set:
    """The rule ids a step led to and failed at — did not help, was undone, declined or refused: never again."""
    try:
        rj = _mod("risk_journal")
        return {str(r.get("to")) for r in _rows(bid, 200) if r.get("verdict") in rj.FAILED and r.get("to")}
    except Exception:
        return set()


def _journal(b: dict, frm: str, to: str, *, direction: str, who_kind: str, who: str, cause: str, evidence: str = "",
             preview: dict | None = None, hold_first: bool = False, undo_of: int | None = None,
             verdict: str = "") -> int | None:
    try:
        risk, rj = _mod("risk"), _mod("risk_journal")
        bid = b["id"]
        fresh = db.business(bid) or b
        pv = preview if isinstance(preview, dict) else {}
        kind = who_kind if who_kind in ("member", "agent", "robot", "app") else "app"
        jid = None
        cur = risk.current(bid)
        if verdict or not cur["seq"]:
            jid = rj.add(bid, version_id=None, prev_version_id=cur.get("id"), who_kind=kind, who=who, lever=LEVER,
                         frm=str(frm or ""), to=str(to or ""), direction=direction, cause=cause, evidence=evidence,
                         cost=COST, preview=pv, hold_first=hold_first, undo_of=undo_of, verdict=verdict)
        else:
            for _attempt in (0, 1):
                cur = risk.current(bid)
                lv = risk._levers(fresh, cur)
                try:
                    out = risk._write(fresh, lv, lv, [(LEVER, direction, str(frm or ""), str(to or ""))],
                                      start_seq=cur["seq"], source=kind, by=who, cause=cause, project=False,
                                      costs={LEVER: COST}, evidence=evidence, hold_first=hold_first, undo_of=undo_of)
                    jid = int(out["journal"][0])
                    break
                except risk.Conflict:
                    continue
            if jid is not None:
                db.x("UPDATE risk_journal SET preview=? WHERE id=?", (rj._dump(pv), jid))
        rj.write_file(db.business(bid) or fresh)
        events.state(bid, risk.SIGNAL)
        return jid
    except Exception as e:
        _err((b or {}).get("id"), "the risk journal could not record the new grouping", e)
        return None


def _what(old: dict | None, new: dict | None) -> str:
    return WORDS["what.change"].format(frm=line_items.summary(old) or "no rule", to=line_items.summary(new) or "no rule")



def _release(b: dict) -> bool:
    """As risk_ladder._refit_first releases: a business at needs_user with no other question of its own open is set running."""
    try:
        orch = _mod("orchestrator")
        cur = db.business(b["id"]) or b
        if cur.get("status") == "needs_user" and not orch.open_main_question(cur["id"]):
            orch.set_status(cur["id"], "running")
            return True
    except Exception as e:
        _err((b or {}).get("id"), "the business could not be released after the grouping changed", e)
    return False


def _go_on(b: dict, change_id: Any, released: bool) -> None:
    try:
        bc, orch = _mod("business_change"), _mod("orchestrator")
        bid = b["id"]
        c = None
        if bc is not None:
            c = bc.get(change_id) if change_id else None
            c = c if c and c.get("status") == "waiting" else bc.active(bid)
            if c and c.get("status") == "waiting":
                bc.try_start(c)
                return
        cur = db.business(bid) or b
        if released and not c and cur.get("status") == "running" and not orch.main_active(bid) \
                and not orch.deciding(bid):
            orch.start_stage(cur)
    except Exception as e:
        _err((b or {}).get("id"), "the rebuild after the new grouping could not be started", e)


def _keep_pending(b: dict, new_li: dict, kw: dict, what: str) -> None:
    bc = _mod("business_change")
    c = None
    try:
        c = bc.active(b["id"]) if bc is not None else None
    except Exception:
        c = None
    db.merge_meta(b["id"], **{PENDING: {"section": new_li, "at": time.time(), "what": what,
                                         "change": (c or {}).get("seq"), **kw}})
    name = b.get("name") or b["id"]
    try:
        db.notify(b["id"], "info", WORDS["pending"].format(name=name, what=what, n=c["seq"]) if c and c.get("seq")
                  else WORDS["pending_plain"].format(name=name, what=what))
    except Exception:
        pass
    events.state(b["id"], "risk")


def apply(b: dict, new_li: dict, *, who_kind: str, who: str, cause: str, evidence: str = "",
          preview: dict | None = None, undo_of: int | None = None) -> dict:
    out = {"status": "invalid", "version": None, "journal": None, "what": "", "errors": [], "change_id": None}
    bid = (b or {}).get("id")
    with _lock:
        _applying.add(bid)
    try:
        b = db.business(bid) or b
        cur = _li(b)
        old = (cur or {}).get("section")
        old_fp = str((cur or {}).get("fingerprint") or "")
        if undo_of is None:
            new = line_items.with_relaxed(old, new_li) if old else copy.deepcopy(new_li)
        else:
            new = copy.deepcopy(new_li)
            steps = max(0, line_items.relaxed_steps(old) - 1)
            new["relaxed"] = {"steps": steps, "from": ((old or {}).get("relaxed") or {}).get("from") or ""} \
                if steps else {"steps": 0, "from": ""}
        new_fp = line_items.fingerprint(new)
        what = WORDS["what.undo"].format(frm=line_items.summary(old), to=line_items.summary(new)) \
            if undo_of is not None else _what(old, new)
        out["what"] = what
        ins = _mod("instrument")
        fn = getattr(ins, "apply_line_items", None)
        if fn is None:
            out["errors"] = [WORDS["unavailable"]]
            return out
        source = who_kind if who_kind in ("member", "robot", "app") else "app"
        res = fn(b, new, source=source, by=who, why=(evidence or what)[:900], cause=cause) or {}
        status = res.get("status")
        if status == "busy":
            _keep_pending(b, new_li, {"who_kind": who_kind, "who": who, "cause": cause, "evidence": evidence,
                                      "preview": _numbers(preview), "undo_of": undo_of, "frm": old_fp}, what)
            _go_on(b, res.get("change_id"), _release(b))
            out["status"] = "pending"
            return out
        if status == "unchanged":
            _go_on(b, None, _release(b))
            out.update(status="unchanged", version=res.get("version"))
            return out
        if status != "applied":
            out["errors"] = [str(x) for x in res.get("errors") or []] or [str(status or WORDS["unavailable"])]
            return out
        direction = "tighter" if undo_of is not None else \
            (line_items.compare(old, new) if old else "other")
        direction = direction if direction in ("looser", "tighter") else "looser" if undo_of is None else "other"
        pv = {**_numbers(preview), "_what": what, "_before": old, "_after": new}
        jid = _journal(b, old_fp, new_fp, direction=direction, who_kind=who_kind, who=who, cause=cause,
                       evidence=(evidence or what)[:580], preview=pv, hold_first=direction == "looser",
                       undo_of=undo_of)
        if undo_of is not None:
            try:
                _mod("risk_journal").close(int(undo_of), "undone")
            except Exception:
                pass
        released = _release(b)
        _go_on(b, res.get("change_id"), released)
        try:
            fn2 = getattr(_mod("risk"), "on_identity_changed", None)
            if fn2 is not None:
                fn2(db.business(bid) or b, old, new, who, cause)
        except Exception as e:
            _err(bid, "the Risk tab could not be told of the new grouping", e)
        out.update(status="applied", version=res.get("version"), journal=jid, change_id=res.get("change_id"))
        return out
    except Exception as e:
        _err((b or {}).get("id"), "the new grouping could not be applied", e)
        out["errors"] = [f"{type(e).__name__}: {e}"[:300]]
        return out
    finally:
        with _lock:
            _applying.discard(bid)


def _tell(b: dict, res: dict) -> None:
    try:
        name = (b or {}).get("name") or b["id"]
        if res.get("status") == "applied":
            db.notify(b["id"], "info", WORDS["applied" if res.get("change_id") else "applied_setup"].format(
                name=name, what=res.get("what")))
        elif res.get("status") == "invalid":
            db.notify(b["id"], "warn", WORDS["invalid"].format(
                name=name, what=res.get("what") or "", why=" ".join("; ".join(res.get("errors") or []).split())[:400]))
    except Exception:
        pass


def _kept_stale(b: dict, p: dict) -> tuple[str, bool] | None:
    """Why a kept step is NOT applied now (words, whether the look goes on to its normal path) — None: apply it."""
    frm = str(p.get("frm") or "")
    if frm and str((_li(b) or {}).get("fingerprint") or "") != frm:
        return WORDS["dropped.moved"], False
    if str(p.get("who_kind") or "app") != "app":
        return None
    if not enabled():
        return WORDS["dropped.off"], False
    mode = _mode(b)
    if mode == "low":
        return WORDS["dropped.mode"], False
    if mode != "auto":
        return WORDS["dropped.mode"], True
    if not due(b, _last_fit(b)) or line_items.fingerprint(
            line_items.with_relaxed((_li(b) or {}).get("section"), p["section"])) in _failed(b["id"]):
        return WORDS["dropped.not_due"], False
    return None


def _apply_pending(b: dict) -> bool:
    meta = (b or {}).get("meta") if isinstance((b or {}).get("meta"), dict) else {}
    p = meta.get(PENDING)
    if not isinstance(p, dict) or not isinstance(p.get("section"), dict):
        return False
    try:
        bc = _mod("business_change")
        if bc is not None and bc.active(b["id"]):
            return True
    except Exception:
        return True
    db.merge_meta(b["id"], **{PENDING: None})
    fresh = db.business(b["id"]) or b
    try:
        dropped = _kept_stale(fresh, p)
    except Exception as e:
        _err(b.get("id"), "the kept grouping step could not be re-checked", e)
        dropped = (WORDS["dropped.not_due"], False)
    if dropped:
        why, go_on = dropped
        try:
            db.notify(b["id"], "info", WORDS["kept_dropped"].format(name=b.get("name") or b["id"],
                                                                   what=str(p.get("what") or ""), why=why))
        except Exception:
            pass
        events.emit("supervisor", WORDS["kept_dropped"].format(name=b.get("name") or b["id"],
                                                               what=str(p.get("what") or ""), why=why),
                    business_id=b["id"])
        events.state(b["id"], "risk")
        return not go_on
    res = apply(fresh, p["section"], who_kind=str(p.get("who_kind") or "app"),
                who=str(p.get("who") or BY), cause=str(p.get("cause") or CAUSE), evidence=str(p.get("evidence") or ""),
                preview=p.get("preview") if isinstance(p.get("preview"), dict) else None, undo_of=p.get("undo_of"))
    if res.get("status") == "applied":
        try:
            db.notify(b["id"], "info", WORDS["pending_applied"].format(name=b.get("name") or b["id"],
                                                                      what=res.get("what")))
        except Exception:
            pass
    elif res.get("status") == "invalid":
        _tell(b, res)
    return True



def _first(b: dict) -> bool:
    try:
        return bool(_mod("risk_ladder").at_first(b))
    except Exception:
        return False


def _open_question(bid: str) -> dict | None:
    try:
        return db.q1("SELECT id, COALESCE(ref,'') ref FROM tasks WHERE business_id=? AND list='question' AND "
                     "category='risk' AND status='open' AND COALESCE(ref,'') IN (?, ?) ORDER BY id DESC LIMIT 1",
                     (bid, REF, REF_FIRST))
    except Exception:
        return None


def _ask(b: dict, d: dict, nxt: dict, pv: dict | None, why: str, kind: str, f: dict | None, first: bool) -> int:
    risk = _mod("risk")
    bid = b["id"]
    name = b.get("name") or bid
    cur = _li(b) or {}
    what = str(nxt.get("what") or "")
    gates = "\n\n".join((pv or {}).get("why") or []) if isinstance(pv, dict) and not pv.get("ok") else ""
    body = WORDS["q_body"].format(why=why, what=what[:1].upper() + what[1:], numbers=_numbers_words(pv), gates=gates,
                                  cost=WORDS["cost.rebuild"][:1].upper() + WORDS["cost.rebuild"][1:],
                                  keep=WORDS["opt_keep"], investigate=WORDS["opt_investigate"])
    body = "\n\n".join(" ".join(p.split()) for p in body.split("\n\n") if p.strip()) \
        + ("\n\n" + WORDS["q_first"] if first else "")
    title = WORDS["q_title"].format(name=name)
    plain = isinstance(pv, dict) and pv.get("ok") is True
    options = [{"label": WORDS["opt_regroup"] + (risk.RECOMMENDED if plain else ""), "action": "regroup",
                "line_items": nxt["to"], "cause": CAUSE, "preview": _numbers(pv)},
               {"label": WORDS["opt_keep"], "action": "keep"},
               {"label": WORDS["opt_investigate"], "action": "investigate"}]
    tid = risk.offer(b, kind="ladder", ref=REF_FIRST if first else REF, title=title, body=body, options=options,
                     doc={"why": why, "what": what, "first": bool(first), "lever": LEVER,
                          "frm": str(cur.get("fingerprint") or ""), "to": line_items.fingerprint(nxt["to"]),
                          "step": nxt.get("kind"), "signal": d.get("signal"),
                          "inv": {"why": why, "kind": kind, "fit_id": (f or {}).get("id"), "thin": None}})
    events.emit("supervisor", WORDS["asked"].format(why=why, tid=tid, what=what), business_id=bid)
    try:
        db.notify(bid, "warn" if first else "info", WORDS["q_notice"].format(name=name, tid=tid), task_id=tid)
    except Exception:
        pass
    orch = _mod("orchestrator")
    fresh = db.business(bid) or b
    if first and fresh.get("status") in ("running", "needs_user"):
        orch.set_status(bid, "needs_user", f"waiting for your answer: {title}")
    elif not first:
        _release_running(fresh)
    return int(tid)


def _release_running(b: dict) -> None:
    """A business parked by a question that is gone, with a question now open that holds nothing: it goes on where it stands."""
    try:
        if _release(b):
            orch = _mod("orchestrator")
            cur = db.business(b["id"]) or b
            if cur.get("status") == "running" and not orch.main_active(cur["id"]) and not orch.deciding(cur["id"]):
                orch.start_stage(cur)
    except Exception as e:
        _err((b or {}).get("id"), "the business could not go on after its question was withdrawn", e)


def _inv_state(b: dict, nxt: dict) -> str:
    inv_mod = _mod("investigation")
    if inv_mod is None:
        return "none"
    bid = b["id"]
    try:
        inv = inv_mod.open_one(bid)
        if not inv:
            orch = _mod("orchestrator")
            return "busy" if any(r.get("role") == inv_mod.ROLE for r in orch.active_runs(bid, ("subtask",))) \
                else "none"
        if inv.get("status") != "asked":
            return "busy"
        rep = inv.get("report") if isinstance(inv.get("report"), dict) else {}
        dirs = [rep.get("direction")] + [a.get("direction") for a in rep.get("alternatives") or []
                                         if isinstance(a, dict)]
        if "regroup" in dirs or getattr(inv_mod, "supersede", None) is None:
            return "busy"
        if nxt.get("to") is None:
            ruled = rep.get("ruled_out") if isinstance(rep.get("ruled_out"), dict) else {}
            if str(ruled.get("regroup") or "").strip():
                return "busy"
            if time.time() - float(inv.get("created_at") or 0) < float(inv_mod.LOST_GAP_S):
                return "busy"
        return "open"
    except Exception as e:
        _err(bid, "the open investigation could not be read for the grouping", e)
        return "busy"


def _withdraw(b: dict) -> bool:
    """The investigation's open question withdrawn (investigation.supersede) — False when it could not be."""
    try:
        return bool(_mod("investigation").supersede(b, WORDS["superseded"]))
    except Exception as e:
        _err((b or {}).get("id"), "the investigation's question could not be withdrawn", e)
        return False


def _handed_over(bid: str) -> bool:
    try:
        every = float(getattr(_mod("investigation"), "EVERY_S", 7 * 86400))
        return bool(db.q1("SELECT 1 FROM risk_proposals WHERE business_id=? AND kind='ladder' AND ref IN (?, ?) AND "
                          "status IN ('applying','answered') AND answer=? AND COALESCE(decided_at,0)>? LIMIT 1",
                          (bid, REF, REF_FIRST, WORDS["opt_investigate"], time.time() - every)))
    except Exception:
        return False


def _reinvestigate(b: dict, why: str) -> bool:
    """A business parked on an investigation's question that offers no regrouping: the question is withdrawn and a new investigation — with the grouping hint in its facts — proposes the rule."""
    bid = b["id"]
    fp = str((_li(b) or {}).get("fingerprint") or "")
    meta = (db.business(bid) or b).get("meta") or {}
    mark = meta.get(METHOD_INV) if isinstance(meta.get(METHOD_INV), dict) else {}
    if not fp or str(mark.get("rule") or "") == fp:
        return False
    inv_mod = _mod("investigation")
    had = inv_mod.open_one(bid) or {}
    db.merge_meta(bid, **{METHOD_INV: {"rule": fp, "at": time.time()}})
    if not _withdraw(b):
        return False
    cur = db.business(bid) or b
    _release(cur)
    cur = db.business(bid) or cur
    if not inv_mod.start(cur, why, kind=str(had.get("kind") or "")) and had.get("first_menu"):
        inv_mod._first_menu_goes_on(db.business(bid) or cur, WORDS["superseded"])
    return True


def _parked_on(b: dict, inv: dict | None) -> bool:
    """The business really waits on this investigation's question: it holds a first menu, or the business is at needs_user and that question is its open main one."""
    try:
        if not inv or inv.get("status") != "asked":
            return False
        if inv.get("first_menu"):
            return True
        cur = db.business(b["id"]) or b
        q = _mod("orchestrator").open_main_question(cur["id"]) or {}
        return cur.get("status") == "needs_user" and bool(inv.get("task_id")) and q.get("id") == inv.get("task_id")
    except Exception:
        return False


def _not_offered(b: dict, nxt: dict, pv: dict) -> None:
    bid = b["id"]
    try:
        said = {"from": str((_li(b) or {}).get("fingerprint") or ""), "to": line_items.fingerprint(nxt["to"]),
                "no": str(pv.get("no_offer") or "; ".join(pv.get("why") or []))}
        meta = (db.business(bid) or b).get("meta")
        last = meta.get(NOT_OFFERED) if isinstance(meta, dict) and isinstance(meta.get(NOT_OFFERED), dict) else {}
        if all(last.get(k) == v for k, v in said.items()):
            return
        events.emit("supervisor", WORDS["not_offered"].format(what=nxt.get("what"),
                                                              why_not="; ".join(pv.get("why") or [])),
                    business_id=bid)
        db.merge_meta(bid, **{NOT_OFFERED: {**said, "at": time.time()}})
    except Exception as e:
        _err(bid, "why another grouping is not offered could not be said", e)


def _take(b: dict, d: dict, why: str, *, kind: str, f: dict | None, first: bool, mode: str, halted: bool) -> str:
    bid = b["id"]
    nxt = d.get("next")
    if not nxt or mode == "low" or _handed_over(bid):
        return "none"
    state = _inv_state(b, nxt)
    if state == "busy":
        return "none"
    if nxt.get("to") is None:
        if not halted or state != "open":
            return "none"
        _reinvestigate(b, why)
        return "none"
    if line_items.fingerprint(nxt["to"]) in _failed(bid):
        return "none"
    if _page_thread():
        events.emit("supervisor", WORDS["no.page"], business_id=bid)
        return "none"
    pv = preview(b, nxt["to"])
    if isinstance(pv, dict) and pv.get("again"):
        if halted:
            return "none"
        n = _deferred[bid] = _deferred.get(bid, 0) + 1
        if n > PREVIEW_DEFERRALS:
            return "none"
        events.emit("supervisor", WORDS["deferred"].format(what=nxt.get("what")), business_id=bid)
        return "trial"
    _deferred.pop(bid, None)
    if isinstance(pv, dict) and pv.get("offer") is False:
        _not_offered(b, nxt, pv)
        return "none"
    if state == "open" and not _withdraw(b):
        return "none"
    b = db.business(bid) or b
    if mode == "auto" and isinstance(pv, dict) and pv.get("ok") is True:
        res = apply(b, nxt["to"], who_kind="app", who=BY, cause=CAUSE, evidence=why, preview=pv)
        if res.get("status") in ("applied", "pending"):
            events.emit("supervisor", WORDS["stepped"].format(why=why, what=nxt.get("what")), business_id=bid)
            if res["status"] == "applied":
                _tell(b, res)
            return "stepped"
        if res.get("status") == "unchanged":
            return "none"
    _ask(b, d, nxt, pv, why, kind, f, first)
    return "asked"


def step(b: dict, why: str, *, kind: str = "", f: dict | None = None, first: bool = False, mode: str = "") -> str:
    try:
        if not enabled() or not (b or {}).get("id"):
            return "none"
        b = db.business(b["id"]) or b
        mode = mode or _mode(b)
        if mode == "low":
            return "none"
        if on_trial(b):
            return "trial"
        d = due(b, f or _last_fit(b))
        if not d:
            return "none"
        return _take(b, d, d["words"], kind=kind, f=f, first=bool(first), mode=mode, halted=False)
    except Exception as e:
        _err((b or {}).get("id"), "the grouping step could not be taken", e)
        return "none"



def _evaluate(bid: str) -> None:
    try:
        b = db.business(bid)
        if not b or b.get("status") == "archived":
            return
        if _apply_pending(b):
            return
        if not enabled():
            return
        with _mod("orchestrator").measure_turn():
            b = db.business(bid) or b
            if b.get("status") == "archived":
                return
            mode = _mode(b)
            if on_trial(b):
                return
            ladder = _mod("risk_ladder")
            if ladder is not None and ladder.trial(b):
                return
            f = _last_fit(b)
            d = due(b, f)
        if not d:
            return
        inv_mod = _mod("investigation")
        inv = inv_mod.open_one(bid) if inv_mod is not None else None
        parked = _parked_on(b, inv)
        if mode == "low":
            if parked and not _handed_over(bid) and _inv_state(b, {"to": None}) == "open":
                _reinvestigate(b, d["words"])
            return
        if d["signal"] not in TICK_SIGNALS and not (inv and inv.get("status") == "asked"):
            return
        first = _first(b)
        orch = _mod("orchestrator")
        if first and b.get("status") == "running" and (orch.main_active(bid) or orch.deciding(bid)):
            return
        _take(b, d, d["words"], kind=str((inv or {}).get("kind") or ""), f=f, first=first, mode=mode,
              halted=parked)
    except Exception as e:
        _err(bid, "the grouping could not be looked at", e)


def _start(bid: str) -> None:
    with _lock:
        t = _workers.get(bid)
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_evaluate, args=(bid,), daemon=True, name=f"grouping-relax-{bid}")
        _workers[bid] = t
    t.start()


def tick(b: dict) -> None:
    """The app's clock (instrument.tick, risk.tick — guarded): at most once per `tick_every_s` a business, in a thread of its own."""
    try:
        bid = (b or {}).get("id")
        if not bid or b.get("status") == "archived":
            return
        meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
        kept = isinstance(meta.get(PENDING), dict)
        if not kept and not line_items.enabled():
            return
        now = time.time()
        every = float(_cal("tick_every_s", 900))
        with _lock:
            if now - _ticked.get(bid, 0.0) < every:
                return
            if len(_ticked) > 5000:
                _ticked.clear()
            _ticked[bid] = now
        if not kept and not _li(b):
            return
        _start(bid)
    except Exception as e:
        _err((b or {}).get("id"), "the grouping's tick failed", e)


def on_recorded(b: dict) -> None:
    """A line-items section was recorded or changed (instrument, guarded): looked at now, in a thread of its own — never waited for by the record."""
    try:
        bid = (b or {}).get("id")
        if not bid or not line_items.enabled():
            return
        with _lock:
            _ticked[bid] = time.time()
        _start(bid)
    except Exception as e:
        _err((b or {}).get("id"), "the new grouping record could not be looked at", e)



def _menus_since(bid: str, at: Any) -> int:
    r = db.q1("SELECT COUNT(*) n FROM menus WHERE business_id=? AND created_at>?", (bid, float(at or 0))) or {}
    return int(r.get("n") or 0)


def on_trial(b: dict) -> str:
    try:
        bid = (b or {}).get("id")
        if not bid or not line_items.enabled():
            return ""
        if bid in _applying:
            return WORDS["trial.rebuild"]
        if _open_question(bid):
            return WORDS["trial.question"]
        meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
        if isinstance(meta.get(PENDING), dict):
            return WORDS["trial.pending"]
        rows = [r for r in _rows(bid, 10) if not r.get("verdict")]
        if not rows:
            return ""
        if _change_active(b):
            return WORDS["trial.rebuild"]
        need = 3
        try:
            need = max(1, int(_mod("risk").CALIBRATION["ladder_trial_menus"]))
        except Exception:
            need = 3
        for r in rows:
            n = int((r.get("followed") or {}).get("menus") or 0)
            if r.get("direction") == "looser" and n < need and _menus_since(bid, r.get("at")) < need:
                return WORDS["trial.row"].format(n=n, of=need)
        return ""
    except Exception:
        return ""


def _undo_handled(bid: str, jid: int) -> bool:
    if db.q1("SELECT 1 FROM risk_journal WHERE business_id=? AND undo_of=? LIMIT 1", (bid, int(jid))):
        return True
    return bool(db.q1("SELECT 1 FROM risk_proposals WHERE business_id=? AND kind='undo' AND ref=? LIMIT 1",
                      (bid, f"{REF_UNDO}{int(jid)}")))


def _selected_since(bid: str, at: Any) -> bool:
    try:
        return bool(db.q1("SELECT 1 FROM fit_attempts WHERE business_id=? AND created_at>? AND outcome='selected' "
                          "LIMIT 1", (bid, float(at or 0))))
    except Exception:
        return True


def _undo_put_away(b: dict, why: str) -> list[int]:
    """The business's open GROUPING undo questions withdrawn as moot (a portfolio was selected under the new rule: it stands) — the question dismissed, its proposal `superseded`, no `declined` journal row."""
    risk = _mod("risk")
    bid = b["id"]
    done: list[int] = []
    for r in db.q("SELECT t.id tid, p.id pid, p.doc doc FROM tasks t JOIN risk_proposals p ON p.task_id=t.id WHERE "
                  "t.business_id=? AND t.list='question' AND t.category=? AND t.status='open' AND "
                  "COALESCE(t.ref,'') LIKE ? AND p.kind='undo' AND p.status='asked' ORDER BY t.id",
                  (bid, risk.CATEGORY, REF_UNDO + "%")):
        doc = r.get("doc")
        try:
            doc = json.loads(doc) if isinstance(doc, str) else (doc or {})
        except ValueError:
            doc = {}
        if not isinstance(doc, dict) or doc.get("lever") != LEVER:
            continue
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'", (db.now(), r["tid"]))
        db.x("UPDATE risk_proposals SET status='superseded', answer=?, decided_at=? WHERE id=? AND status='asked'",
             (str(why)[:400], time.time(), r["pid"]))
        done.append(int(r["tid"]))
    if done:
        risk._q_sync(bid)
        events.emit("supervisor", "the question about going back to the grouping before (#" + ", #".join(
            str(t) for t in done) + f") is withdrawn — {why}", business_id=bid)
        events.state(bid, "tasks")
    return done


def on_menu(b: dict, *, selected: bool) -> None:
    try:
        bid = (b or {}).get("id")
        if not bid or not enabled():
            return
        if selected:
            _undo_put_away(b, WORDS["undo_moot"])
            return
        built = _built_fp(b)
        risk = _mod("risk")
        for r in _rows(bid, 20):
            if r.get("verdict") != "did_not_help" or r.get("direction") != "looser" or not built \
                    or str(r.get("to") or "") != built or _undo_handled(bid, r["id"]) \
                    or _selected_since(bid, r.get("at")):
                continue
            before = (r.get("preview") or {}).get("_before")
            if not isinstance(before, dict) or not before:
                continue
            what = str((r.get("preview") or {}).get("_what") or r.get("evidence") or "")
            n = int((r.get("followed") or {}).get("empty") or 0)
            risk.offer(db.business(bid) or b, kind="undo", ref=f"{REF_UNDO}{int(r['id'])}",
                       title=WORDS["undo_title"].format(name=b.get("name") or bid),
                       body=WORDS["undo_body"].format(what=what[:1].upper() + what[1:], n=n, undo=WORDS["undo_opt"],
                                                      keep=WORDS["undo_keep"]),
                       options=[{"label": WORDS["undo_opt"], "action": "regroup_undo", "journal_id": int(r["id"])},
                                {"label": WORDS["undo_keep"], "action": "keep"}],
                       doc={"why": what, "journal_id": int(r["id"]), "lever": LEVER})
            return
    except Exception as e:
        _err((b or {}).get("id"), "the grouping step could not be judged", e)



def on_answer(b: dict, proposal: dict, option: dict, task: dict) -> bool:
    action = (option or {}).get("action")
    if action not in ("regroup", "regroup_undo"):
        return False
    from . import caller
    who = (task or {}).get("answered_by") or caller.MEMBER
    doc = (proposal or {}).get("doc") or {}
    cur = db.business(b["id"]) or b
    if action == "regroup":
        new = option.get("line_items")
        if not isinstance(new, dict) or not new:
            raise RuntimeError(WORDS["unavailable"])
        now_fp = str((_li(cur) or {}).get("fingerprint") or "")
        if doc.get("frm") and now_fp and now_fp != str(doc["frm"]):
            raise RuntimeError(WORDS["changed_since"])
        res = apply(cur, new, who_kind="member", who=who, cause=str(option.get("cause") or CAUSE),
                    evidence=str(doc.get("why") or "")[:400],
                    preview=option.get("preview") if isinstance(option.get("preview"), dict) else None)
    else:
        row = _mod("risk_journal").get(option.get("journal_id"))
        before = ((row or {}).get("preview") or {}).get("_before")
        if not row or row.get("business_id") != cur["id"] or not isinstance(before, dict) or not before:
            raise RuntimeError(WORDS["undo_gone"])
        if row.get("verdict") == "undone":
            return True
        if _selected_since(cur["id"], row.get("at")):
            raise RuntimeError(WORDS["selected_since"])
        to = str(row.get("to") or "")
        built, now_fp = _built_fp(cur), str((_li(cur) or {}).get("fingerprint") or "")
        if (built and built != to) or (now_fp and now_fp != to):
            raise RuntimeError(WORDS["changed_since"])
        back = copy.deepcopy(before)
        back.pop("relaxed", None)
        res = apply(cur, back, who_kind="member", who=who, cause="undo", evidence=f"undo of change #{row['id']}",
                    undo_of=int(row["id"]))
    if res.get("status") == "invalid":
        raise RuntimeError("; ".join(res.get("errors") or []) or WORDS["unavailable"])
    if res.get("status") == "applied":
        _tell(cur, res)
    return True


def declined(b: dict, proposal: dict, who: str) -> None:
    try:
        doc = (proposal or {}).get("doc") or {}
        if doc.get("lever") != LEVER or not doc.get("to"):
            return
        risk = _mod("risk")
        _journal(b, str(doc.get("frm") or ""), str(doc["to"]), direction="looser", who_kind=risk._kind_of(who),
                 who=who, cause=CAUSE, evidence=str(doc.get("what") or "")[:400], verdict="declined")
    except Exception as e:
        _err((b or {}).get("id"), "the declined grouping could not be journalled", e)



def facts(b: dict) -> dict:
    out = {"enabled": False, "due": False, "signal": "", "next": None, "current": "", "failed": []}
    try:
        if not enabled() or not (b or {}).get("id"):
            return out
        out["enabled"] = True
        out["current"] = str((_li(b) or {}).get("fingerprint") or "")
        out["failed"] = sorted(_failed(b["id"]))[:50]
        d = due(b, _last_fit(b))
        if d:
            nxt = d.get("next")
            out.update(due=True, signal=d["signal"],
                       next={"kind": nxt.get("kind"), "what": nxt.get("what")} if nxt else None)
    except Exception:
        pass
    return out


def hint(b: dict) -> str:
    try:
        d = due(b, _last_fit(b))
        if not d:
            return ""
        nxt = d.get("next")
        said = WORDS["hint.next"].format(what=nxt["what"]) if nxt and nxt.get("to") is not None \
            else WORDS["hint.method"]
        return WORDS["hint"].format(why=d["words"], next=said)
    except Exception:
        return ""


def relaxations(bid: str, n: int = 8) -> dict:
    try:
        risk = _mod("risk")
        rows = [r for r in _rows(str(bid), 100) if r.get("verdict") not in ("declined", "refused")]
        out = []
        for r in rows[:max(1, int(n or 8))]:
            pv = r.get("preview") or {}
            out.append({"at": r.get("at") or 0, "what": str(pv.get("_what") or r.get("evidence") or ""),
                        "by": risk.who_words(r.get("who_kind"), r.get("who")),
                        "verdict": risk.WORDS_UI.get("verdict." + (r.get("verdict") or "open"), "")})
        return {"tried": len(rows), "rows": out}
    except Exception:
        return {"tried": 0, "rows": []}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    """The state review's rows (risk.review): an answer kept for more than a day; a grouping row open for ROW_STALE_S with no menu to judge it on."""
    out: list[dict] = []
    try:
        bid = b["id"]
        meta = b.get("meta") if isinstance(b.get("meta"), dict) else {}
        p = meta.get(PENDING)
        if isinstance(p, dict) and now - float(p.get("at") or now) > PENDING_STALE_S:
            out.append({"check": "risk_grouping_pending", "problem": WORDS["review_pending"].format(
                hours=int((now - float(p["at"])) // 3600)), "evidence": str(p.get("what") or "")[:200],
                "fix": "report only: it is applied when the change under way ends", "applied": False})
        for r in _rows(bid, 10):
            f = r.get("followed") or {}
            if not r.get("verdict") and not int(f.get("menus") or 0) \
                    and now - float(r.get("at") or now) > ROW_STALE_S:
                out.append({"check": "risk_grouping_stale", "problem": WORDS["review_stale"].format(
                    days=int((now - float(r["at"])) // 86400)), "evidence": f"journal row {r['id']}",
                    "fix": "report only: the step is judged on the next menus P34 answers", "applied": False})
                break
    except Exception:
        pass
    return out
