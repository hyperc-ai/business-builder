from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sys
import threading
import time
from typing import Any

from . import config, db, events, hub_store, workflow_schema

db.register_schema("""
CREATE TABLE IF NOT EXISTS market_packs (
  business_id TEXT PRIMARY KEY,
  intent_id TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  path TEXT,
  bytes INTEGER,
  sha256 TEXT,
  manifest TEXT,
  pack_id TEXT,
  received INTEGER NOT NULL DEFAULT 0,
  problems TEXT NOT NULL DEFAULT '[]',
  error TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  started_at REAL,
  updated_at REAL,
  finished_at REAL
);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("market_packs",) if t not in workflow_schema.BUSINESS_TABLES))

TABLES = ("menus", "sales", "catalog")
PACK_DIR = ("publish", "pack")
PACK_MAX_MB = 200
CHUNK_BYTES = 8 * 1024 * 1024
UPLOAD_TRIES = 5
UPLOAD_BACKOFF_S = (2, 5, 15, 30, 60)
BUILD_TIMEOUT_S = 3600
BUILD_WAIT_S = 1800
YIELD_TRIES = 3
STUCK_S = 3600
MIN_PER_BYTE = 3
MIN_NEED = 256 * 1024 * 1024
LIVE = ("queued", "building", "built", "uploading")

WORDS = {
    "estimate": "about {size} before what is removed",
    "estimate_none": "This business has no menus, sales or catalog table yet — there is nothing to pack.",
    "removed": "Removed from the pack: your own trades (rows labelled ours, your own sales), P34's past choices "
               "(historically_chosen), links (url, link and href columns, and any column holding web addresses), any "
               "column a secret scan flags, and rows a merged data pack brought.",
    "queued": "The data pack waits to be built.",
    "building": "Building the data pack…",
    "built": "The data pack is built ({size}) — uploading it to HyperC next.",
    "uploading": "Uploading the data pack to HyperC: {pct}% of {size}.",
    "ready": "The data pack is at HyperC ({size}, {rows} rows) — it goes with the submission.",
    "failed": "The data pack failed: {error}",
    "disk": "Building the data pack needs about {need} of disk and this machine has {free} free — too little would "
            "be left for the app. Free disk space, or publish without the data pack.",
    "disk_ws": ("Building the data pack needs about {need} and your workspace's storage has {free} — too little would "
                "be left for the app. Free space, or publish without the data pack."),
    "too_big": "The data pack is {size} — HyperC takes at most {max} MB. Publish without it, or trim the tables.",
    "hub_refused": "HyperC refused the data pack: {problems}",
    "hub_said": "HyperC's Market Store refused the data pack: {words}",
    "no_store": "HyperC's hub does not have the Market Store yet — publish without the data pack.",
    "stopped": "The data pack was not built: {why}",
    "yielded": "The shared host needed the memory it lent back while the data pack was built — it is built again in "
               "turn.",
    "child": "The data pack's build {why}",
    "gone": "The data pack's file is gone — publish again to build it anew.",
    "upload_down": "HyperC can't be reached to upload the data pack — it resumes on its own.",
    "sent": "The data pack went with submission {sid} ({size}, {rows} rows).",
}

_threads: dict[str, threading.Thread] = {}
_next: dict[str, dict | None] = {}
_cancel: set[str] = set()
_lock = threading.Lock()
_tl = threading.local()
_ANY = object()
_build_lock = threading.Lock()


def _fmt(n: Any) -> str:
    from . import resources
    return resources.fmt_bytes(n)



def _table_files(folder: str | pathlib.Path) -> dict[str, pathlib.Path]:
    from .pack_build_child import table_file
    out = {}
    for t in TABLES:
        p = table_file(pathlib.Path(folder), t)
        if p:
            out[t] = p
    return out


def estimate(b: dict) -> dict:
    """{bytes, tables, words, removed} — the tables' bytes on disk (no table is read)."""
    files = _table_files(b["folder"]) if b.get("folder") else {}
    size = sum(p.stat().st_size for p in files.values())
    return {"bytes": size, "tables": sorted(files), "removed": WORDS["removed"],
            "words": WORDS["estimate"].format(size=_fmt(size)) if files else WORDS["estimate_none"]}


def pack_dir(b: dict) -> pathlib.Path:
    return pathlib.Path(b["folder"]).joinpath(*PACK_DIR)


def _disk_refusal(b: dict) -> str | None:
    from . import data_quota, resources
    guard = resources.guard_on()
    if not guard and not data_quota.applies():
        return None
    need = 2 * estimate(b)["bytes"]
    if guard:
        from . import disk_space
        try:
            disk = disk_space.usage(b["folder"])
        except OSError:
            disk = None
        if disk is not None and not resources.leaves_room(disk.free - need, disk):
            if disk.source == disk_space.CONTAINER:
                return WORDS["disk_ws"].format(need=disk_space.fmt(need), free=disk_space.free_words(disk))
            return WORDS["disk"].format(need=_fmt(need), free=_fmt(disk.free))
    return data_quota.build_refusal(need)



def state(bid: str) -> dict | None:
    row = db.q1("SELECT * FROM market_packs WHERE business_id=?", (bid,))
    if row:
        row["manifest"] = db.jload(row["manifest"], None)
        row["problems"] = db.jload(row["problems"], []) or []
    return row


def _set(bid: str, **fields: Any) -> None:
    """Update the business's pack row — in a worker, only while the row is still its request's (a newer request reset it: the older worker's writes go nowhere)."""
    fields["updated_at"] = time.time()
    for k in ("manifest", "problems"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = db.jdump(fields[k])
    iid = getattr(_tl, "iid", _ANY)
    if iid is _ANY:
        db.update("market_packs", "business_id", bid, fields)
    else:
        db.x(f"UPDATE market_packs SET {', '.join(f'{k}=?' for k in fields)} WHERE business_id=? AND intent_id IS ?",
             [*fields.values(), bid, iid])
    events.state(bid, "publishing")


def _superseded(bid: str, s: dict | None) -> bool:
    """In a worker: the row is no longer its request's (or the request was cancelled)."""
    iid = getattr(_tl, "iid", _ANY)
    return bid in _cancel or (iid is not _ANY and (s or {}).get("intent_id") != iid)


def _fail(bid: str, error: str, problems: list[str] | None = None) -> dict:
    _set(bid, status="failed", error=error[:1000], problems=problems or [], finished_at=time.time())
    events.emit("error", f"data pack: {error[:300]}", business_id=bid)
    return state(bid) or {}


def reset(bid: str, intent_id: str | None) -> None:
    """A new pack for a new intent (the old zip is replaced when the build runs)."""
    now = time.time()
    with db._write_lock:
        db.x("DELETE FROM market_packs WHERE business_id=?", (bid,))
        db.insert("market_packs", {"business_id": bid, "intent_id": intent_id, "status": "queued", "received": 0,
                                   "problems": "[]", "attempts": 0, "started_at": now, "updated_at": now})


def alive(bid: str) -> bool:
    with _lock:
        t = _threads.get(bid)
        return bool(t and t.is_alive())


def view(bid: str) -> dict | None:
    """The publish card's pack line: {status, line, pct, problems} — None without a pack."""
    s = state(bid)
    if not s:
        return None
    size = _fmt(s["bytes"]) if s.get("bytes") else "—"
    st = s["status"]
    pct = int(100 * (s["received"] or 0) / s["bytes"]) if s.get("bytes") else 0
    rows = sum(int((e or {}).get("rows") or 0) for e in ((s.get("manifest") or {}).get("tables") or {}).values())
    line = {"queued": WORDS["queued"], "building": WORDS["building"],
            "built": WORDS["built"].format(size=size), "uploading": WORDS["uploading"].format(pct=pct, size=size),
            "ready": WORDS["ready"].format(size=size, rows=f"{rows:,}"),
            "failed": WORDS["failed"].format(error=s.get("error") or "")}.get(st, st)
    return {"status": st, "line": line, "pct": pct if st == "uploading" else None, "problems": s["problems"],
            "pack_id": s.get("pack_id") if st == "ready" else None, "bytes": s.get("bytes"),
            "intent_id": s.get("intent_id"), "rows": rows, "size": size}



def _docs(b: dict) -> tuple[dict[str, str], list[str]]:
    from . import secretscan
    folder = pathlib.Path(b["folder"])
    values = secretscan.own_values()
    out: dict[str, str] = {}
    removed: list[str] = []

    def read(p: pathlib.Path) -> str:
        try:
            return p.read_text(errors="replace")[:1_000_000] if p.is_file() else ""
        except OSError:
            return ""
    labels = read(folder / "research" / "LABELS.md")
    schema = read(folder / "publish" / "schema.md")
    if not schema.strip():
        try:
            from . import p34
            text = p34.accepted_description(b) or ""
        except Exception:
            text = ""
        i = text.find("## Data dictionary")
        if i >= 0:
            rest = text[i:]
            j = rest.find("\n## ", 3)
            schema = rest[:j] if j > 0 else rest
    for name, text in (("LABELS.md", labels), ("DATA_DICTIONARY.md", schema)):
        if text.strip() and secretscan.find(text, values=values):
            removed.append(f"{name} was left out: a secret scan flagged it")
            text = ""
        out[name] = text
    return out, removed


def _job(b: dict, manifest: dict) -> dict:
    from . import p34, secretscan
    docs, removed = _docs(b)
    return {"folder": str(b["folder"]), "out": str(pack_dir(b)), "values": secretscan.own_values(),
            "docs": docs, "removed": removed, "manifest": manifest, "max_bytes": PACK_MAX_MB * 1024 * 1024,
            "not_features": sorted(p34.NOT_FEATURES | set(p34.LABEL_COLS) | set(p34.SALE_COLS))}


def _base_manifest(b: dict, intent: dict | None) -> dict:
    from . import appstore, markets
    card = (intent or {}).get("card_id")
    version = None
    if card:
        m = markets.get(card)
        v = (m or {}).get("version")
        version = (int(v) if isinstance(v, int) and not isinstance(v, bool) else 1) + 1
    params = b.get("params") or {}
    return {"market_id": card, "version": version or (1 if not card else None),
            "source": f"HyperC Business Builder {config.VERSION}",
            "t": {"unit": " ".join(str(params.get("t_unit") or "").split())[:200] or None},
            "installed_from": (appstore.snapshot(b) or {}).get("market_id")}


def _run_child(b: dict, job: dict) -> dict:
    from . import ram
    bid = b["id"]
    size = estimate(b)["bytes"]
    kw = {}
    if ram.estimate(ram.op_key(bid, "pack", "data-pack"))["need"] is None:
        kw["min_need"] = max(MIN_NEED, MIN_PER_BYTE * min(size, 512 * 1024 * 1024))
    until = time.time() + BUILD_WAIT_S
    for attempt in range(1, YIELD_TRIES + 1):
        try:
            op = ram.wait_for(business_id=bid, kind="pack", name="data-pack", command="data pack build",
                              max_wait=max(0.0, until - time.time()) + 60, deadline=until, **kw)
        except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
            return {"ok": False, "error": WORDS["stopped"].format(why=e)}
        res: dict = {}
        try:
            res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.pack_build_child"],
                                  input_text=json.dumps(job), timeout=BUILD_TIMEOUT_S,
                                  cwd=str(pathlib.Path(__file__).resolve().parent.parent), stderr_apart=True,
                                  keep=None)
        finally:
            end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                             outcome="timeout" if res.get("timed_out") else None if res else "failed",
                             reason="" if res else "the data pack build could not start")
        if end.get("outcome") != "yielded" or attempt == YIELD_TRIES or time.time() >= until:
            break
        events.emit("supervisor", WORDS["yielded"], business_id=bid)
    if res.get("timed_out"):
        return {"ok": False, "error": WORDS["child"].format(why=f"took over {BUILD_TIMEOUT_S // 60} minutes")}
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        why = ("was stopped: " + str(end.get("reason") or "")) if end.get("outcome") in ram.STOPPED else \
            "ran out of memory (killed)" if res.get("code") in (-9, 137) else f"ended with exit {res.get('code')}"
        return {"ok": False, "error": WORDS["child"].format(why=why)}
    return out


