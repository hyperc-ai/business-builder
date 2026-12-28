from __future__ import annotations

import datetime as dt
import math
import os
import pathlib
import shutil
import threading
import time
import traceback
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import db, events
from . import workflow_schema

router = APIRouter()

TICK_EVERY_S = 600
DAILY_EVERY_S = 86400
DATA_SAMPLES_KEEP_DAYS = 90
BATCH_SAMPLES_KEEP_DAYS = 400
MENU_RUNS_KEEP = 60
MENU_RUNS_KEPT_FILES = ("MENU.md", "NOTES.md")
EXPIRED_NOTE = "cart expired — the market session it was built for has passed"
CART_STATUSES = ("proposed", "cart_ready")
SETTINGS = {
    "cart_ttl_hours": (24, 1, 720, False),
    "stale_position_days": (3, 1, 90, False),
    "tabs_autoclose_minutes": (30, 0, 10080, True),
    "tabs_max_open": (12, 3, 50, True),
    "escalation_answer_days": (7, 1, 365, False),
    "escalation_answers_max": (5, 1, 50, True),
    "fit_attempt_days": (7, 1, 365, False),
    "fit_attempts_max": (5, 1, 50, True),
    "order_hold_days": (14, 1, 365, False),
    "menu_steps_back_max": (3, 1, 10, True),
    "menu_no_fit_streak": (6, 1, 50, True),
}

_lock = threading.RLock()
_last_tick = 0.0
_last_daily = 0.0



def setting(key: str) -> float | int:
    default, lo, hi, whole = SETTINGS[key]
    try:
        v = float(db.get_setting(key, default))
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    v = min(max(v, lo), hi)
    return int(round(v)) if whole or v.is_integer() else v


def settings() -> dict:
    return {k: setting(k) for k in SETTINGS}


def validate_settings(body: dict) -> dict:
    """The cleaned values, or ValueError naming the first bad key (nothing is half-saved)."""
    if not isinstance(body, dict):
        raise ValueError("expected an object of settings")
    clean = {}
    for k, v in body.items():
        if k not in SETTINGS:
            raise ValueError(f"unknown setting {k}; allowed {list(SETTINGS)}")
        _, lo, hi, whole = SETTINGS[k]
        try:
            if isinstance(v, bool) or v is None:
                raise TypeError
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} must be a number") from None
        if not math.isfinite(f) or not lo <= f <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi}")
        if whole and f != int(f):
            raise ValueError(f"{k} must be a whole number")
        clean[k] = int(f) if whole else f
    return clean


@router.get("/api/cleanup/settings")
def get_settings():
    return settings()


@router.post("/api/cleanup/settings")
def post_settings(body: dict = Body(...)):
    try:
        clean = validate_settings(body)
    except ValueError as e:
        raise HTTPException(422, str(e))
    for k, v in clean.items():
        db.set_setting(k, v)
    events.state(None, "cleanup")
    return settings()



def parse_ts(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    else:
        s = str(v).strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            try:
                d = dt.datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s)
            except ValueError:
                return None
            return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not math.isfinite(f) or f <= 0:
        return None
    return f / 1000 if f > 1e11 else f


def _utc(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts))


def _num(v: float) -> str:
    return f"{v:g}"


def _names() -> dict:
    return {b["id"]: b["name"] for b in db.q("SELECT id, name FROM businesses")}


def cart_until(created_at: Any, meta: Any, now: float | None = None, ttl: float | None = None) -> tuple[float, str]:
    meta = meta if isinstance(meta, dict) else {}
    vu = parse_ts(meta.get("valid_until"))
    if vu is not None:
        return vu, "valid_until"
    ttl = float(setting("cart_ttl_hours")) * 3600 if ttl is None else ttl
    return float(created_at or now or time.time()) + ttl, "ttl"


def due_carts(now: float) -> list[dict]:
    ttl = float(setting("cart_ttl_hours")) * 3600
    out = []
    marks = ",".join("?" for _ in CART_STATUSES)
    for t in db.q(f"SELECT id, business_id, status, title, note, created_at, meta FROM trades WHERE status IN ({marks}) "
                  "ORDER BY id", CART_STATUSES):
        meta = db.jload(t["meta"], {})
        meta = meta if isinstance(meta, dict) else {}
        until, by = cart_until(t["created_at"], meta, now, ttl)
        if now > until:
            out.append({**t, "meta": meta, "until": until, "by": by})
    return out


