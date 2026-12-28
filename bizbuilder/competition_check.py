from __future__ import annotations

import json
import logging
import os
import pathlib
import threading
import time
from typing import Any

from . import competition_math as cm

_log = logging.getLogger(__name__)

CHECK_NAME = "Same competition rule on the reconstructed sales"
CODES = ("labels.competition_rule", "labels.competition_numbers", "menus.past_sales_features")
RULE, NUMBERS, PAST = CODES
META_NAME = "label_scores.meta.json"
DECL_FIELDS = ("signal_model", "competition", "wins", "past_features", "past_features_na")
SIGNAL_STEPS = ("detection", "units_per_event")
DETECTIONS = ("venue_counted", "rank_series", "stock_steps", "reviews", "listings", "other")
SENTENCE_MIN, SENTENCE_MAX = 20, 300
NA_MIN, NA_MAX = 20, 300
PAST_MAX = 40
PAST_SAMPLE = 400
CACHE_MAX = 64
_cache: dict[tuple, dict] = {}
_cache_lock = threading.Lock()

WORDS = {
    "missing": ("methods[{i}] (“{mid}”, family {fam}): declare {what} — skills/outcome-paths.md, “From a signal to our "
                "sales”, and skills/competition.md"),
    "signal": ("methods[{i}].signal_model: {{detection: venue_counted | rank_series | stock_steps | reviews | "
               "listings | other, detection_how (20–600 characters: the threshold and how it was chosen), "
               "units_per_event: "
               "{{value, low, high, source: measured | practitioner | assumed, how}}, errs (which way it errs)}}"),
    "competition": ("methods[{i}].competition: {{mode (the instrument's), fingerprint (its rule id), allocation, "
                    "competitors (the rule), period, table (research/competition.parquet)}}"),
    "mode": ("methods[{i}].competition.mode is {got}, the instrument's mode is {want} ({words}): rebuild the outcomes "
             "under the instrument's mode"),
    "fingerprint": ("methods[{i}].competition.fingerprint is {got}, the instrument's competition rule id is {want}: "
                    "the outcomes were built for another competition rule — rebuild them with "
                    "data/competition.config.json "
                    "as it is now"),
    "wins": ("methods[{i}].wins: {{market_units, our_units, share (our_units ÷ market_units), competitors_median, "
             "sentence (20–300 characters: “We win 18% of the venue's reconstructed sales: Equalizing, 7 competitors "
             "in the median.”)}}"),
    "wins_sum": ("methods[{i}].wins.{what} is {got:,.2f}; the app sums {want:,.2f} from the evidence rows of “{mid}” "
                 "(data/label_scores: `hcb recon score` after every rebuild) — state the sums of the evidence"),
    "wins_share": "methods[{i}].wins.share is {got:.4f}; our_units ÷ market_units is {want:.4f}",
    "past": ("methods[{i}].past_features: a list of {{column, quantity: market_units | units_ours | competitors, "
             "window (> 0, the menus' T unit), shift (≥ 0)}} — the estimated sales of each menu row's item BEFORE its "
             "decision, as P34 features"),
    "past_need": ("methods[{i}].past_features must estimate the past sales: the market's units over a trailing window "
                  "(shift 0), the same shifted back (shift > 0) and our units under the mode (shift 0) — or "
                  "`past_features_na` (20–300 characters) when the method's items have no past of their own"),
    "past_col": ("the past-sales feature{s} {cols} declared by the labels report {are} not a column of {table}: add "
                 "{them} to every row (history AND T=0), computed the same way"),
    "past_name": ("past-sales feature `{col}`: the name is an evidence column — name it for what it measures (e.g. "
                  "past_market_units_7)"),
    "past_values": ("{n:,} of {m:,} sampled menu rows have {col} different from the competition table over "
                    "[T − {shift:g} − {window:g}, T − {shift:g}) (e.g. menu {menu}, key {key}: {got} in the menus, "
                    "{want} from the table) — only periods before the decision count, each by its share inside the "
                    "window"),
    "no_scores": ("the score step has no competition numbers yet (data/label_scores.meta.json): score the evidence "
                  "with `hcb recon score` after rebuilding it with the competition columns"),
    "scores_stale": ("the evidence was last scored under another competition rule (rule id {got}; the instrument's is "
                     "{want}): rebuild the evidence for the rule in force and score it again (`hcb recon score`)"),
    "no_table": "the competition table research/competition.parquet (or .csv) is missing — competitors over time",
    "table": "the competition table: {words}",
    "lines": ("{n:,} member item{s} of the grouped lines are not in the competition table (e.g. {item}): competition "
              "is counted per member item (skills/competition.md, “Grouped lines”)"),
    "pass": "the reconstructed sales follow {mode} (rule id {fp}): {sentence}",
    "warn_head": "before the competition pass: ",
    "todo": ("the competition section is not recorded yet (the robot's part: {missing}) — until it is, these are "
             "warnings: {first}"),
    "refuse_hint": "",
}



