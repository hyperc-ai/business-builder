from __future__ import annotations

import hashlib
import json
import logging
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from . import config, db, line_items

try:
    from fastapi import APIRouter, Body, HTTPException, Request
except Exception:
    APIRouter = Body = HTTPException = Request = None

_log = logging.getLogger(__name__)

CODES = ("menus.grouping_not_applied", "menus.grouping_mismatch", "menus.grouping_stale",
         "menus.grouping_not_followed", "sales.grouping_conservation", "menus.grouping_unsupported")
NOT_APPLIED, MISMATCH, STALE, NOT_FOLLOWED, CONSERVATION, UNSUPPORTED = CODES
CHECK_NAME = "Same grouping on menus and sales"
SHAPE_NAME = "Lines offer more than one unit"
TABLES = ("menus", "current_menu", "sales")
TABLE_WORDS = {"menus": "historical menus", "current_menu": "current menu", "sales": "sales"}
SHAPE_KEYS = ("deals", "single_option_deals", "single_share", "max_options", "duplicates", "lines_per_menu_min",
              "lines_per_menu_median")
EXTRA_COLS = {"menus": (), "current_menu": ("menu",), "sales": ("qty",)}
KIT = line_items.KIT_FILE
EPS = 1e-6
DEEP_EXAMPLES = 3
DEEP_THREAD = True
DEEP_RETRY_S = 600.0
DEEP_EMBED_TIMEOUT_S = 900.0
CHECKED = ("single_unit", "product_id", "features", "embedding")
ENTRY_KEYS = ("fingerprint", "instrument_seq", "file", "rows", "lines", "members", "menus", "single_lines",
              "ungroupable", "new_lines", "lines_per_menu_min", "lines_per_menu_median", "raw_sales", "raw_units",
              "tape_units", "assigned", "unassigned", "distinct_sale_events", "rows_per_event", "saturated_share",
              "fingerprints", "cost_spread_p90", "mean_score", "p90_score")

WORDS = {
    "rebuild": "rebuild all three tables with {kit} (the same calls for the historical menus, the current menu and "
               "the sales, each finished with its record() call)",
    "pass": "the historical menus, the current menu and the sales were built with one rule: {rule}",
    "pass_single": "every item is its own line ({rule}): nothing to group",
    "skip": "not checked while the instrument change rebuilds the tables — they are between two grouping rules",
    "not_applied_all": "The tables were not built with the grouping rule of the Instrument tab ({rule}): {rebuild}.",
    "not_applied": "The {tables} {were} not built with the grouping rule of the Instrument tab ({rule}): {rebuild}.",
    "mismatch_sales": "The sales were grouped by another rule than the menus (menus: {menus}; sales: {sales}): "
                      "{rebuild} — the instrument's rule is {rule}.",
    "mismatch": "The tables were grouped by another rule than the instrument's ({parts}): {rebuild} — the "
                "instrument's rule is {rule}.",
    "mismatch_menus": "The historical menus were built under more than one grouping rule ({parts}): every menu, the "
                      "current menu and the sales must follow one rule — {rebuild}; the instrument's rule is {rule}.",
    "stale_rows": "The {table} table was rewritten after it was grouped ({now:,} rows now, {then:,} when the rule "
                  "was applied): write the tables only through {kit} and finish with record(), so the rule is proven "
                  "on what P34 is sent.",
    "stale_keys": "The {table} table was rewritten after it was grouped (its keys or quantities are not the ones the "
                  "rule produced): write the tables only through {kit} and finish with record(), so the rule is "
                  "proven on what P34 is sent.",
    "stray": "{n:,} sales keys are no key of the historical menus or the current menu: the sales must be grouped by "
             "the same rule as the menus ({rule}) — {rebuild}.",
    "repeated": "{n:,} rows of the {table} table repeat a (menu, key, qty): every quantity option of a line is one "
                "row — {rebuild}.",
    "lines": "The {table} table holds {now:,} lines, the rule produced {then:,}: {rebuild}.",
    "deep": "The items behind the lines do not follow the rule ({rule}): {found} — {rebuild}.",
    "conservation": "The sales tape counts more units than were sold ({taped} taped, {raw} sold): a sale was counted "
                    "more than once — rebuild the sales with {kit} (tape(), then record()).",
    "conservation_menu": "One menu's sales tape counts {taped} units, more than the {raw} units sold in all: a sale "
                         "was counted more than once — rebuild the sales with {kit} (tape(), then record()).",
    "unsupported": "{why}: the app cannot check the tables against this rule ({rule}).",
    "unsupported_default": "This grouping rule is not supported yet",
    "earlier_rule": "an earlier rule",
    "no_rule": "no rule",
    "shape_warn": "{n:,} of {m:,} lines can only be bought as one unit — P34 cannot learn order sizes from them",
    "shape_pass": "{n:,} of {m:,} lines offer two or more quantities",
    "deep_no_members": "the {table} table has no record of the items behind its lines",
    "deep_keys": "{n:,} keys of the {table} table have no items behind them (e.g. {eg})",
    "deep_line": "{n:,} items of the {table} sit on another line than the rule gives (e.g. {eg})",
    "deep_key": "{n:,} items of the {table} carry a key that is not their line's (e.g. {eg})",
    "deep_score": "{n:,} items of the {table} differ from their line by more than the limit {limit} (e.g. {eg})",
    "deep_anchor": "{n:,} items of the {table} sit on a line that is not on file (e.g. {eg})",
    "deep_anchors_rule": "the lines' anchors on file were built under another grouping rule than the tables",
    "deep_sale_line": "{n:,} taped sales sit on another line than the rule gives (e.g. sale {eg})",
    "deep_sale_key": "{n:,} taped sales carry a key that is not their line's (e.g. sale {eg})",
    "deep_units": "menu {menu}: the sales table counts {now} units, the rule taped {then}",
    "deep_distance": "{n:,} items of the {table} lie further from their line's first item than the limit {limit} "
                     "(e.g. {eg})",
    "deep_vectors": "{n:,} items of the {table} have no stored vector in the store `{store}` (e.g. {eg})",
    "deep_early": "{n:,} items of the {table} sit on a line first seen on a later menu than their own (e.g. {eg}): "
                  "the lines were built out of the menus' order",
    "deep_no_text": "the items of the {table} carry neither the text the rule reads nor its key",
    "deep_sale_distance": "{n:,} taped sales lie further from their line's first item than the limit {limit} "
                          "(e.g. sale {eg})",
    "deep_sale_vectors": "{n:,} taped sales have no stored vector in the store `{store}` (e.g. sale {eg})",
    "deep_sale_no_text": "the taped sales carry no text the rule reads",
    "deep_anchor_vectors": "{n:,} of the lines' first items have no stored vector in the store `{store}` (e.g. {eg})",
    "deep_anchors_pin": "the lines' anchors on file were built from other stored vectors ({have}) than the rule "
                        "names ({want})",
    "deep_store_missing": "the store `{store}` the rule reads its vectors from cannot be read ({why})",
    "deep_store_pin": "the store `{store}` is not the one the rule was recorded with (the store is {have}; the rule "
                      "names {want})",
    "no_pin": "none",
    "deep_pending": "the items behind the lines are being re-checked against the rule ({rule}) — a moment",
    "deep_unchecked": "the items behind the lines could not be re-checked against the rule ({rule}) — {why}; the "
                      "check runs again shortly",
}

_lock = threading.Lock()
_deep: dict[str, tuple[str, dict]] = {}
_deep_running: set[str] = set()
_deep_failed: dict[str, float] = {}
_deep_gate = threading.Lock()
DEEP_GATE_WAIT_S = 30.0
DEEP_GATE_WAIT_THREAD_S = 900.0
_histories: dict[str, dict] = {}
_sales: dict[str, dict] = {}
STREAM_ROWS = 65_536



def _bid(b: Any) -> str:
    return str(b.get("id") or "") if isinstance(b, dict) else (b if isinstance(b, str) else "")


def _business(b: Any) -> dict | None:
    if isinstance(b, dict):
        return b
    try:
        return db.business(b) if isinstance(b, str) and b else None
    except Exception:
        return None


def _record(b: Any) -> dict | None:
    """The line items of the version the market is BUILT for ({section, fingerprint, …}) — None when the business has none, or the instrument cannot say (ImportError, AttributeError, anything else)."""
    try:
        from . import instrument
        fn = getattr(instrument, "line_items_of", None)
        rec = fn(b, built=True) if fn is not None else None
    except Exception:
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("section"), dict) or not rec["section"]:
        return None
    return rec


def _change_active(b: Any) -> bool:
    try:
        from . import instrument
        fn = getattr(instrument, "line_change_active", None)
        return bool(fn(b)) if fn is not None else False
    except Exception:
        return False


def _required(b: Any) -> bool:
    try:
        from . import instrument
        fn = getattr(instrument, "line_items_required", None)
        row = _business(b)
        return bool(fn(row)) if fn is not None and row else False
    except Exception:
        return False


def _applied(rec: dict | None, man: Any) -> bool:
    try:
        return man is not None or bool((rec or {}).get("applied"))
    except Exception:
        return False


def enforced(b: Any, folder: Any = None) -> bool:
    """A departure from the rule REFUSES (rather than warns) for this business: it must have the record (a new business in setup), or its rule is applied (`_applied`)."""
    try:
        if not line_items.enabled():
            return False
        if _required(b):
            return True
        rec = _record(b)
        if rec is None:
            return False
        row = _business(b)
        folder = folder if folder is not None else (row or {}).get("folder")
        return _applied(rec, line_items.read_manifest(folder) if folder else None)
    except Exception:
        return False


def built_fingerprint(b: Any) -> str:
    try:
        if not line_items.enabled():
            return ""
        rec = _record(b)
        if not rec:
            return ""
        return str(rec.get("fingerprint") or line_items.fingerprint(rec["section"]) or "")
    except Exception:
        return ""


def _rule_words(b: Any, fp: str, built: dict[str, str]) -> str:
    if not fp:
        return WORDS["no_rule"]
    if fp in built:
        return built[fp]
    try:
        rows = db.q("SELECT line_items FROM instrument_versions WHERE business_id=? AND line_items!='' "
                    "ORDER BY id DESC LIMIT 60", (_bid(b),))
        for r in rows:
            li = json.loads(r["line_items"])
            if line_items.fingerprint(li) == fp:
                words = line_items.summary(li)
                if words:
                    built[fp] = words
                    return words
    except Exception:
        pass
    return WORDS["earlier_rule"]



def _table_path(folder: Any, name: str) -> pathlib.Path | None:
    d = pathlib.Path(folder) / "data"
    for ext in (".parquet", ".csv", ".jsonl", ".json"):
        p = d / f"{name}{ext}"
        if p.exists():
            return p
    return None


def has_manifest(folder: Any) -> bool:
    try:
        return (pathlib.Path(folder) / line_items.MANIFEST_FILE).is_file()
    except Exception:
        return False


def shape(frames: dict | None) -> dict:
    try:
        if not isinstance(frames, dict):
            return {}
        if isinstance(frames.get("grouping_shape"), dict):
            return dict(frames["grouping_shape"])
        hist = frames.get("hist")
        if hist is None:
            hist = frames.get("menus")
        if hist is None or not hasattr(hist, "columns") or not len(hist):
            return {}
        if not {"menu", "key"} <= set(hist.columns):
            return {}
        count = ShapeCount()
        count.close(hist)
        return count.totals()
    except Exception as e:
        _log.warning("grouping check: the history's shape could not be counted (%s)", e)
        return {}


class ShapeCount:

    def __init__(self) -> None:
        self.deals = self.single = self.most = self.duplicates = 0
        self.per_menu: list = []
        self.menus: list = []
        self.held = self.checked = 0
        self.open: list = []
        self.last: Any = None
        self.split = False

    def close(self, hist: Any) -> Any:
        """Count complete menus (a row without a menu or a key is no deal's) → their ids, an Index (None: none)."""
        grp = hist.groupby(["menu", "key"], sort=False)
        size = grp.size()
        if not len(size):
            return None
        opts = grp["qty"].nunique(dropna=False) if "qty" in hist.columns else size
        self.deals += int(len(opts))
        self.single += int((opts <= 1).sum())
        self.most = max(self.most, int(opts.max()))
        self.duplicates += int((size - opts).clip(lower=0).sum())
        per = opts.groupby(level=0, sort=False).size()
        self.per_menu.append(per.to_numpy())
        return per.index

    def _close(self, parts: list) -> None:
        import pandas as pd
        from . import p34
        ids = self.close(pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0])
        if ids is not None:
            self.menus.append(p34._hashes(ids))
            self.held += len(ids)

    def _look(self) -> None:
        np = _np()
        self.checked = self.held
        self.split = bool(self.menus) and len(np.unique(np.concatenate(self.menus))) != self.held

    def add(self, f: Any) -> bool:
        """A batch of historical rows."""
        f = f[f["menu"].notna() & f["key"].notna()]
        if not len(f):
            return True
        last = f["menu"].iloc[-1]
        ends = (f["menu"] == last).to_numpy()
        done: list = []
        if self.open and last != self.last:
            done, self.open = self.open, []
        if not ends.all():
            done = [*done, f[~ends]]
        if done:
            self._close(done)
            if self.held > 2 * self.checked:
                self._look()
        self.open.append(f[ends])
        self.last = last
        return not self.split

    def result(self) -> dict | None:
        """The history's shape ({}: no deal) — None when the rows of a menu were not in one place."""
        if self.open and not self.split:
            self._close(self.open)
            self.open = []
            self._look()
        return None if self.split else self.totals()

    def totals(self) -> dict:
        if not self.deals:
            return {}
        np = _np()
        per = np.concatenate(self.per_menu)
        return {"deals": self.deals, "single_option_deals": self.single,
                "single_share": round(self.single / self.deals, 6), "max_options": self.most,
                "duplicates": self.duplicates, "lines_per_menu_min": int(per.min()),
                "lines_per_menu_median": float(np.median(per))}


def _np() -> Any:
    import numpy
    return numpy


def _key_hashes(col: Any) -> Any:
    from . import p34
    return _np().unique(p34._hashes(col.astype(str).unique()))


def _is_in(hashes: Any, among: Any) -> Any:
    """Which of `hashes` are in `among` (sorted, _key_hashes)."""
    np = _np()
    if not len(among) or not len(hashes):
        return np.zeros(len(hashes), dtype=bool)
    return among[np.minimum(np.searchsorted(among, hashes), len(among) - 1)] == hashes


