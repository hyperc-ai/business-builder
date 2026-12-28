from __future__ import annotations

import heapq
import math
import pathlib
from typing import Any

MODES = ("dump", "equalize", "preserve")
DEFAULT_MODE = "equalize"
MODE_WORDS = {"dump": "Dump price", "equalize": "Equalizing price shuffling", "preserve": "Market preservation"}
MODE_SHORT = {"dump": "Dump price", "equalize": "Equalizing", "preserve": "Market preservation"}
MODE_HOW = {
    "dump": "always offer below every competitor, never below our floor (cost + fees); the rivals' reaction (how "
            "fast, by how much) walks the price down — our units follow that price path",
    "equalize": "a repricer moves our price so that the sales spread evenly over every identified competitor: our "
                "units are the market's ÷ (competitors + 1)",
    "preserve": "rare, small price moves that do not move the market: our units are the market's × 1/3 ÷ the "
                "competitors (all of them with no competitor)",
}
ALLOCATIONS = ("winner_takes_all", "rotation", "buyer_choice")
ALLOCATION_WORDS = {"winner_takes_all": "the featured or lowest offer gets the sale",
                    "rotation": "offers within a band of the featured price share it",
                    "buyer_choice": "sales spread by rank, rating and shipping"}
MARKET_CLASSES = ("passive", "reactive", "aggressive")
RECOMMENDED = {"passive": "dump", "reactive": "equalize", "aggressive": "preserve"}
QUANTITIES = ("market_units", "units_ours", "competitors")
SOURCES = ("measured", "practitioner", "assumed")

CALIBRATION: dict[str, Any] = {
    "preserve_fraction": 1.0 / 3.0,
    "coverage_min": 0.5,
    "tolerance_rel": 0.01,
    "tolerance_abs": 0.01,
    "mismatch_share_max": 0.01,
    "sample_max": 2000,
    "pairs_max": 1_000_000,
    "median_keep": 20_000,
    "own_lots_min": 20,
}

TABLE_STEM = "research/competition"
TABLE_SUFFIXES = (".parquet", ".csv")
TABLE_COLS = ("item", "start", "end", "competitors", "market_units", "price_ref", "coverage")
TABLE_REQUIRED = ("item", "start", "end", "competitors", "market_units", "coverage")
UNIT_COLS = tuple(f"units_{m}" for m in MODES)
PROFIT_COLS = tuple(f"profit_{m}" for m in MODES)
EVIDENCE_COLS = ("item", "window_start", "window_end", "market_units", "units_ours", "units_cap", *UNIT_COLS,
                 *PROFIT_COLS, "competitors_t0", "competitors_mean", "window_coverage", "units_per_event")
RECONSTRUCTING = ("events", "vanished", "comps", "custom")
BATCH = 65536
EXAMPLES_MAX = 3
EPS = 1e-9

WORDS = {
    "table_missing": "the competition table research/competition.parquet (or .csv) is missing",
    "table_unread": "the competition table {file} could not be read ({why})",
    "table_cols": "the competition table {file} has no {cols} column{s} — one row per venue item per period: "
                  "item, start, end, competitors, market_units, coverage (price_ref optional)",
    "table_rows": "{n:,} row{s} of the competition table {file} have a missing or negative number, a coverage "
                  "outside 0..1 or an end not after the start (e.g. item {item})",
    "table_overlap": "{n:,} item{s} of the competition table {file} have periods that overlap (e.g. item {item}): one "
                     "row per item per period",
    "verdict": "{n:,} of {m:,} rows ({share}) are labelled against their own numbers: `sold` should be 1 exactly when "
               "units_ours (capped by units_cap) reaches the row's qty — e.g. menu {menu}, key {key}, qty {qty}: sold "
               "{sold}, units_ours {ours}",
    "over_market": "{n:,} row{s} credit us more units than the market sold in the window (units_ours > "
                   "market_units; e.g. menu {menu}, key {key})",
    "low_coverage": "{n:,} labelled row{s} have window_coverage below {min} (e.g. menu {menu}, key {key}): too few "
                    "readings for a defensible allocation — the outcome is blank (no row in the evidence)",
    "ours_mode": "{n:,} row{s} have units_ours different from units_{mode} (the instrument's mode, {words}; e.g. menu "
                 "{menu}, key {key}): units_ours is always the mode in force",
    "formula": "{n:,} of {m:,} rows recomputed from the competition table differ from the evidence ({what}; e.g. menu "
               "{menu}, key {key}: the evidence says {got}, the table gives {want}) — sum each period's value times "
               "the share of the period inside the row's window",
    "formula_items": "{n:,} of {m:,} rows sampled name an item the competition table does not hold (e.g. {item})",
    "dump_profit": "{n:,} row{s} make more under Dump price than under Equalizing while the assessment says the rivals "
                   "react within the window (e.g. menu {menu}, key {key}) — under a reaction the undercut does not "
                   "hold",
}



