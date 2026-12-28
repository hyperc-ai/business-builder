from __future__ import annotations

import csv
import gzip
import json
import math
import os
import pathlib
import threading
import time
from typing import Any, Iterable

from . import db
from . import workflow_schema

CALIBRATION: dict[str, Any] = {
    "substitute_cost_tolerance": 0.05,
    "items_max": 500,
    "alternates_max": 20,
    "sold_max": 2000,
    "relocate_rows_max": 5_000_000,
}

IDENTITIES = ("planned", "exact", "not_kept")
BACKFILL_META = "placed_lines_backfilled"
CSV_NAME = "placed_lines.csv"
CSV_COLUMNS = ("trade_id", "menu_seq", "key", "line", "qty", "unit_cost", "venue", "venue_item_ids", "items",
               "rule_id", "instrument_seq", "placed_at", "identity", "withdrawn_at", "sold_units", "sold",
               "closed_at", "position_ids", "placed_as")
ITEM_FIELDS = ("venue_item_id", "units", "unit_cost", "title", "url")
EPS = 1e-9
BATCH = 65536
MEMBER_COLS = ("menu", "T", "key", "li_line", "li_rank", "venue", "venue_item_id", "units", "unit_cost", "title", "url")
DONE = ("settled", "cancelled", "closed")

WORDS = {
    "csv_note": "kept for a future P34 replay; never submitted",
    "own": "Your own orders are matched exactly — the placed items are known.",
    "own_some": "{n} of your {total} placed lines do not say which items were bought.",
    "unmatched": "an outcome marked as your own trade has no placed line: menu {menu}, item “{key}”",
    "named_missing": ("lines[{i}] ({key}): the instrument says an order names the items it buys — give "
                      "identity.items (venue_item_id, units) for all {qty} units of this line ({got} named)"),
    "card.exact": "The {n} item{s} bought — confirmed by the venue",
    "card.planned": "The {n} item{s} this order buys (the cheapest of the line first — not confirmed by the venue yet)",
    "card.named": "The {n} item{s} this order names",
    "card.more": "… and {n} more",
    "card.short": "{n} of the {q} units have no item named",
    "unmatched_qty": ("an outcome marked as your own trade is not at the quantity placed: menu {menu}, item “{key}” "
                      "({qty} — {placed} placed)"),
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS placed_lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  trade_id INTEGER NOT NULL,
  menu_id TEXT,
  menu_seq INTEGER,
  key TEXT NOT NULL,
  line TEXT NOT NULL DEFAULT '',
  qty REAL,
  unit_cost REAL,
  venue TEXT NOT NULL DEFAULT '',
  items TEXT NOT NULL DEFAULT '[]',
  grouping_fp TEXT NOT NULL DEFAULT '',
  instrument_seq INTEGER,
  placed_at REAL,
  position_ids TEXT NOT NULL DEFAULT '[]',
  identity TEXT NOT NULL DEFAULT 'planned',
  withdrawn_at REAL,
  sold TEXT NOT NULL DEFAULT '[]',
  closed_at REAL,
  trade_keys TEXT NOT NULL DEFAULT '[]',
  detail TEXT NOT NULL DEFAULT '{}',
  updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS placed_lines_trade_key ON placed_lines(business_id, trade_id, key);
CREATE INDEX IF NOT EXISTS placed_lines_business ON placed_lines(business_id, withdrawn_at, identity);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("placed_lines",) if t not in workflow_schema.BUSINESS_TABLES))

_backfilled: set[str] = set()



def enabled() -> bool:
    return os.environ.get("HCB_LINE_ITEMS", "").strip().lower() != "off"


def _log(bid: Any, what: str, e: BaseException) -> None:
    try:
        from . import events
        events.emit("error", f"own placed lines: {what}: {e}", business_id=str(bid) if bid else None)
    except Exception:
        pass


def _f(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _n(v: float | None) -> Any:
    return int(v) if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53 else v


def _text(v: Any, cap: int = 1024) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, float):
        if v != v:
            return ""
        return str(_n(v))[:cap]
    return str(v).strip()[:cap]


def _json(v: Any, default: Any) -> Any:
    if isinstance(v, (list, dict)):
        return v
    out = db.jload(v, None) if isinstance(v, str) else None
    return out if isinstance(out, type(default)) else default


def _cal(key: str) -> Any:
    return CALIBRATION[key]


def _item(raw: Any) -> dict | None:
    """One venue item as it is kept: {venue_item_id, units, unit_cost?, title?, url?} — None without an id."""
    if not isinstance(raw, dict):
        return None
    iid = _text(raw.get("venue_item_id"), 512)
    if not iid:
        return None
    units = _f(raw.get("units"))
    out: dict[str, Any] = {"venue_item_id": iid, "units": _n(units if units is not None and units > 0 else 1.0)}
    cost = _f(raw.get("unit_cost"))
    if cost is not None:
        out["unit_cost"] = cost
    for k, cap in (("title", 300), ("url", 2000)):
        s = _text(raw.get(k), cap)
        if s:
            out[k] = s
    for k in ("rank", "confirmed", "substitute", "same_line"):
        if raw.get(k) not in (None, ""):
            out[k] = raw[k]
    return out


def _items(raw: Any) -> list[dict]:
    out, seen = [], set()
    for r in raw if isinstance(raw, list) else []:
        it = _item(r)
        if it and it["venue_item_id"] not in seen:
            seen.add(it["venue_item_id"])
            out.append(it)
    return out


def _units(items: Iterable[dict]) -> float:
    return float(sum(_f(i.get("units")) or 0.0 for i in items))


def _cost(items: Iterable[dict]) -> float | None:
    """The unit cost of buying `items` together (None when a cost is missing)."""
    tot = units = 0.0
    for i in items:
        c, u = _f(i.get("unit_cost")), _f(i.get("units")) or 0.0
        if c is None:
            return None
        tot += c * u
        units += u
    return tot / units if units > EPS else None


def _parse(r: dict) -> dict:
    r = dict(r)
    r["items"] = _json(r.get("items"), [])
    r["sold"] = _json(r.get("sold"), [])
    r["position_ids"] = _json(r.get("position_ids"), [])
    r["trade_keys"] = _json(r.get("trade_keys"), [])
    r["detail"] = _json(r.get("detail"), {})
    return r


def _rows(bid: str, *, trade_id: int | None = None, live: bool = False, limit: int | None = None) -> list[dict]:
    sql, args = "SELECT * FROM placed_lines WHERE business_id=?", [bid]
    if trade_id is not None:
        sql += " AND trade_id=?"
        args.append(int(trade_id))
    if live:
        sql += " AND withdrawn_at IS NULL"
    sql += " ORDER BY id DESC"
    if limit is not None:
        sql += f" LIMIT {max(1, int(limit))}"
    return [_parse(r) for r in db.q(sql, args)]


