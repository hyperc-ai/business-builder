from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any, NamedTuple

import anyio
import httpx
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from . import caller, codex_runner, config, db, events, ugs, ugs_prompts

router = APIRouter()

ROLE = "ugs_builder"
LIVE = ("queued", "running")
ENDED = ("done", "failed", "stopped", "interrupted")
SMOKE_WAIT_S = 30.0
PROMPT_MAX = 8000
GIT_NAME, GIT_EMAIL = "HyperC Business Builder", "builder@hyperc.invalid"
GIT_DIRS = "ugs-git"
APP_COMMIT = "ugs(app): "
ASIDE = APP_COMMIT + "the builder's change set aside until the member settled its Passwords & Keys"
ASIDE_RE = re.compile(r" \[([0-9a-f]{7,64}(?: [0-9a-f]{7,64})*)\]$")
PROCESSING_STALE_S = 1800
KEEP_ENV = {"HCB_URL", "HCB_RUN", "HCB_PYTHON", "HCB_HOME", "HCB_LLM_API_KEY", "HCB_AGENT_TOKEN", "HCB_UGS_LOCAL",
            "HCB_BUSINESS"}

WORDS = {
    "busy": "A builder already works on {local} — wait for it, or stop it.",
    "refused": "This workspace cannot isolate the service builder (its sandbox, bubblewrap, does not start) — HyperC "
               "has to fix that first. Nothing was started.",
    "open": "No sandbox on this computer: the service builder runs WITHOUT isolation, with your own user's rights.",
    "queued": "The builder starts on {local} — follow it below.",
    "stopped": "The builder on {local} was stopped.",
    "none": "No builder works on {local}.",
    "prompt": "Say what the service should do (or what to change).",
    "done_ok": "The service builder finished “{local}”: {summary}",
    "asks": "The service builder on “{local}” stopped and asks you: {summary}",
    "needs_you": "The service builder changed “{local}”, and its change waits for you: {what} (Create & Earn → "
                 "Services). Until then “{local}” stays on the code before; the app applies and checks the change "
                 "once that is done.",
    "says": " The builder says: {summary}",
    "approved_ok": "“{local}”: the builder's change was applied and passed its checks.",
    "result": {"checked": "checked", "no_change": "nothing changed", "reverted": "undone — it failed its checks",
               "needs_you": "waits for you", "not_started": "did not start", "error": "needs a look",
               "undone": "dropped by you"},
    "asked": "The builder asks you",
    "waiting_change": "the builder's change that waits for you",
    "dropped": "The change that waited was dropped — the service is as it was.",
    "aside_failed": "the change needs Passwords & Keys you have yet to settle, and the app could not set it aside — "
                    "the service will not start on it: Undo last change, or approve them under the service",
    "aside_bell": "The service builder's change to “{local}”: {why}.",
    "reapply_failed": "the folder changed since the builder's change was set aside, so it could not be applied "
                      "again — ask the builder again",
    "reapply_bell": "“{local}”: the builder's change could not be applied after your approval (the folder changed "
                    "since) — ask the builder again.",
    "retake_failed": "The change that waits for you could not be taken up again for the builder (the folder changed "
                     "since) — drop it with Undo, then ask the builder again.",
    "not_undone": "and the app could not undo it by itself: use Undo last change, or ask the builder again",
    "revert_failed": "The service builder's change to “{local}” failed its checks ({why}) — and it could not be "
                     "undone automatically. Open Create & Earn → Services: Undo last change, or ask the builder "
                     "again.",
    "reverted": "The service builder's change to “{local}” failed its checks ({why}) — it was undone and the "
                "service restarted on the code before.",
    "not_started": "The service builder on “{local}” could not start: {why}",
    "no_git": "git is not installed here: no history, so no Undo.",
    "folder": "the run's folder is not a service folder",
    "checking": "The app is still checking the builder's last change to {local} — try again in a moment.",
    "kept_stopped": "it was stopped before the builder's run",
    "send_text": " Its description or keywords are new — HyperC shows them once you send them (Send the new "
                 "description to HyperC, under the service).",
    "price_bell": " Its new price waits for you: Publish this price, under the service (a new id — HyperC asks you "
                  "to confirm).",
    "reports": "it reports it cannot serve: “{why}”",
    "reports_now": "it reports it cannot serve: “{why}” — it could before this change",
    "reports_bell": " The app's check: {what}.",
}


class JailRefused(Exception):
    """The builder cannot be isolated on this cloud workspace: its run is not started (codex_runner.spawn)."""



def git_dir(folder: pathlib.Path | str) -> pathlib.Path:
    return config.HOME / GIT_DIRS / f"{pathlib.Path(folder).name}.git"


def _git_home() -> pathlib.Path:
    h = config.HOME / GIT_DIRS / ".home"
    h.mkdir(parents=True, exist_ok=True)
    return h


_GIT_SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "-c", "core.pager=cat", "-c", "submodule.recurse=false", "-c", "diff.ignoreSubmodules=all",
             "-c", "status.submoduleSummary=false", "-c", "protocol.allow=never", "-c", "commit.gpgsign=false",
             "-c", f"user.name={GIT_NAME}", "-c", f"user.email={GIT_EMAIL}")


