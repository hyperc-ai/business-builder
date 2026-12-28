from __future__ import annotations

import json
import re
import time
from typing import Any

from . import db, events

SETTING = "routine_model"
RUNS_SETTING = "routine_model_runs"
RUNS = {"refresh": ("refresh",), "operate": ("refresh", "operate"), "menus": ("refresh", "operate", "menu"),
        "all": ("refresh", "operate", "menu", "memory")}
RUNS_DEFAULT = "refresh"
FAILURES = 2
FALLBACK_S = 36 * 3600
FAILED_WITHIN_S = 7 * 86400
OWN_MENUS = ("member", "first", "stage")
GOES_ON = re.compile(r"( · (retry|resumed after a (?:restart|memory stop)|resumed|nudged|continued|compacted))+$")
FOLLOWS = re.compile(r"^Re-read documentation$| · (retry|resumed after a (?:restart|memory stop)|resumed|nudged|continued|"
                     r"compacted|continue|validate again)$")
SUFFIX = r"( · (retry|resumed after a (?:restart|memory stop)|nudged|continued|compacted))*"
RECORD_HEADS = ("record the scheme (`hcb scheme schema`", "Also: this business has no market summary yet",
                "COST STRUCTURE: none is recorded", "COST STRUCTURE CHECK (every",
                "Also: no instrument is recorded for this business")
CHECK_HEADS = ("P34's plausibility check of the latest fit", "The goods check of ")
STALLED = "stalled:"

WORDS = {
    "label": "Robot model for routine runs",
    "tip": "A cheaper robot model for work that repeats one procedure: the daily data check, Operate, scheduled menus "
           "and the memory upkeep. Building, labels, Execute, your own requests and senior reviews never use it",
    "off": "The same model as every other run",
    "hint": "A business with a robot model of its own keeps it. After two failed runs in a row a business goes back to "
            "its usual model for a day and a half.",
    "runs_label": "Which routine runs use it",
    "runs_tip": "Start with the daily data checks; add the next kind once the last one worked as well as before",
    "run_uses": "This routine run uses {label}.",
    "fell_back": "{label} failed {n} routine runs in a row here: this business's routine runs use {main} until {until}.",
    "refused": "{label} is not available to this workspace ({why}): this business's routine runs use its usual model until "
               "{until}{again}.",
    "again": ", and this one goes again",
    "not_dsh": "runs only on Codex, where a run costs more — not used for routine runs while DeepSeek Harness is on",
}
RUNS_WORDS = {"refresh": "Daily data checks", "operate": "Data checks and Operate",
              "menus": "Data checks, Operate and scheduled menus", "all": "All of them, with the memory upkeep"}


def _meta(run: dict | None) -> dict:
    m = (run or {}).get("meta")
    m = m if isinstance(m, dict) else db.jload(m, {})
    return m if isinstance(m, dict) else {}


def setting() -> str:
    return str(db.get_setting(SETTING, "") or "")


def scope() -> tuple[str, ...]:
    return RUNS.get(str(db.get_setting(RUNS_SETTING, RUNS_DEFAULT) or ""), RUNS[RUNS_DEFAULT])


def _asked_for(m: dict, run: dict) -> bool:
    from . import pacing
    return bool(m.get("model_pin") or m.get("effort_pin") or m.get("senior") or pacing.is_member_run(run))


def kind_of(run: dict | None) -> str | None:
    from . import prompts, robot_models
    if not isinstance(run, dict):
        return None
    m = _meta(run)
    if _asked_for(m, run):
        return None
    title = str(run.get("title") or "")
    if run.get("kind") == "subtask":
        if m.get("ram_repair") or not (m.get("offpeak") or GOES_ON.search(title)):
            return None
        return {"refresh_status": None if m.get("asks") else "refresh", "memory": "memory"}.get(run.get("role") or "")
    if run.get("kind") != "main":
        return None
    if run.get("stage") == "monitor" and re.fullmatch(re.escape(prompts.STAGE_TITLES["monitor"]) + SUFFIX, title):
        return "operate"
    return "menu" if robot_models.ROUTINE_MENU_TITLE.fullmatch(title) else None


def carries(prompt: str | None) -> str | None:
    """Work that needs judgment, by a prompt's own words: what its run was queued with, and — a run that started — what codex_runner attached to it (the answers, the notes, a change's block)."""
    from . import answer_router, business_change, codex_runner, prompts, senior, watch
    p = prompt or ""
    if senior.REVIEW_NOTE in p or senior.HANDOFF_NOTE in p:
        return "a senior robot's findings"
    if prompts.NOTES_HEADER in p or answer_router.DELIVER_HEAD in p or \
            any(watch.steer_text(x) for x in p.split(codex_runner.ASKED_NOW)) or \
            any(f"\n{h}\n" in p for h in prompts.ANSWERS_HEADS):
        return "the member's words"
    if business_change.MARKER.split("{", 1)[0] in p:
        return "a business change"
    if any(h in p for h in CHECK_HEADS):
        return "a check's finding"
    return "something to record" if any(h in p for h in RECORD_HEADS) else None


