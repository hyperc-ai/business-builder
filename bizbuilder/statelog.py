from __future__ import annotations

import collections
import functools
import json
import os
import sqlite3
import sys
import threading
import time
from typing import Any

from . import config, db

KEEP_DAYS = 90
WHY_MAX = 300
REF_MAX = 120
CHAIN = 3
FRAMES_MAX = 80
JOURNAL_BUSY_S = 1.0
CONN_WAIT_S = 1.0
STRIKES = 3
WINDOW_FAILS = 10
WINDOW_S = 60.0
SLOW_S = 2.0
STALL_S = 10.0
COOL_S = 300.0
COOL_MAX_S = 3600.0
PROBE_MAX_S = 60.0
SETTING_TTL_S = 30.0
COMPLAIN_EVERY_S = 600.0
HINT_FRESH_S = 2.0
PRUNE_SLICE = 5000
PRUNE_SLICES_MAX = 400
PRUNE_BUDGET_S = 5.0
UNKNOWN = "?"

DDL = (
    """CREATE TABLE IF NOT EXISTS state_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  business_id TEXT,
  object TEXT NOT NULL,
  object_id TEXT NOT NULL,
  from_state TEXT,
  to_state TEXT NOT NULL,
  prev_s REAL,
  why TEXT NOT NULL DEFAULT '',
  caller TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT '',
  thread TEXT NOT NULL DEFAULT '',
  refs TEXT
)""",
    "CREATE INDEX IF NOT EXISTS state_log_business ON state_log(business_id, id)",
    "CREATE INDEX IF NOT EXISTS state_log_object ON state_log(object, object_id, id)",
    "CREATE INDEX IF NOT EXISTS state_log_ts ON state_log(ts)",
)

STATES = {"businesses": {"stage": "stage", "status": "status"}, "runs": {"status": "run"}, "fits": {"status": "fit"},
          "menus": {"status": "menu"}, "trades": {"status": "portfolio"}}
OBJECTS = ("stage", "status", "run", "fit", "menu", "portfolio", "app",
           "step_hold",
           "browser_link",
           "process",
           "exit",
           "registration")
_READ = {
    "businesses": "id AS business_id, stage, status, CASE WHEN json_valid(meta) THEN "
                  "json_extract(meta, '$.status_at') END AS status_at",
    "runs": "business_id, status, kind, role, stage, created_at, started_at",
    "fits": "business_id, status, engine, model, attempt",
    "menus": 'business_id, status, seq, "trigger", fit_id, trade_id, run_id, created_at',
    "trades": "business_id, status, fit_id",
}
_DEFAULTS = {("businesses", "stage"): "define", ("businesses", "status"): "running"}
_WHY = {"status": ("status_reason",), "run": ("error", "signal_reason"), "fit": ("error_code", "canceled_by"),
        "menu": ("error", "note"), "portfolio": ("note",)}
_REFS = {"stage": ("status",), "status": ("stage",), "run": ("kind", "role", "stage", "signal"),
         "fit": ("engine", "model", "attempt"), "menu": ("seq", "trigger", "fit_id", "trade_id", "run_id"),
         "portfolio": ("fit_id",)}
_PKG = __name__.rsplit(".", 1)[0] + "."
_PLUMBING_MODULES = ("db", "statelog")
_PLUMBING = {("orchestrator", "set_status"), ("orchestrator", "set_stage"), ("codex_runner", "claim_run"),
             ("codex_runner", "claim"), ("menus", "move"), ("menus", "_move"), ("portfolio", "move")}
_OFF = ("0", "off", "false", "no")

_lock = threading.Lock()
_s: dict[str, Any] = {"written": 0, "dropped": 0, "failed": 0, "slow": 0, "state": "closed", "strikes": 0,
                      "open_until": 0.0, "cool_s": COOL_S, "opened": 0, "probe": None, "probe_at": 0.0,
                      "last_error": "",
                      "last_error_at": 0.0, "complained_at": 0.0, "setting": True, "setting_at": 0.0}
