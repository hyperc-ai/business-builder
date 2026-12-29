"""SQLite state: businesses, robot runs and their event streams, tasks (questions + checklist), fits, trades/positions, monitors, collectors, usage, notifications, settings and the encrypted vault."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
import uuid
from typing import Any, Iterable

from . import config, heap

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS businesses (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  market_id TEXT NOT NULL,
  door TEXT NOT NULL DEFAULT 'new',
  stage TEXT NOT NULL DEFAULT 'define',
  status TEXT NOT NULL DEFAULT 'running',
  status_reason TEXT NOT NULL DEFAULT '',
  folder TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  params TEXT NOT NULL DEFAULT '{}',
  autopilot INTEGER NOT NULL DEFAULT 0,
  auto_cadence INTEGER NOT NULL DEFAULT 0,
  cadence TEXT NOT NULL DEFAULT '',
  recommended_cadence TEXT NOT NULL DEFAULT '',
  cadence_reason TEXT NOT NULL DEFAULT '',
  status_refresh_hours REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  next_cycle_at REAL,
  last_status_at REAL,
  started INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}'
);


CREATE INDEX IF NOT EXISTS businesses_market ON businesses(market_id);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  business_id TEXT,
  kind TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  status TEXT NOT NULL,
  stage TEXT NOT NULL DEFAULT '',
  thread_id TEXT,
  parent_run TEXT,
  prompt TEXT NOT NULL DEFAULT '',
  pid INTEGER,
  model TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  started_at REAL,
  ended_at REAL,
  last_event_at REAL,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_cached INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,
  signal TEXT,
  signal_reason TEXT,
  summary TEXT,
  error TEXT,
  closed INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS runs_business ON runs(business_id, created_at);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT,
  business_id TEXT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  data TEXT
);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS events_business ON events(business_id, id);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT,
  list TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  links TEXT NOT NULL DEFAULT '[]',
  options TEXT NOT NULL DEFAULT '[]',
  owner TEXT NOT NULL DEFAULT 'user',
  category TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  answer TEXT,
  answer_seen INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL DEFAULT 'agent',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_business ON tasks(business_id, list, status);

CREATE TABLE IF NOT EXISTS data_status (
  business_id TEXT PRIMARY KEY,
  reported TEXT,
  reported_at REAL,
  measured TEXT,
  measured_at REAL,
  last_error TEXT
);

CREATE TABLE IF NOT EXISTS fits (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  engine TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  phase TEXT,
  submitted_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  request TEXT,
  progress TEXT,
  result TEXT,
  feedback TEXT,
  error_code TEXT,
  attempt INTEGER NOT NULL DEFAULT 1,
  diagnosis_side TEXT,
  diagnosis TEXT,
  run_id TEXT
);
CREATE INDEX IF NOT EXISTS fits_business ON fits(business_id, submitted_at);

CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  fit_id TEXT,
  status TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  lines TEXT NOT NULL DEFAULT '[]',
  capital REAL,
  expected_profit REAL,
  realized_pnl REAL,
  cart_url TEXT,
  checkout_url TEXT,
  note TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  committed_at REAL,
  settled_at REAL,
  meta TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS positions (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  trade_id INTEGER,
  market_ref TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',
  qty REAL,
  cost_basis REAL,
  pnl_so_far REAL,
  realized_pnl REAL,
  opened_at TEXT,
  settles_at TEXT,
  detail TEXT NOT NULL DEFAULT '{}',
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS monitors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  every_minutes REAL NOT NULL,
  script TEXT,
  prompt TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  next_at REAL,
  last_at REAL,
  last_exit INTEGER,
  last_output TEXT,
  created_at REAL NOT NULL,
  UNIQUE(business_id, name)
);

CREATE TABLE IF NOT EXISTS collectors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  name TEXT NOT NULL,
  command TEXT NOT NULL,
  every_minutes REAL NOT NULL,
  timeout_s INTEGER NOT NULL DEFAULT 900,
  status TEXT NOT NULL DEFAULT 'active',
  next_at REAL,
  last_at REAL,
  last_exit INTEGER,
  last_output TEXT,
  failures INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  UNIQUE(business_id, name)
);

CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  business_id TEXT,
  run_id TEXT,
  source TEXT NOT NULL,
  model TEXT NOT NULL,
  tokens_in INTEGER NOT NULL,
  tokens_cached INTEGER NOT NULL,
  tokens_out INTEGER NOT NULL,
  cost_usd REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_ts ON usage(ts);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  business_id TEXT,
  level TEXT NOT NULL,
  text TEXT NOT NULL,
  read INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS vault (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL DEFAULT 'login',
  username TEXT NOT NULL DEFAULT '',
  secret BLOB,
  url TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  scope TEXT NOT NULL DEFAULT '*',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  last_used_at REAL
);
CREATE TABLE IF NOT EXISTS vault_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  name TEXT NOT NULL,
  action TEXT NOT NULL,
  business_id TEXT,
  run_id TEXT
);

CREATE TABLE IF NOT EXISTS screenshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  business_id TEXT,
  run_id TEXT,
  url TEXT,
  title TEXT,
  path TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS byom_markets (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  short TEXT NOT NULL DEFAULT '',
  long TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  submission_id TEXT,
  submission_status TEXT
);
"""

