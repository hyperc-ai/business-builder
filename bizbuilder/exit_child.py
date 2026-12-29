"""The exit service: one long-running process per business with a running exit plan (`python -m bizbuilder.exit_child <business id>`), started and watched by the app (execution.run_pass)."""
from __future__ import annotations

import argparse
import gc
import importlib.util
import inspect
import json
import os
import random
import signal
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

from . import heap

_wake = threading.Event()
_stop = threading.Event()
try:
    PROGRESS_S = max(0.2, float(os.environ.get("HCB_EXIT_PROGRESS_S") or 5.0))
except ValueError:
    PROGRESS_S = 5.0
REPEAT_S = 600.0
_said: dict[str, list] = {}
_beat_at = [0.0]
RESULT_RETRY_S = (1.0, 3.0)
UNPOSTED_MAX = 500
_unposted: list[dict] = []
RETRY_FIRST_S = 60.0
RETRY_JITTER = 0.2
REST_S = 30.0
NOT_ACTED_NO_ANSWER = "not acted: the venue did not answer the act before it in this look"


def say(text: str, key: str | None = None) -> None:
    """A log line — the same one (`key`) at most once every REPEAT_S, then with how often it came meanwhile."""
    now = time.time()
    k = key or text
    rec = _said.get(k)
    if rec and now - rec[0] < REPEAT_S:
        rec[1] += 1
        return
    more = f" (and {rec[1]} times more in the last {int(now - rec[0])} s)" if rec and rec[1] else ""
    if len(_said) > 200:
        _said.clear()
    _said[k] = [now, 0]
    print(text + more, flush=True)


def _home() -> str:
    return os.environ.get("HCB_HOME") or os.path.expanduser("~/.hyperc-business")


class AppError(Exception):
    def __init__(self, status: int, errors: list):
        super().__init__("; ".join(str(e) for e in errors) or f"HTTP {status}")
        self.status, self.errors = status, errors


def call(cmd: str, body: dict | None = None, *, timeout: float = 120.0):
    url = os.environ.get("HCB_URL", "http://127.0.0.1:8800").rstrip("/") + f"/api/agent/{cmd}"
    with open(os.path.join(_home(), "agent.token"), encoding="utf-8") as fh:
        tok = fh.read().strip()
    body = dict(body or {})
    if os.environ.get("HCB_EXIT_SVC_TOKEN") and not body.get("dry"):
        body["svc"] = os.environ["HCB_EXIT_SVC_TOKEN"]
    req = urllib.request.Request(url, data=json.dumps(body, default=str).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-HCB-Token": tok, "X-HCB-Business": os.environ.get("HCB_BUSINESS", ""),
        "X-HCB-Run": "", "X-HCB-Script": os.environ.get("HCB_SCRIPT", "")})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            detail = json.loads(raw).get("detail")
        except ValueError:
            detail = raw
        errs = detail.get("errors") if isinstance(detail, dict) else None
        raise AppError(e.code, errs or [detail]) from None


