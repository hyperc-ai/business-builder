"""Data collection as its own workstream: versions of the collected tables, growth samples, the collection cadence and the member's requests for more data or features."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import data_quota, db, events, p34, safety
from . import workflow_schema
from . import profile

router = APIRouter()

SAMPLE_EVERY = 3600
NOTE_WINDOW = 3600
DOUBLE_SUBMIT = 60
GROWTH_POINTS = 200
VERSIONS_SHOWN = 50
NOTE_MAX = 2000
REQUEST_MAX = 4000
VERSIONS_LISTED_MAX = 50
COLUMNS_KEPT = 1000
JSON_SCHEMA_MAX = 4 << 20
HEAD_BYTES = 1 << 20
ROLE = "data_request"
ROBOT_NOTE = "\n\nRobot: "
BY_LABELS = {"app": "the app", "robot": "the robot", "member": "you", "variant": "the variant's copy"}
STOPPED = {"paused": "business paused", "archived": "business archived", "budget": "spend limit reached",
           "resources": "machine out of resources"}
NOT_STARTED = "business not started"
COLLECTOR_PAUSED = "collector paused"
COLLECTS_AGAIN = {"collector": "the collector is resumed", "paused": "the business is resumed",
                  "archived": "the business is unarchived", "budget": "the spend limit allows it again",
                  "resources": "the machine has resources again",
                  "not_started": "the member starts the business (DATA on)",
                  "data_full": data_quota.WORDS["collects_again"]}
COLLECT_WAITS = "Nothing runs now — {why}: it runs within a minute {when}."
EMPTY = {"label": "No data yet", "text": "Version 1 is recorded when the first tables appear."}
GROWTH_EMPTY = "The growth line starts once the tables have been measured over an hour."
NO_TABLES = "No P34 tables yet"
NO_FEATURES = "No numeric features yet — P34 fits on the contract columns alone"
NOTE_REQUIRED = "note is required: what changed in the data and why"
TEXT_REQUIRED = "text is required: what data or features you want"
BUSY = "A robot is already working on a data request — wait for it to finish (Robots tab)."

ERROR_EVERY = 3600

RAW_DIR = ("data", "raw")
RAW_MAX_ENTRIES = 200_000
RAW_MAX_S = 2.0
TILE_DAYS = 7
TILE_POINTS = 42
GROWTH_DAYS = (7, 30, 90)
GROWTH_DAYS_DEFAULT = 30
STALL_S = 86400
STALL_MAX_S = 3 * 86400
QUIET_MIN_S = 3600
REBUILD_MENUS = 2
REBUILD_FRAC = 0.2
SLIDE_FRAC = 0.05
JUMP_FACTOR = 10
JUMP_LOOKBACK = 2 * 86400
JUMP_MIN_STEPS = 24
BULK_SHARE = 0.75
BULK_FRAC = 0.2
BULK_STEP_S = 3 * SAMPLE_EVERY
BULK_RUN_S = 6 * 3600
BULK_SHORT = 0.25
BULK_TRIM = 0.1
OVERDUE_SLACK_S = 1800
RESTART_GRACE_S = 900
_STARTED = time.time()
RATE_SOON = "a rate after a day of samples"
ROWS_LINE = re.compile(r"^\s*HCB_ROWS\s*=\s*(\d{1,15})\s*$", re.M)
ROWS_HOW = ("A collector says how many rows each run added by printing HCB_ROWS=<rows> as the last line of its "
            "output.")
NO_RAW = "data/raw/ is empty — the app measures what the collectors archive there"
NO_RAW_DIR = "no data/raw/ folder — the app measures what the collectors archive there"
SAMPLE_SLACK_S = 300
SAMPLE_LATE_S = 3 * SAMPLE_EVERY

_schemas: dict[str, tuple[tuple, dict]] = {}
_schemas_lock = threading.Lock()
_errors: dict[str | None, tuple[str, float]] = {}
_request_lock = threading.Lock()


class NoData(Exception):
    pass


class Refused(HTTPException):

    def __init__(self, text: str):
        super().__init__(status_code=409, detail=text)
        self.text = text



def _short(n: Any) -> str:
    if n is None:
        return "—"
    n = int(n)
    if abs(n) < 1000:
        return str(n)
    for div, suffix in ((1e3, "k"), (1e6, "M"), (1e9, "B")):
        v = n / div
        text = f"{v:.1f}" if abs(v) < 9.95 else f"{v:.0f}"
        if abs(float(text)) < 1000 or suffix == "B":
            return text.removesuffix(".0") + suffix
    return str(n)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _minutes(m: float) -> str:
    m = float(m)
    if m < 60:
        return f"{m:g} min"
    if m < 1440:
        return f"{round(m / 60, 1):g} h"
    d = round(m / 1440, 1)
    return "1 day" if d == 1 else f"{d:g} days"


def _ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return ""
    s = max(0.0, (now or time.time()) - float(ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{int(round(s / 3600))} h ago"
    return f"{int(s // 86400)} days ago"


def _day(ts: float | None) -> str:
    if not ts:
        return ""
    d = dt.datetime.fromtimestamp(float(ts))
    return f"{d.day} {d.strftime('%b')}"


def _size(n: Any) -> str:
    if n is None:
        return "—"
    n = float(n)
    for div, unit in ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB")):
        if abs(n) >= div:
            v = n / div
            return (f"{v:.1f}" if abs(v) < 9.95 else f"{v:.0f}").removesuffix(".0") + f" {unit}"
    return f"{int(n)} B"


def _amount(v: float) -> str:
    v = abs(float(v))
    if v >= 10:
        return _short(round(v))
    return f"{v:.1f}".removesuffix(".0") if v >= 0.95 else f"{v:.2g}"


def _per_day(amount: str, unit: str) -> str:
    if amount == "1" and unit.endswith("s"):
        unit = unit[:-1]
    return f"{amount}{(' ' + unit) if unit else ''}/day"


def _files(n: Any) -> str:
    n = int(n or 0)
    return f"{n:,} file" if n == 1 else f"{n:,} files"


def _span(s: float) -> str:
    s = max(0.0, float(s))
    if s < 36 * 3600:
        return f"{max(1, round(s / 3600))} h"
    return f"{round(s / 86400)} days"



def _record_columns(row: Any) -> list[tuple[str, bool]]:
    """(name, numeric) of one JSON record — a json/jsonl table's columns without reading its other rows."""
    if not isinstance(row, dict):
        raise ValueError("the first record is not a JSON object")
    return [(str(k), isinstance(v, (int, float)) and not isinstance(v, bool)) for k, v in row.items()]


def _jsonl_columns(path: pathlib.Path) -> list[tuple[str, bool]]:
    with path.open("rb") as fh:
        for _ in range(1000):
            line = fh.readline(HEAD_BYTES)
            if not line:
                break
            if line.strip():
                return _record_columns(json.loads(line))
    raise ValueError(f"{path.name} has no records yet")


def _json_columns(path: pathlib.Path, size: int) -> list[tuple[str, bool]]:
    """A .json table's columns."""
    if size <= JSON_SCHEMA_MAX:
        return p34.table_columns(path)
    with path.open("rb") as fh:
        head = fh.read(HEAD_BYTES).decode("utf-8", errors="replace").lstrip()
    if head.startswith("["):
        first, _ = json.JSONDecoder().raw_decode(head[1:].lstrip())
        return _record_columns(first)
    raise ValueError(f"{path.name} is {size >> 20} MB and not a list of records — its columns cannot be read "
                     "without loading it; write it as parquet or csv")


def _schema(path: pathlib.Path) -> dict:
    fmt = path.suffix.lstrip(".")
    size = path.stat().st_size
    rows = None
    if fmt == "jsonl":
        cols = _jsonl_columns(path)
    elif fmt == "json":
        cols = _json_columns(path, size)
    else:
        cols = p34.table_columns(path)
    if fmt == "parquet":
        import pyarrow.parquet as pq
        rows = int(pq.ParquetFile(path).metadata.num_rows)
    return {"format": fmt, "columns": [n for n, _ in cols], "numeric": [n for n, num in cols if num],
            "bytes": size, "rows": rows}


def _measured_rows(name: str, measured: dict, present: set[str]) -> int | None:
    h, c, s = (measured.get("history") or {}), (measured.get("current") or {}), (measured.get("sales") or {})
    if name == "menus":
        if not h and not c:
            return None
        task = (c.get("rows") or 0) if "current_menu" not in present else 0
        return int((h.get("rows") or 0) + task)
    if name == "current_menu":
        return c.get("rows")
    if name == "sales":
        return s.get("rows")
    return None


def tables(folder: str | pathlib.Path, measured: dict | None = None, why: list | None = None) -> dict | None:
    measured = measured or {}
    paths = {n: p34.table_path(folder, n) for n in p34.TABLES}
    sig = tuple(p34.file_sig(paths[n]) for n in p34.TABLES)
    key = str(pathlib.Path(folder))
    with _schemas_lock:
        hit = _schemas.get(key)
    if hit and hit[0] == sig:
        found = hit[1]
    else:
        found = {}
        for n, p in paths.items():
            if not p:
                continue
            try:
                found[n] = _schema(p)
            except Exception as e:
                if why is not None:
                    why.append(f"the table data/{p.name} cannot be read ({type(e).__name__}: {str(e)[:200]})")
                return None
        with _schemas_lock:
            if len(_schemas) > 500:
                _schemas.clear()
            _schemas[key] = (sig, found)
    present = set(found)
    return {n: {**t, "rows": t["rows"] if t["rows"] is not None else _measured_rows(n, measured, present)}
            for n, t in found.items()}


def fingerprint(info: dict) -> str:
    """What makes two versions the same data: per table its format and its sorted column names."""
    canon = {n: [t["format"], sorted(t["columns"])] for n, t in sorted(info.items())}
    return hashlib.sha1(json.dumps(canon, sort_keys=True).encode()).hexdigest()[:16]


def _features(info: dict) -> list[str]:
    t = info.get("menus") or {}
    return [c for c in t.get("numeric", []) if c not in p34.NOT_FEATURES]


def _stored(info: dict) -> dict:
    return {n: {"rows": t["rows"], "columns": t["columns"][:COLUMNS_KEPT], "bytes": t["bytes"], "format": t["format"]}
            for n, t in info.items()}


def _rows_total(info: dict) -> int | None:
    rows = [t["rows"] for t in info.values() if t.get("rows") is not None]
    return int(sum(rows)) if rows else None


def _changes(old: dict, new: dict) -> str:
    parts = []
    for n in p34.TABLES:
        o, w = old.get(n), new.get(n)
        if o and not w:
            parts.append(f"{n} table removed")
        elif w and not o:
            parts.append(f"new table: {n} ({_plural(len(w['columns']), 'column')})")
        elif o and w:
            add = sorted(set(w["columns"]) - set(o["columns"]))
            rem = sorted(set(o["columns"]) - set(w["columns"]))
            if add or rem:
                shown = [f"+{c}" for c in add[:12]] + [f"−{c}" for c in rem[:12]]
                more = len(add) + len(rem) - len(shown)
                where = "" if n == "menus" else f" in {n}"
                parts.append(f"columns changed{where}: " + ", ".join(shown) + (f" and {more} more" if more > 0 else ""))
            if o.get("format") != w.get("format"):
                parts.append(f"{n} is now {w.get('format')} (was {o.get('format')})")
    return "; ".join(parts) or "tables changed"


def _diff_label(old: dict | None, new: dict) -> str:
    if old is None:
        return "first version"
    plus = minus = 0
    parts = []
    for n in p34.TABLES:
        o, w = old.get(n), new.get(n)
        if o and w:
            plus += len(set(w.get("columns") or []) - set(o.get("columns") or []))
            minus += len(set(o.get("columns") or []) - set(w.get("columns") or []))
            if o.get("format") != w.get("format"):
                parts.append(f"{n} now {w.get('format')}")
        elif w:
            parts.append(f"+{n} table")
        elif o:
            parts.append(f"−{n} table")
    cols = (f"+{plus} −{minus} columns" if plus and minus else f"+{_plural(plus, 'column')}" if plus
            else f"−{_plural(minus, 'column')}" if minus else "")
    return ", ".join(p for p in (cols, *parts) if p) or "same columns"



def _load(row: dict | None) -> dict | None:
    if not row:
        return None
    return {**row, "tables": db.jload(row.get("tables"), {}) or {}, "features": db.jload(row.get("features"), []) or [],
            "parent": db.jload(row.get("parent"), {}) or {}}


def latest_version(bid: str) -> dict | None:
    """The business's newest data version (tables, features and parent parsed), or None before the first."""
    return _load(db.q1("SELECT * FROM data_versions WHERE business_id=? ORDER BY version DESC LIMIT 1", (bid,)))


def _version(bid: str, n: int) -> dict | None:
    return _load(db.q1("SELECT * FROM data_versions WHERE business_id=? AND version=?", (bid, n)))


