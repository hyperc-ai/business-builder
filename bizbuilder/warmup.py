from __future__ import annotations

import math
import time
from typing import Any

from . import db, events

WARMUP_CAP_MIN_S = 2 * 3600
WARMUP_CAP_FACTOR = 3
GROWTH_SHARE = 0.10
P34_SIDE_TRIES = 2
P34_SIDE_EVERY_S = 12 * 3600
STREAK_MAX = 3
STATES = ("warming", "waiting", "no_scoring")
TRIGGER = "warmed"
CANCELED_BY = "warmup"
APP = "the app"
OPTIONS = ["Try again", "Pause"]

WORDS = {
    "marked": ("menu #{seq}'s fit builds P34's cache (a warm-up — the business is being set up): it goes whatever "
               "time is left and keeps running past the menu's expiry until P34 answers from a model that can score "
               "menus ({cap} at most); an answer after the expiry is recorded, never traded, and a fresh menu is then "
               "assembled on the cache"),
    "kept": ("menu #{seq} expired at {exp} while P34 builds this business's cache — its warm-up fit {fid} keeps running "
             "until P34 answers from a model that can score menus (until {until} at most); its result is then "
             "recorded, never traded, and a fresh menu is assembled on the cache"),
    "kept_by": "the warm-up (the business is being set up: its fit builds P34's cache)",
    "robot_kept": ("Menu #{seq} expired at {exp} while P34 builds this business's cache: its fit is a warm-up — the "
                   "app keeps it running until P34 answers from a model that can score menus (until {until} at most), "
                   "records that answer — never traded, no cart from this menu — and then assembles a fresh menu whose "
                   "fit reuses the cache. Nothing to do for you: never build a cart from this menu."),
    "robot_ready": ("This menu's P34 fit is a warm-up — it builds P34's cache (the business is being set up). If P34 "
                    "answers after the menu's expiry ({exp}), that answer is recorded and never traded, and the app "
                    "assembles a fresh menu at once whose fit reuses the cache (minutes). You need not time anything."),
    "stop_scoring": ("P34's cache is ready — {models} can score menus; menu #{seq} expired at {exp}, so its warm-up fit "
                     "ends here (P34 completes the cache's other models)"),
    "stop_over": "P34's build of the cache ended without a model that can score menus",
    "stop_cap": ("no model that can score menus answered within {cap} of the warm-up — its fit ends here (P34 keeps "
                 "building the cache)"),
    "verdict_sel": "P34 selected {n} item{s}, predicted profit {p:.2f}",
    "verdict_none": "P34 selected nothing on it",
    "verdict_failed": "P34 failed it ({code})",
    "verdict_unanswered": "no model that can score menus had answered",
    "note": "expired at {exp} — a warm-up that built P34's cache: {verdict}, {after} after the expiry; recorded, never "
            "traded",
    "note_failed": "expired at {exp} — its warm-up fit failed at P34 ({code}): the failed fit's diagnosis decides",
    "reassemble": "menu #{seq}'s warm-up built P34's cache — a fresh menu is assembled on it",
    "reassemble_said": ("“{name}”: P34's cache is ready — menu #{seq}'s warm-up fit built it ({verdict}); its answer "
                        "came after the menu expired, so it was not traded. A fresh menu is assembled now: its fit "
                        "reuses the cache."),
    "steer": ("P34's cache for this business is ready: menu #{seq}'s warm-up fit built it, and its answer came after "
              "that menu expired, so it was recorded and not traded ({verdict}). Assemble a fresh menu now from fresh "
              "offers, as RUNBOOK.md says — its P34 fit reuses the cache and answers in minutes. You need not time "
              "anything: the app handles P34's timing."),
    "other_menu": ("menu #{seq}'s warm-up ended after a newer menu (#{cur}) started — recorded ({verdict}); the newer "
                   "menu goes its own way"),
    "waiting": ("menu #{seq}'s warm-up fit ended with no answer from a model that can score menus — P34 keeps building "
                "the cache ({cid}); the business waits for it at “P34 fit” (until {until} at most), then a fresh menu "
                "is assembled"),
    "waited_out": "P34 had not finished building the cache {cid} by {until}",
    "no_scoring_why": "P34 cannot score this business's menus yet: {reasons}",
    "no_scoring_title": "P34 cannot score this business's menus yet",
    "no_scoring_body": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) ended "
                        "without a model that can score menus: {reasons}. A menu's fit would select nothing, so no "
                        "further menu is assembled for now.\n\nThe app tries again by itself once the data grows by a "
                        "tenth (now {data}) or the description, the columns, the fit data amount, the outcome policy "
                        "or the model change. “Try again” tries now; “Pause” stops the business."),
    "no_scoring_body_data": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) "
                             "ended without a model that can score menus: {reasons}. A menu's fit would select "
                             "nothing, so no further menu is assembled for now.\n\nThe models P34 keeps in its cache "
                             "refused this history itself — P34's verdict on it, not a failure. The app tries again by "
                             "itself once the data grows by a tenth (now {data}) or the description, the columns, the "
                             "fit data amount, the outcome policy or the model change — nothing to do meanwhile. “Try "
                             "again” fits this same history again now, which P34 is likely to refuse the same way; "
                             "“Pause” stops the business."),
    "no_scoring_body_eta": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) "
                            "ended without a model that can score menus: {reasons}. A menu's fit would select "
                            "nothing, so no further menu is assembled for now.\n\nThe models P34 keeps in its cache "
                            "refused this history itself — P34's verdict on it, not a failure: {wait}. The app tries "
                            "again by itself then, or once the description, the columns, the fit data amount, the "
                            "outcome policy or the model change — nothing to do meanwhile (more history or features "
                            "do not bring those outcomes sooner). “Try again” fits this same history again now, which "
                            "P34 is likely to refuse the same way; “Pause” stops the business."),
    "no_scoring_body_p34": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) "
                            "ended without a model that can score menus: {reasons}. A menu's fit would select "
                            "nothing, so no further menu is assembled for now.\n\nThe build failed on P34's side: no "
                            "model refused this history. The app tries again by itself once P34 has built a cache "
                            "again for any of your businesses (at most {tries} times in a row, {hours} hours apart), "
                            "once the data grows by a tenth (now {data}) or once the description, the columns, the "
                            "fit data amount, the outcome policy or the model change. “Try again” tries now; “Pause” "
                            "stops the business."),
    "no_scoring_body_large": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) "
                              "ended without a model that can score menus: {reasons}. A menu's fit would select "
                              "nothing, so no further menu is assembled for now.\n\n{remedy}. The app tries again by "
                              "itself once the fit data amount, the columns, the description, the outcome policy or "
                              "the model change — never because the data grows (now {data}). “Try again” tries now; "
                              "“Pause” stops the business."),
    "no_scoring_body_quantity": ("P34's build of this business's cache (context {cid}, from menu #{seq}'s warm-up fit) "
                                 "ended without a model that can score menus: {reasons}. A menu's fit would select "
                                 "nothing, so no further menu is assembled for now.\n\nThe app tries again by itself "
                                 "once the way the outcomes are worked out (the labels report's methods, "
                                 "research/LABELS.md or a labelling script), the columns, the fit data amount, the "
                                 "description, the outcome policy or the model change — more of the same history will "
                                 "not change it, so never because the data grows (now {data}). Outcomes worked out "
                                 "again from a data or settings file alone do not make it try again: “Try again” "
                                 "does; “Pause” stops the business."),
    "quantity_remedy": ("More of the same history will not change it, nor will outcomes worked out again from a data "
                        "or settings file alone: the way the outcomes are worked out (the labels report's methods, "
                        "research/LABELS.md or a labelling script), the columns or the fit data amount must change"),
    "no_growth_bell": ("“{name}”: P34 finished building the cache {cid} without a model that can score menus — "
                       "{reasons}. {remedy}."),
    "no_scoring_body_slow": ("P34 has not finished building this business's cache (context {cid}, from menu "
                             "#{seq}'s warm-up fit) by {until}: no model can score menus yet. A menu's fit would "
                             "select nothing, so no further menu is assembled for now.\n\nThe app tries again by "
                             "itself once P34 finishes the cache with a model that can score menus, the data grows by "
                             "a tenth (now {data}) or the description, the columns, the fit data amount, the outcome "
                             "policy or the model change. “Try again” tries now; “Pause” stops the business."),
    "no_context": "P34 kept no context from it",
    "ctx_failed": "P34 failed the cache ({err})",
    "ctx_ended": "P34's cache was {status} ({err})",
    "instant": "{v}: answers every menu with nothing (it refused or abstained on the history)",
    "failed_model": "{v}: {err}",
    "not_kept": "P34 could not keep it in its cache — no verdict on the history",
    "unanswered": "{models} had not answered when the warm-up ended its fit",
    "unanswered_menu": (" (P34 fits {models} on every menu, outside its cache: an answer after the menu's expiry is "
                        "never traded)"),
    "retry": "the app tried again: {why}",
    "retry_facts": "the description, the columns, the fit data amount, the outcome policy or the model changed",
    "retry_growth": "the data grew by a tenth ({what})",
    "retry_eta": "{what} — P34 may fit it now",
    "retry_labels": ("the way the outcomes are worked out changed (the labels report's methods, research/LABELS.md or "
                     "a labelling script)"),
    "retry_p34": "the last build of the cache failed on P34's side, and P34 has built a cache since",
    "retry_ready": "P34 finished building the cache {cid} — {models} can score menus",
    "churn_why": "the last {n} menus each built a fresh P34 context before any menu reused one ({codes})",
    "churn_title": "P34's cache is rebuilt before any menu reuses it",
    "churn_body": ("The last {n} menus each built a fresh P34 context. Each time one was ready, a fresh menu was "
                   "assembled to reuse it — and its fit built another instead: {codes}. A context is built again "
                   "when something it is built from changes before the next menu uses it (the description P34 reads, "
                   "decision_line_item.md, the data's columns, the fit data amount, the outcome policy, the model, or "
                   "a rebuilt history). Each build is a full P34 fit and each re-assembly a robot run.\n\n"
                   "Menu #{seq}'s cache is ready: “Assemble it again” assembles a menu that reuses it while nothing "
                   "changes; “Pause” stops the business."),
    "lane_warming": "P34 builds this business's cache: menu #{seq}'s warm-up fit runs until a model can score menus",
    "lane_waiting": "Waiting for P34's cache ({cid}) — then a fresh menu is assembled on it (until {until} at most)",
}


