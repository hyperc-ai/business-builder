"""Collectors and monitors: scripts the robot wrote, run by the app on their schedule with no LLM in the loop."""
from __future__ import annotations

import math
import os
import re
import shlex
import sys
import threading
import time

from . import config, db, events

_running: set[str] = set()
_lock = threading.Lock()


def parse_every(s: str | float | int | None) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = str(s).strip().lower()
    named = {"hourly": 60, "daily": 1440, "weekly": 10080, "monthly": 43200}
    if t in named:
        return float(named[t])
    m = re.match(r"^(?:every\s+)?(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hr|hour|hours|d|day|days|w|week|weeks)?$", t)
    if not m:
        return None
    n = float(m.group(1))
    unit = (m.group(2) or "m")[0]
    return {"s": n / 60, "m": n, "h": n * 60, "d": n * 1440, "w": n * 10080}[unit]


def next_slot(slot: float | None, every_s: float, started: float, ended: float) -> tuple[float, float]:
    every_s = max(float(every_s), 1.0)
    anchor = started if slot is None or float(slot) > started + every_s else float(slot)
    if anchor > started:
        nxt = anchor
    else:
        nxt = anchor + (math.floor((started - anchor) / every_s) + 1) * every_s
    return max(nxt, ended + min(max(0.0, ended - started), every_s)), nxt


def scheduler_run(business_id: str) -> str:
    """The per-business console tab that collects script output."""
    r = db.q1("SELECT id FROM runs WHERE business_id=? AND kind='scheduler'", (business_id,))
    if r:
        return r["id"]
    rid = db.new_id("run")
    db.insert("runs", {"id": rid, "business_id": business_id, "kind": "scheduler", "role": "scheduler",
                       "title": "Scheduler · collectors & monitors", "status": "running", "created_at": db.now(),
                       "started_at": db.now(), "prompt": "", "meta": "{}"})
    return rid


def _env(b: dict) -> dict:
    from . import connections, ram
    env = dict(os.environ)
    env.update(ram.scratch_env(b["id"]))
    env.update({"HCB_HOME": str(config.HOME), "HCB_URL": f"http://127.0.0.1:{config.PORT}",
                "HCB_BUSINESS": b["id"], "HCB_RUN": scheduler_run(b["id"]), "HCB_PYTHON": sys.executable,
                "PATH": f"{os.path.dirname(sys.executable)}{os.pathsep}{env.get('PATH', '')}"})
    env.pop("HCB_CONNECTIONS", None)
    if connections.offered():
        env["HCB_CONNECTIONS"] = "on"
    return env


def run_script(b: dict, table: str, row: dict, info: dict | None = None) -> tuple[int, str]:
    """Run a collector or a scripted monitor once, now."""
    key = f"{table}:{row['id']}"
    with _lock:
        if key in _running:
            return -2, "already running"
        _running.add(key)
    try:
        return _run(b, table, row, info if info is not None else {})
    finally:
        with _lock:
            _running.discard(key)