def git(folder: pathlib.Path | str, *args: str, check: bool = True) -> str | None:
    """`git` on the service's history (git_dir, the folder its work tree) as the app — the output, or None when git is missing or (check) it failed."""
    home = _git_home()
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "XDG_CONFIG_HOME": str(home),
           "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
    try:
        p = subprocess.run(["git", "-C", str(folder), "--git-dir", str(git_dir(folder)), "--work-tree", str(folder),
                            *_GIT_SAFE, *args], capture_output=True, text=True, errors="replace", timeout=60,
                           env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if check and p.returncode != 0:
        return None
    return p.stdout


def head(folder: pathlib.Path | str) -> str | None:
    out = git(folder, "rev-parse", "HEAD")
    return out.strip() if out else None


def commit(folder: pathlib.Path | str, message: str) -> str | None:
    """Commit everything the history keeps (ugs.GITIGNORE leaves data and the app's files out) — the new commit, or None when nothing changed (or no git)."""
    if git(folder, "add", "-A") is None:
        return None
    if not (git(folder, "status", "--porcelain", "--ignore-submodules=all") or "").strip():
        return None
    if git(folder, "commit", "-q", "-m", message) is None:
        return None
    return head(folder)


def commit_app(folder: pathlib.Path | str, message: str, paths: list[str]) -> str | None:
    if not message.startswith(APP_COMMIT):
        message = APP_COMMIT + message
    if git(folder, "add", "--", *paths) is None:
        return None
    if not (git(folder, "diff", "--cached", "--name-only", "--", *paths) or "").strip():
        return None
    if git(folder, "commit", "-q", "-m", message, "--", *paths) is None:
        return None
    return head(folder)


def git_init(folder: pathlib.Path | str, message: str) -> str | None:
    git_dir(folder).parent.mkdir(parents=True, exist_ok=True)
    if git(folder, "init", "-q") is None:
        return None
    return commit(folder, message)


def reset_history(folder: pathlib.Path | str) -> None:
    """A new service of a name an older one had: its history starts again."""
    shutil.rmtree(git_dir(folder), ignore_errors=True)


def diff_stat(folder: pathlib.Path | str, a: str | None, b: str | None) -> str:
    if not a or not b or a == b:
        return ""
    return (git(folder, "diff", "--stat", a, b) or "").strip()[-3000:]


def last_change(folder: pathlib.Path | str) -> dict | None:
    out = git(folder, "log", "-200", "--format=%H%x00%s%x00%ct%x00%P")
    aside: set[str] = set()
    for line in (out or "").splitlines():
        sha, msg, at, parents = (line.split("\x00") + ["", "", "", ""])[:4]
        if not parents.strip():
            return None
        if msg.startswith(APP_COMMIT):
            m = ASIDE_RE.search(msg) if msg.startswith(ASIDE) else None
            if m:
                aside.update(m.group(1).split())
            continue
        if sha in aside:
            continue
        return {"sha": sha, "message": msg[:200], "at": float(at or 0),
                "stat": (git(folder, "show", "--stat", "--format=", sha) or "").strip()[-2000:]}
    return None



def _meta(run: dict) -> dict:
    m = run.get("meta")
    return (db.jload(m, {}) if isinstance(m, str) else m) or {}


def run_folder(run: dict) -> str | None | bool:
    f = _meta(run).get("folder")
    if not f:
        return False if run.get("role") == ROLE else None
    try:
        p = pathlib.Path(f).resolve()
        p.relative_to(config.UGS_ROOT.resolve())
    except (OSError, ValueError):
        return False
    if p == config.UGS_ROOT.resolve() or not p.is_dir():
        return False
    return str(p)


class Space(NamedTuple):
    scope: str
    folder: pathlib.Path
    homes: str
    state: str
    env: dict[str, str]
    words: dict[str, str]


def _space(run: dict) -> Space:
    """The service builder's."""
    local = _meta(run).get("ugs_local") or ""
    return Space(f"ugs:{local}", pathlib.Path(_meta(run).get("folder") or "."), f"{AGENT_HOMES}/{local}", ugs.STATE_DIR,
                 {"HCB_UGS_LOCAL": local}, WORDS)


def builder_env(run: dict, env: dict[str, str], *, family: str = "", space: Space | None = None) -> dict[str, str]:
    sp = space or _space(run)
    out = {k: v for k, v in env.items()
           if not (k.startswith(("P34_", "HCB_")) and k not in KEEP_ENV)}
    from . import agent_api
    for sub in ("tmp", "builder-home"):
        ugs.real_dirs(sp.folder, f"{sp.state}/{sub}")
    tok = agent_api.mint_scoped_token(sp.scope, run_id=run["id"])
    own = _homes.get(run["id"])
    if family == "dsh":
        out["HCB_UGS_SCOPE"] = tok
        out["HCB_LLM_API_KEY"] = tok
    elif own is not None:
        fam, path = own
        out["CLAUDE_CONFIG_DIR" if fam == "claude" else "CODEX_HOME"] = str(path)
        if "HCB_LLM_API_KEY" in out:
            out["HCB_LLM_API_KEY"] = tok
    tmp = str(sp.folder / sp.state / "tmp")
    out.update({"HCB_AGENT_TOKEN": tok, "HCB_BUSINESS": "", **sp.env,
                "HOME": str(sp.folder / sp.state / "builder-home"), "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp})
    return out


_homes: dict[str, tuple[str, pathlib.Path]] = {}
AGENT_HOMES = "ugs-agents"
CRED_FILE = {"codex": "auth.json", "claude": ".credentials.json"}


def llm_proxy_url() -> str:
    return f"http://127.0.0.1:{config.PORT}{LLM_PREFIX}"


def _copy_private(src: pathlib.Path, dst: pathlib.Path) -> None:
    data = src.read_bytes()
    tmp = dst.with_name(f".{dst.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, dst)


def dsh_home(run: dict, *, create: bool = True, space: Space | None = None) -> pathlib.Path:
    """A service never resumes an earlier run's executable DSH profile."""
    from . import runtimes
    if not (space or ugs.valid_local(_meta(run).get("ugs_local"))) or not re.fullmatch(r"[A-Za-z0-9_-]+", run["id"]):
        raise runtimes.NotReady(WORDS["folder"])
    rel = f"{(space or _space(run)).homes}/dsh/{run['id']}"
    return ugs.real_dirs(config.HOME, rel) if create else config.HOME / rel


def agent_home(launch: Any, local: str, *, homes: str = "") -> pathlib.Path | None:
    rid, fam = str(getattr(launch, "runtime", "") or ""), getattr(launch, "family", "")
    home = getattr(launch, "home", None)
    if fam == "dsh" and rid == "hyperc":
        return home
    if not rid or not re.fullmatch(r"[a-z0-9_-]{1,40}", rid) or fam not in ("codex", "claude") or not home:
        return None
    src = pathlib.Path(home)
    dst = config.HOME / (homes or f"{AGENT_HOMES}/{local}") / rid
    dst.mkdir(parents=True, exist_ok=True)
    if fam == "codex":
        try:
            files = [p for p in src.iterdir() if p.is_file() and not p.is_symlink()]
        except OSError:
            files = []
        for f in files:
            if f.name == "auth.json" or f.name.startswith(("history", ".")) or f.stat().st_size > 5_000_000:
                continue
            data = f.read_bytes()
            if f.suffix == ".toml":
                data = data.replace(str(src).encode(), str(dst).encode())
                if rid == "hyperc":
                    data = re.sub(rb'(?m)^base_url = .*$', b"base_url = " + json.dumps(llm_proxy_url()).encode(),
                                  data)
            (dst / f.name).write_bytes(data)
    cred = CRED_FILE.get(rid if fam == "codex" else "claude")
    if cred and (fam == "claude" or rid == "codex"):
        sf = src / cred
        if sf.is_file() and not sf.is_symlink():
            _copy_private(sf, dst / cred)
    return dst


def give_back(local: str, run: dict, *, homes: str = "") -> bool:
    """After a run on Codex's ChatGPT sign-in: a refreshed auth.json back to the shared home — only the same ChatGPT account (tokens.account_id) and only newer."""
    from . import runtimes
    if (run.get("runtime") or "") != "codex":
        return False
    mine = config.HOME / (homes or f"{AGENT_HOMES}/{local}") / "codex" / "auth.json"
    shared = runtimes.home("codex") / "auth.json"
    try:
        if mine.is_symlink() or not mine.is_file() or not shared.is_file():
            return False
        a, b = json.loads(mine.read_text()), json.loads(shared.read_text())
        acct = lambda d: (d.get("tokens") or {}).get("account_id") if isinstance(d, dict) else None
        if not acct(a) or acct(a) != acct(b) or a == b or mine.stat().st_mtime <= shared.stat().st_mtime:
            return False
        _copy_private(mine, shared)
    except (OSError, ValueError, AttributeError):
        return False
    return True


def _under(p: pathlib.Path, dirs: list[str]) -> bool:
    return any(p == pathlib.Path(d) or pathlib.Path(d) in p.parents for d in dirs)


def jail_cmd(run: dict, launch: Any, cmd: list[str], folder: str, *, space: Space | None = None) -> list[str]:
    sb, words = ugs.sandbox(), space.words if space else WORDS
    if sb["mode"] == "refused":
        raise JailRefused(words["refused"])
    if sb["mode"] == "open":
        events.emit("system", words["open"], run_id=run["id"])
        return cmd
    from . import runtimes
    files, dirs = ugs.hidden()
    need: list[pathlib.Path] = [pathlib.Path(sys.prefix), pathlib.Path(sys.executable).parent,
                                pathlib.Path(__file__).resolve().parent]
    if getattr(launch, "family", "") == "claude":
        need += [runtimes.CLAUDE_HOME / ".local" / "share" / "claude", runtimes.CLAUDE_NPM]
    binary = getattr(launch, "binary", None)
    real = os.path.realpath(binary) if isinstance(binary, str) and os.path.isabs(binary) else binary
    try:
        need.append(pathlib.Path(binary).parent)
        need.append(pathlib.Path(real).parent)
    except (OSError, TypeError, ValueError):
        pass
    if cmd and real and cmd[0] == binary:
        cmd = [real, *cmd[1:]]
    covered = [*dirs, "/tmp"]
    ro: list[pathlib.Path] = []
    for p in need:
        if p.exists() and _under(p, covered) and p not in ro:
            ro.append(p)
    rw = [pathlib.Path(folder)]
    local = _meta(run).get("ugs_local") or pathlib.Path(folder).name
    own = agent_home(launch, local, homes=space.homes if space else "")
    if own is not None:
        _homes[run["id"]] = (getattr(launch, "family", ""), own)
        rw.append(own)
    ugs._jail_runs.add(run["id"])
    return ugs.jail_argv(cmd, rw=rw, ro=ro, cwd=pathlib.Path(folder), files=files, dirs=dirs)



LLM_PREFIX = "/api/agent/llm/v1"
LLM_PATH_RE = re.compile(r"^[a-z0-9_-]+(?:/[a-z0-9_-]+){0,3}$")
_LLM_DROP = {"host", "authorization", "content-length", "connection", "keep-alive", "transfer-encoding", "te",
             "trailer", "upgrade", "proxy-authorization", "proxy-authenticate", "cookie", "x-hcb-token"}
_llm_client: dict[str, Any] = {"loop": None, "http": None}


def _llm_http() -> httpx.AsyncClient:
    import asyncio
    loop = asyncio.get_running_loop()
    if _llm_client["http"] is None or _llm_client["loop"] is not loop:
        _llm_client.update(loop=loop, http=httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0),
                                                             follow_redirects=False))
    return _llm_client["http"]


def _llm_refusal(status: int, message: str, kind: str) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": kind}}, status_code=status,
                        headers={"Cache-Control": "no-store"})


BOT_SOURCE = "bot.codex"
BOT_PACED = "bot_paced"
BOT_REQUESTS_OUT = "requests_out"
REFUSAL_STATUS = 400
_MODEL_CALL_RE = re.compile(r"(?:^|/)(?:responses(?:/compact)?|chat/completions|completions)$")
_COMPACT_RE = re.compile(r"(?:^|/)responses/compact$")
BROWSER_NAMESPACE = b'"mcp__browser"'
_bot_calls: dict[str, int] = {}
_bot_after_finish: set[str] = set()
_bot_calls_lock = threading.Lock()
BOT_CALLS_KEEP = 512


CHAT_SOURCE = "chat"
CHAT_LIMIT = "chat_limit"
CHAT_MODEL_REFUSED = "chat_model"
_chat_metered: dict[str, float] = {}
CHAT_METERED_KEEP = 512


def chat_metering(run_id: Any) -> None:
    """The proxy took a model call of this chat run: its calls are the proxy's to meter from now (chat_metered)."""
    if not run_id:
        return
    with _bot_calls_lock:
        _chat_metered.setdefault(str(run_id), time.time())
        while len(_chat_metered) > CHAT_METERED_KEEP:
            _chat_metered.pop(next(iter(_chat_metered)))


def chat_metered(run_id: Any) -> bool:
    """Whether the proxy meters this chat run's calls (bizchat_harness._usage then writes no second row)."""
    with _bot_calls_lock:
        return bool(run_id) and str(run_id) in _chat_metered


def forget_chat(run_id: Any) -> None:
    with _bot_calls_lock:
        _chat_metered.pop(str(run_id or ""), None)


def _chat_business(run: dict | None) -> str | None:
    meta = (run or {}).get("meta")
    meta = db.jload(meta, {}) if isinstance(meta, str) else (meta or {})
    chat = meta.get("chat") if isinstance(meta, dict) and isinstance(meta.get("chat"), dict) else {}
    bid = chat.get("business_id")
    return bid if isinstance(bid, str) and bid else None


def _chat_refusal(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "type": code, "message": message}}, status_code=REFUSAL_STATUS,
                        headers={"Cache-Control": "no-store"})


