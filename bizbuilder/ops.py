from __future__ import annotations

import threading
import time
import traceback

from fastapi import APIRouter, Body, HTTPException, Request

from . import (browser, config, db, events, footprint, licensing, processes, ram, reconcile, resources,
               scheduler_scripts, sizing)

router = APIRouter()

SPEC: dict[str, tuple] = {
    "mem_warn_pct": (float, 1, 100), "mem_critical_pct": (float, 1, 100),
    "disk_warn_gb": (float, 0, 100_000), "disk_warn_pct": (float, 0, 100),
    "disk_critical_gb": (float, 0, 100_000), "disk_critical_pct": (float, 0, 100),
    "critical_samples": (int, 1, 30), "recover_samples": (int, 1, 60),
    "reconcile_every_minutes": (int, 0, 1440), "reconcile_bot_daily": (bool, None, None),
    "question_review_daily": (bool, None, None),
    "ram_op_max_pct": (float, 10, 90), "ram_headroom_pct": (float, 0, 50),
}
UPGRADE_PLANS = ("invite", "starter")


def upgrade_view() -> dict:
    from . import tier
    out = dict(resources.UPGRADE_WORDS)
    v = tier.view()
    plans = None
    if v.get("plan") in UPGRADE_PLANS and config.CONSOLE_URL:
        plans = {"url": f"{config.CONSOLE_URL}/upgrade?plan=base", "label": out["plans"], "tip": out["plans_tip"],
                 "note": out["plans_note"].format(title=v.get("title") or v["plan"])}
    out["plans_link"] = plans
    out["console_url"] = f"{config.CONSOLE_URL}/" if config.CONSOLE_URL else None
    return out


def work_allowed() -> bool:
    """False while machine resources are exhausted: no collectors, monitors or new robot runs."""
    return not resources.paused()


def capacity_refusal() -> str | None:
    """Why no NEW business may be made now: the machine out of (or low on) resources, or the member's business data full against the plan's limit (data_quota.py) — None when one may."""
    from . import data_quota
    return resources.capacity_refusal() or data_quota.new_business_refusal()


_hooked = False


def ensure_hooks() -> None:
    """Register the resources-question answer hook (app imports this module before it defines ANSWER_HOOKS, so this happens on first use, not at import)."""
    global _hooked
    if _hooked:
        return
    from . import app as _app
    if resources.answer_hook not in _app.ANSWER_HOOKS:
        _app.ANSWER_HOOKS.append(resources.answer_hook)
    _hooked = True


_errors: dict[str, float] = {}


def _guard(name: str, fn) -> None:
    try:
        fn()
    except Exception:
        if time.time() - _errors.get(name, 0) > 600:
            _errors[name] = time.time()
            events.emit("error", f"ops {name} failed:\n" + traceback.format_exc()[-1500:])


def _shadow_tick() -> None:
    from . import shadow
    shadow.tick()


_registrations: dict[str, threading.Thread | None] = {"thread": None}


def _registration_tick() -> None:
    """In a thread of its own, one at a time: it may start robots and have pages closed for every business."""
    from . import registration
    t = _registrations["thread"]
    if t is not None and t.is_alive() or not registration.due():
        return
    t = _registrations["thread"] = threading.Thread(target=_guard, args=("registration", registration.tick), daemon=True,
                                                    name="registration-pass")
    t.start()


_connections: dict[str, threading.Thread | None] = {"thread": None}


def _connections_tick() -> None:
    """In a thread of its own, never the registrations' one: a renewal must not wait until a page is closed."""
    from . import connections
    t = _connections["thread"]
    if t is not None and t.is_alive() or not connections.due():
        return
    t = _connections["thread"] = threading.Thread(target=_guard, args=("connections", connections.tick), daemon=True,
                                                  name="connections-pass")
    t.start()


