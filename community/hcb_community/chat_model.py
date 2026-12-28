"""Which model the Business chat and HyperC Bot's deep engine use: the one the member chose for the robots (DESIGN.md
section 6). The app names one of HyperC's for both. That one costs credits, so it is used while the robots use HyperC's as
well, or after the member said so (state.json: `chat_on_hyperc`)."""
from __future__ import annotations

import json
import threading
from typing import Any, Callable

ALLOWED = "chat_on_hyperc"
MODELS = "on the Models page"
WORDS = {
    "unfit": "{why} Test it again or choose another one " + MODELS + ".",
    "none": "The Business chat needs a model. Add one " + MODELS + ", or sign in to HyperC.",
    "left": "The Business chat used HyperC's model, and you are signed out. Choose one of your own " + MODELS
            + ", or sign in again.",
    "agent": "Your robots work in {agent}, and the Business chat cannot use it. The chat needs a second model: choose one "
             + MODELS + ".",
    "ask": "Your robots work in {agent}, and the Business chat cannot use it. Choose a second model for the chat " + MODELS
           + ", or let it use HyperC's model, which costs credits.",
    "open": "{model} · can reach everything on this computer",
    "open_own": "{model} · can reach everything on this computer",
    "jail": "{model} · runs in the app's sandbox · costs count toward your limits",
    "jail_own": "{model} · runs in the app's sandbox · you pay its provider",
    "open_line": "The chat reads everything in this business and can act on it. It is told to ask before big changes. It has no "
                 "closed space here, so its programs can reach your files.",
}
_lock = threading.Lock()
_starting = threading.local()
_line: list[str] = []                                 # the app's own sentence about what the chat can do


def _hyperc() -> str:
    from bizbuilder.bot import codex
    return codex.CODEX_MODEL


def _deepseek() -> bool:
    """The app's older switch: DeepSeek on the member's own key, past the router."""
    from bizbuilder import account
    return account.llm_provider() != "hub" and bool(account.byok_key())


def _own() -> str:
    """The own model the robots use: the chosen one, usable now or not. Without an account and without a choice the first
    that fits, but for somebody who left HyperC none: it would cost them money at another company unasked."""
    from . import seams, seeds
    from .models import registry
    if _deepseek():
        return ""
    mine = registry.choice("robot")
    if mine or seams._hyperc_key() or seeds.state().get("left_hyperc"):
        return mine
    return registry.default("robot") or ""


def _agent() -> str:
    """The name of the agent the robots work in, when it is one of the member's own (Claude Code, Codex, Grok)."""
    from bizbuilder import runtimes
    rid = runtimes.setting("robot_runtime")
    rt = runtimes.get(rid) if rid != "hyperc" else None
    return rt.name if rt else ""


def current() -> str:
    return _own() or _hyperc()


def allowed() -> bool:
    from . import seeds
    return seeds.state().get(ALLOWED) is True


def allow(yes: bool) -> None:
    from . import seeds
    seeds.remember(**{ALLOWED: yes})


def problem() -> tuple[str, str]:
    """(which one, in words) of what keeps the chat from having a model; ("", "") when it has one."""
    from . import seams, seeds
    from .models import registry
    if _deepseek():
        return "", ""
    mine, agent = _own(), _agent()
    if mine:
        why = registry.why_not(mine, "robot")
        return ("unfit", WORDS["unfit"].format(why=why)) if why else ("", "")
    if seams._hyperc_key():
        return ("ask", WORDS["ask"].format(agent=agent)) if agent and not allowed() else ("", "")
    if agent:
        return "agent", WORDS["agent"].format(agent=agent)
    return ("left", WORDS["left"]) if seeds.state().get("left_hyperc") else ("none", WORDS["none"])


def state() -> dict:
    from bizbuilder import robot_models
    code, words = problem()
    return {"label": robot_models.label(current()), "why": words, "ask": code == "ask", "hyperc": allowed()}


def sync() -> None:
    """Tell the app's chat its model. It is a name in two modules, read again at every start of a turn."""
    from bizbuilder import bizchat, bizchat_harness, robot_models

    from . import unjailed
    with _lock:
        now, free = current(), unjailed.on()
        if bizchat_harness.MODEL != now or bizchat.MODEL != now:
            bizchat_harness.MODEL = bizchat.MODEL = now
        if not _line:
            _line.append(bizchat.WORDS_UI["empty_line"])
        kind = ("open" if free else "jail") + ("_own" if now.startswith("own/") else "")
        bizchat.WORDS_UI.update(footer=WORDS[kind].format(model=robot_models.label(now)),
                                empty_line=WORDS["open_line"] if free else _line[0])


# ---- what goes in the app's places (seams_chat.py)

def other_model(thread: Any) -> bool:
    """The conversation was last held with another model than the one in force. What a provider keeps of its thinking says
    nothing to another one, so such a conversation is not resumed: the next turn starts anew and reads the chat."""
    from bizbuilder import runtimes
    last = runtimes.thread_record(thread) if isinstance(thread, str) and thread else None
    return bool(last and last["model"] and last["model"] != current())


def start_turn(app: Callable) -> Callable:
    def _start_turn(c: dict, b: dict, rows: list, pending: dict | None) -> str | None:
        return app({**c, "thread_id": None} if other_model(c.get("thread_id")) else c, b, rows, pending)
    return _start_turn


def deep_start(app: Callable) -> Callable:
    def start(which: Any) -> None:
        """The deep engine looks its saved conversation up with `valid_thread`, here and when a run has ended. Only here may a
        conversation of another model count as none: at the end of a run that would send its messages once more."""
        _starting.now = True
        try:
            return app(which)
        finally:
            _starting.now = False
    return start


def valid_thread(app: Callable) -> Callable:
    def valid_thread(v: Any) -> str | None:
        thread = app(v)
        return None if thread and getattr(_starting, "now", False) and other_model(thread) else thread
    return valid_thread


def admit(app: Callable) -> Callable:
    def _chat_admit(run: dict, body: bytes) -> tuple[Any, str | None]:
        """A turn keeps the model it began with. The app would refuse its next call once the member chose another one."""
        from bizbuilder import bizchat_harness
        try:
            asked = json.loads(body or b"{}").get("model")
        except (ValueError, AttributeError):
            asked = None
        if not asked or asked != run.get("model") or asked == bizchat_harness.MODEL:
            return app(run, body)
        refused, _ = app(run, json.dumps({"model": bizchat_harness.MODEL}).encode())
        return refused, asked
    return _chat_admit
