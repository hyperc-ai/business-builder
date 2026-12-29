"""Member-confirmed cleanup of the *history table*, never menu run folders or the sales tape."""
from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import stat
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from . import config, db, events, p34, writeoff_horizon

OP = "clear_menu_history"
CHANGED = "The menu history or selection changed. Review it again."
WARNING = ("The current menu, raw data, sales, trades and completed fits stay. This resets the saved P34 "
           "context. Future fits may need the history rebuilt. Collectors may recreate it.")
SCOPE = {"all": "all past menus", "marked": "marked menus", "older": "menus outside the next fit window"}


def _key(value) -> str:
    return hashlib.sha256(db.jdump(value).encode()).hexdigest()[:32]


def _source(b: dict):
    folder = Path(b["folder"])
    data = folder / "data"
    if (folder.parent != config.WORKDIR or folder.is_symlink() or data.is_symlink()
            or folder.name in (".", "..")):
        raise RuntimeError("History must be inside the market folder without symbolic links.")
    paths = [data / ("menus." + ext) for ext in ("parquet", "csv", "json", "jsonl")]
    files = [p for p in paths if os.path.lexists(p)]
    if not files:
        return None
    if len(files) != 1 or files[0].suffix not in (".csv", ".parquet"):
        raise RuntimeError("Cleanup needs a single CSV or Parquet history. Check for alternate copies.")
    path = files[0]
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise RuntimeError("History must be a regular file without links.")
    token = _key([b["id"], str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size])
    return path, st, token


def selection(b: dict) -> dict:
    try:
        src = _source(b)
    except (OSError, RuntimeError):
        return {}
    if not src:
        return {}
    version = src[2]
    row = db.q1("SELECT marks FROM history_cleanup_marks WHERE business_id=? AND version=?", (b["id"], version))
    marks = db.jload(row["marks"]) if row else []
    return {"version": version, "all": marks == "all", "ids": marks if isinstance(marks, list) else []}


def mark(bid: str, version: str, action: str, menu: str | None) -> dict:
    if action == "add":
        b = db.business(bid)
        src = _source(b) if b else None
        if not src or src[2] != version or not any(row["menu"] == menu for row in _order(src[0])):
            raise RuntimeError(CHANGED)
    with db._write_lock:
        b = db.business(bid)
        s = selection(b) if b else {}
        if not s or s["version"] != version:
            raise RuntimeError(CHANGED)
        if action in ("all", "clear"):
            marks = "all" if action == "all" else []
        elif action in ("add", "remove") and isinstance(menu, str) and 0 < len(menu) <= 512 and not s["all"]:
            ids = set(s["ids"])
            (ids.add if action == "add" else ids.discard)(menu)
            marks = sorted(ids)
        else:
            raise ValueError("Choose a menu, mark all or clear the marks.")
        db.x("INSERT OR REPLACE INTO history_cleanup_marks(business_id,version,marks) VALUES(?,?,?)",
             (bid, version, db.jdump(marks)))
    events.state(None, "maintenance")
    return selection(b)


def _order(path: Path) -> list:
    from . import history_menus
    order = history_menus._column_order(path)
    if order is None or len({r["menu"] for r in order}) != len(order):
        raise RuntimeError("The history cannot be read unambiguously. Check its menu and T columns.")
    return order


def _sent(b, order):
    """The same ranking and row cap as a fit."""
    import numpy as np

    sizes = np.array([r["rows"] for r in order], dtype="int64")
    ids = [r["menu"] for r in order]
    win = p34._capped(p34.window_of(b), sizes, ids, writeoff_horizon.weeks_of(b),
                      lambda: p34.current_rows(b["folder"]))
    horizon = p34.cap_horizon(win)
    perm = p34.settled_order([r["T"] for r in order], horizon) if horizon and ids else None
    if perm is not None:
        sizes, ids = sizes[perm], [ids[i] for i in perm]
    return set(ids[:p34.window_menus(win, sizes, ids)])


