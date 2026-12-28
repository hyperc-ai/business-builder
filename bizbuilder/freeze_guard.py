"""A frozen app records what every thread was doing and is started again."""
from __future__ import annotations

import faulthandler
import os
import pathlib
import sys
import threading
import time

LIMIT_S = 300.0
ARM_EVERY_S = 10.0
KEEP = 10
REPORT = "freeze.txt"

froze = False
_file = None
_stop = threading.Event()


def limit() -> float:
    """Seconds without any Python thread before the app is ended; 0: no guard."""
    raw = os.environ.get("HCB_FREEZE_S", "").strip().lower()
    if raw in ("off", "no", "false"):
        return 0.0
    try:
        s = float(raw) if raw else LIMIT_S
    except ValueError:
        return LIMIT_S
    return max(3 * ARM_EVERY_S, s) if 0 < s < float("inf") else 0.0


def supervised() -> bool:
    """Whether systemd started this very process (a shell or a child only inherits the variable)."""
    return os.environ.get("SYSTEMD_EXEC_PID") == str(os.getpid())


def keep_report(home: pathlib.Path) -> pathlib.Path | None:
    """The report an earlier process left, moved to logs/; None without one."""
    p = home / REPORT
    try:
        st = p.stat()
        if not st.st_size:
            return None
        logs = home / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        to = logs / time.strftime("freeze-%Y%m%dT%H%M%SZ.txt", time.gmtime(st.st_mtime))
        os.replace(p, to)
        for old in sorted(logs.glob("freeze-*.txt"))[:-KEEP]:
            old.unlink(missing_ok=True)
        return to
    except OSError:
        return None


def _loop(limit_s: float, every: float) -> None:
    ok = True
    while not _stop.is_set():
        try:
            faulthandler.dump_traceback_later(limit_s, exit=True, file=_file)
            ok = True
        except Exception as e:
            if ok:
                print(f"[freeze-guard] not set: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            ok = False
        _stop.wait(every)
    faulthandler.cancel_dump_traceback_later()


def start(home: pathlib.Path) -> pathlib.Path | None:
    """In `serve`, once this process holds the app's lock: the report of an earlier freeze (or None), and the guard."""
    global _file, froze
    left = keep_report(home)
    if left is not None:
        froze = True
        print(f"[freeze-guard] the app had frozen and was started again: {left}", file=sys.stderr, flush=True)
    limit_s = limit()
    if not limit_s or not supervised() or _file is not None:
        return left
    try:
        _file = open(home / REPORT, "a")
    except OSError as e:
        print(f"[freeze-guard] no report file ({e}): the stacks go to the log", file=sys.stderr, flush=True)
        _file = sys.stderr
    _stop.clear()
    threading.Thread(target=_loop, args=(limit_s, ARM_EVERY_S), daemon=True, name="freeze-guard").start()
    return left


def tell(left: pathlib.Path | None) -> None:
    """The activity log's line about an earlier freeze (after db.init)."""
    if left is None:
        return
    from . import events
    try:
        events.emit("error", "Business Builder had stopped answering and was started again by itself. Runs that were "
                             f"going on resume. What it was doing is kept in logs/{left.name}.")
    except Exception:
        pass
