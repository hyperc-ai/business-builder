from __future__ import annotations

import csv
import fnmatch
import gzip
import io
import os
import pathlib
import shutil
import stat
import time
from typing import Any

from fastapi import HTTPException

from . import config, db, events

ROLE = "data_cleanup"
DAY = 86400
RECORDS_KEEP_DAYS = 180
WALK_MAX_ENTRIES = 400_000
DELETE_MAX = 200
CLEANUP_SHARE = 0.20
SCRATCH_DIRS_TOP = ("tmp", "temp", "scratch")
SCRATCH_DIRS_ANY = (".cache", "__pycache__")
SCRATCH_SUFFIXES = (".tmp", ".part")
BACKUP_SUFFIXES = (".bak", ".old")
TWIN_SUFFIXES = (".csv", ".csv.gz")
TWIN_COUNT_BUDGET_S = 10.0
TWIN_COUNT_MAX_BYTES = 4 << 30
BIZ_TRASH = ".trash"
RULES = ("scratch", "backup", "csv_twin", "fit_folder", "menu_run", "trash", "robot", "menu_history")

DEFAULTS: dict[str, Any] = {
    "data_leftover_days": 1, "data_raw_twin_days": 7, "data_fits_keep": 10, "data_fits_keep_days": 14,
    "data_menu_runs_keep": 10, "data_cleanup_robot": True, "data_cleanup_cap_credits": 0.15,
    "data_cleanup_every_s": 86400,
}

PROTECTED_DIRS = ("trades", "ledger", "memory", "skills", "collectors", "monitors", "publish", ".claude", ".agents",
                  ".p34-submissions", ".p34-contexts", "images")
P34_TABLES = ("menus", "sales", "current_menu", "catalog")
SIDE_TABLES = ("label_scores",)
LINE_MEMBERS = "data/line_members"
LINE_FILES = ("line_items.config.json", "line_items.manifest.json", "line_anchors.", "line_evidence.")
LINE_PREVIEW = "data/line_preview"
TEXT_STORES = "text/stores"
NEVER_NAMES = (".p34_api_key", ".p34_certified_identifier_key", "session-cookies.json")
RAW = ("data", "raw")

db.register_schema("""
CREATE TABLE IF NOT EXISTS data_cleanups (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  business_id TEXT,
  path TEXT NOT NULL,
  bytes INTEGER NOT NULL DEFAULT 0,
  rule TEXT NOT NULL,
  by TEXT NOT NULL,
  run_id TEXT,
  why TEXT NOT NULL DEFAULT '',
  pass_id INTEGER
);
CREATE INDEX IF NOT EXISTS data_cleanups_business ON data_cleanups(business_id, ts);
""")

