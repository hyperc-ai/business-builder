"""The Analyst view's engine: every tool that scans a table's rows, in a short-lived process of its own."""
from __future__ import annotations

import datetime as _dt
import decimal
import hashlib
import io
import json
import math
import os
import pathlib
import re
import shutil
import signal
import stat
import sys
import time
import warnings
from typing import Any
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from . import p34

CLASSES = ("observed", "calculated", "speculated", "ours", "unstated", "none")
UNST, NONE = 4, 5
_RANK = np.array((1, 2, 3, 0, 4, 5), dtype="int8")
TABLES = p34.TABLES
SCOPES = ("history", "task", "labelled", "sent", "all")
OPS = ("eq", "ne", "lt", "le", "gt", "ge", "contains", "ncontains", "in", "nin", "null", "notnull")
NEGATIVE = ("ne", "nin", "ncontains")
ID_COLS = ("key", "menu")
DICT_COLS = ("label_source", "label_method", "sale_source", "sale_method", "receipt_kind", "menu")
TEXT_FORCED = ("key", *p34.LABEL_COLS, *p34.SALE_COLS)
CONTRACT_ORDER = ("key", "menu", "T", "qty", "unit_cost", "unit_price", "T_lead", "historically_available",
                  "historically_chosen", "profit", "label_source", "label_method")
LIMITS = {"rows_max": 1000, "points_max": 20000, "sample_max": 200_000, "groups_max": 2000, "out_bytes": 4_000_000,
          "seconds": 170, "mem_mb": 512}
CELL_CHARS = 300
TOP_CHARS = 80
DISTINCT_MAX = 1_000_000
TOP_KEPT = 100_000
TOP_SAMPLE = 200_000
DESCRIBE_SAMPLE = 1_000_000
MEDIAN_ROWS = 2_000_000
SORT_MAX = 100_000
EXPORT_SORT_MAX = 200_000
EXPORT_ROWS_MAX = 5_000_000
GROUPS_HARD = 100_000
COLUMNS_MAX = 60
CONVERT_MAX = 64 << 20
CSV_BLOCK = 1 << 20
CACHE_GROUP_ROWS = 262_144
COPY_GROUP_BYTES = 64 << 20
COPY_VERSION = 3
BATCH = 65536
READ_BUFFER = 1 << 20
EXPORT_BUFFER = 64 << 10
HASH_SLICE = 262_144
LANES_MAX = 30
SERIES_LANES = 6
T_BUCKETS = 600
DRIFT_MAX = 2000
KEYS_GROUP_MAX = 20_000
CANDIDATE_COLS = 16
ITEM_PER_T = 1.5
CATEGORY_PER_T = 5.0
DISK_EVERY = 16
SLACK = 64 << 20
NOISE = 1e-12
FLAT = 1e-9
ZERO_SHARE, ZERO_MIN = 0.2, 20
ZERO_MENU_SHARE, ZERO_MENU_MIN = 0.5, 10
FINITE_CONTRACT = ("qty", "unit_cost", "unit_price", "T_lead")
SKEW_REFS = ("learned", "sent", "recent", "all")
SKEW_RATIO = "unit_price / unit_cost"
SKEW_PAIR = ("unit_price", "unit_cost")
SKEW_CONTRACT = ("unit_cost", "unit_price", "T_lead")
GOLD = np.uint64(0x9E3779B97F4A7C15)
GOLD2 = np.uint64(0xC2B2AE3D27D4EB4F)
NULLH = np.uint64(0xFFFFFFFFFFFFFFFF)
_ID_NAME = re.compile(r"(?i)(^id$|^id_|_id$|_id_|code|sku|asin|upc|family|cluster|group|title|name|category)")
_TITLE = re.compile(r"(?i)(title|name|sku|asin|upc|label)")
_IDENTITY = re.compile(r"(?i)((^|_)(title|name|sku|asin|upc|ean|gtin|isbn|mpn|id)$|^(title|name)(_|$)|"
                       r"(offer|item|product|listing)_?id)")
_URLISH = re.compile(r"(?i)(^|_)(url|uri|link|href|links|urls)($|_)")
_is_view = getattr(pa.types, "is_string_view", lambda t: False)


class BadParam(Exception):
    pass


class Missing(Exception):
    pass


class TooBig(Exception):
    pass


class TookTooLong(Exception):
    pass


UNREADABLE = "The table could not be read — it may be being rewritten; try again in a minute"



def _sig(v: Any, d: int) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if f.is_integer():
        return f
    return float(f"{f:.{d}g}")


def _g6(v: Any) -> float | None:
    """Derived ratios, std, r, smd, psi."""
    return _sig(v, 6)


def _g10(v: Any) -> float | None:
    """Sums, means, quantiles of a column."""
    return _sig(v, 10)


def _share(a: float, b: float) -> float | None:
    return _g6(a / b) if b else None


def _tol(x: float) -> float:
    return min(abs(float(x)) * NOISE, 0.25)


def _tols(a: np.ndarray) -> np.ndarray:
    return np.minimum(np.abs(a) * NOISE, 0.25)


def _flat(spread: float, mean: float) -> bool:
    return not spread > FLAT * max(1.0, abs(mean))


def _snap(v: Any) -> float:
    f = float(v)
    r = _sig(f, 10)
    return r if r is not None and abs(f - r) <= _tol(r) else f


def _end(v: Any, up: bool) -> float:
    f = float(v)
    s = _snap(f)
    if s != f or not math.isfinite(f):
        return s
    r = _sig(f, 10)
    if r is None or ((r >= f) if up else (r <= f)):
        return f if r is None else r
    unit = 10.0 ** (math.floor(math.log10(abs(f))) - 9)
    return float(f"{r + unit if up else r - unit:.10g}")


def _clusters(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if len(u) < 2:
        return u, u
    starts = np.flatnonzero(np.r_[True, np.diff(u) > _tols(u[:-1])])
    return u[starts], u[np.r_[starts[1:] - 1, len(u) - 1]]


def _cut_points(q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    e_raw, cnt = np.unique(q, return_counts=True)
    if len(e_raw) < 2:
        return np.array([_snap(v) for v in e_raw], dtype="float64"), cnt > 1
    e = np.array([_end(e_raw[0], False), *(_g10(v) for v in e_raw[1:-1]), _end(e_raw[-1], True)], dtype="float64")
    e[1:-1] = np.clip(e[1:-1], e[0], e[-1])
    keep = np.r_[True, e[1:] > e[:-1]]
    mass = np.zeros(int(keep.sum()), dtype=bool)
    np.logical_or.at(mass, np.cumsum(keep) - 1, cnt > 1)
    return e[keep], mass


def _at(edges: np.ndarray, v: np.ndarray) -> np.ndarray:
    return np.clip(np.searchsorted(edges - _tols(edges), v, side="right") - 1, 0, max(len(edges) - 2, 0))


def _num_text(v: float) -> str:
    f = float(v)
    return str(int(f)) if f.is_integer() and abs(f) < 1e16 else repr(f)


def _clean(o: Any) -> Any:
    """Anything a tool (or the parent, from parquet statistics) builds, as plain JSON: NaN and ±Inf → None, numpy and pandas scalars → Python, Timestamps / dates → ISO, Decimal → float, bytes → text."""
    if o is None or isinstance(o, (bool, str, int)):
        return o
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.generic):
        if isinstance(o, np.bool_):
            return bool(o)
        if isinstance(o, np.integer):
            return int(o)
        if isinstance(o, np.floating):
            f = float(o)
            return f if math.isfinite(f) else None
        if isinstance(o, np.datetime64):
            return None if np.isnat(o) else pd.Timestamp(o).isoformat()
        return _clean(o.item())
    if isinstance(o, np.ndarray):
        return [_clean(v) for v in o.tolist()]
    if o is pd.NaT or o is pd.NA:
        return None
    if isinstance(o, (_dt.datetime, _dt.date, _dt.time)):
        try:
            return o.isoformat()
        except ValueError:
            return None
    if isinstance(o, _dt.timedelta):
        return _clean(o.total_seconds())
    if isinstance(o, decimal.Decimal):
        try:
            f = float(o)
        except (ValueError, OverflowError):
            return None
        return f if math.isfinite(f) else None
    if isinstance(o, (bytes, bytearray, memoryview)):
        return bytes(o).decode("utf-8", "replace")
    if isinstance(o, (set, frozenset)):
        return [_clean(v) for v in sorted(o, key=str)]
    if isinstance(o, pa.Scalar):
        return _clean(o.as_py())
    try:
        if pd.isna(o):
            return None
    except (TypeError, ValueError):
        pass
    return str(o)



def _base(t: pa.DataType) -> pa.DataType:
    return t.value_type if pa.types.is_dictionary(t) else t


def _is_str(t: pa.DataType) -> bool:
    t = _base(t)
    return pa.types.is_string(t) or pa.types.is_large_string(t) or _is_view(t)


def _kind_of(t: pa.DataType) -> str:
    """num | bool | time | text | other — booleans count as numbers (0/1) everywhere a number is wanted."""
    t = _base(t)
    if pa.types.is_boolean(t):
        return "bool"
    if pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t):
        return "num"
    if pa.types.is_timestamp(t) or pa.types.is_date(t):
        return "time"
    if _is_str(t):
        return "text"
    return "other"


def _one(a: Any) -> pa.Array:
    """A column as one Array (a ChunkedArray combined; dictionary chunks decoded first: they may not share one)."""
    if isinstance(a, pa.ChunkedArray):
        if a.num_chunks == 1:
            return a.chunk(0)
        if pa.types.is_dictionary(a.type):
            return pa.concat_arrays([c.dictionary_decode() for c in a.chunks]) if a.num_chunks else \
                pa.array([], type=a.type.value_type)
        return a.combine_chunks() if a.num_chunks else pa.array([], type=a.type)
    return a


def _plain(a: Any) -> pa.Array:
    a = _one(a)
    return a.dictionary_decode() if pa.types.is_dictionary(a.type) else a


def _floats(a: Any) -> np.ndarray:
    a = _plain(a)
    t = a.type
    if pa.types.is_floating(t):
        if t != pa.float64():
            a = pc.cast(a, pa.float64())
    elif pa.types.is_integer(t) or pa.types.is_boolean(t) or pa.types.is_decimal(t):
        a = pc.cast(a, pa.float64(), safe=False)
    elif pa.types.is_timestamp(t):
        div = {"s": 1.0, "ms": 1e3, "us": 1e6, "ns": 1e9}[t.unit]
        a = pc.divide(pc.cast(pc.cast(a, pa.int64()), pa.float64()), div)
    elif pa.types.is_date32(t):
        a = pc.multiply(pc.cast(pc.cast(a, pa.int32()), pa.float64()), 86400.0)
    elif pa.types.is_date64(t):
        a = pc.divide(pc.cast(pc.cast(a, pa.int64()), pa.float64()), 1e3)
    elif _is_str(t):
        try:
            a = pc.cast(a, pa.float64())
        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
            return pd.to_numeric(a.to_pandas(), errors="coerce").to_numpy(dtype="float64")
    else:
        return np.full(len(a), np.nan)
    return a.to_numpy(zero_copy_only=False)


def _as_text(a: Any) -> pa.Array:
    a = _one(a)
    if pa.types.is_dictionary(a.type):
        d = _as_text(a.dictionary)
        return pc.take(d, a.indices)
    t = a.type
    if pa.types.is_string(t):
        return a
    if pa.types.is_large_string(t) or _is_view(t):
        return pc.cast(a, pa.string())
    if pa.types.is_floating(t):
        v = a.to_numpy(zero_copy_only=False).astype("float64")
        fin = np.isfinite(v)
        whole = fin & (np.floor(v) == v) & (np.abs(v) < 9.2e18)
        if bool(whole[fin].all()):
            ints = pa.array(np.where(whole, v, 0).astype("int64"), mask=~whole)
            return pc.cast(ints, pa.string())
        out = np.empty(len(v), dtype=object)
        out[~fin] = None
        out[whole] = v[whole].astype("int64").astype(str)
        rest = fin & ~whole
        out[rest] = [str(float(x)) for x in v[rest]]
        return pa.array(out, type=pa.string())
    if pa.types.is_null(t):
        return pa.nulls(len(a), type=pa.string())
    try:
        return pc.cast(a, pa.string())
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        return pa.array([None if v is None else str(v) for v in a.to_pylist()], type=pa.string())


def _str(a: pa.Array) -> pa.Array:
    """A plain text array as `string` (the kernels' and the value sets' type): large_string / string_view cast."""
    return a if pa.types.is_string(a.type) else pc.cast(a, pa.string())


def _encode(a: Any) -> pa.DictionaryArray:
    a = _one(a)
    return a if pa.types.is_dictionary(a.type) else pc.dictionary_encode(a)


def _indices(d: pa.DictionaryArray) -> np.ndarray:
    return pc.fill_null(d.indices, -1).to_numpy(zero_copy_only=False).astype("int64")


def _hash(a: Any) -> np.ndarray:
    a = _one(a)
    if len(a) > HASH_SLICE and not pa.types.is_dictionary(a.type):
        return np.concatenate([_hash(a.slice(i, HASH_SLICE)) for i in range(0, len(a), HASH_SLICE)])
    d = _encode(a)
    vals = _as_text(d.dictionary).to_numpy(zero_copy_only=False)
    hv = pd.util.hash_array(np.asarray(vals, dtype=object), categorize=False) if len(vals) else \
        np.zeros(0, dtype="uint64")
    hv = np.where(pd.isna(vals), NULLH, hv) if len(vals) else hv
    return np.append(hv.astype("uint64"), NULLH)[_indices(d)]


def _hash_texts(texts: pa.Array) -> np.ndarray:
    """pandas' fixed-key hash of text values (a dictionary's: no blanks), HASH_SLICE at a time — never all their Python strings at once (a read_dictionary column's dictionary may be the whole group)."""
    out = [pd.util.hash_array(np.asarray(texts.slice(i, HASH_SLICE).to_numpy(zero_copy_only=False), dtype=object),
                              categorize=False) for i in range(0, len(texts), HASH_SLICE)]
    return np.concatenate(out) if out else np.zeros(0, dtype="uint64")


def _isnull(a: Any) -> np.ndarray:
    a = _one(a)
    if pa.types.is_floating(_base(a.type)):
        return pc.is_null(_plain(a), nan_is_null=True).to_numpy(zero_copy_only=False)
    return pc.is_null(a).to_numpy(zero_copy_only=False)


TRUE = {"1", "1.0", "true", "yes", "y", "t"}


def _truthy(a: Any) -> np.ndarray:
    """history_menus._truthy per row: a number ≠ 0, a word of TRUE; blank is false."""
    a = _one(a)
    k = _kind_of(a.type)
    if k in ("num", "bool"):
        v = _floats(a)
        return np.nan_to_num(v, nan=0.0) != 0
    d = _encode(a)
    words = d.dictionary.to_pylist()
    lut = np.array([str(w).strip().lower() in TRUE for w in words] + [False], dtype=bool)
    return lut[_indices(d)]


def _avail(a: Any) -> np.ndarray:
    """history_menus._available per row: blank is available (the contract marks a generated row with 0)."""
    a = _one(a)
    k = _kind_of(a.type)
    if k in ("num", "bool"):
        v = _floats(a)
        return np.isnan(v) | (v != 0)
    d = _encode(a)
    words = d.dictionary.to_pylist()
    lut = np.array([(w is None or not str(w).strip() or str(w).strip().lower() in TRUE) for w in words] + [True],
                   dtype=bool)
    return lut[_indices(d)]


def _label_codes(a: Any) -> np.ndarray:
    d = _encode(a)
    lut = np.full(len(d.dictionary) + 1, UNST, dtype="int8")
    for i, w in enumerate(d.dictionary.to_pylist()):
        s = str(w).strip().lower() if w is not None else ""
        if s in p34.LABEL_CLASSES:
            lut[i] = p34.LABEL_CLASSES.index(s)
    return lut[_indices(d)]


class Codes:
    """Global integer codes for a low-cardinality column's text values (menus, lanes, groups): each row group's dictionary is mapped once, never its rows."""

    def __init__(self, cap: int = 2_000_000, why: str = ""):
        self.ids: dict = {}
        self.labels: list = []
        self.cap, self.why = cap, why

    def id(self, v: Any) -> int:
        i = self.ids.get(v)
        if i is None:
            if len(self.labels) >= self.cap:
                raise BadParam(self.why or f"More than {self.cap:,} different values")
            i = self.ids[v] = len(self.labels)
            self.labels.append(v)
        return i

    def encode(self, a: Any) -> np.ndarray:
        d = _encode(a)
        if len(d.dictionary) > self.cap:
            raise BadParam(self.why or f"More than {self.cap:,} different values")
        texts = _as_text(d.dictionary).to_pylist()
        lut = np.fromiter((self.id(t) for t in texts), dtype="int64", count=len(texts))
        return np.append(lut, self.id(None))[_indices(d)]


def _grow(a: np.ndarray, n: int, fill: float = 0) -> np.ndarray:
    if len(a) >= n:
        return a
    return np.concatenate([a, np.full(n - len(a), fill, dtype=a.dtype)])



def _cache_dir(scratch: Any) -> pathlib.Path | None:
    if not scratch:
        return None
    d = pathlib.Path(scratch)
    try:
        if not stat.S_ISDIR(os.lstat(d).st_mode):
            return None
        for part in ("analyst", "cache"):
            d = d / part
            try:
                os.mkdir(d, 0o700)
            except FileExistsError:
                pass
            if not stat.S_ISDIR(os.lstat(d).st_mode):
                return None
    except OSError:
        return None
    return d


def _frame_table(df: pd.DataFrame) -> pa.Table:
    """A pandas frame (from json) as Arrow: a column of mixed values becomes text (nested values as JSON)."""
    for c in df.columns:
        s = df[c]
        if s.dtype == object:
            try:
                pa.array(s, from_pandas=True)
            except (pa.ArrowInvalid, pa.ArrowTypeError, pa.ArrowNotImplementedError, TypeError, ValueError):
                df[c] = [None if v is None or (isinstance(v, float) and math.isnan(v))
                         else json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v) for v in s]
    df.columns = [str(c) for c in df.columns]
    return pa.Table.from_pandas(df, preserve_index=False)


class _Groups:

    def __init__(self, w: Any, schema: pa.Schema):
        self.w, self.schema = w, schema
        self.buf: list = []
        self.n = self.nb = 0

    def add(self, b: pa.RecordBatch) -> None:
        self.buf.append(b)
        self.n += b.num_rows
        self.nb += b.nbytes
        if self.n < CACHE_GROUP_ROWS and self.nb < COPY_GROUP_BYTES:
            return
        t = pa.Table.from_batches(self.buf, self.schema)
        while t.num_rows >= CACHE_GROUP_ROWS:
            self.w.write_table(t.slice(0, CACHE_GROUP_ROWS), row_group_size=CACHE_GROUP_ROWS)
            t = t.slice(CACHE_GROUP_ROWS)
        self.buf, self.n, self.nb = t.to_batches(), t.num_rows, t.nbytes
        if self.nb >= COPY_GROUP_BYTES:
            self.flush()

    def flush(self) -> None:
        if self.n:
            self.w.write_table(pa.Table.from_batches(self.buf, self.schema), row_group_size=CACHE_GROUP_ROWS)
        self.buf, self.n, self.nb = [], 0, 0


class _MixedIds(Exception):
    """A csv id column that read as numbers (and was given rule 8) turned out to hold a word: copy again as written."""


_NUM_TEXT = r"^\s*[-+]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?\s*$"


def _csv_ids(b: pa.RecordBatch, norm: dict, changed: dict) -> pa.RecordBatch:
    cols = None
    for c in norm:
        if not norm[c]:
            continue
        i = b.schema.get_field_index(c)
        a = b.column(i)
        if not _is_str(a.type):
            continue
        if not pc.all(pc.fill_null(pc.match_substring_regex(a, _NUM_TEXT), True), min_count=0).as_py():
            norm[c] = False
            if changed[c]:
                raise _MixedIds(c)
            continue
        new = pc.replace_substring_regex(pc.replace_substring_regex(a, r"^(-?[0-9]+)\.0*$", r"\1"), r"^-0$", "0")
        if not changed[c] and not pc.all(pc.fill_null(pc.equal(new, a), True), min_count=0).as_py():
            changed[c] = True
        cols = cols or list(b.columns)
        cols[i] = new
    return b if cols is None else pa.record_batch(cols, schema=b.schema)


def _csv_copy(path: pathlib.Path, fh: Any) -> None:
    import pyarrow.csv as pcsv
    ro = pcsv.ReadOptions(block_size=CSV_BLOCK)
    first = pcsv.open_csv(path, read_options=ro, convert_options=pcsv.ConvertOptions(
        column_types={c: pa.string() for c in TEXT_FORCED}, strings_can_be_null=True))
    names = first.schema.names
    types = {}
    for f in first.schema:
        t = f.type
        if f.name in TEXT_FORCED or _is_str(t):
            types[f.name] = pa.string()
        elif pa.types.is_null(t) or pa.types.is_integer(t):
            types[f.name] = pa.float64()
        else:
            types[f.name] = t
    del first
    norm = {c: True for c in ID_COLS if c in names}
    fast = True
    while True:
        changed = {c: False for c in norm}
        try:
            if fast:
                try:
                    reader = pcsv.open_csv(path, read_options=ro, convert_options=pcsv.ConvertOptions(
                        column_types=types, strings_can_be_null=True))
                    with pq.ParquetWriter(fh, reader.schema) as w:
                        out = _Groups(w, reader.schema)
                        for b in reader:
                            out.add(_csv_ids(b, norm, changed))
                        out.flush()
                    return
                except pa.ArrowInvalid:
                    fast = False
                    fh.seek(0)
                    fh.truncate()
                    changed = {c: False for c in norm}
            text = pcsv.ConvertOptions(column_types={c: pa.string() for c in names}, strings_can_be_null=True)
            numeric = {c: c not in TEXT_FORCED for c in names}
            for b in pcsv.open_csv(path, read_options=ro, convert_options=text):
                for i, c in enumerate(names):
                    if numeric[c]:
                        try:
                            pc.cast(b.column(i), pa.float64())
                        except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
                            numeric[c] = False
            schema = pa.schema([(c, pa.float64() if numeric[c] else pa.string()) for c in names])
            with pq.ParquetWriter(fh, schema) as w:
                out = _Groups(w, schema)
                for b in pcsv.open_csv(path, read_options=ro, convert_options=text):
                    cols = [pc.cast(b.column(i), pa.float64()) if numeric[c] else b.column(i)
                            for i, c in enumerate(names)]
                    out.add(_csv_ids(pa.record_batch(cols, schema=schema), norm, changed))
                out.flush()
            return
        except _MixedIds:
            fh.seek(0)
            fh.truncate()


def _write_copy(path: pathlib.Path, fh: Any) -> None:
    ext = path.suffix.lower()
    if ext == ".csv":
        return _csv_copy(path, fh)
    if ext in (".jsonl", ".ndjson"):
        try:
            import pyarrow.json as pajson
            table = pajson.read_json(path)
        except pa.ArrowInvalid:
            table = _frame_table(pd.read_json(path, lines=True))
    else:
        table = _frame_table(pd.read_json(path))
    pq.write_table(table, fh, row_group_size=CACHE_GROUP_ROWS)


def _parquet_source(name: str, path: pathlib.Path, scratch: Any) -> Any:
    """What the tools read for a table: the parquet file itself, or the table's parquet copy (made once per file signature, under the scratch dir), or — without a scratch dir — a copy in memory."""
    ext = path.suffix.lower()
    if ext == ".parquet":
        return path
    st = os.stat(path)
    d = _cache_dir(scratch)
    if st.st_size > CONVERT_MAX and (ext != ".csv" or d is None):
        raise TooBig(f"The {name} table is a {st.st_size / 1e6:,.0f} MB {ext[1:]} file, too big to analyse as it is: "
                     "convert it to parquet (the robot can write data/" + name + ".parquet)")
    if d is None:
        bio = io.BytesIO()
        _write_copy(path, bio)
        return pa.BufferReader(bio.getvalue())
    h = hashlib.sha1(f"{path}|{st.st_mtime_ns}|{st.st_size}|{COPY_VERSION}".encode()).hexdigest()[:16]
    target = d / f"{name}-{h}.parquet"
    try:
        if stat.S_ISREG(os.lstat(target).st_mode):
            return target
    except FileNotFoundError:
        pass
    tmp = d / f".{name}-{h}.{os.getpid()}.{time.time_ns()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        with os.fdopen(fd, "w+b") as fh:
            _write_copy(path, fh)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    for old in d.glob(f"{name}-*.parquet"):
        if old.name != target.name:
            try:
                os.unlink(old)
            except OSError:
                pass
    return target


class Src:
    """One table opened for reading: its parquet file (or copy), schema and row groups."""

    CACHED = 8

    def __init__(self, name: str, path: pathlib.Path, scratch: Any):
        self.name, self.path = name, path
        self.format = path.suffix.lower().lstrip(".")
        source = _parquet_source(name, path, scratch)
        pf = pq.ParquetFile(source, pre_buffer=False, buffer_size=READ_BUFFER)
        schema = pf.schema_arrow
        dict_cols = [c for c in DICT_COLS if c in schema.names and _is_str(schema.field(c).type)]
        if dict_cols:
            if isinstance(source, pa.BufferReader):
                source.seek(0)
            pf = pq.ParquetFile(source, pre_buffer=False, buffer_size=READ_BUFFER, read_dictionary=dict_cols)
        self.pf, self.schema, self.source = pf, schema, source
        self.names = list(schema.names)
        md = pf.metadata
        self.ng = md.num_row_groups
        self.sizes = np.array([md.row_group(g).num_rows for g in range(self.ng)], dtype="int64")
        self.starts = np.concatenate([[0], np.cumsum(self.sizes)]).astype("int64")
        self.rows = int(md.num_rows)
        self._ci = {}
        if self.ng:
            rg = md.row_group(0)
            for i in range(md.num_columns):
                self._ci.setdefault(rg.column(i).path_in_schema, i)
        self._g: int | None = None
        self._cache: dict[str, pa.Array] = {}
        self.blank = None

    def kind(self, c: str) -> str:
        return _kind_of(self.schema.field(c).type)

    def type_text(self, c: str) -> str:
        return str(self.schema.field(c).type)

    def has(self, *cols: str) -> bool:
        return all(c in self.names for c in cols)

    def _read(self, g: int, c: str) -> pa.Array:
        a = _one(self.pf.read_row_group(g, columns=[c], use_threads=False).column(0))
        if c == "profit" and self.blank is not None:
            a = self.blank(g, a)
        return a

    def col(self, g: int, c: str) -> pa.Array:
        if self._g != g:
            self._cache.clear()
            self._g = g
        a = self._cache.get(c)
        if a is None:
            a = self._read(g, c)
            if len(self._cache) >= self.CACHED:
                self._cache.pop(next(iter(self._cache)))
            self._cache[c] = a
        return a

    def stats(self, g: int, c: str) -> Any:
        i = self._ci.get(c)
        if i is None:
            return None
        try:
            s = self.pf.metadata.row_group(g).column(i).statistics
        except (IndexError, OSError):
            return None
        return s

    def drop(self) -> None:
        self._cache.clear()
        self._g = None

    def take(self, c: str, gpos: np.ndarray) -> pa.Array:
        gpos = np.asarray(gpos, dtype="int64")
        if not len(gpos):
            return pa.array([], type=_base(self.schema.field(c).type))
        order = np.argsort(gpos, kind="stable")
        sp = gpos[order]
        gs = np.searchsorted(self.starts, sp, side="right") - 1
        cuts = np.flatnonzero(np.r_[True, gs[1:] != gs[:-1], True])
        parts = []
        for lo, hi in zip(cuts[:-1], cuts[1:]):
            g = int(gs[lo])
            a = self._cache.get(c) if self._g == g else None
            if a is None:
                a = self._read(g, c)
            parts.append(_plain(a.take(pa.array(sp[lo:hi] - self.starts[g]))))
            del a
        out = pa.concat_arrays(parts)
        inv = np.empty(len(order), dtype="int64")
        inv[order] = np.arange(len(order))
        return out.take(pa.array(inv))



def _time_value(raw: Any) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        pass
    try:
        ts = pd.Timestamp(str(raw))
    except (ValueError, TypeError):
        raise BadParam(f"{raw!r} is not a date or time") from None
    if ts is pd.NaT:
        raise BadParam(f"{raw!r} is not a date or time")
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    return ts.timestamp()


