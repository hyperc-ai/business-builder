"""One table's metadata for the maintenance research (maintenance.tool_table_info), in its own process: pyarrow and a big file's bytes never enter the app's memory."""
from __future__ import annotations

import gzip
import json
import os
import sys
import time

READ_S = 40.0
BLOCK = 1 << 20


def _lines(path: str) -> tuple[int, bool]:
    opener = gzip.open if path.endswith(".gz") else open
    n, t0 = 0, time.monotonic()
    with opener(path, "rb") as fh:
        while True:
            b = fh.read(BLOCK)
            if not b:
                return n, False
            n += b.count(b"\n")
            if time.monotonic() - t0 > READ_S:
                return n, True


def info(path: str) -> dict:
    out: dict = {"bytes": os.path.getsize(path)}
    low = path.lower()
    if low.endswith(".parquet"):
        import pyarrow.parquet as pq
        md = pq.ParquetFile(path).metadata
        codecs, largest = set(), 0
        for i in range(md.num_row_groups):
            rg = md.row_group(i)
            largest = max(largest, rg.num_rows)
            if i < 50:
                codecs |= {rg.column(j).compression for j in range(md.num_columns)}
        out.update(format="parquet", rows=md.num_rows, row_groups=md.num_row_groups, columns=md.num_columns,
                   codecs=sorted(codecs), largest_row_group_rows=largest, created_by=(md.created_by or "")[:80])
    elif low.endswith((".csv", ".tsv", ".jsonl", ".csv.gz", ".tsv.gz", ".jsonl.gz")):
        n, partial = _lines(path)
        header = 0 if ".jsonl" in low else 1
        out.update(format=low.rsplit(".", 2 if low.endswith(".gz") else 1)[-2 if low.endswith(".gz") else -1],
                   rows=max(0, n - header), compressed=low.endswith(".gz"), partial=partial)
    else:
        out.update(format=low.rsplit(".", 1)[-1])
    return out


def main() -> int:
    try:
        job = json.loads(sys.stdin.read() or "{}")
        print(json.dumps(info(str(job["path"]))))
        return 0
    except Exception as e:
        print(json.dumps({"error": f"{type(e).__name__}: {str(e)[:200]}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