def expire_carts(now: float | None = None, dry: bool = False) -> list[dict]:
    """Proposals and carts past their validity become `expired` (never deleted)."""
    from . import portfolio
    now = now or time.time()
    with _lock:
        rows = due_carts(now)
        if dry or not rows:
            return rows
        names, per_biz, moved = _names(), {}, []
        for t in rows:
            note = EXPIRED_NOTE + (f"\n\n{t['note']}" if t["note"] else "")
            if not portfolio.move(t["id"], CART_STATUSES, "expired", note=note, updated_at=now,
                                  meta_merge={"expired": {"at": now, "by": t["by"], "valid_until": t["until"],
                                                          "status_before": t["status"]}}):
                continue
            moved.append(t)
            per_biz.setdefault(t["business_id"], []).append(t)
            try:
                portfolio._dismiss_questions(t["business_id"], t["id"], "expired")
            except Exception as e:
                events.emit("error", f"the questions of expired portfolio #{t['id']} stay open: {e}",
                            business_id=t["business_id"])
        for bid, ts in per_biz.items():
            for t in ts:
                what = "a ready cart" if t["status"] == "cart_ready" else "a proposal"
                when = (f"after its valid-until ({_utc(t['until'])})" if t["by"] == "valid_until" else
                        f"{_num(float(setting('cart_ttl_hours')))} h after it was proposed")
                events.emit("supervisor", f"trade #{t['id']} expired: still {what} {when} — the market session it "
                                          "was built for has passed", business_id=bid)
            one = len(ts) == 1
            which = f"portfolio #{ts[0]['id']}" if one else \
                f"{len(ts)} portfolios (" + ", ".join(f"#{t['id']}" for t in ts) + ")"
            db.notify(bid, "info", f"“{names.get(bid, bid)}”: {which} expired before anyone marked "
                                   f"{'it' if one else 'them'} placed — the market session "
                                   f"{'it was' if one else 'they were'} built for has passed. If you paid or placed "
                                   f"{'it' if one else 'one'} anyway, press “I placed this order” on its card: "
                                   f"{'it stays' if one else 'they stay'} under “Needs you” on the Portfolios tab for "
                                   f"{_num(float(portfolio.EXPIRED_NEEDS_YOU_H))} h. If not, press “Assemble a new "
                                   "menu now” on the Menus tab for a fresh one.")
            events.state(bid, "trades")
            events.state(bid, "portfolios")
        return moved


def due_positions(now: float) -> list[dict]:
    age = float(setting("stale_position_days")) * 86400
    out = []
    for p in db.q("SELECT id, business_id, market_ref, settles_at, updated_at FROM positions WHERE status='open'"):
        settles = parse_ts(p["settles_at"])
        if settles is not None and settles < now - age and float(p["updated_at"] or 0) < now - age:
            out.append({**p, "settles": settles})
    return out


def mark_stale_positions(now: float | None = None, dry: bool = False) -> list[dict]:
    """Open positions long past settlement with no update become `stale`; the business's trade monitor is run now to reconcile them."""
    now = now or time.time()
    with _lock:
        rows = due_positions(now)
        if dry or not rows:
            return rows
        names, per_biz = _names(), {}
        days = _num(float(setting("stale_position_days")))
        for p in rows:
            db.x("UPDATE positions SET status='stale' WHERE id=? AND status='open'", (p["id"],))
            per_biz.setdefault(p["business_id"], []).append(p)
        for bid, ps in per_biz.items():
            mons = db.q("SELECT id FROM monitors WHERE business_id=? AND kind='trade_status' AND status='active'", (bid,))
            if mons:
                db.x("UPDATE monitors SET next_at=? WHERE business_id=? AND kind='trade_status' AND status='active'",
                     (now, bid))
                events.state(bid, "monitors")
            for p in ps:
                events.emit("supervisor", f"position {p['market_ref'] or p['id']} should have settled "
                                          f"{_utc(p['settles'])} but has had no update for {days}+ days — marked stale; "
                            + ("the trade monitor runs now to reconcile it with the market"
                               if mons else "no trade monitor is registered to reconcile it"), business_id=bid)
            refs = ", ".join(str(p["market_ref"] or p["id"]) for p in ps[:6]) + (" …" if len(ps) > 6 else "")
            what = f"position {refs} is" if len(ps) == 1 else f"{len(ps)} positions ({refs}) are"
            db.notify(bid, "warn", f"“{names.get(bid, bid)}”: {what} past settlement with no update for {days}+ days "
                                   "— marked stale. " + (
                                       "The robot's trade monitor runs now to check with the market; no profit or loss "
                                       "is assumed until it reports." if mons else
                                       "No trade monitor is set up for this business — ask the robot to check it with "
                                       "the market; no profit or loss is assumed until then."))
            events.state(bid, "trades")
        return rows



