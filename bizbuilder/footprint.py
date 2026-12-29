"""Per-market resources: how much disk and memory each business uses — so the member can see which experiments are worth their place on this small machine, and archive the others (archive.py)."""
from __future__ import annotations

import os
import pathlib
import threading
import time
import traceback
from typing import Any

from . import browser, config, db, events, ram, resources

DAY = 86400
REFRESH_S = 3600
TICK_EVERY = 60
WALK_MAX_ENTRIES = 250_000
WALK_MAX_S = 5.0
TABLE_FILES = {f"{n}{ext}" for n in ("menus", "current_menu", "sales", "catalog")
               for ext in (".parquet", ".csv", ".jsonl", ".json")}
RESEARCH_DIRS = ("research", "memory", "menu_runs")

PARTS: dict[str, tuple[str, str]] = {
    "raw": ("Collected raw data", "data/raw/ — what the collectors fetched; it only grows"),
    "tables": ("P34 tables", "data/menus, data/sales, data/current_menu and data/catalog — what P34 is sent"),
    "data_other": ("Other data files", "the rest of data/"),
    "research": ("Research, memory and menu notes", "research/, memory/ and menu_runs/"),
    "fits": ("P34 fit requests", "fits/ — what each P34 fit was sent and answered"),
    "other": ("Scripts, skills and other files", "collectors/, monitors/, skills/, trades/ and the rest of the folder"),
    "browser": ("Browser profile", "its logins and cookies — outside the folder, in the app's browser/ folder"),
    "reviews": ("Senior review dossiers", "what the senior reviewer was given and wrote — in the app's reviews/ folder"),
    "screenshots": ("Screenshots", "the browser screenshots of its robots — in the app's screenshots/ folder"),
    "logs": ("Robot logs", "its robot runs' error logs — in the app's logs/ folder"),
    "scratch": ("Robots' scratch files", "its robots' temp folder — in the app's tmp/ folder"),
}
IN_FOLDER = ("raw", "tables", "data_other", "research", "fits", "other")
KIND_WORDS = {"collector": "collectors", "monitor": "monitors", "robot": "robots' heavy commands",
              "p34": "P34 requests", "profile": "data profiles"}

TITLE = "Resources"
NOTE = ("What this market uses on this machine — the disk its folder and the app's files for it take, and the memory "
        "its robots, collectors, monitors and P34 requests use (memory is the scarce resource here: every market "
        "shares the same limit). Archive the markets you are not pursuing: nothing of theirs runs, and nothing is "
        "deleted.")
TABLE_TITLE = "Markets by memory and disk"
TABLE_NOTE = ("Every market's memory (now, and the peak of its heavy work over 7 days) and disk, the heaviest first — "
              "archive the ones you are not pursuing to free the machine for the others. An archived market keeps "
              "everything on disk and runs nothing; unarchive it any time.")
COLUMNS = ["Market", "Status", "Memory now", "Memory peak (24 h · 7 d)", "Disk", "Robot spend (7 d)", ""]
NOT_MEASURED = "not measured yet"
CLOUD_BROWSER = "its browser runs in Browser Use's cloud — no memory on this machine"
MEMBER_BROWSER = "its browser runs in Chrome on your computer (Browser Link) — no memory on this machine"

db.register_schema("""
CREATE TABLE IF NOT EXISTS business_disk (
  business_id TEXT PRIMARY KEY,
  measured_at REAL NOT NULL,
  total INTEGER NOT NULL DEFAULT 0,
  partial INTEGER NOT NULL DEFAULT 0,
  parts TEXT NOT NULL DEFAULT '{}'
);
""")


def fmt(n: float | None) -> str:
    return resources.fmt_bytes(n)


def _ago(ts: float | None, now: float | None = None) -> str:
    return ram._ago(ts, now)



def _size(st: os.stat_result) -> int:
    return getattr(st, "st_blocks", 0) * 512 or st.st_size


