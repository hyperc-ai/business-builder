"""The seams of the engine: P34 on this computer or HyperC's (DESIGN.md section 11). Part of the table in seams.py."""
from __future__ import annotations

import functools
from typing import Any, Callable

from . import engine, members_own, signedout
from .seam import Instead, Seam

ESCALATED = ("The model on this computer failed several times for “{name}”. Settings says whether it works. You can fit again, or send it less "
             "history.")
NOT_SENT = ("A robot wanted to report a P34 fit of “{name}” to HyperC. These reports are off in Settings, so nothing was sent. You can write to "
            "HyperC yourself with Send feedback.")
NEW_HERE = {"status": "superseded", "label": "Chosen by Kintsugi 7 on this computer", "revision": "local",       # (the page shows only this status)
            "text": "A new model, tested on simulated markets, never on real trades. Its forecasts can be wrong, and it knows no spending "
                    "limit. Check each line before you pay."}
PRACTICE = {**NEW_HERE, "label": "From a practice fit", "text": "Its numbers are made up: no model looked at this menu. Do not buy it."}
NO_EXPERIMENT = {"state": "skipped", "text": "Not needed. The engine on this computer gives one answer and costs nothing.", "rec": None,
                 "start": False, "skip": False, "start_label": "Run the experiment", "skip_label": "Skip"}
NO_GOODS = "This check is part of HyperC's engine, which is not in use."


# ---------------------------------------------------------------------------------------------------------------------
# the address and the key, as the app's P34 client sees them
# ---------------------------------------------------------------------------------------------------------------------

class _Config(Instead):
    @property
    def P34_API_URL(self) -> str:
        return engine.address() if engine.here() else self._module.P34_API_URL

    def v2_url(self, v1: str | None = None) -> str:
        return self._module.v2_url(v1 or self.P34_API_URL)

    def v3_url(self, v1: str | None = None) -> str:
        return self._module.v3_url(v1 or self.P34_API_URL)


class _Account(Instead):
    def p34_key(self) -> str | None:
        from . import shared
        return shared.gateway_secrets()["p34"] if engine.here() else self._module.p34_key()

    def is_free_key(self, key: str | None = None) -> bool:
        return False if engine.here() else self._module.is_free_key(key)


def _at_one(app: Callable) -> Callable:
    """The whole call, its checks and its upload, with the engine that is in force when it begins."""
    @functools.wraps(app)
    def whole(*args, **more):
        with engine.at(engine.in_force()):
            return app(*args, **more)
    return whole


def _sent(app: Callable) -> Callable:
    """Tables go to the engine in force: the one here at its own address only, HyperC's only with an account."""
    hyperc = signedout.signed_in_only(signedout.p34_refusal)(app)

    @functools.wraps(app)
    def post(*args, **more):
        which = engine.in_force()
        with engine.at(which):
            if which != engine.HERE:
                return hyperc(*args, **more)
            _really_here()
            return app(*args, **more)
    return post


def _really_here() -> None:
    from bizbuilder import p34
    if p34.base_url(p34.API_V1) != engine.address():
        raise signedout.p34_refusal()
    engine.guard(engine.address(), p34._headers())


def _asked(app: Callable) -> Callable:
    """A question about a fit goes to the engine that took it."""
    hyperc = signedout.signed_in_only(signedout.p34_refusal)(app)

    @functools.wraps(app)
    def call(method: str, path: str, *args, **more):
        what, _, fit = path.lstrip("/").partition("/")
        # (only HyperC keeps contexts: one is deleted there also after a switch)
        which = engine.HYPERC if what == "context" else engine.of(fit) if what in ("result", "session") and fit else engine.in_force()
        with engine.at(which):
            if which != engine.HERE:
                return hyperc(method, path, *args, **more)
            _really_here()
            return app(method, path, *args, **more)
    return call


def _upload(app: Callable) -> Callable:
    @functools.wraps(app)
    def stage(b: dict, job: dict, **more):
        if not more["build"]:
            engine.guard(job["url"], job["headers"])
        return app(b, job, **more)
    return stage


def _guarded(at: int) -> Callable:
    """`at`: the place of the address among the arguments."""
    def make(app: Callable) -> Callable:
        @functools.wraps(app)
        def send(*args, **kw):
            engine.guard(args[at] if len(args) > at else kw["url"], kw.get("headers"))
            return app(*args, **kw)
        return send
    return make


# ---------------------------------------------------------------------------------------------------------------------
# what the two engines do not have in common
# ---------------------------------------------------------------------------------------------------------------------

def _known(model: Any) -> Any:
    """A model of the other engine is not asked for here: that engine's own default is."""
    from .p34_local import service
    if not model or model == "default":
        return model
    return model if (model in service.MODELS) == engine.here() else "default"


