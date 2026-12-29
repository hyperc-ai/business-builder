from __future__ import annotations

import hashlib
import math
import re
import os
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import db, events

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS action_alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL UNIQUE, business_id TEXT, kind TEXT NOT NULL,
  auto INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '',
  href TEXT NOT NULL DEFAULT '', until REAL, created_at REAL NOT NULL, seen_at REAL, gone_at REAL,
  mail TEXT NOT NULL DEFAULT '', mail_tries INTEGER NOT NULL DEFAULT 0, mail_next_at REAL,
  mail_error TEXT NOT NULL DEFAULT '', mailed_at REAL);
CREATE INDEX IF NOT EXISTS action_alerts_open ON action_alerts(gone_at, auto, seen_at);
CREATE INDEX IF NOT EXISTS action_alerts_mail ON action_alerts(mail, gone_at);
""")

KINDS = ("portfolio", "position", "portfolio_auto", "position_auto")
MEMBER_KINDS = ("portfolio", "position")
SETTING_EMAIL = "action_alerts_email"
SETTING_STARTED = "action_alerts_started_at"
SWEEP_S = 20.0
SIGNAL_S = 2.0
MAIL_DELAY_S = 60.0
MAIL_RETRY_S = (120, 300, 900, 1800, 3600, 3600, 3600)
MAIL_GIVE_UP_S = 86400.0
AUTO_KEEP_S = 6 * 3600.0
AUTO_ACT_WINDOW_S = 86400.0
RE_POSTS = ("list", "reprice")
LIST_MAX = 100
HUB_PATH = "/v1/member-alerts/mail"

WORDS = {
    "dialog_title": "Waiting for you on Positions",
    "dialog_sub": "Nothing here happens on autopilot — each one is yours to do.",
    "dialog_more": "{n} more waiting — all of them are on Positions.",
    "kind": {"portfolio": "Portfolio to place", "position": "Position action"},
    "open": "Open",
    "open_tip": "Go to it now (this dialog closes; the red count on Positions stays until it is done)",
    "open_all": "Open Positions",
    "open_all_tip": "The Positions page: every portfolio and position of your businesses",
    "later": "Later",
    "later_tip": "Close this — the red count on Positions keeps reminding you until each one is done",
    "closes": "closes {when}",
    "auto_prefix": "Autopilot",
    "auto_portfolio": "The pay robot is placing portfolio #{id}",
    "auto_act": {"list": "Listed {qty} × {item} at {price}", "reprice": "Repriced {item} to {price}",
                 "order": "Sold {qty} × {item} at {price}", "accept": "Sold {qty} × {item} at {price}",
                 "closeout": "Closed out {qty} × {item} at {price} — the horizon came",
                 "cancel": "Took down the listing of {item}", "revise": "Updated the listing of {item}"},
    "badge_portfolios": "{n} portfolio{s} ready to place",
    "badge_positions": "{n} position action{s} waiting for you",
    "badge_tip": "Waiting for you: {what} — open Positions",
    "email_label": "E-mail me when a portfolio or a position action waits for me",
    "email_tip": ("One e-mail to your HyperC account's address when a portfolio is ready to place or an exit price is "
                  "yours to set on the venue (several at once go in one e-mail). Nothing on autopilot is mailed."),
    "mail_subject_one": "Business Builder: {title}",
    "mail_subject_many": "Business Builder: {n} things wait for you — {what}",
    "mail_head": "These wait for you in Business Builder:",
    "mail_closes": "(closes {when})",
    "mail_foot": ("Open Business Builder → Positions to act on them. A portfolio expires unplaced with its menu; an exit "
                  "price is yours to set on the venue while automatic exit is off."),
    "mail_why": "You get this because e-mail alerts are on in Business Builder (Positions page → E-mail me).",
    "mail_state": {"": "waiting to be mailed", "sent": "e-mailed", "skipped": "not e-mailed (it waited before alerts "
                   "began)", "off": "not e-mailed (e-mail alerts are off)", "failed": "not e-mailed",
                   "gone": "not e-mailed (it was done first)", "none": "not e-mailed (no HyperC account)"},
    "seen_agent": "Only the member marks alerts seen — {who} cannot.",
}


def enabled() -> bool:
    """The background pass (HCB_ACTION_ALERTS=off in tests: they call sweep() and mail_pass() themselves)."""
    return os.environ.get("HCB_ACTION_ALERTS", "on").strip().lower() not in ("off", "0", "false", "no")


def email_on() -> bool:
    return bool(db.get_setting(SETTING_EMAIL, True))


def _exec(sql: str, args: Any = ()) -> int:
    """A write → how many rows it changed (db.x answers the last row id)."""
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(sql, tuple(args))
        conn.commit()
        return cur.rowcount



def _group(kind: str | None) -> str:
    """The kind of act an exit price item asks for: a price to set (list/reprice), a sale, the close-out, a take-down."""
    k = str(kind or "")
    return "close" if k == "closeout" else "sale" if k in ("order", "accept") else \
        "down" if k == "cancel" else "price"


def _waiting_portfolios() -> tuple[list[dict], list[dict]]:
    """(the member's to place, the pay robot's) — each {ref, business_id, title, detail, href, until, id}."""
    from . import autopay, portfolio_tasks
    rows = portfolio_tasks._rows()
    if not rows:
        return [], []
    mine, known = portfolio_tasks._mine(rows)
    mine_ids = {int(r["id"]) for r in mine}
    member, robot = [], []
    cards = {}
    if mine:
        try:
            cards = {int(c["id"]): c for c in portfolio_tasks.cards()}
        except Exception:
            cards = {}
    for r in rows:
        tid, bid = int(r["id"]), r["business_id"]
        b = known.get(bid) or db.business(bid) or {"id": bid, "name": ""}
        name = b.get("name") or ""
        if tid in mine_ids:
            c = cards.get(tid) or {}
            member.append({"ref": f"portfolio:{tid}", "business_id": bid, "kind": "portfolio", "auto": 0,
                           "title": c.get("title") or portfolio_tasks.WORDS["title"].format(id=tid),
                           "detail": name, "href": c.get("href") or f"#/b/{bid}/portfolios?p={tid}",
                           "until": c.get("until")})
        elif tid in autopay.robot_ready_ids(b):
            robot.append({"ref": f"portfolio-auto:{tid}", "business_id": bid, "kind": "portfolio_auto", "auto": 1,
                          "title": WORDS["auto_portfolio"].format(id=tid), "detail": name,
                          "href": f"#/b/{bid}/portfolios?p={tid}", "until": None})
    return member, robot


def _waiting_items() -> list[dict]:
    """The exit price items open for the member (execution.TASK_REF) — not an archived business's."""
    from . import execution
    rows = db.q("SELECT t.id, t.business_id, t.title, b.name bname FROM tasks t JOIN businesses b ON b.id=t.business_id "
                "WHERE t.list='checklist' AND t.status='open' AND t.ref LIKE ? AND COALESCE(b.status,'')!='archived' "
                "ORDER BY t.id", (execution.TASK_REF + "%",))
    if not rows:
        return []
    marks = ",".join("?" * len(rows))
    kinds = {int(r["task_id"]): r["kind"] for r in db.q(
        f"SELECT task_id, kind FROM exit_prices WHERE task_id IN ({marks}) AND status='task' ORDER BY id",
        [r["id"] for r in rows])}
    return [{"ref": f"exit-item:{r['id']}:{_group(kinds.get(int(r['id'])))}", "business_id": r["business_id"],
             "kind": "position", "auto": 0, "title": r["title"] or "", "detail": r["bname"] or "",
             "href": execution.tab_link(r["business_id"]), "until": None, "task_id": int(r["id"])} for r in rows]


