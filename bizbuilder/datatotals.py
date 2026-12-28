from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter

from . import config, db
from .datastream import BULK_STEP_S, NO_RAW_DIR, SAMPLE_EVERY, _short, _span

router = APIRouter()

WINDOW_S = 48 * 3600
PLUS_S = 5 * 3600
GAP_S = BULK_STEP_S
GRID = 48
TTL_S = 60

ROWS_ONLY = NO_RAW_DIR.split(" — ")[0] + " — rows only"
UNMEASURED = "no measurement yet"
LABEL = "Data collected"
POP_TITLE = "Data collected, by business"
POP_NOTE = ("Each business's raw archive (data/raw/), what it added in the last 5 h and the rows in its P34 tables. "
            "Open one for its Data tab.")
NO_PLUS = "the growth shows after two hourly measurements"
NOTHING_COUNTED = ("No business has measured data/raw/ yet — the first figure comes with a business's first hourly "
                   "measurement.")

_cache: dict[str, Any] = {"key": None, "at": 0.0, "payload": None}
_lock = threading.Lock()


def _reset() -> None:
    """Forget the cached answer (tests: the key ignores data_status.measured)."""
    with _lock:
        _cache.update(key=None, at=0.0, payload=None)



_UNITS = ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "kB"))


def _size3(n: Any) -> str:
    n = float(n or 0)
    if abs(round(n)) < 1000:
        return f"{int(round(n))} B"
    for i, (div, unit) in enumerate(_UNITS):
        if abs(n) >= div or i == len(_UNITS) - 1:
            t = f"{n / div:.3g}"
            if "e" in t:
                if i:
                    div, unit = _UNITS[i - 1]
                    t = f"{n / div:.3g}"
                else:
                    t = f"{n / div:.0f}"
            return f"{t} {unit}"
    return f"{int(round(n))} B"


def _rows(n: int) -> str:
    return "1 row" if n == 1 else f"{_short(n)} rows"


def n_businesses(n: int) -> str:
    return "1 business" if n == 1 else f"{n} businesses"


def _split(h: Any, c: Any, s: Any) -> list[str]:
    return [f"{_short(v)} {what}" for v, what in ((h, "history"), (c, "current menu"), (s, "sales")) if v]



def _added(steps: list[tuple[float, float, int]], t: float) -> float:
    """The bytes of a business's rises measured as arrived by `t`: each rise spread linearly over its own span."""
    out = 0.0
    for a, b, r in steps:
        out += r if t >= b else 0.0 if t <= a else r * (t - a) / (b - a)
    return out


def figures(points: dict[str, list[dict]], now: float) -> dict:
    per: dict[str, dict] = {}
    first = None
    for bid, pts in points.items():
        if not pts:
            continue
        complete = [p for p in pts if not p.get("raw_partial")]
        newest = pts[-1]
        tb = int(newest["raw_bytes"])
        if complete:
            tb = max(int(complete[-1]["raw_bytes"]), tb)
        steps: list[tuple[float, float, int]] = []
        for p, s in zip(complete, complete[1:]):
            r = int(s["raw_bytes"]) - int(p["raw_bytes"])
            if r > 0:
                t0, t1 = float(p["ts"]), float(s["ts"])
                steps.append((max(t0, t1 - GAP_S) if t1 > t0 else t1, t1, r))
        plus = _added(steps, now) - _added(steps, now - PLUS_S) if len(complete) >= 2 else None
        per[bid] = {"bytes": tb, "partial": bool(newest.get("raw_partial")), "plus": plus, "steps": steps}
        t = min(float(p["ts"]) for p in pts)
        first = t if first is None else min(first, t)
    pluses = [v["plus"] for v in per.values() if v["plus"] is not None]
    fig = {"bytes": sum(v["bytes"] for v in per.values()), "partial": any(v["partial"] for v in per.values()),
           "plus": sum(pluses) if pluses else None, "per": per, "now": now, "series": []}
    start = max(now - WINDOW_S, first if first is not None else now)
    fig["start"] = start
    if fig["plus"] is not None and now - start >= SAMPLE_EVERY:
        grid = [start + i * (now - start) / GRID for i in range(GRID + 1)]
        fig["series"] = [[round(g, 1), round(line_at(fig, g))] for g in grid]
    return fig


