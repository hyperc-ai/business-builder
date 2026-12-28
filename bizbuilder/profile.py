from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import sys
import threading
import time
from typing import Any

from . import db, events, p34
from . import unsettled as _unsettled
from . import workflow_schema
from .profile_child import CLASSES, MENUS_KEPT, VERSION, checks_sig, compute, file_sigs, scores_key
from .profile_count import VERSION as COUNT_VERSION

db.register_schema("""
CREATE TABLE IF NOT EXISTS data_profile (
  business_id TEXT PRIMARY KEY,
  sig TEXT NOT NULL DEFAULT '',
  at REAL,
  totals TEXT NOT NULL DEFAULT '{}',

  tried_at REAL,
  error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS history_profile (
  business_id TEXT NOT NULL,
  menu TEXT,
  T REAL,
  rows INTEGER NOT NULL DEFAULT 0,
  keys INTEGER,
  value REAL,
  observed INTEGER NOT NULL DEFAULT 0,
  calculated INTEGER NOT NULL DEFAULT 0,
  speculated INTEGER NOT NULL DEFAULT 0,
  ours INTEGER NOT NULL DEFAULT 0,
  unstated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS history_profile_business ON history_profile(business_id, T);
""")
db.ensure_column("data_profile", "exits", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("data_profile", "v", "INTEGER")
db.ensure_column("data_profile", "profitability", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("history_profile", "profitability", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("data_profile", "audit", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("data_profile", "scores", "TEXT NOT NULL DEFAULT '{}'")
db.ensure_column("data_profile", "hz", "REAL")
db.ensure_column("data_profile", "uh", "INTEGER")
db.ensure_column("data_profile", "short", "TEXT NOT NULL DEFAULT '{}'")


def _head_of(col: str) -> str:
    return (f"CASE WHEN json_valid({col}) THEN json_object('cf', json_extract({col}, '$.checks_file'), 'err', "
            f"json_extract({col}, '$.error'), 'vt', json_type({col}, '$.v'), 'sm', json_extract({col}, "
            f"'$.sale_methods'), 'sp', json_extract({col}, '$.split')) END")


db.ensure_column("data_profile", "audit_head", "TEXT")
db.register_post_schema(f"""
CREATE TRIGGER IF NOT EXISTS data_profile_audit_head_i AFTER INSERT ON data_profile BEGIN
  UPDATE data_profile SET audit_head = {_head_of("NEW.audit")} WHERE business_id = NEW.business_id;
END;
CREATE TRIGGER IF NOT EXISTS data_profile_audit_head_u AFTER UPDATE OF audit ON data_profile BEGIN
  UPDATE data_profile SET audit_head = {_head_of("NEW.audit")} WHERE business_id = NEW.business_id;
END;
UPDATE data_profile SET audit_head = {_head_of("audit")} WHERE audit_head IS NULL;
""")
_HEAD = f"COALESCE(audit_head, {_head_of('audit')})"
DEAL_COLS = tuple(f"deals_{c}" for c in CLASSES)
for _c in DEAL_COLS:
    db.ensure_column("history_profile", _c, "INTEGER")
db.ensure_column("history_profile", "t_inf", "INTEGER")
SAMPLE_COLS = (("observed_rows", "observed"), ("calculated_rows", "calculated"), ("speculated_rows", "speculated"),
               ("ours_rows", "ours"), ("unstated_rows", "unstated"))
for _c, _k in SAMPLE_COLS:
    db.ensure_column("data_samples", _c, "INTEGER")
DEAL_SAMPLE_COLS = tuple((f"{c}_deals", c) for c in CLASSES)
for _c, _k in DEAL_SAMPLE_COLS:
    db.ensure_column("data_samples", _c, "INTEGER")
db.ensure_column("data_samples", "history_value", "REAL")
db.ensure_column("data_samples", "unsettled_deals", "INTEGER")
TABLES = ("data_profile", "history_profile")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

EVERY_S = 1800
WAIT_S = 1800
TIMEOUT_S = 1800
CHART_MENUS = 200
MIN_PER_BYTE = 8
GROW = 2
RUNS = 5
ERROR_EVERY = 3600
COUNT_NAME = "history-count"
COUNT_MIN = 192_000_000
COUNT_BASE = 256_000_000
COUNT_PER_DEAL = 100
COUNT_PER_BYTE = 10
COUNT_MOST = 960_000_000
COUNT_WAIT_S = 600
COUNT_FAILED = "the data profile could not have its memory, and the short count of the history failed"
NOT_RUN = ("not run: ", "not finished: ")

PARTS = (
    {"id": "observed", "label": "Observed & calculated", "var": "--green",
     "tip": "The market's own record of the deal's outcome (settled P&L, the sale of this exact item) or computed by "
            "a fixed formula from observed facts of the same deal"},
    {"id": "ours", "label": "Ours", "var": "--blue",
     "tip": "The realized outcome of our own placed trades (settled positions)"},
    {"id": "speculated", "label": "Speculated", "var": "--lb-speculated",
     "tip": "Inferred from indirect evidence or a model — similar items' sales, a unique listing that vanished "
            "(inferred demand at its last price), "
            "terminal inventory valued by policy — each method documented in research/LABELS.md"},
    {"id": "unstated", "label": "Not classified yet", "var": "--lb-unstated",
     "tip": "Deals with an outcome whose label_source the robot has not set yet: how it was obtained is not said"},
    {"id": "none", "label": "No outcome", "var": "--lb-none",
     "tip": "Deals with no known outcome at any quantity (profit blank) — they stay in the history without one, "
            "never dropped nor set to 0"},
)
EVIDENCE_PARTS = (
    {"id": "sale_record", "label": "Sale record", "var": "--green",
     "tip": "The market's record of this deal's own sale (a settled sale, this exact item sold)"},
    {"id": "own_trade", "label": "Own trade", "var": "--blue",
     "tip": "The realized outcome of our own placed trade (a settled position)"},
    {"id": "posted_price", "label": "Posted price", "var": "--lb-posted",
     "tip": "A price posted for the deal (a buyer's bid, a buy bot's price), assumed taken — no record that it was"},
    {"id": "modelled", "label": "Modelled", "var": "--lb-speculated",
     "tip": "A model or equivalent deals' sales stand in for the deal's own exit — each method documented in "
            "research/LABELS.md"},
    {"id": "none", "label": "No outcome", "var": "--lb-none",
     "tip": "Deals with no known outcome at any quantity (profit blank) — they stay in the history without one, "
            "never dropped nor set to 0"},
)
COLOUR_BY = {
    "class": {"label": "Coloured by kind of outcome:",
              "tip": "Each deal's class as the robot labels it — observed, calculated, ours, speculated, or none"},
    "evidence": {"label": "Coloured by what the outcome rests on:",
                 "tip": "What each deal's exit rests on, as the labels report declares it per method — not the kind "
                        "of outcome the share bar and “Outcomes by source over time” colour by: the same deals, "
                        "grouped another way"},
}
EVIDENCE_NOTE = (" Coloured by what each outcome's exit rests on, as the labels report declares it per method (a "
                 "deal's class stands in where no declaration describes it) — counted by the app's outcome audit.")
DEAL_RULE = ("Each deal (one key in one menu) counts once, in the most trusted class among its quantity options: a "
             "deal labelled at one quantity and blank at the others has that outcome.")
PART_IDS = tuple(p["id"] for p in PARTS)

_lock = threading.Lock()
_active: set[str] = set()
_scores_asked: set[str] = set()
_said: dict[str, tuple[str, float]] = {}
_phase: dict[str, dict] = {}
_awaited: dict[str, float] = {}
_handoff: dict[str, tuple[str, str]] = {}
_resume: dict[str, str] = {}
_cut: set[str] = set()
_stepped: dict[str, float] = {}
STEP_ASIDE_EVERY_S = EVERY_S
ASIDE = "it stepped aside for {name}'s pipeline check, which waits for its own profile — it runs next"


def enabled() -> bool:
    """HCB_PROFILE=off (the tests) — no background pass; `run` still works when called."""
    return os.environ.get("HCB_PROFILE", "on").strip().lower() not in ("off", "0", "false", "no")



def _row(bid: str) -> dict:
    return db.q1(f"SELECT sig, at, tried_at, error, v, hz, uh, json_extract({_HEAD}, '$.cf') cf FROM data_profile "
                 "WHERE business_id=?", (bid,)) or {}


def settle_horizon(bid: str, b: dict | None = None) -> int | None:
    try:
        from . import unsettled
        return unsettled.horizon(b if b is not None else db.business(bid))
    except Exception:
        return None


def horizon(bid: str) -> float | None:
    from . import applicability
    try:
        ref = applicability.timing_ref(db.business(bid) or {})
    except Exception:
        return None
    v = (ref or {}).get("latest_exit_T")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


NEVER_RAISED = ("fixed_ask", "pace_markdown", "zero_order_markdown")
MARKDOWN_ROUTES = ("markdown",)


def exit_ask(bid: str) -> dict | None:
    import math
    try:
        from . import execution, instrument, label_balance
        row = instrument.current(bid)
        if not row:
            return None
        fam = str(row.get("family") or "")
        upd = str(((row.get("exit_policy") or {}).get("update")) or "")
        fixed = upd in NEVER_RAISED if upd else (fam in execution.FIXED_ASK_ROUTES or fam in MARKDOWN_ROUTES)
        if not fixed or not label_balance.simple_resale(None, family=fam):
            return None
        ap = (row.get("params") or {}).get("asking_price")
        ap = float(ap) if isinstance(ap, (int, float)) and not isinstance(ap, bool) and math.isfinite(ap) and ap > 0 \
            else None
        return {"fixed": True, "asking_price": ap, "update": upd or None, "family": fam}
    except Exception:
        return None


def checks_rel(bid: str) -> str | None:
    from . import labels
    try:
        r = db.q1("SELECT CASE WHEN json_valid(doc) THEN json_extract(doc, '$.cross_check') END cc FROM label_reports "
                  "WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    except Exception:
        return None
    return labels.cross_check_path({"cross_check": (r or {}).get("cc")})


def checks_file(bid: str, folder: str | pathlib.Path) -> dict | None:
    """{path, sig} of the cross-check table the newest labels report names, as the child records it read (profile_child.checks_sig — None: none named)."""
    return checks_sig(folder, checks_rel(bid))


def request_scores(bid: str) -> None:
    with _lock:
        _scores_asked.add(str(bid))


def scores_requested(bid: str) -> bool:
    with _lock:
        return str(bid) in _scores_asked


def _grid_split_stale(bid: str) -> bool:
    try:
        r = db.q1("SELECT CASE WHEN json_valid(scores) AND scores != '{}' THEN 1 END g, CASE WHEN json_valid(scores) "
                  "THEN json_extract(scores, '$.settle.h') END h FROM data_profile WHERE business_id=?", (bid,)) or {}
        if not r.get("g"):
            return False
        h = settle_horizon(bid)
        return bool(h) and r.get("h") != h
    except Exception:
        return False


def _scores_job(bid: str, folder: str | pathlib.Path) -> dict | None:
    try:
        from . import risk
        if _grid_split_stale(bid):
            request_scores(bid)
        b = db.business(bid) or {"id": bid}
        job = risk.profile_job({**b, "id": bid, "folder": str(folder)})
        return job if isinstance(job, dict) else None
    except Exception:
        return None


def _scores_due(bid: str, folder: str | pathlib.Path) -> bool:
    job = _scores_job(bid, folder)
    if job is None:
        return False
    try:
        from . import recon
        r = db.q1("SELECT CASE WHEN json_valid(scores) THEN json_extract(scores, '$.key') END k, CASE WHEN "
                  "json_valid(scores) THEN json_extract(scores, '$.sig') END s FROM data_profile WHERE business_id=?",
                  (bid,)) or {}
        return r.get("k") != scores_key(job) or db.jload(r.get("s"), None) != recon.scores_sig(folder) \
            or _grid_split_stale(bid)
    except Exception:
        return False


def due(bid: str, folder: str | pathlib.Path, now: float | None = None) -> bool:
    if not p34.table_path(folder, "menus"):
        return False
    r = _row(bid)
    if r.get("at") is not None and db.jload(r.get("sig")) == file_sigs(folder) and int(r.get("v") or 1) >= VERSION \
            and db.jload(r.get("cf"), None) == checks_file(bid, folder) and not _scores_due(bid, folder) \
            and r.get("hz") == horizon(bid) and r.get("uh") == settle_horizon(bid):
        return False
    last = max(float(r.get("at") or 0), float(r.get("tried_at") or 0))
    return (now or time.time()) - last >= EVERY_S


def maybe_start(bid: str, folder: str | pathlib.Path) -> bool:
    """orchestrator.measure_business: start the business's profile in a thread of its own when one is due (`due`) and no other business's runs now."""
    try:
        if not enabled():
            return False
        with _lock:
            if _active:
                return False
        if not due(bid, folder):
            return False
        with _lock:
            if _active:
                return False
            _claim(bid)
        _launch(bid, folder)
        return True
    except Exception as e:
        _error(bid, f"the data profile could not start: {type(e).__name__}: {e}")
        return False


def awaited(bid: str, seconds: float) -> None:
    from . import ram
    try:
        now = time.time()
        with _lock:
            for k in [k for k, until in _awaited.items() if until <= now]:
                _awaited.pop(k, None)
            _awaited[bid] = max(_awaited.get(bid, 0.0), now + float(seconds))
    except Exception:
        pass
    ram.urge(bid, "profile", "data-profile", seconds)


def start_now(bid: str, folder: str | pathlib.Path) -> bool:
    try:
        if not enabled() or not p34.table_path(folder, "menus"):
            return False
        aside = None
        with _lock:
            if bid in _active:
                return bid not in _handoff
            if _active:
                aside = _step_aside(bid, str(folder), time.time())
                if aside is None:
                    return False
            else:
                _claim(bid)
        if aside:
            from . import ram
            try:
                name = (db.business(bid) or {}).get("name") or bid
            except Exception:
                name = bid
            for op in ("data-profile", COUNT_NAME):
                ram.drop_wait(ram.op_key(aside, "profile", op), ASIDE.format(name=name))
            return True
        _launch(bid, folder)
        return True
    except Exception as e:
        _error(bid, f"the data profile could not start: {type(e).__name__}: {e}")
        return False


def _claim(bid: str) -> None:
    """Under _lock: `bid`'s pass holds the slot (it is no longer one waiting to run next)."""
    _active.add(bid)
    _resume.pop(bid, None)


def _launch(bid: str, folder: str | pathlib.Path) -> None:
    """Start the pass of `bid`, which holds the slot already — released again when its thread cannot start."""
    try:
        threading.Thread(target=_go, args=(bid, str(folder)), daemon=True, name=f"profile-{bid}").start()
    except Exception:
        _release(bid)
        raise


def _step_aside(bid: str, folder: str, now: float) -> str | None:
    if _awaited.get(bid, 0.0) <= now:
        return None
    holders = [x for x in _active if x != bid and x not in _handoff]
    if len(holders) != 1:
        return None
    x = holders[0]
    ph = _phase.get(x) or {}
    if ph.get("state") != "waiting" or _awaited.get(x, 0.0) > now or now - _stepped.get(x, 0.0) < STEP_ASIDE_EVERY_S:
        return None
    _handoff[x] = (bid, folder)
    _resume[x] = str(ph.get("folder") or "")
    _stepped[x] = now
    _phase.pop(x, None)
    _active.add(bid)
    return x


def ahead(bid: str) -> dict | None:
    with _lock:
        if bid in _active and bid not in _handoff:
            ph = _phase.get(bid)
            return {"business": bid, "state": ph["state"], "since": ph["since"]} if ph else \
                {"business": bid, "state": "starting", "since": None}
        for x in _active:
            if x not in _handoff and x != bid:
                ph = _phase.get(x)
                return {"business": x, "state": ph["state"], "since": ph["since"]} if ph else \
                    {"business": x, "state": "starting", "since": None}
    return None


def _go(bid: str, folder: str) -> None:
    try:
        run(bid, folder)
    except Exception as e:
        _error(bid, f"the data profile failed: {type(e).__name__}: {e}")
    finally:
        _release(bid)


def _release(bid: str) -> None:
    gone: str | None = bid
    while gone:
        with _lock:
            _active.discard(gone)
            _phase.pop(gone, None)
            nxt = _handoff.pop(gone, None)
            resumed = nxt is None
            if resumed:
                if _active or not _resume:
                    return
                x = next(iter(_resume))
                nxt = (x, _resume.pop(x))
                _active.add(x)
        gone = None
        try:
            if resumed and not (enabled() and due(nxt[0], nxt[1], now=float("inf"))):
                gone = nxt[0]
                continue
            threading.Thread(target=_go, args=nxt, daemon=True, name=f"profile-{nxt[0]}").start()
        except Exception as e:
            _error(nxt[0], f"the data profile could not start: {type(e).__name__}: {e}")
            gone = nxt[0]


def run(bid: str, folder: str | pathlib.Path, *, child: bool = True) -> dict | None:
    now = time.time()
    before = (db.q1("SELECT tried_at FROM data_profile WHERE business_id=?", (bid,)) or {}).get("tried_at")
    db.x("INSERT INTO data_profile(business_id, tried_at) VALUES(?,?) ON CONFLICT(business_id) DO UPDATE SET "
         "tried_at=excluded.tried_at", (bid, now))
    if child:
        out = _in_child(bid, folder)
    else:
        try:
            out = {"ok": True, **compute(folder, MENUS_KEPT, checks_rel(bid), _scores_job(bid, folder),
                                          horizon=horizon(bid), ask=exit_ask(bid),
                                          settle_horizon=settle_horizon(bid))}
        except ValueError as e:
            out = {"error": "value", "message": str(e)}
    if not out.get("ok"):
        if out.get("aside"):
            db.x("UPDATE data_profile SET tried_at=? WHERE business_id=? AND tried_at=?", (before, bid, now))
            return None
        why = str(out.get("message") or out.get("error") or "no answer")[:500]
        (_cut.add if out.get("memory") or out.get("stopped") else _cut.discard)(bid)
        sig = "" if did_not_run(why, bid) else ", short=json_remove(short, '$.sig')"
        db.x(f"UPDATE data_profile SET error=?{sig} WHERE business_id=?", (why, bid))
        if out.get("error") not in ("value", "stopped"):
            _error(bid, f"the data profile failed: {why}")
        failed = None if did_not_run(why, bid) else why
        if out.get("memory") and _awaited_now(bid):
            failed = _count(bid, folder)
            if failed:
                failed = f"{COUNT_FAILED}: {failed}"[:500]
                _cut.discard(bid)
                db.x("UPDATE data_profile SET error=? WHERE business_id=?", (failed, bid))
        _after(bid, failed)
        return None
    store(bid, out, now)
    if isinstance(out.get("scores"), dict):
        with _lock:
            _scores_asked.discard(str(bid))
    events.state(bid, "datastream")
    try:
        from . import predictions
        predictions.sync(db.business(bid) or {"id": bid, "folder": str(folder)})
    except Exception:
        pass
    try:
        from . import outcome_audit
        outcome_audit.after_pass(db.business(bid) or {"id": bid, "folder": str(folder)})
    except Exception as e:
        _error(bid, f"the outcome audit's follow-up failed: {type(e).__name__}: {e}")
    _after(bid, "")
    return totals(bid)


def did_not_run(error: Any, bid: str = "") -> bool:
    return str(error or "").startswith(NOT_RUN) or bool(error) and bid in _cut


def _after(bid: str, failed: str | None) -> None:
    try:
        from . import applicability
        applicability.after_profile(bid, failed)
    except Exception as e:
        _error(bid, f"the kept pipeline check could not be told the profile ended: {type(e).__name__}: {e}")


def _more(op: Any, res: dict, end: dict) -> int | None:
    cap, ceiling = int(getattr(op, "cap", 0) or 0), int(getattr(op, "ceiling", 0) or 0)
    if res.get("timed_out") or res.get("code") not in (-9, 137) or end.get("outcome") != "failed" \
            or end.get("at_limit"):
        return None
    if not cap or int(end.get("peak") or 0) < cap or cap >= ceiling:
        return None
    return min(GROW * cap, ceiling)


def _in_child(bid: str, folder: str | pathlib.Path) -> dict:
    from . import ram
    kw: dict = {}
    cc = checks_rel(bid)
    sj = _scores_job(bid, folder)
    hz = horizon(bid)
    uh = settle_horizon(bid)
    ask = exit_ask(bid)
    if ram.estimate(ram.op_key(bid, "profile", "data-profile"))["need"] is None:
        size = sum(int(s[2]) for s in file_sigs(folder) if s)
        kw["min_need"] = max(ram.MIN_SIZE * 4, MIN_PER_BYTE * size)
        kw["size"] = size
    deadline = time.time() + WAIT_S
    killed_at = 0
    for n in range(1, RUNS + 1):
        if n == 1:
            with _lock:
                _phase[bid] = {"state": "waiting", "since": time.time(), "folder": str(folder)}
        try:
            op = ram.wait_for(business_id=bid, kind="profile", name="data-profile", command="data profile",
                              max_wait=max(0.0, deadline - time.time()) + 60, deadline=deadline, **kw)
        except (ram.Stopped, ram.PastDeadline, ram.HostRefused) as e:
            with _lock:
                aside = bid in _handoff
                if n == 1:
                    _phase.pop(bid, None)
            if aside:
                return {"error": "stopped", "aside": True, "message": f"not run: {e}"}
            if killed_at and not isinstance(e, ram.Stopped):
                return {"error": "other", "memory": True,
                        "message": f"the data profile ran out of memory (killed) at its limit of "
                                   f"{ram.fmt(killed_at)}, and a run with more could not start: {e}"}
            return {"error": "stopped", "memory": not isinstance(e, ram.Stopped), "message": f"not run: {e}"}
        if n == 1:
            with _lock:
                aside = bid in _handoff
                if not aside:
                    _phase[bid] = {"state": "running", "since": time.time(), "folder": str(folder)}
            if aside:
                ram.give_back(op)
                return {"error": "stopped", "aside": True, "message": "not run: it stepped aside"}
        res: dict = {}
        try:
            res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.profile_child"],
                                  input_text=json.dumps({"folder": str(folder), "menus": MENUS_KEPT,
                                                         **({"checks": cc} if cc else {}),
                                                         **({"scores": sj} if sj else {}),
                                                         **({"horizon": hz} if hz is not None else {}),
                                                         **({"settle_horizon": uh} if uh is not None else {}),
                                                         **({"ask": ask} if ask else {})}),
                                  timeout=TIMEOUT_S,
                                  cwd=str(pathlib.Path(__file__).resolve().parent.parent), stderr_apart=True,
                                  keep=None)
        finally:
            end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                             outcome="timeout" if res.get("timed_out") else None if res else "failed",
                             reason="" if res else "the data profile could not start")
        more = _more(op, res, end) if n < RUNS else None
        if not more:
            break
        killed_at, kw = int(op.cap), {"expect": more}
    if res.get("timed_out"):
        return {"error": "timeout", "message": f"the data profile took over {TIMEOUT_S // 60} minutes"}
    if end.get("outcome") == "yielded":
        return {"error": "stopped", "memory": True,
                "message": f"not finished: {end.get('reason')} — it runs again at its next pass"}
    lines = [ln for ln in (res.get("out") or "").splitlines() if ln.strip()]
    try:
        out = json.loads(lines[-1]) if lines else None
    except ValueError:
        out = None
    if not isinstance(out, dict):
        stopped, killed = end.get("outcome") in ram.STOPPED, res.get("code") in (-9, 137)
        why = (f"was stopped: {end['reason']}" if stopped else
               "ran out of memory (killed)" if killed else f"exit {res.get('code')}")
        return {"error": "other", **({"stopped": True} if end.get("outcome") == "stopped" else {}),
                "memory": end.get("outcome") in ("killed_cap", "killed_pressure") if stopped else killed,
                "message": f"the data profile {why}: {(res.get('err') or '').strip()[-300:]}"}
    return out


def _awaited_now(bid: str) -> bool:
    """A pipeline check waits for this business's profile now (`awaited`)."""
    with _lock:
        return _awaited.get(bid, 0.0) > time.time()


def _count_need(bid: str, folder: str | pathlib.Path) -> int:
    """What a short count never measured asks for (it may start with COUNT_MIN when there is less)."""
    mp = p34.table_path(folder, "menus")
    try:
        if mp.suffix != ".parquet":
            return min(COUNT_MOST, COUNT_BASE + COUNT_PER_BYTE * mp.stat().st_size)
        import pyarrow.parquet as pq
        deals = int(pq.read_metadata(mp).num_rows)
        t = totals(bid) or {}
        was, of = sum(int(v or 0) for v in (t.get("groups") or {}).values()), int(t.get("rows") or 0)
        if 0 < was < of:
            deals = int(deals * was / of)
        return min(COUNT_MOST, COUNT_BASE + COUNT_PER_DEAL * deals)
    except Exception:
        return COUNT_BASE


def _count(bid: str, folder: str | pathlib.Path) -> str | None:
    from . import ram
    try:
        with _lock:
            _phase[bid] = {"state": "waiting", "since": time.time(), "folder": str(folder)}
        ram.urge(bid, "profile", COUNT_NAME, COUNT_WAIT_S)
        kw: dict = {}
        if ram.estimate(ram.op_key(bid, "profile", COUNT_NAME))["need"] is None:
            kw = {"expect": _count_need(bid, folder), "min_need": COUNT_MIN}
        job = json.dumps({"folder": str(folder), "menus": MENUS_KEPT, "horizon": horizon(bid)})
        deadline = time.time() + COUNT_WAIT_S
        for n in range(1, RUNS + 1):
            op = ram.wait_for(business_id=bid, kind="profile", name=COUNT_NAME, command="history count",
                              max_wait=max(0.0, deadline - time.time()) + 60, deadline=deadline, **kw)
            with _lock:
                aside = bid in _handoff
                if not aside:
                    _phase[bid] = {"state": "running", "since": time.time(), "folder": str(folder)}
            if aside:
                ram.give_back(op)
                return None
            res: dict = {}
            try:
                res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.profile_count"], input_text=job,
                                      timeout=TIMEOUT_S, cwd=str(pathlib.Path(__file__).resolve().parent.parent),
                                      stderr_apart=True, keep=None)
            finally:
                end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                                 outcome="timeout" if res.get("timed_out") else None if res else "failed",
                                 reason="" if res else "the history count could not start")
            more = _more(op, res, end) if n < RUNS else None
            if not more:
                break
            kw = {"expect": more}
        out, why = _count_answer(op, res, end)
        if out:
            db.x("UPDATE data_profile SET short=? WHERE business_id=?", (db.jdump({**out, "at": time.time()}), bid))
            return "" if counted(bid, folder) is not None else None
        if why:
            _error(bid, f"the history's short count failed: {why}")
        return why
    except (ram.Stopped, ram.PastDeadline, ram.HostRefused):
        return None
    except Exception as e:
        _error(bid, f"the history's short count failed: {type(e).__name__}: {e}")
        return None


def _count_answer(op: Any, res: dict, end: dict) -> tuple[dict | None, str | None]:
    from . import ram
    try:
        out = json.loads((res.get("out") or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        out = None
    if isinstance(out, dict) and out.pop("ok", False):
        return out, None
    if res.get("timed_out"):
        return None, f"it took over {TIMEOUT_S // 60} minutes"
    if end.get("outcome") in ("stopped", "yielded", "killed_pressure"):
        return None, None
    if isinstance(out, dict):
        return None, str(out.get("message") or out.get("error") or "no reason given")[:300]
    if end.get("outcome") != "killed_cap" and res.get("code") not in (-9, 137):
        return None, f"exit {res.get('code')}: {(res.get('err') or '').strip()[-200:]}"
    cap = int(getattr(op, "cap", 0) or 0)
    if end.get("outcome") != "killed_cap" and not 0 < cap <= int(end.get("peak") or 0):
        return None, None
    return None, "it ran out of memory (killed)" + (f" at its limit of {ram.fmt(cap)}" if cap else "")


def counted(bid: str, folder: str | pathlib.Path) -> dict | None:
    try:
        r = db.q1("SELECT short FROM data_profile WHERE business_id=? AND short != '{}'", (bid,))
        c = db.jload((r or {}).get("short"), None)
        if not isinstance(c, dict) or c.get("v") != COUNT_VERSION or c.get("sig") != file_sigs(folder) \
                or c.get("hz") != horizon(bid):
            return None
        return c
    except Exception:
        return None


def short_exits(bid: str, at: float) -> dict | None:
    try:
        r = db.q1("SELECT json_extract(short, '$.at') at, json_extract(short, '$.exits') exits FROM data_profile "
                  "WHERE business_id=? AND short != '{}' AND json_valid(short)", (bid,)) or {}
        ex = db.jload(r.get("exits"), None)
        if not isinstance(ex, dict) or not ex or float(r.get("at") or 0) < at:
            return None
        return {**ex, "at": float(r["at"])}
    except Exception:
        return None


def store(bid: str, out: dict, now: float | None = None) -> None:
    now = now or time.time()
    rows = [(bid, m.get("menu"), m.get("T"), int(m.get("rows") or 0), m.get("keys"), m.get("value"),
             *(int(m.get(c) or 0) for c in CLASSES[:5]), db.jdump(m.get("profitability") or {}),
             *((int((m.get("deals") or {}).get(c) or 0) if isinstance(m.get("deals"), dict) else None)
               for c in CLASSES), m.get("t_inf"))
            for m in out.get("menus") or []]
    with db._write_lock:
        conn = db.connect()
        try:
            conn.execute("DELETE FROM history_profile WHERE business_id=?", (bid,))
            conn.executemany("INSERT INTO history_profile(business_id, menu, T, rows, keys, value, observed, "
                             "calculated, speculated, ours, unstated, profitability, " + ", ".join(DEAL_COLS) +
                             ", t_inf) VALUES(" + ",".join("?" * (13 + len(DEAL_COLS))) + ")", rows)
            conn.execute("INSERT INTO data_profile(business_id, sig, at, totals, tried_at, error, exits, v, "
                         "profitability, audit, hz, uh) VALUES(?,?,?,?,?,'',?,?,?,?,?,?) ON CONFLICT(business_id) DO "
                         "UPDATE SET sig=excluded.sig, at=excluded.at, totals=excluded.totals, error='', "
                         "exits=excluded.exits, v=excluded.v, "
                         "profitability=excluded.profitability, audit=excluded.audit, hz=excluded.hz, uh=excluded.uh, "
                         "short='{}'",
                         (bid, db.jdump(out.get("sig")), now, db.jdump(out.get("totals") or {}), now,
                          db.jdump(out.get("exits") or {}), out.get("v"), db.jdump(out.get("profitability") or {}),
                          db.jdump(out.get("audit") or {}), out.get("hz"), out.get("uh")))
            if isinstance(out.get("scores"), dict):
                conn.execute("UPDATE data_profile SET scores=? WHERE business_id=?",
                             (db.jdump({**out["scores"], "at": now}), bid))
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _error(bid: str, text: str) -> None:
    now = time.time()
    with _lock:
        seen = _said.get(bid)
        if seen and seen[0] == text and now - seen[1] < ERROR_EVERY:
            return
        if len(_said) > 500:
            _said.clear()
        _said[bid] = (text, now)
    try:
        events.emit("error", text[:600], business_id=bid)
    except Exception:
        pass



def totals(bid: str) -> dict | None:
    r = db.q1("SELECT sig, at, totals, v FROM data_profile WHERE business_id=?", (bid,))
    if not r or r.get("at") is None:
        return None
    t = db.jload(r.get("totals"), {})
    if not isinstance(t, dict) or not t:
        return None
    return {**t, "at": r["at"], "sig": db.jload(r.get("sig")), "v": int(r.get("v") or 1)}



UNSETTLED_TEXT = {
    "hatched": "Hatched T (above −{h}) are unsettled: P34 leaves those menus out until they are written off.",
    "hatched_learned": "Hatched T (above −{h}) are unsettled: their write-off is still ahead, and P34 learns those "
                       "menus as open outcomes.",
    "summary": " The summary counts the settled menus only: {n} labelled outcomes{apart}.",
    "summary_learned": " The summary counts every menu, the unsettled ones too.",
    "truncated": " Charts show the newest {shown} of {total} T values; the summary covers {covers}.",
    "covers_all": "all history",
    "covers_settled": "every settled menu",
    "rows_part": "{u} in unsettled menus",
    "split_pending": "which are unsettled is counted with the next history profile",
    "pending": " Which menus are unsettled is counted again with the next history profile; the summary waits for it.",
    "pending_empty": "The summary waits for the next history profile, which splits settled and unsettled menus.",
    "of_them": "{u} of them in unsettled menus (P34 leaves those out{until})",
    "of_them_learned": "{u} of them in unsettled menus (P34 learns those as open outcomes; the oldest stays unsettled "
                       "{until})",
    "tip_deals": "Deals in unsettled menus: {u} — P34 leaves them out until they are written off",
    "tip_deals_learned": "Deals in unsettled menus: {u} — P34 learns them as open outcomes",
    "settled_line": "Deals in settled menus",
    "settled_line_tip": "The dashed line: the deals of the settled menus, which P34 learns from; above it, the deals "
                        "of the unsettled menus, sent and left out until they are written off",
}


def anchor(bid: str, b: dict | None = None, sig: Any = None) -> float | None:
    try:
        s = sig if sig is not None else db.jload(
            (db.q1("SELECT sig FROM data_profile WHERE business_id=?", (bid,)) or {}).get("sig"), None)
        m = s[0] if isinstance(s, list) and s else None
        if isinstance(m, list) and len(m) >= 2 and isinstance(m[1], (int, float)) and not isinstance(m[1], bool):
            return float(m[1]) / 1e9
    except Exception:
        pass
    try:
        from . import unsettled
        return unsettled.anchor_of((b if b is not None else db.business(bid) or {}).get("folder"))
    except Exception:
        return None


def block(bid: str, b: dict | None = None, sig: Any = None) -> dict:
    """The `unsettled` block every payload that shows the profile's history carries: unsettled.info(b, anchor) — {horizon (h, None: nothing unsettled), t_hours, anchor, learned, words}."""
    from . import unsettled
    try:
        bb = b if b is not None else (db.business(bid) or {"id": bid})
        h = unsettled.horizon(bb)
        return unsettled.info(bb, anchor(bid, bb, sig) if h else None)
    except Exception:
        return {"horizon": None, "t_hours": None, "anchor": None, "learned": False, "words": unsettled.WORDS}


def marks(Ts: Any, blk: dict | None) -> list[dict]:
    Ts = list(Ts)
    settled = {"unsettled": False, "settles_at": None, "until": "", "counted": True, "past": False}
    try:
        import math

        from . import unsettled as U
        b = blk if isinstance(blk, dict) else {}
        h = b.get("horizon")
        late = p34.unsettled(Ts, h).tolist() if Ts else []
        if not any(late):
            return [dict(settled) for _ in Ts]
        hh, a, th = U.finite(h), U.finite(b.get("anchor")), U.finite(b.get("t_hours"))
        dated = bool(hh) and a is not None and bool(th) and th > 0
        counted, now = bool(b.get("learned")), time.time()
        out = []
        for T, u in zip(Ts, late):
            if not u:
                out.append(dict(settled))
                continue
            t = float(T)
            at = a + (t + hh) * th * 3600.0 if dated else None
            at = at if at is None or math.isfinite(at) else None
            until, past = U.until_of(t, h, at, b.get("t_hours"), now)
            out.append({"unsettled": True, "settles_at": at, "until": until, "counted": counted, "past": past})
        return out
    except Exception:
        from . import unsettled as U
        out = []
        for T in Ts:
            try:
                out.append(U.mark(T, blk))
            except Exception:
                out.append(dict(settled))
        return out


def known(part: Any, blk: dict | None) -> dict | None:
    h = (blk or {}).get("horizon")
    if not h:
        return {}
    return part if isinstance(part, dict) and part.get("h") == h else None


def _ints(d: Any, keys: tuple = CLASSES) -> dict:
    d = d if isinstance(d, dict) else {}
    return {k: int(d.get(k) or 0) for k in keys}


def split_totals(t: dict | None, blk: dict | None) -> dict:
    t = t if isinstance(t, dict) else {}

    def side(d: dict) -> dict:
        g = _ints(d.get("groups"))
        return {"rows": int(d.get("rows") or 0), "labelled": int(d.get("labelled") or 0),
                "menus": int(d.get("menus") or 0), "deals": int(d.get("deals") or sum(g.values())),
                "labels": _ints(d.get("labels")), "groups": g}
    total = side(t)
    h = (blk or {}).get("horizon")
    learned = bool((blk or {}).get("learned"))
    part = known(t.get("unsettled"), blk)
    if part is None or (h and not isinstance(part.get("settled"), dict)):
        return {"known": False, "learned": learned, "horizon": h, "total": total, "unsettled": None, "counted": None}
    un = side(part)
    counted = dict(total) if not h else side(part["settled"])
    if h and learned:
        counted = {k: ({c: v[c] + un[k][c] for c in CLASSES} if isinstance(v, dict) else v + un[k])
                   for k, v in counted.items()}
    return {"known": True, "learned": learned, "horizon": h, "total": total, "unsettled": un, "counted": counted}


def counted_view(d: Any, blk: dict | None) -> dict | None:
    if not isinstance(d, dict):
        return None
    h = (blk or {}).get("horizon")
    if not h or (blk or {}).get("learned"):
        return d
    st = d.get("settle")
    if not isinstance(st, dict) or st.get("h") != h:
        return None
    sp = d.get("settled")
    if sp is None:
        return d
    if not isinstance(sp, dict) or sp.get("error"):
        return None
    out = {**d, **sp}
    out["settled_view"] = True
    return out


def _totals_unsettled(bid: str) -> dict | None:
    try:
        r = db.q1("SELECT CASE WHEN json_valid(totals) THEN json_extract(totals, '$.unsettled') END u FROM "
                  "data_profile WHERE business_id=?", (bid,))
        u = db.jload((r or {}).get("u"), None)
    except Exception:
        return None
    return u if isinstance(u, dict) else None


def _counts(d: Any) -> dict[str, int]:
    """A stored {name: rows} as positive ints (a bool, a text, 0 dropped)."""
    return {str(k): int(v) for k, v in (d if isinstance(d, dict) else {}).items()
            if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def sale_methods_unsettled(bid: str) -> dict | None:
    u = _totals_unsettled(bid)
    if not isinstance(u, dict) or not isinstance(u.get("sale_methods"), dict):
        return None
    s = u.get("sales") if isinstance(u.get("sales"), dict) else {}
    return {"h": u.get("h"), "sale_methods": _counts(u["sale_methods"]),
            "rows": int(s.get("rows") or 0), "speculated": int(s.get("speculated") or 0)}


def method_rows_unsettled(bid: str) -> dict | None:
    u = _totals_unsettled(bid)
    if not isinstance(u, dict) or not isinstance(u.get("method_rows"), dict):
        return None
    return {"h": u.get("h"), "method_rows": _counts(u["method_rows"]), "method_prows": _counts(u.get("method_prows"))}


def audit_unsettled(bid: str) -> dict | None:
    try:
        r = db.q1("SELECT CASE WHEN json_valid(audit) THEN json_extract(audit, '$.unsettled') END u FROM "
                  "data_profile WHERE business_id=?", (bid,))
        u = db.jload((r or {}).get("u"), None)
    except Exception:
        return None
    return u if isinstance(u, dict) else None


def first_unsettled_T(bid: str, h: Any) -> float | None:
    from . import p34
    hh = p34._pos_int(h)
    if not hh:
        return None
    u = _totals_unsettled(bid)
    if isinstance(u, dict) and u.get("h") == hh and "first_T" in u:
        return _unsettled.finite(u["first_T"])
    try:
        r = db.q1("SELECT MIN(T) t FROM history_profile WHERE business_id=? AND T > ? AND T != 0", (bid, -hh))
    except Exception:
        return None
    v = (r or {}).get("t")
    return float(v) if isinstance(v, (int, float)) else None


def until_first(bid: str, blk: dict | None) -> str:
    try:
        from . import unsettled
        t = first_unsettled_T(bid, (blk or {}).get("horizon"))
        return unsettled.earliest_until([t], blk) if t is not None else ""
    except Exception:
        return ""


def profitability(bid: str, b: dict | None = None) -> dict:
    """The measured finite-profit summary and exact per-T groups; SQL/JSON only, never a table read in the app."""
    b = b if b is not None else (db.business(bid) or {})
    r = db.q1("SELECT at, sig, profitability FROM data_profile WHERE business_id=?", (bid,)) or {}
    data = db.jload(r.get("profitability"), {})
    if not isinstance(data, dict):
        data = {}
    summary = data.get("summary") if isinstance(data.get("summary"), dict) else None
    points = data.get("points") if isinstance(data.get("points"), list) else []
    total_points = int(data.get("total_points") or 0)
    blk = block(bid, b, db.jload(r.get("sig"), None))
    h = blk.get("horizon")
    if h:
        pm = iter(marks([p.get("T") for p in points if isinstance(p, dict)], blk))
        points = [{**p, **next(pm)} if isinstance(p, dict) else p for p in points]
    note = ("Historical option-row outcomes (all sources): profitable > 0, negative < 0; zero is included in the "
            "labelled denominator. Missing and nonfinite outcomes are excluded. These are historical labels, "
            "including calculated and speculated outcomes.")
    counted, unsettled_summary, split_known = summary, None, True
    covers = UNSETTLED_TEXT["covers_all"]
    learned = bool(blk.get("learned"))
    if h and summary is not None:
        part = known(data.get("settle"), blk)
        split = part is not None and isinstance(data.get("settled"), dict)
        note += " " + UNSETTLED_TEXT["hatched_learned" if learned else "hatched"].format(h=h)
        un = data.get("unsettled") if split and isinstance(data.get("unsettled"), dict) else {}
        unsettled_summary = un or None
        if learned:
            split_known = split
            counted = data["learned"] if split and isinstance(data.get("learned"), dict) else summary
            note += UNSETTLED_TEXT["summary_learned"]
        elif not split:
            counted, split_known = None, False
            note += UNSETTLED_TEXT["pending"]
        else:
            counted = data["settled"]
            covers = UNSETTLED_TEXT["covers_settled"]
            from . import unsettled as U
            note += UNSETTLED_TEXT["summary"].format(n=exact(counted.get("labelled")), apart=U.apart(un.get("labelled")))
    truncated = total_points > len(points)
    if truncated:
        note += (UNSETTLED_TEXT["truncated"].format(shown=f"{len(points):,}", total=f"{total_points:,}", covers=covers)
                 if counted is not None else f" Charts show the newest {len(points):,} of {total_points:,} T values.")
    untimed = int(data.get("untimed_rows") or 0)
    if untimed:
        note += f" {untimed:,} rows without a finite T are " + ("included in the summary only." if counted is summary
                                                                 else "not on the charts.")
    stale = bool(summary is not None and b.get("folder") and db.jload(r.get("sig")) != file_sigs(b["folder"]))
    if stale:
        note += " The data files changed since this profile; these statistics await the next measurement."
    out = {"summary": counted, "points": points, "unit": _unit(b), "as_of": r.get("at"),
           "total_points": total_points, "truncated": truncated, "untimed_rows": untimed, "stale": stale,
           "title": "Historical outcomes", "note": note,
           "empty": ("Profitability statistics are available after the next history profile." if summary is None else
                     "No finite labelled historical outcomes yet." if not summary.get("labelled") else
                     UNSETTLED_TEXT["pending_empty"] if counted is None else
                     "No historical outcomes with a finite T to plot." if not any(p.get("labelled") for p in points)
                     else None)}
    if h:
        out.update({"summary_all": summary, "summary_unsettled": unsettled_summary, "split_known": split_known,
                    "unsettled": blk})
    return out


def exits(bid: str) -> dict | None:
    r = db.q1("SELECT sig, at, exits FROM data_profile WHERE business_id=?", (bid,))
    if not r or r.get("at") is None:
        return None
    e = db.jload(r.get("exits"), {})
    if not isinstance(e, dict) or not e:
        return None
    return {**e, "at": r["at"], "sig": db.jload(r.get("sig"))}


def scores(bid: str) -> dict | None:
    r = db.q1("SELECT scores FROM data_profile WHERE business_id=?", (bid,))
    g = db.jload((r or {}).get("scores"), {})
    return g if isinstance(g, dict) and g else None


def audit(bid: str, *, stored: bool = False) -> dict | None:
    if stored:
        r = db.q1("SELECT sig, at, audit, v FROM data_profile WHERE business_id=?", (bid,))
        if not r or r.get("at") is None:
            return None
        a = db.jload(r.get("audit"), {})
        if not isinstance(a, dict) or not a:
            return None
        return {**a, "at": r["at"], "sig": db.jload(r.get("sig")), "pv": int(r.get("v") or 1)}
    j = _judged(bid)
    return j[0] if j else None


def audit_graded(bid: str) -> tuple[dict, list[dict[str, int]] | None] | None:
    return _judged(bid)


AUDIT_MEMO_N = 8
AUDIT_MEMO_BYTES = 64 << 20
_memo: dict[str, tuple[tuple, bytes]] = {}
_memo_lock = threading.Lock()


def _report_raw(bid: str) -> dict | None:
    """The newest labels report's row as stored ({id, doc}: its JSON text — labels.latest parses it), None without one (or without the table)."""
    try:
        return db.q1("SELECT id, doc FROM label_reports WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,))
    except Exception:
        return None


def _judged(bid: str) -> tuple[dict, list[dict[str, int]] | None] | None:
    import pickle

    from . import outcome_audit
    r = db.q1("SELECT sig, at, audit, v FROM data_profile WHERE business_id=?", (bid,))
    if not r or r.get("at") is None:
        return None
    raw = r.get("audit") or ""
    rep = _report_raw(bid) or {}
    rdoc = rep.get("doc") or ""
    key = (r["at"], r.get("v"), r.get("sig"), len(raw), hash(raw), rep.get("id"), len(rdoc), hash(rdoc),
           id(outcome_audit.method_grades), id(outcome_audit._graded), id(outcome_audit.by_evidence),
           id(outcome_audit.cross_check), id(outcome_audit.judged_split))
    with _memo_lock:
        hit = _memo.get(bid)
        if hit is not None and hit[0] == key:
            _memo[bid] = _memo.pop(bid)
            blob = hit[1]
        else:
            blob = None
    if blob is not None:
        return pickle.loads(blob)
    a = db.jload(raw, {})
    if not isinstance(a, dict) or not a:
        return None
    a = {**a, "at": r["at"], "sig": db.jload(r.get("sig")), "pv": int(r.get("v") or 1)}
    a, rows, applied, ok = _judge(bid, a, (db.jload(rdoc, {}) or {}) if rep else None)
    if applied and ok:
        blob = pickle.dumps((a, rows), protocol=pickle.HIGHEST_PROTOCOL)
        with _memo_lock:
            _memo.pop(bid, None)
            _memo[bid] = (key, blob)
            while len(_memo) > 1 and (len(_memo) > AUDIT_MEMO_N or
                                      sum(len(v[1]) for v in _memo.values()) > AUDIT_MEMO_BYTES):
                _memo.pop(next(iter(_memo)))
    return a, rows


def _judge(bid: str, a: dict, doc: dict | None) -> tuple[dict, list[dict[str, int]] | None, bool, bool]:
    from . import labels, outcome_audit
    if a.get("error"):
        return a, None, False, True
    short = outcome_audit.split_short(a.get("split"))
    if short:
        try:
            a = outcome_audit.judged_split(a)
        except Exception as e:
            events.emit("error", f"the outcome audit's split could not be judged again: {type(e).__name__}: {e}"[:600],
                        business_id=bid)
            a = {**a, "split": None}
    ch = a.get("checks")
    pairs = isinstance(ch, dict) and isinstance(ch.get("pairs"), list) and bool(ch["pairs"])
    grades = labels.declares_grades(bid)
    if not grades and not pairs:
        return a, None, short, True
    mg: Any = outcome_audit.MG_UNSET
    try:
        mg = outcome_audit.method_grades(a, doc)
    except Exception:
        pass
    rows, ok = None, True
    if grades:
        a, rows, ok = _by_evidence(bid, a, doc, mg)
    if pairs:
        a, ok2 = _cross_checked(bid, a, doc, mg)
        ok = ok and ok2
    return a, rows, True, ok


def _by_evidence(bid: str, a: dict, doc: dict | None, mg: Any) -> tuple[dict, list | None, bool]:
    from . import outcome_audit
    try:
        rows = outcome_audit._graded(a, doc, mg)
        return outcome_audit.by_evidence(a, doc, mg, rows=rows), rows, True
    except Exception as e:
        events.emit("error", f"the outcome audit's split by exit evidence failed: {type(e).__name__}: {e}"[:600],
                    business_id=bid)
        return a, None, False


def _cross_checked(bid: str, a: dict, doc: dict | None, mg: Any) -> tuple[dict, bool]:
    ch = a["checks"]
    try:
        from . import outcome_audit
        return {**a, "checks": {**ch, "methods": outcome_audit.cross_check(a, doc, mg)}}, True
    except Exception as e:
        events.emit("error", f"the outcome audit's cross-check could not be judged: {type(e).__name__}: {e}"[:600],
                    business_id=bid)
        return a, False


def audit_head(bid: str) -> dict | None:
    r = db.q1(f"SELECT at, v, error, json_extract(h, '$.err') aerr, json_extract(h, '$.vt') av FROM (SELECT at, v, "
              f"error, {_HEAD} h FROM data_profile WHERE business_id=?)", (bid,))
    if not r or r.get("at") is None:
        return None
    return {"at": float(r["at"]), "v": int(r.get("v") or 1), "has": r.get("av") is not None,
            "error": r.get("aerr") or None, "last_error": r.get("error") or None}


def audit_split(bid: str) -> dict | None:
    from . import labels, outcome_audit
    if labels.declares_grades(bid):
        return ((audit(bid) or {}).get("split") or None)
    r = db.q1(f"SELECT json_extract({_HEAD}, '$.sp') sp FROM data_profile WHERE business_id=?", (bid,))
    sp = db.jload(r["sp"], None) if r and r.get("sp") else None
    if outcome_audit.split_short(sp):
        return ((audit(bid) or {}).get("split") or None)
    return sp if isinstance(sp, dict) else None


def audit_sale_methods(bid: str) -> dict[str, int]:
    r = db.q1(f"SELECT json_extract({_HEAD}, '$.sm') sm FROM data_profile WHERE business_id=?", (bid,))
    sm = db.jload(r["sm"], None) if r and r.get("sm") else None
    if not isinstance(sm, dict):
        return {}
    return {str(k): int(v) for k, v in sm.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}


def exits_head(bid: str) -> dict | None:
    """{at, matched, rows} of the newest profile's Sales exits without reading their distributions (SQLite's json_extract) — what a check's staleness asks on every state(); None while none are measured."""
    r = db.q1("SELECT at, CASE WHEN json_valid(exits) THEN json_extract(exits, '$.matched') END matched, "
              "CASE WHEN json_valid(exits) THEN json_extract(exits, '$.rows') END rows FROM data_profile "
              "WHERE business_id=?", (bid,))
    if not r or r.get("at") is None or r.get("rows") is None:
        return None
    return {"at": float(r["at"]), "matched": int(r.get("matched") or 0), "rows": int(r["rows"])}


def _eps(x: float) -> float:
    """Float noise at `x`: two delays this close are one (1e-9 × max(1, |x|))."""
    return 1e-9 * max(1.0, abs(float(x)))


def _pos(i: int, m: int, rows: int) -> int:
    return (i * (rows - 1)) // max(1, m - 1) if rows else 0


def bounds_below(dist: dict, x: float) -> tuple[int, int]:
    """One class's Sales rows (profile_child._dist) whose delay is below `x` — by more than float noise (_eps): (at least, at most), equal when exact."""
    lim = float(x) - _eps(x)
    rows = int(dist.get("rows") or 0)
    if not rows:
        return 0, 0
    if dist.get("values") is not None:
        n = sum(int(c) for d, c in dist["values"] if d < lim)
        return n, n
    if dist.get("min") is not None and dist["min"] >= lim:
        return 0, 0
    if dist.get("max") is not None and dist["max"] < lim:
        return rows, rows
    head, tail = dist.get("head") or [], dist.get("tail") or []
    if head and head[-1][0] >= lim:
        n = sum(int(c) for d, c in head if d < lim)
        return n, n
    if tail and tail[0][0] < lim:
        n = rows - sum(int(c) for d, c in tail if d >= lim)
        return n, n
    q = dist.get("q") or []
    under = [i for i, v in enumerate(q) if v < lim]
    lo = max(sum(int(n) for _, n in head), _pos(under[-1], len(q), rows) if under else 0)
    hi = rows - sum(int(n) for _, n in tail)
    first = next((i for i, v in enumerate(q) if v >= lim), None)
    if first is not None:
        hi = min(hi, _pos(first, len(q), rows))
    return lo, max(lo, hi)


def bounds_above(dist: dict, x: float) -> tuple[int, int]:
    lim = float(x) + _eps(x)
    rows = int(dist.get("rows") or 0)
    if not rows:
        return 0, 0
    if dist.get("values") is not None:
        n = sum(int(c) for d, c in dist["values"] if d > lim)
        return n, n
    if dist.get("max") is not None and dist["max"] <= lim:
        return 0, 0
    if dist.get("min") is not None and dist["min"] > lim:
        return rows, rows
    head, tail = dist.get("head") or [], dist.get("tail") or []
    if tail and tail[0][0] <= lim:
        n = sum(int(c) for d, c in tail if d > lim)
        return n, n
    if head and head[-1][0] > lim:
        n = rows - sum(int(c) for d, c in head if d <= lim)
        return n, n
    q = dist.get("q") or []
    over = [i for i, v in enumerate(q) if v > lim]
    lo = max(sum(int(n) for _, n in tail), (rows - _pos(over[0], len(q), rows)) if over else 0)
    hi = rows - sum(int(n) for _, n in head)
    last = max((i for i, v in enumerate(q) if v <= lim), default=None)
    if last is not None:
        hi = min(hi, rows - _pos(last, len(q), rows))
    return lo, max(lo, hi)


def count_below(dist: dict, x: float) -> tuple[int, bool]:
    lo, hi = bounds_below(dist, x)
    return lo, lo == hi


def count_above(dist: dict, x: float) -> tuple[int, bool]:
    lo, hi = bounds_above(dist, x)
    return lo, lo == hi


def menus(bid: str, limit: int = CHART_MENUS, offset: int = 0, blk: dict | None = None) -> list[dict]:
    out = db.q("SELECT menu, T, rows, keys, value, observed, calculated, speculated, ours, unstated, profitability, t_inf, "
               + ", ".join(DEAL_COLS) + " FROM history_profile "
               "WHERE business_id=? ORDER BY T DESC, rowid ASC LIMIT ? OFFSET ?",
               (bid, max(0, int(limit)), max(0, int(offset))))
    ts = []
    for m in out:
        m["none"] = max(0, int(m["rows"] or 0) - sum(int(m[c] or 0) for c in CLASSES[:5]))
        d = [m.pop(c) for c in DEAL_COLS]
        m["deals"] = None if any(x is None for x in d) else {c: int(x) for c, x in zip(CLASSES, d)}
        stats = db.jload(m.pop("profitability"), {})
        m["profitability"] = stats if isinstance(stats, dict) and stats else None
        ti = m.pop("t_inf")
        ts.append(float("inf") * ti if m["T"] is None and ti in (1, -1) else m["T"])
    if isinstance(blk, dict) and blk.get("horizon"):
        for m, mk in zip(out, marks(ts, blk)):
            m.update(mk)
    return out


def sample_row(bid: str) -> dict:
    """The growth sample's profile columns (datastream._sample): the newest totals' classes and value, NULL before the first profile."""
    t = totals(bid) or {}
    lab = t.get("labels") or {}
    g = t.get("groups") if isinstance(t.get("groups"), dict) else None
    u = t.get("unsettled") if isinstance(t.get("unsettled"), dict) else None
    part = known(u, {"horizon": settle_horizon(bid)}) if u is not None and g else None
    return {**{col: lab.get(k) if t else None for col, k in SAMPLE_COLS},
            **{col: g.get(k) if g else None for col, k in DEAL_SAMPLE_COLS}, "history_value": t.get("value"),
            "unsettled_deals": int(part.get("deals") or 0) if part is not None else None}



def _short(n: Any) -> str:
    from .datastream import _short as s
    return s(n)


def _pct(a: Any, b: Any) -> str:
    from .fit_window import _pct as p
    return p(a, b) or "—"


def _parts(c: dict) -> dict:
    """A count by class (observed, calculated, …, none) as the five parts (observed & calculated together)."""
    return {"observed": int(c.get("observed") or 0) + int(c.get("calculated") or 0), "ours": int(c.get("ours") or 0),
            "speculated": int(c.get("speculated") or 0), "unstated": int(c.get("unstated") or 0),
            "none": int(c.get("none") or 0)}


def count(v: Any) -> str:
    return _short(int(v or 0))


def exact(v: Any) -> str:
    return f"{int(v or 0):,}"


def split(c: dict) -> list[str]:
    calc, unst = int(c.get("calculated") or 0), int(c.get("unstated") or 0)
    bits = [f"{count(c.get('observed'))} observed"]
    if calc:
        bits.append(f"{count(calc)} calculated")
    bits += [f"{count(c.get('speculated'))} speculated", f"{count(c.get('ours'))} ours"]
    if unst:
        bits.append(f"{count(unst)} not classified yet")
    return bits


def outcome_line(c: dict, unit: str = "rows") -> str:
    p = _parts(c)
    rows = sum(p.values())
    have = rows - p["none"]
    if not have:
        return f"no outcome in {count(rows)} {unit}" if rows else f"no history {unit}"
    return f"{count(have)} of {count(rows)} {unit} have an outcome — " + " · ".join(split(c))


def tile_sub(rows: Any, labeled: Any, t: dict | None) -> str:
    base = f"{round(100 * labeled / rows)}% of rows" if rows and labeled is not None else ""
    lab = (t or {}).get("labels") or {}
    if not lab:
        return base
    obs, calc, spec, ours = (int(lab.get(k) or 0) for k in ("observed", "calculated", "speculated", "ours"))
    if obs and calc and spec:
        bits = [f"{count(obs + calc)} observed or calculated"]
    else:
        bits = [f"{count(n)} {k}" for k, n in (("observed", obs), ("calculated", calc)) if n]
    if spec:
        bits = bits[:1] + [f"{count(spec)} speculated"]
    if ours and len(bits) < 2:
        bits.append(f"{count(ours)} ours")
    if not bits and lab.get("unstated"):
        bits = ["not classified yet"]
    return " · ".join(x for x in (base, *bits[:2]) if x)


def present(points: list[dict], parts: tuple = PARTS) -> list[dict]:
    """The parts that some point has (a chart's legend and tooltips never list a class that is not there)."""
    return [dict(p) for p in parts if any(int(x.get(p["id"]) or 0) > 0 for x in points)]


def _day_key(ts: float) -> str:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%d")


def _day_words(day: str) -> tuple[str, str]:
    d = dt.datetime.strptime(day, "%Y-%m-%d")
    return f"{d.day} {d.strftime('%b')}", f"{d.day} {d.strftime('%b %Y')}"


def _tip(head: str, c: dict, parts: list[dict], extra: list[str] | None = None, *, grouped: bool = False) -> list[str]:
    """A bar's tooltip: its head, then each part the chart has (`parts`) with its exact count (deals) and share of the bar, then `extra`."""
    p = c if grouped else _parts(c)
    rows = sum(p.values())
    lines = [head]
    for part in parts:
        v = p[part["id"]]
        lines.append(f"{part['label']}: {exact(v)}" + (f" ({_pct(v, rows)})" if rows else ""))
    return lines + (extra or [])


def _money(v: Any, b: dict | None) -> str:
    from . import money
    return money._money(v, money._cur(b or {})) if v is not None else "—"


def _unit(b: dict | None) -> dict:
    from . import money
    cur = money._cur(b or {})
    return {"prefix": "$", "suffix": ""} if cur == "USD" else {"prefix": "", "suffix": f" {cur}"}


_MOVES = (("observed", "observed"), ("calculated", "calculated"), ("speculated", "speculated"), ("ours", "ours"),
          ("unstated", "not classified"), ("none", "without an outcome"))


def _classes_of(pt: dict) -> dict:
    """A point's deals by class, observed apart from calculated (a point's `observed` is the part: both)."""
    calc = int(pt.get("calculated") or 0)
    return {"observed": int(pt.get("observed") or 0) - calc, "calculated": calc,
            **{k: int(pt.get(k) or 0) for k in ("speculated", "ours", "unstated", "none")}}


def labels_chart(bid: str, days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    blk = block(bid)
    hz = bool(blk.get("horizon"))
    cols = ", ".join(col for col, _ in DEAL_SAMPLE_COLS)
    rows = db.q(f"SELECT ts, {cols}, history_value, unsettled_deals FROM data_samples WHERE business_id=? AND ts>=? "
                "AND none_deals IS NOT NULL ORDER BY ts, id", (bid, now - float(days) * 86400))
    by_day: dict[str, dict] = {}
    for r in rows:
        c = {k: int(r[col] or 0) for col, k in DEAL_SAMPLE_COLS}
        by_day[_day_key(r["ts"])] = {"ts": float(r["ts"]), "c": c, "value": r["history_value"],
                                     "u": r.get("unsettled_deals")}
    t = totals(bid)
    sp_now = split_totals(t, blk) if t else None
    if t and isinstance(t.get("groups"), dict):
        by_day[_day_key(now)] = {"ts": now, "c": {k: int(t["groups"].get(k) or 0) for k in CLASSES},
                                 "value": t.get("value"),
                                 "u": sp_now["unsettled"]["deals"] if sp_now and sp_now["known"] else None}
    points = []
    for day in sorted(by_day):
        d = by_day[day]
        p = _parts(d["c"])
        xlab, long = _day_words(day)
        u = int(d["u"]) if hz and isinstance(d.get("u"), (int, float)) else None
        points.append({"day": day, "ts": dt.datetime.strptime(day, "%Y-%m-%d").replace(
            tzinfo=dt.timezone.utc).timestamp(), "xlab": xlab, "long": long, **p,
            "calculated": int(d["c"].get("calculated") or 0), "deals": sum(p.values()), "value": d["value"],
            **({"unsettled": u, "settled_deals": max(0, sum(p.values()) - u) if u is not None else None}
               if hz else {})})
    legend = present(points)
    learned = bool(blk.get("learned"))
    for pt in points:
        pt["tip"] = _tip(f"{pt.pop('long')} — {exact(pt['deals'])} deals", by_day[pt["day"]]["c"], legend,
                         [UNSETTLED_TEXT["tip_deals_learned" if learned else "tip_deals"].format(
                             u=exact(pt["unsettled"]))] if pt.get("unsettled") else None)
    title = "Outcomes by source over time"
    tip = ("The history's deals (data/menus) by how their outcome was obtained, one bar a day (UTC): the last hourly "
           "sample of the day, today's from the newest profile. " + DEAL_RULE + " Observed & calculated, ours and "
           "speculated outcomes go to P34 (speculated only under “All outcomes”); deals with no outcome stay in the "
           "history without one.")
    settled_line = ({"label": UNSETTLED_TEXT["settled_line"], "tip": UNSETTLED_TEXT["settled_line_tip"]}
                    if not learned and any(pt.get("unsettled") for pt in points) else None)
    part_f = {"unsettled": blk, "settled_line": settled_line} if hz else {}
    if not points:
        empty = ("The chart starts with the history's first profile — measured in the background within 30 minutes "
                 "of a change to data/menus.")
        return {"id": "labels", "title": title, "tip": tip, "parts": [dict(p) for p in PARTS], "legend": [],
                "points": [], "latest": None, "change": "", "empty": empty, "aria": f"{title}: {empty}", "days": days,
                **part_f}
    last = points[-1]
    latest_c = by_day[last["day"]]["c"]
    values = [{"id": part["id"], "label": part["label"], "value": last[part["id"]],
               "text": f"{count(last[part['id']])} ({_pct(last[part['id']], last['deals'])})"} for part in legend]
    change = ""
    if len(points) > 1:
        a, z = _classes_of(points[0]), _classes_of(last)
        moves = [f"{'+' if z[k] > a[k] else '−'}{count(abs(z[k] - a[k]))} {w}" for k, w in _MOVES if z[k] != a[k]]
        change = (f"since {points[0]['xlab']}: " + ", ".join(moves)) if moves else f"unchanged since {points[0]['xlab']}"
    label = outcome_line(latest_c, "deals")
    if last.get("unsettled"):
        first = until_first(bid, blk)
        n_m = sp_now["unsettled"]["menus"] if sp_now and sp_now["known"] else 2
        label += " · " + (UNSETTLED_TEXT["of_them_learned"].format(u=count(last["unsettled"]),
                                                                   until=first or _unsettled.WORDS["until_one"])
                          if learned else UNSETTLED_TEXT["of_them"].format(u=count(last["unsettled"]),
                                                                           until=_unsettled.out_until(first, n_m)))
    return {"id": "labels", "title": title, "tip": tip, "parts": [dict(p) for p in PARTS], "legend": legend,
            "colour_by": dict(COLOUR_BY["class"]), "points": points, "latest": {"label": label, "values": values},
            "change": change, "empty": None,
            "aria": f"{title}, {len(points)} day{'' if len(points) == 1 else 's'}: now {label}"
            + (f"; {change}" if change else ""), "days": days, **part_f}


EXPLORE = {"label": "Explore these menus",
           "tip": ("Open the History tab: the historical menus as P34 was sent them for the model in use, each "
                   "menu's deals with their outcomes and what sold (its Next build: the menus the next fit sends "
                   "P34) — click a bar to open that menu"),
           "hint_mouse": "click one to open that menu", "hint_touch": "tap it again to open that menu"}


def explore_link(bid: str) -> dict:
    """The Data tab's link to the History tab's explorer (history_menus.py): {label, tip, href}; the chart's bars add `?hmenu=<menu>`."""
    return {**EXPLORE, "href": f"#/b/{bid}/history_menus"}


def history_chart(bid: str, limit: int = CHART_MENUS, b: dict | None = None) -> dict:
    from . import unsettled as U
    b = b if b is not None else (db.business(bid) or {})
    t = totals(bid)
    blk = block(bid, b, (t or {}).get("sig"))
    learned = bool(blk.get("learned"))
    hz = bool(blk.get("horizon"))
    ms = [m for m in reversed(menus(bid, limit, blk=blk)) if m["deals"] is not None]
    title = "Historical menus — size, value and outcomes"
    tip = ("Each historical menu of data/menus (the newest on the right): its deals by how their outcome was "
           "obtained, and the value of its options — the cost of every deal at its largest quantity (unit_cost × the "
           "largest qty, summed over its deals). " + DEAL_RULE + " From the newest profile, measured in the "
           "background when the history changes.")
    panes = [{"id": "deals", "label": "Deals by outcome", "tip": "Each menu's deals (distinct keys), each once"},
             {"id": "value", "label": "Value of its options", "tip": "Σ over its deals of unit_cost × the largest qty",
              "unit": _unit(b)}]
    ev = None
    if ms:
        try:
            from . import outcome_audit
            ev = outcome_audit.evidence_menus(bid)
        except Exception as e:
            events.emit("error", f"the history chart's exit evidence could not be read: {type(e).__name__}: {e}"[:600],
                        business_id=bid)
        if ev and not all(str(m["menu"]) in ev[0] for m in ms):
            ev = None
    by_parts = EVIDENCE_PARTS if ev else PARTS
    base = {"id": "history", "title": title, "tip": tip + (EVIDENCE_NOTE if ev else ""),
            "parts": [dict(p) for p in by_parts], "panes": panes, "explore": explore_link(bid),
            "by": "evidence" if ev else "class", "colour_by": dict(COLOUR_BY["evidence" if ev else "class"]),
            **({"unsettled": blk} if hz else {})}
    if not ms:
        empty = ("The chart starts with the history's first profile — measured in the background within 30 minutes "
                 "of a change to data/menus." if not t else
                 "The chart counts each menu's deals from the history's next profile — measured in the background "
                 "within 30 minutes." if menus(bid, 1) else "The history has no historical menus with an id.")
        return {**base, "legend": [], "points": [], "latest": None, "totals_label": "", "shown_label": "",
                "scroll": None, "empty": empty, "split": None, "aria": f"{title}: {empty}",
                "as_of": (t or {}).get("at")}
    legend = (present([ev[0][str(m["menu"])] for m in ms], EVIDENCE_PARTS) if ev else
              present([_parts(m["deals"]) for m in ms]))
    points = []
    for m in ms:
        tl = f"T {m['T']:g}" if m["T"] is not None else ""
        d = m["deals"]
        e = ev[0][str(m["menu"])] if ev else None
        n = sum(e.values()) if e else sum(d.values())
        head = f"Menu {m['menu']}" + (f" ({tl})" if tl else "") + f" — {exact(n)} deals"
        extra = [f"Value of its options: {_money(m['value'], b)}"]
        if m.get("unsettled"):
            extra.append(U.tip_words(m, blk))
        points.append({"menu": m["menu"], "T": m["T"], "xlab": [f"menu {m['menu']}", tl], "rows": m["rows"],
                       "keys": m["keys"], "deals": n, "value": m["value"], "value_text": _money(m["value"], b),
                       **({k: int(v) for k, v in e.items()} if e else
                          {**_parts(d), "calculated": int(d["calculated"] or 0)}),
                       **({k: m.get(k) for k in ("unsettled", "settles_at", "until", "counted", "past")} if hz
                          else {}),
                       "tip": _tip(head, e, legend, extra, grouped=True) if e else _tip(head, d, legend, extra)})
    new = ms[-1]
    nd = sum(new["deals"].values())
    latest = (f"Newest menu {new['menu']}: {count(nd)} deals · {_pct(nd - new['deals']['none'], nd)} with an "
              f"outcome")
    if new.get("unsettled"):
        latest += f" · {U.WORDS['chip']} {new.get('until') or ''}".rstrip()
    totals_label = ""
    if t:
        avg = per_menu_value(t)
        sp = split_totals(t, blk)
        menus_words = f"{count(t.get('menus'))} historical menus"
        rows_words = f"{count(t.get('rows'))} option rows"
        if hz and sp["known"] and sp["unsettled"]["menus"]:
            u_m = sp["unsettled"]["menus"]
            s_m = sp["counted"]["menus"] - (u_m if learned else 0)
            first = until_first(bid, blk)
            menus_words += " (" + U.split_words(s_m, u_m, first, learned) + ")"
        if hz and sp["known"] and sp["unsettled"]["rows"]:
            rows_words += " (" + UNSETTLED_TEXT["rows_part"].format(u=count(sp["unsettled"]["rows"])) + ")"
        elif hz and not sp["known"]:
            menus_words += " (" + UNSETTLED_TEXT["split_pending"] + ")"
        totals_label = (f"{menus_words} · {rows_words} · "
                        f"{count(t.get('keys'))} deals" + (f" · {_money(avg, b)} of options a menu on average"
                                                          if avg is not None else ""))
    try:
        from . import outcome_audit
        split = outcome_audit.chart_split(bid, [p["menu"] for p in points], ev[1] if ev else None)
    except Exception:
        split = None
    n_all = (t or {}).get("menus") or len(ms)
    shown = f"the newest {len(ms):,} of {n_all:,} menus" if n_all > len(ms) else f"all {len(ms):,} menus"
    scroll = {"first": max(1, n_all - len(ms) + 1),
              "words": "menus {a}–{b} of " + (f"{n_all:,} (the newest {len(ms):,} drawn)" if n_all > len(ms)
                                               else f"{n_all:,}"),
              "older": "scroll for older", "newer": "scroll for newer", "more": "scroll for more"}
    return {**base, "legend": legend, "points": points, "latest": {"label": latest}, "totals_label": totals_label,
            "shown_label": shown, "scroll": scroll, "empty": None, "split": split,
            "aria": f"{title}, {shown}: {latest}" + (f"; {totals_label}" if totals_label else ""),
            "as_of": (t or {}).get("at")}


def per_menu_value(t: dict | None) -> float | None:
    """The value of a historical menu's options on average (the totals' value over the menus that have one) — the sum over all menus counts the same deals again in every menu, so the card never says it."""
    t = t or {}
    v, n = t.get("value"), t.get("value_menus") or t.get("menus")
    if not isinstance(v, (int, float)) or not n:
        return None
    return float(v) / int(n)


def newest_menu_value(bid: str) -> float | None:
    """The value of the newest historical menu's options (the newest profile)."""
    m = menus(bid, 1)
    return float(m[0]["value"]) if m and m[0].get("value") is not None else None



FAILING_AFTER_S = 6 * 3600


def screen(bid: str, now: float | None = None) -> dict | None:
    """reconcile.screen's labels.profile: when the newest profile was measured and why the last pass failed (None before any pass)."""
    now = now or time.time()
    r = db.q1("SELECT at, tried_at, error FROM data_profile WHERE business_id=?", (bid,))
    if not r:
        return None
    return {"age_s": int(now - float(r["at"])) if r.get("at") else None,
            "tried_s": int(now - float(r["tried_at"])) if r.get("tried_at") else None, "error": r.get("error") or None}


def failing(bid: str, now: float | None = None) -> dict | None:
    r = db.q1("SELECT at, tried_at, error FROM data_profile WHERE business_id=?", (bid,))
    if not r or not r.get("error") or not r.get("tried_at"):
        return None
    at, tried = float(r["at"]) if r.get("at") else None, float(r["tried_at"])
    if at is not None and tried - at <= FAILING_AFTER_S:
        return None
    if at is None and (now or time.time()) - tried < 3600 and not str(r["error"]).startswith("the data profile"):
        return None
    return {"error": str(r["error"])[:400], "tried_at": tried, "at": at}


def review(b: dict, now: float) -> list[dict]:
    """reconcile.check_data_profile_failing's finding — reported only: the pass is tried again by itself."""
    from . import flags
    from .datastream import _ago
    if not flags.data_on(b):
        return []
    f = failing(b["id"], now)
    if not f:
        return []
    shown = f"the counts and charts show the profile of {_ago(f['at'], now)}" if f["at"] else \
        "the Data tab has no counts by class and no outcome charts yet"
    return [{"check": "data_profile_failing", "problem": "The history's profile (sizes, values, outcomes by class) fails",
             "evidence": f"its last pass {_ago(f['tried_at'], now)}: {f['error']}; {shown}",
             "fix": "none — it is tried again by itself at most every 30 minutes while data/menus or data/sales "
                    "changed; the reason is in the console",
             "applied": False}]
