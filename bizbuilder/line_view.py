from __future__ import annotations

import collections
import csv
import gzip
import math
import pathlib
import shutil
import threading
import time
from typing import Any, Iterable

from fastapi import APIRouter, HTTPException

from . import db, events

router = APIRouter()

ITEMS_SHOWN = 20
SALES_SHOWN = 200
KEYS_MAX = 500
SEARCH_MAX = 50
SEARCH_ROWS_MAX = 5_000_000
BATCH = 65536
CACHE_KEPT = 64
SNAPSHOT_FILE = ".members.parquet"
SNAPSHOT_ROWS_MAX = 2_000_000
PRUNE_EVERY_S = 86400.0
WRITE_OFF_KEEP = 3
FITS_KEEP = 20
DEFAULT_H_DAYS = 30.0
DEFAULT_FIT_S = 86400.0
_pruned: dict[str, float] = {}

ITEM_COLS = ("menu", "key", "li_line", "li_rank", "venue", "venue_item_id", "units", "unit_cost", "unit_price",
             "li_distance", "title", "url")
SALE_COLS = ("menu", "key", "li_line", "sale_id", "T", "qty", "price", "venue", "sale_source", "sale_method",
             "venue_item_id", "li_distance")
TEXT = ("menu", "key", "li_line", "venue", "venue_item_id", "title", "url", "sale_id", "sale_source", "sale_method")

WORDS = {
    "grouped": "Grouped lines: each key is a group of venue items ({summary}).",
    "grouped_tip": ("P34 is sent lines, not venue items: a line's option for q units buys its q cheapest items. Open a "
                    "line to see its items and the sales counted for it. Rule {rule}."),
    "single": "One venue item per line ({summary}).",
    "single_tip": "Each key is one venue item, built with the grouping kit. Rule {rule}.",
    "legacy": "Built before line items: a key is what the robot made it.",
    "legacy_tip": ("This business's tables were built before the grouping kit: which venue items stand behind a key "
                   "is not recorded (a key may hold several interchangeable units)."),
    "items_one": "1 item",
    "items_n": "{n} items",
    "items_tip": "The venue items behind this line — open it to see them",
    "not_kept": ("The items of this line were not kept: it was built by an older grouping, or before the app kept a "
                 "copy of this menu's items."),
    "more": "… and {n} more",
    "title_more": "{title} + {n} more",
    "cost_tip": ("For a grouped line the unit cost of q units is the average cost of its q cheapest items: the items' "
                 "own costs are listed when you open the line."),
    "items_label": "Items in this line",
    "items_none": "No items are recorded for this line.",
    "sales_label": "Sales counted for this line",
    "sales_none": "No raw sale was counted for this line.",
    "sales_more": "Showing the first {n} of {total} sales counted for this line.",
    "item_cols": {"rank": "#", "venue": "Venue", "item": "Item", "title": "Title", "units": "Units",
                  "cost": "Unit cost", "price": "Price", "distance": "Similarity", "link": "Link"},
    "item_tips": {"rank": "The order the line buys its items in: the cheapest first",
                  "distance": "How close this item is to the line's anchor (a feature rule only)"},
    "sale_cols": {"sale": "Sale", "menu": "Menu", "T": "T", "units": "Units", "price": "Price", "venue": "Venue",
                  "item": "Item", "source": "How obtained"},
    "link": "↗",
    "of_line": "{rank} of {n} items of {title}",
    "on_menus": "This line on {n} menus",
    "close": "Close",
}

_lock = threading.Lock()
_cache: "collections.OrderedDict[tuple, Any]" = collections.OrderedDict()



def enabled() -> bool:
    try:
        from . import line_items
        return bool(line_items.enabled())
    except Exception:
        return False


def _num(v: Any) -> float | None:
    try:
        if v is None or isinstance(v, bool):
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _text(v: Any, cap: int = 2048) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        if not math.isfinite(v):
            return ""
        if v.is_integer():
            return str(int(v))
    s = str(v).strip()
    return "" if s.lower() in ("nan", "none", "<na>") else s[:cap]