def _insert(bid: str, info: dict, *, by: str, reason: str, note: str = "", parent: dict | None = None,
            now: float | None = None) -> dict:
    """Insert the next version."""
    n = int((db.q1("SELECT MAX(version) v FROM data_versions WHERE business_id=?", (bid,)) or {}).get("v") or 0) + 1
    feats = _features(info)
    db.insert("data_versions", {
        "business_id": bid, "version": n, "created_at": now or time.time(), "created_by": by, "reason": reason[:1000],
        "fingerprint": fingerprint(info), "tables": db.jdump(_stored(info)), "fields": len(feats),
        "features": db.jdump(feats[:200]), "rows_total": _rows_total(info), "parent": db.jdump(parent or {}),
        "note": note[:NOTE_MAX]})
    return _version(bid, n)


def _announce(bid: str, text: str, run_id: str | None = None) -> None:
    events.system(bid, text, run_id=run_id)
    events.state(bid, "datastream")
    events.state(bid, "data")


def _pending_parent(bid: str) -> dict | None:
    """The source a variant copied before it had any table (on_variant leaves it in meta.data_parent)."""
    p = ((db.business(bid) or {}).get("meta") or {}).get("data_parent")
    return p if isinstance(p, dict) and p.get("business_id") else None


def _record_if_changed(bid: str, info: dict, *, now: float | None = None) -> dict | None:
    """A new version by the app when the tables' fingerprint differs from the latest one (and the first one)."""
    fp = fingerprint(info)
    newest = db.q1("SELECT fingerprint FROM data_versions WHERE business_id=? ORDER BY version DESC LIMIT 1", (bid,))
    if newest and newest["fingerprint"] == fp:
        return None
    with db._write_lock:
        last = latest_version(bid)
        if last and last["fingerprint"] == fp:
            return None
        parent = None if last else _pending_parent(bid)
        v = _insert(bid, info, by="app", reason=_changes(last["tables"], _stored(info)) if last else "first version",
                    parent=parent, now=now)
        if parent:
            db.merge_meta(bid, data_parent=None)
    _announce(bid, f"Data v{v['version']} recorded — {v['reason']}")
    return v


def _archive(folder: str | pathlib.Path) -> dict | None:
    root = pathlib.Path(folder).joinpath(*RAW_DIR)
    try:
        if not root.is_dir():
            return None
    except OSError:
        return None
    files = size = seen = 0
    newest = 0.0
    partial = False
    until = time.monotonic() + RAW_MAX_S
    stack = [str(root)]
    while stack and not partial:
        subdirs: list[tuple[float, str]] = []
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    seen += 1
                    if seen > RAW_MAX_ENTRIES or (seen % 256 == 0 and time.monotonic() > until):
                        partial = True
                        break
                    try:
                        if e.is_dir(follow_symlinks=False):
                            subdirs.append((e.stat(follow_symlinks=False).st_mtime, e.path))
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    files += 1
                    size += st.st_size
                    newest = max(newest, st.st_mtime)
        except OSError:
            continue
        stack.extend(p for _m, p in sorted(subdirs))
    return {"files": files, "bytes": size, "newest": newest or None, "partial": partial}


COLLECTED = ("history_rows", "labeled_rows", "sales_rows")
STEP_TABLES = (("labeled_rows", "labeled", "known outcomes"), ("sales_rows", "sales", "sales tape"),
               ("current_rows", "current", "current menu"))


def _latest_sample(bid: str) -> dict | None:
    """The newest growth sample, with `prev_ts` — when the one before it was taken (`_stall`: a sample after a gap follows downtime)."""
    return db.q1("SELECT *, (SELECT ts FROM data_samples WHERE business_id=? ORDER BY ts DESC, id DESC LIMIT 1 "
                 "OFFSET 1) prev_ts FROM data_samples WHERE business_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                 (bid, bid))


def _from_to(a: Any, b: Any) -> str:
    x, y = _short(a), _short(b)
    return f"{x} → {y}" if x != y else f"{int(a):,} → {int(b):,}"


def _fell(r0: Any, r1: Any, menus: Any = None) -> bool:
    r0, r1 = int(r0), int(r1)
    return r1 < r0 and r0 - r1 > r0 * max(SLIDE_FRAC, REBUILD_MENUS / int(menus) if menus else 0)


def _rebuild(a: dict, b: dict) -> str | None:
    m0, m1 = a.get("menus"), b.get("menus")
    r0, r1 = a.get("history_rows"), b.get("history_rows")
    if not m0 or m1 is None:
        if not r0 or r1 is None:
            return None
        r0, r1 = int(r0), int(r1)
        return f"window rebuilt: {_from_to(r0, r1)} rows" if _fell(r0, r1) or r1 - r0 > REBUILD_FRAC * r0 else None
    m0, m1 = int(m0), int(m1)
    if abs(m1 - m0) > max(REBUILD_MENUS, REBUILD_FRAC * m0):
        return f"window rebuilt: {m0} → {m1} menus"
    if r0 and r1 is not None and m1 and (abs(float(r1) / m1 - float(r0) / m0) > REBUILD_FRAC * float(r0) / m0
                                         or _fell(r0, r1, m0)):
        return (f"window rebuilt: {m0} → {m1} menus" if m0 != m1
                else f"window rebuilt: {_from_to(r0, r1)} rows")
    return None


def _uncounted(a: dict, b: dict) -> bool:
    m0, m1 = a.get("menus"), b.get("menus")
    r0, r1 = a.get("history_rows"), b.get("history_rows")
    return (not m0 or m1 is None) and r0 is not None and r1 is not None and r0 != r1 and not _rebuild(a, b)


def _jumped(v0: Any, v1: Any, recent: list[int], quiet=None) -> bool:
    v0, v1 = int(v0), int(v1)
    if v0 <= 0 or len(recent) < JUMP_MIN_STEPS or v1 - v0 <= REBUILD_FRAC * v0:
        return False
    top = max([0, *recent])
    return v1 - v0 > JUMP_FACTOR * top if top > 0 else bool(quiet and quiet())


def _nothing_collected(bid: str, t0: float, t1: float) -> bool:
    t0 -= SAMPLE_SLACK_S
    r = db.q1("SELECT COUNT(CASE WHEN ts<=? THEN 1 END) seen, COUNT(CASE WHEN ts>? AND (rows IS NULL OR rows>0) "
              "THEN 1 END) added FROM collector_samples WHERE business_id=? AND ts<=?", (t0, t0, bid, t1)) or {}
    return bool(r.get("seen")) and not r.get("added")


def _cut(a: dict, b: dict, key: str, name: str, *, window: bool, recent: list[int], pace: list[int] | None = None,
         quiet=None) -> str | None:
    v0, v1 = a.get(key), b.get(key)
    if not v0 or v1 is None or int(v0) == int(v1):
        return None
    said = f"{name} rebuilt: {_from_to(v0, v1)} rows"
    if key in COLLECTED and _fell(v0, v1, b.get("menus") if key == "labeled_rows" else None):
        return said
    if window:
        rise, pace = int(v1) - int(v0), recent if pace is None else pace
        if min([0, *pace]) <= rise <= max([0, *pace]):
            return None
        return said.replace(" rebuilt:", " rebuilt with the window:") if rise > SLIDE_FRAC * int(v0) else ""
    return said if key != "current_rows" and _jumped(v0, v1, recent, quiet) else None


def _moved(last: dict, row: dict) -> bool:
    """Did the COLLECTION move between two samples?"""
    if row.get("raw_files") is not None and not row.get("raw_partial") and not last.get("raw_partial") and \
            (int(last.get("raw_files") or 0), int(last.get("raw_bytes") or 0)) != \
            (int(row["raw_files"]), int(row.get("raw_bytes") or 0)):
        return True
    if _rebuild(last, row):
        return False
    return any(int(row.get(k) or 0) > int(last.get(k) or 0) for k in COLLECTED)


def _grew_at(last: dict | None, row: dict, measured: dict, now: float) -> float | None:
    """When the collected data last moved (`_moved`), carried from sample to sample: now when it moved since the previous sample, else that sample's own value."""
    if last and last.get("grew_at") is not None:
        return now if _moved(last, row) else float(last["grew_at"])
    seen = [row.get("raw_newest")] + [f.get("modified") for name, f in (measured.get("files") or {}).items()
                                      if isinstance(f, dict) and name != "current_menu"]
    vals = [min(float(v), now) for v in seen if v]
    return max(vals) if vals else None


def _sample(bid: str, measured: dict, now: float, folder: str | None = None) -> bool:
    """One growth sample an hour at most, from the measurement the orchestrator already made and the raw archive (`_archive`, walked only when a sample is due — never under the write lock)."""
    last = _latest_sample(bid)
    if last and now - float(last["ts"]) < SAMPLE_EVERY:
        return False
    raw = _archive(folder) if folder else None
    if not measured.get("files") and not (raw and raw["files"]):
        return False
    h, c, s = (measured.get("history") or {}), (measured.get("current") or {}), (measured.get("sales") or {})
    row = {"history_rows": h.get("rows"), "labeled_rows": h.get("labeled_rows"), "current_rows": c.get("rows"),
           "sales_rows": s.get("rows"), "keys": h.get("keys"), "fields": (measured.get("features") or {}).get("count"),
           "menus": h.get("menus"), "raw_bytes": raw["bytes"] if raw else None,
           "raw_files": raw["files"] if raw else None, "raw_newest": raw["newest"] if raw else None,
           "raw_partial": int(raw["partial"]) if raw else None,
           **profile.sample_row(bid),
           **_unsettled_row(measured)}
    row["grew_at"] = _grew_at(last, row, measured, now)
    with db._write_lock:
        again = (db.q1("SELECT MAX(ts) ts FROM data_samples WHERE business_id=?", (bid,)) or {}).get("ts")
        if again and now - float(again) < SAMPLE_EVERY:
            return False
        db.insert("data_samples", {"business_id": bid, "ts": now, **row})
    return True


def on_measured(b: dict, measured: dict) -> None:
    bid = (b or {}).get("id")
    try:
        now = time.time()
        sampled = _sample(bid, measured or {}, now, (b or {}).get("folder"))
        info = tables(b["folder"], measured or {})
        v = _record_if_changed(bid, info, now=now) if info else None
        if sampled and not v:
            events.state(bid, "datastream")
    except Exception as e:
        _error(bid, f"recording the data version failed: {type(e).__name__}: {e}"[:600])


def _error(bid: str | None, text: str) -> None:
    """An error event — the same one at most once an hour per business: on_measured may run every 2 minutes, and a lasting failure must not bury the console."""
    now = time.time()
    with _schemas_lock:
        seen = _errors.get(bid)
        if seen and seen[0] == text and now - seen[1] < ERROR_EVERY:
            return
        if len(_errors) > 500:
            _errors.clear()
        _errors[bid] = (text, now)
    try:
        events.emit("error", text, business_id=bid)
    except Exception:
        pass


def _measured(bid: str) -> dict:
    row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}
    m = db.jload(row.get("measured"), {})
    return m if isinstance(m, dict) else {}


def mark_version(b: dict, *, by: str, note: str, run_id: str | None = None) -> dict:
    bid, note = b["id"], (note or "").strip()[:NOTE_MAX]
    why: list[str] = []
    info = tables(b["folder"], _measured(bid), why)
    if info is None:
        raise NoData((why[0] if why else "a table in data/ cannot be read") +
                     " — if a collector is writing it right now, try again in a minute")
    if not info:
        raise NoData("there are no P34 tables in data/ yet — a version records data/menus.* and the other tables "
                     "once they exist")
    fp, now = fingerprint(info), time.time()
    with db._write_lock:
        last = latest_version(bid)
        same = bool(last) and last["fingerprint"] == fp
        age = now - float(last["created_at"]) if last else None
        old = (last or {}).get("note") or ""
        kept = last is not None and last["created_by"] == "member" and bool(old)
        robots = old.split(ROBOT_NOTE, 1)[1] if kept and ROBOT_NOTE in old else old
        if same and by == "robot" and robots == note:
            return {"stored": "unchanged", "version": last["version"], "data_version": view(b, last)}
        if same and by == "robot" and age < NOTE_WINDOW:
            new = (old.split(ROBOT_NOTE)[0] + ROBOT_NOTE + note)[:NOTE_MAX] if kept else note
            db.x("UPDATE data_versions SET note=? WHERE business_id=? AND version=?", (new, bid, last["version"]))
            v, stored = _version(bid, last["version"]), "updated"
        elif same and last["created_by"] == by and (last.get("note") or "") == note and age < DOUBLE_SUBMIT:
            return {"stored": "unchanged", "version": last["version"], "data_version": view(b, last)}
        else:
            reason = ("first version" if not last else f"marked by {'the member' if by == 'member' else 'the ' + by}"
                      if same else _changes(last["tables"], _stored(info)))
            parent = None if last else _pending_parent(bid)
            v, stored = _insert(bid, info, by=by, reason=reason, note=note, parent=parent, now=now), "created"
            if parent:
                db.merge_meta(bid, data_parent=None)
    who = BY_LABELS.get(by, by)
    _announce(bid, (f"Data v{v['version']}: note by {who} — {note[:200]}" if stored == "updated" else
                    f"Data v{v['version']} marked by {who} — {v['reason']}" + (f": {note[:200]}" if note else "")),
              run_id)
    return {"stored": stored, "version": v["version"], "data_version": view(b, v)}