def _span(s: float) -> str:
    from .menus import _span as span
    return span(s)


def _utc(ts: Any) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(float(ts))) if ts else "?"


def mark_of(m: dict | None) -> dict | None:
    """Menu `m`'s warm-up record (meta.warmup), else None."""
    meta = (m or {}).get("meta") or {}
    if isinstance(meta, str):
        meta = db.jload(meta, {}) or {}
    rec = meta.get("warmup") if isinstance(meta, dict) else None
    return rec if isinstance(rec, dict) else None


def is_warmup(m: dict | None, fid: str | None = None) -> bool:
    """Menu `m`'s fit (`fid`, else its current one) is its warm-up: a fit sent for another reason later (a reuse once the context was ready) is not."""
    rec = mark_of(m)
    want = fid or (m or {}).get("fit_id")
    return bool(rec and want and rec.get("fit_id") == want)


def record(b: dict | None) -> dict | None:
    rec = ((b or {}).get("meta") or {}).get("p34_warmup")
    return rec if isinstance(rec, dict) and rec.get("state") in STATES else None


def eligible(b: dict, m: dict | None, dec: dict | None) -> bool:
    from . import menus, p34_context
    return bool(m and dec and dec.get("action") == "create" and not menus.operating(b)
                and p34_context.mode(b) != "fresh")


