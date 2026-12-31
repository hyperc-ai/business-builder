"""The execution robot: one agent CLI subprocess per run."""
from __future__ import annotations

import glob
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from typing import Any

from . import account, config, db, events, llm, ram_cgroup, robot_models, runtimes
from . import workflow_schema
from .vault import scrub as _scrub

BOT_ROLE = "bot_codex"
CHAT_ROLE = "biz_chat"
PRIVATE_ROLES = (BOT_ROLE, CHAT_ROLE)
PRIVATE_EVENTS: dict[str, Any] = {}
_events_module = events


class _RunEvents:
    """This module's `events`: the events module itself, except that emit() hands a PRIVATE_EVENTS run's events to its sink."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_events_module, name)

    def emit(self, kind: str, text: str = "", *, run_id: str | None = None, business_id: str | None = None,
             data: Any = None) -> int:
        sink = PRIVATE_EVENTS.get(run_id) if run_id else None
        if sink is None and run_id and not business_id and _bot_run(run_id):
            return 0
        if sink is None:
            return _events_module.emit(kind, text, run_id=run_id, business_id=business_id, data=data)
        try:
            sink(kind, text, run_id=run_id, data=data)
        except Exception:
            pass
        return 0


def _bot_run(run_id: str) -> bool:
    try:
        r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
    except Exception:
        return False
    return bool(r) and r.get("role") in PRIVATE_ROLES


events = _RunEvents()


def scrub_text(text: str) -> str:
    s = _scrub(text)
    try:
        from .sizing import mask_cart_links
        return mask_cart_links(s)
    except Exception:
        return s

_procs: dict[str, subprocess.Popen] = {}
BENIGN_STDERR = ("could not create PATH aliases", "Reading additional input from stdin")
_lock = threading.Lock()
VENV_BIN = pathlib.Path(sys.executable).parent
RIPGREPRC = pathlib.Path(__file__).resolve().parent / "data" / "ripgreprc"
ROBOT_BASH_ENV = pathlib.Path(__file__).resolve().parent / "data" / "robot-bash-env.sh"


def codex_bin() -> str:
    for cand in (config.CODEX_BIN, str(VENV_BIN / "codex"), os.path.expanduser("~/.local/bin/codex"),
                 "/usr/local/bin/codex"):
        if cand and (os.path.sep not in cand and shutil.which(cand) or os.path.exists(cand)):
            return shutil.which(cand) or cand
    return config.CODEX_BIN


CATALOG_SRC = robot_models.BUNDLED_CATALOG
EFFORTS = ("low", "high", "max")
CONTEXT_WINDOW = 1_000_000
CONTEXT_USABLE = 900_000
COMPACTION_NOTICE = "Long threads and multiple compactions"
DEVELOPER_INSTRUCTIONS = (
    "Keep working until the task is fully done. Never end your turn with a statement of what you will do next; "
    "do it now with a tool call. Only stop to report final results or when you need the member to decide "
    "something (then use `hcb ask` / `hcb blocked`).")
WAIT_POLL_MS = 300_000
AGENTS_LOADED_RULE = ("The AGENTS.md of your folder is already in this conversation (Codex loads it, and loads it "
                      "again when it changes): never read it again with cat, sed or head.")
WAIT_RULE = ("A command still running after its first wait (the tool says `Process running with session ID N`): wait "
             f"for it with write_stdin, session_id N, chars \"\" and yield_time_ms {WAIT_POLL_MS}. That returns the "
             "moment the command ends, so never poll a running command more often.")


def codex_instructions(*, agents_md: bool = True) -> str:
    return " ".join([DEVELOPER_INSTRUCTIONS, *([AGENTS_LOADED_RULE] if agents_md else []), WAIT_RULE])


def _toml(v: str) -> str:
    return json.dumps(v)


def toml_table(d: dict[str, str]) -> str:
    return "{ " + ", ".join(f"{_toml(k)} = {_toml(v)}" for k, v in d.items()) + " }"


def catalog_slugs() -> set[str]:
    """The robot models Codex's catalogue in CODEX_HOME holds (robot_models.write_codex_catalog writes it at every start of a HyperC robot; the bundled file until then)."""
    return set(robot_models.slugs_in())


def exec_model() -> str:
    return robot_models.install_model()


def config_effort(model: str | None = None) -> str:
    return robot_models.effort_for(model or exec_model()) or "high"


def _write_atomic(path: pathlib.Path, text: str) -> None:
    """Replace a file in one step: a Codex starting at this moment reads the old file or the new one, never a half-written one (two runs on one CODEX_HOME may start in the same second)."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def write_codex_config(runtime: str = "hyperc", lines: list[str] | None = None) -> pathlib.Path:
    """<the runtime's CODEX_HOME>/config.toml (CODEX_CONFIGS builds its lines, unless the caller built them)."""
    lines = CODEX_CONFIGS[runtime]() if lines is None else lines
    home = runtimes.home(runtime)
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    _write_atomic(path, "\n".join(lines))
    return path


def compact_tokens() -> int:
    """Where Codex compacts the HyperC robot's conversation: the member's `compact_tokens`, clamped to the usable window as Codex clamps it."""
    return min(int(db.get_setting("compact_tokens", 300_000) or 300_000), CONTEXT_USABLE)


PROJECT_DOC_MAX_BYTES = 131_072


def _hyperc_config() -> list[str]:
    """The HyperC robot on the active provider (hub proxy or the member's own DeepSeek key)."""
    prov = account.llm_provider()
    base, _ = llm.endpoint()
    catalog = config.CODEX_HOME / robot_models.CATALOG_NAME
    robot_models.write_codex_catalog(catalog)
    model = exec_model()
    effort = config_effort(model)
    compact = min(compact_tokens(), robot_models.usable_window(model))
    headers = {"User-Agent": config.USER_AGENT, **robot_models.hub_headers("agent")}
    lines = [
        f"model = {_toml(model)}",
        'model_provider = "hcb"',
        f"model_catalog_json = {_toml(str(catalog))}",
        f"model_auto_compact_token_limit = {compact}",
        f"model_reasoning_effort = {_toml(effort)}",
        'web_search = "disabled"',
        f"developer_instructions = {_toml(codex_instructions())}",
        f"project_doc_max_bytes = {PROJECT_DOC_MAX_BYTES}",
        'approval_policy = "never"',
        'sandbox_mode = "danger-full-access"',
        "show_raw_agent_reasoning = true",
        "check_for_update_on_startup = false",
        "",
        "[model_providers.hcb]",
        f"name = {_toml('HyperC DeepSeek proxy' if prov == 'hub' else 'DeepSeek (own key)')}",
        f"base_url = {_toml(base)}",
        'env_key = "HCB_LLM_API_KEY"',
        'wire_api = "responses"',
        "http_headers = " + toml_table(headers),
        "request_max_retries = 4",
        "stream_max_retries = 5",
        "stream_idle_timeout_ms = 600000",
        "",
        "[shell_environment_policy]",
        'inherit = "all"',
        'set = { HCB_LLM_API_KEY = "" }',
        "",
    ]
    return lines


def _codex_config() -> list[str]:
    """OpenAI Codex on the member's own ChatGPT/OpenAI sign-in: OpenAI's own provider (no custom one), the account's default model unless `codex_model` names one."""
    model = (runtimes.setting("codex_model") or "").strip()
    return ([f"model = {_toml(model)}"] if model else []) + [
        f"developer_instructions = {_toml(codex_instructions())}",
        f"project_doc_max_bytes = {PROJECT_DOC_MAX_BYTES}",
        'approval_policy = "never"',
        'sandbox_mode = "danger-full-access"',
        "check_for_update_on_startup = false",
        'cli_auth_credentials_store = "file"',
        "",
        "[shell_environment_policy]",
        'inherit = "all"',
        'set = { HCB_LLM_API_KEY = "", OPENAI_API_KEY = "" }',
        "",
    ]


def _grok_config() -> list[str]:
    """Grok through xAI's OpenAI-compatible Responses API, the key in XAI_API_KEY (blanked for the robot's shell)."""
    model = db.get_setting("grok_model", "grok-4") or "grok-4"
    return [
        f"model = {_toml(model)}",
        'model_provider = "xai"',
        'web_search = "disabled"',
        f"developer_instructions = {_toml(codex_instructions())}",
        f"project_doc_max_bytes = {PROJECT_DOC_MAX_BYTES}",
        'approval_policy = "never"',
        'sandbox_mode = "danger-full-access"',
        "show_raw_agent_reasoning = true",
        "check_for_update_on_startup = false",
        "",
        "[model_providers.xai]",
        'name = "xAI"',
        f"base_url = {_toml(runtimes.XAI_URL)}",
        'env_key = "XAI_API_KEY"',
        'wire_api = "responses"',
        "request_max_retries = 4",
        "stream_max_retries = 5",
        "",
        "[shell_environment_policy]",
        'inherit = "all"',
        'set = { XAI_API_KEY = "", HCB_LLM_API_KEY = "" }',
        "",
    ]