_recent: collections.deque = collections.deque(maxlen=WINDOW_FAILS)
_conn_lock = threading.Lock()
_c: dict[str, Any] = {"conn": None, "path": "", "ino": None, "made": False}
_notes = threading.local()



def _print(text: str) -> None:
    try:
        print(f"[statelog] {text}", file=sys.stderr, flush=True)
    except Exception:
        pass


def _complain(text: str) -> None:
    """One line on stderr, COMPLAIN_EVERY_S apart at most, printed by a thread of its own (a caller may hold the app's write lock: a stderr that blocks must not hold it up)."""
    try:
        now = time.monotonic()
        with _lock:
            if _s["complained_at"] and now - _s["complained_at"] < COMPLAIN_EVERY_S:
                return
            _s["complained_at"] = now
        threading.Thread(target=_print, args=(text,), daemon=True, name="statelog-says").start()
    except Exception:
        pass


def _strike(what: str, err: Any, *, stalled: bool = False, slow: bool = False) -> None:
    """A failure (or a slow write): counted, and STRIKES in a row, WINDOW_FAILS within WINDOW_S, one stalled write or a failed probe open the breaker."""
    try:
        said = f"{what}: {type(err).__name__}: {err}" if isinstance(err, BaseException) else f"{what}: {err}"
        now = time.monotonic()
        opened = 0.0
        with _lock:
            _s["slow" if slow else "failed"] += 1
            _s["last_error"], _s["last_error_at"] = said[:300], time.time()
            if _s["state"] == "open" and now < float(_s["open_until"]):
                return
            _recent.append(now)
            _s["strikes"] += 1
            burst = len(_recent) >= WINDOW_FAILS and now - _recent[0] <= WINDOW_S
            if stalled or burst or _s["state"] == "half" or _s["strikes"] >= STRIKES:
                opened = float(_s["cool_s"])
                _s.update(state="open", open_until=now + opened, cool_s=min(COOL_MAX_S, opened * 2), strikes=0,
                          probe=None, opened=_s["opened"] + 1)
                _recent.clear()
        if opened:
            _complain(f"the state journal stopped recording for {int(opened)} s ({said[:200]}) — the app works on; "
                      "only the journal's rows of that time are missing")
        else:
            _complain(f"a state journal row was not recorded ({said[:200]})")
    except Exception:
        pass


def _fine() -> None:
    """A row was written in good time: the count of failures in a row starts again — and the probe's row closes the breaker, as new."""
    with _lock:
        if _s["state"] == "closed":
            _s["strikes"] = 0
        elif _s["state"] == "half" and _s["probe"] == threading.get_ident():
            _s.update(state="closed", strikes=0, probe=None, cool_s=COOL_S)
            _recent.clear()


def _admit() -> bool:
    """May this row be written now?"""
    now = time.monotonic()
    with _lock:
        if _s["state"] == "closed":
            return True
        if _s["state"] == "open" and now < float(_s["open_until"]):
            return False
        if _s["state"] == "half" and now - float(_s["probe_at"] or 0) < PROBE_MAX_S:
            return False
        _s.update(state="half", probe=threading.get_ident(), probe_at=now)
        return True


def _unprobe() -> None:
    """The probe could not even try (the journal's connection was busy): the next row is the probe."""
    with _lock:
        if _s["state"] == "half" and _s["probe"] == threading.get_ident():
            _s.update(state="open", open_until=0.0, probe=None)


def _waiting() -> bool:
    """The breaker is open and its wait not over: nothing is read or written."""
    return _s["state"] == "open" and time.monotonic() < float(_s["open_until"] or 0)


def _guard(default: Any = None):
    """The public functions' wrapper: whatever the journal raises ends here, as a strike, and the caller gets `default`."""
    def deco(fn):
        @functools.wraps(fn)
        def inner(*a: Any, **k: Any):
            try:
                return fn(*a, **k)
            except Exception as e:
                _strike(fn.__name__, e)
                return default
        return inner
    return deco


