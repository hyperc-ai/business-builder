"""The robots' only interface to the product: `POST /api/agent/<command>`, called by the `hcb` CLI over loopback with the agent token."""
from __future__ import annotations

import json
import os
import pathlib
import re
import secrets
import shutil
import time
from typing import Any, Callable

import httpx
from fastapi import APIRouter, HTTPException, Request

from . import (account, browser, codex_runner, config, db, events, flags, local_model, member_tasks, orchestrator,
               outbound, p34, ram, schemas, scheduler_scripts, site_limits, vault, websearch)
from .businesses import set_description, set_params, write_agents_md

router = APIRouter()
HANDLERS: dict[str, Callable[[dict, dict], Any]] = {}


def agent_token() -> str:
    p = config.AGENT_TOKEN_FILE
    if not p.exists():
        p.write_text(secrets.token_urlsafe(32))
        p.chmod(0o600)
    return p.read_text().strip()



db.register_schema("""
CREATE TABLE IF NOT EXISTS agent_scoped_tokens (
  token_sha TEXT PRIMARY KEY,
  scope TEXT NOT NULL,
  run_id TEXT,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  revoked_at REAL
);
CREATE INDEX IF NOT EXISTS agent_scoped_tokens_run ON agent_scoped_tokens(run_id);
""")
SCOPED_TTL_S = 7 * 86400
BOT_TTL_S = 86400
BOT_ROLE = "bot_codex"
CHAT_TTL_S = 86400
CHAT_ROLE = "biz_chat"
SCOPE_RE = re.compile(r"^(?:(?P<family>ugs):(?P<local>[a-z][a-z0-9-]{1,39})"
                      r"|(?P<bfamily>bot):(?P<chat>[a-z][a-z0-9_-]{1,39})"
                      r"|(?P<cfamily>chat):(?P<cchat>[a-z][a-z0-9_-]{1,39}))$")
SCOPED_COMMANDS = frozenset({"whoami", "note", "progress", "web_search", "web_fetch", "vault_list", "ugs_catalog",
                             "ugs_show", "ugs_call", "ugs_status", "ugs_start", "ugs_stop", "ugs_restart", "ugs_logs",
                             "ugs_test", "ugs_member", "done", "blocked"})
SCOPED_LOCAL = frozenset({"ugs_status", "ugs_start", "ugs_stop", "ugs_restart", "ugs_logs", "ugs_test"})
BOT_COMMANDS = frozenset({"whoami", "bot_tool", "bot_inbox"})
CHAT_COMMANDS: frozenset[str] = frozenset()
SCOPED_BY_FAMILY = {"ugs": SCOPED_COMMANDS, "bot": BOT_COMMANDS, "chat": CHAT_COMMANDS}


def _sha(tok: str) -> str:
    import hashlib
    return hashlib.sha256(tok.encode()).hexdigest()


def mint_scoped_token(scope: str, *, run_id: str | None = None, ttl_s: float = SCOPED_TTL_S) -> str:
    """A new token for `scope` (`ugs:<local_name>` | `bot:<chat id>` | `chat:<chat id>`), bound to `run_id` — the token itself (only its hash is kept)."""
    m = SCOPE_RE.match(scope or "")
    if not m:
        raise ValueError(f"unknown scope {scope!r}")
    if m.group("bfamily"):
        if not run_id:
            raise ValueError("a bot token is minted for its run only")
        ttl_s = min(float(ttl_s), BOT_TTL_S)
    if m.group("cfamily"):
        if not run_id:
            raise ValueError("a chat token is minted for its run only")
        ttl_s = min(float(ttl_s), CHAT_TTL_S)
    tok = "hcbs_" + secrets.token_urlsafe(32)
    now = time.time()
    db.insert("agent_scoped_tokens", {"token_sha": _sha(tok), "scope": scope, "run_id": run_id, "created_at": now,
                                      "expires_at": now + ttl_s})
    return tok


def bot_run(run_id: str | None, chat_id: str | None = None) -> dict | None:
    """The running bot_codex run a bot token speaks for (meta parsed), or None — a run that ended, another role, or a run whose meta names another chat than the token's."""
    if not run_id:
        return None
    r = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r or r.get("status") != "running" or r.get("role") != BOT_ROLE or r.get("business_id"):
        return None
    meta = db.jload(r.get("meta"), {}) or {}
    bot = meta.get("bot") if isinstance(meta, dict) else None
    if not isinstance(bot, dict) or (chat_id is not None and bot.get("chat_id") != chat_id):
        return None
    return {**r, "meta": meta}


def chat_run(run_id: str | None, chat_id: str | None = None) -> dict | None:
    if not run_id:
        return None
    r = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r or r.get("status") != "running" or r.get("role") != CHAT_ROLE or r.get("business_id"):
        return None
    meta = db.jload(r.get("meta"), {}) or {}
    chat = meta.get("chat") if isinstance(meta, dict) else None
    if not isinstance(chat, dict) or not chat.get("business_id") \
            or (chat_id is not None and chat.get("chat_id") != chat_id):
        return None
    return {**r, "meta": meta}


def scoped_token(tok: str | None) -> dict | None:
    if not tok or not tok.startswith("hcbs_") or len(tok) > 200:
        return None
    r = db.q1("SELECT * FROM agent_scoped_tokens WHERE token_sha=?", (_sha(tok),))
    if not r or r["revoked_at"] or float(r["expires_at"]) < time.time():
        return None
    m = SCOPE_RE.match(r["scope"])
    if not m:
        return None
    if m.group("family"):
        return {"scope": r["scope"], "family": "ugs", "local": m.group("local"), "run_id": r["run_id"]}
    if m.group("cfamily"):
        if chat_run(r["run_id"], m.group("cchat")) is None:
            return None
        return {"scope": r["scope"], "family": "chat", "chat": m.group("cchat"), "run_id": r["run_id"]}
    if bot_run(r["run_id"], m.group("chat")) is None:
        return None
    return {"scope": r["scope"], "family": "bot", "chat": m.group("chat"), "run_id": r["run_id"]}


def revoke_scoped(*, run_id: str | None = None, scope: str | None = None) -> int:
    """End the scoped tokens of a run (or of a scope) — how many."""
    if not run_id and not scope:
        return 0
    where, args = ("run_id=?", (run_id,)) if run_id else ("scope=?", (scope,))
    n = db.q1(f"SELECT COUNT(*) n FROM agent_scoped_tokens WHERE {where} AND revoked_at IS NULL", args)["n"]
    db.x(f"UPDATE agent_scoped_tokens SET revoked_at=? WHERE {where} AND revoked_at IS NULL", (time.time(), *args))
    return n


def scope_refusal(sc: dict, cmd: str, body: dict) -> str | None:
    """Why a scoped token may not run `cmd` with `body` — None when it may (its own service's commands get their `local` filled in)."""
    if sc.get("family") == "chat":
        return (f"`{cmd}` is not open to Business chat: it works through the app's HTTP API ($APP) as the member's "
                "agent, never through `hcb` — its token is only its LLM key")
    if sc.get("family") == "bot":
        if cmd not in BOT_COMMANDS:
            return (f"`{cmd}` is not open to HyperC Bot's harness: it works through the bot's own tools only — "
                    "allowed: " + ", ".join(sorted(BOT_COMMANDS)) + " (`hcb bot TOOL --json ARGS`)")
        return None
    if cmd not in SCOPED_COMMANDS:
        return (f"`{cmd}` is not open to this robot: it works on the service {sc['local']} only — allowed: "
                + ", ".join(sorted(SCOPED_COMMANDS)))
    if cmd in SCOPED_LOCAL:
        local = body.get("local")
        if local in (None, ""):
            body["local"] = sc["local"]
        elif local != sc["local"]:
            return f"this robot works on the service {sc['local']} only, not {local}"
    return None


def handler(name: str):
    def deco(fn):
        HANDLERS[name] = fn
        return fn
    return deco


class Bad(HTTPException):
    def __init__(self, errors: list[str] | str):
        errs = errors if isinstance(errors, list) else [errors]
        super().__init__(status_code=422, detail={"errors": errs})


@router.post("/api/agent/{cmd}")
async def agent_call(cmd: str, request: Request):
    sc = None
    if request.headers.get("x-hcb-token") != agent_token():
        sc = scoped_token(request.headers.get("x-hcb-token"))
        if sc is None:
            raise HTTPException(401, "bad agent token")
    fn = HANDLERS.get(cmd)
    if not fn:
        known = SCOPED_BY_FAMILY.get(sc.get("family"), SCOPED_COMMANDS) if sc else HANDLERS
        raise HTTPException(404, f"unknown command {cmd}; known: {sorted(known)}")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise Bad("the body must be a JSON object")
    if sc is not None:
        why = scope_refusal(sc, cmd, body)
        if why:
            raise HTTPException(403, {"errors": [why]})
        ctx = {"business_id": None, "run_id": sc["run_id"], "script": None, "scope": sc["scope"],
               "scope_local": sc.get("local"), "family": sc.get("family") or "ugs"}
        if ctx["family"] == "bot":
            ctx["bot_chat"] = sc.get("chat")
    else:
        ctx = {"business_id": request.headers.get("x-hcb-business") or None,
               "run_id": request.headers.get("x-hcb-run") or None}
        ctx["script"] = request.headers.get("x-hcb-script") or None
    if ctx["business_id"]:
        ctx["b"] = db.business(ctx["business_id"])
        if not ctx["b"]:
            raise HTTPException(404, "unknown business")
        if ctx["b"]["status"] == "archived":
            from . import archive
            raise HTTPException(409, {"errors": [archive.AGENT_REFUSAL]})
    from . import (applicability, autopay, bizproc_robot, data_clean, execution, investigation, item_investigations,
                   labels, maintenance, market_updates, portfolio_review, projections, risk, shadow)
    why = projections.command_refusal(cmd, body, ctx) or shadow.command_refusal(cmd, body, ctx) \
        or labels.command_refusal(cmd, body, ctx) or applicability.command_refusal(cmd, body, ctx) \
        or maintenance.command_refusal(cmd, body, ctx) or autopay.command_refusal(cmd, body, ctx) \
        or market_updates.command_refusal(cmd, body, ctx) or data_clean.command_refusal(cmd, body, ctx) \
        or investigation.command_refusal(cmd, body, ctx) or item_investigations.command_refusal(cmd, body, ctx) \
        or execution.command_refusal(cmd, body, ctx) or risk.command_refusal(cmd, body, ctx) \
        or portfolio_review.command_refusal(cmd, body, ctx) or bizproc_robot.command_refusal(cmd, body, ctx)
    if why:
        raise Bad(why)
    import anyio

    def call():
        from . import business_repair
        if refused := business_repair.command_refusal(cmd, ctx, body):
            raise Bad(refused)
        shadow.note_call(cmd, body, ctx)
        res = fn(ctx, body)
        if isinstance(res, dict) and ctx.get("run_id") and cmd not in ("notes", "done", "blocked") \
                and ctx.get("family") != "bot":
            from . import answer_router, watch
            told = watch.notice(ctx.get("business_id"), ctx["run_id"])
            if told:
                res = {**res, "notes_notice": told}
            if cmd != "answers":
                heard = answer_router.notice(ctx.get("business_id"), ctx["run_id"])
                if heard:
                    res = {**res, "answers_notice": heard}
            if cmd not in ("change_show", "change_report"):
                from . import business_change
                changed = business_change.notice(ctx.get("business_id"), ctx["run_id"])
                if changed:
                    res = {**res, "change_notice": changed}
        return res
    out = await anyio.to_thread.run_sync(call)
    if isinstance(out, dict) and ctx.get("run_id"):
        note = ram.take_notice(ctx.get("business_id"), ctx["run_id"])
        if note:
            out = {**out, "ram_notice": note}
    return out


def _b(ctx: dict) -> dict:
    if not ctx.get("b"):
        raise Bad("this command needs a business (HCB_BUSINESS is not set)")
    return ctx["b"]


def _emit(ctx: dict, kind: str, text: str, data: Any = None) -> None:
    if kind == "tool" and data is None:
        data = {"hcb": True}
    events.emit(kind, vault.redact(text), run_id=ctx.get("run_id"), business_id=ctx.get("business_id"), data=data)



def _bot_run_of(ctx: dict) -> dict:
    if ctx.get("family") != "bot":
        raise HTTPException(403, {"errors": ["only HyperC Bot's harness runs the bot's tools"]})
    run = bot_run(ctx.get("run_id"), ctx.get("bot_chat"))
    if run is None:
        raise HTTPException(401, "bad agent token")
    return run


@handler("bot_tool")
def bot_tool(ctx, body):
    run = _bot_run_of(ctx)
    name = body.get("tool")
    args = body.get("args", {})
    errs = []
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
        errs.append("tool: the name of one of the bot's tools (`hcb bot whoami` lists them)")
    if args is None:
        args = {}
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            errs.append("args: not valid JSON")
    if not errs and not isinstance(args, dict):
        errs.append("args: a JSON object of the tool's arguments")
    if errs:
        raise Bad(errs)
    from .bot import codex_tools
    return codex_tools.reply_for_run(run, name, args)


@handler("bot_inbox")
def bot_inbox(ctx, body):
    run = _bot_run_of(ctx)
    from .bot import codex_tools
    msgs = codex_tools.inbox_for_run(run)
    return {"messages": msgs, "note": codex_tools.inbox_note(run, msgs)}


@handler("whoami")
def whoami(ctx, body):
    if ctx.get("family") == "bot":
        from .bot import codex_tools
        return codex_tools.whoami_for_run(_bot_run_of(ctx))
    if ctx.get("scope"):
        return {"scope": ctx["scope"], "service": ctx.get("scope_local"), "run_id": ctx.get("run_id"),
                "commands": sorted(SCOPED_COMMANDS),
                "note": "You build one service: work only in its folder; `hcb ugs test|start|restart|logs` act on "
                        "it (`hcb ugs test METHOD /path`). Secrets reach the service only through the bindings the "
                        "member approves on the Services page."}
    caps = account.capabilities()
    b = ctx.get("b")
    out = {"capabilities": caps, "hcb_home": str(config.HOME), "run_id": ctx.get("run_id")}
    from . import safety
    out["regulated_markets"] = safety.robot_attestation()
    if b:
        out["business"] = {k: b[k] for k in ("id", "name", "market_id", "stage", "status", "folder", "autopilot",
                                               "cadence", "recommended_cadence")}
        out["business"].update(data="ON" if flags.data_on(b) else "OFF", run="ON" if flags.run_on(b) else "OFF")
        out["parameters"] = {k: b["params"].get(k, "") for k in schemas.PARAM_KEYS}
        out["autopilot"] = "ON" if b["autopilot"] else "OFF"
        from . import execution
        out["autopilot_exit"] = "ON" if b.get("autopilot_exit") else "OFF"
        try:
            out["autopilot_exit_consent"] = execution.robot_consent(b)
        except Exception as e:
            out["autopilot_exit_consent"] = f"unavailable ({type(e).__name__})"
        from . import menus as _menus
        mode = _menus.business_keep_mode(b)
        out["keep_fits_past_expiry"] = "ON" if mode != "off" else "OFF"
        out["keep_fits_mode"] = {"off": "OFF — cancelled at the expiry",
                                 "first": "FIRST — kept until its first portfolio, 10 minutes past the expiry at most",
                                 "full": "FULL — kept until P34 has nothing more to add (expensive)"}[mode]
        from . import calc_budget
        try:
            out["calc_budget"] = calc_budget.robot_view(b)
        except Exception as e:
            out["calc_budget"] = f"unavailable ({type(e).__name__})"
        from . import p34_context
        try:
            pc = p34_context.robot_view(b)
            if pc.get("shown"):
                out["p34_context"] = pc
        except Exception:
            pass
        from . import fit_window
        out["fit_data"] = fit_window.robot_view(b)
        from . import label_policy
        out["label_policy"] = label_policy.robot_view(b)
        from . import label_issues
        try:
            out["label_issues_open"] = label_issues.robot_view(b)
        except Exception as e:
            out["label_issues_open"] = f"unavailable ({type(e).__name__})"
        from . import sizing
        out["portfolio_budget"] = sizing.robot_view(b)
        from . import risk
        out["risk"] = risk.robot_brief(b)
        from . import instrument
        try:
            out["instrument"] = instrument.robot_view(b, ctx.get("run_id"))
        except Exception as e:
            out["instrument"] = f"unavailable ({type(e).__name__})"
        from . import cost_structure
        out["cost_structure"] = cost_structure.robot_line(b)
        from . import scheme
        try:
            out["scheme"] = scheme.robot_line(b)
        except Exception as e:
            out["scheme"] = f"unavailable ({type(e).__name__})"
        from . import descriptions
        try:
            out["p34_description"] = descriptions.robot_view(b)
        except Exception as e:
            out["p34_description"] = f"unavailable ({type(e).__name__})"
        from . import autopay
        try:
            out["autopilot_consent"] = autopay.robot_view(b)
        except Exception as e:
            out["autopilot_consent"] = f"unavailable ({type(e).__name__})"
        from . import senior
        try:
            line = senior.robot_line(b)
        except Exception as e:
            line = f"unavailable ({type(e).__name__})"
        if line:
            out["senior_review"] = line
    out["ram"] = ram.line(b)
    try:
        from . import resources
        out["disk"] = resources.robot_disk()
    except Exception as e:
        out["disk"] = f"unavailable ({type(e).__name__})"
    try:
        from . import cloud_browser
        out["browser"] = cloud_browser.robot_view((b or {}).get("id"))
    except Exception as e:
        out["browser"] = f"unavailable ({type(e).__name__})"
    from . import tier
    try:
        out["plan"] = tier.robot_plan(b)
    except Exception as e:
        out["plan"] = f"unavailable ({type(e).__name__})"
    return out


@handler("context")
def context(ctx, body):
    b = _b(ctx)
    out = whoami(ctx, body)
    out["open_questions"] = db.q("SELECT id, title FROM tasks WHERE business_id=? AND list='question' AND status='open'", (b["id"],))
    out["answered"] = db.q("SELECT id, title, answer FROM tasks WHERE business_id=? AND list='question' AND status='answered' "
                           "ORDER BY updated_at DESC LIMIT 20", (b["id"],))
    out["checklist"] = db.q("SELECT id, title, status, category FROM tasks WHERE business_id=? AND list='checklist'", (b["id"],))
    ds = db.q1("SELECT * FROM data_status WHERE business_id=?", (b["id"],)) or {}
    out["data_status_reported"] = db.jload(ds.get("reported"))
    out["fits"] = db.q("SELECT id, engine, status, error_code, submitted_at FROM fits WHERE business_id=? "
                       "ORDER BY submitted_at DESC LIMIT 5", (b["id"],))
    out["vault_entries"] = vault.usable_names(b["id"])
    out.update(_workflow_context(b))
    out["ram"] = ram.status(b)
    return out


def _workflow_context(b: dict) -> dict:
    from . import ledger, menus, portfolio, schedule
    out: dict[str, Any] = {}
    m = None
    try:
        m = menus.current(b["id"])
        out["menu"] = {k: m.get(k) for k in ("id", "seq", "status", "phase", "folder", "expires_at")} if m else None
    except Exception as e:
        out["menu"] = None
        out["menu_error"] = str(e)[:200]
    try:
        held = ledger.held(b)
        keys = [str(e.get("key")) for e in (m or {}).get("excluded") or [] if isinstance(e, dict)]
        keys = [k for k in dict.fromkeys(keys) if k in held]
        out["excluded"] = {"count": len(keys), "keys": keys[:20], "held_items": len(held),
                           "note": "held items stay IN the menu; `hcb trade propose` orders only the units we do not hold — POSITIONS.md says why"}
    except Exception as e:
        keys = [str(e2.get("key")) for e2 in (m or {}).get("excluded") or [] if isinstance(e2, dict)]
        out["excluded"] = {"count": len(keys), "keys": keys[:20], "held_items": None, "error": str(e)[:200]}
    try:
        marks = ",".join("?" for _ in portfolio.LIVE)
        out["portfolios_live"] = db.q(f"SELECT id, status, monitor_mode FROM trades WHERE business_id=? AND status IN "
                                      f"({marks}) ORDER BY id DESC LIMIT 20", (b["id"], *portfolio.LIVE))
    except Exception as e:
        out["portfolios_live"] = None
        out["portfolios_error"] = str(e)[:200]
    try:
        out["schedule_next"] = schedule.next_label(b)
    except Exception as e:
        out["schedule_next"] = None
        out["schedule_error"] = str(e)[:200]
    return out