def needs_judgment(run: dict, kind: str) -> str | None:
    from . import answer_router, business_change
    bid = run.get("business_id")
    if (why := carries(run.get("prompt"))) or kind not in ("operate", "menu"):
        return why
    if business_change.running(bid):
        return "a business change"
    if db.q1("SELECT 1 FROM robot_notes WHERE business_id=? AND status='pending' LIMIT 1", (bid,)) or any(
            answer_router.deliverable(r, run.get("id")) for r in answer_router._deliverable_rows(bid, time.time())):
        return "the member's words"
    return "the member's own menu" if kind == "menu" and _own_menu(bid, run.get("title")) else None


def _own_menu(bid: str | None, title: str | None, q=None) -> bool:
    seq = str(title or "").split(" · ", 1)[0].rpartition("#")[2]
    m = (q or db.q)("SELECT trigger FROM menus WHERE business_id=? AND seq=?", (bid, int(seq) if seq.isdigit() else 0))
    return bool(m) and (m[0].get("trigger") or "") in OWN_MENUS


def _before(run: dict) -> dict | None:
    if run.get("thread_id"):
        return db.q1("SELECT title, meta FROM runs WHERE business_id=? AND thread_id=? AND id!=? AND started_at IS NOT NULL "
                     "ORDER BY started_at DESC LIMIT 1", (run.get("business_id"), run["thread_id"], run.get("id") or ""))
    r = db.q1("SELECT title, meta FROM runs WHERE business_id=? AND kind=? AND COALESCE(role,'')=? AND id!=? AND "
              "status!='queued' AND created_at<=? ORDER BY created_at DESC LIMIT 1",
              (run.get("business_id"), run.get("kind"), run.get("role") or "", run.get("id") or "",
               float(run.get("created_at") or time.time())))
    return r if r and GOES_ON.sub("", r["title"] or "") == GOES_ON.sub("", str(run.get("title") or "")) else None


def failing(bid: str | None, model: str, now: float | None = None) -> float | None:
    """Until when this business's routine runs keep off `model`: its last FAILURES finished ones failed, or fell silent and were stopped for it."""
    now = time.time() if now is None else now
    rows = db.q("SELECT status, ended_at FROM runs WHERE business_id=? AND ended_at>? AND (status IN ('done','failed') "
                "OR (status='stopped' AND error LIKE ?)) "
                "AND json_extract(CASE WHEN json_valid(meta) THEN meta END, '$.routine.model')=? "
                "ORDER BY ended_at DESC LIMIT ?", (bid, now - FAILED_WITHIN_S, STALLED + "%", model, FAILURES))
    if len(rows) < FAILURES or any(r["status"] == "done" for r in rows):
        return None
    until = float(rows[0]["ended_at"]) + FALLBACK_S
    return until if until > now else None


def runs_here(model: str) -> bool:
    """The workspace's harness runs this model itself (a model DSH does not know would go to Codex)."""
    from . import runtimes
    return runtimes.setting("hyperc_harness") != "dsh" or model in runtimes.DSH_MODELS


def _launches(model: str) -> bool:
    """…and it starts now: on Codex, only a model its catalogue holds (else the launch is refused)."""
    from . import codex_runner, runtimes
    return runs_here(model) and (runtimes.setting("hyperc_harness") == "dsh" or model in codex_runner.catalog_slugs())


def pick(run: dict | None, b: dict | None) -> dict | None:
    try:
        want = setting()
        if not want or not b or not isinstance(run, dict):
            return None
        if _asked_for(_meta(run), run):
            return None
        kind, went = kind_of(run), None
        if FOLLOWS.search(str(run.get("title") or "")):
            went = _meta(_before(run)).get("routine") or {}
            kind = went.get("kind") or kind
        if kind not in scope() or (b.get("meta") or {}).get("robot_model"):
            return None
        from . import robot_models
        if not robot_models.is_offered(want) or not _launches(want) or want == robot_models.business_model(b):
            return None
        why = "it goes on with a run on the usual model" if went is not None and went.get("model") != want else \
            needs_judgment(run, kind)
        if why:
            return {"model": None, "kind": kind, "kept": why}
        no = (b.get("meta") or {}).get("routine_refused") or {}
        until = failing(b["id"], want) or (float(no.get("until") or 0) if no.get("model") == want else 0)
        return {"model": None, "wanted": want, "kind": kind, "until": until} if until > time.time() else \
            {"model": want, "kind": kind}
    except Exception as e:
        events.emit("error", f"choosing the routine model failed: {e}", business_id=(b or {}).get("id"))
        return None


