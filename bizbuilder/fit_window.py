from __future__ import annotations

import json
import pathlib
import re
import textwrap
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, p34
from . import unsettled as us
from . import workflow_schema

router = APIRouter()

MENUS_MIN = p34.WINDOW_MIN_MENUS
MENUS_MAX = 100_000
ROWS_MIN = 1_000
ROWS_MAX = 1_000_000_000
AMOUNTS = ("menus", "rows", "share")
FROM = "from"
ALLOWED = "menus, rows, share, from"
ONE_AMOUNT = "one amount at a time: menus, rows, share or from"
LABELLED_ONE_QTY_MIN = 100
TITLE = "Data used for the fit"
SELECT_TIP = ("How much of the collected history P34 is sent with each /validate and fit — the newest menus first. "
              "The current menu (T=0) and the sales tape always go whole; the files are never changed. A share "
              "follows the history: its number of menus is counted again at each fit.")
SHARE_TIP = ("The newest whole menus whose rows make up at most this share of the history's rows (data/menus, as the "
             "robot builds it), never fewer than 10 menus. It follows the history: the number of menus is counted "
             "again at each fit.")
ACTION = {"label": "Use for the next fits",
          "tip": "Send P34 this much history from the next /validate and fit on (a fit already running keeps what it "
                 "was sent). The robot is told; it keeps collecting the full history."}
TEXT = ("With every /validate and fit the app sends P34 only this much of data/menus — the history the robot builds "
        "(it may keep that bounded itself), not the raw archive — the newest menus first, plus the whole current menu "
        "(T=0) and the sales tape. The robot keeps collecting and building the full history. ")
TEXT_PAID = ("Less history fits faster and usually costs less on P34 (it bills the compute a fit takes); more gives "
             "P34 more to learn from.")
TEXT_CAPPED = (f"Less history fits faster and stays under the {p34.FREE_MAX_MENU_ROWS:,}-row cap of this install's "
               "fits; more gives P34 more to learn from.")
LINK_TIP = "Open “Data used for the fit” on the Data tab: how much of the history P34 is sent"
EXPLORE = {"label": "See the menus P34 is sent",
           "tip": "The History tab's Next build: the historical menus the next fit sends P34, each with its deals, "
                  "their outcomes and what P34 learns from them (prepared there when it is not yet — no P34 cost)"}
EXPLORE_SHORT = {"label": "explore them",
                 "tip": "The History tab's Next build: the historical menus the next fit sends P34, one by one"}
EXPLORE_HREF = "#/b/{bid}/history_menus?view=next"
NEVER_YOURSELF = ("Never change the amount yourself — not through the app's HTTP API either (CONNECT_AGENT.md is for "
                  "the member's own agents): it is the member's, and their agents' on their behalf.")
WAIT_RUNNING = "Counted at the next measurement (within 2 minutes)"
WAIT_CHANGED = ("The history changed since it was last counted: counted at the next measurement (within 2 "
                "minutes).")
WAIT_NO_HISTORY = ("Counted once there is a history: the last measurement found no historical menus in data/menus "
                   "(the robot builds it from what it collects).")
ANSWER_WORDS = {"ok": ("P34 was sent", ""),
                "p34": ("P34 was sent", " — P34 refused it (HTTP {status})"),
                "transport": ("The app sent P34", " — P34 did not answer (it may not have received it)"),
                "other": ("The app was sending P34", " — the request failed ({kind}); P34 may not have received it"),
                "late": ("Built for P34 but not sent (its menu expired):", ""),
                "value": ("Built for P34 but not sent (the tables could not be encoded):", ""),
                "history": ("Built for P34 but not sent (the app's check of the outcomes held it):", "")}
NOT_SENT = ("late", "value", "history")
_DIGITS = re.compile(r"[0-9]+")
DIGITS_MAX = 12
ECHO_MAX = 40
APP_COUNT_WORDS = "the app's count, by each menu's latest T"
APP_COUNT = f" ({APP_COUNT_WORDS})"
APP_TALLY_WORDS = "the app's count, by menu id"
LATE = {
    "outcomes": "P34 learns only the outcomes in the {s} settled menu{ss}; those in the {u} unsettled menu{us} are "
                "left out{until}",
    "outcomes_learned": "P34 learns the outcomes in the {u} unsettled menu{us} too, as open outcomes ({the_oldest} "
                        "stays unsettled {until})",
    "outcomes_kept": "P34 learns {n} outcome{ns} ({losses} loss{les}) from the {s} settled menu{ss}; those in the {u} "
                     "unsettled menu{us} are left out{until}",
    "outcomes_kept_learned": "P34 learns {n} outcome{ns} ({losses} loss{les}) from {m} menu{ms}, the {u} unsettled "
                             "one{us} included as open outcomes ({the_oldest} stays unsettled {until})",
    "outcomes_tally": "P34 learns only the outcomes in settled menus ({s} settled, {u} unsettled{until}: {count})",
    "outcomes_tally_learned": ("P34 learns the outcomes in unsettled menus too, as open outcomes ({u} unsettled; "
                               "{the_oldest} stays unsettled {until}; {count})"),
    "outcomes_short": "P34 learns only those in settled menus",
    "tip": "{u} of the {n} historical menus {verb} unsettled: P34 leaves {them} out{until}. {Their} write-off is still "
           "ahead, so none of {their} outcomes is final yet; {they_are} sent as {they_are}, and {each} enters a fit "
           "once it is written off.",
    "tip_learned": "{u} of the {n} historical menus {verb} unsettled: P34 learns {them} as {outcomes}; "
                   "{the_oldest} stays unsettled {until}.",
    "tip_past": "{u} of the {n} historical menus {verb} unsettled when this history was written: P34 leaves {them} "
                "out{until}. {They_are} sent as {they_are}, and {each} enters a fit once it is written off.",
    "tip_learned_past": "{u} of the {n} historical menus {verb} unsettled when this history was written: P34 learns "
                        "{them} as {outcomes} ({oldest_}{until}).",
    "split_measure": "{s} settled, {u} unsettled{until}",
    "split_measure_learned": ("{s} settled, {u} unsettled (counted as open outcomes; {the_oldest} stays unsettled "
                              "{until})"),
    "tip_measure": ("{u} of the {n} historical menus {verb} unsettled{until} ({count}). {Their} write-off is still "
                    "ahead, so none of {their} outcomes is final yet; {they_are} sent as {they_are}. P34 leaves "
                    "unsettled menus out until they are written off ({own})."),
    "tip_measure_past": ("{u} of the {n} historical menus {verb} unsettled when this history was written{until} "
                         "({count}). {They_are} sent as {they_are}. P34 leaves unsettled menus out until they are "
                         "written off ({own})."),
    "tip_measure_learned": ("{u} of the {n} historical menus {verb} unsettled ({count}); {the_oldest} stays unsettled "
                            "{until}. P34 learns unsettled menus as open outcomes, so they are counted."),
    "tip_measure_learned_past": ("{u} of the {n} historical menus {verb} unsettled when this history was written "
                                 "({count}; {oldest_}{until}). P34 learns unsettled menus as open outcomes, so they "
                                 "are counted."),
    "own_measure": "its own count is the History tab's, per request",
    "own_tally": "its own count is by menu and T, of complete rows",
    "until_one": us.WORDS["until_one"],
    "until_none": us.WORDS["until_none"],
    "labelled": "{n} with a known outcome{apart}",
    "starved_menus": "it holds {n} settled menu{s} (P34 needs at least {min}; {u} more {verb} unsettled{until})",
    "starved_count": " (" + APP_COUNT_WORDS + ")",
    "agents": "Menus whose write-off is still ahead (unsettled) are sent too, as they are: P34 leaves them out of the "
              "fit until they are written off, and every screen marks them — never drop, trim or relabel them for it.",
    "agents_learned": "Menus whose write-off is still ahead (unsettled) are sent too, as they are: P34 learns them as "
                      "open outcomes, and every screen marks them with the date they settle — never drop, trim or "
                      "relabel them for it.",
    "robot_rule": "P34 leaves the unsettled menus (write-off still ahead) out of the fit until they are written off; "
                  "the app sends them unchanged and every count of what P34 learns leaves them out — keep building "
                  "them as they are, never drop, trim or relabel them",
    "robot_rule_learned": "P34 learns the unsettled menus (write-off still ahead) as open outcomes; the app sends them "
                          "unchanged and marks them with the date they settle — keep building them as they are, never "
                          "drop, trim or relabel them",
    "robot_labelled": "; {n} settled menu{s} with an outcome",
    "robot_labelled_learned": "; {n} menu{s} with an outcome, {u} of them in unsettled menus",
    "robot_count": f" — {APP_COUNT_WORDS}",
    "pending": "which of them are unsettled is counted at the next measurement",
    "robot_pending": "P34 is sent {menus}; which of them are unsettled (write-off still ahead) is counted at the next "
                     "measurement",
}
WHOLE_SPLIT = ("labeled_menus", *getattr(p34, "UNSETTLED_KEYS", ("menus_unsettled", "labeled_menus_unsettled",
                                                                  "rows_unsettled", "labeled_rows_unsettled")),
               "unsettled_first_T", "max_labeled_rows_one_qty_settled")



def of(b: dict | str | None) -> dict:
    if isinstance(b, str):
        row = db.q1("SELECT fit_data FROM businesses WHERE id=?", (b,))
        return p34.norm_window((row or {}).get("fit_data"))
    return p34.window_of(b)