@handler("note")
def note(ctx, body):
    t = (body.get("text") or "").strip()
    if not t:
        raise Bad("text is required")
    _emit(ctx, "message", t)
    return {"ok": True}


@handler("progress")
def progress(ctx, body):
    pct = body.get("pct")
    try:
        pct = max(0, min(100, float(pct)))
    except (TypeError, ValueError):
        raise Bad("pct must be a number 0..100")
    msg = (body.get("message") or "").strip()
    if ctx.get("scope"):
        _emit(ctx, "plan", f"progress {pct:.0f}% — {msg}")
        return {"ok": True}
    b = _b(ctx)
    db.merge_meta(b["id"], progress={"pct": pct, "message": msg, "at": time.time(), "stage": b["stage"]})
    _emit(ctx, "plan", f"progress {pct:.0f}% — {msg}")
    events.state(b["id"], "business")
    return {"ok": True}


@handler("status_schema")
def status_schema(ctx, body):
    return {"phases": schemas.PHASES, "source_kinds": schemas.SOURCE_KINDS, "source_states": schemas.SOURCE_STATES,
            "example": schemas.DATA_STATUS_EXAMPLE,
            "rules": ["every section is required; use 0/null when unknown",
                      "timestamps are ISO-8601 (UTC 'Z') or null", "summary is read by the member — plain English"]}


@handler("status_data")
def status_data(ctx, body):
    b = _b(ctx)
    doc = body.get("doc")
    errors = schemas.validate_data_status(doc)
    srcs = doc.get("sources") if isinstance(doc, dict) else None
    for i, s in enumerate(srcs if isinstance(srcs, list) else []):
        if isinstance(s, dict):
            _http_url(s.get("url"), f"sources[{i}].url", errors)
    if errors:
        db.x("INSERT INTO data_status(business_id, last_error) VALUES(?,?) ON CONFLICT(business_id) DO UPDATE SET "
             "last_error=excluded.last_error", (b["id"], "\n".join(errors)))
        _emit(ctx, "error", "data status rejected:\n" + "\n".join(errors[:20]))
        raise Bad(errors)
    doc["updated_at"] = doc.get("updated_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    db.x("INSERT INTO data_status(business_id, reported, reported_at, last_error) VALUES(?,?,?,NULL) "
         "ON CONFLICT(business_id) DO UPDATE SET reported=excluded.reported, reported_at=excluded.reported_at, "
         "last_error=NULL", (b["id"], db.jdump(doc), time.time()))
    if "funnel" in doc:
        db.merge_meta(b["id"], funnel=doc["funnel"])
    _emit(ctx, "tool", f"data status: {doc['phase']} — {doc['summary'][:300]}")
    events.state(b["id"], "data")
    return {"ok": True, "accepted": True}


def _minutes(every: Any) -> float:
    m = scheduler_scripts.parse_every(every)
    if not m or m <= 0:
        raise Bad(f"every: cannot parse {every!r}; use e.g. 15m, 2h, 1d")
    return max(m, 1.0)


def _mem_limit(v: Any, errs: list[str]) -> int | None:
    """A collector's `--mem`: stopped above it; at most what one operation may use on this machine."""
    try:
        mem = ram.parse_size(v)
    except ValueError as e:
        errs.append(f"mem: {e}")
        return None
    m = ram.machine()
    if mem and m and mem > m["op_max"]:
        errs.append(f"mem: at most {ram.fmt(m['op_max'])} — one operation may use at most that much of this machine's "
                    f"{ram.fmt(m['limit'])} memory limit; make the collector lighter (skills/ram.md)")
    return mem


NAME_RE = re.compile(r"^[\w.:-]{1,60}$")
NAME_RULE = "1-60 letters, digits, _ . : - (it is shown to the member and to other robots)"


@handler("collector_add")
def collector_add(ctx, body):
    b = _b(ctx)
    name, cmd = (body.get("name") or "").strip(), (body.get("cmd") or "").strip()
    errs = [e for e, bad in (("name is required", not name), ("cmd is required", not cmd),
                             (f"name: {NAME_RULE}", bool(name) and not NAME_RE.match(name))) if bad]
    mem = _mem_limit(body.get("mem"), errs)
    if errs:
        raise Bad(errs)
    every = _minutes(body.get("every"))
    db.x("INSERT INTO collectors(business_id,name,command,every_minutes,timeout_s,status,next_at,created_at,mem_max) "
         "VALUES(?,?,?,?,?,'active',?,?,?) ON CONFLICT(business_id,name) DO UPDATE SET command=excluded.command, "
         "every_minutes=excluded.every_minutes, timeout_s=excluded.timeout_s, status='active', "
         "mem_max=excluded.mem_max, next_at=MIN(COALESCE(collectors.next_at, excluded.next_at), excluded.next_at), "
         "mem_held_at=NULL",
         (b["id"], name, cmd, every, int(body.get("timeout") or 900), time.time() + every * 60, time.time(), mem))
    _emit(ctx, "tool", f"collector registered: {name} every {every:g} min — {cmd}"
          + (f" (stopped above {ram.fmt(mem)} of memory)" if mem else ""))
    events.state(b["id"], "data")
    last = ram.last_measured(ram.op_key(b["id"], "collector", name))
    peak = int(last["peak"] or 0) if last else 0
    warn = ([f"its last run used {ram.fmt(peak)}: with --mem {ram.fmt(mem)} it is stopped there again unless you made "
             f"it lighter — `hcb collector run {name}` measures it now; give --mem its peak + 30%"]
            if mem and peak > mem else [])
    return {"ok": True, "next_run_in_minutes": every, **({"warnings": warn} if warn else {}),
            "memory": f"stopped above {ram.fmt(mem)}" if mem else "stopped above what one operation may use here "
                                                                   f"({ram.line(b)})"}


@handler("collector_list")
def collector_list(ctx, body):
    b = _b(ctx)
    rows = db.q("SELECT id, name, command, every_minutes, status, last_at, last_exit, failures, mem_max, mem_peak, "
                "mem_held_at, substr(last_output, -400) AS last_output FROM collectors WHERE business_id=?", (b["id"],))
    mem = ram.collector_memory(b, rows)
    from . import datastream
    vol = datastream.collector_volume(b["id"], rows)
    return [{**{k: r[k] for k in ("name", "command", "every_minutes", "status", "last_at", "last_exit", "failures",
                                   "last_output")},
             "memory": (mem.get(r["id"]) or {}).get("text"), "memory_detail": (mem.get(r["id"]) or {}).get("tip"),
             "rows_added": vol[r["id"]]["label"], "rows_added_detail": vol[r["id"]]["tip"]}
            for r in rows]


@handler("collector_remove")
def collector_remove(ctx, body):
    db.x("DELETE FROM collectors WHERE business_id=? AND name=?", (_b(ctx)["id"], body.get("name")))
    events.state(ctx["business_id"], "data")
    return {"ok": True}


@handler("collector_run")
def collector_run(ctx, body):
    b = _b(ctx)
    row = db.q1("SELECT * FROM collectors WHERE business_id=? AND name=?", (b["id"], body.get("name")))
    if not row:
        raise Bad("no such collector")
    from . import data_quota
    full = data_quota.collector_refusal()
    if full:
        raise Bad(full)
    info: dict = {}
    code, out = scheduler_scripts.run_script(b, "collectors", row, info)
    if code == -3 and info.get("gave_up"):
        return {"exit": None, "gave_up": info["gave_up"]}
    if code == -3:
        w = info.get("wait") or {}
        return {"exit": None, "waiting": True, "retry_after": w.get("retry_after") or 30,
                "why": w.get("too_big") or w.get("why")}
    end = info.get("end") or {}
    from . import datastream
    added = datastream.rows_reported(out)
    return {"exit": code, "output": out[-3000:], "memory": end.get("said"),
            "rows_added": added if added is not None else "not reported — " + datastream.ROWS_HOW,
            **({"advice": end["advice"]} if end.get("advice") else {})}


@handler("ram_status")
def ram_status(ctx, body):
    return ram.status(ctx.get("b"))


@handler("ram_acquire")
def ram_acquire(ctx, body):
    b = ctx.get("b")
    name = str(body.get("name") or "").strip()
    errs = [] if NAME_RE.match(name) else [
        "name: 1-60 letters, digits, _ . : - — the same name every time you run the same work (its history)"]
    sizes = {}
    for k in ("expect", "max", "min"):
        try:
            sizes[k] = ram.parse_size(body.get(k))
        except ValueError as e:
            errs.append(f"{k}: {e}")
    if sizes.get("min") and sizes.get("expect") and sizes["min"] > sizes["expect"]:
        errs.append("min: at most --expect")
    if errs:
        raise Bad(errs)
    got = ram.lease(business_id=b["id"] if b else None, kind="robot", name=name,
                    command=str(body.get("cmd") or "")[:1000], expect=sizes["expect"], cap=sizes["max"],
                    min_need=sizes["min"], note=str(body.get("note") or "")[:500], run_id=ctx.get("run_id"),
                    ticket=body.get("ticket"), parent=str(body.get("parent") or "") or None)
    if "too_big" in got:
        return {"granted": False, "too_big": True, "why": got["too_big"]}
    if got.get("gave_up"):
        _emit(ctx, "tool", f"memory: {got['gave_up']}")
        return {"granted": False, "gave_up": True, "why": got["gave_up"]}
    if "op" not in got:
        return {"granted": False, **{k: got[k] for k in ("ticket", "retry_after", "why", "position")},
                "needs": ram.fmt(got["need"]), "free": ram.fmt(got["free"]),
                **({"host_wait": True} if got.get("host_wait") else {})}
    op = got["op"]
    said = ((f"may use {ram.fmt(op.need)}" + (f" ({op.raised})" if op.raised else "")
             + (" — less than it asked: fit in HCB_RAM_MB (smaller chunks; a sample only for analysis, "
                "never the P34 tables)" if op.partial else "")
             + (f"; stopped above {ram.fmt(op.cap)}" if op.cap else "")
             + (f"; {ram.fmt(op.host_mb)} of it borrowed from the shared host — it may ask for it back"
                if op.host_lease else "")) if op.need else "starts (memory is not measured here)")
    _emit(ctx, "tool", f"memory: {ram.label(op, b['id'] if b else None)} {said}")
    leased = bool(op.host_lease)
    return {"granted": True, "said": said, "lease": {"id": op.id, "grant_mb": int(op.need / ram.MB),
                                                     "cap_mb": int(op.cap / ram.MB), "partial": op.partial,
                                                     "cgroup_path": str(op.cgroup_path) if op.cgroup_path else None,
                                                     "tmpdir": ram.scratch_dir(b["id"]) if b else None,
                                                     "host_mb": int(op.host_mb / ram.MB) if leased else 0,
                                                     "oom_adj": (ram.burst_adj() if leased and ram.host_enforcing()
                                                                 else None),
                                                     "yield_grace_s": ram._yield_grace() if leased else ram.KILL_GRACE}}


@handler("ram_attach")
def ram_attach(ctx, body):
    op = ram.get(body.get("lease"))
    if not op:
        raise Bad("no such lease: it ended (the app may have restarted) — run the command again with `hcb ram run`")
    _own_lease(ctx, op.business_id, op.run_id)
    try:
        pid, wrapper = int(body.get("pid") or 0), int(body.get("wrapper_pid") or 0)
    except (TypeError, ValueError):
        raise Bad("pid: a process id")
    if pid and pid != os.getpid() and not ram._alive(pid):
        return {"ok": False, "gone": True}
    if not ram.owns(pid, op.id):
        raise Bad("pid: not a process `hcb ram run` started for this lease")
    ram.started(op, pid, wrapper_pid=wrapper or None)
    if op.killed:
        return {"ok": False, "stop": op.reason}
    return {"ok": True}


def _own_lease(ctx: dict, business_id: str | None, run_id: str | None) -> None:
    if (business_id or None) != (ctx.get("business_id") or None) or (run_id and ctx.get("run_id")
                                                                       and run_id != ctx["run_id"]):
        raise Bad("this lease belongs to another business or run")


@handler("ram_release")
def ram_release(ctx, body):
    op = ram.get(body.get("lease"))
    if not op:
        return {"said": "its memory was given back already", "outcome": "unknown"}
    _own_lease(ctx, op.business_id, op.run_id)
    try:
        code = int(body["exit"]) if body.get("exit") is not None else None
        maxrss = int(body.get("maxrss") or 0)
    except (TypeError, ValueError):
        raise Bad("exit, maxrss: integers")
    end = ram.finish(op, code, maxrss=maxrss)
    _emit(ctx, "tool", f"memory: {end['said']}")
    again = {"retry_after": round(ram.yielded_retry_at() - time.time(), 1)} if end["outcome"] == "yielded" else {}
    return {"said": end["said"], "advice": end["advice"], "outcome": end["outcome"],
            "peak_mb": int(end["peak"] / ram.MB), **again}


@handler("ram_cancel")
def ram_cancel(ctx, body):
    w = next((x for x in ram.waiting() if x["ticket"] == body.get("ticket")), None)
    if w:
        _own_lease(ctx, w["business_id"], w.get("run_id"))
        ram.cancel(w["ticket"])
    return {"ok": True}


@handler("monitor_add")
def monitor_add(ctx, body):
    b = _b(ctx)
    name = (body.get("name") or "").strip()
    kind = body.get("kind") or "custom"
    script, prompt = body.get("script"), body.get("prompt")
    errs = []
    if not name:
        errs.append("name is required")
    elif not NAME_RE.match(name):
        errs.append(f"name: {NAME_RULE}")
    if kind not in ("trade_status", "data", "labels", "custom"):
        errs.append("kind: trade_status | data | labels | custom (labels: a script that rebuilds the history's outcomes "
                    "from new evidence — skills/data-build.md)")
    if bool(script) == bool(prompt):
        errs.append("give exactly one of --script (deterministic, preferred) or --prompt (a robot subtask)")
    if script and not (pathlib.Path(b["folder"]) / script.split()[0]).exists():
        errs.append(f"script {script.split()[0]} does not exist in the business folder")
    if errs:
        raise Bad(errs)
    every = _minutes(body.get("every"))
    db.x("INSERT INTO monitors(business_id,name,kind,every_minutes,script,prompt,status,next_at,created_at) "
         "VALUES(?,?,?,?,?,?,'active',?,?) ON CONFLICT(business_id,name) DO UPDATE SET kind=excluded.kind, "
         "every_minutes=excluded.every_minutes, script=excluded.script, prompt=excluded.prompt, status='active'",
         (b["id"], name, kind, every, script, prompt, time.time() + 60, time.time()))
    _emit(ctx, "tool", f"monitor registered: {name} ({kind}) every {every:g} min")
    events.state(b["id"], "monitors")
    return {"ok": True}


def _monitor_repair(run: dict) -> dict:
    repair = (db.jload(run.get("meta"), {}) or {}).get("ram_repair")
    return repair if run.get("role") == "data_monitor" and isinstance(repair, dict) else {}


@handler("monitor_verify")
def monitor_verify(ctx, body):
    """Only the assigned repair may exercise its own active data monitor under the original budget."""
    b = _b(ctx)
    run = db.q1("SELECT role,meta FROM runs WHERE id=? AND business_id=? AND status='running'",
                (ctx.get("run_id"), b["id"])) or {}
    repair = _monitor_repair(run)
    row = db.q1("SELECT * FROM monitors WHERE id=? AND business_id=? AND name=? AND status='active'",
                (repair.get("monitor"), b["id"], body.get("name")))
    issue = ram.monitor_incident(row) if row else None
    if not issue or issue["incident"] != repair.get("incident") or row["kind"] not in ("data", "labels"):
        raise Bad("only the assigned robot can verify an active data or labels monitor with an open memory repair")
    from . import data_quota, flags
    if not flags.run_on(b):
        raise Bad("the business is not running")
    if full := data_quota.collector_refusal():
        raise Bad(full)
    info = {"repair_cap": min(issue["caps"]), "repair_incident": issue["incident"]}
    code, out = scheduler_scripts.run_script(b, "monitors", row, info)
    if code == -2 and out == "already running":
        return {"exit": None, "waiting": True, "retry_after": 15, "why": "the monitor is already running"}
    if code == -3 and not info.get("gave_up"):
        wait = info.get("wait") or {}
        return {"exit": None, "waiting": True, "retry_after": wait.get("retry_after") or 30,
                "why": wait.get("too_big") or wait.get("why")}
    end = info.get("end") or {}
    return {"exit": code, "output": out[-3000:], "memory": end.get("said"), "seconds": end.get("seconds"),
            "peak_bytes": end.get("peak"), "operation": end.get("id")}


@handler("monitor_list")
def monitor_list(ctx, body):
    return db.q("SELECT name, kind, every_minutes, script, prompt, status, last_at, last_exit FROM monitors "
                "WHERE business_id=?", (_b(ctx)["id"],))


@handler("monitor_remove")
def monitor_remove(ctx, body):
    db.x("DELETE FROM monitors WHERE business_id=? AND name=?", (_b(ctx)["id"], body.get("name")))
    events.state(ctx["business_id"], "monitors")
    return {"ok": True}


_HTTP_URL = re.compile(r"^https?://\S", re.I)
_TASK_URL = re.compile(r"^((?i:https?://)\S|(?i:mailto:)\S|#/[A-Za-z0-9_\-/?=&.%]*$)")


def _http_url(value: Any, where: str, errs: list[str]) -> None:
    if value not in (None, "") and not (isinstance(value, str) and _HTTP_URL.match(value.strip())):
        errs.append(f"{where}: must be an http(s):// URL, got {str(value)[:80]!r}")


def _links(raw: Any, errs: list[str]) -> list[dict]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        errs.append("links: expected a list of URLs or {title, url} objects")
        return []
    out = []
    for i, l in enumerate(raw):
        if isinstance(l, str):
            l = {"title": l, "url": l}
        url = str(l.get("url") or "").strip() if isinstance(l, dict) else ""
        if not _TASK_URL.match(url):
            errs.append(f"links[{i}].url: must be an http(s):// URL (or mailto:, or an in-app #/ page), got {url[:80]!r}")
            continue
        out.append({"title": str(l.get("title") or url)[:120], "url": url[:2000]})
    return out


def _checklist_ref(b: dict, body: dict, errs: list[str]) -> str:
    from . import menus, portfolio, portfolio_review
    mref, pref = body.get("menu"), body.get("portfolio")
    if mref in (None, "") and pref in (None, ""):
        return ""
    if mref not in (None, "") and pref not in (None, ""):
        errs.append("give --menu or --portfolio, not both")
        return ""
    if mref not in (None, ""):
        raw = str(mref).strip().lstrip("#") if not isinstance(mref, (bool, dict, list)) else ""
        m = db.q1("SELECT id, seq, status FROM menus WHERE business_id=? AND (id=? OR seq=?)",
                  (b["id"], raw, int(raw) if raw.isdigit() and len(raw) < 10 else -1)) if raw else None
        if not m:
            errs.append(f"menu: no menu {mref} in this business (`hcb menu show`)")
            return ""
        if m["status"] not in menus.OPEN:
            errs.append(f"menu: menu #{m['seq']} is closed ({menus.STATUS_WORDS.get(m['status'], m['status'])}) — its "
                        "items were put away when it closed: add this one without --menu, or about its portfolio "
                        "(--portfolio N)")
            return ""
        if portfolio_review.held_menu(b, m["id"]):
            errs.append(portfolio_review.WORDS["checklist_held"].format(seq=m["seq"]))
            return ""
        return f"menu:{m['id']}"
    tid = _int(pref)
    t = db.q1("SELECT id, status, meta FROM trades WHERE id=? AND business_id=?", (tid, b["id"])) \
        if tid is not None else None
    if not t:
        errs.append(f"portfolio: no portfolio #{pref} in this business (`hcb trade list`)")
        return ""
    if t["status"] in (*portfolio.DONE, "expired"):
        errs.append(f"portfolio: portfolio #{t['id']} has ended ({portfolio.SHORT.get(t['status'], t['status'])}) — its "
                    "items were put away then, and one about it now would never be: a step left after its end (a "
                    "payout to request) is the business's own — add it without --portfolio, and mark it done "
                    "(`hcb checklist done ID`) once it is")
        return ""
    why = portfolio_review.checklist_refusal(t) if t["status"] in portfolio.READY else None
    if why:
        errs.append(why)
        return ""
    return f"portfolio:{t['id']}"


