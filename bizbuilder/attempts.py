from __future__ import annotations

import collections
import functools
import hashlib
import math
import pathlib
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events, p34, predictions, prompts
from . import workflow_schema

router = APIRouter()

CONTEXT_FILE = "FIT_ATTEMPTS.md"
LINE_MAX = 240
FEEDBACK_CHARS = 1500
DIAGNOSIS_CHARS = 600
SELECTION_ROWS = 5000
SELECTION_CACHE = 32
MODELS_TTL_S, MODELS_EMPTY_TTL_S = 600, 60
_FIT_COLS = ("id, business_id, engine, model, status, phase, submitted_at, updated_at, changed_at, progress, ended, "
             "step_ends, "
             "error_code, feedback, diagnosis, menu_id, attempt_id, canceled_by, result IS NOT NULL AS p34_reported, "
             "run_id, attempt, handled_at, api, stopped, updates, observing, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.task_id') END p34_task, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.request_id') END p34_request, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.model_version') END p34_model, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.sent') END p34_sent, "
             "CASE WHEN json_valid(request) THEN json_object("
             "'description_sig', json_extract(request, '$.description_sig'), "
             "'description_same', json_extract(request, '$.description_same'), "
             "'accepted_same', json_extract(request, '$.accepted_same'), "
             "'schema_same', json_extract(request, '$.schema_same'), "
             "'description_by', json_extract(request, '$.description_by'), "
             "'orchestration_mode', json_extract(request, '$.orchestration_mode')) END p34_desc, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.context') END p34_context, "
             "CASE WHEN json_valid(result) THEN json_extract(result, '$.labeled_rows') END p34_labeled, "
             "CASE WHEN json_valid(result) THEN json_extract(result, '$.unlabeled_rows') END p34_unlabeled, "
             "CASE WHEN json_valid(request) THEN json_extract(request, '$.parse_report.plausibility') END "
             "p34_plaus_sent, "
             "CASE WHEN json_valid(result) THEN json_extract(result, '$.plausibility') END p34_plaus_result")
_MISSING: Any = object()

OUTCOME_WORDS = {"selected": "selected", "no_selection": "nothing selected", "failed": "failed",
                 "time": "time limit reached before P34 finished",
                 "budget": "calculation budget reached before P34 finished",
                 "unfinished": "P34 could not finish its analysis",
                 "waited": "P34 answered without the models it was still building",
                 "validate_rejected": "rejected by /validate", "menu_rejected": "menu stepped back",
                 "history_refused": "held by the app's check of the outcomes",
                 "cancelled": "cancelled", "superseded": "replaced", "recorded": "recorded"}


def register_agent_commands() -> None:
    pass


def rules() -> tuple[float, int]:
    from . import cleanup
    return float(cleanup.setting("fit_attempt_days")), int(cleanup.setting("fit_attempts_max"))


def _dec(a: dict | None) -> dict | None:
    if not a:
        return None
    a = dict(a)
    p = a.get("params")
    p = db.jload(p, {}) if p is None or isinstance(p, str) else p
    a["params"] = p if isinstance(p, dict) else {}
    return a


def get(aid: str | None) -> dict | None:
    return _dec(db.q1("SELECT * FROM fit_attempts WHERE id=?", (aid,))) if aid else None


def _fit(fid: str | None) -> dict | None:
    return db.q1(f"SELECT {_FIT_COLS} FROM fits WHERE id=?", (fid,)) if fid else None


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _params(params: Any, f: dict | None) -> dict:
    """{engine, model, confidence_correction, mock[, window][, label_policy][, label_blank][, risk][, risk_scores]} — one name everywhere; filled from the fits row."""
    p = params if isinstance(params, dict) else {}
    eng = (f or {}).get("engine") or p.get("engine") or "p34"
    out = {"engine": "local" if eng == "local" else "p34", "model": p.get("model") or (f or {}).get("model") or None,
           "confidence_correction": _num(p.get("confidence_correction")),
           "mock": bool(p.get("mock")) or eng == "p34-mock"}
    win = p34.norm_window(p.get("window"))
    if win:
        out["window"] = win
    if p34.norm_policy(p.get("label_policy")) != "all":
        out["label_policy"] = p34.norm_policy(p.get("label_policy"))
    if p34.norm_blank(p.get("label_blank")):
        out["label_blank"] = p34.norm_blank(p.get("label_blank"))
    if p.get("risk"):
        from . import risk_cut
        risk = risk_cut.norm(p["risk"])
        if risk:
            out["risk"] = risk
            if p.get("risk_scores") in ("missing", "unreadable"):
                out["risk_scores"] = p["risk_scores"]
    return out


def _signed(x: float) -> str:
    return "0" if x == 0 else f"{x:+g}"


def params_label(p: dict | None) -> str:
    p = p or {}
    if p.get("engine") == "local":
        parts = ["local model"]
    else:
        model = p.get("model")
        parts = [model if model and model != "default" else "P34 default model"]
    cc = _num(p.get("confidence_correction"))
    if cc is not None:
        parts.append(f"selectivity {_signed(cc)}")
    if p.get("mock"):
        parts.append("mock")
    win = p34.norm_window(p.get("window"))
    if win:
        from .fit_window import short
        parts.append(short(win))
    if p34.norm_policy(p.get("label_policy")) != "all":
        from .label_policy import PARAMS_WORDS
        parts.append(PARAMS_WORDS[p34.norm_policy(p.get("label_policy"))])
    if p34.norm_blank(p.get("label_blank")):
        from .label_policy import blank_params_words
        parts.append(blank_params_words(p34.norm_blank(p.get("label_blank"))))
    parts += risk_parts(p)
    return " · ".join(parts)


def risk_parts(p: dict | None) -> list[str]:
    """An attempt's label parts for the risk setting it was sent with (risk_cut.words; the fail-closed words when its score table was missing or unreadable) — [] without one."""
    if not (p or {}).get("risk"):
        return []
    from . import risk_cut
    said = risk_cut.words(p["risk"])
    out = [said] if said else []
    if said and p.get("risk_scores") in ("missing", "unreadable"):
        out.append(risk_cut.WORDS["closed"])
    return out