def _env_on() -> bool:
    return (os.environ.get("HCB_STATE_LOG") or "").strip().lower() not in _OFF


def _setting_on() -> bool:
    """The `state_log` setting, read SETTING_TTL_S apart at most; a read that fails keeps the last answer."""
    now = time.monotonic()
    if _s["setting_at"] and now - _s["setting_at"] < SETTING_TTL_S:
        return bool(_s["setting"])
    _s["setting_at"] = now
    try:
        v = db.get_setting("state_log", True)
        _s["setting"] = not (v is False or v == 0 or str(v).strip().lower() in _OFF)
    except Exception:
        pass
    return bool(_s["setting"])


def active() -> bool:
    """The journal records now: switched on, and its breaker not waiting."""
    try:
        return _env_on() and _setting_on() and not _waiting()
    except Exception:
        return False



def _close() -> None:
    """(_conn_lock held) The journal's connection, closed: the next row opens a new one."""
    c = _c["conn"]
    _c.update(conn=None, made=False)
    try:
        if c is not None:
            c.close()
    except Exception:
        pass


def _inode(path: str) -> Any:
    try:
        return os.stat(path).st_ino
    except OSError:
        return None


def _connection(make: bool = True) -> sqlite3.Connection:
    path = str(config.DB_PATH)
    if _c["conn"] is not None and (_c["path"] != path or _c["ino"] != _inode(path)):
        _close()
    if _c["conn"] is None:
        c = sqlite3.connect(path, timeout=JOURNAL_BUSY_S, check_same_thread=False, isolation_level=None)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
        except Exception:
            c.close()
            raise
        _c.update(conn=c, path=path, ino=_inode(path), made=False)
    if make and not _c["made"]:
        for stmt in DDL:
            _c["conn"].execute(stmt)
        _c["made"] = True
    return _c["conn"]


def _gone(e: BaseException) -> bool:
    return isinstance(e, sqlite3.OperationalError) and "no such table" in str(e).lower()



def _clean(text: Any, n: int = WHY_MAX) -> str:
    """A reason as it may be kept: one line's worth, cut, and never a cart or checkout link nor a cloud browser's key or address (events' mask — a text it cannot mask is not kept at all)."""
    s = " ".join(str(text if text is not None else "").split())
    if not s:
        return ""
    if "://" in s or "bu_" in s or "browser-use.com" in s:
        try:
            from . import events
            s = events._no_cart_links(s)
        except Exception:
            return ""
    return s if len(s) <= n else s[:n - 1] + "…"


def _where() -> tuple[str, str]:
    chain: list[str] = []
    origin = outside = ""
    f = sys._getframe(1)
    for _ in range(FRAMES_MAX):
        if f is None:
            break
        code = f.f_code
        mod = str(f.f_globals.get("__name__") or "")
        name = getattr(code, "co_qualname", None) or code.co_name
        if mod.startswith(_PKG):
            short = mod[len(_PKG):]
            if short not in _PLUMBING_MODULES and (short, code.co_name) not in _PLUMBING:
                if len(chain) < CHAIN:
                    chain.append(f"{short}.{name}:{f.f_lineno}")
                origin = f"{short}.{name}"
        elif not chain and not outside:
            outside = f"{mod}.{name}:{f.f_lineno}"
        f = f.f_back
    if not chain and outside:
        return outside[:300], outside.rsplit(":", 1)[0][:200]
    return " < ".join(chain)[:300], origin[:200]


class note:

    def __init__(self, obj: str, why: str = "", since: Any = None, **refs: Any):
        self.obj, self.why, self.since, self.refs, self._in = obj, why, since, refs, False

    def __enter__(self) -> "note":
        try:
            stack = getattr(_notes, "stack", None)
            if stack is None:
                stack = _notes.stack = []
            stack.append(self)
            self._in = True
        except Exception:
            self._in = False
        return self

    def __exit__(self, *exc: Any) -> bool:
        try:
            if self._in:
                _notes.stack.remove(self)
        except Exception:
            pass
        return False