def _senior_openai_config() -> list[str]:
    """The senior robot on an OpenAI model through HyperC's hub (senior.py builds it: one fix's model and cap; without a fix, the member's current choice)."""
    from . import senior
    return senior.codex_lines()


CODEX_CONFIGS = {"hyperc": _hyperc_config, "codex": _codex_config, "grok": _grok_config,
                 "senior_openai": _senior_openai_config}


def running() -> list[str]:
    with _lock:
        return [rid for rid, p in _procs.items() if p.poll() is None]


def tracked() -> set[str]:
    """Runs this app still owns: their reader has not finished yet — also while their process has already exited and `_finish` is about to record how the run ended."""
    with _lock:
        return set(_procs)


def is_running(run_id: str) -> bool:
    with _lock:
        p = _procs.get(run_id)
    return bool(p and p.poll() is None)


def claim(sql: str, args: tuple | list = ()) -> bool:
    """One conditional UPDATE; True when it changed a row — i.e. this caller won the transition."""
    with db._write_lock:
        conn = db.connect()
        cur = conn.execute(sql, tuple(args))
        conn.commit()
        return cur.rowcount > 0


def claim_run(run_id: str, frm: tuple[str, ...], to: str, *, meta: dict | None = None, **fields: Any) -> bool:
    """The one way a run changes status: `UPDATE runs SET status=<to>, … WHERE id=? AND status IN (<frm>)`."""
    with db._write_lock:
        if meta is not None:
            row = db.q1("SELECT meta FROM runs WHERE id=?", (run_id,))
            fields["meta"] = db.jdump({**(db.jload((row or {}).get("meta"), {}) or {}), **meta})
        sets = ", ".join(f"{k}=?" for k in ("status", *fields))
        seen = db.journal_peek("runs", run_id)
        won = claim(f"UPDATE runs SET {sets} WHERE id=? AND status IN ({','.join('?' * len(frm))})",
                    (to, *fields.values(), run_id, *frm))
    if won:
        db.journal_moved(seen, to, fields)
    return won


GONE = "deleted"
ORPHAN_WORDS = "robot run “{title}” of a deleted business was stopped before it started (run {run})"


def business_gone(business_id: str | None) -> bool:
    """`business_id` names a business that is no longer in the app (deleted)."""
    return bool(business_id) and db.q1("SELECT 1 AS one FROM businesses WHERE id=?", (business_id,)) is None


def new_run(business_id: str | None, *, kind: str, title: str, prompt: str, role: str = "",
            stage: str = "", thread_id: str | None = None, parent_run: str | None = None,
            meta: dict | None = None, runtime: str = "") -> str:
    """Queue a run."""
    rid = db.new_id("run")
    db.insert("runs", {"id": rid, "business_id": business_id, "kind": kind, "role": role, "title": title,
                       "status": "queued", "stage": stage, "thread_id": thread_id, "parent_run": parent_run,
                       "prompt": prompt, "created_at": db.now(), "meta": db.jdump(meta or {}), "runtime": runtime})
    if business_gone(business_id):
        claim_run(rid, ("queued",), "stopped", ended_at=db.now(), error=GONE)
    events.state(business_id, "runs")
    return rid


def stop_orphans() -> int:
    rows = db.q("SELECT id, title FROM runs WHERE status='queued' AND business_id IS NOT NULL AND business_id!='' "
                "AND NOT EXISTS (SELECT 1 FROM businesses WHERE businesses.id=runs.business_id)")
    n = 0
    for r in rows:
        if _stop(r["id"], GONE)[0]:
            n += 1
            events.emit("system", ORPHAN_WORDS.format(title=r["title"], run=r["id"]), run_id=r["id"])
    return n


FRESH_PREFIX = ("You start a fresh conversation (the previous one ran on another agent): read memory/MEMORY.md and "
                "research/ first, then continue.\n\n")
FRESH_MODEL_PREFIX = ("You start a fresh conversation (the previous one ran on another robot model): read "
                      "memory/MEMORY.md and research/ first, then continue.\n\n")
FRESH_PREFIXES = (FRESH_PREFIX, "You start a fresh conversation (the previous one ran on another agent): read "
                                "AGENTS.md, memory/MEMORY.md and research/ first, then continue.\n\n")


ASKED_NOW = "The previous conversation worked on that. What you are asked now:"


def with_task(run: dict) -> str:
    from . import orchestrator, ugs_reask
    own = run["prompt"] or ""
    title = run.get("title") or ""
    given = (orchestrator.STEER_TITLE, orchestrator.AGENT_STEER_TITLE, ugs_reask.RUN_TITLE, ugs_reask.CHOSEN_TITLE)
    steps = (*orchestrator.STEP_TITLES, *given)
    if not run.get("thread_id") or not run.get("business_id") or not (" · " in title or title in steps):
        return own
    rows = db.q("SELECT title, prompt FROM runs WHERE business_id=? AND thread_id=? AND id!=? AND created_at<=? AND "
                "COALESCE(prompt,'')!='' ORDER BY created_at DESC LIMIT 200",
                (run["business_id"], run["thread_id"], run["id"], run.get("created_at") or time.time()))
    if not rows:
        return own
    at = next((i for i, r in enumerate(rows) if " · " not in (r["title"] or "") and r["title"] not in steps), len(rows) - 1)
    said = [_task_of(r["prompt"]) for r in reversed(rows[:at]) if r["title"] in given][-3:]
    task = "\n\n".join(dict.fromkeys(x for x in (_task_of(rows[at]["prompt"]), *said) if x and x not in own))
    return f"{task}\n\n{ASKED_NOW}\n\n{own}" if task else own


def _task_of(prompt: str) -> str:
    """A run's prompt without what the app put before and after it."""
    from . import orchestrator
    while head := next((h for h in (*FRESH_PREFIXES, FRESH_MODEL_PREFIX) if prompt.startswith(h)), None):
        prompt = prompt[len(head):]
    return orchestrator.without_run_blocks(orchestrator._without_handoff_prompt(prompt)).strip()


def start(run_id: str) -> None:
    """Start a queued run on its runtime: the pinned one, else the business's (recorded on the run)."""
    if SHUTTING_DOWN.is_set():
        return
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        raise KeyError(run_id)
    if business_gone(run["business_id"]):
        _stop(run_id, GONE)
        return
    from . import safety
    if safety.run_limit(run):
        return
    if _held_for_run(run):
        return
    from . import data_clean
    if data_clean.unneeded(run):
        return
    from . import business_repair, review_queue, senior
    if business_repair.wait(run):
        return
    if run.get("role") in business_repair.ROLES:
        try:
            run = business_repair.claim(run)
        except Exception as exc:
            events.emit("error", f"preparing repair failed: {type(exc).__name__}", run_id=run_id,
                        business_id=run["business_id"])
            return
        if not run:
            return
    elif senior.auto_outcome_review(run):
        try:
            refreshed = review_queue.claim(run)
        except Exception as exc:
            events.emit("error", f"preparing senior review failed: {type(exc).__name__}",
                        business_id=run["business_id"], run_id=run_id)
            return
        if not refreshed:
            return
        run = refreshed
    elif not claim_run(run_id, ("queued",), "running", started_at=db.now()):
        return
    try:
        business_repair.observe_main(run)
        _start({**run, "status": "running"})
    except Exception as e:
        msg = f"The robot could not start: {type(e).__name__}: {e}"[:600]
        if run_id in tracked():
            events.emit("error", msg, run_id=run_id, business_id=run["business_id"])
        else:
            cur = db.q1("SELECT runtime FROM runs WHERE id=?", (run_id,)) or {}
            _not_ready(run, cur.get("runtime") or "hyperc", msg)


def _held_for_run(run: dict) -> bool:
    from . import flags
    if not run.get("business_id") or not ((run["kind"] == "main" and run.get("stage") in flags.RUN_STAGES)
                                          or run.get("role") == "diagnosis"):
        return False
    b = db.business(run["business_id"])
    if not b or b["status"] == "archived" or flags.run_on(b):
        return False
    if claim_run(run["id"], ("queued",), "stopped", error="RUN is off — held until the member switches it on",
                 ended_at=db.now()):
        _release_notes(run["id"])
        meta = db.jload(run.get("meta"), {}) or {}
        replay = run["kind"] == "main" and not meta.get("senior")
        flags.hold(b, f"“{run['title']}”", run={"prompt": run["prompt"], "title": run["title"],
                                                "resume": bool(run.get("thread_id")), "member": bool(meta.get("member"))}
                   if replay else None)
        events.emit("supervisor", f"“{run['title']}” was not started — RUN is off", business_id=b["id"],
                    run_id=run["id"])
        events.state(b["id"], "runs")
    return True


