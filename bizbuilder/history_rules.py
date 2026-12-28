from __future__ import annotations

import json
import math
import pathlib
import re
import time
from typing import Any

from . import db, events, p34

REPORT_MD = "research/HISTORY_RULES.md"
REPORT_JSON = "research/HISTORY_RULES.json"
VERSION = 1

GATES = ({"model": "p34-minimal", "dates": 5,
          "words": "at least 5 settled dates, with outcomes in the newest ones it holds out"},
         {"model": "rc019", "dates": 12,
          "words": "about 12 settled dates with outcomes (10 forward-chained rows, one a date after the first two)"})

WAIT_SHORT_DAYS = 7
NOTES_MAX = 40
QUESTIONS_MAX = 400
QUOTE_MAX = 400
PASSAGES_MAX = 60

_RESTRICT = re.compile(r"\b(no|not|never|only|without|exclud\w*|forbid\w*|ban\w*|reject\w*|cannot|instead of|"
                       r"must not|do not|don't|may not|except)\b", re.I)
_HISTORY = re.compile(r"outcome|label|\bsales?\b|\bsold\b|\bunits?\b|\brank|session|price|back-?fill|source|"
                      r"speculat|reconstruct|histor|snapshot|keepa|estimat|imput|carr(?:y|ied) back|replay|"
                      r"missing|coverage|complete|matur|settled|write-?off|horizon", re.I)
_GUARD = re.compile(r"fabricat|artificial(?:ly)? missing|future outcomes? in (?:the )?features|look-?ahead|leak|"
                    r"outcome-selective|(?:select|drop|remov|relabel)\w* (?:rows |deals |lots )?by (?:their |its )?"
                    r"outcome|unknown (?:outcomes? )?stays? blank|relabel\w* to meet|\bours\b.{0,60}own positions",
                    re.I)
_ALLOW = re.compile(r"\b(allow\w*|permit\w*|may be|can be|explicitly speculated|achievable)\b", re.I)
_REVISIT = re.compile(r"\b(revisit|until|not now|later|after the first|once (?:the|a|we))\b", re.I)
_NO_DELAY = re.compile(r"\b(?:do not|don't|never|no|without|rejects?(?: every)?|stop)\s+(?:\w+\s+){0,2}?"
                       r"(?:delay|delays|delaying|wait|waiting)\b", re.I)
_STOP = frozenset("""this that with from into when what which their there these those have been were will would
should could about after before every each other only than then them they your ours also must more most such
same some much many over under while where once into upon""".split())



def gates(d: dict | None) -> list[dict]:
    d = d or {}
    settled, labelled = int(d.get("settled") or 0), int(d.get("labelled") or 0)
    held, newest = int(d.get("held_out") or 0), int(d.get("newest_labelled") or 0)
    out = []
    for g in GATES:
        if g["model"] == "p34-minimal":
            ok = settled >= g["dates"] and newest > 0
            short = ("" if ok else f"{g['dates'] - settled} more settled date{'s' if g['dates'] - settled != 1 else ''}"
                     if settled < g["dates"] else f"none of the newest {held} dates it holds out has an outcome")
            has = settled
        else:
            ok = labelled >= g["dates"]
            miss = g["dates"] - labelled
            short = "" if ok else f"{miss} more settled date{'s' if miss != 1 else ''} with outcomes"
            has = labelled
        out.append({"model": g["model"], "needs": g["dates"], "has": has, "ok": ok, "short": short,
                    "words": g["words"]})
    return out


def reached(d: dict | None) -> list[str]:
    """The models whose gate a date count passes."""
    return [g["model"] for g in gates(d) if g["ok"]]


def _fit_row(b: dict, fit: dict | None) -> dict | None:
    if fit is not None:
        return fit
    try:
        return db.q1("SELECT * FROM fits WHERE business_id=? AND engine='p34' ORDER BY submitted_at DESC LIMIT 1",
                     (b["id"],))
    except Exception:
        return None


def p34_view(b: dict, fit: dict | None = None) -> dict:
    out: dict[str, Any] = {"dates": None, "settled_left_out": None, "unsettled_dropped": None, "refused": None,
                           "window": None, "source": None}
    f = _fit_row(b, fit)
    sent = None
    if f:
        req = db.jload(f.get("request")) if isinstance(f.get("request"), str) else (f.get("request") or {})
        if isinstance(req, dict):
            sent = req.get("sent") if isinstance(req.get("sent"), dict) else None
            out["window"] = req.get("window")
            try:
                from .writeoff_horizon import left_out
                out["unsettled_dropped"] = left_out(req.get("parse_report"))
            except Exception:
                pass
        if sent and sent.get("dates"):
            out["source"] = f"fit {f.get('id')}"
        try:
            from . import fit_evidence
            t = fit_evidence.thin(f)
            if t:
                out["refused"] = {"model": t["model"], "how": t["how"], "words": fit_evidence.thin_words(t),
                                  "p34": p34.history_too_small(f) or None}
        except Exception:
            pass
    if not (sent and sent.get("dates")):
        last = (b.get("meta") or {}).get("last_request") if isinstance(b.get("meta"), dict) else None
        if isinstance(last, dict) and last.get("dates"):
            sent, out["source"] = last, "the last request"
            out["window"] = out["window"] or last.get("window")
    if sent:
        out["dates"] = sent.get("dates")
        out["settled_left_out"] = sent.get("settled_left_out")
    out["gates"] = gates(out["dates"])
    return out



