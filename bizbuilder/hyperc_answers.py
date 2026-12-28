"""The HyperC team's answers to a business's escalations: standing context for its robots, forgotten over time."""
from __future__ import annotations

import datetime as dt
import hashlib
import pathlib
import time

from . import db, events

CONTEXT_FILE = "HYPERC_ANSWERS.md"
ARCHIVE_FILE = "research/hyperc-answers-archive.md"
ANSWER_CHARS = 1500
ROBOT_KINDS = ("main", "subtask", "publish", "monitor")


def rules() -> tuple[float, int]:
    from . import cleanup
    return float(cleanup.setting("escalation_answer_days")), int(cleanup.setting("escalation_answers_max"))


def _day(ts: float | None) -> str:
    return dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).strftime("%Y-%m-%d") if ts else "?"


def arrived(e: dict) -> float:
    """When this app received the answer (older entries: when the team answered, else when it escalated)."""
    return float(e.get("received_at") or e.get("answered_at") or e.get("at") or 0)


def answered(b: dict) -> list[dict]:
    """The business's escalations that carry an answer, newest arrival first."""
    es = [e for e in b["meta"].get("escalations") or [] if (e.get("answer") or "").strip()]
    return sorted(es, key=arrived, reverse=True)


def split(b: dict, now: float | None = None) -> tuple[list[dict], list[dict]]:
    """(active, archived) answers right now — computed, so a run starting before the archive pass sees the same set the pass will leave."""
    now = now or time.time()
    days, most = rules()
    active, archived = [], []
    for e in answered(b):
        if e.get("archived_at") or now - arrived(e) > days * 86400 or len(active) >= most:
            archived.append(e)
        else:
            active.append(e)
    return active, archived


def _why(e: dict, now: float, days: float, most: int, rank: int) -> str:
    if now - arrived(e) > days * 86400:
        return f"older than {days:g} days"
    return f"beyond the newest {most}" if rank >= most else "archived"


def archive_due(now: float | None = None, dry: bool = False) -> list[dict]:
    now = now or time.time()
    days, most = rules()
    out = []
    for b in db.businesses(include_archived=True):
        es = b["meta"].get("escalations") or []
        if not any((e.get("answer") or "").strip() and not e.get("archived_at") for e in es):
            continue
        with db._write_lock:
            cur = db.business(b["id"])
            es = [dict(e) for e in cur["meta"].get("escalations") or []]
            live = sorted((e for e in es if (e.get("answer") or "").strip() and not e.get("archived_at")),
                          key=arrived, reverse=True)
            due = [(e, _why(e, now, days, most, i)) for i, e in enumerate(live)
                   if now - arrived(e) > days * 86400 or i >= most]
            if not due:
                continue
            for e, why in due:
                out.append({"business_id": b["id"], "id": e.get("id"), "fit": e.get("fit"), "why": why})
            if dry:
                continue
            for e, why in due:
                e.update(archived_at=now, archived_why=why)
            db.merge_meta(b["id"], escalations=es)
        for e, why in due:
            events.emit("supervisor", f"The HyperC team's answer about fit {e.get('fit')} left the robots' context "
                        f"({why}); it stays in {ARCHIVE_FILE}", business_id=b["id"])
        write_files(db.business(b["id"]))
        events.state(b["id"], "business")
    return out


def forget(bid: str, eid: str) -> bool:
    """The member takes one answer out of the robots' context now (archived, never deleted)."""
    with db._write_lock:
        b = db.business(bid)
        es = [dict(e) for e in (b["meta"].get("escalations") or [])] if b else []
        hit = next((e for e in es if e.get("id") == eid and (e.get("answer") or "").strip() and not e.get("archived_at")),
                   None)
        if not hit:
            return False
        hit.update(archived_at=time.time(), archived_why="forgotten by the member")
        db.merge_meta(bid, escalations=es)
    events.emit("user", f"forgot the HyperC team's answer about fit {hit.get('fit')} — it left the robots' context",
                business_id=bid)
    write_files(db.business(bid))
    events.state(bid, "business")
    return True


def received(bid: str) -> None:
    """orchestrator.sync_escalations recorded new answers: the folder's files follow."""
    b = db.business(bid)
    if b:
        write_files(b)



def _entry_md(e: dict, until: float | None, *, limit: int | None = None) -> str:
    text = (e.get("answer") or "").strip()
    if limit and len(text) > limit:
        text = text[:limit] + f"… (the full answer is in {CONTEXT_FILE})"
    head = (f"About P34 fit `{e.get('fit') or '?'}` — escalated {_day(e.get('at'))}, answered "
            f"{_day(e.get('answered_at') or arrived(e))}")
    head += f", in your context until {_day(until)}" if until else (
        f", archived {_day(e.get('archived_at'))} ({e.get('archived_why') or 'archived'})" if e.get("archived_at") else "")
    return head + ":\n> " + text.replace("\n", "\n> ")