def prune_data_samples(now: float | None = None, dry: bool = False) -> int:
    now = now or time.time()
    cut = now - DATA_SAMPLES_KEEP_DAYS * 86400
    with _lock:
        n = sum(int((db.q1(f"SELECT COUNT(*) n FROM {t} WHERE ts<?", (cut,)) or {}).get("n") or 0)
                for t in ("data_samples", "collector_samples"))
        if n and not dry:
            db.x("DELETE FROM data_samples WHERE ts<?", (cut,))
            db.x("DELETE FROM collector_samples WHERE ts<?", (cut,))
        return n


def prune_batch_samples(now: float | None = None, dry: bool = False) -> int:
    """The Home dashboard's sell-through samples (money.batch_samples) older than BATCH_SAMPLES_KEEP_DAYS are deleted — never a portfolio's newest (the next sample is compared with it)."""
    from . import money
    now = now or time.time()
    with _lock:
        return money.prune(now - BATCH_SAMPLES_KEEP_DAYS * 86400, dry=dry)


def _tree_bytes(p: pathlib.Path) -> int:
    """Bytes under p, never following a link (a link counts as itself)."""
    try:
        if p.is_symlink() or not p.is_dir():
            return p.lstat().st_size
        total = 0
        for root, _dirs, files in os.walk(p, followlinks=False):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def due_menu_runs(archived: bool = False, keep: int | None = None) -> list[dict]:
    keep = MENU_RUNS_KEEP if keep is None else int(keep)
    out = []
    for r in db.q("SELECT m.business_id, b.folder FROM menus m JOIN businesses b ON b.id=m.business_id "
                  f"WHERE b.status{'=' if archived else '!='}'archived' GROUP BY m.business_id HAVING COUNT(*)>?",
                  (keep,)):
        if not r["folder"]:
            continue
        base = pathlib.Path(r["folder"])
        runs_dir = base / "menu_runs"
        if runs_dir.is_symlink() or not runs_dir.is_dir():
            continue
        for m in db.q("SELECT id, seq, folder FROM menus WHERE business_id=? AND folder!='' ORDER BY seq DESC "
                      "LIMIT -1 OFFSET ?", (r["business_id"], keep)):
            d = base / m["folder"]
            if d.parent != runs_dir or d.is_symlink() or not d.is_dir():
                continue
            try:
                gone = [e for e in d.iterdir()
                        if not (e.name in MENU_RUNS_KEPT_FILES and e.is_file() and not e.is_symlink())]
            except OSError:
                continue
            if gone:
                out.append({"business_id": r["business_id"], "menu_id": m["id"], "seq": m["seq"], "path": d,
                            "entries": gone, "bytes": sum(_tree_bytes(e) for e in gone)})
    return out


def trim_menu_runs(now: float | None = None, dry: bool = False, sizes: dict | None = None,
                   archived: bool = False, keep: int | None = None) -> int:
    keep = MENU_RUNS_KEEP if keep is None else int(keep)
    with _lock:
        rows = due_menu_runs(archived, keep)
        for r in rows:
            if sizes is not None:
                sizes["menu_runs"] = sizes.get("menu_runs", 0) + r["bytes"]
            if dry:
                continue
            for e in r["entries"]:
                try:
                    if e.is_dir() and not e.is_symlink():
                        shutil.rmtree(e)
                    else:
                        e.unlink(missing_ok=True)
                except OSError:
                    pass
        if rows and not dry:
            for bid in sorted({r["business_id"] for r in rows}):
                n = sum(1 for r in rows if r["business_id"] == bid)
                events.emit("system", f"housekeeping: {n} old menu folder(s) trimmed to MENU.md and NOTES.md "
                                      f"(the newest {keep} stay whole)", business_id=bid)
        return len(rows)


