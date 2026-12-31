"""HTTP surface: the web UI, its JSON API, the SSE thinking stream, and the robots' agent API."""
from __future__ import annotations

import asyncio
import collections
import inspect
import ipaddress
import json
import math
import os
import pathlib
import re
import threading
import time
import traceback
from typing import Any

import fastapi.routing
import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import (account, agent_api, agents, browser, businesses, cleanup, codex_runner, config, connect, db, demo,
               events, history, hyperc_answers, llm, markets, navigator, ops, orchestrator, outbound, p34, ram,
               reconcile, safety, schemas, support, ui_slot, vault)
from . import attempts, contract, datastream, label_balance, ledger, menus, portfolio, schedule, workflow
from . import flags
from . import state_view
from . import browser_link
from . import account_menu
from . import browser_logins
from . import signin
from . import phonebox
from . import signin_runner
from . import task_views
from . import member_tasks, member_asks
from . import explain
from . import portfolio_review
from . import bizproc_tasks
from . import action_alerts
from . import exit_content, listing_hosting
from . import question_review
from . import fit_window
from . import calc_budget
from . import p34_context
from . import deep_step
from . import label_policy
from . import sizing
from . import placing
from . import autopay
from . import archive, footprint
from . import shadow
from . import improvements
from . import risk_backfill
from . import datatotals
from . import watch
from . import projections
from . import dashboard
from . import market_setup
from . import caller
from . import labels
from . import predictions, prediction_recalculation
from . import label_issues
from . import applicability
from . import scheme
from . import instrument
from . import secretscan
from . import descriptions
from . import answer_router
from . import history_menus, menu_items
from . import line_view
from . import regroup
from . import analyst
from . import maintenance
from . import robot_models
from . import appstore, hub_store
from . import market_buy, market_updates, pack_install
from . import outcomes_share, publishing
from . import app_access
from . import tier
from . import data_clean
from . import builder_invites
from . import byom_drafts
from . import daily_ideas
from . import earnings_report
from . import hub_commands
from . import licensing
from . import positions_book
from . import portfolio_tasks
from . import weekplan
from . import cloud_browser
from . import browser_session
from . import ugs, ugs_builder, ugs_ingress
from . import browser_access, connection_ask, connection_page, connections, own_address
from . import registration_run
from . import bizchat_gate


def _bizchat():
    try:
        from . import bizchat
        return bizchat
    except Exception as e:
        print(f"[bizchat] the Business chat is not loaded: {type(e).__name__}: {e}", flush=True)
        return None


def _refuse_secret(**texts) -> None:
    values = None
    for field, text in texts.items():
        if isinstance(text, str) and text.strip():
            values = secretscan.own_values() if values is None else values
            why = secretscan.refusal(text, field, values=values)
            if why:
                raise HTTPException(422, why)

def _refuse_secret_lines(field: str, new: Any, old: str) -> None:
    if not isinstance(new, str) or not new.strip():
        return
    kept, values = set((old or "").splitlines()), None
    for i, line in enumerate(new.splitlines(), 1):
        if not line.strip() or line in kept:
            continue
        values = secretscan.own_values() if values is None else values
        why = secretscan.refusal(line, f"{field} (line {i})", values=values)
        if why:
            raise HTTPException(422, why)


STATIC = pathlib.Path(__file__).parent / "static"
PREFIX_RE = re.compile(r"^/s/([A-Za-z0-9_-]{16,128})/app(?=/|$)")
_gw_cache: dict[str, Any] = {"at": 0.0, "tokens": {}}

import contextlib


def _refresh_manuals() -> None:
    for b in db.businesses():
        businesses.refresh_agent_files(b)


@contextlib.asynccontextmanager
async def lifespan(_app):
    from . import robot_limits
    import threading
    codex_runner.catch_stop_signals()
    try:
        labels.refresh_deeper_questions()
    except Exception as e:
        events.emit("error", f"Could not refresh deeper labelling questions: {type(e).__name__}: {e}")
    limits = robot_limits.Monitor()
    limits.start()
    try:
        from . import bot as _bot
        _bot.start()
    except Exception as e:
        print(f"[bot] the HyperC Bot loop did not start: {type(e).__name__}: {e}", flush=True)
    try:
        chat = _bizchat()
        if chat is not None:
            chat.start()
    except Exception as e:
        print(f"[bizchat] the Business chat's loop did not start: {type(e).__name__}: {e}", flush=True)
    from . import portfolio_confidence
    threading.Thread(target=portfolio_confidence.backfill, daemon=True, name="portfolio-confidence").start()
    threading.Thread(target=attempts.backfill_cutoffs, daemon=True, name="fit-attempt-cutoffs").start()
    threading.Thread(target=_refresh_manuals, daemon=True, name="manuals").start()
    cloud_browser.sweep_async(set(), force=True)
    try:
        cloud_browser.migrate_site_names()
    except Exception as e:
        print(f"[cloud-browser] site rows not named anew: {type(e).__name__}", flush=True)
    try:
        browser_link.warm()
    except Exception as e:
        print(f"[browser-link] not warmed: {type(e).__name__}", flush=True)
    try:
        yield
    finally:
        try:
            from . import bot as _bot
            _bot.stop()
        except Exception:
            pass
        try:
            chat = _bizchat()
            if chat is not None:
                chat.stop()
        except Exception:
            pass
        limits.close()
        connections.stop()
        codex_runner.stop_all()
        ugs.stop_all()
        try:
            from . import execution
            execution.stop_all()
        except Exception:
            pass
        bizproc_ops.stop_all()
        ram.host_shutdown()
        await asyncio.to_thread(browser.shutdown, browser.SHUTDOWN_S)


def _endpoint_context(orig):
    def context(func):
        try:
            return {"file": func.__code__.co_filename, "line": inspect.unwrap(func).__code__.co_firstlineno,
                    "function": func.__name__}
        except AttributeError:
            return orig(func)
    return context


if hasattr(fastapi.routing, "_extract_endpoint_context"):
    fastapi.routing._extract_endpoint_context = _endpoint_context(fastapi.routing._extract_endpoint_context)

app = FastAPI(title="HyperC Business Builder", version=config.VERSION, docs_url=None, redoc_url=None, lifespan=lifespan)
from . import feedback

app.include_router(agent_api.router)
app.include_router(feedback.router)
for _m in (support, history, ops, agents, connect, cleanup, flags):
    app.include_router(_m.router)
WORKFLOW_MODULES = (contract, datastream, schedule, menus, attempts, portfolio, ledger, workflow)
for _m in WORKFLOW_MODULES:
    app.include_router(_m.router)
    _m.register_agent_commands()
app.include_router(fit_window.router)
app.include_router(calc_budget.router)
app.include_router(p34_context.router)
app.include_router(deep_step.router)
app.include_router(label_policy.router)
app.include_router(archive.router)
app.include_router(portfolio_review.router)
app.include_router(action_alerts.router)
app.include_router(explain.router)
app.include_router(shadow.router)
shadow.register_agent_commands()
app.include_router(improvements.router)
app.include_router(datatotals.router)
app.include_router(watch.router)
app.include_router(labels.router)
app.include_router(label_issues.router)
labels.register_agent_commands()
from . import audit_watch
app.include_router(audit_watch.router)
audit_watch.register_agent_commands()
from . import outcome_choice
from . import outcome_own
from . import test_trades
from . import investigation
investigation.register_agent_commands()
from . import item_investigations
app.include_router(item_investigations.router)
item_investigations.register_agent_commands()
try:
    _chat_mod = _bizchat()
    if _chat_mod is not None:
        app.include_router(_chat_mod.router)
        from . import bizchat_tasks as _chat_tasks
        app.include_router(_chat_tasks.router)
        from . import bizchat_exit as _chat_exit
        app.include_router(_chat_exit.router)
        from . import documents
        app.include_router(documents.router)
except Exception as _e:
    print(f"[bizchat] the Business chat's routes are not served: {type(_e).__name__}: {_e}", flush=True)
from . import scout_api
app.include_router(scout_api.router)
app.include_router(applicability.router)
applicability.register_agent_commands()
app.include_router(scheme.router)
scheme.register_agent_commands()
app.include_router(instrument.router)
instrument.register_agent_commands()
from . import grouping_check
grouping_check.register_agent_commands()
app.include_router(grouping_check.router)
from . import cost_structure
app.include_router(cost_structure.router)
cost_structure.register_agent_commands()
from . import recon
recon.register_agent_commands()
from . import competition
app.include_router(competition.router)
competition.register_agent_commands()
from . import outcome_bounds
outcome_bounds.register_agent_commands()
from . import goods_check
goods_check.register_agent_commands()
from . import p34_columns
p34_columns.register_agent_commands()
from . import forecast
forecast.register_agent_commands()
from . import risk
risk.register_routes(app)
from . import execution
app.include_router(execution.router)
execution.register_agent_commands()
from . import bizproc, bizproc_code, bizproc_flow, bizproc_money, bizproc_ops, bizproc_partner
from . import bizproc_robot, bizproc_sync, bizproc_view, bizproc_words, mailplug
app.include_router(bizproc_view.router)
from . import text_features
text_features.register_agent_commands()
signin.register_agent_commands()
from . import content_rights, image_make, images
app.include_router(content_rights.router)
content_rights.register_agent_commands()
from . import market_access
app.include_router(market_access.router)
app.include_router(images.router)
images.register_agent_commands()
app.include_router(image_make.router)
image_make.register_agent_commands()
from . import live_watch
live_watch.register_agent_commands()
from . import listing_content
app.include_router(listing_content.router)
listing_content.register_agent_commands()
app.include_router(descriptions.router)
descriptions.register_agent_commands()
from . import pictures_page
app.include_router(pictures_page.router)
from . import business_change
app.include_router(business_change.router)
business_change.register_agent_commands()
app.include_router(projections.router)
projections.register_agent_commands()
app.include_router(dashboard.router)
app.include_router(market_setup.router)
app.include_router(sizing.router)
sizing.register_agent_commands()
app.include_router(answer_router.router)
app.include_router(placing.router)
app.include_router(autopay.router)
from . import vault_business
app.include_router(vault_business.router)
from . import identity
app.include_router(identity.router)
app.include_router(phonebox.router)
app.include_router(connection_ask.router)
from . import registration
app.include_router(registration.router)
autopay.register_agent_commands()
app.include_router(menu_items.router)
from . import registration_consent
app.include_router(registration_consent.router)
app.include_router(history_menus.router)
app.include_router(line_view.router)
app.include_router(regroup.router)
app.include_router(analyst.router)
app.include_router(maintenance.router)
maintenance.register_agent_commands()
data_clean.register_agent_commands()
app.include_router(robot_models.router)
app.include_router(appstore.router)
app.include_router(market_buy.router)
app.include_router(market_updates.router)
app.include_router(publishing.router)
app.include_router(outcomes_share.router)
app.include_router(app_access.router)
from . import group_vault
app.include_router(group_vault.router)
app.include_router(builder_invites.router)
app.include_router(byom_drafts.router)
app.include_router(daily_ideas.router)
app.include_router(hub_commands.router)
app.include_router(positions_book.router)
app.include_router(weekplan.router)
app.include_router(portfolio_tasks.router)
app.include_router(browser_link.router)
try:
    from . import statelog
    app.include_router(statelog.make_router())
except Exception as _e:
    print(f"[statelog] the state journal's route is not served: {type(_e).__name__}: {_e}", flush=True)
weekplan.register_agent_commands()
app.include_router(ugs_builder.router)
app.include_router(ugs.router)
app.include_router(connection_page.router)
ugs.register_agent_commands()
from . import ugs_trust; ugs_trust.register(app)
from . import ugs_reask
try:
    from . import bot as _bot_pkg
    for _r in _bot_pkg.routers():
        app.include_router(_r, dependencies=[Depends(_bot_pkg.guard)])
except Exception as _e:
    print(f"[bot] the HyperC Bot's routes are not served: {type(_e).__name__}: {_e}", flush=True)


def _gateway_tokens() -> dict[str, float]:
    if time.time() - _gw_cache["at"] < 10:
        return _gw_cache["tokens"]
    toks: dict[str, float] = {}
    try:
        data = json.loads(config.GATEWAY_STATE.read_text())
        for s in data.get("sessions", []):
            if s.get("revoked"):
                continue
            for t in [s.get("sid"), *(s.get("aliases") or [])]:
                if t:
                    toks[t] = float(s.get("expires") or 0)
    except (OSError, ValueError):
        pass
    _gw_cache.update(at=time.time(), tokens=toks)
    return toks


def _loopback(request: Request) -> bool:
    try:
        return ipaddress.ip_address(request.client.host).is_loopback if request.client else False
    except ValueError:
        return False


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
EXTRA_HOSTS = {h.strip().lower() for h in os.environ.get("HCB_ALLOWED_HOSTS", "").split(",") if h.strip()}


def _host_ok(request: Request) -> bool:
    host = (request.headers.get("host") or "").lower()
    name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
    return "*" in EXTRA_HOSTS or name in LOOPBACK_HOSTS or name in EXTRA_HOSTS


@app.middleware("http")
async def gate(request: Request, call_next):
    path = request.scope["path"]
    m = PREFIX_RE.match(path)
    rel = path[m.end():] if m else path
    if ugs_ingress.wanted(rel):
        if m or request.headers.get(app_access.VIEWER_HEADER) is not None or not ugs_ingress.peer_ok(request):
            return ugs_ingress.not_found()
        return await ugs_ingress.serve(request)
    gateway = config.GATEWAY_STATE.exists()
    link_ok = bool(m and gateway and (_gateway_tokens().get(m.group(1)) or 0) > time.time())
    jailed = ugs.jailed_peer(request, forwarded_ok=link_ok)
    if jailed and str(jailed).startswith("chat:"):
        refused = bizchat_gate.gate_peer(request, str(jailed)[5:], rel, m)
        if refused is not None:
            return refused
    elif jailed and not (jailed == "builder" and not m and rel.startswith("/api/agent/")):
        return JSONResponse({"detail": ugs.WORDS["jailed"]}, status_code=403)
    if (request.method not in ("GET", "HEAD", "OPTIONS") and rel.startswith("/api/")
            and not rel.startswith("/api/agent/") and request.headers.get("x-hcb-ui") != "1"):
        return JSONResponse({"detail": "missing X-HCB-UI header"}, status_code=403)
    if _loopback(request) and not _host_ok(request) and not (m and gateway):
        return JSONResponse({"detail": "unexpected Host header"}, status_code=403)
    if m:
        if gateway:
            exp = _gateway_tokens().get(m.group(1))
            if not exp or exp < time.time():
                return JSONResponse({"detail": "workspace link is not valid"}, status_code=403)
        if path == m.group(0):
            return RedirectResponse(path + "/")
        request.scope["root_path"] = path[:m.end()]
        if gateway:
            own_address.note(request, m.group(1))
    elif gateway and not _loopback(request):
        return JSONResponse({"detail": "open this app through your workspace link"}, status_code=403)
    if rel.startswith("/api/"):
        browser_session.note(request, rel)
    resp = await call_next(request)
    if "/static/" in request.scope["path"]:
        resp.headers["Cache-Control"] = "no-cache"
    if (rel.startswith("/api/vault") or rel == "/api/agent/vault_get" or rel.startswith("/api/bot/")
            or rel.startswith("/api/browser-link") or bizchat_gate.CHAT_ROUTE_RE.match(rel)):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


FX_TAG = '<script type="module" src="static/fx/fx.js"></script>\n'


@app.get("/", response_class=HTMLResponse)
def index():
    page = (STATIC / "index.html").read_text()
    if os.environ.get("HCB_FX", "").strip().lower() in ("off", "0", "false", "no"):
        page = page.replace(FX_TAG, "")
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})


BOT_STATIC = STATIC / "bot"
BOT_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; "
           "worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
           "frame-ancestors 'none'")
BOT_HEADERS = {"Cache-Control": "no-cache", "Content-Security-Policy": BOT_CSP, "X-Frame-Options": "DENY"}
BOT_MISSING = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
               'content="width=device-width, initial-scale=1"><title>HyperC Bot</title></head>'
               '<body style="background:#000;color:#fff;font-family:system-ui,sans-serif;padding:24px">'
               '<p>HyperC Bot is not installed on this app yet.</p></body></html>')


@app.get("/bot", include_in_schema=False)
def bot_redirect():
    return RedirectResponse("bot/", status_code=307)


@app.get("/bot/", include_in_schema=False)
def bot_page():
    try:
        page = (BOT_STATIC / "index.html").read_text()
    except OSError:
        return HTMLResponse(BOT_MISSING, status_code=503, headers=BOT_HEADERS)
    return HTMLResponse(page, headers=BOT_HEADERS)


@app.get("/bot/sw.js", include_in_schema=False)
def bot_service_worker():
    path = BOT_STATIC / "sw.js"
    if not path.is_file():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="application/javascript",
                    headers={**BOT_HEADERS, "Service-Worker-Allowed": "./"})


