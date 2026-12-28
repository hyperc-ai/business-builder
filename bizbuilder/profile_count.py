"""The history's short count: only what a pipeline check asks of the history's profile, for a history whose full profile cannot have its memory."""
from __future__ import annotations

import json
import pathlib
import sys
import time
from typing import Any

from . import profile_child as pc

VERSION = 1
COLS = ("T", "menu", "key")


class _Deals:

    FOLD = 1_000_000

    def __init__(self) -> None:
        import numpy as np
        self.menu, self.key = np.zeros(0, dtype="int32"), np.zeros(0, dtype="uint64")
        self.parts: list = []
        self.held = 0

    @staticmethod
    def _distinct(m: Any, k: Any) -> tuple:
        import numpy as np
        if not len(m):
            return m, k
        o = np.lexsort((k, m))
        m, k = m[o], k[o]
        new = np.r_[True, (m[1:] != m[:-1]) | (k[1:] != k[:-1])]
        return m[new], k[new]

    def add(self, m: Any, k: Any) -> None:
        part = self._distinct(m, k)
        self.parts.append(part)
        self.held += len(part[0])
        if self.held > max(self.FOLD, len(self.menu)):
            self.fold()

    def fold(self) -> None:
        import numpy as np
        if self.parts:
            m = np.concatenate([self.menu, *(p[0] for p in self.parts)])
            k = np.concatenate([self.key, *(p[1] for p in self.parts)])
            self.parts, self.held = [], 0
            self.menu, self.key = self._distinct(m, k)

    def per_menu(self, n: int) -> Any:
        import numpy as np
        self.fold()
        return np.bincount(self.menu, minlength=n)


def _latest(tmax: Any, code: Any, t: Any) -> None:
    """Each menu's latest T so far (NaN: none yet), in place."""
    import numpy as np
    ok = ~np.isnan(t)
    np.fmax.at(tmax, code[ok], t[ok])


def _streamed(mp: pathlib.Path) -> tuple[list, Any, Any]:
    """(the menu ids, each one's latest T, its deals) of a Parquet history, a batch at a time."""
    import numpy as np
    import pandas as pd

    from .analyst_child import NULLH, _hash
    ids: dict[Any, int] = {}
    tmax = np.zeros(0)
    deals = _Deals()
    for b in pc._batches(mp, COLS, need=COLS):
        t_raw, menu = b["T"].to_pandas(), b["menu"].to_pandas()
        hist = ~((t_raw == 0) & menu.isin([0, "0"])).to_numpy()
        code, uniq = pd.factorize(menu)
        seen = np.zeros(len(uniq) + 1, dtype=bool)
        seen[code[hist]] = True
        lut = np.full(len(uniq) + 1, -1, dtype="int32")
        for j, u in enumerate(uniq):
            if seen[j]:
                lut[j] = ids.setdefault(u.item() if hasattr(u, "item") else u, len(ids))
        if len(ids) > len(tmax):
            tmax = np.concatenate([tmax, np.full(len(ids) - len(tmax), np.nan)])
        m = lut[code]
        m[~hist] = -1
        k = _hash(b["key"])
        ok = m >= 0
        _latest(tmax, m[ok], pd.to_numeric(t_raw, errors="coerce").to_numpy(dtype=float)[ok])
        ok &= k != NULLH
        deals.add(m[ok], k[ok])
    return list(ids), tmax, deals.per_menu(len(ids))


def _whole(mp: pathlib.Path) -> tuple[list, Any, Any]:
    """The same of a csv or json history, read as compute reads it (a csv's ids are typed by the whole column, its keys the text as written): the answer cannot depend on where a chunk breaks."""
    import numpy as np
    import pandas as pd
    df, names = pc._read(mp, COLS)
    if not set(COLS) <= names:
        raise ValueError(f"data/{mp.name} has no {' or '.join(c for c in COLS if c not in names)} column")
    df = df.loc[~((df["T"] == 0) & df["menu"].isin([0, "0"])).to_numpy()]
    code, uniq = pd.factorize(df["menu"])
    kc = df["key"].cat.codes.to_numpy() if isinstance(df["key"].dtype, pd.CategoricalDtype) else \
        pd.factorize(df["key"])[0]
    tmax = np.full(len(uniq), np.nan)
    ok = code >= 0
    _latest(tmax, code[ok], pd.to_numeric(df["T"], errors="coerce").to_numpy(dtype=float)[ok])
    ok &= kc >= 0
    deals = _Deals()
    deals.add(code[ok].astype("int32"), kc[ok].astype("uint64"))
    return list(uniq), tmax, deals.per_menu(len(uniq))


def _order(ids: list, tmax: Any) -> list[int]:
    """The menus, the newest first — compute's order: the latest T, ties by the larger id."""
    import numpy as np
    import pandas as pd
    g = pd.DataFrame({"menu": ids, "T": tmax, "i": np.arange(len(ids))})
    try:
        g = g.sort_values(["T", "menu"], ascending=[False, False], na_position="last", kind="mergesort")
    except TypeError:
        g = g.assign(_id=g["menu"].astype(str)).sort_values(["T", "_id"], ascending=[False, False],
                                                            na_position="last", kind="mergesort")
    return [int(i) for i in g["i"]]


def count(folder: str | pathlib.Path, limit: int = pc.MENUS_KEPT, horizon: float | None = None) -> dict:
    from . import p34
    t0 = time.time()
    sig = pc.file_sigs(folder)
    mp, sp = p34.table_path(folder, "menus"), p34.table_path(folder, "sales")
    if not mp:
        raise ValueError("no data/menus table")
    ids, tmax, keys = (_streamed if mp.suffix == ".parquet" else _whole)(mp)
    total = len(ids)
    deals = [[pc._num(tmax[i]), int(keys[i])] for i in _order(ids, tmax)[:max(0, int(limit))]]
    del ids, tmax, keys
    pc._give_back()
    hz = pc._horizon(horizon)
    exits: dict = {}
    if sp:
        try:
            exits = pc._exits(mp, sp, hz)
        except Exception as e:
            exits = {"v": 1, "error": f"{type(e).__name__}: {e}"[:300]}
    return {"v": VERSION, "sig": sig, "total": total, "deals": deals, "exits": exits, "hz": hz,
            "seconds": round(time.time() - t0, 2)}


def main() -> int:
    pc.oom_first()
    try:
        job = json.loads(sys.stdin.read())
        out = {"ok": True, **count(job["folder"], int(job.get("menus") or pc.MENUS_KEPT), job.get("horizon"))}
    except ValueError as e:
        out = {"error": "value", "message": str(e)[:500]}
    except Exception as e:
        out = {"error": "other", "kind": type(e).__name__, "message": str(e)[:500]}
    sys.stdout.write("\n" + json.dumps(out, default=str) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