def tick() -> None:
    """Called by orchestrator.tick() every few seconds; cheap, never raises."""
    _guard("hooks", ensure_hooks)
    _guard("resources", resources.tick)
    _guard("reconcile", reconcile.tick)
    _guard("footprint", footprint.tick)
    _guard("projections", _projections_tick)
    _guard("shadow", _shadow_tick)
    _guard("sizing", sizing.tick)
    _guard("dashboard", _dashboard_tick)
    _guard("labels", _labels_tick)
    _guard("label_issues", _label_issues_tick)
    _guard("audit_watch", _audit_watch_tick)
    _guard("collector_review", _collector_review_tick)
    _guard("outcome_own", _outcome_own_tick)
    _guard("maintenance", _maintenance_tick)
    _guard("publishing", _publishing_tick)
    _guard("outcomes_share", _outcomes_share_tick)
    _guard("store", _store_tick)
    _guard("app_access", _app_access_tick)
    _guard("tier", _tier_tick)
    _guard("data_quota", _data_quota_tick)
    _guard("host", _host_tick)
    _guard("earnings", _earnings_tick)
    _guard("hub_commands", _hub_commands_tick)
    _guard("ugs", _ugs_tick)
    _guard("exit", _exit_tick)
    _guard("process_steps", _process_steps_tick)
    _guard("process_robot", _process_robot_tick)
    _guard("process", _process_tick)
    _guard("member_asks", _member_asks_tick)
    _guard("registration", _registration_tick)
    _guard("connections", _connections_tick)
    _guard("partner_mail", _partner_mail_tick)
    _guard("groups_inbox", _groups_inbox_tick)
    _guard("ugs_reask", _ugs_reask_tick)
    _guard("group_vault", _group_vault_tick)
    _guard("risk", _risk_tick)
    _guard("regroup", _regroup_tick)
    _guard("investigations", _investigations_tick)
    _guard("action_alerts", _alerts_tick)
    _guard("content_rights", _content_rights_tick)
    _guard("images", _images_tick)
    _guard("listing_content", _listings_tick)
    _guard("mail_waits", _mail_waits_tick)


def _content_rights_tick() -> None:
    from . import content_rights
    content_rights.tick()


def _images_tick() -> None:
    from . import image_make, images
    images.tick()
    image_make.tick()


def _listings_tick() -> None:
    from . import listing_content
    listing_content.tick()


def _mail_waits_tick() -> None:
    from . import mailbox
    if mailbox._waits:
        from . import agent_api
        agent_api.mail_sweep()


_risk_ticked: dict = {}


def _risk_tick() -> None:
    from . import risk
    risk.resume_answers()
    if not risk.enabled() or not risk.parts():
        return
    if time.time() - _risk_ticked.get("at", 0) < 15:
        return
    _risk_ticked["at"] = time.time()
    for b in db.businesses():
        risk.tick(b, "tick")
    fill = risk._part("risk_backfill")
    if fill is not None:
        fill.tick()


def _regroup_tick() -> None:
    from . import regroup
    regroup.tick()


def _investigations_tick() -> None:
    from . import investigation
    investigation.tick()


def _alerts_tick() -> None:
    from . import action_alerts
    action_alerts.tick()


def _exit_tick() -> None:
    from . import execution
    execution.tick()


def _process_steps_tick() -> None:
    from . import bizproc_code
    bizproc_code.tick()


def _process_robot_tick() -> None:
    from . import bizproc_robot
    bizproc_robot.tick()


def _process_tick() -> None:
    from . import bizproc_ops
    bizproc_ops.tick()


def _member_asks_tick() -> None:
    from . import member_asks
    member_asks.tick()


def _partner_mail_tick() -> None:
    from . import mailplug
    mailplug.tick()


def _projections_tick() -> None:
    from . import projections
    projections.tick()


def _labels_tick() -> None:
    from . import labels
    labels.tick()


def _audit_watch_tick() -> None:
    from . import audit_watch
    audit_watch.tick()


def _collector_review_tick() -> None:
    from . import collector_review
    collector_review.tick()


def _outcome_own_tick() -> None:
    from . import outcome_own
    outcome_own.tick()


def _label_issues_tick() -> None:
    from . import label_issues
    label_issues.tick()


def _maintenance_tick() -> None:
    from . import maintenance
    maintenance.tick()


def _publishing_tick() -> None:
    from . import publishing
    publishing.tick()


def _outcomes_share_tick() -> None:
    from . import outcomes_share
    outcomes_share.tick()


def _tier_tick() -> None:
    from . import tier
    tier.tick()


def _data_quota_tick() -> None:
    from . import data_quota
    data_quota.tick()


def _earnings_tick() -> None:
    from . import earnings_report
    earnings_report.tick()


def _hub_commands_tick() -> None:
    from . import hub_commands
    hub_commands.tick()


