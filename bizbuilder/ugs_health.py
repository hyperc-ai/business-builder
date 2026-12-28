from __future__ import annotations

import json
import time
from typing import Any

from . import caller, db, events, ugs

CATEGORY = "ugs_health"
WAIT = "service_down"
STATE_KEY = "ugs_health_alert"
LOCAL_FAIL_S = 600
RECOVER_S = 1800
REOPEN_S = 24 * 3600
BELL_EVERY_S = 24 * 3600
ACT_GRACE_S = 900
RECOMMENDED = " (recommended)"

WORDS = {
    "title_one": "Your service “{name}” is failing its health check",
    "title_many": "{n} of your services are failing their health checks",
    "cause": {"held": "it crashed {n} times in a row, and the app stopped restarting it",
              "crashed": "it keeps crashing — the app restarts it after a pause",
              "local": "its health check here fails: {why}",
              "hub": "HyperC's check every 5 minutes cannot reach it ({why}), and it does not answer here either"},
    "since": "since {when}",
    "recovering": "it answers its health check again since {when} — this closes by itself after {mins} healthy minutes "
                  "(before: {what})",
    "title_recovering_one": "Your service “{name}” answers its health check again",
    "title_recovering_many": "{n} of your services answer their health checks again",
    "hub_line": "HyperC's check: {state}{last}{uptime}.",
    "hub_state": {"stopped": "stopped by you", "restarted": "stopped at its last check (you started it again)",
                  "not_running": "not running", "down": "down", "failing": "failing",
                  "healthy": "healthy", "asleep": "asleep", "unknown": "not checked yet"},
    "hub_last": " — the last one: {what}",
    "hub_uptime": "; up {pct} of the last 7 days",
    "here_line": "Here: {why}.",
    "advice": {"restart": "Restarting it usually helps; if it fails again, ask the service builder to look at it.",
               "builder": "The service itself says something is wrong — the service builder can find and fix it."},
    "callers": "Other members' robots that call it get errors meanwhile, and HyperC shows its uptime publicly.",
    "opt_restart": "Restart it", "opt_restart_many": "Restart them",
    "opt_builder": "Ask the service builder to fix it", "opt_builder_many": "Ask the service builder to fix each",
    "opt_stop": "Stop it for now", "opt_stop_many": "Stop them for now",
    "link": "Open Services",
    "bell": "Your service “{name}” is failing its health check — {why}. What to do is in Tasks.",
    "closed": {"healthy": "{locals} {is} healthy again", "stopped": "you stopped {locals}",
               "retired": "{locals} {is} retired", "gone": "{locals} {is} no longer published here"},
    "closed_note": "Closed by the app — {what}",
    "source_one": "Your service {local}", "source_many": "Your services {locals}",
    "source_tip": "A service of yours that fails its health check — open Services",
    "guest_title": "{owner}'s service {local} is failing its health check",
    "guest_wait": "{owner}'s to answer — nothing of yours waits for it",
    "nav_tip": "Your service is failing its health check — Tasks has what to do",
    "said_restart": "Restarted {locals}.",
    "said_builder": "The service builder works on {locals} now — follow it on the Services page.",
    "said_stop": "Stopped {locals}.",
    "said_failed": " {local}: {why}",
    "builder_request": "The service fails its health check: {what}. Read its log (`hcb ugs logs`), find out why and fix "
                       "it: GET {health} must answer 200 {{\"ok\": true}} whenever it can serve, and 503 {{\"ok\": "
                       "false, \"why\": \"<short reason>\"}} only when something it needs is missing (the Publishing "
                       "rules of AGENTS.md). Change nothing else of what it does. Then restart it (`hcb ugs restart`) "
                       "and check it with `hcb ugs test`.",
}



def _builder_owns(r: dict) -> bool:
    """A builder run, or the app's check of its change, owns the service now (it restarts and stops it)."""
    from . import ugs_builder
    b = r.get("builder") or {}
    if b.get("run_id") and not b.get("done"):
        return True
    if b.get("deferred") and b.get("processing"):
        return True
    return bool(ugs_builder.live_run(r["local_name"]))


