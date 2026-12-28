"""Robot runtimes: the agent CLI that runs a robot run."""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable

from . import account, config, db, events, llm, vault

db.ensure_column("runs", "runtime", "TEXT NOT NULL DEFAULT ''")

AGENTS_DIR = config.HOME / "agents"
CLAUDE_DIR = AGENTS_DIR / "claude"
CLAUDE_HOME = CLAUDE_DIR / "home"
CLAUDE_CONFIG = CLAUDE_DIR / "config"
CLAUDE_NPM = CLAUDE_DIR / "npm"
XAI_URL = os.environ.get("HCB_XAI_URL", "https://api.x.ai/v1").rstrip("/")
ANTHROPIC_URL = os.environ.get("HCB_ANTHROPIC_URL", "https://api.anthropic.com").rstrip("/")

V_CLAUDE_TOKEN = "__claude_oauth_token"
V_ANTHROPIC_KEY = "__anthropic_api_key"
V_XAI_KEY = "__xai_api_key"

SENIOR = ("senior_claude", "senior_openai")

PURPOSES = ("install", "login", "login-api-key", "status", "logout", "interactive", "test")
TEST_PROMPT = "Reply with exactly: OK"
TEST_SECONDS = 90

DEFAULTS = {"robot_runtime": "hyperc", "hyperc_harness": "dsh", "codex_model": "", "claude_model": "opus", "claude_version": "stable",
            "grok_model": "grok-4"}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-\[\]]{0,79}$")
VERSION_RE = re.compile(r"^(stable|latest|\d+\.\d+\.\d+)$")


class NotReady(RuntimeError):
    """The runtime cannot run now; the message tells the member what to do."""


class ModelNotReady(NotReady):
    """The HyperC robot's robot model cannot run now (its plan does not cover it, Codex's catalogue lacks it): the business waits on the robot-model question (robot_models.plan_hold), not the agent question."""

    def __init__(self, message: str, model: str | None = None):
        super().__init__(message)
        self.model = model


@dataclasses.dataclass
class Launch:
    """How one run starts on a runtime (codex_runner, claude_runner or dsh_runner consume it)."""
    runtime: str
    family: str
    binary: str
    home: pathlib.Path
    model: str
    label: str
    env: dict[str, str]
    drop_env: tuple[str, ...] = ()
    drop_prefixes: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    sandbox: str = ""


@dataclasses.dataclass
class Runtime:
    id: str
    name: str
    family: str
    about: str
    pays: str
    own_account: bool
    ready: Callable[[], tuple[bool, str]]
    prepare: Callable[[dict], Launch]
    beta: bool = False
    selectable: bool = True
    model_setting: str = ""
    install: str = ""
    sign_in: str = ""
    api_key: str = ""
    usage: Callable[..., float] | None = None
    home_dir: pathlib.Path | None = None


_REGISTRY: dict[str, Runtime] = {}


def register(rt: Runtime) -> Runtime:
    _REGISTRY[rt.id] = rt
    return rt


def get(rid: str | None) -> Runtime | None:
    return _REGISTRY.get(rid or "")


def all_runtimes() -> list[Runtime]:
    return list(_REGISTRY.values())


def home(rid: str) -> pathlib.Path:
    rt = _REGISTRY.get(rid)
    if rt and rt.home_dir:
        return rt.home_dir
    return config.CODEX_HOME if rid == "hyperc" else AGENTS_DIR / rid


def setting(key: str) -> Any:
    v = db.get_setting(key, None)
    if key == "codex_model" and isinstance(v, str) and config.retired_gpt_model(v.strip()):
        return config.GPT_SOL_MODEL
    return DEFAULTS.get(key) if v is None else v


def effective(b: dict | None) -> str:
    """The runtime a business's next run uses: its override, else the global choice."""
    meta = (b or {}).get("meta") or {}
    return (meta.get("runtime") if isinstance(meta, dict) else "") or setting("robot_runtime") or "hyperc"


def thread_owner(thread_id: str | None, exclude_run: str | None = None) -> str | None:
    """The runtime whose conversation `thread_id` is: that of the latest run that actually started with it (legacy runs, before runtimes existed, were all the HyperC robot)."""
    last = thread_last(thread_id, exclude_run)
    return last[0] if last else None


def thread_last(thread_id: str | None, exclude_run: str | None = None) -> tuple[str, str | None] | None:
    r = thread_record(thread_id, exclude_run)
    return ((r["runtime"] or "hyperc"), (r["model"] or None)) if r else None


def thread_record(thread_id: str | None, exclude_run: str | None = None) -> dict | None:
    """The runtime pays for the run."""
    if not thread_id:
        return None
    return db.q1("SELECT runtime, model, business_id, CASE WHEN json_valid(meta) THEN "
                 "json_extract(meta, '$.harness') END AS harness FROM runs WHERE thread_id=? "
                 "AND started_at IS NOT NULL AND id!=? ORDER BY started_at DESC LIMIT 1",
                 (thread_id, exclude_run or ""))


def runs_using(rid: str) -> list[dict]:
    rows = db.q("SELECT id, business_id, title, runtime FROM runs WHERE status='running'")
    return [r for r in rows if (r["runtime"] or "hyperc") == rid]



