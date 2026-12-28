from __future__ import annotations

import collections
import csv
import datetime as _dt
import importlib.util
import json
import math
import pathlib
import re
import sys
import time
from typing import Any


Q_MAX = 64
JSON_PROBE = 1_000_000
DOC_CHARS = 8000
DOCS_CHARS = 3_000_000


def epoch(v: Any) -> float | None:
    """A row's time → epoch seconds: a number (seconds, or milliseconds / microseconds by its size), an ISO text, a datetime or a date (naive = UTC); None when it is none of them."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, _dt.datetime):
        return (v if v.tzinfo else v.replace(tzinfo=_dt.timezone.utc)).timestamp()
    if isinstance(v, _dt.date):
        return _dt.datetime(v.year, v.month, v.day, tzinfo=_dt.timezone.utc).timestamp()
    try:
        f = float(v)
        f = f if math.isfinite(f) else None
    except (TypeError, ValueError):
        f = None
    if f is None and isinstance(v, str) and v.strip():
        try:
            d = _dt.datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
            return (d if d.tzinfo else d.replace(tzinfo=_dt.timezone.utc)).timestamp()
        except ValueError:
            return None
    if f is None or f <= 0:
        return None
    return f / 1e6 if f > 1e14 else f / 1e3 if f > 1e11 else f


def columns(p: pathlib.Path) -> list[str]:
    suf = p.suffix.lower()
    if suf == ".parquet":
        import pyarrow.parquet as pq
        return list(pq.ParquetFile(str(p)).schema_arrow.names)
    if suf in (".jsonl", ".ndjson"):
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    row = json.loads(line)
                    return list(row) if isinstance(row, dict) else []
        return []
    if suf == ".json":
        first = _json_first(p)
        return list(first) if isinstance(first, dict) else []
    with p.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        return next(csv.reader(fh), [])


_ROWS_KEY = re.compile(r'"rows"\s*:\s*\[')


def _json_first(p: pathlib.Path) -> Any:
    with p.open(encoding="utf-8", errors="replace") as fh:
        head = fh.read(JSON_PROBE)
    i = len(head) - len(head.lstrip())
    if i >= len(head):
        return None
    if head[i] == "{":
        m = _ROWS_KEY.search(head, i)
        if not m:
            raise ValueError("a .json table is an array of rows, or {\"rows\": [...]} — no rows found")
        i = m.end()
    elif head[i] == "[":
        i += 1
    else:
        raise ValueError("a .json table is an array of rows, or {\"rows\": [...]}")
    while i < len(head) and head[i] in " \t\r\n":
        i += 1
    if i < len(head) and head[i] == "]":
        return None
    try:
        first, _ = json.JSONDecoder().raw_decode(head, i)
    except ValueError:
        raise ValueError("a .json table's rows must be small objects (its first row is not readable in "
                         f"{JSON_PROBE // 1_000_000} MB) — use JSONL, CSV or Parquet") from None
    return first


def has_rows(p: pathlib.Path) -> bool:
    """At least one data row (a CSV's header alone, an empty JSONL or Parquet holds none)."""
    suf = p.suffix.lower()
    if suf == ".parquet":
        import pyarrow.parquet as pq
        return pq.ParquetFile(str(p)).metadata.num_rows > 0
    if suf in (".jsonl", ".ndjson"):
        with p.open(encoding="utf-8", errors="replace") as fh:
            return any(line.strip() for line in fh)
    if suf == ".json":
        return isinstance(_json_first(p), dict)
    with p.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        rd = csv.reader(fh)
        next(rd, None)
        return any(any(c.strip() for c in row) for row in rd)


def read_rows(p: pathlib.Path, cols: list[str] | None, limit: int) -> list[dict]:
    """At most `limit` rows of a CSV / JSONL / JSON / Parquet table — only `cols` (None: all) — the NEWEST ones for a Parquet or CSV (the end of the file)."""
    suf = p.suffix.lower()
    if suf == ".parquet":
        import pyarrow.parquet as pq
        f = pq.ParquetFile(str(p), pre_buffer=False)
        names = f.schema_arrow.names
        use = [c for c in (cols or names) if c in names]
        t = f.read(columns=use)
        if t.num_rows > limit:
            t = t.slice(t.num_rows - limit, limit)
        return t.to_pylist()
    if suf in (".jsonl", ".ndjson"):
        out: collections.deque = collections.deque(maxlen=max(1, int(limit)))
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append({k: r.get(k) for k in cols} if cols else r)
        return list(out)
    if suf == ".json":
        doc = json.loads(p.read_text(encoding="utf-8", errors="replace") or "[]")
        rows = doc if isinstance(doc, list) else doc.get("rows") if isinstance(doc, dict) else []
        rows = [r for r in rows if isinstance(r, dict)][-limit:]
        return [{k: r.get(k) for k in cols} for r in rows] if cols else rows
    import pyarrow.csv as pc
    opts = pc.ConvertOptions(include_columns=cols) if cols else None
    t = pc.read_csv(str(p), convert_options=opts)
    if t.num_rows > limit:
        t = t.slice(t.num_rows - limit, limit)
    return t.to_pylist()


def first_rows(p: pathlib.Path, cols: list[str], limit: int) -> list[dict]:
    suf = p.suffix.lower()
    limit = max(0, int(limit))
    if suf == ".parquet":
        import pyarrow.parquet as pq
        f = pq.ParquetFile(str(p), pre_buffer=False)
        use = [c for c in cols if c in f.schema_arrow.names]
        for batch in f.iter_batches(batch_size=max(1, limit), columns=use or None):
            return batch.to_pylist()[:limit]
        return []
    if suf in (".jsonl", ".ndjson"):
        out = []
        with p.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if len(out) >= limit:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append({k: r.get(k) for k in cols if k in r})
        return out
    if suf == ".json":
        return []
    import itertools
    with p.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        return [{k: r.get(k) for k in cols if k in r} for r in itertools.islice(csv.DictReader(fh), limit)]


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _quantiles(xs: list[float]) -> list[list[float]]:
    """[[price, weight], …]: every price (weight 1) up to Q_MAX of them, else Q_MAX quantiles of n / Q_MAX each."""
    xs = sorted(xs)
    n = len(xs)
    if n <= Q_MAX:
        return [[x, 1.0] for x in xs]
    w = n / Q_MAX
    return [[xs[min(n - 1, int((k + 0.5) * n / Q_MAX))], round(w, 6)] for k in range(Q_MAX)]


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def newest(job: dict) -> dict:
    times = [x for x in (epoch(r.get(job["field"])) for r in read_rows(pathlib.Path(job["path"]), [job["field"]],
                                                                        int(job.get("max_rows") or 500_000)))
             if x is not None]
    return {"newest": max(times) if times else None, "read": len(times)}


def _kit(path: str):
    spec = importlib.util.spec_from_file_location("hcb_exit_tables_kit", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def scan(job: dict) -> dict:
    """Price discovery's read: the rows (only the columns it needs), the policy's lookback as of `now`, then per item its keyword hits' prices — or, for embeddings, the distinct titles with their prices."""
    field, pfield, tfield = job["field"], job["price_field"], job.get("time_field") or ""
    rows = read_rows(pathlib.Path(job["path"]), job.get("cols") or None, int(job.get("max_rows") or 500_000))
    lookback, now = _num(job.get("lookback_days")), float(job.get("now") or time.time())
    if lookback and tfield:
        rows = [r for r in rows if (t := epoch(r.get(tfield))) is not None and now - lookback * 86400 <= t <= now]
    obs_of = (lambda hs: max((epoch(h.get(tfield)) or 0 for h in hs), default=None) or None) if tfield else \
        (lambda hs: None)
    if job.get("method") == "embeddings":
        groups: dict[str, list] = {}
        doc_chars, budget = int(job.get("doc_chars") or DOC_CHARS), int(job.get("docs_chars") or DOCS_CHARS)
        used, left_out = 0, set()
        for r in rows:
            s = str(r.get(field) or "").strip()[:doc_chars]
            if not s:
                continue
            if s in groups:
                groups[s].append(r)
                continue
            n = len(json.dumps(s, ensure_ascii=False)) - 2
            if len(groups) >= int(job.get("docs_max") or 2000) or used + n > budget:
                left_out.add(hash(s))
                continue
            groups[s], used = [r], used + n
        docs = []
        for s, hs in groups.items():
            ps = [x for x in (_num(h.get(pfield)) for h in hs) if x is not None and x > 0]
            docs.append({"text": s, "n": len(ps), "q": _quantiles(ps), "obs": obs_of(hs)})
        return {"rows": len(rows), "docs": docs, **({"docs_cut": len(left_out)} if left_out else {})}
    K = _kit(job["kit"])
    terms, extra, excluded = str(job.get("keywords") or "{title}"), job.get("extra") or [], job.get("excluded") or []
    out = []
    for it in job.get("items") or []:
        kws = (it["title"] if "{title}" in terms else "") + " " + " ".join(extra)
        hits = [h["row"] for h in K.keyword_scan(rows, kws, [field], min_score=float(job.get("min_score") or 1.0),
                                                 excluded=excluded)]
        ps = [x for x in (_num(h.get(pfield)) for h in hits) if x is not None and x > 0]
        out.append({"hits": len(ps), "estimate": _median(ps), "obs": obs_of(hits)})
    return {"rows": len(rows), "items": out}


def run(job: dict) -> dict:
    """One job, as the child runs it (the app runs a small table's itself)."""
    try:
        if job.get("job") == "newest":
            return newest(job)
        if job.get("job") == "scan":
            return scan(job)
        return {"error": f"ValueError: unknown job {job.get('job')!r}"}
    except Exception as e:
        words = re.sub(r"\s+", " ", str(e))[:300]
        return {"error": f"{type(e).__name__}: {words}"}


def main() -> int:
    try:
        job = json.loads(sys.stdin.read() or "{}")
    except ValueError as e:
        job = {"job": "", "error": str(e)}
    out = json.dumps(run(job) if isinstance(job, dict) else {"error": "ValueError: not a job"}, default=str,
                     ensure_ascii=False)
    sys.stdout.buffer.write(out.encode("utf-8") + b"\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
