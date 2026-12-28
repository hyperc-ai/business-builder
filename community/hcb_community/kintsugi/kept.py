"""The history a request learns from: counted, thinned where it is too large, and put beside the menu.

A history beyond ``budget`` numbers is thinned here, by whole offers and evenly over time, and says so by a weight per offer. Below that it is
kept whole.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np

from . import MIN_KNOWN, NotEnough

SPLITS = ("labeled", "unlabeled")


def numbers(column):
    """A stored column as float64, or None when it holds text. Dates become numbers, anything missing becomes NaN."""
    v = column.to_numpy(zero_copy_only=False)
    if v.dtype.kind in "Mm":
        return np.where(np.isnat(v), np.nan, v.astype(np.int64).astype(np.float64))
    try:
        return v.astype(np.float64)
    except (TypeError, ValueError):
        return None


def tables(split: str) -> list[str]:
    """The files of one part of the history that ``frame.read_grounded`` opens. Outcomes of the unlabeled part are not known, so they are not kept."""
    return [f"X_{split}.parquet", f"x_{split}_keys.parquet", f"x_{split}_dates.parquet",
            *([f"y_{split}.parquet"] if split == "labeled" else []),
            f"metadata/{split}_meta.parquet"]


def _light(folder: Path) -> dict | None:
    """What decides which offers stay: key, date, known or not, of every history row, in the order the files are read; and what the business spent."""
    import pyarrow.parquet as pq

    out = dict(key=[], date=[], known=[], split=[], spent=[])
    for i, split in enumerate(SPLITS):
        f = folder / f"X_{split}.parquet"
        n = pq.ParquetFile(f).metadata.num_rows if f.exists() else 0
        if not n:
            continue
        have = set(pq.ParquetFile(f).schema_arrow.names)
        number = lambda name, c, d: numbers(pq.read_table(folder / name, columns=[c])[c]) if d else np.ones(n)  # noqa: B023, E731
        out["key"].append(pq.read_table(folder / f"x_{split}_keys.parquet", columns=["key"])["key"].to_numpy(zero_copy_only=False))
        out["date"].append(number(f"x_{split}_dates.parquet", "date", True))
        y = number(f"y_{split}.parquet", "profit", True) if split == "labeled" else np.full(n, np.nan)
        qty, cost = number(f"X_{split}.parquet", "qty", "qty" in have), number(f"X_{split}.parquet", "lcogs", "lcogs" in have)
        out["known"].append(np.isfinite(y) & np.isfinite(qty) & (qty > 0) & np.isfinite(cost) & np.isfinite(out["date"][-1]))
        out["split"].append(np.full(n, i))
        m = folder / "metadata" / f"{split}_meta.parquet"
        took = np.zeros(n)
        if m.exists() and pq.ParquetFile(m).metadata.num_rows == n and "is_business_chosen_qty" in pq.ParquetFile(m).schema_arrow.names:
            took = np.nan_to_num(number(m.relative_to(folder), "is_business_chosen_qty", True))
        out["spent"].append(np.where(took > 0, np.nan_to_num(np.abs(cost) * qty), 0.0))
    return {k: np.concatenate(v) for k, v in out.items()} if out["key"] else None


def _offers(v: dict) -> tuple[np.ndarray, np.ndarray]:
    """The offer (one key on one date) of every history row, and which offers have a known outcome."""
    key = np.unique(v["key"], return_inverse=True)[1]
    day = np.unique(np.nan_to_num(v["date"], nan=-np.inf), return_inverse=True)[1]
    of = np.unique(day.astype(np.int64) * (int(key.max()) + 1) + key, return_inverse=True)[1]
    has = np.zeros(int(of.max()) + 1, bool)
    has[of[v["known"]]] = True
    return of, has


def _usual_spend(v: dict) -> float | None:
    """The median over the dates on which the business bought anything of what it spent. None when the record does not say what it took."""
    at = (v["spent"] > 0) & np.isfinite(v["date"])
    if not at.any():
        return None
    day = np.unique(v["date"][at], return_inverse=True)[1]
    return float(np.median(np.bincount(day, v["spent"][at])))


def _thin(v: dict, of: np.ndarray, has: np.ndarray, rows: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Which rows stay, and the weight of each: ``frame.thin`` before the menu is known."""
    import torch

    from . import frame

    offers = len(has)
    day = np.zeros(offers, np.int64)
    day[of] = np.unique(np.nan_to_num(v["date"], nan=-np.inf), return_inverse=True)[1]
    has, day, gen = torch.as_tensor(has), torch.as_tensor(day), torch.Generator().manual_seed(seed + 5)
    room = rows / max(len(of) / offers, 1.0)
    n = int(has.sum())  # what one part does not need, the other one gets
    k1, w1 = frame._sample(has, int(max(room * 0.6, room - (offers - n))), day, gen)
    k2, w2 = frame._sample(~has, int(max(room * 0.4, room - n)), day, gen)
    return (k1 | k2).numpy()[of], torch.where(k1, w1, torch.where(k2, w2, 1.0)).numpy()[of]


