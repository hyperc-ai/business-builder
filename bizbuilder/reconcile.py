from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import threading
import time
import traceback
import uuid

from . import (browser, caller, codex_runner, config, db, events, flags, llm, orchestrator, p34, prompts, ram, resources,
               safety, vault)
from . import workflow_schema
from . import fit_window
from . import refresh_check

LIVE_FIT = ("grounding", "queued", "processing")
BOT_STATUSES = ("running", "needs_user", "waiting_data")
OFF_REFUSED = ("only the member (or their agent) switches a business off — DATA and RUN are their switches; ask_member "
               "or report_problem instead")
BOT_STEPS = 3
KEEP_REPORTS = 50
STARTUP_GRACE = 120
QUESTION_GRACE = 600
IDLE_MINUTES = 20
HANDOFF_GRACE = 120
SETTINGS = {"reconcile_every_minutes": 30, "reconcile_bot_daily": False,
            "question_review_daily": True}
KEEP_QUESTION_REPORTS = 7
ORPHAN_GRACE = 600
MONITOR_GRACE = 1800
MONITOR_RETRIES = 2
RETRY_GAP = 3600
CANCEL_STUCK_S = 7200
SCHEDULE_LATE_S = 1800
WAIT_STUCK_S = 300
CANCEL_REFUSED_REPORT_S = 3600
ASK_AGAIN_S = 86400
SETUP_STAGES = ("define", "discover", "collect")

db.register_schema("""
CREATE TABLE IF NOT EXISTS reconcile_reports (
  id TEXT PRIMARY KEY,
  started_at REAL NOT NULL,
  finished_at REAL,
  trigger TEXT NOT NULL DEFAULT '',
  report TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS reconcile_reports_started ON reconcile_reports(started_at);
""")


def _ago(ts: float | None, now: float | None = None) -> str:
    if not ts:
        return "at an unknown time"
    s = max(0, (now or time.time()) - float(ts))
    if s < 90:
        return f"{int(s)} s ago"
    if s < 5400:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{s / 86400:.1f} days ago"


def parse_time(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
    return x / 1000 if x > 1e11 else x


class Ctx:
    """One pass: shared facts, and the findings collected so far."""

    def __init__(self, apply: bool = True):
        self.now = time.time()
        self.apply = apply
        self.tracked = codex_runner.tracked()
        self.budget = bool((db.get_setting("budget_state", {}) or {}).get("paused"))
        self.resources = resources.paused()
        self.findings: list[dict] = []

    def add(self, b: dict | None, check: str, problem: str, evidence: str, fix: str, applied: bool) -> None:
        self.findings.append({"business_id": b["id"] if b else None, "business": b["name"] if b else None,
                              "check": check, "problem": problem, "evidence": evidence, "fix": fix,
                              "applied": bool(applied)})
        if applied:
            events.emit("supervisor", f"reconcile: {problem} — {fix}", business_id=b["id"] if b else None,
                        data={"check": check, "evidence": evidence})


def _open_questions(bid: str) -> list[dict]:
    own, args = orchestrator.own_question_sql()
    return db.q("SELECT id, title, category, created_by, created_at FROM tasks WHERE business_id=? AND list='question' "
                f"AND status='open' AND {own} ORDER BY id", (bid, *args))


def _robots_may_run(b: dict, cx: Ctx) -> tuple[bool, str]:
    ok, why = safety.allow("run", b)
    if ok and (cx.resources or b["status"] == "resources"):
        ok, why = False, "machine resources are exhausted"
    return ok, why


def _records(b: dict, name: str, live: set[str]) -> dict:
    rec = b["meta"].get(name)
    return {k: v for k, v in rec.items() if k in live and isinstance(v, dict)} if isinstance(rec, dict) else {}


def _keep_records(b: dict, name: str, rec: dict, cx: Ctx) -> None:
    """Store the record when it changed — never in a pass that only looks (cx.apply False)."""
    if cx.apply and rec != (b["meta"].get(name) or {}):
        db.merge_meta(b["id"], **{name: rec})


def _trade_meta(tid: int, key: str, value) -> None:
    """One key of trades.meta, in one statement (no read-modify-write races with the portfolio's own writers)."""
    db.x("UPDATE trades SET meta=json_set(COALESCE(meta,'{}'), ?, json(?)) WHERE id=?",
         (f"$.{key}", db.jdump(value), tid))


def _open_ref_question(bid: str, ref: str) -> dict | None:
    return db.q1("SELECT id, title, created_by, created_at FROM tasks WHERE business_id=? AND ref=? "
                 "AND list='question' AND status='open' ORDER BY id LIMIT 1", (bid, ref))


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "an unknown time"


def _ours(pid: int | None, rid: str) -> bool:
    if not pid:
        return False
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            return f"HCB_RUN={rid}".encode() in fh.read().split(b"\0")
    except OSError:
        return False



def check_runs(cx: Ctx) -> None:
    for r in db.q("SELECT * FROM runs WHERE status='running' AND kind!='scheduler'"):
        if r["id"] in cx.tracked or (r["started_at"] or r["created_at"] or 0) > cx.now - 60:
            continue
        b = db.business(r["business_id"]) if r["business_id"] else None
        ev = f"run “{r['title']}” ({r['id']}) is marked running since {_ago(r['started_at'], cx.now)}"
        orphan = _ours(r["pid"], r["id"])
        if cx.apply:
            if orphan:
                codex_runner._reap(r["pid"], r["id"])
            if not codex_runner.claim_run(r["id"], ("running",), "interrupted", ended_at=db.now(),
                                          error="reconcile: " + ("an orphaned robot process was stopped" if orphan
                                                                 else "the robot process was gone")):
                continue
            if (r.get("role") or "") not in codex_runner.PRIVATE_ROLES:
                events.emit("system", ("orphaned robot process stopped" if orphan else "robot process gone")
                            + " — marked interrupted by the state review", run_id=r["id"],
                            business_id=r["business_id"])
            events.state(r["business_id"], "runs")
            codex_runner._notify_supervisor(r["id"])
        if orphan:
            cx.add(b, "orphan_process", "A robot process ran without the app following it",
                   f"{ev}; its process {r['pid']} was alive but no longer read by this app",
                   "stopped that process (it carried this run's id) and marked the run interrupted; the supervisor "
                   "resumes it", cx.apply)
        else:
            cx.add(b, "run_without_process", "A robot run is shown as running but its process is gone",
                   f"{ev}, but no robot process belongs to it", "marked it interrupted; the supervisor resumes it",
                   cx.apply)


def check_queued(cx: Ctx) -> None:
    if cx.budget or cx.resources:
        return
    slots = orchestrator.SlotUse()
    if slots.full():
        return
    from . import ram
    try:
        held = ram.robot_start_hold()
    except Exception:
        held = ("", "")
    from . import offpeak
    for r in db.q("SELECT * FROM runs WHERE status='queued' AND created_at<?", (cx.now - 1800,)):
        if not slots.free_for(r):
            continue
        if offpeak.waits(r, cx.now):
            continue
        if (r.get("role") or "") in codex_runner.PRIVATE_ROLES:
            continue
        b = db.business(r["business_id"]) if r["business_id"] else None
        try:
            if b and (orchestrator._maint_holds(b, r) or orchestrator._merge_holds(b, r)):
                continue
        except Exception:
            pass
        try:
            waits = orchestrator.queue_waits(r, b)
        except Exception:
            waits = ""
        probe = {**b, "started": 1} if b and db.jload(r.get("meta"), {}).get("member") else b
        ok, why = safety.allow("run", probe)
        cx.add(b, "queued_too_long", "A robot run has waited in the queue for over 30 minutes while slots are free",
               f"“{r['title']}” ({r['id']}) queued {_ago(r['created_at'], cx.now)}; "
               + (f"it waits for memory: {held[1]}" if held[0] else f"it waits its turn: {waits}" if waits
                  else f"it cannot start: {why}" if not ok else "nothing blocks it — is the scheduler running?"),
               "none — reported", False)


def check_stale_fits(cx: Ctx) -> None:
    cols = {c["name"] for c in db.q("PRAGMA table_info(fits)")}
    since = "COALESCE(changed_at, updated_at)" if "changed_at" in cols else "updated_at"
    for f in db.q(f"SELECT *, {since} AS quiet_since FROM fits WHERE status IN ('grounding','queued','processing') "
                  f"AND {since}<?", (cx.now - 7200,)):
        b = db.business(f["business_id"])
        if not b:
            continue
        ev = f"fit {f['id']} has been {f['status']} since {_ago(f['quiet_since'], cx.now)} with no change"
        if f["engine"] == "local":
            if cx.apply:
                db.update("fits", "id", f["id"], {"status": "failed", "error_code": "local_fit_interrupted",
                                                  "feedback": "the local scorer never finished (the app restarted "
                                                              "during the fit)", "updated_at": time.time()})
                events.state(b["id"], "fits")
            cx.add(b, "stale_fit", "A local fit never finished", ev, "marked it failed so the supervisor moves on",
                   cx.apply)
            continue
        if not cx.apply:
            cx.add(b, "stale_fit", "A P34 fit has shown no progress for over 2 hours", ev, "none", False)
            continue
        changed = False
        try:
            nf = p34.poll(f["id"])
            res = f"polled P34 now: {nf['status'] if nf else 'no answer'}"
            changed = bool(nf and nf["status"] != f["status"])
            if nf and nf["status"] in ("done", "failed") and b["status"] != "archived":
                busy = (f"the business is {b['status']}" if b["status"] in orchestrator.HELD else
                        "RUN is off" if not flags.run_on(b) else
                        "the robot is working" if orchestrator.main_active(b["id"]) else "the supervisor is deciding")
                if orchestrator._hand_off_when_free(b, nf):
                    res += " — the result went to the supervisor"
                    changed = True
                elif (db.business(b["id"]) or b)["meta"].get("fit_deferred") == nf["id"]:
                    res += f" — {busy}: the result waits and is handed on once it is free"
                    changed = True
            if not changed:
                from . import menus
                m = menus.get(f.get("menu_id")) if f.get("menu_id") else None
                ended = (menus.end_kept_hold(b, m, cx.now) if m and m["status"] == "fitting" and m.get("expires_at")
                         and m["expires_at"] < cx.now and menus.keeps_fit(b, m) else None)
                if ended:
                    changed = True
                    res += (f" — kept past menu #{m['seq']}'s expiry and past its hold ({ended[1]}): "
                            + ("cancelled (P34 had not started it)" if ended[0] == "cancelled" else
                               "released — it finishes at P34, the business no longer waits for it"))
                    db.notify(b["id"], "warn", f"“{b['name']}”: fit {f['id']}, kept past menu #{m['seq']}'s expiry, "
                                               f"showed no progress for hours and outlived its hold ({ended[1]}) — "
                                               + ("cancelled." if ended[0] == "cancelled" else
                                                  "released: the next menu opens on time."))
                else:
                    res += " — no change (reported; nothing to fix here)"
        except Exception as e:
            res = f"polled P34 now: {str(e)[:240]}"
        cx.add(b, "stale_fit", "A P34 fit has shown no progress for over 2 hours", ev, res, changed)


def check_browser(cx: Ctx) -> None:
    for bid, c in list(browser._control.items()):
        idle = cx.now - browser._viewers.get(bid, 0)
        if c.get("who") != "human" or idle <= 900:
            continue
        b = db.business(bid)
        if cx.apply:
            browser.release(bid, reason="the state review: nobody watched the browser for 15 minutes")
        cx.add(b, "browser_held", "The browser is held for the member, but nobody is watching it",
               f"control taken {_ago(c.get('since'), cx.now)}, no viewer for {int(min(idle, 99 * 86400) // 60)} min",
               "gave browser control back to the robot", cx.apply)


def check_unstarted_runs(b: dict, cx: Ctx) -> None:
    if b["started"]:
        return
    for r in orchestrator.active_runs(b["id"]):
        if db.jload(r.get("meta"), {}).get("member"):
            continue
        if cx.apply:
            codex_runner.stop(r["id"], "reconcile: the business was never started")
        cx.add(b, "unstarted_with_runs", "A robot works on a business that was never started",
               f"run “{r['title']}” is {r['status']} but the member has not pressed Start", "stopped the run",
               cx.apply)


def _restore_budget(b: dict) -> str:
    """check_budget_recovery for one business (the same catch-up, once; a never-started one: status only)."""
    return orchestrator.restore_after_budget(b)


def check_global_pause_status(b: dict, cx: Ctx) -> None:
    if b["status"] == "budget" and not cx.budget:
        prev = b["meta"].get("status_before_budget") or "running"
        if cx.apply:
            _restore_budget(b)
        cx.add(b, "budget_without_pause", "Shown as out of budget, but the token budget is not paused",
               "status “budget” while the install-wide budget pause is off", f"restored its status to “{prev}”",
               cx.apply)
    elif b["status"] == "resources" and not cx.resources:
        prev = b["meta"].get("status_before_resources") or "running"
        if cx.apply:
            resources.restore(b, "reconcile: the machine is not paused")
        cx.add(b, "resources_without_pause", "Shown as stopped for machine resources, but nothing is paused",
               "status “resources” while the machine's resource pause is off", f"restored its status to “{prev}”",
               cx.apply)


def check_escalated_fit_done(b: dict, cx: Ctx) -> None:
    if b["status"] != "escalated":
        return
    e = orchestrator.last_escalation(b)
    if not e or not e.get("fit"):
        return
    f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (orchestrator.case_fit_id(e), b["id"]))
    if not f or f["status"] != "done" or not f.get("handled_at") or orchestrator.unfinished_empty(f):
        return
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    ev = (f"escalated {_ago(e.get('at'), cx.now)} for P34 fit {f['id']}, which finished {_ago(f.get('updated_at'), cx.now)} "
          f"and whose result was handed on {_ago(f['handled_at'], cx.now)}; the business is at “{title}”, and while it "
          "shows as escalated every new menu is refused")
    done = bool(cx.apply and orchestrator.escalated_fit_finished(b, f))
    cx.add(b, "escalated_fit_done", "Shown as escalated, but the fit it was escalated for finished", ev,
           "set it back to running (the case at the HyperC hub is left as it is)", done)


def check_escalation_moot(b: dict, cx: Ctx) -> None:
    if b["status"] != "escalated":
        return
    why = orchestrator.escalation_moot(b)
    if not why:
        return
    e = orchestrator.last_escalation(b) or {}
    ev = (f"escalated {_ago(e.get('at'), cx.now)} for P34 fit {e.get('fit')}, but {why}; while it shows as escalated "
          "every new menu is refused" + (" (the HyperC team has answered)" if (e.get("answer") or "").strip() else ""))
    done = bool(cx.apply and orchestrator.release_escalation(b, f"{why} (found by the state review)"))
    cx.add(b, "escalation_moot", "Waits for the HyperC team, but nothing is left to wait for", ev,
           "set it back to running (the case at the HyperC hub is left as it is; its answer still reaches the robots)",
           done)


P34_RETRY_LATE_S = 10 * 60


def check_p34_retry_overdue(b: dict, cx: Ctx) -> None:
    if b["status"] != "escalated":
        return
    plan = orchestrator.p34_retry_plan(b, cx.now)
    if not plan or cx.now - float(plan["at"]) <= P34_RETRY_LATE_S:
        return
    ev = (f"parked on the HyperC team's case {plan.get('case') or '?'} for P34 fit {plan['fit']}; {plan['why']}; its "
          f"retry {plan['n']} of menu #{plan['menu_seq']} was due {_ago(plan['at'], cx.now)} and did not start")
    done = bool(cx.apply and orchestrator.retry_p34_case(b, plan))
    cx.add(b, "p34_retry_overdue", "Waits on a P34-side case, but its retry of the menu is overdue", ev,
           f"fitted menu #{plan['menu_seq']} again unchanged (the case stays open)", done)


def check_p34_retry_unsent(b: dict, cx: Ctx) -> None:
    found = orchestrator.stuck_retry(b, cx.now)
    if not found:
        return
    plan = found["plan"]
    ev = (f"running at “P34 fit” on the HyperC team's case {plan.get('case') or '?'}; the supervisor's retry of menu "
          f"#{plan['menu_seq']} started {_ago(found['started'], cx.now)} and no fit has been sent since")
    done = bool(cx.apply and orchestrator._unsent_retry_parks(b["id"], found["reason"], plan, found["started"]))
    cx.add(b, "p34_retry_unsent", "Waits on a P34-side case, but its retry of the menu was never sent", ev,
           "back on the case: the supervisor fits the menu again soon (no try used)", done)


DB_READS_WINDOW_S = 7 * 86400
DB_READS_LISTED = 3


def app_db_marks() -> tuple[str, str]:
    return str(config.DB_PATH), f"{config.HOME.name}/{config.DB_PATH.name}"


_MENTION_ONLY = {"hcb", "grep", "egrep", "fgrep", "rg", "ag", "ack", "find", "ls", "echo", "printf", "du", "stat", "wc",
                 "file", "test", "[", "git", "which", "type"}
_PREFIXES = {"sudo", "env", "time", "nohup", "command", "exec", "nice", "timeout",
             "do", "then", "else", "elif", "if", "while", "until", "!", "{", "("}
_PREFIX_ARG = re.compile(r"^(?:-\S*|\d+(?:\.\d+)?[smhd]?)$")
_SCRIPTING = re.compile(r"^(?:python[\d.]*|\$\{?hcb_python\}?|sqlite3|duckdb)$")
_SHELLS = {"bash", "sh", "zsh", "dash"}
_RUNNERS = re.compile(r"^(?:python[\d.]*|\$\{?hcb_python\}?|bash|sh|zsh|dash|sqlite3|duckdb|source|\.)$")
_ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][\w-]*)\1")
_DB_ACCESS = re.compile(r"\bsqlite3?\b|\.connect\s*\(|\bopen\s*\(|\b(?:cp|rsync|scp|mv|cat|dd|tar|zip|gzip|xxd|strings|"
                        r"head|tail|less|more|duckdb|install)\b|\.backup\b|shutil\.copy|\bVACUUM\s+INTO\b|"
                        r"\bATTACH\s+DATABASE\b", re.I)


def _heredocs(text: str) -> tuple[str, list[str]]:
    """The command without its heredoc bodies — each `<<TAG` becomes `<<HEREDOC<n>` — and the bodies."""
    bodies: list[str] = []
    out: list[str] = []
    pos = 0
    while (m := _HEREDOC.search(text, pos)) is not None:
        nl = text.find("\n", m.end())
        if nl < 0:
            break
        tag, i, end = m.group(2), nl + 1, None
        while i <= len(text):
            j = text.find("\n", i)
            if (text[i:] if j < 0 else text[i:j]).strip() == tag:
                end = (i, len(text) if j < 0 else j)
                break
            if j < 0:
                break
            i = j + 1
        out.append(text[pos:m.start()] + f"<<HEREDOC{len(bodies)}" + text[m.end():nl + 1])
        bodies.append(text[nl + 1:end[0]] if end else text[nl + 1:])
        pos = end[1] if end else len(text)
    out.append(text[pos:])
    return "".join(out), bodies


def _segments(text: str) -> tuple[list[str], list[str]]:
    segs: list[str] = []
    subs: list[str] = []
    cur: list[str] = []
    i, q, n = 0, "", len(text)
    while i < n:
        c = text[i]
        if q == "'":
            cur.append(c)
            q = "" if c == "'" else q
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            cur.append(text[i:i + 2])
            i += 2
            continue
        if text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(text[j], 0)
                j += 1
            subs.append(text[i + 2:j - 1])
            cur.append(text[i:j])
            i = j
            continue
        if c == "`":
            j = text.find("`", i + 1)
            j = n if j < 0 else j
            subs.append(text[i + 1:j])
            cur.append(text[i:j + 1])
            i = j + 1
            continue
        if q == '"':
            cur.append(c)
            q = "" if c == '"' else q
            i += 1
            continue
        if c in "'\"":
            q = c
            cur.append(c)
            i += 1
            continue
        if c in ";\n|&" and not (c == "&" and (text[i - 1:i] == ">" or text[i + 1:i + 2] == ">")):
            segs.append("".join(cur))
            cur = []
            i += 2 if text[i:i + 2] in ("&&", "||") else 1
            continue
        cur.append(c)
        i += 1
    segs.append("".join(cur))
    return [x for x in segs if x.strip()], subs


def _words(seg: str) -> list[str]:
    try:
        return shlex.split(seg, posix=True)
    except ValueError:
        return seg.split()


def _program(seg: str) -> tuple[str, list[str]]:
    words = _words(seg)
    k = 0
    while k < len(words) and (words[k] in _PREFIXES or _ASSIGN.match(words[k])):
        k += 1
        if words[k - 1] in ("timeout", "nice"):
            while k < len(words) and _PREFIX_ARG.match(words[k]):
                k += 1
    prog = words[k].lower() if k < len(words) else ""
    return (prog if prog.startswith("$") else prog.rsplit("/", 1)[-1]), words[k:]


def _names_db(text: str, in_home: bool = False, names: set | frozenset = frozenset()) -> bool:
    full, short = app_db_marks()
    name = config.DB_PATH.name
    return (full in text or short in text or ("HCB_HOME" in text and name in text)
            or (in_home and re.search(r"(?<![\w/.-])(?:\./)?" + re.escape(name) + r"\b", text) is not None)
            or any(re.search(r"\$\{?" + re.escape(v) + r"\b", text) for v in names))


def _assigned(seg: str, in_home: bool, names: set) -> set:
    """The shell variables this segment sets to the database's path: `NAME=value` (alone, or before a command), `export NAME=value`, `for NAME in value`."""
    words = _words(seg)
    out = set()
    if len(words) >= 3 and words[0] == "for" and words[2] == "in":
        if any(_names_db(w, in_home, names) for w in words[3:]):
            out.add(words[1])
        return out
    for w in words[1:] if words[:1] in (["export"], ["declare"], ["local"], ["readonly"]) else words:
        m = _ASSIGN.match(w)
        if not m:
            break
        if _names_db(m.group(2), in_home, names):
            out.add(m.group(1))
    return out


def _written_file(prog: str, words: list[str]) -> str | None:
    """The file a `cat > F <<EOF` or `tee F <<EOF` writes its heredoc to."""
    if prog == "cat":
        for i, w in enumerate(words):
            if w in (">", ">>") and i + 1 < len(words):
                return words[i + 1]
            if w.startswith(">") and len(w.lstrip(">")) > 0:
                return w.lstrip(">")
    if prog == "tee":
        return next((w for w in words[1:] if not w.startswith("-") and not w.startswith("<<")), None)
    return None


def _opens(text: str, depth: int = 0) -> bool:
    if depth > 3:
        return False
    text, bodies = _heredocs(text)
    segs, subs = _segments(text)
    in_home = False
    names: set = set()
    files: dict[str, str] = {}

    def script_opens(prog: str, body: str) -> bool:
        if prog in _SHELLS:
            return _opens("".join(f"{v}={config.DB_PATH}\n" for v in sorted(names)) + body, depth + 1)
        return bool(_SCRIPTING.match(prog) and _names_db(body, in_home, names) and _DB_ACCESS.search(body))

    for seg in segs:
        prog, words = _program(seg)
        if prog == "cd":
            target = words[1] if len(words) > 1 else ""
            in_home = target.rstrip("/") in (str(config.HOME), "$HCB_HOME", "${HCB_HOME}")
            continue
        names |= _assigned(seg, in_home, names)
        heredoc = [bodies[int(x)] for x in re.findall(r"<<HEREDOC(\d+)", seg) if int(x) < len(bodies)]
        if prog in _MENTION_ONLY:
            continue
        written = _written_file(prog, words) if heredoc else None
        if written:
            files[written] = heredoc[0]
            continue
        if _names_db(seg, in_home, names) and _DB_ACCESS.search(seg):
            return True
        if any(script_opens(prog, body) for body in heredoc):
            return True
        if _RUNNERS.match(prog):
            ran = [files[w] for w in words[1:] if w in files]
            if any(script_opens(prog if prog not in ("source", ".") else "bash", body) for body in ran):
                return True
    return any(_opens(x, depth + 1) for x in subs)


def opens_app_db(text: str) -> bool:
    return _opens(text.replace("'\"'\"'", "'").replace("'\\''", "'"))


def check_robot_opened_db(b: dict, cx: Ctx) -> None:
    from . import watch
    max_eid = watch._max_event_id()
    after = int(b["meta"].get("reconcile_db_reads_eid") or 0) or watch._event_id_before(cx.now - DB_READS_WINDOW_S,
                                                                                        max_eid)
    full, short = app_db_marks()
    rows = [r for r in db.q("SELECT id, run_id, ts, substr(text, 1, 8000) text FROM events WHERE business_id=? AND "
                            "id>? AND id<=? AND kind='command' AND (instr(text, ?)>0 OR instr(text, ?)>0 OR "
                            "((instr(text, 'HCB_HOME')>0 OR instr(text, ?)>0) AND instr(text, ?)>0)) ORDER BY id",
                            (b["id"], after, max_eid, full, short, str(config.HOME), config.DB_PATH.name))
            if opens_app_db(r["text"])]
    if cx.apply and max_eid > after:
        db.merge_meta(b["id"], reconcile_db_reads_eid=max_eid)
    runs: dict[str, list[dict]] = {}
    for r in rows:
        runs.setdefault(r["run_id"] or "", []).append(r)
    for rid, evs in runs.items():
        run = db.q1("SELECT title FROM runs WHERE id=?", (rid,)) if rid else None
        who = f"the robot's run “{run['title']}” ({rid})" if run else f"run {rid}" if rid else "a robot"
        said = "; ".join(f"{_utc(e['ts'])}: {watch._scrub_clip(e['text'], 200)}" for e in evs[:DB_READS_LISTED])
        cx.add(b, "robot_opened_db", "A robot opened the app's own database",
               f"{who} ran {len(evs)} command{'s' if len(evs) > 1 else ''} opening {full} — {said}",
               "reported (nothing changed): AGENTS.md hard rule 13 forbids it — what it read is in `hcb menu list` "
               "and `hcb data versions`; tell the robot with a note if it keeps doing it", False)


def check_p34_side_count(b: dict, cx: Ctx) -> None:
    stale = orchestrator.p34_side_stale(b)
    if not stale:
        return
    ev = orchestrator.p34_side_stale_words(b, stale)
    if cx.apply:
        orchestrator.p34_side_count(b)
    cx.add(b, "p34_side_count", "P34-side failures from before a fit that succeeded still counted toward an "
           "escalation", ev[0].upper() + ev[1:], "dropped them from the count (only failures in a row count)",
           cx.apply)


RUN_HOLD_GRACE = 120


