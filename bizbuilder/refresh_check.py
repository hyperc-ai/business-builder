from __future__ import annotations

import os
import pathlib
import re
import time

from . import db, events

SETTING = "refresh_robot_days"
DAYS_DEFAULT = 7.0
DAY = 86400.0
SAMPLE_MAX_AGE_S = 2 * DAY
DROP_FRAC = 0.10
FROZEN_S = 3 * DAY
FROZEN_BEFORE_S = 14 * DAY
STEADY_DAYS = 6
SCAN_MAX_FILES, SCAN_MAX_S = 20_000, 1.5
FOOTER_MAX_BYTES = 64 * 1024
FOOTERS_MAX, FOOTERS_FOLDER = 300, 50
HABIT_S = 7 * DAY
TOLD_MAX = 20
DATA_SUFFIXES = (".parquet", ".csv", ".jsonl", ".feather")
CHECK_TABLE = "label_checks."
TABLES = (("history_rows", "history"), ("labeled_rows", "labelled history"), ("sales_rows", "sales"))
TIP = ("How often this business's data collection is checked. “{auto}”: the app looks by itself, and a robot only when "
       "something is off or none has looked for {span}. With a period of your choice a robot looks every time")
TIP_ROBOT = "How often a robot re-checks this business's data collection and reports its status"
AUTO = "by the app, {every}"
AUTO_NEVER = "never (the workspace's setting)"
QUIET = ("daily data check: {n} collector{s} ran on time and the tables look as they should — no robot needed (the next "
         "robot check is due {due})")


def days() -> float:
    try:
        return max(0.0, float(db.get_setting(SETTING, DAYS_DEFAULT)))
    except (TypeError, ValueError):
        return DAYS_DEFAULT


def _robots(bid: str) -> tuple[dict | None, dict | None]:
    """(the last robot refresh that ended, the last one that ended well)."""
    rows = db.q("SELECT status, signal, summary, started_at, ended_at, (SELECT MAX(reported_at) FROM data_status WHERE "
                "business_id=runs.business_id) reported_at FROM runs WHERE business_id=? AND role='refresh_status' AND "
                "kind='subtask' AND ended_at IS NOT NULL AND status IN ('done','failed') ORDER BY ended_at DESC LIMIT 30", (bid,))
    return (rows[0] if rows else None), next((r for r in rows if _well(r)), None)


def _well(r: dict) -> bool:
    return r["status"] == "done" and (r["signal"] == "done" or (
        not r["signal"] and float(r["reported_at"] or 0) >= float(r["started_at"] or 0)))


def _collectors(b: dict, cols: list[dict], now: float) -> list[str]:
    from . import datastream
    out = [f"collector {o['name']} is {o['label']}" for o in datastream.overdue(b, cols, now).values()]
    vol = datastream.collector_volume(b["id"], cols, now)
    runs = {r["collector_id"]: r for r in db.q(
        "SELECT collector_id, SUM(ts>=?) n1, SUM(CASE WHEN ts>=? THEN rows END) rows1, "
        "COUNT(DISTINCT CASE WHEN ts<? AND rows>0 THEN CAST(ts/86400 AS INTEGER) END) days7 "
        "FROM collector_samples WHERE business_id=? AND ts>=? GROUP BY collector_id",
        (now - DAY, now - DAY, now - DAY, b["id"], now - 8 * DAY))}
    for c in cols:
        if int(c.get("failures") or 0) or (c.get("last_exit") not in (0, None) and
                                           (not c.get("app_stopped") or c.get("mem_held_at"))):
            out.append(f"the last run of collector {c['name']} ended with exit {c.get('last_exit')}")
            continue
        if (vol.get(c["id"]) or {}).get("label") == datastream.NOT_SAID:
            out.append(f"collector {c['name']} does not say how many rows it adds")
            continue
        r = runs.get(c["id"]) or {}
        if int(r.get("n1") or 0) >= 1 and not int(r.get("rows1") or 0) and int(r.get("days7") or 0) >= STEADY_DAYS:
            out.append(f"collector {c['name']} added no rows in 24 h, after adding some nearly every day of the week before")
    return out


