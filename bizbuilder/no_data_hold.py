from __future__ import annotations

import bisect
import datetime as dt
import functools
import json
import math
import time

from . import db, events

SETTING = "no_data_hold_after"
AFTER_DEFAULT = 3
DAY = 24 * 3600.0
SPAN_S = DAY
CADENCE_S = DAY + 900
WENT_S, WENT_MAX = 400 * DAY, 1000
AHEAD_DAYS = 8
KIND = "no_data"
WHY = "the last {n} menus in a row had no usable data — one menu a day is assembled until one has"
TOLD = ("“{name}”: {what} was skipped, no robot run — {why}. Its data collection goes on. “Assemble a new menu now” still "
        "assembles one at once; an answer, a note or a new schedule from you starts them all again.")
PACE = "one menu a day until one has usable data"
NEXT = "{label} — " + PACE
_EMPTY = "(fit_id IS NULL AND status='failed' AND error LIKE ?)"
_NEUTRAL = "(fit_id IS NULL AND ready_at IS NULL AND status IN ('expired','superseded','assembling'))"
_CHANGERS = ("business_repair", "feature_improvement", "improve", "add_features", "add_data_sources", "data_request",
             "data_monitor", "data_cleanup", "market_merge", "maint_job", "label_revision", "research_execution", "scheme",
             "instrument", "costs")
_ROUTINE_MAIN = ("Menu #%", "First menu%", "Operate%", "Execute%", "P34 fit%", "Re-read documentation%", "Fix the tables%",
                 "Fix the request%", "Assemble the tables%")
_META = "CASE WHEN json_valid(meta) THEN meta END"


def after() -> int:
    try:
        return max(0, int(db.get_setting(SETTING, AFTER_DEFAULT)))
    except (TypeError, ValueError):
        return AFTER_DEFAULT


def _changed_at(b: dict) -> float:
    """When something last happened that could change what the next menu finds."""
    from . import contract, descriptions
    bid, meta = b["id"], b.get("meta") or {}
    side = ",".join("?" * len(_CHANGERS))
    marks = lambda *keys: "(" + " OR ".join(f"json_extract({_META}, '$.{k}') IS NOT NULL" for k in keys) + ")"
    routine = " OR ".join("title LIKE ?" for _ in _ROUTINE_MAIN)
    times = [(db.q1(f"SELECT MAX({col}) t FROM {where}", (bid, *more)) or {}).get("t") for col, where, more in (
        ("created_at", "schedule_versions WHERE business_id=?", ()),
        ("updated_at", "tasks WHERE business_id=? AND list='question' AND status='answered' AND NOT "
                       "(COALESCE(answered_by,'')=? AND COALESCE(category,'') IN (?,?))",
         (descriptions.APP, descriptions.PROPOSAL_CATEGORY, contract.PROPOSAL_CATEGORY)),
        ("created_at", "robot_notes WHERE business_id=? AND status!='withdrawn'", ()),
        ("ended_at", "business_changes WHERE business_id=? AND status='done'", ()),
        ("handed_at", "senior_reviews WHERE business_id=?", ()),
        ("ended_at", f"runs WHERE business_id=? AND kind='subtask' AND status='done' AND COALESCE(signal,'')!='blocked' AND "
                     f"(role IN ({side}) OR (role='refresh_status' AND {marks('found', 'ram_repair')}))", _CHANGERS),
        ("ended_at", f"runs WHERE business_id=? AND kind='main' AND status='done' AND ({marks('senior', 'steer')} OR "
                     f"NOT ({routine}) OR ({marks('member')} AND title NOT LIKE 'Menu #%'))", _ROUTINE_MAIN))]
    said = meta.get("description_changed") if isinstance(meta.get("description_changed"), dict) else {}
    times += [said.get("at") if said.get("by") != "robot" else None, meta.get("description_member_at"),
              meta.get("cadence_changed_at")]
    return max(float(t or 0) for t in times)


def streak(b: dict) -> dict:
    """{n, since, first}: how many menus in a row had no usable data, the number of the last one before them (what tells one streak from the next), and when the first of them was opened."""
    from . import menus
    like, text = menus.NO_DATA + "%", (b.get("menu_instructions") or "")[:menus.INSTRUCTIONS_MAX]
    since = (db.q1(f"SELECT MAX(seq) s FROM menus WHERE business_id=? AND NOT {_NEUTRAL} AND (NOT {_EMPTY} OR created_at<=? "
                   "OR COALESCE(instructions,'')!=?)", (b["id"], like, _changed_at(b), text)) or {}).get("s") or 0
    r = db.q1(f"SELECT COUNT(*) n, MIN(created_at) t FROM menus WHERE business_id=? AND seq>? AND {_EMPTY}",
              (b["id"], since, like)) or {}
    return {"n": int(r.get("n") or 0), "since": int(since), "first": float(r.get("t") or 0)}