def _q(v: float | None) -> Any:
    if v is None:
        return None
    return int(v) if float(v).is_integer() else round(float(v), 6)


def line_of(key: Any) -> str:
    head, sep, tail = str(key or "").rpartition("@")
    return head if sep and head and tail and len(tail) <= 64 else ""


def menu_of(key: Any) -> str:
    head, sep, tail = str(key or "").rpartition("@")
    return tail if sep and head and tail and len(tail) <= 64 else ""


def key_on(line: str, menu: Any) -> str:
    from .history_menus import menu_text
    return f"{line}@{menu_text(menu)}"


def _sig(p: pathlib.Path | None) -> tuple | None:
    try:
        if p is None:
            return None
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _cache_get(k: tuple) -> Any:
    with _lock:
        if k in _cache:
            _cache.move_to_end(k)
            return _cache[k]
    return None


def _cache_put(k: tuple, v: Any) -> Any:
    with _lock:
        _cache[k] = v
        _cache.move_to_end(k)
        while len(_cache) > CACHE_KEPT:
            _cache.popitem(last=False)
    return v


def cache_clear() -> None:
    with _lock:
        _cache.clear()


def _menu_text(v: Any) -> str:
    try:
        from .history_menus import menu_text
        return menu_text(v)
    except Exception:
        return _text(v, 128)



def _manifest(b: dict) -> dict:
    try:
        from . import line_items
        m = line_items.read_manifest(b.get("folder") or "") if b.get("folder") else None
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def trace(b: dict | None) -> dict:
    """{format: grouped | single | legacy, rule_id, method, summary, applied, tables: {table: {fp, fps, members, lines, file}}, label, tip}."""
    out: dict[str, Any] = {"format": "legacy", "rule_id": "", "method": "", "summary": "", "applied": False,
                           "tables": {}, "label": WORDS["legacy"], "tip": WORDS["legacy_tip"]}
    try:
        if not b or not enabled():
            return out
        man = _manifest(b)
        tables = man.get("tables") if isinstance(man.get("tables"), dict) else {}
        for t in ("menus", "current_menu", "sales"):
            e = tables.get(t)
            if isinstance(e, dict) and e.get("fingerprint"):
                fps = e.get("fingerprints") if isinstance(e.get("fingerprints"), dict) else {}
                out["tables"][t] = {"fp": str(e["fingerprint"]), "fps": {str(k): v for k, v in fps.items()},
                                    "members": _num(e.get("members")), "lines": _num(e.get("lines")),
                                    "file": str(e.get("members_file") or "")}
        built = out["tables"].get("current_menu") or out["tables"].get("menus")
        if not built:
            return out
        fp = built["fp"]
        sec = None
        try:
            from . import instrument, line_items
            li = instrument.line_items_of(b, built=True)
            if isinstance(li, dict) and li.get("fingerprint") == fp:
                sec = li.get("section")
                out["applied"] = bool(li.get("applied"))
            out["summary"] = line_items.summary(sec) if sec else ""
        except Exception:
            sec = None
        method = str(((sec or {}).get("grouping") or {}).get("method") or "")
        single = method == "single_unit" or all(
            e.get("members") is not None and e.get("lines") is not None and e["members"] <= e["lines"]
            for t, e in out["tables"].items() if t != "sales")
        fmt = "single" if single else "grouped"
        summary = out["summary"] or f"rule {fp}"
        out.update(format=fmt, rule_id=fp, method=method,
                   label=WORDS[fmt].format(summary=summary), tip=WORDS[f"{fmt}_tip"].format(rule=fp))
        return out
    except Exception as e:
        _log(b, "the line items' trace could not be read", e)
        return out


def grouped(b: dict | None) -> bool:
    """The business's tables are built by the kit (grouped or single): its keys resolve to items."""
    return trace(b)["format"] != "legacy"


def _log(b: Any, what: str, e: BaseException) -> None:
    try:
        events.emit("error", f"{what}: {type(e).__name__}: {e}"[:400], business_id=(b or {}).get("id")
                    if isinstance(b, dict) else None)
    except Exception:
        pass


