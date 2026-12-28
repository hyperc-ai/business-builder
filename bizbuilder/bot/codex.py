from __future__ import annotations

import errno
import importlib
import inspect
import json
import logging
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any

from .. import codex_runner, config, db, llm, robot_models, runtimes, ugs
from . import prompts, store, tools, words
from .words import DEEP_WORDS

log = logging.getLogger("bizbuilder.bot.codex")

ROLE = codex_runner.BOT_ROLE
SOURCE = "bot.codex"
ENGINES = ("chat", "codex")
BOT_DIR = config.HOME / "bot"
HOME_DIR = BOT_DIR / "codex-home"
CHATS_DIR = BOT_DIR / "codex"
CATALOG_SRC = BOT_DIR / "codex-catalog" / robot_models.CATALOG_NAME
LAST = "last"
UNJAILED_ENV = "HCB_BOT_CODEX_UNJAILED"
TITLE = "HyperC Bot · deep mode"
CHAT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
THREAD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{7,79}$")
TOKEN_TTL_S = 86400
FINAL_MAX = 64_000
RESTARTS_MAX = 2
STALL_S = 15 * 60
CHAT_RUN_MAX_S = 30 * 60
TASK_RUN_MAX_S = 3 * 3600
SETTLE_EVERY_S = 20.0
SETTLE_LOOKBACK_S = 7 * 86400
TASK_GRACE_S = 120
HISTORY_MESSAGES = 12
CODEX_BASE_CHARS = 40_000
FIRST_OUT_TOKENS = 4096
AVAILABLE_CACHE_S = 5.0
DEVELOPER_INSTRUCTIONS = (
    "You are HyperC Bot in deep mode (AGENTS.md). Keep working until the member's request is done in this run; "
    "never end with a statement of what you will do next — do it now with a command. Your final message is the "
    "reply the member reads: short, in the member's language.")
FOLDER_REFUSED = "the bot's folder for this chat could not be made (it is not a plain folder)"
QUEUE_NOTE_S = 120
PARENT_WAIT_S = 120
NO_BROWSER_TELL_S = 86400
FOLDER_PLANTED = ("AGENTS.override.md", ".codex", ".agents")
HOME_PLANTED = ("AGENTS.md", "AGENTS.override.md", "skills", "prompts", "rules", "hooks", "hooks.json", "memories",
                "plugins", ".codex", ".agents", ".env", "agents", "environments.toml", ".codex-plugin",
                ".claude-plugin", ".cursor-plugin", "auth.json", "shell_snapshots", "archived_sessions")
HOME_PLANTED_PREFIXES = ("memories_",)
HOME_STATE_PREFIXES = ("goals_", "queue_")
SHELL_RC = (".profile", ".bash_profile", ".bash_login", ".bashrc", ".bash_logout", ".zshenv", ".zprofile", ".zshrc",
            ".zlogin")
EXEC_PROBE_OK_S, EXEC_PROBE_FAIL_S = 3600.0, 300.0
LIVE_KINDS = ("prompt", "message", "reasoning", "command", "tool", "file_change", "plan", "usage")

WORDS = {
    "resume_held": "The plan's pace paused your previous step; it allows you again now — continue the member's "
                   "request where you left off.",
    "resume_error": "Your previous step failed on the app's side; continue the member's request where you left off.",
    "resume_task": "(You continue this background request: your earlier work on it is above in this conversation.)",
    "resume_paused": "Your previous step was stopped because this computer ran short of memory or disk; it has "
                     "recovered — continue the member's request where you left off.",
}

MEMBER_WORDS = {
    "stopped": {
        "en": "This request was stopped before I finished it.",
        "es": "Esta solicitud se detuvo antes de que la terminara.",
        "ru": "Этот запрос остановили до того, как он был выполнен.",
    },
    "task_stopped": {
        "en": "“{title}” was stopped before I finished it.",
        "es": "«{title}» se detuvo antes de que lo terminara.",
        "ru": "Задачу «{title}» остановили до того, как она была выполнена.",
    },
    "wait_paused": {
        "en": "Deep mode is waiting: this computer is short of memory or disk right now. I'll start on your message "
              "as soon as it recovers.",
        "es": "El modo profundo está esperando: a este equipo le falta memoria o disco ahora mismo. Empezaré con tu "
              "mensaje en cuanto se recupere.",
        "ru": "Глубокий режим ждёт: сейчас на этом компьютере не хватает памяти или диска. Я возьмусь за ваше "
              "сообщение, как только это пройдёт.",
    },
    "wait_memory": {
        "en": "Deep mode is waiting for free memory on this computer before it starts on your message.",
        "es": "El modo profundo espera a que haya memoria libre en este equipo para empezar con tu mensaje.",
        "ru": "Глубокий режим ждёт, пока на этом компьютере освободится память, чтобы взяться за ваше сообщение.",
    },
    "wait_busy": {
        "en": "Deep mode is finishing another request first; it starts on your message right after.",
        "es": "El modo profundo está terminando otra solicitud; empieza con tu mensaje justo después.",
        "ru": "Глубокий режим сначала заканчивает другой запрос и сразу после него возьмётся за ваше сообщение.",
    },
}

_lock = threading.Lock()
_start_lock = threading.Lock()
_run_chat: dict[str, str] = {}
_last_text: dict[str, str] = {}
_avail: dict[str, Any] = {"at": 0.0, "v": (False, "codex_no_plan")}
_exec_probe: dict[str, Any] = {"key": None, "at": 0.0, "ok": True, "detail": ""}
_last_pass = {"settle": 0.0}
_settling: set[str] = set()
_live: set[str] = set()


class JailRefused(Exception):
    """The deep engine cannot be isolated here (no working bubblewrap): its run is not started (codex_runner.spawn)."""



def _w(key: str, lang: str | None = None, **kw: Any) -> str:
    return words.t(MEMBER_WORDS if key in MEMBER_WORDS else DEEP_WORDS, key, lang, **kw)


def _mod(name: str) -> Any:
    """A sibling module, looked up at call time (a test's sys.modules stub wins; never cached here)."""
    try:
        return importlib.import_module(f"{__package__}.{name}")
    except Exception:
        return None


def _engine() -> Any:
    return importlib.import_module(f"{__package__}.engine")


def _accepts(fn: Any, name: str) -> bool:
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind is p.VAR_KEYWORD for p in ps.values())


def _meta(run: dict | None) -> dict:
    m = (run or {}).get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else m
    return m if isinstance(m, dict) else {}


def bot_meta(run: dict | None) -> dict:
    """runs.meta.bot of one of these runs ({} for any other run)."""
    b = _meta(run).get("bot")
    return b if isinstance(b, dict) else {}


def valid_thread(v: Any) -> str | None:
    """A Codex thread id as the app keeps it — never anything that could be a path (the jail prints the id)."""
    return v if isinstance(v, str) and THREAD_RE.match(v) else None


def _ids(v: Any) -> list[int]:
    out: list[int] = []
    for x in v if isinstance(v, list) else []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in out:
            out.append(i)
    return out


def _real_dir(p: pathlib.Path) -> pathlib.Path:
    """`p` as a real directory the app made (never a link) — OSError otherwise."""
    p.mkdir(parents=True, exist_ok=True)
    st = os.lstat(p)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(errno.ENOTDIR, f"{p} is not a plain directory")
    return p


