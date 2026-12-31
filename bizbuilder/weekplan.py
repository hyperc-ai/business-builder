from __future__ import annotations

import re
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events
from . import workflow_schema

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS plan_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  why TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  duration_s REAL,
  state TEXT NOT NULL,

  ref TEXT NOT NULL DEFAULT '',
  task_id INTEGER,
  note TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT 'robot',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  closed_at REAL
);
CREATE INDEX IF NOT EXISTS plan_items_business ON plan_items(business_id, state);
""")
db.ensure_column("plan_items", "ref_state", "TEXT NOT NULL DEFAULT ''")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("plan_items",) if t not in workflow_schema.BUSINESS_TABLES))

KINDS = ("robot", "member")
OPEN = {"robot": ("planned", "running"), "member": ("upcoming",)}
OPEN_STATES = ("planned", "running", "upcoming")
ROBOT_STATES = ("planned", "running", "done", "skipped")
HORIZON_S = 7 * 86400
AHEAD_MAX_S = 31 * 86400
PAST_MAX_S = 3600
STALE_AFTER_S = 3600
EXPIRE_AFTER_S = 2 * 86400
DURATION_MAX_S = 7 * 86400
TITLE_MAX, WHY_MAX = 200, 1000
OPEN_MAX = {"robot": 40, "member": 20}
REMIND_MAX = 12
CLOSED_KEEP = 200
CLOSED_DAYS = 30
ID_MAX = 2 ** 63 - 1
READY, PLACED, GONE = ("proposed", "cart_ready"), ("committed", "open", "settled"), ("cancelled", "expired")
MENU_ENDED = ("executed", "no_trade", "failed", "expired", "superseded")
CLOSED_WORDS = {"done": "done", "skipped": "skipped", "became": "closed: it became a task or a portfolio",
                "moot": "closed: it no longer applies", "removed": "removed", "expired": "expired: its time passed"}

WORDS_UI = {
    "sections": {"needs": "Needs you now", "agent": "With the agent", "running": "Running now", "stale": "Past due",
                 "today": "Today", "tomorrow": "Tomorrow", "week": "This week", "later": "Later",
                 "closed": "Answered and closed"},
    "section_tips": {
        "needs": "Questions, checklist items and to-dos that wait for you now — a glowing card holds up its robot or "
                 "a trade until you act",
        "agent": "Accounts an agent opens for you — nothing to do for you: a task comes up when it needs you",
        "running": "What the robots and the app are doing right now — nothing to do for you",
        "stale": "Estimates whose time passed without the robot updating them — it is reminded at its next run, "
                 "and they are put away after 2 days",
        "today": "What comes next today: the robots' plan (small, nothing to do) and what you will probably have to "
                 "do (dashed: not required yet)",
        "tomorrow": "Tomorrow, in your own time zone", "week": "The rest of the coming 7 days",
        "later": "Further ahead",
    },
    "legend": [
        {"kind": "needs", "label": "Needs you now", "tip": "A task that waits for you — answer it or do it"},
        {"kind": "member", "label": "Upcoming for you", "tip": "What you will probably have to do, with an estimated "
                                                                "time — not required yet; it becomes a task when it is"},
        {"kind": "robot", "label": "The robots' plan", "tip": "What the robots and the app do and will do — nothing "
                                                             "to do for you"},
    ],
    "badge": {"robot": "Robot", "member": "Upcoming", "app": "App"},
    "state": {"planned": "planned", "running": "running now", "queued": "waiting for a robot",
              "upcoming": "expected", "stale_robot": "time passed — not updated by the robot",
              "stale_member": "overdue estimate — the robot updates it at its next run"},
    "about": "about {d}", "every": "{n} more in the next 7 days",
    "time": {"in": "in ", "now": "due now", "started": "started ", "queued": "queued ", "was": "was due "},
    "empty_needs": "Nothing waits for you right now.",
    "empty_plan": "Nothing planned for the coming days yet — the robots add their plan as they work.",
    "empty_off": "No business runs: nothing is planned.",
    "plan_failed": "The plan could not be read now — the list shows the tasks only.",
    "plan_loading": "Loading what the robots do now and next…",
    "add_placeholder": "Add your own item…",
    "add_tip": "Add your own item to this business's list (the robot sees it too)",
    "add": "Add",
}
FIRST_MARKET = {"title": "Deploy your first market",
                "text": "Nothing runs yet. Start a business: deploy a market from the Market Store, bring your own "
                        "market, or set one up with your agent — its robot then collects the data and plans the week "
                        "here.",
                "button": "+ Build a business", "href": "#/build",
                "tip": "Open “Build a business”: claim a Market Store market, bring your own, or set one up with "
                       "your agent"}
NUMBER = {"robot": "Plan #{id}", "member": "Upcoming #{id}"}

_REL = re.compile(r"^\s*(?:in\s+|\+)\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?|"
                  r"d|days?|w|weeks?)\s*$", re.I)



def parse_when(v: Any, now: float | None = None) -> float | None:
    from .cleanup import parse_ts
    now = time.time() if now is None else now
    if isinstance(v, str):
        s = v.strip()
        if s.lower() == "now":
            return now
        m = _REL.match(s)
        if m:
            return now + float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m.group(2)[0].lower()]
    return parse_ts(v)


def parse_duration(v: Any) -> float | None:
    from . import scheduler_scripts
    m = scheduler_scripts.parse_every(v) if not isinstance(v, bool) else None
    return None if m is None or m <= 0 else m * 60


def span(seconds: float) -> str:
    from . import schedule
    return schedule._span(seconds)



def _clean(text: Any, bid: str) -> str:
    """A robot's words as the member reads them: never a cart's token, never a vault value."""
    from . import sizing, vault
    return vault.redact(sizing.mask_cart_links(str(text or "").strip(), bid))


def number_label(row: dict) -> str:
    return NUMBER.get(row.get("kind") or "robot", "Plan #{id}").format(id=int(row["id"]))


def open_items(bid: str | None = None) -> list[dict]:
    """The open written items of one business (or every business), oldest time first."""
    marks = ",".join("?" for _ in OPEN_STATES)
    where, args = f"state IN ({marks})", list(OPEN_STATES)
    if bid:
        where += " AND business_id=?"
        args.append(bid)
    return db.q(f"SELECT * FROM plan_items WHERE {where} ORDER BY at, id", args)


def _close(row: dict, state: str, note: str, *, task_id: int | None = None, now: float | None = None) -> bool:
    """Close an open item once (a conditional UPDATE: two closers never both win)."""
    now = time.time() if now is None else now
    marks = ",".join("?" for _ in OPEN_STATES)
    with db._write_lock:
        cur = db.connect().execute(
            f"UPDATE plan_items SET state=?, note=?, task_id=COALESCE(?, task_id), closed_at=?, updated_at=? "
            f"WHERE id=? AND state IN ({marks})", (state, note[:WHY_MAX], task_id, now, now, row["id"], *OPEN_STATES))
        db.connect().commit()
    return cur.rowcount > 0


def is_stale(row: dict, now: float | None = None) -> bool:
    """Its time (and its duration) passed by STALE_AFTER_S without the robot updating it."""
    now = time.time() if now is None else now
    return float(row["at"]) + float(row.get("duration_s") or 0) + STALE_AFTER_S < now


def _ref_state(bid: str, ref: str) -> str:
    kind, _, oid = (ref or "").partition(":")
    if kind == "menu":
        m = db.q1("SELECT status, trade_id FROM menus WHERE id=? AND business_id=?", (oid, bid))
        if not m:
            return ""
        t = db.q1("SELECT status FROM trades WHERE id=?", (m["trade_id"],)) if m.get("trade_id") else None
        return f"{m['status']}|{(t or {}).get('status') or ''}"
    if kind == "portfolio" and oid.isdigit() and int(oid) <= ID_MAX:
        t = db.q1("SELECT status FROM trades WHERE id=? AND business_id=?", (int(oid), bid))
        return (t or {}).get("status") or ""
    return ""


def settle(bid: str | None = None, now: float | None = None) -> int:
    now = time.time() if now is None else now
    closed = 0
    try:
        rows = open_items(bid)
        menu_ids = list({r["ref"].split(":", 1)[1] for r in rows if (r["ref"] or "").startswith("menu:")})
        menus_ = {m["id"]: m for m in db.q(
            f"SELECT id, seq, status, trade_id FROM menus WHERE id IN ({','.join('?' * len(menu_ids))})",
            menu_ids)} if menu_ids else {}
        trade_ids = [int(r["ref"].split(":", 1)[1]) for r in rows if (r["ref"] or "").startswith("portfolio:")
                     and r["ref"].split(":", 1)[1].isdigit() and int(r["ref"].split(":", 1)[1]) <= ID_MAX]
        trade_ids += [int(m["trade_id"]) for m in menus_.values() if m.get("trade_id")]
        trades = {t["id"]: t for t in db.q(
            f"SELECT id, status, menu_id FROM trades WHERE id IN ({','.join('?' * len(trade_ids))})",
            trade_ids)} if trade_ids else {}
        touched = set()
        for r in rows:
            kind, _, oid = (r["ref"] or "").partition(":")
            state, note = "", ""
            was = r.get("ref_state") or ""
            if r["kind"] == "member" and was and kind == "menu" and oid in menus_:
                m = menus_[oid]
                t = trades.get(int(m["trade_id"])) if m.get("trade_id") else None
                m_was, _, t_was = was.partition("|")
                if t and t["status"] in READY + PLACED and t_was not in READY + PLACED:
                    state, note = "became", (f"Portfolio #{t['id']} of Menu #{m['seq']} is ready — it waits for you"
                                             if t["status"] in READY else f"Portfolio #{t['id']} was placed")
                elif m["status"] in MENU_ENDED and m_was not in MENU_ENDED and not (t and t["status"] in READY + PLACED):
                    state, note = "moot", f"Menu #{m['seq']} ended without a portfolio to place"
            elif r["kind"] == "member" and was and kind == "portfolio" and oid.isdigit() and int(oid) in trades:
                t = trades[int(oid)]
                if t["status"] in PLACED and was in READY:
                    state, note = "became", f"Portfolio #{t['id']} was placed"
                elif t["status"] in READY and was not in READY + PLACED:
                    state, note = "became", f"Portfolio #{t['id']} is ready — it waits for you"
                elif t["status"] in GONE and was not in GONE:
                    state, note = "moot", f"Portfolio #{t['id']} {'expired' if t['status'] == 'expired' else 'was discarded'}"
            if not state and float(r["at"]) + float(r.get("duration_s") or 0) + EXPIRE_AFTER_S < now:
                state, note = "expired", "Its time passed two days ago and the robot did not update it"
            if state and _close(r, state, note, now=now):
                closed += 1
                touched.add(r["business_id"])
        for b_id in touched:
            events.state(b_id, "plan")
    except Exception as e:
        events.emit("error", f"settling the plan failed: {type(e).__name__}: {e}", business_id=bid)
    return closed


def became(bid: str, item_id: int, task_id: int, what: str = "") -> str:
    row = db.q1("SELECT * FROM plan_items WHERE id=? AND business_id=?", (item_id, bid))
    if not row:
        return ""
    note = f"Required now: {what or 'Task'} #{task_id}"
    if _close(row, "became", note, task_id=task_id):
        events.state(bid, "plan")
        return "open"
    now = time.time()
    db.x("UPDATE plan_items SET state='became', task_id=?, note=?, updated_at=?, closed_at=COALESCE(closed_at, ?) "
         "WHERE id=?", (task_id, (note + (f" (before: {row['note']})" if row.get("note") else ""))[:WHY_MAX], now, now,
                        row["id"]))
    events.state(bid, "plan")
    return "closed"



def _entry(key: str, kind: str, title: str, at: float, *, why: str = "", end: float | None = None,
           state: str = "", ref: str = "", repeats: int = 0, every: str = "") -> dict:
    state = state or ("upcoming" if kind == "member" else "planned")
    return {"key": key, "kind": kind, "origin": "app", "title": title, "why": why, "at": float(at),
            "end": float(end) if end is not None else None, "state": state, "ref": ref,
            "repeats": repeats, "every": every}


RUN_WHY = {"main": "The business's robot works on this step",
           "subtask": "A side robot of this business works on it",
           "publish": "The publishing robot works on it"}
FIT_WORDS = {"grounding": "P34 grounds the menu's economics", "queued": "queued on P34's cluster",
             "processing": "P34 fits the menu on its cluster"}


def derived(b: dict, now: float | None = None) -> list[dict]:
    if not b or b.get("status") == "archived" or not b.get("started"):
        return []
    now = time.time() if now is None else now
    out: list[dict] = []
    for part in (_running, _menus_ahead, _collectors_ahead, _monitors_ahead, _refresh_ahead, _retries_ahead,
                 _setup_ahead):
        try:
            out += part(b, now)
        except Exception as e:
            events.emit("error", f"the plan's {part.__name__.strip('_')} failed: {type(e).__name__}: {e}",
                        business_id=b["id"])
    return out


def _running(b: dict, now: float) -> list[dict]:
    from . import menus, orchestrator, p34, review_queue, schedule, scheduler_scripts
    out = []
    for r in orchestrator.active_runs(b["id"]):
        queued = r["status"] == "queued"
        why = RUN_WHY.get(r["kind"], RUN_WHY["subtask"])
        if r["kind"] == "subtask" and r.get("role"):
            why += f" ({r['role'].split(':', 1)[0].replace('_', ' ')})"
        out.append(_entry(f"run:{r['id']}", "robot", r["title"] or "Robot run",
                          float(r.get("started_at") or r["created_at"]), why=why,
                          state="queued" if queued else "running"))
        if queued and (wait := review_queue.wait(r)):
            out[-1].update(wait=review_queue.WAIT, why=wait)
    f = orchestrator.latest_fit(b["id"])
    if f and f["status"] in p34.LIVE and not f.get("released_at"):
        m = menus.get(f.get("menu_id")) if f.get("menu_id") else None
        est = schedule.estimates(b)["fit"]["seconds"]
        out.append(_entry(f"fit:{f['id']}", "robot", f"P34 fit — Menu #{m['seq']}" if m else "P34 fit",
                          float(f["submitted_at"]), end=float(f["submitted_at"]) + float(est),
                          why=FIT_WORDS.get(f["status"], "P34 works on it") + " — the app takes its portfolio when "
                              "it is in", state="running", ref=f"menu:{m['id']}" if m else ""))
    with scheduler_scripts._lock:
        running = set(scheduler_scripts._running)
    for c in db.q("SELECT id, name FROM collectors WHERE business_id=?", (b["id"],)):
        if f"collectors:{c['id']}" in running:
            out.append(_entry(f"collector:{c['id']}", "robot", f"Collecting data — {c['name']}", now,
                              why="A collector of this business runs (a script: no robot, no LLM)", state="running"))
    return out


def _menus_ahead(b: dict, now: float) -> list[dict]:
    from . import flags, menus, no_data_hold, schedule
    out = []
    doc, source = schedule.effective(b)
    est = None
    place = schedule._place_s(b, doc)
    mine = {r["ref"] for r in open_items(b["id"]) if r["kind"] == "member" and r["ref"]}

    m = menus.current(b["id"])
    if m:
        if m.get("expires_at") and float(m["expires_at"]) > now:
            out.append(_entry(f"expiry:{m['id']}", "robot", f"Menu #{m['seq']} expires", float(m["expires_at"]),
                              why="Its offers go stale then: a portfolio not placed by then expires, and a P34 fit "
                                  "still running is cancelled (unless you keep such fits)", ref=f"menu:{m['id']}"))
        if m["status"] in ("assembling", "ready", "fitting") and not b.get("autopilot"):
            if f"menu:{m['id']}" not in mine:
                est = schedule.estimates(b, doc)
                at = max(now + 300, float(m["created_at"]) + schedule._total(est)) if m["status"] == "assembling" else \
                    max(now + 300, now + float(est["fit"]["seconds"]) / 2 + float(est["execute"]["seconds"]))
                out.append(_entry(f"place:{m['id']}", "member", f"Review and place Menu #{m['seq']}'s portfolio",
                                  at, end=at + place if place else None,
                                  why="If P34 picks trades from this menu, its portfolio waits for you — autopilot is "
                                      "off, so you place it at the market", ref=f"menu:{m['id']}"))
    nl = schedule.next_label(b)
    if not (nl and nl.get("timed") and flags.run_on(b) and b.get("status") == "running"):
        return out
    est = est or schedule.estimates(b, doc)
    robot_s, ready_s = schedule._total(est, schedule.ROBOT_PHASES), schedule._total(est)
    tl = schedule.timeline(b, now, HORIZON_S / 3600, doc=None, compact=True, est=est)
    held = bool(nl.get("one_a_day"))
    planned = [p for p in tl.get("planned") or [] if float(p["start"]) >= (float(nl["at"]) - 1 if held else now - 60)]
    runs = {r.get("id"): r for r in (doc or {}).get("runs") or [] if isinstance(r, dict)}
    series: dict[str, list[dict]] = {}
    for p in planned:
        series.setdefault(str(p.get("run_id")), []).append(p)
    for rid, ps in series.items():
        first = ps[0]
        run = runs.get(rid) or {}
        every = no_data_hold.PACE if held else schedule._when(run) if run else \
            (f"every {b.get('cadence')}" if source == "cadence" else "")
        t0 = float(first["start"])
        out.append(_entry(f"menu:{rid}:{int(t0)}", "robot", f"{first['name']}: assemble the next menu", t0,
                          end=t0 + ready_s,
                          why=f"A robot assembles it (~{span(robot_s)}), P34 fits it, the robot prepares the portfolio "
                              f"— ready about {schedule._fmt(t0 + ready_s, schedule._tz(doc))}",
                          repeats=len(ps) - 1, every=every))
        if place:
            t1 = t0 + ready_s
            out.append(_entry(f"menuplace:{rid}:{int(t1)}", "member", f"{first['name']}: place its portfolio", t1,
                              end=t1 + place,
                              why="If P34 picks trades, the portfolio waits for you then — autopilot is off, so you "
                                  f"place it at the market (about {span(place)})",
                              repeats=len(ps) - 1, every=every))
    return out


def _every_words(minutes: list[float]) -> str:
    lo, hi = min(minutes), max(minutes)
    return f"every {span(lo * 60)}" if abs(hi - lo) < 1 else f"every {span(lo * 60)} – {span(hi * 60)}"


def _turns(rows: list[dict], now: float) -> tuple[float, int]:
    """(the next turn of any of them, how many turns of all of them fall in the window after it)."""
    at = min(max(float(r["next_at"] or now), now) for r in rows)
    n = sum(max(0, int((now + HORIZON_S - max(float(r["next_at"] or now), now)) // (float(r["every_minutes"]) * 60)))
            for r in rows if float(r["every_minutes"] or 0) > 0)
    return at, n


def _collectors_ahead(b: dict, now: float) -> list[dict]:
    from . import datastream
    if datastream.collectors_stopped(b):
        return []
    rows = db.q("SELECT name, every_minutes, next_at FROM collectors WHERE business_id=? AND status='active'",
                (b["id"],))
    if not rows:
        return []
    at, n = _turns(rows, now)
    names = ", ".join(r["name"] for r in rows[:3]) + (f" and {len(rows) - 3} more" if len(rows) > 3 else "")
    return [_entry("collectors", "robot", "Collect data" + (f" — {rows[0]['name']}" if len(rows) == 1 else
                                                            f" — {len(rows)} collectors"), at,
                   why=f"The scheduler runs {names} (scripts: no robot, no LLM)", repeats=n,
                   every=_every_words([float(r["every_minutes"]) for r in rows]))]


def _monitors_ahead(b: dict, now: float) -> list[dict]:
    from . import datastream
    if datastream.collecting_stopped(b):
        return []
    rows = db.q("SELECT name, kind, every_minutes, next_at, script FROM monitors WHERE business_id=? AND "
                "status='active'", (b["id"],))
    if not rows:
        return []
    at, n = _turns(rows, now)
    robots = sum(1 for r in rows if not r["script"])
    names = ", ".join(r["name"] for r in rows[:3]) + (f" and {len(rows) - 3} more" if len(rows) > 3 else "")
    return [_entry("monitors", "robot", "Check placed portfolios and the data" if len(rows) > 1 else
                   f"Monitor check — {rows[0]['name']}", at,
                   why=f"The monitors run: {names}" + (f" ({robots} of them by a robot)" if robots else
                                                       " (scripts: no robot, no LLM)"),
                   repeats=n, every=_every_words([float(r["every_minutes"]) for r in rows]))]


def _refresh_ahead(b: dict, now: float) -> list[dict]:
    from . import datastream, orchestrator, prompts
    if datastream.collecting_stopped(b) or b.get("stage") not in prompts.STAGES or \
            prompts.STAGES.index(b["stage"]) < prompts.STAGES.index("collect"):
        return []
    hours = float(b.get("status_refresh_hours") or db.get_setting("status_refresh_hours", 24) or 0)
    if hours <= 0:
        return []
    ds = db.q1("SELECT reported_at FROM data_status WHERE business_id=?", (b["id"],)) or {}
    last = max(float(ds.get("reported_at") or 0), float(b.get("last_status_at") or 0))
    at = max(now, last + hours * 3600)
    n = int((now + HORIZON_S - at) // (hours * 3600))
    from . import refresh_check
    if refresh_check._by_app(b):
        robot = max(at, refresh_check.robot_due(b["id"], now) - 3600)
        if robot <= at:
            at, n = at + hours * 3600, n - 1
        return [_entry("refresh", "robot", "Check the data collection (the app, without a robot)", at,
                       why="It looks at every collector's last run and at the tables; a robot looks only when something "
                           "is off", repeats=max(0, n), every=f"every {span(hours * 3600)}")] + (
            [_entry("refresh_robot", "robot", "Re-check the data collection and report its status", robot,
                    why=f"A robot re-checks every source at least every {span(refresh_check.days() * 86400)}")]
            if robot <= now + HORIZON_S else [])
    return [_entry("refresh", "robot", "Re-check the data collection and report its status", at,
                   why="A robot re-checks every source" + (" once the business's robot is free"
                                                          if orchestrator.main_active(b["id"]) else ""),
                   repeats=max(0, n), every=f"every {span(hours * 3600)}")]


def _retries_ahead(b: dict, now: float) -> list[dict]:
    from . import orchestrator
    out = []
    nr = orchestrator.next_retry(b, now)
    if nr and nr.get("timed") and nr.get("at"):
        out.append(_entry("retry", "robot", "Retry the menu with the data collected meanwhile",
                          max(now, float(nr["at"])), why="The business waits for usable data; the robot tries again "
                                                         "then"))
    fw = orchestrator.fit_wait(b) if b.get("status") == "running" else None
    if fw:
        out.append(_entry("fitretry", "robot", "Submit this step's P34 fit again", max(now, float(fw.get("retry_at") or now)),
                          why="It could not be submitted" + (f": {fw['error'][:160]}" if fw.get("error") else "")))
    return out


def _setup_ahead(b: dict, now: float) -> list[dict]:
    """A business started whose first robot step has not run yet: the supervisor starts it at its next tick (business_tick: no main run yet)."""
    from . import flags, orchestrator, prompts
    if b.get("status") != "running" or b.get("stage") in ("monitor", "fit") or orchestrator.main_active(b["id"]) \
            or orchestrator.last_main(b["id"]) is not None:
        return []
    if b.get("stage") in flags.RUN_STAGES and not flags.run_on(b):
        return []
    from . import state_view
    i, op = state_view.step_of(b)
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    label = (f"Setup step {i + 1} of {len(state_view.STEPS)}: {state_view.TITLES[state_view.STEPS[i]]}"
             if i is not None and not op else f"Next step: {title}")
    return [_entry("setup", "robot", label, now,
                   why=prompts.STAGE_GOALS.get(b["stage"], "") + " — the supervisor starts it when a robot is free")]



def _written_entry(r: dict, now: float) -> dict:
    kind = r["kind"]
    stale = is_stale(r, now)
    return {"key": f"p{r['id']}", "id": r["id"], "kind": kind, "origin": "robot", "title": r["title"],
            "why": r["why"], "at": float(r["at"]),
            "end": float(r["at"]) + float(r["duration_s"]) if r.get("duration_s") else None,
            "state": r["state"], "ref": r["ref"] or "", "repeats": 0, "every": "",
            "stale": stale, "number_label": number_label(r), "created_at": r["created_at"],
            "updated_at": r["updated_at"]}


def view(rows: list[dict], b: dict | None, *, market_name: str = "", seq: dict | None = None,
         now: float | None = None) -> list[dict]:
    from . import task_views
    now = time.time() if now is None else now
    w = WORDS_UI
    out = []
    for e in rows:
        e = dict(e)
        stale = bool(e.get("stale"))
        running = e["state"] in ("running", "queued")
        e["section"] = "running" if running and not stale else "stale" if stale else "planned"
        e["state_label"] = (w["state"]["stale_member" if e["kind"] == "member" else "stale_robot"] if stale else
                            e.get("wait") or w["state"].get(e["state"], e["state"]))
        e["duration_label"] = w["about"].format(d=span(e["end"] - e["at"])) if e.get("end") and e["end"] > e["at"] \
            and not running else ""
        if e.get("repeats"):
            e["repeats_label"] = w["every"].format(n=e["repeats"]) + (f" ({e['every']})" if e.get("every") else "")
        else:
            e["repeats_label"] = (e.get("every") or "").capitalize()
        e["badge"] = w["badge"]["member"] if e["kind"] == "member" else w["badge"]["robot"]
        src = task_views.source({"business_id": b["id"] if b else None, "list": "plan", "ref": e.get("ref") or ""},
                                b, market_name=market_name,
                                seq=(seq or {}).get((e.get("ref") or "").split(":", 1)[1]) if (e.get("ref") or "")
                                .startswith("menu:") else None) if b else None
        e["source"] = src
        e["business_id"] = b["id"] if b else None
        out.append(e)
    order = {"running": 0, "stale": 1, "planned": 2}
    out.sort(key=lambda x: (order[x["section"]], x["at"], 0 if x["kind"] == "member" else 1, x["key"]))
    return out


def for_business(b: dict, now: float | None = None) -> list[dict]:
    """One business's entries: its written open items, then the app's own (an archived one: nothing — it runs nothing and its plan waits)."""
    from . import markets
    now = time.time() if now is None else now
    if b.get("status") == "archived":
        return []
    rows = [_written_entry(r, now) for r in open_items(b["id"])] + derived(b, now)
    refs = [e["ref"].split(":", 1)[1] for e in rows if (e.get("ref") or "").startswith("menu:")]
    seq = {m["id"]: m["seq"] for m in db.q(f"SELECT id, seq FROM menus WHERE id IN ({','.join('?' * len(refs))})",
                                           refs)} if refs else {}
    name = (markets.get(b["market_id"]) or {}).get("name") or b["market_id"]
    return view(rows, b, market_name=name, seq=seq, now=now)


def page(bid: str = "") -> dict:
    """GET /api/tasks/plan: {items, words, first_market?} — one business (`bid`), else every business that is not archived."""
    now = time.time()
    settle(bid or None, now)
    bs = [db.business(bid)] if bid else db.businesses()
    items: list[dict] = []
    with db.one_read():
        for b in bs:
            if b:
                items += for_business(b, now)
    order = {"running": 0, "stale": 1, "planned": 2}
    items.sort(key=lambda x: (order[x["section"]], x["at"], 0 if x["kind"] == "member" else 1, x["key"]))
    from . import connection_ask
    out = {"items": items, "words": connection_ask.plan_words(WORDS_UI), "now": now}
    if not bid and not db.q1("SELECT id FROM businesses LIMIT 1"):
        out["first_market"] = FIRST_MARKET
    return out


@router.get("/api/tasks/plan")
def get_plan(bid: str = ""):
    if bid and not db.business(bid):
        raise HTTPException(404, "unknown business")
    return page(bid)



REMIND_HEAD = "## Your plan for the coming week (the member's Tasks page)"
REMIND_RULE = ("The member's Tasks page shows, beside their questions and checklist, what you will do over the next 7 "
               "days (`hcb plan …`) and what they will probably have to do and when (`hcb task upcoming …`). Before "
               "you end this run, keep both current: mark what you did done or skipped, move what slipped, remove what "
               "no longer applies, add what comes next. Never repeat what the app plans by itself (scheduled menus, "
               "collectors, monitors, status refreshes — `hcb plan list` shows them). skills/workflow.md → "
               "\"Your plan for the week\".")
REMIND_EMPTY = ("Your plan is empty: add what you will do over the next 7 days and when (`hcb plan add --title … --when "
                "… [--duration …] --why …`), and what the member will probably have to do and when (`hcb task upcoming "
                "add --title … --when … --why …`).")


def remind_block(bid: str, now: float | None = None) -> str:
    now = time.time() if now is None else now
    from . import schedule
    rows = open_items(bid)
    lines = []
    for r in rows[:REMIND_MAX]:
        when = schedule._fmt(float(r["at"]), schedule._tz(None))
        dur = f" (~{span(float(r['duration_s']))})" if r.get("duration_s") else ""
        state = {"planned": "planned", "running": "running", "upcoming": "expected"}.get(r["state"], r["state"])
        stale = (f" — ITS TIME PASSED {span(now - float(r['at']))} ago: update it (done, skipped, a new --when) or "
                 "remove it" if is_stale(r, now) else "")
        lines.append(f"- {number_label(r)} — {r['title']} · {state} {when}{dur}{stale}")
    if len(rows) > REMIND_MAX:
        lines.append(f"- … and {len(rows) - REMIND_MAX} more: `hcb plan list`")
    return f"\n\n{REMIND_HEAD}\n{REMIND_RULE}\n" + ("\n".join(lines) if lines else REMIND_EMPTY)


def attach(run: dict, b: dict | None) -> dict:
    """codex_runner._start: a MAIN run's instructions end with its plan (remind_block) — once per run (a resumed run that carries it already is left alone)."""
    try:
        if not b or run.get("kind") != "main" or REMIND_HEAD in (run.get("prompt") or ""):
            return run
        settle(b["id"])
        prompt = (run.get("prompt") or "") + remind_block(b["id"])
        db.update("runs", "id", run["id"], {"prompt": prompt})
        return {**run, "prompt": prompt}
    except Exception as e:
        events.emit("error", f"adding the plan to the run failed: {e}", run_id=run.get("id"),
                    business_id=(b or {}).get("id"))
        return run



