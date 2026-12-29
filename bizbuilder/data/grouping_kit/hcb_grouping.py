from __future__ import annotations

import decimal
import hashlib
import heapq
import itertools
import tempfile
import importlib.util
import json
import math
import os
import pathlib
import re
import time
import unicodedata
from typing import Any, Mapping

try:
    import numpy as np
    import pandas as pd
except ImportError:
    np = None
    pd = None

KIT_VERSION = 1
ALGO = 1
NORM = 1
CONFIG_FILE = "data/line_items.config.json"
MANIFEST_FILE = "data/line_items.manifest.json"
MEMBERS_DIR = "data/line_members"
ANCHORS_STEM = "data/line_anchors"
EVIDENCE_STEM = "data/line_evidence"
PREFIX = "li_"
OWN = "~"
TABLES = ("menus", "current_menu", "sales")
SUFFIXES = (".parquet", ".csv.gz")
OUTPUT_REFUSED = frozenset({"strength", "sold", "lam", "events_n", "sale_share", "comps_n", "comps_spread",
                            "match_kind", "evidence_price", "active_ask", "opening_event_id", "own_listing", "vanished_sale",
                            "window_start", "window_end", "market_units",
                            "units_ours", "units_cap", "units_dump", "units_equalize", "units_preserve",
                            "profit_dump", "profit_equalize", "profit_preserve", "competitors_mean",
                            "window_coverage"})
ID_MATCH = {"venue_item_id": "same_listing", "ticker": "same_product_condition", "upc": "same_product_condition",
            "ean": "same_product_condition", "asin": "same_product_condition", "isbn": "same_product_condition",
            "sku": "same_product_condition", "cusip": "same_product_condition", "title": "same_product_variant",
            "other": "same_product_variant"}
CALIBRATION = {"ungroupable_max": 0.05, "unembedded_max": 0.2}
PRESERVE_FRACTION = 1.0 / 3.0
STRUCTURE = ("menu", "key", "T", "qty", "profit", "unit_cost", "unit_price", "unit_fee", "unit_holding_cost",
             "historically_chosen", "historically_available", "units", "seen_at")
EPS = 1e-9
EMBED_ALGO = 1
TEXT_KIT = "text/hcb_text.py"
STORES_DIR = "text/stores"
PREVIEW_DIR = "data/line_preview"
MAX_CHARS = 8000
CELLS = 4_000_000
BANDS = (0.05, 0.08, 0.12, 0.16, 0.2, 0.25)
REFERENCE_MANIFEST = "data/reference_groups.manifest.json"
REFERENCE_MEMBERS_STEM = "data/reference_groups.members"
REFERENCE_ROLES = ("menu", "sale", "label")
REFERENCE_COLS = ("key", "item", "role", "price", "identified", "title", "won", "settled", "credited_item",
                  "credited_price")
REFERENCE_TITLE_MAX = 200
REFERENCE_KEY_MAX = 500
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_ANCHOR_RESERVED = ("anchor_id", "text_h", "text", "first_menu", "first_T", "rule", "pin")


class GroupingError(Exception):
    """The rule cannot be applied, or a table is not the rule's output — the message says what to change."""


class MissingVectors(GroupingError):
    """Texts the embedding rule compares have no vector in the store."""

    def __init__(self, n: int, store: str, examples: Any = (), what: str = "texts"):
        self.n, self.store = int(n), str(store)
        self.examples = [str(t)[:80] for t in list(examples)[:3]]
        eg = "; ".join(repr(t) for t in self.examples)
        super().__init__(f"{self.n} {what} have no stored vector in the store {self.store!r}"
                         f"{' (e.g. ' + eg + ')' if eg else ''}: run G.embed(items, cfg[, sales=…]) first — the "
                         f"grouping never calls the gateway itself")


class StoreProblem(GroupingError):

    def __init__(self, message: str, store: str = ""):
        super().__init__(message)
        self.store = str(store)


class EmbedUnavailable(GroupingError):
    """G.embed could not get the vectors now."""

    def __init__(self, message: str, exit_code: int = 4, result: dict | None = None):
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.result = result



def load(folder: Any = ".") -> dict:
    """data/line_items.config.json: the recorded section + `fingerprint` + `instrument_seq`."""
    p = pathlib.Path(folder) / CONFIG_FILE
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise GroupingError(f"{CONFIG_FILE} is missing: the instrument does not say how units are grouped yet "
                            f"(`hcb instrument lines`, then `hcb instrument lines set …`)") from None
    except (OSError, ValueError) as e:
        raise GroupingError(f"{CONFIG_FILE} cannot be read ({e})") from None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("grouping"), dict):
        raise GroupingError(f"{CONFIG_FILE} holds no grouping rule")
    return cfg


def _g(cfg: Mapping) -> dict:
    g = (cfg or {}).get("grouping")
    if not isinstance(g, dict) or not g.get("method"):
        raise GroupingError("the config holds no grouping method")
    return g


def _supported(cfg: Mapping) -> str:
    g = _g(cfg)
    mode = ((cfg.get("bundling") or {}).get("mode")) or "none"
    if mode != "none":
        raise GroupingError("Bundling and unbundling are not supported yet: the kit does not apply them")
    if g["method"] not in ("single_unit", "product_id", "features", "embedding"):
        raise GroupingError(f"`{g['method']}` is not a grouping method")
    return g["method"]


def _cal(cfg: Mapping, key: str) -> float:
    v = ((cfg or {}).get("calibration") or {}).get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else float(CALIBRATION[key])


def _need_pandas() -> None:
    if pd is None:
        raise GroupingError("pandas is needed for this (pip install pandas)")



def _null(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, float):
        return v != v
    if isinstance(v, str):
        return False
    try:
        return bool(pd is not None and pd.isna(v))
    except (TypeError, ValueError):
        return False


def _numtext(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f != f or f in (math.inf, -math.inf):
        return ""
    return str(int(f)) if f.is_integer() and abs(f) < 2 ** 53 else repr(f)


def norm_id(v: Any) -> str:
    if _null(v):
        return ""
    if isinstance(v, bool):
        return str(v).casefold()
    if isinstance(v, (int, float)) or (np is not None and isinstance(v, np.number)):
        return _numtext(v)
    t = unicodedata.normalize("NFC", str(v).strip().casefold())
    if _WHOLE_TEXT.fullmatch(t):
        t = t.split(".", 1)[0].lstrip("+")
    return t


_WHOLE_TEXT = re.compile(r"[+-]?\d+\.0+")


def _id_text(v: Any) -> str:
    if _null(v):
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)) or (np is not None and isinstance(v, np.number)):
        return _numtext(v)
    return str(v)


def _numv(v: Any) -> float | None:
    """A number through its decimal text (None when missing or not a finite number)."""
    if _null(v) or isinstance(v, bool):
        return None
    try:
        f = float(decimal.Decimal(str(v).strip()))
    except (decimal.InvalidOperation, ValueError):
        return None
    return f if math.isfinite(f) else None


def _menu_text(m: Any) -> str:
    return _numtext(m) if isinstance(m, (int, float)) or (np is not None and isinstance(m, np.number)) else str(m)


def key_of(line_id: Any, menu: Any) -> str:
    return f"{line_id}@{_menu_text(menu)}"


def _is_task(menu: Any) -> bool:
    return _menu_text(menu) == "0"



def _spec(cfg: Mapping) -> dict:
    g = _g(cfg)
    exact, tol = [], []
    for f in g.get("features") or []:
        m = f.get("menu_column")
        s = f.get("sales_column") or m
        if f.get("scale") == "exact":
            exact.append((m, s, f.get("type") or "category"))
        else:
            tol.append((m, s, f.get("scale") or "relative", float(f.get("tolerance") or 0.0),
                        float(f.get("weight") or 0.0)))
    return {"within": list(g.get("within") or []), "exact": exact, "tol": tol,
            "combine": g.get("combine") or "weighted_mean", "threshold": float(g.get("threshold") or 0.0)}


def _consts(sp: dict) -> tuple:
    """(tolerances, relative?, weights, their sum) of a rule as arrays — built once per rule, not once per row."""
    c = sp.get("_np")
    if c is None:
        w = np.array([f[4] for f in sp["tol"]], dtype=float)
        c = sp["_np"] = (np.array([f[3] for f in sp["tol"]], dtype=float),
                         np.array([f[2] == "relative" for f in sp["tol"]], dtype=bool), w, float(w.sum()) or 1.0)
    return c


def _gate_value(v: Any, typ: str) -> str:
    if typ in ("integer", "number"):
        n = _numv(v)
        return "" if n is None else _numtext(n)
    return norm_id(v)


def vector(row: Mapping, cfg: Mapping, side: str = "menu") -> tuple[tuple | None, tuple | None]:
    """A row's canonical values: (the gate — the `within` values and the exact features —, the other features' numbers); a missing value anywhere makes that part None (the row is its own line)."""
    sp = _spec(cfg)
    i = 1 if side == "sales" else 0
    gate = [norm_id(row.get(w)) for w in sp["within"]] + [_gate_value(row.get(f[i]), f[2]) for f in sp["exact"]]
    nums = [_numv(row.get(f[i])) for f in sp["tol"]]
    return (None if any(x == "" for x in gate) else tuple(gate),
            None if any(x is None for x in nums) else tuple(nums))


def _pair(x: tuple, y: tuple, sp: dict) -> float | None:
    """The score of two rows that passed the equal gates — None when a tolerance gate fails."""
    num = den = worst = 0.0
    for xi, yi, (_m, _s, scale, tol, w) in zip(x, y, sp["tol"]):
        d = abs(xi - yi)
        if d == 0:
            s = 0.0
        else:
            allowed = tol * max(abs(xi), abs(yi)) if scale == "relative" else tol
            if allowed <= 0:
                return None
            s = round(d / allowed, 9)
            if s > 1.0:
                return None
        num += w * s
        den += w
        worst = max(worst, s)
    return round(worst if sp["combine"] == "max" else (num / den if den else 0.0), 9)


def score(a: Mapping, b: Mapping, cfg: Mapping) -> float | None:
    """Feature rules."""
    sp = _spec(cfg)
    ga, xa = vector(a, cfg)
    gb, xb = vector(b, cfg)
    if ga is None or gb is None or xa is None or xb is None or ga != gb:
        return None
    return _pair(xa, xb, sp)


def formula_text(cfg: Mapping) -> str:
    g = (cfg or {}).get("grouping") or {}
    if g.get("method") == "embedding":
        return _embedding_formula(cfg)
    if g.get("method") != "features":
        return ""
    sp = _spec(cfg)
    gates = [f"the same `{w}`" for w in sp["within"]] + [f"the same `{m}`" for m, _s, _t in sp["exact"]]
    terms = []
    for m, _s, scale, tol, w in sp["tol"]:
        allowed = f"{_numtext(tol)} × max(|a.{m}|, |b.{m}|)" if scale == "relative" else _numtext(tol)
        gates.append(f"|a.{m} − b.{m}| ≤ {allowed}")
        terms.append((m, f"|a.{m} − b.{m}| ÷ ({allowed})", w))
    out = "Two items a and b are one line only when ALL hold: " + "; ".join(gates) + \
          " (a missing value fails; 0 against 0 is equal)."
    if terms:
        if sp["combine"] == "max":
            body = "the largest of " + ", ".join(t for _m, t, _w in terms)
        elif len(terms) == 1:
            body = terms[0][1]
        else:
            body = "(" + " + ".join(f"{_numtext(w)} × {t}" for _m, t, w in terms) + ") ÷ " + \
                   _numtext(sum(w for _m, _t, w in terms))
        out += f"\nscore = {body}; the same line when score ≤ {_numtext(sp['threshold'])}."
    return out



def _parquet() -> bool:
    try:
        import pyarrow
        return True
    except Exception:
        return False


def _atomic_bytes(dest: pathlib.Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def _write_frame(stem: pathlib.Path, df: Any) -> pathlib.Path:
    """`df` as <stem>.parquet when pyarrow imports, else <stem>.csv.gz — atomically; the other format's older file of the same stem is removed (one file a table)."""
    stem.parent.mkdir(parents=True, exist_ok=True)
    dest = stem.with_name(stem.name + (SUFFIXES[0] if _parquet() else SUFFIXES[1]))
    tmp = dest.with_name(f".{os.getpid()}.tmp.{dest.name}")
    try:
        if dest.name.endswith(".parquet"):
            df.to_parquet(tmp, index=False)
        else:
            df.to_csv(tmp, index=False, compression="gzip")
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    for suffix in SUFFIXES:
        other = stem.with_name(stem.name + suffix)
        if other != dest and other.is_file():
            other.unlink()
    return dest


def _find(stem: pathlib.Path) -> pathlib.Path | None:
    for suffix in SUFFIXES:
        p = stem.with_name(stem.name + suffix)
        if p.is_file():
            return p
    return None


_PLAIN_NUMBER = r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?|-?inf|nan"
TEXT_COLS = ("opening_event_id", "li_line", "key", "venue_item_id", "anchor_id", "sale_id", "venue", "first_menu", "title", "url",
             "match_kind", "rule", "text_h", "li_text_h", "text", "pin")


def _read_frame(path: pathlib.Path, text: tuple = ()) -> Any:
    if path.name.endswith(".parquet"):
        if not _parquet():
            raise GroupingError(f"{path} is a parquet file and pyarrow does not import here")
        return pd.read_parquet(path)
    df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    for c in df.columns:
        if c in TEXT_COLS or c in text:
            continue
        vals = df[c].dropna()
        if len(vals) and bool(vals.str.fullmatch(_PLAIN_NUMBER).all()):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        elif not len(vals):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def _sha_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest(folder: Any) -> dict:
    try:
        doc = json.loads((pathlib.Path(folder) / MANIFEST_FILE).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


_HASH_ROWS = 65_536


def _key_lines(df: Any, table: str) -> list[bytes]:
    cols = ("key", "T", "qty") if table == "sales" else ("menu", "key", "qty")
    lack = [c for c in cols if c not in df.columns]
    if lack:
        raise GroupingError(f"the {table} table has no {', '.join(lack)} column")
    parts = [df[c].map(str) if c == "key" else df[c].map(_menu_text if c == "menu" else _numtext) for c in cols]
    return sorted(s.encode() for s in (parts[0].astype(str) + "\x1f" + parts[1].astype(str) + "\x1f" + parts[2].astype(str)).tolist())


def _write_run(path, lines):
    with path.open("wb") as out:
        for line in lines:
            out.write(len(line).to_bytes(4, "big"))
            out.write(line)


def _read_run(path):
    with path.open("rb") as src:
        while size := src.read(4):
            line = src.read(int.from_bytes(size, "big"))
            if len(size) != 4 or len(line) != int.from_bytes(size, "big"):
                raise GroupingError("incomplete grouping hash scratch file")
            yield line


def keys_hash_batches(batches, table: str = "menus", *, scratch=None) -> str:
    """Exact canonical key hash over arbitrary chunks, including unsorted or repeated keys."""
    h = hashlib.sha256()
    with tempfile.TemporaryDirectory(dir=scratch, prefix="key-sort-") as work:
        paths = []
        for frame in batches:
            for start in range(0, len(frame), _HASH_ROWS):
                path = pathlib.Path(work) / str(len(paths))
                _write_run(path, _key_lines(frame.iloc[start:start + _HASH_ROWS], table))
                paths.append(path)
            del frame
        generation = 0
        while len(paths) > 64:
            generation += 1
            merged = []
            for i in range(0, len(paths), 64):
                group = paths[i:i + 64]
                path = pathlib.Path(work) / f"merge-{generation}-{i}"
                _write_run(path, heapq.merge(*map(_read_run, group)))
                merged.append(path)
                for old in group:
                    old.unlink()
            paths = merged
        for i, line in enumerate(heapq.merge(*map(_read_run, paths))):
            if i:
                h.update(b"\n")
            h.update(line)
    return h.hexdigest()[:32]


def keys_hash(df: Any, table: str = "menus") -> str:
    """Hash sorted (menu, key, qty) or (key, T, qty) triples, independent of order and number spelling."""
    _need_pandas()
    if len(df) <= _HASH_ROWS:
        return hashlib.sha256(b"\n".join(_key_lines(df, table))).hexdigest()[:32]
    return keys_hash_batches((df,), table)


def iter_menus(path, *, columns=None, batch_size=65_536, max_bytes=None):
    """Yield complete contiguous menus from a Parquet file."""
    _need_pandas()
    import pyarrow.parquet as pq
    if columns is not None and "menu" not in columns:
        raise GroupingError("iter_menus needs the menu column")
    seen, pieces, size = set(), [], 0
    last = None
    with pq.ParquetFile(path) as source:
        for batch in source.iter_batches(batch_size=batch_size, columns=columns, use_threads=False):
            df = batch.to_pandas()
            if "menu" not in df or df["menu"].isna().any():
                raise GroupingError("every row must carry a menu")
            menu = df["menu"].map(_menu_text)
            edges = np.flatnonzero(menu.ne(menu.shift()).fillna(True).to_numpy(dtype=bool))
            for start, stop in zip(edges, [*edges[1:], len(df)]):
                name = menu.iloc[start]
                if name != last:
                    if name in seen:
                        raise GroupingError(f"menu {name} is split: order rows by menu before streaming")
                    if pieces:
                        yield pd.concat(pieces, ignore_index=True)
                        pieces.clear()
                        size = 0
                    seen.add(name)
                    last = name
                part = df.iloc[start:stop].copy()
                if max_bytes:
                    size += int(part.memory_usage(deep=True).sum())
                    if size > max_bytes:
                        raise GroupingError("one menu exceeds the streamed reader budget")
                pieces.append(part)
    if pieces:
        yield pd.concat(pieces, ignore_index=True)


def menu_batches(options, members, *, columns=None, batch_size=65_536):
    """Pair two Parquet files in the same menu order."""
    opts = iter_menus(options, columns=columns, batch_size=batch_size)
    items = iter_menus(members, batch_size=batch_size)
    for rows, mem in itertools.zip_longest(opts, items):
        if rows is None or mem is None or _menu_text(rows.menu.iloc[0]) != _menu_text(mem.menu.iloc[0]):
            raise GroupingError("options and members must cover the same complete menus in the same order")
        yield rows, mem




def _item_col(df: Any, cfg: Mapping, side: str = "menu") -> str | None:
    """The column that names the venue item of a row: a venue's recorded id column, else `venue_item_id`."""
    want = ("buy", "both") if side == "menu" else ("sell", "both")
    venues = cfg.get("venues") or []
    for v in [v for v in venues if v.get("side") in want] + [v for v in venues if v.get("side") not in want]:
        if v.get("id_column") in df.columns:
            return v["id_column"]
    return "venue_item_id" if "venue_item_id" in df.columns else None


def _own(df: Any, cfg: Mapping, side: str) -> list[str]:
    col = _item_col(df, cfg, side)
    tag = OWN + ("s" if side == "sales" else "")
    ids = [norm_id(v) for v in df[col].tolist()] if col else [""] * len(df)
    out = [f"{tag}{i}" for i in ids]
    need = [n for n, i in enumerate(ids) if not i]
    if need:
        cols = sorted((str(c), c) for c in df.columns if not str(c).startswith(PREFIX))
        vals = [[_cell_text(v) for v in df[c].iloc[need].tolist()] for _name, c in cols]
        seen: dict[str, int] = {}
        for j, n in enumerate(need):
            text = "\x1f".join(f"{name}={col_vals[j]}" for (name, _c), col_vals in zip(cols, vals))
            h = hashlib.sha1(text.encode()).hexdigest()[:12]
            k = seen[h] = seen.get(h, 0) + 1
            out[n] = f"{tag}r{h}" + (f".{k}" if k > 1 else "")
    return out


def _cell_text(v: Any) -> str:
    if _null(v):
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)) or (np is not None and isinstance(v, np.number)):
        return _numtext(v)
    return str(v)