def note(run: dict, b: dict | None, got: dict | None, main: str) -> None:
    if not got or not run.get("id") or not b:
        return
    from . import robot_models
    if got["model"] or got.get("kept"):
        with db._write_lock:
            db.x("UPDATE runs SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.routine', "
                 "json(?)) WHERE id=?", (json.dumps({k: got[k] for k in ("model", "kind", "kept") if k in got}), run["id"]))
        if got["model"]:
            events.emit("system", WORDS["run_uses"].format(label=robot_models.label(got["model"])), run_id=run["id"],
                        business_id=b["id"])
        return
    until = float(got["until"])
    if float((b.get("meta") or {}).get("routine_model_off") or 0) >= until - 1:
        return
    db.merge_meta(b["id"], routine_model_off=until)
    events.emit("system", WORDS["fell_back"].format(
        label=robot_models.label(got["wanted"]), n=FAILURES, main=robot_models.label(main), until=_utc(until)),
        run_id=run["id"], business_id=b["id"])


def _utc(t: float) -> str:
    return time.strftime("%a %H:%M UTC", time.gmtime(t))


def refused(run_id: str) -> bool:
    """A run ended because its robot model cannot run here (a plan that does not cover it, a harness that does not know it)."""
    from . import codex_runner, orchestrator, robot_models
    run = db.q1("SELECT * FROM runs WHERE id=?", (run_id,)) or {}
    model, b = (_meta(run).get("routine") or {}).get("model"), db.business(run.get("business_id") or "")
    if not model or not b:
        return False
    until = time.time() + FALLBACK_S
    db.merge_meta(b["id"], routine_refused={"model": model, "until": until}, routine_model_off=until)
    again = None
    if not run.get("signal"):
        b, title = db.business(b["id"]), GOES_ON.sub("", run.get("title") or "") + " · retry"
        task = orchestrator.without_run_blocks(codex_runner.with_task(run))
        again = orchestrator.queue_main(b, task, title=title) if run["kind"] == "main" else \
            orchestrator.queue_subtask(b, run["role"], title, task, meta={k: v for k, v in _meta(run).items() if k in (
                "offpeak", "asks", "found")})
    events.emit("system", WORDS["refused"].format(
        label=robot_models.label(model), why=(run.get("error") or "")[:160], until=_utc(until),
        again=WORDS["again"] if again else ""), run_id=run_id, business_id=b["id"])
    return True



def settings_refusal(key: str, value: Any) -> tuple[int, str] | None:
    from . import robot_models
    if key == RUNS_SETTING:
        return None if isinstance(value, str) and value in RUNS else (422, f"{key} must be one of {list(RUNS)}")
    if value == "":
        return None
    if (r := robot_models.settings_refusal("exec_model", value)) is not None:
        return r[0], r[1].replace("exec_model", key)
    return None if runs_here(value) else (409, f"{robot_models.label(value)} {WORDS['not_dsh']}")


def view() -> dict | None:
    """The Settings card's two selects (robot_models.view) — None while there is nothing to choose: no second main model is offered that this workspace's harness runs, and none is set."""
    from . import robot_models
    want, main = setting(), robot_models.install_model()
    want = "" if want == main else want
    opts = [o for o in robot_models.choices("main") if o["value"] != main]
    for o in opts:
        if not o["disabled"] and not runs_here(o["value"]):
            o.update(disabled=True, why=WORDS["not_dsh"])
    if not want and not any(not o["disabled"] for o in opts):
        return None
    off = {"value": "", "label": WORDS["off"], "disabled": False, "why": "", "detail": "", "long_call": None}
    if want and not any(o["value"] == want for o in opts):
        opts.append({**off, "value": want, "disabled": True, "why": robot_models.WORDS["not_available"],
                     "label": robot_models.WORDS["option_off"].format(label=robot_models.label(want),
                                                                      why=robot_models.WORDS["not_available"])})
    runs = str(db.get_setting(RUNS_SETTING, RUNS_DEFAULT) or RUNS_DEFAULT)
    return {"model": {"label": WORDS["label"], "tip": WORDS["tip"], "hint": WORDS["hint"], "value": want,
                      "options": [off, *opts]},
            "runs": {"label": WORDS["runs_label"], "tip": WORDS["runs_tip"], "hint": "",
                     "value": runs if runs in RUNS else RUNS_DEFAULT,
                     "options": [{"value": k, "label": RUNS_WORDS[k], "disabled": False} for k in RUNS]}}



CODE_FILE = re.compile(r"\.(py|sh|sql|js|ts|ipynb)\b")
NOT_OK = re.compile(r"^P34 validate[^\n]*?: NOT ok")