def _validate(body: dict, *, adding: bool, kind: str, now: float, errs: list[str]) -> dict:
    """The fields of an add or an update, checked — every problem in `errs` at once."""
    out: dict = {}
    if "title" in body or adding:
        title = str(body.get("title") or "").strip()
        if not title:
            errs.append("title is required: what you will do (or, upcoming, what the member will have to do)")
        elif len(title) > TITLE_MAX or "\n" in title:
            errs.append(f"title: one line of at most {TITLE_MAX} characters ({len(title)} given) — the details go "
                        "in --why")
        out["title"] = title
    if "why" in body or (adding and kind == "member"):
        why = str(body.get("why") or "").strip()
        if adding and kind == "member" and not why:
            errs.append("why is required for an upcoming task: what will make it needed (the member reads it)")
        if len(why) > WHY_MAX:
            errs.append(f"why: at most {WHY_MAX} characters ({len(why)} given)")
        out["why"] = why
    if "when" in body or adding:
        raw = body.get("when")
        at = parse_when(raw, now) if raw not in (None, "") else None
        if at is None:
            errs.append("when: ISO 8601 (2026-10-21T16:00Z; no zone = UTC), unix seconds, now, or +90m / +3h / +2d — "
                        f"got {str(raw)[:40]!r}" if raw not in (None, "") else
                        "when is required: ISO 8601, unix seconds, now, or +90m / +3h / +2d")
        elif at < now - PAST_MAX_S and (adding or body.get("state") in (None, "", "planned", "running", "upcoming")):
            errs.append("when: that time has passed — give the time it is expected now (a new estimate), or mark it "
                        "done / skipped")
        elif at > now + AHEAD_MAX_S:
            errs.append("when: at most 31 days ahead — the list is the coming weeks, not a calendar")
        else:
            out["at"] = at
    if body.get("duration") not in (None, ""):
        if kind == "member":
            errs.append("duration: only for your own plan (an upcoming task has a time, not a duration)")
        else:
            d = parse_duration(body.get("duration"))
            if d is None or d > DURATION_MAX_S:
                errs.append("duration: 45m, 2h, 1d, 90s (at most 7 days)")
            else:
                out["duration_s"] = d
    if body.get("state") not in (None, ""):
        st = body.get("state")
        if kind != "robot" or st not in ROBOT_STATES:
            errs.append("state: planned | running | done | skipped (your own plan only)")
        else:
            out["state"] = st
    return out


