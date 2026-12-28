from __future__ import annotations

import threading
import time
from typing import Any

from . import db, events

DAY = 86400.0
TICK_S = 600
START_GRACE_S = 900
REVIEW_EVERY_S = 3 * DAY
RETRY_S = 3600
SAID_EVERY_S = DAY
REVIEWED_MAX = 40
LINE_MAX = 700
STOPPED = ("paused", "archived", "budget", "resources")
AT, SEEN, REFUSED_AT, SAID_AT = ("collection_review_at", "collection_reviewed", "collection_review_refused_at",
                                 "collection_review_said_at")

WORDS = {
    "focus": ("A collector runs on time and ends well, yet has added nothing for a while where its runs used to add "
              "rows (CONTEXT.md's Collectors: its rows per 24 h and its QUIET line). Read its script, its newest raw "
              "files and its output: did its source run dry, or does the collector lose data — a period fetched "
              "before the source published it and never fetched again, a cursor or a \"covered to\" mark that skips, "
              "an error swallowed? Say which, as a `collection` finding with the fix and what must be fetched again; "
              "look at the other collectors the same way."),
    "line": "- {words} — its command: `{command}`",
    "notice": ("“{name}”: {what} — a senior reviewer ({model}) is queued to check its script and data, up to {cap}. "
               "the robot gets the report at its next run."),
    "what": ("the collector `{name}` has added no row since {last} ({runs} since, each ending well with 0 rows; "
             "{per_day} before)"),
    "refused": "no senior review of the quiet collector yet: {why} — it would look at: {what}",
    "wait": {"status": "the business is {status}", "data_off": "its collection is off",
             "sol_off": "senior reviews are switched off (Agents → Senior robot)",
             "prefit": "the review before the first fit is at work",
             "recent": "a review of the collection ran {ago} (one every {every} at most)"},
}

_lock = threading.Lock()
_LAST: dict[str, Any] = {"at": 0.0, "busy": False}
_STARTED = time.time()


def key(q: dict) -> str:
    """A quiet collector's key: the collector and when it went quiet (a later quiet of the same collector is new)."""
    return f"{q['id']}@{int(float(q['since']))}"


def _ago(ts: float, now: float) -> str:
    s = max(0.0, now - float(ts))
    return f"{int(s // 3600)} h ago" if s < 2 * DAY else f"{int(s // DAY)} days ago"


def due(b: dict, now: float | None = None) -> str | None:
    from . import flags, senior
    now = float(now or time.time())
    w = WORDS["wait"]
    if not b.get("started") or b.get("status") in STOPPED:
        return w["status"].format(status=b.get("status") or "not started")
    if not flags.data_on(b):
        return w["data_off"]
    if not senior.sol_on():
        return w["sol_off"]
    meta = b.get("meta") or {}
    if (meta.get("senior_prefit") or {}).get("state") in ("reviewing", "feedback"):
        return w["prefit"]
    last = float(meta.get(AT) or 0)
    if now - last < REVIEW_EVERY_S:
        return w["recent"].format(ago=_ago(last, now), every=f"{int(REVIEW_EVERY_S // DAY)} days")
    return None


def unseen(b: dict, quiet: list[dict]) -> list[dict]:
    seen = set((b.get("meta") or {}).get(SEEN) or [])
    return [q for q in quiet if key(q) not in seen]


def _what(qs: list[dict]) -> str:
    from . import datastream
    return "; ".join(WORDS["what"].format(name=q["name"], last=datastream._utc_words(q["last_rows_at"]),
                                          runs=datastream._plural(int(q["runs"]), "run"),
                                          per_day=datastream._per_day(datastream._amount(q["per_day"]), "rows"))
                     for q in qs)


def steer(b: dict, qs: list[dict]) -> str:
    cmd = {r["id"]: str(r.get("command") or "") for r in db.q("SELECT id, command FROM collectors WHERE business_id=?",
                                                              (b["id"],))}
    lines = []
    for q in qs:
        line = " ".join(WORDS["line"].format(words=q["words"], command=cmd.get(q["id"], "")[:300]).split())
        lines.append(line if len(line) <= LINE_MAX else line[:LINE_MAX - 1].rstrip() + "…")
    return "\n".join([WORDS["focus"], *lines])


def evaluate(b: dict, now: float | None = None) -> str | None:
    from . import datastream, review_queue, senior
    now = float(now or time.time())
    with _lock:
        b = db.business(b["id"]) or b
        meta = b.get("meta") or {}
        if due(b, now) or now - float(meta.get(REFUSED_AT) or 0) < RETRY_S:
            return None
        new = unseen(b, datastream.quiet_collectors(b["id"], now))
        if not new:
            return None
        bid, what = b["id"], _what(new)
        request = {"collectors": [key(q) for q in new], "collection_steer": steer(b, new)[:senior.STEER_MAX]}
        if joined := review_queue.merge(bid, request):
            return joined
        if review_queue.already_reviewed(b, request):
            return None
        try:
            rev = senior.start_review(bid, trigger=senior.COLLECTION_TRIGGER, steer=request["collection_steer"],
                                      hand=False, auto=True, meta={"triggers": [senior.COLLECTION_TRIGGER],
                                                                  "request": request})
        except senior.Refused as e:
            upd: dict[str, Any] = {REFUSED_AT: now}
            if now - float(meta.get(SAID_AT) or 0) >= SAID_EVERY_S:
                events.emit("supervisor", WORDS["refused"].format(why=str(e).rstrip(". "), what=what)[:900],
                            business_id=bid)
                upd[SAID_AT] = now
            db.merge_meta(bid, **upd)
            return None
        db.merge_meta(bid, **{REFUSED_AT: None})
        row = senior.review_row(rev) or {}
        db.notify(bid, "info", WORDS["notice"].format(name=b["name"], what=what, model=senior.SOL_LABEL,
                                                      cap=senior._cr(float(row.get("cap") or senior.cap()))))
        return rev


def complete_review(bid: str, keys: list[str], now: float) -> None:
    with db._write_lock:
        if b := db.business(bid):
            seen = list(dict.fromkeys([*keys, *(b["meta"].get(SEEN) or [])]))[:REVIEWED_MAX]
            db.merge_meta(bid, **{AT: now, SEEN: seen})


def _pass(bids: list[str], now: float) -> None:
    try:
        for bid in bids:
            b = db.business(bid)
            if not b:
                continue
            try:
                evaluate(b, now)
            except Exception as e:
                events.emit("error", f"the automatic senior review of the collection could not start: "
                                     f"{type(e).__name__}: {e}"[:600], business_id=bid)
    finally:
        _LAST["busy"] = False


def tick(now: float | None = None) -> None:
    from . import labels, ops
    if not labels.auto_reviews_on() or not ops.work_allowed():
        return
    now = float(now or time.time())
    if _LAST["busy"] or now - _LAST["at"] < TICK_S or now - _STARTED < START_GRACE_S:
        return
    _LAST["at"] = now
    bids = [b["id"] for b in db.businesses() if b.get("started") and b.get("status") not in STOPPED]
    if not bids:
        return
    _LAST["busy"] = True
    threading.Thread(target=_pass, args=(bids, now), daemon=True, name="collector-review").start()
