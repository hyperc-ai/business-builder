"""Archive — park a market without deleting it, so the ones the member pursues get the machine."""
from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import caller, db, events, footprint, licensing

router = APIRouter()

STOP_REASON = "the business was archived"
CANCELED_BY = "archive"
EXPIRED_NOTE = "expired — the business was archived"
AGENT_REFUSAL = ("the business is archived — the member parked it: nothing runs for it and every `hcb` command is "
                 "refused until the member unarchives it. End now; your next run says what changed meanwhile.")
REFUSED = "The business is archived — unarchive it first (its page, or the list)."
ANSWER_KEPT = "Answer kept — the robot acts on it when you unarchive this business."
ANSWER_KEPT_RUN_OFF = "Answer kept — the robot acts on it when you unarchive this business and switch RUN on."
STAKE_REFUSED = ("“{name}” is archived, and nothing watches its orders or positions while it is: unarchive it first "
                 "(its page, or the list) — its monitors then run again — and record it after that.")
BROWSER_REFUSED = "The business is archived — its browser stays closed until you unarchive it."
BROWSER_WORDS = {
    "stops": "its browser (your logins there are saved first)",
    "stops_cloud": "its browser in the cloud (your logins there are saved first, then it is stopped: no more billing)",
    "stops_left": "{n} cloud browser{s} of it still running at Browser Use (stopped: no more billing)",
    "runs": "its browser",
    "runs_cloud": "its browser in the cloud",
    "runs_left": "{n} cloud browser{s} of it still running at Browser Use",
    "stopped": "its browser (session cookies saved)",
    "stopped_cloud": "its browser in the cloud (cookies saved, then stopped)",
    "stopped_left": "{n} cloud browser{s} of it left running at Browser Use (stopped)",
    "stops_member": "its browser on your computer (the app lets go of it; the window and your logins stay yours)",
    "runs_member": "its browser on your computer",
    "stopped_member": "its browser on your computer (let go of)",
}
CLOUD_STOP_WHY = "archived"
CLOUD_YOUNG_S = 60
NOTE_MAX_ITEMS = 6

ARCHIVE_TIP = ("Park this market: nothing of it runs and it stops using memory — its folder, data, research, memory, "
               "browser logins and history are kept. Unarchive it any time. Asks to confirm.")
UNARCHIVE_TIP = "Run this market again as it was before you archived it — asks to confirm first"
UNARCHIVE_OK_TIP = "Run this market again as it was before you archived it"
FIT_LINE = ("Archived — nothing runs for this business but P34 fit {fit}: its cancel failed and the state review tries "
            "again (P34 charges until it stops)")
SCHEDULE_NEXT = "Archived — no menus run (on the schedule: {label})"
SCHEDULE_OFF = "Archived — no menu runs at these times; unarchive it to run them"
RUNS_WHILE = "RUN is on — locked while the business is archived: unarchive it first"

_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


class Refused(Exception):
    """Archiving is refused now (money is at stake); str(e) is the member's sentence."""