def check_run_switch(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"]:
        return
    hold = b["meta"].get("run_hold") or {}
    if flags.run_on(b):
        if not hold or cx.now - float(hold.get("at") or 0) < RUN_HOLD_GRACE:
            return
        if orchestrator.active_runs(b["id"], ("main",)) or orchestrator.deciding(b["id"]):
            return
        what = hold.get("what") or "work"
        ev = (f"RUN is on, but {what} has waited for it since {_ago(hold.get('at'), cx.now)} "
              f"(at “{prompts.STAGE_TITLES.get(hold.get('stage'), hold.get('stage'))}”) and nothing runs")
        did = flags.release(b["id"], who="The state review found RUN on with work still waiting for it") \
            if cx.apply else "continue it, as switching RUN on does"
        cx.add(b, "run_hold_left", "RUN is on, but work still waits for it", ev, did, cx.apply)
        return
    working = [r for r in orchestrator.active_runs(b["id"])
               if (r["kind"] == "main" and b["stage"] in flags.RUN_STAGES) or r.get("role") == "diagnosis"]
    if not working:
        return
    ev = (f"RUN is off, but {', '.join('“' + r['title'] + '”' for r in working)} "
          f"{'is' if len(working) == 1 else 'are'} running at “{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}”")
    if cx.apply:
        for r in working:
            codex_runner.stop(r["id"], "RUN is off (state review)")
        flags.hold(db.business(b["id"]) or b, f"“{prompts.STAGE_TITLES.get(b['stage'], b['stage'])}”")
    cx.add(b, "run_off_working", "RUN is off, but a robot works on the menu cycle", ev,
           "stopped it — the menu's work waits for RUN like the rest", cx.apply)


def check_limited(b: dict, cx: Ctx) -> None:
    if b["status"] != "limited":
        return
    why = orchestrator.limit_holds(b)
    if why:
        if orchestrator.limit_reason_stale(b, why):
            if cx.apply:
                orchestrator.hold_moved(db.business(b["id"]) or b, why, by=REVIEW)
            cx.add(b, "limited_other_limit", "Shown as held by another limit than the one that holds it",
                   f"status “limited” ({(b['status_reason'] or '')[:120]}) while this holds it: {why[:160]}",
                   "say the limit that holds it", cx.apply)
        return
    stage = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    held = ("the P34 fit allowance is not used up" if safety.fit_cap_frees_at(b["id"]) is None else
            f"the P34 fit allowance holds nothing now: its robot's run (or the decision on it) comes first (stage "
            f"“{stage}”)" if b["stage"] == "assemble" and orchestrator.main_work_pending(b) else
            f"the P34 fit allowance holds nothing now: the next automatic fit reuses the kept P34 context (stage "
            f"“{stage}”)" if orchestrator.fit_is_next(b) else
            f"the P34 fit allowance holds nothing now: no automatic fit is next (stage “{stage}”)")
    if cx.apply:
        orchestrator.release_limited(db.business(b["id"]) or b, by=REVIEW)
    cx.add(b, "limited_unbound", "Shown as at a limit, but no limit holds it any more",
           f"status “limited” ({b['status_reason'][:160]}) while the spend of the last 24 hours is under the caps and "
           f"{held}", "set it back to running", cx.apply)


def check_needs_user(b: dict, cx: Ctx) -> None:
    if b["status"] != "needs_user" or orchestrator.waited_question(b["id"]):
        return
    from . import answer_router
    ev = f"status “needs you” ({(b['status_reason'] or 'no reason given')[:160]}) and no open question"
    cats = orchestrator.LOCAL_QUESTION_CATEGORIES
    last = orchestrator.last_main(b["id"]) or {}
    run_id = last.get("id") if last.get("signal") == "blocked" else None
    answers = db.q("SELECT id, title, answer, answered_by, routed FROM tasks WHERE business_id=? AND list='question' "
                   "AND status='answered' AND answer_seen=0 AND updated_at>=? AND ((COALESCE(ref,'')='' AND "
                   f"COALESCE(category,'') NOT IN ({','.join('?' * len(cats))})) OR run_id=?) ORDER BY updated_at, id",
                   (b["id"], _waiting_since(b), *cats, run_id))
    answers = [a for a in answers if answer_router.resume_takes(a)]
    if b["started"] and not answers and _reopen_declined(b, cx, ev, cats, run_id):
        return
    if not b["started"] or not answers:
        cx.add(b, "needs_user_without_question", "Waiting for your input, but no question is open",
               ev + ("; the business was never started" if not b["started"] else
                     "; no answer of yours arrived since it began waiting"),
               "none — reported: it waits for you (press Resume, or give the robot an instruction)", False)
        return
    if cx.apply:
        plain = [a for a in answers if not answer_router.owned(a)]
        routed = [a for a in answers if answer_router.owned(a)]
        if plain:
            db.x(f"UPDATE tasks SET answer_seen=1 WHERE id IN ({','.join('?' * len(plain))})", [a["id"] for a in plain])
        for a in answers:
            if (db.business(b["id"]) or {}).get("status") != "needs_user":
                break
            if answer_router.owned(a):
                answer_router.resume_with(b, routed)
                break
            orchestrator.act_on_answer(b["id"], a["title"], a["answer"] or "", who=a.get("answered_by") or caller.MEMBER)
    cx.add(b, "needs_user_without_question", "Waiting for your input, but no question is open",
           f"{ev}; your answer to “{answers[-1]['title'][:120]}” arrived meanwhile",
           "acted on your answer (resumed the robot with it, or paused/simplified/reworked as you chose)", cx.apply)


def _reopen_declined(b: dict, cx: Ctx, ev: str, cats: tuple, run_id: str | None) -> bool:
    from . import answer_router
    q = db.q1("SELECT id, title, routed FROM tasks WHERE business_id=? AND list='question' AND status='answered' "
              "AND updated_at>=? AND json_extract(routed, '$.decision')='propose' AND "
              "json_extract(routed, '$.confirmed')=0 AND ((COALESCE(ref,'')='' AND COALESCE(category,'') NOT IN "
              f"({','.join('?' * len(cats))})) OR run_id=?) ORDER BY updated_at DESC, id DESC LIMIT 1",
              (b["id"], _waiting_since(b), *cats, run_id))
    if not q:
        return False
    p = (answer_router._routed(q).get("propose") or {})
    label = str(p.get("label") or "a change")
    label = label[:1].lower() + label[1:]
    if cx.apply:
        db.x("UPDATE tasks SET status='open', updated_at=? WHERE id=? AND status='answered'", (cx.now, q["id"]))
        events.state(b["id"], "tasks")
    cx.add(b, "needs_user_without_question", "Waiting for your input, but no question is open",
           f"{ev}; your answer to question #{q['id']} “{(q['title'] or '')[:120]}” asked to {label}, you did not "
           "confirm it, and nothing handed your words to the robot",
           ("opened that question again: answer it once more" if cx.apply else
            "open that question again for your answer"), cx.apply)
    return True


def check_outage_question(b: dict, cx: Ctx) -> None:
    if b["status"] != "needs_user" or not b["started"]:
        return
    q = orchestrator.waited_question(b["id"])
    if not q or q["title"] != orchestrator.ERROR_STUCK or q.get("created_by") != "supervisor":
        return
    runs = db.q("SELECT * FROM runs WHERE business_id=? AND kind='main' ORDER BY created_at DESC LIMIT ?",
                (b["id"], int(safety.setting("max_auto_retries")) + 1))
    streak = []
    for r in runs:
        if r["status"] != "failed" or r.get("signal"):
            break
        streak.append(r)
    if not streak or float(streak[0]["created_at"] or 0) > float(q["created_at"] or 0):
        return
    if not all(codex_runner.ended_on_outage(r) for r in streak):
        return
    newest = [l for l in (streak[0]["error"] or "").splitlines() if l.strip()]
    problem = "Waiting for you on a “technical error” that was the model provider's outage"
    ev = (f"question #{q['id']} “{q['title']}” open {_ago(q['created_at'], cx.now)}; the last {len(streak)} main "
          f"run(s) failed on the provider, the last with “{(newest[-1] if newest else '')[:160]}”")
    rec = _records(b, "outage_question", {str(q["id"])})
    if str(q["id"]) in rec:
        cx.add(b, "outage_question", problem, ev + "; the robot was already resumed once for it",
               "none — reported (answer the question, or Resume)", False)
        return
    ok, why = _robots_may_run(b, cx)
    if not ok:
        cx.add(b, "outage_question", problem, ev, f"none — robots cannot run now ({why})", False)
        return
    did = "put the question away and resume the robot where it stopped"
    applied = False
    if cx.apply:
        applied = codex_runner.claim(
            "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
            "status='open'", ("(the model provider's outage, not the robot's error — the state review resumed the "
                              "robot)", cx.now, q["id"]))
        if applied:
            rec[str(q["id"])] = {"n": 1, "at": cx.now, "run": streak[0]["id"]}
            _keep_records(b, "outage_question", rec, cx)
            events.state(b["id"], "tasks")
            orchestrator.set_status(b["id"], "running")
            went = orchestrator.continue_business(
                b["id"], who="The robot's last runs failed because the model provider was overloaded (not because of "
                             "your work), and the provider is retried now")
            did = f"put the question away and resumed the business: {went}"
    cx.add(b, "outage_question", problem, ev, did, applied)


OUTAGE_RETRY_LATE_S = 900
OUTAGE_RETRY_ENDED_S = 120


def check_outage_retry_lost(b: dict, cx: Ctx) -> None:
    side = b["meta"].get(orchestrator.UPSTREAM_SIDE)
    if not isinstance(side, dict) or not side or b["status"] in orchestrator.HELD:
        return
    busy = {r["role"] for r in orchestrator.active_runs(b["id"], ("subtask", "publish"))}
    late = [r for r, e in side.items() if isinstance(e, dict) and e.get("at")
            and cx.now - float(e["at"]) > OUTAGE_RETRY_LATE_S and (e.get("role") or r) not in busy]
    gone = [r for r, e in side.items() if not isinstance(e, dict) or (not e.get("at") and not _retry_alive(e, cx))]
    if gone:
        if cx.apply:
            with db._write_lock:
                cur = dict((db.business(b["id"]) or b)["meta"].get(orchestrator.UPSTREAM_SIDE) or {})
                for r in gone:
                    cur.pop(r, None)
                db.merge_meta(b["id"], **{orchestrator.UPSTREAM_SIDE: cur})
        cx.add(b, "outage_retry_lost", "A side robot's outage retry ended without being counted",
               "the retry of " + ", ".join(f"“{_side_label(side, r)}”" for r in gone) + " after a model provider "
               "outage ended (stopped or lost) and nothing recorded its end",
               "dropped the record — the next robot of that kind starts afresh", cx.apply)
    if not late:
        return
    problem = "A side robot's retry after a model provider outage was not started"
    ev = ", ".join(f"“{_side_label(side, r)}” due {_ago(side[r]['at'], cx.now)}" for r in late)
    ok, why = _robots_may_run(b, cx)
    if not ok:
        cx.add(b, "outage_retry_lost", problem, ev, f"none — robots cannot run now ({why})", False)
        return
    ids = orchestrator.side_retries_due(db.business(b["id"]) or b) if cx.apply else []
    cx.add(b, "outage_retry_lost", problem, ev, f"queued {len(ids)} retry run(s)" if ids else
           "queued what is still wanted (a newer robot doing that work replaced the rest)", cx.apply)


def _side_label(side: dict, key: str) -> str:
    """A side robot's outage record as the evidence names it: its task's title, else its key (the role)."""
    e = side.get(key)
    return (e.get("title") if isinstance(e, dict) else None) or key


def _retry_alive(e: dict, cx: Ctx) -> bool:
    """The retry run a side robot's outage record waits on is queued or running, or ended too recently for its end to be counted yet."""
    r = db.q1("SELECT status, ended_at FROM runs WHERE id=?", (e.get("retry") or "",))
    if not r:
        return False
    return r["status"] in ("queued", "running") or cx.now - float(r["ended_at"] or 0) < OUTAGE_RETRY_ENDED_S


def _idle_at_operate(b: dict) -> bool:
    idle = float(b["meta"].get("idle_since") or 0)
    if b["stage"] != "monitor" or not idle:
        return False
    last = orchestrator.last_main(b["id"])
    if last and last["status"] in ("queued", "running"):
        return False
    return idle >= float((last or {}).get("ended_at") or 0)


def _waits_for_next_menu(b: dict, now: float) -> bool:
    if b["stage"] in ("execute", "monitor") and float(b["next_cycle_at"] or 0) > now:
        return True
    return _idle_at_operate(b)


def _waiting_since(b: dict) -> float:
    if b["meta"].get("status_at"):
        return float(b["meta"]["status_at"])
    ev = db.q1("SELECT ts FROM events WHERE business_id=? AND kind='supervisor' AND text LIKE 'status → needs_user%' "
               "ORDER BY id DESC LIMIT 1", (b["id"],))
    return float(ev["ts"]) if ev else 0.0


def check_way_on_question_moot(b: dict, cx: Ctx) -> None:
    if b["status"] == "archived":
        return
    qs = orchestrator.way_on_questions(b["id"])
    if not qs:
        return
    meta = b["meta"] or {}
    steps = [(float(h.get("at") or 0), h["why"], h.get("to") or "") for h in (meta.get("stage_history") or [])
             if isinstance(h, dict) and h.get("why") in orchestrator.WAY_ON_ACTIONS]
    if meta.get("reworked_at"):
        steps.append((float(meta["reworked_at"]), "rework", "discover"))
    steps.sort()
    moot = [(q, step) for q in qs
            if (step := next((st for st in steps if st[0] > float(q["created_at"] or 0)), None))]
    if not moot:
        return
    waited = orchestrator.waited_question(b["id"]) if b["status"] == "needs_user" else None
    problem = "A question of how the robot goes on is still open although a Rework or Simplify started it again since"
    done, kept = [], []
    for q, (at, action, stage) in moot:
        ev = (f"question #{q['id']} “{q['title'][:120]}” asked {_utc(q['created_at'])}; the "
              f"{orchestrator.WAY_ON_ACTIONS[action]} of {_utc(at)} started the robot again at "
              f"“{prompts.STAGE_TITLES.get(stage, stage)}”")
        if waited and waited["id"] == q["id"]:
            kept.append(ev)
            continue
        if cx.apply and not codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                "status='open'", (orchestrator.way_on_words("put_away", action, stage, at=_utc(at)), cx.now, q["id"])):
            continue
        done.append(ev)
    if done:
        if cx.apply:
            events.state(b["id"], "tasks")
        cx.add(b, "way_on_question_moot", problem, "; ".join(done[:6]) + (f"; and {len(done) - 6} more"
                                                                          if len(done) > 6 else ""),
               "put the question away — that Rework or Simplify was its answer", cx.apply)
    for ev in kept:
        cx.add(b, "way_on_question_moot", problem, ev + "; the business waits on it now",
               "none — reported (answer it, or dismiss it)", False)