def _noted(obj: str) -> tuple[str, dict, Any]:
    why, refs, since = "", {}, None
    for n in getattr(_notes, "stack", None) or ():
        if n.obj == obj:
            why = n.why or why
            since = n.since if n.since is not None else since
            refs.update(n.refs)
    return why, refs, since


def _store(c: sqlite3.Connection, now: float, business_id: Any, obj: str, obj_id: str, frm: Any, to: str,
           since: Any, why: str, caller: str, origin: str, refs: dict) -> None:
    """(_conn_lock held) The row, with how long the object had been in the state it leaves: since the journal's last row of it — or, while there is none (an object older than the journal), since `since`."""
    prev_s = None
    if frm is not None:
        last = c.execute("SELECT ts FROM state_log WHERE object=? AND object_id=? ORDER BY id DESC LIMIT 1",
                         (obj, obj_id)).fetchone()
        try:
            if last:
                prev_s = max(0.0, round(now - float(last[0]), 3))
            elif since and now - float(since) >= HINT_FRESH_S:
                prev_s = round(now - float(since), 3)
        except (TypeError, ValueError):
            prev_s = None
    kept = {k: (v if isinstance(v, (int, float, bool)) else _clean(v, REF_MAX)) for k, v in refs.items()
            if v is not None and v != ""}
    c.execute("INSERT INTO state_log(ts, business_id, object, object_id, from_state, to_state, prev_s, why, caller, "
              "origin, thread, refs) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (now, business_id, obj, obj_id, frm, to, prev_s, why, caller, origin,
               str(threading.current_thread().name or "")[:80], json.dumps(kept, default=str) if kept else None))


def _dropped() -> None:
    with _lock:
        _s["dropped"] += 1


def _put(obj: str, obj_id: Any, frm: Any, to: Any, *, business_id: Any = None, why: Any = "",
         refs: dict | None = None, since: Any = None) -> bool:
    """One row."""
    if not _env_on() or not _setting_on():
        return False
    if not _admit():
        _dropped()
        return False
    now = time.time()
    caller, origin = _where()
    nwhy, nrefs, nsince = _noted(obj)
    row = (now, None if business_id is None else str(business_id), obj, str(obj_id),
           None if frm is None else str(frm), str(to), nsince if nsince is not None else since,
           _clean(why or nwhy), caller, origin, {**(refs or {}), **nrefs})
    if not _conn_lock.acquire(timeout=CONN_WAIT_S):
        _dropped()
        _unprobe()
        return False
    try:
        t0 = time.monotonic()
        try:
            try:
                _store(_connection(), *row)
            except sqlite3.OperationalError as e:
                if not _gone(e):
                    raise
                _c["made"] = False
                _store(_connection(), *row)
        except sqlite3.Error:
            _close()
            raise
        took = time.monotonic() - t0
    finally:
        _conn_lock.release()
    with _lock:
        _s["written"] += 1
    if took > SLOW_S:
        _strike("slow write", f"{took:.1f} s", stalled=took >= STALL_S, slow=True)
    else:
        _fine()
    return True


def _since(obj: str, frm: Any, row: dict) -> Any:
    """Since when the row had been in `frm`, when its own columns say so exactly (used only while the journal has no earlier row of it: an object older than the journal)."""
    if obj == "status":
        return row.get("status_at")
    if obj == "run":
        return row.get("created_at") if frm == "queued" else row.get("started_at") if frm == "running" else None
    if obj == "menu":
        return row.get("created_at") if frm == "assembling" else None
    return None


def _row_moved(table: str, row_id: Any, row: dict, col: str, to: Any, fields: dict | None) -> None:
    obj = STATES[table][col]
    merged = {**row, **(fields or {})}
    frm = row.get(col)
    _put(obj, row_id, UNKNOWN if frm is None else frm, to,
         business_id=row_id if table == "businesses" else row.get("business_id"),
         why=" · ".join(str(merged[k]) for k in _WHY.get(obj, ()) if (fields or {}).get(k)),
         refs={k: merged.get(k) for k in _REFS.get(obj, ())}, since=_since(obj, frm, row))



