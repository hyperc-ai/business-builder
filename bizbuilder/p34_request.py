from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import threading
import time
import uuid
from typing import Any

from . import config, db
from . import p34_upload as _upload

ROOT_NAME = "p34-requests"
BUILD_VERSION = 2
REQUIRED = ("manifest.json", "summary.json", "menus.parquet", "sales.parquet")
BUILD_TIMEOUT = 900
STALE_S = 3600

_locks: dict[str, list] = {}
_locks_guard = threading.Lock()


@contextlib.contextmanager
def _building(bid: str, rid: str, send_by: float | None):
    from . import p34, ram
    key = f"{bid}/{rid}"
    with _locks_guard:
        entry = _locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        wait = 0.0 if threading.current_thread().name == ram.SUPERVISOR_THREAD else ram.P34_MAX_WAIT + BUILD_TIMEOUT
        if send_by:
            wait = min(wait, max(0.0, send_by - time.time()))
        if not entry[0].acquire(timeout=wait):
            if send_by and time.time() >= send_by:
                raise p34.TooLate("its menu expired while the same request was built for another caller")
            raise p34.BuildDeferred("the same request is being built for another caller — it is reused once built",
                                    cause="same_request")
        try:
            yield
        finally:
            entry[0].release()
    finally:
        with _locks_guard:
            entry[1] -= 1
            if entry[1] <= 0 and _locks.get(key) is entry:
                del _locks[key]


def _try_take(bid: str, rid: str) -> tuple[str, list] | None:
    """The lock of request `rid` (_building's), taken without waiting — (its key, its entry) to give back with _give_back, or None when another caller holds it (it is building that request)."""
    key = f"{bid}/{rid}"
    with _locks_guard:
        entry = _locks.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    if entry[0].acquire(blocking=False):
        return key, entry
    _give_back((key, entry), held=False)
    return None


def _give_back(taken: tuple[str, list], held: bool = True) -> None:
    key, entry = taken
    if held:
        entry[0].release()
    with _locks_guard:
        entry[1] -= 1
        if entry[1] <= 0 and _locks.get(key) is entry:
            del _locks[key]


def _safe(part: Any) -> str | None:
    s = str(part or "")
    return s if s and s[0] != "." and all(c.isalnum() or c in "_-." for c in s) else None


def root() -> pathlib.Path:
    return pathlib.Path(config.HOME) / ROOT_NAME


def folder(bid: str, rid: str) -> pathlib.Path:
    """Where a request is kept (no existence check)."""
    b, r = _safe(bid), _safe(rid)
    if not b or not r:
        raise ValueError("not a business or request id")
    return root() / b / r