def prune_data_cleanups(now: float | None = None) -> int:
    from . import data_clean
    with _lock:
        return int(data_clean.prune(now) or 0)


def prune_exit(now: float | None = None, dry: bool = False) -> int:
    from . import execution
    with _lock:
        return int(execution.prune(now, dry=dry) or 0)


def prune_embeddings(now: float | None = None) -> int:
    """The embeddings cache of every business folder (embeddings.prune: past its TTL, then the least recently used past its size bound — the file counts to the member's data quota)."""
    from . import embeddings
    try:
        return int(embeddings.prune(now) or 0)
    except Exception as e:
        events.emit("error", f"the embeddings caches could not be pruned: {type(e).__name__}: {e}")
        return 0


def prune_process(now: float | None = None, dry: bool = False) -> int:
    from . import bizproc_ops
    with _lock:
        return int(bizproc_ops.prune(now, dry=dry) or 0)


def daily(now: float | None = None) -> dict:
    now = now or time.time()
    return {"data_samples": prune_data_samples(now), "batch_samples": prune_batch_samples(now),
            "menu_runs": trim_menu_runs(now), "data_cleanups": prune_data_cleanups(now), "exit": prune_exit(now),
            "process": prune_process(now), "embeddings": prune_embeddings(now)}


def tick() -> dict | None:
    global _last_tick, _last_daily
    try:
        now = time.time()
        if now - _last_tick < TICK_EVERY_S:
            return None
        _last_tick = now
        from . import attempts, hyperc_answers, menus
        out = {"carts_expired": len(expire_carts(now)), "positions_stale": len(mark_stale_positions(now)),
               "answers_archived": len(hyperc_answers.archive_due(now)),
               "menus_expired": len(menus.expire_due(now)), "attempts_forgotten": len(attempts.archive_due(now)),
               "kept_fits_capped": len(menus.cap_released_fits(now))}
        if now - _last_daily >= DAILY_EVERY_S:
            _last_daily = now
            daily(now)
        return out
    except Exception:
        try:
            events.emit("error", "cleanup tick failed:\n" + traceback.format_exc()[-1500:])
        except Exception:
            pass
        return None



def _labels() -> list[tuple[str, str]]:
    from . import orchestrator as o
    from . import maintenance, p34_request, ram
    s = settings()
    return [
        ("runs_closed", f"Thinking tabs of robot runs that ended more than {o.RUNS_CLOSE_AFTER_HOURS} h ago "
                        "(closed — they stay in History)"),
        ("carts_expired", "Trade proposals and carts past their validity — the robot's valid-until, else "
                          f"{_num(float(s['cart_ttl_hours']))} h (marked expired, never deleted)"),
        ("positions_stale", f"Open positions more than {_num(float(s['stale_position_days']))} days past settlement "
                            "with no update (marked stale; the trade monitor reconciles them)"),
        ("answers_archived", "The HyperC team's escalation answers out of the robots' context — older than "
                             f"{_num(float(s['escalation_answer_days']))} days, or beyond the newest "
                             f"{int(s['escalation_answers_max'])} of a business (archived, never deleted)"),
        ("menus_expired", "Open menus past their expiry — the prices they were built on are gone (marked expired, "
                          "never deleted)"),
        ("attempts_forgotten", "Fit attempts out of the robots' context — older than "
                               f"{_num(float(s['fit_attempt_days']))} days, or beyond the newest "
                               f"{int(s['fit_attempts_max'])} of a business (never deleted)"),
        ("data_samples", f"Data growth samples and collector run records older than {DATA_SAMPLES_KEEP_DAYS} days "
                         "(the data versions are kept)"),
        ("batch_samples", f"Home dashboard sell-through samples older than {BATCH_SAMPLES_KEEP_DAYS} days (each "
                          "portfolio keeps its newest)"),
        ("menu_runs", f"Robot working files of menus older than a business's newest {MENU_RUNS_KEEP} (each keeps its "
                      "MENU.md and NOTES.md)"),
        ("events", f"Console lines older than {o.EVENTS_KEEP_DAYS} days (errors and escalations are kept)"),
        ("notifications", f"Notifications older than {o.NOTIFICATIONS_KEEP_DAYS} days (unread ones after "
                          f"{o.NOTIFICATIONS_UNREAD_KEEP_DAYS} days)"),
        ("logs", f"Robot error logs older than {o.LOGS_KEEP_DAYS} days"),
        ("screenshots", f"Browser screenshots older than {o.SCREENSHOTS_KEEP_DAYS} days"),
        ("rollouts", f"Robot conversation files older than {o.ROLLOUTS_KEEP_DAYS} days (not ones a robot may "
                     "still resume)"),
        ("browser_profiles", "Browser profiles (cookies, logins) of businesses that no longer exist"),
        ("scratch", f"Robots' scratch files (their temp folder) not changed for {ram.SCRATCH_KEEP_DAYS} days, and "
                    "those of businesses that no longer exist"),
        (p34_request.KIND, "Prepared P34 requests (what the app sent to P34) that nothing uses any more — each "
                           "business keeps its newest, those its model in use, its P34 contexts, the fits P34 is "
                           "still running and its live portfolios were built from, and any changed in the last "
                           f"{p34_request.KEEP_RECENT_S // 3600} h; with under "
                           f"{p34_request.LOW_DISK_FREE / 1e9:.0f} GB free (under "
                           f"{p34_request.LOW_DISK_SHARE:.0%} of a smaller disk), only those in use"),
        ("trash", f"Deleted businesses and past menus in Trash, {maintenance.trash_keep_days()} days after the deletion"
         + ("; or earlier under your enabled trash space policy" if maintenance.trash_space_policy() else "")),
        ("usage", f"Robot usage records older than {o.USAGE_KEEP_DAYS} days"),
    ]


