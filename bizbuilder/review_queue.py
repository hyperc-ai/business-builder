"""Background senior reviews wait for the business they will inspect."""
from __future__ import annotations

import hashlib
import json
import os
import time

from . import db, events

WRITERS = frozenset({
    "business_repair", "feature_improvement", "scheme", "research_execution", "exit", "instrument", "costs", "label_revision",
    "data_request", "data_monitor", "refresh_status", "market_merge", "maint_job", "data_cleanup", "improve",
})
WAIT = "waiting for rebuilds"
UNCHANGED = "the last successful review already covered these inputs"
OUTDATED = "outdated because the business changed during review"
WITHDRAWN = "the repair it was asked for was judged again first"


def blocker(bid: str) -> str:
    """Read only."""
    from . import business_change
    for r in db.q("SELECT kind, role, title, stage, meta FROM runs WHERE business_id=? "
                  "AND status IN ('queued','running') AND kind IN ('main','subtask') ORDER BY created_at", (bid,)):
        if r["kind"] == "main":
            meta = db.jload(r["meta"], {}) or {}
            if r["stage"] in ("monitor", "execute", "fit") and not any(
                    meta.get(k) for k in ("senior", "member", "steer")):
                continue
        elif r["role"] not in WRITERS:
            continue
        return r["title"] or r["role"] or "business setup"
    change = business_change.active(bid)
    if (change and change.get("entry_stage")
            and not (change["phases"].get("assemble") or {}).get("reported_at")):
        return f"business change #{change['seq']}"
    return ""


def wait(run: dict) -> str:
    from . import senior
    if run.get("business_id") and senior.auto_outcome_review(run):
        reason = blocker(run["business_id"])
        if reason:
            return f"{WAIT} · {reason}"
    return ""