def on_variant(src_bid: str, dst_bid: str) -> None:
    """A variant continues its source's data (contract.create_variant, after the files were copied): its first version names the parent {business_id, version}."""
    try:
        src, dst = db.business(src_bid), db.business(dst_bid)
        if not src or not dst:
            return
        sv = latest_version(src_bid)
        if not sv:
            info = tables(src["folder"], _measured(src_bid))
            sv = _record_if_changed(src_bid, info) if info else None
        parent = {"business_id": src_bid, "version": sv["version"] if sv else None}
        info = tables(dst["folder"], _measured(dst_bid) or _measured(src_bid))
        v = None
        with db._write_lock:
            first = db.q1("SELECT id, parent FROM data_versions WHERE business_id=? ORDER BY version LIMIT 1",
                          (dst_bid,))
            if first:
                if not db.jload(first["parent"], {}):
                    db.x("UPDATE data_versions SET parent=? WHERE id=? AND business_id=?",
                         (db.jdump(parent), first["id"], dst_bid))
            elif info:
                v = _insert(dst_bid, info, by="variant", parent=parent,
                            reason=f"copied from “{src['name']}”" + (f" v{sv['version']}" if sv else ""))
            else:
                db.merge_meta(dst_bid, data_parent=parent)
        if v:
            _announce(dst_bid, f"Data v{v['version']} recorded — {v['reason']}")
        else:
            events.state(dst_bid, "datastream")
    except Exception as e:
        _error(dst_bid, f"recording the variant's data version failed: {type(e).__name__}: {e}"[:600])



def _parent_label(parent: dict, names: dict[str, str]) -> str:
    if not parent or not parent.get("business_id"):
        return ""
    name = names.get(parent["business_id"])
    v = f" v{parent['version']}" if parent.get("version") else ""
    return f"continues “{name}”{v}" if name else f"continues a deleted business{v}"


def version_view(v: dict, prev: dict | None, *, current: bool, names: dict[str, str]) -> dict:
    return {"version": v["version"], "label": f"v{v['version']}", "created_at": v["created_at"],
            "created_by": v["created_by"], "by_label": BY_LABELS.get(v["created_by"], v["created_by"]),
            "reason": v.get("reason") or "", "note": v.get("note") or "", "rows_total": v.get("rows_total"),
            "fields": v.get("fields"), "diff_label": _diff_label(prev["tables"] if prev else None, v["tables"]),
            "current": current, "parent_label": _parent_label(v.get("parent") or {}, names)}


def view(b: dict, v: dict) -> dict:
    """version_view for one version on its own (it looks up the version before it and the parent's name)."""
    parent = v.get("parent") or {}
    names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM businesses WHERE id=?", (parent["business_id"],))} \
        if parent.get("business_id") else {}
    newest = (db.q1("SELECT MAX(version) v FROM data_versions WHERE business_id=?", (b["id"],)) or {}).get("v")
    prev = _version(b["id"], v["version"] - 1) if v["version"] > 1 else None
    return version_view(v, prev, current=newest == v["version"], names=names)


APP_STOPPED = "[stopped by the app: "
COLLECTOR_COLS = ("id, name, status, every_minutes, last_at, next_at, failures, created_at, mem_held_at, last_exit, "
                  f"instr(substr(last_output, -600), '{APP_STOPPED}') > 0 AS app_stopped")


def _cadence(cols: list[dict]) -> dict:
    act = [c for c in cols if c["status"] == "active"]
    n, active, paused = len(cols), len(act), sum(c["status"] == "paused" for c in cols)
    failing = sum(1 for c in act if int(c.get("failures") or 0) > 0)
    everies = [float(c["every_minutes"]) for c in act if c.get("every_minutes")]
    lo, hi = (min(everies), max(everies)) if everies else (None, None)
    last_at = max((c["last_at"] for c in cols if c.get("last_at")), default=None)
    next_at = min((c["next_at"] for c in act if c.get("next_at")), default=None)
    every = "" if lo is None else f"every {_minutes(lo)}" if lo == hi else f"every {_minutes(lo)} – {_minutes(hi)}"
    if not n:
        label = "No collectors — nothing collects data on a schedule"
    elif not active:
        label = f"{_plural(n, 'collector')} · all paused"
    else:
        label = " · ".join(p for p in (_plural(n, "collector"), every, f"{failing} failing" if failing else "",
                                       f"{paused} paused" if paused else "") if p)
    return {"collectors": n, "active": active, "failing": failing, "paused": paused, "every_text": every,
            "last_at": last_at, "next_at": next_at, "label": label}



def collecting_stopped(b: dict) -> str:
    status = b.get("status") or ""
    return STOPPED.get(status) or ("" if b.get("started") else NOT_STARTED)


def collectors_stopped(b: dict) -> str:
    return collecting_stopped(b) or data_quota.collectors_held()


def _waits_for(b: dict, c: dict | None) -> list[str]:
    """What must happen before the scheduler runs collector `c` of `b` (or any of its collectors): the COLLECTS_AGAIN keys, in the order they are done — [] when it runs at the next tick."""
    status, started = b.get("status") or "", bool(b.get("started"))
    keys = ["collector"] if c and c.get("status") == "paused" else []
    if status in STOPPED and (started or status != "paused"):
        keys.append(status)
    if data_quota.full():
        keys.append("data_full")
    return keys + ([] if started else ["not_started"])


def collects_again(b: dict, c: dict | None = None) -> str:
    conds = [COLLECTS_AGAIN[k] for k in _waits_for(b, c)]
    if not conds:
        return ""
    return "once " + (conds[0] if len(conds) == 1 else ", ".join(conds[:-1]) + " and " + conds[-1])


def collect_waits(b: dict, c: dict | None = None) -> str:
    why = ", ".join(w for w in (COLLECTOR_PAUSED if c and c.get("status") == "paused" else "",
                                collectors_stopped(b)) if w)
    return COLLECT_WAITS.format(why=why, when=collects_again(b, c)) if why else ""


def overdue(b: dict, cols: list[dict], now: float | None = None) -> dict[Any, dict]:
    now = now or time.time()
    if now - _STARTED < RESTART_GRACE_S or collectors_stopped(b):
        return {}
    bid = b["id"]
    late = {}
    for c in cols:
        every = float(c.get("every_minutes") or 0) * 60
        since = c.get("last_at") or c.get("created_at")
        if c.get("status") != "active" or every <= 0 or not since:
            continue
        if now - float(since) > max(2 * every, every + OVERDUE_SLACK_S):
            late[c["id"]] = c
    if not late:
        return {}
    from . import ram, resources
    waits = {w["key"]: w for w in ram.waiting()}
    out_of = resources.paused()
    maint = False
    if (b.get("meta") or {}).get("maint_hold"):
        from . import maintenance
        maint = maintenance.holds_collectors(b)
    out = {}
    for cid, c in late.items():
        w = waits.get(ram.op_key(bid, "collector", c["name"]))
        why = (MAINT_HELD if maint else "waiting for memory" if w else "held over its memory limit"
               if c.get("mem_held_at") else "the machine is out of resources" if out_of else "")
        ran = f"last ran {_ago(c['last_at'], now)}" if c.get("last_at") else f"never ran (added {_ago(c['created_at'], now)})"
        out[cid] = {"name": c["name"], "late_s": int(now - float(c.get("last_at") or c["created_at"])), "why": why,
                    "detail": (w or {}).get("why") or "",
                    "label": f"overdue — {ran}, every {_minutes(float(c['every_minutes']))}"
                             + (f" · {why}" if why else "")}
    return out


def _overdue_why(late: dict) -> str:
    whys = [o["why"] for o in late.values() if o["why"]]
    return max(set(whys), key=whys.count) if whys else ""


def _overdue_word(late: dict) -> str:
    why = _overdue_why(late)
    return f"{_plural(len(late), 'collector')} overdue" + (f" — {why}" if why else "")


OVERDUE_CAUSES = {"waiting for memory": "overdue_memory", "held over its memory limit": "overdue_held",
                  "the machine is out of resources": "overdue_resources"}
MAINT_HELD = "held for a maintenance job (at most 2 hours)"
OVERDUE_CAUSES[MAINT_HELD] = "overdue_maint"


def _stall(latest: dict | None, cols: list[dict], now: float) -> dict | None:
    """The data has not moved (the newest sample's `grew_at`) for max(STALL_S, 3× the slowest active collector's period), at most STALL_MAX_S, while collectors are on: {since, label}."""
    lt = latest or {}
    grew_at = lt.get("grew_at")
    act = [float(c["every_minutes"]) * 60 for c in cols if c.get("status") == "active" and c.get("every_minutes")]
    if not act or not grew_at or now - _STARTED < RESTART_GRACE_S + SAMPLE_EVERY:
        return None
    if lt.get("ts") and lt.get("prev_ts") and float(lt["ts"]) - float(lt["prev_ts"]) > 2 * SAMPLE_EVERY:
        return None
    if lt.get("raw_partial"):
        return None
    if now - float(grew_at) <= min(STALL_MAX_S, max(STALL_S, 3 * max(act))):
        return None
    s = now - float(grew_at)
    gap = f"{int(s // 3600)} h" if s < 2 * 86400 else f"{int(s // 86400)} days"
    return {"since": float(grew_at), "label": f"collecting — no new data in {gap}"}


def _quiet(b: dict, cols: list[dict], now: float) -> dict | None:
    """What `failing` and `overdue` cannot see."""
    if (b.get("status") or "") in STOPPED:
        return None
    act = [c for c in cols if c.get("status") == "active" and float(c.get("every_minutes") or 0) > 0]
    if not act:
        return None

    def lately(c):
        return bool(c.get("last_at")) and \
            now - float(c["last_at"]) <= max(2 * float(c["every_minutes"]) * 60, QUIET_MIN_S)

    def own_fail(c):
        return c.get("last_exit") not in (0, None) and (not c.get("app_stopped") or bool(c.get("mem_held_at")))
    broke = [c for c in act if lately(c) and own_fail(c)]
    if broke:
        n, held = len(broke), any(c.get("mem_held_at") for c in broke)
        return {"state": "attention", "cause": "held" if held else "unfinished",
                "label": (f"the last run of {_plural(n, 'collector')} did not finish" if n == 1 else
                          f"the last runs of {_plural(n, 'collector')} did not finish")
                         + (" — held over its memory limit" if held else "")}
    if any(lately(c) for c in act):
        return None
    if not any(c.get("last_at") for c in act):
        return {"state": "waiting", "cause": "not_run", "label": f"{_plural(len(act), 'collector')} not run yet"}
    return {"state": "waiting", "cause": "restart", "label": "the collectors catch up after the app restarted"}


def _watch(b: dict, cols: list[dict], latest: dict | None, now: float) -> dict:
    return {"overdue": overdue(b, cols, now), "stalled": _stall(latest, cols, now), "quiet": _quiet(b, cols, now)}


def collection_watch(b: dict, now: float | None = None) -> dict:
    """For the state review: {cadence, overdue, stalled, latest (the newest growth sample)} of a business."""
    now = now or time.time()
    cols = db.q(f"SELECT {COLLECTOR_COLS} FROM collectors WHERE business_id=?", (b["id"],))
    latest = _latest_sample(b["id"])
    return {"cadence": _cadence(cols), **_watch(b, cols, latest, now), "latest": latest}