def meta_path(folder: Any) -> pathlib.Path:
    return pathlib.Path(folder) / "data" / META_NAME


def read_meta(folder: Any) -> dict | None:
    """The score step's competition summary (recon.score_file writes it beside the score table)."""
    try:
        p = meta_path(folder)
        if not p.is_file() or p.stat().st_size > (8 << 20):
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def write_meta(folder: Any, doc: dict) -> None:
    """Atomically (child-safe: recon calls it)."""
    p = meta_path(folder)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(doc, default=str) + "\n", encoding="utf-8")
    tmp.replace(p)


def _section(b: Any) -> dict:
    try:
        from . import competition
        return competition.current(b)
    except Exception:
        return {"mode": cm.DEFAULT_MODE, "mode_by": "default", "complete": False, "missing": [], "fingerprint": "",
                "params": {"preserve_fraction": cm.fraction_of(None)}}


def _report(b: Any) -> dict | None:
    try:
        from . import labels
        r = labels.latest(b["id"] if isinstance(b, dict) else b)
        return (r or {}).get("doc") or None
    except Exception:
        return None


def reconstructing(doc: dict | None) -> list[tuple[int, dict]]:
    """[(index, method)] of the report's methods that reconstruct from a signal and have rows."""
    out = []
    for i, m in enumerate((doc or {}).get("methods") or []):
        if isinstance(m, dict) and m.get("family") in cm.RECONSTRUCTING and isinstance(m.get("rows"), int) \
                and m["rows"] > 0:
            out.append((i, m))
    return out


def _num(v: Any) -> float | None:
    return cm._f(v)



def shape_errors(doc: dict) -> list[str]:
    """The method declarations of this module that are MALFORMED (a missing one is a finding of report_checks)."""
    errs: list[str] = []
    for i, m in enumerate((doc or {}).get("methods") or []):
        if not isinstance(m, dict):
            continue
        sm = m.get("signal_model")
        if sm is not None and not _signal_ok(sm):
            errs.append(WORDS["signal"].format(i=i))
        co = m.get("competition")
        if co is not None and not _competition_ok(co):
            errs.append(WORDS["competition"].format(i=i))
        w = m.get("wins")
        if w is not None and not _wins_ok(w):
            errs.append(WORDS["wins"].format(i=i))
        pf = m.get("past_features")
        if pf is not None and _past_list(pf) is None:
            errs.append(WORDS["past"].format(i=i))
        elif pf is not None:
            from . import recon
            for f in _past_list(pf) or []:
                if recon.leak_name(f["column"]) or f["column"] in cm.EVIDENCE_COLS:
                    errs.append(WORDS["past_name"].format(col=f["column"]))
        na = m.get("past_features_na")
        if na is not None and not (isinstance(na, str) and NA_MIN <= len(na.strip()) <= NA_MAX):
            errs.append(WORDS["past_need"].format(i=i))
    return errs


def _signal_ok(sm: Any) -> bool:
    if not isinstance(sm, dict) or set(sm) - {"detection", "detection_how", "units_per_event", "errs", "missed",
                                              "false_events"}:
        return False
    if sm.get("detection") not in DETECTIONS:
        return False
    how = sm.get("detection_how")
    if not (isinstance(how, str) and 20 <= len(how.strip()) <= 600):
        return False
    u = sm.get("units_per_event")
    if not isinstance(u, dict) or set(u) - {"value", "low", "high", "source", "how"}:
        return False
    v, lo, hi = _num(u.get("value")), _num(u.get("low")), _num(u.get("high"))
    if v is None or lo is None or hi is None or not 0 <= lo <= v <= hi:
        return False
    if u.get("source") not in cm.SOURCES or not (isinstance(u.get("how"), str) and 10 <= len(u["how"].strip())
                                                  <= 600):
        return False
    if sm.get("errs") is not None and sm["errs"] not in ("flatters", "hurts", "unclear"):
        return False
    for k in ("missed", "false_events"):
        if sm.get(k) is not None and not (_num(sm[k]) is not None and 0 <= float(sm[k]) <= 1):
            return False
    return True