def parse(body: Any) -> tuple[dict, list[str]]:
    if not isinstance(body, dict):
        return {}, ['the body must be a JSON object: {"menus": N}, {"rows": K}, {"share": P}, {"from": X}, or {} for '
                    'all the data']
    errs = [f"unknown field {k!r} (allowed: {ALLOWED})" for k in body if k not in AMOUNTS and k != FROM]
    given = {k: v for k, v in body.items() if (k in AMOUNTS or k == FROM) and v is not None}
    if len(given) > 1:
        errs.append(ONE_AMOUNT)
    for k, v in given.items():
        if k == FROM:
            if p34._anchor(v) is None:
                errs.append(f"from: a menu's id — a text or a number, at most {p34.FROM_MAX} characters")
            continue
        if k == "share":
            if isinstance(v, bool) or not isinstance(v, int):
                errs.append(f"share: a whole percent from 1 to 100, not {type(v).__name__}")
            elif not 1 <= v <= 100:
                errs.append(f"share: a whole percent from 1 to 100 (got {v:,})")
            continue
        lo, hi = (MENUS_MIN, MENUS_MAX) if k == "menus" else (ROWS_MIN, ROWS_MAX)
        if isinstance(v, bool) or not isinstance(v, int):
            errs.append(f"{k}: a whole number from {lo:,} to {hi:,}, not {type(v).__name__}")
        elif not lo <= v <= hi:
            errs.append(f"{k}: from {lo:,} to {hi:,} (got {v:,})"
                        + (" — P34 needs at least 10 historical menus" if k == "menus" and v < lo else ""))
    if errs:
        return {}, errs
    if given.get("share") == 100:
        return {}, []
    if FROM in given:
        return {FROM: p34._anchor(given[FROM])}, []
    return ({k: int(v) for k, v in given.items()} if given else {}), []


def anchored(b: dict, window: Any) -> tuple[dict, list[str]]:
    win = p34.norm_window(window)
    if FROM not in win:
        return win, []
    how, st = placed(b, win[FROM])
    x = win[FROM]
    if how == "uncounted":
        return {}, [f"from: the history cannot be counted now, so menu {x} cannot be placed in it — try again after "
                    "the next measurement"]
    if how == "missing":
        return {}, [f"from: the history has no menu {x} (its menus are counted from data/menus as it is now)"]
    if how == "short":
        return {}, [f"from: from menu {x} on the history has {_plural(st['raw'], 'menu')} — P34 needs at least "
                    f"{MENUS_MIN}"]
    return {FROM: x, "kept": int(st["menus"])}, []


def placed(b: dict, menu: Any) -> tuple[str, dict | None]:
    st = p34.from_state(b.get("folder") or ".", {FROM: menu})
    if st is None:
        return "uncounted", None
    if st["missing"]:
        return "missing", st
    if st["raw"] < MENUS_MIN <= st["total"]:
        return "short", st
    return "ok", st


def follow(b: dict) -> bool:
    try:
        win = of(b)
        if FROM not in win:
            return False
        p34.measure(b.get("folder") or ".")
        how, st = placed(b, win[FROM])
        if how != "ok" or int(st["menus"]) == win.get("kept"):
            return False
        new = {FROM: win[FROM], "kept": int(st["menus"])}
        db.x("UPDATE businesses SET fit_data=? WHERE id=? AND fit_data=?",
             (json.dumps(p34.stored_window(new)), b["id"], b.get("fit_data") or ""))
        return True
    except Exception:
        return False


def store(b: dict, window: dict, who: str = caller.MEMBER, *, notify: bool = True) -> str:
    from . import businesses, orchestrator
    old, new = of(b), p34.norm_window(window)
    if new == old or (FROM in new and p34.window_setting(new) == p34.window_setting(old)):
        return said(old, old)
    agent = not caller.is_member(who) and notify
    before = _counts(_measured(b["id"]), old) if agent else None
    db.update_business(b["id"], fit_data=json.dumps(p34.stored_window(new)) if new else "")
    db.merge_meta(b["id"], fit_data_set={"by": who, "at": time.time(), "was": old or None})
    events.emit("user", f"fit data amount: {short(new)} (was {short(old)}) — set by {who}; P34 is sent "
                        f"{'all of data/menus' if not new else 'only the ' + short(new)} from the next fit on",
                business_id=b["id"])
    fresh = db.business(b["id"]) or b
    try:
        businesses.write_agents_md(fresh)
    except Exception as e:
        events.emit("error", f"could not rewrite AGENTS.md after the fit data amount changed: {e}", business_id=b["id"])
    orchestrator.measure_business(b["id"], fresh["folder"])
    events.state(b["id"], "datastream")
    m = _measured(b["id"])
    c = _counts(m, new) if new else None
    if agent:
        after = _counts(m, new)
        more = (not new and bool(old)) or bool(before and after and (after.get("rows") or 0) > (before.get("rows") or 0))
        try:
            db.notify(b["id"], "info", agent_change_words(fresh, who, old, new, more))
        except Exception as e:
            events.emit("error", f"could not notify the member of the fit data amount change: {e}", business_id=b["id"])
    return said(old, new, c, m.get("history") or {}, m)


def agent_change_words(b: dict, who: str, old: dict, new: dict, more: bool) -> str:
    """The member's notification when their agent changed the amount (store)."""
    return (f"{_cap1(who)} changed the fit data amount of “{b.get('name') or b.get('id')}”: {short(new)} (was "
            f"{short(old)}).") + (" Every fit now sends more history: it takes longer and costs more on P34."
                                  if more else "")



def _short(n: Any) -> str:
    if n is None:
        return "—"
    n = int(n)
    if abs(n) < 1000:
        return str(n)
    for div, suffix in ((1e3, "k"), (1e6, "M"), (1e9, "B")):
        v = n / div
        text = f"{v:.1f}" if abs(v) < 9.95 else f"{v:.0f}"
        if abs(float(text)) < 1000 or suffix == "B":
            return text.removesuffix(".0") + suffix
    return str(n)


def _plural(n: Any, word: str) -> str:
    n = int(n or 0)
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def _pct(a: Any, b: Any) -> str | None:
    a, b = int(a or 0), int(b or 0)
    if not b:
        return None
    if a == b:
        return "100%"
    r = round(100 * a / b)
    if a > 0 and r == 0:
        return "<1%"
    if a < b and r >= 100:
        return "99%"
    return f"{r}%"


def _pct_num(a: Any, b: Any) -> float | None:
    a, b = float(a or 0), float(b or 0)
    return round(100 * a / b, 1) if b else None


def _mb(n: Any) -> str:
    from .datastream import _size
    return _size(n)


def short(window: Any) -> str:
    win = p34.norm_window(window)
    if FROM in win:
        return f"menus from menu {win[FROM]} on" + (f" ({_plural(win['menus'], 'menu')})" if "menus" in win else "")
    if "menus" in win:
        if "share" in win:
            return f"newest menus up to {win['share']}% of the history's rows ({_plural(win['menus'], 'menu')})"
        return f"newest {win['menus']:,} menus"
    if win.get("cap") and win.get("horizon"):
        return (f"settled menus first, newest first, up to {_short(win['rows'])} rows (the app's cap: P34's limit; "
                "menus still within their write-off only after them)")
    if win.get("cap"):
        return f"newest menus up to {_short(win['rows'])} rows (the app's cap: P34's limit)"
    if "rows" in win:
        return f"newest menus up to {_short(win['rows'])} rows"
    if "share" in win:
        return f"newest menus up to {win['share']}% of the history's rows"
    return "all the data"


def _cap1(text: str) -> str:
    return text[:1].upper() + text[1:]


def _the(window: Any) -> str:
    return short(window) if not p34.norm_window(window) else f"the {short(window)}"


def said(old: dict, new: dict, c: dict | None = None, h: dict | None = None, measured: dict | None = None) -> str:
    """The toast after PUT …/data/fit-window."""
    if new == old:
        return f"Unchanged — P34 is already sent {_the(new)}."
    sp = measured_split(c, measured) if c and measured is not None else None
    late = f": {app_count(sp['split'])};" if sp and sp["unsettled"] else ","
    tail = ""
    if FROM in new and c and h and h.get("menus"):
        tail = (f" — now {c.get('menus') or 0:,} of {_plural(h['menus'], 'menu')}{late} and every menu added from now "
                "on")
    elif "share" in new and c and h and h.get("menus"):
        what = (f"{_short(c.get('rows'))} of {_short(h.get('rows'))} rows ({_pct(c.get('rows'), h.get('rows'))}")
        if _floored(c, h, new):
            tail = (f" — now the newest {c.get('menus') or 0:,} of {_plural(h['menus'], 'menu')}{late} {what}: P34's "
                    f"floor of {MENUS_MIN} menus)")
        else:
            tail = f" — now {c.get('menus') or 0:,} of {_plural(h['menus'], 'menu')}{late} {what})"
    return f"From the next fit on, P34 is sent {_the(new)}{tail}."


def app_count(text: str, words: str = APP_COUNT_WORDS) -> str:
    t = (text or "").rstrip()
    return f"{t[:-1]}; {words})" if t.endswith(")") else f"{t} ({words})"


def _counts_text(c: dict | None, h: dict, *, menus: bool = True, pct: bool = False,
                 measured: dict | None = None, split: bool = True, count: bool = False) -> str:
    if not c:
        return ""
    share = _pct(c.get("rows"), h.get("rows")) if pct else None
    sp = measured_split(c, measured) if measured is not None else None
    late = sp if sp and sp["unsettled"] else None
    labelled = f"{_short(c.get('labeled_rows'))} with a known outcome" if c.get("labeled_rows") else "no known outcome"
    if late and not late["learned"] and late["labeled_rows_unsettled"] and late["labeled_rows"] is not None:
        labelled = LATE["labelled"].format(n=_short(late["labeled_rows"]),
                                           apart=us.apart(_short(late["labeled_rows_unsettled"])))
        if count and not split:
            labelled = app_count(labelled)
    shown = (app_count(late["split"]) if count else late["split"]) if late and split else ""
    parts = [f"{c.get('menus', 0):,} of {_plural(h.get('menus') or 0, 'menu')}" if menus and h.get("menus") else "",
             shown,
             f"{_short(c.get('rows'))} of {_short(h.get('rows'))} rows" + (f" ({share})" if share else ""),
             labelled]
    return " · ".join(p for p in parts if p)