def check_vault_wait_over(b: dict, cx: Ctx) -> None:
    if cx.resources:
        return
    from . import vault_waits
    for f in vault_waits.review(b, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_question_while_running(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"]:
        return
    qs = _open_questions(b["id"])
    if not qs or orchestrator.active_runs(b["id"]):
        return
    last = orchestrator.last_main(b["id"])
    blocked = bool(last and last.get("signal") == "blocked")
    qs = [q for q in qs if q.get("created_by") != "agent" or blocked]
    if not qs:
        return
    ended = (db.q1("SELECT MAX(ended_at) t FROM runs WHERE business_id=? AND kind IN ('main','subtask','publish')",
                   (b["id"],)) or {}).get("t")
    if ended and cx.now - float(ended) < QUESTION_GRACE:
        return
    f = orchestrator.latest_fit(b["id"])
    if orchestrator.holds_business(f):
        return
    if float(b["meta"].get("upstream_retry_at") or 0) > cx.now:
        return
    if _waits_for_next_menu(b, cx.now):
        return
    named = orchestrator.waited_question(b["id"]) or qs[-1]
    if cx.apply:
        orchestrator.set_status(b["id"], "needs_user", f"waiting for your answer: {named['title']}")
    cx.add(b, "question_while_running", "Shown as running, but nothing runs and a question waits for you",
           f"{len(qs)} open question(s), e.g. “{named['title'][:120]}”, no robot run active, no fit running",
           "set it to “needs you”", cx.apply)


def check_stage_vs_fit(b: dict, cx: Ctx) -> None:
    if b["stage"] not in ("execute", "monitor"):
        return
    f = orchestrator.latest_fit(b["id"])
    if not orchestrator.holds_business(f):
        return
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    ev = f"stage “{title}” but P34 fit {f['id']} is still {f['status']} (submitted {_ago(f['submitted_at'], cx.now)})"
    if orchestrator.main_active(b["id"]):
        cx.add(b, "executing_while_fitting", f"Shown as “{title}” while a P34 fit is still running",
               ev + "; the robot is working right now", "none yet — checked again after its run", False)
        return
    if cx.apply:
        orchestrator.set_stage(b["id"], "fit", "reconcile: a fit is still running", fit_id=f["id"])
    cx.add(b, "executing_while_fitting", f"Shown as “{title}” while a P34 fit is still running", ev,
           "set the stage back to “P34 fit”", cx.apply)


def check_fit_diagnosis_lost(b: dict, cx: Ctx) -> None:
    if b["stage"] != "fit" or b["status"] != "running" or not b["started"] or not flags.run_on(b):
        return
    from . import menus
    if not menus.current(b["id"]) and (menus.latest(b["id"]) or {}).get("status") in ("failed", "no_trade", "expired"):
        return
    if orchestrator.refit_after_mismatch(b):
        return
    f = orchestrator.stage_fit(b)
    h = orchestrator.fit_handling(b, f) if f else None
    if not h or h["state"] not in ("lost", "idle"):
        return
    runs = h["diagnosis_runs"]
    ev = (f"P34 fit {f['id']} failed ({f['error_code'] or 'no code'}) {_ago(f['updated_at'], cx.now)}; "
          + (f"its diagnosis robot {runs[0]['id']} ended {runs[0]['status']}"
             + (f" ({runs[0]['error'][:120]})" if runs[0]["error"] else "") + " without recording a diagnosis"
             if runs else "no diagnosis robot ran")
          + "; no robot is working on the business")
    problem = "A failed fit's diagnosis was lost, and nobody works on it"
    if f["id"] in (b["meta"].get("rediagnosed") or {}):
        cx.add(b, "fit_diagnosis_lost", problem, ev + "; its diagnosis was already restarted once",
               "none — needs a decision (instruct the robot, or rework)", False)
        return
    ok, why = safety.allow("run", b)
    if ok and cx.resources:
        ok, why = False, "machine resources are exhausted"
    if not ok:
        cx.add(b, "fit_diagnosis_lost", problem, ev, f"none — robots cannot run now ({why})", False)
        return
    rid = orchestrator.rediagnose(b, f, "the state review") if cx.apply else None
    cx.add(b, "fit_diagnosis_lost", problem, ev,
           "queued its diagnosis robot again" if rid else "queue its diagnosis robot again", bool(rid))


WARMUP_WAIT_GRACE_S = 3600


def check_fit_terminal(b: dict, cx: Ctx) -> None:
    if b["stage"] != "fit" or b["status"] != "running" or not b["started"] or not flags.run_on(b):
        return
    if orchestrator.active_runs(b["id"]) or orchestrator.deciding(b["id"]):
        return
    from . import portfolio_review
    if portfolio_review.holds(b, settle=cx.apply):
        return
    from . import warmup
    rec = warmup.record(b)
    if warmup.holds(b) and cx.now <= float((rec or {}).get("until") or 0) + WARMUP_WAIT_GRACE_S:
        return
    if orchestrator.model_wait_holds(b):
        return
    from . import menus
    sf = orchestrator.stage_fit(b, with_result=False)
    cur = menus.current(b["id"]) if sf and sf.get("ended") == p34.WAITED else None
    if cur and cur["id"] == sf.get("menu_id") and (menus.expired_for_fit(cur)
                                                   or menus.too_late_to_send(b, cur, role="reuse")):
        return
    f = orchestrator.unhandled_fit(b)
    problem = "The P34 fit finished but the business never moved on"
    if not f:
        f = orchestrator.stage_fit(b)
        if not f or f["status"] not in ("done", "failed") or f.get("error_code") == "fit_canceled":
            return
        ug = portfolio_review.ungated(b)
        if ug:
            if cx.now - float(ug.get("handled_at") or 0) <= portfolio_review.ADOPT_AFTER_S:
                return
            if cx.apply:
                portfolio_review.regate(db.business(b["id"]) or b, ug)
            cx.add(b, "fit_finished_stuck", problem,
                   f"stage “P34 fit”, no robot running, and the latest fit {ug['id']} was handed on "
                   f"({_ago(ug['updated_at'], cx.now)}) but the portfolio review never saw its selection",
                   portfolio_review.WORDS["state_review_regated"], cx.apply)
            return
        h = orchestrator.fit_handling(b, f)
        if h and h["state"] in ("lost", "idle", "diagnosing", "robot"):
            return
        ev = (f"stage “P34 fit”, no robot running, and the latest fit {f['id']} is {f['status']} "
              f"({_ago(f['updated_at'], cx.now)})")
        if h and h["state"] == "diagnosed":
            run = orchestrator.blocked_diagnosis(b, f)
            if run:
                q = orchestrator.diagnosis_question(b, run, f)
                asks = (f"its question #{q['id']} “{(q['title'] or '')[:120]}” waits for your answer" if q else
                        "it asked no question")
                how = orchestrator.diagnosis_waits_for_member(db.business(b["id"]) or b, run) if cx.apply else ""
                if how or not cx.apply:
                    cx.add(b, "fit_finished_stuck", problem,
                           ev + f" — {h['text']}; its diagnosis ended needing you: {asks}",
                           "the diagnosis continues with the answer its question got meanwhile" if how == "continues"
                           else "set it to “needs you” on the diagnosis's question — your answer continues the "
                                "diagnosis", bool(how))
                    return
            cx.add(b, "fit_finished_stuck", problem, ev + f" — {h['text']}, and no new fit was submitted",
                   "none — needs a decision (instruct the robot, or rework)", False)
        elif f.get("handled_at") or b["meta"].get("reconcile_fit_handled") == f["id"]:
            cx.add(b, "fit_finished_stuck", problem, ev + " — already handed to the supervisor once",
                   "none — needs a decision (instruct the robot, or rework)", False)
        return
    h = orchestrator.fit_handling(b, f)
    if h and h["state"] in ("lost", "idle"):
        return
    ev = f"stage “P34 fit”, no robot running, and the latest fit {f['id']} is {f['status']} ({_ago(f['updated_at'], cx.now)})"
    if cx.apply and not orchestrator.hand_off_fit(db.business(b["id"]), f):
        return
    cx.add(b, "fit_finished_stuck", problem, ev, "handed the result to the supervisor, as when a fit finishes",
           cx.apply)


FIT_DEFERRED_GRACE = 600


def check_fit_deferred(b: dict, cx: Ctx) -> None:
    fid = b["meta"].get("fit_deferred")
    if not fid:
        return
    at = float(b["meta"].get("fit_deferred_at") or 0)
    if cx.now - at < FIT_DEFERRED_GRACE:
        return
    if b["status"] in orchestrator.HELD or orchestrator.main_active(b["id"]) or orchestrator.deciding(b["id"]) \
            or not flags.run_on(b) or orchestrator.instrument_stopped(b):
        return
    f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (fid, b["id"]))
    if not f or f.get("handled_at") or f["status"] not in ("done", "failed"):
        if cx.apply:
            db.merge_meta(b["id"], fit_deferred=None, fit_deferred_at=None, reconcile_fit_deferred=None)
        cx.add(b, "fit_deferred", "A fit is marked as waiting to be handed on, but nothing waits",
               f"meta.fit_deferred names fit {fid}, which is "
               + ("gone" if not f else "already handed on" if f.get("handled_at") else f"still {f['status']}"),
               "cleared the stale mark", cx.apply)
        return
    problem = "A finished P34 fit waited for the business to be free, and was never handed on"
    ev = (f"P34 fit {fid} finished {f['status']} {_ago(f['updated_at'], cx.now)} while the business was busy; "
          f"it has waited {_ago(at, cx.now)} and nothing holds the business now")
    rec = _records(b, "reconcile_fit_deferred", {fid})
    if fid in rec:
        cx.add(b, "fit_deferred", problem, ev + "; the state review already handed it on once",
               "none — reported (Resume, or give the robot an instruction)", False)
        return
    done = False
    if cx.apply:
        rec[fid] = {"n": 1, "at": cx.now}
        _keep_records(b, "reconcile_fit_deferred", rec, cx)
        done = orchestrator.hand_off_fit(db.business(b["id"]) or b, f)
        if not done:
            return
    cx.add(b, "fit_deferred", problem, ev, "handed the result to the supervisor, as when a fit finishes", done)


def check_fit_not_submitted(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"] or not flags.run_on(b):
        return
    if orchestrator._fit_lock(b["id"]).locked():
        return
    w = orchestrator.fit_wait(b)
    if not w or orchestrator.active_runs(b["id"]) or orchestrator.stage_fit(b):
        return
    since = f"entered {_ago(w['since'], cx.now)}" if w["since"] else "(no record of when it was entered)"
    ev = (f"stage “P34 fit” {since}, but no fit was submitted for it"
          + (f"; {w['failures']} attempt(s) failed, the last: {w['error']}" if w["error"] and w["failures"] else
             f"; it waits: {w['error']}" if w["error"] else ""))
    problem = "At “P34 fit”, but this step's fit was never submitted"
    wait = float(w["retry_at"] or 0) - cx.now
    if wait > 0:
        cx.add(b, "fit_not_submitted", problem, ev, f"none — submitted again automatically in {max(1, round(wait / 60))} "
               "min", False)
        return
    if cx.apply:
        orchestrator.submit_fit_background(db.business(b["id"]))
    cx.add(b, "fit_not_submitted", problem, ev, "submitted this step's fit to P34", cx.apply)


WAITING_AT_FIT_GRACE = 120


def check_waiting_at_fit(b: dict, cx: Ctx) -> None:
    if not orchestrator.waits_at_fit(b):
        return
    since = float((b.get("meta") or {}).get("status_at") or 0)
    if since and cx.now - since < WAITING_AT_FIT_GRACE:
        return
    from . import menus
    to = prompts.STAGE_TITLES["monitor" if menus.operating(b) else "assemble"]
    f = orchestrator.latest_fit(b["id"], with_result=False)
    ev = ("stage “P34 fit”, waiting for data" + (f" since {_ago(since, cx.now)}" if since else "")
          + (f"; its last fit {f['id'][:8]} is {f['status']}" if f else "; no fit was sent"))
    done = bool(cx.apply and orchestrator.park_waiting(b))
    cx.add(b, "waiting_at_fit", "Shown at “P34 fit” while it waits for data and no fit runs or is due", ev,
           f"moved it to “{to}” — its retry assembles a new menu from there", done)


def check_handoff_lost(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"]:
        return
    last = orchestrator.last_main(b["id"])
    if not last or last["status"] != "stopped" or (last.get("error") or "") not in orchestrator.HANDOFF_ERRORS:
        return
    if last["stage"] != b["stage"]:
        return
    if float(last["ended_at"] or 0) > cx.now - HANDOFF_GRACE:
        return
    rec = _records(b, "handoff_lost", {last["id"]})
    problem = "A robot's conversation was handed over, but no fresh conversation continued it"
    ev = (f"its main run “{last['title']}” ({last['id']}) was stopped {_ago(last['ended_at'], cx.now)} because its "
          "conversation grew too long, and no main run has started since")
    if last["id"] in rec:
        cx.add(b, "handoff_lost", problem, ev + "; its continuation was already queued once",
               "none — reported (instruct the robot, or Resume)", False)
        return
    ok, why = _robots_may_run(b, cx)
    if not ok:
        cx.add(b, "handoff_lost", problem, ev, f"none — robots cannot run now ({why})", False)
        return
    rid = None
    if cx.apply:
        rid = orchestrator.hand_off(b, last, orchestrator.handoff_due(last) or "", stop=False)
        if rid:
            rec[last["id"]] = {"n": 1, "at": cx.now, "run": rid}
            _keep_records(b, "handoff_lost", rec, cx)
    cx.add(b, "handoff_lost", problem, ev,
           "queued its continuation in a fresh conversation (from research/HANDOFF.md)" if rid
           else "queue its continuation in a fresh conversation", bool(rid))


def check_running_idle(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"] or b["stage"] == "fit":
        return
    if orchestrator.active_runs(b["id"]):
        return
    if b["stage"] == "assemble" and (b["meta"].get("senior_prefit") or {}).get("state") in ("reviewing", "feedback"):
        return
    from . import applicability
    if b["stage"] == "assemble" and applicability.held(b):
        return
    if b["stage"] == "assemble" and (b["meta"].get("risk_step_waits") or b["meta"].get("risk_assess")):
        from . import risk_step
        if b["meta"].get("risk_step_waits") or risk_step.assessing(b):
            return
    f = orchestrator.latest_fit(b["id"])
    if orchestrator.holds_business(f):
        return
    if float(b["meta"].get("upstream_retry_at") or 0) > cx.now:
        return
    if _waits_for_next_menu(b, cx.now) and not b["meta"].get("decision_pending"):
        return
    if flags.holding(b):
        return
    idle = cx.now - orchestrator.last_activity(b)
    if idle < IDLE_MINUTES * 60:
        return
    title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    ev = (f"status “running” at “{title}”, but no robot run is active, no P34 fit runs and nothing is scheduled — "
          f"nothing happened for {int(min(idle, 99 * 86400) // 60)} min"
          + ("; a decision on its last run is still pending" if b["meta"].get("decision_pending") else ""))
    did = "continue it as Resume would"
    if cx.apply:
        did = orchestrator.continue_business(b["id"], who="The state review found this business idle")
    cx.add(b, "running_idle", "Shown as running, but nothing has happened for a long time", ev, did, cx.apply)


def _discard(b: dict, t: dict, why: str) -> bool:
    from . import portfolio
    now = time.time()
    if not portfolio.move(t["id"], ("proposed", "cart_ready"), "cancelled",
                          note=(t["note"] + "\n" if t["note"] else "") + f"reconcile: {why}",
                          meta_merge={"discarded_at": now, "discarded_by": "reconcile"}):
        return False
    portfolio._moved(b, t["id"], "cancelled")
    for panel in ("trades", "portfolios", "menus"):
        events.state(b["id"], panel)
    return True


def check_carts(b: dict, cx: Ctx) -> None:
    for t in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready')", (b["id"],)):
        if (t["created_at"] or 0) > cx.now - 300:
            continue
        lines = db.jload(t["lines"], [])
        empty = not isinstance(lines, list) or not lines
        if not empty and not (t["status"] == "cart_ready" and not (t["cart_url"] or t["checkout_url"])):
            continue
        if cx.apply and not _discard(b, t, "empty cart"):
            continue
        cx.add(b, "empty_cart", "An empty cart is shown as ready for you",
               f"trade #{t['id']} “{t['title']}” is {'marked cart-ready' if t['status'] == 'cart_ready' else 'proposed'} "
               + ("with no lines" if empty else "but has no cart or checkout link"),
               "cancelled it (note: “reconcile: empty cart”)", cx.apply)


def check_positions(b: dict, cx: Ctx) -> None:
    """An open position more than a day past its settlement: a trade monitor checks it."""
    rows = db.q("SELECT * FROM positions WHERE business_id=? AND status='open' AND settles_at IS NOT NULL "
                "AND settles_at!=''", (b["id"],))
    asked = dict(b["meta"].get("reconcile_position_checks") or {})
    problem = "A position is past its settlement date and still open"
    for p in rows:
        ts = parse_time(p["settles_at"])
        if ts is None or ts > cx.now - 86400:
            continue
        ev = f"position {p['id']} was due to settle {_ago(ts, cx.now)} ({p['settles_at']}) and is still open"
        if cx.now - float(asked.get(p["id"], 0)) < 86400:
            cx.add(b, "overdue_position", problem, ev + "; a trade monitor was asked within the last 24 h",
                   "none — waiting for that robot", False)
            continue
        ok, why = _robots_may_run(b, cx)
        if not ok:
            cx.add(b, "overdue_position", problem, ev, f"none — robots cannot run now ({why})", False)
            continue
        rid = None
        if cx.apply:
            rid = orchestrator.queue_subtask(b, "trade_monitor", f"Overdue position {p['id']}", prompts.action_prompt(
                f"Position `{p['id']}`{' (' + p['market_ref'] + ')' if p['market_ref'] else ''} was due to settle at "
                f"{p['settles_at']} and is still open in the app. Check its real status on the market and update it "
                "with `hcb position upsert` (settled with the realized P&L, or the corrected settlement time). Never "
                "invent numbers: if the market does not tell, say so with `hcb blocked --reason need_user`.", None))
            if rid:
                asked[p["id"]] = cx.now
                db.merge_meta(b["id"], reconcile_position_checks=asked)
        cx.add(b, "overdue_position", problem, ev,
               "asked a trade-monitor robot to check it on the market" if rid
               else "none — a trade monitor is already running" if cx.apply
               else "ask a trade-monitor robot to check it", bool(rid))



def check_menu_orphaned(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"]:
        return
    from . import attempts, menus
    m = menus.current(b["id"])
    f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (m["fit_id"], b["id"])) \
        if m and m["status"] == "fitting" and m.get("fit_id") else None
    rec = _records(b, "reconcile_menu_checks",
                   {m["id"], f"{m['id']}:assemble", f"{m['id']}:{f['id']}" if f else ""} if m else set())
    problem = "An open menu is stuck: nothing moves it"
    if m and m["status"] == "assembling" and b["stage"] in SETUP_STAGES + ("execute", "monitor") \
            and not orchestrator.active_runs(b["id"]) and cx.now - float(m["updated_at"] or 0) >= ORPHAN_GRACE:
        title = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
        ev = (f"menu #{m['seq']} is shown as being assembled ({m['phase']}) since {_ago(m['created_at'], cx.now)}, "
              f"but the business is at “{title}” and no robot runs")
        setup = b["stage"] in SETUP_STAGES
        if m["id"] in rec:
            cx.add(b, "menu_orphaned", problem,
                   ev + f"; it was closed once already ({_ago(rec[m['id']].get('at'), cx.now)})",
                   "none — needs a decision (assemble a new menu, or start the business over)", False)
        else:
            done = cx.apply and menus.move(m["id"], ("assembling",), "superseded" if setup else "failed",
                                           **({"note": f"the business went back to {title}"} if setup else
                                              {"error": f"assembly stopped: the business is at {title} and no robot "
                                                        "was assembling it"}))
            if done:
                rec[m["id"]] = {"n": 1, "at": cx.now}
            if done or not cx.apply:
                fix = ((f"closed it as replaced — the business went back to “{title}”" if done else
                        f"close it as replaced — the business went back to “{title}”") if setup else
                       "marked it failed (“assembly stopped”); a new menu starts over" if done else
                       "mark it failed (“assembly stopped”)")
                cx.add(b, "menu_orphaned", problem, ev, fix, bool(done))
    elif m and m["status"] == "assembling" and b["stage"] == "fit" and not orchestrator.active_runs(b["id"]) \
            and not orchestrator.deciding(b["id"]) and not orchestrator.holds_business(orchestrator.latest_fit(b["id"])) \
            and cx.now - float(m["updated_at"] or 0) >= ORPHAN_GRACE:
        key = f"{m['id']}:assemble"
        why = m.get("note") or ""
        ev = (f"menu #{m['seq']} was stepped back to being assembled {_ago(m['updated_at'], cx.now)}"
              + (f" ({why[:160]})" if why else "") + ", but the business is still at “P34 fit”, no robot runs and "
              "no P34 fit runs — nothing assembles it")
        ok, why_not = _robots_may_run(b, cx)
        if key in rec:
            cx.add(b, "menu_orphaned", problem, ev + f"; its assembly was restarted once already "
                   f"({_ago(rec[key].get('at'), cx.now)})",
                   "none — needs a decision (assemble a new menu, fit it as it is, or pause)", False)
        elif not ok:
            cx.add(b, "menu_orphaned", problem, ev, f"none — robots cannot run now ({why_not})", False)
        else:
            if cx.apply:
                orchestrator.set_stage(b["id"], "assemble", f"reconcile: menu #{m['seq']} was stepped back and "
                                                            "nothing assembled it")
                orchestrator.start_stage(db.business(b["id"]))
                rec[key] = {"n": 1, "at": cx.now}
            cx.add(b, "menu_orphaned", problem, ev,
                   "restarted its assembly (back to “First menu”, the robot rebuilds it)" if cx.apply else
                   "restart its assembly (back to “First menu”)", cx.apply)
    elif f and f["status"] in ("done", "failed") and f.get("handled_at") \
            and cx.now - float(f["handled_at"]) >= ORPHAN_GRACE:
        key = f"{m['id']}:{f['id']}"
        ev = (f"menu #{m['seq']} is shown at “P34 fit”, but its fit {f['id']} "
              + (f"was {attempts.cancel_words(f)}" if f.get("error_code") == "fit_canceled" else
                 f"ended ({f['status']})")
              + f" {_ago(f['updated_at'], cx.now)} and nothing applied the result to the menu")
        if key in rec:
            cx.add(b, "menu_orphaned", problem, ev + "; its result was applied once already",
                   "none — needs a decision (fit this menu again, or assemble a new one)", False)
        else:
            now_m = None
            if cx.apply:
                try:
                    attempts.on_fit_terminal(b, f)
                    menus.on_fit_terminal(b, f)
                except Exception as e:
                    events.emit("error", f"reconcile: applying fit {f['id']} to menu #{m['seq']} failed: {e}",
                                business_id=b["id"])
                now_m = menus.get(m["id"]) or m
                if now_m["status"] == "fitting" and menus.move(m["id"], ("fitting",), "ready",
                                                               note=f"fit {f['id']} ended — ready for another fit"):
                    now_m = menus.get(m["id"]) or now_m
                if now_m["status"] != "fitting":
                    rec[key] = {"n": 1, "at": cx.now}
                else:
                    now_m = None
            if now_m or not cx.apply:
                cx.add(b, "menu_orphaned", problem, ev,
                       f"applied the result as when a fit ends: {menus.view(now_m)['label']}" if now_m else
                       "apply the result as when a fit ends", bool(now_m))
    _keep_records(b, "reconcile_menu_checks", rec, cx)


KEPT_REPORT_S = 6 * 3600
KEPT_RECORD_GRACE_S = 120


def _skipped_since(b: dict, since: float) -> int:
    log = b["meta"].get("schedule_log")
    if not isinstance(log, list):
        return 0
    return sum(1 for e in log if isinstance(e, dict) and e.get("action") == "skipped"
               and isinstance(e.get("at"), (int, float)) and float(e["at"]) >= since)


def kept_past_expiry(b: dict, now: float) -> dict | None:
    from . import menus
    m = menus.current(b["id"])
    f = menus.kept_live(b, m, now) if m else None
    if not f:
        return None
    fr = db.q1("SELECT id, status, submitted_at FROM fits WHERE id=?", (f["id"],)) or f
    until, why = menus.hold_limit(b, m, fr)
    return {"menu_id": m["id"], "seq": m["seq"], "fit_id": f["id"], "fit_status": f["status"],
            "expired_at": float(m["expires_at"]), "expired_ago_s": int(now - float(m["expires_at"])),
            "skipped_runs": _skipped_since(b, float(m["expires_at"])), "kept_by": menus._kept_by(m),
            "recorded": (m["meta"].get("kept_past_expiry") or {}).get("fit_id") == f["id"],
            "hold_ends_at": until, "hold_why": why, "outlived": now >= until,
            "warmup": menus.keep_mode(b, m) == "warmup"}


def check_menu_kept_past_expiry(b: dict, cx: Ctx) -> None:
    from . import cleanup, menus
    k = kept_past_expiry(b, cx.now)
    if not k:
        return
    ev = (f"menu #{k['seq']} expired {_ago(k['expired_at'], cx.now)} ({_utc(k['expired_at'])}) while P34 was still "
          f"fitting it — fit {k['fit_id']} is still {k['fit_status']}, kept running by {k['kept_by']}")
    if k["outlived"]:
        m = menus.get(k["menu_id"])
        done = menus.end_kept_hold(b, m, cx.now) if cx.apply and m else None
        if done and done[0] == "stopped":
            cx.add(b, "menu_kept_past_expiry", "A warm-up fit outlived its cap", ev + f"; {k['hold_why']}",
                   "stopped it (P34 completes the cache; a fresh menu is assembled on it, or the business waits for "
                   "it)", True)
            return
        if done:
            db.notify(b["id"], "warn", f"“{b['name']}”: fit {k['fit_id']}, kept past menu #{k['seq']}'s expiry, held "
                                       f"the business past its hold ({k['hold_why']}) — the state review "
                                       + ("cancelled it (P34 had not started it)." if done[0] == "cancelled" else
                                          "released it: it finishes at P34, its result is recorded, never traded, and "
                                          "the next menu opens on time."))
        cx.add(b, "menu_kept_past_expiry", "A kept fit outlived its hold and still held the business",
               ev + f"; {k['hold_why']}",
               ("cancelled it (P34 had not started it) and told you" if done and done[0] == "cancelled" else
                "released it (it finishes at P34; the next menu opens on time) and told you" if done else
                "end its hold: cancel it if P34 has not started it, else release it"), bool(done))
        return
    if not k["recorded"] and cx.now - k["expired_at"] >= cleanup.TICK_EVERY_S + KEPT_RECORD_GRACE_S:
        m, f = menus.get(k["menu_id"]), {"id": k["fit_id"]}
        done = cx.apply and m is not None and menus.keep_past_expiry(b, m, f, cx.now)
        if done or not cx.apply:
            cx.add(b, "menu_kept_past_expiry", "A fit kept past its menu's expiry was never recorded",
                   ev + "; nothing recorded it as kept or told you",
                   "recorded it as kept and told you" if done else "record it as kept and tell you", bool(done))
    if cx.now - k["expired_at"] >= KEPT_REPORT_S and not k.get("warmup"):
        n = k["skipped_runs"]
        m = menus.get(k["menu_id"]) or {}
        if cx.apply and (m.get("meta") or {}).get("kept_attention") != k["fit_id"]:
            menus._patch_meta(k["menu_id"], {"kept_attention": k["fit_id"]})
            db.notify(b["id"], "warn", f"“{b['name']}”: fit {k['fit_id']}, kept past menu #{k['seq']}'s expiry, has "
                                       f"run {_ago(k['expired_at'], cx.now).replace(' ago', '')} past it; {n} scheduled "
                                       f"menu{'s were' if n != 1 else ' was'} skipped meanwhile. It holds the business "
                                       f"until {_utc(k['hold_ends_at'])} at most — cancel it in the P34 fit panel to "
                                       "have a menu sooner.")
        cx.add(b, "menu_kept_past_expiry", "A P34 fit kept past its menu's expiry has run for hours",
               ev + f"; {n} scheduled menu{'s were' if n != 1 else ' was'} skipped since the expiry; it holds the "
               f"business until {_utc(k['hold_ends_at'])} at most",
               "none — needs a decision (cancel the fit in the P34 fit panel, or keep waiting)", False)


def check_portfolio_unmonitored(b: dict, cx: Ctx) -> None:
    from . import ledger, portfolio
    bid = b["id"]
    rows = db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('committed','open') ORDER BY id", (bid,))
    rec = _records(b, "reconcile_portfolio_checks", {str(t["id"]) for t in rows})
    last = db.q1("SELECT status, ended_at, summary, signal_reason FROM runs WHERE business_id=? AND "
                 "(role='portfolio_monitor' OR role LIKE 'portfolio_monitor:%') ORDER BY created_at DESC LIMIT 1",
                 (bid,)) if rows else None
    if not rows or (last and (last["status"] in ("queued", "running")
                              or cx.now - float(last["ended_at"] or 0) < QUESTION_GRACE)):
        _keep_records(b, "reconcile_portfolio_checks", rec, cx)
        return
    problem = "A placed portfolio is not monitored"
    queue: list[tuple[dict, str, int]] = []
    ask: list[tuple[dict, str, int]] = []
    for t in rows:
        mode, since = t["monitor_mode"] or "", float(t["committed_at"] or t["created_at"] or 0)
        if mode in ("manual", "asking") or cx.now - since < MONITOR_GRACE:
            continue
        if mode == "auto":
            c = portfolio.conflict(t)
            if not c or c.get("kind") != "unverified":
                continue
            mon = db.q1("SELECT last_at, status FROM monitors WHERE business_id=? AND name=?",
                        (bid, t["monitor_name"] or ""))
            if mon and mon["status"] != "active":
                cx.add(b, "portfolio_unmonitored", problem,
                       f"portfolio #{t['id']} ({portfolio.status_label(t)}) was placed {_ago(since, cx.now)}; its "
                       f"monitor {t['monitor_name']} is {mon['status']} and never reported it",
                       "none — resume that monitor, or report the portfolio yourself", False)
                continue
            if mon and float(mon["last_at"] or 0) <= since:
                continue
            why = f"its monitor {t['monitor_name']} " + ("ran since but never reported it" if mon else
                                                          "is no longer registered")
        else:
            if db.q1("SELECT 1 FROM positions WHERE trade_id=? LIMIT 1", (t["id"],)):
                continue
            if ledger.old_order(t, False, cx.now):
                cx.add(b, "portfolio_unmonitored", problem,
                       f"portfolio #{t['id']} ({portfolio.status_label(t)}) was placed {_ago(since, cx.now)} and "
                       "nothing ever reported it — an old order",
                       "none — report what happened on the Portfolios tab, or release its items on the Positions tab",
                       False)
                continue
            why = "its monitoring was never set up" if not mode else \
                "the robot that sets up its monitoring ended without it"
        ev = f"portfolio #{t['id']} ({portfolio.status_label(t)}) was placed {_ago(since, cx.now)}; {why}"
        r = rec.get(str(t["id"])) or {}
        n = int(r.get("n") or 0)
        if r.get("asked_at") and cx.now - float(r["asked_at"]) < ASK_AGAIN_S:
            cx.add(b, "portfolio_unmonitored", problem, ev + f"; robots tried {n} times and you were asked "
                   f"{_ago(r['asked_at'], cx.now)}", "none — waiting for your answer (or report it yourself)", False)
        elif r.get("at") and cx.now - float(r["at"]) < RETRY_GAP:
            cx.add(b, "portfolio_unmonitored", problem, ev + f"; a positions-monitor robot was asked "
                   f"{_ago(r['at'], cx.now)}", "none — waiting for that robot", False)
        elif n < MONITOR_RETRIES:
            queue.append((t, ev, n))
        else:
            ask.append((t, ev, n))
    if queue:
        ok, why = _robots_may_run(b, cx)
        rid = None
        if ok and cx.apply:
            rid, why = portfolio.queue_monitor(b, [t["id"] for t, _, _ in queue])
            ok = not why
            if rid:
                for t, _, n in queue:
                    rec[str(t["id"])] = {**(rec.get(str(t["id"])) or {}), "n": n + 1, "at": cx.now}
                    db.x("UPDATE trades SET monitor_mode='setting_up', monitor_note=? WHERE id=? AND monitor_mode=''",
                         ("the state review asked a robot to set up its monitoring", t["id"]))
                events.state(bid, "portfolios")
        for t, ev, n in queue:
            cx.add(b, "portfolio_unmonitored", problem, ev,
                   f"none — robots cannot run now ({why})" if not ok else
                   f"asked a positions-monitor robot to set it up (attempt {n + 1} of {MONITOR_RETRIES})" if rid else
                   "none — a positions-monitor robot is already at work" if cx.apply else
                   "ask a positions-monitor robot to set it up", bool(rid))
    for t, ev, n in ask:
        tid = t["id"]
        if cx.apply:
            if not _open_ref_question(bid, f"portfolio:{tid}"):
                said = ((last or {}).get("summary") or (last or {}).get("signal_reason") or "").strip()
                orchestrator.ask(bid, f"How can the robot see the positions of portfolio #{tid}?",
                                 body=f"Robots tried {n} times to make the business's positions monitor report "
                                      f"portfolio #{tid}, and nothing reports it yet."
                                      + (f" The robot's last words: “{said[:300]}”" if said else "")
                                      + "\n\n" + portfolio.ASK_TAIL,
                                 options=list(portfolio.ASK_OPTIONS), category="monitoring", ref=f"portfolio:{tid}")
                db.notify(bid, "warn", f"“{b['name']}”: nothing reports portfolio #{tid} at the market — the robot "
                                       "needs your help to see its positions.")
            db.x("UPDATE trades SET monitor_mode='asking', monitor_note=? WHERE id=? AND business_id=? "
                 "AND monitor_mode=?", ("the state review asked you how to see its positions", tid, bid,
                                         t["monitor_mode"] or ""))
            rec[str(tid)] = {**(rec.get(str(tid)) or {}), "n": n, "asked_at": cx.now}
            events.state(bid, "portfolios")
        cx.add(b, "portfolio_unmonitored", problem, ev + f"; robots tried {n} times",
               "asked you how to see its positions (answer, or report it yourself)", cx.apply)
    _keep_records(b, "reconcile_portfolio_checks", rec, cx)


def check_portfolio_cancel_stuck(b: dict, cx: Ctx) -> None:
    from . import portfolio
    bid = b["id"]
    rows = db.q("SELECT * FROM trades WHERE business_id=? AND status='cancel_requested' ORDER BY id", (bid,))
    rec = _records(b, "reconcile_cancel_checks", {str(t["id"]) for t in rows})
    roles = {r["role"] for r in orchestrator.active_runs(bid, ("subtask",))} if rows else set()
    problem = "A cancellation you asked for has no outcome"
    for t in rows:
        tid, since = t["id"], float(t["revert_requested_at"] or t["updated_at"] or 0)
        if cx.now - since < CANCEL_STUCK_S or f"portfolio_cancel:{tid}" in roles:
            continue
        r = rec.get(str(tid)) or {}
        ev = f"portfolio #{tid} has been “being cancelled” since {_ago(since, cx.now)} and no robot works on it"
        q = _open_ref_question(bid, f"portfolio:{tid}")
        if q:
            cx.add(b, "portfolio_cancel_stuck", problem, ev + f"; your answer to “{q['title'][:120]}” is awaited",
                   "none — waiting for your answer", False)
            continue
        if not r.get("n"):
            ok, why = _robots_may_run(b, cx)
            if ok:
                rid = orchestrator.queue_subtask(b, f"portfolio_cancel:{tid}", f"Cancel portfolio #{tid}",
                                                 portfolio.cancel_prompt(b, t)) if cx.apply else None
                if rid:
                    rec[str(tid)] = {"n": 1, "at": cx.now}
                what = "cancel it through the market's own flow" if b["autopilot"] else "write the steps to cancel it"
                cx.add(b, "portfolio_cancel_stuck", problem, ev,
                       f"asked a robot again to {what}" if rid else
                       "none — a robot is already on it" if cx.apply else f"ask a robot again to {what}", bool(rid))
                continue
            ev += f"; robots cannot run now ({why})"
        elif cx.now - float(r.get("at") or 0) < CANCEL_STUCK_S:
            cx.add(b, "portfolio_cancel_stuck", problem, ev + f"; a robot was asked again {_ago(r.get('at'), cx.now)}",
                   "none — waiting for that robot's outcome", False)
            continue
        if r.get("asked_at") and cx.now - float(r["asked_at"]) < ASK_AGAIN_S:
            cx.add(b, "portfolio_cancel_stuck", problem, ev + f"; you were asked {_ago(r['asked_at'], cx.now)}",
                   "none — waiting for your answer", False)
            continue
        if cx.apply:
            orchestrator.ask(bid, f"Was portfolio #{tid} cancelled at the market?",
                             body=f"You asked for portfolio #{tid} to be cancelled {_ago(since, cx.now)}, and no robot "
                                  "reported the outcome. If it is cancelled at the market, press “It is cancelled”; if "
                                  "it could not be cancelled, press “It could not be cancelled” — it then counts as "
                                  "placed again and stays monitored.",
                             options=list(portfolio.CANCEL_ANSWERS), category="monitoring", ref=f"portfolio:{tid}")
            db.notify(bid, "warn", f"“{b['name']}”: was portfolio #{tid} cancelled at the market? Nobody reported it.")
            rec[str(tid)] = {**r, "asked_at": cx.now}
            events.state(bid, "portfolios")
        cx.add(b, "portfolio_cancel_stuck", problem, ev, "asked you whether it was cancelled", cx.apply)
    _keep_records(b, "reconcile_cancel_checks", rec, cx)


def check_portfolio_contradiction(b: dict, cx: Ctx) -> None:
    from . import portfolio
    marks = ",".join("?" for _ in portfolio.NOT_PLACED)
    rows = db.q(f"SELECT t.* FROM trades t WHERE t.business_id=? AND t.status IN ({marks}) AND EXISTS (SELECT 1 FROM "
                "positions p WHERE p.trade_id=t.id AND p.status IN ('open','pending','stale') AND p.gone_at IS NULL) "
                "ORDER BY t.id", (b["id"], *portfolio.NOT_PLACED))
    problem = "The market shows a position of a portfolio marked not placed"
    for t in rows:
        c = portfolio.conflict(t)
        if not c or c.get("kind") != "not_placed":
            continue
        ids = sorted(str(x) for x in c.get("position_ids") or [])
        seen = (db.jload(t["meta"], {}) or {}).get("conflict_seen")
        ev = f"portfolio #{t['id']}: {c['label']}"
        if isinstance(seen, dict) and sorted(map(str, seen.get("positions") or [])) == ids:
            cx.add(b, "portfolio_contradiction", problem, ev + f"; you were told {_ago(seen.get('at'), cx.now)}",
                   "none — waiting for you to say which is right (on the Portfolios tab)", False)
            continue
        if cx.apply:
            _trade_meta(t["id"], "conflict_seen", {"at": cx.now, "positions": ids})
            from . import member_asks
            asked = member_asks._guard("a portfolio", member_asks.placed_asked, t, bid=b["id"])
            member_asks._guard("a portfolio", member_asks.portfolios, b, bell=False, bid=b["id"])
            if not asked:
                db.notify(b["id"], "warn", f"“{b['name']}”: {c['label']} {c['text']}",
                          task_id=member_asks._guard("a portfolio", member_asks.paid_question, t, bid=b["id"]))
            events.state(b["id"], "portfolios")
        cx.add(b, "portfolio_contradiction", problem, ev,
               "told you (a warning); its status stays as it is until you say which is right", cx.apply)


def check_held_key_in_cart(b: dict, cx: Ctx) -> None:
    from . import ledger
    rows = db.q("SELECT id, status, lines, meta FROM trades WHERE business_id=? AND status IN "
                "('proposed','cart_ready') ORDER BY id", (b["id"],))
    held = ledger.held(b) if rows else {}
    problem = "A cart ready for you contains items you already hold"
    from . import portfolio, sizing
    for t in rows if held else []:
        trade = portfolio._parse(t)
        keys = set(sizing.selection_keys(trade))
        elsewhere = portfolio._held_elsewhere(trade, {k: held[k] for k in keys if k in held}, b)
        hits = sorted(elsewhere)
        if not hits:
            continue
        what = "; ".join(f"“{k}” — {held[k].get('label') or 'held'}" for k in hits[:5]) \
            + (" …" if len(hits) > 5 else "")
        ev = (f"portfolio #{t['id']} ({'cart ready' if t['status'] == 'cart_ready' else 'proposed'}) has "
              f"{len(hits)} line(s) whose item is held now: {what}")
        seen = (db.jload(t["meta"], {}) or {}).get("held_seen")
        if isinstance(seen, list) and sorted(map(str, seen)) == hits:
            cx.add(b, "held_key_in_cart", problem, ev + "; already noted on the portfolio",
                   "none — leave those items out when you place it", False)
            continue
        if cx.apply:
            note = (f"reconcile: {len(hits)} item(s) of this cart are held now — leave them out when you place it: "
                    + ", ".join(hits[:20]) + (" …" if len(hits) > 20 else ""))
            db.x("UPDATE trades SET note=CASE WHEN COALESCE(note,'')='' THEN ? ELSE note || char(10) || ? END "
                 "WHERE id=? AND status IN ('proposed','cart_ready')", (note, note, t["id"]))
            _trade_meta(t["id"], "held_seen", hits)
            for panel in ("portfolios", "trades"):
                events.state(b["id"], panel)
        cx.add(b, "held_key_in_cart", problem, ev, "noted it on the portfolio (its lines are left as they are)",
               cx.apply)


def check_portfolio_unreported_lines(b: dict, cx: Ctx) -> None:
    from . import cleanup, portfolio
    days = float(cleanup.setting("order_hold_days"))
    rows = db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('committed','open','cancel_requested') AND "
                "committed_at<? ORDER BY id", (b["id"], cx.now - days * 86400))
    problem = "A placed portfolio never settles: some of its lines were never reported"
    for t in rows:
        pos = db.q("SELECT id, key, status, gone_at, source, detail FROM positions WHERE trade_id=?", (t["id"],))
        if not pos or any(p["status"] in portfolio.POS_LIVE and not p["gone_at"] for p in pos):
            continue
        if portfolio._keyless(pos):
            continue
        left = portfolio._unreported(portfolio._parse(t), pos)
        if not left:
            continue
        tid, keys = t["id"], ", ".join(f"“{k}”" for k in left[:8]) + (" …" if len(left) > 8 else "")
        ev = (f"portfolio #{tid} was placed {_ago(t['committed_at'], cx.now)}; every position reported for it is "
              f"closed, but {len(left)} placed line(s) were never reported: {keys}")
        seen = (db.jload(t["meta"], {}) or {}).get("unreported_seen")
        if isinstance(seen, list) and sorted(map(str, seen)) == sorted(left):
            cx.add(b, "portfolio_unreported_lines", problem, ev + "; a checklist item asks you already",
                   "none — waiting for those lines to be reported", False)
            continue
        if cx.apply:
            db.insert("tasks", {"business_id": b["id"], "list": "checklist", "category": "execution", "owner": "user",
                                "status": "open", "created_by": "reconcile", "ref": f"portfolio:{tid}",
                                "title": f"Portfolio #{tid}: were {len(left)} of its lines ever filled?",
                                "body": f"Portfolio #{tid} was placed {_utc(t['committed_at'])}. Every position "
                                        f"reported for it is closed, but these lines never appeared in any report: "
                                        f"{keys}. Until they are reported the portfolio stays live and their items "
                                        "stay out of new carts. Check at the market, then press “Report what "
                                        "happened” on the Portfolios tab (Not filled / Sold or closed) — or Release "
                                        "the items on the Positions tab if you no longer hold them.",
                                "created_at": cx.now, "updated_at": cx.now})
            _trade_meta(tid, "unreported_seen", sorted(left))
            for panel in ("tasks", "checklist", "portfolios"):
                events.state(b["id"], panel)
        cx.add(b, "portfolio_unreported_lines", problem, ev, "added a checklist item asking you to report those lines",
               cx.apply)


def check_portfolio_keyless_positions(b: dict, cx: Ctx) -> None:
    from . import portfolio
    rows = db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('committed','open','cancel_requested') "
                "ORDER BY id", (b["id"],))
    problem = "A placed portfolio cannot settle: its positions do not say which lines they were"
    for t in rows:
        pos = db.q("SELECT id, key, status, gone_at, source, detail FROM positions WHERE trade_id=?", (t["id"],))
        if not pos or any(p["status"] in portfolio.POS_LIVE and not p["gone_at"] for p in pos):
            continue
        keyless = portfolio._keyless(pos)
        tp = portfolio._parse(t)
        left = portfolio._unreported(tp, pos) if keyless else []
        if not left:
            continue
        tid, many = t["id"], len(keyless) != 1
        ids = ", ".join(portfolio._disp(p) for p in keyless[:5]) + (" …" if len(keyless) > 5 else "")
        keys = ", ".join(f"“{k}”" for k in left[:8]) + (" …" if len(left) > 8 else "")
        srcs = ", ".join(sorted({str(p["source"] or "") for p in keyless} - {""})) or "a monitor"
        ev = (f"portfolio #{tid}: {srcs} reported {'positions' if many else 'position'} {ids} closed without a key; "
              f"{len(left)} placed line(s) are not confirmed: {keys}")
        seen = (db.jload(t["meta"], {}) or {}).get("keyless_seen")
        seen = seen if isinstance(seen, dict) else {}
        if seen.get("robot"):
            cx.add(b, "portfolio_keyless_positions", problem, ev + f"; the robot and you were asked "
                   f"{_ago(seen.get('at'), cx.now)}", "none — waiting for the monitor's keys or your report", False)
            continue
        ok, why = _robots_may_run(b, cx)
        rid = orchestrator.queue_subtask(b, f"portfolio_monitor:{tid}", f"Positions monitor · keys for portfolio "
                                         f"#{tid}", portfolio.keyless_prompt(b, tp, keyless)) \
            if ok and cx.apply else None
        if cx.apply and not seen:
            db.insert("tasks", {"business_id": b["id"], "list": "checklist", "category": "execution", "owner": "user",
                                "status": "open", "created_by": "reconcile", "ref": f"portfolio:{tid}",
                                "title": f"Portfolio #{tid}: which lines did its closed "
                                         f"{'orders' if many else 'order'} cover?",
                                "body": f"The market reported {ids} of portfolio #{tid} closed, but not which lines "
                                        f"{'they' if many else 'it'} covered, so these placed lines are not "
                                        f"confirmed: {keys}. Until they are, the portfolio stays live and their "
                                        "items stay out of new carts. Check at the market, then press “Report what "
                                        "happened” on the Portfolios tab (Sold or closed / Not filled) — or Release "
                                        "the items on the Positions tab if you no longer hold them.",
                                "created_at": cx.now, "updated_at": cx.now})
            for panel in ("tasks", "checklist", "portfolios"):
                events.state(b["id"], panel)
        if cx.apply and (not seen or rid):
            _trade_meta(tid, "keyless_seen", {"at": seen.get("at") or cx.now, "robot": bool(rid)})
        later = f"robots cannot run now ({why})" if not ok else "a robot is already at work"
        if rid or (ok and not cx.apply):
            fix = "asked a robot to make the positions monitor say which line each position is" + \
                ("" if seen else "; added a checklist item asking you to confirm those lines")
        elif not seen:
            fix = f"added a checklist item asking you to confirm those lines; the robot is asked later ({later})"
        else:
            fix = f"none — {later}; a checklist item asks you already"
        cx.add(b, "portfolio_keyless_positions", problem, ev, fix, cx.apply and bool(rid or not seen))


def check_schedule_missed(b: dict, cx: Ctx) -> None:
    if b["status"] != "running" or not b["started"] or not flags.run_on(b) \
            or b["stage"] not in ("execute", "monitor"):
        return
    at = float(b["next_cycle_at"] or 0)
    if not at or cx.now - at < SCHEDULE_LATE_S or orchestrator.main_active(b["id"]):
        return
    from . import schedule
    doc, source = schedule.effective(b)
    if source != "schedule":
        return
    w = schedule.waiting(b)
    if w and schedule.wait_pending(w, cx.now):
        return
    when = schedule._fmt_day(at, schedule._tz(doc))
    why = orchestrator.cycle_refusal(b)
    log = b["meta"].get("schedule_log") or []
    last = log[0] if isinstance(log, list) and log and isinstance(log[0], dict) else None
    ev = (f"the next scheduled menu was due {_ago(at, cx.now)} ({when}) and no robot run started it; "
          + (f"what refuses a new menu now: {why}" if why else "nothing refuses a new menu now — the schedule's clock "
                                                               "did not reach it")
          + (f"; the schedule's last entry: {last.get('action')} “{last.get('name') or ''}”"
             + (f" — {last['why']}" if last.get("why") else "") if last else ""))
    problem = "The scheduled menu did not start"
    if float(b["meta"].get("reconcile_schedule_missed") or 0) == at:
        cx.add(b, "schedule_missed", problem, ev + "; you were told already", "none — reported", False)
        return
    if cx.apply:
        db.merge_meta(b["id"], reconcile_schedule_missed=at)
        db.notify(b["id"], "warn", f"“{b['name']}”: the menu scheduled for {when} did not start — "
                                   f"{why or 'the schedule’s clock did not reach it'}. Press “Assemble a new menu "
                                   "now”, or check the Schedule tab.")
    cx.add(b, "schedule_missed", problem, ev, "told you (a warning); the next scheduled time, or “Assemble a new menu "
                                              "now”, starts a menu", cx.apply)


def check_schedule_fit_wait(b: dict, cx: Ctx) -> None:
    from . import schedule
    w = schedule.waiting(b)
    if not w or w.get("robot_run") or schedule.fit_pending(w.get("fit_id"), cx.now):
        return
    away = float(b["meta"].get("upstream_retry_at") or 0) > cx.now
    if (b["status"] != "running" or away) and cx.now - float(w["at"]) <= schedule.MISSED_AFTER_S:
        return
    f = db.q1("SELECT status, COALESCE(changed_at, updated_at) changed FROM fits WHERE id=?", (w.get("fit_id"),))
    ended = float((f or {}).get("changed") or w.get("since") or 0)
    if cx.now - ended < WAIT_STUCK_S:
        return
    doc, _source = schedule.effective(b)
    when = schedule._fmt_day(float(w["at"]), schedule._tz(doc))
    ev = (f"the scheduled menu “{w.get('name') or 'Scheduled menu'}” ({when}) still waits for P34 fit "
          f"{w.get('fit_id')}, which " + (f"ended {_ago(ended, cx.now)} ({f['status']})" if f else "is not recorded")
          + "; nothing started or skipped the menu since")
    if cx.apply:
        db.merge_meta(b["id"], schedule_wait=None)
        events.state(b["id"], "schedule")
        events.state(b["id"], "business")
    cx.add(b, "schedule_fit_wait", "A scheduled menu still waits for a P34 fit that ended", ev,
           "cleared the wait: the schedule's clock decides the menu at its next tick (it starts, or is skipped or "
           "missed, with why)", cx.apply)


def check_schedule_run_wait(b: dict, cx: Ctx) -> None:
    from . import schedule
    w = schedule.waiting(b)
    if not w or not w.get("robot_run") or schedule.run_pending(w["robot_run"], cx.now):
        return
    away = float(b["meta"].get("upstream_retry_at") or 0) > cx.now
    if (b["status"] != "running" or away) and cx.now - float(w["at"]) <= schedule.MISSED_AFTER_S:
        return
    r = db.q1("SELECT status, ended_at FROM runs WHERE id=?", (w["robot_run"],))
    ended = float((r or {}).get("ended_at") or w.get("since") or 0)
    if cx.now - ended < WAIT_STUCK_S:
        return
    doc, _source = schedule.effective(b)
    when = schedule._fmt_day(float(w["at"]), schedule._tz(doc))
    ev = (f"the scheduled menu “{w.get('name') or 'Scheduled menu'}” ({when}) still waits for "
          f"{schedule.waited_for(w)}, which " + (f"ended {_ago(ended, cx.now)} ({r['status']})" if r else
                                                 "is not recorded")
          + "; nothing started or skipped the menu since")
    if cx.apply:
        db.merge_meta(b["id"], schedule_wait=None)
        events.state(b["id"], "schedule")
        events.state(b["id"], "business")
    cx.add(b, "schedule_run_wait", "A scheduled menu still waits for an Operate pass that ended", ev,
           "cleared the wait: the schedule's clock decides the menu at its next tick (it starts, or is skipped or "
           "missed, with why)", cx.apply)


def check_expiry_cancel_refused(b: dict, cx: Ctx) -> None:
    from . import menus
    r = menus.cancel_refused_view(b)
    if not r or cx.now - float(r.get("first_at") or cx.now) < CANCEL_REFUSED_REPORT_S:
        return
    n = int(r.get("tries") or 1)
    ev = (f"menu #{r['seq']} expired while P34 still fits it; P34 has refused to cancel fit {r['fit_id']} {n} "
          f"time{'s' if n != 1 else ''} since {_utc(r.get('first_at'))} (the last {_ago(r.get('last_at'), cx.now)}: "
          f"{r.get('error') or 'no answer'})")
    cx.add(b, "expiry_cancel_refused", "P34 keeps refusing to cancel an expired menu's fit", ev,
           "none — the clean-up tries again every 10 minutes and the scheduled menu waits for the fit to end (you "
           "were told); cancel the fit in the P34 fit panel, or wait", False)


def check_operating_idle_unscheduled(b: dict, cx: Ctx) -> None:
    """Operating and idle at Operate (the supervisor idled it after its last run, nothing runs) while nothing schedules its next menu — no saved schedule, no cadence: it would wait forever."""
    if b["stage"] != "monitor" or b["status"] != "running" or not b["started"] or not _idle_at_operate(b):
        return
    if orchestrator.active_runs(b["id"]) or not flags.run_on(b):
        return
    from . import schedule
    if schedule.question_answered(b, remember=cx.apply):
        return
    if schedule.next_label(b) is not None or db.q1(
            "SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=?",
            (b["id"], schedule.CATEGORY)):
        return
    idle = float(b["meta"]["idle_since"])
    problem = "Operating, but nothing schedules the next menu"
    ev = f"idle at “Operate” since {_ago(idle, cx.now)}, with no saved schedule and no cadence"
    if float(b["meta"].get("reconcile_schedule_asked") or 0) == idle:
        cx.add(b, "operating_unscheduled", problem, ev + "; you were asked once already while it idles",
               "none — set a schedule on the Schedule tab", False)
        return
    qid = schedule.ask_next_cycle(b) if cx.apply else None
    if qid:
        db.merge_meta(b["id"], reconcile_schedule_asked=idle)
    cx.add(b, "operating_unscheduled", problem, ev,
           "asked you when the next menu should be assembled" if qid or not cx.apply else
           "none — a next menu is scheduled meanwhile", bool(qid))


def check_between_menus_overdue(b: dict, cx: Ctx) -> None:
    if b["stage"] != "monitor" or b["status"] != "running" or not b["started"] or not flags.run_on(b):
        return
    if orchestrator.upstream_waiting(b, cx.now):
        return
    from . import menus, schedule
    if schedule.effective(b)[1] != "cadence":
        return
    v = menus.between_now(b, now=cx.now)
    at = float((v or {}).get("at") or 0)
    if not at or cx.now - at < SCHEDULE_LATE_S:
        return
    why = orchestrator.cycle_refusal(b)
    ev = (f"between two menus at “Operate” the sidebar and Home say “{v['label']}”, but the next menu by the cadence "
          f"{b['cadence']} was due {_ago(at, cx.now)} ({_utc(at)}) and nothing started it; "
          + (f"what refuses a new menu now: {why}" if why else "nothing refuses a new menu now — the cadence did not "
                                                               "reach the business"))
    problem = "Operating between two menus, but the next menu's time passed long ago"
    if float(b["meta"].get("reconcile_between_overdue") or 0) == at:
        cx.add(b, "between_menus_overdue", problem, ev + "; you were told already", "none — reported", False)
        return
    if cx.apply:
        db.merge_meta(b["id"], reconcile_between_overdue=at)
        db.notify(b["id"], "warn", f"“{b['name']}”: the next menu (every {b['cadence']}) was due {_utc(at)} and did "
                                   f"not start — {why or 'the cadence did not reach the business'}. Press “Assemble a "
                                   "new menu now”, or set a schedule on the Schedule tab.")
    cx.add(b, "between_menus_overdue", problem, ev, "told you (a warning); the cadence's next time, or “Assemble a new "
                                                    "menu now”, starts a menu", cx.apply)


def check_schedule_question_stale(b: dict, cx: Ctx) -> None:
    from . import schedule
    qs = db.q("SELECT id, title, created_by, ref FROM tasks WHERE business_id=? AND list='question' "
              "AND status='open' AND category=? ORDER BY id", (b["id"], schedule.CATEGORY))
    if not qs:
        return
    nxt = _next_menu(b)
    if nxt is None:
        if not schedule.question_answered(b, remember=cx.apply):
            return
        qs = [q for q in qs if q["title"] == schedule.QUESTION_TITLE and q["created_by"] == "supervisor"
              and not q.get("ref")]
        if not qs:
            return
        problem = "The next-menu question is still open although you already answered it"
        note = "(you already answered when to schedule menus)"
        fix = "put the duplicate question away — scheduling stays with you"
        suffix = "; the scheduling choice is already acknowledged"
    else:
        label = nxt.get("label") or "scheduled"
        problem = "The next-menu question is still open although a next menu is scheduled"
        note = f"(a next menu is scheduled: {label})"[:300]
        fix = "put the question away — the next menu is scheduled"
        suffix = f" open; next menu {label}"
    ev = (f"question #{qs[0]['id']} “{qs[0]['title'][:120]}”" + (f" and {len(qs) - 1} more" if len(qs) > 1 else "")
          + suffix)
    applied = False
    if cx.apply:
        marks = ",".join("?" for _ in qs)
        applied = codex_runner.claim(
            f"UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id IN ({marks}) AND "
            "status='open'", (note, cx.now, *[q["id"] for q in qs]))
        if applied:
            events.state(b["id"], "tasks")
    cx.add(b, "schedule_question_stale", problem, ev, fix, applied)


RAM_OVER_REPORT_S = 600
RAM_HELD_REASK_S = 3600
RAM_WAIT_REPORT_S = 1800
RAM_FITS_REPORT_S = 300


def check_ram_pressure(cx: Ctx) -> None:
    since = ram._wd.get("over_since")
    if not since or cx.now - since < RAM_OVER_REPORT_S:
        return
    v = ram.view()
    running = "; ".join(f"{r['label']} {resources.fmt_bytes(r['using'])}" for r in v["running"][:4]) or "none"
    cx.add(None, "ram_over_limit", "The service has been over its memory limit",
           f"over its limit since {_ago(since, cx.now)}: {v.get('line') or v['level_words']}; heavy work running: "
           f"{running}", "none — the watchdog stops heavy work over what it reserved; see the Resources panel", False)


def check_ram_waiting(cx: Ctx) -> None:
    for w in ram.waiting():
        fits = w.get("fits_since")
        if fits and cx.now - fits >= RAM_FITS_REPORT_S:
            b = db.business(w["business_id"]) if w["business_id"] else None
            cx.add(b, "ram_free_not_started", "A memory-heavy operation has not started although its memory is free",
                   f"{ram.label(w, w['business_id'])} waiting since {_ago(w['since'], cx.now)}; what it needs "
                   f"({resources.fmt_bytes(w['need'])}) has been free since {_ago(fits, cx.now)}: {w.get('why', '')}",
                   "none — it was woken to ask again; see the Resources panel", False)
            continue
        if cx.now - w["since"] < RAM_WAIT_REPORT_S:
            continue
        b = db.business(w["business_id"]) if w["business_id"] else None
        cx.add(b, "ram_waiting", "A memory-heavy operation has waited long for its turn",
               f"{ram.label(w, w['business_id'])} waiting since {_ago(w['since'], cx.now)}; it needs "
               f"{resources.fmt_bytes(w['need'])}: {w.get('why', '')}",
               "none — it starts when its memory is free; see the Resources panel", False)


def check_tmp_files_in_memory(cx: Ctx) -> None:
    t = ram.tmp_files()
    if t["total"] < ram.TMP_FILES_REPORT:
        return
    m = ram.machine()
    held = (f"; the service holds {resources.fmt_bytes(m['files'])} of such files in its memory/swap"
            + (f" ({resources.fmt_bytes(m['files_swap'])} of it in swap)" if m.get("files_swap") else "")
            if m and m.get("files") else "")
    cx.add(None, "tmp_files_in_memory", "The robots' files in /tmp take memory",
           ram.tmp_files_words(t) + held,
           "none — the app never deletes files under /tmp but its own unfinished sorts: delete the ones no robot needs "
           "any more (ask the robot that wrote them, or from a terminal); robots now write scratch files to their own "
           "folder on disk ($TMPDIR)",
           False)


def check_collector_ram_held(b: dict, cx: Ctx) -> None:
    if not b["started"] or b["status"] in ("paused", "archived"):
        return
    rows = db.q("SELECT * FROM collectors WHERE business_id=? AND status='active' AND mem_held_at IS NOT NULL AND "
                "mem_held_at<?", (b["id"], cx.now - RAM_HELD_REASK_S))
    if not rows or any(r["role"] == "data_monitor" for r in orchestrator.active_runs(b["id"], ("subtask",))):
        return
    asked = dict(b["meta"].get("reconcile_ram_repair") or {})
    for c in rows:
        ev = (f"collector {c['name']} held {_ago(c['mem_held_at'], cx.now)}"
              + (f" (last peak {resources.fmt_bytes(c['mem_peak'])})" if c["mem_peak"] else "")
              + "; no data robot works on this business")
        problem = "A collector is held over its memory limit and nobody makes it lighter"
        if float(asked.get(str(c["id"])) or 0) == float(c["mem_held_at"]):
            cx.add(b, "collector_ram_held", problem, ev + "; a robot was asked again already",
                   "none — press Run now on the Data tab to try it as it is", False)
            continue
        rid = ram.request_repair(b, c) if cx.apply else None
        if rid:
            asked[str(c["id"])] = c["mem_held_at"]
            db.merge_meta(b["id"], reconcile_ram_repair=asked)
        cx.add(b, "collector_ram_held", problem, ev,
               "asked a robot to make it lighter" if rid or not cx.apply else "none — a robot cannot start now",
               bool(rid))


def check_monitor_ram(b: dict, cx: Ctx) -> None:
    """Backfill repeated monitor OOMs on upgrade and retry an unresolved repair after a busy queue."""
    if not b["started"] or b["status"] in ("paused", "archived"):
        return
    for row in db.q("SELECT * FROM monitors WHERE business_id=? AND status='active' AND script IS NOT NULL "
                    "AND (ram_repair IS NOT NULL OR last_exit IN (-9,137))", (b["id"],)):
        incident = ram.monitor_incident(row)
        if not incident:
            continue
        rid = ram.queue_monitor_repair(b, row["id"], cx.now) if cx.apply else None
        cx.add(b, "monitor_ram_repair", "A monitor needs a measured memory repair",
               f"{row['name']} stopped at two partial grants, latest {ram.fmt(incident['caps'][0])}",
               "queued a repair" if rid else "awaiting a measured successful run", bool(rid))



def check_regulated_attestation(b: dict, cx: Ctx) -> None:
    state = safety.agents_md_state(b)
    if state not in ("stale_on", "missing_on"):
        return
    on = safety.regulated_authorized()
    ev = (f"AGENTS.md {'still says AUTHORIZED' if state == 'stale_on' else 'does not say AUTHORIZED'}; Settings: "
          f"“{safety.REGULATED_LABEL}” is {'on' if on else 'off'}"
          + (f" since {_utc(safety.regulated_since())}" if safety.regulated_since() else ""))
    fixed = False
    if cx.apply:
        from . import businesses
        businesses.refresh_agent_files(b)
        fixed = safety.agents_md_state(b) == "current"
    cx.add(b, "regulated_attestation", "The robot's manual does not say what you attested in Settings", ev,
           "AGENTS.md rewritten (hard rule 12)" if fixed or not cx.apply else
           "none — the folder could not be written; see the business's errors", fixed)


DATA_STOPPED = ("paused", "archived", "budget", "resources")


def check_collectors_overdue(b: dict, cx: Ctx) -> None:
    if not flags.data_on(b) or b["status"] in DATA_STOPPED:
        return
    from . import datastream
    late = {k: o for k, o in datastream.collection_watch(b, cx.now)["overdue"].items()
            if not o["why"].startswith("held")}
    if not late:
        return
    waits = [o["detail"] for o in late.values() if o["detail"]]
    ev = "; ".join(f"{o['name']} {o['label']}" for o in list(late.values())[:5]) \
        + (f"; ram: {waits[0]}" if waits else "")
    cx.add(b, "collectors_overdue", f"{len(late)} collector{'s' if len(late) != 1 else ''} did not run on schedule",
           ev[:1200], "none — they run when their memory is free (see the Resources panel), or press Run now on the "
                      "Data tab", False)


def check_data_not_growing(b: dict, cx: Ctx) -> None:
    if not flags.data_on(b) or b["status"] in DATA_STOPPED:
        return
    from . import datastream
    w = datastream.collection_watch(b, cx.now)
    if not w["stalled"] or w["overdue"] or w["cadence"]["failing"]:
        return
    since = w["stalled"]["since"]
    if float(b["meta"].get("reconcile_data_stall") or 0) == since:
        return
    lt = w["latest"] or {}
    ev = (f"{w['cadence']['label']}, last run {_ago(w['cadence']['last_at'], cx.now)}; nothing changed since "
          f"{_ago(since, cx.now)}: data/raw/ " + (f"{lt.get('raw_files') or 0:,} files, newest "
                                                f"{_ago(lt.get('raw_newest'), cx.now)}" if lt.get("raw_files") is not None
                                                else "not measured")
          + f"; the fit window {lt.get('history_rows') if lt.get('history_rows') is not None else 'not measured'} rows "
            "(the app measures data/raw/ and the P34 tables only)")
    if cx.apply:
        db.merge_meta(b["id"], reconcile_data_stall=since)
    cx.add(b, "data_not_growing", "Collectors run but no new data arrives", ev,
           "none — reported once per stall; check the collectors' output on the Data tab", False)


def check_data_sample_late(b: dict, cx: Ctx) -> None:
    if b["status"] in DATA_STOPPED:
        return
    from . import datastream
    late = datastream.sample_late(b, cx.now)
    if not late:
        return
    at = (db.q1("SELECT measured_at FROM data_status WHERE business_id=?", (b["id"],)) or {}).get("measured_at")
    cx.add(b, "data_sample_late", "The Data tab's hourly measurement is late",
           f"{late['label']}; the last measurement of the tables {_ago(at, cx.now)}",
           "none — reported while it lasts; the business's error events say why measuring or recording failed",
           False)


def check_fit_window_starved(b: dict, cx: Ctx) -> None:
    if b["status"] == "archived":
        return
    why = fit_window.starved(b)
    if why:
        cx.add(b, "fit_window_starved", "The fit data amount leaves P34 too little history to learn from", why,
               "none — the member chooses more data on the Data tab (Data used for the fit)", False)


def check_fit_window_anchor_lost(b: dict, cx: Ctx) -> None:
    if b["status"] == "archived":
        return
    why = fit_window.anchor_lost(b)
    if why:
        cx.add(b, "fit_window_anchor_lost", "The fit data amount starts at a menu that is no longer in the history",
               why, "none — the member sets the amount again on the Data tab (Data used for the fit)", False)


_LEGACY_VAULT_ITEM = re.compile("^" + re.escape(vault.LEGACY_TITLE).replace(re.escape("{}"), "(.+)") + "$")


def check_vault_request_met(b: dict, cx: Ctx) -> None:
    rows = db.q("SELECT id, business_id, list, title, vault_name, links, created_at FROM tasks WHERE business_id=? "
                "AND status='open' AND vault_name!='' AND list IN ('question','checklist') ORDER BY id", (b["id"],))
    for r in db.q("SELECT id, business_id, list, title, vault_name, links, created_at FROM tasks WHERE "
                  "business_id=? AND status='open' AND list='checklist' AND created_by='agent' AND vault_name='' AND "
                  "title LIKE 'Add credentials “%” to the vault' ORDER BY id", (b["id"],)):
        m = _LEGACY_VAULT_ITEM.match(r["title"] or "")
        if m and m.group(1).strip():
            rows.append({**r, "vault_name": m.group(1).strip()})
    from . import registration
    agent = registration.held(r["id"] for r in rows)
    rows = [r for r in rows if r["id"] not in agent]
    for name in dict.fromkeys(r["vault_name"] for r in rows):
        mine = [r for r in rows if r["vault_name"] == name]
        state = vault.entry_state(name, b["id"])
        if state == "saved":
            mine = [r for r in mine if vault.request_state(r) != "to replace"]
            if not mine:
                continue
        what = ", ".join(f"{r['list']} #{r['id']}" for r in mine)
        if state == "saved":
            applied = False
            if cx.apply:
                from . import app as _app
                applied = bool(vault.fulfil(name, business_id=b["id"], answer_fn=_app._answer_task))
            cx.add(b, "vault_request_met", "A credential the robot asked for is in the vault, but its request is open",
                   f"“{name}” is saved for this business; still open: {what}",
                   "closed the request (the answer tells the robot to read it with `hcb vault get`; a robot waiting "
                   "for it is resumed)", applied)
        elif state == "other scope":
            cx.add(b, "vault_request_other_scope", "A credential the robot asked for is saved, but not for this business",
                   f"“{name}” is usable by other businesses only; open: {what}",
                   "none — reported: the member says on the Vault page (the request's “Enter it in the Vault” "
                   "button) whether it is the same account — “Let this business use it too” adds it to the entry's "
                   "“Usable by”, the others keep it — or another: this business's own entry, answering to the name",
                   False)
        elif state == "ambiguous":
            cx.add(b, "vault_request_ambiguous", "Two Vault entries answer to the name a robot asked for",
                   f"“{name}”: {', '.join(vault.resolve(name, b['id'])['candidates'])} both answer to it for this "
                   f"business, so its robots read neither; open: {what}",
                   "none — reported: the member unticks this business on one of them (its “Usable by”)", False)
        elif state == "missing":
            key = "".join(name.split()).casefold()
            like = [r["name"] for r in db.q("SELECT name FROM vault")
                    if not r["name"].startswith("__") and "".join(r["name"].split()).casefold() == key]
            if like:
                cx.add(b, "vault_request_similar_name", "A credential the robot asked for is saved under another name",
                       f"the robot asked for “{name}” ({what}); the vault has “{like[0]}”",
                       "none — reported: save it under the exact name the robot asked for (the request's “Enter it in "
                       "the Vault” button fills it in)", False)


def check_vault_alias(b: dict, cx: Ctx) -> None:
    rows = db.q("SELECT name, kind, scope, answers_to FROM vault")
    seen: set[str] = set()
    for r in rows:
        if r["name"].startswith("__") or not vault._in_scope(r, b["id"]):
            continue
        for a in vault.aliases_of(r):
            if a in seen:
                continue
            seen.add(a)
            got = vault.resolve(a, b["id"], rows)
            if got["via"] == "ambiguous":
                cx.add(b, "vault_alias_ambiguous", "Two Vault entries answer to one name for this business",
                       f"“{a}”: {', '.join(got['candidates'])} are both usable by it and both answer to “{a}” — its "
                       "robots read neither",
                       "none — reported: on the business's Settings → Passwords & Keys (or the Vault page) the member "
                       "switches it off on the one it should not use", False)


CHECKLIST_DEADLINE_GRACE_S = 6 * 3600
CHECKLIST_EARLIER_PUT_AWAY_S = 3 * 86400
EARLIER_PUT_AWAY_WORDS = ("(put away by the app: written for an earlier menu, and a later menu has finished since — "
                          "the robot writes it again when a menu needs this step)")


def check_checklist_earlier_menus(b: dict, cx: Ctx) -> None:
    if b["status"] == "archived":
        return
    old = [t for t in orchestrator.earlier_menu_items(b) if t["before_last_finished"]]
    from . import registration
    agent = registration.held(t["id"] for t in old)
    old = [t for t in old if t["id"] not in agent]
    gone = [t for t in old if t["wait"] == "earlier_menu"
            and (orchestrator.item_deadline(t["title"], t["created_at"]) or cx.now) < cx.now - CHECKLIST_DEADLINE_GRACE_S]
    if gone:
        old = [t for t in old if t not in gone]
        if cx.apply:
            for t in gone:
                at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(orchestrator.item_deadline(t["title"],
                                                                                               t["created_at"])))
                db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                     "status='open'", (f"(put away by the app: its deadline, {at}, has passed and the menu it was "
                                       "for has ended)", cx.now, t["id"]))
            events.state(b["id"], "checklist")
        ev = "; ".join(f"#{t['id']} “{(t['title'] or '')[:100]}”" for t in gone[:6]) + \
            (f"; and {len(gone) - 6} more" if len(gone) > 6 else "")
        cx.add(b, "checklist_past_deadline",
               f"{len(gone)} checklist item{'s' if len(gone) != 1 else ''} still open past the deadline "
               f"{'its' if len(gone) == 1 else 'their'} title states, for a menu that has ended", ev[:1200],
               "put them away" if cx.apply else "put them away (their deadline has passed)", cx.apply)
    rec = _records(b, "reconcile_checklist_earlier", {str(t["id"]) for t in old})
    from . import checklist_tidy
    due = [t for t in old if t["wait"] == "earlier_menu" and t.get("created_by") in CLOSABLE_BY
           and not checklist_tidy.money_back(t["title"])
           and str(t["id"]) in rec and cx.now - float(rec[str(t["id"])].get("at") or cx.now)
           >= CHECKLIST_EARLIER_PUT_AWAY_S]
    if due:
        put = []
        if cx.apply:
            for t in due:
                if codex_runner.claim("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? "
                                      "WHERE id=? AND status='open'", (EARLIER_PUT_AWAY_WORDS, cx.now, t["id"])):
                    put.append(t)
            if put:
                events.state(b["id"], "checklist")
        shown = put if cx.apply else due
        if shown:
            ev = "; ".join(f"#{t['id']} “{(t['title'] or '')[:100]}” (written {_ago(t['created_at'], cx.now)})"
                           for t in shown[:6]) + (f"; and {len(shown) - 6} more" if len(shown) > 6 else "")
            n = len(shown)
            cx.add(b, "checklist_earlier_put_away",
                   f"{n} robot checklist item{'s' if n != 1 else ''} of an earlier menu still open "
                   f"{CHECKLIST_EARLIER_PUT_AWAY_S // 86400} days after the review reported "
                   f"{'them' if n != 1 else 'it'}", ev[:1200],
                   "put them away (the robot writes an item again when a menu needs it)", cx.apply)
        old = [t for t in old if t not in due]
        rec = {k: v for k, v in rec.items() if k not in {str(t["id"]) for t in due}}
    new = [t for t in old if str(t["id"]) not in rec]
    if not new:
        _keep_records(b, "reconcile_checklist_earlier", rec, cx)
        return
    for t in new:
        rec[str(t["id"])] = {"n": 1, "at": cx.now}
    _keep_records(b, "reconcile_checklist_earlier", rec, cx)
    ev = "; ".join(f"#{t['id']} “{(t['title'] or '')[:100]}” (written {_ago(t['created_at'], cx.now)}; its card: "
                   f"{t['wait_label']})" for t in old[:6]) + (f"; and {len(old) - 6} more" if len(old) > 6 else "")
    cx.add(b, "checklist_earlier_menus",
           f"{len(old)} checklist item{'s' if len(old) != 1 else ''} written before the last finished menu still open",
           ev[:1200], "none — reported: they no longer blink as needed now nor count; clear the ones that no longer "
                      "apply on the Checklist tab (a cart for a session that closed, a payout or position with nothing "
                      f"open) — a robot's from an earlier menu is put away {CHECKLIST_EARLIER_PUT_AWAY_S // 86400} days "
                      "from now", False)