def _column(df: Any, name: str, what: str) -> Any:
    if name not in df.columns:
        raise GroupingError(f"the {what} have no `{name}` column — the grouping rule reads it")
    return df[name]


def _canon_frame(df: Any, sp: dict, side: str) -> tuple[list, list]:
    """Every row's (gate | None, numbers | None) — `vector`, column by column."""
    what = "sales" if side == "sales" else "menu items"
    i = 1 if side == "sales" else 0
    n = len(df)
    gate_cols = [[norm_id(v) for v in _column(df, w, what).tolist()] for w in sp["within"]]
    gate_cols += [[_gate_value(v, f[2]) for v in _column(df, f[i], what).tolist()] for f in sp["exact"]]
    num_cols = [[_numv(v) for v in _column(df, f[i], what).tolist()] for f in sp["tol"]]
    gates = [tuple(c[r] for c in gate_cols) for r in range(n)]
    nums = [tuple(c[r] for c in num_cols) for r in range(n)]
    return ([None if "" in g else g for g in gates], [None if None in x else x for x in nums])


class _Blocks:
    """Anchors by their gate, each block a growing array of the other features' numbers."""

    def __init__(self, k: int):
        self.k = k
        self.b: dict[tuple, dict] = {}
        self.by_id: dict[str, tuple] = {}

    def add(self, gate: tuple, x: tuple, aid: str, t: float, menu: str) -> None:
        blk = self.b.get(gate)
        if blk is None:
            blk = self.b[gate] = {"n": 0, "X": np.empty((8, max(self.k, 1))), "T": np.empty(8), "ids": [],
                                  "menus": []}
        if blk["n"] == len(blk["T"]):
            blk["X"] = np.concatenate([blk["X"], np.empty_like(blk["X"])])
            blk["T"] = np.concatenate([blk["T"], np.empty_like(blk["T"])])
        n = blk["n"]
        blk["X"][n, :self.k] = x
        blk["T"][n] = t
        blk["ids"].append(aid)
        blk["menus"].append(menu)
        blk["n"] = n + 1
        self.by_id[aid] = (gate, n)

    def _near(self, blk: dict, x: tuple, sp: dict, ok: Any) -> tuple[Any, Any]:
        """(the rows of the block that pass the gates within the threshold, by the fast score; that score)."""
        n, thr = blk["n"], sp["threshold"]
        if self.k:
            X = blk["X"][:n, :self.k]
            xv = np.asarray(x, dtype=float)
            d = np.abs(X - xv)
            tol, rel, w, wsum = _consts(sp)
            allowed = np.where(rel, tol * np.maximum(np.abs(X), np.abs(xv)), tol)
            with np.errstate(divide="ignore", invalid="ignore"):
                s = np.where(d == 0, 0.0, d / allowed)
            s = np.where(np.isfinite(s), s, np.inf)
            ok = ok & (s <= 1.0 + 1e-6).all(axis=1)
            approx = s.max(axis=1) if sp["combine"] == "max" else (s * w).sum(axis=1) / wsum
            ok &= approx <= thr + 1e-6
        else:
            approx = np.zeros(n)
        return np.nonzero(ok)[0], approx

    def nearest(self, gate: tuple, x: tuple, sp: dict, t: float) -> tuple[str, float] | None:
        """The nearest anchor that existed at `t`, passes the gates and scores at most the threshold; ties by (score, anchor id)."""
        blk = self.b.get(gate)
        if blk is None or not blk["n"]:
            return None
        n, thr = blk["n"], sp["threshold"]
        if self.k and n <= 8:
            hits = [(sc, a) for y, a, first in zip(blk["X"][:n, :self.k].tolist(), blk["ids"], blk["T"][:n].tolist())
                    if first <= t and (sc := _pair(y, x, sp)) is not None and sc <= thr]
            return min(hits)[::-1] if hits else None
        ok = blk["T"][:n] <= t
        if not ok.any():
            return None
        idx, approx = self._near(blk, x, sp, ok)
        if not len(idx):
            return None
        best: tuple[float, str] | None = None
        for j in idx[np.argsort(approx[idx], kind="stable")]:
            if best is not None and approx[j] > best[0] + 2e-6:
                break
            sc = _pair(tuple(blk["X"][j, :self.k].tolist()), x, sp) if self.k else 0.0
            if sc is None or sc > thr:
                continue
            cand = (sc, blk["ids"][j])
            if best is None or cand < best:
                best = cand
        return (best[1], best[0]) if best else None


def _anchor_id(gate: tuple, x: tuple) -> str:
    text = json.dumps([list(gate), [repr(float(v)) for v in x]], ensure_ascii=False)
    return "a" + hashlib.sha1(text.encode()).hexdigest()[:12]


def _anchor_cols(sp: dict) -> list[str]:
    return list(sp["within"]) + [f[0] for f in sp["exact"]] + [f[0] for f in sp["tol"]]


def _blocks_of(frame: Any, sp: dict) -> _Blocks:
    blocks = _Blocks(len(sp["tol"]))
    if frame is None or not len(frame):
        return blocks
    gates, nums = _canon_frame(frame, sp, "menu")
    ts = pd.to_numeric(frame["first_T"], errors="coerce").fillna(-math.inf).tolist()
    for aid, g, x, t, m in zip(frame["anchor_id"].tolist(), gates, nums, ts, frame["first_menu"].tolist()):
        if g is not None and x is not None:
            blocks.add(g, x, str(aid), float(t), str(m))
    return blocks


def _anchor_frame(blocks: _Blocks, sp: dict, rule: str = "") -> Any:
    """The anchors as a frame; `rule` = the rule id they were built under (one value, on every row)."""
    rows = []
    nw, ne = len(sp["within"]), len(sp["exact"])
    for gate, blk in blocks.b.items():
        for j in range(blk["n"]):
            row: dict[str, Any] = {"anchor_id": blk["ids"][j]}
            for c, v in zip(sp["within"], gate[:nw]):
                row[c] = v
            for (m, _s, typ), v in zip(sp["exact"], gate[nw:nw + ne]):
                row[m] = float(v) if typ in ("integer", "number") else v
            for (m, *_rest), v in zip(sp["tol"], blk["X"][j, :blocks.k].tolist()):
                row[m] = v
            row["first_menu"] = blk["menus"][j]
            row["first_T"] = float(blk["T"][j])
            rows.append(row)
    out = pd.DataFrame(rows, columns=["anchor_id", *_anchor_cols(sp), "first_menu", "first_T"])
    out = out.sort_values(["first_T", "anchor_id"], kind="stable").reset_index(drop=True)
    out["rule"] = pd.Series([str(rule or "")] * len(out), index=out.index, dtype=object)
    return out


def _times(df: Any) -> list[float]:
    if "T" not in df.columns:
        return [0.0] * len(df)
    return pd.to_numeric(df["T"], errors="coerce").fillna(0.0).astype(float).tolist()


def _build_anchors(df: Any, cfg: Mapping, existing: Any = None) -> tuple[Any, int]:
    """The anchors after `df`'s rows (chronological, each row against the anchors at or before its menu): (frame, how many were opened)."""
    sp = _spec(cfg)
    blocks = _blocks_of(existing, sp)
    if "menu" not in df.columns:
        raise GroupingError("the menu items have no `menu` column")
    gates, nums = _canon_frame(df, sp, "menu")
    menus = [_menu_text(m) for m in df["menu"].tolist()]
    todo = sorted({(t, m, g, x) for t, m, g, x in zip(_times(df), menus, gates, nums)
                   if g is not None and x is not None})
    opened = 0
    for t, m, g, x in todo:
        if blocks.nearest(g, x, sp, t) is not None:
            continue
        aid = _anchor_id(g, x)
        had = blocks.by_id.get(aid)
        if had is not None:
            blk = blocks.b[had[0]]
            blk["T"][had[1]] = t
            blk["menus"][had[1]] = m
        else:
            blocks.add(g, x, aid, t, m)
        opened += 1
    return _anchor_frame(blocks, sp, str(cfg.get("fingerprint") or "")), opened


def _anchors_rule(frame: Any) -> str | None:
    if frame is None or not len(frame):
        return None
    if "rule" not in frame.columns:
        return ""
    vals = {str(v) for v in frame["rule"].tolist() if not _null(v)}
    return vals.pop() if len(vals) == 1 else ""


def _read_anchors(folder: Any, cfg: Mapping) -> Any:
    p = _find(pathlib.Path(folder) / ANCHORS_STEM)
    if p is None:
        return None
    fp = str(cfg.get("fingerprint") or "")
    if not fp:
        raise GroupingError("the config carries no rule id (`fingerprint`): load it with G.load()")
    sp = _spec(cfg)
    text = tuple(sp["within"]) + tuple(f[0] for f in sp["exact"] if f[2] == "category")
    frame = _read_frame(p, text)
    lack = [c for c in ("anchor_id", "first_menu", "first_T", *_anchor_cols(sp)) if c not in frame.columns]
    if lack:
        return None
    if _anchors_rule(frame) not in (fp, None):
        return None
    return frame


def anchors(menus_raw: Any, cfg: Mapping, folder: Any = ".") -> Any:
    """Feature and embedding rules."""
    _need_pandas()
    method = _supported(cfg)
    if method == "embedding":
        return _embedding_anchors(menus_raw, cfg, folder)
    if method != "features":
        raise GroupingError("anchors are for a feature or an embedding rule only (this rule needs none)")
    folder = pathlib.Path(folder)
    existing = _read_anchors(folder, cfg)
    frame, opened = _build_anchors(menus_raw, cfg, existing)
    if opened or existing is None:
        _write_frame(folder / ANCHORS_STEM, frame)
    return frame


def _assign(df: Any, cfg: Mapping, anchors_: Any, side: str, tlimit: float | None = None,
            folder: Any = None) -> tuple[Any, Any]:
    _need_pandas()
    method = _supported(cfg)
    g = _g(cfg)
    n = len(df)
    own = None
    dist = [math.nan] * n
    unembedded = None
    if method == "embedding":
        line, dist, emb, _hs = _assign_embedding(df, cfg, anchors_, side, tlimit, folder)
        unembedded = int(sum(1 for e in emb if not e))
    elif method == "single_unit":
        col = _item_col(df, cfg, side)
        if col is None:
            raise GroupingError("a single-unit rule needs the venue's item id column in the rows "
                                "(a venue's `id_column`, or `venue_item_id`)")
        ids = [norm_id(v) for v in df[col].tolist()]
        own = _own(df, cfg, side)
        line = [i or o for i, o in zip(ids, own)]
    elif method == "product_id":
        idp = g.get("id") or {}
        levels = idp.get("levels") or []
        k = int(idp.get("level") or 0)
        if not 0 <= k < len(levels):
            raise GroupingError("the product-ID rule names no id level")
        col = levels[k]["sales_column" if side == "sales" else "menu_column"]
        ids = [norm_id(v) for v in _column(df, col, "sales" if side == "sales" else "menu items").tolist()]
        for w in g.get("within") or []:
            ws = [norm_id(v) for v in _column(df, w, "sales" if side == "sales" else "menu items").tolist()]
            ids = [f"{i}|{x}" if i and x else "" for i, x in zip(ids, ws)]
        own = _own(df, cfg, side)
        line = [i or o for i, o in zip(ids, own)]
        dist = [0.0 if i else math.nan for i in ids]
    else:
        if anchors_ is None:
            raise GroupingError("a feature rule needs its anchors: anchors = G.anchors(all_items, cfg), then "
                                "G.line_of(df, cfg, anchors)")
        sp = _spec(cfg)
        blocks = anchors_ if isinstance(anchors_, _Blocks) else _blocks_of(anchors_, sp)
        gates, nums = _canon_frame(df, sp, side)
        ts = [tlimit] * n if tlimit is not None else (_times(df) if side == "menu" and "T" in df.columns
                                                      else [math.inf] * n)
        own = _own(df, cfg, side)
        cache: dict[tuple, tuple | None] = {}
        line = []
        for r in range(n):
            gt, x = gates[r], nums[r]
            hit = None
            if gt is not None and x is not None:
                k3 = (gt, x, ts[r])
                if k3 not in cache:
                    cache[k3] = blocks.nearest(gt, x, sp, ts[r])
                hit = cache[k3]
            if hit is None:
                line.append(own[r])
            else:
                line.append(hit[0])
                dist[r] = hit[1]
    ls = pd.Series(line, index=df.index, name="li_line", dtype=object)
    ds = pd.Series(dist, index=df.index, name="li_distance", dtype=float)
    if unembedded is not None:
        ls.attrs["unembedded"] = unembedded
    return ls, ds


def _line_scores(d: Any, cfg: Mapping, anchors_: Any) -> list[float]:
    """The score of every row against the anchor its `li_line` names (nan for a row that is its own line, or whose line is no anchor it may sit on) — a look-up, no second search for the nearest anchor."""
    sp = _spec(cfg)
    blocks = anchors_ if isinstance(anchors_, _Blocks) else _blocks_of(anchors_, sp)
    gates, nums = _canon_frame(d, sp, "menu")
    out = []
    for line, gt, x in zip(d["li_line"].astype(str).tolist(), gates, nums):
        had = blocks.by_id.get(line)
        sc = None
        if had is not None and gt is not None and x is not None and had[0] == gt:
            sc = _pair(tuple(blocks.b[gt]["X"][had[1], :blocks.k].tolist()), x, sp) if blocks.k else 0.0
        out.append(math.nan if sc is None else float(sc))
    return out


