from __future__ import annotations

import asyncio
import contextlib
import shutil
import time

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, dsh_runner, events, orchestrator, runtimes, senior, terminal

AGENT_REFUSED = ("Only the member chooses the robots' agent and its model (Settings → Agents): it decides what the "
                 "robots cost and whose account pays. {Who} may not change it.")


def _member_only(request: Request | None) -> None:
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, AGENT_REFUSED.format(Who=who[:1].upper() + who[1:]))


@contextlib.asynccontextmanager
async def _lifespan(_app):
    register_hooks()
    yield
    terminal.close_all()


router = APIRouter(lifespan=_lifespan)
router.include_router(senior.router)



def _answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") or "") != "agent_runtime" or not task.get("business_id"):
        return False
    if not answer.lower().startswith("use the hyperc robot"):
        return False
    bid = task["business_id"]
    db.merge_meta(bid, runtime="hyperc")
    events.emit("supervisor", "the member switched this business to the HyperC robot (charged in P34 credits)",
                business_id=bid)
    b = db.business(bid)
    if b and b["status"] == "needs_user":
        orchestrator.resume(bid, None)
    events.state(None, "agents")
    return True


def register_hooks() -> None:
    from . import app as _app
    if _answer_hook not in _app.ANSWER_HOOKS:
        _app.ANSWER_HOOKS.append(_answer_hook)
    senior.register_hooks()



def _rt(rid: str) -> runtimes.Runtime:
    rt = runtimes.get(rid)
    if not rt or not rt.selectable:
        raise HTTPException(404, "unknown agent")
    return rt


def _page() -> dict:
    register_hooks()
    rts = [runtimes.status(r.id) for r in runtimes.all_runtimes() if r.selectable]
    active = runtimes.setting("robot_runtime") or "hyperc"
    for r in rts:
        r["active"] = r["id"] == active
        t = terminal.open_for(r["id"])
        r["terminal"] = {"id": t.id, "purpose": t.purpose} if t else None
    names = {r["id"]: r["name"] for r in rts}
    biz = []
    for b in db.businesses():
        main = orchestrator.main_active(b["id"])
        biz.append({"id": b["id"], "name": b["name"], "status": b["status"], "stage": b["stage"],
                    "runtime": (b["meta"].get("runtime") or ""), "effective": runtimes.effective(b),
                    "running": ((main.get("runtime") or "hyperc") if main and main["status"] == "running" else None),
                    "running_title": main["title"] if main else None})
    for x in biz:
        x["effective_name"] = names.get(x["effective"], x["effective"])
    return {"runtimes": rts, "active": active, "settings": {k: runtimes.setting(k) for k in runtimes.DEFAULTS},
            "dsh_available": dsh_runner.available(), "businesses": biz, "edition": config.EDITION}


@router.get("/api/agents")
def agents_page():
    return _page()


@router.post("/api/agents/settings")
def agents_settings(body: dict = Body(...), request: Request = None):
    _member_only(request)
    changes = {}
    for k, v in body.items():
        if k not in ("hyperc_harness", "codex_model", "claude_model", "claude_version", "grok_model"):
            raise HTTPException(422, f"unknown setting {k}")
        v = str(v or "").strip()
        if k == "hyperc_harness":
            if v not in ("codex", "dsh"):
                raise HTTPException(422, "Choose Codex or DeepSeek Harness for HyperC coding.")
            if v == "dsh" and not dsh_runner.available():
                raise HTTPException(409, "DeepSeek Harness (DSH) is unavailable in this workspace.")
        elif k == "claude_version":
            if not runtimes.VERSION_RE.match(v):
                raise HTTPException(422, "Claude Code version: stable, latest or a number like 2.1.280")
        elif k == "codex_model" and config.retired_gpt_model(v):
            raise HTTPException(422, f"Choose {config.GPT_SOL_MODEL} or another available Codex model.")
        elif v and not runtimes.MODEL_RE.match(v):
            raise HTTPException(422, f"{k}: letters, digits and . _ - : / [ ] only")
        changes[k] = v or runtimes.DEFAULTS[k]
    for k, v in changes.items():
        db.set_setting(k, v)
    events.state(None, "agents")
    return _page()


def _check_choosable(rid: str) -> runtimes.Runtime:
    rt = _rt(rid)
    ok, why = rt.ready()
    if not ok and rid != "hyperc":
        raise HTTPException(409, why)
    return rt


@router.post("/api/agents/use")
def agents_use(body: dict = Body(...), request: Request = None):
    """The agent every business without its own choice runs on, from its next run (or at once, with apply_now)."""
    _member_only(request)
    rid = str(body.get("runtime") or "")
    rt = _check_choosable(rid)
    db.set_setting("robot_runtime", rid)
    db.notify(None, "info", f"Robots now run on {rt.name}" + ("" if body.get("apply_now") else " from their next run")
              + ".")
    switched = []
    if body.get("apply_now"):
        for b in db.businesses():
            if not b["meta"].get("runtime") and orchestrator.switch_runtime_now(b["id"]):
                switched.append(b["id"])
    events.state(None, "agents")
    return {**_page(), "switched": switched}