_state_lock = threading.RLock()


def state(rid: str) -> dict:
    return dict((db.get_setting("agents_state", {}) or {}).get(rid) or {})


def set_state(rid: str, **kv: Any) -> dict:
    with _state_lock:
        st = db.get_setting("agents_state", {}) or {}
        cur = dict(st.get(rid) or {})
        for k, v in kv.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        st[rid] = cur
        db.set_setting("agents_state", st)
    events.state(None, "agents")
    return cur


def clear_state(rid: str) -> None:
    with _state_lock:
        st = db.get_setting("agents_state", {}) or {}
        st.pop(rid, None)
        db.set_setting("agents_state", st)
    events.state(None, "agents")



def codex_binary() -> str:
    from .codex_runner import codex_bin
    return codex_bin()


def _exists(p: str | None) -> bool:
    return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)


def claude_binary() -> str | None:
    o = os.environ.get("HCB_CLAUDE_BIN", "")
    if o:
        return o if _exists(o) else None
    for p in (CLAUDE_HOME / ".local" / "bin" / "claude", CLAUDE_NPM / "node_modules" / ".bin" / "claude"):
        if _exists(str(p)):
            return str(p)
    return None


_versions: dict[str, tuple[float, str]] = {}


def version_of(binary: str | None, rid: str = "hyperc") -> str:
    """`<binary> --version` (first line), cached per binary and mtime."""
    if not _exists(binary):
        return ""
    mt = os.path.getmtime(binary)
    hit = _versions.get(binary)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=20, env=_tool_env(rid),
                             cwd=str(config.HOME))
        line = next((l.strip() for l in (out.stdout or "").splitlines() if l.strip()), "")
    except (OSError, subprocess.SubprocessError):
        line = ""
    from .terminal import scrub_text
    line = scrub_text(line)[:80]
    _versions[binary] = (mt, line)
    return line



def claude_credential() -> tuple[str, str] | None:
    tok, key = vault.secret(V_CLAUDE_TOKEN), vault.secret(V_ANTHROPIC_KEY)
    have = {"token": ("CLAUDE_CODE_OAUTH_TOKEN", tok) if tok else None,
            "api_key": ("ANTHROPIC_API_KEY", key) if key else None,
            "login": ("login", "") if (CLAUDE_CONFIG / ".credentials.json").exists() else None}
    via = state("claude").get("signed_in_via")
    return have.get(via) or have["token"] or have["api_key"] or have["login"]


def codex_signed_in(rid: str = "codex") -> bool:
    return (home(rid) / "auth.json").exists()



def _codex_present() -> bool:
    b = codex_binary()
    return _exists(b) or bool(shutil.which(b))


def _ready_hyperc() -> tuple[bool, str]:
    _, key = llm.endpoint()
    if key:
        return True, ""
    return False, "No LLM credential: log in with a P34 key or set your own DeepSeek key in Settings."


def _ready_codex() -> tuple[bool, str]:
    if not _codex_present():
        return False, "The Codex program is missing on this machine — reinstall the app (it ships with Codex)."
    if not (home("codex") / "config.toml").exists():
        return False, "OpenAI Codex is not set up — open Agents → OpenAI Codex → Install."
    if not codex_signed_in("codex"):
        return False, "OpenAI Codex is not signed in — open Agents → OpenAI Codex → Sign in."
    return True, ""


def _ready_claude() -> tuple[bool, str]:
    if not claude_binary():
        return False, "Claude Code is not installed — open Agents → Claude Code → Install."
    if not claude_credential():
        return False, "Claude Code is not signed in — open Agents → Claude Code → Sign in."
    return True, ""


def _ready_grok() -> tuple[bool, str]:
    if not _codex_present():
        return False, "The Codex program is missing on this machine — reinstall the app (it ships with Codex)."
    if not (home("grok") / "config.toml").exists():
        return False, "Grok is not set up — open Agents → Grok → Install."
    if not vault.secret(V_XAI_KEY):
        return False, "Grok has no xAI API key — open Agents → Grok → Sign in."
    return True, ""



CLAUDE_INHERITED = ("CLAUDE", "ANTHROPIC_")


def hyperc_model(run: dict | None, b: dict | None = None) -> tuple[str, str | None]:
    from . import robot_models, routine_model
    meta = (run or {}).get("meta") if isinstance(run, dict) else None
    meta = (meta if isinstance(meta, dict) else db.jload(meta, {})) or {}
    pin = str(meta.get("model_pin") or "")
    if b is None and (run or {}).get("business_id"):
        b = db.business(run["business_id"])
    model = pin if pin and robot_models.is_offered(pin) else robot_models.business_model(b)
    own = str(meta.get("effort_pin") or "")
    if own:
        return model, robot_models.effort_for(model, own)
    effort = robot_models.effort_for(model)
    if robot_models.routine(run):
        effort = robot_models.step_down(model, effort)
    if (got := routine_model.pick(run, b)) and got["model"]:
        return got["model"], robot_models.effort_for(got["model"], effort)
    return model, effort