def _lock(bid: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(bid, threading.Lock())


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "an unknown time"


def _ago(ts: float | None, now: float | None = None) -> str:
    return footprint._ago(ts, now)


def _dur(s: float) -> str:
    from . import ram
    return ram._dur(s)


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def archived(b: dict | None) -> bool:
    return bool(b) and b.get("status") == "archived"


def info(b: dict) -> dict:
    """What archiving recorded (meta.archived) — {} for a business archived some other way (an old row, a test)."""
    a = (b.get("meta") or {}).get("archived")
    return a if isinstance(a, dict) else {}


PAUSES = ("resources", "budget")


def _before_pause(b: dict, status: str, reason: str) -> tuple[str, str]:
    if status not in PAUSES:
        return status, reason
    m = b.get("meta") or {}
    before = m.get(f"status_before_{status}") or "running"
    return before, (m.get("status_reason_before_resources") or "") if status == "resources" else ""


def fit_left(bid: str) -> dict | None:
    from . import p34
    return db.q1(f"SELECT id FROM fits WHERE business_id=? AND engine!='local' AND status IN "
                 f"({','.join('?' * len(p34.LIVE))}) ORDER BY submitted_at DESC LIMIT 1", (bid, *p34.LIVE))


def escalation_gone(b: dict) -> str | None:
    from . import menus, orchestrator
    row = {**b, "status": "escalated"}
    why = orchestrator.escalation_moot(row)
    if not why:
        return None
    f = orchestrator._escalated_fit(row)
    m = menus.get(f["menu_id"]) if f and f.get("menu_id") else None
    if m and m["status"] == "expired" and (m.get("note") or "") == EXPIRED_NOTE:
        return f"menu #{m['seq']} expired when the business was archived"
    return why



def stake(b: dict) -> str | None:
    from . import ledger
    n_pos = db.q1(f"SELECT COUNT(*) n FROM positions WHERE business_id=? AND status IN ({','.join('?' * len(ledger.LIVE))})"
                  " AND gone_at IS NULL", (b["id"], *ledger.LIVE))["n"]
    n_tr = db.q1(f"SELECT COUNT(*) n FROM trades WHERE business_id=? AND status IN "
                 f"({','.join('?' * len(ledger.LIVE_TRADES))})", (b["id"], *ledger.LIVE_TRADES))["n"]
    if not n_pos and not n_tr:
        return None
    return " and ".join(([_plural(n_pos, "open position")] if n_pos else [])
                        + ([_plural(n_tr, "placed portfolio")] if n_tr else []))


def refusal(b: dict) -> str | None:
    """Why the business cannot be archived now (None: it can) — money is at stake: a placed portfolio or an open position needs its monitors."""
    what = stake(b)
    if not what:
        return None
    return (f"“{b['name']}” cannot be archived while money is at stake: it has {what}, and archiving would stop the "
            "monitors that watch them. Close, cancel or settle them first (its Portfolios and Positions tabs), then "
            "archive it.")


STAKE_OPS = ("commit", "mark_open")


def stake_refusal(b: dict, op: str, body: dict | None = None) -> str | None:
    if not archived(b):
        return None
    lines = body.get("lines") if isinstance(body, dict) else None
    opens = op == "report" and isinstance(lines, list) and any(isinstance(ln, dict) and ln.get("status") == "open"
                                                               for ln in lines)
    return STAKE_REFUSED.format(name=b["name"]) if op in STAKE_OPS or opens else None


def at_stake() -> list[str]:
    """The archived businesses with money at stake anyway (a placed portfolio, an open position) — archiving is refused then and so is placing one after (stake_refusal): a row written some other way."""
    from . import ledger
    return [r["id"] for r in db.q(
        "SELECT id FROM businesses b WHERE status='archived' AND (EXISTS (SELECT 1 FROM trades t WHERE "
        f"t.business_id=b.id AND t.status IN ({','.join('?' * len(ledger.LIVE_TRADES))})) OR EXISTS (SELECT 1 FROM "
        f"positions p WHERE p.business_id=b.id AND p.gone_at IS NULL AND p.status IN ({','.join('?' * len(ledger.LIVE))})"
        ")) ORDER BY created_at", (*ledger.LIVE_TRADES, *ledger.LIVE))]


def _stops(b: dict) -> list[str]:
    """What archiving stops right now, in words (the confirmation)."""
    from . import orchestrator, p34
    bid = b["id"]
    out = []
    runs = db.q("SELECT title FROM runs WHERE business_id=? AND status IN ('queued','running') AND kind!='scheduler' "
                "ORDER BY created_at", (bid,))
    if runs:
        names = ", ".join(f"“{r['title']}”" for r in runs[:3]) + (" …" if len(runs) > 3 else "")
        out.append(f"{_plural(len(runs), 'robot run')} ({names})")
    n_c = db.q1("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND status='active'", (bid,))["n"]
    n_m = db.q1("SELECT COUNT(*) n FROM monitors WHERE business_id=? AND status='active'", (bid,))["n"]
    if n_c or n_m:
        out.append(" and ".join(([f"its {_plural(n_c, 'collector')}"] if n_c else [])
                                + ([f"{_plural(n_m, 'monitor')}"] if n_m else [])) + " (no data is collected meanwhile)")
    out += _browser_words(bid, "stops")
    from . import ram
    with ram._lock:
        p34_waits = any(w.get("business_id") == bid and w.get("kind") == "p34" for w in ram._waiting.values())
    if p34_waits:
        out.append("its P34 request waiting for memory: it is not sent")
    f = orchestrator.latest_fit(bid)
    if f and f["status"] in p34.LIVE and f.get("engine") != "local":
        out.append(f"**a P34 fit is running** (fit {f['id']}): it is cancelled — P34 charges for the work done so far")
    if not out:
        out.append("nothing runs for it right now — its collectors, monitors and schedule stop")
    return out


def _expires(b: dict) -> tuple[list[str], int]:
    from . import menus, portfolio
    bid = b["id"]
    out = []
    ms = db.q(f"SELECT seq FROM menus WHERE business_id=? AND status IN ({','.join('?' * len(menus.OPEN))}) ORDER BY seq",
              (bid, *menus.OPEN))
    if ms:
        out.append(", ".join(f"menu #{m['seq']}" for m in ms))
    ts = db.q(f"SELECT id FROM trades WHERE business_id=? AND status IN ({','.join('?' * len(portfolio.READY))}) "
              "ORDER BY id", (bid, *portfolio.READY))
    if ts:
        out.append(("portfolio " if len(ts) == 1 else "portfolios ") + ", ".join(f"#{t['id']}" for t in ts)
                   + " (not placed)")
    return out, len(ms) + len(ts)


def _stale(n: int) -> str:
    return "its" if n == 1 else "their"


def _starts(b: dict) -> str:
    """What unarchiving starts again, in words (the confirmation)."""
    from . import menus, prompts, schedule
    a = info(b)
    bid = b["id"]
    if not a.get("started", b.get("started")):
        return "It comes back **not started**, as it was: nothing starts until you switch DATA and RUN on."
    prev = _before_pause(b, a.get("from_status") or "running", "")[0]
    if prev == "paused":
        return ("It comes back **switched off** (DATA and RUN off), as it was when you archived it: nothing starts "
                "until you switch it on.")
    lead, gone = "", None
    if prev == "escalated":
        gone = escalation_gone(b)
        if not gone:
            return ("It comes back **escalated to the HyperC team**, as it was: nothing starts until you press Resume "
                    "on its page (the team's answer, if it comes, shows there).")
        lead = f"It comes back **running**: {gone}, so it no longer waits for the HyperC team. "
    run = bool(a.get("run_on", b.get("run_on", 1)))
    n_c = db.q1("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND status='active'", (bid,))["n"]
    n_m = db.q1("SELECT COUNT(*) n FROM monitors WHERE business_id=? AND status='active'", (bid,))["n"]
    bits = ["DATA on" + (" and RUN on" if run else ", RUN off") + " as before"]
    if n_c or n_m:
        bits.append(" and ".join(([f"its {_plural(n_c, 'collector')}"] if n_c else [])
                                 + ([_plural(n_m, "monitor")] if n_m else [])) + " run on their schedule again")
    stage = prompts.STAGE_TITLES.get(b.get("stage"), b.get("stage"))
    if gone and run and b.get("stage") == "fit":
        bits.append("it goes back to Operate and waits for the next menu" if menus.operating(b) else
                    "the first menu is assembled again from fresh data (a robot run, then a P34 fit)")
    else:
        bits.append(f"the robot continues where it stopped (“{stage}”)")
    if run:
        try:
            nxt = schedule.next_label({**b, "status": "running"})
        except Exception:
            nxt = None
        if nxt and nxt.get("label"):
            bits.append(f"next menu: {nxt['label']}")
    else:
        bits.append("no menus or P34 fits while RUN is off")
    return lead + "**Starts again:** " + "; ".join(bits) + "."


def _resource_words(b: dict) -> str:
    """The market's recent resource use, for the unarchive confirmation."""
    at = info(b).get("at")
    pk, res = footprint.peaks(b["id"], at), footprint.reservation(b["id"], at)
    d = footprint.known_disk(b["id"])
    bits = []
    if pk["d7"]:
        bits.append(f"its heavy work used up to {footprint.fmt(pk['d7'])} of memory in the 7 days before it was "
                    "archived")
    if res:
        bits.append(f"its heaviest operation ({res['what']}) reserves {footprint.fmt(res['need'])} when it runs")
    bits.append(f"its files take {footprint.disk_label(d)} on disk" if d else "its disk use is not measured yet")
    return "**What it will use:** " + "; ".join(bits) + "."


def license_hint(b: dict) -> str | None:
    try:
        return licensing.WORDS["archive_hint"] if licensing.delete_note(b) is not None else None
    except Exception as e:
        events.emit("error", f"the archive view's license hint: {type(e).__name__}: {str(e)[:300]}")
        return None


def view(b: dict, *, full: bool = False, now: float | None = None) -> dict:
    now = now or time.time()
    name = b["name"]
    if archived(b):
        a = info(b)
        since = a.get("at")
        when = f"since {_utc(since)} ({_ago(since, now)})" if since else ""
        f = fit_left(b["id"])
        runs = ("Nothing runs for this market — no robot, collector or monitor — but P34 still runs fit "
                f"{f['id']}: cancelling it failed, and the state review tries again (P34 charges until it stops). "
                "Nothing" if f else
                "Nothing runs for this market — no robot, collector, monitor or P34 fit — and nothing")
        back = ("Unarchive it to continue where it stopped." if a.get("started", b.get("started")) else
                "Unarchive brings it back not started, as it was.")
        out: dict[str, Any] = {
            "archived": True, "op": "unarchive", "since": since, "label": "Unarchive", "tip": UNARCHIVE_TIP,
            "refusal": None, "status": "Archived", "browser": BROWSER_REFUSED, "runs_while": RUNS_WHILE,
            "banner": {"title": "Archived" + (f" {when}" if when else "") + ".",
                       "text": f"{runs} was deleted: its folder, data, research, memory and history are all here, "
                               f"and its settings stay editable. {back}"}}
        if full:
            told = ["Its robot is told it was archived and what changed meanwhile (no data was collected while it "
                    "was archived)."] if a.get("started", b.get("started")) else []
            out["confirm"] = {"title": f"Unarchive “{name}”?", "ok": "Unarchive", "danger": False,
                              "ok_tip": UNARCHIVE_OK_TIP, "text": "\n\n".join([_starts(b), _resource_words(b), *told])}
        return out
    why = refusal(b)
    hint = license_hint(b)
    out = {"archived": False, "op": "archive", "since": None, "label": "Archive", "refusal": why,
           "tip": why or ARCHIVE_TIP, "banner": None, "license_hint": hint}
    if full and not why:
        stops, (exp, n_exp) = _stops(b), _expires(b)
        lines = ["Nothing of this market runs while it is archived, so it stops using memory and CPU — the other "
                 "markets get them.", "**Stops now:** " + "; ".join(stops) + "."]
        if exp:
            lines.append("**Expires:** " + "; ".join(exp) + f" — {_stale(n_exp)} prices would be stale when you come "
                                                            "back.")
        from . import orchestrator, ram
        lines.append(f"**Kept:** {footprint.kept_words(footprint.known_disk(b['id']))} — and its vault entries and "
                     "history; its open questions and checklist stay listed under "
                     "it. Nothing of that is deleted — only, as for every market, its robots' temporary files go "
                     f"after {ram.SCRATCH_KEEP_DAYS} days, its robot logs after {orchestrator.LOGS_KEEP_DAYS} and its "
                     f"screenshots after {orchestrator.SCREENSHOTS_KEEP_DAYS}.")
        lines.append("It moves to the bottom of your list, greyed out. **Unarchive** brings it back as it was.")
        if hint:
            lines.append(hint)
        out["confirm"] = {"title": f"Archive “{name}”?", "ok": "Archive", "danger": False,
                          "ok_tip": "Stop everything of this market now and archive it — nothing is deleted",
                          "text": "\n\n".join(lines)}
    return out


def compact(b: dict, res: dict | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    res = res if res is not None else footprint.compact_many([b], now)[b["id"]]
    a = info(b)
    since = a.get("at")
    v = view(b, now=now)
    f = fit_left(b["id"])
    runs = (f"nothing runs for it but P34 fit {f['id']} (its cancel is tried again — P34 charges until it stops)"
            if f else "nothing runs for it")
    back = ("Unarchive it to run it again." if a.get("started", b.get("started")) else
            "Unarchive brings it back not started.")
    return {**{k: b.get(k) for k in ("id", "name", "market_id", "stage", "status", "status_reason", "folder",
                                     "created_at", "updated_at", "started", "door")},
            "family_id": b.get("family_id") or "", "variant_label": b.get("variant_label") or "",
            "archived": True, "archived_at": since, "resources": res, "archive": v,
            "line": f"Archived · {res['disk_label']}",
            "tip": (f"Archived {_ago(since, now)}" if since else "Archived") + f" — {runs}; "
                   f"its files ({res['disk_label']} on disk) and history are kept. {back}",
            "attention": False, "working": False, "open_questions": 0, "active_runs": []}


def decorate(b: dict, summary: dict, res: dict | None = None) -> dict:
    res = res if res is not None else footprint.compact_many([b])[b["id"]]
    out = {**summary, "archived": archived(b), "resources": res}
    if archived(b):
        tc = {k: ({**v, "urgent": 0, **({"portfolios": 0} if "portfolios" in v else {})}
                  if isinstance(v, dict) and "urgent" in v else v)
              for k, v in (summary.get("tab_counts") or {}).items()}
        out.update(archive=view(b), archived_at=info(b).get("at"), attention=False, attention_kind=None,
                   attention_reason="", working=False, fit_wait=None, tab_counts=tc,
                   metrics={**(summary.get("metrics") or {}), "checklist_blocking": 0, "trades_ready": 0,
                            "trades_ready_ids": []})
    return out



def running(b: dict) -> list[str]:
    from . import p34, ram, scheduler_scripts
    bid = b["id"]
    out = [f"robot run “{r['title']}” ({r['status']})" for r in
           db.q("SELECT title, status FROM runs WHERE business_id=? AND status IN ('queued','running') AND "
                "kind!='scheduler'", (bid,))]
    with ram._lock:
        ops = [o for o in ram._ops.values() if o.business_id == bid and not o.killed and o.kind != "p34"]
        waits = [w for w in ram._waiting.values() if w.get("business_id") == bid]
    out += [ram.label(o, bid) for o in ops]
    out += [f"{ram.label(w, bid)} (waiting for memory)" for w in waits]
    keys = [k for k in list(scheduler_scripts._running)]
    for table in ("collectors", "monitors"):
        ids = [int(k.split(":", 1)[1]) for k in keys if k.startswith(f"{table}:")]
        if ids:
            for r in db.q(f"SELECT name FROM {table} WHERE business_id=? AND id IN ({','.join('?' * len(ids))})",
                          (bid, *ids)):
                what = f"{table[:-1]} `{r['name']}`"
                if not any(what in x for x in out):
                    out.append(what)
    out += _browser_words(bid, "runs")
    for f in db.q(f"SELECT id FROM fits WHERE business_id=? AND engine!='local' AND status IN "
                  f"({','.join('?' * len(p34.LIVE))})", (bid, *p34.LIVE)):
        out.append(f"P34 fit {f['id']} (running at P34)")
    return out


def suspects() -> set[str]:
    from . import browser, p34, ram, scheduler_scripts
    arch = "SELECT id FROM businesses WHERE status='archived'"
    out = {r["business_id"] for r in db.q("SELECT DISTINCT business_id FROM runs WHERE status IN ('queued','running') "
                                          f"AND kind!='scheduler' AND business_id IN ({arch})")}
    out |= {r["business_id"] for r in db.q(f"SELECT DISTINCT business_id FROM fits WHERE engine!='local' AND status IN "
                                          f"({','.join('?' * len(p34.LIVE))}) AND business_id IN ({arch})", p34.LIVE)}
    with ram._lock:
        mem = {o.business_id for o in ram._ops.values() if not o.killed and o.kind != "p34"}
        mem |= {w.get("business_id") for w in ram._waiting.values()}
    ids = [int(k.split(":", 1)[1]) for k in list(scheduler_scripts._running)]
    if ids:
        for table in ("collectors", "monitors"):
            mem |= {r["business_id"] for r in db.q(f"SELECT business_id FROM {table} WHERE id IN "
                                                   f"({','.join('?' * len(ids))})", ids)}
    procs = ((footprint._sample() or {}).get("procs") or {}).get("by_business") or {}
    mem |= {bid for bid, e in procs.items() if e.get("browser") or e.get("robots")}
    mem |= {bid for bid in list(browser._last_use) if browser.open_state(bid)["open"]}
    out |= {r["business_id"] for r in _cloud_left()}
    mem.discard(None)
    if mem:
        out |= {r["id"] for r in db.q(f"SELECT id FROM businesses WHERE status='archived' AND id IN "
                                      f"({','.join('?' * len(mem))})", list(mem))}
    return out


def _cloud_left(bid: str | None = None, now: float | None = None) -> list[dict]:
    """The cloud browsers the ledger still records as running (cloud_browser_sessions 'active') within their time limit — of one business, or of every archived one (bid None): billed until they are stopped."""
    from . import cloud_browser
    now = now or time.time()
    where = "business_id=?" if bid else "business_id IN (SELECT id FROM businesses WHERE status='archived')"
    return db.q(f"SELECT id, business_id, started_at FROM cloud_browser_sessions WHERE status='active' AND {where} "
                "AND (timeout_at > ? OR (timeout_at IS NULL AND started_at > ?))",
                ((bid,) if bid else ()) + (now, now - cloud_browser.SESSION_MINUTES[1] * 60))


def _browser_words(bid: str, kind: str) -> list[str]:
    where = footprint.memory_now(bid)["browser_where"]
    out = [BROWSER_WORDS[f"{kind}_{where}" if where in ("cloud", "member") else kind]] if where else []
    left = 0 if where == "cloud" else len(_cloud_left(bid))
    if left:
        out.append(BROWSER_WORDS[f"{kind}_left"].format(n=left, s="" if left == 1 else "s"))
    return out


def _close_browser(bid: str) -> list[str]:
    from . import browser, cloud_browser
    browser.drop_control(bid)
    st = browser.open_state(bid)
    held = st["open"] and browser._thread is not None and browser._thread.is_alive()
    said = []
    if held:
        def close():
            try:
                browser.call("close", business_id=bid, timeout=30)
            except Exception:
                pass

        threading.Thread(target=close, daemon=True, name=f"archive-browser-{bid}").start()
        said.append(BROWSER_WORDS["stopped_cloud" if st["where"] == "cloud" else "stopped"])
    if bid in browser.probes and browser._thread is not None and browser._thread.is_alive():
        def close_probe():
            try:
                browser.call("verify_close", business_id=bid, timeout=30)
            except Exception:
                pass

        threading.Thread(target=close_probe, daemon=True, name=f"archive-verify-{bid}").start()
    if not (held and st["where"] == "cloud"):
        left = [r["id"] for r in _cloud_left(bid) if float(r["started_at"] or 0) < time.time() - CLOUD_YOUNG_S]
        for sid in left:
            cloud_browser.stop_async(sid, CLOUD_STOP_WHY)
        if left:
            said.append(BROWSER_WORDS["stopped_left"].format(n=len(left), s="" if len(left) == 1 else "s"))
    return said


def stop_everything(b: dict, reason: str = STOP_REASON) -> list[str]:
    from . import codex_runner, ram
    bid = b["id"]
    said = []
    runs = db.q("SELECT id, title FROM runs WHERE business_id=? AND status IN ('queued','running') AND kind!='scheduler'",
                (bid,))
    codex_runner.stop_business(bid, reason)
    if runs:
        said.append(_plural(len(runs), "robot run") + " (" + ", ".join(f"“{r['title']}”" for r in runs[:3])
                    + (" …" if len(runs) > 3 else "") + ")")
    with ram._lock:
        waits = sum(1 for w in ram._waiting.values() if w.get("business_id") == bid)
    n = ram.stop_business(bid, reason)
    from . import execution
    execution.stop_business(bid, reason)
    from . import bizproc_ops
    bizproc_ops.stop_business(bid)
    if n:
        said.append(_plural(n, "collector, monitor or heavy command", "collectors, monitors or heavy commands"))
    if waits:
        said.append(_plural(waits, "place in the memory queue", "places in the memory queue"))
    said += _close_browser(bid)
    return said


def cancel_fits(b: dict, who: str = "archive") -> tuple[list[str], list[str]]:
    from . import attempts, menus, orchestrator, p34
    bid = b["id"]
    done, failed = [], []
    for f in db.q(f"SELECT * FROM fits WHERE business_id=? AND engine!='local' AND status IN "
                  f"({','.join('?' * len(p34.LIVE))})", (bid, *p34.LIVE)):
        fid = f["id"]
        took = orchestrator.claim_fit(fid, finished=False)
        try:
            p34.cancel(fid)
        except Exception as e:
            if took:
                db.update("fits", "id", fid, {"handled_at": None})
            failed.append(f"fit {fid}: {str(getattr(e, 'detail', '') or e)[:160]}")
            continue
        now = time.time()
        db.update("fits", "id", fid, {"status": "failed", "error_code": "fit_canceled", "canceled_by": CANCELED_BY,
                                      "updated_at": now, "changed_at": now})
        ended = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
        for record in (attempts.on_fit_terminal, menus.on_fit_terminal):
            try:
                record(db.business(bid) or b, ended)
            except Exception as e:
                events.emit("error", f"recording the cancelled fit {fid}: {e}", business_id=bid)
        done.append(fid)
        events.state(bid, "fits")
    for f in db.q("SELECT id, api FROM fits WHERE business_id=? AND observing=1", (bid,)):
        try:
            with p34.using(f["api"] if f["api"] in p34.PROGRESSIVE else p34.API_V2):
                p34._call("DELETE", f"/session/{f['id']}", timeout=60)
        except Exception as e:
            events.emit("error", f"stopping the observed fit {f['id']}: {e}", business_id=bid)
        db.update("fits", "id", f["id"], {"observing": 0})
    return done, failed


def _drop_contexts(b: dict, who: str) -> list[str]:
    try:
        from . import p34_context
        return p34_context.drop_all(b, "the business was archived", by=who)
    except Exception as e:
        events.emit("error", f"dropping the business's P34 contexts failed: {e}", business_id=b["id"])
        return []


def expire_open(b: dict, now: float | None = None) -> tuple[list[int], list[int]]:
    """Its open menus and its portfolios proposed or ready (never placed) expire, noting why."""
    from . import menus, portfolio
    now = now or time.time()
    bid = b["id"]
    seqs = []
    for m in db.q(f"SELECT id, seq, status FROM menus WHERE business_id=? AND status IN "
                  f"({','.join('?' * len(menus.OPEN))}) ORDER BY seq", (bid, *menus.OPEN)):
        if menus.move(m["id"], (m["status"],), "expired", note=EXPIRED_NOTE):
            seqs.append(m["seq"])
            events.emit("supervisor", f"menu #{m['seq']} expired — {STOP_REASON}", business_id=bid)
    tids = []
    for t in db.q(f"SELECT id, status, note FROM trades WHERE business_id=? AND status IN "
                  f"({','.join('?' * len(portfolio.READY))}) ORDER BY id", (bid, *portfolio.READY)):
        note = EXPIRED_NOTE + (f"\n\n{t['note']}" if t["note"] else "")
        if not portfolio.move(t["id"], portfolio.READY, "expired", note=note, updated_at=now,
                              meta_merge={"expired": {"at": now, "by": CANCELED_BY, "status_before": t["status"]}}):
            continue
        tids.append(t["id"])
        try:
            portfolio._dismiss_questions(bid, t["id"], "expired")
        except Exception as e:
            events.emit("error", f"the questions of expired portfolio #{t['id']} stay open: {e}", business_id=bid)
    if tids:
        events.state(bid, "trades")
        events.state(bid, "portfolios")
    return seqs, tids


def archive(bid: str, *, who: str = "the member") -> dict:
    """Archive the business (see the module's doc)."""
    from . import flags, markets
    with _lock(bid):
        b = db.business(bid)
        if not b:
            raise KeyError(bid)
        if archived(b):
            stopped = stop_everything(b)
            fits, _failed = cancel_fits(b)
            _drop_contexts(b, who)
            said = "already archived" + (f" — stopped what still ran: {'; '.join(stopped)}" if stopped else "")
            return {"said": said, "stopped": stopped, "fits": fits, "menus": [], "portfolios": []}
        why = refusal(b)
        if why:
            raise Refused(why)
        now = time.time()
        st, why_st = _before_pause(b, b["status"], b["status_reason"] or "")
        rec = {"at": now, "by": who, "from_status": st, "from_reason": why_st, "from_stage": b["stage"],
               "started": int(bool(b["started"])), "data_on": flags.data_on({**b, "status": st}),
               "run_on": int(bool(b.get("run_on", 1)))}
        if st != b["status"]:
            rec["from_pause"] = b["status"]
        db.merge_meta(bid, archived=rec, status_at=now, archive_note=None)
        db.update_business(bid, status="archived", status_reason=f"archived by {who}")
        events.state(bid, "business")
        events.state(None, "businesses")
        b = db.business(bid) or b
        stopped = stop_everything(b)
        fits, failed = cancel_fits(b)
        contexts = _drop_contexts(b, who)
        seqs, tids = expire_open(b, now)
    parts = []
    if stopped:
        parts.append("stopped " + "; ".join(stopped))
    if fits:
        parts.append("cancelled P34 fit " + ", ".join(fits))
    if failed:
        parts.append("P34 did not cancel " + "; ".join(failed) + " — the state review tries again")
    if contexts:
        parts.append("dropped P34's kept context " + ", ".join(contexts))
    if seqs:
        parts.append("menu " + ", ".join(f"#{s}" for s in seqs) + " expired")
    if tids:
        parts.append("portfolio " + ", ".join(f"#{t}" for t in tids) + " expired")
    events.emit("supervisor", f"ARCHIVED by {who} — nothing runs for this business; everything on disk is kept"
                + (f" ({'; '.join(parts)})" if parts else ""), business_id=bid)
    db.notify(bid, "info", f"“{b['name']}” is archived: nothing runs for it and its files are kept. It is at the "
                           "bottom of your list — Unarchive it there or on its page.")
    markets.telemetry(b["market_id"], "paused", bid, background=True)
    footprint.refresh(bid)
    for what in ("business", "runs", "tasks", "checklist", "menus", "resources"):
        events.state(bid, what)
    events.state(None, "businesses")
    events.state(None, "tasks")
    return {"said": "Archived — " + ("; ".join(parts) if parts else "nothing was running") + ". Nothing was deleted.",
            "stopped": stopped, "fits": fits, "menus": seqs, "portfolios": tids}


def _note(b: dict, a: dict, now: float) -> str:
    """What the robot hears in its next main run after the unarchive (`attach`)."""
    bid = b["id"]
    since = float(a.get("at") or now)
    by = caller.third_person(a.get("by"))
    lines = [f"{by[:1].upper()}{by[1:]} ARCHIVED this business"
             + ("" if caller.is_member(by) else " on the member's behalf")
             + f" from {_utc(since)} to {_utc(now)} ({_dur(now - since)}): nothing ran for it meanwhile — no robot, "
             "collector or monitor, no P34 fit."]
    gone = []
    for m in db.q("SELECT seq FROM menus WHERE business_id=? AND status='expired' AND note=? AND closed_at>=? "
                  "ORDER BY seq", (bid, EXPIRED_NOTE, since - 1))[-NOTE_MAX_ITEMS:]:
        gone.append(f"menu #{m['seq']} expired")
    for t in db.q("SELECT id FROM trades WHERE business_id=? AND status='expired' AND "
                  "json_extract(meta, '$.expired.by')=? AND json_extract(meta, '$.expired.at')>=?",
                  (bid, CANCELED_BY, since - 1))[-NOTE_MAX_ITEMS:]:
        gone.append(f"portfolio #{t['id']} expired unplaced")
    for f in db.q("SELECT id FROM fits WHERE business_id=? AND canceled_by=? AND updated_at>=?",
                  (bid, CANCELED_BY, since - 1))[-NOTE_MAX_ITEMS:]:
        gone.append(f"P34 fit {f['id']} was cancelled")
    if gone:
        lines.append("When it was archived: " + "; ".join(gone) + f" — {_stale(len(gone))} prices and keys are stale "
                                                                  "now.")
    lines.append("Data: the collectors did not run while it was archived, so the data has a gap from "
                 f"{_utc(since)} to {_utc(now)}; they run again on their schedule. Check the data is current "
                 "before you rely on it (data/ and `hcb context`), and say in your notes when a gap matters.")
    return "\n".join(lines)


NOTE_HEADER = "\n\n## While you were away: the business was archived\n"


def attach(run: dict, b: dict | None) -> dict:
    try:
        if not b or run.get("kind") != "main":
            return run
        note = (b.get("meta") or {}).get("archive_note")
        if not isinstance(note, dict) or not note.get("text"):
            return run
        prompt = (run.get("prompt") or "") + NOTE_HEADER + str(note["text"]) + "\n"
        meta = {**(db.jload(run.get("meta"), {}) or {}), "archive_note": note.get("at")}
        db.update("runs", "id", run["id"], {"prompt": prompt, "meta": db.jdump(meta)})
        db.merge_meta(b["id"], archive_note=None)
        return {**run, "prompt": prompt, "meta": db.jdump(meta)}
    except Exception as e:
        events.emit("error", f"adding the archive note to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


def _back_words(b: dict) -> str:
    from . import flags
    if b["status"] == "paused":
        return "it is back switched off — your answer to its question paused it"
    return "it runs again: " + ("DATA and RUN on" if flags.run_on(b) else "DATA on, RUN off") + " as before"


def unarchive(bid: str, *, who: str = "the member") -> dict:
    """Bring the business back as it was (see the module's doc)."""
    from . import businesses, markets, menus, orchestrator
    with _lock(bid):
        b = db.business(bid)
        if not b:
            raise KeyError(bid)
        if not archived(b):
            return {"said": "not archived — nothing to do", "status": b["status"]}
        businesses.refresh_agent_files(b)
        a = info(b)
        now = time.time()
        started = bool(a.get("started", b["started"]))
        prev = a.get("from_status") or "running"
        if prev == "archived":
            prev = "running"
        prev, prev_reason = _before_pause(b, prev, a.get("from_reason") or "")
        gone = escalation_gone(b) if started and prev == "escalated" else None
        run_on = int(bool(a.get("run_on", b.get("run_on", 1))))
        db.update_business(bid, run_on=run_on, auto_cadence=run_on, next_cycle_at=None)
        db.merge_meta(bid, archived=None, archived_last={**a, "until": now, "unarchived_by": who},
                      archive_note={"at": now, "text": _note(b, a, now)} if started else None)
        if not started or prev == "paused" or (prev == "escalated" and not gone):
            orchestrator.restore_status(bid, prev, prev_reason)
            said = {"paused": "it is back switched off, as it was — switch it on when you want it to run",
                    "escalated": "it is back escalated to the HyperC team, as it was — nothing starts until you "
                                 "press Resume on its page"}.get(prev, "") if started else \
                "it is back, not started — switch DATA and RUN on to start it"
        else:
            b = db.business(bid) or b
            if gone:
                orchestrator.restore_status(bid, "escalated", prev_reason)
                orchestrator.release_escalation(db.business(bid) or b, gone)
            if b["stage"] == "assemble" and not menus.current(bid):
                menus.on_stage(b, "assemble", "the business was unarchived")
            if prev == "needs_user" and b["meta"].get("answers_held"):
                orchestrator.restore_status(bid, "needs_user", prev_reason)
                orchestrator.release_answers(bid)
            st = (db.business(bid) or b)["status"]
            if st == "archived":
                orchestrator.restore_status(bid, "running")
            if gone or st in ("archived", "needs_user"):
                orchestrator.resume(bid, who=who)
            said = (f"{gone}, so it no longer waits for the HyperC team — " if gone else "") \
                + _back_words(db.business(bid) or b)
        orchestrator.release_answers(bid)
    events.emit("supervisor", f"UNARCHIVED by {who} (archived {_utc(a.get('at'))} → {_utc(now)}) — {said}",
                business_id=bid)
    if started and (db.business(bid) or b)["status"] not in ("paused", "escalated"):
        markets.telemetry(b["market_id"], "active", bid, background=True)
    footprint.refresh(bid)
    for what in ("business", "runs", "tasks", "menus", "resources"):
        events.state(bid, what)
    events.state(None, "businesses")
    events.state(None, "tasks")
    return {"said": "Unarchived — " + said + ".", "status": (db.business(bid) or b)["status"]}



def repair(b: dict) -> tuple[list[str], list[str]]:
    stopped = stop_everything(b)
    fits, failed = cancel_fits(b)
    return stopped + [f"cancelled P34 fit {f}" for f in fits], failed


def lost() -> list[str]:
    return [r["id"] for r in db.q("SELECT id FROM businesses WHERE status!='archived' AND "
                                  "json_extract(meta, '$.archived.at') IS NOT NULL ORDER BY created_at")]


def reassert(bid: str) -> tuple[str, list[str], list[str]] | None:
    """Put `archived` back on a business that lost it (`lost`) and stop what it started meanwhile: (the status it had, [what stopped], [what failed])."""
    lk = _lock(bid)
    if not lk.acquire(blocking=False):
        return None
    try:
        b = db.business(bid)
        if not b or archived(b) or not info(b):
            return None
        was = b["status"]
        db.update_business(bid, status="archived", status_reason=f"archived by {info(b).get('by') or 'the member'}")
        events.state(bid, "business")
        events.state(None, "businesses")
        stopped, failed = repair(db.business(bid) or b)
        return was, stopped, failed
    finally:
        lk.release()


def screen(b: dict) -> dict:
    """What the member reads about archiving and resources for this business (reconcile.screen): the Archive button (offered, or refused and why) and the list's resource line."""
    v = view(b)
    res = footprint.compact_many([b])[b["id"]]
    return {"archive_button": "refused: " + v["refusal"] if v["refusal"] else f"offered ({v['label']})",
            "resources": res["line"]}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def refuse_if_archived(b: dict, words: str = REFUSED) -> None:
    if archived(b):
        raise HTTPException(409, words)


@router.get("/api/businesses/{bid}/archive")
def get_archive(bid: str):
    """The archive view with its confirmation (the button's dialog asks this first, so it says what is true now)."""
    return view(_biz(bid), full=True)


@router.get("/api/businesses/{bid}/resources")
def get_resources(bid: str):
    """The business page's Resources card: disk in parts, memory now and its peaks, cost — and the archive view."""
    b = _biz(bid)
    return {**footprint.usage(b), "archive": view(b)}


@router.post("/api/businesses/{bid}/archive")
def post_archive(bid: str, request: Request):
    _biz(bid)
    try:
        out = archive(bid, who=caller.label(request))
    except Refused as e:
        raise HTTPException(409, str(e))
    return {**out, "archive": view(db.business(bid))}


@router.post("/api/businesses/{bid}/unarchive")
def post_unarchive(bid: str, request: Request):
    _biz(bid)
    out = unarchive(bid, who=caller.label(request))
    return {**out, "archive": view(db.business(bid))}