def ignores_expiry(b: dict, m: dict | None, *, mock: bool, manual: bool, model: str | None = None) -> bool:
    from . import p34, p34_context
    if mock or manual or not m:
        return False
    try:
        fp = ((m.get("meta") or {}).get("fit_params") or {})
        dmodel = model or fp.get("model") or p34.settings(b)["p34_model"]
        if p34.api_for(mock, dmodel, b) != p34.API_V3:
            return False
        return eligible(b, m, p34_context.decide(b, m, model=dmodel, preview=True))
    except Exception:
        return False


def cap_s(b: dict) -> float:
    from . import p34_context
    try:
        full = float(p34_context.full_first_answer_s(b))
    except Exception:
        full = 0.0
    return max(float(WARMUP_CAP_MIN_S), WARMUP_CAP_FACTOR * full)


def scoring(row: dict | None) -> list[str]:
    s = ((row or {}).get("p34") or {}).get("scoring")
    return [str(x) for x in s] if isinstance(s, list) else []


def building(row: dict | None) -> bool:
    if not row or row.get("status") not in ("building", "ready"):
        return False
    counts = (row.get("p34") or {}).get("models")
    if not isinstance(counts, dict) or not counts:
        return True
    return any(int(counts.get(k) or 0) > 0 for k in ("pending", "building"))


def over(row: dict | None) -> bool:
    from . import p34_context
    if not row:
        return True
    return row.get("status") in p34_context.ENDED or not building(row)


def context_of(f: dict | None) -> dict | None:
    """The registry row of the context fit `f` builds (fits.context_id, else its request's context id)."""
    from . import p34_context
    if not f:
        return None
    cid = f.get("context_id")
    if not cid:
        req = f.get("request")
        if req is None:
            req = (db.q1("SELECT request FROM fits WHERE id=?", (f["id"],)) or {}).get("request")
        req = db.jload(req, {}) if isinstance(req, str) else (req or {})
        ctx = req.get("context") if isinstance(req, dict) else None
        cid = ctx.get("id") if isinstance(ctx, dict) else None
    return p34_context.get(cid) if cid else None


MODEL_ERRORS = {
    "hub_full": "P34 could not keep it — its own cache storage was full",
    "context_missing": "P34 no longer has it in its cache",
    "grounding_failed": "P34's own check of the history failed before any model ran",
    "not_run": "not run — an earlier step of P34's build failed",
}


def reasons(row: dict | None) -> str:
    if not row:
        return WORDS["no_context"]
    from . import p34, p34_context
    doc = row.get("p34") or {}
    errs = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    fails = doc.get("failures") if isinstance(doc.get("failures"), dict) else {}
    parts = []
    err = " ".join(str(row.get("error") or "").split())
    if err and row.get("status") in p34_context.ENDED and not _restates_models(err, errs):
        parts.append(WORDS["ctx_failed" if row["status"] == "failed" else "ctx_ended"].format(
            err=err[:200], status=row["status"]))
    parts += [WORDS["instant"].format(v=v) for v in doc.get("instant") or []]
    for v, e in errs.items():
        if str(e) in p34.FITTED_ON_MENU:
            continue
        words = (p34.model_failure_words(fails[v]) if fails.get(v) else f"{MODEL_ERRORS[e]} ({e})"
                 if e in MODEL_ERRORS else f"{WORDS['not_kept']} ({e})" if e in p34.KEEP_ONLY_ERRORS else e)
        parts.append(WORDS["failed_model"].format(v=v, err=words))
    return "; ".join(parts)[:600] or f"its build {row.get('status') or 'ended'}"


def _restates_models(err: str, errs: dict) -> bool:
    pairs = [p.split(": ", 1) for p in err.split(", ")]
    return bool(errs) and all(len(p) == 2 and p[0] in errs for p in pairs)


def streak_of(b: dict | None) -> dict | None:
    s = ((b or {}).get("meta") or {}).get("p34_warmup_streak")
    if not isinstance(s, dict):
        return None
    if "owed" not in s:
        return {"n": 1, "codes": [str(c) for c in (s.get("codes") or [])[-1:]], "at": s.get("at"), "owed": False}
    return s


def mark(b: dict, m: dict, dec: dict, fid: str) -> None:
    from . import menus
    try:
        now = time.time()
        menus._patch_meta(m["id"], {"warmup": {"at": now, "fit_id": fid, "code": dec.get("code"),
                                               "why": (dec.get("why") or "")[:300]}})
        prev = streak_of(db.business(b["id"]) or b) or {}
        if not prev.get("owed"):
            prev = {}
        streak = {"n": int(prev.get("n") or 0) + 1, "at": now, "owed": False,
                  "codes": ([str(c) for c in prev.get("codes") or []] + [str(dec.get("code") or "?")])[-STREAK_MAX:]}
        db.merge_meta(b["id"], p34_warmup={"state": "warming", "menu_id": m["id"], "seq": m.get("seq"),
                                           "fit_id": fid, "at": now}, p34_warmup_streak=streak)
        events.emit("supervisor", WORDS["marked"].format(seq=m.get("seq"), cap=_span(cap_s(b))), business_id=b["id"])
        events.state(b["id"], "menus")
    except Exception as e:
        events.emit("error", f"marking menu #{m.get('seq')}'s warm-up failed: {e}", business_id=b.get("id"))


