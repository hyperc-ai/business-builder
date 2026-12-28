from __future__ import annotations

import collections
import datetime as dt
import math
import os
import pathlib
import stat
import tempfile
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events, heap, p34
from . import workflow_schema

router = APIRouter()

OFFERS_FILE = ".offers.parquet"
KEEP_COLS = ("qty", "unit_cost", "unit_price", "unit_fee")
ROWS_MAX = 2_000_000
PAGE_MAX = 200
PAGE_DEFAULT = 50
TABLES_KEPT = 6
TABLES_BYTES_KEPT = 64 * 2 ** 20
ORDERS_KEPT = 16
ORDERS_BYTES_KEPT = 4 * 2 ** 20
PRED_KEPT = 8
PRED_ROWS_KEPT = 400_000
CATALOG_KEYS_KEPT = 20_000
SEARCHES_KEPT = 16
FAILED_RETRY_S = 5 * 60
FAILED_RETRY_MAX_S = 2 * 3600
TITLE_MAX = 200
NOT_KEPT_AFTER_S = 30 * 60
SORTS = ("profit", "qty", "key", "cost")
ARRAY_BATCH = 65536

WORDS = {
    "label": "What was on this menu",
    "tip": ("Every offer of this menu — one row per deal, with its quantity options — and what P34 predicted for it "
            "in the menu's latest finished fit (“-” when it made no prediction)."),
    "summary_closed": "Show every offer of this menu",
    "summary_open": "Hide the offers",
    "snapshot": "The offers as they were when the menu was ready — {offers} offers, {rows} rows, kept {when}",
    "snapshot_before": ("The offers kept before the menu was stepped back ({when}) — it is being assembled again; "
                        "{offers} offers"),
    "changed_after": " · the robot's file changed after the fit was sent: these are the offers P34 was sent",
    "live": "The current menu file (data/current_menu) — {rows} rows; the app keeps its own copy once the menu is ready",
    "assembling": "Being assembled — the file may still change",
    "live_big": ("Read from the current menu file while the menu is open — too big to keep ({rows} rows); a past "
                 "menu this big shows only the offers P34 returned"),
    "fit": "The full menu was not kept for menus before {date} — these are the {n} offers P34 returned",
    "fit_nodate": "The full menu was not kept for this menu — these are the {n} offers P34 returned",
    "fit_big": "The full menu was too big to keep ({rows} rows) — these are the {n} offers P34 returned",
    "fit_trimmed": ("The full menu is kept for the newest 60 menus only — these are the {n} offers P34 returned"),
    "fit_changed": "The kept copy was changed — not shown; these are the {n} offers P34 returned",
    "fit_missed": ("The menu's file changed after its fit was sent, before the app kept a copy — these are the {n} "
                   "offers P34 returned"),
    "live_missed": ("The current menu file (data/current_menu) — it changed after this menu's fit was sent, so these "
                    "may not be the offers P34 was sent (the app keeps no copy of a later file)"),
    "fit_lines": " and the lines of its portfolio",
    "unreadable": "The current menu file cannot be read just now (it may be being rewritten) — try again in a moment",
    "not_kept_yet": "The current menu file (data/current_menu) — the app keeps its own copy within minutes",
    "skipped_open": "The current menu file (data/current_menu) — too big to keep ({rows} rows)",
    "capped": "The first {n} offers are shown (the file has more)",
    "predicted": "{n} of {offers} offers have a prediction from {attempt}",
    "predicted_none": "No finished fit of this menu yet — every prediction is “-”",
    "predicted_none_back": ("No finished fit of these offers yet — the menu was stepped back after its earlier fit, "
                            "whose predictions were for the offers it had then; every prediction is “-”"),
    "predicted_none_other": ("No finished fit of these offers yet — the menu's finished fits were sent another "
                             "version of its file; every prediction is “-”"),
    "found": "{total} of {offers} offers match “{q}”",
    "none": {"label": "Nothing was kept of this menu's offers",
             "text": ("It closed before the app kept a copy, and no fit of it ended — the robot's notes and "
                      "MENU.md in its folder say what it held.")},
    "none_open": {"label": "No current menu yet",
                  "text": "The robot writes data/current_menu.* while it assembles the menu; its offers show here."},
    "not_fetched": {"label": "This menu's offers are not fetched yet",
                    "text": ("data/current_menu was last written {ago}, before this menu opened — it still holds the "
                             "offers of before (the previous menu's). The robot rewrites it while it fetches; this "
                             "menu's offers show here then.")},
    "not_fetched_line": "This menu's offers are not fetched yet — data/current_menu was written before it opened",
    "none_json": {"label": "The current menu is a JSON file",
                  "text": "The app shows the offers of parquet and CSV menus (data/current_menu.parquet or .csv)."},
    "no_match": {"label": "No offer matches", "text": "Try another part of a key or a title."},
    "no_prediction": "-",
    "no_prediction_tip": ("P34 made no prediction for this offer: no fit of this menu has finished, or P34 left the "
                          "offer out of its answer (do not trade)"),
    "unknown": "—",
    "unknown_tip": "Not known for a menu whose full offers were not kept",
    "held": "held",
    "columns": {"offer": "Offer", "link": "Link", "options": "Options", "cost": "Unit cost", "price": "Unit price",
                "pred_qty": "Predicted qty", "pred_profit": "Predicted profit", "held": "Held",
                "portfolio": "In portfolio"},
    "column_tips": {
        "offer": "The offer's title (from the unit catalogue) over its key",
        "link": "The offer on the market, when the catalogue has a link",
        "options": "Its quantity options (rows of the menu) and their range",
        "cost": "Unit cost of the offer (its lowest–highest when its options differ)",
        "price": "Unit price of the offer (its lowest–highest when its options differ)",
        "pred_qty": "The quantity P34 chose in the fit (0: do not trade)",
        "pred_profit": "The profit P34 predicted at that quantity",
        "held": "Already held: left out of the cart",
        "portfolio": "In one of this menu's portfolios, at the size in use"},
    "sorts": [{"id": "profit", "label": "Predicted profit"}, {"id": "qty", "label": "Predicted qty"},
              {"id": "key", "label": "Key"}, {"id": "cost", "label": "Unit cost"}],
    "sort_label": "Sort by",
    "attempt_label": "Predictions of",
    "search": {"placeholder": "Search a key or a title…", "tip": "Show only the offers whose key or title contains it"},
    "pager": {"prev": "‹ Prev", "next": "Next ›", "prev_tip": "The previous page of offers",
              "next_tip": "The next page of offers", "range": "{a}–{b} of {n}"},
    "link": "link ↗",
    "link_tip": "Open this offer on the market (a new tab)",
    "key_tip": ("Every row the robot collected for this key — the unit catalogue, the current menu, the history and "
                "the sales tape"),
    "in_portfolio": "#{tid} · qty {qty}",
    "in_portfolio_tip": "Portfolio #{tid} ({status}): {qty} in the {what}",
    "size_words": {"size": "size you chose", "full": "proposed portfolio"},
    "left_out": "#{tid} · left out",
    "left_out_tip": "Portfolio #{tid} ({status}): proposed ({qty}), left out of the size you chose",
}
SKIPPED_TOO_BIG = "too big to keep ({rows} rows)"