def _headline(version: dict | None, measured: dict, cad: dict, reported: dict, b: dict,
              requesting: bool = False, watch: dict | None = None, raw: bool = False) -> dict:
    stopped = collectors_stopped(b)
    watch = watch or {}
    if not version and not measured.get("files") and not raw:
        if requesting:
            return {"state": "working", "label": EMPTY["label"], "text": "A robot is working on your data request.",
                    "word": "a robot is adding data", "cause": "robot"}
        if (b.get("stage") or "") in ("define", "discover"):
            return {"state": "idle", "label": EMPTY["label"],
                    "text": "The robot starts collecting at the Collect step.",
                    "word": "not collecting yet — collection starts at the Collect step", "cause": "define"}
        return {"state": "idle" if stopped else "waiting", **EMPTY,
                "word": f"not collecting — {stopped}" if stopped else "no data yet",
                "cause": "stopped" if stopped else "empty"}
    if stopped and cad["active"]:
        state, word, cause = "idle", f"not collecting — {stopped}", "stopped"
    elif cad["failing"]:
        state, word, cause = "attention", f"{_plural(cad['failing'], 'collector')} failing", "failing"
    elif requesting:
        state, word, cause = "working", "a robot is adding data", "robot"
    elif cad["active"] and watch.get("overdue"):
        state, word = "attention", _overdue_word(watch["overdue"])
        cause = OVERDUE_CAUSES.get(_overdue_why(watch["overdue"]), "overdue")
        if cause == "overdue_maint":
            state = "waiting"
    elif cad["active"] and watch.get("stalled"):
        state, word, cause = "attention", watch["stalled"]["label"], "stalled"
    elif cad["active"] and watch.get("quiet"):
        state, word, cause = watch["quiet"]["state"], watch["quiet"]["label"], watch["quiet"]["cause"]
    elif cad["active"]:
        state, word, cause = "working", "collecting", "collecting"
    elif cad["collectors"]:
        state, word, cause = "idle", "collection paused", "paused"
    elif (reported or {}).get("phase") == "blocked":
        state, word, cause = "attention", "collection blocked", "blocked"
    else:
        state, word, cause = "ok", "no collectors", "none"
    h, c = measured.get("history") or {}, measured.get("current") or {}
    fields = (measured.get("features") or {}).get("count")
    if fields is None and version:
        fields = version.get("fields")
    rows = (f"{_short(h['rows'])} rows" if h.get("rows") is not None
            else f"{_short(c['rows'])} current rows" if c.get("rows") is not None else "")
    text = " · ".join(p for p in (rows, _plural(int(fields), "field") if fields is not None else "", cad["every_text"])
                      if p)
    head = f"v{version['version']}" if version else (NO_TABLES if not measured.get("files") else "Not versioned yet")
    return {"state": state, "label": f"{head} · {word}", "text": text or "No rows measured yet", "word": word,
            "cause": cause}


def _active_request(bid: str) -> dict | None:
    return db.q1("SELECT id FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running')", (bid, ROLE))


def _request_refusal(b: dict) -> str | None:
    ok, why = safety.allow("run", {**b, "started": 1})
    if not ok:
        return f"Robots cannot run now: {why}."
    if _active_request(b["id"]):
        return BUSY
    return None



def _live(measured: dict, latest: dict | None, now: float) -> dict | None:
    """The newest point: the measurement as it is now, with the archive as the newest sample measured it."""
    h, c, s = (measured.get("history") or {}), (measured.get("current") or {}), (measured.get("sales") or {})
    if not (measured.get("files") and (h or c)) and not (latest and latest.get("raw_files") is not None):
        return None
    lt = latest or {}
    pt = {"ts": float(measured.get("measured_at") or now), "history_rows": h.get("rows"),
          "labeled_rows": h.get("labeled_rows"), "current_rows": c.get("rows"), "sales_rows": s.get("rows"),
          "fields": (measured.get("features") or {}).get("count"), "menus": h.get("menus"),
          "raw_bytes": lt.get("raw_bytes"), "raw_files": lt.get("raw_files"),
          **{c: lt.get(c) for c in PROFILE_COLS},
          **_unsettled_row(measured)}
    return pt


def _unsettled_row(measured: dict) -> dict:
    h = (measured or {}).get("history") or {}
    if h.get("rows_unsettled") is None:
        return {}
    return {"unsettled_rows": h.get("rows_unsettled"), "unsettled_labeled_rows": h.get("labeled_rows_unsettled")}


PROFILE_COLS = tuple(c for c, _ in profile.SAMPLE_COLS) + ("history_value",)
UNSETTLED_COLS = ("unsettled_rows", "unsettled_labeled_rows")
for _c in UNSETTLED_COLS:
    db.ensure_column("data_samples", _c, "INTEGER")
POINT_COLS = ("ts, history_rows, labeled_rows, current_rows, sales_rows, fields, menus, raw_bytes, raw_files, "
              + ", ".join(PROFILE_COLS + UNSETTLED_COLS))


def _growth(bid: str, measured: dict, now: float, days: int = GROWTH_DAYS_DEFAULT,
            latest: dict | None = None) -> list[dict]:
    """The growth points of the last `days`: at most GROWTH_POINTS, downsampled IN SQL into equal time buckets (the last sample of each), plus the current measurement as the newest point (`_live`)."""
    live = _live(measured, latest, now)
    room = GROWTH_POINTS - (1 if live else 0)
    lo = now - float(days) * 86400
    span = db.q1("SELECT COUNT(*) n, MIN(ts) lo, MAX(ts) hi FROM data_samples WHERE business_id=? AND ts>=?",
                 (bid, lo)) or {}
    if not span.get("n"):
        pts: list[dict] = []
    elif span["n"] <= room:
        pts = db.q(f"SELECT {POINT_COLS} FROM data_samples WHERE business_id=? AND ts>=? ORDER BY ts", (bid, lo))
    elif span["hi"] == span["lo"]:
        pts = db.q(f"SELECT {POINT_COLS} FROM data_samples WHERE business_id=? AND ts>=? ORDER BY ts DESC, id DESC "
                   "LIMIT 1", (bid, lo))
    else:
        width = (float(span["hi"]) - float(span["lo"])) / (room - 1)
        pts = db.q(f"SELECT MAX(ts) ts, {POINT_COLS.split(', ', 1)[1]} FROM data_samples WHERE business_id=? AND "
                   "ts>=? GROUP BY CAST((ts - ?) / ? AS INTEGER) ORDER BY ts",
                   (bid, lo, float(span["lo"]), width))[-room:]
    if live and (not pts or live["ts"] > pts[-1]["ts"]):
        pts.append(live)
    if ((measured or {}).get("unsettled") or {}).get("horizon"):
        return pts
    return [{k: v for k, v in p.items() if k not in UNSETTLED_COLS} for p in pts]