class Repricer:
    """The business's exit/repricer.py, imported from its file — again when the file changes."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.mod = None
        self.key = None

    def load(self):
        st = os.stat(self.path)
        key = (st.st_mtime_ns, st.st_size)
        if self.mod is None or key != self.key:
            d = os.path.dirname(self.path)
            if d not in sys.path:
                sys.path.insert(0, d)
            spec = importlib.util.spec_from_file_location("repricer", self.path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not callable(getattr(mod, "decide", None)):
                raise RuntimeError(f"{os.path.basename(self.path)} has no decide(state)")
            self.mod, self.key = mod, key
        return self.mod


def _call_fn(fn, *args):
    """fn(decision) or fn(decision, state) — whichever the repricer wrote."""
    try:
        n = len([p for p in inspect.signature(fn).parameters.values()
                 if p.default is inspect.Parameter.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
    except (TypeError, ValueError):
        n = len(args)
    return fn(*args[:max(1, n)])


def _short(e: BaseException) -> str:
    tb = traceback.extract_tb(e.__traceback__)
    where = next((f"{os.path.basename(f.filename)}:{f.lineno}" for f in reversed(tb)
                  if "exit_child" not in f.filename), "")
    return f"{type(e).__name__}: {str(e)[:300]}" + (f" ({where})" if where else "")


def _post_result(body: dict) -> bool:
    """An act's result to the app — a few tries; still not taken (the app slow, restarting, a 5xx): kept in _unposted, posted again next cycle (the app hears a late result of an act sent or unknown)."""
    for wait in (0.0, *RESULT_RETRY_S):
        if wait:
            _stop.wait(wait)
        try:
            call("exit_result", body)
            return True
        except AppError as e:
            if 400 <= e.status < 500 and e.status not in (408, 409, 425, 429):
                return False
        except Exception:
            pass
    if len(_unposted) < UNPOSTED_MAX:
        _unposted.append(body)
    return False


def _post_skip(body: dict) -> None:
    try:
        call("exit_result", body, timeout=5)
    except AppError as e:
        if not (400 <= e.status < 500 and e.status not in (408, 409, 425, 429)) and len(_unposted) < UNPOSTED_MAX:
            _unposted.append(body)
    except Exception:
        if len(_unposted) < UNPOSTED_MAX:
            _unposted.append(body)


def _flush_unposted() -> None:
    """The results kept from earlier cycles, oldest first — what the app still does not take stays kept."""
    while _unposted:
        body = _unposted[0]
        try:
            call("exit_result", body)
        except AppError as e:
            if not (400 <= e.status < 500 and e.status not in (408, 409, 425, 429)):
                return
        except Exception:
            return
        _unposted.pop(0)


def cycle(rep: Repricer, n: int, *, plan: int | None, dry: bool, token: str, checked: bool = False) -> dict:
    """One look: state → decide → decisions → act (the caller verifies on its own cadence and sends the heartbeat)."""
    t0 = time.time()
    errors: list[str] = []
    if not dry:
        _flush_unposted()
    st = call("exit_state", {"cycle": n, **({"plan": plan} if plan else {}), **({"dry": True, "token": token}
                                                                               if dry else {})})
    if st.get("stop"):
        return {"stop": True, "why": st.get("why") or "", "errors": [], "ms": 0}
    out = {"plan": st.get("plan_id"), "cadence_s": st.get("cadence_s"), "verify_s": st.get("verify_s"),
           "positions": len(st.get("positions") or []), "decided": 0, "refused": [], "acted": 0, "stop": False,
           "no_answer": 0, **_held(st)}
    try:
        mod = rep.load()
    except Exception as e:
        errors.append(_short(e))
        out.update(errors=errors, ms=round((time.time() - t0) * 1000, 1))
        return out
    out["has_verify"] = callable(getattr(mod, "verify", None))
    rc = st.get("recheck_at")
    if (st.get("verify_due") or (isinstance(rc, (int, float)) and rc <= time.time())) and not checked and not dry \
            and out["has_verify"]:
        try:
            progress(n, st.get("plan_id"))
            _say_verify(call("exit_verify", {"plan": st.get("plan_id"), "items": mod.verify(st) or []}))
            out["verified"] = True
            st = call("exit_state", {"cycle": n, **({"plan": plan} if plan else {})})
            if st.get("stop"):
                return {"stop": True, "why": st.get("why") or "", "errors": [], "ms": 0}
            out.update(_held(st))
        except Exception as e:
            errors.append("verify: " + _short(e))
    try:
        decisions = mod.decide(st) or []
        if not isinstance(decisions, list):
            raise TypeError("decide(state) must return a list of decisions")
    except Exception as e:
        errors.append("decide: " + _short(e))
        decisions = []
    memo = dict(getattr(mod, "MEMO", None) or {}) if isinstance(getattr(mod, "MEMO", None), dict) else {}
    for d in decisions:
        if isinstance(d, dict) and isinstance(d.get("memo"), dict) and d.get("position") is not None:
            memo[str(d["position"])] = d["memo"]
    head = st.get("content")
    saw = {str(p["id"]): p["content"].get("sha") for p in st.get("positions") or []
           if isinstance(p, dict) and p.get("id") and isinstance(p.get("content"), dict) and head.get("allowed")
           and p["content"].get("state") in ("ready", "used")} if isinstance(head, dict) else None
    body = {"plan": st.get("plan_id"), "cycle": n, "decisions": decisions, **({"content": saw} if saw is not None else {}),
            **({"memo": memo} if memo else {}), **({"dry": True, "token": token} if dry else {})}
    res = call("exit_decisions", body)
    if res.get("stop"):
        out.update(stop=True, errors=errors, ms=round((time.time() - t0) * 1000, 1))
        return out
    out["decided"] = len(res.get("accepted") or [])
    out["refused"] = res.get("refused") or []
    if out["refused"]:
        errors.append(f"{len(out['refused'])} decisions refused: " +
                      "; ".join("; ".join(r.get("errors") or []) for r in out["refused"][:3])[:400])
    act = getattr(mod, "act", None)
    todo = [] if dry else list(res.get("act") or [])
    started = 0
    try:
        started = _acts(todo, act, st, n, errors, out)
    except Exception as e:
        errors.append("acts: " + _short(e))
        started = out.get("_started", started)
        for rest in todo[started:]:
            _post_skip({"event": rest["event"], "ok": False, "skipped": True, "error": "not acted: " + _short(e)[:200]})
    out.pop("_started", None)
    out.update(errors=errors, ms=round((time.time() - t0) * 1000, 1))
    return out