def summary(b: dict) -> dict | None:
    """No large scans on page redraws or in disk_report."""
    from . import profile
    out = {"target": b["id"], "label": b["name"], "archived": b["status"] == "archived"}
    try:
        src = _source(b)
        if not src:
            return None
        path, st, version = src
        marks = selection(b)
        if marks.get("version") != version:
            raise RuntimeError(CHANGED)
        count = sent = None
        hit = p34.window_preview(b["folder"], p34.window_of(b)) or {}
        if hit.get("counts"):
            count = hit["measured"]["history"]["menus"]
            cur = (hit["measured"].get("current") or {}).get("rows")
            if p34.needs_cap(hit["counts"]["rows"], cur):
                cap = p34.cap_spec(None if p34.window_of(b) else writeoff_horizon.weeks_of(b), cur)
                hit = p34.window_preview(b["folder"], cap) or {}
            sent = hit.get("counts", {}).get("menus")
        else:
            t = profile.totals(b["id"]) or {}
            if (t.get("sig") or [None])[0] == [path.name, st.st_mtime_ns, st.st_size]:
                count = t.get("menus")
            if (count is None or p34.window_of(b)) and st.st_size <= 4 << 20:
                order = _order(path)
                count, sent = len(order), len(_sent(b, order))
            elif not p34.window_of(b) and not p34.needs_cap(t.get("rows"), lambda: p34.current_rows(b["folder"])):
                sent = count
        if count == 0:
            return None
        return {**out, "version": version, "bytes": st.st_size, "count": count, "sent": sent,
                "marked": "all" if marks["all"] else len(marks["ids"])}
    except (OSError, RuntimeError) as e:
        return {**out, "refusal": str(e) if isinstance(e, RuntimeError) else CHANGED}


def inventory() -> list:
    return [s for b in db.businesses(include_archived=True) if (s := summary(b))]


def _revision(b, marks):
    return _key([marks, b["name"], b["status"] == "archived", p34.window_of(b), writeoff_horizon.weeks_of(b)])


def _item(b: dict, scope: str, version: str | None = None) -> dict:
    from . import maintenance
    src = _source(b)
    if not src or (version is not None and version != src[2]):
        raise RuntimeError(CHANGED)
    path, st, token = src
    order = _order(path)
    expected = {r["menu"]: r["rows"] for r in order}
    s = selection(b)
    if s.get("version") != token:
        raise RuntimeError(CHANGED)
    sent = _sent(b, order)
    if scope == "suggest":
        scope = "marked" if s["all"] or s["ids"] else "all" if b["status"] == "archived" else "older"
    ids = list(expected)
    if scope == "older":
        last = max((i for i, mid in enumerate(ids) if mid in sent), default=-1)
        ids = ids[last + 1:]
    elif scope == "marked" and not s["all"]:
        ids = s["ids"]
    if not ids or not set(ids) <= expected.keys():
        raise RuntimeError("No matching past menus. Refresh History and review the marks.")
    fit_count = len(sent.intersection(ids))
    count = len(ids)
    name = b["name"]
    label = f"“{name}” · {SCOPE[scope]} ({count:,} of {len(order):,}, {fit_count:,} in the next fit window)"
    if scope == "marked" and not s["all"]:
        label += " · " + ", ".join(ids[:8]) + (" …" if len(ids) > 8 else "")
    revision = _revision(b, s)
    key = _key([revision, scope, ids, sorted(sent)])
    return {"target": b["id"], "label": name, "bytes": st.st_size, "count": count, "version": token,
            "scope": scope, "key": key, "revision": revision, "expected": expected, "selected": ids,
            "line": f"{label} · source table {maintenance.fmt(st.st_size)}"}


def propose(bid=None):
    items = []
    for b in db.businesses(include_archived=True):
        if bid and bid != b["id"]:
            continue
        s = selection(b)
        if not s:
            continue
        if not (s["all"] or s["ids"] or b["status"] == "archived" or p34.window_of(b)):
            info = summary(b) or {}
            if not info.get("count") or info.get("sent") == info["count"]:
                continue
        try:
            items.append(_item(b, "suggest", s["version"]))
        except (OSError, RuntimeError):
            continue
    return {"items": items, "count": len(items), "bytes": sum(i["bytes"] for i in items)}