DSH_MODELS = {"deepseek-flash", "deepseek-flash-di", "deepseek-flash-di-1214", "deepseek-flash-or", "ember-1.1"}


def hyperc_harness(run: dict, model: str | None) -> str:
    """Use the workspace choice for supported HyperC coding and service launches."""
    if model not in DSH_MODELS or not (run.get("business_id") or run.get("role") == "ugs_builder"):
        return "codex"
    return "dsh" if setting("hyperc_harness") == "dsh" else "codex"


def _prepare_hyperc(run: dict) -> Launch:
    """Resolve entitlement, model, effort, Hub attribution and frozen prices for both HyperC harnesses."""
    from . import codex_runner, robot_models
    base, key = llm.endpoint()
    if not key:
        raise NotReady(_ready_hyperc()[1])
    b = db.business(run["business_id"]) if isinstance(run, dict) and run.get("business_id") else None
    meta = (run or {}).get("meta") if isinstance(run, dict) else None
    meta = (meta if isinstance(meta, dict) else db.jload(meta, {})) or {}
    pinned = bool(meta.get("model_pin")) and robot_models.is_offered(str(meta.get("model_pin")))
    if not pinned and b:
        r = robot_models.resolve(b)
        if r["state"] == "refused":
            raise ModelNotReady(robot_models.WORDS["plan_reason"].format(label=robot_models.label(r["wanted"]))
                                if robot_models.WORDS["plan"] in r["why"] else r["why"], r["wanted"])
        if r["state"] in ("gone", "byok"):
            robot_models.note_gone(b, r)
            if run.get("id"):
                events.emit("system", robot_models.WORDS["run_" + r["state"]].format(
                    wanted=robot_models.label(r["wanted"]), label=robot_models.label(r["model"])),
                    run_id=run["id"], business_id=b["id"])
    model, effort = hyperc_model(run, b)
    if isinstance(run, dict):
        from . import routine_model
        routine_model.note(run, b, routine_model.pick(run, b), model)
    harness = hyperc_harness(run or {}, model)
    if harness == "codex":
        codex_runner.write_codex_config("hyperc")
        if model not in codex_runner.catalog_slugs():
            raise ModelNotReady(robot_models.WORDS["missing_catalogue"].format(
                label=robot_models.label(model), why="Codex has not accepted its entry"), model)
        args: list[str] = []
        if model != codex_runner.exec_model():
            args += ["-c", f"model={json.dumps(model)}"]
        if effort and effort != codex_runner.config_effort():
            args += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
        limit = robot_models.compact_limit(model)
        if limit < min(codex_runner.compact_tokens(), robot_models.usable_window(codex_runner.exec_model())):
            args += ["-c", f"model_auto_compact_token_limit={limit}"]
        e = robot_models.entry(model) or {}
        if (e.get("codex") or {}).get("multi_agent") is False:
            args += ["-c", "features.multi_agent=false"]
        if setting("hyperc_harness") == "dsh" and model not in DSH_MODELS and (run or {}).get("id"):
            events.emit("system", f"DSH supports DeepSeek Flash. Using Codex for {robot_models.label(model)}.",
                        run_id=run["id"], business_id=(b or {}).get("id"))
    from . import pacing, tier_wait
    tier = robot_models.queued_tier(model) if account.llm_provider() == "hub" else None
    waits, why = tier_wait.decide(run if isinstance(run, dict) else None, b) if tier else (False, "no_tier")
    tier = tier if waits else None
    headers = robot_models.hub_headers("agent", (b or {}).get("id"), (run or {}).get("id"),
                                       initiator=pacing.initiator("agent", run if isinstance(run, dict) else None),
                                       waits=waits)
    if isinstance(run, dict) and run.get("id"):
        p = robot_models.price(model, waits=bool(tier))
        queue = {"waits": bool(tier), "why": why, "tier": tier["name"] if tier else None}
        with db._write_lock:
            db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.prices', "
                 "json(?), '$.queue', json(?), '$.harness', ?) WHERE id=?",
                 (json.dumps({model: p}), json.dumps(queue), harness, run["id"]))
        if tier:
            events.emit("system", robot_models.WORDS["run_waits"].format(label=robot_models.label(model)),
                        run_id=run["id"], business_id=(b or {}).get("id"))
    if harness == "dsh":
        from . import dsh_runner
        return dsh_runner.prepare(run, model, effort, base, key, headers)
    if headers:
        args += ["-c", "model_providers.hcb.http_headers=" + codex_runner.toml_table({"User-Agent": config.USER_AGENT,
                                                                                      **headers})]
    if tier:
        args += ["-c", f"model_providers.hcb.stream_idle_timeout_ms={tier_wait.IDLE_TIMEOUT_MS}"]
    return Launch("hyperc", "codex", codex_binary(), config.CODEX_HOME, model, model,
                  {"CODEX_HOME": str(config.CODEX_HOME), "HCB_LLM_API_KEY": key}, args=tuple(args))


def _prepare_codex(run: dict) -> Launch:
    from . import codex_runner
    codex_runner.write_codex_config("codex")
    model = (setting("codex_model") or "").strip()
    return Launch("codex", "codex", codex_binary(), home("codex"), model or "account default",
                  f"OpenAI Codex, {model or 'your account default model'}", {"CODEX_HOME": str(home("codex"))},
                  drop_env=("HCB_LLM_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"))