def _merged(parts: list) -> Any:
    """The sorted hashes of several _key_hashes together."""
    np = _np()
    return np.unique(np.concatenate(parts)) if parts else np.empty(0, dtype="uint64")


def _more(a: float, b: float) -> bool:
    return a - b > max(EPS, 1e-13 * max(abs(a), abs(b)))


def _menu_part(keys: Any) -> Any:
    return keys.str.replace(r"(?s)^.*@", "", n=1, regex=True)


def _keys_hash(df: Any, table: str) -> str | None:
    try:
        kit = line_items.kit_module()
        if len(df) > STREAM_ROWS:
            return str(kit.keys_hash_batches((df,), table, scratch=sort_dir()))
        return str(kit.keys_hash(df, table))
    except Exception:
        return None


def sort_dir() -> pathlib.Path:
    d = config.HOME / "sorts"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def clear_sorts() -> None:
    import shutil
    shutil.rmtree(config.HOME / "sorts", ignore_errors=True)


def _whole_menus(menus: Any) -> Any:
    import pandas as pd
    held: list = []
    rows = 0
    for df in menus:
        held.append(df)
        rows += len(df)
        if rows >= STREAM_ROWS:
            yield pd.concat(held, ignore_index=True) if len(held) > 1 else held[0]
            held, rows = [], 0
    if held:
        yield pd.concat(held, ignore_index=True) if len(held) > 1 else held[0]


def _counts_sig(file: tuple | None, rows: int, manifest: dict | None, table: str = "menus") -> tuple[tuple, bool]:
    """(what a table's counts on file depend on: the file, the kit, and whether its keys are hashed — that last)."""
    e = ((manifest or {}).get("tables") or {}).get(table)
    hashed = isinstance(e, dict) and e.get("rows") == rows
    return (file, hashed, line_items.KIT_SRC.stat().st_mtime_ns), hashed


def _sales_keys(frames: dict, sales: dict | None) -> Any:
    df = frames.get("sales")
    if sales is not None:
        return sales["keys"]
    return _key_hashes(df["key"]) if df is not None and "key" in df else _np().empty(0, dtype="uint64")


def _keep_history(path: pathlib.Path, sig: tuple, fact: dict, totals: dict, sales_sig: tuple | None, lost: Any) -> None:
    from . import p34
    if sig[0] is None or p34.file_sig(path) != sig[0]:
        return
    with _lock:
        if len(_histories) > 500:
            _histories.clear()
        _histories[str(path)] = {"sig": sig, "fact": dict(fact), "shape": dict(totals), "sales": sales_sig,
                                 "lost": lost}


def sales_counts(path: Any, manifest: dict | None) -> dict | None:
    import pandas as pd
    import pyarrow.parquet as pq
    from . import p34
    if not path or path.suffix != ".parquet":
        return None
    file = p34.file_sig(path)
    with pq.ParquetFile(path) as pf:
        rows, names = pf.metadata.num_rows, set(pf.schema_arrow.names)
    if rows <= STREAM_ROWS or not {"key", "qty"} <= names:
        return None
    sig, hashed = _counts_sig(file, rows, manifest, "sales")
    with _lock:
        kept = _sales.get(str(path))
    if file is not None and kept and kept["sig"] == sig:
        return kept
    keys: list = []
    menus: list = []
    seen = [0]
    units = [0.0]

    def batches():
        keys.clear()
        menus.clear()
        seen[0], units[0] = 0, 0.0
        for f in p34.iter_frames(path, STREAM_ROWS, columns=(*p34.MEASURE_COLS["sales"], *EXTRA_COLS["sales"])):
            seen[0] += len(f)
            k = f["key"].astype(str)
            q = pd.to_numeric(f["qty"], errors="coerce").fillna(0.0)
            units[0] += float(q.sum())
            keys.append(_key_hashes(k))
            menus.append(q.groupby(_menu_part(k), sort=False).sum())
            if len(keys) >= 32:
                keys[:] = [_merged(keys)]
                menus[:] = [pd.concat(menus).groupby(level=0, sort=False).sum()]
            yield f

    digest = None
    try:
        if hashed:
            digest = line_items.kit_module().keys_hash_batches(batches(), "sales", scratch=sort_dir())
    except Exception as e:
        _log.warning("grouping check: the sales' keys could not be hashed (%s)", e)
    if digest is None:
        for _ in batches():
            pass
    if seen[0] != rows:
        raise ValueError("the sales changed while measuring")
    per = pd.concat(menus).groupby(level=0, sort=False).sum()
    every = _merged(keys)
    out = {"sig": sig, "keys": every, "fact": {
        "rows": rows, "keys_hash": digest, "lines": len(every), "duplicates": None, "stray_keys": None,
        "units": units[0], "menu_units_max": float(per.max()) if len(per) else 0.0}}
    if file is not None and p34.file_sig(path) == file and (digest is not None or not hashed):
        with _lock:
            if len(_sales) > 500:
                _sales.clear()
            _sales[str(path)] = out
    return out


def parquet_history(path, frames, manifest, scratch=None, sales_sig=None, sales=None):
    """Independently verify ordered Parquet histories, keeping only a complete menu and the hashes of the sales' keys."""
    import pyarrow.parquet as pq
    from . import line_items, p34
    np = _np()
    if not path or path.suffix != ".parquet":
        return None
    kit = line_items.kit_module()
    file = p34.file_sig(path)
    with pq.ParquetFile(path) as pf:
        rows = pf.metadata.num_rows
        if rows <= STREAM_ROWS or not {"menu", "T", "key", "qty"} <= set(pf.schema_arrow.names):
            return None
    wanted = _sales_keys(frames, sales)
    sig, hashed = _counts_sig(file, rows, manifest)
    with _lock:
        kept = _histories.get(str(path))
    if file is None or not kept or kept["sig"] != sig:
        kept = None
    if kept and sales_sig is not None and kept["sales"] == sales_sig:
        result = measured(frames, manifest, history_lost=kept["lost"], sales=sales)
        result["menus"] = dict(kept["fact"])
        return result, dict(kept["shape"])
    found = np.zeros(len(wanted), dtype=bool)

    def match(keys) -> None:
        if len(wanted):
            h = _key_hashes(keys)
            i = np.minimum(np.searchsorted(wanted, h), len(wanted) - 1)
            found[i[wanted[i] == h]] = True

    if kept:
        fact, totals = dict(kept["fact"]), dict(kept["shape"])
        if len(wanted):
            for f in p34.iter_frames(path, STREAM_ROWS, columns=("key",)):
                match(f["key"])
                if found.all():
                    break
    else:
        fact = {"rows": 0, "keys_hash": None, "lines": 0, "duplicates": 0}
        count = ShapeCount()

        def chunks():
            for df in _whole_menus(kit.iter_menus(path, columns=["T", "menu", "key", "qty"], max_bytes=256 << 20)):
                fact["rows"] += len(df)
                fact["duplicates"] += int(df.duplicated(["menu", "key", "qty"]).sum())
                fact["lines"] += int((~df.duplicated(["menu", "key"])).sum())
                match(df["key"])
                count.close(df[~((df["T"] == 0) & (df["menu"] == 0))])
                yield df

        try:
            if hashed:
                fact["keys_hash"] = kit.keys_hash_batches(chunks(), scratch=scratch)
            else:
                for _ in chunks():
                    pass
        except kit.GroupingError:
            return None
        if fact["rows"] != rows:
            raise ValueError("history changed while measuring")
        totals = count.totals()
    lost = wanted[~found]
    _keep_history(path, sig, fact, totals, sales_sig, lost)
    result = measured(frames, manifest, history_lost=lost, sales=sales)
    result["menus"] = fact
    return result, totals


def measured(frames: dict | None, manifest: dict | None = None, *, history_lost: Any = None,
             sales: dict | None = None) -> dict:
    """{table: {rows, keys_hash, lines, duplicates[, stray_keys, units, menu_units_max]}} of the three tables as they are now."""
    out: dict[str, dict] = {}
    if not isinstance(frames, dict):
        return out
    entries = (manifest or {}).get("tables") if isinstance(manifest, dict) else None
    entries = entries if isinstance(entries, dict) else {}
    keys: list | None = []
    for t in ("menus", "current_menu"):
        df = frames.get(t)
        if df is None or not hasattr(df, "columns"):
            continue
        try:
            cols = set(df.columns)
            fact: dict[str, Any] = {"rows": int(len(df)), "keys_hash": None, "lines": None, "duplicates": None}
            if "key" in cols:
                by = ["menu", "key"] if "menu" in cols else ["key"]
                fact["lines"] = int(len(df.drop_duplicates(by)))
                if "qty" in cols:
                    fact["duplicates"] = int(df.duplicated([*by, "qty"]).sum())
                if keys is not None:
                    keys.append(_key_hashes(df["key"]))
            else:
                keys = None
            e = entries.get(t)
            if isinstance(e, dict) and e.get("rows") == fact["rows"]:
                fact["keys_hash"] = _keys_hash(df, t)
            out[t] = fact
        except Exception as e:
            _log.warning("grouping check: the %s table could not be counted (%s)", t, e)
            keys = None
    if sales is not None:
        out["sales"] = dict(sales["fact"])
        if keys is not None and ("menus" in out or "current_menu" in out or history_lost is not None):
            lost = sales["keys"] if history_lost is None else history_lost
            out["sales"]["stray_keys"] = int((~_is_in(lost, _merged(keys))).sum())
        return out
    df = frames.get("sales")
    if df is not None and hasattr(df, "columns"):
        try:
            import pandas as pd
            cols = set(df.columns)
            fact = {"rows": int(len(df)), "keys_hash": None, "lines": None, "duplicates": None, "stray_keys": None,
                    "units": None, "menu_units_max": None}
            if "key" in cols:
                k = df["key"].astype(str)
                uniq = k.unique()
                fact["lines"] = len(uniq)
                if keys is not None and ("menus" in out or "current_menu" in out or history_lost is not None):
                    lost = _key_hashes(k) if history_lost is None else history_lost
                    fact["stray_keys"] = int((~_is_in(lost, _merged(keys))).sum())
                if "qty" in cols:
                    q = pd.to_numeric(df["qty"], errors="coerce").fillna(0.0)
                    fact["units"] = float(q.sum())
                    if len(df):
                        per = q.groupby(_menu_part(k), sort=False).sum()
                        fact["menu_units_max"] = float(per.max()) if len(per) else 0.0
            e = entries.get("sales")
            if isinstance(e, dict) and e.get("rows") == fact["rows"]:
                fact["keys_hash"] = _keys_hash(df, "sales")
            out["sales"] = fact
        except Exception as e:
            _log.warning("grouping check: the sales table could not be counted (%s)", e)
    return out


def read_grouping(folder, manifest):
    from . import p34
    frames = {}
    menus = p34.table_path(folder, "menus")
    menus_sig, sales_sig = p34.file_sig(menus), p34.file_sig(p34.table_path(folder, "sales")) or ("none",)
    streamable, sales = False, None
    if menus and menus.suffix == ".parquet":
        import pyarrow.parquet as pq
        with pq.ParquetFile(menus) as pf:
            streamable = pf.metadata.num_rows > STREAM_ROWS
    for table in (("current_menu", "sales", "menus") if streamable else TABLES):
        path = p34.table_path(folder, table)
        if table == "menus" and streamable:
            stream = parquet_history(path, frames, manifest, scratch=sort_dir(), sales_sig=sales_sig, sales=sales)
            if stream is not None:
                return stream
        cols = (*p34.MEASURE_COLS[table], *EXTRA_COLS[table])
        if p34.eager_refusal(path, cols):
            return {}, None
        if table == "sales":
            try:
                sales = sales_counts(path, manifest)
            except Exception as e:
                _log.warning("grouping check: the sales table could not be read (%s)", e)
                frames[table], sales_sig = None, None
                continue
            if sales is not None:
                continue
        frames[table] = p34.read_columns(path, cols) if path else None
        if table == "sales" and path and frames[table] is None:
            sales_sig = None
    hist = frames.get("menus")
    if hist is not None and {"T", "menu"} <= set(hist.columns):
        hist = hist[~((hist["T"] == 0) & (hist["menu"] == 0))]
    facts, counted = measured(frames, manifest, sales=sales), shape({"hist": hist})
    if streamable and counted and "menus" in facts and {"T", "menu", "key", "qty"} <= set(frames["menus"]):
        wanted = _sales_keys(frames, sales)
        _keep_history(menus, _counts_sig(menus_sig, len(frames["menus"]), manifest)[0], facts["menus"], counted,
                      sales_sig, wanted[~_is_in(wanted, _key_hashes(frames["menus"]["key"]))])
    return facts, counted


def _read_facts(folder: Any, manifest: dict | None) -> dict:
    try:
        from . import p34
        return read_grouping(folder, manifest)[0]
    except Exception as e:
        _log.warning("grouping check: the tables could not be read (%s)", e)
        return {}



def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _plain(v: Any) -> str:
    f = _num(v)
    if f is None:
        return "?"
    return f"{int(f):,}" if float(f).is_integer() else f"{f:,.2f}"


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def check(b: Any, folder: Any, frames: dict | None = None, *, wait: bool = False) -> dict | None:
    """The intake check of the business `b` (its row, or its id) on the tables in `folder`."""
    try:
        return _check(b, folder, frames, TABLES, wait=wait)
    except Exception as e:
        _log.warning("grouping check: not checked for %s (%s: %s)", _bid(b), type(e).__name__, e)
        return None


def menu_refusal(b: Any, folder: Any, frames: dict | None = None) -> dict | None:
    try:
        res = _check(b, folder, frames, ("current_menu",))
    except Exception as e:
        _log.warning("grouping check: the current menu was not checked for %s (%s: %s)", _bid(b),
                     type(e).__name__, e)
        res = None
    if res and res.get("state") == "fail":
        return {"code": res["code"], "detail": res["detail"]}
    return reference_refusal(b, folder)