def check_checklist_unplaced_portfolios(b: dict, cx: Ctx) -> None:
    from . import checklist_tidy
    if b["status"] == "archived":
        return
    writers = ",".join("?" * len(checklist_tidy.ROBOT_WRITERS))
    rows = [(r, checklist_tidy.named_portfolios(r["title"])) for r in db.q(
        "SELECT id, title, created_at FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND "
        f"COALESCE(ref,'')='' AND COALESCE(vault_name,'')='' AND created_by IN ({writers}) ORDER BY id",
        (b["id"], *checklist_tidy.ROBOT_WRITERS))]
    from . import registration
    agent = registration.held(r["id"] for r, _ in rows)
    rows = [(r, ids) for r, ids in rows if ids and r["id"] not in agent]
    if not rows:
        return
    want = sorted({i for _, ids in rows for i in ids})
    marks = ",".join("?" for _ in want)
    ends = {t["id"]: (t["status"], checklist_tidy.unplaced_end(t)) for t in db.q(
        f"SELECT * FROM trades WHERE business_id=? AND id IN ({marks})", (b["id"], *want))}
    gone = [(r, ids) for r, ids in rows
            if all((ends.get(i) or (None, None))[1] and float(r["created_at"]) <= ends[i][1] for i in ids)]
    if not gone:
        return
    put = []
    for r, ids in gone:
        what = ", ".join(f"#{i} {_portfolio_short(ends[i][0])}" for i in ids)
        if not cx.apply or codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                "status='open'", (f"(portfolio {what} — never placed: put away by the app)", cx.now, r["id"])):
            put.append((r, what))
    if not put:
        return
    if cx.apply:
        events.state(b["id"], "checklist")
    ev = "; ".join(f"#{r['id']} “{(r['title'] or '')[:100]}” (portfolio {what})" for r, what in put[:6]) + \
        (f"; and {len(put) - 6} more" if len(put) > 6 else "")
    n = len(put)
    cx.add(b, "checklist_unplaced_portfolios",
           f"{n} robot checklist item{'s' if n != 1 else ''} still open about portfolios that ended unplaced",
           ev[:1200], "put them away (nothing is left to do for a portfolio never placed)", cx.apply)


