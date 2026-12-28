from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34

router = APIRouter()

STEP_STREAK = 3
FIRST_MENU_STEP_STREAK = 2
HOLD_RETRY_S = 7 * 86400
TRIGGER_RETRY_S = 8 * 86400
SETTING = "p34_step_hold"
LAST_LIFT_SHOWN_S = 7 * 86400
FITS_KEPT = 5
CTXS_KEPT = 10
NOT_RUN = "not_run"
NO_GROWTH_LIFT = p34.NO_GROWTH_FAILURES
CUT_STREAK = 5
CUT_RETRY_S = 24 * 3600
TOO_SLOW = "too_slow"
MENU_TIME_STOPS = ("use_by", "expiry")
OVERDUE_GRACE_S = 3600
AUTO = "the app"
QUIET_LIFTS = ("no_servable", "day")
RELIFTS = ("growth", "week", *QUIET_LIFTS)
ENDS_ORDER = ("refused", "refused_build", "cut", "not_reached", "failed", "unavailable", "held")

_LIFTS = ("when the way the outcomes are worked out changes (the labels report's methods, research/LABELS.md or a "
          "labelling script), when the columns, the fit data amount, the outcome policy or the methods left blank "
          "change")
WORDS = {
    "end": {"answered": "answered", "refused": "refused the history", "failed": "failed",
            "unavailable": "could not be served by the kept context", "held": "was not run (held)",
            "cut": "did not finish"},
    "end_time": {"use_by": "did not finish within the menu's time (stopped at its use-by)",
                 "expiry": "did not finish within the menu's time (stopped at its expiry)"},
    "steps_line": "P34's steps in this fit: {parts}.",
    "streak_line": "{model} has refused this same history {n} times in a row.",
    "cut_line": ("{model} has not finished within the menu's time {n} times in a row — a matter of time, never a "
                 "verdict on the history."),
    "trigger": "P34's deeper step {model} refused this same history {n} times in a row ({words})",
    "trigger_sel": "; the steps before it selected {k} line{s}",
    "trigger_menu": " on menu #{seq}",
    "hold_notice": ("“{name}”: P34's deeper analysis step {model} refused this business's history {n} times in a row "
                    "({words}). The app no longer asks P34 to run it: each fit takes the answer of the steps before it "
                    "({before}) — sooner, and no deeper step is spent on a history it refuses. It runs again by itself "
                    "{lifts}. To run it again now: Menus tab → “P34 calculation budget” → “Run {model} again”."),
    "hold_event": "P34's deeper step {model} refused this same history {n} times in a row — held: fits stop after step "
                  "{cap}",
    "rehold_event": "P34's deeper step {model} refused the history again after it was tried again — held again",
    "card": ("P34's deeper step {model} is held: it refused this history {n} times in a row ({words}). Since {since} "
             "each fit stops after step {cap} ({before}) and {model} is not run. It runs again by itself {lifts}. "
             "Outcomes worked out again from a data or settings file alone do not lift it: “Run {model} again” "
             "does."),
    "card_too_large": ("P34's deeper step {model} is held: it found this history too large {n} times in a row. Since "
                       "{since} each fit stops after step {cap} ({before}) and {model} is not run. It runs again by "
                       "itself when what P34 is sent changes — the fit data amount, the columns, the way the outcomes "
                       "are worked out — and once a week; more data only makes it larger."),
    "lifts": {"growth": f"{_LIFTS}, once the history has grown by a tenth, and once a week",
              "same": f"{_LIFTS}, and once a week — more history counted the same way would not change its answer",
              "larger": f"{_LIFTS}, and once a week — more data only makes it larger"},
    "lift_label": "Run {model} again",
    "lift_tip": ("The next fits ask P34 for its deeper step again, as before the hold — each fit then waits for it. "
                 "If it refuses this same history {n} more times in a row, it is held again."),
    "lift_said": "P34's deeper step {model} runs again from the next fit.",
    "lift_agent": ("Running P34's deeper step again is the member's: it asks P34 for its deeper analysis on every fit. "
                   "Ask the member — Menus tab, “P34 calculation budget”."),
    "lift_none": "P34's deeper step is not held.",
    "last_lift": "{model} runs again since {at}: {why}.",
    "lift_why": {"labelling": ("the way the outcomes are worked out changed (the labels report's methods, "
                               "research/LABELS.md or a labelling script)"),
                 "facts": "the columns, the fit data amount, the outcome policy or the methods left blank changed",
                 "growth": "the history grew by a tenth since it was held",
                 "week": "a week passed — P34 is asked again whether its answer changed",
                 "member": "you asked for it", "member_robot": "the member asked for it",
                 "review": "the state review found the hold out of date",
                 "day": "a day passed — one fit checks whether it now finishes within the menu's time",
                 "no_servable": ("the steps before it score no menu on this history (each gave only an instant "
                                 "verdict): held, P34 would build a new context for every menu")},
    "auto_lift_notice": "“{name}”: P34's deeper step {model} runs again from the next fit: {why}.",
    "lift_event": "P34's deeper step {model} runs again from the next fit: {why}",
    "fit_held": "stopped after update {n} — P34's deeper step {model} is held (it refused this history before)",
    "verdict_held": ("{scored} scored it and selected nothing; its deeper step {model} was not run (held: it refused "
                     "this history before)"),
    "robot_hold": ("P34's deeper step {model} is held: it refused this history {n} times in a row ({words}); every "
                   "fit stops after step {cap}. Only the member runs it again by hand (Menus tab). It runs again by "
                   "itself {lifts}. Outcomes worked out again from a data or settings file alone do not lift it — a "
                   "change of how the outcomes are counted belongs in research/LABELS.md. Never change the outcomes "
                   "only to lift it."),
    "slow_words": "in fact it did not finish within a menu's time — no verdict on the history",
    "slow_stops": {"use_by": "it was stopped at the menu's use-by each time",
                   "expiry": "it was stopped at the menu's expiry each time",
                   "mixed": "it was stopped at the menu's use-by or its expiry each time"},
    "slow_notice": ("“{name}”: P34's deeper analysis step {model} did not finish within a menu's time {n} times in a "
                    "row ({stops}), so the app now asks P34 to stop after step {cap} — fits answer sooner; it runs "
                    "again once a day and with “Run {model} again” (Menus tab → “P34 calculation budget”)."),
    "slow_event": ("P34's deeper step {model} did not finish within a menu's time {n} times in a row — held: fits stop "
                   "after step {cap}; it runs again once a day"),
    "slow_rehold_event": ("P34's deeper step {model} did not finish within the menu's time again when it was tried "
                          "again — held again"),
    "slow_card": ("P34's deeper step {model} is held: it did not finish within a menu's time {n} times in a row "
                  "({stops}) — a matter of time, not a verdict on this history. Since {since} each fit stops after "
                  "step {cap} ({before}) and {model} is not run. It runs again by itself once a day (one fit checks "
                  "whether it now finishes) and {lifts}; more history only makes it slower."),
    "slow_lift_tip": ("The next fits ask P34 for its deeper step again, as before the hold — each fit then waits for "
                      "it: at most until the menu's use-by, or longer when the steps before it selected nothing and "
                      "you keep fits running past the menu's expiry. If it does not finish within a menu's time {n} "
                      "more times in a row, it is held again."),
    "slow_robot": ("P34's deeper step {model} is held because it did not finish within a menu's time {n} times in a "
                   "row ({stops}) — a matter of time, NOT a refusal of the history: it neither refused the history "
                   "nor failed, so it is no evidence about the outcomes. Every fit stops after step {cap}. It runs "
                   "again by itself once a day (one uncapped fit checks whether it now finishes) and {lifts}; only "
                   "the member runs it again by hand (Menus tab). Never change the outcomes, the labels or the data "
                   "to make it finish."),
    "slow_fit_held": ("stopped after update {n} — P34's deeper step {model} is held (it did not finish within a menu's "
                      "time before)"),
    "slow_verdict_held": ("{scored} scored it and selected nothing; its deeper step {model} was not run (held: it did "
                          "not finish within a menu's time before)"),
    "since_first": ("P34's deeper analysis ({model}) has not completed for this business since {first}: of {n} fits "
                    "since then, {parts}."),
    "not_now": ("P34's deeper analysis ({model}) has not completed since the way the outcomes are worked out or what "
                "P34 is sent last changed ({since}): of {n} fits since, {parts}. It last completed on {last}."),
    "parts": {"refused": "it refused the history on {k} ({words})",
              "refused_build": "it refused the history at its kept context's build on {k} ({words})",
              "cut": "it was cut short before it finished on {k}",
              "cut_time": "it did not finish within the menu's time on {k} (stopped at its use-by or expiry)",
              "cut_some": "it was cut short before it finished on {k} ({j} of them at the menu's use-by or expiry)",
              "not_reached": "an earlier step did not answer on {k}",
              "failed": "it failed on {k}", "unavailable": "the kept context could not serve it on {k}",
              "held": "it was held on {k}"},
    "operating_without": " The business started operating without it.",
    "held_tail": " It is held now: the fits stop after the steps before it (Menus tab → P34 calculation budget).",
    "slow_held_tail": (" It is held now because it did not finish within a menu's time: the fits stop after the steps "
                       "before it (Menus tab → P34 calculation budget)."),
    "tip": ("P34 answers a fit in steps: the first ones are quick, the deeper analysis calibrates how much to buy on "
            "this market's own history. Until it completes, the business trades on the quicker steps' answers. P34's "
            "own words for each fit are on the Menus tab (Fit attempts)."),
    "fit_attempts_head": "Note: {text}",
    "evidence_head": "## P34's deeper analysis on this history (measured by the app)",
    "evidence_streak": "- {model} refused this same history {n} time{s} in a row ({code}){menu}",
    "evidence_cuts": "- {model} did not finish within the menu's time {n} time{s} in a row ({stops}){menu}",
    "stale_problem": "P34's deeper step is held for an earlier history",
    "stale_evidence": "{model} held since {since}; since then {why}",
    "stale_fix": "lifted the hold — the next fit runs the deeper step again",
    "overdue_problem": "P34's deeper step is held past its daily retry",
    "overdue_evidence": ("{model} held since {since} because it did not finish within a menu's time; its daily retry "
                         "is overdue (due {due}): no fit weighed the hold since — none was sent, or none of its "
                         "compound ({compound}) on a known history"),
    "idle_problem": "P34's deeper step is held on a business that does not operate (or the hold is switched off)",
    "idle_evidence": "{model} held since {since}; {why}",
    "idle_why": {"off": "the operator's switch p34_step_hold is off", "setup": "the business does not operate"},
}