def _check(b: Any, folder: Any, frames: dict | None, only: tuple, wait: bool = False) -> dict | None:
    if not line_items.enabled():
        return None
    rec = _record(b)
    if rec is None:
        return None
    section = rec["section"]
    fp = str(rec.get("fingerprint") or line_items.fingerprint(section) or "")
    rule = line_items.summary(section) or WORDS["no_rule"]
    words = {fp: rule}
    kit = KIT
    rebuild = WORDS["rebuild"].format(kit=kit)
    out: dict[str, Any] = {"state": "pass", "code": "", "detail": "", "fingerprint": fp, "tables": {},
                           "shape": shape(frames) if isinstance(frames, dict) else {}, "rule": rule,
                           "required": False, "hard": False, "found": [], "deep": ""}
    if _change_active(b):
        out.update(state="skip", detail=WORDS["skip"])
        return out
    required = out["required"] = _required(b)
    man = line_items.read_manifest(folder)
    hard = out["hard"] = bool(required or _applied(rec, man))
    soft = "fail" if hard else "warn"
    found: list[dict] = out["found"]

    def add(code: str, state: str, detail: str) -> None:
        found.append({"code": code, "state": state, "detail": detail})

    g = section.get("grouping") or {}
    method = g.get("method") or ""
    mode = (section.get("bundling") or {}).get("mode") or "none"
    if method not in CHECKED or mode != "none":
        why = ""
        try:
            why = str((line_items.support(section) or {}).get("why") or "")
        except Exception:
            pass
        add(UNSUPPORTED, "warn", WORDS["unsupported"].format(why=why or WORDS["unsupported_default"], rule=rule))
        return _close(out)
    entries = (man or {}).get("tables")
    entries = entries if isinstance(entries, dict) else {}
    present = [t for t in only if _table_path(folder, t) is not None]
    if method == "single_unit" and not any(isinstance(entries.get(t), dict) for t in only):
        out["detail"] = WORDS["pass_single"].format(rule=rule)
        return out
    if isinstance(frames, dict) and isinstance(frames.get("grouping_tables"), dict):
        facts = frames["grouping_tables"]
    else:
        facts = _read_facts(folder, man) if man is not None else {}
    for t in only:
        e = entries.get(t)
        if isinstance(e, dict):
            out["tables"][t] = {**{k: e[k] for k in ENTRY_KEYS if k in e}, "now": facts.get(t)}
        elif t in present:
            out["tables"][t] = {"now": facts.get(t)}
    lacking = [t for t in present if not isinstance(entries.get(t), dict)]
    if lacking and len(lacking) == len(present) and len(only) > 1:
        add(NOT_APPLIED, soft, WORDS["not_applied_all"].format(rule=rule, rebuild=rebuild))
    elif lacking:
        add(NOT_APPLIED, soft, WORDS["not_applied"].format(
            tables=_join([TABLE_WORDS[t] for t in lacking]),
            were="were" if len(lacking) > 1 or lacking[0] != "current_menu" else "was", rule=rule, rebuild=rebuild))
    have = [t for t in only if isinstance(entries.get(t), dict)]
    fps = {t: str(entries[t].get("fingerprint") or "") for t in have}
    mixed = {}
    if "menus" in have and isinstance(entries["menus"].get("fingerprints"), dict):
        mixed = {str(k): v for k, v in entries["menus"]["fingerprints"].items()}
    if len(mixed) > 1 or (mixed and set(mixed) != {fps.get("menus")}):
        parts = "; ".join(f"{_plain(n)} menus: {_rule_words(b, k, words)}" for k, n in mixed.items())
        add(MISMATCH, "fail", WORDS["mismatch_menus"].format(parts=parts, rebuild=rebuild, rule=rule))
    elif any(v != fp for v in fps.values()):
        menus_fp = fps.get("menus", fps.get("current_menu"))
        if "sales" in fps and menus_fp is not None and fps["sales"] != menus_fp:
            add(MISMATCH, "fail", WORDS["mismatch_sales"].format(
                menus=_rule_words(b, menus_fp, words), sales=_rule_words(b, fps["sales"], words), rebuild=rebuild,
                rule=rule))
        else:
            parts = "; ".join(f"{TABLE_WORDS[t]}: {_rule_words(b, v, words)}" for t, v in fps.items())
            add(MISMATCH, "fail", WORDS["mismatch"].format(parts=parts, rebuild=rebuild, rule=rule))
    stale: set[str] = set()
    for t in have:
        e, now = entries[t], facts.get(t)
        if not isinstance(now, dict) or now.get("rows") is None:
            continue
        if isinstance(e.get("rows"), int) and e["rows"] != now["rows"]:
            stale.add(t)
            add(STALE, soft, WORDS["stale_rows"].format(table=TABLE_WORDS[t], now=int(now["rows"]),
                                                        then=int(e["rows"]), kit=kit))
        elif e.get("keys_hash") and now.get("keys_hash") and e["keys_hash"] != now["keys_hash"]:
            stale.add(t)
            add(STALE, soft, WORDS["stale_keys"].format(table=TABLE_WORDS[t], kit=kit))
    sales_now = facts.get("sales") if "sales" in only else None
    if isinstance(sales_now, dict) and sales_now.get("stray_keys") and (have or lacking):
        add(NOT_FOLLOWED, soft, WORDS["stray"].format(n=int(sales_now["stray_keys"]), rule=rule, rebuild=rebuild))
    for t in only:
        now = facts.get(t)
        if t == "sales" or not isinstance(now, dict) or t not in have and t not in lacking:
            continue
        if now.get("duplicates"):
            add(NOT_FOLLOWED, soft, WORDS["repeated"].format(n=int(now["duplicates"]), table=TABLE_WORDS[t],
                                                             rebuild=rebuild))
    for t in have:
        e, now = entries[t], facts.get(t)
        if t in stale or not isinstance(now, dict) or now.get("lines") is None or not isinstance(e.get("lines"), int):
            continue
        if e["lines"] != now["lines"]:
            add(NOT_FOLLOWED, soft, WORDS["lines"].format(table=TABLE_WORDS[t], now=int(now["lines"]),
                                                          then=int(e["lines"]), rebuild=rebuild))
    if len(only) > 1 and man is not None and have:
        d = _deep_joined(b, folder, man, fp, wait=wait, store=_store_of(section))
        out["deep"] = d.get("state") or ""
        if d.get("error"):
            out["deep_error"] = str(d["error"])[:300]
        if d.get("state") == "fail" and d.get("found"):
            add(NOT_FOLLOWED, soft, WORDS["deep"].format(rule=rule, found="; ".join(d["found"][:DEEP_EXAMPLES]),
                                                         rebuild=rebuild))
        if d.get("state") == "fail" and d.get("conservation"):
            add(CONSERVATION, soft, WORDS["deep"].format(
                rule=rule, found="; ".join(d["conservation"][:DEEP_EXAMPLES]), rebuild=rebuild))
    if "sales" in have:
        e = entries["sales"]
        raw, taped = _num(e.get("raw_units")), _num(e.get("tape_units"))
        top = _num((sales_now or {}).get("menu_units_max")) if "sales" not in stale else None
        if raw is not None and taped is not None and _more(taped, raw):
            add(CONSERVATION, soft, WORDS["conservation"].format(taped=_plain(taped), raw=_plain(raw), kit=kit))
        elif raw is not None and top is not None and _more(top, raw):
            add(CONSERVATION, soft, WORDS["conservation_menu"].format(taped=_plain(top), raw=_plain(raw), kit=kit))
    return _close(out)


def _close(out: dict) -> dict:
    found = out["found"]
    top = next((f for f in found if f["state"] == "fail"), None) or next(iter(found), None)
    if top is None:
        out["state"], out["code"] = "pass", ""
        out["detail"] = out["detail"] or WORDS["pass"].format(rule=out["rule"])
    else:
        out["state"], out["code"], out["detail"] = top["state"], top["code"], top["detail"]
    return out



def readiness_rows(m: dict) -> list[dict]:
    try:
        g = m.get("grouping") if isinstance(m, dict) else None
        if not isinstance(g, dict) or g.get("state") not in ("pass", "warn", "fail", "skip"):
            return []
        rows = [{"check": CHECK_NAME, "state": "todo" if g["state"] == "skip" else g["state"],
                 "detail": str(g.get("detail") or "")}]
        if g["state"] == "pass" and g.get("deep") == "pending":
            rows[0].update(state="todo", detail=WORDS["deep_pending"].format(rule=str(g.get("rule") or "")))
        elif g["state"] == "pass" and g.get("deep_error"):
            rows[0].update(state="todo", detail=WORDS["deep_unchecked"].format(rule=str(g.get("rule") or ""),
                                                                               why=str(g["deep_error"])[:200]))
        sh = g.get("shape") if isinstance(g.get("shape"), dict) and g.get("shape") else m.get("grouping_shape")
        if isinstance(sh, dict) and sh.get("deals"):
            deals, single = int(sh["deals"]), int(sh.get("single_option_deals") or 0)
            limit = float(line_items.cal("single_share_max"))
            if single / deals >= limit:
                rows.append({"check": SHAPE_NAME, "state": "warn",
                             "detail": WORDS["shape_warn"].format(n=single, m=deals)})
            else:
                rows.append({"check": SHAPE_NAME, "state": "pass",
                             "detail": WORDS["shape_pass"].format(n=deals - single, m=deals)})
        return rows
    except Exception as e:
        _log.warning("grouping check: the readiness rows could not be made (%s)", e)
        return []


def refusal(m: dict) -> dict | None:
    """The local refusal of a measurement whose check FAILS: {code, detail} in /validate's shape — None otherwise."""
    g = m.get("grouping") if isinstance(m, dict) else None
    if not isinstance(g, dict) or g.get("state") != "fail" or g.get("code") not in CODES:
        return None
    return {"code": g["code"], "detail": str(g.get("detail") or "")}



def _store_of(section: Any) -> str:
    try:
        g = (section or {}).get("grouping") or {}
        if g.get("method") != "embedding":
            return ""
        return str((g.get("embedding") or {}).get("store") or "grouping")
    except Exception:
        return ""


def _deep_key(folder: Any, fp: str, store: str = "") -> str:
    h = hashlib.sha256()
    try:
        h.update((pathlib.Path(folder) / line_items.MANIFEST_FILE).read_bytes())
    except OSError:
        pass
    if store:
        try:
            h.update(b"\x00" + (pathlib.Path(folder) / "text" / "stores" / store / "manifest.json").read_bytes())
        except OSError:
            h.update(b"\x00no store")
        ap = line_items.anchors_path(folder)
        try:
            st = ap.stat() if ap is not None else None
            h.update(f"\x00{ap}:{st.st_mtime_ns}:{st.st_size}".encode() if st else b"\x00no anchors")
        except OSError:
            h.update(b"\x00no anchors")
    return h.hexdigest()[:24] + ":" + fp


def _cached(name: str, key: str) -> dict | None:
    hit = _deep.get(name)
    if not hit or hit[0] != key:
        return None
    if hit[1].get("error") and time.monotonic() - _deep_failed.get(name, 0.0) >= DEEP_RETRY_S:
        return None
    return hit[1]


def _deep_joined(b: Any, folder: Any, man: dict, fp: str, wait: bool = False, store: str = "") -> dict:
    """The deep check's result for the manifest as it is now, when one is on file."""
    name = str(pathlib.Path(folder))
    key = _deep_key(folder, fp, store)
    with _lock:
        hit = _cached(name, key)
        if hit is not None:
            return hit
    if wait:
        return deep(b, folder)
    with _lock:
        hit = _cached(name, key)
        if hit is not None:
            return hit
        if not DEEP_THREAD:
            return {}
        if name in _deep_running:
            return {"state": "pending"}
        _deep_running.add(name)

    def run() -> None:
        try:
            deep(b, folder, DEEP_GATE_WAIT_THREAD_S)
        finally:
            with _lock:
                _deep_running.discard(name)
    try:
        threading.Thread(target=run, daemon=True, name=f"grouping-deep-{_bid(b)}").start()
    except Exception:
        with _lock:
            _deep_running.discard(name)
        return {}
    return {"state": "pending"}


def deep(b: Any, folder: Any, wait_s: float | None = None) -> dict:
    name = str(pathlib.Path(folder))
    try:
        rec = _record(b) if line_items.enabled() else None
        if rec is None:
            return {"state": "unknown", "found": []}
        fp = str(rec.get("fingerprint") or line_items.fingerprint(rec["section"]) or "")
        key = _deep_key(folder, fp, _store_of(rec["section"]))
        with _lock:
            hit = _cached(name, key)
            if hit is not None:
                return hit
        gated = _deep_gate.acquire(timeout=DEEP_GATE_WAIT_S if wait_s is None else wait_s)
        try:
            with _lock:
                hit = _cached(name, key)
                if hit is not None:
                    return hit
            res = _deep_run(rec["section"], fp, folder)
        finally:
            if gated:
                _deep_gate.release()
        with _lock:
            if len(_deep) > 500:
                _deep.clear()
                _deep_failed.clear()
            _deep[name] = (key, res)
            if res.get("error"):
                _deep_failed[name] = time.monotonic()
            else:
                _deep_failed.pop(name, None)
        return res
    except Exception as e:
        _log.warning("grouping check: the deep check did not run for %s (%s: %s)", _bid(b), type(e).__name__, e)
        return {"state": "unknown", "found": []}


def _read_members(kit: Any, path: pathlib.Path, wanted: list[str]) -> Any:
    """A members file with only the columns the rule reads (a parquet file is projected; a csv.gz is read whole)."""
    import pandas as pd
    if path.name.endswith(".parquet"):
        try:
            import pyarrow.parquet as pq
            names = set(pq.ParquetFile(path).schema_arrow.names)
            return pd.read_parquet(path, columns=[c for c in dict.fromkeys(wanted) if c in names])
        except Exception:
            pass
    return kit._read_frame(path, tuple(wanted))


def _member_frames(kit: Any, path: pathlib.Path, wanted: list[str]) -> Any:
    """_read_members, a batch at a time where the file is a big Parquet one (its rows numbered as in the whole)."""
    if path.name.endswith(".parquet"):
        import pyarrow.parquet as pq
        with pq.ParquetFile(path, pre_buffer=False) as pf:
            if pf.metadata.num_rows > STREAM_ROWS:
                cols, start = [c for c in dict.fromkeys(wanted) if c in pf.schema_arrow.names], 0
                for batch in pf.iter_batches(columns=cols, batch_size=STREAM_ROWS, use_threads=False):
                    f = batch.to_pandas()
                    f.index = range(start, start + len(f))
                    start += len(f)
                    yield f
                return
    yield _read_members(kit, path, wanted)