def holding(b: dict, now: float | None = None) -> dict | None:
    """The streak while it holds business `b`'s scheduled menus at one a day, else None."""
    from . import menus
    need, now = after(), time.time() if now is None else now
    if not need or not menus.operating(b):
        return None
    got = streak(b)
    return got if got["n"] >= need and now - got["first"] >= SPAN_S else None


def _went(bid: str, now: float) -> list[float]:
    """When its scheduled menus were opened, newest first."""
    return [float(r["created_at"]) for r in db.q(
        "SELECT created_at FROM menus WHERE business_id=? AND (trigger LIKE 'schedule%' OR trigger='cadence') AND "
        "created_at BETWEEN ? AND ? ORDER BY created_at DESC LIMIT ?", (bid, now - WENT_S, now, WENT_MAX))]


@functools.lru_cache(maxsize=4096)
def _day(doc: str, day: dt.date) -> tuple[tuple, ...]:
    """((at, time of day, run id, name), …) of a schedule (its JSON) on one day of its zone, oldest first."""
    from . import schedule
    d = json.loads(doc)
    tz = schedule._tz(d)
    clock = lambda t: t.hour * 3600 + t.minute * 60 + t.second
    return tuple((o["at"], clock(dt.datetime.fromtimestamp(o["at"], tz)), o["run_id"], o["name"]) for o in schedule._run_occ(
        d, schedule._instant(day, 0, tz), schedule._instant(day + dt.timedelta(days=1), 0, tz)))