def _competition_ok(co: Any) -> bool:
    if not isinstance(co, dict) or set(co) - {"mode", "fingerprint", "allocation", "competitors", "period", "table"}:
        return False
    if co.get("mode") not in cm.MODES or not isinstance(co.get("fingerprint"), str):
        return False
    if co.get("allocation") is not None and co["allocation"] not in cm.ALLOCATIONS:
        return False
    if co.get("table") is not None and not (isinstance(co["table"], str) and co["table"].strip().endswith(
            cm.TABLE_SUFFIXES)):
        return False
    return True


def _wins_ok(w: Any) -> bool:
    if not isinstance(w, dict) or set(w) - {"market_units", "our_units", "share", "share_low", "share_high",
                                            "competitors_median", "sentence"}:
        return False
    for k in ("market_units", "our_units"):
        if _num(w.get(k)) is None or float(w[k]) < 0:
            return False
    sh = _num(w.get("share"))
    if sh is None or not 0 <= sh <= 1:
        return False
    for k in ("share_low", "share_high", "competitors_median"):
        if w.get(k) is not None and (_num(w[k]) is None or float(w[k]) < 0):
            return False
    s = w.get("sentence")
    return isinstance(s, str) and SENTENCE_MIN <= len(s.strip()) <= SENTENCE_MAX


def _past_list(pf: Any) -> list[dict] | None:
    if not isinstance(pf, list) or len(pf) > PAST_MAX:
        return None
    out = []
    for f in pf:
        if not isinstance(f, dict) or set(f) - {"column", "quantity", "window", "shift", "mode"}:
            return None
        col = f.get("column")
        if not (isinstance(col, str) and 1 <= len(col.strip()) <= 80):
            return None
        if f.get("quantity") not in cm.QUANTITIES:
            return None
        w, s = _num(f.get("window")), _num(f.get("shift", 0))
        if w is None or w <= 0 or s is None or s < 0:
            return None
        if f.get("mode") is not None and f["mode"] not in cm.MODES:
            return None
        out.append({"column": col.strip(), "quantity": f["quantity"], "window": w, "shift": s,
                    "mode": f.get("mode")})
    return out


def _past_enough(pf: list[dict], mode: str | None = None) -> bool:
    """The past-sales features a reconstructing method must give: the market's units over a trailing window (shift 0), the same shifted back (shift > 0), and our units under the mode in force (shift 0)."""
    mk_now = any(f["quantity"] == "market_units" and f["shift"] == 0 for f in pf)
    mk_back = any(f["quantity"] == "market_units" and f["shift"] > 0 for f in pf)
    ours_now = any(f["quantity"] == "units_ours" and f["shift"] == 0 and f.get("mode") in (None, mode) for f in pf)
    return mk_now and mk_back and ours_now



