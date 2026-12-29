from __future__ import annotations

import math
import re
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from . import caller, db, events, predictions, prompts, safety, scheduler_scripts, schemas
from . import workflow_schema
from . import own_lines

router = APIRouter()

READY = ("proposed", "cart_ready")
LIVE = ("committed", "open", "cancel_requested")
DONE = ("settled", "closed", "cancelled", "reverted")
NOT_PLACED = ("proposed", "cart_ready", "expired", "cancelled", "reverted")
COMMIT_FROM = ("proposed", "cart_ready", "expired", "cancelled")
POS_LIVE = ("open", "pending", "stale")
POS_DONE = ("settled", "cancelled", "closed")
OPS = ("commit", "discard", "uncommit", "cancelled_myself", "cancel_request", "cancel_done", "cancel_failed", "report",
       "close", "mark_open", "not_this", "monitoring", "manual")
OPS += ("size", "size_cart")
UNDO_DISCARD_DAYS = 7
EXPIRED_NEEDS_YOU_H = 24
REPORT_STATUSES = ("open", "closed", "cancelled")
ASK_OPTIONS = ["I'll report it myself", "Try again as it is"]
ASK_TAIL = "Or write how to see these positions (a page, a report, an e-mail, a login in the vault) and press Answer."
CANCEL_ANSWERS = {"It is cancelled": "cancel_done", "It could not be cancelled": "cancel_failed"}
STATUS_LABELS = {
    "proposed": "proposed — ready for you to place",
    "cart_ready": "cart ready — ready for you to place",
    "committed": "placed — waiting to see it at the market",
    "open": "open — its positions are at the market",
    "cancel_requested": "being cancelled at the market",
    "settled": "settled — every position is closed",
    "closed": "closed",
    "cancelled": "cancelled",
    "reverted": "not placed after all",
    "expired": "expired — not placed",
}
HELD_STATUS_LABELS = {"proposed": "proposed — waits for the answer to its question first",
                      "cart_ready": "cart ready — waits for the answer to its question first"}
HELD_TILE = "Wait for your answer first"
SHORT = {"proposed": "proposed", "cart_ready": "cart ready", "committed": "placed", "open": "open",
         "cancel_requested": "cancelling", "settled": "settled", "closed": "closed", "cancelled": "cancelled",
         "reverted": "not placed", "expired": "expired"}
EMPTY = {"label": "No portfolios yet",
         "text": "When P34 selects items from a menu, the robot proposes a portfolio here for you to place."}
JUST_EXPIRED = "{n} just expired"


def just_expired_text(n: int) -> str:
    return (f"If you paid or placed {'it' if n == 1 else 'one'} anyway, press “I placed this order” on its card "
            "(Portfolios tab, under Needs you).")



def ready_words(n: int, carts: int, held: int = 0, builds: bool = False) -> str:
    """The portfolios ready for the member (proposed / cart ready), in one line — the attention reason on Home and in the business header, the badge's gold chip."""
    if n <= 0:
        return ""
    many = n != 1
    held = max(0, min(int(held or 0), n))
    first = ("" if not held else "answer the question that holds it first" if not many else
             "answer the questions that hold them first" if held >= n else
             f"{held} of them wait{'s' if held == 1 else ''} for your answer to a question first")
    if carts >= n:
        head, do = (f"{n} trade{'s' if many else ''} ready for you", f"open the cart{'s' if many else ''}, pay")
        mark = f"mark {'each' if many else 'it'} placed"
    elif carts <= 0:
        them, wait = ("them", "portfolios wait") if many else ("it", "portfolio waits")
        head, mark = f"{n} {wait} for your decision", f"mark {them} placed"
        do = (f"have a robot build {'their carts' if many else 'its cart'} (Portfolios tab: “Ask the robot to build the "
              f"cart”), pay {them}" if builds else
              f"fund and place {them} at the market (the Portfolios tab lists the lines; there is no cart)")
    else:
        rest = (f"{carts} with a cart to pay, {n - carts} without a cart yet (Portfolios tab: a robot builds it); then "
                "mark each placed" if builds else
                f"{carts} with a cart to pay, {n - carts} to fund and place at the market from the lines (Portfolios "
                "tab); then mark each placed")
        return f"{n} portfolios wait for you — " + (f"{first}; {rest}" if held else rest)
    return f"{head} — {first}, then {do} and {mark}" if held else f"{head} — {do}, then {mark}"


def _int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    s = str(v).strip().lstrip("#")
    return int(s) if s.isdigit() else None


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def _parse(t: dict) -> dict:
    t = dict(t)
    for k, default in (("lines", list), ("excluded", list), ("meta", dict)):
        v = t.get(k)
        v = db.jload(v, default()) if isinstance(v, str) or v is None else v
        t[k] = v if isinstance(v, default) else default()
    t["lines"] = [ln for ln in t["lines"] if isinstance(ln, dict)]
    return t


def _row(tid: Any) -> dict | None:
    tid = _int(tid)
    t = db.q1("SELECT * FROM trades WHERE id=?", (tid,)) if tid is not None else None
    return _parse(t) if t else None


def _keys(t: dict) -> list[str]:
    out: list[str] = []
    for ln in t["lines"]:
        k = ln.get("key")
        if k not in (None, "") and str(k) not in out:
            out.append(str(k))
    return out


def _placed_keys(t: dict) -> list[str]:
    """The lines the member placed (all of them unless they unchecked some, minus released items)."""
    meta = t["meta"]
    placed = [str(k) for k in meta["placed_keys"]] if isinstance(meta.get("placed_keys"), list) else _keys(t)
    released = {str(k) for k in meta.get("released_keys") or []}
    return [k for k in placed if k not in released]


def _spread(t: dict, keys: set[str], qty: dict) -> list[tuple[dict, float | None]]:
    from .sizing import EPS, _loose
    left = {str(k): _loose(v) or 0.0 for k, v in qty.items()}
    out: list[tuple[dict, float | None]] = []
    for ln in t["lines"]:
        k = str(ln.get("key")) if ln.get("key") not in (None, "") else ""
        if k not in keys:
            continue
        if k not in left:
            out.append((ln, None))
            continue
        q = min(_loose(ln.get("qty")) or 0.0, left[k])
        if q > EPS:
            left[k] -= q
            out.append((ln, q))
    return out


def _lines_of(t: dict, keys: set[str]) -> list[dict]:
    pq = t["meta"].get("placed_qty") if isinstance(t["meta"].get("placed_qty"), dict) else {}
    return [dict(ln) if q is None else {**ln, "qty": int(q) if q == int(q) else q} for ln, q in _spread(t, keys, pq)]


def placed_lines(t: dict) -> list[dict]:
    """The placed lines still held, at the quantity placed — what monitors, cancellations and the report read (an item the member released is no longer held)."""
    return _lines_of(t, set(_placed_keys(t)))


def placement_lines(t: dict) -> list[dict]:
    meta = t["meta"]
    keys = [str(k) for k in meta["placed_keys"]] if isinstance(meta.get("placed_keys"), list) else _keys(t)
    return _lines_of(t, set(keys))


def _keyless(pos: list[dict]) -> list[dict]:
    """Positions of a portfolio that cannot say which line they are: no `key`, and no `detail.keys` listing the lines of their order."""
    from .ledger import order_keys
    return [p for p in pos if not p.get("key") and not order_keys(p)]


def _unreported(t: dict, pos: list[dict]) -> list[str]:
    """Placed lines that no position of this portfolio has reported yet: while any is left, the portfolio is not settled and those items stay held (a line the monitor never saw may still be at the market)."""
    from .ledger import order_keys
    covered = {str(p["key"]) for p in pos if p.get("key")}
    for p in pos:
        if not p.get("key") and p.get("status") not in POS_LIVE:
            covered |= order_keys(p)
    placed = _placed_keys(t)
    left = [k for k in placed if k not in covered]
    if left and len(_keyless(pos)) >= len(placed):
        return []
    return left


def _realized(pos: list[dict]) -> float | None:
    """Realized P&L of a portfolio's positions (None when none says)."""
    from . import position_accounting as pa
    pos = pa.dedupe(pos)
    got, seen = [], set()
    for p in pos:
        if p.get("realized_pnl") is None:
            continue
        mid = p["canonical_id"]
        if mid in seen:
            continue
        seen.add(mid)
        got.append(float(p["realized_pnl"]))
    return float(sum(got)) if got else None


def _discarded(t: dict) -> bool:
    return t["status"] == "cancelled" and not t.get("committed_at")


def just_expired(t: dict, now: float | None = None) -> float | None:
    """When portfolio `t` expired unplaced (cleanup.expire_carts' `meta.expired.at`, else its last update), if that was less than EXPIRED_NEEDS_YOU_H ago; else None."""
    if t.get("status") != "expired":
        return None
    meta = t.get("meta")
    meta = meta if isinstance(meta, dict) else (db.jload(meta, {}) or {})
    rec = meta.get("expired") if isinstance(meta, dict) else None
    if isinstance(rec, dict) and rec.get("by") == "archive":
        return None
    at = rec.get("at") if isinstance(rec, dict) and rec.get("at") is not None else t.get("updated_at")
    try:
        at = float(at)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(at):
        return None
    return at if (time.time() if now is None else now) - at < EXPIRED_NEEDS_YOU_H * 3600 else None


def expired_step(t: dict, now: float | None = None) -> str:
    at = just_expired(t, now)
    if at is None:
        return "If you placed it anyway, press “I placed this order”."
    from .cleanup import _utc
    meta = t.get("meta")
    meta = meta if isinstance(meta, dict) else (db.jload(meta, {}) or {})
    rec = meta.get("expired") if isinstance(meta, dict) else None
    until = rec.get("valid_until") if isinstance(rec, dict) and rec.get("by") == "valid_until" else None
    valid = f" (it was valid until {_utc(float(until))})" if _number(until) else ""
    return (f"It expired on {_utc(at)} before anyone marked it placed{valid}. If you paid or placed it anyway, press "
            f"“I placed this order”. Otherwise it moves to History by itself on "
            f"{_utc(at + EXPIRED_NEEDS_YOU_H * 3600)}.")


def replaced_by(t: dict) -> int | None:
    """The newer proposal of its menu that replaces this unplaced portfolio (`meta.replaced_by`: retire_replaced), or None."""
    meta = t.get("meta")
    meta = meta if isinstance(meta, dict) else (db.jload(meta, {}) or {})
    return _int(meta.get("replaced_by")) if isinstance(meta, dict) else None


def can_commit(t: dict) -> bool:
    return t["status"] in ("proposed", "cart_ready", "expired") or (
        _discarded(t) and time.time() - float(t["meta"].get("discarded_at") or t["updated_at"] or 0)
        <= UNDO_DISCARD_DAYS * 86400)


def status_label(t: dict, held: bool = False) -> str:
    """A portfolio's status in words (`held`: an open question holds it — HELD_STATUS_LABELS)."""
    if _discarded(t):
        new = replaced_by(t)
        return f"replaced by portfolio #{new} — nothing was bought" if new else "discarded — nothing was bought"
    if held and t["status"] in HELD_STATUS_LABELS:
        return HELD_STATUS_LABELS[t["status"]]
    return STATUS_LABELS.get(t["status"], t["status"])


def ready_short(ready: int, held: int) -> str:
    if ready <= 0:
        return ""
    held = max(0, min(int(held or 0), ready))
    free = ready - held
    return " · ".join(x for x in (f"{free} ready" if free else "", f"{held} held" if held else "") if x)


def _short(t: dict) -> str:
    if _discarded(t):
        new = replaced_by(t)
        return f"replaced by #{new}" if new else "discarded"
    return SHORT.get(t["status"], t["status"])


def _actor(who: str) -> str:
    return {"member": "the member", "robot": "the robot"}.get(who, who)


def _positions(tid: int) -> list[dict]:
    return db.q("SELECT p.*, b.name business_name FROM positions p LEFT JOIN businesses b ON b.id=p.business_id "
                "WHERE p.trade_id=? ORDER BY p.updated_at DESC", (tid,))


QUESTIONS_SHOWN = 5
HELD_TITLE_MAX = 70
HELD_NAMED = 3


def _questions(bid: str, tids: list, holds: dict[int, list[dict]] | None = None) -> dict[int, list[dict]]:
    from . import task_views
    refs = [f"portfolio:{t}" for t in tids]
    out: dict[int, list[dict]] = {}
    if not refs:
        return out
    shown: list[dict] = []
    for tid in tids:
        for r in (holds or {}).get(int(tid)) or []:
            got = out.setdefault(int(tid), [])
            if len(got) < QUESTIONS_SHOWN:
                got.append(dict(r))
                shown.append(got[-1])
    marks = ",".join("?" for _ in refs)
    for r in db.q(f"SELECT * FROM tasks WHERE business_id=? AND ref IN ({marks}) AND list='question' AND "
                  "status='open' ORDER BY created_at DESC, id DESC", (bid, *refs)):
        got = out.setdefault(int(r["ref"].split(":", 1)[1]), [])
        if len(got) < QUESTIONS_SHOWN and all(q["id"] != r["id"] for q in got):
            got.append(r)
            shown.append(r)
    task_views.decorate(shown)
    return out


