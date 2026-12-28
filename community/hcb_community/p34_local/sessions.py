"""The fits made on this computer: a folder for each below `<home>/community/p34`, with its state in a file. A fit that was not finished
when the app ended is still in the queue at the next start. The tables go as soon as a fit has ended, the answer stays for a while."""
from __future__ import annotations

import json
import os
import pathlib
import re
import secrets
import shutil
import threading
import time

from .. import shared

PREFIX = "k7-"                                        # (engine.of knows a fit made here by it)
KEEP_DAYS = 30
_ID = re.compile(r"k7-[0-9a-f]{32}")
lock = threading.RLock()


def root() -> pathlib.Path:
    p = shared.base() / "p34"
    p.mkdir(mode=0o700, exist_ok=True)
    return p


def new_id() -> str:
    return PREFIX + secrets.token_hex(16)


def folder(sid: str) -> pathlib.Path:
    return root() / sid


def _write(sid: str, what: str, value: dict) -> None:
    p = folder(sid) / f"{what}.json"
    part = p.with_suffix(".tmp")
    with open(part, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    shared._patiently(lambda: os.replace(part, p))


def create(sid: str, **facts) -> dict:
    """The fit is taken from here on: its folder is there already, with the tables in it."""
    now = time.time()
    s = {"id": sid, "status": "queued", "created_at": now, "updated_at": now, **facts}
    _write(sid, "state", s)
    return s


def get(sid: str) -> dict | None:
    s = load(folder(sid) / "state.json") if _ID.fullmatch(sid) else None
    return s if s and all(k in s for k in ("id", "status", "created_at", "updated_at")) else None


def answer(sid: str) -> dict | None:
    return load(folder(sid) / "answer.json")


def change(s: dict, **kv) -> dict:
    s = {**s, **kv, "updated_at": time.time()}
    _write(s["id"], "state", s)
    return s


def end(s: dict, doc: dict | None = None, **kv) -> dict:
    """The answer is written before the state says that there is one."""
    if doc is not None:
        _write(s["id"], "answer", doc)
    s = change(s, **kv)
    shutil.rmtree(folder(s["id"]) / "data", ignore_errors=True)
    return s


def every() -> list[dict]:
    out = [get(p.name) for p in root().iterdir() if _ID.fullmatch(p.name)]
    return sorted((s for s in out if s), key=lambda s: s["created_at"])


def clean(now: float | None = None) -> None:
    """At a start: what an ended app left half received, and old answers (the app keeps its own copy of each)."""
    now = now or time.time()
    for p in root().iterdir():
        s = get(p.name) if p.is_dir() else None
        if p.is_dir() and s is None or s and s["status"] in ("final", "failed") and now - s["updated_at"] > KEEP_DAYS * 86400:
            shutil.rmtree(p, ignore_errors=True)
        elif s and s["status"] in ("final", "failed"):
            for tables in ("data", "work"):
                shutil.rmtree(p / tables, ignore_errors=True)
        elif p.suffix == ".part":
            try:
                p.unlink(missing_ok=True)
            except OSError:                           # (Windows: somebody still reads it. The next start takes it away)
                pass


def load(path: pathlib.Path) -> dict | None:
    try:
        said = json.loads(shared._patiently(path.read_bytes))
    except (OSError, ValueError):
        return None
    return said if isinstance(said, dict) else None