def snapshot(b: dict) -> tuple[str, dict]:
    from . import contract, cost_structure, execution, instrument, labelling_basis, labels, line_items, scheme
    bid = b["id"]
    stamp = labels._basis_stamp(b)
    inst = instrument.current(bid) or {}
    active = execution.active_plan(bid) or {}
    root = os.path.realpath(b["folder"])
    files = {}
    for path in ("research/execution.md", contract.LINE_ITEM_FILE, line_items.CONFIG_FILE, labels.LABELS_FILE,
                 "exit/plan.json", "exit/repricer.py", "collectors/build_tables.py", "build_tables.py"):
        entry = labelling_basis._file(root, path, skip=False)
        if entry and entry[1]:
            real, st = entry
            files[path] = (labelling_basis._content(real, st)[0] if st.st_size <= labelling_basis.FILE_MAX
                           else (st.st_size, st.st_mtime_ns))
    material = {
        "scheme": (scheme.latest(bid) or {}).get("doc"),
        "instrument": {k: inst.get(k) for k in ("route", "params", "observations", "paragraph", "h_days",
                                                 "exit_policy", "line_items")},
        "costs": (cost_structure.current(bid) or {}).get("rows"),
        "exit": {k: active.get(k) for k in ("plan", "policy", "script")},
        "labels": stamp.get("labels_review_fp"), "files": files,
        "description": b.get("description"), "params": b.get("params"),
        "collectors": db.q("SELECT name, command FROM collectors WHERE business_id=? ORDER BY name", (bid,)),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest(), stamp


def repairs(meta: dict) -> list[dict]:
    own = [{"repair": meta["repair"], "round": meta.get("round")}] if meta.get("repair") else []
    return own + (meta.get("repairs") or [])


def merge(bid: str, request: dict, repair: dict | None = None) -> str | None:
    """Join a still-queued automatic request under the same lock used by claim."""
    from . import senior
    with db._write_lock:
        run = senior.active_review(bid)
        if not run or run["status"] != "queued" or not senior.auto_outcome_review(run):
            return None
        row = senior.review_row(senior.fix_of(run).get("review"))
        if not row or row["status"] != "queued":
            return None
        meta = db.jload(row["meta"], {})
        if "request" not in meta:
            meta["legacy_steer"] = meta.get("steer")
        old = meta.get("request") or {}
        combined = {**old, **request}
        if "due" in request:
            combined["due"] = {**old.get("due", {}), **request["due"]}
        if "audit" in old.get("due", {}):
            messages = [old["due"]["audit"], request.get("due", {}).get("audit", "")]
            if messages[1] in messages[0]:
                combined["due"]["audit"] = messages[0]
            elif messages[0] not in messages[1]:
                combined["due"]["audit"] = "; ".join(messages)[:senior.STEER_MAX]
            for key in ("audit_ids", "pending"):
                combined[key] = list(dict.fromkeys([*old.get(key, []), *request.get(key, [])]))
        meta["request"] = combined
        meta["triggers"] = list(dict.fromkeys([*meta.get("triggers", [row["trigger"]]), *request.get("due", {}),
                                                *(["collection"] if request.get("collectors") else []),
                                                *(["business_repair"] if repair else [])]))
        if repair and repair not in repairs(meta):
            meta["repairs"] = [*meta.get("repairs", []), repair]
        if db.jload(row["meta"], {}) != meta:
            meta["steer"] = instructions(meta)
            db.update("senior_reviews", "id", row["id"], {"meta": db.jdump(meta)})
            db.x("UPDATE runs SET meta=json_set(meta, '$.senior.steer', ?) WHERE id=? AND status='queued'",
                 (meta["steer"], run["id"]))
        return row["id"]


def leave(rev: str, case: int) -> bool:
    from . import codex_runner, senior
    with db._write_lock:
        row = senior.review_row(rev)
        run = db.q1("SELECT status FROM runs WHERE id=?", (row["run_id"],)) if row else None
        if not run or row["status"] != "queued" or run["status"] != "queued":
            return False
        meta = db.jload(row["meta"], {})
        meta["repairs"] = [c for c in meta.get("repairs") or [] if c["repair"] != case]
        if meta.get("repair") == case:
            for key in ("repair", "round", "legacy_steer", "steer"):
                meta.pop(key, None)
            meta["steer"] = instructions(meta)
        trigger = row["trigger"]
        if not repairs(meta):
            meta["triggers"] = [t for t in meta.get("triggers", [trigger]) if t != "business_repair"]
            if trigger == "business_repair":
                trigger = meta["triggers"][0] if meta["triggers"] else ""
        if trigger:
            db.update("senior_reviews", "id", rev, {"trigger": trigger, "meta": db.jdump(meta)})
            db.x("UPDATE runs SET meta=json_set(meta, '$.senior.steer', ?, '$.senior.trigger', ?) WHERE id=?",
                 (meta.get("steer"), trigger, row["run_id"]))
            return True
        codex_runner.claim_run(row["run_id"], ("queued",), "stopped", error=WITHDRAWN, ended_at=db.now())
    senior.after_review(None, WITHDRAWN, rev=rev)
    return True


def instructions(meta: dict) -> str:
    from . import labels, senior
    request = meta.get("request") or {}
    parts = [meta.get("legacy_steer") if request else meta.get("steer")]
    due = request.get("due") or {}
    if due:
        parts.append(labels._steer(due, [k for k in senior.AUTO_LABEL_TRIGGERS if k in due]))
    parts.append(request.get("collection_steer"))
    parts = [s for s in parts if s]
    if not parts:
        return ""
    text = "\n".join(parts)
    if len(text) <= senior.STEER_MAX:
        return text
    lines = [line for p in parts for line in senior._focus_off(p).splitlines() if line]
    room = (senior.STEER_MAX - len(lines) + 1) // len(lines)
    return "\n".join(line[:room] for line in lines)


def evidence(meta: dict) -> set[str]:
    """A new threshold, refusal, serious finding or quiet spell is material even when the business code has not changed."""
    req = meta.get("request") or {}
    keys = {*req.get("audit_ids", []), *req.get("pending", []), *req.get("collectors", [])}
    if req.get("refused_fit"):
        keys.add("refused:" + req["refused_fit"])
    for key in ("audit", "refused"):
        if key == "refused" and req.get("refused_fit"):
            continue
        if key in req.get("due", {}) and (key == "refused" or not (req.get("audit_ids") or req.get("pending"))):
            keys.add(key + ":" + hashlib.sha256(req["due"][key].encode()).hexdigest())
    if meta.get("legacy_steer") or not req:
        keys.add("legacy:" + hashlib.sha256((meta.get("legacy_steer") or meta.get("steer") or "").encode()).hexdigest())
    return keys


def covered(b: dict, fp: str, meta: dict) -> bool:
    last = b["meta"].get("senior_coverage") or {}
    return last.get("fingerprint") == fp and evidence(meta).issubset(last.get("evidence", []))


def already_reviewed(b: dict, request: dict) -> bool:
    """Skip unchanged repeats before enqueue."""
    last = b["meta"].get("senior_coverage")
    if not last or not evidence({"request": request}).issubset(last["evidence"]) or blocker(b["id"]):
        return False
    return snapshot(b)[0] == last["fingerprint"]


def claim(run: dict) -> dict | None:
    """Refresh the dossier just in time, then atomically recheck and take the run."""
    from . import codex_runner, senior
    bid = run["business_id"]
    fix = senior.fix_of(run)
    row = senior.review_row(fix.get("review"))
    b = db.business(bid)
    if run["status"] != "queued" or not b or not row or row["status"] != "queued" or row["run_id"] != run["id"]:
        return None
    if not b["started"] or b["status"] in ("paused", "archived", "budget", "resources") or blocker(bid):
        return None
    if not senior.sol_on():
        senior.after_review(run, senior.SOL_OFF_REVIEW)
        return None
    meta = db.jload(row["meta"], {})
    fp, _ = snapshot(b)
    duplicate = covered(b, fp, meta)
    cases = repairs(meta)
    if cases:
        from . import business_repair
        member = business_repair.directions(b)
        duplicate = False
    if not duplicate:
        d = senior.write_dossier(b, row["id"])
        fix.update(steer=instructions(meta), dossier=str(d))
        prompt = senior.review_prompt(b, d, fix)
        for case in cases:
            prompt += "\n" + business_repair.review_notes(b, case)
        current = db.business(bid)
        if not current or snapshot(current)[0] != fp:
            return None
    with db._write_lock:
        current = db.business(bid)
        if not current or any(current[k] != b[k] for k in ("started", "stage", "status")):
            return None
        if blocker(bid) or senior.review_row(row["id"]) != row or codex_runner.SHUTTING_DOWN.is_set():
            return None
        if cases:
            if business_repair.directions(current) != member:
                return None
            meta["repair_directions"] = member
        if duplicate:
            if not codex_runner.claim_run(run["id"], ("queued",), "stopped", error=UNCHANGED, ended_at=db.now()):
                return None
        else:
            if not codex_runner.claim_run(run["id"], ("queued",), "running", started_at=db.now(),
                                          prompt=prompt, stage=b["stage"], meta={"senior": fix}):
                return None
            meta.update(dossier=str(d), steer=fix["steer"], fingerprint=fp)
            db.update("senior_reviews", "id", row["id"], {"meta": db.jdump(meta), "stage": b["stage"]})
            return db.q1("SELECT * FROM runs WHERE id=?", (run["id"],))
    senior.after_review(None, UNCHANGED, rev=row["id"])
    return None


def complete(bid: str, meta: dict, stamp: dict, now: float) -> None:
    """Only called by the winner of after_review's successful completion."""
    from . import collector_review, labels
    with db._write_lock:
        b = db.business(bid)
        if not b:
            return
        old = b["meta"].get("senior_coverage") or {}
        seen = old.get("evidence", []) if old.get("fingerprint") == meta["fingerprint"] else []
        db.merge_meta(bid, senior_coverage={"fingerprint": meta["fingerprint"], "at": now,
                                            "evidence": list(dict.fromkeys([*sorted(evidence(meta)), *seen]))[:128]})
    req = meta.get("request") or {}
    if req.get("due") or any(t not in ("collection", "business_repair") for t in meta.get("triggers", [])):
        labels.complete_review(bid, req, stamp, now)
    collectors = req.get("collectors") or meta.get("collectors")
    if collectors:
        collector_review.complete_review(bid, collectors, now)


def upgrade_queued() -> None:
    """Convert unstarted legacy jobs in place."""
    from . import collector_review, senior
    with db._write_lock:
        for r in db.q("SELECT * FROM runs WHERE role='senior_review' AND status='queued' AND started_at IS NULL"):
            if not senior.auto_outcome_review(r):
                continue
            row = senior.review_row(senior.fix_of(r).get("review"))
            if not row or row["run_id"] != r["id"] or row["status"] != "queued":
                continue
            meta = db.jload(row["meta"], {})
            b = db.business(r["business_id"])
            if meta.get("deferred") or not b:
                continue
            collection = row["trigger"] == senior.COLLECTION_TRIGGER
            clock = collector_review.AT if collection else "labels_review_auto_at"
            old = b["meta"].get(clock)
            if old and 0 <= row["created_at"] - float(old) < 300:
                patch = {clock: None}
                if collection:
                    keys = meta.get("collectors") or []
                    patch[collector_review.SEEN] = [k for k in b["meta"].get(collector_review.SEEN, []) if k not in keys]
                db.merge_meta(b["id"], **patch)
            meta.update(deferred=True, legacy_steer=meta.get("steer"))
            db.update("senior_reviews", "id", row["id"], {"meta": db.jdump(meta)})


def reconsider(row: dict) -> None:
    """Retain the original reasons across restarts and capacity refusals."""
    from . import labels
    again = {"id": row["id"], "after": time.time() + labels.AUTO_REVIEW_RETRY_S}
    db.merge_meta(row["business_id"], senior_recheck=again)
    if not db.jload(row["meta"], {}).get("retry_of"):
        retry(row["business_id"], again)


def retry(bid: str, reminder: dict) -> None:
    from . import labels, senior
    row = senior.review_row(reminder["id"])
    b = db.business(bid)
    if not b or not row or row["business_id"] != bid:
        return
    meta = db.jload(row["meta"], {})
    if not meta.get("outdated"):
        return
    trigger = row["trigger"]
    if repairs(meta):
        meta["triggers"] = [t for t in meta.get("triggers", [trigger]) if t != "business_repair"]
        if trigger == "business_repair":
            meta.pop("legacy_steer", None)
            trigger, meta["steer"] = meta["triggers"][0], instructions(meta)
    last = b["meta"].get("senior_coverage") or {}
    if last.get("at", 0) > row["ended_at"] and evidence(meta).issubset(last.get("evidence", [])):
        db.merge_meta(bid, senior_recheck=None)
        return
    db.merge_meta(bid, senior_recheck={**reminder, "after": time.time() + labels.AUTO_REVIEW_RETRY_S})
    keep = {k: meta[k] for k in ("request", "triggers", "collectors", "legacy_steer") if k in meta}
    try:
        if not (meta.get("request") and merge(bid, meta["request"])):
            senior.start_review(bid, trigger=trigger, steer=meta.get("steer"), auto=True, hand=False,
                                meta={**keep, "retry_of": row["id"]})
    except senior.Refused:
        return
    db.merge_meta(bid, senior_recheck=None)


def retry_due(now: float) -> None:
    for b in db.q("SELECT id, json_extract(meta, '$.senior_recheck') AS reminder FROM businesses "
                  "WHERE started=1 AND status='running' AND json_extract(meta, '$.senior_recheck.after')<=?", (now,)):
        try:
            retry(b["id"], db.jload(b["reminder"], {}))
        except Exception as exc:
            events.emit("error", f"rechecking outdated review failed: {type(exc).__name__}", business_id=b["id"])