def _tile_points(bid: str, measured: dict, latest: dict | None, now: float) -> list[dict]:
    start = now - TILE_DAYS * 86400 - SAMPLE_EVERY
    width = (now - start) / TILE_POINTS
    keys = POINT_COLS.split(", ")[1:]
    rows = db.q(f"SELECT {POINT_COLS} FROM data_samples WHERE business_id=? AND ts>=? ORDER BY ts, id", (bid, start))
    first: dict[tuple[int, str], int] = {}
    for i, r in enumerate(rows):
        bucket = int((float(r["ts"]) - start) // width)
        for k in keys:
            if r[k] is not None:
                first.setdefault((bucket, k), i)
    picked: dict[int, set] = {}
    for (_bucket, k), i in first.items():
        picked.setdefault(i, set()).add(k)
    pts = [{"ts": rows[i]["ts"], **{k: rows[i][k] if k in picked[i] else None for k in keys}} for i in sorted(picked)]
    if latest and (not pts or float(latest["ts"]) > pts[-1]["ts"]):
        pts.append({k: latest.get(k) for k in POINT_COLS.split(", ")})
    live = _live(measured, latest, now)
    if live and (not pts or live["ts"] > pts[-1]["ts"]):
        pts.append(live)
    return pts


def _series(pts: list[dict], key: str) -> list[list[float]]:
    return [[round(float(p["ts"]), 1), p[key]] for p in pts if p.get(key) is not None]


def _rate(series: list, unit: str, *, fmt=None, per_day: bool = True, grows: bool = False) -> dict:
    if len(series) < 2 or series[-1][0] - series[0][0] < 20 * 3600:
        return {"per_day": None, "label": RATE_SOON}
    (t0, v0), (t1, v1) = series[0], series[-1]
    d, words = float(v1) - float(v0), _span(t1 - t0)
    if d == 0:
        return {"per_day": 0, "label": f"no change in {words}"}
    if d < 0 and grows:
        return {"per_day": 0, "label": f"no growth in {words}"}
    sign = "+" if d > 0 else "−"
    if not per_day:
        return {"per_day": None, "label": f"{sign}{(fmt or _short)(abs(d))} in {words}"}
    pd = d / (t1 - t0) * 86400
    amount = fmt(abs(pd)) if fmt else _amount(pd)
    return {"per_day": round(pd, 3), "label": f"{sign}{_per_day(amount, unit)} ({words})"}


def _rebuilds(bid: str, since: float, live: dict | None = None) -> list[dict]:
    pts = db.q("SELECT ts, menus, history_rows, labeled_rows, sales_rows, current_rows FROM data_samples WHERE "
               "business_id=? AND ts>=? ORDER BY ts, id", (bid, since - JUMP_LOOKBACK))
    if live and (not pts or live["ts"] > pts[-1]["ts"]):
        pts.append(live)
    out: list[dict] = []
    hist, rebuilt = None, None
    last: dict[str, dict] = {}
    moves: dict[str, list] = {k: [] for k, _, _ in STEP_TABLES}
    for p in pts:
        ts = float(p["ts"])
        at = {k: p.get(k) for k in COLLECTED + ("current_rows",)}
        stepped = False
        if p.get("history_rows") is not None:
            label = _rebuild(hist, p) if hist else None
            if label or (hist and _uncounted(hist, p)):
                out.append({"ts": round(ts, 1), "table": "window", "label": label, "at": at})
                stepped = True
            rebuilt = ts if label else rebuilt
            hist = p
        for key, table, name in STEP_TABLES:
            if p.get(key) is None:
                continue
            a, rec = last.get(key), moves[key]
            last[key] = p
            if a is None or (key == "labeled_rows" and stepped):
                continue
            rec[:] = [r for r in rec if r[0] >= ts - JUMP_LOOKBACK]
            window = key != "labeled_rows" and rebuilt is not None and rebuilt > float(a["ts"])
            cut = _cut(a, p, key, name, window=window, recent=[d for _, d, _ in rec],
                       pace=[d for _, d, collected in rec if collected],
                       quiet=lambda t0=float(a["ts"]), t1=ts: _nothing_collected(bid, t0, t1))
            if not window:
                rec.append((ts, int(p[key]) - int(a[key]), cut is None))
            if cut is not None:
                out.append({"ts": round(ts, 1), "table": table, "label": cut or None, "at": at})
    return [r for r in out if r["ts"] >= since]


def _rebuilt(rebuilds: list[dict], now: float) -> str | None:
    if not rebuilds:
        return None
    last = rebuilds[-1]
    head, _, tail = last["label"].partition(": ")
    return f"{head} {_ago(last['ts'], now)}: {tail}" + \
        (f" · {len(rebuilds)} rebuilds in {TILE_DAYS} days" if len(rebuilds) > 1 else "")


def _grown(series: list, key: str, steps: list[dict], now: float, *, per_day: bool = True,
           grows: bool = True) -> dict:
    part = series
    if steps:
        last = steps[-1]
        part = ([[last["ts"], last["at"][key]]] if last["at"].get(key) is not None else []) + \
            [p for p in series if p[0] > last["ts"]]
    rate = _rate(part, "rows", per_day=per_day, grows=grows)
    said = _rebuilt([s for s in steps if s["label"]], now)
    if not said:
        return rate
    if rate["label"] == RATE_SOON:
        return {"per_day": None, "label": said}
    return {"per_day": rate["per_day"], "label": f"{rate['label']} · {said}"}


def _spark_label(label: str, series: list, fmt) -> str:
    if len(series) < 2:
        return f"{label}: not enough samples for a line yet"
    return (f"{label} over {_span(series[-1][0] - series[0][0])}: {fmt(series[0][1])} on {_day(series[0][0])}, "
            f"{fmt(series[-1][1])} now")


def _tile(tid: str, label: str, value: str, sub: str, series: list, rate: dict, fmt=_short, tip: str = "") -> dict:
    return {"id": tid, "label": label, "value": value, "sub": sub, "series": series, "rate": rate,
            "spark_label": _spark_label(label, series, fmt), "tip": tip}


def _clock(ts: float, b: dict, now: float) -> str:
    from zoneinfo import ZoneInfo
    from . import menus
    try:
        z = ZoneInfo(menus._tz(b))
    except Exception:
        z = ZoneInfo("UTC")
    d = dt.datetime.fromtimestamp(float(ts), z)
    day = "" if d.date() == dt.datetime.fromtimestamp(float(now), z).date() else f"{d:%a} "
    return f"{day}{d:%H:%M} {d.tzname()}"


def _raw_due(b: dict | None, latest: dict | None, now: float) -> tuple[str, dict]:
    """The collected tile's line before data/raw/ has a figure — never a bare dash: when the first one comes."""
    soon = {"per_day": None, "label": RATE_SOON}
    if not b:
        return "measured once an hour from data/raw/", soon
    stopped = STOPPED.get(b.get("status") or "")
    if stopped:
        return f"measured hourly from data/raw/ — not now: {stopped}", soon
    try:
        raw = pathlib.Path(b["folder"]).joinpath(*RAW_DIR).is_dir()
    except (OSError, KeyError, TypeError):
        raw = False
    if not raw:
        return NO_RAW_DIR, {"per_day": None, "label": ""}
    by = (float(latest["ts"]) + SAMPLE_EVERY if latest and latest.get("ts") else now) + SAMPLE_SLACK_S
    by = by - by % 60 + 60
    if by < now:
        return f"measured hourly — the first figure is late (due by {_clock(by, b, now)})", soon
    return f"measured hourly — first figure by {_clock(by, b, now)}", soon


def _collected_tile(pts: list[dict], latest: dict | None, now: float, b: dict | None = None) -> dict:
    lt = latest or {}
    series = _series(pts, "raw_bytes")
    tip = ("What the collectors archived under data/raw/ — file sizes only, measured once an hour (the history rows "
           "below are what the robot builds from it). A variant's copy of its source's archive counts too.")
    if lt.get("raw_files") is None:
        sub, rate = _raw_due(b, latest, now)
        return _tile("collected", "Collected (raw)", "—", sub, series, rate, _size, tip)
    ge = "≥ " if lt.get("raw_partial") else ""
    if not lt["raw_files"]:
        return _tile("collected", "Collected (raw)", "0 B", NO_RAW, series, _rate(series, "", fmt=_size), _size, tip)
    sub = " · ".join(p for p in (f"{ge}{_files(lt['raw_files'])}",
                                 f"newest {_ago(lt['raw_newest'], now)}" if lt.get("raw_newest") else "") if p)
    return _tile("collected", "Collected (raw)", ge + _size(lt["raw_bytes"]), sub, series,
                 _raw_rate(series, b, now), _size, tip)


def _bulk_step(bid: str, since: float) -> dict | None:
    rows = db.q("SELECT ts, raw_bytes FROM data_samples WHERE business_id=? AND ts>=? AND raw_bytes IS NOT NULL AND "
                "COALESCE(raw_partial, 0)=0 ORDER BY ts, id", (bid, since))
    ts, v = [float(r["ts"]) for r in rows], [float(r["raw_bytes"]) for r in rows]
    gross = sum(max(0.0, v[k + 1] - v[k]) for k in range(len(v) - 1))
    if len(v) < 2 or gross <= 0:
        return None
    best = None
    for i in range(len(v) - 1):
        for j in range(i + 1, len(v)):
            if ts[j] - ts[j - 1] > BULK_STEP_S or ts[j] - ts[i] > BULK_RUN_S:
                break
            if best is None or v[j] - v[i] > best[2]:
                best = (i, j, v[j] - v[i])
    if not best:
        return None
    i, j, rise = best
    while j - i > 1 and v[i + 1] - v[i] < BULK_TRIM * rise:
        i += 1
    while j - i > 1 and v[j] - v[j - 1] < BULK_TRIM * rise:
        j -= 1
    rise = v[j] - v[i]
    if rise < BULK_SHARE * gross or rise < BULK_FRAC * v[i] or ts[j] - ts[i] > BULK_SHORT * (ts[-1] - ts[0]):
        return None
    return {"t0": ts[i], "t1": ts[j], "v0": v[i], "v1": v[j], "d": rise}


def _step_span(t0: float, t1: float, b: dict | None) -> str:
    from zoneinfo import ZoneInfo
    from . import menus
    try:
        z = ZoneInfo(menus._tz(b)) if b else ZoneInfo("UTC")
    except Exception:
        z = ZoneInfo("UTC")
    d0, d1 = dt.datetime.fromtimestamp(float(t0), z), dt.datetime.fromtimestamp(float(t1), z)
    end = f"{d1:%H:%M}" if d1.date() == d0.date() else f"{d1.day} {d1:%b} {d1:%H:%M}"
    return f"{d0.day} {d0:%b} {d0:%H:%M}–{end} {d1.tzname()}"


def _raw_rate(series: list, b: dict | None, now: float) -> dict:
    step = _bulk_step(b["id"], now - TILE_DAYS * 86400 - SAMPLE_EVERY) if b and b.get("id") else None
    if not step:
        return _rate(series, "", fmt=_size)
    said = f"+{_size(step['d'])} in one burst on {_step_span(step['t0'], step['t1'], b)}"
    rate = _rate([[step["t1"], step["v1"]]] + [p for p in series if p[0] > step["t1"]], "", fmt=_size)
    if rate["label"] == RATE_SOON:
        return {"per_day": None, "label": said}
    return {"per_day": rate["per_day"], "label": f"{rate['label']} · {said}"}


HISTORY_LABEL = "History rows"
HISTORY_TIP = ("The rows of data/menus.* — the business's history, which the robot builds from the archive (it may "
               "keep it bounded, e.g. within P34's size limits, so it can stay flat while the archive grows). P34 is "
               "sent all of it, unless you chose less under “Data used for the fit” on the Data tab — then this tile "
               "says how much.")


UNSETTLED_TILES = {
    "menus": "{u:,} unsettled{until}",
    "menus_learned": "{u:,} unsettled (counted as open outcomes; {stays})",
    "rows": "{u:,} in unsettled menus",
    "rows_until": "{u:,} in unsettled menus{until}",
    "rows_learned": "{u:,} in unsettled menus (counted as open outcomes; {stays})",
    "stays": "{the_oldest} stays unsettled {until}",
    "labeled": "{n:,} in settled menus",
    "labeled_sent": "P34 is sent {sent:,} of them, {n:,} in settled menus",
    "labeled_apart": ", {u:,} in unsettled menus{until}",
    "labeled_learned": "{u:,} in unsettled menus (counted as open outcomes; {stays})",
    "qty": "best quantity: {n:,} labelled in settled menus ({all:,} with the unsettled ones)",
    "qty_atleast": ("best quantity: at least {n:,} labelled in settled menus ({all:,} with the unsettled ones; not "
                    "counted exactly at this size)"),
    "band": "rows in settled menus",
    "band_legend_learned": "Unsettled (counted as open outcomes)",
    "band_tip": ("Unsettled: P34 leaves these menus out until they are written off. The band's rows are the app's "
                 "count, by each menu's latest T."),
    "band_tip_learned": ("Unsettled: P34 learns these menus as open outcomes, so they are counted. The band's rows are "
                         "the app's count, by each menu's latest T."),
    "tip": ("Unsettled (write-off still ahead): the app's count, by each menu's latest T. P34 leaves unsettled menus "
            "out until they are written off; its own count is the History tab's, per request."),
    "tip_past": ("Unsettled when this history was written: the app's count, by each menu's latest T. P34 leaves "
                 "unsettled menus out until they are written off; its own count is the History tab's, per request."),
    "tip_learned": ("Unsettled (write-off still ahead): the app's count, by each menu's latest T. P34 learns "
                    "unsettled menus as open outcomes, so they are counted; its own count is the History tab's, per "
                    "request."),
    "tip_learned_past": ("Unsettled when this history was written: the app's count, by each menu's latest T. P34 "
                         "learns unsettled menus as open outcomes, so they are counted; its own count is the History "
                         "tab's, per request."),
    "pending_menus": "which of them are unsettled is not counted yet",
    "pending_rows": "which of them are in unsettled menus is not counted yet",
}


def unsettled_tiles(measured: dict | None) -> dict:
    try:
        m = measured or {}
        if m.get("split_pending"):
            pend = UNSETTLED_TILES["pending_rows"]
            return {"menus": UNSETTLED_TILES["pending_menus"], "rows": pend, "rows_until": pend, "labeled": pend}
        h = m.get("history") or {}
        u = int(h.get("menus_unsettled") or 0)
        ru, lu_all = int(h.get("rows_unsettled") or 0), int(h.get("labeled_rows_unsettled") or 0)
        if not (u or ru or lu_all):
            return {}
        from .fit_window import oldest, they
        blk = m.get("unsettled") if isinstance(m.get("unsettled"), dict) else {}
        until, past = p34.left_until(h, m, u == 1)
        learned = bool(blk.get("learned"))
        many = oldest(until, u)
        stays = UNSETTLED_TILES["stays"].format(until=until, **they(u if u else 2))
        tip = ("tip_learned" if learned else "tip") + ("_past" if past else "")
        out = {"rows": UNSETTLED_TILES["rows"].format(u=ru),
               "rows_until": UNSETTLED_TILES["rows_learned"].format(u=ru, stays=stays) if learned else
               UNSETTLED_TILES["rows_until"].format(u=ru, until=many),
               "tip": UNSETTLED_TILES[tip]}
        if u:
            out["menus"] = UNSETTLED_TILES["menus_learned"].format(u=u, stays=stays) if learned else \
                UNSETTLED_TILES["menus"].format(u=u, until=many)
        if learned:
            out["labeled"] = UNSETTLED_TILES["labeled_learned"].format(u=lu_all, stays=stays) if lu_all else ""
            return out
        d = p34.sent_counts(m)
        if "labeled_rows_unsettled" not in d:
            return out
        sent_lab, lu = int(d.get("labeled_rows") or 0), int(d.get("labeled_rows_unsettled") or 0)
        base = (UNSETTLED_TILES["labeled_sent"].format(sent=sent_lab, n=sent_lab - lu)
                if d is not h and sent_lab < int(h.get("labeled_rows") or 0) else
                UNSETTLED_TILES["labeled"].format(n=sent_lab - lu))
        out["labeled"] = base + (UNSETTLED_TILES["labeled_apart"].format(
            u=lu, until=oldest(p34._left_until(d, m), d.get("labeled_menus_unsettled", d.get("menus_unsettled", u))))
            if lu else "")
        best, lq = d.get("max_labeled_rows_one_qty"), lu
        if best is None:
            best, lq = h.get("max_labeled_rows_one_qty"), lu_all
        best_s = d.get("max_labeled_rows_one_qty_settled")
        if best is not None and best_s is not None and int(best_s) < int(best):
            out["qty"] = UNSETTLED_TILES["qty"].format(n=int(best_s), all=int(best))
        elif best is not None and best_s is None and lq:
            out["qty"] = UNSETTLED_TILES["qty_atleast"].format(n=max(0, int(best) - lq), all=int(best))
        return out
    except Exception:
        return {}


RESPLIT_RETRY_S = 120.0
_resplit_failed: dict[str, float] = {}
_resplit_running: dict[str, threading.Thread] = {}


def split_stale(b: dict, measured: dict | None) -> bool:
    try:
        if not (measured or {}).get("history"):
            return False
        blk = measured.get("unsettled")
        hz = p34.horizon_of(b)
        return (blk.get("horizon") if isinstance(blk, dict) else None) != hz if (hz or isinstance(blk, dict)) \
            else False
    except Exception:
        return False


def split_pending(b: dict, measured: dict | None) -> bool:
    try:
        from . import unsettled
        return bool(p34.horizon_of(b)) and split_stale(b, measured) and not unsettled.learned(b)
    except Exception:
        return False


def _profile_split(b: dict) -> None:
    try:
        from . import archive, profile
        bid = (b or {}).get("id")
        if bid and profile.settle_horizon(bid, b) and not archive.archived(b):
            profile.maybe_start(bid, b["folder"])
    except Exception:
        pass


def resplit(b: dict, measured: dict | None, wait: bool = False) -> dict | None:
    _profile_split(b)
    return as_shown(b, _resplit(b, measured, wait))


def as_shown(b: dict, measured: dict | None) -> dict | None:
    if not measured or not split_stale(b, measured):
        return measured
    from . import fit_window
    out = fit_window._unsplit(measured)
    try:
        if isinstance(measured.get("readiness"), list):
            out["readiness"] = p34.readiness(out)
    except Exception:
        out.pop("readiness", None)
    return {**out, "split_pending": True} if p34.horizon_of(b) else out


def _resplit(b: dict, measured: dict | None, wait: bool = False) -> dict | None:
    """resplit's measurement: the stored one — its re-measure started (or joined) when its split is stale; `wait`: that re-measure's stored result."""
    if not measured or not split_stale(b, measured):
        return measured
    bid = (b or {}).get("id")
    try:
        from . import archive
        if archive.archived(b):
            return measured
        now = time.time()
        with _schemas_lock:
            if now - _resplit_failed.get(bid, 0.0) < RESPLIT_RETRY_S:
                return measured
            t = _resplit_running.get(bid)
            if t is None or not t.is_alive():
                t = threading.Thread(target=_resplit_now, args=(b, now), name=f"resplit-{bid}", daemon=True)
                _resplit_running[bid] = t
                t.start()
        if not wait:
            return measured
        t.join()
        row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}
        return db.jload(row.get("measured"), None) or measured
    except Exception as e:
        _error(bid, f"measuring the history again for its settled / unsettled split failed: {type(e).__name__}: "
                    f"{e}"[:600])
        return measured


def _resplit_now(b: dict, started: float) -> None:
    bid = b["id"]
    try:
        from . import fit_window
        m = p34.measure(b["folder"], window=fit_window.of(b), bid=bid)
        db.x("INSERT INTO data_status(business_id, measured, measured_at) VALUES(?,?,?) ON CONFLICT(business_id) DO "
             "UPDATE SET measured=excluded.measured, measured_at=excluded.measured_at", (bid, db.jdump(m), time.time()))
        m = json.loads(db.jdump(m))
        on_measured(b, m)
        stale = split_stale(b, m)
    except Exception as e:
        _error(bid, f"measuring the history again for its settled / unsettled split failed: {type(e).__name__}: "
                    f"{e}"[:600])
        stale = True
    with _schemas_lock:
        if stale:
            if len(_resplit_failed) > 500:
                _resplit_failed.clear()
            _resplit_failed[bid] = started
        if _resplit_running.get(bid) is threading.current_thread():
            del _resplit_running[bid]


