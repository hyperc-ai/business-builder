from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Callable, Iterable

from . import db, events, vault

ROLE = "register"
SEALED_INFO = b"hcb-vault/registration/v1"
OPEN = ("ready", "running", "waiting", "member", "review", "finishing")
ENDED = ("done", "failed", "stopped")
STATES = (*OPEN, *ENDED)

db.register_schema("""
CREATE TABLE IF NOT EXISTS registrations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  task_id INTEGER,
  tasks TEXT NOT NULL DEFAULT '[]',
  title TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL,
  url TEXT NOT NULL,
  url_by TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL,
  place TEXT NOT NULL DEFAULT 'auto',
  captchas INTEGER NOT NULL DEFAULT 0,
  profile_id TEXT,
  mailbox TEXT,
  address TEXT NOT NULL DEFAULT '',
  phone TEXT,
  manual TEXT NOT NULL DEFAULT '{}',
  want_kind TEXT NOT NULL DEFAULT 'login',
  vault_name TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  secret BLOB,
  pw_rules TEXT NOT NULL DEFAULT '{}',
  consent TEXT NOT NULL DEFAULT '{}',
  needs TEXT NOT NULL DEFAULT '{}',
  asked TEXT NOT NULL DEFAULT '[]',
  answers TEXT NOT NULL DEFAULT '{}',
  hosts TEXT NOT NULL DEFAULT '{}',
  accepted TEXT NOT NULL DEFAULT '[]',
  run_id TEXT,
  runs TEXT NOT NULL DEFAULT '[]',
  tries INTEGER NOT NULL DEFAULT 0,
  rejects INTEGER NOT NULL DEFAULT 0,
  submitted_at REAL,
  asked_code_at REAL,
  check_at REAL,
  review_until REAL,
  verify_id TEXT,
  outcome TEXT NOT NULL DEFAULT '',
  words TEXT NOT NULL DEFAULT '',
  evidence TEXT NOT NULL DEFAULT '',
  facts TEXT NOT NULL DEFAULT '{}',
  by TEXT NOT NULL DEFAULT '',
  next_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  ended_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS registrations_open_site ON registrations(business_id, site) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS registrations_open_address ON registrations(site, address)
  WHERE ended_at IS NULL AND address!='';
CREATE INDEX IF NOT EXISTS registrations_business ON registrations(business_id, id);
""")
db.ensure_column("registrations", "goal", "TEXT NOT NULL DEFAULT 'account'")

HOSTS_MAX = 5
_JSON = {"tasks": list, "manual": dict, "pw_rules": dict, "consent": dict, "needs": dict, "asked": list, "answers": dict,
         "hosts": dict, "accepted": list, "runs": list, "facts": dict}
ON_CHANGE: list[Callable[[dict], Any]] = []


class Refused(ValueError):

    def __init__(self, words: str = "", fields: dict[str, str] | None = None):
        super().__init__(words)
        self.fields = fields or {}


class Taken(ValueError):

    def __init__(self, row: dict):
        super().__init__(f"registration #{row['id']} is open for {row['site']}")
        self.row = row


def parse(r: dict | None) -> dict | None:
    """A row with its JSON columns read; one that cannot be read is empty, never an error."""
    if not r:
        return None
    out = dict(r)
    for k, kind in _JSON.items():
        v = db.jload(out.get(k), None) if isinstance(out.get(k), str) else out.get(k)
        out[k] = v if isinstance(v, kind) else kind()
    return out


def _cols(fields: dict) -> dict:
    return {k: json.dumps(v, ensure_ascii=False) if k in _JSON else v for k, v in fields.items()}


ONE = "SELECT * FROM registrations WHERE id=?"


def get(rid: Any) -> dict | None:
    try:
        return parse(db.q1(ONE, (int(rid),)))
    except (TypeError, ValueError):
        return None


def rows(where: str = "1=1", args: Iterable[Any] = ()) -> list[dict]:
    """The rows of a condition on `registrations`, oldest first."""
    return [parse(r) for r in db.q(f"SELECT * FROM registrations WHERE {where} ORDER BY id", tuple(args))]


def open_rows(bid: str | None = None) -> list[dict]:
    return rows("ended_at IS NULL" + (" AND business_id=?" if bid else ""), (bid,) if bid else ())


def open_for(bid: str, site: str) -> dict | None:
    """The business's open registration of a site."""
    return next(iter(rows("ended_at IS NULL AND business_id=? AND site=?", (bid, site))), None)


def of_task(tid: int, *, ended: bool = False) -> dict | None:
    """The registration that serves a task: the open one; with `ended` the newest one, over or not."""
    got = [r for r in rows("EXISTS (SELECT 1 FROM json_each(registrations.tasks) j WHERE j.value=?)"
                           + ("" if ended else " AND ended_at IS NULL"), (int(tid),))]
    return got[-1] if got else None


def of_role(role: str | None) -> dict | None:
    """The registration a run's role names (register:<id>)."""
    base, _, rid = (role or "").partition(":")
    return get(rid) if base == ROLE and rid.isdigit() else None


def is_access(reg: dict | None) -> bool:
    """The job gets a program's access, not an account."""
    return (reg or {}).get("goal") == "access"


def is_role(role: str | None) -> bool:
    return (role or "").partition(":")[0] == ROLE


def running(bid: str | None) -> dict | None:
    """The business's registration that a robot is working on now."""
    return next(iter(rows("state='running' AND business_id=?", (bid,))), None) if bid else None


