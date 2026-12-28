from __future__ import annotations

import math
import pathlib
import time
from typing import Any

from . import db, ledger, p34, projections, workflow_schema

DAY = 86400.0
WINDOW_S = 7 * DAY
COMPARE_MIN_S = 20 * 3600
FLAT = 0.01
CSV_MAX_BYTES = 64 * 1024 * 1024
MIN_SHARE = 0.04

db.register_schema("""
CREATE TABLE IF NOT EXISTS menu_values (
  business_id TEXT PRIMARY KEY,
  menu_id TEXT,
  at REAL NOT NULL,
  file_sig TEXT NOT NULL,
  keys INTEGER,
  rows INTEGER,
  value REAL,
  value_price REAL,
  units REAL,
  note TEXT NOT NULL DEFAULT ''
);
""")
TABLES = ("menu_values",)
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

WORDS = {
    "title": "Market map",
    "label": "{value} of options on {markets}",
    "dirs": {"up": "{n} growing", "down": "{n} shrinking", "flat": "{n} steady", "new": "{n} new"},
    "legend": {"up": "More options than a day earlier", "down": "Fewer options", "flat": "About the same (±1 %)",
               "new": "No earlier menu to compare"},
    "empty_none": "No menu built yet — each market appears here with its first menu.",
    "empty_old": "No menu built in the last 7 days — a market appears here again with its next menu.",
    "empty_value": "No menu value measured yet — each market appears here once its menu value is measured "
                   "(within minutes, or when its next menu is built).",
    "label_empty": "No market to draw",
    "options": "{n} option{s}",
    "options_unknown": "options not counted",
    "change": "{delta} option{s} ({pct}) vs Menu #{seq}, {gap}",
    "change_none_before": "+{n} option{s} (none before) vs Menu #{seq}, {gap}",
    "change_same": "no change vs Menu #{seq}, {gap}",
    "change_new": "no earlier menu to compare with",
    "change_uncounted": "options not counted — nothing to compare",
    "value_change": "value {delta} ({pct})",
    "as_of": "Menu #{seq} built",
    "tip_head": "{name} — Menu #{seq}, built {ago}: {options} worth {value} at cost",
    "tip_price": "{value} at sale price",
    "tip_units": "{units} units at the largest quantities",
    "tip_file": "Value measured from the current menu file {ago} — this menu carries no value of its own (built "
                "before menus measured it, or its measurement failed).",
    "tip_once": "Counted once: {names} trade the same deals — drawn from the newest menu among them.",
    "aria": "{market} — {book}: {value} of options, {options}, {direction}. Open its menus.",
    "aria_dir": {"up": "growing {pct}", "down": "shrinking {pct}", "flat": "about the same", "new": "no earlier menu"},
    "why_old": "last menu {ago}",
    "why_none": "no menu built yet",
    "why_value": "menu value not measured yet — it is measured within minutes, or when the next menu is built",
    "why_zero": "its menu has no priced options",
    "why_empty": "its menu has no options",
    "why_no_price": "its menu has no unit cost and quantity to value",
    "why_currency": "priced in {cur} ({value}) — the map adds up market dollars",
    "note_size": "Size: each menu's total value at cost — every option at its largest quantity (Σ over its offers of "
                 "unit cost × the largest quantity), from the newest menu built in the last 7 days.",
    "note_colour": "Colour: its options against the same business's menu about a day earlier (else its previous "
                   "menu) — deeper for a larger change; grey within ±1 % or with nothing to compare.",
    "note_once": "Businesses that trade the same deals are one rectangle, drawn from the newest menu among them: "
                 "{books}.",
    "note_file": "Measured from the current menu file (the menu carries no value of its own): {names}.",
    "note_currency": "Not drawn — priced in another currency than dollars: {names}.",
    "note_floor": "Drawn larger than their value so they can be seen and opened: {names}.",
    "empty_left": "Nothing to draw — each book is listed below with why it is left out.",
    "small_label": "Too small to label on the map:",
    "more": "Legend and how the map is counted",
    "line": "{name}: {value} of options, {options}, {change}",
    "file_none": "no current menu file",
    "file_json": "a JSON menu is not measured",
    "file_big": "its menu file is a {size} CSV without a parquet copy — too large to measure in the app",
    "file_unreadable": "its menu file could not be read",
    "left_line": "Not on the map: {items}.",
    "short_new": "new",
    "screen_tile": "{market} · {book}: {value}, {options}, {change}",
    "screen_from": " — drawn from {name}'s Menu #{seq}",
    "screen_file": " (measured from the current menu file)",
    "screen_left": "left out — {why}",
    "screen_none": "not on the market map ({why})",
}