def _tables(b: dict, cols: list[dict], since: float, stall_from: float, now: float) -> list[str]:
    """What is off with the tables' growth samples since the last robot check: none lately, no new data at all, rows lost, or tables that menus were made from standing still while the raw archive grows."""
    from . import datastream
    bid = b["id"]
    new = db.q1("SELECT * FROM data_samples WHERE business_id=? ORDER BY ts DESC LIMIT 1", (bid,))
    if not new or now - float(new["ts"]) > SAMPLE_MAX_AGE_S:
        return ["the tables have not been measured lately"]
    out = []
    st = datastream._stall(datastream._latest_sample(bid), cols, now)
    if st:
        limit = min(datastream.STALL_MAX_S, max(datastream.STALL_S, 3 * max(float(c["every_minutes"]) * 60 for c in cols)))
        if st["since"] + limit > stall_from and any(float(c.get("last_at") or 0) > st["since"] + datastream.SAMPLE_EVERY for c in cols):
            out.append(st["label"])
    cleared = (db.q1("SELECT MAX(ts) ts FROM data_cleanups WHERE business_id=? AND rule='menu_history' AND \"by\"='member'",
                     (bid,)) or {}).get("ts")
    whole = max(since, float(cleared or 0))
    top = db.q1("SELECT MAX(CASE WHEN ts>=? THEN history_rows END) history_rows, MAX(CASE WHEN ts>=? THEN labeled_rows END) "
                "labeled_rows, MAX(sales_rows) sales_rows FROM data_samples WHERE business_id=? AND ts>=?",
                (whole, whole, bid, since)) or {}
    for key, name in TABLES:
        a, z = int(top.get(key) or 0), int(new.get(key) or 0)
        if a and z < a * (1 - DROP_FRAC):
            out.append(f"the {name} fell from {a:,} to {z:,} rows")
    same = " AND ".join(f"{key} IS ?" for key, _name in TABLES)
    vals = [new.get(key) for key, _name in TABLES]
    if new.get("raw_bytes") is not None and any(vals):
        moved = (db.q1(f"SELECT MAX(ts) ts FROM data_samples WHERE business_id=? AND ts>=? AND NOT ({same})",
                       (bid, now - FROZEN_S - FROZEN_BEFORE_S, *vals)) or {}).get("ts")
        if moved and now - float(moved) > FROZEN_S and float(moved) + FROZEN_S > since and \
                db.q1("SELECT 1 FROM menus WHERE business_id=? AND created_at>? LIMIT 1", (bid, float(moved) + DAY)):
            was = db.q1("SELECT raw_bytes FROM data_samples WHERE business_id=? AND ts<=? AND raw_bytes IS NOT NULL "
                        "ORDER BY ts DESC LIMIT 1", (bid, now - FROZEN_S)) or {}
            if was.get("raw_bytes") is not None and int(new["raw_bytes"]) > int(was["raw_bytes"]):
                out.append(f"the tables have not changed for {int((now - float(moved)) // DAY)} days while the "
                           "collected files grew")
    return out


def _empty(path: str, size: int) -> bool:
    if size == 0:
        return True
    if not path.endswith(".parquet"):
        return False
    import pyarrow.parquet as pq
    try:
        return pq.read_metadata(path).num_rows == 0
    except Exception:
        return False


def _place(rel: str) -> str:
    """A file's folder without its numbers: a folder per day, per hour or per menu is one place."""
    return re.sub(r"\d+", "#", os.path.dirname(rel)) or "."


def _shown(rel: str) -> str:
    return _place(rel) if os.path.dirname(rel) else re.sub(r"\d+", "#", rel)


