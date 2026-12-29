from __future__ import annotations

import collections
import datetime as dt
import statistics
import time
from typing import Any

from . import db, portfolio, shadow
from . import position_accounting as pa
from . import projections as pj

TITLE = "Prediction accuracy"
WINDOW_D = 30
LIST_MAX = 50
CHUNK = 500
STATUSES = ("final", "interim", "waiting", "unknowable")
PLACED_DONE = ("settled", "closed", "cancelled")

WORDS = {
    "title": TITLE,
    "aria": "Prediction accuracy: how the portfolios that were calculated and tracked performed against P34's "
            "prediction",
    "error": "Prediction accuracy could not be computed ({err}) — the rest of the dashboard is unaffected.",
    "h_none": "No portfolio is tracked yet. Each day (UTC) the app tracks the largest portfolio you did not place and "
              "shows what it would have made; a placed portfolio counts from its positions.",
    "h_waiting": "{n} tracked — no outcome is known yet{eta}{unk}.",
    "h_waiting_eta": " (the first is knowable around {day})",
    "h_waiting_unk": "; {u} cannot be known",
    "h_unknowable": "{n} tracked — {its} outcome cannot be known.",
    "h_uncomparable": "{n} tracked — no outcome to compare with the prediction ({what}).",
    "h_interim": "So far, not final: {verb} {out} against {whose} {pred} — {ratio} of the prediction{tail}.",
    "h_interim_noratio": "So far, not final: {verb} {out} against {whose} {pred}{tail}.",
    "h_interim_nopred": "So far, not final: {verb} {out}{tail}.",
    "h_final": "{k} final: {verb} {out} against {whose} {pred} — {ratio} of the prediction; {hits}.",
    "h_final_noratio": "{hit_of} final: {verb} {out}; {hits}.",
    "hit_words": {"placed": ("made money", "did not make money"),
                  "unplaced": ("would have made money", "would not have made money")},
    "hit_mixed": "{p} placed made money, {u} unplaced would have",
    "hit_one": "it {verb}",
    "hit_all": "all {n} {verb}",
    "hit_none": "none of the {n} {verb}",
    "hit_some": "{h} of {n} {verb}",
    "about": "about {x}",
    "h_no_p34": "No tracked portfolio is P34's prediction yet — the {n} below are listed apart from P34's figures.",
    "h_no_usd": "{n} tracked, none of them in dollars — listed below, left out of the totals.",
    "final_by": " — final by {day}",
    "label_none": "Nothing tracked yet",
    "label_no_p34": "{n} tracked · none of them P34's prediction",
    "label_waiting": "{n} tracked · no outcome yet",
    "label_unknowable": "{n} tracked · outcome cannot be known",
    "label_uncomparable": "{n} tracked · no outcome to compare",
    "label_interim": "{n} tracked · so far {out} against {whose} {pred} (interim)",
    "label_interim_nopred": "{n} tracked · so far {out} (interim)",
    "label_final": "{n} tracked · {ratio} of {whose} prediction ({k} final)",
    "label_final_realized": "{n} tracked · {ratio} of {whose} prediction realized ({k} final)",
    "label_final_noratio": "{n} tracked · {k} final",
    "verb_unplaced": "would have made", "verb_placed": "made", "verb_mixed": "made or would have made",
    "verb_so_far": "shows",
    "whose": "P34's", "whose_practice": "P34's practice fit's", "whose_practices": "P34's practice fits'",
    "t_realization": "Outcome vs predicted",
    "t_realization_realized": "Realized vs predicted",
    "t_realization_sub": "{k} final",
    "t_realization_none": "no final outcome yet",
    "t_realization_interim": "so far {out} against {pred} (interim{tail})",
    "t_realization_tip": "Σ outcome ÷ Σ prediction over the portfolios whose outcome is final, each compared with the "
                         "prediction for the same lines (a line recorded only in part is left out of both). A range "
                         "(a deal that sold out) counts at its midpoint.",
    "t_spark": "{what} by UTC week",
    "t_hit": {"placed": "Made money", "unplaced": "Would have made money", "mixed": "Made money or would have"},
    "t_hit_sub": "{pct} of the final portfolios",
    "t_hit_tip": "Final portfolios whose outcome is above zero, of the final portfolios with an outcome.",
    "t_beat": "Beat the prediction",
    "t_beat_sub": "{pct} · median portfolio {median} of its prediction",
    "t_beat_sub_nomedian": "{pct}",
    "t_beat_tip": "Final portfolios whose outcome reached the prediction for the same lines, and the median of each "
                  "one's outcome ÷ prediction.",
    "t_tracked": "Portfolios tracked",
    "t_tracked_sub_none": "none yet",
    "t_interim_tip": "The portfolios whose outcome is not final yet: what they {verb} so far (the estimator's estimate "
                     "before the outcome is known, or a placed portfolio's positions so far) against the prediction "
                     "for the same lines. It may still change.",
    "none": "—",
    "n_none": "nothing tracked yet",
    "n_no_p34": "no P34 prediction tracked",
    "n_words": {"final": "final", "interim": "interim", "waiting": "waiting", "unknowable": "cannot be known"},
    "n_partly": "partly recorded",
    "apart": "apart: {what}",
    "apart_kind": {"practice": "{n} from a practice fit", "robot": "{n} with the robot's own figure (no P34 fit)",
                   "local": "{n} from the app's local model (not P34)", "p34": "{n} of P34's still without an outcome",
                   "currency": "{n} in {cur}"},
    "status": {"final": "Final", "interim": "Interim", "waiting": "Waiting", "unknowable": "Cannot be known"},
    "status_failed": shadow.W["status"]["failed"] + " — the estimator failed",
    "status_eta_interim": "Interim — final by {day}",
    "status_eta_waiting": "Waiting — knowable around {day}",
    "status_placed": {"final": "Realized", "interim": "Open — so far", "waiting": "Placed — no position reported yet",
                      "unknowable": "Closed without a result"},
    "status_partly": "Partly recorded — not comparable",
    "outcome_partly": "Partly recorded",
    "practice_suffix": " · practice fit",
    "m_nothing": "nothing tracked yet",
    "row_label": "Portfolio #{tid} · {how} {day}",
    "row_full": " · the full portfolio",
    "how": {"expired": "expired", "discarded": "discarded", "reverted": "not placed", "proposed": "proposed",
            "cart_ready": "cart ready", "cancelled": "cancelled", "placed": "placed"},
    "basis": {"p34": "P34's prediction", "practice": "P34's practice fit", "robot": "the robot's figure (no P34 fit)",
              "local": "the app's local model (not P34)"},
    "source": {"market_record": "the market's record", "script": "the estimator's estimate", "": "the estimate",
               "realized": "realized", "positions": "its positions so far"},
    "basis_label": "{whose} vs {source}",
    "source_short": {"market_record": "market record", "script": "estimate", "": "estimate",
                     "realized": "realized", "positions": "so far"},
    "flags": {
        "practice": ("practice fit", shadow.W["caveat_mock"]),
        "sponsored": ("sponsored pick", shadow.W["caveat_sponsored"]),
        "robot": ("no P34 fit", "The prediction is the robot's own figure, not P34's — listed apart, never in the "
                                "figures above."),
        "local": ("local model", shadow.W["caveat_local"] + " Listed apart, never in the figures above."),
        "range": ("range", "A deal sold out: only a range of what it would have made is known — its midpoint counts "
                           "in the totals."),
        "part": ("{k} of {n} lines", "Compared on the lines with a figure ({k} of {n}): the prediction for those "
                                     "lines only."),
        "placed": ("placed", "Placed — its outcome is the market's result, not an estimate."),
        "currency": ("{cur}", "In {cur}, not dollars — left out of the totals."),
    },
    "pred_who": {"p34": "P34", "practice": "P34's practice fit", "robot": "The robot (no P34 fit)",
                 "local": "The app's local model (not P34)"},
    "tip_pred_all": "{who} predicted {all} for the whole portfolio",
    "tip_pred_part": "{pred} for the {lines} with a figure",
    "tip_outcome": "{verb} {out}",
    "tip_outcome_so_far": "{verb} {out} so far",
    "pred_whole": "{x} (all lines)",
    "tip_ratio": "{ratio} of the prediction",
    "tip_cov": "{final} final · {interim} interim · {waiting} waiting · {u} cannot be known",
    "tip_cov_part": " · {p} partly recorded (left out of both)",
    "tip_capital": "capital {cap}",
    "tip_waiting": "no outcome yet",
    "tip_unknowable": "its outcome cannot be known",
    "tip_partly": "its outcome was recorded only in part — not comparable with the prediction",
    "m_tip_books": "{market}: {books}.",
    "m_tip_final": "{k} final: {verb} {out} against {pred} predicted for the same lines — {ratio}; {hits}, {beat} beat "
                   "the prediction{median}.",
    "m_tip_median": ", median {median}",
    "m_tip_interim": "So far (interim): {verb} {out} against {pred}{tail}.",
    "m_tip_calc": "{calc} calculated in 30 days, {k} tracked.",
    "m_tip_practice": "No real P34 fit has an outcome here yet: these are P34's practice (mock) fits' — compare with "
                      "care.",
    "coverage": "{k} of {n} portfolios calculated in 30 days are tracked{placed} (the daily pick takes the largest by "
                "predicted profit).",
    "coverage_placed": " or placed",
    "coverage_none": "No portfolio was calculated in the last 30 days.",
    "note_estimates": "An unplaced portfolio's outcome is an estimate — the market's own record or the estimator's — "
                      "never a realized result; each is compared with the prediction for the same lines.",
    "note_range": "1 final outcome is a range (a deal sold out): its midpoint counts in the totals and the rates, "
                  "marked “(range)”.",
    "note_ranges": "{n} final outcomes are ranges (deals sold out): their midpoints count in the totals and the "
                   "rates, marked “(range)”.",
    "note_open": "1 final outcome is open-ended (only a floor or a ceiling is known) and left out of the totals and "
                 "the rates.",
    "note_opens": "{n} final outcomes are open-ended (only a floor or a ceiling is known) and left out of the totals "
                  "and the rates.",
    "note_sponsored": "1 counted portfolio is a sponsored pick: " + shadow.W["caveat_sponsored"],
    "note_sponsoreds": "{n} counted portfolios are sponsored picks: " + shadow.W["caveat_sponsored"],
    "note_practice": "No real P34 fit has an outcome yet: the figures are P34's practice (mock) fits' — compare with "
                     "care.",
    "note_apart": "Listed apart, not in these figures: {what}.",
    "note_apart_fig": "{what} — {verb} {out} against {pred}",
    "note_currency": "Left out of the totals (not in dollars): {names}.",
    "note_no_pred": "1 outcome is on lines P34 predicted nothing for (a prediction of $0 or less) — listed, not in "
                    "the ratios.",
    "note_no_preds": "{n} outcomes are on lines P34 predicted nothing for (a prediction of $0 or less) — listed, not "
                     "in the ratios.",
    "trend": "{what} by UTC week (final outcomes): {pct} in the week of {day}.",
    "trend_none": "The weekly trend appears once two UTC weeks have a final outcome.",
    "trend_one": "The weekly trend appears once a second UTC week has a final outcome.",
    "columns": {
        "markets": {"market": "Business", "n": "Portfolios", "predicted": "Predicted", "outcome": "Outcome",
                    "ratio": "Outcome ÷ predicted", "status": "Status"},
        "portfolios": {"portfolio": "Portfolio", "market": "Business", "capital": "Capital", "predicted": "Predicted",
                       "outcome": "Outcome", "ratio": "Ratio", "status": "Status",
                       "basis": "Compared with"},
    },
    "markets_label": "Per market",
    "more": "More — {what}",
    "more_parts": {"tiles": "other figures", "markets": "per market", "trend": "the weekly trend",
                   "portfolios": "every portfolio"},
    "portfolios_label": "Per portfolio — {n}, newest first",
    "portfolios_label_more": "Per portfolio — the newest {k} of {n}",
    "screen": "{market}: {n} · {outcome} against {predicted} · {ratio} · {status}",
    "screen_short": "{market}: {n}",
}