def _chat_admit(run: dict, body: bytes) -> tuple[JSONResponse | None, str | None]:
    from . import bizchat_harness, llm
    model = None
    try:
        doc = json.loads(body or b"{}")
        if isinstance(doc, dict) and isinstance(doc.get("model"), str):
            model = doc["model"]
    except ValueError:
        pass
    if model != bizchat_harness.MODEL:
        return _chat_refusal(CHAT_MODEL_REFUSED, f"Business chat runs on {bizchat_harness.MODEL} only, "
                                                 f"not {str(model or 'no model')[:60]}"), model
    try:
        llm.check_robot_limits(_chat_business(run), member=True)
    except llm.LLMError as e:
        why = str(e)[:500]
        try:
            codex_runner.claim_run(run["id"], ("running",), "running", meta={"chat_limit": why})
        except Exception:
            pass
        return _chat_refusal(CHAT_LIMIT, why), model
    chat_metering(run["id"])
    return None, model


def _chat_meter(run: dict, model: str | None, got: tuple[int, int, int] | None, answered: bool,
                charge: float | None, body_len: int) -> float:
    from . import bizchat_harness, llm
    if not answered:
        return 0.0
    tin, cached, tout = got if got else (max(1, int(body_len) // 4), 0, 0)
    return llm.record_usage(CHAT_SOURCE, model or bizchat_harness.MODEL, tin, cached, tout, _chat_business(run),
                            run.get("id"), charge=charge)


def proxy_headers(sc: dict, run: dict | None) -> dict[str, str]:
    from . import llm, pacing, robot_models
    rid = sc.get("run_id")
    if sc.get("family") == "chat":
        return robot_models.hub_headers(CHAT_SOURCE, _chat_business(run), rid, initiator="member")
    if sc.get("family") == "bot":
        meta = (run or {}).get("meta")
        meta = db.jload(meta, {}) if isinstance(meta, str) else (meta or {})
        bot = meta.get("bot") if isinstance(meta, dict) and isinstance(meta.get("bot"), dict) else {}
        who = "member" if bot.get("user_turn") and bot.get("mode", "chat") == "chat" else "robot"
        h = robot_models.hub_headers(BOT_SOURCE, None, rid, initiator=who)
        if h:
            h[llm.BOT_PRODUCT_HEADER] = llm.BOT_PRODUCT
        return h
    return robot_models.hub_headers("agent", (run or {}).get("business_id"), rid,
                                    initiator=pacing.initiator("agent", run))


def _proxy_run(sc: dict) -> dict | None:
    from . import agent_api
    if sc.get("family") == "bot":
        return agent_api.bot_run(sc.get("run_id"), sc.get("chat"))
    if sc.get("family") == "chat":
        return agent_api.chat_run(sc.get("run_id"), sc.get("chat"))
    return db.q1("SELECT * FROM runs WHERE id=?", (sc["run_id"],)) if sc.get("run_id") else None


def _bot_last(run: dict) -> Any:
    from .bot import pace
    last = pace.codex_last(run["id"])
    thread = run.get("thread_id")
    if last or not thread:
        return last
    for r in db.q("SELECT id FROM runs WHERE thread_id=? AND role=? AND id!=? ORDER BY created_at DESC LIMIT 5",
                  (thread, codex_runner.BOT_ROLE, run["id"])):
        got = pace.codex_last(r["id"])
        if got:
            return got
    return None


def _bot_count(run: dict, rest: str) -> int:
    """This model call's number in its run (1, 2, …; a compaction is not counted: 0)."""
    if _COMPACT_RE.search(rest or ""):
        return 0
    rid = str(run.get("id") or "")
    with _bot_calls_lock:
        n = _bot_calls.pop(rid, 0) + 1
        _bot_calls[rid] = n
        while len(_bot_calls) > BOT_CALLS_KEEP:
            _bot_calls.pop(next(iter(_bot_calls)))
    return n


def _task_ended(run: dict) -> bool:
    from .bot import codex_tools, store
    bot = (run.get("meta") or {}).get("bot") or {}
    if bot.get("mode") != "task" or not bot.get("task_id"):
        return False
    with codex_tools._lock:
        got = codex_tools._ctxs.get(str(run.get("id") or ""))
    finished = bool(got and got[0].extra.get("finished"))
    if not finished and (store.task(str(bot["task_id"])) or {}).get("status") not in ("done", "failed", "cancelled"):
        return False
    with _bot_calls_lock:
        if run["id"] in _bot_after_finish:
            return False
        _bot_after_finish.add(run["id"])
        while len(_bot_after_finish) > BOT_CALLS_KEEP:
            _bot_after_finish.pop()
    return True


def _bot_request(run: dict) -> Any:
    bot = (run.get("meta") or {}).get("bot") or {}
    if bot.get("mode", "chat") != "chat" or not bot.get("user_turn"):
        return None
    from .bot import codex_tools, engine
    try:
        ctx = codex_tools.ctx_for_run(run)
        said = engine._chat_request(ctx)
    except Exception as e:
        events.emit("system", f"the bot's request ledger could not answer: {type(e).__name__}", run_id=run["id"])
        return None
    if not said:
        return None
    resume = None
    try:
        from .bot import pace
        resume = ((pace.status() or {}).get("requests") or {}).get("next_at")
    except Exception:
        resume = None
    return said, resume


def _bot_tools_seen(run: dict, body: bytes) -> None:
    if BROWSER_NAMESPACE in (body or b""):
        return
    import logging
    logging.getLogger("bizbuilder.bot.codex").warning(
        "bot deep run %s: Codex started without the browser MCP server (no browser tools this run)", run.get("id"))
    try:
        from .bot import codex as bot_codex
        bot_codex.tell_no_browser(run)
    except Exception:
        pass


def _bot_admit(run: dict, body: bytes, rest: str = "responses") -> tuple[Any, str | None, float | None]:
    from .bot import pace
    bot = (run.get("meta") or {}).get("bot") or {}
    mode = "task" if bot.get("mode") == "task" else "chat"
    model, max_out, est, tools = None, None, None, None
    try:
        doc = json.loads(body or b"{}")
        if isinstance(doc, dict):
            model = doc.get("model") if isinstance(doc.get("model"), str) else None
            max_out = doc.get("max_output_tokens") or doc.get("max_tokens")
            tools = doc.get("tools") if isinstance(doc.get("tools"), list) else None
    except ValueError:
        pass
    try:
        n = _bot_count(run, rest)
        if n == 1 and tools:
            _bot_tools_seen(run, body)
        if n == 2:
            out = _bot_request(run)
            if out is not None:
                import types
                return types.SimpleNamespace(ok=False, resume_at=out[1], words=out[0], code=BOT_REQUESTS_OUT), \
                    model, None
    except Exception as e:
        events.emit("system", f"the bot's call count failed: {type(e).__name__}", run_id=run.get("id"))
    try:
        pace.codex_metering(run["id"])
        est = pace.estimate_codex(pace.codex_body_chars(body or b""), max_out, model, last=_bot_last(run))
        if _task_ended(run):
            return None, model, est
        return (pace.admit(mode, est, user_turn=bool(bot.get("user_turn")) and mode == "chat", biased=False), model,
                est)
    except Exception as e:
        events.emit("system", f"the bot's pace could not admit a Codex call: {type(e).__name__}", run_id=run["id"])
        return None, model, est


def _bot_meter(run: dict, model: str | None, adm: Any, est: float | None, got: tuple[int, int, int] | None,
               answered: bool, charge: float | None) -> float:
    from .bot import pace
    return pace.meter_codex(adm, run.get("id"), model or run.get("model"), got,
                            fallback=est if answered else None, charge=charge if answered else None)


def _bot_paced(adm: Any) -> JSONResponse:
    import datetime as dt
    import math
    resume = getattr(adm, "resume_at", None)
    iso = dt.datetime.fromtimestamp(math.ceil(float(resume)), dt.timezone.utc).isoformat() if resume else None
    code = BOT_REQUESTS_OUT if getattr(adm, "code", "") == BOT_REQUESTS_OUT else BOT_PACED
    words = str(getattr(adm, "words", "") or "paced by the plan")
    message = f"{words} ({code}; resume_at {iso})" if iso else f"{words} ({code})"
    return JSONResponse({"error": {"code": code, "type": code, "message": message, "resume_at": iso}},
                        status_code=REFUSAL_STATUS, headers={"Cache-Control": "no-store"})


class _UsageScan:
    MAX = 4 << 20

    def __init__(self, content_type: str):
        self.sse = "event-stream" in (content_type or "")
        self.buf = b""
        self.usage: dict | None = None
        self.over = False

    def feed(self, chunk: bytes) -> None:
        if self.over or not chunk:
            return
        self.buf += chunk
        if self.sse:
            *lines, self.buf = self.buf.split(b"\n")
            for line in lines:
                self._line(line)
        if len(self.buf) > self.MAX:
            self.buf, self.over = b"", True

    def _take(self, doc: Any) -> None:
        if not isinstance(doc, dict):
            return
        u = (doc.get("response") or {}).get("usage") if isinstance(doc.get("response"), dict) else None
        u = u if isinstance(u, dict) else doc.get("usage")
        if isinstance(u, dict):
            self.usage = u

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if line.startswith(b"data:") and b'"usage"' in line:
            try:
                self._take(json.loads(line[5:]))
            except ValueError:
                pass

    def tokens(self) -> tuple[int, int, int] | None:
        if not self.sse and self.buf and self.usage is None:
            try:
                self._take(json.loads(self.buf))
            except ValueError:
                pass
        elif self.sse and self.buf:
            self._line(self.buf)
        u = self.usage or {}
        try:
            tin = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
            det = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
            cached = int((det.get("cached_tokens") if isinstance(det, dict) else 0) or u.get("prompt_cache_hit_tokens")
                         or 0)
            tout = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
        except (TypeError, ValueError, AttributeError):
            return None
        return (tin, cached, tout) if tin > 0 else None


@router.api_route(LLM_PREFIX + "/{rest:path}", methods=["GET", "POST"])
async def llm_proxy(rest: str, request: Request):
    auth = request.headers.get("authorization") or ""
    tok = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    from . import agent_api, llm
    sc = await anyio.to_thread.run_sync(agent_api.scoped_token, tok)
    if not sc:
        return _llm_refusal(401, "not a live service builder's token", "invalid_api_key")
    if not LLM_PATH_RE.match(rest or ""):
        return _llm_refusal(404, "no such route", "not_found")
    base, key = await anyio.to_thread.run_sync(llm.endpoint)
    if not key:
        return _llm_refusal(503, "this Business Builder has no LLM credential", "unavailable")
    body = await request.body()
    bot = sc.get("family") == "bot"
    chat = sc.get("family") == "chat"
    run = await anyio.to_thread.run_sync(_proxy_run, sc)
    if (bot or chat) and run is None:
        return _llm_refusal(401, "not a live service builder's token", "invalid_api_key")
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in _LLM_DROP and not k.lower().startswith("x-hcb-")}
    headers.update(await anyio.to_thread.run_sync(proxy_headers, sc, run))
    headers["Authorization"] = f"Bearer {key}"
    adm, model, est = None, None, None
    meter = (bot or chat) and request.method == "POST" and bool(_MODEL_CALL_RE.search(rest))
    if bot or chat:
        headers["Accept-Encoding"] = "identity"
    if bot and meter:
        adm, model, est = await anyio.to_thread.run_sync(_bot_admit, run, body, rest)
        if adm is not None and not getattr(adm, "ok", True):
            return _bot_paced(adm)
    if chat and meter:
        refused, model = await anyio.to_thread.run_sync(_chat_admit, run, body)
        if refused is not None:
            return refused
    url = f"{base.rstrip('/')}/{rest}" + (f"?{request.url.query}" if request.url.query else "")
    scan: _UsageScan | None = None
    charge: list[float | None] = [None]
    settled = [not meter]

    async def done() -> None:
        if settled[0]:
            return
        settled[0] = True
        got = scan.tokens() if scan is not None else None
        if chat:
            await anyio.to_thread.run_sync(_chat_meter, run, model, got, scan is not None, charge[0], len(body))
            return
        await anyio.to_thread.run_sync(_bot_meter, run, model, adm, est, got, scan is not None, charge[0])

    client = _llm_http()
    try:
        resp = await client.send(client.build_request(request.method, url, headers=headers, content=body),
                                 stream=True)
    except httpx.HTTPError as e:
        await done()
        return _llm_refusal(502, f"the LLM provider did not answer ({type(e).__name__})", "upstream_unreachable")
    if chat and resp.status_code in (402, 403):
        try:
            raw = await resp.aread()
        except httpx.HTTPError:
            raw = b""
        await done()
        await resp.aclose()
        return Response(content=raw, status_code=REFUSAL_STATUS, media_type=resp.headers.get("content-type"),
                        headers={"Cache-Control": "no-store"})
    if bot and resp.status_code == 403:
        try:
            raw = await resp.aread()
        except httpx.HTTPError:
            raw = b""
        await done()
        await resp.aclose()
        status = REFUSAL_STATUS if llm.BOT_BUDGET_CODE.encode() in raw else 403
        return Response(content=raw, status_code=status, media_type=resp.headers.get("content-type"),
                        headers={"Cache-Control": "no-store"})
    if meter and resp.status_code < 400:
        from . import robot_models
        scan = _UsageScan(resp.headers.get("content-type") or "")
        charge[0] = robot_models.charge_of(resp)
    back = [(k, v) for k, v in resp.headers.multi_items()
            if k.lower() not in ("connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade",
                                 "content-length")]

    async def body_iter():
        try:
            async for chunk in resp.aiter_raw():
                if scan is not None:
                    scan.feed(chunk)
                yield chunk
        except httpx.HTTPError:
            return
        finally:
            await done()
            await resp.aclose()

    async def end() -> None:
        await done()
        await resp.aclose()

    out = StreamingResponse(body_iter(), status_code=resp.status_code, background=BackgroundTask(end))
    out.raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in back]
    return out