_local = threading.local()
_write_lock = threading.RLock()
_conns: dict[int, tuple[threading.Thread, sqlite3.Connection]] = {}
_conns_lock = threading.Lock()


PAGE_CACHE_KB = 512
STATEMENTS = 32


def _close_ended() -> None:
    with _conns_lock:
        ended = [(k, c) for k, (t, c) in _conns.items() if not t.is_alive()]
        for k, _ in ended:
            del _conns[k]
    for _, c in ended:
        try:
            c.close()
        except Exception:
            pass


def connect() -> sqlite3.Connection:
    conn = getattr(_local, "conn", None)
    if conn is None:
        _close_ended()
        conn = sqlite3.connect(str(config.DB_PATH), timeout=30, check_same_thread=False, cached_statements=STATEMENTS)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA cache_size=-{PAGE_CACHE_KB}")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
        with _conns_lock:
            _conns[id(conn)] = (threading.current_thread(), conn)
    return conn


heap.at_trim(_close_ended)


_extra_schema: list[str] = []
_extra_columns: list[tuple[str, str, str]] = []
_post_schema: list[str] = []
_inited = False


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if cols and column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def register_schema(sql: str) -> None:
    """CREATE TABLE/INDEX IF NOT EXISTS statements of a feature module."""
    _extra_schema.append(sql)
    if _inited:
        with _write_lock:
            connect().executescript(sql)
            connect().commit()


def ensure_column(table: str, column: str, decl: str) -> None:
    _extra_columns.append((table, column, decl))
    if _inited:
        with _write_lock:
            _add_column(connect(), table, column, decl)
            connect().commit()


def register_post_schema(sql: str) -> None:
    """Statements that need the added columns, e.g. an index on one: init() applies them after ensure_column (an existing database gets its new columns first)."""
    _post_schema.append(sql)
    if _inited:
        with _write_lock:
            connect().executescript(sql)
            connect().commit()


def init() -> None:
    global _inited
    with _write_lock:
        conn = connect()
        conn.executescript(SCHEMA)
        for sql in _extra_schema:
            conn.executescript(sql)
        for t, c, d in _extra_columns:
            _add_column(conn, t, c, d)
        for sql in _post_schema:
            conn.executescript(sql)
        conn.commit()
    _inited = True