def build(b: dict, intent: dict | None = None, *, child: bool = True) -> dict:
    """Build the business's pack now (in this thread): the market_packs row as it ends (built or failed)."""
    bid = b["id"]
    if not state(bid):
        reset(bid, (intent or {}).get("id"))
    why = _disk_refusal(b)
    if why:
        return _fail(bid, why)
    if not _table_files(b["folder"]):
        return _fail(bid, WORDS["estimate_none"])
    _set(bid, status="building", error=None, problems=[], pack_id=None, received=0)
    job = _job(b, _base_manifest(b, intent))
    with _build_lock:
        if child:
            out = _run_child(b, job)
        else:
            from . import pack_build_child
            out = pack_build_child.main(job)
    if not out.get("ok"):
        return _fail(bid, str(out.get("error") or "unknown")[:1000])
    if int(out["bytes"]) > PACK_MAX_MB * 1024 * 1024:
        pathlib.Path(out["path"]).unlink(missing_ok=True)
        return _fail(bid, WORDS["too_big"].format(size=_fmt(out["bytes"]), max=PACK_MAX_MB))
    _set(bid, status="built", path=out["path"], bytes=int(out["bytes"]), sha256=out["sha256"],
         manifest=out["manifest"], error=None)
    return state(bid) or {}



def _problems(e: hub_store.HubError) -> list[str]:
    d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
    errs = d.get("errors") if isinstance(d, dict) else None
    return [str(x)[:500] for x in errs][:50] if isinstance(errs, list) else []


