from __future__ import annotations

import math
import os
import pathlib
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from . import (businesses, caller, config, datastream, db, events, markets, orchestrator, prompts, scheduler_scripts,
               secretscan)

router = APIRouter()
ROOT_RE = re.compile(r"^/s/([A-Za-z0-9_-]{16,128})/app$")


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def links(request: Request) -> dict:
    """Where the caller reaches this app."""
    m = ROOT_RE.match(request.scope.get("root_path") or "")
    if m:
        ws = f"{config.PUBLIC_BASE_URL}/s/{m.group(1)}/"
        return {"mode": "workspace", "workspace_url": ws, "app_url": ws + "app/",
                "console_url": f"{config.PUBLIC_BASE_URL}/app/"}
    return {"mode": "local", "workspace_url": None, "app_url": f"http://127.0.0.1:{request.url.port or config.PORT}/",
            "console_url": None}


def _markdown(text: str) -> Response:
    return Response(text, media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-store"})


@router.get("/api/businesses/{bid}/connect")
def connect_info(bid: str, request: Request):
    b = _biz(bid)
    folder = pathlib.Path(b["folder"])
    if not (folder / "CONNECT_AGENT.md").exists():
        businesses.refresh_agent_files(b)
    u = links(request)
    guide = u["app_url"] + f"api/businesses/{bid}/agent-guide"
    desc = businesses.summary(b)
    prompt = prompts.connect_prompt(workspace_url=u["workspace_url"], app_url=u["app_url"], folder=str(folder),
                                    name=b["name"], description=desc, guide_url=guide,
                                    study=prompts.p34_study(prompts.p34_local_docs()))
    files = {f: (folder / f).exists() for f in ("AGENTS.md", "CLAUDE.md", "CONNECT_AGENT.md")}
    files.update({r: len(list((folder / r).glob("*/SKILL.md"))) for r in businesses.SKILL_ROOTS})
    return {**u, "agent_guide_url": guide, "global_guide_url": u["app_url"] + "agent.md", "folder": str(folder),
            "folder_name": folder.name, "name": b["name"], "project_description": desc, "prompt": prompt,
            "variants": prompts.connect_variants(prompt, local=u["mode"] == "local", folder=str(folder)),
            "edition": config.EDITION, "files": files, "chat": _chat_card(request)}


def _chat_card(request: Request | None) -> dict:
    try:
        from . import app_access, bizchat
        if app_access.viewer(request)["guest"]:
            return {"available": False, "line": "", "button": ""}
        ok, _why = bizchat.available()
        return {"available": bool(ok), "line": bizchat.WORDS["connect_line"], "button": bizchat.WORDS["connect_button"]}
    except Exception:
        return {"available": False, "line": "", "button": ""}


def _live(b: dict) -> list[str]:
    """The business's state right now, for the served guide (the folder copy would go stale)."""
    from . import execution
    bid = b["id"]

    def open_tasks(kind: str) -> int:
        return db.q1("SELECT COUNT(*) n FROM tasks WHERE business_id=? AND list=? AND status='open'", (bid, kind))["n"]

    stage = prompts.STAGE_TITLES.get(b["stage"], b["stage"])
    pos = prompts.STAGES.index(b["stage"]) + 1 if b["stage"] in prompts.STAGES else "?"
    runs = orchestrator.active_runs(bid)
    f = orchestrator.latest_fit(bid)
    cols = db.q("SELECT status FROM collectors WHERE business_id=?", (bid,))
    try:
        from . import applicability
        applic = (applicability.lane(b) or {}).get("label")
    except Exception:
        applic = None
    try:
        from . import instrument
        s = instrument.summary(b) or {}
        inst = (f"Instrument: **{s['title']}** (`{s['shortname']}`; route `{s['route']}`)"
                + (" — not supported by HyperC's models yet: the member decides" if s.get("violation") else "")
                + (" — the market is being rebuilt for it" if s.get("change") else "")
                if s.get("route") else "Instrument: none recorded yet (`GET businesses/<id>/instrument`)")
    except Exception:
        inst = None
    return [
        f"Stage **{stage}** ({pos} of {len(prompts.STAGES)}) · status **{b['status']}**"
        + (f" — {b['status_reason']}" if b.get("status_reason") else ""),
        "Robots: " + ("; ".join(f"“{r['title']}” ({r['status']}, run `{r['id']}`)" for r in runs) if runs else
                      "idle" if b.get("started") else "not started yet — the member starts the robot"),
        f"Open questions for the member: {open_tasks('question')} · open checklist items: {open_tasks('checklist')}",
        "Last P34 fit: " + (f"`{f['id']}` {f['status']}" + (f" ({f['error_code']})" if f.get("error_code") else "")
                            if f else "none yet"),
        f"Collectors: {len(cols)} ({sum(c['status'] == 'active' for c in cols)} active)",
        *([applic] if applic else []),
        *([inst] if inst else []),
        "Autopilot: " + ("ON — the robot may commit trades through the market" if b["autopilot"]
                         else "OFF — the member places every trade"),
        execution.WORDS["guide_on" if b.get("autopilot_exit") else "guide_off"],
        "As of " + time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
    ]


@router.get("/api/businesses/{bid}/agent-guide")
def agent_guide(bid: str, request: Request):
    b = _biz(bid)
    app = links(request)["app_url"].rstrip("/")
    return _markdown(prompts.connect_agent_md(b, markets.get(b["market_id"]), businesses.summary(b), app=app,
                                              port=config.PORT, public_base=config.PUBLIC_BASE_URL, live=_live(b)))


@router.get("/agent.md")
def global_guide(request: Request):
    app = links(request)["app_url"].rstrip("/")
    rows = [{"id": b["id"], "name": b["name"], "market": (markets.get(b["market_id"]) or {}).get("name", b["market_id"]),
             "stage": prompts.STAGE_TITLES.get(b["stage"], b["stage"]), "status": b["status"], "folder": b["folder"]}
            for b in db.businesses()]
    return _markdown(prompts.global_agent_md(app, rows, config.PORT, config.PUBLIC_BASE_URL))


@router.get("/applicability.md")
def applicability_md():
    text = prompts.applicability_skill_text()
    note = (f"<!-- {prompts.GENERATED}: the robots' skill `{prompts.APPLICABILITY_SKILL}`. The robot records the "
            "checks with its own tool, `hcb`; the member's agent reads them through the app's API (`GET "
            "$APP/api/businesses/<id>/applicability`) and never runs `hcb`. -->\n")
    m = re.match(r"---\n.*?\n---\n", text, re.S)
    return _markdown(text[:m.end()] + note + text[m.end():] if m else note + text)



NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
EVERY_MIN, EVERY_MAX = 5.0, 43_200.0
TIMEOUT_MIN, TIMEOUT_MAX = 10, 21_600
SCRIPT_EXT = (".py", ".sh", ".bash", ".js", ".mjs", ".ts", ".rb", ".pl", ".r", ".jl")
COLS = ("id", "name", "command", "every_minutes", "timeout_s", "status", "next_at", "last_at", "last_exit",
        "failures", "created_at")


def _command_errors(folder: pathlib.Path, cmd: str) -> list[str]:
    """A collector runs as one shell line inside the business folder: the scripts it names must be there."""
    if not cmd:
        return ["command is required: one shell line, e.g. \"$HCB_PYTHON collectors/prices.py\""]
    errs = []
    if len(cmd) > 2000:
        errs.append("command: at most 2,000 characters — put the logic in a script in collectors/")
    if any(c in cmd for c in "\n\r\x00"):
        errs.append("command: one line only — put several steps in a script in collectors/")
    if re.search(r"(^|[;&|(]\s*)cd\s+(/|~|\.\.)", cmd):
        errs.append("command: do not cd out of the business folder — collectors run inside it")
    root = folder.resolve()
    for tok in re.split(r"[\s'\"=;&|()<>]+", cmd):
        if not tok.lower().endswith(SCRIPT_EXT) or "://" in tok or "$" in tok or tok.startswith("-"):
            continue
        p = pathlib.Path(os.path.expanduser(tok))
        p = (p if p.is_absolute() else folder / p).resolve()
        if p != root and root not in p.parents:
            errs.append(f"command: {tok} is outside the business folder — collectors run inside it; "
                        "put the script in collectors/")
        elif not p.is_file():
            errs.append(f"command: {tok} does not exist in the business folder — write the script first "
                        "(into collectors/), then register it")
    return errs


def _seconds(v) -> int | None:
    try:
        x = float(v) if not isinstance(v, bool) else math.nan
    except (TypeError, ValueError):
        return None
    return int(x) if math.isfinite(x) and x == int(x) and TIMEOUT_MIN <= x <= TIMEOUT_MAX else None


def _fields(b: dict, body: dict, *, create: bool) -> dict:
    allowed = {"command", "every_minutes", "timeout_s", "status"} | ({"name"} if create else set())
    errs = [f"unknown field {k!r} (allowed: {', '.join(sorted(allowed))})" for k in body if k not in allowed]
    out: dict = {}
    if create:
        out["name"] = str(body.get("name") or "").strip()
        if not NAME_RE.match(out["name"]):
            errs.append("name: lowercase letters, digits, - and _ (up to 48 characters), e.g. \"prices\"")
    if create or "command" in body:
        out["command"] = str(body.get("command") or "").strip()
        errs += _command_errors(pathlib.Path(b["folder"]), out["command"])
        if why := secretscan.refusal(out["command"], "command"):
            errs.append(why)
    if create or "every_minutes" in body:
        every = body.get("every_minutes")
        out["every_minutes"] = None if isinstance(every, bool) else scheduler_scripts.parse_every(every)
        if out["every_minutes"] is None or not EVERY_MIN <= out["every_minutes"] <= EVERY_MAX:
            errs.append(f"every_minutes: minutes from {EVERY_MIN:g} to {EVERY_MAX:,.0f}, or text such as 15m, 2h, 1d")
    if create or "timeout_s" in body:
        out["timeout_s"] = _seconds(body.get("timeout_s", 900))
        if out["timeout_s"] is None:
            errs.append(f"timeout_s: whole seconds from {TIMEOUT_MIN} to {TIMEOUT_MAX:,} (default 900)")
    if create or "status" in body:
        out["status"] = body.get("status", "active")
        if out["status"] not in ("active", "paused"):
            errs.append("status: active | paused")
    if errs:
        raise HTTPException(422, {"errors": errs})
    return out


def _collector(b: dict, cid: int) -> dict:
    c = db.q1("SELECT * FROM collectors WHERE id=? AND business_id=?", (cid, b["id"]))
    if not c:
        raise HTTPException(404, "no such collector in this business")
    return c


def _public(c: dict) -> dict:
    return {**{k: c.get(k) for k in COLS}, "last_output": (c.get("last_output") or "")[-1500:]}


def _change_text(k: str, old, new) -> str:
    if k == "every_minutes":
        return f"every {old:g} → {new:g} min"
    if k == "timeout_s":
        return f"timeout {old} → {new} s"
    if k == "status":
        return "paused" if new == "paused" else "resumed"
    return f"command → {new}"


@router.get("/api/businesses/{bid}/collectors")
def list_collectors(bid: str):
    _biz(bid)
    return [_public(c) for c in db.q("SELECT * FROM collectors WHERE business_id=? ORDER BY id", (bid,))]


@router.post("/api/businesses/{bid}/collectors")
def add_collector(bid: str, request: Request, body: dict = Body(...)):
    b = _biz(bid)
    f = _fields(b, body or {}, create=True)
    if db.q1("SELECT id FROM collectors WHERE business_id=? AND name=?", (bid, f["name"])):
        raise HTTPException(409, {"errors": [f"a collector named {f['name']!r} exists — change it with "
                                             f"PATCH businesses/{bid}/collectors/<id>, or pick another name"]})
    now = time.time()
    first = now if f["status"] == "active" else now + f["every_minutes"] * 60
    cid = db.insert("collectors", {"business_id": bid, **f, "next_at": first, "created_at": now})
    again = datastream.collects_again(b)
    when = " (paused)" if f["status"] == "paused" else f", first run {again}" if again else ", first run now"
    events.system(bid, f"collector “{f['name']}” added by {caller.label(request)} — every "
                       f"{f['every_minutes']:g} min{when}: {f['command']}")
    events.state(bid, "data")
    return _public(_collector(b, cid))


@router.patch("/api/businesses/{bid}/collectors/{cid}")
def change_collector(bid: str, cid: int, request: Request, body: dict = Body(...)):
    b = _biz(bid)
    c = _collector(b, cid)
    f = _fields(b, body or {}, create=False)
    if not f:
        raise HTTPException(422, {"errors": ["nothing to change: send every_minutes, status, command or timeout_s"]})
    now = time.time()
    if "every_minutes" in f and not (c["next_at"] is not None and c["next_at"] <= now):
        f["next_at"] = max(now, (c["last_at"] or now) + f["every_minutes"] * 60)
    if f.get("status") == "active" and c["status"] != "active":
        f["next_at"] = now
    if f.get("command", c["command"]) != c["command"]:
        f["failures"] = 0
    db.update("collectors", "id", cid, f)
    changed = [_change_text(k, c[k], v) for k, v in f.items()
               if k in ("every_minutes", "timeout_s", "status", "command") and v != c[k]]
    if changed:
        events.system(bid, f"collector “{c['name']}” changed by {caller.label(request)}: " + "; ".join(changed))
    events.state(bid, "data")
    return _public(_collector(b, cid))


@router.delete("/api/businesses/{bid}/collectors/{cid}")
def remove_collector(bid: str, cid: int, request: Request):
    b = _biz(bid)
    c = _collector(b, cid)
    db.x("DELETE FROM collectors WHERE id=?", (cid,))
    events.system(bid, f"collector “{c['name']}” removed by {caller.label(request)}: {c['command']}")
    events.state(bid, "data")
    return {"ok": True}


@router.post("/api/businesses/{bid}/collectors/{cid}")
def change_collector_post(bid: str, cid: int, request: Request, body: dict = Body(...)):
    return change_collector(bid, cid, request, body)


@router.post("/api/businesses/{bid}/collectors/{cid}/delete")
def remove_collector_post(bid: str, cid: int, request: Request):
    return remove_collector(bid, cid, request)