@_guard(None)
def peek(table: str, row_id: Any) -> dict | None:
    """A watched row as it is now, for moved() after a write that may change its state."""
    sel = _READ.get(table)
    if not sel or not _env_on() or not _setting_on():
        return None
    if _waiting():
        return {"table": table, "id": row_id, "row": None, "skipped": True}
    return {"table": table, "id": row_id, "row": db.q1(f"SELECT {sel} FROM {table} WHERE id=?", (row_id,))}


@_guard(None)
def moved(seen: dict | None, to: Any, fields: dict | None = None) -> None:
    """After a claim that won: the row peek() saw is now in `to` (`fields`: what the same write set)."""
    if not isinstance(seen, dict) or to is None:
        return
    if seen.get("skipped"):
        _dropped()
        return
    row = seen.get("row")
    if not row or row.get("status") == to:
        return
    _row_moved(seen["table"], seen["id"], row, "status", to, fields)


@_guard(None)
def before_update(table: str, row_id: Any, fields: dict) -> dict | None:
    """db.update's hook, before its write: the row, when the write names one of its state columns."""
    cols = STATES.get(table)
    if not cols or not any(c in fields for c in cols):
        return None
    return peek(table, row_id)


@_guard(None)
def after_update(seen: dict | None, fields: dict) -> None:
    """db.update's hook, after its write: one row per state column the write changed."""
    if not isinstance(seen, dict):
        return
    if seen.get("skipped"):
        _dropped()
        return
    row = seen.get("row")
    if not row:
        return
    for col in STATES[seen["table"]]:
        to = fields.get(col)
        if to is not None and to != row.get(col):
            _row_moved(seen["table"], seen["id"], row, col, to, fields)


@_guard(None)
def inserted(table: str, row: dict, rowid: Any = None) -> None:
    """db.insert's hook: a watched row was created in its first state."""
    cols = STATES.get(table)
    if not cols:
        return
    row_id = row.get("id") if row.get("id") is not None else rowid
    for col, obj in cols.items():
        to = row.get(col) if row.get(col) is not None else _DEFAULTS.get((table, col))
        if to is None or row_id is None:
            continue
        _put(obj, row_id, None, to, business_id=row_id if table == "businesses" else row.get("business_id"),
             refs={k: row.get(k) for k in _REFS.get(obj, ())})


@_guard(None)
def record(obj: str, obj_id: Any, frm: Any, to: Any, *, business_id: Any = None, why: Any = "",
           refs: dict | None = None, since: Any = None, same: bool = False) -> None:
    if to is None or (frm == to and not same):
        return
    _put(obj, obj_id, frm, to, business_id=business_id, why=why, refs=refs, since=since)



def _view(r: dict) -> dict:
    return {"id": r["id"], "ts": r["ts"], "business_id": r["business_id"], "object": r["object"],
            "object_id": r["object_id"], "from": r["from_state"], "to": r["to_state"], "prev_s": r["prev_s"],
            "why": r["why"], "caller": r["caller"], "origin": r["origin"], "thread": r["thread"],
            "refs": db.jload(r["refs"], {}) or {}}


def rows(business_id: str | None = None, *, limit: int = 200, before: int | None = None,
         objects: tuple | list | None = None, object_id: str | None = None) -> list[dict]:
    """The journal's rows, newest first: of one business (None: the install's), of some objects, of one object, older than row `before`."""
    try:
        sql, args = "SELECT * FROM state_log WHERE 1=1", []
        if business_id is not None:
            sql += " AND business_id=?"
            args.append(str(business_id))
        objs = [o for o in (objects or ()) if o in OBJECTS]
        if objects and not objs:
            return []
        if objs:
            sql += f" AND object IN ({','.join('?' * len(objs))})"
            args += objs
        if object_id is not None:
            sql += " AND object_id=?"
            args.append(str(object_id))
        if before:
            sql += " AND id<?"
            args.append(int(before))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit or 200), 1000)))
        return [_view(r) for r in db.q(sql, args)]
    except Exception as e:
        if not _gone(e):
            _complain(f"the state journal could not be read ({type(e).__name__}: {e})")
        return []