def _counts(measured: dict, window: dict) -> dict | None:
    h = measured.get("history") or {}
    if not window:
        if not h:
            return None
        return {**{k: h.get(k) for k in ("menus", "rows", "labeled_rows", "max_labeled_rows_one_qty")},
                **{k: h[k] for k in WHOLE_SPLIT if k in h}}
    w = measured.get("window") or {}
    if w.get("spec") == window and w.get("history"):
        return w["history"]
    if FROM in window:
        return None
    k, v = next(iter(window.items()))
    pick = (measured.get("recent") or {}).get(k) or {}
    if str(v) in pick:
        return pick[str(v)]
    if h and ((k == "menus" and v >= (h.get("menus") or 0)) or (k == "rows" and v >= (h.get("rows") or 0))
              or (k == "share" and v >= 100)):
        return _counts(measured, {})
    return None


def _floored(c: dict | None, h: dict, window: Any) -> bool:
    if not c:
        return False
    if "loose_rows" in h:
        return bool(c.get("floored"))
    win = p34.norm_window(window)
    return "rows" in win and "menus" not in win and (c.get("rows") or 0) > win["rows"]


def _measured(bid: str) -> dict:
    row = db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}
    m = db.jload(row.get("measured"), {})
    return m if isinstance(m, dict) else {}


def _measured_now(b: dict) -> tuple[dict, bool]:
    m = _measured(b["id"])
    try:
        from . import datastream
        s = datastream.as_shown(b, m) or m
        return s, bool(s.get("split_pending"))
    except Exception:
        return m, False


def _unsplit(m: dict) -> dict:
    def drop(c: Any) -> Any:
        return {k: v for k, v in c.items() if k not in p34.SPLIT_KEYS} if isinstance(c, dict) else c
    out = {k: v for k, v in m.items() if k != "unsettled"}
    out["history"] = drop(m.get("history"))
    for k in ("window", "capped"):
        if isinstance(m.get(k), dict):
            out[k] = {**{n: v for n, v in m[k].items() if n != "horizon"}, "history": drop(m[k].get("history"))}
    if isinstance(m.get("recent"), dict):
        out["recent"] = {k: {n: drop(c) for n, c in v.items()} if isinstance(v, dict) else v
                         for k, v in m["recent"].items()}
    return out


def _meta(b: dict) -> dict:
    m = b.get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else m
    return m if isinstance(m, dict) else {}



def _int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def block_of(b: dict | None, measured: dict | None = None) -> dict:
    blk = (measured or {}).get("unsettled") if isinstance(measured, dict) else None
    if isinstance(blk, dict):
        return blk
    try:
        return us.info(b or {}, None)
    except Exception:
        return {}


def past(b: dict | None, sent: Any, *, at: Any = None, base: dict | None = None) -> dict:
    when = at if at is not None or not isinstance(sent, dict) else sent.get("at")
    out = {"block": base, "at": when, "head": None}
    try:
        if not past_reads(sent):
            return out
        rq = sent.get("request") if isinstance(sent.get("request"), dict) else {}
        rid = rq.get("id") if isinstance(rq.get("id"), str) else None
        blk = dict(base if isinstance(base, dict) else block_of(b))
        bid = (b or {}).get("id")
        from . import p34_confirm, p34_request
        head = p34_request.summary_head(bid, rid) if rid and bid else None
        if rid and bid:
            blk["learned"] = bool(p34_confirm.request_learned(b, rid))
        h = head if isinstance(head, dict) else {}
        anchor = next((v for v in (rq.get("anchor"), h.get("anchor"), h.get("built_at"), out["at"])
                       if us.finite(v) is not None), None)
        return {"block": blk, "at": anchor, "head": head}
    except Exception:
        return out


def past_reads(sent: Any) -> bool:
    if not isinstance(sent, dict) or sent.get("part") == "menu":
        return False
    d = sent.get("dates") if isinstance(sent.get("dates"), dict) else None
    rq = sent.get("request") if isinstance(sent.get("request"), dict) else {}
    return bool(_int((d or {}).get("unsettled_menus"))
                or (isinstance(rq.get("id"), str) and (d is None or _int(d.get("horizon")))))


def _dated(until: Any) -> str:
    w = until.strip() if isinstance(until, str) else ""
    return "" if w in (LATE["until_none"], LATE["until_one"]) else w


def oldest(until: str, u: Any) -> str:
    return us.out_until(_dated(until), _int(u) or 0)


def they(u: Any) -> dict:
    return dict(zip(("them", "their", "Their", "they_are", "They_are", "each", "the_oldest", "oldest_", "outcomes"),
                    ("it", "its", "Its", "it is", "It is", "it", "it", "", "an open outcome") if _int(u) == 1 else
                    ("them", "their", "Their", "they are", "They are", "each", "the oldest", "the oldest ",
                     "open outcomes")))


def late_tip(n: int, u: int, until: str, learned: bool, made: bool = False, past: bool = False) -> str:
    verb = ("was" if u == 1 else "were") if made or past else ("is" if u == 1 else "are")
    key = ("tip_learned" if learned else "tip") + ("_past" if past else "")
    return LATE[key].format(u=f"{u:,}", n=f"{n:,}", verb=verb, **they(u),
                            until=(_dated(until) or LATE["until_one"]) if learned else oldest(until, u))


def measure_tip(n: int, u: int, until: str, learned: bool, past: bool = False, *, made: bool = False,
                tally: bool = False) -> str:
    verb = ("was" if u == 1 else "were") if past or made else ("is" if u == 1 else "are")
    key = ("tip_measure_learned" if learned else "tip_measure") + ("_past" if past else "")
    return LATE[key].format(u=f"{u:,}", n=f"{n:,}", verb=verb, **they(u),
                            until=(_dated(until) or LATE["until_one"]) if learned else oldest(until, u),
                            count=APP_TALLY_WORDS if tally else APP_COUNT_WORDS,
                            own=LATE["own_tally" if tally else "own_measure"])


def measure_split_words(settled: Any, late: Any, until: str = "", learned: bool = False) -> str:
    s, u = _int(settled) or 0, _int(late) or 0
    if learned:
        return LATE["split_measure_learned"].format(s=f"{s:,}", u=f"{u:,}", until=_dated(until) or LATE["until_one"],
                                                    **they(u))
    return LATE["split_measure"].format(s=f"{s:,}", u=f"{u:,}", until=oldest(until, u))


def measured_split(c: dict | None, measured: dict | None) -> dict | None:
    try:
        return _measured_split(c, measured)
    except Exception:
        return None


def _measured_split(c: dict | None, measured: dict | None) -> dict | None:
    if not isinstance(c, dict) or _int(c.get("menus_unsettled")) is None:
        return None
    blk = (measured or {}).get("unsettled") if isinstance(measured, dict) else None
    blk = blk if isinstance(blk, dict) else {}
    learned = bool(blk.get("learned"))
    n, u = _int(c.get("menus")) or 0, max(0, _int(c.get("menus_unsettled")) or 0)
    lm, lmu = _int(c.get("labeled_menus")), _int(c.get("labeled_menus_unsettled"))
    lr, lru = _int(c.get("labeled_rows")), _int(c.get("labeled_rows_unsettled"))
    first = c.get("unsettled_first_T")
    until, at = "", None
    if u and first is not None:
        try:
            until = us.until_words(first, blk.get("horizon"), blk.get("anchor"), blk.get("t_hours"))
            at = us.settles_at(first, blk.get("horizon"), blk.get("anchor"), blk.get("t_hours"))
        except Exception:
            until, at = "", None
    s, past = max(0, n - u), at is not None and at < time.time()
    return {"unsettled": bool(u), "menus": n, "settled_menus": s, "unsettled_menus": u,
            "labeled_menus": lm if learned or lm is None or lmu is None else max(0, lm - lmu),
            "labeled_menus_unsettled": lmu,
            "labeled_rows": lr if learned or lr is None or lru is None else max(0, lr - lru),
            "labeled_rows_unsettled": lru, "until": until, "settles_at": at, "past": past, "learned": learned,
            "counted": learned, "split": measure_split_words(s, u, until, learned) if u else "",
            "tip": measure_tip(n, u, until, learned, past=past) if u else ""}


def request_marks(sent: dict | None, block: dict | None = None, *, at: Any = None, until: str = "",
                  until_at: Any = None, head: dict | None = None) -> dict | None:
    try:
        return _request_marks(sent, block, at, until, head, until_at)
    except Exception:
        return None


def _request_marks(sent: dict | None, block: dict | None, at: Any, until: str, head: dict | None,
                   until_at: Any = None) -> dict | None:
    if not isinstance(sent, dict) or sent.get("part") == "menu":
        return None
    d = sent.get("dates") if isinstance(sent.get("dates"), dict) else {}
    tot = (head or {}).get("totals") if isinstance(head, dict) else None
    if isinstance(tot, dict) and _int(tot.get("unsettled_menus")) is not None:
        c, h, n = tot, head.get("horizon") or d.get("horizon"), _int(tot.get("menus"))
        tally = False
    elif _int(d.get("unsettled_menus")) is not None:
        c, h, n = d, d.get("horizon"), _int(sent.get("history_menus"))
        tally = True
    else:
        return None
    blk = block if isinstance(block, dict) else {}
    learned = bool(blk.get("learned"))
    s, u = max(0, _int(c.get("settled_menus")) or 0), max(0, _int(c.get("unsettled_menus")) or 0)
    if not u and not _int(h):
        return None
    n = n if n is not None and n >= s + u else s + u
    words, ts = "", None
    first = c.get("unsettled_first_T", d.get("unsettled_first_T"))
    when = at if at is not None else sent.get("at")
    if u and first is not None:
        try:
            words = us.until_words(first, h, when, blk.get("t_hours"))
            ts = us.settles_at(first, h, when, blk.get("t_hours"))
        except Exception:
            words, ts = "", None
    if u and not words:
        words, ts = until or "", us.finite(until_at) if until else None
    past = ts is not None and ts < time.time()
    if not u:
        split, tip = "", ""
    elif tally:
        split, tip = measure_split_words(s, u, words, learned), measure_tip(n, u, words, learned, past, made=True,
                                                                            tally=True)
    else:
        split, tip = us.split_words(s, u, _dated(words), learned=learned), late_tip(n, u, words, learned, True, past)
    return {"unsettled": bool(u), "menus": n, "settled_menus": s, "unsettled_menus": u, "horizon": _int(h),
            "until": words, "settles_at": ts, "past": past, "learned": learned,
            "counted": learned, "split": split, "tip": tip, "tally": tally}