def now() -> float:
    return time.time()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class _Reads:
    """What one_read keeps: each read's rows, until this thread's connection writes."""

    def __init__(self) -> None:
        self.kept: dict[tuple, list] = {}
        self.changes = -1

    def _now(self) -> sqlite3.Connection:
        conn = connect()
        if conn.total_changes != self.changes:
            self.kept.clear()
            self.changes = conn.total_changes
        return conn

    def ahead(self, sql: str, column: str, values: list, args: tuple, one: bool) -> None:
        conn, got = self._now(), {v: [] for v in values}
        for r in conn.execute(sql.replace(f"{column}=?", f"{column} IN ({','.join('?' * len(values))})", 1), (*values, *args)):
            got.setdefault(r[column], []).append(r)
        for v, rows in got.items():
            a = (v, *args)
            self.kept[(one, sql, a, tuple(map(type, a)))] = rows[:1] if one else rows

    def rows(self, sql: str, args: tuple, one: bool) -> list:
        conn = self._now()
        key = (one, sql, args, tuple(map(type, args)))
        if key not in self.kept:
            cur = conn.execute(sql, args)
            self.kept[key] = [r for r in (cur.fetchone(),) if r is not None] if one else cur.fetchall()
        return self.kept[key]


@contextlib.contextmanager
def one_read():
    if getattr(_local, "reads", None) is not None:
        yield
        return
    _local.reads = _Reads()
    try:
        yield
    finally:
        _local.reads = None


def read_ahead(sql: str, column: str, values: Iterable[Any], args: Iterable[Any] = (), *, one: bool = False) -> None:
    """Inside one_read: what `sql` answers for each of `values`, read with one statement; the code that asks for them one by one (q, or q1 with `one`) stays as it is."""
    reads, todo = getattr(_local, "reads", None), list(dict.fromkeys(v for v in values if v is not None))
    for i in range(0, len(todo) if reads is not None else 0, 500):
        reads.ahead(sql, column, todo[i:i + 500], tuple(args), one)


def q(sql: str, args: Iterable[Any] = ()) -> list[dict]:
    reads = getattr(_local, "reads", None)
    if reads is not None:
        return [dict(r) for r in reads.rows(sql, tuple(args), False)]
    return [dict(r) for r in connect().execute(sql, tuple(args)).fetchall()]


def q1(sql: str, args: Iterable[Any] = ()) -> dict | None:
    reads = getattr(_local, "reads", None)
    if reads is not None:
        return next((dict(r) for r in reads.rows(sql, tuple(args), True)), None)
    r = connect().execute(sql, tuple(args)).fetchone()
    return dict(r) if r else None


def x(sql: str, args: Iterable[Any] = ()) -> int:
    """Execute a write; returns lastrowid."""
    with _write_lock:
        conn = connect()
        cur = conn.execute(sql, tuple(args))
        conn.commit()
        return cur.lastrowid


_JOURNALED = ("businesses", "runs", "fits", "menus", "trades")
_journal_mod: Any = None


def _journal() -> Any:
    global _journal_mod
    if _journal_mod is None:
        try:
            from . import statelog
            _journal_mod = statelog
        except Exception as e:
            _journal_mod = False
            try:
                import sys
                print(f"[statelog] the state journal could not be loaded ({type(e).__name__}: {e}) — the app works "
                      "on without it", file=sys.stderr, flush=True)
            except Exception:
                pass
    return _journal_mod or None


def _journal_before(table: str, key: str, key_value: Any, fields: dict) -> Any:
    """The row as it is before an update that names one of its state columns (None: nothing to journal)."""
    try:
        j = _journal() if key == "id" else None
        return j.before_update(table, key_value, fields) if j else None
    except Exception:
        return None


def _journal_after(seen: Any, fields: dict) -> None:
    try:
        j = _journal()
        if j:
            j.after_update(seen, fields)
    except Exception:
        pass


def _journal_inserted(table: str, row: dict, rowid: Any) -> None:
    try:
        j = _journal()
        if j:
            j.inserted(table, row, rowid)
    except Exception:
        pass



def journal_peek(table: str, row_id: Any) -> Any:
    try:
        j = _journal()
        return j.peek(table, row_id) if j else None
    except Exception:
        return None


