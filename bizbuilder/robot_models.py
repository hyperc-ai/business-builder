from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request

from . import account, caller, config, db, events, llm

MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-\[\]]{0,79}$")
EFFORT_RE = re.compile(r"^[a-z][a-z_-]{1,15}$")
LABEL_BAD = re.compile(r"[^\w .:/()+,'&-]")
BUNDLED_CATALOG = pathlib.Path(__file__).parent / "data" / "codex-models.json"
CATALOG_NAME = "deepseek-models.json"
TEMPLATE_SLUG = "deepseek-flash"
DEFAULT_MAIN = DEFAULT_SMALL = "deepseek-flash"
IDENTITY = "running on a DeepSeek model as the execution robot"
TTL, ERROR_TTL, COLD_WAIT_S = 600, 60, 8
SETTING = "robot_models_hub"
CATALOG_ERROR = "robot_models_catalog_error"
GONE_SETTING = "robot_models_settings_gone"
USAGE_TTL = 600
DRIFT_SHARE, DRIFT_MIN = 0.10, 0.5
DEFAULT_OUTPUT = 32_000
USABLE_SHARE = 0.9
CONTEXT_WINDOW = 1_000_000
BACKGROUND = os.environ.get("HCB_ROBOT_MODELS_BG", "on") != "off"
TRANSPORT: httpx.BaseTransport | None = None

BUILTIN: dict[str, dict] = {
    "deepseek-flash": {"label": "DeepSeek V4.1 Flash", "owned_by": "deepseek", "context_window": CONTEXT_WINDOW,
                       "efforts": ["low", "high", "max"], "default_effort": "high", "modalities": ["text", "image"],
                       "main_worker": True, "small": True, "peak": "deepseek", "thinking_param": True},
}
RETIRED: dict[str, str] = {"deepseek-v4-pro": "DeepSeek V4 Pro (retired)"}
EFFORT_WORDS = {"minimal": "Minimal reasoning; fastest", "low": "Fast responses with lighter reasoning",
                "medium": "Balanced reasoning depth", "high": "Greater reasoning depth for complex problems",
                "xhigh": "Very deep reasoning; slow", "max": "Maximum reasoning depth; slowest and most output tokens"}

WORDS = {
    "main_label": "Execution robot model",
    "main_tip": "The robot model the execution robots think with — every business without its own choice (a "
                "business's Settings tab can choose another)",
    "effort_label": "Robot reasoning effort",
    "effort_tip": "How hard the robot thinks before acting — more effort costs more tokens",
    "effort_hint": "Each robot model offers its own levels; a business on another model uses the nearest one it has",
    "effort_clamped": "{label} has no “{wanted}” level: its robots use “{used}”",
    "effort_none": "{wanted} (no robot model offers it now)",
    "small_label": "Supervisor & navigator",
    "small_tip": "The robot model that judges each run and maps your command-bar requests to actions",
    "biz_title": "Robot model",
    "biz_label": "This business's robot model",
    "biz_tip": "The robot model this business's HyperC robots think with; the Settings default follows Settings",
    "biz_save": "Save",
    "biz_save_tip": "Save this business's robot model — its robots use it from their next run",
    "biz_hint": "A change applies from the robot's next run, in a fresh conversation — a conversation never continues "
                "on another robot model. The robot's notes, memory and research carry over.",
    "biz_default": "The Settings default — {label}",
    "biz_line": "This business's robots think with {label} — {source}.",
    "src_business": "this business's own choice",
    "src_settings": "the Settings default",
    "src_default": "HyperC's default (the Settings model is not offered)",
    "biz_gone": "{wanted} is not offered by HyperC any more — the robots use {label} until you choose another.",
    "biz_refused": "{why} — the robots of this business wait until you choose another robot model.",
    "biz_byok": "{wanted} does not run on your own DeepSeek key (it runs only DeepSeek's robot models) — the robots "
                "use {label} while you are on it, and {wanted} again once HyperC pays for the tokens.",
    "not_byok": "not on your own DeepSeek key",
    "biz_runtime": "This business runs on {agent} (Agents): the robot model applies to the HyperC robot only.",
    "saved": "Robot model saved — {label} from the robot's next run.",
    "claim_label": "Robot model",
    "claim_tip": "The robot model this business's robots think with — you can change it later in its Settings tab",
    "claim_market": "Pre-selected: the robot model this market was published with",
    "claim_settings": "Pre-selected: your Settings default",
    "claim_market_gone": "This market was published with {wanted}, which HyperC does not offer you — your Settings "
                         "default is pre-selected",
    "claim_market_byok": "This market was published with {wanted}, which does not run on your own DeepSeek key — your "
                         "Settings default is pre-selected",
    "option": "{label} — {prices} · {window} window",
    "detail": "{prices} · {window} window",
    "option_off": "{label} — {why}",
    "prices_credits": "{miss} in, {hit} cached, {out} out credits per 1M tokens",
    "prices_usd": "${miss} in, ${hit} cached, ${out} out per 1M tokens on your key",
    "offpeak": " (half off-peak)",
    "long_call": "A call at the hand-off size ({tokens} tokens) costs up to {cost} — the daily caps stop the robots "
                 "after a call, never during one",
    "src_hub": "Robot models from HyperC's hub, checked {ago}.",
    "src_saved": "HyperC's hub cannot be reached right now — the list it gave {ago} stands (nothing switches).",
    "src_other": "HyperC's hub has not answered for your new P34 key yet — the list it gave {ago} stands (nothing "
                 "switches).",
    "src_bundled": "HyperC's hub has not answered yet — the two DeepSeek models stand until it does.",
    "src_byok": "Your own DeepSeek key: only DeepSeek's robot models, at DeepSeek's price.",
    "not_available": "HyperC does not offer it right now",
    "not_ready": "HyperC is still connecting it — its calls may wait and retry a while",
    "option_note": "{label} — {prices} · {window} window · {note}",
    "unpriced": "HyperC has not priced it yet",
    "plan": "needs a paid HyperC plan",
    "not_main": "{label} cannot run the execution robot (HyperC offers it for the in-app robots only)",
    "not_small": "{label} is not offered for the in-app robots",
    "not_offered": "HyperC does not offer {model} as a robot model — choose one of the listed ones",
    "malformed": "robot_model: letters, digits and . _ - : / [ ] only (or \"\" for the Settings default)",
    "agent_refused": "Only the member chooses a robot model (the business's Settings tab, Settings or the claim "
                     "dialog): it decides what the robots cost. {Who} may not change it.",
    "spend_title": "Robot spending this week by model",
    "spend_hub": "As HyperC's hub charged it — this install's calls.",
    "spend_local": "As this app counted it (HyperC's hub does not report it per model yet).",
    "spend_byok": "On your own DeepSeek key, as this app counted it.",
    "spend_none": "Nothing spent this week.",
    "spend_gateway": "HyperC data gateway (credits)",
    "spend_pictures": "Pictures (OpenRouter)",
    "spend_pictures_note": "Paid to OpenRouter on your own key, as this app counted it — not part of the robots' limits.",
    "spend_gateway_note": ("Billed to your P34 wallet in credits, as this app counted it — never on your own key "
                           "(HyperC's hub does not meter it)."),
    "plan_title": "This business's robot model ({label}) needs a paid HyperC plan",
    "cannot_title": "This business's robot model ({label}) cannot run yet",
    "plan_reason": "{label} needs a paid HyperC plan — pick another robot model in the business's Settings tab or in "
                   "Settings → Who pays for the robots' tokens",
    "plan_body": "{reason}.\n\nNothing runs on another robot model behind your back, and your wallet is not "
                 "paused: only this business waits. Choose another robot model (or upgrade your plan), then answer “I changed "
                 "the model — continue”.",
    "held": "waiting for you to choose its robot model (only this business waits)",
    "plan_use": "Use {label} for this business",
    "plan_continue": "I changed the model — continue",
    "plan_pause": "Pause",
    "plan_link": "Open the business's Settings",
    "plan_notify": "“{name}”: {reason}.",
    "plan_switched": "the member switched this business's robot model to {label} — it continues in a fresh "
                     "conversation",
    "small_fallback": "The in-app robots' model {label} needs a paid HyperC plan — they use {fallback} meanwhile "
                      "(Settings → Supervisor & navigator).",
    "gone_notify": "“{name}”: its robot model {wanted} is not offered by HyperC any more — its robots use {label} "
                   "(choose another in its Settings tab).",
    "settings_gone": "Settings: the execution robot model {wanted} is not offered by HyperC any more — the robots use "
                     "{label} (Settings → Who pays for the robots' tokens).",
    "settings_byok": "Settings: the execution robot model {wanted} does not run on your own DeepSeek key — the robots "
                     "use {label} while you are on it (Settings → Who pays for the robots' tokens).",
    "settings_refused": "Settings: the execution robot model {wanted} needs a paid HyperC plan — the robots use "
                        "{label} meanwhile (Settings → Who pays for the robots' tokens).",
    "run_gone": "this business's robot model {wanted} is not offered by HyperC any more — this run uses {label}",
    "run_byok": "this business's robot model {wanted} does not run on your own DeepSeek key — this run uses {label}",
    "run_waits": "nothing is waiting for this run: its robot calls may each wait up to 10 minutes for {label}'s "
                 "cheaper rate",
    "missing_catalogue": "{label} is not in the robots' Codex catalogue yet ({why}) — the robot waits rather than run "
                         "it without its tools",
    "agents_line": "- your robot model: {label} — sees images: {images}",
}