def _starved_why(win: dict, h: dict, sent: dict | None, measured: dict | None = None) -> tuple[list[str], bool]:
    """(The floors the whole history meets and the history `sent` (one amount's counts) does not, whether any of them is counted on the split)."""
    if not h or not sent:
        return [], False
    why, marked = [], False
    hs = measured_split(h, measured) if measured is not None else None
    ss = measured_split(sent, measured) if measured is not None else None
    split = bool(hs and ss and not ss["learned"])
    lab = ss["labeled_rows"] if split and ss["labeled_rows"] is not None else sent.get("labeled_rows")
    lab_h = hs["labeled_rows"] if split and hs["labeled_rows"] is not None else h.get("labeled_rows")
    if not lab and lab_h:
        why.append(f"none of its rows has a known outcome (the whole history has {_short(lab_h)})" if not split else
                   f"none of the rows of its settled menus has a known outcome (the whole history's settled menus "
                   f"have {_short(lab_h)})")
        marked = marked or split
    menus_n, menus_h = (ss["settled_menus"], hs["settled_menus"]) if split else (sent.get("menus") or 0,
                                                                                   h.get("menus") or 0)
    if menus_n < MENUS_MIN <= menus_h:
        u = ss["unsettled_menus"] if split else 0
        why.append(LATE["starved_menus"].format(n=f"{menus_n:,}", s="" if menus_n == 1 else "s", min=MENUS_MIN,
                                                u=f"{u:,}", verb="is" if u == 1 else "are",
                                                until=oldest(ss["until"], u)) if u else
                   f"it holds {menus_n} settled menus (P34 needs at least {MENUS_MIN})" if split else
                   f"it holds {menus_n} menus (P34 needs at least {MENUS_MIN})")
        marked = marked or split
    key = "max_labeled_rows_one_qty_settled" if split and "max_labeled_rows_one_qty_settled" in sent \
        and "max_labeled_rows_one_qty_settled" in h else "max_labeled_rows_one_qty"
    one, one_h = sent.get(key), h.get(key)
    if one is not None and one < LABELLED_ONE_QTY_MIN <= (one_h or 0):
        settled = key.endswith("_settled")
        what = "labelled rows in settled menus" if settled else "labelled rows"
        why.append(f"its best quantity has {one:,} {what} (P34 wants at least {LABELLED_ONE_QTY_MIN}; the "
                   f"whole history has {one_h:,})")
        marked = marked or settled
    return why, marked


def _starved_text(win: dict, h: dict, sent: dict | None, measured: dict | None = None) -> str | None:
    why, marked = _starved_why(win, h, sent, measured)
    if not why:
        return None
    return f"{_cap1(_the(win))} leave P34 too little to learn from{LATE['starved_count'] if marked else ''}: " + \
        "; ".join(why) + " — choose more data under “Data used for the fit”."


def _over_cap_why(win: dict, total: int) -> str | None:
    """The sentence for an amount that still sends `total` rows (history + current menu) over this install's cap."""
    if total <= p34.FREE_MAX_MENU_ROWS:
        return None
    return (f"{_cap1(_the(win))} still send {total:,} rows with the current menu — over the "
            f"{p34.FREE_MAX_MENU_ROWS:,}-row cap of this install's fits; choose less data under “Data used for the fit”.")


def starved(b: dict, measured: dict | None = None) -> str | None:
    win = of(b)
    if not win:
        return None
    measured = _measured(b["id"]) if measured is None else measured
    h, w = measured.get("history") or {}, measured.get("window") or {}
    sent = w.get("history") if w.get("spec") == win else None
    return _starved_text(win, h, sent, measured)


def over_cap(b: dict, measured: dict | None = None) -> str | None:
    win = of(b)
    if not win:
        return None
    measured = _measured(b["id"]) if measured is None else measured
    w = measured.get("window") or {}
    sent = w.get("history") if w.get("spec") == win else None
    if not sent or not _capped():
        return None
    return _over_cap_why(win, (sent.get("rows") or 0) + ((measured.get("current") or {}).get("rows") or 0))


def slow(b: dict) -> str | None:
    try:
        from . import calc_budget, menus, p34_context
        ev = menus.fit_need(b)
        sz = ev.get("size")
        valid = p34_context._validity(b, None) if sz and menus.less_history_helps(ev) else None
        if valid is None:
            return None
        reserve = float(calc_budget.reserve_s(menus.latest(b["id"])))
        need = float(ev["need_s"])
        if need <= valid - reserve:
            return None
        late, v, r = ev.get("late"), menus._span(valid), menus._span(reserve)
        if late:
            k, had = menus.late_count(late), menus._span(float(late["bound_s"]))
            head = (f"Full fits on this much history (about {_short(late.get('rows') or sz['rows'])} rows) take longer "
                    f"than a menu stays valid ({v}) less the {r} kept for building the cart: "
                    + (f"the first one gave no answer within the {had} it had." if k < 2 else
                       f"the last {k} gave no answer in time (the last one had {had})."))
        else:
            head = (f"Full fits on this much history (about {_short(sz['rows'])} rows) take about {menus._span(need)} "
                    f"to a first answer here — longer than a menu stays valid ({v}) less the {r} kept for building "
                    "the cart.")
        refused = need > valid
        if menus.builds_ahead(b):
            return head + (" The app builds P34's context ahead of the menus instead, and each menu reuses it in "
                           "minutes" + ("; a menu whose fit would have to build it is not sent" if refused else "")
                           + ". Less history makes full fits faster.")
        deep = (" Less history makes full fits faster — P34's deeper analysis needs about "
                f"{p34.DEEP_MENUS} menus with outcomes.")
        if refused:
            return head + (" Such fits are not sent, so their menus expire without a fit (one a day still goes, to "
                           "check whether P34 is faster).") + deep
        return head + f" Such fits still go, but leave the cart less than those {r} to be built." + deep
    except Exception:
        return None


def _capped() -> bool:
    from . import account
    key = account.p34_key()
    return not key or account.is_free_key(key)


def _cap(capped: bool, total_rows: int | None, current_rows: int | None) -> str:
    total = (total_rows or 0) + (current_rows or 0)
    return f" · over the {p34.FREE_MAX_MENU_ROWS:,}-row cap" if capped and total > p34.FREE_MAX_MENU_ROWS else ""


def _est_bytes(b: dict, measured: dict, hist_rows: int, cur_rows: int, sales_rows: int) -> tuple[int | None, str]:
    last = _meta(b).get("last_request") or {}
    try:
        mb, sb, by = last.get("menus_bytes"), last.get("sales_bytes"), last.get("bytes")
        rows = (last.get("history_rows") or 0) + (last.get("current_rows") or 0)
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (mb, sb, by)) and rows > 0:
            ls = last.get("sales_rows") or 0
            est = mb / rows * (hist_rows + cur_rows) + (sb * sales_rows / ls if ls else sb) + (by - mb - sb)
            return int(round(est)), "estimated from the last request's size"
    except (TypeError, ValueError, ZeroDivisionError):
        pass
    files, h = measured.get("files") or {}, measured.get("history") or {}
    mf = files.get("menus") or {}
    if str(mf.get("path") or "").endswith(".parquet") and h.get("rows") and mf.get("bytes"):
        own_cur = "current_menu" not in files
        file_rows = h["rows"] + (((measured.get("current") or {}).get("rows") or 0) if own_cur else 0)
        part = mf["bytes"] / file_rows * (hist_rows + (cur_rows if own_cur else 0))
        for name in ("current_menu", "sales"):
            f = files.get(name) or {}
            if str(f.get("path") or "").endswith(".parquet"):
                part += f.get("bytes") or 0
        return int(round(4 / 3 * part)), "estimated from the table files' sizes (no request yet)"
    return None, "size known after the first request"


def _option_words(b: dict, measured: dict, window: dict, c: dict | None, base: str,
                  capped: bool | None = None) -> tuple[str, str, str | None]:
    h = measured.get("history") or {}
    cur_rows = (measured.get("current") or {}).get("rows") or 0
    sales_rows = (measured.get("sales") or {}).get("rows") or 0
    win = p34.norm_window(window)
    if capped is None:
        capped = _capped() if h else False
    label, floor = base, None
    if c and _floored(c, h, win):
        n = c.get("menus") or 0
        pr = _pct(c.get("rows"), h.get("rows"))
        if "rows" in win:
            label = (f"Up to {_short(win['rows'])} rows → the newest {_plural(n, 'menu')}, {_short(c.get('rows'))} "
                     f"rows (P34 needs at least {MENUS_MIN})")
            amount = f"up to {_short(win['rows'])} rows"
        elif FROM in win:
            label = f"From menu {win[FROM]} on → the newest {_plural(n, 'menu')} (P34 needs at least {MENUS_MIN})"
            amount = f"from menu {win[FROM]} on"
        else:
            label = (f"Newest menus up to {win.get('share')}% of the history's rows → the newest {_plural(n, 'menu')} "
                     f"(P34 needs at least {MENUS_MIN})")
            amount = f"{win.get('share')}%"
        floor = f"P34 needs at least {MENUS_MIN} menus: {amount} sends the newest {_plural(n, 'menu')}" + \
            (f" — {pr} of the rows" if pr else "")
    if c and win:
        pr, pm = _pct(c.get("rows"), h.get("rows")), _pct(c.get("menus"), h.get("menus"))
        bits = [x for x in (f"{pr} of rows" if pr else "", f"{pm} of menus" if pm else "") if x]
        if bits:
            label += " — " + ", ".join(bits)
    if not c:
        return label, "", floor
    rows = c.get("rows") or 0
    sub = _counts_text(c, h, menus="menus" not in win, measured=measured, count=True) + _cap(capped, rows, cur_rows)
    req, req_all = rows + cur_rows + sales_rows, (h.get("rows") or 0) + cur_rows + sales_rows
    if win:
        pq = _pct(req, req_all)
        sub += f" · the request: {_short(req)} of {_short(req_all)} rows" + (f" ({pq})" if pq else "")
    else:
        sub += f" · the request: {_short(req_all)} rows"
    est, _basis = _est_bytes(b, measured, rows, cur_rows, sales_rows)
    sub += f" · about {_mb(est)}" if est else " · size known after the first request"
    if h and not capped and rows + cur_rows > p34.P34_MAX_MENU_ROWS:
        sub += (f" · over P34's {p34.P34_MAX_MENU_ROWS:,}-row limit: the app sends only the newest whole menus up to "
                f"{_short(p34.cap_rows(cur_rows))} rows")
    elif h and not capped and rows + cur_rows > p34.LARGE_REQUEST_ROWS:
        sub += f" · over {p34.LARGE_REQUEST_ROWS:,} menu rows: slow to upload and ground"
    return label, sub, floor