def _candidates(b: dict) -> dict[str, tuple[str, list]]:
    policy, blank = p34.policy_of(b), list(p34.blank_of(b))
    out = {"now": (policy, blank)}
    if policy != "all":
        out["policy"] = ("all", blank)
    for m in blank:
        out[f"blank:{m}"] = (policy, [x for x in blank if x != m])
    if len(blank) > 1:
        out["blank"] = (policy, [])
    if policy != "all" and blank:
        out["all"] = ("all", [])
    return out


def count_lifts(b: dict, horizon: int | None = None) -> dict | None:
    gated = p34._measure_gate.acquire(timeout=p34.GATE_WAIT_S)
    try:
        import numpy as np
        from . import p34_build
        folder = b["folder"]
        path = p34.table_path(folder, "menus")
        if not path or path.suffix not in (".parquet", ".csv"):
            return None
        names = {n for n, _ in p34._columns(path)}
        if not {"T", "menu", "profit"} <= names:
            return None
        cols = [c for c in ("T", "menu", "profit", *p34.LABEL_COLS) if c in names]
        window = p34.resolve_window(folder, p34.window_of(b), horizon)
        keep, _ = p34_build.menu_selection(path, p34.SCAN_ROWS, window, horizon=horizon)
        cands = _candidates(b)
        tallies = {k: p34.DateTally(horizon) for k in cands}
        pending: set = set()
        for f in p34._batches(path, cols):
            if keep is not None:
                f = f[f["menu"].isin(keep) | f["menu"].isna() | ((f["T"] == 0) & (f["menu"] == 0))]
            if not len(f):
                continue
            t = p34.pd_numeric(f["T"])
            late = p34.unsettled(t, horizon) & np.isfinite(t)
            if late.any():
                pending.update(set(t[late].tolist()))
            for k, (pol, bl) in cands.items():
                g, _ = p34.label_request(f.copy(), None, pol, None, bl)
                tallies[k].add(g)
        out: dict[str, Any] = {k: t.counts() for k, t in tallies.items()}
        out["_window"] = window
        out["_pending"] = sorted(pending, reverse=True)
        return out
    except Exception as e:
        events.emit("error", f"counting what lifting an outcome setting adds failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None
    finally:
        if gated:
            p34._measure_gate.release()


def _gain(now: dict | None, after: dict | None, exact: bool = True) -> dict | None:
    if not now or not after:
        return None
    return {"settled": {"now": now.get("settled"), "after": after.get("settled")},
            "labelled": {"now": now.get("labelled"), "after": after.get("labelled")},
            "newest_labelled": {"now": now.get("newest_labelled"), "after": after.get("newest_labelled")},
            "reaches": [m for m in reached(after) if m not in reached(now)], "passes": reached(after), "exact": exact}



def _norm(s: str) -> str:
    """A passage as compared across layers and description versions: markdown marks dropped, spaces collapsed, lower case."""
    return re.sub(r"\s+", " ", re.sub(r"[*_`>#]", " ", s or "")).strip().lower()


def _words(s: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z][a-z-]{3,}", _norm(s)) if w not in _STOP}


def _sentences(text: str):
    """(line number, sentence) of a text: its lines, each cut at sentence ends."""
    for i, line in enumerate((text or "").splitlines(), 1):
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"“(])", line.strip()):
            s = s.strip(" -*\t")
            if s:
                yield i, s


def clauses(sentence: str) -> list[str]:
    parts = [p.strip() for p in re.split(r";\s*", sentence) if p.strip()]
    out = []
    for p in parts:
        if re.match(r"(?i)^(no|never|not|without)\b", p) and p.count(",") >= 1:
            items = [x.strip() for x in re.split(r",\s*(?:or\s+|and\s+|nor\s+)?", p) if x.strip()]
            out.extend(items)
        else:
            out.append(p)
    return out


def _kind(clause: str, sentence: str) -> str:
    return "guard" if _GUARD.search(clause) else "candidate"


def passages(text: str) -> list[dict]:
    out = []
    for line, s in _sentences(text):
        if not (_RESTRICT.search(s) and _HISTORY.search(s)):
            continue
        for c in clauses(s):
            if not (_HISTORY.search(c) or _GUARD.search(c)):
                continue
            out.append({"line": line, "sentence": s[:QUOTE_MAX], "clause": c[:QUOTE_MAX], "kind": _kind(c, s)})
    return out[:PASSAGES_MAX]