def _submit(app: Callable) -> Callable:
    @functools.wraps(app)
    def submit_fit(b, **kw):
        with engine.at(engine.in_force()):
            if kw.get("model"):
                kw["model"] = _known(kw["model"])
            return app(b, **kw)
    return submit_fit


def _settings(app: Callable) -> Callable:
    @functools.wraps(app)
    def settings(b=None):
        got = app(b)
        return {**got, "p34_model": _known(got["p34_model"]), **({"p34_api_mode": "v2"} if engine.here() else {})}
    return settings


def _instead(value: Any) -> Callable:
    """`value` while the engine here is in force."""
    def make(app: Callable) -> Callable:
        @functools.wraps(app)
        def ask(*args, **more):
            return value if engine.here() else app(*args, **more)
        return ask
    return make


def _allowance(app: Callable) -> Callable:
    @functools.wraps(app)
    def allowance(caps, wallet, hub):
        return {"state": "local"} if engine.here() and not engine.account_key() else app(caps, wallet, hub)
    return allowance


def _escalate(app: Callable) -> Callable:
    """Nobody at HyperC can look at a fit that was made here, and a robot reports none of HyperC's while the member has these reports off:
    the member is told, and nothing is sent. (Of its own accord the app asks for that switch itself.)"""
    @functools.wraps(app)
    def escalate(b, f, auto=False):
        from bizbuilder import db, events, orchestrator
        live, made_here = orchestrator._live(f), engine.of(f["id"]) == engine.HERE
        joins = not live and orchestrator.open_case(b)            # (HyperC has the case already: the app sends nothing again)
        if not made_here and (auto or joins or db.get_setting("auto_escalate", False)):
            return app(b, f, auto)
        over = f.get("error_code") == "fit_canceled" or orchestrator._menu_closed(f) or orchestrator.newer_fit(f, orchestrator.MOVED_ON)
        parked = not live and not over
        words = (ESCALATED if made_here else NOT_SENT).format(name=b["name"])
        why = "was made on this computer" if made_here else "was not reported, because these reports are off in Settings"
        db.notify(b["id"], "warn", words)
        events.emit("supervisor", f"fit {f['id']} {why}: nothing was sent to HyperC", business_id=b["id"])
        if parked:
            orchestrator.set_status(b["id"], "needs_user", "the model on this computer keeps failing" if made_here else "P34 keeps failing")
            orchestrator.ask(b["id"], words)
        events.state(b["id"], "business")
        return {"delivered": False, "live": live, "parked": parked, "facts": {},
                "error": "a fit made on this computer is not sent to HyperC" if made_here else
                         "the member has reports to HyperC off in Settings: nothing was sent, and the member was told"}
    return escalate


def _tip(words: str) -> Callable:
    def make(app: Callable) -> Callable:
        @functools.wraps(app)
        def tip(v3=True):
            from bizbuilder import safety
            return words.format(limit=safety.manual_fit_limit(False)) if engine.here() else app(v3)
        return tip
    return make


def _manual(app: Callable) -> Callable:
    """AGENTS.md: which P34 a robot's `hcb p34 fit` reaches, and what that one cannot do."""
    @functools.wraps(app)
    def agents_md(b, market, caps, skills, *, regulated=None):
        text = app(b, market, {**caps, "free_key": False} if engine.here() else caps, skills, regulated=regulated)
        text = text.rstrip("\n") + "\n" + members_own.RULES
        from . import system_browser
        installed = system_browser.browser_of(b["id"])
        if installed:
            text = text.rstrip("\n") + "\n" + system_browser.ROBOTS.format(name=installed["name"])
        if not engine.here():
            return text
        out = []
        for line in text.split("\n"):
            if line.startswith("- P34 API: "):
                line = ("- P34 API: yes, on this computer (Kintsugi 7, HyperC's engine is not in use). It costs nothing and is new: tested on "
                        "simulated markets only. It works out no missing outcomes and reads no sales table. Keep the rows whose profit is not known, with the profit blank: "
                        "it reads them too. "
                        "No forecasts, column tests or goods checks")
            out.append(line.replace("(local testing — no P34, no HyperC scrapers)", "(no HyperC account: no HyperC scrapers)"))
        return "\n".join(out)
    return agents_md


def _attempt(app: Callable) -> Callable:
    """A fit made here is listed under its model's name, also after a switch."""
    @functools.wraps(app)
    def params(params, f):
        got = app(params, f)
        if f and engine.of(f["id"]) == engine.HERE:
            got["model"] = "kintsugi-7"
        return got
    return params