def walk_folder(folder: str | os.PathLike, deadline: float, limit: int = WALK_MAX_ENTRIES) -> tuple[dict, bool]:
    """The business folder in parts: ({part: [bytes, entries]}, partial)."""
    out = {k: [0, 0] for k in IN_FOLDER}
    try:
        if not os.path.isdir(folder) or os.path.islink(folder):
            return out, False
    except OSError:
        return out, False
    seen, partial = 0, False
    stack: list[tuple[str, str]] = [(os.fspath(folder), "")]
    while stack and not partial:
        path, part = stack.pop()
        try:
            it = os.scandir(path)
        except OSError:
            continue
        with it:
            for e in it:
                seen += 1
                if seen > limit or (seen % 256 == 0 and time.monotonic() > deadline):
                    partial = True
                    break
                if part == "":
                    p = "data" if e.name == "data" else "fits" if e.name == "fits" else \
                        "research" if e.name in RESEARCH_DIRS else "other"
                elif part == "data":
                    p = "raw" if e.name == "raw" else "tables" if e.name in TABLE_FILES else "data_other"
                else:
                    p = part
                try:
                    st = e.stat(follow_symlinks=False)
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                cell = out["data_other" if p == "data" else p]
                cell[0] += _size(st)
                cell[1] += 1
                if is_dir:
                    stack.append((e.path, p))
    return out, partial


def _named(root: pathlib.Path, match, deadline: float) -> tuple[int, int, bool]:
    """The entries of `root` whose name `match`es (a file, or a folder walked whole): (bytes, entries, partial)."""
    total = n = 0
    partial = False
    try:
        it = os.scandir(root)
    except OSError:
        return 0, 0, False
    with it:
        for e in it:
            if time.monotonic() > deadline:
                return total, n, True
            if not match(e.name):
                continue
            b, k, cut = resources.du(e.path, deadline)
            total, n, partial = total + b, n + k, partial or cut
    return total, n, partial


def _app_parts(b: dict, deadline: float) -> dict:
    """What the app keeps for the business outside its folder: {part: [bytes, entries, partial]}."""
    bid = b["id"]
    out: dict[str, list] = {}
    n, k, cut = resources.du(config.HOME / "browser" / bid, deadline)
    out["browser"] = [n, k, cut]
    from . import senior
    ids = {r["id"] for r in db.q("SELECT id FROM senior_reviews WHERE business_id=?", (bid,))}
    runs = {r["id"] for r in db.q("SELECT id FROM runs WHERE business_id=?", (bid,))}
    out["reviews"] = list(_named(pathlib.Path(senior.REVIEWS_DIR), lambda nm: nm in ids or nm in runs, deadline))
    out["screenshots"] = list(_named(config.SHOTS_DIR, lambda nm: nm.startswith(f"{bid}-"), deadline))
    out["logs"] = list(_named(config.LOG_DIR, lambda nm: nm.split(".", 1)[0] in runs, deadline))
    scratch = pathlib.Path(ram.scratch_root()) / bid
    out["scratch"] = list(resources.du(scratch, deadline)) if scratch.is_dir() else [0, 0, False]
    return out


def measure(b: dict) -> dict | None:
    """Walk the business's files now and store the result (never under the write lock: only the final write takes it)."""
    if not b:
        return None
    t0 = time.monotonic()
    deadline = t0 + WALK_MAX_S
    parts, partial = walk_folder(b["folder"], deadline)
    cells: dict[str, list] = {k: [v[0], v[1], partial] for k, v in parts.items()}
    try:
        cells.update(_app_parts(b, deadline + 2.0))
    except Exception:
        traceback.print_exc()
    total = sum(int(v[0]) for v in cells.values())
    cut = any(bool(v[2]) for v in cells.values())
    db.x("INSERT INTO business_disk(business_id, measured_at, total, partial, parts) VALUES(?,?,?,?,?) "
         "ON CONFLICT(business_id) DO UPDATE SET measured_at=excluded.measured_at, total=excluded.total, "
         "partial=excluded.partial, parts=excluded.parts", (b["id"], time.time(), total, int(cut), db.jdump(cells)))
    events.state(b["id"], "resources")
    return disk(b["id"])


_bg = {"running": set(), "last_tick": 0.0}
_bg_lock = threading.Lock()


def refresh(bid: str, *, background: bool = True) -> None:
    with _bg_lock:
        if bid in _bg["running"]:
            return
        _bg["running"].add(bid)

    def go():
        try:
            measure(db.business(bid))
        except Exception:
            traceback.print_exc()
        finally:
            with _bg_lock:
                _bg["running"].discard(bid)

    if background:
        threading.Thread(target=go, daemon=True, name=f"footprint-{bid}").start()
    else:
        go()


def refresh_archived(touched: set[str] | list[str]) -> list[str]:
    ids = sorted(set(touched))
    if not ids:
        return []
    bids = [r["id"] for r in db.q(f"SELECT id FROM businesses WHERE status='archived' AND id IN "
                                  f"({','.join('?' * len(ids))}) ORDER BY created_at", ids)]

    def go():
        for bid in bids:
            refresh(bid, background=False)

    if bids:
        threading.Thread(target=go, daemon=True, name="footprint-archived").start()
    return bids


