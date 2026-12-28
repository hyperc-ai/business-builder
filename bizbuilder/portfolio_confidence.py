"""Small, immutable confidence receipts for portfolio history and task cards."""
from __future__ import annotations

from . import db

HOLD = "Confidence was not verified for every selection. Review this portfolio and place it manually."


def _value(*values):
    return next((float(x) for x in values if type(x) in (int, float) and -1 <= x <= 1), None)


def _dict(v):
    if isinstance(v, str):
        v = db.jload(v, {})
    return v if isinstance(v, dict) else {}


def _rows(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _one_step(fit: dict, result: dict, selected) -> bool:
    base, cut = result.get("confidence_thresh_calibrated"), result.get("confidence_thresh_effective")
    return (selected is not None and fit.get("engine") == "p34" and not result.get("mock") and
            fit.get("api") not in ("v2", "v3") and
            not any(result.get(k) for k in ("confidence_adjustment", "updates", "steps")) and
            not any("added_in_update" in row for row in _rows(result.get("menu"))) and
            _value(result.get("confidence_correction")) == selected and
            all(type(x) in (int, float) for x in (base, cut)) and abs(base + selected - cut) < 1e-6)


def receipt(bid, fid, lines, attempt_id=None) -> dict:
    """Read only this proposal's originating records."""
    attempt = (db.q1("SELECT fit_id,params FROM fit_attempts WHERE business_id=? AND id=?", (bid, attempt_id))
               if attempt_id else None) or {}
    if fid and attempt.get("fit_id") and fid != attempt["fit_id"]:
        attempt = {}
    fid = fid or attempt.get("fit_id")
    fit = (db.q1("SELECT engine,api,params,request,result FROM fits WHERE business_id=? AND id=?", (bid, fid))
           if fid else None) or {}
    params = _dict(attempt.get("params"))
    if (fit.get("engine") or params.get("engine")) == "local":
        return {"status": "local", "fit_id": fid}
    req, result = _dict(fit.get("request")), _dict(fit.get("result"))
    adj = _dict(result.get("confidence_adjustment"))
    risk = _dict(req.get("risk_confidence"))
    sent = _value(req.get("confidence_correction"), _dict(fit.get("params")).get("confidence_correction"),
                  params.get("confidence_correction"), adj.get("requested"))
    effective = _value(adj.get("effective"), result.get("confidence_correction"))
    selected = _value(sent, effective)
    per_update = {x["update"]: _value(x.get("correction")) for x in _rows(adj.get("effective_in_updates"))
                  if type(x.get("update")) is int}

    def indexes(key):
        values = adj.get(key)
        return [n for n in values if type(n) is int] if isinstance(values, list) else []

    applied = indexes("applied_in_updates")
    skipped = indexes("not_applied_in_updates")
    mismatch = any(v is not None and _value(v) != selected for v in
                   (risk.get("cc"), adj.get("requested"), adj.get("effective"), result.get("confidence_correction"),
                    *per_update.values()))
    one = _one_step(fit, result, selected)
    if one:
        applied = [1]
    updates = {}
    for row in _rows(result.get("menu")):
        n = 1 if one else row.get("added_in_update")
        if not row.get("qty") or type(n) is not int:
            continue
        key = str(row.get("key"))
        updates[key] = n if updates.get(key, n) == n else None
    steps = {str(x.get("key")): updates.get(str(x.get("key"))) for x in _rows(lines)}

    def status(n):
        if n in skipped:
            return "ignored"
        if selected is not None and n in applied and per_update.get(n, effective) == selected:
            return "applied"
        return "unverified"

    states = {status(n) for n in steps.values()}
    state = "mixed" if len(states) > 1 else next(iter(states), "unverified")
    if mismatch:
        state = "mismatch"
    elif selected is None:
        state = "unknown"
    return {"fit_id": fid, "selected": selected, "sent": sent, "effective": effective, "risk": risk,
            "status": state, "steps": steps, "applied": applied, "ignored": skipped, "corrections": per_update,
            "sweep": [[x["correction"], x["n_selected"]] for x in _rows(result.get("confidence_sweep"))
                      if _value(x.get("correction")) is not None and type(x.get("n_selected")) is int],
            "review": mismatch or (bool(risk) and state != "applied")}


def backfill():
    """Once per legacy trade."""
    from . import events
    for row in db.q("SELECT id FROM trades WHERE fit_confidence IS NULL AND "
                    "(fit_id IS NOT NULL OR attempt_id IS NOT NULL) ORDER BY id DESC"):
        tid = row["id"]
        try:
            t = db.q1("SELECT business_id,fit_id,lines,attempt_id FROM trades WHERE id=?", (tid,))
            if t:
                data = receipt(t["business_id"], t["fit_id"], db.jload(t["lines"], []), t["attempt_id"])
                db.x("UPDATE trades SET fit_confidence=? WHERE id=? AND fit_confidence IS NULL", (db.jdump(data), tid))
        except Exception as exc:
            events.emit("error", f"Portfolio #{tid} confidence could not be recovered ({type(exc).__name__})")


def review(t):
    return bool(t and _dict(t.get("fit_confidence")).get("review"))


def signed(v):
    return (f"{v:+.2f}" if v else "0.00").replace("-", "−")


_STATUS = {"applied": "Applied", "ignored": "Not applied to these picks", "mixed": "Mixed updates",
           "unverified": "Application unverified", "mismatch": "P34 confidence mismatch"}


def _label(state, value):
    if value is None:
        return "Local model" if state == "local" else "Confidence not recorded"
    label = "Confidence " + signed(value)
    return label if state == "applied" else label + " · " + _STATUS.get(state, _STATUS["unverified"])


def compact(t):
    data = _dict(t.get("fit_confidence"))
    value = _value(data.get("selected"))
    return {"confidence": _label(data.get("status"), value), "confidence_value": value}


def view(t, b):
    from . import risk
    data = _dict(t.get("fit_confidence"))
    value = _value(data.get("selected"))
    state = data.get("status", "unknown")
    label = _label(state, value)
    if value is None:
        return {"status": state, "label": label}
    current = risk.confidence_view(b)["cc"]
    steps = data.get("steps") or {}
    order = sorted({n for n in steps.values() if n is not None})
    words = _STATUS.get(state, _STATUS["unverified"])
    if state == "mismatch" and data.get("effective") is not None:
        words += " · Reported " + signed(data["effective"])
    if len(order) == 1 and None not in steps.values():
        words = (f"Applied in update {order[0]}" if state == "applied" else
                 words + f" · Selected in update {order[0]}")
    if data.get("ignored") and state == "applied":
        words += " · Skipped in " + ", ".join(f"update {i}" for i in data["ignored"])
    count = next((n for cc, n in data.get("sweep", []) if cc == current), None)
    return {"label": label, "selected": value, "current": current, "status": state, "detail": words,
            "origin": "Sent" if data.get("sent") is not None else "P34 reported",
            "review": data.get("review"), "sweep_count": count,
            "steps": [{"key": key, "update": n, "status": "Not applied" if n in data["ignored"] else
                       "Applied" if n in data["applied"] and state != "mismatch" else "Unverified"}
                      for key, n in steps.items()]
            if len(order) > 1 or state == "mixed" else []}
