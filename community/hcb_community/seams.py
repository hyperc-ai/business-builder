"""The places where the community edition changes how the hosted app behaves, all of them, in one table.

Nothing under bizbuilder/ is edited (DESIGN.md section 1). Each seam names a module, an attribute, what we wrote against
(the parameters of a function, the type of a value) and what goes in its place. `apply` checks all of them before it
replaces the first one: when the app moved, the start fails and says which seam, and never runs half patched."""
from __future__ import annotations

import functools
import importlib
import inspect
import os
import pathlib
import shlex
import sys
import threading
import types
from dataclasses import replace
from typing import Any, Callable

from . import members_own, seams_agents, seams_chat, seams_engine, signedout, systems
from .seam import Instead, Seam, SeamError, keep as _keep, parameters


def _in(module: str, name: str) -> Callable:
    """A replacement that has its own file: `name` of that module, called with the original."""
    return lambda app: getattr(importlib.import_module(f".{module}", __package__), name)(app)


# ---------------------------------------------------------------------------------------------------------------------
# models: the app speaks to the router on this computer, never to a provider or to the hub itself
# ---------------------------------------------------------------------------------------------------------------------

def _models():
    from . import models
    return models


def own_models() -> bool:
    return bool(_models().has_own())


def _hyperc_key() -> str:
    """The member's HyperC key when HyperC's models take it. A free key is not one: the hub knows no account for it."""
    from bizbuilder import account
    key = account.p34_key() or ""
    return "" if account.is_free_key(key) else key


def router_url() -> str:
    from . import gateway
    return gateway.address("llm/v1")


def router_key() -> str:
    """The bearer the router takes: the gateway's own token, also when signed in. It is what a robot's program gets in
    its environment, and it works on this computer only; the router adds the member's key where HyperC needs it."""
    from . import shared
    return shared.gateway_secrets()["token"]


def _endpoint(app: Callable) -> Callable:
    def endpoint():
        from bizbuilder import account
        if account.llm_provider() != "hub":
            return app()
        return router_url(), router_key()
    return endpoint


def _llm_provider(app: Callable) -> Callable:
    def llm_provider() -> str:
        said = app()
        if said != "hub" and not _hyperc_key() and own_models():
            return "hub"                              # (the word means "through the router" here)
        return said
    return llm_provider


def _transport(_none: None) -> Any:
    import httpx

    class ToRouter(httpx.BaseTransport):
        """robot_models' own client: the hub's model list is asked of the router, which has the member's models too."""

        def __init__(self) -> None:
            self.inner = httpx.HTTPTransport()

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            from bizbuilder import config
            if str(request.url).startswith(f"{config.HUB_URL}/llm/v1/models"):
                url = httpx.URL(f"{router_url()}/models", query=request.url.query or None)
                headers = [(k, v) for k, v in request.headers.multi_items() if k.lower() != "host"]
                request = httpx.Request(request.method, url, headers=headers, extensions=request.extensions)
            return self.inner.handle_request(request)

        def close(self) -> None:
            """The app closes its client after every call; the connections behind it stay for the next one."""

    return ToRouter()


def _robot_account(account: Any) -> Any:
    def p34_key() -> str:
        return account.p34_key() or (router_key() if own_models() else "")
    return Instead(account, p34_key=p34_key)


def _deliver(app: Callable) -> Callable:
    """A robot's idea that waited to be sent when the member turned the switch off waits for the member now. The app looks at
    the switch only when the robot writes the idea."""
    @functools.wraps(app)
    def deliver(iid: str, *, member_saw: bool = False, **more) -> dict | None:
        from bizbuilder import improvements
        row = improvements._row(iid)
        if row and not member_saw and row["source"] == "agent" and row["status"] in improvements.SENDABLE \
                and not improvements.send_at_once():
            return row if row["status"] != "queued" else improvements._set(iid, status="draft", hold="review", error=None)
        return app(iid, member_saw=member_saw, **more)
    return deliver


def _search_model(app: Callable) -> Callable:
    def search_model() -> str:
        """Signed out, HyperC's search model is not there, and is not needed (websearch.search below). The app would write into
        the console that HyperC does not offer it any more."""
        from bizbuilder import db, robot_models
        if not _without_account():
            return app()
        want = str(db.get_setting("search_model", robot_models.DEFAULT_MAIN) or robot_models.DEFAULT_MAIN)
        return want if robot_models.is_offered(want, "any") else robot_models.default_model("main")
    return search_model


NO_ACCOUNT = "This needs a HyperC account, and nobody is signed in here. Sign in to HyperC in Settings first."


def _hub_usage(app: Callable) -> Callable:
    def hub_usage(since: float) -> list[dict] | None:
        """HyperC is asked what this app's calls cost only for an account of HyperC's: signed out nothing goes there."""
        return app(since) if _hyperc_key() else None
    return hub_usage


def _without_account() -> bool:
    """Robots can only run on the member's own models: nobody is signed in."""
    from bizbuilder import account
    return not _hyperc_key() and account.llm_provider() == "hub" and own_models()


def _chosen(role: str) -> str:
    """The own model the member chose for a role, while the app's models go through the router; else ""."""
    from bizbuilder import account

    from .models import registry
    return registry.choice(role) if account.llm_provider() == "hub" else ""


def _install_model(app: Callable) -> Callable:
    def install_model() -> str:
        """An own model stays the choice also while it cannot be used: the app would move to HyperC's, which is charged.
        Signed out, HyperC's models are not there. The app would tell the member that HyperC removed them."""
        from bizbuilder import db, robot_models
        mine = _chosen("robot")
        if mine:
            return mine
        if not _without_account():
            return app()
        want = str(db.get_setting("exec_model", robot_models.DEFAULT_MAIN) or "")
        return want if robot_models.is_offered(want) else robot_models.default_model("main")
    return install_model


def _small_model(app: Callable) -> Callable:
    def small_model() -> str:
        """The same for the supervisor. The router refuses its calls while the chosen model cannot do them."""
        from bizbuilder import robot_models

        from .models import registry
        mine = _chosen("small")
        if mine:
            return mine
        return (registry.stand_in() or robot_models.DEFAULT_SMALL) if _without_account() else app()
    return small_model