def write_manual(local: str) -> None:
    d = ugs.service_dir(local)
    doc = ugs.read_manifest(local)
    name = " ".join(str(doc.get("name") or local).split())[:80]
    ugs.write_in(d, "AGENTS.md", ugs_prompts.builder_system(local=local, name=name, folder=str(d),
                                                             health=doc.get("health") or "/health"))
    ugs.write_in(d, "CLAUDE.md", ugs_prompts.builder_claude_md())
    ugs.write_in(d, "memory/MEMORY.md", ugs_prompts.MEMORY_MD.format(local=local), only_new=True)


def live_run(local: str) -> dict | None:
    return db.q1("SELECT * FROM runs WHERE role=? AND status IN ('queued','running') AND "
                  "json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.ugs_local')=? "
                  "ORDER BY created_at DESC LIMIT 1", (ROLE, local))


def _claim(local: str, run_id: str, *, deferred: bool = False) -> dict | None:
    with db._write_lock:
        r = ugs.row(local)
        b = dict((r or {}).get("builder") or {})
        if not r or b.get("run_id") != run_id or bool(b.get("done")) != deferred \
                or (deferred and not b.get("deferred")):
            return None
        if b.get("processing") and time.time() - float(b.get("processing_at") or 0) < PROCESSING_STALE_S:
            return None
        b.update(processing=True, processing_at=time.time())
        ugs._set(local, builder_json=b)
        return b