def report_findings(b: dict, doc: dict, *, folder: Any = None) -> list[dict]:
    """Every finding of a report against the instrument's competition section, the score step's numbers and the menus: [{code, words}]."""
    out: list[dict] = []
    try:
        meths = reconstructing(doc)
        if not meths:
            return out
        folder = folder or b.get("folder")
        sec = _section(b)
        meta = read_meta(folder) if folder else None
        summ = (meta or {}).get("summary") if isinstance((meta or {}).get("summary"), dict) else None
        methods = (summ or {}).get("methods") or {}
        for i, m in meths:
            mid, fam = str(m.get("id")), str(m.get("family"))
            st = methods.get(mid) or methods.get("") or {}
            direct = fam == "vanished" and st.get("rows") and st.get("direct") == st["rows"]
            required = () if direct else ("signal_model", "competition", "wins")
            lack = [k for k in required if m.get(k) is None]
            if not direct and m.get("past_features") is None and m.get("past_features_na") is None:
                lack.append("past_features")
            if lack:
                out.append({"code": RULE, "words": WORDS["missing"].format(i=i, mid=mid, fam=fam,
                                                                           what=", ".join(lack))})
            co = m.get("competition") if isinstance(m.get("competition"), dict) else None
            if co:
                if co.get("mode") in cm.MODES and co["mode"] != sec["mode"]:
                    out.append({"code": RULE, "words": WORDS["mode"].format(i=i, got=co["mode"], want=sec["mode"],
                                                                            words=cm.MODE_WORDS[sec["mode"]])})
                if isinstance(co.get("fingerprint"), str) and sec.get("fingerprint") and \
                        co["fingerprint"] != sec["fingerprint"]:
                    out.append({"code": RULE, "words": WORDS["fingerprint"].format(i=i, got=co["fingerprint"],
                                                                                   want=sec["fingerprint"])})
            w = m.get("wins") if isinstance(m.get("wins"), dict) and _wins_ok(m.get("wins")) else None
            if w:
                mu, ou, sh = float(w["market_units"]), float(w["our_units"]), float(w["share"])
                if mu > 0 and not cm.close(sh, ou / mu):
                    out.append({"code": NUMBERS, "words": WORDS["wins_share"].format(i=i, got=sh, want=ou / mu)})
                st = ((summ or {}).get("methods") or {}).get(mid)
                if isinstance(st, dict) and st.get("rows_units"):
                    for what, got, want in (("market_units", mu, st.get("market_units")),
                                            ("our_units", ou, st.get("units_ours"))):
                        if want is not None and not cm.close(got, want):
                            out.append({"code": NUMBERS, "words": WORDS["wins_sum"].format(
                                i=i, what=what, got=got, want=float(want), mid=mid)})
            pf = _past_list(m.get("past_features")) if m.get("past_features") is not None else None
            if pf is not None and not _past_enough(pf, sec.get("mode")) and m.get("past_features_na") is None:
                out.append({"code": PAST, "words": WORDS["past_need"].format(i=i)})
        grouped = _grouped(folder)
        if summ is None:
            out.append({"code": NUMBERS, "words": WORDS["no_scores"]})
        elif (meta or {}).get("fingerprint") and sec.get("fingerprint") and meta["fingerprint"] != sec["fingerprint"]:
            out.append({"code": NUMBERS, "words": WORDS["scores_stale"].format(got=meta["fingerprint"],
                                                                                want=sec["fingerprint"])})
        else:
            for f in cm.findings(summ, (meta or {}).get("sample")):
                if grouped and f.get("code") in ("items_missing", "formula"):
                    continue
                out.append({"code": NUMBERS, "words": f["words"]})
            tb = (meta or {}).get("table") or {}
            for e in tb.get("errors") or []:
                out.append({"code": NUMBERS, "words": WORDS["table"].format(words=e)})
        decl = past_declared(doc)
        if decl and folder:
            out += [{"code": PAST, "words": w} for w in past_columns_missing(folder, decl)]
            if not grouped:
                out += [{"code": PAST, "words": w} for w in past_values_check(b, folder, decl, sec, meta)]
        out += [{"code": NUMBERS, "words": w} for w in lines_coverage(b, folder)]
    except Exception as e:
        _log.warning("competition check: the report findings could not be made (%s)", e)
    return out


def report_checks(b: dict | None, doc: Any, *, folder: Any = None) -> tuple[list[str], list[str]]:
    if not isinstance(doc, dict) or not isinstance(b, dict) or not b.get("id"):
        return [], []
    found = report_findings(b, doc, folder=folder)
    if not found:
        return [], []
    try:
        from . import competition, recon
        hard = competition.enforced(b) and recon.enabled()
    except Exception:
        hard = False
    words = [f["words"] for f in found]
    if hard:
        return words, []
    return [], [WORDS["warn_head"] + w for w in words]


def past_declared(doc: dict | None) -> list[dict]:
    """The past-sales features every reconstructing method declares (one entry per column)."""
    seen: dict[str, dict] = {}
    for _i, m in reconstructing(doc):
        for f in _past_list(m.get("past_features")) or []:
            seen.setdefault(f["column"], f)
    return list(seen.values())