def _deep_menu_members(kit, path, wanted, cap, keys=True):
    import pandas as pd
    if path.suffix == ".parquet":
        import numpy as np
        import pyarrow.parquet as pq
        with pq.ParquetFile(path, pre_buffer=False) as pf:
            n = pf.metadata.num_rows
            if n > cap:
                indices = np.random.RandomState(0).choice(n, size=cap, replace=False)
                cols = [c for c in dict.fromkeys(wanted) if c in pf.schema_arrow.names]
                seen: list | None = [] if keys and "key" in cols else None
                parts, start = [], 0
                for batch in pf.iter_batches(columns=cols, batch_size=STREAM_ROWS, use_threads=False):
                    if seen is not None:
                        seen.append(_key_hashes(batch.column("key").to_pandas()))
                        if len(seen) > 64:
                            seen = [_merged(seen)]
                    take = indices[(indices >= start) & (indices < start + len(batch))]
                    if len(take):
                        part = batch.take(take - start).to_pandas()
                        part.index = take
                        parts.append(part)
                    start += len(batch)
                if parts:
                    return pd.concat(parts).loc[indices], None if seen is None else _merged(seen)
    frame = _read_members(kit, path, wanted)
    seen = _key_hashes(frame["key"]) if keys and "key" in frame else None
    if len(frame) > cap:
        frame = frame.sample(n=cap, random_state=0)
    return frame, seen


def _stray_keys(path: pathlib.Path, among: Any) -> list[str]:
    """The keys of a table with no item behind them (`among`: the members' keys, _key_hashes), sorted."""
    from . import p34
    lost: set[str] = set()
    try:
        for f in p34._batches(path, ("key",)):
            if "key" not in f.columns:
                return []
            u = f["key"].astype(str).unique()
            miss = ~_is_in(p34._hashes(u), among)
            if miss.any():
                lost.update(u[miss].tolist())
    except p34._Unreadable:
        return []
    return sorted(lost)


def _eg(values: list) -> str:
    return ", ".join(str(v) for v in values[:DEEP_EXAMPLES])


def _deep_run(section: dict, fp: str, folder: Any) -> dict:
    kit = line_items.kit_module()
    man = line_items.read_manifest(folder)
    entries = (man or {}).get("tables") if isinstance(man, dict) else None
    if not isinstance(entries, dict) or not entries:
        return {"state": "unknown", "found": []}
    cfg = line_items.kit_config(section, 0)
    g = section.get("grouping") or {}
    method = g.get("method") or ""
    cap = int(line_items.cal("deep_rows_max"))
    found: list[str] = []
    looked = False
    member_keys: list = []
    keys_known = True
    levels = [lv.get("menu_column") for lv in ((g.get("id") or {}).get("levels") or [])]
    feats = [f.get("menu_column") for f in g.get("features") or []]
    wanted = ["menu", "T", "key", "li_line", "venue_item_id", "units", *levels, *(g.get("within") or []), *feats]
    venue_cols = [v.get("id_column") for v in section.get("venues") or [] if v.get("id_column")]
    wanted += [c for c in venue_cols if c not in wanted]
    anchors = None
    conservation: list[str] = []
    ap = None
    if method in ("features", "embedding"):
        ap = line_items.anchors_path(folder)
        if ap is not None:
            if method == "features":
                af = kit._read_frame(ap, ("rule",))
                anchors = {str(r["anchor_id"]): r for r in af.to_dict("records")}
            else:
                af = _read_members(kit, ap, ["anchor_id", "rule", "pin"])
            a_fp = str(((man or {}).get("anchors") or {}).get("fingerprint") or "")
            on_file = {str(v) for v in af["rule"].dropna().tolist()} if "rule" in af.columns else set()
            built = any(isinstance(e, dict) and str(e.get("fingerprint") or "") == fp for e in entries.values())
            if built and ((a_fp and a_fp != fp) or (on_file and on_file != {fp}) or (len(af) and not on_file)):
                found.append(WORDS["deep_anchors_rule"])
            if built and method == "embedding":
                want = str((g.get("embedding") or {}).get("model_version") or "")
                a_pin = str(((man or {}).get("anchors") or {}).get("pin") or "")
                pins = {str(v) for v in af["pin"].dropna().tolist()} if "pin" in af.columns else set()
                if (a_pin and a_pin != want) or (pins and pins != {want}) or (len(af) and not pins):
                    have = a_pin if a_pin and a_pin != want else next(iter(sorted(pins - {want})), "")
                    found.append(WORDS["deep_anchors_pin"].format(have=have or WORDS["no_pin"],
                                                                  want=want or WORDS["no_pin"]))
    for t in ("menus", "current_menu"):
        e = entries.get(t)
        if not isinstance(e, dict) or str(e.get("fingerprint") or "") != fp:
            continue
        mp = line_items.members_path(folder, fp, t)
        if mp is None:
            found.append(WORDS["deep_no_members"].format(table=TABLE_WORDS[t]))
            keys_known = False
            continue
        mem, all_keys = _deep_menu_members(kit, mp, wanted, cap)
        looked = True
        if all_keys is not None:
            member_keys.append(all_keys)
        else:
            keys_known = False
        if not len(mem) or "li_line" not in mem.columns or "menu" not in mem.columns:
            continue
        line = mem["li_line"].astype(str)
        own = line.str.startswith(kit.OWN)
        item = mem["venue_item_id"].astype(str) if "venue_item_id" in mem.columns else line
        if "key" in mem.columns:
            want_key = line + "@" + mem["menu"].map(kit._menu_text)
            bad = mem["key"].astype(str) != want_key
            if bool(bad.any()):
                found.append(WORDS["deep_key"].format(n=int(bad.sum()), table=TABLE_WORDS[t],
                                                      eg=_eg(item[bad].tolist())))
        if method in ("product_id", "single_unit"):
            try:
                again = kit.line_of(mem, cfg, side="menu").astype(str)
            except Exception:
                continue
            again_own = again.str.startswith(kit.OWN)
            bad = (own != again_own) | (~own & ~again_own & (line != again))
            if bool(bad.any()):
                found.append(WORDS["deep_line"].format(n=int(bad.sum()), table=TABLE_WORDS[t],
                                                       eg=_eg(item[bad].tolist())))
        elif method == "features":
            if anchors is None:
                continue
            limit = float(g.get("threshold") or 0.0)
            seen: dict[tuple, bool] = {}
            cols = [c for c in dict.fromkeys([*(g.get("within") or []), *feats]) if c in mem.columns]
            far: list = []
            lost: list = []
            sub = mem[~own]
            for vals, aid, it in zip(sub[cols].itertuples(index=False, name=None), line[~own].tolist(),
                                     item[~own].tolist()):
                a = anchors.get(aid)
                if a is None:
                    lost.append(it)
                    continue
                k = (aid, vals)
                if k not in seen:
                    s = kit.score(dict(zip(cols, vals)), a, cfg)
                    seen[k] = s is not None and s <= limit + 1e-9
                if not seen[k]:
                    far.append(it)
            if lost:
                found.append(WORDS["deep_anchor"].format(n=len(lost), table=TABLE_WORDS[t], eg=_eg(lost)))
            if far:
                found.append(WORDS["deep_score"].format(n=len(far), table=TABLE_WORDS[t], limit=limit, eg=_eg(far)))
    unchecked = ""
    if method == "embedding":
        try:
            done, unchecked = _deep_embedding(section, cfg, fp, folder, entries, ap, found)
            looked = done or looked
        except Exception as e:
            unchecked = f"{type(e).__name__}: {e}"
            _log.warning("grouping check: the items' distances could not be re-checked (%s)", unchecked)
    try:
        looked = _deep_sales(kit, cfg, section, fp, folder, entries, cap, found, conservation) or looked
    except Exception as e:
        _log.warning("grouping check: the taped sales could not be re-checked (%s)", e)
    if looked and keys_known:
        try:
            from . import p34
            among = _merged(member_keys)
            for t in TABLES:
                e = entries.get(t)
                if not isinstance(e, dict) or str(e.get("fingerprint") or "") != fp:
                    continue
                p = p34.table_path(folder, t)
                stray = _stray_keys(p, among) if p else []
                if stray:
                    found.append(WORDS["deep_keys"].format(n=len(stray), table=TABLE_WORDS[t], eg=_eg(stray)))
        except Exception as e:
            _log.warning("grouping check: the tables' keys could not be compared with the members (%s)", e)
    if (not looked or unchecked) and not found and not conservation:
        return {"state": "unknown", "found": [], **({"error": unchecked[:300]} if unchecked else {})}
    res = {"state": "fail" if found or conservation else "pass", "found": found}
    if conservation:
        res["conservation"] = conservation
    return res


def _deep_sales(kit: Any, cfg: dict, section: dict, fp: str, folder: Any, entries: dict, cap: int, found: list,
                conservation: list) -> bool:
    import pandas as pd
    e = entries.get("sales")
    if not isinstance(e, dict) or str(e.get("fingerprint") or "") != fp:
        return False
    mp = line_items.members_path(folder, fp, "sales")
    if mp is None:
        return False
    g = section.get("grouping") or {}
    method = g.get("method") or ""
    levels = [lv.get("sales_column") for lv in ((g.get("id") or {}).get("levels") or [])]
    venue_cols = [v.get("id_column") for v in section.get("venues") or [] if v.get("id_column")]
    cols = ["menu", "key", "li_line", "sale_id", "qty", "venue_item_id", *levels, *(g.get("within") or []), *venue_cols]
    rows = n_bad = 0
    eg: list = []
    units: list = []
    for sm in _member_frames(kit, mp, cols):
        if not {"menu", "key", "li_line", "qty"} <= set(sm.columns):
            return False
        rows += len(sm)
        line = sm["li_line"].astype(str)
        menu = sm["menu"].map(kit._menu_text).astype(str)
        bad = sm["key"].astype(str) != line + "@" + menu
        if bool(bad.any()):
            sale = sm["sale_id"].astype(str) if "sale_id" in sm.columns else line
            n_bad += int(bad.sum())
            eg += sale[bad].tolist()[:DEEP_EXAMPLES]
        units.append(pd.to_numeric(sm["qty"], errors="coerce").fillna(0.0).groupby(menu, sort=False).sum())
    del sm
    if n_bad:
        found.append(WORDS["deep_sale_key"].format(n=n_bad, eg=_eg(eg)))
    if method in ("product_id", "single_unit") and rows:
        sub, _ = _deep_menu_members(kit, mp, cols, cap, keys=False)
        try:
            again = kit.line_of(sub, cfg, side="sales").astype(str)
        except Exception:
            again = None
        if again is not None:
            line = sub["li_line"].astype(str)
            bad = again != line
            if bool(bad.any()):
                sale = sub["sale_id"].astype(str) if "sale_id" in sub.columns else line
                found.append(WORDS["deep_sale_line"].format(n=int(bad.sum()), eg=_eg(sale[bad].tolist())))
        del sub
    from . import p34
    p = p34.table_path(folder, "sales")
    counted: list | None = [] if p else None
    try:
        for f in p34._batches(p, ("key", "qty")) if p else ():
            if not {"key", "qty"} <= set(f.columns):
                counted = None
                break
            counted.append(pd.to_numeric(f["qty"], errors="coerce").fillna(0.0).groupby(
                _menu_part(f["key"].astype(str)), sort=False).sum())
    except p34._Unreadable:
        counted = None
    if counted is not None:
        now, then = (pd.concat(x).groupby(level=0, sort=False).sum() if x else pd.Series(dtype="float64")
                     for x in (counted, units))
        for m in sorted(set(now.index) | set(then.index), key=str):
            a, t = float(now.get(m, 0.0)), float(then.get(m, 0.0))
            if _more(a, t) or _more(t, a):
                conservation.append(WORDS["deep_units"].format(menu=m, now=_plain(a), then=_plain(t)))
                if len(conservation) >= DEEP_EXAMPLES:
                    break
    return True