REPLACED_WORDS = {
    "same": "(replaced by #{tid}, written again for the trade waiting now)",
    "numbers": "(replaced by #{tid}, the same item written for a later menu)",
    "step": "(replaced by #{tid}, the same step written again: “{title}”)",
}


@handler("checklist_add")
def checklist_add(ctx, body):
    from . import checklist_tidy
    b = _b(ctx)
    title = (body.get("title") or "").strip()
    errs = [] if title else ["title is required"]
    errs += schemas.task_text_errors("title", title, "body", str(body.get("body") or ""))
    links = _links(body.get("links"), errs)
    ref = _checklist_ref(b, body, errs)
    if errs:
        raise Bad(errs)
    category = body.get("category") or "other"
    dup = db.q1("SELECT id, title, category, ref, vault_name, created_at FROM tasks WHERE business_id=? AND "
                "list='checklist' AND title=? AND status='open' AND (?='' OR COALESCE(ref,'') IN ('', ?)) "
                "ORDER BY id DESC LIMIT 1", (b["id"], title, ref, ref))
    stale = orchestrator.stale_item(b["id"], dup) if dup else ""
    if dup and not stale:
        if ref and not dup["ref"] and codex_runner.claim(
                "UPDATE tasks SET ref=?, updated_at=? WHERE id=? AND status='open' AND COALESCE(ref,'')=''",
                (ref, time.time(), dup["id"])):
            _emit(ctx, "tool", f"checklist #{dup['id']} now belongs to {_ref_label(ref)}")
            events.state(b["id"], "checklist")
            return {"ok": True, "id": dup["id"], "duplicate": True, "ref": ref,
                    "note": f"Checklist item #{dup['id']} had this title: it now belongs to {_ref_label(ref)} and is "
                            "put away when that ends."}
        return {"ok": True, "id": dup["id"], "duplicate": True}
    writers = ",".join("?" * len(checklist_tidy.ROBOT_WRITERS))
    rows = db.q("SELECT id, title, category, ref, vault_name, created_at, created_by FROM tasks WHERE business_id=? "
                "AND list='checklist' AND status='open' AND title!=? AND COALESCE(ref,'')='' AND "
                f"COALESCE(vault_name,'')='' AND created_by IN ({writers}) ORDER BY id",
                (b["id"], title, *checklist_tidy.ROBOT_WRITERS))
    replaced: list[tuple[int, str]] = [(dup["id"], "same")] if stale else []
    key = checklist_tidy.title_key(title)
    if any(checklist_tidy.title_key(r["title"]) == key for r in rows):
        times, ready = orchestrator.menu_times(b["id"]), orchestrator.ready_portfolios(b["id"])
        replaced += [(r["id"], "numbers") for r in rows if checklist_tidy.title_key(r["title"]) == key
                     and not checklist_tidy.money_back(r["title"])
                     and orchestrator.menu_bound(r) and times["first"] is not None
                     and orchestrator.item_menu(r["created_at"], ready, times) in orchestrator.STALE_ITEM]
    if category == "registration":
        replaced += [(r["id"], "step") for r in rows if r["category"] == "registration"
                     and checklist_tidy.same_step(r["title"], title) and r["id"] not in {i for i, _ in replaced}]
    tid = db.insert("tasks", {"business_id": b["id"], "list": "checklist", "title": title, "body": body.get("body") or "",
                              "links": db.jdump(links), "owner": body.get("owner") or "user",
                              "category": category, "status": "open", "created_by": "agent", "ref": ref,
                              "run_id": ctx.get("run_id"), "created_at": time.time(), "updated_at": time.time()})
    _emit(ctx, "tool", f"checklist +{tid}: {title}" + (f" ({_ref_label(ref)})" if ref else ""))
    from . import sizing
    sizing.after_checklist_add(b, ctx.get("run_id"))
    gone = []
    for old, why in replaced:
        if codex_runner.claim("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE "
                              "id=? AND status='open'",
                              (REPLACED_WORDS[why].format(tid=tid, title=title[:120]), time.time(), old)):
            gone.append((old, why))
            _emit(ctx, "tool", f"checklist #{old} put away: #{tid} " +
                  {"same": "is this menu's item with the same title",
                   "numbers": "is the same item for a later menu",
                   "step": "states the same step"}[why])
    events.state(b["id"], "checklist")
    out: dict[str, Any] = {"ok": True, "id": tid, **({"ref": ref} if ref else {})}
    if not gone:
        return out
    out["replaced"] = gone[0][0] if gone[0][1] == "same" else gone[-1][0]
    if len(gone) > 1:
        out["replaced_all"] = [i for i, _ in gone]
    notes = []
    if any(w == "same" for _, w in gone):
        notes.append(f"Checklist item #{dup['id']} had the same title but was written for an earlier menu: it is put "
                     f"away, and #{tid} is this menu's item.")
    if (nums := [f"#{i}" for i, w in gone if w == "numbers"]):
        many = len(nums) > 1
        notes.append(f"Checklist item{'s' if many else ''} {', '.join(nums)} had this title with other numbers and "
                     f"{'were' if many else 'was'} written for an earlier menu: put away, #{tid} replaces "
                     f"{'them' if many else 'it'}. If {'one of them' if many else 'it'} still needs doing (an "
                     "earlier cart not paid yet), say so in this item.")
    if (steps := [f"#{i}" for i, w in gone if w == "step"]):
        notes.append(f"Registration item{'s' if len(steps) > 1 else ''} {', '.join(steps)} stated the same step: "
                     f"put away, #{tid} replaces {'them' if len(steps) > 1 else 'it'}.")
    out["note"] = " ".join(notes)
    return out


@handler("checklist_done")
def checklist_done(ctx, body):
    b = _b(ctx)
    if db.q1("SELECT 1 FROM tasks WHERE id=? AND business_id=? AND list='question'", (body.get("id"), b["id"])):
        raise Bad(f"#{body.get('id')} is a question, not a checklist item — the member answers it or puts it away")
    if member_tasks.kind(db.q1("SELECT * FROM tasks WHERE id=? AND business_id=?", (body.get("id"), b["id"]))):
        raise Bad(f"#{body.get('id')} waits for the member: the app closes it when the member has done it")
    db.x("UPDATE tasks SET status='done', updated_at=? WHERE id=? AND business_id=? AND list='checklist'",
         (time.time(), body.get("id"), b["id"]))
    events.state(ctx["business_id"], "checklist", task_id=body.get("id") if type(body.get("id")) is int else None,
                 completed_by="robot")
    return {"ok": True}


@handler("checklist_list")
def checklist_list(ctx, body):
    return db.q("SELECT id, title, status, category, owner FROM tasks WHERE business_id=? AND list='checklist'", (_b(ctx)["id"],))


MONITORING_ROLES = ("portfolio_monitor", "positions", "trade_monitor", "monitor")


def _run_row(ctx: dict, b: dict) -> dict | None:
    rid = ctx.get("run_id")
    return db.q1("SELECT id, kind, role, stage FROM runs WHERE id=? AND business_id=?", (rid, b["id"])) if rid else None


def _ask_ref(ctx: dict, b: dict, body: dict, errs: list[str]) -> tuple[str, str]:
    """(tasks.ref, tasks.category) of a robot's question."""
    from . import menus, portfolio
    mref, pref = body.get("menu"), body.get("portfolio")
    if mref not in (None, "") and pref not in (None, ""):
        errs.append("give --menu or --portfolio, not both")
        return "", ""
    run = _run_row(ctx, b)
    role = str((run or {}).get("role") or "")
    base = role.split(":", 1)[0]
    side = bool(run) and run.get("kind") != "main" and \
        (base in orchestrator.SUBTASK_QUESTION_ROLES or base in MONITORING_ROLES)
    category = orchestrator.SUBTASK_CATEGORY if side else ""
    if side:
        orchestrator.register_hooks()
    if mref not in (None, ""):
        if isinstance(mref, (bool, dict, list)):
            errs.append("menu: a menu id or its number (`hcb menu show`)")
            return "", ""
        raw = str(mref).strip().lstrip("#")
        m = db.q1("SELECT id, seq, status FROM menus WHERE business_id=? AND (id=? OR seq=?)",
                  (b["id"], raw, int(raw) if raw.isdigit() and len(raw) < 10 else -1))
        if not m:
            errs.append(f"menu: no menu {mref} in this business (`hcb menu show`)")
            return "", ""
        if m["status"] not in menus.OPEN:
            errs.append(f"menu: menu #{m['seq']} is closed ({menus.STATUS_WORDS.get(m['status'], m['status'])}) — "
                        "ask without --menu, or about its portfolio (--portfolio N)")
            return "", ""
        return f"menu:{m['id']}", category
    if pref not in (None, ""):
        tid = _int(pref)
        t = db.q1("SELECT id FROM trades WHERE id=? AND business_id=?", (tid, b["id"])) if tid is not None else None
        if not t:
            errs.append(f"portfolio: no portfolio #{pref} in this business (`hcb trade list`)")
            return "", ""
        return f"portfolio:{t['id']}", category
    if role.startswith("portfolio_"):
        try:
            tid, _why = portfolio._run_tid(ctx, b)
        except Exception:
            tid = None
        if tid is not None:
            return f"portfolio:{tid}", category
    ready = _placing(b, run)
    if ready and len(ready) == 1:
        return f"portfolio:{ready[0]}", category
    if run and run.get("kind") == "main" and b["stage"] in ("assemble", "fit", "execute") and menus.operating(b):
        m = menus.current(b["id"])
        if m:
            return f"menu:{m['id']}", ""
    return "", category


def _placing(b: dict, run: dict | None) -> list[int] | None:
    if not (run and run.get("kind") == "main" and b["stage"] in orchestrator.PLACING_STAGES):
        return None
    from . import menus, portfolio
    marks = ",".join("?" for _ in portfolio.READY)
    if b["stage"] == "monitor":
        return [r["id"] for r in db.q(f"SELECT id FROM trades WHERE business_id=? AND status IN ({marks}) ORDER BY id",
                                      (b["id"], *portfolio.READY))]
    m = menus.current(b["id"])
    return [r["id"] for r in db.q(f"SELECT id FROM trades WHERE business_id=? AND menu_id=? AND status IN ({marks}) "
                                  "ORDER BY id", (b["id"], m["id"], *portfolio.READY))] if m else []


def _predates(task: dict, ref: str) -> bool:
    tid = _int(ref.split(":", 1)[1]) if ref.startswith("portfolio:") else None
    t = db.q1("SELECT created_at FROM trades WHERE id=?", (tid,)) if tid is not None else None
    return bool(t) and task.get("created_at") is not None and t["created_at"] is not None \
        and float(task["created_at"]) < float(t["created_at"])


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return int(f) if abs(f) < 2 ** 53 and f == int(f) else None


def _ref_label(ref: str) -> str:
    from . import menus
    return menus.ref_label(ref, lower=True)


def _question(ctx: dict, b: dict, q: str, *, context: str = "", options: list | None = None,
              links: list | None = None, ref: str = "", category: str = "", vault_name: str = "",
              holds: str = "", applicability_check: Any = None) -> int:
    tid = db.insert("tasks", {"business_id": b["id"], "list": "question", "title": q, "body": context or "",
                              "options": db.jdump([str(o) for o in options or []]), "owner": "user",
                              "status": "open", "created_by": "agent", "run_id": ctx.get("run_id"),
                              "links": db.jdump(links or []), "ref": ref, "category": category,
                              "vault_name": vault_name, "holds": holds, "applicability_check": applicability_check,
                              "created_at": time.time(),
                              "updated_at": time.time()})
    _emit(ctx, "tool", f"Question #{tid} for the member" + (f" (about {_ref_label(ref)})" if ref else "") + f": {q}")
    db.notify(b["id"], "info", f"The robot of “{b['name']}” asks: {q}", task_id=tid)
    events.state(b["id"], "tasks")
    return tid


HOLDS = ("trade", "robot", "nothing")


def _holds_hint(ref: str, holds: str) -> str:
    """The reminder a question about a menu gets when the robot did not say what it holds."""
    if holds or not ref.startswith("menu:"):
        return ""
    return (" Say what it holds next time (`--holds trade|robot|nothing`): without it the question is the member's to "
            "answer, and whether the menu's trade waits for it is guessed from your words.")


def _option_errors(opts: list) -> list[str]:
    errs, seen = [], {}
    for i, o in enumerate(opts, 1):
        text = str(o if o is not None else "").strip()
        if not text:
            errs.append(f"option {i} is empty")
            continue
        j = seen.setdefault(text.casefold(), i)
        if j != i:
            errs.append(f"options {j} and {i} both read {text!r} — the member cannot tell them apart")
    if errs:
        errs.append("a `$` inside double quotes is expanded by the shell (\"$5,000\" becomes \",000\"): put "
                    "amounts in single quotes ('$5,000') or write them in words (5,000 USD)")
    return errs


ASK_SECRET_REFUSAL = (
    "this question asks the member for a secret, and answers are stored as plain text. Credentials go into the "
    "app's Passwords & Keys page (the vault): `hcb ask \"…\" --vault NAME --kind api_key|login|note [--url SIGNUP]` (the member gets a "
    "button that opens that page with NAME filled in; you are resumed when they save it — then `hcb blocked "
    "--reason need_user` if you cannot go on without it), or `hcb vault request NAME --kind … --why \"…\"` when you "
    "can work on meanwhile. Check `hcb vault list` first; a stored one that is refused or expired: the same with "
    "--replace. A 2FA code, a CAPTCHA or a sign-in consent: `hcb browser handoff`. A yes/no question (\"Do you "
    "have an account?\") passes with --option.")
NO_CREDENTIAL_OPTION = "I don't have one — continue without it"
NO_FIX_OPTION = "I can't fix it now — continue without it"
SECRET_HINT = (" If it is about a credential: the member enters keys and passwords only on the Passwords & Keys page — "
               "`hcb ask \"…\" --vault NAME` gives them a button to it.")


def _vault_request_note(tid: int, name: str, kind: str, question: bool, waits: bool | None = None) -> str:
    waits = question if waits is None else waits
    what = f"Question #{tid}" if question else f"Checklist #{tid}"
    then = ("If you cannot go on without it, end this run now: `hcb blocked --reason need_user --explain \"waiting "
            f"for {name} in the vault\"` — you are resumed when the member saves it (the answer says how to use it). "
            "Otherwise go on with other work." if waits else
            "Go on with what you can do meanwhile; the request is met when the member saves the entry and "
            f"`hcb vault list` shows it. If you cannot go on without it, `hcb ask \"…\" --vault {name}` and then "
            "`hcb blocked --reason need_user` instead.")
    return (f"The member sees {what}: its button opens the app's Passwords & Keys page (the vault) with “{name}” filled in "
            f"({vault.KIND_WORDS.get(kind, kind)}). Do not add another checklist item or ask for the value in a "
            f"question or a note. {then}")


def _vault_link_task(tid: int, name: str, kind: str, bid: str, signup: str, extra: list | None = None,
                     replace: bool = False) -> None:
    """The request's first link: the Vault page for this very task (its id is known only now)."""
    links = [{"title": vault.ACTION_LABEL, "url": vault.link(name, kind, bid, tid, replace)}]
    if signup:
        links.append(vault.signup_link(signup))
    db.x("UPDATE tasks SET links=?, vault_name=?, updated_at=? WHERE id=?",
         (db.jdump(links + list(extra or [])), name, time.time(), tid))


@handler("ask")
def ask(ctx, body):
    b = _b(ctx)
    q = body.get("question")
    q = q.strip() if isinstance(q, str) else ""
    errs = [] if q else ["question is required"]
    errs += schemas.task_text_errors("question", q, "context", str(body.get("context") or ""))
    holds = body.get("holds") or ""
    if holds not in ("",) + HOLDS:
        errs.append("holds: trade (the menu's trade waits for the answer) | robot (you cannot go on without it: then end "
                    "with `hcb blocked --reason need_user`) | nothing (you go on, and no trade waits)")
    links = _links(body.get("links"), errs)
    opts = body.get("options")
    if opts not in (None, "") and not isinstance(opts, list):
        errs.append("options: a list of answers the member can pick")
        opts = []
    errs += _option_errors(opts or [])
    vname = str(body.get("vault") or "").strip()
    kind = body.get("kind") or ""
    if vname:
        if vname.startswith("__"):
            errs.append("vault: names starting with __ are the app's own")
        if kind and kind not in vault.KINDS:
            errs.append("kind: api_key | login | note | code | totp")
        _http_url(body.get("url"), "url", errs)
        if body.get("menu") not in (None, "") or body.get("portfolio") not in (None, ""):
            errs.append("a credential belongs to the business: ask with --vault, without --menu / --portfolio")
        ref, category = "", _ask_ref(ctx, b, {}, errs)[1] or "vault"
    else:
        if kind or body.get("url") or body.get("replace"):
            errs.append("--kind, --url and --replace go with --vault NAME (a question asking for a credential)")
        if not opts and q and vault.ASKS_FOR_SECRET.search(q):
            errs.append(ASK_SECRET_REFUSAL)
        ref, category = _ask_ref(ctx, b, body, errs)
    from . import labels
    if (outcomes := labels.ask_category(ctx, body, errs)):
        ref, category, holds = "", outcomes, "nothing"
    from . import applicability
    if (applic := applicability.ask_category(ctx, b, body, errs)):
        ref, category, holds = "", applic, applicability.ask_holds(b)
        opts = applicability.with_accept_option(ctx["applicability_check"], opts)
    from . import contract
    if (proposal := contract.ask_category(ctx, b, body, errs)):
        ref, category = "", proposal
        opts = contract.with_proposal_options(opts)
        body = {**body, "context": contract.proposal_context(b, str(body.get("context") or ""))}
    from . import descriptions
    if (dproposal := descriptions.ask_category(ctx, b, body, errs)):
        ref, category = "", dproposal
        opts = descriptions.with_proposal_options(opts)
        links = descriptions.proposal_links(b, links)
        body = {**body, "context": descriptions.proposal_context(b, str(body.get("context") or ""))}
    from . import browser_link
    if (access := browser_link.ask_category(ctx, b, body, errs)):
        ref, category = "", access
        opts = browser_link.with_access_options(opts)
        links = browser_link.access_links(links)
        body = {**body, "context": browser_link.access_context(browser_link.access_site(body),
                                                               str(body.get("context") or ""))}
    from . import autopay
    if not errs and not outcomes and not applic:
        why = autopay.vault_ask_refusal(b, vname, kind, str(body.get("url") or "")) if vname else \
            autopay.ask_refusal(b, body, ref, str((_run_row(ctx, b) or {}).get("role") or ""))
        if why:
            errs.append(why)
    if errs:
        raise Bad(errs)
    if vname:
        return _ask_vault(ctx, b, q, vname, kind, body, opts or [], links, category)
    pmod = {contract.PROPOSAL_CATEGORY: contract, descriptions.PROPOSAL_CATEGORY: descriptions}.get(category)
    if pmod is not None:
        same = pmod.proposal_question(b)
        holds_note = ("Do not wait for the answer; `hcb answers` shows it later." if holds != "robot" else
                      "It holds you: end this run with `hcb blocked --reason need_user --explain …` — the answer "
                      "resumes you.")
        from . import member_asks
        if same and member_asks.taken_over(same, q, str(body.get("context") or ""), opts or [], links or [], holds,
                                           ctx.get("run_id")):
            return {"ok": True, "id": same["id"], "ref": "", "category": category, "stored": "applied",
                    "note": holds_note + " " + pmod.PROPOSAL_WORDS["asked"].format(apply=pmod.APPLY_OPTION)}
        if same:
            return {"ok": True, "id": same["id"], "ref": "", "category": category, "stored": "unchanged",
                    "note": f"You already asked about this proposal (Question #{same['id']}, still open). "
                            + holds_note}
        tid = _question(ctx, b, q, context=str(body.get("context") or ""), options=opts, links=links, ref="",
                        category=category, holds=holds)
        kept = pmod.tag_question(b, tid)
        if kept is None:
            raise Bad([pmod.PROPOSAL_WORDS["changed"]])
        if kept != tid:
            return {"ok": True, "id": kept, "ref": "", "category": category, "stored": "unchanged",
                    "note": f"You already asked about this proposal (Question #{kept}, still open). " + holds_note}
        return {"ok": True, "id": tid, "ref": "", "category": category, "stored": "applied",
                "note": holds_note + " " + pmod.PROPOSAL_WORDS["asked"].format(apply=pmod.APPLY_OPTION)}
    from . import menus
    hint = SECRET_HINT if vault.MENTIONS_SECRET.search(q) else ""
    if not access and browser_link.offered() and browser_link.PROXY_RE.search(
            " ".join([q, str(body.get("context") or ""), *[str(o) for o in opts or []]])):
        hint += browser_link.WORDS["access_hint"]

    def where(r: str) -> str:
        if r.startswith("menu:"):
            return f" It belongs to {_ref_label(r)}: it is put away when that menu closes." + hint
        if r.startswith("portfolio:"):
            return f" It belongs to {_ref_label(r)}: it is put away when that portfolio ends." + hint
        return hint

    refs = {ref}
    placing = _placing(b, _run_row(ctx, b)) \
        if body.get("menu") in (None, "") and body.get("portfolio") in (None, "") else None
    if placing is not None:
        refs |= {"", *(f"portfolio:{i}" for i in placing)}
        if b["stage"] == "execute" and menus.operating(b):
            m = menus.current(b["id"])
            if m:
                refs.add(f"menu:{m['id']}")
    marks = ",".join("?" for _ in refs)
    same = db.q1("SELECT id, COALESCE(ref,'') ref, COALESCE(category,'') category, created_at FROM tasks WHERE "
                 "business_id=? AND list='question' AND status='open' "
                 f"AND title=? AND COALESCE(ref,'') IN ({marks}) ORDER BY id DESC LIMIT 1", (b["id"], q, *sorted(refs)))
    if same:
        if category == applicability.CATEGORY and not applicability.tag_question(
                same["id"], b, ctx["applicability_check"]):
            raise Bad([applicability.WORDS["question_changed"]])
        now_ref = same["ref"]
        if not now_ref and ref.startswith("portfolio:") and same["category"] == category \
                and b["status"] != "needs_user" and _predates(same, ref) \
                and codex_runner.claim("UPDATE tasks SET ref=?, updated_at=? WHERE id=? AND status='open' AND "
                                       "COALESCE(ref,'')=''", (ref, time.time(), same["id"])):
            now_ref = ref
            _emit(ctx, "tool", f"question #{same['id']} now belongs to {_ref_label(ref)}")
            events.state(b["id"], "tasks")
        if holds and codex_runner.claim("UPDATE tasks SET holds=?, updated_at=? WHERE id=? AND status='open' AND "
                                        "COALESCE(holds,'')!=?", (holds, time.time(), same["id"], holds)):
            events.state(b["id"], "tasks")
        return {"ok": True, "id": same["id"], "ref": now_ref, "category": category, "stored": "unchanged",
                "note": f"You already asked this (Question #{same['id']}, still open). Do not wait for the answer; "
                        "`hcb answers` shows it later." + where(now_ref)}
    tid = _question(ctx, b, q, context=str(body.get("context") or ""), options=opts, links=links, ref=ref,
                    category=category, holds=holds,
                    applicability_check=(ctx.get("applicability_check") or {}).get("id"))
    if category == applicability.CATEGORY:
        applicability.tag_question(tid, b, ctx["applicability_check"])
    if access:
        browser_link.tag_access(tid, browser_link.access_site(body))
    return {"ok": True, "id": tid, "ref": ref, "category": category, "stored": "applied",
            "note": ("Do not wait for the answer; `hcb answers` shows it later." if holds != "robot" else
                     "It holds you: end this run with `hcb blocked --reason need_user --explain …` — the answer resumes "
                     "you.") + where(ref) + _holds_hint(ref, holds)
            + (applicability.ask_note(holds, accepting=applicability.ACCEPT_OPTION in (opts or []))
               if category == applicability.CATEGORY else "")}