@router.post("/api/agents/business/{bid}")
def agents_business(bid: str, body: dict = Body(...), request: Request = None):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    _member_only(request)
    rid = str(body.get("runtime") or "")
    if rid:
        name = _check_choosable(rid).name
    else:
        default = runtimes.setting("robot_runtime") or "hyperc"
        rt = runtimes.get(default)
        if rt and default != "hyperc" and not rt.ready()[0]:
            raise HTTPException(409, f"The default agent ({rt.name}) is not ready: {rt.ready()[1]}")
        name = f"the default agent ({rt.name if rt else default})"
    db.merge_meta(bid, runtime=rid)
    events.emit("supervisor", f"robots of this business now run on {name}"
                + ("" if body.get("apply_now") else " (from the next run)"), business_id=bid)
    switched = orchestrator.switch_runtime_now(bid) if body.get("apply_now") else None
    events.state(bid, "business")
    events.state(None, "agents")
    return {**_page(), "switched": [bid] if switched else []}


def _busy(rid: str) -> None:
    if runtimes.runs_using(rid):
        raise HTTPException(409, "a robot run is using this agent right now — stop it first (Robots tab or console)")


@router.post("/api/agents/{rid}/install")
def agents_install(rid: str):
    rt = _rt(rid)
    if rt.install == "terminal":
        return {"terminal": "install"}
    if rt.install != "instant":
        raise HTTPException(422, "nothing to install")
    try:
        runtimes.install_instant(rid)
    except runtimes.NotReady as e:
        raise HTTPException(409, str(e))
    return _page()


@router.post("/api/agents/{rid}/reinstall")
def agents_reinstall(rid: str):
    """A fresh binary / config; the sign-in is kept."""
    rt = _rt(rid)
    _busy(rid)
    if rt.install == "terminal":
        t = terminal.open_for(rid)
        if t:
            t.close("closed: reinstalling")
        runtimes.remove_claude_binary()
        return {"terminal": "install"}
    return agents_install(rid)


@router.post("/api/agents/{rid}/apikey")
def agents_apikey(rid: str, body: dict = Body(...)):
    _rt(rid)
    try:
        runtimes.set_api_key(rid, str(body.get("key") or ""))
    except (ValueError, runtimes.NotReady) as e:
        raise HTTPException(422, str(e))
    return _page()


@router.post("/api/agents/{rid}/logout")
def agents_logout(rid: str):
    _rt(rid)
    try:
        runtimes.logout(rid)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return _page()


@router.delete("/api/agents/{rid}")
def agents_delete(rid: str):
    if _rt(rid).install == "":
        raise HTTPException(422, "the HyperC robot is part of the app and cannot be deleted")
    _busy(rid)
    t = terminal.open_for(rid)
    if t:
        t.close("closed: the agent was deleted")
    try:
        runtimes.delete(rid)
    except runtimes.NotReady as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return _page()



def _term(tid: str) -> terminal.Session:
    s = terminal.get(tid)
    if not s:
        raise HTTPException(404, "this terminal is closed")
    return s


@router.post("/api/agents/{rid}/terminal")
def terminal_open(rid: str, body: dict = Body(default={})):
    _rt(rid)
    purpose = str((body or {}).get("purpose") or "")
    try:
        cmd = runtimes.terminal_command(rid, purpose)
    except runtimes.NotReady as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    try:
        s = terminal.open_session(cmd, (body or {}).get("cols", 100), (body or {}).get("rows", 30))
    except (terminal.Busy, OSError) as e:
        if cmd.purpose == "test":
            shutil.rmtree(cmd.cwd, ignore_errors=True)
        if isinstance(e, terminal.Busy):
            raise HTTPException(429, str(e))
        raise HTTPException(500, f"could not start the terminal: {e}")
    events.state(None, "agents")
    return {"id": s.id, "title": cmd.title, "help": cmd.help, "runtime": rid, "purpose": purpose}


@router.get("/api/terminal/{tid}/read")
async def terminal_read(tid: str, after: int = 0, wait: float = 20):
    """Long-poll: answers as soon as there is output after `after` (or the program ended)."""
    s = _term(tid)
    end = time.monotonic() + max(0.0, min(float(wait), 25.0))
    while True:
        out = s.read(after)
        if out["data"] or not out["alive"] or out["next"] < after or time.monotonic() >= end:
            return out
        await asyncio.sleep(0.1)


@router.post("/api/terminal/{tid}/input")
def terminal_input(tid: str, body: dict = Body(...)):
    s = _term(tid)
    data = body.get("data")
    if not isinstance(data, str) or len(data) > 16384:
        raise HTTPException(422, "data: text of at most 16,384 characters")
    try:
        s.write(data)
    except terminal.Closed as e:
        raise HTTPException(409, str(e))
    except TimeoutError as e:
        raise HTTPException(503, str(e))
    return {"ok": True}


@router.post("/api/terminal/{tid}/resize")
def terminal_resize(tid: str, body: dict = Body(...)):
    _term(tid).resize(body.get("cols"), body.get("rows"))
    return {"ok": True}


@router.delete("/api/terminal/{tid}")
def terminal_close(tid: str):
    s = _term(tid)
    s.close("closed")
    events.state(None, "agents")
    return {"ok": True}