def resplit_wait(bid: str, timeout: float = 60.0) -> None:
    """Wait for business `bid`'s re-measure of a stale split, while one runs (the tests: a page load starts it)."""
    with _schemas_lock:
        t = _resplit_running.get(bid)
    if t is not None:
        t.join(timeout)


def _sent(bid: str, measured: dict) -> str:
    from . import fit_window
    win = fit_window.of(bid)
    w = measured.get("window") or {}
    sent = w.get("history") if win and w.get("spec") == win else None
    if not sent:
        return ""
    h = measured.get("history") or {}
    if (sent.get("menus") or 0) >= (h.get("menus") or 0) and (sent.get("rows") or 0) >= (h.get("rows") or 0):
        return ""
    return f"P34 is sent {int(sent.get('menus') or 0):,} of them ({_short(sent.get('rows'))} rows)"


def _tiles(bid: str, version: dict, prev: dict | None, measured: dict, now: float, *, latest: dict | None = None,
           versions: list[dict] | None = None, rebuilds: list[dict] | None = None, b: dict | None = None) -> list[dict]:
    """The Data tab's tiles — and the Overview's, the same ones: each with its value, a line under it, its sparkline (`series` [[ts, value]], the last TILE_DAYS) and how it moved (`rate` {per_day, label})."""
    h, c, s = (measured.get("history") or {}), (measured.get("current") or {}), (measured.get("sales") or {})
    pts = _tile_points(bid, measured, latest, now)
    rows, labeled = h.get("rows"), h.get("labeled_rows")
    fields = (measured.get("features") or {}).get("count")
    fields = version.get("fields") if fields is None else fields
    pf = prev.get("fields") if prev else None
    dfields = fields - pf if fields is not None and pf is not None else 0
    cur_at = ((measured.get("files") or {}).get("current_menu") or {}).get("modified")
    week = now - TILE_DAYS * 86400 - SAMPLE_EVERY
    if rebuilds is None:
        rebuilds = _rebuilds(bid, week, _live(measured, latest, now))

    def steps(*of: str) -> list[dict]:
        return [r for r in rebuilds if r["ts"] >= week and r["table"] in of]
    rs, ls, ss = _series(pts, "history_rows"), _series(pts, "labeled_rows"), _series(pts, "sales_rows")
    cs = _series(pts, "current_rows")
    start = now - TILE_DAYS * 86400
    vs = sorted(versions or [version], key=lambda v: v["created_at"])
    before = [v for v in vs if v["created_at"] <= start]
    vseries = ([[round(start, 1), before[-1]["version"]]] if before else []) + \
        [[round(float(v["created_at"]), 1), v["version"]] for v in vs if v["created_at"] > start]
    if vseries:
        vseries.append([round(now, 1), vseries[-1][1]])
    new = sum(1 for v in vs if v["created_at"] > start)
    vrate = {"per_day": None, "label": f"{_plural(new, 'new version')} in 7 days" if new else
             "no new version in 7 days"}
    late = unsettled_tiles(measured)
    tip = late.get("tip") or ""
    return [
        _collected_tile(pts, latest, now, b),
        _tile("rows", HISTORY_LABEL, _short(rows),
              " · ".join(p for p in (_plural(int(h["menus"]), "menu") if h.get("menus") else "",
                                     late.get("menus") or "", _sent(bid, measured)) if p),
              rs, _grown(rs, "history_rows", steps("window"), now),
              tip=HISTORY_TIP + (f" {tip}" if tip and late.get("menus") else "")),
        _tile("labeled", "Rows with a known outcome", _short(labeled),
              " · ".join(p for p in (profile.tile_sub(rows, labeled, profile.totals(bid)), late.get("labeled") or "")
                         if p), ls,
              _grown(ls, "labeled_rows", steps("window", "labeled"), now),
              tip=tip if late.get("labeled") else ""),
        _tile("current", "Current menu rows", _short(c.get("rows")),
              " · ".join(p for p in (_plural(int(c["keys"]), "item") if c.get("keys") is not None else "",
                                     f"rebuilt {_ago(cur_at, now)}" if cur_at else "") if p),
              cs, _grown(cs, "current_rows", steps("current"), now, per_day=False, grows=False)),
        _tile("fields", "Fields", _short(fields),
              (f"{'+' if dfields > 0 else '−'}{abs(dfields)} since v{prev['version']}" if dfields
               else "numeric features"), _series(pts, "fields"), _rate(_series(pts, "fields"), "", per_day=False)),
        _tile("sales", "Sales rows", _short(s.get("rows")),
              _plural(int(s["keys"]), "item") if s.get("keys") is not None else "", ss,
              _grown(ss, "sales_rows", steps("sales"), now)),
        _tile("version", "Data version", f"v{version['version']}",
              f"{_day(version['created_at'])} · by {BY_LABELS.get(version['created_by'], version['created_by'])}",
              vseries, vrate, fmt=lambda v: f"v{int(v)}"),
    ]


def _reported(bid: str, now: float, days: int) -> list[list[float]]:
    """The rows the collectors reported adding (HCB_ROWS) over the last `days`, cumulative — in at most GROWTH_POINTS buckets (SQL sums them)."""
    lo = now - float(days) * 86400
    width = max(1.0, (now - lo) / GROWTH_POINTS)
    rows = db.q("SELECT MIN(ts) t0, MAX(ts) ts, SUM(rows) n FROM collector_samples WHERE business_id=? AND ts>=? AND "
                "rows IS NOT NULL GROUP BY CAST((ts - ?) / ? AS INTEGER) ORDER BY ts", (bid, lo, lo, width))
    out, total = [], 0
    for r in rows:
        total += int(r["n"] or 0)
        out.append([round(float(r["ts"]), 1), total])
    if out:
        out.insert(0, [round(float(rows[0]["t0"]) - 1, 1), 0])
    return out


def _chart(cid: str, title: str, line: str, points: list, fmt, last: str, empty: str, tip: str,
           marks: list | None = None, band: dict | None = None) -> dict:
    vals = [v for _, v in points] + ([p[1] for p in band["points"]] if band else [])
    lo, hi = (min(vals), max(vals)) if vals else (None, None)
    aria = (f"{title}: {fmt(points[0][1])} on {_day(points[0][0])}, {fmt(points[-1][1])} now"
            + (f"; lowest {fmt(lo)}, highest {fmt(hi)}" if lo != hi else "; unchanged")
            + (f"; {band['label']} {fmt(band['points'][-1][1])} now — {band['tip']}" if band else "")
            if len(points) > 1 else f"{title}: {empty}")
    return {"id": cid, "title": title, "tip": tip, "line": line, "points": points, "lo": lo, "hi": hi,
            "lo_label": fmt(lo) if lo is not None else "", "hi_label": fmt(hi) if hi is not None else "",
            "last_label": last if len(points) > 1 else "", "empty": None if len(points) > 1 else empty,
            "marks": marks or [], "aria": aria, **({"band": band} if band else {})}


def _unsettled_band(pts: list[dict], measured: dict | None) -> dict | None:
    try:
        from . import unsettled as us
        if not ((measured or {}).get("unsettled") or {}).get("horizon"):
            return None
        band = [[round(float(p["ts"]), 1), int(p["history_rows"]) - int(p["unsettled_rows"]), int(p["history_rows"])]
                for p in pts if p.get("history_rows") is not None and p.get("unsettled_rows") is not None]
        if len(band) < 2 or not any(b[2] > b[1] for b in band):
            return None
        blk = (measured or {}).get("unsettled")
        words = (blk or {}).get("words") if isinstance(blk, dict) else None
        words = words if isinstance(words, dict) else us.WORDS
        learned = bool((blk or {}).get("learned")) if isinstance(blk, dict) else False
        return {"points": band, "label": UNSETTLED_TILES["band"],
                "legend": UNSETTLED_TILES["band_legend_learned"] if learned else (words.get("legend") or ""),
                "tip": UNSETTLED_TILES["band_tip_learned" if learned else "band_tip"]}
    except Exception:
        return None


def _charts(bid: str, pts: list[dict], latest: dict | None, now: float, days: int,
            rebuilds: list[dict] | None = None, window: bool = True, measured: dict | None = None) -> list[dict]:
    lt = latest or {}
    raw = _series(pts, "raw_bytes")
    ge = "≥ " if lt.get("raw_partial") else ""
    out = [_chart("collected", "Collected — data/raw/", "archive size", raw, _size,
                  f"{ge}{_size(lt.get('raw_bytes'))} · {ge}{_files(lt.get('raw_files'))}"
                  if lt.get("raw_files") is not None else "",
                  "the archive line starts once data/raw/ has been measured over an hour (once an hour, sizes "
                  "only)", "Everything the collectors appended to data/raw/: it only grows while they collect.")]
    rep = _reported(bid, now, days)
    if rep:
        out.append(_chart("reported", "Rows reported by the collectors", "rows added (cumulative)", rep, _short,
                          f"+{_short(rep[-1][1])} rows in {_span(now - rep[0][0])}", "",
                          "The rows each collector run said it added (HCB_ROWS=<rows>), added up since the "
                          "window's start."))
    if not window:
        return out
    if rebuilds is None:
        rebuilds = _rebuilds(bid, now - float(days) * 86400, pts[-1] if pts else None)
    lo = now - float(days) * 86400
    marks = [{"ts": r["ts"], "label": r["label"]} for r in rebuilds
             if r["ts"] >= lo and r["table"] == "window" and r["label"]][-10:]
    rows = _series(pts, "history_rows")
    lab = next((p.get("labeled_rows") for p in reversed(pts) if p.get("history_rows") is not None), None)
    late = unsettled_tiles(measured)
    band = _unsettled_band(pts, measured)
    said = bool(rows and late.get("rows_until") and late.get("tip"))
    out.append(_chart("window", "History rows — data/menus", "rows", rows, _short,
                      f"{_short(rows[-1][1])} rows" + (f" · {_short(lab)} with a known outcome" if lab is not None
                                                       else "")
                      + (f" · {late['rows_until']}" if late.get("rows_until") else "") if rows else "",
                      "the line starts once the tables have been measured over an hour",
                      "The rows of data/menus.* — the business's history, which the robot builds from the archive. "
                      "It may keep it bounded (P34's size limits), so this line can stay flat while the archive "
                      "grows; a history rebuilt with more or fewer menus is marked, not counted as growth. How much "
                      "of it P34 is sent: “Data used for the fit”." + (f" {late['tip']}" if said else ""),
                      marks, band))
    return out


def _days(v: Any) -> int:
    if v is None or v == "":
        return GROWTH_DAYS_DEFAULT
    try:
        n = int(str(v))
    except ValueError:
        n = 0
    if not 1 <= n <= 90:
        raise HTTPException(422, {"errors": [f"days: a whole number of days from 1 to 90 (got {v!r})"]})
    return n


def metrics(b: dict, days: int = GROWTH_DAYS_DEFAULT) -> dict:
    bid, now = b["id"], time.time()
    ds = db.q1("SELECT measured, reported FROM data_status WHERE business_id=?", (bid,)) or {}
    measured = db.jload(ds.get("measured"), {}) or {}
    measured = resplit(b, measured) or measured
    reported = db.jload(ds.get("reported"), {}) or {}
    rows = [_load(r) for r in db.q("SELECT * FROM data_versions WHERE business_id=? ORDER BY version DESC LIMIT ?",
                                   (bid, VERSIONS_SHOWN + 1))]
    if not rows and measured.get("files"):
        info = tables(b["folder"], measured)
        if info:
            _record_if_changed(bid, info)
            rows = [r for r in (latest_version(bid),) if r]
    cols = db.q(f"SELECT {COLLECTOR_COLS} FROM collectors WHERE business_id=?", (bid,))
    cad = _cadence(cols)
    latest = _latest_sample(bid)
    watch = _watch(b, cols, latest, now)
    newest = rows[0] if rows else None
    refusal = _request_refusal(b)
    head = _headline(newest, measured, cad, reported, b, requesting=refusal == BUSY or bool(_active_request(bid)),
                     watch=watch, raw=bool((latest or {}).get("raw_files")))
    pids = sorted({r["parent"]["business_id"] for r in rows if r["parent"].get("business_id")})
    names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM businesses WHERE id IN "
                                              f"({','.join('?' * len(pids))})", pids)} if pids else {}
    feats = measured.get("features") or {}
    nfields = int(feats["count"]) if feats.get("count") is not None else int((newest or {}).get("fields") or 0)
    names_f = list(feats.get("names") or (newest or {}).get("features") or [])
    growth = _growth(bid, measured, now, days, latest)
    raw_only = not newest and (latest or {}).get("raw_files") is not None
    rebuilds = _rebuilds(bid, now - max(float(days), TILE_DAYS) * 86400 - SAMPLE_EVERY,
                         _live(measured, latest, now)) if newest else []
    return {
        "label": head["label"], "text": head["text"], "state": head["state"],
        "tiles": _tiles(bid, newest, rows[1] if len(rows) > 1 else None, measured, now, latest=latest,
                        versions=rows, rebuilds=rebuilds, b=b) if newest else
        [_collected_tile(_tile_points(bid, measured, latest, now), latest, now, b)] if raw_only else [],
        "growth": growth,
        "growth_empty": None if growth and growth[-1]["ts"] - growth[0]["ts"] >= SAMPLE_EVERY else GROWTH_EMPTY,
        "growth_charts": _charts(bid, growth, latest, now, days, rebuilds, window=bool(newest), measured=measured)
        if newest or raw_only else [],
        **({"unsettled": measured["unsettled"]} if isinstance(measured.get("unsettled"), dict) else {}),
        "step": _data_step(b),
        "growth_days": {"value": days, "label": "Window", "tip": "How far back the growth charts reach",
                        "choices": [{"days": d, "label": f"{d} days"} for d in GROWTH_DAYS]},
        "cadence": cad,
        "overdue": [{"name": o["name"], "label": o["label"]} for o in watch["overdue"].values()],
        "fields": {"count": nfields, "names": names_f,
                   "label": _plural(nfields, "numeric feature") if nfields else NO_FEATURES},
        "versions": [version_view(r, rows[i + 1] if i + 1 < len(rows) else None, current=i == 0, names=names)
                     for i, r in enumerate(rows[:VERSIONS_SHOWN])],
        "empty": None if newest else dict(EMPTY),
        "actions": [
            {"op": "request", "label": "Ask the robot for more data or features",
             "tip": "A robot works on your request in its own run — new sources, more history or new feature "
                    "columns. It keeps the P34 table contract and marks a new data version when it is done.",
             "refusal": refusal},
            {"op": "mark", "label": "Mark a version",
             "tip": "Record the tables as they are now as a new data version, with your note — e.g. before an "
                    "experiment, so later fits can be compared with it.",
             "refusal": None if (newest or measured.get("files")) else
             "There are no tables in data/ yet — a version records them once they exist."},
        ],
    }


