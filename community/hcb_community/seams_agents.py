"""The seams of the member's own agents and plans (DESIGN.md section 6). Part of the table in seams.py."""
from __future__ import annotations

import os
import pathlib
import sys
from dataclasses import replace
from typing import Any, Callable

from .seam import Seam


def _known_values(app: Callable) -> Callable:
    def known_values() -> list[str]:
        from . import chatgpt
        return sorted({*app(), *chatgpt.secrets()}, key=len, reverse=True)
    return known_values


def _defaults(app: dict) -> dict:
    from . import agents_own
    return {**app, "claude_model": agents_own.CLAUDE_MODEL, "claude_version": agents_own.CLAUDE_VERSION}


def _claude_binary(app: Callable) -> Callable:
    def claude_binary() -> str | None:
        from . import agents_own
        return app() or (agents_own.windows_binary() if sys.platform == "win32" else None)
    return claude_binary


def _claude_credential(_app: Callable) -> Callable:
    def claude_credential() -> tuple[str, str] | None:
        from . import agents_own
        return agents_own.claude_credential()
    return claude_credential


def _remove_claude(app: Callable) -> Callable:
    def remove_claude_binary() -> None:
        from bizbuilder import runtimes
        runtimes._rmtree(runtimes.CLAUDE_HOME / ".local" / "bin" / "claude.exe")
        app()
    return remove_claude_binary


def _store_no_token(_app: Callable) -> Callable:
    def store_claude_token(token: str) -> None:
        """A plan's token is the program's own: this app keeps none."""
    return store_claude_token


def _leaves(app: Callable) -> Callable:
    """Sign out, and Delete, which takes the sign-in along."""
    def leave(rid: str) -> Any:
        from bizbuilder import runtimes

        from . import agents_own
        if rid == "claude" and not (app.__name__ == "delete" and runtimes.runs_using(rid)):
            agents_own.sign_out_claude()
        return app(rid)
    return leave


def _empty_claude(app: Callable) -> Callable:
    """Delete empties Claude Code's folder and leaves it there: a robot in the jail has a cover on it (isolation.jail_argv),
    which would go with the folder and show that robot a later sign-in."""
    def _rmtree(p: pathlib.Path) -> None:
        from bizbuilder import runtimes
        if p != runtimes.CLAUDE_DIR or p.is_symlink() or not p.is_dir():
            return app(p)
        for inside in list(p.iterdir()):
            app(inside)
    return _rmtree


def _builder_home(app: Callable) -> Callable:
    """The app gives a service's builder a folder of its own, with a copy of the sign-in. Claude Code's is never copied: on a
    plan the builder works in the program's one folder, with a Console key in its own without that file."""
    from . import agents_own
    agents_own.remove_copies()                        # (seams are made once, at the app's start)

    def agent_home(launch: Any, local: str, *, homes: str = "") -> pathlib.Path | None:
        if launch.runtime != "claude":
            return app(launch, local, homes=homes)
        if "ANTHROPIC_API_KEY" not in launch.env:
            return pathlib.Path(launch.home)
        return app(replace(launch, home=pathlib.Path(os.devnull)), local, homes=homes)     # (nothing there to copy)
    return agent_home


def _forget_registration(app: Callable) -> Callable:
    """When a registration ended, the app deletes its robot's folder and with it the robot's own conversations. Two kinds stand
    elsewhere here, in the agent's one folder: Claude Code's on a plan (above), and any agent's where there is no jail."""
    def forget(reg: dict) -> None:
        from bizbuilder import registration_run

        from . import agents_own
        app(reg)
        if not registration_run.live(reg):            # (the app waits for that robot's end as well, and comes again)
            agents_own.remove_conversations(registration_run.role(reg))
    return forget


def _prepare_claude(app: Callable) -> Callable:
    from . import agents_own
    return agents_own.prepare(app)


def _ready_claude(app: Callable) -> Callable:
    def ready() -> tuple[bool, str]:
        from bizbuilder import runtimes

        from . import agents_own
        ok, why = app()
        old = agents_own.too_old(runtimes.claude_binary()) if ok else ""
        return (False, old) if old else (ok, why)
    return ready


SEAMS: tuple[Seam, ...] = (
    Seam("vault.known_values", "", _known_values, "the tokens of a ChatGPT plan are masked everywhere"),
    Seam("runtimes.DEFAULTS", dict, _defaults, "Claude Code starts on the plan's newest Sonnet, in a version that has it"),
    Seam("runtimes.claude_binary", "", _claude_binary, "its name on Windows"),
    Seam("runtimes.claude_credential", "", _claude_credential, "a Claude plan is signed in to in Claude Code alone, which keeps the token"),
    Seam("runtimes.store_claude_token", "token", _store_no_token, "so this app never stores one"),
    Seam("runtimes.remove_claude_binary", "", _remove_claude, "its name on Windows"),
    Seam("runtimes.logout", "rid", _leaves, "Claude Code ends its own sign-in"),
    Seam("runtimes.delete", "rid", _leaves, "the same before its folder goes"),
    Seam("runtimes._rmtree", "p", _empty_claude, "which stays, empty: a running robot's cover lies on it"),
    Seam("ugs_builder.agent_home", "launch, local, *, homes", _builder_home, "a Claude sign-in is never copied"),
    Seam("registration_run.forget", "reg", _forget_registration, "a registration's conversations go with it, wherever they stand"),
    Seam("runtimes._REGISTRY[claude].prepare", "run", _prepare_claude, "a version too old for the default model is said before a run"),
    Seam("runtimes._REGISTRY[claude].ready", "", _ready_claude, "and on the Agents page"),
)