def line_at(fig: dict, t: float) -> float:
    now = fig["now"]
    return fig["bytes"] - sum(_added(v["steps"], now) - _added(v["steps"], t) for v in fig["per"].values())



def words(fig: dict, live: list[dict], archived: int, no_raw: set[str]) -> dict:
    per = fig["per"]
    counted = sum(1 for b in live if b["id"] in per)
    rows_only = sum(1 for b in live if b["id"] not in per and b["id"] in no_raw)
    unmeasured = len(live) - counted - rows_only
    value = ("≥ " if fig["partial"] else "") + _size3(fig["bytes"]) if counted else "—"
    if fig["plus"] is None:
        plus = {"bytes": None, "value": "", "label": NO_PLUS}
    else:
        pv = f"+{_size3(fig['plus'])}"
        plus = {"bytes": round(fig["plus"]), "value": pv, "label": f"{pv} in the last 5 h"}
    have = {k: [b[k] for b in live if b.get(k) is not None] for k in ("h", "c", "s")}
    parts = {k: sum(int(x) for x in v) if v else None for k, v in have.items()}
    has_rows = any(v is not None for v in parts.values())
    if has_rows:
        count = sum(v or 0 for v in parts.values())
        rows = {"count": count, "value": _rows(count), "label": f"{_rows(count)} in the P34 tables",
                "history": parts["h"], "current": parts["c"], "sales": parts["s"]}
    else:
        rows = {"count": None, "value": "", "label": "", "history": None, "current": None, "sales": None}
    series = fig["series"]
    spark_label = (f"Data collected over the last {_span(fig['now'] - fig['start'])}: {_size3(series[0][1])} → "
                   f"{_size3(series[-1][1])}") if series else ""

    tip = []
    if counted:
        tip.append(f"What the collectors archived under data/raw/ across {n_businesses(counted)}: {value}"
                   + (f", {plus['label']}" if fig["plus"] is not None else "")
                   + " (measured hourly — what arrived since a business's latest measurement shows at its next one).")
        tip.append("Each business keeps its own copy, so businesses on one market and variants each count theirs.")
    else:
        tip.append(NOTHING_COUNTED)
    if has_rows:
        split = _split(parts["h"], parts["c"], parts["s"])
        tip.append(f"The P34 tables hold {rows['value']}" + (f" ({', '.join(split)})" if split else "")
                   + "; a robot rebuilding a table can make that fall, so growth is shown in collected data.")
    if rows_only:
        tip.append(f"{n_businesses(rows_only)} without a data/raw/ folder — {'its' if rows_only == 1 else 'their'} "
                   "rows are counted, no collected bytes.")
    if unmeasured:
        tip.append(f"{n_businesses(unmeasured)} without a measurement yet.")
    if archived:
        tip.append(f"{n_businesses(archived)} archived — not counted.")

    def line_of(b: dict) -> dict:
        v = per.get(b["id"])
        h, c, s = b.get("h"), b.get("c"), b.get("s")
        n = None if h is None and c is None and s is None else sum(int(x or 0) for x in (h, c, s))
        rw = _rows(n) if n is not None else ""
        if v:
            val = ("≥ " if v["partial"] else "") + _size3(v["bytes"])
            pl = f"+{_size3(v['plus'])}" if v["plus"] is not None else ""
        else:
            val, pl = "—", ""
        split = _split(h, c, s)
        rows_said = "" if n is None else (f"{_short(h)} history rows" if split == [f"{_short(h)} history"] else
                                          f"{rw} ({', '.join(split)})" if split else rw)
        lead = val if v else ROWS_ONLY if b["id"] in no_raw else UNMEASURED
        return {"id": b["id"], "name": b["name"], "value": val, "plus": pl, "rows": rw,
                "line": " · ".join(p for p in (lead, f"{pl} in 5 h" if pl else "", rows_said) if p)}
    order = sorted(live, key=lambda b: (0, -per[b["id"]]["bytes"]) if b["id"] in per else
                   (1, 0) if b["id"] in no_raw else (2, 0))
    return {"show": bool(live), "label": LABEL, "value": value,
            "bytes": fig["bytes"] if counted else None, "partial": bool(fig["partial"]),
            "plus": plus, "rows": rows, "series": series, "spark_label": spark_label,
            "tip": " ".join(tip),
            "aria": f"{LABEL}: {value}" + (f", {plus['label']}" if fig["plus"] is not None else "")
                    + (f", {rows['label']}" if has_rows else "") + " — open the breakdown",
            "pop_title": POP_TITLE, "pop_note": POP_NOTE,
            "businesses": [line_of(b) for b in order],
            "counted": counted, "rows_only": rows_only, "unmeasured": unmeasured, "archived": archived,
            "computed_at": round(fig["now"], 1)}