WORDS = {
    "op_title": "Leftovers in the business folders (business data near your plan's limit)",
    "rule": {"scratch": "scratch files", "backup": "backups (*.bak, *.old)", "csv_twin": "CSV copies of Parquet tables",
             "fit_folder": "old fit requests", "menu_run": "old menu folders", "trash": "the business's own trash",
             "robot": "the clean-up robot's leftovers", "menu_history": "past menus cleared by the member"},
    "event": "business data clean-up: {n} leftover{s} deleted ({bytes}) — {what}",
    "robot_title": "Clean up leftovers",
    "robot_queued": ("business data is at {pct} % of your plan's {limit}: a clean-up robot looks for this business's own "
                     "leftovers (at most {cap} credits; it never touches money records, the P34 tables or raw data)"),
    "not_resumed": ("a clean-up robot is never continued by itself — the next data pass starts a new one when it is "
                    "still needed"),
    "advice_title": "What else could free business data in “{name}”",
    "outside": "not inside this business's folder",
    "missing": "not found",
    "link": "goes through a symbolic link: never followed",
    "protected": "must stay ({what})",
    "young": "changed in the last 24 hours: it may still be in use",
    "raw": ("raw data — compacting or deleting it is the member's decision: name it in your `hcb done` summary "
            "instead"),
    "folder_root": "the business folder itself",
    "why_required": "--why is required: say what the files are and why they can go",
    "paths_required": "give at least one path, relative to the business folder",
    "too_many": f"at most {DELETE_MAX} paths at once",
    "not_now": ("Deleting files through the app is for clean-ups when business data is near its plan's limit — not "
                "now: business data is {state}. Keep your folder tidy as you work (AGENTS.md hard rule 14) instead."),
    "robot_unneeded": ("the clean-up robot was not started — business data is {state} now; the next data pass starts "
                       "one if it is needed again"),
    "no_run": "only a robot's run may delete files through the app (a script cannot)",
    "job_no": ("A clean-up robot only deletes its business's own leftovers: `hcb {cmd}` is not part of it. Say what "
               "should follow in your `hcb done` summary."),
    "deleted_event": "clean-up robot deleted {n} file{s} ({bytes}): {why}",
    "protected_what": {"money": "money records", "p34": "a P34 table", "raw_newest": "the newest raw data",
                       "app": "the app's or the robot's records", "pack": "the market's data pack",
                       "scripts": "memory, skills, collectors or monitors", "key": "a key file"},
    "rules_text": [
        "The app deletes these leftovers by itself when business data is at 80 % of the plan's limit: scratch "
        "(tmp/, temp/, scratch/, .cache/, __pycache__/, *.tmp, *.part — untouched for a day), backups (*.bak, *.old — "
        "untouched for a day), CSV copies of Parquet tables (X.csv beside a newer X.parquet holding the same rows "
        "and columns; in data/raw/ only when both are older than 7 days), fit folders (fits/<session>/) of fits "
        "ended over 14 days ago beyond the newest 10, menu folders beyond the newest 10 (MENU.md and NOTES.md stay), "
        "the business's own .trash/.",
        "You may delete your own other leftovers — intermediate or derived files you can rebuild, duplicates — with "
        "`hcb cleanup delete PATH… --why \"…\"` while business data is near its limit.",
    ],
    "protected_text": ("Never deleted: trades/ and ledger/ (money records), the P34 tables (data/menus, sales, "
                       "current_menu, catalog), data/raw/ (its newest file in each folder and everything younger than "
                       "7 days — raw data is the member's decision), data/packs/, memory/, skills/, collectors/, "
                       "monitors/, publish/, images/, the .md and .json records at the folder's top, research/*.md|json, "
                       "menu_runs/*.md."),
}


def setting(key: str) -> Any:
    v = db.get_setting(key, DEFAULTS[key])
    d = DEFAULTS[key]
    try:
        return bool(v) if isinstance(d, bool) else type(d)(v)
    except (TypeError, ValueError):
        return d


def _s(n: int) -> str:
    return "" if n == 1 else "s"



def _rel(folder: pathlib.Path, p: pathlib.Path) -> str:
    return p.relative_to(folder).as_posix()


def protected(rel: str, *, is_dir: bool = False) -> str | None:
    parts = rel.split("/") if rel else [""]
    name = parts[-1].lower()
    if any(x in NEVER_NAMES for x in parts):
        return "key"
    if parts[0] in ("trades", "ledger"):
        return "money"
    if rel == "data/packs" or rel.startswith("data/packs/"):
        return "pack"
    if rel == LINE_MEMBERS or rel.startswith(LINE_MEMBERS + "/"):
        return "app"
    if rel in (LINE_PREVIEW, TEXT_STORES) or rel.startswith((LINE_PREVIEW + "/", TEXT_STORES + "/")):
        return "app" if is_dir or not name.endswith(SCRATCH_SUFFIXES + (".maint-tmp",)) else None
    if len(parts) == 2 and parts[0] == "data" and name.startswith(LINE_FILES) \
            and not name.endswith(BACKUP_SUFFIXES + SCRATCH_SUFFIXES + (".maint-tmp",)):
        return "app"
    if parts[0] in PROTECTED_DIRS:
        return "scripts"
    if is_dir:
        return "app" if rel in ("", "data", "data/raw", "research", "menu_runs", "fits") else None
    if len(parts) == 2 and parts[0] == "data" and any(name.startswith(t + ".") for t in P34_TABLES + SIDE_TABLES) \
            and not name.endswith(BACKUP_SUFFIXES + SCRATCH_SUFFIXES + (".maint-tmp",)):
        return "p34"
    if len(parts) == 1 and name.endswith((".md", ".json", ".toml")):
        return "app"
    if parts[0] == "research" and len(parts) == 2 and name.endswith((".md", ".json")):
        return "app"
    if parts[0] == "menu_runs" and ((len(parts) == 2 and name.endswith(".md"))
                                    or (len(parts) == 3 and parts[2] in ("MENU.md", "NOTES.md"))):
        return "app"
    return None