def _work(r: dict, q, kind: str | None = None) -> str | None:
    """The kind of routine work a run was — by its row, or `kind` for one that goes on with another — or None: it is none, or it carries what the routine model would not have been given."""
    ran = _meta(r).get("routine") or {}
    kind = kind or ran.get("kind") or kind_of(r)
    if not kind or ran.get("model"):
        return kind
    prompt = (q("SELECT prompt FROM runs WHERE id=?", (r["id"],)) or [{}])[0].get("prompt")
    return None if ran.get("kept") or carries(prompt) or (
        kind == "menu" and _own_menu(r["business_id"], r["title"], q)) else kind


def _first(r: dict, q) -> dict | None:
    """The run a follow-up goes on with, whatever became of it: its conversation's newest earlier one with a title of its own, else the oldest."""
    rows = q("SELECT id, business_id, kind, role, title, stage, meta FROM runs WHERE business_id=? AND thread_id=? AND id!=? "
             "AND created_at<=? AND started_at IS NOT NULL ORDER BY created_at DESC LIMIT 50",
             (r["business_id"], r["thread_id"], r["id"], r["created_at"])) if r["thread_id"] else []
    return next((x for x in rows if not FOLLOWS.search(x["title"] or "")), rows[-1] if rows else None)


def report(since: float, until: float | None = None, q=None) -> list[dict]:
    from . import orchestrator
    q = q or db.q
    until = time.time() if until is None else until
    ends = orchestrator.HANDOFF_ERRORS
    rows = q("SELECT id, business_id, kind, role, title, stage, status, error, model, meta, thread_id, created_at, tokens_in, "
             "tokens_cached, tokens_out, cost_usd FROM runs WHERE ended_at>=? AND ended_at<? AND started_at IS NOT NULL AND "
             "COALESCE(NULLIF(runtime,''),'hyperc')='hyperc' AND (status IN ('done','failed') OR (status='stopped' AND "
             f"(error LIKE ? OR error IN ({','.join('?' * len(ends))})))) ORDER BY created_at",
             (since, until, STALLED + "%", *ends))
    out: dict[tuple, dict] = {}
    was: dict[tuple, str | None] = {}
    for r in rows:
        ran, key = _meta(r).get("routine") or {}, (r["business_id"], GOES_ON.sub("", r["title"] or ""))
        goes_on = not ran.get("model") and FOLLOWS.search(r["title"] or "")
        first = _first(r, q) if goes_on else None
        if first or (goes_on and key in was):
            work = _work(first, q) if first else was[key]
            kind = work and _work(r, q, work)
        else:
            kind = _work(r, q)
        was[key] = kind
        if not kind:
            continue
        g = out.setdefault((kind, r["model"] or "?"), {
            "kind": kind, "model": r["model"] or "?", "runs": 0, "done": 0, "failed": 0, "handed": 0, "retries": 0,
            "routine": 0, "edited": 0, "invalid": 0, "cost": 0.0, "tokens_in": 0, "tokens_cached": 0, "tokens_out": 0})
        g["runs"] += 1
        g["done" if r["status"] == "done" else "handed" if r["error"] in ends else "failed"] += 1
        g["routine"] += ran.get("model") == r["model"]
        g["retries"] += " · retry" in (r["title"] or "")
        g["cost"] += float(r["cost_usd"] or 0)
        for k in ("tokens_in", "tokens_cached", "tokens_out"):
            g[k] += int(r[k] or 0)
        evs = q("SELECT kind, substr(text, 1, 400) text FROM events WHERE run_id=? AND (kind='file_change' OR "
                "(kind='tool' AND text LIKE 'P34 validate%'))", (r["id"],))
        g["edited"] += any(e["kind"] == "file_change" and CODE_FILE.search(e["text"] or "") for e in evs)
        g["invalid"] += sum(1 for e in evs if e["kind"] == "tool" and NOT_OK.match(e["text"] or ""))
    for g in out.values():
        g["cost_per_done"] = g["cost"] / g["done"] if g["done"] else None
        g["cached_share"] = g["tokens_cached"] / g["tokens_in"] if g["tokens_in"] else None
        g["out_per_run"] = g["tokens_out"] / g["runs"]
    return [out[k] for k in sorted(out, key=lambda k: (RUNS["all"].index(k[0]), k[1]))]


def usual(rows: list[dict], kind: str) -> dict | None:
    """The report's row to compare a kind's models with: the model most of its runs used as their usual one — never the routine model, however many runs it has by now."""
    own = [g for g in rows if g["kind"] == kind and 2 * g["routine"] <= g["runs"]]
    return max(own, key=lambda g: g["runs"], default=None)