_lock = threading.RLock()
_mem: dict[str, Any] = {}
_bg: dict[str, threading.Thread] = {}
_gen = [0]
_told: set[str] = set()
_usage: dict[str, Any] = {"at": 0.0, "since": 0.0, "rows": None, "key": "", "first": None}
_catalog_lock = threading.Lock()



def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0 else None


def _count(v: Any) -> int | None:
    return int(v) if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _clean_label(v: Any, fallback: str) -> str:
    s = LABEL_BAD.sub("", str(v or "")).strip()[:80]
    return s or fallback


def _prices(raw: Any, factor: float = 1.0) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out = {k: f * factor for k in ("hit", "miss", "out") if (f := _num(raw.get(k))) is not None}
    return out if len(out) == 3 else None


def _long_context(raw: Any, factor: float = 1.0) -> dict | None:
    if not isinstance(raw, dict) or not _count(raw.get("above")):
        return None
    p = _prices(raw, factor)
    return {"above": int(raw["above"]), **p} if p else None


def _entry(x: Any, *, paid: bool | None = None, factor: float = 1.0, prices_key: str = "pricing_usd_per_mtok",
           account_gate: bool = True) -> dict | None:
    """One entry of the hub's list, checked (None: unusable as a robot model at all)."""
    if not isinstance(x, dict):
        return None
    mid = str(x.get("id") or "")
    if not MODEL_RE.match(mid) or mid in RETIRED or config.retired_gpt_model(mid):
        return None
    base = BUILTIN.get(mid, {})

    def has(k: str) -> Any:
        return x[k] if k in x and x[k] is not None else base.get(k)

    window = _count(x.get("context_window")) or _count(base.get("context_window"))
    efforts = [e for e in (has("efforts") or []) if isinstance(e, str) and EFFORT_RE.match(e)]
    efforts = list(dict.fromkeys(efforts))[:8]
    de = has("default_effort")
    mods = [m for m in ("text", "image") if m in (has("modalities") or ["text"])]
    if "text" not in mods:
        mods = ["text", *mods]
    cx = x.get("codex") if isinstance(x.get("codex"), dict) else {}
    codex = {"ok": cx.get("ok", True) is not False, "apply_patch": cx.get("apply_patch", True) is not False,
             "multi_agent": cx.get("multi_agent", True) is not False}
    prices = _prices(x.get(prices_key), factor)
    lc = _long_context(x.get("long_context"), factor)
    owned = str(x.get("owned_by") or base.get("owned_by") or "")[:60]
    thinking = x.get("thinking_param") if isinstance(x.get("thinking_param"), bool) else \
        bool(base.get("thinking_param")) or (mid.startswith("deepseek") and "deepseek" in owned.lower())
    peak = x["peak"] if "peak" in x else base.get("peak")
    e = {
        "id": mid, "label": _clean_label(x.get("label") or base.get("label"), mid), "owned_by": owned,
        "context_window": window, "max_output_tokens": _count(x.get("max_output_tokens")),
        "efforts": efforts, "default_effort": de if de in efforts else None, "modalities": mods,
        "main_worker": bool(has("main_worker")) and bool(window) and codex["ok"], "small": bool(has("small")),
        "plan": "paid" if x.get("plan") == "paid" else "any", "available": x.get("available", True) is not False,
        "prices": prices, "long_context": lc, "peak": "deepseek" if peak == "deepseek" else None,
        "default": x.get("default") is True, "codex": codex, "thinking_param": thinking,
        "reserve": x.get("reserve") is True or isinstance(x.get("reserve"), dict),
    }
    if isinstance(x.get("wires"), list):
        e["wires"] = [w for w in x["wires"] if w in ("responses", "chat")]
    gated = x.get("reason") == "paid_plan_required" or (e["plan"] == "paid" and (paid is False or not e["available"]))
    why = ""
    if gated and account_gate:
        why = WORDS["plan"]
    elif not e["available"] and not gated:
        why = WORDS["not_available"]
    elif not prices:
        why = WORDS["unpriced"]
    e["usable"], e["why"] = not why, why
    st = x.get("service_tier") if isinstance(x.get("service_tier"), dict) else {}
    tp = _prices(st.get("pricing_usd_per_mtok"), factor)
    e["tier"] = {"name": str(st["name"])[:16], "queue": st["queue"], "prices": tp} \
        if tp and isinstance(st.get("name"), str) and st.get("queue") in ("never", "caller", "always") else None
    e["ready"] = x.get("ready") is not False
    e["note"] = WORDS["not_ready"] if e["usable"] and not e["ready"] else ""
    return e


def _sha(key: str) -> str:
    return hashlib.sha256((key or "").encode()).hexdigest()[:16]


def _builtin_entries(factor: float) -> list[dict]:
    """The two DeepSeek models at the app's list prices × `factor`."""
    out = []
    for mid, p in llm.PRICES.items():
        if mid in BUILTIN:
            e = _entry({"id": mid, "pricing_usd_per_mtok": p}, factor=factor)
            if e:
                out.append(e)
    return out


def _margin(saved: dict | None = None) -> float:
    m = _num((saved or {}).get("margin"))
    return m if m and m > 0 else llm.HUB_MARGIN


def _state_from(raw: dict, *, source: str, at: float, error: str | None = None, account_gate: bool = True) -> dict:
    paid = raw.get("paid_plan") if isinstance(raw.get("paid_plan"), bool) and account_gate else None
    entries = [e for e in (_entry(x, paid=paid, account_gate=account_gate) for x in (raw.get("data") or [])
                           if isinstance(raw.get("data"), list)) if e]
    seen: set[str] = set()
    entries = [e for e in entries if not (e["id"] in seen or seen.add(e["id"]))]
    return {"entries": entries, "source": source, "at": at, "error": error, "margin": _margin(raw),
            "paid_plan": paid, "checked_at": time.time()}


def _saved(sha: str) -> dict | None:
    s = db.get_setting(SETTING, None)
    return s if isinstance(s, dict) and s.get("key_sha") == sha and isinstance(s.get("data"), list) else None


def _fallback(sha: str, error: str | None) -> dict:
    saved = db.get_setting(SETTING, None)
    if sha and isinstance(saved, dict) and isinstance(saved.get("data"), list) and saved.get("key_sha") != sha:
        st = _state_from(saved, source="saved_other", at=float(saved.get("at") or 0), error=error, account_gate=False)
        if st["entries"]:
            return st
    margin = _margin(saved if isinstance(saved, dict) else None)
    return {"entries": _builtin_entries(margin), "source": "bundled", "at": None, "error": error, "margin": margin,
            "paid_plan": None, "checked_at": time.time()}