def classify(r: dict, now: float | None = None) -> tuple[str, dict]:
    now = time.time() if now is None else now
    if not r.get("published"):
        return "gone", {"reason": "gone"}
    hub = [v for v in (r.get("hub") or {}).values() if isinstance(v, dict)]
    if hub and all(v.get("status") == "retired" for v in hub):
        return "gone", {"reason": "retired"}
    if not r.get("enabled"):
        return "gone", {"reason": "stopped"}
    if _builder_owns(r):
        return "quiet", {"reason": "builder"}
    if (r.get("builder") or {}).get("deferred") or r.get("refused_code") in ugs.VAULT_CODES:
        return "quiet", {"reason": "vault"}
    hh = ugs.hub_health(ugs.lead_view(r), now)
    if hh and hh.get("state") == "asleep":
        return "quiet", {"reason": "asleep"}
    good = ugs.local_good(r, now)
    status, why = r.get("health_status"), (r.get("health_why") or "")
    if r.get("held"):
        return "failing", {"cause": "held", "since": now, "status": None, "why": ugs.md_plain(r.get("last_error"), 200)}
    fs = r.get("health_fail_since")
    if fs is not None and now - float(fs) >= LOCAL_FAIL_S:
        crashed = not ugs.live(r["local_name"]) or r.get("state") == "crashed"
        return "failing", {"cause": "crashed" if crashed else "local", "since": float(fs),
                           "status": None if crashed else status,
                           "why": ugs.local_failure(r)}
    if hh and hh.get("state") == "down" and not good:
        what = " ".join(str(x) for x in (hh.get("last_outcome"), hh.get("last_code")) if x not in (None, ""))
        return "failing", {"cause": "hub", "since": ugs._epoch(hh.get("since"), now), "status": None,
                           "why": ugs.md_plain(what or "no answer", 80)}
    if good:
        return "healthy", {}
    return "quiet", {"reason": "settling", "status": status, "why": why}


def recommend(inc: dict) -> str:
    if inc.get("cause") == "local" and inc.get("status") is not None:
        return "builder"
    return "restart"



def _load() -> dict:
    st = db.get_setting(STATE_KEY, {}) or {}
    if not isinstance(st, dict):
        st = {}
    st.setdefault("task_id", None)
    st.setdefault("open", False)
    st.setdefault("asked", [])
    st.setdefault("closed_at", None)
    st["incidents"] = {k: v for k, v in (st.get("incidents") or {}).items() if isinstance(v, dict)}
    st["bells"] = {k: v for k, v in (st.get("bells") or {}).items() if isinstance(v, (int, float))}
    return st


def _task(tid: Any) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE id=? AND category=? AND business_id IS NULL", (tid, CATEGORY)) \
        if isinstance(tid, int) else None


def locals_of(t: dict) -> list[str]:
    """The services a question is about (its ref `ugs:<local>[,<local>…]`)."""
    ref = t.get("ref") or ""
    if not ref.startswith("ugs:"):
        return []
    return [x for x in ref[4:].split(",") if ugs.valid_local(x)]



def _when(ts: float) -> str:
    return time.strftime("%b %d, %H:%M UTC", time.gmtime(ts))


def _name(r: dict | None, local: str) -> str:
    doc = ugs.read_manifest(local) if r else {}
    return ugs.md_plain(doc.get("name") or local, 60) or local


def _options(incs: list[dict]) -> list[str]:
    many = len(incs) > 1
    recs = {recommend(i) for i in incs}
    rec = "builder" if recs == {"builder"} else "restart"
    out = []
    for k in ("restart", "builder", "stop"):
        o = WORDS[f"opt_{k}_many" if many else f"opt_{k}"]
        out.append(o + RECOMMENDED if k == rec else o)
    return out


def _choice(answer: str) -> str | None:
    a = (answer or "").strip()
    if a.endswith(RECOMMENDED.strip()):
        a = a[:-len(RECOMMENDED.strip())].strip()
    for k in ("restart", "builder", "stop"):
        if a in (WORDS[f"opt_{k}"], WORDS[f"opt_{k}_many"]):
            return k
    return None


def _crashes(inc: dict, r: dict | None) -> int:
    return int(inc.get("crashes") or (r or {}).get("crashes") or ugs.HOLD_AFTER_CRASHES)


def recovering(inc: dict | None) -> bool:
    return bool(inc and inc.get("healthy_since"))