def _num(v: Any) -> float | None:
    return pj._num(v)


def _pct(v: Any) -> str:
    s = pj.pct(v)
    return "−" + s[1:] if s.startswith("-") else s


def _money(v: Any, cur: str = "", *, signed: bool = False) -> str:
    s = pj.money_short(v, signed=signed, bare_zero=True)
    return s if not cur or s == "—" else f"{s.replace('$', '')} {cur}"


def _gain(v: Any, cur: str = "") -> str:
    return _money(v, cur, signed=True)


def _range(lo: Any, mid: Any, hi: Any, cur: str = "") -> str:
    if lo is None:
        return f"up to {_gain(hi if hi is not None else mid, cur)}"
    if hi is None:
        return f"at least {_gain(lo, cur)}"
    a, b = _gain(lo, cur), _gain(hi, cur)
    return WORDS["about"].format(x=_gain(mid if mid is not None else (float(lo) + float(hi)) / 2, cur)) if a == b \
        else f"{a} … {b}"


def _pct_range(lo: float, mid: float, hi: float) -> str:
    a, b = _pct(lo), _pct(hi)
    return WORDS["about"].format(x=_pct(mid)) if a == b else f"{a} … {b}"


def _part(h: int, n: int) -> str:
    return f"{n}" if h == n else f"{h} of {n}"