def _lane_head(b: dict, now: float, known: dict | None = None) -> tuple[dict | None, dict, dict, dict]:
    """(the newest version, the measurement, the cadence, `_headline`) from three indexed reads and no file: the lane's and the summary's `collecting` (one rule, one cost)."""
    bid = b["id"]
    v = db.q1("SELECT version, fields, created_at FROM data_versions WHERE business_id=? ORDER BY version DESC LIMIT 1",
              (bid,))
    newest = "FROM data_samples WHERE business_id=? ORDER BY ts DESC, id DESC LIMIT 1"
    status = "" if known is not None else ("(SELECT measured FROM data_status WHERE business_id=?) measured, "
                                           "(SELECT reported FROM data_status WHERE business_id=?) reported, ")
    ds = db.q1(f"SELECT {status}(SELECT grew_at {newest}) grew_at, (SELECT ts {newest}) ts, "
               f"(SELECT raw_partial {newest}) raw_partial, (SELECT ts {newest} OFFSET 1) prev_ts, "
               f"(SELECT raw_files {newest}) raw_files, "
               "(SELECT COUNT(*) FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running')) "
               "requesting", ((bid, bid) if known is None else ()) + (bid, bid, bid, bid, bid, bid, ROLE)) or {}
    cols = db.q(f"SELECT {COLLECTOR_COLS} FROM collectors WHERE business_id=?", (bid,))
    if known is not None:
        measured, reported = known.get("measured") or {}, known.get("reported") or {}
    else:
        measured, reported = db.jload(ds.get("measured"), {}) or {}, db.jload(ds.get("reported"), {}) or {}
    cad = _cadence(cols)
    head = _headline(v, measured, cad, reported, b, requesting=bool(ds.get("requesting")),
                     watch=_watch(b, cols, ds, now), raw=bool(ds.get("raw_files")))
    return v, measured, cad, head


def lane(b: dict) -> dict:
    """The Data lane on the workflow map: SQL only, three queries, no file reads."""
    v, measured, cad, head = _lane_head(b, time.time())
    fields = (measured.get("features") or {}).get("count")
    if fields is None and v:
        fields = v.get("fields")
    numbers = [{"label": "rows", "value": _short((measured.get("history") or {}).get("rows"))},
               {"label": "fields", "value": _short(fields)},
               {"label": "collectors", "value": str(cad["collectors"])}] if (v or measured.get("files")) else []
    return {"id": "data", "title": "Data", "tab": "data", "state": head["state"], "label": head["label"],
            "text": head["text"], "numbers": numbers}


def _data_step(b: dict) -> dict | None:
    if not b.get("started"):
        return None
    try:
        from . import labels
        s = labels.current_step(b)
    except Exception:
        return None
    return {**{k: s[k] for k in ("n", "title", "state", "track", "label", "line")},
            "text": f"{s['step_label']} · {s['title']}: {s['label']}", "tip": f"{s['goal']} — {s['line']}"}



def collecting_scope(b: dict) -> bool:
    from . import flags
    return b.get("status") == "waiting_data" or (flags.data_on(b) and not flags.run_on(b)) or \
        (b.get("stage") == "monitor" and b.get("status") == "running" and flags.run_on(b))


def collecting(b: dict, now: float | None = None, known: dict | None = None) -> dict | None:
    """Whether the business's data collection works, in words (`collecting_words`) — None out of scope (`collecting_scope`)."""
    if not collecting_scope(b):
        return None
    return collecting_words(_lane_head(b, now or time.time(), known)[3], b)


STUCK_NEXT = {
    "failing": "The app asks a robot to repair a collector after 3 failures in a row — the Data tab shows its "
               "output.",
    "unfinished": "Its next run says whether it works again; after 3 failures in a row the app asks a robot to repair "
                  "it — the Data tab shows its output.",
    "held": "The app asks a robot to make it lighter — the Data tab shows its memory use.",
    "overdue": "The Data tab shows each collector's last run and why it is late.",
    "overdue_memory": "It runs by itself once memory is free — the Data tab shows what it waits for.",
    "overdue_held": "The app asks a robot to make it lighter — the Data tab shows its memory use.",
    "overdue_resources": "It runs again once the machine has resources — the Data tab shows the collectors.",
    "stalled": "The source may be quiet, or a collector writes where the app does not measure — the Data tab shows "
               "each collector's last run and output.",
    "blocked": "The robot reported collection blocked — the Data tab says why.",
}
STUCK_SHORT = {"unfinished": "a run did not finish", "held": "held over its memory limit"}
UNSTARTED = ("define", "empty", "none", "not_run")
WAITING_TURN = ("not_run", "restart")
COLLECT_ACTIONS = {
    "store": {"label": "Build another business", "tip": "Start another business while this one collects data — "
                                                        "bring your own market, set one up with your agent, or "
                                                        "deploy one from the Market Store", "to": "store"},
    "data": {"label": "Open the Data tab", "tip": "See what holds the collection up — each collector's last run, "
                                                  "its output and why", "to": "data"},
}


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def collecting_words(head: dict, b: dict) -> dict:
    state, w, cause = head["state"], head.get("word") or "", head.get("cause") or ""
    on = state == "working"
    w2 = w.removeprefix("collecting — ")
    if on and w == "collecting":
        label, short, phrase = "Collecting data — working", "collecting", "data is collected"
        need = ("No usable data yet — collection is working: the collectors run on time and new data arrives. "
                "Launch another market meanwhile?")
        banner = ("Collection is working: the collectors run on time and new data arrives. Meanwhile, consider "
                  "launching another market.")
    elif on:
        label, short, phrase = f"{_cap(w)} — working", w, w
        need = f"No usable data yet — {w}. Launch another market meanwhile?"
        banner = f"{_cap(w)}. Meanwhile, consider launching another market."
    elif state == "attention":
        label, phrase = f"Data collection stuck: {w2}", f"data collection is stuck: {w2}"
        short = STUCK_SHORT.get(cause) or w2.split(" — ")[0]
        need = f"No usable data yet — and data collection is stuck: {w2}."
        banner = f"Data collection is stuck: {w2}. {STUCK_NEXT.get(cause, STUCK_NEXT['overdue'])}"
    elif w.startswith(("not collecting — ", "not collecting yet — ")):
        lead, x = w.split(" — ", 1)
        now_yet = "yet" if lead.endswith("yet") else "now"
        label, short, phrase = _cap(w), lead, f"nothing is collected {now_yet} ({x})"
        need = f"No usable data yet — and nothing is collected {now_yet} ({x})."
        banner = f"{_cap(w)}."
    elif w == "collection paused":
        label, short, phrase = "Data collection paused", "collection paused", "data collection is paused"
        need = "No usable data yet — and data collection is paused: every collector is paused."
        banner = "Data collection is paused: every collector is paused — the Data tab lists them."
    elif w == "no collectors":
        label, short, phrase = "No collectors — nothing collects data", "no collectors", \
            "nothing collects data (no collectors)"
        need = "No usable data yet — and nothing collects data: no collector is set up."
        banner = "Nothing collects data: no collector is set up — ask the robot for more data on the Data tab."
    elif w == "no data yet":
        label, short, phrase = "No data collected yet", "no data yet", "no data is collected yet"
        need = "No usable data yet — and no data is collected yet."
        banner = "No data is collected yet — the Data tab shows the collectors."
    else:
        label, short, phrase = f"Data collection: {w}", w, f"data collection: {w}"
        need = f"No usable data yet — data collection: {w}."
        banner = f"Data collection: {w}."
    waiting = (b or {}).get("status") == "waiting_data"
    return {"on": on, "state": state, "orbit": ("robot" if cause == "robot" else "data") if on else None,
            "label": label, "short": short, "phrase": phrase, "tip": f"Data tab: {head['label']} — {head['text']}",
            "unstarted": cause in UNSTARTED, "waiting_turn": cause in WAITING_TURN,
            "need": need if waiting else None, "banner": banner if waiting else None,
            "action": dict(COLLECT_ACTIONS["store" if on else "data"]) if waiting else None}


def screen(b: dict) -> dict:
    now = time.time()
    ln = lane(b)
    w = collection_watch(b, now)
    measured = _measured(b["id"])
    v = latest_version(b["id"])

    def said(t: dict) -> str:
        why = "; ".join(x for x in (t["rate"]["label"], t["sub"] if t["value"] == "—" else "") if x)
        return f"{t['value']} ({why})" if why else t["value"]
    growth = ""
    if v:
        t = {x["id"]: x for x in _tiles(b["id"], v, None, measured, now, latest=w["latest"], b=b)}
        growth = (f"raw archive {said(t['collected'])}; fit window {t['rows']['value']} rows "
                  f"({t['rows']['rate']['label']})")
    elif (w["latest"] or {}).get("raw_files") is not None:
        t = _collected_tile(_tile_points(b["id"], measured, w["latest"], now), w["latest"], now, b)
        growth = f"raw archive {said(t)}; no P34 tables yet"
    late = sample_late(b, now)
    from . import datatotals
    return {"headline": ln["label"], "text": ln["text"], "growth": growth,
            "overdue": [f"{o['name']}: {o['label']}" for o in w["overdue"].values()],
            "no_new_data_since": _utc(w["stalled"]["since"]) if w["stalled"] else None,
            "sample_late": late["label"] if late else None,
            "sidebar": (collecting(b) or {}).get("label"), "top_bar": datatotals.line_for(b["id"])}