def _received(e: hub_store.HubError) -> int | None:
    d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
    r = d.get("received") if isinstance(d, dict) else None
    return r if isinstance(r, int) and not isinstance(r, bool) and r >= 0 else None


def upload(bid: str, *, sleep=time.sleep) -> dict:
    """Upload the business's built pack (resuming an upload the hub has part of); the row as it ends: ready, failed, or still uploading (the hub unreachable — the publishing pass resumes it)."""
    from . import appstore
    s = state(bid)
    if not s or s["status"] not in ("built", "uploading"):
        return s or {}
    path = pathlib.Path(s["path"] or "")
    if not path.is_file() or path.stat().st_size != s["bytes"]:
        return _fail(bid, WORDS["gone"])
    if not hub_store.store_available():
        return _fail(bid, WORDS["no_store"])
    tries = 0
    while True:
        try:
            s = state(bid) or s
            if _superseded(bid, s):
                return s
            pid, offset = s.get("pack_id"), int(s.get("received") or 0)
            chunk = CHUNK_BYTES
            if pid:
                st = hub_store.json_of(hub_store.call("GET", f"/v1/packs/{pid}", timeout=20))
                if st.get("status") == "ready":
                    _set(bid, status="ready", manifest=st.get("manifest") or s.get("manifest"),
                         received=s["bytes"], finished_at=time.time())
                    return state(bid) or {}
                if st.get("status") != "uploading":
                    pid, offset = None, 0
                else:
                    offset = int(st.get("received") or 0)
            if not pid:
                got = hub_store.json_of(hub_store.call("POST", "/v1/packs", json={"bytes": s["bytes"],
                                                                                  "sha256": s["sha256"]}, timeout=30))
                pid, offset = str(got["id"]), int(got.get("received") or 0)
                chunk = int(got.get("chunk_bytes") or CHUNK_BYTES)
            _set(bid, status="uploading", pack_id=pid, received=offset, attempts=int(s.get("attempts") or 0) + 1)
            chunk = max(1024 * 1024, min(chunk, CHUNK_BYTES))
            with open(path, "rb") as fh:
                while offset < s["bytes"]:
                    if bid in _cancel:
                        return state(bid) or {}
                    fh.seek(offset)
                    data = fh.read(chunk)
                    try:
                        r = hub_store.json_of(hub_store.call("PUT", f"/v1/packs/{pid}", params={"offset": offset},
                                                             content=data, timeout=120,
                                                             headers={"Content-Type": "application/octet-stream"}))
                        offset = int(r.get("received") or offset + len(data))
                    except hub_store.HubError as e:
                        if e.code == "bad_offset" and _received(e) is not None:
                            offset = _received(e)
                        else:
                            raise
                    _set(bid, received=offset)
            done = hub_store.json_of(hub_store.call("POST", f"/v1/packs/{pid}/finish", timeout=300))
            _set(bid, status="ready", received=s["bytes"], manifest=done.get("manifest") or s.get("manifest"),
                 finished_at=time.time())
            return state(bid) or {}
        except hub_store.HubError as e:
            if e.status == 422:
                probs = _problems(e) or [e.message or e.code]
                return _fail(bid, WORDS["hub_refused"].format(problems="; ".join(probs))[:1000], probs)
            if (e.code == "busy" or e.status == 429) and tries < UPLOAD_TRIES:
                tries += 1
                sleep(UPLOAD_BACKOFF_S[min(tries, len(UPLOAD_BACKOFF_S)) - 1])
                continue
            return _fail(bid, WORDS["hub_said"].format(words=appstore.hub_words(e)), _problems(e))
        except hub_store.HubDown:
            tries += 1
            if tries >= UPLOAD_TRIES:
                _set(bid, error=WORDS["upload_down"])
                return state(bid) or {}
            sleep(UPLOAD_BACKOFF_S[min(tries, len(UPLOAD_BACKOFF_S)) - 1])