def _status(a: dict, f: dict | None) -> str:
    """Derived from the fit when there is one: it can never disagree with the fit."""
    if f:
        if f["status"] in p34.LIVE:
            return "live"
        if f["status"] in ("done", "failed"):
            return f["status"]
    return a.get("status") or "recorded"


def _outcome(f: dict, sel: dict | None) -> str:
    if f["status"] == "done":
        if sel and sel["n_selected"]:
            return "selected"
        if f.get("engine") == "p34":
            from . import fit_outcomes
            cut = fit_outcomes.cutoff(f, p34._end(f))
            if cut in ("time", "budget"):
                return cut
        ended = p34.ended_by(f)
        return ended if ended in ("unfinished", p34.WAITED) else "no_selection"
    return "cancelled" if f.get("error_code") == "fit_canceled" else "failed"


CANCEL_WORDS = {"member": "cancelled by you", "expiry": "cancelled at the menu's expiry",
                "archive": "cancelled when the business was archived",
                "p34": "cancelled on P34's side", "app": "cancelled by the app or by you",
                "time": "cancelled when its time budget ran out", "keep": "cancelled 10 minutes past the expiry",
                "budget": "cancelled at its calculation budget", "use_by": "cancelled at the menu's use-by",
                "review": "cancelled by the state review",
                "kept_cap": "cancelled after running on too long past its menu",
                "warmup": "ended at its warm-up's cap (P34 keeps building the cache)"}
CANCEL_WORDS_ROBOT = {**CANCEL_WORDS, "member": "cancelled by the member", "app": "cancelled by the app or the member"}


def cancel_words(f: dict | None, *, robot: bool = False) -> str:
    if not f or f.get("error_code") != "fit_canceled":
        return ""
    words = CANCEL_WORDS_ROBOT if robot else CANCEL_WORDS
    by = f.get("canceled_by") or ""
    if by in ("member", "expiry", "archive", "time", "keep", "budget", "use_by", "review", "kept_cap", "warmup"):
        return words[by]
    reported = f["p34_reported"] if "p34_reported" in f else (f.get("result") is not None if "result" in f else True)
    return words["p34" if reported else "app"]



_sel_cache: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
_sel_lock = threading.Lock()


def _selection(fit_id: str | None) -> dict | None:
    if not fit_id:
        return None
    with _sel_lock:
        hit = _sel_cache.get(fit_id)
        if hit is not None:
            _sel_cache.move_to_end(fit_id)
            return hit
    head = db.q1("SELECT status, json_valid(result) ok FROM fits WHERE id=?", (fit_id,))
    if not head or head["status"] != "done":
        return None
    sel = {"n_rows": 0, "n_selected": 0, "predicted_profit_sum": None, "rows": []}
    if head["ok"]:
        h = db.q1("SELECT json_type(result, '$.menu') t, json_array_length(result, '$.menu') n, "
                  "json_extract(result, '$.predicted_profit_sum') pps FROM fits WHERE id=?", (fit_id,))
        rows = []
        if h["t"] == "array":
            obj = "CASE WHEN j.type='object' THEN json_extract(j.value, '$.{}') END"
            rows = db.q("SELECT key, qty, profit, COUNT(*) OVER () AS n, SUM(COALESCE(profit, 0)) OVER () AS psum "
                        f"FROM (SELECT {obj.format('key')} AS key, {obj.format('qty')} AS qty, "
                        f"{obj.format('profit')} AS profit FROM fits f, json_each(f.result, '$.menu') j "
                        "WHERE f.id=? AND j.type='object') WHERE COALESCE(qty, 0) > 0 LIMIT ?",
                        (fit_id, SELECTION_ROWS))
        pps = _num(h["pps"])
        sel = {"n_rows": int(h["n"] or 0) if h["t"] == "array" else 0, "n_selected": int(rows[0]["n"]) if rows else 0,
               "predicted_profit_sum": pps if pps is not None else (float(rows[0]["psum"] or 0) if rows else 0.0),
               "rows": [{"key": "" if r["key"] is None else str(r["key"]), "qty": r["qty"], "profit": r["profit"]}
                        for r in rows]}
    with _sel_lock:
        _sel_cache[fit_id] = sel
        while len(_sel_cache) > SELECTION_CACHE:
            _sel_cache.popitem(last=False)
    return sel


def in_cart(sel: dict | None, held: dict | None) -> dict:
    """What is left for the cart once held items are dropped: {n, predicted}."""
    if not sel:
        return {"n": None, "predicted": None}
    held = held or {}
    hits = [r for r in sel["rows"] if str(r["key"]) in held]
    base = _num(sel["predicted_profit_sum"]) or 0.0
    return {"n": max(0, int(sel["n_selected"]) - len(hits)),
            "predicted": round(base - sum(_num(r.get("profit")) or 0.0 for r in hits), 6)}


def _fit_pct(f: dict) -> float:
    g = (db.jload(f.get("progress"), {}) or {}).get("progress") or {}
    g = g if isinstance(g, dict) else {}
    done, total = _num(g.get("chunks_done")) or 0.0, _num(g.get("chunks_total"))
    if total:
        return 15 + 70 * min(1.0, done / total)
    return {"grounding": 15, "queued": 55, "processing": 75}.get(f["status"], 10)



