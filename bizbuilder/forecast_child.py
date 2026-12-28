"""The rows of `hcb forecast` (forecast.py), read in a process of its own as goods_child reads the goods check's."""
from __future__ import annotations

import json
import math
import sys
from typing import Any

from .goods_child import Lowest, _chunks, _hash, _ids, columns_of, declared_path

LEARN_MAX, ASK_MAX, COLUMNS_MAX = 10_000, 20_000, 200
LEARN_CELLS = ASK_CELLS = 600_000
BODY = 6_000_000
MOSTLY = 0.95
KINDS_MAX, KIND_LEN = 200, 60
ROWS = 6000


def _column(s: Any) -> Any:
    """A column as the model takes it: numbers (a day counts days), or kinds as short texts."""
    import numpy as np
    import pandas as pd
    if pd.api.types.is_bool_dtype(s.dtype) or pd.api.types.is_numeric_dtype(s.dtype):
        return pd.to_numeric(s, errors="coerce").astype(float)
    def days(d: Any) -> Any:
        return (d.dt.as_unit("s") - pd.Timestamp(0, tz="UTC").as_unit("s")) / np.timedelta64(1, "D")
    if pd.api.types.is_datetime64_any_dtype(s.dtype):
        return days(pd.to_datetime(s, utc=True))
    there = s.notna() & (s.astype(str).str.strip() != "")
    if there.any():
        need = there.sum() * (MOSTLY if s[there].astype(str).nunique() > 10 else 1)
        n = pd.to_numeric(s, errors="coerce")
        if n.notna().sum() >= need:
            return n.astype(float)
        if s[there].astype(str).str.match(r"\s*\d{4}[-/]\d\d?[-/]\d\d?").mean() >= MOSTLY:
            d = pd.to_datetime(s, errors="coerce", utc=True, format="mixed")
            if d.notna().sum() >= need:
                return days(d)
    return pd.Series([v[:KIND_LEN] or None for v in _ids(s)], index=s.index, dtype=object)


def _read(folder: str, spec: dict, cols: list[str], most: int, target: str = "") -> tuple[Any, int, int]:
    """(at most `most` rows, `_i` their place in the file; the rows there were; those with a `target`, the only ones that are taken)."""
    path, where, at, total, known = declared_path(folder, spec), spec.get("where") or {}, 0, 0, 0
    keep = Lowest(most)
    for df in _chunks(path, list(dict.fromkeys([*cols, *where]))):
        lack = [c for c in [*cols, *where] if c not in df.columns]
        if lack:
            raise ValueError(f"{spec['file']} has no column {', '.join(lack)}")
        df = df.assign(_i=range(at, at + len(df)))
        at += len(df)
        for c, v in where.items():
            df = df[_ids(df[c]).isin(set(_ids(v if isinstance(v, list) else [v])))]
        total += len(df)
        if target and len(df):
            df = df[[bool(v) for v in _ids(df[target])]]
        known += len(df)
        if len(df):
            keep.add(df[["_i", *cols]].assign(_h=_hash(df, ["_i"])))
    return keep.settle(), total, known


def _list(s: Any) -> list:
    return [None if v is None or isinstance(v, float) and not math.isfinite(v) else
            float(f"{v:.8g}") if isinstance(v, float) else v for v in s]


def rows(job: dict) -> dict:
    import pandas as pd
    folder, target, ask = job["folder"], job["target"], job.get("ask") or ""
    spec = {"file": job["file"], "where": job.get("where") or {}}
    have = columns_of(declared_path(folder, spec))
    theirs = set(columns_of(declared_path(folder, {"file": ask}))) if ask else set(have)
    if target not in have:
        raise ValueError(f"{job['file']} has no column {target} (it has {', '.join(have[:40])})")
    by = [c for c in job.get("by") or [c for c in have if c in theirs] if c != target]
    lack = [c for c in by if c not in have or c not in theirs]
    if lack:
        raise ValueError(f"no column {', '.join(lack)} in {job['file'] if lack[0] not in have else ask}")
    if not by or len(by) > COLUMNS_MAX:
        raise ValueError(f"{len(by)} columns to forecast from: 1 to {COLUMNS_MAX} (name them with --by)")
    n = max(20, min(int(job.get("rows") or ROWS), LEARN_MAX * (1 if ask else 2), ASK_CELLS // len(by)))
    a, total, known = _read(folder, spec, [*by, target], n, target)
    if known < 20:
        raise ValueError(f"{known} of {total:,} rows have a {target}: too few to learn from (20)")
    y = _column(a[target])
    unread = [[int(i), v[:KIND_LEN]] for i, v in zip(a["_i"][y.isna()], _ids(a[target][y.isna()]))]
    a, y = a[y.notna()], y[y.notna()].reset_index(drop=True)
    b, asked, _ = _read(folder, {"file": ask}, by, min(ASK_MAX, ASK_CELLS // len(by))) if ask else (a, total, 0)
    if not len(b):
        raise ValueError(f"{ask} has no rows")
    both = pd.concat([a[["_i", *by]].assign(_ask=False), b[["_i", *by]].assign(_ask=True)], ignore_index=True)
    left, use = {}, {}
    for c in by:
        v = _column(both[c])
        kinds = v.nunique() if v.dtype == object else 0
        if kinds > KINDS_MAX:
            left[c] = f"free text ({kinds:,} different values)"
        elif not v[~both["_ask"]].notna().any():
            left[c] = "no value"
        else:
            use[c] = v
    if not use:
        raise ValueError(f"no usable column beside {target}: " + "; ".join(f"{c}: {w}" for c, w in left.items()))
    x = pd.DataFrame(use)
    X, Q = x[~both["_ask"]].reset_index(drop=True), x[both["_ask"]].reset_index(drop=True)
    most = min(LEARN_MAX, LEARN_CELLS // len(use))
    at = b["_i"].reset_index(drop=True)
    half = X.index % 2 == 1
    learns, calls = [], []
    for learn, want in [(X.index, Q.index)] if ask else [(X.index[half], X.index[~half]), (X.index[~half], X.index[half])]:
        def table(index: Any) -> dict:
            return {**{c: _list(X.loc[index, c]) for c in use}, target: _list(y.loc[index])}
        L = table(learn[:most])
        one = len(json.dumps(L, ensure_ascii=False).encode()) / len(learn[:most])
        fits = int(BODY / 2 / one)
        if len(learn[:most]) > fits:
            L = table(learn[:fits])
        learns.append(L)
        for i in range(0, len(want), max(1, fits)):
            part = want[i:i + max(1, fits)]
            calls.append({"learn": len(learns) - 1, "ask": {c: _list(Q.loc[part, c]) for c in use},
                          "at": [int(v) for v in at.loc[part]], "actual": None if ask else _list(y.loc[part])})
    return {"ok": True, "learns": learns, "calls": calls, "by": list(use), "left_out": left, "unread": unread[:20],
            "unread_rows": len(unread), "total": total, "known": known, "asked": asked}


def main() -> int:
    from .history_child import oom_first
    oom_first()
    try:
        text = json.dumps(rows(json.loads(sys.stdin.read())), allow_nan=False)
    except Exception as e:
        text = json.dumps({"error": str(e)[:500] or type(e).__name__, "kind": type(e).__name__})
    sys.stdout.write("\n" + text + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