def _ugs_tick() -> None:
    from . import ugs
    ugs.tick()


def _groups_inbox_tick() -> None:
    from . import ugs
    ugs.inbox_tick()


def _ugs_reask_tick() -> None:
    from . import ugs_reask
    ugs_reask.tick()


def _host_tick() -> None:
    from . import host_info
    host_info.tick()


def _app_access_tick() -> None:
    from . import app_access
    app_access.tick()


def _group_vault_tick() -> None:
    from . import group_vault
    group_vault.tick()


def _store_tick() -> None:
    from . import appstore
    appstore.tick()


def _dashboard_tick() -> None:
    from . import dashboard
    dashboard.tick()



def _markets() -> tuple[int, int]:
    bs = db.businesses()
    running = sum(1 for b in bs if b["started"] and b["status"] in (*resources.ACTIVE, "resources"))
    return running, len(bs)


def state_view(s: dict | None) -> dict:
    st = resources.state()
    out: dict = {"level": resources.machine_level(s, st), "paused": bool(st.get("paused")),
                 "state": st, "can_resume": resources.can_resume(s), "thresholds": resources.thresholds(),
                 "sampled_at": s["t"] if s else None, "cpu": None, "mem": None, "disk": None, "disks": []}
    if s:
        lv = s["levels"]
        out["cpu"] = {**s["cpu"], "level": lv["cpu"]}
        out["mem"] = {**s["mem"], "level": lv["mem"]}
        out["disk"] = s["disk"]
        out["disks"] = s["disks"]
    rep = reconcile.get()
    out["reconcile"] = {"id": rep["id"], "started_at": rep["started_at"], "finished_at": rep.get("finished_at"),
                        "trigger": rep["trigger"], "summary": rep.get("summary"),
                        "bot": (rep.get("bot") or {}).get("status"),
                        "questions": (rep.get("questions") or {}).get("status") or "off"} if rep else None
    out["markets_running"], out["markets"] = _markets()
    return out


def _browser_use(bid: str) -> str:
    """Who uses a business's browser right now (the browser module's own state)."""
    if (browser._control.get(bid) or {}).get("who") == "human":
        return "driven by you"
    if time.time() - browser._viewers.get(bid, 0) <= browser.VIEWER_TTL:
        return "watched"
    return ""


BROWSER_WORDS = {"cloud": "open in the cloud", "local": "open", "closed": "closed",
                 "member": "open on your computer",
                 "cloud_tip": "Its browser runs in Browser Use's cloud: no memory on this machine — billed while it "
                              "is open (Settings → Browser)",
                 "local_tip": "Its browser runs on this machine: its Chromium's memory",
                 "member_tip": "Its browser runs in Chrome on your computer (Browser Link): no memory on this "
                               "machine, nothing billed"}


def _browser_cell(bid: str, e: dict) -> dict:
    st = browser.open_state(bid)
    where = st["where"] if st["open"] else ("local" if e.get("browser") else None)
    return {"browser": bool(where), "browser_where": where, "browser_words": BROWSER_WORDS[where or "closed"],
            "browser_tip": BROWSER_WORDS.get(f"{where}_tip") or ""}


def _collectors_running() -> dict[str, int]:
    ids = [int(k.split(":", 1)[1]) for k in list(scheduler_scripts._running) if k.startswith("collectors:")]
    out: dict[str, int] = {}
    if ids:
        for r in db.q(f"SELECT business_id FROM collectors WHERE id IN ({','.join('?' for _ in ids)})", ids):
            out[r["business_id"]] = out.get(r["business_id"], 0) + 1
    return out


def _license_note(b: dict) -> str | None:
    """The delete dialog's note for business `b` (licensing.delete_note's text; no network), never raising — the panel draws without it."""
    try:
        return (licensing.delete_note(b) or {}).get("text")
    except Exception as e:
        events.emit("error", f"the Resources panel's license note: {type(e).__name__}: {str(e)[:300]}")
        return None