SIGNED_OUT = "{label} is one of HyperC's models, and you are signed out. Sign in again, or choose one of your own models"
UNFIT = "The chosen model cannot be used now, and no other one takes its place."
NONE_FITS = "None of your own models can run robots. Add one that passes its test on the Models page, or sign in to HyperC"


def _resolve(app: Callable) -> Callable:
    def resolve(b: dict | None) -> dict:
        """A business whose own model cannot be used now waits: the app would move it to HyperC's, which is charged.
        After the member signed out, a business that worked on HyperC's models waits for their choice: their own
        models cost them money at another company. Without an account it also waits while no own model can run robots."""
        from bizbuilder import account, db, robot_models

        from . import seeds
        from .models import registry
        got = app(b)
        if not b or account.llm_provider() != "hub" and not _without_account():
            return got
        want = str((b.get("meta") or {}).get("robot_model") or "") or registry.choice("robot")
        if want.startswith("own/"):
            why = registry.why_not(want, "robot")
            if why:
                return {**got, "model": want, "wanted": want, "state": "refused",
                        "why": f"{UNFIT} {why} Test it again or choose another one on the Models page"}
            return got if got["model"] == want else {**got, "model": want, "state": "ok", "why": ""}
        if not _without_account():
            return got
        want = got["wanted"] or str(db.get_setting("exec_model", "") or robot_models.DEFAULT_MAIN)
        if seeds.state().get("left_hyperc") and not want.startswith("own/"):
            why = SIGNED_OUT.format(label=robot_models.label(want))
        elif not str(got["model"]).startswith("own/"):
            why = NONE_FITS
        else:
            return got
        return {**got, "model": want, "wanted": want, "state": "refused", "why": why}
    return resolve


STEPS = "hyperc_steps"                                # state.json: the member lets the steps below use HyperC's model


PINNED = ("risk_step", "investigation", "item_investigation")   # …and the runs that the app pins to that model


def _keeps_to_own(b: dict | None) -> bool:
    """Signed in, on an own model, and the member did not allow HyperC's for single steps: nothing goes there unasked."""
    from bizbuilder import account, robot_models

    from . import seeds
    return bool(_hyperc_key()) and account.llm_provider() == "hub" and not seeds.state().get(STEPS) \
        and str(robot_models.resolve(b)["model"]).startswith("own/")


def _unpinned(run: dict | None, b: dict | None = None) -> dict | None:
    """`run` without the app's own pin to HyperC's model (outcome paths, the risk strategy, investigations). A model the
    member chose for one run stays."""
    from bizbuilder import db
    if not isinstance(run, dict):
        return run
    meta = run.get("meta")
    meta = (meta if isinstance(meta, dict) else db.jload(meta, {})) or {}
    if str(meta.get("model_pin") or "own/").startswith("own/") or not any(meta.get(k) for k in PINNED):
        return run
    if not _keeps_to_own(b or (db.business(run["business_id"]) if run.get("business_id") else None)):
        return run
    return {**run, "meta": {k: v for k, v in meta.items() if k != "model_pin"}}


def _hyperc_model(app: Callable) -> Callable:
    def hyperc_model(run: dict | None, b: dict | None = None) -> tuple[str, str | None]:
        return app(_unpinned(run, b), b)
    return hyperc_model


def _prepare_hyperc(app: Callable) -> Callable:
    def prepare(run: dict) -> Any:
        return app(_unpinned(run))
    return prepare


def _free_search(business_id: str | None) -> bool:
    """HyperC's web searches are charged. On an own model the app's free one answers, unless the member allowed them, or
    chose a search in Settings."""
    from bizbuilder import db
    return db.get_setting("search_provider", "auto") == "auto" \
        and _keeps_to_own(db.business(business_id) if business_id else None)


def _search(app: Callable) -> Callable:
    def search(q: str, n: int = 8, *, order: Any = None, business_id: str | None = None, **kw: Any) -> dict:
        if not order and _free_search(business_id):
            order = ("bing_rss",)
        return app(q, n, order=order, business_id=business_id, **kw)
    return search


def _responses(app: Callable) -> Callable:
    def responses(body: dict, **kw: Any) -> dict:
        """A text that would search the web by HyperC's model (the explanations of a task) is written without it. HyperC Bot
        (`product`) is HyperC's own service and always on its model."""
        from bizbuilder import llm, websearch
        if websearch.HOSTED_TOOL in (body.get("tools") or []) and not kw.get("product") \
                and _free_search(kw.get("business_id")):
            raise llm.LLMError("HyperC's web search is charged, and this app keeps to your own model (Models page)")
        return app(body, **kw)
    return responses


def _on_own_models() -> bool:
    from bizbuilder import robot_models
    return _without_account() or own_models() and robot_models.install_model().startswith("own/")


def _pays(app: Callable) -> Callable:
    def _pays_hyperc() -> str:
        return "your own accounts at the providers of your models" if _on_own_models() else app()
    return _pays_hyperc


def _signed_in(app: Callable) -> Callable:
    def signed_in(rid: str) -> tuple[bool, str]:
        from . import agents_own
        ok, how = agents_own.signed_in(rid, app(rid))
        return ok, "your own models" if ok and rid == "hyperc" and _on_own_models() else how
    return signed_in


OWN_NOTE = "Robots use the models you added on the Models page. You pay their providers directly."


def _capabilities(app: Callable) -> Callable:
    def capabilities() -> dict:
        from bizbuilder import tier

        from . import engine
        caps = app()
        try:
            why = tier.datagw_refusal()
        except Exception:  # noqa: BLE001 - as the app does: never a reason for this to fail
            why = None
        caps.update(datagw=not why, datagw_note=why)
        if own_models():
            caps["llm_ready"] = caps["llm_ready"] or caps["llm_provider"] == "hub"
            if not _hyperc_key():
                caps["notes"] = [n for n in caps["notes"] if "DeepSeek key" not in n] + [OWN_NOTE]
        return engine.caps(caps)
    return capabilities


