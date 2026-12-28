from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import threading
import time
import zipfile
from typing import Any
from urllib.parse import quote

from . import db, events, hub_store, workflow_schema

PACKS_DIR = "data/packs"
CURRENT = "current.json"
INFO = ".pack.json"
CHUNK = 1024 * 1024
DOWNLOAD_MAX = 1024 ** 3
UNZIPPED_MAX = 4 * 1024 ** 3
DOC_MAX = 2 * 1024 * 1024
DISK_MARGIN = 256 * 1024 * 1024
RETRY_S = (600, 1800, 3600, 3 * 3600, 6 * 3600)
BAD_CODES = ("sha", "bad_zip", "too_big")
BAD_TRIES_MAX = 5
MEMBERS_MAX = 2000
CENTRAL_MAX = 1024 * 1024
STUCK_S = 3600
DOCS = frozenset({"manifest.json", "LABELS.md", "DATA_DICTIONARY.md", "README.md"})
TABLE_RE = re.compile(r"^(menus|sales|catalog)(?:\.parquet|/part-\d{1,5}\.parquet)$")
_MID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
OPEN_STATES = ("queued", "downloading", "failed")
DONE_STATES = ("ready", "refused", "none", "gone")

db.register_schema("""
CREATE TABLE IF NOT EXISTS pack_installs (
  business_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  market_id TEXT NOT NULL,
  purpose TEXT NOT NULL DEFAULT 'claim',
  merge_id INTEGER,
  status TEXT NOT NULL DEFAULT 'queued',
  tries INTEGER NOT NULL DEFAULT 0,
  next_at REAL,
  bytes INTEGER,
  sha256 TEXT,
  error TEXT,
  code TEXT,
  created_at REAL NOT NULL,
  updated_at REAL,
  ready_at REAL,
  PRIMARY KEY (business_id, version)
);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("pack_installs",) if t not in workflow_schema.BUSINESS_TABLES))

WORDS = {
    "disk": ("The data pack of “{name}” v{version} needs about {need} of disk and this machine has {free} free — too "
             "little would be left for the app. Free some disk space (Settings → Maintenance); the app tries again "
             "later."),
    "disk_ws": ("The data pack of “{name}” v{version} needs about {need} and your workspace's storage has {free} — "
                "too little would be left for the app. Free some space (Settings → Maintenance); the app tries again "
                "later."),
    "down": "HyperC's hub can't be reached for the data pack of “{name}” v{version} — the app tries again later.",
    "sha": ("The data pack of “{name}” v{version} did not arrive whole (its checksum differs from HyperC's) — the app "
            "downloads it again later."),
    "too_big": "The data pack of “{name}” v{version} is larger than HyperC said — it was not kept; the app tries again.",
    "bad_zip": "The data pack of “{name}” v{version} is not a valid data pack ({why}) — it was not unpacked.",
    "refused": "HyperC refused the data pack of “{name}” v{version}: {why}",
    "none": "Version {version} of “{name}” has no data pack.",
    "gone": "HyperC no longer keeps the data pack of “{name}” v{version} — a newer version's pack comes with its update.",
    "landed": ("The data pack of “{name}” v{version} is in {dir} ({rows}) — the robot includes it as an extra history "
               "source when it builds the tables."),
    "landed_robot": ("The market's data pack v{version} is in `{dir}` ({rows}): include it as an extra history source "
                     "when you build the tables — `skills/market-merge.md`."),
    "agents_line": ("- `{dir}` — this market's DATA PACK v{version} (the publisher's sanitized history: {tables}; "
                    "`{packs}/{current}` names it): an extra history source for your tables, never yours to edit — "
                    "`skills/market-merge.md`."),
    "stuck_problem": "The market's data pack has not been installed yet",
    "stuck_evidence": "the data pack of {mid} v{version} was queued {ago} ago ({purpose}); {tries} tries, last: {last}",
    "stuck_fix": "The app tries to download it again now.",
    "gave_up": ("It arrived wrong {n} times — the app stopped downloading it; the market's next version brings a pack "
                "again (or write to support@hyperc.com)."),
    "stuck_fix_report": "The app tries again at its next attempt ({when}).",
    "state_ready": "Data pack v{version} installed ({rows}).",
    "state_open": "Data pack v{version}: {status} ({tries} tries{last}).",
    "state_none": "",
}
STATUS_WORDS = {"queued": "waiting to download", "downloading": "downloading", "failed": "failed — tried again",
                "ready": "installed", "refused": "refused by HyperC", "none": "no pack", "gone": "no longer kept"}


class PackError(Exception):

    def __init__(self, code: str, words: str, retry: bool):
        super().__init__(words)
        self.code, self.retry = code, retry



def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _bid(b: Any) -> str | None:
    return b.get("id") if isinstance(b, dict) else b


def _safe_mid(mid: str) -> str:
    """The market id as a folder name (market ids are slugs; anything else is made one)."""
    mid = str(mid or "").lower()
    return mid if _MID_RE.match(mid) else (re.sub(r"[^a-z0-9-]+", "-", mid).strip("-")[:120] or "market")


def packs_root(b: dict, mid: str) -> pathlib.Path:
    return pathlib.Path(b["folder"]) / PACKS_DIR / _safe_mid(mid)


def pack_dir(b: dict, mid: str, version: int) -> pathlib.Path:
    """`data/packs/<market>/v<N>/` of business `b`."""
    return packs_root(b, mid) / f"v{int(version)}"


def rel(b: dict, p: pathlib.Path) -> str:
    try:
        return str(p.relative_to(pathlib.Path(b["folder"])))
    except ValueError:
        return str(p)


def current(b: dict, mid: str | None = None) -> dict | None:
    """The business's pack ({version, dir}) as current.json names it — None without one (or a folder it does not hold)."""
    mid = mid or b.get("market_id") or ""
    try:
        data = json.loads((packs_root(b, mid) / CURRENT).read_text())
    except (OSError, ValueError):
        return None
    v = _int(data.get("version")) if isinstance(data, dict) else None
    if v is None or not pack_dir(b, mid, v).is_dir():
        return None
    return {"version": v, "dir": rel(b, pack_dir(b, mid, v))}


def set_current(b: dict, mid: str, version: int) -> None:
    """The pack the business's tables are built with (the robot's build reads it): written atomically."""
    root = packs_root(b, mid)
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f".{CURRENT}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp.write_text(json.dumps({"version": int(version), "dir": f"v{int(version)}", "at": time.time()}) + "\n")
    os.replace(tmp, root / CURRENT)


def info(b: dict, mid: str, version: int) -> dict | None:
    try:
        data = json.loads((pack_dir(b, mid, version) / INFO).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def rows_words(tables: dict | None) -> str:
    parts = []
    for t in ("menus", "sales", "catalog"):
        if t in (tables or {}):
            n = _int((tables[t] or {}).get("rows"))
            parts.append(f"{t} {n:,} rows" if n is not None else t)
    return ", ".join(parts) or "no table"


def agents_line(b: dict) -> str:
    try:
        cur = current(b)
    except Exception:
        return ""
    if not cur:
        return ""
    data = info(b, b["market_id"], cur["version"]) or {}
    return "\n" + WORDS["agents_line"].format(dir=cur["dir"] + "/", version=cur["version"],
                                             tables=rows_words(data.get("tables")),
                                             packs=rel(b, packs_root(b, b["market_id"])), current=CURRENT)



def row(b: Any, version: int) -> dict | None:
    return db.q1("SELECT * FROM pack_installs WHERE business_id=? AND version=?", (_bid(b), int(version)))


def latest(b: Any) -> dict | None:
    """The business's newest download row (the state review's and the screen's)."""
    return db.q1("SELECT * FROM pack_installs WHERE business_id=? ORDER BY updated_at DESC, version DESC LIMIT 1",
                 (_bid(b),))


def queue(b: Any, mid: str, version: int, purpose: str = "claim", merge_id: int | None = None) -> dict | None:
    """Queue the download of `mid`'s pack of `version` for business `b` (a row already ready stays ready; a failed or refused one is queued afresh)."""
    bid = _bid(b)
    if not bid or _int(version) is None or not mid:
        return None
    now = time.time()
    with db._write_lock:
        old = row(bid, version)
        if old and old["status"] in ("queued", "downloading", "ready"):
            if merge_id is not None and old.get("merge_id") != merge_id:
                db.x("UPDATE pack_installs SET merge_id=?, purpose=?, updated_at=? WHERE business_id=? AND version=?",
                     (merge_id, purpose, now, bid, int(version)))
            return row(bid, version)
        fields = {"market_id": mid, "purpose": purpose, "merge_id": merge_id, "status": "queued", "tries": 0,
                  "next_at": now, "error": None, "code": None, "updated_at": now}
        if old:
            db.x("UPDATE pack_installs SET market_id=?, purpose=?, merge_id=?, status=?, tries=?, next_at=?, error=?, "
                 "code=?, updated_at=? WHERE business_id=? AND version=?", (*fields.values(), bid, int(version)))
        else:
            db.insert("pack_installs", {"business_id": bid, "version": int(version), "created_at": now, **fields})
    _wake()
    return row(bid, version)


def _wake() -> None:
    _bg["woken"] = True
    try:
        from . import appstore
        appstore.wake()
    except Exception:
        pass


def changed(sql: str, args: tuple | list = ()) -> int:
    """One write; how many rows it changed (db.x answers the last row id)."""
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(sql, tuple(args))
        conn.commit()
        return cur.rowcount


def _claim(bid: str, version: int) -> bool:
    """queued/failed → downloading, once (two passes never download the same pack)."""
    return changed("UPDATE pack_installs SET status='downloading', updated_at=? WHERE business_id=? AND version=? AND "
                   "status IN ('queued','failed')", (time.time(), bid, int(version))) > 0


def _fail(r: dict, e: PackError, now: float) -> bool:
    """Record a failed download (retried after RETRY_S, or for good)."""
    tries = int(r.get("tries") or 0) + 1
    give_up = e.retry and e.code in BAD_CODES and tries >= BAD_TRIES_MAX
    retry = e.retry and not give_up
    status = "failed" if retry else e.code if e.code in ("refused", "none", "gone") else "refused"
    words = str(e) + (" " + WORDS["gave_up"].format(n=tries) if give_up else "")
    db.x("UPDATE pack_installs SET status=?, tries=?, next_at=?, error=?, code=?, updated_at=? WHERE business_id=? AND "
         "version=?", (status, tries, now + RETRY_S[min(tries, len(RETRY_S)) - 1] if retry else None,
                       words[:400], e.code, now, r["business_id"], r["version"]))
    return give_up



def _name(b: dict, mid: str) -> str:
    try:
        from . import appstore
        snap = appstore.snapshot(b) or {}
        return str((snap.get("entry") or {}).get("name") or mid)
    except Exception:
        return mid


def _fmt(n: float) -> str:
    from . import resources
    return resources.fmt_bytes(n)


def _disk_usage(path: pathlib.Path):
    """shutil.disk_usage of the nearest existing folder (tests replace it)."""
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p)


def disk_refusal(b: dict, mid: str, version: int, size: int, *, name: str | None = None) -> str | None:
    from . import data_quota, disk_space, resources
    name = name or _name(b, mid)
    try:
        du = disk_space.usage(b["folder"], measure=_disk_usage)
    except OSError:
        du = None
    need = 2 * max(int(size or 0), 0)
    if du is not None:
        left = du.free - need
        bad = left < DISK_MARGIN
        if not bad and resources.guard_on():
            bad = not resources.leaves_room(left, du)
        if bad and du.source == disk_space.CONTAINER:
            return WORDS["disk_ws"].format(name=name, version=version,
                                           need=disk_space.fmt(need + DISK_MARGIN), free=disk_space.free_words(du))
        if bad:
            return WORDS["disk"].format(name=name, version=version, need=_fmt(need + DISK_MARGIN),
                                        free=_fmt(du.free))
    return data_quota.pack_refusal(need, name, version)


def version_pack(mid: str, version: int) -> dict | None:
    r = hub_store.call("GET", f"/v1/markets/{quote(mid, safe='')}/versions", timeout=15)
    try:
        rows = r.json()
    except ValueError:
        raise hub_store.HubDown("unreadable versions", maybe_received=True) from None
    rows = rows if isinstance(rows, list) else (rows.get("versions") if isinstance(rows, dict) else None) or []
    for v in rows:
        if isinstance(v, dict) and _int(v.get("version")) == int(version):
            p = v.get("pack")
            return p if isinstance(p, dict) else None
    return None


def _hub_refusal(b: dict, mid: str, version: int, e: hub_store.HubError) -> PackError:
    from . import appstore
    name = _name(b, mid)
    if e.code == "pack_gone" or e.status == 410:
        return PackError("gone", WORDS["gone"].format(name=name, version=version), False)
    if e.code in ("no_pack", "unknown_version") or e.status == 404:
        return PackError("none", WORDS["none"].format(name=name, version=version), False)
    if e.status in (401, 408, 429) or e.status >= 500:
        return PackError("down", WORDS["down"].format(name=name, version=version), True)
    return PackError("refused", WORDS["refused"].format(name=name, version=version, why=appstore.hub_words(e)),
                     e.status not in (403, 409, 422))


def _unsafe(n: str) -> bool:
    return (not n or n.startswith("/") or "\\" in n or ":" in n or "\x00" in n
            or any(part in ("..", ".") for part in n.split("/")))


def _central_refusal(zip_path: pathlib.Path) -> str | None:
    import struct
    try:
        size = zip_path.stat().st_size
        with open(zip_path, "rb") as fh:
            fh.seek(max(0, size - (22 + 65535)))
            tail = fh.read()
    except OSError:
        return "not a ZIP file"
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        return "not a ZIP file"
    _sig, _disk, _cd_disk, _n_disk, n_total, cd_size, _cd_off, _clen = struct.unpack("<4s4H2LH", tail[at:at + 22])
    if n_total == 0xFFFF or cd_size == 0xFFFFFFFF or (at >= 20 and tail[at - 20:at - 16] == b"PK\x06\x07"):
        return "a ZIP64 archive (a data pack never needs one)"
    if n_total > MEMBERS_MAX:
        return f"{n_total:,} files — a data pack holds at most {MEMBERS_MAX:,}"
    if cd_size > CENTRAL_MAX:
        return "its list of files is too long for a data pack"
    return None


def extract(zip_path: pathlib.Path, dest: pathlib.Path) -> dict:
    def bad(why: str) -> PackError:
        return PackError("bad_zip", why, True)
    why = _central_refusal(zip_path)
    if why:
        raise bad(why)
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise bad("not a ZIP file") from None
    size = zip_path.stat().st_size
    seen: set[str] = set()
    tables: dict[str, dict] = {}
    docs: list[str] = []
    manifest: dict = {}
    with zf:
        infos = zf.infolist()
        if len(infos) > MEMBERS_MAX:
            raise bad(f"{len(infos):,} files — a data pack holds at most {MEMBERS_MAX:,}")
        members = []
        total = 0
        for i in infos:
            n = i.filename
            if n in seen:
                raise bad(f"{n} appears twice")
            seen.add(n)
            if n.endswith("/"):
                if _unsafe(n.rstrip("/")):
                    raise bad(f"{n!r}: an unsafe path")
                continue
            if _unsafe(n):
                raise bad(f"{n!r}: an unsafe path")
            if (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise bad(f"{n}: a symbolic link")
            if i.flag_bits & 0x1:
                raise bad(f"{n}: encrypted")
            m = TABLE_RE.match(n)
            if n not in DOCS and not m:
                raise bad(f"{n}: not allowed in a data pack")
            if i.compress_type != zipfile.ZIP_STORED or i.file_size != i.compress_size:
                raise bad(f"{n}: compressed (a data pack's members are stored)")
            if n in DOCS and i.file_size > DOC_MAX:
                raise bad(f"{n}: over 2 MB")
            if m and i.file_size < 12:
                raise bad(f"{n}: too small to be a parquet file")
            total += i.file_size
            members.append((i, m))
        if total > size or total > UNZIPPED_MAX:
            raise bad("its files are larger than the pack itself")
        if "manifest.json" not in seen:
            raise bad("manifest.json is missing")
        if not any(m for _, m in members):
            raise bad("no table in it")
        for i, m in members:
            out = dest / i.filename
            if dest.resolve() not in out.resolve().parents:
                raise bad(f"{i.filename!r}: an unsafe path")
            out.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
            n = 0
            head = tail = b""
            try:
                with os.fdopen(fd, "wb") as fh, zf.open(i) as src:
                    while True:
                        chunk = src.read(CHUNK)
                        if not chunk:
                            break
                        n += len(chunk)
                        if n > i.file_size:
                            raise bad(f"{i.filename}: longer than it says")
                        if not head:
                            head = chunk[:4]
                        tail = (tail + chunk)[-4:]
                        fh.write(chunk)
            except (zipfile.BadZipFile, OSError) as e:
                raise bad(f"{i.filename}: {type(e).__name__}") from None
            if n != i.file_size:
                raise bad(f"{i.filename}: shorter than it says")
            if m:
                if head != b"PAR1" or tail != b"PAR1":
                    raise bad(f"{i.filename}: not a parquet file")
                t = tables.setdefault(m.group(1), {"files": [], "bytes": 0})
                t["files"].append(i.filename)
                t["bytes"] += n
            else:
                docs.append(i.filename)
    try:
        manifest = json.loads((dest / "manifest.json").read_text())
    except (OSError, ValueError, UnicodeDecodeError):
        raise bad("manifest.json is not JSON") from None
    if not isinstance(manifest, dict):
        raise bad("manifest.json is not a JSON object")
    mt = manifest.get("tables") if isinstance(manifest.get("tables"), dict) else {}
    for t, v in tables.items():
        rows = _int((mt.get(t) or {}).get("rows")) if isinstance(mt.get(t), dict) else None
        if rows is not None:
            v["rows"] = rows
    return {"tables": tables, "docs": sorted(docs), "manifest": manifest}


def _fetch_hub(b: dict, mid: str, version: int, zpath: pathlib.Path, *, name: str, want_sha: str | None,
               want_size: int | None) -> tuple[str, int]:
    try:
        r = hub_store.call("GET", f"/v1/markets/{quote(mid, safe='')}/pack", params={"version": int(version)},
                           timeout=60, stream=True)
    except hub_store.HubDown:
        raise PackError("down", WORDS["down"].format(name=name, version=version), True) from None
    except hub_store.HubError as e:
        raise _hub_refusal(b, mid, version, e) from None
    return receive(r, zpath, name=name, version=version, want_sha=want_sha, want_size=want_size)


def receive(r: Any, zpath: pathlib.Path, *, name: str, version: int, want_sha: str | None = None,
            want_size: int | None = None) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    cap = want_size if want_size else DOWNLOAD_MAX
    try:
        header_sha = str(r.headers.get("x-pack-sha256") or "").lower()
        with open(zpath, "wb") as fh:
            for chunk in r.iter_bytes(CHUNK):
                n += len(chunk)
                if n > cap:
                    raise PackError("too_big", WORDS["too_big"].format(name=name, version=version), True)
                h.update(chunk)
                fh.write(chunk)
    except PackError:
        raise
    except Exception:
        raise PackError("down", WORDS["down"].format(name=name, version=version), True) from None
    finally:
        r.close()
    sha = h.hexdigest()
    if not header_sha or sha != header_sha or (want_sha and sha != want_sha) or (want_size and n != want_size):
        raise PackError("sha", WORDS["sha"].format(name=name, version=version), True)
    return sha, n


def _land(b: dict, final: pathlib.Path, part: pathlib.Path, zpath: pathlib.Path, *, name: str, version: int,
          sha: str, n: int, info: dict) -> dict:
    try:
        got = extract(zpath, part / "files")
    except PackError as e:
        raise PackError("bad_zip", WORDS["bad_zip"].format(name=name, version=version, why=str(e)), True) from None
    zpath.unlink(missing_ok=True)
    (part / "files" / INFO).write_text(json.dumps({
        **info, "version": int(version), "sha256": sha, "bytes": n, "at": time.time(),
        "tables": got["tables"],
        "docs": got["docs"]}, indent=1) + "\n")
    if final.exists():
        old = final.parent / f".v{int(version)}.old-{int(time.time())}"
        os.replace(final, old)
        shutil.rmtree(old, ignore_errors=True)
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(part / "files", final)
    return {"version": int(version), "sha256": sha, "bytes": n, "tables": got["tables"], "dir": rel(b, final),
            "manifest": got["manifest"]}


def download(b: dict, mid: str, version: int) -> dict:
    name = _name(b, mid)
    try:
        meta = version_pack(mid, version)
    except hub_store.HubDown:
        raise PackError("down", WORDS["down"].format(name=name, version=version), True) from None
    except hub_store.HubError as e:
        raise _hub_refusal(b, mid, version, e) from None
    if meta is None:
        raise PackError("none", WORDS["none"].format(name=name, version=version), False)
    want_sha = str(meta.get("sha256") or "").lower() or None
    want_size = _int(meta.get("bytes"))
    why = disk_refusal(b, mid, version, want_size or 0)
    if why:
        raise PackError("disk", why, True)
    root = packs_root(b, mid)
    part = root / f".v{int(version)}.part"
    shutil.rmtree(part, ignore_errors=True)
    (part / "files").mkdir(parents=True)
    zpath = part / "pack.zip"
    try:
        sha, n = _fetch_hub(b, mid, version, zpath, name=name, want_sha=want_sha, want_size=want_size)
        out = _land(b, pack_dir(b, mid, version), part, zpath, name=name, version=version, sha=sha, n=n,
                    info={"market_id": mid})
        out.pop("manifest", None)
        return out
    finally:
        shutil.rmtree(part, ignore_errors=True)


def has_tables(b: dict) -> bool:
    d = pathlib.Path(b["folder"]) / "data"
    return any((d / f"menus.{ext}").exists() for ext in ("parquet", "csv"))


def install(r: dict) -> dict | None:
    from . import businesses
    now = time.time()
    b = db.business(r["business_id"])
    if not b or b["status"] == "archived":
        db.x("UPDATE pack_installs SET status='failed', next_at=?, error=?, updated_at=? WHERE business_id=? AND "
             "version=?", (now + RETRY_S[-1], "the business is archived or gone", now, r["business_id"], r["version"]))
        return None
    try:
        got = download(b, r["market_id"], int(r["version"]))
    except PackError as e:
        if _fail(r, e, time.time()):
            db.notify(b["id"], "warn", (row(b["id"], r["version"]) or {}).get("error") or str(e))
            if r.get("purpose") == "update":
                from . import market_updates
                market_updates.pack_ready(r)
        events.emit("supervisor", f"data pack: {e}", business_id=b["id"])
        events.state(b["id"], "market")
        return None
    db.x("UPDATE pack_installs SET status='ready', bytes=?, sha256=?, error=NULL, code=NULL, ready_at=?, updated_at=?, "
         "next_at=NULL WHERE business_id=? AND version=?",
         (got["bytes"], got["sha256"], time.time(), time.time(), b["id"], r["version"]))
    if r.get("purpose") in ("claim", "clone"):
        adopt(b, r["market_id"], int(r["version"]), got["sha256"])
        rows = rows_words(got["tables"])
        db.notify(b["id"], "info", WORDS["landed"].format(name=_name(b, r["market_id"]), version=r["version"],
                                                         dir=got["dir"], rows=rows))
        events.emit("supervisor", WORDS["landed_robot"].format(version=r["version"], dir=got["dir"], rows=rows),
                    business_id=b["id"])
        if has_tables(b):
            from . import market_updates
            market_updates.start_pack_merge(db.business(b["id"]) or b, int(r["version"]))
    else:
        from . import market_updates
        market_updates.pack_ready(r)
    businesses.write_agents_md(db.business(b["id"]) or b)
    events.state(b["id"], "market")
    return got


def adopt(b: dict, mid: str, version: int, sha: str) -> None:
    """The pack of `version` becomes the business's: current.json, and market_installs' pack fields (its entry, version and source kept)."""
    from . import appstore
    set_current(b, mid, version)
    snap = appstore.snapshot(b)
    if snap:
        appstore.record_install(b, snap["entry"] or {"id": mid}, snap["version"], pack_version=int(version),
                                pack_sha=sha, source=snap["source"] or "claim", kit_source=snap.get("kit_source"))


def prune(b: dict, mid: str, keep: set[int]) -> list[str]:
    """Delete the business's pack folders of other versions than `keep` (after a merge ended done)."""
    root = packs_root(b, mid)
    gone = []
    if not root.is_dir():
        return gone
    for p in root.iterdir():
        m = re.fullmatch(r"v(\d+)", p.name)
        if m and int(m.group(1)) not in keep and p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
            gone.append(rel(b, p))
    return gone


_bg: dict[str, Any] = {"thread": None, "woken": False}
_run_lock = threading.Lock()


def due(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return db.q("SELECT * FROM pack_installs WHERE status IN ('queued','failed') AND (next_at IS NULL OR next_at<=?) "
                "ORDER BY created_at", (now,))


def run_due(now: float | None = None, limit: int = 3) -> int:
    """Download the due rows, one after the other (in the caller's thread)."""
    n = 0
    with _run_lock:
        for r in due(now)[:limit]:
            if _claim(r["business_id"], r["version"]):
                if install({**r, "status": "downloading"}):
                    n += 1
    return n


def _guarded() -> None:
    try:
        run_due()
    except Exception as e:
        events.emit("error", f"data pack downloads failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """The store pass: the due downloads in a thread of their own (one at a time install-wide)."""
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    if not due():
        return
    _bg["woken"] = False
    _bg["thread"] = threading.Thread(target=_guarded, daemon=True, name="pack-download")
    _bg["thread"].start()


def recover() -> int:
    """Rows left `downloading` by a stopped app: queued again (their partial folders are removed when they run)."""
    return changed("UPDATE pack_installs SET status='queued', next_at=?, updated_at=? WHERE status='downloading' AND "
                   "updated_at<?", (time.time(), time.time(), time.time() - 3 * 3600))



def _ago(s: float) -> str:
    s = max(0.0, s)
    return f"{int(s // 3600)} h" if s >= 3600 else f"{int(s // 60)} min"


def screen(b: dict) -> dict | None:
    r = latest(b)
    if not r:
        return None
    data = info(b, r["market_id"], r["version"]) if r["status"] == "ready" else None
    if r["status"] == "ready":
        line = WORDS["state_ready"].format(version=r["version"], rows=rows_words((data or {}).get("tables")))
    else:
        last = f"; {r['error']}" if r.get("error") else ""
        line = WORDS["state_open"].format(version=r["version"], status=STATUS_WORDS.get(r["status"], r["status"]),
                                          tries=r["tries"], last=last)
    return {"version": r["version"], "status": r["status"], "purpose": r["purpose"], "tries": r["tries"],
            "line": line, "current": (current(b) or {}).get("version")}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    """[{check, problem, evidence, fix, applied}]: a pack not installed STUCK_S after it was queued (market_pack_stuck — the fix: tried again now)."""
    out = []
    for r in db.q("SELECT * FROM pack_installs WHERE business_id=? AND status IN ('queued','downloading','failed') "
                  "AND created_at<?", (b["id"], now - STUCK_S)):
        due_now = r["status"] != "downloading" and (r.get("next_at") is None or float(r["next_at"]) <= now)
        if apply and due_now:
            _wake()
        when = time.strftime("%H:%M UTC", time.gmtime(r["next_at"])) if r.get("next_at") else "soon"
        out.append({"check": "market_pack_stuck", "problem": WORDS["stuck_problem"],
                    "evidence": WORDS["stuck_evidence"].format(mid=r["market_id"], version=r["version"],
                                                               ago=_ago(now - float(r["created_at"])),
                                                               purpose=r["purpose"], tries=r["tries"],
                                                               last=r.get("error") or STATUS_WORDS.get(r["status"])),
                    "fix": WORDS["stuck_fix"] if apply and due_now else WORDS["stuck_fix_report"].format(when=when),
                    "applied": bool(apply and due_now)})
    return out