def _named(q: dict, most: int) -> str:
    title = " ".join(str(q.get("title") or "").split())
    if len(title) > most:
        cut = title[:most - 1]
        sp = cut.rfind(" ")
        title = (cut[:sp] if sp > most * 0.6 else cut).rstrip(" ,;:—-") + "…"
    return f"#{int(q['id'])}" + (f" (“{title}”)" if title else "")


def held_words(qs: list[dict], pids: list[int] | None = None) -> str:
    uniq = sorted({int(q["id"]): q for q in qs or []}.items())
    if not uniq:
        return ""
    one = len(uniq) == 1
    names = [_named(q, HELD_TITLE_MAX if one else HELD_TITLE_MAX // 2) for _i, q in uniq[:HELD_NAMED]]
    which = ("Question " + names[0] if one else
             "Questions " + (", ".join(names[:-1]) + " and " + names[-1] if len(uniq) <= HELD_NAMED else
                             ", ".join(names) + f" and {len(uniq) - HELD_NAMED} more"))
    ps = sorted(set(pids or []))
    what = ("this portfolio" if pids is None else f"portfolio #{ps[0]}" if len(ps) == 1 else
            "portfolios " + ", ".join(f"#{p}" for p in ps[:4]) + (" …" if len(ps) > 4 else ""))
    return f"{which} {'holds' if one else 'hold'} {what} — answer {'it' if one else 'them'} first"


def ready_label(ready: int, held: int) -> str:
    if not held:
        return f"{ready} ready to place"
    wait = f"{held} wait{'s' if held == 1 else ''} for your answer"
    return wait if held >= ready else f"{ready - held} ready to place · {wait}"


def _put_away_monitoring_questions(b: dict, tid: int, said: str) -> None:
    rows = [r for r in db.q("SELECT id, options FROM tasks WHERE business_id=? AND ref=? AND category='monitoring' "
                            "AND list='question' AND status='open'", (b["id"], f"portfolio:{tid}"))
            if (db.jload(r["options"], []) or []) == list(ASK_OPTIONS)]
    for r in rows:
        db.x("UPDATE tasks SET status='dismissed', answer=?, updated_at=? WHERE id=? AND status='open'",
             (f"(answered on the portfolio: {said[:300]})", time.time(), r["id"]))
    if rows:
        events.state(b["id"], "tasks")


def _live(pos: list[dict]) -> list[dict]:
    return [p for p in pos if p["status"] in POS_LIVE and not p.get("gone_at")]


def _verified(pos: list[dict]) -> bool:
    """Monitoring works once a monitor (not the member's own report) has reported a position of the portfolio."""
    return any(p.get("source") != "manual" for p in pos)


def _disp(p: dict) -> str:
    d = db.jload(p.get("detail"), {}) if isinstance(p.get("detail"), str) else (p.get("detail") or {})
    return str((d or {}).get("market_id") or p["id"])


def _still_open(pos: list[dict]) -> str:
    ids = [_disp(p) for p in pos]
    if len(ids) == 1:
        return f"position {ids[0]} is still open at the market — close it or report it first"
    return f"positions {', '.join(ids[:8])}{' …' if len(ids) > 8 else ''} are still open at the market — close them " \
           "or report them first"


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b



def move(tid: int, frm: tuple, to: str, **fields: Any) -> bool:
    """`UPDATE trades SET status=<to>, … WHERE id=? AND status IN (<frm>)` — True when this caller won the transition (a lost race is not an error)."""
    from . import codex_runner
    frm = tuple(frm)
    if not frm:
        return False
    with db._write_lock:
        merge = fields.pop("meta_merge", None)
        if merge:
            row = db.q1("SELECT meta FROM trades WHERE id=?", (tid,))
            if not row:
                return False
            fields["meta"] = {**(db.jload(row["meta"], {}) or {}), **merge}
        fields.setdefault("updated_at", time.time())
        for k in fields:
            if not re.match(r"^[a-z_]+$", k) or k == "status":
                raise ValueError(f"not a trades column to set here: {k} (the new status is `to`)")
        vals = [db.jdump(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
        sets = ", ".join(f"{k}=?" for k in ("status", *fields))
        seen = db.journal_peek("trades", tid)
        won = codex_runner.claim(f"UPDATE trades SET {sets} WHERE id=? AND status IN ({','.join('?' * len(frm))})",
                                 (to, *vals, tid, *frm))
    if won:
        db.journal_moved(seen, to, fields)
    return won


def _dismiss_questions(bid: str, tid: int, to: str, before: float | None = None) -> int:
    from . import member_tasks
    marks = ",".join("?" for _ in member_tasks.CATEGORIES)
    cut = f" AND NOT (created_by=? AND COALESCE(category,'') IN ({marks}))"
    args: tuple = (member_tasks.BY, *member_tasks.CATEGORIES)
    if before is not None:
        cut, args = cut + " AND created_at<=?", (*args, before)
    n = db.q1("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND ref=? AND status='open'" + cut,
              (bid, f"portfolio:{tid}", *args))
    n = int((n or {}).get("n") or 0)
    if n:
        db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? "
             "AND ref=? AND status='open'" + cut, (f"(portfolio #{tid} {SHORT.get(to, to)})", time.time(), bid,
                                                   f"portfolio:{tid}", *args))
        events.state(bid, "tasks")
        events.state(bid, "checklist")
        from . import orchestrator
        orchestrator.requeue_waited_question(bid, f"portfolio:{tid}", f"Portfolio #{tid} ended ({SHORT.get(to, to)})")
    return n


def _sampled(tids: Any) -> None:
    """The Home dashboard's sell-through history (money.batch_samples): a sample of each placed portfolio whose figures moved — never the operation's failure (money.sample does not raise)."""
    from . import money
    money.sample(tids)


def _moved(b: dict, tid: int, to: str, text: str = "") -> None:
    from . import menus
    _sampled([tid])
    try:
        menus.on_portfolio(b, tid, to)
    except Exception as e:
        events.emit("error", f"the menu did not follow portfolio #{tid}: {e}", business_id=b["id"])
    if to in DONE:
        _dismiss_questions(b["id"], tid, to)
    if to not in READY:
        from . import autopay
        autopay.put_away_pay_items(b["id"], tid)
    try:
        from . import bizproc_flow
        bizproc_flow.on_moved(b, tid, to)
    except Exception as e:
        events.emit("error", f"the process did not follow portfolio #{tid}: {e}", business_id=b["id"])
    if text:
        events.emit("supervisor", text, business_id=b["id"])


def _changed(b: dict, files: bool = True) -> None:
    from . import ledger
    if files:
        ledger.refresh_files(db.business(b["id"]) or b)
    for panel in ("portfolios", "trades", "menus"):
        events.state(b["id"], panel)



def _refuse(t: dict, why: str) -> None:
    raise HTTPException(409, f"Portfolio #{t['id']} is {status_label(t)} — {why}")


def _lost(tid: int) -> None:
    t = _row(tid)
    raise HTTPException(409, f"Portfolio #{tid} changed meanwhile (now {status_label(t) if t else 'gone'}) — refresh "
                             "to see it")


def _bad(errs: list[str]) -> None:
    if errs:
        raise HTTPException(422, {"errors": errs})


def _text_errs(body: dict, *fields: str) -> list[str]:
    return [f"{f}: text" for f in fields if body.get(f) is not None and not isinstance(body.get(f), str)]


def _only(body: dict, allowed: tuple) -> list[str]:
    return [f"{k}: unknown field (allowed: {', '.join(allowed) or 'none'})" for k in body if k not in allowed]


def _placement_record(t: dict, plan: list[tuple[str, float]], size: dict | None) -> tuple[dict, dict, str]:
    from . import sizing
    keys = _keys(t)
    merge: dict[str, Any] = {}
    fields: dict[str, Any] = {}
    chosen = dict(plan)
    left = [k for k in keys if k not in chosen]
    in_size = {str(r.get("key")) for r in (size or {}).get("lines") or [] if isinstance(r, dict)}
    proposed = sizing.key_qty(t)
    reduced = {k: q for k, q in plan if q != proposed[k]}
    if left:
        merge["placed_keys"] = [k for k in keys if k in chosen]
        merge["released_keys"] = list(dict.fromkeys([*map(str, t["meta"].get("released_keys") or []), *left]))
        fields["excluded"] = t["excluded"] + [
            {"key": k, "why": "sized", "reason": "left out by the size", "label": sizing.SIZED_LABEL}
            if size and k not in in_size else
            {"key": k, "why": "not_placed", "reason": "not placed",
             "label": "Not placed — left out when the order was placed"} for k in left]
    if reduced:
        merge["placed_qty"] = {k: (int(q) if q == int(q) else q) for k, q in reduced.items()}
        merge["expected_estimated"] = True
    tail, sp = sizing.placed_words(t, plan, size)
    if sp:
        merge["size_placed"] = sp
    if left or reduced or size:
        cap = exp = 0.0
        for ln, q in _spread(t, set(chosen), reduced):
            Q = sizing._loose(ln.get("qty")) or 0.0
            P = float(sizing._loose(ln.get("expected_profit")) or 0)
            cap += (Q if q is None else q) * float(sizing._loose(ln.get("unit_cost")) or 0)
            exp += P * q / Q if q is not None and Q else P
        fields["capital"] = cap
        fields["expected_profit"] = exp
    return merge, fields, tail


def _freeze_placed(b: dict, t: dict, plan: list[tuple[str, float]] | None) -> None:
    try:
        if plan is None:
            from . import sizing
            fresh = _row(t["id"]) or t
            placed: dict[str, float] = {}
            for ln in placement_lines(fresh):
                k, q = ln.get("key"), sizing._loose(ln.get("qty"))
                if k not in (None, "") and q:
                    placed[str(k)] = placed.get(str(k), 0.0) + q
            plan = list(placed.items())
        own_lines.freeze(b, t, plan)
    except Exception as e:
        events.emit("error", f"portfolio #{t.get('id')}: its placed items were not kept: {e}", business_id=b["id"])


def _placement_recorded(t: dict) -> bool:
    m = t["meta"]
    return any(k in m for k in ("placed_keys", "placed_qty", "size_placed"))


def _op_commit(b: dict, t: dict, body: dict, who: str, run_id: str | None = None) -> str:
    from . import autopay, sizing
    tid, now = t["id"], time.time()
    errs = _only(body, ("placed_keys", "placed", "sig") + (("paid_in_browser",) if who == "robot" else ()))
    flagged = body.get("paid_in_browser") is True
    if body.get("paid_in_browser") not in (None, True, False):
        errs.append("paid_in_browser: true or false")
    pay_robot = who == "robot" and autopay._role_of(run_id) == f"{autopay.ROLE}:{tid}"
    if flagged and not pay_robot:
        _bad(["paid_in_browser: only the app's pay robot of this portfolio pays in the browser"])
    proof = autopay.read_proof(b, t, run_id) if pay_robot else None
    with db._write_lock:
        t = _row(tid) or t
        if who == "robot":
            b = db.business(b["id"]) or b
            refusal = sizing.commit_refusal(b, tid, run_id, body.get("sig"))
            if refusal:
                _bad([refusal])
        if t["status"] not in COMMIT_FROM:
            _refuse(t, "only a proposed, expired or recently discarded portfolio can be marked placed")
        if t["status"] == "cancelled":
            if t.get("committed_at"):
                _refuse(t, "it was cancelled after it was placed and cannot be placed again; ask the robot for a new "
                           "portfolio")
            if now - float(t["meta"].get("discarded_at") or t["updated_at"] or 0) > UNDO_DISCARD_DAYS * 86400:
                _refuse(t, f"it was discarded more than {UNDO_DISCARD_DAYS} days ago and its prices are gone; ask the "
                           "robot for a new portfolio")
        keys = _keys(t)
        sig = body.get("sig")
        if sig is not None:
            if not (isinstance(sig, str) and re.fullmatch(r"[0-9a-f]{12}", sig)):
                errs.append("sig: the size signature the dialog was opened for")
            elif sig != sizing.selection_sig(t) and who != "robot":
                size = sizing.active(t)
                raise HTTPException(409, f"The size of portfolio #{tid} changed since you opened this (now: "
                                         f"{size.get('label') if size else 'the full portfolio'}) — look again.")
        placed = body.get("placed_keys")
        if placed is not None:
            if not isinstance(placed, list) or not all(isinstance(k, (str, int)) and not isinstance(k, bool)
                                                       for k in placed):
                errs.append("placed_keys: a list of the line keys you placed")
            else:
                placed = [str(k) for k in placed]
                errs += schemas.cap_errors([f"placed_keys: “{schemas.clip(k)}” is not a line of portfolio #{tid}"
                                            for k in placed if k not in keys])
                if not placed:
                    errs.append("placed_keys: at least one line — if you placed nothing, press Discard")
        size = sizing.active(t)
        plan, perrs = sizing.placement(t, body, size)
        _bad(errs + perrs)
        if who == "robot":
            refusal = sizing.robot_commit_refusal(b, t, plan, sig if isinstance(sig, str) else None)
            if refusal:
                raise HTTPException(409, refusal)
        if pay_robot:
            refusal = autopay.proof_refusal(b, t, run_id, proof, True)
            if refusal:
                sizing._hold_refused(b, t, "pay_unproven")
                raise HTTPException(409, f"{refusal}; {sizing._STOP}")
        merge, fields, tail = _placement_record(t, plan, size)
        merge["committed_by"] = "robot" if who == "robot" else "member"
        if pay_robot:
            merge["paid"] = autopay.paid_record(t, run_id, proof or {})
        fields["committed_at"] = now
        frm = ("cancelled",) if t["status"] == "cancelled" else ("proposed", "cart_ready", "expired")
        if not move(tid, frm, "committed", meta_merge=merge, **fields):
            _lost(tid)
        _freeze_placed(b, t, plan)
    late = {"expired": " (late: it had expired)", "cancelled": " (after it was discarded)"}.get(t["status"], "")
    _moved(b, tid, "committed", f"{_actor(who)} placed portfolio #{tid}{late}{tail}"
           + (" — paid in the business's browser with the member's checkout code, no money charged" if pay_robot
              else ""))
    if pay_robot:
        db.notify(b["id"], "info", autopay.WORDS["notify_paid"].format(name=b["name"], tid=tid))
    sizing.stop_cart_robot(b, tid, f"portfolio #{tid} was placed", keep=run_id)
    on_committed(b, tid)
    return "committed"


def _op_discard(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] not in READY:
        _refuse(t, "only a portfolio that is not placed yet can be discarded")
    _bad(_only(body, ()))
    if not move(t["id"], READY, "cancelled", meta_merge={"discarded_at": time.time(), "discarded_by": who}):
        _lost(t["id"])
    _moved(b, t["id"], "cancelled", f"{_actor(who)} discarded portfolio #{t['id']} — nothing was bought")
    from . import sizing
    sizing.stop_cart_robot(b, t["id"], f"portfolio #{t['id']} was discarded")
    return "cancelled"


def _op_uncommit(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] != "committed":
        _refuse(t, "only a placed portfolio that the market has not shown yet can be marked not placed")
    _bad(_only(body, ()))
    pos = _positions(t["id"])
    if pos:
        raise HTTPException(409, f"The market already reported {'position' if len(pos) == 1 else 'positions'} "
                                 f"{', '.join(_disp(p) for p in pos[:8])} for portfolio #{t['id']} — use “I already "
                                 "cancelled it” or “Help me cancel it” instead")
    if not move(t["id"], ("committed",), "reverted", reverted_at=time.time(), meta_merge={"reverted_by": who}):
        _lost(t["id"])
    own_lines.withdraw(b, t)
    _moved(b, t["id"], "reverted", f"{_actor(who)}: portfolio #{t['id']} was not placed after all — its items may go "
                                   "into the next cart")
    return "reverted"


def _op_cancelled_myself(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] not in ("committed", "open"):
        _refuse(t, "only a placed or open portfolio can be marked cancelled")
    _bad(_only(body, ("note",)) + _text_errs(body, "note"))
    live = _live(_positions(t["id"]))
    if live:
        raise HTTPException(409, _still_open(live))
    if not move(t["id"], ("committed", "open"), "cancelled", closed_at=time.time(),
                meta_merge={"cancelled_by": who, "cancel_note": str(body.get("note") or "")[:500]}):
        _lost(t["id"])
    _moved(b, t["id"], "cancelled", f"{_actor(who)} cancelled portfolio #{t['id']} at the market")
    return "cancelled"


def cancel_prompt(b: dict, t: dict) -> str:
    t = _parse(t)
    tid = t["id"]
    lns = t["lines"] if t["status"] in READY else placed_lines(t)
    lines = "\n".join(f"- `{ln.get('key')}` qty {ln.get('qty')}" + (f" — {ln.get('title')}" if ln.get("title") else "")
                      for ln in lns[:40])
    more = f"\n- … and {len(lns) - 40} more lines (`hcb trade list`)" if len(lns) > 40 else ""
    links = "".join(f"\n{k.replace('_', ' ')}: {t[k]}" for k in ("cart_url", "checkout_url") if t.get(k))
    if b.get("autopilot"):
        how = ("Autopilot is ON: cancel it through the market's OWN cancel/return flow (its page or API) — nothing "
               "else, never a payment or a transfer.")
        report = (f"Report what you know with `hcb trade status --id {tid} --status cancelled|closed|committed|open "
                  "--note '…'`:\n`cancelled` when nothing was bought, `closed` when positions were opened and are now "
                  "closed (report those positions\nwith `hcb position upsert` first, `--realized-pnl X` when known), "
                  "`committed`/`open` when it could not be cancelled.\nIf you cannot tell, say so in your summary — "
                  "never guess.")
    else:
        how = ("Autopilot is OFF: do NOT cancel anything yourself. Write the exact steps the member takes at the "
               "market as checklist items, in order, with clickable links (`hcb checklist add --title '<one step>' "
               "--category execution --link <url>`). The member presses “It is cancelled” when it is done.")
        report = (f"Do not report a status (no `hcb trade status`): the member presses “It is cancelled” or “It could "
                  f"not be cancelled”.\nPositions of portfolio #{tid} you can see: report them with `hcb position "
                  "upsert` (each WITH its `trade_id` and `key`).\nThen end with `hcb done --summary '…'`.")
    return prompts.action_prompt(f"""The member asked to cancel portfolio #{tid} (“{t.get('title') or ''}”), placed
{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(float(t.get('committed_at') or t['created_at'])))}.
Lines:
{lines}{more}{links}

{how}
{report}""", None)


def _op_cancel_request(b: dict, t: dict, body: dict, who: str) -> str:
    from . import orchestrator
    if t["status"] not in ("committed", "open"):
        _refuse(t, "only a placed or open portfolio can be cancelled")
    _bad(_only(body, ("note",)) + _text_errs(body, "note"))
    b = db.business(b["id"]) or b
    ok, why = safety.allow("run", b)
    if not ok:
        raise HTTPException(409, f"Robots cannot run now ({why}) — cancel it at the market yourself, then press “I "
                                 "already cancelled it”")
    if not move(t["id"], ("committed", "open"), "cancel_requested", revert_requested_at=time.time(),
                meta_merge={"cancel_requested_by": who, "cancel_note": str(body.get("note") or "")[:500]}):
        _lost(t["id"])
    t = _row(t["id"]) or t
    rid = orchestrator.queue_subtask(b, f"portfolio_cancel:{t['id']}", f"Cancel portfolio #{t['id']}",
                                     cancel_prompt(b, t))
    _moved(b, t["id"], "cancel_requested",
           f"{_actor(who)} asked a robot to {'cancel' if b.get('autopilot') else 'write the steps to cancel'} "
           f"portfolio #{t['id']}" + ("" if rid else " (a robot is already on it)"))
    return "cancel_requested"


def _cancel_body(t: dict, body: dict) -> dict:
    errs = _only(body, ("note", "realized_pnl"))
    if body.get("realized_pnl") is not None and not _number(body.get("realized_pnl")):
        errs.append("realized_pnl: a number")
    errs += _text_errs(body, "note")
    _bad(errs)
    return {"cancel_note": str(body.get("note") or "")[:500]} if body.get("note") else {}


def _op_cancel_done(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] != "cancel_requested":
        _refuse(t, "nobody is cancelling it")
    merge = _cancel_body(t, body)
    pos = _positions(t["id"])
    live = _live(pos)
    if live:
        raise HTTPException(409, _still_open(live))
    to = "closed" if pos else "cancelled"
    fields: dict[str, Any] = {"closed_at": time.time()}
    if body.get("realized_pnl") is not None:
        fields["realized_pnl"] = float(body["realized_pnl"])
    if not move(t["id"], ("cancel_requested",), to, meta_merge={**merge, "cancelled_by": who}, **fields):
        _lost(t["id"])
    _moved(b, t["id"], to, f"{_actor(who)}: portfolio #{t['id']} is cancelled at the market"
           + (" (its positions are closed)" if pos else ""))
    return to


def _op_cancel_failed(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] != "cancel_requested":
        _refuse(t, "nobody is cancelling it")
    merge = _cancel_body(t, body)
    to = "open" if _live(_positions(t["id"])) else "committed"
    if not move(t["id"], ("cancel_requested",), to, meta_merge=merge):
        _lost(t["id"])
    _moved(b, t["id"], to, f"{_actor(who)}: portfolio #{t['id']} could not be cancelled — it stays "
                           f"{SHORT[to]} and monitored")
    return to


def _op_report(b: dict, t: dict, body: dict, who: str) -> str:
    """The member's own account of what happened, line by line: positions of the `manual` source."""
    from . import ledger
    tid = t["id"]
    if t["status"] not in LIVE:
        _refuse(t, "only a placed, open or cancelling portfolio is reported")
    keys = _keys(t)
    errs = _only(body, ("lines",))
    lines = body.get("lines")
    if not isinstance(lines, list) or not lines:
        errs.append("lines: a list of {key, status: open|closed|cancelled, qty?, cost_basis?, realized_pnl?, note?}")
        lines = []
    rows, seen = [], set()
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            errs.append(f"lines[{i}]: an object")
            continue
        k = str(ln.get("key")) if ln.get("key") not in (None, "") else ""
        if not k:
            errs.append(f"lines[{i}].key: required")
        elif k not in keys:
            errs.append(f"lines[{i}].key: “{k}” is not a line of portfolio #{tid}")
        elif k in seen:
            errs.append(f"lines[{i}].key: “{k}” is reported twice")
        seen.add(k)
        if ln.get("status") not in REPORT_STATUSES:
            errs.append(f"lines[{i}].status: open | closed | cancelled")
        for f in ("qty", "cost_basis", "realized_pnl"):
            if ln.get(f) is not None and not _number(ln.get(f)):
                errs.append(f"lines[{i}].{f}: a number")
        if ln.get("note") is not None and not isinstance(ln.get("note"), str):
            errs.append(f"lines[{i}].note: text")
        elif len(ln.get("note") or "") > 500:
            errs.append(f"lines[{i}].note: up to 500 characters")
        errs += [f"lines[{i}].{f}: unknown field" for f in ln
                 if f not in ("key", "status", "qty", "cost_basis", "realized_pnl", "note", "title")]
        row = {"id": f"manual:{tid}:{k}", "key": k, "trade_id": tid, "status": ln.get("status"),
               "detail": {"note": str(ln.get("note") or ""), "reported_by": who}}
        row.update({f: ln[f] for f in ("qty", "cost_basis", "realized_pnl") if ln.get(f) is not None})
        rows.append(row)
    _bad(errs)
    ledger.upsert(b, rows, source="manual")
    events.emit("supervisor", f"{_actor(who)} reported {len(rows)} line{'s' if len(rows) != 1 else ''} of portfolio "
                              f"#{tid}: " + ", ".join(f"{r['key']} {r['status']}" for r in rows[:10]),
                business_id=b["id"])
    return t["status"]


_closing: dict[int, float] = {}


def _op_close(b: dict, t: dict, body: dict, who: str) -> str:
    from . import ledger
    tid = t["id"]
    if t["status"] not in ("committed", "open"):
        _refuse(t, "only a placed or open portfolio can be marked closed")
    errs = _only(body, ("realized_pnl", "note")) + _text_errs(body, "note")
    if body.get("realized_pnl") is not None and not _number(body.get("realized_pnl")):
        errs.append("realized_pnl: a number")
    if len(str(body.get("note") or "")) > 1000:
        errs.append("note: up to 1000 characters")
    _bad(errs)
    if (t.get("monitor_mode") or "") != "manual":
        raise HTTPException(409, f"Portfolio #{tid} is followed by the positions monitor — it closes when the monitor "
                                 "reports every position closed. Press “I'll report it myself” first to close it by "
                                 "hand.")
    done = {r["key"] for r in db.q("SELECT key FROM positions WHERE trade_id=? AND key!='' AND (status IN (?,?,?) "
                                   "OR gone_at IS NOT NULL)", (tid, *POS_DONE))}
    keys = [k for k in _placed_keys(t) if k not in done]
    pnl = body.get("realized_pnl")
    rows = [{"id": f"manual:{tid}:{k}", "key": k, "trade_id": tid, "status": "closed",
             "detail": {"note": str(body.get("note") or "")[:500], "reported_by": who},
             **({"realized_pnl": pnl} if pnl is not None and len(keys) == 1 else {})} for k in keys]
    if rows:
        if pnl is not None:
            _closing[tid] = float(pnl)
        try:
            ledger.upsert(b, rows, source="manual")
        finally:
            _closing.pop(tid, None)
    if pnl is None:
        pnl = _realized(_positions(tid))
    fields: dict[str, Any] = {"closed_at": time.time()}
    if pnl is not None:
        fields["realized_pnl"] = float(pnl)
    if body.get("note"):
        fields["note"] = (str(t.get("note") or "") + f"\n\nclosed: {str(body['note'])[:1000]}").strip()
    if not move(tid, ("committed", "open", "settled"), "closed", meta_merge={"closed_by": who}, **fields):
        _lost(tid)
    _moved(b, tid, "closed", f"{_actor(who)} marked every line of portfolio #{tid} closed"
           + (f" (realized {pnl:g})" if pnl is not None else ""))
    return "closed"


def _op_mark_open(b: dict, t: dict, body: dict, who: str) -> str:
    """The market shows a position of a portfolio marked not placed: the member confirms it IS placed."""
    from . import sizing
    if t["status"] not in NOT_PLACED:
        _refuse(t, "it is already placed")
    _bad(_only(body, ()))
    tail = ""
    with db._write_lock:
        t = _row(t["id"]) or t
        if t["status"] not in NOT_PLACED:
            _refuse(t, "it is already placed")
        merge: dict[str, Any] = {"committed_by": t["meta"].get("committed_by") or ("robot" if who == "robot" else
                                                                                   "member"), "marked_open_by": who}
        fields: dict[str, Any] = {"committed_at": t.get("committed_at") or time.time()}
        size = sizing.active(t)
        placed_plan = None
        if size and not _placement_recorded(t):
            plan, _errs = sizing.placement(t, {}, size)
            if plan:
                m2, f2, tail = _placement_record(t, plan, size)
                merge.update(m2)
                fields.update(f2)
                placed_plan = plan
        if not move(t["id"], (t["status"],), "open", meta_merge=merge, **fields):
            _lost(t["id"])
        _freeze_placed(b, t, placed_plan)
    _moved(b, t["id"], "open", f"{_actor(who)} confirmed portfolio #{t['id']} is placed — the market shows its "
                               f"positions{tail}")
    if not (t.get("monitor_mode") or ""):
        on_committed(b, t["id"])
    return "open"


def _op_not_this(b: dict, t: dict, body: dict, who: str) -> str:
    """A position linked to the wrong portfolio: the link is cleared (and remembered), the hold is kept."""
    if body.get("all") is True and len(body) == 1:
        for p in _live(_positions(t["id"])):
            _op_not_this(b, t, {"position_id": p["id"]}, who)
        return t["status"]
    errs = _only(body, ("position_id",))
    raw = body.get("position_id")
    pid = str(raw).strip() if isinstance(raw, (str, int)) and not isinstance(raw, bool) else ""
    if raw is not None and not pid and raw != "":
        errs.append("position_id: the position's id as text")
    elif not pid:
        errs.append("position_id: required")
    with db._write_lock:
        p = db.q1("SELECT * FROM positions WHERE id=? AND trade_id=?", (pid, t["id"])) if pid else None
        if pid and not p:
            errs.append(f"position_id: position {pid} is not linked to portfolio #{t['id']}")
        _bad(errs)
        d = db.jload(p["detail"], {}) or {}
        d["not_from"] = sorted({*(_int(x) for x in d.get("not_from") or [] if _int(x) is not None), int(t["id"])})
        db.x("UPDATE positions SET trade_id=NULL, detail=?, updated_at=? WHERE id=? AND trade_id=?",
             (db.jdump(d), time.time(), pid, t["id"]))
    events.emit("supervisor", f"{_actor(who)}: position {_disp(p)} is not from portfolio #{t['id']} — unlinked (it "
                              "still holds its item)", business_id=b["id"])
    _sampled([t["id"]])
    events.state(p["business_id"], "positions")
    return t["status"]


def _op_monitoring(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] not in LIVE:
        _refuse(t, "only a placed, open or cancelling portfolio is monitored")
    errs = _only(body, ("instructions",))
    text = body.get("instructions")
    if text is not None and not isinstance(text, str):
        errs.append("instructions: text")
    elif len(text or "") > 4000:
        errs.append("instructions: up to 4000 characters")
    _bad(errs)
    text = (t.get("monitor_instructions") or "") if text is None else text.strip()
    db.x("UPDATE trades SET monitor_instructions=?, monitor_mode='setting_up', monitor_note='', updated_at=? "
         "WHERE id=?", (text, time.time(), t["id"]))
    rid, why = queue_monitor(b, [t["id"]])
    if why:
        db.x("UPDATE trades SET monitor_mode='', monitor_note=? WHERE id=?",
             (f"Robots cannot run now ({why}) — the robot sets up monitoring when they can", t["id"]))
    elif not rid:
        db.x("UPDATE trades SET monitor_note=? WHERE id=?",
             ("A positions-monitor robot was already at work; if this portfolio is still not monitored when it "
              "ends, the state review asks again with your instructions", t["id"]))
    if who != "robot":
        _put_away_monitoring_questions(b, t["id"], text or "try again as it is")
    events.emit("supervisor", f"{_actor(who)} gave monitoring instructions for portfolio #{t['id']}"
                + (f" — robots cannot run now ({why})" if why else " — a robot sets it up" if rid else
                   " — a positions-monitor robot is already at work"), business_id=b["id"])
    return t["status"]


def _op_manual(b: dict, t: dict, body: dict, who: str) -> str:
    if t["status"] not in LIVE:
        _refuse(t, "only a placed, open or cancelling portfolio is monitored")
    _bad(_only(body, ()))
    db.x("UPDATE trades SET monitor_mode='manual', monitor_note=?, updated_at=? WHERE id=?",
         (f"{_actor(who)} reports it by hand", time.time(), t["id"]))
    if who != "robot":
        _put_away_monitoring_questions(b, t["id"], ASK_OPTIONS[0])
    events.emit("supervisor", f"{_actor(who)} will report portfolio #{t['id']} by hand", business_id=b["id"])
    return t["status"]



def _paying(b: dict, t: dict) -> str:
    from . import autopay, sizing
    run = autopay.active_run(b["id"], t["id"])
    if (run and run["status"] != "queued") or (not run and autopay.robot_record(t).get("outcome") == "running"):
        return "the app's pay robot is paying it now"
    if sizing.robot_refused(t):
        return "a robot may already have paid it — the member checks the market first"
    return ""


def _discard_replaced(b: dict, t: dict, new: int) -> bool:
    from . import sizing
    if not move(t["id"], READY, "cancelled",
                meta_merge={"discarded_at": time.time(), "discarded_by": "app", "replaced_by": int(new)}):
        return False
    _moved(b, t["id"], "cancelled", f"portfolio #{t['id']} was replaced by portfolio #{new}, a newer proposal for the "
                                    "same menu — discarded, nothing was bought")
    sizing.stop_cart_robot(b, t["id"], f"portfolio #{t['id']} was replaced by portfolio #{new}")
    return True


def retire_replaced(b: dict, tid: int) -> dict:
    """`hcb trade propose` stored portfolio `tid` for a menu: the menu's earlier portfolios that are still ready — proposed or cart-ready, never placed — are replaced by it."""
    out: dict = {"replaced": [], "kept": []}
    try:
        from . import sizing, test_trades
        new = _row(tid)
        if not new or new["business_id"] != b["id"] or not new.get("menu_id") or new["status"] not in READY:
            return out
        marks = ",".join("?" for _ in READY)
        for r in db.q(f"SELECT * FROM trades WHERE business_id=? AND menu_id=? AND id<? AND status IN ({marks}) "
                      "ORDER BY id", (b["id"], new["menu_id"], int(tid), *READY)):
            t = _parse(r)
            if test_trades.is_test(t):
                continue
            why = _paying(b, t)
            if not why and _discard_replaced(b, t, tid):
                out["replaced"].append(t["id"])
            elif why:
                db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.replaced_by', ?), updated_at=? "
                     "WHERE id=?", (int(tid), time.time(), t["id"]))
                out["kept"].append({"id": t["id"], "why": why})
                events.emit("supervisor", f"portfolio #{tid} replaces portfolio #{t['id']} of the same menu — #{t['id']} "
                                          f"is discarded once nothing pays it any more ({why})", business_id=b["id"])
        if out["replaced"] or out["kept"]:
            _changed(b)
    except Exception as e:
        events.emit("error", f"portfolio #{tid}: the earlier proposals of its menu were not retired: {e}",
                    business_id=b["id"])
    return out


def retire_pending(now: float | None = None) -> int:
    n = 0
    for r in db.q("SELECT * FROM trades WHERE status IN ('proposed','cart_ready') AND json_valid(meta) AND "
                  "json_type(meta, '$.replaced_by') IS NOT NULL ORDER BY id"):
        t = _parse(r)
        new = replaced_by(t)
        b = db.business(t["business_id"])
        if not b or not new:
            continue
        try:
            if not _paying(b, t) and _discard_replaced(b, t, new):
                _changed(b)
                n += 1
        except Exception as e:
            events.emit("error", f"portfolio #{t['id']}: replaced by #{new}, it was not discarded: {e}",
                        business_id=b["id"])
    return n


_OPS = {"commit": _op_commit, "discard": _op_discard, "uncommit": _op_uncommit,
        "cancelled_myself": _op_cancelled_myself, "cancel_request": _op_cancel_request,
        "cancel_done": _op_cancel_done, "cancel_failed": _op_cancel_failed, "report": _op_report, "close": _op_close,
        "mark_open": _op_mark_open, "not_this": _op_not_this, "monitoring": _op_monitoring, "manual": _op_manual}


def _op_size(b: dict, t: dict, body: dict, who: str) -> dict:
    from . import sizing
    return sizing.op_size(b, t, body, who)


def _op_size_cart(b: dict, t: dict, body: dict, who: str) -> dict:
    from . import sizing
    return sizing.op_size_cart(b, t, body, who)


_OPS.update(size=_op_size, size_cart=_op_size_cart)


def apply_op(tid: int, op: str, body: dict | None = None, *, who: str = "member", bid: str | None = None,
             run_id: str | None = None) -> dict:
    """The ONE entry point for everything a member (or, with autopilot, the robot) records about a portfolio."""
    t = _row(tid)
    if not t or (bid and t["business_id"] != bid):
        raise HTTPException(404, f"no portfolio #{tid}" + (" in this business" if bid else ""))
    b = _biz(t["business_id"])
    if op not in _OPS:
        raise HTTPException(422, {"errors": [f"op: one of {' | '.join(OPS)}"]})
    if body is not None and not isinstance(body, dict):
        raise HTTPException(422, {"errors": ["body: an object"]})
    from . import archive
    why = archive.stake_refusal(b, op, body)
    if why:
        raise HTTPException(409, why)
    res = (_op_commit(b, t, dict(body or {}), who, run_id) if op == "commit" else
           _OPS[op](b, t, dict(body or {}), who))
    _changed(b, files=op != "report")
    from . import member_asks
    member_asks._guard("a portfolio", member_asks.portfolios, b, bell=who not in ("member", caller.MEMBER), bid=b["id"])
    return {"ok": True, **view(_row(t["id"]) or t), **(res if isinstance(res, dict) else {})}



def on_positions(b: dict, trade_ids: Any) -> None:
    now = time.time()
    tids = sorted({_int(x) for x in trade_ids or [] if _int(x) is not None})
    owners: dict[str, dict] = {}
    for tid in tids:
        t = _row(tid)
        if not t:
            continue
        bid = t["business_id"]
        tb = b if bid == b["id"] else owners.get(bid) or db.business(bid)
        if not tb:
            continue
        pos = db.q("SELECT id, business_id, trade_id, key, status, gone_at, source, realized_pnl, detail, updated_at, "
                   "last_seen_at FROM positions "
                   "WHERE trade_id=?", (tid,))
        if not pos:
            continue
        moved = None
        live = _live(pos)
        if live:
            if t["status"] == "committed" and move(tid, ("committed",), "open"):
                moved = ("open", f"portfolio #{tid} is open — the market shows {len(live)} "
                                 f"position{'s' if len(live) != 1 else ''} ({', '.join(_disp(p) for p in live[:5])})")
        elif t["status"] in LIVE:
            if not _unreported(t, pos):
                pnl = _closing.get(tid, _realized(pos))
                fields: dict[str, Any] = {"closed_at": now, "settled_at": now}
                if pnl is not None:
                    fields["realized_pnl"] = pnl
                if move(tid, LIVE, "settled", **fields):
                    moved = ("settled", f"portfolio #{tid} settled — every position is closed"
                             + (f" (realized {pnl:g})" if pnl is not None else ""))
        if (t.get("monitor_mode") or "") in ("", "setting_up") and t["status"] in LIVE \
                and any(p["source"] != "manual" for p in pos):
            mon = db.q1("SELECT name FROM monitors WHERE business_id=? AND kind='trade_status' AND status='active' "
                        "ORDER BY id LIMIT 1", (t["business_id"],))
            src = next(p["source"] for p in pos if p["source"] != "manual")
            db.x("UPDATE trades SET monitor_mode='auto', monitor_name=?, monitor_note=? WHERE id=? AND "
                 "monitor_mode IN ('', 'setting_up')", (mon["name"] if mon else src, f"first report from {src}", tid))
        if moved:
            _moved(tb, tid, *moved)
        owners[bid] = tb
    for tb in owners.values():
        if tb is not b:
            _changed(tb)
        else:
            events.state(b["id"], "portfolios")
            events.state(b["id"], "menus")
    _sampled(tids)


def _unlinked(bid: str) -> list[int]:
    from .ledger import _rules
    now = time.time()
    return [r["id"] for r in db.q(
        "SELECT t.id FROM trades t WHERE t.business_id=? AND t.status IN (?,?,?) AND t.monitor_mode!='manual' "
        "AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.trade_id=t.id) AND (t.status='cancel_requested' OR "
        "COALESCE(t.committed_at, t.created_at, ?) >= ?) ORDER BY t.id", (bid, *LIVE, now, now - _rules()[0] * 86400))]


def queue_monitor(b: dict, tids: list | None = None) -> tuple[str | None, str]:
    from . import orchestrator
    b = db.business(b["id"]) or b
    ok, why = safety.allow("run", b)
    if not ok:
        return None, why
    ids = sorted({*(tids or []), *_unlinked(b["id"])})
    title = "Positions monitor · " + (f"portfolio #{ids[0]}" if len(ids) == 1 else f"{len(ids)} portfolios")
    return orchestrator.queue_subtask(b, "portfolio_monitor", title, monitor_prompt(b, ids)), ""


def on_committed(b: dict, tid: int) -> None:
    """A portfolio was placed: monitoring is attached."""
    try:
        from . import bizproc_flow
        bizproc_flow.on_committed(b, tid)
    except Exception as e:
        events.emit("error", f"the process did not take in portfolio #{tid}: {e}", business_id=b["id"])
    t = _row(tid)
    if not t or t["status"] not in LIVE or (t.get("monitor_mode") or "") == "manual":
        return
    mon = db.q1("SELECT name FROM monitors WHERE business_id=? AND kind='trade_status' AND status='active' "
                "ORDER BY id LIMIT 1", (t["business_id"],))
    if mon:
        db.x("UPDATE trades SET monitor_mode='auto', monitor_name=?, monitor_note=? WHERE id=?",
             (mon["name"], f"monitor {mon['name']} registered — waiting for its first report", tid))
    else:
        rid, why = queue_monitor(b, [tid])
        db.x("UPDATE trades SET monitor_mode=?, monitor_note=? WHERE id=?",
             ("", f"Robots cannot run now ({why}) — monitoring is set up when they can", tid) if why else
             ("setting_up", "" if rid else "A positions-monitor robot is already at work for this business; if it does "
                                           "not cover this portfolio, the state review asks again", tid))
    events.state(t["business_id"], "portfolios")


def monitor_prompt(b: dict, tids: list) -> str:
    """The positions-monitor robot's task: ONE business-wide monitor for every listed portfolio."""
    parts = []
    for tid in tids or []:
        t = _row(tid)
        if not t:
            continue
        lns = t["lines"] if t["status"] in READY else placed_lines(t)
        lines = "\n".join(f"  - `{ln.get('key')}` qty {ln.get('qty')}" + (f" — {ln.get('title')}" if ln.get("title")
                                                                           else "")
                          for ln in lns[:30])
        more = f"\n  - … and {len(lns) - 30} more lines (`hcb trade list`)" if len(lns) > 30 else ""
        by = "the robot" if t["meta"].get("committed_by") == "robot" else "the member"
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(t.get("committed_at") or t["created_at"])))
        parts.append(f"Portfolio #{tid} ({status_label(t)}; placed {when} by {by}; “{t.get('title') or ''}”):\n"
                     f"{lines}{more}"
                     + (f"\n  The member's instructions: {t['monitor_instructions'].strip()}"
                        if (t.get("monitor_instructions") or "").strip() else ""))
    mons = db.q("SELECT name, kind, script, every_minutes, status, last_exit FROM monitors WHERE business_id=?",
                (b["id"],))
    known = ("Monitors registered now: " + "; ".join(
        f"{m['name']} ({m['kind']}, {m['status']}, every {m['every_minutes']:g} min, "
        f"{'script ' + m['script'] if m['script'] else 'prompt'}, last exit {m['last_exit']})" for m in mons) + ".") \
        if mons else "No monitor is registered yet."
    ids = ", ".join(f"#{t}" for t in tids or [])
    text = f"""Placed portfolios need monitoring: {ids}. Nothing reports their positions yet.

{chr(10).join(parts)}

{known}
How this market shows orders and positions: the market kit (`skills/market/`), `skills/execution.md`, POSITIONS.md.
{prompts.POSITIONS_LOGIN}

Make ONE business-wide positions monitor (`monitors/positions.py`) — never one script per portfolio — that reports
every position WITH its `key` (the menu key) and `trade_id` (the portfolio number):
`hcb position upsert --source <name> [--complete]` (`--complete` only when it reads the market's FULL list).
A line the market did not fill (no position will ever appear): report it once with status `cancelled`, its `key`
and `trade_id` — a portfolio settles only when every placed line is reported, and until then its items stay held.
Register it: `hcb monitor add --name positions --kind trade_status --script monitors/positions.py --every 30m`
(and the place it reads: `hcb position source add --name <name> --kind api|page|file|table|app --location …`).
Then, for each portfolio: `hcb trade monitor --id N --mode auto --monitor positions` — it runs the monitor once and
tells you whether it reported that portfolio; fix the script until it does.
No way to see them automatically → `hcb trade monitor --id N --mode asking --question '<exactly what you need>'`.
Never place, pay or cancel anything."""
    return prompts.action_prompt(text, None)