def past_columns_missing(folder: Any, decl: list[dict]) -> list[str]:
    """The declared columns that data/menus or data/current_menu lacks (a finding each table)."""
    out: list[str] = []
    try:
        from . import p34
        for table in ("menus", "current_menu"):
            path = p34.table_path(folder, table)
            if path is None:
                continue
            have = {n for n, _num_ in p34.table_columns(path)}
            lack = [f["column"] for f in decl if f["column"] not in have]
            if lack:
                s = "" if len(lack) == 1 else "s"
                out.append(WORDS["past_col"].format(s=s, cols=", ".join(lack[:8]) + (" …" if len(lack) > 8 else ""),
                                                    are="is" if len(lack) == 1 else "are", table=f"data/{table}",
                                                    them="it" if len(lack) == 1 else "them"))
    except Exception:
        return out
    return out


def past_values_check(b: dict, folder: Any, decl: list[dict], sec: dict | None = None,
                      meta: dict | None = None) -> list[str]:
    try:
        from . import p34, recon
        sec = sec or _section(b)
        meta = meta if meta is not None else read_meta(folder)
        pairs = (meta or {}).get("pairs") or []
        if not pairs:
            return []
        menus = p34.table_path(folder, "menus")
        table = cm.resolve_table(folder, sec.get("table"))
        if menus is None or table is None:
            return []
        key = ("past", str(folder), p34.file_sig(menus), p34.file_sig(table), json.dumps(decl, sort_keys=True,
                                                                                       default=str),
               sec.get("fingerprint"), (meta or {}).get("at"))
        with _cache_lock:
            if key in _cache:
                return list(_cache[key]["out"])
        want = {(str(p[0]), str(p[1])): str(p[2]) for p in pairs[:PAST_SAMPLE] if isinstance(p, (list, tuple))
                and len(p) >= 3}
        cols = ("menu", "key", "T", *[f["column"] for f in decl])
        rows: dict[tuple, dict] = {}
        for df in recon._batches(menus, tuple(dict.fromkeys(cols))):
            if not {"menu", "key", "T"} <= set(df.columns):
                return []
            mt = recon._text_col(df["menu"], recon.menu_text)
            kt = recon._text_col(df["key"], recon.key_text)
            for j, (mm, kk) in enumerate(zip(mt, kt)):
                k = (mm, kk)
                if k in want and k not in rows:
                    rows[k] = {c: df[c].iloc[j] for c in cols if c in df.columns}
            if len(rows) >= len(want):
                break
        if not rows:
            return []
        per, info = cm.read_periods(table, set(want.values()))
        if info.get("error"):
            return []
        out: list[str] = []
        lim = float(cm.CALIBRATION["mismatch_share_max"])
        for f in decl:
            if f["column"] not in next(iter(rows.values())):
                continue
            mode = f.get("mode") or sec.get("mode")
            if f["quantity"] == "units_ours" and mode == "dump":
                continue
            n = bad = 0
            eg = None
            for (mm, kk), r in rows.items():
                t = _num(r.get("T"))
                if t is None:
                    continue
                a = per.get(want[(mm, kk)])
                expect = cm.past_value(a, t, f["window"], f["shift"], f["quantity"], mode,
                                       (sec.get("params") or {}).get("preserve_fraction")) if a is not None else None
                got = _num(r.get(f["column"]))
                n += 1
                if not cm.close(got, expect):
                    bad += 1
                    eg = eg or (mm, kk, got, expect)
            if n and bad / n > lim and eg:
                out.append(WORDS["past_values"].format(n=bad, m=n, col=f["column"], shift=f["shift"],
                                                       window=f["window"], menu=eg[0], key=eg[1],
                                                       got="blank" if eg[2] is None else f"{eg[2]:g}",
                                                       want="blank" if eg[3] is None else f"{eg[3]:g}"))
        with _cache_lock:
            if len(_cache) >= CACHE_MAX:
                _cache.clear()
            _cache[key] = {"out": list(out), "at": time.time()}
        return out
    except Exception as e:
        _log.warning("competition check: the past-sales features could not be recomputed (%s)", e)
        return []


def _grouped(folder: Any) -> bool:
    """The business builds grouped lines (the kit's manifest records the historical menus)."""
    try:
        from . import line_items
        man = line_items.read_manifest(folder) if folder else None
        entry = ((man or {}).get("tables") or {}).get("menus") if isinstance(man, dict) else None
        return isinstance(entry, dict) and bool(entry.get("fingerprint"))
    except Exception:
        return False