def _portfolio(app: Callable) -> Callable:
    """Where the member buys: what chose it, by the fit it came from."""
    @functools.wraps(app)
    def view(t, **more):
        from bizbuilder import db, portfolio
        got = app(t, **more)
        if t["status"] in portfolio.READY and engine.of(t.get("fit_id")) == engine.HERE:
            practice = db.q1("SELECT 1 FROM fits WHERE id=? AND engine='p34-mock'", (t["fit_id"],))
            got["prediction_notice"] = got["prediction_notice"] or (PRACTICE if practice else NEW_HERE)
        return got
    return view


def _context(app: Callable) -> Callable:
    @functools.wraps(app)
    def context(*args, **more):
        got = app(*args, **more)
        if engine.here() and isinstance(got, dict):
            got.pop("fit_hint", None)                 # (it speaks of a free key's limits at HyperC)
        return got
    return context


def _first_fit(app: Callable) -> Callable:
    """The review before the first fit costs money, and is there because that fit does. A fit here costs none: the review waits for
    the member, unless the member's own agent does it."""
    @functools.wraps(app)
    def first_fit(b):
        from bizbuilder import senior
        own = str(senior.setting("senior_model") or "").startswith("own:")
        return app(b) and (own or not engine.here())
    return first_fit


SEAMS = (
    Seam("p34.config", lambda m: None if isinstance(getattr(m, "P34_API_URL", None), str) else "has no P34_API_URL",
         lambda m: _Config(m), "the address of the engine in force"),
    Seam("p34.account", lambda m: None if callable(getattr(m, "p34_key", None)) else "has no p34_key",
         lambda m: _Account(m), "and the key that belongs to it"),
    Seam("p34._post_tables", "path, b, *, model, mock, drop_model, timeout, confidence_correction, window, send_by, sent, policy, base, api, "
         "max_updates, submission_context, part, v3ctx, token, columns, info, blank, step_cap, risk, record, full_check",
         _sent, "signed out, no table goes to HyperC"),
    Seam("p34._call", "method, path, body, timeout", _asked, "nor a question about an earlier account's fits; each fit is asked where it was made"),
    Seam("p34._request_stage", "b, job, *, build, timeout, hold, on_lease", _upload, "no key goes to the other engine's address"),
    Seam("outbound.request", "method, url, **kw", _guarded(1), "the same for every other request"),
    Seam("outbound.stream", "method, url, **kw", _guarded(1), "the same"),
    Seam("outbound.get", "url, **kw", _guarded(0), "the same"),
    Seam("outbound.post", "url, **kw", _guarded(0), "the same"),
    Seam("p34.submit_fit", "b, **kw", _submit, "one engine from the first check of a fit to its upload"),
    Seam("p34.validate", "b, *, window, send_by, record, held_check", _at_one, "the same for a check"),
    Seam("p34.api_for", "mock, model, b", _instead("v2"), "the P34 here takes fits on v2 only"),
    Seam("p34.v3_capabilities", "*, refresh", _instead(None), "it keeps no context"),
    Seam("p34.settings", "b", _settings, "a model that the engine in force does not have"),
    Seam("fit_window._capped", "", _instead(False), "HyperC's limit of rows for free keys does not count here"),
    Seam("fit_burst.window", "", _instead(None), "nor does a plan's number of fits"),
    Seam("app.allowance", "caps, wallet, hub", _allowance, "no wallet without an account"),
    Seam("calc_budget._exp_view", "b", _instead(NO_EXPERIMENT), "one answer and no charge: nothing to measure"),
    Seam("attempts._params", "params, f", _attempt, "the list of fits says which model made each"),
    Seam("portfolio.view", "t, *, b, held, pos, questions, holds, place_ctx, accounting, settlements, duplicate_trades", _portfolio,
         "a portfolio of the new model says so before it is bought"),
    Seam("goods_check.available_key", "", _instead(NO_GOODS), "HyperC's engine has these checks, the one here has not"),
    Seam("p34_columns.available", "", _instead("the test of new columns is part of HyperC's engine, which is not in use"), "the same for new columns"),
    Seam("orchestrator.escalate", "b, f, auto", _escalate, "HyperC's team cannot look at a fit made here"),
    Seam("orchestrator.stage_context", "b, steer, by", _context, "no free key's limits for a fit made here"),
    Seam("safety.fit_now_tip", "v3", _tip("Submit the current tables to the engine on this computer now (it costs nothing; {limit})"), "no charge"),
    Seam("safety.fit_again_confirm", "v3", _tip("The fit runs on this computer and costs nothing; it is {limit}."), "no charge"),
    Seam("prompts.agents_md", "b, market, caps, skills, *, regulated", _manual, "what robots read about P34"),
    Seam("senior.first_fit", "b", _first_fit, "no charged review because of a free fit"),
)