def request_id(sig: dict, learned: bool = False) -> str:
    from .label_balance import VERSION, enabled
    from .p34_build import KEPT_VERSION
    on = enabled()
    doc = {"v": BUILD_VERSION, "kept": KEPT_VERSION, "sig": sig, **({"balance": VERSION} if on else {}),
           **({"balance_learned": 1} if on and learned else {})}
    text = json.dumps(doc, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def kept(bid: str | None, rid: str | None) -> pathlib.Path | None:
    """The folder of a request when it is kept and complete — None otherwise (never kept, pruned, or half built)."""
    try:
        f = folder(bid, rid)
    except ValueError:
        return None
    try:
        return f if all((f / name).is_file() for name in REQUIRED) else None
    except OSError:
        return None


def _json(path: pathlib.Path) -> dict | None:
    try:
        v = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def manifest(bid: str | None, rid: str | None) -> dict | None:
    f = kept(bid, rid)
    return _json(f / "manifest.json") if f else None


def summary(bid: str | None, rid: str | None) -> dict | None:
    f = kept(bid, rid)
    return _json(f / "summary.json") if f else None


SUMMARY_BODY = ("menus", "by_T")


def summary_head(bid: str | None, rid: str | None) -> dict | None:
    f = kept(bid, rid)
    head = (_json(f / "summary_head.json") or _json(f / "summary.json")) if f else None
    return {k: v for k, v in head.items() if k not in SUMMARY_BODY} if head is not None else None


def _rid_of(v: Any) -> str | None:
    if isinstance(v, dict):
        v = v.get("id")
    return _safe(v) if isinstance(v, str) else None


RUNNING = ("grounding", "queued", "processing")


def _fit_requests(where: str, args: tuple, limit: int | None = None) -> list[dict]:
    from . import p34_context
    rows = db.q("SELECT * FROM (SELECT f.id, f.business_id, f.status, f.submitted_at, "
                "CASE WHEN json_valid(f.request) THEN json_extract(f.request, '$.sent.request.id') END rid, "
                "CASE WHEN json_valid(c.meta) THEN json_extract(c.meta, '$.request.id') END crid FROM fits f "
                "LEFT JOIN p34_contexts c ON c.business_id=f.business_id AND c.id=COALESCE(f.context_id, CASE WHEN "
                f"json_valid(f.request) THEN json_extract(f.request, '$.context.id') END) WHERE {where}) "
                "WHERE rid IS NOT NULL OR crid IS NOT NULL ORDER BY submitted_at DESC" + (" LIMIT ?" if limit else ""),
                (*args, *((limit,) if limit else ())))
    out = []
    for r in rows:
        own, ctx = _rid_of(r.get("rid")), _rid_of(r.get("crid"))
        if own or ctx:
            out.append({**r, "rid": own or ctx, "crid": ctx, "via": "fit" if own else "context"})
    return out


def for_fit(bid: str, fid: str) -> dict | None:
    for r in _fit_requests("f.id=? AND f.business_id=?", (fid, bid), 1):
        return {"rid": r["rid"], "kept": kept(bid, r["rid"]) is not None, "at": r["submitted_at"], "via": r["via"]}
    return None


def fits_with_requests(bid: str, limit: int = 20) -> list[dict]:
    return [{"id": r["id"], "rid": r["rid"], "kept": kept(bid, r["rid"]) is not None, "at": r["submitted_at"],
             "via": r["via"], "status": r["status"]}
            for r in _fit_requests("f.business_id=? AND f.engine='p34'", (bid,), limit)]


def in_use(b: dict) -> dict | None:
    bid = b.get("id")
    if not bid:
        return None
    try:
        from . import p34_context
        ctx = p34_context.ready(bid)
    except Exception:
        ctx = None
    if ctx:
        rid = _rid_of((ctx.get("meta") or {}).get("request"))
        if rid:
            return {"rid": rid, "source": "context", "id": ctx["id"], "at": ctx.get("created_at"),
                    "kept": kept(bid, rid) is not None}
        return {"rid": None, "source": "context", "id": ctx["id"], "at": ctx.get("created_at"), "kept": False}
    for r in _fit_requests("f.business_id=? AND f.engine='p34' AND f.status='done'", (bid,), 1):
        return {"rid": r["rid"], "source": "fit", "id": r["id"], "at": r["submitted_at"],
                "kept": kept(bid, r["rid"]) is not None}
    return None


def sig_of(b: dict, *, window: Any, policy: Any, blank: Any, risk: Any, base: str | None) -> dict:
    from . import outcome_bounds, p34
    gfp = p34._grouping_fp(b)
    h = p34.horizon_of(b)
    bounds = outcome_bounds.parameters(b)
    return p34.request_sig(b["folder"], window, policy, base, blank, risk, **({"grouping": gfp} if gfp else {}),
                           **({"horizon": h} if h else {}), **({"bounds": bounds} if bounds else {}))


def current_sig(b: dict, window: Any = None, policy: Any = None, blank: Any = None, risk: Any = None,
                base: str | None = None) -> dict | None:
    from . import p34
    try:
        win = p34.resolve_window(b["folder"], p34.window_of(b) if window is None else p34.norm_window(window),
                                 p34.horizon_of(b))
        win = p34.capped(b["folder"], win, p34.horizon_of(b))
        return sig_of(b, window=win, policy=p34.policy_of(b) if policy is None else p34.norm_policy(policy),
                      blank=p34.blank_of(b) if blank is None else p34.norm_blank(blank),
                      risk=p34.risk_of(b) if risk is None else risk, base=p34._base(b)[0] if base is None else base)
    except Exception:
        return None


def next_(b: dict) -> dict | None:
    sig = current_sig(b)
    if not sig:
        return None
    rid = request_id(sig, balance_learned(b))
    return {"rid": rid, "kept": kept(b.get("id"), rid) is not None}


def balance_learned(b: dict) -> bool:
    try:
        from . import label_balance, unsettled
        return bool(label_balance.enabled() and unsettled.learned(b))
    except Exception:
        return False


SNAPSHOT_TRIES = 3
PER_CALL = _upload.PER_CALL


def _bid(b: dict) -> str:
    """The business's id as the name of its folder of requests — a business dict without one (a folder the tests build a request of) by a hash of its folder's path."""
    bid = _safe(b.get("id"))
    if bid:
        return bid
    return "folder-" + hashlib.sha256(str(pathlib.Path(b["folder"]).resolve()).encode()).hexdigest()[:16]


def _drop(path: pathlib.Path) -> None:
    import shutil
    shutil.rmtree(path, ignore_errors=True)


def _reused(path: pathlib.Path) -> pathlib.Path:
    try:
        os.utime(path)
    except OSError:
        pass
    return path


def _fsync_dir(path: pathlib.Path) -> None:
    """The rename of a built folder made durable (a lost rename only costs a rebuild: best effort)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def memory_fs(path: Any) -> str | None:
    p = str(pathlib.Path(path).resolve())
    try:
        lines = pathlib.Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return None
    best, kind = -1, None
    for line in lines:
        try:
            left, right = line.split(" - ", 1)
            mount, fs = left.split()[4].replace("\\040", " ").replace("\\134", "\\"), right.split()[0]
        except (ValueError, IndexError):
            continue
        if (p == mount or p.startswith(mount.rstrip("/") + "/")) and len(mount) >= best:
            best, kind = len(mount), fs
    return kind if kind in ("tmpfs", "ramfs") else None


def _on_disk() -> None:
    """Refuses to build a request where the kept folders would be memory (root() on tmpfs or ramfs — memory_fs): a full request, its snapshot copies and sidecars, held in RAM until pruned."""
    fs = memory_fs(root())
    if fs:
        raise ValueError(f"P34 request folder ({root().resolve()}) is on {fs}; configure HCB_HOME on disk before "
                         "building a fit")


def _sweep(parent: pathlib.Path) -> None:
    try:
        now = time.time()
        for p in parent.iterdir():
            if p.name.startswith((".building-", ".broken-")) and now - p.stat().st_mtime > STALE_S:
                _drop(p)
    except OSError:
        pass


def _built(out: dict) -> None:
    """The build child's answer as the exception _post_tables raised for it before the requests were kept (its words kept); returns for an answer that built the folder."""
    from . import p34
    if out.get("ok"):
        return
    kind = out.get("error")
    if kind == "deferred":
        raise p34.BuildDeferred(out.get("message") or "the request build must be retried", cause="tables_changed")
    if kind == "value":
        raise ValueError(out.get("message") or "the tables cannot make a request")
    if kind == "late":
        late = p34.TooLate(out.get("message") or "its menu expired before the request was sent")
        late.sent = out.get("sent") if isinstance(out.get("sent"), dict) else None
        raise late
    raise p34.BuildFailed(f"{out.get('kind') or 'error'} while building the request: {out.get('message')}")


def _build(b: dict, job: dict, named=None) -> dict:
    from . import p34, p34_build
    if p34.child_mode():
        return p34._request_stage(b, job, build=True, timeout=BUILD_TIMEOUT, on_lease=named)
    if named is not None:
        job = named(job)
        if job is None:
            return {"ok": True, "reused": True}
    try:
        return p34_build.build(job)
    except p34_build.SnapshotChanged as e:
        return {"error": "deferred", "kind": "SnapshotChanged", "message": str(e)[:500]}
    except Exception as e:
        if p34_build._table_type_error(e):
            raise ValueError(f"the tables cannot make a request ({type(e).__name__}): {e}"[:500]) from e
        raise


def _inside_root(bid: str, rid: str) -> None:
    """Raises BuildFailed for a request folder linked out of root(): the uploader would refuse it on every call, and discard never deletes outside the root."""
    from . import p34
    if root().resolve() not in folder(bid, rid).resolve().parents:
        raise p34.BuildFailed(f"the request folder {folder(bid, rid)} is a link out of {root()} — nothing can be sent "
                              "until the link is removed")


def prepare(b: dict, *, window: Any, policy: Any, blank: Any, risk: Any, base: str | None,
            send_by: float | None = None, path: str | None = None) -> pathlib.Path:
    from . import p34
    bid = _bid(b)
    window = p34.norm_window(window)
    job = {"folder": str(b["folder"]), "path": path or "/prepare", "window": window, "label_policy": policy,
           "description": base, "send_by": send_by, "keep": True}
    if blank:
        job["label_blank"] = blank
    if risk:
        job["label_risk"] = risk
    mt = p34.request_market_type(b)
    if mt:
        job["market_type"] = mt
    from .label_balance import enabled
    learned = balance_learned(b)
    if enabled():
        job["label_balance"] = {"learned": True} if learned else True
    out: dict = {}
    busy = None
    for _ in range(SNAPSHOT_TRIES):
        busy = None
        sig = json.loads(json.dumps(sig_of(b, window=window, policy=policy, blank=blank, risk=risk, base=base),
                                    default=str))
        rid = request_id(sig, learned)
        _inside_root(bid, rid)
        done = kept(bid, rid)
        if done:
            return _reused(done)
        with _building(bid, rid, send_by):
            done = kept(bid, rid)
            if done:
                return _reused(done)
            now = json.loads(json.dumps(sig_of(b, window=window, policy=policy, blank=blank, risk=risk, base=base),
                                        default=str))
            if now != sig:
                done = kept(bid, request_id(now, learned))
                if done:
                    return _reused(done)
            if p34.child_mode():
                _on_disk()
            final = folder(bid, rid)
            final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _sweep(final.parent)
            tmp = final.parent / f".building-{uuid.uuid4().hex}"
            tmp.mkdir(mode=0o700)
            renamed: dict = {}
            taken: list = []

            def named(j: dict) -> dict | None:
                now = json.loads(json.dumps(sig_of(b, window=window, policy=policy, blank=blank, risk=risk,
                                                   base=base), default=str))
                same = now == j["sig"]
                rid_now = j["request_id"] if same else request_id(now, learned)
                if not same:
                    _inside_root(bid, rid_now)
                    renamed.update(rid=rid_now, sig=now)
                if kept(bid, rid_now):
                    return None
                if same:
                    return j
                t = _try_take(bid, rid_now)
                if t is None:
                    renamed["busy"] = True
                    return None
                taken.append(t)
                return {**j, "request_id": rid_now, "sig": now, "expect_tables": now.get("tables") or {},
                        "built_at": round(time.time(), 3)}
            try:
                out = _build(b, {**job, "scratch": str(tmp), "request_id": rid, "sig": sig,
                                 "expect_tables": sig.get("tables") or {}, "built_at": round(time.time(), 3)},
                             named)
                if renamed:
                    rid, sig, final = renamed["rid"], renamed["sig"], folder(bid, renamed["rid"])
                if out.get("reused"):
                    done = kept(bid, rid)
                    if done:
                        return _reused(done)
                    busy = rid if renamed.get("busy") else None
                    continue
                if out.get("error") == "deferred" and out.get("kind") == "SnapshotChanged":
                    continue
                _built(out)
                if not all((tmp / name).is_file() for name in REQUIRED):
                    raise p34.BuildFailed("the request build ended without a complete folder")
                if kept(bid, rid) is None:
                    if final.exists():
                        _drop(final)
                    try:
                        os.rename(tmp, final)
                    except OSError:
                        if kept(bid, rid) is None:
                            raise
                        return _reused(final)
                    _fsync_dir(final.parent)
                    _supersede(bid, final, sig)
                return final
            finally:
                _drop(tmp)
                for t in taken:
                    _give_back(t)
    if busy:
        with _building(bid, busy, send_by):
            done = kept(bid, busy)
            if done:
                return _reused(done)
    _built(out)
    raise p34.BuildDeferred("the request's tables kept changing while it was built", cause="tables_changed")


def call_doc(path: pathlib.Path | str, *, model: str | None = None, mock: bool = False, drop_model: bool = False,
             confidence_correction: float | None = None, max_updates: int | None = None,
             context: Any = None, notes: dict | None = None) -> dict:
    from .p34_upload import CHANGED, body_size
    path = pathlib.Path(path)
    man = _json(path / "manifest.json")
    if not man or not isinstance(man.get("files"), dict):
        raise ValueError(CHANGED)
    shared = {k: v for k, v in (man.get("rest") or {}).items() if k not in PER_CALL}
    rest = {k: shared.pop(k) for k in ("business_description", "grounding_mode") if k in shared}
    if model and not drop_model:
        rest["model"] = model
    if mock:
        rest["mock"] = True
    if confidence_correction is not None:
        rest["confidence_correction"] = float(confidence_correction)
    if max_updates:
        rest["max_updates"] = int(max_updates)
    if context is not None:
        rest["context"] = context
    if notes:
        rest["column_notes"] = notes
    rest.update(shared)
    files = {name: str(rel if pathlib.Path(rel).is_absolute() else path / rel) for name, rel in man["files"].items()}
    out = {"version": man.get("version"), "request_id": man.get("request_id"), "folder": str(path), "files": files,
           "sha256": man["sha256"] if isinstance(man.get("sha256"), dict) else {}, "rest": rest,
           "stats": dict(man.get("stats") or {}), "columns": man.get("columns")}
    try:
        out["stats"]["bytes"] = body_size(out)
    except OSError:
        raise ValueError(CHANGED) from None
    return out


def call_manifest(path: pathlib.Path | str, *, model: str | None = None, mock: bool = False, drop_model: bool = False,
                  confidence_correction: float | None = None, max_updates: int | None = None, context: Any = None,
                  notes: dict | None = None, out_dir: pathlib.Path | str) -> pathlib.Path:
    doc = call_doc(path, model=model, mock=mock, drop_model=drop_model, confidence_correction=confidence_correction,
                   max_updates=max_updates, context=context, notes=notes)
    target = pathlib.Path(out_dir) / "manifest.json"
    target.write_text(json.dumps(doc, default=str))
    return target


CALLS = ".calls"


def calls_dir(bid: str) -> pathlib.Path:
    b = _safe(bid)
    if not b:
        raise ValueError("not a business id")
    (root() / b).mkdir(parents=True, exist_ok=True, mode=0o700)
    calls = root() / b / CALLS
    calls.mkdir(exist_ok=True, mode=0o700)
    out = calls / uuid.uuid4().hex
    out.mkdir(mode=0o700)
    return out


def discard(path: pathlib.Path | str) -> bool:
    try:
        path = pathlib.Path(path)
        if not (path / "manifest.json").is_file():
            return False
        try:
            man = _upload.load(path / "manifest.json")
            same = isinstance(man.get("files"), dict) and _upload.refusal(man, path) is None
        except Exception:
            same = False
        if same:
            return False
        aside = path.parent / f".broken-{uuid.uuid4().hex}"
        os.rename(path, aside)
        _drop(aside)
        return True
    except Exception:
        return False



KEEP_RECENT_S = 4 * 3600
LOW_DISK_FREE = 10 * 10 ** 9
LOW_DISK_SHARE = 0.25
LOW_DISK_RECENT_S = 3600
KIND = "p34_requests"


def in_use_ids(bid: str | None = None) -> dict[str, set[str]]:
    from . import p34_context, portfolio
    out: dict[str, set[str]] = {}

    def add(b: Any, rid: Any) -> None:
        rid = _rid_of(rid)
        if b and rid:
            out.setdefault(str(b), set()).add(rid)

    one, arg = (" AND {}=?", (bid,)) if bid else ("", ())
    live = tuple(p34_context.LIVE)
    for r in db.q("SELECT business_id, CASE WHEN json_valid(meta) THEN json_extract(meta, '$.request.id') END rid "
                  f"FROM p34_contexts WHERE status IN ({','.join('?' * len(live))}){one.format('business_id')}",
                  (*live, *arg)):
        add(r["business_id"], r["rid"])
    ended = (*portfolio.DONE, "expired")
    for r in db.q("SELECT f.business_id fb, CASE WHEN json_valid(f.request) THEN json_extract(f.request, "
                  "'$.sent.request.id') END rid, c.business_id cb, CASE WHEN json_valid(c.meta) THEN "
                  "json_extract(c.meta, '$.request.id') END crid FROM trades t LEFT JOIN menus m ON m.id=t.menu_id "
                  "JOIN fits f ON f.id=COALESCE(t.fit_id, m.fit_id) "
                  "LEFT JOIN p34_contexts c ON json_valid(f.request) AND c.id=json_extract(f.request, '$.context.id') "
                  f"WHERE t.status NOT IN ({','.join('?' * len(ended))}){one.format('f.business_id')}", (*ended, *arg)):
        add(r["fb"], r["rid"])
        add(r["cb"], r["crid"])
    for r in _fit_requests(f"f.status IN ({','.join('?' * len(RUNNING))}){one.format('f.business_id')}",
                           (*RUNNING, *arg)):
        add(r["business_id"], r["rid"])
        add(r["business_id"], r["crid"])
    for r in db.q("SELECT id FROM businesses" + (" WHERE id=?" if bid else ""), arg):
        use = in_use({"id": r["id"]})
        if use:
            add(r["id"], use.get("rid"))
    return out


def _changed_at(p: pathlib.Path) -> float:
    """When a folder last changed: its own mtime (a file created, replaced or renamed in it) or one of its files' (a build still writing one)."""
    t = p.lstat().st_mtime
    with os.scandir(p) as it:
        for e in it:
            try:
                t = max(t, e.stat(follow_symlinks=False).st_mtime)
            except OSError:
                pass
    return t


def _size(p: pathlib.Path) -> int:
    """The bytes a folder holds on disk — allocated blocks, as housekeeping counts the scratch files; never through a link."""
    total = 0
    for here, dirs, files in os.walk(p, followlinks=False):
        for name in files + dirs:
            try:
                st = os.lstat(os.path.join(here, name))
            except OSError:
                continue
            total += getattr(st, "st_blocks", 0) * 512 or st.st_size
    return total


def _disk(path: pathlib.Path) -> tuple[int, int] | None:
    try:
        from . import disk_space
        u = disk_space.usage(path)
        return int(u.free), int(u.total)
    except Exception:
        return None


def _floor(total: int) -> int:
    return int(min(LOW_DISK_FREE, LOW_DISK_SHARE * total)) if total > 0 else LOW_DISK_FREE


def _sending(bid: str) -> set[str]:
    out: set[str] = set()
    try:
        from . import ram
        stale = time.time() - STALE_S
        for m in [*(root() / bid / CALLS).glob("*/manifest.json"),
                  *(pathlib.Path(ram.scratch_root()) / bid).glob("p34-request-*/manifest.json")]:
            try:
                if m.stat().st_mtime < stale:
                    continue
            except OSError:
                continue
            f = (_json(m) or {}).get("folder")
            if isinstance(f, str) and pathlib.PurePath(f).parent.name == bid:
                out.add(pathlib.PurePath(f).name)
    except Exception:
        pass
    return out


def _take(p: pathlib.Path, bid: str, recent: float) -> bool | None:
    try:
        if _changed_at(p) >= recent or p.name in _sending(bid):
            return False
        aside = p.parent / f".broken-{uuid.uuid4().hex}"
        os.rename(p, aside)
    except OSError:
        return None
    _drop(aside)
    return True


def _supersede(bid: str, new: pathlib.Path, sig: dict) -> None:
    try:
        same = {k: v for k, v in sig.items() if k != "tables"}
        old = []
        for p in new.parent.iterdir():
            if p != new and _safe(p.name) and not p.is_symlink() and p.is_dir():
                s = (_json(p / "manifest.json") or {}).get("sig")
                if isinstance(s, dict) and {k: v for k, v in s.items() if k != "tables"} == same:
                    old.append(p)
        if old:
            keep = in_use_ids(bid).get(bid, set())
            for p in old:
                if p.name not in keep:
                    _take(p, bid, time.time() - LOW_DISK_RECENT_S)
    except Exception:
        pass


def _built_at(p: pathlib.Path, fallback: float) -> float:
    v = (_json(p / "manifest.json") or {}).get("built_at")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else fallback


def _leftovers(d: pathlib.Path) -> list[tuple[pathlib.Path, float]]:
    """What builds and calls left in a business's folder of requests, each with when it last changed: `.building-` / `.broken-` folders and each call's folder in `.calls`."""
    out = []
    calls = d / CALLS
    for p in [*d.iterdir(), *(calls.iterdir() if calls.is_dir() and not calls.is_symlink() else ())]:
        if p.parent.name == CALLS or p.name.startswith((".building-", ".broken-")):
            try:
                if not p.is_symlink() and p.is_dir():
                    out.append((p, _changed_at(p)))
            except OSError:
                pass
    return out


def prune(now: float | None = None, dry: bool = False, gone=None) -> dict:
    now = time.time() if now is None else now
    out: dict = {"deleted": 0, "bytes": 0, "kept": 0, "low_disk": False, "free": None, "floor": LOW_DISK_FREE,
                 "gone": []}
    top = root()
    if not top.is_dir():
        return out
    known = {r["id"] for r in db.q("SELECT id FROM businesses")}
    used = in_use_ids()
    disk = _disk(top)
    free, floor = (disk[0], _floor(disk[1])) if disk else (None, LOW_DISK_FREE)
    low = free is not None and free < floor
    out.update(free=free, floor=floor, low_disk=low)
    recent = now - (LOW_DISK_RECENT_S if low else KEEP_RECENT_S)

    def drop(p: pathlib.Path, bid: str, aside: bool) -> None:
        n, name = _size(p), p.name
        if not dry and aside:
            took = _take(p, bid, recent)
            if not took:
                out["kept"] += took is False
                return
        elif not dry:
            _drop(p)
        out["deleted"] += 1
        out["bytes"] += n
        out["gone"].append({"business": bid, "request": name, "bytes": n})
        if gone:
            gone(KIND, n)

    for d in sorted(top.iterdir()):
        try:
            if d.is_symlink() or not d.is_dir():
                continue
            entries = sorted(d.iterdir())
            rest = _leftovers(d)
        except OSError:
            continue
        bid = d.name
        orphan = bid not in known
        mine = set() if orphan else used.get(bid, set())
        reqs: dict[pathlib.Path, float] = {}
        for p in entries:
            try:
                if _safe(p.name) and not p.is_symlink() and p.is_dir():
                    reqs[p] = _changed_at(p)
            except OSError:
                continue
        newest = None
        if not orphan and not low:
            done = [(_built_at(p, at), p.name) for p, at in reqs.items() if kept(bid, p.name)]
            newest = max(done)[1] if done else None
        sending = _sending(bid) if reqs else set()
        for p, at in reqs.items():
            if p.name in mine or p.name == newest or at >= recent or p.name in sending:
                out["kept"] += 1
            else:
                drop(p, bid, True)
        for p, at in rest:
            if at < recent:
                drop(p, bid, False)
        if orphan and not dry:
            for empty in (d / CALLS, d):
                try:
                    empty.rmdir()
                except OSError:
                    pass
    return out


PRUNE_SOON_EVERY_S = 900
_soon = {"at": 0.0}
_soon_guard = threading.Lock()


def prune_soon(now: float | None = None) -> bool:
    from . import maintenance
    if not maintenance.enabled():
        return False
    now = time.time() if now is None else now
    with _soon_guard:
        if now - _soon["at"] < PRUNE_SOON_EVERY_S:
            return False
        _soon["at"] = now

    def run() -> None:
        from . import events, orchestrator
        if not orchestrator._housekeep_lock.acquire(blocking=False):
            return
        try:
            prune()
        except Exception as e:
            events.emit("error", f"could not prune the kept P34 requests: {type(e).__name__}: {e}")
        finally:
            orchestrator._housekeep_lock.release()
    try:
        threading.Thread(target=run, daemon=True, name="p34-requests-prune").start()
    except RuntimeError:
        return False
    return True