def _item_name(bid: str, pid: str, key: str) -> str:
    """A position's name for a toast: its portfolio line's title, else the key."""
    p = db.q1("SELECT trade_id, detail FROM positions WHERE id=?", (pid,)) if pid else None
    if p:
        d = db.jload(p.get("detail"), {}) or {}
        if d.get("title"):
            return str(d["title"])[:80]
        if p.get("trade_id"):
            t = db.q1("SELECT lines FROM trades WHERE id=?", (p["trade_id"],))
            for ln in db.jload((t or {}).get("lines"), []) or []:
                if isinstance(ln, dict) and ln.get("key") == key and ln.get("title"):
                    return str(ln["title"])[:80]
    return str(key or pid or "a position")[:80]


def _same(a: Any, b: Any) -> bool:
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return a is None and b is None


def _unchanged(r: dict) -> bool:
    prev = db.jload(r.get("prev"), None) if r.get("prev") else None
    return r["kind"] in RE_POSTS and isinstance(prev, list) and len(prev) == 3 and prev[0] in RE_POSTS \
        and _same(prev[1], r["price"]) and _same(prev[2], r["qty"])


def _auto_acts(since: float) -> list[dict]:
    from . import execution
    marks = ",".join("?" * len(execution.VENUE_ACTIONS))
    asks = [k for k in execution.VENUE_ACTIONS if k != "revise"]
    rows = db.q(f"SELECT e.id, e.business_id, e.position_id, e.key, e.kind, e.price, e.qty, b.name bname, "
                f"(SELECT json_array(p.kind, p.price, p.qty) FROM exit_prices p WHERE p.business_id=e.business_id AND "
                f"p.position_id=e.position_id AND p.id<e.id AND p.status='confirmed' AND p.kind IN "
                f"({','.join('?' * len(asks))}) "
                f"ORDER BY p.id DESC LIMIT 1) prev FROM exit_prices e "
                f"JOIN businesses b ON b.id=e.business_id WHERE e.mode='auto' AND e.status='confirmed' AND e.kind IN "
                f"({marks}) AND e.ts>? ORDER BY e.id DESC LIMIT 200",
                (*asks, *execution.VENUE_ACTIONS, since))
    out = []
    for r in reversed(rows):
        if _unchanged(r):
            continue
        item = _item_name(r["business_id"], r["position_id"], r["key"])
        words = WORDS["auto_act"].get(r["kind"]) or WORDS["auto_act"]["order"]
        title = words.format(qty=execution._plain(r["qty"]) or "", item=item, price=execution.money(r["price"]))
        out.append({"ref": f"exit-act:{r['id']}", "business_id": r["business_id"], "kind": "position_auto", "auto": 1,
                    "title": title, "detail": r["bname"] or "", "href": execution.tab_link(r["business_id"]),
                    "until": None})
    return out