def _hit_words(f: dict) -> str:
    p, u, hp, hu = f["placed"], f["unplaced"], f["hit_placed"], f["hit_unplaced"]
    if p and u:
        return WORDS["hit_mixed"].format(p=_part(hp, p), u=_part(hu, u))
    n, h = (p, hp) if p else (u, hu)
    pos, neg = WORDS["hit_words"]["placed" if p else "unplaced"]
    if n == 1:
        return WORDS["hit_one"].format(verb=pos if h else neg)
    if h == n:
        return WORDS["hit_all"].format(n=n, verb=pos)
    if h == 0:
        return WORDS["hit_none"].format(n=n, verb=pos)
    return WORDS["hit_some"].format(h=h, n=n, verb=pos)


def _currency(b: dict) -> str:
    """'' for a dollar business (projections._usd), else its own currency as the member wrote it."""
    if pj._usd(b):
        return ""
    return str((b.get("params") or {}).get("currency") or "").strip()[:12]


def _names(g: dict, calc: dict[str, dict]) -> list[str]:
    return [calc[x]["name"] for x in dict.fromkeys(g["business_ids"]) if x in calc and calc[x]["name"]]


def _and(xs: list[str]) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1] if xs else ""


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _day(ts: Any) -> str:
    return pj._day_words(_num(ts)) if _num(ts) else ""


def _week(ts: float) -> float:
    d = dt.datetime.fromtimestamp(float(ts), dt.timezone.utc).date()
    monday = d - dt.timedelta(days=d.weekday())
    return dt.datetime(monday.year, monday.month, monday.day, tzinfo=dt.timezone.utc).timestamp()


def _chunks(ids: list) -> list[list]:
    return [ids[i:i + CHUNK] for i in range(0, len(ids), CHUNK)]


def _in(sql: str, ids: list, extra: tuple = ()) -> list[dict]:
    out: list[dict] = []
    for part in _chunks(sorted(set(ids), key=str)):
        out += db.q(sql.format(marks=",".join("?" * len(part))), (*part, *extra))
    return out


def _live(bs: list[dict]) -> list[dict]:
    """The businesses the panel shows: not archived, not demo (meta.demo) — each once."""
    seen: set[str] = set()
    out = []
    for b in bs:
        if b["id"] in seen or b.get("status") == "archived" or (b.get("meta") or {}).get("demo"):
            continue
        seen.add(b["id"])
        out.append(b)
    return out


def _fig(r: dict) -> bool:
    return any(r[k] is not None for k in ("value", "low", "high"))


def _mid(r: dict) -> float | None:
    """The outcome a row adds to an aggregate: its value, else the midpoint of its low..high (a range); None for an open range or no figure."""
    if r["value"] is not None:
        return float(r["value"])
    if r["low"] is not None and r["high"] is not None:
        return (float(r["low"]) + float(r["high"])) / 2
    return None


def _is_range(r: dict) -> bool:
    return r["value"] is None and r["low"] is not None and r["high"] is not None


def _side(r: dict, k: str) -> float | None:
    """A row's low or high in a sum of several: its value when it has one (a band beside a value is the estimator's doubt, not a range: _is_range), else that end of its range."""
    v = r["value"] if r["value"] is not None else r[k]
    return float(v) if v is not None else None


def _ratio(r: dict) -> tuple[float | None, list[float] | None]:
    p, m = r["predicted"], _mid(r)
    if p is None or p <= 0 or m is None:
        return None, None
    return m / p, ([float(r["low"]) / p, float(r["high"]) / p] if _is_range(r) else None)


def _kind(r: dict) -> str:
    return "practice" if r["by"] == "p34" and r["practice"] else r["by"]


def _partly(r: dict) -> bool:
    return r["status"] == "unknowable" and not r["placed"] and int((r["cov"] or {}).get("partly_recorded") or 0) > 0


def _predicted(r: dict) -> bool:
    """A prediction a ratio can be taken against (> 0)."""
    return r["predicted"] is not None and r["predicted"] > 0



def _mock_fits(fit_ids: list) -> dict[str, dict]:
    ids = [f for f in fit_ids if f]
    if not ids:
        return {}
    return {r["id"]: {"engine": r["engine"] or "", "practice": r["engine"] == shadow.MOCK_ENGINE
                      or r["pmock"] in (1, True, "true")}
            for r in _in("SELECT id, engine, CASE WHEN json_valid(params) THEN json_extract(params, '$.mock') END pmock "
                         "FROM fits WHERE id IN ({marks})", ids)}


def _open_pnl(pos: list[dict]) -> float | None:
    """What the positions without a realized result show so far (pnl_so_far): one market position once per market account; manual reports of a monitored line are substitutes, not extra positions."""
    got = [float(p["pnl_so_far"]) for p in pa.dedupe(pos)
           if p.get("realized_pnl") is None and p.get("pnl_so_far") is not None]
    return float(sum(got)) if got else None


def _batch_row(t: dict, b: dict, pos: list[dict], fits: dict) -> dict:
    t = portfolio._parse(t)
    f = fits.get(t.get("fit_id") or "") or {}
    by = "robot" if not t.get("fit_id") else "local" if f.get("engine") == shadow.LOCAL_ENGINE else "p34"
    practice = by == "p34" and bool(f.get("practice"))
    done = t["status"] in PLACED_DONE
    value = None
    if done:
        value = _num(t.get("realized_pnl"))
        if value is None and not t.get("_accounting_reconciled"):
            value = portfolio._realized(pos)
        status = "final" if value is not None else "unknowable"
        source = "realized"
    else:
        real, open_ = portfolio._realized(pos), _open_pnl(pos)
        if real is not None or open_ is not None:
            value = (real or 0.0) + (open_ or 0.0)
        status = "interim" if value is not None else "waiting"
        source = "positions"
    keys = [str(ln.get("key") or "") for ln in portfolio.placement_lines(t)]
    end = _num(t.get("closed_at")) or _num(t.get("settled_at")) or (_num(t.get("updated_at")) if done else None)
    committed = _num(t.get("committed_at")) or _num(t.get("created_at"))
    return {"tid": int(t["id"]), "bid": b["id"], "name": b["name"], "market_id": b["market_id"], "variant": "main",
            "placed": True, "how": "placed", "how_at": committed, "status": status, "raw": t["status"],
            "predicted": _num(t.get("expected_profit")), "predicted_all": _num(t.get("expected_profit")),
            "value": value, "low": None, "high": None, "capital": _num(t.get("capital")), "by": by,
            "practice": practice,
            "sponsored": by == "p34" and not practice and bool(keys) and all(shadow.T5_KEY.match(k) for k in keys),
            "cur": _currency(b), "end": end or committed, "at": committed, "knowable_at": None, "cov": None,
            "source": source, "created_at": _num(t.get("created_at"))}


