from __future__ import annotations

import hashlib
import json
import pathlib
import re
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events
from . import competition_math as cm

router = APIRouter()

META = "competition"
HISTORY_META = "competition_history"
ASK_META = "competition_ask"
PASS_META = "competition_pass"
CAL_META = "competition_calibration"
HISTORY_KEPT = 20
CONFIG_FILE = "data/competition.config.json"
SKILL = "skills/competition.md"
CATEGORY = "competition"
ASK_REF = "competition-mode:"
CAL_REF = "competition-share:"
KIND = "labels"
ENTRY = "collect"
SIGNAL = "instrument"
SOURCES = ("member", "agent", "default")
DETECTION_ENDS = ("careful", "central", "optimistic")
DETECTION_WORDS = {"careful": "careful (the low end of the robot's range)", "central": "central (the robot's number)",
                   "optimistic": "optimistic (the high end of the robot's range)"}
DETECTION_SAID = {"careful": "the low end of the robot's units-per-event range",
                  "central": "the robot's own number of units per event",
                  "optimistic": "the high end of the robot's units-per-event range"}
PASS_SETTING = "competition_pass"
FLOORS = ("cost_plus_fees", "cost_plus_fees_margin")
MEASURES = ("reprice_per_day", "offer_changes_per_day", "reaction_hours", "reaction_step", "entry_response_6h",
            "entry_response_24h", "entry_response_7d", "war_depth", "below_cost_share", "turnover_30d",
            "entries_per_month", "realised_share")
MEASURES_MIN = 3
TEXT_MIN, TEXT_MAX = 20, 600
SOURCE_TEXT_MIN, SOURCE_TEXT_MAX = 10, 300
WHY_MIN, WHY_MAX = 10, 1000
ROBOT_FIELDS = ("competitor_rule", "allocation", "allocation_source", "period", "table", "assessment", "params",
                "repricer", "recommendation")
REQUIRED = ("competitor_rule", "allocation", "allocation_source", "period", "assessment", "repricer",
            "recommendation")
PASS_STAGES = ("collect", "assemble", "fit", "execute", "monitor")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

OPTION_USE = "Use {mode}"
OPTION_KEEP = "Keep {mode}"
OPTION_RELABEL = "Relabel with the measured share"
OPTION_KEEP_SHARE = "Keep the stated share"

WORDS = {
    "mode": "mode: one of " + ", ".join(f"{m} ({cm.MODE_WORDS[m]})" for m in cm.MODES),
    "mode_robot": ("mode: the competition mode is the member's choice (the Instrument tab) — put yours in "
                   "`recommendation` {{mode, why}}: the member is asked when it differs from a mode nobody chose"),
    "shape": "the competition section: a JSON object with " + ", ".join(ROBOT_FIELDS),
    "unknown": "{k}: unknown field (allowed: " + ", ".join(ROBOT_FIELDS) + ")",
    "text": "{k}: {lo}–{hi} characters",
    "allocation": "allocation: one of " + ", ".join(f"{a} ({cm.ALLOCATION_WORDS[a]})" for a in cm.ALLOCATIONS),
    "period": "period: the competition table's period on the menus' clock — a number above 0 in the menus' T unit",
    "table": "table: the competition table inside the business folder — research/competition.parquet or .csv",
    "assessment": ("assessment: {{class: passive | reactive | aggressive, measures: {{…}} (at least "
                   f"{MEASURES_MIN} of " + ", ".join(MEASURES) + "), summary}}"),
    "measure": "assessment.measures.{k}: a number (or leave it out)",
    "measure_unknown": "assessment.measures.{k}: unknown measure (one of " + ", ".join(MEASURES) + ")",
    "params": ("params: {preserve_fraction (0 < f ≤ 1, “1/3 or lower”), dump: {reaction_delay (T units ≥ 0), "
               "reaction_step (0–1), floor: cost_plus_fees | cost_plus_fees_margin, min_margin (0–1)}}"),
    "recommendation": "recommendation: {mode: dump | equalize | preserve, why (20–600 characters)}",
    "secret": "{where}: holds what looks like a secret — never put one in the competition section",
    "why": f"--why: what you based it on ({WHY_MIN}–{WHY_MAX} characters)",
    "run": "only a robot run of this business records the competition section",
    "set": "Competition section recorded (rule id {fp}).{rec}",
    "rec_asked": (" Your recommendation ({mode}) differs from the mode in force, which nobody chose: the member is "
                  "asked (question #{task})."),
    "rec_shown": " Your recommendation ({mode}) differs from the member's choice ({cur}): it is shown on the "
                 "Instrument tab; build with {cur}.",
    "checked": ("The section is valid (rule id {fp}); nothing was recorded — `hcb instrument competition set` "
                "records it."),
    "archived": "This business is archived: wake it to change how it deals with competition.",
    "member_only": "the competition mode is the member's choice (or their agent's)",
    "same": "The competition mode is already {mode}.",
    "saved": "How this business deals with competition: {mode}.",
    "change": " Business change #{seq} rebuilds the outcomes, the sales tape and the past-sales features with it.",
    "change_busy": (" Business change #{seq} is on its way: the outcomes are rebuilt with it once that change ended "
                    "(the robot follows research/INSTRUMENT.md from now on)."),
    "repricer_dump": ("the repricer (the exit policy or the instrument's paragraph) never undercuts continuously, so "
                      "Dump price cannot hold: describe how the repricer follows the mode, or report a discrepancy "
                      "(`hcb instrument discrepancy --about terms`)"),
    "repricer_missing": "say how the repricer follows the mode (`repricer`)",
    "actor": ("the instrument's observations record impact_actor = operator, but rivals' repricing is "
              "other_participants (skills/competition.md, “Assessing the rivals”)"),
    "event_set": "competition section recorded by {by}: rule id {fp} ({mode})",
    "event_mode": "competition mode → {mode} ({by})",
    "pass_summary": ("The competition pass: record how this business deals with competition (skills/competition.md — "
                     "the competitor rule, the venue's allocation, the assessment of the rivals, the mode's parameters "
                     "and your recommendation: `hcb instrument competition set`), build research/competition.parquet "
                     "(competitors over time), then rebuild the outcomes, the sales tape and the past-sales features "
                     "under the mode in force ({mode}) and report the labels with signal_model, competition, wins and "
                     "past_features."),
    "mode_summary": ("The member changed how this business deals with competition to {mode}: rebuild the "
                     "competition columns, the outcomes, the sales tape and the past-sales features under it "
                     "(skills/competition.md) and report the labels again."),
}