def _ask_vault(ctx: dict, b: dict, q: str, name: str, kind: str, body: dict, opts: list, links: list,
               category: str) -> dict:
    found = vault.met(name, b["id"])
    replace = bool(body.get("replace")) and bool(found)
    if found and not replace:
        return {"ok": True, "id": None, "exists": True, "stored": "unchanged",
                "note": vault.robot_note_exists(name, found)}
    kind = kind or (found or {}).get("kind") or vault.guess_kind(name, q)
    mine = "" if category != orchestrator.SUBTASK_CATEGORY else " AND run_id=?"
    same = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND vault_name=? "
                 "AND category=?" + mine + " ORDER BY id DESC LIMIT 1",
                 (b["id"], name, category, *([ctx.get("run_id")] if mine else [])))
    if same:
        return {"ok": True, "id": same["id"], "stored": "unchanged", "category": category,
                "note": f"You already asked for “{name}” (Question #{same['id']}, still open). "
                        + _vault_request_note(same["id"], name, kind, True)}
    signup = str(body.get("url") or "").strip()
    tid = _question(ctx, b, q, context=vault.request_body(name, kind, str(body.get("context") or ""), signup,
                                                          replace),
                    options=opts or [NO_FIX_OPTION if replace else NO_CREDENTIAL_OPTION], ref="", category=category,
                    vault_name=name)
    _vault_link_task(tid, name, kind, b["id"], signup, links, replace)
    for t in db.q("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND vault_name=?",
                  (b["id"], name)):
        db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=?", (time.time(), t["id"]))
        _emit(ctx, "tool", f"checklist #{t['id']} put away: question #{tid} asks for “{name}” instead")
        events.state(b["id"], "checklist")
    return {"ok": True, "id": tid, "ref": "", "category": category, "stored": "applied",
            "note": _with_services(_vault_request_note(tid, name, kind, True), b, tid, name, signup, replace)}


@handler("answers")
def answers(ctx, body):
    from . import answer_router
    return answer_router.take(_b(ctx), ctx.get("run_id"))


@handler("history_check")
def history_check_(ctx, body):
    from . import label_balance
    return label_balance.robot_view(_b(ctx))


@handler("history_investigate")
def history_investigate_(ctx, body):
    from . import label_balance
    b = _b(ctx)
    try:
        rec = label_balance.record_investigation(b, body.get("verdict"), body.get("summary"), by="the robot",
                                                 run_id=ctx.get("run_id"))
    except ValueError as e:
        raise Bad(str(e))
    _emit(ctx, "tool", f"history investigated: {rec['verdict']}")
    held = label_balance.robot_view(b).get("held")
    return {"recorded": {k: rec[k] for k in ("at", "verdict", "summary")}, "held": held,
            "note": ("the menus may pass again: `hcb p34 validate`, then `hcb done` — the member still sees the "
                     "warning with your summary" if rec["verdict"] == "legitimate" and not held else
                     "the menus stay held: rebuild the outcomes, then `hcb p34 validate`")}


@handler("history_rules")
def history_rules_(ctx, body):
    from . import history_rules
    b = _b(ctx)
    a = history_rules.write(b)
    return {"file": history_rules.REPORT_MD, "json": history_rules.REPORT_JSON,
            "p34": a.get("p34"), "paths": a.get("paths"),
            "entries": [{k: e.get(k) for k in ("id", "layer", "kind", "where", "quote", "by", "seq", "twins", "gain")}
                        for e in a.get("entries") or []],
            "notes": a.get("notes"), "rejects_delay": a.get("rejects_delay")}


@handler("notes")
def notes(ctx, body):
    from . import watch
    if body.get("recent"):
        return watch.robot_recent(_b(ctx))
    out = watch.robot_take(_b(ctx), ctx.get("run_id"))
    if out.get("read"):
        _emit(ctx, "tool", "read " + ", ".join(f"note #{n['id']}" for n in out["notes"])
              + " from the member or their agent")
    return out


@handler("vault_list")
def vault_list(ctx, body):
    if ctx.get("scope"):
        return [{"name": e["name"], "kind": e["kind"]} for e in vault.list_entries() if not vault.is_shared(e)]
    out = vault.robot_entries(ctx.get("business_id")) if ctx.get("business_id") else \
        [{k: v for k, v in e.items() if k in ("name", "kind", "username", "url", "notes", "has_secret")}
         for e in vault.list_entries() if not _bot_only(e)]
    from . import group_vault
    return out + group_vault.robot_pending({e["name"] for e in out})


def _bot_only(e: dict | None) -> bool:
    scope = str((e or {}).get("scope") or "")
    return bool(scope) and {x.strip() for x in scope.split(",") if x.strip()} == {vault.BOT_SCOPE}


@handler("vault_get")
def vault_get(ctx, body):
    name = body.get("name") or ""
    if name.startswith("__"):
        raise Bad("internal entries are not readable")
    bid = ctx.get("business_id")
    r = vault.resolve(name, bid)
    if r["via"] == "ambiguous":
        raise Bad(f"two vault entries answer to {name!r} for this business ({', '.join(r['candidates'])}) — neither "
                  f"is read until the member unticks this business on one of them; `hcb vault request {name} --why "
                  "\"…\"` tells them")
    if r["row"] and r["row"]["kind"] == "code":
        raise Bad(f"“{name}” is a checkout code: it is typed only with `hcb browser type SELECTOR --vault \"{name}\"` "
                  "on its own site (the app's pay robot) — never read")
    if not bid and _bot_only(r.get("row") if isinstance(r, dict) else None):
        raise Bad(f"“{name}” belongs to HyperC Bot (it types it in its own browser) — robots do not read it")
    e = vault.get(name, business_id=bid, run_id=ctx.get("run_id"))
    if not e or e["name"].startswith("__"):
        from . import group_vault
        raise Bad(group_vault.pending_words(name) or
                  f"no vault entry {name!r} for this business (`hcb vault list`); `hcb vault request {name} --kind "
                  "api_key|login --why \"…\"` asks the member to enter it on the Passwords & Keys page")
    _emit(ctx, "tool", f"vault read: {name}" + (f" (this business's “{e['name']}”)" if e["name"] != name else ""))
    field = body.get("field")
    if field:
        return {"value": e.get(field, "")}
    return {k: e[k] for k in ("name", "kind", "username", "secret", "url", "notes",
                              "expires_at", "valid_for", "period", "digits", "algorithm") if k in e}


@handler("vault_request")
def vault_request(ctx, body):
    b = _b(ctx)
    name = str(body.get("name") or "").strip()
    why = str(body.get("why") or "").strip()
    kind = body.get("kind") or ""
    errs = [] if name else ["name is required"]
    if name.startswith("__"):
        errs.append("name: names starting with __ are the app's own")
    if kind and kind not in vault.KINDS:
        errs.append("kind: api_key | login | note | code | totp")
    _http_url(body.get("url"), "url", errs)
    if errs:
        raise Bad(errs)
    found = vault.met(name, b["id"])
    replace = bool(body.get("replace")) and bool(found)
    if found and not replace:
        return {"ok": True, "id": None, "exists": True, "stored": "unchanged",
                "note": vault.robot_note_exists(name, found)}
    from . import autopay
    if (refused := autopay.vault_ask_refusal(b, name, kind, str(body.get("url") or ""))):
        raise Bad([refused])
    kind = kind or (found or {}).get("kind") or vault.guess_kind(name, why)
    same = db.q1("SELECT id, list FROM tasks WHERE business_id=? AND status='open' AND vault_name=? "
                 "ORDER BY id DESC LIMIT 1", (b["id"], name))
    if same:
        return {"ok": True, "id": same["id"], "duplicate": True, "stored": "unchanged",
                "note": f"“{name}” is already requested (#{same['id']}, still open). "
                        + _vault_request_note(same["id"], name, kind, same["list"] == "question", waits=False)}
    signup = str(body.get("url") or "").strip()
    title, text = vault.request_title(name, kind, replace), vault.request_body(name, kind, why, signup, replace)
    old = None if replace else db.q1("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND "
                                     "status='open' AND vault_name='' AND title=?",
                                     (b["id"], vault.LEGACY_TITLE.format(name)))
    if old:
        tid = old["id"]
        db.x("UPDATE tasks SET title=?, body=?, category='registration', updated_at=? WHERE id=?",
             (title, text, time.time(), tid))
    else:
        tid = db.insert("tasks", {"business_id": b["id"], "list": "checklist", "title": title, "body": text,
                                  "links": "[]", "owner": "user", "category": "registration", "status": "open",
                                  "created_by": "agent", "run_id": ctx.get("run_id"), "vault_name": name,
                                  "created_at": time.time(), "updated_at": time.time()})
    _vault_link_task(tid, name, kind, b["id"], signup, replace=replace)
    _emit(ctx, "tool", f"checklist +{tid}: {title}")
    events.state(b["id"], "checklist")
    return {"ok": True, "id": tid, "stored": "applied",
            "note": _with_services(_vault_request_note(tid, name, kind, False), b, tid, name, signup, replace)}


def _with_services(note: str, b: dict, tid: int, name: str, signup: str, replace: bool) -> str:
    if replace:
        return note
    from . import ugs_reask
    extra = ugs_reask.request_reply(b, tid, name, signup)
    return f"{note} {extra}" if extra else note


@handler("web_search")
def web_search(ctx, body):
    q = (body.get("q") or "").strip()
    if not q:
        raise Bad("q is required")
    res = websearch.search(q, int(body.get("n") or 8), business_id=ctx.get("business_id"), run_id=ctx.get("run_id"))
    pages = len(res.get("pages_opened") or [])
    _emit(ctx, "tool", f"web search ({res.get('provider')}): {q} → {len(res.get('results', []))} results"
                       + (f", {pages} pages read" if pages else ""))
    return res


def _may_browse(ctx: dict) -> bool:
    """This robot may run `hcb browser`: a repair and an item investigation read pages with `hcb web fetch` only."""
    from . import business_repair, item_investigations
    return not (business_repair.command_refusal("browser", ctx)
                or item_investigations.command_refusal("browser", {}, ctx))


@handler("web_fetch")
def web_fetch(ctx, body):
    url = body.get("url") or ""
    if not re.match(r"^https?://", url):
        raise Bad("url must start with http(s)://")
    res = websearch.fetch(url, raw=bool(body.get("raw")), guard=bool(ctx.get("scope")),
                          business_id=None if ctx.get("scope") else ctx.get("business_id"),
                          can_browse=_may_browse(ctx))
    _emit(ctx, "tool", f"fetch {url} → {res.get('status')} via {res.get('source')}")
    return res


class Temporary(HTTPException):

    def __init__(self, msg: str, **extra: Any):
        super().__init__(status_code=503, detail={"errors": [msg], "temporary": True, **extra})


DATAGW_TIMEOUT_S = 120
DATAGW_MAX_BYTES = 4 * 1024 * 1024
DATAGW_TEXT_MAX = 50_000
DATAGW_REFERENCE_OPEN = ("/v1/reference/list", "/v1/reference/describe")
DATAGW_REFERENCE_REFUSAL = ("`hcb datagw` reads only /v1/reference/list and /v1/reference/describe of the reference "
                            "sets. A set itself is paid history: the member decides on the Risk tab, and the app "
                            "downloads it — never fetch one yourself.")


def datagw_reference_refusal(path: Any, params: Any = None) -> str | None:
    from urllib.parse import unquote
    raw = str(path or "")
    if raw in DATAGW_REFERENCE_OPEN:
        return None
    seen = raw
    for _ in range(3):
        nxt = unquote(seen)
        if nxt == seen:
            break
        seen = nxt
    for text in {raw.split("?", 1)[0].split("#", 1)[0], seen.split("?", 1)[0].split("#", 1)[0],
                 unquote(raw.split("?", 1)[0].split("#", 1)[0])}:
        for seg in text.replace("\\", "/").split("/"):
            if seg.split(";", 1)[0].strip().lower() == "reference":
                return DATAGW_REFERENCE_REFUSAL
    return None


@handler("datagw")
def datagw(ctx, body):
    if not config.DATAGW_URL:
        raise Bad("the HyperC scrapers plane is only reachable from a workspace VM (cloud edition)")
    from . import tier
    if why := tier.datagw_robot():
        _emit(ctx, "tool", "datagw refused: not part of the member's plan on this workspace")
        raise Bad(why)
    path = body.get("path") or "/health"
    if not path.startswith("/"):
        raise Bad("path must start with /")
    if why := datagw_reference_refusal(path, body.get("params")):
        _emit(ctx, "tool", "datagw refused: a reference set is read through the app, not fetched by a robot")
        raise Bad(why)
    data, cut = bytearray(), False
    try:
        with outbound.stream("GET", f"{config.DATAGW_URL}{path}", params=body.get("params") or None,
                             timeout=DATAGW_TIMEOUT_S) as r:
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > DATAGW_MAX_BYTES:
                    cut = True
                    break
    except httpx.TransportError as e:
        what = (f"did not answer GET {path} within {DATAGW_TIMEOUT_S} s" if isinstance(e, httpx.TimeoutException)
                else f"dropped GET {path} without an answer ({type(e).__name__}: {str(e)[:200] or 'no detail'})")
        _emit(ctx, "tool", f"datagw GET {path} → no answer ({type(e).__name__})")
        raise Temporary(f"the HyperC scrapers plane {what}: run the command again in a minute or two if it is still "
                        "needed (nothing to fix in your command — never in a loop; if it keeps failing, go on "
                        "without it)") from None
    mb = f"{DATAGW_MAX_BYTES / 2**20:g}"
    _emit(ctx, "tool", f"datagw GET {path} → {r.status_code}" + (f" (over {mb} MB: cut)" if cut else ""))
    if not cut:
        try:
            return {"status": r.status_code, "json": json.loads(data)}
        except ValueError:
            pass
    out = {"status": r.status_code,
           "text": data[:4 * DATAGW_TEXT_MAX].decode(r.encoding or "utf-8", "replace")[:DATAGW_TEXT_MAX]}
    if cut:
        out.update(truncated=True, note=f"the answer is over {mb} MB: only its first {DATAGW_TEXT_MAX:,} characters "
                                        "are here — ask for less (a narrower query, or a page or a limit with --param "
                                        "if the route takes one): the same request is cut the same way")
    return out


_BROWSER_ALIASES = {"click-xy": "mouse", "scroll": "wheel", "back": "nav", "forward": "nav", "reload": "nav"}
_BROWSER_ARGS = {"open": {"url", "timeout", "portfolio"}, "shot": {"full"}, "text": {"max"}, "click": {"selector"},
                 "type": {"selector", "text", "vault", "field"}, "press": {"key"}, "eval": {"js"}, "close": set(),
                 "keys": {"text", "vault", "field"}, "key": {"key"}, "tabs": set(), "tab": {"i"}, "elements": set(),
                 "click-xy": {"x", "y", "double", "right"}, "scroll": {"dy", "dx"}, "back": set(), "forward": set(),
                 "reload": set(), "wait": {"selector", "text", "timeout"}}
TYPED_SECRET_REFUSAL = ("refused: this is a value stored in the vault, and a typed value shows in the console. Type it "
                        "straight from the vault: `hcb browser type SELECTOR --vault NAME [--field username]` (or "
                        "`hcb browser keys --vault NAME` into the focused field) — never `vault get` and paste.")


class Locked(HTTPException):

    def __init__(self, msg: str, ctl: dict):
        super().__init__(status_code=423, detail={"errors": [msg], "control": ctl, "locked": True})


class BrowserQueued(HTTPException):

    def __init__(self, q: dict, msg: str):
        from . import cloud_browser
        retry = cloud_browser.QUEUE_RETRY_S
        super().__init__(status_code=503, headers={"Retry-After": str(int(retry))}, detail={
            "error": "browser_queued", "deferred": True, "retry_after_s": retry, "position": q.get("position"),
            "eta_s": q.get("eta_s"), "waited": q.get("waited"), "errors": [msg],
            "advice": "nothing to fix in your command: hcb asks again by itself until a cloud browser is free"})