def _remove_in(folder: pathlib.Path, name: str) -> None:
    """Delete `folder/name` without following a link on the way (a file the jail may have replaced)."""
    try:
        fd = os.open(str(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        os.unlink(name, dir_fd=fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _clear_planted(folder: pathlib.Path, names: tuple, prefixes: tuple = ()) -> list[str]:
    """Remove `names` (and the names starting with one of `prefixes`) from `folder` — a file or a link unlinked, a directory removed with all it holds — never following a link (the jail writes this folder)."""
    gone: list[str] = []
    try:
        fd = os.open(str(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return gone
    try:
        for n in os.listdir(fd):
            if n not in names and not (prefixes and n.startswith(prefixes)):
                continue
            try:
                if stat.S_ISDIR(os.stat(n, dir_fd=fd, follow_symlinks=False).st_mode):
                    shutil.rmtree(n, dir_fd=fd)
                else:
                    os.unlink(n, dir_fd=fd)
                gone.append(n)
            except OSError as e:
                log.warning("bot deep engine: %s/%s not removed: %s", folder, n, e)
    finally:
        os.close(fd)
    if gone:
        log.info("bot deep engine: removed %s from %s (not the app's)", ", ".join(sorted(gone)), folder)
    return gone



def jail_state() -> dict:
    st = ugs.bwrap_state()
    if st["ok"]:
        return {"mode": "jail", "kind": None, "detail": ""}
    if os.environ.get(UNJAILED_ENV, "").strip() == "1":
        return {"mode": "open", "kind": st["kind"], "detail": st["detail"]}
    return {"mode": "refused", "kind": st["kind"], "detail": st["detail"]}


def _plan_ok() -> bool:
    pace = _mod("pace")
    if pace is not None and not getattr(pace, "DEEP_AVAILABLE", True):
        return False
    try:
        p = pace.plan() if pace is not None and hasattr(pace, "plan") else {}
    except Exception:
        p = {}
    return bool((p or {}).get("deep_plan")) or config.EDITION != "cloud"


def available(force: bool = False) -> tuple[bool, str]:
    """(offered, why): why is the words.WORDS key of the reason it is not ('' when it is) — cached a few seconds (the loop asks for every chat it looks at)."""
    now = time.time()
    with _lock:
        if not force and now - _avail["at"] < AVAILABLE_CACHE_S:
            return _avail["v"]
    if not _plan_ok():
        v = (False, "codex_no_plan")
    elif jail_state()["mode"] == "refused":
        v = (False, "codex_no_jail")
    elif not runtimes._codex_present():
        v = (False, "codex_missing")
    elif not jail_exec_ok()[0]:
        v = (False, "codex_no_exec")
    elif not llm.endpoint()[1]:
        v = (False, "codex_no_llm")
    else:
        v = (True, "")
    with _lock:
        _avail.update(at=now, v=v)
    return v


def forget() -> None:
    """Tests: ask again."""
    with _lock:
        _avail.update(at=0.0)
        _exec_probe.update(key=None, at=0.0)


def jail_exec_ok(force: bool = False) -> tuple[bool, str]:
    """(whether the jail can start the Codex binary, why not): `<the run's jail> <codex's real path> --version`, probed once per binary (EXEC_PROBE_OK_S; a failure again after EXEC_PROBE_FAIL_S)."""
    if jail_state()["mode"] != "jail":
        return True, ""
    binary = runtimes.codex_binary()
    try:
        real = os.path.realpath(binary)
        key = (real, os.stat(real).st_mtime_ns, ugs.bwrap_binary())
    except (OSError, TypeError, ValueError) as e:
        return False, f"{type(e).__name__}: {e}"
    now = time.time()
    with _lock:
        p = dict(_exec_probe)
    if not force and p["key"] == key and now - p["at"] < (EXEC_PROBE_OK_S if p["ok"] else EXEC_PROBE_FAIL_S):
        return p["ok"], p["detail"]
    try:
        files, dirs, ro, real = _jail_mounts(binary)
        argv = ugs.jail_argv([real, "--version"], rw=[], ro=ro, cwd=pathlib.Path("/"), files=files, dirs=dirs)
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=20, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": "/"})
        ok, detail = r.returncode == 0, "" if r.returncode == 0 else \
            f"exit {r.returncode}: {(r.stderr or r.stdout or '').strip()[:300]}"
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        ok, detail = False, f"{type(e).__name__}: {e}"[:300]
    if not ok:
        log.warning("bot deep engine: the jail cannot start Codex (%s): %s — deep mode stays off", real, detail)
    with _lock:
        _exec_probe.update(key=key, at=now, ok=ok, detail=detail)
    return ok, detail


def chosen(c: dict | None) -> str:
    """The engine the member chose for the chat (settings.engine), 'chat' when none."""
    s = (c or {}).get("settings") or {}
    e = s.get("engine") if isinstance(s, dict) else None
    return e if e in ENGINES else "chat"


def engine_of(c: dict | None) -> str:
    """The engine that answers the chat now: 'codex' only while it is chosen AND available."""
    return "codex" if chosen(c) == "codex" and available()[0] else "chat"


def engines_view(lang: str | None = None) -> dict:
    ok, why = available()
    return {"chat": {"available": True}, "codex": {"available": ok, "why": "" if ok else _w(why, lang)}}


def set_engine(chat_id: str, engine: Any, lang: str | None = None) -> tuple[dict | None, str]:
    """PATCH /api/bot/chats/{id} {engine}: (the chat, '') or (None, the refusal's words)."""
    if engine not in ENGINES:
        return None, _w("bad_engine", lang)
    c = store.chat(chat_id)
    if not c:
        return None, _w("bad_engine", lang)
    if engine == "codex":
        ok, why = available(force=True)
        if not ok:
            return None, _w(why, lang)
    settings = dict(c.get("settings") or {})
    if settings.get("engine", "chat") == engine:
        return c, ""
    settings["engine"] = engine
    return store.update_chat(chat_id, settings=settings), ""



CODEX_MODEL = "deepseek-flash"


def codex_model() -> str:
    return CODEX_MODEL


def _toml(v: str) -> str:
    return json.dumps(v)


def home_of(chat_id: Any) -> pathlib.Path | None:
    return HOME_DIR / chat_id if isinstance(chat_id, str) and CHAT_ID_RE.match(chat_id) else None


def config_lines(model: str, home: pathlib.Path | None = None) -> list[str]:
    effort = robot_models.effort_for(model) or "high"
    headers = {"User-Agent": config.USER_AGENT}
    from .. import ugs_builder
    return [
        f"model = {_toml(model)}",
        'model_provider = "hcb"',
        f"model_catalog_json = {_toml(str((home or HOME_DIR) / robot_models.CATALOG_NAME))}",
        f"model_auto_compact_token_limit = {int(robot_models.compact_limit(model))}",
        f"model_reasoning_effort = {_toml(effort)}",
        'web_search = "disabled"',
        f"developer_instructions = {_toml(DEVELOPER_INSTRUCTIONS)}",
        f"project_doc_max_bytes = {codex_runner.PROJECT_DOC_MAX_BYTES}",
        'approval_policy = "never"',
        'sandbox_mode = "danger-full-access"',
        "show_raw_agent_reasoning = true",
        "check_for_update_on_startup = false",
        "allow_login_shell = false",
        "",
        "[analytics]",
        "enabled = false",
        "",
        "[feedback]",
        "enabled = false",
        "",
        "[otel]",
        'exporter = "none"',
        "",
        "[features]",
        "plugins = false",
        "remote_plugin = false",
        "apps = false",
        "goals = false",
        "shell_snapshot = false",
        "",
        "[model_providers.hcb]",
        'name = "HyperC Bot (through the app)"',
        f"base_url = {_toml(ugs_builder.llm_proxy_url())}",
        'env_key = "HCB_LLM_API_KEY"',
        'wire_api = "responses"',
        "http_headers = " + codex_runner.toml_table(headers),
        "request_max_retries = 4",
        "stream_max_retries = 5",
        "stream_idle_timeout_ms = 600000",
        "",
        "[shell_environment_policy]",
        'inherit = "all"',
        'set = { HCB_LLM_API_KEY = "" }',
        "",
        "[mcp_servers.browser]",
        f"command = {_toml(sys.executable)}",
        'args = ["-m", "bizbuilder.bot.browser_mcp"]',
        'env_vars = ["HCB_URL", "HCB_AGENT_TOKEN", "HCB_RUN"]',
        "startup_timeout_sec = 20",
        "tool_timeout_sec = 180",
        "",
    ]


def write_home(model: str, home: pathlib.Path | None = None, *, in_use: bool = False) -> list[str]:
    home = home or HOME_DIR
    _real_dir(HOME_DIR)
    _real_dir(home)
    _real_dir(CATALOG_SRC.parent)
    _clear_planted(home, HOME_PLANTED, HOME_PLANTED_PREFIXES + (() if in_use else HOME_STATE_PREFIXES))
    slugs = robot_models.write_codex_catalog(CATALOG_SRC)
    ugs.write_in(home, robot_models.CATALOG_NAME, CATALOG_SRC.read_bytes())
    ugs.write_in(home, "config.toml", "\n".join(config_lines(model, home)))
    ugs.real_dirs(home, LAST)
    return slugs


def _ready() -> tuple[bool, str]:
    ok, why = runtimes._ready_hyperc()
    if not ok:
        return ok, why
    if not runtimes._codex_present():
        return False, _w("codex_missing")
    if jail_state()["mode"] == "refused":
        return False, _w("codex_no_jail")
    return True, ""


def _prepare(run: dict) -> runtimes.Launch:
    _, key = llm.endpoint()
    if not key:
        raise runtimes.NotReady(runtimes._ready_hyperc()[1])
    if jail_state()["mode"] == "refused":
        raise runtimes.NotReady(_w("codex_no_jail"))
    chat = bot_meta(run).get("chat_id")
    home = home_of(chat)
    if home is None:
        raise runtimes.NotReady(f"The robot could not start: {FOLDER_REFUSED}")
    model = codex_model()
    try:
        in_use = any(r["id"] != run.get("id") and r["status"] == "running" and bot_meta(r).get("chat_id") == chat
                     for r in live_runs())
        slugs = write_home(model, home, in_use=in_use)
        folder = chat_folder(chat)
        if folder is not None and os.path.isdir(folder / ".home"):
            _clear_planted(folder / ".home", SHELL_RC)
        c = store.chat(chat)
        if c:
            write_agents_md(c)
    except OSError as e:
        raise runtimes.NotReady(f"The robot could not start: {FOLDER_REFUSED} ({e})") from e
    if model not in slugs:
        raise runtimes.NotReady(f"Codex's model catalogue has no entry for {robot_models.label(model)}.")
    args = ["-o", str(home / LAST / f"{run['id']}.md")]
    if ((robot_models.entry(model) or {}).get("codex") or {}).get("multi_agent") is False:
        args += ["-c", "features.multi_agent=false"]
    return runtimes.Launch(ROLE, "codex", runtimes.codex_binary(), home, model,
                           f"HyperC Bot, deep mode — {robot_models.label(model)}", {"CODEX_HOME": str(home)},
                           args=tuple(args))


def _usage(model: str, tin: int, cached: int, tout: int, business_id: str | None, run_id: str | None) -> float:
    pace = _mod("pace")
    try:
        if pace is not None and hasattr(pace, "codex_metered") and pace.codex_metered(run_id):
            return float(robot_models.cost(model, tin, cached, tout))
    except Exception:
        pass
    return llm.record_usage(SOURCE, model, tin, cached, tout, None, run_id)


runtimes.register(runtimes.Runtime(
    ROLE, "HyperC Bot (deep mode)", "codex",
    "HyperC Bot's deep engine: Codex in a sandbox, through the app.", "your bot plan", False, _ready, _prepare,
    selectable=False, home_dir=HOME_DIR, usage=_usage))
codex_runner.CODEX_CONFIGS[ROLE] = lambda: config_lines(codex_model())



def chat_folder(chat_id: Any) -> pathlib.Path | None:
    return CHATS_DIR / chat_id if isinstance(chat_id, str) and CHAT_ID_RE.match(chat_id) else None


def run_folder(run: dict) -> str | None:
    """The run's chat folder HOME/bot/codex/<chat> (made real, with its .home and .tmp) — from meta.bot.chat_id of a chat that exists, never from a path in the meta; None when it cannot be made."""
    chat = bot_meta(run).get("chat_id")
    p = chat_folder(chat)
    if p is None or not store.chat(chat):
        return None
    try:
        _real_dir(CHATS_DIR)
        _real_dir(p)
        for sub in (".home", ".tmp"):
            ugs.real_dirs(p, sub)
    except OSError:
        return None
    return str(p)


PASS_ENV = ("PLAYWRIGHT_BROWSERS_PATH", "RIPGREP_CONFIG_PATH", "LC_ALL", "TZ")


def jail_env(run: dict, launch: runtimes.Launch, env: dict[str, str]) -> dict[str, str]:
    from .. import agent_api
    chat = bot_meta(run).get("chat_id")
    folder = chat_folder(chat) or CHATS_DIR / "none"
    tok = agent_api.mint_scoped_token(f"bot:{chat}", run_id=run["id"], ttl_s=TOKEN_TTL_S)
    path = os.pathsep.join([str(codex_runner.VENV_BIN), "/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin",
                            "/sbin", "/bin"])
    out = {"PATH": path, "LANG": os.environ.get("LANG") or "C.UTF-8", "HOME": str(folder / ".home"),
           "TMPDIR": str(folder / ".tmp"), "TMP": str(folder / ".tmp"), "TEMP": str(folder / ".tmp"),
           "CODEX_HOME": str(launch.env.get("CODEX_HOME") or home_of(chat) or HOME_DIR / "none"),
           "HCB_URL": env.get("HCB_URL") or f"http://127.0.0.1:{config.PORT}", "HCB_RUN": run["id"],
           "HCB_PYTHON": sys.executable, "HCB_BUSINESS": "", "HCB_AGENT_TOKEN": tok, "HCB_LLM_API_KEY": tok,
           "PYTHONUNBUFFERED": "1"}
    for k in PASS_ENV:
        if env.get(k):
            out[k] = env[k]
    return out


def _extra_hidden() -> tuple[list[str], list[str]]:
    from .. import cloud_browser
    files, dirs = [], []
    for f in (cloud_browser.WORKSPACE_KEY_FILE, cloud_browser.KEY_FILE, pathlib.Path("/etc/hyperc-business.env")):
        try:
            if f.exists() and not f.is_dir():
                files.append(str(f))
        except OSError:
            pass
    d = pathlib.Path("/etc/hyperc-business")
    if d.is_dir():
        dirs.append(str(d))
    return files, dirs


def jail_cmd(run: dict, launch: runtimes.Launch, cmd: list[str], folder: str) -> list[str]:
    st = jail_state()
    if st["mode"] == "refused":
        raise JailRefused(_w("codex_no_jail"))
    if st["mode"] == "open":
        log.warning("bot deep engine: run %s starts WITHOUT a sandbox (%s=1)", run["id"], UNJAILED_ENV)
        return cmd
    files, dirs, ro, real = _jail_mounts(launch.binary)
    if cmd and cmd[0] == launch.binary:
        cmd = [real, *cmd[1:]]
    home = home_of(bot_meta(run).get("chat_id"))
    if home is None:
        raise JailRefused(FOLDER_REFUSED)
    rw = [pathlib.Path(folder), home]
    ugs._jail_runs.add(run["id"])
    return ugs.jail_argv(cmd, rw=rw, ro=ro, cwd=pathlib.Path(folder), files=files, dirs=dirs)


def _jail_mounts(binary: str) -> tuple[list[str], list[str], list[pathlib.Path], str]:
    """(files and dirs the jail hides, what it shows again read-only, the Codex binary's real path) — jail_cmd's and the exec probe's (jail_exec_ok)."""
    from .. import ugs_builder
    files, dirs = ugs.hidden()
    xf, xd = _extra_hidden()
    dirs += [d for d in xd if d not in dirs]
    files += [f for f in xf if f not in files and not ugs_builder._under(pathlib.Path(f), dirs)]
    real = os.path.realpath(binary) if isinstance(binary, str) and os.path.isabs(binary) else binary
    need = [pathlib.Path(sys.prefix), pathlib.Path(sys.base_prefix), pathlib.Path(sys.executable).parent,
            pathlib.Path(__file__).resolve().parent.parent]
    try:
        need += [pathlib.Path(sys.executable).resolve().parent, pathlib.Path(binary).parent,
                 pathlib.Path(real).parent]
    except (OSError, TypeError, ValueError):
        pass
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        need.append(pathlib.Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]))
    covered = [*dirs, "/tmp"]
    ro: list[pathlib.Path] = []
    for p in need:
        try:
            if p.exists() and ugs_builder._under(p, covered) and p not in ro:
                ro.append(p)
        except OSError:
            continue
    return files, dirs, ro, real



def _sink(kind: str, text: str = "", *, run_id: str | None = None, data: Any = None) -> None:
    """A run's event (codex_runner.PRIVATE_EVENTS): the run's last event time (the stall check), its last message (the reply's fallback) and the chat's typing line — nothing is stored."""
    if not run_id:
        return
    try:
        db.x("UPDATE runs SET last_event_at=? WHERE id=?", (db.now(), run_id))
    except Exception:
        pass
    if kind in LIVE_KINDS and run_id not in _live:
        try:
            with db._write_lock:
                db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, "
                     "'$.bot_live', 1) WHERE id=?", (run_id,))
            _live.add(run_id)
        except Exception:
            pass
    if kind == "message" and text:
        _last_text[run_id] = str(text)[-FINAL_MAX:]
    chat = _run_chat.get(run_id)
    if chat and kind in ("command", "tool", "message", "plan", "file_change"):
        eng = _engine()
        label = "typing_browser" if kind == "tool" and str(text or "").startswith("browser.") else "typing_work"
        try:
            store.typing(chat, True, words.t(eng.WORDS, label))
        except Exception:
            pass
    if kind == "error":
        log.info("bot deep run %s: %s", run_id, store.scrub(str(text or ""))[:300])


def tell_no_browser(run: dict) -> None:
    chat = bot_meta(run).get("chat_id")
    c = store.chat(chat) if chat else None
    if not c:
        return
    settings = dict(c.get("settings") or {})
    if db.now() - float(settings.get("codex_no_browser_at") or 0) < NO_BROWSER_TELL_S:
        return
    settings["codex_no_browser_at"] = db.now()
    store.update_chat(chat, settings=settings)
    lang = bot_meta(run).get("lang") or words.current_lang()
    store.add_message(chat, "bot", _w("codex_no_browser", lang), author="bot", meta={"codex_no_browser": True})


def register(run_id: str, chat_id: str | None) -> None:
    codex_runner.PRIVATE_EVENTS[run_id] = _sink
    if chat_id:
        _run_chat[run_id] = chat_id


def _forget_run(run_id: str) -> None:
    codex_runner.PRIVATE_EVENTS.pop(run_id, None)
    _run_chat.pop(run_id, None)
    _last_text.pop(run_id, None)
    _live.discard(run_id)
    ct = sys.modules.get(f"{__package__}.codex_tools")
    if ct is not None and callable(getattr(ct, "forget_run", None)):
        try:
            ct.forget_run(run_id)
        except Exception:
            pass



def _example(props: dict, required: tuple) -> str:
    ex = {}
    for k, spec in (props or {}).items():
        if k not in required and len(ex) >= 3:
            continue
        typ = (spec or {}).get("type") if isinstance(spec, dict) else None
        enum = (spec or {}).get("enum") if isinstance(spec, dict) else None
        ex[k] = "|".join(map(str, enum)) if enum else f"<{typ or 'value'}>"
    return json.dumps(ex, ensure_ascii=False)


def command_lines(ctx: tools.Ctx | None = None) -> list[str]:
    eng = _engine()
    try:
        eng._load_tools()
        importlib.import_module(f"{__package__}.codex_tools")
    except Exception:
        pass
    out = []
    for t in sorted(tools.REGISTRY.values(), key=lambda x: x.name):
        modes = tuple(m for m in t.modes if m in tools.MODES)
        if not modes:
            continue
        avail = getattr(tools, "available", None)
        if callable(avail) and not any(avail(t, ctx, m) for m in modes):
            continue
        desc = " ".join(str(t.description or "").split())
        first = desc.split(". ")[0].rstrip(".")[:220]
        only = " (background requests only)" if modes == ("task",) else " (chat turns only)" if modes == ("chat",) \
            else ""
        out.append(f"- `hcb bot {t.name} --json '{_example(t.properties, t.required)}'` — {first}{only}")
    out.append("- `hcb bot inbox` — the member's messages that arrived while you work (mark them read)")
    return out


def write_agents_md(c: dict) -> str:
    folder = chat_folder(c["id"])
    if folder is None:
        raise OSError(errno.EINVAL, "not a chat folder")
    _real_dir(CHATS_DIR)
    _real_dir(folder)
    _clear_planted(folder, FOLDER_PLANTED)
    ctx = tools.Ctx(chat_id=c["id"], mode="chat", chat_kind=c.get("kind") or "main", extra={"codex": True})
    text = store.scrub(prompts.codex_agents_md(c, command_lines(ctx)))
    try:
        old = ugs.read_in(folder, "AGENTS.md", len(text.encode()) + 1).decode("utf-8", "replace")
    except OSError:
        old = None
    if old != text:
        ugs.write_in(folder, "AGENTS.md", text)
    return text



def live_runs() -> list[dict]:
    return db.q("SELECT * FROM runs WHERE role=? AND status IN ('queued','running') ORDER BY created_at", (ROLE,))


def _unsettled(field: str, value: str) -> bool:
    meta = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    mode = f" AND COALESCE(json_extract({meta}, '$.bot.mode'), 'chat')='chat'" if field == "chat_id" else ""
    return db.q1(f"SELECT 1 AS x FROM runs WHERE role=? AND status IN ('done','failed','stopped','interrupted') "
                 f"AND created_at>? AND json_extract({meta}, '$.bot_settled') IS NULL "
                 f"AND json_extract({meta}, '$.bot.{field}')=?{mode} LIMIT 1",
                 (ROLE, db.now() - SETTLE_LOOKBACK_S, value)) is not None


def busy(chat_id: str) -> bool:
    for r in live_runs():
        b = bot_meta(r)
        if b.get("chat_id") == chat_id and b.get("mode", "chat") == "chat":
            return True
    with _lock:
        if f"chat:{chat_id}" in _settling:
            return True
    return bool(chat_id) and _unsettled("chat_id", chat_id)


def task_busy(task_id: str) -> bool:
    if any(bot_meta(r).get("task_id") == task_id for r in live_runs()):
        return True
    with _lock:
        if f"task:{task_id}" in _settling:
            return True
    return bool(task_id) and _unsettled("task_id", task_id)


def cap() -> int:
    """Deep runs of the install at once: 1 — 2 on the base and pro plans."""
    pace = _mod("pace")
    try:
        code = str((pace.plan() or {}).get("code") or "") if pace is not None else ""
    except Exception:
        code = ""
    return 2 if code.startswith("base") or code == "pro" else 1


def try_start() -> int:
    from .. import ram
    n = 0
    stopping = getattr(_engine(), "stopping", None)
    if codex_runner.SHUTTING_DOWN.is_set() or (callable(stopping) and stopping()) or paused():
        return 0
    with _start_lock:
        rows = live_runs()
        queued = sorted((r for r in rows if r["status"] == "queued"),
                        key=lambda r: 0 if bot_meta(r).get("mode", "chat") == "chat" else 1)
        if not queued:
            return 0
        busy_runs = [r for r in rows if r["status"] == "running"]
        running = len(busy_runs)
        if running >= cap():
            _yield_slot(queued, busy_runs)
        for r in queued:
            if running >= cap():
                break
            try:
                if ram.robot_start_hold()[0]:
                    break
            except Exception:
                break
            register(r["id"], bot_meta(r).get("chat_id"))
            try:
                codex_runner.start(r["id"])
            except Exception as e:
                log.warning("bot deep run %s did not start: %s", r["id"], e)
            now = (db.q1("SELECT status FROM runs WHERE id=?", (r["id"],)) or {}).get("status")
            if now == "running":
                running += 1
                n += 1
            elif now in ("failed", "stopped", "done", "interrupted"):
                settle(r["id"])
    return n


def paused() -> bool:
    """Business Builder's resource pause (resources.py: the disk or the memory is critical) is on: no deep run starts, and one it stopped waits for its end (outcome 'paused')."""
    try:
        from .. import ops
        return not ops.work_allowed()
    except Exception:
        return False


def _yield_slot(queued: list[dict], running: list[dict]) -> None:
    if not any(bot_meta(r).get("mode", "chat") == "chat" and bot_meta(r).get("user_turn") for r in queued):
        return
    from .. import ram
    try:
        if ram.robot_start_hold()[0]:
            return
    except Exception:
        return
    task = next((r for r in running if bot_meta(r).get("mode") == "task" and not _meta(r).get("bot_stop")), None)
    if task is not None:
        threading.Thread(target=_stop, args=(task, "yield", "a member's message goes first"), daemon=True,
                         name=f"bot-yield-{task['id']}").start()



def _last_of_thread(thread: str | None) -> tuple[int, int, int] | None:
    pace = _mod("pace")
    if not thread or pace is None or not hasattr(pace, "codex_last"):
        return None
    for r in db.q("SELECT id FROM runs WHERE thread_id=? AND role=? ORDER BY created_at DESC LIMIT 5", (thread, ROLE)):
        try:
            got = pace.codex_last(r["id"])
        except Exception:
            return None
        if got:
            return got
    return None


def admit(mode: str, chars: int, *, thread: str | None, user_turn: bool) -> None:
    """The run's first call through the pace (B7): admitted — only once the bucket covers that whole call (pace.admit whole=True) — or engine.Held."""
    eng = _engine()
    pace = _mod("pace")
    if pace is None or not hasattr(pace, "admit"):
        return
    model = codex_model()
    last = _last_of_thread(thread)
    body = int(chars) + CODEX_BASE_CHARS + (int(last[0] * 3.5) if last else 0)
    try:
        if hasattr(pace, "estimate_codex"):
            est = float(pace.estimate_codex(body, FIRST_OUT_TOKENS, model, last=last))
        else:
            est = float(pace.estimate([{"role": "user", "content": "x" * min(body, 400_000)}], FIRST_OUT_TOKENS,
                                      model))
    except Exception as e:
        log.warning("bot deep engine: no estimate (%s)", e)
        est = None
    kw: dict[str, Any] = {"user_turn": bool(user_turn) and mode == "chat"}
    if _accepts(pace.admit, "biased"):
        kw["biased"] = False
    if _accepts(pace.admit, "whole"):
        kw["whole"] = True
    try:
        adm = pace.admit(mode, est, **kw)
    except Exception as e:
        log.warning("bot deep engine: pace.admit failed (allowed): %s", e)
        return
    if adm is not None and not eng._ok(adm):
        raise eng._held_of(adm)
    if adm is not None and hasattr(pace, "settle"):
        try:
            if _accepts(pace.settle, "learn"):
                pace.settle(adm, None, learn=False)
            else:
                pace.settle(adm, None)
        except Exception:
            pass



def _now_local() -> str:
    try:
        return _engine()._now_local()
    except Exception:
        return ""


def _pace_block(lang: str) -> str:
    pace = _mod("pace")
    try:
        return pace.telemetry_block(lang) if pace is not None and hasattr(pace, "telemetry_block") else ""
    except Exception:
        return ""


def _memories(chat_id: str) -> str:
    try:
        from . import memory
        return memory.block(chat_id)
    except Exception:
        return ""


def _line(m: dict) -> str:
    eng = _engine()
    if m.get("role") == "user":
        return "Member: " + " ".join(str(m.get("text") or "")[:eng.MESSAGE_MAX].split())
    return eng._inbound_text(m).replace("\n", " ")


def _history(c: dict, skip: set[int]) -> list[str]:
    """A fresh conversation's view of the chat so far: its summary and its last messages (not those this turn answers, never a queued one)."""
    eng = _engine()
    out = []
    if c.get("summary"):
        out.append("Summary: " + " ".join(str(c["summary"]).split())[:eng.SUMMARY_MAX])
    rows = [m for m in store.messages(c["id"], limit=HISTORY_MESSAGES + len(skip) + 10)
            if int(m["id"]) not in skip and m.get("status") != "queued"]
    return out + _as_lines(rows[-HISTORY_MESSAGES:])


def _as_lines(rows: list[dict]) -> list[str]:
    eng = _engine()
    out = []
    for m in rows:
        x = eng._as_chat(m)
        if not x:
            continue
        who = "You" if x["role"] == "assistant" else ("Member" if m.get("role") == "user" else "")
        text = " ".join(str(x["content"] or "").split())[:600]
        out.append(f"{who}: {text}" if who else text)
    return out


def _since(c: dict, after: Any, skip: set[int]) -> list[str]:
    try:
        after = int(after)
    except (TypeError, ValueError):
        return []
    rows = [m for m in store.messages(c["id"], limit=HISTORY_MESSAGES + len(skip) + 10)
            if int(m["id"]) > after and int(m["id"]) not in skip and m.get("status") != "queued"
            and not any((m.get("meta") or {}).get(k) for k in ("paced", "error", "queue_wait"))]
    return _as_lines(rows[-HISTORY_MESSAGES:])


def _resume_line(pending: dict | None, thread: str | None) -> str:
    why = (pending or {}).get("why")
    if not why or not thread:
        return ""
    if why == "restart":
        from .. import orchestrator
        return orchestrator.RESTART_RESUME_PROMPT
    if why == "paused":
        return WORDS["resume_paused"]
    return WORDS["resume_held"] if why == "held" else WORDS["resume_error"]


def turn_prompt(c: dict, lang: str, fresh: list[int], thread: str | None, pending: dict | None = None) -> str:
    msgs = [m for m in (store.message(i) for i in fresh) if m]
    skip = set(fresh) | set(_ids((pending or {}).get("inbound")))
    seen = (c.get("settings") or {}).get("codex_seen") if isinstance(c.get("settings"), dict) else None
    text = prompts.codex_turn_prompt(
        lang=lang, now_local=_now_local(), pace_block=_pace_block(lang), memories=_memories(c["id"]),
        open_work=_engine()._open_work(c["id"]), history=_since(c, seen, skip) if thread else _history(c, skip),
        messages=[_line(m) for m in msgs], resume=_resume_line(pending, thread))
    return store.scrub(text)


def _hold_chat(chat_id: str, lang: str, h: Any, *, member: bool, pending: dict | None) -> None:
    eng = _engine()
    now = db.now()
    resume = h.resume_at if getattr(h, "resume_at", None) and h.resume_at > now else now + eng.HELD_DEFAULT_S
    c = store.chat(chat_id) or {}
    settings = dict(c.get("settings") or {})
    settings["held_free"] = not member
    if pending is not None:
        settings["codex_pending"] = pending
    store.update_chat(chat_id, resume_at=resume, settings=settings)
    if member and not eng._flag_since_user(chat_id, "paced"):
        said = words.t(eng.WORDS, "requests_out", lang, when=words.when(resume, lang)) \
            if getattr(h, "code", "") == "requests_out" else eng._held_words(h, lang)
        store.add_message(chat_id, "bot", said, author="bot",
                          meta={"paced": True, "code": getattr(h, "code", ""), "resume_at": resume})
        eng._maybe_upgrade(chat_id, lang)


def run_turn(chat_id: str) -> None:
    eng = _engine()
    if not chat_id or eng.stopping():
        return
    try:
        if not store.claim_chat(chat_id):
            return
    except Exception as e:
        log.warning("bot chat %s not claimed: %s", chat_id, e)
        return
    lang = words.current_lang()
    rid = None
    msgs: list[dict] = []
    try:
        c = store.chat(chat_id)
        if not c or c.get("status") != "active" or busy(chat_id):
            return
        settings = dict(c.get("settings") or {})
        pending = settings.get("codex_pending") if isinstance(settings.get("codex_pending"), dict) else None
        msgs = store.queued(chat_id)
        now = db.now()
        member_new = any(m.get("role") == "user" for m in msgs)
        if pending and c.get("resume_at") and float(c["resume_at"]) > now and not member_new:
            return
        if not msgs and not pending:
            return
        user_turn = member_new or bool((pending or {}).get("user_turn"))
        turn_id = str((pending or {}).get("turn_id") or f"{chat_id}:{msgs[0]['id']}")
        new_ids = [int(m["id"]) for m in msgs]
        inbound = list(dict.fromkeys([*_ids((pending or {}).get("inbound")), *new_ids]))
        fresh = list(dict.fromkeys([*_ids((pending or {}).get("fresh")), *new_ids]))
        thread = valid_thread(settings.get("codex_thread"))
        prompt = turn_prompt(c, lang, fresh, thread, pending)
        agents = write_agents_md(c)
        try:
            admit("chat", len(prompt) + len(agents), thread=thread, user_turn=user_turn)
        except eng.Held as h:
            _hold_chat(chat_id, lang, h, member=user_turn, pending=pending)
            return
        meta = {"bot": {"chat_id": chat_id, "task_id": None, "mode": "chat", "user_turn": bool(user_turn),
                        "turn_id": turn_id, "lang": lang, "inbound": inbound, "fresh": fresh,
                        "restarts": int((pending or {}).get("restarts") or 0)}}
        rid = codex_runner.new_run(None, kind="subtask", role=ROLE, runtime=ROLE, title=TITLE, prompt=prompt,
                                   thread_id=thread, meta=meta)
        register(rid, chat_id)
        if new_ids:
            store.mark_seen(new_ids)
            for mid in new_ids:
                store.update_meta(mid, codex_run=rid)
        settings = dict((store.chat(chat_id) or {}).get("settings") or {})
        settings.pop("codex_pending", None)
        settings.pop("held_free", None)
        store.update_chat(chat_id, settings=settings, resume_at=None)
        try:
            store.typing(chat_id, True, words.t(eng.WORDS, "typing_think", lang))
        except Exception:
            pass
    except Exception as e:
        if rid is None and msgs:
            try:
                store.mark_seen([m["id"] for m in msgs])
                eng._on_error(chat_id, lang, msgs, e)
            except Exception as e2:
                log.warning("failed deep turn of %s not recorded: %s", chat_id, e2)
        else:
            log.warning("deep turn of %s failed after its run was queued: %s", chat_id, e)
    finally:
        try:
            store.release_chat(chat_id)
        except Exception:
            pass
    if rid:
        try_start()



def owns_task(task_id: str) -> bool:
    """Whether the deep engine runs this task: kind 'deep', or a task of a chat that chose it — relabelled 'deep' (B1)."""
    tk = store.task(task_id) if isinstance(task_id, str) else None
    if not tk:
        return False
    c = store.chat(tk["chat_id"])
    want = tk.get("kind") == "deep" or chosen(c) == "codex"
    if not want:
        return False
    if not available()[0]:
        if tk.get("kind") == "deep":
            db.x("UPDATE bot_tasks SET kind='task', updated_at=? WHERE id=? AND kind='deep'", (db.now(), task_id))
        return False
    if tk.get("kind") != "deep" and tk.get("status") == "queued":
        db.x("UPDATE bot_tasks SET kind='deep', updated_at=? WHERE id=? AND status='queued'", (db.now(), task_id))
    return True


def _turn_before(tk: dict, now: float) -> bool:
    created = float(tk.get("created_at") or 0)
    if not created or now - created > PARENT_WAIT_S or tk.get("started_at"):
        return False
    for r in live_runs():
        b = bot_meta(r)
        if b.get("chat_id") == tk.get("chat_id") and b.get("mode", "chat") == "chat" \
                and float(r.get("created_at") or 0) <= created:
            return True
    meta = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    return db.q1(f"SELECT 1 AS x FROM runs WHERE role=? AND status IN ('done','failed','stopped','interrupted') "
                 f"AND created_at>? AND created_at<=? AND json_extract({meta}, '$.bot_settled') IS NULL "
                 f"AND json_extract({meta}, '$.bot.chat_id')=? "
                 f"AND COALESCE(json_extract({meta}, '$.bot.mode'), 'chat')='chat' LIMIT 1",
                 (ROLE, created - SETTLE_LOOKBACK_S, created, tk.get("chat_id"))) is not None


def next_tasks(limit: int = 2, now: float | None = None) -> list[str]:
    """Queued 'deep' tasks due now (tasks.next_runnable lists only kind 'task'), oldest first — not one whose chat turn that started it is still to reply (_turn_before)."""
    now = float(now if now is not None else db.now())
    rows = db.q("SELECT id FROM bot_tasks WHERE status='queued' AND kind='deep' AND (resume_at IS NULL OR "
                "resume_at<=?) ORDER BY created_at, id LIMIT ?", (now, max(0, min(int(limit or 0), 50))))
    out = []
    for r in rows:
        if task_busy(r["id"]):
            continue
        tk = store.task(r["id"]) or {}
        if tk and _turn_before(tk, now):
            continue
        out.append(r["id"])
    return out


def task_prompt(tk: dict, c: dict, lang: str, thread: str | None) -> str:
    eng = _engine()
    meta = tk.get("meta") or {}
    why = meta.get("codex_resume")
    resume = ""
    if thread:
        if why == "restart":
            from .. import orchestrator
            resume = orchestrator.RESTART_RESUME_PROMPT
        elif why == "held":
            resume = WORDS["resume_held"]
        elif why == "error":
            resume = WORDS["resume_error"]
        elif why == "paused":
            resume = WORDS["resume_paused"]
        else:
            resume = WORDS["resume_task"]
    return store.scrub(prompts.codex_task_prompt(lang=lang, now_local=_now_local(), pace_block=_pace_block(lang),
                                                 memories=_memories(c["id"]), brief=eng._task_brief(tk, c),
                                                 resume=resume))


def _hold_task(task_id: str, h: Any) -> None:
    eng = _engine()
    resume = h.resume_at if getattr(h, "resume_at", None) and h.resume_at > db.now() else db.now() + eng.HELD_DEFAULT_S
    tk_mod = _mod("tasks")
    fn = getattr(tk_mod, "hold", None) if tk_mod else None
    if callable(fn):
        fn(task_id, resume, getattr(h, "code", "") or "paced")
    else:
        store.claim_task(task_id, ("running",), "paced", resume_at=resume)
    eng._merge_meta(task_id, paced_code=getattr(h, "code", ""), codex_resume="held")


def run_task(task_id: str) -> None:
    """One run of a deep background request: claimed queued → running, its first call admitted, its run queued on the task's thread."""
    eng = _engine()
    lang = words.current_lang()
    if eng.stopping():
        return
    try:
        tk = store.task(task_id)
        if not tk or tk["status"] != "queued" or task_busy(task_id):
            return
        now = db.now()
        if (tk.get("resume_at") or 0) > now + 1:
            return
        if _turn_before(tk, now):
            return
        if not store.claim_task(task_id, ("queued",), "running", started_at=now, resume_at=None):
            return
    except Exception as e:
        log.warning("bot deep task %s not claimed: %s", task_id, e)
        return
    rid = None
    try:
        tk = store.task(task_id) or tk
        c = store.chat(tk["chat_id"])
        if not c:
            eng._fail_task(task_id, "its chat is gone", lang)
            return
        meta = tk.get("meta") or {}
        thread = valid_thread(meta.get("codex_thread"))
        prompt = task_prompt(tk, c, lang, thread)
        agents = write_agents_md(c)
        try:
            admit("task", len(prompt) + len(agents), thread=thread, user_turn=False)
        except eng.Held as h:
            _hold_task(task_id, h)
            return
        runs_done = int(meta.get("runs_done") or 0)
        rmeta = {"bot": {"chat_id": c["id"], "task_id": task_id, "mode": "task", "user_turn": False,
                         "turn_id": f"{task_id}:{runs_done}:0", "lang": lang}}
        rid = codex_runner.new_run(None, kind="subtask", role=ROLE, runtime=ROLE, title=TITLE, prompt=prompt,
                                   thread_id=thread, meta=rmeta)
        register(rid, c["id"])
        eng._merge_meta(task_id, codex_run=rid, codex_resume=None)
        try:
            title = " ".join(str(tk.get("title") or "").split())[:60]
            store.typing(c["id"], True, words.t(eng.WORDS, "typing_task", lang, title=title))
        except Exception:
            pass
    except Exception as e:
        if rid is None:
            _task_error(task_id, e, lang)
        else:
            log.warning("deep task %s failed after its run was queued: %s", task_id, e)
    if rid:
        try_start()


def _task_error(task_id: str, e: Any, lang: str) -> None:
    eng = _engine()
    try:
        meta = (store.task(task_id) or {}).get("meta") or {}
        n = int(meta.get("errors") or 0) + 1
        eng._merge_meta(task_id, errors=n, last_error=store.scrub(f"{type(e).__name__}: {e}"
                                                                  if isinstance(e, BaseException) else str(e))[:300],
                        codex_resume="error")
        if n >= eng.TASK_MAX_ERRORS:
            eng._fail_task(task_id, words.t(eng.WORDS, "task_failed_errors", lang), lang)
        else:
            store.claim_task(task_id, ("running",), "queued", resume_at=db.now() + eng.TASK_ERROR_RETRY_S * n)
    except Exception as e2:
        log.warning("failed deep task %s not recorded: %s", task_id, e2)



_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")
_HTTP = re.compile(r"\b(40[23])\b")
ENDED = ("done", "failed", "stopped", "interrupted")


def _resume_of(err: str) -> float | None:
    import datetime as dt
    for m in _ISO.finditer(err or ""):
        s = m.group(0).replace(" ", "T").replace("Z", "+00:00")
        try:
            v = dt.datetime.fromisoformat(s)
        except ValueError:
            continue
        if v.tzinfo is None:
            v = v.replace(tzinfo=dt.timezone.utc)
        return v.timestamp()
    return None


def outcome(run: dict) -> tuple[str, float | None, str]:
    """(kind, resume_at, code) of an ended run: done | cap | cancel | yield | engine | restart | paused | stopped | held | budget | error."""
    meta = _meta(run)
    st = run.get("status")
    why = meta.get("bot_stop")
    if st == "done":
        return "done", None, ""
    if why in ("cap", "cancel", "yield", "engine"):
        return str(why), None, ""
    if why == "stall":
        return "error", None, "stall"
    if st == "interrupted" or meta.get("app_stop"):
        return "restart", None, ""
    err = str(run.get("error") or "")
    if st == "stopped" and not why:
        from .. import resources
        return ("paused" if err.strip() == resources.STOP_REASON else "stopped"), None, ""
    low = err.lower()
    code = "bot_budget_used" if "bot_budget_used" in low else "bot_paced" if "bot_paced" in low else \
        "requests_out" if "requests_out" in low else ""
    http = _HTTP.search(err)
    if not code and http and http.group(1) == "403" and "/api/agent/llm/" in err:
        code = "bot_paced"
    if code:
        return "held", _resume_of(err), code
    if (http and http.group(1) == "402") or meta.get("budget_error"):
        return "budget", None, "budget"
    return "error", None, "error"


def _pace_resume(code: str) -> float | None:
    if code != "bot_paced":
        return None
    pace = _mod("pace")
    try:
        v = (pace.status() or {}).get("resume_at") if pace is not None and hasattr(pace, "status") else None
        v = float(v) if v else None
    except Exception:
        return None
    return v if v and v > db.now() else None


def final_text(run: dict) -> str:
    """The run's final message: the `-o` file (no link followed anywhere on the way, at most FINAL_MAX bytes), else the last message event this process saw."""
    home = home_of(bot_meta(run).get("chat_id"))
    text = ""
    if home is not None:
        try:
            text = ugs.read_in(home, f"{LAST}/{run['id']}.md", FINAL_MAX).decode("utf-8", "replace").strip()
        except OSError:
            text = ""
        _remove_in(home / LAST, f"{run['id']}.md")
    return text or _last_text.get(run["id"], "").strip()


def _claim_settle(run_id: str) -> bool:
    meta = "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"
    return codex_runner.claim(
        f"UPDATE runs SET meta=json_set({meta}, '$.bot_settled', ?) WHERE id=? AND role=? AND status IN "
        f"('done','failed','stopped','interrupted') AND json_extract({meta}, '$.bot_settled') IS NULL",
        (db.now(), run_id, ROLE))


def settle(run_id: str) -> bool:
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    b = bot_meta(run)
    keys = {f"task:{b['task_id']}" if b.get("mode") == "task" and b.get("task_id") else f"chat:{b.get('chat_id')}"}
    with _lock:
        _settling.update(keys)
    try:
        return _settle(run_id, b)
    finally:
        with _lock:
            _settling.difference_update(keys)


def _settle(run_id: str, b: dict) -> bool:
    if not _claim_settle(run_id):
        return False
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    try:
        from .. import agent_api
        agent_api.revoke_scoped(run_id=run_id)
    except Exception as e:
        log.warning("bot deep run %s: token not revoked: %s", run_id, e)
    ugs._jail_runs.discard(run_id)
    pace = _mod("pace")
    if pace is not None and hasattr(pace, "forget_codex"):
        try:
            pace.forget_codex(run_id)
        except Exception:
            pass
    eng = _engine()
    eng._release_browser(f"task:{b['task_id']}" if b.get("task_id") else f"chat:{b.get('chat_id')}")
    try:
        if b.get("mode") == "task" and b.get("task_id"):
            _settle_task(run, b)
        elif b.get("chat_id"):
            _settle_chat(run, b)
    except Exception as e:
        log.warning("bot deep run %s not settled: %s", run_id, e, exc_info=True)
    finally:
        if b.get("chat_id"):
            try:
                store.typing(b["chat_id"], False)
            except Exception:
                pass
        _forget_run(run_id)
        store.wake()
    return True


def _delivered(run: dict) -> bool:
    return bool(run.get("pid")) and bool(valid_thread(run.get("thread_id"))) and bool(_meta(run).get("bot_live"))


def _post_final(chat_id: str, text: str, meta: dict, *, thread_saw: bool) -> dict | None:
    m = store.add_message(chat_id, "bot", text, author="bot", meta=meta)
    if thread_saw and m and m.get("id"):
        s = dict((store.chat(chat_id) or {}).get("settings") or {})
        s["codex_seen"] = int(m["id"])
        store.update_chat(chat_id, settings=s)
    return m


def _settle_chat(run: dict, b: dict) -> None:
    eng = _engine()
    chat_id = b["chat_id"]
    c = store.chat(chat_id)
    if not c:
        return
    lang = b.get("lang") or words.current_lang()
    inbound = _ids(b.get("inbound"))
    left = [m["id"] for m in store.queued(chat_id) if int(m["id"]) in inbound]
    if left:
        store.mark_seen(left)
        for mid in left:
            store.update_meta(mid, codex_run=run["id"])
    msgs = [m for m in (store.message(i) for i in inbound) if m]
    member = bool(b.get("user_turn"))
    kind, resume, code = outcome(run)
    settings = dict(c.get("settings") or {})
    thread = valid_thread(run.get("thread_id"))
    delivered = _delivered(run)
    if thread and delivered:
        settings["codex_thread"] = thread
    pending = {"turn_id": b.get("turn_id"), "user_turn": member, "inbound": inbound,
               "fresh": [] if delivered else _ids(b.get("fresh")), "restarts": int(b.get("restarts") or 0)}
    saw = bool(thread and delivered)
    if kind in ("done", "cap"):
        text = final_text(run) if kind == "done" else ""
        reply = eng._brief(text) if text else words.t(eng.WORDS, "step_cap", lang) if kind == "cap" else \
            _w("codex_no_reply", lang)
        settings.pop("codex_pending", None)
        settings["turn_errors"] = 0
        store.update_chat(chat_id, settings=settings)
        _post_final(chat_id, reply, {"final": True, "turn": b.get("turn_id"), "run": run["id"]}, thread_saw=saw)
        eng._after_turn(chat_id, msgs, reply)
        eng._maybe_upgrade(chat_id, lang)
        return
    if kind == "cancel":
        settings.pop("codex_pending", None)
        store.update_chat(chat_id, settings=settings)
        return
    if kind == "engine":
        settings.pop("codex_pending", None)
        store.update_chat(chat_id, settings=settings, resume_at=None)
        _requeue_for_chat(inbound)
        return
    if kind == "stopped":
        settings.pop("codex_pending", None)
        settings.pop("held_free", None)
        store.update_chat(chat_id, settings=settings, resume_at=None)
        _post_final(chat_id, _w("stopped", lang), {"final": True, "stopped": True, "turn": b.get("turn_id"),
                                                   "run": run["id"]}, thread_saw=saw)
        return
    if kind == "paused":
        settings["codex_pending"] = {**pending, "why": "paused"}
        store.update_chat(chat_id, settings=settings, resume_at=None)
        return
    if kind in ("held", "budget"):
        if kind == "budget":
            resume = db.now() + eng.BUDGET_RETRY_S
        elif resume is None:
            resume = _pace_resume(code)
        store.update_chat(chat_id, settings=settings)
        _hold_chat(chat_id, lang, eng.Held(resume_at=resume, code=code), member=member,
                   pending={**pending, "why": "held"})
        return
    if kind == "restart":
        n = pending["restarts"] + 1
        if n > RESTARTS_MAX:
            settings.pop("codex_pending", None)
            store.update_chat(chat_id, settings=settings)
            store.add_message(chat_id, "bot", words.t(eng.WORDS, "error_gave_up", lang), author="bot",
                              meta={"error": True, "final": True, "turn": b.get("turn_id"), "run": run["id"]})
            return
        settings["codex_pending"] = {**pending, "why": "restart", "restarts": n}
        store.update_chat(chat_id, settings=settings, resume_at=None)
        return
    if not available(force=True)[0]:
        settings.pop("codex_pending", None)
        store.update_chat(chat_id, settings=settings, resume_at=None)
        _requeue_for_chat(inbound)
        return
    if thread and not delivered and settings.get("codex_thread") == thread:
        settings.pop("codex_thread", None)
        settings.pop("codex_seen", None)
    n = int(settings.get("turn_errors") or 0) + 1
    if n >= eng.MAX_TURN_ERRORS:
        settings.pop("codex_pending", None)
        settings.pop("held_free", None)
        settings["turn_errors"] = 0
        store.update_chat(chat_id, settings=settings, resume_at=None)
        store.add_message(chat_id, "bot", words.t(eng.WORDS, "error_gave_up", lang), author="bot",
                          meta={"error": True, "final": True, "turn": b.get("turn_id"), "run": run["id"]})
        return
    settings["turn_errors"] = n
    settings["held_free"] = not member
    settings["codex_pending"] = {**pending, "why": "error"}
    backoff = min(eng.ERROR_BACKOFF_S * 2 ** (n - 1), eng.ERROR_BACKOFF_MAX_S)
    store.update_chat(chat_id, settings=settings, resume_at=db.now() + backoff)
    if member and not eng._flag_since_user(chat_id, "error"):
        store.add_message(chat_id, "bot", words.t(words.WORDS, "error_turn", lang), author="bot",
                          meta={"error": True})


def _settle_task(run: dict, b: dict) -> None:
    eng = _engine()
    task_id = b["task_id"]
    tk = store.task(task_id)
    if not tk:
        return
    lang = b.get("lang") or words.current_lang()
    kind, resume, code = outcome(run)
    meta = dict(tk.get("meta") or {})
    thread = valid_thread(run.get("thread_id"))
    upd: dict[str, Any] = {}
    delivered = _delivered(run)
    if thread and delivered:
        upd["codex_thread"] = thread
    elif thread and kind == "error" and meta.get("codex_thread") == thread:
        upd["codex_thread"] = None
    if kind not in ("restart", "paused", "yield"):
        upd["runs_done"] = int(meta.get("runs_done") or 0) + 1
    if upd:
        eng._merge_meta(task_id, **upd)
    status = (store.task(task_id) or {}).get("status")
    if kind in ("paused", "yield"):
        eng._merge_meta(task_id, codex_resume="paused" if kind == "paused" else None)
        if status == "running":
            store.claim_task(task_id, ("running",), "queued", resume_at=None)
        return
    if kind == "stopped" and status in ("running", "queued"):
        tk_mod = _mod("tasks")
        cancel = getattr(tk_mod, "cancel", None) if tk_mod else None
        ended = cancel(task_id) if callable(cancel) else \
            store.claim_task(task_id, ("running", "queued"), "cancelled", finished_at=db.now(), resume_at=None)
        if ended:
            store.add_message(tk.get("chat_id") or "", "bot", _w("task_stopped", lang, title=tk.get("title") or ""),
                              author="bot", task_id=task_id, meta={"task_result": True, "stopped": True})
        return
    if kind == "restart":
        n = int(meta.get("codex_restarts") or 0) + 1
        eng._merge_meta(task_id, codex_restarts=n, codex_resume="restart")
        if status not in ("running", "queued"):
            return
        if n > RESTARTS_MAX:
            if status == "queued":
                store.claim_task(task_id, ("queued",), "running")
            eng._fail_task(task_id, words.t(eng.WORDS, "task_failed_errors", lang), lang)
            return
        store.claim_task(task_id, ("running",), "queued", resume_at=None)
        return
    if status != "running":
        return
    if kind == "done":
        text = final_text(run)
        eng._finish_with_text(task_id, text or _w("codex_no_reply", lang))
        eng._merge_meta(task_id, codex_restarts=0, errors=0)
    elif kind == "cap":
        tk_mod = _mod("tasks")
        fn = getattr(tk_mod, "continue_later", None) if tk_mod else None
        fn(task_id) if callable(fn) else eng._continue_later(task_id, lang)
    elif kind in ("held", "budget"):
        if kind == "budget":
            resume = db.now() + eng.BUDGET_RETRY_S
        elif resume is None:
            resume = _pace_resume(code)
        _hold_task(task_id, eng.Held(resume_at=resume, code=code))
    elif kind == "cancel":
        return
    elif not available(force=True)[0]:
        db.x("UPDATE bot_tasks SET kind='task', updated_at=? WHERE id=?", (db.now(), task_id))
        store.claim_task(task_id, ("running",), "queued", resume_at=None)
    else:
        _task_error(task_id, run.get("error") or code, lang)


def _on_finish(run_id: str) -> None:
    """codex_runner.on_finish: one of these runs ended — settled now (the loop's tick is the fallback)."""
    r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
    if not r or r.get("role") != ROLE:
        return
    settle(run_id)


codex_runner.on_finish(_on_finish)



def _requeue_for_chat(ids: list[int]) -> None:
    """Messages a deep turn took back to the queue for the chat engine (their codex_run mark cleared: a later restart's recover must treat them as the chat engine's)."""
    for mid in ids:
        m = store.message(mid)
        if m and (m.get("meta") or {}).get("codex_run"):
            store.update_meta(mid, codex_run=None)
    store.requeue(ids)


def _fallback(c: dict) -> None:
    """A chat waiting on a deep turn whose engine is not available any more (or not chosen): its messages go back to the queue for the chat engine."""
    settings = dict(c.get("settings") or {})
    p = settings.pop("codex_pending", None)
    if isinstance(p, dict):
        _requeue_for_chat(_ids(p.get("inbound")))
    store.update_chat(c["id"], settings=settings)


def due_chats(now: float | None = None) -> list[str]:
    """Chats with a deep turn waiting (settings.codex_pending — held, backing off or interrupted): the loop submits them like a chat with queued messages (its resume_at check decides when)."""
    out = []
    for c in store.chats():
        p = (c.get("settings") or {}).get("codex_pending")
        if not isinstance(p, dict):
            continue
        if busy(c["id"]):
            continue
        if engine_of(c) != "codex":
            _fallback(c)
            continue
        out.append(c["id"])
    return out


def _tell_queued(run: dict, b: dict) -> None:
    from .. import ram
    try:
        held = bool(ram.robot_start_hold()[0])
    except Exception:
        held = False
    key = "wait_paused" if paused() else "wait_memory" if held else "wait_busy"
    with db._write_lock:
        db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.bot_queue_told', "
             "?) WHERE id=?", (key, run["id"]))
    try:
        store.add_message(b["chat_id"], "bot", _w(key, b.get("lang")), author="bot",
                          meta={"queue_wait": key, "run": run["id"]})
    except Exception as e:
        log.warning("bot deep run %s: queue line not posted: %s", run["id"], e)


def _stop(run: dict, why: str, reason: str) -> None:
    with db._write_lock:
        db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.bot_stop', ?) "
             "WHERE id=?", (why, run["id"]))
    codex_runner.stop(run["id"], reason)
    if run.get("status") == "queued":
        settle(run["id"])