WORDS_UI = {
    "title": "Competition",
    "lead": ("How this business deals with competition decides how many of the market's sales are ours — in the "
             "history's outcomes, in the sales the past-sales features estimate, and in how the repricer prices."),
    "mode_label": "How to deal with competition",
    "default_note": "Nobody chose yet: the business runs under Equalizing until you do.",
    "member_note": "Chosen by {who}.",
    "rec": "Your robot recommends {mode}: {why}",
    "rec_same": "Your robot agrees: {why}",
    "assessment": "Rivals: {cls}. {summary}",
    "missing": "The robot has not recorded yet: {what}.",
    "complete": "Rule id {fp}.",
    "wins": "The labels say: {sentence}",
    "class_words": {"passive": "passive — they rarely reprice", "reactive": "reactive — they match an undercut "
                    "within a cycle", "aggressive": "aggressive — price wars down to the floor"},
    "save": "Save",
    "saved": "Saved.",
    "later_groups": "One mode for the whole business. A mode per group of items comes later.",
}

BLOCK_WORDS = {
    "title": WORDS_UI["title"],
    "field": WORDS_UI["mode_label"],
    "lead": WORDS_UI["lead"],
    "later": WORDS_UI["later_groups"],
    "tag_robot": "The robot fills the details",
    "tag_robot_tip": ("You choose how to deal with competition. The robot records the rest from evidence — who counts "
                      "as a competitor, how the venue splits its sales, its assessment of the rivals, how the repricer "
                      "follows the mode, and its recommendation. Until it has, the labels' checks only warn."),
    "tag_set": "Recorded",
    "tag_set_tip": "The robot recorded its part. Rule id {fp}.",
    "draft_line": "Your choice: {mode} — applied when you commit.",
    "app_counts": "The app counts: {s}",
    "card": "Competition",
    "commit_title": "Commit how this business deals with competition?",
}
COMMIT_WORDS = {
    "keep": "Records {mode} as your choice of how this business deals with competition — nothing is rebuilt.",
    "rebuild": ("How this business deals with competition becomes {mode}: a business change rebuilds the outcomes, "
                "the sales tape and the past-sales features with it."),
    "plain": "How this business deals with competition becomes {mode} — the robots build with it from now on.",
}