def _datagw_refusal(app: Callable) -> Callable:
    def datagw_refusal() -> str | None:
        from . import datagw
        return app() or datagw.refusal()
    return datagw_refusal


# ---------------------------------------------------------------------------------------------------------------------
# robots and the scripts they write (isolation.py)
# ---------------------------------------------------------------------------------------------------------------------

def _python(env: dict[str, str]) -> dict[str, str]:
    """Robots are told to write $HCB_PYTHON without quotes, so the path may hold no space. On a Mac the app's own name
    has two, on Windows the member's name often one."""
    if _spaced(env.get("HCB_PYTHON", "")):
        env["HCB_PYTHON"] = _short_python()
    return env


def _spaced(path: str) -> bool:
    return any(c.isspace() for c in path)


def _short_python() -> str:
    """A small script in the app's home that starts our Python. Where that has a space too, and on Windows, the name
    alone: our Python's folder is the first on a robot's PATH."""
    from . import shared
    p = shared.home() / "python3"
    if sys.platform == "win32" or _spaced(str(p)):
        return os.path.basename(sys.executable)
    script = f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n'
    if not p.exists() or p.read_text(encoding="utf-8") != script:
        new = p.with_name(f"python3.{threading.get_ident()}")
        new.write_text(script, encoding="utf-8")
        new.chmod(0o755)
        new.replace(p)
    return str(p)


def _launch_codex(app: Callable) -> Callable:
    def start(run: dict, launch: Any, folder: str) -> None:
        """Codex runs a robot's commands in a login shell. On Debian and on a Mac that one makes a new PATH, and then
        `hcb` is not found, or another Python answers. So: the plain shell, with the PATH the robot was given.
        Its plugins are off: for them it asks GitHub and OpenAI at every start, and robots have none."""
        app(run, replace(launch, args=("-c", "allow_login_shell=false", "-c", "features.plugins=false", *launch.args)),
            folder)
    return start


def _agent_tools(module: Any) -> Any:
    def run(argv: Any, *a: Any, **kw: Any) -> Any:
        """`codex login status`, `claude --version` and their like (runtimes.py runs nothing else)."""
        from . import isolation
        if kw.get("env") is not None:
            kw["env"] = isolation.marked(isolation.clean_env(kw["env"]))
        return module.run(isolation.tool(argv), *a, **kw)
    return Instead(module, run=run)


def _terminal_command(app: Callable) -> Callable:
    def terminal_command(rid: str, purpose: str) -> Any:
        """The member's terminal for an agent: its sign-in, its test. Ours alone stays outside: it asks for the xAI key
        and puts it into the vault, which nothing in the jail can open."""
        from bizbuilder import runtimes

        from . import agents_own, isolation
        cmd = agents_own.command(app(rid, purpose), rid, purpose)
        if cmd.argv[0] == sys.executable:
            return cmd
        try:
            argv = isolation.tool(cmd.argv, cmd.cwd if purpose == "test" else None, stays=True)
        except OSError as e:
            raise runtimes.NotReady(str(e)) from None
        return replace(cmd, argv=argv, env=isolation.marked(cmd.env))
    return terminal_command


def _run_env(app: Callable) -> Callable:
    def run_env(run: dict, launch: Any) -> dict[str, str]:
        from bizbuilder import codex_runner

        from . import isolation, unjailed
        env = _python(app(run, launch))
        if run.get("role") in (codex_runner.BOT_ROLE, codex_runner.CHAT_ROLE):
            return unjailed.env(run, env)             # (built from the app's own allowlist for their own jail)
        # the agent's own key stays, also when the member has the same one in their shell
        given = {k: v for k, v in launch.env.items() if env.get(k) == v}
        return isolation.marked({**isolation.clean_env(env), **given})
    return run_env


def _stop(app: Callable) -> Callable:
    def stop(run_id: str, reason: str, *, meta: dict | None = None) -> tuple[bool, bool]:
        """The app ends a robot's process group. A program the robot started in a session of its own goes on; where
        there is no jail that ends it, it is ended here."""
        from . import isolation
        ended, signalled = app(run_id, reason, meta=meta)
        if ended and signalled and not isolation.jailed():
            isolation.end_run(run_id)
        return ended, signalled
    return stop


def _script_env(app: Callable) -> Callable:
    def _env(b: dict) -> dict:
        from . import isolation
        return isolation.marked(isolation.clean_env(_python(app(b))))
    return _env


def _robots_wrap(app: Callable) -> Callable:
    def robots_wrap(cmd: list[str]) -> list[str]:
        from . import isolation
        return app(isolation.wrap(cmd))
    return robots_wrap


EXIT_CHILD = "bizbuilder.exit_child"


def _run_process(app: Callable) -> Callable:
    def run_process(op: Any, args: Any, **kw: Any) -> dict:
        """The app runs its own helpers and the robots' scripts with the same function. The robots' are the ones that
        go through a shell (collectors, monitors, process steps) and the exit service's test."""
        from . import isolation
        if isolation.jailed():
            if kw.get("shell"):
                args, kw = isolation.wrap(["/bin/sh", "-c", args]), {**kw, "shell": False}
            elif isinstance(args, (list, tuple)) and EXIT_CHILD in args:
                args = isolation.wrap(list(args))
        return app(op, args, **kw)
    return run_process


def _exit_subprocess(module: Any) -> Any:
    def popen(argv: Any, *a: Any, **kw: Any) -> Any:
        from bizbuilder import execution

        from . import isolation
        if isinstance(argv, list) and EXIT_CHILD in argv:
            at = argv.index(EXIT_CHILD) - 2           # (what stands before the Python joins a memory group first)
            argv = argv[:at] + isolation.wrap(argv[at:], grace=float(execution.STOP_GRACE_S) + 1)
        return module.Popen(argv, *a, **kw)
    return Instead(module, Popen=popen)