def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _qty(v: Any) -> Any:
    f = _num(v)
    if f is None:
        return None
    return int(f) if f == int(f) else round(f, 6)


def _short_count(n: Any) -> str:
    return f"{int(n or 0):,}"


def _day(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%-d %b %Y")


def _ago(ts: Any, now: float | None = None) -> str:
    from .datastream import _ago as ago
    return ago(ts, now or time.time())


def _range(a: Any, b: Any) -> str | None:
    a, b = _qty(a), _qty(b)
    if a is None and b is None:
        return None
    if a is None or b is None or a == b:
        return f"{a if a is not None else b:,}" if isinstance(a if a is not None else b, int) else str(a or b)
    return f"{a:,}–{b:,}" if isinstance(a, int) and isinstance(b, int) else f"{a}–{b}"


def _text_col(col: Any):
    """Keys as text (pyarrow): a number key compares as its text, as ledger._scan_menu does."""
    import pyarrow as pa
    import pyarrow.compute as pc
    if isinstance(col, pa.ChunkedArray):
        col = col.combine_chunks()
    if pa.types.is_dictionary(col.type):
        col = col.dictionary_decode()
    if pa.types.is_string(col.type):
        return col
    if pa.types.is_large_string(col.type):
        return pc.cast(col, pa.string())
    if pa.types.is_floating(col.type):
        import pandas as pd
        s = col.to_pandas()
        return pa.array([None if v != v else (str(int(v)) if float(v).is_integer() else str(v)) for v in s],
                        type=pa.string())
    return pc.cast(col, pa.string())


def _float_col(col: Any):
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    if isinstance(col, (pd.Series, list)):
        return pa.array(pd.to_numeric(pd.Series(col), errors="coerce").astype("float64"), type=pa.float64(),
                        from_pandas=True)
    if isinstance(col, pa.ChunkedArray):
        col = col.combine_chunks()
    if pa.types.is_dictionary(col.type):
        col = col.dictionary_decode()
    if pa.types.is_integer(col.type) or pa.types.is_floating(col.type) or pa.types.is_decimal(col.type) \
            or pa.types.is_boolean(col.type):
        return pc.cast(col, pa.float64(), safe=False)
    return pa.array(pd.to_numeric(col.to_pandas(), errors="coerce").astype("float64"), type=pa.float64(),
                    from_pandas=True)


def _sig_of(path: pathlib.Path | None) -> list | None:
    s = p34.file_sig(path)
    return [path.name, s[1], s[2]] if s else None



class OfferKeeper:
    """Writes the batches the exclusions pass reads into a temporary parquet file of the menu's folder: key (text) and whichever of qty / unit_cost / unit_price it reads (float)."""

    def __init__(self, folder: pathlib.Path):
        self.dir = folder
        self.tmp: str | None = None
        self.writer: Any = None
        self.schema: Any = None
        self.cols: list[str] = []
        self.rows = 0
        self.failed: str | None = None
        self.too_big = False
        self.started = False

    def start(self, cols: list[str]) -> None:
        self.discard()
        self.started, self.rows, self.failed, self.too_big = True, 0, None, False
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
            self.cols = [c for c in KEEP_COLS if c in (cols or ())]
            self.schema = pa.schema([("key", pa.string()), *[(c, pa.float64()) for c in self.cols]])
            fd, self.tmp = tempfile.mkstemp(dir=self.dir, prefix=".offers.", suffix=".tmp")
            os.close(fd)
            self.writer = pq.ParquetWriter(self.tmp, self.schema)
        except Exception as e:
            self.failed = str(e)[:200] or type(e).__name__
            self._close()

    def batch(self, keys: Any, cols: dict) -> None:
        if self.writer is None or self.failed or self.too_big:
            return
        try:
            import pandas as pd
            import pyarrow as pa
            n = len(keys)
            if self.rows + n > ROWS_MAX:
                self.too_big = True
                self._close()
                return
            k = pa.array(pd.Series(keys).astype(str), type=pa.string()) if isinstance(keys, pd.Series) \
                else _text_col(keys)
            arrays = [k] + [_float_col(cols[c]) for c in self.cols]
            self.writer.write_table(pa.Table.from_arrays(arrays, schema=self.schema))
            self.rows += n
        except Exception as e:
            self.failed = str(e)[:200] or type(e).__name__
            self._close()

    def _close(self) -> None:
        w, self.writer = self.writer, None
        if w is not None:
            try:
                w.close()
            except Exception:
                pass

    def ok(self) -> bool:
        return self.started and self.tmp is not None and not self.failed and not self.too_big

    def commit(self, target: pathlib.Path) -> None:
        self._close()
        os.chmod(self.tmp, 0o644)
        os.replace(self.tmp, target)
        self.tmp = None

    def discard(self) -> None:
        self._close()
        if self.tmp:
            pathlib.Path(self.tmp).unlink(missing_ok=True)
            self.tmp = None


def _content(m: dict) -> dict:
    c = (m.get("meta") or {}).get("content")
    return c if isinstance(c, dict) else {}


def _period(m: dict, at: float) -> tuple[float, float | None]:
    """The assembly of the menu that time `at` belongs to: (since the step back before it — 0 for the menu's first —, until the step back after it or None)."""
    steps = sorted(t for t in (_num(x.get("at")) if isinstance(x, dict) else None
                               for x in (m.get("meta") or {}).get("steps") or []) if t is not None)
    return max((t for t in steps if t <= at), default=0.0), min((t for t in steps if t > at), default=None)


SENT = ("fitting", "fitted", "proposed")


def _mine(m: dict, content: dict) -> bool:
    """The record belongs to the menu's assembly now: it was made since the menu was (last) made ready — a menu made ready again after a step back is a new assembly, never bound by the old record."""
    if not content:
        return False
    ready = _num(m.get("ready_at"))
    return ready is None or ready <= (_num(content.get("at")) or 0.0)


def _sent_at(m: dict, *, any_fit: bool = False) -> float | None:
    since, _until = _period(m, time.time())
    order = "submitted_at DESC" if any_fit else "(status = 'done') DESC, submitted_at DESC"
    r = db.q1(f"SELECT submitted_at at FROM fits WHERE menu_id=? AND submitted_at >= ? ORDER BY {order} LIMIT 1",
              (m["id"], since))
    return _num((r or {}).get("at"))


def _retry_due(content: dict, now: float) -> bool:
    """A copy whose write failed (a full disk): tried again for the same file after FAILED_RETRY_S, doubling."""
    tries = max(1, int(_num(content.get("tries")) or 1))
    wait = min(FAILED_RETRY_S * 2 ** min(tries - 1, 16), FAILED_RETRY_MAX_S)
    return now - (_num(content.get("at")) or 0.0) >= wait


def _plan(m: dict, content: dict, sig: list, now: float) -> str:
    mine = _mine(m, content)
    kept = mine and bool(content.get("file") or content.get("skipped"))
    held = kept or (mine and bool(content.get("missed")))
    same = mine and content.get("source_sig") == sig
    sent_at = _sent_at(m)
    if sent_at is None and m.get("status") in SENT:
        return ("none" if same else "frozen") if held else "take"
    if sent_at is not None and sig[1] / 1e9 > sent_at:
        return ("none" if same else "frozen") if held else "missed"
    if kept and same:
        return "none"
    if same and content.get("failed"):
        return "take" if _retry_due(content, now) else "none"
    return "take"


def _frozen(m: dict, content: dict) -> bool:
    if not _mine(m, content) or not (content.get("file") or content.get("skipped") or content.get("missed")):
        return False
    return _sent_at(m) is not None or m.get("status") in SENT


def _changed_at(sig: list | None, now: float) -> float:
    try:
        return min(now, float(sig[1]) / 1e9) if sig else now
    except (TypeError, ValueError, IndexError):
        return now


def _missed(sig: list, now: float) -> dict:
    return {"missed": True, "source_sig": sig, "changed_after": True, "changed_at": now, "at": now}


def _set_content(mid: str, content: dict) -> None:
    db.x("UPDATE menus SET meta=json_set(COALESCE(meta,'{}'), '$.content', json(?)), updated_at=? WHERE id=?",
         (db.jdump(content), time.time(), mid))


def _source_file(b: dict) -> pathlib.Path | None:
    path = p34.table_path(b["folder"], "current_menu") if b.get("folder") else None
    return path if path is not None and path.suffix in (".parquet", ".csv") else None


def _decide(b: dict, m: dict) -> tuple[pathlib.Path | None, list | None]:
    from . import menus
    if not m or m.get("status") not in menus.OPEN or m.get("ready_at") is None:
        return None, None
    path = _source_file(b)
    sig = _sig_of(path)
    if sig is None:
        return None, None
    content = _content(m)
    now = time.time()
    plan = _plan(m, content, sig, now)
    if plan == "frozen":
        if not content.get("changed_after"):
            _set_content(m["id"], {**content, "changed_after": True, "changed_at": _changed_at(sig, now)})
        return None, None
    if plan == "missed":
        _set_content(m["id"], _missed(sig, now))
        return None, None
    return (path, sig) if plan == "take" else (None, None)


def offers_due(b: dict, m: dict | None) -> bool:
    """refresh_exclusions (business_tick, every 5 minutes): the open ready menu's file changed since its copy was taken and the copy is not frozen — the next pass takes it again."""
    try:
        return _decide(b, m)[0] is not None if m else False
    except Exception:
        return False


def _menu_dir(b: dict, m: dict) -> pathlib.Path | None:
    """The menu's folder for a copy: a real folder (never a symbolic link) inside the business folder, created when missing under a real menu_runs/."""
    from . import menus
    if not b.get("folder") or not m.get("folder"):
        return None
    base = pathlib.Path(b["folder"])
    runs = base / menus.RUNS_DIR
    d = base / m["folder"]
    if runs.is_symlink() or d.is_symlink() or d.parent != runs:
        return None
    if not d.exists() and runs.is_dir():
        try:
            d.mkdir(exist_ok=True)
        except OSError:
            return None
    safe = menus._safe_dir(b, m)
    return safe if safe is not None and not d.is_symlink() else None


def keeper_for(b: dict, m: dict | None) -> OfferKeeper | None:
    """The keeper for this pass of the exclusions, or None (nothing to keep now)."""
    try:
        path, _sig = _decide(b, m)
        if path is None:
            return None
        d = _menu_dir(b, m)
        if d is None or (d / OFFERS_FILE).is_symlink():
            return None
        k = OfferKeeper(d)
        k.source_sig = _sig
        return k
    except Exception as e:
        events.emit("error", f"the menu's offers could not be kept: {e}", business_id=b.get("id"))
        return None


def keep(b: dict, m: dict, k: OfferKeeper, res: dict) -> str:
    """After the pass: keep the copy (or record why not)."""
    from . import ledger, menus
    try:
        if res.get("error") or not k.started:
            return "unread"
        cur = menus.get(m["id"])
        if not cur or cur["status"] not in menus.OPEN or cur["ready_at"] is None:
            return "closed"
        content = _content(cur)
        now = time.time()
        src = getattr(k, "source_sig", None)
        plan = _plan(cur, content, src, now) if src else "take"
        if plan == "frozen":
            if not content.get("changed_after"):
                _set_content(cur["id"], {**content, "changed_after": True, "changed_at": _changed_at(src, now)})
            return "frozen"
        if plan == "missed":
            _set_content(cur["id"], _missed(src, now))
            return "missed"
        rows = res.get("rows")
        if k.too_big or res.get("keys") is None or (rows or 0) > ROWS_MAX \
                or (res.get("keys") or 0) > ledger.KEYS_MAX:
            _set_content(cur["id"], {"skipped": SKIPPED_TOO_BIG.format(rows=f"{int(rows or 0):,}"),
                                     "source_sig": src, "rows": rows, "at": now})
            return "skipped"
        if not k.ok():
            again = _mine(cur, content) and content.get("failed") and content.get("source_sig") == src
            _set_content(cur["id"], {"failed": (k.failed or "not written")[:200], "source_sig": src, "rows": rows,
                                     "at": now, "tries": (int(_num(content.get("tries")) or 1) + 1) if again else 1})
            events.emit("error", f"menu #{cur['seq']}'s offers were not kept: {k.failed}", business_id=b["id"])
            return "failed"
        target = k.dir / OFFERS_FILE
        if k.dir.is_symlink() or target.is_symlink():
            return "refused"
        k.commit(target)
        st = os.stat(target, follow_symlinks=False)
        kept = {"file": OFFERS_FILE, "sig": [st.st_mtime_ns, st.st_size], "source_sig": src,
                "rows": int(rows or k.rows), "keys": res.get("keys"), "columns": ["key", *k.cols], "at": now}
        if src and _sent_at(cur, any_fit=True) is not None:
            kept["fits_from"] = src[1] / 1e9
        try:
            from . import line_view
            mem = line_view.snapshot(b, k.dir, rows=int(rows or k.rows))
        except Exception:
            mem = None
        if mem:
            kept["members"] = mem
        _set_content(cur["id"], kept)
        return "kept"
    except Exception as e:
        events.emit("error", f"the menu's offers could not be kept: {e}", business_id=b.get("id"))
        return "failed"
    finally:
        k.discard()



_lock = threading.Lock()
_read_lock = threading.Lock()
_tables: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()
_orders: "collections.OrderedDict[tuple, Any]" = collections.OrderedDict()
_preds: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
_searches: "collections.OrderedDict[tuple, Any]" = collections.OrderedDict()


def _cache_get(cache: collections.OrderedDict, key: Any) -> Any:
    with _lock:
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
        return hit


def _cache_put(cache: collections.OrderedDict, key: Any, value: Any, most: int, *, size: Any = None,
               budget: int | None = None) -> None:
    """Into the LRU: at most `most` entries and, with `size` (entry → its bytes or rows), `budget` between them — the newest entry is always kept."""
    with _lock:
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > 1 and (len(cache) > most or (size is not None and budget is not None
                                                        and sum(size(v) for v in cache.values()) > budget)):
            cache.popitem(last=False)


def _frame_bytes(frame: Any) -> int:
    try:
        return int(frame.memory_usage(index=True, deep=True).sum()) + 4 * len(frame)
    except Exception:
        return 256 * len(frame)


def _fold(acc: list, keys: Any, cols: dict) -> None:
    """One batch into the per-key table (ledger.KeyTable — never the table so far concatenated with the batch and grouped again): rows (options), qty min/max, unit_cost min/max, unit_price min/max."""
    import pandas as pd
    from .ledger import KeyTable
    frame = {"key": pd.Series(keys).astype(str).reset_index(drop=True)}
    for c, name in (("qty", "q"), ("unit_cost", "c"), ("unit_price", "p")):
        if c in cols:
            frame[name] = pd.to_numeric(pd.Series(cols[c]).reset_index(drop=True), errors="coerce").astype(float)
    df = pd.DataFrame(frame)
    df = df[df["key"].notna() & (df["key"] != "") & (df["key"] != "None") & (df["key"] != "nan")]
    agg = {"n": ("key", "size")}
    for name in ("q", "c", "p"):
        if name in df.columns:
            agg[f"{name}min"] = (name, "min")
            agg[f"{name}max"] = (name, "max")
    g = df.groupby("key", sort=False).agg(**agg)
    if acc[0] is None:
        acc[0] = KeyTable({c: ("sum" if c == "n" else "min" if c.endswith("min") else "max") for c in g.columns})
    acc[0].add(g)


def _read_table(path: pathlib.Path, fh: Any = None) -> dict:
    """{frame (index: key; n, qmin, qmax, cmin, cmax, pmin, pmax), rows, capped} of a menu file — its key and value columns in batches (never the whole table); at most ledger.KEYS_MAX keys."""
    from .ledger import KEYS_MAX
    import pandas as pd
    acc: list = [None]
    rows, capped = 0, False
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(fh if fh is not None else path, pre_buffer=False)
        names = pf.schema_arrow.names
        if "key" not in names:
            return {"frame": pd.DataFrame(), "rows": pf.metadata.num_rows, "capped": False}
        vcols = [c for c in KEEP_COLS if c in names]
        for batch in pf.iter_batches(columns=["key", *vcols], batch_size=ARRAY_BATCH):
            col = _text_col(batch.column(batch.schema.get_field_index("key")))
            rows += len(col)
            _fold(acc, col.to_pandas(), {c: batch.column(batch.schema.get_field_index(c)).to_pandas() for c in vcols})
            if len(acc[0]) > KEYS_MAX:
                capped = True
                break
    elif path.suffix == ".csv":
        header = pd.read_csv(path, nrows=0).columns
        if "key" not in header:
            return {"frame": pd.DataFrame(), "rows": None, "capped": False}
        vcols = [c for c in KEEP_COLS if c in header]
        for chunk in pd.read_csv(path, usecols=["key", *vcols], dtype=str, chunksize=ARRAY_BATCH, na_filter=False):
            rows += len(chunk)
            _fold(acc, chunk["key"], {c: chunk[c] for c in vcols})
            if len(acc[0]) > KEYS_MAX:
                capped = True
                break
    else:
        raise ValueError("not a parquet or CSV menu")
    frame = acc[0].frame() if acc[0] is not None else pd.DataFrame()
    acc[0] = None
    if capped:
        frame = frame.iloc[:KEYS_MAX]
    return {"frame": frame, "rows": rows, "capped": capped}


def offer_table(path: pathlib.Path, sig: Any, *, fh: Any = None) -> dict:
    """The per-key table of a menu file, cached per (path, signature)."""
    key = (str(path), tuple(sig) if isinstance(sig, (list, tuple)) else sig)
    hit = _cache_get(_tables, key)
    if hit is not None:
        return hit
    with _read_lock:
        hit = _cache_get(_tables, key)
        if hit is not None:
            return hit
        t = _read_table(path, fh)
        t["id"] = key
        t["bytes"] = _frame_bytes(t["frame"])
        _cache_put(_tables, key, t, TABLES_KEPT, size=lambda v: v.get("bytes", 0), budget=TABLES_BYTES_KEPT)
    if (t["rows"] or 0) >= ARRAY_BATCH:
        heap.trim()
    return t


def _kept_table(b: dict, m: dict, content: dict) -> tuple[dict | None, str]:
    return read_kept(b, m, content, lambda p, fh: offer_table(p, content["sig"], fh=fh))


def read_kept(b: dict, m: dict, content: dict, read) -> tuple[Any, str]:
    """Run a batched reader on the recorded offers file, with the same guards for every consumer."""
    from . import menus
    d = menus._safe_dir(b, m)
    if d is None:
        return None, "missing"
    p = d / OFFERS_FILE
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "refused"
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            return None, "refused"
        if [st.st_mtime_ns, st.st_size] != list(content.get("sig") or []):
            return None, "changed"
        try:
            return read(p, fh), ""
        except Exception:
            return None, "unreadable"



def predictions(fit_id: str | None) -> dict | None:
    """{key: (qty, profit)} for EVERY row of a done fit's `menu` (qty 0 — do not trade — included), or None when the fit is not done."""
    if not fit_id:
        return None
    hit = _cache_get(_preds, fit_id)
    if hit is not None:
        return hit
    head = db.q1("SELECT status, json_valid(result) ok FROM fits WHERE id=?", (fit_id,))
    if not head or head["status"] != "done":
        return None
    out: dict = {}
    if head["ok"]:
        t = db.q1("SELECT json_type(result, '$.menu') t FROM fits WHERE id=?", (fit_id,))
        if t and t["t"] == "array":
            obj = "CASE WHEN j.type='object' THEN json_extract(j.value, '$.{}') END"
            for kv, qv, pv in db.connect().execute(
                    f"SELECT {obj.format('key')} k, {obj.format('qty')} q, {obj.format('profit')} p "
                    "FROM fits f, json_each(f.result, '$.menu') j WHERE f.id=? AND j.type='object'", (fit_id,)):
                if kv is None or kv == "":
                    continue
                k = _key_text(kv)
                if k not in out:
                    out[k] = (_qty(qv), _num(pv))
    _cache_put(_preds, fit_id, out, PRED_KEPT, size=len, budget=PRED_ROWS_KEPT)
    return out


def _key_text(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _attempts(mid: str, period: tuple[float, float | None] = (0.0, None)) -> list[dict]:
    """The menu's attempts whose fit is done — those submitted in `period` (an assembly of the menu: _period) —, newest first: [{id, seq, fit_id, label}]."""
    from . import attempts
    since, until = period
    rows = db.q("SELECT a.id, a.seq, a.fit_id, a.params FROM fit_attempts a JOIN fits f ON f.id=a.fit_id WHERE "
                "a.menu_id=? AND f.status='done' AND f.submitted_at >= ? AND f.submitted_at < ? "
                "ORDER BY a.seq DESC LIMIT 20", (mid, since, until if until is not None else float("inf")))
    out = []
    for a in rows:
        p = attempts._params(db.jload(a["params"], {}) or {}, None)
        out.append({"id": a["id"], "seq": a["seq"], "fit_id": a["fit_id"],
                    "label": f"attempt #{a['seq']} · {attempts.params_label(p)}"})
    return out



_TITLE_NAMES = ("title", "name", "item", "item_name", "product", "product_name", "description", "label")
_URL_NAMES = ("url", "link", "href", "item_url", "product_url", "page")
_catalogs: dict[str, tuple[Any, dict]] = {}


def _pick(names: list[str], exact: tuple, part: tuple) -> str | None:
    low = {n.lower(): n for n in names if n != "key"}
    for e in exact:
        if e in low:
            return low[e]
    for n in names:
        if n != "key" and any(p in n.lower() for p in part):
            return n
    return None


def _http(u: Any) -> str | None:
    u = str(u or "").strip()
    return u[:2000] if u.lower().startswith(("http://", "https://")) else None


def catalog_lookup(folder: Any, keys: Any) -> dict:
    want = {str(k) for k in keys or () if k not in (None, "")}
    if not want or not folder:
        return {}
    try:
        path = p34.table_path(folder, "catalog")
        if path is None or path.suffix not in (".parquet", ".csv"):
            return {}
        sig = p34.file_sig(path)
        with _lock:
            got = _catalogs.get(str(path))
            if not got or got[0] != sig:
                got = (sig, {})
                _catalogs[str(path)] = got
            known = got[1]
            missing = [k for k in want if k not in known]
        if missing:
            found = _scan_catalog(path, missing)
            with _lock:
                if sum(len(v[1]) for v in _catalogs.values()) + len(missing) > CATALOG_KEYS_KEPT:
                    for other in [x for x in _catalogs if x != str(path)]:
                        del _catalogs[other]
                    if len(known) + len(missing) > CATALOG_KEYS_KEPT:
                        known.clear()
                for k in missing:
                    known[k] = found.get(k)
        with _lock:
            return {k: known[k] for k in want if known.get(k)}
    except Exception:
        return {}


def catalog_search(folder: Any, keys: Any, ql: str) -> Any:
    import hashlib
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    if not folder or not ql:
        return None
    try:
        path = p34.table_path(folder, "catalog")
        if path is None or path.suffix not in (".parquet", ".csv"):
            return None
        ka = pa.array(keys)
        if isinstance(ka, pa.ChunkedArray):
            ka = ka.combine_chunks()
        if pa.types.is_dictionary(ka.type):
            ka = ka.dictionary_decode()
        h = hashlib.blake2b(digest_size=16)
        for buf in ka.buffers():
            if buf is not None:
                h.update(buf)
        ck = (str(path), p34.file_sig(path), ql, ka.offset, len(ka), h.hexdigest())
        hit = _cache_get(_searches, ck)
        if hit is not None:
            return hit
        want = pc.unique(ka)
        want = want.filter(pc.fill_null(pc.not_equal(want, ""), False)).cast(pa.string())
        found, stats = [], {"rows": 0}
        for kk, tt, _uu in _catalog_firsts(path, want, stats, titles=True):
            m = _title_hits(tt, ql)
            if m.any():
                found.append(kk.filter(pa.array(m)))
        mask = pc.is_in(ka, value_set=pa.concat_arrays(found)).to_numpy(zero_copy_only=False) if found \
            else np.zeros(len(ka), dtype=bool)
        del found
        if stats["rows"] >= ARRAY_BATCH:
            heap.trim()
        _cache_put(_searches, ck, mask, SEARCHES_KEPT)
        return mask
    except Exception:
        return None


def _title(v: Any) -> str | None:
    """A catalogue cell as the title shown (and searched): text cut to TITLE_MAX; None for none."""
    return str(v)[:TITLE_MAX] if v not in (None, "") else None


def _title_hits(col: Any, ql: str) -> Any:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    if isinstance(col, list):
        return np.array([ql in (_title(v) or "").lower() for v in col], dtype=bool)
    if isinstance(col, pa.ChunkedArray):
        col = col.combine_chunks()
    if pa.types.is_dictionary(col.type):
        col = col.dictionary_decode()
    if not (pa.types.is_string(col.type) or pa.types.is_large_string(col.type)):
        return np.array([ql in (_title(v) or "").lower() for v in col.to_pylist()], dtype=bool)
    asc = pc.fill_null(pc.string_is_ascii(col), True)
    hit = np.zeros(len(col), dtype=bool)
    if ql.isascii():
        m = pc.match_substring(pc.ascii_lower(pc.utf8_slice_codeunits(col, 0, TITLE_MAX)), ql)
        hit = pc.fill_null(pc.and_(asc, m), False).to_numpy(zero_copy_only=False)
    rest = ~asc.to_numpy(zero_copy_only=False)
    if rest.any():
        hit[rest] = [ql in (_title(v) or "").lower() for v in col.filter(pa.array(rest)).to_pylist()]
    return hit


def _py(col: Any, n: int) -> list:
    return [None] * n if col is None else col if isinstance(col, list) else col.to_pylist()


def _catalog_firsts(path: pathlib.Path, keys: Any, stats: dict, *, titles: bool = False):
    import numpy as np
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    if not len(keys):
        return
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(path, pre_buffer=False)
        names = pf.schema_arrow.names
        if "key" not in names:
            return
        tcol, ucol = _pick(names, _TITLE_NAMES, ("title", "name")), _pick(names, _URL_NAMES, ("url", "link"))
        if titles:
            if not tcol:
                return
            ucol = None
        rem = keys
        for batch in pf.iter_batches(columns=["key", *[c for c in (tcol, ucol) if c]], batch_size=ARRAY_BATCH):
            stats["rows"] += batch.num_rows
            k = _text_col(batch.column(batch.schema.get_field_index("key")))
            mask = pc.is_in(k, value_set=rem)
            if not pc.any(mask).as_py():
                continue
            sub, kk = batch.filter(mask), k.filter(mask)
            u = pc.unique(kk)
            if len(u) < len(kk):
                first = np.unique(pc.index_in(kk, value_set=u).to_numpy(), return_index=True)[1]
                sub, kk = sub.take(first), kk.take(first)
            rem = rem.filter(pc.invert(pc.is_in(rem, value_set=u)))
            yield (kk, sub.column(sub.schema.get_field_index(tcol)) if tcol else None,
                   sub.column(sub.schema.get_field_index(ucol)) if ucol else None)
            if not len(rem):
                return
        return
    header = list(pd.read_csv(path, nrows=0).columns)
    if "key" not in header:
        return
    tcol, ucol = _pick(header, _TITLE_NAMES, ("title", "name")), _pick(header, _URL_NAMES, ("url", "link"))
    if titles:
        if not tcol:
            return
        ucol = None
    rem = keys
    for chunk in pd.read_csv(path, usecols=["key", *[c for c in (tcol, ucol) if c]], dtype=str, chunksize=ARRAY_BATCH,
                             na_filter=False):
        stats["rows"] += len(chunk)
        mask = pc.is_in(_text_col(pa.array(chunk["key"])), value_set=rem)
        if not pc.any(mask).as_py():
            continue
        hit = chunk[mask.to_numpy(zero_copy_only=False)].drop_duplicates("key")
        kk = _text_col(pa.array(hit["key"]))
        rem = rem.filter(pc.invert(pc.is_in(rem, value_set=kk)))
        yield kk, hit[tcol].tolist() if tcol else None, hit[ucol].tolist() if ucol else None
        if not len(rem):
            return


def _scan_catalog(path: pathlib.Path, keys: list[str]) -> dict:
    import pyarrow as pa
    out: dict = {}
    stats = {"rows": 0}
    for kk, tt, uu in _catalog_firsts(path, pa.array(sorted(set(keys)), type=pa.string()), stats):
        kk = kk.to_pylist()
        for k1, t1, u1 in zip(kk, _py(tt, len(kk)), _py(uu, len(kk))):
            out[k1] = {"title": _title(t1), "url": _http(u1)}
    if stats["rows"] >= ARRAY_BATCH:
        heap.trim()
    return out



def portfolio_keys(mid: str) -> dict:
    from . import portfolio, sizing
    out: dict = {}
    for t in db.q("SELECT id, status, lines, meta FROM trades WHERE menu_id=? ORDER BY id ASC", (mid,)):
        t = {**t, "lines": db.jload(t["lines"], []) or [], "meta": db.jload(t["meta"], {}) or {}}
        status = portfolio.SHORT.get(t["status"], t["status"])
        size = sizing.active(t)
        proposed = {str(ln.get("key")): ln for ln in t["lines"] if isinstance(ln, dict) and ln.get("key") not in
                    (None, "")}
        sized = {str(ln.get("key")): ln for ln in (size or {}).get("lines") or [] if isinstance(ln, dict)}
        for k, ln in proposed.items():
            if size and k not in sized:
                q = _qty(ln.get("qty"))
                out[k] = {"tid": t["id"], "qty": None, "line": ln,
                          "label": WORDS["left_out"].format(tid=t["id"]),
                          "tip": WORDS["left_out_tip"].format(tid=t["id"], status=status, qty=q)}
                continue
            q = _qty((sized.get(k) or {}).get("qty") if size else ln.get("qty"))
            out[k] = {"tid": t["id"], "qty": q, "line": ln,
                      "label": WORDS["in_portfolio"].format(tid=t["id"], qty=q if q is not None else "?"),
                      "tip": WORDS["in_portfolio_tip"].format(tid=t["id"], status=status,
                                                              qty=q if q is not None else "?",
                                                              what=WORDS["size_words"]["size" if size else "full"])}
    return out



def _first_kept_at(bid: str) -> float | None:
    r = db.q1("SELECT MIN(CASE WHEN json_valid(meta) AND json_extract(meta, '$.content.file') IS NOT NULL THEN "
              "json_extract(meta, '$.content.at') END) at FROM menus WHERE business_id=?", (bid,))
    return _num((r or {}).get("at"))


def _source(b: dict, m: dict) -> dict:
    """Where the menu's offers come from now: {source, table | None, label, why, note}."""
    from . import menus
    content = _content(m)
    is_open = m["status"] in menus.OPEN
    why = ""
    if content.get("file"):
        t, why = _kept_table(b, m, content)
        if t is not None:
            stepped = m["status"] == "assembling" and (_num(content.get("at")) or 0) > 0
            word = WORDS["snapshot_before"] if stepped else WORDS["snapshot"]
            label = word.format(offers=_short_count(len(t["frame"])), rows=_short_count(content.get("rows")),
                                when=_ago(content.get("at")))
            if content.get("changed_after"):
                label += WORDS["changed_after"]
            return {"source": "snapshot", "table": t, "label": label, "why": ""}
    if is_open:
        path = p34.table_path(b["folder"], "current_menu") if b.get("folder") else None
        if path is None:
            return {"source": "none", "table": None, "label": "", "empty": WORDS["none_open"]}
        if path.suffix not in (".parquet", ".csv"):
            return {"source": "none", "table": None, "label": "", "empty": WORDS["none_json"]}
        stale = _written_before(m, path)
        if stale is not None:
            e = WORDS["not_fetched"]
            return {"source": "none", "table": None, "label": "",
                    "empty": {"label": e["label"], "text": e["text"].format(ago=_ago(stale))}}
        try:
            t = offer_table(path, p34.file_sig(path))
        except Exception:
            return {"source": "live", "table": None, "label": WORDS["unreadable"], "empty": None}
        if m["status"] == "assembling":
            label = WORDS["assembling"]
        elif content.get("missed"):
            label = WORDS["live_missed"]
        elif content.get("skipped"):
            label = WORDS["live_big"].format(rows=_short_count(content.get("rows") or t["rows"]))
        else:
            label = WORDS["live"].format(rows=_short_count(t["rows"]))
        return {"source": "live", "table": t, "label": label}
    return {"source": "fit", "table": None, "label": "",
            "why": why or ("big" if content.get("skipped") else "missed" if content.get("missed") else "")}


def _written_before(m: dict, path: pathlib.Path | None) -> float | None:
    if m.get("status") != "assembling" or m.get("ready_at") is not None or (m.get("meta") or {}).get("steps"):
        return None
    s = p34.file_sig(path) if path is not None else None
    opened = _num(m.get("created_at"))
    if not s or opened is None:
        return None
    at = s[1] / 1e9
    return at if at < opened else None


def _fit_label(b: dict, m: dict, why: str, n: int, lines: bool) -> str:
    content = _content(m)
    if why == "big":
        label = WORDS["fit_big"].format(rows=_short_count(content.get("rows")), n=_short_count(n))
    elif why == "missing" and content.get("file"):
        label = WORDS["fit_trimmed"].format(n=_short_count(n))
    elif why in ("changed", "refused", "unreadable"):
        label = WORDS["fit_changed"].format(n=_short_count(n))
    elif why == "missed":
        label = WORDS["fit_missed"].format(n=_short_count(n))
    else:
        first = _first_kept_at(m["business_id"])
        ready = _num(m.get("ready_at")) or _num(m.get("created_at")) or 0
        label = (WORDS["fit"].format(date=_day(first), n=_short_count(n)) if first and first > ready
                 else WORDS["fit_nodate"].format(n=_short_count(n)))
    return label + (WORDS["fit_lines"] if lines else "")


def _fit_frame(preds: dict | None, ports: dict):
    import pandas as pd
    keys = list(dict.fromkeys([*(preds or {}).keys(), *ports.keys()]))
    if not keys:
        return pd.DataFrame()
    cost = [_num((ports.get(k) or {}).get("line", {}).get("unit_cost")) for k in keys]
    price = [_num((ports.get(k) or {}).get("line", {}).get("unit_price")) for k in keys]
    nan = float("nan")
    return pd.DataFrame({"n": [None] * len(keys), "cmin": [nan if v is None else v for v in cost],
                         "cmax": [nan if v is None else v for v in cost],
                         "pmin": [nan if v is None else v for v in price],
                         "pmax": [nan if v is None else v for v in price]}, index=pd.Index(keys, name="key"))


def _ranks(table: dict | None, frame: Any) -> Any:
    import numpy as np
    r = table.get("rank") if table is not None else None
    if r is None:
        keys = np.asarray(frame.index.astype(str), dtype=object)
        r = np.empty(len(keys), dtype=np.int32)
        r[np.argsort(keys, kind="stable")] = np.arange(len(keys), dtype=np.int32)
        if table is not None:
            table["rank"] = r
    return r


def _order(table: dict | None, frame: Any, preds: dict | None, fit_id: str | None, sort: str, q: str,
           folder: Any) -> Any:
    import numpy as np
    import pandas as pd
    tid = table.get("id") if table is not None else None
    ck = (tid, fit_id if sort in ("profit", "qty") else None, sort, q)
    hit = _cache_get(_orders, ck) if tid is not None else None
    if hit is not None:
        return hit
    pos = np.arange(len(frame), dtype=np.int64)
    if q:
        ql = q.lower()
        ks = pd.Series(frame.index.astype(str))
        hit_q = ks.str.lower().str.contains(ql, regex=False).to_numpy(dtype=bool)
        by_title = catalog_search(folder, ks, ql)
        if by_title is not None:
            hit_q = hit_q | by_title
        pos = pos[hit_q]
    rank = _ranks(table, frame)[pos]
    if sort in ("profit", "qty"):
        i = 1 if sort == "profit" else 0
        p = preds or {}
        v = np.array([(p.get(str(k)) or (None, None))[i] for k in frame.index[pos]], dtype=float) if len(pos) \
            else np.zeros(0)
        has = ~np.isnan(v)
        o = np.lexsort((rank, np.where(has, -np.nan_to_num(v), 0.0), ~has))
    elif sort == "cost":
        v = pd.to_numeric(frame["cmin"], errors="coerce").to_numpy(dtype=float)[pos] if "cmin" in frame.columns \
            else np.full(len(pos), np.nan)
        has = ~np.isnan(v)
        o = np.lexsort((rank, np.where(has, np.nan_to_num(v), 0.0), ~has))
    else:
        o = np.argsort(rank, kind="stable")
    out = pos[o].astype(np.int32)
    if tid is not None:
        _cache_put(_orders, ck, out, ORDERS_KEPT, size=lambda a: a.nbytes, budget=ORDERS_BYTES_KEPT)
    return out


def _cell_range(row: Any, lo: str, hi: str) -> tuple[Any, Any]:
    a = _num(row.get(lo)) if row is not None else None
    z = _num(row.get(hi)) if row is not None else None
    return (round(a, 6) if a is not None else None), (round(z, 6) if z is not None and z != a else None)


def _members_copy(b: dict, m: dict, content: dict) -> pathlib.Path | None:
    """The menu's kept members copy (line_view.SNAPSHOT_FILE) while it is the regular file recorded — else None."""
    from . import line_view, menus
    mem = content.get("members") if isinstance(content.get("members"), dict) else None
    d = menus._safe_dir(b, m) if mem else None
    if d is None:
        return None
    p = d / line_view.SNAPSHOT_FILE
    try:
        st = os.stat(p, follow_symlinks=False)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or [st.st_mtime_ns, st.st_size] != list(mem.get("sig") or []):
        return None
    return p


def menu_lines(b: dict, m: dict, source: str, keys: list[str], *, items_max: int | None = None) -> dict:
    try:
        from . import line_view
        if not keys or not line_view.grouped(b):
            return {}
        most = items_max or line_view.ITEMS_SHOWN
        if source == "snapshot":
            return line_view.snapshot_resolve(_members_copy(b, m, _content(m)), keys, items_max=most)
        if source == "live":
            return line_view.resolve(b, "current_menu", keys, items_max=most)
        return {}
    except Exception:
        return {}


def items_view(m: dict, b: dict, *, offset: int = 0, limit: int = PAGE_DEFAULT, q: str = "", sort: str = "profit",
               attempt: str | None = None) -> dict:
    from . import menus, profile, sizing
    q = (q or "").strip()[:100]
    sort = sort if sort in SORTS else "profit"
    offset, limit = max(0, int(offset or 0)), max(1, min(int(limit or PAGE_DEFAULT), PAGE_MAX))
    src = _source(b, m)
    content = _content(m)
    full = (_period(m, _num(content.get("at")) or time.time()) if src["source"] == "snapshot" else
            _period(m, time.time()) if src["source"] == "live" else (0.0, None))
    period = full
    if src["source"] == "snapshot":
        lo = max(full[0], _num(content.get("fits_from")) or 0.0)
        hi = full[1]
        if content.get("changed_after") and _num(content.get("changed_at")) is not None:
            hi = min(hi if hi is not None else float("inf"), float(content["changed_at"]))
        period = (lo, hi)
    atts = _attempts(m["id"], period)
    att = next((a for a in atts if a["id"] == attempt), None) if attempt else (atts[0] if atts else None)
    if attempt and att is None:
        raise HTTPException(404, f"attempt {attempt} is not a finished fit attempt of these offers of menu "
                                 f"#{m['seq']}")
    before = not atts and full[0] > 0 and bool(_attempts(m["id"]))
    other = not atts and not before and period != full and bool(_attempts(m["id"], full))
    preds = predictions(att["fit_id"]) if att else None
    ports = portfolio_keys(m["id"])
    note = None
    if src["source"] == "fit":
        frame, table = _fit_frame(preds, ports), None
        if len(frame):
            src["label"] = _fit_label(b, m, src.get("why") or "", len(preds or {}) or len(frame), bool(ports))
        else:
            src["source"], src["empty"] = "none", WORDS["none"]
    elif src.get("table") is not None:
        frame, table = src["table"]["frame"], src["table"]
        if table.get("capped"):
            note = WORDS["capped"].format(n=_short_count(len(frame)))
    else:
        import pandas as pd
        frame, table = pd.DataFrame(), None
    offers = int(len(frame))
    order = _order(table, frame, preds, att["fit_id"] if att else None, sort, q, b.get("folder")) if offers else []
    total = len(order)
    if offset >= total:
        offset = max(0, (total - 1) // limit * limit)
    at = [int(i) for i in order[offset:offset + limit]]
    page = [str(frame.index[i]) for i in at]
    titles = catalog_lookup(b.get("folder"), page) if page else {}
    held = menus._held(b, m) if page else {}
    lines = menu_lines(b, m, src["source"], page)
    rows = []
    for k, i in zip(page, at):
        r = frame.iloc[i].to_dict()
        cat = titles.get(k) or {}
        ln = lines.get(k)
        if ln and not cat.get("title") and ln.get("title"):
            cat = {**cat, "title": ln["title"]}
        pl = ports.get(k)
        line = (pl or {}).get("line") or {}
        c0, c1 = _cell_range(r, "cmin", "cmax")
        p0, p1 = _cell_range(r, "pmin", "pmax")
        pq_, pp_ = (preds or {}).get(k) or (None, None)
        h = held.get(k)
        n = r.get("n")
        rows.append({"key": k, "title": cat.get("title") or (str(line.get("title"))[:TITLE_MAX] if line.get("title")
                                                              else None),
                     "url": sizing.line_url(cat.get("url")) or sizing.line_url(line.get("url")) or None,
                     "options": int(n) if _num(n) is not None else None,
                     "qty_range": _range(r.get("qmin"), r.get("qmax")),
                     "unit_cost": c0, "unit_cost_max": c1, "unit_price": p0, "unit_price_max": p1,
                     "pred_qty": pq_, "pred_profit": round(pp_, 6) if pp_ is not None else None,
                     "held": bool(h), "held_label": ((h or {}).get("label") or "Held") if h else "",
                     "in_portfolio": {k2: pl[k2] for k2 in ("tid", "qty", "label", "tip")} if pl else None,
                     **({"line": {k2: ln.get(k2) for k2 in ("line", "items_n", "items_label", "note", "cost_min",
                                                            "cost_max")}} if ln else {})})
    pn = int(frame.index.astype(str).isin(list(preds)).sum()) if preds and offers else 0
    if att:
        plabel = WORDS["predicted"].format(n=_short_count(pn), offers=_short_count(offers), attempt=att["label"])
    else:
        plabel = WORDS["predicted_none_back"] if before else WORDS["predicted_none_other"] if other \
            else WORDS["predicted_none"]
    empty = src.get("empty")
    if not empty and offers and not total:
        empty = WORDS["no_match"]
    found = WORDS["found"].format(total=_short_count(total), offers=_short_count(offers), q=q) if q else None
    return {"label": WORDS["label"], "tip": WORDS["tip"], "summary": WORDS["summary_closed"],
            "source": src["source"], "source_label": src.get("label") or "", "total": total, "offers": offers,
            "offset": offset, "limit": limit,
            "attempt": {"id": att["id"], "seq": att["seq"], "label": att["label"]} if att else None,
            "attempts": [{"id": a["id"], "seq": a["seq"], "label": a["label"]} for a in atts],
            "attempt_label": WORDS["attempt_label"], "predicted_n": pn, "predicted_label": plabel,
            "found_label": found, "columns": dict(WORDS["columns"]), "column_tips": dict(WORDS["column_tips"]),
            "no_prediction": WORDS["no_prediction"], "no_prediction_tip": WORDS["no_prediction_tip"],
            "unknown": WORDS["unknown"], "unknown_tip": WORDS["unknown_tip"], "held_word": WORDS["held"],
            "sorts": [dict(s) for s in WORDS["sorts"]], "sort": sort, "sort_label": WORDS["sort_label"],
            "search": dict(WORDS["search"]), "pager": dict(WORDS["pager"]), "link": WORDS["link"],
            "link_tip": WORDS["link_tip"], "key_tip": WORDS["key_tip"], "unit": profile._unit(b), "q": q,
            "note": note, "rows": rows, "empty": empty if not rows else None, **_lines_part(b, lines)}


def _lines_part(b: dict, lines: dict) -> dict:
    """The page's `lines` (the trace's words and the items' column words) when any line of it resolved — else nothing: a legacy business's payload stays as it was."""
    if not lines:
        return {}
    from . import line_view
    return {"lines": {**(line_view.trace_view(b) or {}), "words": line_view.view_words()}}



def screen(b: dict) -> dict | None:
    from . import menus
    m = menus.current(b["id"])
    if not m:
        return None
    c = _content(m)
    src = "snapshot" if c.get("file") else "live"
    if src == "snapshot":
        line = WORDS["snapshot"].format(offers=_short_count(c.get("keys")), rows=_short_count(c.get("rows")),
                                        when=_ago(c.get("at"))) + (WORDS["changed_after"] if c.get("changed_after")
                                                                   else "")
    elif m["status"] == "assembling":
        stale = _written_before(m, _source_file(b) if b.get("folder") else None)
        line = WORDS["not_fetched_line"] if stale is not None else WORDS["assembling"]
    elif c.get("skipped"):
        line = WORDS["skipped_open"].format(rows=_short_count(c.get("rows")))
    elif c.get("missed"):
        line = WORDS["live_missed"]
    else:
        line = WORDS["not_kept_yet"]
    return {"menu": f"Menu #{m['seq']}", "status": m["status"], "source": src, "line": line,
            "kept": {k: c.get(k) for k in ("rows", "keys", "at", "changed_after")} if c.get("file") else None,
            "skipped": c.get("skipped"), "failed": c.get("failed")}


def review(b: dict, now: float) -> list[dict]:
    from . import menus
    if b.get("status") == "archived" or not b.get("started"):
        return []
    m = menus.current(b["id"])
    if not m or m["ready_at"] is None or now - float(m["ready_at"]) < NOT_KEPT_AFTER_S:
        return []
    if _content(m) or _source_file(b) is None:
        return []
    return [{"check": "menu_offers_not_kept", "problem": f"Menu #{m['seq']}'s offers were not kept",
             "evidence": f"ready {_ago(m['ready_at'], now)}, data/current_menu is there, and the menu records no copy "
                         "of its offers (meta.content)",
             "fix": "none — the held-items pass keeps them the next time it runs (a holds change, or the file "
                    "changing; checked every 5 minutes); the Menus tab shows the live file meanwhile",
             "applied": False}]



def _int(v: Any, default: int, most: int | None = None) -> int:
    try:
        n = max(0, int(float(v)))
    except (TypeError, ValueError, OverflowError):
        return default
    return min(n, most) if most is not None else n


@router.get("/api/menus/{mid}/lines")
def menu_line(mid: str, key: str = ""):
    """One line of a menu's offers in full: the venue items behind it (line_view), from the same source the offers card shows — {key, line, unit, lines}."""
    from . import line_view, menus, profile
    m = menus.get(mid)
    if not m:
        raise HTTPException(404, "unknown menu")
    b = db.business(m["business_id"])
    if not b:
        raise HTTPException(404, "unknown business")
    if not key:
        raise HTTPException(422, {"errors": ["key: the line key"]})
    src = _source(b, m)
    got = menu_lines(b, m, src["source"], [key], items_max=line_view.KEYS_MAX).get(key)
    if not got:
        raise HTTPException(404, "the items of this line are not on file")
    return {"key": key, "line": got, "unit": profile._unit(b),
            "lines": {**(line_view.trace_view(b) or {}), "words": line_view.view_words()}}


@router.get("/api/menus/{mid}/items")
def menu_items(mid: str, offset: str = "0", limit: str = str(PAGE_DEFAULT), q: str = "", sort: str = "profit",
               attempt: str = ""):
    from . import menus
    m = menus.get(mid)
    if not m:
        raise HTTPException(404, "unknown menu")
    b = db.business(m["business_id"])
    if not b:
        raise HTTPException(404, "unknown business")
    return items_view(m, b, offset=_int(offset, 0), limit=_int(limit, PAGE_DEFAULT, PAGE_MAX) or PAGE_DEFAULT, q=q,
                      sort=sort, attempt=attempt or None)