def _work(bid: str, intent: dict | None, iid: str | None) -> None:
    _tl.iid = iid
    try:
        b = db.business(bid)
        s = state(bid)
        if not b or not s or _superseded(bid, s):
            return
        if s["status"] in ("queued", "building"):
            s = build(b, intent)
        if s.get("status") in ("built", "uploading") and not _superseded(bid, s):
            upload(bid)
    except Exception as e:
        if not _superseded(bid, state(bid)):
            _fail(bid, f"the data pack stopped ({type(e).__name__})")
    finally:
        _tl.iid = _ANY
        with _lock:
            if _threads.get(bid) is threading.current_thread():
                _threads.pop(bid, None)
            _cancel.discard(bid)
            nxt = _next.get(bid)
        if nxt is not None:
            b2 = db.business(bid)
            if b2:
                start(b2, nxt)
            else:
                with _lock:
                    _next.pop(bid, None)


def start(b: dict, intent: dict | None, *, fresh: bool = True) -> bool:
    """Build and upload the business's pack in a worker thread (one per business)."""
    bid = b["id"]
    iid = (intent or {}).get("id")
    with _lock:
        t = _threads.get(bid)
        if t and t.is_alive():
            row = state(bid)
            if fresh and iid and (row or {}).get("intent_id") != iid:
                _cancel.add(bid)
                _next[bid] = intent
                reset(bid, iid)
            return False
        _next.pop(bid, None)
        _cancel.discard(bid)
        if fresh:
            reset(bid, iid)
        row_iid = (state(bid) or {}).get("intent_id")
        t = threading.Thread(target=_work, args=(bid, intent, row_iid), daemon=True, name=f"pack-{bid}")
        _threads[bid] = t
    t.start()
    return True


