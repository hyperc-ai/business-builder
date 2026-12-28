"""Split the reviewed rows in a memory-broker child."""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections import Counter
from contextlib import ExitStack
from decimal import Decimal, InvalidOperation
from pathlib import Path

BATCH = 8192


def _number(value):
    try:
        n = Decimal(str(value))
        if n.is_finite():
            return n
    except InvalidOperation:
        pass
    return None


def _id(value, t, numeric=False):
    """Match History's ids, preserving text and large integers."""
    when = float(t)
    if not math.isfinite(when) or when > 0 or value is None or value == "":
        raise ValueError("Invalid historical menu or T")
    if isinstance(value, int) and value and when < 0:
        return str(value)
    n = _number(value)
    if when == 0 and n == 0:
        return None
    if when >= 0 or n == 0:
        raise ValueError("Cannot distinguish the current menu from history")
    if numeric or isinstance(value, float):
        if n is None or abs(n.adjusted()) > 308:
            raise ValueError("Invalid numeric menu")
        return str(int(n)) if n == int(n) else str(float(n))
    return str(value)


def _csv(src, keep, trash, expected, selected):
    with src.open(encoding="utf-8-sig", newline="") as f:
        def rows():
            reader = csv.reader(f, strict=True)
            for row in reader:
                if row:
                    yield row

        reader = rows()
        header = next(reader)
        if len(set(header)) != len(header):
            raise ValueError("Duplicate CSV columns")
        mi, ti = header.index("menu"), header.index("T")
        raw, numbers = Counter(), Counter()
        numeric = True
        kept = 0
        for row in reader:
            if len(row) != len(header):
                raise ValueError("Invalid CSV row")
            mid = _id(row[mi], row[ti])
            if mid is None:
                kept += 1
                continue
            raw[mid] += 1
            if numeric:
                numeric = _number(mid) is not None
                if numeric:
                    numbers[_id(mid, row[ti], True)] += 1
        numeric = numeric and numbers == expected
        if not numeric and raw != expected:
            raise ValueError("CSV menu ids changed")
        if not kept and len(expected) == len(selected):
            return False
        f.seek(0)
        reader = rows()
        next(reader)
        with ExitStack() as stack:
            def writer(path):
                w = csv.writer(stack.enter_context(path.open("x", newline="", encoding="utf-8")))
                w.writerow(header)
                return w
            stay = writer(keep)
            gone = writer(trash) if trash else None
            for row in reader:
                dest = gone if _id(row[mi], row[ti], numeric) in selected else stay
                if dest:
                    dest.writerow(row)
        return True


def _parquet(src, keep, trash, expected, selected):
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    with pq.ParquetFile(src, pre_buffer=False) as table:
        schema = table.schema_arrow
        if len(set(schema.names)) != len(schema.names) or not {"menu", "T"} <= set(schema.names):
            raise ValueError("Missing or duplicate columns")

        def ids(batch):
            return (_id(m, t) for m, t in zip(batch.column("menu").to_pylist(), batch.column("T").to_pylist()))

        counts = Counter()
        for batch in table.iter_batches(batch_size=BATCH, columns=["menu", "T"], use_threads=False):
            counts.update(ids(batch))
        current = counts.pop(None, 0)
        if counts != expected:
            raise ValueError("Parquet menu ids changed")
        if not current and len(expected) == len(selected):
            return False
        with ExitStack() as stack:
            def writer(path):
                stream = stack.enter_context(path.open("xb"))
                return stack.enter_context(pq.ParquetWriter(stream, schema, compression="zstd"))
            stay = writer(keep)
            gone = writer(trash) if trash else None
            for batch in table.iter_batches(batch_size=BATCH, use_threads=False):
                mask = pa.array([m in selected for m in ids(batch)])
                for dest, take in ((stay, pc.invert(mask)), (gone, mask)):
                    if dest and pc.any(take).as_py():
                        dest.write_batch(batch.filter(take))
        if pq.read_metadata(keep).num_rows != table.metadata.num_rows - sum(expected[m] for m in selected):
            raise ValueError("The replacement row count changed")
        return True


def split(source, keep, trash, expected, selected):
    src = Path(source)
    fn = _parquet if src.suffix == ".parquet" else _csv
    if not selected or not set(selected) <= expected.keys() or src.is_symlink() or src.parent.is_symlink():
        raise ValueError("The selection changed")
    return fn(src, Path(keep), Path(trash) if trash else None, expected, set(selected))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps({"keep": split(**json.load(sys.stdin))}))
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}))
        sys.exit(1)