def _empty_parts(b: dict, since: float) -> dict[str, float]:
    """{path below data/: when it was written} of the data files with no rows written since the last robot check (one it left on purpose is older)."""
    root, t0, seen, hits = pathlib.Path(b["folder"]) / "data", time.time(), 0, {}
    footers: dict[str, int] = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            seen += 1
            if seen > SCAN_MAX_FILES or time.time() - t0 > SCAN_MAX_S:
                return hits
            if name.startswith((".", "_")) or not name.endswith(DATA_SUFFIXES):
                continue
            if name.startswith(CHECK_TABLE) and folder == str(root):
                continue
            p = os.path.join(folder, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_mtime <= since or st.st_size > FOOTER_MAX_BYTES:
                continue
            rel = os.path.relpath(p, root)
            if st.st_size:
                place = _place(rel)
                footers[place] = footers.get(place, 0) + 1
                if footers[place] > FOOTERS_FOLDER or sum(footers.values()) > FOOTERS_MAX:
                    continue
            if _empty(p, st.st_size):
                hits[rel] = st.st_mtime
    return hits


def _future_sales(ds: dict) -> int:
    sales = (db.jload(ds.get("measured"), {}) or {}).get("sales")
    return int((sales or {}).get("future_rows") or 0) if isinstance(sales, dict) else 0


def _kept(b: dict) -> dict:
    k = (b.get("meta") or {}).get("refresh_check")
    return k if isinstance(k, dict) else {}


def _seen(b: dict, well: dict | None) -> dict:
    k = _kept(b)
    seen, found = ((k.get(key) if isinstance(k.get(key), dict) else {}) for key in ("seen", "found"))
    empty = dict(seen.get("empty") or {})
    if found and well and float(well.get("started_at") or 0) >= float(k.get("at") or 0):
        seen, empty = found, {**empty, **(found.get("empty") or {})}
    return {"future": int(seen.get("future") or 0), "empty": empty}


def _occasion(b: dict, last: dict | None, now: float) -> str | None:
    """Why a robot looks whatever the look finds; None: nothing but a finding brings it."""
    if not last:
        return "no robot has checked this data yet"
    if last["status"] != "done":
        return "the last robot check failed"
    if last["signal"] == "blocked":
        return f"the last robot check could not finish: {' '.join(str(last['summary'] or 'it did not say why').split())[:200]}"
    if not _well(last):
        return "the last robot check ended without a data status"
    if now - float(last["ended_at"]) >= days() * DAY - 3600:
        return f"the last robot check was {int((now - float(last['ended_at'])) // DAY)} days ago"
    if _just_started(now):
        return "the app has just started, so whether a collector is late cannot be told"
    return None


def look(b: dict, now: float | None = None) -> dict:
    from . import datastream
    now = time.time() if now is None else now
    if not _by_app(b):
        return {"at": now, "why": ["the refresh period chosen for this business is a robot's" if days() else
                        "a robot checks every day here"], "findings": [], "found": {}, "seen": _seen(b, None),
                "stall_from": None}
    last, well = _robots(b["id"])
    since = float(well["ended_at"]) if well else now - (days() or DAYS_DEFAULT) * DAY
    seen, occasion = _seen(b, well), _occasion(b, last, now)
    k = _kept(b)
    stall_from = float(k["stall_from"]) if k.get("stall_from") and well and \
        float(well.get("started_at") or 0) >= float(k.get("at") or 0) else since
    ds = db.q1("SELECT reported, measured, last_error FROM data_status WHERE business_id=?", (b["id"],)) or {}
    rep = db.jload(ds.get("reported"), {}) or {}
    found = []
    if ds.get("last_error"):
        found.append("the last data status was not accepted")
    elif not rep:
        found.append("no data status is reported yet")
    if rep.get("phase") == "blocked":
        found.append("the last data status says collection is blocked")
    cols = [c for c in db.q(f"SELECT {datastream.COLLECTOR_COLS} FROM collectors WHERE business_id=?", (b["id"],))
            if c["status"] == "active" and float(c.get("every_minutes") or 0) > 0]
    if (held := datastream.collectors_stopped(b)):
        found.append(f"the collectors do not run: {held}")
    elif not cols:
        found.append("no collector runs on a schedule")
    else:
        found += _tables(b, cols, since, stall_from, now)
    future = _future_sales(ds)
    if future > seen["future"]:
        found.append(f"{future:,} sales are dated in the future")
    news: dict[str, float] = {}
    for path, at in sorted(_empty_parts(b, since).items()):
        place = _shown(path)
        if place in seen["empty"] and at - float(seen["empty"][place]) < HABIT_S:
            seen["empty"][place] = max(at, float(seen["empty"][place]))
        else:
            news[path] = at
    if news:
        some = list(news)
        found.append(f"{len(some)} data file{'s have' if len(some) != 1 else ' has'} no rows ({', '.join(some[:3])}"
                     + (", …" if len(some) > 3 else "") + ")")
    if cols and not held:
        found += _collectors(b, cols, now)
    empty: dict[str, float] = {}
    for path, at in news.items():
        empty[_shown(path)] = max(at, empty.get(_shown(path), 0.0))
    return {"at": now, "why": ([occasion] if occasion else []) + found, "findings": found,
            "found": {"future": future, "empty": dict(list(empty.items())[:200])},
            "seen": {**seen, "empty": dict(sorted(seen["empty"].items(), key=lambda x: -x[1])[:200])},
            "stall_from": stall_from if _just_started(now) else None}


def _just_started(now: float) -> bool:
    from . import datastream
    return now - datastream._STARTED < _GRACE_S()


def needs(b: dict, now: float | None = None) -> list[str]:
    return look(b, now)["why"]


def _GRACE_S() -> float:
    from . import datastream
    return datastream.RESTART_GRACE_S + datastream.SAMPLE_EVERY


def too_early(b: dict, over_s: float, now: float | None = None) -> bool:
    return over_s < DAY and _by_app(b) and _just_started(time.time() if now is None else now)


def _by_app(b: dict) -> bool:
    return bool(days()) and not b.get("status_refresh_hours")


def view(b: dict) -> dict:
    """The Data tab's words for the check (GET …/data): the period select's `tip` and its choice `auto` (None: a robot every time, as set), and when the app last looked by itself (`checked_at`)."""
    from . import weekplan
    if not days():
        return {"tip": TIP_ROBOT, "auto": None, "checked_at": None}
    hours = float(db.get_setting("status_refresh_hours", 24) or 0)
    if hours <= 0:
        return {"tip": TIP_ROBOT, "auto": AUTO_NEVER, "checked_at": None}
    auto = AUTO.format(every="daily" if hours == 24 else f"every {weekplan.span(hours * 3600)}")
    return {"tip": TIP.format(auto=auto, span=weekplan.span(days() * DAY)), "auto": auto,
            "checked_at": _kept(b).get("at") if _by_app(b) else None}


def keep(bid: str, got: dict) -> None:
    """A `look`, in meta.refresh_check: the robot that starts after it, once it ended well, makes what it found old."""
    db.merge_meta(bid, refresh_check={"why": got["why"][:10], **{k: got[k] for k in ("at", "found", "seen", "stall_from")}})


def for_asked(b: dict) -> dict:
    try:
        return look(b) if _by_app(b) else {}
    except Exception as e:
        events.emit("error", f"the data check before a refresh failed: {e}", business_id=b["id"])
        return {}


def quiet(b: dict, now: float | None = None, *, asks: bool = False) -> list[str] | None:
    now = time.time() if now is None else now
    try:
        got = look(b, now)
        keep(b["id"], got)
        why = got["why"]
        if why or asks:
            if why:
                events.emit("supervisor", "daily data check: a robot looks — " + "; ".join(why[:4])
                            + (f"; and {len(why) - 4} more" if len(why) > 4 else ""), business_id=b["id"])
            return got["findings"]
        n = (db.q1("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND status='active' AND every_minutes>0",
                   (b["id"],)) or {}).get("n") or 0
        events.emit("supervisor", QUIET.format(n=n, s="" if n == 1 else "s", due=time.strftime(
            "%a %d %b", time.gmtime(robot_due(b["id"], now)))), business_id=b["id"])
        return None
    except Exception as e:
        events.emit("error", f"the daily data check failed, a robot looks instead: {e}", business_id=b["id"])
        return []


def robot_due(bid: str, now: float) -> float:
    """When the next robot check comes if the app's own finds nothing before it (weekplan._refresh_ahead)."""
    last, _good = _robots(bid)
    return float(last["ended_at"]) + days() * DAY if last and _well(last) else now


def told(findings: list[str]) -> str:
    """The refresh robot's extra block: what the app's own look found."""
    return "" if not findings else (
        "The app looked at the data itself and found:\n" + "\n".join(f"- {w}" for w in findings[:TOLD_MAX])
        + (f"\n- … and {len(findings) - TOLD_MAX} more like the last ones" if len(findings) > TOLD_MAX else "")
        + "\nLook at each one: repair its cause, or say in the status report's `issues` why it is right as it is.")


def screen(b: dict, now: float) -> dict | None:
    """The last daily check for the state review's screen (reconcile): when, and what called a robot, if anything."""
    k = _kept(b)
    return {"checked_ago_s": int(now - float(k["at"])), "a_robot_looks_because": k.get("why") or None} \
        if k.get("at") else None