def _whole(measured: dict) -> str | None:
    """What always goes whole, whatever the amount, and its share of the full request (None before a measurement)."""
    h = measured.get("history") or {}
    if not h:
        return None
    cur_rows = (measured.get("current") or {}).get("rows") or 0
    sales_rows = (measured.get("sales") or {}).get("rows") or 0
    loose = h.get("loose_rows") or 0
    req_all = (h.get("rows") or 0) + cur_rows + sales_rows
    parts = [f"the current menu ({_short(cur_rows)} rows)"]
    if loose:
        parts.append(f"the {_short(loose)} rows without a menu id")
    tape = f"the sales tape ({_short(sales_rows)} rows)" if sales_rows else "no sales tape"
    text = f"Always sent whole, whatever the amount: {', '.join(parts)} and {tape}"
    pw = _pct(cur_rows + sales_rows + loose, req_all)
    if pw:
        text += f" — {pw} of the full request ({_short(req_all)} rows)"
    if (h.get("menus") or 0) > MENUS_MIN:
        small = _counts(measured, {"menus": MENUS_MIN})
        ps = _pct((small.get("rows") or 0) + cur_rows + sales_rows, req_all) if small else None
        if ps:
            text += f"; the smallest amount (the newest {MENUS_MIN} menus) sends {ps} of it"
    return text + "."


def _distinct(opts: list[dict], sent: dict[str, Any], menus_n: int) -> list[dict]:
    out: list[dict] = []
    seen: dict[int, int] = {}
    for o in opts:
        n = sent.get(o["id"])
        if o["id"] == "all" or n is None or o["id"].startswith(f"{FROM}:"):
            out.append(o)
            continue
        if n >= menus_n and not o["selected"]:
            continue
        j = seen.get(n)
        if j is None:
            seen[n] = len(out)
            out.append(o)
        elif o["selected"]:
            out[j] = o
    return out


def _not_measured(b: dict) -> str | None:
    """Why the business is not measured now (orchestrator.business_tick measures only a business that runs, while the machine allows work), in words — or None."""
    word = {"paused": "switched off", "archived": "archived", "budget": "paused for the token budget",
            "resources": "paused for the machine's resources"}.get(b.get("status") or "")
    if word:
        return word
    try:
        from . import ops
        return None if ops.work_allowed() else "paused for the machine's resources"
    except Exception:
        return None


def _wait(b: dict, measured: dict) -> str:
    if measured and not measured.get("history"):
        return WAIT_NO_HISTORY
    word = _not_measured(b)
    if not word:
        return WAIT_RUNNING
    if (measured.get("recent") or {}).get("share"):
        chips = "/".join(str(p) for p in p34.SHARE_PRESETS) + "%"
        return (f"Not counted while the business is {word}: the {chips} chips show their last counts; any other "
                "amount is counted once it runs again.")
    return f"Not counted while the business is {word}: any amount is counted once it runs again."


def _base(window: dict) -> str:
    """The plain name of an amount, as the card's select offers it."""
    if not window:
        return "All the data"
    if FROM in window:
        return f"From menu {window[FROM]} on"
    if "menus" in window and "share" not in window:
        return f"Newest {window['menus']:,} menus"
    if "rows" in window:
        return f"Up to {_short(window['rows'])} rows (whole menus, at least {MENUS_MIN})"
    return _cap1(short(window))


def _oid(window: dict) -> str:
    if FROM in window:
        return f"{FROM}:{window[FROM]}"
    return "all" if not window else f"{next(iter(window))}:{next(iter(window.values()))}"


AUDIT_FROM = "From menu {menu} on — where the outcome audit found the outcomes' evidence changes"
LOST = ("Menu {menu}, where this amount starts, is no longer in the history: P34 is sent {what} instead — set the "
        "amount again under “Data used for the fit”.")


def anchor_lost(b: dict, measured: dict | None = None) -> str | None:
    win = of(b)
    if FROM not in win:
        return None
    measured = _measured(b["id"]) if measured is None else measured
    w = measured.get("window") or {}
    sent = w.get("history") if w.get("spec") == win else None
    if not sent or not sent.get("from_missing"):
        return None
    what = f"the newest {_plural(sent.get('menus') or 0, 'menu')} (what it kept when it was set)" if win.get("kept") \
        else "all the data"
    return LOST.format(menu=win[FROM], what=what)


def _audit_from(b: dict) -> str | None:
    try:
        from . import outcome_audit, profile
        sp = profile.audit_split(b["id"])
        if outcome_audit._is_split(sp) and p34._anchor(sp.get("menu")) is not None:
            return p34._anchor(sp.get("menu"))
    except Exception:
        pass
    return None


def _outcome_parts(lab: dict) -> list[str]:
    calc = int(lab.get("calculated") or 0)
    parts = [f"{_short(lab.get('observed') or 0)} observed"]
    if calc:
        parts.append(f"{_short(calc)} calculated")
    parts += [f"{_short(lab.get('speculated') or 0)} speculated", f"{_short(lab.get('ours') or 0)} ours"]
    if lab.get("unstated"):
        parts.append(f"{_short(lab['unstated'])} not classified")
    return parts


def outcome_words(sent: dict | None, block: dict | None = None, *, at: Any = None, until: str = "",
                  head: dict | None = None) -> dict:
    lab = sent.get("labels") if isinstance(sent, dict) else None
    if not isinstance(lab, dict):
        return {"short": "", "label": ""}
    parts = _outcome_parts(lab)
    label = "outcomes sent: " + " · ".join(parts) + f"; {_short(lab.get('none') or 0)} without an outcome"
    short = "outcomes: " + ", ".join(parts)
    if sent.get("policy") == "observed":
        bl = sent.get("blanked") if isinstance(sent.get("blanked"), dict) else {}
        left = [x for x in (f"{_short(bl['speculated'])} speculated" if bl.get("speculated") else "",
                            f"{_short(bl['unstated'])} not classified" if bl.get("unstated") else "") if x]
        label += " — the outcome policy (observed, calculated and ours only)"
        if left:
            one = sum(int(bl.get(k) or 0) for k in ("speculated", "unstated")) == 1
            label += f" left {' and '.join(left)} outcome{'' if one else 's'} out"
            short += f"; {' and '.join(left)} left out"
        if bl.get("sales"):
            n = int(bl["sales"])
            label += f"{' and' if left else ''} dropped {_short(n)} speculated sales row{'' if n == 1 else 's'}"
        if not left and not bl.get("sales"):
            label += " left nothing out"
    bl = sent.get("blanked") if isinstance(sent.get("blanked"), dict) else {}
    if isinstance(bl.get("methods"), dict) and bl["methods"]:
        from .label_policy import BLANK_WORDS
        ids = ", ".join(sorted(bl["methods"]))
        n = sum(int(v or 0) for v in bl["methods"].values())
        label += BLANK_WORDS["sent"].format(methods=ids, n=_short(n), s="" if n == 1 else "s")
        ns = sum(int(v or 0) for v in (bl.get("method_sales") or {}).values()) \
            if isinstance(bl.get("method_sales"), dict) else 0
        if ns:
            label += BLANK_WORDS["sent_sales"].format(n=_short(ns), s="" if ns == 1 else "s")
        short += BLANK_WORDS["sent_short"].format(methods=ids, n=_short(n))
    if isinstance(sent.get("risk"), dict):
        from . import risk_cut
        more, more_short = risk_cut.sent_words(sent, _short)
        label += more
        short += more_short
    sl = sent.get("sales_labels") if isinstance(sent.get("sales_labels"), dict) else {}
    if any(sl.get(k) for k in p34.LABEL_CLASSES):
        label += "; sales tape: " + " · ".join(_outcome_parts(sl))
    mk = request_marks(sent, block, at=at, until=until, head=head)
    if mk and mk["unsettled"] and mk.get("tally"):
        s_, u_ = mk["settled_menus"], mk["unsettled_menus"]
        if mk["learned"]:
            label += " — " + LATE["outcomes_tally_learned"].format(u=f"{u_:,}", **they(u_), count=APP_TALLY_WORDS,
                                                                   until=_dated(mk["until"]) or LATE["until_one"])
        else:
            label += " — " + LATE["outcomes_tally"].format(s=f"{s_:,}", u=f"{u_:,}", until=oldest(mk["until"], u_),
                                                           count=APP_TALLY_WORDS)
            short = short.replace("outcomes:", "outcomes sent:", 1) + "; " + LATE["outcomes_short"]
    elif mk and mk["unsettled"]:
        s_, u_ = mk["settled_menus"], mk["unsettled_menus"]
        sg = _kept_signs(head, mk["learned"])
        if mk["learned"]:
            until_ = _dated(mk["until"]) or LATE["until_one"]
            label += " — " + (LATE["outcomes_kept_learned"].format(
                **sg, m=f"{s_ + u_:,}", ms="" if s_ + u_ == 1 else "s", u=f"{u_:,}", us="" if u_ == 1 else "s",
                until=until_, the_oldest=they(u_)["the_oldest"]) if sg else LATE["outcomes_learned"].format(
                    u=f"{u_:,}", us="" if u_ == 1 else "s", until=until_, the_oldest=they(u_)["the_oldest"]))
        else:
            words = LATE["outcomes_kept"] if sg else LATE["outcomes"]
            label += " — " + words.format(**(sg or {}), s=f"{s_:,}", ss="" if s_ == 1 else "s", u=f"{u_:,}",
                                          us="" if u_ == 1 else "s", until=oldest(mk["until"], u_))
            short = short.replace("outcomes:", "outcomes sent:", 1) + "; " + LATE["outcomes_short"]
    return {"short": short, "label": label}


