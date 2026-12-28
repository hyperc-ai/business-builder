from __future__ import annotations

import base64
import io
import json
import math
import pathlib
import sys
from typing import Any

from .goods_child import _chunks, _ids, _numbers, columns_of, declared_path

LINES_MAX = 1_000_000
BYTES_MAX = 12 * 1024 * 1024
COLUMNS_MAX = 40
MOSTLY = 0.95
NAME_MAX = 200
LINE = ("key", "menu")
LOOK_MENUS, LOOK_ROWS = 40, 100_000
LOOK_MIN = 30

WORDS = {
    "no_key": "{file} has no column {lack}: a row is a past line, named by its key and menu as in data/menus",
    "no_rows": "{file} has no rows",
    "no_match": ("no row of {file} is a past line with an outcome of P34's last build. key and menu must be written as in "
                 "data/menus (there: key {key}, menu {menu}; in {file}: key {mine}, menu {my_menu})"),
    "one_menu": "menu {menu} alone has {n:,} rows; a test takes {most:,}. Name fewer lines",
    "too_big": "one menu of these columns is larger than P34 takes ({most} MB): name fewer columns with --columns",
    "twice": ("rows {a} and {b} of {file} are the same line (key, menu{qty}) with different values. {fix}"),
    "twice_qty": "One row a line, or a `qty` column when the value differs by quantity",
    "twice_row": "One row a line and quantity",
    "unusable": "{file} has columns that cannot be tested: {why}",
    "text": "not a number column",
    "empty": "no value on these lines",
    "several": "every line of {file} has more than one T in the menu it names: P34 cannot tell which one is meant",
    "renumbered": ("the menu ids of {file} mean other dates than in the build P34 has: {why}. The values would stand at the "
                   "wrong dates. Write the ids that build had, or test after the next build; and never number the menus "
                   "anew when you rebuild the history"),
    "other_menu": "what stood in menu {then} stands in menu {now} of data/menus now",
    "moved": "T of the same ids moved by {by}, not by one number for all",
    "passed": "T of the same ids moved by {by:g}, while about {n:.3g} units of T have passed",
    "unsendable": ("P34 cannot take the lines of this history: a key or a menu id has over {most} letters, or T is not a "
                   "finite number"),
}


class Refused(ValueError):
    """What is wrong with the robot's file, in words it can act on."""


def _lines(df: Any, qty: bool) -> Any:
    """A number for each row's line: the same for the same key and menu (and quantity), however each table keeps them."""
    import pandas as pd
    named = {c: _ids(df[c]) for c in (*LINE, *(("qty",) if qty else ()))}
    return pd.util.hash_pandas_object(pd.DataFrame(named), index=False).to_numpy()


def _example(df: Any) -> tuple[str, str]:
    return tuple(_ids(df[c].head(1)).iloc[0][:60] for c in LINE)


def _there(df: Any) -> Any:
    return (df["key"].notna() & df["menu"].notna()).to_numpy()


def _short(s: Any) -> Any:
    import pandas as pd
    if pd.api.types.is_numeric_dtype(s.dtype) or pd.api.types.is_datetime64_any_dtype(s.dtype):
        return True
    return (s.astype(str).str.len() <= NAME_MAX).to_numpy()


def _kept(path: str, columns: tuple[str, ...]):
    import numpy as np
    import pyarrow as pa
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(path, pre_buffer=False)
    lack = [c for c in (*columns, "T", "profit") if c not in pf.schema_arrow.names]
    if lack:
        raise ValueError(f"the request P34 got has no column {', '.join(lack)}")
    for batch in pf.iter_batches(batch_size=65536, columns=list(dict.fromkeys([*columns, "T", "profit"]))):
        df = batch.to_pandas()
        df = df.assign(_t=_numbers(df["T"]).astype("float64"))
        df["_ok"] = ((df["_t"] < 0) & np.isfinite(df["_t"]) & _numbers(df["profit"]).notna() & _short(df["key"])
                     & _short(df["menu"]))
        named = _there(df) & df["_t"].notna().to_numpy()
        if named.any():
            yield batch.filter(pa.array(named)), df[named].reset_index(drop=True)