_EMBED_CHILD = r'''
import importlib.util, json, os, pathlib, re, sys

_HEX = re.compile(r"[0-9a-f]{16}")


def _kit(path):
    spec = importlib.util.spec_from_file_location("hcb_grouping_deep", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _names(path):
    import pandas as pd
    p = pathlib.Path(path)
    if p.name.endswith(".parquet"):
        import pyarrow.parquet as pq
        return set(pq.ParquetFile(p).schema_arrow.names)
    return set(pd.read_csv(p, nrows=0).columns)


def _read(G, path, cols, text=()):
    """Only the columns named (a parquet file is projected); `text`: columns a csv file keeps as text."""
    import pandas as pd
    p = pathlib.Path(path)
    if p.name.endswith(".parquet"):
        have = _names(p)
        return pd.read_parquet(p, columns=[c for c in dict.fromkeys(cols) if c in have])
    df = G._read_frame(p, tuple(text))
    return df[[c for c in dict.fromkeys(cols) if c in df.columns]]


def _eg(values, n):
    out = []
    for v in values:
        s = str(v)[:80]
        if s not in out:
            out.append(s)
            if len(out) >= n:
                break
    return out


def _hex(v, G):
    s = "" if G._null(v) else str(v).strip().lower()
    return s if _HEX.fullmatch(s) else ""


def _anchors(G, es, path):
    """{anchor id: (its text's key, its gate, its text, its first T | None)} of the anchors file ({} without one)."""
    import pandas as pd
    if not path:
        return {}
    af = _read(G, path, ["anchor_id", "text_h", "text", "first_T", *es["within"]], ("text_h", "text", *es["within"]))
    if not len(af) or "anchor_id" not in af.columns or "text_h" not in af.columns:
        return {}
    gates = G._gates_of(af, es, "menu") if all(w in af.columns for w in es["within"]) else [None] * len(af)
    texts = af["text"].tolist() if "text" in af.columns else af["text_h"].tolist()
    firsts = pd.to_numeric(af["first_T"], errors="coerce").tolist() if "first_T" in af.columns else [None] * len(af)
    return {str(a): (_hex(h, G), gt, "" if G._null(tx) else str(tx), None if ft is None or ft != ft else float(ft))
            for a, h, gt, tx, ft in zip(af["anchor_id"].tolist(), af["text_h"].tolist(), gates, texts, firsts)}


def _keys(G, cfg, es, df, side):
    """Every row's text key: the members' own `li_text_h`, else the key of the text the rule reads (the taped sales
    carry their text) — None when the rows carry neither."""
    if side != "sales" and "li_text_h" in df.columns:
        return [_hex(v, G) for v in df["li_text_h"].tolist()]
    cols = es["sales_text"] if side == "sales" else es["text"]
    if cols and all(c in df.columns for c in cols):
        return [G.text_hash(t) for t in G.text_of(df, cfg, side)]
    return None


def _table(G, cfg, es, vecs, anchors, df, side, job, bad_anchors):
    import numpy as np
    n_eg, eps = int(job["examples"]), float(job["eps"])
    res = {"checked": 0}
    if not len(df) or "li_line" not in df.columns:
        return res
    df = df[~df["li_line"].astype(str).str.startswith(G.OWN)]
    if len(df) > int(job["cap"]):
        df = df.sample(n=int(job["cap"]), random_state=0)
    df = df.reset_index(drop=True)
    if not len(df):
        return res
    lines = df["li_line"].astype(str).tolist()
    idc = "sale_id" if side == "sales" else "venue_item_id"
    items = df[idc].astype(str).tolist() if idc in df.columns else lines
    hs = _keys(G, cfg, es, df, side)
    if hs is None:
        res["no_text"] = True
        return res
    gates = G._gates_of(df, es, side) if all(w in df.columns for w in es["within"]) else None
    import pandas as pd
    ts = pd.to_numeric(df["T"], errors="coerce").tolist() if side != "sales" and "T" in df.columns else None
    lost, wrong, early, pairs = [], [], [], []
    for i, (ln, h) in enumerate(zip(lines, hs)):
        a = anchors.get(ln)
        if a is None:
            lost.append(i)                                  # its line is no anchor on file
        elif not h or (gates is not None and gates[i] != a[1]):
            wrong.append(i)                                 # a blank text, or a line of another gate
        else:
            if ts is not None and a[3] is not None and ts[i] == ts[i] and a[3] > ts[i] + 1e-9:
                early.append(i)                             # its line opened on a later menu: built out of order
            pairs.append((i, h, ln))
    novec, far, top = [], [], 0.0
    if pairs:
        uniq = [h for _i, h, _l in pairs] + [anchors[ln][0] for _i, _h, ln in pairs if anchors[ln][0]]
        uniq = list(dict.fromkeys(uniq))
        found = dict(zip(uniq, vecs.fetch(uniq).tolist()))
        ok = []
        for i, h, ln in pairs:
            ah = anchors[ln][0]
            if not found.get(h):
                novec.append(i)
            elif not ah or not found.get(ah):
                bad_anchors[ln] = anchors[ln][2] or ah or ln
            else:
                ok.append((i, h, ah))
        thr = float(es["threshold"])
        for s in range(0, len(ok), 4096):
            part = ok[s:s + 4096]
            Q = vecs.unit([h for _i, h, _a in part])
            A = vecs.unit([a for _i, _h, a in part])
            d = np.maximum(np.round(1.0 - np.einsum("ij,ij->i", Q, A), 6), 0.0) + 0.0
            for (i, _h, _a), v in zip(part, d.tolist()):
                top = max(top, float(v))
                if v > thr + eps:
                    far.append(i)
    res["checked"] = int(len(df))
    res["max_distance"] = top
    for name, idx in (("lost", lost), ("line", wrong), ("far", far), ("novec", novec), ("early", early)):
        if idx:
            res[name] = [len(idx), _eg([items[i] for i in idx], n_eg)]
    return res


def run(job):
    kit_src = pathlib.Path(job["text_kit"])
    if not kit_src.is_file():
        raise RuntimeError("the app's text kit is missing (%s)" % kit_src)
    os.environ["HCB_TEXT_KIT"] = str(kit_src)              # the app's own: never the business folder's copy
    G = _kit(job["kit"])
    cfg = job["cfg"]
    folder = pathlib.Path(job["folder"])
    es = G._espec(cfg)
    G._text_kit(folder)                                     # (it loads, or the check is not made)
    out = {"store": es["store"], "tables": {}}
    if not (folder / G.STORES_DIR / es["store"] / "manifest.json").is_file():
        out["store_missing"] = "it is not on file"
        return out
    try:
        out["store_pin"] = G.store_pin(es["store"], folder)
    except G.GroupingError as e:
        out["store_missing"] = str(e)[:200]
        return out
    if out["store_pin"] != es["pin"]:
        return out                                          # (another store: no distance is read from it)
    try:
        vecs = G._vecs(cfg, folder)
        anchors = _anchors(G, es, job.get("anchors"))
        bad_anchors = {}
        for t, path in (job.get("members") or {}).items():
            cols = ["menu", "T", "li_line", "li_text_h", "venue_item_id", *es["within"]]
            if "li_text_h" not in _names(path):             # (the texts themselves only when their keys are not kept)
                cols += es["text"]
            df = _read(G, path, cols, (*es["within"], *es["text"]))
            out["tables"][t] = _table(G, cfg, es, vecs, anchors, df, "menu", job, bad_anchors)
        if job.get("sales"):
            df = _read(G, job["sales"], ["menu", "li_line", "sale_id", *es["within"], *es["sales_text"]],
                       (*es["within"], *es["sales_text"]))
            out["tables"]["sales"] = _table(G, cfg, es, vecs, anchors, df, "sales", job, bad_anchors)
    except G.GroupingError as e:                            # a part of the store cannot be read
        out["store_missing"] = str(e)[:200]
        return out
    if bad_anchors:
        out["anchors_novec"] = [len(bad_anchors), _eg(list(bad_anchors.values()), int(job["examples"]))]
    return out


if __name__ == "__main__":
    try:
        with open(sys.argv[1], encoding="utf-8") as fh:
            res = {"ok": True, **run(json.load(fh))}
    except Exception as e:
        res = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    with open(sys.argv[2], "w", encoding="utf-8") as fh:
        json.dump(res, fh, default=float)
'''


def _child_off() -> bool:
    return os.environ.get("HCB_GROUPING_CHILD", "").strip().lower() == "off"


def _text_kit_src() -> str:
    """The app's own text kit (text_features.KIT_SRC): the one the child reads a store through."""
    try:
        from . import text_features
        return str(text_features.KIT_SRC)
    except Exception:
        return str(line_items.KIT_SRC.parent.parent / "text_kit" / "hcb_text.py")


def _embed_child(job: dict, timeout: float | None = None) -> dict:
    timeout = float(timeout or DEEP_EMBED_TIMEOUT_S)
    if _child_off():
        ns: dict[str, Any] = {"__name__": "hcb_grouping_deep_child"}
        old = os.environ.get("HCB_TEXT_KIT")
        try:
            exec(compile(_EMBED_CHILD, "<grouping deep check>", "exec"), ns)
            return {"ok": True, **ns["run"](job)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            if old is None:
                os.environ.pop("HCB_TEXT_KIT", None)
            else:
                os.environ["HCB_TEXT_KIT"] = old
    tmp = out = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", prefix="hcb-grouping-deep-", delete=False,
                                         encoding="utf-8") as fh:
            json.dump(job, fh, default=str)
            tmp = fh.name
        fd, out = tempfile.mkstemp(suffix=".json", prefix="hcb-grouping-deep-out-")
        os.close(fd)
        env = {**os.environ, "HCB_TEXT_KIT": str(job.get("text_kit") or "")}
        r = subprocess.run([sys.executable, "-I", "-c", _EMBED_CHILD, tmp, out], capture_output=True, text=True,
                           timeout=timeout, cwd=tempfile.gettempdir(), env=env, check=False)
        try:
            res = json.loads(pathlib.Path(out).read_text(encoding="utf-8") or "null")
        except (OSError, ValueError):
            res = None
        if not isinstance(res, dict):
            tail = " ".join((r.stderr or r.stdout or "no output").split())[-300:]
            return {"ok": False, "error": f"the re-check ended without an answer ({tail})"}
        return res
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the re-check took longer than {int(timeout)} seconds"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        for p in (tmp, out):
            if p:
                try:
                    os.unlink(p)
                except OSError:
                    pass


def _deep_embedding(section: dict, cfg: dict, fp: str, folder: Any, entries: dict, ap: Any,
                    found: list) -> tuple[bool, str]:
    g = section.get("grouping") or {}
    e = g.get("embedding") or {}
    store = str(e.get("store") or "grouping")
    want = str(e.get("model_version") or "")

    def built(t: str) -> bool:
        en = entries.get(t)
        return isinstance(en, dict) and str(en.get("fingerprint") or "") == fp

    def path(p: Any) -> str | None:
        return str(pathlib.Path(p).resolve()) if p is not None else None

    members = {}
    for t in ("menus", "current_menu"):
        mp = line_items.members_path(folder, fp, t) if built(t) else None
        if mp is not None:
            members[t] = path(mp)
    sales = None
    if str(g.get("sales_by") or "member") == "embedding" and built("sales"):
        sales = path(line_items.members_path(folder, fp, "sales"))
    if not members and not sales:
        return False, ""
    job = {"kit": str(line_items.KIT_SRC), "text_kit": _text_kit_src(), "folder": path(folder), "cfg": cfg,
           "anchors": path(ap), "members": members, "sales": sales,
           "cap": int(line_items.cal("deep_embed_rows_max")), "eps": EPS, "examples": DEEP_EXAMPLES}
    res = _embed_child(job)
    if not res.get("ok"):
        why = str(res.get("error") or "no answer")
        _log.warning("grouping check: the items' distances were not re-checked in %s (%s)", folder, why)
        return False, why
    if res.get("store_missing"):
        found.append(WORDS["deep_store_missing"].format(store=store, why=str(res["store_missing"])[:200]))
        return True, ""
    have = str(res.get("store_pin") or "")
    if have != want:
        found.append(WORDS["deep_store_pin"].format(store=store, have=have or WORDS["no_pin"],
                                                    want=want or WORDS["no_pin"]))
        return True, ""
    limit = f"{float(e.get('threshold') or 0.0):g}"
    tables = res.get("tables") if isinstance(res.get("tables"), dict) else {}
    for t in ("menus", "current_menu", "sales"):
        r = tables.get(t)
        if not isinstance(r, dict):
            continue
        sale = t == "sales"
        if r.get("no_text"):
            found.append(WORDS["deep_sale_no_text" if sale else "deep_no_text"].format(table=TABLE_WORDS[t]))
            continue
        lost = [*(r.get("lost") or [0, []])]
        line = [*(r.get("line") or [0, []])]
        if sale and (lost[0] or line[0]):
            found.append(WORDS["deep_sale_line"].format(n=int(lost[0]) + int(line[0]), eg=_eg(lost[1] + line[1])))
        elif not sale:
            if lost[0]:
                found.append(WORDS["deep_anchor"].format(n=int(lost[0]), table=TABLE_WORDS[t], eg=_eg(lost[1])))
            if line[0]:
                found.append(WORDS["deep_line"].format(n=int(line[0]), table=TABLE_WORDS[t], eg=_eg(line[1])))
            early = [*(r.get("early") or [0, []])]
            if early[0]:
                found.append(WORDS["deep_early"].format(n=int(early[0]), table=TABLE_WORDS[t], eg=_eg(early[1])))
        for key, word in (("far", "deep_sale_distance" if sale else "deep_distance"),
                          ("novec", "deep_sale_vectors" if sale else "deep_vectors")):
            n, eg = (r.get(key) or [0, []])[:2]
            if n:
                found.append(WORDS[word].format(n=int(n), table=TABLE_WORDS[t], limit=limit, store=store, eg=_eg(eg)))
    bad = res.get("anchors_novec")
    if isinstance(bad, list) and len(bad) == 2 and bad[0]:
        found.append(WORDS["deep_anchor_vectors"].format(n=int(bad[0]), store=store, eg=_eg(bad[1])))
    return True, ""



def _cal(key: str) -> float | None:
    try:
        return float(line_items.cal(key))
    except Exception:
        return None


def gaps(b: Any, folder: Any) -> list[dict]:
    try:
        if not line_items.enabled():
            return []
        rec = _record(b)
        if rec is None:
            return []
        section = rec["section"]
        fp = str(rec.get("fingerprint") or line_items.fingerprint(section) or "")
        g = section.get("grouping") or {}
        out: list[dict] = []
        man = line_items.read_manifest(folder)
        entries = (man or {}).get("tables") if isinstance(man, dict) else None
        entries = entries if isinstance(entries, dict) else {}
        applied = g.get("method") in line_items.GROUPED or bool(entries)
        if applied and not _change_active(b):
            for t in TABLES:
                e = entries.get(t)
                if _table_path(folder, t) is None and not isinstance(e, dict):
                    continue
                if not isinstance(e, dict) or str(e.get("fingerprint") or "") != fp:
                    out.append({"what": "not_applied", "table": t, "n": 1, "share": 1.0, "limit": None})
        s = entries.get("sales") if isinstance(entries.get("sales"), dict) else None
        if s is not None:
            un, got = int(s.get("unassigned") or 0), int(s.get("assigned") or 0)
            out.append({"what": "unassigned_sales", "n": un, "share": round(un / (un + got), 6) if un + got else 0.0,
                        "limit": _cal("unassigned_max")})
            out.append({"what": "saturated", "n": 0, "share": float(s.get("saturated_share") or 0.0),
                        "limit": _cal("saturated_max")})
        m = entries.get("menus") if isinstance(entries.get("menus"), dict) else None
        if m is not None:
            un, mem = int(m.get("ungroupable") or 0), int(m.get("members") or 0)
            out.append({"what": "ungroupable", "n": un, "share": round(un / mem, 6) if mem else 0.0,
                        "limit": _cal("ungroupable_max")})
        c = entries.get("current_menu") if isinstance(entries.get("current_menu"), dict) else None
        if c is not None and "new_lines" in c:
            new, lines = int(c.get("new_lines") or 0), int(c.get("lines") or 0)
            out.append({"what": "new_lines", "n": new, "share": round(new / lines, 6) if lines else 0.0,
                        "limit": _cal("new_line_share_max")})
        cap = (g.get("aggregate") or {}).get("max_options")
        if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
            out.append({"what": "options_capped", "n": int(cap), "share": 0.0, "limit": None})
        return out
    except Exception as e:
        _log.warning("grouping check: the gap rows could not be made for %s (%s)", _bid(b), e)
        return []



REF_NAME = "Price-and-label groups reviewed"
REF_CODES = ("menus.reference_not_recorded", "menus.reference_unreviewed", "menus.reference_not_rebuilt",
             "menus.reference_rewritten", "menus.reference_unreadable")
REF_NOT_RECORDED, REF_UNREVIEWED, REF_NOT_REBUILT, REF_REWRITTEN, REF_UNREADABLE = REF_CODES
REF_MANIFEST = "data/reference_groups.manifest.json"
REF_MEMBERS = ("data/reference_groups.members.parquet", "data/reference_groups.members.csv.gz")
REF_REVIEW = "data/reference_groups.review.json"
REF_ACCEPT_META = "reference_groups_accepted"
REF_APPLICABILITY_CODE = "reference_unreviewed"
REF_GATE_ENV = "HCB_REFERENCE_GATE"
REF_SIGNALS = ("spread", "unidentified", "menu_share", "win_share", "group_wins")
REF_DECISIONS = ("split", "exclude_unidentified", "keep")
REF_COLS = ("key", "item", "role", "price", "identified", "title", "won", "settled", "credited_item",
            "credited_price")
