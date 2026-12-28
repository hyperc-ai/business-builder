from __future__ import annotations

import math
import time
from typing import Any

WORDS = {
    "chip": "Unsettled",
    "chip_tip": "Unsettled: P34 leaves this menu out {until}: its write-off is still ahead, so none of its outcomes "
                "is final yet. It can enter a fit once it is written off.",
    "chip_tip_past": "Unsettled when this history was written: P34 leaves this menu out {until}.",
    "chip_tip_learned": "Unsettled {until}: none of its outcomes is final yet, and P34 learns it as an open outcome.",
    "chip_tip_learned_past": "Unsettled when this history was written ({until}); P34 learns it as an open outcome.",
    "until": "until {date}",
    "until_past": "until {date}, now past: settled once the tables are rebuilt",
    "periods": "for {n} more period{s}",
    "band": "Unsettled: P34 leaves these menus out until they are written off",
    "band_learned": "Unsettled: their write-off is still ahead, and P34 learns these menus as open outcomes",
    "legend": "Unsettled (P34 leaves these out)",
    "not_counted": "{n} (+{u} in unsettled menus, not counted)",
    "split": "{s} settled, {u} unsettled (left out{until})",
    "split_learned": ("{s} settled, {u} unsettled (P34 learns {them} as {outcomes}; {the_oldest} stays unsettled "
                      "{until})"),
    "split_none": "{s} settled",
    "banner": "Unsettled: this menu was sent, and P34 leaves it out {until}. Its outcomes below are as sent; none is "
              "counted.",
    "banner_learned": "Unsettled {until}: none of this menu's outcomes is final yet, and P34 learns it as an open "
                      "outcome. Its outcomes below are counted.",
    "banner_learned_past": "Unsettled when this history was written ({until}); P34 learns it as an open outcome. "
                           "Its outcomes below are counted.",
    "as_sent": "as sent, not learned",
    "learned": "Unsettled: P34 learns it as an open outcome",
    "until_one": "until it is written off",
    "until_none": "until they are written off",
    "oldest": ", the oldest {until}",
}


def horizon(b: dict | None) -> int | None:
    from . import p34
    return p34.horizon_of(b)


def t_hours(b: dict | None) -> float | None:
    try:
        from . import applicability, fit_evidence
        return fit_evidence._t_hours(b or {}, applicability.timing_ref(b or {}))
    except Exception:
        return None


def anchor_of(folder: Any) -> float | None:
    """The time T = 0 of the business's history stands for: data/menus' (else data/current_menu's) mtime — the tables are written after the menu they describe, so a date found from it is never early."""
    if not folder:
        return None
    try:
        from . import p34
        for name in ("menus", "current_menu"):
            s = p34.file_sig(p34.table_path(folder, name))
            if s:
                return s[1] / 1e9
    except Exception:
        return None
    return None


def mask(T: Any, h: Any):
    from . import p34
    return p34.unsettled(T, h)


def is_unsettled(T: Any, h: Any) -> bool:
    """mask for one T."""
    try:
        return bool(mask([T], h)[0])
    except Exception:
        return False


def finite(v: Any) -> float | None:
    """v as a finite float — None for a missing, non-numeric or infinite value (a payload never carries NaN or inf)."""
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


_num = finite


def settles_at(T: Any, h: Any, anchor: Any, hours: Any) -> float | None:
    t, hh, a, th = _num(T), _num(h), _num(anchor), _num(hours)
    if t is None or not hh or a is None or not th or th <= 0 or not is_unsettled(t, hh):
        return None
    return _num(a + (t + hh) * th * 3600.0)


def date_words(ts: Any, hours: Any = None) -> str:
    v = _num(ts)
    if v is None:
        return ""
    th = _num(hours)
    fmt = "%-d %b %Y %H:%M UTC" if th is not None and th < 24 else "%-d %b %Y"
    try:
        return time.strftime(fmt, time.gmtime(v))
    except (OverflowError, OSError, ValueError):
        return ""


PERIODS_MAX = 10 ** 15