_lock = threading.Lock()
_wake = threading.Event()
_state: dict[str, Any] = {"swept": 0.0, "mailing": False, "listening": False}
WAKE_ON = ("trades", "portfolios", "checklist", "exit", "tasks", "positions")


def _on_event(kind: str, text: str, _bid: str | None) -> None:
    """events.add_listener: a signal that may change what waits wakes the next tick's sweep (a flag, nothing else)."""
    if kind == "state" and text in WAKE_ON:
        _wake.set()


def sweep(now: float | None = None) -> dict:
    """Read what waits, add the new alerts, mark the gone ones → {added, gone}."""
    now = time.time() if now is None else now
    with _lock:
        started = db.get_setting(SETTING_STARTED, None)
        first = started is None
        if first:
            db.set_setting(SETTING_STARTED, now)
            started = now
        member_pf, robot_pf = _waiting_portfolios()
        items = _waiting_items()
        acts = _auto_acts(max(float(started), now - AUTO_ACT_WINDOW_S))
        current = member_pf + robot_pf + items
        live_refs = {a["ref"] for a in current}
        added = 0
        for a in current + acts:
            mail = "skipped" if first else ("" if a["kind"] in MEMBER_KINDS else "auto")
            n = _exec("INSERT OR IGNORE INTO action_alerts(ref, business_id, kind, auto, title, detail, href, until, "
                     "created_at, mail) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (a["ref"], a["business_id"], a["kind"], a["auto"], a["title"][:300], a["detail"][:200],
                      a["href"][:300], a.get("until"), now, mail))
            if n:
                added += 1
                continue
            if a["kind"] in MEMBER_KINDS and a["ref"] in live_refs and _exec(
                    "UPDATE action_alerts SET gone_at=NULL, title=?, detail=?, href=?, until=?, "
                    "created_at=CASE WHEN mail='gone' THEN ? ELSE created_at END, "
                    "mail_tries=CASE WHEN mail='gone' THEN 0 ELSE mail_tries END, "
                    "mail_next_at=CASE WHEN mail='gone' THEN NULL ELSE mail_next_at END, "
                    "mail=CASE WHEN mail='gone' THEN '' ELSE mail END "
                    "WHERE ref=? AND gone_at IS NOT NULL",
                    (a["title"][:300], a["detail"][:200], a["href"][:300], a.get("until"), now, a["ref"])):
                added += 1
            elif a["kind"] in MEMBER_KINDS:
                db.x("UPDATE action_alerts SET title=?, until=? WHERE ref=? AND gone_at IS NULL AND (title!=? OR "
                     "COALESCE(until,0)!=COALESCE(?,0))", (a["title"][:300], a.get("until"), a["ref"], a["title"][:300],
                                                           a.get("until")))
        gone = 0
        for r in db.q("SELECT id, ref FROM action_alerts WHERE gone_at IS NULL AND kind IN "
                      "('portfolio','position','portfolio_auto')"):
            if r["ref"] not in live_refs:
                gone += _exec("UPDATE action_alerts SET gone_at=? WHERE id=? AND gone_at IS NULL", (now, r["id"]))
        gone += _exec("UPDATE action_alerts SET gone_at=? WHERE gone_at IS NULL AND auto=1 AND created_at<?",
                     (now, now - AUTO_KEEP_S))
        db.x("UPDATE action_alerts SET mail='gone' WHERE mail='' AND gone_at IS NOT NULL")
        db.x("DELETE FROM action_alerts WHERE gone_at IS NOT NULL AND gone_at<?", (now - 30 * 86400,))
        _state["swept"] = now
    if added or gone:
        events.state(None, "alerts")
    return {"added": added, "gone": gone}