_INT_TEXT = re.compile(r"-?(0|[1-9][0-9]*)")


def _id_text(s: str) -> str:
    if _INT_TEXT.fullmatch(s):
        return s
    try:
        f = float(s)
    except ValueError:
        return s
    if not math.isfinite(f):
        return s
    return _as_text(pa.array([f], type=pa.float64())).to_pylist()[0]


_FLOAT_TEXT = re.compile(r"\s*[-+]?([0-9]+\.[0-9]*|\.[0-9]+|[0-9]+(\.[0-9]*)?[eE][-+]?[0-9]+)\s*")


class Flt:
    """One filter [column, op, value] on one table."""

    noise = False
    idnum = False

    def __init__(self, src: Src, col: str, op: str, raw: Any = None):
        if col not in src.names:
            raise BadParam(f"No column {col} in {src.name}")
        if op not in OPS:
            raise BadParam(f"Unknown filter {op!r}: use one of {', '.join(OPS)}")
        self.col, self.op, self.raw = col, op, raw
        k = src.kind(col)
        self.noise = k != "time"
        self.text = col in ID_COLS or k in ("text", "other") or op in ("contains", "ncontains")
        self.vals: Any = None
        if op in ("null", "notnull"):
            return
        if raw is None:
            raise BadParam(f"The filter on {col} needs a value")
        if op in ("contains", "ncontains"):
            self.vals = str(raw).lower()
            return
        items = [s.strip() for s in str(raw).split(",")] if op in ("in", "nin") else [str(raw).strip()]
        id_text = col in ID_COLS and k not in ("num", "bool")
        if id_text and op in ("lt", "le", "gt", "ge"):
            try:
                x0 = float(items[0])
            except ValueError:
                x0 = math.nan
            if not math.isnan(x0):
                self.text, self.idnum, self.vals = False, True, [x0]
                return
        if self.text and not (col in ID_COLS and k in ("num", "bool") and op in ("lt", "le", "gt", "ge")):
            if col in ID_COLS and k == "num":
                items = [_id_text(s) for s in items]
            elif id_text and op in ("eq", "ne", "in", "nin"):
                items = list(dict.fromkeys(items + [_id_text(s) for s in items if _FLOAT_TEXT.fullmatch(s)]))
            self.text = True
            self.vals = items
            return
        self.text = False
        out = []
        for s in items:
            if k == "time":
                out.append(_time_value(s))
                continue
            if k == "bool" and s.lower() in ("true", "false", "yes", "no"):
                out.append(1.0 if s.lower() in ("true", "yes") else 0.0)
                continue
            try:
                v = float(s)
            except ValueError:
                raise BadParam(f"{col} holds numbers: {s!r} is not a number") from None
            out.append(v)
        self.vals = out

    def mask(self, src: Src, g: int) -> np.ndarray:
        a = src.col(g, self.col)
        op = self.op
        if op in ("null", "notnull"):
            m = _isnull(a)
            return m if op == "null" else ~m
        if self.idnum:
            a = _one(a)
            d = a if pa.types.is_dictionary(a.type) else None
            v = _floats(d.dictionary if d is not None else a)
            x0 = self.vals[0]
            t = _tol(x0)
            with np.errstate(invalid="ignore"):
                m = {"lt": v < x0 - t, "le": v <= x0 + t, "gt": v > x0 + t, "ge": v >= x0 - t}[op]
            return np.append(m, False)[_indices(d)] if d is not None else m
        if self.text:
            a = _one(a)
            if _is_str(a.type) and not pa.types.is_dictionary(a.type):
                hit = pc.fill_null(self._hit(_str(a)), False).to_numpy(zero_copy_only=False).astype(bool)
                return ~hit if op in NEGATIVE else hit
            d = _encode(a)
            hit = pc.fill_null(self._hit(_as_text(d.dictionary)), False).to_numpy(zero_copy_only=False).astype(bool)
            lut = np.append(hit, False)[_indices(d)]
            return ~lut if op in NEGATIVE else lut
        v = _floats(a)
        x = self.vals
        with np.errstate(invalid="ignore"):
            if op in ("in", "nin"):
                xs = np.unique(np.asarray(x, dtype="float64"))
                if self.noise and len(xs):
                    k = np.searchsorted(xs, v)
                    m = np.zeros(len(v), dtype=bool)
                    for kk in (np.maximum(k - 1, 0), np.minimum(k, len(xs) - 1)):
                        m |= np.abs(v - xs[kk]) <= _tols(xs[kk])
                    if np.isinf(xs).any():
                        m |= np.isin(v, xs[np.isinf(xs)])
                else:
                    m = np.isin(v, xs)
            else:
                x0 = x[0]
                t = _tol(x0) if self.noise else 0.0
                m = {"eq": np.abs(v - x0) <= t, "ne": np.abs(v - x0) <= t, "lt": v < x0 - t, "le": v <= x0 + t,
                     "gt": v > x0 + t, "ge": v >= x0 - t}[op]
                if op in ("eq", "ne") and math.isinf(x0):
                    m |= v == x0
        return ~m if op in NEGATIVE else m

    def _hit(self, t: pa.Array) -> pa.Array:
        """The positive op on text values `t` (string): true, false, or null for a blank."""
        op = self.op
        if op in ("contains", "ncontains"):
            return pc.match_substring(t, self.vals, ignore_case=True)
        if op in ("in", "nin") or len(self.vals) > 1:
            return pc.is_in(t, value_set=pa.array(self.vals, type=pa.string()))
        fn = {"eq": pc.equal, "ne": pc.equal, "lt": pc.less, "le": pc.less_equal, "gt": pc.greater,
              "ge": pc.greater_equal}[op]
        return fn(t, pa.scalar(self.vals[0], type=pa.string()))

    def skip(self, src: Src, g: int) -> bool:
        """A row group this filter excludes by its statistics alone (unknown: read it)."""
        s = src.stats(g, self.col)
        try:
            if s is None:
                return False
            n = src.sizes[g]
            if self.op == "notnull" and s.null_count == n:
                return True
            if self.op == "null" and s.null_count == 0 and src.kind(self.col) != "num":
                return True
            if not s.has_min_max or self.op not in ("eq", "in", "lt", "le", "gt", "ge"):
                return False
            lo, hi = s.min, s.max
            if self.text:
                if not _is_str(src.schema.field(self.col).type) or self.op not in ("eq", "in"):
                    return False
                lo, hi = (v.decode() if isinstance(v, bytes) else str(v) for v in (lo, hi))
                return all(x < lo or x > hi for x in self.vals)
            if src.kind(self.col) not in ("num", "bool") or isinstance(lo, (str, bytes)):
                return False
            lo, hi = float(lo), float(hi)
            if math.isnan(lo) or math.isnan(hi):
                return False
            x = self.vals
            tol = _tol if self.noise else (lambda v: 0.0)
            if self.op in ("eq", "in"):
                return all(v + tol(v) < lo or v - tol(v) > hi for v in x)
            x0, t = x[0], tol(x[0])
            return {"lt": lo >= x0 - t, "le": lo > x0 + t, "gt": hi <= x0 + t, "ge": hi < x0 - t}[self.op]
        except (TypeError, ValueError, ArithmeticError, AttributeError):
            return False

    def words(self) -> str:
        return f"{self.col}:{self.op}" + ("" if self.op in ("null", "notnull") else f":{self.raw}")


class FltIn(Flt):
    """Internal: a column's text (rule 8) in a set of values (an item group's keys)."""

    def __init__(self, src: Src, col: str, values: list):
        if col not in src.names:
            raise BadParam(f"No column {col} in {src.name}")
        self.col, self.op, self.raw, self.text = col, "in", ",".join(values[:3]), True
        self.vals = list(values)
        self._set = pa.array(self.vals, type=pa.string())

    def mask(self, src: Src, g: int) -> np.ndarray:
        a = _one(src.col(g, self.col))
        if _is_str(a.type) and not pa.types.is_dictionary(a.type):
            return pc.fill_null(pc.is_in(_str(a), value_set=self._set), False).to_numpy(
                zero_copy_only=False).astype(bool)
        d = _encode(a)
        hit = pc.fill_null(pc.is_in(_as_text(d.dictionary), value_set=self._set), False)
        return np.append(hit.to_numpy(zero_copy_only=False).astype(bool), False)[_indices(d)]

    def skip(self, src: Src, g: int) -> bool:
        return False


class FltBlank(Flt):
    """A filter on a column the task file lacks (current_menu read as the menus task rows: Ctx.main)."""

    def __init__(self, col: str, op: str, raw: Any = None):
        if op not in OPS:
            raise BadParam(f"Unknown filter {op!r}: use one of {', '.join(OPS)}")
        self.col, self.op, self.raw, self.text, self.vals = col, op, raw, False, None
        self.keep = op == "null" or op in NEGATIVE

    def mask(self, src: Src, g: int) -> np.ndarray:
        return np.full(int(src.sizes[g]), self.keep, dtype=bool)

    def skip(self, src: Src, g: int) -> bool:
        return not self.keep


def _parse_f(f: Any) -> list:
    if not f:
        return []
    if isinstance(f, (str, tuple)) or (isinstance(f, list) and f and isinstance(f[0], str)
                                         and len(f) in (2, 3) and f[1] in OPS and ":" not in f[0]):
        f = [f]
    out = []
    for x in f:
        if isinstance(x, str):
            parts = x.split(":", 2)
            if len(parts) < 2:
                raise BadParam(f"A filter is column:op:value — {x!r} is not one")
            out.append([parts[0], parts[1], parts[2] if len(parts) > 2 else None])
        elif isinstance(x, (list, tuple)) and len(x) in (2, 3):
            out.append([str(x[0]), str(x[1]), x[2] if len(x) > 2 else None])
        else:
            raise BadParam(f"A filter is column:op:value — {x!r} is not one")
    return out


class Scope:
    """The rows a tool looks at in one table: per row group, a boolean mask (None: every row) and how many rows it keeps; with `cls`, each kept row's outcome class (int8, CLASSES)."""

    def __init__(self, src: Src, rows: str):
        self.src, self.rows = src, rows
        self.parts: list[tuple[int, np.ndarray | None, int, np.ndarray | None]] = []
        self.n = 0
        self._cum: np.ndarray | None = None
        self.deals_cache: Any = None

    def add(self, g: int, m: np.ndarray | None, n: int, cls: np.ndarray | None) -> None:
        self.parts.append((g, m, n, cls))
        self.n += n
        self._cum = None

    @property
    def cum(self) -> np.ndarray:
        if self._cum is None:
            self._cum = np.concatenate([[0], np.cumsum([p[2] for p in self.parts])]).astype("int64")
        return self._cum

    def arr(self, i: int, c: str) -> pa.Array:
        g, m, _, _ = self.parts[i]
        a = self.src.col(g, c)
        return a if m is None else a.filter(pa.array(m))

    def floats(self, c: str) -> np.ndarray:
        out = []
        for g, m, _, _ in self.parts:
            v = _floats(self.src.col(g, c))
            out.append(v if m is None else v[m])
        return np.concatenate(out) if out else np.zeros(0)

    def apply(self, c: str, fn) -> np.ndarray:
        out = []
        for g, m, _, _ in self.parts:
            v = fn(self.src.col(g, c))
            out.append(v if m is None else v[m])
        return np.concatenate(out) if out else np.zeros(0)

    def cls(self) -> np.ndarray:
        if not self.parts or self.parts[0][3] is None:
            return np.full(self.n, NONE, dtype="int8")
        return np.concatenate([p[3] for p in self.parts])

    def local(self, i: int) -> np.ndarray:
        g, m, n, _ = self.parts[i]
        return np.arange(self.src.sizes[g], dtype="int64") if m is None else np.flatnonzero(m)

    def gpos(self, sidx: np.ndarray) -> np.ndarray:
        """Global row positions of sorted scope indices."""
        sidx = np.asarray(sidx, dtype="int64")
        out = np.empty(len(sidx), dtype="int64")
        if not len(sidx):
            return out
        pi = np.searchsorted(self.cum, sidx, side="right") - 1
        cuts = np.flatnonzero(np.r_[True, pi[1:] != pi[:-1], True])
        for lo, hi in zip(cuts[:-1], cuts[1:]):
            i = int(pi[lo])
            g = self.parts[i][0]
            out[lo:hi] = self.src.starts[g] + self.local(i)[sidx[lo:hi] - self.cum[i]]
        return out

    def split(self, sidx: np.ndarray) -> list[np.ndarray]:
        """Sorted scope indices as per-part indices into each part's kept rows."""
        sidx = np.asarray(sidx, dtype="int64")
        cuts = np.searchsorted(sidx, self.cum)
        return [sidx[cuts[i]:cuts[i + 1]] - self.cum[i] for i in range(len(self.parts))]


class Ctx:
    """One job: its tables (opened on first use), params, limits, seed, the fit window and outcome policy, and the bookkeeping every answer carries (rows_scanned, sampled, sample_rows)."""

    def __init__(self, job: dict):
        self.job = job
        self.tool = str(job.get("tool") or "")
        self.p = dict(job.get("params") or {})
        lim = dict(LIMITS)
        lim.update({k: v for k, v in (job.get("limits") or {}).items() if isinstance(v, (int, float))})
        env_mb = os.environ.get("HCB_RAM_MB")
        if not (job.get("limits") or {}).get("mem_mb") and env_mb and env_mb.isdigit():
            lim["mem_mb"] = int(env_mb)
        self.lim = lim
        self.seed = int(self.p.get("seed") if self.p.get("seed") is not None else job.get("seed") or 1)
        self.paths = {k: v for k, v in (job.get("tables") or {}).items() if k in TABLES}
        self.scratch = job.get("scratch")
        self.window = p34.norm_window(job.get("window"))
        self.policy = p34.norm_policy(job.get("policy"))
        self.blank_ids = frozenset(p34._blank_ids(job.get("blank")))
        self._risk = None
        if job.get("risk"):
            from . import risk_cut
            self._risk = risk_cut.norm(job["risk"]) or None
        self._cut: Any = None
        self.settle_h = p34._pos_int(job.get("settle_horizon"))
        self.unsettled_learned = job.get("unsettled_learned") is True
        self.deadline = time.monotonic() + max(5.0, float(lim.get("seconds") or 170) - 1.0)
        self.scanned = 0
        self.sampled = False
        self.sample_rows: int | None = None
        self._src: dict[str, Src | None] = {}
        self.read: dict[str, list | None] = {}
        self.mcodes = Codes(why="This table has over 2,000,000 different menu ids — too many to analyse by menu")
        self._rank: dict | None = None
        self.filters_raw = _parse_f(self.p.get("f"))
        self.task_file: Src | None = None
        self.task_source: str | None = None
        self.cols_skipped: list[str] = []

    def tick(self) -> None:
        if time.monotonic() > self.deadline:
            raise TookTooLong("took too long")

    def int_p(self, name: str, default: int, lo: int, hi: int) -> int:
        v = self.p.get(name)
        if v is None or v == "":
            return default
        try:
            v = int(float(v))
        except (TypeError, ValueError):
            raise BadParam(f"{name} must be a whole number") from None
        return max(lo, min(hi, v))

    def float_p(self, name: str) -> float | None:
        v = self.p.get(name)
        if v is None or v == "":
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise BadParam(f"{name} must be a number") from None
        if not math.isfinite(f):
            raise BadParam(f"{name} must be a number")
        return f

    def bool_p(self, name: str, default: bool = False) -> bool:
        v = self.p.get(name)
        if v is None or v == "":
            return default
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "yes", "on", "y")

    def choice_p(self, name: str, choices: tuple, default: str) -> str:
        v = self.p.get(name)
        if v is None or v == "":
            return default
        v = str(v).strip().lower()
        if v not in choices:
            raise BadParam(f"{name} must be one of {', '.join(choices)}")
        return v

    def cols_p(self, name: str) -> list[str]:
        v = self.p.get(name)
        if v is None or v == "":
            return []
        if isinstance(v, str):
            v = [s for s in (x.strip() for x in v.split(",")) if s]
        return [str(x) for x in v]

    def lohi(self, a: str = "lo", b: str = "hi") -> tuple[float | None, float | None]:
        lo, hi = self.float_p(a), self.float_p(b)
        if lo is not None and hi is not None and lo > hi:
            lo, hi = hi, lo
        return lo, hi

    def src(self, name: str | None = None, *, need: bool = True) -> Src | None:
        name = name or str(self.p.get("table") or "menus")
        if name not in TABLES:
            raise BadParam(f"Unknown table {name!r}: use one of {', '.join(TABLES)}")
        if name not in self._src:
            path = self.paths.get(name)
            self.read[name] = None
            if not path:
                self._src[name] = None
            else:
                try:
                    self._src[name] = self._open(name, pathlib.Path(path))
                except FileNotFoundError:
                    self._src[name] = None
        s = self._src[name]
        if s is None and need:
            raise Missing(f"This business has no {name} table yet")
        return s

    def _open(self, name: str, p: pathlib.Path) -> Src:
        for _ in range(3):
            a = os.stat(p)
            src = Src(name, p, self.scratch)
            b = os.stat(p)
            if (a.st_ino, a.st_dev, a.st_mtime_ns, a.st_size) == (b.st_ino, b.st_dev, b.st_mtime_ns, b.st_size):
                self.read[name] = [str(p), a.st_mtime_ns, a.st_size]
                return src
            del src
        raise Missing(UNREADABLE)

    def column(self, src: Src, name: str, *, kinds: tuple | None = None, what: str = "") -> str:
        c = str(self.p.get(name) or "") if what == "" else what
        if not c:
            raise BadParam(f"Choose a column for {name}")
        if c not in src.names:
            raise BadParam(f"No column {c} in {src.name}" + (", where today's task rows are" if src is self.task_file
                                                              else ""))
        if kinds and src.kind(c) not in kinds:
            raise BadParam(f"{c} is not a {'number' if 'num' in kinds else ' or '.join(kinds)} column")
        return c

    def rows_of(self, src: Src, rows: str | None = None) -> str:
        r = rows if rows is not None else self.p.get("rows")
        r = str(r or "").strip().lower() or ("history" if src.name == "menus" else "all")
        if r not in SCOPES:
            raise BadParam(f"rows must be one of {', '.join(SCOPES)}")
        if src.name != "menus" or not src.has("T", "menu"):
            return "task" if r == "task" and src is self.task_file else "all"
        return r

    def main(self) -> Src:
        name = str(self.p.get("table") or "menus")
        asked = str(self.p.get("rows") or "").strip().lower()
        if name == "menus" and asked == "task":
            cur = self.src("current_menu", need=False)
            if cur is not None:
                self.task_file, self.task_source = cur, "current_menu"
                return cur
            src = self.src()
            self.task_source = "menus" if src.has("T", "menu") else None
            return src
        return self.src()

    def flts(self, src: Src, *, lenient: bool = False) -> list[Flt]:
        out = []
        for col, op, val in self.filters_raw:
            if lenient and col not in src.names:
                continue
            out.append(FltBlank(col, op, val) if src is self.task_file and col not in src.names else
                       Flt(src, col, op, val))
        return out

    def blank_filters(self, src: Src) -> list[str]:
        """The filter columns the task file lacks (read as blank there: FltBlank)."""
        return [c for c, _, _ in self.filters_raw if c not in src.names] if src is self.task_file else []

    def skipped_filters(self, src: Src) -> list[str]:
        return [c for c, _, _ in self.filters_raw if c not in src.names]

    def task_src(self) -> tuple[Src | None, str, str | None]:
        cur = self.src("current_menu", need=False)
        if cur is not None:
            return cur, "all", "current_menu"
        men = self.src("menus", need=False)
        if men is not None and men.has("T", "menu"):
            return men, "task", "menus"
        return None, "all", None

    def rank(self, src: Src) -> dict:
        if self._rank is not None:
            return self._rank
        codes = self.mcodes
        rows = np.zeros(0, dtype="int64")
        tmax = np.zeros(0)
        for g in range(src.ng):
            self.tick()
            task = _task_mask(src, g)
            mc = codes.encode(src.col(g, "menu"))[~task]
            t = _floats(src.col(g, "T"))[~task]
            nc = len(codes.labels)
            rows = _grow(rows, nc) + np.bincount(mc, minlength=nc)
            tmax = _grow(tmax, nc, np.nan)
            if len(mc):
                s = pd.Series(t).groupby(mc).max()
                idx = s.index.to_numpy()
                tmax[idx] = np.fmax(tmax[idx], s.to_numpy())
        src.drop()
        nc = len(codes.labels)
        rows, tmax = _grow(rows, nc), _grow(tmax, nc, np.nan)
        null_id = codes.ids.get(None)
        ids = np.array([i for i in range(nc) if i != null_id and rows[i] > 0], dtype="int64")
        numeric = src.kind("menu") in ("num", "bool")
        mvals = [(_num_or(codes.labels[i]) if numeric else codes.labels[i]) for i in ids]
        g = pd.DataFrame({"menu": mvals, "T": tmax[ids] if len(ids) else [], "i": ids})
        try:
            order = g.sort_values(["T", "menu"], ascending=[False, False], na_position="last", kind="mergesort")
        except TypeError:
            order = g.assign(_id=g["menu"].astype(str)).sort_values(["T", "_id"], ascending=[False, False],
                                                                    na_position="last", kind="mergesort")
        o = order["i"].to_numpy(dtype="int64")
        self._rank = {"order": o, "rows": rows[o], "T": tmax[o], "null": null_id}
        return self._rank

    def kept(self, src: Src, which: str) -> np.ndarray | None:
        r = self.rank(src)
        n = len(r["order"])
        if which == "recent":
            k = min(10, n)
        else:
            if not self.window:
                return None
            k = p34.window_menus(self.window, r["rows"])
        return None if k >= n and which != "recent" else r["order"][:k]

    def learned_h(self) -> int | None:
        return None if self.unsettled_learned else self.settle_h

    def learned(self, src: Src) -> dict:
        r = self.rank(src)
        n = len(r["order"])
        sent = self.kept(src, "sent")
        ins = np.ones(n, dtype=bool) if sent is None else np.isin(r["order"], sent)
        late = p34.unsettled(r["T"], self.settle_h) if self.settle_h and n else np.zeros(n, dtype=bool)
        out = ins & ~late if self.learned_h() else ins
        return {"horizon": self.settle_h, "unsettled_learned": self.unsettled_learned, "menus": int(out.sum()),
                "menus_sent": int(ins.sum()), "menus_unsettled": int((ins & late).sum())}

    def cut(self, src: Src) -> Any:
        if self._risk is None:
            return None
        if self._cut is None:
            from . import risk_cut
            c = risk_cut.Cut(self._risk, self.job.get("folder"))
            if c.active and c.refs and src.has("menu", "label_method", "T"):
                for g in range(src.ng):
                    self.tick()
                    c.ref_menus(_frame(src, g, ("menu", "label_method", "T")))
            self._cut = c if c.active else False
        return self._cut or None

    def scope(self, src: Src, rows: str | None = None, flts: list | None = None, *, with_cls: bool = False,
              ref: str | None = None) -> Scope:
        rows = self.rows_of(src, rows)
        flts = self.flts(src) if flts is None else flts
        sc = Scope(src, rows)
        menus_task = rows != "all" and src is not self.task_file
        if rows == "labelled" and "profit" not in src.names:
            return sc
        kept = None
        late_h = self.learned_h() if ref == "learned" else None
        which = ref if ref in ("sent", "recent") else ("sent" if rows == "sent" or ref == "learned" else None)
        if which:
            kept = self.kept(src, which)
            if which == "sent" and ref != "learned" and (self.policy == "observed" or self.blank_ids or self._risk) \
                    and "profit" in src.names and src.blank is None:
                src.blank = _blanker(src, self.policy, self.blank_ids, self.cut(src))
                src.drop()
        with_cls = with_cls and "profit" in src.names
        tskip = _task_skip(src)
        for g in range(src.ng):
            self.tick()
            if any(f.skip(src, g) for f in flts):
                continue
            if menus_task and tskip is not None and tskip(g, rows):
                continue
            m = None
            if menus_task:
                task = _task_mask(src, g)
                m = task if rows == "task" else ~task
                if rows == "labelled":
                    m &= ~np.isnan(_floats(src.col(g, "profit")))
                if kept is not None:
                    mc = self.mcodes.encode(src.col(g, "menu"))
                    m &= np.isin(mc, kept) | (mc == self.mcodes.id(None) if which == "sent" else False)
                if late_h:
                    m &= ~p34.unsettled(_floats(src.col(g, "T")), late_h)
            for f in flts:
                fm = f.mask(src, g)
                m = fm if m is None else (m & fm)
            n_g = int(src.sizes[g])
            cnt = n_g if m is None else int(np.count_nonzero(m))
            if not cnt:
                continue
            if m is not None and cnt == n_g:
                m = None
            cls = None
            if with_cls:
                cls = _classes(src, g)
                cls = cls if m is None else cls[m]
            sc.add(g, m, cnt, cls)
        self.scanned += sc.n
        return sc

    def refine(self, base: Scope, flts: list) -> Scope:
        """`base` narrowed by more filters — only the filter columns are read, over the base's row groups (an item's key and its candidate groups reuse one history pass)."""
        src = base.src
        sc = Scope(src, base.rows)
        for g, m, n, cls in base.parts:
            self.tick()
            if any(f.skip(src, g) for f in flts):
                continue
            mm = None
            for f in flts:
                fm = f.mask(src, g)
                mm = fm if mm is None else (mm & fm)
            new = mm if m is None else (m & mm)
            cnt = int(np.count_nonzero(new))
            if not cnt:
                continue
            sub_cls = None if cls is None else cls[mm if m is None else mm[m]]
            sc.add(g, None if cnt == src.sizes[g] else new, cnt, sub_cls)
        self.scanned += sc.n
        return sc

    def sample_idx(self, n: int, k: int) -> np.ndarray | None:
        if k >= n:
            return None
        rng = np.random.Generator(np.random.PCG64(self.seed))
        return np.sort(rng.choice(n, size=k, replace=False)).astype("int64")

    def mark_sampled(self, k: int) -> None:
        self.sampled = True
        self.sample_rows = max(self.sample_rows or 0, int(k))

    def deals(self, sc: Scope) -> dict | None:
        if sc.deals_cache is not None:
            return sc.deals_cache
        src = sc.src
        if not src.has("key", "menu"):
            return None
        has_ch = "historically_chosen" in src.names
        acc = _Deals()
        for i, (g, m, n, cls) in enumerate(sc.parts):
            self.tick()

            def sel(v, m=m):
                return v if m is None else v[m]
            mc = sel(self.mcodes.encode(src.col(g, "menu")))
            kh = sel(_hash(src.col(g, "key")))
            dh = kh ^ (mc.astype("uint64") * GOLD)
            ch = sel(_truthy(src.col(g, "historically_chosen"))) if has_ch else None
            q = sel(_floats(src.col(g, "qty"))) if "qty" in src.names else np.full(n, np.nan)
            pr = sel(_floats(src.col(g, "profit"))) if "profit" in src.names else np.full(n, np.nan)
            c = cls if cls is not None else np.where(np.isnan(pr), NONE, UNST).astype("int8")
            acc.add(dh, mc, sc.cum[i] + np.arange(n, dtype="int64"), ch, c, q, pr)
        src.drop()
        sc.deals_cache = acc.finish(has_ch)
        return sc.deals_cache


def _num_or(v: Any) -> Any:
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def _task_mask(src: Src, g: int) -> np.ndarray:
    t = _floats(src.col(g, "T"))
    mcol = src.col(g, "menu")
    if src.kind("menu") in ("num", "bool"):
        mz = _floats(mcol) == 0
    else:
        d = _encode(mcol)
        hit = pc.fill_null(pc.equal(_as_text(d.dictionary), "0"), False).to_numpy(zero_copy_only=False)
        mz = np.append(hit.astype(bool), False)[_indices(d)]
    return (t == 0) & mz


def _task_skip(src: Src):
    """(g, rows) -> True when the T statistics alone settle that a row group has no task row (task scope) or only task rows (history scopes) — None without numeric T statistics."""
    if not src.has("T", "menu") or src.kind("T") != "num":
        return None
    mnum = src.kind("menu") in ("num", "bool")

    def skip(g: int, rows: str) -> bool:
        s = src.stats(g, "T")
        try:
            if s is None or not s.has_min_max or s.null_count:
                return False
            lo, hi = float(s.min), float(s.max)
            if rows == "task":
                return lo > 0 or hi < 0
            if lo == hi == 0 and mnum:
                ms = src.stats(g, "menu")
                return bool(ms is not None and ms.has_min_max and not ms.null_count and float(ms.min) == 0
                            and float(ms.max) == 0)
        except (TypeError, ValueError, AttributeError):
            return False
        return False
    return skip