def health() -> dict:
    """How the journal is doing: on or off and why, its breaker, rows written, dropped (not tried: the breaker, a busy connection — about, for moves while the breaker waits), failed and slow, the last error."""
    try:
        with _lock:
            s = dict(_s)
        left = max(0.0, float(s["open_until"] or 0) - time.monotonic()) if s["state"] == "open" else 0.0
        env = _env_on()
        return {"on": bool(env and s["setting"] and s["state"] == "closed"),
                "off_by": None if env and s["setting"] else ("HCB_STATE_LOG" if not env else "the state_log setting"),
                "breaker": s["state"], "breaker_open_s": round(left) if left else 0, "breaker_opened": s["opened"],
                "written": s["written"], "dropped": s["dropped"], "failed": s["failed"], "slow": s["slow"],
                "last_error": s["last_error"] or None, "last_error_at": s["last_error_at"] or None}
    except Exception as e:
        return {"on": False, "off_by": None, "last_error": f"{type(e).__name__}: {e}"}


def diagnostics(business_id: str | None = None, n: int = 40) -> dict:
    """What a support ticket's diagnostics carry: the journal's health and a business's newest rows, short."""
    try:
        recent = [{"ts": r["ts"], "object": r["object"], "id": r["object_id"], "from": r["from"], "to": r["to"],
                   "prev_s": r["prev_s"], "why": (r["why"] or "")[:160], "caller": r["caller"], "origin": r["origin"]}
                  for r in rows(business_id, limit=n)] if business_id else []
        return {"health": health(), "recent": recent}
    except Exception as e:
        return {"health": {"on": False, "last_error": f"{type(e).__name__}: {e}"}, "recent": []}


def _keep_days(v: Any = None) -> float:
    """How many days the journal keeps: the argument, else the setting state_log_keep_days — a number of at least one day; anything else (a switch, a word, nothing) is KEEP_DAYS."""
    if v is None:
        try:
            v = db.get_setting("state_log_keep_days", KEEP_DAYS)
        except Exception:
            v = KEEP_DAYS
    if isinstance(v, bool) or v is None:
        return float(KEEP_DAYS)
    try:
        days = float(v)
    except (TypeError, ValueError):
        return float(KEEP_DAYS)
    return days if days >= 1 else float(KEEP_DAYS)


@_guard(0)
def prune(now: float | None = None, keep_days: float | None = None) -> int:
    """Rows older than the journal keeps, deleted in slices through its own connection, for PRUNE_BUDGET_S at most (the rest at the next pass)."""
    if _waiting():
        return 0
    cut = (now or time.time()) - _keep_days(keep_days) * 86400
    n, t0 = 0, time.monotonic()
    for _ in range(PRUNE_SLICES_MAX):
        if time.monotonic() - t0 > PRUNE_BUDGET_S or not _conn_lock.acquire(timeout=CONN_WAIT_S):
            break
        try:
            try:
                got = _connection(make=False).execute(
                    "DELETE FROM state_log WHERE id IN (SELECT id FROM state_log WHERE ts<? LIMIT ?)",
                    (cut, PRUNE_SLICE)).rowcount
            except sqlite3.Error as e:
                _close()
                if _gone(e):
                    return n
                raise
        finally:
            _conn_lock.release()
        if not got or got < 0:
            break
        n += got
    return n


def make_router():
    from fastapi import APIRouter, HTTPException

    router = APIRouter()

    @router.get("/api/businesses/{bid}/state-log")
    def get_state_log(bid: str, limit: int = 200, before: int | None = None, object: str = "",
                      object_id: str | None = None):
        if not db.business(bid):
            raise HTTPException(404, "unknown business")
        objs = [o.strip() for o in object.split(",") if o.strip()]
        return {"rows": rows(bid, limit=limit, before=before, objects=objs, object_id=object_id), "health": health()}

    return router