def on_fit_submitted(b: dict, fit_id: str, *, params: dict, created_by: str, run_id: str | None = None,
                     menu_id: str | None = None, recovered: bool = False) -> dict | None:
    try:
        from . import menus
        bid = b["id"]
        old = db.q1("SELECT * FROM fit_attempts WHERE fit_id=? AND business_id=?", (fit_id, bid))
        if old:
            return _dec(old)
        f = _fit(fit_id)
        p = _params(params, f)
        mid = menus.on_fit_submitted(b, fit_id, **({"menu_id": menu_id, "recovered": True} if recovered else {}))
        aid, now = db.new_id("att"), time.time()
        st = _status({"status": "live"}, f) if f else "live"
        with db._write_lock:
            old = db.q1("SELECT * FROM fit_attempts WHERE fit_id=? AND business_id=?", (fit_id, bid))
            if old:
                return _dec(old)
            seq = int((db.q1("SELECT MAX(seq) s FROM fit_attempts WHERE business_id=?", (bid,)) or {}).get("s") or 0) + 1
            db.insert("fit_attempts", {"id": aid, "business_id": bid, "menu_id": mid, "seq": seq, "fit_id": fit_id,
                                       "params": db.jdump(p), "status": st, "outcome": "", "created_by": created_by,
                                       "run_id": run_id, "created_at": now, "updated_at": now})
        db.x("UPDATE fits SET attempt_id=?, params=?, menu_id=COALESCE(?, menu_id) WHERE id=? AND business_id=?",
             (aid, db.jdump(p), mid, fit_id, bid))
        write_files(db.business(bid) or b)
        events.state(bid, "attempts")
        return get(aid)
    except Exception as e:
        events.emit("error", f"recording the fit attempt of {fit_id} failed: {e}", business_id=b.get("id"))
        return None


def on_fit_terminal(b: dict, f: dict) -> None:
    """Keep a step back."""
    try:
        a = db.q1("SELECT * FROM fit_attempts WHERE fit_id=? AND business_id=?", (f["id"], b["id"]))
        if not a or f.get("status") not in ("done", "failed"):
            return
        if f["status"] == "done":
            f = {**f, **(db.q1("SELECT engine, stopped, canceled_by FROM fits WHERE id=?", (f["id"],)) or {})}
        sel = _selection(f["id"]) if f["status"] == "done" else None
        outcome = _outcome(f, sel)
        if outcome in ("time", "budget", "unfinished", p34.WAITED):
            summary = OUTCOME_WORDS[outcome]
        elif sel:
            summary = (f"{sel['n_selected']:,} of {sel['n_rows']:,} selected, predicted "
                       f"{float(sel['predicted_profit_sum'] or 0):,.2f}")
        elif outcome == "cancelled":
            summary = cancel_words(f, robot=True)
        else:
            summary = OUTCOME_WORDS[outcome] + (f" ({f['error_code']})" if f.get("error_code") else "")
        db.x("UPDATE fit_attempts SET status=?, outcome=CASE WHEN outcome='' OR "
             "(outcome='no_selection' AND ? IN ('time','budget')) THEN ? ELSE outcome END, summary=?, "
             "error=?, updated_at=? WHERE id=?",
             (f["status"], outcome, outcome, summary, f.get("error_code") or "", time.time(), a["id"]))
        write_files(db.business(b["id"]) or b)
        events.state(b["id"], "attempts")
    except Exception as e:
        events.emit("error", f"recording the end of fit {f.get('id')} failed: {e}", business_id=b.get("id"))


def backfill_cutoffs() -> None:
    """Correct legacy empty receipts once."""
    from . import fit_outcomes
    key = "fit_attempt_cutoffs_v1"
    if db.get_setting(key):
        return
    changed = set()
    try:
        for row in db.q("SELECT f.id, f.status, f.stopped, f.canceled_by, f.error_code, f.business_id, a.id aid "
                        "FROM fit_attempts a JOIN fits f ON f.id=a.fit_id AND a.business_id=f.business_id "
                        "WHERE a.outcome='no_selection' AND f.engine='p34' AND f.status='done'"):
            reason = fit_outcomes.cutoff(row, p34._end(row))
            if reason not in ("time", "budget") or (_selection(row["id"]) or {}).get("n_selected"):
                continue
            db.x("UPDATE fit_attempts SET outcome=?, summary=? WHERE id=? AND outcome='no_selection'",
                 (reason, OUTCOME_WORDS[reason], row["aid"]))
            changed.add(row["business_id"])
        for bid in changed:
            b = db.business(bid)
            if b and b["status"] != "archived":
                write_files(b)
                events.state(bid, "attempts")
        db.set_setting(key, True)
    except Exception as exc:
        events.emit("error", f"Could not update historical fit cutoffs ({type(exc).__name__})")


def record(b: dict, *, menu_id: str | None, status: str, outcome: str, error: str = "", note: str = "",
           params: dict | None = None, created_by: str = "supervisor", run_id: str | None = None) -> dict:
    from . import menus
    bid = b["id"]
    if menu_id is None:
        menu_id = (menus.current(bid) or {}).get("id")
    aid, now = db.new_id("att"), time.time()
    with db._write_lock:
        seq = int((db.q1("SELECT MAX(seq) s FROM fit_attempts WHERE business_id=?", (bid,)) or {}).get("s") or 0) + 1
        db.insert("fit_attempts", {"id": aid, "business_id": bid, "menu_id": menu_id, "seq": seq, "fit_id": None,
                                   "params": db.jdump(_params(params, None)), "status": status, "outcome": outcome,
                                   "summary": OUTCOME_WORDS.get(outcome, outcome), "error": (error or "")[:4000],
                                   "note": (note or "")[:2000], "created_by": created_by, "run_id": run_id,
                                   "created_at": now, "updated_at": now})
    if outcome in ("validate_rejected", "history_refused") and not (params or {}).get("mock"):
        from . import business_repair
        business_repair.unsent(bid, menu_id, "validation", f"{outcome}: {error}", source="attempt:" + aid)
    write_files(db.business(bid) or b)
    events.state(bid, "attempts")
    return get(aid)


def mark_outcome(attempt_id: str | None, outcome: str) -> None:
    if not attempt_id:
        return
    a = db.q1("SELECT business_id FROM fit_attempts WHERE id=?", (attempt_id,))
    if not a:
        return
    db.x("UPDATE fit_attempts SET outcome=?, updated_at=? WHERE id=?", (outcome, time.time(), attempt_id))
    b = db.business(a["business_id"])
    if b:
        write_files(b)
    events.state(a["business_id"], "attempts")


def latest(bid: str, menu_id: str | None = None) -> dict | None:
    if menu_id:
        return _dec(db.q1("SELECT * FROM fit_attempts WHERE business_id=? AND menu_id=? ORDER BY seq DESC LIMIT 1",
                          (bid, menu_id)))
    return _dec(db.q1("SELECT * FROM fit_attempts WHERE business_id=? ORDER BY seq DESC LIMIT 1", (bid,)))