def keyless_prompt(b: dict, t: dict, keyless: list[dict]) -> str:
    t = _parse(t)
    tid = t["id"]
    placed = _placed_keys(t)
    ids = ", ".join(_disp(p) for p in keyless[:10]) + (" …" if len(keyless) > 10 else "")
    srcs = ", ".join(sorted({str(p.get("source") or "") for p in keyless} - {""})) or "a monitor"
    lines = "\n".join(f"- `{k}`" for k in placed[:30]) + \
        (f"\n- … and {len(placed) - 30} more (`hcb trade list`)" if len(placed) > 30 else "")
    mon = db.q1("SELECT name FROM monitors WHERE business_id=? AND kind='trade_status' AND status='active' "
                "ORDER BY id LIMIT 1", (b["id"],))
    name = mon["name"] if mon else "positions"
    text = f"""Portfolio #{tid} has {len(placed)} placed lines, and {srcs} reported its position(s) {ids} closed WITHOUT a
`key`. A position without a key cannot say which line it closed: the portfolio cannot settle and its items stay
held (out of new carts) until each line is reported.

Placed lines:
{lines}

Update the business-wide positions monitor (`monitors/positions.py`) so every position carries its menu `key` and
its `trade_id` — one row per line. A market that reports one row per ORDER may list the order's line keys instead:
`{{"id": "ORD-1", "trade_id": {tid}, "status": "closed", "detail": {{"keys": ["<key>", "<key>"]}}}}`.
Then run it once — `hcb trade monitor --id {tid} --mode auto --monitor {name}` — and read the warnings of its
`hcb position upsert`: none may say "no `key`". Never place, pay or cancel anything."""
    return prompts.action_prompt(text, None)