def _portfolio_short(status: str | None) -> str:
    from . import portfolio
    return portfolio.SHORT.get(status or "", status or "gone")


def check_checklist_repeated_steps(b: dict, cx: Ctx) -> None:
    from . import checklist_tidy
    if b["status"] == "archived":
        return
    writers = ",".join("?" * len(checklist_tidy.ROBOT_WRITERS))
    rows = db.q("SELECT id, title, created_at FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND "
                "category='registration' AND COALESCE(ref,'')='' AND COALESCE(vault_name,'')='' AND "
                f"created_by IN ({writers}) ORDER BY id", (b["id"], *checklist_tidy.ROBOT_WRITERS))
    from . import registration
    agent = registration.held(r["id"] for r in rows)
    put = []
    for i, r in enumerate(rows):
        if r["id"] in agent:
            continue
        later = next((o for o in reversed(rows[i + 1:]) if checklist_tidy.same_step(r["title"], o["title"])), None)
        if later and (not cx.apply or codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                "status='open'", (f"(put away by the app: #{later['id']} states the same step — "
                                  f"“{(later['title'] or '')[:120]}”)", cx.now, r["id"]))):
            put.append((r, later))
    if not put:
        return
    if cx.apply:
        events.state(b["id"], "checklist")
    ev = "; ".join(f"#{r['id']} “{(r['title'] or '')[:90]}” → #{o['id']} “{(o['title'] or '')[:90]}”"
                   for r, o in put[:5]) + (f"; and {len(put) - 5} more" if len(put) > 5 else "")
    n = len(put)
    cx.add(b, "checklist_repeated_steps",
           f"{n} robot registration item{'s' if n != 1 else ''} stating the same step as a later one still open",
           ev[:1200], "put the older away (the later one states the step)", cx.apply)


def check_expired_portfolio_questions(b: dict, cx: Ctx) -> None:
    """Questions and checklist items about a portfolio (ref portfolio:<id>) still open although it expired unplaced after they were written."""
    from . import portfolio
    from . import member_tasks
    rows = [r for r in db.q("SELECT id, title, ref, created_at, category, created_by FROM tasks WHERE business_id=? AND "
                            "status='open' AND list IN ('question','checklist') AND ref LIKE 'portfolio:%' ORDER BY id",
                            (b["id"],)) if not (r["created_by"] == member_tasks.BY and r["category"] in
                                                member_tasks.CATEGORIES)]
    ids = sorted({int(r["ref"].split(":", 1)[1]) for r in rows if r["ref"].split(":", 1)[1].isdigit()})
    if not ids:
        return
    marks = ",".join("?" for _ in ids)
    problem = "Questions about an expired portfolio are still open"
    for t in db.q(f"SELECT id, meta, updated_at FROM trades WHERE business_id=? AND status='expired' AND id IN ({marks}) "
                  "ORDER BY id", (b["id"], *ids)):
        meta = db.jload(t["meta"], {}) or {}
        exp = meta.get("expired") if isinstance(meta, dict) else None
        at = float((exp.get("at") if isinstance(exp, dict) else None) or t["updated_at"] or 0)
        left = [r for r in rows if r["ref"] == f"portfolio:{t['id']}" and float(r["created_at"] or 0) <= at]
        if not left:
            continue
        ev = (f"portfolio #{t['id']} expired unplaced {_ago(at, cx.now)}; still open about it: "
              + "; ".join(f"#{r['id']} “{(r['title'] or '')[:100]}”" for r in left[:5])
              + (f"; and {len(left) - 5} more" if len(left) > 5 else ""))
        n = portfolio._dismiss_questions(b["id"], t["id"], "expired", before=at) if cx.apply else 0
        if n or not cx.apply:
            cx.add(b, "expired_portfolio_questions", problem, ev,
                   "put them away, as the expiry does now (a question the business waited on is asked again as its "
                   "own)" if n else "put them away, as the expiry does now", bool(n))


def _outlived_questions(b: dict) -> list[dict]:
    rows = db.q("SELECT id, list, title, category, ref, status, vault_name, created_at, created_by FROM tasks WHERE "
                "business_id=? AND list='question' AND status='open' AND COALESCE(ref,'')='' AND "
                "COALESCE(category,'')='' AND COALESCE(vault_name,'')='' ORDER BY id", (b["id"],))
    about = orchestrator.asked_about(b["id"], [r["id"] for r in rows])
    gone = [r for r in rows if orchestrator.asked_about_line(about.get(r["id"]))]
    if not gone:
        return []
    waits = orchestrator.question_waits(b, rows)
    return [{"id": r["id"], "title": r["title"], "created_at": r["created_at"], "portfolio": about[r["id"]],
             "wait_label": (waits.get(r["id"]) or {}).get("wait_label") or ""} for r in gone]


def check_question_outlived_portfolio(b: dict, cx: Ctx) -> None:
    if b["status"] == "archived":
        return
    gone = _outlived_questions(b)
    rec = _records(b, "reconcile_outlived_questions", {str(q["id"]) for q in gone})
    new = [q for q in gone if str(q["id"]) not in rec]
    if not new:
        _keep_records(b, "reconcile_outlived_questions", rec, cx)
        return
    for q in new:
        rec[str(q["id"])] = {"n": 1, "at": cx.now, "portfolio": q["portfolio"]["id"]}
    _keep_records(b, "reconcile_outlived_questions", rec, cx)
    ev = "; ".join(f"#{q['id']} “{(q['title'] or '')[:100]}” (asked {_ago(q['created_at'], cx.now)}; its card: "
                   f"{q['wait_label']})" for q in new[:5]) + (f"; and {len(new) - 5} more" if len(new) > 5 else "")
    cx.add(b, "question_outlived_portfolio",
           f"{len(new)} open question{'s' if len(new) != 1 else ''} asked about a portfolio that no longer waits",
           ev[:1200], "none — reported: the card says which portfolio it was asked about and what it holds up now; "
                      "the member answers or dismisses it (the robot asks again with --portfolio N when the new "
                      "portfolio needs another decision)", False)


SENIOR_REVIEW_LOST_S = 600


def check_senior_review_lost(b: dict, cx: Ctx) -> None:
    from . import senior
    st = b["meta"].get("senior_prefit") or {}
    state, rev = st.get("state"), str(st.get("review") or "")
    if state not in ("reviewing", "feedback") or b["stage"] != "assemble" or not b["started"] \
            or b["status"] in ("paused", "archived", "budget", "resources") or not senior.first_fit(b):
        return
    if state == "reviewing":
        if senior.active_review(b["id"]) or cx.now - float(st.get("at") or 0) < SENIOR_REVIEW_LOST_S:
            return
        row = senior.review_row(rev)
        problem = "A senior review before the first P34 fit is waited for, but nothing reviews"
        ev = (f"waiting since {_ago(st.get('at'), cx.now)}; no senior review run is queued or running"
              + (f"; the review is recorded as {row['status']}" if row else "; the review is not recorded"))
    else:
        if b["status"] != "running" or orchestrator.active_runs(b["id"]) or orchestrator.deciding(b["id"]):
            return
        idle = cx.now - orchestrator.last_activity(b)
        if idle < IDLE_MINUTES * 60:
            return
        problem = "The robot should work through the senior review before the first P34 fit, but nothing runs"
        ev = (f"nothing happened for {int(min(idle, 99 * 86400) // 60)} min; the report "
              + ("was not handed to a robot run yet" if b["meta"].get("senior_review_handoff") else
                 "reached a run, whose end was not decided on"))
    rec = _records(b, "reconcile_senior_review", {rev})
    if rec.get(rev):
        cx.add(b, "senior_review_lost", problem, ev + "; the state review acted on it already",
               "none — Resume (or “Fit now”) takes the business on", False)
        return
    did = "the review ends with what it wrote and the business goes on (the robot works through the report, or the fit)"
    if cx.apply:
        did = senior.recover_prefit(b)
        rec[rev] = {"n": 1, "at": cx.now}
        _keep_records(b, "reconcile_senior_review", rec, cx)
    cx.add(b, "senior_review_lost", problem, ev, did, cx.apply)


SENIOR_REVIEW_OVERDUE_S = 600


def check_senior_review_overdue(b: dict, cx: Ctx) -> None:
    from . import senior
    r = senior.active_review(b["id"])
    if not r:
        return
    why = senior.review_overdue(r, cx.now, SENIOR_REVIEW_OVERDUE_S)
    if not why:
        return
    ev = (f"review run “{r['title']}” ({r['id']}) {r['status']} since "
          f"{_ago(r['started_at'] if r['status'] == 'running' else r['created_at'], cx.now)}: {why}")
    if cx.apply:
        senior.after_review(r, why, follow="thread")
    cx.add(b, "senior_review_overdue", "A senior review should have ended by now", ev,
           "the review ends with what it wrote; before the first P34 fit the business goes on (the robot works "
           "through a report, or the fit is submitted)", cx.apply)


SENIOR_REVIEW_BLIND_ROWS = 3


def check_senior_review_blind(b: dict, cx: Ctx) -> None:
    from . import senior
    rows = db.q("SELECT * FROM senior_reviews WHERE business_id=? AND status='done' ORDER BY created_at DESC LIMIT ?",
                (b["id"], SENIOR_REVIEW_BLIND_ROWS))
    for row in rows:
        meta = db.jload(row.get("meta"), {}) or {}
        if "reads" in meta or not row.get("run_id"):
            continue
        run = db.q1("SELECT * FROM runs WHERE id=?", (row["run_id"],))
        reads = senior.review_reads(run)
        if not senior.blind(reads):
            if cx.apply and reads is not None:
                db.update("senior_reviews", "id", row["id"], {"meta": db.jdump({**meta, "reads": reads})})
            continue
        ev = (f"review {row['id']} ({_utc(row.get('ended_at') or row['created_at'])}, verdict "
              f"{row.get('verdict') or 'none'}, {float(row.get('cost') or 0):.2f} credits): {reads['failed']} of "
              f"{reads['tried']} commands failed before they started — {reads['sample']}")
        applied = bool(cx.apply and senior.mark_blind(row, reads))
        sb = senior.sandbox_for(row.get("ended_at") or row.get("created_at"))
        now = (senior.sandbox_words(reads["kind"], "button") if sb["fails"] else
               "the sandbox works on this machine now: the member can run the review again" if sb["works"] else "")
        cx.add(b, "senior_review_blind", "A senior review's verdict stands although its reviewer could read nothing",
               ev, "recorded as “Could not run”: its verdict is not used and it is not given to a robot"
                   + (f" — {now}" if now else ""), applied)


def check_notes_undelivered(b: dict, cx: Ctx) -> None:
    """Notes for the robot (watch.py) reach it at the start of its next main run (watch.attach) or by `hcb notes`."""
    from . import watch
    back = watch.repend_unstarted(b, apply=cx.apply, now=cx.now)
    if back:
        runs = sorted({f"“{r['run_title']}” ({r['run_id']}, {r['run_status']})" for r in back})
        cx.add(b, "notes_undelivered", "Notes for the robot were given to a run whose robot never started",
               ", ".join(f"note #{r['id']}" for r in back) + " — given to " + "; ".join(runs) + ", which never ran",
               "back to waiting: the next main run carries them", cx.apply)
    u = watch.undelivered(b, cx.now)
    if u:
        r = u["run"]
        cx.add(b, "notes_undelivered", "Notes for the robot were not delivered when its next step started",
               ", ".join(f"note #{n['id']} (waiting since {_utc(n['created_at'])})" for n in u["notes"])
               + f"; main run “{r['title']}” ({r['id']}) started {_utc(r['started_at'])}, after them, and did not "
               "carry them",
               "none — the next main run tries again, and `hcb notes` reads them meanwhile", False)


def check_senior_cooldown(cx: Ctx) -> None:
    from . import senior
    raw = db.get_setting(senior.OUTAGES, {}) or {}
    if not isinstance(raw, dict) or not raw:
        return
    keep, bad = {}, []
    longest = senior.COOLDOWN_MAX
    for prov, o in raw.items():
        try:
            at, until = float(o["at"]), float(o["until"])
        except (TypeError, ValueError, KeyError):
            bad.append((prov, o, "it cannot be read"))
            continue
        if until <= cx.now:
            if cx.now - senior.STREAK_WINDOW < at <= cx.now:
                keep[prov] = o
            continue
        if at > cx.now + 300 or until - at > longest + 60:
            bad.append((prov, o, f"noted {_ago(at, cx.now) if at <= cx.now else 'in the future'}, it runs until "
                                 f"{senior._hm(until)} — a cooldown lasts at most {longest // 60} min"))
            continue
        keep[prov] = o
    if keep == raw:
        return
    if cx.apply:
        db.set_setting(senior.OUTAGES, keep)
        events.state(None, "senior")
    for prov, o, how in bad:
        label = o.get("label") if isinstance(o, dict) else None
        cx.add(None, "senior_cooldown_invalid", "HyperC's big models are left alone longer than any cooldown allows",
               f"the {senior.PROVIDERS.get(prov, prov)} models' cooldown" + (f" (found by {label})" if label else "")
               + f": {how}",
               "dropped it: senior reviews and fixes try those models again (a new failure starts a new cooldown)",
               cx.apply)


GLOBAL_FIRST = (check_runs, check_stale_fits, check_browser, check_ram_pressure, check_ram_waiting,
                check_senior_cooldown,
                check_tmp_files_in_memory)
PER_BUSINESS = (check_unstarted_runs, check_global_pause_status, check_escalated_fit_done, check_run_switch,
                check_limited, check_needs_user,
                check_outage_question,
                check_outage_retry_lost,
                check_way_on_question_moot,
                check_vault_wait_over,
                check_question_while_running, check_stage_vs_fit, check_fit_diagnosis_lost, check_fit_terminal,
                check_fit_deferred, check_fit_not_submitted,
                check_waiting_at_fit,
                check_handoff_lost,
                check_running_idle, check_carts, check_positions,
                check_menu_orphaned, check_portfolio_unmonitored, check_portfolio_cancel_stuck,
                check_portfolio_contradiction, check_held_key_in_cart, check_portfolio_unreported_lines,
                check_portfolio_keyless_positions, check_schedule_missed, check_schedule_fit_wait,
                check_expiry_cancel_refused, check_operating_idle_unscheduled,
                check_between_menus_overdue,
                check_collector_ram_held, check_monitor_ram, check_menu_kept_past_expiry, check_schedule_question_stale,
                check_regulated_attestation,
                check_collectors_overdue, check_data_not_growing, check_data_sample_late, check_fit_window_starved,
                check_fit_window_anchor_lost,
                check_vault_request_met,
                check_checklist_earlier_menus,
                check_checklist_unplaced_portfolios,
                check_checklist_repeated_steps,
                check_expired_portfolio_questions,
                check_question_outlived_portfolio,
                check_senior_review_lost,
                check_senior_review_overdue,
                check_senior_review_blind,
                check_escalation_moot,
                check_p34_retry_overdue,
                check_p34_retry_unsent,
                check_schedule_run_wait,
                check_notes_undelivered,
                check_p34_side_count,
                check_robot_opened_db)


def _safe(fn, cx: Ctx, b: dict | None = None) -> None:
    try:
        fn(b, cx) if b is not None else fn(cx)
    except Exception as e:
        cx.add(b, "check_failed", f"The “{fn.__name__}” check failed", f"{type(e).__name__}: {str(e)[:300]}",
               "none", False)
        traceback.print_exc()


def deterministic(apply: bool = True) -> list[dict]:
    cx = Ctx(apply)
    for fn in GLOBAL_FIRST:
        _safe(fn, cx)
    for b0 in db.businesses():
        for fn in PER_BUSINESS:
            b = db.business(b0["id"])
            if not b or b["status"] == "archived":
                break
            _safe(fn, cx, b)
    _safe(check_queued, cx)
    return cx.findings


ARCHIVED_GRACE = 120


def check_archived_running(cx: Ctx) -> None:
    from . import archive
    for bid in sorted(archive.suspects()):
        b = db.business(bid)
        if not b or cx.now - float(archive.info(b).get("at") or 0) < ARCHIVED_GRACE:
            continue
        found = archive.running(b)
        if not found:
            continue
        fix = "none"
        if cx.apply:
            stopped, failed = archive.repair(b)
            fix = ("stopped " + "; ".join(stopped) if stopped else "nothing left to stop")
            if failed:
                fix += "; P34 did not cancel " + "; ".join(failed) + " — tried again at the next review"
        cx.add(b, "archived_running", "Something still runs for an archived business",
               "still running: " + "; ".join(found[:8]) + (" …" if len(found) > 8 else ""), fix, cx.apply)
    for bid in archive.lost():
        b = db.business(bid)
        if not b:
            continue
        ev = (f"archived {archive._utc(archive.info(b).get('at'))} and not unarchived, but its status is "
              f"“{b['status']}”" + (f" ({(b['status_reason'] or '')[:160]})" if b["status_reason"] else ""))
        fix = "none"
        if cx.apply:
            r = archive.reassert(bid)
            if r is None:
                continue
            _was, stopped, failed = r
            fix = "status set back to archived" + (f"; stopped {'; '.join(stopped)}" if stopped else "")
            if failed:
                fix += "; P34 did not cancel " + "; ".join(failed) + " — tried again at the next review"
        cx.add(b, "archived_status_lost", "An archived business's status changed without Unarchive", ev, fix,
               cx.apply)
    for bid in archive.at_stake():
        b = db.business(bid)
        what = archive.stake(b) if b else None
        if what:
            cx.add(b, "archived_at_stake", "Money is at stake for an archived business",
                   f"it has {what}, and no monitor runs while it is archived",
                   "none — unarchive it (its monitors then watch them), or close, cancel or settle them", False)


GLOBAL_FIRST = (*GLOBAL_FIRST, check_archived_running)


def check_improvement_unsent(cx: Ctx) -> None:
    from . import improvements
    for f in improvements.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_improvement_unsent)


SENT_CHECK_DAYS = 7


def check_fit_sent_mismatch(b: dict, cx: Ctx) -> None:
    q = "CASE WHEN json_valid(request) THEN json_extract(request, '$.{}') END"
    f = db.q1(f"SELECT id, {q.format('sent.history_rows')} hr, {q.format('sent.current_rows')} cr, "
              f"{q.format('parse_report.historical_rows')} ph, {q.format('parse_report.current_menu_rows')} pc, "
              f"{q.format('parse_report.menus_rows_dropped_incomplete')} dropped, "
              f"{q.format('parse_report.menus_rows_dropped_unsettled')} unsettled, "
              f"{q.format('parse_report.menus_rows_dropped_no_choice')} no_choice FROM fits WHERE business_id=? "
              "AND engine='p34' AND submitted_at>=? ORDER BY submitted_at DESC LIMIT 1",
              (b["id"], cx.now - SENT_CHECK_DAYS * 86400))
    if f:
        try:
            from . import p34_confirm, p34_request
            req = p34_request.for_fit(b["id"], f["id"]) or {}
            stamp = p34_confirm.judged_stamp(b["id"], req.get("rid")) if req.get("rid") else None
            said = p34_confirm.mismatch_words(stamp, most=len((stamp or {}).get("diffs") or {}))
        except Exception:
            said = ""
        if said:
            cx.add(b, "fit_sent_mismatch", "P34 counted the request a fit sent differently from the app",
                   f"fit {f['id']}, kept request {req['rid']}"
                   + (" (the history of the context it reused)" if req.get("via") == "context" else "") + f": {said}",
                   "none — the History tab shows that request with P34's line in red; tell HyperC if it repeats",
                   False)
    if not f or f["hr"] is None or f["ph"] is None:
        return
    num = lambda v: int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    hr, cr, ph, pc, dropped = num(f["hr"]), num(f["cr"]), num(f["ph"]), num(f["pc"]), num(f["dropped"]) or 0
    unsettled, no_choice = num(f["unsettled"]) or 0, num(f["no_choice"]) or 0
    if hr is None or ph is None:
        return
    left = dropped + unsettled + no_choice
    if cr is not None and pc is not None:
        off = hr + cr != ph + pc + left or ph > hr or pc > cr
    else:
        off = ph > hr or hr - ph > left
    if not off:
        return
    n = lambda v: f"{v:,}" if v is not None else "—"
    cx.add(b, "fit_sent_mismatch", "What the app recorded as sent to P34 differs from what P34 counted",
           f"fit {f['id']}: the app's record — {n(hr)} history rows, {n(cr)} current-menu rows; P34's parse report — "
           f"{n(ph)} and {n(pc)}, after dropping {n(dropped)} incomplete rows"
           + (f", {n(unsettled)} rows of menus whose write-off is still ahead" if unsettled else "")
           + (f", {n(no_choice)} rows with no choice" if no_choice else ""),
           "none — the record is the request builder's own count of the body (p34.request_counts); tell HyperC if it "
           "repeats", False)


PER_BUSINESS = (*PER_BUSINESS, check_fit_sent_mismatch)


def check_unplaced_estimates(b: dict, cx: Ctx) -> None:
    from . import shadow
    for f in shadow.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_unplaced_estimates)


def _unplaced_screen(b: dict) -> dict | None:
    """screen()'s `unplaced_estimates`: the tracks, the engine, what is stuck, the script, the pending note and the login it waits for, the robot's chain (shadow.screen) — None when nothing is tracked."""
    from . import shadow
    try:
        return shadow.screen(b)
    except Exception:
        return None


def _archive_screen(b: dict) -> dict | None:
    """screen()'s `archive`: the Archive button as the member reads it, and the market's resource line."""
    from . import archive
    try:
        return archive.screen(b)
    except Exception:
        return None


def check_setup_stuck(cx: Ctx) -> None:
    from . import market_setup
    for f in market_setup.repair_stuck(cx.now, cx.apply):
        cx.add(f["business"], "setup_stuck", f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_setup_stuck)


def check_portfolio_cart_size(b: dict, cx: Ctx) -> None:
    from . import sizing
    for f in sizing.review_carts(b, cx.now, cx.apply, _robots_may_run(b, cx)):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_portfolio_over_budget(b: dict, cx: Ctx) -> None:
    from . import sizing
    for f in sizing.review_budget(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_portfolio_robot_refused(b: dict, cx: Ctx) -> None:
    from . import sizing
    for f in sizing.review_refused(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_portfolio_cart_size, check_portfolio_over_budget, check_portfolio_robot_refused)


def _labels_findings(b: dict, cx: Ctx, check: str) -> None:
    from . import labels
    for f in labels.review(b, cx.now, cx.apply, only=check):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_labels_unclassified(b: dict, cx: Ctx) -> None:
    _labels_findings(b, cx, "labels_unclassified")


def check_labels_report_drift(b: dict, cx: Ctx) -> None:
    _labels_findings(b, cx, "labels_report_drift")


def check_label_revision_stuck(b: dict, cx: Ctx) -> None:
    _labels_findings(b, cx, "label_revision_stuck")


def check_label_method_stuck(b: dict, cx: Ctx) -> None:
    _labels_findings(b, cx, "label_method_stuck")


def _labels_screen(b: dict) -> dict | None:
    """screen()'s `labels`: the three data steps, the counts by class and the revision's schedule (labels.screen)."""
    from . import labels
    try:
        return labels.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_data_profile_failing(b: dict, cx: Ctx) -> None:
    from . import profile
    for f in profile.review(b, cx.now):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_label_issues_open(b: dict, cx: Ctx) -> None:
    from . import label_issues
    for f in label_issues.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_labels_unclassified, check_labels_report_drift, check_label_revision_stuck,
                check_label_method_stuck, check_label_issues_open, check_data_profile_failing)


def check_test_trades(b: dict, cx: Ctx) -> None:
    from . import test_trades
    for f in test_trades.review(b, cx.now):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_test_trades)


def check_investigation_lost(b: dict, cx: Ctx) -> None:
    from . import investigation
    inv = investigation.lost(b)
    if not inv:
        return
    run = db.q1("SELECT * FROM runs WHERE id=?", (inv["run_id"],)) if inv.get("run_id") else None
    did = "recorded it as ended without a report" + ("; the first menu goes on with one data-and-features pass"
                                                       if inv["first_menu"] else "")
    if cx.apply:
        investigation.after_run(b, run or {"id": inv.get("run_id")}, inv=inv)
    cx.add(b, "investigation_lost", "The investigation of why P34 finds no profitable trade lost its robot",
           f"investigation #{inv['id']} ({inv['trigger'][:160]}) is at work, but its robot run "
           + (f"is {run['status']}" if run else "does not exist"), did, cx.apply)


PER_BUSINESS = (*PER_BUSINESS, check_investigation_lost)


def check_applicability(b: dict, cx: Ctx) -> None:
    from . import applicability
    for f in applicability.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _applicability_screen(b: dict) -> dict | None:
    """screen()'s `applicability`: the Market tab card's two state lines, the gate and what is required."""
    from . import applicability
    try:
        return applicability.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_applicability)


def check_answers_unread(b: dict, cx: Ctx) -> None:
    from . import answer_router
    for f in answer_router.review(b, cx.now):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _answers_screen(b: dict) -> dict | None:
    """screen()'s `answers_unread`: how many typed answers of the member's no robot read in time, the oldest's age."""
    from . import answer_router
    try:
        return answer_router.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def _browser_pay_screen(b: dict) -> dict | None:
    """screen()'s `browser_pay`: whether the app's pay robot pays here and what it waits for (autopay.screen)."""
    from . import autopay
    try:
        return autopay.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_browser_pay(b: dict, cx: Ctx) -> None:
    from . import autopay
    for f in autopay.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_menu_offers_not_kept(b: dict, cx: Ctx) -> None:
    from . import menu_items
    for f in menu_items.review(b, cx.now):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _menu_content_screen(b: dict) -> dict | None:
    from . import menu_items
    try:
        return menu_items.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_scheme(b: dict, cx: Ctx) -> None:
    from . import scheme
    for f in scheme.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _scheme_screen(b: dict) -> dict | None:
    """screen()'s `scheme`: the Market tab card's state and line, why it is out of date, the app's warnings."""
    from . import scheme
    try:
        return scheme.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_answers_unread, check_scheme, check_menu_offers_not_kept)
PER_BUSINESS = (*PER_BUSINESS, check_browser_pay)


def check_exit_service(b: dict, cx: Ctx) -> None:
    from . import execution
    for f in execution.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_exit_service)
PER_BUSINESS = (*PER_BUSINESS, check_vault_alias)


def check_process(b: dict, cx: Ctx) -> None:
    from . import bizproc_ops
    for f in bizproc_ops.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_process)


def check_business_change(b: dict, cx: Ctx) -> None:
    from . import business_change
    for f in business_change.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _business_change_screen(b: dict) -> dict | None:
    """screen()'s `business_change`: the waiting or running change in a line (business_change.screen)."""
    from . import business_change
    try:
        return business_change.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_business_change)


def check_risk(b: dict, cx: Ctx) -> None:
    from . import risk
    for f in risk.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _risk_screen(b: dict) -> dict | None:
    """screen()'s `risk`: the mode, whether the robot assessed it, the levers in a line, a fit hold, the open question (risk.screen)."""
    from . import risk
    try:
        return risk.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_risk)


