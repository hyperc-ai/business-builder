from __future__ import annotations

from . import db

db.register_schema("""
CREATE TABLE IF NOT EXISTS menus (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  status TEXT NOT NULL,

  phase TEXT NOT NULL DEFAULT 'fetch',
  trigger TEXT NOT NULL DEFAULT '',
  trigger_label TEXT NOT NULL DEFAULT '',
  folder TEXT NOT NULL DEFAULT '',
  phases TEXT NOT NULL DEFAULT '{}',
  counts TEXT NOT NULL DEFAULT '{}',
  excluded TEXT NOT NULL DEFAULT '[]',
  instructions TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  steps_back INTEGER NOT NULL DEFAULT 0,
  run_id TEXT,
  fit_id TEXT,
  trade_id INTEGER,
  data_version INTEGER,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ready_at REAL,
  closed_at REAL,
  expires_at REAL,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS menus_seq ON menus(business_id, seq);
CREATE INDEX IF NOT EXISTS menus_status ON menus(status);

CREATE UNIQUE INDEX IF NOT EXISTS menus_one_open ON menus(business_id)
  WHERE status IN ('assembling','ready','fitting','fitted','proposed');

CREATE TABLE IF NOT EXISTS fit_attempts (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  menu_id TEXT,
  seq INTEGER NOT NULL,
  fit_id TEXT,
  params TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL,
  outcome TEXT NOT NULL DEFAULT '',


  summary TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT 'supervisor',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  forgotten_at REAL,
  forgotten_why TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS fit_attempts_business ON fit_attempts(business_id, created_at);
CREATE INDEX IF NOT EXISTS fit_attempts_fit ON fit_attempts(fit_id);
CREATE INDEX IF NOT EXISTS fit_attempts_menu ON fit_attempts(menu_id);

CREATE TABLE IF NOT EXISTS schedule_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  doc TEXT NOT NULL,
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS schedule_versions_business ON schedule_versions(business_id, id);

CREATE TABLE IF NOT EXISTS data_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  created_at REAL NOT NULL,
  created_by TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL DEFAULT '',
  tables TEXT NOT NULL DEFAULT '{}',
  fields INTEGER,
  features TEXT NOT NULL DEFAULT '[]',
  rows_total INTEGER,
  parent TEXT NOT NULL DEFAULT '{}',
  note TEXT NOT NULL DEFAULT '',
  UNIQUE(business_id, version)
);

CREATE TABLE IF NOT EXISTS data_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  ts REAL NOT NULL,
  history_rows INTEGER,
  labeled_rows INTEGER,
  current_rows INTEGER,
  sales_rows INTEGER,
  keys INTEGER,
  fields INTEGER
);
CREATE INDEX IF NOT EXISTS data_samples_business ON data_samples(business_id, ts);

CREATE TABLE IF NOT EXISTS position_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  location TEXT NOT NULL DEFAULT '',
  about TEXT NOT NULL DEFAULT '',
  last_checked_at REAL,
  last_complete_at REAL,
  open_count INTEGER,
  note TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(business_id, name)
);




CREATE TABLE IF NOT EXISTS ram_ops (
  id TEXT PRIMARY KEY,
  business_id TEXT,
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  key TEXT NOT NULL,
  command TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  need INTEGER NOT NULL DEFAULT 0,
  cap INTEGER NOT NULL DEFAULT 0,
  partial INTEGER NOT NULL DEFAULT 0,
  asked_at REAL,
  started_at REAL,
  ended_at REAL,
  waited_s REAL NOT NULL DEFAULT 0,
  peak INTEGER NOT NULL DEFAULT 0,
  peak_rss INTEGER NOT NULL DEFAULT 0,
  peak_swap INTEGER NOT NULL DEFAULT 0,
  exit_code INTEGER,
  outcome TEXT NOT NULL DEFAULT '',

  reason TEXT NOT NULL DEFAULT '',
  limit_bytes INTEGER,
  in_use_at_start INTEGER,
  free_at_start INTEGER,
  others TEXT NOT NULL DEFAULT '[]',
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ram_ops_key ON ram_ops(key, ended_at);
CREATE INDEX IF NOT EXISTS ram_ops_business ON ram_ops(business_id, ended_at);
""")

db.register_schema("""
CREATE TABLE IF NOT EXISTS collector_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  collector_id INTEGER,
  name TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL,
  exit INTEGER,
  seconds REAL,
  rows INTEGER
);
CREATE INDEX IF NOT EXISTS collector_samples_business ON collector_samples(business_id, ts);
""")

db.register_schema("""
CREATE TABLE IF NOT EXISTS history_cleanup_marks (
  business_id TEXT PRIMARY KEY,
  version TEXT NOT NULL,
  marks TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS p34_contexts (
  id TEXT PRIMARY KEY,
  business_id TEXT NOT NULL,
  status TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'fit',
  fit_id TEXT,
  token TEXT,
  anchor_seq INTEGER,
  history_menus INTEGER,
  desc_sig TEXT, schema_sig TEXT,
  window TEXT NOT NULL DEFAULT '',
  policy TEXT NOT NULL DEFAULT 'all',
  model TEXT NOT NULL DEFAULT '',
  columns TEXT,
  reason TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',
  by TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  ready_at REAL,
  last_used_at REAL,
  expires_at REAL,
  uses INTEGER NOT NULL DEFAULT 0,
  superseded_by TEXT,
  dropped_at REAL,
  drop_reason TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  p34 TEXT NOT NULL DEFAULT '{}',
  polled_at REAL,
  meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS p34_contexts_business ON p34_contexts(business_id, status, created_at);
""")