def _members_paths(b: dict, table: str, tr: dict | None = None) -> list[pathlib.Path]:
    """The members files that may hold `table`'s keys: the rule that built it first, then the older rules the manifest still counts menus under (a history appended menu by menu across a regroup)."""
    from . import line_items
    tr = tr or trace(b)
    e = tr["tables"].get(table) or {}
    fps = [e.get("fp")] + [k for k in (e.get("fps") or {}) if k != e.get("fp")]
    out = []
    for fp in fps:
        p = line_items.members_path(b.get("folder") or "", str(fp or ""), table) if fp else None
        if p is not None:
            out.append(p)
    return out



def _rows(path: pathlib.Path, cols: tuple, *, keys: Iterable[str] | None = None, col: str = "key",
          most: int | None = None, contains: str | None = None, rows_max: int | None = None,
          menu: str | None = None) -> list[dict]:
    want = None if keys is None else sorted({str(k) for k in keys})
    if want is not None and not want:
        return []
    out: list[dict] = []
    try:
        if path.name.endswith(".parquet"):
            import pyarrow as pa
            import pyarrow.compute as pc
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(str(path), pre_buffer=False)
            if rows_max is not None and pf.metadata.num_rows > rows_max:
                return []
            names = pf.schema_arrow.names
            use = [c for c in cols if c in names]
            if col not in use and want is not None:
                return []
            wanted = pa.array(want, type=pa.string()) if want is not None else None
            for batch in pf.iter_batches(batch_size=BATCH, columns=use, use_threads=False):
                if wanted is not None:
                    mask = pc.is_in(pc.cast(batch.column(use.index(col)), pa.string()), value_set=wanted)
                    batch = batch.filter(mask)
                elif contains:
                    ql = contains.lower()
                    mask = None
                    for c in ("title", "venue_item_id"):
                        if c in use:
                            m = pc.match_substring(pc.utf8_lower(pc.cast(batch.column(use.index(c)), pa.string())),
                                                   ql)
                            m = pc.fill_null(m, False)
                            mask = m if mask is None else pc.or_(mask, m)
                    if mask is None:
                        return []
                    batch = batch.filter(mask)
                if menu is not None and batch.num_rows and "menu" in use:
                    keep = [_menu_text(v) == menu for v in batch.column(use.index("menu")).to_pylist()]
                    batch = batch.filter(pa.array(keep, type=pa.bool_()))
                if not batch.num_rows:
                    continue
                d = batch.to_pydict()
                for i in range(batch.num_rows):
                    out.append({c: d[c][i] for c in use})
                    if most is not None and len(out) >= most:
                        return out
        else:
            ks = set(want) if want is not None else None
            ql = (contains or "").lower()
            with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    if rows_max is not None and n > rows_max:
                        return []
                    if ks is not None and _text(r.get(col)) not in ks:
                        continue
                    if contains and not any(ql in str(r.get(c) or "").lower() for c in ("title", "venue_item_id")):
                        continue
                    if menu is not None and _menu_text(r.get("menu")) != menu:
                        continue
                    out.append({c: r.get(c) for c in cols if c in r})
                    if most is not None and len(out) >= most:
                        return out
    except Exception:
        return []
    return out


def _item(r: dict) -> dict:
    it: dict[str, Any] = {"rank": _q(_num(r.get("li_rank"))), "venue": _text(r.get("venue"), 200),
                          "venue_item_id": _text(r.get("venue_item_id"), 512), "units": _q(_num(r.get("units")) or 1.0),
                          "unit_cost": _num(r.get("unit_cost"))}
    if _num(r.get("unit_price")) is not None:
        it["unit_price"] = _num(r.get("unit_price"))
    if _num(r.get("li_distance")) is not None:
        it["distance"] = round(float(_num(r.get("li_distance"))), 4)
    for k in ("title", "url"):
        v = _text(r.get(k), 2000 if k == "url" else 300)
        if v:
            it[k] = v
    return it