def _classes(src: Src, g: int) -> np.ndarray:
    """Each row's outcome class (CLASSES index): its label_source's class when it has a profit, else none."""
    has = ~np.isnan(_floats(src.col(g, "profit")))
    codes = _label_codes(src.col(g, "label_source")) if "label_source" in src.names else \
        np.full(len(has), UNST, dtype="int8")
    return np.where(has, codes, NONE).astype("int8")


def _frame(src: Src, g: int, cols: tuple) -> pd.DataFrame:
    """The row group's `cols` (those the table has) as a small pandas frame of plain values — what risk_cut.Cut reads (a dictionary column as its values, never a categorical)."""
    out = {}
    for c in cols:
        if c in src.names:
            s = src.col(g, c).to_pandas()
            out[c] = s.astype(object) if isinstance(s.dtype, pd.CategoricalDtype) else s
    return pd.DataFrame(out)


def _blanker(src: Src, policy: str = "observed", ids: frozenset = frozenset(), cut: Any = None):
    def blank(g: int, a: pa.Array) -> pa.Array:
        v = _floats(a)
        drop = np.zeros(len(v), dtype=bool)
        codes = None
        if policy == "observed" or cut is not None:
            codes = _label_codes(src.col(g, "label_source")) if "label_source" in src.names else \
                np.full(len(v), UNST, dtype="int8")
        if policy == "observed":
            drop = (codes == 2) | (codes == UNST)
        if ids and "label_method" in src.names:
            drop |= _method_mask(src.col(g, "label_method"), ids)
        if cut is not None:
            frame = _frame(src, g, ("key", "menu", "qty", "T", "label_method"))
            hist = ~_task_mask(src, g) if src.has("T", "menu") else np.ones(len(v), dtype=bool)
            lab = ~np.isnan(v) & ~drop & hist
            if cut.refs:
                drop |= cut.gone(frame)
                lab &= ~drop
            if cut.judges and lab.any():
                drop |= cut.blank(frame, lab, codes)
        return pa.array(np.where(drop, np.nan, v), type=pa.float64(), from_pandas=True)
    return blank


def _method_mask(a: Any, ids: frozenset) -> np.ndarray:
    """Each row's label_method is one of `ids` (spaces around it ignored) — only the dictionary is looked at."""
    d = _encode(a)
    lut = np.zeros(len(d.dictionary) + 1, dtype=bool)
    for i, w in enumerate(d.dictionary.to_pylist()):
        lut[i] = w is not None and str(w).strip() in ids
    return lut[_indices(d)]


class _Deals:
    """Per-deal outcomes folded row group by row group (a deal is almost always inside one group; the few that span groups are merged at the end): never every row's arrays at once."""

    F = ("h", "menu", "first", "rows", "chn", "has", "nc", "r", "q", "pos", "profit", "qty", "cls")

    def __init__(self):
        self.parts: list[dict] = []

    def add(self, dh, mc, sidx, ch, cls, qty, profit) -> None:
        if not len(dh):
            return
        u, first, inv = np.unique(dh, return_index=True, return_inverse=True)
        nd = len(u)
        part = {"h": u, "menu": mc[first].astype("int32"), "first": sidx[first],
                "rows": np.bincount(inv, minlength=nd).astype("int32"),
                "chn": (np.bincount(inv, weights=ch.astype("float64"), minlength=nd) if ch is not None else
                        np.zeros(nd)).astype("int32")}
        cand = np.full(nd, -1, dtype="int64")
        lab = cls < NONE
        chl_all = ch if ch is not None else np.zeros(len(dh), dtype=bool)
        if lab.any():
            li = np.flatnonzero(lab)
            chl = chl_all[li]
            r = np.where(chl, 0, _RANK[cls[li]])
            q = np.where(chl, 0.0, qty[li])
            q = np.where(np.isnan(q), np.inf, q)
            o = np.lexsort((li, q, r, (~chl).astype("int8"), inv[li]))
            di = inv[li][o]
            keep = np.r_[True, di[1:] != di[:-1]]
            cand[di[keep]] = li[o][keep]
        has = cand >= 0
        ci = np.where(has, cand, 0)
        chc = chl_all[ci]
        part.update(has=has, nc=np.where(has, (~chc).astype("int8"), 2).astype("int8"),
                    r=np.where(has & ~chc, _RANK[cls[ci]], 0).astype("int8"),
                    q=np.where(has & ~chc, np.where(np.isnan(qty[ci]), np.inf, qty[ci]), 0.0),
                    pos=np.where(has, sidx[ci], -1), profit=np.where(has, profit[ci], np.nan),
                    qty=np.where(has, qty[ci], np.nan), cls=np.where(has, cls[ci], NONE).astype("int8"))
        self.parts.append(part)

    def finish(self, has_ch: bool) -> dict:
        if not self.parts:
            z = np.zeros(0, dtype="int64")
            return {"first": z, "menu": z, "rows": z, "chosen": np.zeros(0, bool) if has_ch else None,
                    "cls": np.zeros(0, dtype="int8"), "opos": z, "oprofit": np.zeros(0), "oqty": np.zeros(0)}
        c = {}
        for k in self.F:
            c[k] = np.concatenate([p.pop(k) for p in self.parts])
        self.parts = []
        u, inv = np.unique(c["h"], return_inverse=True)
        if len(u) < len(c["h"]):
            nd = len(u)
            o = np.lexsort((c["first"], inv))
            fi = o[np.r_[True, inv[o][1:] != inv[o][:-1]]]
            rows = np.bincount(inv, weights=c["rows"], minlength=nd).astype("int64")
            chn = np.bincount(inv, weights=c["chn"], minlength=nd).astype("int32")
            out = {"first": c["first"][fi], "menu": c["menu"][fi], "rows": rows, "chn": chn}
            hi = np.flatnonzero(c["has"])
            cls = np.full(nd, NONE, dtype="int8")
            pos = np.full(nd, -1, dtype="int64")
            prof, qt = np.full(nd, np.nan), np.full(nd, np.nan)
            if len(hi):
                o = np.lexsort((c["pos"][hi], c["q"][hi], c["r"][hi], c["nc"][hi], inv[hi]))
                di = inv[hi][o]
                pick = hi[o][np.r_[True, di[1:] != di[:-1]]]
                d = inv[pick]
                cls[d], pos[d], prof[d], qt[d] = c["cls"][pick], c["pos"][pick], c["profit"][pick], c["qty"][pick]
            out.update(cls=cls, opos=pos, oprofit=prof, oqty=qt)
        else:
            out = {"first": c["first"], "menu": c["menu"], "rows": c["rows"].astype("int64"), "chn": c["chn"],
                   "cls": c["cls"], "opos": c["pos"], "oprofit": c["profit"], "oqty": c["qty"]}
        o = np.argsort(out["first"], kind="stable")
        out = {k: v[o] for k, v in out.items()}
        out["chosen"] = (out.pop("chn") > 0) if has_ch else None
        return out


def _deal_y(d: dict, y: str) -> np.ndarray:
    """A deal's outcome as profit, or profit per unit (profit / qty when qty > 0)."""
    if y == "profit_per_unit":
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(d["oqty"] > 0, d["oprofit"] / d["oqty"], np.nan)
    return d["oprofit"]



def _q(sorted_vals: np.ndarray, qs) -> list:
    if not len(sorted_vals):
        return [None] * len(qs)
    return [_g10(v) for v in np.quantile(sorted_vals, qs)]


def _raw(v: Any, integer: bool) -> Any:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    f = float(v)
    return int(f) if integer and f.is_integer() and abs(f) < 2 ** 63 else f


def _edges(vals: np.ndarray, bins: int, *, log: bool = False, clip: bool = True, lo: float | None = None,
           hi: float | None = None, integer: bool = False) -> tuple[np.ndarray | None, str]:
    if lo is not None or hi is not None:
        if log:
            lo = math.log10(lo) if lo is not None and lo > 0 else None
            hi = math.log10(hi) if hi is not None and hi > 0 else None
        a = lo if lo is not None else (float(vals.min()) if len(vals) else 0.0)
        b = hi if hi is not None else (float(vals.max()) if len(vals) else 1.0)
        how = "range"
    else:
        if not len(vals):
            return None, "empty"
        mn, mx = float(vals.min()), float(vals.max())
        a, b, how = mn, mx, "full"
        if clip and len(vals) >= 50:
            p01, p99 = (float(x) for x in np.quantile(vals, [0.01, 0.99]))
            if p99 > p01 and (mx - mn) > 1.5 * (p99 - p01):
                a, b, how = p01, p99, "clipped"
        if integer and not log and how == "full" and (mx - mn) < bins:
            return np.arange(mn - 0.5, mx + 1.5, 1.0), "integer"
    if not b > a:
        return np.array([a - 0.5, a + 0.5]), how
    return np.linspace(a, b, bins + 1), how


def _bin(vals: np.ndarray, edges: np.ndarray) -> tuple[np.ndarray, int, int]:
    nb = len(edges) - 1
    lo, hi = edges[0] - _tol(edges[0]), edges[-1] + _tol(edges[-1])
    b = np.searchsorted(edges, vals, side="right")
    b -= 1
    b[(b < 0) & (vals >= lo)] = 0
    b[(b >= nb - 1) & (vals <= hi)] = nb - 1
    below = int(np.count_nonzero(vals < lo))
    above = int(np.count_nonzero(vals > hi))
    b[(b < 0) | (b >= nb)] = -1
    return b, below, above


def _edges_out(edges: np.ndarray, log: bool) -> list:
    v = [float(10 ** e if log else e) for e in edges]
    if len(v) < 2 or not all(math.isfinite(x) for x in v):
        return [_g10(x) for x in v]
    return [_end(v[0], False), *(_g10(x) for x in v[1:-1]), _end(v[-1], True)]