def _newest(path: str) -> dict[str, float]:
    """The kept request's menus with an outcome, the newest first, and the T of each."""
    late: dict[str, float] = {}
    for _batch, df in _kept(path, LINE):
        df = df[df["_ok"]]
        for m, t in df["_t"].groupby(_ids(df["menu"])).max().items():
            late[m] = max(late.get(m, -math.inf), float(t))
    return {m: late[m] for m in sorted(late, key=lambda m: (late[m], m), reverse=True)}


def _rows(path: pathlib.Path, columns: list[str], kept: str):
    """The robot's file, a chunk at a time."""
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    texts = {}
    for f in pq.read_schema(kept) if path.suffix == ".csv" else ():
        kind = f.type.value_type if pa.types.is_dictionary(f.type) else f.type
        if f.name in LINE and (pa.types.is_string(kind) or pa.types.is_large_string(kind)):
            texts[f.name] = str
    if not texts:
        yield from _chunks(path, columns)
        return
    with pd.read_csv(path, chunksize=65536, low_memory=False, usecols=lambda c: c in columns, dtype=texts) as chunks:
        yield from chunks



def _item(key: str, menu: str) -> str:
    head, there, tail = key.rpartition(menu) if menu else ("", "", key)
    return head + tail if there and not head[-1:].isalnum() and not tail[:1].isalnum() else key


def _look(frames: Any, rank: dict[str, int], values: list[str], every: int) -> Any:
    import numpy as np
    import pandas as pd
    parts = [pd.DataFrame({"who": np.empty(0, "uint64"), "rank": np.empty(0, "int64"), "t": [], "what": np.empty(0, "uint64")})]
    for df in frames:
        ids = _ids(df["menu"])
        place = ids.map(rank)
        there = (place.notna() & df["key"].notna() & _numbers(df["profit"]).notna()).to_numpy()
        df, place, ids = df[there], place[there], ids[there]
        named = {"key": [_item(k, m) for k, m in zip(_ids(df["key"]), ids)], **({"qty": _ids(df["qty"])} if "qty" in df else {})}
        who = pd.util.hash_pandas_object(pd.DataFrame(named, index=df.index), index=False).to_numpy()
        what = pd.DataFrame({c: _numbers(df[c]).astype("float32") for c in values})
        parts.append(pd.DataFrame({"who": who, "rank": place.to_numpy(dtype="int64"), "t": _numbers(df["T"]).to_numpy(float),
                                   "what": pd.util.hash_pandas_object(what, index=False).to_numpy()})[who % every == 0])
    return pd.concat(parts, ignore_index=True)


def _other_menu(then: Any, now: Any, menus: list[str]) -> tuple[bool | None, str]:
    """(True: the lines of the build stand under the same ids in data/menus now, False: under other ones, None: they do not say, why)."""
    import numpy as np

    def marks(d: Any, by: int, *cols: str) -> Any:
        h = (d["rank"].to_numpy() + by).astype("uint64")
        for c in cols:
            h = (h ^ d[c].to_numpy(dtype="uint64")) * np.uint64(0x9E3779B97F4A7C15)
            h ^= h >> np.uint64(29)
        return h

    def count(rows: Any) -> Any:
        return np.bincount(at[rows], minlength=len(menus))

    lines, same, at = marks(then, 0, "who"), marks(then, 0, "who", "what"), now["rank"].to_numpy()
    own, stay, most, why = np.isin(marks(now, 0, "who", "what"), same), [], 0, ""
    for by in (n for n in range(1 - len(menus), len(menus)) if n):
        there, other = np.isin(marks(now, by, "who"), lines), np.isin(marks(now, by, "who", "what"), same)
        mine, its = count(own & there & ~other), count(other & ~own)
        moved = its * ((its > 3 * mine) & (2 * its >= count(there & ~(own & other))))
        if abs(by) == 1:
            stay.append(int(mine.sum()))
        if moved.sum() > most:
            most, r = int(moved.sum()), int(moved.argmax())
            why = WORDS["other_menu"].format(then=menus[r + by], now=menus[r])
    if most >= LOOK_MIN:
        return False, why
    return True if min(stay, default=0) >= LOOK_MIN else None, ""


