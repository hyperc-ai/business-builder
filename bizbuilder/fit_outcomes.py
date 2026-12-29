"""Lossless distinctions for the repair robot."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import db, p34

TIME = {"time", "expiry", "use_by", "kept_cap", "timeout", "timed_out", "context_timeout",
        "deadline_exceeded", "fit_timeout", "grounding_timeout", "model_timeout"}
BUDGET = {"budget", "budget_exhausted", "fit_window", "wallet", "fit_allowance", "insufficient_balance",
          "max_updates", "credit_limit", "free_key_limit"}
INTAKE = {"intake_rejected", "validation_failed", "invalid_request", "invalid_data", "grounding_rejected"}
NO_VERDICT = {"technical", "time", "budget", "interrupted", "unavailable", "refused", "unknown", "held",
              "building", "built", "intake"}
ANSWERS = {"selected", "empty", "abstained", "confidence_gate"}


def _json(v, default):
    obj = db.jload(v, default) if isinstance(v, str) else v
    return obj if isinstance(obj, type(default)) else default


def limit(*codes):
    for code in codes:
        if isinstance(code, str):
            if code in TIME:
                return "time"
            if code in BUDGET:
                return "budget"
    return ""


def cutoff(f: dict, end: dict) -> str:
    """Use the fit's receipt."""
    final = end.get("final_reason")
    if final == "complete" and f.get("status") == "done":
        return ""
    stop = _json(f.get("stopped"), {}).get("by") or f.get("canceled_by")
    code = f.get("error_code")
    if final == "max_updates" and end.get("hold_cap") and not limit(stop, code):
        return "held"
    return limit(stop, code, final)


def classify(f: dict) -> dict:
    end = p34._end(f)
    final = end.get("final_reason")
    stop = _json(f.get("stopped"), {}).get("by") or f.get("canceled_by")
    code = f.get("error_code")
    cut = cutoff(f, end)
    status = f.get("status")
    if cut:
        result = cut
    elif status == "done" and final == "complete":
        result = "complete"
    elif code in INTAKE:
        result = "intake"
    elif stop or code == "fit_canceled" or final in ("stopped", "canceled", "cancelled"):
        result = "interrupted"
    elif status == "failed":
        result = "refused" if code in p34.MODEL_DATA_FAILURES else "technical"
    elif status == "done":
        result = final or "unknown"
    else:
        result = "pending"
    row = db.q1("SELECT CASE WHEN json_valid(result) THEN json_extract(result,'$.updates') END raw, "
                "CASE WHEN json_valid(result) AND json_type(result,'$.n_selected')='integer' THEN "
                "json_extract(result,'$.n_selected') END n "
                "FROM fits WHERE id=?", (f.get("id"),)) if f.get("id") else None
    n_all = row["n"] if row else _json(f.get("result"), {}).get("n_selected")
    whole = {}
    if result == "unknown" and not end.get("steps") and end.get("status") != "partial" and type(n_all) is int:
        result, whole = "complete", {"answer": n_all}
    updates = _json(row["raw"], []) if row else _json(_json(f.get("result"), {}).get("updates"), [])
    if not updates:
        updates = _json(f.get("updates"), [])
    added = {}
    for u in updates:
        if isinstance(u, dict) and (key := p34._int(u.get("update"))) is not None:
            n = u.get("new_trades")
            added[key] = n if key not in added and type(n) is int and n >= 0 else None
    doc = _json(f.get("step_ends"), {})
    marked = {s["step"]: s for s in doc.get("steps", []) if "step" in s}
    steps = []
    for i, s in enumerate(end.get("steps") or [], 1):
        num, name = s.get("step") or i, s.get("model")
        context = _json((end.get("models") or {}).get(name), {})
        instant = _json(context.get("instant"), {})
        state, error = s.get("state"), s.get("error_code")
        refusal = s.get("refused")
        reason = s.get("no_trade_reason")
        failure = context.get("failure")
        outcome = p34.step_end(s, end.get("hold_cap"))
        stopped = marked.get(num, {}).get("stop")
        n = added.get(p34._int(s.get("update"))) if state == "done" else None
        if state == "built":
            outcome = "built"
        elif state == "done":
            if instant.get("kind") == "refused":
                outcome = "inapplicable"
            elif instant.get("kind") == "abstained":
                outcome = "abstained"
            elif reason in p34.DECLINES:
                outcome = "abstained" if reason == "abstained" else "confidence_gate"
            elif isinstance(n, int) and n >= 0:
                outcome = "selected" if n else "empty"
            else:
                outcome = "unknown"
        elif limit(error, refusal, stopped, failure):
            outcome = limit(error, refusal, stopped, failure)
        elif outcome == "unavailable":
            if failure in p34.MODEL_DATA_FAILURES:
                outcome = "refused"
            elif context.get("state") in ("building", "pending"):
                outcome = "building"
            elif context.get("state") == "failed" and failure:
                outcome = "technical"
        elif outcome == "cut":
            outcome = cut or "interrupted"
        elif outcome == "failed":
            outcome = "intake" if error in INTAKE else "technical"
        steps.append({k: v for k, v in {
            "step": num, "model": name, "state": state, "outcome": outcome, "added": n,
            "update": s.get("update"), "code": error, "reason": reason, "refused": refusal,
            "context_state": context.get("state"), "context_failure": failure,
            "instant": instant.get("kind"), "stop": stopped, "hold": end.get("hold_code") if outcome == "held" else None,
            "feedback": str(s.get("error") or s.get("feedback") or instant.get("detail") or
                            context.get("error") or "")[:600],
        }.items() if v is not None and v != ""})
    for model, context in (end.get("models") or {}).items():
        if not isinstance(context, dict) or any(s.get("model") == model for s in steps):
            continue
        failure = context.get("failure")
        if failure:
            steps.append({"model": model, "state": "unobserved", "context_failure": failure,
                          "outcome": limit(failure) or ("refused" if failure in p34.MODEL_DATA_FAILURES
                                                        else "unavailable")})
    return {"submission": "accepted", "processing": result, "final": final, "stop": stop,
            "code": code, "feedback": str(f.get("feedback") or end.get("detail") or "")[:900],
            "context": f.get("context_id"), "steps": steps, **whole}