def _pearson(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 3:
        return None
    x = x - x.mean()
    y = y - y.mean()
    d = math.sqrt(float((x * x).sum()) * float((y * y).sum()))
    return _g6(float((x * y).sum()) / d) if d > 0 else None


def _ranks(v: np.ndarray) -> np.ndarray:
    return pd.Series(v).rank(method="average").to_numpy(dtype="float64")


def _spearman(x: np.ndarray, y: np.ndarray) -> float | None:
    if len(x) < 3:
        return None
    return _pearson(_ranks(x), _ranks(y))


def _smd(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 2 or len(b) < 2:
        return None
    va, vb = float(a.var(ddof=1)), float(b.var(ddof=1))
    pooled = math.sqrt(((len(a) - 1) * va + (len(b) - 1) * vb) / (len(a) + len(b) - 2))
    ma, mb = float(a.mean()), float(b.mean())
    if _flat(pooled, max(abs(ma), abs(mb))):
        return None
    return _g6((ma - mb) / pooled)


class _Distinct:

    def __init__(self, dtype: str = "float64"):
        self.u: np.ndarray | None = np.zeros(0, dtype=dtype)
        self.pend: list[np.ndarray] = []
        self.n_pend = 0

    def add(self, vals: np.ndarray) -> None:
        if self.u is None or not len(vals):
            return
        self.pend.append(vals)
        self.n_pend += len(vals)
        if self.n_pend > max(DISTINCT_MAX, len(self.u)):
            self._merge()

    def _merge(self) -> None:
        if self.u is None or not self.pend:
            return
        self.u = np.unique(np.concatenate([self.u, *self.pend]))
        self.pend, self.n_pend = [], 0
        if len(self.u) > DISTINCT_MAX:
            self.u = None

    def count(self) -> tuple[int, bool]:
        """(distinct, capped)."""
        self._merge()
        return (DISTINCT_MAX, True) if self.u is None else (len(self.u), False)


class NumAcc:
    """Exact count, blanks, mean / std (Chan's merge), min, max, zeros and distinct values (stopped at 1e6) of a number column, plus the values of the sampled rows for quantiles and the histogram."""

    def __init__(self):
        self.n = self.nulls = self.zeros = self.inf = 0
        self.mean = self.m2 = 0.0
        self.min = self.max = None
        self.uniq = _Distinct()
        self.samp: list[np.ndarray] = []
        self.lab = [0, 0, 0, 0]
        self.integer = True

    def add(self, v: np.ndarray, sidx: np.ndarray | None = None, lab: np.ndarray | None = None) -> None:
        nul = np.isnan(v)
        if lab is not None:
            self.lab[0] += int(lab.sum())
            self.lab[1] += int((nul & lab).sum())
            self.lab[2] += int((~lab).sum())
            self.lab[3] += int((nul & ~lab).sum())
        self.nulls += int(nul.sum())
        x = v[~nul]
        fin = np.isfinite(x)
        if not fin.all():
            self.inf += int((~fin).sum())
            x = x[fin]
        s = v[sidx] if sidx is not None else v
        s = s[np.isfinite(s)]
        if len(s):
            self.samp.append(s)
        if not len(x):
            return
        nb = len(x)
        mb = float(x.mean())
        m2b = float(((x - mb) ** 2).sum())
        if self.n:
            d = mb - self.mean
            tot = self.n + nb
            self.mean += d * nb / tot
            self.m2 += m2b + d * d * self.n * nb / tot
            self.n = tot
        else:
            self.n, self.mean, self.m2 = nb, mb, m2b
        lo, hi = float(x.min()), float(x.max())
        self.min = lo if self.min is None else min(self.min, lo)
        self.max = hi if self.max is None else max(self.max, hi)
        self.zeros += int((x == 0).sum())
        if self.integer and not bool((np.floor(x) == x).all()):
            self.integer = False
        self.uniq.add(np.unique(x))

    def sample(self) -> np.ndarray:
        return np.sort(np.concatenate(self.samp)) if self.samp else np.zeros(0)

    def std(self) -> float | None:
        if self.n < 2:
            return None
        if self.min == self.max:
            return 0.0
        return math.sqrt(max(self.m2, 0.0) / (self.n - 1))

    def entry(self, name: str, total: int, *, bins: int, integer_col: bool, hist: bool = True) -> dict:
        s = self.sample()
        qs = _q(s, [0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99])
        distinct, capped = self.uniq.count()
        out = {"name": name, "kind": "num", "count": self.n, "nulls": self.nulls,
               "null_share": _share(self.nulls, total), "mean": _g10(self.mean) if self.n else None,
               "std": _g6(self.std()),
               "min": _raw(self.min, integer_col), **dict(zip(("p01", "p05", "p25", "p50", "p75", "p95", "p99"), qs)),
               "max": _raw(self.max, integer_col), "zeros": self.zeros, "zero_share": _share(self.zeros, self.n),
               "distinct": distinct, "distinct_capped": capped,
               "infinite": self.inf}
        if self.lab[0] or self.lab[2]:
            out["null_share_labelled"] = _share(self.lab[1], self.lab[0])
            out["null_share_none"] = _share(self.lab[3], self.lab[2])
        if hist:
            edges, how = _edges(s, bins, integer=self.integer)
            if edges is None:
                out["hist"] = None
            else:
                b, below, above = _bin(s, edges)
                out["hist"] = {"edges": _edges_out(edges, False),
                               "counts": np.bincount(b[b >= 0], minlength=len(edges) - 1).tolist(),
                               "below": below, "above": above, "how": how}
        return out


class TextAcc:

    def __init__(self):
        self.n = self.nulls = 0
        self.uniq = _Distinct("uint64")
        self.top: dict | None = {}
        self.len_sum = 0
        self.samp: list = []
        self.lab = [0, 0, 0, 0]

    def add(self, a: pa.Array, sidx: np.ndarray | None = None, lab: np.ndarray | None = None) -> None:
        a = _one(a)
        if len(a) > BATCH and not pa.types.is_dictionary(a.type):
            for i in range(0, len(a), BATCH):
                s = None
                if sidx is not None:
                    lo, hi = np.searchsorted(sidx, [i, i + BATCH])
                    s = sidx[lo:hi] - i
                self.add(a.slice(i, BATCH), s, None if lab is None else lab[i:i + BATCH])
            return
        d = _encode(a)
        idx = _indices(d)
        nul = idx < 0
        if lab is not None:
            self.lab[0] += int(lab.sum())
            self.lab[1] += int((nul & lab).sum())
            self.lab[2] += int((~lab).sum())
            self.lab[3] += int((nul & ~lab).sum())
        nn = int(nul.sum())
        self.nulls += nn
        self.n += len(idx) - nn
        texts = _as_text(d.dictionary)
        counts = np.bincount(idx[~nul], minlength=len(texts)) if len(texts) else np.zeros(0, dtype="int64")
        if len(texts):
            lens = pc.fill_null(pc.utf8_length(texts), 0).to_numpy(zero_copy_only=False)
            self.len_sum += int((lens * counts).sum())
        if self.uniq.u is not None and len(texts):
            self.uniq.add(_hash_texts(texts.filter(pa.array(counts > 0))))
        if self.top is not None:
            used = np.flatnonzero(counts)
            if len(used) > TOP_KEPT:
                self.top = None
            else:
                vals = texts.take(pa.array(used)).to_pylist()
                for v, c in zip(vals, counts[used].tolist()):
                    self.top[v] = self.top.get(v, 0) + c
                if len(self.top) > TOP_KEPT:
                    self.top = None
        if len(self.samp) < TOP_SAMPLE:
            pick = a.take(pa.array(sidx)) if sidx is not None else a
            self.samp.extend(_as_text(pick.slice(0, TOP_SAMPLE - len(self.samp))).to_pylist())

    def tops(self, k: int) -> tuple[list, bool]:
        if self.top is not None:
            items = sorted(self.top.items(), key=lambda kv: (-kv[1], str(kv[0])))[:k]
            return [{"value": _cut(v, TOP_CHARS), "n": n} for v, n in items], False
        vc = pd.Series([v for v in self.samp if v is not None], dtype=object).value_counts()
        return [{"value": _cut(v, TOP_CHARS), "n": int(n)} for v, n in vc.head(k).items()], True

    def entry(self, name: str, total: int) -> dict:
        top, sampled = self.tops(10)
        distinct, capped = self.uniq.count()
        out = {"name": name, "kind": "text", "count": self.n, "nulls": self.nulls,
               "null_share": _share(self.nulls, total), "distinct": distinct, "distinct_capped": capped,
               "top": top, "top_sampled": sampled,
               "len_mean": _g10(self.len_sum / self.n) if self.n else None}
        if self.lab[0] or self.lab[2]:
            out["null_share_labelled"] = _share(self.lab[1], self.lab[0])
            out["null_share_none"] = _share(self.lab[3], self.lab[2])
        return out


class TimeAcc:
    def __init__(self):
        self.n = self.nulls = 0
        self.min = self.max = None
        self.uniq = _Distinct()
        self.lab = [0, 0, 0, 0]

    def add(self, a: pa.Array, sidx: Any = None, lab: np.ndarray | None = None) -> None:
        a = _plain(a)
        nul = _isnull(a)
        if lab is not None:
            self.lab[0] += int(lab.sum())
            self.lab[1] += int((nul & lab).sum())
            self.lab[2] += int((~lab).sum())
            self.lab[3] += int((nul & ~lab).sum())
        self.nulls += int(nul.sum())
        self.n += len(a) - int(nul.sum())
        if len(a) - int(nul.sum()):
            mm = pc.min_max(a)
            lo, hi = mm["min"].as_py(), mm["max"].as_py()
            self.min = lo if self.min is None or (lo is not None and lo < self.min) else self.min
            self.max = hi if self.max is None or (hi is not None and hi > self.max) else self.max
            if self.uniq.u is not None:
                v = _floats(a)
                self.uniq.add(np.unique(v[~np.isnan(v)]))

    def entry(self, name: str, total: int) -> dict:
        distinct, capped = self.uniq.count()
        out = {"name": name, "kind": "time", "count": self.n, "nulls": self.nulls,
               "null_share": _share(self.nulls, total), "min": self.min, "max": self.max,
               "distinct": distinct, "distinct_capped": capped}
        if self.lab[0] or self.lab[2]:
            out["null_share_labelled"] = _share(self.lab[1], self.lab[0])
            out["null_share_none"] = _share(self.lab[3], self.lab[2])
        return out


def _cut(v: Any, n: int) -> Any:
    if isinstance(v, str) and len(v) > n:
        return v[:n - 1] + "…"
    return v


def _whole(v: np.ndarray) -> bool:
    """Every (finite) value is a whole number: a histogram then gets one bin per integer when the range is small."""
    return bool(len(v)) and bool((np.floor(v) == v).all())


def _integer_col(src: Src, c: str) -> bool:
    t = _base(src.schema.field(c).type)
    return pa.types.is_integer(t) or pa.types.is_boolean(t)


def _column_entry(ctx: Ctx, sc: Scope, c: str, *, bins: int, sample: np.ndarray | None,
                  labs: list | None) -> dict:
    """One column of a scope, described (describe's entry): read a row group at a time, then let go."""
    src = sc.src
    kind = src.kind(c)
    parts = sc.split(sample) if sample is not None else [None] * len(sc.parts)
    if kind in ("num", "bool"):
        acc = NumAcc()
        for i, (g, m, _, _) in enumerate(sc.parts):
            ctx.tick()
            v = _floats(src.col(g, c))
            acc.add(v if m is None else v[m], parts[i], labs[i] if labs else None)
        e = acc.entry(c, sc.n, bins=bins, integer_col=_integer_col(src, c))
    elif kind == "time":
        acc = TimeAcc()
        for i in range(len(sc.parts)):
            ctx.tick()
            acc.add(sc.arr(i, c), None, labs[i] if labs else None)
        e = acc.entry(c, sc.n)
    else:
        acc = TextAcc()
        ts = ctx.sample_idx(sc.n, TOP_SAMPLE)
        tparts = sc.split(ts) if ts is not None else [None] * len(sc.parts)
        for i in range(len(sc.parts)):
            ctx.tick()
            acc.add(sc.arr(i, c) if kind == "text" else _as_text(sc.arr(i, c)), tparts[i],
                    labs[i] if labs else None)
        e = acc.entry(c, sc.n)
        if kind == "other":
            e["kind"] = "other"
    e["type"] = src.type_text(c)
    return e


def _labs(sc: Scope) -> list | None:
    if not sc.parts or sc.parts[0][3] is None:
        return None
    return [p[3] < NONE for p in sc.parts]


def _describe_sample(ctx: Ctx, sc: Scope) -> np.ndarray | None:
    """The quantile sample's rows: DESCRIBE_SAMPLE of the scope (every row of a smaller one), drawn by the seed — never sized by the broker's grant."""
    s = ctx.sample_idx(sc.n, DESCRIBE_SAMPLE)
    if s is not None:
        ctx.mark_sampled(len(s))
    return s



INF_TEXT = ("-inf", "inf")


def _inf_cells(a: pa.Array, out: list) -> list:
    if not pa.types.is_floating(a.type) or not len(a):
        return out
    v = a.to_numpy(zero_copy_only=False)
    for i in np.flatnonzero(np.isinf(v)).tolist():
        out[i] = INF_TEXT[bool(v[i] > 0)]
    return out


def _cells(a: pa.Array, col: str) -> list:
    a = _plain(a)
    t = a.type
    if col in ID_COLS:
        return _inf_cells(a, _as_text(a).to_pylist())
    if _is_str(t):
        return [_cut(v, CELL_CHARS) for v in _as_text(a).to_pylist()]
    if pa.types.is_timestamp(t) or pa.types.is_date(t) or pa.types.is_time(t):
        return [None if v is None else v.isoformat() for v in a.to_pylist()]
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return [None if v is None else _cut(v.decode("utf-8", "replace"), CELL_CHARS) for v in a.to_pylist()]
    if pa.types.is_nested(t):
        return [None if v is None else _cut(json.dumps(v, default=str), CELL_CHARS) for v in a.to_pylist()]
    if pa.types.is_decimal(t):
        return [None if v is None else float(v) for v in a.to_pylist()]
    return _inf_cells(a, a.to_pylist())


def _cols_kinds(src: Src, cols: list[str]) -> list[str]:
    return [src.kind(c) for c in cols]


def _page(ctx: Ctx, src: Src, cols: list[str], gpos: np.ndarray, budget: int) -> dict:
    """{columns, kinds, rows: [[v, …], …]} of `src` at global positions `gpos` (in that order): each column read alone and taken — never the page's columns at once."""
    data = []
    for c in cols:
        ctx.tick()
        data.append(_cells(src.take(c, gpos), c))
    src.drop()
    rows = [list(r) for r in zip(*data)] if data else [[] for _ in range(len(gpos))]
    cut = False
    size = 0
    for i, r in enumerate(rows):
        size += len(json.dumps(_clean(r), default=str)) + 1
        if size > budget:
            rows = rows[:i]
            cut = True
            break
    return {"columns": cols, "kinds": _cols_kinds(src, cols), "rows": rows, "cut": cut}


def _sorted_positions(ctx: Ctx, sc: Scope, col: str, desc: bool, k: int) -> np.ndarray:
    """The first k rows of the scope sorted by `col` (blanks last, ties in file order), as global positions: one pass over the sort column alone, a running top-k of (value, position)."""
    src = sc.src
    kind = src.kind(col)
    order = "descending" if desc else "ascending"
    top: pa.Table | None = None
    nulls: list[np.ndarray] = []
    n_null = 0
    for i, (g, m, n, _) in enumerate(sc.parts):
        ctx.tick()
        a = _plain(src.col(g, col))
        if m is not None:
            a = a.filter(pa.array(m))
        pos = src.starts[g] + sc.local(i)
        if kind in ("num", "bool", "time"):
            v = _floats(a)
            nul = np.isnan(v)
            vals = pa.array(v[~nul])
        else:
            if col in ID_COLS or kind == "other":
                a = _as_text(a)
            nul = _isnull(a)
            vals = a.filter(pa.array(~nul)) if nul.any() else a
        if nul.any() and n_null < k:
            p = pos[nul][:k - n_null]
            nulls.append(p)
            n_null += len(p)
        t = pa.table({"v": vals, "p": pa.array(pos[~nul])})
        if top is not None:
            t = pa.concat_tables([top, t])
        if t.num_rows > k:
            t = t.take(pc.select_k_unstable(t, k, sort_keys=[("v", order), ("p", "ascending")]))
        top = t
    src.drop()
    head = np.zeros(0, dtype="int64")
    if top is not None and top.num_rows:
        top = top.take(pc.sort_indices(top, sort_keys=[("v", order), ("p", "ascending")]))
        head = top.column("p").to_numpy().astype("int64")
    tail = np.concatenate(nulls) if nulls else np.zeros(0, dtype="int64")
    return np.concatenate([head, tail])[:k]


def _first_positions(sc: Scope, k: int, offset: int = 0) -> np.ndarray:
    """Global positions of the scope's rows offset … offset+k, in file order."""
    if offset >= sc.n or k <= 0:
        return np.zeros(0, dtype="int64")
    return sc.gpos(np.arange(offset, min(sc.n, offset + k), dtype="int64"))


def _out_cols(ctx: Ctx, src: Src, name: str = "columns", cap: int = COLUMNS_MAX,
              contract_first: bool = False) -> tuple[list[str], bool]:
    cols = ctx.cols_p(name)
    if src is ctx.task_file and cols:
        ctx.cols_skipped = [c for c in cols if c not in src.names]
        cols = [c for c in cols if c in src.names]
        if not cols:
            raise BadParam(f"current_menu, where today's task rows are, has none of these columns: "
                           f"{', '.join(ctx.cols_skipped[:10])}")
    for c in cols:
        if c not in src.names:
            raise BadParam(f"No column {c} in {src.name}")
    if not cols:
        cols = list(src.names)
        if contract_first:
            first = [c for c in CONTRACT_ORDER if c in cols]
            cols = first + [c for c in cols if c not in first]
    capped = len(cols) > cap
    return list(dict.fromkeys(cols))[:cap], capped



def t_describe(ctx: Ctx) -> dict:
    src = ctx.main()
    bins = ctx.int_p("hist_bins", 24, 5, 200)
    sc = ctx.scope(src, with_cls=src.name == "menus")
    sample = _describe_sample(ctx, sc)
    labs = _labs(sc) if sc.rows in ("history", "sent") else None
    cols = []
    for c in src.names:
        cols.append(_column_entry(ctx, sc, c, bins=bins, sample=sample, labs=labs))
        src.drop()
    return {"table": src.name, "scope": sc.rows, "rows_total": src.rows, "rows_matched": sc.n, "columns": cols,
            "filters": [f.words() for f in ctx.flts(src)], "format": src.format}


def _class_hist(vals: np.ndarray, cls: np.ndarray, edges: np.ndarray, log: bool) -> dict:
    """counts per bin, and the same split by outcome class (each bin's split sums to its count)."""
    b, below, above = _bin(vals, edges)
    nb = len(edges) - 1
    ok = b >= 0
    counts = np.bincount(b[ok], minlength=nb)
    by = np.bincount(b[ok] * 6 + cls[ok], minlength=nb * 6).reshape(nb, 6) if len(cls) else np.zeros((nb, 6), int)
    return {"edges": _edges_out(edges, log), "counts": counts.tolist(), "below": below, "above": above,
            "by_class": {c: by[:, i].tolist() for i, c in enumerate(CLASSES)}}


def _drift(ctx: Ctx, t: np.ndarray, x: np.ndarray, lo: float | None, hi: float | None) -> dict | None:
    ok = ~np.isnan(t)
    if lo is not None:
        ok &= t >= lo
    if hi is not None:
        ok &= t <= hi
    if not ok.all():
        t, x = t[ok], x[ok]
    del ok
    if not len(t):
        return {"x": "T", "points": [], "bucketed": False}
    u = np.unique(t)
    bucketed = len(u) > DRIFT_MAX
    if bucketed:
        a, b = (lo if lo is not None else float(t.min())), (hi if hi is not None else float(t.max()))
        edges = np.linspace(a, b, DRIFT_MAX + 1) if b > a else np.array([a - 0.5, a + 0.5])
        gid = np.clip(np.searchsorted(edges, t, side="right") - 1, 0, len(edges) - 2).astype("int32")
        keys = np.unique(gid)
    else:
        gid = np.searchsorted(u, t).astype("int32")
        keys = np.arange(len(u))
    ng = int(gid.max()) + 1 if len(gid) else 0
    rows = np.bincount(gid, minlength=ng)
    xn = ~np.isnan(x)
    nulls = rows - np.bincount(gid, weights=xn, minlength=ng).astype("int64")
    qg, qx = gid[xn], x[xn]
    del gid, xn
    sums = np.bincount(qg, weights=qx, minlength=ng)
    cnt = np.bincount(qg, minlength=ng)
    if len(qx) > MEDIAN_ROWS:
        s = ctx.sample_idx(len(qx), MEDIAN_ROWS)
        qg, qx = qg[s], qx[s]
        ctx.mark_sampled(len(s))
    qs = _group_quantiles(qg, qx, ng, (0.1, 0.5, 0.9))
    pts = []
    for k in keys:
        k = int(k)
        if not rows[k]:
            continue
        p = {"t": _g10((edges[k] + edges[k + 1]) / 2) if bucketed else _raw(u[k], False), "n": int(rows[k]),
             "nulls": int(nulls[k]), "mean": _g10(sums[k] / cnt[k]) if cnt[k] else None,
             "p10": qs[0][k], "p50": qs[1][k], "p90": qs[2][k]}
        if bucketed:
            p["t0"], p["t1"] = _g10(edges[k]), _g10(edges[k + 1])
        pts.append(p)
    return {"x": "T", "points": pts, "bucketed": bucketed}


def _group_quantiles(gid: np.ndarray, x: np.ndarray, ng: int, qs: tuple) -> list[list]:
    """Per group quantiles (linear), vectorised: one lexsort by (group, value)."""
    out = [[None] * ng for _ in qs]
    if not len(x):
        return out
    o = np.lexsort((x, gid))
    gs, xs = gid[o], x[o]
    cnt = np.bincount(gs, minlength=ng)
    start = np.concatenate([[0], np.cumsum(cnt)[:-1]])
    have = np.flatnonzero(cnt)
    for j, q in enumerate(qs):
        pos = start[have] + q * (cnt[have] - 1)
        lo = np.floor(pos).astype("int64")
        hi = np.minimum(lo + 1, start[have] + cnt[have] - 1)
        frac = pos - lo
        v = xs[lo] * (1 - frac) + xs[hi] * frac
        col = out[j]
        for g, val in zip(have.tolist(), v.tolist()):
            col[g] = _g10(val)
    return out


def _bin_figures(inb: np.ndarray, lab: np.ndarray, yd: np.ndarray, chosen: np.ndarray | None) -> dict:
    """One outcome bin's figures over the deals (rows) of `inb`: how many, the labelled and chosen shares over all of them, then the outcome's statistics over the labelled ones with a finite outcome."""
    d = int(inb.sum())
    lb = inb & lab
    yv = yd[lb & np.isfinite(yd)]
    nl = int(lb.sum())
    ch = int((inb & chosen).sum()) if chosen is not None else None
    return {"deals": d, "labelled": nl, "labelled_share": _share(nl, d),
            "chosen": ch, "chosen_share": _share(ch, d) if chosen is not None else None,
            "n": int(len(yv)), "mean": _g10(yv.mean()) if len(yv) else None,
            "p50": _g10(np.median(yv)) if len(yv) else None,
            "pos_share": _share(int((yv > 0).sum()), len(yv)) if len(yv) else None}


def _corr_of(ctx: Ctx, xs: np.ndarray, ys: np.ndarray) -> dict:
    out: dict = {}
    if len(xs) > ctx.lim["sample_max"]:
        s = ctx.sample_idx(len(xs), ctx.lim["sample_max"])
        out["spearman"] = _spearman(xs[s], ys[s])
        ctx.mark_sampled(len(s))
    else:
        out["spearman"] = _spearman(xs, ys)
    out["pearson"] = _pearson(xs, ys)
    return out


def _outcome(ctx: Ctx, xd: np.ndarray, yd: np.ndarray, lab: np.ndarray, chosen: np.ndarray | None,
             bins: int = 10, *, late: np.ndarray | None = None, h: int | None = None,
             first_t: float | None = None) -> dict:
    ok = ~np.isnan(xd)
    xa = xd[ok]
    fin = np.isfinite(yd)
    out: dict = {"deals": int(ok.sum()), "n": int((ok & lab & fin).sum()), "bins": [],
                 "chosen_recorded": chosen is not None}
    early = ok & ~late if late is not None else None
    if late is not None:
        out.update(_split_totals(ok, lab, fin, chosen, late, h, first_t))
    if not len(xa):
        out.update(pearson=None, spearman=None)
        return out
    blo, bhi, b = _outcome_bins(xa, xd, bins)
    for i in range(len(blo)):
        inb = ok & (b == i)
        if not inb.any():
            continue
        e = {"lo": _raw(blo[i], False), "hi": _raw(bhi[i], False), **_bin_figures(inb, lab, yd, chosen)}
        if late is not None:
            s = _bin_figures(inb & ~late, lab, yd, chosen)
            e["settled"] = s
            e["unsettled"] = {"deals": e["deals"] - s["deals"], "labelled": e["labelled"] - s["labelled"],
                              "chosen": e["chosen"] - s["chosen"] if chosen is not None else None,
                              "n": e["n"] - s["n"]}
        out["bins"].append(e)
    pair = ok & lab & fin
    out.update(_corr_of(ctx, xd[pair], yd[pair]))
    if early is not None:
        sp = pair & early
        out["settled"].update(_corr_of(ctx, xd[sp], yd[sp]))
    return out


def _split_totals(ok: np.ndarray, lab: np.ndarray, fin: np.ndarray, chosen: np.ndarray | None, late: np.ndarray,
                  h: int | None, first_t: float | None) -> dict:
    early, okl = ok & ~late, ok & late
    return {"settled": {"deals": int(early.sum()), "labelled": int((early & lab).sum()),
                        "n": int((early & lab & fin).sum()), "spearman": None, "pearson": None},
            "unsettled": {"h": h, "deals": int(okl.sum()), "labelled": int((okl & lab).sum()),
                          "chosen": int((okl & chosen).sum()) if chosen is not None else None,
                          "n": int((okl & lab & fin).sum()), "first_T": _num_or_none(first_t)}}


def _num_or_none(v: Any) -> float | None:
    """A finite number as a float, else None (the oldest unsettled T of an empty scope)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _outcome_bins(xa: np.ndarray, xd: np.ndarray, bins: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The outcome view's bins of x: (lo, hi, each value of xd's bin — meaningless where xd is blank), in x order."""
    xf = xa[np.isfinite(xa)]
    first, _ = _clusters(np.unique(xf))
    if len(first) <= bins:
        v = np.array([_snap(x) for x in first], dtype="float64")
        return v, v, np.clip(np.searchsorted(first, xd, side="right") - 1, 0, None)
    e, mass = _cut_points(np.quantile(xf, np.linspace(0, 1, bins + 1)))
    lo, hi, iv, pt = [], [], [], []
    for i in range(len(e)):
        if mass[i]:
            pt.append((e[i], len(lo)))
            lo.append(e[i])
            hi.append(e[i])
        if i < len(e) - 1:
            iv.append(len(lo))
            lo.append(e[i])
            hi.append(e[i + 1])
    b = np.asarray(iv)[_at(e, xd)]
    if pt:
        pv, pb = np.array([p[0] for p in pt]), np.array([p[1] for p in pt])
        k = np.searchsorted(pv, xd)
        for kk in (np.maximum(k - 1, 0), np.minimum(k, len(pv) - 1)):
            with np.errstate(invalid="ignore"):
                b = np.where(np.abs(pv[kk] - xd) <= _tols(pv[kk]), pb[kk], b)
    return np.asarray(lo), np.asarray(hi), b


def _by_class(x: np.ndarray, cls: np.ndarray) -> list:
    out = []
    for i, c in enumerate(CLASSES):
        v = x[(cls == i) & ~np.isnan(x)]
        n = int(((cls == i)).sum())
        if not n:
            continue
        out.append({"cls": c, "n": n, "values": int(len(v)), "mean": _g10(v.mean()) if len(v) else None,
                    "p50": _g10(np.median(v)) if len(v) else None})
    return out


def _lvn(x: np.ndarray, lab: np.ndarray) -> dict:
    a, b = x[lab & ~np.isnan(x)], x[~lab & ~np.isnan(x)]
    return {"labelled_n": int(len(a)), "none_n": int(len(b)), "labelled_mean": _g10(a.mean()) if len(a) else None,
            "none_mean": _g10(b.mean()) if len(b) else None, "smd": _smd(a, b)}


def t_feature(ctx: Ctx, parts: tuple = ("stats", "hist", "drift", "task", "outcome", "by_class")) -> dict:
    src = ctx.main()
    x = ctx.column(src, "x")
    kind = src.kind(x)
    bins = ctx.int_p("bins", 40, 5, 200)
    log = ctx.bool_p("log")
    per = ctx.choice_p("per", ("deal", "row"), "deal")
    ycol = ctx.choice_p("y", ("profit", "profit_per_unit"), "profit")
    lo, hi = ctx.lohi()
    t_lo, t_hi = ctx.lohi("t_lo", "t_hi")
    menus = src.name == "menus" and src.has("T", "menu")
    task_side = src.name in ("menus", "current_menu")
    sc = ctx.scope(src, with_cls=menus)
    out: dict = {"table": src.name, "x": x, "kind": kind, "scope": sc.rows, "rows_total": src.rows,
                 "rows_matched": sc.n, "per": per, "y": ycol, "filters": [f.words() for f in ctx.flts(src)]}
    numeric = kind in ("num", "bool")
    if "stats" in parts:
        out["stats"] = _column_entry(ctx, sc, x, bins=bins, sample=_describe_sample(ctx, sc),
                                     labs=_labs(sc) if menus else None)
    if not numeric:
        out.update(hist=None, drift=None, outcome=None, by_class=None, labelled_vs_none=None,
                   outcome_none="not_numeric")
        if "task" in parts:
            out.update(_task_block(ctx, x, bins) if task_side else {"task": None, "task_source": None})
        return out
    xs = sc.floats(x)
    cls = sc.cls()
    if "hist" in parts:
        fin = np.isfinite(xs)
        excluded = 0
        hv = xs[fin]
        hc = cls[fin]
        if log:
            pos = hv > 0
            excluded = int((~pos).sum())
            hv, hc = np.log10(hv[pos]), hc[pos]
        edges, how = _edges(hv, bins, log=log, lo=lo, hi=hi, integer=_whole(hv) and not log)
        out["hist"] = None if edges is None else {**_class_hist(hv, hc, edges, log), "excluded": excluded,
                                                   "nulls": int(np.isnan(xs).sum()),
                                                   "infinite": int(np.isinf(xs).sum()), "log": log, "how": how,
                                                   "split": menus and "profit" in src.names}
    if "drift" in parts:
        out["drift"] = _drift(ctx, sc.floats("T"), xs, t_lo, t_hi) if menus and sc.rows != "task" else None
    if "task" in parts:
        out.update(_task_block(ctx, x, bins) if task_side else {"task": None, "task_source": None})
    src.drop()
    if not (menus and "profit" in src.names):
        out.update(outcome=None, by_class=None, labelled_vs_none=None,
                   outcome_none="not_menus" if not menus else "no_profit")
        return out
    late_rows, first_t = _late_rows(sc, ctx.settle_h, xs if x == "T" else None) \
        if ctx.settle_h and ("outcome" in parts or "by_class" in parts) else (None, None)
    d = ctx.deals(sc) if per == "deal" else None
    if d is not None:
        xd, lab, chosen = xs[d["first"]], d["cls"] < NONE, d["chosen"]
        dcls, yd = d["cls"], _deal_y(d, ycol)
        late = late_rows[d["first"]] if late_rows is not None else None
    else:
        out["per"] = "row"
        lab = cls < NONE
        pr = sc.floats("profit")
        if ycol == "profit_per_unit" and "qty" in src.names:
            q = sc.floats("qty")
            with np.errstate(invalid="ignore", divide="ignore"):
                pr = np.where(q > 0, pr / q, np.nan)
        xd, dcls, yd = xs, cls, pr
        chosen = sc.apply("historically_chosen", _truthy).astype(bool) if "historically_chosen" in src.names \
            else None
        late = late_rows
    src.drop()
    if "by_class" in parts:
        out["by_class"] = _by_class(xd, dcls)
        out["labelled_vs_none"] = _lvn(xd, lab)
        if late is not None:
            keep = ~late
            out["by_class_settled"] = _by_class(xd[keep], dcls[keep])
            out["labelled_vs_none_settled"] = _lvn(xd[keep], lab[keep])
    if "outcome" in parts:
        if not lab.any():
            out["outcome"], out["outcome_none"] = None, "no_labelled"
            if late is not None:
                out["outcome_split"] = {"per": out["per"], **_split_totals(np.ones(len(xd), dtype=bool), lab,
                                                                            np.isfinite(yd), chosen, late,
                                                                            ctx.settle_h, first_t)}
        else:
            out["outcome"] = {**_outcome(ctx, xd, yd, lab, chosen, ctx.int_p("outcome_bins", 10, 2, 50),
                                         late=late, h=ctx.settle_h, first_t=first_t),
                              "per": out["per"], "y": ycol}
    return out


def _late_rows(sc: Scope, h: int, t: np.ndarray | None = None) -> tuple[np.ndarray, float | None]:
    if t is not None:
        late = p34.unsettled(t, h)
        return late, (float(t[late].min()) if late.any() else None)
    parts: list[np.ndarray] = []
    first: float | None = None
    for g, m, _, _ in sc.parts:
        tv = _floats(sc.src.col(g, "T"))
        if m is not None:
            tv = tv[m]
        lt = p34.unsettled(tv, h)
        if lt.any():
            lo = float(tv[lt].min())
            first = lo if first is None else min(first, lo)
        parts.append(lt)
    return (np.concatenate(parts) if parts else np.zeros(0, dtype=bool)), first


def _task_block(ctx: Ctx, x: str, bins: int) -> dict:
    """The column on the task rows (current_menu when that file exists, else the menus task rows): describe's entry, or null without task rows; missing_on_task when the task table lacks the column."""
    tsrc, trows, tname = ctx.task_src()
    out = {"task_source": tname, "task": None, "missing_on_task": False}
    if tsrc is None:
        return out
    if x not in tsrc.names:
        out["missing_on_task"] = True
        return out
    sc = ctx.scope(tsrc, trows, ctx.flts(tsrc, lenient=True))
    if not sc.n:
        return out
    out["task"] = _column_entry(ctx, sc, x, bins=bins, sample=_describe_sample(ctx, sc), labs=None)
    out["task_filters_skipped"] = ctx.skipped_filters(tsrc)
    tsrc.drop()
    return out


def t_outcome(ctx: Ctx) -> dict:
    return t_feature(ctx, parts=("outcome", "by_class"))


def t_rows(ctx: Ctx) -> dict:
    src = ctx.main()
    cols, capped = _out_cols(ctx, src)
    sort = str(ctx.p.get("sort") or "")
    desc = ctx.bool_p("desc")
    offset = ctx.int_p("offset", 0, 0, 10 ** 12)
    limit = ctx.int_p("limit", 100, 1, int(ctx.lim["rows_max"]))
    sample = ctx.int_p("sample", 0, 0, int(ctx.lim["rows_max"]))
    flts = ctx.flts(src)
    rows = ctx.rows_of(src)
    if sort and sort not in src.names and src is not ctx.task_file:
        raise BadParam(f"No column {sort} in {src.name}")
    if sort and offset + limit > SORT_MAX:
        raise BadParam(f"Sorted pages go up to row {SORT_MAX:,}; export the rows instead")
    keyed = bool(sort) and sort in src.names
    whole = rows == "all" or src is ctx.task_file
    if whole and not flts and not keyed and not sample:
        matched = src.rows
        gpos = np.arange(offset, min(matched, offset + limit), dtype="int64")
        ctx.scanned += len(gpos)
    else:
        sc = ctx.scope(src, rows, flts)
        matched = sc.n
        if sample:
            s = ctx.sample_idx(sc.n, sample)
            gpos = sc.gpos(s if s is not None else np.arange(sc.n))
            ctx.mark_sampled(len(gpos))
            offset = 0
        elif keyed:
            gpos = _sorted_positions(ctx, sc, sort, desc, offset + limit)[offset:offset + limit]
        else:
            gpos = _first_positions(sc, limit, offset)
    page = _page(ctx, src, cols, gpos, int(ctx.lim["out_bytes"]) - 65536)
    return {"table": src.name, "scope": rows, **page, "matched": int(matched), "total": src.rows,
            "offset": offset, "limit": limit, "sorted_by": sort or None, "desc": desc if sort else None,
            "sample": sample or None, "columns_capped": capped, "columns_total": len(src.names),
            "filters": [f.words() for f in flts]}


def _groups_of(ctx: Ctx, sc: Scope, col: str, top: int, *, use_class: bool = False) -> tuple[np.ndarray, list]:
    if use_class:
        return sc.cls(), list(CLASSES)
    codes = Codes(cap=GROUPS_HARD, why=f"{col} has over {GROUPS_HARD:,} different values — too many groups")
    c = sc.apply(col, lambda a: codes.encode(a).astype("int32"))
    cnt = np.bincount(c, minlength=len(codes.labels)) if len(c) else np.zeros(0, dtype="int64")
    order = np.argsort(-cnt, kind="stable")
    keep = [i for i in order[:top] if cnt[i] > 0]
    lut = np.full(len(codes.labels), len(keep), dtype="int64")
    for j, i in enumerate(keep):
        lut[i] = j
    labels = [codes.labels[i] for i in keep]
    g = lut.astype("int8")[c] if len(c) else c.astype("int8")
    if len(c) and (g == len(keep)).any():
        labels.append("other")
    return g, labels


def _outcomes_in(ctx: Ctx, src: Src) -> bool:
    return (src.name == "menus" and "profit" in src.names) or src is ctx.task_file


def _labelled(sc: Scope, on: bool, prof: np.ndarray | None = None) -> dict | None:
    src = sc.src
    if not on or src.name not in ("menus", "current_menu"):
        return None
    if "profit" not in src.names:
        return {"n": 0, "of": int(sc.n)}
    p = sc.floats("profit") if prof is None else prof
    return {"n": int(np.count_nonzero(~np.isnan(p))), "of": int(sc.n)}


def _lab(lab: dict | None) -> dict:
    """An answer's `labelled` field — only where it says something (_labelled)."""
    return {"labelled": lab} if lab else {}


def t_hist(ctx: Ctx) -> dict:
    src = ctx.main()
    x = ctx.column(src, "x", kinds=("num", "bool", "time"))
    bins = ctx.int_p("bins", 40, 5, 200)
    log = ctx.bool_p("log")
    clip = ctx.bool_p("clip", True)
    lo, hi = ctx.lohi()
    by = str(ctx.p.get("by") or "")
    menus = _outcomes_in(ctx, src)
    sc = ctx.scope(src, with_cls=by == "class" and menus)
    xs = sc.floats(x)
    lab = _labelled(sc, x == "profit" or by == "class", xs if x == "profit" else None)
    if by:
        if by == "class":
            if not menus:
                raise BadParam("Outcome classes exist only on menus with a profit column")
            gid, labels = _groups_of(ctx, sc, by, 8, use_class=True)
        else:
            ctx.column(src, "by", kinds=("text", "other", "bool"))
            gid, labels = _groups_of(ctx, sc, by, 8)
    else:
        gid, labels = np.zeros(len(xs), dtype="int8"), ["all"]
    src.drop()
    nulls = int(np.isnan(xs).sum())
    infinite = int(np.isinf(xs).sum())
    fin = np.isfinite(xs)
    v, gg = xs[fin], gid[fin]
    excluded = 0
    if log:
        pos = v > 0
        excluded = int((~pos).sum())
        v, gg = np.log10(v[pos]), gg[pos]
    edges, how = _edges(v, bins, log=log, clip=clip, lo=lo, hi=hi, integer=_whole(v) and not log)
    raw = xs[fin]
    st = {"mean": _g10(raw.mean()) if len(raw) else None, "p50": _g10(np.median(raw)) if len(raw) else None,
          "std": _g6(raw.std(ddof=1)) if len(raw) > 1 else None}
    if edges is None:
        return {"table": src.name, "x": x, "edges": [], "series": [], "n": 0, "nulls": nulls, "infinite": infinite,
                "below": 0, "above": 0, "excluded": excluded, "stats": st, "scope": sc.rows, **_lab(lab)}
    b, below, above = _bin(v, edges)
    nb = len(edges) - 1
    ok = b >= 0
    ng = len(labels)
    m = np.bincount(gg[ok].astype("int64") * nb + b[ok], minlength=ng * nb).reshape(ng, nb) if ng else \
        np.zeros((0, nb), int)
    series = [{"id": f"s{i}", "label": labels[i], "counts": m[i].tolist()} for i in range(ng)]
    return {"table": src.name, "x": x, "x_kind": src.kind(x), "by": by or None, "edges": _edges_out(edges, log),
            "series": series, "n": int(len(raw)), "nulls": nulls, "infinite": infinite, "below": below,
            "above": above, "excluded": excluded, "stats": st, "log": log, "how": how, "scope": sc.rows,
            **_lab(lab), "filters": [f.words() for f in ctx.flts(src)]}


def t_scatter(ctx: Ctx) -> dict:
    src = ctx.main()
    x = ctx.column(src, "x", kinds=("num", "bool", "time"))
    y = ctx.column(src, "y", kinds=("num", "bool", "time"))
    color = str(ctx.p.get("color") or "")
    n = ctx.int_p("n", 5000, 10, int(ctx.lim["points_max"]))
    if color and color != "class":
        ctx.column(src, "color", kinds=("text", "other", "bool"))
    if color == "class" and not _outcomes_in(ctx, src):
        raise BadParam("Outcome classes exist only on menus with a profit column")
    sc = ctx.scope(src, with_cls=color == "class")
    xs, ys = sc.floats(x), sc.floats(y)
    lab = _labelled(sc, "profit" in (x, y) or color == "class", xs if x == "profit" else ys if y == "profit" else None)
    ok = np.isfinite(xs) & np.isfinite(ys)
    pidx = np.flatnonzero(ok)
    xv, yv = xs[pidx], ys[pidx]
    N = len(pidx)
    out = {"table": src.name, "x": x, "y": y, "color": color or None, "n_total": int(N), "scope": sc.rows,
           "x_kind": src.kind(x), "y_kind": src.kind(y), **_lab(lab), "filters": [f.words() for f in ctx.flts(src)]}
    r = _pearson(xv, yv)
    fit = None
    if N >= 3:
        mx, my = float(xv.mean()), float(yv.mean())
        sxx = float(((xv - mx) ** 2).sum())
        if sxx > 0:
            bb = float(((xv - mx) * (yv - my)).sum()) / sxx
            fit = {"a": _g6(my - bb * mx), "b": _g6(bb), "r2": _g6(r * r) if r is not None else None}
    m = min(N, max(n, 50_000))
    s = ctx.sample_idx(N, m)
    sp_idx = np.arange(N) if s is None else s
    if s is not None:
        ctx.mark_sampled(len(s))
    sp = _spearman(xv[sp_idx], yv[sp_idx])
    show = sp_idx if len(sp_idx) <= n else np.sort(
        np.random.Generator(np.random.PCG64(ctx.seed + 1)).choice(sp_idx, size=n, replace=False))
    groups: list = []
    if color:
        if color == "class":
            cg = sc.cls()[pidx[show]].astype("int64")
            groups = list(CLASSES)
        else:
            gpos = sc.gpos(pidx[show])
            vals = _as_text(src.take(color, gpos)).to_pylist()
            vc = pd.Series([v for v in vals if v is not None], dtype=object).value_counts()
            keep = list(vc.index[:8])
            look = {v: i for i, v in enumerate(keep)}
            other = len(keep)
            cg = np.array([look.get(v, other) for v in vals], dtype="int64")
            groups = keep + (["other"] if (cg == other).any() else [])
    else:
        cg = np.zeros(len(show), dtype="int64")
    src.drop()
    pts = [[float(a), float(b), int(c)] for a, b, c in zip(xv[show].tolist(), yv[show].tolist(), cg.tolist())]
    out.update(points=pts, groups=groups, n_shown=len(pts), pearson=r, spearman=sp, fit=fit)
    return out


def _corr_columns(ctx: Ctx, src: Src) -> list[str]:
    nums = [c for c in src.names if src.kind(c) in ("num", "bool") and c not in ID_COLS]
    if len(nums) <= 40:
        return nums
    md = src.pf.metadata

    def filled(c: str) -> float:
        i = src._ci.get(c)
        if i is None:
            return 0.0
        nulls = 0
        for g in range(md.num_row_groups):
            s = md.row_group(g).column(i).statistics
            if s is None:
                return 0.5
            nulls += s.null_count or 0
        return 1 - nulls / max(1, src.rows)
    first = [c for c in ("profit",) if c in nums] + [c for c in nums if c in p34.CONTRACT_MENU_COLS and c != "profit"]
    rest = sorted((c for c in nums if c not in first), key=lambda c: -filled(c))
    return (first + rest)[:40]


def t_corr(ctx: Ctx) -> dict:
    src = ctx.main()
    cols = ctx.cols_p("columns")
    for c in cols:
        ctx.column(src, "columns", kinds=("num", "bool"), what=c)
    cols = list(dict.fromkeys(cols))[:40] or _corr_columns(ctx, src)
    method = ctx.choice_p("method", ("pearson", "spearman"), "pearson")
    n = ctx.int_p("n", 200_000, 100, 200_000)
    per = ctx.choice_p("per", ("deal", "row"), "deal")
    ycol = ctx.choice_p("y", ("profit", "profit_per_unit"), "profit")
    menus = src.name == "menus" and src.has("T", "menu")
    sc = ctx.scope(src, with_cls=menus)
    d = ctx.deals(sc) if menus and per == "deal" else None
    if d is not None:
        units = d["first"]
        lab_all, y_all = d["cls"] < NONE, _deal_y(d, ycol)
    else:
        per = "row"
        units = np.arange(sc.n, dtype="int64")
        lab_all = sc.cls() < NONE if menus else None
        y_all = None
    s = ctx.sample_idx(len(units), n)
    pick = units if s is None else units[s]
    if s is not None:
        ctx.mark_sampled(len(s))
    gpos = sc.gpos(pick)
    X = np.empty((len(gpos), len(cols)))
    for j, c in enumerate(cols):
        ctx.tick()
        X[:, j] = _floats(src.take(c, gpos))
    src.drop()
    if d is not None:
        sel = slice(None) if s is None else s
        if "profit" in cols:
            X[:, cols.index("profit")] = d["oprofit"][sel]
        if "historically_chosen" in cols and d["chosen"] is not None:
            X[:, cols.index("historically_chosen")] = d["chosen"][sel].astype("float64")
    extra = {}
    if menus and "profit" in src.names:
        yv = (y_all if s is None else y_all[s]) if d is not None else sc.floats("profit")[pick]
        src.drop()
        extra = _with_profit(X, cols, method, lab_all if s is None else lab_all[s], yv)
    k = len(cols)
    R, nij = _spearman_matrix(ctx, X) if method == "spearman" else _pearson_matrix(X)
    R = np.where(nij >= 30, R, np.nan)
    matrix = [[_g6(R[i, j]) if i != j else (1.0 if nij[i, i] >= 30 else None) for j in range(k)] for i in range(k)]
    pairs = sorted(((abs(R[i, j]), cols[i], cols[j], R[i, j]) for i in range(k) for j in range(i + 1, k)
                    if np.isfinite(R[i, j])), reverse=True)[:20]
    out = {"table": src.name, "columns": cols, "matrix": matrix, "n": int(len(gpos)), "method": method,
           "per": per, "y": ycol, "scope": sc.rows, "pairs": [{"a": a, "b": b, "r": _g6(r)} for _, a, b, r in pairs],
           "filters": [f.words() for f in ctx.flts(src)], **extra}
    return out


def _pearson_matrix(X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    k = X.shape[1]
    with np.errstate(invalid="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mu = np.nan_to_num(np.nanmean(X, axis=0)) if len(X) else np.zeros(k)
    nij, sx, sxx, sxy = (np.zeros((k, k)) for _ in range(4))
    for lo in range(0, len(X), 25_000):
        Xc = X[lo:lo + 25_000]
        M = (~np.isnan(Xc)).astype("float64")
        X0 = np.where(M > 0, Xc - mu, 0.0)
        nij += M.T @ M
        sx += X0.T @ M
        sxx += (X0 * X0).T @ M
        sxy += X0.T @ X0
    with np.errstate(invalid="ignore", divide="ignore"):
        num = nij * sxy - sx * sx.T
        den = np.sqrt((nij * sxx - sx * sx) * (nij * sxx.T - sx.T * sx.T))
        return num / den, nij


def _r(a: np.ndarray, b: np.ndarray) -> float:
    """Pearson's r of two complete vectors — NaN without spread (the matrix nulls it)."""
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum()) / d if d > 0 else math.nan


def _spearman_matrix(ctx: Ctx, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n, k = X.shape
    M = ~np.isnan(X)
    nij = M.T.astype("float64") @ M.astype("float64")
    R = np.full((k, k), np.nan)
    groups: dict[bytes, list[int]] = {}
    for j in range(k):
        groups.setdefault(np.packbits(M[:, j]).tobytes(), []).append(j)
    for js in groups.values():
        m = M[:, js[0]]
        if len(js) < 2 or m.sum() < 30:
            continue
        ctx.tick()
        Z = np.column_stack([_ranks(X[m, j]) for j in js])
        Z -= Z.mean(axis=0)
        cov = Z.T @ Z
        sd = np.sqrt(np.diag(cov))
        with np.errstate(invalid="ignore", divide="ignore"):
            R[np.ix_(js, js)] = np.where(np.outer(sd, sd) > 0, cov / np.outer(sd, sd), np.nan)
        del Z
    gid = {j: gi for gi, js in enumerate(groups.values()) for j in js}
    srt: dict[int, tuple] = {}
    buf = np.empty(n)

    def sorted_of(j: int) -> tuple:
        if j not in srt:
            v = X[:, j]
            o = np.flatnonzero(M[:, j])
            o = o[np.argsort(v[o], kind="stable")]
            sv = v[o]
            tie = np.concatenate([[0], np.cumsum(sv[1:] != sv[:-1])]) if len(sv) else np.zeros(0, dtype="int64")
            srt[j] = (o, tie if len(tie) and tie[-1] < len(tie) - 1 else None)
        return srt[j]

    def ranks_in(j: int, ok: np.ndarray) -> np.ndarray:
        o, tie = sorted_of(j)
        keep = ok[o]
        pos = np.cumsum(keep)[keep].astype("float64")
        if tie is not None:
            t = tie[keep]
            pos = (np.bincount(t, weights=pos) / np.maximum(np.bincount(t), 1))[t]
        buf[o[keep]] = pos
        return buf[ok]
    for i in range(k):
        for j in range(i + 1, k):
            if gid[i] == gid[j] or nij[i, j] < 30:
                continue
            ctx.tick()
            ok = M[:, i] & M[:, j]
            R[i, j] = R[j, i] = _r(ranks_in(i, ok), ranks_in(j, ok))
    return R, nij


def _with_profit(X: np.ndarray, cols: list, method: str, lab: np.ndarray, yv: np.ndarray) -> dict:
    wp, lvn = [], []
    for j, c in enumerate(cols):
        if c == "profit":
            continue
        xv = X[:, j]
        ok = lab & ~np.isnan(xv) & np.isfinite(yv)
        r = (_spearman if method == "spearman" else _pearson)(xv[ok], yv[ok]) if ok.sum() >= 30 else None
        wp.append({"column": c, "r": r, "n": int(ok.sum())})
        lvn.append({"column": c, **_lvn(xv, lab)})
    return {"with_profit": sorted(wp, key=lambda e: -(abs(e["r"]) if e["r"] is not None else -1)),
            "labelled_vs_none": sorted(lvn, key=lambda e: -(abs(e["smd"]) if e["smd"] is not None else -1))}


def _bin_labels(edges: np.ndarray, time_kind: bool) -> list[str]:
    def f(v: float) -> str:
        if time_kind:
            return pd.Timestamp(v, unit="s", tz="UTC").strftime("%Y-%m-%d %H:%M")
        return _num_text(v)
    return [f"{f(edges[i])}–{f(edges[i + 1])}" for i in range(len(edges) - 1)]


def _ends(code: np.ndarray, v: np.ndarray, fin: np.ndarray, labels: list) -> tuple[np.ndarray, list]:
    k = len(labels)
    out = np.where(fin, code + 1, np.where(v == -np.inf, 0, np.where(v == np.inf, k + 1, k + 2)))
    return out.astype("int64"), [INF_TEXT[0], *labels, INF_TEXT[1], None]


def _by_codes(ctx: Ctx, sc: Scope, col: str) -> tuple[np.ndarray, list]:
    src = sc.src
    kind = src.kind(col)
    if kind in ("num", "bool", "time") and col not in ID_COLS:
        v = sc.floats(col)
        fin = np.isfinite(v)
        u = np.unique(v[fin])
        if kind != "time":
            first, _ = _clusters(u)
            if len(first) <= 50:
                code = np.clip(np.searchsorted(first, v, side="right") - 1, 0, None)
                return _ends(code, v, fin, [_raw(_snap(x), _integer_col(src, col)) for x in first])
            edges, _ = _cut_points(np.quantile(v[fin], np.linspace(0, 1, 21)))
            return _ends(_at(edges, v), v, fin, _bin_labels(edges, False))
        edges = np.unique(np.quantile(v[fin], np.linspace(0, 1, 21))) if fin.any() else np.array([0.0, 1.0])
        if len(edges) < 2:
            edges = np.array([edges[0], edges[0]])
        b = np.clip(np.searchsorted(edges, v, side="right") - 1, 0, len(edges) - 2)
        code = np.where(fin, b, len(edges) - 1)
        return code.astype("int64"), _bin_labels(edges, True) + [None]
    codes = Codes(cap=GROUPS_HARD, why=f"{col} has over {GROUPS_HARD:,} different values — too many groups")
    c = sc.apply(col, codes.encode)
    return c.astype("int64"), list(codes.labels)


def t_groupby(ctx: Ctx) -> dict:
    src = ctx.main()
    by = ctx.cols_p("by")
    if not 1 <= len(by) <= 2:
        raise BadParam("Group by one or two columns")
    for c in by:
        ctx.column(src, "by", what=c)
    y = str(ctx.p.get("y") or "")
    agg = ctx.choice_p("agg", ("count", "sum", "mean", "median", "min", "max", "nunique"), "count" if not y else "mean")
    if y:
        ctx.column(src, "y", kinds=None if agg in ("count", "nunique") else ("num", "bool"))
    elif agg != "count":
        raise BadParam(f"{agg} needs a y column")
    top = ctx.int_p("top", 50, 1, 200)
    sort = ctx.choice_p("sort", ("value", "key"), "value")
    sc = ctx.scope(src)
    codes, labels = [], []
    for c in by:
        cc, ll = _by_codes(ctx, sc, c)
        codes.append(cc)
        labels.append(ll)
    if len(by) == 2:
        w = len(labels[1])
        gid = codes[0] * w + codes[1]
    else:
        gid = codes[0]
    if len(gid):
        ug, gid = np.unique(gid, return_inverse=True)
    else:
        ug = np.zeros(0, dtype="int64")
    ng = len(ug)
    if ng > GROUPS_HARD:
        raise BadParam(f"Over {GROUPS_HARD:,} groups — group by fewer or coarser columns")
    n = np.bincount(gid, minlength=ng)
    yv = ok = None
    if not y or agg == "count":
        if y:
            num_y = src.kind(y) in ("num", "bool", "time")
            yv = sc.floats(y) if num_y else None
            ok = ~np.isnan(yv) if num_y else ~_isnull_scope(sc, y)
            val = np.bincount(gid[ok], minlength=ng).astype(float)
        else:
            val = n.astype(float)
    elif agg == "nunique":
        h = sc.apply(y, _hash)
        ok = h != NULLH
        pairs = pd.DataFrame({"g": gid[ok], "h": h[ok]}).drop_duplicates()
        val = np.bincount(pairs["g"].to_numpy(), minlength=ng).astype(float)
    else:
        yv = sc.floats(y)
        ok = ~np.isnan(yv)
        if agg in ("sum", "mean"):
            s = np.bincount(gid[ok], weights=yv[ok], minlength=ng)
            c = np.bincount(gid[ok], minlength=ng)
            with np.errstate(invalid="ignore", divide="ignore"):
                val = np.where(c > 0, s, np.nan) if agg == "sum" else np.where(c > 0, s / c, np.nan)
        elif agg in ("min", "max"):
            ser = pd.Series(yv[ok]).groupby(gid[ok])
            r = ser.min() if agg == "min" else ser.max()
            val = np.full(ng, np.nan)
            val[r.index.to_numpy()] = r.to_numpy()
        else:
            gg, yy = gid[ok], yv[ok]
            if len(yy) > MEDIAN_ROWS:
                s = ctx.sample_idx(len(yy), MEDIAN_ROWS)
                gg, yy = gg[s], yy[s]
                ctx.mark_sampled(len(s))
            q = _group_quantiles(gg, yy, ng, (0.5,))[0]
            val = np.array([np.nan if v is None else v for v in q], dtype=float)
    src.drop()
    if len(by) == 2:
        w = len(labels[1])
        keys = [[labels[0][int(u // w)], labels[1][int(u % w)]] for u in ug]
    else:
        keys = [[labels[0][int(u)]] for u in ug]
    idx = list(range(ng))
    if sort == "key":
        rank = []
        for c, ll in zip(by, labels):
            if src.kind(c) in ("num", "bool", "time") and c not in ID_COLS:
                rank.append(np.arange(len(ll)))
            else:
                o = sorted(range(len(ll)), key=lambda i, ll=ll: _key_order(ll[i]))
                rk = np.empty(len(ll), dtype="int64")
                rk[o] = np.arange(len(ll))
                rank.append(rk)
        if len(by) == 2:
            w = len(labels[1])
            idx.sort(key=lambda i: (rank[0][int(ug[i] // w)], rank[1][int(ug[i] % w)]))
        else:
            idx.sort(key=lambda i: rank[0][int(ug[i])])
    else:
        idx.sort(key=lambda i: (np.isnan(val[i]), -val[i] if not np.isnan(val[i]) else 0))
    fmt = (lambda v: int(v)) if agg in ("count", "nunique") else _g10
    ny = np.bincount(gid[ok], minlength=ng) if ok is not None else None
    groups = [{"key": keys[i], "n": int(n[i]), **({"n_y": int(ny[i])} if ny is not None else {}),
               "value": None if np.isnan(val[i]) else fmt(val[i])} for i in idx[:top]]
    lab = _labelled(sc, y == "profit" or "profit" in by, yv if y == "profit" else None)
    return {"table": src.name, "groups": groups, "total_groups": ng, "agg": agg, "y": y or None, "by": by,
            "sort": sort, "scope": sc.rows, "n": int(sc.n), **({"n_y": int(ok.sum())} if ok is not None else {}),
            **_lab(lab), "filters": [f.words() for f in ctx.flts(src)]}


def _key_order(k: Any) -> tuple:
    if k is None:
        return (2, 0.0, "")
    if isinstance(k, (int, float)):
        return (0, float(k), "")
    try:
        f = float(str(k))
        if math.isfinite(f):
            return (0, f, str(k))
    except ValueError:
        pass
    return (1, 0.0, str(k))


def _isnull_scope(sc: Scope, c: str) -> np.ndarray:
    return sc.apply(c, _isnull).astype(bool)


def t_series(ctx: Ctx) -> dict:
    """A column over an x axis (default T): exact groups when x is integers with ≤ groups_max values, else equal buckets; per `by` group (≤ 6 + other)."""
    src = ctx.main()
    x = ctx.column(src, "x", kinds=("num", "bool", "time"), what=str(ctx.p.get("x") or "T"))
    y = str(ctx.p.get("y") or "")
    agg = ctx.choice_p("agg", ("mean", "median", "sum", "count", "min", "max", "band"), "mean" if y else "count")
    if y:
        ctx.column(src, "y", kinds=("num", "bool"))
    elif agg != "count":
        raise BadParam(f"{agg} needs a y column")
    gmax = int(ctx.lim["groups_max"])
    buckets = ctx.int_p("buckets", min(600, gmax), 2, gmax)
    by = str(ctx.p.get("by") or "")
    if by:
        ctx.column(src, "by", kinds=("text", "other", "bool"))
    lo, hi = ctx.lohi()
    sc = ctx.scope(src)
    xs = sc.floats(x)
    yv = sc.floats(y) if y else None
    lab = _labelled(sc, "profit" in (x, y), xs if x == "profit" else yv if y == "profit" else None)
    gid, labels = _groups_of(ctx, sc, by, SERIES_LANES) if by else (np.zeros(len(xs), dtype="int8"), ["all"])
    src.drop()
    ok = np.isfinite(xs)
    if lo is not None:
        ok &= xs >= lo
    if hi is not None:
        ok &= xs <= hi
    xs, gid = xs[ok], gid[ok]
    yv = yv[ok] if yv is not None else None
    u = np.unique(xs)
    exact = len(u) <= gmax and bool((np.floor(u) == u).all()) if len(u) else True
    if exact:
        bid = np.searchsorted(u, xs)
        centres = u
    else:
        a, b = (lo if lo is not None else float(xs.min())), (hi if hi is not None else float(xs.max()))
        edges = np.linspace(a, b, buckets + 1) if b > a else np.array([a - 0.5, a + 0.5])
        bid = np.clip(np.searchsorted(edges, xs, side="right") - 1, 0, len(edges) - 2)
        centres = (edges[:-1] + edges[1:]) / 2
    nb = len(centres)
    series = []
    for gi, label in enumerate(labels):
        sel = gid == gi
        bb = bid[sel]
        cnt = np.bincount(bb, minlength=nb)
        if y:
            vv = yv[sel]
            okv = ~np.isnan(vv)
            bb2, vv2 = bb[okv], vv[okv]
            nv = np.bincount(bb2, minlength=nb)
        n_y = {"n_y": int(len(vv2))} if y else {}
        have = np.flatnonzero(cnt)
        if agg == "count":
            pts = [[_g10(centres[i]), int(nv[i] if y else cnt[i])] for i in have]
        elif agg in ("sum", "mean"):
            s = np.bincount(bb2, weights=vv2, minlength=nb)
            pts = [[_g10(centres[i]), _g10((s[i] if agg == "sum" else s[i] / nv[i]) if nv[i] else np.nan)]
                   for i in have]
        elif agg in ("min", "max"):
            ser = pd.Series(vv2).groupby(bb2)
            r = (ser.min() if agg == "min" else ser.max()).reindex(range(nb))
            rv = r.to_numpy()
            pts = [[_g10(centres[i]), _raw(rv[i], False)] for i in have]
        else:
            if len(vv2) > MEDIAN_ROWS:
                s = ctx.sample_idx(len(vv2), MEDIAN_ROWS)
                bb2, vv2 = bb2[s], vv2[s]
                ctx.mark_sampled(len(s))
            qs = _group_quantiles(bb2, vv2, nb, (0.1, 0.5, 0.9) if agg == "band" else (0.5,))
            pts = [[_g10(centres[i]), *(q[i] for q in qs)] if agg == "band" else [_g10(centres[i]), qs[0][i]]
                   for i in have]
        series.append({"id": f"s{gi}", "label": label, "points": pts, "n": int(cnt.sum()), **n_y})
    return {"table": src.name, "x": x, "x_kind": src.kind(x), "y": y or None, "agg": agg, "by": by or None,
            "series": series, "buckets_used": int(nb), "exact": bool(exact), "n": int(len(xs)),
            **({"n_y": int(np.count_nonzero(~np.isnan(yv)))} if y else {}), "scope": sc.rows, **_lab(lab),
            "filters": [f.words() for f in ctx.flts(src)]}


def t_values(ctx: Ctx) -> dict:
    src = ctx.main()
    x = ctx.column(src, "x")
    top = ctx.int_p("top", 50, 1, 200)
    sc = ctx.scope(src)
    kind = src.kind(x)
    if kind in ("num", "bool", "time"):
        v = sc.floats(x)
        nul = np.isnan(v)
        u, c = np.unique(v[~nul], return_counts=True)
        o = np.argsort(-c, kind="stable")[:top]
        integer = _integer_col(src, x)
        vals = [{"value": _raw(u[i], integer), "n": int(c[i]), "share": _share(int(c[i]), sc.n)} for i in o]
        if x in ID_COLS and kind == "num":
            for e, t in zip(vals, _as_text(pa.array(u[o], type=pa.float64())).to_pylist()):
                e["value"] = t
        if kind == "time":
            for e, i in zip(vals, o):
                e["value"] = pd.Timestamp(u[i], unit="s", tz="UTC").isoformat()
        for e, i in zip(vals, o):
            if np.isinf(u[i]):
                e["value"] = INF_TEXT[bool(u[i] > 0)]
        out = {"values": vals, "distinct": int(len(u)), "distinct_capped": False, "nulls": int(nul.sum()),
               "n": sc.n, "top_sampled": False, **_lab(_labelled(sc, x == "profit", v))}
    else:
        sample = ctx.sample_idx(sc.n, TOP_SAMPLE)
        parts = sc.split(sample) if sample is not None else [None] * len(sc.parts)
        acc = TextAcc()
        for i in range(len(sc.parts)):
            ctx.tick()
            a = sc.arr(i, x)
            acc.add(a if kind == "text" else _as_text(a), parts[i])
        tops, sampled = acc.tops(top)
        if sampled:
            ctx.mark_sampled(len(acc.samp))
            k = max(1, len([v for v in acc.samp if v is not None]))
            for e in tops:
                e["share"] = _share(e["n"], k)
        else:
            for e in tops:
                e["share"] = _share(e["n"], sc.n)
        distinct, capped = acc.uniq.count()
        out = {"values": tops, "distinct": distinct, "distinct_capped": capped, "nulls": acc.nulls, "n": sc.n,
               "top_sampled": sampled, **_lab(_labelled(sc, x == "profit"))}
    src.drop()
    return {"table": src.name, "x": x, "scope": sc.rows, **out, "filters": [f.words() for f in ctx.flts(src)]}


def _features(src: Src) -> list[str]:
    return [c for c in src.names if c not in p34.NOT_FEATURES and src.kind(c) in ("num", "bool")]


def t_skew(ctx: Ctx) -> dict:
    men = ctx.src("menus")
    if not men.has("T", "menu"):
        raise BadParam("menus needs T and menu columns to tell the history from the task rows")
    ref = ctx.choice_p("ref", SKEW_REFS, SKEW_REFS[0])
    tsrc, trows, tname = ctx.task_src()
    feats = _features(men)
    inputs = [c for c in SKEW_CONTRACT if c in men.names and men.kind(c) in ("num", "bool")]
    cols = ctx.cols_p("columns") or (inputs + feats)
    for c in cols:
        if c not in men.names and (tsrc is None or c not in tsrc.names):
            raise BadParam(f"No column {c} in menus")
    task_feats = [c for c in (tsrc.names if tsrc is not None else []) if c not in p34.NOT_FEATURES
                  and tsrc.kind(c) in ("num", "bool")]
    extra = [c for c in task_feats if c not in men.names and c not in cols] if not ctx.cols_p("columns") else []
    ratio = ctx.bool_p("ratio") and all(c in men.names and men.kind(c) in ("num", "bool") for c in SKEW_PAIR)
    if ratio and SKEW_RATIO not in cols:
        cols = list(cols)
        at = max((i + 1 for i, c in enumerate(cols) if c in SKEW_PAIR), default=0)
        cols.insert(at, SKEW_RATIO)
    hs = ctx.scope(men, "history", ctx.flts(men, lenient=True), ref=ref if ref != "all" else None)
    ts = ctx.scope(tsrc, trows, ctx.flts(tsrc, lenient=True)) if tsrc is not None else None
    smp = ctx.sample_idx(hs.n, int(ctx.lim["sample_max"]))
    if smp is not None:
        ctx.mark_sampled(len(smp))
    out = []
    for c in list(cols) + extra:
        ctx.tick()
        derived = ratio and c == SKEW_RATIO
        on_h = derived or c in men.names
        on_t = ts is not None and (all(x in tsrc.names for x in SKEW_PAIR) if derived else c in tsrc.names)
        e = {"name": c, "role": "contract" if derived or c in p34.NOT_FEATURES else "feature",
             "missing_on_task": on_h and not on_t and ts is not None, "missing_on_history": on_t and not on_h}
        h = None
        if on_h:
            acc = NumAcc()
            parts = hs.split(smp) if smp is not None else [None] * len(hs.parts)
            for i, (g, m, _, _) in enumerate(hs.parts):
                v = _ratio(_floats(men.col(g, SKEW_PAIR[0])), _floats(men.col(g, SKEW_PAIR[1]))) if derived else \
                    _floats(men.col(g, c))
                acc.add(v if m is None else v[m], parts[i])
            h = acc.sample()
            e.update(hist_mean=_g10(acc.mean) if acc.n else None, hist_std=_g6(acc.std()),
                     hist_p50=_g10(np.median(h)) if len(h) else None, hist_null_share=_share(acc.nulls, hs.n))
            men.drop()
        tv = None
        if on_t:
            tv = _ratio(ts.floats(SKEW_PAIR[0]), ts.floats(SKEW_PAIR[1])) if derived else ts.floats(c)
            tsrc.drop()
            tf = tv[np.isfinite(tv)]
            e.update(task_mean=_g10(tf.mean()) if len(tf) else None, task_p50=_g10(np.median(tf)) if len(tf) else None,
                     task_null_share=_share(int(np.isnan(tv).sum()), len(tv)))
        e["smd"] = e["psi"] = None
        e["const_shift"] = False
        if h is not None and tv is not None and len(h) > 1:
            tf = tv[np.isfinite(tv)]
            if len(tf) and acc.n > 1:
                hm, hsd, tm = acc.mean, acc.std() or 0.0, float(tf.mean())
                tsd = float(tf.std(ddof=1)) if len(tf) > 1 else 0.0
                pooled = math.sqrt((hsd ** 2 + tsd ** 2) / 2)
                gap = abs(tm - hm)
                if gap <= NOISE * max(abs(hm), abs(tm)):
                    gap = 0.0
                if not _flat(pooled, hm):
                    e["smd"] = _g6(gap / pooled)
                e["const_shift"] = _flat(acc.max - acc.min, hm) and not _flat(gap, hm)
                e["psi"] = _psi(h, tf)
        out.append(e)
    out.sort(key=lambda e: (e["smd"] is None, -(e["smd"] or 0), not e["const_shift"], e["psi"] is None,
                            -(e["psi"] or 0)))
    res = {"task_source": tname, "task_rows": ts.n if ts is not None else 0, "history_rows": hs.n, "ref": ref,
           "policy": ctx.policy, "window": ctx.window, "columns": out,
           "filters": [f.words() for f in ctx.flts(men, lenient=True)]}
    if ref == "learned":
        res["learned"] = ctx.learned(men)
    return res


def _ratio(p: np.ndarray, c: np.ndarray) -> np.ndarray:
    """SKEW_RATIO per row: price over cost — blank (NaN) where the cost is blank, 0 or below."""
    with np.errstate(divide="ignore", invalid="ignore"):
        r = p / c
    r[~(c > 0)] = np.nan
    return r


def _psi(h: np.ndarray, tf: np.ndarray) -> float | None:
    """The population stability index of the task values `tf` against the history `h` (both finite, non-empty), shares floored at 1e-4."""
    h0 = float(h[0])
    if _flat(float(h.max() - h.min()), h0):
        return 0.0 if _flat(float(np.abs(tf - h0).max()), h0) else None
    first, last = _clusters(np.unique(h))
    if len(first) <= 10:
        hb = np.searchsorted(first, h, side="right") - 1
        k = np.clip(np.searchsorted(first, tf + _tols(tf), side="right") - 1, 0, None)
        inside = (tf >= first[k] - _tols(first[k])) & (tf <= last[k] + _tols(last[k]))
        tb = np.where(inside, k, len(first))
        nb = len(first) + 1
    else:
        edges = np.unique(np.quantile(h, np.linspace(0, 1, 11)))
        if len(edges) > 2:
            inner = edges[1:-1]
            hb, tb = np.searchsorted(inner, h, side="right"), np.searchsorted(inner, tf, side="right")
            nb = len(inner) + 1
        else:
            lo, hi = edges[0], edges[-1]
            hb = np.where(h <= lo, 0, np.where(h >= hi, 2, 1))
            tb = np.where(tf <= lo, 0, np.where(tf >= hi, 2, 1))
            nb = 3
    hp = np.maximum(np.bincount(hb, minlength=nb) / len(h), 1e-4)
    tp = np.maximum(np.bincount(tb, minlength=nb) / len(tf), 1e-4)
    return _g6(float(((tp - hp) * np.log(tp / hp)).sum()))


def t_menus(ctx: Ctx) -> dict:
    src = ctx.src("menus")
    if not src.has("T", "menu"):
        raise BadParam("menus needs T and menu columns")
    per = ctx.choice_p("per", ("deal", "row"), "deal")
    lo, hi = ctx.lohi()
    if ctx.rows_of(src) == "task":
        _, _, tname = ctx.task_src()
        return {"menus": [], "total_menus": 0, "truncated": False, "per": per, "scope": "task", "no_task_rows": True,
                "task_source": tname, "chosen_recorded": "historically_chosen" in src.names,
                "available_recorded": "historically_available" in src.names,
                "filters": [f.words() for f in ctx.flts(src)]}
    r = ctx.rank(src)
    sc = ctx.scope(src, with_cls=True)
    codes = ctx.mcodes
    has = {c: c in src.names for c in ("qty", "unit_cost", "unit_price", "historically_chosen",
                                       "historically_available", "profit")}
    acc = {k: np.zeros(0) for k in ("rows", "taken", "taken_units", "avail", "cs", "cn", "ps", "pn", "lab",
                                    "psum", "pos")}
    tmax = np.zeros(0)
    cls_rows = np.zeros((0, 6))
    msmp = ctx.sample_idx(sc.n, MEDIAN_ROWS)
    if msmp is not None:
        ctx.mark_sampled(len(msmp))
    mparts = sc.split(msmp) if msmp is not None else [None] * len(sc.parts)
    med = []
    for i, (g, m, n, cls) in enumerate(sc.parts):
        ctx.tick()

        def sel(v, m=m):
            return v if m is None else v[m]
        mc = sel(codes.encode(src.col(g, "menu")))
        nc = len(codes.labels)
        for k in acc:
            acc[k] = _grow(acc[k], nc)
        tmax = _grow(tmax, nc, np.nan)
        cls_rows = np.vstack([cls_rows, np.zeros((nc - len(cls_rows), 6))]) if len(cls_rows) < nc else cls_rows
        acc["rows"] += np.bincount(mc, minlength=nc)
        t = sel(_floats(src.col(g, "T")))
        s = pd.Series(t).groupby(mc).max()
        ix = s.index.to_numpy()
        tmax[ix] = np.fmax(tmax[ix], s.to_numpy())
        q = sel(_floats(src.col(g, "qty"))) if has["qty"] else np.full(n, np.nan)
        if has["historically_chosen"]:
            ch = sel(_truthy(src.col(g, "historically_chosen")))
            acc["taken"] += np.bincount(mc, weights=ch, minlength=nc)
            acc["taken_units"] += np.bincount(mc, weights=np.where(ch, np.nan_to_num(q), 0.0), minlength=nc)
        if has["historically_available"]:
            acc["avail"] += np.bincount(mc, weights=sel(_avail(src.col(g, "historically_available"))), minlength=nc)
        c = sel(_floats(src.col(g, "unit_cost"))) if has["unit_cost"] else np.full(n, np.nan)
        p = sel(_floats(src.col(g, "unit_price"))) if has["unit_price"] else np.full(n, np.nan)
        for v, s_, n_ in ((c, "cs", "cn"), (p, "ps", "pn")):
            ok = np.isfinite(v)
            acc[s_] += np.bincount(mc[ok], weights=v[ok], minlength=nc)
            acc[n_] += np.bincount(mc[ok], minlength=nc)
        if cls is not None:
            cls_rows += np.bincount(mc * 6 + cls, minlength=nc * 6).reshape(nc, 6)
            pr = sel(_floats(src.col(g, "profit")))
            lab = cls < NONE
            acc["lab"] += np.bincount(mc[lab], minlength=nc)
            acc["psum"] += np.bincount(mc[lab], weights=pr[lab], minlength=nc)
            acc["pos"] += np.bincount(mc[lab & (pr > 0)], minlength=nc)
        pick = mparts[i]
        if pick is None or len(pick):
            sl = slice(None) if pick is None else pick
            med.append((mc[sl], c[sl], p[sl]))
    src.drop()
    nc = len(codes.labels)
    for k in acc:
        acc[k] = _grow(acc[k], nc)
    tmax = _grow(tmax, nc, np.nan)
    if len(cls_rows) < nc:
        cls_rows = np.vstack([cls_rows, np.zeros((nc - len(cls_rows), 6))])
    d = ctx.deals(sc) if src.has("key") else None
    keys = np.bincount(d["menu"], minlength=nc) if d is not None else None
    use_deals = per == "deal" and d is not None
    if use_deals:
        lab = d["cls"] < NONE
        dl = np.bincount(d["menu"][lab], minlength=nc)
        dps = np.bincount(d["menu"][lab], weights=d["oprofit"][lab], minlength=nc)
        dpos = np.bincount(d["menu"][lab & (d["oprofit"] > 0)], minlength=nc)
        dcls = np.bincount(d["menu"] * 6 + d["cls"], minlength=nc * 6).reshape(nc, 6)
    medc = medp = medm = None
    if med:
        mm = np.concatenate([x[0] for x in med])
        cc = np.concatenate([x[1] for x in med])
        pp = np.concatenate([x[2] for x in med])
        medc = pd.Series(cc).groupby(mm).median() if has["unit_cost"] else None
        medp = pd.Series(pp).groupby(mm).median() if has["unit_price"] else None
        if has["unit_cost"] and has["unit_price"]:
            okm = np.isfinite(cc) & np.isfinite(pp) & (cc > 0)
            medm = pd.Series((pp[okm] - cc[okm]) / cc[okm]).groupby(mm[okm]).median()
    order = [int(i) for i in r["order"] if acc["rows"][i] > 0]
    if lo is not None or hi is not None:
        order = [i for i in order if (lo is None or tmax[i] >= lo) and (hi is None or tmax[i] <= hi)]
    total = len(order)
    keep = order[:int(ctx.lim["groups_max"])][::-1]
    out = []
    for i in keep:
        rows = int(acc["rows"][i])
        e = {"menu": codes.labels[i], "T": _raw(tmax[i], False), "rows": rows,
             "keys": int(keys[i]) if keys is not None else None,
             "taken": int(acc["taken"][i]) if has["historically_chosen"] else None,
             "taken_units": _g10(acc["taken_units"][i]) if has["historically_chosen"] else None,
             "available_share": _share(acc["avail"][i], rows) if has["historically_available"] else None,
             "cost_mean": _g10(acc["cs"][i] / acc["cn"][i]) if acc["cn"][i] else None,
             "price_mean": _g10(acc["ps"][i] / acc["pn"][i]) if acc["pn"][i] else None,
             "cost_p50": _g10(medc.get(i)) if medc is not None else None,
             "price_p50": _g10(medp.get(i)) if medp is not None else None,
             "margin_p50": _g6(medm.get(i)) if medm is not None else None}
        if use_deals:
            lab_n = int(dl[i])
            e.update(labelled=lab_n, profit_sum=_g10(dps[i]) if lab_n else None,
                     profit_mean=_g10(dps[i] / lab_n) if lab_n else None,
                     pos_share=_share(int(dpos[i]), lab_n) if lab_n else None,
                     classes={c: int(dcls[i, j]) for j, c in enumerate(CLASSES)})
        else:
            lab_n = int(acc["lab"][i])
            e.update(labelled=lab_n, profit_sum=_g10(acc["psum"][i]) if lab_n else None,
                     profit_mean=_g10(acc["psum"][i] / lab_n) if lab_n else None,
                     pos_share=_share(int(acc["pos"][i]), lab_n) if lab_n else None,
                     classes={c: int(cls_rows[i, j]) for j, c in enumerate(CLASSES)})
        out.append(e)
    return {"menus": out, "total_menus": total, "truncated": total > len(keep), "per": "deal" if use_deals else "row",
            "scope": sc.rows, "chosen_recorded": has["historically_chosen"],
            "available_recorded": has["historically_available"], "filters": [f.words() for f in ctx.flts(src)]}


def _t_buckets(t: np.ndarray, lo: float | None, hi: float | None, most: int = T_BUCKETS) -> tuple:
    """(bucket of each T — -1 outside [lo, hi] or blank —, the buckets' T values or centres, exact)."""
    ok = np.isfinite(t)
    if lo is not None:
        ok &= t >= lo
    if hi is not None:
        ok &= t <= hi
    tv = t[ok]
    u = np.unique(tv)
    out = np.full(len(t), -1, dtype="int64")
    if not len(u):
        return out, np.zeros(0), True
    if len(u) <= most and bool((np.floor(u) == u).all()):
        out[ok] = np.searchsorted(u, tv)
        return out, u, True
    a, b = (lo if lo is not None else float(u[0])), (hi if hi is not None else float(u[-1]))
    edges = np.linspace(a, b, most + 1) if b > a else np.array([a - 0.5, a + 0.5])
    out[ok] = np.clip(np.searchsorted(edges, tv, side="right") - 1, 0, len(edges) - 2)
    return out, (edges[:-1] + edges[1:]) / 2, False


class _Lanes:
    """Lane ids for one or two text columns: each row group's packed codes mapped once per distinct value."""

    def __init__(self, src: Src, by: list[str]):
        self.src, self.by = src, by
        self.cds = [Codes(cap=GROUPS_HARD, why=f"{c} has over {GROUPS_HARD:,} different values — too many lanes")
                    for c in by]
        self.ids: dict = {}
        self.labels: list = []

    def ids_of(self, arrays: list) -> np.ndarray:
        """Lane ids of rows given each `by` column's values (pyarrow arrays, aligned)."""
        cc = [cd.encode(a) for cd, a in zip(self.cds, arrays)]
        n = len(cc[0]) if cc else (len(arrays[0]) if arrays else 0)
        if not cc:
            return np.zeros(n, dtype="int64") + self._id(0)
        packed = cc[0] * (1 << 32) + cc[1] if len(cc) == 2 else cc[0]
        u, inv = np.unique(packed, return_inverse=True)
        lut = np.fromiter((self._id(int(pk)) for pk in u.tolist()), dtype="int64", count=len(u))
        return lut[inv]

    def _id(self, pk: int) -> int:
        i = self.ids.get(pk)
        if i is None:
            if len(self.labels) >= GROUPS_HARD:
                raise BadParam(f"Over {GROUPS_HARD:,} lanes — split by fewer columns")
            i = self.ids[pk] = len(self.labels)
            if len(self.by) == 2:
                self.labels.append([self.cds[0].labels[pk >> 32], self.cds[1].labels[pk & 0xFFFFFFFF]])
            elif self.by:
                self.labels.append([self.cds[0].labels[pk]])
            else:
                self.labels.append([])
        return i

    def of_group(self, g: int, m: np.ndarray | None) -> np.ndarray:
        arrays = [self.src.col(g, c) for c in self.by]
        if m is not None:
            arrays = [a.filter(pa.array(m)) for a in arrays]
        if not arrays:
            n = int(self.src.sizes[g]) if m is None else int(np.count_nonzero(m))
            return np.zeros(n, dtype="int64") + self._id(0)
        return self.ids_of(arrays)


def _lane_name(lane: list) -> str:
    return " · ".join("—" if v is None else str(v) for v in lane) or "all"


def _lanes_sales(ctx: Ctx, lo: float | None, hi: float | None) -> dict | None:
    src = ctx.src("sales", need=False)
    if src is None:
        return None
    by = ctx.cols_p("by") or [c for c in p34.SALE_COLS if c in src.names]
    if len(by) > 2:
        raise BadParam("Split the sales by one or two columns")
    for c in by:
        ctx.column(src, "by", kinds=("text", "other", "bool"), what=c)
    sc = ctx.scope(src, "all", ctx.flts(src, lenient=True))
    L = _Lanes(src, by)
    has = {c: c in src.names for c in ("key", "qty", "price", "T")}
    st = {k: np.zeros(0) for k in ("rows", "units", "rev", "revn", "pn", "psum")}
    t0, t1 = np.zeros(0), np.zeros(0)
    pairs: list = []
    prices: list = []
    psmp = ctx.sample_idx(sc.n, MEDIAN_ROWS)
    pparts = sc.split(psmp) if psmp is not None else [None] * len(sc.parts)
    if psmp is not None:
        ctx.mark_sampled(len(psmp))
    for i, (g, m, n, _) in enumerate(sc.parts):
        ctx.tick()

        def sel(v, m=m):
            return v if m is None else v[m]
        lane = L.of_group(g, m)
        nl = len(L.labels)
        for k in st:
            st[k] = _grow(st[k], nl)
        t0, t1 = _grow(t0, nl, np.nan), _grow(t1, nl, np.nan)
        st["rows"] += np.bincount(lane, minlength=nl)
        q = sel(_floats(src.col(g, "qty"))) if has["qty"] else np.full(n, np.nan)
        pr = sel(_floats(src.col(g, "price"))) if has["price"] else np.full(n, np.nan)
        okq = np.isfinite(q)
        st["units"] += np.bincount(lane[okq], weights=q[okq], minlength=nl)
        okr = okq & np.isfinite(pr)
        st["rev"] += np.bincount(lane[okr], weights=q[okr] * pr[okr], minlength=nl)
        st["revn"] += np.bincount(lane[okr], minlength=nl)
        okp = np.isfinite(pr)
        st["pn"] += np.bincount(lane[okp], minlength=nl)
        st["psum"] += np.bincount(lane[okp], weights=pr[okp], minlength=nl)
        if has["T"]:
            t = sel(_floats(src.col(g, "T")))
            okt = np.isfinite(t)
            if okt.any():
                s = pd.Series(t[okt]).groupby(lane[okt])
                mn, mx = s.min(), s.max()
                ix = mn.index.to_numpy()
                t0[ix] = np.fmin(t0[ix], mn.to_numpy())
                t1[ix] = np.fmax(t1[ix], mx.to_numpy())
        if has["key"]:
            kh = sel(_hash(src.col(g, "key")))
            ph = kh ^ (lane.astype("uint64") * GOLD)
            _, first = np.unique(ph, return_index=True)
            pairs.append((ph[first], lane[first]))
        pick = pparts[i]
        if pick is None or len(pick):
            sl = slice(None) if pick is None else pick
            prices.append((lane[sl][okp[sl]], pr[sl][okp[sl]]))
    src.drop()
    nl = len(L.labels)
    for k in st:
        st[k] = _grow(st[k], nl)
    t0, t1 = _grow(t0, nl, np.nan), _grow(t1, nl, np.nan)
    keys = None
    if pairs:
        ph = np.concatenate([p[0] for p in pairs])
        pl = np.concatenate([p[1] for p in pairs])
        _, first = np.unique(ph, return_index=True)
        keys = np.bincount(pl[first], minlength=nl)
        del ph, pl, first, pairs
    if prices:
        pl = np.concatenate([x[0] for x in prices])
        pv = np.concatenate([x[1] for x in prices])
        quant = _group_quantiles(pl, pv, nl, (0.1, 0.25, 0.5, 0.75, 0.9))
        del pl, pv, prices
    else:
        quant = [[None] * nl for _ in range(5)]
    order = sorted(range(nl), key=lambda i: -st["rows"][i])
    shown, rest = order[:LANES_MAX], order[LANES_MAX:]
    cls_dim = by.index("sale_source") if "sale_source" in by else None
    out = []
    for i in shown:
        e = {"lane": L.labels[i], "label": _lane_name(L.labels[i]), "rows": int(st["rows"][i]),
             "keys": int(keys[i]) if keys is not None else None,
             "units": _g10(st["units"][i]) if has["qty"] else None,
             "revenue": _g10(st["rev"][i]) if has["price"] and st["revn"][i] else None,
             "price_mean": _g10(st["psum"][i] / st["pn"][i]) if st["pn"][i] else None,
             **{f"price_p{q}": quant[j][i] for j, q in enumerate((10, 25, 50, 75, 90))},
             "T_first": _raw(t0[i], False), "T_last": _raw(t1[i], False)}
        if cls_dim is not None:
            e["cls"] = CLASSES[int(_label_codes(pa.array([L.labels[i][cls_dim]], type=pa.string()))[0])]
        out.append(e)
    if rest:
        r = np.array(rest)
        out.append({"lane": ["other"], "label": "other", "other": len(rest), "rows": int(st["rows"][r].sum()),
                    "keys": None, "units": _g10(st["units"][r].sum()) if has["qty"] else None,
                    "revenue": _g10(st["rev"][r].sum()) if has["price"] else None,
                    "price_mean": _g10(st["psum"][r].sum() / st["pn"][r].sum()) if st["pn"][r].sum() else None})
    series = None
    if has["T"] and sc.n:
        top6 = order[:SERIES_LANES]
        has_other = nl > len(top6)
        npart = len(top6) + (1 if has_other else 0)
        lut = np.full(nl, npart - 1 if has_other else 0, dtype="int64")
        for j, i in enumerate(top6):
            lut[i] = j
        bid, tvals, exact = _t_buckets(sc.floats("T"), lo, hi)
        nb = len(tvals)
        units = np.zeros(npart * nb)
        rev = np.zeros(npart * nb)
        rows = np.zeros(npart * nb, dtype="int64")
        off = 0
        for i, (g, m, n, _) in enumerate(sc.parts):
            ctx.tick()

            def sel(v, m=m):
                return v if m is None else v[m]
            part = lut[L.of_group(g, m)]
            b = bid[off:off + n]
            off += n
            ok = b >= 0
            q = sel(_floats(src.col(g, "qty"))) if has["qty"] else np.full(n, np.nan)
            pr = sel(_floats(src.col(g, "price"))) if has["price"] else np.full(n, np.nan)
            key = part[ok] * nb + b[ok]
            rows += np.bincount(key, minlength=npart * nb)
            units += np.bincount(key, weights=np.nan_to_num(q[ok]), minlength=npart * nb)
            rr = np.where(np.isfinite(q[ok]) & np.isfinite(pr[ok]), q[ok] * pr[ok], 0.0)
            rev += np.bincount(key, weights=rr, minlength=npart * nb)
        src.drop()
        names = [_lane_name(L.labels[i]) for i in top6] + (["other"] if has_other else [])
        units, rev, rows = units.reshape(npart, nb), rev.reshape(npart, nb), rows.reshape(npart, nb)
        series = {"x": "T", "t": [_g10(v) for v in tvals], "exact": exact,
                  "parts": [{"lane": names[j], "units": [_g10(v) for v in units[j]] if has["qty"] else None,
                             "revenue": [_g10(v) for v in rev[j]] if has["price"] else None,
                             "rows": rows[j].tolist()} for j in range(npart)]}
    dims = []
    smp = ctx.sample_idx(src.rows, TOP_SAMPLE)
    gpos = smp if smp is not None else np.arange(src.rows, dtype="int64")
    for c in src.names:
        if src.kind(c) != "text" or c == "key" or _URLISH.search(c):
            continue
        ctx.tick()
        k = len(pc.unique(src.take(c, gpos)))
        if k <= 50:
            dims.append({"column": c, "values": int(k)})
        if len(dims) >= 30:
            break
    src.drop()
    return {"by": by, "lanes": out, "series": series, "dims_available": dims, "rows": sc.n, "lanes_total": nl,
            "filters_skipped": ctx.skipped_filters(src)}


def _lanes_labels(ctx: Ctx, lo: float | None, hi: float | None) -> dict | None:
    src = ctx.src("menus", need=False)
    if src is None or not src.has("T", "menu") or "profit" not in src.names:
        return None
    per = ctx.choice_p("per", ("deal", "row"), "deal")
    sc = ctx.scope(src, "history", ctx.flts(src, lenient=True), with_cls=True)
    dims = [c for c in p34.LABEL_COLS if c in src.names]
    L = _Lanes(src, dims)
    d = ctx.deals(sc) if per == "deal" else None
    T = sc.floats("T")
    if d is not None:
        unit = np.where(d["opos"] >= 0, d["opos"], d["first"])
        order = np.argsort(unit, kind="stable")
        gpos = sc.gpos(unit[order])
        inv = np.empty(len(order), dtype="int64")
        inv[order] = np.arange(len(order))
        if dims:
            lid = L.ids_of([src.take(c, gpos) for c in dims])[inv]
        else:
            lid = np.zeros(len(unit), dtype="int64") + L._id(0)
        cls, profit, chosen = d["cls"], d["oprofit"], d["chosen"]
        t = T[d["first"]]
    else:
        per = "row"
        lid = np.concatenate([L.of_group(g, m) for g, m, _, _ in sc.parts]) if sc.parts else np.zeros(0, "int64")
        cls = sc.cls()
        profit = sc.floats("profit")
        chosen = sc.apply("historically_chosen", _truthy).astype(bool) if "historically_chosen" in src.names \
            else None
        t = T
    src.drop()
    n = len(cls)
    nl = len(L.labels)
    lab = cls < NONE
    whole = _lane_figures(lid, lab, profit, chosen, nl)
    h = ctx.settle_h
    late = p34.unsettled(t, h) if h else None
    part = _lane_figures(lid, lab, profit, chosen, nl, keep=~late) if late is not None else None
    out = []
    for i in sorted(range(nl), key=lambda i: -whole["rows"][i])[:LANES_MAX]:
        e = {"lane": L.labels[i], "label": _lane_name(L.labels[i]), **_lane_entry(whole, i)}
        if part is not None:
            s = e["settled"] = _lane_entry(part, i)
            e["unsettled"] = {"rows": e["rows"] - s["rows"], "labelled": e["labelled"] - s["labelled"],
                              "chosen": e["chosen"] - s["chosen"] if chosen is not None else None}
        out.append(e)
    bid, tvals, exact = _t_buckets(t, lo, hi)
    nb = len(tvals)
    ok = bid >= 0
    m = np.bincount(cls[ok].astype("int64") * nb + bid[ok], minlength=6 * nb).reshape(6, nb)
    series = {"x": "T", "t": [_g10(v) for v in tvals], "exact": exact,
              "parts": [{"cls": c, "rows": m[j].tolist()} for j, c in enumerate(CLASSES)]}
    res = {"per": per, "dims": dims, "lanes": out, "series": series, "units": int(n), "lanes_total": nl,
           "chosen_recorded": chosen is not None, "filters_skipped": ctx.skipped_filters(src)}
    if late is not None:
        s_units, u_units = int((~late).sum()), int(late.sum())
        res["settled"] = {"units": s_units, "labelled": int((lab & ~late).sum())}
        res["unsettled"] = {"h": h, "units": u_units, "labelled": int((lab & late).sum()),
                            "chosen": int((chosen & late).sum()) if chosen is not None else None,
                            "first_T": float(t[late].min()) if u_units else None}
    return res


def _lane_figures(lid: np.ndarray, lab: np.ndarray, profit: np.ndarray, chosen: np.ndarray | None, nl: int,
                  keep: np.ndarray | None = None) -> dict:
    if keep is not None:
        lab = lab & keep
        chosen = chosen & keep if chosen is not None else None
    li, lp = lid[lab], profit[lab]
    return {"rows": np.bincount(lid if keep is None else lid[keep], minlength=nl),
            "labn": np.bincount(li, minlength=nl), "psum": np.bincount(li, weights=lp, minlength=nl),
            "pos": np.bincount(lid[lab & (profit > 0)], minlength=nl),
            "chn": np.bincount(lid[chosen], minlength=nl) if chosen is not None else None,
            "med": _group_quantiles(li, lp, nl, (0.5,))[0]}


def _lane_entry(f: dict, i: int) -> dict:
    """One lane's figures from _lane_figures' arrays."""
    ln = int(f["labn"][i])
    return {"rows": int(f["rows"][i]), "labelled": ln, "profit_sum": _g10(f["psum"][i]) if ln else None,
            "profit_mean": _g10(f["psum"][i] / ln) if ln else None, "profit_p50": f["med"][i],
            "pos_share": _share(int(f["pos"][i]), ln) if ln else None,
            "chosen": int(f["chn"][i]) if f["chn"] is not None else None}


def t_lanes(ctx: Ctx) -> dict:
    """Sales lanes (the tape split by sale_source × sale_method, or `by`) and outcome lanes (the menus history split by label_source × label_method, per deal by default)."""
    lo, hi = ctx.lohi()
    part = ctx.choice_p("part", ("both", "sales", "labels"), "both")
    return {"sales": _lanes_sales(ctx, lo, hi) if part in ("both", "sales") else None,
            "labels": _lanes_labels(ctx, lo, hi) if part in ("both", "labels") else None,
            "filters": [" ".join(x for x in (c, o, str(v) if v is not None else "") if x) for c, o, v
                        in ctx.filters_raw]}



def _key_rows(ctx: Ctx, base: Scope | None, key: str, most: int, *, contract_first: bool = False) -> dict | None:
    """A key's rows in one table ({columns, kinds, rows, total}): the base scope narrowed to `key` (rule 8 text)."""
    if base is None or "key" not in base.src.names:
        return None
    src = base.src
    sc = ctx.refine(base, [Flt(src, "key", "eq", key)])
    cols, _ = _out_cols(ctx, src, name="__none__", cap=10_000, contract_first=contract_first)
    page = _page(ctx, src, cols, _first_positions(sc, most), int(ctx.lim["out_bytes"]) // 4)
    return {**page, "total": sc.n}


def _cand_cols(src: Src) -> list[str]:
    out = []
    for c in src.names:
        if c in ID_COLS or c in p34.LABEL_COLS or c in p34.SALE_COLS or c in p34.CONTRACT_MENU_COLS or \
                _URLISH.search(c):
            continue
        k = src.kind(c)
        if k == "text" or (_integer_col(src, c) and k == "num" and _ID_NAME.search(c)):
            out.append(c)
    return out[:CANDIDATE_COLS]


def _value_of(page: dict | None, c: str) -> Any:
    if not page or not page["rows"] or c not in page["columns"]:
        return None
    v = page["rows"][0][page["columns"].index(c)]
    return None if v is None or (isinstance(v, float) and math.isnan(v)) or v == "" else v


def _eq(src: Src, c: str, v: Any) -> Flt:
    return Flt(src, c, "eq", v if src.kind(c) == "num" else str(v))


def _last_texts(sc: Scope, c: str, most: int) -> list[str]:
    """The distinct texts of column `c` over the scope's last `most` rows (an item group's newest keys)."""
    if not sc.n:
        return []
    gpos = sc.gpos(np.arange(max(0, sc.n - most), sc.n, dtype="int64"))
    vals = _as_text(sc.src.take(c, gpos)).to_pylist()
    sc.src.drop()
    return [k for k in dict.fromkeys(vals) if k]


def _group_rank(e: dict) -> tuple:
    pt = e["per_t"]
    if pt > CATEGORY_PER_T:
        return (2, 0, pt, -e["t_count"], e["keys"], e["table"] != "catalog")
    return (0 if pt <= ITEM_PER_T else 1, 0 if e["identity"] else 1, -e["t_count"], pt, e["keys"],
            e["table"] != "catalog")


def t_item(ctx: Ctx) -> dict:
    key = str(ctx.p.get("key") or "").strip()
    if not key:
        raise BadParam("Choose a key")
    men = ctx.src("menus", need=False)
    cat = ctx.src("catalog", need=False)
    sales = ctx.src("sales", need=False)
    tsrc, trows, tname = ctx.task_src()
    most = min(500, int(ctx.lim["rows_max"]))
    hist = ctx.scope(men, "history", [], with_cls="profit" in men.names) if men is not None and men.has("T", "menu") \
        else (ctx.scope(men, "all", []) if men is not None else None)
    call = ctx.scope(cat, "all", []) if cat is not None and "key" in cat.names else None
    out: dict = {"key": key, "task_source": tname}
    c_rows = _key_rows(ctx, call, key, 5)
    out["catalog"] = c_rows if c_rows and c_rows["rows"] else None
    out["menus"] = _key_rows(ctx, hist, key, most, contract_first=True)
    tbase = ctx.scope(tsrc, trows, []) if tsrc is not None and "key" in tsrc.names else None
    out["current"] = _key_rows(ctx, tbase, key, most, contract_first=True)
    sbase = ctx.scope(sales, "all", []) if sales is not None and "key" in sales.names else None
    out["sales"] = _key_rows(ctx, sbase, key, most)
    cands = []
    if hist is not None and men.has("T", "key"):
        for c in _cand_cols(men):
            ctx.tick()
            v = _value_of(out["menus"], c)
            if v is None:
                continue
            sc = ctx.refine(hist, [_eq(men, c, v)])
            if sc.n < 2:
                continue
            kh = sc.apply("key", _hash)
            tt = sc.floats("T")
            men.drop()
            nt = len(np.unique(tt[np.isfinite(tt)]))
            if nt >= 2:
                nk = int(len(np.unique(kh)))
                cands.append({"column": c, "table": "menus", "value": v, "keys": nk, "t_count": nt, "rows": sc.n,
                              "per_t": nk / nt})
    if call is not None and hist is not None and out["catalog"] and men.has("T", "key"):
        sets = {}
        for c in _cand_cols(cat):
            ctx.tick()
            v = _value_of(out["catalog"], c)
            if v is None:
                continue
            sc = ctx.refine(call, [_eq(cat, c, v)])
            if sc.n < 2:
                continue
            nk = int(len(np.unique(sc.apply("key", _hash))))
            if nk >= 2:
                sets[c] = (v, _last_texts(sc, "key", KEYS_GROUP_MAX), nk)
            cat.drop()
        if sets:
            union = list(dict.fromkeys(k for _, ks, _ in sets.values() for k in ks))
            sc = ctx.refine(hist, [FltIn(men, "key", union)])
            kt = sc.apply("key", lambda a: np.asarray(_as_text(a).to_pylist(), dtype=object))
            tt = sc.floats("T")
            men.drop()
            frame = pd.DataFrame({"k": kt, "t": tt})
            for c, (v, ks, nk) in sets.items():
                sub = frame[frame["k"].isin(ks)]
                nt = int(sub["t"].dropna().nunique())
                if nt >= 2:
                    cands.append({"column": c, "table": "catalog", "value": v, "keys": nk, "t_count": nt,
                                  "rows": int(len(sub)), "key_count_capped": nk > KEYS_GROUP_MAX,
                                  "per_t": int(sub["k"].nunique()) / nt})
    for e in cands:
        e["category"] = e["per_t"] > CATEGORY_PER_T
        e["identity"] = bool(_IDENTITY.search(e["column"])) and not e["category"]
    cands.sort(key=_group_rank)
    for i, e in enumerate(cands):
        e["default"] = i == 0 and not e["category"]
        e["per_t"] = _g6(e["per_t"])
    out["groups"] = cands[:12]
    group = str(ctx.p.get("group") or "")
    out["group"] = None
    if group:
        gt = str(ctx.p.get("group_table") or "")
        cand = next((e for e in cands if e["column"] == group and (not gt or e["table"] == gt)), None)
        if cand is None:
            pool = (cat if gt != "menus" else None, men if gt != "catalog" else None)
            if not any(s is not None and group in s.names for s in pool):
                raise BadParam(f"No column {group} in {gt or 'catalog or menus'}")
            out["group"] = {"column": group, "table": gt or None, "value": None, "keys": 0, "points": [],
                            "sales": [], "key_count_capped": False, "none": "no_group"}
        else:
            out["group"] = _group_history(ctx, hist, call, sbase, cand)
    return out


def _group_history(ctx: Ctx, hist: Scope, call: Scope | None, sbase: Scope | None, cand: dict) -> dict:
    men = hist.src
    c, v = cand["column"], cand["value"]
    capped = False
    if cand["table"] == "menus":
        sc = ctx.refine(hist, [_eq(men, c, v)])
        keys = _last_texts(sc, "key", 200_000)
    else:
        cat = call.src
        csc = ctx.refine(call, [_eq(cat, c, v)])
        keys = _last_texts(csc, "key", KEYS_GROUP_MAX)
        capped = csc.n > KEYS_GROUP_MAX
        sc = ctx.refine(hist, [FltIn(men, "key", keys)])
    T = sc.floats("T")
    cost = sc.floats("unit_cost") if "unit_cost" in men.names else np.full(sc.n, np.nan)
    price = sc.floats("unit_price") if "unit_price" in men.names else np.full(sc.n, np.nan)
    men.drop()
    d = ctx.deals(sc)
    pts = []
    if d is not None and len(d["first"]):
        dt = T[d["first"]]
        lab = d["cls"] < NONE
        f = pd.DataFrame({"T": dt, "menu": d["menu"], "lab": lab, "p": np.where(lab, d["oprofit"], np.nan),
                          "ch": d["chosen"] if d["chosen"] is not None else np.zeros(len(dt), bool)})
        g = f.groupby("T", sort=True)
        rg = pd.DataFrame({"T": T, "c": cost, "pr": price}).groupby("T", sort=True)
        agg = pd.DataFrame({"deals": g.size(), "menus": g["menu"].nunique(), "labelled": g["lab"].sum(),
                            "psum": g["p"].sum(min_count=1), "pmean": g["p"].mean(), "chosen": g["ch"].sum(),
                            "first_menu": g["menu"].first(), "cmin": rg["c"].min(), "cmean": rg["c"].mean(),
                            "prmean": rg["pr"].mean()}).tail(DRIFT_MAX)
        for t_, r in agg.iterrows():
            nm = int(r["menus"]) if r["menus"] == r["menus"] else 0
            pts.append({"T": _raw(t_, False), "menus": nm,
                        "menu": ctx.mcodes.labels[int(r["first_menu"])] if nm == 1 else None,
                        "deals": int(r["deals"]) if r["deals"] == r["deals"] else 0,
                        "cost_min": _raw(r["cmin"], False), "cost_mean": _g10(r["cmean"]),
                        "price_mean": _g10(r["prmean"]),
                        "chosen": int(r["chosen"]) if d["chosen"] is not None and r["chosen"] == r["chosen"] else None,
                        "labelled": int(r["labelled"]) if r["labelled"] == r["labelled"] else 0,
                        "profit_sum": _g10(r["psum"]), "profit_mean": _g10(r["pmean"])})
    sales_pts = []
    if sbase is not None and keys and "T" in sbase.src.names:
        sales = sbase.src
        ssc = ctx.refine(sbase, [FltIn(sales, "key", keys)])
        if ssc.n:
            st = ssc.floats("T")
            q = ssc.floats("qty") if "qty" in sales.names else np.full(ssc.n, np.nan)
            pr = ssc.floats("price") if "price" in sales.names else np.full(ssc.n, np.nan)
            sales.drop()
            sf = pd.DataFrame({"T": st, "u": q, "r": np.where(np.isfinite(q) & np.isfinite(pr), q * pr, np.nan)})
            sg = sf.groupby("T", sort=True).agg(units=("u", "sum"), revenue=("r", lambda s: s.sum(min_count=1)))
            for t_, r in sg.tail(DRIFT_MAX).iterrows():
                sales_pts.append({"T": _raw(t_, False), "units": _g10(r["units"]), "revenue": _g10(r["revenue"])})
    return {"column": c, "table": cand["table"], "value": v, "keys": cand["keys"], "keys_used": len(keys),
            "points": pts, "sales": sales_pts, "key_count_capped": capped or bool(cand.get("key_count_capped")),
            "rows": sc.n, "chosen_recorded": d is not None and d["chosen"] is not None}


def _title_col(src: Src) -> str | None:
    return next((c for c in src.names if c != "key" and src.kind(c) == "text" and _TITLE.search(c)), None)


def t_keys(ctx: Ctx) -> dict:
    q = str(ctx.p.get("q") or "").strip()
    limit = ctx.int_p("limit", 20, 1, 50)
    source = ctx.choice_p("source", ("menus", "catalog", "both"), "menus")
    men = ctx.src("menus", need=False)
    cat = ctx.src("catalog", need=False)
    items: list = []
    seen: set = set()
    more = False
    if not q:
        if men is None or not men.has("key", "T", "menu"):
            return {"items": [], "more": False, "q": q}
        r = ctx.rank(men)
        if not len(r["order"]):
            return {"items": [], "more": False, "q": q}
        newest = ctx.mcodes.labels[int(r["order"][0])]
        sc = ctx.scope(men, "history", [Flt(men, "menu", "eq", newest)])
        gpos = _first_positions(sc, sc.n)
        ks = _as_text(men.take("key", gpos)).to_pylist()
        tt = _floats(men.take("T", gpos))
        men.drop()
        for k, t in zip(ks, tt.tolist()):
            if k is None or k in seen:
                continue
            seen.add(k)
            if len(items) >= limit:
                more = True
                break
            items.append({"key": k, "title": None, "menu": newest, "T": _raw(t, False), "source": "menus"})
    else:
        if source in ("catalog", "both") and cat is not None and "key" in cat.names:
            if len(q) < 2:
                raise BadParam("Type at least 2 characters to search the catalog")
            tcols = ["key"] + [c for c in cat.names if c != "key" and cat.kind(c) == "text" and _TITLE.search(c)]
            title = _title_col(cat)
            for g in range(cat.ng):
                ctx.tick()
                hit = np.zeros(int(cat.sizes[g]), dtype=bool)
                for c in tcols:
                    hit |= pc.fill_null(pc.match_substring(_as_text(cat.col(g, c)), q, ignore_case=True),
                                        False).to_numpy(zero_copy_only=False).astype(bool)
                idx = np.flatnonzero(hit)[:20 * (limit + 1)]
                if not len(idx):
                    continue
                ks = _as_text(cat.col(g, "key").take(pa.array(idx))).to_pylist()
                ts = _as_text(cat.col(g, title).take(pa.array(idx))).to_pylist() if title else [None] * len(idx)
                for k, t in zip(ks, ts):
                    if k is None or k in seen:
                        continue
                    if len(items) >= limit:
                        more = True
                        break
                    seen.add(k)
                    items.append({"key": k, "title": _cut(t, TOP_CHARS), "menu": None, "T": None,
                                  "source": "catalog"})
                if more:
                    break
            cat.drop()
        if source in ("menus", "both") and not more and men is not None and "key" in men.names:
            if len(q) < 3:
                raise BadParam("Type at least 3 characters to search the keys of the menus")
            found: dict = {}
            for g in range(men.ng):
                ctx.tick()
                kt = _as_text(men.col(g, "key"))
                hit = np.flatnonzero(pc.fill_null(pc.match_substring(kt, q, ignore_case=True), False)
                                     .to_numpy(zero_copy_only=False))
                for lo in range(0, len(hit), 1000):
                    part = hit[lo:lo + 1000]
                    for j, k in zip(part.tolist(), kt.take(pa.array(part)).to_pylist()):
                        if k is None or k in seen or k in found:
                            continue
                        found[k] = int(men.starts[g] + j)
                        if len(found) + len(items) > limit:
                            break
                    if len(found) + len(items) > limit:
                        break
                if len(found) + len(items) > limit:
                    break
            men.drop()
            if found:
                ks = list(found)
                gpos = np.array([found[k] for k in ks], dtype="int64")
                mt = _as_text(men.take("menu", gpos)).to_pylist() if "menu" in men.names else [None] * len(ks)
                tt = _floats(men.take("T", gpos)).tolist() if "T" in men.names else [None] * len(ks)
                men.drop()
                for k, m_, t in zip(ks, mt, tt):
                    if len(items) >= limit:
                        more = True
                        break
                    items.append({"key": k, "title": None, "menu": m_, "T": _raw(t, False), "source": "menus"})
    need = [e for e in items if e["title"] is None]
    if need and cat is not None and "key" in cat.names:
        title = _title_col(cat)
        if title:
            sc = ctx.scope(cat, "all", [FltIn(cat, "key", [e["key"] for e in need])])
            gpos = _first_positions(sc, sc.n)
            look = dict(zip(_as_text(cat.take("key", gpos)).to_pylist(), _as_text(cat.take(title, gpos)).to_pylist()))
            cat.drop()
            for e in need:
                e["title"] = _cut(look.get(e["key"]), TOP_CHARS)
    return {"items": items, "more": more, "q": q, "source": source}



def _n(v: Any, one: str | None = None, many: str | None = None) -> str:
    n = int(v)
    if one is None:
        return f"{n:,}"
    return f"{n:,} {one if n == 1 else (many if many is not None else one + 's')}"


def _w(v: Any, one: str, many: str) -> str:
    return one if int(v) == 1 else many


def _check(cid: str, label: str, state: str, n: Any, text: str, examples: list | None = None,
           rows: dict | None = None, ex_rows: list | None = None) -> dict:
    """One check."""
    ex = list(examples or [])[:20]
    er = list(ex_rows or [])[:len(ex)]
    er += [None] * (len(ex) - len(er))
    return {"id": cid, "label": label, "state": state, "n": n, "text": text, "examples": ex,
            "example_rows": [_rows_q(r) for r in er], "rows_api": _rows_q(rows)}


def _rows_q(rows: dict | None) -> str | None:
    if not rows:
        return None
    q = [("table", rows.get("table", "menus")), ("rows", rows.get("rows", "all"))]
    q += [("f", f) for f in rows.get("f", [])]
    return urlencode(q)


def _eqf(c: str, v: Any) -> str:
    """The filter that finds a cell again: c:eq:v (v as rule-8 text, which every filter reads back), c:null for a blank."""
    return f"{c}:null" if v is None or v == "" else f"{c}:eq:{v}"


def _cells_at(src: Src, gpos: list, cols: tuple) -> list[tuple]:
    if not gpos:
        return []
    gp = np.array(gpos[:20], dtype="int64")

    def texts(c: str) -> list:
        a = _plain(src.take(c, gp))
        return _inf_cells(a, _as_text(a).to_pylist())
    vals = [(texts(c) if c in src.names else [None] * len(gp)) for c in cols]
    src.drop()
    return list(zip(*vals))


def _ex_words(cols: tuple, r: tuple) -> str:
    return " · ".join(f"{c} {v}" for c, v in zip(cols, r) if v is not None)


def _examples(src: Src, gpos: list, cols: tuple = ("menu", "key", "qty"), *, table: str = "menus",
              rows: str = "all", find: tuple | None = None) -> tuple[list, list]:
    texts, fl = [], []
    for r in _cells_at(src, gpos, cols):
        w = _ex_words(cols, r)
        if not w or w in texts:
            continue
        d = dict(zip(cols, r))
        texts.append(w)
        fl.append({"table": table, "rows": rows, "f": [_eqf(c, d.get(c)) for c in (find or cols) if c in src.names]})
    return texts, fl


def t_checks(ctx: Ctx) -> dict:
    men = ctx.src("menus", need=False)
    cur = ctx.src("current_menu", need=False)
    sales = ctx.src("sales", need=False)
    checks: list = []
    na = "na"
    if men is None or not men.has("key", "menu", "T"):
        why = "There is no menus table yet" if men is None else "menus lacks key, menu or T"
        for cid, label in (("duplicates", "Duplicate option rows"), ("key_menus", "One menu per key and T"),
                           ("task_rule", "Task rows are T = 0 and menu = 0"), ("one_chosen", "One chosen option per deal"),
                           ("chosen_available", "Chosen options are available"), ("task_profit", "No outcome on task rows"),
                           ("qty", "Quantities are positive"), ("menu_size", "At least 100 deals per menu"),
                           ("zero_fill", "Blank outcomes stay blank")):
            checks.append(_check(cid, label, na, None, why))
    else:
        checks += _menus_checks(ctx, men, cur)
    checks += _column_checks(ctx, men, cur)
    checks += _sales_checks(ctx, sales, men)
    ctx.scanned += sum(s.rows for s in (men, cur, sales) if s is not None)
    return {"checks": checks, "tables": {k: (s.rows if s is not None else None) for k, s in
                                          (("menus", men), ("current_menu", cur), ("sales", sales))}}


def _menus_checks(ctx: Ctx, men: Src, cur: Src | None) -> list:
    has = {c: c in men.names for c in ("qty", "profit", "historically_chosen", "historically_available",
                                       "label_source")}
    codes = ctx.mcodes
    h3, deals, chosen_deals, lab_deals = [], [], [], []
    items: list = []
    chosen_items: list = []
    bad_task = 0
    kinds = np.zeros(3, dtype="int64")
    bad_task_ex: list = []
    unavail = task_profit = qty_bad = 0
    unavail_ex: list = []
    qty_ex: list = []
    tp_ex: list = []
    zl = np.zeros(0, dtype="int64")
    zz = np.zeros(0, dtype="int64")
    for g in range(men.ng):
        ctx.tick()
        mc = codes.encode(men.col(g, "menu"))
        kh = _hash(men.col(g, "key"))
        t = _floats(men.col(g, "T"))
        task = _task_mask(men, g)
        hist = ~task
        mz = mc == codes.ids.get("0", -2)
        tpos = t > 0
        xor = ((t == 0) ^ mz) | tpos
        if xor.any():
            bad_task += int(xor.sum())
            kinds += np.array([tpos.sum(), ((t == 0) & ~mz).sum(), (mz & (t != 0) & ~tpos).sum()], dtype="int64")
            if len(bad_task_ex) < 20:
                bad_task_ex += (men.starts[g] + np.flatnonzero(xor)[:20 - len(bad_task_ex)]).tolist()
        dh = kh ^ (mc.astype("uint64") * GOLD)
        q = _floats(men.col(g, "qty")) if has["qty"] else np.full(len(t), np.nan)
        h3.append(dh ^ (pd.util.hash_array(q) * GOLD))
        hd = dh[hist]
        _, first = np.unique(hd, return_index=True)
        deals.append((hd[first], kh[hist][first], mc[hist][first]))
        if has["qty"]:
            qb = q <= 0
            qty_bad += int(qb.sum())
            if len(qty_ex) < 20 and qb.any():
                qty_ex += (men.starts[g] + np.flatnonzero(qb)[:20 - len(qty_ex)]).tolist()
        ch = _truthy(men.col(g, "historically_chosen")) if has["historically_chosen"] else None
        if has["profit"]:
            p = _floats(men.col(g, "profit"))
            pr = ~np.isnan(p)
            tpm = pr & task
            task_profit += int(tpm.sum())
            if len(tp_ex) < 20 and tpm.any():
                tp_ex += (men.starts[g] + np.flatnonzero(tpm)[:20 - len(tp_ex)]).tolist()
            lab_deals.append(np.unique(dh[hist & pr]))
            nt = hist & pr if ch is None else (hist & pr & ~ch)
            nc = len(codes.labels)
            zl = _grow(zl, nc) + np.bincount(mc[nt], minlength=nc)
            zz = _grow(zz, nc) + np.bincount(mc[nt & (p == 0)], minlength=nc)
        if ch is not None:
            chosen_deals.append(dh[hist & ch])
            if has["historically_available"]:
                ua = ch & ~_avail(men.col(g, "historically_available"))
                unavail += int(ua.sum())
                if len(unavail_ex) < 20 and ua.any():
                    unavail_ex += (men.starts[g] + np.flatnonzero(ua)[:20 - len(unavail_ex)]).tolist()
        lt = hist & np.isfinite(t) & (kh != NULLH)
        kt = kh[lt] ^ (pd.util.hash_array(t[lt]) * GOLD)
        ktm = kt ^ ((mc[lt].astype("uint64") + np.uint64(1)) * GOLD2)
        u, ix = np.unique(ktm, return_index=True)
        items.append((u, kt[ix], kh[lt][ix]))
        if ch is not None and ch[lt].any():
            u, ix = np.unique(ktm[ch[lt]], return_index=True)
            chosen_items.append((u, kt[ch[lt]][ix]))
        del lt, kt, ktm, u, ix
    men.drop()
    out = []
    allh = np.concatenate(h3) if h3 else np.zeros(0, dtype="uint64")
    allh.sort()
    same = allh[1:] == allh[:-1]
    dup = int(same.sum())
    bad = np.unique(allh[1:][same])[:20]
    del allh, same
    first_rows: list = []
    for g, part in enumerate(h3):
        if len(first_rows) >= 20 or not len(bad):
            break
        hit = np.flatnonzero(np.isin(part, bad))
        first_rows += (men.starts[g] + hit[:20 - len(first_rows)]).tolist()
    dup_ex, dup_rows = _examples(men, first_rows)
    del h3
    out.append(_check("duplicates", "Duplicate option rows", "fail" if dup else "ok", dup,
                      f"{_n(dup, 'row repeats', 'rows repeat')} another row's menu, key and qty — P34 would count "
                      f"{_w(dup, 'that option', 'those options')} twice" if dup else
                      "No two rows share a menu, a key and a qty.", dup_ex, dup_rows[0] if dup_rows else None,
                      dup_rows))
    dh_all = np.concatenate([x[0] for x in deals]) if deals else np.zeros(0, dtype="uint64")
    _, first = np.unique(dh_all, return_index=True)
    md = np.concatenate([x[2] for x in deals])[first] if deals else np.zeros(0, dtype="int64")
    all_deals = dh_all[first]
    del dh_all, first, deals
    ktm = np.concatenate([x[0] for x in items]) if items else np.zeros(0, dtype="uint64")
    _, first = np.unique(ktm, return_index=True)
    kt = np.concatenate([x[1] for x in items])[first] if items else np.zeros(0, dtype="uint64")
    kk = np.concatenate([x[2] for x in items])[first] if items else np.zeros(0, dtype="uint64")
    del ktm, first, items
    ktu, ktc = np.unique(kt, return_counts=True)
    pooled_kt = ktu[ktc > 1]
    clash_kt = np.zeros(0, dtype="uint64")
    if chosen_items:
        cm = np.concatenate([x[0] for x in chosen_items])
        _, first = np.unique(cm, return_index=True)
        cu, cc = np.unique(np.concatenate([x[1] for x in chosen_items])[first], return_counts=True)
        clash_kt = cu[cc > 1]
        del cm, first, cu, cc
    del chosen_items
    pooled_kt = np.setdiff1d(pooled_kt, clash_kt, assume_unique=True)
    _, first = np.unique(kt, return_index=True)
    recurring = int((np.unique(kk[first], return_counts=True)[1] > 1).sum())
    del kt, kk, ktu, ktc, first
    clash, pooled = len(clash_kt), len(pooled_kt)
    km: dict = {}
    bad = clash_kt[:20] if clash else pooled_kt[:20]
    if len(bad):
        for g in range(men.ng):
            ctx.tick()
            kh = _hash(men.col(g, "key"))
            t = _floats(men.col(g, "T"))
            lt = np.isfinite(t) & (kh != NULLH) & ~_task_mask(men, g)
            kt = np.full(len(kh), NULLH)
            kt[lt] = kh[lt] ^ (pd.util.hash_array(t[lt]) * GOLD)
            hit = np.flatnonzero(lt & np.isin(kt, bad))
            if len(hit):
                at = pa.array(hit)
                for h_, k, tt, m in zip(kt[hit].tolist(), _as_text(men.col(g, "key").take(at)).to_pylist(),
                                        _as_text(men.col(g, "T").take(at)).to_pylist(),
                                        _as_text(men.col(g, "menu").take(at)).to_pylist()):
                    e = km.setdefault(h_, [k, tt, []])
                    if m not in e[2]:
                        e[2].append(m)
        men.drop()
    km_ex = [f"key {k} · T {tt} · menus {', '.join(str(m) for m in sorted(ms, key=_key_order)[:6])}"
             f"{' …' if len(ms) > 6 else ''}" for k, tt, ms in km.values()]
    km_rows = [{"table": "menus", "rows": "history", "f": [_eqf("key", k), _eqf("T", tt)]}
               for k, tt, _ in km.values()]
    if clash:
        text = (f"{_n(clash, 'key carries', 'keys carry')} a historically_chosen row in more than one menu on the "
                "same T — a key on one date is one order, and P34 refuses two choices for it: flag the option the "
                "business took in one of those menus, or make them one menu"
                + (f"; {_n(pooled, 'more key is', 'more keys are')} offered in several menus on one T (pooled)"
                   if pooled else ""))
    elif pooled:
        text = (f"{_n(pooled, 'key is', 'keys are')} offered in more than one menu on the same T — a key on one "
                "date is one order: P34 pools those menus' rows into it")
    else:
        text = "Every historical key sits in one menu per T."
    if recurring and not clash:
        text += (f"{'.' if pooled else ''} {_n(recurring, 'key sits', 'keys sit')} in historical menus at several "
                 "T: each (key, T) is a line item of its own, with its own window of the key's one Sales tape.")
    out.append(_check("key_menus", "One menu per key and T", "fail" if clash else "warn" if pooled else "ok",
                      clash or pooled, text, km_ex, km_rows[0] if km_rows else None, km_rows))
    tr_ex, tr_rows = _examples(men, bad_task_ex, ("menu", "key", "T", "qty"), find=("menu", "key", "qty"))
    kind_f = (["T:gt:0"], ["T:eq:0", "menu:ne:0"], ["menu:eq:0", "T:ne:0"])
    kind_w = ("with T > 0", "with T = 0 but a menu other than 0", "with menu 0 but T other than 0")
    big = int(np.argmax(kinds))
    several = int((kinds > 0).sum()) > 1
    parts = [f"{_n(kinds[i])} {kind_w[i]}" + (", which the rows link shows" if several and i == big else "")
             for i in range(3) if kinds[i]]
    out.append(_check("task_rule", "Task rows are T = 0 and menu = 0", "fail" if bad_task else "ok", bad_task,
                      f"{_n(bad_task, 'row breaks', 'rows break')} the rule that the task rows have both T = 0 and "
                      f"menu = 0 and the history T < 0 ({'; '.join(parts)})" if bad_task else
                      "Every row with T = 0 has menu = 0 and the other way round, and no T is positive.",
                      tr_ex, {"table": "menus", "rows": "all", "f": kind_f[big]} if bad_task else None, tr_rows))
    if has["historically_chosen"]:
        cd = np.concatenate(chosen_deals) if chosen_deals else np.zeros(0, dtype="uint64")
        cu, cc = np.unique(cd, return_counts=True)
        many = int((cc > 1).sum())
        found: dict = {}
        if many:
            badc = cu[cc > 1][:20]
            for g in range(men.ng):
                ctx.tick()
                mc = codes.encode(men.col(g, "menu"))
                dh = _hash(men.col(g, "key")) ^ (mc.astype("uint64") * GOLD)
                hit = np.flatnonzero(np.isin(dh, badc) & _truthy(men.col(g, "historically_chosen"))
                                     & ~_task_mask(men, g))
                if len(hit):
                    at = pa.array(hit)
                    ms = _as_text(men.col(g, "menu").take(at)).to_pylist()
                    ks = _as_text(men.col(g, "key").take(at)).to_pylist()
                    qs = _as_text(men.col(g, "qty").take(at)).to_pylist() if has["qty"] else [None] * len(hit)
                    for h_, m, k, q_ in zip(dh[hit].tolist(), ms, ks, qs):
                        e = found.setdefault(h_, [m, k, []])
                        if q_ is not None:
                            e[2].append(q_)
            men.drop()
        oc_ex = [_ex_words(("menu", "key"), (m, k)) + (f" · chosen qty {', '.join(qs)}" if qs else "")
                 for m, k, qs in found.values()]
        oc_rows = [{"table": "menus", "rows": "history", "f": [_eqf("menu", m), _eqf("key", k)]}
                   for m, k, _ in found.values()]
        out.append(_check("one_chosen", "One chosen option per deal", "fail" if many else "ok", many,
                          f"{_n(many, 'deal has', 'deals have')} more than one option marked historically_chosen — "
                          "a deal is taken "
                          "at one quantity" if many else "No deal has two chosen options.",
                          oc_ex, oc_rows[0] if oc_rows else None, oc_rows))
        if has["historically_available"]:
            ua_ex, ua_rows = _examples(men, unavail_ex)
            out.append(_check("chosen_available", "Chosen options are available", "fail" if unavail else "ok",
                              unavail, f"{_n(unavail, 'chosen row is', 'chosen rows are')} marked unavailable "
                              "(historically_available = 0)" if unavail else "Every chosen option was available.",
                              ua_ex,
                              {"table": "menus", "rows": "history",
                               "f": ["historically_chosen:eq:1", "historically_available:eq:0"]} if unavail else None,
                              ua_rows))
        else:
            out.append(_check("chosen_available", "Chosen options are available", "na", None,
                              "historically_available is not recorded."))
    else:
        out.append(_check("one_chosen", "One chosen option per deal", "na", None,
                          "historically_chosen is not recorded."))
        out.append(_check("chosen_available", "Chosen options are available", "na", None,
                          "historically_chosen is not recorded."))
    cur_profit = 0
    cur_ex: list = []
    if cur is not None and "profit" in cur.names:
        for g in range(cur.ng):
            m_ = ~np.isnan(_floats(cur.col(g, "profit")))
            cur_profit += int(m_.sum())
            if len(cur_ex) < 20 and m_.any():
                cur_ex += (cur.starts[g] + np.flatnonzero(m_)[:20 - len(cur_ex)]).tolist()
        cur.drop()
    tp = task_profit + cur_profit
    t_cur, r_cur = _examples(cur, cur_ex, ("key", "qty"), table="current_menu") if cur_ex else ([], [])
    t_men, r_men = _examples(men, tp_ex, ("key", "qty"), rows="task") if tp_ex else ([], [])
    if t_cur and t_men:
        t_cur, t_men = [f"current_menu · {x}" for x in t_cur], [f"menus · {x}" for x in t_men]
    out.append(_check("task_profit", "No outcome on task rows", "fail" if tp else "ok", tp,
                      f"{_n(tp, 'task row carries', 'task rows carry')} a profit — the task's outcomes are what P34 "
                      "predicts, they cannot be "
                      "known yet" if tp else "No task row carries a profit.", t_cur + t_men,
                      ({"table": "current_menu", "rows": "all", "f": ["profit:notnull"]} if cur_profit else
                       {"table": "menus", "rows": "task", "f": ["profit:notnull"]}) if tp else None, r_cur + r_men))
    if has["qty"]:
        q_ex, q_rows = _examples(men, qty_ex)
        out.append(_check("qty", "Quantities are positive", "fail" if qty_bad else "ok", qty_bad,
                          f"{_n(qty_bad, 'row has', 'rows have')} a qty of 0 or less" if qty_bad else
                          "Every qty is positive.",
                          q_ex, {"table": "menus", "rows": "all", "f": ["qty:le:0"]} if qty_bad else None, q_rows))
    else:
        out.append(_check("qty", "Quantities are positive", "na", None, "menus has no qty column."))
    r = ctx.rank(men)
    nc = len(codes.labels)
    dpm = np.bincount(md.astype("int64"), minlength=nc)
    sizes = dpm[r["order"]] if len(r["order"]) else np.zeros(0, dtype="int64")
    if len(sizes):
        under = int((sizes < 100).sum())
        med = float(np.median(sizes))
        state = "fail" if med < 100 else ("warn" if under else "ok")
        small = [int(i) for i in r["order"][np.argsort(sizes, kind="stable")][:20] if dpm[int(i)] < 100]
        smallest = [f"menu {codes.labels[i]} · {_n(dpm[i], 'deal')}" for i in small]
        s_rows = [{"table": "menus", "rows": "history", "f": [_eqf("menu", codes.labels[i])]} for i in small]
        out.append(_check("menu_size", "At least 100 deals per menu", state, under,
                          f"{_n(under)} of {_n(len(sizes), 'historical menu')} "
                          f"({_share(under, len(sizes)) * 100:.3g}%) "
                          f"{_w(under, 'has', 'have')} fewer than 100 distinct deals; the median menu has "
                          f"{_n(med, 'deal')}" if under else
                          f"Every historical menu has at least 100 distinct deals (median {_n(med)}).", smallest,
                          s_rows[0] if s_rows else None, s_rows))
    else:
        out.append(_check("menu_size", "At least 100 deals per menu", "na", None, "There is no historical menu."))
    if not has["profit"]:
        out.append(_check("zero_fill", "Blank outcomes stay blank", "na", None, "menus has no profit column."))
        return out
    ld = np.unique(np.concatenate(lab_deals)) if lab_deals else np.zeros(0, dtype="uint64")
    lpm = np.bincount(md[np.isin(all_deals, ld)].astype("int64"), minlength=nc)
    hm = r["order"]
    out.append(_zero_fill(men, codes, hm, zl, zz, dpm, lpm, has["historically_chosen"]))
    return out


def _zero_fill(men: Src, codes: Codes, hm: np.ndarray, zl: np.ndarray, zz: np.ndarray, dpm: np.ndarray,
               lpm: np.ndarray, has_ch: bool) -> dict:
    nc = len(codes.labels)
    zl, zz, dpm, lpm = _grow(zl, nc), _grow(zz, nc), _grow(dpm, nc), _grow(lpm, nc)
    Z, L = int(zz[hm].sum()), int(zl[hm].sum())
    cover = lpm / np.maximum(dpm, 1)
    zmen = [int(i) for i in hm if zz[i] >= ZERO_MENU_MIN and zz[i] >= ZERO_MENU_SHARE * zl[i]]
    zglob = bool(L) and Z >= ZERO_MIN and Z >= ZERO_SHARE * L
    flagged = list(zmen)
    if zglob and not flagged:
        flagged = [int(i) for i in hm if zz[i] > 0]
    flagged.sort(key=lambda i: (-int(zz[i]), -float(cover[i])))
    what = "labelled rows not taken" if has_ch else "labelled rows"
    if not flagged:
        return _check("zero_fill", "Blank outcomes stay blank", "ok", 0,
                      f"No sign of blanks filled with 0: {_n(Z)} of {_n(L)} {what} have a profit of exactly 0."
                      if L else "No labelled history row to look at.")
    parts = []
    if zmen:
        parts.append(f"in {_n(len(zmen), 'menu')} most of the {what} have a profit of exactly 0 "
                     f"({_n(Z)} of {_n(L)} such rows in all)")
    elif zglob:
        parts.append(f"{_n(Z)} of {_n(L)} {what} ({Z / L * 100:.3g}%) have a profit of exactly 0")
    said = "; ".join(parts)
    text = (said[:1].upper() + said[1:] +
            " — an outcome nobody knows stays blank, never 0 (0 says the deal was taken and earned nothing): "
            "skills/p34-biased-history.md")
    ex, ex_rows = [], []
    for i in flagged[:20]:
        m = codes.labels[i]
        ex.append(f"menu {m} · {_n(lpm[i])} of {_n(dpm[i], 'deal')} with an outcome" +
                  (f" · {_n(zz[i], 'row')} at profit 0" if zz[i] else ""))
        ex_rows.append({"table": "menus", "rows": "history", "f": [_eqf("menu", m), "profit:eq:0"]} if zz[i] else
                       {"table": "menus", "rows": "labelled", "f": [_eqf("menu", m)]})
    if Z and (zmen or zglob):
        chosen_num = has_ch and men.kind("historically_chosen") in ("num", "bool")
        rows = {"table": "menus", "rows": "history",
                "f": ["profit:eq:0"] + (["historically_chosen:ne:1"] if chosen_num else [])}
    else:
        rows = ex_rows[0]
    return _check("zero_fill", "Blank outcomes stay blank", "warn", len(flagged), text, ex, rows, ex_rows)


def _footer_range(ctx: Ctx, src: Src, c: str) -> tuple | None:
    """A number column's (min, max, blanks) over every row, from the parquet footer — None when a row group has no statistics."""
    md = src.pf.metadata
    i = src._ci.get(c)
    lo = hi = None
    nulls = 0
    for g in range(md.num_row_groups):
        s = md.row_group(g).column(i).statistics if i is not None else None
        if s is None:
            return None
        if not s.has_min_max and (s.null_count or 0) < md.row_group(g).num_rows:
            ctx.tick()
            v = _floats(src.col(g, c))
            src.drop()
            nulls += int(np.isnan(v).sum())
            v = v[~np.isnan(v)]
            if len(v):
                lo = float(v.min()) if lo is None else min(lo, float(v.min()))
                hi = float(v.max()) if hi is None else max(hi, float(v.max()))
            continue
        nulls += s.null_count or 0
        if s.has_min_max:
            try:
                a, b = float(s.min), float(s.max)
            except (TypeError, ValueError):
                return None
            lo = a if lo is None else min(lo, a)
            hi = b if hi is None else max(hi, b)
    return lo, hi, nulls


def _inf_scan(ctx: Ctx, src: Src, c: str) -> tuple[int, int, int, float | None, float | None]:
    """A column whose footer holds ±Inf, read (one column, rare): (+Inf rows, −Inf rows, finite values, the finite min, the finite max)."""
    pos = neg = n = 0
    lo = hi = None
    for g in range(src.ng):
        ctx.tick()
        v = _floats(src.col(g, c))
        pos += int((v == np.inf).sum())
        neg += int((v == -np.inf).sum())
        f = v[np.isfinite(v)]
        n += len(f)
        if len(f):
            lo = float(f.min()) if lo is None else min(lo, float(f.min()))
            hi = float(f.max()) if hi is None else max(hi, float(f.max()))
    src.drop()
    return pos, neg, n, lo, hi


def _column_checks(ctx: Ctx, men: Src | None, cur: Src | None) -> list:
    out = []
    if men is None:
        return [_check("features", "Features vary", "na", None, "There is no menus table yet."),
                _check("finite", "Numbers are finite", "na", None, "There is no menus table yet."),
                _check("text_columns", "Only number features", "na", None, "There is no menus table yet."),
                _check("task_columns", "The same columns on task and history", "na", None,
                       "There is no menus table yet.")]
    feats = _features(men)
    bad, unknown = [], 0
    infs: list = []
    for c in feats:
        fr = _footer_range(ctx, men, c)
        if fr is None:
            unknown += 1
            continue
        lo, hi, nulls = fr
        if lo is not None and (math.isinf(lo) or math.isinf(hi)):
            pos, neg, n, lo, hi = _inf_scan(ctx, men, c)
            infs.append(("menus", c, pos, neg))
            if not n:
                bad.append(f"{c} (no finite value)")
                continue
        if nulls >= men.rows:
            bad.append(f"{c} (all blank)")
        elif lo is not None and lo == hi:
            bad.append(f"{c} (always {lo:g})")
    out.append(_check("features", "Features vary", "warn" if bad else ("na" if not feats else "ok"), len(bad),
                      f"{_n(len(bad))} of {_n(len(feats), 'feature')} {_w(len(bad), 'is', 'are')} blank or constant "
                      f"on every row — {_w(len(bad), 'it tells', 'they tell')} P34 nothing" if bad else
                      ((f"Each of the {_n(len(feats))} features takes more than one value." if len(feats) > 1 else
                        "The one feature takes more than one value.") if feats else "menus has no feature column."),
                      bad))
    looked = len(feats)
    for src, table in ((men, "menus"), (cur, "current_menu")):
        if src is None:
            continue
        cols = [c for c in FINITE_CONTRACT if c in src.names and src.kind(c) in ("num", "bool")]
        cols += _features(src) if table == "current_menu" else []
        looked += len(cols)
        for c in cols:
            fr = _footer_range(ctx, src, c)
            if fr is not None and fr[0] is not None and (math.isinf(fr[0]) or math.isinf(fr[1])):
                pos, neg, _, _, _ = _inf_scan(ctx, src, c)
                infs.append((table, c, pos, neg))
    if infs:
        tot = sum(p + q for _, _, p, q in infs)
        ex = [f"{c}{'' if t == 'menus' else ' (current_menu)'} · " +
              ", ".join(x for x in (f"{_n(p)} +∞" if p else "", f"{_n(q)} −∞" if q else "") if x)
              for t, c, p, q in infs]
        ex_rows = [{"table": t, "rows": "all", "f": [f"{c}:ge:inf" if p else f"{c}:le:-inf"]} for t, c, p, q in infs]
        out.append(_check("finite", "Numbers are finite", "warn", len(infs),
                          f"{_n(len(infs), 'column holds', 'columns hold')} ±∞ ({_n(tot, 'value')} in all) — "
                          "an infinite value is no measurement: the statistics here leave it out (neither a value "
                          "nor a blank) and P34 is sent it as it is; write a blank where a value is unknown",
                          ex, ex_rows[0], ex_rows))
    else:
        out.append(_check("finite", "Numbers are finite", "ok" if looked else "na", 0 if looked else None,
                          "No feature, cost, price or qty holds ±∞." if looked else "menus has no number column."))
    texts = [c for c in men.names if c not in p34.NOT_FEATURES and men.kind(c) not in ("num", "bool")]
    out.append(_check("text_columns", "Only number features", "fail" if texts else "ok", len(texts),
                      f"{_n(len(texts), 'menus column is', 'menus columns are')} not "
                      f"{_w(len(texts), 'a number and not a contract column', 'numbers and not contract columns')} — "
                      "P34 reads every other column as a number feature and refuses the request (422)" if texts else
                      "Every non-contract menus column is a number.", texts))
    if cur is None:
        out.append(_check("task_columns", "The same columns on task and history", "na", None,
                          "The task rows are inside the menus file, so they share its columns."))
    else:
        hist = set(men.names) - p34.NOT_FEATURES
        task = set(cur.names) - p34.NOT_FEATURES
        only_h, only_t = sorted(hist - task), sorted(task - hist)
        n = len(only_h) + len(only_t)
        out.append(_check("task_columns", "The same columns on task and history", "fail" if n else "ok", n,
                          "; ".join(([f"{_n(len(only_h), 'column is', 'columns are')} on the history but not on "
                                      "current_menu"] if only_h else []) +
                                    ([f"{_n(len(only_t), 'column is', 'columns are')} on current_menu but not on "
                                      "the history"] if only_t else []))
                          if n else "current_menu and the history have the same feature columns.",
                          [f"{c} (history only)" for c in only_h] + [f"{c} (task only)" for c in only_t]))
    return out


def _sales_checks(ctx: Ctx, sales: Src | None, men: Src | None) -> list:
    if sales is None or "key" not in sales.names:
        why = "There is no sales table." if sales is None else "sales has no key column."
        return [_check("sales_rows", "Sales are past and positive", "na", None, why),
                _check("sales_fee", "One unit_fee per key", "na", None, why),
                _check("sales_keys", "Sales keys are in the menus", "na", None, why)]
    bad = n_t = n_q = 0
    bad_ex: list = []
    fee_pairs = []
    skeys = []
    for g in range(sales.ng):
        ctx.tick()
        kh = _hash(sales.col(g, "key"))
        skeys.append(np.unique(kh))
        n = len(kh)
        t = _floats(sales.col(g, "T")) if "T" in sales.names else np.full(n, np.nan)
        q = _floats(sales.col(g, "qty")) if "qty" in sales.names else np.full(n, np.nan)
        bt, bq = t > 0, q <= 0
        b = bt | bq
        bad += int(b.sum())
        n_t += int(bt.sum())
        n_q += int(bq.sum())
        if len(bad_ex) < 20 and b.any():
            bad_ex += (sales.starts[g] + np.flatnonzero(b)[:20 - len(bad_ex)]).tolist()
        if "unit_fee" in sales.names:
            fee = _floats(sales.col(g, "unit_fee"))
            ok = ~np.isnan(fee)
            ph = kh[ok] ^ (pd.util.hash_array(fee[ok]) * GOLD)
            _, first = np.unique(ph, return_index=True)
            fee_pairs.append((ph[first], kh[ok][first]))
    sales.drop()
    sr_ex, sr_rows = _examples(sales, bad_ex, ("key", "T", "qty"), table="sales")
    by_t = n_t >= n_q
    both = ""
    if n_t and n_q:
        both = (f" ({_n(n_t)} with T > 0" + (", which the rows link shows" if by_t else "") +
                f"; {_n(n_q)} with a qty of 0 or less" + ("" if by_t else ", which the rows link shows") + ")")
    out = [_check("sales_rows", "Sales are past and positive", "fail" if bad else "ok", bad,
                  f"{_n(bad, 'sales row has', 'sales rows have')} T > 0 or a qty of 0 or less{both}" if bad else
                  "Every sale has T ≤ 0 and a positive qty.", sr_ex,
                  {"table": "sales", "rows": "all", "f": ["T:gt:0" if by_t else "qty:le:0"]} if bad else None,
                  sr_rows)]
    if fee_pairs:
        ph = np.concatenate([x[0] for x in fee_pairs])
        _, first = np.unique(ph, return_index=True)
        fu, kc = np.unique(np.concatenate([x[1] for x in fee_pairs])[first], return_counts=True)
        vary = int((kc > 1).sum())
        fees: dict = {}
        if vary:
            badk = fu[kc > 1][:20]
            for g in range(sales.ng):
                ctx.tick()
                kh = _hash(sales.col(g, "key"))
                hit = np.flatnonzero(np.isin(kh, badk))
                if len(hit):
                    fv = _floats(sales.col(g, "unit_fee"))[hit]
                    ks = _as_text(sales.col(g, "key").take(pa.array(hit))).to_pylist()
                    for h_, k, f in zip(kh[hit].tolist(), ks, fv.tolist()):
                        e = fees.setdefault(h_, [k, []])
                        if f == f and f not in e[1]:
                            e[1].append(f)
            sales.drop()
        fe_ex = [_ex_words(("key",), (k,)) + f" · unit_fee {', '.join(_num_text(f) for f in sorted(fs)[:6])}"
                 for k, fs in fees.values()]
        fe_rows = [{"table": "sales", "rows": "all", "f": [_eqf("key", k)]} for k, _ in fees.values()]
        out.append(_check("sales_fee", "One unit_fee per key", "warn" if vary else "ok", vary,
                          f"{_n(vary, 'key has', 'keys have')} more than one unit_fee in the sales — the fee is "
                          "charged once per "
                          "ordered unit, one value per key" if vary else "Each key has one unit_fee.",
                          fe_ex, fe_rows[0] if fe_rows else None, fe_rows))
    else:
        out.append(_check("sales_fee", "One unit_fee per key", "na", None, "sales has no unit_fee column."))
    sk = np.unique(np.concatenate(skeys)) if skeys else np.zeros(0, dtype="uint64")
    sk = sk[sk != NULLH]
    if men is not None and "key" in men.names and len(sk):
        mk = []
        for g in range(men.ng):
            ctx.tick()
            mk.append(np.unique(_hash(men.col(g, "key"))))
        men.drop()
        miss = sk[~np.isin(sk, np.unique(np.concatenate(mk)))]
        absent = len(miss)
        share = absent / len(sk)
        ab_ex: list = []
        if absent:
            for g in range(sales.ng):
                ctx.tick()
                kh = _hash(sales.col(g, "key"))
                hit = np.flatnonzero(np.isin(kh, miss))
                if len(hit):
                    ab_ex += _as_text(sales.col(g, "key").take(pa.array(hit[:40]))).to_pylist()
                    ab_ex = [k for k in dict.fromkeys(ab_ex) if k is not None][:20]
                if len(ab_ex) >= min(20, absent):
                    break
            sales.drop()
        ab_rows = [{"table": "sales", "rows": "all", "f": [_eqf("key", k)]} for k in ab_ex]
        out.append(_check("sales_keys", "Sales keys are in the menus", "warn" if share >= 0.5 else "ok", absent,
                          f"{_n(absent)} of {_n(len(sk), 'key')} of the sales ({share * 100:.3g}%) "
                          f"{_w(absent, 'is', 'are')} in no menu row", [f"key {k}" for k in ab_ex],
                          ab_rows[0] if ab_rows else None, ab_rows))
    else:
        out.append(_check("sales_keys", "Sales keys are in the menus", "na", None,
                          "There are no menus or no sales keys to compare."))
    return out



_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _export_target(ctx: Ctx, fmt: str) -> pathlib.Path:
    scratch = ctx.scratch
    if not scratch:
        raise TooBig("Exports need the workspace's scratch folder, and there is none")
    root = os.path.realpath(scratch)
    f = ctx.p.get("file")
    if f:
        p = pathlib.Path(str(f))
        if not p.is_absolute() or "\x00" in str(f):
            raise BadParam("The export file must be an absolute path")
    else:
        name = str(ctx.p.get("name") or "export")
        if not _NAME_OK.match(name):
            raise BadParam("The export name may hold letters, digits, dots, dashes and underscores only")
        d = pathlib.Path(root) / "analyst" / "exports"
        for part in (d.parent, d):
            try:
                os.mkdir(part, 0o700)
            except FileExistsError:
                pass
        p = d / f"{name}.{fmt}"
    if p.suffix.lower() != f".{fmt}" or not _NAME_OK.match(p.name):
        raise BadParam(f"The export file must be a .{fmt} file with a plain name")
    try:
        st = os.lstat(p.parent)
    except FileNotFoundError:
        raise BadParam("The export folder does not exist") from None
    if not stat.S_ISDIR(st.st_mode):
        raise BadParam("The export folder is not a plain folder")
    par = os.path.realpath(p.parent)
    if par != root and not par.startswith(root.rstrip(os.sep) + os.sep):
        raise BadParam("The export file must be inside the scratch folder")
    return pathlib.Path(par) / p.name


class _DiskWatch:

    def __init__(self, ctx: Ctx, target: pathlib.Path, rows: int, est_row: float):
        disk = ctx.job.get("disk") or None
        self.path = str((disk or {}).get("path") or target.parent)
        self.warn = float((disk or {}).get("warn_bytes") or 0) if disk else 0.0
        self.pct = float((disk or {}).get("warn_pct") or 0) if disk else 0.0
        self.max = (disk or {}).get("max_bytes")
        own = (disk or {}).get("own")
        self.own = ((float(own["free"]), float(own["total"])) if isinstance(own, dict)
                    and all(isinstance(own.get(k), (int, float)) for k in ("free", "total")) else None)
        self.guard = bool(disk)
        self.rows = rows
        self.check(0, 0, est_row * rows)

    def check(self, written: int, done: int, total: float | None = None) -> None:
        if total is None:
            total = written / max(1, done) * self.rows
        if self.max and total > float(self.max):
            raise TooBig(f"This export would be about {total / 1e9:,.1f} GB — over the {float(self.max) / 1e9:,.1f} GB "
                         "an export may take; choose fewer rows or columns")
        if self.own:
            free, size = self.own[0] - written, self.own[1]
        else:
            try:
                du = shutil.disk_usage(self.path)
            except OSError:
                return
            free, size = du.free, du.total
        left = free - max(0.0, total - written)
        if self.guard:
            ok = left >= self.warn and left / max(size, 1) * 100 >= self.pct
        else:
            ok = left >= SLACK
        if not ok:
            raise TooBig(f"There is not enough free disk for this export (about {total / 1e9:,.2f} GB; "
                         f"{max(0.0, free) / 1e9:,.1f} GB free) — choose fewer rows or columns, or free some disk "
                         "first")


def _guard_text(a: pa.Array) -> pa.Array:
    a = _plain(a)
    if not _is_str(a.type):
        return a
    a = pc.cast(a, pa.string()) if not pa.types.is_string(a.type) else a
    hit = pc.match_substring_regex(a, r"^[=+\-@\t\r]")
    return pc.if_else(pc.fill_null(hit, False), pc.binary_join_element_wise("'", a, ""), a)


def _csv_nan(a: pa.Array) -> pa.Array:
    if not pa.types.is_floating(a.type) or not len(a):
        return a
    nan = pc.fill_null(pc.is_nan(a), False)
    return pc.if_else(nan, pa.nulls(len(a), a.type), a) if pc.any(nan).as_py() else a


def t_export(ctx: Ctx) -> dict:
    src = ctx.main()
    fmt = ctx.choice_p("format", ("csv", "parquet"), "csv")
    cols, _ = _out_cols(ctx, src, cap=10_000)
    sort = str(ctx.p.get("sort") or "")
    desc = ctx.bool_p("desc")
    limit = ctx.int_p("limit", EXPORT_ROWS_MAX, 1, EXPORT_ROWS_MAX)
    if sort and sort not in src.names:
        if src is not ctx.task_file:
            raise BadParam(f"No column {sort} in {src.name}")
        sort = ""
    target = _export_target(ctx, fmt)
    sc = ctx.scope(src)
    n_out = min(limit, sc.n)
    if sort and sc.n > EXPORT_SORT_MAX:
        raise BadParam(f"Exports keep the file's order beyond {EXPORT_SORT_MAX:,} rows: remove the sort, or filter "
                       "the rows first")
    md = src.pf.metadata
    row_bytes = 0.0
    if md.num_row_groups:
        for c in cols:
            i = src._ci.get(c)
            if i is not None:
                row_bytes += sum(md.row_group(g).column(i).total_uncompressed_size for g in range(md.num_row_groups))
        row_bytes /= max(1, src.rows)
    watch = _DiskWatch(ctx, target, n_out, row_bytes * (1.0 if fmt == "csv" else 0.5) + 8)
    fields = []
    for c in cols:
        t = _base(src.schema.field(c).type)
        fields.append(pa.field(c, pa.string() if _is_str(t) else t))
    schema = pa.schema(fields)
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    except FileExistsError:
        raise BadParam("The export file already exists — ask for a new export") from None
    except OSError as e:
        raise BadParam(f"The export file cannot be created ({e.strerror})") from None
    st0 = os.fstat(fd)
    written = 0
    ok = False
    try:
        with os.fdopen(fd, "wb") as fh:
            if fmt == "csv":
                import pyarrow.csv as pcsv
                w = pcsv.CSVWriter(fh, schema)
            else:
                w = pq.ParquetWriter(fh, schema)
            batches = 0

            def emit(arrays: list) -> None:
                nonlocal written, batches
                arrs = []
                for a, f in zip(arrays, fields):
                    a = _plain(a)
                    if fmt == "csv":
                        a = _csv_nan(_guard_text(a))
                    if a.type != f.type:
                        a = pc.cast(a, f.type)
                    arrs.append(a)
                w.write_batch(pa.record_batch(arrs, schema=schema))
                written += len(arrays[0]) if arrays else 0
                batches += 1
                if batches == 1 or batches % DISK_EVERY == 0:
                    fh.flush()
                    watch.check(fh.tell(), written)
            try:
                if sort:
                    gpos = _sorted_positions(ctx, sc, sort, desc, n_out)
                    for lo in range(0, len(gpos), BATCH):
                        ctx.tick()
                        part = gpos[lo:lo + BATCH]
                        emit([src.take(c, part) for c in cols])
                        src.drop()
                else:
                    epf = src.pf if isinstance(src.source, pa.BufferReader) else \
                        pq.ParquetFile(src.source, pre_buffer=False, buffer_size=EXPORT_BUFFER)
                    eb = min(BATCH, max(4096, BATCH * 8 // max(1, len(cols))))
                    left = n_out
                    for i, (g, m, n, _) in enumerate(sc.parts):
                        if left <= 0:
                            break
                        loc = sc.local(i)[:left]
                        left -= len(loc)
                        its = [epf.iter_batches(batch_size=eb, row_groups=[g], columns=[c], use_threads=False)
                               for c in cols]
                        base = 0
                        for bs in zip(*its):
                            ctx.tick()
                            k = bs[0].num_rows
                            a, b = np.searchsorted(loc, [base, base + k])
                            sel = loc[a:b] - base
                            base += k
                            if not len(sel):
                                if b >= len(loc):
                                    break
                                continue
                            idx = pa.array(sel)
                            emit([b.column(0) if len(sel) == k else b.column(0).take(idx) for b in bs])
                        del its
            finally:
                w.close()
            fh.flush()
            os.fsync(fh.fileno())
            size = fh.tell()
        ok = True
    finally:
        if not ok:
            try:
                st = os.lstat(target)
                if st.st_ino == st0.st_ino and st.st_dev == st0.st_dev:
                    os.unlink(target)
            except OSError:
                pass
    st = os.lstat(target)
    return {"table": src.name, "file": str(target), "name": target.name, "rows": int(written), "bytes": int(st.st_size),
            "size": int(size), "inode": int(st.st_ino), "dev": int(st.st_dev), "format": fmt, "columns": cols,
            "matched": sc.n, "scope": sc.rows, "sorted_by": sort or None, "filters": [f.words() for f in ctx.flts(src)]}



TOOLS = {"describe": t_describe, "feature": t_feature, "outcome": t_outcome, "rows": t_rows, "hist": t_hist,
         "scatter": t_scatter, "corr": t_corr, "groupby": t_groupby, "series": t_series, "values": t_values,
         "skew": t_skew, "menus": t_menus, "lanes": t_lanes, "item": t_item, "keys": t_keys, "export": t_export,
         "checks": t_checks}


def _err(ctx: Ctx | None, kind: str, message: str) -> dict:
    out: dict = {"error": kind, "message": message}
    if ctx is not None and ctx.read:
        out["read"] = dict(ctx.read)
    return out


def run(job: dict) -> dict:
    t0 = time.time()
    ctx = None
    try:
        if not isinstance(job, dict):
            raise BadParam("The job is not an object")
        ctx = Ctx(job)
        fn = TOOLS.get(ctx.tool)
        if fn is None:
            raise BadParam(f"Unknown tool {ctx.tool!r}")
        body = fn(ctx)
        if ctx.task_source:
            body.setdefault("task_source", ctx.task_source)
        if ctx.task_file is not None:
            if ctx.blank_filters(ctx.task_file):
                body["filters_blank"] = ctx.blank_filters(ctx.task_file)
            if ctx.cols_skipped:
                body["columns_skipped"] = ctx.cols_skipped
        out = _clean({"ok": True, "tool": ctx.tool, "seconds": round(time.time() - t0, 3),
                      "rows_scanned": ctx.scanned, "sampled": ctx.sampled, "sample_rows": ctx.sample_rows,
                      "seed": ctx.seed, **body, "read": ctx.read})
        size = len(json.dumps(out, allow_nan=False, separators=(",", ":")))
        if size > int(ctx.lim["out_bytes"]):
            raise TooBig(f"The answer is too big ({size / 1e6:,.1f} MB) — ask for fewer rows, columns or points")
        return out
    except BadParam as e:
        return _err(ctx, "value", str(e)[:500])
    except Missing as e:
        return _err(ctx, "missing", str(e)[:500])
    except TooBig as e:
        return _err(ctx, "too_big", str(e)[:500])
    except TookTooLong:
        return _err(ctx, "other", "took too long")
    except MemoryError:
        return _err(ctx, "too_big", "The analysis ran out of memory — filter the rows or choose fewer columns")
    except (pa.ArrowInvalid, OSError):
        return _err(ctx, "missing", UNREADABLE)
    except Exception as e:
        return _err(ctx, "other", f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        if ctx is not None:
            for s in ctx._src.values():
                if s is not None:
                    s.drop()


def oom_first() -> None:
    """If memory runs out while this child holds a big column, the kernel kills it first (profile_child.oom_first)."""
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def _alarm(signum: int, frame: Any) -> None:
    raise TookTooLong("took too long")


def main() -> int:
    oom_first()
    try:
        pa.set_memory_pool(pa.system_memory_pool())
    except Exception:
        pass
    try:
        job = json.loads(sys.stdin.read() or "{}")
        secs = int(((job.get("limits") or {}).get("seconds")) or LIMITS["seconds"]) if isinstance(job, dict) else 0
        if secs > 0:
            signal.signal(signal.SIGALRM, _alarm)
            signal.alarm(secs)
        out = run(job)
    except TookTooLong:
        out = {"error": "other", "message": "took too long"}
    except Exception as e:
        out = {"error": "other", "message": f"{type(e).__name__}: {str(e)[:300]}"}
    try:
        text = json.dumps(out, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError):
        text = json.dumps(_clean(out), default=str, separators=(",", ":"))
    signal.alarm(0)
    sys.stdout.write("\n" + text + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