def review(body: dict):
    mode, targets = body.get("mode"), body.get("targets")
    if mode not in ("trash", "permanent") or not isinstance(targets, list) or not targets:
        raise ValueError("Choose a deletion mode and one or more businesses.")
    items, seen = [], set()
    for t in targets:
        if not isinstance(t, dict) or t.get("scope") not in ("marked", "all") or not isinstance(t.get("version"), str):
            raise ValueError("Each selection needs a scope and a history version.")
        bid = t.get("business_id")
        if not isinstance(bid, str) or bid in seen:
            raise ValueError("Select each business once.")
        b = db.business(bid)
        if not b:
            raise RuntimeError(CHANGED)
        seen.add(bid)
        items.append(_item(b, t["scope"], t["version"]))
    key = _key([mode, [i["key"] for i in items]])
    action = "Delete permanently" if mode == "permanent" else "Move to trash"
    note = ("This bypasses Trash and cannot be undone." if mode == "permanent" else
            "Items in Trash can still use disk space until deleted or expired.")
    confirm = "\n".join(i["line"] for i in items) + "\n\n" + WARNING + " " + note
    return items, {"plan_key": key, "confirm": confirm, "action": action}


def _prepare(item, path, keep, gone):
    from . import ram
    try:
        op = ram.wait_for(business_id=None, kind="profile", name="history-cleanup", command="split past menus",
                          max_wait=15)
    except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
        raise RuntimeError(f"Waiting for memory. Try again later. {e}") from e
    result = {}
    try:
        job = dict(source=path, keep=keep, trash=gone, expected=item["expected"], selected=item["selected"])
        result = ram.run_process(op, [sys.executable, "-m", "bizbuilder.history_cleanup_child"],
                                 cwd=str(Path(__file__).resolve().parent.parent), input_text=db.jdump(job),
                                 timeout=600, stderr_apart=True)
    finally:
        ram.finish(op, result.get("code"), maxrss=result.get("maxrss", 0))
    out = db.jload(result.get("out"), {})
    if result.get("code") != 0 or not isinstance(out, dict) or not isinstance(out.get("keep"), bool):
        raise RuntimeError("Could not safely split the history. Check menu ids, T, disk space and memory.")
    return out["keep"]


def _idle(b):
    from . import orchestrator, p34_context, profile, scheduler_scripts
    bid = b["id"]
    if db.q1("SELECT 1 FROM runs WHERE business_id=? AND status='running' AND kind!='scheduler'", (bid,)):
        raise RuntimeError("A robot is running. Retry when it finishes.")
    if bid in profile._active or bid in orchestrator._measuring:
        raise RuntimeError("History is being measured. Retry when it finishes.")
    if (db.q1("SELECT 1 FROM fits WHERE business_id=? AND status IN ('grounding','queued','processing','partial')",
              (bid,)) or p34_context.building(bid) or p34.pending_submission(b) or p34.pending_context(b)):
        raise RuntimeError("A fit or context is in progress. Retry when it finishes.")
    for table in ("collectors", "monitors"):
        if any(f"{table}:{r['id']}" in scheduler_scripts._running
               for r in db.q(f"SELECT id FROM {table} WHERE business_id=?", (bid,))):
            raise RuntimeError("A collector or monitor is running. Retry when it finishes.")


def _check(item):
    b = db.business(item["target"])
    if not b:
        raise RuntimeError(CHANGED)
    _idle(b)
    if _revision(b, selection(b)) != item["revision"]:
        raise RuntimeError(CHANGED)
    return b