def _service_lines(local: str, inc: dict, r: dict | None) -> list[str]:
    name = _name(r, local)
    w = WORDS["cause"]
    cause = inc.get("cause") or "local"
    what = w[cause].format(n=_crashes(inc, r), why=inc.get("why") or "no answer")
    if recovering(inc):
        return [f"**{name}** (`{local}`): " + WORDS["recovering"].format(
            when=_when(float(inc["healthy_since"])), mins=RECOVER_S // 60, what=what) + "."]
    lines = [f"**{name}** (`{local}`): {what} — {WORDS['since'].format(when=_when(float(inc.get('since') or 0)))}."]
    hh = ugs.hub_health(ugs.lead_view(r)) if r else None
    if hh and hh.get("state") != "unknown":
        last = " ".join(str(x) for x in (hh.get("last_outcome"), hh.get("last_code")) if x not in (None, ""))
        k = ugs.own_health_state(hh, r or {})
        lines.append(WORDS["hub_line"].format(
            state=WORDS["hub_state"].get(k) or ugs.md_plain(k, 40),
            last=WORDS["hub_last"].format(what=ugs.md_plain(last, 60)) if last else "",
            uptime=WORDS["hub_uptime"].format(pct=ugs._pct(hh["uptime_7d"])) if hh.get("uptime_7d") is not None
            else ""))
    if r and cause in ("hub", "held") and r.get("health_fail_since") is not None:
        lines.append(WORDS["here_line"].format(why=ugs.md_plain(ugs.local_failure(r), 200)))
    return lines


def _compose(want: list[str], st: dict, rows: dict[str, dict]) -> dict:
    incs = [st["incidents"][x] for x in want]
    back = all(recovering(i) for i in incs)
    if len(want) == 1:
        title = WORDS["title_recovering_one" if back else "title_one"].format(name=_name(rows.get(want[0]), want[0]))
    else:
        title = WORDS["title_recovering_many" if back else "title_many"].format(n=len(want))
    parts = []
    for x in want:
        parts.append("\n".join(_service_lines(x, st["incidents"][x], rows.get(x))))
    recs = {recommend(i) for i in incs}
    parts.append(WORDS["advice"]["builder" if recs == {"builder"} else "restart"] + " " + WORDS["callers"])
    return {"title": title[:200], "body": "\n\n".join(parts)[:4000], "options": _options(incs),
            "ref": "ugs:" + ",".join(want), "links": [{"title": WORDS["link"], "url": "#/services"}]}


def _closed_note(left: dict[str, str]) -> str:
    by: dict[str, list[str]] = {}
    for local, why in left.items():
        by.setdefault(why if why in WORDS["closed"] else "gone", []).append(local)
    what = "; ".join(WORDS["closed"][k].format(locals=", ".join(sorted(v)), **{"is": "is" if len(v) == 1 else "are"})
                     for k, v in sorted(by.items()))
    return WORDS["closed_note"].format(what=what or WORDS["closed"]["healthy"].format(locals="it", **{"is": "is"}))



def alert_pass(now: float | None = None) -> dict:
    now = time.time() if now is None else now
    st = _load()
    before = json.dumps(st, sort_keys=True, default=str)
    rows = {r["local_name"]: r for r in ugs.rows()}
    inc = st["incidents"]
    left: dict[str, str] = {}
    failing: list[str] = []
    for local, r in rows.items():
        kind, f = classify(r, now)
        cur = inc.get(local)
        if kind == "failing":
            failing.append(local)
            n = int(r.get("crashes") or 0) or (cur or {}).get("crashes") or None
            if cur is None:
                inc[local] = {"since": f["since"], "cause": f["cause"], "status": f.get("status"), "why": f["why"],
                              "crashes": n, "healthy_since": None, "handled": None, "handled_at": None}
            else:
                cur.update(cause=f["cause"], status=f.get("status"), why=f["why"], crashes=n, healthy_since=None)
        elif kind == "healthy" and cur is not None:
            cur["healthy_since"] = cur.get("healthy_since") or now
            if now - float(cur["healthy_since"]) >= RECOVER_S:
                left[local] = "healthy"
                inc.pop(local)
        elif kind == "gone" and cur is not None:
            left[local] = f["reason"]
            inc.pop(local)
        elif cur is not None:
            cur["healthy_since"] = None
    for local in [x for x in inc if x not in rows]:
        left[local] = "gone"
        inc.pop(local)
    t = _task(st["task_id"])
    if t is None or t["status"] != "open":
        o = open_question()
        if o is not None:
            if t is not None and st["open"]:
                _handled(st, t, now)
            t = o
            st.update(task_id=o["id"], open=True, asked=locals_of(o))
    elif not st["open"]:
        st.update(open=True, asked=locals_of(t))
    if st["open"] and (t is None or t["status"] != "open"):
        _handled(st, t, now)
    for local, c in inc.items():
        if c.get("handled") == "answered" and c.get("healthy_since") is None and local in failing \
                and now - float(c.get("handled_at") or 0) >= ACT_GRACE_S:
            c.update(handled=None, handled_at=None)
    want = sorted(x for x, c in inc.items() if c.get("handled") is None)
    changed_task = False
    if t is not None and t["status"] == "open" and st["open"]:
        if not want:
            _close(t, _closed_note({x: left.get(x, "healthy") for x in st["asked"]}), now)
            st.update(open=False, asked=[], closed_at=now)
            changed_task = True
        else:
            q = _compose(want, st, rows)
            if q["ref"] != t.get("ref") or q["body"] != t.get("body") or q["title"] != t.get("title") \
                    or json.dumps(q["options"]) != (t.get("options") or "[]"):
                _write(t["id"], q, now)
                changed_task = True
            _ring(want, st, rows, t["id"], now)
            st["asked"] = want
    elif want and any(inc[x].get("healthy_since") is None for x in want):
        q = _compose(want, st, rows)
        if t is not None and st.get("closed_at") and now - float(st["closed_at"]) < REOPEN_S:
            _write(t["id"], q, now, reopen=True)
            tid = t["id"]
        else:
            tid = _insert(q, now)
        st.update(task_id=tid, open=True, asked=want)
        _ring(want, st, rows, tid, now)
        changed_task = True
    if changed_task:
        events.state(None, "tasks")
    if json.dumps(st, sort_keys=True, default=str) != before:
        db.set_setting(STATE_KEY, st)
    return {"open": st["task_id"] if st["open"] else None, "failing": failing, "changed": changed_task}


def _handled(st: dict, t: dict | None, now: float) -> None:
    how = "answered" if t and t["status"] == "answered" else "dismissed"
    at = float((t or {}).get("updated_at") or now)
    for local in st["asked"]:
        c = st["incidents"].get(local)
        if c is not None and c.get("handled") is None:
            c.update(handled=how, handled_at=at)
    st.update(open=False, closed_at=at)


def _insert(q: dict, now: float) -> int:
    tid = db.insert("tasks", {"business_id": None, "list": "question", "category": CATEGORY, "ref": q["ref"],
                              "title": q["title"], "body": q["body"], "options": db.jdump(q["options"]),
                              "links": db.jdump(q["links"]), "owner": "user", "status": "open",
                              "created_by": "supervisor", "created_at": now, "updated_at": now})
    events.emit("system", f"services: asked the member about {q['ref'][4:]} — failing its health check")
    return tid


def _write(tid: int, q: dict, now: float, *, reopen: bool = False) -> None:
    fields = {"ref": q["ref"], "title": q["title"], "body": q["body"], "options": db.jdump(q["options"]),
              "links": db.jdump(q["links"]), "updated_at": now}
    if reopen:
        fields.update(status="open", answer=None, answered_by=None, answer_seen=0, routed=None)
        events.emit("system", f"services: the health question #{tid} is open again ({q['ref'][4:]})")
    db.update("tasks", "id", tid, fields)


def _close(t: dict, note: str, now: float) -> None:
    db.x("UPDATE tasks SET status='dismissed', answer=?, answered_by=NULL, updated_at=? WHERE id=? AND status='open'",
         (note, now, t["id"]))
    events.emit("system", f"services: the health question #{t['id']} closed — {note}")


def _ring(want: list[str], st: dict, rows: dict[str, dict], tid: int, now: float) -> None:
    """One bell per service per BELL_EVERY_S (a reopened question rings for none rung for lately)."""
    for local in want:
        if now - float(st["bells"].get(local) or 0) < BELL_EVERY_S:
            continue
        inc = st["incidents"][local]
        db.notify(None, "error", WORDS["bell"].format(name=_name(rows.get(local), local),
                                                     why=WORDS["cause"][inc.get("cause") or "local"].format(
                                                         n=_crashes(inc, rows.get(local)),
                                                         why=inc.get("why") or "no answer")), task_id=tid)
        st["bells"][local] = now
    for local in [x for x, at in st["bells"].items() if now - float(at) >= BELL_EVERY_S and x not in want]:
        st["bells"].pop(local, None)


def open_question() -> dict | None:
    """The open health question, if there is one."""
    return db.q1("SELECT * FROM tasks WHERE business_id IS NULL AND list='question' AND category=? AND status='open' "
                 "ORDER BY id DESC LIMIT 1", (CATEGORY,))



def answer_hook(t: dict, answer: str) -> bool:
    if (t.get("category") or "") != CATEGORY or t.get("business_id"):
        return False
    who = t.get("answered_by")
    if who and not caller.is_member(who):
        return False
    choice = _choice(answer)
    if choice is None:
        return False
    from . import ugs_builder
    done, failed = [], []
    for local in locals_of(t):
        try:
            r = ugs.need(local)
            if choice == "restart":
                ugs.restart(local, who=caller.MEMBER)
            elif choice == "stop":
                ugs.stop(local, who=caller.MEMBER)
            else:
                doc = ugs.read_manifest(local)
                inc = (_load()["incidents"].get(local) or {})
                what = ugs.md_plain(WORDS["cause"].get(inc.get("cause") or "local", WORDS["cause"]["local"]).format(
                    n=_crashes(inc, r), why=inc.get("why") or ugs.local_failure(r)), 300)
                ugs_builder.launch(local, WORDS["builder_request"].format(what=what,
                                                                         health=doc.get("health") or "/health"),
                                   who=caller.MEMBER)
            done.append(local)
        except ugs.Refused as e:
            failed.append(WORDS["said_failed"].format(local=local, why=e.message))
        except Exception as e:
            failed.append(WORDS["said_failed"].format(local=local, why=f"{type(e).__name__}: {e}"[:200]))
    st = _load()
    now = time.time()
    for local in locals_of(t):
        if local in st["incidents"]:
            st["incidents"][local].update(handled="answered", handled_at=now)
    st.update(open=False, closed_at=now)
    db.set_setting(STATE_KEY, st)
    said = (WORDS[f"said_{choice}"].format(locals=", ".join(done)) if done else "") + "".join(failed)
    db.notify(None, "warn" if failed else "info", said.strip(), task_id=t["id"])
    events.state(None, "tasks")
    events.state(None, "ugs")
    return True


def register_hooks(hooks: list | None = None) -> None:
    """Adds the answer hook to app.ANSWER_HOOKS (once)."""
    if hooks is None:
        from . import app
        hooks = app.ANSWER_HOOKS
    if answer_hook not in hooks:
        hooks.append(answer_hook)



def source(t: dict) -> dict:
    from . import app_access
    locs = locals_of(t)
    names = ", ".join(locs) or "?"
    owner = app_access.known_owner_name()
    who = f"@{owner}" if owner else "The owner"
    return {"business_id": None, "business_name": "", "market_name": "", "variant_label": "", "ref_label": "",
            "href": "#/services", "recovering": question_recovering(t),
            "label": WORDS["source_one"].format(local=names) if len(locs) <= 1
            else WORDS["source_many"].format(locals=names),
            "tip": WORDS["source_tip"], "guest_title": WORDS["guest_title"].format(owner=who, local=names),
            "guest_wait": WORDS["guest_wait"].format(owner=who)}


def question_recovering(t: dict, st: dict | None = None) -> bool:
    """Every service the question is about answers its health check again (recovering — it closes by itself after RECOVER_S): the question stays, its card and the Tasks count are not red meanwhile."""
    if (t.get("category") or "") != CATEGORY:
        return False
    incs = (st or _load())["incidents"]
    locs = locals_of(t)
    return bool(locs) and all(recovering(incs.get(x)) for x in locs)


def alarm_count(rows: list[dict], guest: bool) -> int:
    if guest:
        return 0
    mine = [t for t in rows if (t.get("category") or "") == CATEGORY]
    st = _load() if mine else None
    return sum(1 for t in mine if not question_recovering(t, st))