def _ref(ctx: dict, b: dict, body: dict, errs: list[str]) -> str:
    """`--menu ID|N` / `--portfolio N`: what the item is about ('' for the business)."""
    menu, port = body.get("menu"), body.get("portfolio")
    if menu not in (None, "") and port not in (None, ""):
        errs.append("give --menu or --portfolio, not both")
        return ""
    if menu not in (None, ""):
        s = str(menu).strip().lstrip("#")
        m = db.q1("SELECT id FROM menus WHERE business_id=? AND (id=? OR CAST(seq AS TEXT)=?)", (b["id"], s, s))
        if not m:
            errs.append(f"menu: no menu {str(menu)[:40]!r} in this business (`hcb menu list`)")
            return ""
        return f"menu:{m['id']}"
    if port not in (None, ""):
        pid = _id(port)
        if pid is None or not db.q1("SELECT id FROM trades WHERE business_id=? AND id=?", (b["id"], pid)):
            errs.append(f"portfolio: no portfolio {str(port)[:20]!r} in this business (`hcb trade list`)")
            return ""
        return f"portfolio:{pid}"
    return ""


def _id(v: Any) -> int | None:
    try:
        n = int(str(v).strip().lstrip("#"))
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= ID_MAX else None


def _find(b: dict, raw: Any, kind: str, errs: list[str], field: str = "id") -> dict | None:
    iid = _id(raw)
    word = "Upcoming" if kind == "member" else "Plan"
    if iid is None:
        errs.append(f"{field}: the item's number (`hcb {'task upcoming' if kind == 'member' else 'plan'} list`), got "
                    f"{str(raw)[:40]!r}")
        return None
    row = db.q1("SELECT * FROM plan_items WHERE id=? AND business_id=?", (iid, b["id"]))
    if not row or row["kind"] != kind:
        errs.append(f"{word} #{iid} is not in this business's {'upcoming tasks' if kind == 'member' else 'plan'} "
                    f"(`hcb {'task upcoming' if kind == 'member' else 'plan'} list`)")
        return None
    return row