def _publish(item, path, keep, stage, entry, backup, saved, who):
    """Short commit section."""
    from . import orchestrator, profile, scheduler_scripts
    bid = item["target"]
    with (orchestrator._housekeep_lock, scheduler_scripts._lock, orchestrator._measuring_lock,
          profile._lock, db._write_lock):
        _check(item)
        conn = db.connect()
        published = changed = False
        try:
            for table in ("history_cleanup_marks", "history_profile", "data_profile"):
                conn.execute(f"DELETE FROM {table} WHERE business_id=?", (bid,))
            conn.execute("UPDATE data_status SET measured='{}', measured_at=NULL WHERE business_id=?", (bid,))
            conn.execute("UPDATE p34_contexts SET status='dropped', drop_reason='member cleared past menus' "
                         "WHERE business_id=? AND status='ready'", (bid,))
            mode = "trash" if stage else "permanent"
            conn.execute("INSERT INTO data_cleanups(ts,business_id,path,bytes,rule,\"by\",why) "
                         "VALUES(?,?,?,?, 'menu_history','member',?)",
                         (time.time(), bid, f"data/{path.name}", saved,
                          f"{who} cleared {item['count']} past menus ({mode})"))
            os.link(path, backup, follow_symlinks=False)
            if stage:
                if not keep and not (stage / path.name).exists():
                    os.link(path, stage / path.name, follow_symlinks=False)
                stage.rename(entry)
                published = True
            if keep:
                os.replace(keep, path)
            else:
                path.unlink()
            changed = True
            conn.commit()
        except BaseException:
            conn.rollback()
            if changed:
                os.replace(backup, path)
            if published:
                entry.rename(stage)
            raise


def _one(item: dict, mode: str, who: str):
    from . import archive, data_quota, footprint, history_menus, maintenance, orchestrator, p34_context
    bid = item["target"]
    with ExitStack() as stack:
        for lock in (archive._lock(bid), orchestrator._fit_lock(bid), p34_context._plan_lock(bid)):
            if not lock.acquire(blocking=False):
                raise RuntimeError("A business change, fit or context build is in progress.")
            stack.callback(lock.release)
        b = _check(item)
        path, st, _ = _source(b)
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=path.parent, prefix=".history-")))
        keep = temp / path.name
        stage = gone = entry = None
        if mode == "trash":
            root = config.TRASH_DIR
            if root.is_symlink() or not root.is_dir():
                raise RuntimeError("The trash folder is unavailable.")
            parent = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root.parent, prefix=".history-")))
            stage = parent / "entry"
            stage.mkdir()
            gone = stage / path.name
        retained = _prepare(item, path, keep, gone)
        if retained:
            keep.chmod(stat.S_IMODE(st.st_mode) & 0o777)
        else:
            keep = None
        if stage:
            now = time.time()
            entry = root / f"history-{secrets.token_hex(12)}-{int(now)}"
            meta = {"kind": "menu_history", "name": f"Past menus · {b['name']} ({item['count']:,})",
                    "business_id": bid, "deleted_at": now, "count": item["count"]}
            (stage / maintenance.TRASH_META).write_text(db.jdump(meta))
            if not retained and (st.st_dev != stage.stat().st_dev or data_quota.applies()):
                shutil.copyfile(path, gone)
        saved = max(0, st.st_size - (keep.stat().st_size if keep else 0))
        _publish(item, path, keep, stage, entry, temp / "original", saved, who)
    history_menus.cache_clear()
    data_quota.invalidate()
    footprint.refresh(bid)
    events.emit("system", f"{who} cleared {item['count']} past menus ({mode})", business_id=bid)
    events.state(bid, "data")
    events.state(bid, "menus")
    if b["status"] != "archived":
        orchestrator.measure_business(bid, b["folder"])
    return saved


def execute(items: list, mode: str, who: str) -> dict:
    from . import resources
    for item in items:
        _check(item)
    count = saved = 0
    for item in items:
        try:
            saved += _one(item, mode, who)
        except Exception as e:
            why = str(e) if isinstance(e, RuntimeError) else f"Cleanup failed ({type(e).__name__}). Check disk space."
            raise RuntimeError(f"{count:,} menus cleared before stopping at “{item['label']}”. {why}") from e
        finally:
            resources.invalidate_sizes()
            events.state(None, "maintenance")
            events.state(None, "resources")
        count += item["count"]
    verb = "Moved to trash" if mode == "trash" else "Permanently deleted"
    return {"said": f"{verb} · {count:,} past menus.", "count": count, "bytes": saved if mode == "permanent" else 0}