def journal_moved(seen: Any, to: Any, fields: dict | None = None) -> None:
    if seen is None:
        return
    try:
        j = _journal()
        if j:
            j.moved(seen, to, fields)
    except Exception:
        pass


def journal_record(obj: str, obj_id: Any, frm: Any, to: Any, **kw: Any) -> None:
    """A row by a writer that knows both states itself (statelog.record)."""
    try:
        j = _journal()
        if j:
            j.record(obj, obj_id, frm, to, **kw)
    except Exception:
        pass


def journal_note(obj: str, why: str = "", **refs: Any) -> Any:
    try:
        j = _journal()
        if j:
            return j.note(obj, why, **refs)
    except Exception:
        pass
    import contextlib
    return contextlib.nullcontext()


def insert(table: str, row: dict) -> int:
    cols = ",".join(row)
    marks = ",".join("?" for _ in row)
    rowid = x(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(row.values()))
    if table in _JOURNALED:
        _journal_inserted(table, row, rowid)
    return rowid


def update(table: str, key: str, key_value: Any, fields: dict) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    seen = _journal_before(table, key, key_value, fields) if table in _JOURNALED else None
    x(f"UPDATE {table} SET {sets} WHERE {key}=?", [*fields.values(), key_value])
    if seen is not None:
        _journal_after(seen, fields)


def jload(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


def jdump(v: Any) -> str:
    return json.dumps(v, default=str)



def get_setting(key: str, default: Any = None) -> Any:
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    if row is None:
        return config.DEFAULT_SETTINGS.get(key, default)
    return jload(row["value"], default)


def set_setting(key: str, value: Any) -> None:
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, jdump(value)))


def all_settings() -> dict:
    out = dict(config.DEFAULT_SETTINGS)
    for r in q("SELECT key, value FROM settings"):
        out[r["key"]] = jload(r["value"])
    return out



def business(bid: str) -> dict | None:
    b = q1("SELECT * FROM businesses WHERE id=?", (bid,))
    if b:
        b["params"] = jload(b["params"], {})
        b["meta"] = jload(b["meta"], {})
    return b


def businesses(include_archived: bool = False) -> list[dict]:
    rows = q("SELECT * FROM businesses " + ("" if include_archived else "WHERE status!='archived' ")
             + "ORDER BY created_at")
    for b in rows:
        b["params"] = jload(b["params"], {})
        b["meta"] = jload(b["meta"], {})
    return rows


def _status_changes(bid: str, status: Any) -> bool:
    """This write gives the business another status than it has (False when that cannot be read: no stamp then)."""
    try:
        row = q1("SELECT status FROM businesses WHERE id=?", (bid,))
        return bool(row) and row["status"] != status
    except Exception:
        return False


def _stamp_status_at(bid: str, ts: float) -> None:
    try:
        merge_meta(bid, status_at=ts)
    except Exception:
        pass


def update_business(bid: str, **fields: Any) -> None:
    """The one way a business's row is written."""
    for k in ("params", "meta"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = jdump(fields[k])
    fields["updated_at"] = now()
    changes = "status" in fields and _status_changes(bid, fields["status"])
    update("businesses", "id", bid, fields)
    if changes:
        _stamp_status_at(bid, fields["updated_at"])


def merge_meta(bid: str, **kv: Any) -> dict:
    with _write_lock:
        b = business(bid) or {}
        meta = dict(b.get("meta") or {})
        meta.update(kv)
        update_business(bid, meta=meta)
        return meta


def notify(business_id: str | None, level: str, text: str, *, task_id: int | None = None) -> None:
    """A notification for the member's bell."""
    if "://" in (text or ""):
        from . import sizing
        text = sizing.mask_cart_links(text)
    row = {"ts": now(), "business_id": business_id, "level": level, "text": text}
    if task_id is not None:
        try:
            insert("notifications", {**row, "task_id": int(task_id)})
            return
        except sqlite3.OperationalError:
            pass
    insert("notifications", row)