def _own(b: dict, body: dict, kind: str, errs: list[str]) -> dict | None:
    """The written item an update or a removal names — this business's, of this kind, still open (a robot's own done or skipped one too: it may open it again)."""
    row = _find(b, body.get("id"), kind, errs)
    if row is None:
        return None
    if row["state"] not in OPEN_STATES and not (kind == "robot" and row["state"] in ("done", "skipped")):
        word = "Upcoming" if kind == "member" else "Plan"
        errs.append(f"{word} #{row['id']} is {CLOSED_WORDS.get(row['state'], 'closed')}"
                    + (f" ({row['note']})" if row.get("note") else "") + " — add a new one")
        return None
    return row


def _prune(bid: str, now: float) -> None:
    """Closed items: the newest CLOSED_KEEP of a business, none closed over CLOSED_DAYS ago (add/remove churn never grows the table)."""
    marks = ",".join("?" for _ in OPEN_STATES)
    db.x(f"DELETE FROM plan_items WHERE business_id=? AND state NOT IN ({marks}) AND (COALESCE(closed_at, updated_at)<? "
         f"OR id NOT IN (SELECT id FROM plan_items WHERE business_id=? AND state NOT IN ({marks}) "
         f"ORDER BY COALESCE(closed_at, updated_at) DESC, id DESC LIMIT ?))",
         (bid, *OPEN_STATES, now - CLOSED_DAYS * 86400, bid, *OPEN_STATES, CLOSED_KEEP))