def tick() -> None:
    """ops.tick: a sweep every SWEEP_S (SIGNAL_S after a signal), then a mail pass in its own thread when one is due."""
    if not enabled():
        return
    if not _state["listening"]:
        events.add_listener(_on_event)
        _state["listening"] = True
    now = time.time()
    since = now - _state["swept"]
    if since < SIGNAL_S or (since < SWEEP_S and not _wake.is_set()):
        return
    _wake.clear()
    sweep(now)
    if not _state["mailing"] and _mail_due(now):
        _state["mailing"] = True

        def run() -> None:
            try:
                mail_pass()
            except Exception as e:
                print(f"[alerts] mail pass failed: {type(e).__name__}: {e}", flush=True)
            finally:
                _state["mailing"] = False
        threading.Thread(target=run, daemon=True, name="action-alerts-mail").start()



def _mail_due(now: float) -> bool:
    """A minute after the first of a burst, and never before the retry time of one already tried: a new alert joins that mail and does not bring the retry forward (MAX, not MIN, of the rows' retry times)."""
    r = db.q1("SELECT MIN(created_at) first, MAX(COALESCE(mail_next_at, 0)) nxt FROM action_alerts WHERE mail='' "
              "AND gone_at IS NULL AND auto=0")
    return bool(r and r["first"] is not None and now - float(r["first"]) >= MAIL_DELAY_S
                and float(r["nxt"] or 0) <= now)