def _jail_roots(app: Callable) -> Callable:
    def jail_roots() -> list[tuple[int, str]]:
        """The app refuses its own jailed processes every route but the robots' commands (ugs.jailed_peer, app.gate).
        A robot in our jail is one of them: with the member's routes it could open the member's terminal, which runs
        outside. "builder" is the app's word for a process that may use /api/agent/ and nothing else."""
        from bizbuilder import codex_runner, execution

        from . import isolation
        out = app()
        if not isolation.jailed():
            return out
        known = {pid for pid, _kind in out}
        for p in list(codex_runner._procs.values()):
            if p.pid not in known and p.poll() is None:
                out.append((int(p.pid), "builder"))
        for p in list(execution._procs.values()):
            if p["proc"].poll() is None:
                out.append((int(p["proc"].pid), "builder"))
        # (a service of the member's is in `known` as "service", which may use nothing at all: it stays that)
        out += [(int(pid), "builder") for pid in _scripts() if pid not in known]
        return out
    return jail_roots


def _scripts() -> list[int]:
    """The jailed scripts that run now: the memory broker knows every one the app started."""
    from bizbuilder import ram
    with ram._lock:
        ops = [o for o in ram._ops.values() if o.pid]
    return [o.pid for o in ops if o.kind in ("collector", "monitor") or o.kind == "service" and o.name.startswith("exit-")]


# ---------------------------------------------------------------------------------------------------------------------
# this gateway's addresses and its keys: in no console line, no error and no diagnostics
# ---------------------------------------------------------------------------------------------------------------------

def _stored(app: Callable) -> Callable:
    def _no_cart_links(s: str) -> str:
        from . import gateway
        return app(gateway.unnamed(s))
    return _no_cart_links


def _claim_run(app: Callable) -> Callable:
    def claim_run(run_id: str, frm: tuple[str, ...], to: str, *, meta: dict | None = None, **fields: Any) -> bool:
        from . import gateway
        if fields.get("error"):
            fields["error"] = gateway.unnamed(fields["error"])
        return app(run_id, frm, to, meta=meta, **fields)
    return claim_run


def _secret_values(app: Callable) -> Callable:
    def secret_values() -> list[str]:
        """What the app masks wherever it shows, stores or sends a text."""
        from . import shared, unjailed
        return [*app(), *shared.gateway_secrets().values(), *unjailed.secrets()]
    return secret_values


def _closed_space(app: Callable) -> Callable:
    def closed_space() -> bool:
        """The company details' card says it when this computer has no closed space for the robots."""
        from . import isolation
        return isolation.jailed()
    return closed_space


# ---------------------------------------------------------------------------------------------------------------------
# the browser
# ---------------------------------------------------------------------------------------------------------------------

def _local_installed(app: Callable) -> Callable:
    def local_installed() -> bool:
        """A registration waits, and says why, until the robots' browser was downloaded."""
        from . import browser_setup
        return browser_setup.installed() is not None
    return local_installed


def _options(app: list) -> list:
    return [o for o in app if not o.startswith("Upgrade")]


def _launch_args(app: list) -> list:
    return [a for a in app if a != "--no-sandbox"]