def _fetch(key: str) -> dict:
    """GET <hub>/llm/v1/models now; the state it leaves (kept on success, else the saved one or the fallback)."""
    sha = _sha(key)
    gen = _gen[0]
    error = None
    try:
        with httpx.Client(transport=TRANSPORT, timeout=COLD_WAIT_S, headers={"User-Agent": config.USER_AGENT}) as c:
            r = c.get(f"{config.HUB_URL}/llm/v1/models", headers={"Authorization": f"Bearer {key}"})
        if r.status_code >= 400:
            error = f"HyperC's hub answered {r.status_code}"
        else:
            body = r.json()
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                error = "HyperC's hub sent no list"
            else:
                st = _state_from(body, source="hub", at=time.time())
                if st["entries"]:
                    if gen != _gen[0]:
                        return st
                    db.set_setting(SETTING, {"at": st["at"], "key_sha": sha, "data": body.get("data"),
                                             "margin": body.get("margin"), "paid_plan": body.get("paid_plan")})
                    with _lock:
                        if gen == _gen[0]:
                            _mem[sha] = st
                    return st
                error = "HyperC's hub listed no robot model the app can use"
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as e:
        error = f"HyperC's hub cannot be reached ({type(e).__name__})"
    saved = _saved(sha)
    st = _state_from(saved, source="saved", at=float(saved.get("at") or 0), error=error) if saved \
        else _fallback(sha, error)
    st["checked_at"] = time.time() - TTL + ERROR_TTL
    with _lock:
        if gen == _gen[0]:
            _mem[sha] = st
    return st


def _refresh_bg(key: str) -> None:
    sha = _sha(key)
    if not BACKGROUND:
        _fetch(key)
        return
    with _lock:
        t = _bg.get(sha)
        if t and t.is_alive():
            return
        t = threading.Thread(target=_fetch_quiet, args=(key,), daemon=True, name="robot-models")
        _bg[sha] = t
        t.start()


def _fetch_quiet(key: str) -> None:
    try:
        _fetch(key)
    except Exception:
        pass


def _byok_state() -> dict:
    return {"entries": _builtin_entries(1.0), "source": "byok", "at": None, "error": None, "margin": 1.0,
            "paid_plan": None, "checked_at": time.time()}


def _state(force: bool = False, wait: bool = True) -> dict:
    if account.llm_provider() != "hub":
        return _byok_state()
    key = account.p34_key()
    if not key:
        return _fallback("", None)
    sha = _sha(key)
    with _lock:
        mem = _mem.get(sha)
    if force:
        return _fetch(key)
    if mem and time.time() - mem["checked_at"] < TTL:
        return mem
    if mem is None and (saved := _saved(sha)):
        mem = _state_from(saved, source="saved", at=float(saved.get("at") or 0))
        mem["checked_at"] = 0.0
        with _lock:
            _mem[sha] = mem
    if mem is not None:
        if BACKGROUND:
            _refresh_bg(key)
            return mem
        return _fetch(key)
    if wait or not BACKGROUND:
        return _fetch(key)
    _refresh_bg(key)
    return _fallback(sha, None)


def catalog(force: bool = False, *, wait: bool = True) -> list[dict]:
    return [dict(e) for e in _state(force, wait)["entries"]]


def forget() -> None:
    """Drop the in-memory list (a new key, a provider switch, tests): a refresh still waiting for the hub keeps nothing it gets (_gen), and the next read starts a new one."""
    with _lock:
        _gen[0] += 1
        _mem.clear()
        _bg.clear()
    _usage.update(at=0.0, rows=None)


def entry(model_id: str | None, *, wait: bool = False) -> dict | None:
    return next((e for e in catalog(wait=wait) if e["id"] == model_id), None) if model_id else None


def _kind_ok(e: dict, kind: str) -> bool:
    return e["main_worker"] if kind == "main" else e["small"] if kind == "small" else (e["main_worker"] or e["small"])


def is_offered(model_id: str | None, kind: str = "main", *, wait: bool = False) -> bool:
    """`model_id` is in the list, usable for this account, and of that kind (main: the execution robot; small: the in-app robots; any)."""
    e = entry(model_id, wait=wait)
    return bool(e and e["usable"] and _kind_ok(e, kind))


def label(model_id: str | None) -> str:
    if model_id == "browser-use":
        from . import cloud_browser
        return cloud_browser.WORDS["spend_label"]
    e = entry(model_id)
    if e:
        return e["label"]
    if model_id in BUILTIN:
        return BUILTIN[model_id]["label"]
    if model_id in RETIRED:
        return RETIRED[model_id]
    saved = db.get_setting(SETTING, None) if model_id else None
    x = next((x for x in (saved or {}).get("data") or [] if isinstance(x, dict) and x.get("id") == model_id), None) \
        if isinstance(saved, dict) and isinstance(saved.get("data"), list) else None
    return _clean_label(x.get("label"), str(model_id)) if x else str(model_id or "—")


def default_model(kind: str = "main", entries: list[dict] | None = None) -> str:
    """HyperC's default robot model of that kind: the entry the hub marks `default`, else deepseek-flash, else the first usable one — never simply the first row (it may be the dearest)."""
    es = [e for e in (entries if entries is not None else catalog(wait=False)) if e["usable"] and _kind_ok(e, kind)]
    for pick in (lambda e: e["default"], lambda e: e["id"] == DEFAULT_MAIN):
        hit = next((e for e in es if pick(e)), None)
        if hit:
            return hit["id"]
    return es[0]["id"] if es else DEFAULT_MAIN


def install_model() -> str:
    want = str(db.get_setting("exec_model", DEFAULT_MAIN) or DEFAULT_MAIN)
    if is_offered(want):
        return want
    st = status(want)
    if st == "unknown" and want in slugs_in():
        return want
    model = default_model("main")
    if want != model and st in ("absent", "refused"):
        byok = st == "absent" and _byok()
        text = WORDS["settings_byok" if byok else "settings_gone" if st == "absent" else "settings_refused"].format(
            wanted=label(want), label=label(model))
        _tell_once(f"settings:{want}:{byok}", text)
        told = f"byok:{want}" if byok else want
        if db.get_setting(GONE_SETTING, None) != told:
            db.set_setting(GONE_SETTING, told)
            db.notify(None, "warn", text)
    return model


def small_model() -> str:
    """The in-app robots' model: the Settings `flash_model` when offered for them, else HyperC's default small one."""
    want = str(db.get_setting("flash_model", DEFAULT_SMALL) or DEFAULT_SMALL)
    return want if is_offered(want, "small") else default_model("small")


def search_model() -> str:
    want = str(db.get_setting("search_model", DEFAULT_MAIN) or DEFAULT_MAIN)
    if is_offered(want, "any"):
        return want
    model = default_model("main")
    if _gone_for_sure(want) and want not in RETIRED:
        _tell_once(f"search:{want}", f"web search: {want} is not offered by HyperC any more — searches use {model}")
    return model


def status(model_id: str | None, kind: str = "main") -> str:
    if model_id and config.retired_gpt_model(model_id):
        return "absent"
    st = _state(wait=False)
    e = next((x for x in st["entries"] if x["id"] == model_id), None)
    if e and _kind_ok(e, kind):
        if e["usable"]:
            return "ok"
        return "unknown" if st["source"] == "saved_other" else "refused"
    if e or st["source"] in ("hub", "saved", "byok"):
        return "absent"
    return "unknown"


def _gone_for_sure(model_id: str) -> bool:
    """Only a successful hub answer (or BYOK's fixed list) says a model is not offered — never a hub that could not be reached."""
    return status(model_id) in ("absent", "refused")


def _tell_once(key: str, text: str, business_id: str | None = None) -> None:
    if key in _told:
        return
    _told.add(key)
    events.emit("system", text, business_id=business_id)