def _allowances(text: str) -> list[dict]:
    """Sentences of a text that ALLOW more history (allowed, may be, explicitly speculated, achievable …) — a later version that lost one dropped an allowance."""
    return [{"line": line, "sentence": s[:QUOTE_MAX]} for line, s in _sentences(text)
            if _ALLOW.search(s) and _HISTORY.search(s)][:PASSAGES_MAX]


def _desc_rows(bid: str) -> list[dict]:
    try:
        return db.q("SELECT seq, text, by, at, recorded_at, why, reason FROM p34_descriptions WHERE business_id=? "
                    "ORDER BY seq", (bid,))
    except Exception:
        return []


def _who(by: Any, why: Any = "", reason: Any = "") -> str:
    try:
        from .descriptions import who_words
        w = who_words(by)
    except Exception:
        w = ""
    w = w or str(by or "").strip() or "unknown"
    if "robot" in w.lower() and str(reason or "") in ("member", "send_member"):
        w += " (approved by the member)"
    return w


def _description(b: dict) -> tuple[list[dict], list[dict]]:
    rows = _desc_rows(b["id"])
    try:
        from . import descriptions
        text = descriptions.accepted_text(b)
    except Exception:
        text = rows[-1]["text"] if rows else ""
    if not text:
        p = pathlib.Path(b["folder"]) / "business_description.md"
        text = p.read_text(errors="replace") if p.exists() else ""
    normed = [(r, _norm(r["text"])) for r in rows]
    out = []
    for x in passages(text):
        key = _norm(x["clause"])
        first = next((r for r, t in normed if key and key in t), None)
        e = {"layer": "description", "kind": x["kind"], "where": f"description line {x['line']}",
             "line": x["line"], "quote": x["clause"], "sentence": x["sentence"]}
        if first:
            e.update(seq=first["seq"], by=_who(first.get("by"), first.get("why"), first.get("reason")),
                     at=first.get("at") or first.get("recorded_at"))
        else:
            e.update(seq=None, by="the working text (not in an accepted version)", at=None)
        out.append(e)
    now = _norm(text)
    dropped, seen = [], set()
    for r, _t in normed[:-1] if normed else []:
        for a in _allowances(r["text"]):
            k = _norm(a["sentence"])
            if k and k not in now and k not in seen:
                seen.add(k)
                later = next((q for q, t in normed if q["seq"] > r["seq"] and k not in t), None)
                dropped.append({"layer": "description", "kind": "candidate", "dropped": True,
                                "where": f"description seq {r['seq']} line {a['line']} (gone from seq "
                                         f"{later['seq'] if later else '?'})",
                                "quote": a["sentence"], "seq": r["seq"],
                                "by": _who(r.get("by"), r.get("why"), r.get("reason")),
                                "at": r.get("at") or r.get("recorded_at"),
                                "dropped_in": later["seq"] if later else None,
                                "dropped_by": _who(later.get("by"), later.get("why"), later.get("reason"))
                                if later else None})
    return out, dropped[:PASSAGES_MAX]


def _file_layer(b: dict, rel: str, layer: str) -> list[dict]:
    p = pathlib.Path(b["folder"]) / rel
    try:
        text = p.read_text(errors="replace") if p.exists() else ""
    except OSError:
        text = ""
    by = "the robot"
    return [{"layer": layer, "kind": x["kind"], "where": f"{rel} line {x['line']}", "line": x["line"],
             "quote": x["clause"], "sentence": x["sentence"],
             "by": by + (" (at the HyperC operator's word)" if re.search(r"(?i)operator", x["sentence"]) else ""),
             "at": None} for x in passages(text)]


def notes(b: dict) -> list[dict]:
    try:
        rows = db.q("SELECT id, text, by, created_at, status, delivered_at, delivered_run, delivered_via "
                    "FROM robot_notes WHERE business_id=? AND status!='withdrawn' ORDER BY id DESC LIMIT ?",
                    (b["id"], NOTES_MAX))
    except Exception:
        return []
    out = []
    for r in rows:
        text = str(r.get("text") or "")
        if not (_HISTORY.search(text) or _NO_DELAY.search(text)):
            continue
        out.append({"id": r["id"], "text": text[:1500], "by": r.get("by") or "", "at": r.get("created_at"),
                    "status": r.get("status"), "delivered_run": r.get("delivered_run"),
                    "delivered_via": r.get("delivered_via") or "", "rejects_delay": bool(_NO_DELAY.search(text))})
    return out