def _follow_up(local: str, b: dict) -> None:
    run = db.q1("SELECT * FROM runs WHERE id=?", (b["run_id"],))
    try:
        _after(local, b, run or {"id": b["run_id"], "status": "failed", "error": "the run is gone"})
    except Exception as e:
        b.update(done=True, processing=False, result="error", why=f"{type(e).__name__}: {e}"[:500])
        _store(local, b)


def settle_previous(local: str) -> None:
    b = (ugs.row(local) or {}).get("builder") or {}
    if b.get("done") and b.get("deferred") and b.get("processing") \
            and time.time() - float(b.get("processing_at") or 0) < PROCESSING_STALE_S:
        raise ugs.Refused(409, "checking", WORDS["checking"].format(local=local))
    if not b.get("run_id") or b.get("done"):
        return
    run = db.q1("SELECT status FROM runs WHERE id=?", (b["run_id"],))
    if run and run["status"] not in ENDED:
        return
    claimed = _claim(local, b["run_id"])
    if claimed is None:
        if not ((ugs.row(local) or {}).get("builder") or {}).get("done"):
            raise ugs.Refused(409, "checking", WORDS["checking"].format(local=local))
        return
    _follow_up(local, claimed)


def launch(local: str, request_text: str, *, template: str | None = None, who: str = caller.MEMBER) -> dict:
    """Start the builder on `local` (installed from `template`, Blank by default, when it is new)."""
    text = (request_text or "").strip()
    if not text:
        raise ugs.Refused(422, "prompt", WORDS["prompt"])
    if not ugs.valid_local(local):
        raise ugs.Refused(422, "bad_local", ugs.WORDS["bad_local"])
    if ugs.sandbox()["mode"] == "refused":
        raise ugs.Refused(409, "sandbox", WORDS["refused"])
    if not ugs.row(local):
        ugs.install_template(template or "blank", local, who=who)
    if live_run(local):
        raise ugs.Refused(409, "busy", WORDS["busy"].format(local=local))
    settle_previous(local)
    d = ugs.service_dir(local)
    write_manual(local)
    if not head(d):
        git_init(d, "ugs: history started")
    prev = dict(ugs.need(local)["builder"])
    owed, approved = [], {}
    took = None
    try:
        if prev.get("deferred") and prev.get("parked"):
            commit(d, "ugs: changes made outside the builder")
            took = _revert(d, [prev["parked"]], "ugs: the change that waited, taken up again by the builder")
            if took is None:
                raise ugs.Refused(409, "waiting_change", WORDS["retake_failed"])
            owed, approved = [took], ugs._bindings(prev.get("approved"))
            write_manual(local)
        before = commit(d, "ugs: before the builder's run") or head(d)
        doc = ugs.read_manifest(local)
        name = doc.get("name") or local
        cur = ugs.need(local)
        was_on = bool(cur["enabled"])
        rid = codex_runner.new_run(None, kind="subtask", role=ROLE, title=f"Service {local}: {text[:60]}",
                                   prompt=ugs_prompts.builder_prompt(local=local, name=name,
                                                                     request=text[:PROMPT_MAX]),
                                   meta={"member": True, "ugs_local": local, "folder": str(d)})
        ugs._set(local, builder_json={"run_id": rid, "before": before, "after": None, "started": time.time(),
                                      "request": text[:2000], "by": who, "done": False, "result": None,
                                      "enabled_before": was_on, "served_before": served(cur), "owed": owed,
                                      "approved": approved})
    except BaseException:
        if took is not None:
            commit(d, "ugs: changes made outside the builder")
            again = _revert(d, [took], f"{ASIDE} [{took}]")
            if again is not None:
                prev.update(parked=again, parked_of=[took])
                ugs._set(local, builder_json=prev)
        raise
    _task(local)
    events.emit("system", f"service {local}: the builder was started by {caller.third_person(who)}")
    events.state(None, "ugs")
    return {"run_id": rid, "said": WORDS["queued"].format(local=local), "builder": view(local)}