def _watch(now: float) -> None:
    """Stop a run that went silent, ran past its time, or whose chat or task no longer wants it."""
    for r in live_runs():
        b = bot_meta(r)
        if b.get("mode") == "task" and b.get("task_id"):
            tk = store.task(b["task_id"]) or {}
            st = tk.get("status")
            if st == "cancelled" or not tk:
                _stop(r, "cancel", "the request was cancelled")
                continue
            if st != "running" and now - float(tk.get("updated_at") or now) > TASK_GRACE_S:
                _stop(r, "cancel", "the request ended")
                continue
        else:
            c = store.chat(b.get("chat_id") or "")
            if not c or c.get("status") != "active":
                _stop(r, "cancel", "the chat was archived")
                continue
            if r["status"] == "queued":
                if engine_of(c) != "codex":
                    _stop(r, "engine", "the chat is on the quick engine now")
                    continue
                if b.get("user_turn") and not _meta(r).get("bot_queue_told") \
                        and now - float(r.get("created_at") or now) > QUEUE_NOTE_S:
                    _tell_queued(r, b)
        if r["status"] != "running":
            continue
        started = float(r.get("started_at") or now)
        limit = TASK_RUN_MAX_S if b.get("mode") == "task" else CHAT_RUN_MAX_S
        if now - started > limit:
            _stop(r, "cap", "deep mode's time for one run is used")
            continue
        quiet = now - float(r.get("last_event_at") or started)
        if quiet > STALL_S and codex_runner.is_running(r["id"]):
            _stop(r, "stall", f"stalled: no events for {int(quiet // 60)} min")


def _settle_pass(now: float) -> int:
    rows = db.q("SELECT id FROM runs WHERE business_id IS NULL AND created_at>? AND role=? AND status IN "
                "('done','failed','stopped','interrupted') AND meta NOT LIKE '%\"bot_settled\"%'",
                (now - SETTLE_LOOKBACK_S, ROLE))
    mine = codex_runner.tracked()
    return sum(1 for r in rows if r["id"] not in mine and settle(r["id"]))


def tick(now: float | None = None) -> None:
    now = float(now if now is not None else time.time())
    try:
        if now - _last_pass["settle"] >= SETTLE_EVERY_S or now < _last_pass["settle"]:
            _last_pass["settle"] = now
            _settle_pass(now)
        _watch(now)
        try_start()
    except Exception as e:
        log.warning("bot deep engine tick failed: %s", e, exc_info=True)


def held_by_run(meta: Any) -> bool:
    m = db.jload(meta, {}) if isinstance(meta, str) else meta
    rid = m.get("codex_run") if isinstance(m, dict) else None
    return bool(rid) and db.q1("SELECT 1 AS x FROM runs WHERE id=? AND role=?", (str(rid), ROLE)) is not None