def _acts(todo: list, act, st: dict, n: int, errors: list, out: dict) -> int:
    """The cycle's venue acts, one after the other — each with the app's leave, each result posted (_post_result: a result the app does not take now is kept, never dropped with the acts after it)."""
    for i, a in enumerate(todo):
        out["_started"] = i
        if _stop.is_set():
            for rest in todo[i:]:
                try:
                    call("exit_result", {"event": rest["event"], "ok": False, "skipped": True,
                                         "error": "stopped before act()"}, timeout=5)
                except Exception:
                    pass
            return len(todo)
        progress(n, st.get("plan_id"))
        try:
            leave = call("exit_may_act", {"plan": st.get("plan_id"), "event": a["event"]}, timeout=10)
        except Exception:
            leave = {"act": False, "report": True}
        if not (isinstance(leave, dict) and leave.get("act")):
            if isinstance(leave, dict) and leave.get("stop"):
                _stop.set()
            if isinstance(leave, dict) and (leave.get("stop") or leave.get("report")):
                _post_skip({"event": a["event"], "ok": False, "skipped": True, "error": "no leave to act"})
            continue
        if not callable(act):
            errors.append("act: the repricer has no act(decision) — automatic execution needs it")
            _post_result({"event": a["event"], "ok": False, "error": "no act()"})
            continue
        out["_started"] = i + 1
        try:
            r = _call_fn(act, a, st) or {}
            if not isinstance(r, dict):
                r = {"ok": bool(r)}
        except Exception as e:
            r = {"ok": None, "unknown": True, "error": _short(e)}
            errors.append("act: " + _short(e))
        if not _post_result({"event": a["event"], **{k: r.get(k) for k in ("ok", "venue_ref", "price_seen", "error",
                                                                          "qty_filled", "unknown", "content_sha")}}):
            errors.append(f"the result of event {a['event']} did not reach the app — kept, posted again next cycle")
        out["acted"] += 1
        if r.get("ok") is None or r.get("unknown"):
            out["no_answer"] = out.get("no_answer", 0) + 1
            for rest in todo[i + 1:]:
                _post_skip({"event": rest["event"], "ok": False, "skipped": True, "why": "no_answer",
                            "error": NOT_ACTED_NO_ANSWER})
            return len(todo)
    return len(todo)