def _ua_form(app: str) -> str:
    system = {"win32": "Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}.get(sys.platform)
    return app.replace("X11; Linux x86_64", system) if system else app


def _ua_like(now: Any) -> str | None:
    fits = isinstance(now, str) and "(X11; Linux x86_64)" in now and "{major}" in now
    return None if fits else "is not the user agent's form any more"


def _gate_for(_app: Callable) -> Callable:
    def _gate_for(bid: str, cache: dict, url: str | None = None) -> bool:
        """Whether Google refuses "Sign in with Google" before anybody tried. The app takes that for granted of a browser on
        a hosted machine, and leaves the step out. This one runs at the member's own address: the step is tried, and
        Google's page says it when it refuses (browser.gate_note, which the app follows)."""
        return False
    return _gate_for


# what the app says of the robots' browser, and what is true of one on the member's own computer: [part of the words, ours]
ON_A_SERVER = {"state_gate": (" (it runs on our server)", ""),
               "google_gate": (" (it is an automated browser on our server)", " (a robot drives it)"),
               "unsupported": (" (it runs on a server)", "")}


def _signin_words(app: dict) -> dict:
    for name, (theirs, ours) in ON_A_SERVER.items():
        app[name] = app[name].replace(theirs, ours)   # (in place, as `_defaults`)
    return app


def _signin_words_like(now: Any) -> str | None:
    try:
        moved = [n for n, (theirs, _) in ON_A_SERVER.items() if theirs not in now[n]]
    except (TypeError, KeyError) as e:
        return f"has no words {e}"
    return f"says something else now: {', '.join(moved)}" if moved else None


def _launch_context(app: Callable) -> Callable:
    def launch_persistent_context(self: Any, user_data_dir: Any, **kw: Any) -> Any:
        from . import browser_setup, system_browser
        return system_browser.launch(user_data_dir, kw, lambda d, **mine: app(self, d, **mine), lambda: browser_setup.launch(
            lambda **more: app(self, user_data_dir, **{**kw, **more}), kw))
    return launch_persistent_context


def _launch_browser(app: Callable) -> Callable:
    """A browser without a profile (a sign-in's test browser): the same sandbox, the same words when it is missing."""
    def launch(self: Any, **kw: Any) -> Any:
        from . import browser_setup
        return browser_setup.launch(lambda **more: app(self, **{**kw, **more}), kw)
    return launch


def _click_like(now: Any) -> str | None:
    got = parameters(now)
    return None if got.startswith("self, selector, *, ") else f"takes ({got})"


def _click(app: Callable) -> Callable:
    @functools.wraps(app)
    def click(self: Any, selector: str, **kw: Any) -> Any:
        from . import system_browser
        return system_browser.click(self, selector, lambda: app(self, str(selector), **kw))
    return click


def _wait_like(now: Any) -> str | None:
    got = parameters(now)
    return None if got.startswith("self, selector, *, ") and "state" in got else f"takes ({got})"


def _wait_for(app: Callable) -> Callable:
    @functools.wraps(app)
    def wait_for_selector(self: Any, selector: str, **kw: Any) -> Any:
        from . import system_browser
        if isinstance(selector, system_browser.Upload):      # (the field that takes the files is hidden on most pages)
            kw["state"] = "attached"
        return app(self, str(selector), **kw)
    return wait_for_selector


def _rule_click(app: Callable) -> Callable:
    @functools.wraps(app)
    def rule_click(self: Any, pg: Any, a: dict, el: Any) -> None:
        """The app asks this about the very element that a robot's click presses next."""
        from . import system_browser
        app(self, pg, a, el)
        system_browser.next_click(el, a.get("selector"))
    return rule_click


def _handle_click(app: Callable) -> Callable:
    @functools.wraps(app)
    def click(self: Any, **kw: Any) -> Any:
        from . import system_browser
        return system_browser.press(self, lambda: app(self, **kw))
    return click


def _handoff(app: Callable) -> Callable:
    def _handoff(ctx: dict, b: dict, reason: str, login: str, *, signin: bool = False) -> dict:
        from . import system_browser
        return system_browser.handoff(app, ctx, b, reason, login, signin)
    return _handoff


def _viewport(app: Callable) -> Callable:
    def set_viewport_size(self: Any, viewport_size: Any) -> None:
        """A real window keeps its size: the member works in it, and would not see what is below its edge."""
        from . import system_browser
        if not system_browser.is_ours(self.context):
            app(self, viewport_size)
    return set_viewport_size


def _handlers(app: dict) -> dict:
    """In the app's own table: its later parts add their commands to it."""
    from . import system_browser
    app["browser"] = system_browser.robots_command(app["browser"])
    return app


def _note_launched(app: Callable) -> Callable:
    def note_launched(ctx: Any, ua: str) -> None:
        from . import system_browser
        if not system_browser.is_ours(ctx):           # (its version is not the one the robots' own browser has)
            app(ctx, ua)
    return note_launched


def _member_present(app: Callable) -> Callable:
    def _member_present(bid: str) -> bool:
        from . import system_browser
        return app(bid) or system_browser.working(bid)
    return _member_present


def _give_back(app: Callable) -> Callable:
    def give_back(bid: str, who: str | None = None, task: int | None = None, source: str = "app") -> dict:
        from . import system_browser
        system_browser.end_signin(bid)
        system_browser._lent.discard(bid)
        return app(bid, who, task, source)
    return give_back


def _call(app: Callable) -> Callable:
    @functools.wraps(app)
    def call(cmd: str, timeout: float = app.__defaults__[0], **args: Any) -> dict:
        from . import system_browser
        return system_browser.command(app, cmd, timeout, args)
    return call


def _take(app: Callable) -> Callable:
    def take(bid: str, task: int | None = None, url: str | None = None, *, member: bool = True) -> dict:
        """The browser's thread hears of it as it does of a release: file dialogs are the member's now."""
        from bizbuilder import browser

        from . import system_browser
        had = (browser._control.get(bid) or {}).get("who") == "human"
        out = app(bid, task, url, member=member)
        if not had and system_browser.window_of(bid):
            browser._post("persist", business_id=bid)
        return out
    return take


def _cloud_start(app: Callable) -> Callable:
    @functools.wraps(app)
    def start(bid: str, *a: Any, **kw: Any) -> dict:
        from . import system_browser
        system_browser._dead.discard(bid)            # (what comes is no window of ours)
        system_browser.bring(bid)
        return app(bid, *a, **kw)
    return start


def _reviews(app: tuple) -> tuple:
    """The state review gives a browser back that nobody watches in the app. The member works in its window."""
    def check_browser(cx: Any) -> None:
        from bizbuilder import browser

        from . import system_browser
        held = {b: browser._viewers.get(b) for b in list(browser._control) if b in system_browser._plain or system_browser.working(b)}
        browser._viewers.update(dict.fromkeys(held, cx.now))
        try:
            old(cx)
        finally:
            for b, at in held.items():
                if browser._viewers.get(b) == cx.now:
                    browser._viewers.pop(b) if at is None else browser._viewers.update({b: at})
    old = next(f for f in app if f.__name__ == "check_browser")
    return tuple(check_browser if f is old else f for f in app)


def _the_handoff(t: dict) -> bool:
    """Whether this was the open question of the page the member has now. An older one may still be open beside it."""
    from bizbuilder import browser_session
    if t.get("category") != "browser_handoff" or t.get("status") != "open":
        return False
    last = browser_session.open_handoff(t["business_id"])
    return not last or last["id"] <= t["id"]


def _answer(app: Callable) -> Callable:
    @functools.wraps(app)
    def _answer_task(tid: int, ans: str, who: str = app.__defaults__[0], route: bool = False) -> str:
        from bizbuilder import caller, db

        from . import system_browser
        t = db.q1("SELECT id, business_id, category, status FROM tasks WHERE id=?", (tid,))
        if t and caller.is_member(who) and _the_handoff(t):
            system_browser.answered(t["business_id"])
        return app(tid, ans, who, route)
    return _answer_task


def _task_closed(app: Callable) -> Callable:
    def task_closed(t: dict, op: str, who: str) -> None:
        from . import system_browser
        app(t, op, who)
        if op != "reopen" and _the_handoff(t):
            system_browser.answered(t.get("business_id"))
    return task_closed


def _later(app: Callable) -> Callable:
    def later(bid: str, tid: int | None, who: dict, ask: Callable[..., int]) -> dict:
        from . import system_browser
        out = app(bid, tid, who, ask)                # (first: it may refuse, and then the window stays)
        system_browser.answered(bid)
        return out
    return later


def _archive_browser(app: Callable) -> Callable:
    def _close_browser(bid: str) -> list[str]:
        from . import system_browser
        system_browser.end_signin(bid)
        return app(bid)
    return _close_browser


def _forget(app: Callable) -> Callable:
    def forget(bid: str) -> None:
        from . import system_browser
        system_browser.end_signin(bid, system_browser.END_S)
        app(bid)
    return forget


def _shutdown(app: Callable) -> Callable:
    def shutdown(timeout: float = app.__defaults__[0]) -> None:
        from . import system_browser
        system_browser.end_all()
        app(timeout)
    return shutdown


# ---------------------------------------------------------------------------------------------------------------------

LICENSES = "License checks are answered even with telemetry off"


def _tips(app: dict) -> dict:
    """HyperC asks a hosted app about a market's license with a command, and this edition takes no commands."""
    t = app["telemetry"]
    return {**app, "telemetry": {**t, "tip": t["tip"].partition(LICENSES)[0] +
                                 "HyperC cannot ask this app which businesses use a market's license. Before you sell or "
                                 "give away your last license of a market, delete its businesses here."}}


def _tips_like(now: Any) -> str | None:
    try:
        return None if LICENSES in now["telemetry"]["tip"] else "says something else about licenses now"
    except (TypeError, KeyError):
        return "has no words about telemetry any more"


def _defaults(app: dict) -> dict:
    from . import seeds
    app.update(seeds.defaults())                      # (in place: other modules hold the same dict)
    return app


def _process_kinds(now: Any) -> str | None:
    return None if hasattr(now, "values") else "is not a table of processes any more"


def _launch_like(*more: str) -> Callable[[Any], str | None]:
    def like(now: Any) -> str | None:
        missing = {"headless", "args", "chromium_sandbox", *more} - set(inspect.signature(now).parameters)
        return f"no longer takes {', '.join(sorted(missing))}" if missing else None
    return like


def _one_start(_app: Any) -> Any:
    """The hosted app begins by starting its process once more, to put Python's small objects on malloc. This edition's
    process has loaded the app already and holds the desktop app's pipe: a second start would lose both."""
    return lambda: False


BROWSER = "playwright.sync_api._generated.BrowserType.launch_persistent_context"
TEST_BROWSER = "playwright.sync_api._generated.BrowserType.launch"
PAGE = "playwright.sync_api._generated.Page"
HANDLE = "playwright.sync_api._generated.ElementHandle"
CORE = (
    Seam("heap.objects_on_malloc", "", _one_start, "the process is loaded already and starts only once"),
    Seam("config.DEFAULT_SETTINGS", dict, _defaults, "privacy off by default; the harness the bundle has"),
    Seam("config.REGISTER_URL", str, lambda _: "https://api.hyperc.com/app/#register", "the app's own address answers forms only (405)"),
    Seam("llm.endpoint", "", _endpoint, "the model router's address and bearer"),
    Seam("account.llm_provider", "", _llm_provider, "own models without a HyperC key go through the router"),
    Seam("account.capabilities", "", _capabilities, "the data gateway's real state; own models count as ready"),
    Seam("tier.datagw_refusal", "", _datagw_refusal, "no call to a gateway that would refuse it, and why in words"),
    Seam("robot_models.TRANSPORT", type(None), _transport, "the model list comes from the router"),
    Seam("robot_models.account", types.ModuleType, _robot_account, "the list can be asked for without a HyperC key"),
    Seam("p34_columns._call", "method, path, content, timeout", signedout.signed_in_only(signedout.columns_refusal), "nor new columns"),
    Seam("goods_check._call", "method, path, body", signedout.signed_in_only(signedout.goods_refusal), "nor a sample of the goods"),
    Seam("hub_store.call", "method, path, *, json, params, timeout, content, stream, key, headers",
         signedout.signed_in_only(signedout.store_refusal, free=("/health", "/v1/community-data/")), "nor anything about markets and their data packs"),
    Seam("ugs.gateway_call", "sid, method, path, *, json_body, params, max_charge, idempotency_key, timeout",
         signedout.signed_in_only(signedout.service_refusal), "nor a robot's call to another member's service"),
    Seam("ugs.WORDS", dict, lambda words: {**words, "no_key": NO_ACCOUNT}, "the app speaks of publishing also to a robot that only looks"),
    Seam("improvements.deliver", "iid, *, member_saw, min_gap, tell_sent", _deliver, "a robot's idea is not sent once the switch is off"),
    Seam("robot_models.hub_usage", "since", _hub_usage, "signed out, nothing is asked of HyperC"),
    Seam("robot_models.install_model", "", _install_model, "signed out is not: HyperC removed the model"),
    Seam("robot_models.small_model", "", _small_model, "the supervisor stays on the member's choice as well"),
    Seam("robot_models.search_model", "", _search_model, "the same for the web search's model"),
    Seam("robot_models.resolve", "b", _resolve, "a business waits for its model, and is never moved to one that costs money"),
    Seam("runtimes.hyperc_model", "run, b", _hyperc_model, "steps the app pins to HyperC's model follow the member's choice"),
    Seam("runtimes._REGISTRY[hyperc].prepare", "run", _prepare_hyperc, "the same at the start of such a run"),
    Seam("llm.responses", "body, *, source, business_id, run_id, timeout, member, product, stop", _responses,
         "HyperC's charged web search only where the member wants it"),
    Seam("websearch.search", "q, n, *, business_id, run_id, source, order, member, product, before_hosted_call, "
         "after_hosted_call", _search, "the free search in its place"),
    Seam("websearch.HOSTED_TOOL", dict, _keep, "how a call to it is known"),
    Seam("runtimes._pays_hyperc", "", _pays, "who pays for own models"),
    Seam("runtimes.signed_in", "rid", _signed_in, "own models need no HyperC key"),
    Seam("orchestrator.outage_words", "rid", _in("outage", "words"), "the provider of the member's own model is named"),
    Seam("orchestrator.upstream_backoff", "b, run", _in("outage", "main_run"), "a daily limit is waited out"),
    Seam("orchestrator.side_outage_backoff", "b, run", _in("outage", "side_run"), "the same for side robots"),
    Seam("orchestrator._upstream_retry_due", "b", _in("outage", "due"), "another model ends the wait"),
    Seam("codex_runner.outage_error", "rid", _in("outage", "error"), "the same names in a run's error"),
    Seam("codex_runner._finish", "run_id, bid, code, st, log_path", _in("outage", "finish"), "which run it is about"),
    Seam("codex_runner.run_env", "run, launch", _run_env, "robots get a cleaned environment"),
    Seam("codex_runner._launch_codex", "run, launch, folder", _launch_codex, "their commands find `hcb` on every system"),
    Seam("codex_runner._stop", "run_id, reason, *, meta", _stop, "a stopped robot leaves nothing running, jail or not"),
    Seam("runtimes.subprocess", types.ModuleType, _agent_tools, "agents' own programs run in the jail as well"),
    Seam("runtimes.terminal_command", "rid, purpose", _terminal_command, "so do their sign-in and their test"),
    Seam("line_items.KIT_SRC", pathlib.Path, _in("kits", "grouping"), "the grouping tool works on a table without rows"),
    Seam("sizing.cart_view", "t, b, cs", _in("cart_words", "cart_view"), "“Prepare the cart” promises no browser where a robot takes the API"),
    Seam("sizing.next_step", "t, b, cs, cx", _in("cart_words", "next_step"), "the same words in the next step"),
    Seam("sizing.after_change", "b, t", _in("cart_words", "after_change"), "and after another size was chosen"),
    Seam("sizing.op_size_cart", "b, t, body, who", _in("cart_words", "op_size_cart"), "and in the answer to the button"),
    Seam("sizing._browser_cart_text", "b, t, *, tid, sel, label, n, shown, more, links, vu, budget, first, item_title, para, wrap",
         _in("cart_words", "task"), "the robot names the button as the member sees it"),
    Seam("placing.browser_action", "t, b, cx, site, cs", _in("cart_words", "browser_action"), "the button's question"),
    Seam("placing.block", "t, b, cx, sz", _in("cart_words", "block"), "and the steps to place a portfolio"),
    Seam("orchestrator.queue_subtask", "b, role, title, prompt, *, kind, member, meta", _in("cart_words", "queue_subtask"), "and the run's title"),
    Seam("scheduler_scripts._env", "b", _script_env, "so do the scripts they write"),
    Seam("ram_cgroup.robots_wrap", "cmd", _robots_wrap, "robots start in the jail"),
    Seam("ram.run_process", "op, args, *, shell, cwd, env, timeout, input_text, stderr_apart, keep", _run_process,
         "so do collectors, monitors and process steps"),
    Seam("execution.subprocess", types.ModuleType, _exit_subprocess, "so does the exit service"),
    Seam("ugs.jail_roots", "", _jail_roots, "a jailed robot may use the robots' commands, never the member's routes"),
    Seam("events._no_cart_links", "s", _stored, "the console shows no address of the gateway"),
    Seam("codex_runner.claim_run", "run_id, frm, to, *, meta, **fields", _claim_run, "nor does a run's error"),
    Seam("cloud_browser.secret_values", "", _secret_values, "the gateway's keys are masked everywhere"),
    Seam("identity.closed_space", "", _closed_space, "the company details' card says what robots can read here"),
    Seam("browser.local_installed", "", _local_installed, "nothing starts in a browser that was not downloaded yet"),
    Seam("browser._chromium", "bid, tag", systems.chromium, "a browser that hangs is found on a Mac as well"),
    Seam("browser.storage_review", "bid, apply", systems.storage_review, "no false alarm about file modes on Windows"),
    Seam("identity.review", "now, fix", systems.details_review, "the same for the owner's documents"),
    Seam("images.read_inside", "b, path, most", systems.read_inside, "a name on Windows cannot lead out of the folder"),
    Seam("identity.WORDS", dict, systems.here_words, "the owner's details are kept on this computer"),
    Seam("registration_consent.WORDS", dict, systems.here_words, "so says the question before a sign-up"),
    Seam("registration_run.WORDS", dict, systems.here_words, "a sign-up stops when this computer is off"),
    Seam("app.SETTINGS_TIPS", _tips_like, _tips, "what this edition does about licenses"),
    Seam("browser.LAUNCH_ARGS", list, _launch_args, "Chromium's own sandbox stays on"),
    Seam("browser.DESKTOP_UA_FORM", _ua_like, _ua_form, "the user agent names the real system"),
    Seam(BROWSER, _launch_like("user_data_dir"), _launch_context,
         "Playwright turns the sandbox off unless it is asked not to"),
    Seam(TEST_BROWSER, _launch_like(), _launch_browser, "the same for the browser that tests a sign-in's steps"),
    Seam("signin._gate_for", "bid, cache, url", _gate_for, "a Google step of a sign-in is tried here, not left out"),
    Seam("signin.WORDS", _signin_words_like, _signin_words, "the robots' browser is on no server of ours"),
    Seam(PAGE + ".click", _click_like, _click, "files into a page, and no file dialog left on the member's screen"),
    Seam(PAGE + ".wait_for_selector", _wait_like, _wait_for, "a file field may be hidden"),
    Seam("browser_forms.Forms.rule_click", "self, pg, a, el", _rule_click, "which element a robot's click presses"),
    Seam(HANDLE + ".click", lambda now: None if parameters(now).startswith("self, *, ") else "takes something else", _handle_click,
         "the same for that element: files into it, and no file dialog left"),
    Seam("agent_api._handoff", "ctx, b, reason, login, *, signin", _handoff, "a page handed over in the installed browser is a window on the screen"),
    Seam(PAGE + ".set_viewport_size", "self, viewport_size", _viewport, "the window of an installed browser keeps its size"),
    Seam("agent_api.HANDLERS", lambda now: None if callable(now.get("browser")) else "has no browser", _handlers,
         "a robot may upload a file, and hand a sign-in over without itself"),
    Seam("browser.note_launched", "ctx, ua", _note_launched, "an installed browser says nothing about the robots' own"),
    Seam("browser._member_present", "bid", _member_present, "a member who works in that window is not seen by the app"),
    Seam("browser.give_back", "bid, who, task, source", _give_back, "the member's window without a robot closes first"),
    Seam("browser.forget", "bid", _forget, "so it does when the business is deleted"),
    Seam("archive._close_browser", "bid", _archive_browser, "or archived"),
    Seam("browser_session.later", "bid, tid, who, ask", _later, "or when the member puts the hand-off off"),
    Seam("app._answer_task", "tid, ans, who, route", _answer, "or answers its question"),
    Seam("browser_link.task_closed", "t, op, who", _task_closed, "or puts the question away"),
    Seam("reconcile.GLOBAL_FIRST", lambda now: None if [f.__name__ for f in now].count("check_browser") == 1 else "has no check_browser",
         _reviews, "a member who works in that window watches no live view"),
    Seam("browser.call", "cmd, timeout, **args", _call, "a window the member closed is not taken for open"),
    Seam("browser.take", "bid, task, url, *, member", _take, "file dialogs in that window are the member's while they have it"),
    Seam("cloud_browser.start", "bid, profile, initiator, rung, cls", _cloud_start, "a sign-in made in that window goes along"),
    Seam("browser.shutdown", "timeout", _shutdown, "and when the app stops"),
    Seam("resources.OPTIONS", list, _options, "a bigger plan of HyperC's gives this computer no memory and no disk"),
    Seam("resources.read_meminfo", "proc", _in("memory", "read_meminfo"), "what the system can take back from idle programs is not used up"),
    Seam("resources.memory", "proc, cgroot", _in("memory", "memory"), "why the figure is lower than the system's own"),
    # looked at, not replaced: what the seams above read
    Seam("sizing.builds_carts", "b, *, execution", _keep, "cart_words.py asks which button stands beside it"),
    Seam("app.byom", "body", _keep, "share.py calls it and notes who made the market"),
    Seam("app.create_business", "body, request", _keep, "share.py calls it and notes who made the business"),
    Seam("app.put_description", "bid, body, request", _keep, "share.py calls it and notes an agent's words"),
    Seam("descriptions.put_market_summary", "bid, body, request", _keep, "share.py calls it and notes an agent's words"),
    Seam("contract.post_variant", "bid, body, request", _keep, "share.py calls it and notes who made the variant"),
    Seam("connect.add_collector", "bid, request, body", _keep, "share.py calls it and notes an agent's command"),
    Seam("connect.change_collector", "bid, cid, request, body", _keep, "share.py calls it and notes an agent's command"),
    Seam("codex_runner._procs", _process_kinds, _keep, "the robots that run"),
    Seam("resources.read_psi", "path", _keep, "memory.py asks whether programs wait for memory"),
    Seam("resources.proc_table", "proc, pids", _keep, "memory.py finds the app's own programs"),
    Seam("resources.descendants", "table, root", _keep, "memory.py finds the app's own programs"),
    Seam("resources.kb_file", "path", _keep, "memory.py adds up what they hold"),
    Seam("resources._text", "path", _keep, "memory.py reads ZFS's figures with it"),
    Seam("resources.thresholds", "", _keep, "memory.py says why only where the app warns"),
    Seam("resources.PSI_SHORT", float, _keep, "from when on the app calls that short"),
    Seam("execution._procs", _process_kinds, _keep, "the exit services that run"),
    Seam("execution.STOP_GRACE_S", float, _keep, "how long an exit service may take to stop"),
    Seam("ram._ops", _process_kinds, _keep, "the scripts that run"),
    Seam("orchestrator._outage_streak", "n, since, last, now", _keep, "outage.py calls it"),
    Seam("orchestrator._outage_lasted", "b, run, n, since", _keep, "outage.py calls it"),
    Seam("orchestrator._outage_question_run", "t", _keep, "outage.py calls it"),
    Seam("robot_models.WORDS", dict, _keep, "outage.py answers with them"),
    Seam("orchestrator.act_on_answer", "bid, title, answer, who", _keep, "outage.py calls it"),
    Seam("runtimes._ready_hyperc", "", _keep, "outage.py asks it"),
    Seam("orchestrator.UPSTREAM_BACKOFF_MINUTES", tuple, _keep, "outage.py reads it"),
    Seam("app.run_op", "rid, op", _keep, "signin.py stops robots with it"),
    Seam("app.login", "body", _keep, "signin.py calls it"),
    Seam("app.logout", "", _keep, "signin.py calls it"),
    Seam("app.index", "", _keep, "routes.py adds the page's own files to it"),
    Seam("support._secret_values", "short_codes", _keep, "share_mask.py takes them out of what is shared"),
    Seam("secretscan.find", "text, *, values", _keep, "share_mask.py looks for keys with it"),
    Seam("identity._stored", "pid", _keep, "share_mask.py takes the company's and the owner's details out of what is shared"),
    Seam("identity.secret_values", "pid", _keep, "the same, in every spelling"),
    Seam("identity.birth_values", "", _keep, "the same"),
    Seam("vault.secret", "name", _keep, "share_mask.py reads what to take out"),
    Seam("app_access.known_owner_name", "", _keep, "share_mask.py takes it out"),
    Seam("earnings_report._state", "", _keep, "share.py says that totals still wait to be deleted"),
    Seam("outcomes_share.is_on", "b, m", _keep, "share.py says which businesses still share by their own switch"),
    Seam("earnings_report.sharing_changed", "*, telemetry, business_off, why", _keep, "seeds.py calls it when the member agrees or takes it back"),
    Seam("markets._bundled", "", _keep, "share.py tells HyperC's markets from other members'"),
    Seam("hub_store.health_doc", "force", _keep, "share.py asks whether HyperC takes the data"),
    Seam("app_access.forget_owner", "", _keep, "signin.py calls it"),
    Seam("app_access.owner", "force", _keep, "signin.py calls it"),
    Seam("ugs.bwrap_binary", "", _keep, "isolation.py calls it"),
)
# Four parts keep a table of their own. A name stands in one table only: what several parts want of it goes through hooks here.
SEAMS = (*CORE, *members_own.SEAMS, *seams_engine.SEAMS, *seams_agents.SEAMS, *seams_chat.SEAMS)
_applied = False


def apply() -> None:
    global _applied
    if _applied:
        return
    seams = SEAMS
    problems = [p for p in (s.problem() for s in seams) if p]
    names = [s.where for s in seams]                  # (each replacement wraps the original: of two, the first would be lost)
    problems += [f"{n} stands in the table twice" for n in sorted({n for n in names if names.count(n) > 1})]
    if problems:
        raise SeamError(problems)
    made = []
    for s in seams:
        owner, attr = s.find()
        made.append((owner, attr, s.make(getattr(owner, attr))))
    for owner, attr, value in made:
        setattr(owner, attr, value)
    _applied = True
