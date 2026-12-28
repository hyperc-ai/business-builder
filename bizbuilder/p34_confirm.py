from __future__ import annotations

import json
import os
import pathlib
import tempfile
import threading
import time
from typing import Any

from . import db

FILE = "p34.json"
STAMPS_KEPT = 50
SIGNS = ("labelled", "losses", "break_even", "profits")
COUNTERS = ("menus_rows_dropped_incomplete", "menus_dropped_unsettled", "menus_rows_dropped_unsettled",
            "profit_values_ignored_on_non_chosen", "sales_rows_not_counted_unsettled",
            "sales_rows_dropped_unknown_key")
SAME_IF_LEARNED = ("menus_rows_dropped_incomplete", "sales_rows_dropped_unknown_key")
JUDGED = ("confirmed", "unsettled_learned", "mismatch")
EVENT_QUIET_S = 24 * 3600.0

WORDS = {
    "confirmed": "P34 confirmed: it learns {labelled} ({losses}) from {n} and leaves {late} out{oldest}",
    "confirmed_all": "P34 confirmed: it learns {labelled} ({losses}) from {n}",
    "confirmed_plain": "P34 confirmed: it learns {labelled} ({losses}) from {n}",
    "learned": "P34 confirmed: it learns {labelled} ({losses}) from {n}, {late}{oldest}",
    "settled_n": ("{n} settled menu", "{n} settled menus"),
    "menus_n": ("{n} menu", "{n} menus"),
    "outcomes": ("{n} outcome", "{n} outcomes"),
    "losses": ("{n} loss", "{n} losses"),
    "late_out": ("{n} unsettled menu", "{n} unsettled menus"),
    "late_in": ("the unsettled one included as an open outcome", "the {n} unsettled ones included as open outcomes"),
    "oldest": " (the oldest unsettled {until})",
    "oldest_one": " (unsettled {until})",
    "mismatch": "P34 counted {x}, this page {y}",
    "not_confirmed": "not confirmed by P34",
    "unseen": "not confirmed by P34 yet: no parse report of this request from P34 so far",
    "confirmed_tip": "P34's parse report of this request ({origin}, {at}) states the very counts this page shows.",
    "learned_tip": ("P34's parse report of this request ({origin}, {at}) shows it learns the unsettled menus too: "
                    "they are counted here from now on."),
    "mismatch_tip": ("P34's parse report of this request ({origin}, {at}) differs from what this page counts: {all}. "
                     "The figures below are this page's own count of the request — tell HyperC if it repeats."),
    "not_confirmed_tip": ("P34's answer ({origin}, {at}) carried no count of the labels it learns (a P34 from before "
                          "it reported one): this page's figures are its own count of the request."),
    "no_report_tip": ("P34's answer ({origin}, {at}) carried no parse report of this request: this page's figures "
                      "are its own count of the request."),
    "signs_error_tip": ("P34's answer ({origin}, {at}) carried its count of the labels it learns, but that count "
                        "failed or came back incomplete: this page's figures are its own count of the request."),
    "unseen_tip": ("P34 has given no parse report of this request so far: this page's figures are its own count of "
                   "it, by P34's rules{stance}."),
    "stance_learned": " — and P34 learns unsettled menus, as it said of this business's last confirmed request",
    "stance_left_out": ", unsettled menus left out",
    "origin": {"validate": "a /validate", "fit": "a fit", "context": "a context build"},
    "event": "P34's count of the kept request {rid} differs from the app's ({origin}): {all}",
    "counter": {"menus_rows_dropped_incomplete": "{n} incomplete rows",
                "menus_dropped_unsettled": "{n} unsettled menus left out",
                "menus_rows_dropped_unsettled": "{n} rows of unsettled menus left out",
                "profit_values_ignored_on_non_chosen": "{n} outcomes it computes itself",
                "sales_rows_not_counted_unsettled": "{n} sales rows of unsettled menus not counted",
                "sales_rows_dropped_unknown_key": "{n} sales rows of keys in no menu",
                "label_signs.labelled": "{n} outcomes learned",
                "label_signs.losses": "{n} losses",
                "label_signs.break_even": "{n} break-even outcomes",
                "label_signs.profits": "{n} profitable outcomes",
                "label_signs_if_unsettled_learned.labelled": "{n} outcomes learned counting the unsettled menus",
                "label_signs_if_unsettled_learned.losses": "{n} losses counting the unsettled menus",
                "label_signs_if_unsettled_learned.break_even": "{n} break-even outcomes counting the unsettled menus",
                "label_signs_if_unsettled_learned.profits": "{n} profitable outcomes counting the unsettled menus"},
    "counter_none": {"menus_dropped_unsettled": "no unsettled menu left out (no write-off horizon applied)"},
}