def conflict(t: dict, pos: list | None = None) -> dict | None:
    t = _parse(t)
    pos = _positions(t["id"]) if pos is None else pos
    if t["status"] in NOT_PLACED:
        live = _live(pos)
        if live:
            ids = [_disp(p) for p in live]
            what = f"position {ids[0]}" if len(ids) == 1 else f"positions {', '.join(ids[:5])}"
            from . import sizing
            actions = [{"op": "mark_open", "label": "It is placed",
                        "tip": "You did place it: it becomes open and is monitored like any placed portfolio.",
                        "confirm": f"Mark portfolio #{t['id']} as placed and open?" + sizing.mark_open_words(t),
                        "danger": False}]
            actions += [{"op": "not_this", "label": "That position is not from this portfolio" if len(live) == 1 else
                         f"Position {_disp(p)} is not from this portfolio",
                         "tip": "The monitor linked it here by mistake: the link is removed; the item stays held while "
                                "the position is open.", "confirm": None, "danger": False,
                         "body": {"position_id": p["id"]}} for p in live[:5]]
            return {"kind": "not_placed", "label": f"The market shows {what} open for this portfolio, but it is "
                                                   f"marked {_short(t)}.",
                    "text": "If you placed it after all, press “It is placed”. If the monitor linked a position to the "
                            "wrong portfolio, say so.", "actions": actions, "position_ids": [p["id"] for p in live]}
    if t["status"] in ("committed", "open") and (t.get("monitor_mode") or "") == "auto" and not _verified(pos) \
            and t.get("committed_at"):
        mon = db.q1("SELECT every_minutes FROM monitors WHERE business_id=? AND name=?",
                    (t["business_id"], t.get("monitor_name") or ""))
        every = float(mon["every_minutes"]) if mon else 30.0
        if time.time() - float(t["committed_at"]) > max(2 * every, 60) * 60:
            return {"kind": "unverified", "label": f"Monitor {t.get('monitor_name') or 'positions'} has not reported "
                                                   f"portfolio #{t['id']} yet",
                    "text": f"It was placed {_ago(t['committed_at'])} and the monitor runs every {every:g} min — the "
                            "state review asks the robot to fix the monitor.", "actions": [],
                    "position_ids": []}
    return None