def lines_coverage(b: dict, folder: Any) -> list[str]:
    """Grouped lines (the kit's members file of the historical menus): every member item of the sampled lines has rows in the competition table — competition is counted per member item."""
    try:
        from . import line_items, recon
        man = line_items.read_manifest(folder) if folder else None
        entry = ((man or {}).get("tables") or {}).get("menus") if isinstance(man, dict) else None
        if not isinstance(entry, dict) or not entry.get("fingerprint"):
            return []
        path = line_items.members_path(folder, str(entry["fingerprint"]), "menus")
        meta = read_meta(folder) or {}
        want = {(str(p[0]), str(p[1])) for p in (meta.get("pairs") or [])[:PAST_SAMPLE]
                if isinstance(p, (list, tuple)) and len(p) >= 2}
        if path is None or not want:
            return []
        from . import p34
        table = cm.resolve_table(folder, _section(b).get("table"))
        key = ("lines", str(folder), p34.file_sig(path), p34.file_sig(table), meta.get("at"))
        with _cache_lock:
            if key in _cache:
                return list(_cache[key]["out"])
        import pandas as pd
        kit = line_items.kit_module()
        cfg = kit.load(folder)
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            names = list(pq.read_schema(path).names)
        else:
            names = list(pd.read_csv(path, nrows=0).columns)
        col = kit._item_col(pd.DataFrame(columns=names), cfg, "menu")
        if col is None or not {"menu", "key"} <= set(names):
            return []
        if path.suffix == ".parquet":
            import pyarrow.parquet as pq
            parts = (rb.to_pandas() for rb in pq.ParquetFile(path, pre_buffer=False).iter_batches(
                batch_size=cm.BATCH, columns=["menu", "key", col]))
        else:
            parts = pd.read_csv(path, usecols=["menu", "key", col], dtype=str, chunksize=cm.BATCH)
        members: set[str] = set()
        for df in parts:
            mt = recon._text_col(df["menu"], recon.menu_text)
            kt = recon._text_col(df["key"], recon.key_text)
            ids = cm.item_col(df[col])
            for mm, kk, it in zip(mt, kt, ids):
                if (mm, kk) in want and it:
                    members.add(str(it))
        out: list[str] = []
        if members:
            have, info = cm.items_present(table, members)
            lost = sorted(members - have) if not info.get("error") else []
            if lost:
                out = [WORDS["lines"].format(n=len(lost), s="" if len(lost) == 1 else "s", item=lost[0])]
        with _cache_lock:
            if len(_cache) >= CACHE_MAX:
                _cache.clear()
            _cache[key] = {"out": list(out), "at": time.time()}
        return out
    except Exception:
        return []



def check(b: Any, folder: Any, frames: dict | None = None) -> dict | None:
    """The readiness row's result: {state pass | warn | fail, code, detail, fingerprint, mode} — None for a business whose labels report has no reconstructing method (nothing changes for it)."""
    try:
        bid = b if isinstance(b, str) else b.get("id")
        from . import db
        bb = db.business(bid) if bid else None
        if not bb:
            return None
        doc = _report(bb)
        if not reconstructing(doc):
            return None
        sec = _section(bb)
        found = report_findings(bb, doc, folder=folder or bb.get("folder"))
        from . import recon
        hard = bool(sec.get("complete")) and recon.enabled()
        res = {"state": "pass", "code": "", "detail": "", "fingerprint": sec.get("fingerprint"),
               "mode": sec.get("mode"), "enforced": hard}
        if found:
            first = found[0]
            if hard:
                res.update(state="fail", code=first["code"], detail=first["words"]
                           + (f" (+{len(found) - 1} more)" if len(found) > 1 else ""))
            else:
                res.update(state="warn", code=first["code"], detail=WORDS["todo"].format(
                    missing=", ".join(sec.get("missing") or []) or "—", first=first["words"]))
            return res
        wv = wins_view(bb) or {}
        res["detail"] = WORDS["pass"].format(mode=cm.MODE_WORDS.get(sec.get("mode"), sec.get("mode")),
                                             fp=sec.get("fingerprint"), sentence=wv.get("app_sentence") or "")
        return res
    except Exception as e:
        _log.warning("competition check failed (%s)", e)
        return None


def readiness_rows(m: dict) -> list[dict]:
    try:
        c = m.get("competition") if isinstance(m, dict) else None
        if not isinstance(c, dict) or c.get("state") not in ("pass", "warn", "fail"):
            return []
        return [{"check": CHECK_NAME, "state": c["state"], "detail": str(c.get("detail") or "")}]
    except Exception:
        return []