def _utc(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else ""
    except (TypeError, ValueError):
        return ""


def _meta(b: dict | None) -> dict:
    m = (b or {}).get("meta") or {}
    if isinstance(m, str):
        m = db.jload(m, {}) or {}
    return m if isinstance(m, dict) else {}


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _name(x: dict) -> str:
    return str(x.get("model") or f"step {x.get('step') or '?'}")


def _words(code: Any) -> str:
    from . import p34
    return p34.MODEL_DATA_FAILURES.get(str(code or ""), str(code or "refused"))


def _error(b: dict | None, what: str, e: BaseException) -> None:
    try:
        events.emit("error", f"{what} failed: {type(e).__name__}: {e}", business_id=(b or {}).get("id"))
    except Exception:
        pass


def hold_on() -> bool:
    v = db.get_setting(SETTING, True)
    return not (v is False or str(v).strip().lower() in ("0", "off", "false", "no"))


def _steps(doc: dict | None) -> list[dict]:
    return [x for x in (doc or {}).get("steps") or [] if isinstance(x, dict)]


def slow(h: dict | None) -> bool:
    """Hold (or lift record) `h` is of a step too slow for a menu's time (TOO_SLOW) — else one that refused the history (a record from before TOO_SLOW names no code, or a refusal's)."""
    return isinstance(h, dict) and h.get("code") == TOO_SLOW


def menu_time_stop(f: dict) -> str | None:
    try:
        r = (db.q1("SELECT stopped, canceled_by FROM fits WHERE id=?", (f["id"],)) if f.get("id") else None) or f
        st = r.get("stopped")
        st = db.jload(st, {}) if isinstance(st, str) else st
        by = st.get("by") if isinstance(st, dict) and not st.get("taken") else None
        if by in MENU_TIME_STOPS:
            return str(by)
        return "expiry" if r.get("canceled_by") == "expiry" else None
    except Exception:
        return None


def _stops(by: Any) -> str:
    by = by if isinstance(by, dict) else {}
    kinds = [k for k in MENU_TIME_STOPS if _int(by.get(k))]
    return WORDS["slow_stops"][kinds[0] if len(kinds) == 1 else "mixed" if kinds else "use_by"]



def history(b: dict) -> dict | None:
    try:
        from . import labelling_basis, labels, p34_context
        nf = p34_context.facts(b)
        if not nf.get("schema_sig"):
            return None
        facts = p34_context.facts_sig({**nf, "desc_sig": None, "model": None})
        lab = labelling_basis.fp(labels.review_basis(b))
        if not lab:
            return None
        fp = hashlib.sha1(json.dumps({"facts": facts, "labelling": lab}, sort_keys=True).encode()).hexdigest()[:16]
        return {"fp": fp, "facts": facts, "labelling": lab}
    except Exception as e:
        _error(b, "reading the history's fingerprint", e)
        return None


def _hist(raw: Any) -> dict | None:
    doc = db.jload(raw, None) if isinstance(raw, str) else raw
    return doc if isinstance(doc, dict) and doc.get("fp") else None


def fit_history(f: dict) -> dict | None:
    try:
        if not f.get("id"):
            return _hist((db.jload(f.get("request"), {}) or {}).get("history")) if f.get("request") else None
        r = db.q1("SELECT context_id, CASE WHEN json_valid(request) THEN json_extract(request, '$.history') END h, "
                  "CASE WHEN json_valid(request) THEN json_extract(request, '$.context.role') END role "
                  "FROM fits WHERE id=?", (f["id"],))
        if not r:
            return None
        if r["role"] != "reuse":
            return _hist(r["h"])
        return context_history(r["context_id"])
    except Exception as e:
        _error({"id": f.get("business_id")}, f"reading the history of fit {f.get('id')}", e)
        return None


def context_history(cid: str | None) -> dict | None:
    if not cid:
        return None
    c = db.q1("SELECT CASE WHEN json_valid(f.request) THEN json_extract(f.request, '$.history') END h, "
              "CASE WHEN json_valid(c.meta) THEN json_extract(c.meta, '$.history') END m "
              "FROM p34_contexts c LEFT JOIN fits f ON f.id=c.fit_id WHERE c.id=?", (cid,))
    return _hist((c or {}).get("h")) or _hist((c or {}).get("m"))



def _doc_of(f: dict | None) -> dict | None:
    from . import p34
    if not f:
        return None
    if "step_ends" in f:
        return p34.step_doc(f.get("step_ends"))
    r = db.q1("SELECT step_ends FROM fits WHERE id=?", (f.get("id"),)) if f.get("id") else None
    return p34.step_doc((r or {}).get("step_ends"))


def unanswered(f: dict | None) -> bool:
    """A step of the fit did not answer (fits.step_ends: an end other than answered)."""
    return any(x.get("end") != "answered" for x in _steps(_doc_of(f)))


def ends_short(raw: Any) -> str:
    from . import p34
    out = []
    for x in _steps(p34.step_doc(raw)):
        end = str(x.get("end") or "")
        if end and end != "answered":
            out.append(f"{_name(x)} {end_words(x)}" + (f" ({x['code']})" if x.get("code") else ""))
    return "; ".join(out)


def end_words(x: dict) -> str:
    end = str(x.get("end") or "")
    if end == "cut" and x.get("stop") in WORDS["end_time"]:
        return WORDS["end_time"][x["stop"]]
    return WORDS["end"].get(end, end)


def _fit_context(f: dict) -> dict:
    from . import p34
    cid = f.get("context_id")
    if not cid and f.get("id"):
        r = db.q1("SELECT context_id, CASE WHEN json_valid(result) THEN json_extract(result, '$.context.id') END rc "
                  "FROM fits WHERE id=?", (f["id"],))
        cid = (r or {}).get("context_id") or (r or {}).get("rc")
    models = p34._end(f).get("models") if (f.get("id") or f.get("result")) else {}
    return {"id": cid, "models": models if isinstance(models, dict) else {}}


def _built_at(cid: str | None) -> float:
    if not cid:
        return 0.0
    r = db.q1("SELECT created_at FROM p34_contexts WHERE id=?", (cid,))
    try:
        return float((r or {}).get("created_at") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _cached_refusals(doc: dict, models: dict) -> dict:
    from . import p34
    out, changed = [], False
    for x in _steps(doc):
        m = models.get(_name(x)) if x.get("end") == "unavailable" else None
        if isinstance(m, dict) and str(m.get("failure") or "") in p34.MODEL_DATA_FAILURES:
            x = {**x, "end": "refused", "code": str(m["failure"]), "cached": True}
            changed = True
        out.append(x)
    return {**doc, "steps": out} if changed else doc


def _kept_nothing(m: Any) -> bool:
    from . import p34
    return isinstance(m, dict) and str(m.get("state") or "") in ("skipped", "failed") \
        and str(m.get("error") or "") in p34.KEEP_ONLY_ERRORS


def _scores_before(models: dict, steps: list[dict], k: int, name: str) -> bool | None:
    from . import p34
    if not models or not isinstance(models.get(name), dict) or _kept_nothing(models[name]):
        return None
    scoring = set(p34.scoring_models(models))
    named = [str(x["model"]) for x in steps if _int(x.get("step")) < k and x.get("model") and x["model"] in models]
    if named:
        return any(n in scoring for n in named)
    return bool(scoring - {name})


def _context_scores_nothing(b: dict, h: dict) -> bool:
    from . import p34, p34_context
    last = p34_context.rows(b["id"], None, 1)
    row = last[0] if last else None
    if not row or row.get("status") not in ("ready", "failed"):
        return False
    if row.get("model") and str(row["model"]) != str(h.get("compound") or ""):
        return False
    doc = row.get("p34") if isinstance(row.get("p34"), dict) else {}
    if not isinstance(doc.get("servable"), list) or doc["servable"] or not doc.get("instant"):
        return False
    errors = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    failures = doc.get("failures") if isinstance(doc.get("failures"), dict) else {}
    held = str(h.get("model") or "")
    if not (str(errors.get(held) or "") == NOT_RUN or str(failures.get(held) or "") in p34.MODEL_DATA_FAILURES):
        return False
    for name, st in (doc.get("states") or {}).items():
        if st == "ready":
            continue
        if st in ("failed", "skipped") and (str(errors.get(name) or "") in (NOT_RUN, *p34.KEEP_ONLY_ERRORS)
                                            or str(failures.get(name) or "") in p34.MODEL_DATA_FAILURES):
            continue
        return False
    return True


def _fit_hold(f: dict) -> dict | None:
    req = f.get("request")
    if req is None and f.get("id"):
        r = db.q1("SELECT CASE WHEN json_valid(request) THEN json_extract(request, '$.step_hold') END h, "
                  "CASE WHEN json_valid(request) THEN json_extract(request, '$.max_updates') END mu FROM fits "
                  "WHERE id=?", (f["id"],))
        h = db.jload((r or {}).get("h"), None) if isinstance((r or {}).get("h"), str) else None
        mu = (r or {}).get("mu")
    else:
        doc = db.jload(req, {}) if isinstance(req, str) else (req or {})
        h, mu = (doc or {}).get("step_hold"), (doc or {}).get("max_updates")
    if not isinstance(h, dict) or h.get("sent") is False or not h.get("cap"):
        return None
    if mu is not None and _int(mu) < _int(h["cap"]):
        return None
    return h


def fit_held_words(f: dict, upd: int) -> str | None:
    try:
        h = _fit_hold(f)
        return WORDS["slow_fit_held" if slow(h) else "fit_held"].format(n=upd, model=h.get("model") or "?") \
            if h else None
    except Exception:
        return None


def capped_too_slow(f: dict | None) -> bool:
    try:
        from . import p34
        if not f or f.get("engine") != "p34":
            return False
        e = p34._end(f)
        return e.get("final_reason") == "max_updates" and bool(e.get("hold_cap")) and e.get("hold_code") == TOO_SLOW
    except Exception:
        return False



def on_fit(b: dict, f: dict) -> None:
    try:
        _on_fit(b, f)
    except Exception as e:
        _error(b, f"recording how P34's steps of fit {f.get('id')} ended", e)


def on_cancelled(b: dict, f: dict) -> None:
    """orchestrator.cancel_expired_fit: a fit cancelled at its menu's expiry never reaches on_fit_terminal — how its steps ended (mostly cut: never counted) and the milestone are recorded here."""
    try:
        from . import p34
        if f.get("engine") != "p34":
            return
        doc = p34.mark_steps(f)
        if doc:
            _on_fit(b, {**f, "step_ends": doc})
    except Exception as e:
        _error(b, f"recording how P34's steps of the cancelled fit {f.get('id')} ended", e)


def _on_fit(b: dict, f: dict, now: float | None = None) -> None:
    from . import p34
    doc = p34.step_doc(f.get("step_ends"))
    if not doc or not _steps(doc):
        return
    now = now or time.time()
    bid = b["id"]
    fp = doc.get("fp")
    said = robot_text(db.business(bid) or b)
    ctx = _fit_context(f) if any(x.get("end") != "answered" for x in _steps(doc)) else {"id": None, "models": {}}
    doc = _cached_refusals(doc, ctx["models"])
    _milestone_record(bid, f, doc, now)
    counted, noted, refused, answered = [], [], [], False
    seen_before: list[str] = []
    fresh = False
    cx = ctx["id"]
    cut = _timed_cut(doc)
    with db._write_lock:
        meta = _meta(db.business(bid) or b)
        refs = {str(k): dict(v) for k, v in (meta.get("step_refusals") or {}).items() if isinstance(v, dict)}
        before = json.dumps(refs, sort_keys=True, default=str)
        for x in _steps(doc):
            name, end = _name(x), x.get("end")
            if end == "answered":
                answered = refs.pop(name, None) is not None or answered
            elif end == "refused" and fp:
                refused.append(name)
                e = refs.get(name)
                if e and e.get("fp") == fp:
                    menu_new = not (f.get("menu_id") and e.get("menu") == f.get("menu_id"))
                    seen = bool(x.get("cached") and cx and cx in (e.get("ctxs") or []))
                    if seen:
                        seen_before.append(name)
                    if menu_new and not seen:
                        e["n"] = _int(e.get("n")) + 1
                        counted.append(name)
                    if menu_new:
                        noted.append(name)
                        fresh = fresh or not x.get("cached")
                    e.update(code=x.get("code") or e.get("code"), last_at=now, step=x.get("step"),
                             compound=f.get("model"), menu=f.get("menu_id") or e.get("menu"),
                             fits=(list(e.get("fits") or []) + [f.get("id")])[-FITS_KEPT:])
                else:
                    e = {"code": x.get("code"), "fp": fp, "n": 1, "menu": f.get("menu_id"), "fits": [f.get("id")],
                         "first_at": now, "last_at": now, "step": x.get("step"), "compound": f.get("model")}
                    counted.append(name)
                    noted.append(name)
                    fresh = fresh or not x.get("cached")
                if cx:
                    e["ctxs"] = list(dict.fromkeys([*(e.get("ctxs") or []), cx]))[-CTXS_KEPT:]
                refs[name] = e
        if json.dumps(refs, sort_keys=True, default=str) != before:
            db.merge_meta(bid, step_refusals=refs)
        _count_cut(bid, meta, f, doc, cut, now)
    if cut and fp:
        _hold_after_cut(db.business(bid) or b, f, _name(cut), doc, now, models=ctx["models"])
    from . import investigation
    if answered:
        investigation.on_step(db.business(bid) or b, answered=True)
    if (_steps(doc)[-1] or {}).get("end") == "answered":
        investigation.on_history(db.business(bid) or b, answered=True)
    if noted:
        investigation.on_step(db.business(bid) or b, answered=False, verdict_at=None if fresh else _built_at(cx))
    for name in dict.fromkeys(refused):
        _trigger(db.business(bid) or b, f, name, now)
        if name not in seen_before:
            _hold_after_refusal(db.business(bid) or b, f, name, doc, now, models=ctx["models"])
    for name in dict.fromkeys(_name(x) for x in _steps(doc) if x.get("end") != "answered"):
        if name not in refused:
            _trigger(db.business(bid) or b, f, name, now, retry=True)
    cur = db.business(bid) or b
    if robot_text(cur) != said:
        from . import attempts
        attempts.write_files(cur)


def _timed_cut(doc: dict) -> dict | None:
    steps = sorted(_steps(doc), key=lambda x: _int(x.get("step")))
    for i, x in enumerate(steps):
        if x.get("end") == "answered":
            continue
        if x.get("end") == "cut" and x.get("stop") in MENU_TIME_STOPS and _int(x.get("step")) >= 1 \
                and not any(y.get("end") == "answered" for y in steps[i + 1:]):
            return x
        return None
    return None


def _count_cut(bid: str, meta: dict, f: dict, doc: dict, cut: dict | None, now: float) -> None:
    fp = doc.get("fp")
    cuts = {str(k): dict(v) for k, v in (meta.get("step_cuts") or {}).items() if isinstance(v, dict)}
    before = json.dumps(cuts, sort_keys=True, default=str)
    for x in _steps(doc):
        if x.get("end") in ("answered", "refused"):
            cuts.pop(_name(x), None)
    if cut and fp:
        name, stop = _name(cut), str(cut.get("stop"))
        e = cuts.get(name)
        if e and e.get("fp") == fp:
            if not (f.get("menu_id") and e.get("menu") == f.get("menu_id")):
                e["n"] = _int(e.get("n")) + 1
                by = dict(e.get("by") or {})
                e["by"] = {**by, stop: _int(by.get(stop)) + 1}
            e.update(last_at=now, step=cut.get("step"), compound=f.get("model"), menu=f.get("menu_id") or e.get("menu"),
                     fits=(list(e.get("fits") or []) + [f.get("id")])[-FITS_KEPT:])
        else:
            e = {"fp": fp, "n": 1, "menu": f.get("menu_id"), "fits": [f.get("id")], "first_at": now, "last_at": now,
                 "step": cut.get("step"), "compound": f.get("model"), "by": {stop: 1}}
        cuts[name] = e
    if json.dumps(cuts, sort_keys=True, default=str) != before:
        db.merge_meta(bid, step_cuts=cuts)


def _selected(f: dict) -> int:
    from . import attempts
    return int((attempts._selection(f.get("id")) or {}).get("n_selected") or 0)


def _entry(bid: str, name: str) -> dict | None:
    e = (_meta(db.business(bid)).get("step_refusals") or {}).get(name)
    return dict(e) if isinstance(e, dict) else None


def _save_trig(bid: str, name: str, fp: Any, trig: dict) -> None:
    with db._write_lock:
        refs = dict(_meta(db.business(bid)).get("step_refusals") or {})
        e = refs.get(name)
        if isinstance(e, dict) and e.get("fp") == fp:
            refs[name] = {**e, "trig": trig}
            db.merge_meta(bid, step_refusals=refs)


def _why(f: dict, name: str, e: dict, sel: int) -> str:
    from . import menus
    why = WORDS["trigger"].format(model=name, n=_int(e.get("n")), words=_words(e.get("code")))
    if sel:
        why += WORDS["trigger_sel"].format(k=sel, s="" if sel == 1 else "s")
        m = menus.get(f["menu_id"]) if f.get("menu_id") else None
        if m and m.get("seq"):
            why += WORDS["trigger_menu"].format(seq=m["seq"])
    return why


def _trigger(b: dict, f: dict, name: str, now: float, *, retry: bool = False) -> None:
    from . import investigation, labels, menus
    bid = b["id"]
    e = _entry(bid, name)
    if not e:
        return
    trig = e.get("trig") if isinstance(e.get("trig"), dict) else None
    if retry and (trig is None or trig.get("inv")):
        return
    fresh = trig is None
    if fresh:
        if _int(e.get("n")) < (STEP_STREAK if menus.operating(b) else FIRST_MENU_STEP_STREAK):
            return
        trig = {"at": now, "review": False, "tries": 0, "inv": None, "pending": True}
    elif trig.get("inv") or now - float(trig.get("at") or now) > TRIGGER_RETRY_S:
        return
    sel = _selected(f)
    if not sel:
        if fresh:
            _save_trig(bid, name, e.get("fp"), trig)
        return
    why = _why(f, name, e, sel)
    if trig.get("pending"):
        reviewing = bool(labels.review_refused(b, why))
        trig = {"at": now, "review": reviewing, "tries": 0, "inv": None}
        _save_trig(bid, name, e.get("fp"), trig)
        events.emit("supervisor", f"{why} — " + ("a senior review of the outcomes first, then the investigation"
                                                  if reviewing else "the investigation of why"), business_id=bid)
        if reviewing:
            return
    from . import business_repair
    if business_repair.enabled() and business_repair.full_answer(bid, f.get("menu_id")) is False:
        trig["inv"] = ("thin" if e.get("code") == p34.TOO_SMALL or business_repair.thin(bid, f.get("menu_id")) else
                       business_repair.request(bid, business_repair.REPAIR, "refused"))
        _save_trig(bid, name, e.get("fp"), trig)
        return
    started = investigation.start(db.business(bid) or b, why, hold=False, kind="step")
    trig = {**trig, "tries": _int(trig.get("tries")) + 1}
    if started:
        trig["inv"] = (investigation.latest(bid) or {}).get("id")
    _save_trig(bid, name, e.get("fp"), trig)


def _hold_after_refusal(b: dict, f: dict, name: str, doc: dict, now: float, *, models: dict | None = None) -> None:
    _place_hold(b, f, name, doc, now, models=models, slow_step=False)


def _hold_after_cut(b: dict, f: dict, name: str, doc: dict, now: float, *, models: dict | None = None) -> None:
    _place_hold(b, f, name, doc, now, models=models, slow_step=True)


def _continues(last: dict, name: str, slow_step: bool, e: dict) -> bool:
    if last.get("model") != name or slow(last) != slow_step or last.get("why") not in RELIFTS:
        return False
    if last.get("fp") and last["fp"] != e.get("fp"):
        return False
    try:
        return float(e.get("first_at") or 0) <= float(last.get("at") or 0)
    except (TypeError, ValueError):
        return False


def _place_hold(b: dict, f: dict, name: str, doc: dict, now: float, *, models: dict | None, slow_step: bool) -> None:
    from . import menus, p34, p34_context
    bid = b["id"]
    if not hold_on() or not menus.operating(b) or b.get("status") in ("paused", "archived"):
        return
    if f.get("engine") != "p34" or f.get("api") not in p34.PROGRESSIVE:
        return
    steps = _steps(doc)
    me = next((x for x in steps if _name(x) == name and (x.get("end") == "cut" and x.get("stop") in MENU_TIME_STOPS
                                                          if slow_step else x.get("end") == "refused")), None)
    k = _int((me or {}).get("step"))
    if k < 2:
        return
    if not all(x.get("end") == "answered" for x in steps if _int(x.get("step")) < k):
        return
    if any(x.get("end") == "answered" for x in steps if _int(x.get("step")) > k):
        return
    if _scores_before(models or {}, steps, k, name) is False:
        return
    hist = fit_history(f) or {}
    before = ", ".join(_name(x) for x in steps if _int(x.get("step")) < k)
    with db._write_lock:
        meta = _meta(db.business(bid) or b)
        e = (meta.get("step_cuts" if slow_step else "step_refusals") or {}).get(name)
        if not isinstance(e, dict) or _int(e.get("n")) < (CUT_STREAK if slow_step else STEP_STREAK) \
                or e.get("fp") != doc.get("fp"):
            return
        if isinstance(meta.get("step_hold"), dict):
            return
        menus_n, labeled = p34_context._sent_now(b)
        code = TOO_SLOW if slow_step else e.get("code")
        hold = {"model": name, "step": k, "cap": k - 1, "compound": f.get("model"), "code": code,
                "fp": e.get("fp"), "facts": hist.get("facts"), "labelling": hist.get("labelling"),
                "n": _int(e.get("n")), "since": now, "base": {"menus": menus_n, "labeled": labeled},
                "words": WORDS["slow_words"] if slow_step else _words(code), "before": before}
        if slow_step:
            hold["stops"] = dict(e.get("by") or {})
        last = meta.get("step_hold_last") if isinstance(meta.get("step_hold_last"), dict) else {}
        again = _continues(last, name, slow_step, e)
        db.merge_meta(bid, step_hold=hold)
    if slow_step:
        said = WORDS["slow_event"].format(model=name, n=hold["n"], cap=k - 1)
        if again:
            events.emit("supervisor", WORDS["slow_rehold_event"].format(model=name), business_id=bid)
        else:
            db.notify(bid, "info", WORDS["slow_notice"].format(name=b.get("name") or bid, model=name, n=hold["n"],
                                                               stops=_stops(hold["stops"]), cap=k - 1))
            events.emit("supervisor", said, business_id=bid)
    else:
        said = WORDS["hold_event"].format(model=name, n=hold["n"], cap=k - 1)
        if again:
            events.emit("supervisor", WORDS["rehold_event"].format(model=name), business_id=bid)
        else:
            db.notify(bid, "info", WORDS["hold_notice"].format(name=b.get("name") or bid, model=name, n=hold["n"],
                                                               words=hold["words"], before=before, lifts=_lifts(hold)))
            events.emit("supervisor", said, business_id=bid)
    _journal(bid, name, "off", "held", said, {"code": hold["code"], "n": hold["n"], "cap": k - 1})
    events.state(bid, "menus")


def _journal(bid: str, name: str, frm: str, to: str, why: str, refs: dict | None = None) -> None:
    try:
        from . import statelog
        statelog.record("step_hold", f"{bid}/{name}", frm, to, business_id=bid, why=why, refs=refs)
    except Exception:
        pass



def prepare(b: dict, model: str | None, mock: bool = False, *, hold: bool = True) -> dict:
    out: dict = {"history": None, "hold": None}
    if mock or not b.get("id"):
        return out
    try:
        b = db.business(b["id"]) or b
        out["history"] = history(b)
        if hold:
            out["hold"] = _hold_for(b, model, out["history"])
    except Exception as e:
        _error(b, "reading P34's deeper step hold", e)
    return out


def hold_for(b: dict, model: str | None, hist: dict | None, *, context_id: str | None = None) -> dict | None:
    if not b.get("id"):
        return None
    try:
        b = db.business(b["id"]) or b
        ctx = context_history(context_id) if context_id else None
        return _hold_for(b, model, ctx or hist, on_context=bool(ctx))
    except Exception as e:
        _error(b, "reading P34's deeper step hold", e)
        return None


def _stale(h: dict, hist: dict | None) -> str | None:
    """Why hold `h` is for another history than `hist` (a lift_why key: labelling, facts), else None."""
    if not hist:
        return None
    return ("labelling" if hist.get("labelling") != h.get("labelling") else
            "facts" if hist.get("facts") != h.get("facts") else None)


def _grew(b: dict, h: dict) -> bool:
    from . import p34_context
    return p34_context.grew(b, h.get("base") if isinstance(h.get("base"), dict) else {})


def _hold_for(b: dict, model: str | None, hist: dict | None, now: float | None = None, *,
              on_context: bool = False) -> dict | None:
    from . import menus
    h = _meta(b).get("step_hold")
    if not isinstance(h, dict) or not hold_on() or not menus.operating(b):
        return None
    if str(h.get("compound") or "") != str(model or ""):
        return None
    if not hist:
        return None
    now = now or time.time()
    held_s = now - float(h.get("since") or now)
    why = (_stale(h, hist) or
           ("growth" if not on_context and not slow(h) and h.get("code") not in NO_GROWTH_LIFT and _grew(b, h)
            else None) or
           ("day" if slow(h) and held_s >= CUT_RETRY_S else None) or
           ("week" if held_s >= HOLD_RETRY_S else None))
    if why:
        lift(b, why, AUTO)
        return None
    if _context_scores_nothing(b, h):
        lift(b, "no_servable", AUTO)
        return None
    return {k: h.get(k) for k in ("model", "step", "cap", "since", "code")}


def lift(b: dict, why: str, by: str) -> dict | None:
    bid = b["id"]
    now = time.time()
    with db._write_lock:
        meta = _meta(db.business(bid) or b)
        h = meta.get("step_hold")
        if not isinstance(h, dict):
            return None
        upd: dict = {"step_hold": None, "step_hold_last": {"model": h.get("model"), "at": now, "why": why, "by": by,
                                                           "code": h.get("code"), "fp": h.get("fp")}}
        for key in ("step_refusals", "step_cuts"):
            refs = meta.get(key) if isinstance(meta.get(key), dict) else {}
            if why == "member" and isinstance(refs.get(h.get("model")), dict):
                upd[key] = {**refs, h["model"]: {**refs[h["model"]], "n": 0,
                                                 **({"by": {}} if key == "step_cuts" else {})}}
        db.merge_meta(bid, **upd)
    said = WORDS["lift_why"].get(why, why)
    if why != "member" and why not in QUIET_LIFTS:
        db.notify(bid, "info", WORDS["auto_lift_notice"].format(name=b.get("name") or bid, model=h.get("model"),
                                                                 why=said))
    events.emit("user" if why == "member" else "supervisor",
                WORDS["lift_event"].format(model=h.get("model"), why=WORDS["lift_why"]["member_robot"]
                                           if why == "member" else said), business_id=bid)
    _journal(bid, str(h.get("model")), "held", "off", said)
    events.state(bid, "menus")
    return h



def _milestone_record(bid: str, f: dict, doc: dict, now: float) -> None:
    steps = _steps(doc)
    if len(steps) < 2:
        return
    deep = max(steps, key=lambda x: _int(x.get("step")))
    name, end, fp = _name(deep), str(deep.get("end") or "cut"), doc.get("fp")
    if end == "refused" and deep.get("cached"):
        end = "refused_build"
    elif end == "cut" and any(x.get("end") in ("failed", "refused") for x in steps
                              if _int(x.get("step")) < _int(deep.get("step"))) and _never_started(f, deep):
        end = "not_reached"
    timed = end == "cut" and deep.get("stop") in MENU_TIME_STOPS
    with db._write_lock:
        d = dict(_meta(db.business(bid)).get("deep_step") or {})
        done = dict(d.get("completed_by") or {})
        if d.get("model") and d.get("ever_completed_at") and d["model"] not in done:
            done[d["model"]] = d["ever_completed_at"]
        if d.get("model") != name or d.get("compound") != f.get("model"):
            d = {"model": name, "compound": f.get("model"), "first_at": now, "ends_all": {},
                 "ever_completed_at": done.get(name), "ever_fit": None, "fp": None, "since": now, "ends": {},
                 "completed_at": None, "timed_all": 0, "timed": 0}
        d["completed_by"] = done
        if fp and fp != d.get("fp"):
            d.update(fp=fp, since=now, ends={}, completed_at=None, timed=0)
        for k in ("ends_all", "ends"):
            d[k] = {**(d.get(k) or {}), end: _int((d.get(k) or {}).get(end)) + 1}
        if timed:
            d.update(timed_all=_int(d.get("timed_all")) + 1, timed=_int(d.get("timed")) + 1)
        if end in ("refused", "refused_build"):
            d["code"] = deep.get("code") or d.get("code")
        if end == "answered":
            d.update(completed_at=now, ever_completed_at=now, ever_fit=f.get("id"), completed_by={**done, name: now})
        d["last"] = {"end": end, "code": deep.get("code"), "fit": f.get("id"), "at": now}
        db.merge_meta(bid, deep_step=d)


def _never_started(f: dict, deep: dict) -> bool:
    from . import p34
    k = _int(deep.get("step"))
    for i, s in enumerate(p34._end(f).get("steps") or []):
        if (_int(s.get("step")) or i + 1) == k:
            return str(s.get("state") or "") == "skipped" and not s.get("error_code") and not s.get("refused")
    return False


def _parts(ends: dict, code: Any, timed: Any = 0) -> str:
    out = []
    for end in ENDS_ORDER:
        k = _int((ends or {}).get(end))
        if not k:
            continue
        j = min(_int(timed), k) if end == "cut" else 0
        out.append(WORDS["parts"]["cut_time" if j >= k else "cut_some"].format(k=k, j=j) if j else
                   WORDS["parts"][end].format(k=k, words=_words(code)))
    return ", ".join(out)


def _milestone_text(b: dict) -> str | None:
    """The milestone's sentence (no hold tail), or None: the deeper step completed on the current history, or no fit of two steps or more yet."""
    d = _meta(b).get("deep_step")
    if not isinstance(d, dict) or not d.get("model") or d.get("completed_at"):
        return None
    if not d.get("ever_completed_at"):
        ends = d.get("ends_all") or {}
        n = sum(_int(v) for v in ends.values())
        if not n:
            return None
        text = WORDS["since_first"].format(model=d["model"], n=n, first=_utc(d.get("first_at")),
                                           parts=_parts(ends, d.get("code"), d.get("timed_all")))
        return text + (WORDS["operating_without"] if _record_saw_the_start(b, d) else "")
    ends = d.get("ends") or {}
    n = sum(_int(v) for v in ends.values())
    if not n:
        return None
    return WORDS["not_now"].format(model=d["model"], since=_utc(d.get("since")), n=n,
                                   parts=_parts(ends, d.get("code"), d.get("timed")),
                                   last=_utc(d.get("ever_completed_at")))


def _record_saw_the_start(b: dict, d: dict) -> bool:
    from . import menus, workflow
    if not menus.operating(b):
        return False
    since = workflow.operating_since(b)
    try:
        return bool(since is not None and d.get("first_at") and float(d["first_at"]) < float(since))
    except (TypeError, ValueError):
        return False


def milestone(b: dict) -> dict | None:
    """The business page's line (workflow.lanes `deep`): {label, state attention|info, tip} — None when the deeper analysis completed on the current history, or no fit of two steps or more yet."""
    try:
        text = _milestone_text(b)
        if not text:
            return None
        from . import menus
        h = _meta(b).get("step_hold")
        held = isinstance(h, dict)
        return {"label": text + (WORDS["slow_held_tail" if slow(h) else "held_tail"] if held else ""),
                "state": "attention" if held or menus.operating(b) else "info", "tip": WORDS["tip"]}
    except Exception as e:
        _error(b, "reading P34's deeper analysis milestone", e)
        return None



def _lifts(h: dict) -> str:
    from . import p34
    code = h.get("code")
    if slow(h):
        return _LIFTS
    return WORDS["lifts"]["larger" if code == p34.TOO_LARGE else "same" if code in NO_GROWTH_LIFT else "growth"]


def _card(h: dict) -> str:
    from . import p34
    kw = {"model": h.get("model"), "n": _int(h.get("n")), "words": h.get("words") or _words(h.get("code")),
          "since": _utc(h.get("since")), "cap": _int(h.get("cap")), "before": h.get("before") or "the steps before it"}
    if slow(h):
        return WORDS["slow_card"].format(**{k: v for k, v in kw.items() if k != "words"}, stops=_stops(h.get("stops")),
                                         lifts=_lifts(h))
    if h.get("code") == p34.TOO_LARGE:
        return WORDS["card_too_large"].format(**kw)
    return WORDS["card"].format(**kw, lifts=_lifts(h))


def view(b: dict) -> dict | None:
    """calc_budget.view's `hold`: {text, lift: {label, tip} | None, last} — the hold and the member's button, or the last lift (LAST_LIFT_SHOWN_S); None when there is nothing to say."""
    try:
        meta = _meta(b)
        h = meta.get("step_hold") if isinstance(meta.get("step_hold"), dict) else None
        last = meta.get("step_hold_last") if isinstance(meta.get("step_hold_last"), dict) else None
        out: dict = {"text": None, "lift": None, "last": None}
        if h:
            out["text"] = _card(h)
            out["lift"] = {"label": WORDS["lift_label"].format(model=h.get("model")),
                           "tip": WORDS["slow_lift_tip"].format(n=CUT_STREAK) if slow(h) else
                           WORDS["lift_tip"].format(n=STEP_STREAK)}
        elif last and time.time() - float(last.get("at") or 0) <= LAST_LIFT_SHOWN_S:
            out["last"] = WORDS["last_lift"].format(model=last.get("model"), at=_utc(last.get("at")),
                                                    why=WORDS["lift_why"].get(last.get("why"), last.get("why")))
        return out if out["text"] or out["last"] else None
    except Exception as e:
        _error(b, "reading P34's deeper step hold", e)
        return None


def robot_text(b: dict) -> str | None:
    try:
        parts = []
        text = _milestone_text(b)
        if text:
            parts.append(text)
        h = _meta(b).get("step_hold")
        if slow(h):
            parts.append(WORDS["slow_robot"].format(model=h.get("model"), n=_int(h.get("n")),
                                                    stops=_stops(h.get("stops")), cap=_int(h.get("cap")),
                                                    lifts=_lifts(h)))
        elif isinstance(h, dict):
            parts.append(WORDS["robot_hold"].format(model=h.get("model"), n=_int(h.get("n")),
                                                    words=h.get("words") or _words(h.get("code")),
                                                    cap=_int(h.get("cap")), lifts=_lifts(h)))
        return " ".join(parts) or None
    except Exception as e:
        _error(b, "reading P34's deeper analysis for the robot", e)
        return None


def streak_n(b: dict, f: dict) -> tuple[str, int] | None:
    for x in _steps(_doc_of(f)):
        if x.get("end") == "refused":
            e = _entry(b["id"], _name(x)) if b.get("id") else None
            if e:
                return _name(x), _int(e.get("n"))
    return None


def cut_streak_n(b: dict, f: dict) -> tuple[str, int] | None:
    x = _timed_cut(_doc_of(f) or {})
    if not x or not b.get("id"):
        return None
    e = (_meta(db.business(b["id"])).get("step_cuts") or {}).get(_name(x))
    return (_name(x), _int(e.get("n"))) if isinstance(e, dict) else None


def evidence_lines(b: dict) -> list[str]:
    try:
        from . import menus
        meta = _meta(b)
        out = []
        text = robot_text(b)
        if text:
            out.append(f"- {text}")
        for name, e in sorted((meta.get("step_refusals") or {}).items()):
            if not isinstance(e, dict) or not _int(e.get("n")):
                continue
            m = menus.get(e["menu"]) if e.get("menu") else None
            n = _int(e.get("n"))
            out.append(WORDS["evidence_streak"].format(model=name, n=n, s="" if n == 1 else "s",
                                                       code=e.get("code") or "?",
                                                       menu=f", last on menu #{m['seq']}" if m else ""))
        for name, e in sorted((meta.get("step_cuts") or {}).items()):
            if not isinstance(e, dict) or not _int(e.get("n")):
                continue
            m = menus.get(e["menu"]) if e.get("menu") else None
            n = _int(e.get("n"))
            out.append(WORDS["evidence_cuts"].format(model=name, n=n, s="" if n == 1 else "s",
                                                     stops=_stops(e.get("by")),
                                                     menu=f", last on menu #{m['seq']}" if m else ""))
        return ["", WORDS["evidence_head"], *out] if out else []
    except Exception as e:
        _error(b, "writing P34's deeper analysis into the evidence", e)
        return []



def review(b: dict, now: float, apply: bool) -> list[dict]:
    from . import menus
    h = _meta(b).get("step_hold")
    if not isinstance(h, dict):
        return []
    since = _utc(h.get("since"))
    idle = "off" if not hold_on() else "setup" if not menus.operating(b) else None
    if idle:
        done = bool(apply and lift(b, "review", AUTO))
        return [{"check": "deep_step_hold_idle", "problem": WORDS["idle_problem"],
                 "evidence": WORDS["idle_evidence"].format(model=h.get("model"), since=since,
                                                           why=WORDS["idle_why"][idle]),
                 "fix": WORDS["stale_fix"], "applied": done}]
    hist = history(b)
    why = _stale(h, hist)
    if why:
        from . import p34_context
        if _stale(h, context_history((p34_context.current(b["id"]) or {}).get("id")) or hist) is not None:
            done = bool(apply and lift(b, "review", AUTO))
            return [{"check": "deep_step_hold_stale", "problem": WORDS["stale_problem"],
                     "evidence": WORDS["stale_evidence"].format(model=h.get("model"), since=since,
                                                                why=WORDS["lift_why"][why]),
                     "fix": WORDS["stale_fix"], "applied": done}]
    if slow(h) and now - float(h.get("since") or now) >= CUT_RETRY_S + OVERDUE_GRACE_S:
        done = bool(apply and lift(b, "day", AUTO))
        return [{"check": "deep_step_hold_overdue", "problem": WORDS["overdue_problem"],
                 "evidence": WORDS["overdue_evidence"].format(
                     model=h.get("model"), since=since, compound=h.get("compound") or "?",
                     due=_utc(float(h.get("since") or now) + CUT_RETRY_S)),
                 "fix": WORDS["stale_fix"], "applied": done}]
    return []



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/deep-step")
def get_deep_step(bid: str):
    b = _biz(bid)
    return {"hold": view(b), "milestone": milestone(b)}


@router.post("/api/businesses/{bid}/deep-step/lift")
def post_lift(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    who = caller.label(request)
    if not caller.is_member(who):
        raise HTTPException(403, WORDS["lift_agent"])
    h = lift(b, "member", who)
    if not h:
        raise HTTPException(409, WORDS["lift_none"])
    from . import calc_budget
    return {"ok": True, "said": WORDS["lift_said"].format(model=h.get("model")),
            **calc_budget.view(db.business(bid) or b)}