def _start(run: dict) -> None:
    run_id = run["id"]
    b = db.business(run["business_id"]) if run["business_id"] else None
    folder = b["folder"] if b else str(config.WORKDIR)
    rid = run.get("runtime") or runtimes.effective(b)
    db.update("runs", "id", run_id, {"runtime": rid})
    rt = runtimes.get(rid)
    if rt is None:
        _not_ready(run, rid, f"Unknown agent “{rid}” — choose the robots' agent in Settings → Agents.")
        return
    ok, why = rt.ready()
    if not ok:
        _not_ready(run, rid, why)
        return
    if not b and run.get("role") == BOT_ROLE:
        from .bot import codex as bot_codex
        own = bot_codex.run_folder(run)
        if not own:
            _not_ready(run, rid, f"The robot could not start: {bot_codex.FOLDER_REFUSED}")
            return
        folder = own
    elif not b and run.get("role") == CHAT_ROLE:
        from . import bizchat_harness
        own = bizchat_harness.run_folder(run)
        if not own:
            _not_ready(run, rid, f"The robot could not start: {bizchat_harness.WORDS['no_folder']}")
            return
        folder = own
    elif not b:
        from . import ugs_builder
        own = ugs_builder.run_folder(run)
        if own is False:
            _not_ready(run, rid, f"The robot could not start: {ugs_builder.WORDS['folder']}")
            return
        if own:
            folder = own
    from . import registration_records
    registering = registration_records.is_role(run.get("role"))
    if registering:
        from . import registration_run
        own = registration_run.run_folder(run)
        if not own:
            _not_ready(run, rid, registration_run.WORDS["wait_over"])
            return
        folder, run = own, registration_run.prepare(run)
    if b and run["kind"] == "main":
        from . import senior
        run = senior.before_start(run, b)
    launch = None
    if rid == "hyperc":
        launch = _prepare_run(rt, run)
        if not launch:
            return
        run["meta"] = db.q1("SELECT meta FROM runs WHERE id=?", (run_id,))["meta"]
    model = launch.model if launch else None
    last = runtimes.thread_record(run["thread_id"], exclude_run=run_id)
    owner = (last["runtime"] or "hyperc") if last else None
    owner_model = last and last["model"]
    switched = False
    if launch and run["thread_id"]:
        from . import dsh_events
        if launch.family == "dsh":
            switched = not (last and last["harness"] == "dsh" and last["business_id"] == run["business_id"]
                            and run["business_id"] and dsh_events.valid_session(run["thread_id"]))
        else:
            switched = (last and last["harness"] == "dsh") or dsh_events.valid_session(run["thread_id"])
    if (owner and owner != rid) or switched:
        prompt = FRESH_PREFIX + with_task(run)
        db.update("runs", "id", run_id, {"thread_id": None, "prompt": prompt})
        run = {**run, "thread_id": None, "prompt": prompt}
        prev = runtimes.get(owner)
        if switched:
            name = "DSH" if launch.family == "dsh" else "Codex"
            reason = f"this run starts a fresh {name} conversation and continues from the business files"
        else:
            reason = (f"this run uses {rt.name}; the previous conversation was on "
                      f"{prev.name if prev else owner}, so it starts a fresh one")
        events.emit("system", reason, run_id=run_id, business_id=run["business_id"])
    elif owner and model and owner_model and owner_model != model:
        prompt = FRESH_MODEL_PREFIX + with_task(run)
        db.update("runs", "id", run_id, {"thread_id": None, "prompt": prompt})
        run = {**run, "thread_id": None, "prompt": prompt}
        events.emit("system", f"this run uses the robot model {robot_models.label(model)}; the previous conversation "
                              f"ran on {robot_models.label(owner_model)}, so it starts a fresh one", run_id=run_id,
                    business_id=run["business_id"])
    if b and not registering:
        from . import businesses
        b = db.business(b["id"]) or b
        businesses.refresh_agent_files(b)
        from . import answer_router, archive, attempts, hyperc_answers, menus, ram, safety, senior, watch
        from . import tier, weekplan
        from . import item_investigations
        from . import business_change
        steps = (safety.attach_authorization, tier.attach, ram.attach) if item_investigations.is_run(run) else \
            (safety.attach_authorization,) if run.get("role") == senior.REVIEW_ROLE else \
            (hyperc_answers.attach, attempts.attach, archive.attach, watch.attach, answer_router.attach,
             business_change.attach, weekplan.attach,
             menus.attach, safety.attach_authorization, tier.attach, ram.attach)
        for attach in steps:
            try:
                run = attach(run, b)
            except Exception as e:
                events.emit("error", f"adding context to the run failed: {e}", run_id=run_id,
                            business_id=run["business_id"])
    if launch is None:
        launch = _prepare_run(rt, run)
        if not launch:
            return
    if launch.family == "dsh":
        from . import dsh_runner
        dsh_runner.launch(run, launch, folder)
    elif launch.family == "claude":
        from . import claude_runner
        claude_runner.launch(run, launch, folder)
    else:
        _launch_codex(run, launch, folder)


def _prepare_run(rt: runtimes.Runtime, run: dict) -> runtimes.Launch | None:
    try:
        return rt.prepare(run)
    except runtimes.ModelNotReady as e:
        _not_ready(run, rt.id, str(e), model=e.model or "")
    except runtimes.NotReady as e:
        _not_ready(run, rt.id, str(e))
    return None


ROBOT_DROP_ENV = frozenset({"HCB_BROWSER_LINK_CDP", "HCB_BROWSER_LINK_RELAY"})


def run_env(run: dict, launch: runtimes.Launch) -> dict[str, str]:
    from . import connections, ram, registration_records
    env = {k: v for k, v in os.environ.items()
           if k not in launch.drop_env and not k.startswith(launch.drop_prefixes) and k not in ROBOT_DROP_ENV}
    env.update(ram.scratch_env(run.get("business_id")))
    env.update({
        "HCB_HOME": str(config.HOME),
        "HCB_URL": f"http://127.0.0.1:{config.PORT}",
        "HCB_BUSINESS": run["business_id"] or "",
        "HCB_RUN": run["id"],
        "HCB_PYTHON": sys.executable,
        "PATH": f"{VENV_BIN}{os.pathsep}{env.get('PATH', '')}",
        "PYTHONUNBUFFERED": "1",
    })
    env.pop("HCB_CONNECTIONS", None)
    if connections.offered():
        env["HCB_CONNECTIONS"] = "on"
    if RIPGREPRC.is_file():
        env["RIPGREP_CONFIG_PATH"] = str(RIPGREPRC)
    if launch.family in ("dsh", "codex") and not env.get("BASH_ENV") and ROBOT_BASH_ENV.is_file():
        env["BASH_ENV"] = str(ROBOT_BASH_ENV)
    env.update(launch.env)
    if run.get("role") == BOT_ROLE:
        from .bot import codex as bot_codex
        return bot_codex.jail_env(run, launch, env)
    if run.get("role") == CHAT_ROLE:
        from . import bizchat_harness
        return bizchat_harness.jail_env(run, launch, env)
    if run.get("role") == "ugs_builder":
        from . import ugs_builder
        env = ugs_builder.builder_env(run, env, family=launch.family)
    if registration_records.is_role(run.get("role")):
        from . import registration_run, ugs_builder
        env = ugs_builder.builder_env(run, registration_run.jail_env(run, launch, env), family=launch.family,
                                      space=registration_run.space(run))
    return env


def _launch_codex(run: dict, launch: runtimes.Launch, folder: str) -> None:
    run_id = run["id"]
    if run["thread_id"]:
        jailed = jail_writable(run, launch.home)
        hits = _rollouts(launch.home, run["thread_id"], jailed=jailed)
        if hits:
            parts, _mt, size = max(hits, key=lambda h: h[1])
            base = _last_usage(launch.home, parts, size, jailed=jailed)
            with db._write_lock:
                db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
                     "'$.rollout_start', ?, '$.rollout_base', json(?)) WHERE id=?",
                     (size, json.dumps(base), run_id))
    sandbox = ("-s", launch.sandbox) if launch.sandbox else ("--dangerously-bypass-approvals-and-sandbox",)
    cmd = [launch.binary, "exec", *launch.args, "--json", "--skip-git-repo-check", *sandbox, "-C", folder]
    if run["thread_id"]:
        cmd += ["resume", run["thread_id"], run["prompt"]]
    else:
        cmd += [run["prompt"]]
    started = spawn(run, launch, cmd, folder)
    if started:
        proc, errfh, log_path = started
        threading.Thread(target=_pump, args=(run_id, proc, errfh, log_path, launch.home), daemon=True,
                         name=f"pump-{run_id}").start()