def stop_builder(local: str, *, who: str = caller.MEMBER) -> dict:
    r = live_run(local)
    if not r:
        return {"said": WORDS["none"].format(local=local), "builder": view(local)}
    codex_runner.stop(r["id"], f"stopped by {caller.third_person(who)}")
    from . import agent_api
    agent_api.revoke_scoped(run_id=r["id"])
    return {"said": WORDS["stopped"].format(local=local), "builder": view(local)}


def _wait_healthy(local: str, wait: float | None = None) -> bool:
    end = time.time() + (SMOKE_WAIT_S if wait is None else wait)
    hc = None
    while time.time() < end:
        if not ugs.live(local):
            return False
        hc = ugs.health_check(local)
        if hc["ok"]:
            ugs._set(local, state="running", health_ok=1, health_at=time.time())
            return True
        time.sleep(0.3)
    if hc is not None and hc.get("reports") and ugs.live(local):
        ugs._set(local, state="running", health_ok=0, health_at=time.time(), health_status=hc["status"],
                 health_why=hc["why"] or None)
        return True
    return False


def served(r: dict | None) -> bool:
    st = (r or {}).get("health_status")
    return isinstance(st, int) and 200 <= st < 300 and (r or {}).get("health_at") is not None


def smoke(local: str) -> tuple[bool, list[dict]]:
    doc = ugs.read_manifest(local)
    calls = [c for c in (doc.get("smoke") or []) if isinstance(c, dict)] or \
        [{"method": "GET", "path": doc.get("health") or "/health"}]
    out, ok = [], True
    for c in calls[:20]:
        try:
            res = ugs.local_call(local, c.get("method") or "GET", c.get("path") or "/", json_body=c.get("json"))
            st = res["status"]
        except ugs.Refused as e:
            st, res = None, {"error": e.message}
        good = st is not None and 200 <= st < 300
        ok = ok and good
        out.append({"method": str(c.get("method") or "GET").upper(), "path": c.get("path"), "status": st,
                    "ok": good})
    return ok, out


def check(local: str, was_on: bool | None = None, served_before: bool | None = None) -> tuple[bool, str, list[dict]]:
    """Start the service on its current code (restart a running one; start a stopped one for the check only) and run the smoke calls — (passed, why not, the calls)."""
    r = ugs.need(local)
    was_on = bool(r["enabled"]) if was_on is None else bool(was_on)
    if ugs.live(local):
        ugs.restart(local, who="the app (after the builder's change)")
    else:
        ugs.start(local, who="the app (checking the builder's change)")
    try:
        if not _wait_healthy(local):
            st = ugs.row(local) or {}
            return False, st.get("last_error") or "it did not answer its health check", []
        ok, calls = smoke(local)
        bad = [f"{c['method']} {c['path']} → {c['status']}" for c in calls if not c["ok"]]
        if not ok:
            hp = ugs.read_manifest(local).get("health") or "/health"
            fails = [c for c in calls if not c["ok"]]
            if all(c["path"] == hp and c["method"] == "GET" and c["status"] == 503 for c in fails):
                hc = ugs.health_check(local)
                if hc.get("reports"):
                    why = hc["why"] or "no reason given"
                    if not served_before:
                        return True, WORDS["reports"].format(why=why), calls
                    return False, WORDS["reports_now"].format(why=why), calls
        return ok, ("; ".join(bad) if bad else ""), calls
    finally:
        if not was_on:
            ugs.stop(local, who="the app (check done)")


def keep_publication(local: str, before: dict, *, price: bool = True) -> bool:
    r = ugs.need(local)
    doc = ugs.read_manifest(local)
    if not doc:
        return False
    known = set(r["service_ids"]) | set(r["hub"]) | set(ugs.pending_ids(r))
    keep = [i for i in (before.get("ids") or []) if i in known]
    ids = list(dict.fromkeys([*keep, *[i for i in (doc.get("ids") or []) if isinstance(i, str)]]))[:10]
    changed = ids != doc.get("ids")
    doc["ids"] = ids
    raw = (r["hub"].get(ids[0]) or {}).get("pricing_raw") if ids else None
    if price and r["published"] and isinstance(raw, dict):
        published, was, now = (ugs._pricing_key(raw), ugs._pricing_key(before.get("pricing")),
                               ugs._pricing_key(doc.get("pricing")))
        if now != was and was == published:
            doc["pricing"] = before["pricing"]
            changed = True
    if changed:
        ugs.write_manifest(local, doc)
        commit_app(ugs.service_dir(local), "kept the published ids and price after a revert", [ugs.MANIFEST])
        ugs._set(local, service_ids=ids)
    return changed


def _store(local: str, b: dict) -> None:
    """The follow-up's last write — only while builder_json is still this run's (a newer launch is never undone)."""
    with db._write_lock:
        cur = (ugs.row(local) or {}).get("builder") or {}
        if cur.get("run_id") in (None, b.get("run_id")):
            ugs._set(local, builder_json=b)


def _revert(d: pathlib.Path, shas: list[str], message: str | None = None) -> str | None:
    if not shas:
        return None
    if len(shas) == 1 and message is None:
        if git(d, "revert", "--no-edit", shas[0]) is None:
            git(d, "revert", "--abort", check=False)
            git(d, "reset", "-q", "--hard", "HEAD", check=False)
            return None
        return head(d)
    ok = git(d, "revert", "--no-commit", *reversed(shas)) is not None
    if ok:
        ok = git(d, "commit", "-q", "-m", message or "Revert the builder's changes") is not None
    if not ok:
        git(d, "revert", "--abort", check=False)
        git(d, "reset", "-q", "--hard", "HEAD", check=False)
        return None
    return head(d)


def _approvals(r: dict, b: dict, doc: dict | None = None) -> dict[str, str]:
    pend = ugs._bindings(b.get("approved"))
    if doc is not None:
        bound = ugs._bindings(doc.get("vault"))
        pend = {k: n for k, n in pend.items() if bound.get(k) == n}
    return {**(r.get("vault_approved") or {}), **pend}


def waiting_manifest(local: str, r: dict | None = None) -> dict:
    r = r or ugs.row(local) or {}
    b = r.get("builder") or {}
    if not b.get("deferred") or not b.get("parked"):
        return {}
    return {"vault": ugs._bindings(b.get("wants"))}


def waiting(local: str, r: dict | None = None) -> list[dict]:
    r = r or ugs.row(local) or {}
    doc = waiting_manifest(local, r)
    return ugs.vault_waits(local, {**r, "vault_approved": _approvals(r, r.get("builder") or {})}, doc) if doc else []


def approve_waiting(local: str, pairs: dict[str, str], *, add: bool = False) -> bool:
    """The member's approvals for the bindings of the change that waits (ugs.approve_vault, already checked): kept with the change — beside the ones given before (`add`), or in their place."""
    with db._write_lock:
        b = dict((ugs.row(local) or {}).get("builder") or {})
        if not b.get("deferred") or not b.get("parked"):
            return False
        b["approved"] = {**(ugs._bindings(b.get("approved")) if add else {}), **pairs}
        ugs._set(local, builder_json=b)
        return True


def _old_process(local: str, since: float) -> bool:
    """The service runs, and its process started before `since` — it never ran what was written after."""
    with ugs._lock:
        p = ugs._procs.get(local)
        return bool(p and p["proc"].poll() is None and float(p.get("started") or 0) < since)