def _browser_lease(ctx: dict, bid: str | None, cmd: str, url: str | None, pay: bool) -> None:
    from . import cloud_browser
    if not bid or cmd in ("control", "handoff", "tabs", "close") or not cloud_browser.leases_on():
        return
    if browser.on_member(bid) and (cmd != "open" or not url):
        return
    cur = browser.backend_of(bid) or {}
    if cmd != "open" or not url:
        rung = browser.parked_rung(bid) if not cur else None
        if not rung or rung == "local":
            return
    else:
        rung, _why = cloud_browser.rung_for(bid, url)
        if rung in ("local", cloud_browser.MEMBER):
            return
        if cur.get("kind") == "cloud" and browser.RUNG_RANK.get(cur.get("rung") or "cloud", 1) >= \
                browser.RUNG_RANK.get(rung, 1) and cloud_browser.leased(bid):
            return
    cls = cloud_browser.lease_class(bid, "robot", pay=pay, script=bool(ctx.get("script")))
    try:
        q = cloud_browser.lease_ready(bid, rung, cls)
    except cloud_browser.CloudUnavailable:
        return
    if q["state"] == "active":
        return
    W = cloud_browser.WORDS
    if q["state"] == "queued":
        raise BrowserQueued(q, W["queued"].format(position=q.get("position") or "?",
                                                  eta=cloud_browser._eta_words(q.get("eta_s"))))
    site = cloud_browser.site_of(url) or "this site"
    if url and cloud_browser.site_rung(url) != "local":
        raise BrowserTemporary(W["queue_gave_up"].format(waited=q.get("waited") or 0, site=site))
    cloud_browser.gave_up(bid)
    _emit(ctx, "tool", W["queue_local"].format(waited=q.get("waited") or 0))


class BrowserTemporary(Temporary):
    pass


def cloud_browser_queued():
    from . import cloud_browser
    return cloud_browser.CloudQueued


def _browser_words(text: Any) -> str:
    from . import cloud_browser
    return cloud_browser.redact(vault.redact("" if text is None else str(text)), limit=None)


@handler("browser")
def browser_cmd(ctx, body):
    cmd = body.get("cmd")
    args = {k: v for k, v in dict(body.get("args") or {}).items() if v is not None}
    bid = ctx.get("business_id")
    if cmd == "control":
        c = browser.control(bid) if bid else {"who": "robot"}
        out = {**c, "note": "the member is driving; browser commands wait" if c["who"] == "human"
               else "you may drive the browser"}
        try:
            from . import cloud_browser
            out["backend"] = cloud_browser.robot_view(bid)
        except Exception as e:
            out["backend"] = f"unavailable ({type(e).__name__})"
        return out
    if cmd == "handoff":
        b = _b(ctx)
        reason = re.sub(r"\s+", " ", str(args.get("reason") or "")).strip()[:300] or "the robot needs you in the browser"
        from . import browser_session
        W = browser_session.WORDS
        signin = bool(args.get("signin"))
        on_member = browser.on_member(b["id"])
        if signin and not on_member:
            raise Bad(W["signin_not_member"])
        how = browser_session.decide(b["id"])
        if not how["live"]:
            page = (browser.frame_meta(b["id"]) or {}).get("url") or ""
            qid, new = browser_session.request(ctx, b, reason, _question)
            browser_session.supersede(b["id"], browser_session.HANDOFF_CATEGORY, ctx.get("run_id"), qid)
            closed = browser_session.back_off(b["id"], ctx.get("run_id"))
            events.state(b["id"], "browser")
            run = db.q1("SELECT kind FROM runs WHERE id=?", (ctx.get("run_id"),)) if ctx.get("run_id") else None
            key = "robot_deferred" if run and run["kind"] in ("main", "subtask", "publish") else "robot_deferred_next"
            note = W[key].format(id=qid, closed=closed, decline=W["decline"])
            note = note if new else f"{note} {W['robot_again'].format(id=qid)}"
            _session_deferred(b["id"], reason, page)
            return {"ok": True, "id": qid, "handed": False, "deferred": True, "note": f"{note} {W['vault_login']}"}
        if on_member:
            return _member_handoff(ctx, b, reason, "signin" if signin else "in_place", how)
        qid = _question(ctx, b, f"Browser: {reason}",
                        context="Open the live browser, do this step yourself on the page (logins, 2FA, CAPTCHAs "
                                "and payments are yours), submit any form you filled, then press “Give back to "
                                "the robot” — that answers this question and the robot continues.",
                        options=["Done — continue", "I could not do it"],
                        links=[{"title": "Open the live browser", "url": f"#/b/{b['id']}/browser"}],
                        category="browser_handoff")
        res = {"ok": True, "id": qid, "handed": True, "deferred": False}
        browser_session.supersede(b["id"], browser_session.CATEGORY, ctx.get("run_id"), qid)
        browser.handoff_pin(b["id"])
        browser_session.spend(b["id"])
        events.state(b["id"], "browser")
        note = W["robot_live_ready"] if how["why"] == "ready" else W["robot_live"]
        return {**res, "note": f"{note} {W['vault_login']}"}
    if cmd == "link":
        return _link_cmd(ctx, args)
    if cmd not in _BROWSER_ARGS:
        raise Bad(f"unknown browser command {cmd}; known: {sorted(_BROWSER_ARGS)} + control, handoff, link")
    args = {k: v for k, v in args.items() if k in _BROWSER_ARGS[cmd]}
    ok, why = browser.robot_may(cmd, bid)
    if not ok:
        raise Locked(why, browser.control(bid))
    if cmd == "eval" and bid and (browser.on_member(bid) or browser.link_needed(bid, cmd, None)):
        from . import browser_link
        raise Bad(browser_link.WORDS["eval_refused"])
    from . import autopay, sizing
    lock = autopay.browser_lock(bid, ctx.get("run_id"))
    if lock:
        raise Locked(lock, browser.control(bid))
    pay_tid = autopay.pay_robot_of(ctx)
    by_portfolio = cmd == "open" and args.get("portfolio") not in (None, "")
    if by_portfolio:
        if args.get("url"):
            raise Bad("open: a URL or --portfolio ID, not both")
        pid = _int(args.pop("portfolio"))
        if pid is None:
            raise Bad("portfolio: a portfolio number (hcb browser open --portfolio ID)")
        if pay_tid is not None:
            why = autopay.account_refusal(ctx["b"], pay_tid, pid)
            if why:
                _emit(ctx, "tool", f"browser open --portfolio {pid}: refused — {why}")
                raise Bad(f"open --portfolio {pid}: {why}")
        try:
            args["url"] = sizing.browser_open_url(bid or "", f"portfolio:{pid}")
        except HTTPException as e:
            raise Bad(f"open --portfolio {pid}: {e.detail}")
        if pay_tid is not None:
            args["account_checked"] = True
    args.pop("portfolio", None)
    if cmd == "open" and not re.match(r"^(https?://|about:blank$)", str(args.get("url") or ""), re.I):
        raise Bad("open: only http(s) URLs (read local files with your shell, not the browser)")
    if cmd == "open" and browser.payment_host(browser.host_of(args.get("url"))):
        raise Bad(f"open: {browser.host_of(args.get('url'))} is a payment processor's site — a robot never opens one "
                  "(a payment is the member's; under autopilot only the app's pay robot pays, with the checkout code)")
    autopay.site_guard(ctx.get("b"))
    if pay_tid is not None:
        pol = autopay.policy(ctx["b"]) if ctx.get("b") else None
        if cmd == "eval":
            raise Bad("eval: the pay robot never evaluates JavaScript — `hcb trade pay-check` reads the page for you")
        if cmd == "open" and pol and str(args.get("url") or "") != "about:blank" and \
                not browser.same_site(browser.host_of(args.get("url")), pol["host"]):
            raise Bad(f"open: the pay robot opens only {pol['host']} pages")
        autopay.guard_on(ctx, ctx["b"])
    if cmd == "wait":
        if not args.get("selector") and not args.get("text"):
            raise Bad("browser wait: give a SELECTOR or --text \"…\" (what the page shows once it is ready)")
        try:
            t = float(args.get("timeout") or 10)
        except (TypeError, ValueError):
            raise Bad("timeout: seconds (at most 30)") from None
        args.pop("timeout", None)
        args["wait_s"] = min(max(t, 0.1), browser.WAIT_MAX_S)
    if cmd in ("type", "keys") and not args.get("vault") and vault.contains_known(str(args.get("text") or "")):
        raise Bad(TYPED_SECRET_REFUSAL)
    if cmd == "eval" and vault.contains_known(str(args.get("js") or "")):
        raise Bad(TYPED_SECRET_REFUSAL)
    if cmd in ("type", "keys") and args.get("vault"):
        vname = str(args.pop("vault"))
        field = args.pop("field", None) or "secret"
        if field not in ("secret", "username"):
            raise Bad("field: secret | username")
        if not bid and not vname.startswith("__"):
            r = vault.resolve(vname, bid)
            if _bot_only(r.get("row") if isinstance(r, dict) else None):
                raise Bad(f"“{vname}” belongs to HyperC Bot (it types it in its own browser) — robots do not type it")
        entry = None if vname.startswith("__") else \
            vault.get(vname, business_id=bid, run_id=ctx.get("run_id"), action="browser_type")
        if not bid and _bot_only(entry):
            raise Bad(f"“{vname}” belongs to HyperC Bot (it types it in its own browser) — robots do not type it")
        if not entry or entry["name"].startswith("__"):
            raise Bad("no such vault entry for this business (hcb vault list)")
        args["text"] = entry.get(field) or ""
        if not args["text"]:
            raise Bad(f"the vault entry “{entry['name']}” has no {'password' if field == 'secret' else field} — "
                      f"`hcb vault request \"{entry['name']}\" --kind {entry.get('kind') or 'login'} --why \"…\"` asks "
                      "the member to add it")
        if entry.get("kind") == "code" and (field != "secret" or not browser.host_of(entry.get("url"))):
            raise Bad(f"“{entry['name']}” is a checkout code: it is typed only as itself, on its own site (its entry "
                      "needs the site's URL)")
        if entry.get("kind") == "code" and pay_tid is None:
            raise Bad(f"“{entry['name']}” is a checkout code: only the app's pay robot types it (under autopilot, with "
                      "the member's consent)")
        args.update(expect_host=browser.host_of(entry.get("url")), vault_name=entry["name"],
                    vault_kind=entry.get("kind") or "")
        _emit(ctx, "tool", f"browser {cmd}: typing the vault's {field} of “{entry['name']}”")
    worker = _BROWSER_ALIASES.get(cmd, cmd)
    need = {"click-xy": ("x", "y"), "tab": ("i",), "open": ("url",), "click": ("selector",), "type": ("selector",),
            "eval": ("js",), "press": ("key",), "key": ("key",)}.get(cmd, ())
    missing = [k for k in need if k not in args]
    if missing:
        raise Bad(f"browser {cmd}: missing {', '.join(missing)}")
    if cmd == "click-xy":
        args = {"x": float(args["x"]), "y": float(args["y"]), "action": "click",
                "count": 2 if args.get("double") else 1, "button": "right" if args.get("right") else "left"}
    elif cmd == "scroll":
        args = {"dy": float(args.get("dy", 600)), "dx": float(args.get("dx", 0))}
    elif cmd in ("back", "forward", "reload"):
        args = {"op": cmd}
    folder = pathlib.Path(ctx["b"]["folder"]) if ctx.get("b") else None
    if cmd == "shot" and folder:
        shots = folder / "browser"
        shots.mkdir(parents=True, exist_ok=True)
        for old in sorted(shots.glob("shot-*.jpg"), key=lambda q: q.stat().st_mtime)[:-(browser.SHOT_COPIES - 1)]:
            old.unlink(missing_ok=True)
        args["copy_to"] = str(shots / f"shot-{int(time.time() * 1000)}.jpg")
    args.update(business_id=bid, run_id=ctx.get("run_id"), actor="robot", _robot_cmd=cmd)
    typed = str(args.get("text") or "") if args.get("vault_name") else ""
    _browser_link(ctx, bid, cmd, args.get("url") if cmd == "open" else None)
    _browser_lease(ctx, bid, cmd, args.get("url") if cmd == "open" else None, pay_tid is not None)
    from . import cloud_browser
    args["_lease_class"] = cloud_browser.lease_class(bid or "", "robot", pay=pay_tid is not None,
                                                     script=bool(ctx.get("script")))
    try:
        res = browser.call(worker, **args)
    except browser.HumanInControl as e:
        raise Locked(_browser_words(e), browser.control(bid))
    except cloud_browser_queued() as e:
        raise BrowserQueued({"position": e.position, "eta_s": e.eta_s, "waited": 0}, _browser_words(e)) from None
    except browser.Temporary as e:
        until = getattr(e, "retry_at", 0) or 0
        code = getattr(e, "code", "") or ""
        _link_wait(bid, args.get("url") or "", code)
        raise BrowserTemporary(_browser_words(str(e).replace(typed, vault.MASK) if typed else e),
                               **({"retry_at": site_limits.iso(until)} if until else {}),
                               **({"code": code} if isinstance(code, str) and code else {})) from None
    except Exception as e:
        msg = str(e) or type(e).__name__
        if typed:
            msg = msg.split("Call log:", 1)[0].strip().replace(typed, vault.MASK)
        code = getattr(e, "code", "")
        if isinstance(e, ValueError) and code == "link_denied":
            msg = _link_denied(bid, args.get("url") or "", msg)
            raise LinkRefused(f"browser {cmd} failed: {_browser_words(msg)}", code) from None
        raise Bad(f"browser {cmd} failed: {_browser_words(msg)}")
    if cmd in ("type", "keys"):
        res = {k: v for k, v in res.items() if k != "text"}
    if bid and browser.on_member(bid):
        from . import browser_link
        browser_link.clear_wait(bid, painted=worker in browser.PAINT_CMDS)
    if cmd == "open" and isinstance(res, dict):
        res = _wall_link_note(bid, res)
    res = vault.redact_deep(res)
    if pay_tid is not None or by_portfolio:
        res = _mask_links_deep(res)
    if pay_tid is not None:
        aborted = autopay.record_guard(ctx, ctx["b"])
        if aborted:
            res = {**res, "pay_guard": aborted, "note": "the app's pay guard stopped a request (see pay_guard): never "
                                                        "retry around it — `hcb blocked --reason cant --explain '…'`"}
    elif bid:
        aborted = browser.take_pay_aborts(bid)
        for w in dict.fromkeys(aborted):
            _emit(ctx, "supervisor", f"the browser's guard stopped a request of the robot: {w}")
        if aborted:
            res = {**res, "guard": list(dict.fromkeys(aborted)),
                   "note": "the app's browser guard stopped a request (see guard): a payment, new terms or a grant is "
                           "the member's — never retry around it; tell the member (`hcb blocked --reason need_user`)"}
    if cmd == "tabs" and browser.control(bid)["who"] == "human":
        res = {"tabs": [{"i": t["i"], "active": t["active"]} for t in res.get("tabs", [])],
               "note": "the member is driving: tab URLs and titles are hidden"}
    if cmd == "shot" and folder and args.get("copy_to"):
        res["file"] = str(pathlib.Path(args["copy_to"]).relative_to(folder))
        res["note"] = ("`hcb browser click-xy X Y` clicks at viewport CSS pixels (origin top-left; for a --full shot "
                       "subtract the scroll offset). Open the file with your image viewer to see the page; a text-only "
                       "model uses `hcb browser elements` instead.")
    return res


def _member_handoff(ctx: dict, b: dict, reason: str, mode: str, how: dict) -> dict:
    from . import browser_link, browser_session
    W = browser_session.WORDS
    bid = b["id"]
    device = (browser.backend_of(bid) or {}).get("device") or ""
    try:
        device = browser_link.handoff(bid, reason, mode).get("device") or device
    except Exception as e:
        _emit(ctx, "tool", f"browser handoff: Browser Link was not told ({type(e).__name__})")
    device = device or "your computer"
    qid = _question(ctx, b, f"Browser: {reason}",
                    context=W["member_signin_context" if mode == "signin" else "member_context"].format(device=device),
                    options=["Done — continue", "I could not do it"],
                    links=[{"title": "Open the Browser tab", "url": f"#/b/{bid}/browser"}],
                    category="browser_handoff")
    browser_session.supersede(bid, browser_session.CATEGORY, ctx.get("run_id"), qid)
    browser.handoff_member(bid, mode, device)
    browser_session.spend(bid)
    events.state(bid, "browser")
    note = W["robot_live_ready"] if how["why"] == "ready" else W["robot_member"].format(device=device)
    return {"ok": True, "id": qid, "handed": True, "deferred": False, "device": device, "mode": mode,
            "note": f"{note} {W['vault_login']}"}


def _browser_link(ctx: dict, bid: str | None, cmd: str, url: str | None) -> None:
    if not bid or cmd in ("control", "handoff", "close", "tabs") or not browser.link_needed(bid, cmd, url):
        return
    if browser.handed(bid):
        return
    from . import browser_link
    site = url or browser.page_url(bid)
    until = browser_link.denied_until(bid, site) if site else 0
    if until:
        words = browser_link.WORDS["denied"].format(site=browser_link._site_name(site), device=(
            browser_link.device_for(bid) or {}).get("name") or "?")
        raise LinkRefused(_browser_words(browser_link.denied_words(words, site, until)), "link_denied")
    try:
        started = browser.link_ahead(bid, cmd, url, initiator="robot")
    except browser.HumanInControl as e:
        raise Locked(_browser_words(e), browser.control(bid)) from None
    except browser_link.Unavailable as e:
        _link_wait(bid, site, e.code)
        until = getattr(e, "retry_at", 0) or 0
        raise BrowserTemporary(_browser_words(e), code=e.code,
                               **({"retry_at": site_limits.iso(until)} if until else {})) from None
    except browser.MemberConnecting as e:
        raise BrowserTemporary(_browser_words(e), retry_at=site_limits.iso(e.retry_at)) from None
    except browser_link.Refused as e:
        words = _link_denied(bid, site, str(e)) if e.code == "link_denied" else str(e)
        raise LinkRefused(_browser_words(words), e.code) from None
    if started:
        browser_link.clear_wait(bid, painted=False)


def _link_wait(bid: str | None, url: str, code: str) -> None:
    from . import browser_link
    if bid and code in browser_link.LINK_CODES:
        try:
            browser_link.note_wait(bid, url or (browser.frame_meta(bid) or {}).get("url") or "", code)
        except Exception as e:
            print(f"[agent-api] {bid}: the wait for the computer was not noted ({type(e).__name__})", flush=True)


def _link_denied(bid: str | None, url: str, words: str) -> str:
    """The member refused the site on their computer: remembered a while (browser_link.note_denied — the robots' next opens do not ask the computer again), and the words say until when."""
    from . import browser_link
    if not bid or not url:
        return words
    until = browser_link.note_denied(bid, url)
    return browser_link.denied_words(words, url, until)


def _wall_link_note(bid: str | None, res: dict) -> dict:
    if not bid or not res.get("climbed_from") or res.get("rung") != "residential":
        return res
    from . import browser_link, cloud_browser
    try:
        site = cloud_browser.site_of(res.get("url"))
        if not site or site not in browser_link.offer_sites(bid):
            return res
    except Exception:
        return res
    words = cloud_browser.WORDS["wall_link"].format(site=site)
    note = str(res.get("note") or "")
    return {**res, "note": f"{note} — {words}" if note else words}


def _session_deferred(bid: str, reason: str, url: str) -> None:
    if not url:
        return
    try:
        from . import browser_link
        browser_link.session_deferred(bid, url, reason)
    except Exception as e:
        print(f"[agent-api] {bid}: Browser Link not offered for a deferred session ({type(e).__name__})", flush=True)


def _link_cmd(ctx: dict, args: dict) -> dict:
    from . import autopay, browser_link, investigation, shadow
    b = _b(ctx)
    if autopay.pay_robot_of(ctx) is not None:
        raise Bad(browser_link.WORDS["robot_refused_pay"])
    if shadow._is_estimator(ctx):
        raise Bad(shadow.ESTIMATOR_ONLY.format(cmd="browser link"))
    if why := investigation.command_refusal("ask", {}, ctx):
        raise Bad(why.replace("hcb ask", "hcb browser link"))
    reason = re.sub(r"\s+", " ", str(args.get("reason") or "")).strip()[:300]
    try:
        out = browser_link.robot_link(ctx, b, str(args.get("site") or "").strip(), reason,
                                      bool(args.get("rate_limited")), _question)
    except ValueError as e:
        raise Bad(str(e)) from None
    if out.get("question"):
        _emit(ctx, "tool", f"browser link: the member is asked about {out.get('site')} (question #{out['question']})")
    return {"ok": True, **out}


class LinkRefused(Bad):

    def __init__(self, msg: str, code: str = "link_denied"):
        super().__init__(msg)
        self.detail = {**self.detail, "code": code}


def _mask_links_deep(v: Any) -> Any:
    from .sizing import mask_cart_links
    if isinstance(v, str):
        return mask_cart_links(v)
    if isinstance(v, list):
        return [_mask_links_deep(x) for x in v]
    if isinstance(v, dict):
        return {k: _mask_links_deep(x) for k, x in v.items()}
    return v