def reused(bid: str) -> None:
    """orchestrator._submit_fit: a fit that reuses a kept context was sent — the warm-ups' streak ends."""
    if ((db.business(bid) or {}).get("meta") or {}).get("p34_warmup_streak"):
        db.merge_meta(bid, p34_warmup_streak=None)


def _code_words(codes: list) -> str:
    from . import p34_context
    out = []
    for c in codes:
        w = p34_context.REASONS_PLAIN.get(c) or p34_context.FIT_WHY.get(c) or str(c)
        out.append(str(c) if "{" in w else w)
    return ", ".join(out)


def until(b: dict, m: dict, f: dict) -> float:
    """When warm-up fit `f` of menu `m` ends at the latest: its submission + cap_s."""
    sub = float(f.get("submitted_at") or (mark_of(m) or {}).get("at") or time.time())
    return sub + cap_s(b)


def due(b: dict, f: dict, m: dict, now: float | None = None) -> dict | None:
    now = now or time.time()
    row = context_of(f)
    exp = _utc(m.get("expires_at"))
    if row and scoring(row):
        return {"op": "stop", "by": CANCELED_BY, "since": float(row.get("polled_at") or now),
                "why": WORDS["stop_scoring"].format(models=", ".join(scoring(row)), seq=m.get("seq"), exp=exp)}
    if row and over(row):
        return {"op": "stop", "by": CANCELED_BY, "since": float(row.get("polled_at") or now),
                "why": WORDS["stop_over"]}
    cap = until(b, m, f)
    if now >= cap:
        return {"op": "stop", "by": CANCELED_BY, "since": cap,
                "why": WORDS["stop_cap"].format(cap=_span(cap - float(f.get("submitted_at") or cap)))}
    return None


def late(m: dict | None, f: dict, now: float | None = None) -> bool:
    """Warm-up fit `f`'s answer came after menu `m`'s expiry (or the menu ended meanwhile)."""
    from . import menus
    if not m:
        return False
    if m.get("status") in menus.CLOSED:
        return True
    landed = float(f.get("changed_at") or f.get("updated_at") or now or time.time())
    return bool(m.get("expires_at") and float(m["expires_at"]) < max(landed, (now or 0)))


def stopped_here(f: dict | None) -> bool:
    st = (f or {}).get("stopped")
    st = db.jload(st, {}) if isinstance(st, str) else (st or {})
    return isinstance(st, dict) and st.get("by") == CANCELED_BY


def handles(m: dict | None, f: dict, now: float | None = None) -> bool:
    if not is_warmup(m, f.get("id")) or not late(m, f, now):
        return False
    if f.get("status") == "done":
        return True
    return f.get("status") == "failed" and (f.get("error_code") != "fit_canceled"
                                            or f.get("canceled_by") == CANCELED_BY)


def after_fit(b: dict, f: dict, m: dict | None) -> str | None:
    """orchestrator.on_fit_terminal, before a late result's usual path: the end of warm-up fit `f` of menu `m`."""
    from . import menus, orchestrator, p34
    if not m or not is_warmup(m, f.get("id")):
        return None
    bid, now = b["id"], time.time()
    if not handles(m, f, now):
        rec = record(db.business(bid) or b)
        if rec and rec.get("state") == "warming" and rec.get("fit_id") == f["id"]:
            db.merge_meta(bid, p34_warmup=None)
        return None
    failed = f.get("status") == "failed" and f.get("error_code") != "fit_canceled"
    sel = p34.selection(f) if f.get("status") == "done" else {"n_selected": 0, "predicted_profit_sum": 0.0}
    n, profit = int(sel.get("n_selected") or 0), float(sel.get("predicted_profit_sum") or 0.0)
    row = context_of(f)
    code = f.get("error_code") or "failed"
    verdict = (WORDS["verdict_failed"].format(code=code) if failed else
               WORDS["verdict_sel"].format(n=n, s="s" if n != 1 else "", p=profit) if n else
               WORDS["verdict_none"] if f.get("status") == "done" else WORDS["verdict_unanswered"])
    exp = float(m.get("expires_at") or now)
    landed = float(f.get("changed_at") or f.get("updated_at") or now)
    outcome = {"at": now, "fit_id": f["id"], "status": f.get("status"), "n_selected": n, "profit": profit,
               "context_id": (row or {}).get("id"), "scoring": scoring(row), "context": (row or {}).get("status"),
               "verdict": verdict}
    with orchestrator._gone_lock:
        mm = menus.get(m["id"]) or m
        rec = {**(mark_of(mm) or {}), "outcome": outcome}
        note = (WORDS["note_failed"].format(exp=_utc(exp), code=code) if failed else
                WORDS["note"].format(exp=_utc(exp), verdict=verdict, after=_span(max(0.0, landed - exp))))
        if mm["status"] in menus.OPEN:
            menus._move(mm["id"], (mm["status"],), "expired", fit_id=f["id"], note=note, meta={"warmup": rec})
        else:
            menus._patch_meta(mm["id"], {"warmup": rec})
        events.emit("supervisor", f"menu #{mm['seq']} {note}", business_id=bid)
        if failed:
            db.merge_meta(bid, p34_warmup=None)
            return "failed"
        cur = menus.current(bid)
        if cur and cur["id"] != mm["id"]:
            db.merge_meta(bid, p34_warmup=None)
            events.emit("supervisor", WORDS["other_menu"].format(seq=mm["seq"], cur=cur["seq"], verdict=verdict),
                        business_id=bid)
            return "handled"
        b = db.business(bid) or b
        if row and scoring(row):
            _scored(b, mm, verdict)
        elif row and not over(row):
            _wait(b, mm, f, row)
        else:
            no_scoring(b, mm, row, f=f)
    for panel in ("menus", "business", "fits"):
        events.state(bid, panel)
    return "handled"