def split(bid: str, now: float | None = None) -> tuple[list[dict], list[dict]]:
    """(active, forgotten), newest first — computed, so a run starting before the archive pass sees the set the pass will leave."""
    now = now or time.time()
    days, most = rules()
    active, forgotten = [], []
    for a in db.q("SELECT * FROM fit_attempts WHERE business_id=? ORDER BY seq DESC LIMIT 500", (bid,)):
        if a["forgotten_at"] or now - float(a["created_at"]) > days * 86400 or len(active) >= most:
            forgotten.append(_dec(a))
        else:
            active.append(_dec(a))
    return active, forgotten


def archive_due(now: float | None = None, dry: bool = False) -> list[dict]:
    now = now or time.time()
    days, most = rules()
    out: list[dict] = []
    for r in db.q("SELECT DISTINCT business_id FROM fit_attempts WHERE forgotten_at IS NULL"):
        bid = r["business_id"]
        kept, due = 0, []
        for a in db.q("SELECT id, seq, created_at FROM fit_attempts WHERE business_id=? AND forgotten_at IS NULL "
                      "ORDER BY seq DESC", (bid,)):
            if now - float(a["created_at"]) > days * 86400:
                due.append((a, f"older than {days:g} days"))
            elif kept >= most:
                due.append((a, f"beyond the newest {most}"))
            else:
                kept += 1
        if not due:
            continue
        if dry:
            out += [{"business_id": bid, "id": a["id"], "seq": a["seq"], "why": why} for a, why in due]
            continue
        from . import codex_runner
        done = []
        for a, why in due:
            if codex_runner.claim("UPDATE fit_attempts SET forgotten_at=?, forgotten_why=?, updated_at=? WHERE id=? "
                                  "AND forgotten_at IS NULL", (now, why, now, a["id"])):
                done.append({"business_id": bid, "id": a["id"], "seq": a["seq"], "why": why})
        if not done:
            continue
        out += done
        whys = sorted({d["why"] for d in done})
        events.emit("supervisor", "fit attempt" + ("s " if len(done) > 1 else " ")
                    + ", ".join(f"#{d['seq']}" for d in sorted(done, key=lambda d: d["seq"]))
                    + f" left the robots' context ({'; '.join(whys)}) — still listed on the menu", business_id=bid)
        b = db.business(bid)
        if b:
            write_files(b)
        events.state(bid, "attempts")
    return out


def window_label(active: list[dict]) -> str:
    days, most = rules()
    rule = f"the newest {most} from the last {days:g} days"
    if not active:
        return f"The robot remembers no fit attempts right now ({rule}); older ones are greyed."
    ids = ", ".join(f"#{a['seq']}" for a in active)
    return f"The robot remembers attempt{'s' if len(active) != 1 else ''} {ids} ({rule}); older ones are greyed."



def _menu_seqs(ids: list) -> dict:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {m["id"]: m for m in db.q(f"SELECT id, seq, data_version FROM menus WHERE id IN ({marks})", ids)}


def _late_block(bid: str | None, sent: Any, at: Any = None, cache: dict | None = None) -> dict:
    from .fit_window import block_of, past, past_reads
    if not bid or not past_reads(sent):
        return {"block": None, "at": at, "head": None}
    try:
        if cache is None or bid not in cache:
            b = db.business(bid)
            got = (b, block_of(b))
            if cache is not None:
                cache[bid] = got
        else:
            got = cache[bid]
        return past(got[0], sent, at=at, base=got[1])
    except Exception:
        return {"block": None, "at": at, "head": None}


def _fits(ids: list) -> dict:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {f["id"]: f for f in db.q(f"SELECT {_FIT_COLS} FROM fits WHERE id IN ({marks})", ids)}


def _result_text(a: dict, f: dict | None, *, robot: bool = False) -> str:
    st = _status(a, f)
    if not f:
        return (a.get("summary") or OUTCOME_WORDS.get(a.get("outcome") or "", a.get("outcome") or st)) + (
            f" ({a['error'][:120]})" if a.get("error") else "")
    from .calc_budget import fit_words
    v2 = fit_words(f) if p34.progressive(f) else None
    if st == "live":
        return f"P34 {f['status']} {int(round(_fit_pct(f)))}%" + (f" · {v2}" if v2 else "")
    if st == "done":
        sel = _selection(f["id"])
        if a.get("outcome") in ("time", "budget"):
            return OUTCOME_WORDS[a["outcome"]] + (f" · {v2}" if v2 else "")
        if sel and sel["n_selected"]:
            from .deep_step import ends_short
            steps = ends_short(f.get("step_ends"))
            return (f"{sel['n_selected']:,} of {sel['n_rows']:,} selected, predicted "
                    f"{float(sel['predicted_profit_sum'] or 0):,.2f}" + (f" · {v2}" if v2 else "")
                    + (f" · {steps}" if steps else ""))
        ended = p34.ended(f)
        declined = p34.declined(f, 0) if ended == "complete" else None
        nothing = ("P34 could not finish its analysis — nothing selected" if ended == "unfinished"
                   else p34.waited_words(f) if ended == p34.WAITED
                   else f"nothing selected — {p34.declined_short(declined)}" if declined else "nothing selected")
        from . import fit_evidence
        thin = fit_evidence.thin(f) if ended == "complete" and not declined else None
        if thin:
            nothing += f" — the deeper analysis ({thin['model']}) did not look: too little history"
        low = fit_evidence.sweep_lower(fit_evidence.sweep(f))
        if low:
            nothing += (f" · the sweep: {low['n']} pick{'' if low['n'] == 1 else 's'} at selectivity "
                        f"{fit_evidence._sel(low['correction'])} (predicted {low['profit']:,.2f})")
        return nothing + (f" · {v2}" if v2 else "")
    if st == "failed":
        code = (f or {}).get("error_code") or a.get("error") or ""
        return ((cancel_words(f, robot=robot) or "cancelled") if code == "fit_canceled" else "failed") + (
            f" ({code})" if code and code != "fit_canceled" else "")
    return OUTCOME_WORDS.get(a.get("outcome") or "", a.get("outcome") or st) + (
        f" ({a['error'][:120]})" if a.get("error") else "")