MEMORY_BUSY_WORDS = "a temporary wait, not a P34 outage: nothing was sent to P34 and your tables are not the cause"
MEMORY_BUSY_ADVICE = {
    "p34_validate": ("Run `hcb p34 validate` again in a few minutes — it waits by itself again (up to 15 minutes, "
                     "never past the menu's expiry); should the menu expire first, the app says so and the next menu "
                     "is assembled afresh. Never block the menu or the business over it, never call P34 unavailable, "
                     "never trim the tables for it."),
    "p34_fit": ("Run the same `hcb p34 fit` again in a few minutes — no fit was sent or paid for. Never block the menu "
                "or the business over it, never call P34 unavailable, never trim the tables for it."),
}
_RAM_SCRIPT_ADVICE = re.compile(r"\s*Make it fit in \$HCB_RAM_MB \(smaller chunks\)(, or try again later)?\.?\s*$")


def memory_busy(ctx: dict, cmd: str, what: str, e: Exception) -> HTTPException:
    b = _b(ctx)
    held = ram._held_off(b.get("id"))
    if held and held != "the app is stopping":
        return Bad(f"{what} was not sent: {held}")
    from . import menus
    why = _RAM_SCRIPT_ADVICE.sub("", str(e)).strip() or "the request build had to wait"
    until = None
    try:
        until = menus.send_by(menus.current(b["id"]))
    except Exception:
        pass
    retry = p34.DEFERRED_RETRY_S
    if getattr(e, "cause", "memory") == "memory":
        tool = f"{what} waits for memory on the shared host — not sent: {why}"
        err = f"{what} was not sent yet: it waits for memory on the shared host ({why}) — {MEMORY_BUSY_WORDS}"
    else:
        wait = p34.deferred_words(e)
        tool = f"{what} {wait} — not sent: {why}"
        err = (f"{what} was not sent yet: it {wait} ({why}) — a temporary wait, not a P34 outage: nothing was sent "
               "to P34")
    _emit(ctx, "tool", tool)
    cause = getattr(e, "cause", "memory")
    return HTTPException(503, headers={"Retry-After": str(int(retry))}, detail={
        "error": "memory_busy", "deferred": True, "retry_after_s": retry, "why": why, "until": until,
        "errors": [err], "advice": MEMORY_BUSY_ADVICE.get(cmd, MEMORY_BUSY_ADVICE["p34_validate"]),
        **({"cause": cause, "wait": p34.deferred_words(e)} if cause != "memory" else {})})


P34_NO_ANSWER = {
    "p34_validate": ("/validate", "P34 validate",
                     "nothing was validated or recorded, and your tables are not at fault (a big upload takes P34 "
                     "minutes to check): run `hcb p34 validate` again in a few minutes if it is still needed — "
                     "nothing to fix in your command, never in a loop, never trim or rebuild the tables for it"),
    "p34_fit": ("the fit request", "P34 fit",
                "the fit was not sent: P34 took nothing and nothing was paid for — run the same `hcb p34 fit` again "
                "in a few minutes if it is still needed (nothing to fix in your command, never in a loop); if it keeps "
                "failing, end this step with `hcb done --summary …` saying P34 did not answer"),
    "p34_context": ("the context refresh", "P34 context refresh",
                    "nothing was asked of P34 yet: run the same `hcb p34 context refresh` again in a few minutes if "
                    "it is still needed — never in a loop"),
}


def p34_no_answer(ctx: dict, cmd: str, e: httpx.TransportError) -> Temporary:
    what, name, advice = P34_NO_ANSWER[cmd]
    wait = getattr(e, "wait_s", None)
    if isinstance(e, httpx.TimeoutException):
        how = f"did not answer {what} within {wait:.0f} s" if wait else f"did not answer {what} in time"
    else:
        how = f"dropped {what} without an answer ({type(e).__name__}: {str(e)[:200] or 'no detail'})"
    _emit(ctx, "tool", f"{name}: no answer from P34 ({type(e).__name__}"
                       + (f" after {wait:.0f} s" if wait and isinstance(e, httpx.TimeoutException) else "") + ")")
    return Temporary(f"P34 {how} — {advice}")


P34_BUSY_WORDS = ("a temporary wait, not a P34 outage: P34 took nothing (no fit was sent or paid for) and your tables "
                  "are not the cause")
P34_BUSY_RETRY_S = 60


def p34_busy(ctx: dict, cmd: str, what: str, e: p34.P34Error) -> HTTPException | None:
    status = getattr(e, "status", None)
    if not isinstance(status, int) or status < 500:
        return None
    det = e.detail if isinstance(e.detail, dict) else {}
    req, name, advice = P34_NO_ANSWER[cmd]
    if status == 503 and det.get("code") == "heavy_busy":
        from . import menus
        until = None
        try:
            until = menus.send_by(menus.current(_b(ctx)["id"]))
        except Exception:
            pass
        try:
            retry = max(1, int(float(det.get("retry_after_s") or P34_BUSY_RETRY_S)))
        except (TypeError, ValueError):
            retry = P34_BUSY_RETRY_S
        why = " ".join(str(det.get("message") or "P34 is working through other large requests").split())[:300]
        _emit(ctx, "tool", f"{name}: P34 is busy with other large requests (HTTP 503 heavy_busy) — it took nothing; "
                           f"asked again in {retry} s")
        return HTTPException(503, headers={"Retry-After": str(retry)}, detail={
            "error": "p34_busy", "deferred": True, "retry_after_s": retry, "why": why, "until": until,
            "errors": [f"{what} waits its turn at P34 ({why}) — {P34_BUSY_WORDS}"],
            "advice": MEMORY_BUSY_ADVICE.get(cmd, MEMORY_BUSY_ADVICE["p34_validate"])})
    _emit(ctx, "tool", f"{name}: P34 answered HTTP {status} — it took nothing")
    return Temporary(f"P34 answered {req} with HTTP {status} ({json.dumps(e.detail, default=str)[:300]}) — {advice}")


def build_failed(ctx: dict, b: dict, what: str, e: p34.BuildFailed) -> Temporary:
    up = getattr(e, "stage", "build") == "upload"
    events.emit("error", f"{what}: the request could not be {'uploaded' if up else 'built'} — {e}",
                business_id=b["id"])
    _emit(ctx, "tool", f"{what}: " + ("its upload ended with an error" if up else
                                      "was not sent: the request could not be built"))
    if up:
        return Temporary(f"{what}: its upload ended with an error ({e}) — whether P34 received it is not known; the app "
                         "reconciles it. That is the app's failure, nothing to fix in your command: do not send it "
                         "again yourself — say so in your summary.")
    return Temporary(f"{what} was not sent: the request could not be built ({e}). That is the app's failure, nothing to "
                     "fix in your command — it is reported to the team. Run the same command again later if it is "
                     "still needed, never in a loop; if it repeats, say so in your summary.")


def submission_held(ctx: dict, b: dict, e: p34.SubmissionUnknown, lead: str = "") -> Bad:
    try:
        orchestrator.fit_submission_unknown(db.business(b["id"]) or b, e)
    except Exception as err:
        events.emit("error", f"recording the P34 submission hold failed: {type(err).__name__}: {err}",
                    business_id=b["id"])
    _emit(ctx, "tool", "P34 fit held: a submission may already have been accepted — the app reconciles it")
    return Bad(f"{lead}a P34 fit of this business is not confirmed: its upload started, but P34's acceptance never "
               f"reached the app ({str(e)[:200] or 'no detail'}) — P34 may already be fitting or billing it. Every "
               "other fit of this business is held to prevent a duplicate until it is reconciled: the app recovers "
               "P34's receipt by itself when one was kept, otherwise the member is asked to confirm it. Never submit "
               "the fit again, nor work around the hold: end this step with `hcb done --summary …` saying the fit "
               "awaits reconciliation")


@handler("p34_validate")
def p34_validate(ctx, body):
    b = _b(ctx)
    if not account.capabilities()["p34"]:
        try:
            res = p34.validate(b)
            res["note"] = "keyless public /validate (no P34 fits in local testing mode)"
            return res
        except p34.BuildDeferred as e:
            raise memory_busy(ctx, "p34_validate", "P34 /validate", e) from None
        except Exception:
            pass
        m = p34.measure(b["folder"], window=p34.window_of(b), bid=b["id"])
        fails = [c for c in m["readiness"] if c["state"] == "fail"]
        ok = not fails
        from . import senior
        kept = senior.kept_validate_warnings(((db.business(b["id"]) or b).get("meta") or {}).get("last_validate"))
        db.merge_meta(b["id"], last_validate={"at": time.time(), "ok": ok, "errors": fails, "warnings": kept,
                                              "local": True})
        split = p34.split_line(m)
        return {"ok": ok, "local_check": True, "readiness": m["readiness"],
                "note": "no P34 access in this install: structural checks only",
                **({"warnings": kept} if kept else {}), **({"settled_history": split} if split else {})}
    from . import menus, p34_context
    dec = None
    try:
        if p34_context.uses_v3(b):
            dec = p34_context.decide(b, menus.current(b["id"]), preview=True)
    except Exception:
        dec = None
    from . import business_repair
    if (dec and dec.get("role") == "reuse" and dec.get("action") == "reuse"
            and (_run_row(ctx, b) or {}).get("role") not in business_repair.ROLES):
        res = p34_context.check_menu(b, dec)
        _emit(ctx, "tool", f"P34 validate (menu only — the fit reuses P34's kept context {dec.get('context_id')}): "
                           f"{'ok' if res.get('ok') else 'NOT ok'} — {len(res.get('errors', []))} errors")
        _end_taken_back(ctx, res)
        return _with_notes(b, _with_goods(b, res))
    try:
        res = p34.validate(b)
    except ValueError as e:
        raise Bad(str(e))
    except p34.P34Error as e:
        raise p34_busy(ctx, "p34_validate", "P34 /validate", e) or Bad(f"P34 /validate: {e}") from None
    except p34.BuildDeferred as e:
        raise memory_busy(ctx, "p34_validate", "P34 /validate", e) from None
    except ram.Stopped as e:
        raise Bad(f"P34 /validate was not sent: {e}")
    except httpx.TransportError as e:
        raise p34_no_answer(ctx, "p34_validate", e) from None
    except p34.SubmissionUnknown as e:
        raise submission_held(ctx, b, e, "P34 /validate got no answer, and ") from None
    except p34.BuildFailed as e:
        raise build_failed(ctx, b, "P34 /validate", e) from None
    _emit(ctx, "tool", f"P34 validate: {'ok' if res.get('ok') else 'NOT ok'} — {len(res.get('errors', []))} errors, "
                       f"{len(res.get('warnings', []))} warnings")
    _end_taken_back(ctx, res)
    hc = _history_checks(b)
    if hc:
        res["history_checks"] = hc
    return _with_notes(b, _with_goods(b, res))


def _with_goods(b: dict, res: dict) -> dict:
    """A validate's answer with what the goods check found (goods_check.py: warnings that never change `ok`); the next check starts in the background when one is due."""
    from . import goods_check
    said = goods_check.after_validate(b)
    return {**res, "goods_check": said} if said else res


def _with_notes(b: dict, res: dict) -> dict:
    """…and with what is wrong with the notes on its columns (column_notes.py): new columns without one, columns marked `later`."""
    from . import column_notes
    said = column_notes.after_validate(b)
    return {**res, "column_notes": said} if said else res


def _history_checks(b: dict) -> list[dict]:
    try:
        ds = db.q1("SELECT measured FROM data_status WHERE business_id=?", (b["id"],)) or {}
        from . import datastream
        m = db.jload(ds.get("measured"), {}) or {}
        rows = (datastream.as_shown(b, m) or m).get("readiness") or []
    except Exception:
        return []
    return [{k: c.get(k) for k in ("check", "state", "detail")} for c in rows if isinstance(c, dict)
            and c.get("check") in (p34.DEEP_CHECK, p34.FIXED_CHECK) and c.get("state") == "warn"]


def _fit_refusal(b: dict) -> str | None:
    """Why the robot may not submit a fit at this stage."""
    from . import menus, schedule
    off = flags.run_refusal(b)
    if off:
        return ("the member switched RUN off — no P34 fits until they switch it on again; finish your data work "
                "and end with `hcb done --summary …`")
    cur = menus.current(b["id"])
    if menus.result_waits(cur):
        return menus.result_waits_words(b, cur) + " — end this run with `hcb done --summary …`"
    if menus.expired_for_fit(cur):
        return (menus.expired_fit_words(cur)
                + " — end this run with `hcb done --summary …`; the next menu is fitted afresh")
    late = (menus.too_late_to_send(b, cur, role=_fit_role(b, cur)) if cur and menus._refittable(cur)
            and account.capabilities()["p34"] and not menus.is_probe(cur) else None)
    if late:
        return (f"menu #{cur['seq']}'s P34 fit would come too late: {late} — end this run with `hcb done --summary "
                "…`; the next menu is fitted afresh")
    from . import applicability
    why = applicability.fit_refusal(b)
    if why:
        return why
    from . import cost_structure
    why = cost_structure.fit_hold(b)
    if why:
        return cost_structure.refusal_words(b, why)
    if b.get("risk_brief"):
        from . import risk, risk_step
        why = risk.fit_hold(b)
        if why:
            return risk_step.refusal_words(b, why)
    if b["stage"] == "assemble":
        from . import senior
        why = senior.prefit_pending(b)
        if why:
            return why
        from . import business_change
        c = business_change.running(b["id"])
        if c and c.get("kind") == "costs":
            ok, missing = business_change.gate(b)
            if not ok:
                return (f"{missing} — the fit goes once the history and the menu are re-assembled with the new costs; "
                        "end this run with `hcb done --summary …` when they are")
    if b["stage"] == "monitor":
        try:
            nxt = (schedule.next_label(b) or {}).get("label")
        except Exception:
            nxt = None
        return ("fits belong to a menu; the next one is " + (nxt or "not scheduled yet (`hcb schedule show`)")
                + " — end this pass with `hcb done`")
    if b["stage"] == "execute":
        m = menus.current(b["id"])
        if not m:
            last = menus.latest(b["id"])
            if last:
                return (f"menu #{last['seq']} is {menus.STATUS_WORDS.get(last['status'], last['status'])} — a new fit "
                        "belongs to the next menu: end this run with `hcb done --summary …`")
            return ("at Execute a new fit only re-fits the current menu, and no menu is open — propose from the "
                    "latest fit (`hcb trade propose`), or end with `hcb done --summary …` saying why not")
        t = db.q1("SELECT id FROM trades WHERE business_id=? AND menu_id=? AND status IN ('proposed','cart_ready') "
                  "ORDER BY id DESC LIMIT 1", (b["id"], m["id"]))
        if t or m["status"] == "proposed":
            return (f"menu #{m['seq']} already has a proposed portfolio" + (f" (#{t['id']})" if t else "")
                    + " — a new fit belongs to the next menu")
        if m["status"] != "fitted":
            return (f"menu #{m['seq']} is {menus.STATUS_WORDS.get(m['status'], m['status'])} — at Execute a re-fit is "
                    "only for a fitted menu with nothing proposed from it yet")
    return None


def _fit_role(b: dict, m: dict | None) -> str:
    try:
        from . import p34_context
        if p34_context.uses_v3(b):
            return "reuse" if p34_context.decide(b, m, preview=True)["role"] == "reuse" else "full"
    except Exception:
        pass
    return "full"


@handler("p34_fit")
def p34_fit(ctx, body):
    b = _b(ctx)
    cc = body.get("confidence_correction")
    errs = schemas.validate_confidence(cc)
    if body.get("model") not in (None, "") and not isinstance(body.get("model"), str):
        errs.append("model: a P34 model id from `hcb p34 models`")
    if errs:
        raise Bad(errs)
    cc = float(cc) if cc not in (None, "") else None
    from . import risk
    cc, conflict = risk.agent_confidence(b, cc)
    if conflict:
        raise Bad(conflict)
    refusal = _fit_refusal(b)
    if refusal:
        raise Bad(refusal)
    if not account.capabilities()["p34"]:
        return local_model.run_local_fit(b, ctx.get("run_id"), created_by="robot")
    ok, why = orchestrator.safety.allow("fit", {**b, "started": 1}, reuse=True)
    if not ok:
        raise Bad(why)
    with orchestrator._fit_lock(b["id"]):
        f = orchestrator.latest_fit(b["id"])
        if orchestrator.holds_business(f):
            raise Bad(f"fit {f['id']} is still {f['status']}; wait for it (the app follows it)")
        from . import fit_burst, instrument, menus, p34_context
        cur = menus.current(b["id"])
        mock = bool(body.get("mock"))
        if not mock:
            from . import cost_structure
            held = cost_structure.fit_hold(db.business(b["id"]) or b)
            if held:
                raise Bad(cost_structure.refusal_words(db.business(b["id"]) or b, held))
            if (db.business(b["id"]) or b).get("risk_brief"):
                from . import risk, risk_step
                held = risk.fit_hold(db.business(b["id"]) or b)
                if held:
                    raise Bad(risk_step.refusal_words(db.business(b["id"]) or b, held))
        hold = "" if mock else instrument.fit_hold(b)
        if hold:
            raise Bad(f"not sent: {hold}")
        dec = None
        capped = "" if mock else orchestrator.safety.fit_cap_reason(b["id"])
        if not mock and p34_context.uses_v3(b, body.get("model") or None):
            dmodel = body.get("model") or p34.settings(b)["p34_model"]
            pv = p34_context.decide(b, cur, model=dmodel, preview=True, cc=cc) if capped else None
            if not capped or orchestrator.allowance_spares(pv, waits=False):
                dec = p34_context.decide(b, cur, model=dmodel, record=True, cc=cc)
            if dec and dec["action"] == "hold":
                if dec.get("code") == "data_too_large":
                    raise Bad(f"not sent: {dec['why']}. That is the member's to fix — ask them with `hcb ask` (never "
                              "trim the history for it); the member's “Fit now” builds one anyway.")
                if dec.get("code") == "data_settling":
                    raise Bad(f"not sent: {dec['why']}. Nothing to change for it — add no history, backfill or "
                              "features for it: the app builds again by itself once those outcomes are in; the "
                              "member's “Fit now” builds one anyway.")
                if dec.get("code") == "data_quantity":
                    raise Bad(f"not sent: {dec['why']}. Waiting for more data will not change it: check how the "
                              "outcomes count units sold (research/OUTCOME_AUDIT.md, skills/p34-contract.md § Sales "
                              "tape) — a change belongs in a labelling pass (the labels report's methods, "
                              "research/LABELS.md or a labelling script), never in this run to make P34 trade; the "
                              "member's “Fit now” builds one anyway.")
                raise Bad(f"not sent: {dec['why']}. Change what P34 is sent (data, outcomes, features, the "
                          "description) or wait for the data to grow; the member's “Fit now” builds one anyway.")
        def allowance_refused(why: str) -> Bad:
            a = orchestrator.safety.fit_allowance(b["id"])
            auto, ends, short = orchestrator.fit_promise(b, a, menu=cur)
            return Bad(orchestrator.safety.fit_cap_refusal(a, why, to="robot", auto=auto, ends=ends, short=short,
                                                           v3=orchestrator.safety.cache_offered(b)))
        if capped and not orchestrator.allowance_spares(dec, waits=False):
            raise allowance_refused(capped)
        fw = None if mock or p34_context.skip_precheck(dec) else fit_burst.precheck(b)
        if fw:
            fit_burst.wait(b, fw)
            raise Bad(fit_burst.robot_refused(fw, b))
        try:
            res = p34.submit_fit(b, model=body.get("model") or None, mock=mock,
                                 run_id=ctx.get("run_id"), attempt=int(b["meta"].get("fit_attempt", 0)) + 1,
                                 confidence_correction=cc, created_by="robot", send_by=menus.send_by(cur),
                                 max_updates=None if mock else fit_burst.max_updates_for(b), decision=dec,
                                 full_refused=capped)
        except p34.FullRefused as e:
            raise allowance_refused(orchestrator.safety.fit_cap_reason(b["id"]) or e.why) from None
        except p34.TooLate:
            raise Bad(menus.expired_fit_words(cur) + " — the fit was not sent; end this run with `hcb done --summary "
                      "…`: the next menu is fitted afresh")
        except ValueError as e:
            raise Bad(str(e))
        except p34.P34Error as e:
            if fw := fit_burst.is_refusal(e):
                if not fit_burst.deeper_only(fw):
                    fit_burst.wait(b, fw)
                raise Bad(fit_burst.robot_refused(fw, b))
            busy = p34_busy(ctx, "p34_fit", "the P34 fit", e)
            if busy is not None:
                raise busy from None
            raise Bad(f"P34 refused the fit (HTTP {e.status}): {json.dumps(e.detail, default=str)[:4000]}")
        except p34.BuildDeferred as e:
            raise memory_busy(ctx, "p34_fit", "the P34 fit", e) from None
        except ram.Stopped as e:
            raise Bad(f"the fit was not sent: {e}")
        except p34.SubmissionUnknown as e:
            raise submission_held(ctx, b, e) from None
        except httpx.TransportError as e:
            raise p34_no_answer(ctx, "p34_fit", e) from None
        except p34.BuildFailed as e:
            raise build_failed(ctx, b, "the P34 fit", e) from None
        db.merge_meta(b["id"], fit_attempt=int(b["meta"].get("fit_attempt", 0)) + 1)
    if b["stage"] in ("assemble", "execute"):
        orchestrator.set_stage(b["id"], "fit", "the robot submitted a fit"
                               + (" (a re-fit of the current menu)" if b["stage"] == "execute" else ""),
                               fit_id=res.get("session_id"))
    return {**{k: res.get(k) for k in ("session_id", "status", "phase", "parse_report", "billing", "detail")}}