def title_of(items: list[dict], n: int | None = None) -> str | None:
    titles = [i.get("title") for i in items if i.get("title")]
    if not titles:
        return None
    top, cnt = collections.Counter(titles).most_common(1)[0]
    others = (n if n is not None else len(items)) - cnt if len(set(titles)) > 1 else 0
    return WORDS["title_more"].format(title=top, n=others) if others > 0 else top


def _line(key: str, rows: list[dict], items_max: int) -> dict:
    rows = sorted(rows, key=lambda r: (_num(r.get("li_rank")) if _num(r.get("li_rank")) is not None else math.inf,
                                       _num(r.get("unit_cost")) if _num(r.get("unit_cost")) is not None else math.inf,
                                       _text(r.get("venue_item_id"))))
    items = [_item(r) for r in rows]
    n = len(items)
    costs = [i["unit_cost"] for i in items if i.get("unit_cost") is not None]
    line = _text(rows[0].get("li_line")) if rows else ""
    return {"line": line or line_of(key), "items_n": n, "units": _q(sum(float(i.get("units") or 1) for i in items)),
            "title": title_of(items, n), "items": items[:items_max],
            "more": WORDS["more"].format(n=n - items_max) if n > items_max else "",
            "items_label": WORDS["items_one"] if n == 1 else WORDS["items_n"].format(n=n),
            "cost_min": min(costs) if costs else None, "cost_max": max(costs) if costs else None}


def _missing(key: str) -> dict:
    return {"line": line_of(key), "items_n": None, "units": None, "title": None, "items": [], "more": "",
            "items_label": "", "note": WORDS["not_kept"], "cost_min": None, "cost_max": None}


def resolve_paths(paths: list[pathlib.Path], keys: Iterable[str], *, items_max: int = ITEMS_SHOWN) -> dict:
    ks = list(dict.fromkeys(str(k) for k in keys if k not in (None, "")))[:KEYS_MAX]
    if not ks:
        return {}
    sigs = tuple(_sig(p) for p in paths)
    ck = ("resolve", sigs, tuple(ks), items_max)
    hit = _cache_get(ck)
    if hit is not None:
        return hit
    found: dict[str, list[dict]] = {}
    left = set(ks)
    for p in paths:
        if not left:
            break
        for r in _rows(p, ITEM_COLS, keys=left):
            found.setdefault(_text(r.get("key"), 4096), []).append(r)
        left -= set(found)
    out = {k: (_line(k, found[k], items_max) if k in found else _missing(k)) for k in ks}
    return _cache_put(ck, out)


def resolve(b: dict | None, table: str, keys: Iterable[str], *, items_max: int = ITEMS_SHOWN) -> dict:
    """{key: {line, items_n, units, title, items, more, items_label, cost_min, cost_max[, note]}} for the keys of `table` (menus | current_menu) — {} for a legacy business (its payloads stay as they were)."""
    try:
        if not b or table not in ("menus", "current_menu"):
            return {}
        tr = trace(b)
        if tr["format"] == "legacy":
            return {}
        return resolve_paths(_members_paths(b, table, tr), keys, items_max=items_max)
    except Exception as e:
        _log(b, "a page's line items could not be resolved", e)
        return {}


def sales_of(b: dict | None, key: str, *, most: int = SALES_SHOWN) -> dict:
    """The raw sales the kit counted for one line key: {rows: [{sale_id, menu, T, qty, price, venue, item, source}], total, note} — {} for a legacy business."""
    try:
        if not b or not key:
            return {}
        tr = trace(b)
        if tr["format"] == "legacy":
            return {}
        rows: list[dict] = []
        for p in _members_paths(b, "sales", tr):
            rows = _rows(p, SALE_COLS, keys=[str(key)], most=None)
            if rows:
                break
        rows.sort(key=lambda r: (_num(r.get("T")) if _num(r.get("T")) is not None else math.inf,
                                 _text(r.get("sale_id"))))
        total = len(rows)
        out = [{"sale_id": _text(r.get("sale_id"), 200), "menu": _menu_text(r.get("menu")), "T": _num(r.get("T")),
                "qty": _q(_num(r.get("qty"))), "price": _num(r.get("price")), "venue": _text(r.get("venue"), 200),
                "item": _text(r.get("venue_item_id"), 512),
                "source": _text(r.get("sale_source"), 60) or _text(r.get("sale_method"), 60)} for r in rows[:most]]
        return {"rows": out, "total": total,
                "note": WORDS["sales_more"].format(n=most, total=total) if total > most else ""}
    except Exception as e:
        _log(b, "a line's counted sales could not be read", e)
        return {}