def _kept_signs(head: dict | None, learned: bool) -> dict | None:
    if not isinstance(head, dict):
        return None
    exp = head.get("expected") if isinstance(head.get("expected"), dict) else {}
    tot = head.get("totals") if isinstance(head.get("totals"), dict) else {}
    sg = exp.get("label_signs_if_unsettled_learned") if learned else exp.get("label_signs")
    sg = sg if isinstance(sg, dict) else tot.get("as_sent" if learned else "learned")
    sg = sg if isinstance(sg, dict) else {}
    n, lo = _int(sg.get("labelled")), _int(sg.get("losses"))
    if n is None or lo is None:
        return None
    return {"n": f"{n:,}", "ns": "" if n == 1 else "s", "losses": f"{lo:,}", "les": "" if lo == 1 else "es"}


def groups_words(f: dict | None) -> str:
    lab, unl = (f or {}).get("p34_labeled"), (f or {}).get("p34_unlabeled")
    if not isinstance(lab, (int, float)) or not isinstance(unl, (int, float)) or isinstance(lab, bool) \
            or isinstance(unl, bool):
        return ""
    share = _pct(lab, int(lab) + int(unl))
    return (f"P34 grounded {_short(lab)} labelled and {_short(unl)} unlabelled groups"
            + (f" ({share} labelled)" if share else "") + " — a group is one deal in one menu, all its quantities")


def sent_words(sent: dict | None, block: dict | None = None, *, at: Any = None, until: str = "",
               until_at: Any = None, head: dict | None = None) -> dict:
    if not isinstance(sent, dict) or "history_rows" not in sent:
        return {"short": "", "label": "", "outcomes": ""}
    answer = sent.get("answer") or "ok"
    lead, tail = ANSWER_WORDS.get(answer, ANSWER_WORDS["other"])
    tail = tail.format(status=sent.get("status") or "?", kind=sent.get("kind") or "an error")
    hm, hr = int(sent.get("history_menus") or 0), int(sent.get("history_rows") or 0)
    mt, rt = int(sent.get("menus_total") or hm), int(sent.get("rows_total") or hr)
    size = _mb(sent["bytes"]) if isinstance(sent.get("bytes"), (int, float)) and sent.get("bytes") else ""
    if sent.get("part") == "menu":
        cr = int(sent.get("current_rows") or 0)
        counted = f"the menu alone ({_short(cr)} rows)"
        short_ = (f"built, not sent: {counted}" if answer in NOT_SENT
                  else f"sent {counted}" + (f", {size}" if size else ""))
        return {"short": short_, "label": f"{lead} only the current menu ({_short(cr)} T=0 rows) — the history and "
                                          "the sales tape are P34's kept context" + (f": {size}" if size else "")
                + tail, "outcomes": ""}
    mk = request_marks(sent, block, at=at, until=until, until_at=until_at, head=head)
    late = mk if mk and mk["unsettled"] else None
    split = (f": {app_count(late['split'], APP_TALLY_WORDS)}" if late.get("tally") else f": {late['split']}") \
        if late else ""
    n = late["menus"] if late else hm
    counted = f"{_plural(n, 'menu')}" + (f" ({late['unsettled_menus']:,} unsettled)" if late else "") + \
        f", {_short(hr)} history rows"
    short_ = (f"built, not sent: {counted}" if answer in NOT_SENT
              else f"sent {counted}" + (f", {size}" if size else ""))
    if hm < mt:
        pr = _pct(hr, rt)
        what = (f"the newest {n:,} of {_plural(mt, 'menu')}" if n < mt else f"the newest {_plural(n, 'menu')}") + \
            f"{split} — {_short(hr)} of {_short(rt)} history rows" + (f" ({pr})" if pr else "")
    else:
        what = f"all {_plural(n, 'historical menu')}{split} — {_short(hr)} rows"
    cr, sr = sent.get("current_rows") or 0, sent.get("sales_rows") or 0
    what += f" — with the current menu ({_short(cr)} rows) and " + \
        (f"the sales tape ({_short(sr)} rows)" if sr else "no sales tape")
    outcomes = outcome_words(sent, block, at=at, until=until, head=head)["label"]
    if answer in NOT_SENT:
        outcomes = outcomes.replace("outcomes sent:", "outcomes in it:", 1)
    return {"short": short_, "label": f"{lead} {what}" + (f": {size}" if size else "") + tail
            + (f"; {outcomes}" if outcomes else ""), "outcomes": outcomes, **({"unsettled": mk} if mk else {})}


def _link(win: dict, c: dict | None, h: dict, split: dict | None = None, bid: str = "") -> dict:
    if c and h:
        if not win:
            text = f"P34 is sent all the data ({_plural(h.get('menus') or 0, 'historical menu')}, " \
                   f"{_short(h.get('rows'))} rows)"
        else:
            text = (f"P34 is sent {_the(win)} ({c.get('menus') or 0:,} of {_plural(h.get('menus') or 0, 'menu')}, "
                    f"{_short(c.get('rows'))} of {_short(h.get('rows'))} rows)")
    else:
        text = f"P34 is sent {_the(win)}"
    late = split if c and h and isinstance(split, dict) and split.get("unsettled") else None
    if late:
        text += f": {late['split']}"
    return {"text": text, "action": "change", "tip": LINK_TIP,
            "explore": dict(EXPLORE_SHORT, href=EXPLORE_HREF.format(bid=bid)),
            **({"unsettled": {k: late[k] for k in ("unsettled", "until", "settles_at", "past", "learned", "tip")}}
               if late else {})}


def _set_by(b: dict) -> dict | None:
    s = _meta(b).get("fit_data_set")
    if not isinstance(s, dict) or not s.get("by"):
        return None
    return {"label": f"Set by {s['by']}", "at": s.get("at")}


def _last_request(b: dict, measured: dict | None = None) -> dict | None:
    last = _meta(b).get("last_request")
    if not isinstance(last, dict):
        return None
    kw, fallback = {"block": {}, "at": None, "head": None}, {}
    try:
        m = _measured(b["id"]) if measured is None else measured
        kw = past(b, last, base=block_of(b, m))
        d = last.get("dates") if isinstance(last.get("dates"), dict) else {}
        if (_int(d.get("unsettled_menus")) or 0) and (_int(d.get("settled_menus")) or 0):
            fallback = measured_split((m or {}).get("history"), m) or {}
    except Exception:
        pass
    sw = sent_words(last, until=fallback.get("until") or "", until_at=fallback.get("settles_at"), **kw)
    if not sw["label"]:
        return None
    return {"label": f"Last request ({'a fit' if last.get('path') == '/fit' else 'a validate'}): {sw['label']}",
            "at": last.get("at"), **({"unsettled": sw["unsettled"]} if sw.get("unsettled") else {})}