def _when(ts: float | None) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(float(ts))) if ts else ""


def _plural(n: int) -> str:
    return "" if n == 1 else "s"


def compose(rows: list[dict]) -> tuple[str, str]:
    """(subject, text) of one mail naming `rows`, grouped by business."""
    n = len(rows)
    pf = sum(1 for r in rows if r["kind"] == "portfolio")
    pos = n - pf
    what = ", ".join(x for x in (WORDS["badge_portfolios"].format(n=pf, s=_plural(pf)) if pf else "",
                                 WORDS["badge_positions"].format(n=pos, s=_plural(pos)) if pos else "") if x)
    subject = WORDS["mail_subject_one"].format(title=rows[0]["title"]) if n == 1 else \
        WORDS["mail_subject_many"].format(n=n, what=what)
    lines = [WORDS["mail_head"], ""]
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["detail"] or r["business_id"] or "", []).append(r)
    for name, rs in by.items():
        lines.append(name)
        for r in rs:
            tail = f" {WORDS['mail_closes'].format(when=_when(r['until']))}" if r.get("until") else ""
            lines.append(f"  • {r['title']}{tail}")
        lines.append("")
    lines += [WORDS["mail_foot"], "", WORDS["mail_why"]]
    text, subject = (re.sub(r"(?i)\b(?:https?|ftp)://\S+", "[link removed]", x) for x in ("\n".join(lines), subject))
    return subject[:150], text[:8000]


def _settle(ids: list[int], **fields: Any) -> None:
    if not ids:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    db.x(f"UPDATE action_alerts SET {sets} WHERE id IN ({','.join('?' * len(ids))})", (*fields.values(), *ids))


def mail_pass(now: float | None = None) -> dict:
    """Mail what is due in ONE mail → {status, n}."""
    from . import hub_store
    now = time.time() if now is None else now
    rows = db.q("SELECT * FROM action_alerts WHERE mail='' AND gone_at IS NULL AND auto=0 ORDER BY id")
    old = [r["id"] for r in rows if now - float(r["created_at"]) > MAIL_GIVE_UP_S]
    _settle(old, mail="failed", mail_error="not mailed within a day")
    rows = [r for r in rows if r["id"] not in set(old)]
    if not rows:
        return {"status": "none", "n": 0}
    ids = [r["id"] for r in rows]
    if not email_on():
        _settle(ids, mail="off")
        return {"status": "off", "n": len(ids)}
    if not hub_store.key():
        _settle(ids, mail="none", mail_error="no HyperC account on this app")
        return {"status": "none", "n": len(ids)}
    subject, text = compose(rows)
    ref = "hcb-alerts-" + hashlib.sha1(",".join(r["ref"] for r in rows).encode()).hexdigest()[:20]
    kinds = {r["kind"] for r in rows}
    body = {"subject": subject, "text": text, "ref": ref, "kind": kinds.pop() if len(kinds) == 1 else "mixed"}
    tries = max(int(r["mail_tries"] or 0) for r in rows)
    try:
        ans = hub_store.json_of(hub_store.call("POST", HUB_PATH, json=body, timeout=30))
    except hub_store.HubError as e:
        if e.status in (429,) or e.status >= 500:
            return _later(ids, tries, now, f"the hub answered {e.status}")
        _settle(ids, mail="failed", mail_error=f"the hub refused it ({e.status} {e.code or ''})".strip()[:300])
        return {"status": "failed", "n": len(ids)}
    except hub_store.HubDown as e:
        why = "HyperC's hub has no alert mail yet (an older hub)" if getattr(e, "missing", False) else str(e)
        return _later(ids, tries, now, why[:300])
    if ans.get("mailed"):
        _settle(ids, mail="sent", mailed_at=now, mail_error="")
        return {"status": "sent", "n": len(ids), "to": ans.get("to_hint")}
    _settle(ids, mail="failed", mail_error=str(ans.get("why") or "not mailed")[:300])
    return {"status": "failed", "n": len(ids)}


