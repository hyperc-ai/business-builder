"""llm_journal — the in-app robots' model calls, kept for the training archive."""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time
from typing import Any

from . import config

DIR = config.HOME / "llm_journal"
KEEP_DAYS = 7
MAX_LINE = 4 * 1024 * 1024
_lock = threading.Lock()
stats = {"written": 0, "dropped": 0}


def enabled() -> bool:
    v = os.environ.get("HCB_LLM_JOURNAL", "").strip().lower()
    if v in ("on", "1", "true", "yes"):
        return True
    if v in ("off", "0", "false", "no"):
        return False
    return config.EDITION == "cloud"


def record(api: str, request: dict, response: Any, *, source: str, model: str, business_id: str | None = None,
           run_id: str | None = None, started: float | None = None) -> None:
    try:
        if not enabled():
            return
        if str(source or "").startswith("bot."):
            return
        now = time.time()
        rec = {"ts": round(now, 3), "api": api, "source": source, "model": model, "business_id": business_id,
               "run_id": run_id, "ms": round((now - started) * 1000) if started else None,
               "request": request, "response": response}
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)
        if len(line) > MAX_LINE:
            rec["omitted"] = {"request_bytes": len(json.dumps(request, default=str)),
                              "response_bytes": len(json.dumps(response, default=str))}
            rec["request"] = rec["response"] = None
            line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str)
        path = DIR / (time.strftime("%Y-%m-%d", time.gmtime(now)) + ".jsonl")
        with _lock:
            DIR.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        stats["written"] += 1
    except Exception:
        stats["dropped"] += 1


def prune(now: float, dry: bool, gone) -> None:
    if not DIR.is_dir():
        return
    cut = now - KEEP_DAYS * 86400
    for p in sorted(DIR.glob("*.jsonl")):
        try:
            st = p.lstat()
            if p.is_file() and not p.is_symlink() and st.st_mtime < cut:
                if not dry:
                    p.unlink(missing_ok=True)
                gone("rollouts", st.st_size)
        except OSError:
            pass


def files() -> list[pathlib.Path]:
    return sorted(DIR.glob("*.jsonl")) if DIR.is_dir() else []