def _copy(source: Path, to: Path, keep: np.ndarray | None) -> None:
    """One table with the rows of ``keep``, every column in its own type and under its own name. Read in pieces: never whole in memory."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    to.parent.mkdir(parents=True, exist_ok=True)
    if keep is None:
        shutil.copyfile(source, to)
        return
    at = 0
    with pq.ParquetFile(source) as f, pq.ParquetWriter(to, f.schema_arrow, compression="zstd") as w:
        for b in f.iter_batches(batch_size=65_536):
            w.write_table(pa.Table.from_batches([b.filter(pa.array(keep[at: at + len(b)]))], schema=f.schema_arrow))
            at += len(b)


def pack(folder, out, *, budget: int, seed: int = 0) -> dict:
    """Put what is kept of the history into ``out`` and return what it holds. A history too thin to learn from raises ``NotEnough``."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    folder, out = Path(folder), Path(out)
    if not any((folder / f"X_{s}.parquet").exists() for s in SPLITS):
        raise FileNotFoundError(f"{folder} holds no history files")  # a fault of the delivery, not a verdict on the data
    v = _light(folder)
    if v is None:
        raise NotEnough(f"There is no history yet. The model needs at least {MIN_KNOWN} past offers with a known profit.")
    of, has = _offers(v)
    dated = v["date"][np.isfinite(v["date"])]
    report = dict(rows=len(of), offers=len(has), known_offers=int(has.sum()), known_rows=int(v["known"].sum()), dates=len(np.unique(dated)),
                  last_date=float(dated.max()) if len(dated) else None, usual_spend_per_date=_usual_spend(v))
    if report["known_offers"] < MIN_KNOWN:
        raise NotEnough(f"Only {report['known_offers']} past offers have a known profit. The model needs at least {MIN_KNOWN}.")
    width = max(len(pq.ParquetFile(folder / f"X_{s}.parquet").schema_arrow.names) for s in SPLITS if (folder / f"X_{s}.parquet").exists())
    rows = budget // max(width, 1)
    keep, weight = _thin(v, of, has, rows, seed) if len(of) > rows else (None, None)
    for i, split in enumerate(SPLITS):
        mine = v["split"] == i
        if not mine.any():
            continue
        for name in tables(split):
            source = folder / name
            if not source.exists():
                continue
            if name.startswith("metadata/") and pq.ParquetFile(source).metadata.num_rows != int(mine.sum()):
                continue  # the reader does not use a table that does not fit either
            _copy(source, out / name, None if keep is None else keep[mine])
        if keep is not None:
            pq.write_table(pa.table({"weight": weight[mine][keep[mine]]}), out / f"x_{split}_weight.parquet")
    if (folder / "metadata" / "metadata.json").exists():
        _copy(folder / "metadata/metadata.json", out / "metadata/metadata.json", None)
    return report | dict(rows_kept=len(of) if keep is None else int(keep.sum()), columns=width)


def menu(eval_folder, out) -> None:
    """Put the menu beside the history in ``out``. A copy: a link needs a right on Windows that members do not have."""
    import pyarrow.parquet as pq

    source = Path(eval_folder)
    days = numbers(pq.read_table(source / "x_unlabeled_dates.parquet", columns=["date"])["date"])
    found = len(np.unique(days[np.isfinite(days)]))
    if found != 1:
        raise ValueError(f"the menu must have one date, not {found}")
    for name in ("X_unlabeled.parquet", "x_unlabeled_keys.parquet", "x_unlabeled_dates.parquet"):
        _copy(source / name, Path(out) / "eval" / name, None)
