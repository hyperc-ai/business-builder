"""The member's own agents, Claude Code above all: how they are signed in, started and named (DESIGN.md section 6).

Claude Code runs on the member's own Claude plan only through Anthropic's unmodified program: the member signs in there
(`claude auth login`, in the app's terminal), and the program alone keeps and uses that sign-in. This app never offers a
Claude sign-in of its own, never reads, copies or stores the token, and never sends a plan's credential through the
router. A key of the Claude Console stays the other way in, as the app has it."""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import replace
from typing import Any

from fastapi import APIRouter

router = APIRouter()

CLAUDE_VERSION = "2.1.358"                            # what Install gets
CLAUDE_OLDEST = (2, 1, 354)                           # the first whose "sonnet" is the newest Sonnet of the plan
CLAUDE_MODEL = "sonnet"
ASK_S, WAIT_S = 60.0, 20
TOO_OLD = ("Claude Code {had} is too old for the newest Sonnet. Open Agents → Claude Code → Reinstall, or enter version "
           + CLAUDE_VERSION + " under Advanced first.")
LOGIN_HELP = ("This is Claude Code, Anthropic's own program. It opens Anthropic's page in your browser, or prints its address: sign in "
              "there with your Claude account. If the page shows a code, paste it into the box below the terminal and press Send. "
              "Claude Code keeps the sign-in itself. Business Builder never sees it.")
INSTALL_HELP = ("Installing Claude Code into this app's own folder with Anthropic's official installer. It downloads about "
                "330 MB, so this can take some minutes.")

_lock = threading.Lock()
_login: dict[str, Any] = {"at": 0.0, "of": None, "said": None, "asking": False}      # what `claude auth status` said last


def _claude() -> dict:
    from bizbuilder import runtimes
    b = runtimes.claude_binary()
    ok, why = runtimes._REGISTRY["claude"].ready()
    cred = runtimes.claude_credential() if b else None
    return {"installed": bool(b), "signed_in": cred is not None, "via": ("plan" if cred[0] == "login" else "key") if cred else "",
            "ready": ok, "reason": why, "version": _version(b) if b else "", "model": str(runtimes.setting("claude_model") or CLAUDE_MODEL)}


def state() -> dict:
    """{claude: {installed, signed_in, via: "plan" | "key" (of the Claude Console, billed per use) | "", ready, reason, version,
    model}, codex: {ready}, robots: which agent works by default, model: the one HyperC's robot thinks with}."""
    from bizbuilder import runtimes

    from .models import api
    return {"claude": _claude(), "codex": {"ready": bool(runtimes._REGISTRY["codex"].ready()[0])},
            "robots": str(runtimes.setting("robot_runtime") or "hyperc"), "model": str(api._roles()["robot"] or "")}


def hides() -> list[str]:
    """What cannot work on this computer (the names of routes.py). Claude Code on Windows is written (claude_install.py) but was
    never tried there: it is shown once somebody has, or with this variable."""
    return ["claude"] if sys.platform == "win32" and os.environ.get("HCB_CLAUDE_WINDOWS") != "1" else []


def defaults() -> dict:
    """Settings a new home starts with, beside those of seeds.py."""
    return {}


# ---- Claude Code: the program

def windows_binary() -> str | None:
    """Where Anthropic's installer puts it on Windows, inside the app's own folder."""
    from bizbuilder import runtimes
    p = runtimes.CLAUDE_HOME / ".local" / "bin" / "claude.exe"
    return str(p) if p.is_file() else None


def _version(binary: str) -> str:
    from bizbuilder import runtimes
    return str(runtimes.version_of(binary, "claude") or "")


def too_old(binary: str | None) -> str:
    """Why this Claude Code cannot run the default model, "" when it can or does not say its version."""
    from bizbuilder import runtimes
    said = re.match(r"(\d+)\.(\d+)\.(\d+)", _version(binary)) if binary else None
    if not said or str(runtimes.setting("claude_model") or CLAUDE_MODEL) != CLAUDE_MODEL:
        return ""
    return TOO_OLD.format(had=said[0]) if tuple(map(int, said.groups())) < CLAUDE_OLDEST else ""


def _own_home(env: dict) -> dict:
    """On a Mac the program keeps the sign-in in the Keychain, which it finds by the member's real home folder. Robots run
    with that one, so the sign-in must as well."""
    return {**env, "HOME": str(pathlib.Path.home())} if sys.platform == "darwin" else env


# ---- Claude Code: the sign-in, as the program itself tells it

def _file() -> pathlib.Path:
    from bizbuilder import runtimes
    return runtimes.CLAUDE_CONFIG / ".credentials.json"


def _mark() -> Any:
    """Changes with a sign-in or a sign-out: when the program's own file was written. Its content is never looked at."""
    try:
        return _file().stat().st_mtime_ns
    except OSError:
        return None