REF_SPREAD_MAX = 10.0
REF_SPREAD_MIN_PRICED = 5
REF_UNIDENTIFIED_MAX = 0.05
REF_MENU_SHARE_MAX = 0.10
REF_MENU_ROWS_MIN = 50
REF_WIN_SHARE_MAX = 0.10
REF_WINS_MIN = 10
REF_GROUP_WIN_RATIO = 2.0
REF_GROUP_WINS_MIN = 1
REF_KEEP_WHY_MIN = 40
REF_WHY_MIN = 10
REF_WHY_MAX = 2000
REF_ROWS_MAX = 500_000
REF_SAMPLES = 5
REF_DETAIL_KEYS = 3
REF_SHOW_KEYS = 200
REF_ROW_KEYS = 20
REF_FILE_MAX = 4 << 20
_GROUP_COL_RE = re.compile(
    r"(?i)(comparable|cluster|bucket|cohort|(^|_)comps?(_|$)|(^|_)group(_key|_id)?$|(^|_)class_key$)")

REF_WORDS = {
    "not_recorded": ("not recorded — the business has not recorded the key its prices and labels are built by (the "
                     "grouping kit's record_reference: `hcb groups show`), so the app cannot review its groups{hint}. "
                     "A note only"),
    "hint_lines": "; the instrument groups items into lines ({rule}): each line's price and outcome come from a group",
    "hint_columns": "; the tables carry {cols}, which reads like a group key that prices items",
    "unreadable": ("the record of the price-and-label groups cannot be read ({why}) — record it again with {kit}'s "
                   "record_reference; not checked meanwhile"),
    "rewritten": ("the members of the price-and-label groups were rewritten after record_reference (the file is not "
                  "the one recorded): record them again with {kit}'s record_reference, as the build writes them"),
    "pass_none": "{keys:,} groups of `{name}` checked ({menu:,} menu rows): none flagged{largest}",
    "largest_spread": "widest {basis} spread {x}× (`{key}`)",
    "largest_share": "largest group {share} of the menu (`{key}`)",
    "pass_resolved": "{keys:,} groups of `{name}` checked: {n} flagged, each reviewed — {items}",
    "kept": "`{key}` kept ({why})",
    "accepted": "`{key}` accepted by {by}{reason}",
    "fail_open": ("{n} of the {keys:,} groups of `{name}` — the key the prices and labels are built by — {are} "
                  "flagged and not reviewed: {items}{more}. Review each before the prices and labels are built from "
                  "it: `hcb groups show` lists them with sample titles and prices, then `hcb groups review` — split "
                  "the key, exclude its unidentified members, or keep it with a written reason; the member may accept "
                  "them instead, with a reason"),
    "fail_pending": ("{n} flagged {groups} of `{name}` the review decided to {what} {are} still in the record as "
                     "{they} {were}: {items} — rebuild the key, record it again with record_reference, then rebuild "
                     "the prices and labels from it"),
    "also_pending": "; {n} more the review decided to split or exclude are still in the record as they were ({keys})",
    "reopened": " (kept for {was}; now also {now} — review it again)",
    "more": " and {n} more",
    "gate_off": " (a warning only: {env} is off)",
    "sampled": " (a fixed sample of {n:,} of {of:,} members)",
    "spread_sold": "sold prices {p10}–{p90}, p90/p10 {x}× over {n:,} sales",
    "spread_price": "prices {p10}–{p90}, p90/p10 {x}× over {n:,} members",
    "unidentified": "{u:,} unidentified menu rows ({share} of the menu; the whole menu is {total} unidentified)",
    "menu_share": "{n:,} of {m:,} menu rows ({share}), none stated as identified",
    "win_share": "{n:,} of {m:,} settled winning labels ({share}), none stated as identified",
    "group_wins": ("{n:,} winning labels of items not identified, credited with another member's sale above {ratio}× "
                   "their own price (e.g. {eg})"),
    "group_win_eg": "“{title}” {price} → {credited}",
    "cheap_buys": ("identified items credited above {ratio}× their own price: {n:,} (the widest: {eg}). This alone "
                   "holds nothing: a cheap buy looks the same as a part booked at the whole item's sale"),
    "sample": "“{title}” {price}",
    "no_title": "(no title)",
    "what_split": "split",
    "what_exclude": "exclude the unidentified members of",
    "review_off": "the line items are switched off in this install: there is nothing to review",
    "review_no_record": ("no reference key is recorded: record the key the prices and labels are built by with the "
                         "kit's record_reference first (`hcb groups show` says how)"),
    "review_none": "no group of the record is flagged: there is nothing to review",
    "review_shape": ("decisions: a list of {keys: [flagged keys], decision: split | exclude_unidentified | keep, why} "
                     "(`hcb groups review --key K --decision D --why \"…\"`, or --file with that list)"),
    "review_item": "{where}: an object {{keys, decision, why}}",
    "review_keys": "{where}: keys — the flagged keys this decision is about (a list of texts, or `key`: one)",
    "review_decision": "{where}: decision — one of split, exclude_unidentified, keep",
    "review_why_keep": ("{where}: why — keeping a flagged group needs a written justification of at least {n} "
                        "characters (why one price and one sales match fit every member: the senior review reads it)"),
    "review_why": "{where}: why — at least {n} characters",
    "review_why_long": "{where}: why — at most {n} characters",
    "review_unknown": "{where}: `{key}` is not a flagged group of the record (flagged: {eg})",
    "review_twice": "{where}: `{key}` is decided twice",
    "review_no_unidentified": "{where}: `{key}` has no row stated as unidentified — split it or keep it",
    "review_note": ("Recorded on the record {fp}. A kept group holds while the key's code is unchanged and no new "
                    "signal appears; a split or exclusion holds the menu until the key is recorded again without "
                    "it."),
    "accept_member": "only the member accepts flagged price-and-label groups — an agent or a robot cannot",
    "accept_reason": f"reason: why the flagged groups may stand ({REF_WHY_MIN}–{REF_WHY_MAX} characters)",
    "accept_nothing": "no flagged price-and-label group waits for a review: there is nothing to accept",
    "how": ("Record the key with the kit (tools/hcb_grouping.py, `import hcb_grouping as G`): "
            "G.record_reference(frame, key=…, item=…, role=…, price=…, identified=…, title=…, won=…, settled=…, "
            "credited_item=…, credited_price=…, name=…, rule=…, rule_files=[the scripts that build the key]) after "
            "the key is built and before the prices and labels are derived from it. `identified` is True when the "
            "key itself names what the buyer of the item pays for (e.g. brand, model, condition, the whole machine "
            "or only a part of it). It is False when that is not known, and when a wider group than the item's own "
            "kind prices it (all coffee makers, because its own model has too few sales), whatever its title says. A "
            "group of identified items is held only when its sold prices lie far apart. Then review every flagged "
            "group here: `hcb groups review --key K --decision split|exclude_unidentified|keep --why \"…\"` (several: "
            "--file a JSON list of {keys, decision, why}). A split or an exclusion is done in the build — record the "
            "key again, then rebuild the prices and labels."),
}

_ref_cache: dict[str, tuple[tuple, dict]] = {}
_ref_cols: dict[str, tuple[tuple, list]] = {}


def reference_enabled() -> bool:
    """The reference review runs with the line items (HCB_LINE_ITEMS other than `off`)."""
    return line_items.enabled()


def _ref_gate_on() -> bool:
    return os.environ.get(REF_GATE_ENV, "").strip().lower() != "off"


def _ref_folder(b: Any, folder: Any) -> pathlib.Path | None:
    if folder is not None:
        return pathlib.Path(folder)
    row = _business(b)
    return pathlib.Path(row["folder"]) if row and row.get("folder") else None


def _ref_manifest(folder: pathlib.Path) -> dict | None:
    p = folder / REF_MANIFEST
    try:
        if p.is_symlink() or not p.exists():
            return None
        if not p.is_file() or p.stat().st_size > REF_FILE_MAX:
            return {"_unreadable": "it is not a regular file of at most 4 MB"}
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"_unreadable": f"{type(e).__name__}: {e}"[:200]}
    if not isinstance(doc, dict) or not str(doc.get("fingerprint") or ""):
        return {"_unreadable": "it is not the kit's record (no fingerprint)"}
    return doc


def _ref_members_path(folder: pathlib.Path, man: dict) -> pathlib.Path | None:
    named = str(man.get("members_file") or "")
    order = sorted(REF_MEMBERS, key=lambda r: r != named)
    for rel in order:
        p = folder / rel
        if p.is_file() and not p.is_symlink():
            return p
    return None


def _stat(p: pathlib.Path) -> tuple:
    st = p.stat()
    return str(p), st.st_mtime_ns, st.st_size


def _flag_of(v: Any) -> bool | None:
    if v is None or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, bool) or type(v).__name__ in ("bool", "bool_"):
        return bool(v)
    t = str(v).strip().casefold()
    return True if t in ("true", "1", "1.0", "yes") else (False if t in ("false", "0", "0.0", "no") else None)


def _ref_bool(col: Any) -> Any:
    """True / False / None of a column the kit wrote (as object values: a missing one stays None)."""
    return col.astype(object).map(_flag_of)


def _num_words(v: Any) -> str:
    f = _num(v)
    if f is None:
        return "?"
    return f"{f:,.0f}" if abs(f) >= 100 else (f"{f:,.2f}".rstrip("0").rstrip(".") or "0")


def _share(x: float) -> str:
    return f"{x:.0%}" if x >= 0.1 or x == 0 else f"{x:.1%}"


def _times(x: float) -> str:
    return f"{x:,.0f}" if x >= 10 else f"{x:.1f}"


def _ref_analyse(folder: pathlib.Path, man: dict) -> dict:
    """The members file's analysis (_ref_compute) for the files as they are — computed once per signature of the record and the members file, then kept."""
    name = str(folder)
    mp = _ref_members_path(folder, man)
    if mp is None:
        return {"state": "unreadable", "why": "its members file is not on file"}
    try:
        sig = (_stat(folder / REF_MANIFEST), _stat(mp))
    except OSError as e:
        return {"state": "unreadable", "why": f"{type(e).__name__}: {e}"[:200]}
    with _lock:
        hit = _ref_cache.get(name)
        if hit and hit[0] == sig:
            return hit[1]
    try:
        res = _ref_compute(man, mp)
    except Exception as e:
        _log.warning("grouping check: the reference groups of %s could not be read (%s: %s)", folder,
                     type(e).__name__, e)
        res = {"state": "unreadable", "why": f"{type(e).__name__}: {e}"[:200]}
    with _lock:
        if len(_ref_cache) > 500:
            _ref_cache.clear()
        _ref_cache[name] = (sig, res)
    return res