def _line(a: dict, f: dict | None, menu_seq: int | None, blocks: dict | None = None) -> str:
    """One attempt in a robot's prompt (≤ LINE_MAX characters)."""
    parts = [f"#{a['seq']}"]
    if menu_seq:
        parts.append(f"menu #{menu_seq}")
    parts.append(params_label(a["params"]))
    from .fit_window import outcome_words
    raw = db.jload((f or {}).get("p34_sent"), None)
    sent = outcome_words(raw, **_late_block(a.get("business_id"), raw, (f or {}).get("submitted_at"), blocks))["short"]
    if sent:
        parts.append(sent)
    parts.append(_result_text(a, f, robot=True))
    from .outcome_bounds import fit_findings
    found = fit_findings(f)
    if found and found["flagged"] and found["short"]:
        parts.append(found["short"])
    if a.get("outcome") == "menu_rejected":
        parts.append("you stepped back from the menu")
    fb = " ".join(((f or {}).get("feedback") or "").split())
    if fb and _status(a, f) == "failed":
        parts.append(f"P34: {fb}")
    line = " · ".join(parts)
    return line if len(line) <= LINE_MAX else line[:LINE_MAX - 1] + "…"


def short_line(a: dict) -> str:
    a = _dec(a)
    st = a.get("fstatus") or a.get("status")
    word = OUTCOME_WORDS.get(a.get("outcome") or "", "") or {"grounding": "P34 grounding", "queued": "P34 queued",
                                                              "processing": "P34 processing"}.get(st, st)
    if a.get("outcome") == "cancelled" and "fcanceled_by" in a:
        word = cancel_words({"error_code": a.get("ferror"), "canceled_by": a.get("fcanceled_by"),
                             "p34_reported": a.get("fp34_reported")}, robot=True) or word
    return f"#{a['seq']} {params_label(a['params'])} → {word}" + (f" ({a['ferror']})" if a.get("ferror") else "")