@app.get("/bot/manifest.webmanifest", include_in_schema=False)
def bot_manifest():
    path = BOT_STATIC / "manifest.webmanifest"
    if not path.is_file():
        raise HTTPException(404)
    return Response(path.read_bytes(), media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
    return {"ok": True, "version": config.VERSION, "edition": config.EDITION}



PUBLIC_SETTINGS = ("llm_provider", "exec_model", "flash_model", "exec_effort", "routine_model", "routine_model_runs",
                   "max_concurrent_runs", "stall_minutes",
                   "status_refresh_hours", "p34_model", "p34_api_mode", "telemetry", "search_provider", "robots_enabled",
                   "daily_llm_usd_per_business", "daily_llm_usd_total", "daily_fits_per_business", "max_auto_retries",
                   "auto_escalate", "compact_tokens", "memory_every_runs", "budget_poll_minutes", "holds_scope",
                   safety.REGULATED)
BOOL_SETTINGS = ("robots_enabled", "telemetry", "auto_escalate", safety.REGULATED)
SETTINGS_TIPS = {"telemetry": {"label": earnings_report.WORDS["telemetry_label"],
                               "tip": earnings_report.WORDS["telemetry_tip"],
                               "hint": earnings_report.WORDS["telemetry_hint"]}}
PUBLIC_SETTINGS += (hub_commands.SETTING,)
BOOL_SETTINGS += (hub_commands.SETTING,)
PUBLIC_SETTINGS += improvements.SETTINGS
BOOL_SETTINGS += (improvements.SEND,)
PUBLIC_SETTINGS += ("label_revision_days",)
PUBLIC_SETTINGS += cloud_browser.SETTINGS
BOOL_SETTINGS += cloud_browser.BOOL_SETTINGS
PUBLIC_SETTINGS += risk_backfill.SETTINGS
PUBLIC_SETTINGS += (bizproc.TARGET_SETTING,)
PUBLIC_SETTINGS += browser_link.SETTINGS
BOOL_SETTINGS += browser_link.BOOL_SETTINGS
PUBLIC_SETTINGS += image_make.SETTINGS
BOOL_SETTINGS += image_make.BOOL_SETTINGS


def _settings() -> dict:
    s = db.all_settings()
    out = {k: s.get(k, safety.DEFAULTS.get(k)) for k in PUBLIC_SETTINGS}
    for k in safety.SPEND_CAP_KEYS:
        out[k] = safety.setting(k)
    out["max_concurrent_runs"] = orchestrator.robot_slots()
    out.update(p34.settings())
    out["p34_api_mode"] = p34.shown_mode(out["p34_api_mode"])
    out["label_revision_days"] = s.get("label_revision_days", labels.DEFAULT_DAYS)
    out[bizproc.TARGET_SETTING] = bizproc.general_target()
    for k in risk_backfill.SETTINGS:
        out.pop(k, None)
    out.update(risk_backfill.settings_view())
    out["byok_key_set"] = bool(account.byok_key())
    out["auto_escalate"] = s.get("auto_escalate", True)
    out["attestations"] = [safety.attestation()]
    if (own := connection_ask.setting()) is not None:
        out["attestations"].append(own)
    out["improvements"] = improvements.settings_words()
    out["plan_limits"] = tier.settings_words()
    gw = tier.datagw_refusal()
    out["datagw"] = {"on": gw is None, "note": gw}
    out["tips"] = {**SETTINGS_TIPS, hub_commands.SETTING: hub_commands.switch_words(),
                   "daily_fits_per_business": safety.allowance_settings_words(),
                   bizproc.TARGET_SETTING: bizproc.target_words()}
    rb = risk_backfill.settings_words()
    if rb:
        out["tips"]["risk_backfill"] = rb
    out["hub_commands_recent"] = hub_commands.recent_view()
    out["browser"] = cloud_browser.settings_view()
    for k in image_make.SETTINGS:
        out[k] = s.get(k, image_make.DEFAULTS[k])
    out["pictures"] = {"title": image_make.WORDS["card"]["title"]}
    out["advanced"] = ugs.advanced_card()
    return out


NAV_TASKS_TIP = "A question holds up a robot or a trade until you answer"


@app.get("/api/bootstrap")
def bootstrap(request: Request):
    caps = account.capabilities()
    unread = db.q1("SELECT COUNT(*) n FROM notifications WHERE read=0")["n"]
    gq = db.q("SELECT id, list, category, ref, status FROM tasks WHERE business_id IS NULL AND list='question' AND "
              "status='open'")
    from . import ugs_health
    guest = bool(app_access.viewer(request)["guest"])
    glob_waits = orchestrator.question_waits(None, gq)
    glob_blocking = sum(1 for t in gq if (glob_waits.get(t["id"]) or {}).get("blocking")
                        and not (guest and t["category"] == ugs_health.CATEGORY))
    return {"version": config.VERSION, "edition": config.EDITION, "capabilities": caps, "settings": _settings(),
            "budget_state": member_asks.budget_view(), "unread": unread,
            "open_global_questions": len(gq), "blocking_global_questions": glob_blocking,
            "alarm_global_questions": ugs_health.alarm_count(gq, guest), "alarm_tip": ugs_health.WORDS["nav_tip"],
            "nav_tasks_tip": NAV_TASKS_TIP,
            "fit_now_tip": safety.FIT_NOW_TIP,
            "levels": markets.LEVELS, "stages": [{"id": s, "title": orchestrator.prompts.STAGE_TITLES[s],
                                                  "goal": orchestrator.prompts.STAGE_GOALS[s]} for s in orchestrator.prompts.STAGES],
            "steps": state_view.steps(),
            "params": [{"key": k, "label": l, "hint": h} for k, l, h in schemas.PARAMS],
            "register_url": config.REGISTER_URL, "demo": demo.state(),
            "store_url": appstore.store_url(),
            "build": {**appstore.build_words(),
                      "drafts": bool(hub_store.key()) and not app_access.viewer(request)["guest"],
                      "ideas": bool(hub_store.key()) and not app_access.viewer(request)["guest"]},
            "tier": tier.boot(),
            "upgrade": ops.upgrade_view(),
            "account": account_menu.view(request, caps),
            "browser_link": browser_link.menu_item(),
            **app_access.boot(request)}


@app.post("/api/login")
def login(body: dict = Body(...)):
    key = (body.get("p34_key") or "").strip()
    if not re.match(r"^(test|profit|free)-[A-Za-z0-9_-]{8,}$", key):
        raise HTTPException(422, "that does not look like a P34 API key (test-…, profit-… or free-…)")
    r = outbound.get(f"{config.P34_API_URL}/account/balance", timeout=20,
                     headers={"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT})
    if r.status_code == 401:
        raise HTTPException(401, "P34 does not know this key")
    if key.startswith("free-") and r.status_code == 429:
        pass
    elif r.status_code >= 400:
        raise HTTPException(r.status_code, f"P34 answered {r.status_code}: {r.text[:300]}")
    vault.put("__p34_key", kind="api_key", secret=key, notes="community-edition login")
    db.set_setting("skip_login", False)
    tier.forget()
    markets.catalog(force=True)
    return {"ok": True, "capabilities": account.capabilities()}


@app.post("/api/skip")
def skip():
    db.set_setting("skip_login", True)
    return {"ok": True, "capabilities": account.capabilities()}


@app.get("/api/demo")
def demo_state():
    return demo.state()


@app.post("/api/demo/{op}")
def demo_op(op: str, body: dict = Body(default={})):
    if not account.logged_in():
        raise HTTPException(401, "log in or choose local testing first")
    steer = (body or {}).get("steer")
    full = ops.capacity_refusal() if op in ("start", "reset") and not demo.demo_businesses() else None
    if full:
        raise HTTPException(409, full)
    if op == "stop":
        demo.stop()
        return {"ok": True, "demo": demo.state()}
    if op not in ("start", "reset"):
        raise HTTPException(404, "unknown demo operation")
    try:
        b = demo.start(steer) if op == "start" else demo.reset(steer)
    except appstore.NotEntitled as e:
        raise HTTPException(e.status, demo.buy_refusal(e))
    return {"ok": True, "demo": demo.state(), "business": _summary(b)}


@app.post("/api/logout")
def logout():
    vault.delete("__p34_key")
    db.set_setting("skip_login", False)
    tier.forget()
    return {"ok": True}


@app.get("/api/settings")
def get_settings():
    return _settings()


P34_MODES_WORDS = "p34_api_mode must be auto, v1, v2 or v3 (v3 only while P34 offers it to this key)"
P34_MODES_WORDS_V2 = "p34_api_mode must be v1 or v2"


def _p34_modes_words() -> str:
    return P34_MODES_WORDS if p34.v3_available() else P34_MODES_WORDS_V2


def _p34_mode_ok(mode: Any) -> bool:
    if mode not in p34.API_MODES:
        return False
    return mode != p34.API_V3 or p34.v3_available()


@app.get("/api/p34/settings-models")
def p34_settings_models(api_mode: str = "v2"):
    if not _p34_mode_ok(api_mode):
        raise HTTPException(422, _p34_modes_words())
    names = p34.models(api_mode)
    out = {"models": list(dict.fromkeys(["default", *names])), "available": bool(names), "api_mode": api_mode}
    if p34.v3_available():
        out["v3_available"] = True
    return out


def _validate_p34_settings(patch: dict, business: dict | None = None) -> dict:
    changes = {k: v for k, v in patch.items() if k in ("p34_model", "p34_api_mode")}
    if not changes:
        return changes
    old = p34.settings(business)
    global_settings = p34.settings()
    choice = {**old, **{k: global_settings[k] if v is None and business is not None else v
                       for k, v in changes.items()}}
    if choice["p34_api_mode"] != old["p34_api_mode"] and not _p34_mode_ok(choice["p34_api_mode"]) or \
            choice["p34_api_mode"] not in p34.API_MODES:
        raise HTTPException(422, _p34_modes_words())
    try:
        p34.check_model(choice["p34_model"], choice["p34_api_mode"],
                        old["p34_model"] if p34.registry(old["p34_api_mode"]) == p34.registry(
                            choice["p34_api_mode"]) else None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if "p34_api_mode" in changes:
        mode = changes.pop("p34_api_mode")
        changes.update(p34.store_mode(mode))
    return changes


SETTING_CHOICES = {"llm_provider": ("hub", "byok"),
                   "search_provider": ("auto", "deepseek", "hub", "datagw", "bing_rss"),
                   "holds_scope": ("market", "business")}
SETTING_CHOICES["browser_link_offline"] = browser_link.OFFLINE_CHOICES


@app.post("/api/settings")
def post_settings(body: dict = Body(...), request: Request = None):
    c = caller.of(request)
    access_yes = connection_ask.take_setting(body, request)
    p34_store = _validate_p34_settings(body)
    validated = {}
    for k, v in body.items():
        if k not in PUBLIC_SETTINGS:
            raise HTTPException(422, f"unknown setting {k}")
        if k in SETTING_CHOICES and v not in SETTING_CHOICES[k]:
            raise HTTPException(422, f"{k} must be one of {list(SETTING_CHOICES[k])}")
        if k == "search_provider" and v == "datagw" and (why := tier.datagw_refusal()):
            raise HTTPException(422, why)
        if (bad := robot_models.settings_refusal(k, v)) is not None:
            raise HTTPException(*bad)
        if k in BOOL_SETTINGS and not isinstance(v, bool):
            raise HTTPException(422, f"{k} must be true or false")
        if k == "label_revision_days":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v not in labels.DAYS_CHOICES:
                raise HTTPException(422, f"{k} must be one of {list(labels.DAYS_CHOICES)} (days; 0 is off)")
            v = int(v)
        if k == safety.REGULATED and (refusal := safety.agent_refusal(v, c["label"])):
            raise HTTPException(403, refusal)
        if k in improvements.SETTINGS:
            v = improvements.check_setting(k, v, c)
        if k == hub_commands.SETTING:
            v = hub_commands.check_setting(v, c)
        if k in risk_backfill.SETTINGS:
            v = risk_backfill.check_setting(k, v, c)
        if k in cloud_browser.SETTINGS:
            v = cloud_browser.check_setting(k, v, browser_link.asking(request))
        if k in browser_link.SETTINGS:
            v = browser_link.check_setting(k, v, browser_link.asking(request))
        if k in image_make.SETTINGS:
            v = image_make.check_setting(k, v, browser_link.asking(request))
        if k in ("daily_llm_usd_per_business", "daily_llm_usd_total"):
            try:
                if isinstance(v, bool):
                    raise ValueError
                v = float(v)
                if not math.isfinite(v) or v < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise HTTPException(422, f"{k} must be a finite non-negative number (0 means no cap)")
        if k == bizproc.TARGET_SETTING:
            try:
                v = bizproc.clean_target(v)
            except bizproc.Invalid as e:
                raise HTTPException(422, str(e))
        if k == "compact_tokens":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise HTTPException(422, "compact_tokens must be a number")
        if k == "compact_tokens" and not (50_000 <= v <= codex_runner.CONTEXT_USABLE):
            raise HTTPException(422, f"compact_tokens must be between 50,000 and {codex_runner.CONTEXT_USABLE:,} "
                                     "(Codex clamps compaction to 90% of the 1M window)")
        if refusal := safety.agent_setting_refusal(k, v, c["label"]):
            raise HTTPException(403, refusal)
        validated[k] = v
    attested = safety.regulated_authorized()
    telemetry_was = bool(db.get_setting("telemetry", True))
    target_was = bizproc.general_target()
    browser_moved = any(db.get_setting(k, None) != v for k, v in validated.items()
                        if k in cloud_browser.SETTINGS or k in browser_link.PLACE_SETTINGS)
    link_moved = any(db.get_setting(k, None) != v for k, v in validated.items() if k in browser_link.SETTINGS)
    if "p34_api_mode" in validated:
        validated["p34_api_mode"] = p34_store["p34_api_mode"]
        if p34_store.get(p34.V3_OPT):
            db.set_setting(p34.V3_OPT, p34_store[p34.V3_OPT])
        else:
            db.x("DELETE FROM settings WHERE key=?", (p34.V3_OPT,))
    for k, v in validated.items():
        safety.set_setting(k, v)
    if bizproc.TARGET_SETTING in validated:
        bizproc.general_target_changed(target_was)
    if "telemetry" in validated and bool(validated["telemetry"]) != telemetry_was:
        earnings_report.sharing_changed(telemetry=bool(validated["telemetry"]))
    if safety.REGULATED in validated and validated[safety.REGULATED] != attested:
        safety.regulated_changed(validated[safety.REGULATED], c["label"])
    if access_yes is not None:
        connection_ask.save_setting(access_yes, c["label"])
    if "llm_provider" in validated:
        robot_models.forget()
    robot_models.settings_changed(set(validated))
    if browser_moved:
        browser.backend_changed()
        cloud_browser.manuals_changed()
    if link_moved:
        events.state(None, "browser_link")
    image_make.settings_changed(validated)
    from . import robot_limits
    robot_limits.changed()
    robot_limits.enforce()
    return _settings()


@app.post("/api/settings/byok")
def set_byok(body: dict = Body(...), request: Request = None):
    _refuse_agent_credentials(request)
    key = (body.get("key") or "").strip()
    if not key:
        vault.delete("__deepseek_byok")
        return {"ok": True, "byok_key_set": False}
    r = outbound.get(f"{config.DEEPSEEK_URL}/user/balance", timeout=20, headers={"Authorization": f"Bearer {key}"})
    if r.status_code >= 400:
        raise HTTPException(422, f"DeepSeek refused the key ({r.status_code})")
    vault.put("__deepseek_byok", kind="api_key", secret=key, notes="own DeepSeek key (BYOK)")
    return {"ok": True, "byok_key_set": True, "deepseek": r.json()}


@app.post("/api/settings/browser-use")
def set_browser_use_key(body: Any = Body(None), request: Request = None):
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, cloud_browser.WORDS["agent_key_refused"].format(who=c["label"][:1].upper() +
                                                                                c["label"][1:]))
    raw = body.get("key") if isinstance(body, dict) else None
    if not isinstance(body, dict) or not isinstance(raw, (str, type(None))):
        raise HTTPException(422, cloud_browser.WORDS["key_refused"])
    try:
        cloud_browser.set_key(raw)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    browser.backend_changed()
    cloud_browser.manuals_changed()
    if (raw or "").strip():
        said = cloud_browser.WORDS["s_key_saved"]
    else:
        said = cloud_browser.WORDS["s_key_removed_file" if cloud_browser.key_view()["set"] else "s_key_removed"]
    return {"ok": True, "browser": cloud_browser.settings_view(), "said": said}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


ALLOWANCE_WORDS = {
    "label": "Allowance",
    "title": "Token allowance",
    "right_used": "{pct} used",
    "right_payg": "plan credits used",
    "right_tokens": "pay as you go",
    "right_no_grant": "no monthly grant",
    "sub_week": "{left} of {weekly} credits left this week",
    "sub_week_tokens": "{left} of {weekly} credits left this week + {tok} tokens",
    "sub_payg": "{tok} pay-as-you-go tokens left",
    "sub_available": "{available} available",
    "tip_week": ("This week's plan credits: {used} of {weekly} used — they {renew_clause}; after them your "
                 "pay-as-you-go tokens pay ({tokens}). Robot spend HyperC metered but has not charged yet: {pending}. "
                 "Available now: {available}. 1 credit = 1 P34 token = $1. Click for details and top-ups."),
    "tip_tokens": ("No plan credits: your pay-as-you-go tokens pay for everything ({tokens}). Robot spend HyperC "
                   "metered but has not charged yet: {pending}. Available now: {available}. 1 credit = 1 P34 token = "
                   "$1. Click for details and top-ups."),
    "sub_month": "{left} of {grant} credits left",
    "tip_month": ("Token allowance — {pct} of your {plan} plan's monthly {grant} used. Balance {balance}; robot spend "
                  "not charged yet {pending}; available {available}. 1 credit = 1 P34 token = $1. Click for details "
                  "and top-ups."),
    "plan": "Plan", "founding": " · founding member", "plan_short": "plan {plan}",
    "week": "This week's plan credits", "week_value": "{left} of {weekly} left", "renews": "renew {renews}, not "
    "carried over", "tokens": "Pay-as-you-go tokens", "tokens_note": "never expire",
    "renews_tip": "renew {renews} and are not carried over",
    "renews_roll_old": "renew {renews} — unused ones move into your pay-as-you-go tokens",
    "grant": "Monthly grant", "none": "none", "balance": "Wallet balance",
    "pending": "Robot spend pending", "pending_note": "metered by HyperC, not charged yet",
    "pending_short": "{pending} robot spend pending", "available": "Available",
    "foot_week": ("1 credit = 1 P34 token = $1. P34 fits, HyperC scrapers and robot tokens through HyperC are paid "
                  "from this week's plan credits first, then from your pay-as-you-go tokens."),
    "foot_month": ("1 credit = 1 P34 token = $1. P34 fits, HyperC scrapers and robot tokens through HyperC are charged "
                   "to this wallet; your plan adds its grant every month."),
    "topup": "Top up / change plan ↗",
    "topup_tip": "Open your HyperC console in a new tab to buy tokens or change your plan",
}

ALLOWANCE_WORDS_2 = {
    "right_payg": "plan account used", "right_tokens": "accumulating account",
    "sub_week": "{left} of {weekly} plan credits left this week",
    "sub_week_tokens": "{left} of {weekly} plan credits left this week + {tok} accumulating",
    "sub_payg": "{tok} credits in your accumulating account",
    "tip_week": ("Plan account: {used} of {weekly} used this week — it {renew_clause}. After it, your accumulating "
                 "account pays ({tokens}: top-ups, sale proceeds and earnings — they never lapse). Robot spend HyperC "
                 "metered but has not charged yet: {pending}. Available now: {available}. 1 credit = 1 P34 token = $1. "
                 "Click for details and top-ups."),
    "tip_tokens": ("No plan account: your accumulating account pays for everything ({tokens}). Robot spend HyperC "
                   "metered but has not charged yet: {pending}. Available now: {available}. 1 credit = 1 P34 token = "
                   "$1. Click for details and top-ups."),
    "week": "Plan account (this week)", "week_value": "{left} of {weekly} left",
    "tokens": "Accumulating account", "tokens_note": "top-ups, sale proceeds and earnings — never lapse",
    "foot_week": ("1 credit = 1 P34 token = $1. P34 fits, HyperC scrapers, robot tokens and Market Store purchases are "
                  "paid from your plan account first, then from your accumulating account."),
    "foot_week_no_market": ("1 credit = 1 P34 token = $1. P34 fits, HyperC scrapers and robot tokens through HyperC are "
                            "paid from your plan account first, then from your accumulating account. Market Store "
                            "purchases are paid from your accumulating account."),
    "renews_lapse": "refills to {weekly} {renews} — unused plan credits lapse at the weekly refill",
    "renews_roll_until": ("refills {renews} — unused plan credits carry over until {lapse_date}, then lapse; until "
                          "then they move into your accumulating account"),
    "renews_roll": "refills {renews} — unused credits move to your accumulating account",
    "renews_plain": "refills {renews}",
}


def _cr(v: float, d: int = 2) -> str:
    word = "credit" if abs(v) == 1 and d == 0 else "credits"
    return f"{'−' if v < 0 else ''}{abs(v):,.{d}f} {word}"


def _fig(v: float) -> str:
    return f"{'−' if v < 0 else ''}{abs(v):,.0f}" if abs(v) >= 10 else f"{'−' if v < 0 else ''}{abs(v):.2f}"


def _whole(v: float) -> str:
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"


def _pct(f: float) -> str:
    return f"{round(max(0.0, min(1.0, f)) * 100)}%"


def _renews(iso: Any) -> str:
    try:
        import datetime as _dt
        t = _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(_dt.timezone.utc)
        return f"{t:%a} {t.day} {t:%b}, {t:%H:%M} UTC"
    except (TypeError, ValueError):
        return "every Monday"


def allowance(caps: dict, wallet: dict | None, hub: dict | None) -> dict:
    W = ALLOWANCE_WORDS
    if caps.get("free_key"):
        return {"state": "free"}
    if not caps.get("p34"):
        return {"state": "local"}
    if not wallet or wallet.get("error") or _num(wallet.get("balance")) is None:
        return {"state": "unavailable", "error": (wallet or {}).get("error") or "P34 did not report a balance"}
    balance = _num(wallet.get("balance")) or 0.0
    grant = _num(wallet.get("monthly_grant")) or 0.0
    llm_usage = (hub or {}).get("llm") if isinstance(hub, dict) and not hub.get("error") else None
    pending = max(0.0, _num((llm_usage or {}).get("pending_usd")) or 0.0)
    summary = wallet.get("tier") if isinstance(wallet.get("tier"), dict) else {}
    title = summary.get("title") if isinstance(summary.get("title"), str) and summary.get("title") else None
    code = wallet.get("plan") if isinstance(wallet.get("plan"), str) else None
    plan = title or code
    out = {"plan": code, "founding": wallet.get("founding"), "monthly_grant": round(grant, 4)}
    pc = wallet.get("plan_credits") if isinstance(wallet.get("plan_credits"), dict) else None
    acc = tier.accounts(wallet) or {}
    ap = acc.get("plan") or {}
    weekly = ap.get("cap") if ap.get("cap") is not None else _num((pc or {}).get("weekly"))
    if pc and pc.get("mode") == "weekly" and weekly is not None:
        two = tier.two_accounts(wallet)
        W = {**ALLOWANCE_WORDS, **ALLOWANCE_WORDS_2} if two else ALLOWANCE_WORDS
        accumulates = pc.get("accumulates") if isinstance(pc.get("accumulates"), bool) else None
        if acc.get("accumulating") is not None:
            balance = acc["accumulating"]
        renews_at = ap.get("refills_at") or pc.get("replenishes_at")
        left = max(0.0, (ap.get("left") if ap.get("left") is not None else _num(pc.get("left"))) or 0.0)
        avail_p34 = _num(wallet.get("available"))
        available = (avail_p34 if avail_p34 is not None else left + balance) - pending
        credits_left = max(0.0, left - pending)
        tokens = balance - max(0.0, pending - left)
        used = min(1.0, max(0.0, (weekly - credits_left) / weekly)) if weekly > 0 else 0.0
        state = ("empty" if available <= 0 else "no_grant" if weekly <= 0 else "payg" if credits_left <= 0
                 else "ok" if tokens > 0 else "low" if used >= 0.9 else "warn" if used >= 0.75 else "ok")
        f = {"left": _fig(credits_left), "weekly": _whole(weekly), "tokens": _cr(tokens), "tok": _fig(tokens),
             "pending": _cr(pending), "available": _cr(available), "used": _cr(weekly - credits_left),
             "renews": _renews(renews_at), "pct": _pct(used)}
        foot = W["foot_week"]
        if two:
            rule = tier.plan_rule(wallet)
            f["lapse_date"] = rule["until"] or ""
            cell = clause = W[{"lapse": "renews_lapse", "roll_until": "renews_roll_until",
                               "roll": "renews_roll"}.get(rule["rule"] or "", "renews_plain")]
            market = ap.get("market_usable")
            if market is False or (market is None and (code or "").strip().lower() == "invite"):
                foot = W["foot_week_no_market"]
        elif accumulates:
            cell = clause = W["renews_roll_old"]
        else:
            cell, clause = W["renews"], W["renews_tip"]
        f["renew_clause"] = clause.format(**f)
        right = (W["right_tokens"] if state == "no_grant" else W["right_payg"] if state == "payg"
                 else W["right_used"].format(**f))
        sub = (W["sub_available"].format(**f) if state == "no_grant" else W["sub_payg"].format(**f) if state == "payg"
               else W["sub_week_tokens"].format(**f) if tokens > 0 else W["sub_week"].format(**f))
        rows = [[W["plan"], (plan or "—") + (W["founding"] if wallet.get("founding") else ""), None]]
        if weekly > 0:
            rows.append([W["week"], W["week_value"].format(**f), cell.format(**f)])
        rows += [[W["tokens"], _cr(tokens), W["tokens_note"]], [W["pending"], _cr(pending), W["pending_note"]],
                 [W["available"], _cr(available), None]]
        words = {"label": W["label"], "title": W["title"], "right": right, "sub": sub,
                 "tip": (W["tip_tokens"] if weekly <= 0 else W["tip_week"]).format(**f), "rows": rows,
                 "foot": foot, "short": W["plan_short"].format(plan=plan or "—"),
                 "pending": W["pending_short"].format(**f) if pending else None,
                 "topup": W["topup"], "topup_tip": W["topup_tip"]}
        return {**out, "title": title, "mode": "weekly", "weekly": round(weekly, 4),
                "credits_left": round(credits_left, 4), "tokens": round(tokens, 4), "balance": round(balance, 4),
                "pending": round(pending, 4), "available": round(available, 4), "used_pct": round(used, 4),
                "renews_at": renews_at, "state": state, "words": words}
    available = balance - pending
    used = min(1.0, max(0.0, (grant - available) / grant)) if grant > 0 else 0.0
    state = ("empty" if available <= 0 else "no_grant" if grant <= 0 else "low" if used >= 0.9
             else "warn" if used >= 0.75 else "ok")
    f = {"left": _fig(max(0.0, available)), "grant": _whole(grant), "pct": _pct(used), "plan": plan or "",
         "balance": _cr(balance), "pending": _cr(pending), "available": _cr(available)}
    words = {"label": W["label"], "title": W["title"],
             "right": W["right_no_grant"] if state == "no_grant" else W["right_used"].format(**f),
             "sub": W["sub_available"].format(**f) if state == "no_grant" else W["sub_month"].format(**f),
             "tip": W["tip_month"].format(**f),
             "rows": [[W["plan"], (plan or "—") + (W["founding"] if wallet.get("founding") else ""), None],
                      [W["grant"], _cr(grant, 0) if grant else W["none"], None],
                      [W["balance"], _cr(balance), None], [W["pending"], _cr(pending), W["pending_note"]],
                      [W["available"], _cr(available), None]],
             "foot": W["foot_month"], "short": W["plan_short"].format(plan=plan or "—"),
             "pending": W["pending_short"].format(**f) if pending else None,
             "topup": W["topup"], "topup_tip": W["topup_tip"]}
    return {**out, "balance": round(balance, 4), "pending": round(pending, 4), "available": round(available, 4),
            "used_pct": round(used, 4), "state": state, "mode": "monthly", "words": words}


def robots_today(spent: float, cap: float, provider: str, paused: bool) -> dict:
    used = min(1.0, max(0.0, spent / cap)) if cap > 0 else 0.0
    state = ("paused" if paused else "crit" if cap > 0 and spent >= cap else "low" if used >= 0.9
             else "warn" if used >= 0.75 else "ok")
    return {"spent": round(spent, 4), "cap": cap, "used_pct": round(used, 4), "state": state,
            "unit": "usd" if provider == "byok" else "credits"}


@app.get("/api/usage")
def usage(request: Request = None):
    caps = account.capabilities()
    wallet = account.p34_balance() if caps["p34"] else None
    hub = account.hub_account() if caps["llm_provider"] == "hub" and caps["p34"] else None
    tier.absorb(hub, wallet)
    robots = account.usage_summary()
    budget = member_asks.budget_view()
    limits = {k: safety.setting(k) for k in safety.DEFAULTS}
    return {"wallet": wallet, "hub": hub, "robots": robots, "budget_state": budget, "limits": limits,
            "tier": tier.usage_view(guest=bool(request is not None and app_access.viewer(request)["guest"])),
            "spent_today": safety.spent_today(), "provider": caps["llm_provider"],
            "margin": robot_models._margin(db.get_setting(robot_models.SETTING, None))
            if caps["llm_provider"] == "hub" else 1.0,
            "allowance": allowance(caps, wallet, hub),
            "robots_today": robots_today(robots["today_usd"], float(limits["daily_llm_usd_total"] or 0),
                                         caps["llm_provider"], bool(budget.get("paused")))}


@app.get("/api/plan-limits")
@app.get("/api/plan")
def plan_limits():
    return tier.plan_view()


@app.get("/api/notifications")
def notifications(limit: int = 50, request: Request = None):
    member = _own_page(request)
    rows = db.q("SELECT n.*, t.list task_list FROM notifications n LEFT JOIN tasks t ON t.id=n.task_id "
                "ORDER BY n.id DESC LIMIT ?", (limit,))
    for r in rows:
        tid = r.get("task_id")
        r["task"] = {"id": tid, "label": task_views.number_label({"id": tid, "list": r.get("task_list") or "question"}),
                     "href": task_views.question_href(tid), "open": task_views.WORDS_UI["open_question"]} \
            if tid else None
        r["actions"] = registration_consent.notice_actions(tid) if tid and member else []
        r.pop("task_list", None)
    return rows


@app.post("/api/notifications/read")
def notifications_read():
    db.x("UPDATE notifications SET read=1 WHERE read=0")
    return {"ok": True}



@app.get("/api/markets")
def list_markets(force: bool = False):
    cat = appstore.decorate(markets.catalog(force=force))
    cat["markets"] = [{**m, "robot": robot_models.market_words(m)} for m in cat.get("markets") or []]
    return {**cat, "badges": {**(cat.get("badges") or {}), **market_setup.badge_words()},
            "agent_setup": market_setup.card_words(), "store_words": appstore.store_words()}


@app.get("/api/markets/{mid}")
def market(mid: str):
    m = markets.get(mid, claims=True)
    if not m:
        raise HTTPException(404, "unknown market")
    return {**m, "store": appstore.words(m), "claim": appstore.claim_view(m, market_buy.claim_buy(m))}


@app.post("/api/byom")
def byom(body: dict = Body(...)):
    name = (body.get("name") or "").strip()
    desc = (body.get("description") or "").strip()
    if not name or len(desc) < 40:
        raise HTTPException(422, "a market name and a description of at least a few sentences are required")
    same = db.q1("SELECT id, name FROM byom_markets m WHERE m.name=? AND m.long=? AND NOT EXISTS "
                 "(SELECT 1 FROM businesses b WHERE b.market_id=m.id) ORDER BY m.created_at DESC LIMIT 1", (name, desc))
    m = {"id": same["id"], "name": same["name"]} if same else markets.add_byom(name, body.get("short") or desc[:200],
                                                                               desc)
    if body.get("draft_id"):
        byom_drafts.used(body.get("draft_id"), name)
    return m



def _first(*vals: Any) -> Any:
    return next((v for v in vals if v is not None), None)


def _fit_pct(f: dict) -> float:
    g = (db.jload(f.get("progress"), {}) or {}).get("progress") or {}
    done, total = _num(g.get("chunks_done")) or 0.0, _num(g.get("chunks_total"))
    if total:
        return 15 + 70 * min(1.0, done / total)
    return {"grounding": 15, "queued": 55, "processing": 75}.get(f["status"], 10)


TRADE_COUNTS = (
    "SELECT SUM(status IN ('proposed','cart_ready')) ready, "
    "GROUP_CONCAT(CASE WHEN status IN ('proposed','cart_ready') THEN id END) ready_ids, "
    "GROUP_CONCAT(CASE WHEN status='cart_ready' OR (status='proposed' AND "
    "(COALESCE(cart_url,'')!='' OR COALESCE(checkout_url,'')!='')) THEN id END) cart_ids, "
    "SUM(status IN ('committed','open','cancel_requested')) watched, "
    "GROUP_CONCAT(CASE WHEN (status IN ('proposed','cart_ready','expired','cancelled','reverted') AND EXISTS (SELECT 1 FROM positions p "
    "WHERE p.trade_id=t.id AND p.status IN ('open','pending','stale') AND p.gone_at IS NULL)) OR (status IN "
    "('committed','open') AND monitor_mode='auto' AND committed_at IS NOT NULL AND ?-committed_at > 60*MAX(60, "
    "2*COALESCE((SELECT every_minutes FROM monitors m WHERE m.business_id=t.business_id AND m.name=t.monitor_name), "
    "30)) AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.trade_id=t.id AND p.source!='manual')) THEN id END) conflicts "
    "FROM trades t WHERE business_id=?")


PROGRESS_OPERATING = f"Set up — operating: {menus.OPERATES}"
PROGRESS_CYCLE = "Operating — a new menu is under way: {place}"
PROGRESS_CYCLE_HELD = "Operating — a new menu waits at {place}: {why}"
PROGRESS_REWORK = "Operating — back in setup: {title}"
PROGRESS_REWORK_HELD = "Operating — back in setup at {title}: {why}"
PROGRESS_SETUP = "Setting up — step {n} of {total}: {title}"
PROGRESS_FIRST = "Setting up — step {n} of {total}: {title} ({place})"


def progress_label(b: dict, si: int, overall: float, between: Any = None, selling: str = "") -> str:
    """The summary's `progress_label`."""
    if b["stage"] == "monitor":
        return menus.operate_words(b, between, selling=selling)[0]
    i, op = state_view.step_of(b)
    title = state_view.TITLES[state_view.STEPS[i]] if i is not None else ""
    place = state_view.CYCLE_PLACES.get(b["stage"], "")
    if op:
        if b["stage"] in flags.RUN_STAGES:
            why = flags.stopped(b, selling=selling)
            return (PROGRESS_CYCLE.format(place=place) if why is None else
                    PROGRESS_CYCLE_HELD.format(place=place, why=why))
        why = flags.stopped(b, run=False, selling=selling)
        return (PROGRESS_REWORK.format(title=title) if why is None else
                PROGRESS_REWORK_HELD.format(title=title, why=why))
    n, total = i + 1, len(state_view.STEPS)
    return (PROGRESS_FIRST.format(n=n, total=total, title=title, place=place) if place else
            PROGRESS_SETUP.format(n=n, total=total, title=title))


def _schedule_of(b: dict) -> tuple[str, dict | None]:
    """(schedule source, next menu) for the summary — schedule.effective(b)[1] and schedule.next_label(b) from one read of the saved schedule."""
    try:
        doc, source, row = schedule._effective(b)
        return source, schedule._next_of(b, doc, source, row, time.time())
    except Exception:
        traceback.print_exc()
        return "none", None


def _senior_banner(b: dict, active: list[dict]) -> dict | None:
    from . import senior
    return senior.banner(b, active)


def _summary(b: dict, res: dict | None = None, *, unit: str | None = None,
             position_rows: list[dict] | None = None) -> dict:
    return archive.decorate(b, _summary_of(b, unit=unit, position_rows=position_rows), res)


def _summary_of(b: dict, *, unit: str | None = None, position_rows: list[dict] | None = None) -> dict:
    bid = b["id"]
    ins = instrument.summary(b)
    open_tasks = db.q("SELECT id, list, title, category, ref, status, vault_name, created_at, created_by, EXISTS (SELECT 1 FROM "
                      "registrations r WHERE r.business_id=tasks.business_id AND r.ended_at IS NULL) AS registering FROM tasks "
                      "WHERE business_id=? AND list IN ('question','checklist') AND status='open' ORDER BY id", (bid,))
    qrows = [t for t in open_tasks if t["list"] == "question"]
    hand = [t["title"] for t in qrows if t["category"] == "browser_handoff"]
    sess = [t["title"] for t in qrows if t["category"] == browser_session.CATEGORY]
    tq = {"n": len(qrows), "handoff": max(hand) if hand else None, "session": max(sess) if sess else None,
          "menu_q": sum(1 for t in qrows if (t["ref"] or "").startswith("menu:")),
          "portfolio_q": {n for t in qrows if (n := _pf_ref(t["ref"]))}}
    q = tq["n"]
    ck = len(open_tasks) - q
    f = orchestrator.latest_fit(bid, with_result=False)
    active = orchestrator.active_runs(bid)
    wait = orchestrator.robot_wait(bid, active)
    last_ev = db.q1("SELECT e.ts, e.text, e.kind, r.role FROM events e LEFT JOIN runs r ON r.id=e.run_id WHERE e.business_id=? "
                    "AND e.kind IN ('message','supervisor','system') ORDER BY e.id DESC LIMIT 1", (bid,))
    if last_ev:
        last_ev["text"] = registration_run.run_line(last_ev.pop("role")) or last_ev["text"]
    ds = db.q1("SELECT reported, measured FROM data_status WHERE business_id=?", (bid,)) or {}
    rep, mea = db.jload(ds.get("reported"), {}) or {}, db.jload(ds.get("measured"), {}) or {}
    from . import position_accounting
    pos = position_accounting.totals([p for p in (position_accounting.for_business(bid)
                                                 if position_rows is None else position_rows)
                                      if p["business_id"] == bid])
    tr = db.q1(TRADE_COUNTS, (time.time(), bid))
    ready, watched = int(tr["ready"] or 0), int(tr["watched"] or 0)
    robot_ids = autopay.robot_ready_ids(b) if ready else set()
    robot_n = min(ready, len(robot_ids))
    asked_ids = {n for t in qrows if t["category"] in member_asks.DOUBT and (n := _pf_ref(t["ref"]))}
    ready_ids = sorted(_ids(tr["ready_ids"]) - robot_ids - asked_ids)
    all_ready, ready = ready, len(ready_ids)
    m = markets.get(b["market_id"]) or {}
    spent = round(safety.spent_today(bid, unit=unit), 4)

    stages = orchestrator.prompts.STAGES
    si = stages.index(b["stage"]) if b["stage"] in stages else 0
    own = b["meta"].get("progress") if b["stage"] != "monitor" or active else None
    prog = own or {}
    live_fit = bool(f and f["status"] in p34.LIVE)
    stage_pct = _num(prog.get("pct")) if prog.get("stage") == b["stage"] else None
    if b["stage"] == "fit" and live_fit:
        stage_pct = _fit_pct(f)
    overall = 1.0 if b["stage"] == "monitor" else (si + min(100.0, stage_pct or 0) / 100) / len(stages)

    escalation = orchestrator.escalation_view(b)
    kind, reason, link = None, "", None
    if tq["handoff"]:
        kind, reason = "handoff", "The robot handed you the browser: " + re.sub(r"^Browser:\s*", "", tq["handoff"])
    elif tq["session"] and b["status"] != "archived":
        kind = "browser_session"
        reason, link = browser_session.attention(bid, tq["session"])
    elif ins and ins.get("stop") and b["status"] != "archived":
        kind = "instrument"
        reason = instrument.WORDS_UI["attention" if instrument.stopped_now(b) else "attention_open"].format(
            short=ins.get("shortname") or "")
        link = {"href": f"#/b/{bid}/instrument", "label": instrument.WORDS_UI["attention_cta"],
                "tip": instrument.WORDS_UI["attention_tip"]}
    elif b["status"] == "needs_user":
        kind, reason = "needs_user", "The robot needs you" + (f": {b['status_reason']}" if b["status_reason"] else "")
    elif b["status"] == "escalated":
        kind, reason = "escalated", (escalation or {}).get("label") or orchestrator.escalation_words({})
    elif ready:
        kind = "trades"
    ex_sum = execution.summary(b, open_tasks)
    sells = flags.exit_sells(b) if ex_sum and not flags.data_on(b) else ""
    if kind is None and ex_sum and ex_sum.get("attention"):
        kind, reason = "exit", ex_sum["reason"]
        link = {"href": execution.tab_link(bid), "label": execution.WORDS_UI["open_tab"],
                "tip": execution.WORDS_UI["attention_tip"]}
    proc = bizproc.summary(b, open_tasks)
    if kind is None and proc["attention"]:
        kind, reason = "process", proc["reason"] or proc["words"]
        link = {"href": f"#/b/{bid}/execute", "label": bizproc_words.UI["open_tab"], "tip": proc["words"]}
    if kind == "escalated":
        link = dict(orchestrator.ESC_OPEN)
    if about := _attention_tasks(kind, open_tasks, ex_sum):
        if len(about) == 1:
            link = {"href": f"#/b/{bid}/tasks?q={about[0]['id']}", "label": ATTENTION_TASK["label"],
                    "tip": ATTENTION_TASK["tip"], "task": about[0]["id"], "list": about[0]["list"]}
        link = {**(link or {}), "covers": {x: sum(1 for t in about if t["list"] == x) for x in ("question", "checklist")}}
    ex_n = 0 if not ex_sum or not ex_sum.get("attention") else ex_sum.get("waiting") or \
        (0 if _attention_tasks("exit", open_tasks, ex_sum) else 1)
    hist = mea.get("history") or {}
    rep_menus = rep.get("menus") or {}
    cur = db.q1("SELECT id, seq, status, phase FROM menus WHERE business_id=? AND status IN "
                "('assembling','ready','fitting','fitted','proposed') ORDER BY seq DESC LIMIT 1", (bid,))
    source, nxt = _schedule_of(b)
    held = max(int(pos["held"] or 0), int(b["meta"].get("held_count") or 0))
    menu_q = int(tq["menu_q"] or 0)
    pf_asked = tq["portfolio_q"] - set(ready_ids)
    pf_n = len(tq["portfolio_q"] | set(ready_ids) | _ids(tr["conflicts"]))
    try:
        waits = orchestrator.question_waits(b, open_tasks, facts={"next_menu": nxt, "open_menu": cur,
                                                                  "handoff": bool(tq["handoff"]),
                                                                  "active": bool(active),
                                                                  **({} if all_ready else {"ready": []})}) \
            if open_tasks else {}
    except Exception:
        traceback.print_exc()
        waits = {}
    blocks = {i for i, w in waits.items() if w["blocking"]}
    earlier = sum(1 for t in open_tasks if t["list"] == "checklist"
                  and (waits.get(t["id"]) or {}).get("wait") in orchestrator.STALE_ITEM)
    ck -= earlier
    folded = registration.folded(bid) if hand or sess else {}
    calm = {i for i, w in waits.items() if w["wait"] == "agent"} | set(folded)
    q -= sum(1 for t in qrows if t["id"] in calm)
    ck -= sum(1 for t in open_tasks if t["list"] == "checklist" and t["id"] in calm)
    if kind in ("handoff", "browser_session") and folded:
        link = {**(link or {}), "covers": {x: sum(1 for t in open_tasks if t["list"] == x and t["id"] in folded.values())
                                           for x in ("question", "checklist")}}
    held_ready = len({p for w in waits.values() for p in w.get("portfolios") or []} & set(ready_ids))
    carts = len(_ids(tr["cart_ids"]) & set(ready_ids))
    try:
        builds = bool(ready > carts and sizing.builds_carts(b))
    except Exception:
        builds = False
    ready_label = portfolio.ready_words(ready, carts, held_ready, builds=builds) if ready else ""
    if robot_n:
        ready_label = "; ".join(x for x in (ready_label, autopay.robot_ready_words(robot_n)) if x)
    if kind == "trades":
        reason = ready_label
    blocking_q = [t for t in qrows if t["id"] in blocks and t["id"] not in calm]
    menu_urgent = sum(1 for t in blocking_q if (t["ref"] or "").startswith("menu:"))
    ck_blocking = sum(1 for t in open_tasks if t["list"] == "checklist" and t["id"] in blocks)
    try:
        coll = datastream.collecting(b, known={"measured": mea, "reported": rep})
    except Exception:
        traceback.print_exc()
        coll = None
    try:
        betw = menus.between(b, active=active, live_fit=live_fit, open_menu=cur, nxt=nxt, collecting=coll,
                             watching=watched,
                             asked=any(t["category"] == schedule.CATEGORY for t in qrows))
    except Exception:
        traceback.print_exc()
        betw = None
    next_retry = orchestrator.next_retry(b)
    paid = db.q1("SELECT (SELECT SUM(cost_usd) FROM usage WHERE business_id=?) s, (SELECT SUM(cost_usd) FROM usage WHERE "
                 "business_id=? AND source='image') p", (bid, bid)) or {}
    flags_view = flags.view(b, fit=f if live_fit else None, collecting=coll,
                            robot=bool(active) and not (wait and wait["kind"] in orchestrator.QUEUE_MEMORY),
                            between=betw, selling=sells)
    return {**{k: b[k] for k in ("id", "name", "market_id", "door", "stage", "status", "status_reason", "folder",
                                 "autopilot", "auto_cadence", "cadence", "recommended_cadence", "cadence_reason",
                                 "status_refresh_hours", "created_at", "updated_at", "next_cycle_at", "started")},
            "market_name": m.get("name", b["market_id"]), "market_level": m.get("level"), "badges": m.get("badges", []),
            "orderbook": m.get("orderbook"),
            "open_questions": q, "open_checklist": ck, "checklist_earlier": earlier, "progress": own,
            "registering": any(t["registering"] for t in open_tasks),
            "last_fit": {**{k: f[k] for k in ("id", "engine", "status", "phase", "submitted_at", "updated_at", "error_code")},
                         "changed_at": p34.changed_at(f)} if f else None,
            "active_runs": [{"id": r["id"], "title": r["title"], "kind": r["kind"], "status": r["status"]} for r in active],
            "last_event": last_ev, "data_phase": rep.get("phase"), "data_summary": rep.get("summary"),
            "history_rows": hist.get("rows"), "current_rows": (mea.get("current") or {}).get("rows"),
            "positions": pos["n"], "pnl": pos["pnl"], "funnel": b["meta"].get("funnel"),
            "description_proposal": bool(b["meta"].get("description_proposal")) and not any(
                t["category"] == descriptions.PROPOSAL_CATEGORY for t in qrows),
            "publication": b["meta"].get("publication"), "spent_today": spent,
            "spent_total": round(paid.get("s") or 0, 4),
            "robots_total": round(max(0, (paid.get("s") or 0) - (paid.get("p") or 0)), 4),
            "stage_index": si, "stage_pct": None if stage_pct is None else round(stage_pct, 1),
            "progress_overall": round(overall, 4),
            "progress_label": progress_label(b, si, overall, betw, selling=sells),
            "working": b["status"] == "running" and (any(r["status"] == "running" for r in active) or live_fit),
            "robot_wait": wait,
            "collecting": coll,
            "between": betw,
            "fit_wait": orchestrator.fit_wait(b) if b["stage"] == "fit" and not active else None,
            "fit_handling": orchestrator.fit_handling(b, f) if f else None,
            "escalation": escalation,
            "attention": kind is not None, "attention_kind": kind, "attention_reason": reason[:300],
            "attention_link": link,
            "trades_ready_label": ready_label,
            "family_id": b.get("family_id") or "", "variant_label": b.get("variant_label") or "",
            "instrument": ins,
            "process": proc,
            "exit": ex_sum, "autopilot_exit": int(bool(b.get("autopilot_exit"))),
            "clone_of": b["meta"].get("clone_of"), "line_item_excerpt": contract.line_item_excerpt(b),
            "menu": {"id": cur["id"], "seq": cur["seq"], "status": cur["status"],
                     "label": menus._label(cur, menus.assembly_hold(cur, b))} if cur else None,
            "held_keys": held, "schedule_source": source, "next_menu": nxt,
            "next_retry": next_retry,
            "run_on": int(bool(b.get("run_on", 1))),
            "flags": flags_view,
            "state": state_view.view(b, live_fit=live_fit, menu=cur, between=betw, badge=flags_view.get("badge"),
                                     stage_pct=stage_pct, next_retry=next_retry,
                                     link_wait=browser_link.waiting(b["id"])),
            "auto_cadence": int(flags.run_on(b)),
            "tab_counts": {"tasks": {"n": q, "urgent": len(blocking_q), "label": _questions_label(q, len(blocking_q)),
                                     "portfolios": ready},
                           "menus": {"n": menu_q, "urgent": menu_urgent}, "portfolios": {"n": pf_n, "urgent": pf_n, "asked": len(pf_asked)},
                           "positions": {"n": held},
                           **({"overview": {"n": 1, "urgent": 1, "label": reason}}
                              if kind == "escalated" and not (link or {}).get("task") else {}),
                           **({"instrument": {"n": ins["waiting"], "urgent": ins["waiting"],
                                              "label": instrument.WORDS_UI["tab_waiting"]}}
                              if ins and ins.get("waiting") else {}),
                           **({"execute": {"n": ex_n + proc["waiting"],
                                           "urgent": ex_n + proc["waiting"] - proc["optional"],
                                           "label": " · ".join(x for x in (
                                               ex_sum.get("reason") if ex_n else "",
                                               proc["reason"] if proc["waiting"] else "") if x)}}
                              if ex_n + proc["waiting"] else {}),
                           **({"costs": cs_count} if (cs_count := cost_structure.tab_count(b)) else {}),
                           **({"risk": rk_count} if (rk_count := risk.tab_count(b)) else {})},
            "robot_idle_label": reconcile.robot_idle_label(b, active, nxt),
            "senior_review": _senior_banner(b, active),
            "metrics": {"labeled_rows": _first(rep_menus.get("labeled_rows"), hist.get("labeled_rows")),
                        "history_rows": _first(rep_menus.get("historical_rows"), hist.get("rows")),
                        "last_fit_status": f["status"] if f else None,
                        "positions": int(pos["open"] or 0), "pnl": pos["pnl"] if pos["n"] else None,
                        "spent_today": spent, "open_questions": q, "trades_ready": ready,
                        "trades_ready_ids": ready_ids,
                        "trades_ready_label": ready_label,
                        "trades_ready_short": portfolio.ready_short(ready, held_ready) if ready else "",
                        "checklist_blocking": ck_blocking}}


def _ids(text: Any) -> set[int]:
    """The ids of an SQL GROUP_CONCAT."""
    return {int(x) for x in str(text or "").split(",") if x.strip().isdigit()}


def _pf_ref(ref: Any) -> int | None:
    """The portfolio a task is about (ref portfolio:<id>)."""
    m = re.match(r"portfolio:(\d+)", str(ref or ""))
    return int(m.group(1)) if m else None


ATTENTION_TASK = {"label": "Open the task", "tip": "Open the task about this on the Tasks page"}


def _attention_tasks(kind: str | None, open_tasks: list[dict], ex: dict | None) -> list[dict]:
    """The open tasks this attention is about, by its cause: one of the same category that asks for something else (a cart to pay, another robot's question) is never named as its reason."""
    ref = lambda *heads: [t for t in open_tasks if str(t["ref"] or "").startswith(heads)]
    cat = lambda c: [t for t in open_tasks if t["category"] == c]
    if kind == "escalated":
        return cat(member_asks.ESCALATED)
    if kind == "process":
        return ref(bizproc_tasks.ISSUE)
    if kind != "exit" or not ex:
        return []
    if ex.get("waiting"):
        return ref(execution.TASK_REF)
    return cat(member_asks.EXIT) + ref(bizproc_tasks.GATE) if ex.get("state") == "gated" else \
        ref("exit-plan:") if ex.get("state") == "held" else []


def _questions_label(n: int, blocking: int) -> str:
    """The Questions tab's count, in words (its tip)."""
    if not n:
        return ""
    head = f"{n} open question{'s' if n != 1 else ''} for you"
    if not blocking:
        return head + " — none holds up the robot or a trade: answer when you can"
    return head + (" — it holds up the robot or a trade" if n == 1 else
                   f" — {blocking} of them hold{'s' if blocking == 1 else ''} up the robot or a trade")


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@app.get("/api/businesses")
def list_businesses():
    """Every business, the archived ones last as compact badges (archive.compact: nothing of them counts or blinks); each with its compact resource figures, read for the whole list at once."""
    from . import position_accounting
    bs = db.businesses(include_archived=True)
    res = footprint.compact_many(bs)
    unit = robot_models.unit()
    by_owner: dict[str, list[dict]] = {}
    for p in position_accounting.snapshot():
        by_owner.setdefault(p["business_id"], []).append(p)
    live = [_summary(b, res[b["id"]], unit=unit, position_rows=by_owner.get(b["id"], []))
            for b in bs if not archive.archived(b)]
    return live + [archive.compact(b, res[b["id"]]) for b in bs if archive.archived(b)]


@app.post("/api/businesses")
def create_business(body: dict = Body(...), request: Request = None):
    if not account.logged_in():
        raise HTTPException(401, "log in or choose local testing first")
    full = ops.capacity_refusal()
    if full:
        raise HTTPException(409, full)
    c = caller.of(request)
    _refuse_secret(steer=body.get("steer"))
    robot_models.claim_refusal(body.get("robot_model"), request)
    version, link_key = body.get("version"), body.get("link_key") or None
    if version is not None and (isinstance(version, bool) or not isinstance(version, int) or version < 1):
        raise HTTPException(422, "version must be a market version number (1, 2, …)")
    if link_key is not None and not (isinstance(link_key, str) and appstore.LINK_KEY.fullmatch(link_key)):
        raise HTTPException(422, appstore.LINK_WORDS["bad_link"])
    try:
        b = businesses.create(body["market_id"], name=body.get("name"), door=body.get("door") or "new",
                              intro=body.get("intro") or "", params=body.get("params") or None,
                              description=body.get("description") or None,
                              robot_model=str(body.get("robot_model") or "").strip() or None,
                              version=version, link_key=link_key)
    except appstore.NotEntitled as e:
        raise appstore.refusal(e, request)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if _starts(body, c):
        orchestrator.start_robot(b["id"], body.get("steer"), who=c["label"])
    elif str(body.get("steer") or "").strip():
        db.merge_meta(b["id"], claim_steer={"text": str(body["steer"]).strip(), "at": time.time()})
    return _summary(db.business(b["id"]))


def _starts(body: dict, c: dict, member_default: bool = True) -> bool:
    start = (body or {}).get("start")
    if c["agent"] and c.get("name") == bizchat_gate.agent_name():
        return False
    return start is True if c["agent"] else bool(start if start is not None else member_default)


@app.post("/api/compile_existing")
def compile_existing(body: dict = Body(...)):
    text = (body.get("text") or "").strip()
    if len(text) < 30:
        raise HTTPException(422, "describe the business in a few sentences")
    try:
        return navigator.compile_existing(text)
    except llm.LLMError as e:
        raise HTTPException(502, str(e))


META_HIDDEN = ("stage_history", "status_reason_full", "labels_review_basis", "labels_review_md",
               "senior_coverage", "senior_recheck",
               "risk_paths_step", "risk_step", "risk_checked", "risk_assess",
               "risk_consent", "risk_step_waits", "risk_step_blocked", "risk_rework_at", "risk_fresh_thread",
               "risk_rebuilt", "risk_closed_told", "risk_noted")


@app.get("/api/businesses/{bid}")
def get_business(bid: str):
    b = _biz(bid)
    out = _summary(b)
    out.update(description=b["description"], params=b["params"], meta={k: v for k, v in b["meta"].items()
                                                                        if k not in META_HIDDEN},
               stage_history=b["meta"].get("stage_history", [])[-30:],
               status_reason_full=orchestrator.status_reason_full(b),
               description_proposal=descriptions.proposal_view(b),
               hyperc_answers=hyperc_answers.view(b),
               setup_notice=(market_setup.notice_words(b["meta"]["setup"])
                             if isinstance(b["meta"].get("setup"), dict) else None),
               answer_words=answer_router.page_words(),
               p34_description=descriptions.description_tab(b),
               license_note=_license_note(b),
               fit_now_tip=safety.fit_now_tip(safety.cache_offered(b)),
               autopilot_words=execution.switch_words(b))
    return out


@app.get("/api/businesses/{bid}/digest")
def digest(bid: str, since: str = ""):
    b = _biz(bid)
    return watch.digest(b, _summary(b), since)


@app.post("/api/businesses/{bid}/hyperc-answers/{eid}/forget")
def forget_hyperc_answer(bid: str, eid: str):
    """Take one of the HyperC team's answers out of the robots' context now (it is archived, never deleted)."""
    _biz(bid)
    if not hyperc_answers.forget(bid, eid):
        raise HTTPException(404, "no such answer in the robots' context (already archived?)")
    return hyperc_answers.view(db.business(bid))


NAME_MAX = 80
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def valid_name(v: Any) -> str:
    if not isinstance(v, str):
        raise HTTPException(422, "The name must be text.")
    name = v.strip()
    if not name:
        raise HTTPException(422, "The name cannot be empty.")
    if len(name) > NAME_MAX:
        raise HTTPException(422, f"The name is too long — {NAME_MAX} characters at most (this one has {len(name)}).")
    if CONTROL_CHARS.search(name):
        raise HTTPException(422, "The name cannot contain line breaks, tabs or other control characters.")
    return name


@app.patch("/api/businesses/{bid}")
def patch_business(bid: str, body: dict = Body(...), request: Request = None):
    old = _biz(bid)
    who = caller.label(request)
    if any(k in body for k in ("p34_model", "p34_api_mode")) and not caller.is_member(who):
        raise HTTPException(403, "Only the member changes the P34 model and API mode for this market")
    p34_patch = _validate_p34_settings(body, old)
    allowed = {"name", "autopilot", "autopilot_exit", "auto_cadence", "cadence", "status_refresh_hours"}
    fields = {k: v for k, v in body.items() if k in allowed}
    model_changed = robot_models.set_business_model(old, body["robot_model"], who) if "robot_model" in body else False
    if "name" in fields:
        fields["name"] = valid_name(fields["name"])
        if fields["name"] == old["name"]:
            del fields["name"]
    if "cadence" in fields and fields["cadence"] and not orchestrator.scheduler_scripts.parse_every(fields["cadence"]):
        raise HTTPException(422, "cadence: e.g. 15m, 2h, 1d, weekly")
    if "cadence" in fields and schedule.current(bid):
        if (fields["cadence"] or "") != (old["cadence"] or ""):
            raise HTTPException(409, "This business follows its schedule — change it on the Schedule tab")
        del fields["cadence"]
    run = fields.pop("auto_cadence", None)
    if "autopilot" in fields:
        fields["autopilot"] = 1 if fields["autopilot"] else 0
    if "autopilot_exit" in fields:
        fields["autopilot_exit"] = 1 if fields["autopilot_exit"] else 0
        execution.check_patch(old, body, who)
    if "cadence" in fields:
        fields["next_cycle_at"] = None
    if fields.get("autopilot") and demo.on():
        raise HTTPException(409, "demo mode keeps autopilot off — stop the demo first (Settings → Demo mode)")
    if "autopilot" in fields and (refusal := safety.autopilot_refusal(bool(fields["autopilot"]), old, who)):
        raise HTTPException(403, refusal)
    limit = autopay.check_patch(old, body, who) if "autopilot" in fields else None
    browser_said = (cloud_browser.set_business_backend(bid, body["browser_backend"], browser_link.asking(request))
                    if "browser_backend" in body else None)
    if fields:
        db.update_business(bid, **fields)
    if "cadence" in fields and (fields["cadence"] or "") != (old["cadence"] or ""):
        db.merge_meta(bid, cadence_changed_at=time.time())
    if p34_patch:
        db.merge_meta(bid, **p34_patch)
    said = None
    if "autopilot" in fields:
        said = autopay.on_patch(old, bool(fields["autopilot"]), body, who, limit)
    if "autopilot_exit" in fields:
        said = execution.on_patch(old, bool(fields["autopilot_exit"]), body, who) or said
    if run is not None:
        try:
            flags.switch(bid, run=bool(run), who=who)
        except ValueError as e:
            raise HTTPException(409, str(e))
    if "autopilot" in fields:
        events.emit("supervisor", f"autopilot {'ON — the robot may commit trades through the market flow' if fields['autopilot'] else 'OFF'}"
                    f" (by {who})", business_id=bid)
    if "name" in fields:
        events.emit("system", f"renamed “{old['name']}” → “{fields['name']}”", business_id=bid)
    if "autopilot" in fields or "autopilot_exit" in fields:
        from . import bizproc
        bizproc.switched(bid)
    if "autopilot" in fields or "autopilot_exit" in fields or "name" in fields:
        businesses.write_agents_md(db.business(bid))
    events.state(bid, "business")
    if "name" in fields:
        events.state(None, "businesses")
    out = _summary(db.business(bid))
    if model_changed:
        out["said"] = robot_models.WORDS["saved"].format(label=robot_models.label(
            robot_models.business_model(db.business(bid))))
    if browser_said:
        out["said"] = browser_said
    if said:
        out["said"] = said
    return out


@app.put("/api/businesses/{bid}/description")
def put_description(bid: str, body: dict = Body(...), request: Request = None):
    b = _biz(bid)
    _refuse_secret_lines("description", body.get("text"), b.get("description") or "")
    before = _accepted_sig(b)
    out = {"ok": True, "params": businesses.set_description(bid, body.get("text") or "",
                                                            who=caller.role(caller.label(request)),
                                                            promote=True)["params"]}
    said = descriptions.saved_words(b, before)
    return {**out, "said": said} if said else out


def _accepted_sig(b: dict) -> str | None:
    try:
        return descriptions.accepted(b)["sig"]
    except Exception:
        return None


@app.post("/api/businesses/{bid}/params")
def post_params(bid: str, body: dict = Body(...), request: Request = None):
    b = _biz(bid)
    params = body.get("params") or {}
    if isinstance(params, dict):
        old = b.get("params") if isinstance(b.get("params"), dict) else {}
        _refuse_secret(**{f"params.{k}": str(v) for k, v in params.items()
                          if v is not None and str(v) != str(old.get(k))})
    before = _accepted_sig(b)
    b = businesses.set_params(bid, params, who=caller.role(caller.label(request)), promote=True)
    said = descriptions.saved_words(b, before)
    return {"ok": True, "description": b["description"], "params": b["params"], **({"said": said} if said else {})}


@app.post("/api/businesses/{bid}/description/proposal")
def proposal(bid: str, body: dict = Body(...), request: Request = None):
    _biz(bid)
    try:
        descriptions.decide_proposal(bid, bool(body.get("apply")),
                                     who=caller.label(request) if request is not None else caller.MEMBER)
    except LookupError:
        raise HTTPException(404, "no proposal")
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/businesses/{bid}/start")
def start(bid: str, body: dict = Body(default={}), request: Request = None):
    """Start = DATA and RUN on (a steer goes to the first run of a business never started)."""
    _biz(bid)
    steer = (body or {}).get("steer")
    _refuse_secret(steer=steer)
    try:
        flags.switch(bid, run=True, steer=steer, who=caller.label(request), agent_may_start=True)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return _summary(db.business(bid))


@app.post("/api/businesses/{bid}/pause")
def pause(bid: str, request: Request = None):
    _biz(bid)
    flags.switch(bid, data=False, who=caller.label(request))
    return _summary(db.business(bid))


@app.post("/api/businesses/{bid}/resume")
def resume(bid: str, body: dict = Body(default={}), request: Request = None):
    b = _biz(bid)
    archive.refuse_if_archived(b)
    body = body or {}
    who = caller.label(request)
    _refuse_secret(steer=body.get("steer"))
    fresh = lambda: orchestrator.restart_window(bid, f"{caller.third_person(who)} resumed the business")
    if b["status"] == "paused" or not b["started"]:
        fresh()
        try:
            flags.switch(bid, run=True, steer=body.get("steer"), who=who)
        except ValueError as e:
            raise HTTPException(409, str(e))
    elif b["status"] == "escalated" and not flags.run_on(b):
        raise HTTPException(409, flags.RUN_OFF + " — then Resume sends the robot back to the tables")
    else:
        fresh()
        orchestrator.resume(bid, body.get("steer"), refit=bool(body.get("refit")), who=who)
    return _summary(db.business(bid))


@app.post("/api/businesses/{bid}/action")
def action(bid: str, body: dict = Body(...), request: Request = None):
    b = _biz(bid)
    archive.refuse_if_archived(b)
    c = caller.of(request)
    if c["agent"] and not b["started"]:
        raise HTTPException(409, flags.NOT_STARTED)
    _refuse_secret(steer=body.get("steer"))
    if c["agent"] and body.get("action") == "publish_market":
        raise HTTPException(403, publishing.WORDS["agent"])
    if c["agent"] and body.get("action") == "fit_now":
        from . import applicability
        why = applicability.agent_fit_refusal(b)
        if why:
            raise HTTPException(403, why)
    try:
        out = orchestrator.run_action(bid, body.get("action") or "", body.get("steer"), who=c["label"],
                                      review=body.get("review"))
    except ValueError as e:
        raise HTTPException(422, str(e))
    if isinstance(out, dict) and out.get("run_id") and body.get("steer"):
        watch.mark_by(out["run_id"], c["label"])
    return out


@app.post("/api/businesses/{bid}/clone")
def clone(bid: str, body: dict = Body(default={}), request: Request = None):
    _biz(bid)
    c = caller.of(request)
    _refuse_secret(steer=(body or {}).get("steer"))
    full = ops.capacity_refusal()
    if full:
        raise HTTPException(409, full)
    try:
        nb = businesses.clone(bid, (body or {}).get("name"), accesses=connections.owner_refusal(request) is None)
    except businesses.NoRoom as e:
        raise HTTPException(409, str(e))
    except appstore.NotEntitled as e:
        raise appstore.refusal(e, request)
    if _starts(body, c):
        orchestrator.start_robot(nb["id"], (body or {}).get("steer"), who=c["label"])
    elif str((body or {}).get("steer") or "").strip():
        db.merge_meta(nb["id"], claim_steer={"text": str(body["steer"]).strip(), "at": time.time()})
    return _summary(db.business(nb["id"]))


AGENT_DELETE_REFUSED = ("Only the member deletes a business (its Settings tab → Delete): {who} may archive it instead "
                        "(POST businesses/<id>/archive) — nothing is lost, and the member can unarchive or delete it.")
AGENT_DELETE_REFUSED_LICENSE = ("(Archiving keeps its market's license in use; only the member can delete it to sell "
                                "or give the license away.)")


def _license_note(b: dict) -> dict | None:
    try:
        return licensing.delete_note(b)
    except Exception as e:
        events.emit("error", f"the delete dialog's license note: {type(e).__name__}: {str(e)[:300]}")
        return None


@app.delete("/api/businesses/{bid}")
def delete(bid: str, request: Request):
    """Delete a business — the member's alone."""
    b = _biz(bid)
    c = caller.of(request)
    if c["agent"]:
        words = AGENT_DELETE_REFUSED.format(who=c["label"][:1].upper() + c["label"][1:])
        raise HTTPException(403, f"{words} {AGENT_DELETE_REFUSED_LICENSE}" if _license_note(b) else words)
    held = ledger.delete_refusal(b)
    if held:
        raise HTTPException(409, held)
    note = _license_note(b)
    freed = None
    if note and not note["others"]:
        try:
            freed = {"text": licensing.WORDS["after_delete"].format(
                family=licensing.family_name(licensing.root_of(b)))}
        except Exception as e:
            events.emit("error", f"the after-delete license words: {type(e).__name__}: {str(e)[:300]}")
    codex_runner.stop_business(bid, "deleted")
    ram.stop_business(bid, "the business was deleted")
    execution.stop_business(bid, "the business was deleted")
    bizproc_ops.stop_business(bid)
    browser.forget(bid)
    chat = _bizchat()
    stop_chats = getattr(chat, "stop_business", None) if chat is not None else None
    if callable(stop_chats):
        try:
            stop_chats(bid)
        except Exception as e:
            events.emit("error", f"the chat turns of business {bid} were not stopped: {type(e).__name__}: "
                                 f"{str(e)[:300]}")
    try:
        businesses.delete(bid)
    except businesses.NotDeleted as e:
        raise HTTPException(409, str(e))
    footprint.forget(bid)
    watch.forget(bid)
    if chat is not None:
        try:
            chat.forget(bid)
        except Exception as e:
            events.emit("error", f"the chats of business {bid} were not removed: {type(e).__name__}: "
                                 f"{str(e)[:300]}")
    return {"ok": True, "license": freed}


@app.get("/api/businesses/{bid}/history-rules")
def history_rules_view(bid: str, fresh: int = 0):
    from . import history_rules
    return history_rules.cached(_biz(bid), force=bool(fresh))


@app.get("/api/businesses/{bid}/data")
def data(bid: str):
    b = _biz(bid)
    ds = db.q1("SELECT * FROM data_status WHERE business_id=?", (bid,)) or {}
    measured = db.jload(ds.get("measured"))
    if not measured:
        measured = p34.measure(b["folder"], window=fit_window.of(b), bid=b["id"])
    else:
        measured = datastream.resplit(b, measured) or measured
    cols = db.q("SELECT id, name, command, every_minutes, status, last_at, next_at, last_exit, failures, mem_max, "
                "mem_peak, mem_held_at, created_at, substr(last_output, -1500) last_output FROM collectors "
                "WHERE business_id=?", (bid,))
    mem = ram.collector_memory(b, cols)
    vol, late = datastream.collector_volume(bid, cols), datastream.overdue(b, cols)
    from . import refresh_check, senior
    return {"reported": db.jload(ds.get("reported")), "reported_at": ds.get("reported_at"), "measured": measured,
            "refresh": refresh_check.view(b),
            "measured_at": ds.get("measured_at"), "last_error": ds.get("last_error"),
            "collectors": [{**c, "memory": mem.get(c["id"]), "overdue": (late.get(c["id"]) or {}).get("label"),
                            "rows_24h": vol[c["id"]]["rows_24h"], "per_day_7d": vol[c["id"]]["per_day_7d"],
                            "volume": vol[c["id"]]} for c in cols],
            "labels": datastream.VOLUME_LABELS,
            "last_validate": b["meta"].get("last_validate"), "funnel": b["meta"].get("funnel"),
            "validate_warnings": senior.validate_warnings(b["meta"].get("last_validate")),
            "history_check": label_balance.view(b),
            **({"feature_columns": said} if (said := p34_columns.tile(b)) else {}),
            **({"unsettled": _unsettled_view(b, measured)} if p34.horizon_of(b) else
               {"unsettled": {"validate": lo}} if (lo := p34.validate_left_out_words(b["meta"].get("last_validate")))
               else {})}


UNSETTLED_PENDING = ("Which historical menus are unsettled (a write-off horizon of {h} periods: P34 leaves a menu out "
                     "while T != 0 and T + h > 0) is not counted in this measurement yet: the rows above were counted "
                     "without that horizon, so they may count menus P34 leaves out")
UNSETTLED_PENDING_LEARNED = ("Which historical menus are unsettled (a write-off horizon of {h} periods) is not counted "
                             "in this measurement yet; P34 learns them as open outcomes, so the rows above count them "
                             "with the settled ones")


def _unsettled_view(b: dict, measured: dict) -> dict:
    try:
        m = measured or {}
        pending, line = bool(m.get("split_pending")), p34.split_line(m)
        blk = m.get("unsettled")
        if not isinstance(blk, dict):
            from . import unsettled
            blk = unsettled.info(b)
        until, past = p34.left_until(p34.sent_counts(m), m) if line else ("", False)
        tip = ((fit_window.measured_split(p34.sent_counts(m), m) or {}).get("tip") or "") if line else ""
        lv = b["meta"].get("last_validate")
        vm = _validate_marks(b, lv) if p34.validate_left_out_words(lv) else {}
        return {"block": blk, "tiles": datastream.unsettled_tiles(m),
                "line": line, "until": until, "past": past, "tip": tip,
                "pending": (UNSETTLED_PENDING_LEARNED if blk.get("learned") else UNSETTLED_PENDING).format(
                    h=p34.horizon_of(b)) if pending else "",
                "validate": p34.validate_left_out_words(lv, past=bool(vm.get("validate_past"))), **vm}
    except Exception:
        return {"block": None, "tiles": {}, "line": "", "until": "", "past": False, "tip": "", "pending": "",
                "validate": ""}


VALIDATE_TIP = ("P34 left out {u} historical menu{us} of this request: {their} write-off was still ahead when this "
                "history was written. {They_are} sent as {they_are}, and {each} enters a fit once it is written off.")


def _validate_marks(b: dict, lv: dict) -> dict:
    out: dict = {}
    try:
        sent = lv.get("sent") if isinstance(lv.get("sent"), dict) else None
        kw = fit_window.past(b, sent, at=lv.get("at"))
        if isinstance(kw.get("block"), dict):
            out["validate_learned"] = bool(kw["block"].get("learned"))
        mk = fit_window.request_marks(sent, **kw)
        if mk and mk.get("unsettled"):
            out["validate_past"], out["validate_tip"] = bool(mk.get("past")), mk.get("tip") or ""
            if mk.get("until"):
                out["validate_until"] = mk["until"]
        else:
            u = int(lv["unsettled"]["menus"])
            out["validate_tip"] = VALIDATE_TIP.format(u=f"{u:,}", us="" if u == 1 else "s", **fit_window.they(u))
        rid = ((sent or {}).get("request") or {}).get("id")
        if kw["head"] and rid:
            from . import p34_confirm
            st = p34_confirm.judged_stamp(b["id"], rid)
            if st:
                out["validate_check"] = p34_confirm.line(b, st, kw["head"],
                                                         until=out.get("validate_until", ""))["label"]
    except Exception:
        pass
    return out


@app.post("/api/businesses/{bid}/data/measure")
def data_measure(bid: str):
    b = _biz(bid)
    archive.refuse_if_archived(b)
    m = p34.measure(b["folder"], window=fit_window.of(b), bid=b["id"])
    db.x("INSERT INTO data_status(business_id, measured, measured_at) VALUES(?,?,?) ON CONFLICT(business_id) DO UPDATE SET "
         "measured=excluded.measured, measured_at=excluded.measured_at", (bid, db.jdump(m), time.time()))
    datastream.on_measured(b, json.loads(db.jdump(m)))
    return m


@app.post("/api/collectors/{cid}/{op}")
def collector_op(cid: int, op: str):
    c = db.q1("SELECT * FROM collectors WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404)
    if op not in ("pause", "resume", "run"):
        raise HTTPException(422, "op: pause | resume | run")
    if not (op == "run" and c["status"] == "paused"):
        db.update("collectors", "id", cid, {"status": "paused"} if op == "pause" else
                  {"next_at": time.time(), "mem_held_at": None, **({"status": "active"} if op == "resume" else {})})
        events.state(c["business_id"], "data")
    c = {**c, "status": "active"} if op == "resume" else c
    note = datastream.collect_waits(db.business(c["business_id"]) or {}, c) if op in ("resume", "run") else ""
    return {"ok": True, **({"note": note} if note else {})}


@app.get("/api/businesses/{bid}/table/{name}")
def table(bid: str, name: str, offset: int = 0, limit: int = 100, q: str = "", key: str = ""):
    b = _biz(bid)
    if name not in p34.TABLES:
        raise HTTPException(404, "unknown table")
    p = p34.table_path(b["folder"], name)
    if not p:
        return {"columns": [], "rows": [], "total": 0, "file": None}
    lo = max(0, offset)
    try:
        columns, page, total = p34.table_page(p, lo, lo + max(1, min(limit, 1000)), key=key, q=q)
    except Exception:
        return {"columns": [], "rows": [], "total": 0, "file": None}
    rows = json.loads(page.to_json(orient="records", date_format="iso"))
    return {"columns": columns, "rows": rows, "total": total, "file": p.name}


@app.get("/api/businesses/{bid}/fits")
def fits(bid: str):
    _biz(bid)
    rows = db.q(f"SELECT {orchestrator.fit_columns(('result',))} FROM fits WHERE business_id=? "
                "ORDER BY submitted_at DESC LIMIT 50", (bid,))
    blocks: dict = {}
    for f in rows:
        notice = predictions.safe_notice(f["id"], f)
        facts = _result_facts(f)
        f["p34_labeled"], f["p34_unlabeled"] = facts["groups"]
        f["changed_at"] = p34.changed_at(f)
        f["progress"] = db.jload(f["progress"])
        f["request"] = predictions.public_request(db.jload(f["request"]))
        sw = _sent_marked(f, blocks)
        f["sent_label"] = sw["label"]
        _mark_sent(f, sw)
        f["groups_label"] = fit_window.groups_words(f)
        f["selection"] = ({**facts["selection"], "engine": f.get("engine"), "model": f.get("model")}
                          if f["status"] == "done" else None)
        f["v2_label"] = calc_budget.fit_words(f)
        f["can_take"] = bool(p34.progressive(f) and f["status"] in p34.LIVE and p34.served(f))
        f["context_label"] = p34_context.fit_words(f)[1] or None
        for k in ("updates", "budget", "stopped"):
            f[k] = db.jload(f.get(k), None) if isinstance(f.get(k), str) else f.get(k)
        f["prediction_notice"] = notice
    return rows


_GROUPS_SQL = ("CASE WHEN json_valid(result) THEN json_extract(result, '$.labeled_rows') END p34_labeled, "
               "CASE WHEN json_valid(result) THEN json_extract(result, '$.unlabeled_rows') END p34_unlabeled")
_SEL_HEAD = ("CASE WHEN json_valid(result) THEN json_type(result) END top, "
             "CASE WHEN json_valid(result) THEN json_type(result, '$.menu') END mt, "
             "CASE WHEN json_valid(result) THEN json_type(result, '$.predicted_profit_sum') END pt, "
             "CASE WHEN json_valid(result) THEN json_extract(result, '$.predicted_profit_sum', '$.summary') END v")
_SEL_ROW = ("CASE WHEN j.type!='object' THEN 0 WHEN json_type(j.value, '$.qty') IN ('integer','real','true') "
            "THEN json_extract(j.value, '$.qty') > 0 ELSE 0 END")
_ODD_ROW = ("CASE WHEN j.type!='object' THEN 1 ELSE json_type(j.value, '$.qty') IN ('text','array','object') "
            "OR json_type(j.value, '$.profit') IN ('text','array','object') END")
_facts: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()
_facts_lock = threading.Lock()
FACTS_KEPT = 256


def _result_facts(f: dict) -> dict:
    done = f["status"] == "done"
    key = (f["id"], f.get("updated_at"), done)
    with _facts_lock:
        hit = _facts.get(key)
        if hit is not None:
            _facts.move_to_end(key)
            return hit
    h = db.q1(f"SELECT typeof(result) t, {_GROUPS_SQL}" + (f", {_SEL_HEAD}" if done else "") + " FROM fits WHERE id=?",
              (f["id"],)) or {"t": "null"}
    sel = _selection_sql(f["id"], h) if done else None
    if done and sel is None:
        res = (db.q1("SELECT result FROM fits WHERE id=?", (f["id"],)) or {}).get("result")
        sel = {k: v for k, v in p34.selection({"result": res}).items()
               if k in ("n_rows", "n_selected", "predicted_profit_sum", "summary")}
    out = {"groups": (h.get("p34_labeled"), h.get("p34_unlabeled")), "selection": sel}
    if h["t"] != "null":
        with _facts_lock:
            _facts[key] = out
            while len(_facts) > FACTS_KEPT:
                _facts.popitem(last=False)
    return out


def _selection_sql(fid: str, h: dict) -> dict | None:
    """_result_facts' selection of a done fit from its head (_SEL_HEAD) and SQLite's count of its menu; None: read it the old way."""
    if h["t"] == "null":
        return {"n_rows": 0, "n_selected": 0, "predicted_profit_sum": 0, "summary": None}
    if h["top"] != "object" or h["mt"] not in (None, "null", "array"):
        return None
    pps, summary = json.loads(h["v"])
    n = n_sel = 0
    if h["mt"] == "array":
        c = db.q1(f"SELECT COUNT(*) n, SUM({_SEL_ROW}) s, SUM({_ODD_ROW}) odd FROM fits f, "
                  "json_each(f.result, '$.menu') j WHERE f.id=?", (fid,))
        if c["odd"]:
            return None
        n, n_sel = int(c["n"]), int(c["s"] or 0)
    if h["pt"] is None:
        pps = sum((json.loads(t)[0] or 0) for (t,) in db.connect().execute(
            "SELECT json_extract(j.value, '$.profit', '$.qty') FROM fits f, json_each(f.result, '$.menu') j "
            f"WHERE f.id=? AND {_SEL_ROW} ORDER BY j.key", (fid,))) if n_sel else 0
    return {"n_rows": n, "n_selected": n_sel, "predicted_profit_sum": pps, "summary": summary}


def _sent_of(f: dict) -> dict | None:
    req = f.get("request")
    return req.get("sent") if isinstance(req, dict) else None


def _sent_marked(f: dict, blocks: dict | None = None) -> dict:
    sent = _sent_of(f)
    try:
        return fit_window.sent_words(sent, **attempts._late_block(f.get("business_id"), sent, f.get("submitted_at"),
                                                                  blocks))
    except Exception:
        return fit_window.sent_words(sent)


def _mark_sent(f: dict, sw: dict) -> None:
    mk = attempts._late_mark(sw.get("unsettled"))
    if mk:
        f["sent_unsettled"] = mk


@app.get("/api/fits/{fid}")
def fit(fid: str):
    f = db.q1(f"SELECT *, {_GROUPS_SQL} FROM fits WHERE id=?", (fid,))
    if not f:
        raise HTTPException(404)
    f["prediction_notice"] = predictions.safe_notice(fid, f)
    f["changed_at"] = p34.changed_at(f)
    f["progress"] = db.jload(f["progress"])
    f["request"] = predictions.public_request(db.jload(f["request"]))
    sw = _sent_marked(f)
    f["sent_label"] = sw["label"]
    _mark_sent(f, sw)
    f["groups_label"] = fit_window.groups_words(f)
    f["selection"] = p34.selection(f) if f["status"] == "done" else None
    f["result"] = None
    f["v2"] = p34.v2_state(f) if p34.progressive(f) else None
    f["v2_label"] = calc_budget.fit_words(f)
    f["updates"] = db.jload(f.get("updates"), []) if isinstance(f.get("updates"), str) else f.get("updates")
    f["budget"] = db.jload(f.get("budget"), None) if isinstance(f.get("budget"), str) else f.get("budget")
    f["stopped"] = db.jload(f.get("stopped"), None) if isinstance(f.get("stopped"), str) else f.get("stopped")
    f["can_take"] = bool(p34.progressive(f) and f["status"] in p34.LIVE and p34.served(f))
    f["context_label"] = p34_context.fit_words(f)[1] or None
    return f


@app.post("/api/fits/{fid}/stop")
def fit_stop(fid: str, request: Request):
    f = db.q1("SELECT * FROM fits WHERE id=?", (fid,))
    if not f:
        raise HTTPException(404)
    if not p34.progressive(f) or f["status"] not in p34.LIVE:
        raise HTTPException(409, "only a fit still calculating on P34's v2 API can be stopped with its portfolio so far")
    if not p34.served(f):
        raise HTTPException(409, "P34 has not served a portfolio with a trade yet — wait for its first update, or "
                                 "Cancel the fit")
    b = db.business(f["business_id"])
    if not b:
        raise HTTPException(404)
    who = caller.label(request)
    m = menus.get(f["menu_id"]) if f.get("menu_id") else None
    nf = orchestrator.end_calculation(b, f, m, {"op": "stop", "by": "member",
                                                "why": f"{who} took the portfolio served so far"})
    if not nf:
        raise HTTPException(502, "P34 did not stop the calculation — try again")
    n = p34.selection(nf)["n_selected"] if nf["status"] == "done" else 0
    return {"ok": True, "status": nf["status"],
            "said": (f"The calculation was stopped: the portfolio served so far ({n} trade{'s' if n != 1 else ''}) "
                     "goes on" if nf["status"] == "done" else "The calculation was stopped")}


@app.post("/api/fits/{fid}/cancel")
def fit_cancel(fid: str):
    f = db.q1("SELECT * FROM fits WHERE id=?", (fid,))
    if not f:
        raise HTTPException(404)
    took = orchestrator.claim_fit(fid, finished=False)
    try:
        res = p34.cancel(fid)
    except p34.P34Error as e:
        if took:
            db.update("fits", "id", fid, {"handled_at": None})
        raise HTTPException(e.status, str(e.detail))
    now = time.time()
    db.update("fits", "id", fid, {"status": "failed", "error_code": "fit_canceled", "canceled_by": "member",
                                  "updated_at": now, "changed_at": now})
    events.emit("supervisor", "fit cancelled by the member — the robot waits for your instruction",
                business_id=f["business_id"])
    b = db.business(f["business_id"])
    if b:
        try:
            ended = db.q1("SELECT * FROM fits WHERE id=?", (fid,)) or f
            attempts.on_fit_terminal(b, ended)
            menus.on_fit_terminal(b, ended)
        except Exception as e:
            events.emit("error", f"the menu did not follow the cancelled fit {fid}: {e}", business_id=b["id"])
    events.state(f["business_id"], "fits")
    return res


@app.get("/api/businesses/{bid}/trades")
def trades(bid: str):
    b = _biz(bid)
    rows = db.q("SELECT * FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 100", (bid,))
    try:
        pays_on = autopay.on(b)
    except Exception:
        pays_on = False
    from . import portfolio_confidence
    for r in rows:
        r.update(portfolio_confidence.compact(r))
        try:
            r["words"] = sizing.old_view(r, b)
        except Exception:
            r["words"] = None
        r["prediction_notice"] = predictions.safe_notice(r.get("fit_id"))
        r["lines"] = db.jload(r["lines"], [])
        r["meta"] = db.jload(r["meta"], {})
        try:
            r["placed_lines"] = portfolio.placement_lines(r) if sizing.is_placed(r) else None
        except Exception:
            r["placed_lines"] = None
        try:
            r["robot_pays"] = bool(pays_on and r["status"] in portfolio.READY
                                   and autopay.who_pays(b, portfolio._parse(r)) == "robot_browser")
        except Exception:
            r["robot_pays"] = False
        r["open_cart"] = autopay.open_href(b, r) if r["status"] in portfolio.READY else ""
    from . import position_accounting
    positions = position_accounting.for_business(bid)
    positions.sort(key=lambda p: (-float(p.get("updated_at") or 0), str(p["id"])))
    return {"trades": rows,
            "positions": [dict(p, detail=db.jload(p["detail"], {})) for p in positions]}


TRADE_OPS = {"commit": "commit", "cancel": "discard"}


@app.post("/api/trades/{tid}/{op}")
def trade_op(tid: int, op: str, request: Request):
    if op not in TRADE_OPS:
        raise HTTPException(422, "op: commit | cancel")
    c = caller.of(request)
    return portfolio.apply_op(tid, TRADE_OPS[op], {}, who=c["label"] if c["agent"] else "member")


def _with_answer_rule(rows: list[dict]) -> list[dict]:
    """Whose each open question is to answer — the digest's rule (watch.answer_rule: an agent's answer to the member's own is refused): `answer_by`, `answer_by_why`, `answer_by_label`, `answer_by_trigger`."""
    for t in rows:
        if t.get("list") == "question" and t.get("status") == "open":
            r = watch.answer_rule(t)
            t.update(answer_by=r["who"], answer_by_why=r["why"], answer_by_label=r["label"],
                     answer_by_trigger=r["trigger"])
    return rows


def _search(q: str) -> tuple[str, list]:
    """An optional `q=` of the task lists (task_views.search_sql): a number → that id, words → title/body/answer."""
    if len(q or "") > task_views.SEARCH_MAX:
        raise HTTPException(422, task_views.WORDS_UI["too_long"].format(n=task_views.SEARCH_MAX))
    return task_views.search_sql(q)


def _own_page(request: Any) -> bool:
    """The member's own screen asks — no agent, no guest of a shared app: only there a task has buttons that decide."""
    return request is not None and not caller.of(request)["agent"] and not app_access.viewer(request)["guest"]


@app.get("/api/businesses/{bid}/tasks")
def tasks(bid: str, list: str = "", q: str = "", request: Request = None):
    b = _biz(bid)
    sql = "SELECT * FROM tasks t WHERE business_id=?"
    args: list = [bid]
    if list:
        sql += " AND list=?"
        args.append(list)
    more, more_args = _search(q)
    rows = db.q(sql + more + " ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, created_at DESC", args + more_args)
    return _with_answer_rule(task_views.decorate(rows, businesses={bid: b}, member=_own_page(request)))


@app.get("/api/tasks")
def all_tasks(status: str = "open", q: str = "", request: Request = None):
    more, more_args = _search(q)
    rows = db.q("SELECT t.*, b.name business_name FROM tasks t LEFT JOIN businesses b ON b.id=t.business_id "
                f"WHERE t.status=? AND COALESCE(b.status, '')!='archived'{more} ORDER BY t.created_at DESC LIMIT 200",
                (status, *more_args))
    return task_views.decorate(rows, member=_own_page(request))


@app.get("/api/tasks/history")
def tasks_history(status: str = "open", q: str = "", bid: str = "", list: str = "", limit: int = task_views.PAGE,
                  before: int | None = None, request: Request = None):
    if status not in ("open", "closed", "all"):
        raise HTTPException(422, "status: open | closed | all")
    if list not in ("", "question", "checklist", "todo"):
        raise HTTPException(422, "list: question | checklist | todo")
    if bid:
        _biz(bid)
    try:
        out = task_views.history(status, q, bid, list, limit, before)
    except ValueError as e:
        raise HTTPException(422, str(e))
    b = db.business(bid) if bid else None
    out["tasks"] = _with_answer_rule(task_views.decorate(out["tasks"], businesses={bid: b} if b else None,
                                                         member=_own_page(request)))
    timeline = status == "open" and not (q or "").strip() and not list
    out["portfolios"] = portfolio_tasks.cards(bid or None) if timeline else []
    if timeline:
        out["plan_words"] = weekplan.WORDS_UI
    return out


ANSWER_HOOKS: list = []
member_tasks.register_hooks(ANSWER_HOOKS)
portfolio.register_hooks(ANSWER_HOOKS)
schedule.register_hooks(ANSWER_HOOKS)
orchestrator.register_hooks(ANSWER_HOOKS)
labels.register_hooks(ANSWER_HOOKS)
applicability.register_hooks(ANSWER_HOOKS)
instrument.register_hooks(ANSWER_HOOKS)
robot_models.register_hooks(ANSWER_HOOKS)
autopay.register_hooks(ANSWER_HOOKS)
market_updates.register_hooks(ANSWER_HOOKS)
p34_context.register_hooks(ANSWER_HOOKS)
ugs_trust.register_hooks(ANSWER_HOOKS)
investigation.register_hooks(ANSWER_HOOKS)
contract.register_hooks(ANSWER_HOOKS)
descriptions.register_hooks(ANSWER_HOOKS)
outcome_choice.register_hooks(ANSWER_HOOKS)
test_trades.register_hooks(ANSWER_HOOKS)
ugs.register_health_hooks(ANSWER_HOOKS)
execution.register_hooks(ANSWER_HOOKS)
prediction_recalculation.register_hooks(ANSWER_HOOKS)
cost_structure.register_hooks(ANSWER_HOOKS)
competition.register_hooks(ANSWER_HOOKS)
risk.register_hooks(ANSWER_HOOKS)
browser_link.register_hooks(ANSWER_HOOKS)
OWNER_ONLY_CATEGORIES = ("ugs_trust", "ugs_health", prediction_recalculation.CATEGORY, cost_structure.CATEGORY,
                         risk.CATEGORY, browser_link.CATEGORY, browser_link.ACCESS_CATEGORY, *member_tasks.CATEGORIES)


def _answer_task(tid: int, ans: str, who: str = caller.MEMBER, route: bool = False) -> str:
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    routing = bool(t and route and t["business_id"] and answer_router.routes(t))
    if routing:
        bw = db.business(t["business_id"])
        w = orchestrator.waited_question(bw["id"]) if bw and bw["status"] == "needs_user" else None
        t = {**t, "_waited": bool(w and w["id"] == tid)}
    if not t or not codex_runner.claim("UPDATE tasks SET status='answered', answer=?, answered_by=?, answer_seen=0, "
                                       "routed=?, updated_at=? WHERE id=? AND status='open'",
                                       (ans, who, answer_router.routing_mark() if routing else None, time.time(), tid)):
        cur = db.q1("SELECT status FROM tasks WHERE id=?", (tid,)) or {"status": "gone"}
        if route:
            raise HTTPException(409, f"this question is already {cur['status']} — refresh to see where the robot is")
        return ""
    agent = not caller.is_member(who)
    events.emit("user", (f"answer from {who} to “{t['title']}”: {ans}" if agent else f"answer to “{t['title']}”: {ans}"),
                business_id=t["business_id"], data={"task_id": tid, "category": t.get("category") or ""})
    t = {**t, "answered_by": who, "status": "answered", "answer": ans}
    b = db.business(t["business_id"]) if t["business_id"] else None
    if agent:
        title, said = task_views.clip_words(t["title"], 120), task_views.clip_words(ans, 200)
        db.notify(t["business_id"], "info", f"{('“' + b['name'] + '”: ') if b else ''}{who[:1].upper()}{who[1:]} "
                                            f"answered the robot's question “{title}”: {said}", task_id=tid)
    took_now = ""
    n0 = int((db.q1("SELECT MAX(id) m FROM notifications") or {}).get("m") or 0)
    if b and b["status"] in ("budget", "resources", "archived") and \
            (t.get("category") or "") in orchestrator.SETTING_QUESTION_CATEGORIES:
        since = time.time()
        took_now = run_hooks(t, ans, routing)
        if took_now:
            said = orchestrator.answer_said(t["business_id"], since, took=took_now)
    if took_now:
        pass
    elif b and b["status"] in ("budget", "resources", "archived"):
        said = orchestrator.hold_answer(b["id"], tid)
        if route and answer_router.routes(t) and answer_router.is_typed(t, ans):
            answer_router.mark_pending(tid)
    else:
        since = time.time()
        took = act_on_answer(t, ans, route=route)
        if took == "routed":
            said = answer_router._routed(db.q1("SELECT routed FROM tasks WHERE id=?", (tid,))).get("said") or ""
        else:
            said = orchestrator.answer_said(t["business_id"], since, took=took)
    if routing:
        answer_router.unmark_routing(tid)
    said = asked_again_said(tid, n0) or member_tasks.said(tid) or said
    events.state(t["business_id"], "tasks")
    return said


def asked_again_said(tid: int, since_note: int) -> str:
    if (db.q1("SELECT status FROM tasks WHERE id=?", (tid,)) or {}).get("status") != "open":
        return ""
    n = db.q1("SELECT text FROM notifications WHERE task_id=? AND id>? ORDER BY id DESC LIMIT 1", (tid, since_note))
    return (n or {}).get("text") or ASKED_AGAIN


ASKED_AGAIN = "Your answer was not read as one of the question's answers — the question is open again."


def act_on_answer(t: dict, ans: str, route: bool = False) -> str:
    routing = route and answer_router.routes(t)
    took = run_hooks(t, ans, routing)
    if took:
        return took
    b = db.business(t["business_id"]) if t["business_id"] else None
    if b and b["status"] == "paused":
        if routing:
            answer_router.record_kept(t, orchestrator.ANSWER_OFF)
        return ""
    if b and instrument.holds_answer(b, t):
        if routing:
            answer_router.record_kept(t, instrument.WORDS["answer_held"])
        return ""
    if b and b["status"] == "needs_user" and (not routing or not answer_router.is_typed(t, ans)):
        since = time.time()
        res = orchestrator.act_on_answer(b["id"], t["title"], ans, who=t.get("answered_by") or caller.MEMBER)
        queued = db.q1("SELECT id FROM runs WHERE business_id=? AND kind='main' AND status IN ('queued','running') "
                       "AND created_at>=?", (b["id"], since - 1))
        if routing:
            try:
                answer_router.record_default(t, ans, (queued or {}).get("id"),
                                             refused=(res or {}).get("detail") if isinstance(res, dict) else None)
            except Exception as e:
                events.emit("error", f"recording the answer's default failed: {e}", business_id=t["business_id"])
        return "main"
    if routing:
        since = time.time()
        try:
            answer_router.route(t, ans)
        except Exception as e:
            try:
                answer_router.record_failure(t, e, since)
            except Exception as e2:
                events.emit("error", f"the answer router failed: {e}; recording it failed: {e2}",
                            business_id=t["business_id"])
                return ""
        return "routed"
    return ""


def run_hooks(t: dict, ans: str, routing: bool) -> str:
    """The feature hooks (ANSWER_HOOKS) on an answer — act_on_answer's first step, and the held answers' when the wait ends (orchestrator.release_answers: a typed one is routed only when no hook takes it)."""
    if routing:
        try:
            agents.register_hooks()
            ops.ensure_hooks()
        except Exception as e:
            events.emit("error", f"answer hooks could not be registered: {e}", business_id=t["business_id"])
    b = db.business(t["business_id"]) if t["business_id"] else None
    waited = bool(b) and b["status"] == "needs_user"
    for hook in ANSWER_HOOKS:
        try:
            res = hook(t, ans)
            if res:
                if isinstance(res, dict) and res.get("kept"):
                    answer_router.record_hook(t, "hook", kept=res)
                    return "routed"
                now = db.business(t["business_id"]) if waited else None
                took = "main" if now and now["status"] == "running" else "hook"
                cur = db.q1("SELECT status, answered_by FROM tasks WHERE id=?", (t["id"],)) or {}
                noted = took == "hook" and cur.get("answered_by") != t.get("answered_by")
                if routing and cur.get("status") != "open" and not noted:
                    answer_router.record_hook(t, took)
                return took
        except Exception as e:
            if t.get("category") == prediction_recalculation.CATEGORY:
                try:
                    db.x("UPDATE tasks SET answer_seen=1,routed=? WHERE id=?",
                         (db.jdump({"decision": "hook", "by": "rules", "said":
                                    "The recalculation request could not be confirmed. Check the current menu "
                                    "before trying again; normal work can continue.",
                                    "prediction_recalculation": {"state": "unconfirmed"}}), t["id"]))
                except Exception:
                    pass
                return "hook"
            events.emit("error", f"answer hook failed: {e}", business_id=t["business_id"])
    return ""


@app.post("/api/tasks/{tid}/{op}")
def task_op(tid: int, op: str, body: dict = Body(default={}), request: Request = None):
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    if not t:
        raise HTTPException(404)
    c = caller.of(request)
    said = routed = None
    after: dict = {}
    own = op in bizproc_ops.ITEM_OPS and bizproc_ops.members_ref(t["ref"])
    if own:
        bizproc_view.member_only(request)
    if op in bizproc_ops.ITEM_OPS and registration.members(t):
        app_access._member_only(request)
    if op in bizproc_ops.ITEM_OPS and connection_ask.guards(t) and (why := connections.owner_refusal(request)):
        raise HTTPException(403, why)
    if op == "answer" and (refusal := bizproc_ops.answer_refusal(t)):
        raise HTTPException(422, refusal)
    if op == "answer":
        ans = ((body or {}).get("answer") or "").strip()
        if not ans:
            raise HTTPException(422, "answer is required")
        if t["status"] != "open":
            raise HTTPException(409, f"this question is already {t['status']} — refresh to see where the robot is")
        if c["agent"] and t["list"] == "question" and (refusal := watch.answer_refusal(t)):
            raise HTTPException(403, refusal)
        if refusal := test_trades.answer_refusal(t, ans):
            raise HTTPException(422, refusal)
        if (t.get("category") or "") in OWNER_ONLY_CATEGORIES or t.get("ref") == exit_content.CONSENT_REF:
            app_access._member_only(request)
        if investigation.owner_only(t, ans):
            risk.refuse_guest(request)
        if refusal := execution.answer_refusal(t, ans):
            raise HTTPException(422, refusal)
        if refusal := member_tasks.refusal(t, "answer", ans, str((body or {}).get("read") or "")):
            raise HTTPException(409, refusal)
        if t.get("category") == prediction_recalculation.CATEGORY:
            try:
                refusal = prediction_recalculation.answer_refusal(t, ans)
            except Exception:
                refusal = None
            if refusal:
                raise HTTPException(422, refusal)
        if t.get("vault_name") and t["list"] == "question" and ans not in db.jload(t["options"], []):
            raise HTTPException(422, vault.answer_refusal(t))
        _refuse_secret(answer=ans)
        if vault.looks_like_key(ans):
            raise HTTPException(422, vault.answer_refusal(t))
        said = _answer_task(tid, ans, c["label"], route=True)
        routed = answer_router.reply(answer_router._routed(db.q1("SELECT routed FROM tasks WHERE id=?", (tid,))))
        registration.task_closed(t, op, c["label"])
    elif op == "proposal":
        return answer_router.proposal_outcome(t, body, c)
    elif op in ("done", "reopen", "dismiss"):
        if c["agent"] and t["list"] == "question" and (refusal := watch.answer_refusal(t)):
            raise HTTPException(403, refusal)
        if (t.get("category") or "") in OWNER_ONLY_CATEGORIES or t.get("ref") == exit_content.CONSENT_REF:
            app_access._member_only(request)
        if str(t.get("ref") or "").startswith(exit_content.ITEM_REF) and content_rights.guest(request):
            raise HTTPException(403, exit_content.WORDS["err"]["guest"])
        if refusal := exit_content.item_refusal(t, op, body):
            raise HTTPException(409, refusal)
        if member_tasks.kind(t):
            if c["agent"]:
                raise HTTPException(403, watch.answer_refusal(t))
            if refusal := member_tasks.refusal(t, op, read=str((body or {}).get("read") or "")):
                raise HTTPException(409, refusal)
        if op == "reopen" and (refusal := test_trades.reopen_refusal(t)):
            raise HTTPException(409, refusal)
        if op == "reopen" and (body or {}).get("question_review") and (refusal := question_review.reopen_refusal(t)):
            raise HTTPException(409, refusal)
        with bizproc._lock if own else contextlib.nullcontext():
            if own and (refusal := bizproc_ops.item_refusal(tid, op, body)):
                raise HTTPException(409, refusal)
            db.x("UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                 ({"done": "done", "reopen": "open", "dismiss": "dismissed"}[op], time.time(), tid))
            if own:
                after = bizproc_ops.task_closed(t, op, c["label"], body)
        outcome_choice.task_closed(t, op, c["label"])
        test_trades.task_closed(t, op, c["label"])
        ugs_trust.task_closed(t, op, c["label"])
        execution.task_closed(t, op, c["label"])
        risk.task_closed(t, op, c["label"])
        question_review.task_closed(t, op, c["label"])
        if not own:
            bizproc_ops.task_closed(t, op, c["label"])
        browser_link.task_closed(t, op, c["label"])
        registration.task_closed(t, op, c["label"])
    else:
        raise HTTPException(422, "op: answer | done | reopen | dismiss | proposal")
    events.state(t["business_id"], "tasks")
    events.state(t["business_id"], "checklist")
    again = op == "answer" and (db.q1("SELECT status FROM tasks WHERE id=?", (tid,)) or {}).get("status") == "open"
    return {"ok": True, **after, **({"said": said} if said else {}), **({"routed": routed} if op == "answer" and routed else {}),
            **({"asked_again": True} if again else {})}


@app.post("/api/businesses/{bid}/tasks")
def add_task(bid: str, body: dict = Body(...), request: Request = None):
    _biz(bid)
    title = (body.get("title") or "").strip()
    if not title:
        raise HTTPException(422, "title")
    _refuse_secret(title=title, body=body.get("body"))
    c = caller.of(request)
    tid = db.insert("tasks", {"business_id": bid, "list": body.get("list") or "todo", "title": title,
                              "body": body.get("body") or "", "owner": "user", "status": "open",
                              "created_by": c["label"] if c["agent"] else "member",
                              "created_at": time.time(), "updated_at": time.time()})
    events.state(bid, "tasks")
    return {"ok": True, "id": tid}


@app.get("/api/businesses/{bid}/monitors")
def monitors(bid: str):
    _biz(bid)
    return db.q("SELECT * FROM monitors WHERE business_id=?", (bid,))


@app.post("/api/monitors/{mid}/{op}")
def monitor_op(mid: int, op: str):
    m = db.q1("SELECT * FROM monitors WHERE id=?", (mid,))
    if not m:
        raise HTTPException(404)
    db.update("monitors", "id", mid, {"status": "paused" if op == "pause" else "active",
                                      "next_at": time.time() if op == "run" else m["next_at"]})
    events.state(m["business_id"], "monitors")
    return {"ok": True}


@app.get("/api/businesses/{bid}/screenshots")
def screenshots(bid: str, request: Request = None):
    _biz(bid)
    rows = db.q("SELECT id, ts, url, title, run_id FROM screenshots WHERE business_id=? ORDER BY id DESC LIMIT 60", (bid,))
    return registration_run.shots_for(request, rows)


@app.get("/api/screenshots/{sid}")
def screenshot(sid: int, request: Request = None):
    s = db.q1("SELECT * FROM screenshots WHERE id=?", (sid,))
    if not s or not pathlib.Path(s["path"]).exists():
        raise HTTPException(404)
    if said := registration_run.shot_hidden(s["run_id"], request):
        raise HTTPException(403, said)
    return FileResponse(s["path"], media_type="image/png")


MANUAL_INPUT = {"mouse", "drag", "wheel", "key", "keys", "nav", "open", "tab", "tab_new", "close_tab", "viewport",
                "done_tab"}
KEY_RE = re.compile(r"^(?:(?:Control|Shift|Alt|Meta|ControlOrMeta)\+)*(?:[A-Za-z0-9]|[`\-=\[\]\\;',./]|F[0-9]{1,2}|"
                    r"Enter|NumpadEnter|Tab|Backspace|Delete|Escape|Arrow(?:Up|Down|Left|Right)|Home|End|PageUp|"
                    r"PageDown|Space|Insert)$")


def _member_url(url: str) -> str:
    url = (url or "").strip()
    if url == "about:blank":
        return url
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url) and not re.match(r"^https?://", url, re.I):
        raise HTTPException(422, "only http(s) addresses can be opened")
    return url if re.match(r"^https?://", url, re.I) else "https://" + url


def _backend_words(bid: str) -> dict:
    v = browser.backend_view(bid)
    v.update(cloud_browser.profile_view(bid, browser.backend_of(bid)))
    if isinstance(v.get("open"), dict):
        v["open"].pop("sid", None)
    return v


@app.get("/api/businesses/{bid}/browser/state")
def browser_state(bid: str, request: Request = None):
    _biz(bid)
    hidden = registration_run.hidden_from(bid, request)
    f = None if hidden or browser_link.window_hidden(request, bid) else browser.frame_meta(bid)
    if f and f.get("url"):
        f = {**f, "url": browser.shown_url(f["url"], bid)}
    return {"control": browser.control(bid), "frame": f, "human_idle_release_s": browser.HUMAN_IDLE,
            "backend": _backend_words(bid),
            "session": None if hidden else browser_session.view(bid),
            **({"hidden": hidden} if hidden else {}),
            "link": browser_link.business_view(bid),
            "google_gate": signin.gate_words(bid) if _gate_now(bid, f) else None,
            "recording": browser.recording_state(bid),
            "words": {"later": browser_session.WORDS["later"], "later_tip": browser_session.WORDS["later_tip"]}}


def _gate_now(bid: str, frame: dict | None) -> bool:
    from . import browser_engines
    try:
        return (bool(browser.backend_of(bid)) and browser.gate_shown(bid)) or \
            browser_engines.gate_refused((frame or {}).get("url"))
    except Exception:
        return False


@app.get("/api/businesses/{bid}/browser/logins")
def browser_logins_view(bid: str, url: str = "", request: Request = None):
    _biz(bid)
    registration_run.refuse_view(request, bid)
    return browser_logins.view(bid, url[:4000])


def _session_task(body: Any) -> int | None:
    tid = (body or {}).get("task") if isinstance(body, dict) else None
    if tid in (None, ""):
        return None
    try:
        tid = int(tid)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(422, "task: a question number") from None
    if not 0 < tid < 2 ** 63:
        raise HTTPException(422, "task: a question number")
    return tid


@app.post("/api/businesses/{bid}/browser/session")
def browser_session_start(bid: str, body: dict = Body(default={}), request: Request = None):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    tid = _session_task(body)
    return browser_session.start(bid, tid, caller.of(request), lambda t, ans: _answer_task(t, ans, caller.MEMBER))


@app.post("/api/businesses/{bid}/browser/session/later")
def browser_session_later(bid: str, body: dict = Body(default={}), request: Request = None):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    tid = _session_task(body)
    return browser_session.later(bid, tid, caller.of(request), agent_api._question)


@app.get("/api/businesses/{bid}/browser-backend")
def browser_backend(bid: str):
    _biz(bid)
    return cloud_browser.business_view(bid)


def _refuse_closed_page(request: Request | None, bid: str, url: str = "", *, marked: bool = True) -> None:
    if not connections.offered() or not (at := connections.closed_pages(bid)):
        return
    if any(browser_access.closed(u, at) for u in (browser.page_url(bid), url)) and \
            (why := connections.owner_refusal(request, marked=marked)) is not None:
        raise HTTPException(403, why)


@app.get("/api/businesses/{bid}/browser/frame")
async def browser_frame(bid: str, request: Request, after: int = 0):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    if browser_link.window_theirs(bid):
        await asyncio.to_thread(browser_link.refuse_window, request, bid)
    if registration_run.place_now(bid):
        await asyncio.to_thread(registration_run.refuse_view, request, bid)
    browser_session.note_watch(request, bid)
    try:
        f = await browser.next_frame(bid, after, 8.0)
    except Exception as e:
        raise HTTPException(503, f"browser unavailable: {cloud_browser.redact(e)}")
    if connections.offered():
        await asyncio.to_thread(_refuse_closed_page, request, bid, str((f or {}).get("url") or ""), marked=False)
    if registration_run.place_now(bid):
        await asyncio.to_thread(registration_run.refuse_view, request, bid)
    if not f or f.get("jpeg") is None:
        return Response(status_code=204)
    import urllib.parse
    return Response(f["jpeg"], media_type="image/jpeg", headers={
        "Cache-Control": "no-store", "X-Frame-Seq": str(f["seq"]), "X-Frame-W": str(f["w"]),
        "X-Frame-H": str(f["h"]), "X-Frame-Url": urllib.parse.quote(browser.shown_url(f["url"] or "", bid), safe=""),
        "X-Frame-Title": urllib.parse.quote((f.get("title") or "")[:200], safe=""),
        "X-Control": browser.control(bid)["who"]})


@app.post("/api/businesses/{bid}/browser/input")
def browser_input(bid: str, body: dict = Body(...), request: Request = None):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    member = not caller.of(request)["agent"]
    registration_run.refuse_view(request, bid)
    cmd = body.pop("type", "")
    if cmd not in MANUAL_INPUT:
        raise HTTPException(422, f"type must be one of {sorted(MANUAL_INPUT)}")
    if cmd == "key" and not KEY_RE.match(str(body.get("key") or "")):
        raise HTTPException(422, "unsupported key")
    if cmd == "open" and re.match(r"^portfolio:\d+$", str(body.get("url") or "").strip()):
        ref = str(body["url"]).strip()
        body["url"] = sizing.browser_open_url(bid, ref)
        browser_link.refuse_window(request, bid, cmd, body["url"])
        c, b, t = caller.of(request), _biz(bid), portfolio._row(int(ref.split(":")[1]))
        if autopay.working(b, t):
            raise HTTPException(409, autopay.WORDS["open_paying"].format(tid=t["id"]))
        if not autopay.open_cart(b, t, as_member=not c["agent"], who=c["label"]):
            raise HTTPException(409, autopay.WORDS["open_doubt"].format(tid=t["id"]))
    elif cmd in ("open", "tab_new") and (cmd == "open" or body.get("url")):
        body["url"] = _member_url(str(body.get("url") or ""))
    to = str(body.get("url") or "") if cmd in ("open", "tab_new") else ""
    browser_link.refuse_window(request, bid, "open" if to else cmd, to or None)
    _refuse_closed_page(request, bid, to)
    task = body.pop("task", None)
    if body.pop("rec", None) is False and member:
        browser.recording_set(bid, False)
    if cmd == "open" and task:
        v = vault.credential_task(bid, task)
        if v:
            browser.take(bid, task=v["id"], url=str(body.get("url") or ""), member=member)
    if cmd == "keys" and len(str(body.get("text") or "")) > 5000:
        raise HTTPException(422, "text too long")
    args = {k: v for k, v in body.items() if k in ("fx", "fy", "x", "y", "action", "button", "count", "dx", "dy",
                                                   "key", "text", "op", "url", "i", "fx1", "fy1", "fx2", "fy2",
                                                   "steps", "preset")}
    try:
        res = browser.manual(bid, cmd, **args, **({} if member else {"member": False}))
    except Exception as e:
        if isinstance(e, browser.Temporary):
            words = cloud_browser.redact((str(e).splitlines() or [""])[0], limit=600)
            if not words or words == cloud_browser.WORDS["dropped_cmd"].format(cmd=cmd):
                words = cloud_browser.WORDS["dropped_manual"]
            wait = float(getattr(e, "retry_at", 0) or 0) - time.time()
            raise HTTPException(503, f"{cmd} failed: {words}",
                                headers={"Retry-After": str(max(1, math.ceil(wait)))} if wait > 0 else None) from None
        if isinstance(e, cloud_browser.CloudQueued):
            if cmd == "open":
                cloud_browser.member_waits(bid, args.get("url"))
            raise HTTPException(503, cloud_browser.WORDS["queued_member"].format(
                position=e.position or "?", eta=cloud_browser._eta_words(e.eta_s)),
                headers={"Retry-After": str(int(cloud_browser.QUEUE_RETRY_S))}) from None
        raise HTTPException(422, f"{cmd} failed: {cloud_browser.redact((str(e) or type(e).__name__).splitlines()[0])}")
    return {"ok": True, "result": res, "control": browser.control(bid)}


@app.post("/api/businesses/{bid}/browser/recording")
def browser_recording(bid: str, body: dict = Body(default={}), request: Request = None):
    _refuse_agent_credentials(request)
    _biz(bid)
    on = (body or {}).get("on") if isinstance(body, dict) else None
    if not isinstance(on, bool):
        raise HTTPException(422, "on: true or false")
    return browser.recording_set(bid, on)


def _noted_signin(bid: str, task_id: int | None = None) -> dict | None:
    """The business's newest open recording of the member's sign-in (signin.recording_open) — with `task_id`, the newest written for that question — or None; never fails the give-back."""
    try:
        return signin.recording_open(bid, task_id)
    except Exception as e:
        print(f"[browser] recording not read: {type(e).__name__}", flush=True)
        return None


def _recordings_top(bid: str) -> int:
    """The business's newest recording id (0 for none) — taken before a give-back, so its answer can tell the row that give-back wrote from an older one."""
    try:
        return int((db.q1("SELECT MAX(id) AS m FROM signin_recordings WHERE business_id=?", (bid,)) or {}).get("m")
                   or 0)
    except Exception as e:
        print(f"[browser] recordings not read: {type(e).__name__}", flush=True)
        return 2 ** 62


def _fresh_recording(rec: dict | None, top: int, task_id: int | None = None) -> dict | None:
    if not rec or not rec.get("draft_id"):
        return None
    if int(rec.get("id") or 0) <= top and not (task_id and rec.get("task_id") and
                                               int(rec["task_id"]) == int(task_id)):
        return None
    try:
        d = signin.draft(rec["draft_id"])
        if not d or d.get("status") != "open" or not d.get("task_id") or \
                not db.q1("SELECT 1 FROM tasks WHERE id=? AND status='open' AND list='checklist'", (d["task_id"],)):
            return None
    except Exception as e:
        print(f"[browser] recording's item not read: {type(e).__name__}", flush=True)
        return None
    return rec


def _recorded_words(rec: dict | None, task: dict | None) -> str:
    if not rec or not task:
        return ""
    if float(rec.get("created_at") or 0) < float(task.get("created_at") or 0):
        return ""
    return " " + browser_session.WORDS["recorded"]


@app.post("/api/signin-recordings/{rec_id}/save")
def signin_recording_save(rec_id: int, body: dict = Body(default={}), request: Request = None):
    _refuse_agent_credentials(request)
    try:
        got = browser_logins.recording_save(rec_id, body)
    except LookupError:
        raise HTTPException(404) from None
    except browser_logins.NameTaken as e:
        raise HTTPException(409, {"words": str(e), "offer": e.offer, "errors": [str(e)]}) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    done = vault.fulfil(got["name"], answer_fn=_answer_task)
    signin.vault_changed()
    autopay.vault_changed()
    try:
        events.state(got["business_id"], "browser")
    except Exception:
        pass
    e = dict(got["entry"])
    try:
        verify = signin_runner.vault_view([e])
    except Exception as x:
        print(f"[vault] sign-in test not offered: {type(x).__name__}", flush=True)
        verify = {k: signin_runner.WORDS[k] for k in signin_runner.PAGE_KEYS}
    return {"entry": e, "verify": verify, "name": got["name"], "updated": got["updated"], "said": got["said"],
            "fulfilled": [{"id": d["id"], "list": d["list"], "business_id": d["business_id"]} for d in done]}


@app.post("/api/signin-recordings/{rec_id}/dismiss")
def signin_recording_dismiss(rec_id: int, request: Request = None):
    _refuse_agent_credentials(request)
    try:
        got = browser_logins.recording_dismiss(rec_id)
    except LookupError:
        raise HTTPException(404) from None
    rec = db.q1("SELECT business_id FROM signin_recordings WHERE id=?", (rec_id,))
    if rec:
        try:
            events.state(rec["business_id"], "browser")
        except Exception:
            pass
    return got


HANDOFF_REFUSED = ("Only the member gives the browser back to the robot (the business's Browser tab): the robot handed "
                   "it to them for a step only they can do — {who} tells the member instead.")


@app.post("/api/businesses/{bid}/browser/control")
def browser_control(bid: str, body: dict = Body(...), request: Request = None):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    who = body.get("who")
    registration_run.refuse_view(request, bid)
    if who == "human":
        browser_link.refuse_window(request, bid)
        member = not caller.of(request)["agent"]
        if body.get("rec") is False and member:
            browser.recording_set(bid, False)
        return browser.take(bid, member=member)
    if who == "robot":
        c = caller.of(request)
        if c["agent"]:
            raise HTTPException(403, HANDOFF_REFUSED.format(who=c["label"]))
        browser_link.refuse_window(request, bid)
        return browser.give_back(bid, who=caller.MEMBER, task=body.get("task"), source="app")
    raise HTTPException(422, "who must be human or robot")


def give_back(bid: str, who: str = caller.MEMBER, task: int | None = None) -> dict:
    had = browser.control(bid)
    pending = had.get("task")
    top = _recordings_top(bid)
    out = browser.release(bid, reason="given back by the member")
    browser.handoff_pin(bid, on=False)
    rec = _fresh_recording(_noted_signin(bid), top)
    shown = [rec] if rec else []

    def noted_for(q: dict) -> dict | None:
        got = rec or _fresh_recording(_noted_signin(bid, q["id"]), top, q["id"])
        if got and not shown:
            shown.append(got)
        return got
    t = db.q1("SELECT id, run_id, created_at FROM tasks WHERE business_id=? AND list='question' AND "
              "category='browser_handoff' AND status='open' ORDER BY id DESC LIMIT 1", (bid,))
    if t:
        ui_slot.request_for_run(bid, browser_session.WORDS["ui_gave_back"], t.get("run_id"), task=t["id"])
        _answer_task(t["id"], "Done — continue (the member did it in the browser and gave it back)"
                     + _recorded_words(noted_for(t), t), who=who)
        ui_slot.settle(bid)
    elif had.get("who") == "human" and not (task or pending) and (s := browser_session.open_request(bid)):
        ui_slot.request_for_run(bid, browser_session.WORDS["ui_gave_back"], s.get("run_id"), task=s["id"])
        _answer_task(s["id"], browser_session.WORDS["gave_back_answer"] + _recorded_words(noted_for(s), s), who=who)
        ui_slot.settle(bid)
    tid = task or pending
    v = db.q1("SELECT * FROM tasks WHERE id=? AND business_id=? AND list='question' AND status='open' AND "
              "vault_name!=''", (tid, bid)) if tid else None
    if v:
        _answer_task(v["id"], vault.browser_login_answer(v["vault_name"], recorded=bool(_recorded_words(noted_for(v), v))),
                     who=who)
    if shown:
        r_ = shown[0]
        out = {**out, "recording": {"id": r_["id"], "site": r_["site"],
                                    "summary": browser_logins.rec_summary(r_.get("steps") or [])}}
    return out


browser.on_give_back(give_back)


@app.get("/api/businesses/{bid}/browser/tabs")
def browser_tabs(bid: str, request: Request = None):
    archive.refuse_if_archived(_biz(bid), archive.BROWSER_REFUSED)
    browser_link.refuse_window(request, bid)
    registration_run.refuse_view(request, bid)
    _refuse_closed_page(request, bid, marked=False)
    try:
        out = browser.call("tabs", business_id=bid, timeout=30)
    except Exception as e:
        raise HTTPException(503, f"browser unavailable: {cloud_browser.redact(e)}")
    for tab in out.get("tabs") or []:
        if isinstance(tab, dict) and tab.get("url"):
            tab["url"] = browser.shown_url(tab["url"], bid)
    return out



@app.get("/api/runs")
def runs(business_id: str = "", include_closed: bool = False, limit: int = 100, request: Request = None):
    sql = "SELECT id, business_id, kind, role, title, status, stage, created_at, started_at, ended_at, tokens_in, " \
          "tokens_out, cost_usd, signal, summary, closed, model, runtime, context_tokens, context_window, meta " \
          "FROM runs WHERE role<>?"
    args: list = [bizchat_gate.CHAT_ROLE]
    if business_id:
        sql += " AND business_id=?"
        args.append(business_id)
    if not include_closed:
        sql += " AND closed=0"
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    rows = db.q(sql, args)
    names = {b["id"]: b["name"] for b in db.businesses(include_archived=True)}
    compact = codex_runner.compact_tokens()
    for r in rows:
        r["business_name"] = names.get(r["business_id"], "")
        r["context_label"] = codex_runner.context_label(r, compact)
        del r["meta"]
    return registration_run.runs_for(request, rows)


@app.get("/api/runs/{rid}/events")
def run_events(rid: str, after: int = 0, limit: int = 2000, tail: int = 0, request: Request = None):
    """A run's events from `after` on (at most `limit`); `tail=N`: its newest N events instead, oldest first — what a long run does now (the member's agent: `hcb-agent.py events RUN_ID --tail N`)."""
    if (line := registration_run.transcript_for(request, rid, after)) is not None:
        return line
    if tail > 0:
        rows = db.q("SELECT id FROM events WHERE run_id=? ORDER BY id DESC LIMIT ?", (rid, min(int(tail), 2000)))
        after = (int(rows[-1]["id"]) - 1) if rows else 0
        limit = min(int(tail), 2000)
    return events.since(after, run_id=rid, limit=limit)


@app.post("/api/runs/{rid}/{op}")
def run_op(rid: str, op: str):
    r = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    if not r:
        raise HTTPException(404)
    if op == "close":
        db.update("runs", "id", rid, {"closed": 1})
    elif op == "reopen":
        db.update("runs", "id", rid, {"closed": 0})
    elif op == "stop":
        codex_runner.stop(rid, "stopped by the member")
        from . import runtimes
        b = db.business(r["business_id"]) if r["business_id"] else None
        if (b and r["kind"] == "main" and b["started"] and b["status"] == "running"
                and r["status"] in ("queued", "running") and (r.get("runtime") or "") not in runtimes.SENIOR):
            orchestrator.set_status(b["id"], "needs_user", "you stopped the robot")
            if not orchestrator.open_main_question(b["id"]):
                orchestrator.ask(b["id"], "You stopped the robot. What should it do next?",
                                 body=f"The run “{r['title']}” was stopped. Continue lets it pick up where it stopped; "
                                      "or give it an instruction instead.",
                                 options=["Continue where it stopped", "Simplify the approach", "Pause"])
    else:
        raise HTTPException(422, "op: close | reopen | stop")
    events.state(r["business_id"], "runs")
    return {"ok": True}


@app.get("/api/stream")
async def stream(request: Request, after: int = -1, business_id: str = ""):
    last = request.headers.get("last-event-id")
    cursor = int(last) if last and last.isdigit() else (after if after >= 0 else events.last_id())

    async def gen():
        nonlocal cursor
        idle = 0.0
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                break
            rows = events.since(cursor, business_id=business_id or None, limit=300)
            cursor = rows[-1]["id"] if rows else cursor
            for ev in registration_run.events_for(request, rows):
                yield f"id: {ev['id']}\ndata: {json.dumps(ev, default=str)}\n\n"
            if rows:
                idle = 0.0
            else:
                idle += 0.5
                if idle >= 15:
                    idle = 0.0
                    yield ": keepalive\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})



@app.post("/api/navigate")
def navigate(body: dict = Body(...)):
    try:
        return navigator.navigate(body.get("text") or "", body.get("business_id") or None, body.get("page") or "")
    except llm.BudgetExhausted as e:
        orchestrator.enter_budget_pause(str(e))
        raise HTTPException(402, "token budget exhausted")
    except llm.LLMError as e:
        raise HTTPException(502, str(e))


@app.get("/api/vault")
def vault_list(business_id: str = "", add: str = "", kind: str = "", task: int | None = None,
               for_: str = Query("", alias="for"), url: str = "", replace: str = "", request: Request = None):
    entries, kept = connection_page.for_vault(request, vault.list_entries(business_id=business_id or None))
    out: dict[str, Any] = {"entries": entries, "audit": vault.audit(50),
                           "kinds": vault.kind_choices(), "words": vault.PAGE_WORDS, "mailbox": _mailbox_form()}
    if kept is not None:
        out["connections"] = kept
    out["phone"] = phonebox.page_view(out["entries"])
    out["usable_by"] = vault_business.page_words(out["entries"])
    try:
        out["verify"] = signin_runner.vault_view(out["entries"])
    except Exception as e:
        print(f"[vault] sign-in tests not shown: {type(e).__name__}", flush=True)
        out["verify"] = {k: signin_runner.WORDS[k] for k in signin_runner.PAGE_KEYS}
    for a in out["audit"]:
        a["entry_label"] = a["name"] + (f" (asked for as “{a['asked']}”)" if a.get("asked") else "")
    t = db.q1("SELECT * FROM tasks WHERE id=?", (task,)) if task else None
    if t and t.get("vault_name") and add.strip().lower() in ("", t["vault_name"].strip().lower()):
        out["request"] = vault.request_view(t)
    elif add.strip() and not add.strip().startswith("__"):
        bid = for_ if for_ and db.business(for_) else ""
        out["request"] = vault.request_view({"vault_name": add.strip(), "kind": kind, "business_id": bid, "url": url,
                                             "from_task": t["id"] if t and t["business_id"] == bid else None,
                                             **({"replace": True, "created_at": time.time()}
                                                if replace == "1" and kind != "signin" else {})})
    return out


def _mailbox_form() -> dict:
    from . import mailbox
    try:
        from .bot import google
        ready = google.can_read(google.public_status(timeout=2))
    except Exception:
        ready = False
    return {"labels": mailbox.WORDS["labels"], "presets": mailbox.PRESETS, "gmail_ready": bool(ready),
            "scope_all_warn": mailbox.WORDS["scope_all_warn"], "no_reveal": mailbox.WORDS["no_reveal"],
            "scope_none": vault.SCOPE_WORDS["none"]}


AGENT_VAULT_REFUSED = ("Only the member saves, changes, removes or reveals credentials, on the Vault page (main menu → "
                       "Vault): {who} never handles them — tell the member what the robot asks for and why.")


def _refuse_agent_credentials(request: Request | None) -> None:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, AGENT_VAULT_REFUSED.format(who=c["label"][:1].upper() + c["label"][1:]))


@app.post("/api/vault")
def vault_put(body: dict = Body(...), request: Request = None):
    _refuse_agent_credentials(request)
    name = str(body.get("name") or "").strip()
    scope = body.get("scope", "*")
    if scope in (None, "", []) or (body.get("kind") in ("mailbox", "phone") and "scope" not in body):
        raise HTTPException(422, vault.SCOPE_WORDS["none"])
    spec = body.get("spec")
    if spec is not None and not isinstance(spec, dict):
        raise HTTPException(422, "spec: an object")
    try:
        names = [name, *vault.aliases_of(vault.resolve(name, None)["row"]),
                 *vault.normalize_aliases(body.get("answers_to") or [], name)] if name else []
        before = vault_business.snapshot(names) if names and (len(names) > 1 or vault_business.involves_aliases(names)) \
            else {}
    except Exception:
        before = {}
    try:
        scope = vault.normalize_scope(scope)
        if name:
            vault_business.check_new_ids(name, scope)
        if name and body.get("kind") == "signin":
            held = vault.resolve(name, None)["row"]
            eff = spec if spec is not None else (vault.spec_of(held) if held and held["kind"] == "signin" else {})
            why, clean = signin.clean_recipe(name, eff, body.get("url") or "")
            if not why:
                vault_business.check_signin_scope(name, clean, scope, body.get("url") or "")
        e = vault.put(name, kind=body.get("kind") or "login", username=body.get("username") or "",
                      secret=body.get("secret"), url=body.get("url") or "", notes=body.get("notes") or "",
                      scope=scope, answers_to=body.get("answers_to"), spec=spec)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if e.get("kind") == "signin":
        signin.drafts_saved(e["name"], body.get("draft"))
    done = vault.fulfil(e["name"], answer_fn=_answer_task)
    try:
        moved = vault_business.said_changes(before, vault_business.snapshot(list({k[1] for k in before}))) \
            if before else ""
    except Exception:
        moved = ""
    signin.vault_changed()
    autopay.vault_changed()
    went = registration.vault_saved() or ()
    done = [{**d, "resumed": True} if d["business_id"] in went else d for d in done]
    try:
        viewer = app_access.header_viewer(request) if request is not None else None
        owner = app_access._owner.get("value") or app_access._owner.get("good")
        own_save = not viewer or (owner and viewer["id"] == owner["id"])
        if request is not None and own_save and e.get("kind") in ("login", "api_key") \
                and e.get("has_secret") is True and not e["name"].startswith("__"):
            events.state(None, "vault", entry_id=e["id"], kind=e["kind"], completed_by="human")
    except Exception:
        pass
    return {**e, "fulfilled": [{"id": d["id"], "list": d["list"], "business_id": d["business_id"]} for d in done],
            "said": vault.saved_words(done) + (("." + moved) if moved else "")}


@app.delete("/api/vault/{name}")
def vault_delete(name: str, request: Request = None):
    _refuse_agent_credentials(request)
    if name.startswith("__"):
        raise HTTPException(422, "internal entry")
    connections.owner_only(name, request)
    row = vault.resolve(name, None)["row"]
    try:
        names = [name, *vault.aliases_of(row)]
        before = vault_business.snapshot(names) if row and vault.aliases_of(row) else {}
    except Exception:
        before = {}
    vault.delete(name)
    autopay.vault_changed()
    signin.vault_changed()
    try:
        moved = vault_business.said_changes(before, vault_business.snapshot(names)).strip() if before else ""
    except Exception:
        moved = ""
    return {"ok": True, **({"said": f"Deleted “{name}”. {moved}"} if moved else {})}


@app.post("/api/vault/{name}/reveal")
def vault_reveal(name: str, request: Request = None):
    _refuse_agent_credentials(request)
    if name.startswith("__"):
        raise HTTPException(422, "internal entry")
    row = vault.resolve(name, None)["row"]
    if row and row["kind"] == "mailbox":
        from . import mailbox
        raise HTTPException(422, mailbox.WORDS["no_reveal"])
    if row and row["kind"] == "signin":
        raise HTTPException(422, signin.WORDS["has_secret"])
    if row and row["kind"] == "phone":
        raise HTTPException(422, phonebox.WORDS["has_secret"])
    e = vault.get(name, action="revealed in UI")
    if not e:
        raise HTTPException(404)
    return {k: e[k] for k in ("secret", "expires_at", "valid_for", "period", "digits", "algorithm") if k in e}


@app.get("/api/signin-drafts/{draft_id}")
def signin_draft_get(draft_id: int, request: Request = None):
    _refuse_agent_credentials(request)
    d = signin.draft(draft_id)
    if not d:
        raise HTTPException(404)
    return signin.draft_view(d)


@app.post("/api/vault/{name}/verify")
def vault_verify(name: str, body: dict = Body(default={}), request: Request = None):
    _refuse_agent_credentials(request)
    bid = str((body or {}).get("business") or "").strip()
    if not bid or not db.business(bid) or name.startswith("__"):
        raise HTTPException(422, signin_runner.words("verify_unusable", name=name, biz=bid or "?"))
    try:
        sid = signin_runner.start(bid, name, actor="member")
    except signin_runner.Refused as e:
        raise HTTPException(422, str(e)) from None
    return {"run": sid}


@app.get("/api/signin-runs/{run_id}")
def signin_run_get(run_id: int, request: Request = None):
    """One test of sign-in steps as the Vault page polls it (member only): {id, business_id, recipe, status, steps, words, label, running, …} — entry names, states and words, never a value."""
    _refuse_agent_credentials(request)
    r = signin_runner.get(run_id)
    if not r:
        raise HTTPException(404)
    return r


@app.post("/api/vault/{name}/mailbox-test")
def vault_mailbox_test(name: str, request: Request = None):
    """The Vault form's Test of a saved mailbox (member only): one LOGIN + EXAMINE (read-only), no search — {ok, words}; a refusal's words say what to fix (with the provider's own way to an app password)."""
    _refuse_agent_credentials(request)
    from . import mailbox
    row = vault.resolve(name, None)["row"] if not name.startswith("__") else None
    if not row or row["kind"] != "mailbox":
        raise HTTPException(404)
    sp = vault.spec_of(row)
    try:
        sp = mailbox.normalize(sp)
    except ValueError as e:
        return {"ok": False, "words": mailbox.words("test_failed", why=str(e))}
    got = mailbox.try_login(sp, row.get("username") or "", vault.secret(row["name"]))
    server = mailbox.server_label(sp)
    vault.audit_row(row["name"], "mailbox test",
                    detail={"outcome": "ok" if got.get("ok") else str(got.get("error") or "failed"), "server": server})
    if got.get("ok"):
        return {"ok": True, "words": mailbox.words("test_ok", server=server, folder=sp.get("folder") or "INBOX")}
    err = str(got.get("error") or "unreachable")
    why = mailbox.words(err, server=server, folder=sp.get("folder") or "INBOX") or err
    p = mailbox.preset_for(sp.get("host"))
    if err == "login_refused" and p and p.get("how"):
        why += f". {p['how']}" + (f" ({p['link']})" if p.get("link") else "")
    return {"ok": False, "words": mailbox.words("test_failed", why=why)}


@app.get("/api/royalties")
def royalties():
    key = account.p34_key()
    if not key:
        return {"available": False, "detail": "royalties need a registered account"}
    out: dict = {"available": True}
    for path in ("/v1/markets/submissions", "/v1/royalties"):
        try:
            r = outbound.get(f"{config.HUB_URL}{path}", timeout=20,
                             headers={"Authorization": f"Bearer {key}", "User-Agent": config.USER_AGENT})
            out[path.rsplit("/", 1)[-1]] = r.json() if r.status_code == 200 else {"error": r.status_code}
        except (httpx.HTTPError, ValueError) as e:
            out[path.rsplit("/", 1)[-1]] = {"error": str(e)}
    subs = out.get("submissions")
    appstore.record_card_ids(subs.get("submissions") if isinstance(subs, dict) else None)
    out["byom"] = db.q("SELECT * FROM byom_markets ORDER BY created_at DESC")
    return out


@app.exception_handler(agent_api.Bad)
async def bad_handler(request: Request, exc: agent_api.Bad):
    return JSONResponse({"detail": exc.detail}, status_code=422)


try:
    from . import engagement as _engagement
    _engagement.install(app)
except Exception:
    pass