def line_of(df: Any, cfg: Mapping, anchors: Any = None, *, side: str = "menu", folder: Any = None) -> Any:
    """`li_line` of every row — ONE rule for the historical menus and the task menu."""
    ls, _ds = _assign(df, cfg, anchors, side, folder=folder)
    n = int(sum(1 for v in ls.tolist() if str(v).startswith(OWN)))
    if side != "sales":
        n -= int(ls.attrs.get("unembedded") or 0)
    ls.attrs["unassigned" if side == "sales" else "ungroupable"] = n
    return ls


def ungroupable(lines: Any) -> int:
    """How many rows of a `li_line` column are their own line for want of an id or a near anchor."""
    return int(sum(1 for v in list(lines) if str(v).startswith(OWN)))



def _espec(cfg: Mapping) -> dict:
    """An embedding rule's parts: the gates, the text columns (menu side, sales side), the limit, the store, its model and width, the pin it was recorded with, how sales are matched."""
    g = _g(cfg)
    e = g.get("embedding") if isinstance(g.get("embedding"), Mapping) else {}
    text = [str(c) for c in e.get("text") or [] if c]
    try:
        thr = float(e.get("threshold") or 0.0)
    except (TypeError, ValueError):
        thr = 0.0
    try:
        dims = int(e.get("dimensions") or 0)
    except (TypeError, ValueError):
        dims = 0
    return {"within": [str(w) for w in g.get("within") or []], "text": text,
            "sales_text": [str(c) for c in e.get("sales_text") or [] if c] or text, "threshold": thr,
            "store": str(e.get("store") or "grouping"), "model": str(e.get("model") or ""), "dims": dims,
            "pin": str(e.get("model_version") or ""), "sales_by": str(g.get("sales_by") or "member")}


def _check_espec(es: dict) -> dict:
    if not es["text"]:
        raise GroupingError("the embedding rule names no text column (grouping.embedding.text)")
    if not 0 < es["threshold"] <= 2:
        raise GroupingError("the embedding rule's limit (grouping.embedding.threshold) is a cosine distance above 0 "
                            "and at most 1")
    if not _NAME_RE.fullmatch(es["store"]):
        raise GroupingError("grouping.embedding.store: letters, digits, '-' and '_' (at most 64 characters)")
    clash = sorted(set(es["within"]) & set(_ANCHOR_RESERVED))
    if clash:
        raise GroupingError(f"`{clash[0]}` cannot be a `within` column of an embedding rule (the anchors file has a "
                            f"column of that name): give that column another name in the build")
    return es


def _text_part(v: Any) -> str:
    if _null(v):
        return ""
    return " ".join(unicodedata.normalize("NFC", _cell_text(v)).split())


def text_of(df: Any, cfg: Mapping, side: str = "menu") -> list[str]:
    _need_pandas()
    es = _espec(cfg)
    cols = es["sales_text"] if side == "sales" else es["text"]
    if not cols:
        raise GroupingError("the embedding rule names no text column (grouping.embedding.text)")
    what = "sales" if side == "sales" else "menu items"
    parts = []
    for c in cols:
        memo: dict[str, str] = {}
        vals = []
        for v in _column(df, c, what).tolist():
            if isinstance(v, str):
                t = memo.get(v)
                if t is None:
                    t = memo[v] = _text_part(v)
                vals.append(t)
            else:
                vals.append(_text_part(v))
        parts.append(vals)
    out = []
    for row in zip(*parts):
        t = "\n".join(p for p in row if p)
        out.append(t.encode("utf-8", "replace").decode("utf-8").strip()[:MAX_CHARS].strip() if t else "")
    return out


def text_hash(text: str) -> str:
    if not text:
        return ""
    return f"{int.from_bytes(hashlib.blake2b(text.encode('utf-8'), digest_size=8).digest(), 'little'):016x}"


_TEXT_KITS: dict[tuple, Any] = {}


def _text_kit(folder: Any = ".") -> Any:
    for c in (os.environ.get("HCB_TEXT_KIT") or "", pathlib.Path(folder) / TEXT_KIT,
              pathlib.Path(__file__).resolve().parent.parent / "text_kit" / "hcb_text.py"):
        if not str(c):
            continue
        p = pathlib.Path(c)
        try:
            st = p.stat()
        except OSError:
            continue
        if not p.is_file():
            continue
        key = (str(p.resolve()), st.st_mtime_ns, st.st_size)
        mod = _TEXT_KITS.get(key)
        if mod is None:
            spec = importlib.util.spec_from_file_location("hcb_text_for_grouping", p)
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)
            except Exception as e:
                raise GroupingError(f"the text kit ({p}) does not load ({type(e).__name__}: {e}): `hcb text kit` "
                                    f"writes it again") from None
            for old in list(_TEXT_KITS)[:-3]:
                _TEXT_KITS.pop(old, None)
            _TEXT_KITS[key] = mod
        return mod
    raise GroupingError("the text kit (text/hcb_text.py) is missing: `hcb text kit` writes it")


def _store(name: str, folder: Any) -> Any:
    T = _text_kit(folder)
    try:
        return T.Store(name, root=pathlib.Path(folder) / STORES_DIR)
    except T.KitError as e:
        raise GroupingError(f"grouping.embedding.store: {e}") from None


def store_pin(cfg_or_name: Any, folder: Any = ".") -> str:
    name = cfg_or_name if isinstance(cfg_or_name, str) else _espec(cfg_or_name)["store"]
    if not _NAME_RE.fullmatch(name or ""):
        raise GroupingError("a store name: letters, digits, '-' and '_' (at most 64 characters), e.g. grouping")
    p = pathlib.Path(folder) / STORES_DIR / name / "manifest.json"
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise StoreProblem(f"no store {name!r} yet ({p.parent}): G.embed(items, cfg) creates it", name) from None
    except (OSError, ValueError) as e:
        raise StoreProblem(f"the store {name!r} cannot be read ({e})", name) from None
    if not isinstance(m, dict):
        raise StoreProblem(f"the store {name!r} has no manifest ({p})", name)
    try:
        dims = int(m.get("dimensions") or 0)
    except (TypeError, ValueError):
        dims = 0
    return f"{m.get('provider') or ''}:{m.get('model') or ''}:{dims}:{m.get('created_at') or ''}"


def _pin_check(es: dict, folder: Any) -> None:
    have = store_pin(es["store"], folder)
    if have != es["pin"]:
        raise StoreProblem(f"the store is not the one this rule was recorded with (the store {es['store']!r} is "
                           f"{have!r}; the rule's model_version is {es['pin']!r}): record the rule with "
                           f"model_version = G.store_pin(cfg) and build again, or embed into the store it names",
                           es["store"])


class _Vecs:

    def __init__(self, T: Any, store: Any, name: str, folder: Any):
        self.T, self.st, self.name, self.folder = T, store, name, folder
        try:
            self.dims = int(store.dims)
        except T.KitError as e:
            raise GroupingError(str(e)) from None
        self.row: dict[str, int] = {}
        self.R = np.zeros((0, self.dims), np.float32)
        self.norm = np.zeros(0)
        self.ok = np.zeros(0, bool)

    def _read(self, q: Any) -> tuple[Any, Any]:
        try:
            if hasattr(self.st, "vectors"):
                v, found = self.st.vectors(q, unit=False)
            else:
                pos, found = self.st.index_of(q)
                v = self.st.load()[1][pos]
        except self.T.KitError as e:
            raise GroupingError(f"the store {self.name!r}: {e}") from None
        v = np.array(v, dtype=np.float32).reshape(len(q), self.dims)
        found = np.asarray(found, dtype=bool).reshape(len(q))
        v[~found] = 0.0
        return v, found

    def _idx(self, hexes: list) -> Any:
        return np.fromiter((self.row[h] for h in hexes), dtype=np.int64, count=len(hexes))

    def fetch(self, hexes: list) -> Any:
        """found (bool, one per hash): the hashes not read yet are read from the store, part by part."""
        new = [h for h in dict.fromkeys(hexes) if h not in self.row]
        if new:
            raw, found = self._read(np.array([int(h, 16) for h in new], dtype=np.uint64))
            nrm = np.linalg.norm(raw.astype(np.float64), axis=1)
            nrm[nrm == 0] = 1.0
            base = len(self.ok)
            self.R = np.concatenate([self.R, raw])
            self.norm = np.concatenate([self.norm, nrm])
            self.ok = np.concatenate([self.ok, found])
            self.row.update((h, base + i) for i, h in enumerate(new))
        return self.ok[self._idx(hexes)]

    def unit(self, hexes: list) -> Any:
        self.fetch(hexes)
        idx = self._idx(hexes)
        V = self.R[idx].astype(np.float64)
        V /= self.norm[idx][:, None]
        return V


_VEC_CACHE: dict[tuple, _Vecs] = {}


def _vecs(cfg: Mapping, folder: Any) -> _Vecs:
    """The rule's store under `folder` (one store's vectors are kept for the next call while it is unchanged); the store must be the one the rule was recorded with when the rule names a pin."""
    es = _check_espec(_espec(cfg))
    folder = pathlib.Path(folder if folder is not None else ".")
    st = _store(es["store"], folder)
    try:
        s = st.manifest_path.stat()
    except OSError:
        raise StoreProblem(f"no store {es['store']!r} yet ({st.dir}): run G.embed(items, cfg) first — it creates "
                           f"the store and pays for the vectors", es["store"]) from None
    if es["pin"]:
        _pin_check(es, folder)
    key = (str(st.dir.resolve()), s.st_mtime_ns, s.st_size)
    v = _VEC_CACHE.get(key)
    if v is None:
        v = _Vecs(_text_kit(folder), st, es["store"], folder)
        _VEC_CACHE.clear()
        _VEC_CACHE[key] = v
    return v