def _prepare_grok(run: dict) -> Launch:
    from . import codex_runner
    key = vault.secret(V_XAI_KEY)
    if not key:
        raise NotReady(_ready_grok()[1])
    codex_runner.write_codex_config("grok")
    model = setting("grok_model") or "grok-4"
    return Launch("grok", "codex", codex_binary(), home("grok"), model, f"Grok, {model}",
                  {"CODEX_HOME": str(home("grok")), "XAI_API_KEY": key}, drop_env=("HCB_LLM_API_KEY",))


def _prepare_claude(run: dict) -> Launch:
    binary, cred = claude_binary(), claude_credential()
    if not binary or not cred:
        raise NotReady(_ready_claude()[1])
    CLAUDE_CONFIG.mkdir(parents=True, exist_ok=True)
    env = {"CLAUDE_CONFIG_DIR": str(CLAUDE_CONFIG), "DISABLE_AUTOUPDATER": "1"}
    if cred[0] != "login":
        env[cred[0]] = cred[1]
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        env["IS_SANDBOX"] = "1"
    model = setting("claude_model") or "opus"
    return Launch("claude", "claude", binary, CLAUDE_CONFIG, model, f"claude, {model}", env,
                  drop_prefixes=CLAUDE_INHERITED)


def _pays_hyperc() -> str:
    return ("your own DeepSeek key (BYOK) — HyperC charges nothing for tokens" if account.llm_provider() == "byok"
            else "P34 credits — the default HyperC-provided LLM model (charged)")


register(Runtime(
    "hyperc", "HyperC robot", "codex",
    "Run coding robots and service builds with Codex or use DeepSeek Harness for DeepSeek Flash. "
    "Works with your P34 key or your own DeepSeek key in Settings.",
    "P34 credits", False, _ready_hyperc, _prepare_hyperc))
register(Runtime(
    "codex", "OpenAI Codex", "codex",
    "OpenAI's Codex agent on your own ChatGPT plan or OpenAI API key. It runs the same pinned Codex program "
    "as the HyperC robot, with its own sign-in and settings kept separate from HyperC's.",
    "your ChatGPT plan or OpenAI key", True, _ready_codex, _prepare_codex,
    model_setting="codex_model", install="instant", sign_in="terminal", api_key="OpenAI API key (sk-…)"))
register(Runtime(
    "claude", "Claude Code", "claude",
    "Anthropic's Claude Code agent on your own Claude plan (Pro/Max) or Anthropic API key. Installed into this "
    "app's own folder — nothing changes in your home folder or in any other Claude Code you use.",
    "your Claude plan or Anthropic key", True, _ready_claude, _prepare_claude,
    model_setting="claude_model", install="terminal", sign_in="terminal", api_key="Anthropic API key (sk-ant-…)"))
register(Runtime(
    "grok", "Grok (xAI)", "codex",
    "xAI's Grok models driven by the Codex agent through xAI's OpenAI-compatible API, on your own xAI API key. "
    "Beta: HyperC could not test it end to end without a key — run Test before you rely on it.",
    "your xAI key", True, _ready_grok, _prepare_grok, beta=True,
    model_setting="grok_model", install="instant", sign_in="terminal", api_key="xAI API key (xai-…)"))



def record_usage(rid: str, model: str, tin: int, cached: int, tout: int, business_id: str | None,
                 run_id: str | None, *, prices: dict | None = None) -> float:
    """One model call's tokens."""
    rt = get(rid)
    if rt and rt.usage:
        return float(rt.usage(model, tin, cached, tout, business_id, run_id) or 0.0)
    if rt and rt.own_account:
        db.insert("usage", {"ts": db.now(), "business_id": business_id, "run_id": run_id, "source": "agent-own",
                            "model": model or rid, "tokens_in": tin, "tokens_cached": cached, "tokens_out": tout,
                            "cost_usd": 0.0, "unit": "credits"})
        return 0.0
    return llm.record_usage("agent", model, tin, cached, tout, business_id, run_id, prices=prices)


_AUTH_ERR = re.compile(r"authentication_error|authentication_failed|invalid[ _-]?(?:x-)?api[ _-]?key|incorrect api key|"
                       r"oauth token (?:has )?(?:expired|been revoked)|please run /login|token_expired|"
                       r"\b401\b[^\n]{0,60}(?:unauthori[sz]ed|invalid|expired)|(?:unauthori[sz]ed|invalid|expired)[^\n]{0,60}\b401\b|"
                       r"(?:you are|you're) not (?:logged|signed) in", re.I)
_LIMIT_ERR = re.compile(r"(?<!not your )usage limit|usage_limit_reached|insufficient_quota|exceeded your current quota|"
                        r"spending limit|credit balance is too low|limit reached for your plan", re.I)