def _track_row(s: dict, b: dict, t: dict | None, extra: dict, fits: dict) -> dict:
    f = fits.get((t or {}).get("fit_id") or "") or {}
    by = s["predicted_by"] or "p34"
    practice = by == "p34" and (bool(s.get("practice_fit")) or bool(f.get("practice")))
    fig, final = bool(s["figure"]), bool(s["final"])
    status = ("final" if fig else "unknowable") if final else ("interim" if fig else "waiting")
    how = "proposed"
    if t:
        how = "discarded" if t["status"] == "cancelled" and not t.get("committed_at") else t["status"]
    return {"tid": int(s["portfolio"]), "bid": b["id"], "name": b["name"], "market_id": b["market_id"],
            "variant": s["variant"], "placed": False, "how": how, "how_at": s["ended_at"] or (t or {}).get("created_at"),
            "status": status, "raw": s["status"], "predicted": _num(s["predicted"]),
            "predicted_all": _num(s["predicted_portfolio"]), "value": _num(s["value"]), "low": _num(s["low"]),
            "high": _num(s["high"]), "capital": _num(s["capital"]), "by": by, "practice": practice,
            "sponsored": by == "p34" and not practice and bool(extra.get("sp")),
            "cur": _currency(b), "end": _num(s["ended_at"]) or _num((t or {}).get("created_at")),
            "at": _num(s["ended_at"]) or _num((t or {}).get("created_at")), "knowable_at": _num(s["knowable_at"]),
            "cov": s["coverage"], "source": extra.get("engine") or "", "created_at": _num((t or {}).get("created_at"))}


def rows(bs: list[dict]) -> list[dict]:
    """Every portfolio followed, one row each (the module's docstring), newest portfolio first — internal rows with raw numbers; `view` turns them into words."""
    bs = _live(bs)
    if not bs:
        return []
    by_id = {b["id"]: b for b in bs}
    ids = list(by_id)
    placed = _in("SELECT * FROM trades WHERE business_id IN ({marks}) AND (status IN ('committed','open',"
                 "'cancel_requested','settled','closed') OR (status='cancelled' AND committed_at IS NOT NULL))", ids)
    canonical = pa.snapshot()
    duplicates = pa.duplicate_trade_ids(canonical)
    placed_ids = {int(t["id"]) for t in placed}
    placed = [t for t in placed if t["id"] not in duplicates]
    reconciled = pa.settled_results([t for t in placed if t["status"] in PLACED_DONE], canonical)
    for t in placed:
        if t["id"] in reconciled:
            t["realized_pnl"] = reconciled[t["id"]]
            t["_accounting_reconciled"] = True
    tracks: list[tuple[dict, dict, dict]] = []
    for b in bs:
        so = shadow.so_far(b["id"])
        if not so:
            continue
        extra = {(r["trade_id"], r["variant"]): r for r in db.q(
            "SELECT trade_id, variant, engine, CASE WHEN json_valid(detail) THEN json_extract(detail, '$.sponsored') "
            "END sp FROM shadow_tracks WHERE business_id=?", (b["id"],))}
        for s in so:
            if int(s["portfolio"]) in placed_ids:
                continue
            tracks.append((s, b, extra.get((s["portfolio"], s["variant"])) or {}))
    heads = {int(t["id"]): t for t in _in("SELECT id, business_id, status, fit_id, created_at, committed_at FROM trades "
                                          "WHERE id IN ({marks})", [int(s["portfolio"]) for s, _, _ in tracks])}
    for tid, t in list(heads.items()):
        if shadow.trade_placed(t):
            heads.pop(tid)
            tracks = [x for x in tracks if int(x[0]["portfolio"]) != tid]
    fits = _mock_fits([t.get("fit_id") for t in (*heads.values(), *placed)])
    pos: dict[int, list[dict]] = collections.defaultdict(list)
    for p in canonical:
        if p.get("trade_id") in placed_ids:
            pos[int(p["trade_id"])].append(p)
    out = [_track_row(s, b, heads.get(int(s["portfolio"])), x, fits) for s, b, x in tracks]
    out += [_batch_row(t, by_id[t["business_id"]], pos.get(int(t["id"]), []), fits) for t in placed]
    out.sort(key=lambda r: -r["tid"])
    return out



def counted(rs: list[dict]) -> tuple[list[dict], bool]:
    usd = [r for r in rs if not r["cur"]]
    real = [r for r in usd if r["by"] == "p34" and not r["practice"]]
    prac = [r for r in usd if r["by"] == "p34" and r["practice"]]
    if any(_fig(r) for r in real) or not any(_fig(r) for r in prac):
        return real, False
    return prac, True


def aggregate(rs: list[dict]) -> dict:
    """The figures of one set of rows (already the counted ones): n by status, the final rows' sums, rates and median, the interim rows' sums, the open and range counts, the knowable times."""
    n = collections.Counter(r["status"] for r in rs)
    fin = [r for r in rs if r["status"] == "final"]
    usable = [r for r in fin if _mid(r) is not None]
    paired = [r for r in usable if _predicted(r)]
    ratios = [_mid(r) / r["predicted"] for r in paired]
    sp = float(sum(r["predicted"] for r in paired))
    so = float(sum(_mid(r) for r in paired))
    lows, highs = [_side(r, "low") for r in paired], [_side(r, "high") for r in paired]
    figs = [r for r in rs if r["status"] == "interim" and _mid(r) is not None]
    inter = [r for r in figs if _predicted(r)]
    isp = float(sum(r["predicted"] for r in inter))
    iso = float(sum(_mid(r) for r in inter))
    ilows, ihighs = [_side(r, "low") for r in inter], [_side(r, "high") for r in inter]
    ieta = [None if r["placed"] else r["knowable_at"] for r in inter]
    weta = [r["knowable_at"] for r in rs if r["status"] in ("waiting", "interim") and r["knowable_at"]]
    return {
        "n": len(rs), "counts": {k: n[k] for k in STATUSES}, "partly": sum(1 for r in rs if _partly(r)),
        "no_pred": sum(1 for r in usable if not _predicted(r)) +
        sum(1 for r in figs if r["predicted"] is not None and not _predicted(r)),
        "final": {"n": len(paired), "predicted": sp, "outcome": so, "usable": len(usable),
                  "outcome_all": float(sum(_mid(r) for r in usable)),
                  "low": sum(lows) if paired and None not in lows else None,
                  "high": sum(highs) if paired and None not in highs else None,
                  "ratio": so / sp if paired and sp > 0 else None,
                  "ranges": sum(1 for r in paired if _is_range(r)),
                  "hit": sum(1 for r in usable if _mid(r) > 0), "hit_of": len(usable),
                  "beat": sum(1 for r in paired if _mid(r) >= r["predicted"]), "beat_of": len(paired),
                  "median": statistics.median(ratios) if ratios else None,
                  "open": len(fin) - len(usable),
                  "placed": sum(1 for r in usable if r["placed"]), "unplaced": sum(1 for r in usable if not r["placed"]),
                  "hit_placed": sum(1 for r in usable if r["placed"] and _mid(r) > 0),
                  "hit_unplaced": sum(1 for r in usable if not r["placed"] and _mid(r) > 0)},
        "interim": {"n": len(inter), "predicted": isp, "outcome": iso, "usable": len(figs),
                    "outcome_all": float(sum(_mid(r) for r in figs)),
                    "knowable_all": max(r["knowable_at"] or 0 for r in figs) if figs and all(
                        not r["placed"] and r["knowable_at"] for r in figs) else None,
                    "ratio": iso / isp if inter and isp > 0 else None,
                    "low": sum(ilows) if inter and None not in ilows else None,
                    "high": sum(ihighs) if inter and None not in ihighs else None,
                    "ranges": sum(1 for r in inter if _is_range(r)),
                    "knowable_at": max(ieta) if ieta and all(ieta) else None,
                    "placed": sum(1 for r in inter if r["placed"]), "unplaced": sum(1 for r in inter if not r["placed"])},
        "first_at": min(weta) if weta else None,
        "sponsored": sum(1 for r in rs if r["sponsored"]),
    }