def _plan(dry: bool) -> dict:
    from . import attempts, hyperc_answers, menus, orchestrator
    now = time.time()
    with _lock:
        sizes: dict = {}
        hk = orchestrator.housekeeping(now, dry=dry, sizes=sizes)
        counts = {"carts_expired": len(expire_carts(now, dry=dry)),
                  "positions_stale": len(mark_stale_positions(now, dry=dry)),
                  "answers_archived": len(hyperc_answers.archive_due(now, dry=dry)),
                  "menus_expired": len([r for r in menus.expire_due(now, dry=dry) if not r.get("kept")]),
                  "attempts_forgotten": len(attempts.archive_due(now, dry=dry)),
                  "data_samples": prune_data_samples(now, dry=dry),
                  "batch_samples": prune_batch_samples(now, dry=dry),
                  "menu_runs": trim_menu_runs(now, dry=dry, sizes=sizes),
                  **{k: int(v) for k, v in hk.items() if k not in ("bytes", "trash_stuck")}}
    items = [{"key": k, "label": label, "count": counts.get(k, 0), "bytes": sizes.get(k)} for k, label in _labels()]
    known = {i["key"] for i in items}
    items += [{"key": k, "label": k.replace("_", " "), "count": v, "bytes": sizes.get(k)}
              for k, v in counts.items() if k not in known]
    from . import maintenance
    stuck = hk.get("trash_stuck") or []
    return {"dry_run": dry, "at": now, "counts": counts, "bytes": {k: v for k, v in sizes.items() if v},
            "total_bytes": int(sum(v for v in sizes.values() if v)), "items": items, "note": NOTE,
            "maintenance": {"label": maintenance.WORDS["link"], "url": "#/maintenance", "line": MAINTENANCE_LINE},
            "stuck": stuck, "stuck_words": maintenance.stuck_words(stuck) if stuck else None}


NOTE = ("Applies the retention rules now instead of waiting for the daily pass. Inside a business folder only the "
        "robot's working files of old menus go (each keeps MENU.md and NOTES.md); trades and positions are only marked, "
        "never deleted; closed tabs stay in History.")
MAINTENANCE_LINE = ("Past menus, the trash, the database, browser caches and cleanup proposals are "
                    "on the Maintenance page.")


def preview() -> dict:
    return _plan(dry=True)


def run() -> dict:
    out = _plan(dry=False)
    done = [f"{k.replace('_', ' ')} {v}" for k, v in out["counts"].items() if v]
    events.emit("system", "cleanup by the member: " + (", ".join(done) or "nothing to do")
                + (f" — {out['total_bytes'] / 1e6:.1f} MB freed" if out["total_bytes"] else "")
                + (f" — {out['stuck_words']}" if out["stuck_words"] else ""))
    events.state(None, "cleanup")
    return out


@router.get("/api/cleanup/preview")
def get_preview():
    return preview()


@router.post("/api/cleanup/run")
def post_run():
    return run()