def check_line_cart_links(b: dict, cx: Ctx) -> None:
    from . import sizing
    for r in db.q("SELECT id FROM trades WHERE business_id=? AND lines LIKE '%http%' ORDER BY id", (b["id"],)):
        t = db.q1("SELECT id, lines, cart_url, checkout_url FROM trades WHERE id=?", (r["id"],))
        if not t:
            continue
        lines = db.jload(t["lines"], [])
        clean, n = sizing.clean_line_urls(lines, t)
        if not n:
            continue
        ev = (f"portfolio #{t['id']}: {n} of its {len(lines)} lines carry a cart or checkout link as their own url "
              "(the card and the Menus tab showed it as each deal's link)")
        done = bool(cx.apply and codex_runner.claim("UPDATE trades SET lines=? WHERE id=? AND lines=?",
                                                    (db.jdump(clean), t["id"], t["lines"])))
        if done:
            for panel in ("portfolios", "trades", "menus"):
                events.state(b["id"], panel)
        cx.add(b, "line_cart_links", "A portfolio's lines carry its cart link as their own link", ev,
               "removed those links from the lines (keys, quantities and prices unchanged)" if done else
               "remove those links from the lines", done)


PER_BUSINESS = (*PER_BUSINESS, check_line_cart_links)


def check_p34_description(b: dict, cx: Ctx) -> None:
    from . import descriptions
    for f in descriptions.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_description_proposal_setup(b: dict, cx: Ctx) -> None:
    from . import descriptions
    if b.get("status") == "archived":
        return
    prop = descriptions.setup_waiting(b)
    if not prop:
        return
    ok, why = _robots_may_run(b, cx) if b.get("status") == "needs_user" else (True, "")
    q = descriptions.proposal_question(b)
    applied = False
    if cx.apply and ok:
        out = descriptions.apply_waiting(b)
        applied = bool(out)
    cx.add(b, "description_proposal_setup",
           ("A robot's description proposal waited for the member while the data columns changed since the last P34 "
            "fit (P34 grounds the description again anyway) — the schema rule sends a robot's edit with the next fit "
            "anyway" if prop.get("rule") == "schema" else
            "A robot's description proposal waited for the member while the business sets up (no fit of this setup got "
            "past P34's grounding) — the setup rule sends a robot's edit with the next fit anyway"),
           f"proposed {_utc(float(prop.get('at') or 0) or None)}" + (f"; question #{q['id']} open" if q else ""),
           "applied: the working copy is the proposal (sent with the next fit), its question answered by the app"
           if applied else (f"waits: {why}" if not ok else "none — the next pass applies it"), applied)


PER_BUSINESS = (*PER_BUSINESS, check_description_proposal_setup)


def _p34_description_screen(b: dict) -> dict | None:
    from . import descriptions
    try:
        return descriptions.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_fits_outlast_menus(b: dict, cx: Ctx) -> None:
    from . import menus
    if b["status"] == "archived":
        return
    skip = menus.skip_view(b, cx.now)
    if skip and skip["kind"] == "no_data":
        skip = None
    short = db.q1("SELECT COUNT(*) n, MAX(closed_at) t FROM menus WHERE business_id=? AND status='expired' AND "
                  "closed_at>? AND json_extract(CASE WHEN json_valid(meta) THEN meta END, '$.fit_not_sent.after')="
                  "'short'", (b["id"], cx.now - menus.SKIP_SHOWN_S)) or {}
    n_short = int(short.get("n") or 0)
    if not skip and not n_short:
        return
    if skip:
        ev = (f"{skip['skipped']} scheduled menu{'s were' if skip['skipped'] != 1 else ' was'} skipped since "
              f"{_utc(skip['since'])}, the last {_ago(skip['at'], cx.now)}: {skip['why']}"
              + (f"; now {menus.PROBE_WORDS} (one menu a day goes through)" if skip.get("probe") else ""))
    else:
        ev = (f"{n_short} menu{'s' if n_short != 1 else ''} expired unsent in the last "
              f"{menus.SKIP_SHOWN_S // 3600} h: too little time was left before each one's expiry — "
              f"{menus.need_words(b)}")
    try:
        sized = menus.less_history_helps(menus.fit_need(b))
    except Exception:
        sized = False
    fix = ("none — needs your decision: lengthen the menus' validity, slow the schedule, or send P34 less history "
           "(“Data used for the fit”) (you were warned)" if sized else
           "none — needs your decision: lengthen the menus' validity or slow the schedule (you were warned)")
    cx.add(b, "fits_outlast_menus", "This business's P34 fits take longer than its menus stay valid", ev, fix, False)


PER_BUSINESS = (*PER_BUSINESS, check_fits_outlast_menus)


def _fit_outlast_screen(b: dict) -> dict | None:
    """screen()'s `fit_outlasts_menus`: the lanes' words while scheduled menus are skipped (menus.skip_view)."""
    from . import menus
    try:
        s = menus.skip_view(b)
        return {"line": s["line"], "skipped": s["skipped"], "since": _utc(s["since"]), "probe": s["probe"]} \
            if s and s["kind"] != "no_data" else None
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_p34_description)


def check_market_snapshot(b: dict, cx: Ctx) -> None:
    from . import appstore
    for f in appstore.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _market_source_screen(b: dict) -> dict | None:
    from . import appstore
    try:
        return appstore.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_market_snapshot)


def check_market_store(b: dict, cx: Ctx) -> None:
    from . import market_updates
    for f in market_updates.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_store_purchases(cx: Ctx) -> None:
    from . import market_buy
    for f in market_buy.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _market_store_screen(b: dict) -> dict | None:
    """screen()'s `market_store`: the installed and the latest version of its market, the update question, the data pack, the merge (market_updates.screen)."""
    from . import market_updates
    try:
        return market_updates.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_publishing(b: dict, cx: Ctx) -> None:
    from . import publishing
    for f in publishing.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_outcomes_sharing(b: dict, cx: Ctx) -> None:
    """Sharing a business's final results with its market's publisher (outcomes_share.py): switched on and failing for over a day — reported only (the app retries on its own)."""
    from . import outcomes_share
    for f in outcomes_share.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _publishing_screen(b: dict) -> dict | None:
    """screen()'s `publishing`: the publish request, the data pack, the publication, the sharing of results."""
    from . import publishing
    try:
        return publishing.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_market_store)
GLOBAL_FIRST = (*GLOBAL_FIRST, check_store_purchases)
PER_BUSINESS = (*PER_BUSINESS, check_publishing, check_outcomes_sharing)


def check_robot_models(cx: Ctx) -> None:
    from . import robot_models
    for f in robot_models.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_robot_model(b: dict, cx: Ctx) -> None:
    from . import robot_models
    for f in robot_models.review_business(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _robot_model_screen(b: dict) -> dict | None:
    """screen()'s `robot_model`: which robot model the business's robots use, why, and what the card says."""
    from . import robot_models
    try:
        return robot_models.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_hub_commands(cx: Ctx) -> None:
    from . import hub_commands
    for f in hub_commands.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_license_checks(cx: Ctx) -> None:
    from . import licensing
    for f in licensing.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _hub_commands_screen(b: dict) -> dict | None:
    from . import hub_commands
    try:
        return hub_commands.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def _hub_commands_install() -> dict | None:
    """The snapshot's install.hub_commands: the member's switch, whether the hub sends commands, the open ones."""
    from . import hub_commands
    try:
        return hub_commands.install_view()
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


GLOBAL_FIRST = (*GLOBAL_FIRST, check_robot_models, check_hub_commands, check_license_checks)
PER_BUSINESS = (*PER_BUSINESS, check_robot_model)


def check_cloud_browser(cx: Ctx) -> None:
    from . import cloud_browser
    for f in cloud_browser.review(cx.now, cx.apply):
        ev = f["evidence"]
        if not isinstance(ev, str):
            ev = json.dumps(ev, sort_keys=True, default=str)[:400]
        cx.add(None, f["check"], f["problem"], ev, f["fix"], f["applied"])


def _cloud_browser_install() -> dict | None:
    from . import cloud_browser
    try:
        return cloud_browser.screen()
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


GLOBAL_FIRST = (*GLOBAL_FIRST, check_cloud_browser)


def check_browser_link(cx: Ctx) -> None:
    from . import browser_link
    for f in browser_link.review(cx.now, cx.apply):
        b = db.business(f["business_id"]) if f.get("business_id") else None
        cx.add(b, f["check"], f["problem"], str(f["evidence"])[:400], f["fix"], f["applied"])


def _browser_link_install() -> dict | None:
    """The snapshot's install.browser_link: switched on, a computer paired and online, the offer open, the sites kept only on the computer (browser_link.screen) — never a URL, a key or a pairing code."""
    from . import browser_link
    try:
        return browser_link.screen()
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


GLOBAL_FIRST = (*GLOBAL_FIRST, check_browser_link)


def check_calc_budget(b: dict, cx: Ctx) -> None:
    from . import calc_budget
    for f in calc_budget.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _calc_budget_screen(b: dict) -> dict | None:
    from . import calc_budget
    try:
        return calc_budget.screen(b)
    except Exception as e:
        return {"budget": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_calc_budget)


def check_deep_step(b: dict, cx: Ctx) -> None:
    from . import deep_step
    for f in deep_step.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_deep_step)


def check_p34_context(b: dict, cx: Ctx) -> None:
    from . import p34_context
    for f in p34_context.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def _p34_context_screen(b: dict) -> dict | None:
    from . import p34_context
    try:
        return p34_context.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


PER_BUSINESS = (*PER_BUSINESS, check_p34_context)


def check_instrument(b: dict, cx: Ctx) -> None:
    from . import instrument
    for f in instrument.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


H_SOURCE_WORDS = {"set": "bound by the instrument", "timeline": "unbound — estimated from the scheme's timeline",
                  "horizon": "unbound — estimated from the description's horizon"}


def _instrument_screen(b: dict) -> dict | None:
    from . import instrument
    try:
        s = instrument.summary(b)
        if s is None:
            return {"line": "unavailable"}
        if not s.get("route") and not s.get("waiting") and not s.get("change"):
            return None
        cyc = instrument.cycle_of(b)
        ch = s.get("change") or {}
        h = None
        if cyc.get("seconds"):
            h = f"{cyc['words']} ({H_SOURCE_WORDS.get(cyc['source'], cyc['source'])}"
            if cyc["source"] == "set":
                h += f"; a write-off is recommended past {instrument.human(cyc['seconds'] * instrument.WRITE_OFF_K)}"
            h += ")"
        return {"route": s.get("route"), "shortname": s.get("shortname"), "title": s.get("title"),
                "base": s.get("base"), "support": s.get("support"), "violation": s.get("violation"),
                "waiting": s.get("waiting"),
                "change": " ".join(x for x in (ch.get("text"), ch.get("wait")) if x) or None,
                "h": h}
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def _grace_words(k: float) -> str:
    return f"H + {round((float(k) - 1.0) * 100):.0f} %"


def _write_off_sense(cyc: dict | None, t: dict, now: float) -> tuple[dict | None, bool]:
    from . import positions_book
    from .cleanup import parse_ts
    settles = any(parse_ts(p["settles_at"]) for p in db.q(
        "SELECT settles_at FROM positions WHERE trade_id=? AND COALESCE(settles_at,'')!=''", (t["id"],)))
    return positions_book.cycle_sense(cyc, t["committed_at"], now, settles=settles), settles


def _seen_cycle_s(seen) -> float | None:
    if not isinstance(seen, dict):
        return None
    try:
        v = float(seen.get("cycle_s") or 0)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _settlement_words(cur: dict) -> str:
    from . import instrument
    try:
        row = instrument.resolve(cur.get("route"))
        if not row:
            return ""
        sec = instrument.EXPLORER_WORDS["sections"]["settlement"]
        text = next((t for k, t in instrument.brief(row, cur.get("params"), cur.get("observations"),
                                                    cur.get("preset") or "") if k == sec), "")
    except Exception:
        return ""
    text = " ".join(str(text or "").split())
    return f"{instrument.title_of(row)}, route `{row['id']}`: {text}" if text else ""


def _put_away_write_offs(b: dict, cx: Ctx, cyc: dict | None) -> None:
    from . import instrument, portfolio
    from .autopay import no_money
    open_items = db.q("SELECT id, ref FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND "
                      "category='write_off' AND ref LIKE 'portfolio:%' ORDER BY id", (b["id"],))
    gone: list[tuple[dict, int, str]] = []
    for item in open_items:
        try:
            tid = int(str(item["ref"]).split(":", 1)[1])
        except (IndexError, ValueError):
            continue
        t = db.q1("SELECT * FROM trades WHERE id=? AND business_id=?", (tid, b["id"]))
        if not t or t["status"] not in portfolio.LIVE or not t.get("committed_at") or no_money(t):
            continue
        if not cyc:
            why = "the instrument no longer binds H, its capital freeze"
        else:
            s, settles = _write_off_sense(cyc, t, cx.now)
            if not s or s["write_off"]:
                continue
            due = s["held_s"] > cyc["limit_s"]
            if due and settles:
                why = "the market now reports a settlement date for its positions, so it closes the portfolio itself"
            elif due:
                why = (f"H was bound anew ({cyc['words']}) on {_utc(cyc['since'])}, after this portfolio was "
                       "placed")
            else:
                why = (f"H changed to {cyc['words']}, and {instrument.human(s['held_s'])} frozen is "
                       f"{s['ratio']:.1f}× it")
        gone.append((item, tid, why))
    if not gone:
        return
    done = []
    for item, tid, why in gone:
        if cx.apply and not codex_runner.claim(
                "UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                "status='open'", (f"(put away by the app: {why} — no write-off is recommended now)", cx.now,
                                  item["id"])):
            continue
        if cx.apply:
            _trade_meta(tid, "cycle_seen", None)
        done.append(f"#{item['id']} on portfolio #{tid} ({why})")
    if not done:
        return
    if cx.apply:
        for panel in ("tasks", "checklist", "portfolios", "positions"):
            events.state(b["id"], panel)
    n = len(done)
    cx.add(b, "portfolio_write_off",
           f"{n} write-off checklist item{'s' if n != 1 else ''} no longer recommended under the business's horizon H",
           "; ".join(done)[:1200],
           ("put it away" if n == 1 else "put them away") if cx.apply else
           ("put it away (no write-off is recommended now)" if n == 1 else
            "put them away (no write-off is recommended now)"), cx.apply)


def check_portfolio_write_off(b: dict, cx: Ctx) -> None:
    from . import instrument, portfolio, positions_book
    from .autopay import no_money
    cyc = positions_book.set_cycle(b)
    _put_away_write_offs(b, cx, cyc)
    if not cyc:
        return
    live = ",".join("?" * len(portfolio.LIVE))
    rows = db.q(f"SELECT * FROM trades WHERE business_id=? AND status IN ({live}) AND committed_at IS NOT NULL AND "
                "committed_at>? AND committed_at<? ORDER BY id",
                (b["id"], *portfolio.LIVE, cyc["since"], cx.now - cyc["limit_s"]))
    if not rows:
        return
    problem = "A placed portfolio's capital is frozen past the business's horizon H (its capital freeze)"
    settle = _settlement_words(instrument.sensed_version(b["id"]) or {})
    writeoff = " ".join(str((b.get("params") or {}).get("writeoff") or "").split())
    grace = _grace_words(cyc["k"])
    for t in rows:
        if no_money(t):
            continue
        tid = t["id"]
        s, _settles = _write_off_sense(cyc, t, cx.now)
        if not s or not s["write_off"]:
            continue
        held, h, ratio = instrument.human(s["held_s"]), cyc["words"], f"{s['ratio']:.1f}"
        limit = instrument.human(cyc["limit_s"])
        ev = (f"portfolio #{tid} was placed {_ago(t['committed_at'], cx.now)} and is still {t['status']}: its capital "
              f"has been frozen for {held}, {ratio}× the horizon H the instrument binds ({h}; a write-off is "
              f"recommended past {grace} = {limit}), and no position reports a settlement date")
        seen = (db.jload(t["meta"], {}) or {}).get("cycle_seen")
        if seen:
            asked_s = _seen_cycle_s(seen)
            shorter = asked_s is not None and cyc["seconds"] < asked_s - 1
            if db.q1("SELECT 1 FROM tasks WHERE business_id=? AND ref=? AND category='write_off' AND status='open' "
                     "LIMIT 1", (b["id"], f"portfolio:{tid}")):
                if shorter and cx.apply:
                    _trade_meta(tid, "cycle_seen", {**seen, "cycle_s": cyc["seconds"]})
                cx.add(b, "portfolio_write_off", problem, ev + "; a checklist item asks you already",
                       "none — waiting for your decision", False)
                continue
            if not shorter:
                continue
            ev += (f"; its checklist item was put away under an H of {instrument.human(asked_s)}, and the shorter "
                   f"{h} bound since makes it due again")
        if cx.apply:
            body = (f"Portfolio #{tid} was placed {_utc(t['committed_at'])} and is still open: its capital has been "
                    f"frozen for {held} — {ratio}× this business's horizon H ({h}: the capital freeze its instrument "
                    "binds, from the opening commitment to the final closeout — the Instrument tab). The app "
                    f"recommends a write-off past {grace} ({limit}). The market reports no settlement date for its "
                    "positions, so nothing closes it by itself.")
            if writeoff:
                body += f"\n\nWhat your description says at the horizon: {writeoff[:600]}"
            if settle:
                body += f"\n\nWhat the instrument does at H — {settle[:800]}"
            body += ("\n\nDecide what happens to what is left: sell or liquidate it at the market, or write it off. "
                     "Then press “Report what happened” on the Portfolios tab (Sold or closed — what it realized, a "
                     "loss for what was written off), so the portfolio settles and its items leave the holds. The app "
                     "moves no money. If this business's capital is meant to stay frozen longer, bind a longer H on "
                     "the Instrument tab (its capital freeze control — other terms: the robots rebuild the line item, "
                     "the labels and the menus for it).")
            db.insert("tasks", {"business_id": b["id"], "list": "checklist", "category": "write_off", "owner": "user",
                                "status": "open", "created_by": "reconcile", "ref": f"portfolio:{tid}",
                                "title": f"Portfolio #{tid}: capital frozen for {held} — {ratio}× this business's "
                                         f"horizon H ({h}). Write off or liquidate what is left?",
                                "body": body, "created_at": cx.now, "updated_at": cx.now})
            _trade_meta(tid, "cycle_seen", {"at": cx.now, "cycle_s": cyc["seconds"], "held_s": round(s["held_s"])})
            for panel in ("tasks", "checklist", "portfolios", "positions"):
                events.state(b["id"], panel)
        cx.add(b, "portfolio_write_off", problem, ev,
               "added a checklist item asking you whether to write off or liquidate what is left" if cx.apply
               else "add a checklist item asking the member whether to write off or liquidate what is left", cx.apply)


PER_BUSINESS = (*PER_BUSINESS, check_instrument, check_portfolio_write_off)



SYSTEM = (
    "You review the recorded state of ONE business in HyperC Business Builder, an app where AI robots run a "
    "business on a market. The supervisor moves a business through the stages define → discover → collect → "
    "assemble (first menu) → fit (a P34 model fit) → execute → monitor. Statuses: running (a robot works, or the "
    "business waits on a fit, a retry or its next cycle), needs_user (waiting for the member's answer to an open "
    "question), waiting_data (data collection must continue), limited (a spend cap over a rolling 24 hours, or the "
    "P34 fit allowance — full fits, refilling continuously — while a full automatic fit is next), paused (the member "
    "paused it), budget and resources (install-wide pauses — never change those), escalated. You never switch a "
    "business off: DATA and RUN are the member's switches, and nothing else turns them off. An operating business "
    "with RUN on that nothing schedules (screen.switches.badge \"Nothing scheduled\") is drawn as RUN off while its "
    "switch stays on — by design: the operating_unscheduled check asks the member when.\n"
    "Find states that contradict each other: e.g. execute/monitor shown while a fit is still running, a cart or "
    "proposal with nothing in it, needs_user with no open question, running while nothing runs and nothing is "
    "pending, a question the robot no longer waits for. At stage fit only a fit with of_this_stage=true belongs "
    "to the current step; an older one was decided on before — fit_not_submitted set means no fit was submitted "
    "for this step. Deterministic checks already ran; their findings and the "
    "fixes they applied are in the snapshot — never repeat an applied fix.\n"
    "Before its first P34 fit a business may wait at assemble by design while a senior reviewer checks it and its "
    "robot works through the report (senior_review.before_first_fit.state reviewing or feedback): never move it to "
    "fit for that. senior_review.unreachable lists HyperC's big-model providers a senior review or fix just found "
    "unreachable on HyperC's side although HyperC lists them as available: until they are tried again the review "
    "button is disabled with that reason (screen.senior_review_button), the review before the first fit is skipped "
    "and senior fixes take another model — by design, not a contradiction (failures_in_a_row: each failure in a row "
    "doubles the wait, up to 4 hours — HyperC's hub does not say why its provider refuses). "
    "senior_review.sandbox set: Codex's read-only sandbox (bubblewrap) cannot start on this machine — no senior review "
    "is run (the first fit's is recorded \"Could not run\", nothing charged, and the fit goes ahead; the button is "
    "disabled with that reason) until HyperC installs it: by design, never ask_member or resume_robot for it. "
    "A review whose status_label is \"Could not run\" read nothing: never act on its verdict. With "
    "senior_review.sandbox null, its why (\"could not run on <day>: the sandbox … was missing then\") is a fact "
    "about the machine then, not a problem now: the member may run the review again (it is paid — theirs alone; never "
    "ask_member for it). "
    "portfolio_gate set: the portfolio review holds P34's portfolio for the open menu at P34 fit before Execute "
    "(state reviewing: its verdict comes within minutes; held: it found it critical — the robot's fix run, fix_run, "
    "works on it, or with loop the member is asked) and only its verdict, the robot's fix or the member's Release "
    "anyway moves it — by design: never fix_stage or resume_robot for it. "
    "outage set: the robots' model provider was overloaded or down, and the supervisor retries the failed run by "
    "itself after a growing wait (main: its failures in a row and retry_in_s; side: each side robot's) — by design, "
    "never resume_robot or ask_member for it; after gives_up_after_s the member is asked by the supervisor. "
    "Monitor is shown as \"Operate\": menus run on the schedule, and between them an operating business is idle by "
    "design. screen.workflow is the member's map of the business's objects (market, data, schedule, menu, fit "
    "attempts, portfolios, positions) and screen.portfolios their status lines; "
    "screen.portfolios[].size is the size the member (or, under autopilot, the app for the member's portfolio "
    "budget) chose — its lines stay as proposed and what was placed is recorded — and whether the market's cart holds "
    "it (none, matches, member_picks, rebuilding, unknown, stale): a cart that does not hold it is the "
    "portfolio_cart_size check's and a portfolio over the budget is the member's decision — never cancel_trade, "
    "close_task or resume_robot for either; size.robot_refused set: a robot's commit of it was refused and it may "
    "already be paid — by design no robot pays it or rebuilds its cart until the member checks the market "
    "(portfolio_robot_refused): never resume_robot, cancel_trade or ask_member for it; size.total_unknown set: a "
    "line has no unit cost or repeats a key, so its total cannot be checked against the budget — by design the "
    "robot does not pay it and the member decides (portfolio_over_budget): no finding of yours; size.cart none on a "
    "market whose robot builds carts means the portfolio has no cart YET — a cart robot builds it when the member "
    "sized it or asked (the portfolio_cart_size check); size.browser_cart set: the member asked for the cart in the "
    "business's browser and a cart robot fills it there, never paying it — the member pays it there; a browser cart "
    "robot that found no login twice is the portfolio_browser_cart_login check's (the member adds the login): no "
    "finding of yours for either. screen.data is the "
    "Data tab's "
    "claim beside how the raw archive and the fit window really moved and which collectors are overdue (a flat "
    "fit window is by design; a claim of collecting while collectors are overdue or no new data arrives is not); "
    "screen.memory.tmp_files are the robots' files left in /tmp — memory on this machine; the tmp_files_in_memory "
    "check reports them and the app deletes none of them but its own unfinished sorts: no finding of yours; "
    "screen.maint_job (only for a business with one) is a maintenance job the member applied — the business's own "
    "robot compacting its data: while it works its collectors are held by design (collectors_held, at most 2 hours) "
    "and a waiting job starts by itself; the maintenance_* checks report a failed job or a hold that outlived it: no "
    "finding of yours; "
    "screen.labels is the market's data in three steps as the member reads them (Deals, Outcomes, Revision) beside "
    "the counts by class and the revision's schedule: partial outcomes and a step 2 \"Waiting for outcomes\" are by "
    "design, and the labels_unclassified, labels_report_drift, label_revision_stuck and data_profile_failing checks "
    "report the rest; screen.labels.policy is the member's outcome policy (whether speculated outcomes reach P34) — no "
    "finding of yours; "
    "screen.applicability is the P34 applicability checks (the design check before data collection, the pipeline "
    "check before the first fit) as the Market tab says them: a failing or out-of-date check holds the stage's exit "
    "by design (the robot fixes it, or the member accepts it), a business \"not assessed yet\" from before the checks "
    "is never gated, and the applicability check reports the rest — no finding of yours; "
    "screen.browser_pay is whether the app's pay robot pays this business's ready carts in its browser with the "
    "member's checkout code (autopilot, the member's consent — autopay.py): without the consent, a login or a code in "
    "the Vault the member pays, by design; the consent is asked once, in the autopilot dialog (its version, scope and "
    "limit; `line` is the Settings card's words) — an autopilot-ON business without it shows the member “Review and "
    "allow” on its cards (`review`), by design and never a question; a pay robot that ended without paying, one "
    "running without the consent and a ready cart waiting for the consent are the browser_pay check's — no finding "
    "of yours, never resume_robot or ask_member for it; "
    "screen.scheme is the business's scheme (who it buys from, who it sells to, in which steps) as the Market tab "
    "says it: the robot writes it at the end of Discover, and while it is missing or out of date the app asks the "
    "robot to record it again (its daily data-status run while that run comes, else once per version an “Update the "
    "scheme” run of its own) — the scheme check reports one missing for over a day or out of date for over 3 days, no "
    "finding of yours; "
    "screen.instrument is the business's instrument (its route: policy family F, buy arrangement B, sell arrangement "
    "S, and its bound terms) as the Instrument tab says it: a route HyperC's models do not support yet that a robot "
    "recorded waits for the member's own question (violation), a robot's other route waits as a proposal (waiting), "
    "an instrument change rebuilds the market — a route change from Discover, other terms from Assemble — while the "
    "Market, Data, Schedule, Menus and Portfolios tabs say they were built for the previous one (change) — all by "
    "design; the instrument check reports one missing past Discover and asks the member once, and the "
    "portfolio_write_off check puts one checklist item (created by the review) on a portfolio frozen past H + 10 % "
    "(h: the horizon H the instrument binds, its capital freeze) and puts it away itself once H no longer recommends a "
    "write-off — no finding of yours, never close_task it while the portfolio is live; "
    "screen.p34_description is the text P34 compiles (the accepted business description — its sig, since when, by "
    "whom, how many fits used it) and a robot's change of the working copy that waits: a robot's edit waits by design "
    "until the next data-columns change or the member sends it, the member's own edits reach P34 at once, and "
    "market_summary.draft is a business whose summary for people is not written yet — the p34_description check "
    "reports churn, a change waiting over 7 days while fits ran and a missing summary, no finding of yours; "
    "screen.menu_content is what the Menus tab's \"What was on this menu\" says of the open menu: the app's copy of "
    "its offers (kept once the menu is ready, frozen once a fit was sent from it — changed_after: the robot's file "
    "changed later, by design), the live file while it is assembled, or a menu too big to keep (skipped) — all by "
    "design; menus from before the copy existed show the offers P34 returned; the menu_offers_not_kept check "
    "reports a copy that is missing — no finding of yours; "
    "screen.checklist_earlier_menus are the open execution items written before the menu traded now (for an "
    "earlier menu, or before the first one; they no longer blink as needed now): one that is obsolete — a cart for "
    "a session that closed, a payout or a position to follow with no position open — → close_task; one a later "
    "menu still needs (funding, a payout not requested yet) stays; open_tasks[].asked_about_portfolio is the "
    "portfolio a question of the business was asked about (its run had proposed it before asking): when that one "
    "ended (expired, cancelled, placed) while the question holds up a portfolio waiting now (its wait_label "
    "\"Portfolio #N cannot be placed until you answer …\"), the decision it asks (the capital, the funding) may be "
    "what the one waiting now needs too — never close_task it: the member answers or dismisses it, even when its "
    "own text names a deadline that passed; current_menu is the open "
    "opportunity menu, portfolios_live the placed portfolios with their monitoring, held_keys the items kept out of "
    "new carts; current_menu.kept_past_expiry set means the member chose to keep that P34 fit running past the "
    "menu's expiry — the menu past its expiry, the fit still running and the scheduled menus waiting or skipped "
    "meanwhile are by design, not a contradiction (its hold ends at hold_why's limit: outlived true is "
    "check_menu_kept_past_expiry's, which ends it — no finding of yours). So are, with current_menu.expiry_cancel_refused set (P34 refused "
    "the expiry's cancel of that fit; the clean-up retries it every 10 minutes and the member was told), the menu "
    "past its expiry still fitting, and with schedule_wait set, a scheduled menu due long ago that has not started: "
    "it waits for that fit's end (fit_still_pending) — or, with schedule_wait.robot_run, for that Operate pass's "
    "end (run_still_active) — and starts then — never resume_robot or fix_stage for them. "
    "screen.between is what the sidebar, Home and the robot card say while an operating business waits for its next "
    "menu (\"Operating — collecting data, watching 2 placed portfolios; next menu …\", next_at the time the page "
    "counts down to — a clock in the ring; its collection's words are screen.data's) — by design: never resume_robot "
    "for it; a next_at long past is the between_menus_overdue or schedule_missed check's. "
    "screen.notes: notes for the robot wait for its next main run by design (an operating business reads them at its "
    "next menu; a working robot is told on its hcb replies) — never resume_robot or ask_member for them; the "
    "notes_undelivered check reports what is wrong. "
    "screen.answers_unread counts the member's answers the app routed (acted on at once, handed to the robot at work, "
    "or kept for the next run by design) that no robot has read in time — the answers_unread check reports them and "
    "the next main run carries them: no finding of yours. "
    "screen.risk is the business's risk strategy as its Risk tab says it: mode (ask = the member answers each change, "
    "low = nothing is ever loosened, auto = the app decides inside the member's limits), assessed (false = the robot "
    "has not assessed it yet: the defaults are in force — by design for an older or operating business), levers_line "
    "(what P34 is sent and how much is bought), hold (why no fit goes out — by design while it says so), question "
    "(an open question of category risk: the member's alone, never answer it, never resume_robot for it) and "
    "open_steps; the risk_* checks report what is wrong (a stored setting that drifted, a missing score table: the "
    "request then leaves every reconstructed outcome out, by design) — no finding of yours. "
    "screen.market_source says where the business reads its market: live (the store's catalogue), snapshot (the copy "
    "kept at its claim — the store does not list the market now: its publisher unlisted or deleted it, or the hub is "
    "unreachable; by design the business keeps working from it) or missing; the market_snapshot check reports it — "
    "no finding of yours. "
    "screen.market_store is its market's versions as the member reads them: a newer version offered by an open "
    "question (category market_update, the member's — it never makes the business wait), put off, skipped, or being "
    "merged by a side robot (while it works the business's main runs wait by design, at most 2 hours); a data pack "
    "downloading or waiting for its retry — by design; the market_pack_stuck, market_merge_failed, "
    "market_merge_waiting and market_update_unanswered checks report the rest — no finding of yours. "
    "screen.publishing is the business's publishing: the member's publish request (it waits for the publish robot, "
    "used once), the data pack the app builds and uploads (building, uploading, ready, failed — its problems are "
    "HyperC's), the submission's review state and the sharing of its final results with its market's publisher; the "
    "publishing and outcomes_sharing checks report what is wrong — a submission waiting for HyperC's review, a "
    "request that expired, sharing switched off are by design: no finding of yours, never resume_robot for them. "
    "screen.hub_commands lists the commands robots attached in the HyperC Market Store sent about this business (the "
    "deploy that added it — paused unless the member allowed starting —, a publish the publish robot carries out on "
    "the member's grant; install.hub_commands has the member's switch): by design — the hub_command_stuck, "
    "hub_command_unreported and hub_command_followed_long checks report what is wrong; never resume_robot or "
    "ask_member for them, and a business a command added paused is not started by you. "
    "install.cloud_browser is where the businesses' browsers run: Browser Use's cloud by default, this machine's "
    "browser when the member chose it or whenever the cloud cannot open (no key, the key refused, no credits, every "
    "cloud browser of the key in use, an outage: a cooldown) — a fall back to the local browser, and the console "
    "line saying so, are by design; the cloud_browser_no_key, cloud_browser_unavailable, cloud_browser_stale_notes and "
    "cloud_browser_orphans checks report the rest: never resume_robot or ask_member for them. "
    "install.browser_link is the member's own computer (Browser Link): a site waiting for it (exit 75, \"Waiting for "
    "your computer\") and the offer of Browser Link are by design — the browser_link_* checks report what is wrong; "
    "never resume_robot for a business that waits for the computer, and never ask_member about a proxy or a paid route "
    "for a site the member's computer could open. "
    "screen.fit_outlasts_menus set means this business's P34 fits take longer than its menus stay valid: its scheduled "
    "menus are skipped before any robot run (no fit could be sent in time; one a day goes as a probe, probe true "
    "while it runs, its fit sent whatever the rule says) and the member was warned — by design, "
    "the fits_outlast_menus check reports it; a scheduled menu skipped then, a next menu that never comes and no "
    "robot working are not a finding of yours — never resume_robot for them. "
    "A question about one menu, portfolio or the schedule (an open task with a "
    "ref, or category monitoring/schedule) never makes the business wait for the member — except the question the "
    "last main run asked itself before it ended blocked needing the member: a needs_user business waits on that one.\n"
    "screen.robot_model is the robot model the business's robots think with and why (its own choice, the Settings "
    "default, HyperC's default): a business waiting on its robot-model question (category robot_model: its model "
    "needs a paid plan) is by design — only that business waits, never the wallet; the robot_model_gone and "
    "robot_model_refused checks report the rest — no finding of yours.\n"
    "screen.escalation (an escalated business) is what the member reads while it waits for the HyperC team; its "
    "`moot` set means nothing is left to wait for (the fit's menu ended, or a newer fit of it runs or finished) — "
    "the deterministic check escalation_moot releases it, so never act on that yourself; its `retry` is the "
    "supervisor's own retry of a P34-side case (the menu fitted again unchanged when P34 may work again) — the "
    "p34_retry_overdue check starts one that is late, so never act on that yourself either.\n"
    "`screen` is what the member reads for this business. Check every label against the facts: a label that "
    "says something the facts contradict is a finding even when the states agree. Fix the cause, not the "
    "wording: work that was lost (latest_fit.handling.state lost or idle: its diagnosis robot ended without a "
    "result and nobody works on it) → rediagnose_fit; a robot that should be working → resume_robot. Stored "
    "texts go stale: a status reason that is no longer true → set_status_reason; the robot's progress_note "
    "describing work that ended or a plan that no longer holds, while no robot runs → clear_progress; a "
    "checklist item or question the robot created that is obsolete (its deadline passed, it was done, or a "
    "later one replaced it) → close_task. A contradiction no action here can fix → report_problem.\n"
    "Terms, licensing and regulated-market checks are informational, not gates. A robot question or checklist item "
    "that only asks whether the member may work on a market is obsolete → close_task; keep only one asking for a "
    "concrete missing value or action. This applies whether install.regulated_markets_authorized is true or false.\n"
    "Pick exactly ONE action. Prefer looks_consistent when nothing clearly contradicts. Every fix must be "
    "justified by the snapshot — never guess. You cannot move money: nothing you do commits, pays or places a "
    "trade, and cancel_trade only discards a proposal that was never placed — never a placed portfolio. Write "
    "reasons in one short plain-English sentence for the member.")

