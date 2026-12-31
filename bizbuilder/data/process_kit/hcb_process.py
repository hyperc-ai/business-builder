"""hcb_process — the process kit: what a step script (process/steps/<key>.py) is written with.

Standard library only. The app copies this file into the business folder as process/hcb_process.py, keeps the copy up
to date while nobody edited it, and puts process/ on the path of every script it runs: `from hcb_process import Step`.

A step script says how ONE step of the business process is checked by code. The app runs it on its schedule, gives it
the portfolios whose units wait at the step, and books what it reports:

    from hcb_process import PartnerRefused, Step, vault

    step = Step()                      # vault("the entry's name"): its secret; vault(name, "url") another field of it

    @step.health                       # does the partner's interface answer? (True | False | (ok, "words"))
    def health():
        return api("/ping")["ok"], "the prep centre's API answers"

    @step.track                        # called once per portfolio that has units at this step
    def track(flow):
        for line in flow["lines"]:     # {line, title, qty, since, items}
            for r in api("/receipts?order=" + flow.ref):
                # the same ref is booked once, however often it is reported: use the partner's own id, never a time
                flow.passed(line["line"], r["good"], ref=r["id"], evidence=r)
                if r["damaged"]:
                    flow.passed(line["line"], r["damaged"], ref=r["id"] + "-dmg", to="lost", why="damaged")

    @step.act                          # only a step that asks its partner for something
    def act(flow, ask):
        ask("inbound-" + flow.ref, "announce the cartons", send=lambda: api("/inbound", {...}), amount=0)

    if __name__ == "__main__":
        step.main()

What the kit does for it: `ask` first asks the app whether the request may go out (the member approved the partner and
what a request may cost), runs `send` at most once for a ref, and records how it ended — an error with no answer is
`unknown`, and an unknown request is never sent again by itself. A partner's plain refusal is PartnerRefused: a robot
looks at it, and what is asked again after that is another request with its own ref ("inbound-…-2").

`PYTHONPATH=process python process/steps/<key>.py --dry` (and the app's own test) runs everything but `send`: the app
checks what would be reported and books nothing. An error is printed whole and the script ends with 1: that is what a
repair reads.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from typing import Any, Callable

KIT_VERSION = 2
ITEMS_MAX = 200
RETRIES, RETRY_S = 3, 2.0
NO_KEY_TRIES, NO_KEY_S = 2, 2.0
NO_KEY_EXIT, NO_KEY_LINE = 75, "NO KEY NOW "


class AppError(Exception):
    """The app refused the call: every error in its words."""

    def __init__(self, status: int, errors: list, *, unavailable: bool = False):
        super().__init__("; ".join(str(e) for e in errors) or f"HTTP {status}")
        self.status, self.errors, self.unavailable = status, errors, unavailable


class NoKey(AppError):
    """A Vault entry whose key the app renews has none for the moment (vault): the run ends, and the app runs it again soon."""


class PartnerRefused(Exception):
    """Raise it inside `send` when the partner answered no: the request failed (nothing is unknown)."""


def _home() -> str:
    return os.environ.get("HCB_HOME") or os.path.expanduser("~/.hyperc-business")


def call(cmd: str, body: dict | None = None, *, timeout: float = 60.0) -> Any:
    """POST /api/agent/<cmd> as this step (HCB_URL, HCB_HOME/agent.token, HCB_BUSINESS, HCB_SCRIPT)."""
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    tok = (os.environ.get("HCB_AGENT_TOKEN") or "").strip()
    if not tok:
        with open(os.path.join(_home(), "agent.token"), encoding="utf-8") as fh:
            tok = fh.read().strip()
    data = json.dumps(body or {}, default=str).encode()
    for n in range(RETRIES + 1):
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json", "X-HCB-Token": tok,
            "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""), "X-HCB-Run": os.environ.get("HCB_RUN", ""),
            "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try:
                detail = json.loads(raw).get("detail")
            except (ValueError, AttributeError):
                detail = raw
            errs = detail.get("errors") if isinstance(detail, dict) else None
            raise AppError(e.code, errs or [detail], unavailable=isinstance(detail, dict) and
                           bool(detail.get("unavailable"))) from None
        except urllib.error.URLError as e:
            if n < RETRIES and isinstance(e.reason, ConnectionRefusedError):
                time.sleep(RETRY_S)
                continue
            raise
    raise AssertionError("unreachable")


def vault(name: str, field: str = "secret", *, refused: str = "") -> Any:
    """A Vault entry's field for the partner's interface (never printed, never written to a file)."""
    ask = {"name": name, "field": field, **({"refused": hashlib.sha256(refused.encode()).hexdigest()[:16]} if refused else {})}
    for n in range(NO_KEY_TRIES, -1, -1):
        try:
            got = call("vault_get", ask).get("value") or ""
            return got if isinstance(got, dict) else str(got)
        except AppError as e:
            if not e.unavailable:
                raise
            if not n:
                raise NoKey(e.status, e.errors, unavailable=True) from None
            time.sleep(NO_KEY_S)
    raise AssertionError("unreachable")


class Flow(dict):
    """One portfolio at this step: {flow, portfolio: {trade_id, title, committed_at}, lines: [{line, title, qty, since, items}]}."""

    def __init__(self, raw: dict):
        super().__init__(raw)
        self._out: dict[str, list] = {"moves": [], "entries": []}

    @property
    def ref(self) -> str:
        """The portfolio's own short reference, for a partner's order or shipment name."""
        return f"P{(self.get('portfolio') or {}).get('trade_id')}"

    def passed(self, line: str, qty: float, *, ref: str, to: str = "", why: str = "", evidence: Any = None,
               at: float | None = None) -> None:
        """`qty` units of `line` are through this step."""
        self._out["moves"].append({"flow": self["flow"], "line": line, "qty": qty, "ref": ref, "to": to, "why": why,
                                   "evidence": evidence, "at": at})

    def entry(self, ref: str, amount: float, *, kind: str = "charge", currency: str | None = None,
              status: str = "billed", at: float | None = None, due_at: float | None = None, why: str = "",
              evidence: Any = None) -> None:
        """Money with the partner: + the partner owes us, - we owe the partner (a charge is negative)."""
        self._out["entries"].append({"flow": self["flow"], "ref": ref, "amount": amount, "kind": kind,
                                     **({"currency": currency} if currency else {}), "status": status,
                                     "at": at, "due_at": due_at, "why": why, "evidence": evidence})


class Step:
    """The step this script carries out (its key: the script's file name)."""

    def __init__(self, key: str = ""):
        script = os.environ.get("HCB_SCRIPT", "")
        self.key = key or (script.split(":", 1)[1] if script.startswith("process:") else "") or \
            re.sub(r"\.py$", "", os.path.basename(sys.argv[0] or ""))
        self.dry = os.environ.get("HCB_PROCESS_DRY", "") == "1"
        self.partner: dict | None = None
        self._health: Callable | None = None
        self._track: Callable | None = None
        self._act: Callable | None = None
        self._facts: dict[str, dict] = {}
        self._errors: list[str] = []
        self._no_key = ""


    def health(self, fn: Callable) -> Callable:
        self._health = fn
        return fn

    def track(self, fn: Callable) -> Callable:
        self._track = fn
        return fn

    def act(self, fn: Callable) -> Callable:
        self._act = fn
        return fn


    def fact(self, name: str, value: Any, *, evidence: str, unit: str = "") -> None:
        """Something measured about the partner (lead_days, capacity_per_day …): sent with the next report."""
        self._facts[name] = {"value": value, "unit": unit, "evidence": evidence}

    def log(self, text: Any) -> None:
        print(text, flush=True)


    def _body(self, **more: Any) -> dict:
        return {"step": self.key, "run": os.environ.get("HCB_PROCESS_RUN", ""), **({"dry": True} if self.dry else {}),
                **more}

    def _failed(self, what: str, e: BaseException) -> None:
        if isinstance(e, NoKey):
            self._no_key = " ".join(str(e).split())
            print(f"[{what}] {self._no_key}", flush=True)
            return
        self._errors.append(f"{what}: {type(e).__name__}: {e}")
        print(f"[{what}]", flush=True)
        traceback.print_exc(file=sys.stdout)

    def _report(self, what: str, **parts: Any) -> dict:
        got = call("process_report", self._body(**parts))
        for r in got.get("refused") or []:
            words = "; ".join(r.get("errors") or [])
            self._errors.append(f"{what}: the app refused {r.get('what')}: {words}")
            print(f"[{what}] refused: {r.get('what')} {r.get('ref') or ''}: {words}", flush=True)
        for r in (got.get("accepted") or []) if self.dry else []:
            print(f"[dry] {r.get('words') or r.get('what')}", flush=True)
        return got

    def _send(self, f: Flow) -> None:
        """What `track` found, in as many reports as the app takes."""
        n = max(len(f._out["moves"]), len(f._out["entries"]))
        for i in range(0, max(n, 1), ITEMS_MAX):
            parts: dict[str, Any] = {k: v[i:i + ITEMS_MAX] for k, v in f._out.items() if v[i:i + ITEMS_MAX]}
            if self._facts:
                parts["facts"], self._facts = self._facts, {}
            if parts:
                try:
                    self._report(f"track {f.ref}", **parts)
                except Exception as e:
                    self._failed(f"track {f.ref}", e)

    def _run_health(self) -> bool:
        try:
            got = self._health()
            ok, text = got if isinstance(got, tuple) and len(got) == 2 else (got, "")
            if not isinstance(ok, bool):
                raise TypeError("health() returns True, False or (True | False, \"words\")")
        except Exception as e:
            self._failed("health", e)
            if isinstance(e, NoKey):
                return False
            ok, text = False, f"{type(e).__name__}: {e}"
        self._report("health", health={"ok": ok, "text": str(text or "")[:500]})
        print(f"health: {'ok' if ok else 'NOT ok'}{' - ' + str(text) if text else ''}", flush=True)
        if not ok:
            self._errors.append(f"health: {text or 'not ok'}")
        return ok

    def _asker(self, flow: Flow) -> Callable:
        def ask(ref: str, what: str, send: Callable[[], Any], *, amount: float = 0, currency: str | None = None,
                qty: float | None = None) -> str:
            """Ask the partner for something, once."""
            got = call("process_ask", self._body(flow=flow["flow"], ref=ref, what=what, amount=amount, qty=qty,
                                                 **({"currency": currency} if currency else {})))
            if self.dry:
                cost = f"{amount:g} {currency or ''}".strip()
                print(f"[dry] would ask: {what} ({cost}) - {got.get('why') or ''}", flush=True)
                return "dry"
            if not got.get("go"):
                print(f"request {ref}: {got.get('status')} - {got.get('why') or ''}", flush=True)
                return str(got.get("status") or "")
            result: Any = None
            try:
                result, state, why = send(), "confirmed", ""
            except PartnerRefused as e:
                state, why = "failed", str(e)
            except BaseException as e:
                state, why = "unknown", f"{type(e).__name__}: {e}"
                self._failed(f"request {ref}", e)
            self._report(f"request {ref}", actions=[{"ref": ref, "status": state, "why": why, "result": result}])
            print(f"request {ref}: {state}{' - ' + why if why else ''}", flush=True)
            return state
        return ask

    def run(self) -> int:
        """Health, then every portfolio: one that fails never stops the others."""
        missing = [n for n, f in (("health", self._health), ("track", self._track)) if f is None]
        if missing:
            print(f"the script declares no {' and no '.join('@step.' + n for n in missing)}", flush=True)
            return 2
        if self._run_health():
            work = call("process_work", self._body())
            self.partner = work.get("partner")
            flows = [Flow(f) for f in work.get("flows") or []]
            for f in flows:
                try:
                    self._track(f)
                except Exception as e:
                    self._failed(f"track {f.ref}", e)
                self._send(f)
            for f in flows if self._act else []:
                try:
                    self._act(f, self._asker(f))
                except Exception as e:
                    self._failed(f"act {f.ref}", e)
            if self._facts:
                self._report("facts", facts=self._facts)
            print(f"{len(flows)} portfolio(s) at this step", flush=True)
        for e in self._errors:
            print(f"ERROR {e}", flush=True)
        if self._no_key and not self._errors:
            print(f"{NO_KEY_LINE}{self._no_key}", flush=True)
            return NO_KEY_EXIT
        return 1 if self._errors else 0

    def main(self) -> None:
        ap = argparse.ArgumentParser(description=f"process step {self.key}")
        ap.add_argument("--dry", action="store_true", help="check everything, book and send nothing")
        if ap.parse_args().dry:
            self.dry = True
        try:
            code = self.run()
        except Exception as e:
            self._failed("run", e)
            code = 1
        sys.exit(code)