def _newest_raw(folder: pathlib.Path) -> set[str]:
    """The newest file of every folder under data/raw/ (relative paths) — the most recent raw data."""
    out: set[str] = set()
    root = folder.joinpath(*RAW)
    if root.is_symlink() or not root.is_dir():
        return out
    n = 0
    for here, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(here, d))]
        best, best_t = None, -1.0
        for f in files:
            n += 1
            p = os.path.join(here, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mtime > best_t:
                best, best_t = p, st.st_mtime
        if best:
            out.add(pathlib.Path(best).relative_to(folder).as_posix())
        if n > WALK_MAX_ENTRIES:
            break
    return out


def _raw_young(rel: str, st: os.stat_result, now: float) -> bool:
    return rel.startswith("data/raw/") and now - st.st_mtime < float(setting("data_raw_twin_days")) * DAY


def _age(st: os.stat_result, now: float) -> float:
    return now - st.st_mtime


def _bytes(p: pathlib.Path) -> int:
    from . import resources
    return int(resources.du(p, time.monotonic() + 10)[0])


def _tree_ok(p: pathlib.Path, folder: pathlib.Path, newest_raw: set[str], now: float, min_age: float) -> str | None:
    """Why a folder may not go whole (a link, something protected or young inside) — None when it may."""
    for here, dirs, files in os.walk(p, followlinks=False):
        for d in dirs:
            if os.path.islink(os.path.join(here, d)):
                return "link"
        for f in (*files, *dirs):
            q = pathlib.Path(here) / f
            try:
                st = q.lstat()
            except OSError:
                continue
            rel = _rel(folder, q)
            if stat.S_ISLNK(st.st_mode):
                return "link"
            if protected(rel, is_dir=stat.S_ISDIR(st.st_mode)) or rel in newest_raw:
                return "protected"
            if not stat.S_ISDIR(st.st_mode) and _age(st, now) < min_age:
                return "young"
    return None



def _scan_folder(b: dict, now: float) -> list[dict]:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or folder.is_symlink() or not folder.is_dir():
        return []
    try:
        folder.resolve().relative_to(config.WORKDIR.resolve())
    except (ValueError, OSError):
        return []
    left = float(setting("data_leftover_days")) * DAY
    raw_days = float(setting("data_raw_twin_days")) * DAY
    newest_raw = _newest_raw(folder)
    out: list[dict] = []
    seen = 0
    from . import maintenance
    job_holds = maintenance.holds_collectors(b)

    def add(p: pathlib.Path, rule: str, st: os.stat_result) -> None:
        rel = _rel(folder, p)
        d = stat.S_ISDIR(st.st_mode)
        out.append({"business_id": b["id"], "path": p, "rel": rel, "rule": rule, "dir": d,
                    "bytes": _bytes(p) if d else (getattr(st, "st_blocks", 0) * 512 or st.st_size)})

    for here, dirs, files in os.walk(folder, followlinks=False):
        h = pathlib.Path(here)
        rel_here = "" if h == folder else _rel(folder, h)
        keep = []
        for d in dirs:
            q = h / d
            rel = _rel(folder, q)
            if os.path.islink(q) or protected(rel, is_dir=True) in ("money", "pack", "scripts", "key"):
                continue
            if rel == "fits" or rel == "menu_runs":
                continue
            scratch = (rel_here == "" and d in (*SCRATCH_DIRS_TOP, BIZ_TRASH)) or d in SCRATCH_DIRS_ANY
            if scratch:
                rule = "trash" if (rel_here == "" and d == BIZ_TRASH) else "scratch"
                try:
                    ents = list(q.iterdir())
                except OSError:
                    ents = []
                for e in ents:
                    try:
                        st = e.lstat()
                    except OSError:
                        continue
                    if stat.S_ISLNK(st.st_mode):
                        continue
                    mt = st.st_mtime
                    if stat.S_ISDIR(st.st_mode):
                        why = _tree_ok(e, folder, newest_raw, now, left)
                        if why:
                            continue
                    elif now - mt < left or protected(_rel(folder, e)) or _rel(folder, e) in newest_raw:
                        continue
                    add(e, rule, st)
                continue
            keep.append(d)
        dirs[:] = keep
        for f in files:
            seen += 1
            q = h / f
            rel = _rel(folder, q)
            try:
                st = q.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or protected(rel) or rel in newest_raw or _raw_young(rel, st, now):
                continue
            low = f.lower()
            if low.endswith(".maint-tmp"):
                if not job_holds and now - st.st_mtime >= maintenance.JOB_HOLD_MAX_S:
                    add(q, "scratch", st)
            elif low.endswith(SCRATCH_SUFFIXES) and now - st.st_mtime >= left:
                add(q, "scratch", st)
            elif low.endswith(BACKUP_SUFFIXES) and now - st.st_mtime >= left:
                add(q, "backup", st)
            elif low.endswith(TWIN_SUFFIXES):
                stem = f[:-len(".csv.gz")] if low.endswith(".csv.gz") else f[:-len(".csv")]
                pq = h / (stem + ".parquet")
                if _twin_ok(q, pq, st, rel, now, raw_days):
                    add(q, "csv_twin", st)
        if seen > WALK_MAX_ENTRIES:
            break
    out += _fit_folders(b, folder, now)
    return out


def _twin_ok(twin: pathlib.Path, pq: pathlib.Path, st: os.stat_result, rel: str, now: float, raw_days: float) -> bool:
    try:
        pst = pq.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(pst.st_mode) or pst.st_size <= 0 or pst.st_mtime < st.st_mtime:
        return False
    if rel.startswith("data/raw/"):
        if now - st.st_mtime < raw_days or now - pst.st_mtime < raw_days:
            return False
    elif now - st.st_mtime < float(setting("data_leftover_days")) * DAY:
        return False
    try:
        import pyarrow.parquet as pqm
        md = pqm.read_metadata(str(pq))
        if md.num_columns <= 0:
            return False
        names = set(md.schema.names)
    except Exception:
        return False
    shape = _csv_shape(twin)
    if shape is None:
        return False
    header, rows = shape
    return rows == md.num_rows and bool(header) and set(header) <= names


def _csv_shape(p: pathlib.Path) -> tuple[list[str], int] | None:
    deadline = time.monotonic() + TWIN_COUNT_BUDGET_S
    try:
        fh = gzip.open(p, "rb") if p.name.lower().endswith(".gz") else open(p, "rb")
        with fh:
            first = fh.readline(1 << 20)
            if not first:
                return None
            header = next(csv.reader(io.StringIO(first.decode("utf-8-sig", errors="replace"))), [])
            header = [h.strip() for h in header]
            lines, total, last = (1 if first.endswith(b"\n") else 0), len(first), first[-1:]
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                lines += chunk.count(b"\n")
                total += len(chunk)
                last = chunk[-1:]
                if total > TWIN_COUNT_MAX_BYTES or time.monotonic() > deadline:
                    return None
    except (OSError, EOFError, ValueError, gzip.BadGzipFile):
        return None
    if last != b"\n":
        lines += 1
    return header, max(0, lines - 1)


def _fit_folders(b: dict, folder: pathlib.Path, now: float) -> list[dict]:
    from . import portfolio
    root = folder / "fits"
    if root.is_symlink() or not root.is_dir():
        return []
    keep_n, keep_days = int(setting("data_fits_keep")), float(setting("data_fits_keep_days")) * DAY
    rows = db.q("SELECT id, status, updated_at, submitted_at, observing FROM fits WHERE business_id=? "
                "ORDER BY submitted_at DESC", (b["id"],))
    newest = {r["id"] for r in rows[:keep_n]}
    live = {r["fit_id"] for r in db.q(f"SELECT fit_id FROM trades WHERE business_id=? AND fit_id IS NOT NULL AND "
                                      f"status IN ({','.join('?' * len(portfolio.LIVE))})",
                                      (b["id"], *portfolio.LIVE))}
    out = []
    for r in rows:
        if r["id"] in newest or r["id"] in live or r.get("observing") or r["status"] not in ("done", "failed"):
            continue
        if now - float(r.get("updated_at") or r.get("submitted_at") or now) < keep_days:
            continue
        p = root / r["id"]
        if p.parent != root or p.is_symlink() or not p.is_dir() or _tree_ok(p, folder, set(), now, 0) == "link":
            continue
        try:
            st = p.lstat()
        except OSError:
            continue
        out.append({"business_id": b["id"], "path": p, "rel": _rel(folder, p), "rule": "fit_folder", "dir": True,
                    "bytes": _bytes(p)})
    return out


def _businesses() -> list[dict]:
    return db.businesses(include_archived=True)


def plan(now: float | None = None) -> dict:
    """The data_leftovers op's plan: {items: [{target, label, bytes, count}], bytes, count, found: [...]}."""
    from . import cleanup
    now = now or time.time()
    found: list[dict] = []
    for b in _businesses():
        try:
            found += _scan_folder(b, now)
        except Exception:
            continue
    menu_bytes, menu_n = 0, 0
    for archived in (False, True):
        for r in cleanup.due_menu_runs(archived, keep=int(setting("data_menu_runs_keep"))):
            menu_bytes += r["bytes"]
            menu_n += 1
    names = {b["id"]: b["name"] for b in _businesses()}
    per: dict[str, dict] = {}
    for f in found:
        e = per.setdefault(f["business_id"], {"target": f["business_id"], "label": names.get(f["business_id"], "?"),
                                              "bytes": 0, "count": 0})
        e["bytes"] += f["bytes"]
        e["count"] += 1
    total = sum(f["bytes"] for f in found) + menu_bytes
    return {"items": list(per.values()), "bytes": total, "count": len(found) + menu_n, "found": found,
            "menu_runs": menu_n}


def _record(business_id: str | None, rel: str, n: int, rule: str, by: str, *, run_id: str | None = None,
            why: str = "", pass_id: int | None = None) -> None:
    db.insert("data_cleanups", {"ts": time.time(), "business_id": business_id, "path": rel[:500], "bytes": int(n),
                                "rule": rule, "by": by, "run_id": run_id, "why": why[:500], "pass_id": pass_id})


def _delete(p: pathlib.Path, is_dir: bool) -> bool:
    try:
        if is_dir:
            shutil.rmtree(p)
        else:
            p.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def apply(pass_id: int | None = None, now: float | None = None) -> dict:
    """Delete the data_leftovers plan's leftovers (each checked again right before: still there, not a link, not protected), record each, trim the old menu folders; {bytes, count}."""
    from . import cleanup, resources
    now = now or time.time()
    p = plan(now)
    freed, n = 0, 0
    by_biz: dict[str, dict] = {}
    for f in p["found"]:
        path: pathlib.Path = f["path"]
        try:
            st = path.lstat()
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or protected(f["rel"], is_dir=f["dir"]) in ("money", "p34", "pack", "scripts",
                                                                               "key"):
            continue
        if _delete(path, f["dir"]):
            freed += f["bytes"]
            n += 1
            _record(f["business_id"], f["rel"], f["bytes"], f["rule"], "app", pass_id=pass_id,
                    why=WORDS["rule"][f["rule"]])
            e = by_biz.setdefault(f["business_id"], {"n": 0, "bytes": 0, "rules": set()})
            e["n"] += 1
            e["bytes"] += f["bytes"]
            e["rules"].add(f["rule"])
    sizes: dict = {}
    trimmed = 0
    keep = int(setting("data_menu_runs_keep"))
    for archived in (False, True):
        rows = cleanup.due_menu_runs(archived, keep=keep)
        trimmed += cleanup.trim_menu_runs(now, sizes=sizes, archived=archived, keep=keep)
        for r in rows:
            _record(r["business_id"], str(pathlib.Path(r["path"]).name), r["bytes"], "menu_run", "app",
                    pass_id=pass_id, why=WORDS["rule"]["menu_run"])
    freed += int(sizes.get("menu_runs", 0))
    n += trimmed
    for bid, e in by_biz.items():
        events.emit("system", WORDS["event"].format(n=e["n"], s=_s(e["n"]), bytes=_fmt(e["bytes"]),
                                                    what=", ".join(WORDS["rule"][r] for r in sorted(e["rules"]))),
                    business_id=bid)
    prune(now)
    if freed:
        resources.invalidate_sizes()
        from . import data_quota
        data_quota.invalidate()
    return {"bytes": freed, "count": n}


def prune(now: float | None = None) -> int:
    """The records older than RECORDS_KEEP_DAYS go (cleanup.daily) — how many."""
    cut = (now or time.time()) - RECORDS_KEEP_DAYS * DAY
    n = int((db.q1("SELECT COUNT(*) n FROM data_cleanups WHERE ts<?", (cut,)) or {}).get("n") or 0)
    if n:
        db.x("DELETE FROM data_cleanups WHERE ts<?", (cut,))
    return n


def _fmt(n: float | None) -> str:
    from . import data_quota
    return data_quota.fmt(n)


def records(business_id: str | None = None, limit: int = 50) -> list[dict]:
    if business_id:
        return db.q("SELECT * FROM data_cleanups WHERE business_id=? ORDER BY id DESC LIMIT ?", (business_id, limit))
    return db.q("SELECT * FROM data_cleanups ORDER BY id DESC LIMIT ?", (limit,))



def cleanup_prompt(b: dict, m: dict, mine: int | None) -> str:
    from . import data_quota, prompts, safety
    task = prompts.ACTION_PROMPTS[ROLE].format(pct=data_quota._pct(m["pct"]), limit=data_quota.fmt(m["limit"]),
                                               mine=data_quota.fmt(mine) if mine is not None else "an unknown amount",
                                               cap=safety.fmt_cost(float(setting("data_cleanup_cap_credits"))))
    return prompts.action_prompt(task, None)


def queue_cleanup_robots(m: dict | None = None, now: float | None = None) -> list[str]:
    from . import data_quota, orchestrator
    m = m or data_quota.measure(force=True)
    if m["level"] not in ("warn", "full") or not m["used"] or not setting("data_cleanup_robot"):
        return []
    now = now or time.time()
    folders = [b for b in db.businesses(include_archived=True)]
    even = m["limit"] / max(1, len(folders))
    out = []
    for b in db.businesses():
        if not b.get("started") or b["status"] in ("paused", "archived"):
            continue
        mine = data_quota.business_bytes(b)
        if mine is None or mine < CLEANUP_SHARE * m["used"] or mine <= even:
            continue
        if now - float((b.get("meta") or {}).get("data_cleanup_at") or 0) < float(setting("data_cleanup_every_s")):
            continue
        rid = orchestrator.queue_subtask(b, ROLE, WORDS["robot_title"], cleanup_prompt(b, m, mine),
                                         meta={"cap_credits": float(setting("data_cleanup_cap_credits"))})
        if rid:
            db.merge_meta(b["id"], data_cleanup_at=now)
            events.emit("supervisor", WORDS["robot_queued"].format(
                pct=data_quota._pct(m["pct"]), limit=data_quota.fmt(m["limit"]),
                cap=float(setting("data_cleanup_cap_credits"))), business_id=b["id"], run_id=rid)
            out.append(rid)
    return out


def after_run(b: dict, run: dict) -> None:
    try:
        from . import data_quota, maintenance, resources
        resources.invalidate_sizes()
        data_quota.invalidate()
        summary = (run.get("summary") or "").strip()
        if not summary or run.get("status") != "done":
            return
        clean, _errs = maintenance.validate_proposals([{
            "kind": "note", "business_id": b["id"], "title": WORDS["advice_title"].format(name=b["name"])[:120],
            "why": summary[:maintenance.JOB_ADVICE_MAX], "bytes_estimate": 0}])
        if clean:
            maintenance._store_robot(None, clean)
    except Exception:
        pass


def unneeded(run: dict) -> bool:
    if (run.get("role") or "") != ROLE or run.get("status") != "queued":
        return False
    from . import codex_runner, data_quota
    level = data_quota.measure(force=True)["level"]
    if level in ("warn", "full"):
        return False
    state = {"none": "not limited by your plan", "ok": "well under the limit"}.get(level, level)
    if codex_runner.stop_if_active(run["id"], WORDS["robot_unneeded"].format(state=state)):
        events.emit("supervisor", WORDS["robot_unneeded"].format(state=state), business_id=run.get("business_id"),
                    run_id=run["id"])
    return True


def is_cleanup_run(run_id: str | None) -> bool:
    if not run_id:
        return False
    r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
    return bool(r and (r["role"] or "") == ROLE)


ROBOT_REFUSED = ("ask", "browser", "collector_run", "collector_add", "monitor_add",
                 "login_probe", "login_show", "login_propose", "login_verify", "login_run")


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    """A clean-up robot (ROLE) works on its folder's leftovers only: no question, no browser, no collecting and nothing that spends (market_updates.SPEND_COMMANDS) — agent_api.agent_call's chain."""
    from . import market_updates
    if (cmd not in ROBOT_REFUSED and cmd not in market_updates.SPEND_COMMANDS) or not is_cleanup_run(ctx.get("run_id")):
        return None
    return WORDS["job_no"].format(cmd=cmd.replace("_", " "))



def _business(ctx: dict) -> dict:
    b = ctx.get("b")
    if not b:
        raise HTTPException(422, {"errors": ["this command needs a business (HCB_BUSINESS is not set)"]})
    return b


def storage_view(b: dict, run_id: str | None = None) -> dict:
    """`hcb data storage`: the measurement, this business's biggest folders (a stat-only walk), the rules."""
    from . import data_quota, maintenance
    folder = pathlib.Path(b["folder"])
    try:
        rel = folder.resolve().relative_to(config.WORKDIR.resolve()).as_posix()
        sizes = maintenance.tool_folder_sizes(f"markets/{rel}", depth=2)
    except (ValueError, OSError):
        sizes = {"error": "the business folder is not in the business data folder"}
    m = data_quota.measure(force=True)
    return {"storage": data_quota.view(), "level": m["level"], "this_business": data_quota.fmt(
                data_quota.business_bytes(b)) if data_quota.business_bytes(b) is not None else None,
            "folders": sizes, "rules": WORDS["rules_text"], "protected": WORDS["protected_text"],
            "may_delete_now": m["level"] in ("warn", "full"),
            "recent_cleanups": [{k: r[k] for k in ("ts", "path", "bytes", "rule", "by", "why")}
                                for r in records(b["id"], 20)]}


def _check_path(folder: pathlib.Path, raw: Any, newest_raw: set[str], now: float) -> tuple[pathlib.Path | None, str,
                                                                                        str | None]:
    """(the path, its relative form, why it is refused or None)."""
    s = str(raw or "").strip()
    if not s:
        return None, s, WORDS["missing"]
    p = pathlib.Path(s)
    if p.is_absolute():
        try:
            p = p.relative_to(folder)
        except ValueError:
            return None, s, WORDS["outside"]
    parts = [x for x in p.parts if x not in ("", ".")]
    if not parts:
        return None, s, WORDS["folder_root"]
    if ".." in parts:
        return None, s, WORDS["outside"]
    q = folder
    for x in parts:
        q = q / x
        try:
            if q.is_symlink():
                return None, s, WORDS["link"]
        except OSError:
            return None, s, WORDS["missing"]
    rel = "/".join(parts)
    try:
        st = q.lstat()
    except OSError:
        return None, rel, WORDS["missing"]
    is_dir = stat.S_ISDIR(st.st_mode)
    what = protected(rel, is_dir=is_dir)
    if what or rel in newest_raw:
        return None, rel, WORDS["protected"].format(what=WORDS["protected_what"][what or "raw_newest"])
    if rel == "data/raw" or rel.startswith("data/raw/"):
        return None, rel, WORDS["raw"]
    if is_dir:
        why = _tree_ok(q, folder, newest_raw, now, DAY)
        if why:
            return None, rel, WORDS["link" if why == "link" else "protected" if why == "protected" else "young"].format(
                what=WORDS["protected_what"]["app"])
    elif now - st.st_mtime < DAY:
        return None, rel, WORDS["young"]
    return q, rel, None


def delete_paths(b: dict, paths: Any, why: Any, run_id: str | None) -> dict:
    from . import data_quota, resources
    errs = []
    if not isinstance(why, str) or not why.strip():
        errs.append(WORDS["why_required"])
    if not isinstance(paths, list) or not paths:
        errs.append(WORDS["paths_required"])
    elif len(paths) > DELETE_MAX:
        errs.append(WORDS["too_many"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    folder = pathlib.Path(b["folder"])
    now = time.time()
    newest_raw = _newest_raw(folder)
    deleted, refused, freed = [], [], 0
    for raw in paths:
        q, rel, bad = _check_path(folder, raw, newest_raw, now)
        if bad:
            refused.append({"path": rel or str(raw), "why": bad})
            continue
        is_dir = q.is_dir() and not q.is_symlink()
        n = _bytes(q) if is_dir else (getattr(q.lstat(), "st_blocks", 0) * 512 or q.lstat().st_size)
        if _delete(q, is_dir):
            deleted.append(rel)
            freed += n
            _record(b["id"], rel, n, "robot", "robot", run_id=run_id, why=why.strip())
        else:
            refused.append({"path": rel, "why": WORDS["missing"]})
    if deleted:
        events.emit("system", WORDS["deleted_event"].format(n=len(deleted), s=_s(len(deleted)), bytes=_fmt(freed),
                                                            why=why.strip()[:200]),
                    business_id=b["id"], run_id=run_id)
        resources.invalidate_sizes()
        data_quota.invalidate()
    return {"deleted": deleted, "refused": refused, "freed_bytes": freed, "freed": _fmt(freed)}


def register_agent_commands() -> None:
    from . import agent_api

    @agent_api.handler("data_storage")
    def data_storage(ctx, body):
        return storage_view(_business(ctx), ctx.get("run_id"))

    @agent_api.handler("cleanup_delete")
    def cleanup_delete(ctx, body):
        from . import data_quota
        b = _business(ctx)
        if not ctx.get("run_id"):
            raise HTTPException(403, {"errors": [WORDS["no_run"]]})
        level = data_quota.measure(force=True)["level"]
        if level not in ("warn", "full"):
            raise HTTPException(403, {"errors": [WORDS["not_now"].format(
                state={"none": "not limited by your plan", "ok": "well under the limit"}.get(level, level))]})
        return delete_paths(b, (body or {}).get("paths"), (body or {}).get("why"), ctx.get("run_id"))