def _ago(ts: Any) -> str:
    from .ledger import _ago as ago
    return ago(ts)


def _monitor(t: dict, pos: list) -> dict:
    mode = t.get("monitor_mode") or ""
    name = t.get("monitor_name") or ""
    mon = db.q1("SELECT * FROM monitors WHERE business_id=? AND name=?", (t["business_id"], name)) if name else None
    verified = _verified(pos)
    tid = t["id"]
    out = {"mode": mode, "monitor_name": name, "instructions": t.get("monitor_instructions") or "",
           "verified": verified, "last_at": mon["last_at"] if mon else None,
           "last_exit": mon["last_exit"] if mon else None,
           "last_output_excerpt": ((mon["last_output"] or "")[-400:] if mon else ""), "note": t.get("monitor_note") or ""}
    from .ledger import old_order
    out["old_order"] = mode in ("", "setting_up") and t["status"] in ("committed", "open") and old_order(t, bool(pos))
    if t["status"] not in LIVE:
        label, text = ("Monitored by " + name if name else "Not monitored"), ""
        if t["status"] in NOT_PLACED:
            label = "Monitoring starts when it is placed"
    elif mode == "auto" and verified:
        label = f"Monitored by {name}"
        text = f"Last run {_ago(mon['last_at'])}" + (f", every {mon['every_minutes']:g} min" if mon else "") \
            if mon else "Its positions are reported"
    elif mode == "auto":
        label = f"monitor {name} registered — waiting for its first report of portfolio #{tid}"
        text = f"It runs every {mon['every_minutes']:g} min." if mon else ""
    elif out["old_order"]:
        label = "Not monitored — an old order"
        text = (f"Placed {_ago(t.get('committed_at') or t.get('created_at'))} and nothing ever reported it: no robot "
                "is asked about it any more. Report what happened, or release its items on the Positions tab once "
                "you know.")
    elif mode == "setting_up":
        label = "Setting up monitoring"
        text = out["note"] or ("A robot is making the business's positions monitor report this portfolio."
                               + (" It follows your instructions." if out["instructions"] else ""))
    elif mode == "asking":
        label = "The robot needs your help to see these positions"
        text = "Answer its question, write how to see them below, or report it yourself."
    elif mode == "manual":
        label = "You report it yourself"
        text = "Press “Report what happened” when lines are filled, sold or closed."
    else:
        label = "Not monitored yet"
        text = t.get("monitor_note") or "Monitoring is set up when robots can run."
    out.update(label=label, text=text)
    return out


def _held_elsewhere(t: dict, held: dict, b: dict | None = None) -> dict:
    out = {k: h for k, h in held.items() if h.get("trade_id") != t["id"]}
    if not out:
        return out
    from . import held_net
    return held_net.beyond(t, out, b, ready=t.get("status") in COMMIT_FROM)


def _commit_confirm(t: dict, b: dict, elsewhere: dict, menu: dict | None) -> str:
    from . import sizing
    keys = _keys(t)
    s = sizing.commit_confirm(t, b) or \
        f"Mark portfolio #{t['id']} as placed? Uncheck the lines you did not place — their items can go into the " \
        "next cart."
    if t["status"] == "expired":
        s += f" It expired {_ago((t['meta'].get('expired') or {}).get('at') or t['updated_at'])}: mark it placed " \
             "only if the market accepted the order."
    elif _discarded(t):
        s += f" You discarded it {_ago(t['meta'].get('discarded_at') or t['updated_at'])}: mark it placed only if " \
             "you placed it anyway."
    dup = [k for k in keys if k in elsewhere]
    if dup:
        first = elsewhere[dup[0]]
        s += f" {len(dup)} of its items {'is' if len(dup) == 1 else 'are'} already held (“{dup[0]}”: " \
             f"{first['label']}) — you may now hold {'it' if len(dup) == 1 else 'them'} twice."
    if menu and menu.get("status") in ("executed", "no_trade", "failed", "expired", "superseded"):
        s += f" Its menu #{menu.get('seq')} is closed ({menu.get('status').replace('_', ' ')}): the robot already " \
             "moved on."
    from . import cart_avail
    return s + cart_avail.commit_words(t)