def until_of(T: Any, h: Any, at: Any, hours: Any = None, now: Any = None) -> tuple[str, bool]:
    d = date_words(at, hours) if at is not None else ""
    if d:
        past = float(at) < (time.time() if _num(now) is None else float(now))
        return WORDS["until_past" if past else "until"].format(date=d), past
    try:
        n = int(math.ceil(float(T) + float(h)))
    except (TypeError, ValueError, OverflowError):
        return "", False
    if n > PERIODS_MAX:
        return "", False
    return WORDS["periods"].format(n=n, s="" if n == 1 else "s"), False


def until_words(T: Any, h: Any, anchor: Any = None, hours: Any = None, now: Any = None) -> str:
    if not is_unsettled(T, h):
        return ""
    return until_of(T, h, settles_at(T, h, anchor, hours), hours, now)[0]


def learned(b: dict | None) -> bool:
    try:
        from . import p34_confirm
        return bool(p34_confirm.unsettled_learned(b))
    except Exception:
        return False


def info(b: dict | None, anchor: Any = None) -> dict:
    h = horizon(b)
    return {"horizon": h, "t_hours": t_hours(b) if h else None, "anchor": _num(anchor) if h else None,
            "learned": learned(b) if h else False, "words": WORDS}


def mark(T: Any, block: dict | None, now: Any = None) -> dict:
    blk = block if isinstance(block, dict) else {}
    h = blk.get("horizon")
    if not is_unsettled(T, h):
        return {"unsettled": False, "settles_at": None, "until": "", "counted": True, "past": False}
    at = settles_at(T, h, blk.get("anchor"), blk.get("t_hours"))
    until, past = until_of(T, h, at, blk.get("t_hours"), now)
    return {"unsettled": True, "settles_at": at, "until": until, "counted": bool(blk.get("learned")), "past": past}


def earliest_until(Ts: Any, block: dict | None) -> str:
    blk = block if isinstance(block, dict) else {}
    h = blk.get("horizon")
    try:
        late = [float(t) for t in (Ts or []) if is_unsettled(t, h)]
    except (TypeError, ValueError):
        return ""
    return until_words(min(late), h, blk.get("anchor"), blk.get("t_hours")) if late else ""


def tip_words(m: dict | None, block: dict | None) -> str:
    if not isinstance(m, dict) or not m.get("unsettled"):
        return ""
    blk = block if isinstance(block, dict) else {}
    key = "chip_tip_learned" if blk.get("learned") or m.get("counted") is True else "chip_tip"
    return WORDS[f"{key}_past" if m.get("past") else key].format(until=m.get("until") or WORDS["until_one"])


def count_words(n: Any, u: Any) -> str:
    try:
        n_, u_ = int(n or 0), int(u or 0)
    except (TypeError, ValueError):
        return str(n)
    return WORDS["not_counted"].format(n=f"{n_:,}", u=f"{u_:,}") if u_ else f"{n_:,}"


def apart(u: Any, unit: str = "") -> str:
    try:
        if isinstance(u, str):
            v = u.strip()
        else:
            n = int(u or 0)
            v = (f"{n:,} {unit}" if unit else f"{n:,}") if n > 0 else ""
    except (TypeError, ValueError, OverflowError):
        return ""
    return " " + WORDS["not_counted"].format(n="", u=v).strip() if v else ""


def out_until(until: Any, n: Any = 2) -> str:
    try:
        one = int(n) == 1
    except (TypeError, ValueError, OverflowError):
        one = False
    if not until or until in (WORDS["until_one"], WORDS["until_none"]):
        return " " + WORDS["until_one" if one else "until_none"]
    return f" {until}" if one else WORDS["oldest"].format(until=until)


def split_words(settled: Any, late: Any, until: str = "", learned: bool = False) -> str:
    try:
        s, u = int(settled or 0), int(late or 0)
    except (TypeError, ValueError):
        return ""
    if not u:
        return WORDS["split_none"].format(s=f"{s:,}")
    if learned:
        return WORDS["split_learned"].format(s=f"{s:,}", u=f"{u:,}", until=until or WORDS["until_one"],
                                             them="it" if u == 1 else "them",
                                             the_oldest="it" if u == 1 else "the oldest",
                                             outcomes="an open outcome" if u == 1 else "open outcomes")
    return WORDS["split"].format(s=f"{s:,}", u=f"{u:,}", until=out_until(until, u))