def _scored(b: dict, m: dict, verdict: str) -> None:
    streak = streak_of(b)
    if streak and int(streak.get("n") or 0) >= STREAK_MAX:
        _churn(b, m, streak)
    else:
        _reassemble(b, m, verdict)


def _reassemble(b: dict, m: dict, verdict: str) -> None:
    from . import menus, orchestrator
    bid = b["id"]
    streak = streak_of(db.business(bid) or b) or {"n": 1, "codes": [str((mark_of(m) or {}).get("code") or "?")]}
    db.merge_meta(bid, p34_warmup=None, first_menu_expiries=0,
                  p34_warmup_streak={**streak, "at": time.time(), "owed": True})
    cur = db.business(bid) or b
    try:
        menus._open(cur, TRIGGER, "", replace=False)
    except menus.MenuRefused as e:
        events.emit("supervisor", f"the fresh menu after the warm-up did not open: {e}", business_id=bid)
    orchestrator.set_stage(bid, "assemble", WORDS["reassemble"].format(seq=m["seq"]))
    db.notify(bid, "info", WORDS["reassemble_said"].format(name=cur.get("name") or bid, seq=m["seq"],
                                                           verdict=verdict))
    cur = db.business(bid) or b
    if cur["status"] == "running":
        orchestrator.start_stage(cur, steer=WORDS["steer"].format(seq=m["seq"], verdict=verdict))


def _churn(b: dict, m: dict, streak: dict) -> None:
    from . import orchestrator
    bid = b["id"]
    n, said = int(streak.get("n") or 0), [str(c) for c in streak.get("codes") or []]
    codes = _code_words(said[1:] if len(said) >= n else said) or "?"
    db.merge_meta(bid, p34_warmup=None, p34_warmup_streak=None, first_menu_expiries=0)
    why = WORDS["churn_why"].format(n=n, codes=codes)
    orchestrator.set_stage(bid, "assemble", why[:200])
    orchestrator._first_menu_waits(db.business(bid) or b, why, WORDS["churn_title"],
                                   WORDS["churn_body"].format(n=n, codes=codes, seq=m.get("seq") or "?"),
                                   ["Assemble it again", "Pause"])


def _wait(b: dict, m: dict, f: dict, row: dict) -> None:
    bid, now = b["id"], time.time()
    end = now + cap_s(b)
    db.merge_meta(bid, p34_warmup={"state": "waiting", "menu_id": m["id"], "seq": m["seq"], "fit_id": f["id"],
                                   "context_id": row["id"], "at": now, "until": end})
    events.emit("supervisor", WORDS["waiting"].format(seq=m["seq"], cid=row["id"], until=_utc(end)), business_id=bid)


DATA_WORDS = {
    "data": "{menus} history menus, {labeled} rows with a known outcome",
    "data_split": ("{menus} settled history menus, {labeled} rows with a known outcome; +{mu:,} unsettled menu{s} "
                   "with {lu:,} rows with an outcome, not counted{until} — the app's count, by each menu's latest T"),
    "data_split_rows": ("{menus} settled history menus, {labeled} rows with a known outcome; +{lu:,} rows with an "
                        "outcome whose write-off is still ahead, not counted {until}"),
    "data_pending": ("{menus} history menus, {labeled} rows with a known outcome; which of them are in unsettled menus "
                     "is not counted yet"),
    "settled_menus": "settled history menus",
    "settled_labeled": "rows with a known outcome in settled menus",
}


def _data_split(bid: str) -> dict:
    from . import datastream
    row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}
    m = db.jload(row.get("measured"), {}) or {}
    h = m.get("history") or {}
    try:
        b = db.business(bid)
    except Exception:
        b = None
    stale = bool(b) and datastream.split_stale(b, m)
    pending = bool(b) and datastream.split_pending(b, m)

    def num(v: Any) -> int | None:
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    menus, labeled = num(h.get("menus")), num(h.get("labeled_rows"))
    from . import p34
    mu, lu = (0, 0) if stale else (p34._left_out(h, "menus", m), p34._left_out(h, "labeled_rows", m))
    return {"menus": None if menus is None else menus - mu, "labeled": None if labeled is None else labeled - lu,
            "menus_total": menus, "labeled_total": labeled, "menus_unsettled": mu, "labeled_unsettled": lu,
            "split": bool(mu or lu), "until": p34._left_until(h, m) if mu or lu else "", "pending": pending,
            "counted": "total" if pending else "settled"}


def _data_words(d: dict) -> str:
    def say(v: Any) -> str:
        return "?" if v is None else str(v)
    if d.get("pending"):
        return DATA_WORDS["data_pending"].format(menus=say(d.get("menus")), labeled=say(d.get("labeled")))
    if d.get("split"):
        mu = int(d.get("menus_unsettled") or 0)
        from . import unsettled
        until = d.get("until") or ""
        return DATA_WORDS["data_split" if mu else "data_split_rows"].format(
            menus=say(d.get("menus")), labeled=say(d.get("labeled")), mu=mu, lu=int(d.get("labeled_unsettled") or 0),
            s="" if mu == 1 else "s", until=unsettled.out_until(until, mu) if mu else
            until or unsettled.WORDS["until_none"])
    return DATA_WORDS["data"].format(menus=say(d.get("menus")), labeled=say(d.get("labeled")))