def _actions(t: dict, b: dict, pos: list, elsewhere: dict, menu: dict | None) -> list[dict]:
    st, tid = t["status"], t["id"]
    live_pos = _live(pos)
    acts = []
    lines = [{"key": str(ln.get("key")), "title": ln.get("title") or "", "qty": ln.get("qty")}
             for ln in t["lines"] if ln.get("key") not in (None, "")]
    if can_commit(t):
        from . import sizing
        from . import autopay, cart_avail
        try:
            robot_pays = bool(b) and autopay.who_pays(b, t) == "robot_browser"
        except Exception:
            robot_pays = False
        acts.append({"op": "commit", "label": "I placed this order",
                     "tip": (autopay.WORDS["commit_tip"] if robot_pays else
                             "Press it after you paid or confirmed the order at the market. Its items stay out of new "
                             "carts until the monitor sees them gone."),
                     "confirm": (autopay.WORDS["commit_confirm"] + " " if robot_pays else "")
                                + _commit_confirm(t, b, elsewhere, menu), "danger": False, "lines": lines,
                     **({"primary": False} if robot_pays or cart_avail.held(t) else {}), **sizing.commit_extras(t, b)})
    if st in READY:
        acts.append({"op": "discard", "label": "Discard",
                     "tip": "Nothing was bought. Anything the robot put in the market's cart stays there unpaid.",
                     "confirm": f"Discard portfolio #{tid}? Nothing was bought. Anything the robot put in the market's "
                                "cart stays there unpaid.", "danger": False})
    if st == "committed" and not pos:
        robot = t["meta"].get("committed_by") == "robot"
        acts.append({"op": "uncommit", "label": "The order did not go through" if robot else "I didn't place it",
                     "tip": "Nothing was bought: its items can go into the next cart again.",
                     "confirm": f"Portfolio #{tid} was not placed after all? Its items can go into the next cart "
                                "again.", "danger": False})
    if st in LIVE:
        from . import sizing
        acts.append({"op": "report", "label": "Report what happened",
                     "tip": "Tell the app, line by line, what is open, sold or closed, or was not filled.",
                     "confirm": None, "danger": False, "qty_tip": sizing.REPORT_QTY_TIP,
                     "lines": [{"key": str(ln.get("key")), "title": ln.get("title") or "", "qty": ln.get("qty")}
                               for ln in placed_lines(t)]})
    if st in ("committed", "open"):
        if (t.get("monitor_mode") or "") == "manual":
            acts.append({"op": "close", "label": "Mark all closed",
                         "tip": "Every line is sold or closed: the portfolio is done and its items can go into the "
                                "next cart.", "confirm": f"Mark every line of portfolio #{tid} closed? Its items can go "
                                                         "into the next cart.", "danger": True})
        auto = bool(b.get("autopilot"))
        acts.append({"op": "cancel_request", "label": "Ask the robot to cancel it" if auto else "Help me cancel it",
                     "tip": "The robot cancels it through the market's own flow." if auto else
                     "A robot writes the steps as checklist items for you; it cancels nothing itself.",
                     "confirm": f"Ask the robot to cancel portfolio #{tid} through the market's own flow?" if auto else
                     f"Ask a robot to write the steps to cancel portfolio #{tid}? It cancels nothing itself.",
                     "danger": False})
        if not live_pos:
            acts.append({"op": "cancelled_myself", "label": "I already cancelled it",
                         "tip": "You cancelled the order at the market yourself; no robot is involved.",
                         "confirm": f"You cancelled portfolio #{tid} at the market? It is marked cancelled and its "
                                    "items can go into the next cart.", "danger": True})
    if st == "cancel_requested":
        acts.append({"op": "cancel_done", "label": "It is cancelled",
                     "tip": "The market confirmed the cancellation."
                            + (f" First: {_still_open(live_pos)}." if live_pos else ""),
                     "confirm": f"Portfolio #{tid} is cancelled at the market? Its items can go into the next cart.",
                     "danger": True})
        acts.append({"op": "cancel_failed", "label": "It could not be cancelled",
                     "tip": "It stays placed and monitored.",
                     "confirm": f"Portfolio #{tid} could not be cancelled? It stays placed and monitored.",
                     "danger": False})
    if st in LIVE:
        acts.append({"op": "monitoring", "label": "Save and ask the robot",
                     "tip": "The robot reads your instructions and sets up the positions monitor for this portfolio.",
                     "confirm": None, "danger": False})
        if (t.get("monitor_mode") or "") != "manual":
            acts.append({"op": "manual", "label": "I'll report it myself",
                         "tip": "No robot watches it: you report what happened when you know.", "confirm": None,
                         "danger": False})
    return acts


def _next_step(t: dict, b: dict, mon: dict, conflict_: dict | None, pos: list | None = None,
               held: list[dict] | None = None, sz: dict | None = None) -> str:
    """What the member does next with this portfolio."""
    st = t["status"]
    if conflict_ and conflict_["kind"] == "not_placed":
        return "The market shows it — confirm whether you placed it."
    from . import sizing
    if st in READY and (not held or sizing.robot_refused(t)) and sz is not None and not sz.get("failed"):
        said = sizing.next_step(t, b, sz.get("cart_state"), sz.get("cx"))
        if said:
            return said
    if st in READY and held:
        how = ("open the cart, pay at the market" if st == "cart_ready" else
               "have a robot build the market's cart, pay it," if (sz or {}).get("builds") and not
               (t.get("cart_url") or t.get("checkout_url")) else
               "place the order at the market (the lines below)")
        on = "it is" if len({int(q["id"]) for q in held}) == 1 else "they are"
        return f"{held_words(held)}: {on} on this card. Then {how} and press “I placed this order”."
    if st in ("committed", "open") and pos and not _live(pos):
        left = _unreported(t, pos)
        if left:
            shown = ", ".join(f"“{k}”" for k in left[:3]) + (" …" if len(left) > 3 else "")
            many = len(left) != 1
            keyless = _keyless(pos)
            if keyless:
                ids = ", ".join(_disp(p) for p in keyless[:3]) + (" …" if len(keyless) > 3 else "")
                return (f"Every reported position is closed, but {ids} did not say which lines "
                        f"{'it' if len(keyless) == 1 else 'they'} covered, so {len(left)} placed "
                        f"line{'s are' if many else ' is'} not confirmed ({shown}) — "
                        f"{'their items stay' if many else 'its item stays'} held. Press “Report what happened” to "
                        "say which lines were filled, sold or not filled.")
            return (f"Every reported position is closed, but {len(left)} placed line{'s were' if many else ' was'} "
                    f"never reported ({shown}) — {'their items stay' if many else 'its item stays'} held. Press "
                    "“Report what happened” (for example: not filled), or wait for the monitor.")
    if mon.get("old_order"):
        return ("Nothing has reported it since it was placed — an old order, so its items no longer stay out of new "
                "carts. Check at the market, then press “Report what happened” (for example: not filled), or "
                "release its items on the Positions tab.")
    if st == "cart_ready":
        return "Open the cart, pay at the market, then press “I placed this order”."
    if st == "proposed":
        return "Place the order at the market (the lines below), then press “I placed this order”."
    if st == "committed":
        mode = mon["mode"]
        if mode == "auto" and not mon["verified"]:
            return f"The positions monitor “{mon['monitor_name']}” reports it at its next run."
        if mode == "setting_up":
            return "A robot is setting up the positions monitor; it reports the portfolio when it is ready."
        if mode == "asking":
            return "The robot cannot see these positions — answer its question or report it yourself."
        if mode == "manual":
            return "Report what happened when you know: press “Report what happened”."
        if mode == "auto":
            return f"The positions monitor “{mon['monitor_name']}” follows it."
        return "Monitoring is set up when robots can run."
    if st == "open":
        return "The positions monitor follows it until every position is closed." if mon["mode"] != "manual" else \
            "Report each line when it is sold or closed."
    if st == "cancel_requested":
        return ("A robot is cancelling it through the market's own flow." if b.get("autopilot") else
                "A robot writes the steps to cancel it as checklist items; press “It is cancelled” when it is.")
    if st == "expired":
        return expired_step(t)
    if _discarded(t) and can_commit(t):
        return "If you placed it after all, press “I placed this order” within 7 days."
    return ""


def _text(t: dict, now: float, cost: float | None = None) -> str:
    st, n = t["status"], len(t["lines"])
    parts = []
    if t.get("committed_at") and st not in ("expired",) and not _discarded(t):
        parts.append(f"Placed by {'the robot' if t['meta'].get('committed_by') == 'robot' else 'you'} "
                     f"{_ago(t['committed_at'])}")
    elif st in READY:
        parts.append(f"Proposed {_ago(t['created_at'])}")
    elif st == "expired":
        parts.append(f"Expired {_ago((t['meta'].get('expired') or {}).get('at') or t['updated_at'])} without being "
                     "placed")
    elif _discarded(t):
        new = replaced_by(t)
        parts.append(f"{f'Replaced by portfolio #{new}' if new else 'Discarded'} "
                     f"{_ago(t['meta'].get('discarded_at') or t['updated_at'])}")
    elif st == "reverted":
        parts.append(f"Marked not placed {_ago(t.get('reverted_at') or t['updated_at'])}")
    placed = _placed_keys(t) if t.get("committed_at") else None
    parts.append(f"{n} line{'s' if n != 1 else ''}" + (f" ({len(placed)} placed)" if placed is not None
                                                        and len(placed) != len(_keys(t)) else ""))
    from .ledger import money
    from . import sizing
    clause = sizing.text_clause(t)
    if clause:
        parts.append(clause)
    total = cost if cost is not None else t.get("capital")
    if total:
        parts.append(f"total cost {money(total)}")
    if t.get("expected_profit") and st not in DONE:
        parts.append(f"expected profit {sizing.profit_words(t, money(t['expected_profit']))}")
    if t.get("realized_pnl") is not None:
        parts.append(f"realized {money(t['realized_pnl'])}")
    return " · ".join(parts)


EXCLUDED_LABELS = {"held": "Not in the cart — already held", "robot": "Left out of the cart by the robot",
                   "not_placed": "Lines you did not place", "sized": "Left out by the size you chose"}


def _excluded_label(excluded: list[dict]) -> str:
    """The heading over the rows left out of a portfolio."""
    kinds = {e["why"] if e["why"] in ("robot", "not_placed", "sized") else "held" for e in excluded}
    if not kinds:
        return ""
    return EXCLUDED_LABELS[kinds.pop()] if len(kinds) == 1 else "Left out of this portfolio"


def view(t: dict, *, b: dict | None = None, held: dict | None = None, pos: list | None = None,
         questions: list | None = None, holds: dict[int, list[dict]] | None = None,
         place_ctx: dict | None = None, accounting: list[dict] | None = None,
         settlements: dict[int, float | None] | None = None, duplicate_trades: set[int] | None = None) -> dict:
    from . import attempts, ledger, menus, orchestrator, portfolio_confidence, position_accounting as pa
    t = _parse(t)
    now = time.time()
    b = b or db.business(t["business_id"]) or {"id": t["business_id"], "autopilot": 0}
    held = ledger.held(b) if held is None and b.get("market_id") else (held or {})
    pos = _positions(t["id"]) if pos is None else pos
    accounting = pa.snapshot() if accounting is None else accounting
    financial_pos = [p for p in accounting if p.get("trade_id") == t["id"]]
    settlements = pa.settled_results([t], accounting) if settlements is None else settlements
    duplicate_trades = pa.duplicate_trade_ids(accounting) if duplicate_trades is None else duplicate_trades
    duplicate = t["id"] in duplicate_trades
    if holds is None:
        holds = orchestrator.portfolio_holds(b) if t["status"] in READY else {}
    held_by = holds.get(int(t["id"])) or [] if t["status"] in READY else []
    questions = _questions(t["business_id"], [t["id"]], holds).get(t["id"], []) if questions is None else questions
    elsewhere = _held_elsewhere(t, held, b)
    menu = attempt = None
    try:
        r = menus.ref(t.get("menu_id")) if t.get("menu_id") else None
        menu = {"id": r["id"], "seq": r.get("seq"), "label": r.get("label") or f"Menu #{r.get('seq')}",
                "status": r.get("status")} if r else None
        a = attempts.ref(t.get("attempt_id")) if t.get("attempt_id") else None
        attempt = {"id": a["id"], "seq": a.get("seq"), "label": a.get("label") or f"#{a.get('seq')}"} if a else None
    except Exception:
        pass
    conflict_ = conflict(t, pos)
    mon = _monitor(t, pos)
    st = t["status"]
    asking = st in LIVE and mon["mode"] == "asking"
    if st in READY or (conflict_ and conflict_["kind"] == "not_placed") or asking or \
            (st == "cancel_requested" and not b.get("autopilot")) or just_expired(t, now) is not None:
        group = "needs_you"
    elif st in LIVE:
        group = "live"
    else:
        group = "history"
    if (conflict_ and conflict_["kind"] == "not_placed") or asking or st in READY:
        state = "attention"
    else:
        state = {"committed": "waiting", "open": "ok", "cancel_requested": "working"}.get(st, "idle")
    placed = set(_placed_keys(t)) if st in LIVE or st in ("settled", "closed") else None
    from . import cart_avail, cart_progress, held_net, placing, sizing
    if place_ctx is None and (st in READY or st in LIVE):
        try:
            place_ctx = placing.context(b, [t])
        except Exception:
            place_ctx = None
    try:
        sz = sizing.card(t, b, builds=(place_ctx or {}).get("builds"),
                         kind=place_ctx.get("kind") if place_ctx is not None else None)
    except Exception as e:
        sz = sizing.card_fallback(t, b, e)
    place = None
    if place_ctx is not None:
        try:
            place = placing.block(t, b, place_ctx, sz)
            size_ = sz.get("size") or {}
            cart = size_.get("cart") or {}
            acts = cart.get("actions") or []
            if any((a.get("body") or {}).get("how") == "browser" for a in acts):
                site, _src = placing.site_for(b, t, execution=place_ctx["execution"], steps=place_ctx["steps"])
                mine = placing.browser_action(t, b, place_ctx, site, sz.get("cart_state"))
                if mine:
                    cart["actions"] = [{**a, "confirm": mine["confirm"]} if (a.get("body") or {}).get("how") ==
                                       "browser" else a for a in acts]
            if place and size_.get("open"):
                hows = {(a.get("body") or {}).get("how") for a in cart.get("actions") or []}
                if "browser" in hows:
                    place["browser"] = None
                if "robot" in hows:
                    place["build"] = None
        except Exception as e:
            events.emit("error", f"portfolio #{t['id']}: how to place it could not be shown ({type(e).__name__}: "
                                 f"{str(e)[:200]})", business_id=b.get("id"))
            place = None
    lines = []
    named = own_lines.card_items(b, t)
    for ln in t["lines"]:
        k = str(ln.get("key")) if ln.get("key") not in (None, "") else ""
        h = elsewhere.get(k) if k else None
        lines.append({"key": k, "title": ln.get("title") or "", "qty": ln.get("qty"), "unit_cost": ln.get("unit_cost"),
                      **({"items": named[k]} if k and named.get(k) else {}),
                      "held_net": held_net.line_words(ln),
                      "expected_profit": ln.get("expected_profit"), "url": sizing.line_url(ln.get("url"), t),
                      "held_elsewhere": bool(h), "held_label": h["label"] if h else "",
                      "placed": (k in placed) if placed is not None else None,
                      **(sz["lines"].get(k) or {"size_qty": None, "placed_qty": None, "qty_label": ""})})
    excluded = [{"key": str(e.get("key")), "label": str(e.get("label") or e.get("reason") or e.get("why") or "left out"),
                 "why": e.get("why") or "", "reason": e.get("reason") or "",
                 **{k: e[k] for k in ("kind", "defect") if e.get(k) not in (None, "")}}
                for e in t["excluded"] if isinstance(e, dict) and e.get("key") not in (None, "")]
    realized = settlements.get(t["id"], t.get("realized_pnl"))
    if realized is None and t["id"] not in settlements:
        realized = _realized(financial_pos)
    financial_t = {**t, "realized_pnl": realized}
    accounting_note = "Its positions are counted under another portfolio in account totals." if duplicate else ""
    text = _text(financial_t, now, sz["cost"]["value"])
    if accounting_note:
        text += " · " + accounting_note
    return {"id": t["id"], "business_id": t["business_id"], "title": t.get("title") or "", "status": st,
            "status_label": _pays_label(t, b) if not held_by and not _discarded(t) else status_label(t, True),
            "state": state, "label": f"Portfolio #{t['id']} · {_short(t)}",
            "text": text, "next_step": _next_step(t, b, mon, conflict_, pos, held_by, sz),
            "accounting": {"duplicate_portfolio": duplicate, "note": accounting_note},
            "held_by": [int(q["id"]) for q in held_by],
            "capital": t.get("capital"), "expected_profit": t.get("expected_profit"), "realized_pnl": realized,
            "confidence": portfolio_confidence.view(t, b),
            "prediction_notice": predictions.safe_notice(t.get("fit_id")),
            "cost": sz["cost"], "size": sz["size"], "lines_words": sz["lines_words"],
            "held_net": held_net.card_words(t),
            "lines": lines, "excluded": excluded, "excluded_label": _excluded_label(excluded),
            "cart_url": t.get("cart_url") or "",
            "checkout_url": t.get("checkout_url") or "", "open_cart": _open_cart(t, b), "menu": menu, "attempt": attempt, "monitor": mon,
            "positions": [ledger.position_item(p, held, now) for p in financial_pos], "conflict": conflict_,
            "actions": _actions(t, b, pos, elsewhere, menu), "questions": questions, "created_at": t["created_at"],
            "committed_at": t.get("committed_at"), "closed_at": t.get("closed_at"), "group": group,
            "place": place, "browser_pay": placing.browser_pay(t, b),
            "cart_progress": cart_progress.card(t, b, sz.get("cart_state")),
            "cart_choice": cart_avail.note(b, t, sz.get("cart_state")),
            "paid": _paid(t), "checkout_tip": _checkout_tip(t, b), **_robot_pays_fields(t, b),
            "autopilot_line": _autopilot_line(t, b),
            "overlap": sizing.overlap_words(t)}


