"""The history's profile — sizes, value and outcomes per historical menu — computed in a short-lived process of its own."""
from __future__ import annotations

import hashlib
import json
import math
import pathlib
import re
import sys
import time
from typing import Any

CLASSES = ("observed", "calculated", "speculated", "ours", "unstated", "none")
MENU_COLS = ("T", "menu", "key", "qty", "unit_cost", "profit", "label_source")
DICT_COLS = ("key", "label_source", "sale_source")
MENUS_KEPT = 2000
UNKNOWN_KEPT = 10
VERSION = 5
EXIT_BATCH = 262_144
PAIR_CHUNK = 4_000_000
EXIT_VALUES = 512
EXIT_ENDS = 128
EXIT_ENDS_SHARE = 0.02
EXIT_ENDS_MAX = 2048
EXIT_QUANTILES = 201
_RANK = (1, 2, 3, 0, 4, 5)
_RANK_CLASS = (3, 0, 1, 2, 4, 5)
AUDIT_COLS = ("key", "T", "menu", "qty", "unit_cost", "profit", "label_source", "label_method")
AUDIT_METHODS = 50
AUDIT_VOCAB = 1000
OTHER = "(other)"
PLAUS_COLS = ("key", "T", "menu", "qty", "unit_cost", "unit_price", "profit", "label_method")
CEILING_SLACK = 0.10
OUTLIER_MULTIPLE = 5.0
OUTLIER_COST = 10.0
TOP_SHARE = 0.01
PLAUS_EXAMPLES = 5
OUTLIER_SALES_MAX = 200_000
TAPE_KEYS_MAX = 5_000_000
_WIN_EDGES = None
_POLICY_BLANKS = (2, 4)
AUDIT_WORD_MAX = 140
SPLIT_MIN_SIDE = 5
SPLIT_MIN_MENUS = 10
SPLIT_MIN_DEALS = 30
SPLIT_MIN_FEW = 5
SPLIT_MIN_SHARE = 0.01
FIRST_DELAY_TOP = 5
CHECK_COLS = ("key", "menu", "qty", "label_method", "profit")
CHECK_NEED = ("key", "label_method", "profit")
CHECK_SUFFIXES = (".parquet", ".csv")
KEY_TEXT_ROWS = 250_000
CHECK_METHODS = 50
CHECK_ROWS_MAX = 2_000_000
CHECK_PAIRS = 50
CHECK_BANDS = 5
ERR_BIN = 0.02
ERR_SPAN = 2.0
LADDER = 5
QTY_TOL = 1e-6
FEATURES_MAX = 200
FEATURE_CELLS = 2_000_000
FEATURE_SPAN = 1_048_576
ONLY_MIN = 30
ONLY_KEPT = 10
SCORES_COLS = ("key", "T", "menu", "qty", "profit", "label_source", "label_method")
SCORES_BATCH = 65_536
SCORES_HIST = 10
SCORES_V = 2
SCORES_QTYS = 4096
SCORES_MENUS = 4096
SCORES_REFS = 64
SCORES_COUNTED = ("labelled", "blanked", "matched", "no_score", "spec_labelled", "base", "cum", "off", "hist",
                  "by_family", "refs")
REF_MARK = "ref:"
REF_PREFIX = re.compile(r"^ref:[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}:")


def file_sigs(folder: str | pathlib.Path) -> list:
    """What the profile is computed from, as [menus, sales]: each [file name, mtime_ns, size] or None — the parent compares it with the files now (profile.due) before starting another pass."""
    from . import p34
    out = []
    for name in ("menus", "sales"):
        p = p34.table_path(folder, name)
        s = p34.file_sig(p)
        out.append([p.name, s[1], s[2]] if p and s else None)
    return out


def checks_table(folder: str | pathlib.Path, rel: str | None) -> tuple[pathlib.Path | None, str | None]:
    if not isinstance(rel, str) or not rel.strip():
        return None, "no cross-check table is named"
    pp = pathlib.PurePosixPath(rel.strip())
    if pp.is_absolute() or ".." in pp.parts or pp.suffix not in CHECK_SUFFIXES:
        return None, f"{rel[:200]} is no .parquet or .csv path inside the business folder"
    try:
        root = pathlib.Path(folder).resolve()
        p = (root / str(pp)).resolve()
        if p != root and root not in p.parents:
            return None, f"{pp} leads outside the business folder"
        if not p.is_file():
            return None, f"{pp} is not in the business folder"
    except (OSError, RuntimeError) as e:
        return None, f"{pp} cannot be read: {type(e).__name__}"
    return p, None


def checks_sig(folder: str | pathlib.Path, rel: str | None) -> dict | None:
    if not isinstance(rel, str) or not rel.strip():
        return None
    rel = str(pathlib.PurePosixPath(rel.strip()))
    from . import p34
    p, _why = checks_table(folder, rel)
    s = p34.file_sig(p) if p else None
    return {"path": rel, "sig": [rel, s[1], s[2]] if s else None}


def _read(path: pathlib.Path, wanted: tuple) -> tuple[Any, set]:
    """(Only the `wanted` columns the table has — text keys and provenance dictionary-encoded —, the table's column names)."""
    import pandas as pd

    from . import p34
    names = [n for n, _ in p34.table_columns(path)]
    cols = [c for c in wanted if c in names] or names[:1]
    if path.suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq
        schema = pq.read_schema(path)
        texts = [c for c in cols if c in DICT_COLS and (pa.types.is_string(schema.field(c).type)
                                                        or pa.types.is_large_string(schema.field(c).type))]
        return pq.ParquetFile(path, read_dictionary=texts, pre_buffer=False).read(
            columns=cols, use_threads=False).to_pandas(split_blocks=True, self_destruct=True), set(names)
    if path.suffix == ".csv":
        return pd.read_csv(path, usecols=cols, dtype={c: "category" for c in cols if c in DICT_COLS},
                           low_memory=False), set(names)
    return p34.read_table(path)[cols], set(names)


def _rows(path: pathlib.Path) -> int:
    import pyarrow.parquet as pq
    return pq.ParquetFile(path).metadata.num_rows


def _history(path: pathlib.Path, apart: bool) -> tuple | None:
    """(the MENU_COLS a menus table has, its historical rows; its column names; all its rows; `apart`: each historical row's key as an integer code — -1: none —, else None: `key` is a column)."""
    import numpy as np

    from . import p34
    sig = p34.file_sig(path)
    df, names = _read(path, tuple(c for c in MENU_COLS if c != "key") if apart else MENU_COLS)
    n_all, kh = len(df), None
    if apart and "key" in names:
        from .analyst_child import NULLH, _hash
        try:
            kh = np.concatenate([_hash(b["key"]) for b in _batches(path, ("key",), need=("key",))])
        except Exception:
            if p34.file_sig(path) == sig:
                raise
        if kh is None or len(kh) != n_all or p34.file_sig(path) != sig:
            return None
    if {"T", "menu"} <= set(df.columns):
        task = ((df["T"] == 0) & df["menu"].isin([0, "0"])).to_numpy()
        if task.any():
            df = df.loc[~task]
            kh = kh[~task] if kh is not None else None
    if kh is None:
        return df, names, n_all, None
    u = np.unique(kh)
    codes = np.searchsorted(u, kh).astype("int32" if len(u) < 2 ** 31 else "int64")
    codes[kh == NULLH] = -1
    return df, names, n_all, codes


def _unknown(col, mask) -> dict:
    """The words of a provenance column outside the vocabulary (blank excluded), with their rows — at most UNKNOWN_KEPT, the commonest first."""
    from . import p34
    vc = col[mask].value_counts(dropna=True)
    out = {}
    for word, n in vc.items():
        w = str(word).strip()
        if n and w and w.lower() not in p34.LABEL_CLASSES:
            out[w[:40]] = int(n)
            if len(out) >= UNKNOWN_KEPT:
                break
    return out


def _menu_id(v: Any) -> str:
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _num(v: Any) -> float | None:
    import math
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _pairs(mcode: Any, tv: Any, sel: Any) -> int:
    import pandas as pd
    if tv is None:
        return 0
    sel = sel & (tv != 0)
    return int(len(pd.DataFrame({"m": mcode[sel], "t": tv[sel]}).drop_duplicates())) if sel.any() else 0


def _profit_stats(values: Any) -> dict:
    """One finite labelled option row is one outcome; blank and infinite values never become zero."""
    import numpy as np
    valid = np.isfinite(values)
    finite = values[valid]
    n = int(valid.sum())
    positive = int((finite > 0).sum())
    median = None
    if n:
        with np.errstate(over="ignore", invalid="ignore"):
            median = np.median(finite)
        if not np.isfinite(median):
            median = np.median(finite.astype(np.longdouble))
    return {"profitable": positive, "negative": int((finite < 0).sum()), "zero": int((finite == 0).sum()),
            "labelled": n, "missing": int(np.isnan(values).sum()), "nonfinite": int(np.isinf(values).sum()),
            "mean": _num(np.mean(finite, dtype=np.longdouble)) if n else None,
            "median": _num(median),
            "pct_profitable": 100 * positive / n if n else None}


def _profit_groups(values: Any, owners: Any) -> Any:
    """Vectorized exact statistics by menu or T (median of rows, never median of menu medians)."""
    import numpy as np
    import pandas as pd
    finite = np.isfinite(values)
    frame = pd.DataFrame({"profit": np.where(finite, values, np.nan),
                          "profitable": (finite & (values > 0)).astype("int8"),
                          "negative": (finite & (values < 0)).astype("int8"),
                          "zero": (finite & (values == 0)).astype("int8"),
                          "missing": np.isnan(values).astype("int8"),
                          "nonfinite": np.isinf(values).astype("int8")})
    grouped = frame.groupby(owners, sort=False, observed=True)
    result = grouped.agg(labelled=("profit", "count"), mean=("profit", "mean"), median=("profit", "median"),
                         profitable=("profitable", "sum"), negative=("negative", "sum"), zero=("zero", "sum"),
                         missing=("missing", "sum"), nonfinite=("nonfinite", "sum"))
    result["pct_profitable"] = 100.0 * result["profitable"] / result["labelled"].replace(0, np.nan)
    bad = (result["labelled"] > 0) & (~np.isfinite(result["mean"]) | ~np.isfinite(result["median"]))
    for owner in result.index[bad]:
        stable = _profit_stats(values[owners == owner])
        result.loc[owner, ["mean", "median"]] = [stable["mean"], stable["median"]]
    return result


def _profit_record(row: Any) -> dict:
    counts = ("profitable", "negative", "zero", "labelled", "missing", "nonfinite")
    return {k: int(row[k]) if k in counts else _num(row[k]) for k in row.index}


def _settle(v: Any) -> int | None:
    from . import p34
    return p34._pos_int(v)