def no_scoring(b: dict, m: dict | None, row: dict | None, slow_until: float | None = None,
               f: dict | None = None) -> None:
    from . import orchestrator, p34, p34_context
    bid, now = b["id"], time.time()
    said = (WORDS["waited_out"].format(cid=(row or {}).get("id") or "—", until=_utc(slow_until)) if slow_until
            else reasons(row))
    if f is None and (record(b) or {}).get("fit_id"):
        f = db.q1("SELECT * FROM fits WHERE id=?", (record(b)["fit_id"],))
    try:
        lines = p34.why_lines(f, 4, states=False) if f and f.get("status") in ("done", "failed") else []
    except Exception:
        lines = []
    if lines and stopped_here(f):
        lines = [x for x in lines if not x.startswith("ended:")]
    if lines:
        said = f"{said} — P34 says: " + "; ".join(lines)
    cut = _unanswered(f, row) if stopped_here(f) else ""
    if cut:
        said = f"{said}; {cut}"
    data = _data_split(bid)
    menus_n, labeled = data["menus"], data["labeled"]
    seq = (m or {}).get("seq") or (record(b) or {}).get("seq")
    refused = _step_refusals(f)
    ctx_fails = ((row or {}).get("p34") or {}).get("failures")
    fails = {**refused, **(ctx_fails if isinstance(ctx_fails, dict) else {})}
    large = not slow_until and p34.only_too_large(fails)
    stuck = not slow_until and p34.no_growth_help(fails)
    on_data = not slow_until and _on_data(row, refused)
    eta = p34_context.settlement_eta(row, _steps_of(f)) if on_data and not stuck else None
    rec = {
        "state": "no_scoring", "menu_id": (m or {}).get("id"), "seq": seq, "context_id": (row or {}).get("id"),
        "at": now, "sig": p34_context.facts_sig(p34_context.facts(b)), "menus": menus_n, "labeled": labeled,
        "counted": data["counted"],
        "why": said[:600], **({"slow": True} if slow_until else {}), **_no_growth_rec(b, row, large, stuck),
        **({"eta": eta} if eta else {})}
    db.merge_meta(bid, p34_warmup=rec)
    side = not refused and _side_tries(db.business(bid) or b)[0] < P34_SIDE_TRIES and _p34_side(rec, row)
    text = WORDS["no_scoring_why"].format(reasons=said)
    orchestrator.set_stage(bid, "assemble", text[:200])
    orchestrator._first_menu_waits(
        db.business(bid) or b, text, WORDS["no_scoring_title"],
        WORDS["no_scoring_body_slow" if slow_until else "no_scoring_body_large" if large else
              "no_scoring_body_quantity" if stuck else "no_scoring_body_eta" if eta else
              "no_scoring_body_data" if on_data else "no_scoring_body_p34" if side else "no_scoring_body"].format(
            cid=(row or {}).get("id") or "—", seq=seq or "?", reasons=said, until=_utc(slow_until),
            remedy=p34.TOO_LARGE_REMEDY, menus=menus_n if menus_n is not None else "?",
            labeled=labeled if labeled is not None else "?", data=_data_words(data),
            tries=P34_SIDE_TRIES, hours=P34_SIDE_EVERY_S // 3600,
            wait=p34_context.eta_words(b, eta, ((row or {}).get("p34") or {}).get("refusal") or "") if eta else ""),
        list(OPTIONS))


def _steps_of(f: dict | None) -> list[dict]:
    from . import p34
    try:
        return list(p34._end(f).get("steps") or []) if f and f.get("id") else []
    except Exception:
        return []


def _step_refusals(f: dict | None) -> dict[str, str]:
    from . import p34
    return {p34._step_name(s): str(s.get("error_code")) for s in _steps_of(f) if p34._step_refused(s)}


def _on_data(row: dict | None, refused: dict[str, str]) -> bool:
    from . import p34
    doc = (row or {}).get("p34") or {}
    states = doc.get("states") if isinstance(doc.get("states"), dict) else {}
    errs = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    fails = doc.get("failures") if isinstance(doc.get("failures"), dict) else {}
    instant = {str(x) for x in doc.get("instant") or []}
    data = False
    for name in {*map(str, states), *refused}:
        if str(errs.get(name) or "") in p34.FITTED_ON_MENU or name in instant:
            continue
        if str(fails.get(name) or refused.get(name) or "") not in p34.MODEL_DATA_FAILURES:
            return False
        data = True
    return data


def _unanswered(f: dict | None, row: dict | None) -> str:
    from . import p34
    names = [p34._step_name(s) for s in _steps_of(f)
             if str(s.get("state") or "") in ("pending", *p34.STEP_STARTED) and not s.get("error_code")]
    if not names:
        return ""
    errs = ((row or {}).get("p34") or {}).get("errors")
    errs = errs if isinstance(errs, dict) else {}
    menu = [n for n in names if str(errs.get(n) or "") in p34.FITTED_ON_MENU]
    return WORDS["unanswered"].format(models=", ".join(names)) + (
        WORDS["unanswered_menu"].format(models=", ".join(menu)) if menu else "")


def _no_growth_rec(b: dict, row: dict | None, large: bool, stuck: bool) -> dict:
    if not stuck:
        return {}
    if large:
        return {"no_growth": True, "too_large": True}
    return {"no_growth": True, "lab": _lab_of(b, row)}


def _lab_of(b: dict, row: dict | None) -> str | None:
    from . import deep_step, p34_context
    try:
        was = (deep_step.context_history((row or {}).get("id")) or {}).get("labelling")
    except Exception:
        was = None
    return was or p34_context.labelling_now(b)


def _keep_lab(b: dict, rec: dict, lab: str) -> None:
    with db._write_lock:
        cur = record(db.business(b["id"]) or b)
        if cur and cur.get("state") == "no_scoring" and cur.get("at") == rec.get("at") and "lab" in cur \
                and not cur["lab"]:
            db.merge_meta(b["id"], p34_warmup={**cur, "lab": lab})


def holds(b: dict) -> bool:
    """The business waits for its warm-up's context (orchestrator._menu_gone: no menu is assembled meanwhile)."""
    rec = record(b)
    return bool(rec and rec.get("state") == "waiting")