def refusal(m: dict) -> dict | None:
    """The local refusal of a measurement whose check FAILS: {code, detail} in /validate's shape."""
    c = m.get("competition") if isinstance(m, dict) else None
    if not isinstance(c, dict) or c.get("state") != "fail" or c.get("code") not in CODES:
        return None
    return {"code": c["code"], "detail": str(c.get("detail") or "")}


def menu_refusal(b: Any, folder: Any, frames: dict | None = None) -> dict | None:
    """The T=0 menu alone (a reuse): once enforced, the declared past-sales features must be columns of it."""
    try:
        from . import competition, db, recon
        bb = db.business(b if isinstance(b, str) else b.get("id"))
        if not bb or not competition.enforced(bb) or not recon.enabled():
            return None
        decl = past_declared(_report(bb))
        if not decl:
            return None
        from . import p34
        path = p34.table_path(folder, "current_menu") or p34.table_path(folder, "menus")
        if path is None:
            return None
        have = {n for n, _x in p34.table_columns(path)}
        lack = [f["column"] for f in decl if f["column"] not in have]
        if not lack:
            return None
        return {"code": PAST, "detail": WORDS["past_col"].format(
            s="" if len(lack) == 1 else "s", cols=", ".join(lack[:8]), are="is" if len(lack) == 1 else "are",
            table="the T=0 menu", them="it" if len(lack) == 1 else "them")}
    except Exception:
        return None



def wins_view(b: dict) -> dict | None:
    try:
        doc = _report(b)
        meths = reconstructing(doc)
        if not meths:
            return None
        meta = read_meta(b.get("folder")) or {}
        summ = meta.get("summary") or {}
        tot = summ.get("total") or {}
        main = max(meths, key=lambda im: int(im[1].get("rows") or 0))[1]
        w = main.get("wins") if isinstance(main.get("wins"), dict) else {}
        sec = _section(b)
        app_sentence = cm.wins_sentence(tot, summ.get("mode") or sec.get("mode"))
        differs = []
        st = (summ.get("methods") or {}).get(str(main.get("id"))) or {}
        if w and st.get("market_units"):
            if not cm.close(_num(w.get("market_units")), st.get("market_units")) or \
                    not cm.close(_num(w.get("our_units")), st.get("units_ours")):
                differs.append("the robot's numbers differ from the app's sums")
        if not w and not app_sentence:
            return None
        built = summ.get("mode") or sec.get("mode")
        if built != sec.get("mode"):
            differs.append(f"the labels were built under {cm.MODE_SHORT.get(built, built)}; the instrument now "
                           f"says {cm.MODE_SHORT.get(sec.get('mode'), sec.get('mode'))}")
        return {"sentence": (w or {}).get("sentence"), "app_sentence": app_sentence,
                "share": tot.get("share"), "market_units": tot.get("market_units"),
                "units_ours": tot.get("units_ours"), "competitors_median": tot.get("competitors_median"),
                "mode": built, "mode_words": cm.MODE_WORDS.get(built), "mode_now": sec.get("mode"),
                "differs": differs, "at": meta.get("at")}
    except Exception:
        return None


def whatif(b: dict) -> dict | None:
    try:
        meta = read_meta(b.get("folder")) or {}
        summ = meta.get("summary") or {}
        tot = summ.get("total") or {}
        modes = tot.get("modes") or {}
        if not any((modes.get(m) or {}).get("rows") for m in cm.MODES):
            return None
        sec = _section(b)
        cols = []
        for m in cm.MODES:
            ms = modes.get(m) or {}
            cols.append({"id": m, "label": cm.MODE_SHORT[m], "share": ms.get("share"),
                         "rows_sold": ms.get("rows_sold"), "rows": ms.get("rows"),
                         "items_min_lot_sold": ms.get("items_min_lot_sold"), "items": ms.get("items"),
                         "rows_profitable": ms.get("rows_profitable") if ms.get("rows_with_profit") else None,
                         "rows_with_profit": ms.get("rows_with_profit"), "current": m == sec.get("mode")})
        measured = None
        try:
            from . import db
            cal = ((db.business(b["id"]) or b).get("meta") or {}).get("competition_calibration")
            if isinstance(cal, dict) and cal.get("realised") is not None:
                measured = {"share": cal.get("realised"), "lots": cal.get("lots")}
        except Exception:
            measured = None
        return {"modes": cols, "mode": sec.get("mode"), "measured": measured,
                "labelled_share": _labelled_share(b), "at": meta.get("at"),
                "sentence": (wins_view(b) or {}).get("app_sentence")}
    except Exception:
        return None