def _ref_compute(man: dict, mp: pathlib.Path) -> dict:
    """The signals of every key of the members file `mp` (one read: the columns the record names, a fixed-seed sample above REF_ROWS_MAX)."""
    import pandas as pd
    want = str(man.get("members_sha256") or "")
    if want:
        h = hashlib.sha256()
        with open(mp, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != want:
            return {"state": "rewritten"}
    kit = line_items.kit_module()
    cols = [c for c in REF_COLS if c in set(man.get("columns") or REF_COLS) or c == "key"]
    df, _keys = _deep_menu_members(kit, mp, cols, REF_ROWS_MAX)
    total = int(_num(man.get("rows")) or len(df))
    if "key" not in df.columns:
        return {"state": "unreadable", "why": "its members carry no key"}
    df = df.reset_index(drop=True)
    n = int(len(df))
    key = df["key"].astype(str)
    role = df["role"].astype(str).str.strip().str.casefold() if "role" in df.columns else pd.Series(["menu"] * n)
    menu = role == "menu"
    n_menu = int(menu.sum())
    menu_by = key[menu].value_counts()
    stated = _ref_bool(df["identified"]) if "identified" in df.columns else pd.Series([None] * n)
    known, unknown = stated.eq(True), stated.eq(False)
    open_by = key[menu & ~known].value_counts()
    unid = menu & unknown
    unid_by = key[unid].value_counts()
    unknown_by = key[unknown].value_counts()
    n_unid = int(unid.sum())
    unid_share = n_unid / n_menu if n_menu else 0.0
    price = pd.to_numeric(df["price"], errors="coerce") if "price" in df.columns else pd.Series([float("nan")] * n)
    sale = role == "sale"
    basis = "sold" if bool(sale.any()) else "price"
    pm = (sale if basis == "sold" else pd.Series([True] * n)) & (price > 0)
    pgrp = price[pm].groupby(key[pm])
    priced = pgrp.size()
    quant = pgrp.quantile([0.1, 0.5, 0.9]).unstack() if len(priced) else pd.DataFrame(columns=[0.1, 0.5, 0.9])
    won = pd.Series([False] * n)
    if "won" in df.columns:
        won = (role == "label") & _ref_bool(df["won"]).eq(True)
    settled = _ref_bool(df["settled"]).eq(True) if "settled" in df.columns else pd.Series([True] * n)
    sw = won & settled
    n_sw = int(sw.sum())
    sw_by = key[sw & ~known].value_counts()
    gw = cheap = pd.Series([False] * n)
    if {"item", "credited_item", "credited_price"} <= set(df.columns):
        cp = pd.to_numeric(df["credited_price"], errors="coerce")
        ci, it = df["credited_item"], df["item"]
        other = ci.notna() & it.notna() & (ci.astype(str) != it.astype(str))
        dear = won & (price > 0) & (cp > REF_GROUP_WIN_RATIO * price)
        gw, cheap = dear & ~known & other, dear & known
    gw_by = key[gw].value_counts()

    def win(i: Any) -> dict:
        t = df.at[i, "title"] if "title" in df.columns else None
        return {"title": str(t)[:120] if _ok(t) else "", "price": float(price[i]), "credited_price": float(cp[i])}

    flags: dict[str, list[str]] = {}

    def flag(keys: Any, signal: str) -> None:
        for k in keys:
            flags.setdefault(str(k), []).append(signal)

    told: Any = []
    if cheap.any():
        ids = df["item"].reindex((cp / price)[cheap].sort_values(ascending=False, kind="stable").index)
        told = ids[~(ids.duplicated() & ids.notna())].index

    spread = None
    if len(quant):
        ok = (priced >= REF_SPREAD_MIN_PRICED) & (quant[0.1] > 0)
        spread = (quant[0.9] / quant[0.1])[ok]
        flag(spread[spread > REF_SPREAD_MAX].index, "spread")
    if unid_share > REF_UNIDENTIFIED_MAX:
        flag(unid_by.index, "unidentified")
    if n_menu >= REF_MENU_ROWS_MIN:
        flag(open_by[open_by / n_menu > REF_MENU_SHARE_MAX].index, "menu_share")
    if n_sw >= REF_WINS_MIN:
        flag(sw_by[sw_by / n_sw > REF_WIN_SHARE_MAX].index, "win_share")
    flag(gw_by[gw_by >= REF_GROUP_WINS_MIN].index, "group_wins")
    flagged: dict[str, dict] = {}
    if flags:
        sub = df[key.isin(set(flags))]
        sub_price = price[sub.index]
        for k, part in sub.groupby(key[sub.index], sort=False):
            k = str(k)
            q = quant.loc[k] if k in quant.index else None
            nums = {"menu_rows": int(open_by.get(k, 0)),
                    "menu_share": round(float(open_by.get(k, 0)) / n_menu, 6) if n_menu else 0.0,
                    "unidentified": int(unid_by.get(k, 0)), "unidentified_all": int(unknown_by.get(k, 0)),
                    "priced": int(priced.get(k, 0)),
                    "basis": basis, "settled_wins": int(sw_by.get(k, 0)),
                    "win_share": round(float(sw_by.get(k, 0)) / n_sw, 6) if n_sw else 0.0,
                    "group_wins": int(gw_by.get(k, 0))}
            if q is not None:
                nums.update(p10=float(q[0.1]), p50=float(q[0.5]), p90=float(q[0.9]),
                            spread=round(float(q[0.9] / q[0.1]), 3) if q[0.1] > 0 else None)
            pp = sub_price[part.index]
            ranked = part.assign(_p=pp).sort_values("_p", na_position="last", kind="stable")
            m = int(ranked["_p"].notna().sum())
            picks = list(dict.fromkeys([0, m - 1, m // 2, m // 4, (3 * m) // 4])) if m else []
            idx = [ranked.index[i] for i in picks if 0 <= i < m]
            idx += [i for i in ranked.index[m:] if i not in idx][:max(0, REF_SAMPLES - len(idx))]
            samples = []
            for i in idx[:REF_SAMPLES]:
                r = df.loc[i]
                samples.append({"title": str(r["title"])[:120] if "title" in df.columns and _ok(r["title"]) else "",
                                "price": _num(float(price[i])) if price[i] == price[i] else None,
                                "role": str(role[i]),
                                **({"identified": _flag_of(r["identified"])} if "identified" in df.columns
                                   else {})})
            egs = [win(i) for i in part.index[gw[part.index].to_numpy()][:DEEP_EXAMPLES]]
            flagged[k] = {"signals": [s for s in REF_SIGNALS if s in flags[k]], "numbers": nums, "samples": samples,
                          "group_win_eg": egs}
    largest: dict[str, Any] = {}
    if spread is not None and len(spread):
        k = str(spread.idxmax())
        largest["spread"] = {"key": k, "x": round(float(spread.max()), 3)}
    if n_menu and len(menu_by):
        k = str(menu_by.idxmax())
        largest["menu_share"] = {"key": k, "share": round(float(menu_by.max()) / n_menu, 6)}
    return {"state": "ok", "rows": total, "read": n, "sampled": n < total, "menu_rows": n_menu,
            "unidentified": n_unid, "unidentified_share": round(unid_share, 6), "settled_wins": n_sw,
            "basis": basis, "keys": int(key.nunique()), "flagged": flagged, "largest": largest,
            "cheap_buys": len(told), "cheap_buy_eg": [win(i) for i in told[:DEEP_EXAMPLES]]}


def _ok(v: Any) -> bool:
    return not (v is None or (isinstance(v, float) and v != v)) and str(v).strip() != ""


def _ref_review(folder: pathlib.Path, fp: str) -> dict[str, dict]:
    try:
        p = folder / REF_REVIEW
        if p.is_symlink() or not p.is_file() or p.stat().st_size > REF_FILE_MAX:
            return {}
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(doc, dict) or str(doc.get("fingerprint") or "") != fp or not isinstance(doc.get("decisions"),
                                                                                              dict):
        return {}
    out: dict[str, dict] = {}
    for k, d in doc["decisions"].items():
        if not isinstance(d, dict) or d.get("decision") not in REF_DECISIONS:
            continue
        why = " ".join(str(d.get("why") or "").split())
        if len(why) < (REF_KEEP_WHY_MIN if d["decision"] == "keep" else REF_WHY_MIN):
            continue
        sig = [s for s in (d.get("signals") or []) if s in REF_SIGNALS] if isinstance(d.get("signals"), list) else []
        out[str(k)] = {**d, "why": why, "signals": sig}
    return out


def _ref_accepted(b: Any, fp: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    row = _business(b)
    if not row:
        return out
    try:
        acc = (row.get("meta") or {}).get(REF_ACCEPT_META)
        if isinstance(acc, dict) and str(acc.get("fingerprint") or "") == fp and isinstance(acc.get("keys"), dict):
            for k, sig in acc["keys"].items():
                out[str(k)] = {"signals": [s for s in (sig or []) if s in REF_SIGNALS], "by": acc.get("by") or "",
                               "numbers": (acc.get("numbers") or {}).get(k),
                               "reason": str(acc.get("reason") or ""), "at": acc.get("at"), "via": "member"}
    except Exception:
        pass
    try:
        from . import applicability
        chk = applicability.latest(row["id"], "pipeline") if row.get("id") else None
        if chk and chk.get("accepted_at") and any(isinstance(p, dict) and p.get("code") == REF_APPLICABILITY_CODE
                                                  for p in chk.get("problems") or []):
            for _hop in range(10):
                via = str(chk.get("accepted_via") or "")
                if not via.startswith("carried:"):
                    break
                chk = applicability.get(via.split(":", 1)[1]) or {}
            f = (chk.get("facts") or {}).get("reference_groups") or {}
            if str(f.get("fingerprint") or "") == fp and isinstance(f.get("flagged"), dict):
                for k, sig in f["flagged"].items():
                    out.setdefault(str(k), {"signals": [s for s in (sig or []) if s in REF_SIGNALS],
                                            "by": chk.get("accepted_by") or "", "reason": "",
                                            "numbers": (f.get("numbers") or {}).get(k),
                                            "at": chk.get("accepted_at"), "via": "pipeline check"})
    except Exception:
        pass
    return out


def _changed_signals(signals: list, current: dict, decision: dict) -> list:
    """A new issue or a change of price basis matters."""
    basis = (decision.get("numbers") or {}).get("basis")
    return [s for s in signals if s not in (decision.get("signals") or ())
            or (s == "spread" and basis and basis != current.get("basis"))]


def _ref_status(key: str, signals: list, review: dict, accepted: dict, numbers: dict) -> tuple[str, dict | None]:
    """Only the affected key needs another look when a signal changes materially."""
    acc = accepted.get(key)
    if acc is not None and not _changed_signals(signals, numbers, acc):
        return "accepted", acc
    d = review.get(key)
    if d is None:
        return "open", acc
    if d["decision"] == "keep":
        return ("open" if _changed_signals(signals, numbers, d) else "kept"), d
    return ("split_pending" if d["decision"] == "split" else "exclude_pending"), d


def _win_words(e: dict) -> str:
    return REF_WORDS["group_win_eg"].format(title=e.get("title") or REF_WORDS["no_title"],
                                            price=_num_words(e.get("price")),
                                            credited=_num_words(e.get("credited_price")))


def _signal_words(signal: str, nums: dict, an: dict, egs: list) -> str:
    if signal == "spread":
        return REF_WORDS["spread_sold" if nums.get("basis") == "sold" else "spread_price"].format(
            p10=_num_words(nums.get("p10")), p90=_num_words(nums.get("p90")),
            x=_times(float(nums.get("spread") or 0.0)), n=int(nums.get("priced") or 0))
    if signal == "unidentified":
        return REF_WORDS["unidentified"].format(
            u=int(nums.get("unidentified") or 0),
            share=_share((nums.get("unidentified") or 0) / an["menu_rows"]) if an.get("menu_rows") else "0%",
            total=_share(float(an.get("unidentified_share") or 0.0)))
    if signal == "menu_share":
        return REF_WORDS["menu_share"].format(n=int(nums.get("menu_rows") or 0), m=int(an.get("menu_rows") or 0),
                                              share=_share(float(nums.get("menu_share") or 0.0)))
    if signal == "win_share":
        return REF_WORDS["win_share"].format(n=int(nums.get("settled_wins") or 0), m=int(an.get("settled_wins") or 0),
                                             share=_share(float(nums.get("win_share") or 0.0)))
    return REF_WORDS["group_wins"].format(n=int(nums.get("group_wins") or 0), ratio=f"{REF_GROUP_WIN_RATIO:g}",
                                          eg="; ".join(_win_words(e) for e in egs[:2]) or "?")


def _sample_words(samples: list, n: int = 3) -> str:
    return ", ".join(REF_WORDS["sample"].format(title=(s.get("title") or REF_WORDS["no_title"])[:60],
                                                price=_num_words(s.get("price")) if s.get("price") is not None
                                                else "no price") for s in samples[:n])


def _group_columns(folder: pathlib.Path) -> list[str]:
    """Column names of the current menu and the historical menus that read like a group key (schema only, kept per file signature) — [] when none or unreadable."""
    out: list[str] = []
    try:
        from . import p34
        for t in ("current_menu", "menus"):
            p = p34.table_path(folder, t)
            if p is None:
                continue
            sig = _stat(p)
            with _lock:
                hit = _ref_cols.get(str(p))
            if hit and hit[0] == sig:
                names = hit[1]
            else:
                names = [n for n, _num_ in p34.table_columns(p) if _GROUP_COL_RE.search(str(n))]
                with _lock:
                    if len(_ref_cols) > 1000:
                        _ref_cols.clear()
                    _ref_cols[str(p)] = (sig, names)
            out += [n for n in names if n not in out]
    except Exception:
        return out
    return out


def _not_recorded_words(b: Any, folder: pathlib.Path) -> str:
    hints = []
    try:
        rec = _record(b)
        if rec and ((rec["section"].get("grouping") or {}).get("method") in line_items.GROUPED):
            hints.append(REF_WORDS["hint_lines"].format(rule=line_items.summary(rec["section"]) or WORDS["no_rule"]))
    except Exception:
        pass
    cols = _group_columns(folder)
    if cols:
        hints.append(REF_WORDS["hint_columns"].format(cols=_join([f"`{c}`" for c in cols[:3]])))
    return REF_WORDS["not_recorded"].format(hint="".join(hints))


def reference_check(b: Any, folder: Any = None, *, full: bool = False) -> dict | None:
    try:
        return _reference_check(b, folder, full)
    except Exception as e:
        _log.warning("grouping check: the reference groups were not checked for %s (%s: %s)", _bid(b),
                     type(e).__name__, e)
        return None


def _reference_check(b: Any, folder: Any, full: bool) -> dict | None:
    if not reference_enabled():
        return None
    folder = _ref_folder(b, folder)
    if folder is None:
        return None
    gate = _ref_gate_on()
    out: dict[str, Any] = {"state": "pass", "code": "", "detail": "", "recorded": False, "fingerprint": "",
                           "name": "", "rule": "", "keys": 0, "menu_rows": 0, "unidentified_share": 0.0,
                           "flagged": [], "open": 0, "gate": gate}
    man = _ref_manifest(folder)
    if man is None:
        out.update(state="warn", code=REF_NOT_RECORDED, detail=_not_recorded_words(b, folder))
        return out
    out["recorded"] = True
    if man.get("_unreadable"):
        out.update(state="warn", code=REF_UNREADABLE, detail=REF_WORDS["unreadable"].format(why=man["_unreadable"],
                                                                                             kit=KIT))
        return out
    fp = str(man["fingerprint"])
    out.update(fingerprint=fp, name=str(man.get("name") or "key")[:200], rule=str(man.get("rule") or "")[:1000])
    an = _ref_analyse(folder, man)
    if an.get("state") == "rewritten":
        out.update(state="fail" if gate else "warn", code=REF_REWRITTEN, detail=REF_WORDS["rewritten"].format(kit=KIT)
                   + ("" if gate else REF_WORDS["gate_off"].format(env=REF_GATE_ENV)))
        return out
    if an.get("state") != "ok":
        out.update(state="warn", code=REF_UNREADABLE, detail=REF_WORDS["unreadable"].format(
            why=str(an.get("why") or "?"), kit=KIT))
        return out
    out.update(keys=int(an["keys"]), menu_rows=int(an["menu_rows"]), unidentified_share=an["unidentified_share"],
               settled_wins=int(an["settled_wins"]), rows=int(an["rows"]), sampled=bool(an["sampled"]))
    review = _ref_review(folder, fp)
    accepted = _ref_accepted(b, fp)
    items = []
    for k, f in an["flagged"].items():
        status, d = _ref_status(k, f["signals"], review, accepted, f["numbers"])
        words = "; ".join(_signal_words(s, f["numbers"], an, f.get("group_win_eg") or []) for s in f["signals"])
        item = {"key": k, "signals": f["signals"], "status": status, "words": words, "numbers": f["numbers"],
                "samples": f["samples"]}
        if d is not None:
            item["decision"] = {x: d.get(x) for x in ("decision", "why", "signals", "at", "by", "reason", "via")
                                if d.get(x) not in (None, "")}
            if status == "open":
                item["reopened"] = _changed_signals(f["signals"], f["numbers"], d)
        items.append(item)
    rank = {"open": 0, "split_pending": 1, "exclude_pending": 1, "accepted": 2, "kept": 2}
    items.sort(key=lambda i: (rank.get(i["status"], 3), -len(i["signals"]), -i["numbers"].get("menu_rows", 0),
                              i["key"]))
    open_ = [i for i in items if i["status"] == "open"]
    pending = [i for i in items if i["status"] in ("split_pending", "exclude_pending")]
    resolved = [i for i in items if i["status"] in ("kept", "accepted")]
    out["open"] = len(open_) + len(pending)
    sampled = REF_WORDS["sampled"].format(n=int(an["read"]), of=int(an["rows"])) if an.get("sampled") else ""
    if open_ or pending:
        out["state"], out["code"] = ("fail" if gate else "warn"), (REF_UNREVIEWED if open_ else REF_NOT_REBUILT)
        if open_:
            shown = open_[:REF_DETAIL_KEYS]
            parts = [f"`{i['key']}` ({i['words']}"
                     + (REF_WORDS["reopened"].format(was=_join(i["decision"].get("signals") or ["—"]),
                                                     now=_join(i["reopened"])) if i.get("reopened") else "")
                     + (f"; e.g. {_sample_words(i['samples'])}" if i["samples"] else "") + ")" for i in shown]
            detail = REF_WORDS["fail_open"].format(
                n=len(open_), keys=int(an["keys"]), name=out["name"], items="; ".join(parts),
                are="is" if len(open_) == 1 else "are",
                more=REF_WORDS["more"].format(n=len(open_) - len(shown)) if len(open_) > len(shown) else "")
            if pending:
                detail += REF_WORDS["also_pending"].format(n=len(pending), keys=_join(
                    [f"`{i['key']}`" for i in pending[:REF_DETAIL_KEYS]]))
        else:
            what = {i["status"] for i in pending}
            one = len(pending) == 1
            detail = REF_WORDS["fail_pending"].format(
                n=len(pending), name=out["name"], groups="group" if one else "groups", are="is" if one else "are",
                they="it" if one else "they", were="was" if one else "were",
                what=" or ".join(REF_WORDS["what_split" if s == "split_pending" else "what_exclude"]
                                 for s in sorted(what, reverse=True)),
                items=", ".join(f"`{i['key']}` ({i['words']})" for i in pending[:REF_DETAIL_KEYS])
                + (REF_WORDS["more"].format(n=len(pending) - REF_DETAIL_KEYS) if len(pending) > REF_DETAIL_KEYS
                   else ""))
        out["detail"] = detail + sampled + ("" if gate else REF_WORDS["gate_off"].format(env=REF_GATE_ENV))
    elif resolved:
        parts = []
        for i in resolved[:REF_DETAIL_KEYS]:
            d = i.get("decision") or {}
            if i["status"] == "kept":
                parts.append(REF_WORDS["kept"].format(key=i["key"], why=str(d.get("why") or "")[:160]))
            else:
                reason = str(d.get("reason") or "")
                parts.append(REF_WORDS["accepted"].format(key=i["key"], by=d.get("by") or "the member",
                                                          reason=f": “{reason[:160]}”" if reason else ""))
        out["detail"] = REF_WORDS["pass_resolved"].format(
            keys=int(an["keys"]), name=out["name"], n=len(resolved),
            items="; ".join(parts) + (REF_WORDS["more"].format(n=len(resolved) - REF_DETAIL_KEYS)
                                      if len(resolved) > REF_DETAIL_KEYS else "")) + sampled
    else:
        bits = []
        lg = an.get("largest") or {}
        if lg.get("spread"):
            bits.append(REF_WORDS["largest_spread"].format(basis="sold-price" if an["basis"] == "sold" else "price",
                                                           x=_times(float(lg["spread"]["x"])),
                                                           key=lg["spread"]["key"]))
        if lg.get("menu_share"):
            bits.append(REF_WORDS["largest_share"].format(share=_share(float(lg["menu_share"]["share"])),
                                                          key=lg["menu_share"]["key"]))
        out["detail"] = REF_WORDS["pass_none"].format(keys=int(an["keys"]), name=out["name"],
                                                      menu=int(an["menu_rows"]),
                                                      largest=f" — {'; '.join(bits)}" if bits else "") + sampled
    if an.get("cheap_buys"):
        out["cheap_buys"] = REF_WORDS["cheap_buys"].format(ratio=f"{REF_GROUP_WIN_RATIO:g}", n=an["cheap_buys"],
                                                           eg="; ".join(_win_words(e) for e in an["cheap_buy_eg"]))
        out["detail"] += "; " + out["cheap_buys"]
    out["signals"] = {i["key"]: list(i["signals"]) for i in items}
    out["numbers"] = {i["key"]: {"basis": i["numbers"]["basis"]} for i in items
                      if "spread" in i["signals"] and i["numbers"].get("basis")}
    out["flagged"] = items[:REF_SHOW_KEYS] if full else (open_ + pending + resolved)[:REF_ROW_KEYS]
    if not full:
        for i in out["flagged"]:
            i["samples"] = i["samples"][:3]
    return out


def reference_rows(m: dict) -> list[dict]:
    try:
        g = m.get("reference_groups") if isinstance(m, dict) else None
        if not isinstance(g, dict) or g.get("state") not in ("pass", "warn", "fail"):
            return []
        return [{"check": REF_NAME, "state": g["state"], "detail": str(g.get("detail") or "")}]
    except Exception:
        return []


def reference_refusal_of(g: dict | None) -> dict | None:
    """{code, detail} of a reference review that FAILS — None otherwise."""
    if not isinstance(g, dict) or g.get("state") != "fail" or g.get("code") not in REF_CODES:
        return None
    return {"code": g["code"], "detail": str(g.get("detail") or "")}


def reference_refusal(b: Any, folder: Any = None) -> dict | None:
    try:
        return reference_refusal_of(reference_check(b, folder))
    except Exception:
        return None


def ready_refusal(b: Any) -> str | None:
    """Why `hcb menu ready` is refused: a flagged price-and-label group without a review decision (the words), or None."""
    r = reference_refusal(b)
    return None if r is None else f"the menu cannot be marked ready: {r['code']}: {r['detail']}"


def reference_facts(g: dict | None) -> dict | None:
    if not isinstance(g, dict) or not g.get("recorded") or not g.get("fingerprint"):
        return None
    return {"fingerprint": g["fingerprint"], "state": g.get("state") or "", "code": g.get("code") or "",
            "numbers": g.get("numbers") or {},
            "flagged": dict(g.get("signals") or {i["key"]: list(i.get("signals") or [])
                                                 for i in g.get("flagged") or []})}


def senior_lines(b: Any, folder: Any = None) -> list[str]:
    try:
        g = reference_check(b, folder, full=True)
        out = []
        for i in (g or {}).get("flagged") or []:
            d = i.get("decision") or {}
            if i["status"] == "kept":
                out.append(f"`{i['key']}` ({i['words']}): kept — {d.get('why') or ''}")
            elif i["status"] == "accepted":
                out.append(f"`{i['key']}` ({i['words']}): accepted by {d.get('by') or 'the member'}"
                           + (f" — {d['reason']}" if d.get("reason") else ""))
        return out + ([g["cheap_buys"]] if (g or {}).get("cheap_buys") else [])
    except Exception:
        return []


def record_review(b: Any, decisions: Any, *, run_id: str | None = None, now: float | None = None) -> dict:
    row = _business(b) or (b if isinstance(b, dict) else {})
    folder = _ref_folder(row or b, None)
    res = reference_check(row or b, folder, full=True) if folder is not None else None
    if res is None:
        raise ValueError([REF_WORDS["review_off"]])
    if not res.get("recorded"):
        raise ValueError([REF_WORDS["review_no_record"]])
    if res.get("code") in (REF_UNREADABLE, REF_REWRITTEN):
        raise ValueError([res["detail"]])
    flagged = {i["key"]: i for i in res.get("flagged") or []}
    if not flagged:
        raise ValueError([REF_WORDS["review_none"]])
    entries = decisions.get("decisions") if isinstance(decisions, dict) else decisions
    if not isinstance(entries, list) or not entries:
        raise ValueError([REF_WORDS["review_shape"]])
    errs: list[str] = []
    got: dict[str, tuple[str, str]] = {}
    eg = ", ".join(f"`{k}`" for k in list(flagged)[:DEEP_EXAMPLES]) + (" …" if len(flagged) > DEEP_EXAMPLES else "")
    for n, e in enumerate(entries[:1000]):
        where = f"decisions[{n}]"
        if not isinstance(e, dict):
            errs.append(REF_WORDS["review_item"].format(where=where))
            continue
        keys = e.get("keys") if e.get("keys") is not None else e.get("key")
        keys = [keys] if isinstance(keys, str) else keys
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            errs.append(REF_WORDS["review_keys"].format(where=where))
            continue
        dec = e.get("decision")
        why = " ".join(str(e.get("why") or "").split())
        if dec not in REF_DECISIONS:
            errs.append(REF_WORDS["review_decision"].format(where=where))
            continue
        need = REF_KEEP_WHY_MIN if dec == "keep" else REF_WHY_MIN
        if len(why) < need:
            errs.append(REF_WORDS["review_why_keep" if dec == "keep" else "review_why"].format(where=where, n=need))
        elif len(why) > REF_WHY_MAX:
            errs.append(REF_WORDS["review_why_long"].format(where=where, n=REF_WHY_MAX))
        for k in keys:
            k = k.strip()
            if k not in flagged:
                errs.append(REF_WORDS["review_unknown"].format(where=where, key=k, eg=eg))
            elif k in got:
                errs.append(REF_WORDS["review_twice"].format(where=where, key=k))
            elif dec == "exclude_unidentified" and not flagged[k]["numbers"].get("unidentified_all"):
                errs.append(REF_WORDS["review_no_unidentified"].format(where=where, key=k))
            else:
                got[k] = (dec, why)
    if errs:
        raise ValueError(errs)
    fp = str(res["fingerprint"])
    kept: dict[str, Any] = {}
    try:
        p = folder / REF_REVIEW
        old = json.loads(p.read_text(encoding="utf-8")) if p.is_file() and not p.is_symlink() and \
            p.stat().st_size <= REF_FILE_MAX else None
        if isinstance(old, dict) and str(old.get("fingerprint") or "") == fp and isinstance(old.get("decisions"), dict):
            kept = dict(old["decisions"])
    except Exception:
        kept = {}
    now = float(now or time.time())
    for k, (dec, why) in got.items():
        kept[k] = {"decision": dec, "why": why, "signals": list(flagged[k]["signals"]),
                   "numbers": flagged[k]["numbers"], "at": now, **({"run_id": run_id} if run_id else {})}
    doc = {"version": 1, "fingerprint": fp, "name": res.get("name") or "", "at": now, "decisions": kept}
    line_items._atomic(folder / REF_REVIEW, (json.dumps(doc, indent=1, ensure_ascii=False, default=str) + "\n")
                       .encode())
    return reference_check(row or b, folder, full=True) or res


def accept(b: Any, by: str, reason: Any, *, now: float | None = None) -> dict:
    from . import caller, events
    if not caller.is_member(by):
        raise PermissionError(REF_WORDS["accept_member"])
    why = " ".join(str(reason or "").split())
    if not REF_WHY_MIN <= len(why) <= REF_WHY_MAX:
        raise ValueError(REF_WORDS["accept_reason"])
    row = _business(b)
    if not row:
        raise ValueError(REF_WORDS["accept_nothing"])
    res = reference_check(row, None, full=True)
    if not res or not res.get("recorded") or not any(i["status"] not in ("kept", "accepted")
                                                     for i in res.get("flagged") or []):
        raise ValueError(REF_WORDS["accept_nothing"])
    rec = {"fingerprint": res["fingerprint"], "keys": dict(res.get("signals") or {}),
           "numbers": res.get("numbers") or {}, "by": by, "reason": why, "at": float(now or time.time())}
    db.merge_meta(row["id"], **{REF_ACCEPT_META: rec})
    try:
        events.emit("supervisor", f"the member accepted {len(rec['keys'])} flagged price-and-label group(s) of "
                                  f"`{res.get('name') or 'the key'}` as they stand: “{why[:300]}”",
                    business_id=row["id"])
        events.state(row["id"], "data")
    except Exception:
        pass
    return reference_check(db.business(row["id"]) or row, None, full=True) or res



def _limits() -> dict:
    return {"spread_max": REF_SPREAD_MAX, "spread_min_priced": REF_SPREAD_MIN_PRICED,
            "unidentified_max": REF_UNIDENTIFIED_MAX, "menu_share_max": REF_MENU_SHARE_MAX,
            "menu_rows_min": REF_MENU_ROWS_MIN, "win_share_max": REF_WIN_SHARE_MAX, "wins_min": REF_WINS_MIN,
            "group_win_ratio": REF_GROUP_WIN_RATIO, "group_wins_min": REF_GROUP_WINS_MIN,
            "keep_why_min": REF_KEEP_WHY_MIN}


def _cmd_show(ctx: dict, body: dict) -> dict:
    from .agent_api import _b
    b = _b(ctx)
    row = db.business(b["id"]) or b
    if not reference_enabled():
        return {"ok": True, "enabled": False, "note": REF_WORDS["review_off"]}
    wrote = line_items.write_kit(row)
    res = reference_check(row, None, full=True)
    if res is None:
        return {"ok": True, "enabled": False, "note": REF_WORDS["review_off"]}
    return {"ok": True, "check": REF_NAME, **res, "kit": KIT, "kit_written": wrote, "limits": _limits(),
            "review_file": REF_REVIEW, "how": REF_WORDS["how"]}


def _cmd_review(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    try:
        res = record_review(db.business(b["id"]) or b, (body or {}).get("decisions"), run_id=ctx.get("run_id"))
    except ValueError as e:
        raise Bad(e.args[0] if e.args and isinstance(e.args[0], list) else [str(e)]) from None
    n = len((body or {}).get("decisions") or [])
    _emit(ctx, "tool", f"price-and-label groups reviewed ({n} decision{'s' if n != 1 else ''}): {res['state']}"
          + (f" — {res['open']} still open" if res.get("open") else ""))
    return {"ok": True, "check": REF_NAME, **res,
            "note": REF_WORDS["review_note"].format(fp=res.get("fingerprint") or "")}


def register_agent_commands() -> None:
    """`hcb groups show` (the record's flagged keys with sample titles and prices; writes tools/hcb_grouping.py when missing) and `hcb groups review` (record_review)."""
    from .agent_api import handler
    handler("groups_show")(_cmd_show)
    handler("groups_review")(_cmd_review)


def _biz_or_404(bid: str) -> dict:
    row = db.business(bid)
    if not row:
        raise HTTPException(404, "unknown business")
    return row


if APIRouter is not None:
    router = APIRouter()

    @router.get("/api/businesses/{bid}/reference-groups")
    def get_reference_groups(bid: str):
        res = reference_check(_biz_or_404(bid), None, full=True)
        return {"enabled": False} if res is None else {"enabled": True, "check": REF_NAME, **res}

    @router.post("/api/businesses/{bid}/reference-groups/accept")
    def post_reference_accept(bid: str, request: Request, body: Any = Body(default={})):
        row = _biz_or_404(bid)
        from . import caller
        c = caller.of(request)
        if c["agent"]:
            raise HTTPException(403, REF_WORDS["accept_member"])
        try:
            res = accept(row, c["label"], (body or {}).get("reason") if isinstance(body, dict) else None)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return {"ok": True, "check": REF_NAME, **res}
else:
    router = None