def _ask(binary: str) -> bool:
    """`claude auth status`: signed in with an account there. A program that cannot say it: whether its file is there."""
    from bizbuilder import runtimes
    try:
        r = runtimes.subprocess.run([binary, "auth", "status"], capture_output=True, text=True, timeout=WAIT_S,
                                    env=_own_home(runtimes._tool_env("claude")), cwd=str(runtimes.AGENTS_DIR))
        d = json.loads(r.stdout)
        if isinstance(d, dict) and "loggedIn" in d:
            return bool(d["loggedIn"])
        if isinstance(d, dict) and "authMethod" in d:
            return d["authMethod"] != "none"
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return _mark() is not None


def claude_login(fresh: bool = False) -> bool:
    """The member is signed in to Claude Code. What it said last answers at once, and is asked again beside that."""
    from bizbuilder import runtimes
    binary = runtimes.claude_binary()
    if not binary or _mark() is None and sys.platform != "darwin":
        return False                                  # (outside a Mac the file is all there is: no need to ask)
    of = (binary, _mark())
    with _lock:
        known = _login["said"] if _login["of"] == of and not fresh else None
        due = time.monotonic() - _login["at"] > ASK_S
        beside = known is not None and due and not _login["asking"]
        if beside:
            _login["asking"] = True

    def ask() -> bool:
        said = False
        try:
            said = _ask(binary)
            return said
        finally:
            with _lock:
                _login.update(at=time.monotonic(), of=of, said=said, asking=False)
    if known is None:
        return ask()
    if beside:
        threading.Thread(target=ask, daemon=True, name="claude-status").start()
    return known


def claude_credential() -> tuple[str, str] | None:
    """In the app's form: ("login", "") for the program's own sign-in, or the Console key the member gave. The newest
    choice counts. A token an earlier version kept is thrown away: the program holds its own."""
    from bizbuilder import runtimes, vault
    if vault.secret(runtimes.V_CLAUDE_TOKEN):
        vault.delete(runtimes.V_CLAUDE_TOKEN)
        if runtimes.state("claude").get("signed_in_via") == "token":
            runtimes.set_state("claude", signed_in_at=None, signed_in_via=None)
    key = vault.secret(runtimes.V_ANTHROPIC_KEY)
    if key and runtimes.state("claude").get("signed_in_via") != "login":
        return "ANTHROPIC_API_KEY", key
    return ("login", "") if claude_login() else ("ANTHROPIC_API_KEY", key) if key else None


def remove_copies() -> None:
    """An earlier build copied the sign-in into the folder of each service's builder (ugs_builder.agent_home). Those files go,
    and nothing else there; no link is followed."""
    from bizbuilder import config, ugs_builder
    top = pathlib.Path(config.HOME) / ugs_builder.AGENT_HOMES
    try:
        homes = [d / "claude" for d in top.iterdir()] if not top.is_symlink() else []
    except OSError:
        return                                        # (no service was ever built here)
    name = ugs_builder.CRED_FILE["claude"]
    for f in [h / n for h in homes for n in (name, f".{name}.tmp")]:
        try:                                          # (a folder that cannot be looked into keeps no app from starting)
            if not any(p.is_symlink() for p in (f.parent.parent, f.parent, f)) and f.is_file():
                f.unlink()
        except OSError as e:
            print(f"[agents] an old copy of the Claude sign-in could not be removed: {type(e).__name__}", flush=True)


def remove_conversations(role: str) -> None:
    """The conversation files of every run with this role, in the folders all robots share. Nothing else, and no link is followed."""
    from bizbuilder import db, runtimes
    for r in db.q("SELECT DISTINCT runtime, thread_id FROM runs WHERE role=? AND thread_id IS NOT NULL", (role,)):
        thread = str(r["thread_id"])
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", thread):
            continue                                  # (a name that could mean another file)
        claude = r["runtime"] == "claude"
        top, names = (runtimes.CLAUDE_CONFIG / "projects", (f"{thread}.jsonl", thread)) if claude else \
            (runtimes.home(r["runtime"] or "hyperc") / "sessions", (f"rollout-*{thread}.jsonl",))
        for f in [f for n in names for f in top.rglob(n)]:
            try:
                if f.is_dir() and not f.is_symlink():
                    shutil.rmtree(f)
                else:
                    f.unlink()
            except OSError as e:
                print(f"[agents] a registration's conversation could not be removed: {type(e).__name__}", flush=True)