def _pays_label(t: dict, b: dict | None) -> str:
    from . import autopay
    try:
        if b and t["status"] in autopay.WORDS["status_pays"] and autopay.who_pays(b, t) == "robot_browser":
            return autopay.WORDS["status_pays"][t["status"]]
    except Exception:
        pass
    return status_label(t)


def _robot_pays_fields(t: dict, b: dict | None) -> dict:
    from . import autopay, cart_avail
    from .sizing import robot_refused as sizing_refused
    try:
        if not b or t["status"] not in READY:
            return {}
        if autopay.pay_by(t):
            return {"pay_robot": autopay._robot_pays_action(t["id"])} if autopay.on(b) and \
                not sizing_refused(t) and not cart_avail.held(t) else {}
        if autopay.who_pays(b, t) != "robot_browser":
            return {"pay_myself": autopay._pay_myself_action(t["id"], False)} if autopay.stands_words(b, t) else {}
        running = bool(autopay.active_run(b["id"], t["id"]))
        return {"robot_pays": True, "checkout_label": autopay.WORDS["link_paying" if running else "link_pays"],
                "pay_myself": autopay._pay_myself_action(t["id"], running)}
    except Exception:
        return {}


def _open_cart(t: dict, b: dict | None) -> str:
    from . import autopay
    return autopay.open_href(b, t)


def _autopilot_line(t: dict, b: dict | None) -> dict | None:
    from . import autopay
    return autopay.card_line(b, t)


def _checkout_tip(t: dict, b: dict | None) -> str:
    from . import autopay
    try:
        if b and autopay.who_pays(b, t) == "robot_browser":
            return autopay.WORDS["checkout_tip"]
    except Exception:
        pass
    return CHECKOUT_TIP


CHECKOUT_TIP = ("Open the market's checkout in a new tab — pay there yourself, then come back and press “I placed this "
                "order”")


def _paid(t: dict) -> dict | None:
    from . import autopay
    try:
        return autopay.paid_view(t)
    except Exception:
        return None


def listing(b: dict, limit: int = 100) -> dict:
    from . import ledger, orchestrator, shadow, position_accounting as pa
    rows = db.q("SELECT * FROM trades WHERE business_id=? ORDER BY id DESC LIMIT ?", (b["id"], int(limit)))
    accounting = pa.snapshot()
    all_rows = db.q("SELECT id, business_id, status, capital, expected_profit, realized_pnl, meta, updated_at FROM "
                    "trades WHERE business_id=?", (b["id"],))
    ended = [t for t in all_rows if t["status"] in ("settled", "closed")]
    settlements = pa.settled_results(ended, accounting)
    duplicate_trades = pa.duplicate_trade_ids(accounting)
    held = ledger.held(b)
    by_trade: dict[int, list] = {}
    if rows:
        marks = ",".join("?" for _ in rows)
        for p in db.q(f"SELECT p.*, b.name business_name FROM positions p LEFT JOIN businesses b ON "
                      f"b.id=p.business_id WHERE p.trade_id IN ({marks}) ORDER BY p.updated_at DESC",
                      [r["id"] for r in rows]):
            by_trade.setdefault(p["trade_id"], []).append(p)
    holds = orchestrator.portfolio_holds(b) if any(r["status"] in READY for r in rows) else {}
    qs = _questions(b["id"], [r["id"] for r in rows], holds)
    from . import placing
    try:
        pcx = placing.context(b, rows) if any(r["status"] in READY or r["status"] in LIVE for r in rows) else None
    except Exception:
        pcx = None
    views = [view(t, b=b, held=held, pos=by_trade.get(t["id"], []), questions=qs.get(t["id"], []), holds=holds,
                  place_ctx=pcx, accounting=accounting, settlements=settlements,
                  duplicate_trades=duplicate_trades) for t in rows]
    shadow.decorate(b, views)
    rank = {"needs_you": 0, "live": 1, "history": 2}
    views.sort(key=lambda v: (rank[v["group"]], -v["id"]))
    from .autopay import NO_MONEY_LABEL, no_money
    money_rows = [t for t in all_rows if not no_money(t) and t["id"] not in duplicate_trades]
    live_money = [t for t in money_rows if t["status"] in LIVE]
    realized = [settlements.get(t["id"], t["realized_pnl"]) for t in money_rows
                if t["status"] in ("settled", "closed")]

    def known_sum(values):
        known = [float(v) for v in values if v is not None]
        return sum(known) if known else None

    s = {"n": len(all_rows), "ready": sum(t["status"] in READY for t in all_rows),
         "live": sum(t["status"] in LIVE for t in all_rows),
         "closed": sum(t["status"] in ("settled", "closed") for t in all_rows),
         "coded": sum(t["status"] in (*LIVE, "settled", "closed") and no_money(t) for t in all_rows),
         "cap": known_sum(t["capital"] for t in live_money),
         "exp": known_sum(t["expected_profit"] for t in live_money),
         "est": sum(bool((db.jload(t["meta"], {}) or {}).get("expected_estimated")) for t in live_money),
         "realized": known_sum(realized)}
    ready, live, closed = int(s["ready"] or 0), int(s["live"] or 0), int(s["closed"] or 0)
    recent = sum(just_expired(t) is not None for t in all_rows)
    bits = ([ready_label(ready, len(holds))] if ready else []) + ([f"{live} live"] if live else []) + \
        ([f"{ledger.money(s['cap'])} at work"] if s["cap"] else []) + \
        ([f"realized {ledger.money(s['realized'])}"] if s["realized"] is not None else []) + \
        ([JUST_EXPIRED.format(n=recent)] if recent else []) + \
        ([f"{closed} done"] if closed and not live and not ready else [])
    from . import sizing
    summary = {"ready": ready, "live": live, "closed": closed, "just_expired": recent,
               "capital_at_work": float(s["cap"] or 0),
               "duplicate_portfolios": sum(t["id"] in duplicate_trades for t in all_rows),
               "held": min(len(holds), ready), "held_label": HELD_TILE,
               "expected": float(s["exp"] or 0), "realized": float(s["realized"] or 0),
               "no_money": int(s["coded"] or 0), "no_money_label": NO_MONEY_LABEL[:1].upper() + NO_MONEY_LABEL[1:],
               "expected_text": sizing.expected_words(float(s["exp"] or 0), int(s["est"] or 0), live),
               "label": " · ".join(bits) if bits else (EMPTY["label"] if not s["n"] else "Nothing live")}
    gate_held: list = []
    empty = None if s["n"] else dict(EMPTY)
    try:
        from . import portfolio_review
        gate_held = portfolio_review.held_cards(b["id"]) or []
        if gate_held and empty:
            x = gate_held[0]
            v = x.get("verdict_in")
            empty = dict(portfolio_review.WORDS["empty_held"]["held" if x.get("state") == "held" or v == "critical"
                                                              else "passed" if v else
                                                              "waiting" if x.get("waiting") else "reviewing"])
    except Exception:
        gate_held = []
    return {"portfolios": views, "summary": summary, "label": summary["label"],
            "unplaced": shadow.tab_view(b, any_portfolio=bool(s["n"])),
            "empty": empty, "budget": sizing.budget_view(b), "held": gate_held}


def ref(tid: int | None) -> dict | None:
    t = _row(tid) if tid is not None else None
    if not t:
        return None
    return {"id": t["id"], "label": f"Portfolio #{t['id']} · {_short(t)}", "status": t["status"],
            "status_label": status_label(t)}


def lane(b: dict) -> dict:
    lane_ = {"id": "portfolios", "title": "Portfolios", "tab": "portfolios", "state": "idle", "label": "", "text": "",
             "numbers": []}
    from .autopay import NO_MONEY_SQL
    rows = db.q(f"SELECT status, COUNT(*) n, SUM(monitor_mode='asking') asking, SUM(CASE WHEN NOT {NO_MONEY_SQL} "
                "THEN capital END) cap FROM trades WHERE business_id=? GROUP BY status", (b["id"],))
    by = {r["status"]: r for r in rows}

    def n(*sts):
        return sum(int(by[s]["n"]) for s in sts if s in by)
    asking = sum(int(by[s]["asking"] or 0) for s in LIVE if s in by)
    ready, live, cancelling, done = n(*READY), n(*LIVE), n("cancel_requested"), n("settled", "closed")
    operating = bool((b.get("meta") or {}).get("operating_since")) or b.get("stage") == "monitor"
    if not rows:
        if not operating:
            return {**lane_, "state": "off", "label": "starts after setup", "text": EMPTY["text"]}
        return {**lane_, "label": EMPTY["label"], "text": EMPTY["text"]}
    from .ledger import money
    cap = sum(float(by[s]["cap"] or 0) for s in LIVE if s in by)
    lane_["numbers"] = [{"label": "ready", "value": str(ready)}, {"label": "live", "value": str(live)},
                        {"label": "done", "value": str(done)}]
    from . import autopay
    robot_n = min(ready, autopay.robot_ready(b)) if ready else 0
    robot_words = autopay.robot_ready_words(robot_n)
    if ready and robot_n >= ready:
        lane_.update(state="working", label=f"{robot_n} the robot pays",
                     text=robot_words[:1].upper() + robot_words[1:] + ".")
    elif ready:
        from . import orchestrator
        holds = orchestrator.portfolio_holds(b)
        qs = list({q["id"]: q for p in holds.values() for q in p}.values())
        lane_.update(state="attention", label=ready_label(ready - robot_n, len(holds)),
                     text=(f"{held_words(qs, list(holds))}, then place {'it' if len(holds) == 1 else 'them'} at the "
                           "market and press “I placed this order”." if holds else
                           "Place it at the market, then press “I placed this order”.")
                     + (f" Then {robot_words}." if robot_n else ""))
    elif asking:
        lane_.update(state="attention", label=f"{asking} need{'s' if asking == 1 else ''} your help to monitor",
                     text="The robot cannot see these positions — answer its question or report it yourself.")
    elif cancelling:
        lane_.update(state="working", label=f"{cancelling} being cancelled", text="Through the market's own flow.")
    elif live:
        lane_.update(state="ok", label=f"{live} live", text=f"{money(cap)} at work" if cap else "Monitored")
    else:
        recent = sum(just_expired(r) is not None for r in db.q(
            "SELECT status, meta, updated_at FROM trades WHERE business_id=? AND status='expired' AND updated_at>=?",
            (b["id"], time.time() - EXPIRED_NEEDS_YOU_H * 3600))) if "expired" in by else 0
        if recent:
            lane_.update(state="idle", label=JUST_EXPIRED.format(n=recent), text=just_expired_text(recent))
        else:
            lane_.update(state="idle", label=f"{done} done" if done else "Nothing live",
                         text="The next menu proposes the next portfolio.")
    return lane_