def create(fields: dict) -> dict:
    """A new row, in state `ready` unless `fields` says another."""
    now = time.time()
    row = {"state": "ready", "created_at": now, "updated_at": now, **fields}
    try:
        rid = db.insert("registrations", _cols(row))
    except sqlite3.IntegrityError:
        db.connect().rollback()
        had = open_for(row["business_id"], row["site"]) or next(iter(rows(
            "ended_at IS NULL AND site=? AND address=? AND address!=''", (row["site"], row.get("address") or ""))), None)
        if had is None:
            raise
        raise Taken(had) from None
    _masks(fields)
    reg = get(rid)
    db.journal_record("registration", rid, None, reg["state"], business_id=reg["business_id"], why=reg["site"])
    _tell(reg)
    return reg


def put(rid: int, **fields: Any) -> dict | None:
    """Columns written without a change of state (a state is `move`'s alone)."""
    if "state" in fields:
        raise ValueError("a registration's state changes through move()")
    db.update("registrations", "id", int(rid), {**_cols(fields), "updated_at": time.time()})
    _masks(fields)
    reg = get(rid)
    if reg:
        _tell(reg)
    return reg


def note(rid: int, key: str, value: Any) -> None:
    """One working fact of a part (`facts[key]`; None takes it away), written whole and at once: two parts that write their own keys never lose each other's."""
    with db._write_lock:
        r = db.q1("SELECT facts FROM registrations WHERE id=?", (int(rid),))
        if not r:
            return
        facts = db.jload(r["facts"], {}) or {}
        if value is None:
            facts.pop(key, None)
        else:
            facts[key] = value
        db.update("registrations", "id", int(rid), {"facts": json.dumps(facts, ensure_ascii=False),
                                                    "updated_at": time.time()})


def move(rid: int, frm: str | Iterable[str] | None, to: str, why: str = "", **fields: Any) -> dict | None:
    """The one way a state changes: claimed from `frm` (a state, several, or None for any open one) in one write, so of two that want to change it one wins."""
    if to not in STATES:
        raise ValueError(f"unknown state {to!r}")
    want = OPEN if frm is None else (frm,) if isinstance(frm, str) else tuple(frm)
    now = time.time()
    cols = {**_cols(fields), "state": to, "updated_at": now, **({"ended_at": now} if to in ENDED else {})}
    marks = ",".join("?" for _ in want)
    with db._write_lock:
        was = db.q1(f"SELECT state FROM registrations WHERE id=? AND ended_at IS NULL AND state IN ({marks})",
                    (int(rid), *want))
        if not was:
            return None
        db.x(f"UPDATE registrations SET {','.join(f'{k}=?' for k in cols)} WHERE id=?", (*cols.values(), int(rid)))
    _masks(fields)
    reg = get(rid)
    if was["state"] != to:
        db.journal_record("registration", rid, was["state"], to, business_id=reg["business_id"], why=str(why)[:300])
    _tell(reg)
    return reg


def reopen(rid: int, why: str = "", **fields: Any) -> dict | None:
    """Try again: a failed or stopped registration is `ready` once more, with its address, its password and the time its form may have been sent (the robot looks first)."""
    was = get(rid)
    if not was or was["state"] not in ("failed", "stopped"):
        return None
    cols = {**_cols(fields), "state": "ready", "ended_at": None, "outcome": "", "tries": 0, "updated_at": time.time()}
    with db._write_lock:
        if not db.q1("SELECT 1 FROM registrations WHERE id=? AND state=?", (int(rid), was["state"])):
            return None
        try:
            db.x(f"UPDATE registrations SET {','.join(f'{k}=?' for k in cols)} WHERE id=?", (*cols.values(), int(rid)))
        except sqlite3.IntegrityError:
            db.connect().rollback()
            had = open_for(was["business_id"], was["site"]) or next(iter(rows(
                "ended_at IS NULL AND site=? AND address=?", (was["site"], was["address"]))), None)
            if had is None:
                raise
            raise Taken(had) from None
    _masks(fields)
    reg = get(rid)
    db.journal_record("registration", rid, was["state"], "ready", business_id=reg["business_id"], why=str(why)[:300])
    _tell(reg)
    return reg


def _masks(fields: dict) -> None:
    if "secret" in fields:
        vault.forget_known()


def seal(text: str) -> bytes:
    return vault.sealer(SEALED_INFO).encrypt(text.encode())


def password(reg: dict) -> str:
    """The new account's password in the clear, for the app's own typing and the Vault only; '' when there is none."""
    return vault.sealer(SEALED_INFO).decrypt(bytes(reg["secret"])).decode() if reg.get("secret") else ""


def secret_values() -> list[str]:
    """Every password a registration still holds: masked wherever a Vault value is (vault.KNOWN_SOURCES), until the Vault has it or it is wiped."""
    if not db.q1("SELECT 1 FROM sqlite_master WHERE type='table' AND name='registrations'"):
        return []
    out = set()
    for r in db.q("SELECT id, secret FROM registrations WHERE secret IS NOT NULL"):
        try:
            out.add(password(r))
        except Exception:
            continue
    return sorted(out - {""}, key=len, reverse=True)


def _tell(reg: dict) -> None:
    events.state(reg["business_id"], "tasks")
    for fn in list(ON_CHANGE):
        try:
            fn(reg)
        except Exception as e:
            events.emit("error", f"a registration's follow-up failed: {type(e).__name__}", business_id=reg["business_id"])
