from __future__ import annotations

import email.utils
import time
from typing import Any

from . import db

MIN_S = 30
MAX_S = 24 * 3600
DEFAULT_S = 600
STATUSES = (429,)
RESOURCE_TYPES = ("document", "xhr", "fetch")

db.register_schema("""
CREATE TABLE IF NOT EXISTS browser_site_limits (
  site TEXT NOT NULL,
  rung TEXT NOT NULL,
  until_at REAL NOT NULL,
  status INTEGER NOT NULL,
  retry_after TEXT NOT NULL DEFAULT '',
  set_at REAL NOT NULL,
  hits INTEGER NOT NULL DEFAULT 1,
  business_id TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (site, rung)
);
""")


def site_of(url: str | None) -> str:
    from . import cloud_browser, psl
    u = str(url or "")
    return cloud_browser.site_of(u) if psl.url_scheme(u) in ("http", "https") else ""


def parse_retry_after(value: Any, now: float | None = None) -> float | None:
    s = str(value or "").strip()
    if not s:
        return None
    if s.isdigit():
        return float(int(s))
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    return max(0.0, d.timestamp() - (time.time() if now is None else now))


def hold_s(retry_after: Any, now: float | None = None) -> float:
    s = parse_retry_after(retry_after, now)
    return float(min(max(DEFAULT_S if s is None else s, MIN_S), MAX_S))


def record(url: str | None, status: int | None, retry_after: Any = None, *, rung: str = "local",
           business_id: str = "", now: float | None = None) -> dict | None:
    if status not in STATUSES:
        return None
    site = site_of(url)
    if not site:
        return None
    now = time.time() if now is None else now
    until = now + hold_s(retry_after, now)
    ra = str(retry_after or "").strip()[:64]
    rung = rung or "local"
    with db._write_lock:
        conn = db.connect()
        row = conn.execute("SELECT until_at FROM browser_site_limits WHERE site=? AND rung=?", (site, rung)).fetchone()
        running = bool(row and float(row[0]) > now)
        if running:
            until = max(until, float(row[0]))
            conn.execute("UPDATE browser_site_limits SET until_at=?, status=?, retry_after=?, hits=hits+1 "
                         "WHERE site=? AND rung=?", (until, int(status), ra, site, rung))
        else:
            conn.execute("INSERT INTO browser_site_limits(site, rung, until_at, status, retry_after, set_at, hits, "
                         "business_id) VALUES(?,?,?,?,?,?,1,?) ON CONFLICT(site, rung) DO UPDATE SET "
                         "until_at=excluded.until_at, status=excluded.status, retry_after=excluded.retry_after, "
                         "set_at=excluded.set_at, hits=1, business_id=excluded.business_id",
                         (site, rung, until, int(status), ra, now, business_id or ""))
        conn.commit()
    return {"site": site, "rung": rung, "until": until, "retry_after": ra, "status": int(status), "new": not running}


def active(url: str | None, rung: str = "local", now: float | None = None) -> dict | None:
    """The running hold of `url`'s site for a browser on `rung` — {site, rung, until, retry_after, status, hits, set_at} — or None."""
    site = site_of(url)
    if not site:
        return None
    r = db.q1("SELECT site, rung, until_at, retry_after, status, hits, set_at FROM browser_site_limits "
              "WHERE site=? AND rung=? AND until_at>?", (site, rung or "local", time.time() if now is None else now))
    if not r:
        return None
    return {"site": r["site"], "rung": r["rung"], "until": float(r["until_at"]), "retry_after": r["retry_after"],
            "status": int(r["status"]), "hits": int(r["hits"]), "set_at": float(r["set_at"])}


def running(now: float | None = None) -> list[dict]:
    """Every hold running now, soonest end first (the Browser tab, a state check)."""
    return [dict(r) for r in db.q("SELECT site, rung, until_at, status, retry_after, hits, set_at, business_id FROM "
                                  "browser_site_limits WHERE until_at>? ORDER BY until_at",
                                  (time.time() if now is None else now,))]


def iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _when(ts: float) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(float(ts)))


def _header(h: dict) -> str:
    ra = h.get("retry_after") or ""
    return f"HTTP {h.get('status') or 429} Too Many Requests" + (f", Retry-After: {ra}" if ra else ", no Retry-After")


def refusal(h: dict) -> str:
    """The robot's words for a command refused while its site holds (browser.SiteLimited)."""
    return (f"{h['site']} told this browser to wait until {_when(h['until'])} ({iso(h['until'])}; {_header(h)}): "
            "the app sends it nothing more until then. Nothing to fix in your command — do other work and come back "
            "after that time; never retry in a loop, never through another address. A menu that cannot be "
            f"assembled meanwhile: `hcb menu fail --reason \"…\" --retry-at {iso(h['until'])}`.")


def note(holds: list[dict]) -> str:
    """The line added to the command whose request was refused (the hold starts with it)."""
    one = holds[-1]
    more = f" (and {len(holds) - 1} more refused request{'s' if len(holds) > 2 else ''})" if len(holds) > 1 else ""
    return (f"{one['site']} answered {_header(one)}{more}: the app refuses this business's browser commands on "
            f"{one['site']} until {_when(one['until'])} ({iso(one['until'])}). Stop asking it now; if your work "
            f"needs it, come back after that time (a menu: `hcb menu fail --reason \"…\" --retry-at "
            f"{iso(one['until'])}`).")


def console(h: dict) -> str:
    """The console's line when a hold starts (once per hold)."""
    return (f"{h['site']} answered {_header(h)} — the robots' browser commands on {h['site']} wait until "
            f"{_when(h['until'])}")