def _uneven(old: Any, new: Any, gap: float) -> str:
    import numpy as np
    d = np.asarray(new, float) - np.asarray(old, float)
    d = d[np.isfinite(d)]
    return WORDS["moved"].format(by=f"{d.min():g} to {d.max():g}") if len(d) and np.ptp(d) > gap / 2 else ""


def _dates(job: dict, order: dict[str, float], gaps: Any) -> bool:
    import numpy as np
    import pyarrow.parquet as pq
    from .p34 import iter_frames
    if job.get("now") in (None, "same"):
        return job.get("now") == "same"
    path, rank, passed = pathlib.Path(job["now"]), {m: i for i, m in enumerate(list(order)[:LOOK_MENUS])}, job.get("passed")
    have = set(columns_of(path)) & set(pq.read_schema(job["menus"]).names)
    if not {*LINE, "T", "profit"} <= have:
        return False
    values = [c for c in ("unit_cost", "unit_price", "profit") if c in have]
    use = list(dict.fromkeys([*LINE, "T", *values, *(["qty"] if "qty" in have else [])]))
    every = 1 + pq.read_metadata(job["menus"]).num_rows * len(rank) // len(order) // LOOK_ROWS
    then = _look((df[df["_ok"]] for _b, df in _kept(job["menus"], tuple(use))), rank, values, every)
    now = _look(iter_frames(path, columns=use), rank, values, every)
    said, why = _other_menu(then, now, list(rank))
    if said is None:
        t = then.merge(now, on=["who", "rank"], suffixes=("", "_now"))
        why = _uneven(t["t"], t["t_now"], gaps.min())
        if len(t) and passed is not None and not why:
            by = float((t["t_now"] - t["t"]).median())
            said = by < gaps.min() / 2 and abs(by + passed) < 0.9 * float(np.median(gaps))
            why = "" if said else WORDS["passed"].format(by=by, n=passed)
    if why:
        raise Refused(WORDS["renumbered"].format(file=job["file"], why=why))
    return bool(said)


def _numeric(df: Any, c: str) -> tuple[Any, int, int]:
    import numpy as np
    import pandas as pd
    s = df[c]
    text = not pd.api.types.is_numeric_dtype(s.dtype)
    there = int((s.notna() & (s.astype(str).str.strip() != "")).sum()) if text else int(s.notna().sum())
    if pd.api.types.is_datetime64_any_dtype(s.dtype) or pd.api.types.is_timedelta64_dtype(s.dtype):
        return np.full(len(s), np.nan, "float32"), there, 0
    v = _numbers(s).to_numpy(dtype="float64", na_value=np.nan)
    good = int((~np.isnan(v)).sum())
    with np.errstate(over="ignore"):
        v = v.astype("float32")
    v[~np.isfinite(v)] = np.nan
    return v, there, good


def _all_usable(file: str, left: dict, must: bool) -> None:
    """Refused for a column the robot named that cannot be tested, or when none can; the rest are only left out."""
    if left and must:
        said = "; ".join(f"{c}: {why}" for c, why in list(left.items())[:10])
        raise Refused(WORDS["unusable"].format(file=file, why=said))