def tick(now: float | None = None) -> str | None:
    """From ops.tick: the business whose disk figure is oldest (never measured, or over REFRESH_S) is walked in the background — one at a time, never an archived one."""
    now = now or time.time()
    with _bg_lock:
        if _bg["running"] or now - _bg["last_tick"] < TICK_EVERY:
            return None
        _bg["last_tick"] = now
    bid = due(now)
    if bid:
        refresh(bid)
    return bid


def due(now: float | None = None, ids: list[str] | None = None) -> str | None:
    """The business (among `ids`, when given) whose disk figure is oldest and due — never measured, or over REFRESH_S old — never an archived one."""
    now = now or time.time()
    only = f" AND b.id IN ({','.join('?' * len(ids))})" if ids else ""
    r = db.q1("SELECT b.id FROM businesses b LEFT JOIN business_disk d ON d.business_id=b.id WHERE b.status!='archived' "
              f"AND (d.measured_at IS NULL OR d.measured_at<?){only} ORDER BY COALESCE(d.measured_at, 0) LIMIT 1",
              (now - REFRESH_S, *(ids or ())))
    return r["id"] if r else None


def forget(bid: str) -> None:
    """A deleted business: its stored figures go."""
    db.x("DELETE FROM business_disk WHERE business_id=?", (bid,))


def _disk_row(r: dict | None) -> dict | None:
    if not r:
        return None
    parts = db.jload(r.get("parts"), {}) or {}
    return {"total": int(r["total"] or 0), "partial": bool(r["partial"]), "measured_at": r["measured_at"],
            "parts": {k: {"bytes": int((v or [0])[0] or 0), "entries": int((v or [0, 0])[1] or 0),
                          "partial": bool(len(v) > 2 and v[2])} for k, v in parts.items() if k in PARTS}}


def disk(bid: str) -> dict | None:
    """The stored figures: {total, partial, measured_at, parts: {part: {bytes, entries, partial}}}; None before the first walk."""
    return _disk_row(db.q1("SELECT * FROM business_disk WHERE business_id=?", (bid,)))


def _walked(bid: str, items: dict | None = None) -> dict | None:
    it = (items if items is not None else resources.sizes()["items"]).get(f"b:{bid}")
    if not it or it.get("bytes") is None:
        return None
    return {"total": int(it["bytes"]), "partial": bool(it.get("partial")), "measured_at": it.get("at"), "parts": {},
            "walked": True}


def known_disk(bid: str, stored: dict | None = None, walked: dict | None = None) -> dict | None:
    d = stored.get(bid) if stored is not None else disk(bid)
    return d or _walked(bid, walked)


def disk_label(d: dict | None) -> str:
    if not d:
        return NOT_MEASURED
    return ("≥ " if d["partial"] else "") + fmt(d["total"])


WALKED_ONLY = "its folder only so far — its parts and the app's files for it come with its own walk, within minutes"
APP_KEPT = {"browser": "its browser profile with its logins", "reviews": "its senior review dossiers",
            "screenshots": "its screenshots", "logs": "its robot logs", "scratch": "its robots' scratch files"}


def disk_split(d: dict | None) -> dict:
    if not d:
        return {"folder": None, "app": None, "app_parts": [], "partial": False}
    if d.get("walked"):
        return {"folder": int(d["total"]), "app": None, "app_parts": [], "partial": bool(d["partial"])}
    parts = d.get("parts") or {}
    app = [k for k in PARTS if k not in IN_FOLDER and (parts.get(k) or {}).get("bytes")]
    return {"folder": sum(int((parts.get(k) or {}).get("bytes") or 0) for k in IN_FOLDER),
            "app": sum(int(parts[k]["bytes"]) for k in app), "app_parts": app, "partial": bool(d["partial"])}


def kept_words(d: dict | None) -> str:
    s = disk_split(d)
    ge = "≥ " if s["partial"] else ""
    folder = (f"its folder ({ge}{fmt(s['folder'])}: data, research, memory)" if s["folder"] is not None else
              f"its folder (data, research, memory — its size is {NOT_MEASURED})")
    if s["app"] is None:
        return f"everything on disk — {folder} and its browser logins"
    if not s["app"]:
        return f"everything on disk — {folder}"
    names = [APP_KEPT.get(k, PARTS[k][0].lower()) for k in s["app_parts"]]
    what = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"everything on disk, {disk_label(d)} in all — {folder} and, outside it, {what} ({ge}{fmt(s['app'])})"