def _answer_hook(task: dict, answer: str) -> bool:
    ref_ = str(task.get("ref") or "")
    if task.get("category") != "monitoring" or not ref_.startswith("portfolio:"):
        return False
    opts = task.get("options")
    opts = db.jload(opts, []) if isinstance(opts, str) or opts is None else opts
    if list(opts or []) not in (list(ASK_OPTIONS), list(CANCEL_ANSWERS)):
        return False
    t = _row(ref_.split(":", 1)[1])
    if not t:
        return True
    b = db.business(t["business_id"])
    if not b:
        return True
    a = (answer or "").strip()
    if a in CANCEL_ANSWERS:
        op, body = CANCEL_ANSWERS[a], {}
    elif t["status"] not in LIVE:
        return True
    elif a == ASK_OPTIONS[0]:
        op, body = "manual", {}
    elif a == ASK_OPTIONS[1]:
        op, body = "monitoring", {"instructions": t.get("monitor_instructions") or ""}
    else:
        op, body = "monitoring", {"instructions": a[:4000]}
    try:
        apply_op(t["id"], op, body, who="member")
    except Exception as e:
        msg = e.detail if isinstance(e, HTTPException) and isinstance(e.detail, str) else \
            "; ".join(e.detail.get("errors", [])) if isinstance(e, HTTPException) and isinstance(e.detail, dict) \
            else str(e)
        events.emit("supervisor" if isinstance(e, HTTPException) else "error",
                    f"answer “{a[:80]}” about portfolio #{t['id']} not applied: {msg}", business_id=b["id"])
        db.notify(b["id"], "warn", f"“{b['name']}”: your answer about portfolio #{t['id']} was not applied — {msg}")
    return True


def register_hooks(hooks: list) -> None:
    """app.py's ANSWER_HOOKS: this module takes the answers of its own questions (registered once)."""
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



@router.get("/api/businesses/{bid}/portfolios")
def get_portfolios(bid: str):
    return listing(_biz(bid))


@router.get("/api/portfolios/{tid}/cart")
def open_cart(tid: int, request: Request, as_: str = Query("", alias="as")):
    """The app's own link to a ready portfolio's cart (autopay.open_href): it notes that the member has the cart, then sends the browser to the market."""
    from . import autopay
    t = _row(tid)
    b = db.business(t["business_id"]) if t else None
    if not b:
        raise HTTPException(404, f"no portfolio #{tid}")
    c, site = caller.of(request), (request.headers.get("sec-fetch-site") or "").lower()
    taken = as_ == "member" and c["agent"] and t["status"] in READY and autopay.who_pays(b, t) != "member"
    link = "" if c["name"] or taken or site in ("cross-site", "same-site") else \
        autopay.open_cart(b, t, as_member=as_ == "member", who=c["label"])
    if not re.match(r"https?://", link, re.I):
        link = f"../../../#/b/{b['id']}/portfolios?p={tid}"
    return RedirectResponse(link, status_code=303, headers={"Cache-Control": "no-store"})


@router.post("/api/portfolios/{tid}/{op}")
def post_portfolio_op(tid: int, op: str, request: Request, body: dict = Body(default={})):
    c = caller.of(request)
    return apply_op(tid, op, body, who=c["label"] if c["agent"] else "member")



def _run_tid(ctx: dict, b: dict) -> tuple[int | None, str]:
    r = db.q1("SELECT role FROM runs WHERE id=? AND business_id=?", (ctx.get("run_id"), b["id"])) \
        if ctx.get("run_id") else None
    role = (r or {}).get("role") or ""
    m = re.match(r"^portfolio_(?:cancel|monitor):(\d+)$", role)
    if m:
        return int(m.group(1)), ""
    if role == "portfolio_monitor":
        ids = _unlinked(b["id"])
        if len(ids) == 1:
            return ids[0], ""
        return None, (f"id: required — {len(ids)} portfolios wait for monitoring ({', '.join(f'#{i}' for i in ids)})"
                      if ids else "id: required — no placed portfolio waits for monitoring")
    return None, "id: required (the portfolio number, --id N)"


def _robot_trade(ctx: dict, b: dict, body: dict, errs: list) -> dict | None:
    tid = _int(body.get("id")) if body.get("id") not in (None, "") else None
    if body.get("id") not in (None, "") and tid is None:
        errs.append("id: a portfolio number, e.g. 7")
        return None
    if tid is None:
        tid, why = _run_tid(ctx, b)
        if tid is None:
            errs.append(why)
            return None
    t = _row(tid)
    if not t or t["business_id"] != b["id"]:
        errs.append(f"id: portfolio #{tid} is not a portfolio of this business (`hcb trade list`)")
        return None
    return t


def _cmd_portfolio_monitor(ctx: dict, body: dict) -> dict:
    """`hcb trade monitor`: auto → record the monitor and run it once now, so the robot sees at once whether it reports this portfolio; asking → a question for the member; manual → the member reports it."""
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    errs: list[str] = []
    t = _robot_trade(ctx, b, body, errs)
    mode = body.get("mode")
    for f in ("monitor", "question", "note"):
        if body.get(f) is not None and not isinstance(body.get(f), str):
            errs.append(f"{f}: text")
    name = body["monitor"].strip() if isinstance(body.get("monitor"), str) else ""
    question = body["question"].strip() if isinstance(body.get("question"), str) else ""
    note = body["note"].strip()[:1000] if isinstance(body.get("note"), str) else ""
    if mode not in ("auto", "asking", "manual"):
        errs.append("mode: auto | asking | manual")
    mon = None
    if mode == "auto":
        mon = db.q1("SELECT * FROM monitors WHERE business_id=? AND name=?", (b["id"], name)) if name else None
        if not name:
            errs.append("monitor: the name of the registered positions monitor (--monitor positions)")
        elif not mon:
            errs.append(f"monitor: no monitor named {name} — register it first: `hcb monitor add --name {name} --kind "
                        "trade_status --script monitors/positions.py --every 30m`")
        elif mon["kind"] != "trade_status":
            errs.append(f"monitor: {name} is a {mon['kind']} monitor — register it with --kind trade_status")
        elif not mon["script"]:
            errs.append(f"monitor: {name} runs a prompt, not a script — a positions monitor is a script "
                        "(--script monitors/positions.py)")
    if mode == "asking" and len(question) < 10:
        errs.append("question: exactly what you need from the member to see these positions (≥10 characters)")
    if errs:
        raise Bad(errs)
    if t["status"] not in LIVE:
        raise HTTPException(409, f"portfolio #{t['id']} is {status_label(t)} — nothing to monitor")
    tid = t["id"]
    if mode != "manual" and (t.get("monitor_mode") or "") == "manual":
        raise HTTPException(409, f"the member reports portfolio #{tid} by hand — leave it")
    if mode == "manual":
        db.x("UPDATE trades SET monitor_mode='manual', monitor_note=?, updated_at=? WHERE id=? AND business_id=?",
             (note or "the robot: the member reports it by hand", time.time(), tid, b["id"]))
        _emit(ctx, "tool", f"portfolio #{tid}: the member reports it by hand")
        out: dict = {"ok": True, "id": tid, "mode": "manual"}
    elif mode == "asking":
        ref_ = f"portfolio:{tid}"
        dup = db.q1("SELECT id FROM tasks WHERE business_id=? AND ref=? AND category='monitoring' AND status='open'",
                    (b["id"], ref_))
        if dup:
            qid = dup["id"]
        else:
            qid = db.insert("tasks", {"business_id": b["id"], "list": "question", "title": question,
                                      "body": (note + "\n\n" if note else "") + ASK_TAIL,
                                      "options": db.jdump(ASK_OPTIONS), "links": "[]", "owner": "user",
                                      "category": "monitoring", "ref": ref_, "status": "open", "created_by": "agent",
                                      "run_id": ctx.get("run_id"), "created_at": time.time(),
                                      "updated_at": time.time()})
            db.notify(b["id"], "info", f"“{b['name']}”: the robot needs your help to monitor portfolio #{tid}: "
                                       f"{question}", task_id=qid)
            events.state(b["id"], "tasks")
        db.x("UPDATE trades SET monitor_mode='asking', monitor_note=?, updated_at=? WHERE id=? AND business_id=? "
             "AND COALESCE(monitor_mode,'')!='manual'", (note or question[:300], time.time(), tid, b["id"]))
        _emit(ctx, "tool", f"portfolio #{tid}: asked the member how to see its positions (question #{qid})")
        out = {"ok": True, "id": tid, "mode": "asking", "question_id": qid, "duplicate": bool(dup)}
    else:
        db.x("UPDATE trades SET monitor_mode='auto', monitor_name=?, monitor_note=?, updated_at=? WHERE id=? "
             "AND business_id=? AND COALESCE(monitor_mode,'')!='manual'", (name, note, time.time(), tid, b["id"]))
        t0 = time.time()
        code, output = scheduler_scripts.run_script(b, "monitors", mon)
        rep = db.q1("SELECT COUNT(*) n, SUM(trade_id=?) linked FROM positions WHERE business_id=? AND last_seen_at>=?",
                    (tid, b["id"], t0))
        reported, linked = int(rep["n"] or 0), int(rep["linked"] or 0)
        if code == -2:
            hint = "the monitor is running right now — run this again in a minute"
        elif code == -3:
            hint = (f"the monitor waits for its turn for memory ({output.split(': ', 1)[-1][:200]}) — it runs within "
                    "a minute or two; run this again then")
        elif linked:
            hint = f"it reports portfolio #{tid} — monitoring works"
        elif reported:
            hint = (f"it reported {reported} position(s) but none with trade_id {tid} — make it report `trade_id` and "
                    "`key` for this portfolio's positions, then run this again")
        else:
            hint = (f"it reported no position (exit {code}) — fix monitors/positions.py so it calls `hcb position "
                    "upsert` with every position, then run this again; no way to see them → --mode asking")
        _emit(ctx, "tool", f"portfolio #{tid}: monitor {name} ran (exit {code}) — {reported} reported, {linked} linked")
        out = {"ok": True, "id": tid, "mode": "auto", "monitor": name, "exit": code, "output": (output or "")[-3000:],
               "reported": reported, "linked_to_this_portfolio": linked, "hint": hint}
    events.state(b["id"], "portfolios")
    events.state(b["id"], "trades")
    v = view(_row(tid))
    return {**out, "status": v["status"], "status_label": v["status_label"], "monitor_view": v["monitor"]}


def _cmd_portfolio_status(ctx: dict, body: dict) -> dict:
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    errs: list[str] = []
    t = _robot_trade(ctx, b, body, errs)
    status = body.get("status")
    if status not in ("cancelled", "closed", "committed", "open"):
        errs.append("status: cancelled | closed | committed | open")
    if body.get("realized_pnl") is not None and not _number(body.get("realized_pnl")):
        errs.append("realized_pnl: a number")
    if body.get("note") is not None and not isinstance(body.get("note"), str):
        errs.append("note: text")
    if errs:
        raise Bad(errs)
    if t["status"] != "cancel_requested":
        ended = status in ("cancelled", "closed") and t["status"] in ("cancelled", "closed")
        kept = status in ("committed", "open") and t["status"] in ("committed", "open") and t.get("revert_requested_at")
        if ended or kept:
            return {"ok": True, "id": t["id"], "status": t["status"], "status_label": status_label(t),
                    "stored": "unchanged"}
        raise HTTPException(409, "live portfolios move from the positions you report — use hcb position upsert")
    b = db.business(b["id"]) or b
    if not b.get("autopilot"):
        raise HTTPException(409, "autopilot is OFF: you report no outcome — the member presses “It is cancelled” or "
                                 "“It could not be cancelled” after following your checklist steps; report the "
                                 "positions you see with hcb position upsert")
    op = "cancel_done" if status in ("cancelled", "closed") else "cancel_failed"
    payload = {k: body[k] for k in ("note", "realized_pnl") if body.get(k) not in (None, "")}
    v = apply_op(t["id"], op, payload, who="robot")
    _emit(ctx, "tool", f"portfolio #{t['id']}: {v['status_label']}")
    return {"ok": True, "id": t["id"], "status": v["status"], "status_label": v["status_label"], "stored": "applied"}


def register_agent_commands() -> None:
    """The robots' `hcb …` commands of this module."""
    from .agent_api import handler
    handler("portfolio_monitor")(_cmd_portfolio_monitor)
    handler("portfolio_status")(_cmd_portfolio_status)