def _set_aside(local: str, b: dict, shas: list[str], was_on: bool | None, what: str) -> tuple[str, str]:
    d = ugs.service_dir(local)
    before_doc = ugs.read_manifest(local)
    sha = _revert(d, shas, f"{ASIDE} [{' '.join(shas)}]")
    if sha is None:
        ugs.notify("error", WORDS["aside_bell"].format(local=local, why=WORDS["aside_failed"]))
        return "error", WORDS["aside_failed"]
    keep_publication(local, before_doc)
    b.update(parked=sha, parked_of=list(shas), wants=ugs._bindings(before_doc.get("vault")), applied=None)
    on = bool(ugs.row(local)["enabled"]) if was_on is None else bool(was_on)
    if on and not _old_process(local, float(b.get("started") or 0)):
        ugs.restart(local, who="the app (the builder's change waits for the member)")
    return "needs_you", what


def _settle(local: str, b: dict, shas: list[str], was_on: bool | None) -> tuple[str, str, list[dict]]:
    d = ugs.service_dir(local)
    prior = dict(ugs.need(local)["vault_approved"])
    mine = _approvals({"vault_approved": prior}, b, ugs.read_manifest(local))
    if mine != prior:
        ugs._set(local, vault_approved=mine)
    ok, why, calls = check(local, was_on, b.get("served_before"))
    if ok:
        return "checked", why, calls
    if mine != prior:
        ugs._set(local, vault_approved=prior)
    before_doc = ugs.read_manifest(local)
    sha = _revert(d, shas, None if len(shas) == 1 else "Revert the builder's change and the one that waited before it")
    if sha is None:
        ugs.notify("error", WORDS["revert_failed"].format(local=local, why=why[:300] or "no answer"))
        return "error", f"{why or 'no answer'} — {WORDS['not_undone']}", calls
    keep_publication(local, before_doc)
    b["reverted_to"] = head(d)
    if ugs.row(local)["enabled"]:
        ugs.restart(local, who="the app (the builder's change undone)")
    else:
        ugs._set(local, last_error=None, refused_code=None)
    ugs.notify("warn", WORDS["reverted"].format(local=local, why=why[:300] or "no answer"))
    return "reverted", why, calls


def _after(local: str, b: dict, run: dict) -> None:
    from . import agent_api
    agent_api.revoke_scoped(run_id=run["id"])
    ugs._jail_runs.discard(run["id"])
    _homes.pop(run["id"], None)
    if _meta(run).get("harness") == "dsh":
        shutil.rmtree(dsh_home(run, create=False), ignore_errors=True)
    give_back(local, run)
    d = ugs.service_dir(local)
    after = commit(d, f"ugs: the builder's run {run['id']}")
    owed = [*[str(x) for x in (b.get("owed") or [])], *([after] if after else [])]
    not_started = run["status"] == "failed" and not run.get("started_at")
    result, why, calls = ("no_change" if after is None else "changed"), "", []
    was_on = b.get("enabled_before")
    waits: list[dict] = []
    if owed:
        r = ugs.need(local)
        approved = _approvals(r, b)
        waits = ugs.vault_waits(local, {**r, "vault_approved": approved})
        if waits:
            result, why = _set_aside(local, b, owed, was_on, ugs.vault_wait_words(waits))
        else:
            result, why, calls = _settle(local, b, owed, was_on)
    if not_started and result == "no_change":
        result, why = "not_started", (run.get("error") or "")[:300]
    if was_on is False and (ugs.row(local) or {}).get("enabled"):
        ugs.stop(local, who=f"the app ({WORDS['kept_stopped']})")
    summary = (run.get("summary") or "").strip()
    asks = run.get("signal") == "blocked"
    says = WORDS["says"].format(summary=summary[:400]) if summary else ""
    bell: tuple[str, str] | None = None
    if not_started:
        ugs.notify("error", WORDS["not_started"].format(local=local, why=(run.get("error") or "")[:300]
                                                         or "see its console"))
    elif result == "needs_you" and after is not None:
        bell = "warn", WORDS["needs_you"].format(local=local, what=why) + says
    elif result in ("checked", "no_change", "needs_you") and asks:
        bell = "warn", WORDS["asks"].format(local=local, summary=summary[:600] or run["status"])
    elif result in ("checked", "no_change", "needs_you"):
        reports = result == "checked" and bool(why)
        bell = ("info" if reports or run["status"] != "done" else "success",
                WORDS["done_ok"].format(local=local, summary=summary[:300] or run["status"])
                + (WORDS["reports_bell"].format(what=why[:300]) if reports else "")
                + (WORDS["send_text"] if result == "checked" and _text_unsent(local) else "")
                + (WORDS["price_bell"] if result == "checked" and _price_waits(local) else ""))
    waiting_now = result == "needs_you"
    b.update(done=True, processing=False, after=after, result=result, why=why[:500], smoke=calls,
             ended=time.time(), status=run["status"], summary=summary[:1000], asks=bool(asks), owed=[],
             waits=waits if waiting_now else [], deferred=waiting_now,
             diff=diff_stat(d, b.get("before"), after) or (b.get("diff") if waiting_now else "") or "")
    if not waiting_now:
        b.update(parked=None, parked_of=[], approved={}, wants={}, applied=None)
    _store(local, b)
    task = _task(local)
    if bell:
        ugs.notify(*bell, task_id=task)
    events.emit("system", f"service {local}: the builder's run ended ({run['status']}) — {result}")
    events.state(None, "ugs")


def _task(local: str) -> int | None:
    """The one task about what the builder left the member to do on this service, as it stands now (member_asks.py)."""
    from . import member_asks
    return member_asks._guard("a service", member_asks.service_change, local)


def _text_unsent(local: str) -> bool:
    try:
        r = ugs.need(local)
        if not r["published"]:
            return False
        doc = ugs.read_manifest(local)
        v = ugs.lead_view(r, doc)
        return bool(v and v.get("text_key")) and v["text_key"] != ugs.local_text_key(doc, bool(v.get("has_keywords")))
    except Exception:
        return False


def _price_waits(local: str) -> bool:
    try:
        pp = ugs.price_proposal(local)
        return bool(pp) and not pp.get("waiting")
    except Exception:
        return False


def _deferred(local: str, b: dict) -> None:
    d = ugs.service_dir(local)
    clear = {"deferred": False, "processing": False, "waits": [], "parked": None, "parked_of": [], "approved": {},
             "wants": {}, "applied": None}
    applied = b.get("applied")
    if not applied:
        commit(d, "ugs: changes made outside the builder")
        before_doc = ugs.read_manifest(local)
        applied = _revert(d, [b["parked"]], "ugs: the builder's change, applied after the member's approval") \
            if b.get("parked") else None
        if applied is not None:
            keep_publication(local, before_doc, price=False)
            b["applied"] = applied
            _store(local, b)
    if applied is None:
        ugs.notify("warn", WORDS["reapply_bell"].format(local=local))
        b.update(clear, result="error", why=WORDS["reapply_failed"])
        _store(local, b)
        _task(local)
        events.emit("error", f"service {local}: the builder's change could not be applied again after the approval")
        events.state(None, "ugs")
        return
    result, why, calls = _settle(local, b, [applied], None)
    if result == "checked":
        ugs.notify("info" if why else "success", WORDS["approved_ok"].format(local=local)
                   + (WORDS["reports_bell"].format(what=why[:300]) if why else "")
                   + (WORDS["price_bell"] if _price_waits(local) else ""))
        b["asks"] = False
    b.update(clear, result=result, why=why[:500], smoke=calls, checked=time.time(), after=applied)
    _store(local, b)
    _task(local)
    events.emit("system", f"service {local}: the builder's change was applied after the member's approval — {result}")
    events.state(None, "ugs")