def follows(rec: dict | None) -> bool:
    return bool(rec and rec.get("context_id") and (rec.get("state") == "waiting"
                                                   or (rec.get("state") == "no_scoring" and rec.get("slow"))))


def waiting_ids() -> list[str]:
    out = []
    for r in db.q("SELECT meta FROM businesses WHERE status!='archived' AND meta LIKE '%p34_warmup%'"):
        rec = (db.jload(r.get("meta"), {}) or {}).get("p34_warmup")
        if isinstance(rec, dict) and follows(rec):
            out.append(str(rec["context_id"]))
    return out


def on_context(b: dict, row: dict) -> None:
    try:
        n, last = _side_tries(b)
        if n and scoring(row) and float(row.get("created_at") or 0) > last:
            db.merge_meta(b["id"], p34_side_retry=None)
        rec = record(b)
        if not follows(rec) or rec.get("context_id") != row.get("id"):
            return
        from . import menus, orchestrator, p34_context
        cur = p34_context.get(row["id"]) or row
        if rec["state"] == "no_scoring":
            with orchestrator._gone_lock:
                b = db.business(b["id"]) or b
                rec = record(b)
                if not follows(rec) or rec.get("context_id") != row.get("id") or b.get("status") == "archived":
                    return
                models = scoring(cur)
                if models:
                    _try_again(b, WORDS["retry_ready"].format(cid=row["id"], models=", ".join(models)))
                elif over(cur):
                    from . import p34
                    fails = (cur.get("p34") or {}).get("failures")
                    large, stuck = p34.only_too_large(fails), p34.no_growth_help(fails)
                    eta = p34_context.settlement_eta(cur) if not stuck and _on_data(cur, {}) else None
                    db.merge_meta(b["id"], p34_warmup={**{k: v for k, v in rec.items() if k != "slow"},
                                                       **_no_growth_rec(b, cur, large, stuck),
                                                       **({"eta": eta} if eta else {})})
                    if stuck:
                        _say_no_growth(db.business(b["id"]) or b, cur, rec, large)
                    elif eta:
                        _say_eta(db.business(b["id"]) or b, cur, rec, eta)
            return
        with orchestrator._gone_lock:
            b = db.business(b["id"]) or b
            if not holds(b):
                return
            m = menus.get(rec.get("menu_id")) if rec.get("menu_id") else None
            if scoring(cur):
                verdict = ((mark_of(m) or {}).get("outcome") or {}).get("verdict") or WORDS["verdict_unanswered"]
                _scored(b, m or {"seq": rec.get("seq"), "id": rec.get("menu_id")}, verdict)
            elif over(cur):
                no_scoring(b, m, cur)
    except Exception as e:
        events.emit("error", f"following the warm-up's context failed: {e}", business_id=b.get("id"))


def _say_no_growth(b: dict, row: dict, rec: dict, large: bool) -> None:
    from . import p34
    said = reasons(row)
    data = _data_split(b["id"])
    menus_n, labeled = data["menus"], data["labeled"]
    _restate(b, said, WORDS["no_scoring_body_large" if large else "no_scoring_body_quantity"].format(
        cid=row.get("id") or "—", seq=rec.get("seq") or "?", reasons=said, remedy=p34.TOO_LARGE_REMEDY,
        menus=menus_n if menus_n is not None else "?", labeled=labeled if labeled is not None else "?",
        data=_data_words(data)))
    db.notify(b["id"], "warn", WORDS["no_growth_bell"].format(
        name=b.get("name") or b["id"], cid=row.get("id"), reasons=said,
        remedy=p34.TOO_LARGE_REMEDY if large else WORDS["quantity_remedy"]))


def _say_eta(b: dict, row: dict, rec: dict, eta: dict) -> None:
    from . import p34_context
    said = reasons(row)
    _restate(b, said, WORDS["no_scoring_body_eta"].format(
        cid=row.get("id") or "—", seq=rec.get("seq") or "?", reasons=said,
        wait=p34_context.eta_words(b, eta, (row.get("p34") or {}).get("refusal") or "")))


def _restate(b: dict, said: str, body: str) -> None:
    from . import orchestrator
    q = db.q1("SELECT id FROM tasks WHERE business_id=? AND list='question' AND status='open' AND title=? "
              "ORDER BY created_at DESC LIMIT 1", (b["id"], WORDS["no_scoring_title"]))
    if q:
        db.update("tasks", "id", q["id"], {"body": body, "updated_at": time.time()})
        events.state(b["id"], "tasks")
    cur = db.business(b["id"]) or b
    if cur.get("status") == "needs_user" and str(cur.get("status_reason") or "").startswith(
            WORDS["no_scoring_why"].split("{")[0]):
        orchestrator.set_status(b["id"], "needs_user", WORDS["no_scoring_why"].format(reasons=said))


def _grew(rec: dict, menus_n: int | None, labeled: int | None, settled: bool = False) -> str | None:
    """The data grew by GROWTH_SHARE since the NO SCORING record: its history menus or its rows with a known outcome (at least one more) — the words, else None."""
    out = []
    for key, now_v, label in (("menus", menus_n, DATA_WORDS["settled_menus"] if settled else "history menus"),
                              ("labeled", labeled, DATA_WORDS["settled_labeled"] if settled else
                               "rows with a known outcome")):
        was = rec.get(key)
        if was is None or now_v is None:
            continue
        need = max(1, int(math.ceil(GROWTH_SHARE * int(was) - 1e-9)))
        if int(now_v) - int(was) >= need:
            out.append(f"{label} {was} → {now_v}")
    return ", ".join(out) or None


