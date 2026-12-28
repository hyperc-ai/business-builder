"""What the member's own models cost: one row per call in `<home>/community/ledger.sqlite`, and the daily limit.

Dollars are the provider's own charge where it names one, else the prices the member entered (or the provider's own
list) and the tokens the provider counted. A provider that sends no count gets an estimate, marked `estimated`. A call
the member stopped is counted too: the provider bills what it made by then."""
from __future__ import annotations

import contextlib
import datetime as dt
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass

from .. import shared

log = logging.getLogger("hcb_community.models")
FILE = "ledger.sqlite"
KEEP_DAYS = 400
CACHE_WRITE = 0.25                      # Anthropic and OpenAI bill a cache write at 1.25 x the input price

_lock = threading.RLock()
_ready: set[str] = set()
_begun = [0]                            # how many damaged files were set aside in this process
_held: dict[str, float] = {}            # provider -> dollars of the calls running now, estimated


@dataclass
class Usage:
    """Tokens of one call. `input` holds the cached ones and those written to the cache. `usd`: what the provider says
    it charged."""
    input: int = 0
    cached: int = 0
    cache_write: int = 0
    output: int = 0
    reasoning: int = 0
    estimated: bool = False
    usd: float | None = None


def cost(prices: dict | None, u: Usage, times: tuple[float, float] = (1, 1)) -> float:
    """Dollars. `times`: what the provider's price for this call is of the listed one, input and output."""
    if u.usd is not None:
        return u.usd
    if not prices:
        return 0.0
    fresh = max(0, u.input - u.cached)
    return (times[0] * (fresh * prices["miss"] + u.cached * prices["hit"] + u.cache_write * CACHE_WRITE * prices["miss"])
            + times[1] * u.output * prices["out"]) / 1e6


@contextlib.contextmanager
def _db():
    path = str(shared.base() / FILE)
    con = sqlite3.connect(path, timeout=20, isolation_level=None)
    try:
        with _lock:
            if path not in _ready or not con.execute("SELECT 1 FROM sqlite_master WHERE name='calls'").fetchone():
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("CREATE TABLE IF NOT EXISTS calls (ts REAL NOT NULL, provider TEXT NOT NULL, model TEXT NOT "
                            "NULL, input INTEGER NOT NULL, cached INTEGER NOT NULL, cache_write INTEGER NOT NULL, "
                            "output INTEGER NOT NULL, reasoning INTEGER NOT NULL, usd REAL NOT NULL, "
                            "estimated INTEGER NOT NULL, outcome TEXT NOT NULL, business TEXT NOT NULL DEFAULT '')")
                if "business" not in {r[1] for r in con.execute("PRAGMA table_info(calls)")}:
                    con.execute("ALTER TABLE calls ADD COLUMN business TEXT NOT NULL DEFAULT ''")
                con.execute("CREATE INDEX IF NOT EXISTS calls_ts ON calls (ts)")
                con.execute("DELETE FROM calls WHERE ts < ?", (time.time() - KEEP_DAYS * 86400,))
                _ready.add(path)
        yield con
    finally:
        con.close()


def _run(sql: str, args: tuple = ()) -> list[tuple]:
    """One statement. A damaged file is set aside and a new one begun: what was counted in it is lost, the robots and
    the page go on. A file that is only busy, or a full disk (OperationalError), is not a damaged one."""
    for again in (False, True):
        nth = _begun[0]
        try:
            with _db() as con:
                return con.execute(sql, args).fetchall()
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError as e:
            if again:
                raise
            log.warning("%s is damaged (%s): set aside, and a new one begun", FILE, e)
            _set_aside(nth)
    return []


def _set_aside(nth: int) -> None:
    p = shared.base() / FILE
    with _lock:
        if nth != _begun[0]:                        # another thread did it meanwhile
            return
        _begun[0] += 1
        _ready.discard(str(p))
        os.replace(p, p.with_name(FILE + ".damaged"))
        for tail in ("-wal", "-shm"):
            p.with_name(FILE + tail).unlink(missing_ok=True)


def record(provider: str, model: str, u: Usage, usd: float, outcome: str, business: str = "") -> None:
    """outcome: ok | failed | stopped."""
    _run("INSERT INTO calls (ts, provider, model, input, cached, cache_write, output, reasoning, usd, estimated, outcome, "
         "business) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
         (time.time(), provider, model, u.input, u.cached, u.cache_write, u.output, u.reasoning, max(0.0, usd),
          int(u.estimated), outcome, business))


def _midnight() -> float:
    return dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def next_midnight() -> float:
    """When a daily limit begins anew, on this computer's clock."""
    return (dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)).timestamp()


def today() -> dict[str, float]:
    """Dollars since midnight on this computer's clock, by provider."""
    return dict(_run("SELECT provider, SUM(usd) FROM calls WHERE ts >= ? GROUP BY provider", (_midnight(),)))


def spend() -> dict:
    """The page's figures: today, the last seven days, and what each business's own calls cost."""
    week = _run("SELECT COALESCE(SUM(usd), 0) FROM calls WHERE ts >= ?", (time.time() - 7 * 86400,))[0][0]
    by = _run("SELECT business, SUM(CASE WHEN ts >= ? THEN usd ELSE 0 END), SUM(usd) FROM calls WHERE business != '' "
              "GROUP BY business", (_midnight(),))
    return {"today_usd": round(sum(today().values()), 6), "week_usd": round(week, 6),
            "by_business": {b: {"today_usd": round(d, 6), "total_usd": round(t, 6)} for b, d, t in by}}


def full(provider: str, limit: float | None) -> bool:
    """Today's limit is used up."""
    return limit is not None and today().get(provider, 0.0) >= limit


def hold(provider: str, limit: float | None, usd: float) -> bool:
    """Room for one more call today? Then its estimated dollars are held until release(): calls running side by side
    cannot each believe they are the last one that fits."""
    with _lock:
        if limit is not None and today().get(provider, 0.0) + _held.get(provider, 0.0) >= limit:
            return False
        _held[provider] = _held.get(provider, 0.0) + usd
        return True


def release(provider: str, usd: float) -> None:
    with _lock:
        _held[provider] = max(0.0, _held.get(provider, 0.0) - usd)