def _stage(a: dict) -> str:
    """final (a final outcome to compare), interim (only figures that may change), or waiting."""
    return "final" if a["final"]["usable"] else "interim" if a["interim"]["usable"] else "waiting"


def _verb(placed: int, unplaced: int) -> str:
    return WORDS["verb_mixed"] if placed and unplaced else WORDS["verb_placed"] if placed else WORDS["verb_unplaced"]


def _which(placed: int, unplaced: int) -> str:
    return "mixed" if placed and unplaced else "placed" if placed else "unplaced"


def _realized(f: dict) -> bool:
    return bool(f["placed"]) and not f["unplaced"]


def _whose(practice: bool, n: int = 1) -> str:
    return WORDS["whose"] if not practice else WORDS["whose_practice" if n == 1 else "whose_practices"]


def _fin_out(f: dict) -> str:
    if f["ranges"] and f["low"] is not None and f["high"] is not None:
        return _range(f["low"], f["outcome"], f["high"])
    return _gain(f["outcome"])


def _fin_ratio(f: dict) -> str:
    if f["ratio"] is None:
        return WORDS["none"]
    return _pct(f["ratio"]) + (" (range)" if f["ranges"] else "")


def _eta_tail(ts: Any) -> str:
    return WORDS["final_by"].format(day=_day(ts)) if _num(ts) else ""


def _count_words(counts: dict, partly: int) -> list[str]:
    out = []
    for k in STATUSES:
        n = counts.get(k, 0) - (partly if k == "unknowable" else 0)
        if n:
            out.append(f"{n} {WORDS['n_words'][k]}")
        if k == "unknowable" and partly:
            out.append(f"{partly} {WORDS['n_partly']}")
    return out


def _n_label(a: dict, apart: str = "") -> str:
    if not a["n"]:
        base = WORDS["n_no_p34" if apart else "n_none"]
    else:
        base = f"{pj._plural(a['n'], 'portfolio')}: " + " · ".join(_count_words(a["counts"], a["partly"]))
    return base + (f" · {WORDS['apart'].format(what=apart)}" if apart else "")


def _apart(rs: list[dict], shown: list[dict]) -> tuple[str, list[str]]:
    """What is listed apart from the counted rows: (short words for a count, sentences with their figures)."""
    ids = {id(r) for r in shown}
    left = [r for r in rs if id(r) not in ids]
    if not left:
        return "", []
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for r in left:
        groups[("currency:" + r["cur"]) if r["cur"] else _kind(r)].append(r)
    short, long_ = [], []
    for k in sorted(groups, key=lambda k: ("p34", "practice", "robot", "local").index(k)
                    if not k.startswith("currency:") else 9):
        g = groups[k]
        kind, cur = (k.split(":", 1) + [""])[:2] if k.startswith("currency:") else (k, "")
        words = WORDS["apart_kind"]["currency" if cur else kind].format(n=len(g), cur=cur)
        short.append(words)
        fig = [r for r in g if _mid(r) is not None and r["predicted"] is not None]
        if fig and not cur:
            long_.append(WORDS["note_apart_fig"].format(
                what=words, verb=_verb(sum(r["placed"] for r in fig), sum(not r["placed"] for r in fig)),
                out=_gain(sum(_mid(r) for r in fig)), pred=_gain(sum(r["predicted"] for r in fig))))
        else:
            long_.append(words)
    return ", ".join(short), long_



def _status_label(r: dict) -> str:
    if r["placed"]:
        return WORDS["status_placed"][r["status"]]
    if _partly(r):
        return WORDS["status_partly"]
    if r["status"] == "interim" and r["knowable_at"]:
        return WORDS["status_eta_interim"].format(day=_day(r["knowable_at"]))
    if r["status"] == "waiting" and r["raw"] == "failed":
        return WORDS["status_failed"]
    if r["status"] == "waiting" and r["knowable_at"]:
        return WORDS["status_eta_waiting"].format(day=_day(r["knowable_at"]))
    return WORDS["status"][r["status"]]


def _outcome_label(r: dict) -> str:
    if _partly(r):
        return WORDS["outcome_partly"]
    if r["status"] == "unknowable":
        return WORDS["status"]["unknowable"]
    if not _fig(r):
        return WORDS["none"]
    if r["value"] is not None:
        return _gain(r["value"], r["cur"])
    if r["low"] is not None and r["high"] is not None:
        return _range(r["low"], _mid(r), r["high"], r["cur"])
    return f"at least {_gain(r['low'], r['cur'])}" if r["low"] is not None else \
        f"at most {_gain(r['high'], r['cur'])}"


def _flags(r: dict) -> list[dict]:
    out = []
    F = WORDS["flags"]

    def add(flag: str, **fmt: Any) -> None:
        label, tip = F[flag]
        out.append({"id": flag, "label": label.format(**fmt), "tip": tip.format(**fmt)})
    if r["placed"]:
        add("placed")
    if r["practice"]:
        add("practice")
    if r["by"] in ("robot", "local"):
        add(r["by"])
    if r["sponsored"]:
        add("sponsored")
    if _is_range(r):
        add("range")
    cov = r["cov"] or {}
    known = int(cov.get("final") or 0) + int(cov.get("interim") or 0)
    if cov and _fig(r) and 0 < known < int(cov.get("lines") or 0):
        add("part", k=known, n=int(cov["lines"]))
    if r["cur"]:
        add("currency", cur=r["cur"])
    return out