def progress(n: int, plan_id) -> None:
    """Alive inside a long cycle (before an act(), before verify()): at most every PROGRESS_S — the app's watchdog judges a call that hangs, not a cycle with many acts."""
    if time.time() - _beat_at[0] < PROGRESS_S:
        return
    _beat_at[0] = time.time()
    try:
        r = call("exit_heartbeat", {"plan": plan_id, "cycle": n, "progress": True}, timeout=10)
        if isinstance(r, dict) and r.get("stop"):
            _stop.set()
    except Exception:
        pass


def run(bid: str, *, once: bool, dry: bool, plan: int | None) -> int:
    token = os.environ.get("HCB_EXIT_TEST_TOKEN", "") if dry else ""
    rep = Repricer(os.path.join(os.getcwd(), "exit", "repricer.py"))
    try:
        min_s = float(os.environ.get("HCB_EXIT_MIN_CADENCE_S") or 5)
    except ValueError:
        min_s = 5.0
    n, last_verify, fails = 0, 0.0, 0
    tries, check_at, cap, plan_id, checked = 0, None, 3600.0, plan, False
    while not _stop.is_set():
        n += 1
        cadence = 60.0
        look_now = False
        try:
            res = cycle(rep, n, plan=plan, dry=dry, token=token, checked=checked)
            if res.get("stop"):
                print(f"[exit] stopping: {res.get('why') or 'the app says this plan does not run now'}", flush=True)
                return 0
            if _stop.is_set() and not once:
                return 0
            cadence = max(min_s, float(res.get("cadence_s") or 60))
            cap = max(min_s, float(res.get("recheck_s") or min(cadence, 3600.0)))
            plan_id = res.get("plan") or plan_id
            vs = float(res.get("verify_s") or 0) or None
            fails = 0
            if res.get("verified"):
                last_verify = time.time()
            held = {**_held(res), "no_answer": res.get("no_answer") or 0}
            if vs and time.time() - last_verify >= vs and not dry and not _stop.is_set():
                last_verify = time.time()
                progress(n, res.get("plan"))
                held.update(_verify(rep, n, res.get("plan")))
            hb = call("exit_heartbeat", {"plan": res.get("plan"), "cycle": n, "ms": res.get("ms"),
                                         "ok": not res.get("errors"), "errors": res.get("errors") or [],
                                         **({"dry": True, "token": token} if dry else {})})
            _beat_at[0] = time.time()
            if isinstance(hb, dict) and hb.get("stop"):
                print(f"[exit] stopping: {hb.get('why') or 'the app does not hear this process'}", flush=True)
                return 0
            if res.get("errors"):
                msg = " | ".join(res["errors"])[:2000]
                say(f"[exit] cycle {n}: {msg}", key=msg)
            if once:
                print(json.dumps({"exit_test": {k: res.get(k) for k in ("positions", "decided", "refused", "errors",
                                                                        "ms", "has_verify") if k in res}},
                                 default=str), flush=True)
                return 0
            if not dry:
                tries, check_at, look_now = _next_check(held, tries, cap)
                checked = look_now
        except AppError as e:
            fails += 1
            say(f"[exit] cycle {n}: the app refused ({e.status}): {e}", key=f"refused {e.status} {e}")
            if once:
                print(json.dumps({"exit_test": {"errors": [f"the app refused ({e.status}): {e}"]}}), flush=True)
                return 2
        except (urllib.error.URLError, OSError) as e:
            fails += 1
            say(f"[exit] cycle {n}: cannot reach the app: {e}", key=f"unreachable {e}")
            if once:
                print(json.dumps({"exit_test": {"errors": [f"cannot reach the app: {e}"]}}), flush=True)
                return 3
            cadence = min(60.0, 2.0 * fails)
        except Exception as e:
            fails += 1
            say(f"[exit] cycle {n}: {_short(e)}", key=_short(e))
            if once:
                print(json.dumps({"exit_test": {"errors": [_short(e)]}}), flush=True)
                return 4
            cadence = min(60.0, 2.0 * fails)
        look_at = time.time() + cadence
        if not look_now:
            checked = False
            if min(look_at, check_at or look_at) - time.time() > REST_S:
                _rest()
        while not look_now and not _stop.is_set():
            due = look_at if check_at is None else min(look_at, check_at)
            if _wake.wait(max(0.0, due - time.time())) or time.time() >= look_at - 0.05:
                break
            got = _probe(rep, n, plan_id)
            tries, check_at, look_now = _next_check(got, tries, cap)
            checked = look_now and not got.get("stop")
        _wake.clear()
    return 0