def completed(doc: dict) -> bool:
    """Only positive evidence of a completed scoring path."""
    steps = doc.get("steps") or []
    return (doc.get("processing") == "complete" and bool(steps)
            and all(s["outcome"] not in NO_VERDICT and s.get("state") == "done" for s in steps)
            and steps[-1]["outcome"] in ("selected", "empty"))


def finished(doc: dict) -> bool:
    """Every step ran to its end and one of them gave its verdict: the pipeline works."""
    steps = doc.get("steps") or []
    if not steps:
        return doc.get("processing") == "complete" and doc.get("answer") is not None
    return (doc.get("processing") == "complete"
            and all(s["outcome"] not in NO_VERDICT and s.get("state") == "done" for s in steps)
            and any(s["outcome"] in ANSWERS for s in steps))


def _stat(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_ctime_ns, s.st_size, s.st_mtime_ns


def inputs(b, *, model, cc, window, policy, blank, risk, base, cap):
    """Conservative identity for a pre-fit skip."""
    from . import outcome_bounds, writeoff_horizon
    path = p34.table_path(b["folder"], "current_menu")
    if not path or not p34.table_path(b["folder"], "menus"):
        return None
    def files():
        return {k: _stat(p) for k in p34.REQUEST_TABLES if (p := p34.table_path(b["folder"], k))}
    before = files()
    sig = p34.request_sig(b["folder"], window, policy, base, blank, risk, grouping=p34._grouping_fp(b),
                          horizon=writeoff_horizon.weeks_of(b), bounds=outcome_bounds.parameters(b))
    sig.pop(p34.PROFIT_SOURCE, None)
    if before["current_menu"][3] > 128 * 1024 * 1024 or not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(chunk)
    if before != files():
        return None
    data = [sig, before, digest.hexdigest(), model, cc, cap, b.get("calc_budget")]
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def skip_proof(b: dict) -> str:
    """Verify eligibility using app evidence, regardless of the robot's prose."""
    from . import fit_burst, ledger, orchestrator
    path = p34.table_path(b["folder"], "current_menu")
    if not path:
        return ""
    before = _stat(path)
    held = set(ledger.held(b))
    if held:
        counts = ledger.exclusions(Path(b["folder"]), held)
        if (not counts.get("error") and counts.get("rows") and counts["rows"] == counts.get("excluded_rows")
                and before == _stat(path) and set(ledger.held(b)) == held):
            return "all_held"
    f = db.q1("SELECT id, status, request, context_id, step_ends, updates, error_code, canceled_by, stopped, "
              "json_extract(result,'$.n_selected') n FROM fits WHERE business_id=? AND engine='p34' "
              "AND status='done' AND json_valid(result) ORDER BY submitted_at DESC LIMIT 1", (b["id"],))
    if not f or f["n"] != 0:
        return ""
    req = _json(f["request"], {})
    if not req.get("skip_basis") or req.get("step_hold") or not completed(classify(f)):
        return ""
    decision = orchestrator.next_fit_decision(b)
    if decision or f["context_id"]:
        if not (decision and decision.get("action") == "reuse" and f["context_id"]
                and decision.get("context_id") == f["context_id"]):
            return ""
    window = p34.resolve_window(b["folder"], p34.window_of(b), p34.horizon_of(b))
    from . import menus
    params = ((menus.current(b["id"]) or {}).get("meta") or {}).get("fit_params") or {}
    stamp = inputs(b, model=params.get("model") or p34.settings(b)["p34_model"], cc=orchestrator.fit_selectivity(b), window=window,
                   policy=p34.policy_of(b), blank=p34.blank_of(b), risk=p34.risk_of(b), base=p34._base(b)[0],
                   cap=fit_burst.max_updates_for(b))
    return "identical" if stamp and stamp == req["skip_basis"] else ""