def _sample() -> dict | None:
    return resources._last.get("sample")


def memory_now(bid: str, sample: dict | None = None) -> dict:
    """What its processes hold now: {total, parts: [(label, bytes)], running: [what]} — its robots' and its browser's (the resources sampler) and its heavy operations in flight (ram.py)."""
    s = sample if sample is not None else _sample()
    procs = (s or {}).get("procs") or {}
    e = (procs.get("by_business") or {}).get(bid) or {}
    with ram._lock:
        ops = [o for o in ram._ops.values() if o.business_id == bid and not o.killed]
    heavy = [o for o in ops if o.kind != "robot" or not procs]
    parts = [("Robots", int(e.get("robot_rss") or 0)), ("Browser", int(e.get("browser_rss") or 0)),
             ("Heavy work", sum(int(o.using or 0) for o in heavy))]
    st = browser.open_state(bid)
    where = st["where"] if st["open"] else ("local" if e.get("browser") else None)
    return {"total": sum(n for _, n in parts), "parts": [p for p in parts if p[1]],
            "running": [ram.label(o, bid) for o in ops], "robots": int(e.get("robots") or 0),
            "browser": bool(where), "browser_where": where,
            "browser_words": CLOUD_BROWSER if where == "cloud" else MEMBER_BROWSER if where == "member" else "",
            "sampled": bool(procs)}


def peaks(bid: str, now: float | None = None) -> dict:
    """The peaks of its heavy operations (measured ram_ops rows): {d1, d7, kinds: {kind: {d1, d7}}} in bytes."""
    now = now or time.time()
    rows = db.q(f"SELECT kind, MAX(CASE WHEN ended_at>? THEN peak END) d1, MAX(peak) d7 FROM ram_ops WHERE "
                f"business_id=? AND ended_at>? AND {ram.MEASURED_SQL} GROUP BY kind", (now - DAY, bid, now - 7 * DAY))
    kinds = {r["kind"]: {"d1": int(r["d1"] or 0), "d7": int(r["d7"] or 0)} for r in rows}
    return {"d1": max((k["d1"] for k in kinds.values()), default=0),
            "d7": max((k["d7"] for k in kinds.values()), default=0), "kinds": kinds}


def reservation(bid: str, now: float | None = None) -> dict | None:
    """What its heaviest operation reserves when it next runs (ram.estimate over its operations of the last 7 days): {need, what} — None when none is known."""
    now = now or time.time()
    best = None
    for r in db.q("SELECT key, kind, name, MAX(ended_at) at FROM ram_ops WHERE business_id=? AND ended_at>? "
                  "GROUP BY key ORDER BY at DESC LIMIT 20", (bid, now - 7 * DAY)):
        try:
            need = ram.estimate(r["key"]).get("need")
        except Exception:
            need = None
        if need and (best is None or need > best["need"]):
            best = {"need": int(need), "what": ram.label({"kind": r["kind"], "name": r["name"], "business_id": bid},
                                                          bid)}
    return best


def cost(bid: str, now: float | None = None) -> dict:
    now = now or time.time()
    sums = "SELECT SUM(CASE WHEN ts>? THEN cost_usd END) d1, SUM(cost_usd) d7 FROM usage WHERE business_id=? AND ts>?"
    at = (now - DAY, bid, now - 7 * DAY)
    u, p = db.q1(sums, at) or {}, db.q1(sums + " AND source='image'", at) or {}
    f = db.q1("SELECT COUNT(*) n FROM fits WHERE business_id=? AND submitted_at>? AND engine!='local'",
              (bid, now - 7 * DAY)) or {}
    p1, p7 = float(p.get("d1") or 0), float(p.get("d7") or 0)
    return {"spend_d1": max(0.0, float(u.get("d1") or 0) - p1), "spend_d7": max(0.0, float(u.get("d7") or 0) - p7),
            "fits_d7": int(f.get("n") or 0), "pictures_d1": p1, "pictures_d7": p7}


def _spend_words(v: float) -> str:
    from . import safety
    return safety.fmt_cost(v)


def _peak_words(d1: int, d7: int) -> str:
    if not d7:
        return "no heavy work recorded in 7 days"
    return f"{fmt(d1) if d1 else '—'} · {fmt(d7)}"