def _hash(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def _seen_by_thread(thread_id: str | None, exclude_run: str) -> dict | None:
    """What the conversation last saw of the attempts (runs.meta.fit_attempts of its latest run that carried the block), or None for a new conversation."""
    if not thread_id:
        return None
    for r in db.q("SELECT meta FROM runs WHERE thread_id=? AND id!=? ORDER BY created_at DESC LIMIT 50",
                  (thread_id, exclude_run)):
        seen = (db.jload(r["meta"], {}) or {}).get("fit_attempts")
        if seen is not None:
            return seen
    return None


def _active_lines(bid: str) -> tuple[list[dict], list[str]]:
    active, _ = split(bid)
    fits = _fits([a["fit_id"] for a in active])
    ms = _menu_seqs([a["menu_id"] for a in active])
    blocks: dict = {}
    return active, [_line(a, fits.get(a["fit_id"]), (ms.get(a["menu_id"]) or {}).get("seq"), blocks) for a in active]


def attach(run: dict, b: dict | None) -> dict:
    try:
        if not b:
            return run
        meta = db.jload(run.get("meta"), {}) or {}
        if "fit_attempts" in meta:
            return run
        stage = run.get("stage") or b.get("stage")
        if not ((run.get("kind") == "main" and stage == "assemble")
                or (run.get("kind") == "subtask" and run.get("role") == "diagnosis")):
            return run
        active, lines = _active_lines(b["id"])
        if not active:
            return run
        rec = {"ids": [a["id"] for a in active], "hash": _hash(lines)}
        seen = _seen_by_thread(run.get("thread_id"), run["id"])
        if seen is not None and seen.get("hash") == rec["hash"]:
            n = len(active)
            text = (f"\n\n(The {n} fit attempt{'s' if n != 1 else ''} you remember {'are' if n != 1 else 'is'} unchanged "
                    f"since you last read {'them' if n != 1 else 'it'} — `{CONTEXT_FILE}`.)")
        else:
            how = ("Choose the re-fit's parameters from them and resubmit it yourself (`hcb p34 fit --model M`)" if run.get("role") == "diagnosis" else
                   "Choose the next fit's parameters from them (`hcb menu ready --model M --why W`)")
            text = ("\n\n## Fit attempts you remember (newest first — full feedback in "
                    f"{CONTEXT_FILE})\n" + "\n".join(f"- {ln}" for ln in lines)
                    + f"\n{how}; step back (`hcb menu reassemble --reason …`) when P34's feedback shows the menu "
                      "itself is wrong.")
        meta["fit_attempts"] = rec
        fields = {"meta": db.jdump(meta), "prompt": (run.get("prompt") or "") + text}
        db.update("runs", "id", run["id"], fields)
        return {**run, **fields}
    except Exception as e:
        events.emit("error", f"adding the fit attempts to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


def write_files(b: dict) -> None:
    try:
        from .fit_window import groups_words, sent_words
        from .menus import _put
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return
        days, most = rules()
        active, _ = split(b["id"])
        fits = _fits([a["fit_id"] for a in active])
        ms = _menu_seqs([a["menu_id"] for a in active])
        blocks = []
        late: dict = {}
        from .outcome_bounds import FINDING_WORDS, fit_findings
        flagged = False
        for a in active:
            f = fits.get(a["fit_id"])
            m = ms.get(a["menu_id"]) or {}
            took = _duration(a, f)
            head = (f"## #{a['seq']}" + (f" — menu #{m['seq']}" if m.get("seq") else "") + f" · {params_label(a['params'])}"
                    + f" · {OUTCOME_WORDS.get(a['outcome'], '') or _status(a, f)}")
            lines = [head, f"- When: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(a['created_at']))}, by "
                           f"{a['created_by']}" + (f"; fit `{a['fit_id']}`" if a["fit_id"] else "")
                     + (f"; took {_dur(took)}" if took else "")
                     + (f"; data version {m['data_version']}" if m.get("data_version") is not None else ""),
                     f"- Result: {_result_text(a, f, robot=True)}"]
            from . import business_repair
            facts = business_repair.for_attempt(a)
            if facts:
                lines.append("- Submission and model evidence (each update counts new picks): " + db.jdump(facts))
            raw = db.jload((f or {}).get("p34_sent"), None)
            sent = sent_words(raw, **_late_block(b["id"], raw, (f or {}).get("submitted_at"), late))["label"]
            if sent:
                lines.append(f"- Sent: {sent}")
            from .p34_context import fit_words as context_words
            ctx = context_words(f)[1]
            if ctx:
                lines.append(f"- P34 context: {ctx}")
            groups = groups_words(f)
            if groups:
                lines.append(f"- {groups}")
            if a.get("error") and not f:
                lines.append(f"- Error: {a['error'][:FEEDBACK_CHARS]}")
            fb = ((f or {}).get("feedback") or "").strip()
            if fb:
                lines.append("- P34 feedback:\n  > " + fb[:FEEDBACK_CHARS].replace("\n", "\n  > ")
                             + ("…" if len(fb) > FEEDBACK_CHARS else ""))
            sel = _selection(f["id"]) if f and f.get("status") == "done" else None
            from .deep_step import unanswered
            if f and f.get("status") in ("done", "failed") and ((sel is not None and not sel["n_selected"])
                                                                or unanswered(f)):
                why = p34.why_lines(f)
                if why:
                    lines.append("- P34's own words:\n" + "\n".join(f"  - {w}" for w in why))
            found = fit_findings(f)
            if found and found["lines"]:
                lines.append("- P34's plausibility check (its own words):\n"
                             + "\n".join(f"  - {w}" for w in found["lines"]))
                flagged = flagged or found["flagged"]
            from .p34_columns import fit_line
            said_cols = fit_line(f["id"]) if f else ""
            if said_cols:
                lines.append(f"- P34 on your columns: {said_cols}")
            steps = p34.step_parts(f.get("step_ends")) if f else ""
            if steps:
                lines.append(f"- P34's steps: {steps}")
            from . import fit_evidence
            swept = fit_evidence.sweep_words(f) if f and f.get("status") == "done" else ""
            if swept:
                lines.append(f"- {swept}")
            thin = fit_evidence.thin(f) if f and sel is not None and not sel["n_selected"] else None
            if thin:
                lines.append(f"- {fit_evidence.thin_words(thin)}")
            dg = ((f or {}).get("diagnosis") or "").strip()
            if dg:
                lines.append(f"- Diagnosis: {dg[:DIAGNOSIS_CHARS]}" + ("…" if len(dg) > DIAGNOSIS_CHARS else ""))
            if a.get("note"):
                lines.append(f"- Note: {a['note'][:600]}")
            blocks.append("\n".join(lines))
        from .deep_step import WORDS as DEEP, robot_text
        deep = robot_text(b)
        said = selectivity_text(b)
        _put(folder / CONTEXT_FILE,
             f"<!-- {prompts.GENERATED}; rewritten by the app — keep your own notes in another file -->\n"
             "# Fit attempts you remember\n\n"
             f"Every fit of a menu is recorded here, newest first: the newest {most} from the last {days:g} days. "
             "Older attempts are forgotten (they may no longer apply). Use them to choose the next fit's "
             "model (`hcb menu ready --model M --why W`). Risk sets confidence. Step back "
             "(`hcb menu reassemble --reason …`) when P34's feedback shows the menu itself is wrong. An attempt "
             "marked “newest N menus” or “… up to K rows” was sent only that much history (the member's fit data "
             "amount): compare it only with attempts on the same amount; one marked “outcomes: observed only” was "
             "sent no speculated or unclassified outcome (the member's outcome policy). “Sent” says how each "
             "outcome it carried was obtained (label_source).\n\n"
             + AVERAGE_RULE + "\n\n"
             + (f"**P34 flagged implausible outcomes below.** {FINDING_WORDS['fix']}\n\n" if flagged else "")
             + (said + "\n\n" if said else "")
             + (DEEP["fit_attempts_head"].format(text=deep) + "\n\n" if deep else "")
             + ("\n\n".join(blocks) if blocks else "No fit attempt in memory right now.") + "\n")
    except OSError as e:
        events.emit("error", f"writing {CONTEXT_FILE} failed: {e}", business_id=b.get("id"))


AVERAGE_RULE = ("**The average deal losing is why P34 is asked, never a reason not to ask it.** The labels' share of "
                "gains, their median or their aggregate decide nothing about a fit: P34 picks the few deals that pay. "
                "Skip a fit (`hcb menu no-trade` before one) only when everything on the menu is already held, or "
                "when the app can verify this exact menu, history, description, settings and context match a "
                "completed empty fit. Same columns or a past zero cannot establish this. "
                "A confidence sweep line below says what the portfolio would have been at other "
                "selectivities. Only the Risk tab sets model confidence. Zero picks is a valid result.")
SELECTIVITY_WORDS = {
    "member": "**The member chose selectivity {cc} for the coming fits** (until {until}).",
    "risk": "**The risk strategy sets model confidence {cc} for the coming fits** (the Risk tab).",
    "standing": "**Sweep evidence:** {words}. The active Risk setting still applies.",
}


def selectivity_text(b: dict) -> str:
    try:
        from . import fit_evidence, orchestrator
        out = []
        d = orchestrator.fit_selectivity_of(b)
        if d and d["source"] == "risk":
            out.append(SELECTIVITY_WORDS["risk"].format(cc=f"{d['cc']:g}"))
        elif d:
            out.append(SELECTIVITY_WORDS["member"].format(
                cc=f"{d['cc']:g}", until=time.strftime("%Y-%m-%d", time.gmtime(d["until"] or 0))))
        low = fit_evidence.standing_lower(b)
        if low:
            out.append(SELECTIVITY_WORDS["standing"].format(words=fit_evidence.standing_words(low),
                                                            cc=f"{float(low['correction']):g}"))
        return "\n\n".join(out)
    except Exception:
        return ""



def _dur(s: float | None) -> str:
    from .menus import _dur as d
    return d(s)


def _duration(a: dict, f: dict | None) -> float | None:
    if not f or f["status"] in p34.LIVE or f["status"] not in ("done", "failed"):
        return None
    end = f.get("changed_at") or f.get("updated_at")
    return max(0.0, float(end) - float(f["submitted_at"])) if end else None


def _label(a: dict, f: dict | None, st: str, sel: dict | None, pct: int | None) -> str:
    head = f"#{a['seq']}"
    if st == "live":
        return f"{head} · {f['status']} {pct}%"
    if a.get("outcome") == "menu_rejected":
        return f"{head} · menu stepped back"
    if not f:
        return f"{head} · " + (OUTCOME_WORDS.get(a.get("outcome") or "") or st)
    if st == "done":
        if a.get("outcome") in ("time", "budget", "unfinished", p34.WAITED):
            return f"{head} · " + OUTCOME_WORDS[a["outcome"]]
        return f"{head} · {sel['n_selected']:,} selected" if sel and sel["n_selected"] else f"{head} · nothing selected"
    if st == "failed":
        code = (f or {}).get("error_code") or ""
        return f"{head} · {cancel_words(f)}" if code == "fit_canceled" else f"{head} · failed" + (
            f" ({code})" if code else "")
    return f"{head} · " + OUTCOME_WORDS.get(a.get("outcome") or "", st)


def ids(a: dict, f: dict | None, m: dict | None, tz: str) -> tuple[list[dict], str]:
    from . import menus
    rows: list[tuple] = []
    if f:
        local = f.get("engine") == "local"
        live = f["status"] in p34.LIVE
        rows += [("session", "Local fit" if local else "P34 session", f["id"], "id")]
        if not local:
            rows += [("task", "P34 task", f.get("p34_task"), "id"),
                     ("request", "P34 request", f.get("p34_request"), "id"),
                     ("model", "Model P34 used", f.get("p34_model"), "text")]
    elif a.get("fit_id"):
        rows += [("session", "P34 session", a["fit_id"], "id")]
    rows += [("attempt", "Attempt", a["id"], "id"),
             ("run", "Robot run", a.get("run_id") or (f or {}).get("run_id"), "run")]
    if f:
        rows += [("submission", "Fit submission", f"#{f['attempt']}" if f.get("attempt") else None, "text"),
                 ("submitted", "Submitted", f.get("submitted_at"), "time"),
                 ("changed", "Last P34 change", f.get("changed_at") or f.get("updated_at"), "time") if live else
                 ("ended", "Ended", f.get("changed_at") or f.get("updated_at"), "time"),
                 ("checked", "Checked", f.get("updated_at"), "time"),
                 ("handed", "Handed to the supervisor", f.get("handled_at"), "time")]
    else:
        rows += [("recorded", "Recorded", a.get("created_at"), "time")]
    head = f"Fit attempt #{a['seq']}" + (f" of menu #{m['seq']}" if m and m.get("seq") else "") + \
        f" · business {a['business_id']}"
    return menus.ids_view(rows, tz, head)


def view(a: dict, *, fit: Any = _MISSING, menu: Any = _MISSING, held: dict | None = None,
         active_ids: set | None = None, tz: str | None = None, blocks: dict | None = None) -> dict:
    a = _dec(a)
    f = _fit(a["fit_id"]) if fit is _MISSING else fit
    m = (db.q1("SELECT id, seq, data_version FROM menus WHERE id=?", (a["menu_id"],)) if a["menu_id"] else None) \
        if menu is _MISSING else menu
    if tz is None:
        from .menus import _tz
        tz = _tz(db.business(a["business_id"]))
    id_list, copy_text = ids(a, f, m, tz)
    st = _status(a, f)
    sel = _selection(f["id"]) if f and f["status"] == "done" else None
    if sel and held is None:
        try:
            from . import ledger
            held = {str(k): h for k, h in (ledger.held(db.business(a["business_id"]) or {"id": a["business_id"]})
                                           or {}).items()}
        except Exception:
            held = {}
    pct = int(round(_fit_pct(f))) if st == "live" and f else (100 if st == "done" else None)
    took = _duration(a, f)
    forgotten = bool(a["forgotten_at"]) or (active_ids is not None and a["id"] not in active_ids)
    why = a.get("forgotten_why") or ""
    if forgotten and not why:
        days, most = rules()
        why = f"older than {days:g} days or beyond the newest {most}"
    error = (f or {}).get("error_code") or a.get("error") or ""
    fb = ((f or {}).get("feedback") or "").strip()
    from .fit_window import groups_words, outcome_words as words_of, sent_words
    sent = db.jload((f or {}).get("p34_sent"), None)
    kw = _late_block(a.get("business_id"), sent, (f or {}).get("submitted_at"), blocks if blocks is not None else {})
    sw = sent_words(sent, **kw)
    outcome_words = functools.partial(words_of, **kw)
    from .descriptions import attempt_words
    d_short, d_label = attempt_words((f or {}).get("p34_desc"), (f or {}).get("engine")) if f else ("", "")
    from .p34_context import fit_words as context_words
    c_short, c_label = context_words(f) if f else ("", "")
    text = " · ".join(x for x in (params_label(a["params"]), sw["short"], c_short, _result_text(a, f),
                                  f"took {_dur(took)}" if took else "", f"by {a['created_by']}") if x)
    from . import business_repair
    return {"id": a["id"], "seq": a["seq"], "menu_id": a["menu_id"], "menu_seq": (m or {}).get("seq"),
            "fit_evidence": business_repair.for_attempt(a),
            "fit_id": a["fit_id"], "status": st, "outcome": a.get("outcome") or "", "params": a["params"],
            "params_label": params_label(a["params"]), "label": _label(a, f, st, sel, pct), "text": text,
            "sent_short": sw["short"], "sent_label": sw["label"],
            **({"sent_unsettled": mk} if (mk := _late_mark(sw.get("unsettled"))) else {}),
            "outcomes_short": outcome_words(sent)["short"], "outcomes_label": outcome_words(sent)["label"],
            "groups_label": groups_words(f),
            "description_short": d_short, "description_label": d_label,
            "context_short": c_short, "context_label": c_label,
            "progress_pct": pct, "error": error,
            "v2_label": (_v2_words(f) or ""),
            "feedback_excerpt": fb[:FEEDBACK_CHARS] + ("…" if len(fb) > FEEDBACK_CHARS else ""),
            "note": a.get("note") or "", "created_by": a["created_by"], "created_at": a["created_at"],
            "duration_s": round(took) if took is not None else None, "data_version": (m or {}).get("data_version"),
            "in_cart": in_cart(sel, held), "n_selected": sel["n_selected"] if sel else None,
            "predicted_profit_sum": sel["predicted_profit_sum"] if sel else None,
            "prediction_notice": predictions.safe_notice(a.get("fit_id")),
            "forgotten": forgotten, "forgotten_label": f"forgotten — {why}" if forgotten else "",
            "ids": id_list, "copy_text": copy_text}


def _late_mark(mk: Any) -> dict | None:
    if not isinstance(mk, dict) or not mk.get("unsettled"):
        return None
    from .unsettled import WORDS
    return {**{k: mk.get(k) for k in ("unsettled", "until", "settles_at", "past", "learned", "tip", "settled_menus",
                                      "unsettled_menus")}, "chip": WORDS["chip"]}


def _v2_words(f: dict | None) -> str | None:
    if not f or not p34.progressive(f):
        return None
    from .calc_budget import fit_words
    return fit_words(f)


def views(rows: list[dict], *, held: dict | None = None, active_ids: set | None = None,
          tz: str | None = None) -> list[dict]:
    """Many attempts with their fits and menus read in two queries (and each business's time zone once)."""
    from .menus import _tz
    rows = [_dec(r) for r in rows]
    fits = _fits([a["fit_id"] for a in rows])
    ms = _menu_seqs([a["menu_id"] for a in rows])
    zones: dict[str, str] = {}
    for a in rows:
        if tz is None and a["business_id"] not in zones:
            zones[a["business_id"]] = _tz(db.business(a["business_id"]))
    blocks: dict = {}
    return [view(a, fit=fits.get(a["fit_id"]), menu=ms.get(a["menu_id"]), held=held, active_ids=active_ids,
                 tz=tz if tz is not None else zones[a["business_id"]], blocks=blocks) for a in rows]


def ref(aid: str | None) -> dict | None:
    a = db.q1("SELECT id, seq FROM fit_attempts WHERE id=?", (aid,)) if aid else None
    return {"id": a["id"], "seq": a["seq"], "label": f"#{a['seq']}"} if a else None


def lane(b: dict) -> dict:
    """This object's lane on the workflow map (SQL only, at most 3 queries)."""
    from . import menus
    base = {"id": "fits", "title": "Fit attempts", "tab": "menus", "numbers": []}
    a = db.q1("SELECT a.*, f.status fstatus, f.progress fprogress, f.error_code ferror, "
              "(SELECT COUNT(*) FROM fit_attempts WHERE business_id=? AND forgotten_at IS NULL) n_mem "
              "FROM fit_attempts a LEFT JOIN fits f ON f.id=a.fit_id WHERE a.business_id=? ORDER BY a.seq DESC LIMIT 1",
              (b["id"], b["id"]))
    if a and a["fstatus"] in p34.LIVE:
        pct = int(round(_fit_pct({"status": a["fstatus"], "progress": a["fprogress"]})))
        label, state = f"#{a['seq']} {a['fstatus']} {pct}%", "waiting"
    elif a:
        word = OUTCOME_WORDS.get(a["outcome"] or "", "") or a["fstatus"] or a["status"]
        label = f"#{a['seq']} {word}"
        state = "ok" if a["outcome"] == "selected" else "attention" if a["outcome"] in (
            "failed", "validate_rejected", "history_refused") else "idle"
    else:
        label, state = "No fit attempts yet", "idle"
    text = (a["summary"] or params_label(_dec(a)["params"])) if a else "Each menu's P34 fits are listed here."
    if not menus.operating(b):
        return {**base, "state": "off", "label": "starts after setup", "text": label if a else text}
    nums = [{"label": "remembered", "value": str(a["n_mem"])}] if a else []
    from .fit_window import lane_number
    nums.append(lane_number(b))
    return {**base, "state": state, "label": label, "text": text, "numbers": nums}



@router.get("/api/businesses/{bid}/attempts")
def attempts_list(bid: str, limit: str = "50"):
    from .menus import _limit
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    rows = db.q("SELECT * FROM fit_attempts WHERE business_id=? ORDER BY seq DESC LIMIT ?", (bid, _limit(limit, 50)))
    active, _ = split(bid)
    try:
        from . import ledger
        held = {str(k): h for k, h in (ledger.held(b) or {}).items()}
    except Exception:
        held = {}
    from .menus import _tz
    try:
        from .unsettled import anchor_of, info
        late = info(b, anchor_of(b.get("folder")))
    except Exception:
        late = {}
    return {"attempts": views(rows, held=held, active_ids={a["id"] for a in active}, tz=_tz(b)),
            **({"unsettled": late} if late.get("horizon") else {}), "label": window_label(active),
            "empty": None if rows else {"label": "No fit attempts yet",
                                        "text": "Every P34 fit of a menu is recorded here, with its model, its "
                                                "selectivity and what it selected."}}


_models_cache: dict[str, Any] = {"at": 0.0, "models": [], "ttl": 0.0}
_models_lock = threading.Lock()


def _normalise_models(raw: Any) -> list[dict]:
    out, seen = [], set()
    for m in raw if isinstance(raw, list) else []:
        if isinstance(m, str):
            mid, label = m, m
        elif isinstance(m, dict):
            mid = m.get("id") or m.get("name") or m.get("model")
            label = m.get("label") or m.get("title") or m.get("name") or mid
        else:
            continue
        if not mid or not isinstance(mid, str) or mid in seen:
            continue
        seen.add(mid)
        out.append({"id": mid, "label": str(label)[:120]})
    return out


@router.get("/api/p34/models")
def p34_models():
    with _models_lock:
        now = time.time()
        if now - _models_cache["at"] > _models_cache["ttl"]:
            try:
                models = _normalise_models(p34.models())
            except Exception:
                models = []
            _models_cache.update(at=now, models=models, ttl=MODELS_TTL_S if models else MODELS_EMPTY_TTL_S)
        models = list(_models_cache["models"])
    return {"models": models, "default": db.get_setting("p34_model", "default")}