def _row_view(r: dict, names: tuple[str, str], cal: dict[str, int]) -> dict:
    """One portfolio's row; `names` — (its business's name for the table, its market's full name for the tip)."""
    market, full = names
    ratio, rng = _ratio(r)
    cur = r["cur"]
    whose = WORDS["basis"][_kind(r)]
    src = WORDS["source"].get(r["source"], WORDS["source"][""])
    label = WORDS["row_label"].format(tid=r["tid"], how=WORDS["how"].get(r["how"], r["how"]), day=_day(r["how_at"]))
    if r["variant"] == "full":
        label += WORDS["row_full"]
    if ratio is None:
        ratio_label = WORDS["none"]
    elif rng:
        ratio_label = f"{_pct_range(rng[0], ratio, rng[1])} (range)"
    else:
        ratio_label = _pct(ratio)
    out_label = _outcome_label(r)
    tip = [f"{label} — {r['name']} ({full})."]
    pred_all = WORDS["tip_pred_all"].format(who=WORDS["pred_who"][_kind(r)], all=_gain(r["predicted_all"], cur))
    cov = r["cov"] or {}
    known = int(cov.get("final") or 0) + int(cov.get("interim") or 0)
    if cov and _fig(r) and 0 < known < int(cov.get("lines") or 0) and r["predicted"] is not None:
        pred_all += "; " + WORDS["tip_pred_part"].format(pred=_gain(r["predicted"], cur),
                                                          lines="line" if known == 1 else f"{known} lines")
    tip.append(pred_all + ".")
    if _fig(r):
        words = (WORDS["tip_outcome_so_far"].format(verb=WORDS["verb_so_far"] if r["placed"] else
                                                    WORDS["verb_unplaced"], out=out_label)
                 if r["status"] == "interim" else
                 WORDS["tip_outcome"].format(verb=_verb(r["placed"], not r["placed"]), out=out_label))
        tip.append(_cap(words) + (f" — {WORDS['tip_ratio'].format(ratio=ratio_label)}" if ratio is not None else "")
                   + ".")
    else:
        tip.append(_cap(WORDS["tip_partly"] if _partly(r) else WORDS["tip_unknowable"] if r["status"] == "unknowable"
                        else WORDS["tip_waiting"]) + ".")
    if cov:
        c = WORDS["tip_cov"].format(final=cov.get("final", 0), interim=cov.get("interim", 0),
                                    waiting=cov.get("waiting", 0), u=cov.get("unknowable", 0))
        if cov.get("partly_recorded"):
            c += WORDS["tip_cov_part"].format(p=cov["partly_recorded"])
        tip.append(_cap(c) + ".")
    if r["capital"] is not None:
        tip.append(_cap(WORDS["tip_capital"].format(cap=_money(r["capital"], cur))) + ".")
    flags = _flags(r)
    tip += [f["tip"] for f in flags if f["id"] not in ("part",)]
    if r["predicted"] is not None:
        pred_label = _gain(r["predicted"], cur)
    elif not _fig(r) and r["predicted_all"] is not None:
        pred_label = WORDS["pred_whole"].format(x=_gain(r["predicted_all"], cur))
    else:
        pred_label = WORDS["none"]
    return {"id": r["tid"], "business_id": r["bid"], "business": r["name"],
            "href": f"#/b/{r['bid']}/portfolios" + (f"?p={r['tid']}" if r["tid"] >= cal.get(r["bid"], 0) else ""),
            "market": market, "market_tip": full, "label": label, "placed": r["placed"], "at": r["at"],
            "variant": r["variant"],
            "capital_label": _money(r["capital"], cur) if r["capital"] is not None else WORDS["none"],
            "predicted_label": pred_label,
            "outcome_label": out_label, "ratio_label": ratio_label,
            "ratio": round(ratio, 4) if ratio is not None else None,
            "range": [round(x, 4) for x in rng] if rng else None,
            "predicted": r["predicted"], "outcome": _mid(r),
            "status": r["status"], "status_label": _status_label(r),
            "basis_label": WORDS["source_short"].get(r["source"], WORDS["source_short"][""]),
            "basis_tip": _cap(WORDS["basis_label"].format(whose=whose, source=src)) + ".",
            "flags": flags, "tip": " ".join(tip)}



def _market_view(g: dict, rs: list[dict], calc: dict[str, dict]) -> dict:
    shown, practice = counted(rs)
    a = aggregate(shown)
    f, i = a["final"], a["interim"]
    apart, _ = _apart(rs, shown)
    whose = _whose(practice, len(shown))
    if f["n"]:
        pred, out, ratio_label = _gain(f["predicted"]), _fin_out(f), _fin_ratio(f)
        ratio = f["ratio"]
        low = f["low"] / f["predicted"] if f["ranges"] and f["low"] is not None and f["predicted"] > 0 else None
        high = f["high"] / f["predicted"] if f["ranges"] and f["high"] is not None and f["predicted"] > 0 else None
        status = WORDS["status"]["final"]
    elif f["usable"]:
        pred, out, ratio_label = WORDS["none"], _gain(f["outcome_all"]), WORDS["none"]
        ratio = low = high = None
        status = WORDS["status"]["final"]
    elif i["n"]:
        pred, out, ratio_label = _gain(i["predicted"]), _fin_out(i), _fin_ratio(i)
        ratio = i["ratio"]
        low = i["low"] / i["predicted"] if i["ranges"] and i["low"] is not None and i["predicted"] > 0 else None
        high = i["high"] / i["predicted"] if i["ranges"] and i["high"] is not None and i["predicted"] > 0 else None
        status = WORDS["status_eta_interim"].format(day=_day(i["knowable_at"])) if i["knowable_at"] else \
            WORDS["status"]["interim"]
    else:
        pred = out = ratio_label = WORDS["none"]
        ratio = low = high = None
        status = (WORDS["status_eta_waiting"].format(day=_day(a["first_at"])) if a["first_at"] else
                  WORDS["status"]["waiting"]) if a["counts"]["waiting"] else \
            (WORDS["status_partly"] if a["partly"] == a["counts"]["unknowable"] else WORDS["status"]["unknowable"]) \
            if a["counts"]["unknowable"] else WORDS["n_no_p34"] if rs else WORDS["m_nothing"]
    if practice and a["n"]:
        status += WORDS["practice_suffix"]
    books = ", ".join(f"{k['label']} ({', '.join(calc[x]['name'] for x in k['business_ids'] if x in calc)})"
                      if len(k["business_ids"]) > 1 or k["label"] != calc.get(k["business_ids"][0], {}).get("name")
                      else k["label"] for k in g["books"])
    tip = [WORDS["m_tip_books"].format(market=g["label"], books=books)]
    if f["n"]:
        tip.append(WORDS["m_tip_final"].format(
            k=f["n"], verb=_verb(f["placed"], f["unplaced"]), out=_fin_out(f), pred=_gain(f["predicted"]),
            ratio=_fin_ratio(f), hits=_hit_words(f), beat=f["beat"],
            median=WORDS["m_tip_median"].format(median=_pct(f["median"])) if f["median"] is not None else ""))
    if i["n"]:
        tip.append(WORDS["m_tip_interim"].format(verb=_verb(i["placed"], i["unplaced"]),
                                                 out=_fin_out(i),
                                                 pred=_gain(i["predicted"]), tail=_eta_tail(i["knowable_at"])))
    if practice and a["n"]:
        tip.append(WORDS["m_tip_practice"])
    n_calc = sum(calc[b]["n"] for b in g["business_ids"] if b in calc)
    k_calc = sum(calc[b]["k"] for b in g["business_ids"] if b in calc)
    tip.append(WORDS["m_tip_calc"].format(calc=pj._plural(n_calc, "portfolio"), k=k_calc))
    n_label = _n_label(a, apart)
    names = _names(g, calc)
    label = _and(names) if names else g["label"]
    return {"key": g["market_id"], "label": label, "names": names, "name": g["label"],
            "books": [k["label"] for k in g["books"]], "n_label": n_label, "counts": a["counts"], "n": a["n"],
            "line": WORDS["screen"].format(market=label, n=n_label, outcome=out, predicted=pred, ratio=ratio_label,
                                           status=status) if (pred, out) != (WORDS["none"], WORDS["none"]) else
            WORDS["screen_short"].format(market=label, n=n_label) + (f" · {status}" if status != n_label else ""),
            "predicted_label": pred, "outcome_label": out, "ratio_label": ratio_label,
            "ratio": round(ratio, 4) if ratio is not None else None,
            "low": round(low, 4) if low is not None else None, "high": round(high, 4) if high is not None else None,
            "practice": practice and bool(a["n"]), "status_label": status, "whose": whose, "tip": " ".join(tip)}