def _memory_label(now_b: int, d7: int) -> str:
    """The list's short memory figure: what it holds now when something runs, and its 7-day peak."""
    bits = []
    if now_b:
        bits.append(f"{fmt(now_b)} now")
    if d7:
        bits.append(f"peak {fmt(d7)} (7 d)")
    return ", ".join(bits) or "no heavy work lately"



def compact_many(bs: list[dict], now: float | None = None) -> dict[str, dict]:
    now = now or time.time()
    ids = [b["id"] for b in bs]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    disks = {r["business_id"]: _disk_row(r) for r in db.q(f"SELECT * FROM business_disk WHERE business_id IN ({marks})",
                                                          ids)}
    pk = {r["business_id"]: r for r in db.q(
        f"SELECT business_id, MAX(CASE WHEN ended_at>? THEN peak END) d1, MAX(peak) d7 FROM ram_ops WHERE ended_at>? "
        f"AND {ram.MEASURED_SQL} AND business_id IN ({marks}) GROUP BY business_id", (now - DAY, now - 7 * DAY, *ids))}
    s, walked = _sample(), resources.sizes()["items"]
    out = {}
    for b in bs:
        d, p = known_disk(b["id"], disks, walked), pk.get(b["id"]) or {}
        mem = memory_now(b["id"], s) if b.get("status") != "archived" else {"total": 0}
        d1, d7 = int(p.get("d1") or 0), int(p.get("d7") or 0)
        dl, ml = disk_label(d), _memory_label(mem["total"], d7)
        out[b["id"]] = {"disk_bytes": d["total"] if d else None, "disk_label": dl, "partial": bool(d and d["partial"]),
                        "measured_at": d["measured_at"] if d else None,
                        "memory_now": mem["total"], "memory_peak_24h": d1, "memory_peak_7d": d7, "memory_label": ml,
                        "line": f"Disk {dl} · memory {ml}",
                        "tip": f"Disk: {dl}" + (f" (measured {_ago(d['measured_at'], now)}"
                                                + ("; its folder only so far" if d.get("walked") else "") + ")"
                                                if d else "")
                        + f". Memory: {ml} — the peak is of its heavy work (collectors, monitors, its robots' heavy "
                          "commands, P34 requests)."}
    return out


def _now_words(mem: dict, fit: dict | None, archived: bool = False) -> tuple[str, str]:
    if archived:
        if not fit:
            return "nothing runs — archived", "archived: nothing of it runs, here or at P34"
        return (f"nothing on this machine — archived, but its P34 fit {fit['id']} still runs at P34",
                f"archived: nothing of it runs on this machine, but P34 still runs fit {fit['id']} — cancelling it "
                "failed, and the state review tries again (P34 charges until it stops)")
    at_p34 = f"its P34 fit {fit['id']} runs at P34" if fit else ""
    cloud = f"; {mem['browser_words']}" if mem.get("browser_words") else ""
    if mem["total"]:
        return (fmt(mem["total"]), ", ".join(f"{lbl.lower()} {fmt(n)}" for lbl, n in mem["parts"])
                + (f"; {at_p34} (on P34's machines, not in this memory)" if at_p34 else "") + cloud)
    return ("nothing on this machine" + (f" — {at_p34}" if at_p34 else ""),
            "nothing of it runs on this machine now" + (f"; {at_p34} (on P34's machines, not in this memory)"
                                                        if at_p34 else "") + cloud)