def _run(b: dict, table: str, row: dict, info: dict) -> tuple[int, str]:
    from . import ram
    if (db.business(b["id"]) or {}).get("status") == "archived":
        return -2, "the business is archived"
    kind = table[:-1]
    cmd = row["command"] if table == "collectors" else row["script"]
    every_s = float(row["every_minutes"]) * 60
    slot = row.get("slot_at")
    if slot is None:
        slot = min(float(row.get("next_at") or db.now()), db.now())
        db.update(table, "id", row["id"], {"slot_at": slot})
    got = ram.lease(business_id=b["id"], kind=kind, name=row["name"], command=cmd,
                    cap=row.get("mem_max") if table == "collectors" else info.get("repair_cap"))
    if "op" not in got and got.get("gave_up"):
        info.update(wait=got, gave_up=got["gave_up"])
        if got.get("short") or got.get("light"):
            nxt, slot = next_slot(slot, every_s, db.now(), db.now())
        else:
            nxt = slot = db.now() + every_s
        db.update(table, "id", row["id"], {"next_at": nxt, "slot_at": slot})
        ram.tell_gave_up(b, kind, row["name"], got, nxt)
        events.state(b["id"], "data" if table == "collectors" else "monitors")
        return -3, f"not run: {got['gave_up']}"
    if "op" not in got:
        info["wait"] = got
        db.update(table, "id", row["id"], {"next_at": db.now() + float(got.get("retry_after") or 60)})
        events.state(b["id"], "data" if table == "collectors" else "monitors")
        return -3, f"waiting for memory: {got.get('too_big') or got.get('why')}"
    op = got["op"]
    timeout = int(row.get("timeout_s") or 900)
    t0, started = time.time(), db.now()
    res: dict = {}
    rid = None
    try:
        rid = scheduler_run(b["id"])
        events.emit("command", f"[{kind} {row['name']}] {cmd}", run_id=rid, business_id=b["id"])
        args = cmd if table == "collectors" else f"{shlex.quote(sys.executable)} {cmd}" if cmd.endswith(".py") else cmd
        env = {**_env(b), "HCB_SCRIPT": f"{table}:{row['name']}"}
        res = ram.run_process(op, args, shell=True, cwd=b["folder"], env=env, timeout=timeout)
        code, out = res["code"], res["out"]
        if res["timed_out"]:
            code, out = -1, f"timed out after {timeout}s\n{out[-2000:]}"
    except Exception as e:
        code, out = -1, f"{type(e).__name__}: {e}" if not isinstance(e, OSError) else str(e)
    end = ram.finish(op, code, maxrss=res.get("maxrss", 0), outcome="timeout" if res.get("timed_out") else None)
    info["end"] = end
    if end["outcome"] in ram.STOPPED:
        out = f"{out}\n[stopped by the app: {end['reason']}]".strip()
    again = ram.kill_retry_at(op, end)
    if again:
        out = f"{out}\n[{end['reason']}; it runs again in {int(ram.KILL_RETRY_S)} s]".strip()
    from . import sizing
    out = sizing.mask_cart_links(out)
    events.emit("output", out or f"(no output, exit {code})", run_id=rid, business_id=b["id"],
                data={"exit_code": code, "seconds": round(time.time() - t0, 1), "script": row["name"],
                      "memory_peak": end["peak"]})
    if op.short or op.light:
        nxt, slot = next_slot(slot, every_s, started, db.now())
    else:
        nxt = slot = db.now() + every_s
    fields = {"last_at": db.now(), "next_at": nxt, "slot_at": slot, "last_exit": code, "last_output": out[-2000:]}
    if end["outcome"] == "yielded":
        fields["next_at"] = ram.yielded_retry_at()
        fields.pop("slot_at")
    if again:
        fields["next_at"] = min(fields["next_at"], again)
    if table == "collectors":
        n = int(row.get("failures") or 0)
        from . import data_quota
        full = code != 0 and data_quota.refused_for_room(out)
        if full:
            data_quota.note_write_refused(b["id"], f"collector {row['name']}")
        short = end.get("under_reserved") and not end.get("partial")
        fields["failures"] = 0 if code == 0 else n if full or short or end["outcome"] in (
            "killed_pressure", "stopped", "yielded") else n + 1
        fields.update(ram.collector_ended(b, row, end))
        db.update(table, "id", row["id"], fields)
    else:
        with ram._monitor_lock:
            fresh = db.q1("SELECT * FROM monitors WHERE id=?", (row["id"],))
            if fresh and fresh["script"] == row["script"]:
                ram.monitor_ended(fresh, fields, end, verification=info.get("repair_incident"))
                db.update(table, "id", row["id"], fields)
        if fields.get("ram_repair"):
            try:
                ram.queue_monitor_repair(b, row["id"], db.now())
            except Exception as e:
                events.emit("error", f"memory: could not queue a monitor repair: {e}", business_id=b["id"])
    if table == "collectors":
        from . import datastream
        datastream.collector_ran(b, row, code, out, time.time() - t0)
    events.state(b["id"], "data" if table == "collectors" else "monitors")
    return code, out


def due(table: str, business_id: str) -> list[dict]:
    from . import ram
    rows = db.q(f"SELECT * FROM {table} WHERE business_id=? AND status='active' AND (next_at IS NULL OR next_at<=?)",
                (business_id, db.now()))
    woken = sorted(ram.woken(business_id, table[:-1]) - {r["name"] for r in rows})
    if woken:
        rows += db.q(f"SELECT * FROM {table} WHERE business_id=? AND status='active' AND name IN "
                     f"({','.join('?' * len(woken))})", (business_id, *woken))
    return rows