def _compute(bs: list[dict], now: float) -> dict:
    live = [b for b in bs if b["status"] != "archived"]
    archived = len(bs) - len(live)
    if not live:
        return words(figures({}, now), [], archived, set())
    ids = [b["id"] for b in live]
    marks = ",".join("?" * len(ids))
    js = "CASE WHEN json_valid(measured) THEN json_extract(measured,'$.{}.rows') END"
    st = {r["business_id"]: r for r in db.q(
        f"SELECT business_id, {js.format('history')} h, {js.format('current')} c, {js.format('sales')} s, "
        "(SELECT x.raw_bytes IS NULL FROM data_samples x WHERE x.business_id=data_status.business_id "
        f"ORDER BY x.ts DESC, x.id DESC LIMIT 1) no_raw FROM data_status WHERE business_id IN ({marks})", ids)}
    lo = now - WINDOW_S - GAP_S
    win = db.q(f"SELECT business_id, ts, raw_bytes, raw_partial FROM data_samples WHERE business_id IN ({marks}) "
               "AND ts >= ? AND ts <= ? AND raw_bytes IS NOT NULL ORDER BY business_id, ts, id", (*ids, lo, now))
    points: dict[str, list[dict]] = {}
    for bid in ids:
        before = db.q("SELECT ts, raw_bytes, raw_partial FROM data_samples WHERE business_id=? AND ts < ? AND "
                      "raw_bytes IS NOT NULL ORDER BY ts DESC, id DESC LIMIT 2", (bid, lo))
        points[bid] = before[::-1]
    for r in win:
        points[r["business_id"]].append(r)
    fig = figures(points, now)
    rows = [{"id": b["id"], "name": b["name"], **{k: (st.get(b["id"]) or {}).get(k) for k in ("h", "c", "s")}}
            for b in live]
    no_raw = {bid for bid, r in st.items() if r.get("no_raw")}
    return words(fig, rows, archived, no_raw)


def totals(fresh: bool = False, now: float | None = None) -> dict:
    bs = db.q("SELECT id, name, status FROM businesses ORDER BY created_at")
    newest = (db.q1("SELECT MAX(id) m FROM data_samples") or {}).get("m")
    key = (str(config.DB_PATH), tuple((b["id"], b["status"]) for b in bs), newest)
    with _lock:
        if not fresh and _cache["key"] == key and time.time() - _cache["at"] < TTL_S:
            return _cache["payload"]
        payload = _compute(bs, now if now is not None else time.time())
        _cache.update(key=key, at=time.time(), payload=payload)
        return payload


def line_for(bid: str) -> str | None:
    for b in totals()["businesses"]:
        if b["id"] == bid:
            return b["line"]
    return None


@router.get("/api/data/totals")
def get_totals():
    return totals()