def _follow_deferred(local: str, b: dict) -> None:
    try:
        _deferred(local, b)
    except Exception as e:
        b.update(deferred=False, processing=False, result="error", why=f"{type(e).__name__}: {e}"[:500])
        _store(local, b)


def _adopt_legacy(local: str, r: dict) -> bool:
    b = dict(r.get("builder") or {})
    if b.get("result") != "reverted" or b.get("deferred") or b.get("legacy_seen") or not b.get("after") \
            or not b.get("reverted_to") or b.get("smoke") or not ugs.is_vault_refusal(b.get("why")):
        return False
    d = ugs.service_dir(local)
    out = git(d, "show", f"{b['after']}:{ugs.MANIFEST}", check=False)
    if out is None:
        return False
    try:
        doc = json.loads(out or "")
    except ValueError:
        doc = None
    b["legacy_seen"] = True
    shown = last_change(d)
    what = ""
    if isinstance(doc, dict) and shown and shown["sha"] == b["reverted_to"]:
        wants = ugs._bindings(doc.get("vault"))
        waits = ugs.vault_waits(local, r, {"vault": wants})
        if waits:
            what = ugs.vault_wait_words(waits)
            b.update(deferred=True, parked=b["reverted_to"], parked_of=[b["after"]], approved={}, wants=wants,
                     applied=None, result="needs_you", why=what, waits=waits)
    with db._write_lock:
        cur = (ugs.row(local) or {}).get("builder") or {}
        if cur.get("run_id") != b.get("run_id") or not cur.get("done") or cur.get("processing") \
                or cur.get("result") != "reverted":
            return False
        ugs._set(local, builder_json=b)
    if not what:
        return False
    ugs.notify("warn", WORDS["needs_you"].format(local=local, what=what))
    events.emit("system", f"service {local}: a change reverted for unapproved Passwords & Keys waits for the member "
                          "now")
    events.state(None, "ugs")
    return True


def after_runs() -> int:
    n = 0
    for r in ugs.rows():
        b = r["builder"]
        if not b.get("run_id"):
            continue
        if b.get("done"):
            if b.get("deferred"):
                if not waiting(r["local_name"], r):
                    claimed = _claim(r["local_name"], b["run_id"], deferred=True)
                    if claimed is not None:
                        _follow_deferred(r["local_name"], claimed)
                        n += 1
            elif _adopt_legacy(r["local_name"], r):
                n += 1
            continue
        run = db.q1("SELECT status FROM runs WHERE id=?", (b["run_id"],))
        if run and run["status"] not in ENDED:
            continue
        claimed = _claim(r["local_name"], b["run_id"])
        if claimed is None:
            continue
        _follow_up(r["local_name"], claimed)
        n += 1
    return n


def undo(local: str, *, who: str = caller.MEMBER, sha: str | None = None) -> dict:
    ugs.need(local)
    if live_run(local):
        raise ugs.Refused(409, "busy", WORDS["busy"].format(local=local))
    settle_previous(local)
    d = ugs.service_dir(local)
    shown = undo_target(local)
    if sha is not None and (not shown or shown["sha"] != str(sha)):
        raise ugs.Refused(409, "undo_stale", ugs.WORDS["undo_stale"])
    if not shown:
        return {**ugs.view_one(local), "said": ugs.WORDS["undo_none"]}
    if shown.get("waiting"):
        with db._write_lock:
            b = dict(ugs.row(local)["builder"])
            b.update(deferred=False, processing=False, result="undone", why="", waits=[], parked=None, parked_of=[],
                     approved={}, wants={}, applied=None)
            ugs._set(local, builder_json=b)
        _task(local)
        events.emit("system", f"service {local}: {caller.third_person(who)} dropped the builder's change that waited")
        events.state(None, "ugs")
        return {**ugs.view_one(local), "said": WORDS["dropped"], "undone": shown}
    before = ugs.read_manifest(local)
    commit(d, "ugs: changes made outside the builder")
    if git(d, "revert", "--no-edit", shown["sha"]) is None:
        git(d, "revert", "--abort", check=False)
        raise ugs.Refused(409, "undo_failed", "The last change could not be undone automatically (a conflict).")
    keep_publication(local, before)
    with db._write_lock:
        b = dict((ugs.row(local) or {}).get("builder") or {})
        last = bool(b.get("done")) and b.get("after") == shown["sha"]
        if last:
            b.update(result="undone", why="", asks=False)
            ugs._set(local, builder_json=b)
    if last:
        _task(local)
    if ugs.row(local)["enabled"]:
        ugs.restart(local, who=who)
    events.emit("system", f"service {local}: {caller.third_person(who)} undid “{shown['message']}”")
    return {**ugs.view_one(local), "said": ugs.WORDS["undo"], "undone": shown}


def undo_target(local: str) -> dict | None:
    r = ugs.row(local) or {}
    b = r.get("builder") or {}
    d = ugs.service_dir(local)
    if b.get("deferred") and b.get("parked") and b.get("parked_of"):
        return {"sha": str(b["parked_of"][-1]), "message": WORDS["waiting_change"], "at": float(b.get("ended") or 0),
                "stat": str(b.get("diff") or ""), "waiting": True}
    return last_change(d) if git_dir(d).is_dir() else None


def view(local: str) -> dict:
    r = ugs.row(local)
    if not r:
        return {}
    b = dict(r["builder"])
    run = db.q1("SELECT id, status, title, started_at, ended_at, summary, error FROM runs WHERE id=?",
                (b.get("run_id"),)) if b.get("run_id") else None
    d = ugs.service_dir(local)
    has_git = git_dir(d).is_dir()
    last = {k: b.get(k) for k in ("request", "result", "why", "diff", "smoke", "started", "ended", "summary",
                                  "status")} if b else None
    if last:
        waits = waiting(local, r) if b.get("deferred") else []
        last.update(result_words=WORDS["result"].get(b.get("result") or "", b.get("result")),
                    asks=bool(b.get("asks")), asked=WORDS["asked"], waits=waits,
                    needs_you=bool(b.get("deferred")) or bool(b.get("asks")) or b.get("result") == "error",
                    todo=ugs.vault_wait_words(waits) if waits else "")
    owed = bool(b.get("deferred")) and (bool(b.get("processing")) or not waiting(local, r))
    return {"run": run, "last": last,
            "live": bool(live_run(local)),
            "checking": bool(b.get("run_id") and (not b.get("done") or owed)),
            "undo": undo_target(local) if has_git else None,
            "git": has_git, "git_line": None if has_git else WORDS["no_git"]}



@router.post("/api/ugs/builder")
def post_builder(request: Request, body: dict = Body(default={})):
    c = ugs._member(request)
    b = body if isinstance(body, dict) else {}
    return launch(str(b.get("local") or ""), str(b.get("prompt") or ""), template=b.get("template") or None,
                  who=c["label"])


@router.get("/api/ugs/builder/{local}")
def get_builder(local: str, after: int = 0):
    ugs.need(local)
    v = view(local)
    rid = (v.get("run") or {}).get("id")
    rows = db.q("SELECT id, ts, kind, text FROM events WHERE run_id=? AND id>? ORDER BY id DESC LIMIT 200",
                (rid, int(after))) if rid else []
    return {**v, "events": list(reversed(rows))}


@router.delete("/api/ugs/builder/{local}")
def delete_builder(local: str, request: Request):
    c = ugs._member(request)
    ugs.need(local)
    return stop_builder(local, who=c["label"])