def jail_writable(run: dict, home: pathlib.Path | None) -> bool:
    from . import registration_records
    role = (run or {}).get("role")
    if role in PRIVATE_ROLES:
        return True
    if (role == "ugs_builder" or registration_records.is_role(role)) and home is not None:
        try:
            from . import registration_run, ugs_builder
            own = (config.HOME / (ugs_builder.AGENT_HOMES if role == "ugs_builder" else registration_run.ROOT)).resolve()
            h = pathlib.Path(home).resolve()
            return h == own or own in h.parents
        except (OSError, ValueError, ImportError):
            return True
    return False


def spawn(run: dict, launch: runtimes.Launch, cmd: list[str], folder: str, stdin=subprocess.DEVNULL):
    """Start one run's agent process — stderr to its log, registered for stop/stop_all, announced — the same for every runtime (start() already claimed the run)."""
    from . import registration_records
    run_id = run["id"]
    if SHUTTING_DOWN.is_set():
        claim_run(run_id, ("running",), "queued", started_at=None, runtime=run.get("runtime") or "")
        return None
    log_path = config.LOG_DIR / f"{run_id}.stderr.log"
    popen, own_args = subprocess.Popen, tuple(cmd[1:])
    if run.get("role") == BOT_ROLE:
        from . import ugs
        from .bot import codex as bot_codex
        try:
            cmd = bot_codex.jail_cmd(run, launch, cmd, folder)
        except bot_codex.JailRefused as e:
            _not_ready(run, launch.runtime, str(e))
            return None
        popen = ugs.jail_popen
    elif run.get("role") == CHAT_ROLE:
        from . import bizchat_harness, ugs
        try:
            cmd = bizchat_harness.jail_cmd(run, launch, cmd, folder)
        except bizchat_harness.JailRefused as e:
            _not_ready(run, launch.runtime, str(e))
            return None
        popen = ugs.jail_popen
    elif run.get("role") == "ugs_builder":
        from . import ugs, ugs_builder
        try:
            cmd = ugs_builder.jail_cmd(run, launch, cmd, folder)
        except ugs_builder.JailRefused as e:
            _not_ready(run, launch.runtime, str(e))
            return None
        popen = ugs.jail_popen
    elif registration_records.is_role(run.get("role")):
        from . import registration_run, ugs, ugs_builder
        try:
            cmd = ugs_builder.jail_cmd(run, launch, cmd, folder, space=registration_run.space(run))
        except ugs_builder.JailRefused as e:
            _not_ready(run, launch.runtime, str(e))
            return None
        popen = ugs.jail_popen
    errfh = None
    try:
        errfh = open(log_path, "ab")
        proc = popen(ram_cgroup.robots_wrap(cmd), cwd=folder, env=run_env(run, launch), stdin=stdin,
                     stdout=subprocess.PIPE, stderr=errfh, start_new_session=True)
    except OSError as e:
        if errfh:
            errfh.close()
        _not_ready(run, launch.runtime, f"Cannot start the robot ({launch.label}): {e}")
        return None
    with _lock:
        mine = (db.q1("SELECT status FROM runs WHERE id=?", (run_id,)) or {}).get("status") == "running"
        if mine:
            _procs[run_id] = proc
            proc.agent_args = own_args
    if not mine:
        _terminate(proc)
        errfh.close()
        events.emit("system", "■ robot stopped before it started", run_id=run_id, business_id=run["business_id"])
        events.state(run["business_id"], "runs")
        _release_notes(run_id)
        _notify_supervisor(run_id)
        return None
    db.update("runs", "id", run_id, {"pid": proc.pid, "started_at": db.now(), "last_event_at": db.now(),
                                     "model": launch.model})
    events.emit("system", f"▶ {run['title']} — robot started ({launch.label})", run_id=run_id,
                business_id=run["business_id"])
    if run["prompt"]:
        events.emit("user" if run["kind"] != "main" else "instruction", scrub_text(run["prompt"]), run_id=run_id,
                    business_id=run["business_id"])
    events.state(run["business_id"], "runs")
    return proc, errfh, log_path


def _not_ready(run: dict, rid: str, reason: str, *, model: str | None = None) -> None:
    """The run's agent cannot run: fail it with the reason and have the business wait for the member (a question linking to the Agents page) instead of retrying in a loop."""
    ended = claim_run(run["id"], ("queued", "running"), "failed", error=reason[:4000], ended_at=db.now(),
                      runtime=rid, started_at=None, meta={"model_refused": model} if model is not None else None)
    events.emit("error", reason, run_id=run["id"], business_id=run["business_id"])
    events.state(run["business_id"], "runs")
    if ended:
        _release_notes(run["id"])
    from . import item_investigations, registration_records
    if item_investigations.is_run(run):
        return
    if registration_records.is_role(run.get("role")):
        if ended:
            _notify_supervisor(run["id"])
        return
    if ended and run["business_id"] and model is not None:
        from . import routine_model
        if routine_model.refused(run["id"]):
            return
        robot_models.plan_hold(run["business_id"], model or None, reason)
        return
    if ended and run["business_id"]:
        _agent_blocked(run["business_id"], rid, reason, run)


def _release_notes(run_id: str) -> None:
    from . import answer_router, orchestrator, watch
    watch.release(run_id)
    answer_router.release(run_id)
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,))
    if run and run["kind"] in ("subtask", "publish"):
        orchestrator.replay_kept_answers(run)


def _agent_blocked(bid: str, rid: str, reason: str, run: dict | None = None) -> None:
    from . import agents, orchestrator, senior
    agents.register_hooks()
    if rid in runtimes.SENIOR:
        senior.not_ready(bid, reason, run)
        return
    orchestrator.agent_not_ready(bid, rid, reason)


def _pump(run_id: str, proc: subprocess.Popen, errfh, log_path: pathlib.Path,
          home: pathlib.Path | None = None) -> None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    bid = run.get("business_id")
    state = pump_state(run, home)
    stop_tail = threading.Event()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                try:
                    ev = json.loads(line)
                except ValueError:
                    events.emit("output", scrub_text(line[:2000]), run_id=run_id, business_id=bid)
                    continue
                _handle(run_id, bid, ev, state)
                if state["thread"] and state["tail"] is None:
                    state["tail"] = threading.Thread(target=_tail_reasoning, args=(run_id, bid, state["thread"],
                                                                                   stop_tail, state, home), daemon=True)
                    state["tail"].start()
            except Exception as e:
                event_failed(run_id, bid, state, e)
        proc.wait()
    except Exception as e:
        event_failed(run_id, bid, state, e)
        _terminate(proc)
    finally:
        time.sleep(1.0)
        stop_tail.set()
        state["kick"].set()
        errfh.close()
        try:
            _finish(run_id, bid, proc.returncode, state, log_path)
        finally:
            with _lock:
                _procs.pop(run_id, None)


def pump_state(run: dict, home: pathlib.Path | None = None) -> dict[str, Any]:
    state: dict[str, Any] = {"thread": run.get("thread_id"), "errors": [], "usage": None, "tail": None,
                             "turn_failed": None, "runtime": run.get("runtime"), "kick": threading.Event(),
                             "jailed": jail_writable(run, home)}
    base = (db.jload(run.get("meta"), {}) or {}).get("rollout_base") if run else None
    if isinstance(base, dict):
        state["last_total"] = _tokens(base.get("total"))
        state["turn_base"] = (_tokens(base.get("in")), _tokens(base.get("cached")), _tokens(base.get("out")))
    return state


def event_failed(run_id: str, bid: str | None, st: dict, e: Exception) -> None:
    """One robot event the app could not handle: logged once per kind of error, and the reader goes on — a reader that dies leaves a robot shown as running that nothing ever ends."""
    msg = f"{type(e).__name__}: {e}"[:300]
    seen = st.setdefault("event_errors", {})
    seen[msg] = seen.get(msg, 0) + 1
    if seen[msg] == 1:
        try:
            events.emit("error", f"the app could not record a robot event ({msg}) — the robot keeps running",
                        run_id=run_id, business_id=bid)
        except Exception:
            pass


def _terminate(p: subprocess.Popen) -> bool:
    """End a robot's process group: SIGTERM, up to 5 s, then SIGKILL."""
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    for _ in range(20):
        if p.poll() is not None:
            return True
        time.sleep(0.25)
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    return True