def resources_view() -> dict:
    s = resources.sample()
    if resources.sizes_stale():
        resources.invalidate_sizes()
        resources.refresh_sizes(wait=1.5)
    else:
        resources.refresh_sizes()
    out = state_view(s)
    out["history"] = list(resources._history)
    sz = resources.sizes()
    procs = (s or {}).get("procs") or {}
    by_b, run_rss = procs.get("by_business") or {}, procs.get("runs") or {}
    running = _collectors_running()
    rows = []
    for b in db.businesses():
        e = by_b.get(b["id"]) or {}
        size = sz["items"].get(f"b:{b['id']}") or {}
        runs = db.q("SELECT id, title, kind FROM runs WHERE business_id=? AND status='running' AND kind!='scheduler'",
                    (b["id"],))
        rows.append({"id": b["id"], "name": b["name"], "status": b["status"], "stage": b["stage"],
                     "started": bool(b["started"]), "folder": b["folder"], "folder_bytes": size.get("bytes"),
                     "folder_partial": bool(size.get("partial")),
                     "robots": [{"id": r["id"], "title": r["title"], "kind": r["kind"], "rss": run_rss.get(r["id"])}
                                for r in runs],
                     "robot_rss": e.get("robot_rss", 0), **_browser_cell(b["id"], e),
                     "browser_rss": e.get("browser_rss", 0), "browser_use": _browser_use(b["id"]),
                     "collectors_running": running.get(b["id"], 0),
                     "collectors": db.q1("SELECT COUNT(*) n FROM collectors WHERE business_id=? AND status='active'",
                                         (b["id"],))["n"],
                     "license_note": _license_note(b)})
    out["businesses"] = rows
    from . import aio_wait
    out["app"] = {"rss": procs.get("app_rss"), "other_rss": procs.get("other_rss"), "processes": procs.get("processes"),
                  "asyncio_wait_fix": aio_wait.status()}
    out["data"] = [{"key": k, "label": label, "path": str(p), **(sz["items"].get(k) or {})}
                   for k, (label, p) in resources.app_dirs().items()]
    out["sizes_at"], out["sizes_running"] = sz["at"], sz["running"]
    mem, d = (s or {}).get("mem") or {}, (s or {}).get("disk") or {}
    from .orchestrator import queue_age_s, robot_slots, trade_slots
    from . import ui_slot
    out["machine"] = {"cores": ((s or {}).get("cpu") or {}).get("cores"), "ram": mem.get("machine_total"),
                      "app_limit": mem.get("limit") if mem.get("source") == "cgroup" else None,
                      "disk_total": d.get("total"), "disk_free": d.get("free"),
                      "disk_source": d.get("source") or ("filesystem" if d else None),
                      "disk_plan": d.get("plan"), "disk_words": d.get("words"),
                      "max_concurrent_runs": robot_slots(),
                      "trade_slots": trade_slots() if robot_slots() > 0 else 0,
                      "ui_slots": ui_slot.slots() if robot_slots() > 0 else 0,
                      "queue_age_s": queue_age_s(),
                      "edition": config.EDITION}
    out["upgrade"] = upgrade_view()
    out["ram"] = ram.view()
    out["footprint"] = footprint.table()
    from . import maintenance
    try:
        out["maintenance"] = maintenance.summary()
    except Exception:
        out["maintenance"] = None
    out["trash_keep"] = maintenance.trash_keep_words()
    return out


def resources_snapshot() -> dict:
    """Compact and JSON-able (no history, no paths of member files): for support tickets."""
    v = resources_view()
    return {"level": v["level"], "paused": v["paused"], "reason": v["state"].get("reason"),
            "sampled_at": v["sampled_at"], "cpu": v["cpu"] and {k: v["cpu"].get(k) for k in ("pct", "load", "cores")},
            "mem": v["mem"] and {k: v["mem"].get(k) for k in ("source", "used", "limit", "pct", "high", "oom_kill",
                                                               "swap_used", "swap_total", "machine_total")},
            "disks": [{k: d.get(k) for k in ("total", "free", "pct_free")} | {"source": d.get("source") or "filesystem"}
                      | ({k: d.get(k) for k in ("plan", "data_separate", "updated_at", "host_fs")}
                         if d.get("source") == "container" else {}) for d in v["disks"]],
            "markets_running": v["markets_running"], "markets": v["markets"], "machine": v["machine"],
            "businesses": [{k: r[k] for k in ("name", "status", "folder_bytes", "robot_rss", "browser_rss",
                                              "browser_where", "collectors_running")} | {"robots": len(r["robots"])}
                           for r in v["businesses"]],
            "app_data": {d["key"]: d.get("bytes") for d in v["data"]}, "app_rss": v["app"]["rss"],
            "thresholds": v["thresholds"], "ram": ram.snapshot()}