def write_files(b: dict) -> None:
    try:
        folder = pathlib.Path(b["folder"])
        if not folder.is_dir():
            return
        active, archived = split(b)
        days, most = rules()
        ctx = folder / CONTEXT_FILE
        if active:
            ctx.write_text(
                "# The HyperC team's answers to this business's escalations\n\n"
                "Written by the app — do not edit (it is rewritten whenever an answer arrives or expires). They are "
                "the team's word on failures you escalated: take them into account, and they override your own "
                f"diagnosis of the same failure. Each one stays here for {days:g} days after it arrived, at most "
                f"{most} at a time; older ones move to `{ARCHIVE_FILE}`.\n\n"
                + "\n\n".join(f"{i}. " + _entry_md(e, arrived(e) + days * 86400) for i, e in enumerate(active, 1))
                + "\n")
        elif ctx.exists():
            ctx.unlink()
        if archived:
            arc = folder / ARCHIVE_FILE
            arc.parent.mkdir(parents=True, exist_ok=True)
            arc.write_text("# Archived answers of the HyperC team (no longer in your context)\n\n"
                           "Written by the app. These answers expired or were forgotten: they may no longer apply. "
                           "Look here only when the same failure comes back.\n\n"
                           + "\n\n".join("- " + _entry_md(e, None) for e in archived) + "\n")
    except OSError as e:
        events.emit("error", f"writing {CONTEXT_FILE} failed: {e}", business_id=b["id"])


def _quoted(e: dict, prompt: str) -> bool:
    head = " ".join((e.get("answer") or "").split())[:120]
    return bool(head) and head in " ".join((prompt or "").split())


def _hash(active: list[dict]) -> str:
    return hashlib.sha256("\x1e".join(f"{e.get('id')}\x1f{e.get('answer')}" for e in active).encode()).hexdigest()[:16]


def _seen_by_thread(thread_id: str | None, exclude_run: str) -> dict | None:
    """What the conversation last saw of the answers (runs.meta.hyperc_answers of its latest run that carried the block), or None for a new conversation."""
    if not thread_id:
        return None
    for r in db.q("SELECT meta FROM runs WHERE thread_id=? AND id!=? ORDER BY created_at DESC LIMIT 50",
                  (thread_id, exclude_run)):
        seen = (db.jload(r["meta"], {}) or {}).get("hyperc_answers")
        if seen is not None:
            return seen
    return None


def block(b: dict, seen: dict | None, prompt: str = "") -> tuple[str, dict]:
    """The prompt block for a run, and what to record that it saw."""
    active, archived = split(b)
    ids = [e.get("id") for e in active]
    rec = {"ids": ids, "hash": _hash(active)}
    retired = [e for e in archived if seen and e.get("id") in (seen.get("ids") or [])]
    if not active and not retired:
        return "", rec
    days, _most = rules()
    if seen is not None and seen.get("hash") == rec["hash"]:
        n = len(active)
        return (f"\n\n(The HyperC team's {n} answer{'s' if n != 1 else ''} to this business's escalations "
                f"{'are' if n != 1 else 'is'} unchanged since you last read {'them' if n != 1 else 'it'} — "
                f"`{CONTEXT_FILE}`.)"), rec
    out = []
    if active:
        out.append("## The HyperC team's answers (your context while they are current)\n"
                   "HyperC staff answered escalations of this business. Take them into account; they override your "
                   f"own diagnosis of the same failure. Also in `{CONTEXT_FILE}`.\n"
                   + "\n".join(f"{i}. " + (f"About P34 fit `{e.get('fit') or '?'}` — quoted above, current until "
                                            f"{_day(arrived(e) + days * 86400)}." if _quoted(e, prompt) else
                                            _entry_md(e, arrived(e) + days * 86400, limit=ANSWER_CHARS))
                               for i, e in enumerate(active, 1)))
    if retired:
        out.append("No longer current — these answers were archived and should not guide you any more (unless the "
                   f"same failure comes back; `{ARCHIVE_FILE}`): "
                   + "; ".join(f"fit `{e.get('fit')}` ({e.get('archived_why') or 'archived'})" for e in retired) + ".")
    return "\n\n" + "\n\n".join(out), rec


def attach(run: dict, b: dict | None) -> dict:
    """codex_runner._start: add the business's current HyperC answers to a robot run's prompt (and record on the run what it saw)."""
    try:
        if not b or run.get("kind") not in ROBOT_KINDS or (run.get("meta") and "hyperc_answers" in
                                                            (db.jload(run["meta"], {}) or {})):
            return run
        text, rec = block(b, _seen_by_thread(run.get("thread_id"), run["id"]), run.get("prompt") or "")
        meta = db.jload(run.get("meta"), {}) or {}
        meta["hyperc_answers"] = rec
        fields = {"meta": db.jdump(meta)}
        if text:
            fields["prompt"] = (run.get("prompt") or "") + text
        db.update("runs", "id", run["id"], fields)
        return {**run, **fields}
    except Exception as e:
        events.emit("error", f"adding the HyperC answers to the run failed: {e}", run_id=run.get("id"),
                    business_id=run.get("business_id"))
        return run


def view(b: dict) -> dict:
    """The business page: the answers the robots carry now, and the archive."""
    active, archived = split(b)
    days, most = rules()
    pick = ("id", "fit", "at", "answer", "answered_at", "archived_at", "archived_why")
    return {"days": days, "max": most,
            "active": [{**{k: e.get(k) for k in pick}, "received_at": arrived(e), "until": arrived(e) + days * 86400}
                       for e in active],
            "archived": [{**{k: e.get(k) for k in pick}, "received_at": arrived(e)} for e in archived[:50]]}