def compute(folder: str | pathlib.Path, limit: int = MENUS_KEPT, checks: str | None = None,
            scores: dict | None = None, horizon: float | None = None, ask: dict | None = None,
            settle_horizon: int | None = None) -> dict:
    import numpy as np
    import pandas as pd

    from . import p34
    sh = _settle(settle_horizon)
    t0 = time.time()
    sig = file_sigs(folder)
    mp, sp = p34.table_path(folder, "menus"), p34.table_path(folder, "sales")
    if not mp:
        raise ValueError("no data/menus table")
    got = _history(mp, True) if mp.suffix == ".parquet" and _rows(mp) > KEY_TEXT_ROWS else None
    if got is None or len(got[0]) <= KEY_TEXT_ROWS:
        got = None
        got = _history(mp, False)
    df, names, n_all, kc = got
    del got
    cols = (set(df.columns) | (set() if kc is None else {"key"})) & set(MENU_COLS)
    n = len(df)
    prediction_history = None
    try:
        from . import predictions
        prediction_history = predictions.profile_fingerprints(df, sp)
    except Exception:
        pass
    n_cls = len(p34.LABEL_CLASSES)
    has = df["profit"].notna().to_numpy() if "profit" in cols else np.zeros(n, dtype=bool)
    codes = p34.label_codes(df["label_source"]) if "label_source" in cols and n else np.full(n, n_cls, dtype="int8")
    unknown = {}
    if "label_source" in cols and n:
        unk = _unknown(df["label_source"], has)
        if unk:
            unknown["label_source"] = unk
    cls = np.where(has, codes, CLASSES.index("none")).astype("int8")
    del codes
    mcode, muniq = (pd.factorize(df["menu"]) if "menu" in cols else (np.full(n, -1, dtype="int64"), np.array([])))
    if kc is None and "key" in cols:
        kc = df["key"].cat.codes.to_numpy() if isinstance(df["key"].dtype, pd.CategoricalDtype) else \
            pd.factorize(df["key"])[0]
    tv = pd.to_numeric(df["T"], errors="coerce").to_numpy(dtype=float) if "T" in cols else None
    profits = pd.to_numeric(df["profit"], errors="coerce").to_numpy(dtype=float) if "profit" in cols else \
        np.full(n, np.nan)
    late = settled_row = np.zeros(n, dtype=bool)
    if tv is not None and sh and kc is not None and "qty" in cols:
        complete = (kc >= 0) & ~np.isnan(tv) & ~np.isnan(pd.to_numeric(df["qty"], errors="coerce").to_numpy(dtype=float))
        late = p34.unsettled(tv, sh) & complete
        settled_row = complete & ~late
        del complete
    v = None
    if {"qty", "unit_cost"} <= cols and n:
        q = pd.to_numeric(df["qty"], errors="coerce").to_numpy(dtype=float)
        c = pd.to_numeric(df["unit_cost"], errors="coerce").to_numpy(dtype=float)
        with np.errstate(invalid="ignore"):
            v = np.where(np.isfinite(q) & (q > 0) & np.isfinite(c) & (c >= 0), q * c, np.nan)
        del q, c
    del df
    profitability = {"summary": _profit_stats(profits), "points": [], "total_points": 0,
                     "untimed_rows": int((~np.isfinite(tv)).sum()) if tv is not None else n,
                     "settle": {"h": sh}}
    profitability["settled"] = _profit_stats(profits[settled_row]) if sh else dict(profitability["summary"])
    if sh:
        profitability["learned"] = _profit_stats(profits[settled_row | late])
    profitability["unsettled"] = _profit_stats(profits[late])
    if tv is not None:
        timed = np.isfinite(tv)
        by_t = _profit_groups(profits[timed], tv[timed]).sort_index()
        profitability["total_points"] = len(by_t)
        profitability["points"] = [{"T": float(t), **_profit_record(row)}
                                     for t, row in by_t.tail(MENUS_KEPT).iterrows()]
        del by_t, timed
    by_menu_profit = _profit_groups(profits, mcode)
    del profits
    m_n = len(muniq)
    counts = np.bincount(cls, minlength=len(CLASSES))
    totals: dict[str, Any] = {
        "rows": int(n), "task_rows": int(n_all - n), "menus": int(m_n) if "menu" in cols else None,
        "keys": int(np.count_nonzero(np.bincount(kc[kc >= 0]))) if kc is not None and (kc >= 0).any() else
        (0 if kc is not None else None),
        "loose_rows": int((mcode < 0).sum()),
        "labels": {c: int(counts[i]) for i, c in enumerate(CLASSES)},
        "labelled": int(has.sum()),
        "columns": {c: c in names for c in ("label_source", "label_method", "profit", "qty", "unit_cost")},
        "unknown": unknown,
    }
    def side(sel: Any) -> dict:
        lc = np.bincount(cls[sel], minlength=len(CLASSES))
        return {"rows": int(sel.sum()), "labelled": int((has & sel).sum()),
                "labels": {c: int(lc[i]) for i, c in enumerate(CLASSES)}, "menus": _pairs(mcode, tv, sel),
                "deals": 0, "groups": {c: 0 for c in CLASSES}}
    unsettled = {"h": sh, **side(late)}
    if sh:
        dated = late & np.isfinite(tv) if tv is not None else late
        unsettled.update(settled=side(settled_row), first_T=float(tv[dated].min()) if dated.any() else None)
        del dated
    del has
    tmax = None
    if tv is not None and m_n:
        inm = mcode >= 0
        tmax = pd.Series(tv[inm]).groupby(mcode[inm], sort=False).max().reindex(range(m_n)).to_numpy()
        del inm
    groups = {c: 0 for c in CLASSES}
    menu_value = np.zeros(m_n)
    has_value = np.zeros(m_n, dtype=bool)
    keys_per_menu = np.zeros(m_n, dtype="int64")
    deals_per_menu = None
    if kc is not None and m_n and n:
        width = max(1, int(kc.max()) + 1)
        ok = (mcode >= 0) & (kc >= 0)
        gid = mcode[ok].astype("int64") * width + kc[ok]
        rank = pd.Series(np.asarray(_RANK, dtype="int8")[cls[ok]]).groupby(gid, sort=False).min()
        gc = np.bincount(np.asarray(_RANK_CLASS, dtype="int8")[rank.to_numpy()], minlength=len(CLASSES))
        groups = {c: int(gc[i]) for i, c in enumerate(CLASSES)}
        owner = rank.index.to_numpy() // width
        keys_per_menu = np.bincount(owner, minlength=m_n)
        deals_per_menu = np.bincount(owner * len(CLASSES) + np.asarray(_RANK_CLASS, dtype="int64")[rank.to_numpy()],
                                     minlength=m_n * len(CLASSES)).reshape(m_n, len(CLASSES))
        if sh:
            sd = pd.Series(np.where(late, 1, np.where(settled_row, 2, 0)).astype("int8")[ok]).groupby(
                gid, sort=False).max().reindex(rank.index).to_numpy()
            for part, k in ((unsettled, 1), (unsettled["settled"], 2)):
                dl = np.bincount(np.asarray(_RANK_CLASS, dtype="int8")[rank.to_numpy()[sd == k]], minlength=len(CLASSES))
                part.update(groups={c: int(dl[i]) for i, c in enumerate(CLASSES)}, deals=int(dl.sum()))
            del sd, dl
        del rank, owner
        if v is not None:
            vv = v[ok]
            fin = np.isfinite(vv)
            if fin.any():
                best = pd.Series(vv[fin]).groupby(gid[fin], sort=False).max()
                owner = best.index.to_numpy() // width
                menu_value = np.bincount(owner, weights=best.to_numpy(), minlength=m_n)
                has_value = np.bincount(owner, minlength=m_n) > 0
                del best, owner
            del vv, fin
        del gid, ok
    totals["groups"] = groups
    totals["value"] = round(float(menu_value[has_value].sum()), 2) if has_value.any() else None
    totals["value_menus"] = int(has_value.sum())
    totals["unsettled"] = unsettled
    del late, settled_row
    menus: list[dict] = []
    if tv is not None and m_n:
        inm = mcode >= 0
        rows = np.bincount(mcode[inm], minlength=m_n)
        per = np.bincount(mcode[inm].astype("int64") * len(CLASSES) + cls[inm],
                          minlength=m_n * len(CLASSES)).reshape(m_n, len(CLASSES))
        g = pd.DataFrame({"menu": muniq, "T": tmax, "i": np.arange(m_n)})
        try:
            order = g.sort_values(["T", "menu"], ascending=[False, False], na_position="last", kind="mergesort")
        except TypeError:
            order = g.assign(_id=g["menu"].astype(str)).sort_values(["T", "_id"], ascending=[False, False],
                                                                    na_position="last", kind="mergesort")
        for i in order["i"].to_numpy()[:max(0, int(limit))]:
            row = {"menu": _menu_id(muniq[i]), "T": _num(tmax[i]),
                   **({"t_inf": 1 if tmax[i] > 0 else -1} if np.isinf(tmax[i]) else {}), "rows": int(rows[i]),
                   "keys": int(keys_per_menu[i]) if kc is not None else None,
                   "value": round(float(menu_value[i]), 2) if has_value[i] else None,
                   "profitability": _profit_record(by_menu_profit.loc[i])}
            for j, c in enumerate(CLASSES[:5]):
                row[c] = int(per[i, j])
            row["deals"] = ({c: int(deals_per_menu[i, j]) for j, c in enumerate(CLASSES)}
                            if deals_per_menu is not None else None)
            menus.append(row)
    del mcode, cls, kc, tv, v, by_menu_profit, deals_per_menu
    sales = {"rows": 0, **{c: 0 for c in CLASSES[:5]}}
    if sp:
        sdf, snames = _read(sp, ("sale_source",))
        sn = len(sdf)
        scodes = p34.label_codes(sdf["sale_source"]) if "sale_source" in sdf.columns and sn else \
            np.full(sn, n_cls, dtype="int8")
        sc = np.bincount(scodes, minlength=5)
        sales = {"rows": int(sn), **{c: int(sc[i]) for i, c in enumerate(CLASSES[:5])}}
        totals["columns"]["sale_source"] = "sale_source" in snames
        if "sale_source" in sdf.columns and sn:
            unk = _unknown(sdf["sale_source"], np.ones(sn, dtype=bool))
            if unk:
                totals["unknown"]["sale_source"] = unk
        del sdf, scodes
    else:
        totals["columns"]["sale_source"] = False
    totals["sales"] = sales
    if prediction_history:
        totals["prediction_history"] = prediction_history
    totals["files"] = {"menus": f"data/{mp.name}", "sales": f"data/{sp.name}" if sp else None}
    totals["seconds"] = round(time.time() - t0, 2)
    exits: dict = {}
    if sp:
        t1 = time.time()
        try:
            exits = _exits(mp, sp, _horizon(horizon))
        except Exception as e:
            exits = {"v": 1, "error": f"{type(e).__name__}: {e}"[:300]}
        exits["seconds"] = round(time.time() - t1, 2)
    t2 = time.time()
    _give_back()
    cf = checks_sig(folder, checks)
    try:
        audit = _audit(mp, sp, (folder, cf["path"]) if cf else None, horizon=_horizon(horizon), settle=sh)
    except Exception as e:
        audit = {"v": 1, "error": f"{type(e).__name__}: {e}"[:300]}
    if cf:
        audit["checks_file"] = cf
    audit["seconds"] = round(time.time() - t2, 2)
    au = audit.get("unsettled") if isinstance(audit.get("unsettled"), dict) else None
    if au is not None:
        totals["unsettled"].update(sales={"rows": int(au.get("sales_rows") or 0),
                                          "speculated": int(sum((au.get("sale_spec") or {}).values()))},
                                   sale_methods=dict(au.get("sale_methods") or {}),
                                   method_rows=dict(au.get("method_rows") or {}),
                                   method_prows=dict(au.get("method_prows") or {}))
    if isinstance(ask, dict) and ask.get("fixed") and not audit.get("error"):
        t4 = time.time()
        _give_back()
        try:
            pl = _plausibility(mp, sp, ask, _horizon(horizon), settle=sh)
        except Exception as e:
            pl = {"v": 1, "fixed": True, "error": f"{type(e).__name__}: {e}"[:300]}
        pl["seconds"] = round(time.time() - t4, 2)
        audit["plausibility"] = pl
    out = {"v": VERSION, "sig": sig, "totals": totals, "menus": menus, "exits": exits,
           "profitability": profitability, "audit": audit, "hz": _horizon(horizon)}
    if sh:
        out["uh"] = sh
    if isinstance(scores, dict):
        t3 = time.time()
        _give_back()
        head = _scores_head(folder, scores)
        try:
            grid = _scores(folder, mp, scores, head)
        except Exception as e:
            grid = {**head, "error": f"{type(e).__name__}: {e}"[:300]}
        un = totals["unsettled"]
        grid["settle"] = {"h": sh, "unsettled_rows": int(un["rows"]), "unsettled_labelled": int(un["labelled"]),
                          "unsettled_menus": int(un["menus"])}
        if sh and un["rows"] and not grid.get("error"):
            _give_back()
            try:
                sg = _scores(folder, mp, scores, head, settle=sh)
                grid["settled"] = ({"error": sg["error"]} if sg.get("error") else
                                   {k: sg[k] for k in SCORES_COUNTED if k in sg})
            except Exception as e:
                grid["settled"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        grid["seconds"] = round(time.time() - t3, 2)
        out["scores"] = grid
    return out


def _horizon(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or float(v) < 0:
        return None
    return float(v)



def _batches(path: pathlib.Path, wanted: tuple, need: tuple = ("key", "T"), rows: int | None = None):
    from . import p34
    names = [n for n, _ in p34.table_columns(path)]
    if not set(need) <= set(names):
        raise ValueError(f"data/{path.name} has no {' or '.join(c for c in need if c not in names)} column")
    cols = [c for c in wanted if c in names]
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        for rb in pq.ParquetFile(path, pre_buffer=False).iter_batches(batch_size=rows or EXIT_BATCH, columns=cols):
            yield {c: rb.column(c) for c in cols}
        return
    csv = path.suffix == ".csv"
    if csv:
        import pandas as pd
        frames = pd.read_csv(path, usecols=cols, chunksize=rows or EXIT_BATCH, low_memory=False,
                             dtype={"key": str} if "key" in cols else None)
    else:
        frames = [p34.read_table(path)[cols]]
    for df in frames:
        out = {c: _arrow(df[c]) for c in cols}
        if csv and "key" in out:
            out["key"] = _csv_key(out["key"])
        yield out
        del df, out


def _csv_key(a: Any) -> Any:
    import pyarrow as pa
    import pyarrow.compute as pc
    if not (pa.types.is_string(a.type) or pa.types.is_large_string(a.type)):
        return a
    return pc.replace_substring_regex(pc.replace_substring_regex(a, r"^(-?[0-9]+)\.0*$", r"\1"), r"^-0$", "0")


def _arrow(s: Any) -> Any:
    import pyarrow as pa
    try:
        return pa.Array.from_pandas(s)
    except (pa.ArrowInvalid, pa.ArrowTypeError, TypeError, ValueError):
        return pa.array([None if v is None or v != v else _menu_id(v) for v in s], type=pa.string())


def _sale_classes(a: Any) -> Any:
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    from . import p34
    from .analyst_child import _encode, _indices, _one
    n_cls = len(p34.LABEL_CLASSES)
    a = _one(a)
    if pa.types.is_null(a.type) or not len(a):
        return np.full(len(a), n_cls, dtype="int8")
    d = _encode(a)
    lut = p34.label_codes(pd.Series(d.dictionary.to_pandas(), dtype=object))
    return np.append(np.asarray(lut, dtype="int8"), np.int8(n_cls))[_indices(d)]


def _jnum(v: Any) -> int | float:
    f = float(v)
    return int(f) if f.is_integer() and abs(f) < 2 ** 53 else f


def _ends(cum: Any, n: int, k: int) -> int:
    import math

    import numpy as np
    need = math.ceil(EXIT_ENDS_SHARE * n)
    return min(k, EXIT_ENDS_MAX, max(EXIT_ENDS, int(np.searchsorted(cum, need, side="left")) + 1))


def _dist(d: Any) -> dict:
    import numpy as np
    vals, cnts = np.unique(d, return_counts=True)
    n = int(cnts.sum())
    cum = np.cumsum(cnts)

    def at(pos):
        return vals[np.searchsorted(cum, pos, side="right")]
    pos = np.floor(np.linspace(0.0, 1.0, EXIT_QUANTILES) * (n - 1)).astype("int64")
    kh, kt = _ends(cum, n, len(vals)), _ends(np.cumsum(cnts[::-1]), n, len(vals))
    pairs = [[_jnum(v), int(c)] for v, c in zip(vals[:kh], cnts[:kh])]
    tail = [[_jnum(v), int(c)] for v, c in zip(vals[-kt:], cnts[-kt:])]
    top = int(np.argmax(cnts))
    return {"rows": n, "min": _jnum(vals[0]), "max": _jnum(vals[-1]),
            "median": _jnum((float(at((n - 1) // 2)) + float(at(n // 2))) / 2),
            "mode": [_jnum(vals[top]), int(cnts[top])],
            "values": [[_jnum(v), int(c)] for v, c in zip(vals, cnts)] if len(vals) <= EXIT_VALUES else None,
            "head": pairs, "tail": tail, "q": [_jnum(v) for v in at(pos)]}


def _same_t(t: Any, prev: Any) -> Any:
    """Whether a decision T is its key's previous one (sorted): within 1e-9 of it, relative — float noise is no new decision."""
    import numpy as np
    return (t - prev) <= 1e-9 * np.maximum(1.0, np.abs(prev))


def _items(h: Any, t: Any) -> tuple:
    """The distinct line items (key hash, decision T) among history rows `h`, `t` — sorted by key, then T; a T within float noise of the key's previous one (`_same_t`) is that one, its lowest."""
    import numpy as np
    o = np.lexsort((t, h))
    h, t = h[o], t[o]
    del o
    new = np.r_[True, (h[1:] != h[:-1]) | ~_same_t(t[1:], t[:-1])] if len(h) else np.zeros(0, dtype=bool)
    return h[new], t[new]


def _item_index(ki: Any, it: Any) -> tuple:
    import numpy as np
    ut = np.unique(it)
    w = np.int64(len(ut) + 1)
    return np.asarray(ki, dtype="int64") * w + np.searchsorted(ut, it).astype("int64"), ut, w


def _item_at(c: Any, ut: Any, w: Any, ki: Any, x: Any, after: bool = False) -> Any:
    """Per (key index `ki`, T `x`): the position in `c` (`_item_index`) of the key's first item whose T is ≥ x — or > x with `after` — the position past its last item when none is."""
    import numpy as np
    return np.searchsorted(c, ki * w + np.searchsorted(ut, x, side="right" if after else "left"), side="left")


def _line_item_pairs(c: Any, ut: Any, w: Any, md: Any, mt: Any, ki: Any, t: Any, horizon: float | None):
    import numpy as np
    n = len(t)
    first = _item_at(c, ut, w, ki, np.full(n, -np.inf))
    tol = 4e-9 * np.maximum(1.0, np.abs(t))
    b = _item_at(c, ut, w, ki, t + tol, after=True)
    a = first if horizon is None else np.maximum(
        _item_at(c, ut, w, ki, t - horizon - 1e-9 * max(1.0, abs(horizon)) - tol), first)
    cnt = np.maximum(b - a, 0)
    cum = np.cumsum(cnt)
    start = 0
    while start < n:
        stop = min(n, max(start + 1, int(np.searchsorted(cum, (cum[start - 1] if start else 0) + PAIR_CHUNK,
                                                          side="right"))))
        rows = np.arange(start, stop)
        k = cnt[rows]
        rr = np.repeat(rows, k)
        pos = np.repeat(a[rows], k) + (np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k))
        T = mt[pos]
        d = t[rr] - T
        win = d >= -1e-9 * np.maximum(1.0, np.abs(T))
        if horizon is not None:
            win &= d <= horizon + 1e-9 * max(1.0, abs(horizon))
        rr, pos, d = rr[win], pos[win], d[win]
        held = np.zeros(stop - start, dtype=bool)
        held[rr - start] = True
        out = rows[~held]
        f = first[out]
        early = (t[out] - mt[f]) < -1e-9 * np.maximum(1.0, np.abs(mt[f]))
        home = np.where(early, f, np.maximum(b[out] - 1, f))
        z = np.zeros(len(rr), dtype=bool)
        yield (np.r_[rr, out], md[np.r_[pos, home]], np.r_[d, t[out] - mt[home]],
               np.r_[~z, np.zeros(len(out), dtype=bool)], np.r_[z, early], np.r_[z, ~early])
        start = stop


def _exits(mp: pathlib.Path, sp: pathlib.Path, horizon: float | None = None) -> dict:
    import numpy as np

    from .analyst_child import NULLH, _floats, _hash
    hs, ts = [], []
    for b in _batches(mp, ("key", "T", "menu")):
        h, t = _hash(b["key"]), _floats(b["T"])
        ok = np.isfinite(t) & (h != NULLH)
        if "menu" in b:
            m = _floats(b["menu"])
            ok &= ~((t == 0) & (m == 0))
            del m
        h, t = h[ok], t[ok]
        if len(h):
            h, t = _items(h, t)
            hs.append(h)
            ts.append(t)
        del h, t, ok
    if hs:
        IH, IT = _items(np.concatenate(hs), np.concatenate(ts))
        del hs, ts
    else:
        IH, IT = np.zeros(0, dtype="uint64"), np.zeros(0)
    K, kst = np.unique(IH, return_index=True)
    nk = np.diff(np.r_[kst, len(IH)])
    del IH
    C, ut, w = _item_index(np.repeat(np.arange(len(K), dtype="int64"), nk), IT)
    rows = matched = unmatched = no_t = several = 0
    ds, cs = [], []
    for b in _batches(sp, ("key", "T", "sale_source")):
        h, t = _hash(b["key"]), _floats(b["T"])
        c = _sale_classes(b["sale_source"]) if "sale_source" in b else np.full(len(h), 4, dtype="int8")
        rows += len(h)
        fin = np.isfinite(t)
        no_t += int((~fin).sum())
        h, t, c = h[fin], t[fin], c[fin]
        if len(K):
            i = np.minimum(np.searchsorted(K, h), len(K) - 1)
            hit = (K[i] == h) & (h != NULLH)
        else:
            i, hit = np.zeros(len(h), dtype="int64"), np.zeros(len(h), dtype=bool)
        matched += int(hit.sum())
        unmatched += int((~hit).sum())
        i, t, c = i[hit], t[hit], c[hit]
        lo = kst[i]
        hi = _item_at(C, ut, w, i, t, after=True)
        j = lo
        if horizon is not None and len(t):
            j = np.maximum(_item_at(C, ut, w, i, t - horizon), lo)
            j = np.where((j > lo) & (t - IT[np.maximum(j - 1, 0)] <= horizon), j - 1, j)
            j = np.where((j < hi) & (t - IT[np.minimum(j, len(IT) - 1)] > horizon), j + 1, j)
        several += int((hi - j > 1).sum())
        ds.append(t - IT[np.where(j < hi, j, np.maximum(hi - 1, lo))])
        cs.append(c)
        del h, t, c, fin, i, hit, lo, hi, j
    d = np.concatenate(ds) if ds else np.zeros(0)
    c = np.concatenate(cs) if cs else np.zeros(0, dtype="int8")
    del ds, cs
    classes = {}
    for j, name in enumerate(CLASSES[:5]):
        dj = d[c == j]
        if len(dj):
            classes[name] = _dist(dj)
    return {"v": 1, "rows": rows, "matched": matched, "unmatched": unmatched, "no_T": no_t,
            "keys_several_t": int((nk > 1).sum()), "sales_several_windows": several, "classes": classes}



def _codes(a: Any, vocab: dict, *, cap: int | None = None, strip: bool = False, blank: str | None = None,
           grow: bool = True) -> Any:
    import numpy as np

    from .analyst_child import _as_text, _encode, _indices
    d = _encode(_as_text(a))
    words = d.dictionary.to_pylist()
    lut = np.empty(len(words) + 1, dtype="int64")
    nul = -1 if blank is None else vocab.setdefault(blank, len(vocab))
    for j, w in enumerate(words):
        w = "" if w is None else (" ".join(str(w).split())[:AUDIT_WORD_MAX] if strip else str(w))
        if strip and not w and blank is not None:
            lut[j] = nul
            continue
        i = vocab.get(w)
        if i is None and not grow:
            i = -1
        if i is None:
            if cap is not None and len(vocab) >= cap:
                w = OTHER
                i = vocab.get(w)
            if i is None:
                i = vocab[w] = len(vocab)
        lut[j] = i
    lut[-1] = nul
    return lut[_indices(d)]


def _bucket(code: Any, hh: Any) -> tuple:
    import numpy as np
    u, inv = np.unique(code, return_inverse=True)
    n = np.zeros(len(u), dtype="int64")
    np.add.at(n, inv, 1)
    s = np.zeros(len(u), dtype="uint64")
    np.add.at(s, inv, hh.astype("uint64", copy=False))
    return u, n, s


def _rebucket(parts: list) -> tuple:
    """`_bucket`'s parts (one per batch) reduced to one."""
    import numpy as np
    if not parts:
        return np.zeros(0, dtype="int64"), np.zeros(0, dtype="int64"), np.zeros(0, dtype="uint64")
    c = np.concatenate([x[0] for x in parts])
    n = np.concatenate([x[1] for x in parts])
    s = np.concatenate([x[2] for x in parts])
    u, inv = np.unique(c, return_inverse=True)
    nn = np.zeros(len(u), dtype="int64")
    np.add.at(nn, inv, n)
    ss = np.zeros(len(u), dtype="uint64")
    np.add.at(ss, inv, s)
    return u, nn, ss


def _row_sig(h: Any, t: Any | None = None) -> Any:
    """A row's identity for the digests (`_bucket`): its key hash — and, for a sales row, its T (a sale is a key at a time)."""
    import numpy as np
    if t is None:
        return h
    m = np.ascontiguousarray(t, dtype="float64").view("uint64") * np.uint64(0x9E3779B97F4A7C15)
    return h ^ m ^ (m >> np.uint64(32))


def _hex32(v: Any) -> str:
    return f"{int(v) & 0xFFFFFFFF:08x}"


def _deals(cols: list, ladder: bool = False) -> list:
    import numpy as np
    if not len(cols[0]):
        return cols
    qs = np.where(np.isfinite(cols[3]), -cols[3], np.inf)
    o = np.lexsort((qs, cols[2], cols[1], cols[0]))
    del qs
    for j in range(len(cols)):
        cols[j] = cols[j][o]
    del o
    h, m = cols[0], cols[1]
    st = np.flatnonzero(np.r_[True, (h[1:] != h[:-1]) | (m[1:] != m[:-1])])
    del h, m
    k = len(cols) - 2 - (LADDER if ladder else 0)
    for j in range(k):
        cols[j] = cols[j][st]
    cols[k] = np.minimum.reduceat(cols[k], st)
    cols[k + 1] = np.maximum.reduceat(cols[k + 1], st)
    if ladder:
        a, n = k + 2, len(cols[k + 2])
        pb = np.maximum.reduceat(cols[a + 1], st)
        at = cols[a + 1] == np.repeat(pb, np.diff(np.r_[st, n]))
        cols[a + 2] = np.minimum.reduceat(np.where(at, cols[a + 2], np.float32(np.inf)), st)
        del at
        cols[a + 1] = pb
        cols[a] = np.minimum.reduceat(cols[a], st)
        cols[a + 3] = np.minimum.reduceat(cols[a + 3], st)
        cols[a + 4] = np.maximum.reduceat(cols[a + 4], st)
    return cols


def _ladder_cols(q: Any, p: Any) -> list:
    import numpy as np
    fq = np.isfinite(q) & (q > 0)
    lr = fq & np.isfinite(p)
    lq = np.where(lr, q, np.inf).astype("float32")
    return [lq, np.where(lr, p, -np.inf), lq.copy(), np.where(fq, q, np.inf).astype("float32"),
            np.where(fq, q, -np.inf).astype("float32")]


def _qgt(a: Any, b: Any) -> Any:
    import numpy as np
    with np.errstate(invalid="ignore"):
        return np.isfinite(a) & np.isfinite(b) & ((a - b) > QTY_TOL * np.maximum(1.0, np.abs(b)))


def _round(v: Any, n: int = 4) -> float | None:
    f = _num(v)
    return None if f is None else round(f, n)


def _ret(p: Any, q: Any, c: Any) -> dict:
    import numpy as np
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        cost = q * c
        ok = np.isfinite(cost) & (cost > 0) & np.isfinite(p)
        r = p[ok] / cost[ok]
    r = r[np.isfinite(r)]
    if not len(r):
        return {"n": 0, "q10": None, "q50": None, "q90": None, "w10": None, "w50": None, "b90": None, "min": None}
    qs = np.quantile(r, (0.1, 0.5, 0.9))
    lo = np.quantile(r, (0.1, 0.5), method="lower")
    hi = np.quantile(r, 0.9, method="higher")
    return {"n": int(len(r)), "q10": _round(qs[0]), "q50": _round(qs[1]), "q90": _round(qs[2]),
            "w10": _num(lo[0]), "w50": _num(lo[1]), "b90": _num(hi), "min": _num(np.min(r))}


def _results(p: Any, q: Any, c: Any) -> dict:
    """Some labelled deals' results: {deals, winners (profit > 0), zero (profit exactly 0), ret}."""
    return {"deals": int(len(p)), "winners": int((p > 0).sum()), "zero": int((p == 0).sum()), "ret": _ret(p, q, c)}


def _first(fd: Any) -> dict:
    """The first-sale delays of a method's sold deals: {n (deals with a sale), min, at_min (deals sold first at the smallest delay), top: [[delay, deals], …] (the commonest, FIRST_DELAY_TOP at most)}."""
    import numpy as np
    fd = fd[np.isfinite(fd)]
    if not len(fd):
        return {"n": 0, "min": None, "at_min": 0, "top": []}
    lo = float(fd.min())
    vals, cnts = np.unique(fd, return_counts=True)
    top = np.lexsort((vals, -cnts))[:FIRST_DELAY_TOP]
    return {"n": int(len(fd)), "min": _jnum(lo), "at_min": int((fd <= lo + 1e-9 * max(1.0, abs(lo))).sum()),
            "top": [[_jnum(vals[i]), int(cnts[i])] for i in top]}


def _menu_order_key(name: str) -> tuple:
    """A menu id's place among menus of one T: numbers by their value, before words (by their text)."""
    f = _num(name)
    return (0, f, "") if f is not None else (1, 0.0, name)


def split_floor(labelled: int) -> int:
    n = max(0, int(labelled))
    return max(1, SPLIT_MIN_FEW, min(SPLIT_MIN_DEALS, n // 4), math.ceil(SPLIT_MIN_SHARE * n))


def _split(mat: Any) -> tuple[int, float] | None:
    import numpy as np
    m = mat.shape[0]
    if m < max(SPLIT_MIN_MENUS, 2 * SPLIT_MIN_SIDE) or not mat.sum():
        return None
    cum = np.cumsum(mat, axis=0, dtype="int64")
    before = cum[SPLIT_MIN_SIDE - 1:m - SPLIT_MIN_SIDE]
    after = cum[-1] - before
    nb, na = before.sum(axis=1), after.sum(axis=1)
    floor = split_floor(int(cum[-1].sum()))
    ok = (nb >= floor) & (na >= floor)
    if not ok.any():
        return None
    with np.errstate(invalid="ignore", divide="ignore"):
        dist = 0.5 * np.abs(before / np.maximum(nb, 1)[:, None] - after / np.maximum(na, 1)[:, None]).sum(axis=1)
    dist = np.where(ok, dist, -1.0)
    best = int(np.argmax(dist))
    return SPLIT_MIN_SIDE + best, float(dist[best])


def _audit(mp: pathlib.Path, sp: pathlib.Path | None, cc: tuple | None = None, horizon: float | None = None,
           settle: int | None = None) -> dict:
    import numpy as np

    from . import p34
    from .analyst_child import NULLH, _floats, _hash
    names = {n for n, _ in p34.table_columns(mp)}
    rank_of = np.asarray(_RANK, dtype="int8")
    menus: dict[str, int] = {}
    methods: dict[str, int] = {"": 0}
    parts: list[tuple] = []
    rparts: list[tuple] = []
    RW = AUDIT_VOCAB + 2
    u_me = np.zeros(1, dtype="int64")
    u_pme = np.zeros(1, dtype="int64")
    u_cls = np.zeros(8, dtype="int64")
    for b in _batches(mp, AUDIT_COLS):
        h, t = _hash(b["key"]), _floats(b["T"])
        n = len(h)
        ok = np.isfinite(t) & (h != NULLH)
        if "menu" in b:
            mf = _floats(b["menu"])
            ok &= ~((t == 0) & (mf == 0))
            del mf
            mi = _codes(b["menu"], menus)
        else:
            mi = _codes(b["T"], menus)
        ok &= mi >= 0
        p = _floats(b["profit"]) if "profit" in b else np.full(n, np.nan)
        q = _floats(b["qty"]) if "qty" in b else np.ones(n)
        c = _floats(b["unit_cost"]) if "unit_cost" in b else np.full(n, np.nan)
        cls = _sale_classes(b["label_source"]) if "label_source" in b else np.full(n, 4, dtype="int8")
        r = rank_of[np.where(np.isfinite(p), cls, CLASSES.index("none"))]
        me = (_codes(b["label_method"], methods, cap=AUDIT_VOCAB, strip=True, blank="") if "label_method" in b
              else np.zeros(n, dtype="int64"))
        lr = ok & np.isfinite(p)
        if lr.any():
            rparts.append(_bucket((mi[lr].astype("int64") * RW + me[lr]) * 8 + cls[lr], _row_sig(h[lr])))
            if settle:
                ul = lr & p34.unsettled(t, settle)
                if ul.any():
                    u_me = np.pad(u_me, (0, max(0, len(methods) - len(u_me))))
                    u_pme = np.pad(u_pme, (0, max(0, len(methods) - len(u_pme))))
                    u_me += np.bincount(me[ul], minlength=len(u_me))
                    u_pme += np.bincount(me[ul & np.isin(cls, _POLICY_BLANKS)], minlength=len(u_pme))
                    u_cls += np.bincount(cls[ul], minlength=8)[:8]
                del ul
        del lr
        parts.append(_deals([h[ok], mi[ok].astype("int32"), r[ok], q[ok], p[ok], c[ok], me[ok].astype("int32"),
                             t[ok], t[ok], *_ladder_cols(q[ok], p[ok])], ladder=True))
        del b, h, t, ok, mi, p, q, c, cls, r, me
    if parts:
        cat = []
        for j in range(len(parts[0])):
            cat.append(np.concatenate([x[j] for x in parts]))
            for x in parts:
                x[j] = None
        del parts
        H, MN, R, Q, P, C, ME, LO, HI, LQ0, LPB, LQB, AQ0, AQX = _deals(cat, ladder=True)
        del cat
    else:
        H, MN, R, Q, P, C, ME, LO, HI = (np.zeros(0, dtype="uint64"), np.zeros(0, dtype="int32"),
                                         np.zeros(0, dtype="int8"), *(np.zeros(0) for _ in range(4)),
                                         np.zeros(0, dtype="int32"), np.zeros(0))
        LQ0, LPB, LQB, AQ0, AQX = (np.zeros(0, dtype="float32"), np.zeros(0), np.zeros(0, dtype="float32"),
                                   np.zeros(0, dtype="float32"), np.zeros(0, dtype="float32"))
    N = len(H)
    cls_d = np.asarray(_RANK_CLASS, dtype="int8")[R]
    L = R < _RANK[CLASSES.index("none")]
    Mn = len(menus)
    mT = np.full(Mn, -np.inf)
    if N:
        np.maximum.at(mT, MN, HI)
    UD = p34.unsettled(mT[MN], settle) if settle and N else np.zeros(N, dtype=bool)
    del R
    lq0 = LQ0.astype("float64")
    del LQ0
    LAD = L & _qgt(Q, lq0)
    ABOVE = LAD & _qgt(LQB.astype("float64"), lq0)
    with np.errstate(invalid="ignore"):
        BWIN = L & (np.fmax(LPB, P) > 0)
    del lq0, LPB, LQB
    st = np.flatnonzero(np.r_[True, H[1:] != H[:-1]]) if N else np.zeros(0, dtype="int64")
    K = H[st]
    del H
    nd = np.diff(np.r_[st, N])
    KLO = np.minimum.reduceat(LO, st) if N else np.zeros(0)
    KS = np.logical_or.reduceat(~UD, st) if N else np.zeros(0, dtype=bool)
    mk = np.flatnonzero(nd > 1)
    if len(mk):
        cnt = nd[mk]
        MD = np.repeat(st[mk], cnt) + (np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt))
        MKI = np.repeat(mk, cnt)
        o = np.lexsort((MD, LO[MD], MKI))
        MD, MKI = MD[o], MKI[o]
        MT = LO[MD]
        MC, MU, MW = _item_index(MKI, MT)
        del cnt, o, MKI
    del LO
    one_d = nd == 1
    amb_d = np.zeros(N, dtype=bool)
    tape = bool(sp)
    tape_why = None
    sold = np.zeros(N)
    first = np.full(N, np.inf)
    s_rows = s_matched = s_unmatched = s_amb = s_unlab = s_before = s_after = s_several = 0
    smethods: dict[str, int] = {"": 0}
    s_by = np.zeros(1, dtype="int64")
    s_sp = np.zeros(1, dtype="int64")
    sparts: list[tuple] = []
    SPEC = CLASSES.index("speculated")
    s_late = 0
    s_by_late = np.zeros(1, dtype="int64")
    s_sp_late = np.zeros(1, dtype="int64")
    if sp:
        snames = {n for n, _ in p34.table_columns(sp)}
        if not {"key", "T"} <= snames:
            miss = " or ".join(c for c in ("key", "T") if c not in snames)
            tape, tape_why = False, f"data/{sp.name} has no {miss} column"
    if tape:
        for b in _batches(sp, ("key", "T", "qty", "sale_method", "sale_source")):
            h, t = _hash(b["key"]), _floats(b["T"])
            sm = (_codes(b["sale_method"], smethods, cap=AUDIT_VOCAB, strip=True, blank="") if "sale_method" in b
                  else np.zeros(len(h), dtype="int64"))
            spec = (_sale_classes(b["sale_source"]) == SPEC) if "sale_source" in b else np.zeros(len(h), dtype=bool)
            s_by = np.pad(s_by, (0, max(0, len(smethods) - len(s_by))))
            s_by += np.bincount(sm, minlength=len(s_by))
            s_sp = np.pad(s_sp, (0, max(0, len(smethods) - len(s_sp))))
            s_sp += np.bincount(sm[spec], minlength=len(s_sp))
            q = _floats(b["qty"]) if "qty" in b else np.ones(len(h))
            q = np.where(np.isfinite(q), np.maximum(q, 0.0), 1.0)
            s_rows += len(h)
            fin = np.isfinite(t) & (h != NULLH)
            h, t, q, sm, spec = h[fin], t[fin], q[fin], sm[fin], spec[fin]
            if len(K):
                i = np.minimum(np.searchsorted(K, h), len(K) - 1)
                hit = K[i] == h
            else:
                i, hit = np.zeros(len(h), dtype="int64"), np.zeros(len(h), dtype=bool)
            s_unmatched += int((~hit).sum()) + int((~fin).sum())
            s_matched += int(hit.sum())
            if settle and len(K):
                nc = hit & ~KS[i]
                if nc.any():
                    s_late += int(nc.sum())
                    s_by_late = np.pad(s_by_late, (0, max(0, len(smethods) - len(s_by_late))))
                    s_sp_late = np.pad(s_sp_late, (0, max(0, len(smethods) - len(s_sp_late))))
                    s_by_late += np.bincount(sm[nc], minlength=len(s_by_late))
                    s_sp_late += np.bincount(sm[nc & spec], minlength=len(s_sp_late))
                del nc
            ok = hit & one_d[i] if len(K) else hit
            r = np.flatnonzero(ok)
            di = st[i[r]]
            d = t[r] - KLO[i[r]]
            early = d < -1e-9 * np.maximum(1.0, np.abs(KLO[i[r]]))
            late = (d > horizon + 1e-9 * max(1.0, abs(horizon))) if horizon is not None else np.zeros(len(d), bool)
            parts_ = [(r, di, d, ~(early | late), early, late)]
            del ok, di, d, early, late
            rm = np.flatnonzero(hit & ~one_d[i]) if len(mk) else np.zeros(0, dtype="int64")
            lab_m = np.zeros(len(rm), dtype=bool)
            if len(rm):
                for x in _line_item_pairs(MC, MU, MW, MD, MT, i[rm], t[rm], horizon):
                    lab_m[x[0][L[x[1]]]] = True
                    s_several += int((np.bincount(x[0][x[3]], minlength=len(rm)) > 1).sum())
                    parts_.append((rm[x[0]], *x[1:]))
            s_unlab += int((~lab_m).sum())
            for pr, pdl, pdel, win, early, late in parts_:
                if len(pr):
                    sparts.append(_bucket((MN[pdl].astype("int64") * RW + sm[pr]) * 2 + spec[pr],
                                          _row_sig(h[pr], t[pr])))
                s_before += int(early.sum())
                s_after += int(late.sum())
                sold += np.bincount(pdl[win], weights=q[pr][win], minlength=N)
                sq = win & (q[pr] > 0)
                np.minimum.at(first, pdl[sq], pdel[sq])
                if pr is r:
                    s_unlab += int((~L[pdl]).sum())
                del sq
            del b, h, t, q, sm, spec, fin, i, hit, r, rm, lab_m, parts_
    del KLO, one_d, KS
    if len(mk):
        del MD, MT, MC, MU
    if tape and N:
        sold = np.fmin(sold, AQX.astype("float64"))
    if tape:
        aq0 = AQ0.astype("float64")
        OPT = L & ~amb_d & _qgt(Q, aq0)
        SOLD_T = OPT & (sold > 0)
        SOLD_UP = SOLD_T & _qgt(sold, aq0)
        del aq0
    else:
        OPT = SOLD_T = SOLD_UP = None
    del AQ0
    sale_methods = {w: int(n) for w, n in sorted(zip(smethods, s_by.tolist()), key=lambda x: (-x[1], x[0]))
                    if w and n}
    if len(sale_methods) > AUDIT_METHODS:
        ws = [w for w in sale_methods if w != OTHER]
        rest = sum(sale_methods[w] for w in ws[AUDIT_METHODS:]) + sale_methods.get(OTHER, 0)
        sale_methods = {**{w: sale_methods[w] for w in ws[:AUDIT_METHODS]}, OTHER: rest}
    sales_unnamed = int(s_by[0])
    sale_spec: dict[str, int] = {}
    for w, n in zip(smethods, s_sp.tolist()):
        if n:
            w = w if not w or w in sale_methods else OTHER
            sale_spec[w] = sale_spec.get(w, 0) + int(n)
    del s_by, s_sp
    by = "method" if "label_method" in names and bool((ME[L] != 0).any()) else "class"
    raw = ME if by == "method" else cls_d.astype("int32")
    raw_names = (list(methods) if by == "method" else list(CLASSES))
    lab = np.flatnonzero(L)
    present, cnt = np.unique(raw[lab], return_counts=True) if len(lab) else (np.zeros(0, "int32"), np.zeros(0, "int64"))
    order = sorted(range(len(present)), key=lambda j: (-int(cnt[j]), raw_names[int(present[j])]))
    keep = [int(present[j]) for j in order[:AUDIT_METHODS]]
    gnames = [raw_names[k] for k in keep]
    gmap = np.full(max(len(raw_names), 1), -1, dtype="int64")
    gmap[keep] = np.arange(len(keep))
    if len(order) > AUDIT_METHODS:
        if OTHER in gnames:
            oth = gnames.index(OTHER)
        else:
            oth = len(gnames)
            gnames.append(OTHER)
        rest = [int(present[j]) for j in order[AUDIT_METHODS:]]
        gmap[rest] = oth
    G = len(gnames)
    g = np.full(N, -1, dtype="int64")
    g[lab] = gmap[raw[lab]]
    del raw, gmap, ME
    mnames = list(menus)
    dpm = np.bincount(MN, minlength=Mn) if N else np.zeros(Mn, dtype="int64")
    live = [i for i in range(Mn) if dpm[i]]
    morder = sorted(live, key=lambda i: (mT[i], _menu_order_key(mnames[i])))
    M = len(morder)
    pos = np.full(max(Mn, 1), -1, dtype="int64")
    pos[morder] = np.arange(M)
    unk = np.bincount(MN[~L], minlength=Mn) if N else np.zeros(Mn, dtype="int64")
    mat = (np.bincount(pos[MN[lab]] * G + g[lab], minlength=M * G).reshape(M, G) if G and M
           else np.zeros((M, G), dtype="int64"))
    with_unknown = [i for i in morder if unk[i]]
    NC = len(CLASSES)
    cmat = (np.bincount(pos[MN[lab]] * NC + cls_d[lab], minlength=M * NC).reshape(M, NC) if len(lab) and M
            else np.zeros((M, NC), dtype="int64"))
    sp_cut = _split(cmat) if len(lab) else None
    split = None
    if sp_cut:
        c, dist = sp_cut
        before, after = mat[:c].sum(axis=0), mat[c:].sum(axis=0)
        cb, ca = cmat[:c].sum(axis=0), cmat[c:].sum(axis=0)
        mi = morder[c]
        split = {"i": int(c), "menu": mnames[mi], "T": _num(mT[mi]), "by": "class", "distance": round(dist, 4),
                 "before": {gnames[j]: int(before[j]) for j in range(G) if before[j]},
                 "after": {gnames[j]: int(after[j]) for j in range(G) if after[j]},
                 "classes_before": {CLASSES[j]: int(cb[j]) for j in range(NC) if cb[j]},
                 "classes_after": {CLASSES[j]: int(ca[j]) for j in range(NC) if ca[j]},
                 "menus_before": int(c), "menus_after": int(M - c)}
    del cmat
    off = max(0, M - MENUS_KEPT)
    mixed: dict[int, dict[str, dict[str, int]]] = {}
    if by == "method" and len(lab) and G:
        main = np.bincount(g[lab] * NC + cls_d[lab], minlength=G * NC).reshape(G, NC).argmax(axis=1)
        kl = lab[pos[MN[lab]] >= off]
        k3 = np.bincount((pos[MN[kl]] - off) * (G * NC) + g[kl] * NC + cls_d[kl],
                         minlength=(M - off) * G * NC).reshape(M - off, G, NC)
        del kl
        tot = k3.sum(axis=2)
        odd = np.argwhere(tot != k3[:, np.arange(G), main])
        for i, j in odd.tolist():
            mixed.setdefault(i + off, {})[gnames[j]] = {CLASSES[c]: int(k3[i, j, c]) for c in range(NC) if k3[i, j, c]}
        del k3, tot, odd
    menus_out = [{"menu": mnames[i], "T": _num(mT[i]), "deals": int(dpm[i]), "unknown": int(unk[i]),
                  "methods": {gnames[j]: int(mat[pos[i], j]) for j in range(G) if mat[pos[i], j]},
                  **({"by_class": mixed[int(pos[i])]} if int(pos[i]) in mixed else {})}
                 for i in morder[-MENUS_KEPT:]]
    method_rows, method_prows = _rows_out(menus_out, morder[-MENUS_KEPT:], _rebucket(rparts), _rebucket(sparts), RW,
                                          by, list(methods), sale_methods, list(smethods))
    del rparts, sparts
    side = (pos[MN] >= sp_cut[0]) if sp_cut else None
    del HI, pos
    checks = None
    if cc is not None:
        try:
            checks = _checks(cc, K=K, st=st, MN=MN, menus=menus, L=L, P=P, Q=Q, C=C, cls=cls_d, g=g, gnames=gnames,
                             side=side, split_i=int(sp_cut[0]) if sp_cut else None)
        except Exception as e:
            checks = {"v": 1, "path": cc[1], "error": f"{type(e).__name__}: {e}"[:300]}
    zero = int((P[lab] == 0).sum())
    if settle and N:
        lu = L & UD
        with np.errstate(invalid="ignore"):
            u_fig = (int((lu & (P == 0)).sum()), int((BWIN & UD).sum()), int((lu & (P > 0)).sum()))
        del lu
    else:
        u_fig = (0, 0, 0)
    qty = {"v": 1, **_ladder_counts(slice(None), LAD, ABOVE, BWIN, sold, SOLD_T, SOLD_UP),
           "ladder_menus": int(len(np.unique(MN[LAD]))), "above_menus": int(len(np.unique(MN[ABOVE])))}
    out_m: dict[str, dict] = {}
    if len(lab):
        srt = lab[np.argsort(g[lab], kind="stable")]
        bounds = np.searchsorted(g[srt], np.arange(G + 1))
        del g
        for j in range(G):
            d = srt[bounds[j]:bounds[j + 1]]
            if not len(d):
                continue
            res = _results(P[d], Q[d], C[d])
            row: dict[str, Any] = {"class": CLASSES[int(np.argmax(np.bincount(cls_d[d], minlength=len(CLASSES))))],
                                   "deals": res["deals"], "sold": None, "partly": None, "written_off": None,
                                   "ambiguous": None, "first_delay": None, "winners": res["winners"],
                                   "zero": res["zero"], "ret": res["ret"]}
            nz = np.flatnonzero(mat[:, j]) if M else np.zeros(0, dtype="int64")
            if len(nz):
                row["first_menu"], row["last_menu"] = mnames[morder[int(nz[0])]], mnames[morder[int(nz[-1])]]
            if tape:
                a = amb_d[d]
                dd = d[~a]
                sq, lq = sold[dd], Q[dd]
                lq = np.where(np.isfinite(lq), lq, 1.0)
                row.update(sold=int(((sq > 0) & (sq >= lq - 1e-9)).sum()),
                           partly=int(((sq > 0) & (sq < lq - 1e-9)).sum()), written_off=int((sq <= 0).sum()),
                           ambiguous=int(a.sum()), first_delay=_first(first[dd]))
            if side is not None:
                sb = side[d]
                row["sides"] = {"before": _results(P[d[~sb]], Q[d[~sb]], C[d[~sb]]),
                                "after": _results(P[d[sb]], Q[d[sb]], C[d[sb]])}
            row["quantity"] = _ladder_counts(d, LAD, ABOVE, BWIN, sold, SOLD_T, SOLD_UP)
            out_m[gnames[j]] = row
    del P, C, LAD, ABOVE, BWIN, OPT, SOLD_T, SOLD_UP
    try:
        _give_back()
        only = _only_where(mp, K, st, MN, L, Q, AQX, len(mnames), nd, menus)
    except Exception as e:
        only = {"v": 1, "error": f"{type(e).__name__}: {e}"[:300]}
    del K, st, MN, AQX
    unsettled = _audit_unsettled(settle, by, UD, L, cls_d, mT[live] if live else np.zeros(0), (u_me, u_pme, u_cls),
                                 list(methods), method_rows, (s_late, s_by_late, s_sp_late), list(smethods),
                                 sale_methods, u_fig)
    del UD
    return {"v": 1, "by": by, "deals": int(N), "labelled": int(len(lab)), "unknown": int(N - len(lab)),
            "ambiguous": int(amb_d.sum()), "zero": zero, "tape": tape,
            "classes": {c: int(n) for c, n in zip(CLASSES, np.bincount(cls_d, minlength=len(CLASSES)))},
            "methods": out_m, "menus": menus_out, "menus_total": int(M), "menus_with_unknown": len(with_unknown),
            "first_unknown_menu": mnames[with_unknown[0]] if with_unknown else None,
            "last_unknown_menu": mnames[with_unknown[-1]] if with_unknown else None,
            "split": split, "sales_rows": s_rows, "sales_matched": s_matched, "sales_unmatched": s_unmatched,
            "sales_unlabelled": s_unlab, "sales_ambiguous": s_amb, "sales_several_windows": s_several,
            "window": {"to": horizon},
            "sales_before": s_before, "sales_after": s_after, "sale_methods": sale_methods, "tape_why": tape_why,
            "method_rows": method_rows, "method_prows": method_prows, "sales_unnamed": sales_unnamed,
            "sale_spec": sale_spec, "quantity": qty, "only_where": only, "unsettled": unsettled,
            **({"checks": checks} if checks is not None else {})}


def _audit_unsettled(settle: int | None, by: str, UD: Any, L: Any, cls_d: Any, live_T: Any, rows: tuple,
                     mwords: list, method_rows: dict, sales: tuple, swords: list, sale_methods: dict,
                     figures: tuple = (0, 0, 0)) -> dict:
    import numpy as np

    from . import p34
    u_me, u_pme, u_cls = rows
    s_late, s_by, s_sp = sales
    u_zero, u_bwin, u_win = figures
    out: dict[str, Any] = {"h": settle, "menus": int(p34.unsettled(live_T, settle).sum()) if settle else 0,
                           "deals": int(UD.sum()), "labelled": int((UD & L).sum()),
                           "zero": int(u_zero), "best_winners": int(u_bwin), "winners": int(u_win),
                           "classes": {c: int(n) for c, n in zip(CLASSES, np.bincount(cls_d[UD], minlength=len(CLASSES)))},
                           "rows": int(u_cls.sum()),
                           "row_classes": {c: int(u_cls[j]) for j, c in enumerate(CLASSES)},
                           "method_rows": {}, "method_prows": {},
                           "sales_rows": int(s_late), "sale_methods": {}, "sale_spec": {}}

    def add(d: dict, w: str, n: int) -> None:
        if n:
            d[w] = d.get(w, 0) + int(n)
    if by == "method":
        for j, (n, pn) in enumerate(zip(u_me.tolist(), u_pme.tolist())):
            w = mwords[j] if j < len(mwords) else OTHER
            w = w if w in method_rows else OTHER
            add(out["method_rows"], w, n)
            add(out["method_prows"], w, pn)
    else:
        for j, n in enumerate(u_cls.tolist()[:len(CLASSES)]):
            add(out["method_rows"], CLASSES[j], n)
            if j in _POLICY_BLANKS:
                add(out["method_prows"], CLASSES[j], n)
    for j, (n, pn) in enumerate(zip(s_by.tolist(), s_sp.tolist())):
        w = swords[j] if j < len(swords) else OTHER
        if w:
            add(out["sale_methods"], w if w in sale_methods else OTHER, n)
        add(out["sale_spec"], w if not w or w in sale_methods else OTHER, pn)
    return out


def _ladder_counts(sel: Any, LAD: Any, ABOVE: Any, BWIN: Any, sold: Any, SOLD_T: Any, SOLD_UP: Any) -> dict:
    out: dict[str, Any] = {"ladders": int(LAD[sel].sum()), "above": int(ABOVE[sel].sum()),
                           "best_winners": int(BWIN[sel].sum()), "tape_deals": None, "tape_above": None,
                           "tape_units": None}
    if SOLD_T is not None:
        t = SOLD_T[sel]
        out.update(tape_deals=int(t.sum()), tape_above=int(SOLD_UP[sel].sum()),
                   tape_units=_jnum(sold[sel][t].max()) if t.any() else 0)
    return out


def _pandas_index(path: pathlib.Path) -> set[str]:
    if path.suffix != ".parquet":
        return set()
    import pyarrow.parquet as pq
    try:
        meta = pq.read_schema(path).pandas_metadata or {}
    except (ValueError, TypeError):
        return set()
    return {c for c in meta.get("index_columns") or [] if isinstance(c, str)}


def _only_where(mp: pathlib.Path, K: Any, st: Any, MN: Any, L: Any, Q: Any, AQX: Any, Mn: int, nd: Any = None,
                menus: dict | None = None) -> dict:
    import numpy as np
    import pyarrow.compute as pc

    from . import p34
    from .analyst_child import GOLD, NULLH, _floats, _hash, _one
    t0 = time.time()
    index = _pandas_index(mp)
    allf = [n for n, numeric in p34.table_columns(mp) if numeric and n not in p34.NOT_FEATURES and n not in index]
    feats = allf[:FEATURES_MAX]
    lab_pm = np.bincount(MN[L], minlength=Mn)
    blank_pm = np.bincount(MN[~L], minlength=Mn)
    mixed = (lab_pm > 0) & (blank_pm > 0)
    del lab_pm, blank_pm
    side = np.full(len(MN), -1, dtype="int8")
    m_d = mixed[MN] if len(MN) else np.zeros(0, dtype=bool)
    side[m_d & L] = 1
    side[m_d & ~L] = 0
    del m_d
    out: dict[str, Any] = {"v": 1, "features": len(feats), "features_all": len(allf), "menus": int(mixed.sum()),
                           "labelled": int((side == 1).sum()), "blank": int((side == 0).sum()), "n": 0,
                           "columns": []}
    if not feats or min(out["labelled"], out["blank"]) < ONLY_MIN or not len(K):
        out["seconds"] = round(time.time() - t0, 2)
        return out
    F = len(feats)
    lo, hi = np.full((2, F), np.inf), np.full((2, F), -np.inf)
    n = np.zeros((2, F), dtype="int64")
    rep = np.zeros(2, dtype="int64")
    several = dks = dorder = None
    if nd is not None and menus is not None and (nd > 1).any():
        several = nd > 1
        md = np.flatnonzero(np.repeat(several, nd))
        with np.errstate(over="ignore"):
            dk = np.repeat(K, nd)[md] ^ ((MN[md].astype("uint64") + np.uint64(1)) * GOLD)
        o = np.argsort(dk, kind="stable")
        dks, dorder = dk[o], md[o]
        del md, dk, o

    def sides(b: dict) -> Any:
        """A batch's rows (key, T, menu, qty) as int8: the side of the counted deal whose row at its largest quantity each one is, else −1."""
        h, t = _hash(b["key"]), _floats(b["T"])
        keep = np.isfinite(t) & (h != NULLH)
        if "menu" in b:
            keep &= ~((t == 0) & (_floats(b["menu"]) == 0)) & \
                ~pc.is_null(_one(b["menu"]), nan_is_null=True).to_numpy(zero_copy_only=False)
        i = np.minimum(np.searchsorted(K, h), len(K) - 1)
        keep &= K[i] == h
        d = st[i]
        if several is not None:
            at = np.flatnonzero(keep & several[i])
            if len(at):
                mi = _codes(b["menu"] if "menu" in b else b["T"], menus, grow=False)[at]
                with np.errstate(over="ignore"):
                    x = h[at] ^ ((mi.astype("uint64") + np.uint64(1)) * GOLD)
                j = np.minimum(np.searchsorted(dks, x), len(dks) - 1)
                found = (dks[j] == x) & (mi >= 0)
                d = d.copy()
                d[at[found]] = dorder[j[found]]
                keep[at[~found]] = False
        q = _floats(b["qty"]) if "qty" in b else np.ones(len(h))
        ax = AQX[d].astype("float64")
        fa = np.isfinite(ax)
        qd = np.where(fa, ax, Q[d])
        with np.errstate(invalid="ignore"):
            same = np.where(np.isnan(qd), np.isnan(q),
                            np.abs(q - qd) <= np.where(fa, QTY_TOL, 1e-9) * np.maximum(1.0, np.abs(qd)))
        return np.where(keep & same, side[d], -1).astype("int8")

    def add(j: int, k: int, v: Any) -> None:
        v = v[np.isfinite(v)]
        if len(v):
            n[k, j] += len(v)
            lo[k, j] = min(lo[k, j], float(v.min()))
            hi[k, j] = max(hi[k, j], float(v.max()))

    if mp.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(mp, pre_buffer=False)
        have = set(pf.schema_arrow.names)
        if not {"key", "T"} <= have:
            raise ValueError(f"data/{mp.name} has no key or T column")
        head = [c for c in ("key", "T", "menu", "qty") if c in have]
        rows = max(1, min(EXIT_BATCH, FEATURE_CELLS // 32))
        spans: list[list[int]] = []
        size = 0
        for g in range(pf.num_row_groups):
            r = pf.metadata.row_group(g).num_rows
            if not spans or size + r > FEATURE_SPAN:
                spans.append([])
                size = 0
            spans[-1].append(g)
            size += r
        for span in spans:
            s = [sides({c: rb.column(c) for c in head})
                 for rb in pf.iter_batches(batch_size=rows, row_groups=span, columns=head, use_threads=False)]
            s = np.concatenate(s) if s else np.zeros(0, dtype="int8")
            idx = (np.flatnonzero(s == 0), np.flatnonzero(s == 1))
            del s
            rep += (len(idx[0]), len(idx[1]))
            if not (len(idx[0]) or len(idx[1])):
                continue
            for j, c in enumerate(feats):
                off = 0
                for rb in pf.iter_batches(batch_size=rows, row_groups=span, columns=[c], use_threads=False):
                    x = _floats(rb.column(0))
                    for k in (0, 1):
                        a, z = np.searchsorted(idx[k], (off, off + len(x)))
                        if z > a:
                            add(j, k, x[idx[k][a:z] - off])
                    off += len(x)
                    del rb, x
            del idx
    else:
        rows = max(1, min(EXIT_BATCH, FEATURE_CELLS // (F + 4)))
        for b in _batches(mp, ("key", "T", "menu", "qty", *feats), rows=rows):
            s = sides(b)
            idx = (np.flatnonzero(s == 0), np.flatnonzero(s == 1))
            rep += (len(idx[0]), len(idx[1]))
            del s
            for j, c in enumerate(feats):
                x = _floats(b[c])
                for k in (0, 1):
                    add(j, k, x[idx[k]])
                del x
            del b, idx
    rng, known = [], []
    for j, c in enumerate(feats):
        nl, nb = int(n[1, j]), int(n[0, j])
        name = " ".join(str(c).split())[:AUDIT_WORD_MAX]
        if nl >= ONLY_MIN and nb >= ONLY_MIN and (hi[1, j] < lo[0, j] or hi[0, j] < lo[1, j]):
            rng.append({"name": name, "how": "range", "lab": [_jnum(lo[1, j]), _jnum(hi[1, j])],
                        "blank": [_jnum(lo[0, j]), _jnum(hi[0, j])], "n_lab": nl, "n_blank": nb})
        elif min(int(rep[0]), int(rep[1])) >= ONLY_MIN and ((nl == rep[1] and nb == 0) or (nl == 0 and nb == rep[0])):
            known.append({"name": name, "how": "known", "side": "labelled" if nl else "blank",
                          "lab": [_jnum(lo[1, j]), _jnum(hi[1, j])] if nl else None,
                          "blank": [_jnum(lo[0, j]), _jnum(hi[0, j])] if nb else None, "n_lab": nl, "n_blank": nb})
    sep = rng + known
    out.update(n=len(sep), columns=sep[:ONLY_KEPT], rows=[int(rep[1]), int(rep[0])],
               seconds=round(time.time() - t0, 2))
    return out


def _rows_out(menus_out: list, kept: list, rows: tuple, srows: tuple, RW: int, by: str, mwords: list,
              sale_methods: dict, swords: list) -> tuple[dict, dict]:
    u, n, s = rows
    mi, me, rc = u // 8 // RW, (u // 8) % RW, u % 8
    pol = [int(c) in _POLICY_BLANKS for c in rc.tolist()]
    if by == "method":
        raw = [mwords[int(i)] if int(i) < len(mwords) else OTHER for i in me]
    else:
        raw = [CLASSES[int(i)] for i in rc]
    tot: dict[str, int] = {}
    for w, k in zip(raw, n.tolist()):
        tot[w] = tot.get(w, 0) + int(k)
    order = sorted(tot, key=lambda w: (-tot[w], w))
    keep = set(order[:AUDIT_METHODS]) - {OTHER}
    name = [w if w in keep else OTHER for w in raw]
    method_rows: dict[str, int] = {}
    method_prows: dict[str, int] = {}
    for w, k, pb in zip(name, n.tolist(), pol):
        method_rows[w] = method_rows.get(w, 0) + int(k)
        if pb:
            method_prows[w] = method_prows.get(w, 0) + int(k)
    at = {int(m): j for j, m in enumerate(kept)}
    M64 = 0xFFFFFFFFFFFFFFFF
    acc: dict[int, list] = {}
    for m, w, k, d, pb in zip(mi.tolist(), name, n.tolist(), s.tolist(), pol):
        j = at.get(int(m))
        if j is not None:
            x = acc.setdefault(j, [{}, {}, {}, {}])
            x[0][w] = x[0].get(w, 0) + int(k)
            x[1][w] = (x[1].get(w, 0) + int(d)) & M64
            if pb:
                x[2][w] = x[2].get(w, 0) + int(k)
                x[3][w] = (x[3].get(w, 0) + int(d)) & M64
    for j, (c, d, pc, pd_) in acc.items():
        mo = menus_out[j]
        if c != mo.get("methods"):
            mo["rows"] = c
        mo["rk"] = {w: _hex32(v) for w, v in d.items()}
        if pc:
            mo["prows"] = pc
            mo["prk"] = {w: _hex32(v) for w, v in pd_.items()}
    su, sn, ss = srows
    if len(su):
        sp, sb = su % 2, su // 2
        smi, sme = sb // RW, sb % RW
        sacc: dict[int, list] = {}
        for m, w_i, k, d, p in zip(smi.tolist(), sme.tolist(), sn.tolist(), ss.tolist(), sp.tolist()):
            j = at.get(int(m))
            if j is None:
                continue
            w = swords[int(w_i)] if int(w_i) < len(swords) else OTHER
            w = w if not w or w in sale_methods else OTHER
            x = sacc.setdefault(j, [{}, {}, {}, {}])
            x[0][w] = x[0].get(w, 0) + int(k)
            x[1][w] = (x[1].get(w, 0) + int(d)) & M64
            if p:
                x[2][w] = x[2].get(w, 0) + int(k)
                x[3][w] = (x[3].get(w, 0) + int(d)) & M64
        for j, (c, d, pc, pd_) in sacc.items():
            menus_out[j]["srows"] = c
            menus_out[j]["srk"] = {w: _hex32(v) for w, v in d.items()}
            if pc:
                menus_out[j]["sprows"] = pc
                menus_out[j]["sprk"] = {w: _hex32(v) for w, v in pd_.items()}
    return ({w: method_rows[w] for w in sorted(method_rows, key=lambda w: (-method_rows[w], w))},
            {w: method_prows[w] for w in sorted(method_prows, key=lambda w: (-method_prows[w], w))})


def _check_rows(cols: list) -> list:
    """One row per (deal, checked method) of `cols` = [deal, method, qty, profit]: the largest qty (a blank qty last) — the rule that picks a deal's own outcome row (`_deals`)."""
    import numpy as np
    if not len(cols[0]):
        return cols
    qs = np.where(np.isfinite(cols[2]), -cols[2], np.inf)
    o = np.lexsort((qs, cols[1], cols[0]))
    del qs
    for j in range(len(cols)):
        cols[j] = cols[j][o]
    del o
    d, w = cols[0], cols[1]
    st = np.flatnonzero(np.r_[True, (d[1:] != d[:-1]) | (w[1:] != w[:-1])])
    del d, w
    if len(st) < len(cols[0]):
        for j in range(len(cols)):
            cols[j] = cols[j][st]
    return cols


def _err_bins() -> int:
    """The error histogram's bins: one below −ERR_SPAN, ERR_BIN-wide ones over ±ERR_SPAN, one at +ERR_SPAN and above."""
    return int(round(2 * ERR_SPAN / ERR_BIN)) + 2


def _compact(h: Any) -> list | None:
    """A histogram as [first non-empty bin, [its counts up to the last non-empty one]] (None: empty) — small JSON."""
    import numpy as np
    nz = np.flatnonzero(h)
    if not len(nz):
        return None
    return [int(nz[0]), [int(x) for x in h[nz[0]:nz[-1] + 1]]]


def _checks(cc: tuple, *, K: Any, st: Any, MN: Any, menus: dict, L: Any, P: Any, Q: Any, C: Any, cls: Any, g: Any,
            gnames: list, side: Any, split_i: int | None) -> dict:
    import numpy as np

    from . import p34
    from .analyst_child import GOLD, NULLH, _floats, _hash
    folder, rel = cc
    path, why = checks_table(folder, rel)
    out: dict[str, Any] = {"v": 1, "path": rel}
    if path is None:
        return {**out, "error": why}
    names = {n for n, _ in p34.table_columns(path)}
    miss = [c for c in CHECK_NEED if c not in names]
    if miss:
        return {**out, "error": f"{rel} has no {' or '.join(miss)} column"}
    N = len(P)
    nd = np.diff(np.r_[st, N]).astype("int64") if N else np.zeros(0, dtype="int64")
    one = nd == 1
    u1 = np.uint64(1)
    with np.errstate(over="ignore"):
        dk = (np.repeat(K, nd) ^ ((MN.astype("uint64") + u1) * GOLD)) if N else np.zeros(0, dtype="uint64")
    dorder = np.argsort(dk, kind="stable")
    dks = dk[dorder]
    del dk
    di_t = "int32" if N < 2 ** 31 else "int64"
    words: dict[str, int] = {"": 0}
    rows = matched = unmatched = unlabelled = no_profit = no_method = dup = 0
    cut = False
    kept = 0
    parts: list[list] = []
    for b in _batches(path, CHECK_COLS, need=CHECK_NEED):
        h = _hash(b["key"])
        n = len(h)
        rows += n
        di = np.full(n, -1, dtype="int64")
        ok = h != NULLH
        mc = _codes(b["menu"], menus, grow=False) if "menu" in b else np.full(n, -1, dtype="int64")
        if len(dks):
            has = np.flatnonzero(ok & (mc >= 0))
            with np.errstate(over="ignore"):
                x = h[has] ^ ((mc[has].astype("uint64") + u1) * GOLD)
            i = np.minimum(np.searchsorted(dks, x), len(dks) - 1)
            hit = dks[i] == x
            di[has[hit]] = dorder[i[hit]]
            del has, x, i, hit
        rest = np.flatnonzero(ok & (di < 0) & (mc < 0))
        del mc
        if len(rest) and len(K):
            i = np.minimum(np.searchsorted(K, h[rest]), len(K) - 1)
            hit = (K[i] == h[rest]) & one[i]
            di[rest[hit]] = st[i[hit]]
            del i, hit
        del rest, h, ok
        m = di >= 0
        unmatched += int((~m).sum())
        lab = np.zeros(n, dtype=bool)
        lab[m] = L[di[m]]
        matched += int(lab.sum())
        unlabelled += int((m & ~lab).sum())
        p = _floats(b["profit"])
        fin = np.isfinite(p)
        no_profit += int((lab & ~fin).sum())
        w = _codes(b["label_method"], words, cap=CHECK_METHODS + 1, strip=True, blank="")
        nom = w == 0
        no_method += int((lab & fin & nom).sum())
        keep = lab & fin & ~nom
        q = _floats(b["qty"]) if "qty" in b else np.full(n, np.nan)
        got = _check_rows([di[keep].astype(di_t), w[keep].astype("int32"), q[keep], p[keep]])
        dup += int(keep.sum()) - len(got[0])
        parts.append(got)
        kept += len(got[0])
        del b, di, m, lab, p, fin, w, nom, keep, q, got
        if kept > CHECK_ROWS_MAX:
            cut = True
            break
    del dks, dorder, one, nd
    if parts:
        cat = []
        for j in range(4):
            cat.append(np.concatenate([x[j] for x in parts]))
            for x in parts:
                x[j] = None
        del parts
        n0 = len(cat[0])
        _check_rows(cat)
        d, w, q, pp = cat
        del cat
        dup += n0 - len(d)
    else:
        d, w, q, pp = (np.zeros(0, dtype=di_t), np.zeros(0, dtype="int32"), np.zeros(0), np.zeros(0))
    cnames = list(words)
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        uc = C[d]
        oq = Q[d]
        oq[~np.isfinite(oq)] = 1.0
        bad = ~(np.isfinite(q) & (q > 0))
        q[bad] = oq[bad]
        del bad
        q *= uc
        pw = pp > 0
        good = np.isfinite(q) & (q > 0)
        np.divide(pp, q, out=pp)
        del q
        oq *= uc
        good &= np.isfinite(oq) & (oq > 0)
        own = P[d]
        aw = own > 0
        np.divide(own, oq, out=own)
        del oq
        good &= np.isfinite(own) & np.isfinite(pp)
    gidx = {nm: j for j, nm in enumerate(gnames)}
    wmap = np.array([gidx.get(nm, -2) for nm in cnames], dtype="int64")
    gd = g[d] if len(d) else np.zeros(0, dtype="int64")
    selfm = wmap[w] == gd
    good &= gd >= 0
    c = np.flatnonzero(good & ~selfm)
    out.update(rows=int(rows), matched=int(matched), unmatched=int(unmatched),
               unlabelled=int(unlabelled), no_profit=int(no_profit), no_method=int(no_method), duplicates=int(dup),
               self=int(selfm.sum()), no_cost=int((~selfm & ~good).sum()), comparable=int(len(c)), cut=cut)
    del selfm, good
    whole = len(c) == len(d)
    o = own if whole else own[c]
    err = (pp if whole else pp[c]) - o
    np.abs(o, out=o)
    np.maximum(o, 1.0, out=o)
    err /= o
    del pp, own, o
    if not whole:
        aw, pw, uc = aw[c], pw[c], uc[c]
    G1, NC = max(len(gnames), 1), len(CLASSES)
    dc = d if whole else d[c]
    code = (w if whole else w[c]).astype("int64")
    code *= G1
    code += gd if whole else gd[c]
    code *= NC
    code += cls[dc]
    sd = side[dc] if side is not None else None
    del gd, w, d, dc, c
    nb = _err_bins()
    out.update(bin=ERR_BIN, span=ERR_SPAN, bins=nb, by_result=True, split_i=split_i if side is not None else None)
    cnt = np.bincount(code) if len(code) else np.zeros(0, dtype="int64")
    uniq = np.flatnonzero(cnt)
    order = sorted(uniq.tolist(), key=lambda u: (-int(cnt[u]), u))[:CHECK_PAIRS]
    slot_of = np.full(len(cnt), -1, dtype="int64")
    slot_of[order] = np.arange(len(order))
    slot = slot_of[code] if len(code) else np.zeros(0, dtype="int64")
    del code, slot_of
    out["pairs_total"] = int(len(uniq))
    out["dropped"] = int((slot < 0).sum())
    edges = np.quantile(uc, np.linspace(0, 1, CHECK_BANDS + 1)[1:-1]) if len(uc) else np.zeros(0)
    band = np.searchsorted(edges, uc, side="right") if len(uc) else np.zeros(0, dtype="int64")
    out["bands"] = [{"lo": _round(uc[band == k].min(), 6), "hi": _round(uc[band == k].max(), 6)}
                    if (band == k).any() else None for k in range(CHECK_BANDS)]
    del uc
    S, NP = len(order), 1 + CHECK_BANDS + 2
    if out["dropped"]:
        keep = slot >= 0
        slot, err, aw, pw, band = slot[keep], err[keep], aw[keep], pw[keep], band[keep]
        sd = sd[keep] if sd is not None else None
        del keep
    bins = np.floor((err + ERR_SPAN) / ERR_BIN)
    np.clip(bins + 1, 0, nb - 1, out=bins)
    bins = bins.astype("int64")
    n_ = np.zeros((S, NP), dtype="int64")
    w_, pr_, both_, sg_ = (np.zeros((S, NP), dtype="int64") for _ in range(4))
    hist = np.zeros((S, NP, nb), dtype="int64")
    both = aw & pw
    agree = aw == pw
    for k in range(3 if sd is not None else 2):
        idx = slot * NP + (0 if k == 0 else 1 + band if k == 1 else 1 + CHECK_BANDS + sd.astype("int64"))
        for arr, x in ((n_, None), (w_, aw), (pr_, pw), (both_, both), (sg_, agree)):
            arr += np.bincount(idx, weights=None if x is None else x.astype("float64"),
                               minlength=S * NP).round().astype("int64").reshape(S, NP)
        idx *= nb
        idx += bins
        hist += np.bincount(idx, minlength=S * NP * nb).reshape(S, NP, nb)
        del idx
    del bins, aw, pw, both, agree, band

    def part(si: int, k: int) -> dict | None:
        if not n_[si, k]:
            return None
        return {"n": int(n_[si, k]), "sign": int(sg_[si, k]), "winners": int(w_[si, k]),
                "predicted": int(pr_[si, k]), "both": int(both_[si, k]), "hist": _compact(hist[si, k])}
    pairs = []
    for si, u in enumerate(order):
        wi, rem = divmod(int(u), G1 * NC)
        gi, ci = divmod(rem, NC)
        es = err[slot == si]
        qs = np.quantile(es, (0.1, 0.5, 0.9)) if len(es) else (None, None, None)
        del es
        allp = part(si, 0) or {}
        pairs.append({"method": cnames[wi], "own": gnames[gi] if gi < len(gnames) else "", "class": CLASSES[ci],
                      **{k: allp.get(k, 0) for k in ("n", "sign", "winners", "predicted", "both")},
                      "err": {"q10": _round(qs[0]), "q50": _round(qs[1]), "q90": _round(qs[2])},
                      "hist": allp.get("hist"), "bands": [part(si, 1 + k) for k in range(CHECK_BANDS)],
                      "sides": ({"before": part(si, NP - 2), "after": part(si, NP - 1)} if sd is not None else None)})
    out["pairs"] = pairs
    return out



def scores_key(job: Any) -> str:
    """The sha1 of a grid's job (risk.profile_job: the measured methods, calibration, setting) — stored with the grid (`key`); profile.due profiles again when the job of now has another."""
    return hashlib.sha1(json.dumps(job if isinstance(job, dict) else {}, sort_keys=True, default=str,
                                   separators=(",", ":")).encode()).hexdigest()


def scores_axis(step: Any) -> list[float]:
    try:
        step = float(step)
    except (TypeError, ValueError):
        step = 0.0
    n = max(1, int(round(1.0 / step))) if 0 < step <= 1 else 1
    return [round(k * step, 4) for k in range(n) if k * step < 1 - 1e-9] + [1.0]


def _scores_head(folder: str | pathlib.Path, job: dict) -> dict:
    """What every grid answer carries, a failed one too: {v, path, sig (the score table's, taken before it is read), error: None, key (the job's sha1), files (the menus and sales files it was counted on)}."""
    from . import recon
    sig = recon.scores_sig(folder)
    return {"v": SCORES_V, "path": sig[0] if sig else None, "sig": sig, "error": None, "key": scores_key(job),
            "files": file_sigs(folder)}


def _scores_setting(job: dict) -> dict:
    from . import recon
    st = job.get("setting") if isinstance(job.get("setting"), dict) else {}

    def words(v: Any) -> list[str]:
        return sorted({str(x).strip() for x in (v if isinstance(v, (list, tuple)) else []) if isinstance(x, str)
                       and str(x).strip()})
    return {"fam_off": [f for f in words(st.get("fam_off")) if f in recon.FAMILIES],
            "refs_off": words(st.get("refs_off")), "blank": words(st.get("blank"))}


def _suffix(a: Any) -> Any:
    """Counts AT each match cell as the counts at that cell AND ABOVE — what is kept when the minimum is the cell's."""
    import numpy as np
    return np.cumsum(np.asarray(a)[::-1])[::-1]


def _scores(folder: str | pathlib.Path, mp: pathlib.Path, job: dict, head: dict | None = None,
            settle: int | None = None) -> dict:
    import numpy as np
    import pandas as pd

    from . import p34, recon
    from .analyst_child import _floats
    out = dict(head or _scores_head(folder, job))
    cal = recon.CALIBRATION
    st = _scores_setting(job)
    out["setting"] = st
    try:
        out["leak"] = recon.leak_columns(folder)
    except Exception:
        out["leak"] = []
    table = recon.scores_path(folder)
    sc = recon.load_scores(table) if table else None
    if sc is not None and sc.get("error"):
        return {**out, "error": str(sc["error"])[:300], "code": sc.get("code") or "unreadable"}
    M = scores_axis(cal["grid_match_step"])
    nM = len(M)
    nC = nM
    OFF, SEEN = nC, nC + 1
    W = nC + 2
    TOP = nC - 1
    Ma = np.asarray(M, dtype="float64")
    fam_off = np.asarray([recon.FAMILIES.index(f) for f in st["fam_off"]], dtype="int64")
    refs_off = tuple(st["refs_off"])
    blank = set(st["blank"])
    measured = {str(x).strip() for x in (job.get("measured") or []) if isinstance(x, str) and str(x).strip()}
    f_match = float((cal.get("fallback_match") or {}).get("table" if sc is not None else "no_table") or 0.0)
    f_match = min(1.0, max(0.0, f_match))

    def cell_of(m: Any) -> Any:
        """The last cell a row of match `m` is kept at."""
        m = np.asarray(m, dtype="float64")
        return np.maximum(np.searchsorted(Ma, m, side="right") - 1, 0).astype("int64")
    u_cell = int(cell_of([f_match])[0])
    menus: dict[str, int] = {}
    prefixes: dict[str, int] = {}
    ref_rows: list[int] = []
    ref_menus: list[set] = []

    known = recon.method_families(sc) if sc is not None else {}
    fam_u: dict[int, Any] = {}

    def methods_of(col: Any) -> tuple:
        codes, uniq = pd.factorize(col.to_pandas() if hasattr(col, "to_pandas") else pd.Series(col),
                                   use_na_sentinel=True)
        k = len(uniq) + 1
        blk, msd = np.zeros(k, dtype=bool), np.zeros(k, dtype=bool)
        rp, roff = np.full(k, -1, dtype="int64"), np.zeros(k, dtype=bool)
        isref = np.zeros(k, dtype=bool)
        fu = np.full(k, -1, dtype="int64")
        fam_u[0] = fu
        for i, u in enumerate(uniq):
            w = str(u).strip()
            blk[i] = w in blank
            msd[i] = w in measured
            got = known.get(w)
            code = got[0] if isinstance(got, (tuple, list)) and got else got
            if isinstance(code, (int, np.integer)) and not isinstance(code, bool):
                fu[i] = int(code)
            roff[i] = bool(refs_off) and w.startswith(refs_off)
            isref[i] = isinstance(u, str) and w.startswith(REF_MARK)
            mt = REF_PREFIX.match(w) if isref[i] else None
            if mt:
                if mt.group(0) not in prefixes and len(prefixes) < SCORES_REFS:
                    prefixes[mt.group(0)] = len(prefixes)
                    ref_rows.append(0)
                    ref_menus.append(set())
                rp[i] = prefixes.get(mt.group(0), -1)
        return codes, blk, msd, rp, roff, isref

    def task_rows(b: dict, n: int) -> Any:
        if "T" in b and "menu" in b:
            return (_floats(b["T"]) == 0) & (_floats(b["menu"]) == 0)
        return np.zeros(n, dtype=bool)
    have = [c for c in SCORES_COLS if c in {n for n, _ in p34.table_columns(mp)}]
    off_menus = np.zeros(0, dtype="int64")
    if refs_off and "label_method" in have and "menu" in have:
        found: set[int] = set()
        for b in _batches(mp, ("T", "menu", "label_method"), need=(), rows=SCORES_BATCH):
            n = len(b["menu"])
            codes, _blk, _msd, _rp, roff, _isref = methods_of(b["label_method"])
            hit = roff[codes] & ~task_rows(b, n)
            if hit.any():
                mi = _codes(b["menu"], menus)
                found.update(int(x) for x in np.unique(mi[hit]) if x >= 0)
            del b, codes, roff, hit
        off_menus = np.asarray(sorted(found), dtype="int64")
    n_tier = 4
    tiers = np.zeros((n_tier, nC), dtype="int64")
    meas_c = np.zeros(nC, dtype="int64")
    gains = np.zeros(nC, dtype="int64")
    off = {"rows": 0, "gains": 0, "reference": 0}
    words = (W + 63) // 64
    bits = np.zeros((256, words), dtype="<u8")
    qslot: dict[float, int] = {}
    PRE, QW = nC + 1, nC + 2
    qc = np.zeros((64, QW), dtype="int64")
    hm = np.zeros(SCORES_HIST, dtype="int64")
    fams = np.zeros(len(recon.FAMILIES) + 1, dtype="int64")
    matched = no_score = spec_n = blanked = labelled = 0

    def mark(mi: Any, col: Any) -> None:
        """Each menu's bit of each column its rows are in (`col`: one column per row, or one for all)."""
        nonlocal bits
        ok = mi >= 0
        if not ok.any():
            return
        up = np.unique(mi[ok].astype("int64") * W + (col[ok] if isinstance(col, np.ndarray) else col))
        m_, c_ = up // W, up % W
        if len(menus) > len(bits):
            bits = np.concatenate([bits, np.zeros((max(len(bits), len(menus) - len(bits)), words), dtype="<u8")])
        np.bitwise_or.at(bits, (m_, c_ >> 6), np.left_shift(np.uint64(1), (c_ & 63).astype("uint64")))

    def by_qty(q: Any, col: Any) -> None:
        """The rows by quantity (to 6 decimals, as the join reads it) and column — the first SCORES_QTYS distinct quantities are followed."""
        nonlocal qc
        fin = np.isfinite(q)
        if not fin.any():
            return
        u, inv = np.unique(np.round(q[fin], 6) + 0.0, return_inverse=True)
        lut = np.empty(len(u), dtype="int64")
        for i, v in enumerate(u.tolist()):
            j = qslot.get(v, -1)
            if j < 0 and len(qslot) < SCORES_QTYS:
                j = qslot[v] = len(qslot)
            lut[i] = j
        sl = lut[inv]
        ok = sl >= 0
        if len(qslot) > len(qc):
            qc = np.concatenate([qc, np.zeros((max(len(qc), len(qslot) - len(qc)), QW), dtype="int64")])
        up, cnt = np.unique(sl[ok] * QW + (col[fin][ok] if isinstance(col, np.ndarray) else col),
                            return_counts=True)
        qc.reshape(-1)[up] += cnt

    for b in _batches(mp, SCORES_COLS, need=(), rows=SCORES_BATCH) if have else ():
        n = len(b[have[0]])
        if not n:
            continue
        hist = ~task_rows(b, n)
        if settle and "T" in b:
            hist &= ~p34.unsettled(_floats(b["T"]), settle)
        mi = _codes(b["menu"], menus) if "menu" in b else np.full(n, -1, dtype="int64")
        if "label_method" in b:
            codes, blk, msd, rp, roff, isref = methods_of(b["label_method"])
        else:
            codes = np.zeros(n, dtype="int64")
            blk, msd = np.zeros(1, dtype=bool), np.zeros(1, dtype=bool)
            rp, roff, isref = np.full(1, -1, dtype="int64"), np.zeros(1, dtype=bool), np.zeros(1, dtype=bool)
        ref = np.where(hist, rp[codes], -1)
        for j in np.unique(ref[ref >= 0]).tolist():
            rows_j = ref == j
            ref_rows[j] += int(rows_j.sum())
            ref_menus[j].update(int(x) for x in np.unique(mi[rows_j]) if x >= 0)
        if len(off_menus) or refs_off:
            hist &= ~(roff[codes] | np.isin(mi, off_menus))
        del ref
        mark(mi[hist], SEEN)
        p = _floats(b["profit"]) if "profit" in b else np.full(n, np.nan)
        q = _floats(b["qty"]) if "qty" in b else np.full(n, np.nan)
        lab = hist & ~np.isnan(p)
        by_qty(q[lab], PRE)
        if blank and "label_method" in b:
            drop = lab & blk[codes]
            blanked += int(drop.sum())
            lab &= ~drop
        if not lab.any():
            del b
            continue
        labelled += int(lab.sum())
        cls = _sale_classes(b["label_source"]) if "label_source" in b else np.full(n, 4, dtype="int8")
        spec, unst = lab & (cls == 2), lab & (cls == 4)
        real = lab & ~spec & ~unst
        ref = isref[codes]
        cell = np.full(n, -1, dtype="int64")
        cell[real] = TOP
        cell[unst] = u_cell
        if spec.any():
            k = int(spec.sum())
            m = np.full(k, f_match)
            fam = fam_u[0][codes[spec]].astype("int64") if "label_method" in b and 0 in fam_u \
                else np.full(k, -1, dtype="int64")
            hit = np.zeros(k, dtype=bool)
            if sc is not None and sc["rows"] and "key" in b:
                key = b["key"].to_pandas() if hasattr(b["key"], "to_pandas") else pd.Series(b["key"])
                men = (b["menu"].to_pandas() if hasattr(b["menu"], "to_pandas") else pd.Series(b["menu"])) \
                    if "menu" in b else pd.Series([None] * n, dtype=object)
                idx, hit = recon.lookup(sc, recon.row_hash(key[spec], men[spec], q[spec]))
                m = np.where(hit, np.round(sc["match"][idx].astype("float64"), 4), m)
                fam = np.where(hit, sc["family"][idx].astype("int64"), fam)
                del key, men, idx
            c = cell_of(m)
            if len(fam_off):
                c[np.isin(fam, fam_off)] = -1
            cell[spec] = c
            spec_n += k
            matched += int(hit.sum())
            no_score += int((~hit).sum())
            hm += np.bincount(np.minimum((m * SCORES_HIST + 1e-9).astype("int64"), SCORES_HIST - 1),
                              minlength=SCORES_HIST)
            fams += np.bincount(np.where(hit, fam, -1) + 1, minlength=len(fams))
            del m, fam, hit, c
        kept = cell >= 0
        tier = np.where(ref, 3, np.where(spec, 1, np.where(unst, 2, 0)))
        tiers += np.bincount(tier[kept] * nC + cell[kept], minlength=n_tier * nC).reshape(n_tier, nC)
        mk = kept & spec & ~ref & msd[codes]
        if mk.any():
            meas_c += np.bincount(cell[mk], minlength=nC)
        win = p > 0
        gains += np.bincount(cell[kept & win], minlength=nC)
        off["rows"] += int(real.sum())
        off["gains"] += int((real & win).sum())
        off["reference"] += int((real & ref).sum())
        mark(mi[kept], cell[kept])
        mark(mi[real], OFF)
        by_qty(q[kept], cell[kept])
        by_qty(q[real], OFF)
        del b, hist, mi, codes, p, lab, cls, spec, unst, real, q, cell, kept, tier, win, ref, mk

    def grid(a: Any) -> Any:
        """Counts by cell → what each match minimum keeps."""
        return _suffix(np.asarray(a[:nC], dtype="int64"))
    by_tier = [grid(tiers[t]) for t in range(n_tier)]
    rows = sum(by_tier)
    mwo = np.zeros(nC, dtype="int64")
    menus_off = menus_seen = 0
    for i in range(0, len(menus), SCORES_MENUS):
        part = np.unpackbits(np.ascontiguousarray(bits[i:i + SCORES_MENUS]).view("uint8"), axis=1,
                             bitorder="little")[:, :W].astype(bool)
        cells = np.logical_or.accumulate(part[:, :nC][:, ::-1], axis=1)[:, ::-1]
        mwo += cells.sum(axis=0)
        menus_off += int(part[:, OFF].sum())
        menus_seen += int(part[:, SEEN].sum())
        del part, cells
    used = qc[:len(qslot)]
    best = np.zeros(nC, dtype="int64")
    best_off = 0
    if len(used):
        qs = np.asarray(list(qslot), dtype="float64")
        top = np.lexsort((qs, -used[:, PRE]))[:max(1, int(cal["qty_top"]))]
        for j in top.tolist():
            best = np.maximum(best, grid(used[j]))
            best_off = max(best_off, int(used[j, OFF]))
    lam = None
    if sc is not None and sc.get("lam") is not None and len(sc["lam"]):
        v = sc["lam"][np.isfinite(sc["lam"]) & (sc["lam"] >= 0)]
        lam = round(float(np.median(v)), 6) if len(v) else None
    table_rows = int(sc["rows"]) if sc is not None else 0

    def ints(a: Any) -> list:
        return [int(x) for x in a]
    out.update(
        rows=table_rows, matched=int(matched), unmatched=max(0, table_rows - int(matched)), no_score=int(no_score),
        spec_labelled=int(spec_n), ignored=int(sc["ignored"]) if sc is not None else 0,
        dupes=int(sc["dupes"]) if sc is not None else 0, blanked=int(blanked), labelled=int(labelled), M=M,
        base={"realised": int(tiers[0].sum()), "unstated": int(by_tier[2][0]), "reference": int(by_tier[3][0]),
              "menus": int(menus_seen), "gains": int(off["gains"]), "best_qty_rows": best_off},
        cum={"rows": ints(rows), "gains": ints(grid(gains)), "menus_with_outcomes": ints(mwo),
             "best_qty_rows": ints(best), "spec": ints(by_tier[1]), "measured": ints(grid(meas_c)),
             "unstated": ints(by_tier[2]), "reference": ints(by_tier[3])},
        off={"rows": int(off["rows"]), "gains": int(off["gains"]), "menus_with_outcomes": int(menus_off),
             "best_qty_rows": best_off, "reference": int(off["reference"])},
        hist={"match": [int(x) for x in hm]},
        by_family={**{f: int(fams[i + 1]) for i, f in enumerate(recon.FAMILIES)}, "unscored": int(fams[0])},
        refs={p_: {"rows": int(ref_rows[j]), "menus": len(ref_menus[j])} for p_, j in prefixes.items()},
        lam_median=lam)
    return out


def _win_edges() -> Any:
    global _WIN_EDGES
    import numpy as np
    if _WIN_EDGES is None:
        _WIN_EDGES = np.logspace(-6, 12, 1801)
    return _WIN_EDGES


def _top_share(wc: Any, ws: Any, winners: int, total: float) -> dict | None:
    if winners <= 0 or not total > 0:
        return None
    k = max(1, math.ceil(TOP_SHARE * winners))
    need, s = k, 0.0
    for i in range(len(wc) - 1, -1, -1):
        c = int(wc[i])
        if not c:
            continue
        if c >= need:
            s += float(ws[i]) * need / c
            break
        s += float(ws[i])
        need -= c
    return {"rows": int(k), "profit": round(s, 6), "share": round(min(1.0, s / total), 6)}


def _key_max(h: Any, *cols: Any) -> tuple:
    import numpy as np
    if not len(h):
        return (h, *cols)
    o = np.argsort(h, kind="stable")
    h = h[o]
    st = np.flatnonzero(np.r_[True, h[1:] != h[:-1]])
    return (h[st], *(np.fmax.reduceat(c[o], st) for c in cols))


def _texts_at(a: Any, idx: Any) -> list:
    """The values of an Arrow column at the rows `idx`, as text (None for a blank) — a few rows' names only."""
    import pyarrow as pa
    try:
        vals = a.take(pa.array([int(i) for i in idx], type=pa.int64())).to_pylist()
    except Exception:
        return [None] * len(idx)
    return [None if v is None else _menu_id(v) if isinstance(v, float) else str(v) for v in vals]


def _plausibility(mp: pathlib.Path, sp: pathlib.Path | None, ask: dict | None, horizon: float | None = None,
                  settle: int | None = None) -> dict:
    import numpy as np

    from . import p34
    from .analyst_child import NULLH, _floats, _hash
    ask = ask if isinstance(ask, dict) else {}
    if not ask.get("fixed"):
        return {"v": 1, "fixed": False}
    fixed_price = _num(ask.get("asking_price"))
    fixed_price = fixed_price if fixed_price and fixed_price > 0 else None
    names = {n for n, _ in p34.table_columns(mp)}
    has_price = fixed_price is not None or "unit_price" in names
    out: dict[str, Any] = {"v": 1, "fixed": True, "ask": "asking_price" if fixed_price else "unit_price",
                           "slack": CEILING_SLACK, "multiple": OUTLIER_MULTIPLE}
    edges = _win_edges()
    wc = np.zeros(len(edges) + 1, dtype="int64")
    ws = np.zeros(len(edges) + 1)
    labelled = winners = 0
    win_profit = 0.0
    checked = unchecked = breach = 0
    b_win = b_excess = 0.0
    S = {"labelled": 0, "winners": 0, "win_profit": 0.0, "checked": 0, "unchecked": 0, "rows": 0, "b_win": 0.0,
         "b_excess": 0.0, "aff_lab": 0, "aff_win": 0.0, "s_checked": 0, "s_rows": 0}
    wc_s = np.zeros(len(edges) + 1, dtype="int64")
    ws_s = np.zeros(len(edges) + 1)
    u_lab = u_rows = 0
    mvocab: dict[str, int] = {"": 0}
    b_by = np.zeros(1, dtype="int64")
    b_by_s = np.zeros(1, dtype="int64")
    top: list[dict] = []
    top_s: list[dict] = []
    kh, ku, kc, kset = np.zeros(0, dtype="uint64"), np.zeros(0), np.zeros(0), np.zeros(0, dtype="uint8")
    pend: list[tuple] = []
    pend_n = 0
    tk = np.zeros(0, dtype="uint64")
    tape_why = None
    if sp:
        snames = {n for n, _ in p34.table_columns(sp)}
        if not {"key", "T", "price"} <= snames:
            tape_why = f"data/{sp.name} has no {' or '.join(x for x in ('key', 'T', 'price') if x not in snames)} column"
        else:
            parts_k: list = []
            n_k = 0
            for b in _batches(sp, ("key", "T")):
                u_ = np.unique(_hash(b["key"]))
                parts_k.append(u_)
                n_k += len(u_)
                if n_k > 2 * max(len(tk), 1 << 20):
                    tk = np.unique(np.concatenate([tk, *parts_k]))
                    parts_k, n_k = [], 0
                    if len(tk) > TAPE_KEYS_MAX:
                        break
                del b, u_
            tk = np.unique(np.concatenate([tk, *parts_k])) if parts_k else tk
            tk = tk[tk != NULLH]
            del parts_k
            if len(tk) > TAPE_KEYS_MAX:
                tape_why = f"the Sales tape has more than {TAPE_KEYS_MAX:,} keys: not measured"
                tk = np.zeros(0, dtype="uint64")
    for b in _batches(mp, PLAUS_COLS):
        h, t = _hash(b["key"]), _floats(b["T"])
        n = len(h)
        ok = np.isfinite(t) & (h != NULLH)
        if "menu" in b:
            ok &= ~((t == 0) & (_floats(b["menu"]) == 0))
        p = _floats(b["profit"]) if "profit" in b else np.full(n, np.nan)
        q = _floats(b["qty"]) if "qty" in b else np.ones(n)
        c = _floats(b["unit_cost"]) if "unit_cost" in b else np.full(n, np.nan)
        u = _floats(b["unit_price"]) if "unit_price" in b else np.full(n, np.nan)
        sk = ~p34.unsettled(t, settle) if settle else np.ones(n, dtype=bool)
        if len(tk):
            j = np.minimum(np.searchsorted(tk, h), len(tk) - 1)
            kt = ok & (tk[j] == h)
            del j
            pend.append(_key_max(h[kt], u[kt], c[kt], sk[kt].astype("uint8")))
            del kt
            pend_n += len(pend[-1][0])
            if pend_n > max(1 << 20, 2 * len(kh)):
                kh, ku, kc, kset = _key_max(*(np.concatenate([x[j] for x in [(kh, ku, kc, kset), *pend]])
                                              for j in range(4)))
                pend, pend_n = [], 0
        lab = ok & np.isfinite(p)
        labelled += int(lab.sum())
        u_rows += int((ok & ~sk).sum())
        u_lab += int((lab & ~sk).sum())
        S["labelled"] += int((lab & sk).sum())
        w = lab & (p > 0)
        winners += int(w.sum())
        S["winners"] += int((w & sk).sum())
        pw = p[w]
        win_profit += float(pw.sum())
        if len(pw):
            ix = np.searchsorted(edges, pw)
            wc += np.bincount(ix, minlength=len(wc))
            ws += np.bincount(ix, weights=pw, minlength=len(ws))
            ws_k = sk[w]
            S["win_profit"] += float(pw[ws_k].sum())
            wc_s += np.bincount(ix[ws_k], minlength=len(wc_s))
            ws_s += np.bincount(ix[ws_k], weights=pw[ws_k], minlength=len(ws_s))
            del ix, ws_k
        del w, pw
        if has_price:
            a = np.full(n, fixed_price) if fixed_price is not None else u
            can = lab & np.isfinite(a) & (a > 0) & np.isfinite(c) & np.isfinite(q) & (q > 0)
            checked += int(can.sum())
            unchecked += int((lab & ~can).sum())
            S["checked"] += int((can & sk).sum())
            S["unchecked"] += int((lab & ~can & sk).sum())
            with np.errstate(invalid="ignore"):
                ceil = q * (a - c)
                over = p - ceil
                br = can & (over > CEILING_SLACK * q * a + 1e-9)
            nb = int(br.sum())
            if nb:
                breach += nb
                pb = p[br]
                b_win += float(pb[pb > 0].sum())
                b_excess += float(over[br].sum())
                bs = br & sk
                S["rows"] += int(bs.sum())
                pbs = p[bs]
                S["b_win"] += float(pbs[pbs > 0].sum())
                S["b_excess"] += float(over[bs].sum())
                del pbs
                if "label_method" in b:
                    me = _codes(b["label_method"], mvocab, cap=AUDIT_VOCAB, strip=True, blank="")
                    b_by = np.pad(b_by, (0, max(0, len(mvocab) - len(b_by))))
                    b_by += np.bincount(me[br], minlength=len(b_by))
                    if settle:
                        b_by_s = np.pad(b_by_s, (0, max(0, len(mvocab) - len(b_by_s))))
                        b_by_s += np.bincount(me[bs], minlength=len(b_by_s))
                    del me

                def breaches(sel: Any, kept: list[dict]) -> list[dict]:
                    """The largest breaches among the rows `sel` merged into `kept` (PLAUS_EXAMPLES at most)."""
                    bi = np.flatnonzero(sel)
                    if not len(bi):
                        return kept
                    bi = bi[np.argsort(-over[bi], kind="stable")[:PLAUS_EXAMPLES]]
                    ks = _texts_at(b["key"], bi)
                    ms = _texts_at(b["label_method"], bi) if "label_method" in b else [None] * len(bi)
                    mn = _texts_at(b["menu"], bi) if "menu" in b else [None] * len(bi)
                    rows = kept + [{"key": ks[j], "T": _num(t[i]), "menu": mn[j], "qty": _num(q[i]),
                                    "unit_cost": _num(c[i]), "ask": _num(a[i]), "profit": _num(p[i]),
                                    "ceiling": _num(ceil[i]), "method": ms[j]} for j, i in enumerate(bi.tolist())]
                    return sorted(rows, key=lambda x: -((x["profit"] or 0) - (x["ceiling"] or 0)))[:PLAUS_EXAMPLES]
                top = breaches(br, top)
                if settle:
                    top_s = breaches(bs, top_s)
                del bs
            del a, can, ceil, over, br
        del b, h, t, ok, p, q, c, u, lab, sk
    if pend:
        kh, ku, kc, kset = _key_max(*(np.concatenate([x[j] for x in [(kh, ku, kc, kset), *pend]]) for j in range(4)))
        pend = []
    out.update(labelled=labelled, winners=winners, win_profit=round(win_profit, 6),
               top=_top_share(wc, ws, winners, win_profit))
    out["settle"] = {"h": settle, "labelled": u_lab, "rows": u_rows}
    settled: dict[str, Any] | None = None
    if settle and u_rows:
        settled = {"labelled": S["labelled"], "winners": S["winners"], "win_profit": round(S["win_profit"], 6),
                   "top": _top_share(wc_s, ws_s, S["winners"], S["win_profit"])}
        out["settled"] = settled
    del wc_s, ws_s
    if has_price:
        methods = {w: int(n) for w, n in sorted(zip(mvocab, b_by.tolist()), key=lambda x: (-x[1], x[0])) if n}
        out["ceiling"] = {"checked": checked, "unchecked": unchecked, "rows": breach,
                          "share": round(breach / checked, 6) if checked else None,
                          "win_profit": round(b_win, 6),
                          "win_share": round(b_win / win_profit, 6) if win_profit > 0 else None,
                          "excess": round(b_excess, 6), "methods": dict(list(methods.items())[:PLAUS_EXAMPLES]),
                          "top": top}
        if settled is not None:
            settled["ceiling"] = {"checked": S["checked"], "unchecked": S["unchecked"], "rows": S["rows"],
                                  "share": round(S["rows"] / S["checked"], 6) if S["checked"] else None,
                                  "win_profit": round(S["b_win"], 6),
                                  "win_share": round(S["b_win"] / S["win_profit"], 6) if S["win_profit"] > 0 else None,
                                  "excess": round(S["b_excess"], 6),
                                  "methods": dict([(w, int(n)) for w, n in sorted(zip(mvocab, b_by_s.tolist()),
                                                                                  key=lambda x: (-x[1], x[0])) if n]
                                                  [:PLAUS_EXAMPLES]),
                                  "top": top_s}
    else:
        out["ceiling"] = {"why": f"data/{mp.name} has no unit_price column"}
    if not sp or tape_why:
        out["outliers"] = {"why": tape_why or "no Sales tape"}
        return out
    del tk
    s_checked = s_rows = 0
    oh_parts: list = []
    ot_parts: list = []
    os_parts: list = []
    kept = kept_s = 0
    capped = False
    stop: list[dict] = []
    stop_s: list[dict] = []
    for b in _batches(sp, ("key", "T", "price")):
        h, t, pr = _hash(b["key"]), _floats(b["T"]), _floats(b["price"])
        if not len(kh):
            break
        i = np.minimum(np.searchsorted(kh, h), len(kh) - 1)
        hit = (kh[i] == h) & (h != NULLH)
        ref_p = np.where(hit, ku[i], np.nan)
        ref_c = np.where(hit, kc[i], np.nan)
        by_p = np.isfinite(ref_p) & (ref_p > 0)
        with np.errstate(invalid="ignore"):
            lim = np.where(by_p, OUTLIER_MULTIPLE * ref_p,
                           np.where(np.isfinite(ref_c) & (ref_c > 0), OUTLIER_COST * ref_c, np.nan))
            chk = np.isfinite(pr) & np.isfinite(lim) & np.isfinite(t)
            o = chk & (pr > lim)
        held = hit & (kset[i] > 0)
        s_checked += int(chk.sum())
        S["s_checked"] += int((chk & held).sum())
        no = int(o.sum())
        if no:
            s_rows += no
            oi = np.flatnonzero(o)
            oset = held[oi]
            S["s_rows"] += int(oset.sum())
            room = OUTLIER_SALES_MAX - kept
            if no > room:
                capped = True
            if room > 0:
                oh_parts.append(h[oi[:room]])
                ot_parts.append(t[oi[:room]])
                os_parts.append(oset[:room])
                kept += min(no, room)
                kept_s += int(oset[:room].sum())
            ref = np.where(by_p, ref_p, ref_c)
            mult = pr[oi] / ref[oi]

            def sales(sel: Any, kept_ex: list[dict]) -> list[dict]:
                """The most implausible of the sales `oi[sel]` merged into `kept_ex` (PLAUS_EXAMPLES at most)."""
                if not sel.any():
                    return kept_ex
                ex = oi[sel][np.argsort(-mult[sel], kind="stable")[:PLAUS_EXAMPLES]]
                ks = _texts_at(b["key"], ex)
                rows = kept_ex + [{"key": ks[j], "T": _num(t[x]), "price": _num(pr[x]), "ref": _num(ref[x]),
                                   "ref_by": "unit_price" if by_p[x] else "unit_cost",
                                   "multiple": round(float(pr[x] / ref[x]), 2)} for j, x in enumerate(ex.tolist())]
                return sorted(rows, key=lambda x: -(x["multiple"] or 0))[:PLAUS_EXAMPLES]
            stop = sales(np.ones(len(oi), dtype=bool), stop)
            if settled is not None:
                stop_s = sales(oset, stop_s)
            del oset
        del b, h, t, pr, i, hit, held, ref_p, ref_c, by_p, lim, chk, o
    oh = np.concatenate(oh_parts) if oh_parts else np.zeros(0, dtype="uint64")
    ot = np.concatenate(ot_parts) if ot_parts else np.zeros(0)
    oset_all = np.concatenate(os_parts) if os_parts else np.zeros(0, dtype=bool)
    del oh_parts, ot_parts, os_parts, kh, ku, kc, kset
    res = {"checked": s_checked, "rows": s_rows, "keys": int(len(np.unique(oh))), "capped": capped,
           "labelled": 0, "win_profit": 0.0, "win_share": 0.0 if win_profit > 0 else None, "top": stop}
    sw = S["win_profit"]
    s_keys = int(len(np.unique(oh[oset_all]))) if len(oh) else 0
    del oset_all
    if len(oh):
        o = np.lexsort((ot, oh))
        oh, ot = oh[o], ot[o]
        uk, kidx = np.unique(oh, return_inverse=True)
        t0, t1 = float(ot.min()), float(ot.max())
        span = (t1 - t0) + 2.0
        comp = kidx * span + (ot - t0)
        hz = horizon if horizon is not None else math.inf
        aff_lab, aff_win = 0, 0.0
        for b in _batches(mp, ("key", "T", "menu", "profit")):
            h, t = _hash(b["key"]), _floats(b["T"])
            p = _floats(b["profit"]) if "profit" in b else np.full(len(h), np.nan)
            ok = np.isfinite(t) & (h != NULLH) & np.isfinite(p)
            if "menu" in b:
                ok &= ~((t == 0) & (_floats(b["menu"]) == 0))
            j = np.minimum(np.searchsorted(uk, h), len(uk) - 1)
            r = np.flatnonzero(ok & (uk[j] == h))
            if len(r):
                kk, tt = j[r], t[r]
                pos = np.searchsorted(comp, kk * span + np.clip(tt - t0, -0.5, (t1 - t0) + 0.5), side="left")
                pc = np.minimum(pos, len(comp) - 1)
                good = (pos < len(comp)) & (kidx[pc] == kk) & (ot[pc] >= tt) & (ot[pc] - tt <= hz + 1e-9)
                a = r[good]
                aff_lab += int(len(a))
                pa_ = p[a]
                aff_win += float(pa_[pa_ > 0].sum())
                if settled is not None:
                    a_s = a[~p34.unsettled(t[a], settle)]
                    S["aff_lab"] += int(len(a_s))
                    pas = p[a_s]
                    S["aff_win"] += float(pas[pas > 0].sum())
                    del a_s, pas
            del b, h, t, p, ok, j, r
        res.update(labelled=aff_lab, win_profit=round(aff_win, 6),
                   win_share=round(aff_win / win_profit, 6) if win_profit > 0 else None)
    out["outliers"] = res
    if settled is not None:
        settled["outliers"] = {"checked": S["s_checked"], "rows": S["s_rows"], "keys": s_keys,
                               "capped": S["s_rows"] > kept_s, "labelled": S["aff_lab"],
                               "win_profit": round(S["aff_win"], 6),
                               "win_share": (round(S["aff_win"] / sw, 6) if sw > 0 else None), "top": stop_s}
    return out


def _give_back() -> None:
    try:
        import pyarrow as pa
        pa.default_memory_pool().release_unused()
    except Exception:
        pass
    try:
        from . import heap
        heap.trim()
    except Exception:
        pass


def oom_first() -> None:
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def main() -> int:
    oom_first()
    from . import heap
    heap.tune()
    try:
        job = json.loads(sys.stdin.read())
        out = {"ok": True, **compute(job["folder"], int(job.get("menus") or MENUS_KEPT), job.get("checks") or None,
                                     job["scores"] if isinstance(job.get("scores"), dict) else None,
                                     horizon=job.get("horizon"),
                                     ask=job["ask"] if isinstance(job.get("ask"), dict) else None,
                                     settle_horizon=job.get("settle_horizon"))}
    except ValueError as e:
        out = {"error": "value", "message": str(e)[:500]}
    except Exception as e:
        out = {"error": "other", "kind": type(e).__name__, "message": str(e)[:500]}
    sys.stdout.write("\n" + json.dumps(out, default=str) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