def settings_view() -> dict:
    return {**resources.thresholds(), **reconcile.settings()}



@router.get("/api/ops/state")
def get_state():
    ensure_hooks()
    return state_view(resources.sample())


@router.get("/api/ops/resources")
def get_resources():
    ensure_hooks()
    return resources_view()


@router.get("/api/ops/processes")
def get_processes(request: Request, scope: str = "app"):
    processes.member_only(request)
    return processes.view(scope)


@router.post("/api/ops/processes/{pid}/stop")
def post_process_stop(pid: int, request: Request, body: dict = Body(default={})):
    return processes.stop(pid, body, request)


@router.get("/api/ops/snapshot")
def get_snapshot():
    return resources_snapshot()


@router.get("/api/ops/settings")
def get_settings():
    return settings_view()


@router.post("/api/ops/settings")
def post_settings(body: dict = Body(...)):
    new = settings_view()
    for k, v in body.items():
        if k not in SPEC:
            raise HTTPException(422, f"unknown setting {k}")
        kind, lo, hi = SPEC[k]
        if kind is bool:
            if not isinstance(v, bool):
                raise HTTPException(422, f"{k} must be true or false")
            new[k] = v
            continue
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise HTTPException(422, f"{k} must be a number")
        if kind is int and x != int(x):
            raise HTTPException(422, f"{k} must be a whole number")
        if not lo <= x <= hi:
            raise HTTPException(422, f"{k} must be between {lo:g} and {hi:g}")
        new[k] = int(x) if kind is int else x
    if new["mem_critical_pct"] < new["mem_warn_pct"]:
        raise HTTPException(422, "the memory level that stops the robots must be at or above the warning level")
    if new["ram_op_max_pct"] + new["ram_headroom_pct"] > 100:
        raise HTTPException(422, "one heavy operation's share and the memory kept free add up to more than 100%")
    if new["disk_critical_gb"] > new["disk_warn_gb"] or new["disk_critical_pct"] > new["disk_warn_pct"]:
        raise HTTPException(422, "the free-disk level that stops the robots must be at or below the warning level")
    if 0 < new["reconcile_every_minutes"] < 5:
        raise HTTPException(422, "reconcile_every_minutes: 0 (off) or at least 5")
    for k in body:
        db.set_setting(k, new[k])
    events.emit("system", "operations settings changed: " + ", ".join(f"{k}={new[k]}" for k in body))
    resources.sample(force=True)
    events.state(None, "resources")
    return settings_view()


@router.post("/api/ops/resume")
def post_resume():
    ensure_hooks()
    try:
        n = resources.resume_anyway()
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "resumed": n}


@router.post("/api/ops/free-disk")
def post_free_disk(request: Request, body: dict = Body(default={})):
    empty = bool((body or {}).get("empty_trash"))
    if empty:
        from . import maintenance
        maintenance.member_only(request)
    names = (body or {}).get("trash_names")
    if names is not None and (not isinstance(names, list) or not all(isinstance(n, str) for n in names)):
        raise HTTPException(422, "trash_names must list the confirmed trash entries")
    out = resources.free_disk(empty_trash=empty, trash_names=names)
    out["freed"] = resources.fmt_bytes(out["freed_bytes"])
    return out


@router.post("/api/ops/fewer-robots")
def post_fewer_robots():
    db.set_setting("max_concurrent_runs", 1)
    events.emit("supervisor", "resources: robots running at once set to 1 (Resolve)")
    events.state(None, "resources")
    return {"ok": True, "max_concurrent_runs": 1}


@router.post("/api/ops/reconcile")
def post_reconcile(deterministic: bool = False):
    try:
        return reconcile.run("button", bot=not deterministic)
    except RuntimeError as e:
        raise HTTPException(409, str(e))


@router.get("/api/ops/reconcile")
def get_reconcile():
    return {"report": reconcile.get(), "history": reconcile.history(), "questions": reconcile.last_questions()}


@router.get("/api/ops/reconcile/{rid}")
def get_reconcile_report(rid: str):
    rep = reconcile.get(rid)
    if not rep:
        raise HTTPException(404, "unknown review")
    return rep