_COLUMNS = (
    ("businesses", "line_item", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "line_item_source", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "line_item_at", "REAL"),
    ("businesses", "family_id", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "variant_label", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "menu_instructions", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "run_on", "INTEGER NOT NULL DEFAULT 1"),
    ("fits", "menu_id", "TEXT"),
    ("fits", "attempt_id", "TEXT"),
    ("fits", "params", "TEXT NOT NULL DEFAULT '{}'"),
    ("trades", "menu_id", "TEXT"),
    ("trades", "attempt_id", "TEXT"),
    ("trades", "fit_confidence", "TEXT"),
    ("trades", "monitor_mode", "TEXT NOT NULL DEFAULT ''"),
    ("trades", "monitor_instructions", "TEXT NOT NULL DEFAULT ''"),
    ("trades", "monitor_name", "TEXT NOT NULL DEFAULT ''"),
    ("trades", "monitor_note", "TEXT NOT NULL DEFAULT ''"),
    ("trades", "excluded", "TEXT NOT NULL DEFAULT '[]'"),
    ("trades", "revert_requested_at", "REAL"),
    ("trades", "reverted_at", "REAL"),
    ("trades", "closed_at", "REAL"),
    ("positions", "key", "TEXT NOT NULL DEFAULT ''"),
    ("positions", "source", "TEXT NOT NULL DEFAULT 'hcb'"),
    ("positions", "hold", "TEXT NOT NULL DEFAULT ''"),
    ("positions", "last_seen_at", "REAL"),
    ("positions", "gone_at", "REAL"),
    ("tasks", "ref", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "vault_name", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "answered_by", "TEXT"),
    ("tasks", "routed", "TEXT"),
    ("collectors", "mem_max", "INTEGER"),
    ("collectors", "mem_peak", "INTEGER"),
    ("collectors", "mem_held_at", "REAL"),
    ("collectors", "slot_at", "REAL"),
    ("monitors", "slot_at", "REAL"),
    ("monitors", "ram_repair", "TEXT"),
    ("ram_ops", "peak_source", "TEXT NOT NULL DEFAULT ''"),
    ("ram_ops", "host_mb", "INTEGER NOT NULL DEFAULT 0"),
    ("ram_ops", "host_wait_s", "REAL NOT NULL DEFAULT 0"),
    ("ram_ops", "host_tries", "INTEGER NOT NULL DEFAULT 0"),
    ("ram_ops", "host_reason", "TEXT NOT NULL DEFAULT ''"),
    ("ram_ops", "lane", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "keep_expired_fits", "INTEGER NOT NULL DEFAULT 0"),
    ("fits", "canceled_by", "TEXT NOT NULL DEFAULT ''"),
    ("fits", "released_at", "REAL"),
    ("tasks", "holds", "TEXT NOT NULL DEFAULT ''"),
    ("tasks", "about", "TEXT NOT NULL DEFAULT ''"),
    ("runs", "context_tokens", "INTEGER NOT NULL DEFAULT 0"),
    ("runs", "context_window", "INTEGER NOT NULL DEFAULT 0"),
    ("data_samples", "menus", "INTEGER"),
    ("data_samples", "raw_bytes", "INTEGER"),
    ("data_samples", "raw_files", "INTEGER"),
    ("data_samples", "raw_newest", "REAL"),
    ("data_samples", "raw_partial", "INTEGER"),
    ("data_samples", "grew_at", "REAL"),
    ("businesses", "fit_data", "TEXT NOT NULL DEFAULT ''"),
    ("notifications", "task_id", "INTEGER"),
    ("fits", "api", "TEXT NOT NULL DEFAULT ''"),
    ("fits", "budget", "TEXT"),
    ("fits", "updates", "TEXT"),
    ("fits", "stopped", "TEXT"),
    ("fits", "observing", "INTEGER NOT NULL DEFAULT 0"),
    ("fits", "observe_until", "REAL"),
    ("businesses", "calc_budget", "TEXT NOT NULL DEFAULT ''"),
    ("businesses", "keep_fits_mode", "TEXT NOT NULL DEFAULT ''"),
    ("fits", "context_id", "TEXT"),
    ("businesses", "p34_context_mode", "TEXT NOT NULL DEFAULT ''"),
    ("p34_contexts", "blank", "TEXT NOT NULL DEFAULT ''"),
    ("p34_contexts", "risk", "TEXT NOT NULL DEFAULT ''"),
    ("p34_contexts", "horizon", "INTEGER NOT NULL DEFAULT 0"),
)
for _t, _c, _d in _COLUMNS:
    db.ensure_column(_t, _c, _d)

db.register_post_schema("""
CREATE INDEX IF NOT EXISTS positions_business_key ON positions(business_id, key);
CREATE INDEX IF NOT EXISTS positions_key ON positions(key);
CREATE INDEX IF NOT EXISTS trades_business_status ON trades(business_id, status);
CREATE INDEX IF NOT EXISTS trades_menu ON trades(menu_id);
CREATE INDEX IF NOT EXISTS tasks_business_ref ON tasks(business_id, ref);
CREATE INDEX IF NOT EXISTS fits_menu ON fits(menu_id);
CREATE INDEX IF NOT EXISTS positions_trade ON positions(trade_id);
CREATE INDEX IF NOT EXISTS positions_business_status ON positions(business_id, status, gone_at);
""")

BUSINESS_TABLES = ("business_repairs", "repair_evidence", "menus", "fit_attempts", "schedule_versions", "data_versions", "data_samples", "position_sources",
                   "ram_ops", "collector_samples", "p34_contexts", "history_cleanup_marks")