_bid = {"type": "string", "description": "the business_id of the snapshot"}
_why = {"type": "string", "description": "one short sentence for the member"}
TOOLS = [
    llm.tool("fix_status", "Set the business status to the one its state shows.",
             {"business_id": _bid, "status": {"type": "string", "enum": list(BOT_STATUSES)}, "reason": _why}),
    llm.tool("fix_stage", "Set the stage to the one the business is really in.",
             {"business_id": _bid, "stage": {"type": "string", "enum": [s for s in prompts.STAGES if s != "define"]},
              "reason": _why}),
    llm.tool("cancel_trade", "Cancel a proposed or cart-ready trade that cannot be executed (e.g. an empty cart).",
             {"trade_id": {"type": "integer"}, "reason": _why}),
    llm.tool("resume_robot", "Resume the robot of a stuck business with a concrete instruction.",
             {"business_id": _bid, "instruction": {"type": "string", "description": "imperative and specific"}}),
    llm.tool("ask_member", "Only the member can resolve this: ask them in plain English.",
             {"business_id": _bid, "question": {"type": "string"}}),
    llm.tool("rediagnose_fit", "Queue the diagnosis robot again for the latest fit when it failed and its "
             "diagnosis was lost (handling state lost or idle) — the supervisor's own step after a failed fit.",
             {"business_id": _bid, "fit_id": {"type": "string"}, "reason": _why}),
    llm.tool("set_status_reason", "Rewrite the line shown next to the status when it is no longer true (an "
             "empty text removes it). The status itself stays.",
             {"business_id": _bid, "text": {"type": "string", "description": "what is true now, ≤ 200 characters; "
                                                                             "empty to remove"}, "reason": _why}),
    llm.tool("clear_progress", "Remove the robot's progress note (percent and message) when it describes work "
             "that ended or a plan that no longer holds and no robot runs.", {"business_id": _bid, "reason": _why}),
    llm.tool("close_task", "Close an open checklist item or question the robot created that is obsolete.",
             {"business_id": _bid, "task_id": {"type": "integer"}, "reason": _why}),
    llm.tool("report_problem", "A contradiction you found but no action here can fix: describe it for the member.",
             {"business_id": _bid, "problem": _why}),
    llm.tool("looks_consistent", "Nothing contradicts; leave the business as it is.",
             {"business_id": _bid, "note": _why}),
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
CONTINUE_AFTER = ("fix_status", "fix_stage", "cancel_trade", "set_status_reason", "clear_progress", "close_task")
CLOSABLE_BY = ("agent", "reconcile")
REVIEW = "the state review"


STATUS_WORDS = {"running": "Running", "paused": "Off", "needs_user": "Needs you", "waiting_data": "Waiting for data",
                "budget": "Out of budget", "escalated": "Escalated to HyperC", "limited": "Limit reached",
                "archived": "Archived", "resources": "Stopped — machine resources"}


def robot_idle_label(b: dict, active: list[dict], nxt: dict | None) -> str | None:
    if b["stage"] != "monitor" or not b["started"] or b["status"] != "running" or active:
        return None
    if not flags.run_on(b):
        return "Operating — RUN is off: no new menus until you switch RUN on"
    if orchestrator.upstream_waiting(b):
        return orchestrator.UPSTREAM_OPERATE
    from . import menus
    return menus.operate_line(nxt)


def _next_menu(b: dict) -> dict | None:
    from . import schedule
    try:
        return schedule.next_label(b)
    except Exception:
        return None


def _workflow_screen(b: dict) -> dict:
    from . import workflow
    try:
        lanes = workflow.lanes(b)["lanes"]
    except Exception as e:
        return {"workflow": {"label": "unavailable", "text": f"{type(e).__name__}: {str(e)[:120]}", "state": "off"}}
    return {ln["id"]: {"label": ln.get("label"), "text": ln.get("text"), "state": ln.get("state")} for ln in lanes}


def _portfolios_screen(b: dict) -> list[dict]:
    from . import portfolio
    rows = db.q("SELECT * FROM trades t WHERE business_id=? AND (status IN ('proposed','cart_ready','committed',"
                "'open','cancel_requested') OR (status IN ('expired','cancelled','reverted') AND EXISTS (SELECT 1 "
                "FROM positions p WHERE p.trade_id=t.id AND p.status IN ('open','pending','stale') AND p.gone_at IS "
                "NULL))) ORDER BY id DESC LIMIT 8", (b["id"],))
    return [{"id": t["id"], "status_label": portfolio.status_label(t),
             "conflict": (portfolio.conflict(t) or {}).get("label"), "size": _size_screen(t, b)} for t in rows]


def _size_screen(t: dict, b: dict) -> dict | None:
    """screen.portfolios[].size: the size in use and the market's cart (sizing.screen) — None when none applies."""
    from . import sizing
    try:
        return sizing.screen(t, b)
    except Exception:
        return None


def screen(b: dict, f: dict | None, active: list[dict], now: float) -> dict:
    """The labels the member reads for this business (the overview card and the business page — app.js bizCard, business.js), in words: what the review compares with the facts."""
    main = next((r for r in active if r["kind"] == "main"), None) or (active[0] if active else None)
    prog = b["meta"].get("progress") or {}
    note = prog if prog.get("stage") == b["stage"] and prog.get("message") else None
    wait = orchestrator.fit_wait(b) if b["stage"] == "fit" and not active else None
    if main:
        robot = f"{main['title']}: " + (f"{round(float(note.get('pct') or 0))}% — {note['message']}" if note
                                        else "Working — the robot reports its progress as it goes.")
    elif not b["started"]:
        robot = "Not started."
    elif b["status"] == "running" and flags.holding(b) and b["stage"] != "monitor":
        robot = flags.holding(b)
    elif b["status"] == "running":
        from . import warmup
        robot = (robot_idle_label(b, active, _next_menu(b)) if b["stage"] == "monitor" else None) or warmup.lane(b) or (
            "Idle — this step's P34 fit is not submitted yet" if wait else
            "Idle while P34 fits — the supervisor continues when the result is in." if f and f["status"] in LIVE_FIT
            else "Idle — the supervisor starts the next step, or the business waits for its cadence.")
    else:
        robot = STATUS_WORDS.get(b["status"], b["status"]) + (f" — {b['status_reason']}" if b["status_reason"] else "")
    p34_card = None
    if f:
        p34_card = f"{'Previous fit — ' if wait else ''}P34 · {f['status']}" + (f" · {f['phase']}" if f["phase"] else "")
        h = orchestrator.fit_handling(b, f) if f["status"] == "failed" and not wait else None
        if h:
            p34_card += f" — {f['error_code'] or 'failed'} — {h['text']}"
    ds = db.q1("SELECT reported, reported_at FROM data_status WHERE business_id=?", (b["id"],)) or {}
    rep = db.jload(ds.get("reported"), {}) or {}
    betw = _between_now(b, f, active)
    fv = flags.view(b, fit=f if f and f["status"] in LIVE_FIT else None,
                    **({} if isinstance(betw, Exception) else {"between": betw}))
    return {
        "switches": {"data": "on" if fv["data"]["on"] else "off", "run": "on" if fv["run"]["on"] else "off",
                     "line": fv["line"], "waits_for_run": fv["hold"],
                     "badge": {"mark": "pause sign" if fv["badge"]["mode"] == "paused" else
                               "greyed out" if fv["badge"]["mode"] == "off" else
                               "ring with a clock" if fv["badge"].get("centre") == "clock" else "ring with the step",
                               "words": fv["badge"]["short"], "tip": fv["badge"]["tip"]}},
        "status_chip": (STATUS_WORDS.get(b["status"], b["status"]) if b["started"] else "Not started")
        + (f" — {b['status_reason']}" if b["status_reason"] else ""),
        "robot_card": robot,
        "p34_card": p34_card,
        "next_menu": (_next_menu(b) or {}).get("label"),
        "between": _between_screen(betw),
        "progress_note": {"pct": note.get("pct"), "message": str(note["message"])[:300],
                          "set_ago_s": int(now - float(note["at"])) if note.get("at") else None,
                          "shown_on": "the overview card (at Operate only while a robot pass runs: the last pass's "
                                      "is not shown idle); the robot card while a robot runs"} if note else None,
        "data_status": {"phase": rep.get("phase"), "summary": str(rep.get("summary") or "")[:300],
                        "reported_ago_s": int(now - float(ds["reported_at"])) if ds.get("reported_at") else None,
                        "app_check": refresh_check.screen(b, now)}
        if rep else None,
        "workflow": _workflow_screen(b),
        "portfolios": _portfolios_screen(b),
        "archive": _archive_screen(b),
        "memory": _memory_screen(b),
        "projection": _projection_screen(b),
        "data": _data_screen(b),
        "fit_data": fit_window.screen(b),
        "senior_review": _senior_review_screen(b),
        "checklist_earlier_menus": _checklist_earlier_screen(b, now),
        "escalation": _escalation_screen(b),
        "senior_review_button": _senior_button_screen(),
        "notes": _notes_screen(b, now),
        "unplaced_estimates": _unplaced_screen(b),
        "labels": _labels_screen(b),
        "applicability": _applicability_screen(b),
        "browser_pay": _browser_pay_screen(b),
        "answers_unread": _answers_screen(b),
        "scheme": _scheme_screen(b),
        "business_change": _business_change_screen(b),
        "risk": _risk_screen(b),
        "instrument": _instrument_screen(b),
        "p34_description": _p34_description_screen(b),
        "menu_content": _menu_content_screen(b),
        "fit_outlasts_menus": _fit_outlast_screen(b),
        "dashboard": _dashboard_screen(b),
        "maint_job": _maint_job_screen(b),
        "robot_model": _robot_model_screen(b),
        "calc_budget": _calc_budget_screen(b),
        "p34_context": _p34_context_screen(b),
        "market_source": _market_source_screen(b),
        "market_store": _market_store_screen(b),
        "publishing": _publishing_screen(b),
        "hub_commands": _hub_commands_screen(b),
    }


def _between_now(b: dict, f: dict | None, active: list[dict]) -> dict | Exception | None:
    """menus.between_now with the screen's facts (`f`, `active`) — read once for screen.between and the switches' badge (flags.view); the exception when it failed (the review reads what it can)."""
    from . import menus
    try:
        return menus.between_now(b, active=active, fit=f)
    except Exception as e:
        return e


def _between_screen(v: dict | Exception | None) -> dict | None:
    if isinstance(v, Exception):
        return {"label": f"unavailable ({type(v).__name__})"}
    if not v:
        return None
    return {"label": v["label"], "short": v["short"], "robot_card": v["robot"], "doing": v["doing"],
            "next_at": _utc(v["at"]) if v["at"] else None, "scheduled": v["scheduled"]}


def _notes_screen(b: dict, now: float) -> dict | None:
    from . import watch
    try:
        return watch.screen(b, now)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def _escalation_screen(b: dict) -> dict | None:
    v = orchestrator.escalation_view(b)
    if not v:
        return None
    return {"shown": v["label"], "fit": v["fit"], "state": v["state"], "answered": bool((v.get("answer") or "").strip()),
            "moot": orchestrator.escalation_moot(b),
            **({"joined": v["joined"]} if v.get("joined") else {}), **({"retry": v["retry"]} if v.get("retry") else {})}


def _checklist_earlier_screen(b: dict, now: float) -> list[dict] | None:
    try:
        items = orchestrator.earlier_menu_items(b)
    except Exception as e:
        return [{"line": f"unavailable ({type(e).__name__})"}]
    return [{"id": t["id"], "title": (t["title"] or "")[:200], "line": t["wait_label"],
             "age_s": int(now - float(t["created_at"])),
             "a_menu_ended_since": t["before_last_finished"]} for t in items[:8]] or None


def _senior_button_screen() -> str | None:
    from . import senior
    try:
        return senior.review_button_line()
    except Exception as e:
        return f"unavailable ({type(e).__name__})"


def _data_screen(b: dict) -> dict:
    from . import datastream
    try:
        return datastream.screen(b)
    except Exception as e:
        return {"headline": "unavailable", "text": f"{type(e).__name__}: {str(e)[:120]}"}


def _senior_review_screen(b: dict) -> str | None:
    """The senior review's line as the member reads it (senior.screen_line: the banner, the Robots tab)."""
    from . import senior
    try:
        return senior.screen_line(b)
    except Exception as e:
        return f"unavailable ({type(e).__name__})"


def _memory_screen(b: dict) -> dict | None:
    rows = db.q("SELECT id, name, mem_held_at, mem_max FROM collectors WHERE business_id=? AND status='active'",
                (b["id"],))
    mem = ram.collector_memory(b, rows)
    odd = {r["name"]: f"{mem[r['id']]['text']} — {mem[r['id']]['tip']}" for r in rows
           if (mem.get(r["id"]) or {}).get("level", "ok") != "ok"}
    t = ram.tmp_files()
    tmp = ram.tmp_files_words(t) if t["total"] >= ram.TMP_FILES_REPORT else ""
    if not odd and not tmp:
        return None
    return {"machine": ram.line(b), "collectors": odd, **({"tmp_files": tmp} if tmp else {})}


def _menu_snapshot(bid: str, now: float) -> dict | None:
    """The open menu as menus.view shows it, trimmed for the bot."""
    from . import menus
    m = menus.current(bid)
    if not m:
        return None
    v = menus.view(m)
    out = {k: v.get(k) for k in ("id", "seq", "status", "phase", "label", "text", "trigger_label", "expires_label",
                                 "steps_back", "error", "note", "fit_id", "trade_id", "questions_open")}
    out.update(age_s=int(now - float(m["created_at"])) if m.get("created_at") else None,
               expires_in_s=int(float(m["expires_at"]) - now) if m.get("expires_at") else None,
               excluded_keys=(v.get("counts") or {}).get("excluded_keys"))
    b = db.business(bid)
    k = kept_past_expiry(b, now) if b else None
    out["kept_past_expiry"] = {key: k[key] for key in ("fit_id", "expired_ago_s", "skipped_runs", "kept_by",
                                                         "hold_why", "outlived")} \
        if k else None
    r = menus.cancel_refused_view(b, m) if b else None
    out["expiry_cancel_refused"] = {"fit_id": r["fit_id"], "tries": r["tries"], "error": r["error"],
                                    "since_ago_s": int(now - float(r["first_at"] or now))} if r else None
    return out


def _schedule_wait_snapshot(b: dict, now: float) -> dict | None:
    from . import schedule
    w = schedule.waiting(b)
    if not w:
        return None
    out = {"fit_id": w.get("fit_id"), "name": w.get("name"), "due_ago_s": int(now - float(w["at"])),
           "waiting_since_ago_s": int(now - float(w.get("since") or now))}
    if w.get("robot_run"):
        return {**out, "robot_run": w["robot_run"], "robot_title": w.get("robot_title"),
                "run_still_active": schedule.run_pending(w["robot_run"], now)}
    return {**out, "fit_still_pending": schedule.fit_pending(w.get("fit_id"), now)}


def _portfolios_live(bid: str, now: float) -> list[dict]:
    """Placed portfolios (committed / open / being cancelled) with their monitoring, at most 8 — small dicts."""
    rows = db.q("SELECT id, status, lines, monitor_mode, monitor_name, committed_at, revert_requested_at, meta FROM "
                "trades WHERE business_id=? AND status IN ('committed','open','cancel_requested') ORDER BY id DESC "
                "LIMIT 8", (bid,))
    if not rows:
        return []
    marks = ",".join("?" for _ in rows)
    pos = {r["trade_id"]: r for r in db.q(
        "SELECT trade_id, COUNT(*) n, SUM(status IN ('open','pending','stale') AND gone_at IS NULL) live FROM "
        f"positions WHERE trade_id IN ({marks}) GROUP BY trade_id", [t["id"] for t in rows])}
    out = []
    for t in rows:
        lines = db.jload(t["lines"], [])
        p = pos.get(t["id"]) or {}
        out.append({"id": t["id"], "status": t["status"], "lines": len(lines) if isinstance(lines, list) else 0,
                    "monitor_mode": t["monitor_mode"] or "", "monitor_name": t["monitor_name"] or "",
                    "committed_by": (db.jload(t["meta"], {}) or {}).get("committed_by"),
                    "committed_ago_s": int(now - float(t["committed_at"])) if t["committed_at"] else None,
                    "cancel_requested_ago_s": int(now - float(t["revert_requested_at"]))
                    if t["status"] == "cancel_requested" and t["revert_requested_at"] else None,
                    "positions": int(p.get("n") or 0), "positions_open": int(p.get("live") or 0)})
    return out


def _held_keys(b: dict) -> int:
    from . import ledger
    try:
        return len(ledger.held(b))
    except Exception:
        return int(b["meta"].get("held_count") or 0)


def snapshot(b: dict, findings: list[dict], earlier: list[dict] | None = None) -> dict:
    now = time.time()

    def ago(ts):
        return None if not ts else int(now - float(ts))

    bid = b["id"]
    active = orchestrator.active_runs(bid)
    last = db.q("SELECT id, kind, role, title, status, signal, signal_reason, summary, error, ended_at FROM runs "
                "WHERE business_id=? AND kind IN ('main','subtask','publish') AND status NOT IN ('queued','running') "
                "ORDER BY created_at DESC LIMIT 3", (bid,))
    tasks = db.q("SELECT id, list, title, body, category, created_by, created_at, ref, status, vault_name, links FROM tasks "
                 "WHERE business_id=? AND status='open' AND list IN ('question','checklist') ORDER BY id DESC LIMIT 12",
                 (bid,))
    try:
        waits = orchestrator.question_waits(b, tasks)
    except Exception:
        waits = {}
    try:
        about = orchestrator.asked_about(bid, [t["id"] for t in tasks if t["list"] == "question" and not t["ref"]
                                               and not t["category"] and not t["vault_name"]])
    except Exception:
        about = {}
    f = orchestrator.latest_fit(bid)
    sf = orchestrator.stage_fit(b) if f else None
    handling = orchestrator.fit_handling(b, f)
    trades = db.q("SELECT id, status, title, lines, cart_url, checkout_url, created_at, note FROM trades WHERE "
                  "business_id=? AND status IN ('proposed','cart_ready','committed','open') ORDER BY id DESC LIMIT 8",
                  (bid,))
    pos = db.q("SELECT id, status, settles_at, updated_at FROM positions WHERE business_id=? AND status='open' "
               "ORDER BY updated_at DESC LIMIT 8", (bid,))
    evs = db.q("SELECT kind, text, ts FROM events WHERE business_id=? AND kind IN ('supervisor','system','error',"
               "'message','user','tool') ORDER BY id DESC LIMIT 8", (bid,))
    return {
        "now_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat(timespec="seconds"),
        "business_id": bid, "name": b["name"], "market": b["market_id"], "status": b["status"],
        "status_reason": b["status_reason"], "stage": b["stage"], "started": bool(b["started"]),
        "autopilot": bool(b["autopilot"]), "cadence": b["cadence"] or None,
        "next_cycle_in_s": int(b["next_cycle_at"] - now) if b["next_cycle_at"] else None,
        "retry_pending": float(b["meta"].get("upstream_retry_at") or 0) > now,
        "outage": orchestrator.outage_state(b, now),
        "install": {"budget_paused": bool((db.get_setting("budget_state", {}) or {}).get("paused")),
                    "resources_paused": resources.paused(), "robots_enabled": bool(safety.setting("robots_enabled")),
                    "regulated_markets_authorized": safety.regulated_authorized(),
                    "hub_commands": _hub_commands_install(),
                    "cloud_browser": _cloud_browser_install(),
                    "browser_link": _browser_link_install()},
        "active_runs": [{"id": r["id"], "kind": r["kind"], "role": r["role"], "title": r["title"], "status": r["status"],
                         "age_s": ago(r["started_at"] or r["created_at"]),
                         "context_tokens": int(r.get("context_tokens") or 0),
                         "context_window": int(r.get("context_window") or 0)} for r in active],
        "last_runs": [{"id": r["id"], "kind": r["kind"], "role": r["role"], "title": r["title"], "status": r["status"],
                       "signal": r["signal"], "signal_reason": (r["signal_reason"] or "")[:200],
                       "summary": (r["summary"] or "")[:400], "error": (r["error"] or "")[:400],
                       "ended_ago_s": ago(r["ended_at"])} for r in last],
        "screen": screen(b, f, active, now),
        "open_tasks": [{"id": t["id"], "list": t["list"], "title": t["title"][:200], "body": (t["body"] or "")[:200],
                        "category": t["category"], "created_by": t["created_by"], "age_s": ago(t["created_at"]),
                        "ref": t["ref"] or None, "wait_label": (waits.get(t["id"]) or {}).get("wait_label") or None,
                        **({"asked_about_portfolio": about[t["id"]]} if t["id"] in about else {}),
                        **({"vault_name": t["vault_name"],
                            "vault_entry": vault.request_state({**t, "business_id": bid})} if t["vault_name"] else {})}
                       for t in tasks],
        "stage_entered_ago_s": ago(orchestrator.stage_entered_at(b)),
        "latest_fit": {"id": f["id"], "engine": f["engine"], "status": f["status"], "phase": f["phase"],
                       "error_code": f["error_code"], "submitted_ago_s": ago(f["submitted_at"]),
                       "updated_ago_s": ago(f["updated_at"]), "handed_to_supervisor_ago_s": ago(f.get("handled_at")),
                       "diagnosis_side": f.get("diagnosis_side"),
                       "handling": {"state": handling["state"], "diagnosis_runs": [
                           {"id": r["id"], "status": r["status"], "error": r["error"], "ended_ago_s": ago(r["ended_at"])}
                           for r in handling["diagnosis_runs"]],
                           "restarted_by_review": f["id"] in (b["meta"].get("rediagnosed") or {})} if handling else None,
                       "of_this_stage": bool(sf and sf["id"] == f["id"])} if f else None,
        "fit_not_submitted": orchestrator.fit_wait(b),
        "trades": [{"id": t["id"], "status": t["status"], "title": t["title"][:120],
                    "lines": len(db.jload(t["lines"], []) or []), "has_cart_link": bool(t["cart_url"]),
                    "has_checkout_link": bool(t["checkout_url"]), "age_s": ago(t["created_at"]),
                    "note": (t["note"] or "")[:200]} for t in trades],
        "open_positions": [{"id": p["id"], "settles_at": p["settles_at"], "updated_ago_s": ago(p["updated_at"])}
                           for p in pos],
        "current_menu": _menu_snapshot(bid, now),
        "schedule_wait": _schedule_wait_snapshot(b, now),
        "portfolios_live": _portfolios_live(bid, now),
        "held_keys": _held_keys(b),
        "idle_since_ago_s": ago(b["meta"].get("idle_since")),
        "last_events_newest_first": [{"kind": e["kind"], "text": e["text"][:300], "ago_s": ago(e["ts"])} for e in evs],
        "deterministic_findings": [{k: x[k] for k in ("problem", "evidence", "fix", "applied")} for x in findings],
        "your_earlier_actions_this_review": [{k: x.get(k) for k in ("action", "args", "applied", "note")}
                                             for x in earlier or []],
        "senior_review": _senior_review_snapshot(b, now),
        "portfolio_gate": _portfolio_gate_snapshot(b),
    }


def _portfolio_gate_snapshot(b: dict) -> dict | None:
    g = (b.get("meta") or {}).get("portfolio_gate")
    if not isinstance(g, dict) or not g.get("state"):
        return None
    return {"state": g.get("state"), "review": g.get("review"), "kind": g.get("kind"), "loop": bool(g.get("loop")),
            "fix_run": g.get("fix_run"), "wait": g.get("wait"), "stalled": g.get("stalled")}


def _senior_review_snapshot(b: dict, now: float) -> dict | None:
    """The first fit's gate (meta.senior_prefit) and the business's newest senior review, as the member reads it."""
    from . import senior
    st = b["meta"].get("senior_prefit") or {}
    row = db.q1("SELECT * FROM senior_reviews WHERE business_id=? ORDER BY created_at DESC LIMIT 1", (b["id"],))
    down = senior.unreachable_view(now)
    v = senior.review_view(row) or {}
    sb = _senior_sandbox()
    if not st and not row and not down and not sb:
        return None
    return {"before_first_fit": {"state": st.get("state"), "why": senior.sandbox_said(st.get("why"), st.get("at")),
                                 "since_ago_s": int(now - float(st["at"])) if st.get("at") else None} if st else None,
            "latest": {k: v.get(k) for k in ("id", "status", "status_label", "trigger_label", "verdict_label", "why",
                                             "cost_label", "unseen")} if v else None,
            "unreachable": down or None,
            "sandbox": sb}


def _senior_sandbox() -> dict | None:
    from . import senior
    s = dict(senior._sandbox)
    if not s.get("kind"):
        return None
    v = senior._sandbox_view(s)
    return {"kind": v["kind"], "why": v["why"], "probed_ago_s": int(time.time() - float(s["at"])),
            "probe": v["detail"]}


def _global_pause() -> str | None:
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return "the token budget is exhausted"
    if resources.paused():
        return "machine resources are exhausted"
    return None


def validate(b: dict, name: str, a) -> str | None:
    """Why the bot's action must not be applied (None = it may)."""
    if name not in TOOL_NAMES:
        return f"unknown action {name!r}"
    if not isinstance(a, dict):
        return "the arguments are not an object"
    if name != "cancel_trade" and a.get("business_id") != b["id"]:
        return f"business_id {a.get('business_id')!r} is not the business under review"
    if name in ("fix_stage", "resume_robot"):
        from . import portfolio_review
        if portfolio_review.holds(b, settle=False) or portfolio_review.unreleased(b):
            return portfolio_review.WORDS["state_review"]
        if portfolio_review.ungated(b):
            return portfolio_review.WORDS["state_review_ungated"]
        st_to = a.get("stage")
        if name == "fix_stage" and b["stage"] == "fit" and st_to in prompts.STAGES and \
                prompts.STAGES.index(st_to) > prompts.STAGES.index("fit") and portfolio_review.never_handed_on(b):
            return portfolio_review.WORDS["state_review_never_handed"]
    st = b["status"]
    if name == "fix_status":
        from . import portfolio_review
        if portfolio_review.waits(b):
            return portfolio_review.WORDS["state_review_waits"]
        s = a.get("status")
        if s == "paused":
            return OFF_REFUSED
        if s not in BOT_STATUSES:
            return f"status {s!r} is not one the review may set ({', '.join(BOT_STATUSES)})"
        if s == st:
            return f"the status already is {s}"
        if st in ("archived", "budget", "resources"):
            return f"the business is {st}: an install-wide pause owns its status"
        if st == "paused":
            return "the member paused this business — only the member resumes it"
        if s == "running" and (not b["started"] or _global_pause()):
            return "it cannot run: " + (_global_pause() or "the member has not started it")
        if s == "needs_user" and not _open_questions(b["id"]):
            return "no question is open — use ask_member to ask the member first"
    elif name == "fix_stage":
        s = a.get("stage")
        if s not in prompts.STAGES or s == "define":
            return f"stage {s!r} is not one the review may set"
        if s == b["stage"]:
            return f"the stage already is {s}"
        f = orchestrator.latest_fit(b["id"])
        if s == "fit" and not (f and f["status"] in LIVE_FIT):
            return "moving to “P34 fit” without a running fit would submit a new (paid) fit"
    elif name == "cancel_trade":
        try:
            t = db.q1("SELECT * FROM trades WHERE id=?", (int(a.get("trade_id")),))
        except (TypeError, ValueError):
            t = None
        if not t or t["business_id"] != b["id"]:
            return f"trade {a.get('trade_id')!r} does not belong to this business"
        if t["status"] not in ("proposed", "cart_ready"):
            return f"trade #{t['id']} is {t['status']}: only an unplaced proposal or cart may be cancelled"
        if t.get("committed_at"):
            return f"trade #{t['id']} was placed once: a portfolio that reached the market is never cancelled here"
    elif name == "resume_robot":
        if not str(a.get("instruction") or "").strip():
            return "an instruction is required"
        if not b["started"] or st in ("paused", "archived", "budget", "resources"):
            return f"the business is {st if b['started'] else 'not started'}"
        if _global_pause():
            return _global_pause()
        if orchestrator.main_active(b["id"]):
            return "the robot is already working"
        ok, why = safety.allow("run", {**b, "status": "running"})
        if not ok:
            return why
    elif name == "ask_member":
        if len(str(a.get("question") or "").strip()) < 10:
            return "the question is empty"
        if db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND created_by='reconcile' "
                 "AND status='open'", (b["id"],)):
            return "a question from the state review is already open"
    elif name == "rediagnose_fit":
        f = orchestrator.latest_fit(b["id"])
        if not f or f["id"] != a.get("fit_id"):
            return f"fit {a.get('fit_id')!r} is not this business's latest fit"
        h = orchestrator.fit_handling(b, f)
        if not h:
            return f"fit {f['id']} is {f['status']}, not failed"
        if h["state"] not in ("lost", "idle"):
            return f"its handling is “{h['state']}” ({h['text']}): only a lost diagnosis is restarted"
        if f["id"] in (b["meta"].get("rediagnosed") or {}):
            return "its diagnosis was already restarted once — this needs the member's decision"
        if not flags.run_on(b):
            return "RUN is off — a fit's diagnosis waits until the member switches RUN on"
        if not b["started"] or st != "running":
            return f"the business is {st if b['started'] else 'not started'}"
        if _global_pause():
            return _global_pause()
        ok, why = safety.allow("run", b)
        if not ok:
            return why
    elif name == "set_status_reason":
        text = a.get("text")
        if not isinstance(text, str) or len(text.strip()) > 200:
            return "the text must be a string of at most 200 characters"
        if st not in ("running", "waiting_data", "needs_user", "limited"):
            return f"the line of a business that is {st} belongs to that status's own flow"
        if text.strip()[:200] == (b["status_reason"] or ""):
            return "the line already says that"
    elif name == "clear_progress":
        if not (b["meta"].get("progress") or {}).get("message"):
            return "there is no progress note"
        if orchestrator.main_active(b["id"]):
            return "the robot that writes the note is working — it updates the note itself"
    elif name == "close_task":
        try:
            t = db.q1("SELECT * FROM tasks WHERE id=?", (int(a.get("task_id")),))
        except (TypeError, ValueError):
            t = None
        if not t or t["business_id"] != b["id"]:
            return f"task {a.get('task_id')!r} does not belong to this business"
        if t["status"] != "open" or t["list"] not in ("checklist", "question"):
            return f"task #{t['id']} is not an open checklist item or question"
        if t["created_by"] not in CLOSABLE_BY:
            return f"task #{t['id']} was created by the {t['created_by']}: only the robot's and the review's own are closed"
        if t.get("ref"):
            return (f"task #{t['id']} belongs to {t['ref'].replace(':', ' ', 1)}: its own flow puts it away when that "
                    "object ends")
        from . import registration
        if registration.members(t):
            return f"task #{t['id']} is about an account an agent opens for the member now: only the member stops it"
        if t["list"] == "question":
            try:
                w = orchestrator.question_waits(b, [t]).get(t["id"]) or {}
            except Exception:
                w = {}
            if w.get("wait") == "portfolio":
                return (f"question #{t['id']} holds up a portfolio waiting to be placed (its card: "
                        f"{w.get('wait_label')}): the decision it asks may be what that portfolio needs — the member "
                        "answers or dismisses it")
        if t["list"] == "question" and st == "needs_user" and [q["id"] for q in _open_questions(b["id"])] == [t["id"]]:
            return "the business waits for the member's answer to this question"
        if not str(a.get("reason") or "").strip():
            return "a reason is required"
    elif name == "report_problem":
        if len(str(a.get("problem") or "").strip()) < 10:
            return "the problem is empty"
    return None