def _handle(run_id: str, bid: str | None, ev: dict, st: dict) -> None:
    t = ev.get("type")
    if t == "thread.started":
        st["thread"] = ev.get("thread_id")
        db.update("runs", "id", run_id, {"thread_id": st["thread"]})
        return
    if t == "turn.completed":
        u = ev.get("usage") or {}
        b = st.get("turn_base") or (0, 0, 0)
        tin, cached, tout = max(0, _tokens(u.get("input_tokens")) - b[0]), \
            max(0, _tokens(u.get("cached_input_tokens")) - b[1]), max(0, _tokens(u.get("output_tokens")) - b[2])
        _drain_tail(st)
        if not st.get("live_usage"):
            st["usage_closed"] = True
            _account(run_id, bid, tin, cached, tout)
        events.emit("usage", f"turn done: {tin:,} in ({cached:,} cached) · {tout:,} out · {spend_text(run_id)}",
                    run_id=run_id, business_id=bid, data=u)
        events.state(bid, "usage")
        return
    if t == "turn.failed":
        err = (ev.get("error") or {}).get("message") or json.dumps(ev)[:500]
        st["turn_failed"] = err
        st["errors"].append(err)
        events.emit("error", f"turn failed: {err}", run_id=run_id, business_id=bid)
        return
    if t == "error":
        msg = ev.get("message") or json.dumps(ev)[:500]
        st["errors"].append(msg)
        events.emit("error", msg, run_id=run_id, business_id=bid)
        return
    if t not in ("item.started", "item.updated", "item.completed"):
        return
    item = ev.get("item") or {}
    it = item.get("type")
    done = t == "item.completed"
    if it == "agent_message" and done:
        events.emit("message", scrub_text(item.get("text") or ""), run_id=run_id, business_id=bid)
    elif it == "reasoning" and done:
        events.emit("reasoning", scrub_text(item.get("text") or ""), run_id=run_id, business_id=bid)
    elif it == "command_execution":
        if t == "item.started":
            events.emit("command", scrub_text(_strip_shell(item.get("command") or "")), run_id=run_id, business_id=bid)
        elif done:
            out = item.get("aggregated_output") or ""
            code = item.get("exit_code")
            events.emit("output", scrub_text(out[-6000:]) if out else f"(no output, exit {code})", run_id=run_id,
                        business_id=bid, data={"exit_code": code,
                                               "command": scrub_text(_strip_shell(item.get("command") or ""))})
    elif it == "file_change" and done:
        ch = item.get("changes") or []
        txt = "\n".join(f"{c.get('kind', '?')}: {c.get('path', '')}" for c in ch) or json.dumps(item)[:400]
        events.emit("file_change", txt, run_id=run_id, business_id=bid)
    elif it == "todo_list":
        items = item.get("items") or []
        txt = "\n".join(("[x] " if i.get("completed") else "[ ] ") + (i.get("text") or "") for i in items)
        events.emit("plan", txt, run_id=run_id, business_id=bid)
    elif it == "mcp_tool_call" and done:
        events.emit("tool", f"{item.get('server')}.{item.get('tool')} → {item.get('status')}", run_id=run_id,
                    business_id=bid)
    elif it == "web_search" and done:
        events.emit("tool", f"web search: {item.get('query')}", run_id=run_id, business_id=bid)
    elif it == "error" and done:
        msg = item.get("message") or ""
        if COMPACTION_NOTICE in msg:
            return
        if "Model metadata" in msg:
            if "runtime" not in st:
                st["runtime"] = (db.q1("SELECT runtime FROM runs WHERE id=?", (run_id,)) or {}).get("runtime")
            if (st.get("runtime") or "hyperc") != "hyperc":
                return
            if not st.get("fallback_metadata"):
                st["fallback_metadata"] = True
                claim_run(run_id, ("running",), "running", meta={"fallback_metadata": True})
                events.emit("system", "Codex has no catalogue entry for this robot model and runs it on fallback "
                                      "metadata (no apply_patch tool, a smaller window): " + scrub_text(msg)[:300],
                            run_id=run_id, business_id=bid)
            return
        if "session was recorded with model" in msg:
            events.emit("system", scrub_text(msg)[:300], run_id=run_id, business_id=bid)
            return
        st["errors"].append(msg)
        events.emit("error", msg, run_id=run_id, business_id=bid)


def _account(run_id: str, bid: str | None, tin: int, cached: int, tout: int,
             size: tuple[int, int] | None = None) -> float:
    r = db.q1("SELECT model, runtime, meta FROM runs WHERE id=?", (run_id,)) or {}
    model = r.get("model") or db.get_setting("exec_model", "deepseek-flash")
    frozen = ((db.jload(r.get("meta"), {}) or {}).get("prices") or {}).get(model)
    usd = runtimes.record_usage(r.get("runtime") or "hyperc", model, tin, cached, tout, bid, run_id,
                                prices=frozen if isinstance(frozen, dict) else None)
    db.x("UPDATE runs SET tokens_in=tokens_in+?, tokens_cached=tokens_cached+?, tokens_out=tokens_out+?, "
         "cost_usd=cost_usd+?" + (", context_tokens=?, context_window=?" if size else "") + " WHERE id=?",
         (tin, cached, tout, usd, *(size or ()), run_id))
    return usd


def _context_of(info: dict) -> tuple[int, int] | None:
    """(conversation tokens, window) from a token_count's info, or None."""
    last = info.get("last_token_usage") or {}
    size = int(last.get("total_tokens") or 0) or (int(last.get("input_tokens") or 0)
                                                  + int(last.get("output_tokens") or 0))
    return (size, int(info.get("model_context_window") or 0)) if size > 0 else None


def _k(n: int) -> str:
    return f"{n / 1_000_000:.2f}M" if n >= 1_000_000 else f"{round(n / 1000):,}k"


def context_label(run: dict, compact: int | None = None) -> str | None:
    size = int(run.get("context_tokens") or 0)
    if size <= 0:
        return None
    meta = run.get("meta")
    meta = (db.jload(meta, {}) if isinstance(meta, str) else meta) or {}
    if meta.get("harness") == "dsh":
        return f"conversation {_k(size)}"
    n = int(meta.get("codex_compactions") or 0)
    done = f" · Codex compacted it {n}×" if n else ""
    if (run.get("runtime") or "hyperc") == "hyperc":
        at = compact or compact_tokens()
        if size >= at:
            return f"conversation {_k(size)} — past {_k(at)}: Codex compacts it before its next call{done}"
        return f"conversation {_k(size)} of {_k(at)} before compaction{done}"
    window = int(run.get("context_window") or 0)
    return f"conversation {_k(size)}" + (f" of a {_k(window)} window" if window else "") + done


def _codex_compacted(run_id: str, bid: str | None, payload: dict, st: dict) -> None:
    rec = (payload.get("latest_token_usage_record") or {}).get("usage") or {}
    before = int(rec.get("input_tokens") or 0) or (st.get("size") or (0, 0))[0]
    meta = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    with db._write_lock:
        db.x(f"UPDATE runs SET meta=json_set({meta}, '$.codex_compactions', "
             f"COALESCE(json_extract({meta}, '$.codex_compactions'), 0) + 1) WHERE id=?", (run_id,))
        n = int((db.jload((db.q1("SELECT meta FROM runs WHERE id=?", (run_id,)) or {}).get("meta"), {}) or {})
                .get("codex_compactions") or 0)
    events.emit("system", "Codex compacted the conversation" + (f" at {_k(before)} tokens" if before else "")
                + f" into a summary — the robot carries on in the same run (compaction {n} of this run)",
                run_id=run_id, business_id=bid, data={"context_tokens_before": before, "codex_compactions": n})
    events.state(bid, "runs")


def spend_text(run_id: str) -> str:
    """The console's running cost of a run, in what the member actually pays."""
    r = db.q1("SELECT runtime, cost_usd, meta FROM runs WHERE id=?", (run_id,)) or {}
    rt = runtimes.get(r.get("runtime") or "hyperc")
    cost = float(r.get("cost_usd") or 0)
    if rt and rt.own_account and not rt.usage:
        return f"on your own {rt.name} account — no HyperC credits"
    if r.get("runtime") in runtimes.SENIOR:
        fix = db.jload(r.get("meta"), {}).get("senior") or {}
        cap, before = fix.get("cap"), float(fix.get("spent_before") or 0)
        what = ("review", "senior reviewer") if fix.get("kind") == "review" else ("fix", "senior robot")
        return f"{what[0]} total {before + cost:.4f}" + (f" of {cap:g}" if cap else "") + f" credits ({what[1]})"
    if (not rt or rt.id == "hyperc") and account.llm_provider() == "byok":
        return f"run total ${cost:.4f} on your own DeepSeek key"
    return f"run total {cost:.4f} credits"


def _strip_shell(cmd: str) -> str:
    for pre in ("/bin/bash -lc ", "bash -lc ", "/bin/bash -c ", "bash -c ", "/bin/sh -c "):
        if cmd.startswith(pre):
            cmd = cmd[len(pre):]
            try:
                words = shlex.split(cmd)
            except ValueError:
                words = []
            if len(words) == 1:
                return words[0]
            if len(cmd) >= 2 and cmd[0] == cmd[-1] and cmd[0] in "'\"":
                cmd = cmd[1:-1]
            break
    return cmd