def questions(b: dict) -> tuple[list[dict], list[dict]]:
    try:
        rows = db.q("SELECT * FROM tasks WHERE business_id=? AND list='question' ORDER BY id DESC LIMIT ?",
                    (b["id"], QUESTIONS_MAX))
    except Exception:
        return [], []
    entries, open_ = [], []
    for t in rows:
        title = str(t.get("title") or "")
        answer = str(t.get("answer") or "")
        if not _HISTORY.search(title + " " + answer) and not re.search(r"(?i)delay|history", title):
            continue
        if t.get("status") == "open":
            open_.append({"question": t["id"], "title": title[:300], "at": t.get("created_at")})
            continue
        if t.get("status") != "answered" or not answer:
            continue
        rejects = bool(_NO_DELAY.search(answer))
        entries.append({"layer": "answer", "kind": "decision" if _REVISIT.search(answer) else "answer",
                        "where": f"question #{t['id']}", "question": t["id"], "title": title[:300],
                        "quote": answer[:QUOTE_MAX], "by": t.get("answered_by") or "the member",
                        "at": t.get("updated_at"), "rejects_delay": rejects,
                        "condition": (_REVISIT.search(answer).group(0) if _REVISIT.search(answer) else None)})
    return entries[:PASSAGES_MAX], open_[:PASSAGES_MAX]


def _twins(entries: list[dict]) -> None:
    desc = [e for e in entries if e["layer"] == "description" and e["kind"] != "guard" and not e.get("dropped")]
    other = [e for e in entries if e["layer"] in ("labels", "memory") and e["kind"] != "guard"]
    for e in entries:
        e.setdefault("twins", [])
        e.setdefault("subject", e["id"])
    for d in desc:
        wd = _words(d["quote"])
        for o in other:
            wo = _words(o["sentence"])
            common = wd & wo
            if len(common) >= 2 and len(common) >= min(len(wd), len(wo)) / 3:
                if o["subject"] == o["id"]:
                    o["subject"] = d["subject"]
                d["twins"].append(o["id"])
                o["twins"].append(d["id"])



def _set(b: dict, key: str) -> dict:
    m = b.get("meta") if isinstance(b.get("meta"), dict) else db.jload(b.get("meta"), {})
    s = (m or {}).get(key)
    return s if isinstance(s, dict) else {}


def _settings(b: dict, counts: dict | None, view: dict) -> list[dict]:
    out = []
    now = (counts or {}).get("now")
    policy, blank = p34.policy_of(b), p34.blank_of(b)
    if policy != "all":
        s = _set(b, "label_policy_set")
        out.append({"layer": "setting", "kind": "open", "setting": "label_policy",
                    "where": "Data tab → outcomes P34 is sent: observed only (label_policy)",
                    "quote": "outcome policy: observed only — reconstructed (speculated) and unstated outcomes are "
                             "sent blank", "by": s.get("by") or "the member", "at": s.get("at"),
                    "keeps_out": "every reconstructed (speculated) and unstated outcome",
                    "gain": _gain(now, (counts or {}).get("policy")), "lift": {"label_policy": "all"}})
    s = _set(b, "label_blank_set")
    for m in blank:
        out.append({"layer": "setting", "kind": "open", "setting": "label_blank", "method": m,
                    "where": f"Data tab → leave blank: method {m} (label_blank)",
                    "quote": f"outcomes of method {m} are sent blank", "by": s.get("by") or "the member",
                    "at": s.get("at"), "keeps_out": f"the outcomes method {m} reconstructed",
                    "gain": _gain(now, (counts or {}).get(f"blank:{m}")),
                    "lift": {"label_blank": [x for x in blank if x != m]}})
    if p34.risk_of(b):
        out.append({"layer": "setting", "kind": "open", "setting": "label_risk",
                    "where": "Risk tab → the risk setting (label_risk)",
                    "quote": "the risk setting leaves some reconstructed outcomes blank",
                    "by": _set(b, "label_risk_set").get("by") or "the member", "at": _set(b, "label_risk_set").get("at"),
                    "keeps_out": "the reconstructed outcomes the risk setting leaves blank",
                    "gain": None, "gain_note": "not counted here: the risk record's own count job counts it",
                    "lift": {"label_risk": {}}})
    try:
        from . import fit_window
        win = fit_window.of(b)
    except Exception:
        win = {}
    left = view.get("settled_left_out") or {}
    if win:
        s = _set(b, "fit_data_set")
        out.append({"layer": "setting", "kind": "open", "setting": "fit_data",
                    "where": "Data tab → data used for the fit (fit_data)",
                    "quote": f"the member's fit data amount: {p34.norm_window(win)}", "by": s.get("by") or "the member",
                    "at": s.get("at"), "keeps_out": "the older menus the amount leaves out"
                    + (f": {left.get('menus')} settled menus, {left.get('dates')} settled dates" if left else ""),
                    "gain": {"settled": {"left_out": left.get("dates")}, "exact": True} if left else None,
                    "lift": {"fit_data": {}}})
    return out