def own_account_problem(rid: str, text: str) -> str | None:
    """A failed run on the member's own account that only the member can fix (sign-in refused, their plan's usage limit or credit used up): the member-facing reason, else None."""
    rt = get(rid)
    if not rt or not rt.own_account or not text:
        return None
    if _AUTH_ERR.search(text):
        return f"{rt.name} refused the sign-in (the token or key may have expired or been revoked) — open Agents → {rt.name} → Sign in."
    if _LIMIT_ERR.search(text):
        return (f"{rt.name} reports that your own account's usage limit or credit is used up — wait for it to reset, "
                f"add credit, or switch this business to the HyperC robot in Settings → Agents.")
    return None



_login_status: dict[str, tuple[float, str]] = {}


def _codex_login_detail(rid: str) -> str:
    hit = _login_status.get(rid)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    detail = ""
    try:
        out = subprocess.run([codex_binary(), "login", "status"], capture_output=True, text=True, timeout=15,
                             env=_tool_env(rid), cwd=str(home(rid)))
        from .terminal import scrub_text
        lines = [l.strip() for l in (out.stdout + "\n" + out.stderr).splitlines()
                 if l.strip() and "PATH aliases" not in l]
        detail = scrub_text(lines[-1])[:120] if lines else ""
    except (OSError, subprocess.SubprocessError):
        pass
    _login_status[rid] = (time.time(), detail)
    return detail


def installed(rid: str) -> bool:
    if rid == "hyperc":
        return True
    if rid == "claude":
        return claude_binary() is not None
    return _codex_present() and (home(rid) / "config.toml").exists()


def signed_in(rid: str) -> tuple[bool, str]:
    """(signed in, how) — never calls the provider."""
    if rid == "hyperc":
        ok = _ready_hyperc()[0]
        return ok, ("your DeepSeek key" if account.llm_provider() == "byok" else "your P34 key") if ok else ""
    if rid == "codex":
        if not codex_signed_in("codex"):
            return False, ""
        d = _codex_login_detail("codex")
        return True, d.replace("Logged in using ", "") if d.startswith("Logged in") else "signed in"
    if rid == "claude":
        c = claude_credential()
        return bool(c), {"CLAUDE_CODE_OAUTH_TOKEN": "Claude account (long-lived token)",
                         "ANTHROPIC_API_KEY": "Anthropic API key", "login": "Claude account"}.get((c or ("",))[0], "")
    if rid == "grok":
        return bool(vault.secret(V_XAI_KEY)), "xAI API key" if vault.secret(V_XAI_KEY) else ""
    rt = get(rid)
    return (rt.ready()[0], "") if rt else (False, "")


def status(rid: str) -> dict:
    rt = get(rid)
    if not rt:
        raise KeyError(rid)
    st = state(rid)
    ok, why = rt.ready()
    signed, via = signed_in(rid)
    if rid == "hyperc":
        ver = ""
    elif rt.family == "claude":
        ver = st.get("version") or version_of(claude_binary(), "claude")
    else:
        ver = version_of(codex_binary()) if installed(rid) else ""
    busy = runs_using(rid)
    return {"id": rid, "name": rt.name, "family": rt.family, "about": rt.about,
            "pays": _pays_hyperc() if rid == "hyperc" else rt.pays, "own_account": rt.own_account,
            "beta": rt.beta, "selectable": rt.selectable, "installed": installed(rid), "version": ver,
            "signed_in": signed, "signed_in_via": via, "ready": ok, "reason": why, "test": st.get("test"),
            "installed_at": st.get("installed_at"), "signed_in_at": st.get("signed_in_at"),
            "install": rt.install, "sign_in": rt.sign_in, "api_key": rt.api_key,
            "model_setting": rt.model_setting, "model": setting(rt.model_setting) if rt.model_setting else "",
            "busy": len(busy), "deletable": rid != "hyperc" and rt.install != "",
            "interactive": rt.family == "claude", "testable": rid != "hyperc"}



def _private_dir(p: pathlib.Path) -> pathlib.Path:
    p.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p, 0o700)
    except OSError:
        pass
    return p


def _inside_agents(p: pathlib.Path) -> bool:
    try:
        return p.resolve().is_relative_to(AGENTS_DIR.resolve()) and p.resolve() != AGENTS_DIR.resolve()
    except OSError:
        return False


def _rmtree(p: pathlib.Path) -> None:
    """Delete a file, link or folder — only ever inside AGENTS_DIR."""
    if p.is_symlink() or p.is_file():
        if _inside_agents(p.parent) or p.parent.resolve() == AGENTS_DIR.resolve():
            p.unlink(missing_ok=True)
    elif p.exists() and _inside_agents(p):
        shutil.rmtree(p, ignore_errors=True)


def install_instant(rid: str) -> dict:
    """Codex-family runtimes ship with the app: set up the isolated CODEX_HOME and its config, check the pinned binary runs."""
    from . import codex_runner
    rt = get(rid)
    if not rt or rt.install != "instant":
        raise ValueError(f"{rid} is not installed this way")
    if not _codex_present():
        raise NotReady("The Codex program is missing on this machine — reinstall the app (it ships with Codex).")
    _private_dir(home(rid))
    codex_runner.write_codex_config(rid)
    ver = version_of(codex_binary())
    return set_state(rid, installed_at=time.time(), version=ver)