def table(job: dict) -> tuple[Any, dict]:
    import numpy as np
    import pandas as pd
    import pyarrow as pa
    folder, name, kept = job["folder"], str(job["file"]), str(job["menus"])
    path = declared_path(folder, {"file": name})
    have = columns_of(path)
    lack = [c for c in LINE if c not in have]
    if lack:
        raise Refused(WORDS["no_key"].format(file=name, lack=" and ".join(lack)))
    qty = "qty" in have
    cols = [c for c in job["columns"] if c in have]
    by, own_t = [*LINE, *(["qty"] if qty else [])], [c for c in ("T",) if c in have]

    order = _newest(kept)
    if not order:
        raise ValueError(WORDS["unsendable"].format(most=NAME_MAX))
    rows, unknown, n_of, example = 0, 0, dict.fromkeys(order, 0), ("", "")
    for df in _rows(path, list(LINE), kept):
        rows += len(df)
        df = df[_there(df)]
        for m, n in _ids(df["menu"]).value_counts().items():
            if m in n_of:
                n_of[m] += int(n)
            else:
                unknown += int(n)
        if len(df) and not example[0]:
            example = _example(df)
    if not rows:
        raise Refused(WORDS["no_rows"].format(file=name))
    past, take, total = [m for m in order if n_of[m]], [], 0
    for m in past:
        if total + n_of[m] > LINES_MAX:
            if not take:
                raise Refused(WORDS["one_menu"].format(menu=m, n=n_of[m], most=LINES_MAX))
            break
        take.append(m)
        total += n_of[m]
    gaps = np.diff(np.unique(list(order.values())))
    dates = _dates(job, order, gaps) if take and len(gaps) else False

    parts, at, there, numbers = [], 0, dict.fromkeys(cols, 0), dict.fromkeys(cols, 0)
    wanted = set(take)
    for df in _rows(path, [*by, *cols, *own_t], kept):
        df = df.assign(_i=range(at, at + len(df)))
        at += len(df)
        df = df[_there(df)]
        df = df[_ids(df["menu"]).isin(wanted).to_numpy()]
        if not len(df):
            continue
        part: dict[str, Any] = {"_h": _lines(df, qty), "_i": df["_i"].to_numpy(), **{"_T": _numeric(df, c)[0] for c in own_t}}
        for i, c in enumerate(cols):
            part[f"c{i}"], n, good = _numeric(df, c)
            there[c] += n
            numbers[c] += good
        parts.append(pd.DataFrame(part))
    left = {c: WORDS["text"] for c in cols if numbers[c] < MOSTLY * there[c]}
    use = [(f"c{i}", c) for i, c in enumerate(cols) if c not in left]
    _all_usable(name, left, bool(job.get("named")) or not use)
    mine = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame({"_h": np.empty(0, "uint64"), "_i": []})
    del parts
    mine = mine.drop_duplicates(["_h", *(c for c, _ in use if c in mine)])
    again = mine["_h"].duplicated(keep=False)
    if again.any():
        two = mine[mine["_h"] == mine.loc[again, "_h"].iloc[0]]["_i"].tolist()
        raise Refused(WORDS["twice"].format(a=int(two[0]) + 1, b=int(two[1]) + 1, file=name, qty=", qty" if qty else "",
                                            fix=WORDS["twice_row" if qty else "twice_qty"]))
    mine = mine.sort_values("_h", ignore_index=True)
    known = mine["_h"].to_numpy()

    sent, marks = [], []
    rank = {m: i for i, m in enumerate(take)}
    theirs = ("?", "?")
    for batch, df in _kept(kept, tuple(by)) if len(known) else ():
        if theirs[0] == "?" and df["_ok"].any():
            theirs = _example(df[df["_ok"]])
        h = _lines(df, qty)
        mark = pd.DataFrame({"h": h, "t": df["_t"], "ok": df["_ok"]})
        got = np.isin(h, known) & ~mark.duplicated().to_numpy()
        if got.any():
            sent.append(batch.filter(pa.array(got)))
            marks.append(mark[got].assign(m=_ids(df["menu"][got]).map(rank)))
    if not any(m["ok"].any() for m in marks):
        if theirs[0] == "?":
            theirs = next((_example(df[df["_ok"]]) for _b, df in _kept(kept, LINE) if df["_ok"].any()), theirs)
        raise Refused(WORDS["no_match"].format(file=name, key=theirs[0], menu=theirs[1], mine=example[0] or "?",
                                               my_menu=example[1] or "?"))
    lines, mark = pa.Table.from_batches(sent), pd.concat(marks, ignore_index=True)
    del sent, marks
    mark["ok"] = mark.groupby(["h", "t"])["ok"].transform("any")
    once = ~mark.duplicated(["h", "t"])
    times = mark[once].groupby("h")["t"].transform("size").reindex(mark.index)
    several = int(mark.loc[once & (times > 1), "h"].nunique())
    good = (once & (times == 1) & mark["ok"]).to_numpy()
    if not good.any():
        raise Refused(WORDS["several"].format(file=name))
    pick = np.flatnonzero(good)
    pick = pick[np.argsort(mark["m"].to_numpy()[pick], kind="stable")]
    lines, mark = lines.take(pa.array(pick)), mark.iloc[pick]
    values = mine.iloc[np.searchsorted(known, mark["h"].to_numpy())]
    if own_t and len(gaps) and (not dates or job.get("now") == "same") and (why := _uneven(mark["t"], values["_T"], gaps.min())):
        raise Refused(WORDS["renumbered"].format(file=name, why=why))
    out = {"key": lines["key"], "T": lines["T"], "menu": lines["menu"], **({"qty": lines["qty"]} if qty else {})}
    for c in LINE:
        kind = out[c].type.value_type if pa.types.is_dictionary(out[c].type) else out[c].type
        if not (pa.types.is_string(kind) or pa.types.is_large_string(kind) or pa.types.is_integer(kind)
                or pa.types.is_floating(kind)):
            out[c] = out[c].cast(pa.string())
    for c, col in use:
        v = values[c].to_numpy()
        if np.isnan(v).all():
            left[col] = WORDS["empty"]
        else:
            out[col] = pa.array(v, from_pandas=True)
    names = [c for _i, c in use if c in out]
    _all_usable(name, left, bool(job.get("named")) or not names)
    return pa.table(out), {"columns": names, "left_out": left, "rows": rows, "unknown": unknown, "several": several,
                           "dates": dates, "past_menus": len(past), "_menu": mark["m"].to_numpy()}