def _labelled_share(b: dict) -> float | None:
    """The share of the history's rows that carry an outcome (the labels report's counts) — one number, the same in every column of the what-if: a rule relabels rows, it never blanks them."""
    try:
        counts = (_report(b) or {}).get("counts") or {}
        lab = sum(int(counts.get(k) or 0) for k in ("observed", "calculated", "speculated", "ours", "unstated"))
        tot = lab + int(counts.get("none") or 0)
        return round(lab / tot, 4) if tot else None
    except Exception:
        return None



def own_share(b: dict) -> dict | None:
    try:
        from . import outcome_own, p34, recon
        sc_path = recon.scores_path(b.get("folder"))
        if sc_path is None or not reconstructing(_report(b)):
            return None
        ds, _counts = outcome_own.deals(b["id"])
        if not ds:
            return None
        keys = sorted({str(d["key"]) for d in ds})
        got = outcome_own.read(b, keys)
        if got.get("tables"):
            return None
        want = set(keys)
        sc: dict[tuple, tuple] = {}
        for df in recon._batches(sc_path, ("menu", "key", "qty", "market_units", "units_ours")):
            if not {"market_units", "units_ours"} <= set(df.columns):
                return None
            kt = recon._text_col(df["key"], recon.key_text)
            mt = recon._text_col(df["menu"], recon.menu_text)
            for j, k in enumerate(kt):
                if k in want:
                    sc[(mt[j], k, round(float(df["qty"].iloc[j]), 6))] = (_num(df["market_units"].iloc[j]),
                                                                          _num(df["units_ours"].iloc[j]))
        sales = p34.table_path(b["folder"], "sales")
        sold: dict[str, float] = {}
        if sales is not None:
            for df in recon._batches(sales, ("key", "qty", "sale_source")):
                if "sale_source" not in df.columns:
                    break
                ours = df["sale_source"].astype(str).str.strip().str.lower() == "ours"
                d = df[ours]
                for k, q in zip(recon._text_col(d["key"], recon.key_text), d["qty"].tolist()):
                    if k in want and _num(q) is not None:
                        sold[k] = sold.get(k, 0.0) + float(q)
        lots = 0
        s_sold = s_market = s_ours = 0.0
        for d in ds:
            rows = got["menus"].get(d["key"]) or []
            menu, _why = outcome_own.locate(rows, d["hf"], got["order"]) if rows else (None, "")
            if menu is None or d.get("qty") is None:
                continue
            hit = sc.get((str(menu), str(d["key"]), round(float(d["qty"]), 6)))
            if not hit or hit[0] is None or hit[1] is None or hit[0] <= 0 or str(d["key"]) not in sold:
                continue
            lots += 1
            s_market += hit[0]
            s_ours += hit[1]
            s_sold += sold[str(d["key"])]
        if not lots or s_market <= 0:
            return {"lots": lots, "realised": None, "assumed": None, "low": None, "high": None}
        assumed = s_ours / s_market
        lo = hi = None
        doc = _report(b)
        for _i, m in reconstructing(doc):
            w = m.get("wins") if isinstance(m.get("wins"), dict) else {}
            u = ((m.get("signal_model") or {}).get("units_per_event") or {}) if isinstance(m.get("signal_model"),
                                                                                            dict) else {}
            if _num(w.get("share_low")) is not None and _num(w.get("share_high")) is not None:
                lo, hi = float(w["share_low"]), float(w["share_high"])
            elif _num(u.get("value")) and _num(u.get("low")) is not None and _num(u.get("high")) is not None:
                lo, hi = assumed * float(u["low"]) / float(u["value"]), assumed * float(u["high"]) / float(u["value"])
            break
        return {"lots": lots, "realised": round(s_sold / s_market, 6), "assumed": round(assumed, 6),
                "low": None if lo is None else round(lo, 6), "high": None if hi is None else round(hi, 6)}
    except Exception as e:
        _log.warning("competition check: own share not measured (%s)", e)
        return None