def view(b: dict, measured: dict | None = None) -> dict:
    """The Data tab's card: {title, label, text, warning, options: [{id, body, label, sub, floor, selected}], action, select_tip, setting, share: {…, chips}, whole, link, set_by, last_request}."""
    measured, pending = _measured_now(b) if measured is None else (measured, False)
    win = of(b)
    h = measured.get("history") or {}
    menus_n, rows_n = h.get("menus") or 0, h.get("rows") or 0
    capped = _capped() if h else False

    sent: dict[str, Any] = {}

    def option(window: dict, base: str) -> dict:
        c = _counts(measured, window)
        if c is None and FROM in window and h:
            mem = p34.window_preview(b["folder"], window)
            c = mem.get("counts") if mem and not mem.get("changed") else None
        label, sub, floor = _option_words(b, measured, window, c, base, capped)
        oid = _oid(window)
        sent[oid] = c.get("menus") if c else None
        body = {FROM: window[FROM]} if FROM in window else dict(window)
        return {"id": oid, "body": body, "label": label, "sub": sub, "floor": floor,
                "selected": p34.window_setting(window) == p34.window_setting(win), "counts": c}

    opts = [option({}, "All the data")]
    for n in p34.RECENT_MENUS:
        if not h or n < menus_n:
            opts.append(option({"menus": n}, _base({"menus": n})))
    for k in p34.RECENT_ROWS:
        if not h or k < rows_n:
            opts.append(option({"rows": k}, _base({"rows": k})))
    if not any(o["selected"] for o in opts):
        opts.insert(1, option(win, _base(win) if FROM in win else _cap1(short(win))))
    x = _audit_from(b) if h else None
    if x is not None and p34.window_setting(win) != {FROM: x}:
        o = option({FROM: x}, AUDIT_FROM.format(menu=x))
        oc = o["counts"] or {}
        if oc and not oc.get("from_missing") and not oc.get("floored") and MENUS_MIN <= (oc.get("menus") or 0) < menus_n:
            opts.append(o)
    for o in opts:
        o.pop("counts", None)
    opts = _distinct(opts, sent, menus_n)
    c = _counts(measured, win)
    if not h:
        label = f"P34 is sent {_the(win)} — counted once the history is measured"
    elif not win:
        label = f"P34 is sent all the data — {_plural(menus_n, 'historical menu')}, {_short(rows_n)} rows"
        late = measured_split(h, measured)
        if late and late["unsettled"]:
            label += f" · {late['split']}"
    elif c and FROM in win and c.get("from_missing"):
        label = (f"P34 is sent the newest {c.get('menus', 0):,} of {menus_n:,} menus — "
                 f"{_counts_text(c, h, menus=False, measured=measured)} (menu {win[FROM]}, where the amount starts, is "
                 "no longer in the history)")
    elif c and FROM in win:
        more = f" (more than from menu {win[FROM]} on: P34 needs at least {MENUS_MIN} menus)" if _floored(c, h, win) \
            else ""
        label = (f"P34 is sent the menus from menu {win[FROM]} on — {c.get('menus', 0):,} of {menus_n:,} menus now, and "
                 f"every menu added from now on — {_counts_text(c, h, menus=False, measured=measured)}{more}")
    elif c and "menus" in win:
        label = (f"P34 is sent the newest {c.get('menus', 0):,} of {menus_n:,} menus — "
                 f"{_counts_text(c, h, menus=False, measured=measured)}")
    elif c and _floored(c, h, win):
        chose = f"the {_short(win['rows'])} rows" if "rows" in win else f"the {win['share']}%"
        why = f"(more than {chose} you chose: P34 needs at least {MENUS_MIN} menus)"
        if "share" in win and (c.get("menus") or 0) >= menus_n:
            label = (f"P34 is sent all {_plural(menus_n, 'historical menu')} — "
                     f"{_counts_text(c, h, menus=False, measured=measured)} {why}")
        else:
            label = (f"P34 is sent the newest {c.get('menus', 0):,} of {menus_n:,} menus — "
                     f"{_counts_text(c, h, menus=False, pct='share' in win, measured=measured)} {why}")
    elif c:
        label = f"P34 is sent {_the(win)} — {_counts_text(c, h, pct='share' in win, measured=measured)}"
    else:
        label = f"P34 is sent {_the(win)} — counted at the next measurement"
    if pending and h:
        label += f" · {LATE['pending']}"
    warning = " ".join(x for x in (anchor_lost(b, measured), starved(b, measured), over_cap(b, measured), slow(b))
                       if x) or None
    try:
        split = measured_split(c if win else (h or None), measured)
        blk = block_of(b, measured)
    except Exception:
        split, blk = None, {}
    return {"title": TITLE, "label": label, "text": TEXT + (TEXT_CAPPED if _capped() else TEXT_PAID),
            "warning": warning, "options": opts, "action": dict(ACTION), "select_tip": SELECT_TIP, "setting": win,
            "share": _share_block(b, measured, win, capped), "whole": _whole(measured),
            "link": _link(win, c, h, split, b["id"]), "set_by": _set_by(b), "last_request": _last_request(b, measured),
            "explore": {**EXPLORE, "href": EXPLORE_HREF.format(bid=b["id"])},
            **({"split": split, "unsettled": blk} if blk.get("horizon") else {})}


def _share_block(b: dict, measured: dict, win: dict, capped: bool) -> dict:
    h = measured.get("history") or {}
    menus_n = h.get("menus") or 0
    recent = (measured.get("recent") or {}).get("share") or {}
    wait = _wait(b, measured)
    chips = []
    for p in p34.SHARE_PRESETS:
        w = {"share": p}
        c = recent.get(str(p))
        if c:
            line, sub, floor = _option_words(b, measured, w, c, _cap1(short(w)), capped)
        else:
            line, sub, floor = _cap1(short(w)), wait, None
        chips.append({"value": p, "label": f"{p}%", "line": line, "sub": sub, "floor": floor, "selected": win == w})
    available = not h or menus_n > MENUS_MIN
    return {"label": "Or the newest", "unit": "% of the history's rows",
            "aria": "The newest share of the history's rows P34 is sent, in percent (1–100)",
            "min": 1, "max": 100, "step": 1, "value": win["share"] if "share" in win and "menus" not in win else None,
            "placeholder": "25", "tip": SHARE_TIP, "chips": chips, "available": available,
            "why_not": None if available else (f"Every amount sends all {_plural(menus_n, 'historical menu')} here: P34 "
                                               f"needs at least {MENUS_MIN} menus, and this history has {menus_n}."),
            "wait": wait}


def _memory_marked(b: dict, win: dict, mem: dict) -> dict:
    try:
        counts = mem.get("counts") if isinstance(mem.get("counts"), dict) else None
        if counts is None or "menus_unsettled" in counts:
            return mem
        hz = us.horizon(b)
        if not hz:
            return mem
        folder = b["folder"]
        with p34._measure_lock:
            hit = p34._measured.get(str(pathlib.Path(folder)))
        if not hit or hit[2] is None or hit[0][0] != p34.file_sig(p34.table_path(folder, "menus")):
            return mem
        idx = hit[2]
        measured = mem.get("measured") if isinstance(mem.get("measured"), dict) else {}
        stored = _measured(b["id"])
        blk = stored.get("unsettled")
        if not isinstance(blk, dict) or blk.get("horizon") != hz:
            blk = us.info(b, us.anchor_of(folder))
        hist = {**(measured.get("history") or {}), **p34._unsettled_split(idx, slice(None), hz)}
        return {**mem, "counts": p34._window_counts(idx, win, hz),
                "measured": {**measured, "history": hist, "unsettled": blk}}
    except Exception:
        return mem


def preview(b: dict, query: dict) -> dict:
    errs = [f"unknown field {k!r} (allowed: {ALLOWED})" for k in query if k not in AMOUNTS and k != FROM]
    body: dict[str, Any] = {}
    if FROM in query:
        body[FROM] = str(query[FROM]).strip()[:p34.FROM_MAX + 1]
    for k in AMOUNTS:
        if k not in query:
            continue
        raw = str(query[k]).strip()
        lo, hi = (MENUS_MIN, MENUS_MAX) if k == "menus" else (ROWS_MIN, ROWS_MAX)
        what = "share: a whole percent from 1 to 100" if k == "share" else f"{k}: a whole number from {lo:,} to {hi:,}"
        if _DIGITS.fullmatch(raw):
            digits = raw.lstrip("0") or "0"
            if len(digits) <= DIGITS_MAX:
                body[k] = int(digits)
            else:
                errs.append(f"{what} (got a {len(digits):,}-digit number)")
        else:
            echo = raw if len(raw) <= ECHO_MAX else raw[:ECHO_MAX] + "…"
            errs.append(f"{what}, not {echo!r}")
    win, perrs = parse(body)
    if len([k for k in (*AMOUNTS, FROM) if k in query]) > 1 and not any(e.startswith("one amount") for e in perrs):
        perrs.append(ONE_AMOUNT)
    if not errs and not perrs and FROM in win:
        win, perrs = anchored(b, win)
    if errs or perrs:
        return {"ok": False, "body": None, "errors": errs + perrs}
    mem = p34.window_preview(b["folder"], win)
    if mem and not mem.get("changed"):
        mem = _memory_marked(b, win, mem)
    if mem and mem.get("changed"):
        return {"ok": False, "body": win,
                "wait": WAIT_CHANGED if not _not_measured(b) else _wait(b, _measured(b["id"]))}
    if mem:
        counts, measured, source = mem["counts"], mem["measured"], "memory"
    else:
        stored = _measured(b["id"])
        counts = _counts(stored, win) if stored.get("history") else None
        if not counts:
            return {"ok": False, "body": win, "wait": _wait(b, stored)}
        measured, source = stored, "measured"
    h = measured.get("history") or {}
    words = {} if ("menus" in win and win["menus"] >= (h.get("menus") or 0)) else win
    label, sub, floor = _option_words(b, measured, words, counts, _base(words))
    cur_rows = (measured.get("current") or {}).get("rows") or 0
    sales_rows = (measured.get("sales") or {}).get("rows") or 0
    rows = counts.get("rows") or 0
    warning = None
    if words:
        over = _over_cap_why(words, rows + cur_rows) if _capped() else None
        warning = " ".join(x for x in (_starved_text(words, h, counts, measured), over) if x) or None
    est, basis = _est_bytes(b, measured, rows, cur_rows, sales_rows)
    req_all = (h.get("rows") or 0) + cur_rows + sales_rows
    return {"ok": True, "id": _oid(words), "body": {FROM: win[FROM]} if FROM in win else dict(win), "label": label,
            "sub": sub, "floor": floor,
            "warning": warning, "counts": counts,
            "pct": {"rows": _pct_num(rows, h.get("rows")), "menus": _pct_num(counts.get("menus"), h.get("menus")),
                    "request": _pct_num(rows + cur_rows + sales_rows, req_all)},
            "bytes": est, "bytes_basis": basis, "as_of": measured.get("measured_at"), "source": source}


def lane_number(b: dict) -> dict:
    win = of(b)
    if FROM in win:
        value = f"from menu {win[FROM]} on"
    elif "share" in win:
        value = f"up to {win['share']}%"
    elif "menus" in win:
        value = f"newest {win['menus']:,} menus"
    elif "rows" in win:
        value = f"up to {_short(win['rows'])} rows"
    else:
        value = "all"
    label = "of the history sent to P34"
    c, h = _lane_counts(b["id"], win) if win else (None, {})
    if c and _floored(c, h, win):
        n = c.get("menus") or 0
        pr = _pct(c.get("rows"), h.get("rows"))
        if FROM in win:
            value, chose = f"newest {n:,} menus", f"menus from menu {win[FROM]} on"
        elif "share" in win:
            value, chose = pr or f"newest {_plural(n, 'menu')}", f"{win['share']}%"
        elif "rows" in win:
            value, chose = f"{_short(c.get('rows'))} rows", f"{_short(win['rows'])} rows"
        else:
            value, chose = f"newest {n:,} menus", f"newest {win['menus']:,} menus"
        which = f"all {_plural(n, 'historical menu')}" if n >= (h.get("menus") or 0) else \
            f"the newest {_plural(n, 'menu')}"
        label += f" ({which} — more than the {chose} you chose: P34 needs at least {MENUS_MIN} menus)"
    return {"label": label, "value": value}