def _ok(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _s(n: Any) -> str:
    return "" if n == 1 else "s"


def _options(n: Any) -> str:
    return WORDS["options"].format(n=f"{int(n):,}", s=_s(int(n))) if _ok(n) else WORDS["options_unknown"]


def _signed_pct(f: float) -> str:
    sign = "+" if f > 0 else "−" if f < 0 else ""
    return sign + projections.pct(abs(f))


def _gap(s: float) -> str:
    """How much earlier the comparison menu was built."""
    if s < 5400:
        return f"{max(1, round(s / 60))} min earlier"
    if s < 20 * 3600:
        return f"{round(s / 3600)} h earlier"
    if s < 1.5 * DAY:
        return "a day earlier"
    return f"{round(s / DAY)} days earlier"


def _bytes(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:,.0f} MB" if n >= 1e6 else f"{max(1, round(n / 1e3))} kB"


def _money(v: Any, *, signed: bool = False) -> str:
    return projections.money_short(v, signed=signed, bare_zero=True)


def _short(label: str) -> str:
    from .money import short_name
    return short_name(label)


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _counts(m: dict | None) -> dict:
    c = (m or {}).get("counts")
    if isinstance(c, str):
        c = db.jload(c, {})
    return c if isinstance(c, dict) else {}


def _live(bs: list[dict]) -> list[dict]:
    out = []
    for b in bs or []:
        meta = b.get("meta") or {}
        if isinstance(meta, str):
            meta = db.jload(meta, {}) or {}
        if b.get("status") != "archived" and not meta.get("demo"):
            out.append(b)
    return out


_MENU_COLS = "id, business_id, seq, status, ready_at, counts"
_KEYS_KNOWN = "(CASE WHEN json_valid(counts) THEN json_extract(counts, '$.keys') END) IS NOT NULL"


def _newest_built(bid: str) -> dict | None:
    return db.q1(f"SELECT {_MENU_COLS} FROM menus WHERE business_id=? AND ready_at IS NOT NULL "
                 "ORDER BY seq DESC LIMIT 1", (bid,))


def _comparison(m: dict, now: float) -> dict | None:
    r = db.q1(f"SELECT {_MENU_COLS} FROM menus WHERE business_id=? AND seq<? AND ready_at IS NOT NULL AND ready_at<=? "
              f"AND ready_at>=? AND {_KEYS_KNOWN} ORDER BY seq DESC LIMIT 1",
              (m["business_id"], m["seq"], float(m["ready_at"]) - COMPARE_MIN_S, now - WINDOW_S))
    return r or db.q1(f"SELECT {_MENU_COLS} FROM menus WHERE business_id=? AND seq<? AND ready_at IS NOT NULL "
                      f"AND {_KEYS_KNOWN} ORDER BY seq DESC LIMIT 1", (m["business_id"], m["seq"]))


def _file_rows(ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    return {r["business_id"]: r for r in db.q(f"SELECT * FROM menu_values WHERE business_id IN "
                                              f"({','.join('?' * len(ids))})", ids)}


def _representative(members: list[str], newest: dict[str, dict | None]) -> tuple[str | None, dict | None]:
    """The member with the newest built menu (latest ready_at; a tie to the older member — `members` is oldest first) and that menu."""
    best: tuple[str | None, dict | None] = (None, None)
    for bid in members:
        m = newest.get(bid)
        if m and (best[1] is None or float(m["ready_at"]) > float(best[1]["ready_at"])):
            best = (bid, m)
    return best


def _books(bs: list[dict]) -> tuple[list[dict], dict[str, dict], dict[str, dict | None]]:
    """(market groups, businesses by id, each business's newest built menu)."""
    groups = projections.market_groups(bs)
    byid = {b["id"]: b for b in bs}
    newest = {b["id"]: _newest_built(b["id"]) for b in bs}
    return groups, byid, newest


def _change(m: dict, c: dict | None, cm: dict) -> dict:
    """{options, change, direction, change_label, value_change, value_change_label} of menu `m` against `c`."""
    k = cm.get("keys")
    out = {"options": int(k) if _ok(k) else None, "change": None, "direction": "new",
           "change_label": WORDS["change_new"], "value_change": None, "value_change_label": ""}
    if not _ok(k):
        out["change_label"] = WORDS["change_uncounted"]
        return out
    cc = _counts(c)
    k0 = cc.get("keys")
    if not c or not _ok(k0):
        return out
    k, k0 = int(k), int(k0)
    gap = _gap(max(0.0, float(m["ready_at"]) - float(c["ready_at"])))
    d = k - k0
    if k0 == 0:
        change = 1.0 if k > 0 else 0.0
        label = (WORDS["change_none_before"].format(n=f"{k:,}", s=_s(k), seq=c["seq"], gap=gap) if k > 0 else
                 WORDS["change_same"].format(seq=c["seq"], gap=gap))
    else:
        change = d / k0
        label = (WORDS["change"].format(delta=("+" if d > 0 else "−") + f"{abs(d):,}", s=_s(abs(d)),
                                        pct=_signed_pct(change), seq=c["seq"], gap=gap) if d else
                 WORDS["change_same"].format(seq=c["seq"], gap=gap))
    out.update(change=round(change, 6), change_label=label,
               direction="up" if change > FLAT else "down" if change < -FLAT else "flat")
    v, v0 = cm.get("value"), cc.get("value")
    if _ok(v) and _ok(v0) and v0 > 0:
        vc = (v - v0) / v0
        out.update(value_change=round(vc, 6), value_change_label=WORDS["value_change"].format(
            delta=_money(v - v0, signed=True), pct=_signed_pct(vc)))
    return out


def _tile(g: dict, book: dict, rep: str, m: dict, byid: dict, value: float, measured: str, fr: dict | None,
          now: float) -> dict:
    b = byid[rep]
    cm = _counts(m)
    ch = _change(m, _comparison(m, now), cm)
    vp = cm.get("value_price") if measured == "menu" else (fr or {}).get("value_price")
    units = cm.get("units") if measured == "menu" else (fr or {}).get("units")
    value_label = _money(value)
    options_label = _options(ch["options"])
    tip = [WORDS["tip_head"].format(name=b["name"], seq=m["seq"], ago=projections._ago_words(m["ready_at"], now),
                                    options=options_label, value=projections._money_whole(value))]
    extra = [WORDS["tip_price"].format(value=projections._money_whole(vp))] if _ok(vp) else []
    if _ok(units):
        extra.append(WORDS["tip_units"].format(units=f"{units:,.0f}"))
    if extra:
        tip[0] += f" ({'; '.join(extra)})"
    tip[0] += "."
    tip.append(ch["change_label"][0].upper() + ch["change_label"][1:]
               + (f"; {ch['value_change_label']}" if ch["value_change_label"] else "") + ".")
    if measured == "file":
        tip.append(WORDS["tip_file"].format(ago=projections._ago_words((fr or {}).get("at"), now)))
    if len(book["business_ids"]) > 1:
        tip.append(WORDS["tip_once"].format(names=_and([byid[i]["name"] for i in book["business_ids"]])))
    pct = _signed_pct(ch["change"]) if ch["change"] is not None else ""
    shown = f"{_short(g['label'])} · {book['label']}" if len(g["books"]) > 1 else book["label"]
    return {"key": book["key"], "label": book["label"], "name": b["name"], "value": round(float(value), 2),
            "area": round(float(value), 2),
            "line": WORDS["line"].format(name=shown, value=value_label, options=options_label,
                                         change=ch["change_label"]),
            "value_label": value_label, "options": ch["options"], "options_label": options_label,
            "change": ch["change"], "direction": ch["direction"], "change_label": ch["change_label"],
            "change_short": pct or WORDS["short_new"],
            "value_change": ch["value_change"], "value_change_label": ch["value_change_label"],
            "as_of": float(m["ready_at"]), "as_of_label": WORDS["as_of"].format(seq=m["seq"]),
            "measured": measured, "href": f"#/b/{rep}/menus?menu={m['id']}", "tip": " ".join(tip),
            "aria": WORDS["aria"].format(market=g["label"], book=book["label"], value=value_label,
                                         options=options_label,
                                         direction=WORDS["aria_dir"][ch["direction"]].format(pct=pct)),
            "business_id": rep, "business_ids": list(book["business_ids"]), "menu_id": m["id"],
            "menu_seq": m["seq"]}


def _unvalued(c: dict) -> tuple[str, str]:
    """(reason, why) of a menu whose value WAS measured and came out None: no options at all, else nothing priced (no unit cost and quantity, or no valid number among them)."""
    if c.get("keys") == 0 or c.get("rows") == 0:
        return "empty", WORDS["why_empty"]
    return "no_price", WORDS["why_no_price"]


def _leaver(left: list, book: dict, name: str, m: dict | None):
    """A book left out of the map: listed with its reason (none | old | value | empty | no_price | currency | zero) and why."""
    def leave(reason: str, why: str) -> None:
        left.append({"key": book["key"], "label": name, "why": why, "reason": reason,
                     "business_ids": list(book["business_ids"]), "last_ready_at": float(m["ready_at"]) if m else None})
    return leave


def view(bs: list[dict], now: float | None = None) -> dict:
    now = now or time.time()
    bs = _live(bs)
    groups, byid, newest = _books(bs)
    files = _file_rows([b["id"] for b in bs])
    out_groups: list[dict] = []
    left: list[dict] = []
    file_names: list[str] = []
    cur_names: list[str] = []
    once: list[str] = []
    shown: dict[str, str] = {}
    any_built = any(newest.values())
    for g in groups:
        many = len(g["books"]) > 1
        tiles: list[dict] = []
        for book in g["books"]:
            name = f"{g['label']} · {book['label']}" if many else book["label"]
            rep, m = _representative(book["business_ids"], newest)
            leave = _leaver(left, book, name, m)
            if not m:
                leave("none", WORDS["why_none"])
                continue
            if float(m["ready_at"]) < now - WINDOW_S:
                leave("old", WORDS["why_old"].format(ago=projections._ago_words(m["ready_at"], now)))
                continue
            cm = _counts(m)
            fr = files.get(rep)
            if _ok(cm.get("value")):
                value, measured = float(cm["value"]), "menu"
            elif "value" in cm:
                leave(*_unvalued(cm))
                continue
            elif fr and _ok(fr.get("value")):
                value, measured = float(fr["value"]), "file"
            elif fr and fr.get("note") in (WORDS["why_empty"], WORDS["why_no_price"]):
                leave(*_unvalued(fr))
                continue
            else:
                leave("value", (fr or {}).get("note") or WORDS["why_value"])
                continue
            b = byid[rep]
            if not projections._usd(b):
                cur = str((b.get("params") or {}).get("currency") or "").strip()
                leave("currency", WORDS["why_currency"].format(cur=cur, value=f"{cur} {value:,.0f}"))
                cur_names.append(name)
                continue
            if value <= 0:
                leave("zero", WORDS["why_zero"])
                continue
            tiles.append(_tile(g, book, rep, m, byid, value, measured, fr, now))
            shown[book["key"]] = name
            if measured == "file":
                file_names.append(name)
            if len(book["business_ids"]) > 1:
                once.append(_and([byid[i]["name"] for i in book["business_ids"]]))
        if tiles:
            tiles.sort(key=lambda t: (-t["value"], t["key"]))
            total = round(sum(t["value"] for t in tiles), 2)
            drawn = {i for t in tiles for i in t["business_ids"]}
            names = [byid[i]["name"] for i in dict.fromkeys(g["business_ids"]) if i in drawn and byid[i].get("name")]
            out_groups.append({"key": g["market_id"], "label": g["label"],
                               "short": _and(names) if names else _short(g["label"]), "names": names,
                               "value": total, "value_label": _money(total), "tiles": tiles})
    out_groups.sort(key=lambda x: (-x["value"], x["key"]))
    total = round(sum(x["value"] for x in out_groups), 2)
    n_tiles = sum(len(x["tiles"]) for x in out_groups)
    floor = MIN_SHARE * total
    floored: list[str] = []
    for x in out_groups:
        for t in x["tiles"]:
            if n_tiles > 1 and t["value"] < floor:
                t["area"] = round(floor, 2)
                floored.append(shown[t["key"]])
        x["area"] = round(sum(t["area"] for t in x["tiles"]), 2)
    if out_groups:
        dirs = {d: sum(1 for x in out_groups for t in x["tiles"] if t["direction"] == d) for d in WORDS["dirs"]}
        markets = f"{len(out_groups)} market{_s(len(out_groups))}"
        label = WORDS["label"].format(value=_money(total), markets=markets)
        parts = [WORDS["dirs"][d].format(n=n) for d, n in dirs.items() if n]
        label += (" · " + ", ".join(parts)) if parts else ""
        empty = ""
    else:
        label = WORDS["label_empty"]
        reasons = {x["reason"] for x in left}
        empty = (WORDS["empty_none"] if not any_built else
                 WORDS["empty_value"] if "value" in reasons else
                 WORDS["empty_old"] if reasons <= {"old", "none"} else WORDS["empty_left"])
    notes = [WORDS["note_size"], WORDS["note_colour"]] if n_tiles else []
    if floored:
        notes.append(WORDS["note_floor"].format(names=_and(floored)))
    if once:
        notes.append(WORDS["note_once"].format(books="; ".join(once)))
    if file_names:
        notes.append(WORDS["note_file"].format(names=_and(file_names)))
    if cur_names:
        notes.append(WORDS["note_currency"].format(names=_and(cur_names)))
    left_line = WORDS["left_line"].format(items="; ".join(f"{x['label']} — {x['why']}" for x in left)) if left else ""
    return {"title": WORDS["title"], "label": label, "state": "live" if out_groups else "empty", "value": total,
            "value_label": _money(total) if out_groups else "—", "groups": out_groups,
            "left_out": left, "left_line": left_line, "legend": dict(WORDS["legend"]), "empty": empty, "notes": notes,
            "small_label": WORDS["small_label"], "more_label": WORDS["more"]}


def signature(bs: list[dict]) -> list:
    out = []
    bs = _live(bs)
    files = _file_rows([b["id"] for b in bs])
    for b in bs:
        m = _newest_built(b["id"])
        c = _counts(m)
        out.append([b["id"], m and m["id"], m and m["ready_at"], c.get("at"), c.get("value"),
                    (files.get(b["id"]) or {}).get("at")])
    return out


def screen_line(b: dict, payload: dict | None = None, now: float | None = None) -> str:
    if b.get("status") == "archived":
        return WORDS["screen_none"].format(why="archived")
    meta = b.get("meta") or {}
    if (db.jload(meta, {}) if isinstance(meta, str) else meta).get("demo"):
        return WORDS["screen_none"].format(why="demo")
    payload = payload if payload is not None else view(db.businesses(), now)
    for g in payload.get("groups") or []:
        for t in g.get("tiles") or []:
            if b["id"] in (t.get("business_ids") or []):
                line = WORDS["screen_tile"].format(market=g["label"], book=t["label"], value=t["value_label"],
                                                   options=t["options_label"], change=t["change_label"])
                if t.get("business_id") != b["id"]:
                    line += WORDS["screen_from"].format(name=t["name"], seq=t.get("menu_seq"))
                if t.get("measured") == "file":
                    line += WORDS["screen_file"]
                return line
    for x in payload.get("left_out") or []:
        if b["id"] in (x.get("business_ids") or []):
            return WORDS["screen_left"].format(why=x["why"])
    return WORDS["screen_none"].format(why="not a live business")


def file_sig(path: pathlib.Path | None) -> str:
    if path is None:
        return ""
    try:
        st = path.stat()
    except OSError:
        return ""
    return f"{path}|{st.st_size}|{st.st_mtime_ns}"


def due(bs: list[dict], now: float | None = None) -> list[dict]:
    now = now or time.time()
    bs = _live(bs)
    groups, byid, newest = _books(bs)
    files = _file_rows([b["id"] for b in bs])
    out = []
    for g in groups:
        for book in g["books"]:
            rep, m = _representative(book["business_ids"], newest)
            if not m or float(m["ready_at"]) < now - WINDOW_S or "value" in _counts(m):
                continue
            path = p34.table_path(byid[rep]["folder"], "current_menu") if byid[rep].get("folder") else None
            sig = file_sig(path)
            fr = files.get(rep)
            if fr and fr["file_sig"] == sig:
                continue
            out.append({"business_id": rep, "menu_id": m["id"], "ready_at": float(m["ready_at"]), "path": path,
                        "sig": sig})
    out.sort(key=lambda d: (-d["ready_at"], d["business_id"]))
    return out


def measure(b: dict, path: pathlib.Path | None) -> dict:
    """The business's current menu file measured with the menus' own reader (ledger.exclusions, no held keys): {keys, rows, value, value_price, units, note}."""
    out: dict[str, Any] = {"keys": None, "rows": None, "value": None, "value_price": None, "units": None, "note": ""}
    if path is None:
        out["note"] = WORDS["file_none"]
        return out
    if path.suffix not in (".parquet", ".csv"):
        out["note"] = WORDS["file_json"]
        return out
    try:
        size = path.stat().st_size
    except OSError:
        out["note"] = WORDS["file_none"]
        return out
    if path.suffix == ".csv" and size > CSV_MAX_BYTES:
        out["note"] = WORDS["file_big"].format(size=_bytes(size))
        return out
    res = ledger.exclusions(pathlib.Path(b["folder"]), set())
    if res.get("error"):
        out["note"] = WORDS["file_unreadable"]
        return out
    for k in ("keys", "rows", "value", "value_price", "units"):
        out[k] = res.get(k)
    if not _ok(out["value"]):
        out["note"] = _unvalued(out)[1] if "value" in res and out["rows"] is not None else WORDS["file_unreadable"]
    return out


def measure_pass(now: float | None = None, bs: list[dict] | None = None) -> dict | None:
    """One business per call (dashboard.tick, at most a minute apart): the newest due representative's current menu file is measured and stored in menu_values."""
    now = now or time.time()
    bs = db.businesses() if bs is None else bs
    todo = due(bs, now)
    if not todo:
        return None
    d = todo[0]
    b = next(x for x in bs if x["id"] == d["business_id"])
    try:
        res = measure(b, d["path"])
    except Exception as e:
        res = {"keys": None, "rows": None, "value": None, "value_price": None, "units": None,
               "note": f"{WORDS['file_unreadable']} ({type(e).__name__})"}
    row = {"business_id": d["business_id"], "menu_id": d["menu_id"], "at": time.time(), "file_sig": d["sig"],
           **{k: res.get(k) for k in ("keys", "rows", "value", "value_price", "units")}, "note": res.get("note") or ""}
    cols = list(row)
    db.x(f"INSERT INTO menu_values({', '.join(cols)}) VALUES({', '.join('?' * len(cols))}) "
         f"ON CONFLICT(business_id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in cols[1:])}",
         tuple(row[c] for c in cols))
    return row