def remove_claude_binary() -> None:
    """Reinstall: a fresh binary next time, keeping the config dir and the stored sign-in."""
    for p in (CLAUDE_HOME / ".local" / "share" / "claude", CLAUDE_HOME / ".local" / "bin" / "claude",
              CLAUDE_HOME / ".local" / "state" / "claude", CLAUDE_NPM):
        _rmtree(p)
    _versions.clear()
    set_state("claude", version=None, installed_at=None)


def after_claude_install(ok: bool, s=None) -> dict:
    b = claude_binary()
    if ok and b:
        st = set_state("claude", installed_at=time.time(), version=version_of(b, "claude"),
                       via="npm" if str(CLAUDE_NPM) in b else "native", install_error=None)
        if s is not None:
            s.result = {"ok": True, "message": f"Claude Code {st.get('version') or ''} is installed — now sign in."}
        return st
    if s is not None:
        s.result = {"ok": False, "message": "Claude Code was not installed — the output above says why. Try Install again."}
    return set_state("claude", install_error=time.time())


def store_claude_token(token: str) -> None:
    vault.put(V_CLAUDE_TOKEN, kind="api_key", secret=token, notes="Claude Code long-lived token (claude setup-token)")
    set_state("claude", signed_in_at=time.time(), signed_in_via="token")


def _tool_env(rid: str, extra: dict | None = None) -> dict[str, str]:
    """Environment for a short non-interactive agent CLI call (--version, login status, logout, api-key login): the runtime's own dirs, so nothing reads or writes the service user's home."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(CLAUDE_INHERITED) and k not in ("HCB_LLM_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")}
    env["DISABLE_AUTOUPDATER"] = "1"
    if rid == "claude":
        env.update({"HOME": str(_private_dir(CLAUDE_HOME)), "CLAUDE_CONFIG_DIR": str(_private_dir(CLAUDE_CONFIG))})
    elif rid == "hyperc":
        env["CODEX_HOME"] = str(config.CODEX_HOME)
    else:
        env.update({"CODEX_HOME": str(home(rid)), "HOME": str(_private_dir(home(rid) / "home"))})
    env.update(extra or {})
    return env


def _http_get(url: str, headers: dict) -> int | None:
    import httpx
    from . import outbound
    try:
        return outbound.get(url, headers={"User-Agent": config.USER_AGENT, **headers}, timeout=20).status_code
    except httpx.HTTPError:
        return None


KEY_RE = {"codex": re.compile(r"^sk-[A-Za-z0-9_\-]{16,}$"), "claude": re.compile(r"^sk-ant-[A-Za-z0-9_\-]{16,}$"),
          "grok": re.compile(r"^xai-[A-Za-z0-9_\-]{16,}$")}


def set_api_key(rid: str, key: str) -> dict:
    """Sign in with an API key from a password field."""
    key = (key or "").strip()
    rx = KEY_RE.get(rid)
    if not rx:
        raise ValueError("this agent has no API-key sign-in")
    if not rx.match(key):
        raise ValueError({"codex": "an OpenAI API key starts with sk-", "claude": "an Anthropic API key starts with sk-ant-",
                          "grok": "an xAI API key starts with xai-"}[rid])
    if rid == "codex":
        if not (home("codex") / "config.toml").exists():
            install_instant("codex")
        try:
            out = subprocess.run([codex_binary(), "login", "--with-api-key"], input=key + "\n", capture_output=True,
                                 text=True, timeout=60, env=_tool_env("codex"), cwd=str(home("codex")))
        except (OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"codex login failed: {e}")
        if out.returncode != 0 or not codex_signed_in("codex"):
            from .terminal import scrub_text
            raise ValueError("codex login failed: " + scrub_text((out.stderr or out.stdout or "").strip())[-300:])
        _login_status.pop("codex", None)
        return set_state("codex", signed_in_at=time.time(), signed_in_via="api_key")
    if rid == "claude":
        code = _http_get(f"{ANTHROPIC_URL}/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"})
        if code in (401, 403):
            raise ValueError("Anthropic refused this key")
        vault.put(V_ANTHROPIC_KEY, kind="api_key", secret=key, notes="Claude Code: own Anthropic API key")
        return set_state("claude", signed_in_at=time.time(), signed_in_via="api_key",
                         key_checked=code == 200 or None)
    code = _http_get(f"{XAI_URL}/models", {"Authorization": f"Bearer {key}"})
    if code in (401, 403):
        raise ValueError("xAI refused this key")
    if code != 200:
        raise ValueError("could not reach xAI to check the key — try again" + (f" (HTTP {code})" if code else ""))
    vault.put(V_XAI_KEY, kind="api_key", secret=key, notes="Grok (xAI) API key for the robots")
    if not (home("grok") / "config.toml").exists():
        install_instant("grok")
    return set_state("grok", signed_in_at=time.time(), signed_in_via="api_key")


def logout(rid: str) -> dict:
    if rid == "codex":
        if codex_signed_in("codex") and _codex_present():
            try:
                subprocess.run([codex_binary(), "logout"], capture_output=True, timeout=30, env=_tool_env("codex"),
                               cwd=str(home("codex")))
            except (OSError, subprocess.SubprocessError):
                pass
        (home("codex") / "auth.json").unlink(missing_ok=True)
        _login_status.pop("codex", None)
    elif rid == "claude":
        vault.delete(V_CLAUDE_TOKEN)
        vault.delete(V_ANTHROPIC_KEY)
        (CLAUDE_CONFIG / ".credentials.json").unlink(missing_ok=True)
    elif rid == "grok":
        vault.delete(V_XAI_KEY)
    else:
        raise ValueError("nothing to sign out of")
    return set_state(rid, signed_in_at=None, signed_in_via=None)


def delete(rid: str) -> None:
    """Remove the agent's binary (Claude Code; Codex is shared with the HyperC robot and stays), its config dir and its stored credentials."""
    if rid == "hyperc" or not get(rid):
        raise ValueError("this agent cannot be deleted")
    if runs_using(rid):
        raise NotReady("a robot run is using it right now — stop the run first")
    if rid == "codex":
        logout("codex")
    elif rid == "claude":
        vault.delete(V_CLAUDE_TOKEN)
        vault.delete(V_ANTHROPIC_KEY)
    elif rid == "grok":
        vault.delete(V_XAI_KEY)
    _rmtree(home(rid))
    _versions.clear()
    _login_status.pop(rid, None)
    clear_state(rid)