def _lane_counts(bid: str, win: dict) -> tuple[dict | None, dict]:
    """(The measured counts of `win` when the measurement follows it, the whole history's) — lane_number's one read."""
    row = db.q1("SELECT CASE WHEN json_valid(measured) THEN json_extract(measured, '$.window') END w, "
                "CASE WHEN json_valid(measured) THEN json_extract(measured, '$.history') END h "
                "FROM data_status WHERE business_id=?", (bid,)) or {}
    w, h = db.jload(row.get("w"), {}), db.jload(row.get("h"), {})
    c = w.get("history") if isinstance(w, dict) and w.get("spec") == win else None
    return (c if isinstance(c, dict) else None), (h if isinstance(h, dict) else {})


def sent_size(b: dict) -> dict | None:
    try:
        win = of(b)
        c, h = _lane_counts(b["id"], win)
        if not win:
            c = h or None
        elif c is None:
            c = _counts(_measured(b["id"]), win)
        if not isinstance(c, dict) or c.get("rows") is None:
            return None
        return {"menus": c.get("menus"), "rows": min(int(c.get("rows") or 0), p34.AUTO_CAP_ROWS),
                "labeled_rows": c.get("labeled_rows")}
    except Exception:
        return None


def agents_line(b: dict) -> str:
    win = of(b)
    if not win:
        text = ("- Fit data amount (the member's setting, Data tab): ALL of `data/menus.*` goes to P34 — up to P34's "
                f"limit: a history over {p34.AUTO_CAP_ROWS:,} rows (less beside a current menu of over "
                f"{p34.P34_MAX_MENU_ROWS - p34.AUTO_CAP_ROWS:,} rows) is sent as its newest whole menus up to that, by "
                "the app itself (never ask the member for it); with a write-off horizon declared, the menus whose "
                "write-off is past go first (P34 leaves the others out of the fit anyway). The member may limit it to "
                "fewer menus; the app then trims the request itself and tells P34 so in the description it sends — "
                "never trim history for it.")
    else:
        how = (" — the newest whole menus whose rows make up at most that share, never fewer than 10, counted again "
               "at each validate and fit so it follows the history —" if "share" in win else
               " — that menu and every newer one, counted again at each validate and fit so it grows with the "
               "history; never renumber the history's menus —" if FROM in win else "")
        text = (f"- Fit data amount (the member's setting, Data tab): the app sends P34 only the **{short(win)}** of "
                f"`data/menus.*`{how} (with the whole T=0 menu and sales tape) on every validate and fit, and tells "
                "P34 so in the description it sends (never write the amount into business_description.md). Keep "
                "building the FULL history — never trim it to this amount or below, the app does. A P34 check or "
                "error that the request is too big is the member's to fix (less data on the Data tab): tell them "
                "with `hcb ask`, never trim for it.")
    try:
        if us.horizon(b):
            text += " " + LATE["agents_learned" if us.learned(b) else "agents"]
    except Exception:
        pass
    return textwrap.fill(f"{text} {NEVER_YOURSELF}", width=115, subsequent_indent="  ", break_long_words=False,
                         break_on_hyphens=False)


def robot_view(b: dict) -> dict:
    win = of(b)
    rule = ("the app sends P34 only this much history (validate and fit) and tells P34 so in the description it "
            "sends; keep building the full history, never trim it below this; a request too big for P34 is the "
            "member's to fix (less data on the Data tab — `hcb ask`)" if win else "all of data/menus goes to P34")
    if "share" in win:
        rule += "; the number of menus is counted again at each validate and fit"
    if FROM in win:
        rule += ("; that menu and every newer one are sent, counted again at each validate and fit — keep the "
                 "history's menu ids as they are")
    s = _meta(b).get("fit_data_set")
    m, pending = _measured_now(b)
    lr = _last_request(b, m)
    late = _robot_unsettled(b, m, win, pending)
    return {"setting": win or None, "label": short(win),
            "rule": rule + "; never change the amount yourself (not through the app's HTTP API either)",
            "last_request": lr["label"] if lr else None,
            "set_by": caller.third_person(s["by"]) if isinstance(s, dict) and s.get("by") else None,
            **({"unsettled": late} if late else {})}


def _robot_unsettled(b: dict, measured: dict, win: dict, pending: bool = False) -> dict | None:
    try:
        learned = bool(block_of(b, measured).get("learned"))
        rule = LATE["robot_rule_learned" if learned else "robot_rule"]
        h = measured.get("history") or {}
        c = (measured.get("capped") or {}).get("history") or (_counts(measured, win) if win else h)
        sp = None if pending else measured_split(c, measured)
        if pending or (sp is None and (c or {}).get("menus") and us.horizon(b)):
            return {"pending": True, "words": LATE["robot_pending"].format(
                menus=_plural(c["menus"], "historical menu")), "rule": rule} if (c or {}).get("menus") else None
        if not sp or not sp["unsettled"]:
            return None
        words = f"P34 is sent {_plural(sp['menus'], 'historical menu')}: {sp['split']}"
        lm = sp["labeled_menus"]
        if lm is not None and learned:
            words += LATE["robot_labelled_learned"].format(n=f"{lm:,}", s="" if lm == 1 else "s",
                                                           u=f"{sp['labeled_menus_unsettled'] or 0:,}")
        elif lm is not None:
            words += LATE["robot_labelled"].format(n=f"{lm:,}", s="" if lm == 1 else "s") + \
                us.apart(sp["labeled_menus_unsettled"])
        words += LATE["robot_count"]
        return {"menus": sp["menus"], "settled_menus": sp["settled_menus"], "unsettled_menus": sp["unsettled_menus"],
                "until": sp["until"] or LATE["until_none"], "labeled_menus": lm,
                "labeled_menus_unsettled": sp["labeled_menus_unsettled"], "words": words, "rule": rule}
    except Exception:
        return None


def p34_note(window: Any, left_out: Any = None) -> str:
    win = p34.norm_window(window)
    if not win:
        return ""
    whole = _tape_words(left_out)
    if win.get("cap"):
        return ("\n\n## History sent with this request\n\n"
                "The business's history is larger than one request may carry, so this request carries only the newest "
                f"whole menus up to {p34.AUTO_CAP_ROWS:,} history rows (at least 10; menus ranked by their latest T); "
                f"any older menus the business has are left out. {whole}")
    if FROM in win:
        what = (f"the menus from menu {win[FROM]} on — that menu and every newer one (at least 10; menus ranked by "
                "their latest T)")
    elif "share" in win:
        what = (f"the newest whole menus holding at most {win['share']}% of the history's rows (at least 10; menus "
                "ranked by their latest T)")
    else:
        rows = " (whole menus, at least 10)" if "rows" in win else ""
        what = f"{short(win)}{rows}"
        return ("\n\n## History sent with this request\n\n"
                f"The member chose how much history P34 is sent (their fit data amount): this request carries only the "
                f"{what} of the business's history (menus ranked by their latest T); any older menus the business has "
                f"are left out. {whole}")
    return ("\n\n## History sent with this request\n\n"
            f"The member chose how much history P34 is sent (their fit data amount): this request carries only "
            f"{what} of the business's history; any older menus the business has are left out. {whole}")


def _tape_words(left_out: Any) -> str:
    lo = left_out if isinstance(left_out, dict) else {}
    parts = []
    if lo.get("policy") == "observed":
        parts.append("every reconstructed (speculated) sales row — the business sends observed, calculated and its "
                     "own outcomes only")
    ids = [str(m) for m in lo.get("blank") or [] if str(m).strip()]
    if ids and lo.get("policy") != "observed":
        parts.append("the reconstructed (speculated) sales rows of the methods whose outcomes the member leaves "
                     f"blank ({', '.join(ids)})")
    if not parts:
        return "The current menu (T=0) and the sales tape are whole."
    return ("The current menu (T=0) is whole, and so is the sales tape's record of every recorded sale; it leaves out "
            + " and ".join(parts) + ", with the outcomes they support.")


def data_line(b: dict, measured: dict | None = None, split: bool = True) -> str:
    """contract._data_lines: one line for the business summary — with what of it is unsettled (part F: the split words, also for all the data)."""
    measured = _measured(b["id"]) if measured is None else measured
    win = of(b)
    c = _counts(measured, win) if win else None
    late = None if win or not split else measured_split(measured.get("history"), measured)
    return (f"- Fit data amount (the member's): {short(win)}"
            + (" — " + _counts_text(c, measured.get("history") or {}, pct="share" in win, measured=measured,
                                    split=split, count=True) if c else "")
            + (f" — {app_count(late['split'])}" if late and late["unsettled"] else "")
            + ("; the app sends P34 only these menus" if win else ""))


def screen(b: dict) -> dict | None:
    """The state review's screen(): the amount as the member reads it, its warning, who set it and what the last request carried (None while it is all)."""
    if not of(b):
        return None
    v = view(b)
    return {"label": v["label"], "warning": v["warning"], "set_by": (v["set_by"] or {}).get("label"),
            "last_request": (v["last_request"] or {}).get("label")}



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/data/fit-window")
def get_fit_window(bid: str):
    return view(_biz(bid))


@router.get("/api/businesses/{bid}/data/fit-window/preview")
def get_fit_window_preview(bid: str, request: Request):
    return preview(_biz(bid), dict(request.query_params))


@router.put("/api/businesses/{bid}/data/fit-window")
def put_fit_window(bid: str, request: Request, body: Any = Body(default={})):
    b = _biz(bid)
    window, errs = parse(body)
    if not errs and FROM in window:
        window, errs = anchored(b, window)
    if errs:
        raise HTTPException(422, {"errors": errs})
    text = store(b, window, who=caller.label(request))
    return {"ok": True, "said": text, **view(db.business(bid) or b)}