ROLLOUT_WALK_MAX = 200_000
ROLLOUT_DEPTH = 6
TAIL_READ_MAX = 4 << 20
TAIL_LINE_MAX = 16 << 20
TAIL_DRAIN_MAX = 64 << 20
TOKENS_MAX = 10 ** 9
USAGE_SCAN_MAX = 8 << 20
TAIL_SYNC_S = 2.0


def _tokens(v: Any) -> int:
    try:
        n = int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return min(max(n, 0), TOKENS_MAX)


def _rollouts(home: pathlib.Path | None, thread: str, *,
              jailed: bool = True) -> list[tuple[tuple[str, ...], float, int]]:
    """(path parts below `home`, mtime, size) of the thread's rollout files — `sessions/**/rollout-*<thread>.jsonl`."""
    out: list[tuple[tuple[str, ...], float, int]] = []
    thread = str(thread or "")
    if not thread or "/" in thread or "\0" in thread:
        return out
    if not jailed:
        base = pathlib.Path(home or config.CODEX_HOME)
        for f in glob.glob(str(base / "sessions" / "**" / f"rollout-*{glob.escape(thread)}.jsonl"), recursive=True):
            try:
                s = os.stat(f)
                out.append((pathlib.Path(f).relative_to(base).parts, s.st_mtime, s.st_size))
            except (OSError, ValueError):
                continue
        return out
    suffix = f"{thread}.jsonl"
    left = [ROLLOUT_WALK_MAX]

    def walk(dfd: int, parts: tuple[str, ...], depth: int) -> None:
        try:
            it = os.scandir(dfd)
        except OSError:
            return
        with it:
            for e in it:
                left[0] -= 1
                if left[0] < 0:
                    return
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth >= ROLLOUT_DEPTH:
                            continue
                        try:
                            sub = os.open(e.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                        except OSError:
                            continue
                        try:
                            walk(sub, (*parts, e.name), depth + 1)
                        finally:
                            os.close(sub)
                    elif e.name.startswith("rollout-") and e.name.endswith(suffix) \
                            and e.is_file(follow_symlinks=False):
                        s = e.stat(follow_symlinks=False)
                        out.append(((*parts, e.name), s.st_mtime, s.st_size))
                except OSError:
                    continue

    try:
        top = os.open(str(home or config.CODEX_HOME), os.O_RDONLY | os.O_DIRECTORY)
    except (OSError, TypeError, ValueError):
        return out
    try:
        try:
            ses = os.open("sessions", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=top)
        except OSError:
            return out
        try:
            walk(ses, ("sessions",), 1)
        finally:
            os.close(ses)
    finally:
        os.close(top)
    return out


def _open_rollout(home: pathlib.Path | None, parts: tuple[str, ...], *, jailed: bool = True) -> int | None:
    """A read-only fd of the regular file `home/parts…` — in a jail's home every component opened with O_NOFOLLOW (_rollouts) — else None."""
    if not jailed:
        try:
            fd = os.open(os.path.join(str(home or config.CODEX_HOME), *parts), os.O_RDONLY | os.O_NONBLOCK)
        except (OSError, TypeError, ValueError):
            return None
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                return fd
        except OSError:
            pass
        os.close(fd)
        return None
    try:
        dfd = os.open(str(home or config.CODEX_HOME), os.O_RDONLY | os.O_DIRECTORY)
    except (OSError, TypeError, ValueError):
        return None
    try:
        for p in parts[:-1]:
            nfd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
            os.close(dfd)
            dfd = nfd
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except (OSError, IndexError):
        return None
    finally:
        os.close(dfd)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _last_usage(home: pathlib.Path | None, parts: tuple[str, ...], end: int, *, jailed: bool = True) -> dict | None:
    """The thread's usage before byte `end` of its rollout — the last token_count's total_token_usage within the USAGE_SCAN_MAX bytes before it: {total, in, cached, out}, else None."""
    fd = _open_rollout(home, parts, jailed=jailed)
    if fd is None:
        return None
    try:
        start = max(0, int(end) - USAGE_SCAN_MAX)
        data = _read_some(fd, start, int(end) - start)
    finally:
        os.close(fd)
    lines = data.split(b"\n")
    if start > 0:
        lines = lines[1:]
    for raw in reversed(lines):
        if b'"token_count"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        p = d.get("payload") if isinstance(d, dict) else None
        info = p.get("info") if isinstance(p, dict) and p.get("type") == "token_count" else None
        tot = info.get("total_token_usage") if isinstance(info, dict) else None
        if isinstance(tot, dict) and tot.get("total_tokens") is not None:
            return {"total": _tokens(tot.get("total_tokens")), "in": _tokens(tot.get("input_tokens")),
                    "cached": _tokens(tot.get("cached_input_tokens")), "out": _tokens(tot.get("output_tokens"))}
    return None


def _drain_tail(st: dict, timeout: float = TAIL_SYNC_S) -> None:
    """Have the run's rollout tail read what the rollout holds now (at most `timeout`): the turn's per-call counts are then accounted before turn.completed is looked at."""
    t = st.get("tail")
    kick = st.get("kick")
    if not isinstance(t, threading.Thread) or not t.is_alive() or not st.get("tail_open") \
            or not isinstance(kick, threading.Event):
        return
    ev = threading.Event()
    st["drained"] = ev
    kick.set()
    ev.wait(timeout)


def _read_some(fd: int, pos: int, limit: int) -> bytes:
    parts, got = [], 0
    while got < limit:
        try:
            b = os.pread(fd, min(1 << 20, limit - got), pos + got)
        except OSError:
            break
        if not b:
            break
        parts.append(b)
        got += len(b)
    return b"".join(parts)


def _tail_reasoning(run_id: str, bid: str | None, thread: str, stop: threading.Event, st: dict | None = None,
                    home: pathlib.Path | None = None) -> None:
    st = st if st is not None else {}
    jailed = st.get("jailed", True) is not False
    kick = st.get("kick") if isinstance(st.get("kick"), threading.Event) else threading.Event()
    fd = None
    for _ in range(40):
        hits = _rollouts(home, thread, jailed=jailed)
        if hits:
            fd = _open_rollout(home, max(hits, key=lambda h: h[1])[0], jailed=jailed)
            if fd is not None:
                break
        if stop.wait(0.5):
            return
    if fd is None:
        return
    st["tail_open"] = True
    try:
        meta = db.jload((db.q1("SELECT meta FROM runs WHERE id=?", (run_id,)) or {}).get("meta"), {})
        pos = max(0, int(meta.get("rollout_start", 0) or 0))
        seen: set[str] = set()
        buf = b""
        skipping = False
        drained = 0
        synced = 0
        while True:
            chunk = _read_some(fd, pos, TAIL_READ_MAX)
            pos += len(chunk)
            if chunk:
                buf += chunk
                *lines, buf = buf.split(b"\n")
                if skipping and lines:
                    lines, skipping = lines[1:], False
                if len(buf) > TAIL_LINE_MAX:
                    buf, skipping = b"", True
                for raw in lines:
                    try:
                        _tail_line(run_id, bid, raw.decode("utf-8", "replace"), st, seen)
                    except Exception as e:
                        event_failed(run_id, bid, st, e)
            if stop.is_set():
                drained += len(chunk)
                if not chunk or drained > TAIL_DRAIN_MAX:
                    break
                continue
            if kick.is_set():
                if chunk and synced < TAIL_DRAIN_MAX:
                    synced += len(chunk)
                    continue
                kick.clear()
                synced = 0
                ev = st.get("drained")
                if isinstance(ev, threading.Event):
                    ev.set()
            kick.wait(0.7)
    finally:
        st["tail_open"] = False
        ev = st.get("drained")
        if isinstance(ev, threading.Event):
            ev.set()
        os.close(fd)


def _is_prompt(p: Any) -> bool:
    if not isinstance(p, dict):
        return False
    if p.get("type") == "user_message":
        return True
    item = p.get("item")
    return p.get("type") == "item_completed" and isinstance(item, dict) and item.get("type") == "UserMessage"


def _tail_line(run_id: str, bid: str | None, line: str, st: dict, seen: set[str]) -> None:
    if run_id in PRIVATE_EVENTS and ('"UserMessage"' in line or '"user_message"' in line):
        try:
            d = json.loads(line)
        except ValueError:
            d = {}
        p = d.get("payload") if isinstance(d, dict) else None
        if isinstance(d, dict) and d.get("type") == "event_msg" and _is_prompt(p):
            events.emit("prompt", "", run_id=run_id, business_id=bid)
            return
    if '"type":"compacted"' in line:
        try:
            d = json.loads(line)
        except ValueError:
            d = {}
        if d.get("type") == "compacted":
            _codex_compacted(run_id, bid, d.get("payload") or {}, st)
            return
    if '"token_count"' in line:
        try:
            info = (json.loads(line).get("payload") or {}).get("info") or {}
        except ValueError:
            info = {}
        tot = (info.get("total_token_usage") or {}).get("total_tokens")
        last = info.get("last_token_usage") or {}
        size = _context_of(info)
        if tot is not None and tot != st.get("last_total", -1) and last and not st.get("usage_closed"):
            st["live_usage"] = True
            _account(run_id, bid, _tokens(last.get("input_tokens")), _tokens(last.get("cached_input_tokens")),
                     _tokens(last.get("output_tokens")), size)
            events.state(bid, "usage")
        elif size and size != st.get("size"):
            db.x("UPDATE runs SET context_tokens=?, context_window=? WHERE id=?", (*size, run_id))
        if size:
            st["size"] = size
        if tot is not None:
            st["last_total"] = tot
        return
    if '"reasoning"' not in line:
        return
    try:
        d = json.loads(line)
    except ValueError:
        return
    p = d.get("payload") or {}
    if d.get("type") == "response_item" and p.get("type") == "reasoning":
        rid = p.get("id") or ""
        if rid in seen:
            return
        seen.add(rid)
        text = "\n".join(c.get("text", "") for c in (p.get("content") or []) if isinstance(c, dict)).strip()
        if not text:
            text = "\n".join(s.get("text", "") for s in (p.get("summary") or []) if isinstance(s, dict))
        if text:
            events.emit("reasoning", scrub_text(text), run_id=run_id, business_id=bid)


SHUTTING_DOWN = threading.Event()
_HTTP_402 = re.compile(r"\b402\b")
UPSTREAM_OUTAGE_ERROR = ("HyperC's model provider is temporarily unavailable — the run failed after Codex's own "
                         "retries; the supervisor retries it automatically after a short wait.")


def outage_error(rid: str) -> str:
    rt = runtimes.get(rid)
    if not rt or not rt.own_account:
        return UPSTREAM_OUTAGE_ERROR
    agent = "Claude Code" if rt.family == "claude" else "Codex"
    return (f"The model provider of your own {rt.name} account is overloaded or unavailable — the run failed after "
            f"{agent}'s own retries; the supervisor retries it automatically after a short wait.")


def _newest_first(errors: list[str], err_text: str) -> list[str]:
    """A finished run's errors, newest first: its error events, then the lines of `err_text` (the last three of them again, or — a run that printed none — the tail of its stderr, newest line first)."""
    lines = [l for l in (err_text or "").splitlines() if l.strip()]
    return [t for t in [*reversed(errors), *reversed(lines)] if t and t.strip()]


def _failure_kind(errors: list[str], err_text: str) -> tuple[bool, bool]:
    """(budget, upstream_outage) for a finished run."""
    msgs = _newest_first(errors, err_text)
    if msgs and llm.is_upstream_outage(0, msgs[0]):
        return False, True
    for t in msgs:
        if llm.is_upstream_outage(0, t):
            continue
        if llm.is_budget_error(402 if _HTTP_402.search(t) else 0, t):
            return True, False
    return False, False


def _plan_failure(errors: list[str], err_text: str) -> bool:
    msgs = _newest_first(errors, err_text)
    return bool(msgs) and llm.is_plan_error(402 if _HTTP_402.search(msgs[0]) else 0, msgs[0])


_HTTP_403 = re.compile(r"\b403\b")


def _paced_failure(errors: list[str], err_text: str) -> bool:
    msgs = _newest_first(errors, err_text)
    if not msgs:
        return False
    if llm.is_paced(0, msgs[0]):
        return True
    from . import pacing
    return bool(_HTTP_403.search(msgs[0])) and not llm.is_upstream_outage(0, msgs[0]) and "{" not in msgs[0] \
        and pacing.paced_now()


def ended_on_outage(run: dict) -> bool:
    if run.get("status") != "failed":
        return False
    meta = db.jload(run.get("meta"), {}) or {}
    if meta.get("upstream_error") or meta.get("senior_outage"):
        return True
    return not meta.get("agent_problem") and _failure_kind([], run.get("error") or "")[1]


RESTART_RESUMED = " — it is resumed when the app is back"
RESTART_NOT_RESUMED = " — it is not resumed: a side robot of this kind is started again when it is needed"

MEMORY_STOP = "memory_stop"
MEMORY_STOP_WORDS = "the memory that the robots on this machine share ran out — it was not the robot's fault"
MEMORY_STOP_ERROR = f"The robot was stopped: {MEMORY_STOP_WORDS}."
_KILL_EXITS = {-int(signal.SIGKILL), 128 + int(signal.SIGKILL)}


def _memory_killed(run: dict, code: int | None) -> bool:
    if code not in _KILL_EXITS or run.get("signal") or run.get("role") in PRIVATE_ROLES:
        return False
    from . import ram
    return ram.robots_oom_lately()


def memory_stopped(run: dict | None) -> bool:
    """The run ended because the robots' shared memory ran out (_memory_stop's mark)."""
    meta = (run or {}).get("meta")
    meta = meta if isinstance(meta, dict) else db.jload(meta, {})
    return bool(isinstance(meta, dict) and meta.get(MEMORY_STOP))


def cut_words(run: dict | None) -> str:
    return "was stopped because the memory the robots share ran out" if memory_stopped(run) else \
        "was interrupted by an app restart"


def _restart_tail(run: dict) -> str:
    try:
        from . import orchestrator
        if not orchestrator.resumable(run):
            return f" — it is not resumed: {orchestrator.not_resumed(run)}"
        if run.get("role") == "label_revision" and not orchestrator.resumes_after_restart(run):
            return " — the label schedule will recheck unfinished scheduled work after restart"
        return RESTART_RESUMED if orchestrator.resumes_after_restart(run) else RESTART_NOT_RESUMED
    except Exception:
        return RESTART_RESUMED


def _finish(run_id: str, bid: str | None, code: int | None, st: dict, log_path: pathlib.Path) -> None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    if run.get("status") != "running":
        _ended_elsewhere(run_id, bid, run)
        return
    if SHUTTING_DOWN.is_set() or (_stop_signalled(code) and SHUTTING_DOWN.wait(STOP_GRACE_S)):
        if _left_for_restart(run_id):
            events.emit("system", "↻ robot ended as the app stops" + (f" (exit {code})" if code is not None else "")
                        + _restart_tail(run), run_id=run_id, business_id=bid)
        return
    errors = st["errors"]
    if _memory_killed(run, code):
        if _goes_on(run):
            _memory_stop(run_id, bid, run)
            return
        errors = [MEMORY_STOP_ERROR]
    err_text = "\n".join(errors[-3:])
    if not err_text and code not in (0, None):
        try:
            lines = [l for l in log_path.read_text(errors="replace").splitlines()
                     if l.strip() and not any(b in l for b in BENIGN_STDERR)]
            err_text = "\n".join(lines)[-1500:] or f"exit {code}"
        except OSError:
            err_text = f"exit {code}"
    rid = run.get("runtime") or "hyperc"
    rt = runtimes.get(rid)
    own = bool(rt and rt.own_account and not rt.usage)
    budget, upstream = _failure_kind(errors, err_text)
    budget = budget and not own
    paced = not own and run.get("role") not in PRIVATE_ROLES and _paced_failure(errors, err_text)
    if paced:
        budget = upstream = False
        from . import pacing
        pacing.note_refusal((_newest_first(errors, err_text) or [""])[0])
    plan_any = not own and not paced and _plan_failure(errors, err_text)
    plan = plan_any and rid == "hyperc"
    if st["turn_failed"] or (code not in (0, None) and run.get("signal") is None):
        status = "failed"
    else:
        status = "done"
    if paced and rid not in runtimes.SENIOR and status == "failed" and not run.get("signal"):
        _paced_stop(run_id, bid, run, err_text)
        return
    problem = runtimes.own_account_problem(rid, errors[-1] if errors else err_text) \
        if status == "failed" and own else None
    upstream = upstream and status == "failed" and not problem
    senior_outage = upstream and rid in runtimes.SENIOR
    upstream = upstream and not senior_outage
    senior_budget = (budget or plan_any) and rid in runtimes.SENIOR
    budget = budget and not senior_budget and not plan
    if upstream:
        message = outage_error(rid)
        if (db.jload(run.get("meta"), {}) or {}).get("harness") == "dsh":
            message = message.replace("Codex", "DSH")
        err_text = f"{message}\n{err_text}"
    meta: dict[str, Any] = {"budget_error": budget, "upstream_error": upstream}
    if plan:
        meta["plan_error"] = True
    if senior_outage:
        meta["senior_outage"] = True
    if senior_budget:
        meta["senior_budget"] = True
    if paced and rid in runtimes.SENIOR:
        meta["senior_paced"] = True
    if problem:
        meta["agent_problem"] = problem
    if not claim_run(run_id, ("running",), status, meta=meta, ended_at=db.now(),
                     error=err_text[:4000] if status == "failed" else None):
        _ended_elsewhere(run_id, bid, db.q1("SELECT status FROM runs WHERE id=?", (run_id,)))
        return
    events.emit("system", f"{'✔' if status == 'done' else '✖'} robot finished ({status})"
                + (f" — {run.get('signal')}: {run.get('summary') or run.get('signal_reason') or ''}" if run.get("signal") else ""),
                run_id=run_id, business_id=bid)
    events.state(bid, "runs")
    from . import registration_records
    if problem and bid and not registration_records.is_role(run.get("role")):
        events.emit("error", problem, run_id=run_id, business_id=bid)
        _agent_blocked(bid, rid, problem)
        return
    _notify_supervisor(run_id)


def _goes_on(run: dict) -> bool:
    from . import business_repair, orchestrator
    return bool(run.get("business_id")) and (orchestrator.resumable(run) or run.get("role") in business_repair.ROLES)


def _memory_stop(run_id: str, bid: str | None, run: dict) -> None:
    """_finish: the kernel stopped this robot at the robots' shared memory cap (_memory_killed) — interrupted, never failed."""
    if not claim_run(run_id, ("running",), "interrupted", meta={"app_stop": True, MEMORY_STOP: True},
                     ended_at=db.now(), error=MEMORY_STOP_ERROR):
        _ended_elsewhere(run_id, bid, db.q1("SELECT status FROM runs WHERE id=?", (run_id,)))
        return
    _end_left_behind(run_id)
    events.emit("system", f"↻ robot stopped: {MEMORY_STOP_WORDS}"
                + _restart_tail(run).replace(" when the app is back", "").replace(" after restart", ""),
                run_id=run_id, business_id=bid)
    events.state(bid, "runs")
    _notify_supervisor(run_id)


def _end_left_behind(run_id: str) -> None:
    """End the commands a killed robot left at work (their environment names its run): the DeepSeek Harness starts each in a session of its own and, killed itself, ends none."""
    mark = f"HCB_RUN={run_id}".encode()
    try:
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return
    for pid in pids:
        try:
            if pid != os.getpid() and mark in pathlib.Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
                os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


PACED_EVENT = "■ robot paused for the robot allowance's pace — {reason}; it continues by itself when the pace allows"


def _paced_stop(run_id: str, bid: str | None, run: dict, err_text: str) -> None:
    from . import pacing
    reason = (pacing.member_reason() if pacing.is_member_run(run) else "") or pacing.robot_reason() or \
        pacing.WORDS["paced_short"].format(resume="—")
    meta = {"paced_error": True, "limit_resume": True, "budget_error": False, "upstream_error": False}
    if not claim_run(run_id, ("running",), "stopped", meta=meta, ended_at=db.now(),
                     error=f"{reason}\n{err_text}"[:4000]):
        _ended_elsewhere(run_id, bid, db.q1("SELECT status FROM runs WHERE id=?", (run_id,)))
        return
    events.emit("system", PACED_EVENT.format(reason=reason), run_id=run_id, business_id=bid)
    events.state(bid, "runs")
    _notify_supervisor(run_id)


def _ended_elsewhere(run_id: str, bid: str | None, run: dict | None) -> None:
    """The run was ended by another path before its reader got here."""
    if (run or {}).get("status") == "stopped":
        events.emit("system", "■ robot stopped", run_id=run_id, business_id=bid)
        events.state(bid, "runs")
        _notify_supervisor(run_id)


_listeners: list = []


def on_finish(fn) -> None:
    _listeners.append(fn)


def _notify_supervisor(run_id: str) -> None:
    try:
        from . import registration_run
        registration_run.run_over(run_id)
    except Exception as e:
        events.emit("error", f"a registration's run was not put away: {type(e).__name__}", run_id=run_id)
    for fn in _listeners:
        try:
            fn(run_id)
        except Exception as e:
            events.emit("error", f"supervisor hook failed: {e}", run_id=run_id)


def _stop(run_id: str, reason: str, *, meta: dict | None = None) -> tuple[bool, bool]:
    with _lock:
        p = _procs.get(run_id)
        unstarted = p is None and claim_run(run_id, ("queued",), "stopped", ended_at=db.now(), error=reason,
                                            meta=meta)
        ended = unstarted or claim_run(run_id, ("running", "queued"), "stopped", ended_at=db.now(), error=reason,
                                       meta=meta)
    if unstarted and _review_run(run_id):
        _notify_supervisor(run_id)
    if ended and p is None:
        _release_notes(run_id)
    if not p or p.poll() is not None:
        return ended, False
    return ended, _terminate(p)


def _review_run(run_id: str) -> bool:
    meta = db.jload((db.q1("SELECT meta FROM runs WHERE id=?", (run_id,)) or {}).get("meta"), {}) or {}
    return ((meta.get("senior") or {}).get("kind")) == "review"


def stop(run_id: str, reason: str = "stopped") -> bool:
    return _stop(run_id, reason)[1]


def stop_if_active(run_id: str, reason: str) -> bool:
    """stop(), True only when THIS call ended the run — False when it had already ended on its own, so the supervisor decides what follows and a caller that meant to replace it must not add another."""
    return _stop(run_id, reason)[0]


def stop_for_limit(run_id: str, reason: str, *, paced: bool = False) -> bool:
    """Stop a run at a spending limit, for a resume once it clears (robot_limits.resume_stopped)."""
    return _stop(run_id, reason, meta={"limit_resume": True, **({"paced_error": True} if paced else {})})[0]


def stop_business(business_id: str, reason: str) -> int:
    n = 0
    for r in db.q("SELECT id FROM runs WHERE business_id=? AND status IN ('running','queued')", (business_id,)):
        if stop(r["id"], reason):
            n += 1
    return n


def _reap(pid: int | None, run_id: str | None = None) -> None:
    """Stop a robot process group left behind by a previous app process (it runs in its own session, so the app dying does not take it along)."""
    if not pid:
        return
    try:
        if run_id:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                if f"HCB_RUN={run_id}".encode() not in fh.read().split(b"\0"):
                    return
        else:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                if b"codex" not in fh.read():
                    return
        os.killpg(pid, signal.SIGTERM)
        for _ in range(20):
            time.sleep(0.25)
            os.kill(pid, 0)
        os.killpg(pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def recover_after_restart() -> None:
    """Runs that were alive when the app died are stopped (orphans reaped) and marked interrupted; the supervisor resumes their threads."""
    from . import freeze_guard
    mine = tracked()
    for r in db.q("SELECT id, business_id, pid, role FROM runs WHERE status='running' AND kind!='scheduler'"):
        if r["id"] in mine:
            continue
        _reap(r["pid"], r["id"])
        if freeze_guard.froze:
            _left_for_restart(r["id"])
        if claim_run(r["id"], ("running",), "interrupted", ended_at=db.now()):
            if r.get("role") not in PRIVATE_ROLES:
                events.emit("system", "robot interrupted by an app restart", run_id=r["id"],
                            business_id=r["business_id"])
            _notify_supervisor(r["id"])



STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
STOP_GRACE_S = 3.0
_STOP_EXITS = {-int(s) for s in STOP_SIGNALS} | {128 + int(s) for s in STOP_SIGNALS}
_stopper: threading.Thread | None = None


def catch_stop_signals() -> bool:
    global _stopper
    if threading.current_thread() is not threading.main_thread():
        return False
    for sig in STOP_SIGNALS:
        signal.signal(sig, _stop_signal_handler(signal.getsignal(sig)))
        signal.siginterrupt(sig, False)
    if _stopper is None or not _stopper.is_alive():
        _stopper = threading.Thread(target=_stop_robots_when_stopping, daemon=True, name="robots-stop")
        _stopper.start()
    return True


def _stop_signal_handler(prev: Any):
    def handler(signum: int, frame: Any) -> None:
        if prev == signal.SIG_IGN:
            return
        if not SHUTTING_DOWN.is_set():
            SHUTTING_DOWN.set()
        if callable(prev):
            prev(signum, frame)
        else:
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)
    return handler


def _stop_robots_when_stopping() -> None:
    SHUTTING_DOWN.wait()
    stop_all("app stopping")


def _stop_signalled(code: int | None) -> bool:
    return code in _STOP_EXITS


def _left_for_restart(run_id: str) -> bool:
    try:
        return claim_run(run_id, ("running",), "running", meta={"app_stop": True})
    except Exception:
        return False


def stop_all(reason: str = "app shutdown") -> None:
    """On shutdown: stop every robot so none outlives the app."""
    if not SHUTTING_DOWN.is_set():
        SHUTTING_DOWN.set()
    with _lock:
        procs = list(_procs.items())
    for rid, _p in procs:
        _left_for_restart(rid)
    for rid, p in procs:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    deadline = time.time() + 5
    for rid, p in procs:
        while p.poll() is None and time.time() < deadline:
            time.sleep(0.1)
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