def _trend(shown: list[dict], now: float) -> dict:
    """Realization by UTC week of the portfolio's end, over the final rows a ratio is taken for (predicted > 0)."""
    weeks: dict[float, list[float]] = collections.defaultdict(lambda: [0.0, 0.0])
    used = []
    for r in shown:
        m = _mid(r)
        if r["status"] != "final" or m is None or not _predicted(r) or not r["end"]:
            continue
        used.append(r)
        w = weeks[_week(r["end"])]
        w[0] += m
        w[1] += r["predicted"]
    points = [[w, round(v[0] / v[1], 4)] for w, v in sorted(weeks.items()) if v[1] > 0]
    what = WORDS["t_realization_realized" if used and all(r["placed"] for r in used) else "t_realization"]
    if len(points) >= 2:
        return {"available": True, "label": WORDS["trend"].format(what=what, pct=_pct(points[-1][1]),
                                                                   day=_day(points[-1][0])),
                "points": points, "what": what}
    if points:
        return {"available": False, "label": WORDS["trend_one"], "points": points, "what": what}
    return {"available": False, "label": WORDS["trend_none"], "points": [], "what": what}


def _calculated(bs: list[dict], rs: list[dict], now: float) -> dict[str, dict]:
    cut = now - WINDOW_D * pj.DAY
    out = {b["id"]: {"name": b["name"], "n": 0, "k": 0, "tab": 0} for b in bs}
    for r in _in("SELECT business_id, COUNT(*) n FROM trades WHERE business_id IN ({marks}) AND created_at>=? "
                 "GROUP BY business_id", list(out), (cut,)):
        out[r["business_id"]]["n"] = int(r["n"])
    for r in rs:
        if r["created_at"] is not None and r["created_at"] >= cut and r["bid"] in out:
            out[r["bid"]]["k"] += 1
    for bid in {r["bid"] for r in rs}:
        row = db.q1("SELECT id FROM trades WHERE business_id=? ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (bid, shadow.LIST_MAX - 1))
        out[bid]["tab"] = int(row["id"]) if row else 0
    return out


def view(bs: list[dict], now: float | None = None) -> dict:
    now = time.time() if now is None else now
    bs = _live(bs)
    rs = rows(bs)
    calc = _calculated(bs, rs, now)
    groups = pj.market_groups(bs) if bs else []
    placed_in = {b: g for g in groups for b in g["business_ids"]}
    tips: dict[str, str] = {}
    for g in groups:
        many = len(g["books"]) > 1
        for k in g["books"]:
            for bid in k["business_ids"]:
                tips[bid] = f"{g['label']} · {k['label']}" if many else g["label"]
    markets = [_market_view(g, [r for r in rs if r["bid"] in set(g["business_ids"])], calc) for g in groups]
    shown, practice = counted(rs)
    a = aggregate(shown)
    f, i = a["final"], a["interim"]
    whose = _whose(practice, len(shown))
    n_all = len(rs)
    state = "none" if not rs else _stage(a if shown else aggregate(rs))
    eta = WORDS["h_waiting_eta"].format(day=_day(a["first_at"])) if a["first_at"] else ""
    if not rs:
        headline, label = WORDS["h_none"], WORDS["label_none"]
    elif not shown:
        headline = WORDS["h_no_usd" if all(r["cur"] for r in rs) else "h_no_p34"].format(n=n_all)
        label = WORDS["label_no_p34"].format(n=n_all)
    elif f["usable"]:
        ratio = f["n"] and f["ratio"] is not None
        fmt = {"k": f["n"], "verb": _verb(f["placed"], f["unplaced"]),
               "out": _fin_out(f) if ratio else _gain(f["outcome_all"]), "whose": whose,
               "pred": _gain(f["predicted"]), "ratio": _fin_ratio(f), "hit": f["hit"],
               "hit_of": f["hit_of"], "n": n_all, "hits": _hit_words(f)}
        headline = WORDS["h_final" if ratio else "h_final_noratio"].format(**fmt)
        label = WORDS[("label_final_realized" if _realized(f) else "label_final") if ratio else
                      "label_final_noratio"].format(**{**fmt, "k": f["usable"]})
    elif i["n"]:
        fmt = {"verb": _verb(i["placed"], i["unplaced"]), "out": _fin_out(i), "whose": whose,
               "pred": _gain(i["predicted"]), "ratio": _fin_ratio(i) if i["ratio"] is not None else "",
               "tail": _eta_tail(i["knowable_at"]), "n": n_all}
        headline = WORDS["h_interim" if i["ratio"] is not None else "h_interim_noratio"].format(**fmt)
        label = WORDS["label_interim"].format(**fmt)
    elif i["usable"]:
        fig_rows = [r for r in shown if r["status"] == "interim" and _mid(r) is not None]
        fmt = {"verb": _verb(sum(r["placed"] for r in fig_rows), sum(not r["placed"] for r in fig_rows)),
               "out": _gain(i["outcome_all"]), "tail": _eta_tail(i["knowable_all"]), "n": n_all}
        headline, label = WORDS["h_interim_nopred"].format(**fmt), WORDS["label_interim_nopred"].format(**fmt)
    elif a["counts"]["unknowable"] and not a["counts"]["waiting"]:
        u, p = a["counts"]["unknowable"], a["partly"]
        if not p:
            headline = WORDS["h_unknowable"].format(n=pj._plural(n_all, "portfolio"), its="its" if u == 1 else "their")
            label = WORDS["label_unknowable"].format(n=n_all)
        else:
            headline = WORDS["h_uncomparable"].format(n=pj._plural(n_all, "portfolio"),
                                                      what=", ".join(_count_words({"unknowable": u}, p)))
            label = WORDS["label_uncomparable"].format(n=n_all)
    else:
        u = a["counts"]["unknowable"]
        headline = WORDS["h_waiting"].format(n=pj._plural(n_all, "portfolio"), eta=eta,
                                             unk=WORDS["h_waiting_unk"].format(u=u) if u else "")
        label = WORDS["label_waiting"].format(n=n_all)
    trend = _trend(shown, now)
    what = trend.pop("what")
    which = _which(f["placed"], f["unplaced"]) if f["hit_of"] else \
        _which(sum(r["placed"] for r in shown), sum(not r["placed"] for r in shown))
    allc = collections.Counter(r["status"] for r in rs)
    real_sub = WORDS["t_realization_sub"].format(k=f["n"]) if f["n"] else WORDS["t_realization_none"]
    real_tip = WORDS["t_realization_tip"]
    if i["n"] and f["usable"]:
        real_sub += " · " + WORDS["t_realization_interim"].format(out=_fin_out(i), pred=_gain(i["predicted"]),
                                                                  tail=_eta_tail(i["knowable_at"]))
    if i["n"]:
        real_tip += " " + WORDS["t_interim_tip"].format(verb=_verb(i["placed"], i["unplaced"]))
    tiles = [{"id": "realization", "label": WORDS["t_realization_realized" if _realized(f) else "t_realization"],
              "value": _fin_ratio(f) if f["n"] else WORDS["none"], "sub": real_sub, "tip": real_tip,
              "ratio": round(f["ratio"], 4) if f["ratio"] is not None else None,
              "interim_ratio": round(i["ratio"], 4) if i["n"] and i["ratio"] is not None else None, "lead": True},
             {"id": "hit", "label": WORDS["t_hit"][which],
              "value": f"{f['hit']} of {f['hit_of']}" if f["hit_of"] else WORDS["none"],
              "sub": WORDS["t_hit_sub"].format(pct=_pct(f["hit"] / f["hit_of"])) if f["hit_of"] else
              WORDS["t_realization_none"], "tip": WORDS["t_hit_tip"],
              "ratio": round(f["hit"] / f["hit_of"], 4) if f["hit_of"] else None, "lead": True},
             {"id": "beat", "label": WORDS["t_beat"],
              "value": f"{f['beat']} of {f['beat_of']}" if f["beat_of"] else WORDS["none"],
              "sub": (WORDS["t_beat_sub"].format(pct=_pct(f["beat"] / f["beat_of"]), median=_pct(f["median"]))
                      if f["median"] is not None else WORDS["t_beat_sub_nomedian"].format(
                          pct=_pct(f["beat"] / f["beat_of"]))) if f["beat_of"] else WORDS["t_realization_none"],
              "tip": WORDS["t_beat_tip"], "ratio": round(f["beat"] / f["beat_of"], 4) if f["beat_of"] else None,
              "median": round(f["median"], 4) if f["median"] is not None else None},
             {"id": "tracked", "label": WORDS["t_tracked"], "value": f"{n_all:,}",
              "sub": " · ".join(_count_words(allc, sum(1 for r in rs if _partly(r))))
              or WORDS["t_tracked_sub_none"], "tip": ""}]
    if trend["available"]:
        tiles[0].update(series=trend["points"], spark_label=WORDS["t_spark"].format(what=what), spark_ref=1)
    notes = []
    n_calc, k_calc = sum(c["n"] for c in calc.values()), sum(c["k"] for c in calc.values())
    cover = WORDS["coverage"].format(k=k_calc, n=n_calc, placed=WORDS["coverage_placed"]
                                     if any(r["placed"] for r in rs) else "") if n_calc else WORDS["coverage_none"]
    tiles[3]["tip"] = cover
    notes.append(cover)
    if practice and shown:
        notes.append(WORDS["note_practice"])
    if any(not r["placed"] and _fig(r) for r in shown):
        notes.append(WORDS["note_estimates"])
    for k, one, many in (("ranges", "note_range", "note_ranges"), ("open", "note_open", "note_opens")):
        if f[k]:
            notes.append(WORDS[one if f[k] == 1 else many].format(n=f[k]))
    if a["no_pred"]:
        notes.append(WORDS["note_no_pred" if a["no_pred"] == 1 else "note_no_preds"].format(n=a["no_pred"]))
    if a["sponsored"]:
        notes.append(WORDS["note_sponsored" if a["sponsored"] == 1 else "note_sponsoreds"].format(n=a["sponsored"]))
    _, apart = _apart([r for r in rs if not r["cur"]], shown)
    if apart:
        notes.append(WORDS["note_apart"].format(what="; ".join(apart)))
    cur = sorted({f"{r['name']} ({r['cur']})" for r in rs if r["cur"]})
    if cur:
        notes.append(WORDS["note_currency"].format(names=", ".join(cur)))
    listed = rs[:LIST_MAX]
    return {"title": WORDS["title"], "aria": WORDS["aria"], "state": state, "headline": headline, "label": label,
            "tiles": tiles, "markets_label": WORDS["markets_label"], "markets": markets,
            "portfolios_label": (WORDS["portfolios_label"].format(n=n_all) if n_all <= LIST_MAX else
                                 WORDS["portfolios_label_more"].format(k=LIST_MAX, n=n_all)) if n_all else "",
            "portfolios": [_row_view(r, (r["name"], tips.get(r["bid"]) or (placed_in.get(r["bid"]) or {}).get("label")
                                         or r["market_id"]),
                                     {b: c["tab"] for b, c in calc.items()}) for r in listed],
            "more_label": WORDS["more"].format(what=_and([WORDS["more_parts"][k] for k, there in (
                ("tiles", True), ("markets", bool(markets)), ("trend", bool(trend.get("label"))),
                ("portfolios", bool(listed))) if there])) if state != "none" else "",
            "columns": WORDS["columns"], "trend": trend, "notes": notes,
            "counts": {"tracked": n_all, **{k: allc[k] for k in STATUSES}, "calculated_30d": n_calc,
                       "tracked_30d": k_calc}}


def failed(exc: BaseException) -> dict:
    """The part's payload when `view` raised (GET /api/dashboard keeps the other parts): the same keys, empty."""
    text = WORDS["error"].format(err=type(exc).__name__)
    return {"title": WORDS["title"], "aria": WORDS["aria"], "state": "error", "headline": text, "label": text,
            "text": text, "tiles": [], "markets_label": WORDS["markets_label"], "markets": [], "portfolios_label": "",
            "portfolios": [], "more_label": "", "columns": WORDS["columns"],
            "trend": {"available": False, "label": "", "points": []}, "notes": [], "counts": {}}


def screen_line(b: dict, payload: dict | None = None, now: float | None = None) -> str | None:
    if b.get("status") == "archived" or (b.get("meta") or {}).get("demo"):
        return None
    if payload is None:
        payload = view(db.businesses(), now)
    m = next((m for m in payload.get("markets") or [] if m["key"] == b.get("market_id")), None)
    if not m:
        return None
    return m.get("line") or WORDS["screen"].format(market=m["label"], n=m["n_label"], outcome=m["outcome_label"],
                                                   predicted=m["predicted_label"], ratio=m["ratio_label"],
                                                   status=m["status_label"])