class _Turn:
    """Which scheduled menus of a held business go."""

    def __init__(self, b: dict, went: list[float]):
        from . import scheduler_scripts, schedule
        doc, source = schedule.effective(b)
        self.went, self.any = went, not doc or not went
        self.per = (scheduler_scripts.parse_every(b.get("cadence") or "") or 0) * 60 if source == "cadence" else None
        if self.any or self.per is not None:
            return
        self.doc, self.tz = json.dumps(doc, sort_keys=True, default=str), schedule._tz(doc)
        self.on: dict[dt.date, dict[int, float]] = {}
        for t in reversed(went):
            day, clock = self._slot(t) or (dt.datetime.fromtimestamp(t, self.tz).date(), None)
            self.on.setdefault(day, {})[clock] = t
        self.newest, self.upto = max(self.on), min(self.on)
        self.last: dict[int, float] = {}
        self.turns: dict[dt.date, int | None] = {}

    def _slot(self, t: float) -> tuple[dt.date, int] | None:
        """The scheduled time (its day, its time of day) of a menu opened at `t`: the newest one by then."""
        today = dt.datetime.fromtimestamp(t, self.tz).date()
        for k in range(AHEAD_DAYS):
            day = today - dt.timedelta(days=k)
            runs = _day(self.doc, day)
            if (i := bisect.bisect_right(runs, t + 1, key=lambda r: r[0])):
                return day, runs[i - 1][1]
        return None

    def _turn(self, day: dt.date) -> int | None:
        """The time of day whose turn it is on `day` (None: the schedule has none that day), from the days before it."""
        while self.upto <= day:
            runs = {r[1]: r[0] for r in reversed(_day(self.doc, self.upto))}
            turn = min(runs, key=lambda x: (self.last.get(x, 0.0), x)) if runs else None
            self.turns[self.upto] = turn
            if turn is not None:
                self.last[turn] = runs[turn]
            self.last.update({k: t for k, t in self.on.get(self.upto, {}).items() if k is not None})
            self.upto += dt.timedelta(days=1)
        return self.turns.get(day)

    def goes(self, at: float) -> bool:
        if self.any:
            return True
        if self.per is not None:
            return self.per >= DAY or at - self.went[0] >= CADENCE_S
        slot = self._slot(at)
        return slot is None or (slot[0] > self.newest and slot[1] >= (self._turn(slot[0]) or 0))

    def next(self, nxt: dict) -> dict | None:
        """The first menu from `nxt` on that goes: {at, run_id, name}."""
        if self.any:
            return None
        if self.per is not None:
            ahead = ({**nxt, "at": nxt["at"] + k * self.per} for k in range(int(2 * DAY // self.per) + 2)) \
                if 0 < self.per < DAY else ()
            return next((o for o in ahead if self.goes(o["at"])), None)
        first = dt.datetime.fromtimestamp(nxt["at"], self.tz).date()
        days = [first + dt.timedelta(days=k) for k in range(AHEAD_DAYS)]
        if all(len(_day(self.doc, day)) < 2 for day in days):
            return None
        for day in days:
            for at, clock, rid, name in _day(self.doc, day) if day > self.newest else ():
                if at >= nxt["at"] and clock >= (self._turn(day) or 0):
                    return {"at": at, "run_id": rid, "name": name}
        return None

    def ahead(self, starts: list[dict], since: float) -> list[dict]:
        """`starts` without the ones from `since` on that will be skipped."""
        if self.per is not None:
            if not 0 < self.per < DAY:
                return starts
            at, n = starts[-1]["at"], math.ceil(CADENCE_S / self.per)
            first = self.next({"at": at - math.floor((at - since) / self.per) * self.per})["at"]
            return [o for o in starts if o["at"] < since or
                    (o["at"] > first - 1 and round((o["at"] - first) / self.per) % n == 0)]
        day, last = (dt.datetime.fromtimestamp(t, self.tz).date() for t in (since, starts[-1]["at"]))
        go = set()
        while day <= last:
            turn = self._turn(day) or 0
            for at, clock, rid, _name in _day(self.doc, day) if day > self.newest else ():
                if at >= since and clock >= turn:
                    go.add((at, rid))
                    self.last[clock] = at
                    break
            day += dt.timedelta(days=1)
        return [o for o in starts if o["at"] < since or (o["at"], o["run_id"]) in go]


def skip(b: dict, now: float | None = None) -> dict | None:
    """{why, kind, since} when business `b`'s scheduled menu of now is skipped, else None (orchestrator.assembly_skip)."""
    now = time.time() if now is None else now
    got = holding(b, now)
    if not got or _Turn(b, _went(b["id"], now)).goes(now):
        return None
    return {"why": WHY.format(n=got["n"]), "kind": KIND, "since": got["since"]}


def _lately(b: dict) -> bool:
    """One of its last menus had no usable data: one cheap look, before `holding`, for every business a page asks about."""
    from . import menus
    return bool(db.q1(f"SELECT 1 FROM (SELECT fit_id, status, error FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT "
                      f"10) WHERE {_EMPTY} LIMIT 1", (b["id"], menus.NO_DATA + "%")))


def next_going(b: dict, nxt: dict, now: float) -> dict | None:
    """{at, run_id, name} of the scheduled menu that goes next while the hold is on (schedule._next_of: the page counts down only to a menu that starts); None: `nxt` it is."""
    if not _lately(b) or not holding(b, now):
        return None
    return _Turn(b, _went(b["id"], now)).next(nxt)


def going(b: dict, starts: list[dict], now: float) -> list[dict]:
    """`starts` — business `b`'s planned menus, oldest first (schedule._planned_starts) — without the ones the hold will skip: one a day, the first of them the one `next_going` names."""
    from . import schedule
    armed = b.get("next_cycle_at")
    since = armed if armed and now - schedule.MISSED_AFTER_S <= armed <= now else now
    if not starts or not since <= starts[-1]["at"] < now + WENT_S or not _lately(b) or not holding(b, now):
        return starts
    went = _went(b["id"], now)
    if went:
        return _Turn(b, went).ahead(starts, since)
    i = next(i for i, o in enumerate(starts) if o["at"] >= since)
    return starts[:i + 1] + (_Turn(b, [starts[i]["at"]]).ahead(starts[i + 1:], since) if starts[i + 1:] else [])


def skipped(b: dict, held: dict, what: str) -> None:
    bid, now = b["id"], time.time()
    prev = b["meta"].get("assembly_skip") if isinstance(b["meta"].get("assembly_skip"), dict) else {}
    prev = prev if prev.get("kind") == KIND else {}
    told = b["meta"].get("no_data_hold_told")
    db.merge_meta(bid, assembly_skip={"at": now, "since": prev.get("since") or now, "n": int(prev.get("n") or 0) + 1,
                                      "why": held["why"], "kind": KIND, "what": what[:200]},
                  no_data_hold_told=held["since"])
    if told != held["since"]:
        db.notify(bid, "info", TOLD.format(name=b["name"], what=what[:1].upper() + what[1:], why=held["why"]))
    for panel in ("schedule", "menus", "business"):
        events.state(bid, panel)