def cancel(bid: str) -> None:
    """The running worker's pack is not wanted any more (the member published again without a data pack)."""
    with _lock:
        t = _threads.get(bid)
        if t and t.is_alive():
            _cancel.add(bid)
        _next.pop(bid, None)


def pending_next(bid: str) -> bool:
    with _lock:
        return bid in _next


def wait_ready(bid: str, timeout: float, *, poll: float = 2.0, intent_id: str | None = None) -> dict | None:
    """The pack's row once it is ready or failed, or as it stands after `timeout` s."""
    t0 = time.time()
    while True:
        s = state(bid)
        mine = s is not None and (intent_id is None or s.get("intent_id") == intent_id)
        if not s or (mine and s["status"] in ("ready", "failed")) or time.time() - t0 >= timeout:
            return s
        if not alive(bid) and not pending_next(bid) and (s["status"] in LIVE or not mine):
            return s
        time.sleep(poll)


def resume_stuck(now: float | None = None, apply: bool = True) -> list[str]:
    from . import publishing
    now = now or time.time()
    out = []
    for r in db.q("SELECT business_id, status, updated_at, intent_id FROM market_packs WHERE status IN "
                  "('queued','building','built','uploading')"):
        if alive(r["business_id"]):
            continue
        b = db.business(r["business_id"])
        intent = publishing.fresh_intent(b, now) if b and b["status"] != "archived" else None
        if not intent or not intent.get("pack") or intent.get("id") != r["intent_id"]:
            continue
        out.append(r["business_id"])
        if apply:
            if r["status"] == "building":
                db.x("UPDATE market_packs SET status='queued' WHERE business_id=?", (r["business_id"],))
            start(b, intent, fresh=False)
    return out


def sha256_of(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()