def _p34_side(rec: dict, row: dict | None) -> bool:
    from . import p34
    doc = (row or {}).get("p34") or {}
    if any(k in rec for k in ("slow", "eta", "no_growth", "too_large", "lab")) or not row \
            or row.get("status") != "failed" or doc.get("status") != "failed":
        return False
    if doc.get("refused_on_data") or doc.get("unanswered_on_data") or doc.get("failures") or doc.get("verdicts"):
        return False
    errs = doc.get("errors") if isinstance(doc.get("errors"), dict) else {}
    if {str(e) for e in errs.values()} - {*MODEL_ERRORS, *p34.KEEP_ONLY_ERRORS, *p34.P34_SIDE_CODES}:
        return False
    return not (row.get("fit_id") and _step_refusals({"id": row["fit_id"]}))


def _side_tries(b: dict) -> tuple[int, float]:
    did = (b.get("meta") or {}).get("p34_side_retry") or {}
    return int(did.get("n") or 0), float(did.get("at") or 0)


def _p34_again(b: dict, rec: dict, now: float) -> bool:
    from . import orchestrator, p34_context
    b = db.business(b["id"]) or b
    n, last = _side_tries(b)
    if b.get("status") != "needs_user" or n >= P34_SIDE_TRIES or now - last < P34_SIDE_EVERY_S:
        return False
    row = p34_context.get(rec.get("context_id"))
    if not _p34_side(rec, row):
        return False
    since = max(float(rec.get("at") or now), float(row.get("polled_at") or 0))
    if not db.q1("SELECT 1 FROM p34_contexts WHERE created_at>? AND ready_at IS NOT NULL AND status!='failed' LIMIT 1",
                 (since,)):
        return False
    q = orchestrator.open_main_question(b["id"])
    if not q or q.get("title") != WORDS["no_scoring_title"]:
        return False
    db.merge_meta(b["id"], p34_side_retry={"n": n + 1, "at": now})
    return True


def tick(b: dict, now: float | None = None) -> None:
    rec = record(b)
    if not rec:
        return
    now = now or time.time()
    try:
        from . import orchestrator, p34_context
        if rec["state"] == "waiting" and now >= float(rec.get("until") or now):
            with orchestrator._gone_lock:
                b = db.business(b["id"]) or b
                if not holds(b):
                    return
                row = p34_context.get(rec.get("context_id")) if rec.get("context_id") else None
                if row and scoring(row):
                    return
                from . import menus
                m = menus.get(rec.get("menu_id")) if rec.get("menu_id") else None
                no_scoring(b, m, row or {"id": rec.get("context_id")}, slow_until=float(rec.get("until") or now))
            return
        if rec["state"] != "no_scoring" or b.get("status") == "archived":
            return
        from . import menus
        if menus.operating(b):
            with orchestrator._gone_lock:
                cur = record(db.business(b["id"]) or b)
                if cur and cur.get("state") == "no_scoring" and cur.get("at") == rec.get("at"):
                    db.merge_meta(b["id"], p34_warmup=None)
            return
        why = None
        if rec.get("sig") and p34_context.facts_sig(p34_context.facts(b)) != rec["sig"]:
            why = WORDS["retry_facts"]
        elif "lab" in rec and (lab := p34_context.labelling_now(b)):
            if not rec["lab"]:
                _keep_lab(b, rec, lab)
            elif lab != rec["lab"]:
                why = WORDS["retry_labels"]
        elif isinstance(rec.get("eta"), dict):
            due = p34_context.eta_due(b, rec["eta"], now)
            if due:
                why = WORDS["retry_eta"].format(what=p34_context.eta_due_words(b, rec["eta"], due))
        elif not (rec.get("too_large") or rec.get("no_growth")):
            settled = rec.get("counted") == "settled"
            d = _data_split(b["id"])
            grew = None if settled and d["pending"] else _grew(
                rec, *((d["menus"], d["labeled"]) if settled else (d["menus_total"], d["labeled_total"])),
                settled=settled and d["split"])
            if grew:
                why = WORDS["retry_growth"].format(what=grew)
            elif _p34_again(b, rec, now):
                why = WORDS["retry_p34"]
        if why:
            _try_again(b, why, now)
    except Exception as e:
        events.emit("error", f"the warm-up's tick failed: {e}", business_id=b.get("id"))


def _try_again(b: dict, why: str, now: float | None = None) -> None:
    from . import codex_runner, orchestrator
    now = now or time.time()
    said = WORDS["retry"].format(why=why)
    q = orchestrator.open_main_question(b["id"])
    ours = bool(q and q.get("title") == WORDS["no_scoring_title"] and codex_runner.claim(
        "UPDATE tasks SET status='answered', answer=?, answered_by=?, updated_at=? WHERE id=? AND status='open'",
        (said, APP, now, q["id"])))
    db.merge_meta(b["id"], p34_warmup=None)
    if not ours:
        return
    events.emit("supervisor", said, business_id=b["id"])
    events.state(b["id"], "tasks")
    if (db.business(b["id"]) or b)["status"] == "needs_user":
        orchestrator.resume(b["id"], f"{said[0].upper()}{said[1:]}.", who=APP)


def lane(b: dict) -> str | None:
    """The business's line while it warms up or waits for its warm-up's context (the robot's idle label and the state review read it), else None."""
    rec = record(b)
    if not rec:
        return None
    if rec["state"] == "warming":
        from . import p34
        f = db.q1("SELECT status FROM fits WHERE id=?", (rec.get("fit_id"),)) if rec.get("fit_id") else None
        return WORDS["lane_warming"].format(seq=rec.get("seq") or "?") if f and f["status"] in p34.LIVE else None
    if rec["state"] == "waiting":
        return WORDS["lane_waiting"].format(cid=rec.get("context_id") or "—", until=_utc(rec.get("until")))
    return None
