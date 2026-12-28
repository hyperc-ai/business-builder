"""The life of the local P34: its queue, one fit at a time, and its child process."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time

from .. import env
from . import result, sessions

NAME = "Kintsugi 7"
MODELS = ("default", "kintsugi-7")                    # the names a fit may ask for
MODEL = "hcb_community.kintsugi:run_folder"
PYTHON: str | None = None                             # (None: the Python this app runs in)
CHECK_S, TAKE_S, FIT_S = 540, 270, 6 * 3600           # (the app waits 600 s for the answer to a check, 300 s for that to a fit)
SOURCE = pathlib.Path(__file__).resolve().parents[2]
WORDS = {
    "missing": "The model's files are not in this copy of the app, or damaged. Install the app again.",
    "failed": "The model on this computer did not start. Press Try again. If it fails again, start the app again or install it anew.",
    "full": "There is not enough free space on this computer for this request.",
    "stopping": "The app is closing.",
    "intake": "The tables could not be read on this computer just now. It will be tried again.",
    "lost": "The model on this computer stopped before it had an answer. This computer may have too little free memory. Close other "
            "programs, then try again.",
    "slow": "The model on this computer needed too long and was stopped.",
}
_lock = threading.Condition(sessions.lock)
_reading = threading.Lock()
_s: dict = {"thread": None, "stopping": False, "failed": None, "running": None, "children": set(), "missing": None, "queue": []}


class Busy(Exception):
    """Nothing was taken. The words are for the member."""


def missing() -> str | None:
    """Why there is no model here, or None. Looked up once: the files of the app do not change while it runs."""
    if _s["missing"] is None:
        _s["missing"] = _missing() or ""
    return _s["missing"] or None


def _missing(folder: pathlib.Path = SOURCE / "hcb_community" / "kintsugi" / "weights") -> str | None:
    files = (sessions.load(folder / "config.json") or {}).get("sha256")
    if not isinstance(files, dict) or not files:
        return WORDS["missing"]
    try:
        if any(hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest for name, digest in files.items()):
            return WORDS["missing"]
        return None if importlib.util.find_spec("torch") else WORDS["missing"]
    except (OSError, ImportError, ValueError):
        return WORDS["missing"]


def check() -> str | None:
    """For --smoke: why the model's files cannot be used, or None. (A source checkout may be without them, a bundle never.)"""
    return missing() if env.runtime_root() else None


def ready() -> bool:
    return missing() is None and _s["failed"] is None


def state() -> dict:
    """{state: missing | failed | working | ready, words, waiting}: for the page."""
    if missing():
        return {"state": "missing", "words": missing(), "waiting": 0}
    with _lock:
        failed, running = _s["failed"], _s["running"]
        waiting = len(_s["queue"]) - bool(running)
    if failed:
        return {"state": "failed", "words": WORDS["failed"], "waiting": waiting}
    return {"state": "working" if running else "ready", "words": "", "waiting": waiting}


def retry() -> None:
    """The member's "Try again". (The folder of the fits is read anew: at the start it may not have been readable.)"""
    with _lock:
        _s.update(failed=None, missing=None)
        try:
            _s["queue"] = _unfinished()
        except OSError as e:
            _s["failed"] = str(e)
        _lock.notify_all()


def _unfinished() -> list[str]:
    return [s["id"] for s in sessions.every() if s["status"] in ("queued", "processing")]


def start() -> None:
    with _lock:
        if _s["thread"] is not None:
            return
        _s.update(stopping=False)
        try:
            sessions.clean()
            _s["queue"] = _unfinished()
        except OSError as e:                          # (the app starts without it: the page says that the model does not work)
            print(f"the P34 on this computer: {type(e).__name__}: {e}", file=sys.stderr)
            _s.update(queue=[], failed=str(e))
        _s["thread"] = threading.Thread(target=_work, daemon=True, name="p34-here")
        _s["thread"].start()


def stop(wait: float = 5.0) -> None:
    with _lock:
        _s["stopping"] = True
        for p in list(_s["children"]):
            _kill(p)
        _lock.notify_all()
        t = _s["thread"]
    if t is not None:
        t.join(wait)
    _s["thread"] = None


def _kill(p: subprocess.Popen) -> None:
    try:
        p.kill()
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------------------------
# the child
# ---------------------------------------------------------------------------------------------------------------------

def _run(job: dict, seconds: float, sid: str | None = None) -> tuple[dict | None, bool]:
    """(what the child answered, whether its time ran out). None: it ended without an answer."""
    out = pathlib.Path(job["out"])
    out.unlink(missing_ok=True)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("HCB_", "P34_"))}
    e["PYTHONPATH"] = os.pathsep.join(x for x in (str(SOURCE), e.get("PYTHONPATH")) if x)
    with _lock:
        if _s["stopping"]:
            raise Busy(WORDS["stopping"])
        with open(sessions.root() / f"last-{job['op']}-error.txt", "wb") as err:
            p = subprocess.Popen([PYTHON or sys.executable, "-X", "utf8", "-m", "hcb_community.p34_local.child"], env=e, cwd=sessions.root(),
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err)
        _s["children"].add(p)
        if sid:
            _s["running"] = (sid, p)
    try:
        try:
            p.stdin.write(json.dumps(job).encode() + b"\n")
            p.stdin.flush()                           # (kept open: its end is how the child learns that the app is gone)
        except OSError:
            pass
        try:
            p.wait(seconds)
            late = False
        except subprocess.TimeoutExpired:
            _kill(p)
            p.wait()
            late = True
        return sessions.load(out), late
    finally:
        with _lock:
            _s["children"].discard(p)
            if sid:
                _s["running"] = None
        try:
            p.stdin.close()
        except OSError:
            pass
        out.unlink(missing_ok=True)


