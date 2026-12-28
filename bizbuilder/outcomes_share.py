from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, hub_store, workflow_schema

router = APIRouter()

db.ensure_column("businesses", "share_outcomes", "INTEGER")
db.register_post_schema("INSERT OR IGNORE INTO settings(key, value) VALUES ('outcomes_share_since', "
                        "CAST(CAST(strftime('%s', 'now') AS INTEGER) AS TEXT));")
db.register_schema("""
CREATE TABLE IF NOT EXISTS outcome_shares (
  business_id TEXT NOT NULL,
  trade_id INTEGER NOT NULL,
  market_id TEXT NOT NULL,
  trade_ref TEXT NOT NULL,
  n_lines INTEGER NOT NULL DEFAULT 0,
  sent_at REAL,
  status TEXT NOT NULL DEFAULT 'failed',
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  next_at REAL,
  first_at REAL,
  PRIMARY KEY (business_id, trade_id)
);
CREATE INDEX IF NOT EXISTS outcome_shares_market ON outcome_shares(market_id, sent_at);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("outcome_shares",) if t not in workflow_schema.BUSINESS_TABLES))

PASS_S = 3600
RETRY_S = (3600, 6 * 3600, 86400)
FAILING_LATE_S = 86400
SECRET_FILE = config.HOME / "outcomes.secret"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,79}")
DAY = 86400

WORDS = {
    "title": "Share realized trades with the market's publisher",
    "what": "From the moment sharing is on, each portfolio you place sends the publisher of this market an "
            "anonymized row once its final result is known: when, its capital, predicted and realized profit, its P34 "
            "model and, per line, the item key (scrambled unless it comes from the market's data pack), quantity, "
            "prices and result. Never your account, business, links, titles, notes or budget — and never results "
            "from before sharing was on.",
    "on": "Sharing is on",
    "off": "Sharing is off",
    "on_tip": "Send this business's final results to the market's publisher (anonymized)",
    "off_tip": "Stop sending this business's results (what was sent stays until you forget it)",
    "default_on": "On by default for a market bought or claimed from another member.",
    "default_off": "Off by default while the app's telemetry switch (Settings) is off.",
    "default_old": "Off: this business was claimed before sharing existed — switch it on to share its results from "
                   "now on.",
    "na_own": "This is your own market — its results stay in your app.",
    "na_registry": "Only markets published by other members take shared results.",
    "na_none": "Not a market another member published — nothing to share.",
    "counts": "{sent} sent · {waiting} waiting · {failed} failing",
    "nothing_yet": "Nothing sent yet: a placed portfolio's final result is sent within the hour.",
    "last_error": "Last problem: {error}",
    "forget": "Forget my shared trades",
    "forget_tip": "Ask HyperC to delete every result this account shared for this market, and switch sharing off",
    "forget_confirm": "Delete every result this account shared for “{name}” at HyperC? Sharing is switched off for "
                      "every business of this app on that market.",
    "forgotten": "HyperC deleted {n} shared results; sharing is off for this market.",
    "agent_on": "Only the member switches sharing on — an agent may switch it off.",
    "agent_forget": "Only the member deletes what was shared — an agent may switch sharing off.",
    "said_on": "Sharing is on — from now on, each final result goes to the publisher within the hour.",
    "said_off": "Sharing is off — nothing more is sent.",
    "na_switch": "There is no one to share with on this market.",
    "claim_line": "Your final realized trades on this market are shared, anonymized, with its publisher — you can "
                  "switch it off per business (Settings tab).",
    "claim_line_off": "Sharing your realized trades with its publisher stays off (your telemetry switch is off); you "
                      "can switch it on per business (Settings tab).",
    "hub_down": "HyperC's Market Store can't be reached right now — try again later.",
    "not_recorded": "HyperC has not recorded this account's claim of the market yet — the app tries again.",
    "problem": "Sharing realized trades with the publisher keeps failing",
    "evidence": "{n} final results could not be sent for over a day; last answer: {error}",
    "fix": "The app tries again on its own; nothing to do unless it says why (then switch sharing off).",
}


def _bg_on() -> bool:
    return os.environ.get("HCB_OUTCOMES_SHARE", "on").strip().lower() != "off"



def _entry(b: dict) -> dict | None:
    from . import markets
    try:
        return markets.get(b["market_id"])
    except Exception:
        return None


def applies(b: dict, m: dict | None = None) -> str | None:
    """None when this business can share (another member's community market), else why not (WORDS key)."""
    from . import appstore
    m = m if m is not None else _entry(b) or {"id": b.get("market_id")}
    if not appstore.is_community(m) or str(m.get("id") or "").startswith("byom-"):
        return "na_registry" if appstore.is_registry(m) else "na_none"
    if (m.get("viewer") or {}).get("owner"):
        return "na_own"
    return None


def since() -> float:
    """When this install first ran this version (the `outcomes_share_since` setting, recorded at the schema's migration); now when it cannot be read (a business is then never older than it)."""
    v = db.get_setting("outcomes_share_since")
    try:
        return float(v)
    except (TypeError, ValueError):
        return time.time()


def _new_enough(b: dict) -> bool:
    return float(b.get("created_at") or 0) >= since() - 1


def default_on(b: dict | None = None, m: dict | None = None) -> bool:
    if not db.get_setting("telemetry", True):
        return False
    if b is None:
        return True
    return applies(b, m) is None and _new_enough(b)


def is_on(b: dict, m: dict | None = None) -> bool:
    if applies(b, m) is not None:
        return False
    v = b.get("share_outcomes")
    return default_on(b, m) if v is None else bool(v)


def start(b: dict) -> float:
    """Results known before this are never sent: the member's switch-on (meta.share_outcomes_since), else the business's creation (the default) — never before this version came."""
    meta = b.get("meta") or {}
    t = _num(meta.get("share_outcomes_since")) if b.get("share_outcomes") else None
    return max(t if t is not None else float(b.get("created_at") or 0), since() - 1)


def claim_line(m: dict) -> str | None:
    """The claim / buy dialog's sentence (store-buyer) for market `m` — None when there is no one to share with."""
    if applies({"market_id": m.get("id")}, m) is not None:
        return None
    return WORDS["claim_line"] if default_on() else WORDS["claim_line_off"]



def _secret() -> bytes:
    p = SECRET_FILE
    if p.is_file():
        v = p.read_bytes().strip()
        if len(v) >= 32:
            return v
    p.parent.mkdir(parents=True, exist_ok=True)
    v = secrets.token_hex(32).encode()
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(v)
    return v


def trade_ref(bid: str, tid: int) -> str:
    from . import markets
    return hashlib.sha256(f"{markets.install_id()}:{bid}:{tid}".encode()).hexdigest()[:32]


def _prefixes(b: dict) -> list[str]:
    from . import businesses
    out = [str(b.get("id") or "")]
    try:
        out.append(businesses._slug(b.get("name") or ""))
    except Exception:
        pass
    out.append(re.sub(r"[^a-z0-9]+", "-", str(b.get("name") or "").lower()).strip("-"))
    return sorted({p for p in out if len(p) >= 2}, key=len, reverse=True)


PACK_KEY = re.compile(r"pk[0-9]+-(.+)", re.S)


def line_key(b: dict, key: Any, plain: bool, secret: bytes, ref: str = "") -> str:
    k = str(key or "")
    if plain:
        own = k
        for p in _prefixes(b):
            if own.lower().startswith(p.lower()) and len(own) > len(p) and own[len(p)] in "-_:/.":
                own = own[len(p) + 1:]
                break
        m = PACK_KEY.fullmatch(own)
        if m:
            return m.group(1)[:120] or "-"
    return hmac.new(secret, f"{ref}:{k}".encode(), hashlib.sha256).hexdigest()[:24]


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _line_results(tid: int) -> dict[str, float]:
    """{key: realized result} of a portfolio's positions (one market position once; the member's own report of a line a monitor reports too left out — accuracy's rule)."""
    from . import ledger
    pos = db.q("SELECT * FROM positions WHERE trade_id=? ORDER BY updated_at DESC", (tid,))
    mon = {str(p.get("key")) for p in pos if p.get("source") != "manual" and p.get("key")}
    seen, out = set(), {}
    for p in pos:
        k = str(p.get("key") or "")
        if not k or p.get("realized_pnl") is None:
            continue
        if p.get("source") == "manual" and k in mon:
            continue
        pid = ledger.display_id(p)
        if pid in seen:
            continue
        seen.add(pid)
        out[k] = out.get(k, 0.0) + float(p["realized_pnl"])
    return out


def _day(ts: Any) -> str | None:
    x = _num(ts)
    return time.strftime("%Y-%m-%d", time.gmtime(x)) if x else None


def build_row(b: dict, r: dict, *, plain: bool, version: int | None, secret: bytes,
              installed: dict | None = None) -> dict | None:
    """One accuracy row (placed, final) as the hub's outcome row — None when it lacks a needed figure."""
    from . import appstore, portfolio
    t = db.q1("SELECT * FROM trades WHERE id=?", (r["tid"],))
    if not t:
        return None
    t = portfolio._parse(t)
    placed_at = _num(t.get("committed_at")) or _num(t.get("created_at"))
    if installed and installed.get("source") == "merge" and placed_at is not None and \
            placed_at < float(installed.get("installed_at") or 0):
        version = None
    ref = trade_ref(b["id"], int(t["id"]))
    expected, realized = _num(r.get("predicted")), _num(r.get("value"))
    if expected is None or realized is None:
        return None
    day = _day(r.get("end")) or _day(t.get("settled_at")) or _day(t.get("committed_at"))
    if not day:
        return None
    lines_in = portfolio.placement_lines(t)
    capital = _num(r.get("capital"))
    if capital is None:
        capital = sum((_num(ln.get("qty")) or 0) * (_num(ln.get("unit_cost")) or 0) for ln in lines_in)
    res = _line_results(int(t["id"]))
    lines = []
    for ln in lines_in:
        vals = {k: _num(ln.get(k)) for k in ("qty", "unit_cost", "unit_price", "expected_profit")}
        if any(v is None for v in vals.values()) or ln.get("key") in (None, ""):
            continue
        lines.append({"key": line_key(b, ln["key"], plain, secret, ref), **vals,
                      "realized_pnl": res.get(str(ln["key"]))})
    lines.sort(key=lambda x: -abs(x["expected_profit"] or 0))
    lines = lines[:appstore.OUTCOMES_LINES_PER_ROW]
    model = None
    if t.get("fit_id"):
        f = db.q1("SELECT model FROM fits WHERE id=?", (t["fit_id"],))
        model = f["model"] if f and isinstance(f.get("model"), str) and _MODEL.fullmatch(f["model"]) else None
    status = "settled" if t["status"] == "settled" else "closed"
    return {"trade_ref": ref, "version": version if version and version >= 1 else None,
            "session_day": day, "status": status, "capital": round(capital, 6), "expected_profit": expected,
            "realized_pnl": realized, "model": model, "practice": bool(r.get("practice")), "lines": lines}


def pending(b: dict, now: float | None = None) -> list[dict]:
    """The business's final placed results not sent yet (nor refused/forgotten; a failed one once it is due)."""
    from . import accuracy
    now = now or time.time()
    have = {r["trade_id"]: r for r in db.q("SELECT * FROM outcome_shares WHERE business_id=?", (b["id"],))}
    t0 = start(b)
    out = []
    for r in accuracy.rows([b]):
        if not r.get("placed") or r.get("status") != "final" or r.get("value") is None:
            continue
        known = _num(r.get("end")) or _num(r.get("at"))
        if known is None or known < t0:
            continue
        h = have.get(int(r["tid"]))
        if h and (h["status"] in ("sent", "refused", "forgotten") or (h["status"] == "failed" and
                                                                       float(h["next_at"] or 0) > now)):
            continue
        out.append(r)
    return out


def _sent_today(mid: str, now: float) -> tuple[int, int]:
    r = db.q1("SELECT COUNT(*) n, COALESCE(SUM(n_lines),0) l FROM outcome_shares WHERE market_id=? AND "
              "status='sent' AND sent_at>?", (mid, now - DAY))
    return int(r["n"]), int(r["l"])


def _mark(b: dict, tid: int, mid: str, ref: str, n_lines: int, status: str, now: float, error: str | None = None) -> None:
    old = db.q1("SELECT attempts, first_at FROM outcome_shares WHERE business_id=? AND trade_id=?", (b["id"], tid))
    attempts = int((old or {}).get("attempts") or 0) + 1
    nxt = now + RETRY_S[min(attempts, len(RETRY_S)) - 1] if status == "failed" else None
    db.x("INSERT INTO outcome_shares(business_id, trade_id, market_id, trade_ref, n_lines, sent_at, status, attempts, "
         "error, next_at, first_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(business_id, trade_id) DO UPDATE SET "
         "market_id=excluded.market_id, trade_ref=excluded.trade_ref, n_lines=excluded.n_lines, "
         "sent_at=excluded.sent_at, status=excluded.status, attempts=excluded.attempts, error=excluded.error, "
         "next_at=excluded.next_at",
         (b["id"], tid, mid, ref, n_lines, now if status == "sent" else None, status, attempts,
          (error or "")[:300] or None, nxt, (old or {}).get("first_at") or now))


def _batches(rows: list[tuple[int, dict]]) -> list[list[tuple[int, dict]]]:
    """Requests within the S8 limits: rows, lines and bytes."""
    from . import appstore
    out: list[list[tuple[int, dict]]] = []
    cur: list[tuple[int, dict]] = []
    lines = size = 0
    for tid, row in rows:
        n = len(row["lines"])
        b = len(json.dumps(row)) + 2
        if cur and (len(cur) >= appstore.OUTCOMES_ROWS_PER_POST or lines + n > appstore.OUTCOMES_LINES_PER_POST
                    or size + b > appstore.OUTCOMES_BODY_MAX - 1000):
            out.append(cur)
            cur, lines, size = [], 0, 0
        cur.append((tid, row))
        lines += n
        size += b
    if cur:
        out.append(cur)
    return out


_ROW_AT = re.compile(r"^rows\[(\d+)\]")


def _named_rows(e: hub_store.HubError, n: int) -> set[int]:
    d = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
    errs = d.get("errors") if isinstance(d, dict) else None
    out = set()
    for x in errs if isinstance(errs, list) else []:
        m = _ROW_AT.match(str(x))
        if m and int(m.group(1)) < n:
            out.add(int(m.group(1)))
    return out


def share(b: dict, now: float | None = None) -> dict:
    from . import appstore
    now = now or time.time()
    out = {"sent": 0, "failed": 0, "refused": 0, "skipped": 0, "waiting": 0}
    m = _entry(b)
    if not is_on(b, m) or not hub_store.key() or not hub_store.store_available():
        return out
    mid = b["market_id"]
    claim = db.q1("SELECT status FROM store_claims WHERE market_id=?", (mid,))
    if claim and claim["status"] != "recorded":
        return out
    row = appstore.snapshot(b) or {}
    plain = row.get("pack_version") is not None or bool(row.get("pack_sha"))
    version = appstore.installed_version(b)
    secret = _secret()
    rows: list[tuple[int, dict]] = []
    for r in pending(b, now):
        x = build_row(b, r, plain=plain, version=version, secret=secret, installed=row)
        if x is None:
            out["skipped"] += 1
            continue
        rows.append((int(r["tid"]), x))
    n_today, l_today = _sent_today(mid, now)
    queue = _batches(rows)
    stop = False
    while queue and not stop:
        batch = queue.pop(0)
        nl = sum(len(x["lines"]) for _, x in batch)
        if n_today + len(batch) > appstore.OUTCOMES_ROWS_PER_DAY or l_today + nl > appstore.OUTCOMES_LINES_PER_DAY:
            out["waiting"] += len(batch)
            continue
        try:
            hub_store.call("POST", f"/v1/markets/{quote(mid, safe='')}/outcomes", json={"rows": [x for _, x in batch]},
                           timeout=60)
        except hub_store.HubError as e:
            words = appstore.hub_words(e)
            if e.code == "too_many_outcomes" or e.status == 429:
                out["waiting"] += len(batch)
                for tid, x in batch:
                    _mark(b, tid, mid, x["trade_ref"], len(x["lines"]), "failed", now, words)
                break
            if e.status == 422:
                bad = _named_rows(e, len(batch))
                if bad:
                    for i, (tid, x) in enumerate(batch):
                        if i in bad:
                            _mark(b, tid, mid, x["trade_ref"], len(x["lines"]), "refused", now, words)
                    out["refused"] += len(bad)
                    rest = [bx for i, bx in enumerate(batch) if i not in bad]
                    if rest:
                        queue.insert(0, rest)
                    continue
            st = "refused" if e.code == "own_market" else "failed"
            if e.code == "not_entitled":
                words = WORDS["not_recorded"]
            for tid, x in batch:
                _mark(b, tid, mid, x["trade_ref"], len(x["lines"]), st, now, words)
            out[st] += len(batch)
            stop = e.status in (401, 403, 404)
            continue
        except hub_store.HubDown as e:
            for tid, x in batch:
                _mark(b, tid, mid, x["trade_ref"], len(x["lines"]), "failed", now, appstore.hub_words(e))
            out["failed"] += len(batch)
            break
        for tid, x in batch:
            _mark(b, tid, mid, x["trade_ref"], len(x["lines"]), "sent", now)
        out["sent"] += len(batch)
        n_today, l_today = n_today + len(batch), l_today + nl
    if out["sent"]:
        events.emit("system", f"shared {out['sent']} final results with the publisher of {mid}", business_id=b["id"])
        events.state(b["id"], "publishing")
    return out


_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def run_pass(now: float | None = None) -> dict:
    out = {}
    for b in db.businesses():
        try:
            if is_on(b):
                out[b["id"]] = share(b, now)
        except Exception as e:
            events.emit("error", f"sharing results failed: {type(e).__name__}: {str(e)[:200]}", business_id=b["id"])
    return out


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"outcomes sharing pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: an hourly pass in a background thread."""
    if not _bg_on():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if now - _bg["last"] < PASS_S:
        return
    _bg["last"] = now
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="outcomes-share")
    _bg["thread"].start()



def set_on(b: dict, on: bool, who: str) -> None:
    if on and not b.get("share_outcomes"):
        db.merge_meta(b["id"], share_outcomes_since=time.time())
    was_off = b.get("share_outcomes") == 0
    db.update_business(b["id"], share_outcomes=1 if on else 0)
    events.system(b["id"], f"sharing realized trades with the publisher switched {'on' if on else 'off'} by {who}")
    events.state(b["id"], "publishing")
    if not on and not was_off:
        from . import earnings_report
        earnings_report.sharing_changed(business_off=True)


def forget(b: dict, who: str) -> dict:
    """DELETE /v1/markets/{mid}/outcomes/mine; every business of this install on that market: off, rows forgotten."""
    from . import appstore
    mid = b["market_id"]
    try:
        r = hub_store.json_of(hub_store.call("DELETE", f"/v1/markets/{quote(mid, safe='')}/outcomes/mine", timeout=30))
    except hub_store.HubError as e:
        raise HTTPException(409 if e.status == 401 else e.status if 400 <= e.status < 500 else 502,
                            appstore.hub_words(e)) from None
    except hub_store.HubDown:
        raise HTTPException(503, WORDS["hub_down"]) from None
    n = r.get("deleted") if isinstance(r.get("deleted"), int) else 0
    for x in db.businesses(include_archived=True):
        if x["market_id"] == mid:
            db.update_business(x["id"], share_outcomes=0)
            db.x("UPDATE outcome_shares SET status='forgotten', next_at=NULL WHERE business_id=?", (x["id"],))
            events.state(x["id"], "publishing")
    events.system(b["id"], f"{who} asked HyperC to forget this account's shared results of {mid} ({n} deleted)")
    from . import earnings_report
    earnings_report.sharing_changed(business_off=True)
    return {"ok": True, "deleted": n, "said": WORDS["forgotten"].format(n=n)}


def _counts(bid: str) -> dict:
    rows = db.q("SELECT status, COUNT(*) n, MAX(error) e FROM outcome_shares WHERE business_id=? GROUP BY status",
                (bid,))
    c = {r["status"]: int(r["n"]) for r in rows}
    err = db.q1("SELECT error FROM outcome_shares WHERE business_id=? AND status IN ('failed','refused') AND error "
                "IS NOT NULL ORDER BY COALESCE(next_at, 0) DESC LIMIT 1", (bid,))
    return {"sent": c.get("sent", 0), "failed": c.get("failed", 0) + c.get("refused", 0),
            "forgotten": c.get("forgotten", 0), "error": (err or {}).get("error")}


def view(b: dict) -> dict:
    """GET /api/businesses/{bid}/share-outcomes: the Settings tab's card."""
    m = _entry(b)
    why = applies(b, m)
    c = _counts(b["id"])
    on = is_on(b, m)
    out = {"title": WORDS["title"], "what": WORDS["what"], "applies": why is None,
           "na": WORDS[why] if why else None, "on": on, "label": WORDS["on"] if on else WORDS["off"],
           "tip": WORDS["off_tip"] if on else WORDS["on_tip"],
           "default": None if b.get("share_outcomes") is not None or why else
           (WORDS["default_on"] if default_on(b, m) else WORDS["default_old"] if not _new_enough(b) else
            WORDS["default_off"])}
    if why is None:
        waiting = 0
        try:
            waiting = len(pending(b)) if on else 0
        except Exception:
            waiting = 0
        out["counts"] = WORDS["counts"].format(sent=c["sent"], waiting=waiting, failed=c["failed"]) \
            if c["sent"] or c["failed"] or waiting else WORDS["nothing_yet"]
        out["error"] = WORDS["last_error"].format(error=c["error"]) if c["error"] and c["failed"] else None
        out["forget"] = {"label": WORDS["forget"], "tip": WORDS["forget_tip"],
                         "confirm": WORDS["forget_confirm"].format(name=(m or {}).get("name") or b["market_id"])}
    return out


def review(b: dict, now: float, apply: bool) -> list[dict]:
    if not is_on(b):
        return []
    r = db.q1("SELECT COUNT(*) n, MIN(first_at) f, MAX(error) e FROM outcome_shares WHERE business_id=? AND "
              "status='failed'", (b["id"],))
    if not r or not r["n"] or now - float(r["f"] or now) <= FAILING_LATE_S:
        return []
    return [{"check": "outcomes_sharing_failing", "problem": WORDS["problem"],
             "evidence": WORDS["evidence"].format(n=r["n"], error=(r["e"] or "")[:300]), "fix": WORDS["fix"],
             "applied": False}]


def screen(b: dict) -> dict | None:
    if applies(b) is not None:
        return None
    c = _counts(b["id"])
    return {"on": is_on(b), "explicit": b.get("share_outcomes") is not None, "sent": c["sent"], "failed": c["failed"],
            "error": c["error"]}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/share-outcomes")
def get_share(bid: str):
    return view(_biz(bid))


@router.put("/api/businesses/{bid}/share-outcomes")
def put_share(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    on = (body or {}).get("on")
    if not isinstance(on, bool):
        raise HTTPException(422, {"errors": ["on: true or false"]})
    c = caller.of(request)
    if on and c["agent"]:
        raise HTTPException(403, WORDS["agent_on"])
    if on and applies(b) is not None:
        raise HTTPException(409, WORDS["na_switch"])
    set_on(b, on, c["label"])
    return {"ok": True, "said": WORDS["said_on"] if on else WORDS["said_off"], **view(db.business(bid) or b)}


@router.post("/api/businesses/{bid}/share-outcomes/forget")
def post_forget(bid: str, request: Request = None):
    b = _biz(bid)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS["agent_forget"])
    if applies(b) is not None:
        raise HTTPException(409, WORDS["na_switch"])
    out = forget(b, c["label"])
    return {**out, **view(db.business(bid) or b)}