def resolve(b: dict | None) -> dict:
    """{model, source: business|settings|default, wanted, state: ok|gone|byok|refused, why}: which robot model a business (None: the install) uses now and why — business_model's answer with its reasons."""
    meta = (b or {}).get("meta") or {}
    wanted = str(meta.get("robot_model") or "") if isinstance(meta, dict) else ""
    if wanted:
        st = status(wanted)
        if st == "ok":
            return {"model": wanted, "source": "business", "wanted": wanted, "state": "ok", "why": ""}
        if st == "refused":
            e = entry(wanted) or {}
            why = f"{e.get('label') or wanted} {e['why']}" if e.get("why") == WORDS["plan"] else \
                f"{e.get('label') or wanted}: {e.get('why') or WORDS['not_available']}"
            return {"model": wanted, "source": "business", "wanted": wanted, "state": "refused", "why": why}
        if st == "unknown" and wanted in slugs_in():
            return {"model": wanted, "source": "business", "wanted": wanted, "state": "ok", "why": ""}
        state = ("byok" if _byok() else "gone") if st == "absent" else "ok"
    else:
        state = "ok"
    model = install_model()
    src = "settings" if model == str(db.get_setting("exec_model", DEFAULT_MAIN) or DEFAULT_MAIN) else "default"
    return {"model": model, "source": src, "wanted": wanted, "state": state, "why": ""}


def _byok() -> bool:
    return account.llm_provider() != "hub"


def business_model(b: dict | None) -> str:
    """The robot model a business's HyperC robots use: its own choice when offered, else the Settings default when offered, else HyperC's default."""
    r = resolve(b)
    return install_model() if r["state"] == "refused" else r["model"]


def note_gone(b: dict, r: dict) -> None:
    if r.get("state") != "gone" or not b or (b.get("meta") or {}).get("robot_model_gone") == r["wanted"]:
        return
    db.merge_meta(b["id"], robot_model_gone=r["wanted"])
    db.notify(b["id"], "warn", WORDS["gone_notify"].format(name=b["name"], wanted=label(r["wanted"]),
                                                          label=label(r["model"])))



def unit() -> str:
    return "usd" if account.llm_provider() == "byok" else "credits"


def queued_tier(model_id: str | None) -> dict | None:
    t = (entry(model_id) or {}).get("tier")
    return t if t and t.get("queue") == "caller" else None


def price(model_id: str | None, waits: bool = False) -> dict:
    """The member's price of one model per 1M tokens: {hit, miss, out, long_context, peak, unit}."""
    es = catalog(wait=False)
    e = next((x for x in es if x["id"] == model_id and x["prices"]), None)
    if e:
        t = e.get("tier") if waits else None
        if t and t.get("queue") == "caller":
            return {**t["prices"], "long_context": None, "peak": e["peak"], "unit": unit(), "tier": t["name"]}
        return {**e["prices"], "long_context": e["long_context"], "peak": e["peak"], "unit": unit()}
    priced = [x for x in es if x["prices"]]
    if not priced:
        priced = _builtin_entries(_margin() if unit() == "credits" else 1.0)
    top = {k: max(x["prices"][k] for x in priced) for k in ("hit", "miss", "out")}
    return {**top, "long_context": None, "peak": None, "unit": unit()}


def cost(model_id: str | None, tin: int, cached: int, tout: int, ts: float | None = None,
         prices: dict | None = None) -> float:
    p = dict(prices or price(model_id))
    lc = p.get("long_context") or None
    if isinstance(lc, dict) and tin > int(lc.get("above") or 0) > 0:
        p.update({k: lc[k] for k in ("hit", "miss", "out") if k in lc})
    f = 0.5 if p.get("peak") == "deepseek" and not llm.is_peak(ts) else 1.0
    miss = max(int(tin) - int(cached), 0)
    return f * (int(cached) * float(p.get("hit") or 0) + miss * float(p.get("miss") or 0)
                + int(tout) * float(p.get("out") or 0)) / 1e6


def window(model_id: str | None) -> int:
    e = entry(model_id)
    return int((e or {}).get("context_window") or BUILTIN.get(model_id or "", {}).get("context_window")
               or CONTEXT_WINDOW)


def usable_window(model_id: str | None) -> int:
    return int(window(model_id) * USABLE_SHARE)


def compact_limit(model_id: str | None) -> int:
    """Where Codex compacts a conversation on this model: the member's compact_tokens, clamped to the model's usable window (as Codex clamps it)."""
    want = int(db.get_setting("compact_tokens", 300_000) or 300_000)
    return min(want, usable_window(model_id))


EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max")


def effort_for(model_id: str | None, wanted: str | None = None) -> str | None:
    e = entry(model_id)
    efforts = (e or {}).get("efforts") or BUILTIN.get(model_id or "", {}).get("efforts") or []
    if not efforts:
        return None
    wanted = wanted if wanted is not None else str(db.get_setting("exec_effort", "high") or "high")
    if wanted in efforts:
        return wanted
    known = [x for x in efforts if x in EFFORT_ORDER]
    if wanted in EFFORT_ORDER and known:
        w = EFFORT_ORDER.index(wanted)
        return min(known, key=lambda x: (abs(EFFORT_ORDER.index(x) - w), -EFFORT_ORDER.index(x)))
    de = (e or {}).get("default_effort") or BUILTIN.get(model_id or "", {}).get("default_effort")
    return de if de in efforts else "high" if "high" in efforts else efforts[0]


ROUTINE_ROLES = ("refresh_status", "memory")
ROUTINE_MENU_TITLE = re.compile(r"Menu #\d+( · (retry|resumed after a (restart|memory stop)|nudged|continued|"
                                r"compacted))*")


def routine(run: dict | None) -> bool:
    """A routine run (ROUTINE_ROLES, ROUTINE_MENU_TITLE) that neither the member started nor pinned a model for."""
    if not isinstance(run, dict):
        return False
    meta = run.get("meta")
    meta = (meta if isinstance(meta, dict) else db.jload(meta, {})) or {}
    if meta.get("member") or meta.get("model_pin"):
        return False
    if run.get("kind") == "subtask":
        return (run.get("role") or "") in ROUTINE_ROLES
    return run.get("kind") == "main" and bool(ROUTINE_MENU_TITLE.fullmatch(run.get("title") or ""))


def step_down(model_id: str | None, effort: str | None) -> str | None:
    """The model's own reasoning level just below `effort` (EFFORT_ORDER; DeepSeek: high → low, max → high) — `effort` itself when it is already the model's lowest or none of its levels."""
    if not effort:
        return effort
    e = entry(model_id)
    efforts = (e or {}).get("efforts") or BUILTIN.get(model_id or "", {}).get("efforts") or []
    known = sorted((x for x in efforts if x in EFFORT_ORDER), key=EFFORT_ORDER.index)
    i = known.index(effort) if effort in known else 0
    return known[i - 1] if i > 0 else effort


def efforts_offered() -> list[str]:
    """Every effort an offered main model has (POST /api/settings validates exec_effort against it)."""
    out: list[str] = []
    for e in catalog(wait=False):
        if e["usable"] and e["main_worker"]:
            out += [x for x in e["efforts"] if x not in out]
    order = {x: i for i, x in enumerate(EFFORT_ORDER)}
    out = sorted(out, key=lambda x: (order.get(x, len(order)), out.index(x)))
    return out or ["low", "high", "max"]


def thinking(model_id: str | None) -> bool:
    """Whether llm.chat sends DeepSeek's `thinking` field to this model (only a model that takes it)."""
    e = entry(model_id)
    if e:
        return bool(e["thinking_param"])
    return str(model_id or "").startswith("deepseek")


def sees_images(model_id: str | None) -> bool:
    e = entry(model_id)
    mods = (e or {}).get("modalities") or BUILTIN.get(model_id or "", {}).get("modalities") or ["text"]
    return "image" in mods



_HDR_BAD = re.compile(r"[^\w.:@-]")


def _hdr(v: Any) -> str:
    return _HDR_BAD.sub("", str(v or ""))[:64]


def install() -> str:
    from . import markets
    try:
        return _hdr(markets.install_id())
    except OSError:
        return ""


