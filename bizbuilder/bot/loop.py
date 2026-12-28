from __future__ import annotations

import importlib
import logging
import sys
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from .. import db
from . import store

log = logging.getLogger("bizbuilder.bot.loop")

CHAT_WORKERS = 3
TASK_WORKERS = 2
BEAT_S = 1.0
BB_EVERY_S = 5.0
PUSH_EVERY_S = 5.0
REVIEW_EVERY_S = 60.0
PRUNE_EVERY_S = 3600.0
ERROR_EVERY_S = 600.0
IMPORT_RETRY_S = 60.0
BB_STATES = frozenset(("tasks", "checklist", "portfolios", "business", "runs"))

BB_DIRTY = False
_RECOVERED = False
_recover_lock = threading.Lock()
_errors: dict[str, float] = {}
_import_failed: dict[str, float] = {}
_said: set[str] = set()



def on_bb_event(kind: str, text: Any = "", business_id: Any = None) -> None:
    """events.add_listener's callback (registered by bot.start()): runs in whatever thread emitted a BB event, so it only flips a flag and sets the wake Event — the loop reads the tables itself (bb.scan)."""
    global BB_DIRTY
    if kind == "state" and isinstance(text, str) and text in BB_STATES:
        BB_DIRTY = True
        store.WAKE.set()



def _log_once(key: str, msg: str) -> None:
    if key not in _said:
        _said.add(key)
        log.warning("%s", store.scrub(msg))


def _note_error(name: str) -> None:
    """Log the exception being handled — scrubbed (a traceback may quote a message or a page), at most once per ERROR_EVERY_S per name."""
    now = time.time()
    if now - _errors.get(name, 0.0) >= ERROR_EVERY_S:
        _errors[name] = now
        try:
            log.error("bot %s failed:\n%s", name, store.scrub(traceback.format_exc()[-2000:]))
        except Exception:
            pass