def _later(ids: list[int], tries: int, now: float, why: str) -> dict:
    if tries >= len(MAIL_RETRY_S):
        _settle(ids, mail="failed", mail_error=why)
        return {"status": "failed", "n": len(ids)}
    _settle(ids, mail_tries=tries + 1, mail_next_at=now + MAIL_RETRY_S[tries], mail_error=why)
    return {"status": "later", "n": len(ids)}



def _row(r: dict) -> dict:
    mail = r["mail"] if r["mail"] in WORDS["mail_state"] else ("" if r["mail"] == "" else "failed")
    return {"id": r["id"], "ref": r["ref"], "business_id": r["business_id"], "kind": r["kind"], "auto": bool(r["auto"]),
            "title": r["title"], "detail": r["detail"], "href": r["href"], "until": r["until"],
            "created_at": r["created_at"], "seen": r["seen_at"] is not None,
            "kind_label": WORDS["kind"].get(r["kind"], ""),
            "mail": r["mail"], "mail_label": "" if r["auto"] else WORDS["mail_state"].get(mail, "")}


def view(business_id: str | None = None) -> dict:
    """GET /api/alerts: what waits (not gone), newest first — the unseen ones are the dialog's and the toasts'."""
    sql, args = "SELECT * FROM action_alerts WHERE gone_at IS NULL", []
    if business_id:
        sql += " AND business_id=?"
        args.append(business_id)
    rows = db.q(sql + " ORDER BY id DESC LIMIT ?", [*args, LIST_MAX])
    words = {k: WORDS[k] for k in ("dialog_title", "dialog_sub", "dialog_more", "kind", "open", "open_tip", "open_all",
                                   "open_all_tip", "later", "later_tip", "closes", "auto_prefix", "badge_portfolios",
                                   "badge_positions", "badge_tip", "email_label", "email_tip")}
    return {"items": [_row(r) for r in rows], "email": email_on(), "words": words}


@router.get("/api/alerts")
def get_alerts(business: str | None = None):
    return view(business)


@router.post("/api/alerts/seen")
def post_seen(body: dict = Body(default={}), request: Request = None):
    """{ids: [..]} or {all: true}: the dialog closed / the toasts shown — the member's own (an agent never)."""
    from . import caller
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, {"errors": [WORDS["seen_agent"].format(who=who)]})
    now = time.time()
    if body.get("all"):
        n = _exec("UPDATE action_alerts SET seen_at=? WHERE seen_at IS NULL AND gone_at IS NULL", (now,))
    else:
        ids = [int(i) for i in (body.get("ids") or []) if str(i).isdigit()][:LIST_MAX]
        n = _seen(ids, now) if ids else 0
    if n:
        db.x("UPDATE action_alerts SET gone_at=? WHERE auto=1 AND seen_at IS NOT NULL AND gone_at IS NULL", (now,))
        events.state(None, "alerts")
    return {"ok": True, "seen": n}


def _seen(ids: list[int], now: float) -> int:
    return _exec(f"UPDATE action_alerts SET seen_at=? WHERE seen_at IS NULL AND id IN ({','.join('?' * len(ids))})",
                (now, *ids))


@router.post("/api/alerts/settings")
def post_settings(body: dict = Body(default={}), request: Request = None):
    """{email: bool}: the member's switch (an agent may only switch it off)."""
    from . import caller
    if "email" not in body or not isinstance(body["email"], bool):
        raise HTTPException(422, {"errors": ["email: true or false"]})
    who = caller.label(request)
    if body["email"] and not caller.is_member(who):
        raise HTTPException(403, {"errors": [f"Only the member switches e-mail alerts on — {who} cannot."]})
    db.set_setting(SETTING_EMAIL, bool(body["email"]))
    events.state(None, "alerts")
    return {"ok": True, "email": email_on()}