def _app_limits(b: dict, view: dict, counts: dict | None, horizon: int | None) -> list[dict]:
    out = []
    win = (counts or {}).get("_window") or p34.norm_window(view.get("window"))
    left = view.get("settled_left_out") or {}
    if isinstance(win, dict) and win.get("cap"):
        out.append({"layer": "app", "kind": "app_limit", "where": f"the app's cap ({p34.AUTO_CAP_ROWS:,} history rows)",
                    "quote": "a history over the cap is sent as its whole menus up to it — "
                             + ("the menus P34 keeps first" if win.get("horizon") else "the newest first"),
                    "by": "the app", "at": None,
                    "keeps_out": (f"{left.get('menus')} settled menus ({left.get('dates')} settled dates)"
                                  if left else "no settled date"),
                    "gain": None})
    d = view.get("dates") or (counts or {}).get("now") or {}
    sm, st = int(d.get("settled_menus") or 0), int(d.get("settled") or 0)
    if st and sm > st:
        app = APP_MENU_COUNT if horizon or d.get("horizon") else ""
        out.append({"layer": "app", "kind": "app_limit", "where": "the business's T unit",
                    "quote": f"{sm:,} settled menus{app} fall on {st:,} distinct T: P34 counts one date per T, "
                             f"about {sm / st:,.1f} menus a date", "by": "the business's scheme", "at": None,
                    "keeps_out": "nothing by itself — a T matching the menus' cadence makes each menu a date (a "
                                 "business change: the horizon and T change with it)", "gain": None,
                    "menus_per_date": round(sm / st, 2)})
    if horizon:
        n = int(d.get('unsettled_menus') or 0)
        try:
            from . import unsettled
            learned = bool(unsettled.learned(b))
        except Exception:
            learned = False
        out.append({"layer": "app", "kind": "app_limit", "where": "the write-off horizon (writeoff_horizon)",
                    "quote": (f"P34 learns every menu with T + {horizon} > 0 as open outcomes (its report says so): "
                              "the horizon only marks them unsettled" if learned else
                              f"P34 leaves out every menu with T + {horizon} > 0 (its outcome is not final yet)"),
                    "by": "the business's reference timing", "at": None,
                    "keeps_out": (f"nothing — {n:,} menu{'' if n == 1 else 's'} still within it{APP_MENU_COUNT}, "
                                  "learned as open outcomes" if learned else
                                  f"{n:,} menu{'' if n == 1 else 's'} still within it{APP_MENU_COUNT}"),
                    "gain": None})
    return out



def _t_hours(b: dict) -> float | None:
    try:
        from . import applicability, fit_evidence
        return fit_evidence._t_hours(b, applicability.timing_ref(b))
    except Exception:
        return None


def wait_until(b: dict, now_counts: dict | None, pending: list, horizon: int | None,
               now: float | None = None) -> dict | None:
    hours = _t_hours(b)
    if not now_counts or not horizon or not hours:
        return None
    now = now or time.time()
    settled, labelled = int(now_counts.get("settled") or 0), int(now_counts.get("labelled") or 0)
    out: dict[str, dict] = {}
    for t in sorted(pending):
        settled += 1
        labelled += 1
        days = max(0.0, (t + horizon) * hours / 24.0)
        for g in GATES:
            have = settled if g["model"] == "p34-minimal" else labelled
            if g["model"] not in out and have >= g["dates"]:
                out[g["model"]] = {"at": now + days * 86400.0, "days": round(days, 1)}
    return out or None