def _guard(name: str, fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """Run one step; an exception is logged (_note_error) and swallowed: the beat goes on."""
    try:
        return fn(*args, **kw)
    except Exception:
        _note_error(name)
        return None


def _module(name: str) -> Any:
    full = f"{__package__}.{name}"
    if full not in sys.modules:
        failed = _import_failed.get(full)
        if failed is not None and time.time() - failed < IMPORT_RETRY_S:
            return None
    try:
        m = importlib.import_module(full)
    except Exception as e:
        _import_failed[full] = time.time()
        _log_once(f"import:{name}", f"bot module {name} not loaded ({type(e).__name__}: {e}); its steps are skipped")
        return None
    _import_failed.pop(full, None)
    return m


def _fn(module: str, name: str) -> Callable[..., Any] | None:
    """`bizbuilder.bot.<module>.<name>` when it exists and is callable, else None (logged once)."""
    m = _module(module)
    if m is None:
        return None
    fn = getattr(m, name, None)
    if not callable(fn):
        _log_once(f"missing:{module}.{name}", f"bot {module}.{name} is missing; skipped")
        return None
    return fn


def _shutting_down() -> bool:
    try:
        from ..codex_runner import SHUTTING_DOWN
        return SHUTTING_DOWN.is_set()
    except Exception:
        return False



def last_final_id(chat_id: str) -> int:
    """The id of the chat's last bot message marked ``meta.final`` (a turn's closing reply), 0 when none."""
    before: int | None = None
    while True:
        sql = ("SELECT id, meta FROM bot_messages WHERE chat_id=? AND role='bot' AND meta LIKE '%final%'"
               + (" AND id<?" if before is not None else "") + " ORDER BY id DESC LIMIT 200")
        rows = db.q(sql, (chat_id,) if before is None else (chat_id, before))
        if not rows:
            return 0
        for r in rows:
            m = db.jload(r.get("meta"), {}) or {}
            if isinstance(m, dict) and (m.get("final") is True or m.get("final") == 1):
                return int(r["id"])
        before = int(rows[-1]["id"])


def _never_input(meta: Any) -> bool:
    """A row stored 'seen' that no turn ever took: a note that is context only and never starts a turn — subbots.note's peer-limit notes (``meta.peer_limit``), or any row marked ``meta.no_turn``."""
    m = db.jload(meta, {}) if isinstance(meta, str) else meta
    return isinstance(m, dict) and bool(m.get("peer_limit") or m.get("no_turn"))


def _codex_holds(meta: Any) -> bool:
    m = db.jload(meta, {}) if isinstance(meta, str) else meta
    if not (isinstance(m, dict) and m.get("codex_run")):
        return False
    cx = _module("codex")
    fn = getattr(cx, "held_by_run", None) if cx is not None else None
    if not callable(fn):
        return False
    try:
        return bool(fn(m))
    except Exception:
        return False


def recover(*, free_claims: bool = True, skip_chats: Any = (), skip_tasks: Any = ()) -> dict:
    global _RECOVERED
    skip_chats, skip_tasks = frozenset(skip_chats or ()), frozenset(skip_tasks or ())
    with _recover_lock:
        out = {"chats": 0, "tasks": 0, "requeued": 0}
        if free_claims:
            busy = db.q1("SELECT count(*) AS n FROM bot_chats WHERE busy_since IS NOT NULL")
            out["chats"] = int((busy or {}).get("n") or 0)
            db.x("UPDATE bot_chats SET busy_since=NULL WHERE busy_since IS NOT NULL")
        for tk in store.tasks(status=("running",), limit=100000):
            if tk["id"] in skip_tasks:
                continue
            meta = dict(tk.get("meta") or {}) if isinstance(tk.get("meta"), dict) else {}
            try:
                meta["resumed"] = int(meta.get("resumed") or 0) + 1
            except (TypeError, ValueError):
                meta["resumed"] = 1
            if store.claim_task(tk["id"], ("running",), "queued", meta=db.jdump(meta)):
                out["tasks"] += 1
        marks = ",".join("?" * len(store.INBOUND))
        chats = db.q(f"SELECT DISTINCT chat_id FROM bot_messages WHERE status='seen' AND role IN ({marks})",
                     store.INBOUND)
        for r in chats:
            cid = r["chat_id"]
            if cid in skip_chats:
                continue
            upto = last_final_id(cid)
            ids = [int(x["id"]) for x in db.q(
                f"SELECT id, meta FROM bot_messages WHERE chat_id=? AND status='seen' AND role IN ({marks}) AND id>? "
                "ORDER BY id", (cid, *store.INBOUND, upto))
                if not _never_input(x.get("meta")) and not _codex_holds(x.get("meta"))]
            if ids:
                store.requeue(ids)
                out["requeued"] += len(ids)
        _RECOVERED = True
        if out["tasks"] or out["requeued"]:
            log.warning("bot recovered after a restart: %s", out)
        return out


def recovered() -> bool:
    return _RECOVERED



def _member_waits(c: dict) -> bool:
    s = c.get("settings")
    if not (isinstance(s, dict) and s.get("held_free") in (True, 1)):
        return False
    return any(m.get("role") == "user" for m in store.queued(c["id"]))


def _wake_on_done(_f: Future) -> None:
    store.wake()


class BotLoop(threading.Thread):

    def __init__(self, *, inline_side: bool = False):
        super().__init__(daemon=True, name="bot-loop")
        self.stopping = threading.Event()
        self.inline_side = inline_side
        self.chat_pool = ThreadPoolExecutor(max_workers=CHAT_WORKERS, thread_name_prefix="bot-chat")
        self.task_pool = ThreadPoolExecutor(max_workers=TASK_WORKERS, thread_name_prefix="bot-task")
        self.side_pool = None if inline_side else ThreadPoolExecutor(max_workers=1, thread_name_prefix="bot-side")
        self.chat_futs: dict[str, Future] = {}
        self.task_futs: dict[str, Future] = {}
        self.side_futs: dict[str, Future] = {}
        self._last: dict[str, float] = {}
        self._beat_lock = threading.Lock()
        self._recover_tries = 0
        self._own_chats: set[str] = set()
        self._own_tasks: set[str] = set()

    @property
    def CHAT_POOL(self) -> ThreadPoolExecutor:
        return self.chat_pool

    @property
    def TASK_POOL(self) -> ThreadPoolExecutor:
        return self.task_pool


    def run(self) -> None:
        while not self.stopping.is_set() and not _shutting_down():
            self.beat()
            store.wait(BEAT_S if store.activated() else 30.0)
        self._shutdown_pools()

    def close(self, timeout: float = 2.0) -> None:
        """Stop beating and let go of the pools without waiting for a running turn (it ends on its own; a turn cut by the process exit is re-queued by the next process's recover())."""
        self.stopping.set()
        store.wake()
        self._shutdown_pools()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(timeout)

    def _shutdown_pools(self) -> None:
        for p in (self.chat_pool, self.task_pool, self.side_pool):
            if p is not None:
                try:
                    p.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass


    def beat(self, now: float | None = None) -> None:
        global BB_DIRTY
        if self.stopping.is_set():
            return
        try:
            now = float(now) if now is not None else time.time()
        except (TypeError, ValueError):
            now = time.time()
        if not self._beat_lock.acquire(blocking=False):
            return
        try:
            if not _RECOVERED:
                _guard("recover", recover, free_claims=self._recover_tries == 0,
                       skip_chats=frozenset(self._own_chats), skip_tasks=frozenset(self._own_tasks))
                self._recover_tries += 1
                if _RECOVERED:
                    self._own_chats.clear()
                    self._own_tasks.clear()
            if _shutting_down():
                return
            if not store.activated():
                return
            self._reap()
            cx = _module("codex")
            if cx is not None and callable(getattr(cx, "tick", None)):
                _guard("codex.tick", cx.tick, now)
            _guard("chats", self._submit_chats, now)
            _guard("tasks", self._submit_tasks, now)
            fire = _fn("jobs", "fire_due")
            if fire is not None:
                _guard("jobs.fire_due", fire, now)
            if self._due("review", now, REVIEW_EVERY_S):
                if self._side("jobs.review_due", "jobs", "review_due", now):
                    self._last["review"] = now
            if BB_DIRTY or self._due("bb", now, BB_EVERY_S):
                dirty, BB_DIRTY = BB_DIRTY, False
                if self._side("bb.scan", "bb", "scan", now):
                    self._last["bb"] = now
                elif dirty:
                    BB_DIRTY = True
            if self._due("push", now, PUSH_EVERY_S):
                if self._side("push.fanout", "push", "fanout", now):
                    self._last["push"] = now
            if self._due("prune", now, PRUNE_EVERY_S):
                if self._side_call("store.prune_events", store.prune_events):
                    self._last["prune"] = now
        except Exception:
            _note_error("beat")
        finally:
            self._beat_lock.release()

    def _due(self, key: str, now: float, every: float) -> bool:
        last = self._last.get(key)
        return last is None or now - last >= every or now < last

    def _side(self, name: str, module: str, fn_name: str, *args: Any) -> bool:
        """Schedule the slow pass `module.fn_name(*args)`; False when it is still running (skipped this time)."""
        fn = _fn(module, fn_name)
        if fn is None:
            return True
        return self._side_call(name, fn, *args)

    def _side_call(self, name: str, fn: Callable[..., Any], *args: Any) -> bool:
        if self.inline_side or self.side_pool is None:
            _guard(name, fn, *args)
            return True
        f = self.side_futs.get(name)
        if f is not None and not f.done():
            return False
        try:
            self.side_futs[name] = self.side_pool.submit(_guard, name, fn, *args)
        except RuntimeError:
            return False
        return True

    def _reap(self) -> None:
        for d in (self.chat_futs, self.task_futs, self.side_futs):
            for k in [k for k, f in d.items() if f.done()]:
                d.pop(k, None)


    def _submit_chats(self, now: float) -> None:
        run_turn = _fn("engine", "run_turn")
        if run_turn is None:
            return
        free = CHAT_WORKERS - len(self.chat_futs)
        if free <= 0:
            return
        ids = store.chats_with_queued()
        cx = _module("codex")
        if cx is not None:
            ids += [i for i in (_guard("codex.due_chats", cx.due_chats, now) or []) if i not in ids]
        if not ids:
            return
        rows = [c for c in (store.chat(i) for i in ids) if c]
        rows.sort(key=lambda c: (c.get("kind") != "main", c.get("last_msg_at") or 0))
        for c in rows:
            if free <= 0:
                break
            cid = c["id"]
            if cid in self.chat_futs or c.get("status") != "active":
                continue
            bs = c.get("busy_since")
            if bs and db.now() - float(bs) < store.BUSY_STALE_S:
                continue
            ra = c.get("resume_at")
            if ra and float(ra) > now and not _member_waits(c):
                continue
            turn = run_turn
            if cx is not None:
                if _guard("codex.busy", cx.busy, cid):
                    continue
                if _guard("codex.engine_of", cx.engine_of, c) == "codex":
                    turn = cx.run_turn
            try:
                f = self.chat_pool.submit(_run_chat, turn, cid)
            except RuntimeError:
                return
            if not _RECOVERED:
                self._own_chats.add(cid)
            self.chat_futs[cid] = f
            f.add_done_callback(_wake_on_done)
            free -= 1


    def _submit_tasks(self, now: float) -> None:
        run_task = _fn("engine", "run_task")
        nxt = _fn("tasks", "next_runnable")
        if run_task is None or nxt is None:
            return
        free = TASK_WORKERS - len(self.task_futs)
        if free <= 0:
            return
        items = list(nxt(limit=free + len(self.task_futs), now=now) or [])
        cx = _module("codex")
        if cx is not None:
            items += [t for t in (_guard("codex.next_tasks", cx.next_tasks, free + len(self.task_futs), now) or [])
                      if t not in items]
        for it in items:
            if free <= 0:
                break
            tid = it.get("id") if isinstance(it, dict) else it
            if not isinstance(tid, str) or not tid or tid in self.task_futs:
                continue
            if isinstance(it, dict) and it.get("status") == "paced" and float(it.get("resume_at") or 0) > now:
                continue
            fn = run_task
            if cx is not None and _guard("codex.owns_task", cx.owns_task, tid):
                fn = cx.run_task
            try:
                f = self.task_pool.submit(_run_task, fn, tid)
            except RuntimeError:
                return
            if not _RECOVERED:
                self._own_tasks.add(tid)
            self.task_futs[tid] = f
            f.add_done_callback(_wake_on_done)
            free -= 1


    def submitted_chats(self) -> set[str]:
        return {k for k, f in list(self.chat_futs.items()) if not f.done()}

    def submitted_tasks(self) -> set[str]:
        return {k for k, f in list(self.task_futs.items()) if not f.done()}

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """Wait until every submitted turn, task and side pass has finished; False on timeout."""
        end = time.time() + timeout
        for d in (self.chat_futs, self.task_futs, self.side_futs):
            for f in list(d.values()):
                left = end - time.time()
                if left <= 0:
                    return False
                try:
                    f.result(timeout=left)
                except Exception:
                    if not f.done():
                        return False
        return True

    def status(self) -> dict:
        return {"alive": self.is_alive(), "chats": sorted(self.submitted_chats()),
                "tasks": sorted(self.submitted_tasks()), "recovered": _RECOVERED}


def _run_chat(run_turn: Callable[[str], Any], chat_id: str) -> None:
    """One chat turn in a pool worker."""
    started = db.now()
    try:
        run_turn(chat_id)
    except Exception:
        _note_error("engine.run_turn")
        try:
            db.x("UPDATE bot_chats SET busy_since=NULL WHERE id=? AND busy_since>=?", (chat_id, started - 1))
        except Exception:
            pass


def _run_task(run_task: Callable[[str], Any], task_id: str) -> None:
    try:
        run_task(task_id)
    except Exception:
        _note_error("engine.run_task")