def hub_headers(source: str, business_id: str | None = None, run_id: str | None = None, *,
                initiator: str | None = None, waits: bool = False) -> dict[str, str]:
    if account.llm_provider() != "hub":
        return {}
    from . import pacing
    who = initiator if initiator in pacing.INITIATORS else pacing.initiator(source)
    h = {"X-HCB-Install": install(), "X-HCB-Source": _hdr(source), pacing.INITIATOR_HEADER: who}
    if business_id:
        h["X-HCB-Business"] = _hdr(business_id)
    if run_id:
        h["X-HCB-Run"] = _hdr(run_id)
    if waits:
        from . import tier_wait
        h[tier_wait.HEADER] = tier_wait.ALLOW
    return {k: v for k, v in h.items() if v}


def charge_of(response: Any) -> float | None:
    try:
        v = float(response.headers.get("x-bizhub-charge-usd"))
    except (TypeError, ValueError, AttributeError):
        return None
    return v if math.isfinite(v) and v >= 0 else None


def small_fallback(model_id: str) -> str | None:
    fb = DEFAULT_SMALL if model_id != DEFAULT_SMALL else None
    if fb and f"small:{model_id}" not in _told:
        _told.add(f"small:{model_id}")
        text = WORDS["small_fallback"].format(label=label(model_id), fallback=label(fb))
        events.emit("system", text)
        db.notify(None, "warn", text)
    return fb



def _codex_entry(tmpl: dict, e: dict, priority: int) -> dict:
    if not e.get("context_window"):
        raise ValueError("no context window")
    c = copy.deepcopy(tmpl)
    lab = _clean_label(e["label"], e["id"])
    c["slug"] = e["id"]
    c["display_name"] = lab
    c["description"] = f"{lab} via HyperC's hub"
    c["context_window"] = c["max_context_window"] = int(e["context_window"])
    c["input_modalities"] = [m for m in ("text", "image") if m in e["modalities"]] or ["text"]
    efforts = list(e["efforts"])
    if efforts:
        c["supported_reasoning_levels"] = [{"effort": x, "description": EFFORT_WORDS.get(x, f"{x} reasoning")}
                                           for x in efforts]
        c["default_reasoning_level"] = e["default_effort"] or ("high" if "high" in efforts else efforts[0])
    else:
        c["supported_reasoning_levels"] = []
    c["apply_patch_tool_type"] = "freeform" if e["codex"]["apply_patch"] else None
    c["priority"] = priority
    mm = c.get("model_messages") or {}
    if isinstance(mm.get("instructions_template"), str):
        mm["instructions_template"] = mm["instructions_template"].replace(IDENTITY, f"running on {lab} as the "
                                                                                   "execution robot", 1)
    return c


def _kept_slugs() -> set[str]:
    """The models a business chose or a running run uses: never dropped from the catalogue."""
    out = {str(r["m"]) for r in db.q("SELECT DISTINCT json_extract(meta, '$.robot_model') m FROM businesses WHERE "
                                     "json_valid(meta) AND status!='archived'") if r["m"]}
    out |= {str(r["model"]) for r in db.q("SELECT DISTINCT model FROM runs WHERE status='running' AND model IS NOT "
                                          "NULL")}
    return out


def codex_catalog_text(entries: list[dict] | None = None, previous: str | None = None) -> tuple[str, list[str]]:
    text = BUNDLED_CATALOG.read_text()
    base = json.loads(text)
    have = {m["slug"] for m in base["models"]}
    tmpl = next(m for m in base["models"] if m["slug"] == TEMPLATE_SLUG)
    prio = max(int(m.get("priority") or 0) for m in base["models"])
    extra, problems = [], []
    for e in (entries if entries is not None else catalog(wait=False)):
        if e["id"] in have or not e["main_worker"] or not e["usable"]:
            continue
        try:
            prio += 1
            extra.append(_codex_entry(tmpl, e, prio))
            have.add(e["id"])
        except (ValueError, KeyError, TypeError) as err:
            problems.append(f"{e['id']}: {err}")
    if previous:
        try:
            kept = _kept_slugs()
            for m in json.loads(previous).get("models") or []:
                if isinstance(m, dict) and m.get("slug") in kept and m["slug"] not in have:
                    extra.append(m)
                    have.add(m["slug"])
        except (ValueError, AttributeError):
            pass
    if not extra:
        return text, problems
    out = dict(base)
    out["models"] = [*base["models"], *extra]
    return json.dumps(out), problems