PKG_ROOT = pathlib.Path(__file__).resolve().parent.parent
HELP = {
    ("codex", "login"): "Codex prints a web address and a one-time code. Open the address on any device, sign in to "
                        "your ChatGPT/OpenAI account and enter the code there. This window finishes by itself. "
                        "(If OpenAI says device sign-in is off, enable “device code” sign-in in your ChatGPT "
                        "security settings, or use “Sign in with an API key”.)",
    ("claude", "login"): "Claude Code prints a sign-in address. Open it, approve access with your Claude account, copy "
                         "the code the page shows, paste it into the box below the terminal and press Send. The "
                         "long-lived token Claude Code then prints is stored in the vault — it never reaches this window.",
    ("grok", "login"): "Paste your xAI API key (from console.x.ai → API keys) at the prompt and press Enter. It is not "
                       "shown while you type; it is checked with xAI and stored in the vault.",
    ("claude", "install"): "Installing Claude Code into this app's own folder with Anthropic's official installer "
                           "(nothing changes in your home folder). This takes a minute.",
    ("claude", "interactive"): "A regular Claude Code session with the robots' settings. Type /login to sign in another "
                               "way; close this window when you are done.",
    "test": "A tiny prompt (“Reply with exactly: OK”) in an empty temporary folder, with a 90-second limit. It runs on "
            "your own plan or key (a fraction of a cent).",
    ("codex", "status"): "Codex's own sign-in status.",
}


def help_text(rid: str, purpose: str) -> str:
    return HELP.get((rid, purpose)) or HELP.get(purpose) or ""


def _term_env(rid: str, extra: dict | None = None) -> dict[str, str]:
    keep = ("USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
            "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
            "HCB_HOME", "HCB_WORKDIR", "HCB_EDITION", "HCB_WORKSPACE", "HCB_XAI_URL", "HCB_ANTHROPIC_URL",
            "HCB_GATEWAY_STATE", "HCB_CLAUDE_INSTALLER_URL")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    path = os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin"
    env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": env.get("LANG") or "C.UTF-8",
                "PATH": f"{pathlib.Path(sys.executable).parent}{os.pathsep}{path}",
                "HCB_HOME": str(config.HOME), "HCB_WORKDIR": str(config.WORKDIR), "PYTHONPATH": str(PKG_ROOT),
                "PYTHONUNBUFFERED": "1", "DISABLE_AUTOUPDATER": "1"})
    if rid == "claude":
        env.update({"HOME": str(_private_dir(CLAUDE_HOME)), "CLAUDE_CONFIG_DIR": str(_private_dir(CLAUDE_CONFIG))})
    else:
        env.update({"HOME": str(_private_dir(home(rid) / "home")), "CODEX_HOME": str(_private_dir(home(rid)))})
    env.update(extra or {})
    return env