_lock = threading.Lock()
_said: dict[str, tuple[tuple, float]] = {}



def _num(v: Any) -> float | None:
    """A finite number (a time: a summary's built_at, the stance's `built`) — None for anything else (a bool is none)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _int(v: Any) -> int | None:
    f = _num(v)
    return int(f) if f is not None and f == int(f) else None


def _signs(d: Any) -> dict | None:
    """{labelled, losses, break_even, profits} of a label_signs block — None when one of them is missing."""
    if not isinstance(d, dict):
        return None
    out = {k: _int(d.get(k)) for k in SIGNS}
    return None if any(v is None for v in out.values()) else out


def _said_left_out(report: Any) -> int | None:
    return _int(report.get("menus_dropped_unsettled")) if isinstance(report, dict) else None


def _diff(report: dict, exp: dict, k: str, diffs: dict) -> None:
    if k in report:
        theirs, mine = _int(report.get(k)), _int(exp.get(k))
        if (theirs or 0) != (mine or 0):
            diffs[k] = [theirs, mine]


def judge(expected: dict | None, report: Any) -> dict:
    exp = expected if isinstance(expected, dict) else {}
    signs = _signs(report.get("label_signs")) if isinstance(report, dict) else None
    if signs is None:
        return {"outcome": "not_confirmed", "diffs": {}, "signs": None}
    ours = _signs(exp.get("label_signs")) or {}
    late = _int(exp.get("menus_dropped_unsettled")) or 0
    p34_late = _int(report.get("menus_dropped_unsettled"))
    diffs: dict = {}
    if late > 0 and p34_late == 0:
        for k in SAME_IF_LEARNED:
            _diff(report, exp, k, diffs)
        if (_int(report.get("menus_rows_dropped_unsettled")) or 0) != 0:
            diffs["menus_rows_dropped_unsettled"] = [_int(report.get("menus_rows_dropped_unsettled")),
                                                     _int(exp.get("menus_rows_dropped_unsettled"))]
        want = _signs(exp.get("label_signs_if_unsettled_learned")) or {}
        diffs.update({f"label_signs_if_unsettled_learned.{k}": [signs[k], want.get(k)] for k in SIGNS
                      if signs[k] != want.get(k)})
        if not diffs:
            return {"outcome": "unsettled_learned", "diffs": {}, "signs": signs}
        return {"outcome": "mismatch", "diffs": {"menus_dropped_unsettled": [0, late], **diffs}, "signs": signs}
    for k in COUNTERS:
        _diff(report, exp, k, diffs)
    diffs.update({f"label_signs.{k}": [signs[k], ours.get(k)] for k in SIGNS if signs[k] != ours.get(k)})
    if diffs and late > 0 and p34_late is None:
        diffs = {"menus_dropped_unsettled": [None, late], **diffs}
    return {"outcome": "mismatch" if diffs else "confirmed", "diffs": diffs, "signs": signs}



def _path(bid: str, rid: str) -> pathlib.Path | None:
    try:
        from . import p34_request
        return p34_request.folder(bid, rid) / FILE
    except Exception:
        return None


def stamps(bid: str | None, rid: str | None) -> list[dict]:
    """Every stamp of a folder, oldest first ([] when it has none, or cannot be read)."""
    p = _path(bid, rid) if bid and rid else None
    if p is None:
        return []
    try:
        v = json.loads(p.read_text())
    except (OSError, ValueError):
        return []
    got = v.get("stamps") if isinstance(v, dict) else None
    return [s for s in got if isinstance(s, dict)] if isinstance(got, list) else []


def judged_stamp(bid: str | None, rid: str | None) -> dict | None:
    got = stamps(bid, rid)
    for s in reversed(got):
        if s.get("outcome") != "not_confirmed":
            return s
    return got[-1] if got else None


def _write(path: pathlib.Path, value: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".p34-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, ensure_ascii=False, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _append(bid: str, rid: str, stamp: dict) -> None:
    p = _path(bid, rid)
    if p is None or not p.parent.is_dir():
        return
    with _lock:
        got = stamps(bid, rid)
        if stamp.get("outcome") not in JUDGED and any(s.get("outcome") in JUDGED for s in got):
            return
        got.append(stamp)
        _write(p, {"stamps": got[-STAMPS_KEPT:]})



def stance(b: dict | None) -> dict | None:
    if not isinstance(b, dict):
        return None
    meta = b.get("meta")
    if isinstance(meta, str):
        meta = db.jload(meta, {})
    if isinstance(meta, dict):
        st = meta.get("p34_stance")
        return st if isinstance(st, dict) else None
    bid = b.get("id")
    if not bid:
        return None
    r = db.q1("SELECT json_valid(meta) ok, CASE WHEN json_valid(meta) THEN json_extract(meta, '$.p34_stance') END st "
              "FROM businesses WHERE id=?", (bid,))
    if not r:
        return None
    if r.get("ok"):
        st = db.jload(r.get("st")) if isinstance(r.get("st"), str) else r.get("st")
    else:
        row = db.q1("SELECT meta FROM businesses WHERE id=?", (bid,)) or {}
        st = (db.jload(row.get("meta"), {}) or {}).get("p34_stance")
    return st if isinstance(st, dict) else None


def unsettled_learned(b: dict | None) -> bool:
    try:
        st = stance(b)
        return bool(st.get("unsettled_learned")) if st else False
    except Exception:
        return False


def _told(outcome: str, left_out: int | None) -> bool | None:
    if left_out is not None and left_out > 0:
        return False
    return True if outcome == "unsettled_learned" else None


def _store_stance(b: dict, rid: str, outcome: str, left_out: int | None, at: float, built: float | None,
                  began: float | None = None) -> None:
    bid = b["id"]
    told = _told(outcome, left_out)
    with db._write_lock:
        st = stance({"id": bid})
        newest = _num((st or {}).get("built"))
        if newest is not None and began is not None and began < newest and built is not None and built < newest:
            return
        before = bool((st or {}).get("unsettled_learned"))
        if told is not None and (st is None or told != before):
            value = {"unsettled_learned": told, "rid": rid, "at": at, "built": built}
            db.merge_meta(bid, p34_stance=value)
        elif st is not None and outcome in ("confirmed", "unsettled_learned"):
            value = {**st, "rid": rid, "at": at, "built": built}
            db.x("UPDATE businesses SET meta=json_set(meta, '$.p34_stance.rid', ?, '$.p34_stance.at', ?, "
                 "'$.p34_stance.built', ?) WHERE id=? AND json_valid(meta)", (rid, at, built, bid))
        else:
            return
    if isinstance(b.get("meta"), dict):
        b["meta"]["p34_stance"] = value
    if told is not None and told != before:
        _restamp_measured(bid)


def _restamp_measured(bid: str, *_: Any) -> None:
    try:
        with db._write_lock:
            learned = unsettled_learned({"id": bid})
            r = db.q1("SELECT measured, measured_at FROM data_status WHERE business_id=?", (bid,))
            m = db.jload(r.get("measured")) if r and isinstance(r.get("measured"), str) else None
            if not isinstance(m, dict) or not isinstance(m.get("unsettled"), dict) or \
                    m["unsettled"].get("learned") is learned:
                return
            m["unsettled"]["learned"] = learned
            if isinstance(m.get("readiness"), list):
                from . import p34
                m["readiness"] = p34.readiness(m)
            db.x("UPDATE data_status SET measured=? WHERE business_id=? AND measured_at IS ?",
                 (db.jdump(m), bid, r.get("measured_at")))
        from . import events
        events.state(bid, "data")
    except Exception:
        pass


def learned(b: dict | None, stamp: dict | None) -> bool:
    try:
        st = stamp if isinstance(stamp, dict) else {}
        out = st.get("outcome")
        if out == "unsettled_learned":
            return True
        if out == "confirmed" or (_int(st.get("menus_dropped_unsettled")) or 0) > 0:
            return False
    except Exception:
        pass
    return unsettled_learned(b)


def request_learned(b: dict | None, rid: str | None) -> bool:
    try:
        bid = (b or {}).get("id") if isinstance(b, dict) else None
        return learned(b, judged_stamp(bid, rid) if bid and rid else None)
    except Exception:
        return unsettled_learned(b)



def _diff_words(diffs: dict, side: int, most: int = 3) -> str:
    words, none = WORDS["counter"], WORDS["counter_none"]
    parts = [none[k] if v[side] is None and k in none else words.get(k, k + ": {n}").format(n=_n(v[side]))
             for k, v in list(diffs.items())[:most] if isinstance(v, (list, tuple)) and len(v) == 2]
    return ", ".join(parts)


def _n(v: Any) -> str:
    i = _int(v)
    return f"{i:,}" if i is not None else "none"


def _many(v: Any, key: str, **kw: Any) -> str:
    return WORDS[key][0 if _int(v) == 1 else 1].format(n=_n(v), **kw)


def mismatch_words(stamp: dict | None, most: int = 3) -> str:
    if not isinstance(stamp, dict) or stamp.get("outcome") != "mismatch" or not stamp.get("diffs"):
        return ""
    d = stamp["diffs"]
    return WORDS["mismatch"].format(x=_diff_words(d, 0, most), y=_diff_words(d, 1, most))


def _head(bid: str, rid: str) -> dict | None:
    from . import p34_request
    sm = p34_request.summary_head(bid, rid)
    return sm if isinstance(sm, dict) else None


def _event(bid: str, rid: str, stamp: dict) -> None:
    keys, now = tuple(sorted(stamp["diffs"])), time.time()
    with _lock:
        seen = _said.get(bid)
        if seen and seen[0] == keys and now - seen[1] < EVENT_QUIET_S:
            return
        if len(_said) > 1000:
            _said.clear()
        _said[bid] = (keys, now)
    from . import events
    words = WORDS["event"].format(rid=rid, origin=WORDS["origin"].get(stamp["origin"], stamp["origin"]),
                                  all=mismatch_words(stamp, most=len(stamp["diffs"])))
    events.emit("error", words, business_id=bid, data={"request": rid, "diffs": stamp["diffs"]})


def confirm(b: dict, rid: str, report: Any, origin: str, began: float | None = None) -> dict | None:
    try:
        bid = b["id"]
        head = _head(bid, rid)
        if head is None:
            return None
        v = judge(head.get("expected") if isinstance(head.get("expected"), dict) else {}, report)
        why = None
        if v["outcome"] == "not_confirmed":
            why = ("no_report" if not isinstance(report, dict) or not report else
                   "no_signs" if report.get("label_signs") is None else "signs_error")
        stamp = {"outcome": v["outcome"], "at": round(time.time(), 3), "origin": str(origin or ""),
                 "diffs": v["diffs"], "signs": v["signs"], "menus_dropped_unsettled": _said_left_out(report),
                 "why": why}
    except Exception:
        return None
    try:
        _append(bid, rid, stamp)
    except Exception:
        pass
    try:
        _store_stance(b, rid, stamp["outcome"], stamp["menus_dropped_unsettled"], stamp["at"],
                      _num(head.get("built_at")), _num(began))
    except Exception:
        pass
    try:
        if stamp["outcome"] == "mismatch":
            _event(bid, rid, stamp)
        elif stamp["outcome"] in ("confirmed", "unsettled_learned"):
            with _lock:
                _said.pop(bid, None)
    except Exception:
        pass
    return stamp



def _at_words(ts: Any) -> str:
    try:
        return time.strftime("%-d %b %Y %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _oldest(b: dict | None, summary: dict | None, until: str, late: int = 2) -> str:
    sm = summary if isinstance(summary, dict) else {}
    try:
        if isinstance(sm.get("by_T"), list):
            from . import unsettled
            anchor = sm.get("anchor") if _num(sm.get("anchor")) is not None else sm.get("built_at")
            until = unsettled.earliest_until([e.get("T") for e in sm["by_T"] if isinstance(e, dict)],
                                             {"horizon": sm.get("horizon"), "anchor": anchor,
                                              "t_hours": unsettled.t_hours(b)}) or until
    except Exception:
        pass
    return WORDS["oldest_one" if late == 1 else "oldest"].format(until=until) if isinstance(until, str) and until \
        else ""


def _horizon(summary: dict | None, late: int) -> bool:
    h = _num((summary or {}).get("horizon"))
    return late > 0 or (h is not None and h > 0)


def line(b: dict | None, stamp: dict | None, summary: dict | None, until: str = "") -> dict:
    try:
        tot = (summary or {}).get("totals") or {}
        exp = (summary or {}).get("expected") or {}
        st = stamp if isinstance(stamp, dict) else None
        out = st.get("outcome") if st else None
        origin = WORDS["origin"].get((st or {}).get("origin"), (st or {}).get("origin") or "")
        at = _at_words((st or {}).get("at"))
        settled, late = (_int(tot.get(k)) or 0 for k in ("settled_menus", "unsettled_menus"))
        horizon = _horizon(summary, late)
        if out == "confirmed":
            sg = _signs(st.get("signs")) or _signs(exp.get("label_signs")) or {}
            key = "confirmed" if late else "confirmed_all" if horizon else "confirmed_plain"
            label = WORDS[key].format(labelled=_many(sg.get("labelled"), "outcomes"),
                                      losses=_many(sg.get("losses"), "losses"),
                                      n=_many(settled, "menus_n" if key == "confirmed_plain" else "settled_n"),
                                      late=_many(late, "late_out"), oldest=_oldest(b, summary, until, late) if late
                                      else "")
            return {"state": out, "label": label, "tip": WORDS["confirmed_tip"].format(origin=origin, at=at),
                    "learned": False}
        if out == "unsettled_learned":
            sg = _signs(st.get("signs")) or _signs(exp.get("label_signs_if_unsettled_learned")) or {}
            label = WORDS["learned"].format(labelled=_many(sg.get("labelled"), "outcomes"),
                                            losses=_many(sg.get("losses"), "losses"),
                                            n=_many(settled + late, "menus_n"),
                                            late=_many(late, "late_in"), oldest=_oldest(b, summary, until, late))
            return {"state": out, "label": label, "tip": WORDS["learned_tip"].format(origin=origin, at=at),
                    "learned": True}
        if out == "mismatch":
            return {"state": out, "label": mismatch_words(st),
                    "tip": WORDS["mismatch_tip"].format(origin=origin, at=at,
                                                        all=mismatch_words(st, most=len(st.get("diffs") or {}))),
                    "learned": learned(b, st)}
        if out == "not_confirmed":
            tip = WORDS[{"no_report": "no_report_tip", "signs_error": "signs_error_tip"}.get(st.get("why"),
                                                                                             "not_confirmed_tip")]
            return {"state": out, "label": WORDS["not_confirmed"], "tip": tip.format(origin=origin, at=at),
                    "learned": learned(b, st)}
        lrn = unsettled_learned(b)
        stance_words = WORDS["stance_learned" if lrn else "stance_left_out"] if horizon else ""
        return {"state": "unseen", "label": WORDS["unseen"], "tip": WORDS["unseen_tip"].format(stance=stance_words),
                "learned": lrn}
    except Exception:
        return {"state": "unseen", "label": WORDS["unseen"], "tip": "", "learned": False}