def _paths(b: dict, entries: list[dict], counts: dict | None, view: dict, gap: dict | None,
           horizon: int | None, no_delay: bool = False) -> list[dict]:
    out: list[dict] = []
    now = (counts or {}).get("now")
    ok_now = reached(now)
    for e in entries:
        if e["layer"] != "setting" or e["kind"] != "open":
            continue
        g = e.get("gain") or {}
        out.append({"kind": "trial", "entries": [e["id"]], "clicks": 1, "when": "now", "exact": bool(g.get("exact")),
                    "label": f"Try a copy with {_short_setting(e)} lifted"
                             + (f": {_dates_words(g)}" if g.get("labelled") else ""),
                    "reaches": g.get("reaches") or [], "passes": g.get("passes") or ok_now})
    lenient = (counts or {}).get("all")
    lifted = [e["id"] for e in entries
              if e["layer"] == "setting" and e.get("setting") in ("label_policy", "label_blank")]
    if lenient and len(lifted) > 1:
        g = _gain(now, lenient) or {}
        out.append({"kind": "lenient_copy", "entries": lifted, "clicks": 1, "when": "now", "exact": True,
                    "label": "Try a copy with less strict outcome checks (every outcome the settings leave blank "
                             f"sent): {_dates_words(g)}", "reaches": g.get("reaches") or [],
                    "passes": g.get("passes") or []})
    words = [e for e in entries if e["layer"] in ("description", "labels", "memory") and e["kind"] == "candidate"
             and not e.get("dropped") and e["subject"] == e["id"]]
    for e in words[:6]:
        out.append({"kind": "word_trial", "entries": [e["id"], *e.get("twins", [])], "clicks": 1, "when": "now",
                    "exact": False, "label": f"Try a copy without “{_clip(e['quote'], 90)}” (every restatement of it "
                                             "lifted too): its robot rebuilds the history it kept out and counts it",
                    "reaches": [], "passes": [], "estimate": "the robot's (phase 2: the HISTORY report's `rules`)"})
    if gap:
        out.append({"kind": "backfill", "entries": [], "clicks": 1, "when": "now", "exact": False,
                    "label": "Collect the older evidence now (the business's own sources, under its current rules)",
                    "reaches": [], "passes": []})
    for e in entries:
        if e.get("menus_per_date"):
            out.append({"kind": "business_change", "entries": [e["id"]], "clicks": 2, "when": "after a rebuild",
                        "exact": False, "label": "Change T to the menus' cadence (a business change): about "
                                                 f"{e['menus_per_date']:g} times the dates from the same menus",
                        "reaches": [], "passes": []})
    w = wait_until(b, now or view.get("dates"), (counts or {}).get("_pending") or [], horizon)
    first = min(w.values(), key=lambda x: x["at"]) if w else None
    out.append({"kind": "wait", "entries": [], "clicks": 0, "exact": False,
                "when": time.strftime("%Y-%m-%d", time.gmtime(first["at"])) if first else "as menus settle",
                "label": ("Wait: " + ", ".join(f"{m} in about {v['days']:g} days" for m, v in w.items())
                          + " (if their outcomes are built as the labelled ones were)") if w else
                         "Wait for more menus to settle (no date known: no horizon or T unit)",
                "reaches": sorted(w) if w else [], "passes": sorted(w) if w else []})
    if not any(p["kind"] == "backfill" for p in out):
        out.append({"kind": "backfill", "entries": [], "clicks": 1, "when": "now", "exact": False,
                    "label": "Collect older evidence now (the business's own sources, under its current rules)",
                    "reaches": [], "passes": []})
    days = (first or {}).get("days")

    def score(p: dict) -> tuple:
        if p["kind"] == "wait":
            s = 1 if p["reaches"] and days is not None and days <= WAIT_SHORT_DAYS else 3
            return (s + (10 if no_delay else 0), 0)
        if p["exact"] and (p["reaches"] or p["passes"]):
            return (0, 0 if p["kind"] == "trial" else 1)
        if p["kind"] in ("trial", "lenient_copy", "word_trial"):
            return (2, {"lenient_copy": 0, "trial": 1, "word_trial": 2}[p["kind"]])
        return ({"backfill": 4, "business_change": 5}.get(p["kind"], 6), 0)
    out.sort(key=score)
    for i, p in enumerate(out, 1):
        p["id"] = f"p{i}"
        p["recommended"] = i == 1
    return out


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n - 1].rsplit(" ", 1)[0] + "…"


def _short_setting(e: dict) -> str:
    return {"label_policy": "the “observed only” outcome policy", "label_risk": "the risk setting",
            "fit_data": "the fit data amount"}.get(e.get("setting"), f"“leave {e.get('method')} blank”")


def _dates_words(g: dict) -> str:
    lab = g.get("labelled") or {}
    st = g.get("settled") or {}
    if lab.get("after") is None:
        return ""
    s = f"{lab['after']} settled dates with outcomes instead of {lab.get('now')}"
    if st.get("after") is not None and st.get("after") != lab.get("after"):
        s += f" (of {st['after']} settled)"
    if g.get("reaches"):
        s += " — reaches " + " and ".join(g["reaches"])
    return s