def menus_of_line(b: dict | None, line: str, *, most: int = 400) -> list[dict]:
    """[{menu, key, items_n}] — the history menus `line` appears on (its kit key there), newest first by menu id order as the members file holds them."""
    try:
        if not b or not line or not grouped(b):
            return []
        per: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
        for p in _members_paths(b, "menus"):
            for r in _rows(p, ("menu", "key", "li_line"), keys=[line], col="li_line"):
                m = _menu_text(r.get("menu"))
                e = per.setdefault(m, {"menu": m, "key": _text(r.get("key"), 4096), "items_n": 0})
                e["items_n"] += 1
            if per:
                break
        out = list(per.values())
        try:
            out.sort(key=lambda e: float(e["menu"]), reverse=True)
        except ValueError:
            out.sort(key=lambda e: e["menu"], reverse=True)
        return out[:most]
    except Exception as e:
        _log(b, "a line's menus could not be read", e)
        return []


def search(b: dict | None, table: str, text: str, *, most: int = SEARCH_MAX, menu: Any = None) -> list[dict]:
    """[{key, line, menu, match: {venue_item_id, title}}] — the line keys of `table` whose items' title or venue item id hold `text` (case-insensitive), at most `most` keys; `menu`: only that menu's lines."""
    try:
        text = (text or "").strip()[:100]
        if not b or len(text) < 2 or table not in ("menus", "current_menu") or not grouped(b):
            return []
        want_menu = _menu_text(menu) if menu not in (None, "") else None
        ck = ("search", tuple(_sig(p) for p in _members_paths(b, table)), table, text.lower(), most, want_menu)
        hit = _cache_get(ck)
        if hit is not None:
            return hit
        out: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
        for p in _members_paths(b, table):
            for r in _rows(p, ("menu", "key", "li_line", "venue_item_id", "title"), keys=None, contains=text,
                           most=most * 20, rows_max=SEARCH_ROWS_MAX, menu=want_menu):
                k = _text(r.get("key"), 4096)
                if k and k not in out:
                    out[k] = {"key": k, "line": _text(r.get("li_line")) or line_of(k),
                              "menu": _menu_text(r.get("menu")),
                              "match": {"venue_item_id": _text(r.get("venue_item_id"), 512),
                                        "title": _text(r.get("title"), 300) or None}}
                if len(out) >= most:
                    break
            if len(out) >= most:
                break
        return _cache_put(ck, list(out.values()))
    except Exception as e:
        _log(b, "the line items could not be searched", e)
        return []


def position_of(b: dict | None, table: str, key: str, item_id: str) -> str:
    try:
        got = resolve(b, table, [key], items_max=KEYS_MAX).get(str(key)) or {}
        for it in got.get("items") or []:
            if it.get("venue_item_id") == str(item_id):
                return WORDS["of_line"].format(rank=it.get("rank") or "?", n=got.get("items_n") or "?",
                                               title=got.get("title") or got.get("line") or key)
        return ""
    except Exception:
        return ""



