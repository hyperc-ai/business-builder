"""Build an immutable, disk-backed fit snapshot in bounded batches, then exit."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil
import sys
import time

from .p34_upload import body_size, durable_json

MAX_JSON_BYTES = 8 << 20


class SnapshotChanged(RuntimeError):
    """A collector changed an input during the pre-send copy; retry safely."""


def _stamp(path: Path) -> tuple:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def snapshot(folder: str, root: Path, names: tuple | None = None, *, provenance: dict | None = None,
             stamps: dict | None = None) -> dict:
    from . import p34
    names = names or p34.REQUEST_TABLES
    sources = {name: p34.table_path(folder, name) for name in names}
    before = {name: _stamp(p) for name, p in sources.items() if p is not None}
    copies = {}
    for name, path in sources.items():
        if path is None:
            continue
        dest = root / (name + path.suffix)
        with path.open("rb") as source, dest.open("wb") as target:
            shutil.copyfileobj(source, target, length=1 << 20)
        copies[name] = dest
    after_paths = {name: p34.table_path(folder, name) for name in names}
    after = {name: _stamp(p) for name, p in after_paths.items() if p is not None}
    if before != after or sources != after_paths:
        raise SnapshotChanged("the P34 tables changed while their snapshot was copied; retry the build")
    if stamps is not None:
        stamps.update({n: ([sources[n].name, before[n][3], before[n][2]] if n in before else None) for n in names})
    if provenance is not None:
        try:
            provenance["prediction_source_sig"] = [([sources[n].name, before[n][3], before[n][2]]
                                                     if n in before else None) for n in ("menus", "sales")]
        except Exception:
            pass
    return copies


def batches(path: Path, rows: int, columns=None):
    import pandas as pd
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(path, pre_buffer=False)
        cols = [c for c in columns if c in pf.schema_arrow.names] if columns else None
        for batch in pf.iter_batches(batch_size=rows, columns=cols):
            yield batch.to_pandas()
    elif path.suffix == ".csv":
        yield from pd.read_csv(path, chunksize=rows, low_memory=False,
                               usecols=(lambda c: c in columns) if columns else None)
    elif path.suffix == ".jsonl":
        for frame in pd.read_json(path, lines=True, chunksize=rows):
            yield frame[[c for c in columns if c in frame.columns]] if columns else frame
    else:
        if path.stat().st_size > MAX_JSON_BYTES:
            raise ValueError("large JSON P34 tables must be converted to Parquet or JSONL for bounded memory")
        frame = pd.read_json(path)
        if columns:
            frame = frame[[c for c in columns if c in frame.columns]]
        for lo in range(0, max(1, len(frame)), rows):
            yield frame.iloc[lo:lo + rows]


def _types_clash(named: list) -> list:
    import pyarrow as pa
    seen: dict = {}
    for name, s in named:
        for f in s:
            seen.setdefault(f.name, []).append((name, f.type))
    out = []
    for col, types in seen.items():
        if len({str(t) for _, t in types}) < 2:
            continue
        try:
            pa.unify_schemas([pa.schema([pa.field(col, t)]) for _, t in types], promote_options="permissive")
        except (pa.ArrowTypeError, pa.ArrowInvalid):
            out.append((col, types))
    return out


def unify(named: list):
    import pyarrow as pa
    try:
        return pa.unify_schemas([s for _, s in named], promote_options="permissive")
    except (pa.ArrowTypeError, pa.ArrowInvalid) as e:
        clashes = _types_clash(named)
        if not clashes:
            raise ValueError(f"the tables' columns cannot be combined into one request: {e}") from None
        said = "; ".join(f"`{col}` is " + " but ".join(f"{t} in {n}" for n, t in types)
                         for col, types in clashes[:5])
        raise ValueError(f"the tables store a column with types that cannot be combined: {said} — write each column "
                         "with one type in every table (an id the same way everywhere, e.g. menu ids as integers), "
                         "then validate again") from None


def _check_columns(names):
    from . import recon
    bad = [str(c) for c in names if str(c).strip().lower() in recon.REPLAY_COLS]
    if bad:
        raise ValueError("Keep reconstruction evidence out of P34 input: " + ", ".join(bad[:20]))


def _sent_columns(s):
    import pyarrow as pa
    from . import p34
    return pa.schema([f for f in s if f.name not in p34.NOT_SENT])


def _table_type_error(e: BaseException) -> bool:
    return isinstance(e, TypeError) and type(e).__module__.split(".")[0] == "pyarrow"


def schema(path: Path, rows: int):
    import pyarrow as pa
    import pyarrow.parquet as pq
    if path.suffix == ".parquet":
        return pq.read_schema(path).remove_metadata()
    schemas, first = [], {}
    for i, frame in enumerate(batches(path, rows)):
        s = pa.Schema.from_pandas(frame, preserve_index=False).remove_metadata()
        for f in s:
            first.setdefault(f.name, f.type)
        empty = {c for c in frame.columns if frame[c].isna().all()}
        if empty:
            s = pa.schema([pa.field(f.name, pa.null()) if f.name in empty else f for f in s])
        schemas = [unify([*((f"data/{path.name} before row {i * rows}", x) for x in schemas),
                          (f"data/{path.name} from row {i * rows}", s)])]
    if not schemas:
        raise ValueError(f"cannot read the schema of {path.name}")
    return pa.schema([pa.field(f.name, first.get(f.name, f.type)) if pa.types.is_null(f.type) else f
                      for f in schemas[0]])


def menu_selection(path: Path | None, rows: int, window, refs_off=(), horizon=None,
                   chosen: "_Chosen | None" = None) -> tuple[set | None, dict]:
    """(the menus a request keeps — None: all of them —, its window's stats)."""
    import pandas as pd
    from . import p34
    if path is None:
        return None, {}
    cut = refs_off if hasattr(refs_off, "ref_menus") else None
    if cut is None and refs_off:
        from . import risk_cut
        cut = risk_cut.Cut({"refs_off": list(refs_off)})
    refs = cut is not None and bool(cut.refs)
    ref_ids: set = set()
    grouped, count = {}, 0
    wanted = ("T", "menu", "label_method") if refs else ("T", "menu")
    for frame in batches(path, rows, wanted + _Chosen.COLUMNS if chosen is not None else wanted):
        if not {"T", "menu"} <= set(frame.columns):
            return None, {}
        if chosen is not None:
            chosen.add(frame)
        if refs:
            ref_ids |= cut.ref_menus(frame)
        task = (frame["T"] == 0) & (frame["menu"] == 0)
        hist = frame.loc[~task, ["menu", "T"]]
        count += len(hist)
        part = hist.groupby("menu", sort=False, dropna=True)["T"].agg(["max", "size"])
        for key, latest, n in part.itertuples(name=None):
            old = grouped.get(key)
            if old:
                latest = pd.Series([old[0], latest]).max()
                n += old[1]
            grouped[key] = (latest, n)
    order = pd.DataFrame([(key, t, n) for key, (t, n) in grouped.items()], columns=["menu", "T", "rows"])
    try:
        order = order.sort_values(["T", "menu"], ascending=[False, False], na_position="last", kind="mergesort")
    except TypeError:
        order = order.assign(_id=order["menu"].astype(str)).sort_values(
            ["T", "_id"], ascending=[False, False], na_position="last", kind="mergesort")
    win = p34.norm_window(window)
    ranked = order.reset_index(drop=True)
    order = p34._ranked_for(ranked, win)
    ids = p34._order_ids(order) if "from" in win and "menus" not in win else None
    k = p34.window_menus(win, order["rows"].to_numpy(), ids)
    stats = p34._kept_span(order, k, order is not ranked)
    if win:
        stats.update(menus_total=len(order), rows_total=count)
        left = p34.settled_left_out(order, k, p34.cap_horizon(win) or horizon)
        if left:
            stats["settled_left_out"] = left
    if ref_ids and cut is not refs_off:
        return set(order["menu"].iloc[:k]) - ref_ids, stats
    return (set(order["menu"].iloc[:k]) if k < len(order) else None), stats


def _add(stats: dict, part: dict, keys) -> None:
    for key in keys:
        value = part[key]
        if isinstance(value, dict):
            _sum(stats.setdefault(key, {}), value)
        else:
            stats[key] = value


def _sum(target: dict, value: dict) -> None:
    for name, n in value.items():
        if isinstance(n, dict):
            _sum(target.setdefault(name, {}), n)
        else:
            target[name] = target.get(name, 0) + n


def _columns(schema_) -> list:
    from . import p34
    return [[field.name, str(field.type)] for field in schema_ if field.name != p34.PROFIT_SOURCE]


def build_menu(job: dict) -> dict:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from . import p34

    root = Path(job["scratch"])
    incoming = root / "source"
    incoming.mkdir()
    has_current = p34.table_path(job["folder"], "current_menu") is not None
    stamps: dict = {}
    copies = snapshot(job["folder"], incoming, ("current_menu",) if has_current else ("menus",), stamps=stamps)
    path = copies.get("current_menu") or copies.get("menus")
    if path is None:
        raise ValueError("data/menus or data/current_menu is missing")
    budget = max(64, int(os.environ.get("HCB_RAM_MB") or 256))
    rows = max(256, min(8192, budget * 8))
    own = schema(path, rows)
    wanted = [c for c in (job.get("columns") or []) if isinstance(c, (list, tuple)) and c and c[0]]
    if wanted:
        names = [str(c[0]) for c in wanted if str(c[0]) not in p34.NOT_SENT]
        fields = []
        for name in names:
            i = own.get_field_index(name)
            fields.append(own.field(i) if i >= 0 else pa.field(name, pa.null()))
        merged = pa.schema(fields)
    else:
        menus_path = p34.table_path(job["folder"], "menus")
        named = [("data/current_menu" if has_current else "data/menus", _sent_columns(own))] + (
            [("data/menus", _sent_columns(schema(menus_path, rows)))] if has_current and menus_path is not None
            else [])
        merged = unify(named)
        merged = pa.schema([field for field in merged if field.name not in p34.NOT_SENT])
    _check_columns(merged.names)
    files = {"menus": str(root / "menus.parquet")}
    current = 0
    with pq.ParquetWriter(files["menus"] + ".tmp", merged) as writer:
        for frame in batches(path, rows):
            if {"T", "menu"} <= set(frame.columns):
                frame = frame.loc[(frame["T"] == 0) & (frame["menu"] == 0)]
            if not len(frame):
                continue
            for c in p34.NOT_SENT:
                if c in frame.columns:
                    del frame[c]
            for field in merged:
                if field.name not in frame:
                    frame[field.name] = None
            current += len(frame)
            writer.write_table(pa.Table.from_pandas(frame[merged.names], schema=merged, preserve_index=False))
    os.replace(files["menus"] + ".tmp", files["menus"])
    if not current:
        raise ValueError("the current menu has no T=0 rows (menu 0) to send")
    rest: dict = {"context": job.get("context") or {}}
    if job.get("model") and not job.get("drop_model"):
        rest["model"] = job["model"]
    if job.get("confidence_correction") is not None:
        rest["confidence_correction"] = float(job["confidence_correction"])
    if job.get("max_updates"):
        rest["max_updates"] = int(job["max_updates"])
    if job.get("market_type"):
        rest["market_type"] = job["market_type"]
    stats = {"part": "menu", "history_rows": 0, "current_rows": current, "labeled_rows": 0, "sales_rows": 0,
             "history_menus": 0, "menus_total": 0, "rows_total": 0,
             "labels": {name: 0 for name in (*p34.LABEL_CLASSES, p34.UNSTATED, p34.NO_OUTCOME)},
             "sales_labels": {name: 0 for name in (*p34.LABEL_CLASSES, p34.UNSTATED)},
             "blanked": {"speculated": 0, "unstated": 0, "sales": 0},
             "policy": p34.norm_policy(job.get("label_policy"))}
    p34.menu_quote_source(stats, stamps.get("current_menu"), set(merged.names).intersection(own.names))
    manifest = {"part": "menu", "files": files, "rest": rest, "stats": stats}
    stats["menus_bytes"] = 4 * ((os.stat(files["menus"]).st_size + 2) // 3)
    stats["bytes"] = body_size(manifest)
    if job.get("send_by") and time.time() >= float(job["send_by"]):
        return {"error": "late", "message": "its menu expired while the request was built", "sent": stats}
    durable_json(root / "manifest.json", manifest)
    shutil.rmtree(incoming)
    return {"ok": True, "manifest": str(root / "manifest.json"), "sent": stats, "columns": _columns(merged)}


def _cut(setting, scores_file: Path | None):
    """The request's risk cut (risk_cut.Cut) for a job's `label_risk` — None for the default: nothing is cut and nothing below differs."""
    from . import recon, risk_cut
    setting = risk_cut.norm(setting)
    if not setting:
        return None
    reads = risk_cut.needs_score(setting)
    return risk_cut.Cut(setting, scores=recon.load_scores(scores_file) if reads else None)


def _menu_frames(copies: dict, rows: int, keep):
    import pandas as pd
    for name in ("menus", "current_menu"):
        path = copies.get(name)
        if path is None:
            continue
        for frame in batches(path, rows):
            if name == "menus" and {"T", "menu"} <= set(frame.columns):
                task = (frame["T"] == 0) & (frame["menu"] == 0)
                mask = (~task if "current_menu" in copies else pd.Series(True, index=frame.index))
                if keep is not None:
                    mask &= task | frame["menu"].isna() | frame["menu"].isin(keep)
                frame = frame.loc[mask]
            yield frame


def _menus_part(frame, policy, blank, cut, stats: dict, counts: dict, history_ids: set, dates=None, balance=None,
               reasons=None, source=0):
    from . import p34
    if balance is not None and not balance.broken:
        try:
            balance.stored(frame.loc[~cut.gone_rows(frame)] if cut is not None and cut.refs else frame)
        except Exception as e:
            balance.broken = f"{type(e).__name__}: {e}"
    part: dict = {}
    frame, _ = p34.label_request(frame, None, policy, part, blank, **({"risk": cut} if cut is not None else {}),
                                 **({"reasons": reasons} if reasons is not None else {}),
                                 **({"balance": balance} if balance is not None else {}), source=source)
    _add(stats, part, ("labels", "blanked", "policy"))
    c = p34.request_counts(frame, None)
    for key in ("history_rows", "current_rows", "labeled_rows"):
        counts[key] += c.get(key, 0)
    if dates is not None:
        try:
            dates.add(frame)
        except Exception:
            pass
    if {"T", "menu"} <= set(frame.columns):
        hist = ~((frame["T"] == 0) & (frame["menu"] == 0))
        history_ids.update(frame.loc[hist, "menu"].dropna().unique())
    return frame


def _sales_part(frame, policy, blank, cut, stats: dict, counts: dict):
    from . import p34
    part: dict = {}
    _, frame = p34.label_request(None, frame, policy, part, blank, **({"risk": cut} if cut is not None else {}))
    _add(stats, part, ("sales_labels", "blanked"))
    counts["sales_rows"] += len(frame)
    return frame


def _close_stats(stats: dict, counts: dict, history_ids: set, policy: str, blank, cut) -> None:
    """The request's counts once every batch was read: the defaults of what no batch counted, then the totals."""
    from . import p34
    for key, names in (("labels", (*p34.LABEL_CLASSES, p34.UNSTATED, p34.NO_OUTCOME)),
                       ("sales_labels", (*p34.LABEL_CLASSES, p34.UNSTATED))):
        stats.setdefault(key, {name: 0 for name in names})
    stats.setdefault("blanked", {"speculated": 0, "unstated": 0, "sales": 0})
    if blank:
        ids = p34._blank_ids(blank)
        for k in ("methods", "method_sales"):
            stats["blanked"].setdefault(k, {m: 0 for m in ids})
    if cut is not None and cut.active:
        stats["blanked"].setdefault("risk", 0)
        stats["risk"] = cut.sent()
    stats["policy"] = policy
    stats.update(counts, history_menus=len(history_ids))
    stats.setdefault("menus_total", stats["history_menus"])
    stats.setdefault("rows_total", stats["history_rows"])


KEPT_VERSION = 3
UNKEPT = "a history request is built only into its kept folder (p34_request.prepare): this job has no \"keep\""
P34_INCOMPLETE, P34_UNSETTLED, P34_COMPUTED = 1, 2, 3
BLANK_POLICY, BLANK_METHOD, BLANK_RISK = 1, 2, 3
SALE_NOT_COUNTED, SALE_UNKNOWN_KEY = 1, 2
COMPACT = 64
DEAL_PARTS = ("profit", "even", "loss", "computed", "blank", "dropped", "none")
_DEAL_PRIO = (0, 0, 0, 1, 2, 4, 3)
_CLASS_RANK = {"ours": 0, "observed": 1, "calculated": 2, "speculated": 3}


def _numbers(col):
    import numpy as np
    import pandas as pd
    return pd.to_numeric(col, errors="coerce").to_numpy(dtype="float64", na_value=np.nan)


def _chosen_flags(col):
    import pandas as pd
    return pd.to_numeric(col, errors="coerce").gt(0).fillna(False).astype(bool).to_numpy()


def _mixed(*hashes):
    import pandas as pd
    frame = pd.DataFrame({str(i): h for i, h in enumerate(hashes)})
    return pd.util.hash_pandas_object(frame, index=False).to_numpy().view("int64")


def _group_hashes(menu, t, key):
    from . import p34
    return _mixed(p34._hashes(menu), p34._hashes(t), p34._hashes(key))


def _text_hashes(col):
    import numpy as np
    import pandas as pd
    return pd.util.hash_array(np.asarray(col.astype(str), dtype=object)).view("int64")


class _Set:

    def __init__(self, dtype: str = "int64"):
        self.dtype = dtype
        self.parts: list = []

    def add(self, values) -> None:
        import numpy as np
        if len(values):
            self.parts.append(np.unique(np.asarray(values, dtype=self.dtype)))
            if len(self.parts) > COMPACT:
                self.parts = [np.unique(np.concatenate(self.parts))]

    def array(self):
        import numpy as np
        return np.unique(np.concatenate(self.parts)) if self.parts else np.empty(0, dtype=self.dtype)


def _member(sorted_values, values):
    """Each of `values` is in `sorted_values` (sorted unique) — np.searchsorted; NaN never is."""
    import numpy as np
    values = np.asarray(values)
    if not len(sorted_values) or not len(values):
        return np.zeros(len(values), dtype=bool)
    i = np.minimum(np.searchsorted(sorted_values, values), len(sorted_values) - 1)
    return sorted_values[i] == values


class _Chosen:

    COLUMNS = ("key", "qty", "historically_chosen")

    def __init__(self):
        self.groups = _Set()

    def add(self, frame) -> None:
        import numpy as np
        if not {"key", "T", "menu", "qty", "historically_chosen"} <= set(frame.columns) or not len(frame):
            return
        t, q = _numbers(frame["T"]), _numbers(frame["qty"])
        ok = _chosen_flags(frame["historically_chosen"]) & frame["key"].notna().to_numpy() & ~np.isnan(t) & \
            ~np.isnan(q) & (t != 0)
        if ok.any():
            self.groups.add(_group_hashes(frame["menu"][ok], t[ok], frame["key"][ok]))

    def array(self):
        return self.groups.array()


def _provenance(frame, names) -> dict:
    return {c: frame[c] for c in names if c in frame.columns}


def _aligned(src: dict, index) -> dict:
    """`_provenance`'s columns realigned to the rows a batch SENDS (label_request may drop rows — a reference set that is off, a dropped sales row — but keeps the index of the rest): positional arrays."""
    import numpy as np
    out = {}
    for name, col in src.items():
        if col.index.is_unique:
            out[name] = col.reindex(index).to_numpy(dtype=object)
        elif len(col) == len(index):
            out[name] = col.to_numpy(dtype=object)
        else:
            out[name] = np.full(len(index), None, dtype=object)
    return out


def _texts(values, n: int):
    import numpy as np
    import pandas as pd
    import pyarrow as pa
    from . import p34
    if values is None:
        return pa.nulls(n, pa.string())
    s = pd.Series(values, copy=False) if not isinstance(values, pd.Series) else values
    if pd.api.types.is_string_dtype(s.dtype):
        try:
            return pa.array(s, type=pa.string(), from_pandas=True)
        except (pa.ArrowInvalid, pa.ArrowTypeError):
            pass
    try:
        codes, uniques = pd.factorize(s, use_na_sentinel=True)
    except TypeError:
        codes, uniques = pd.factorize(pd.Series(p34._hashable(s), dtype=object), use_na_sentinel=True)
    words = np.array([p34._menu_text(u) for u in uniques] + [None], dtype=object)
    return pa.array(words[codes], type=pa.string())


def _id_value(v):
    import pandas as pd
    from . import p34
    v = p34._nz(v)
    if v is None or (pd.api.types.is_scalar(v) and pd.isna(v)):
        return None
    if isinstance(v, float):
        return int(v) if v.is_integer() else v
    return v if isinstance(v, (int, str)) else p34._menu_text(v)


def _id_key(v) -> tuple:
    v = _id_value(v)
    if v is None:
        return ("",)
    return ("n", float(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else ("s", str(v))


def _signs(values) -> dict:
    """{labelled, profits, losses, break_even, sum} of finite profits."""
    import numpy as np
    v = np.asarray(values, dtype="float64")
    return {"labelled": int(len(v)), "profits": int((v > 0).sum()), "losses": int((v < 0).sum()),
            "break_even": int((v == 0).sum()), "sum": float(v.sum()) if len(v) else 0.0}


def _plus(a: dict, b: dict) -> dict:
    return {k: a[k] + b[k] for k in a}


_F = ("rows", "l_lab", "l_pro", "l_los", "l_brk", "s_lab", "s_pro", "s_los", "s_brk", "lo_uns", "lo_cmp", "lo_inc",
      "b_pol", "b_met", "b_rsk", "no_lab", "w_lab", "w_pro", "w_los", "w_brk", "w_cmp")
_FI = {name: i for i, name in enumerate(_F)}


class _Kept:
    """What a kept request records beside the bytes it sends, a batch at a time (menus, then sales), and summary.json once every batch was read."""

    MENU_COLS = ("menu", "T", "key", "qty", "profit", "historically_chosen")

    def __init__(self, horizon, chosen, merged):
        import numpy as np
        import pyarrow as pa
        self.h = horizon
        self.chosen = chosen
        self.menu_type = merged.field("menu").type if "menu" in merged.names else pa.string()
        self.menu_schema = pa.schema([("menu", self.menu_type), ("T", pa.float64()), ("key", pa.string()),
                                      ("label_source", pa.string()), ("label_method", pa.string()),
                                      ("p34", pa.int8()), ("blank", pa.int8()), ("p34_open", pa.int8())])
        self.sales_schema = pa.schema([("key", pa.string()), ("T", pa.float64()), ("sale_source", pa.string()),
                                       ("sale_method", pa.string()), ("p34", pa.int8())])
        self.incomplete = self.late_rows = self.ignored = self.not_counted = self.unknown = 0
        self.late_pairs = _Set()
        self.signs = _signs([])
        self.signs_all = _signs([])
        self.numeric = True
        self.keys = {s: (_Set("float64"), _Set()) for s in ("settled", "late")}
        self._sales_keys = None
        self.index: dict = {}
        self.groups: list = []
        self.counts = np.zeros((0, len(_F)), dtype="int64")
        self.sums = np.zeros((0, 3), dtype="float64")
        self.methods: dict = {}
        self.deals: list = []
        self.deal_menu: list = []
        self.reps: list = []
        self.t_parts: list = []
        self.l_parts: list = []

    def _groups_of(self, ids, ts):
        """Global group indexes of a batch's distinct (menu id, T) pairs (`ts`: NaN — no numeric T), new ones appended."""
        import numpy as np
        out = np.empty(len(ids), dtype="int64")
        for i, (v, tv) in enumerate(zip(ids, ts)):
            idk = _id_key(v)
            k = (idk, None if np.isnan(tv) else float(tv))
            g = self.index.get(k)
            if g is None:
                g = self.index[k] = len(self.groups)
                self.groups.append((_id_value(v), k[1], idk))
            out[i] = g
        n = len(self.groups)
        if n > len(self.counts):
            grow = max(n, 2 * len(self.counts), 64)
            self.counts = np.vstack([self.counts, np.zeros((grow - len(self.counts), len(_F)), dtype="int64")])
            self.sums = np.vstack([self.sums, np.zeros((grow - len(self.sums), 3), dtype="float64")])
        return out

    def menus(self, index, table, src: dict, why):
        import numpy as np
        import pandas as pd
        import pyarrow as pa
        from . import p34
        n = table.num_rows
        f = table.select([c for c in self.MENU_COLS if c in table.column_names]).to_pandas()
        cols = set(f.columns)
        key = f["key"] if "key" in cols else pd.Series([None] * n, dtype=object)
        t = _numbers(f["T"]) if "T" in cols else np.full(n, np.nan)
        q = _numbers(f["qty"]) if "qty" in cols else np.full(n, np.nan)
        pr = _numbers(f["profit"]) if "profit" in cols else np.full(n, np.nan)
        why = np.asarray(why, dtype=np.int8) if why is not None and len(why) == n else np.zeros(n, dtype=np.int8)
        has_key = key.notna().to_numpy()
        complete = has_key & ~np.isnan(t) & ~np.isnan(q)
        hist = complete & (t != 0)
        late = p34.unsettled(t, self.h) & complete
        chosen = _chosen_flags(f["historically_chosen"]) if "historically_chosen" in cols else np.zeros(n, bool)
        grouped = np.zeros(n, dtype=bool)
        if hist.any() and len(self.chosen):
            menu = f["menu"][hist] if "menu" in cols else pd.Series([None] * int(hist.sum()), dtype=object)
            grouped[hist] = _member(self.chosen, _group_hashes(menu, t[hist], key[hist]))
        would = hist & ~chosen & grouped
        code = np.zeros(n, dtype=np.int8)
        code[would & ~late] = P34_COMPUTED
        code[late] = P34_UNSETTLED
        code[~complete] = P34_INCOMPLETE
        code_open = np.zeros(n, dtype=np.int8)
        code_open[would] = P34_COMPUTED
        code_open[~complete] = P34_INCOMPLETE
        fin = np.isfinite(pr)
        learned = hist & (code == 0) & fin
        self.incomplete += int((~complete).sum())
        self.late_rows += int(late.sum())
        if late.any():
            menu = f["menu"][late] if "menu" in cols else pd.Series([None] * int(late.sum()), dtype=object)
            self.late_pairs.add(_mixed(p34._hashes(menu), p34._hashes(t[late])))
        self.ignored += int((would & ~late & ~np.isnan(pr)).sum())
        self.signs = _plus(self.signs, _signs(pr[learned]))
        self.signs_all = _plus(self.signs_all, _signs(pr[hist & ~would & fin]))
        if complete.any():
            kc = key[complete]
            num = _numbers(kc) if self.numeric else None
            if self.numeric and np.isnan(num).any():
                self.numeric = False
            settled = (hist & ~late)[complete]
            for part, sel in (("settled", settled), ("late", late[complete])):
                if sel.any():
                    if self.numeric:
                        self.keys[part][0].add(num[sel] + 0.0)
                    self.keys[part][1].add(_text_hashes(kc[sel]))
        side = _aligned(src, index)
        self._menu_tallies(f, n, t, pr, fin, code, why, hist, key, side.get("label_method"), code_open, chosen,
                           q, side.get("label_source"))
        return pa.table([table.column("menu") if "menu" in table.column_names else pa.nulls(n, self.menu_type),
                         pa.array(t, type=pa.float64()), _texts(key, n),
                         _texts(side.get("label_source"), n), _texts(side.get("label_method"), n),
                         pa.array(code, type=pa.int8()), pa.array(why, type=pa.int8()),
                         pa.array(code_open, type=pa.int8())], schema=self.menu_schema)

    def _menu_tallies(self, f, n, t, pr, fin, code, why, hist, key, methods, code_open, chosen, q, sources) -> None:
        """The per-(menu, T) and per-T tallies of a batch's historical rows: T ≠ 0 (a row without a numeric T too — an incomplete row, in its menu's group with no T)."""
        import numpy as np
        import pandas as pd
        from . import p34
        r = ~(t == 0)
        if not r.any():
            return
        menu = f["menu"] if "menu" in f.columns else pd.Series([None] * n, dtype=object)
        tt = t[r]
        lm, mids = pd.factorize(menu[r], use_na_sentinel=False)
        lt, tids = pd.factorize(np.where(np.isnan(tt), 0.0, tt))
        _pairs, first, local = np.unique(lm.astype("int64") * len(tids) + lt, return_index=True, return_inverse=True)
        local = local.reshape(-1)
        g = self._groups_of(list(mids[lm[first]]), tt[first])
        k = len(first)
        masks = {"rows": r, "l_lab": hist & (code == 0) & fin, "s_lab": r & fin,
                 "lo_uns": (code == P34_UNSETTLED) & fin, "lo_cmp": (code == P34_COMPUTED) & fin,
                 "lo_inc": r & (code == P34_INCOMPLETE), "b_pol": r & (why == BLANK_POLICY),
                 "b_met": r & (why == BLANK_METHOD), "b_rsk": r & (why == BLANK_RISK),
                 "no_lab": hist & (code == 0) & (why == 0) & ~fin,
                 "w_lab": hist & (code_open == 0) & fin, "w_cmp": (code_open == P34_COMPUTED) & fin}
        for side, lab in (("l", masks["l_lab"]), ("s", masks["s_lab"]), ("w", masks["w_lab"])):
            masks[side + "_pro"] = lab & (pr > 0)
            masks[side + "_los"] = lab & (pr < 0)
            masks[side + "_brk"] = lab & (pr == 0)
        for name, m in masks.items():
            np.add.at(self.counts[:, _FI[name]], g, np.bincount(local[m[r]], minlength=k))
        for j, lab in enumerate((masks["l_lab"], masks["s_lab"], masks["w_lab"])):
            np.add.at(self.sums[:, j], g, np.bincount(local[lab[r]], weights=pr[lab], minlength=k))
        sel = masks["b_met"]
        if sel.any() and methods is not None:
            codes, uniq = pd.factorize(pd.Series(methods[sel], dtype=object), use_na_sentinel=True)
            names = [u.strip() if isinstance(u, str) else "" for u in uniq] + [""]
            pairs = pd.DataFrame({"g": local[sel[r]], "m": codes}).value_counts()
            for (j, mc), c in pairs.items():
                into = self.methods.setdefault(int(g[j]), {})
                into[names[mc]] = into.get(names[mc], 0) + int(c)
        dk = r & key.notna().to_numpy()
        if dk.any():
            gi = g[local[dk[r]]]
            dh = _mixed(gi.astype("uint64"), p34._hashes(key[dk]))
            u, first = np.unique(dh, return_index=True)
            self.deals.append(u)
            self.deal_menu.append(gi[first])
            if len(self.deals) > COMPACT:
                self._compact_deals()
            self._deal_reps(dh, gi, code_open[dk], why[dk], pr[dk], fin[dk], hist[dk], chosen[dk], q[dk],
                            sources[dk] if sources is not None else None)
        if hist.any():
            lrn = masks["l_lab"][hist]
            th, ph = t[hist], np.where(lrn, pr[hist], 0.0)
            ts, inv = np.unique(th, return_inverse=True)
            inv = inv.reshape(-1)
            self.t_parts.append((ts, *(np.bincount(inv, weights=w.astype("float64"), minlength=len(ts))
                                       for w in (fin[hist], ph, lrn & (ph > 0)))))
            if lrn.any():
                self.l_parts.append((th[lrn], ph[lrn].astype("float32")))
            if len(self.t_parts) > COMPACT:
                self._compact_t()

    def _compact_t(self) -> None:
        """The per-T parts as one (counts summed by T), the learned rows' parts as one."""
        import numpy as np
        if len(self.t_parts) > 1:
            ts, *cols = (np.concatenate([p[i] for p in self.t_parts]) for i in range(4))
            u, inv = np.unique(ts, return_inverse=True)
            self.t_parts = [(u, *(np.bincount(inv.reshape(-1), weights=c, minlength=len(u)) for c in cols))]
        if len(self.l_parts) > 1:
            self.l_parts = [tuple(np.concatenate([p[i] for p in self.l_parts]) for i in range(2))]

    def _by_t(self) -> list:
        import numpy as np
        from . import p34
        self._compact_t()
        if not self.t_parts:
            return []
        ts, sent, total, pos = self.t_parts[0]
        lt, lp = self.l_parts[0] if self.l_parts else (np.empty(0), np.empty(0, dtype="float32"))
        order = np.lexsort((lp, lt))
        lt = lt[order]
        lp = lp[order]
        del order
        lo = np.searchsorted(lt, ts, "left")
        k = np.searchsorted(lt, ts, "right") - lo
        med = np.zeros(len(ts))
        if len(lp):
            some = k > 0
            med[some] = (lp[(lo + (k - 1) // 2)[some]].astype("float64") + lp[(lo + k // 2)[some]]) / 2
        late = p34.unsettled(ts, self.h)
        return [{"T": float(ts[i]), "settled": not bool(late[i]), "learned": int(k[i]),
                 "profitable_share": round(float(pos[i]) / k[i], 6) if k[i] else None,
                 "mean": round(float(total[i]) / k[i], 6) if k[i] else None,
                 "median": round(float(med[i]), 6) if k[i] else None, "as_sent": int(round(sent[i]))}
                for i in range(len(ts))]

    def _compact_deals(self) -> None:
        import numpy as np
        if len(self.deals) > 1:
            u, first = np.unique(np.concatenate(self.deals), return_index=True)
            self.deals, self.deal_menu = [u], [np.concatenate(self.deal_menu)[first]]

    def _deal_reps(self, dh, gi, code_open, why, pr, fin, hist, chosen, q, sources) -> None:
        import numpy as np
        import pandas as pd
        m = len(dh)
        part = np.full(m, 6, dtype=np.int8)
        part[(why > 0) & (code_open != P34_INCOMPLETE)] = 4
        part[code_open == P34_INCOMPLETE] = 5
        part[(code_open == P34_COMPUTED) & fin] = 3
        lrn = hist & (code_open == 0) & fin
        part[lrn & (pr > 0)] = 0
        part[lrn & (pr == 0)] = 1
        part[lrn & (pr < 0)] = 2
        rank = np.asarray(_DEAL_PRIO, dtype=np.int64)[part] << 60
        if lrn.any():
            if sources is not None:
                src = pd.Series(sources[lrn], dtype=object).astype(str).str.strip().str.lower() \
                    .map(_CLASS_RANK).fillna(4).to_numpy(dtype=np.int64)
            else:
                src = np.full(int(lrn.sum()), 4, dtype=np.int64)
            qq = np.asarray(q[lrn], dtype="float64")
            bits = qq.view(np.uint64)
            bits = np.where(bits >> np.uint64(63), ~bits, bits | np.uint64(1 << 63)) >> np.uint64(8)
            bits = np.where(np.isnan(qq), np.uint64((1 << 56) - 1), bits).astype(np.int64)
            rank[lrn] |= ((~chosen[lrn]).astype(np.int64) << 59) | (src << 56) | bits
        order = np.lexsort((rank, dh))
        dh_s = dh[order]
        first = order[np.concatenate(([True], dh_s[1:] != dh_s[:-1]))] if m else order
        self.reps.append((dh[first], rank[first], part[first], gi[first]))
        if len(self.reps) > COMPACT:
            self._compact_reps()

    def _compact_reps(self) -> None:
        import numpy as np
        if len(self.reps) > 1:
            dh, rank, part, gi = (np.concatenate([x[i] for x in self.reps]) for i in range(4))
            order = np.lexsort((rank, dh))
            dh_s = dh[order]
            first = order[np.concatenate(([True], dh_s[1:] != dh_s[:-1]))] if len(dh) else order
            self.reps = [(dh[first], rank[first], part[first], gi[first])]

    def sales(self, index, table, src: dict):
        import numpy as np
        import pandas as pd
        import pyarrow as pa
        n = table.num_rows
        f = table.select([c for c in ("key", "T") if c in table.column_names]).to_pandas()
        key = f["key"] if "key" in f.columns else pd.Series([None] * n, dtype=object)
        if self._sales_keys is None:
            pick = 0 if self.numeric else 1
            self._sales_keys = (self.keys["settled"][pick].array(), self.keys["late"][pick].array())
        known, late_keys = self._sales_keys
        blank_key = key.isna().to_numpy()
        inside = np.zeros(n, dtype=bool)
        apart = np.zeros(n, dtype=bool)
        there = ~blank_key
        if there.any():
            v = _numbers(key[there]) + 0.0 if self.numeric else _text_hashes(key[there])
            inside[there] = _member(known, v)
            apart[there] = _member(late_keys, v) if self.h else False
        code = np.full(n, SALE_UNKNOWN_KEY, dtype=np.int8)
        code[apart & ~inside] = SALE_NOT_COUNTED
        code[inside] = 0
        self.not_counted += int((code == SALE_NOT_COUNTED).sum())
        self.unknown += int(((code == SALE_UNKNOWN_KEY) & ~blank_key).sum())
        side = _aligned(src, index)
        t = _numbers(f["T"]) if "T" in f.columns else np.full(n, np.nan)
        return pa.table([_texts(key, n), pa.array(t, type=pa.float64()), _texts(side.get("sale_source"), n),
                         _texts(side.get("sale_method"), n), pa.array(code, type=pa.int8())],
                        schema=self.sales_schema)

    def summary(self, *, request_id, built_at, anchor, stats: dict, cut) -> dict:
        import numpy as np
        from . import p34
        n = len(self.groups)
        c, s = self.counts[:n], self.sums[:n]
        deals = np.zeros(n, dtype="int64")
        if self.deals:
            self._compact_deals()
            deals = np.bincount(self.deal_menu[0], minlength=n)[:n]
        dparts = np.zeros((n, len(DEAL_PARTS)), dtype="int64")
        if self.reps:
            self._compact_reps()
            _dh, _rank, part, gi = self.reps[0]
            np.add.at(dparts, (gi, part.astype("int64")), 1)
        tv = np.array([np.nan if t is None else t for _, t, _ in self.groups], dtype="float64")
        entry = ~np.isnan(tv)
        late = p34.unsettled(tv, self.h)
        gone = entry & (c[:, _FI["lo_inc"]] == c[:, _FI["rows"]])

        def signs(row, sums, side: str) -> dict:
            return {"labelled": int(row[_FI[side + "_lab"]]), "profits": int(row[_FI[side + "_pro"]]),
                    "losses": int(row[_FI[side + "_los"]]), "break_even": int(row[_FI[side + "_brk"]]),
                    "sum": round(float(sums[{"l": 0, "s": 1, "w": 2}[side]]), 6)}

        def left_out(row) -> dict:
            return {"unsettled": int(row[_FI["lo_uns"]]), "computed": int(row[_FI["lo_cmp"]]),
                    "incomplete": int(row[_FI["lo_inc"]])}

        menus = []
        for i in np.flatnonzero(entry):
            row = c[i]
            e = {"menu": self.groups[i][0], "T": float(tv[i]), "rows": int(row[_FI["rows"]]), "deals": int(deals[i]),
                 "settled": None if gone[i] else not bool(late[i]), **({"incomplete": True} if gone[i] else {}),
                 "learned": signs(row, s[i], "l"), "as_sent": signs(row, s[i], "s"), "left_out": left_out(row),
                 "blank": {"policy": int(row[_FI["b_pol"]]), "method": dict(sorted(
                     self.methods.get(int(i), {}).items())), "risk": int(row[_FI["b_rsk"]])},
                 "no_label": int(row[_FI["no_lab"]]),
                 "deal_parts": {name: int(dparts[i, j]) for j, name in enumerate(DEAL_PARTS)}}
            if late[i] and not gone[i]:
                e["if_learned"] = {"learned": signs(row, s[i], "w"), "computed": int(row[_FI["w_cmp"]])}
            menus.append(e)

        def order(e):
            m = e["menu"]
            mk = (-1, "") if m is None else ((0, float(m), "") if isinstance(m, (int, float)) else (1, 0.0, str(m)))
            return (e["T"], mk)
        menus.sort(key=order, reverse=True)
        methods: dict = {}
        for into in self.methods.values():
            for m, k in into.items():
                methods[m] = methods.get(m, 0) + k
        every = c.sum(axis=0)
        blank_only = {self.groups[i][2] for i in np.flatnonzero(~entry)} - {self.groups[i][2] for i in
                                                                             np.flatnonzero(entry)}
        incomplete_menus = int(gone.sum()) + len(blank_only)
        first = tv[entry & ~gone & late & np.isfinite(tv)]
        totals = {"menus": int(entry.sum()) + len(blank_only), "settled_menus": int((entry & ~gone & ~late).sum()),
                  "unsettled_menus": int((entry & ~gone & late).sum()), "rows": int(every[_FI["rows"]]),
                  "settled_rows": int(c[entry & ~gone & ~late, _FI["rows"]].sum()),
                  "unsettled_rows": int(c[entry & ~gone & late, _FI["rows"]].sum()),
                  "unsettled_first_T": float(first.min()) if first.size else None,
                  "learned": signs(every, s.sum(axis=0), "l"), "as_sent": signs(every, s.sum(axis=0), "s"),
                  "left_out": {**left_out(every), "incomplete_menus": incomplete_menus},
                  "blank": {"policy": int(every[_FI["b_pol"]]), "method": dict(sorted(methods.items())),
                            "risk": int(every[_FI["b_rsk"]])},
                  "no_label": int(every[_FI["no_lab"]]),
                  "settled_left_out": stats.get("settled_left_out") or None,
                  "refs_off": int(cut.stats.get("ref_menus") or 0) if cut is not None and cut.refs else None}

        def label_signs(d: dict) -> dict:
            return {k: int(d[k]) for k in ("labelled", "losses", "break_even", "profits")}
        expected = {"menus_rows_dropped_incomplete": self.incomplete,
                    "menus_dropped_unsettled": int(len(self.late_pairs.array())),
                    "menus_rows_dropped_unsettled": self.late_rows,
                    "profit_values_ignored_on_non_chosen": self.ignored,
                    "sales_rows_not_counted_unsettled": self.not_counted if self.h else None,
                    "sales_rows_dropped_unknown_key": self.unknown,
                    "label_signs": label_signs(self.signs),
                    "label_signs_if_unsettled_learned": label_signs(self.signs_all)}
        return {"version": KEPT_VERSION, "request_id": request_id, "built_at": built_at, "anchor": anchor,
                "horizon": self.h, "menus": menus, "by_T": self._by_t(), "totals": totals, "expected": expected}


def _expect_tables(expect: dict, stamps: dict) -> None:
    for name in set(expect) | set(stamps):
        want, got = expect.get(name), stamps.get(name)
        if (list(want) if want is not None else None) != (list(got) if got is not None else None):
            raise SnapshotChanged(f"data/{name} changed after the request was named; retry the build")


def _expect_description(sig, text: str) -> None:
    import hashlib
    want = sig.get("description") if isinstance(sig, dict) else None
    if want is not None and hashlib.sha256(text.encode()).hexdigest()[:24] != want:
        raise SnapshotChanged("the business description changed after the request was named; retry the build")


def _expect_scores(sig, folder) -> None:
    risk = sig.get("risk") if isinstance(sig, dict) else None
    if not isinstance(risk, dict) or "scores" not in risk:
        return
    from . import recon
    want, got = risk["scores"], recon.scores_sig(folder)
    if (list(want) if want is not None else None) != (list(got) if got is not None else None):
        raise SnapshotChanged("the reconstruction score table changed after the request was named; retry the build")


def _done(path: str | Path, durable: bool) -> None:
    tmp = str(path) + ".tmp"
    if durable:
        fd = os.open(tmp, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    os.replace(tmp, path)


def _side(path: Path, schema_):
    """A sidecar's writer (parquet, row group for row group with the sent file it describes), or a no-op."""
    import contextlib
    import pyarrow.parquet as pq
    return pq.ParquetWriter(str(path) + ".tmp", schema_) if schema_ is not None else contextlib.nullcontext()


def _balance_of(job: dict, facts=False):
    lb = job.get("label_balance")
    if not lb:
        return None
    from . import p34
    from .label_balance import Balance
    if facts is False:
        facts = _facts_of(job)
    return Balance(p34.job_horizon(job), learned=isinstance(lb, dict) and bool(lb.get("learned")), facts=facts)


def _facts_of(job: dict, path=False):
    if not job.get("label_balance"):
        return None
    try:
        from .label_balance import facts_for
        return facts_for(job["folder"], path)
    except Exception:
        return None


def _close_balance(stats: dict, balance) -> None:
    if balance is None:
        return
    try:
        if not balance.broken:
            stats["balance"] = balance.result()
    except Exception as e:
        balance.broken = f"{type(e).__name__}: {e}"
    if balance.broken:
        stats["balance_error"] = str(balance.broken)[:300]


def build(job: dict) -> dict:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from . import p34

    if job.get("part") == "menu":
        return build_menu(job)
    keeps = bool(job.get("keep"))
    if not keeps and not job.get("reference"):
        raise RuntimeError(UNKEPT)
    root = Path(job["scratch"])
    incoming = root / "source"
    incoming.mkdir()
    provenance: dict = {}
    stamps: dict = {}
    copies = snapshot(job["folder"], incoming, provenance=provenance, stamps=stamps)
    if keeps and job.get("expect_tables") is not None:
        _expect_tables(job["expect_tables"], stamps)
    if "menus" not in copies and "current_menu" not in copies:
        raise ValueError("data/menus or data/current_menu is missing")
    description = p34.description_text(job["folder"], job.get("window"), job.get("description"),
                                       p34.left_out(job.get("label_policy"), job.get("label_blank")))
    if keeps:
        _expect_description(job.get("sig"), description)
    cut = None
    if job.get("label_risk"):
        from . import risk_cut
        setting = risk_cut.norm(job["label_risk"])
        scores_file = None
        if risk_cut.needs_score(setting):
            try:
                scores_file = risk_cut.snapshot_scores(job["folder"], incoming)
            except SnapshotChanged:
                raise
            except Exception:
                scores_file = incoming / "label_scores.unreadable"
            if keeps:
                _expect_scores(job.get("sig"), job["folder"])
        cut = _cut(setting, scores_file)
    budget = max(64, int(job.get("batch_mb") or os.environ.get("HCB_RAM_MB") or 512))
    rows = max(256, min(8192, budget * 8))
    chosen = _Chosen() if keeps else None
    keep, stats = menu_selection(copies.get("menus"), rows, job.get("window"),
                                 **({"refs_off": cut} if cut is not None and cut.refs else {}),
                                 horizon=p34.job_horizon(job), **({"chosen": chosen} if chosen is not None else {}))
    if chosen is not None and "current_menu" in copies:
        for frame in batches(copies["current_menu"], rows, ("T", "menu") + _Chosen.COLUMNS):
            chosen.add(frame)
    try:
        from . import predictions
        if predictions.enabled():
            stats.update(provenance)
    except Exception:
        pass
    merged = unify([(f"data/{name}", _sent_columns(schema(copies[name], rows))) for name in ("menus", "current_menu")
                    if name in copies])
    rows = max(64, min(rows, budget * 1024 * 1024 // max(1, len(merged)) // 128))
    merged = pa.schema([field for field in merged if field.name not in p34.NOT_SENT])
    source = int((job.get("sig") or {}).get(p34.PROFIT_SOURCE) or 0)
    if source:
        merged = merged.append(pa.field(p34.PROFIT_SOURCE, pa.string()))
    _check_columns(merged.names)
    files = {name: str(root / f"{name}.parquet") for name in ("menus", "sales")}
    history_ids = set()
    counts = {"history_rows": 0, "current_rows": 0, "labeled_rows": 0, "sales_rows": 0}
    policy = p34.norm_policy(job.get("label_policy"))
    blank = job.get("label_blank") or ()
    dates = p34.DateTally(p34.job_horizon(job))
    balance = _balance_of(job)
    kept = _Kept(p34.job_horizon(job), chosen.array(), merged) if keeps else None
    with pq.ParquetWriter(files["menus"] + ".tmp", merged) as writer, \
            _side(root / "menus.labels.parquet", kept.menu_schema if kept else None) as side:
        for frame in _menu_frames(copies, rows, keep):
            src = _provenance(frame, p34.LABEL_COLS) if kept else None
            why: list | None = [] if kept else None
            frame = _menus_part(frame, policy, blank, cut, stats, counts, history_ids, dates, balance, reasons=why,
                                source=source)
            for field in merged:
                if field.name not in frame:
                    frame[field.name] = None
            table = pa.Table.from_pandas(frame[merged.names], schema=merged, preserve_index=False)
            writer.write_table(table)
            if kept is not None:
                side.write_table(kept.menus(frame.index, table, src, why[0] if why else None))
    _done(files["menus"], keeps)
    sp = copies.get("sales")
    sales_schema = schema(sp, rows) if sp else pa.schema([
        ("key", pa.string()), ("T", pa.float64()), ("qty", pa.float64())])
    sales_schema = pa.schema([field for field in sales_schema if field.name not in p34.SALE_COLS])
    _check_columns(sales_schema.names)
    with pq.ParquetWriter(files["sales"] + ".tmp", sales_schema) as writer, \
            _side(root / "sales.labels.parquet", kept.sales_schema if kept else None) as side:
        for frame in (batches(sp, rows) if sp else []):
            src = _provenance(frame, p34.SALE_COLS) if kept else None
            frame = _sales_part(frame, policy, blank, cut, stats, counts)
            table = pa.Table.from_pandas(frame, schema=sales_schema, preserve_index=False)
            writer.write_table(table)
            if kept is not None:
                side.write_table(kept.sales(frame.index, table, src))
    _done(files["sales"], keeps)
    if kept is not None:
        for name in ("menus.labels.parquet", "sales.labels.parquet"):
            _done(root / name, True)
    _close_stats(stats, counts, history_ids, policy, blank, cut)
    if {"T", "menu"} <= set(merged.names):
        stats["dates"] = dates.counts()
    _close_balance(stats, balance)
    rest = {"business_description": description, "grounding_mode": "business_led"}
    if job.get("model") and not job.get("drop_model"):
        rest["model"] = job["model"]
    if job.get("mock"):
        rest["mock"] = True
    if job.get("confidence_correction") is not None:
        rest["confidence_correction"] = float(job["confidence_correction"])
    if job.get("max_updates"):
        rest["max_updates"] = int(job["max_updates"])
    if job.get("context") is not None:
        rest["context"] = job["context"]
    if job.get("market_type"):
        rest["market_type"] = job["market_type"]
    manifest = {"files": files, "rest": rest, "stats": stats}
    stats.update({name + "_bytes": 4 * ((os.stat(path).st_size + 2) // 3) for name, path in files.items()})
    stats["bytes"] = body_size(manifest)
    if job.get("send_by") and time.time() >= float(job["send_by"]):
        return {"error": "late", "message": "its menu expired while the request was built", "sent": stats}
    out = {"ok": True, "manifest": str(root / "manifest.json"), "sent": stats, "columns": _columns(merged)}
    if kept is not None:
        manifest = _kept_manifest(job, root, kept, manifest, merged, cut, stamps)
        out["request_id"] = manifest["request_id"]
    durable_json(root / "manifest.json", manifest)
    shutil.rmtree(incoming)
    if kept is not None:
        _private(root)
    return out


def _anchor(sig, stamps: dict, built_at: float) -> float:
    tables = sig.get("tables") if isinstance(sig, dict) and isinstance(sig.get("tables"), dict) else stamps
    for name in ("menus", "current_menu"):
        try:
            return float((tables or {})[name][1]) / 1e9
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return built_at


def _kept_manifest(job: dict, root: Path, kept: _Kept, manifest: dict, merged, cut, stamps: dict) -> dict:
    from .p34_upload import sha256
    rid = job.get("request_id")
    built_at = job.get("built_at") or round(time.time(), 3)
    anchor = _anchor(job.get("sig"), stamps, built_at)
    files = manifest["files"]
    sha = {name: sha256(path) for name, path in files.items()}
    stats = manifest["stats"]
    stats["request"] = {"id": rid, "sha": sha, **({"anchor": anchor} if kept.h else {})}
    sm = kept.summary(request_id=rid, built_at=built_at, anchor=anchor, stats=stats, cut=cut)
    durable_json(root / "summary.json", sm, default=str)
    durable_json(root / "summary_head.json", {k: v for k, v in sm.items() if k not in ("menus", "by_T")}, default=str)
    return {"version": KEPT_VERSION, "request_id": rid, "sig": job.get("sig"), "built_at": built_at, "anchor": anchor,
            "horizon": kept.h, "files": {name: Path(path).name for name, path in files.items()}, "sha256": sha,
            "rest": manifest["rest"], "stats": stats, "columns": _columns(merged)}


def _private(root: Path) -> None:
    try:
        os.chmod(root, 0o700)
        for path in root.iterdir():
            if path.is_file():
                os.chmod(path, 0o600)
    except OSError:
        pass


COUNT_SETTINGS_MAX = 4
COUNT_BYTES = ("menus_bytes", "sales_bytes", "bytes")


def _width(path: Path | None) -> int:
    try:
        if path is not None and path.suffix == ".parquet":
            import pyarrow.parquet as pq
            return len(pq.read_schema(path).names)
        if path is not None and path.suffix == ".csv":
            with path.open("r", encoding="utf-8-sig", errors="replace") as f:
                return f.readline().count(",") + 1
    except Exception:
        pass
    return 64


class _Tally:

    def __init__(self, late=None):
        self.pre: dict = {}
        self.post: dict = {}
        self.menus: set = set()
        self.gains = 0
        self.unlabelled = 0
        self.deals: list = []
        self.sample_h = None
        self.sample_hit: list = []
        self.unl_qty: dict = {}
        self.late = late
        self.settled = _Tally() if late is not None else None
        self.late_rows = 0
        self.late_hit: list = []
        self.oldest_late = None
        self.entries = ((set(), set()), (set(), set())) if late is not None else None

    @staticmethod
    def _masks(frame):
        import numpy as np
        hist = (~((frame["T"] == 0) & (frame["menu"] == 0))).to_numpy() if {"T", "menu"} <= set(frame.columns) \
            else np.ones(len(frame), dtype=bool)
        lab = (frame["profit"].notna().to_numpy() & hist) if "profit" in frame.columns else \
            np.zeros(len(frame), dtype=bool)
        return hist, lab

    def _late_of(self, frame, hist):
        """The frame's history rows of an unsettled T (a bool per row) — all False without a horizon or a T column."""
        import numpy as np
        if self.late is None or "T" not in frame.columns:
            return np.zeros(len(frame), dtype=bool)
        return np.asarray(self.late(frame["T"]), dtype=bool) & hist

    @staticmethod
    def _per_qty(into: dict, frame, lab) -> None:
        import pandas as pd
        if "qty" not in frame.columns or not lab.any():
            return
        q = pd.to_numeric(frame["qty"][lab], errors="coerce").round(6)
        for k, n in q.value_counts(dropna=True).items():
            into[float(k)] = into.get(float(k), 0) + int(n)

    def before(self, frame) -> None:
        hist, lab = self._masks(frame)
        self._per_qty(self.pre, frame, lab)
        free = hist & ~lab
        self.unlabelled += int(free.sum())
        if self.sample_h is not None and free.any():
            import numpy as np
            from . import recon
            self._per_qty(self.unl_qty, frame, free)
            if len(self.sample_h) and {"key", "menu", "qty"} <= set(frame.columns):
                h = recon.row_hash(frame["key"][free], frame["menu"][free], frame["qty"][free])
                self.sample_hit.append(h[np.isin(h, self.sample_h)])
        if self.settled is not None:
            late = self._late_of(frame, hist)
            self.settled.sample_h = self.sample_h
            if late.any():
                if self.sample_h is not None and len(self.sample_h) and {"key", "menu", "qty"} <= set(frame.columns):
                    import numpy as np
                    from . import recon
                    gone = free & late
                    if gone.any():
                        h = recon.row_hash(frame["key"][gone], frame["menu"][gone], frame["qty"][gone])
                        self.late_hit.append(h[np.isin(h, self.sample_h)])
                frame = frame.loc[~late]
            self.settled.before(frame)

    def after(self, frame) -> None:
        from . import recon
        hist, lab = self._masks(frame)
        if self.settled is not None:
            self._entries(frame, lab)
            late = self._late_of(frame, hist)
            if late.any():
                import pandas as pd
                t = pd.to_numeric(frame["T"][late], errors="coerce").min()
                if pd.notna(t) and (self.oldest_late is None or float(t) < self.oldest_late):
                    self.oldest_late = float(t)
                self.late_rows += int((lab & late).sum())
                self.settled.after(frame.loc[~late])
            else:
                self.settled.after(frame)
        if not lab.any():
            return
        self._per_qty(self.post, frame, lab)
        if "menu" in frame.columns:
            self.menus.update(frame["menu"][lab].dropna().unique().tolist())
        self.gains += int((frame["profit"][lab] > 0).sum())
        if {"key", "menu"} <= set(frame.columns):
            self.deals.append(recon.row_hash(frame["key"][lab], frame["menu"][lab], 0))

    def _entries(self, frame, lab) -> None:
        import numpy as np
        import pandas as pd
        if not {"menu", "T", "key", "qty"} <= set(frame.columns):
            return
        t, q = _numbers(frame["T"]), _numbers(frame["qty"])
        ok = frame["key"].notna().to_numpy() & ~np.isnan(t) & ~np.isnan(q) & (t != 0)
        if not ok.any():
            return
        late = np.asarray(self.late(t), dtype=bool)
        for side in (0, 1):
            for into, sel in zip(self.entries[side], (ok & (late == bool(side)), ok & (late == bool(side)) & lab)):
                if sel.any():
                    u = pd.DataFrame({"m": frame["menu"].to_numpy()[sel], "t": t[sel]}).drop_duplicates()
                    into.update(zip(map(_id_key, u["m"]), u["t"].tolist()))

    def best(self, top: int) -> int:
        """The most labelled rows sharing one quantity, as sent — among the `top` quantities with the most labelled rows as stored (the smaller quantity first on a tie)."""
        names = sorted(self.pre, key=lambda q: (-self.pre[q], q))[:max(1, int(top))]
        return max((self.post.get(q, 0) for q in names), default=0)

    def deals_2q(self) -> int:
        import numpy as np
        if not self.deals:
            return 0
        _u, n = np.unique(np.concatenate(self.deals), return_counts=True)
        return int((n >= 2).sum())


def _sample_rows(folder: str, sample: dict, rows: int):
    import numpy as np
    import pandas as pd
    from . import recon
    root = Path(folder).resolve()
    path = (root / str(sample.get("file") or "")).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError("the sample is not a file inside the business folder")
    wanted = tuple(dict.fromkeys(("menu", "key", "qty", "family", "method", "match", *recon.EVIDENCE_COLS)))
    menus, qty, match, fam, hashes = [], [], [], [], []
    read = 0
    for frame in batches(path, rows, wanted):
        frame = frame.reset_index(drop=True)
        read += len(frame)
        if not {"menu", "key", "qty"} <= set(frame.columns):
            raise ValueError("the sample has no menu, key or qty column")
        if "match" not in frame.columns:
            frame, _errors = recon.score_frame(frame)
        m, q = (pd.to_numeric(frame[c], errors="coerce").to_numpy(dtype="float64", na_value=np.nan)
                for c in ("match", "qty"))
        ok = np.isfinite(m) & np.isfinite(q)
        words = [str(w).strip().lower() for w in frame["family"]] if "family" in frame.columns else [""] * len(frame)
        f = np.array([recon.FAMILIES.index(w) if w in recon.FAMILIES else -1 for w in words], dtype="int16")
        menus.append(np.array([recon.menu_text(x) for x in frame["menu"]], dtype=object)[ok])
        qty.append(np.round(q[ok], 6))
        match.append(np.round(m[ok], 4))
        fam.append(f[ok])
        hashes.append(recon.row_hash(frame["key"], frame["menu"], frame["qty"])[ok])
    if not menus:
        return (*(np.empty(0, dtype=t) for t in (object, "float64", "float64", "int16")), read,
                np.empty(0, dtype=np.uint64))
    return (*(np.concatenate(x) for x in (menus, qty, match, fam)), read, np.concatenate(hashes))


def _projection(sample: dict, rows_: tuple, cut, tally: _Tally, history_menus: int, best: int,
                with_outcomes: int, settled: bool = False) -> dict:
    import numpy as np
    from . import recon
    menus, qty, match, fam, read, h = rows_
    view = tally.settled if settled and tally.settled is not None else tally
    n = int(len(qty))
    found = np.unique(np.concatenate(tally.sample_hit)) if tally.sample_hit else np.empty(0, dtype=np.uint64)
    real = np.isin(h, found)
    once = np.zeros(n, dtype=bool)
    if n:
        once[np.unique(h, return_index=True)[1]] = True
    late = np.zeros(n, dtype=bool)
    if view is not tally and tally.late_hit:
        late = np.isin(h, np.unique(np.concatenate(tally.late_hit)))
    valid = real & once & ~late
    keep = valid.copy()
    if cut.match_min > 0:
        keep &= match >= cut.match_min
    if cut.fam_off:
        keep &= ~np.isin(fam, cut.fam_off)
    scale = 1.0 if sample.get("drawn") == "all" or not read else tally.unlabelled / read
    by_qty: dict = {}
    for q in qty[keep].tolist():
        by_qty[q] = by_qty.get(q, 0) + 1
    more = {q: min(int(math.floor(c * scale)), int(view.unl_qty.get(float(q), 0))) for q, c in by_qty.items()}
    one_qty = max([int(best), *(int(view.post.get(float(q), 0)) + m for q, m in more.items())])
    have = {recon.menu_text(x) for x in view.menus}
    sample_menus = len(set(menus[valid].tolist()))
    kept_menus = set(menus[keep].tolist())
    new_menus = len(kept_menus - have)
    grown = new_menus * (history_menus / sample_menus) if sample_menus else 0.0
    out = {"sample_rows": int(read), "scored": n, "not_history": int((~real).sum()),
           "dupes": int((real & ~once).sum()), "kept": int(keep.sum()), "scale": round(scale, 6),
           "by_qty": {f"{q:g}": c for q, c in sorted(by_qty.items())},
           "projected": int(sum(more.values())),
           "menus": {"sample": sample_menus, "kept": len(kept_menus), "new": new_menus,
                     "history": int(history_menus)},
           "rows_one_qty": int(one_qty),
           "menus_with_outcomes": int(min(history_menus, with_outcomes + math.floor(grown)))}
    if view is not tally:
        out["unsettled_rows"] = int((real & once & late).sum())
    return out


COUNT_SPLIT = ("rows", "menus", "menus_with_outcomes", "best_qty_rows", "gains", "deals_2q")


def _learned_sent(sent: dict, tally: _Tally, cut, top: int, horizon: int) -> dict:
    s = tally.settled
    late, late_lab = tally.entries[1]
    ids = [[{m for m, _t in pairs} for pairs in side] for side in tally.entries]
    learned = {"rows": max(0, int(sent["rows"]) - int(tally.late_rows)), "menus": len(ids[0][0]),
               "menus_with_outcomes": len(ids[0][1]), "best_qty_rows": int(s.best(top)), "gains": int(s.gains),
               "deals_2q": s.deals_2q()}
    part: dict = {k: max(0, int(sent[k]) - int(learned[k])) for k in COUNT_SPLIT}
    part.update(menus=len(late), menus_with_outcomes=len(late_lab), menus_all=len(ids[0][0] | ids[1][0]),
                menus_with_outcomes_all=len(ids[0][1] | ids[1][1]))
    tiers = sent.get("by_tier")
    u = cut.stats.get("unsettled") if isinstance(cut.stats.get("unsettled"), dict) else None
    part["by_tier"] = part["unstated"] = None
    if isinstance(tiers, dict):
        if u is not None and not u.get("error"):
            learned["by_tier"] = {k: max(0, int(v) - int(u.get(k) or 0)) for k, v in tiers.items()}
            part["by_tier"] = {k: int(u.get(k) or 0) for k in tiers}
            learned["unstated"] = max(0, int(sent["unstated"]) - int(u.get("unstated_kept") or 0))
            part["unstated"] = int(u.get("unstated_kept") or 0)
        else:
            learned["by_tier"] = None
    part.update(horizon=int(horizon), oldest_T=tally.oldest_late)
    return {**sent, **learned, "unsettled": part}


def count(job: dict) -> dict:
    from . import p34, recon, risk_cut
    folder = job["folder"]
    names = (*p34.REQUEST_TABLES, "scores")

    def paths() -> dict:
        got = {name: p34.table_path(folder, name) for name in p34.REQUEST_TABLES}
        got["scores"] = recon.scores_path(folder)
        return got

    def stamps(ps: dict) -> dict:
        return {name: _stamp(ps[name]) if ps[name] is not None else None for name in names}

    src = paths()
    before = stamps(src)
    if src["menus"] is None and src["current_menu"] is None:
        raise ValueError("data/menus or data/current_menu is missing")
    copies = {name: src[name] for name in p34.REQUEST_TABLES if src[name] is not None}
    settings = [risk_cut.norm(x) for x in (job.get("settings") or [{}])][:COUNT_SETTINGS_MAX]
    measured = job.get("measured") if isinstance(job.get("measured"), (list, tuple)) else None
    top = int(job.get("qty_top") or recon.CALIBRATION["qty_top"])
    reads = any(risk_cut.needs_score(x) for x in settings)
    scores = recon.load_scores(src["scores"]) if reads else None
    budget = max(64, int(os.environ.get("HCB_RAM_MB") or 512))
    rows = max(256, min(8192, budget * 8))
    rows = max(64, min(rows, budget * 1024 * 1024 // max(1, max(_width(src["menus"]), _width(src["current_menu"])))
                       // 128))
    policy = p34.norm_policy(job.get("label_policy"))
    blank = job.get("label_blank") or ()
    sample = job.get("sample") if isinstance(job.get("sample"), dict) else None
    sample_rows = _sample_rows(folder, sample, rows) if sample else None
    horizon = p34.job_horizon(job)
    late = (lambda t: p34.unsettled(t, horizon)) if horizon else None
    results = []
    facts = _facts_of(job, src["scores"])
    for setting in settings:
        cut = risk_cut.Cut(setting, scores=scores, measured=measured, **({"late": late} if late else {}))
        keep, stats = menu_selection(copies.get("menus"), rows, job.get("window"),
                                     **({"refs_off": cut} if cut.refs else {}), horizon=horizon)
        history_ids: set = set()
        counts = {"history_rows": 0, "current_rows": 0, "labeled_rows": 0, "sales_rows": 0}
        tally = _Tally(late)
        dates = p34.DateTally(horizon)
        balance = _balance_of(job, facts)
        if sample_rows is not None:
            import numpy as np
            tally.sample_h = np.unique(sample_rows[5])
        for frame in _menu_frames(copies, rows, keep):
            tally.before(frame.loc[~cut.gone_rows(frame)] if cut.refs else frame)
            tally.after(_menus_part(frame, policy, blank, cut, stats, counts, history_ids, dates, balance))
        sp = copies.get("sales")
        for frame in (batches(sp, rows) if sp else []):
            _sales_part(frame, policy, blank, cut, stats, counts)
        _close_stats(stats, counts, history_ids, policy, blank, cut)
        if {"T", "menu"} <= {n for name in ("menus", "current_menu") for n, _ in p34._columns(copies.get(name))}:
            stats["dates"] = dates.counts()
        _close_balance(stats, balance)
        tiers = None
        if measured is not None:
            tiers = {k: int(cut.stats[k]) for k in risk_cut.TIERS}
        best = tally.best(top)
        sent = {"rows": int(stats["labeled_rows"]), "by_tier": tiers,
                "unstated": int(cut.stats.get("unstated_kept", stats["labels"].get(p34.UNSTATED, 0))),
                "menus": int(stats["history_menus"]), "menus_with_outcomes": len(tally.menus),
                "best_qty_rows": int(best), "gains": int(tally.gains), "deals_2q": tally.deals_2q(),
                "sales_rows": int(stats["sales_rows"]), "blanked": stats["blanked"]}
        every = sent
        if late is not None:
            sent = _learned_sent(sent, tally, cut, top, horizon)
        res = {"setting": setting, "stats": stats, "sent": sent}
        if sample_rows is not None:
            res["projection"] = _projection(sample, sample_rows, cut, tally, int(sent["menus"]),
                                            int(sent["best_qty_rows"]), int(sent["menus_with_outcomes"]),
                                            settled=late is not None)
            if late is not None:
                u = sent["unsettled"]
                whole = _projection(sample, sample_rows, cut, tally, u["menus_all"], int(every["best_qty_rows"]),
                                    u["menus_with_outcomes_all"])
                res["projection"]["unsettled"] = {k: max(0, int(whole[k]) - int(res["projection"][k])) for k in
                                                  ("kept", "projected", "rows_one_qty", "menus_with_outcomes")}
        results.append(res)
    after_paths = paths()
    if after_paths != src or stamps(after_paths) != before:
        return {"error": "deferred", "message": "the tables changed while they were counted; count again"}
    return {"ok": True, "results": results, "window": p34.norm_window(job.get("window")),
            "tables": {name: ([src[name].name, before[name][3], before[name][2]] if src[name] is not None else None)
                       for name in names}}


def main() -> None:
    from .p34_child import oom_first
    oom_first()
    try:
        out = build(json.loads(sys.stdin.read()))
    except Exception as e:
        table = _table_type_error(e)
        out = {"error": "deferred" if isinstance(e, SnapshotChanged) else
                       "value" if isinstance(e, ValueError) or table else "other",
               "kind": type(e).__name__,
               "message": (f"the tables cannot make a request ({type(e).__name__}): {e}" if table else str(e))[:500]}
    print(json.dumps(out, default=str), flush=True)


if __name__ == "__main__":
    main()