def _list(b: dict, now: float) -> dict:
    settle(b["id"], now)
    rows = open_items(b["id"])

    def item(r: dict) -> dict:
        return {"id": r["id"], "label": number_label(r), "title": r["title"], "why": r["why"],
                "when": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(float(r["at"]))), "at": r["at"],
                "duration": span(float(r["duration_s"])) if r.get("duration_s") else None, "state": r["state"],
                "ref": r["ref"] or "", "stale": is_stale(r, now)}
    app_rows = [{"title": e["title"], "kind": e["kind"], "state": e["state"],
                 "when": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(e["at"])),
                 **({"repeats": e["repeats"], "every": e["every"]} if e.get("repeats") else {})}
                for e in derived(b, now)]
    stale = [number_label(r) for r in rows if is_stale(r, now)]
    return {"ok": True, "plan": [item(r) for r in rows if r["kind"] == "robot"],
            "upcoming": [item(r) for r in rows if r["kind"] == "member"], "app": app_rows,
            "note": ((f"{', '.join(stale)}: the time passed — update (done, skipped, a new --when) or remove "
                      f"{'them' if len(stale) > 1 else 'it'}. ") if stale else "")
            + "`app` is what the app runs by itself (never add those to your plan)."}


def register_agent_commands() -> None:
    """`hcb plan add|update|remove|list`, `hcb task upcoming add|update|remove|list`, and `--upcoming N` on `hcb checklist add` / `hcb ask` (app.py calls this once, after every module is imported)."""
    from .agent_api import HANDLERS, Bad, _b, _emit, handler

    def add(ctx, body, kind):
        b, now, errs = _b(ctx), time.time(), []
        f = _validate(body, adding=True, kind=kind, now=now, errs=errs)
        ref = _ref(ctx, b, body, errs)
        n = db.q1(f"SELECT COUNT(*) n FROM plan_items WHERE business_id=? AND kind=? AND state IN "
                  f"({','.join('?' * len(OPEN[kind]))})", (b["id"], kind, *OPEN[kind]))["n"]
        if n >= OPEN_MAX[kind]:
            errs.append(f"{n} open {'upcoming tasks' if kind == 'member' else 'plan items'} already (at most "
                        f"{OPEN_MAX[kind]}): update or remove the old ones first")
        if errs:
            raise Bad(errs)
        state = f.get("state") or ("upcoming" if kind == "member" else "planned")
        if state not in OPEN[kind]:
            raise Bad(["state: a new item is planned or running"])
        title, why = _clean(f["title"], b["id"]), _clean(f.get("why"), b["id"])
        same = db.q1("SELECT * FROM plan_items WHERE business_id=? AND kind=? AND title=? AND state IN "
                     f"({','.join('?' * len(OPEN[kind]))}) ORDER BY id DESC LIMIT 1", (b["id"], kind, title, *OPEN[kind]))
        if same:
            db.x("UPDATE plan_items SET at=?, duration_s=COALESCE(?, duration_s), why=CASE WHEN ?='' THEN why ELSE ? "
                 "END, ref=CASE WHEN ?='' THEN ref ELSE ? END, ref_state=CASE WHEN ?='' THEN ref_state ELSE ? END, "
                 "updated_at=? WHERE id=?",
                 (f["at"], f.get("duration_s"), why, why, ref, ref, ref, _ref_state(b["id"], ref), now, same["id"]))
            events.state(b["id"], "plan")
            return {"ok": True, "id": same["id"], "label": number_label(same), "stored": "updated",
                    "note": f"{number_label(same)} has the same title and was still open: it is moved to the new "
                            "time instead of written twice."}
        iid = db.insert("plan_items", {"business_id": b["id"], "kind": kind, "title": title, "why": why,
                                       "at": f["at"], "duration_s": f.get("duration_s"), "state": state, "ref": ref,
                                       "ref_state": _ref_state(b["id"], ref), "created_by": "robot",
                                       "run_id": ctx.get("run_id"), "created_at": now, "updated_at": now})
        _prune(b["id"], now)
        row = {"id": iid, "kind": kind}
        _emit(ctx, "tool", f"{number_label(row)} +: {title} · {time.strftime('%a %H:%M UTC', time.gmtime(f['at']))}")
        events.state(b["id"], "plan")
        return {"ok": True, "id": iid, "label": number_label(row), "stored": "applied",
                "note": ("The member sees it as upcoming (shaded) until it is required: then raise the real task "
                         f"with `--upcoming {iid}` (`hcb checklist add` / `hcb ask`)." if kind == "member" else
                         f"Mark it running when you start it and done when it is (`hcb plan update {iid} --state …`).")}

    def update(ctx, body, kind):
        b, now, errs = _b(ctx), time.time(), []
        row = _own(b, body, kind, errs)
        f = _validate({k: v for k, v in body.items() if k in ("title", "why", "when", "duration", "state")},
                      adding=False, kind=kind, now=now, errs=errs)
        if "menu" in body or "portfolio" in body:
            ref = _ref(ctx, b, body, errs)
            if body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
                f["ref"] = ref
        if row is not None and not f:
            errs.append("nothing to change: give --when, --title, --why" + (", --duration or --state" if kind == "robot"
                                                                           else ""))
        if row is not None and row["state"] not in OPEN_STATES and f.get("state") in OPEN[kind]:
            n = db.q1(f"SELECT COUNT(*) n FROM plan_items WHERE business_id=? AND kind=? AND state IN "
                      f"({','.join('?' * len(OPEN[kind]))})", (b["id"], kind, *OPEN[kind]))["n"]
            if n >= OPEN_MAX[kind]:
                errs.append(f"{n} open plan items already (at most {OPEN_MAX[kind]}): update or remove the old ones "
                            "before you open this one again")
        if errs:
            raise Bad(errs)
        sets = {k: (_clean(v, b["id"]) if k in ("title", "why") else v) for k, v in f.items()}
        if "ref" in sets:
            sets["ref_state"] = _ref_state(b["id"], sets["ref"])
        st = sets.get("state")
        if st in ("done", "skipped"):
            sets["closed_at"] = now
        elif st in ("planned", "running"):
            sets["closed_at"] = None
        db.update("plan_items", "id", row["id"], {**sets, "updated_at": now})
        _emit(ctx, "tool", f"{number_label(row)} updated: " + ", ".join(f"{k}" for k in sets))
        events.state(b["id"], "plan")
        return {"ok": True, "id": row["id"], "label": number_label(row), "stored": "applied"}

    def remove(ctx, body, kind):
        b, errs = _b(ctx), []
        row = _own(b, body, kind, errs)
        if errs:
            raise Bad(errs)
        why = _clean(body.get("why"), b["id"])[:WHY_MAX] or "Removed by the robot"
        if row["state"] in OPEN_STATES:
            _close(row, "removed", why)
        else:
            db.update("plan_items", "id", row["id"], {"state": "removed", "note": why, "updated_at": time.time()})
        _emit(ctx, "tool", f"{number_label(row)} removed: {why}")
        events.state(b["id"], "plan")
        return {"ok": True, "id": row["id"], "label": number_label(row), "stored": "removed"}

    for kind, prefix in (("robot", "plan"), ("member", "upcoming")):
        handler(f"{prefix}_add")(lambda ctx, body, k=kind: add(ctx, body, k))
        handler(f"{prefix}_update")(lambda ctx, body, k=kind: update(ctx, body, k))
        handler(f"{prefix}_remove")(lambda ctx, body, k=kind: remove(ctx, body, k))
        handler(f"{prefix}_list")(lambda ctx, body: _list(_b(ctx), time.time()))

    def with_upcoming(name: str, what: str):
        inner = HANDLERS[name]

        def wrapped(ctx, body):
            up = body.pop("upcoming", None) if isinstance(body, dict) else None
            if up in (None, ""):
                return inner(ctx, body)
            b, errs = _b(ctx), []
            row = _find(b, up, "member", errs, "upcoming")
            if errs:
                raise Bad(errs)
            res = inner(ctx, body)
            how = became(b["id"], row["id"], int(res["id"]), what) if isinstance(res, dict) and res.get("id") else ""
            if how:
                said = (f"Upcoming #{row['id']} is closed: this task replaces it on the member's list." if how == "open"
                        else f"Upcoming #{row['id']} had closed already ({CLOSED_WORDS.get(row['state'], 'closed')}"
                             + (f": {row['note']}" if row.get("note") else "") + "): this task is linked to it.")
                res = {**res, "upcoming": row["id"], "note": " ".join(x for x in (res.get("note") or "", said) if x)}
            return res
        HANDLERS[name] = wrapped

    with_upcoming("checklist_add", "Checklist")
    with_upcoming("ask", "Question")