def sign_out_claude() -> None:
    """The program ends its own sign-in, at Anthropic and in the Mac's Keychain, before the app deletes its folder."""
    from bizbuilder import runtimes
    remove_copies()
    binary = runtimes.claude_binary()
    if binary and claude_login():
        try:
            runtimes.subprocess.run([binary, "auth", "logout"], capture_output=True, timeout=30,
                                    env=_own_home(runtimes._tool_env("claude")), cwd=str(runtimes.AGENTS_DIR))
        except (OSError, subprocess.SubprocessError):
            pass
    with _lock:
        _login.update(of=None, said=None)


def _signed_in_there(s: Any) -> None:
    from bizbuilder import events, runtimes
    if claude_login(fresh=True):
        runtimes.set_state("claude", signed_in_at=time.time(), signed_in_via="login")
        s.result = {"ok": True, "message": "Signed in. Claude Code keeps the sign-in itself."}
    elif s.purpose == "login":
        s.result = {"ok": False, "message": "Not signed in. Try again, or use an API key of the Claude Console."}
    events.state(None, "agents")


def command(cmd: Any, rid: str, purpose: str) -> Any:
    """The app's terminal command for an agent, or ours in its place. The jail comes after it."""
    if rid != "claude":
        return cmd
    if purpose == "install":
        if sys.platform != "win32":
            return replace(cmd, help=INSTALL_HELP)
        from . import claude_install
        env = {**cmd.env, "PYTHONPATH": os.pathsep.join([cmd.env.get("PYTHONPATH", ""), str(pathlib.Path(__file__).parents[1])])}
        return replace(cmd, argv=[sys.executable, "-m", "hcb_community.claude_install", cmd.argv[-1]], env=env, help=INSTALL_HELP)
    cmd = replace(cmd, env=_own_home({**cmd.env, **_bash()}))
    if purpose == "login":
        from bizbuilder import runtimes
        binary = cmd.argv[0]
        why = too_old(binary)
        if why:
            raise runtimes.NotReady(why)
        return replace(cmd, argv=[binary, "auth", "login"], on_secret=None, on_exit=_signed_in_there, help=LOGIN_HELP)
    if purpose == "interactive":
        mark = _mark()

        def done(s: Any) -> None:                     # (/login there may have changed who is signed in)
            if sys.platform == "darwin" or _mark() != mark:
                _signed_in_there(s)
        return replace(cmd, on_exit=done)
    return cmd


def _bash() -> dict:
    """On Windows Claude Code needs Git's bash: the app's own."""
    if sys.platform != "win32":
        return {}
    try:
        from winposix import shell
        return {"CLAUDE_CODE_GIT_BASH_PATH": shell.bash().replace("/", "\\")}
    except (ImportError, OSError):
        return {}


def prepare(app: Any) -> Any:
    def _prepare_claude(run: dict) -> Any:
        from bizbuilder import runtimes
        why = too_old(runtimes.claude_binary())
        if why:
            raise runtimes.NotReady(why)
        launch = app(run)
        return replace(launch, env={**launch.env, **_bash()})
    return _prepare_claude


def signed_in(rid: str, said: tuple[bool, str]) -> tuple[bool, str]:
    return said


# ---- who made what a run wrote (share.py: some makers do not allow training on it)

MAKERS = (("anthropic", "anthropic"), ("claude", "anthropic"), ("openai", "openai"), ("chatgpt", "openai"), ("gpt-", "openai"))


def _maker(name: str) -> str:
    """The maker a model's name speaks of, else "other": a wrong "openai" only keeps something back."""
    n = name.lower().replace("gpt-oss", "")           # (OpenAI's open model: anybody's to run)
    return next((who for word, who in MAKERS if word in n), "other")


def source_of(run: dict | None) -> str:
    """"hyperc" | "local" | "openai" | "anthropic" | "other": whose model wrote what is in this run (a row of `runs`)."""
    from bizbuilder import account

    from .models import registry
    run = run or {}
    rid, model = str(run.get("runtime") or "hyperc"), str(run.get("model") or "")
    said = {"codex": "openai", "claude": "anthropic", "senior_openai": "openai", "senior_claude": "anthropic"}.get(rid)
    if said or rid != "hyperc":
        return said or _maker(model)
    if not model.startswith("own/"):
        if _maker(model) != "other":
            return _maker(model)
        if not model:
            return "other"
        if account.llm_provider() != "hub":
            return "other"                            # (the member's own DeepSeek key)
        key = account.p34_key()
        if key and not account.is_free_key(key):
            return "hyperc"
        model = registry.stand_in() or ""             # (signed out, HyperC's name stands for the member's small model)
    t = registry.find(model)
    if t is None:                                     # (taken off the list since: only its name is left)
        return _maker(model)
    if t.kind.kind in ("openai", "chatgpt", "anthropic"):
        return "anthropic" if t.kind.kind == "anthropic" else "openai"
    if registry.free(t.provider):
        return "local"
    return _maker(t.model["model"]) if t.kind.kind != "deepseek" else "other"