def usage(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    archived = b.get("status") == "archived"
    d = known_disk(bid)
    split = disk_split(d)
    mem = memory_now(bid) if not archived else \
        {"total": 0, "parts": [], "running": [], "robots": 0, "browser": False, "sampled": False}
    at = float(((b.get("meta") or {}).get("archived") or {}).get("at") or now) if archived else now
    pk = peaks(bid, at)
    res = reservation(bid, at)
    c = cost(bid, now)
    rows = []
    for key in PARTS:
        cell = (d or {}).get("parts", {}).get(key)
        if not cell or not cell["bytes"]:
            continue
        label, tip = PARTS[key]
        rows.append({"key": key, "label": label, "tip": tip, "bytes": cell["bytes"],
                     "value": ("≥ " if cell["partial"] else "") + fmt(cell["bytes"]),
                     "where": "folder" if key in IN_FOLDER else "app"})
    mem_rows = []
    from . import archive as archive_
    fit = archive_.fit_left(bid)
    if archived:
        value, now_tip = _now_words(mem, fit, archived=True)
        mem_rows.append({"label": "Now", "value": value, "tip": now_tip})
    else:
        value, now_tip = _now_words(mem, fit)
        mem_rows.append({"label": "Now", "value": value,
                         "tip": now_tip + ("" if mem["sampled"] else " (its robots' own processes are not measured "
                                                                     "yet — they are within a few seconds)")})
        if mem["running"]:
            mem_rows.append({"label": "Running now", "value": "; ".join(mem["running"][:4])})
    mem_rows.append({"label": "Peak of its heavy work" + (" before it was archived" if archived else ""),
                     "value": _peak_words(pk["d1"], pk["d7"]),
                     "tip": "The highest memory one of its heavy operations used — over the last 24 hours · the last "
                            "7 days" + (" before it was archived" if archived else "") + ": "
                            + ("; ".join(f"{KIND_WORDS.get(k, k)} {_peak_words(v['d1'], v['d7'])}"
                                         for k, v in sorted(pk["kinds"].items())) or "none recorded")})
    if res:
        mem_rows.append({"label": "Reserves when it runs", "value": fmt(res["need"]),
                         "tip": f"What its heaviest operation ({res['what']}) is given when it starts, from what it "
                                "used before — memory the other markets cannot use meanwhile"})
    cost_rows = [{"label": "Robot spend, 24 h", "value": _spend_words(c["spend_d1"])},
                 {"label": "Robot spend, 7 days", "value": _spend_words(c["spend_d7"])},
                 {"label": "P34 fits, 7 days", "value": str(c["fits_d7"])},
                 *([{"label": "Pictures, 7 days", "value": f"${c['pictures_d7']:,.2f} on your OpenRouter key"}]
                   if c["pictures_d7"] else [])]
    return {"title": TITLE, "note": NOTE, "archived": archived,
            "disk": {"label": disk_label(d), "total": d["total"] if d else None, "partial": bool(d and d["partial"]),
                     "in_folder": fmt(split["folder"]) if d else None, "folder": b["folder"],
                     "measured": (f"measured {_ago(d['measured_at'], now)}"
                                  + (f" — {WALKED_ONLY}" if d.get("walked") else "")) if d else NOT_MEASURED,
                     "measured_at": d["measured_at"] if d else None, "rows": rows,
                     "heading": "Disk", "folder_heading": "In its folder", "app_heading": "Kept by the app for it"},
            "memory": {"heading": "Memory", "now": mem["total"], "peak_24h": pk["d1"], "peak_7d": pk["d7"],
                       "reserve": res["need"] if res else None, "rows": mem_rows},
            "cost": {"heading": "Cost", **c, "rows": cost_rows},
            "compact": compact_many([b], now)[bid]}


def table(now: float | None = None) -> dict:
    from . import archive, reconcile
    now = now or time.time()
    bs = db.businesses(include_archived=True)
    comp = compact_many(bs, now)
    spend = {r["business_id"]: float(r["s"] or 0) for r in db.q(
        "SELECT business_id, SUM(cost_usd) s FROM usage WHERE ts>? GROUP BY business_id", (now - 7 * DAY,))}
    for r in db.q("SELECT business_id, SUM(cost_usd) s FROM usage WHERE ts>? AND source='image' GROUP BY business_id",
                  (now - 7 * DAY,)):
        spend[r["business_id"]] = max(0.0, spend.get(r["business_id"], 0.0) - float(r["s"] or 0))
    rows = []
    for b in bs:
        c = comp[b["id"]]
        arch = b["status"] == "archived"
        rows.append({"id": b["id"], "name": b["name"], "archived": arch,
                     "status": reconcile.STATUS_WORDS.get(b["status"], b["status"]) if b["started"] or arch
                     else "Not started",
                     "memory_now": c["memory_now"], "memory_now_label": fmt(c["memory_now"]) if c["memory_now"] else "—",
                     "memory_peak_7d": c["memory_peak_7d"], "memory_peak_24h": c["memory_peak_24h"],
                     "memory_peak_label": _peak_words(c["memory_peak_24h"], c["memory_peak_7d"]),
                     "disk_bytes": c["disk_bytes"], "disk_label": c["disk_label"],
                     "spend_7d": spend.get(b["id"], 0.0), "spend_label": _spend_words(spend.get(b["id"], 0.0)),
                     "archive": archive.view(b)})
    rows.sort(key=lambda r: (r["archived"], 0 if r["archived"] else -(r["memory_peak_7d"] or 0),
                             0 if r["archived"] else -(r["memory_now"] or 0), -(r["disk_bytes"] or 0)))
    return {"title": TABLE_TITLE, "note": TABLE_NOTE, "columns": COLUMNS, "rows": rows}