def _save(row_id: int, **fields: Any) -> None:
    for k in ("items", "sold", "position_ids", "trade_keys", "detail"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = db.jdump(fields[k])
    fields["updated_at"] = time.time()
    db.update("placed_lines", "id", row_id, fields)


def _line_of_key(key: str) -> str:
    head, sep, tail = str(key).rpartition("@")
    return head if sep and head and tail and len(tail) <= 64 else ""



def built(b: dict | None) -> dict:
    out: dict[str, Any] = {"fp": "", "seq": None, "section": None}
    if not b or not enabled():
        return out
    asked = False
    try:
        from . import instrument
        fn = getattr(instrument, "line_items_of", None)
        if fn is not None:
            asked = True
            got = fn(b, built=True)
            if isinstance(got, dict):
                out.update(fp=str(got.get("fingerprint") or ""), seq=got.get("seq"),
                           section=got.get("section") if isinstance(got.get("section"), dict) else None)
    except Exception:
        asked = False
    if not asked:
        try:
            from . import line_items
            entry = ((line_items.read_manifest(b.get("folder") or "") or {}).get("tables") or {}).get("current_menu")
            if isinstance(entry, dict):
                out.update(fp=str(entry.get("fingerprint") or ""), seq=entry.get("instrument_seq"))
        except Exception:
            pass
    return out


def _members_file(folder: Any, fp: str, table: str) -> pathlib.Path | None:
    if not folder or not fp:
        return None
    try:
        from . import line_items
        return line_items.members_path(folder, fp, table)
    except Exception:
        return None


def _member_row(r: dict) -> dict | None:
    iid = _text(r.get("venue_item_id"), 512)
    if not iid:
        return None
    out = {"menu": _text(r.get("menu"), 128), "key": _text(r.get("key"), 4096), "line": _text(r.get("li_line"), 2048),
           "rank": _f(r.get("li_rank")), "venue": _text(r.get("venue"), 200), "venue_item_id": iid,
           "units": _f(r.get("units")) or 1.0, "unit_cost": _f(r.get("unit_cost")), "T": _f(r.get("T")),
           "title": _text(r.get("title"), 300), "url": _text(r.get("url"), 2000)}
    return out


def read_members(path: pathlib.Path | None, *, keys: Iterable[str] | None = None,
                 item_ids: Iterable[str] | None = None, rows_max: int | None = None) -> list[dict]:
    """The rows of a members file (parquet, else csv.gz) whose `key` is in `keys` or whose `venue_item_id` is in `item_ids` (both None: every row) — the columns MEMBER_COLS only, read in batches."""
    if path is None:
        return []
    want_k = {str(k) for k in keys} if keys is not None else None
    want_i = {str(i) for i in item_ids} if item_ids is not None else None
    if (want_k is not None and not want_k) and (want_i is None or not want_i):
        return []
    if (want_i is not None and not want_i) and want_k is None:
        return []

    def keep(r: dict) -> bool:
        if want_k is None and want_i is None:
            return True
        return (want_k is not None and _text(r.get("key"), 4096) in want_k) or \
            (want_i is not None and _text(r.get("venue_item_id"), 512) in want_i)
    out: list[dict] = []
    try:
        if path.name.endswith(".parquet"):
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(str(path), pre_buffer=False)
            if rows_max is not None and pf.metadata.num_rows > rows_max:
                return []
            cols = [c for c in MEMBER_COLS if c in pf.schema_arrow.names]
            if "venue_item_id" not in cols:
                return []
            for batch in pf.iter_batches(batch_size=BATCH, columns=cols):
                d = batch.to_pydict()
                n = batch.num_rows
                ks = d.get("key") or [None] * n
                ids = d["venue_item_id"]
                for i in range(n):
                    if want_k is not None or want_i is not None:
                        if not ((want_k is not None and _text(ks[i], 4096) in want_k) or
                                (want_i is not None and _text(ids[i], 512) in want_i)):
                            continue
                    row = _member_row({c: d[c][i] for c in cols})
                    if row:
                        out.append(row)
        else:
            with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    if rows_max is not None and n > rows_max:
                        return []
                    if keep(r):
                        row = _member_row(r)
                        if row:
                            out.append(row)
    except Exception:
        return []
    return out


def _ranked(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (r["rank"] if r.get("rank") is not None else math.inf,
                                       r["unit_cost"] if r.get("unit_cost") is not None else math.inf,
                                       r["venue_item_id"]))


def _as_item(m: dict) -> dict:
    out: dict[str, Any] = {"venue_item_id": m["venue_item_id"], "units": _n(float(m.get("units") or 1.0))}
    if m.get("unit_cost") is not None:
        out["unit_cost"] = m["unit_cost"]
    if m.get("rank") is not None:
        out["rank"] = _n(float(m["rank"]))
    for k in ("title", "url"):
        if m.get(k):
            out[k] = m[k]
    return out



def take(items: list[dict], q: float) -> list[dict]:
    """The first items of `items` (their order: the cheapest first) whose units sum to q."""
    out: list[dict] = []
    left = float(q)
    for it in items:
        if left <= EPS:
            break
        u = _f(it.get("units")) or 0.0
        if u <= EPS:
            continue
        if u > left + EPS:
            out.append({**it, "units": _n(left)})
            left = 0.0
        else:
            out.append(dict(it))
            left -= u
    return out


def resolve(planned: list[dict], q: float, *, live: list[dict] | None = None, unit_cost: float | None = None,
            tolerance: float | None = None) -> dict:
    tol = float(_cal("substitute_cost_tolerance") if tolerance is None else tolerance)
    chosen = take(planned, q)
    ref = unit_cost if unit_cost is not None and unit_cost > 0 else _cost(chosen)
    out = {"items": chosen, "qty": _units(chosen), "substituted": [], "dropped": [], "reduced": False,
           "alternates": []}
    spare = [i for i in planned if i["venue_item_id"] not in {c["venue_item_id"] for c in chosen}]
    if live is None:
        short = float(q) - out["qty"]
        out["reduced"] = short > EPS
        out["alternates"] = spare[:int(_cal("alternates_max"))]
        return out
    by = {i["venue_item_id"]: i for i in live}
    kept: list[dict] = []
    lost: list[tuple[dict, str]] = []
    for it in chosen:
        now = by.get(it["venue_item_id"])
        was, cost = _f(it.get("unit_cost")), _f(now.get("unit_cost")) if now else None
        if now is None:
            lost.append((it, "gone"))
        elif was is not None and cost is not None and cost > was * (1.0 + tol) + EPS:
            lost.append((it, "repriced"))
        else:
            kept.append({**it, **({"unit_cost": cost} if cost is not None else {})})
    used = {i["venue_item_id"] for i in chosen}
    cands = [i for i in live if i["venue_item_id"] not in used]
    need = float(q) - _units(kept)
    for it, why in lost:
        out["dropped"].append({"venue_item_id": it["venue_item_id"], "why": why})
    while need > EPS and cands:
        c = cands.pop(0)
        u = _f(c.get("units")) or 0.0
        if u <= EPS or u > need + EPS:
            continue
        trial = kept + [{**c, "substitute": True, "same_line": True}]
        cost = _cost(trial)
        if ref is not None and cost is not None and cost > ref * (1.0 + tol) + EPS:
            cands.insert(0, c)
            break
        kept = trial
        need -= u
        gone = lost[len(out["substituted"])][0]["venue_item_id"] if len(out["substituted"]) < len(lost) else ""
        why = lost[len(out["substituted"])][1] if len(out["substituted"]) < len(lost) else "more units"
        out["substituted"].append({"gone": gone, "by": c["venue_item_id"], "why": why})
    out["items"] = kept
    out["qty"] = _units(kept)
    out["reduced"] = float(q) - out["qty"] > EPS
    out["alternates"] = cands[:int(_cal("alternates_max"))]
    return out


def _identity(t: dict, key: str) -> dict | None:
    """The identity the proposal carries for `key` (its lines of that key together, in line order) — None when no line of it names an item."""
    venue = line = ""
    rule = ""
    items: list[dict] = []
    for ln in t.get("lines") or []:
        if not isinstance(ln, dict) or str(ln.get("key")) != key or not isinstance(ln.get("identity"), dict):
            continue
        ident = ln["identity"]
        venue = venue or _text(ident.get("venue"), 200)
        line = line or _text(ident.get("line"), 2048)
        rule = rule or _text(ident.get("rule_id"), 64)
        items += [i for i in _items(ident.get("items")) if i["venue_item_id"] not in {x["venue_item_id"] for x in items}]
    if not items and not line and not venue:
        return None
    return {"venue": venue, "line": line, "items": items, "rule_id": rule}


def _line_cost(t: dict, key: str) -> float | None:
    tot = units = 0.0
    for ln in t.get("lines") or []:
        if isinstance(ln, dict) and str(ln.get("key")) == key:
            q, c = _f(ln.get("qty")), _f(ln.get("unit_cost"))
            if q and c is not None:
                tot += q * c
                units += q
    return tot / units if units > EPS else None


def order_items(b: dict, t: dict, key: str, qty: float, *, rule: dict | None = None) -> dict:
    out: dict[str, Any] = {"items": [], "qty": 0.0, "substituted": [], "dropped": [], "reduced": False,
                           "alternates": [], "venue": "", "line": "", "source": "", "fp": "", "seq": None}
    try:
        key = str(key)
        rule = rule if rule is not None else built(b)
        fp = str(rule.get("fp") or "")
        out.update(fp=fp, seq=rule.get("seq"))
        ident = _identity(t, key)
        path = _members_file((b or {}).get("folder"), fp, "current_menu")
        members = _ranked(read_members(path, keys=[key])) if path else []
        later = False
        if path and members:
            try:
                later = path.stat().st_mtime > float(t.get("created_at") or 0) + 1.0
            except OSError:
                later = False
        cost = _line_cost(t, key)
        named = _member_named(rule)
        if named:
            later, members = False, (members if ident and ident["items"] else [])
        if ident and ident["items"]:
            live = [_as_item(m) for m in members] if later else None
            got = resolve(ident["items"], qty, live=live, unit_cost=cost)
            if live is None and got["reduced"] and members and not named:
                more = [_as_item(m) for m in members
                        if m["venue_item_id"] not in {i["venue_item_id"] for i in ident["items"]}]
                got = resolve(ident["items"] + more, qty, unit_cost=cost)
            out.update(got, venue=ident["venue"] or (members[0]["venue"] if members else ""),
                       line=ident["line"] or (members[0]["line"] if members else ""), source="proposal")
        elif members:
            got = resolve([_as_item(m) for m in members], qty, unit_cost=cost)
            out.update(got, venue=members[0]["venue"], line=members[0]["line"], source="members")
        elif ident:
            out.update(venue=ident["venue"], line=ident["line"], source="proposal")
        cap = int(_cal("items_max"))
        if len(out["items"]) > cap:
            out["cut"] = len(out["items"]) - cap
            out["items"] = out["items"][:cap]
    except Exception as e:
        _log((b or {}).get("id"), "the items of a line could not be told", e)
    return out


def _member_named(rule: dict | None) -> bool:
    """The built rule says an order NAMES the items it buys (a buy venue's `order` is member_named)."""
    try:
        sec = (rule or {}).get("section") or {}
        return any(v.get("order") == "member_named" and v.get("side") in ("buy", "both")
                   for v in sec.get("venues") or [] if isinstance(v, dict))
    except Exception:
        return False


def named_missing(b: dict, lines: list) -> list[str]:
    try:
        if not enabled() or not isinstance(lines, list) or not b:
            return []
        rule = built(b)
        if not rule["fp"] or not _member_named(rule):
            return []
        out = []
        for i, ln in enumerate(lines):
            if not isinstance(ln, dict):
                continue
            q = _f(ln.get("qty"))
            if not q or q <= 0:
                continue
            ident = ln.get("identity") if isinstance(ln.get("identity"), dict) else {}
            got = _units(_items(ident.get("items")))
            if got < q - EPS:
                out.append(WORDS["named_missing"].format(i=i, key=_text(ln.get("key"), 120), qty=_n(q), got=_n(got)))
        return out[:20]
    except Exception as e:
        _log((b or {}).get("id"), "a proposal's named items could not be checked", e)
        return []


def card_items(b: dict, t: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        if not enabled() or not b or not t:
            return out
        rule = built(b)
        placed = placed_view(b["id"], int(t["id"])) if t.get("committed_at") else {}
        named = _member_named(rule)
        cap = 12
        for ln in t.get("lines") or []:
            if not isinstance(ln, dict) or ln.get("key") in (None, ""):
                continue
            key = str(ln["key"])
            if key in out:
                continue
            q = _f(ln.get("qty")) or 0.0
            kept = placed.get(key)
            if kept and kept.get("items"):
                items, kind = kept["items"], "exact" if kept.get("identity") == "exact" else "planned"
            elif kept:
                continue
            else:
                if not rule["fp"] and not isinstance(ln.get("identity"), dict):
                    continue
                got = order_items(b, t, key, q, rule=rule)
                items = got.get("items") or []
                kind = "named" if got.get("source") == "proposal" and named else "planned"
            if not items:
                continue
            n = len(items)
            short = q - _units(items)
            out[key] = {"words": WORDS[f"card.{kind}"].format(n=n, s="" if n == 1 else "s"),
                        "list": [{k: i[k] for k in ITEM_FIELDS if k in i} for i in items[:cap]],
                        "more": WORDS["card.more"].format(n=n - cap) if n > cap else "",
                        "note": WORDS["card.short"].format(n=_n(short), q=_n(q)) if short > EPS and q > EPS else ""}
    except Exception as e:
        _log((b or {}).get("id"), "a portfolio's items could not be listed", e)
    return out


def fill_identity(b: dict, lines: list) -> list:
    try:
        if not enabled() or not isinstance(lines, list) or not b:
            return lines
        rule = built(b)
        if not rule["fp"] or _member_named(rule):
            return lines
        path = _members_file(b.get("folder"), rule["fp"], "current_menu")
        if path is None:
            return lines
        want = [str(ln["key"]) for ln in lines if isinstance(ln, dict) and ln.get("key") not in (None, "")
                and not isinstance(ln.get("identity"), dict)]
        if not want:
            return lines
        by: dict[str, list[dict]] = {}
        for m in read_members(path, keys=want):
            by.setdefault(m["key"], []).append(m)
        used: dict[str, float] = {}
        out = []
        cap = int(_cal("items_max"))
        for ln in lines:
            k = str(ln.get("key")) if isinstance(ln, dict) and ln.get("key") not in (None, "") else ""
            q = _f(ln.get("qty")) if isinstance(ln, dict) else None
            if not k or k not in by or isinstance(ln.get("identity"), dict) or not q or q <= 0:
                out.append(ln)
                continue
            ranked = [_as_item(m) for m in _ranked(by[k])]
            skip = used.get(k, 0.0)
            both = take(ranked, skip + q)
            mine = both[len(take(ranked, skip)):] if skip > EPS else both
            used[k] = skip + q
            if not mine:
                out.append(ln)
                continue
            out.append({**ln, "identity": {"venue": by[k][0]["venue"], "line": by[k][0]["line"],
                                           "items": mine[:cap], "rule_id": rule["fp"]}})
        return out
    except Exception as e:
        _log((b or {}).get("id"), "a proposal's items were not filled", e)
        return lines



def freeze(b: dict, t: dict, plan: list[tuple[str, float]]) -> int:
    """What placing `plan` ([(key, qty)]) of portfolio `t` bought, line by line → rows written."""
    try:
        if not enabled() or not b or not t or not plan:
            return 0
        _ensure_backfill(b, skip_trade=int(t["id"]))
        return _freeze(b, t, plan, time.time())
    except Exception as e:
        _log((b or {}).get("id"), f"portfolio #{(t or {}).get('id')} — its placed items were not kept", e)
        return 0


def _menu_seq(menu_id: Any) -> int | None:
    if menu_id in (None, ""):
        return None
    try:
        r = db.q1("SELECT seq FROM menus WHERE id=?", (menu_id,))
        return int(r["seq"]) if r and r.get("seq") is not None else None
    except Exception:
        return None


def _freeze(b: dict, t: dict, plan: list[tuple[str, float]], now: float, *, rule: dict | None = None,
            known: dict | None = None, backfilled: bool = False) -> int:
    bid, tid = b["id"], int(t["id"])
    rule = rule if rule is not None else (built(b) if not backfilled else {"fp": "", "seq": None})
    menu_id = t.get("menu_id")
    seq = _menu_seq(menu_id)
    n = 0
    with db._write_lock:
        have = {r["key"]: r for r in _rows(bid, trade_id=tid)}
        for key, qty in plan:
            key = str(key)
            q = _f(qty)
            if not key or q is None or q <= 0:
                continue
            old = have.get(key)
            if old and old.get("withdrawn_at") is None:
                continue
            if backfilled:
                ident = _identity(t, key) or {}
                got = {"items": take(ident.get("items") or [], q), "venue": ident.get("venue") or "",
                       "line": ident.get("line") or "", "source": "backfill", "substituted": [], "dropped": [],
                       "reduced": False, "alternates": [], "fp": ident.get("rule_id") or "", "seq": None}
                extra = (known or {}).get(key) or []
                if extra:
                    got["items"] = extra
            else:
                got = order_items(b, t, key, q, rule=rule)
            items = got["items"]
            fp = str(got.get("fp") or "")
            line = got["line"] or (_line_of_key(key) if fp else "") or key
            detail: dict[str, Any] = {"source": got["source"]}
            for k in ("substituted", "dropped", "alternates"):
                if got.get(k):
                    detail[k] = got[k]
            short = q - _units(items)
            if items and short > EPS:
                detail["short"] = _n(short)
            if got.get("cut"):
                detail["cut"] = got["cut"]
            if backfilled:
                identity = "exact" if items and (known or {}).get(key) else ("planned" if items else "not_kept")
            else:
                identity = "planned" if items else "not_kept"
                one = _one_item_line(rule, key) if not items else ""
                if one:
                    items = [{"venue_item_id": one, "units": _n(q), "unit_cost": _line_cost(t, key)}]
                    identity, line = "exact", one
                    fp = fp or str(rule.get("fp") or "")
                    detail["source"] = "line"
            row = {"business_id": bid, "trade_id": tid, "menu_id": menu_id, "menu_seq": seq, "key": key, "line": line,
                   "qty": q, "unit_cost": _line_cost(t, key), "venue": got["venue"], "items": db.jdump(items),
                   "grouping_fp": fp, "instrument_seq": got.get("seq"),
                   "placed_at": float(t.get("committed_at") or now) if backfilled else now,
                   "position_ids": "[]", "identity": identity, "withdrawn_at": None, "sold": "[]", "closed_at": None,
                   "trade_keys": db.jdump([key]), "detail": db.jdump(detail), "updated_at": now}
            if old:
                row.pop("business_id")
                db.update("placed_lines", "id", old["id"], row)
            else:
                db.insert("placed_lines", row)
            n += 1
    return n


def _one_item_line(rule: dict | None, key: str) -> str:
    try:
        sec = (rule or {}).get("section")
        if not isinstance(sec, dict) or not (rule or {}).get("fp"):
            return ""
        from . import line_items
        if line_items.match_kind(sec) != "same_listing":
            return ""
        line = _line_of_key(key)
        return "" if not line or line.startswith("~") else line
    except Exception:
        return ""


def withdraw(b: dict, t: dict) -> None:
    try:
        if not enabled() or not b or not t:
            return
        db.x("UPDATE placed_lines SET withdrawn_at=?, updated_at=? WHERE business_id=? AND trade_id=? AND "
             "withdrawn_at IS NULL", (time.time(), time.time(), b["id"], int(t["id"])))
    except Exception as e:
        _log((b or {}).get("id"), f"portfolio #{(t or {}).get('id')} — its placed items were not marked", e)



def reported_items(position: dict | None) -> list[dict]:
    """The venue items a position report names: `detail.items` [{venue_item_id, units, unit_cost}], else `detail.venue_item_ids`, else `detail.venue_item_id` (the position's whole quantity)."""
    d = (position or {}).get("detail")
    d = _json(d, {}) if not isinstance(d, dict) else d
    out = _items(d.get("items"))
    if out:
        return out
    ids = d.get("venue_item_ids")
    if isinstance(ids, list):
        got = [_text(i, 512) for i in ids if i not in (None, "") and not isinstance(i, bool)]
        got = list(dict.fromkeys(i for i in got if i))
        if got:
            return [{"venue_item_id": i, "units": 1} for i in got]
    one = _text(d.get("venue_item_id"), 512)
    if one:
        q = _f((position or {}).get("qty"))
        return [{"venue_item_id": one, "units": _n(q if q and q > 0 else 1.0)}]
    return []


def _row_for(bid: str, position: dict, ids: Iterable[str] = ()) -> dict | None:
    tid, key = position.get("trade_id"), str(position.get("key") or "")
    if tid in (None, ""):
        return None
    try:
        rows = _rows(bid, trade_id=int(tid), live=True)
    except (TypeError, ValueError):
        return None
    pid = str(position.get("id") or "")
    ids = set(ids)
    mine = [r for r in rows if key and (key in r["trade_keys"] or r["key"] == key)]
    if not mine and not key:
        mine = [r for r in rows if pid and pid in r["position_ids"]] or (rows if len(rows) == 1 else [])
    if len(mine) > 1 and ids:
        hit = [r for r in mine if ids & {i["venue_item_id"] for i in r["items"]}]
        mine = hit or mine
    if len(mine) > 1 and pid:
        hit = [r for r in mine if pid in r["position_ids"]]
        mine = hit or mine
    return mine[-1] if mine else None


def confirm(b: dict, position: dict) -> None:
    """A position report carried the venue's item ids: the placed line it belongs to says exactly which items are held."""
    try:
        if not enabled() or not b or not isinstance(position, dict):
            return
        got = reported_items(position)
        if not got:
            return
        bid = b["id"]
        with db._write_lock:
            row = _row_for(bid, position, [i["venue_item_id"] for i in got])
            if not row:
                return
            items = [dict(i) for i in row["items"]]
            by = {i["venue_item_id"]: i for i in items}
            detail = dict(row["detail"])
            spare = {i.get("venue_item_id") for i in detail.get("alternates") or [] if isinstance(i, dict)}
            for g in got:
                it = by.get(g["venue_item_id"])
                if it is not None:
                    it["confirmed"] = True
                    if g.get("unit_cost") is not None:
                        it["unit_cost"] = g["unit_cost"]
                    continue
                new = {**g, "confirmed": True}
                if items:
                    new["substitute"] = True
                    new["same_line"] = g["venue_item_id"] in spare
                items.append(new)
                by[new["venue_item_id"]] = new
            done = [i for i in items if i.get("confirmed")]
            q = _f(row.get("qty")) or 0.0
            identity = row["identity"]
            if _units(done) >= q - EPS or all(i.get("confirmed") for i in items):
                left = [i["venue_item_id"] for i in items if not i.get("confirmed")]
                if left:
                    detail["replaced"] = list(dict.fromkeys([*(detail.get("replaced") or []), *left]))[:200]
                items = done
                identity = "exact"
                detail.pop("short", None)
            pids = list(row["position_ids"])
            pid = str(position.get("id") or "")
            if pid and pid not in pids:
                pids.append(pid)
            _save(row["id"], items=items[:int(_cal("items_max"))], identity=identity, position_ids=pids[-500:],
                  detail=detail)
    except Exception as e:
        _log((b or {}).get("id"), "a position report's item ids were not kept", e)


def _exit_fills(bid: str, pid: str) -> list[dict]:
    """The exit system's confirmed fills of a position (execution's `exit_prices`) — [] when that table is not there."""
    try:
        rows = db.q("SELECT id, venue, ts, price, qty, data FROM exit_prices WHERE business_id=? AND position_id=? "
                    "AND kind='fill' AND status='confirmed' AND mode!='dry' ORDER BY id", (bid, pid))
    except Exception:
        return []
    out = []
    for r in rows:
        d = db.jload(r.get("data"), {}) or {}
        fid = _text(d.get("fill_id"), 512) if isinstance(d, dict) else ""
        out.append({"at": _f(r.get("ts")), "venue": _text(r.get("venue"), 200), "units": _f(r.get("qty")) or 0.0,
                    "price": _f(r.get("price")), "fill_id": fid or f"exit:{r['id']}",
                    "venue_item_id": _text(d.get("venue_item_id"), 512) if isinstance(d, dict) else ""})
    return out


def _all_done(row: dict, pids: list[str]) -> bool:
    if not pids:
        return False
    marks = ",".join("?" * len(pids))
    live = db.q1(f"SELECT COUNT(*) n FROM positions WHERE id IN ({marks}) AND status NOT IN (?,?,?) "
                 "AND gone_at IS NULL", (*pids, *DONE))
    return bool(live) and not live["n"]


def _brought(e: dict) -> float | None:
    """What a unit of an entry without a fill id brought on average, by the results the reports gave (`derived`)."""
    last = e.get("last")
    if not last:
        return _f(e.get("price")) if e.get("price_basis") == "derived" else None
    n, price, before = _f(last.get("units")) or 0.0, _f(last.get("price")), _f(last.get("before"))
    rest = max(0.0, (_f(e.get("units")) or 0.0) - n)
    if not last.get("derived") or price is None or n <= EPS or (rest > EPS and before is None):
        return None
    return (n * price + rest * (before or 0.0)) / (n + rest)


def sold(b: dict, position: dict, fill: dict) -> None:
    """An own sale of a placed line."""
    try:
        if not enabled() or not b or not isinstance(position, dict):
            return
        fill = fill if isinstance(fill, dict) else {}
        bid, pid = b["id"], str(position.get("id") or "")
        with db._write_lock:
            row = _row_for(bid, position, [_text(fill.get("venue_item_id"), 512)] if fill.get("venue_item_id") else ())
            if not row:
                return
            now = time.time()
            entries = [dict(e) for e in row["sold"] if isinstance(e, dict)]
            seen = {(e.get("fill_id"), e.get("position_id")) for e in entries if e.get("fill_id")}
            d = position.get("detail")
            d = d if isinstance(d, dict) else _json(d, {})
            item = _text(d.get("venue_item_id"), 512)
            detail = dict(row["detail"])

            def add(e: dict) -> None:
                fid = _text(e.get("fill_id"), 512)
                u = _f(e.get("units")) or 0.0
                if not fid or (fid, pid) in seen or u <= EPS:
                    return
                seen.add((fid, pid))
                entries.append({"at": _f(e.get("at")) or now, "venue": _text(e.get("venue"), 200),
                                "venue_item_id": _text(e.get("venue_item_id"), 512) or item, "units": _n(u),
                                "price": _f(e.get("price")), "fill_id": fid, "position_id": pid})
            if pid:
                for e in _exit_fills(bid, pid):
                    add(e)
            for e in fill.get("fills") if isinstance(fill.get("fills"), list) else []:
                if isinstance(e, dict):
                    add({**e, "fill_id": e.get("fill_id") or e.get("order_id")})
            if not item:
                its = reported_items(position) or row["items"]
                if len(its) == 1:
                    item = _text(its[0].get("venue_item_id"), 512)
            gone = bool(fill.get("gone"))
            units = _f(fill.get("units"))
            if gone:
                if not any(e.get("kind") == "gone" and e.get("position_id") == pid for e in entries):
                    entries.append({"kind": "gone", "at": _f(fill.get("at")) or now, "venue": "",
                                    "venue_item_id": item, "units": _n(units or 0.0), "price": None, "fill_id": "",
                                    "position_id": pid})
            elif _text(fill.get("fill_id"), 512):
                add(fill)
            elif units and units > EPS:
                off = dict(detail.get("taken_off") or {})
                off[pid] = _n((_f(off.get(pid)) or 0.0) + units)
                detail["taken_off"] = off
            taken = _f((detail.get("taken_off") or {}).get(pid)) or 0.0
            mine = [e for e in entries if e.get("position_id") == pid and e.get("kind") != "gone"]
            filled = sum(_f(e.get("units")) or 0.0 for e in mine if e.get("fill_id"))
            bare = [e for e in mine if not e.get("fill_id")]
            rest = taken - filled
            entries = [e for e in entries if not (e.get("position_id") == pid and not e.get("fill_id")
                                                  and e.get("kind") != "gone")]
            if rest > EPS:
                given = _f(fill.get("price")) if not gone else None
                price = given if given is not None else (bare[0].get("price") if bare else None)
                one = {"at": (bare[0].get("at") if bare else None) or _f(fill.get("at")) or now,
                       "venue": (_text(fill.get("venue"), 200) if not gone else "")
                       or (bare[0].get("venue") if bare else ""),
                       "venue_item_id": item or (bare[0].get("venue_item_id") if bare else ""), "units": _n(rest),
                       "price": price, "fill_id": "", "position_id": pid}
                basis = (_text(fill.get("price_basis"), 40) if given is not None else "") or \
                    (bare[0].get("price_basis") if bare and given is None else "")
                if basis:
                    one["price_basis"] = basis
                if not bare or gone or not units:
                    last = bare[0].get("last") if bare else None
                else:
                    last = {"at": _f(fill.get("at")) or now, "units": _n(units), "price": given,
                            "derived": given is not None and basis == "derived", "before": _brought(bare[0])}
                if last:
                    one["last"] = last
                if price is None:
                    one["inferred"] = True
                entries.append(one)
            pids = list(row["position_ids"])
            if pid and pid not in pids:
                pids.append(pid)
            fields: dict[str, Any] = {"sold": entries[-int(_cal("sold_max")):], "position_ids": pids[-500:],
                                      "detail": detail}
            q = _f(row.get("qty")) or 0.0
            total = sum(_f(e.get("units")) or 0.0 for e in entries if e.get("kind") != "gone")
            if row.get("closed_at") is None and ((q > EPS and total >= q - EPS) or
                                                 (fill.get("closed") and _all_done(row, pids))):
                fields["closed_at"] = now
            _save(row["id"], **fields)
    except Exception as e:
        _log((b or {}).get("id"), "an own sale was not kept", e)


def own_fill_ids(bid: str, trade_id: int | None = None) -> list[str]:
    """Every VENUE fill id of the business's own sales (`trade_id`: of one portfolio) — for the kit's `tape(drop_ids=…)`: an own sale that also shows in the venue's public record is counted once."""
    try:
        if not enabled():
            return []
        out: set[str] = set()
        sql, args = "SELECT sold FROM placed_lines WHERE business_id=? AND sold NOT IN ('', '[]')", [bid]
        if trade_id is not None:
            sql, args = sql + " AND trade_id=?", [bid, int(trade_id)]
        for r in db.q(sql, tuple(args)):
            for e in _json(r["sold"], []):
                if isinstance(e, dict) and e.get("fill_id") and not str(e["fill_id"]).startswith("exit:"):
                    out.add(str(e["fill_id"]))
        return sorted(out)
    except Exception as e:
        _log(bid, "the own fill ids could not be read", e)
        return []



def _backfill_done(bid: str) -> bool:
    if bid in _backfilled:
        return True
    r = db.q1("SELECT CASE WHEN json_valid(meta) THEN json_extract(meta, '$." + BACKFILL_META + "') END v "
              "FROM businesses WHERE id=?", (bid,))
    if r is None or r["v"]:
        _backfilled.add(bid)
        return True
    return False


def _ensure_backfill(b: dict | str | None, *, skip_trade: int | None = None) -> None:
    try:
        bid = b if isinstance(b, str) else (b or {}).get("id")
        if not bid or not enabled() or _backfill_done(bid):
            return
        _backfill(bid, skip_trade=skip_trade)
    except Exception as e:
        _log(b if isinstance(b, str) else (b or {}).get("id"), "the earlier portfolios were not read", e)


def _backfill(bid: str, *, skip_trade: int | None = None) -> int:
    from . import portfolio
    n = 0
    with db._write_lock:
        if _backfill_done(bid):
            return 0
        b = db.business(bid)
        if not b:
            return 0
        now = time.time()
        have = {r["trade_id"] for r in db.q("SELECT DISTINCT trade_id FROM placed_lines WHERE business_id=?", (bid,))}
        trades = db.q("SELECT * FROM trades WHERE business_id=? AND committed_at IS NOT NULL AND status NOT IN "
                      "('expired','reverted','proposed','cart_ready') ORDER BY id", (bid,))
        for r in trades:
            if r["id"] in have or r["id"] == skip_trade:
                continue
            t = portfolio._parse(r)
            plan: dict[str, float] = {}
            for ln in portfolio.placement_lines(t):
                k, q = ln.get("key"), _f(ln.get("qty"))
                if k not in (None, "") and q and q > 0:
                    plan[str(k)] = plan.get(str(k), 0.0) + q
            if not plan:
                continue
            known: dict[str, list[dict]] = {}
            pos = db.q("SELECT id, key, qty, detail FROM positions WHERE business_id=? AND trade_id=?", (bid, r["id"]))
            for p in pos:
                got = reported_items(p)
                if got and p.get("key"):
                    cur = known.setdefault(str(p["key"]), [])
                    cur += [g for g in got if g["venue_item_id"] not in {c["venue_item_id"] for c in cur}]
            n += _freeze(b, t, list(plan.items()), now, known=known, backfilled=True)
            for p in pos:
                if p.get("key"):
                    db.x("UPDATE placed_lines SET position_ids=json_insert(position_ids, '$[#]', ?) WHERE "
                         "business_id=? AND trade_id=? AND key=? AND NOT EXISTS (SELECT 1 FROM "
                         "json_each(placed_lines.position_ids) j WHERE j.value=?)",
                         (p["id"], bid, r["id"], str(p["key"]), p["id"]))
        db.x("UPDATE businesses SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$."
             + BACKFILL_META + "', ?) WHERE id=?", (now, bid))
        _backfilled.add(bid)
    return n


def backfill(b: dict) -> int:
    try:
        if not enabled() or not b or not b.get("id"):
            return 0
        return _backfill(b["id"])
    except Exception as e:
        _log((b or {}).get("id"), "the earlier portfolios were not read", e)
        return 0



def _new_lines(folder: Any, fp: str, ids: set[str]) -> dict[str, dict]:
    votes: dict[str, dict[str, list]] = {}
    cap = int(_cal("relocate_rows_max"))
    for table in ("menus", "current_menu"):
        for m in read_members(_members_file(folder, fp, table), item_ids=ids, rows_max=cap):
            if not m["line"]:
                continue
            v = votes.setdefault(m["venue_item_id"], {}).setdefault(m["line"], [0, -math.inf, m])
            v[0] += 1
            t = m["T"] if m.get("T") is not None else -math.inf
            if t >= v[1]:
                v[1], v[2] = t, m
    out = {}
    for iid, lines_ in votes.items():
        line, (_n_, _t, m) = max(lines_.items(), key=lambda kv: (kv[1][0], kv[1][1], kv[0]))
        out[iid] = {"line": line, "menu": m["menu"], "key": m["key"] or f"{line}@{m['menu'] or '0'}",
                    "venue": m["venue"]}
    return out


def relocate(bid: str, fp: str) -> int:
    try:
        if not enabled() or not bid or not isinstance(fp, str) or not fp:
            return 0
        b = db.business(bid)
        if not b:
            return 0
        _ensure_backfill(b)
        changed = 0
        with db._write_lock:
            rows = [r for r in _rows(bid) if r["grouping_fp"] != fp and r["items"]]
            ids = {i["venue_item_id"] for r in rows for i in r["items"]}
            if not ids:
                return 0
            new = _new_lines(b.get("folder"), fp, ids)
            if not new:
                return 0
            now = time.time()
            for rid in sorted(r["id"] for r in rows):
                raw = db.q1("SELECT * FROM placed_lines WHERE id=?", (rid,))
                if not raw:
                    continue
                r = _parse(raw)
                if r["grouping_fp"] == fp or not r["items"]:
                    continue
                parts: dict[str, list[dict]] = {}
                for it in r["items"]:
                    to = new.get(it["venue_item_id"])
                    parts.setdefault(to["line"] if to else "", []).append(it)
                if set(parts) == {""}:
                    continue
                total = _units(r["items"]) or 1.0
                all_ids = {i["venue_item_id"] for i in r["items"]}
                split = len(parts) > 1
                reused = False
                for n_part, (line, its) in enumerate(sorted(parts.items(), key=lambda kv: (kv[0] == "", kv[0]))):
                    if line == "":
                        key, venue, line_id, rule = r["key"], r["venue"], r["line"], r["grouping_fp"]
                    else:
                        to = new[its[0]["venue_item_id"]]
                        key, venue, line_id, rule = to["key"], to["venue"] or r["venue"], line, fp
                    q = (_f(r.get("qty")) or 0.0) * (_units(its) / total) if split else _f(r.get("qty"))
                    mine = {i["venue_item_id"] for i in its}
                    sold_ = [e for e in r["sold"] if e.get("venue_item_id") in mine] if split else list(r["sold"])
                    if split and n_part == 0:
                        sold_ += [e for e in r["sold"] if e.get("venue_item_id") not in all_ids]
                    cost = _cost(its)
                    detail = {**r["detail"], "relocated_from": {"rule_id": r["grouping_fp"], "key": r["key"],
                                                                 "line": r["line"]}, "relocated_at": now}
                    fields = {"key": key, "line": line_id, "venue": venue, "qty": q, "items": its, "sold": sold_,
                              "grouping_fp": rule, "detail": detail,
                              "unit_cost": cost if cost is not None else r.get("unit_cost")}
                    other = db.q1("SELECT * FROM placed_lines WHERE business_id=? AND trade_id=? AND key=? AND id!=?",
                                  (bid, r["trade_id"], key, r["id"]))
                    if other:
                        o = _parse(other)
                        o_items = o["items"] + [i for i in its if i["venue_item_id"] not in
                                                {x["venue_item_id"] for x in o["items"]}]
                        o_cost = _cost(o_items)
                        both = (o["identity"], r["identity"])
                        _save(o["id"], qty=(_f(o.get("qty")) or 0.0) + (q or 0.0), items=o_items,
                              sold=o["sold"] + sold_, unit_cost=o_cost if o_cost is not None else o.get("unit_cost"),
                              grouping_fp=rule,
                              trade_keys=list(dict.fromkeys([*o["trade_keys"], *r["trade_keys"]])),
                              position_ids=list(dict.fromkeys([*o["position_ids"], *r["position_ids"]])),
                              identity=both[0] if both[0] == both[1] else
                              ("planned" if "planned" in both else "not_kept"),
                              withdrawn_at=o.get("withdrawn_at") if r.get("withdrawn_at") is not None else None,
                              closed_at=o.get("closed_at") if r.get("closed_at") is not None else None,
                              detail={**o["detail"], "merged": True, "relocated_at": now})
                    elif not reused:
                        _save(r["id"], **fields)
                        reused = True
                    else:
                        db.insert("placed_lines", {
                            "business_id": bid, "trade_id": r["trade_id"], "menu_id": r.get("menu_id"),
                            "menu_seq": r.get("menu_seq"), "instrument_seq": r.get("instrument_seq"),
                            "placed_at": r.get("placed_at"), "identity": r["identity"],
                            "withdrawn_at": r.get("withdrawn_at"), "closed_at": r.get("closed_at"),
                            "position_ids": db.jdump(r["position_ids"]), "trade_keys": db.jdump(r["trade_keys"]),
                            "updated_at": now,
                            **{k: (db.jdump(v) if k in ("items", "sold", "detail") else v)
                               for k, v in fields.items()}})
                    changed += 1
                if not reused:
                    db.x("DELETE FROM placed_lines WHERE id=?", (r["id"],))
        return changed
    except Exception as e:
        _log(bid, "the placed items were not mapped to the new lines", e)
        return 0



def lines(bid: str, *, trade_id: int | None = None, limit: int = 500) -> list[dict]:
    """The placed lines of a business (of one portfolio with `trade_id`), newest first, JSON fields parsed."""
    try:
        if not enabled() or not bid:
            return []
        _ensure_backfill(bid)
        return _rows(bid, trade_id=trade_id, limit=limit)
    except Exception as e:
        _log(bid, "the placed lines could not be read", e)
        return []


def placed_view(bid: str, trade_id: int) -> dict[str, dict]:
    try:
        if not enabled():
            return {}
        out: dict[str, dict] = {}
        for r in _rows(bid, trade_id=trade_id, live=True):
            view = {"items": [{k: i[k] for k in ITEM_FIELDS if k in i} for i in r["items"]],
                    "identity": r["identity"], "line": r["line"], "venue": r["venue"], "rule_id": r["grouping_fp"]}
            for k in r["trade_keys"] or [r["key"]]:
                if k in out:
                    out[k] = {**out[k], "items": out[k]["items"] + view["items"]}
                else:
                    out[str(k)] = view
        return out
    except Exception:
        return {}


def _same_menu(r: dict, menu: Any) -> bool:
    """Is `menu` the placed line's menu?"""
    if menu in (None, ""):
        return True
    m = _text(menu, 128)
    cands = {c for c in (_text(r.get("menu_seq"), 64), _text(r.get("menu_id"), 128), _line_menu(r["key"])) if c}
    if m in cands:
        return True
    return r.get("menu_seq") is None and not (cands - {"0", _text(r.get("menu_id"), 128)})


def _line_menu(key: str) -> str:
    head, sep, tail = str(key).rpartition("@")
    return tail if sep and head else ""


def _matches(r: dict, key: str) -> bool:
    key = str(key)
    if key == r["key"] or key in r["trade_keys"]:
        return True
    line = _line_of_key(key)
    return bool(line) and bool(r.get("grouping_fp")) and line == r["line"]


def exact(bid: str, menu: Any, key: str, qty: float | None = None) -> bool:
    """Is (menu, key[, qty]) a line the business placed, with its items known exactly?"""
    try:
        if not enabled() or not bid or key in (None, ""):
            return False
        _ensure_backfill(bid)
        q = _f(qty)
        for r in _rows(bid, live=True):
            if r["identity"] != "exact" or not _matches(r, str(key)) or not _same_menu(r, menu):
                continue
            if q is None or abs((_f(r.get("qty")) or 0.0) - q) < 1e-6:
                return True
        return False
    except Exception as e:
        _log(bid, "a placed line could not be looked up", e)
        return False


def unmatched(bid: str, ours_rows: list[dict]) -> list[dict]:
    try:
        if not enabled() or not bid or not isinstance(ours_rows, list) or not ours_rows:
            return []
        _ensure_backfill(bid)
        rows = _rows(bid, live=True)
        out = []
        for o in ours_rows:
            if not isinstance(o, dict) or o.get("key") in (None, ""):
                continue
            hits = [r for r in rows if _matches(r, str(o["key"])) and _same_menu(r, o.get("menu"))]
            q = _f(o.get("qty"))
            if not hits:
                out.append({**o, "why": "no_placed_line",
                            "words": WORDS["unmatched"].format(menu=_text(o.get("menu")) or "?", key=str(o["key"])[:80])})
            elif q is not None and not any(abs((_f(r.get("qty")) or 0.0) - q) < 1e-6 for r in hits):
                placed = _n(_f(hits[0].get("qty")) or 0.0)
                out.append({**o, "why": "other_qty", "placed": placed,
                            "words": WORDS["unmatched_qty"].format(menu=_text(o.get("menu")) or "?",
                                                                   key=str(o["key"])[:80], qty=_n(q), placed=placed)})
        return out
    except Exception as e:
        _log(bid, "the own outcome rows could not be checked", e)
        return []


def unplaced(bid: str) -> dict:
    out = {"n": 0, "share": 0.0, "total": 0, "planned": 0, "exact": 0}
    try:
        if not enabled() or not bid:
            return out
        _ensure_backfill(bid)
        r = db.q1("SELECT COUNT(*) total, COALESCE(SUM(identity='not_kept'), 0) n, "
                  "COALESCE(SUM(identity='exact'), 0) exact, COALESCE(SUM(identity='planned' AND (grouping_fp!='' "
                  "OR (json_valid(items) AND json_array_length(items)>1))), 0) planned FROM placed_lines WHERE "
                  "business_id=? AND withdrawn_at IS NULL", (bid,)) or {}
        total, n = int(r.get("total") or 0), int(r.get("n") or 0)
        return {"n": n, "share": (n / total) if total else 0.0, "total": total,
                "planned": int(r.get("planned") or 0), "exact": int(r.get("exact") or 0)}
    except Exception as e:
        _log(bid, "the placed lines could not be counted", e)
        return out


def write_csv(b: dict, path: Any) -> None:
    try:
        if not enabled() or not b or not b.get("id"):
            return
        path = pathlib.Path(path)
        _ensure_backfill(b)
        has = db.q1("SELECT 1 FROM placed_lines WHERE business_id=? LIMIT 1", (b["id"],))
        if not has and not path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        cur = db.connect().execute("SELECT * FROM placed_lines WHERE business_id=? ORDER BY trade_id DESC, id",
                                   (b["id"],))
        try:
            with tmp.open("w", newline="") as f:
                w = csv.writer(f)
                w.writerow(CSV_COLUMNS)
                for raw in cur:
                    r = _parse(dict(raw))
                    units = sum(_f(e.get("units")) or 0.0 for e in r["sold"]
                                if isinstance(e, dict) and e.get("kind") != "gone")

                    def cell(v: Any) -> Any:
                        return "" if v is None else (_n(v) if isinstance(v, float) else v)
                    w.writerow([r["trade_id"], cell(r.get("menu_seq")), r["key"], r["line"], cell(r.get("qty")),
                                cell(r.get("unit_cost")), r["venue"],
                                "|".join(str(i.get("venue_item_id")) for i in r["items"]),
                                json.dumps([{k: i[k] for k in ITEM_FIELDS if k in i} for i in r["items"]],
                                           ensure_ascii=False, separators=(",", ":")),
                                r["grouping_fp"], cell(r.get("instrument_seq")), cell(r.get("placed_at")),
                                r["identity"], cell(r.get("withdrawn_at")), cell(units),
                                json.dumps(r["sold"], ensure_ascii=False, separators=(",", ":")),
                                cell(r.get("closed_at")), "|".join(map(str, r["position_ids"])),
                                "|".join(map(str, r["trade_keys"]))])
            os.replace(tmp, path)
        finally:
            cur.close()
            tmp.unlink(missing_ok=True)
    except Exception as e:
        _log((b or {}).get("id"), "ledger/placed_lines.csv was not written", e)