def sample_late(b: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    if (b.get("status") or "") in STOPPED or now - _STARTED < SAMPLE_LATE_S:
        return None
    from . import ops
    if not ops.work_allowed():
        return None
    ts = (db.q1("SELECT MAX(ts) ts FROM data_samples WHERE business_id=?", (b["id"],)) or {}).get("ts")
    if ts and now - float(ts) <= SAMPLE_LATE_S:
        return None
    if not _measured(b["id"]).get("files") and _archive_empty(b):
        return None
    return {"since": float(ts) if ts else None,
            "label": f"the hourly data measurement is late — the newest sample is from {_ago(ts, now)}" if ts else
            "the hourly data measurement is late — no sample yet"}


def _archive_empty(b: dict) -> bool:
    """No file under data/raw/ (a cheap check: stops at the first file — the hourly walk is `_archive`)."""
    if not b.get("folder"):
        return True
    root = pathlib.Path(b["folder"]).joinpath(*RAW_DIR)
    try:
        for _dirpath, _dirs, files in os.walk(root):
            if files:
                return False
    except OSError:
        pass
    return True


def _utc(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).isoformat(timespec="minutes")



def rows_reported(out: str | None) -> int | None:
    """The rows a collector run says it added: its output's LAST `HCB_ROWS=<n>` line, None when there is none."""
    found = ROWS_LINE.findall(out or "")
    return int(found[-1]) if found else None


def collector_ran(b: dict, row: dict, code: int, out: str, seconds: float) -> None:
    """One collector run, as the scheduler ended it (scheduler_scripts._run): its exit, its time, the rows it reported."""
    try:
        db.insert("collector_samples", {"business_id": b["id"], "collector_id": row.get("id"),
                                        "name": str(row.get("name") or "")[:200], "ts": time.time(), "exit": code,
                                        "seconds": round(float(seconds), 2), "rows": rows_reported(out)})
    except Exception as e:
        _error(b.get("id"), f"recording a collector's run failed: {type(e).__name__}: {e}"[:600])


VOLUME_DAYS = 14
VOLUME_LABELS = {"volume": "Rows/day", "volume_tip": "The rows each collector says its runs added. " + ROWS_HOW}
NOT_SAID = "not reported — the collector does not print HCB_ROWS=<rows added>"
NO_RUN_YET = "no run recorded yet"


def _volume_none(runs_week: int, said: int, runs: int, last_at: float | None, recorded: float | None,
                 now: float) -> dict:
    if runs_week:
        return {"label": NOT_SAID,
                "tip": f"None of its {_plural(runs_week, 'run')} of the last 7 days printed an HCB_ROWS line"
                       + (f" ({said} of its {_plural(runs, 'run')} in {VOLUME_DAYS} days did)" if said else "")
                       + ". " + ROWS_HOW}
    last = max((float(x) for x in (last_at, recorded) if x), default=None)
    if not last:
        return {"label": NO_RUN_YET, "tip": "It has not run yet. " + ROWS_HOW}
    if now - last >= 7 * 86400:
        return {"label": "no run in 7 days", "tip": f"It last ran {_ago(last, now)}. " + ROWS_HOW}
    return {"label": NO_RUN_YET,
            "tip": f"It last ran {_ago(last, now)}, " + ("before the app recorded each run" if not recorded else
                                                          "and that run was not recorded")
                   + " — its next run is the first one counted. " + ROWS_HOW}


def collector_volume(bid: str, cols: list | None = None, now: float | None = None) -> dict[Any, dict]:
    now = now or time.time()
    lo = now - VOLUME_DAYS * 86400
    wk = now - 7 * 86400
    rows = db.q("SELECT collector_id, CAST((ts - ?) / 86400 AS INTEGER) day, SUM(rows) n, COUNT(rows) said, "
                "COUNT(*) runs, MIN(CASE WHEN rows IS NOT NULL THEN ts END) first, MAX(ts) last, "
                "SUM(CASE WHEN ts >= ? THEN rows END) day1, SUM(CASE WHEN ts >= ? THEN rows END) week, "
                "COUNT(CASE WHEN ts >= ? THEN rows END) said_week, COUNT(CASE WHEN ts >= ? THEN 1 END) runs_week "
                "FROM collector_samples WHERE business_id=? AND ts>=? GROUP BY collector_id, day",
                (lo, now - 86400, wk, wk, wk, bid, lo))
    by: dict[Any, list[dict]] = {}
    for r in rows:
        by.setdefault(r["collector_id"], []).append(r)
    last_at = {c["id"]: c.get("last_at") for c in cols or [] if isinstance(c, dict)}
    out = {}
    for cid, days in by.items():
        runs, said = sum(d["runs"] for d in days), sum(d["said"] for d in days)
        if not sum(d["said_week"] for d in days):
            out[cid] = {"rows_24h": None, "per_day_7d": None, "series": [],
                        **_volume_none(sum(d["runs_week"] for d in days), said, runs, last_at.get(cid),
                                       max(float(d["last"]) for d in days), now)}
            continue
        per = {int(d["day"]): int(d["n"] or 0) for d in days}
        series = [[round(lo + i * 86400, 1), per.get(i, 0)] for i in range(VOLUME_DAYS)]
        first = max(now - 7 * 86400, min(float(d["first"]) for d in days if d["first"] is not None))
        week = sum(int(d["week"] or 0) for d in days)
        span = max(1.0, (now - first) / 86400)
        pd = week / span
        day1 = sum(int(d["day1"] or 0) for d in days)
        label = (f"no rows in {_span(span * 86400)}" if not week else
                 f"{_per_day(_amount(pd), 'rows')} · {_short(day1)} in 24 h")
        out[cid] = {"rows_24h": day1, "per_day_7d": round(pd, 2), "series": series, "label": label,
                    "tip": f"Rows its runs reported adding (HCB_ROWS), per day over the last {_span(span * 86400)}: "
                           f"{said} of its {_plural(runs, 'run')} in {VOLUME_DAYS} days said."}
    for c in cols or []:
        cid = c["id"] if isinstance(c, dict) else c
        if cid not in out:
            out[cid] = {"rows_24h": None, "per_day_7d": None, "series": [],
                        **_volume_none(0, 0, 0, last_at.get(cid), None, now)}
    return out



QUIET_BASE_S = 7 * 86400
QUIET_BASE_RUNS = 2
QUIET_FOR_S = 86400
QUIET_PERIODS = 3
QUIET_GAP_FACTOR = 2
QUIET_RUNS = 3
QUIET_LOOKBACK_S = QUIET_BASE_S + 7 * 86400


def quiet_collectors(bid: str, now: float | None = None) -> list[dict]:
    now = float(now or time.time())
    cols = db.q("SELECT id, name, every_minutes FROM collectors WHERE business_id=? AND status='active' AND "
                "every_minutes > 0 ORDER BY id", (bid,))
    if not cols:
        return []
    runs: dict[Any, list[dict]] = {}
    for r in db.q("SELECT collector_id, ts, exit, rows FROM collector_samples WHERE business_id=? AND ts>=? "
                  "ORDER BY ts", (bid, now - QUIET_LOOKBACK_S)):
        if r["exit"] in (0, None):
            runs.setdefault(r["collector_id"], []).append(r)
    out = []
    for c in cols:
        rs = runs.get(c["id"]) or []
        if not rs or rs[-1]["rows"] is None or int(rs[-1]["rows"]) != 0:
            continue
        i = max((k for k, r in enumerate(rs) if r["rows"] is not None and int(r["rows"]) > 0), default=None)
        if i is None:
            continue
        zeros = [r for r in rs[i + 1:] if r["rows"] is not None]
        n = len(zeros)
        if n < QUIET_RUNS:
            continue
        since, last = float(zeros[0]["ts"]), float(rs[i]["ts"])
        base = [r for r in rs[:i + 1] if r["rows"] is not None and int(r["rows"]) > 0
                and float(r["ts"]) >= since - QUIET_BASE_S]
        if len(base) < QUIET_BASE_RUNS:
            continue
        gap = max((float(b["ts"]) - float(a["ts"]) for a, b in zip(base, base[1:])), default=0.0)
        if now - last < max(QUIET_FOR_S, QUIET_PERIODS * float(c["every_minutes"]) * 60, QUIET_GAP_FACTOR * gap):
            continue
        rows = sum(int(r["rows"]) for r in base)
        days = max(1.0, (since - float(base[0]["ts"])) / 86400)
        pd = rows / days
        out.append({"id": c["id"], "name": c["name"], "every_minutes": float(c["every_minutes"]), "since": since,
                    "runs": n, "last_rows_at": last, "base_rows": rows, "base_days": round(days, 1),
                    "per_day": round(pd, 1),
                    "words": QUIET_WORDS.format(name=c["name"], last=_utc_words(last), runs=_plural(n, "run"),
                                                every=_minutes(c["every_minutes"]), rows=f"{rows:,}",
                                                days=_span(days * 86400), per_day=_per_day(_amount(pd), "rows"))})
    out.sort(key=lambda q: q["last_rows_at"])
    return out


QUIET_WORDS = ("`{name}` has added no row since {last}: each of its {runs} since (every {every}) ended well and "
               "reported 0 rows, where its runs before reported {rows} rows in {days} ({per_day})")


def _utc_words(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))



def request_prompt(text: str) -> str:
    from . import prompts
    quoted = "\n".join(f"> {ln}".rstrip() for ln in text.strip().splitlines())
    return f"""{prompts.read_first("memory/MEMORY.md", "skills/p34-contract.md", "skills/features.md")}

The member asks for MORE DATA OR FEATURES for this business, in their own words:
{quoted}

1. Plan before you build: add to `research/data-requests.md` (newest first) what the member asked, the ways it
   could be done (new sources, deeper history, joins on the same key, figures of the outside market) and
   which you chose and why. A choice that costs money or needs an account → `hcb ask` with options; do what
   you can meanwhile.
2. Test new columns first with `hcb p34 columns test FILE` (not available: go on without it) and write their notes in
   `research/column_definitions.json`.
   Build it into the collectors (`collectors/`; `hcb collector add` for anything that must run on a schedule),
   so every future menu carries it, and rebuild the P34 tables in `data/`. Keep the P34 contract: a feature
   exists for historical AND current rows, is numeric and knowable at decision time (no leakage); `key`, `T`,
   `menu` and `qty` keep their meaning; unknown profit stays blank, never 0.
3. `hcb p34 validate` until it says ok (warnings are allowed; read them).
4. `hcb data version --note "what changed and why"` — the app records a version by itself when columns change;
   your note tells the member what the new version means.
5. `hcb status data --file research/status.json` with the new counts (features, rows, sources).
6. Do not change the business description or any trade. If the request cannot be done at all, end with
   `hcb blocked --reason cant --explain "…"` in words the member can act on.

End with `hcb done --summary "…"` (what you added: sources, columns, rows) or `hcb blocked …`."""


def request(b: dict, text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise HTTPException(422, {"errors": [TEXT_REQUIRED]})
    from . import orchestrator
    first = text.splitlines()[0]
    title = "Data request: " + (first if len(first) <= 60 else first[:59].rstrip() + "…")
    with _request_lock:
        refusal = _request_refusal(b)
        if refusal:
            raise Refused(refusal)
        rid = orchestrator.queue_subtask(b, ROLE, title, request_prompt(text[:REQUEST_MAX]), member=True)
    if not rid:
        raise Refused(BUSY)
    events.system(b["id"], f"data request sent to a robot: “{text[:300]}”")
    events.state(b["id"], "datastream")
    return rid



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _text_errors(body: Any, field: str, limit: int, *, required: str, strict: bool = True) -> list[str]:
    """Every problem with a one-field body at once (unknown fields only for the member's routes)."""
    if not isinstance(body, dict):
        return ["the body must be a JSON object"]
    errs = [f"unknown field {k!r} (allowed: {field})" for k in body if k != field] if strict else []
    v = body.get(field)
    if v is not None and not isinstance(v, str):
        errs.append(f"{field}: text, not {type(v).__name__}")
    elif not (v or "").strip():
        errs.append(required)
    elif len(v.strip()) > limit:
        errs.append(f"{field}: at most {limit:,} characters (got {len(v.strip()):,})")
    return errs


@router.get("/api/businesses/{bid}/datastream")
def get_datastream(bid: str, days: str | None = None):
    b = _biz(bid)
    return metrics(b, _days(days))


@router.post("/api/businesses/{bid}/data/versions")
def post_version(bid: str, body: Any = Body(default={})):
    b = _biz(bid)
    errs = _text_errors(body, "note", NOTE_MAX, required=NOTE_REQUIRED)
    if errs:
        raise HTTPException(422, {"errors": errs})
    try:
        out = mark_version(b, by="member", note=body["note"])
    except NoData as e:
        raise HTTPException(409, str(e)[:1].upper() + str(e)[1:] + ".")
    return {"ok": True, **out}


@router.post("/api/businesses/{bid}/data/request")
def post_request(bid: str, body: Any = Body(default={})):
    b = _biz(bid)
    errs = _text_errors(body, "text", REQUEST_MAX, required=TEXT_REQUIRED)
    if errs:
        raise HTTPException(422, {"errors": errs})
    return {"ok": True, "run_id": request(b, body["text"])}


def register_agent_commands() -> None:
    """The robots' `hcb data version --note N` (handler data_version → {ok, stored, version, data_version})."""
    from .agent_api import Bad, _b, handler

    @handler("data_versions")
    def data_versions(ctx, body):
        b = _b(ctx)
        n = (body or {}).get("n", 10) if isinstance(body, dict) else 10
        n = 10 if n is None else n
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= VERSIONS_LISTED_MAX:
            raise Bad(f"n: a whole number from 1 to {VERSIONS_LISTED_MAX}")
        rows = [_load(r) for r in db.q("SELECT * FROM data_versions WHERE business_id=? ORDER BY version DESC LIMIT ?",
                                       (b["id"], n))]
        keys = ("version", "created_at", "created_by", "reason", "note", "fields", "rows_total", "tables", "features",
                "parent", "fingerprint")
        return {"ok": True, "versions": [{**{k: v.get(k) for k in keys}, "current": i == 0} for i, v in enumerate(rows)],
                "note": None if rows else "no data version yet: `hcb data version --note …` records the first"}

    @handler("data_version")
    def data_version(ctx, body):
        b = _b(ctx)
        errs = _text_errors(body, "note", NOTE_MAX, required=NOTE_REQUIRED, strict=False)
        if errs:
            raise Bad(errs)
        try:
            out = mark_version(b, by="robot", note=body["note"], run_id=ctx.get("run_id"))
        except NoData as e:
            raise Bad(str(e))
        return {"ok": True, **out}
