"""The goods check's samples (goods_check.py), taken from a business's tables in a process of its own."""
from __future__ import annotations

import decimal
import hashlib
import json
import math
import pathlib
import re
import sys
from typing import Any

MENU_ROWS = 160
TODAY_ROWS = 200
POOL = 1500
TESTS = 5
TEST_MIN = 60
GROUP_MIN, PER_GROUP, GROUP_ROWS = 5, 80, 5400
RECORDED = 1500
MIX_POOL = 2000
MIX_TESTS, MIX_TEST_ROWS = 8, 120
MIX_FACTS = 120
NAMED = 0.8
SOLD_ROWS, SOLD_PER_GROUP = 7500, 400
NAME_MAX = 120
ID_MAX = 80
BODY_MAX = 3_500_000
SETTLE, CELLS = 200_000, 2_000_000
LINES_MAX = 1000
WIDER = 3


def _hash(df: Any, cols: list[str]) -> Any:
    import pandas as pd
    return pd.util.hash_pandas_object(df[cols].astype(str), index=False).to_numpy()


class Lowest:
    """The `k` identities (`per` label: k of each) with the smallest hash `_h` of a stream of frames."""

    def __init__(self, k: int, per: str = "", one_by: str = "", once: str = ""):
        self.k, self.per, self.one_by, self.once = k, per, one_by, once
        self.parts: list[Any] = []
        self.n, self.cut = 0, None

    def add(self, df: Any) -> None:
        if self.cut is not None:
            df = df[df["_h"] <= self.cut]
        if len(df):
            self.parts.append(df)
            self.n += len(df)
        if self.n > min(SETTLE, CELLS // max(1, df.shape[1])):
            self.settle()

    def settle(self) -> Any:
        import pandas as pd
        if not self.parts:
            return pd.DataFrame({"_h": []})
        d = pd.concat(self.parts, ignore_index=True)
        who = [*([self.per] if self.per else []), "_h"]
        d = d.sort_values([*who, *([self.one_by] if self.one_by else [])], kind="stable")
        if self.one_by:
            d = d.drop_duplicates(who)
        if self.once:
            d = d.drop_duplicates(self.once)
        d = d.groupby(self.per, sort=False).head(self.k) if self.per else d.head(self.k)
        if not self.per and len(d) == self.k:
            self.cut = d["_h"].iloc[-1]
        self.parts, self.n = [d], len(d)
        return d


def _numbers(s: Any) -> Any:
    import pandas as pd
    return pd.to_numeric(s, errors="coerce")


def _text(v: Any) -> str:
    import pandas as pd
    if v is None or v is pd.NA or v is pd.NaT or isinstance(v, float) and v != v:
        return ""
    if isinstance(v, (float, decimal.Decimal)) and math.isfinite(v) and v == int(v):
        v = int(v)
    text = " ".join(str(v).split())
    return text if text.isascii() else text.encode("utf-8", "replace").decode()


def _texts(s: Any) -> list[str]:
    return [_text(v)[:NAME_MAX] for v in s]


def _ids(s: Any) -> Any:
    import numpy as np
    import pandas as pd
    s = pd.Series(s)
    if isinstance(s.dtype, pd.CategoricalDtype):
        s = s.astype(s.cat.categories.dtype)
    there = s.notna().to_numpy()
    if pd.api.types.is_float_dtype(s.dtype):
        v = s.to_numpy(dtype=float, na_value=np.nan)
        whole = there & (np.abs(v) < 2 ** 53) & (np.floor(v) == v)
        out = np.where(whole, np.where(whole, v, 0).astype("int64").astype(str), v.astype(str)).astype(object)
    elif pd.api.types.is_numeric_dtype(s.dtype) or pd.api.types.is_datetime64_any_dtype(s.dtype):
        out = s.astype(str).to_numpy(dtype=object)
    else:
        seen: dict[str, str] = {}
        for v in s:
            if isinstance(v, str) and v not in seen:
                seen[v] = _text(v)
        out = np.array([seen[v] if isinstance(v, str) else _text(v) for v in s] + [None], dtype=object)[:-1]
    out = pd.Series(np.where(there, out, ""), index=s.index, dtype=object)
    long = out.str.len() > ID_MAX
    if long.any():
        out[long] = [f"{v[:ID_MAX - 9]}…{_mark(v)[:8]}" for v in out[long]]
    return out


def _mark(text: str) -> str:
    return hashlib.sha1(text.lower().encode()).hexdigest()[:12]


def _plain(s: Any) -> list[float | None]:
    return [None if v is None or not math.isfinite(v) else float(f"{v:.6g}") for v in _numbers(s).astype(float)]



def declared_path(folder: str | pathlib.Path, spec: dict) -> pathlib.Path:
    """The declared table's file, inside the business's folder only."""
    root = pathlib.Path(folder).resolve()
    p = (root / str(spec.get("file") or "")).resolve()
    if root not in p.parents:
        raise ValueError(f"{spec.get('file')!r} is not a file of this business's folder")
    if p.suffix not in (".parquet", ".csv", ".jsonl"):
        raise ValueError(f"{spec.get('file')}: a .parquet, .csv or .jsonl table")
    if not p.is_file():
        raise ValueError(f"{spec.get('file')} does not exist")
    return p


def columns_of(path: pathlib.Path) -> list[str]:
    """The columns of a declared table, without reading all of it (the app asks): a .jsonl file's are those of its first lines."""
    if path.suffix != ".jsonl":
        from .p34 import table_columns
        return [c for c, _ in table_columns(path)]
    cols: dict[str, None] = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        left = 8_000_000
        for _ in range(5000):
            line = f.readline(left)
            left -= len(line)
            if not line or not left:
                break
            if line.strip():
                cols.update(dict.fromkeys(json.loads(line)))
    return list(cols)


def _chunks(path: pathlib.Path, columns: list[str]):
    """The table a chunk at a time."""
    if path.suffix != ".jsonl":
        from .p34 import iter_frames
        yield from iter_frames(path, columns=columns)
        return
    import pandas as pd
    with pd.read_json(path, lines=True, chunksize=65536, convert_dates=False, dtype=False) as chunks:
        for df in chunks:
            yield df.reindex(columns=columns)


def frames(folder: str | pathlib.Path, spec: dict, fields: tuple[str, ...]):
    """A declared table in chunks, its columns renamed to the `fields` they were declared as, its `where` applied; `_i` is the row's place in the file."""
    path = declared_path(folder, spec)
    where = spec.get("where") or {}
    names = {f: spec[f] for f in fields if spec.get(f)}
    import pandas as pd
    at = 0
    for df in _chunks(path, list(dict.fromkeys([*names.values(), *where]))):
        lack = [c for c in [*names.values(), *where] if c not in df.columns]
        if lack:
            raise ValueError(f"{spec.get('file')} has no column {', '.join(sorted(set(lack)))}")
        df = df.assign(_i=range(at, at + len(df)))
        at += len(df)
        for c, v in where.items():
            df = df[_ids(df[c]).isin(set(_ids(v if isinstance(v, list) else [v])))]
        if len(df):
            yield pd.DataFrame({"_i": df["_i"].to_numpy(), **{f: df[c].to_numpy() for f, c in names.items()}})


BY = {True: ("item", "name"), False: ("name", "item")}


def _items(df: Any, by: tuple[str, ...], row: str = "row") -> list[str]:
    """Which item each row is: the first of its `by` columns that says it."""
    out = [""] * len(df)
    for c in by:
        if c in df:
            out = [a or b for a, b in zip(out, _ids(df[c]))]
    return [a or f"{row} {i}" for a, i in zip(out, df["_i"])]


def _sold(folder: str, spec: dict):
    """The real sales: group, price and what else was declared (paid, name, item, at), rows with a group and a price."""
    for df in frames(folder, spec, ("group", "price", "paid", "name", "item", "at")):
        df["group"] = _ids(df["group"])
        df["price"] = _numbers(df["price"])
        df = df[(df["group"] != "") & (df["price"] > 0)].copy()
        if len(df):
            yield df


def _sale(df: Any) -> Any:
    """What makes a row the sale it is: everything that was declared."""
    import numpy as np
    import pandas as pd

    def key(s: Any) -> Any:
        """A number as itself, whole ones alike in whole-number and decimal columns (a chunk of a file can be either)."""
        if pd.api.types.is_bool_dtype(s.dtype) or not pd.api.types.is_numeric_dtype(s.dtype):
            return s.astype(str)
        if pd.api.types.is_integer_dtype(s.dtype) and not s.hasnans:
            return s.to_numpy().astype("int64")
        v = s.to_numpy(dtype=float, na_value=np.nan)
        whole = (np.abs(v) < 2 ** 53) & (np.floor(v) == v)
        return np.where(whole, np.where(whole, v, 0).astype("int64"), v.view("int64"))
    return pd.util.hash_pandas_object(pd.DataFrame({c: key(df[c]) for c in (
        "group", "price", "paid", "name", "item", "at") if c in df}), index=False).to_numpy()


def _lines(folder: str, spec: dict, keys: set[str]) -> dict[str, tuple[str, str]]:
    """{line key: (its price group, its name)} for `keys`."""
    out: dict[str, tuple[str, str]] = {}
    for df in frames(folder, spec, ("key", "group", "name")):
        df = df.assign(key=_ids(df["key"]))
        df = df[df["key"].isin(keys)]
        if len(df):
            g = _ids(df["group"]) if "group" in df else [""] * len(df)
            n = _texts(df["name"]) if "name" in df else [""] * len(df)
            for a, b, c in zip(df["key"], g, n):
                had = out.get(a, ("", ""))
                out[a] = (b or had[0], c or had[1])
    return out



def kept_back(folder: str, job: dict) -> Any:
    from . import p34, risk_cut
    policy, blank = p34.norm_policy(job.get("label_policy")), p34.norm_blank(job.get("label_blank"))
    risk = risk_cut.norm(job.get("label_risk")) if job.get("label_risk") else None
    if policy == "all" and not blank and not risk:
        return None
    cut = risk_cut.Cut(risk, folder) if risk else None
    if cut is not None and cut.refs:
        for df in p34.iter_frames(p34.table_path(folder, "menus"), columns=["menu", "label_method"]):
            cut.ref_menus(df)
    return lambda df: p34.label_request(df.copy(), None, policy, None, blank, risk=cut)[0]


CHOICE = ("T", "qty", "label_source", "label_method")


def past_menus(folder: str, horizon: Any = None, newest: Any = None, kept: Any = None) -> dict[str, tuple[int, float]]:
    import numpy as np
    import pandas as pd
    from .p34 import iter_frames, table_path, unsettled
    path = table_path(folder, "menus")
    if path is None:
        raise ValueError("there is no data/menus yet")
    lines: dict[str, Any] = {}
    late: dict[str, float] = {}
    for df in iter_frames(path, columns=["menu", "key", "profit", *(CHOICE if kept else ("T",))]):
        lack = [c for c in ("menu", "key", "T", "profit") if c not in df.columns]
        if lack:
            raise ValueError(f"data/menus has no column {', '.join(lack)}")
        df = df[df["menu"].notna() & df["key"].notna()].copy()
        for k, t in _numbers(df["T"]).groupby(_ids(df["menu"])).max().items():
            late[k] = max(late.get(k, -math.inf), float(t) if t == t else -math.inf)
        if kept:
            df = kept(df)
        df = df[_numbers(df["profit"]).notna()]
        m = _ids(df["menu"])
        more = np.array([len(lines.get(k, ())) < LINES_MAX for k in m], dtype=bool)
        if more.any():
            d = pd.DataFrame({"m": m[more], "h": pd.util.hash_array(np.asarray(_ids(df["key"][more])), categorize=False)})
            for k, h in d.drop_duplicates().groupby("m")["h"]:
                lines[k] = np.union1d(lines.get(k, np.empty(0, "uint64")), h.to_numpy())[:LINES_MAX]
    order = sorted(late, key=lambda k: (late[k], k), reverse=True)[:int(newest) if newest else None]
    old = unsettled([late[k] for k in order], horizon)
    return {k: (len(lines[k]), late[k]) for k, u in zip(order, old) if k in lines and not u}


def _history(folder: str, cols: list[str], menus: Any, kept: Any = None, whole: Any = ()):
    from .p34 import iter_frames, table_path
    read = list(dict.fromkeys(["menu", "key", "profit", *cols, *(CHOICE if kept else ())]))
    for df in iter_frames(table_path(folder, "menus"), rows=_batch(read), columns=read):
        lack = [c for c in cols if c not in df.columns]
        if lack:
            raise ValueError(f"data/menus has no column {', '.join(lack)}")
        if kept:
            df = kept(df)
        df = df[df["key"].notna() & df["menu"].notna()]
        df = df.assign(menu=_ids(df["menu"]), profit=_numbers(df["profit"]).astype(float))
        df = df[df["menu"].isin(menus) & (df["profit"].notna() | df["menu"].isin(whole))].copy()
        if len(df):
            df["key"] = _ids(df["key"])
            yield df


def _batch(cols: list[str]) -> int:
    return max(2000, min(65536, CELLS // 4 // len(cols)))


def test_menus(menus: dict[str, tuple[int, float]], most: int = TESTS) -> dict[str, int]:
    out: dict[str, int] = {}
    held: list[str] = []
    g = 0
    for m in sorted(menus, key=lambda k: (menus[k][1], k), reverse=True):
        held.append(m)
        if sum(menus[k][0] for k in held) >= TEST_MIN:
            out.update(dict.fromkeys(held, g))
            held, g = [], g + 1
            if g == most:
                break
    return out


def sides(folder: str, lines: dict | None, menus: dict[str, tuple[int, float]], kept: Any = None
          ) -> tuple[dict, dict[str, str]]:
    import pandas as pd
    from .p34 import iter_frames, table_path
    tests = test_menus(menus)
    if len(set(tests.values())) < 3:
        raise ValueError(f"{len(menus)} settled past menus with an outcome that P34 gets: too few to compare today with "
                         f"(3 of {TEST_MIN} lines are needed, thinner ones count together)")
    pool = Lowest(WIDER * POOL, one_by="qty")
    own, whole = (Lowest(WIDER * MENU_ROWS, per="test", one_by="qty") for _ in range(2))
    cols = ["qty", "unit_cost", "unit_price"]
    for df in _history(folder, cols, menus, kept, tests):
        df = df[["menu", "key", "profit", *cols]].copy()
        for c in cols:
            df[c] = _numbers(df[c]).astype(float)
        df["_h"] = _hash(df, ["menu", "key"])
        df["test"] = df["menu"].map(tests).fillna(-1).astype(int)
        known, tested = df["profit"].notna(), df["test"] >= 0
        pool.add(df[known])
        own.add(df[known & tested])
        whole.add(df[tested])
    path = table_path(folder, "current_menu")
    if path is None:
        raise ValueError("there is no data/current_menu yet")
    now = Lowest(TODAY_ROWS, one_by="qty")
    for df in iter_frames(path, columns=["key", *cols]):
        lack = [c for c in ("key", *cols) if c not in df.columns]
        if lack:
            raise ValueError(f"data/current_menu has no column {', '.join(lack)}")
        df = df[df["key"].notna()].copy()
        df["key"] = _ids(df["key"])
        for c in cols:
            df[c] = _numbers(df[c]).astype(float)
        df["_h"] = _hash(df, ["key"])
        now.add(df)
    d = pd.concat([pool.settle().assign(part="history"), own.settle().assign(part="menu"),
                   whole.settle().assign(part="whole"), now.settle().assign(part="today", test=-1, menu="0")],
                  ignore_index=True)
    d = d[(d["unit_cost"] > 0) & (d["unit_price"] > 0)].reset_index(drop=True)
    if not len(d):
        raise ValueError("no line of data/menus or data/current_menu has a cost and a price above 0")

    def tables(keys: set[str]) -> tuple[dict, dict]:
        try:
            catalog = titles(folder, keys)
        except Exception:
            catalog = {}
        return _lines(folder, lines, keys) if lines and lines.get("name") else {}, catalog
    d = _offers(d, tables)
    by_name = min(d["named"][d["part"] == "today"].mean(), d["named"][d["part"] != "today"].mean()) >= NAMED
    d["listing"] = [str(v) if by_name else f"{v}/{c}" for v, c in zip(d["listing"], _step(d["unit_cost"]))]
    a, b, w, c = (d[d["part"] == p] for p in ("history", "menu", "whole", "today"))
    a = a.drop_duplicates("listing").head(POOL)
    b = b.drop_duplicates(["test", "listing"]).groupby("test").head(MENU_ROWS)
    b = b[~b["_h"].isin(set(a["_h"]))]
    w = w[w["test"].isin(set(w.loc[w["profit"].isna(), "test"]))]
    w = w.drop_duplicates(["test", "listing"]).groupby("test").head(MENU_ROWS)
    d = pd.concat([a, b, w, c], ignore_index=True)
    out = {"part": d["part"].tolist(), "test": [int(t) for t in d["test"]], "price": _plain(d["unit_price"]),
           "cost": _plain(d["unit_cost"]), "qty": _plain(d["qty"]), "listing": d["listing"].tolist()}
    out["item"] = d["key"].tolist()
    if by_name:
        out["name"] = [t if n else "" for t, n in zip(d["title"], d["named"])]
    return out, {k: t for k, t, p in zip(d["key"], d["title"], d["part"]) if p == "today" and t}


def facts_of(folder: str) -> list[str]:
    from .p34 import NOT_FEATURES, table_columns, table_path
    have = [{n for n, numeric in table_columns(p) if numeric} if (p := table_path(folder, t)) else set()
            for t in ("menus", "current_menu")]
    both = have[0] & have[1]
    return [c for c in ("unit_cost", "unit_price", "qty") if c in both] + sorted(both - NOT_FEATURES)


def mix(folder: str, lines: dict | None, menus: dict[str, tuple[int, float]], kept: Any = None
        ) -> tuple[dict, dict[str, str]]:
    import pandas as pd
    from .p34 import iter_frames, table_path
    tests = test_menus(menus, MIX_TESTS)
    if len(set(tests.values())) < 3:
        raise ValueError(f"{len(menus)} settled past menus with an outcome that P34 gets: too few to compare today with "
                         f"(3 of {TEST_MIN} lines are needed, thinner ones count together)")
    if table_path(folder, "current_menu") is None:
        raise ValueError("there is no data/current_menu yet")
    cols = facts_of(folder)
    if not {"unit_cost", "qty"} <= set(cols):
        raise ValueError("data/menus and data/current_menu need the numbers unit_cost and qty")
    if len(cols) > MIX_FACTS:
        raise ValueError(f"your lines have {len(cols)} columns of numbers: the check reads at most {MIX_FACTS}")

    def numbers(df: Any, more: tuple[str, ...], by: list[str]) -> Any:
        out = pd.DataFrame({c: _numbers(df[c]).astype(float) if c in df else float("nan") for c in (*cols, *more)},
                           index=df.index).assign(key=df["key"], **({"menu": df["menu"]} if "menu" in df else {}))
        out = out[(out["qty"] > 0) & (out["unit_cost"] > 0)]
        return out.assign(_h=_hash(out, by)) if len(out) else out
    pool, own = Lowest(WIDER * MIX_POOL, one_by="qty"), Lowest(WIDER * MIX_TEST_ROWS, per="test", one_by="qty")
    for df in _history(folder, cols, menus, kept):
        df = numbers(df, ("profit",), ["menu", "key"])
        if len(df):
            df["test"] = df["menu"].map(tests).fillna(-1).astype(int)
            pool.add(df)
            own.add(df[df["test"] >= 0])
    now = Lowest(TODAY_ROWS, one_by="qty")
    for df in iter_frames(table_path(folder, "current_menu"), rows=_batch(cols), columns=["key", *cols]):
        df = df[df["key"].notna()].copy()
        df["key"] = _ids(df["key"])
        df = numbers(df, (), ["key"])
        if len(df):
            now.add(df)
    d = pd.concat([pool.settle().assign(part="history"), own.settle().assign(part="menu"),
                   now.settle().assign(part="today", test=-1, profit=float("nan"), menu="0")], ignore_index=True)
    if "key" not in d:
        raise ValueError("no line of data/menus or data/current_menu has a cost and a quantity above 0")
    d = _offers(d, lambda keys: (_lines(folder, lines, keys) if lines and lines.get("name") else {}, titles(folder, keys))
                ).rename(columns={"title": "name"})
    a, b, c = (d[d["part"] == p] for p in ("history", "menu", "today"))
    a = a.drop_duplicates("listing").head(MIX_POOL)
    b = b.drop_duplicates(["test", "listing"]).groupby("test").head(MIX_TEST_ROWS)
    d = pd.concat([a, b[~b["_h"].isin(set(a["_h"]))].assign(part="history"), c], ignore_index=True)
    for part, what in (("history", "the past lines with an outcome"), ("today", "today's lines")):
        share = float((d["name"][d["part"] == part] != "").mean()) if (d["part"] == part).any() else 0.0
        if share < NAMED:
            raise ValueError(f"{share:.0%} of {what} have a title: name the table that has it (`lines`, its `key` and "
                             "`name`), for history and today")
    full = d[cols].notna().mean()
    out = {"part": d["part"].tolist(), "test": [int(t) for t in d["test"]], "name": d["name"].tolist(),
           "item": d["key"].tolist(), "listing": [str(v) for v in d["listing"]],
           "gain": _plain(d["profit"] / (d["unit_cost"] * d["qty"])),
           "facts": {f"f{i}": _plain(d[c]) for i, c in enumerate(cols) if full[c] > 0}}
    return out, {k: n for k, n, p in zip(d["key"], d["name"], d["part"]) if p == "today" and n}


def titles(folder: str, keys: set[str]) -> dict[str, str]:
    """{key: title} of `keys` in data/catalog, the robots' table for the member; {} without one."""
    from .p34 import iter_frames, table_path
    path = table_path(folder, "catalog")
    out: dict[str, str] = {}
    for df in iter_frames(path, columns=["key", "title", "name"]) if path is not None and keys else ():
        col = next((c for c in ("title", "name") if c in df.columns), None)
        if col is None or "key" not in df.columns:
            return {}
        df = df.assign(key=_ids(df["key"]))
        df = df[df["key"].isin(keys)]
        out.update({k: t for k, t in zip(df["key"], _texts(df[col])) if t})
    return out


def _judged(d: Any) -> tuple[dict, dict[str, str]]:
    mark = [_mark(v) for v in d["item"]]
    gained = (d["price"] > d["own"]).tolist()
    return ({"group": d["group"].tolist(), "item": mark, "own": _plain(d["own"]), "price": _plain(d["price"])},
            {m: t for m, t, g in zip(mark, d["title"], gained) if g and t})


def recorded(folder: str, lines: dict, menus: Any, by_id: bool, kept: Any = None) -> tuple[dict, dict[str, str]]:
    keep = Lowest(WIDER * RECORDED, one_by="qty")
    for df in _history(folder, ["qty", "unit_cost"], menus, kept):
        for c in ("qty", "unit_cost", "profit"):
            df[c] = _numbers(df[c]).astype(float)
        df["price"] = (df["unit_cost"] + df["profit"] / df["qty"]).clip(lower=0)
        df = df[(df["qty"] > 0) & (df["unit_cost"] > 0)][["menu", "key", "qty", "unit_cost", "price"]].copy()
        if len(df):
            df["_h"] = _hash(df, ["menu", "key"])
            keep.add(df)
    d = keep.settle()
    if not len(d):
        raise ValueError("no outcome in data/menus has a cost and a quantity")
    d = _offers(d, lambda keys: (_lines(folder, lines, keys), {}))
    d = d[d["group"] != ""]
    if not len(d):
        raise ValueError(f"no line of data/menus has a price group in {lines.get('file')}")
    d = d.assign(own=d["unit_cost"], title=[t or k for t, k in zip(d["title"], d["key"])], _c=_step(d["unit_cost"]))
    d = d.drop_duplicates(["group", "listing", "_c"]).head(RECORDED)
    return _judged(d.assign(item=d["key"] if by_id else d["title"]))


def outcomes(folder: str, spec: dict, by_id: bool) -> tuple[dict, dict[str, str]]:
    """The history's outcomes from the table the robot named: one an item, its own price and the sale its outcome was booked at (none: it did not sell)."""
    import pandas as pd
    keep = Lowest(RECORDED, one_by="_r")
    for df in frames(folder, spec, ("group", "own", "booked", "name", "item")):
        d = pd.DataFrame({"group": _ids(df["group"]), "own": _numbers(df["own"]).to_numpy(dtype=float),
                          "price": _numbers(df["booked"]).fillna(0).clip(lower=0).to_numpy(dtype=float),
                          "item": _items(df, BY[by_id]),
                          "me": _items(df, ("item", "name"))})
        d["title"] = [a or b for a, b in zip(_texts(df["name"]) if "name" in df else d["me"], d["me"])]
        d["_r"], d["_h"] = _hash(d, ["group", "own", "price"]), _hash(d, ["me"])
        keep.add(d[(d["group"] != "") & (d["own"] > 0)])
    d = keep.settle()
    if not len(d):
        raise ValueError(f"no row of {_file(spec)} has a price group and an own price above 0")
    return _judged(d)


STAMP = re.compile(r"(?<![0-9A-Za-z])20\d\d([-_.]?)[01]\d\1[0-3]\d(?:[T _][0-2]\d[:-]?[0-5]\d(?:[:-]?[0-5]\d(?:\.\d+)?)?Z?)?"
                   r"(?![0-9A-Za-z])")
SEPS = " @:;|#/_.-"


def _cut(key: str, start: int, end: int) -> str:
    """The key without key[start:end] and the one separator that held it."""
    head, tail = key[:start], key[end:]
    if head and head[-1] in SEPS:
        head = head[:-1]
    elif tail and tail[0] in SEPS:
        tail = tail[1:]
    return head + tail or key


def without_menu(menu: list[str], key: list[str]) -> tuple[list[str], bool]:
    past = [i for i, m in enumerate(menu) if m != "0"]
    if not past:
        return list(key), True

    def cut(k: str, m: str, end: bool) -> str:
        n = len(m) + 1
        if len(k) > n and (k[-n] in SEPS and k.endswith(m) if end else k[n - 1] in SEPS and k.startswith(m)):
            return k[:-n] if end else k[n:]
        return k
    for end in (True, False):
        out = [cut(k, m, end) for k, m in zip(key, menu)]
        if sum(out[i] != key[i] for i in past) >= 0.99 * len(past):
            return out, True
    found = [[(x.group(), x.span()) for x in STAMP.finditer(k)] for k in key]
    for nth in (-1, -2):
        days: dict[str, set[str]] = {}
        for m, f in zip(menu, found):
            days.setdefault(m, set()).add(f[nth][0] if len(f) >= -nth else "")
        own = [min(v) for m, v in days.items() if m != "0" and len(v) == 1 and "" not in v]
        if len(set(own)) > 1 and len(own) >= 0.95 * (len(days) - ("0" in days)):
            return [_cut(k, *f[nth][1]) if len(f) >= -nth and len(days[m]) == 1 else k
                    for k, m, f in zip(key, menu, found)], False
    return list(key), True


def _step(cost: Any) -> list[int]:
    return [round(20 * math.log(c)) if c > 0 else 0 for c in cost]


def _alike(name: list[str], key: list[str], cost: Any) -> bool:
    """Do rows of different keys that one name joins cost about the same, next to rows of different names?"""
    logs = [math.log(c) if c > 0 else 0.0 for c in cost]
    first: dict[str, int] = {}
    same: dict[str, float] = {}
    for i, n in enumerate(name):
        j = first.setdefault(n, i)
        if key[j] != key[i]:
            same.setdefault(n, abs(logs[i] - logs[j]))
    one = [logs[i] for i in first.values()]
    apart = sorted(abs(a - b) for a, b in zip(one, one[1:]))
    close = sorted(same.values())
    return bool(close and apart) and close[len(close) // 2] < apart[len(apart) // 2] / 2


def listings(bare: list[str], title: list[str], cost: Any) -> list[int]:
    """Which rows are one and the same offer, on whatever menu: one key (but for its menu's name), or one title at one cost."""
    boss = list(range(len(bare)))

    def top(i: int) -> int:
        while boss[i] != i:
            boss[i] = i = boss[boss[i]]
        return i
    for names in (bare, [t and f"{t.lower()}|{c:.5g}" for t, c in zip(title, cost)]):
        first: dict[str, int] = {}
        for i, n in enumerate(names):
            if n:
                boss[top(i)] = top(first.setdefault(n, i))
    return [top(i) for i in range(len(bare))]


def _offers(d: Any, tables: Any) -> Any:
    """The rows (their `menu`, `key`, `unit_cost`) with `listing`, `title`, `group`, and `named`: the title is the declared table's."""
    keys = d["key"].tolist()
    bare, certain = without_menu(d["menu"].tolist(), keys)
    declared, catalog = tables(set(keys) | set(bare))
    short = bare
    if not certain and not _alike(bare, keys, d["unit_cost"].tolist()):
        bare = keys
    of = [declared.get(k) or declared.get(b) or ("", "") for k, b in zip(keys, short)]
    title = [t or catalog.get(k) or catalog.get(b) or "" for (_, t), k, b in zip(of, keys, short)]
    return d.assign(title=title, group=[g for g, _ in of], named=[bool(t) for _, t in of],
                    listing=listings(bare, title, d["unit_cost"]))


def _file(spec: dict) -> str:
    return str(spec.get("file")) + (" (after its `where`)" if spec.get("where") else "")


def _counts(folder: str, sold: dict) -> dict[str, int]:
    import pandas as pd
    parts: list[Any] = []
    for df in _sold(folder, sold):
        parts.append(pd.DataFrame({"group": df["group"].astype("category"), "h": _sale(df)}).drop_duplicates("h"))
    if not parts:
        return {}
    d = pd.concat([p.astype({"group": object}) for p in parts], ignore_index=True).drop_duplicates("h")
    return {str(g): int(n) for g, n in d["group"].value_counts().items()}


def _pick(n: dict[str, int], used: dict[str, int], least: int, per: int, most: int) -> dict[str, int]:
    """The groups to send, those the history's outcomes use most first, then the largest: {group: 1}, `most` rows."""
    out, total = {}, 0
    for g in sorted(n, key=lambda k: (-used.get(k, 0), -n[k], k)):
        if n[g] < least:
            continue
        if total + min(n[g], per) > most:
            break
        out[g], total = 1, total + min(n[g], per)
    return out


def groups(folder: str, sold: dict, n: dict[str, int], used: dict[str, int]) -> dict:
    want = _pick(n, used, GROUP_MIN, PER_GROUP, GROUP_ROWS)
    if sum(min(n[g], PER_GROUP) for g in want) < 200:
        raise ValueError(f"{sum(n.values())} sales in {len(n)} price groups: too few groups of {GROUP_MIN} sales or more "
                         "(rows alike in every column you named are one sale)")
    keep = Lowest(PER_GROUP, per="group", one_by="_i")
    for df in _sold(folder, sold):
        df = df[df["group"].isin(want)].copy()
        if len(df):
            df["_h"] = _sale(df)
            keep.add(df)
    d = keep.settle()
    say = "name" if "name" in d else "item" if "item" in d else ""
    return {"group": d["group"].tolist(), "price": _plain(d["price"]),
            **({"paid": _plain(d["paid"])} if "paid" in d else {}), **({"name": _texts(d[say])} if say else {})}


def own_sold(folder: str, sold: dict, n: dict[str, int], used: dict[str, int], by_id: bool) -> dict:
    want = _pick({g: c for g, c in n.items() if g in used}, used, 3, SOLD_PER_GROUP, SOLD_ROWS)
    if not want:
        raise ValueError("no price group of the history's outcomes has 3 real sales")
    keep = Lowest(SOLD_PER_GROUP, per="group", once="_s")
    for df in _sold(folder, sold):
        df = df[df["group"].isin(want)].copy()
        if len(df):
            df["_s"] = _sale(df)
            df["item"] = _items(df, BY[by_id], row="sale")
            df["_h"] = _hash(df, ["group", "item"])
            keep.add(df)
    d = keep.settle()
    out = {"group": d["group"].tolist(), "item": [_mark(v) for v in d["item"]], "price": _plain(d["price"])}
    if "paid" in d:
        out["paid"] = _plain(d["paid"])
    if "at" in d:
        import pandas as pd
        t = pd.to_datetime(d["at"], errors="coerce", utc=True, format="mixed") if d["at"].dtype == object \
            or pd.api.types.is_string_dtype(d["at"]) else d["at"]
        out["at"] = _plain(pd.Series(t).rank(method="dense").to_numpy())
    return out


def _fit(req: dict) -> list[str]:
    def fits() -> bool:
        return len(json.dumps(req, ensure_ascii=False, separators=(",", ":")).encode()) <= BODY_MAX
    named = [t for t in (req.get(p) or {} for p in ("groups", "sides", "mix")) if "name" in t]
    for most in (80, 50, 30):
        if fits():
            return []
        for t in named:
            t["name"] = [v[:most] for v in t["name"]]
    if fits():
        return []
    left = ["mix"] if req.pop("mix", None) else []
    if not fits():
        for t in named:
            del t["name"]
    return left


def sample(job: dict) -> dict:
    folder, sold, lines, booked = job["folder"], job.get("sold"), job.get("lines"), job.get("outcomes")
    req: dict[str, Any] = {}
    skipped: dict[str, str] = {}
    shown: dict[str, dict[str, str]] = {}

    def part(name: str, fn: Any) -> Any:
        """One part's trouble is its own."""
        try:
            return fn()
        except ValueError as e:
            skipped[name] = str(e)[:300]
        return None

    kept = kept_back(folder, job)
    past = part("sides", lambda: past_menus(folder, job.get("horizon"), job.get("newest"), kept))
    got = part("sides", lambda: sides(folder, lines, past, kept)) if past is not None else None
    if got:
        req["sides"], shown["today"] = got
    got = part("mix", lambda: mix(folder, lines, past, kept)) if past is not None else None
    if got:
        req["mix"], shown["mix"] = got
    if sold:
        by_id = bool(sold.get("item") and (not booked or booked.get("item")))
        rec = part("own", lambda: outcomes(folder, booked, by_id)) if booked else \
            part("own", lambda: recorded(folder, lines, past or {}, by_id, kept)) if lines and lines.get("group") else None
        used: dict[str, int] = {}
        for g in rec[0]["group"] if rec else ():
            used[g] = used.get(g, 0) + 1
        n = part("groups", lambda: _counts(folder, sold)) or {}
        if n:
            got = part("groups", lambda: groups(folder, sold, n, used))
            if got:
                req["groups"] = got
                left = sum(c >= GROUP_MIN for c in n.values()) - len(set(got["group"]))
                if left > 0:
                    skipped["groups"] = (f"{left:,} more price groups: a check holds {GROUP_ROWS:,} sales, first of the "
                                         "groups your outcomes use, then of the largest")
            if rec:
                s = part("own", lambda: own_sold(folder, sold, n, used, by_id))
                if s:
                    req["own"], shown["own"] = {"sold": s, "recorded": rec[0]}, rec[1]
        else:
            why = skipped.setdefault("groups", f"no row of {_file(sold)} has a price group and a number above 0 as its "
                                               "price")
            if booked or (lines or {}).get("group"):
                skipped.setdefault("own", why)
    for name in _fit(req):
        skipped[name] = "the sample is too large to send with this part: shorter titles, or fewer feature columns"
    return {"ok": True, "request": req, "skipped": skipped, "titles": shown,
            "rows": {k: len(v.get("price") or v.get("gain") or v["recorded"]["price"]) for k, v in req.items()}}


def main() -> int:
    from .history_child import oom_first
    oom_first()
    try:
        out = sample(json.loads(sys.stdin.read()))
        text = json.dumps(out, allow_nan=False)
    except Exception as e:
        text = json.dumps({"error": str(e)[:500] or type(e).__name__, "kind": type(e).__name__})
    sys.stdout.write("\n" + text + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