def packed(tab: Any, menu: Any) -> tuple[bytes, int, int]:
    import numpy as np
    import pyarrow.parquet as pq
    menus = np.unique(menu)
    keep = len(menus)
    while True:
        n = int(np.searchsorted(menu, menus[keep - 1], side="right"))
        buf = io.BytesIO()
        pq.write_table(tab.slice(0, n), buf, compression="zstd")
        size = buf.tell()
        if size <= BYTES_MAX:
            return buf.getvalue(), n, keep
        if keep == 1:
            raise Refused(WORDS["too_big"].format(most=BYTES_MAX // 1024 // 1024))
        keep = max(1, min(keep - 1, int(keep * BYTES_MAX / size * 0.95)))


def build(job: dict) -> dict:
    tab, said = table(job)
    menu = said.pop("_menu")
    data, lines, menus = packed(tab, menu)
    blank = [c for c in said["columns"] if tab[c].slice(0, lines).null_count == lines]
    if blank:
        said["left_out"].update(dict.fromkeys(blank, WORDS["empty"]))
        said["columns"] = [c for c in said["columns"] if c not in blank]
        _all_usable(str(job["file"]), said["left_out"], bool(job.get("named")) or not said["columns"])
        data, lines, menus = packed(tab.slice(0, lines).drop_columns(blank), menu[:lines])
    notes = {c: n for c, n in (job.get("notes") or {}).items() if c in said["columns"]}
    head = json.dumps({"session_id": job["session"], **({"notes": notes} if notes else {})})
    with open(job["out"], "w", encoding="ascii") as f:
        f.write(head[:-1] + ', "table": "')
        for i in range(0, len(data), 3 * 65536):
            f.write(base64.b64encode(data[i:i + 3 * 65536]).decode())
        f.write('"}')
    return {"ok": True, **said, "lines": lines, "menus": menus, "bytes": len(data)}


def main() -> int:
    from .history_child import oom_first
    oom_first()
    try:
        text = json.dumps(build(json.loads(sys.stdin.read())), allow_nan=False)
    except Refused as e:
        text = json.dumps({"refused": str(e)[:600]})
    except Exception as e:
        text = json.dumps({"error": str(e)[:500] or type(e).__name__, "kind": type(e).__name__})
    sys.stdout.write("\n" + text + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