@handler("p34_status")
def p34_status(ctx, body):
    b = _b(ctx)
    sid = body.get("session")
    if sid:
        f = p34.poll(sid) or {}
        from . import calc_budget
        out = {k: f.get(k) for k in ("id", "status", "phase", "error_code", "feedback")} | {"progress": db.jload(f.get("progress"))}
        if p34.progressive(f):
            out["v2"] = calc_budget.fit_words(f)
            out["updates"] = db.jload(f.get("updates"), [])
        from . import p34_context
        if p34_context.fit_words(f)[1]:
            out["context"] = p34_context.fit_words(f)[1]
        return out
    return db.q("SELECT id, engine, model, status, phase, error_code, submitted_at FROM fits WHERE business_id=? "
                "ORDER BY submitted_at DESC LIMIT 10", (b["id"],))


@handler("p34_result")
def p34_result(ctx, body):
    f = db.q1("SELECT * FROM fits WHERE id=?", (body.get("session"),))
    if not f:
        raise Bad("unknown session")
    from . import calc_budget, outcome_bounds
    found = outcome_bounds.fit_findings(db.q1(f"SELECT {outcome_bounds.FIT_COLS} FROM fits WHERE id=?", (f["id"],)))
    plaus = ({"plausibility": found["lines"] + ([outcome_bounds.FINDING_WORDS["fix"]] if found["flagged"] else [])}
             if found and found["lines"] else {})
    from . import p34_columns
    plaus.update(p34_columns.for_fit(f["id"]))
    if f["status"] != "done":
        out = {"status": f["status"], "feedback": f.get("feedback"), **plaus}
        if p34.progressive(f):
            out["v2"] = calc_budget.fit_words(f)
            out["note"] = ("P34's v2 serves the portfolio in updates; the app takes it at the business's calculation "
                           "budget (`hcb p34 budget`) and hands it on — wait for that")
        return out
    sel = p34.selection(f)
    if p34.progressive(f):
        sel["v2"] = calc_budget.fit_words(f)
    sel["ended"] = p34.ended_by(f)
    why = p34.why_lines(f)
    if why:
        sel["p34_words"] = why
    sel.update(plaus)
    return sel


@handler("p34_budget")
def p34_budget(ctx, body):
    from . import calc_budget
    b = _b(ctx)
    action = body.get("action") or "show"
    if action == "show":
        return calc_budget.show(b)
    if action == "experiment":
        what = body.get("what")
        if what not in ("start", "skip"):
            raise Bad("hcb p34 budget experiment start | skip")
        if what == "start":
            calc_budget.start_experiment(b, "the robot")
        else:
            calc_budget.skip_experiment(b, "the robot", str(body.get("why") or ""))
        return calc_budget.robot_view(db.business(b["id"]) or b)
    if action != "set":
        raise Bad("hcb p34 budget show | set --updates N|max | --minutes N | experiment start|skip")
    raw: dict = {}
    if body.get("minutes") is not None:
        raw = {"mode": "time", "minutes": body.get("minutes")}
    elif body.get("updates") is not None:
        raw = {"mode": "progress", "updates": body.get("updates")}
    else:
        raise Bad("hcb p34 budget set --updates 3|4|5|max (wait for that many portfolio updates) or --minutes N "
                  "(stop the calculation N minutes after the fit is sent)")
    bud, errs = calc_budget.norm(raw)
    if errs:
        raise Bad(errs)
    cur = calc_budget.get(b)
    if cur.get("source") in ("member", "agent"):
        raise Bad(f"{calc_budget.source_words(cur)} chose the calculation budget ({calc_budget.short(cur)}) — never "
                  "change it over their choice; ask with `hcb ask … --holds nothing` when another one would serve the "
                  "market better")
    source = "discovery" if b["stage"] in ("define", "discover") else "robot"
    doc = calc_budget.store(b, bud, source=source, who="the robot", why=str(body.get("why") or ""),
                            optimized=bool(body.get("from_description")))
    _emit(ctx, "tool", f"calculation budget: {calc_budget.short(doc)}")
    return {"ok": True, **calc_budget.robot_view(db.business(b["id"]) or b)}


@handler("p34_context")
def p34_context_cmd(ctx, body):
    from . import p34_context
    b = _b(ctx)
    action = body.get("action") or "show"
    if not p34_context.offered(b):
        raise Bad(p34_context.WORDS["refresh_refused_v3"])
    if action == "show":
        return p34_context.robot_view(b)
    if action in ("suggest-auto", "suggest_auto"):
        if not ctx.get("run_id"):
            raise Bad(p34_context.WORDS["suggest_script"])
        why = str(body.get("why") or "").strip()
        if len(why) < 10:
            raise Bad(p34_context.WORDS["suggest_why"])
        out = p34_context.suggest_auto(b, why=why[:600], by="the robot", created_by="agent", run_id=ctx.get("run_id"))
        if not out.get("ok"):
            raise Bad(out["error"])
        _emit(ctx, "tool", f"Question #{out['id']} for the member: {p34_context.WORDS['suggest_title']} — {why[:200]}")
        return {"ok": True, "id": out["id"], "said": out["said"], **p34_context.robot_view(db.business(b["id"]) or b)}
    if action not in ("refresh", "drop"):
        raise Bad("hcb p34 context [show] | refresh --why \"…\" | drop --why \"…\" | suggest-auto --why \"…\"")
    if not p34_context.uses_v3(b):
        raise Bad(p34_context.WORDS["unreachable"])
    if not ctx.get("run_id"):
        raise Bad(p34_context.WORDS["robot_script"])
    why = str(body.get("why") or "").strip()
    if len(why) < 10:
        raise Bad(p34_context.WORDS["robot_why"])
    if action == "refresh":
        try:
            out = p34_context.refresh(b, why=why[:300], by="the robot", robot=True)
        except httpx.TransportError as e:
            raise p34_no_answer(ctx, "p34_context", e) from None
    else:
        out = p34_context.drop_current(b, why=why[:200], by="the robot", robot=True)
    if not out.get("ok"):
        raise Bad(out["error"])
    _emit(ctx, "tool", f"P34 context {action}: {out.get('said') or ''} — {why[:200]}")
    return {"ok": True, "said": out.get("said"), **p34_context.robot_view(db.business(b["id"]) or b)}


@handler("p34_refit_held")
def p34_refit_held(ctx, body):
    from . import p34_context
    if ctx.get("business_id") or ctx.get("run_id") or ctx.get("script"):
        raise Bad("hcb p34 refit-held is the operator's command (after a P34 model release) — never a robot's or a "
                  "script's: run it without HCB_BUSINESS, HCB_RUN or HCB_SCRIPT")
    model = str(body.get("model") or "").strip() or None
    out = p34_context.refit_held(model, dry_run=bool(body.get("dry_run")))
    lines = [x["line"] for x in out] or [p34_context.REFIT_LINES["none"].format(by=f" by {model}" if model else "")]
    return {"ok": True, "dry_run": bool(body.get("dry_run")), "model": model, "lines": lines,
            "businesses": [{k: v for k, v in x.items() if k != "line"} for x in out]}


@handler("p34_credits")
def p34_credits(ctx, body):
    return {"wallet": account.p34_balance(force=True), "robot_spend": account.usage_summary()}


@handler("p34_models")
def p34_models(ctx, body):
    mode = p34.shown_mode(p34.settings(ctx.get("b"))["p34_api_mode"])
    return {"models": p34.models(mode), "api_mode": mode}


def _refused_on_data(f: dict) -> str:
    code = str(f.get("error_code") or "")
    if code in p34.MODEL_DATA_FAILURES:
        if code == p34.TOO_LARGE:
            return ""
        e = p34._end(f)
        if any(p34.step_end(s, e.get("hold_cap")) == "failed" for s in e.get("steps") or []):
            return ""
        return f"it failed with {code}: {p34.MODEL_DATA_FAILURES[code]}"
    if f.get("status") != "done":
        return ""
    words = p34.refused_words(f)
    return "" if not words or p34.MODEL_DATA_FAILURES[p34.TOO_LARGE] in words else words


@handler("p34_diagnose")
def p34_diagnose(ctx, body):
    b = _b(ctx)
    side = body.get("side")
    if side not in ("self", "p34"):
        raise Bad("side must be self or p34")
    sid = body.get("session")
    f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (sid, b["id"]))
    if not f:
        raise Bad("unknown session for this business")
    refused = _refused_on_data(f) if side == "p34" else ""
    if refused:
        raise Bad(f"fit {sid}: P34 refused the history on data — {refused}. That is evidence about the history, yours "
                  "to explain: record it --side self (only a crash, a timeout, a lost task or an infrastructure failure "
                  "is P34's side).")
    db.update("fits", "id", sid, {"diagnosis_side": side, "diagnosis": body.get("explain") or "", "updated_at": time.time()})
    if side == "p34":
        orchestrator.p34_side_add(b, f)
    _emit(ctx, "tool", f"diagnosis of {sid}: {side} side — {(body.get('explain') or '')[:300]}")
    events.state(b["id"], "fits")
    return {"ok": True, "p34_side_failures": orchestrator.p34_side_count(db.business(b["id"]) or b)}


@handler("escalate")
def escalate(ctx, body):
    b = _b(ctx)
    f = db.q1("SELECT * FROM fits WHERE id=? AND business_id=?", (body.get("session"), b["id"]))
    if not f:
        raise Bad("unknown session for this business")
    live = f["status"] in p34.LIVE
    same = next((e for e in reversed(b["meta"].get("escalations") or [])
                 if (e.get("fit") == f["id"] or any(isinstance(j, dict) and j.get("fit") == f["id"]
                                                    for j in e.get("joined") or []))
                 and e.get("delivered") and (e.get("state") or "open") == "open"
                 and bool(e.get("live")) == live), None)
    if same:
        raise Bad(f"fit {f['id']} is already with the HyperC team (escalation {same.get('id') or '?'}, sent "
                  f"{max(0, round((time.time() - float(same.get('at') or time.time())) / 3600, 1))} h ago, still "
                  "open); their answer will come back to this business — do not send it again")
    if body.get("summary"):
        db.update("fits", "id", f["id"], {"diagnosis": (f.get("diagnosis") or "") + "\n\n" + body["summary"]})
        f = db.q1("SELECT * FROM fits WHERE id=?", (f["id"],))
    return orchestrator.escalate(b, f, auto=False)


PORTFOLIO_REPLACED_WORDS = {
    "done": "This proposal replaces the menu's earlier unplaced portfolio(s) {ids}: discarded, nothing was bought — no "
            "robot builds or pays their carts.",
    "kept": "It replaces portfolio #{id} too, but {why}: #{id} is discarded once nothing pays it any more (if it was "
            "paid it stays placed, and this one's cart leaves its items out).",
    "tail": "Portfolio #{tid} is the menu's one to place: propose again only to replace it.",
}


@handler("trade_propose")
def trade_propose(ctx, body):
    from . import ledger
    b = _b(ctx)
    lines = body.get("lines")
    if isinstance(lines, list):
        lines = [{k: v for k, v in ln.items() if k != "held"} if isinstance(ln, dict) else ln for ln in lines]
    errs = schemas.validate_trade_lines(lines)
    for i, ln in enumerate(lines if isinstance(lines, list) else []):
        if isinstance(ln, dict):
            _http_url(ln.get("url"), f"lines[{i}].url", errs)
            items = ln["identity"].get("items") if isinstance(ln.get("identity"), dict) else None
            for j, it in enumerate(items[:schemas.IDENTITY_ITEMS_MAX] if isinstance(items, list) else []):
                if isinstance(it, dict) and isinstance(it.get("url"), str):
                    _http_url(it.get("url"), f"lines[{i}].identity.items[{j}].url", errs)
    for u in ("checkout_url", "cart_url"):
        _http_url(body.get(u), u, errs)
    from .cleanup import parse_ts
    vu = body.get("valid_until")
    if vu not in (None, "") and parse_ts(vu) is None:
        errs.append("valid_until: unix seconds or an ISO 8601 time (when the market session this cart is for ends)")
    if body.get("fit") not in (None, "") and not isinstance(body.get("fit"), str):
        errs.append("fit: the P34 session id the lines come from")
    errs += schemas.validate_excluded(body.get("excluded"), robot=bool(ctx.get("run_id")) and not ctx.get("script"))
    if isinstance(lines, list) and isinstance(body.get("excluded"), list):
        in_cart = {str(ln["key"]) for ln in lines if isinstance(ln, dict) and ln.get("key") not in (None, "")}
        errs += [f"excluded[{i}].key: “{e['key']}” is also a line of this proposal — a row is in the cart or left "
                 "out, not both" for i, e in enumerate(body["excluded"][:500])
                 if isinstance(e, dict) and e.get("key") not in (None, "") and str(e["key"]) in in_cart]
    if isinstance(lines, list):
        from . import menus
        if body.get("test") in (None, False):
            errs += menus.late_cart_errors(b, body.get("fit"), lines)
        else:
            errs += ledger.check_lines(b, lines)
    if body.get("test") not in (None, False):
        from . import test_trades
        return test_trades.propose(ctx, b, body, lines, errs)
    if errs:
        raise Bad(errs)
    from . import portfolio_review
    why = portfolio_review.proposal_refusal(b, body.get("fit"))
    if why:
        raise HTTPException(409, {"errors": [why]})
    from . import sizing
    lines, n_cart_urls = sizing.clean_line_urls(lines, {"cart_url": body.get("cart_url"),
                                                        "checkout_url": body.get("checkout_url")})
    url_warning = sizing.LINE_URL_DROPPED.format(n=n_cart_urls, s="s" if n_cart_urls != 1 else "",
                                                 were="were" if n_cart_urls != 1 else "was") if n_cart_urls else ""
    if url_warning:
        _emit(ctx, "tool", url_warning)
    named_errs: list[str] = []
    try:
        from . import own_lines
        named_errs = own_lines.named_missing(b, lines)
        if not named_errs:
            lines = own_lines.fill_identity(b, lines)
    except Exception as e:
        _emit(ctx, "error", f"trade propose: the items of its lines were not filled: {e}")
    if named_errs:
        raise Bad(named_errs)
    fit = body.get("fit") or None
    netted: dict | None = None
    try:
        from . import held_net
        netted = held_net.net(b, lines, fit=fit)
    except Exception as e:
        _emit(ctx, "error", f"trade propose: the held units could not be counted ({type(e).__name__}: {str(e)[:200]})"
                            " — held keys are refused whole")
        held_errs = ledger.check_lines(b, lines)
        if held_errs:
            raise Bad(held_errs)
    if netted and netted["cuts"]:
        if not netted["lines"]:
            raise Bad(held_net.all_held(netted))
        if body.get("checkout_url") or body.get("cart_url"):
            raise Bad(held_net.refusal(netted))
    if netted:
        lines = netted["lines"]
    same = db.q1("SELECT id FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND created_at>? "
                 "AND COALESCE(fit_id,'')=? AND lines=? AND COALESCE(checkout_url,'')=? AND COALESCE(cart_url,'')=? "
                 "AND COALESCE(CASE WHEN json_valid(meta) THEN json_extract(meta, '$.valid_until') END, '')=? "
                 "ORDER BY id DESC LIMIT 1",
                 (b["id"], time.time() - 86400, fit or "", db.jdump(lines), body.get("checkout_url") or "",
                  body.get("cart_url") or "", vu if vu not in (None, "") else ""))
    if same:
        out = {"ok": True, "id": same["id"], "stored": "unchanged",
               "note": f"Portfolio #{same['id']} with exactly these lines is already proposed — nothing new was "
                       "stored. Change the lines (or the cart link) to propose another one."}
        try:
            from . import sizing
            out.update(sizing.on_proposed(b, same["id"], run_id=ctx.get("run_id"), applied=False)["reply"])
        except Exception as e:
            _emit(ctx, "error", f"trade #{same['id']}: its size was not read: {e}")
        if url_warning:
            out["warnings"] = [*(out.get("warnings") or []), url_warning]
        again = held_net.reply(netted, same["id"]) if netted else {}
        if again:
            out["held_netted"] = again["held_netted"]
            out["warnings"] = [*(out.get("warnings") or []), again["held_warning"]]
        return out
    capital = sum(float(l.get("qty") or 0) * float(l.get("unit_cost") or 0) for l in lines)
    exp = sum(float(l.get("expected_profit") or 0) for l in lines)
    tmeta: dict[str, Any] = {"valid_until": vu} if vu not in (None, "") else {}
    hn = held_net.meta(netted) if netted else None
    if hn:
        tmeta["held_net"] = hn
    from . import portfolio_confidence
    evidence = portfolio_confidence.receipt(b["id"], fit, lines)
    review = portfolio_review.trade_review(b, fit)
    if review:
        tmeta["review"] = review
    review_critical = bool(review) and review.get("verdict") == "critical"
    tid = db.insert("trades", {"business_id": b["id"], "fit_id": fit,
                               "fit_confidence": db.jdump(evidence) if fit else None,
                               "status": "cart_ready" if body.get("checkout_url") else "proposed",
                               "title": body.get("title") or f"{len(lines)} lines from {fit or 'manual'}",
                               "lines": db.jdump(lines), "capital": capital, "expected_profit": exp,
                               "cart_url": body.get("cart_url"), "checkout_url": body.get("checkout_url"),
                               "note": body.get("note") or "", "created_at": time.time(), "updated_at": time.time(),
                               "meta": db.jdump(tmeta)})
    out: dict[str, Any] = {"ok": True, "id": tid, "stored": "applied"}
    try:
        out.update(_proposal_links(ctx, b, tid, fit, body.get("excluded") or [],
                                   held_rows=(netted or {}).get("dropped") or [], stored=lines))
    except Exception as e:
        _emit(ctx, "error", f"trade #{tid}: its menu and left-out items were not recorded: {e}")
    from . import portfolio
    rep = portfolio.retire_replaced(b, tid)
    if rep["replaced"] or rep["kept"]:
        out["replaced"] = rep["replaced"]
        W = PORTFOLIO_REPLACED_WORDS
        said = [W["done"].format(ids=", ".join(f"#{i}" for i in rep["replaced"]))] if rep["replaced"] else []
        said += [W["kept"].format(id=k["id"], why=k["why"]) for k in rep["kept"]]
        out["warnings"] = [*(out.get("warnings") or []), " ".join([*said, W["tail"].format(tid=tid)])]
        _emit(ctx, "tool", f"trade #{tid} replaces the menu's earlier ready portfolio(s) "
                           + ", ".join(f"#{i}" for i in [*rep["replaced"], *(k["id"] for k in rep["kept"])]))
    net_reply = held_net.reply(netted, tid) if netted else {}
    _emit(ctx, "tool", f"trade #{tid} proposed: {len(lines)} lines, capital {capital:.2f}, expected profit {exp:.2f}"
          + (f"; {len(netted['cuts'])} line(s) netted against {netted['units']} held unit(s)" if net_reply else "")
          + (f"; {out['held_left_out']} held item(s) left out" if out.get("held_left_out") else ""))
    sz: dict = {}
    try:
        from . import sizing
        sz = sizing.on_proposed(b, tid, run_id=ctx.get("run_id"))
    except Exception as e:
        _emit(ctx, "error", f"trade #{tid}: its size was not checked: {e}")
    out.update(sz.get("reply") or {})
    if net_reply:
        out["held_netted"] = net_reply["held_netted"]
        out["warnings"] = [*(out.get("warnings") or []), net_reply["held_warning"]]
    shared = sizing.note_overlap(b, tid)
    if shared:
        out["warnings"] = [*(out.get("warnings") or []), *[
            f"{s['n']} of these items are also in “{s['name']}”'s ready portfolio #{s['trade_id']} on the same market "
            "account — the member places each item once" for s in shared]]
    if url_warning:
        out["warnings"] = [*(out.get("warnings") or []), url_warning]
    ready_member = portfolio_review.WORDS["ready_late" if review.get("late") else "ready_member"] \
        if review_critical else ""
    if sz.get("notify"):
        level, text = sz["notify"]
        if review_critical:
            level, text = "warn", text.rstrip().rstrip(".") + ready_member + "."
        db.notify(b["id"], level, text)
    else:
        db.notify(b["id"], "warn" if review_critical else "success",
                  f"“{b['name']}”: a trade is ready for you ({len(lines)} lines, {capital:.2f} capital)" + ready_member
                  + (" — open the cart to pay." if body.get("checkout_url") else ".")
                  + (f" It replaces portfolio {', '.join(f'#{i}' for i in rep['replaced'])} (discarded)."
                     if rep["replaced"] else ""))
    events.state(b["id"], "trades")
    events.state(b["id"], "portfolios")
    return out