def _cells(nq: int, na: int):
    """(q0, q1, a0, a1): blocks of an nq × na distance matrix, each at most CELLS cells."""
    acols = max(1, min(na, CELLS))
    qrows = max(1, CELLS // acols)
    for q0 in range(0, nq, qrows):
        for a0 in range(0, na, acols):
            yield q0, min(nq, q0 + qrows), a0, min(na, a0 + acols)


def _dist(Q: Any, A: Any) -> Any:
    D = Q @ A.T
    np.subtract(1.0, D, out=D)
    np.round(D, 6, out=D)
    np.maximum(D, 0.0, out=D)
    D += 0.0
    return D


class _EBlocks:

    def __init__(self, vecs: _Vecs, es: dict):
        self.vecs, self.es, self.thr = vecs, es, float(es["threshold"])
        self.b: dict[tuple, dict] = {}
        self.by_id: dict[str, tuple] = {}

    def add(self, gate: tuple, v: Any, aid: str, t: float, menu: str, h: str, text: str) -> None:
        blk = self.b.get(gate)
        if blk is None:
            blk = self.b[gate] = {"n": 0, "V": np.empty((8, self.vecs.dims)), "T": np.empty(8), "ids": [],
                                  "menus": [], "h": [], "text": []}
        if blk["n"] == len(blk["T"]):
            blk["V"] = np.concatenate([blk["V"], np.empty_like(blk["V"])])
            blk["T"] = np.concatenate([blk["T"], np.empty_like(blk["T"])])
        n = blk["n"]
        blk["V"][n] = v
        blk["T"][n] = t
        blk["ids"].append(aid)
        blk["menus"].append(menu)
        blk["h"].append(h)
        blk["text"].append(text)
        blk["n"] = n + 1
        self.by_id[aid] = (gate, n)

    def any_within(self, gate: tuple, Q: Any, t: float) -> Any:
        """For each row of Q: does an anchor of the gate that existed at `t` (first_T ≤ t) lie within the limit?"""
        hit = np.zeros(len(Q), dtype=bool)
        blk = self.b.get(gate)
        if blk is None or not blk["n"] or not len(Q):
            return hit
        n = blk["n"]
        live = blk["T"][:n] <= t
        if not live.any():
            return hit
        A = blk["V"][:n]
        for q0, q1, a0, a1 in _cells(len(Q), n):
            if live[a0:a1].any():
                hit[q0:q1] |= ((_dist(Q[q0:q1], A[a0:a1]) <= self.thr) & live[a0:a1]).any(axis=1)
        return hit

    def ranked(self, gate: tuple, Q: Any) -> list[list]:
        """For each row of Q: EVERY anchor of the gate within the limit, whenever it was opened — (distance, anchor id, first_T), the nearest first (ties: the anchor id)."""
        out: list[list] = [[] for _ in range(len(Q))]
        blk = self.b.get(gate)
        if blk is None or not blk["n"] or not len(Q):
            return out
        n = blk["n"]
        A, T, ids = blk["V"][:n], blk["T"][:n], blk["ids"]
        for q0, q1, a0, a1 in _cells(len(Q), n):
            D = _dist(Q[q0:q1], A[a0:a1])
            r, c = np.nonzero(D <= self.thr)
            for i, j, d in zip(r.tolist(), c.tolist(), D[r, c].tolist()):
                out[q0 + i].append((d, ids[a0 + j], float(T[a0 + j])))
        for lst in out:
            if len(lst) > 1:
                lst.sort(key=lambda x: (x[0], x[1]))
        return out


def _embedding_anchor_id(gate: tuple, h: str) -> str:
    return "e" + hashlib.sha1(json.dumps([list(gate), h], ensure_ascii=False).encode()).hexdigest()[:12]


def _gates_of(df: Any, es: dict, side: str) -> list:
    """Every row's `within` values (None when one is blank: the row is its own line)."""
    what = "sales" if side == "sales" else "menu items"
    cols = [[norm_id(v) for v in _column(df, w, what).tolist()] for w in es["within"]]
    gates = [tuple(c[r] for c in cols) for r in range(len(df))]
    return [None if "" in g else g for g in gates]


def _embedding_keys(df: Any, cfg: Mapping, side: str, texts: list | None = None) -> list:
    """Every row's (gate, text hash) — None for a row with a blank gate value or text (its own line)."""
    tx = text_of(df, cfg, side) if texts is None else texts
    gates = _gates_of(df, _espec(cfg), side)
    return [(g, text_hash(t)) if g is not None and t else None for g, t in zip(gates, tx)]


def _missing(keys: list, texts: list, store: str, what: str = "texts") -> MissingVectors:
    hs = list(dict.fromkeys(k[1] for k in keys))
    eg = list(dict.fromkeys(t for k, t in zip(keys, texts)))[:3]
    return MissingVectors(len(hs), store, eg, what)


def _ranked_keys(blocks: _EBlocks, keys: list, texts: list, history: list) -> tuple[dict, dict]:
    """({(gate, text hash): the ranked anchors} of the distinct keys that have a vector, {key: has a vector}) — MissingVectors when a history row's text has none."""
    distinct = sorted({k for k in keys if k is not None})
    ok = dict(zip(distinct, blocks.vecs.fetch([h for _g, h in distinct]).tolist()))
    lost = [(k, t) for k, t, hist in zip(keys, texts, history) if k is not None and hist and not ok[k]]
    if lost:
        raise _missing([k for k, _t in lost], [t for _k, t in lost], blocks.vecs.name)
    by_gate: dict[tuple, list] = {}
    for k in distinct:
        if ok[k]:
            by_gate.setdefault(k[0], []).append(k[1])
    step = max(1, CELLS // max(blocks.vecs.dims, 1))
    cands: dict[tuple, list] = {}
    for gate, hl in by_gate.items():
        for i in range(0, len(hl), step):
            part = hl[i:i + step]
            for h, lst in zip(part, blocks.ranked(gate, blocks.vecs.unit(part))):
                cands[(gate, h)] = lst
    return cands, ok


def _vec_folder(anchors_: Any, folder: Any) -> Any:
    """Where the store is: the folder the anchors were built in, else `folder`, else the current folder."""
    if isinstance(anchors_, _EBlocks):
        return anchors_.vecs.folder
    f = (getattr(anchors_, "attrs", None) or {}).get("li_folder") if anchors_ is not None else None
    return f or (folder if folder is not None else ".")


def _eblocks_of(frame: Any, cfg: Mapping, folder: Any) -> _EBlocks:
    """The anchors of an embedding rule (the frame anchors() returned, or None) with their vectors from the store."""
    es = _check_espec(_espec(cfg))
    blocks = _EBlocks(_vecs(cfg, folder), es)
    if frame is None or not len(frame):
        return blocks
    lack = [c for c in ("anchor_id", "text_h", "first_menu", "first_T", *es["within"]) if c not in frame.columns]
    if lack:
        raise GroupingError(f"the anchors have no {', '.join('`' + c + '`' for c in lack)} column: pass the frame "
                            f"G.anchors(all_items, cfg) returned for this rule")
    fp = str(cfg.get("fingerprint") or "")
    if fp and "rule" in frame.columns and _anchors_rule(frame) != fp:
        raise GroupingError("the anchors were built under another rule: run G.anchors(all_items, cfg) again")
    if es["pin"] and "pin" in frame.columns and \
            {"" if _null(v) else str(v) for v in frame["pin"].tolist()} != {es["pin"]}:
        raise GroupingError("the anchors were built from another store (another pin): run G.anchors(all_items, cfg) "
                            "again")
    hs = [str(h) for h in frame["text_h"].tolist()]
    texts = [("" if _null(t) else str(t)) for t in frame["text"].tolist()] if "text" in frame.columns else hs
    found = blocks.vecs.fetch(hs)
    if not found.all():
        lost = [i for i, f in enumerate(found.tolist()) if not f]
        raise _missing([(None, hs[i]) for i in lost], [texts[i] for i in lost], es["store"], "anchors' texts")
    gates = _gates_of(frame, es, "menu")
    ts = pd.to_numeric(frame["first_T"], errors="coerce").fillna(-math.inf).tolist()
    ids, menus = [str(a) for a in frame["anchor_id"].tolist()], [str(m) for m in frame["first_menu"].tolist()]
    step = max(1, CELLS // max(blocks.vecs.dims, 1))
    for s in range(0, len(hs), step):
        V = blocks.vecs.unit(hs[s:s + step])
        for i in range(s, min(len(hs), s + step)):
            if gates[i] is not None:
                blocks.add(gates[i], V[i - s], ids[i], float(ts[i]), menus[i], hs[i], texts[i])
    return blocks


def _leader(Q: Any, thr: float) -> Any:
    """The leader pass over Q's rows in their order: a row opens (True) unless a row that opened before it lies within the limit."""
    m = len(Q)
    opens = np.zeros(m, dtype=bool)
    size = max(1, math.isqrt(CELLS))
    done: list[int] = []
    for s in range(0, m, size):
        e = min(m, s + size)
        Qb = Q[s:e]
        near = np.zeros(e - s, dtype=bool)
        if done:
            P = Q[done]
            for q0, q1, a0, a1 in _cells(e - s, len(P)):
                near[q0:q1] |= (_dist(Qb[q0:q1], P[a0:a1]) <= thr).any(axis=1)
        W = _dist(Qb, Qb) <= thr
        ob = np.zeros(e - s, dtype=bool)
        for i in range(e - s):
            if not near[i] and not (W[i, :i] & ob[:i]).any():
                ob[i] = True
        opens[s:e] = ob
        done.extend((s + np.flatnonzero(ob)).tolist())
    return opens


def _embedding_build(df: Any, cfg: Mapping, blocks: _EBlocks) -> int:
    if "menu" not in df.columns:
        raise GroupingError("the menu items have no `menu` column")
    texts = text_of(df, cfg, "menu")
    keys = _embedding_keys(df, cfg, "menu", texts)
    menus = [_menu_text(m) for m in df["menu"].tolist()]
    first_text: dict[str, str] = {}
    per_menu: dict[tuple, set] = {}
    for t, m, k, tx in zip(_times(df), menus, keys, texts):
        if k is not None:
            per_menu.setdefault((t, m), set()).add(k)
            first_text.setdefault(k[1], tx)
    distinct = sorted({k for ks in per_menu.values() for k in ks})
    ok = dict(zip(distinct, blocks.vecs.fetch([h for _g, h in distinct]).tolist()))
    lost = [(k, tx) for k, tx, m in zip(keys, texts, menus) if k is not None and not ok[k] and not _is_task(m)]
    if lost:
        raise _missing([k for k, _t in lost], [t for _k, t in lost], blocks.vecs.name)
    seen: set = set()
    opened = 0
    for t, m in sorted(per_menu):
        new = sorted(k for k in per_menu[(t, m)] if k not in seen and ok[k])
        seen.update(new)
        i = 0
        while i < len(new):
            gate = new[i][0]
            j = i
            while j < len(new) and new[j][0] == gate:
                j += 1
            hl = [h for _g, h in new[i:j]]
            i = j
            Q = blocks.vecs.unit(hl)
            rest = np.flatnonzero(~blocks.any_within(gate, Q, t))
            if not len(rest):
                continue
            for r in rest[_leader(Q[rest], blocks.thr)].tolist():
                h = hl[r]
                aid = _embedding_anchor_id(gate, h)
                had = blocks.by_id.get(aid)
                if had is not None:
                    blk = blocks.b[had[0]]
                    blk["T"][had[1]] = t
                    blk["menus"][had[1]] = m
                else:
                    blocks.add(gate, Q[r], aid, t, m, h, first_text[h])
                opened += 1
    return opened


def _embedding_anchor_frame(blocks: _EBlocks, cfg: Mapping) -> Any:
    es = blocks.es
    rows = []
    for gate, blk in blocks.b.items():
        for j in range(blk["n"]):
            row: dict[str, Any] = {"anchor_id": blk["ids"][j]}
            for c, v in zip(es["within"], gate):
                row[c] = v
            row.update(text_h=blk["h"][j], text=blk["text"][j][:300], first_menu=blk["menus"][j],
                       first_T=float(blk["T"][j]))
            rows.append(row)
    out = pd.DataFrame(rows, columns=["anchor_id", *es["within"], "text_h", "text", "first_menu", "first_T"])
    out["first_T"] = out["first_T"].astype(float)
    out = out.sort_values(["first_T", "anchor_id"], kind="stable").reset_index(drop=True)
    out["rule"] = pd.Series([str(cfg.get("fingerprint") or "")] * len(out), index=out.index, dtype=object)
    out["pin"] = pd.Series([es["pin"]] * len(out), index=out.index, dtype=object)
    return out


def _read_embedding_anchors(folder: Any, cfg: Mapping) -> Any:
    """The anchors on file — only when they were built under THIS rule id from THIS store (its pin); else None and the build replays the anchors from nothing."""
    p = _find(pathlib.Path(folder) / ANCHORS_STEM)
    if p is None:
        return None
    fp = str(cfg.get("fingerprint") or "")
    if not fp:
        raise GroupingError("the config carries no rule id (`fingerprint`): load it with G.load()")
    es = _espec(cfg)
    frame = _read_frame(p, tuple(es["within"]) + ("text_h", "text", "pin", "rule"))
    if [c for c in ("anchor_id", "first_menu", "first_T", "text_h", "pin", *es["within"]) if c not in frame.columns]:
        return None
    if _anchors_rule(frame) not in (fp, None):
        return None
    if len(frame) and {"" if _null(v) else str(v) for v in frame["pin"].tolist()} != {es["pin"]}:
        return None
    return frame


def _embedding_anchors(menus_raw: Any, cfg: Mapping, folder: Any) -> Any:
    folder = pathlib.Path(folder)
    _check_espec(_espec(cfg))
    existing = _read_embedding_anchors(folder, cfg)
    blocks = _eblocks_of(existing, cfg, folder)
    opened = _embedding_build(menus_raw, cfg, blocks)
    frame = _embedding_anchor_frame(blocks, cfg)
    if opened or existing is None:
        _write_frame(folder / ANCHORS_STEM, frame)
    frame.attrs["li_folder"] = str(folder)
    return frame


def _assign_embedding(df: Any, cfg: Mapping, anchors_: Any, side: str, tlimit: float | None = None,
                      folder: Any = None) -> tuple[list, list, list, list]:
    """(li_line, li_distance, embedded, li_text_h) of every row under an embedding rule."""
    _check_espec(_espec(cfg))
    if anchors_ is None:
        raise GroupingError("an embedding rule needs its anchors: anchors = G.anchors(all_items, cfg), then "
                            "G.line_of(df, cfg, anchors)")
    blocks = anchors_ if isinstance(anchors_, _EBlocks) else _eblocks_of(anchors_, cfg, _vec_folder(anchors_, folder))
    n = len(df)
    texts = text_of(df, cfg, side)
    keys = _embedding_keys(df, cfg, side, texts)
    history = [True] * n if side == "sales" or "menu" not in df.columns else \
        [not _is_task(m) for m in df["menu"].tolist()]
    cands, ok = _ranked_keys(blocks, keys, texts, history)
    ts = [tlimit] * n if tlimit is not None else (_times(df) if side == "menu" and "T" in df.columns
                                                  else [math.inf] * n)
    own = _own(df, cfg, side)
    line, dist, emb = [], [math.nan] * n, [True] * n
    for r in range(n):
        k = keys[r]
        hit = None
        if k is not None:
            if ok[k]:
                hit = next((c for c in cands[k] if c[2] <= ts[r]), None)
            else:
                emb[r] = False
        if hit is None:
            line.append(own[r])
        else:
            line.append(hit[1])
            dist[r] = hit[0]
    return line, dist, emb, [k[1] if k is not None else text_hash(t) for k, t in zip(keys, texts)]


def _embedded_rows(d: Any, cfg: Mapping, anchors_: Any, folder: Any) -> tuple[list, list]:
    """(li_text_h, li_embedded) of every row: not embedded — a row whose gate and text are set and whose text has no vector in the store."""
    texts = text_of(d, cfg, "menu")
    keys = _embedding_keys(d, cfg, "menu", texts)
    hs = [k[1] if k is not None else text_hash(t) for k, t in zip(keys, texts)]
    need = list(dict.fromkeys(k[1] for k in keys if k is not None))
    if not need:
        return hs, [True] * len(d)
    vecs = anchors_.vecs if isinstance(anchors_, _EBlocks) else _vecs(cfg, _vec_folder(anchors_, folder))
    found = dict(zip(need, vecs.fetch(need).tolist()))
    return hs, [True if k is None else bool(found[k[1]]) for k in keys]


def _embedding_line_scores(d: Any, cfg: Mapping, anchors_: Any, folder: Any) -> list[float]:
    """The distance of every row to the anchor its `li_line` names (nan for a row that is its own line, whose line is no anchor of its gate, or whose text has no vector) — a look-up, no second search."""
    blocks = anchors_ if isinstance(anchors_, _EBlocks) else _eblocks_of(anchors_, cfg, _vec_folder(anchors_, folder))
    keys = _embedding_keys(d, cfg, "menu")
    out = [math.nan] * len(d)
    pick = []
    for r, (line, k) in enumerate(zip(d["li_line"].astype(str).tolist(), keys)):
        had = blocks.by_id.get(line)
        if had is not None and k is not None and had[0] == k[0]:
            pick.append((r, k[1], had))
    if not pick:
        return out
    found = blocks.vecs.fetch([h for _r, h, _had in pick]).tolist()
    pick = [p for p, f in zip(pick, found) if f]
    step = max(1, CELLS // max(blocks.vecs.dims, 1))
    for s in range(0, len(pick), step):
        part = pick[s:s + step]
        Q = blocks.vecs.unit([h for _r, h, _had in part])
        A = np.stack([blocks.b[had[0]]["V"][had[1]] for _r, _h, had in part])
        dd = np.maximum(np.round(1.0 - np.einsum("ij,ij->i", Q, A), 6), 0.0) + 0.0
        for (r, _h, _had), v in zip(part, dd.tolist()):
            out[r] = float(v)
    return out


def _flag(v: Any) -> bool:
    """A members file's yes / no as it was written (a bool, or its text in a csv file); a missing value is yes."""
    if _null(v):
        return True
    if isinstance(v, str):
        return v.strip().casefold() not in ("false", "0", "no", "")
    return bool(v)


def _embedding_formula(cfg: Mapping) -> str:
    es = _espec(cfg)
    gates = [f"the same `{w}`" for w in es["within"]]
    gates.append(f"cosine distance(item, anchor) ≤ {_numtext(es['threshold'])}")
    cols = ", ".join(f"`{c}`" for c in es["text"]) or "?"
    out = ("An item joins the line of the nearest anchor (a line's first item) that existed at its menu when ALL "
           "hold: " + "; ".join(gates) + " (a blank text or gate value: its own line; no anchor within the limit: it "
           "opens a line, never chaining from a member).")
    out += (f"\ntext = {cols} joined by a new line (whitespace collapsed, NFC, at most {MAX_CHARS} characters); its "
            f"vector: {es['model'] or '?'} at {es['dims'] or '?'} dimensions, read from the store `{es['store']}` "
            f"(pin {es['pin'] or '?'}); cosine distance = 1 − a·b of the unit vectors, rounded to 6 decimals; ties: "
            f"the smaller anchor id.")
    if es["sales_by"] == "embedding":
        out += ("\nsales: the text of " + ", ".join(f"`{c}`" for c in es["sales_text"]) + " against the anchors of "
                "each menu's own lines, the same way.")
    else:
        out += "\nsales: the venue item each sale names."
    return out


def embed(items: Any, cfg: Mapping, *, sales: Any = None, folder: Any = ".", max_texts: int | None = None,
          max_seconds: float | None = None, log: Any = None) -> dict:
    """Embedding rules: the ONLY call that pays."""
    _need_pandas()
    if _supported(cfg) != "embedding":
        raise GroupingError("G.embed is for an embedding rule (grouping.method embedding)")
    es = _check_espec(_espec(cfg))
    if not es["model"] or not es["dims"]:
        raise GroupingError("the rule names no embedding model or width (grouping.embedding.model, .dimensions): "
                            "the store is pinned to both")
    texts: set = set()
    for side, frames in (("menu", items), ("sales", sales if es["sales_by"] == "embedding" else None)):
        for f in frames if isinstance(frames, (list, tuple)) else [frames]:
            if f is None:
                continue
            tx = text_of(f, cfg, side)
            texts.update(t for t, g in zip(tx, _gates_of(f, es, side)) if t and g is not None)
    todo = sorted(texts)
    T = _text_kit(folder)
    st = _store(es["store"], folder)

    def source():
        for i in range(0, len(todo), 50_000):
            yield todo[i:i + 50_000]

    kw: dict[str, Any] = {"model": es["model"], "dims": es["dims"], "max_texts": max_texts,
                          "max_seconds": max_seconds, "purpose": f"grouping: {es['store']}"[:80]}
    if log is not None:
        kw["log"] = log
    try:
        out = dict(T.embed_texts(st, source, **kw))
    except T.AppError as e:
        if e.unavailable:
            raise EmbedUnavailable(f"the app refuses embeddings for now ({e}): what was embedded is kept — nothing to fix "
                                   f"in the build; run G.embed again later", 4) from None
        if e.temporary or not 400 <= int(e.status or 0) < 500:
            raise EmbedUnavailable(f"the gateway is busy or out of reach ({e}): what was embedded is kept — run "
                                   f"G.embed again later, it resumes", 75) from None
        raise GroupingError(f"the app refused the embedding request ({e}): the request is wrong, not the moment — fix "
                            f"the rule's grouping.embedding.model / .dimensions (a model serves at most its own width) "
                            f"and run G.embed again; nothing was paid for this request") from None
    except T.KitError as e:
        raise GroupingError(str(e)) from None
    try:
        out["pin"] = store_pin(es["store"], folder)
    except GroupingError:
        out["pin"] = ""
    if str(out.get("stopped") or "").startswith("stopped by"):
        raise EmbedUnavailable(f"{out['stopped']}: what was embedded is kept — run G.embed again, it resumes", 75,
                               out)
    return out


def pairs(items: Any, cfg: Mapping, *, bands: Any = BANDS, n: int = 12, folder: Any = ".", k: int = 5,
          max_texts: int = 20000) -> Any:
    _need_pandas()
    if _supported(cfg) != "embedding":
        raise GroupingError("G.pairs is for an embedding rule (grouping.method embedding)")
    es = _check_espec(_espec(cfg))
    bs = sorted({float(b) for b in bands})
    if not bs or bs[0] <= 0 or bs[-1] > 2:
        raise GroupingError("bands: cosine distances above 0 and at most 2, e.g. (0.05, 0.08, 0.12)")
    texts = text_of(items, cfg, "menu")
    keys = _embedding_keys(items, cfg, "menu", texts)
    cost = pd.to_numeric(items["unit_cost"], errors="coerce").tolist() if "unit_cost" in items.columns else None
    first: dict[tuple, str] = {}
    costs: dict[tuple, list] = {}
    for r, kk in enumerate(keys):
        if kk is None:
            continue
        first.setdefault(kk, texts[r])
        if cost is not None and cost[r] == cost[r]:
            costs.setdefault(kk, []).append(cost[r])
    distinct = sorted(first, key=lambda kk: (kk[1], kk[0]))[:max(0, int(max_texts))]
    vecs = _vecs(cfg, folder)
    found = vecs.fetch([h for _g, h in distinct]).tolist()
    lost = [kk for kk, f in zip(distinct, found) if not f]
    if lost:
        raise _missing(lost, [first[kk] for kk in lost], vecs.name)
    by_gate: dict[tuple, list] = {}
    for kk in sorted(distinct):
        by_gate.setdefault(kk[0], []).append(kk[1])
    seen: dict[tuple, float] = {}
    top = bs[-1]
    for gate, hl in by_gate.items():
        V = vecs.unit(hl)
        for q0, q1, a0, a1 in _cells(len(hl), len(hl)):
            D = _dist(V[q0:q1], V[a0:a1])
            r, c = np.nonzero(D <= top)
            keep = (q0 + r) != (a0 + c)
            r, c = r[keep], c[keep]
            ds = D[r, c]
            o = np.lexsort((c, ds, r))
            r, c, ds = r[o], c[o], ds[o]
            start = np.r_[True, r[1:] != r[:-1]] if len(r) else np.zeros(0, dtype=bool)
            rank = np.arange(len(r)) - np.maximum.accumulate(np.where(start, np.arange(len(r)), 0))
            for i, j, d in zip(r[rank < k].tolist(), c[rank < k].tolist(), ds[rank < k].tolist()):
                a, b = sorted((hl[q0 + i], hl[a0 + j]))
                seen[(gate, a, b)] = d
    rows = []
    for (gate, a, b), d in seen.items():
        band = bs[int(np.searchsorted(bs, d, side="left"))]
        pick = hashlib.sha1(f"{a}{b}".encode()).hexdigest()
        rows.append((band, pick, d, gate, a, b))
    rows.sort()
    out, per_band = [], {}
    for band, _pick, d, gate, a, b in rows:
        if per_band.get(band, 0) >= n:
            continue
        per_band[band] = per_band.get(band, 0) + 1
        row: dict[str, Any] = {"band": band, "distance": d, "text_a": first[(gate, a)], "text_b": first[(gate, b)]}
        for w, v in zip(es["within"], gate):
            row[w] = v
        if cost is not None:
            ca, cb = costs.get((gate, a)), costs.get((gate, b))
            row["unit_cost_a"] = float(np.median(ca)) if ca else math.nan
            row["unit_cost_b"] = float(np.median(cb)) if cb else math.nan
        out.append(row)
    cols = ["band", "distance", "text_a", "text_b", *es["within"]] + \
        (["unit_cost_a", "unit_cost_b"] if cost is not None else [])
    frame = pd.DataFrame(out, columns=cols)
    return frame.sort_values(["band", "distance", "text_a", "text_b"], kind="stable").reset_index(drop=True)



def _keys(lines: Any, menus: Any) -> Any:
    return lines.astype(str) + "@" + menus.map(_menu_text).astype(str)


def _buy_venue(cfg: Mapping) -> str:
    names = [v.get("venue") or "" for v in cfg.get("venues") or [] if v.get("side") in ("buy", "both")]
    return names[0] if len(names) == 1 else ""


def collapse(df: Any, cfg: Mapping, *, cost_col: str = "unit_cost", price_col: str = "unit_price",
             units_col: str | None = None, anchors: Any = None, features: Any = None,
             folder: Any = None) -> tuple[Any, Any]:
    """A line's options from its venue items."""
    _need_pandas()
    method = _supported(cfg)
    g = _g(cfg)
    for c in ("menu", cost_col):
        if c not in df.columns:
            raise GroupingError(f"the menu items have no `{c}` column")
    d = df.copy()
    emb_rows = None
    if "li_line" not in d.columns:
        if method == "embedding":
            line, dist, emb_rows, hs = _assign_embedding(d, cfg, anchors, "menu", None, folder)
            d["li_line"] = pd.Series(line, index=d.index, dtype=object)
            d["li_distance"] = pd.Series(dist, index=d.index, dtype=float)
        else:
            d["li_line"], d["li_distance"] = _assign(d, cfg, anchors, "menu")
    elif "li_distance" not in d.columns:
        d["li_distance"] = math.nan
        if method == "features" and anchors is not None:
            d["li_distance"] = _line_scores(d, cfg, anchors)
        elif method == "embedding" and anchors is not None:
            d["li_distance"] = _embedding_line_scores(d, cfg, anchors, folder)
    if method == "embedding":
        if emb_rows is None:
            hs, emb_rows = _embedded_rows(d, cfg, anchors, folder)
        d["li_text_h"] = pd.Series(hs, index=d.index, dtype=object)
        d["li_embedded"] = pd.Series(emb_rows, index=d.index, dtype=bool)
    item = _item_col(d, cfg, "menu")
    d["li_item"] = [_id_text(v) for v in d[item].tolist()] if item else [f"r{n}" for n in range(len(d))]
    d["li_units"] = pd.to_numeric(d[units_col], errors="coerce") if units_col else 1.0
    d["li_cost"] = pd.to_numeric(d[cost_col], errors="coerce")
    if d["li_cost"].isna().any() or d["li_units"].isna().any() or (d["li_units"] <= 0).any():
        raise GroupingError("every menu item needs a cost and a number of units above 0")
    d = d.sort_values(["menu", "li_line", "li_cost", "li_item"], kind="stable").reset_index(drop=True)
    grp = d.groupby(["menu", "li_line"], sort=False)
    d["li_rank"] = grp.cumcount() + 1
    d["li_q"] = grp["li_units"].cumsum()
    d["li_total"] = (d["li_units"] * d["li_cost"]).groupby([d["menu"], d["li_line"]], sort=False).cumsum()
    d["li_key"] = _keys(d["li_line"], d["menu"])
    agg = g.get("aggregate") or {}
    line: dict[str, Any] = {"line_members_n": grp["li_item"].transform("size"),
                            "li_cmin": grp["li_cost"].transform("min"), "li_cmax": grp["li_cost"].transform("max")}
    has_price = price_col in d.columns
    if has_price:
        px = pd.to_numeric(d[price_col], errors="coerce")
        how = {"median": "median", "min": "min", "anchor": "first"}.get(agg.get("price") or "median", "median")
        line["unit_price"] = px.groupby([d["menu"], d["li_line"]], sort=False).transform(how)
    if "unit_fee" in d.columns:
        line["unit_fee"] = pd.to_numeric(d["unit_fee"], errors="coerce").groupby(
            [d["menu"], d["li_line"]], sort=False).transform("median")
    skip = {*STRUCTURE, cost_col, price_col, units_col, item, "venue_item_id"}
    skip |= {lv.get("menu_column") for lv in ((g.get("id") or {}).get("levels")) or []}
    numeric = [c for c in df.columns if c not in skip and not str(c).startswith(PREFIX)
               and pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]
    dropped: list[str] = []
    if isinstance(features, Mapping):
        fcols = {c: h for c, h in features.items()}
    elif features is not None:
        fcols = {c: "median" for c in features}
    else:
        own_cols = [f.get("menu_column") for f in g.get("features") or []] + list(g.get("within") or [])
        fcols = {c: "median" for c in numeric if c in own_cols}
        dropped = [str(c) for c in numeric if c not in fcols]
    for c, h in fcols.items():
        if c in STRUCTURE or str(c).strip().lower() in OUTPUT_REFUSED or str(c).startswith(PREFIX):
            raise GroupingError(f"features: `{c}` is a structure, outcome or evidence column — never a feature of a "
                                f"line")
        if c not in d.columns:
            raise GroupingError(f"the menu items have no `{c}` column (features=)")
        if h not in ("median", "mean", "min", "max", "first"):
            raise GroupingError(f"features: `{h}` is not one of median, mean, min, max, first")
        line[c] = pd.to_numeric(d[c], errors="coerce").groupby([d["menu"], d["li_line"]], sort=False).transform(h)
    rows = pd.DataFrame({"menu": d["menu"], "key": d["li_key"]})
    if "T" in d.columns:
        rows["T"] = grp["T"].transform("first")
    q = d["li_q"]
    rows["qty"] = q.astype("int64") if bool(((q % 1) == 0).all()) else q.astype(float)
    rows["unit_cost"] = d["li_total"] / d["li_q"]
    for c in ("unit_price", "unit_fee"):
        if c in line:
            rows[c] = line[c]
    for c in fcols:
        rows[c] = line[c]
    rows["line_members_n"] = line["line_members_n"].astype("int64")
    cmin = line["li_cmin"]
    rows["line_cost_spread"] = ((line["li_cmax"] - cmin) / cmin.where(cmin > 0)).fillna(0.0)
    cap = agg.get("max_options")
    if cap:
        rows = rows[d["li_rank"] <= int(cap)]
    rows = rows.reset_index(drop=True)
    if dropped:
        rows.attrs["dropped_columns"] = dropped
    members = pd.DataFrame({"menu": d["menu"]})
    if "T" in d.columns:
        members["T"] = d["T"]
    members["key"] = d["li_key"]
    members["li_line"] = d["li_line"].astype(str)
    members["li_rank"] = d["li_rank"].astype("int64")
    members["venue"] = d["venue"].astype(str) if "venue" in d.columns else _buy_venue(cfg)
    members["venue_item_id"] = d["li_item"]
    members["units"] = d["li_units"]
    members["unit_cost"] = d["li_cost"]
    if has_price:
        members["unit_price"] = pd.to_numeric(d[price_col], errors="coerce")
    members["li_distance"] = d["li_distance"]
    if method == "embedding":
        members["li_text_h"] = d["li_text_h"].astype(object)
        members["li_embedded"] = d["li_embedded"].astype(bool)
    keep = ["unit_fee", "seen_at", "url", "title", "opening_event_id"]
    keep += [lv.get("menu_column") for lv in ((g.get("id") or {}).get("levels")) or []]
    keep += list(g.get("within") or []) + [f.get("menu_column") for f in g.get("features") or []]
    if method == "embedding":
        keep += _espec(cfg)["text"]
    for c in dict.fromkeys(keep):
        if c and c in d.columns and c not in members.columns:
            members[c] = d[c]
    return rows, members.reset_index(drop=True)



def disappearances(before: Any, after: Any, *, at: float, id_col: str = "listing_id",
                   price_col: str = "price", reliable: bool = True, cancelled=()) -> Any:
    """Candidate demand from two ordered snapshots of the same feed, one row per vanished offer."""
    if not reliable:
        result = before.iloc[:0].copy()
    else:
        prev = before[id_col].astype("string").str.strip()
        seen = after[id_col].astype("string").str.strip()
        removed = {str(v).strip() for v in cancelled}
        lost = prev.notna() & prev.ne("") & ~prev.isin(seen) & ~prev.isin(removed)
        result = before.loc[lost].copy()
        if prev[lost].duplicated().any():
            raise GroupingError("supply one last observation per listing in the earlier snapshot")
    if "T" in result and (pd.to_numeric(result["T"], errors="coerce") > at).any():
        raise GroupingError("absence cannot precede the last observation")
    result["evidence_price"] = (pd.to_numeric(result[price_col], errors="coerce")
                                if price_col in result else np.nan)
    result["T"] = at
    result["sale_source"] = "speculated"
    return result


def _event_id(value: Any) -> str:
    """Opaque source-scoped event IDs do not follow item grouping conventions."""
    return "" if _null(value) else str(value)


def _sale_frame(sales_raw: Any, id_col: str | None, drop_ids: Any) -> tuple[Any, int]:
    if sales_raw is None:
        sales_raw = pd.DataFrame({"T": []})
    if "T" not in sales_raw.columns:
        raise GroupingError("the raw sales have no `T` column (the period of each sale, on the menus' clock)")
    s = sales_raw.reset_index(drop=True).copy()
    s = s[[c for c in s.columns if not str(c).startswith(PREFIX)]]
    col = id_col or next((c for c in ("sale_id", "fill_id") if c in s.columns), None)
    if col and col not in s.columns:
        raise GroupingError(f"the raw sales have no `{col}` column (id_col=)")
    ids = s[col].map(_event_id).tolist() if col else [""] * len(s)
    real = set(ids)
    for n, value in enumerate(ids):
        if not value:
            name = f"r{n}"
            while name in real:
                name = "_" + name
            ids[n] = name
    s["li_sale"] = ids
    if s.empty:
        s["li_sale"] = pd.Series(index=s.index, dtype=object)
    if s["li_sale"].duplicated().any():
        raise GroupingError("two raw sales carry one id: every sale is one row")
    drop = real.intersection(_event_id(v) for v in drop_ids or ())
    dropped = int(s["li_sale"].isin(drop).sum()) if drop else 0
    if dropped:
        s = s[~s["li_sale"].isin(drop)].reset_index(drop=True)
    s["li_T"] = pd.to_numeric(s["T"], errors="coerce")
    s["li_qty"] = pd.to_numeric(s["qty"], errors="coerce") if "qty" in s.columns else 1.0
    if s["li_T"].isna().any() or s["li_qty"].isna().any() or (s["li_qty"] <= 0).any():
        raise GroupingError("every raw sale needs its period `T` and a quantity above 0")
    return s, dropped


def _menu_times(lines: Any) -> Any:
    for c in ("menu", "T", "li_line"):
        if c not in lines.columns:
            raise GroupingError(f"`lines` has no `{c}` column — pass the members frame collapse() returned")
    mt = lines[["menu", "T"]].drop_duplicates()
    mt = mt.assign(li_Tm=pd.to_numeric(mt["T"], errors="coerce"))
    if mt["menu"].duplicated().any() or mt["li_Tm"].isna().any():
        raise GroupingError("every menu has ONE decision time `T`")
    return mt[["menu", "li_Tm"]]


def _window_join(sk: Any, key: str, R: Any, mt: Any, base: list, delivery: float, horizon: float) -> Any:
    cols = list(dict.fromkeys(base + [key, "menu", "li_line", "li_Tm"]))
    if not len(sk) or not len(R):
        return pd.DataFrame(columns=cols)
    ss = sk[list(dict.fromkeys(base + [key]))].assign(li_pos=np.arange(len(sk))).sort_values("li_T", kind="stable")
    tarr = ss["li_T"].to_numpy(dtype=float)
    Rk = R[list(dict.fromkeys([key, "menu", "li_line", "li_Tm"]))].assign(li_rpos=np.arange(len(R)))
    by_menu = {m: x for m, x in Rk.groupby("menu", sort=False)}
    parts = []
    for menu, tm in zip(mt["menu"].tolist(), mt["li_Tm"].tolist()):
        Rm = by_menu.get(menu)
        if Rm is None:
            continue
        lo = int(np.searchsorted(tarr, tm + delivery - EPS, side="left"))
        hi = int(np.searchsorted(tarr, tm + horizon + EPS, side="right"))
        if hi <= lo:
            continue
        one = ss.iloc[lo:hi].merge(Rm, on=key)
        if len(one):
            parts.append(one)
    if not parts:
        return pd.DataFrame(columns=cols)
    hit = pd.concat(parts, ignore_index=True).sort_values(["li_pos", "li_rpos"], kind="stable")
    return hit[cols].reset_index(drop=True)


def _tape(sales_raw: Any, lines: Any, cfg: Mapping, *, horizon: float, delivery: float = 0, drop_ids: Any = (),
          anchors: Any = None, id_col: str | None = None, share_col: str | None = None,
          folder: Any = None) -> tuple[Any, Any, dict]:
    _need_pandas()
    method = _supported(cfg)
    g = _g(cfg)
    horizon, delivery = float(horizon), float(delivery)
    if not horizon > 0 or delivery < 0 or delivery > horizon:
        raise GroupingError("horizon: above 0; delivery: from 0 up to the horizon")
    s, dropped = _sale_frame(sales_raw, id_col, drop_ids)
    if share_col is not None:
        if share_col not in s.columns:
            raise GroupingError(f"the raw sales have no `{share_col}` column (share_col=: our share of each sale)")
        sh = pd.to_numeric(s[share_col], errors="coerce")
        if sh.isna().any() or (sh < 0).any() or (sh > 1).any():
            raise GroupingError("our share of each raw sale (share_col=) is a number from 0 to 1 — shares() computes "
                                "it from the competition table")
        s["li_share"] = sh.to_numpy(dtype=float)
    else:
        s["li_share"] = 1.0
    mt = _menu_times(lines)
    L = lines[["menu", "li_line"]].drop_duplicates().merge(mt, on="menu")
    L["li_line"] = L["li_line"].astype(str)
    by = "id"
    if method == "features":
        by = g.get("sales_by") or "features"
    elif method == "embedding":
        by = g.get("sales_by") or "member"
    base = ["li_sale", "li_T", "li_qty", "li_share"]
    if by == "member":
        col = next((v.get("id_column") for v in cfg.get("venues") or [] if v.get("side") in ("buy", "both")
                    and v.get("id_column")), None) or "venue_item_id"
        scol = col if col in s.columns else ("venue_item_id" if "venue_item_id" in s.columns else None)
        if scol is None or "venue_item_id" not in lines.columns:
            raise GroupingError(f"sales are matched by the venue item: the raw sales need the `{col}` column")
        s["li_item"] = [norm_id(v) for v in s[scol].tolist()]
        M = lines[["menu", "li_line", "venue_item_id"]].copy()
        M["li_item"] = [norm_id(v) for v in M["venue_item_id"].tolist()]
        M = M[M["li_item"] != ""].drop_duplicates(["menu", "li_item"]).merge(mt, on="menu")
        M["li_line"] = M["li_line"].astype(str)
        hit = _window_join(s[s["li_item"] != ""], "li_item", M, mt, base, delivery, horizon)
        hit["li_distance"] = 0.0
    elif by == "features":
        sp = _spec(cfg)
        offers = lines.groupby("menu", sort=False).indices
        gates, nums = _canon_frame(s, sp, "sales")
        order = np.argsort(s["li_T"].to_numpy(dtype=float), kind="stable")
        tarr = s["li_T"].to_numpy(dtype=float)[order]
        take, tmenu, tline, ttm, tdist = [], [], [], [], []
        for menu, tm in zip(mt["menu"].tolist(), mt["li_Tm"].tolist()):
            lo = int(np.searchsorted(tarr, tm + delivery - EPS, side="left"))
            hi = int(np.searchsorted(tarr, tm + horizon + EPS, side="right"))
            if hi <= lo:
                continue
            here = lines.iloc[offers[menu]]
            own = _Blocks(len(sp["tol"]))
            same = zip(*_canon_frame(here, sp, "menu"), here["li_line"].astype(str).tolist())
            for gt, x, line in dict.fromkeys(same):
                if gt is not None and x is not None:
                    own.add(gt, x, line, tm, "")
            near: dict[tuple, tuple | None] = {}
            for r in sorted(order[lo:hi].tolist()):
                k2 = (gates[r], nums[r])
                if None in k2:
                    continue
                if k2 not in near:
                    near[k2] = own.nearest(*k2, sp, tm)
                if near[k2] is None:
                    continue
                take.append(r), tmenu.append(menu), tline.append(near[k2][0]), ttm.append(tm), tdist.append(near[k2][1])
        hit = s.iloc[take][base].reset_index(drop=True)
        hit["menu"] = pd.Series(tmenu, dtype=mt["menu"].dtype if len(tmenu) else object)
        hit["li_line"] = pd.Series(tline, dtype=object)
        hit["li_Tm"] = pd.Series(ttm, dtype=float)
        hit["li_distance"] = pd.Series(tdist, dtype=float)
    elif by == "embedding":
        if anchors is None:
            raise GroupingError("an embedding rule needs its anchors: tape(…, anchors=G.anchors(all_items, cfg))")
        blocks = anchors if isinstance(anchors, _EBlocks) else _eblocks_of(anchors, cfg, _vec_folder(anchors, folder))
        anchors = blocks
        have = {m: set(x) for m, x in L.groupby("menu", sort=False)["li_line"]}
        texts = text_of(s, cfg, "sales")
        keys = _embedding_keys(s, cfg, "sales", texts)
        tms = np.sort(mt["li_Tm"].to_numpy(dtype=float))
        sT0 = s["li_T"].to_numpy(dtype=float)
        need = ((np.searchsorted(tms, sT0 - delivery + EPS, side="right")
                 - np.searchsorted(tms, sT0 - horizon - EPS, side="left")) > 0) if len(tms) else \
            np.zeros(len(s), dtype=bool)
        cands, _ok = _ranked_keys(blocks, keys, texts, need.tolist())
        order = np.argsort(s["li_T"].to_numpy(dtype=float), kind="stable")
        tarr = s["li_T"].to_numpy(dtype=float)[order]
        take, tmenu, tline, ttm, tdist = [], [], [], [], []
        for menu, tm in zip(mt["menu"].tolist(), mt["li_Tm"].tolist()):
            lo = int(np.searchsorted(tarr, tm + delivery - EPS, side="left"))
            hi = int(np.searchsorted(tarr, tm + horizon + EPS, side="right"))
            lines_m = have.get(menu, ())
            if hi <= lo or not lines_m:
                continue
            for r in sorted(order[lo:hi].tolist()):
                k2 = keys[r]
                if k2 is None:
                    continue
                first = next((c for c in cands.get(k2, ()) if c[1] in lines_m and c[2] <= tm), None)
                if first is None:
                    continue
                take.append(r), tmenu.append(menu), tline.append(first[1]), ttm.append(tm), tdist.append(first[0])
        hit = s.iloc[take][base].reset_index(drop=True)
        hit["menu"] = pd.Series(tmenu, dtype=mt["menu"].dtype if len(tmenu) else object)
        hit["li_line"] = pd.Series(tline, dtype=object)
        hit["li_Tm"] = pd.Series(ttm, dtype=float)
        hit["li_distance"] = pd.Series(tdist, dtype=float)
    else:
        ls, ds = _assign(s, cfg, None, "sales")
        s["li_line"] = ls.astype(str)
        hit = _window_join(s[~s["li_line"].str.startswith(OWN)], "li_line", L, mt, base, delivery, horizon)
        hit["li_distance"] = 0.0
    if len(hit):
        hit = hit[(hit["li_T"] >= hit["li_Tm"] + delivery - EPS) & (hit["li_T"] <= hit["li_Tm"] + horizon + EPS)]
    if len(hit) and "opening_event_id" in lines.columns:
        col = id_col or next((c for c in ("sale_id", "fill_id") if c in s.columns), None)
        if col:
            ids = s[col].map(_event_id)
            openings = pd.MultiIndex.from_arrays([lines["menu"], lines["opening_event_id"].map(_event_id)])
            events = pd.MultiIndex.from_arrays([hit["menu"], hit["li_sale"]])
            hit = hit[~(hit["li_sale"].isin(ids[ids != ""]) & events.isin(openings))]
    if len(hit) and hit.duplicated(["li_sale", "menu"]).any():
        raise GroupingError("a raw sale reached two lines of one menu — report this: the kit's rule forbids it")
    hit = hit.reset_index(drop=True)
    hit["key"] = _keys(hit["li_line"], hit["menu"]) if len(hit) else pd.Series([], dtype=object)
    q_raw = pd.to_numeric(hit["li_qty"], errors="coerce").astype(float) if len(hit) else pd.Series([], dtype=float)
    q_share = pd.to_numeric(hit["li_share"], errors="coerce").astype(float) if len(hit) else \
        pd.Series([], dtype=float)
    assigned = pd.DataFrame({"menu": hit["menu"], "li_line": hit["li_line"], "key": hit["key"],
                             "sale_id": hit["li_sale"], "T": hit["li_T"],
                             "qty": q_raw * q_share if share_col is not None else hit["li_qty"],
                             "li_distance": hit["li_distance"]})
    if share_col is not None:
        assigned["market_qty"] = q_raw.to_numpy()
        assigned = assigned[assigned["qty"] > EPS].reset_index(drop=True)
    rule_cols: list = list(g.get("within") or [])
    if method == "product_id":
        idp = g.get("id") or {}
        rule_cols.append(((idp.get("levels") or [{}])[int(idp.get("level") or 0)]).get("sales_column"))
    elif method == "features":
        rule_cols += [f.get("sales_column") or f.get("menu_column") for f in g.get("features") or []]
    elif method == "embedding" and by == "embedding":
        rule_cols += _espec(cfg)["sales_text"]
    else:
        rule_cols.append(_item_col(s, cfg, "sales"))
    extra = [c for c in dict.fromkeys(("price", "sale_source", "sale_method", "venue", *rule_cols))
             if c and c in s.columns and c not in assigned.columns]
    if extra:
        assigned = assigned.merge(s[["li_sale", *extra]].rename(columns={"li_sale": "sale_id"}), on="sale_id",
                                  how="left")
    out = pd.DataFrame({"key": assigned["key"], "T": assigned["T"], "qty": assigned["qty"]})
    if len(out) and bool(((out["qty"] % 1) == 0).all()):
        out["qty"] = out["qty"].astype("int64")
    for c in ("price", "sale_source", "sale_method"):
        if c in assigned.columns:
            out[c] = assigned[c]
    ts = s.sort_values("li_T", kind="stable")
    tarr = ts["li_T"].to_numpy(dtype=float)
    cum = np.concatenate([[0.0], np.cumsum(ts["li_qty"].to_numpy(dtype=float))])
    tm = mt["li_Tm"].to_numpy(dtype=float)
    lo = np.searchsorted(tarr, tm + delivery - EPS, side="left")
    hi = np.searchsorted(tarr, tm + horizon + EPS, side="right")
    window = {_menu_text(m): float(cum[h] - cum[l_]) for m, l_, h in zip(mt["menu"].tolist(), lo, hi)}
    taped = {_menu_text(m): float(v) for m, v in assigned.groupby("menu", sort=False)["qty"].sum().items()} \
        if len(assigned) else {}
    msorted = np.sort(tm)
    sT = s["li_T"].to_numpy(dtype=float)
    in_window = (np.searchsorted(msorted, sT - delivery + EPS, side="right")
                 - np.searchsorted(msorted, sT - horizon - EPS, side="left")) > 0 if len(msorted) else \
        np.zeros(len(s), dtype=bool)
    got = set(assigned["sale_id"].tolist())
    is_got = s["li_sale"].isin(got).to_numpy()
    events = int(is_got.sum())
    units = lines.groupby(["menu", "li_line"], sort=False)["units"].sum() if "units" in lines.columns else \
        lines.groupby(["menu", "li_line"], sort=False).size().astype(float)
    sat = 0.0
    if len(assigned):
        per = assigned.groupby(["menu", "li_line"], sort=False)["qty"].sum()
        cap = units.reindex(per.index)
        many = cap >= 2 - EPS
        sat = float((per[many] >= cap[many] - EPS).mean()) if bool(many.any()) else 1.0
    stats = {"raw_sales": int(len(s)), "raw_units": float(s["li_qty"].sum()),
             "tape_units": float(assigned.drop_duplicates("sale_id")["qty"].sum()) if share_col is not None
             else float(s["li_qty"].to_numpy(dtype=float)[is_got].sum()),
             "share_applied": share_col is not None,
             "market_units_taped": float(s["li_qty"].to_numpy(dtype=float)[is_got].sum()),
             "tape_rows": int(len(out)), "assigned": events,
             "unassigned": int((in_window & ~is_got).sum()), "in_window": int(in_window.sum()),
             "distinct_sale_events": events, "rows_per_event": round(len(out) / events, 6) if events else 0.0,
             "saturated_share": round(sat, 6), "dropped_own": dropped, "window_units": window,
             "taped_by_menu": taped}
    return out, assigned, stats


def _match_kind(cfg: Mapping) -> str:
    g = _g(cfg)
    if g["method"] == "features":
        return "group_features"
    if g["method"] == "embedding":
        return "group_embedding"
    if g["method"] == "product_id":
        idp = g.get("id") or {}
        lv = (idp.get("levels") or [{}])[int(idp.get("level") or 0)]
        return ID_MATCH.get(lv.get("kind") or "", "same_product_variant")
    return "same_listing"


_TAPES: dict[str, dict] = {}
_TAPES_KEPT = 8


def _keep_tape(info: dict) -> str:
    token = f"li_tape:{len(_TAPES) + 1}:{id(info):x}"
    _TAPES[token] = info
    for old in list(_TAPES)[:-_TAPES_KEPT]:
        _TAPES.pop(old, None)
    return token


def tape_info(tape_frame: Any) -> dict | None:
    if isinstance(tape_frame, Mapping):
        return dict(tape_frame)
    token = tape_frame if isinstance(tape_frame, str) else (getattr(tape_frame, "attrs", None) or {}).get("li_tape")
    if isinstance(token, Mapping):
        return dict(token)
    return _TAPES.get(token) if isinstance(token, str) else None


def tape(sales_raw: Any, lines: Any, cfg: Mapping, *, horizon: float, delivery: float = 0, drop_ids: Any = (),
         anchors: Any = None, folder: Any = ".", id_col: str | None = None, share_col: str | None = None) -> Any:
    """The sales tape of the lines."""
    out, assigned, stats = _tape(sales_raw, lines, cfg, horizon=horizon, delivery=delivery, drop_ids=drop_ids,
                                 anchors=anchors, id_col=id_col, share_col=share_col, folder=folder)
    out.attrs["li_tape"] = _keep_tape({"assigned": assigned, "stats": stats,
                                       "fingerprint": str(cfg.get("fingerprint") or ""),
                                       "keys_hash": keys_hash(out, "sales")})
    if folder is not None:
        ev = assigned.groupby(["menu", "key"], sort=False)["li_distance"].max().reset_index() if len(assigned) \
            else pd.DataFrame({"menu": [], "key": [], "li_distance": []})
        ev["match_kind"] = _match_kind(cfg)
        if _g(cfg)["method"] == "embedding":
            thr = _espec(cfg)["threshold"] or 1.0
            ev["similarity"] = (1.0 - ev["li_distance"].fillna(0.0) / thr).clip(0.0, 1.0)
        else:
            ev["similarity"] = (1.0 - ev["li_distance"].fillna(0.0)).clip(0.0, 1.0)
        _write_frame(pathlib.Path(folder) / EVIDENCE_STEM, ev[["menu", "key", "match_kind", "similarity"]])
    return out



def share_of(mode: str, competitors: Any, fraction: Any = None) -> float | None:
    try:
        n = float(competitors)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n) or n < 0:
        return None
    if mode == "equalize":
        return 1.0 / (n + 1.0)
    if mode == "preserve":
        try:
            f = float(fraction) if fraction is not None else PRESERVE_FRACTION
        except (TypeError, ValueError):
            f = PRESERVE_FRACTION
        f = f if 0 < f <= 1 else PRESERVE_FRACTION
        return 1.0 if n <= f else f / n
    return None


def shares(sales_raw: Any, competition: Any, mode: str, *, item_col: str, fraction: Any = None) -> Any:
    _need_pandas()
    if mode not in ("equalize", "preserve"):
        raise GroupingError("shares() computes equalize and preserve; under dump give each sale your own share")
    for c in ("item", "start", "end", "competitors"):
        if c not in competition.columns:
            raise GroupingError(f"the competition table has no `{c}` column")
    if item_col not in sales_raw.columns or "T" not in sales_raw.columns:
        raise GroupingError(f"the raw sales need `{item_col}` and `T`")
    comp = pd.DataFrame({"li_item": [norm_id(v) for v in competition["item"].tolist()],
                         "li_s": pd.to_numeric(competition["start"], errors="coerce").to_numpy(),
                         "li_e": pd.to_numeric(competition["end"], errors="coerce").to_numpy(),
                         "li_n": pd.to_numeric(competition["competitors"], errors="coerce").to_numpy()})
    by = {k: g.sort_values("li_s") for k, g in comp.groupby("li_item", sort=False)}
    out, lost = [], []
    for item, t in zip([norm_id(v) for v in sales_raw[item_col].tolist()],
                       pd.to_numeric(sales_raw["T"], errors="coerce").tolist()):
        g = by.get(item)
        hit = g[(g["li_s"] <= t) & (t < g["li_e"])] if g is not None and t == t else None
        if hit is None or not len(hit):
            out.append(float("nan"))
            lost.append(item)
            continue
        out.append(share_of(mode, hit["li_n"].iloc[0], fraction))
    if lost:
        raise GroupingError(f"{len(lost)} raw sale(s) have no competition row for their item and period (e.g. item "
                            f"{lost[0]!r}): preserve the observations and supply readings for aggregate allocation")
    return pd.Series(out, index=sales_raw.index, dtype=float)



def _p90(values: Any) -> float:
    v = pd.to_numeric(pd.Series(values), errors="coerce").dropna()
    return round(float(v.quantile(0.9)), 6) if len(v) else 0.0


def preview(menus_raw: Any, sales_raw: Any, cfg_new: Mapping, *, horizon: float, delivery: float = 0,
            folder: Any = ".", save: bool = False) -> dict:
    _need_pandas()
    method = _supported(cfg_new)
    if save:
        save_preview(menus_raw, sales_raw, folder, horizon=horizon, delivery=delivery)
    d = menus_raw[[c for c in menus_raw.columns if not str(c).startswith(PREFIX) and c != "key"]].copy()
    unembedded = None
    if method == "embedding":
        A = _EBlocks(_vecs(cfg_new, folder), _espec(cfg_new))
        _embedding_build(d, cfg_new, A)
        line, dist, emb, _hs = _assign_embedding(d, cfg_new, A, "menu", None, folder)
        d["li_line"] = pd.Series(line, index=d.index, dtype=object)
        d["li_distance"] = pd.Series(dist, index=d.index, dtype=float)
        unembedded = int(sum(1 for e in emb if not e))
    else:
        A = _build_anchors(d, cfg_new, None)[0] if method == "features" else None
        d["li_line"], d["li_distance"] = _assign(d, cfg_new, A, "menu")
    rows, members = collapse(d, cfg_new, units_col="units" if "units" in d.columns else None, anchors=A,
                             features=[], folder=folder)
    task = members["menu"].map(_is_task)
    hist = members[~task]
    per_menu = hist.groupby("menu", sort=False)["li_line"].nunique() if len(hist) else pd.Series([], dtype=float)
    opts = rows.groupby(["menu", "key"], sort=False).size()
    n_lines = int(len(opts))
    hist_lines = set(hist["li_line"].tolist())
    task_lines = set(members[task]["li_line"].tolist())
    out = {"lines_per_menu_min": int(per_menu.min()) if len(per_menu) else 0,
           "lines_per_menu_median": float(per_menu.median()) if len(per_menu) else 0.0,
           "rows_after": int(len(rows)), "deals_2q": int((opts >= 2).sum()),
           "single_share": round(float((opts == 1).mean()), 6) if n_lines else 0.0,
           "saturated_share": 0.0, "gain_share": 0.0, "cost_spread_p90": _p90(
               rows.drop_duplicates(["menu", "key"])["line_cost_spread"]),
           "distinct_sale_events": 0, "rows_per_event": 0.0,
           "ungroupable": int(members["li_line"].astype(str).str.startswith(OWN).sum()),
           "unassigned_share": 0.0,
           "new_line_share": round(len(task_lines - hist_lines) / len(task_lines), 6) if task_lines else 0.0}
    if unembedded is not None:
        out["unembedded"] = unembedded
        out["ungroupable"] = max(0, out["ungroupable"] - unembedded)
    if sales_raw is None or not len(sales_raw) or not len(members):
        return out
    _t, assigned, st = _tape(sales_raw, members, cfg_new, horizon=horizon, delivery=delivery, anchors=A,
                             folder=folder)
    out.update(saturated_share=st["saturated_share"], distinct_sale_events=st["distinct_sale_events"],
               rows_per_event=st["rows_per_event"],
               unassigned_share=round(st["unassigned"] / st["in_window"], 6) if st["in_window"] else 0.0)
    if len(assigned) and n_lines:
        usual = pd.to_numeric(members["unit_cost"], errors="coerce").groupby(
            [members["menu"], members["li_line"]], sort=False).median()
        if "price" in assigned.columns:
            best = pd.to_numeric(assigned["price"], errors="coerce").groupby(
                [assigned["menu"], assigned["li_line"]], sort=False).median()
        elif "unit_price" in rows.columns:
            best = rows.drop_duplicates(["menu", "key"]).set_index("key")["unit_price"]
            sold = assigned.drop_duplicates(["menu", "li_line"]).set_index(["menu", "li_line"])["key"]
            best = sold.map(best)
        else:
            best = None
        if best is not None:
            cost = usual.reindex(best.index)
            out["gain_share"] = round(float((best > cost).sum()) / n_lines, 6)
    return out


def _write_any(stem: pathlib.Path, df: Any) -> pathlib.Path:
    """_write_frame; a column parquet cannot hold as it is (mixed values) is written as text."""
    try:
        return _write_frame(stem, df)
    except (TypeError, ValueError, NotImplementedError, OverflowError):
        d = df.copy()
        for c in d.columns:
            if d[c].dtype == object:
                d[c] = pd.Series([None if _null(v) else _cell_text(v) for v in d[c].tolist()], index=d.index,
                                 dtype=object)
        return _write_frame(stem, d)


def _window_number(v: Any) -> float | None:
    """A sales-window length for meta.json: a finite number from 0, else None (not known)."""
    n = _numv(v)
    return n if n is not None and n >= 0 else None


def save_preview(menus_raw: Any, sales_raw: Any = None, folder: Any = ".", *, horizon: Any = None,
                 delivery: Any = None) -> dict:
    _need_pandas()
    lack = [c for c in ("menu", "T", "unit_cost") if c not in menus_raw.columns]
    if lack:
        raise GroupingError(f"the items saved for the app's preview need {', '.join('`' + c + '`' for c in lack)}")
    folder = pathlib.Path(folder)
    base = folder / PREVIEW_DIR
    items = menus_raw[[c for c in menus_raw.columns if not str(c).startswith(PREFIX)]]
    ip = _write_any(base / "items", items)
    sp = None
    sales = None
    if sales_raw is not None:
        sales = sales_raw[[c for c in sales_raw.columns if not str(c).startswith(PREFIX)]]
        sp = _write_any(base / "sales", sales)
    else:
        for suffix in SUFFIXES:
            old = base / f"sales{suffix}"
            if old.is_file():
                old.unlink()
    meta = {"version": 1, "written_at": time.time(), "items": ip.relative_to(folder).as_posix(),
            "sales": sp.relative_to(folder).as_posix() if sp is not None else "",
            "columns": [str(c) for c in items.columns],
            "sales_columns": [str(c) for c in sales.columns] if sales is not None else [],
            "items_rows": int(len(items)), "sales_rows": int(len(sales)) if sales is not None else 0,
            "horizon": _window_number(horizon), "delivery": _window_number(delivery)}
    _atomic_bytes(base / "meta.json", (json.dumps(meta, indent=1, ensure_ascii=False) + "\n").encode())
    return meta



def _table_file(folder: pathlib.Path, table: str) -> str:
    try:
        names = sorted(p.name for p in (folder / "data").glob(f"{table}.*")
                       if p.is_file() and p.name.split(".", 1)[1] in ("parquet", "csv", "jsonl", "json", "csv.gz"))
    except OSError:
        names = []
    return next((n for n in names if n.endswith(".parquet")), names[0] if names else "")


def _venue_check(frame: Any, cfg: Mapping) -> None:
    if frame is None or "venue" not in frame.columns:
        return
    known = {(v.get("venue") or "").strip().casefold() for v in cfg.get("venues") or []}
    seen = {str(v).strip() for v in frame["venue"].dropna().unique().tolist()}
    bad = sorted(v for v in seen if v and v.casefold() not in known and v != "nan")
    if bad:
        raise GroupingError(f"the venue {bad[0]!r} is not one of the instrument's venues "
                            f"({', '.join(sorted(v.get('venue') or '' for v in cfg.get('venues') or []))}): add it "
                            f"on the Instrument tab or fix the build")


def _column_check(df_out: Any) -> None:
    bad = sorted(str(c) for c in df_out.columns
                 if str(c).startswith(PREFIX) or str(c).strip().lower() in OUTPUT_REFUSED)
    if bad:
        raise GroupingError(f"the output carries {', '.join('`' + c + '`' for c in bad)}: the kit's working columns "
                            f"(li_…) and the reconstruction evidence names never go into a request table")


def _member_keys(folder: pathlib.Path, fp: str, table: str) -> set | None:
    p = _find(folder / MEMBERS_DIR / fp / table)
    if p is None:
        return None
    return _distinct_text(p, "key")


def _record_setup(table, cfg, folder, aggregate_script):
    _need_pandas()
    _supported(cfg)
    if table not in TABLES:
        raise GroupingError(f"table: one of {', '.join(TABLES)}")
    fp = str(cfg.get("fingerprint") or "")
    if len(fp) != 16:
        raise GroupingError("the config carries no rule id (`fingerprint`): load it with G.load()")
    folder = pathlib.Path(folder)
    g = _g(cfg)
    agg_sha = ""
    if (g.get("aggregate") or {}).get("rule") == "custom":
        if aggregate_script is None or not pathlib.Path(aggregate_script).is_file():
            raise GroupingError("the record says the build aggregates a line's options itself: pass "
                                "aggregate_script=<that script>")
        agg_sha = _sha_file(pathlib.Path(aggregate_script))
    ap = aframe = None
    emb_pin = None
    if g["method"] == "embedding":
        es = _espec(cfg)
        emb_pin = es["pin"]
        have_pin = store_pin(es["store"], folder)
        if have_pin != emb_pin:
            raise GroupingError(f"the store is not the one this rule was recorded with (the store {es['store']!r} is "
                                f"{have_pin!r}; the rule's model_version is {emb_pin!r}): record the rule with "
                                f"model_version = G.store_pin(cfg) and build again, or embed into the store it names")
    if g["method"] in ("features", "embedding"):
        ap = _find(folder / ANCHORS_STEM)
        if ap is not None:
            aframe = _read_frame(ap, ("rule",) if g["method"] == "features" else
                                 ("rule", "pin", *_espec(cfg)["within"]))
            if _anchors_rule(aframe) not in (fp, None):
                raise GroupingError("the anchors were built under another rule: run anchors(all_items, cfg) again "
                                    "and rebuild the lines, then record")
            if emb_pin is not None and len(aframe) and ("pin" not in aframe.columns or {
                    "" if _null(v) else str(v) for v in aframe["pin"].tolist()} != {emb_pin}):
                raise GroupingError("the anchors were built from another store (another pin): run "
                                    "anchors(all_items, cfg) again and rebuild the lines, then record")
    return fp, g, agg_sha, ap, aframe, emb_pin


def _check_ungroupable(own, count, cfg):
    limit = _cal(cfg, "ungroupable_max")
    if count and own / count > limit:
        raise GroupingError(f"{own} of {count} items have no id or fit no line ({own / count:.0%}; at most "
                            f"{limit:.0%}): fix the id column or the rule before building")


def _menu_record(table, df_out, members, cfg, folder, prev, fp, g, emb_pin, entry, *, streaming=False):
    if members is None or "li_line" not in members.columns or "menu" not in members.columns:
        raise GroupingError("record needs the members frame collapse() returned")
    for c in ("menu", "key", "qty"):
        if c not in df_out.columns:
            raise GroupingError(f"the {table} table has no `{c}` column")
    unembedded = 0
    mem = members.copy()
    if g["method"] == "product_id":
        try:
            again = _assign(mem, cfg, None, "menu")[0].astype(str)
        except GroupingError:
            again = None
        if again is not None:
            was = mem["li_line"].astype(str)
            grouped = ~again.str.startswith(OWN)
            bad = (grouped & (was != again)) | (~grouped & ~was.str.startswith(OWN))
            if bool(bad.any()):
                eg = mem["venue_item_id"][bad].astype(str).tolist()[:3] if "venue_item_id" in mem.columns else []
                raise GroupingError(f"{int(bad.sum())} item(s) sit on another line than the rule gives"
                                    f"{' (e.g. ' + ', '.join(eg) + ')' if eg else ''}: a line is "
                                    f"G.line_of(items, cfg), never set by hand")
    mem["key"] = _keys(mem["li_line"], mem["menu"])
    out_menus = {_menu_text(m) for m in df_out["menu"].unique().tolist()}
    have = {_menu_text(m) for m in mem["menu"].unique().tolist()}
    counts = {fp: len(out_menus)}
    lack = out_menus - have
    if lack and streaming:
        raise GroupingError("missing menu members")
    if lack:
        old_p = _find(folder / MEMBERS_DIR / fp / table)
        if old_p is not None:
            old = _read_frame(old_p)
            old = old[old["menu"].map(_menu_text).isin(lack)]
            if len(old):
                mem = pd.concat([mem, old], ignore_index=True)
                lack -= {_menu_text(m) for m in old["menu"].unique().tolist()}
        if lack:
            other = str(prev.get("fingerprint") or "")
            if not other or other == fp:
                raise GroupingError(f"{len(lack)} menu(s) of the {table} table have no members (e.g. menu "
                                    f"{sorted(lack)[0]}): every menu is built with the kit")
            counts = {fp: len(out_menus) - len(lack), other: len(lack)}
    chk = df_out[~df_out["menu"].map(_menu_text).isin(lack)] if lack else df_out
    pair = chk["menu"].map(_menu_text).astype(str) + "\x1f" + chk["key"].astype(str)
    known_pairs = set((mem["menu"].map(_menu_text).astype(str) + "\x1f" + mem["key"].astype(str)).tolist())
    stray = sorted(set(pair.tolist()) - known_pairs)
    if stray:
        raise GroupingError(f"{len(stray)} key(s) are not the key of a line on their menu (e.g. "
                            f"{stray[0].split(chr(31))[1]!r} on menu {stray[0].split(chr(31))[0]}): a key is "
                            f"G.key_of(line, menu)")
    trip = pair + "\x1f" + chk["qty"].map(_numtext).astype(str)
    if trip.duplicated().any():
        one = trip[trip.duplicated()].iloc[0].split("\x1f")
        raise GroupingError(f"(menu {one[0]}, key {one[1]!r}, qty {one[2]}) is in the table twice: every option "
                            f"is one row")
    units = pd.to_numeric(mem["units"], errors="coerce").fillna(0.0) if "units" in mem.columns else \
        pd.Series(1.0, index=mem.index)
    cap = units.groupby(mem["menu"].map(_menu_text).astype(str) + "\x1f" + mem["key"].astype(str), sort=False).sum()
    top = pd.to_numeric(chk["qty"], errors="coerce").groupby(pair, sort=False).max()
    over = top[top > cap.reindex(top.index).fillna(0.0) + 1e-6]
    if len(over):
        one = over.index[0].split("\x1f")
        raise GroupingError(f"key {one[1]!r} on menu {one[0]} offers {_numtext(over.iloc[0])} units but its "
                            f"items hold {_numtext(cap.get(over.index[0], 0.0))}: an option is never larger than "
                            f"the line")
    _venue_check(mem, cfg)
    if "venue" in df_out.columns:
        _venue_check(df_out, cfg)
    if emb_pin is not None:
        embedded = mem["li_embedded"].map(_flag) if "li_embedded" in mem.columns else \
            pd.Series(True, index=mem.index)
        unembedded = int((~embedded.astype(bool)).sum())
        if unembedded and table == "menus":
            raise GroupingError(f"{unembedded} item(s) of the historical menus have no stored vector: run "
                                f"G.embed(items, cfg) and build them again — only the task menu may wait for "
                                f"its vectors")
        ulimit = _cal(cfg, "unembedded_max")
        if len(mem) and unembedded / len(mem) > ulimit:
            raise GroupingError(f"{unembedded} of {len(mem)} task-menu items have no stored vector "
                                f"({unembedded / len(mem):.0%}; at most {ulimit:.0%}): run G.embed(items, cfg) "
                                f"(the gateway may be out: run it again later), then build again")
        own = int((mem["li_line"].astype(str).str.startswith(OWN) & embedded.astype(bool)).sum())
    else:
        own = int(mem["li_line"].astype(str).str.startswith(OWN).sum())
    if not streaming:
        _check_ungroupable(own, len(mem), cfg)
    opts = pair.groupby(pair, sort=False).size()
    per_menu = chk.drop_duplicates(["menu", "key"]).groupby("menu", sort=False).size()
    dist = pd.to_numeric(mem["li_distance"], errors="coerce").dropna() if "li_distance" in mem.columns else \
        pd.Series([], dtype=float)
    if "line_cost_spread" in chk.columns:
        spreads = chk.drop_duplicates(["menu", "key"])["line_cost_spread"]
    else:
        c = pd.to_numeric(mem["unit_cost"], errors="coerce").groupby(
            [mem["menu"].map(_menu_text), mem["key"]], sort=False) if "unit_cost" in mem.columns else None
        spreads = ((c.max() - c.min()) / c.min().where(c.min() > 0)).fillna(0.0) if c is not None else pd.Series([], dtype=float)
    entry.update(fingerprints=counts, lines=int(len(opts)), members=int(len(mem)), menus=int(len(out_menus)),
                 single_lines=int((opts == 1).sum()), ungroupable=own,
                 lines_per_menu_min=int(per_menu.min()) if len(per_menu) else 0,
                 lines_per_menu_median=float(per_menu.median()) if len(per_menu) else 0.0,
                 mean_score=round(float(dist.mean()), 6) if len(dist) else 0.0,
                 p90_score=_p90(dist), cost_spread_p90=_p90(spreads))
    if table == "current_menu":
        hist = _find(folder / MEMBERS_DIR / fp / "menus")
        seen = _distinct_text(hist, "li_line") if hist is not None else set()
        entry["new_lines"] = int(len(set(mem["li_line"].astype(str).tolist()) - seen))
    return mem, unembedded, dist, spreads


def _distinct_text(path, column):
    values = set()
    if path.name.endswith(".parquet"):
        import pyarrow.parquet as pq
        with pq.ParquetFile(path) as source:
            for batch in source.iter_batches(columns=[column], batch_size=65_536, use_threads=False):
                values.update(batch.to_pandas()[column].astype(str).unique())
    else:
        for frame in pd.read_csv(path, usecols=[column], dtype=str, chunksize=65_536,
                                 keep_default_na=False, na_values=[""]):
            values.update(frame[column].astype(str).unique())
    return values


def _stat_file(file):
    """Exact linear quantile over all values, even for unequal menu sizes."""
    file.flush()
    if not file.tell():
        return 0.0, 0.0
    values = np.memmap(file, mode="r+", dtype="float64")
    mean = values.mean()
    return round(float(mean), 6), round(float(np.quantile(values, .9, overwrite_input=True)), 6)


def _collect_stat(file, values):
    series = pd.to_numeric(values, errors="coerce").dropna()
    file.write(series.to_numpy(dtype="float64").tobytes())


def _merge_members(parts, dest):
    """Unify dictionary / null / integer widths across menus before writing the single members file."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    schemas = []
    for path in parts:
        schema = pq.read_schema(path)
        schemas.append(pa.schema([pa.field(f.name, f.type.value_type if pa.types.is_dictionary(f.type) else f.type)
                                  for f in schema]))
    schema = pa.unify_schemas(schemas, promote_options="permissive")
    with pq.ParquetWriter(dest, schema, compression="zstd") as writer:
        for path in parts:
            with pq.ParquetFile(path) as source:
                for batch in source.iter_batches(batch_size=65_536, use_threads=False):
                    arrays = [batch.column(f.name).cast(f.type) if f.name in batch.schema.names
                              else pa.nulls(len(batch), f.type) for f in schema]
                    writer.write_batch(pa.RecordBatch.from_arrays(arrays, schema=schema))


def record_menus(batches, cfg: Mapping, folder: Any = ".", *, aggregate_script=None) -> dict:
    """Record a full replacement history from an iterator of (output, members) frames, one complete menu per pair, in any order."""
    folder = pathlib.Path(folder)
    fp, g, agg_sha, ap, aframe, pin = _record_setup("menus", cfg, folder, aggregate_script)
    stem = folder / MEMBERS_DIR / fp / "menus"
    stem.parent.mkdir(parents=True, exist_ok=True)
    dest = stem.with_suffix(".parquet")
    entry = dict(fingerprint=fp, instrument_seq=int(cfg.get("instrument_seq") or 0),
                 file=_table_file(folder, "menus"), rows=0, lines=0, members=0, single_lines=0, ungroupable=0)
    per_menu, parts = {}, []
    with tempfile.TemporaryDirectory(dir=stem.parent, prefix=".record-") as tmp, \
            tempfile.TemporaryFile(dir=tmp) as distances, tempfile.TemporaryFile(dir=tmp) as spreads:
        work = pathlib.Path(tmp)

        def checked():
            for rows, members in batches:
                _column_check(rows)
                for frame in (rows, members):
                    if frame is None or "menu" not in frame or frame.empty or frame.menu.isna().any() \
                            or frame.menu.nunique() != 1:
                        raise GroupingError("record_menus needs one complete nonempty menu per pair")
                menu = _menu_text(rows.menu.iloc[0])
                if menu in per_menu or menu != _menu_text(members.menu.iloc[0]):
                    raise GroupingError(f"menu {menu} repeated or mismatched: pass all its options and members once")
                stats = {}
                mem, _, dist, spread = _menu_record("menus", rows, members, cfg, folder, {}, fp, g, pin,
                                                    stats, streaming=True)
                _collect_stat(distances, dist)
                _collect_stat(spreads, spread)
                per_menu[menu] = stats["lines"]
                for key in ("members", "lines", "ungroupable", "single_lines"):
                    entry[key] += stats[key]
                entry["rows"] += len(rows)
                path = work / f"{len(parts)}.parquet"
                mem.to_parquet(path, index=False, compression="zstd")
                parts.append(path)
                del mem, members, dist, spread
                yield rows
                del rows

        entry["keys_hash"] = keys_hash_batches(checked(), scratch=tmp)
        if not per_menu:
            raise GroupingError("record_menus needs at least one menu")
        _check_ungroupable(entry["ungroupable"], entry["members"], cfg)
        mean, p90 = _stat_file(distances)
        entry.update(fingerprints={fp: len(per_menu)}, menus=len(per_menu), lines_per_menu_min=min(per_menu.values()),
                     lines_per_menu_median=float(np.median(list(per_menu.values()))), mean_score=mean, p90_score=p90,
                     cost_spread_p90=_stat_file(spreads)[1], aggregate_sha=agg_sha)
        if pin is not None:
            entry.update(pin=pin, unembedded=0)
        output = work / "members.parquet"
        _merge_members(parts, output)
        os.replace(output, dest)
        for suffix in SUFFIXES:
            if suffix != ".parquet":
                stem.with_suffix(suffix).unlink(missing_ok=True)
    return _save_entry(folder, "menus", entry, dest, g, fp, ap, aframe, pin)



def _twice_on_a_menu(mem: Any) -> bool:
    """Whether a menu holds one sale id twice — menu by menu: one table of every (menu, sale id) needs as much memory as the tape itself."""
    menus = pd.factorize(mem["menu"])[0]
    order = np.argsort(menus, kind="stable")
    cuts = np.flatnonzero(np.diff(menus[order])) + 1
    return any(mem["sale_id"].iloc[at].duplicated().any() for at in np.split(order, cuts))


def record(table: str, df_out: Any, members: Any, cfg: Mapping, folder: Any = ".", *,
           aggregate_script: Any = None) -> dict:
    folder = pathlib.Path(folder)
    fp, g, agg_sha, ap, aframe, emb_pin = _record_setup(table, cfg, folder, aggregate_script)
    _column_check(df_out)
    man = _manifest(folder)
    prev = (man.get("tables") or {}).get(table) or {}
    entry: dict[str, Any] = {"fingerprint": fp, "instrument_seq": int(cfg.get("instrument_seq") or 0),
                             "file": _table_file(folder, table), "rows": int(len(df_out)),
                             "keys_hash": keys_hash(df_out, table)}
    if table == "sales":
        info = tape_info(members) if isinstance(members, (Mapping, str)) else None
        info = info or tape_info(df_out)
        if members is not None and not isinstance(members, (Mapping, str)):
            info = {**(info or {}), "assigned": members, "stats": (info or {}).get("stats")}
        if not info or info.get("stats") is None or info.get("assigned") is None:
            raise GroupingError("record(\"sales\", …) needs the frame tape() returned (its .attrs were lost: keep "
                                "that frame, or pass members=tape_info(tape_frame))")
        st, mem = info["stats"], info["assigned"]
        known: set = set()
        found = False
        for t in ("menus", "current_menu"):
            ks = _member_keys(folder, fp, t)
            if ks is not None:
                known |= ks
                found = True
        if not found:
            raise GroupingError("record the menus (and the task menu) before the sales: no members file of this "
                                "rule id is on file")
        codes, keys = pd.factorize(df_out["key"].astype(str), use_na_sentinel=False)
        keys = [str(k) for k in keys]
        stray = sorted(set(keys) - known)
        if stray:
            raise GroupingError(f"{len(stray)} sales key(s) are no key of the menus or the task menu "
                                f"(e.g. {stray[0]!r}): the sales must be grouped by the same rule")
        qty = pd.to_numeric(df_out["qty"], errors="coerce").fillna(0.0)
        by_menu = pd.Series(np.bincount(codes, weights=qty.to_numpy(dtype=float), minlength=len(keys)),
                            index=[k.rsplit("@", 1)[-1] for k in keys]).groupby(level=0, sort=False).sum()
        window = st.get("window_units") or {}
        for m, u in by_menu.items():
            if u > float(window.get(str(m), 0.0)) + 1e-6:
                raise GroupingError(f"menu {m}: {_numtext(u)} units are taped but only "
                                    f"{_numtext(window.get(str(m), 0.0))} raw units sold in its window — a sale was "
                                    f"counted more than once")
        if str(info.get("fingerprint") or "") != fp:
            raise GroupingError("the sales were taped with another rule than the one being recorded: run "
                                "G.tape(sales, members, cfg) with this config, then record that frame")
        lack = [c for c in ("menu", "key", "sale_id", "T", "qty") if c not in mem.columns]
        if lack:
            raise GroupingError(f"the tape's rows have no {', '.join(lack)} column: pass members=tape_info(tape)")
        if _twice_on_a_menu(mem):
            raise GroupingError("a raw sale is taped twice on one menu: every sale counts once a menu")
        if keys_hash(mem[["key", "T", "qty"]], "sales") != entry["keys_hash"]:
            raise GroupingError("the sales table is not the tape tape() returned — rows were added, dropped, "
                                "repeated or re-keyed: write that frame as it is (more columns are fine)")
        _venue_check(mem, cfg)
        mem_out = mem
        once = ~mem["sale_id"].duplicated().to_numpy()
        n_events = int(once.sum())
        entry.update(lines=len(keys), members=int(len(mem)), menus=int(by_menu.size),
                     raw_sales=st["raw_sales"], raw_units=st["raw_units"],
                     tape_units=float(pd.to_numeric(mem["qty"][once], errors="coerce").fillna(0.0).sum()),
                     tape_rows=int(len(df_out)), assigned=n_events, unassigned=st["unassigned"],
                     distinct_sale_events=n_events,
                     rows_per_event=round(len(df_out) / n_events, 6) if n_events else 0.0,
                     saturated_share=st["saturated_share"],
                     dropped_own=st.get("dropped_own", 0), fingerprints={fp: int(by_menu.size)},
                     units_by_menu={str(m): float(u) for m, u in by_menu.items()})
    else:
        mem_out, unembedded, _, _ = _menu_record(table, df_out, members, cfg, folder, prev, fp, g, emb_pin, entry)

    if emb_pin is not None:
        entry["unembedded"] = unembedded if table != "sales" else 0
        entry["pin"] = emb_pin
    entry["aggregate_sha"] = agg_sha
    dest = _write_frame(folder / MEMBERS_DIR / fp / table, mem_out)
    return _save_entry(folder, table, entry, dest, g, fp, ap, aframe, emb_pin)


def _save_entry(folder, table, entry, dest, g, fp, ap, aframe, emb_pin):
    entry["members_file"] = dest.relative_to(folder).as_posix()
    man = _manifest(folder)
    man["version"] = 1
    man.setdefault("tables", {})[table] = entry
    if g["method"] in ("features", "embedding"):
        if ap is not None:
            man["anchors"] = {"file": ap.relative_to(folder).as_posix(), "sha256": _sha_file(ap),
                              "n": int(len(aframe)), "fingerprint": fp}
            if emb_pin is not None:
                man["anchors"]["pin"] = emb_pin
    else:
        man.pop("anchors", None)
    try:
        man["kit_sha"] = _sha_file(pathlib.Path(__file__))
    except OSError:
        man["kit_sha"] = ""
    man["written_at"] = time.time()
    _atomic_bytes(folder / MANIFEST_FILE, (json.dumps(man, indent=1, ensure_ascii=False) + "\n").encode())
    return entry



_TRUE = frozenset({"true", "t", "yes", "y", "1", "1.0"})
_FALSE = frozenset({"false", "f", "no", "n", "0", "0.0"})


def _flags(col: Any, what: str, *, required: bool) -> Any:
    """A column of yes/no values as booleans (None where missing — refused when `required`)."""
    out, bad = [], 0
    for v in col.tolist():
        if isinstance(v, (bool, np.bool_)):
            out.append(bool(v))
        elif _null(v):
            out.append(None)
            bad += 1 if required else 0
        else:
            t = str(_numtext(v) if isinstance(v, (int, float, np.number)) else v).strip().casefold()
            if t in _TRUE:
                out.append(True)
            elif t in _FALSE:
                out.append(False)
            else:
                out.append(None)
                bad += 1
    if bad:
        raise GroupingError(f"{bad} members have no {what} value that is true or false: say it for every member "
                            f"(True / False)")
    return pd.Series(out, index=col.index, dtype="object")


def _numbers(col: Any, what: str) -> Any:
    """A column of numbers (NaN where missing); a value that is not a number is refused."""
    num = pd.to_numeric(col, errors="coerce")
    bad = int((num.isna() & ~col.map(_null)).sum())
    if bad:
        raise GroupingError(f"{bad} members have a {what} that is not a number (leave it empty where unknown)")
    return num.astype("float64")


def _texts(col: Any, most: int) -> Any:
    return col.map(lambda v: None if _null(v) else (str(v)[:most] if not isinstance(v, str) else v[:most]))


def record_reference(members: Any, *, key: str = "key", item: str | None = None, role: str | None = None,
                     price: str | None = None, identified: str | None = None, title: str | None = None,
                     won: str | None = None, settled: str | None = None, credited_item: str | None = None,
                     credited_price: str | None = None, name: str = "", rule: str = "", rule_files: Any = (),
                     folder: Any = ".") -> dict:
    _need_pandas()
    folder = pathlib.Path(folder)
    if members is None or not hasattr(members, "columns") or not len(members):
        raise GroupingError("record_reference needs the members: one row per item behind a key")
    given = {"key": key, "item": item, "role": role, "price": price, "identified": identified, "title": title,
             "won": won, "settled": settled, "credited_item": credited_item, "credited_price": credited_price}
    lack = [f"{k}={v!r}" for k, v in given.items() if v is not None and v not in members.columns]
    if lack:
        raise GroupingError(f"record_reference: the members have no column {', '.join(lack)}")
    keys = members[key]
    blank = keys.map(lambda v: _null(v) or not str(v).strip())
    if bool(blank.any()):
        raise GroupingError(f"{int(blank.sum())} members have no key: every member is recorded under the key that "
                            f"prices it (leave out the items the business does not price)")
    out = pd.DataFrame({"key": keys.map(lambda v: _id_text(v).strip())}, index=members.index)
    long_ = out["key"].str.len() > REFERENCE_KEY_MAX
    if bool(long_.any()):
        raise GroupingError(f"{int(long_.sum())} keys are longer than {REFERENCE_KEY_MAX} characters: a key names "
                            f"a group (e.g. brand|class|model|condition), it is not a text")
    if item is not None:
        out["item"] = members[item].map(lambda v: None if _null(v) else _id_text(v))
    if role is not None:
        r = members[role].map(lambda v: "menu" if _null(v) else str(v).strip().casefold())
        bad = sorted(set(r.tolist()) - set(REFERENCE_ROLES))
        if bad:
            raise GroupingError(f"role: {bad[:3]} — a member's role is one of {', '.join(REFERENCE_ROLES)}")
        out["role"] = r
    else:
        out["role"] = "menu"
    if price is not None:
        out["price"] = _numbers(members[price], "price")
    if identified is not None:
        out["identified"] = _flags(members[identified], "`identified`", required=True).astype(bool)
    if title is not None:
        out["title"] = _texts(members[title], REFERENCE_TITLE_MAX)
    for col, arg in (("won", won), ("settled", settled)):
        if arg is not None:
            out[col] = _flags(members[arg], f"`{col}`", required=False)
    if credited_item is not None:
        out["credited_item"] = members[credited_item].map(lambda v: None if _null(v) else _id_text(v))
    if credited_price is not None:
        out["credited_price"] = _numbers(members[credited_price], "credited price")
    files: dict[str, str] = {}
    for f in ([rule_files] if isinstance(rule_files, (str, os.PathLike)) else list(rule_files or ())):
        p = (folder / f).resolve()
        try:
            rel = p.relative_to(folder.resolve()).as_posix()
        except ValueError:
            raise GroupingError(f"rule_files: {f} is not in the business folder") from None
        if not p.is_file():
            raise GroupingError(f"rule_files: {f} is not a file")
        files[rel] = _sha_file(p)
    out = out.reset_index(drop=True)
    for c in ("won", "settled"):
        if c in out.columns:
            out[c] = out[c].astype("boolean")
    ident = out["item"].fillna("") if "item" in out.columns else (
        out["title"].fillna("") if "title" in out.columns else pd.Series([""] * len(out)))
    lines = sorted(set(f"{k}\x1f{r}\x1f{i}" for k, r, i in zip(out["key"], out["role"], ident)))
    h = hashlib.sha256()
    for ln in lines:
        h.update(ln.encode("utf-8", "surrogatepass") + b"\n")
    membership = h.hexdigest()
    if files:
        payload = json.dumps({"v": 1, "name": str(name or ""), "rule": str(rule or ""), "files": files},
                             sort_keys=True, ensure_ascii=False)
        fp = hashlib.sha256(payload.encode()).hexdigest()[:16]
    else:
        fp = membership[:16]
    dest = _write_frame(folder / REFERENCE_MEMBERS_STEM, out)
    roles = out["role"].value_counts()
    man = {"version": 1, "name": str(name or key)[:200], "rule": str(rule or "")[:1000], "rule_files": files,
           "fingerprint": fp, "membership": membership, "rows": int(len(out)), "keys": int(out["key"].nunique()),
           "roles": {r: int(roles.get(r, 0)) for r in REFERENCE_ROLES},
           "columns": [c for c in REFERENCE_COLS if c in out.columns],
           "members_file": dest.relative_to(folder).as_posix(), "members_sha256": _sha_file(dest)}
    try:
        man["kit_sha"] = _sha_file(pathlib.Path(__file__))
    except OSError:
        man["kit_sha"] = ""
    man["written_at"] = time.time()
    _atomic_bytes(folder / REFERENCE_MANIFEST, (json.dumps(man, indent=1, ensure_ascii=False) + "\n").encode())
    return man