def _do(b: dict, name: str, a: dict) -> str:
    why = str(a.get("reason") or "").strip()[:200]
    bid = b["id"]
    tail = f" — {why}" if why else ""
    if name == "fix_status":
        s = a["status"]
        if s not in BOT_STATUSES:
            raise RuntimeError(OFF_REFUSED if s == "paused" else f"status {s!r} is not one the review may set")
        orchestrator.set_status(bid, s, f"reconcile: {why}" if why else "reconcile")
        if s == "waiting_data":
            db.merge_meta(bid, waiting_since=time.time())
        return f"{b['status']} → {s}{tail}"
    if name == "fix_stage":
        orchestrator.set_stage(bid, a["stage"], f"reconcile: {why}")
        return f"{b['stage']} → {a['stage']}{tail}"
    if name == "cancel_trade":
        t = db.q1("SELECT * FROM trades WHERE id=?", (int(a["trade_id"]),))
        if not _discard(b, t, why or "cancelled by the state review"):
            raise RuntimeError(f"trade #{t['id']} was placed or discarded meanwhile")
        return f"trade #{t['id']} “{t['title'][:80]}”{tail}"
    if name == "resume_robot":
        text = str(a["instruction"]).strip()[:2000]
        orchestrator.resume(bid, text)
        return f"with the instruction: {text[:200]}"
    if name == "ask_member":
        q = str(a["question"]).strip()[:500]
        qid = db.insert("tasks", {"business_id": bid, "list": "question", "title": q, "owner": "user",
                                  "status": "open", "body": "Asked by the state review after it looked at this "
                                                            "business's state.",
                                  "created_by": "reconcile", "created_at": time.time(), "updated_at": time.time()})
        db.notify(bid, "info", f"“{b['name']}”: the state review asks — {q}", task_id=qid)
        if b["status"] == "running" and not orchestrator.active_runs(bid):
            orchestrator.set_status(bid, "needs_user", f"waiting for your answer: {q}")
        events.state(bid, "tasks")
        return f"“{q[:200]}” (in Tasks)"
    if name == "rediagnose_fit":
        f = orchestrator.latest_fit(bid)
        if not orchestrator.rediagnose(b, f, "the AI state review"):
            raise RuntimeError("a diagnosis robot is already queued")
        return f"of fit {f['id'][:8]}{tail}"
    if name == "set_status_reason":
        text = str(a["text"]).strip()
        before = b["status_reason"] or ""
        orchestrator.set_status(bid, b["status"], text)
        return f"“{before[:120]}” → “{text[:120]}”{tail}" if text else f"removed “{before[:120]}”{tail}"
    if name == "clear_progress":
        p = b["meta"].get("progress") or {}
        db.merge_meta(bid, progress=None)
        events.state(bid, "business")
        return f"removed “{p.get('pct')}% — {str(p.get('message'))[:120]}”{tail}"
    if name == "close_task":
        t = db.q1("SELECT * FROM tasks WHERE id=?", (int(a["task_id"]),))
        db.x("UPDATE tasks SET status='dismissed', body=?, answered_by=?, updated_at=? WHERE id=?",
             ((t["body"] + "\n\n" if t["body"] else "") + f"Closed by the state review: {why}", REVIEW, time.time(),
              t["id"]))
        events.state(bid, "tasks")
        return f"#{t['id']} “{t['title'][:100]}”{tail}"
    if name == "report_problem":
        return str(a["problem"]).strip()[:300]
    return str(a.get("note") or "looks consistent")[:300]


def apply_action(b: dict, name: str, args) -> dict:
    out = {"action": name, "args": args if isinstance(args, dict) else {"_raw": str(args)[:300]},
           "applied": False, "rejected": False, "note": ""}
    try:
        why = validate(b, name, args)
    except Exception as e:
        why = f"invalid arguments ({type(e).__name__})"
    if why:
        out.update(rejected=True, note=why)
        events.emit("supervisor", f"reconcile: rejected {name} for “{b['name']}” — {why}",
                    data={"business_id": b["id"], "action": name, "args": out["args"]})
        return out
    try:
        out["note"] = _do(b, name, args)
    except Exception as e:
        out.update(rejected=True, note=f"failed: {type(e).__name__}: {str(e)[:200]}")
        events.emit("error", f"reconcile: {name} failed — {e}", business_id=b["id"])
        return out
    out["applied"] = name not in ("looks_consistent", "report_problem")
    out["reported"] = name == "report_problem"
    events.emit("supervisor", f"reconcile: {name} — {out['note']}" if out["applied"] else
                f"reconcile: “{b['name']}” — reported: {out['note']}" if out["reported"] else
                f"reconcile: “{b['name']}” looks consistent — {out['note']}",
                business_id=b["id"] if out["applied"] else None, data={"business_id": b["id"], "action": name, "args": args})
    return out


def _cost_since(ts: float) -> float:
    r = db.q1("SELECT SUM(cost_usd) s FROM usage WHERE source='reconcile' AND ts>=?", (ts,))
    return round(float((r or {}).get("s") or 0), 6)


def _bot_block() -> str | None:
    if (db.get_setting("budget_state", {}) or {}).get("paused"):
        return "robots are paused: the token budget is exhausted"
    cap = float(safety.setting("daily_llm_usd_total") or 0)
    if cap > 0 and safety.spent_today() >= cap:
        return "the daily robot spend limit for this install is reached"
    return None


def bot_review(report: dict, finish: bool = True) -> None:
    """Runs after the deterministic pass (in a background thread for the button); stores the report after every business so the UI follows along."""
    bot = report["bot"]
    t0 = bot["started_at"] = time.time() - 1
    stop, errors = None, 0
    cap = float(safety.setting("daily_llm_usd_per_business") or 0)
    try:
        for entry in report["businesses"]:
            b = db.business(entry["id"])
            if not b or b["status"] == "archived":
                continue
            if not b["started"] and not db.q1("SELECT id FROM runs WHERE business_id=? LIMIT 1", (b["id"],)):
                entry["bot"].append({"action": "skipped", "note": "not started — nothing to review", "applied": False,
                                     "rejected": False})
                continue
            stop = _bot_block()
            if stop:
                break
            if cap > 0 and safety.spent_today(b["id"]) >= cap:
                entry["bot"].append({"action": "skipped", "note": "this business reached its daily robot spend limit",
                                     "applied": False, "rejected": False})
                continue
            try:
                for _ in range(BOT_STEPS):
                    snap = snapshot(b, entry["findings"], entry["bot"])
                    name, args = llm.pick_action(SYSTEM, vault.redact(json.dumps(snap, default=str)), TOOLS,
                                                 source="reconcile",
                                                 business_id=b["id"], max_tokens=700)
                    bot["calls"] += 1
                    res = apply_action(b, name, args)
                    entry["bot"].append(res)
                    if not res["applied"] or name not in CONTINUE_AFTER:
                        break
                    b = db.business(b["id"])
            except llm.BudgetExhausted as e:
                orchestrator.enter_budget_pause(str(e))
                stop = f"the token budget is exhausted ({str(e)[:160]})"
                break
            except llm.Paced as e:
                stop = f"the robots wait for the robot allowance's pace ({str(e)[:160]})"
                break
            except llm.LLMError as e:
                errors += 1
                entry["bot"].append({"action": "error", "note": str(e)[:300], "applied": False, "rejected": False})
                if errors >= 2 or "credential" in str(e):
                    stop = f"the AI model is unavailable: {str(e)[:200]}"
                    break
            nb = db.business(entry["id"])
            if nb:
                entry.update(status=nb["status"], stage=nb["stage"])
            bot["cost_usd"] = _cost_since(t0)
            save(report)
    except Exception as e:
        stop = f"the review failed: {type(e).__name__}: {str(e)[:200]}"
        traceback.print_exc()
    bot.update(status=("skipped" if not bot["calls"] else "stopped") if stop else "done", reason=stop or "",
               finished_at=time.time(), cost_usd=_cost_since(t0))
    db.set_setting("reconcile_last_bot_at", time.time())
    if finish:
        _finish(report)
    else:
        save(report)


def _finish(report: dict) -> None:
    report["finished_at"] = time.time()
    _summarize(report)
    save(report)
    events.state(None, "reconcile")



def _summarize(report: dict) -> None:
    fs = [f for e in report["businesses"] for f in e["findings"]] + report["global"]
    acts = [a for e in report["businesses"] for a in e["bot"]]
    qs = [q for e in report["businesses"] for q in e.get("questions") or []]
    report["summary"] = {"problems": len(fs), "fixed": sum(1 for f in fs if f["applied"]),
                         "reported": sum(1 for f in fs if not f["applied"]),
                         "bot_applied": sum(1 for a in acts if a.get("applied")),
                         "bot_rejected": sum(1 for a in acts if a.get("rejected")),
                         "bot_reported": sum(1 for a in acts if a.get("reported")),
                         "q_closed": sum(1 for q in qs if q.get("applied")),
                         "q_rejected": sum(1 for q in qs if q.get("rejected")),
                         "q_kept": sum(1 for q in qs if not q.get("applied") and not q.get("rejected"))}


db.ensure_column("reconcile_reports", "questions", "INTEGER NOT NULL DEFAULT 0")


def save(report: dict) -> None:
    q = 1 if (report.get("questions") or {}).get("status") not in (None, "off") else 0
    db.x("INSERT INTO reconcile_reports(id, started_at, finished_at, trigger, report, questions) VALUES(?,?,?,?,?,?) "
         "ON CONFLICT(id) DO UPDATE SET finished_at=excluded.finished_at, report=excluded.report, "
         "questions=excluded.questions",
         (report["id"], report["started_at"], report.get("finished_at"), report["trigger"], db.jdump(report), q))


def get(rid: str | None = None) -> dict | None:
    row = db.q1("SELECT report FROM reconcile_reports WHERE id=?", (rid,)) if rid else \
        db.q1("SELECT report FROM reconcile_reports ORDER BY started_at DESC LIMIT 1")
    return db.jload(row["report"]) if row else None


def history(limit: int = 20) -> list[dict]:
    out = []
    for r in db.q("SELECT id, started_at, finished_at, trigger, report FROM reconcile_reports ORDER BY started_at "
                  "DESC LIMIT ?", (limit,)):
        rep = db.jload(r["report"], {}) or {}
        out.append({"id": r["id"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                    "trigger": r["trigger"], "summary": rep.get("summary"), "bot": (rep.get("bot") or {}).get("status"),
                    "questions": (rep.get("questions") or {}).get("status") or "off"})
    return out


def last_questions() -> dict | None:
    row = db.q1("SELECT id, started_at, finished_at, trigger, report FROM reconcile_reports WHERE questions=1 "
                "ORDER BY started_at DESC LIMIT 1")
    if not row:
        return None
    rep = db.jload(row["report"], {}) or {}
    q = rep.get("questions") or {}
    return {"id": row["id"], "started_at": row["started_at"], "finished_at": row["finished_at"],
            "trigger": row["trigger"], "status": q.get("status"),
            **{k: int(q.get(k) or 0) for k in ("closed", "kept", "rejected", "reviewed")}}


_run_lock = threading.Lock()
_bot_lock = threading.Lock()
_periodic: dict = {"running": False}
_STARTED = time.time()


def run(trigger: str = "button", bot: bool = True, background: bool = True, *, questions: bool | None = None,
        quick: bool = True) -> dict:
    from . import question_review
    questions = bot if questions is None else questions
    questions = bool(questions) and question_review.enabled()
    if not _run_lock.acquire(timeout=30):
        raise RuntimeError("another state review is still running")
    try:
        findings = deterministic(apply=True) if quick else []
    finally:
        _run_lock.release()
    now = time.time()
    entries = {b["id"]: {"id": b["id"], "name": b["name"], "status": b["status"], "stage": b["stage"],
                         "findings": [], "bot": [], "questions": [], "questions_note": ""} for b in db.businesses()}
    report = {"id": "rec_" + uuid.uuid4().hex[:10], "started_at": now, "finished_at": None, "trigger": trigger,
              "deterministic_only": not bot and not questions, "quick": bool(quick), "global": [],
              "businesses": list(entries.values()),
              "bot": {"status": "off" if not bot else "running", "reason": "", "calls": 0, "cost_usd": 0.0},
              "questions": question_review.section(trigger, questions)}
    for f in findings:
        (entries[f["business_id"]]["findings"] if f["business_id"] in entries else report["global"]).append(f)
    _summarize(report)
    if bot and not _bot_lock.acquire(blocking=False):
        report["bot"].update(status="skipped", reason="another review's bot is still running")
        bot = False
    if questions and not question_review.reserve():
        if trigger == "button":
            report["questions"].update(status="skipped", reason=question_review.WORDS["busy"])
        else:
            report["questions"] = question_review.section(trigger, False)
        questions = False
    if not bot and not questions:
        report["finished_at"] = time.time()
    try:
        save(report)
        _prune()
    except BaseException:
        if bot:
            _bot_lock.release()
        if questions:
            question_review.release()
        raise
    if bot or questions:
        def go():
            try:
                if bot:
                    try:
                        bot_review(report, finish=not questions)
                    finally:
                        _bot_lock.release()
                if questions:
                    question_review.review(report)
                    _finish(report)
            except Exception:
                events.emit("error", "state review failed:\n" + traceback.format_exc()[-1500:])
                if questions and report["questions"].get("status") == "running":
                    report["questions"].update(status="stopped", reason="the review failed — see the console")
                if not report.get("finished_at"):
                    _finish(report)
            finally:
                if questions:
                    question_review.release()
        if background:
            try:
                threading.Thread(target=go, daemon=True, name="reconcile-bot").start()
            except BaseException:
                if bot:
                    _bot_lock.release()
                if questions:
                    question_review.release()
                raise
        else:
            go()
    if trigger != "button" and report["summary"]["fixed"]:
        fixed = [f for e in report["businesses"] for f in e["findings"] if f["applied"]] + \
                [f for f in report["global"] if f["applied"]]
        db.notify(None, "info", f"The state review fixed {len(fixed)} contradiction(s): "
                                + "; ".join(f"{f['business'] or 'install'} — {f['problem'].lower()}" for f in fixed[:3])
                                + (" …" if len(fixed) > 3 else ""))
    events.state(None, "reconcile")
    return report


def _prune() -> None:
    db.x("DELETE FROM reconcile_reports WHERE id NOT IN (SELECT id FROM reconcile_reports ORDER BY started_at DESC "
         "LIMIT ?) AND id NOT IN (SELECT id FROM reconcile_reports WHERE questions=1 ORDER BY started_at DESC LIMIT ?)",
         (KEEP_REPORTS, KEEP_QUESTION_REPORTS))


def settings() -> dict:
    return {k: db.get_setting(k, v) for k, v in SETTINGS.items()}


def tick() -> None:
    from . import question_review
    every = int(db.get_setting("reconcile_every_minutes", SETTINGS["reconcile_every_minutes"]) or 0)
    now = time.time()
    if now - _STARTED < STARTUP_GRACE or _periodic["running"]:
        return
    periodic = every > 0 and now - float(db.get_setting("reconcile_last_periodic_at", 0) or 0) >= every * 60
    qdaily = question_review.due(now) and not question_review.busy()
    if not periodic and not qdaily:
        return
    if periodic or every > 0:
        db.set_setting("reconcile_last_periodic_at", now)
    daily = (periodic and bool(db.get_setting("reconcile_bot_daily", False)) and bool(safety.setting("robots_enabled"))
             and now - float(db.get_setting("reconcile_last_bot_at", 0) or 0) >= 86400)

    def go():
        _periodic["running"] = True
        try:
            run("daily" if daily or qdaily else "periodic", bot=daily, questions=qdaily, quick=every > 0,
                background=qdaily)
        except Exception:
            events.emit("error", "state review failed:\n" + traceback.format_exc()[-1500:])
        finally:
            _periodic["running"] = False

    threading.Thread(target=go, daemon=True, name="reconcile-periodic").start()


def check_projections(b: dict, cx: Ctx) -> None:
    """Markets potential (projections.py): an estimate overdue although it could run, and one failing again and again."""
    from . import projections
    for f in projections.review(b, cx.now, cx.apply, may_run=lambda: _robots_may_run(b, cx)):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_projections)


def _projection_screen(b: dict) -> dict | None:
    from . import projections
    try:
        return projections.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_dashboard(cx: Ctx) -> None:
    from . import dashboard
    for f in dashboard.review(cx.now, cx.apply):
        b = db.business(f["business_id"]) if f.get("business_id") else None
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_dashboard)


def _dashboard_screen(b: dict) -> dict | None:
    from . import dashboard
    try:
        return dashboard.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}


def check_maintenance(cx: Ctx) -> None:
    from . import maintenance
    for f in maintenance.review(cx.now, cx.apply):
        b = db.business(f["business_id"]) if f.get("business_id") else None
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_maintenance)


def check_mailbox_entries(cx: Ctx) -> None:
    for f in vault.review_mailboxes(cx.apply):
        cx.add(None, "mailbox_entry", f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_mailbox_entries)


def check_mailbox_used(cx: Ctx) -> None:
    from . import mailbox
    for f in mailbox.review_used(cx.now, cx.apply):
        cx.add(None, "mailbox_used", f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_mailbox_used)


def check_phone(cx: Ctx) -> None:
    from . import phonebox
    for f in phonebox.review(cx.now, cx.apply):
        cx.add(None, "phone_rows", f["problem"], f["evidence"], f["fix"], f["applied"])
    for f in phonebox.review_entries():
        cx.add(None, "phone_entry", f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_phone)


def check_signin_recordings_archived(cx: Ctx) -> None:
    from . import signin
    for r in db.q("SELECT DISTINCT r.business_id FROM signin_recordings r JOIN businesses b ON b.id=r.business_id "
                  "WHERE b.status='archived'"):
        b = db.business(r["business_id"])
        if not b:
            continue
        for f in signin._review_recordings(b["id"], cx.now, cx.apply):
            cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_signin_recordings_archived)


def check_signin(b: dict, cx: Ctx) -> None:
    from . import signin
    found = signin.review(b, cx.now, cx.apply)
    live = {f["key"] for f in found if f.get("key")}
    rec = _records(b, "reconcile_signin_steps", live)
    for f in found:
        k = f.get("key")
        if k:
            if k in rec:
                continue
            rec[k] = {"n": 1, "at": cx.now}
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])
    _keep_records(b, "reconcile_signin_steps", rec, cx)


PER_BUSINESS = (*PER_BUSINESS, check_signin)


def check_signin_runs(b: dict, cx: Ctx) -> None:
    from . import signin_runner
    for f in signin_runner.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_signin_runs)


def check_browser_storage(b: dict, cx: Ctx) -> None:
    try:
        found = browser.storage_review(b["id"], cx.apply)
    except Exception as e:
        print(f"[reconcile] browser storage not checked for {b['id']}: {type(e).__name__}", flush=True)
        return
    for f in found:
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_browser_storage)


def check_content_rights(b: dict, cx: Ctx) -> None:
    from . import content_rights
    for f in content_rights.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_images(b: dict, cx: Ctx) -> None:
    from . import image_make, images
    for f in (*images.review(b, cx.now, cx.apply), *image_make.review(b, cx.now, cx.apply)):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


def check_listing_sites(b: dict, cx: Ctx) -> None:
    """Where the member lets a robot fill in listings (content_sites — market_access.py): a yes for a marketplace that takes no robot's browser is deleted, a question that is settled is closed."""
    from . import market_access
    for f in market_access.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_content_rights, check_images, check_listing_sites)


def check_listing_content(b: dict, cx: Ctx) -> None:
    from . import listing_content
    for f in listing_content.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_listing_content)


def check_image_hosted(b: dict, cx: Ctx) -> None:
    from . import listing_hosting
    for f in listing_hosting.review(b, cx.now, cx.apply):
        cx.add(b, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


PER_BUSINESS = (*PER_BUSINESS, check_image_hosted)


def check_identity(cx: Ctx) -> None:
    from . import identity
    for f in identity.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_identity)


def check_registrations(cx: Ctx) -> None:
    from . import registration
    for f in registration.review(cx.now, cx.apply):
        cx.add(None, f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_registrations)


def check_live_watch(cx: Ctx) -> None:
    """What robots put online on websites, listings and ad campaigns, and nobody has looked at for days is the member's task; one that is settled is closed (live_watch.review)."""
    from . import live_watch
    for f in live_watch.review(cx.now, cx.apply):
        cx.add(db.business(f["business_id"]), f["check"], f["problem"], f["evidence"], f["fix"], f["applied"])


GLOBAL_FIRST = (*GLOBAL_FIRST, check_live_watch)


def _maint_job_screen(b: dict) -> dict | None:
    """screen()'s `maint_job`: only for a business with a maintenance job (maintenance.screen)."""
    from . import maintenance
    try:
        return maintenance.screen(b)
    except Exception as e:
        return {"line": f"unavailable ({type(e).__name__})"}