def _rest() -> None:
    """Before a long wait: what the look left behind goes back to the system."""
    gc.collect()
    heap.trim()


def _held(st: dict) -> dict:
    return {k: st.get(k) for k in ("held", "recheck_at", "recheck_s") if isinstance(st, dict) and k in st}


def _next_check(info: dict, tries: int, cap: float) -> tuple[int, float | None, bool]:
    now = time.time()
    if info.get("stop") or info.get("settled"):
        return tries, None, True
    rc = info.get("recheck_at")
    rc = float(rc) if isinstance(rc, (int, float)) and not isinstance(rc, bool) else None
    failed = bool(info.get("error")) and ("held" not in info or bool(info.get("held")))
    if info.get("no_answer") or failed or (rc is not None and rc <= now):
        tries += 1
        wait = RETRY_FIRST_S * 2 ** min(tries - 1, 20) * (1.0 + RETRY_JITTER * random.random())
        return tries, now + min(cap, wait), False
    if rc is not None:
        return tries, rc + 5.0, False
    return 0, None, False


def _verify(rep: Repricer, n: int, plan_id) -> dict:
    try:
        mod = rep.load()
        ver = getattr(mod, "verify", None)
        if not callable(ver):
            return {}
        st = call("exit_state", {"cycle": n})
        if st.get("stop"):
            return {}
        res = call("exit_verify", {"plan": plan_id, "items": ver(st) or []})
        _say_verify(res)
        return res if isinstance(res, dict) else {}
    except Exception as e:
        say(f"[exit] verify: {_short(e)}")
        return {"error": True}


def _probe(rep: Repricer, n: int, plan_id) -> dict:
    try:
        mod = rep.load()
        ver = getattr(mod, "verify", None)
        if not callable(ver):
            return {}
        progress(n, plan_id)
        st = call("exit_state", {"cycle": n})
        if st.get("stop"):
            return {"stop": True}
        h = _held(st)
        rc = h.get("recheck_at")
        if not isinstance(rc, (int, float)) or rc > time.time():
            return h
        res = call("exit_verify", {"plan": st.get("plan_id") or plan_id, "items": ver(st) or []})
        _say_verify(res)
        return res if isinstance(res, dict) else {}
    except Exception as e:
        say(f"[exit] venue re-check: {_short(e)}", key=f"recheck {_short(e)}")
        return {"error": True}


def _say_verify(res) -> None:
    if isinstance(res, dict) and res.get("refused"):
        msg = "; ".join(str(x) for x in res["refused"][:3])[:600]
        say(f"[exit] verify: {msg}", key=msg)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="exit_child")
    p.add_argument("business")
    p.add_argument("--once", action="store_true")
    p.add_argument("--dry", action="store_true")
    p.add_argument("--plan", type=int, default=None)
    a = p.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: (_stop.set(), _wake.set()))
    signal.signal(signal.SIGUSR1, lambda *_: _wake.set())
    os.environ.setdefault("HCB_BUSINESS", a.business)
    try:
        return run(a.business, once=a.once, dry=a.dry, plan=a.plan)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