def _proposal_links(ctx: dict, b: dict, tid: int, fit: str | None, robot_excluded: list,
                    held_rows: list | None = None, stored: list | None = None) -> dict:
    from . import attempts, label_issues, ledger, menus
    link = menus.link_trade(b, tid, fit) or {}
    if not fit:
        from . import portfolio_confidence
        linked = db.q1("SELECT attempt_id FROM trades WHERE id=?", (tid,))
        if linked and linked.get("attempt_id"):
            data = portfolio_confidence.receipt(b["id"], None, stored, linked["attempt_id"])
            db.x("UPDATE trades SET fit_confidence=? WHERE id=? AND fit_confidence IS NULL", (db.jdump(data), tid))
    fid = None
    if fit and db.q1("SELECT 1 FROM fits WHERE id=? AND business_id=? AND status='done'", (fit, b["id"])):
        fid = fit
    elif link.get("menu_id"):
        a = db.q1("SELECT a.fit_id FROM fit_attempts a JOIN fits f ON f.id=a.fit_id WHERE a.menu_id=? AND "
                  "f.status='done' ORDER BY a.seq DESC LIMIT 1", (link["menu_id"],))
        fid = a["fit_id"] if a else None
    sel = attempts._selection(fid) if fid else None
    selected = [str(r["key"]) for r in (sel or {}).get("rows") or [] if r.get("key") not in (None, "")]
    ordered = {str(ln.get("key")) for ln in stored or [] if isinstance(ln, dict) and ln.get("key") not in (None, "")}
    rows = [dict(r) for r in held_rows or [] if isinstance(r, dict) and r.get("key") not in (None, "")]
    seen = {str(r["key"]) for r in rows}
    held = [h for h in ledger.excluded_for(b, selected) if str(h["key"]) not in ordered and str(h["key"]) not in seen]
    rows += [{"key": str(h["key"]), "why": h.get("why") or "held", "reason": "already held", "since": h.get("since"),
              "qty": h.get("qty"), "position_id": h.get("position_id"), "trade_id": h.get("trade_id"),
              "business_id": h.get("business_id"), "label": h.get("label") or "Held"} for h in held]
    seen = {r["key"] for r in rows}
    n_held = len(rows)
    found: list[dict] = []
    for e in robot_excluded:
        k = str(e["key"])
        if k not in seen:
            seen.add(k)
            reason = str(e["reason"]).strip()[:300]
            row = {"key": k, "why": "robot", "reason": reason, "label": f"Left out by the robot — {reason}"}
            if e.get("kind"):
                row["kind"] = e["kind"]
            d = None
            if label_issues.classify(e):
                try:
                    d = label_issues.record_defect(b, e, trade_id=tid, menu_id=link.get("menu_id"),
                                                   run_id=ctx.get("run_id"), notify=False)
                except Exception as ex:
                    _emit(ctx, "error", f"trade #{tid}: `{k}` was not recorded as a data defect: {ex}")
            if d and d["state"] != "dismissed":
                row["defect"] = d["seq"]
                row["label"] = label_issues.WORDS["excluded_defect"].format(seq=d["seq"], reason=reason)
            if d:
                found.append({**d, "key": k})
            rows.append(row)
    if rows:
        db.x("UPDATE trades SET excluded=? WHERE id=? AND business_id=?", (db.jdump(rows), tid, b["id"]))
    with db._write_lock:
        funnel = (db.business(b["id"]) or {}).get("meta", {}).get("funnel")
        funnel = dict(funnel) if isinstance(funnel, dict) else {}
        reasons = dict(funnel.get("reasons")) if isinstance(funnel.get("reasons"), dict) else {}
        if n_held or "already held" in reasons:
            if n_held:
                reasons["already held"] = n_held
            else:
                reasons.pop("already held", None)
            db.merge_meta(b["id"], funnel={**funnel, "reasons": reasons, "at": funnel.get("at") or time.time()})
    try:
        label_issues.tell_defects(b, found, tid)
    except Exception as ex:
        _emit(ctx, "error", f"trade #{tid}: the member was not told of its data defects: {ex}")
    out = {"menu_id": link.get("menu_id"), "attempt_id": link.get("attempt_id"), "held_left_out": n_held,
           "excluded": len(rows)}
    out.update(label_issues.propose_reply(found))
    return out


@handler("trade_commit")
def trade_commit(ctx, body):
    from . import portfolio
    b = _b(ctx)
    if db.get_setting("demo_mode", False):
        raise Bad("demo mode: never commit a trade — leave it as a proposal with the checkout link")
    from . import sizing
    refusal = sizing.commit_refusal(b, _int(body.get("id")), ctx.get("run_id"), body.get("size"))
    if refusal:
        raise Bad(refusal)
    tid = _int(body.get("id"))
    if tid is None:
        raise Bad("id: the portfolio number (`hcb trade list`)")
    sig = body.get("size")
    sig = sig.strip() if isinstance(sig, str) else sig
    if sig not in (None, "") and not (isinstance(sig, str) and re.fullmatch(r"[0-9a-f]{12}", sig)):
        raise Bad("size: the SIG you paid — the `sig` of the `hcb trade size --id N` that said ready_to_pay (12 hex "
                  "characters)")
    flagged = body.get("paid_in_browser")
    if flagged not in (None, True, False):
        raise Bad("paid_in_browser: true (--paid-in-browser: the app's pay robot paid it in the business's browser)")
    out = portfolio.apply_op(tid, "commit", {**({"sig": sig} if sig else {}),
                                             **({"paid_in_browser": True} if flagged else {})},
                             who="robot", bid=b["id"], run_id=ctx.get("run_id"))
    from . import autopay
    browser_paid = bool(flagged) or autopay.pay_robot_of(ctx) == tid
    _emit(ctx, "tool", f"trade #{tid} committed by the robot (autopilot" +
          (", paid in the browser with the checkout code — no money charged)" if browser_paid else ")"))
    return out


@handler("trade_list")
def trade_list(ctx, body):
    from . import portfolio, sizing, test_trades
    from . import own_lines
    bid = _b(ctx)["id"]
    rows = db.q("SELECT * FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 50", (bid,))
    for r in rows:
        r["placed"] = ([{"key": str(ln.get("key")), "qty": ln.get("qty")} for ln in portfolio.placement_lines(
            portfolio._parse(r))] if sizing.is_placed(r) else None)
        if r["placed"]:
            kept = own_lines.placed_view(bid, r["id"])
            for e in r["placed"]:
                k = kept.get(e["key"])
                if k and (k["items"] or k["identity"] == "exact"):
                    e["items"], e["identity"] = k["items"], k["identity"]
            fills = own_lines.own_fill_ids(bid, r["id"])
            if fills:
                r["own_fill_ids"] = fills
        if test_trades.is_test(r):
            r["test"] = True
        r["lines"] = db.jload(r["lines"], [])[:50]
    return rows


@handler("position_upsert")
def position_upsert(ctx, body):
    from . import ledger
    b = _b(ctx)
    if isinstance(body.get("positions"), list):
        items = body["positions"]
    elif "position" in body:
        items = [body.get("position")]
    else:
        raise Bad("positions: a list of positions (`hcb position upsert --file pos.json`), or position: one object")
    errs = []
    for f in ("source", "note"):
        if body.get(f) not in (None, "") and not isinstance(body.get(f), str):
            errs.append(f"{f}: text")
    if errs:
        raise Bad(errs)
    out = ledger.upsert(b, items, source=body.get("source") or "hcb", complete=bool(body.get("complete")),
                        allow_empty=bool(body.get("allow_empty")), allow_mass_close=bool(body.get("allow_mass_close")),
                        note=body.get("note") or "")
    _emit(ctx, "tool", f"positions updated: {len(items)}" + (" (complete snapshot)" if body.get("complete") else "")
          + (f", {out['closed']} closed" if out.get("closed") else "")
          + (f", {len(out['warnings'])} warning(s)" if out.get("warnings") else ""))
    return {**out, "n": len(items)}


@handler("position_list")
def position_list(ctx, body):
    return db.q("SELECT * FROM positions WHERE business_id=? ORDER BY updated_at DESC", (_b(ctx)["id"],))


@handler("cadence_recommend")
def cadence_recommend(ctx, body):
    b = _b(ctx)
    every = body.get("every") or ""
    if not scheduler_scripts.parse_every(every):
        raise Bad("every: e.g. 15m, 2h, 1d, weekly")
    from . import schedule
    db.update_business(b["id"], recommended_cadence=every, cadence_reason=body.get("why") or "")
    if schedule.current(b["id"]) is not None:
        _emit(ctx, "tool", f"recommended cadence: {every} (kept as advice: the schedule times the menus)")
        events.state(b["id"], "business")
        return {"ok": True, "stored": "advice",
                "note": "This business follows its saved schedule; the cadence is not used. To change when menus "
                        "run: `hcb schedule show`, then `hcb schedule set --file … --note …` (a change to the "
                        "member's schedule is a proposal they apply)."}
    if not scheduler_scripts.parse_every(b["cadence"] or ""):
        db.update_business(b["id"], cadence=every, next_cycle_at=None)
    _emit(ctx, "tool", f"recommended cadence: {every} — {body.get('why') or ''}")
    events.state(b["id"], "business")
    return {"ok": True}


@handler("funnel_report")
def funnel_report(ctx, body):
    b = _b(ctx)
    errs = schemas.validate_funnel(body)
    if errs:
        raise Bad(errs)
    db.merge_meta(b["id"], funnel={k: body.get(k) for k in ("universe", "prefiltered", "scored", "selected", "reasons")}
                  | {"at": time.time()})
    events.state(b["id"], "trades")
    return {"ok": True}


@handler("description_propose")
def description_propose(ctx, body):
    b = _b(ctx)
    text = body.get("text") or ""
    if len(text.strip()) < 100:
        raise Bad("text: the full proposed description (≥100 characters)")
    from . import descriptions
    out = descriptions.propose(b, text, body.get("why") or "", who="robot", run_id=ctx.get("run_id"))
    done = f"applied ({out.get('rule') or 'setup'})" if out.get("applied") else "proposed"
    _emit(ctx, "tool", f"description change {done}: {body.get('why') or ''}")
    note = out.get("note") or "The member reviews and applies it; applied, it reaches P34 at the next fit."
    if out.get("held"):
        note += (" Your proposal was the working copy itself: business_description.md is P34's text again and your "
                 "change waits only as this proposal. Next time write the whole proposed text to a draft file (e.g. "
                 "research/description_draft.md) and propose that — never edit business_description.md for it.")
    return {"ok": True, "note": note, "warnings": out["warnings"], "applied": bool(out.get("applied"))}


@handler("param_set")
def param_set(ctx, body):
    b = _b(ctx)
    name = body.get("name")
    if name not in schemas.PARAM_KEYS:
        raise Bad(f"name must be one of {schemas.PARAM_KEYS}")
    from . import descriptions
    run = db.q1("SELECT * FROM runs WHERE id=?", (ctx["run_id"],)) if ctx.get("run_id") else None
    nb = set_params(b["id"], {name: body.get("value") or ""}, who="robot", promote=False, run=run)
    _emit(ctx, "tool", f"parameter {schemas.PARAM_LABELS[name]} = {body.get('value')} ({body.get('why') or ''})")
    pend = descriptions.pending(nb)
    out = {"ok": True}
    if pend is not None:
        out.update(note=descriptions.pending_words(nb), warnings=list(pend.get("warnings") or []))
    return out


@handler("memory_add")
def memory_add(ctx, body):
    b = _b(ctx)
    text = (body.get("text") or "").strip()
    if not text:
        raise Bad("text is required")
    p = pathlib.Path(b["folder"]) / "memory" / "MEMORY.md"
    p.parent.mkdir(exist_ok=True)
    with open(p, "a") as fh:
        fh.write(f"- {time.strftime('%Y-%m-%d')} {text}\n")
    _emit(ctx, "tool", f"memory + {text[:200]}")
    return {"ok": True}


@handler("memory_show")
def memory_show(ctx, body):
    p = pathlib.Path(_b(ctx)["folder"]) / "memory" / "MEMORY.md"
    return {"text": p.read_text() if p.exists() else ""}


@handler("skill_write")
def skill_write(ctx, body):
    b = _b(ctx)
    name = re.sub(r"[^a-z0-9-]+", "-", (body.get("name") or "").lower()).strip("-")
    text = body.get("text") or ""
    if not name or len(text) < 40:
        raise Bad("name and a skill text (≥40 characters) are required")
    d = pathlib.Path(b["folder"]) / "skills" / "own"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text(text)
    write_agents_md(db.business(b["id"]))
    _emit(ctx, "tool", f"skill written: skills/own/{name}.md")
    return {"ok": True, "path": f"skills/own/{name}.md"}


@handler("skill_list")
def skill_list(ctx, body):
    from .businesses import skill_index
    return [{"path": p, "about": d} for p, d in skill_index(pathlib.Path(_b(ctx)["folder"]))]


@handler("subtask_spawn")
def subtask_spawn(ctx, body):
    b = _b(ctx)
    role = body.get("role") or "research"
    if role not in ("research", "data_monitor", "trade_monitor"):
        raise Bad("role: research | data_monitor | trade_monitor")
    prompt = (body.get("prompt") or "").strip()
    if len(prompt) < 20:
        raise Bad("prompt: a self-contained instruction (≥20 characters)")
    rid = orchestrator.queue_subtask(b, role, body.get("title") or role,
                                     "You are a parallel sub-robot of this business.\n\n" + prompt
                                     + "\n\nEnd with `hcb done --summary` or `hcb blocked`.")
    if not rid:
        raise Bad(f"a {role} sub-robot is already running")
    return {"ok": True, "run_id": rid}


def _bundle(b: dict, d: str) -> tuple[pathlib.Path, list[str]]:
    from . import publishing
    return publishing.bundle(b, d)


@handler("market_check")
def market_check(ctx, body):
    from . import publishing
    return publishing.robot_check(ctx, body)


@handler("market_publish")
def market_publish(ctx, body):
    from . import publishing
    return publishing.robot_publish(ctx, body)


CHECK_TOLD = "check_told"


def _validate_before_end(ctx: dict, run: dict) -> str | None:
    try:
        if run.get("kind") != "main" or run.get("stage") != "assemble":
            return None
        b = db.business(run["business_id"])
        if not b or b["stage"] != "assemble" or not flags.run_on(b):
            return None
        from . import applicability, menus, prompts, risk_step
        if risk_step.is_paths_run(run) or risk_step.is_step_run(run) or risk_step.in_assess(run, b):
            return None
        if not menus.current(b["id"]):
            return None
        changed = orchestrator.tables_changed_after_validate(b) if run.get("signal") != "done" else None
        if changed:
            _emit(ctx, "tool", f"{changed['file']} changed after the last successful validate: the robot was asked to "
                               "validate again before it ends")
            return prompts.validate_before_end(changed)
        missing = applicability.recheck_due(b) if not (db.jload(run.get("meta"), {}) or {}).get(CHECK_TOLD) else None
        if not missing or orchestrator.exit_check(b)[1] != missing:
            return None
        db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.' || ?, 1) "
             "WHERE id=?", (CHECK_TOLD, run["id"]))
        _emit(ctx, "tool", "the pipeline check is out of date: the robot was asked to record it again before it ends")
        return prompts.check_before_end(missing)
    except Exception:
        return None


def _end_taken_back(ctx: dict, res: dict) -> None:
    try:
        if not res.get("ok") and ctx.get("run_id"):
            db.x("UPDATE runs SET signal=NULL, signal_reason=NULL WHERE id=? AND kind='main' AND stage='assemble' AND "
                 "status='running' AND signal='done'", (ctx["run_id"],))
    except Exception:
        pass


@handler("done")
def done(ctx, body):
    rid = ctx.get("run_id")
    if not rid:
        raise Bad("no run (HCB_RUN) to finish")
    summary = (body.get("summary") or "").strip()
    if not summary:
        raise Bad("summary is required: one or two sentences for the member")
    from . import sizing
    summary = sizing.mask_cart_links(summary)
    run = db.q1("SELECT id, kind, role, stage, title, signal, meta, business_id, created_at FROM runs WHERE id=?",
                (rid,)) or {}
    repair = _monitor_repair(run)
    if repair:
        row = db.q1("SELECT * FROM monitors WHERE id=? AND business_id=?", (repair["monitor"], run["business_id"]))
        if row and row.get("ram_repair") and db.jload(row["ram_repair"], {}).get("incident") == repair["incident"]:
            raise Bad(f"monitor {row['name']} still needs a measured successful run. Verify the actual repair "
                      "or report the blocker with hcb blocked.")
    if run.get("signal") == "blocked" and (run.get("role") or "").partition(":")[0] in \
            orchestrator.SUBTASK_QUESTION_ROLES:
        _emit(ctx, "message", f"✔ {summary}")
        return {"ok": True, "note": "This run already reported it is blocked — that stays its ending (the member reads "
                                    "your explanation). Now end your turn."}
    db.update("runs", "id", rid, {"signal": "done", "summary": summary[:2000],
                                  "signal_reason": sizing.mask_cart_links(body.get("next") or "")[:1000]})
    _emit(ctx, "message", f"✔ {summary}")
    return {"ok": True, "note": _validate_before_end(ctx, run)
            or "Now end your turn — stop working; the supervisor decides the next step."}


@handler("blocked")
def blocked(ctx, body):
    rid = ctx.get("run_id")
    reason = body.get("reason")
    if reason not in ("cant", "need_user", "waiting_data", "no_usable_data"):
        raise Bad("reason: cant | need_user | waiting_data | no_usable_data")
    explain = (body.get("explain") or "").strip()
    errs = [] if len(explain) >= 20 else ["explain: a plain-English explanation for a non-engineer (≥20 characters)"]
    from .cleanup import parse_ts
    retry_raw = body.get("retry_at")
    retry_at = parse_ts(retry_raw) if retry_raw not in (None, "") else None
    if retry_raw not in (None, ""):
        if reason not in ("waiting_data", "no_usable_data"):
            errs.append("retry_at: only with --reason waiting_data or no_usable_data")
        elif retry_at is None:
            errs.append("retry_at: an ISO 8601 time or unix seconds — when enough data will be there")
        elif retry_at <= time.time():
            errs.append("retry_at: a time in the future")
    if errs:
        raise Bad(errs)
    from . import sizing
    explain = sizing.mask_cart_links(explain)
    if rid:
        db.update("runs", "id", rid, {"signal": "blocked", "signal_reason": reason, "summary": explain[:4000]})
        if retry_at:
            db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.retry_at', ?) "
                 "WHERE id=?", (float(retry_at), rid))
    _emit(ctx, "message", f"⛔ blocked ({reason}): {explain}")
    return {"ok": True, "note": "Now end your turn."}