def check_catalog(text: str) -> str | None:
    from . import codex_runner
    binary = codex_runner.codex_bin()
    if not (shutil.which(binary) or os.path.exists(binary)):
        return "the Codex program is missing"
    tmp_root = config.HOME / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    d = tempfile.mkdtemp(prefix="codex-catalog-", dir=str(tmp_root))
    try:
        path = pathlib.Path(d) / CATALOG_NAME
        path.write_text(text)
        env = {**{k: v for k, v in os.environ.items() if k not in ("HCB_LLM_API_KEY", "OPENAI_API_KEY")},
               "CODEX_HOME": d}
        try:
            out = subprocess.run([binary, "debug", "models", "-c", f"model_catalog_json={json.dumps(str(path))}"],
                                 capture_output=True, text=True, timeout=30, env=env, cwd=d, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            return f"Codex could not check it ({type(e).__name__})"
        if out.returncode == 0:
            return None
        lines = [l for l in (out.stderr or out.stdout or "").splitlines() if l.strip() and "PATH aliases" not in l]
        return (lines[-1] if lines else f"exit {out.returncode}")[:400]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def write_codex_catalog(path: pathlib.Path) -> list[str]:
    with _catalog_lock:
        try:
            previous = path.read_text()
        except OSError:
            previous = None
        try:
            text, problems = codex_catalog_text(previous=previous)
        except Exception as e:
            text, problems = previous or BUNDLED_CATALOG.read_text(), [f"generating it failed: {type(e).__name__}"]
        for p in problems:
            _tell_once(f"skip:{p}", f"Codex catalogue: a robot model was left out — {p}")
        if text != previous:
            bundled = text == BUNDLED_CATALOG.read_text()
            sha = hashlib.sha256(text.encode()).hexdigest()[:12]
            seen = db.get_setting(CATALOG_ERROR, None) or {}
            if not bundled and seen.get("sha") == sha and time.time() - float(seen.get("at") or 0) < 3600:
                why = seen.get("error") or "refused"
            else:
                why = None if bundled else check_catalog(text)
            if why is None:
                _write_atomic(path, text)
                if db.get_setting(CATALOG_ERROR, None):
                    db.set_setting(CATALOG_ERROR, None)
            else:
                if previous is None:
                    _write_atomic(path, BUNDLED_CATALOG.read_text())
                if seen.get("sha") != sha or time.time() - float(seen.get("at") or 0) >= 3600:
                    db.set_setting(CATALOG_ERROR, {**seen, "at": time.time(), "error": why, "sha": sha})
                    if seen.get("sha") != sha:
                        events.emit("error", f"Codex refused the new robot-model catalogue ({why}) — the robots keep "
                                             "the last good one")
        cur = db.get_setting(CATALOG_ERROR, None) or {}
        if problems and cur.get("skipped") != problems[:10]:
            db.set_setting(CATALOG_ERROR, {**cur, "skipped": problems[:10], "skipped_at": time.time()})
    return slugs_in(path)


def _write_atomic(path: pathlib.Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def slugs_in(path: pathlib.Path | None = None) -> list[str]:
    """The slugs of Codex's catalogue in CODEX_HOME (the bundled file while none was written)."""
    for p in (path or config.CODEX_HOME / CATALOG_NAME, BUNDLED_CATALOG):
        try:
            return [m["slug"] for m in json.loads(p.read_text())["models"]]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return []



def _fmt(v: float) -> str:
    if v >= 1:
        return f"{v:,.2f}"
    if v >= 0.1:
        t = f"{v:.3f}".rstrip("0")
        return t if len(t.split(".")[1]) >= 2 else f"{v:.2f}"
    return f"{v:.3g}" if v > 0 else "0"


def _k(n: int) -> str:
    return f"{n / 1_000_000:g}M" if n >= 1_000_000 else f"{round(n / 1000):,}k"


def price_words(e: dict) -> str:
    p = e.get("prices")
    if not p:
        return WORDS["unpriced"]
    key = "prices_usd" if unit() == "usd" else "prices_credits"
    s = WORDS[key].format(miss=_fmt(p["miss"]), hit=_fmt(p["hit"]), out=_fmt(p["out"]))
    return s + (WORDS["offpeak"] if e.get("peak") == "deepseek" else "")


def money(v: float, in_unit: str | None = None) -> str:
    return f"${v:,.2f}" if (in_unit or unit()) == "usd" else f"{v:,.2f} credits"


def long_call(e: dict) -> str | None:
    """'A call at the hand-off size costs up to N' for one model (critique 7d: the caps stop after a call)."""
    if not e.get("prices") or not e.get("context_window"):
        return None
    usable = int(e["context_window"] * USABLE_SHARE)
    tokens = min(int(min(compact_limit(e["id"]), usable) * 1.25), int(e["context_window"] * 0.95))
    out = min(int(e.get("max_output_tokens") or DEFAULT_OUTPUT), DEFAULT_OUTPUT * 4)
    c = cost(e["id"], tokens, 0, out, ts=_peak_ts(), prices={**e["prices"], "long_context": e["long_context"]})
    return WORDS["long_call"].format(tokens=_k(tokens), cost=money(c))


def _peak_ts() -> float:
    return dt.datetime(2026, 10, 12, 2, tzinfo=dt.timezone.utc).timestamp()


def option(e: dict, kind: str = "main") -> dict:
    """One select option: `label` the whole line the open list shows (name, prices, window), `detail` its prices and window again for the line under the closed select, `long_call` a main model's worst call."""
    ok = e["usable"] and _kind_ok(e, kind)
    window = _k(int(e["context_window"])) if e["context_window"] else "—"
    detail = WORDS["detail"].format(prices=price_words(e), window=window)
    if ok and e.get("note"):
        text = WORDS["option_note"].format(label=e["label"], prices=price_words(e), window=window, note=e["note"])
        detail = f"{detail} · {e['note']}"
    elif ok:
        text = WORDS["option"].format(label=e["label"], prices=price_words(e), window=window)
    else:
        why = e["why"] or (WORDS["not_main"] if kind == "main" else WORDS["not_small"]).format(label=e["label"])
        text = WORDS["option_off"].format(label=e["label"], why=why)
    return {"value": e["id"], "label": text, "disabled": not ok, "why": "" if ok else (e["why"] or ""),
            "detail": detail if ok else "", "sees_images": "image" in e["modalities"],
            "long_call": long_call(e) if ok and kind == "main" else None}


def choices(kind: str = "main") -> list[dict]:
    """The select's options for a kind: every model of that kind the list has (an unusable one disabled with its words), the default first."""
    es = [e for e in catalog() if _kind_ok(e, kind)]
    first = default_model(kind, es)
    es.sort(key=lambda e: (e["id"] != first, not e["usable"]))
    return [option(e, kind) for e in es]


def source_line() -> str:
    st = _state(wait=False)
    if st["source"] == "byok":
        return WORDS["src_byok"]
    if st["source"] == "hub":
        return WORDS["src_hub"].format(ago=_ago(st["at"]))
    if st["source"] == "saved":
        return WORDS["src_saved"].format(ago=_ago(st["at"]))
    if st["source"] == "saved_other":
        return WORDS["src_other"].format(ago=_ago(st["at"]))
    return WORDS["src_bundled"]


def _ago(ts: float | None) -> str:
    if not ts:
        return "earlier"
    s = max(0, time.time() - float(ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 86400 * 2:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


def view() -> dict:
    """The Settings card's robot-model fields (GET /api/robot-models): three selects with server words, the source of the list, and the week's spending by model."""
    main = install_model()
    small = small_model()
    stored = str(db.get_setting("exec_effort", "high") or "high")
    used = effort_for(main, stored)
    eff_opts = [{"value": x, "label": x, "disabled": False} for x in efforts_offered()]
    if not any(o["value"] == stored for o in eff_opts):
        eff_opts.append({"value": stored, "label": WORDS["effort_none"].format(wanted=stored), "disabled": True})
    hint = WORDS["effort_hint"]
    if used and used != stored:
        hint = WORDS["effort_clamped"].format(label=label(main), wanted=stored, used=used) + ". " + hint
    from . import routine_model
    return {
        "main": {"label": WORDS["main_label"], "tip": WORDS["main_tip"], "value": main, "options": choices("main"),
                 "hint": ""},
        "effort": {"label": WORDS["effort_label"], "tip": WORDS["effort_tip"], "hint": hint,
                   "value": stored, "options": eff_opts},
        "small": {"label": WORDS["small_label"], "tip": WORDS["small_tip"], "value": small, "options": choices("small"),
                  "hint": ""},
        "routine": routine_model.view(),
        "source": source_line(),
        "spend": spending_week(),
        "unit": unit(),
    }


def _default_option(default: str) -> dict:
    e = entry(default)
    o = option(e) if e else {"detail": "", "long_call": None}
    return {"value": "", "label": WORDS["biz_default"].format(label=label(default)), "disabled": False, "why": "",
            "detail": o["detail"], "sees_images": sees_images(default), "long_call": o["long_call"]}


def business_view(b: dict) -> dict:
    from . import runtimes
    r = resolve(b)
    own = str((b.get("meta") or {}).get("robot_model") or "")
    default = install_model()
    opts = [_default_option(default)] + choices("main")
    if own and not any(o["value"] == own for o in opts):
        why = WORDS["not_byok"] if r["state"] == "byok" else WORDS["not_available"]
        opts.append({"value": own, "label": WORDS["option_off"].format(label=label(own), why=why),
                     "disabled": True, "why": why, "sees_images": False, "long_call": None})
    src = {"business": WORDS["src_business"], "settings": WORDS["src_settings"], "default": WORDS["src_default"]}
    warn = None
    if r["state"] == "gone":
        warn = WORDS["biz_gone"].format(wanted=label(r["wanted"]), label=label(r["model"]))
    elif r["state"] == "refused":
        warn = WORDS["biz_refused"].format(why=r["why"])
    elif r["state"] == "byok":
        warn = WORDS["biz_byok"].format(wanted=label(r["wanted"]), label=label(r["model"]))
    rt = runtimes.effective(b)
    note = None
    if rt != "hyperc":
        agent = runtimes.get(rt)
        note = WORDS["biz_runtime"].format(agent=agent.name if agent else rt)
    return {"title": WORDS["biz_title"], "label": WORDS["biz_label"], "tip": WORDS["biz_tip"],
            "hint": WORDS["biz_hint"], "value": own, "options": opts, "warn": warn, "note": note,
            "line": WORDS["biz_line"].format(label=label(r["model"]), source=src[r["source"]]),
            "save_label": WORDS["biz_save"], "save_tip": WORDS["biz_save_tip"],
            "model": r["model"], "source": r["source"]}


def claim_view(m: dict | None) -> dict:
    default = install_model()
    opts = [_default_option(default)] + choices("main")
    want = str((m or {}).get("default_model") or "")
    if want and is_offered(want):
        value, hint = want, WORDS["claim_market"]
    elif want:
        value, hint = "", WORDS["claim_market_byok" if _byok() else "claim_market_gone"].format(wanted=label(want))
    else:
        value, hint = "", WORDS["claim_settings"]
    return {"label": WORDS["claim_label"], "tip": WORDS["claim_tip"], "value": value, "options": opts, "hint": hint}


def market_words(m: dict) -> dict:
    v = m.get("version")
    want = str(m.get("default_model") or "")
    return {"version": f"v{int(v)}" if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None,
            "model": f"Robot model: {label(want)}" if want else None, "model_id": want or None,
            "offered": is_offered(want) if want else None}


def publish_fields(b: dict) -> dict:
    out: dict[str, Any] = {"default_model": business_model(b)}
    card = ((b.get("meta") or {}).get("publication") or {}).get("card_id")
    if isinstance(card, str) and card.strip():
        out["card_id"] = card.strip()[:120]
    return out


def agents_line(b: dict) -> str:
    from . import runtimes
    rt = runtimes.effective(b)
    if rt != "hyperc":
        agent = runtimes.get(rt)
        return f"- your robot model: the one of {agent.name if agent else rt} (the member's own agent)"
    model = business_model(b)
    images = "yes" if sees_images(model) else "no (use `hcb browser elements` to see a page)"
    return WORDS["agents_line"].format(label=f"{label(model)} (`{model}`)", images=images)



def refusal(value: Any, who: str, kind: str = "main") -> tuple[int, str] | None:
    if not caller.is_member(who):
        return 403, WORDS["agent_refused"].format(Who=who[:1].upper() + who[1:])
    v = str(value or "").strip() if value is None or isinstance(value, str) else None
    if v is None or (v and not MODEL_RE.match(v)):
        return 422, WORDS["malformed"]
    if not v:
        return None
    e = entry(v, wait=True)
    if not e:
        return 409, WORDS["not_offered"].format(model=v)
    if not _kind_ok(e, kind):
        return 409, (WORDS["not_main"] if kind == "main" else WORDS["not_small"]).format(label=e["label"])
    if not e["usable"]:
        return 409, f"{e['label']} {e['why']}" if e["why"] == WORDS["plan"] else f"{e['label']}: {e['why']}"
    return None


def set_business_model(b: dict, value: Any, who: str) -> bool:
    if (r := refusal(value, who)) is not None:
        raise HTTPException(*r)
    v = str(value or "").strip()
    old = str(b["meta"].get("robot_model") or "")
    if v == old:
        return False
    db.merge_meta(b["id"], robot_model=v, robot_model_gone=None,
                  robot_model_set={"at": time.time(), "by": who, "from": old})
    shown = label(v) if v else WORDS["biz_default"].format(label=label(install_model()))
    events.emit("supervisor", f"robot model: {shown} (by {who}) — from the robot's next run, in a fresh conversation",
                business_id=b["id"])
    from . import businesses
    businesses.refresh_agent_files(db.business(b["id"]))
    events.state(b["id"], "business")
    return True


def settings_refusal(key: str, value: Any) -> tuple[int, str] | None:
    if key == "exec_effort":
        offered = efforts_offered()
        return None if value in offered else (422, f"exec_effort must be one of {offered}")
    if key in ("routine_model", "routine_model_runs"):
        from . import routine_model
        return routine_model.settings_refusal(key, value)
    if key not in ("exec_model", "flash_model"):
        return None
    kind = "main" if key == "exec_model" else "small"
    ok = [o["value"] for o in choices(kind) if not o["disabled"]]
    if not isinstance(value, str) or status(value, kind) not in ("ok", "refused"):
        return 422, f"{key} must be one of {ok}"
    if value not in ok:
        e = entry(value) or {}
        return 409, f"{e.get('label') or value} {e.get('why') or WORDS['not_available']}"
    return None


def settings_changed(keys: set[str]) -> None:
    if "exec_model" not in keys:
        return
    db.set_setting(GONE_SETTING, None)

    def go() -> None:
        from . import businesses
        for b in db.businesses():
            if not b["meta"].get("robot_model"):
                businesses.refresh_agent_files(b)
    threading.Thread(target=go, daemon=True, name="robot-model-manuals").start()



CATEGORY = "robot_model"


def fallback_for(model_id: str | None) -> str | None:
    """The robot model a held business may switch to: HyperC's default, else any usable main model, never the one refused."""
    es = [e for e in catalog(wait=False) if e["usable"] and e["main_worker"] and e["id"] != model_id]
    d = default_model("main", es)
    return d if any(e["id"] == d for e in es) else None


def plan_hold(bid: str, model_id: str | None, reason: str | None = None) -> None:
    from . import orchestrator
    b = db.business(bid)
    if not b or b["status"] in ("paused", "archived", "budget"):
        return
    lab = label(model_id)
    plan = not reason or WORDS["plan"] in reason
    reason = reason or WORDS["plan_reason"].format(label=lab)
    orchestrator.set_status(bid, "needs_user", reason[:300])
    register_hooks()
    if db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND category=?",
             (bid, CATEGORY)):
        return
    alt = fallback_for(model_id)
    options = ([WORDS["plan_use"].format(label=label(alt))] if alt else []) + [WORDS["plan_continue"],
                                                                                WORDS["plan_pause"]]
    tid = db.insert("tasks", {"business_id": bid, "list": "question", "category": CATEGORY,
                              "title": WORDS["plan_title" if plan else "cannot_title"].format(label=lab),
                              "owner": "user", "status": "open",
                              "body": WORDS["plan_body"].format(reason=reason.rstrip(".")),
                              "options": db.jdump(options),
                              "links": db.jdump([{"title": WORDS["plan_link"], "url": f"#/b/{bid}/settings"}]),
                              "created_by": "supervisor", "created_at": db.now(), "updated_at": db.now()})
    db.notify(bid, "warn", WORDS["plan_notify"].format(name=b["name"], reason=reason), task_id=tid)
    events.state(bid, "tasks")


def _answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") or "") != CATEGORY or not task.get("business_id"):
        return False
    m = re.match(r"\s*use (.+) for this business\s*$", answer or "", re.I)
    if not m:
        return False
    want = m.group(1).strip()
    e = next((x for x in catalog(wait=False) if x["usable"] and x["main_worker"] and want in (x["label"], x["id"])),
             None)
    if not e:
        return False
    bid = task["business_id"]
    db.merge_meta(bid, robot_model=e["id"], robot_model_gone=None,
                  robot_model_set={"at": time.time(), "by": task.get("answered_by") or caller.MEMBER, "from": "plan"})
    events.emit("supervisor", WORDS["plan_switched"].format(label=e["label"]), business_id=bid)
    from . import businesses, orchestrator
    businesses.refresh_agent_files(db.business(bid))
    b = db.business(bid)
    if b and b["status"] == "needs_user":
        orchestrator.resume(bid, None)
    events.state(bid, "business")
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def hub_usage(since: float) -> list[dict] | None:
    if account.llm_provider() != "hub":
        return None
    key = account.p34_key()
    if not key:
        return None
    sha = _sha(key)
    if _usage["key"] == sha and time.time() - _usage["at"] < USAGE_TTL and _usage["since"] <= since:
        rows = _usage["rows"]
        return None if rows is None else [r for r in rows if _day_ts(r["day"]) >= since - 86400]
    rows, first = None, None
    try:
        with httpx.Client(transport=TRANSPORT, timeout=15, headers={"User-Agent": config.USER_AGENT}) as c:
            r = c.get(f"{config.HUB_URL}/v1/llm/usage/attributed", headers={"Authorization": f"Bearer {key}"},
                      params={"install": install(), "since": int(since)})
        body = r.json() if r.status_code == 200 else None
        if isinstance(body, dict) and isinstance(body.get("rows"), list):
            fd = str(body.get("first_attributed_day") or "")[:10]
            first = fd if re.match(r"^\d{4}-\d{2}-\d{2}$", fd) else None
            rows = []
            for x in body["rows"]:
                if not isinstance(x, dict):
                    continue
                day, model = str(x.get("day") or x.get("date") or "")[:10], str(x.get("model") or "")
                ch = _num(x.get("charge_usd"))
                if re.match(r"^\d{4}-\d{2}-\d{2}$", day) and model and ch is not None:
                    rows.append({"day": day, "model": model, "charge_usd": ch, "source": str(x.get("source") or ""),
                                 "tokens": int(_num(x.get("tokens_in")) or 0) + int(_num(x.get("tokens_out")) or 0)})
    except (httpx.HTTPError, ValueError, TypeError):
        rows = None
    _usage.update(at=time.time(), since=since, rows=rows, key=sha, first=first)
    return rows


def _day_ts(day: str) -> float:
    return dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()


def _day(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


def spending_week() -> dict:
    since = time.time() - 7 * 86400
    rows = hub_usage(since) if unit() == "credits" else None
    by: dict[str, dict] = {}
    if rows is not None:
        for r in rows:
            if _day_ts(r["day"]) + 86400 <= since:
                continue
            x = by.setdefault(r["model"], {"amount": 0.0, "tokens": 0})
            x["amount"] += r["charge_usd"]
            x["tokens"] += r["tokens"]
        note = WORDS["spend_hub"]
    else:
        for r in db.q("SELECT model, SUM(cost_usd) usd, SUM(tokens_in + tokens_out) tok FROM usage WHERE ts>? AND "
                      "(unit IS NULL OR unit=?) AND source NOT IN ('embed', 'image') GROUP BY model", (since, unit())):
            by[str(r["model"] or "—")] = {"amount": float(r["usd"] or 0), "tokens": int(r["tok"] or 0)}
        note = WORDS["spend_byok"] if unit() == "usd" else WORDS["spend_local"]
    items = sorted(by.items(), key=lambda kv: -kv[1]["amount"])
    out = [{"model": m, "label": label(m), "amount": money(v["amount"]),
            "tokens": f"{_k(v['tokens'])} tokens" if v["tokens"] else ""}
           for m, v in items if v["amount"] or v["tokens"]]
    gw = db.q1("SELECT SUM(cost_usd) c, SUM(tokens_in + tokens_out) tok FROM usage WHERE ts>? AND source='embed'",
               (since,)) or {}
    robots = bool(out)
    if gw.get("c") or gw.get("tok"):
        out.append({"model": "embed", "label": WORDS["spend_gateway"], "amount": money(float(gw["c"] or 0), "credits"),
                    "tokens": f"{_k(int(gw['tok']))} tokens" if gw.get("tok") else "",
                    "note": WORDS["spend_gateway_note"]})
    pics = db.q1("SELECT SUM(cost_usd) c FROM usage WHERE ts>? AND source='image'", (since,)) or {}
    if pics.get("c"):
        out.append({"model": "image", "label": WORDS["spend_pictures"], "amount": money(float(pics["c"]), "usd"),
                    "tokens": "", "note": WORDS["spend_pictures_note"]})
    return {"title": WORDS["spend_title"], "note": note if robots or not out else "", "empty": WORDS["spend_none"],
            "rows": out}


def drift(now: float | None = None) -> list[dict]:
    now = now or time.time()
    since = _day_ts(_day(now - 8 * 86400))
    rows = hub_usage(since)
    if not rows:
        return []
    today = _day(now)
    first = _usage.get("first") or min(r["day"] for r in rows)
    start = max(_day(_day_ts(first) + 86400), _day(since))
    hub: dict[tuple[str, str], float] = {}
    for r in rows:
        if r["source"] == "senior" or r["model"] == "browser-use" or r["day"] >= today or r["day"] < start:
            continue
        hub[(r["day"], r["model"])] = hub.get((r["day"], r["model"]), 0.0) + r["charge_usd"]
    if not hub:
        return []
    app_rows = db.q("SELECT strftime('%Y-%m-%d', ts, 'unixepoch') day, model, SUM(cost_usd) usd FROM usage WHERE ts>=? "
                    "AND ts<? AND source NOT IN ('senior', 'embed', 'image') AND (unit IS NULL OR unit='credits') GROUP BY day, "
                    "model", (_day_ts(start), _day_ts(today)))
    mine = {(r["day"], str(r["model"] or "")): float(r["usd"] or 0) for r in app_rows}
    out = []
    for k in sorted(set(hub) | set(mine)):
        a, h = mine.get(k, 0.0), hub.get(k, 0.0)
        if abs(a - h) > DRIFT_MIN and abs(a - h) > DRIFT_SHARE * max(a, h):
            out.append({"day": k[0], "model": k[1], "app": round(a, 4), "hub": round(h, 4)})
    return out



def review(now: float, apply: bool) -> list[dict]:
    out = []
    err = db.get_setting(CATALOG_ERROR, None) or {}
    if err.get("error") and now - float(err.get("at") or 0) < 7 * 86400:
        out.append({"check": "robot_model_catalogue", "problem": "Codex refused the new robot-model catalogue",
                    "evidence": str(err["error"])[:300], "fix": "none — the robots keep the last good catalogue; "
                    "HyperC's hub list or the app's generator needs a look", "applied": False})
    if err.get("skipped") and now - float(err.get("skipped_at") or 0) < 7 * 86400:
        out.append({"check": "robot_model_skipped", "problem": "A robot model HyperC offers was left out of Codex's "
                    "catalogue", "evidence": "; ".join(err["skipped"])[:300],
                    "fix": "none — the robots cannot choose it until its entry is valid", "applied": False})
    fb = db.q("SELECT id, business_id, model FROM runs WHERE started_at>? AND COALESCE(runtime, '') IN ('hyperc', '') "
              "AND json_valid(meta) AND json_extract(meta, '$.fallback_metadata') IS NOT NULL ORDER BY started_at DESC "
              "LIMIT 5", (now - 86400,))
    if fb:
        out.append({"check": "robot_model_fallback", "problem": "Robots ran without their Codex catalogue entry "
                    "(fallback metadata: no apply_patch tool, a smaller window)",
                    "evidence": ", ".join(f"{r['id']} ({r['model']})" for r in fb),
                    "fix": "none — check the catalogue in CODEX_HOME against the hub's list", "applied": False})
    d = drift(now)
    if d:
        worst = max(d, key=lambda x: abs(x["app"] - x["hub"]))
        out.append({"check": "usage_drift", "problem": "The app's count of the robots' spending differs from HyperC's "
                    "charge", "evidence": f"{len(d)} day × model pairs; e.g. {worst['day']} {worst['model']}: the app "
                    f"{worst['app']:.2f}, the hub {worst['hub']:.2f} credits",
                    "fix": "none — the hub's charge is what the member pays; the app's caps run on its own count",
                    "applied": False})
    return out


def review_business(b: dict, now: float, apply: bool) -> list[dict]:
    r = resolve(b)
    if r["state"] == "gone":
        applied = False
        if apply and (b.get("meta") or {}).get("robot_model_gone") != r["wanted"]:
            note_gone(b, r)
            applied = True
        return [{"check": "robot_model_gone", "problem": "This business's robot model is not offered any more",
                 "evidence": f"meta.robot_model = {r['wanted']}; the robots use {r['model']}",
                 "fix": "told the member" if applied else "none — the member chooses another in its Settings tab",
                 "applied": applied}]
    if r["state"] == "refused":
        return [{"check": "robot_model_refused", "problem": "This business's robot model needs a paid plan",
                 "evidence": r["why"], "fix": "none — the member chooses another robot model or upgrades",
                 "applied": False}]
    return []


def screen(b: dict) -> dict:
    r = resolve(b)
    return {"model": r["model"], "label": label(r["model"]), "source": r["source"], "state": r["state"],
            "wanted": r["wanted"] or None, "line": business_view(b)["line"]}



router = APIRouter()


@router.get("/api/robot-models")
def get_robot_models(force: bool = False):
    if force:
        catalog(force=True)
    return view()


@router.get("/api/robot-models/choices")
def get_choices(kind: str = "main", market: str = ""):
    if kind not in ("main", "small"):
        raise HTTPException(422, "kind: main or small")
    if kind == "small":
        return {"label": WORDS["small_label"], "tip": WORDS["small_tip"], "value": small_model(),
                "options": choices("small"), "hint": ""}
    m = None
    if market:
        from . import markets
        m = markets.get(market)
    return claim_view(m)


@router.get("/api/businesses/{bid}/robot-model")
def get_business_model(bid: str):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return business_view(b)


def claim_refusal(value: Any, request: Request | None) -> None:
    if value in (None, ""):
        return
    if (r := refusal(value, caller.label(request))) is not None:
        raise HTTPException(*r)


def register_agent_commands() -> None:
    pass