def assess(b: dict, fit: dict | None = None, *, count: bool = True) -> dict:
    out: dict[str, Any] = {"version": VERSION, "business": b.get("id"), "name": b.get("name"), "at": time.time(),
                           "p34": {}, "counts": None, "entries": [], "dropped": [], "notes": [], "open_questions": [],
                           "paths": []}
    try:
        horizon = p34.horizon_of(b)
        out["horizon"] = horizon
        view = out["p34"] = p34_view(b, fit)
        counts = count_lifts(b, horizon) if count else None
        if counts:
            out["counts"] = {k: v for k, v in counts.items() if not k.startswith("_")}
            out["counts"]["window"] = counts.get("_window")
            if not view.get("dates"):
                view["dates"], view["gates"] = counts.get("now"), gates(counts.get("now"))
        entries = _settings(b, counts, view)
        desc, dropped = _description(b)
        entries += desc
        entries += _file_layer(b, "research/LABELS.md", "labels")
        entries += _file_layer(b, "memory/MEMORY.md", "memory")
        answers, out["open_questions"] = questions(b)
        entries += answers
        entries += _app_limits(b, view, counts, horizon)
        for i, e in enumerate(entries, 1):
            e["id"] = f"r{i}"
        for j, e in enumerate(dropped, 1):
            e["id"] = f"d{j}"
        _twins(entries)
        out["entries"], out["dropped"] = entries, dropped
        out["notes"] = notes(b)
        gap = None
        try:
            from . import fit_evidence
            gap = fit_evidence.coverage_gap(b)
        except Exception:
            gap = None
        out["rejects_delay"] = [f"note #{n['id']}" for n in out["notes"] if n["rejects_delay"]] + \
            [f"question #{e['question']}" for e in answers if e.get("rejects_delay")]
        out["paths"] = _paths(b, entries, counts, view, gap, horizon, bool(out["rejects_delay"]))
    except Exception as e:
        events.emit("error", f"assessing what keeps history from P34 failed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        if not out["paths"]:
            out["paths"] = [{"id": "p1", "kind": "wait", "entries": [], "clicks": 0, "exact": False,
                             "when": "as menus settle", "label": "Wait for more menus to settle",
                             "reaches": [], "passes": [], "recommended": True}]
    return out



def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return ""


def dates_line(d: dict | None) -> str:
    if not d:
        return ""
    held = int(d.get("held_out") or 0)
    s = (f"P34 counts dates, not menus: {int(d.get('settled') or 0):,} settled dates "
         f"({int(d.get('labelled') or 0):,} with an outcome")
    if held:
        nl = int(d.get("newest_labelled") or 0)
        s += f"; {nl} of the newest {held} it holds out {'has one' if nl == 1 else 'have one'}"
    s += f"), {int(d.get('settled_menus') or 0):,} settled menus"
    if d.get("unsettled_menus"):
        s += f"; {int(d['unsettled_menus']):,} menu{'' if int(d['unsettled_menus']) == 1 else 's'} still within " \
             "their write-off"
    return s + (APP_MENU_COUNT if d.get("horizon") else "")


APP_MENU_COUNT = " (the app's count, by menu id)"


def gates_line(gs: list[dict]) -> str:
    return "; ".join(f"{g['model']} needs {g['words']} — " + ("passes" if g["ok"] else g["short"]) for g in gs)


def markdown(a: dict) -> str:
    v = a.get("p34") or {}
    lines = [f"# What keeps history away from P34 — {a.get('name') or a.get('business')}", "",
             f"Assessed {_when(a.get('at'))} by the app (history_rules.assess; read-only). P34 counts distinct "
             "settled T (dates), never menus.", ""]
    lines += ["## P34's measure", ""]
    if v.get("dates"):
        lines.append(f"- {dates_line(v['dates'])} ({v.get('source') or 'the app’s own count'})")
    else:
        lines.append("- no request counted yet")
    if v.get("gates"):
        lines.append(f"- gates: {gates_line(v['gates'])}")
    if v.get("refused"):
        r = v["refused"]
        lines.append(f"- {r['words']}" + (f" (P34: {r['p34']})" if r.get("p34") else ""))
    if v.get("settled_left_out"):
        lo = v["settled_left_out"]
        lines.append(f"- the request's window left out {lo.get('menus')} settled menus "
                     f"({lo.get('dates')} settled dates)")
    if v.get("unsettled_dropped"):
        u = v["unsettled_dropped"]
        lines.append(f"- P34 left out {u.get('menus')} menus ({u.get('rows'):,} rows) still within their write-off")
    lines += ["", "## Click paths to a fit (the first is recommended)", ""]
    for p in a.get("paths") or []:
        mark = " **(recommended)**" if p.get("recommended") else ""
        lines.append(f"- {p['id']} [{p['kind']}] {p['label']}{mark}"
                     + (f" — entries {', '.join(p['entries'])}" if p.get("entries") else ""))
    by_kind: dict[str, list[dict]] = {}
    for e in a.get("entries") or []:
        by_kind.setdefault(e["kind"], []).append(e)
    titles = {"open": "Open (a trial copy may lift them)", "candidate": "Passages to classify (the robot: open, "
              "finding, boundary or operating)", "guard": "Integrity guards (never offered)",
              "decision": "The member's standing decisions (stand until their own condition)",
              "answer": "The member's other answers on these subjects", "app_limit": "The app's and P34's limits"}
    for kind in ("open", "candidate", "decision", "answer", "guard", "app_limit"):
        es = by_kind.get(kind)
        if not es:
            continue
        lines += ["", f"## {titles[kind]}", ""]
        for e in es:
            who = ", ".join(x for x in (e.get("by") or "", _when(e.get("at"))) if x)
            seq = f" (P34 description seq {e['seq']})" if e.get("seq") else ""
            lines.append(f"- {e['id']} — {e['where']}{seq}: “{_clip(e['quote'], 300)}”"
                         + (f" — {who}" if who else ""))
            if e.get("keeps_out"):
                lines.append(f"  - keeps out: {e['keeps_out']}")
            if e.get("gain") and e["gain"].get("labelled"):
                lines.append(f"  - lifting it: {_dates_words(e['gain'])} (exact count)")
            elif e.get("gain_note"):
                lines.append(f"  - {e['gain_note']}")
            if e.get("twins"):
                lines.append(f"  - restated in: {', '.join(e['twins'])} (the app's guess)")
            if e.get("condition"):
                lines.append(f"  - its condition: “{e['condition']}”")
    if a.get("dropped"):
        lines += ["", "## Allowances an earlier description version had", ""]
        for e in a["dropped"]:
            lines.append(f"- {e['id']} — {e['where']}: “{_clip(e['quote'], 300)}” — {e.get('by')}, "
                         f"{_when(e.get('at'))}; dropped by {e.get('dropped_by') or 'a later version'}")
    if a.get("notes"):
        lines += ["", "## The member's notes on history (wishes, never rules)", ""]
        for n in a["notes"]:
            lines.append(f"- note #{n['id']} by {n['by']} ({_when(n['at'])}, {n['status']}"
                         + (f", delivered to {n['delivered_run']}" if n.get("delivered_run") else "") + "): “"
                         + _clip(n["text"], 400) + "”" + (" — REJECTS DELAYS" if n.get("rejects_delay") else ""))
    if a.get("open_questions"):
        lines += ["", "## Open questions on these subjects", ""]
        lines += [f"- #{q['question']}: {q['title']}" for q in a["open_questions"]]
    return "\n".join(lines) + "\n"


def write(b: dict, a: dict | None = None) -> dict:
    a = a if a is not None else assess(b)
    try:
        root = pathlib.Path(b["folder"])
        (root / "research").mkdir(parents=True, exist_ok=True)
        (root / REPORT_MD).write_text(markdown(a))
        (root / REPORT_JSON).write_text(json.dumps(a, indent=1, default=_json_default))
    except Exception as e:
        events.emit("error", f"writing {REPORT_MD} failed: {type(e).__name__}: {e}", business_id=b.get("id"))
    return a


CACHE_S = 600


def _sig(b: dict) -> list:
    """What an assessment depends on, cheaply: the tables' files, the settings, the newest description version, the newest note and the newest question change."""
    try:
        files = [list(p34.file_sig(p34.table_path(b["folder"], n)) or ()) for n in p34.REQUEST_TABLES]
    except Exception:
        files = []
    try:
        mx = db.q1("SELECT (SELECT MAX(seq) FROM p34_descriptions WHERE business_id=?) d, "
                   "(SELECT MAX(id) FROM robot_notes WHERE business_id=?) n, "
                   "(SELECT MAX(updated_at) FROM tasks WHERE business_id=? AND list='question') q",
                   (b["id"], b["id"], b["id"])) or {}
    except Exception:
        mx = {}
    return [files, p34.policy_of(b), p34.blank_of(b), bool(p34.risk_of(b)), p34.window_of(b), p34.horizon_of(b),
            mx.get("d"), mx.get("n"), mx.get("q")]


def cached(b: dict, *, force: bool = False, now: float | None = None) -> dict:
    """The newest written assessment while it is younger than CACHE_S and `_sig` is unchanged, else `write` (assess and write)."""
    now = now or time.time()
    sig = json.loads(json.dumps(_sig(b), default=_json_default))
    if not force:
        try:
            a = json.loads((pathlib.Path(b["folder"]) / REPORT_JSON).read_text())
            if a.get("version") == VERSION and now - float(a.get("at") or 0) < CACHE_S and a.get("sig") == sig:
                return a
        except (OSError, ValueError, TypeError):
            pass
    a = assess(b)
    a["sig"] = sig
    return write(b, a)


def _json_default(v: Any) -> Any:
    if hasattr(v, "item"):
        return v.item()
    if isinstance(v, (set, frozenset)):
        return sorted(v)
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return str(v)


def evidence_lines(a: dict) -> list[str]:
    v = a.get("p34") or {}
    out = ["", "## What keeps history out (research/HISTORY_RULES.md)"]
    if v.get("dates"):
        out.append(f"- {dates_line(v['dates'])}")
    if v.get("gates"):
        out.append(f"- P34's gates: {gates_line(v['gates'])}")
    for e in a.get("entries") or []:
        if e["kind"] in ("open", "decision") or (e["kind"] == "candidate" and e["layer"] == "description"):
            g = f" — lifting it: {_dates_words(e['gain'])}" if e.get("gain") and e["gain"].get("labelled") else ""
            out.append(f"- {e['id']} [{e['kind']}] {e['where']}: “{_clip(e['quote'], 200)}” — "
                       f"{e.get('by') or 'unknown'}{', ' + _when(e.get('at')) if e.get('at') else ''}{g}")
    guards = [e for e in a.get("entries") or [] if e["kind"] == "guard"]
    if guards:
        out.append(f"- integrity guards (never offered): {', '.join(e['id'] for e in guards)}")
    for n in a.get("notes") or []:
        out.append(f"- note #{n['id']} by {n['by']}: “{_clip(n['text'], 240)}”"
                   + (" — it rejects delays: `wait` is not the recommendation" if n.get("rejects_delay") else ""))
    out.append("- click paths to a fit (the first is the app's recommendation): "
               + "; ".join(f"{p['id']} {p['label']}" for p in (a.get("paths") or [])[:5]))
    return out