def snapshot(b: dict, dest: pathlib.Path, *, rows: int | None = None) -> dict | None:
    tmp = None
    try:
        if not b or not grouped(b) or dest.is_symlink():
            return None
        tr = trace(b)
        paths = _members_paths(b, "current_menu", tr)
        if not paths or not paths[0].name.endswith(".parquet"):
            return None
        built = ((_manifest(b).get("tables") or {}).get("current_menu") or {})
        if rows is not None and _num(built.get("rows")) is not None and int(_num(built["rows"])) != int(rows):
            return None
        import os
        import tempfile

        import pyarrow as pa
        import pyarrow.parquet as pq
        src = paths[0]
        pf = pq.ParquetFile(str(src), pre_buffer=False)
        if pf.metadata.num_rows > SNAPSHOT_ROWS_MAX:
            return None
        use = [c for c in ITEM_COLS if c in pf.schema_arrow.names]
        if "key" not in use or "venue_item_id" not in use:
            return None
        target = dest / SNAPSHOT_FILE
        if target.is_symlink():
            return None
        fd, tmp = tempfile.mkstemp(dir=dest, prefix=".members.", suffix=".tmp")
        os.close(fd)
        writer = None
        rows = 0
        try:
            for batch in pf.iter_batches(batch_size=BATCH, columns=use, use_threads=False):
                t = pa.Table.from_batches([batch])
                t = t.cast(pa.schema([(f.name, pa.string() if f.name in TEXT else f.type) for f in t.schema]))
                if writer is None:
                    writer = pq.ParquetWriter(tmp, t.schema)
                writer.write_table(t)
                rows += batch.num_rows
        finally:
            if writer is not None:
                writer.close()
        if writer is None:
            return None
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
        tmp = None
        st = os.stat(target, follow_symlinks=False)
        return {"file": SNAPSHOT_FILE, "rule": tr["tables"].get("current_menu", {}).get("fp") or tr["rule_id"],
                "rows": rows, "sig": [st.st_mtime_ns, st.st_size]}
    except Exception as e:
        _log(b, "a menu's line items could not be kept", e)
        return None
    finally:
        if tmp:
            try:
                pathlib.Path(tmp).unlink(missing_ok=True)
            except OSError:
                pass


def snapshot_resolve(path: pathlib.Path | None, keys: Iterable[str], *, items_max: int = ITEMS_SHOWN) -> dict:
    """{key: line} from a kept members copy — {} when there is none."""
    try:
        if path is None or path.is_symlink() or not path.is_file():
            return {}
        return resolve_paths([path], keys, items_max=items_max)
    except Exception:
        return {}



def keep_s(b: dict) -> float:
    h = DEFAULT_H_DAYS
    k = 1.1
    try:
        from . import instrument
        k = float(instrument.WRITE_OFF_K)
        cur = instrument.current(b["id"]) or {}
        hv = _num((cur.get("params") or {}).get("H_days"))
        if hv and hv > 0:
            h = hv
    except Exception:
        pass
    write_off = h * 86400.0 * k
    fit = None
    try:
        ts = [float(r["submitted_at"]) for r in db.q(
            "SELECT submitted_at FROM fits WHERE business_id=? AND engine='p34' AND submitted_at IS NOT NULL "
            "ORDER BY submitted_at DESC LIMIT 11", (b["id"],)) if r.get("submitted_at")]
        gaps = sorted(a - c for a, c in zip(ts, ts[1:]) if a > c)
        if gaps:
            fit = gaps[len(gaps) // 2]
    except Exception:
        fit = None
    if not fit:
        try:
            from . import scheduler_scripts
            per = scheduler_scripts.parse_every(b.get("cadence") or "")
            fit = float(per) * 60 if per and per > 0 else None
        except Exception:
            fit = None
    return max(WRITE_OFF_KEEP * write_off, FITS_KEEP * float(fit or DEFAULT_FIT_S))


def _in_use(b: dict) -> set[str]:
    """The rule ids something still needs: every rule the manifest names (each table's, its `fingerprints`, the anchors'), and the rule of every placed line that is not closed or withdrawn."""
    out: set[str] = set()
    man = _manifest(b)
    for e in (man.get("tables") or {}).values() if isinstance(man.get("tables"), dict) else []:
        if isinstance(e, dict):
            if e.get("fingerprint"):
                out.add(str(e["fingerprint"]))
            for k in (e.get("fingerprints") or {}) if isinstance(e.get("fingerprints"), dict) else []:
                out.add(str(k))
    a = man.get("anchors")
    if isinstance(a, dict) and a.get("fingerprint"):
        out.add(str(a["fingerprint"]))
    try:
        for r in db.q("SELECT DISTINCT grouping_fp FROM placed_lines WHERE business_id=? AND withdrawn_at IS NULL "
                      "AND closed_at IS NULL AND grouping_fp!=''", (b["id"],)):
            out.add(str(r["grouping_fp"]))
    except Exception:
        pass
    return out


def prune(b: dict, *, now: float | None = None, force: bool = False) -> list[str]:
    """Remove the members folders of older rule ids nothing needs (_in_use) once their newest file is older than keep_s(b)."""
    removed: list[str] = []
    try:
        if not b or not b.get("folder") or not enabled():
            return removed
        from . import line_items
        now = time.time() if now is None else now
        if not force and now - _pruned.get(b["id"], 0.0) < PRUNE_EVERY_S:
            return removed
        if len(_pruned) > 4096:
            _pruned.clear()
        _pruned[b["id"]] = now
        base = pathlib.Path(b["folder"]) / line_items.MEMBERS_DIR
        if base.is_symlink() or not base.is_dir():
            return removed
        keep = _in_use(b)
        if not keep:
            return removed
        horizon = keep_s(b)
        for d in base.iterdir():
            if d.is_symlink() or not d.is_dir() or not line_items.FP_RE.match(d.name) or d.name in keep:
                continue
            try:
                newest = max((p.stat().st_mtime for p in d.iterdir() if p.is_file() and not p.is_symlink()),
                             default=d.stat().st_mtime)
            except OSError:
                continue
            if now - newest < horizon:
                continue
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d.name)
        if removed:
            cache_clear()
            events.emit("supervisor", f"removed the line items of {len(removed)} older grouping rule(s) nothing uses "
                        f"any more (kept {int(horizon // 86400)} days): {', '.join(removed)}", business_id=b["id"])
    except Exception as e:
        _log(b, "the older line items could not be pruned", e)
    return removed