# ---------------------------------------------------------------------------------------------------------------------
# what the routes ask for (api.py), each in a thread of its own
# ---------------------------------------------------------------------------------------------------------------------

def _usable() -> None:
    if missing() or _s["failed"]:
        raise Busy(state()["words"])


def read(body: pathlib.Path, folder: pathlib.Path | None = None, seconds: float | None = None) -> dict:
    """The tables in `body`, looked at: {options, counts, report, warnings} or {refused: [...]}. With `folder` they are also written there
    as the model reads them. One at a time: each takes several times the memory of its tables."""
    _usable()
    end = time.monotonic() + (seconds or CHECK_S)
    if not _reading.acquire(timeout=end - time.monotonic()):
        raise Busy(WORDS["intake"])
    try:
        said, _late = _run({"op": "intake", "body": str(body), "folder": str(folder) if folder else None, "out": f"{body}.said"},
                           max(1.0, end - time.monotonic()))
    finally:
        _reading.release()
    if not said or "error_code" in said:
        raise Busy(WORDS["intake"])
    return said


def take(body: pathlib.Path, wanted=lambda: True) -> dict:
    """A fit: {refused} or its state once it is in the queue. `wanted`: False when nobody waits for the answer any more. (The app then
    holds the fit as one that may be running, and nothing here must run for it.)"""
    sid = sessions.new_id()
    folder = sessions.folder(sid)
    try:
        folder.mkdir(mode=0o700)
        said = read(body, folder, TAKE_S)
        if said.get("refused"):
            shutil.rmtree(folder, ignore_errors=True)
            return said
        if not wanted():
            raise Busy(WORDS["stopping"])
        o = said["options"]
        with _lock:
            if _s["stopping"]:
                raise Busy(WORDS["stopping"])
            s = sessions.create(sid, model=o["model"], mock=o["mock"], correction=o["correction"], report=said["report"], counts=said["counts"])
            _s["queue"].append(sid)
            _lock.notify_all()
        return s
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def document(sid: str) -> dict | None:
    s = sessions.get(sid)
    if s is None:
        return None
    if s["status"] == "final":
        return sessions.answer(sid)
    return result.failed(s) if s["status"] == "failed" else result.live(s)


def cancel(sid: str) -> bool:
    """Whether something was stopped. A fit that has ended keeps its answer."""
    with _lock:
        s = sessions.get(sid)
        if s is None or s["status"] in ("final", "failed"):
            return False
        sessions.end(s, status="failed", error_code="fit_canceled")
        _leave(sid)
        if _s["running"] and _s["running"][0] == sid:
            _kill(_s["running"][1])
        return True


# ---------------------------------------------------------------------------------------------------------------------
# the queue
# ---------------------------------------------------------------------------------------------------------------------

def _leave(sid: str) -> None:
    if sid in _s["queue"]:
        _s["queue"].remove(sid)


def _next() -> dict | None:
    """The oldest fit that is not finished, once the model may run. None: the app is closing."""
    with _lock:
        while not _s["stopping"]:
            if _s["queue"] and not _s["failed"]:
                s = sessions.get(_s["queue"][0])
                if s and s["status"] in ("queued", "processing"):
                    return sessions.change(s, status="processing", tries=int(s.get("tries") or 0) + 1)
                _s["queue"].pop(0)
                continue
            _lock.wait(60)
    return None


def _work() -> None:
    while True:
        try:
            s = _next()
            if s is None:
                return
            _fit(s)
        except Busy:
            return
        except Exception as e:  # noqa: BLE001 - a full disk must not end the queue for good
            print(f"the P34 on this computer: {type(e).__name__}: {e}", file=sys.stderr)
            with _lock:
                if _s["stopping"]:
                    return
                _lock.wait(30)


def _fit(s: dict) -> None:
    folder = sessions.folder(s["id"])
    if s["tries"] > 3:                                # (it took the app down with it each time, or the computer)
        said, late = None, False
    else:
        shutil.rmtree(folder / "work", ignore_errors=True)
        said, late = _run({"op": "fit", "folder": str(folder), "model": MODEL, "mock": s["mock"], "correction": s["correction"],
                           "out": str(folder / "said.json")}, FIT_S, s["id"])
        shutil.rmtree(folder / "work", ignore_errors=True)        # (a model that was stopped leaves its copy of the history)
    with _lock:
        now = sessions.get(s["id"])
        if said is None and _s["stopping"] and now and now["status"] != "failed":
            sessions.change(now, tries=s["tries"] - 1)            # (the app is closing: it runs again at the next start)
            return
        # (it leaves the queue only once its end is written: a full disk must not lose it)
        if now is None or now["status"] == "failed":              # (the member stopped it)
            shutil.rmtree(folder / "data", ignore_errors=True)    # (Windows deletes no file that the model still had open)
            _leave(s["id"])
            return
        if said and "rows" in said:
            s = {**now, "updated_at": time.time()}
            sessions.end(now, result.final(s, said["rows"], said["bag"]), status="final")
            _leave(s["id"])
            return
        if said and "broken" in said:
            _s["failed"] = said["broken"]
            print(f"the model on this computer did not start: {said['broken']}", file=sys.stderr)
            sessions.end(now, status="failed", error_code="model_fit_failed", error=WORDS["failed"])
            _leave(s["id"])
            return
        words = {"error_code": said["error_code"], "error": said.get("error")} if said else \
            {"error_code": "model_fit_failed", "error": WORDS["slow" if late else "lost"]}
        sessions.end(now, status="failed", **words)
        _leave(s["id"])