def terminal_command(rid: str, purpose: str):
    """The one command a terminal of this runtime and purpose may run, with its environment and what happens when it ends."""
    from . import terminal
    rt = get(rid)
    if not rt or rid == "hyperc" or purpose not in PURPOSES or purpose == "login-api-key":
        raise ValueError(f"no terminal for {rid} / {purpose}")
    _private_dir(AGENTS_DIR)
    title = f"{rt.name} — " + {"install": "install", "login": "sign in", "status": "sign-in status",
                               "logout": "sign out", "interactive": "interactive session", "test": "test"}[purpose]
    cwd = str(AGENTS_DIR)
    on_exit = None
    on_secret = None
    lifetime = terminal.LIFETIME_S
    extra: dict[str, str] = {}
    if rt.family == "codex":
        if not _codex_present():
            raise NotReady(_ready_codex()[1])
        codex = codex_binary()
        if purpose in ("login", "test", "status", "logout") and not (home(rid) / "config.toml").exists():
            install_instant(rid)
        if rid == "grok" and purpose == "login":
            argv = [sys.executable, "-m", "bizbuilder.agent_login", "xai"]
            on_exit = _grok_login_done
        elif rid == "codex" and purpose == "login":
            argv = [codex, "login", "--device-auth"]
            on_exit = _codex_login_done
        elif rid == "codex" and purpose == "status":
            argv = [codex, "login", "status"]
        elif rid == "codex" and purpose == "logout":
            argv = [codex, "logout"]
            on_exit = lambda s: set_state("codex", signed_in_at=None, signed_in_via=None)
        elif purpose == "test":
            if rid == "grok":
                key = vault.secret(V_XAI_KEY)
                if not key:
                    raise NotReady(_ready_grok()[1])
                extra["XAI_API_KEY"] = key
            cwd = tempfile.mkdtemp(prefix="hcb-agent-test-")
            argv = [codex, "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "-C", cwd,
                    TEST_PROMPT]
            on_exit = _test_done(rid, cwd)
            lifetime = TEST_SECONDS
        else:
            raise ValueError(f"no terminal for {rid} / {purpose}")
    else:
        binary = claude_binary()
        if purpose == "install":
            version = str(setting("claude_version") or "stable")
            if not VERSION_RE.match(version):
                version = "stable"
            argv = [sys.executable, "-m", "bizbuilder.agent_login", "install-claude", version]
            on_exit = lambda s: after_claude_install(s.exit_code == 0, s)
        else:
            if not binary:
                raise NotReady(_ready_claude()[1])
            if purpose == "login":
                argv = [binary, "setup-token"]
                on_secret = store_claude_token
                on_exit = _claude_login_done
            elif purpose == "interactive":
                argv = [binary, "--model", str(setting("claude_model") or "opus")]
                cwd = str(config.WORKDIR)
                cred = claude_credential()
                if cred and cred[0] != "login":
                    extra[cred[0]] = cred[1]
                on_exit = _claude_interactive_done
            elif purpose == "test":
                cred = claude_credential()
                if not cred:
                    raise NotReady(_ready_claude()[1])
                if cred[0] != "login":
                    extra[cred[0]] = cred[1]
                cwd = tempfile.mkdtemp(prefix="hcb-agent-test-")
                argv = [binary, "-p", TEST_PROMPT, "--model", str(setting("claude_model") or "opus")]
                on_exit = _test_done(rid, cwd)
                lifetime = TEST_SECONDS
            elif purpose == "status":
                argv = [binary, "--version"]
            else:
                raise ValueError(f"no terminal for {rid} / {purpose}")
    return terminal.Command(argv=argv, env=_term_env(rid, extra), cwd=cwd, runtime=rid, purpose=purpose, title=title,
                            help=help_text(rid, purpose), lifetime_s=lifetime, on_exit=on_exit, on_secret=on_secret)


def _codex_login_done(s) -> None:
    _login_status.pop("codex", None)
    if codex_signed_in("codex"):
        set_state("codex", signed_in_at=time.time(), signed_in_via="chatgpt")
        s.result = {"ok": True, "message": "Signed in — Codex keeps the sign-in in its own folder for the robots."}
    else:
        s.result = {"ok": False, "message": "Not signed in — Codex ended without a sign-in."}


def _grok_login_done(s) -> None:
    if s.exit_code == 0 and vault.secret(V_XAI_KEY):
        set_state("grok", signed_in_at=time.time(), signed_in_via="api_key")
        s.result = {"ok": True, "message": "The xAI key is stored in the vault."}
    else:
        s.result = {"ok": False, "message": "No key was stored."}


def _claude_login_done(s) -> None:
    if s.captured:
        s.result = {"ok": True, "message": "Signed in — Claude's long-lived token is stored in the vault (never shown here)."}
    elif vault.secret(V_CLAUDE_TOKEN) and s.exit_code == 0:
        s.result = {"ok": True, "message": "Claude Code finished; the token stored earlier is kept."}
    else:
        s.result = {"ok": False, "message": "Not signed in — no token was captured. Try again, or use an API key."}


def _claude_interactive_done(s) -> None:
    creds = CLAUDE_CONFIG / ".credentials.json"
    if creds.exists() and creds.stat().st_mtime >= s.created - 1:
        set_state("claude", signed_in_at=time.time(), signed_in_via="login")
        s.result = {"ok": True, "message": "Signed in — robots on Claude Code use this Claude account from their next run."}
    events.state(None, "agents")


def _test_done(rid: str, folder: str) -> Callable:
    def done(s) -> None:
        tail = [l.strip().strip('."*`') for l in s.visible_tail(40).splitlines()]
        said_ok = any(l == "OK" for l in tail)
        ok = s.exit_code == 0 and said_ok
        lines = [l for l in tail if l and TEST_PROMPT not in l]
        detail = "the agent answered OK" if ok else ((lines[-1] if lines else "") or f"exit {s.exit_code}")[:200]
        set_state(rid, test={"ok": ok, "at": time.time(), "detail": detail})
        s.result = {"ok": ok, "message": "Test passed — the agent answered OK." if ok else f"Test failed: {detail}"}
        if pathlib.Path(folder).name.startswith("hcb-agent-test-"):
            shutil.rmtree(folder, ignore_errors=True)
    return done