class Invalid(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors



def _meta(b: dict | str) -> dict:
    bid = b if isinstance(b, str) else b.get("id")
    row = db.business(bid) if bid else None
    return (row or (b if isinstance(b, dict) else {}) or {}).get("meta") or {}


def stored(b: dict | str) -> dict:
    """The section as stored (empty when nothing was ever recorded)."""
    s = _meta(b).get(META)
    return dict(s) if isinstance(s, dict) else {}


def fingerprint(sec: dict | None) -> str:
    s = sec if isinstance(sec, dict) else {}
    params = s.get("params") if isinstance(s.get("params"), dict) else {}
    core = {"mode": s.get("mode") or cm.DEFAULT_MODE, "detection_end": s.get("detection_end") or "central",
            "preserve_fraction": round(cm.fraction_of(params.get("preserve_fraction")), 9),
            "dump": params.get("dump") if isinstance(params.get("dump"), dict) else {},
            "allocation": s.get("allocation") or "", "competitor_rule": " ".join(str(s.get("competitor_rule") or
                                                                                      "").split()),
            "period": s.get("period"), "table": s.get("table") or f"{cm.TABLE_STEM}.parquet"}
    return hashlib.sha256(json.dumps(core, sort_keys=True, default=str).encode()).hexdigest()[:16]


def current(b: dict | str) -> dict:
    """The section in force: the stored one with the mode (DEFAULT_MODE when nobody chose), `mode_by` (member | agent | default), the parameters' defaults, its `fingerprint`, `complete` and `missing`."""
    s = stored(b)
    if s.get("mode") not in cm.MODES:
        s["mode"], s["mode_by"] = cm.DEFAULT_MODE, "default"
    s.setdefault("mode_by", "default")
    if s.get("detection_end") not in DETECTION_ENDS:
        s["detection_end"] = "central"
    params = dict(s.get("params") or {}) if isinstance(s.get("params"), dict) else {}
    params["preserve_fraction"] = cm.fraction_of(params.get("preserve_fraction"))
    s["params"] = params
    s.setdefault("table", f"{cm.TABLE_STEM}.parquet")
    s["missing"] = [k for k in REQUIRED if s.get(k) in (None, "", {}, [])]
    s["complete"] = not s["missing"]
    s["fingerprint"] = fingerprint(s)
    return s


def mode_of(b: dict | str) -> str:
    try:
        return current(b)["mode"]
    except Exception:
        return cm.DEFAULT_MODE


def enforced(b: dict | str) -> bool:
    """The robot's part is recorded: the checks refuse from now on (before, they warn)."""
    try:
        return bool(current(b)["complete"])
    except Exception:
        return False


def reacts(sec: dict | None) -> bool:
    """The assessment says the rivals react within a selling window (reactive or aggressive)."""
    a = (sec or {}).get("assessment") if isinstance((sec or {}).get("assessment"), dict) else {}
    return a.get("class") in ("reactive", "aggressive")


def _clip(t: Any, n: int = 200) -> str:
    s = " ".join(str(t or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _text_ok(v: Any, lo: int, hi: int) -> bool:
    return isinstance(v, str) and lo <= len(v.strip()) <= hi and not CONTROL_RE.search(v)


def _num(v: Any) -> float | None:
    return cm._f(v)


def _secret_errs(errs: list[str], texts: list[tuple[str, str]]) -> None:
    try:
        from . import secretscan
        values = secretscan.own_values()
        for where, t in texts:
            if t and secretscan.refusal(t, where, values=values):
                errs.append(WORDS["secret"].format(where=where))
    except Exception:
        pass


def validate_robot(doc: Any) -> tuple[dict, list[str], list[str]]:
    """The robot's part → (clean, errors, warnings)."""
    errs: list[str] = []
    warns: list[str] = []
    if not isinstance(doc, dict):
        return {}, [WORDS["shape"]], []
    out: dict[str, Any] = {}
    for k in sorted(set(doc) - set(ROBOT_FIELDS) - {"mode"}):
        errs.append(WORDS["unknown"].format(k=k))
    if "mode" in doc:
        errs.append(WORDS["mode_robot"])
    texts: list[tuple[str, str]] = []
    for k, lo, hi in (("competitor_rule", TEXT_MIN, TEXT_MAX), ("allocation_source", SOURCE_TEXT_MIN,
                                                                 SOURCE_TEXT_MAX), ("repricer", SOURCE_TEXT_MIN,
                                                                                    TEXT_MAX)):
        if k in doc:
            if _text_ok(doc[k], lo, hi):
                out[k] = doc[k].strip()
                texts.append((k, out[k]))
            else:
                errs.append(WORDS["text"].format(k=k, lo=lo, hi=hi))
    if "allocation" in doc:
        if doc["allocation"] in cm.ALLOCATIONS:
            out["allocation"] = doc["allocation"]
        else:
            errs.append(WORDS["allocation"])
    if "period" in doc:
        p = _num(doc["period"])
        if p is not None and p > 0:
            out["period"] = p
        else:
            errs.append(WORDS["period"])
    if "table" in doc:
        t = doc["table"]
        if isinstance(t, str) and re.fullmatch(r"research/[A-Za-z0-9_./-]{1,120}\.(parquet|csv)", t.strip()) \
                and ".." not in t:
            out["table"] = t.strip()
        else:
            errs.append(WORDS["table"])
    if "assessment" in doc:
        a = doc["assessment"]
        if not isinstance(a, dict) or a.get("class") not in cm.MARKET_CLASSES:
            errs.append(WORDS["assessment"])
        else:
            ms = a.get("measures") if isinstance(a.get("measures"), dict) else {}
            clean_m: dict[str, float] = {}
            for k, v in ms.items():
                if k not in MEASURES:
                    errs.append(WORDS["measure_unknown"].format(k=k))
                elif v is None:
                    continue
                elif _num(v) is None:
                    errs.append(WORDS["measure"].format(k=k))
                else:
                    clean_m[k] = float(v)
            if len(clean_m) < MEASURES_MIN:
                errs.append(WORDS["assessment"])
            summ = a.get("summary")
            if not _text_ok(summ, TEXT_MIN, TEXT_MAX):
                errs.append(WORDS["text"].format(k="assessment.summary", lo=TEXT_MIN, hi=TEXT_MAX))
            else:
                texts.append(("assessment.summary", summ))
            for k in sorted(set(a) - {"class", "measures", "summary"}):
                errs.append(f"assessment.{k}: unknown field (class, measures, summary)")
            out["assessment"] = {"class": a["class"], "measures": clean_m, "summary": str(summ or "").strip()}
    if "params" in doc:
        p = doc["params"]
        ok = isinstance(p, dict) and not (set(p) - {"preserve_fraction", "dump"})
        clean_p: dict[str, Any] = {}
        if ok and "preserve_fraction" in p:
            f = _num(p["preserve_fraction"])
            ok = f is not None and 0 < f <= 1
            if ok:
                clean_p["preserve_fraction"] = f
        if ok and "dump" in p:
            d = p["dump"]
            ok = isinstance(d, dict) and not (set(d) - {"reaction_delay", "reaction_step", "floor", "min_margin"})
            dd: dict[str, Any] = {}
            if ok:
                for k, lo, hi in (("reaction_delay", 0.0, float("inf")), ("reaction_step", 0.0, 1.0),
                                  ("min_margin", 0.0, 1.0)):
                    if k in d:
                        v = _num(d[k])
                        if v is None or not lo <= v <= hi:
                            ok = False
                        else:
                            dd[k] = v
                if "floor" in d:
                    if d["floor"] in FLOORS:
                        dd["floor"] = d["floor"]
                    else:
                        ok = False
                if dd.get("floor") == "cost_plus_fees_margin" and "min_margin" not in dd:
                    ok = False
            clean_p["dump"] = dd
        if ok:
            out["params"] = clean_p
        else:
            errs.append(WORDS["params"])
    if "recommendation" in doc:
        r = doc["recommendation"]
        if isinstance(r, dict) and r.get("mode") in cm.MODES and _text_ok(r.get("why"), TEXT_MIN, TEXT_MAX) \
                and not (set(r) - {"mode", "why"}):
            out["recommendation"] = {"mode": r["mode"], "why": r["why"].strip()}
            texts.append(("recommendation.why", r["why"]))
        else:
            errs.append(WORDS["recommendation"])
    a = out.get("assessment") or {}
    r = out.get("recommendation") or {}
    if a and r and cm.RECOMMENDED.get(a.get("class")) != r.get("mode"):
        warns.append(f"recommendation: {r['mode']} for a {a['class']} market — skills/competition.md recommends "
                     f"{cm.RECOMMENDED[a['class']]} there; say why in `recommendation.why`")
    _secret_errs(errs, texts)
    return out, errs, warns


def _save(b: dict, sec: dict, *, by: str, why: str) -> dict:
    """Store `sec` as the section in force (the earlier one kept in the history), then the files."""
    bid = b["id"]
    old = stored(bid)
    sec = {k: v for k, v in sec.items() if k not in ("missing", "complete", "fingerprint")}
    sec["version"] = int(old.get("version") or 0) + 1
    sec["updated_at"], sec["updated_by"], sec["why"] = time.time(), by, _clip(why, WHY_MAX)
    hist = list(_meta(bid).get(HISTORY_META) or [])
    if old:
        hist.append({**old, "fingerprint": fingerprint(old)})
    db.merge_meta(bid, **{META: sec, HISTORY_META: hist[-HISTORY_KEPT:]})
    fresh = db.business(bid) or b
    write_files(fresh)
    events.state(bid, SIGNAL)
    return current(fresh)


def write_files(b: dict) -> None:
    try:
        cur = current(b)
        cfg = {"mode": cur["mode"], "mode_words": cm.MODE_WORDS[cur["mode"]], "mode_by": cur["mode_by"],
               "detection_end": cur["detection_end"],
               "preserve_fraction": cur["params"]["preserve_fraction"],
               "dump": (cur["params"].get("dump") or {}), "allocation": cur.get("allocation"),
               "competitor_rule": cur.get("competitor_rule"), "period": cur.get("period"),
               "table": cur.get("table"), "fingerprint": cur["fingerprint"], "complete": cur["complete"],
               "coverage_min": cm.CALIBRATION["coverage_min"], "modes": list(cm.MODES),
               "formulas": {"equalize": "M_t / (n_t + 1)",
                            "preserve": "M_t * min(1, preserve_fraction / n_t)",
                            "dump": "the robot's price path against the rivals' reaction (bounds 0..M_t)"},
               "written_by": "the app (competition.py) — never edit; `hcb instrument competition` shows it"}
        p = pathlib.Path(b["folder"]) / CONFIG_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp")
        tmp.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        events.emit("error", f"writing {CONFIG_FILE} failed: {type(e).__name__}: {e}", business_id=b.get("id"))
    try:
        from . import instrument
        if instrument.current(b["id"]):
            instrument.write_file(b)
    except Exception as e:
        events.emit("error", f"rewriting research/INSTRUMENT.md after the competition section failed: {e}",
                    business_id=b.get("id"))


def file_lines(b: dict) -> list[str]:
    try:
        cur = current(b)
        m = cur["mode"]
        out = ["", "## Competition (how many of the market's sales are ours — follow this exactly)", "",
               f"- Mode: **{cm.MODE_WORDS[m]}** (`{m}`) — {cm.MODE_HOW[m]}. "
               + ("Nobody chose yet: the default." if cur["mode_by"] == "default" else
                  f"Chosen by {cur['mode_by']}."),
               f"- Rule id (fingerprint) `{cur['fingerprint']}` — the labels report's `competition.fingerprint`; "
               f"the build reads {CONFIG_FILE}.",
               f"- Detection end: {DETECTION_WORDS[cur['detection_end']]} — the labels use that end of your stated "
               "units_per_event range (the member's choice on the Risk tab)."]
        if m == "preserve":
            out.append(f"- Market preservation's fraction: {cur['params']['preserve_fraction']:.4g} (PLACEHOLDER "
                       "“1/3 or lower” until own trades measure it).")
        if m == "dump":
            d = cur["params"].get("dump") or {}
            out.append("- Dump price: never below the floor (" + (d.get("floor") or "cost_plus_fees")
                       + "): below-cost pricing to drive rivals out is never run. Reaction delay "
                       + (f"{d['reaction_delay']:g}" if "reaction_delay" in d else "NOT STATED")
                       + ", step " + (f"{d['reaction_step']:g}" if "reaction_step" in d else "NOT STATED") + ".")
        for k, label in (("allocation", "Venue allocation"), ("competitor_rule", "Competitors"),
                         ("period", "Period (menus' T unit)"), ("table", "Table"), ("repricer", "Repricer")):
            v = cur.get(k)
            if v not in (None, ""):
                if k == "allocation":
                    v = f"`{v}` — {cm.ALLOCATION_WORDS.get(v, '')}"
                out.append(f"- {label}: {v}")
        a = cur.get("assessment") or {}
        if a:
            ms = ", ".join(f"{k} {v:g}" for k, v in (a.get("measures") or {}).items())
            out.append(f"- Rivals: {a.get('class')} ({ms}). {a.get('summary') or ''}".rstrip())
        r = cur.get("recommendation") or {}
        if r:
            out.append(f"- The robot's recommendation: {cm.MODE_WORDS.get(r.get('mode'), r.get('mode'))} — "
                       f"{r.get('why')}")
        if cur["missing"]:
            out.append(f"- NOT RECORDED YET: {', '.join(cur['missing'])} — `hcb instrument competition set "
                       f"@research/competition.json --why \"…\"` ({SKILL}).")
        out.append(f"- Every reconstructed outcome, the sales tape and the past-sales features follow this mode "
                   f"({SKILL}); a mode per item group comes later — one mode for the business now.")
        return out
    except Exception:
        return []


def robot_view(b: dict) -> dict:
    """`hcb instrument competition`: the section in force, what is missing, the commands, the formulas."""
    cur = current(b)
    return {"ok": True, "section": {k: v for k, v in cur.items()}, "mode_words": cm.MODE_WORDS[cur["mode"]],
            "modes": {m: {"words": cm.MODE_WORDS[m], "how": cm.MODE_HOW[m]} for m in cm.MODES},
            "allocations": dict(cm.ALLOCATION_WORDS), "classes": list(cm.MARKET_CLASSES),
            "recommended": dict(cm.RECOMMENDED), "measures": list(MEASURES), "config_file": CONFIG_FILE,
            "table_columns": list(cm.TABLE_COLS), "evidence_columns": list(cm.EVIDENCE_COLS),
            "coverage_min": cm.CALIBRATION["coverage_min"], "skill": SKILL,
            "note": ("The mode is the member's; record the rest with `hcb instrument competition set "
                     "@research/competition.json --why \"…\"` (`check` first).") if cur["missing"] else
                    "Recorded. Build every reconstructed outcome, the tape and the past-sales features with it.",
            "warnings": warnings(b, cur)}


def warnings(b: dict, cur: dict | None = None) -> list[str]:
    out: list[str] = []
    try:
        cur = cur or current(b)
        if not cur.get("repricer") and not cur["missing"] == list(REQUIRED):
            out.append(WORDS["repricer_missing"])
        if cur["mode"] == "dump":
            text = " ".join(str(x) for x in (cur.get("repricer"), _instrument_text(b))).lower()
            says_no = any(w in text for w in ("never undercut", "not undercut", "no undercut", "does not undercut",
                                              "once a day"))
            says_yes = any(w in text for w in ("undercut", "below every", "lowest offer", "beat the"))
            if text.strip() and (says_no or not says_yes):
                out.append(WORDS["repricer_dump"])
        obs = _observations(b)
        if obs.get("impact_actor") == "operator" and obs.get("impact_pattern") == "competitive_repricing":
            out.append(WORDS["actor"])
    except Exception:
        return out
    return out


def _instrument_text(b: dict) -> str:
    try:
        from . import instrument
        cur = instrument.current(b["id"]) or {}
        pol = cur.get("exit_policy") or {}
        return " ".join(str(x) for x in (cur.get("paragraph") or "", json.dumps(pol)[:4000]))
    except Exception:
        return ""


def _observations(b: dict) -> dict:
    try:
        from . import instrument
        cur = instrument.current(b["id"]) or {}
        obs = cur.get("observations") or {}
        return obs if isinstance(obs, dict) else {}
    except Exception:
        return {}



def robot_set(b: dict, doc: Any, *, why: Any, run_id: str | None, by: str = "the robot") -> dict:
    """`hcb instrument competition set`: the robot's part (validate_robot) merged over the stored section."""
    clean, errs, warns = validate_robot(doc)
    w = why if isinstance(why, str) else ""
    if not WHY_MIN <= len(w.strip()) <= WHY_MAX:
        errs.append(WORDS["why"])
    if errs:
        raise Invalid(errs)
    old = stored(b)
    sec = {**old, **clean, "robot_by": by, "robot_at": time.time(), "robot_run": run_id}
    cur = _save(b, sec, by=by, why=w)
    events.emit("supervisor", WORDS["event_set"].format(by=by, fp=cur["fingerprint"], mode=cur["mode"]),
                business_id=b["id"], run_id=run_id)
    rec = ""
    r = cur.get("recommendation") or {}
    if r.get("mode") and r["mode"] != cur["mode"]:
        if cur["mode_by"] == "default":
            tid = _ask_mode(db.business(b["id"]) or b, cur)
            rec = WORDS["rec_asked"].format(mode=cm.MODE_WORDS[r["mode"]], task=tid) if tid else ""
        else:
            rec = WORDS["rec_shown"].format(mode=cm.MODE_WORDS[r["mode"]], cur=cm.MODE_WORDS[cur["mode"]])
    return {"ok": True, "fingerprint": cur["fingerprint"], "mode": cur["mode"], "complete": cur["complete"],
            "missing": cur["missing"], "warnings": warns + warnings(b, cur),
            "note": WORDS["set"].format(fp=cur["fingerprint"], rec=rec)}


def robot_check(b: dict, doc: Any) -> dict:
    """`hcb instrument competition check`: the same validation, the rule id it would have, nothing recorded."""
    clean, errs, warns = validate_robot(doc)
    if errs:
        raise Invalid(errs)
    merged = {**stored(b), **clean}
    if merged.get("mode") not in cm.MODES:
        merged["mode"] = cm.DEFAULT_MODE
    fp = fingerprint(merged)
    missing = [k for k in REQUIRED if merged.get(k) in (None, "", {}, [])]
    return {"ok": True, "fingerprint": fp, "missing": missing, "warnings": warns,
            "note": WORDS["checked"].format(fp=fp)}



def has_reconstructed(b: dict) -> bool:
    """The business's newest labels report has a method that reconstructs from a signal (family events | vanished | comps | custom) with rows."""
    try:
        from . import labels
        rep = labels.latest(b["id"])
        for m in ((rep or {}).get("doc") or {}).get("methods") or []:
            if isinstance(m, dict) and m.get("family") in cm.RECONSTRUCTING and int(m.get("rows") or 0) > 0:
                return True
        return False
    except Exception:
        return False


def member_set_mode(b: dict, mode: Any, who: str) -> dict:
    """The member (or their agent) chooses the mode."""
    if mode not in cm.MODES:
        raise Invalid([WORDS["mode"]])
    cur = current(b)
    by = "member" if caller.is_member(who) else "agent"
    if cur["mode"] == mode and cur["mode_by"] != "default":
        return {"status": "same", "said": WORDS["same"].format(mode=cm.MODE_WORDS[mode])}
    sec = {**stored(b), "mode": mode, "mode_by": by, "mode_who": who, "mode_at": time.time()}
    new = _save(b, sec, by=who, why=f"{who} chose {cm.MODE_WORDS[mode]}")
    events.emit("supervisor", WORDS["event_mode"].format(mode=cm.MODE_WORDS[mode], by=who), business_id=b["id"])
    _close_ask(b["id"], "answered on the Instrument tab")
    said = WORDS["saved"].format(mode=cm.MODE_WORDS[mode])
    out: dict[str, Any] = {"status": "saved", "said": said, "fingerprint": new["fingerprint"]}
    if cur["mode"] != mode and has_reconstructed(b) and (b.get("stage") in PASS_STAGES):
        c, busy = _file_change(b, WORDS["mode_summary"].format(mode=cm.MODE_WORDS[mode]), who)
        if c:
            out["change"] = c
            out["said"] = said + WORDS["change"].format(seq=c["seq"])
        elif busy:
            out["said"] = said + WORDS["change_busy"].format(seq=busy["seq"])
    return out


def member_set_detection(b: dict, end: Any, who: str) -> dict:
    """The member (or their agent) chooses which end of the robot's stated units-per-event range the labels use (the Risk tab's what-if: careful | central | optimistic)."""
    if end not in DETECTION_ENDS:
        raise Invalid([f"detection_end: one of {', '.join(DETECTION_ENDS)}"])
    cur = current(b)
    if cur["detection_end"] == end:
        return {"status": "same", "said": f"The labels already use {DETECTION_SAID[end]}."}
    sec = {**stored(b), "detection_end": end, "detection_who": who, "detection_at": time.time()}
    new = _save(b, sec, by=who, why=f"{who} chose the {end} detection end")
    said = f"The labels use {DETECTION_SAID[end]} from now on."
    out: dict[str, Any] = {"status": "saved", "said": said, "fingerprint": new["fingerprint"]}
    if has_reconstructed(b) and b.get("stage") in PASS_STAGES:
        c, busy = _file_change(b, f"The member chose {DETECTION_SAID[end]} for the labels: rebuild the outcomes, "
                                  "the sales tape and the past-sales features with it (skills/outcome-paths.md, "
                                  "“From a signal to our sales”).", who)
        if c:
            out["change"] = c
            out["said"] = said + WORDS["change"].format(seq=c["seq"])
        elif busy:
            out["said"] = said + WORDS["change_busy"].format(seq=busy["seq"])
    return out


def _file_change(b: dict, summary: str, who: str) -> tuple[dict | None, dict | None]:
    """A `labels` business change (internal, from Collect data) → (change, None) or (None, the change on its way)."""
    try:
        from . import business_change
        if KIND not in getattr(business_change, "KINDS", ()):
            return None, None
        try:
            c = business_change.request(b, {"summary": _clip(summary, 1990), "kind": KIND}, who, internal=True,
                                        entry=ENTRY)
            return c, None
        except business_change.Busy as e:
            return None, e.change
    except Exception as e:
        events.emit("error", f"the competition change could not be filed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None, None


def _ask_mode(b: dict, cur: dict) -> int | None:
    """ONE question: the robot recommends another mode than the one nobody chose."""
    try:
        from . import orchestrator
        r = cur.get("recommendation") or {}
        rec_fp = fingerprint({**cur, "mode": r.get("mode")})
        last = _meta(b).get(ASK_META) if isinstance(_meta(b).get(ASK_META), dict) else {}
        if last.get("fp") == rec_fp:
            return last.get("task") if last.get("status") == "open" else None
        use = OPTION_USE.format(mode=cm.MODE_WORDS[r["mode"]])
        keep = OPTION_KEEP.format(mode=cm.MODE_WORDS[cur["mode"]])
        a = cur.get("assessment") or {}
        body = "\n\n".join([
            f"How this business deals with competition decides how many of the market's sales are ours — in the "
            f"history's outcomes, in the estimated past sales P34 reads, and in how the repricer prices. Nobody chose "
            f"yet, so it runs under {cm.MODE_WORDS[cur['mode']]}.",
            f"Your robot measured the rivals as {a.get('class') or 'not assessed'}"
            + (f" ({_clip(a.get('summary'), 300)})" if a.get("summary") else "") + " and recommends "
            f"{cm.MODE_WORDS[r['mode']]}: {_clip(r.get('why'), 400)}",
            f"“{use}” — {cm.MODE_HOW[r['mode']]}. The outcomes are rebuilt with it.",
            f"“{keep}” — {cm.MODE_HOW[cur['mode']]}.",
            "You can change it any time in the Competition block of the Instrument tab's configurator (then "
            "Commit). Nothing waits for your answer."])
        tid = orchestrator.ask(b["id"], _clip(f"Your robot recommends {cm.MODE_WORDS[r['mode']]} against the "
                                              f"competition", 200), body, [use, keep],
                               [{"label": "Instrument", "url": f"#/b/{b['id']}/instrument?show=competition"}],
                               category=CATEGORY, ref=f"{ASK_REF}{rec_fp}")
        db.merge_meta(b["id"], **{ASK_META: {"task": tid, "mode": r["mode"], "keep": cur["mode"], "fp": rec_fp,
                                             "at": time.time(), "status": "open"}})
        return tid
    except Exception as e:
        events.emit("error", f"the competition question could not be asked: {type(e).__name__}: {e}",
                    business_id=b.get("id"))
        return None


def _close_ask(bid: str, why: str) -> None:
    try:
        last = _meta(bid).get(ASK_META)
        if isinstance(last, dict) and last.get("status") == "open" and last.get("task"):
            db.x("UPDATE tasks SET status='dismissed', updated_at=? WHERE id=? AND status='open'",
                 (db.now(), int(last["task"])))
            db.merge_meta(bid, **{ASK_META: {**last, "status": "closed", "closed_at": time.time(), "why": why}})
            events.state(bid, "tasks")
    except Exception:
        pass


def _answer_hook(task: dict, answer: str) -> bool:
    """The member's answer to a competition question (the mode recommendation, the measured share)."""
    if task.get("category") != CATEGORY or not task.get("business_id"):
        return False
    b = db.business(task["business_id"])
    if not b:
        return True
    who = task.get("answered_by") or caller.MEMBER
    if not caller.is_member(who):
        events.emit("supervisor", f"the competition question is the member's — {who}'s answer is not acted on",
                    business_id=b["id"])
        return True
    ref = str(task.get("ref") or "")
    a = " ".join(str(answer or "").split()).lower()
    if ref.startswith(ASK_REF):
        last = _meta(b).get(ASK_META) if isinstance(_meta(b).get(ASK_META), dict) else {}
        if last.get("task") != task.get("id") or last.get("status") != "open":
            return True
        use = OPTION_USE.format(mode=cm.MODE_WORDS.get(last.get("mode"), "")).lower()
        if a == use or (last.get("mode") and cm.MODE_WORDS[last["mode"]].lower() in a and "keep" not in a):
            db.merge_meta(b["id"], **{ASK_META: {**last, "status": "use", "answered_at": time.time()}})
            out = member_set_mode(b, last["mode"], who)
            db.notify(b["id"], "info", f"“{b['name']}”: {out['said']}")
        else:
            db.merge_meta(b["id"], **{ASK_META: {**last, "status": "keep", "answered_at": time.time()}})
            sec = {**stored(b), "mode": last.get("keep") or cm.DEFAULT_MODE, "mode_by": "member", "mode_who": who,
                   "mode_at": time.time()}
            _save(b, sec, by=who, why="the member kept the mode")
        return True
    if ref.startswith(CAL_REF):
        last = _meta(b).get(CAL_META) if isinstance(_meta(b).get(CAL_META), dict) else {}
        if last.get("task") != task.get("id"):
            return True
        if a == OPTION_RELABEL.lower() or "relabel" in a:
            db.merge_meta(b["id"], **{CAL_META: {**last, "status": "relabel", "answered_at": time.time()}})
            c, busy = _file_change(b, f"Relabel with the share our own trades measured ({last.get('realised'):.1%} "
                                      f"of the venue's reconstructed units, against {last.get('assumed'):.1%} "
                                      f"assumed): skills/competition.md, “Own trades”.", who)
            db.notify(b["id"], "info", f"“{b['name']}”: " + (f"business change #{c['seq']} relabels with the "
                                                               "measured share." if c else
                                                               "the relabel starts once the change on its way ended."))
        else:
            db.merge_meta(b["id"], **{CAL_META: {**last, "status": "keep", "answered_at": time.time()}})
        return True
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def block_view(b: dict) -> dict:
    cur = current(b)
    r = cur.get("recommendation") or {}
    a = cur.get("assessment") or {}
    rec_line = None
    if r.get("mode"):
        rec_line = (WORDS_UI["rec_same"].format(why=r.get("why")) if r["mode"] == cur["mode"] else
                    WORDS_UI["rec"].format(mode=cm.MODE_WORDS[r["mode"]], why=r.get("why")))
    wins = None
    try:
        from . import competition_check
        wins = competition_check.wins_view(b)
    except Exception:
        wins = None
    return {"mode": cur["mode"], "mode_by": cur["mode_by"], "mode_label": cm.MODE_WORDS[cur["mode"]],
            "note": WORDS_UI["default_note"] if cur["mode_by"] == "default" else
            WORDS_UI["member_note"].format(who=cur.get("mode_who") or cur["mode_by"]),
            "recommendation": r or None, "recommendation_line": rec_line,
            "assessment": a or None,
            "assessment_line": WORDS_UI["assessment"].format(
                cls=WORDS_UI["class_words"].get(a.get("class"), a.get("class")), summary=a.get("summary") or "")
            if a else None,
            "missing": cur["missing"], "complete": cur["complete"],
            "missing_line": WORDS_UI["missing"].format(what=", ".join(cur["missing"])) if cur["missing"] else None,
            "fingerprint": cur["fingerprint"], "warnings": warnings(b, cur), "wins": wins,
            "detection_end": cur["detection_end"]}


def registry_view() -> dict:
    return {"modes": [{"id": m, "label": cm.MODE_WORDS[m], "how": cm.MODE_HOW[m]} for m in cm.MODES],
            "default": cm.DEFAULT_MODE, "words": BLOCK_WORDS}


def clean_choice(raw: Any) -> dict | None:
    return {"mode": raw["mode"]} if isinstance(raw, dict) and raw.get("mode") in cm.MODES else None


def choice_changes(b: dict, mode: str, cur: dict | None = None) -> bool:
    """Committing `mode` changes the business: another mode than the one in force, or the member's own choice of the mode nobody chose yet (recorded as theirs — nothing is rebuilt)."""
    cur = cur or current(b)
    return mode != cur["mode"] or cur["mode_by"] == "default"


def commit_words(b: dict, mode: str, cur: dict | None = None) -> str:
    cur = cur or current(b)
    name = cm.MODE_WORDS[mode]
    if mode == cur["mode"]:
        return COMMIT_WORDS["keep"].format(mode=name)
    if has_reconstructed(b) and b.get("stage") in PASS_STAGES:
        return COMMIT_WORDS["rebuild"].format(mode=name)
    return COMMIT_WORDS["plain"].format(mode=name)


def view(b: dict) -> dict:
    return {"title": WORDS_UI["title"], "lead": WORDS_UI["lead"], "label": WORDS_UI["mode_label"],
            **block_view(b),
            "modes": [{"id": m, "label": cm.MODE_WORDS[m], "how": cm.MODE_HOW[m]} for m in cm.MODES],
            "detection_ends": [{"id": e, "label": DETECTION_WORDS[e]} for e in DETECTION_ENDS],
            "later": WORDS_UI["later_groups"],
            "words": {"save": WORDS_UI["save"], "saved": WORDS_UI["saved"]},
            "put": {"path": f"/api/businesses/{b['id']}/competition", "body": {"mode": "<mode>"}}}


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/competition")
def get_competition(bid: str):
    return view(_biz(bid))


WHATIF_UI = {
    "title": "What the history says under each rule",
    "lead": ("The same reconstructed history under each way of dealing with competition. A rule relabels the rows — "
             "it never leaves rows out — so the labelled share is the same in every column."),
    "rows": {"share": "Share of the venue's sales we win", "items": "Items sold at their smallest lot",
             "rows_sold": "Rows sold", "rows_profitable": "Rows profitable"},
    "labelled": "Labelled share of the history: {share}",
    "measured": "Own trades measured {share} ({lots} lots)",
    "current": "in force",
    "detection": "Detection end",
    "detection_lead": ("Which end of the robot's stated units-per-event range the labels use. Changing it rebuilds the "
                       "outcomes; the robot relabels, the app checks."),
    "none": ("No what-if yet: the robot's evidence has no per-mode columns (units_dump, units_equalize, "
             "units_preserve) — they come with the competition pass."),
    "save": "Use it",
}


def whatif_view(b: dict) -> dict:
    cur = current(b)
    try:
        from . import competition_check
        w = competition_check.whatif(b)
        wins = competition_check.wins_view(b)
    except Exception:
        w, wins = None, None
    return {"title": WHATIF_UI["title"], "lead": WHATIF_UI["lead"], "whatif": w, "wins": wins,
            "mode": cur["mode"], "detection_end": cur["detection_end"],
            "detection_ends": [{"id": e, "label": DETECTION_WORDS[e]} for e in DETECTION_ENDS],
            "words": WHATIF_UI, "put": {"path": f"/api/businesses/{b['id']}/competition",
                                        "body": {"detection_end": "<end>"}}}


@router.get("/api/businesses/{bid}/competition/whatif")
def get_whatif(bid: str):
    return whatif_view(_biz(bid))


@router.put("/api/businesses/{bid}/competition")
def put_competition(bid: str, body: Any = Body(default=None), request: Request = None):
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b, WORDS["archived"])
    who = caller.label(request)
    try:
        if isinstance(body, dict) and "detection_end" in body and "mode" not in body:
            out = member_set_detection(b, body.get("detection_end"), who)
        else:
            out = member_set_mode(b, (body or {}).get("mode") if isinstance(body, dict) else None, who)
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    return {"status": out["status"], "said": out["said"],
            "change": (out.get("change") or {}).get("seq"), "view": view(db.business(bid) or b)}



def _cmd_show(ctx, body):
    from .agent_api import _b
    return robot_view(_b(ctx))


def _cmd_check(ctx, body):
    from .agent_api import Bad, _b
    b = _b(ctx)
    try:
        return robot_check(b, (body or {}).get("section"))
    except Invalid as e:
        raise Bad(e.errors) from None


def _cmd_set(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["run"])
    body = body or {}
    try:
        out = robot_set(b, body.get("section"), why=body.get("why"), run_id=ctx.get("run_id"),
                        by=str(ctx.get("who") or "the robot"))
    except Invalid as e:
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"competition section recorded ({out['fingerprint']})")
    return out


COMMANDS = ("instrument_competition", "instrument_competition_check", "instrument_competition_set")
WRITE_COMMANDS = ("instrument_competition_set",)


def register_agent_commands() -> None:
    """`hcb instrument competition [check | set]` (app.py calls it once)."""
    from .agent_api import handler
    for name, fn in zip(COMMANDS, (_cmd_show, _cmd_check, _cmd_set)):
        handler(name)(fn)



def tick(b: dict) -> None:
    try:
        if str(db.get_setting(PASS_SETTING, "off") or "off").strip().lower() != "on":
            return
        if b.get("archived") or b.get("stage") not in PASS_STAGES:
            return
        if enforced(b) or not has_reconstructed(b):
            return
        last = _meta(b).get(PASS_META)
        if isinstance(last, dict) and last.get("change"):
            return
        c, busy = _file_change(b, WORDS["pass_summary"].format(mode=cm.MODE_WORDS[mode_of(b)]), "the app")
        if c:
            db.merge_meta(b["id"], **{PASS_META: {"at": time.time(), "change": c.get("seq"), "status": "filed"}})
            events.emit("supervisor", f"the competition pass: business change #{c.get('seq')} (skills/competition.md)",
                        business_id=b["id"])
    except Exception as e:
        events.emit("error", f"the competition pass could not be filed: {type(e).__name__}: {e}",
                    business_id=b.get("id"))


def calibration(b: dict, *, ask: bool = True) -> dict | None:
    try:
        from . import competition_check
        got = competition_check.own_share(b)
        if not got or int(got.get("lots") or 0) < int(cm.CALIBRATION["own_lots_min"]):
            return got
        lo, hi = got.get("low"), got.get("high")
        r = got.get("realised")
        got["outside"] = bool(r is not None and ((lo is not None and r < lo) or (hi is not None and r > hi)))
        last = _meta(b).get(CAL_META) if isinstance(_meta(b).get(CAL_META), dict) else {}
        rec = {**got, "at": time.time()}
        if ask and got["outside"] and not last.get("task"):
            from . import orchestrator
            body = (f"Your own {got['lots']} settled lots won {r:.1%} of the venue's reconstructed sales in their "
                    f"windows; the outcomes assume {got['assumed']:.1%} (the robot's range "
                    f"{(lo or 0):.1%}–{(hi or 0):.1%}). “{OPTION_RELABEL}” — the outcomes are rebuilt with the share "
                    f"your trades measured. “{OPTION_KEEP_SHARE}” — nothing changes. Nothing waits for your answer.")
            rec["task"] = orchestrator.ask(b["id"], "Your trades won a different share of the market's sales than "
                                                    "the outcomes assume", body, [OPTION_RELABEL, OPTION_KEEP_SHARE],
                                           [{"label": "Risk", "url": f"#/b/{b['id']}/risk"}], category=CATEGORY,
                                           ref=f"{CAL_REF}{int(time.time())}")
            rec["status"] = "open"
        elif last.get("task"):
            rec.update({k: last[k] for k in ("task", "status") if k in last})
        db.merge_meta(b["id"], **{CAL_META: rec})
        return got
    except Exception:
        return None