def fraction_of(v: Any = None) -> float:
    f = _f(v)
    return f if f is not None and 0 < f <= 1 else float(CALIBRATION["preserve_fraction"])


def share(mode: str, n: Any, fraction: Any = None) -> float | None:
    """Our share of the market's units with `n` competing offers under `mode` — None for `dump` (the robot's counterfactual: no formula) or an unknown mode / count."""
    c = _f(n)
    if c is None or c < 0:
        return None
    if mode == "equalize":
        return 1.0 / (c + 1.0)
    if mode == "preserve":
        f = fraction_of(fraction)
        return 1.0 if c <= f else f / c
    return None


def share_col(mode: str, n: Any, fraction: Any = None) -> Any:
    """`share` over an array of competitor counts (NaN where it is not defined)."""
    import numpy as np
    c = np.asarray(n, dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        if mode == "equalize":
            out = 1.0 / (c + 1.0)
        elif mode == "preserve":
            f = fraction_of(fraction)
            out = np.where(c <= f, 1.0, f / c)
        else:
            return np.full(c.shape, np.nan)
    return np.where(np.isfinite(c) & (c >= 0), out, np.nan)


def _f(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def close(a: Any, b: Any) -> bool:
    """Two numbers agree (CALIBRATION's tolerances); two blanks agree, a blank and a number do not."""
    x, y = _f(a), _f(b)
    if x is None or y is None:
        return x is None and y is None
    return abs(x - y) <= max(float(CALIBRATION["tolerance_abs"]),
                             float(CALIBRATION["tolerance_rel"]) * max(abs(x), abs(y)))


def close_col(a: Any, b: Any) -> Any:
    import numpy as np
    x, y = np.asarray(a, dtype="float64"), np.asarray(b, dtype="float64")
    both = np.isnan(x) & np.isnan(y)
    with np.errstate(invalid="ignore"):
        ok = np.abs(x - y) <= np.maximum(float(CALIBRATION["tolerance_abs"]),
                                         float(CALIBRATION["tolerance_rel"]) * np.maximum(np.abs(x), np.abs(y)))
    return both | (ok & np.isfinite(x) & np.isfinite(y))


def item_text(v: Any) -> str:
    if v is None or isinstance(v, bool):
        return "" if v is None else str(v)
    if isinstance(v, float):
        if v != v:
            return ""
        return str(int(v)) if v.is_integer() and abs(v) < 2 ** 63 else repr(v)
    s = str(v).strip()
    return "" if s.lower() in ("nan", "none", "null") else s


def item_col(s: Any) -> Any:
    """`item_text` over a column (a pandas Series) → an object array."""
    import numpy as np
    import pandas as pd
    s = s if isinstance(s, pd.Series) else pd.Series(s)
    if pd.api.types.is_integer_dtype(s.dtype):
        return s.astype("int64").astype(str).to_numpy(dtype=object)
    return np.array([item_text(v) for v in s.tolist()], dtype=object)


def in_items(it: Any, want: set) -> Any:
    """Which rows of `it` (item_col's object array) are among `want` (a set of item texts): one hash lookup a row, O(rows)."""
    import numpy as np
    return np.fromiter((v in want for v in it.tolist()), dtype=bool, count=len(it))



def window_sums(per: Any, lo: float, hi: float, mode: str | None = None, fraction: Any = None) -> dict:
    import numpy as np
    out = {"market_units": None, "units": None, "competitors": None, "coverage": None, "periods": 0}
    if per is None or not len(per) or not hi > lo:
        return out
    st, en, n, m, cov = (per[:, i] for i in range(5))
    length = en - st
    ov = np.clip(np.minimum(en, hi) - np.maximum(st, lo), 0.0, None)
    hit = (ov > 0) & (length > 0)
    if not hit.any():
        return out
    f = ov[hit] / length[hit]
    mu = m[hit] * f
    out["market_units"] = float(mu.sum())
    if mode in ("equalize", "preserve"):
        out["units"] = float((mu * share_col(mode, n[hit], fraction)).sum())
    out["competitors"] = float((n[hit] * ov[hit]).sum() / ov[hit].sum())
    out["coverage"] = float(min(1.0, (np.clip(cov[hit], 0.0, 1.0) * ov[hit]).sum() / (hi - lo)))
    out["periods"] = int(hit.sum())
    return out


def past_value(per: Any, t: float, window: float, shift: float, quantity: str, mode: str | None = None,
               fraction: Any = None) -> float | None:
    hi = float(t) - float(shift)
    got = window_sums(per, hi - float(window), hi, mode, fraction)
    return {"market_units": got["market_units"], "units_ours": got["units"],
            "competitors": got["competitors"]}.get(quantity)



def table_path(folder: Any) -> pathlib.Path | None:
    """research/competition.parquet, else .csv — None without one."""
    try:
        root = pathlib.Path(folder)
        for x in TABLE_SUFFIXES:
            p = root / f"{TABLE_STEM}{x}"
            if p.is_file():
                return p
    except (OSError, TypeError, ValueError):
        return None
    return None


def resolve_table(folder: Any, rel: Any) -> pathlib.Path | None:
    """A table path a declaration names (inside the business folder, a .parquet or .csv) — else the default one."""
    try:
        root = pathlib.Path(folder).resolve()
        if isinstance(rel, str) and rel.strip():
            p = (root / rel.strip()).resolve()
            if p.is_file() and p.suffix in TABLE_SUFFIXES and (p == root or root in p.parents):
                return p
    except (OSError, TypeError, ValueError):
        pass
    return table_path(folder)


def _columns(path: pathlib.Path) -> list[str] | None:
    try:
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            return list(pq.ParquetFile(path).schema_arrow.names)
        import pandas as pd
        return list(pd.read_csv(path, nrows=0).columns)
    except Exception:
        return None


def batches(path: pathlib.Path, wanted: tuple, rows: int = BATCH):
    """The table `wanted` columns (those it has) a batch at a time — parquet or csv."""
    names = _columns(path) or []
    cols = [c for c in wanted if c in names]
    if not cols:
        return
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        for rb in pq.ParquetFile(path, pre_buffer=False).iter_batches(batch_size=rows, columns=cols):
            yield rb.to_pandas()
    else:
        import pandas as pd
        yield from pd.read_csv(path, usecols=cols, chunksize=rows, low_memory=False)


def _num(df: Any, col: str) -> Any:
    import numpy as np
    import pandas as pd
    if col not in df.columns:
        return np.full(len(df), np.nan)
    return pd.to_numeric(df[col], errors="coerce").to_numpy(dtype="float64")


def _period_rows(path: Any, items: Any, info: dict):
    """The competition table's readable rows of `items` (None: every item), a batch at a time: (their item texts, their (k, 5) numbers — start, end, competitors, market_units, coverage)."""
    import numpy as np
    want = None if items is None else {str(x) for x in items}
    for df in batches(pathlib.Path(path), TABLE_REQUIRED):
        info["rows"] += len(df)
        it = item_col(df["item"]) if "item" in df.columns else np.full(len(df), "", dtype=object)
        st, en = _num(df, "start"), _num(df, "end")
        n, m, cov = _num(df, "competitors"), _num(df, "market_units"), _num(df, "coverage")
        ok = (it != "") & np.isfinite(st) & np.isfinite(en) & (en > st) & np.isfinite(n) & (n >= 0) \
            & np.isfinite(m) & (m >= 0) & np.isfinite(cov) & (cov >= 0) & (cov <= 1)
        if (~ok).any():
            info["bad"] += int((~ok).sum())
            if info["bad_item"] is None:
                info["bad_item"] = str(it[np.flatnonzero(~ok)[0]])[:60]
        keep = ok if want is None else ok & in_items(it, want)
        if keep.any():
            yield it[keep], np.column_stack([st, en, n, m, cov])[keep]


def items_present(path: Any, items: Any) -> tuple[set, dict]:
    info = {"rows": 0, "bad": 0, "bad_item": None, "error": None}
    seen: set[str] = set()
    if path is None:
        info["error"] = "missing"
        return seen, info
    try:
        for it, _ in _period_rows(path, items, info):
            seen.update(it.tolist())
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"[:200]
    return seen, info


def read_periods(path: Any, items: Any = None) -> tuple[dict, dict]:
    import numpy as np
    out: dict[str, Any] = {}
    info = {"rows": 0, "bad": 0, "bad_item": None, "error": None}
    if path is None:
        info["error"] = "missing"
        return out, info
    code: dict[str, int] = {}
    codes, blocks = [], []
    try:
        for it, block in _period_rows(path, items, info):
            codes.append(np.fromiter((code.setdefault(x, len(code)) for x in it.tolist()), dtype="int64", count=len(it)))
            blocks.append(block)
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"[:200]
        return out, info
    if not blocks:
        return out, info
    who, rows = np.concatenate(codes), np.concatenate(blocks)
    del codes, blocks
    order = np.lexsort((rows[:, 0], who))
    rows = rows[order]
    ends = np.cumsum(np.bincount(who, minlength=len(code)))
    for item, k in code.items():
        out[item] = rows[ends[k - 1] if k else 0:ends[k]]
    return out, info


def table_check(path: Any, items: Any = None) -> dict:
    import numpy as np
    res: dict[str, Any] = {"rows": 0, "items": 0, "start": None, "end": None, "errors": [], "warnings": []}
    if path is None:
        res["errors"].append(WORDS["table_missing"])
        return res
    p = pathlib.Path(path)
    names = _columns(p)
    if names is None:
        res["errors"].append(WORDS["table_unread"].format(file=p.name, why="unreadable"))
        return res
    lack = [c for c in TABLE_REQUIRED if c not in names]
    if lack:
        res["errors"].append(WORDS["table_cols"].format(file=p.name, cols=", ".join(lack), s="" if len(lack) == 1
                                                        else "s"))
        return res
    seen: set[str] = set()
    bad, bad_item = 0, None
    lo, hi = math.inf, -math.inf
    try:
        for df in batches(p, TABLE_REQUIRED):
            res["rows"] += len(df)
            it = item_col(df["item"])
            st, en = _num(df, "start"), _num(df, "end")
            n, m, cov = _num(df, "competitors"), _num(df, "market_units"), _num(df, "coverage")
            ok = (it != "") & np.isfinite(st) & np.isfinite(en) & (en > st) & np.isfinite(n) & (n >= 0) \
                & np.isfinite(m) & (m >= 0) & np.isfinite(cov) & (cov >= 0) & (cov <= 1)
            if (~ok).any():
                bad += int((~ok).sum())
                bad_item = bad_item or str(it[np.flatnonzero(~ok)[0]])[:60]
            if ok.any():
                seen.update(it[ok].tolist())
                lo, hi = min(lo, float(st[ok].min())), max(hi, float(en[ok].max()))
    except Exception as e:
        res["errors"].append(WORDS["table_unread"].format(file=p.name, why=f"{type(e).__name__}: {e}"[:200]))
        return res
    res["items"] = len(seen)
    if seen:
        res["start"], res["end"] = lo, hi
    del seen
    if bad:
        res["errors"].append(WORDS["table_rows"].format(n=bad, s="" if bad == 1 else "s", file=p.name, item=bad_item))
    if items:
        periods, info = read_periods(p, items)
        lap, lap_item = 0, None
        for item, a in periods.items():
            if len(a) > 1 and (a[1:, 0] < a[:-1, 1] - EPS).any():
                lap += 1
                lap_item = lap_item or item
        if lap:
            res["errors"].append(WORDS["table_overlap"].format(n=lap, s="" if lap == 1 else "s", file=p.name,
                                                               item=str(lap_item)[:60]))
        del periods
    return res



def _empty_stats() -> dict:
    return {"rows": 0, "direct": 0, "rows_units": 0, "market_units": 0.0, "units_ours": 0.0, "verdict_mismatch": 0,
            "verdict_checked": 0, "verdict_examples": [], "over_market": 0, "over_examples": [], "low_coverage": 0,
            "low_examples": [], "ours_mode": 0, "ours_mode_examples": [], "dump_profit": 0, "dump_examples": [],
            "modes": {m: {"rows": 0, "units": 0.0, "market_units": 0.0, "rows_sold": 0, "rows_with_profit": 0,
                          "rows_profitable": 0} for m in MODES}}


def _eg(df: Any, mask: Any, cols: tuple = ("menu", "key", "qty")) -> list[dict]:
    import numpy as np
    out = []
    for i in np.flatnonzero(mask)[:EXAMPLES_MAX]:
        out.append({c: _plain(df[c].iloc[int(i)]) for c in cols if c in df.columns})
    return out


def _plain(v: Any) -> Any:
    if hasattr(v, "item"):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v if isinstance(v, (int, float, str)) or v is None else str(v)


def single_disappearance(qty, market, own):
    """Classify the demand before applying inventory caps."""
    import numpy as np
    return (qty == 1) & np.logical_not(market > 1) & np.logical_not(own > 1)


class Summary:
    """The competition numbers of an evidence file, a batch at a time (`add`), per method and in all (`result`)."""

    def __init__(self, mode: str | None, *, fraction: Any = None, react: bool = False):
        self.mode = mode if mode in MODES else None
        self.fraction = fraction_of(fraction)
        self.react = bool(react)
        self.cov_min = float(CALIBRATION["coverage_min"])
        self.methods: dict[str, dict] = {}
        self.total = _empty_stats()
        self.pairs: list = []
        self.pair_mids: dict[str, int] = {}
        self.pairs_seen = self.pairs_held = 0
        self.pairs_full = False
        self.comp_h = None
        self.comp_v = None
        self.sample: list[tuple[int, int, dict]] = []
        self.seq = 0
        self.columns: set[str] = set()

    def add(self, df: Any, hashes: Any) -> None:
        """One batch of scored rows (the evidence columns + `family`, `method`) and their row hashes."""
        import numpy as np
        if df is None or not len(df):
            return
        fam = df["family"].astype(str).to_numpy(dtype=object) if "family" in df.columns else \
            np.full(len(df), "", dtype=object)
        rec = np.isin(fam, RECONSTRUCTING)
        if not rec.any():
            return
        df = df[rec].reset_index(drop=True)
        h = np.asarray(hashes, dtype=np.uint64)[rec]
        self.columns.update(str(c) for c in df.columns)
        meth = df["method"].fillna("").astype(str).str.strip().to_numpy(dtype=object) if "method" in df.columns \
            else np.full(len(df), "", dtype=object)
        qty = _num(df, "qty")
        sold_v = _num(df, "sold")
        sold = np.where(np.isnan(sold_v), 1.0, sold_v) == 1.0
        ours, market, cap = _num(df, "units_ours"), _num(df, "market_units"), _num(df, "units_cap")
        cov = _num(df, "window_coverage")
        capped = np.where(np.isfinite(cap), np.minimum(ours, cap), ours)
        units = {m: _num(df, f"units_{m}") for m in MODES}
        profit = {m: _num(df, f"profit_{m}") for m in MODES}
        single = (fam[rec] == "vanished") & single_disappearance(qty, market, ours)
        direct = single & ~np.logical_or.reduce([np.isfinite(u) for u in units.values()])
        for mid in sorted(set(meth.tolist())):
            sel = meth == mid
            for st in (self.methods.setdefault(mid, _empty_stats()), self.total):
                st["direct"] += int((sel & direct).sum())
                self._stats(st, df, sel, qty, sold, ours, market, cap, capped, cov, units, profit, single)
        self._pairs(meth, df, qty, units, cap, np.where(single, sold.astype(float), capped))
        comp = _num(df, "competitors_mean")
        okc = np.isfinite(comp)
        if okc.any():
            hh = h[okc] if self.comp_h is None else np.concatenate([self.comp_h, h[okc]])
            vv = comp[okc] if self.comp_v is None else np.concatenate([self.comp_v, comp[okc]])
            keep = int(CALIBRATION["median_keep"])
            if len(hh) > keep:
                idx = np.argpartition(hh, keep - 1)[:keep]
                hh, vv = hh[idx], vv[idx]
            self.comp_h, self.comp_v = hh, vv
        need = ("item", "window_start", "window_end")
        if all(c in df.columns for c in need):
            ws, we = _num(df, "window_start"), _num(df, "window_end")
            it = item_col(df["item"])
            okr = ~direct & (it != "") & np.isfinite(ws) & np.isfinite(we) & (we > ws)
            cols = ("menu", "key", "qty", "method", "item", "window_start", "window_end", "market_units",
                    "units_ours", *UNIT_COLS)
            most = int(CALIBRATION["sample_max"])
            have = [c for c in cols if c in df.columns]
            idx = np.flatnonzero(okr)
            if len(idx) > most:
                idx = idx[np.argpartition(h[idx], most - 1)[:most]]
            arrays = {c: df[c].to_numpy() for c in have}
            for i in sorted(idx.tolist()):
                key = -int(h[i])
                self.seq += 1
                if len(self.sample) >= most and not (key, self.seq) > self.sample[0][:2]:
                    continue
                row = {c: _plain(arrays[c][i]) for c in have}
                row["item"] = str(it[i])
                self._keep(self.sample, most, (key, self.seq, row))

    @staticmethod
    def _keep(heap: list, most: int, entry: tuple) -> None:
        if len(heap) < most:
            heapq.heappush(heap, entry)
        elif entry > heap[0]:
            heapq.heapreplace(heap, entry)

    def _stats(self, st: dict, df: Any, sel: Any, qty: Any, sold: Any, ours: Any, market: Any, cap: Any,
               capped: Any, cov: Any, units: dict, profit: dict, single: Any) -> None:
        import numpy as np
        st["rows"] += int(sel.sum())
        has = sel & np.isfinite(ours)
        st["rows_units"] += int(has.sum())
        both = has & np.isfinite(market)
        st["market_units"] += float(np.nansum(market[both]))
        st["units_ours"] += float(np.nansum(ours[both]))
        verdict = capped >= qty - 1e-6
        checked = sel & np.isfinite(qty) & (has | single)
        impossible = (cap < qty - 1e-6) | (market == 0) | (ours == 0) | (_num(df, "sale_share") == 0)
        bad = checked & np.where(single, sold & impossible, verdict != sold)
        st["verdict_checked"] += int(checked.sum())
        st["verdict_mismatch"] += int(bad.sum())
        if bad.any() and len(st["verdict_examples"]) < EXAMPLES_MAX:
            for j in np.flatnonzero(bad)[:EXAMPLES_MAX - len(st["verdict_examples"])]:
                e = {c: _plain(df[c].iloc[int(j)]) for c in ("menu", "key", "qty") if c in df.columns}
                e.update(sold=int(sold[j]), units_ours=_plain(ours[j]), units_cap=_plain(cap[j]))
                st["verdict_examples"].append(e)
        with np.errstate(invalid="ignore"):
            over = both & (ours > market + np.maximum(float(CALIBRATION["tolerance_abs"]),
                                                      float(CALIBRATION["tolerance_rel"]) * market))
        st["over_market"] += int(over.sum())
        if over.any() and len(st["over_examples"]) < EXAMPLES_MAX:
            st["over_examples"] = (st["over_examples"] + _eg(df, over))[:EXAMPLES_MAX]
        low = sel & ~(single & sold) & np.isfinite(cov) & (cov < self.cov_min)
        st["low_coverage"] += int(low.sum())
        if low.any() and len(st["low_examples"]) < EXAMPLES_MAX:
            st["low_examples"] = (st["low_examples"] + _eg(df, low))[:EXAMPLES_MAX]
        if self.mode:
            um = units[self.mode]
            off = has & np.isfinite(um) & ~close_col(ours, um)
            st["ours_mode"] += int(off.sum())
            if off.any() and len(st["ours_mode_examples"]) < EXAMPLES_MAX:
                st["ours_mode_examples"] = (st["ours_mode_examples"] + _eg(df, off))[:EXAMPLES_MAX]
        for m in MODES:
            u = units[m]
            ok = sel & np.isfinite(u)
            ms = st["modes"][m]
            ms["rows"] += int(ok.sum())
            ms["units"] += float(np.nansum(u[ok & np.isfinite(market)]))
            ms["market_units"] += float(np.nansum(market[ok & np.isfinite(market)]))
            uc = np.where(np.isfinite(cap), np.minimum(u, cap), u)
            ms["rows_sold"] += int((ok & np.isfinite(qty) & (uc >= qty - 1e-6)).sum())
            pr = profit[m]
            okp = sel & np.isfinite(pr)
            ms["rows_with_profit"] += int(okp.sum())
            ms["rows_profitable"] += int((okp & (pr > 0)).sum())
        if self.react:
            pd_, pe = profit["dump"], profit["equalize"]
            with np.errstate(invalid="ignore"):
                win = sel & np.isfinite(pd_) & np.isfinite(pe) & (pd_ > pe + float(CALIBRATION["tolerance_abs"]))
            st["dump_profit"] += int(win.sum())
            if win.any() and len(st["dump_examples"]) < EXAMPLES_MAX:
                st["dump_examples"] = (st["dump_examples"] + _eg(df, win))[:EXAMPLES_MAX]

    def _pairs(self, meth: Any, df: Any, qty: Any, units: dict, cap: Any, capped: Any) -> None:
        import numpy as np
        from . import p34
        if self.pairs_full or "menu" not in df.columns or "key" not in df.columns:
            return
        ok = qty == qty
        if not ok.any():
            return
        sells = {m: np.where(np.isfinite(cap), np.minimum(units[m], cap), units[m]) >= qty - 1e-6 for m in MODES}
        has = {m: np.isfinite(units[m]) for m in MODES}
        flags = (capped >= qty - 1e-6).astype("int16")
        for j, m in enumerate(MODES):
            flags |= (has[m].astype("int16") | (has[m] & sells[m]).astype("int16") << 1) << (1 + 2 * j)
        who = np.fromiter((self.pair_mids.setdefault(x, len(self.pair_mids)) for x in meth.tolist()), dtype="int32",
                          count=len(meth))
        at = p34._hashes(df["menu"].astype(str)) * np.uint64(0x9E3779B97F4A7C15) + p34._hashes(df["key"].astype(str))
        self.pairs.append((who[ok], at[ok], qty[ok], flags[ok]))
        self.pairs_seen += int(ok.sum())
        if self.pairs_seen > max(2 * self.pairs_held, 1 << 18):
            self._fold_pairs()

    def _fold_pairs(self) -> None:
        """One row a pair: its smallest qty, the first of them in the file's order."""
        import numpy as np
        if not self.pairs:
            return
        who, at, qty, flags = (np.concatenate(c) for c in zip(*self.pairs))
        order = np.lexsort((qty, at, who))
        who, at = who[order], at[order]
        first = np.ones(len(order), dtype=bool)
        first[1:] = (who[1:] != who[:-1]) | (at[1:] != at[:-1])
        self.pairs = [(who[first], at[first], qty[order][first], flags[order][first])]
        self.pairs_seen = self.pairs_held = int(first.sum())
        if self.pairs_held > int(CALIBRATION["pairs_max"]):
            self.pairs_full, self.pairs = True, []

    def sample_rows(self) -> list[dict]:
        """The rows kept for the recomputation, smallest hash first (the same rows whatever BATCH is)."""
        return [r for _h, _s, r in sorted(self.sample, key=lambda e: (-e[0], e[1]))]

    def result(self) -> dict:
        import numpy as np
        med = float(np.median(self.comp_v)) if self.comp_v is not None and len(self.comp_v) else None
        items: dict[str, dict] = {}
        if not self.pairs_full:
            self._fold_pairs()
        if self.pairs:
            who, _at, _qty, flags = self.pairs[0]
            for mid, code in self.pair_mids.items():
                f = flags[who == code]
                for target in ((mid, "") if mid else ("",)) if len(f) else ():
                    d = items.setdefault(target, {"items": 0, "mine": 0, **{m: [0, 0] for m in MODES}})
                    d["items"] += len(f)
                    d["mine"] += int((f & 1).sum())
                    for j, m in enumerate(MODES):
                        d[m][0] += int((f >> (1 + 2 * j) & 1).sum())
                        d[m][1] += int((f >> (2 + 2 * j) & 1).sum())

        def done(st: dict, mid: str) -> dict:
            out = {k: v for k, v in st.items() if k != "modes"}
            out["share"] = round(st["units_ours"] / st["market_units"], 6) if st["market_units"] > 0 else None
            out["competitors_median"] = med if mid == "" else None
            it = items.get(mid)
            out["items"] = None if it is None else it["items"]
            out["items_min_lot_sold"] = None if it is None else it["mine"]
            modes = {}
            for m in MODES:
                ms = dict(st["modes"][m])
                ms["share"] = round(ms["units"] / ms["market_units"], 6) if ms["market_units"] > 0 else None
                ms["items"] = None if it is None or not it[m][0] else it[m][0]
                ms["items_min_lot_sold"] = None if it is None or not it[m][0] else it[m][1]
                modes[m] = ms
            out["modes"] = modes
            return out

        return {"mode": self.mode, "fraction": self.fraction,
                "columns": sorted(c for c in self.columns if c in EVIDENCE_COLS),
                "total": done(self.total, ""), "methods": {mid: done(st, mid) for mid, st in self.methods.items()},
                "pairs_cut": bool(self.pairs_full)}



def sample_check(path: Any, rows: list[dict], mode: str | None, fraction: Any = None) -> dict:
    import numpy as np
    res: dict[str, Any] = {"checked": 0, "items_missing": 0, "item_example": None, "market_mismatch": 0,
                           "ours_mismatch": None if mode == "dump" or mode not in MODES else 0,
                           "modes_mismatch": {"equalize": 0, "preserve": 0}, "examples": [], "error": None}
    if not rows:
        return res
    if path is None:
        res["error"] = WORDS["table_missing"]
        return res
    per, info = read_periods(path, {r["item"] for r in rows})
    if info["error"]:
        res["error"] = WORDS["table_unread"].format(file=pathlib.Path(str(path)).name, why=info["error"])
        return res
    for r in rows:
        a = per.get(r["item"])
        if a is None:
            res["items_missing"] += 1
            res["item_example"] = res["item_example"] or r["item"]
            continue
        lo, hi = float(r["window_start"]), float(r["window_end"])
        res["checked"] += 1
        got = window_sums(a, lo, hi)
        what = []
        if _f(r.get("market_units")) is not None and not close(r["market_units"], got["market_units"] or 0.0):
            res["market_mismatch"] += 1
            what.append(("market_units", r["market_units"], got["market_units"]))
        for m in ("equalize", "preserve"):
            want = window_sums(a, lo, hi, m, fraction)["units"]
            have = r.get(f"units_{m}")
            if _f(have) is not None and not close(have, want or 0.0):
                res["modes_mismatch"][m] += 1
                what.append((f"units_{m}", have, want))
            if mode == m and _f(r.get("units_ours")) is not None and not close(r["units_ours"], want or 0.0):
                res["ours_mismatch"] += 1
                what.append(("units_ours", r["units_ours"], want))
        if what and len(res["examples"]) < EXAMPLES_MAX:
            col, have, want = what[0]
            res["examples"].append({"menu": r.get("menu"), "key": r.get("key"), "what": col,
                                    "got": _plain(have), "want": None if want is None else round(float(want), 6)})
    del per
    return res


def findings(summary: dict | None, sample: dict | None, *, where: str = "") -> list[dict]:
    """The checks of the score step's numbers as findings [{code, share, words}] — the caller decides warn or refuse (competition_check: before the business's competition pass a warning, after it an error)."""
    out: list[dict] = []
    try:
        if not isinstance(summary, dict):
            return out
        t = summary.get("total") or {}
        lim = float(CALIBRATION["mismatch_share_max"])
        mode = summary.get("mode")
        n_chk = int(t.get("verdict_checked") or 0)
        bad = int(t.get("verdict_mismatch") or 0)
        if n_chk and bad / n_chk > lim:
            e = (t.get("verdict_examples") or [{}])[0]
            out.append({"code": "verdict", "share": bad / n_chk, "words": WORDS["verdict"].format(
                n=bad, m=n_chk, share=f"{bad / n_chk:.1%}", menu=e.get("menu"), key=e.get("key"), qty=e.get("qty"),
                sold=e.get("sold"), ours=e.get("units_ours"))})
        for code, key, ex in (("over_market", "over_market", "over_examples"),
                              ("low_coverage", "low_coverage", "low_examples")):
            n = int(t.get(key) or 0)
            if n:
                e = (t.get(ex) or [{}])[0]
                out.append({"code": code, "share": n / max(1, int(t.get("rows") or 0)), "words": WORDS[code].format(
                    n=n, s="" if n == 1 else "s", menu=e.get("menu"), key=e.get("key"),
                    min=CALIBRATION["coverage_min"])})
        n = int(t.get("ours_mode") or 0)
        if n and mode:
            e = (t.get("ours_mode_examples") or [{}])[0]
            out.append({"code": "ours_mode", "share": n / max(1, int(t.get("rows_units") or 0)),
                        "words": WORDS["ours_mode"].format(n=n, s="" if n == 1 else "s", mode=mode,
                                                           words=MODE_SHORT.get(mode, mode), menu=e.get("menu"),
                                                           key=e.get("key"))})
        n = int(t.get("dump_profit") or 0)
        if n:
            e = (t.get("dump_examples") or [{}])[0]
            out.append({"code": "dump_profit", "share": n / max(1, int(t.get("rows") or 0)),
                        "words": WORDS["dump_profit"].format(n=n, s="" if n == 1 else "s", menu=e.get("menu"),
                                                             key=e.get("key"))})
        if isinstance(sample, dict) and sample.get("checked"):
            m = int(sample["checked"])
            worst = max(int(sample.get("market_mismatch") or 0), int(sample.get("ours_mismatch") or 0),
                        *(int(v or 0) for v in (sample.get("modes_mismatch") or {}).values()))
            if worst and worst / m > lim:
                e = (sample.get("examples") or [{}])[0]
                out.append({"code": "formula", "share": worst / m, "words": WORDS["formula"].format(
                    n=worst, m=m, what=e.get("what"), menu=e.get("menu"), key=e.get("key"), got=e.get("got"),
                    want=e.get("want"))})
        if isinstance(sample, dict) and sample.get("items_missing"):
            total = int(sample.get("checked") or 0) + int(sample["items_missing"])
            out.append({"code": "items_missing", "share": int(sample["items_missing"]) / max(1, total),
                        "words": WORDS["formula_items"].format(n=int(sample["items_missing"]), m=total,
                                                               item=sample.get("item_example"))})
        if isinstance(sample, dict) and sample.get("error"):
            out.append({"code": "table", "share": 1.0, "words": str(sample["error"])})
    except Exception:
        return out
    if where:
        for f in out:
            f["words"] = f"{where}: {f['words']}"
    return out


def wins_sentence(stats: dict | None, mode: str | None) -> str | None:
    try:
        if not isinstance(stats, dict) or not stats.get("market_units") or stats.get("direct") == stats.get("rows", -1):
            return None
        sh = float(stats["units_ours"]) / float(stats["market_units"])
        med = stats.get("competitors_median")
        tail = f"{MODE_SHORT.get(mode or '', 'no mode stated')}"
        if med is not None:
            tail += f", {med:g} competitor{'s' if med != 1 else ''} in the median"
        return (f"We win {sh:.0%} of the venue's reconstructed sales ({stats['units_ours']:,.0f} of "
                f"{stats['market_units']:,.0f} units) — {tail}.")
    except (TypeError, ValueError, ZeroDivisionError):
        return None