def view_words() -> dict:
    """The words the pages draw a line's items and counted sales with."""
    return {k: WORDS[k] for k in ("items_label", "items_none", "sales_label", "sales_none", "item_cols", "item_tips",
                                  "sale_cols", "link", "items_tip", "cost_tip", "on_menus", "close")}


def trace_view(b: dict) -> dict | None:
    """The page's line: {format, label, tip, rule_id} — None for a legacy business (the page as it was)."""
    tr = trace(b)
    if tr["format"] == "legacy":
        return None
    return {"format": tr["format"], "label": tr["label"], "tip": tr["tip"], "rule_id": tr["rule_id"]}


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _keys(keys: str, key: list[str] | None) -> list[str]:
    out = [k for k in (key or []) if k]
    out += [k for k in (keys or "").split(",") if k]
    return list(dict.fromkeys(out))[:KEYS_MAX]


@router.get("/api/businesses/{bid}/lines")
def get_lines(bid: str, table: str = "current_menu", keys: str = ""):
    """The venue items behind line keys: {trace, words, lines: {key: line}} — `table` menus | current_menu, `keys` comma-separated (a key holding a comma: ask one at a time, `key=`)."""
    b = _biz(bid)
    if table not in ("menus", "current_menu"):
        raise HTTPException(422, {"errors": ["table: menus | current_menu"]})
    return {"trace": trace_view(b), "words": view_words(), "lines": resolve(b, table, _keys(keys, None))}


@router.get("/api/businesses/{bid}/lines/one")
def get_line(bid: str, key: str = "", table: str = "menus", items: str = ""):
    """One line key in full: its items (up to KEYS_MAX with `items=all`), the raw sales counted for it, and the history menus the line appears on."""
    b = _biz(bid)
    if not key:
        raise HTTPException(422, {"errors": ["key: the line key"]})
    if table not in ("menus", "current_menu"):
        raise HTTPException(422, {"errors": ["table: menus | current_menu"]})
    most = KEYS_MAX if items == "all" else ITEMS_SHOWN
    got = resolve(b, table, [key], items_max=most).get(key)
    return {"trace": trace_view(b), "words": view_words(), "key": key, "line": got,
            "sales": sales_of(b, key), "menus": menus_of_line(b, line_of(key))}
