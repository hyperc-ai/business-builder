"""Check the history the request actually submits."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Any

from . import db, events

VERSION = 5
MIN_LOSS_SHARE = 0.20
CODE_LOSSES = "labels.too_few_losses"
CODE_TAKE_ALL = "labels.take_all_positive"
CODE_RESTATED = "labels.restated"
RESTATED_SHARE = 0.99
RESTATED_MIN_ROWS = 30
RESTATED_TOL = 1e-6
CODE_UNEVIDENCED = "labels.unevidenced_price"
UNEVIDENCED_TOL_MONEY = 0.01
UNEVIDENCED_TOL = 0.001
UNEVIDENCED_OF_MARKUP = 0.1
CODE_OWN_LISTING = "labels.own_listing_unevidenced"
CODE_UNCHECKED = "labels.unchecked"
VERDICTS = ("legitimate", "data_issue")
REGROW = 2.0
SUMMARY_MAX = 2000
METHODS_MAX = 40
MICRO = 1_000_000
ROW_CAP = 9e11
NOTICE_KEY = "history_check_notice"


def enabled() -> bool:
    """The refusals are on (the default)."""
    return os.environ.get("HCB_LABEL_BALANCE", "").strip().lower() != "off"


EVIDENCE_MODES = ("refuse", "warning", "off")


def evidence_mode() -> str:
    v = os.environ.get("HCB_LABEL_EVIDENCE", "").strip().lower()
    return v if v in EVIDENCE_MODES else "refuse"


def facts_for(folder: Any, path: Any = False) -> dict | None:
    if evidence_mode() == "off":
        return None
    try:
        from . import recon
        return recon.evidence_facts(recon.scores_path(folder) if path is False else path, folder=folder)
    except Exception:
        return None



def _firsts(sorted_ids):
    """True at the first element of every run of equal values of a sorted numpy array."""
    import numpy as np
    out = np.empty(len(sorted_ids), dtype=bool)
    if len(out):
        out[0] = True
        out[1:] = sorted_ids[1:] != sorted_ids[:-1]
    return out


def _isum(a) -> int:
    import numpy as np
    if not len(a):
        return 0
    if int(np.abs(a).max()) * len(a) < 2 ** 62:
        return int(a.sum())
    return sum(int(v) for v in a.tolist())


def _own_margin(frame, mask, p):
    import numpy as np
    from . import p34
    cols = set(frame.columns)
    if not {"unit_price", "unit_cost"} <= cols:
        return None
    price = p34.pd_numeric(frame["unit_price"])[mask]
    cost = p34.pd_numeric(frame["unit_cost"])[mask]
    q = p34.pd_numeric(frame["qty"])[mask] if "qty" in cols else np.ones(len(price))
    q = np.where(np.isfinite(q), q, 1.0)
    y = p[mask]
    margin = q * (price - cost)
    tol = RESTATED_TOL * np.maximum(1.0, np.abs(q * price))
    with np.errstate(invalid="ignore"):
        hit = np.abs(y - margin) <= tol
        if "unit_fee" in cols:
            hit |= np.abs(y - (margin - q * p34.pd_numeric(frame["unit_fee"])[mask])) <= tol
    return hit


def _ends(h, mh, q, u):
    import numpy as np
    lo = np.lexsort((u, q, h))
    lo = lo[_firsts(h[lo])]
    hi = np.lexsort((u, -q, h))
    hi = hi[_firsts(h[hi])]
    return h[lo], mh[lo], q[lo], u[lo], q[hi], u[hi]


def _dated(frame):
    import numpy as np
    from . import p34
    if frame is None or not len(frame) or "profit" not in frame.columns:
        return None, None
    cols = set(frame.columns)
    mask = np.isfinite(p := p34.pd_numeric(frame["profit"]))
    if "T" in cols:
        t = p34.pd_numeric(frame["T"])
        mask &= np.isfinite(t)
        if "menu" in cols:
            mask &= ~((t == 0) & (p34.pd_numeric(frame["menu"]) == 0))
    return mask, p


def _word(v) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return ""
    return str(v).strip()


def _slack(price, markup):
    import numpy as np
    share = np.fmin(UNEVIDENCED_TOL * np.abs(price), UNEVIDENCED_OF_MARKUP * np.abs(markup))
    return np.maximum(UNEVIDENCED_TOL_MONEY, share) + 1e-5


class _Evidence:
    """Per-method evidence on submitted rows, including unsettled outcomes."""

    def __init__(self, facts: Any = None):
        self.facts = (facts if isinstance(facts, dict) and len(facts.get("h", ())) and evidence_mode() != "off"
                      else None)
        self.by_method: dict = {}
        self.examples: dict = {}
        self.own_examples: dict = {}
        self.priced = self.unevidenced = self.own = self.own_bad = self.unknown = 0
        self.vanished_n = self.missing_ask_n = 0
        self.broken: str | None = None

    def guarded(self, step, frame) -> None:
        try:
            step(frame, *_dated(frame))
        except Exception as e:
            self.broken = f"{type(e).__name__}: {e}"[:300]
            self.facts = None
            self.by_method, self.examples, self.own_examples = {}, {}, {}
            self.priced = self.unevidenced = self.own = self.own_bad = self.unknown = 0
            self.vanished_n = self.missing_ask_n = 0

    def _judge(self, frame, mask, p):
        """Compare gross asks and receipts separately, each beyond rounding (_slack)."""
        import numpy as np
        from . import p34, recon
        cols = set(frame.columns)
        if not {"key", "menu", "qty"} <= cols:
            return None
        idx = np.flatnonzero(mask)
        n = len(idx)
        h = recon.row_hash(frame["key"].to_numpy()[idx], frame["menu"].to_numpy()[idx], frame["qty"].to_numpy()[idx])
        at, hit = recon.lookup(self.facts, h)
        price = np.where(hit, self.facts["price"][at], np.nan)
        own = hit & self.facts["own"][at]
        vanished = hit & self.facts.get("vanished", self.facts["own"])[at]
        active = np.where(hit, self.facts["ask"][at], np.nan) if "ask" in self.facts else np.full(n, np.nan)
        q = p34.pd_numeric(frame["qty"])[idx]
        cost = p34.pd_numeric(frame["unit_cost"])[idx] if "unit_cost" in cols else np.full(n, np.nan)
        ask = p34.pd_numeric(frame["unit_price"])[idx] if "unit_price" in cols else np.full(n, np.nan)
        with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
            credited = np.where(np.isfinite(q) & (q > 0), (p[idx] + q * cost) / q, np.nan)
            priced = np.isfinite(price) & np.isfinite(credited)
            opening, markup = ask, ask - cost
            unev = priced & (credited > price + _slack(price, markup))
            stated = np.isfinite(active)
            ask = np.where(stated, active, opening)
            bad = vanished & np.isfinite(ask) & np.isfinite(price) & (ask > price + _slack(price, markup))
            over_ask = vanished & stated & (credited > active + _slack(active, markup))
            fixed = vanished & np.isfinite(opening) & (
                (np.isfinite(price) & (opening > price + _slack(price, markup)))
                | (credited > opening + _slack(opening, markup))
                | (stated & (np.abs(opening - active) > _slack(opening, markup))))
            dynamic = vanished & stated & (bad | over_ask)
            missing = vanished & ~np.isfinite(price)
        return priced, unev, own, credited, price, bad, ask, missing, over_ask, vanished, dynamic, fixed, stated

    def add(self, frame, mask, p) -> None:
        """Count, group and select examples on the exact same post-policy rows."""
        import numpy as np
        from . import p34
        if self.facts is None or mask is None or not mask.any():
            return
        got = self._judge(frame, mask, p)
        if got is None:
            return
        priced, unev, own, credited, price, bad, ask, missing, over_ask, vanished, dynamic, fixed, stated = got
        self.priced += int(priced.sum())
        self.unevidenced += int(unev.sum())
        self.own += int(own.sum())
        self.own_bad += int((bad & own).sum())
        self.unknown += int(missing.sum())
        self.vanished_n += int(vanished.sum())
        self.missing_ask_n += int((vanished & ~stated).sum())
        n = len(priced)
        words = (frame["label_method"].to_numpy()[mask] if "label_method" in frame.columns
                 else np.full(n, "", dtype=object))
        codes = (p34.label_codes(frame["label_source"]) if "label_source" in frame.columns
                 else np.full(len(frame), len(p34.LABEL_CLASSES), dtype="int8"))[mask]
        weak = (codes == p34.LABEL_CLASSES.index("speculated")) | (codes == len(p34.LABEL_CLASSES))
        Balance._tally_flags(self.by_method, words, (priced, unev, own, weak, bad & own,
                                             vanished, bad, over_ask & ~bad, dynamic, fixed, vanished & ~stated))
        if unev.any():
            self._examples(frame, mask, words, unev, self.examples, credited - price, credited, price)
        if bad.any():
            self._examples(frame, mask, words, bad, self.own_examples, ask - price, ask, price)

    @staticmethod
    def _examples(frame, mask, words, flag, into: dict, excess=None, credited=None, price=None) -> None:
        """Each method's example among the flagged rows, merged into `into`: the largest excess (rules 4 and 5), then the first row by (menu, key, qty) — the same row whatever the batches."""
        import numpy as np
        import pandas as pd
        from . import p34, recon
        sel = np.flatnonzero(flag)
        rows = np.flatnonzero(mask)[sel]
        codes, uniq = pd.factorize(pd.Series(words[sel], dtype=object), use_na_sentinel=True)
        names = np.array([_word(u) for u in uniq] + [""], dtype=object)
        part = pd.DataFrame({
            "w": names[np.where(codes < 0, len(uniq), codes)],
            "neg": -excess[sel] if excess is not None else np.zeros(len(sel)),
            "m": recon._text_col(frame["menu"].to_numpy()[rows], recon.menu_text),
            "k": recon._text_col(frame["key"].to_numpy()[rows], recon.key_text),
            "q": np.round(p34.pd_numeric(pd.Series(frame["qty"].to_numpy()[rows])), 6),
            "j": np.arange(len(sel))})
        part = part.sort_values(["w", "neg", "m", "k", "q"], kind="mergesort").drop_duplicates("w")
        for r in part.itertuples(index=False):
            key = (float(r.neg), str(r.m), str(r.k), float(r.q))
            if r.w in into and into[r.w][0] <= key:
                continue
            ex = [str(r.m), str(r.k), _num(r.q)]
            if excess is not None:
                ex += [_fin(credited[sel][r.j]), _fin(price[sel][r.j])]
            into[r.w] = (key, ex)

    def result(self) -> dict:
        ranked = sorted(((m, v) for m, v in self.by_method.items() if v[1] or v[6]),
                        key=lambda kv: (-(kv[1][2] + kv[1][7] + kv[1][8]), kv[0]))
        conflict = [kv for kv in ranked if any(kv[1][i] for i in (2, 7, 8, 9, 10))]
        rest = sorted((kv for kv in ranked if not any(kv[1][i] for i in (2, 7, 8, 9, 10))),
                      key=lambda kv: (-kv[1][0], kv[0]))
        kept = conflict + rest[:METHODS_MAX]
        names = [m for m, _v in kept]
        out = {"priced": self.priced, "unevidenced": self.unevidenced, "own_listing": self.own,
               "own_unevidenced": self.own_bad,
               "by_method": {m: list(v) for m, v in kept},
               "examples": {m: list(self.examples[m][1]) for m in names if m in self.examples},
               "own_examples": {m: list(self.own_examples[m][1]) for m in names if m in self.own_examples}}
        if self.unknown:
            out["unknown_price"] = self.unknown
        if self.vanished_n:
            out["vanished"] = self.vanished_n
        if self.missing_ask_n:
            out["missing_ask"] = self.missing_ask_n
        if len(kept) < len(ranked):
            out["methods"] = len(ranked)
        if self.broken:
            out["error"] = self.broken
        return out


def _fin(v: Any) -> float | None:
    """A price for an example: rounded to millionths, None where it is not a finite number."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if f == f and abs(f) != float("inf") else None


def _num(v: Any) -> float | int | None:
    """A number for the words: a whole one as int, else the float (None for none)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return int(f) if f.is_integer() and abs(f) < 2 ** 53 else f


class Balance:
    """The balance of a request's outcomes."""

    def __init__(self, horizon: Any = None, learned: bool = False, facts: Any = None):
        from . import p34
        self.horizon = p34._pos_int(horizon)
        self.learned = bool(learned)
        self.ev = _Evidence(facts)
        self.rows = self.negative = self.zero = 0
        self.loss_u = self.gain_u = 0
        self.menus: set = set()
        self.parts: list = []
        self.seq = 0
        self.stored_rows = self.stored_negative = 0
        self.by_method: dict = {}
        self.by_class: dict = {}
        self.restated = 0
        self.restated_by_method: dict = {}
        self.broken: str | None = None

    def _settled(self, frame):
        import numpy as np
        from . import p34
        if frame is None or not len(frame) or "profit" not in frame.columns:
            return None, None
        n = len(frame)
        cols = set(frame.columns)
        mask = np.isfinite(p := p34.pd_numeric(frame["profit"]))
        if {"T", "menu"} <= cols:
            mask &= (~((frame["T"] == 0) & (frame["menu"] == 0))).to_numpy()
        if "T" in cols:
            t = p34.pd_numeric(frame["T"])
            mask &= np.isfinite(t) if self.learned else np.isfinite(t) & ~p34.unsettled(t, self.horizon)
        return (mask if len(mask) == n else np.zeros(n, dtype=bool)), p

    @staticmethod
    def _tally(into: dict, words, neg) -> None:
        import numpy as np
        import pandas as pd
        codes, uniques = pd.factorize(pd.Series(words, dtype=object), use_na_sentinel=True)
        names = [str(u).strip() for u in uniques] + [""]
        codes = np.where(codes < 0, len(uniques), codes)
        rows = np.bincount(codes, minlength=len(names))
        losing = np.bincount(codes[neg], minlength=len(names))
        for i, name in enumerate(names):
            if rows[i]:
                cur = into.setdefault(name, [0, 0])
                cur[0] += int(rows[i])
                cur[1] += int(losing[i])

    def stored(self, frame) -> None:
        import numpy as np
        from . import p34
        mask, p = self._settled(frame)
        if mask is None or not mask.any():
            return
        neg = p[mask] < 0
        self.stored_rows += int(mask.sum())
        self.stored_negative += int(neg.sum())
        if "label_method" in frame.columns:
            self._tally(self.by_method, frame["label_method"].to_numpy()[mask], neg)
        names = (*p34.LABEL_CLASSES, p34.UNSTATED)
        codes = (p34.label_codes(frame["label_source"]) if "label_source" in frame.columns
                 else np.full(len(frame), len(p34.LABEL_CLASSES), dtype="int8"))[mask]
        for i, name in enumerate(names):
            hit = codes == i
            if hit.any():
                cur = self.by_class.setdefault(name, [0, 0])
                cur[0] += int(hit.sum())
                cur[1] += int((hit & neg).sum())

    @staticmethod
    def _tally_flags(into: dict, words, flags) -> None:
        import numpy as np
        import pandas as pd
        codes, uniques = pd.factorize(pd.Series(words, dtype=object), use_na_sentinel=True)
        names = [str(u).strip() for u in uniques] + [""]
        codes = np.where(codes < 0, len(uniques), codes)
        rows = np.bincount(codes, minlength=len(names))
        counts = [np.bincount(codes[f], minlength=len(names)) for f in flags]
        for i, name in enumerate(names):
            if rows[i]:
                cur = into.setdefault(name, [0] * (1 + len(flags)))
                cur[0] += int(rows[i])
                for j, c in enumerate(counts):
                    cur[1 + j] += int(c[i])

    def add(self, frame) -> None:
        import numpy as np
        import pandas as pd
        from . import p34, recon
        if self.ev.facts is not None:
            self.ev.guarded(self.ev.add, frame)
        mask, p = self._settled(frame)
        if mask is None or not mask.any():
            return
        pv = p[mask]
        n = len(pv)
        u = np.round(np.clip(pv, -ROW_CAP, ROW_CAP) * MICRO).astype(np.int64)
        self.rows += n
        self.negative += int((pv < 0).sum())
        self.zero += int((pv == 0).sum())
        self.loss_u += _isum(u[pv < 0])
        self.gain_u += _isum(u[pv > 0])
        own = _own_margin(frame, mask, p)
        if own is not None:
            self.restated += int(own.sum())
            codes = (p34.label_codes(frame["label_source"])[mask] if "label_source" in frame.columns
                     else np.full(n, len(p34.LABEL_CLASSES), dtype="int8"))
            weak = (codes == p34.LABEL_CLASSES.index("speculated")) | (codes == len(p34.LABEL_CLASSES))
            words = (frame["label_method"].to_numpy()[mask] if "label_method" in frame.columns
                     else np.full(n, "", dtype=object))
            self._tally_flags(self.restated_by_method, words, (own, weak))
        cols = set(frame.columns)
        menu = frame["menu"].to_numpy()[mask] if "menu" in cols else np.zeros(n, dtype="int64")
        blank = np.full(n, "", dtype=object)
        mh = recon.row_hash(blank, menu, 0)
        self.menus.update(np.unique(mh).tolist())
        if "key" in cols:
            key = frame["key"].to_numpy()[mask]
        else:
            key = np.array([f"#row{i}" for i in range(self.seq, self.seq + n)], dtype=object)
            self.seq += n
        t = p34.pd_numeric(frame["T"])[mask] if "T" in cols else np.zeros(n)
        h = recon.row_hash(key, blank, t)
        q = (pd.to_numeric(pd.Series(frame["qty"].to_numpy()[mask]), errors="coerce").to_numpy(dtype="float64")
             if "qty" in cols else np.ones(n))
        q = np.where(np.isfinite(q), np.round(q, 6), 1.0)
        self.parts.append(_ends(h, mh, q, u))

    def _take_all(self) -> dict:
        import numpy as np
        if not self.parts:
            return {"deals": 0, "min": 0.0, "max": 0.0, "menus": 0, "positive_min": 0, "positive_max": 0}
        if len(self.parts) == 1:
            h, mh, _qn, un, _qx, ux = self.parts[0]
        else:
            h, mh, qn, un, qx, ux = (np.concatenate(x) for x in zip(*self.parts))
            lo = np.lexsort((un, qn, h))
            lo = lo[_firsts(h[lo])]
            hi = np.lexsort((ux, -qx, h))
            hi = hi[_firsts(h[hi])]
            h, mh, un, ux = h[lo], mh[lo], un[lo], ux[hi]
        menus, at = np.unique(mh, return_inverse=True)
        per_min = np.bincount(at, weights=un.astype(np.float64), minlength=len(menus))
        per_max = np.bincount(at, weights=ux.astype(np.float64), minlength=len(menus))
        return {"deals": int(len(h)), "min": _money(_isum(un)), "max": _money(_isum(ux)),
                "menus": int(len(menus)), "positive_min": int((per_min > 0).sum()),
                "positive_max": int((per_max > 0).sum())}

    def result(self) -> dict:
        by_method = dict(sorted(self.by_method.items(), key=lambda kv: (-kv[1][0], kv[0]))[:METHODS_MAX])
        hits = sorted(((m, v) for m, v in self.restated_by_method.items() if v[1] > 0),
                      key=lambda kv: (-kv[1][1], kv[0]))
        meets = [kv for kv in hits if kv[1][0] >= RESTATED_MIN_ROWS and kv[1][1] >= RESTATED_SHARE * kv[1][0]]
        restated = dict(meets + [kv for kv in hits if kv not in meets][:METHODS_MAX])
        out = {"version": VERSION, "rows": self.rows, "negative": self.negative, "zero": self.zero,
               "positive": self.rows - self.negative - self.zero,
               "share": round(self.negative / self.rows, 4) if self.rows else None,
               "losses": _money(self.loss_u), "gains": _money(self.gain_u), "menus": len(self.menus),
               "take_all": self._take_all(),
               "stored": {"rows": self.stored_rows, "negative": self.stored_negative, "by_method": by_method,
                          "by_class": dict(sorted(self.by_class.items()))},
               "restated": {"rows": self.restated, "by_method": {m: list(v) for m, v in restated.items()}},
               "evidence": self.ev.result()}
        if self.horizon:
            out["horizon"] = self.horizon
        if self.learned:
            out["learned"] = True
        return out


def _money(micro: int) -> float:
    return round(int(micro) / MICRO, 6)


def of_frame(frame, horizon: Any = None, stored=None, learned: bool = False, facts: Any = None) -> dict:
    """The balance of one whole Menus frame as sent (`stored`: the same frame as stored, before the member's choices — None: nothing counted as stored; `learned`, `facts`: Balance's)."""
    bal = Balance(horizon, learned=learned, facts=facts)
    if stored is not None:
        bal.stored(stored)
        if frame.index.equals(stored.index):
            frame = frame.assign(**{c: stored[c] for c in ("label_method", "label_source")
                                     if c in stored and c not in frame})
    bal.add(frame)
    return bal.result()



def _n(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _f(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _pct(x: float) -> str:
    if x <= 0:
        return "0%"
    return f"{100 * x:.2f}%" if x < 0.001 else f"{100 * x:.1f}%"


def _amount(x: float) -> str:
    return f"{x:+,.2f}"


def short_of_losses(bal: Any) -> bool:
    """Rule 1: the balance has settled outcomes, and fewer than MIN_LOSS_SHARE of them lose money."""
    if not isinstance(bal, dict):
        return False
    rows = _n(bal.get("rows"))
    return rows > 0 and _n(bal.get("negative")) < MIN_LOSS_SHARE * rows


def take_all_positive(bal: Any) -> bool:
    """Rule 2: taking every deal of every settled menu, at its smallest quantity or at its largest, made money."""
    ta = bal.get("take_all") if isinstance(bal, dict) else None
    if not isinstance(ta, dict) or _n(ta.get("deals")) <= 0:
        return False
    return _f(ta.get("min")) > 0 or _f(ta.get("max")) > 0


def restating_methods(bal: Any, b: dict | None = None) -> list[list]:
    """Rule 3: the labelling methods the request sends whose outcomes restate their own decision-time margin — [[method id, labelled rows, restated rows]], the most restated first."""
    rs = bal.get("restated") if isinstance(bal, dict) else None
    if not isinstance(rs, dict) or _n(rs.get("rows")) <= 0:
        return []
    from . import p34
    blank = set(p34.blank_of(b)) if b else set()
    observed_only = bool(b) and p34.policy_of(b) == "observed"
    methods = rs.get("by_method") if isinstance(rs.get("by_method"), dict) else {}
    out = []
    for m, v in methods.items():
        if not isinstance(v, list) or len(v) < 2:
            continue
        rows, hit, weak = _n(v[0]), _n(v[1]), _n(v[2]) if len(v) > 2 else 0
        if rows < RESTATED_MIN_ROWS or hit < RESTATED_SHARE * rows or m in blank or (observed_only and weak >= rows):
            continue
        out.append([m, rows, hit])
    return sorted(out, key=lambda x: (-x[2], x[0]))


def _method_words(m: str) -> str:
    return f"method `{m}`" if m else "the outcomes without a `label_method`"


def restated_finding(bal: Any, b: dict | None = None) -> dict | None:
    """Margin equality alone is a diagnostic."""
    found = restating_methods(bal, b)
    if not found:
        return None
    named = "; ".join(f"{_method_words(m)}: {hit:,} of its {rows:,} labelled outcomes" for m, rows, hit in found[:METHODS_MAX])
    detail = (f"Outcomes equal the decision-time margin ({named}). Check that a later observation or terminal rule "
              "supports each outcome. An at-ask fill can match exactly. Preserve genuine outcomes and never add "
              "noise or costs to change this statistic.")
    return {"code": CODE_RESTATED, "severity": "warning", "detail": detail}


def simple_resale(b: dict | None, *, family: str | None = None) -> bool:
    """Can sale proceeds alone bound profit?"""
    from . import instrument
    try:
        rec = instrument._sensed(b or {}) or {}
        route = instrument.grammar().family(rec.get("family") or family) or {}
        terms = route.get("structural_choices") or {}
        return ((rec.get("base") or terms.get("base")) == "long.asset"
                and terms.get("leg_sequence") == "acquire_exit"
                and terms.get("cash_return") == "unit_receipts")
    except Exception:
        return False


def base_of(b: Any) -> str:
    if not isinstance(b, dict):
        return ""
    try:
        from . import instrument
        return str((instrument._sensed(b) or {}).get("base") or "").strip()
    except Exception:
        return ""


def _evidence(bal: Any) -> dict | None:
    """Rules 4 and 5's counts of a balance (`evidence`), or None for one counted before them."""
    ev = bal.get("evidence") if isinstance(bal, dict) else None
    return ev if isinstance(ev, dict) else None


def _choices(b: dict | None) -> tuple[set, bool]:
    if not b:
        return set(), False
    from . import p34
    return set(p34.blank_of(b)), p34.policy_of(b) == "observed"


def unevidenced_methods(bal: Any, b: dict | None = None) -> list[list]:
    """Methods crediting more than the available price, including isolated contradictions."""
    ev = _evidence(bal)
    if not ev or _n(ev.get("unevidenced")) <= 0 or evidence_mode() == "off" or not simple_resale(b):
        return []
    blank, observed_only = _choices(b)
    methods = ev.get("by_method") if isinstance(ev.get("by_method"), dict) else {}
    examples = ev.get("examples") if isinstance(ev.get("examples"), dict) else {}
    out = []
    for m, v in methods.items():
        if not isinstance(v, list) or len(v) < 5:
            continue
        rows, priced, unev, weak = _n(v[0]), _n(v[1]), _n(v[2]), _n(v[4])
        if not unev or m in blank or (observed_only and weak >= rows):
            continue
        ex = examples.get(m)
        out.append([m, priced, unev, ex if isinstance(ex, list) and len(ex) >= 5 else None])
    return sorted(out, key=lambda x: (-x[2], x[0]))


def _ask_policy(b: dict | None) -> str:
    """The exit rule the market is built for."""
    from . import instrument
    try:
        rec = instrument._sensed(b or {}) or {}
        update = rec.get("exit_update") or (rec.get("exit_policy") or {}).get("update")
        if update:
            return "fixed" if update == "fixed_ask" else "dynamic"
        if rec.get("family") == "markdown":
            return "dynamic"
        if rec.get("family"):
            from .execution import FIXED_ASK_ROUTES
            if rec["family"] in FIXED_ASK_ROUTES:
                return "fixed"
    except Exception:
        pass
    return "unspecified"


def own_listing_methods(bal: Any, b: dict | None = None) -> list[list]:
    """All long-asset disappearance claims, including equivalent offers."""
    ev = _evidence(bal)
    if not ev or evidence_mode() == "off":
        return []
    from . import recon
    if base_of(b) != recon.BASE_LONG:
        return []
    blank, observed_only = _choices(b)
    methods = ev.get("by_method") if isinstance(ev.get("by_method"), dict) else {}
    policy = _ask_policy(b) if simple_resale(b) else None
    examples = ev.get("own_examples") if isinstance(ev.get("own_examples"), dict) else {}
    out = []
    for m, v in methods.items():
        if not isinstance(v, list) or len(v) < 12:
            continue
        rows, own, weak = _n(v[0]), _n(v[6]), _n(v[4])
        if policy is None:
            bad = _n(v[9]) - _n(v[8])
        elif policy == "fixed":
            bad = _n(v[10])
        else:
            bad = _n(v[9]) if policy == "dynamic" else _n(v[7]) + _n(v[8])
        if not bad or m in blank or (observed_only and weak >= rows):
            continue
        ex = examples.get(m) if policy == "unspecified" else None
        out.append([m, rows, own, bad, ex if isinstance(ex, list) and len(ex) >= 5 else None])
    return sorted(out, key=lambda x: (-x[3], x[0]))


def _usd(x: Any) -> str:
    return f"${_f(x):,.2f}"


def _example_words(ex: list | None) -> str:
    if not ex:
        return ""
    q = _num(ex[2])
    return f"menu {ex[0]}, key {ex[1]}, qty {q if q is not None else ex[2]}"


UNEVIDENCED_LEAD = "A sale is evidenced only at or below the price the evidence shows."
OWN_LISTING_LEAD = ("A disappearance can support a simulated sale of the original or an equivalent unit. "
                    "Compare demand at the last posted price with the ask in effect then.")


def _own_example_words(ex: list | None) -> str:
    if not ex:
        return ""
    last = f"the listing's last price {_usd(ex[4])}" if ex[4] is not None else "no last price stated"
    ask = f"our ask {_usd(ex[3])}" if ex[3] is not None else "our ask unknown"
    return f"{_example_words(ex)}: {ask}, {last}"


def _credits_sentence(m: str, unev: int, ex: list | None) -> str:
    """Rule 4's sentence for one method: what it credits against what its evidence shows (the example's prices)."""
    who = f"This method (`{m}`)" if m else "This method (the outcomes without a `label_method`)"
    if not ex:
        return f"{who} credits more than its evidence shows ({unev:,} rows)."
    return (f"{who} credits {_usd(ex[3])} where its evidence shows a sale at {_usd(ex[4])} ({unev:,} rows; for "
            f"example {_example_words(ex)}).")


def unevidenced_finding(bal: Any, b: dict | None = None) -> dict | None:
    """Rule 4's refusal {code, severity, detail} for the robot, or None when no method the request sends credits more than its evidence shows."""
    found = unevidenced_methods(bal, b)
    if not found:
        return None
    named = " ".join(_credits_sentence(m, unev, ex) for m, _priced, unev, ex in found[:METHODS_MAX])
    detail = (f"{UNEVIDENCED_LEAD} {named} The credited price is the least per-unit sale price an outcome can stand "
              "for, (profit + qty × unit_cost) ÷ qty — fees, reserves and unsold units only lower it; the price the "
              "evidence shows is its evidence row's `evidence_price` (`hcb recon score`): a completed sale's price, or "
              "a vanished listing's last posted price. Counted over every labelled outcome the request sends, in "
              "settled and unsettled menus alike. Correct each conflicting receipt or leave the unsupported "
              "attribution open. Keep the original opportunity and demand signal. Rebuild affected labels and Sales "
              "together, then run the score and validation checks. No answer lifts this refusal.")
    return _moded({"code": CODE_UNEVIDENCED, "severity": "error", "detail": detail})


WARNING_MODE_WORDS = ("A warning for now (the app's check of the evidence is in warning mode — HCB_LABEL_EVIDENCE="
                      "warning): the app would refuse this history, and holds nothing yet. ")


def _moded(finding: dict) -> dict:
    """A rule 4 or 5 finding in the mode in force: an error while it refuses, a warning that says so in warning mode."""
    if evidence_mode() == "warning":
        return {**finding, "severity": "warning", "detail": WARNING_MODE_WORDS + finding["detail"]}
    return finding


def evidence_refusals(bal: Any, b: dict | None = None) -> list[dict]:
    """Rules 4 and 5's refusals — only while their mode refuses ([] in warning mode and off)."""
    if evidence_mode() != "refuse":
        return []
    return [f for f in (unevidenced_finding(bal, b), own_listing_finding(bal, b)) if f]


def own_listing_finding(bal: Any, b: dict | None = None) -> dict | None:
    """Rule 5's refusal {code, severity, detail} for the robot, or None."""
    found = own_listing_methods(bal, b)
    if not found:
        return None
    named = ", ".join(f"{_method_words(m)} ({bad:,} conflicts in {own:,} disappearance outcomes)"
                      + (f" — for example {_own_example_words(ex)}" if ex else "")
                      for m, _rows, own, bad, ex in found[:METHODS_MAX])
    detail = (f"{OWN_LISTING_LEAD} Check {named}. A stated last price is below the simulated ask or a credited "
              "receipt or ask conflicts with the pricing rule. Use the decision-time pricing rule to reconstruct active_ask at "
              "the fill. Preserve the signal and leave unsupported receipts open. No answer lifts this refusal.")
    return _moded({"code": CODE_OWN_LISTING, "severity": "error", "detail": detail})


def _left_out_words(bal: dict, blank: list, policy: str) -> str:
    st = bal.get("stored") if isinstance(bal.get("stored"), dict) else {}
    srows, sneg = _n(st.get("rows")), _n(st.get("negative"))
    if srows <= _n(bal.get("rows")) or sneg <= _n(bal.get("negative")):
        return ""
    methods = st.get("by_method") if isinstance(st.get("by_method"), dict) else {}
    named = [f"{m}: {_n(v[1]):,} losing of {_n(v[0]):,}" for m, v in methods.items()
             if m in (blank or []) and isinstance(v, list) and len(v) == 2 and _n(v[1])]
    who = []
    if named:
        who.append("their \"leave blank\" list (" + "; ".join(named) + ")")
    if policy == "observed":
        who.append("their outcome policy (observed outcomes only)")
    whom = " and ".join(who) or "their outcome choices (the risk settings)"
    return (f" Before filtering, {sneg:,} of {srows:,} outcomes were losses ({_pct(sneg / srows)}). "
            f"The request excludes {sneg - _n(bal.get('negative')):,} of them under {whom}. "
            "Keep the member's choices and review the effect on coverage.")


def _kind(bal: Any) -> str:
    return "settled and unsettled" if isinstance(bal, dict) and bal.get("learned") else "settled"


def losses_finding(bal: Any, b: dict | None = None) -> dict | None:
    """Show possible selection bias without imposing a quota."""
    if not short_of_losses(bal):
        return None
    from . import p34
    rows, neg = _n(bal.get("rows")), _n(bal.get("negative"))
    detail = (f"{neg:,} of {rows:,} labelled quantity options in the {_kind(bal)} menus lose money "
              f"({_pct(neg / rows)}). Check for missing losses and selection bias. Never change labels to reach a "
              "loss share." + _left_out_words(bal, p34.blank_of(b) if b else [], p34.policy_of(b) if b else ""))
    return {"code": CODE_LOSSES, "severity": "warning", "detail": detail}


def take_all_finding(bal: Any) -> dict | None:
    """Rule 2's finding {code, severity, detail} for the robot, or None when taking every deal loses."""
    if not take_all_positive(bal):
        return None
    ta = bal["take_all"]
    detail = (f"Taking all {_n(ta.get('deals')):,} labelled deals in the {_kind(bal)} menus sums to "
              f"{_amount(_f(ta.get('min')))} at the smallest labelled quantities and {_amount(_f(ta.get('max')))} "
              "at the largest. Check selection, costs, missing outcomes and feasibility before interpreting these "
              "totals. A positive sum alone does not invalidate history.")
    return {"code": CODE_TAKE_ALL, "severity": "warning", "detail": detail}


def settings_of(b: dict) -> dict:
    from . import p34
    from .p34_request import balance_learned
    doc = {"policy": p34.policy_of(b), "blank": p34.blank_of(b), "risk": p34.risk_of(b) or {},
           "horizon": p34.horizon_of(b) or 0, **({"learned": True} if balance_learned(b) else {})}
    return json.loads(json.dumps(doc, sort_keys=True, default=str))


def investigation(b: dict | None) -> dict | None:
    """The robot's newest recorded investigation (meta.history_investigation), or None."""
    rec = ((b or {}).get("meta") or {}).get("history_investigation")
    return rec if isinstance(rec, dict) and rec.get("verdict") in VERDICTS else None


def investigated(b: dict, bal: Any) -> dict | None:
    rec = investigation(b)
    if not rec or rec.get("verdict") != "legitimate":
        return None
    basis = rec.get("basis") if isinstance(rec.get("basis"), dict) else {}
    if basis.get("settings") != settings_of(b):
        return None
    then, now = _n(basis.get("rows")), _n((bal or {}).get("rows"))
    if then <= 0 or now > REGROW * then or now * REGROW < then:
        return None
    return rec


def refusals(b: dict, bal: Any) -> list[dict]:
    """Hold concrete contradictions and an explicitly diagnosed problem on this same request."""
    if not enabled() or not isinstance(bal, dict):
        return []
    errors = evidence_refusals(bal, b)
    rec = investigation(b) or {}
    basis = rec.get("basis") or {}
    if (rec.get("verdict") == "data_issue" and bal.get("request_key")
            and basis.get("key") == bal["request_key"] and basis.get("settings") == settings_of(b)):
        errors.append({"code": CODE_TAKE_ALL, "severity": "error",
                       "detail": f"A recorded investigation found a data problem in this history. {rec['summary']}"})
    return errors



def request_key(folder: Any, window: Any, policy: Any, blank: Any, risk: Any, horizon: Any,
                learned: bool = False) -> str:
    from . import p34
    tables = {}
    for name in p34.REQUEST_TABLES:
        path = p34.table_path(folder, name)
        s = p34.file_sig(path)
        tables[name] = [path.name, s[1], s[2]] if path and s else None
    doc: dict = {"version": 4, "tables": tables, "window": p34.norm_window(window), "policy": p34.norm_policy(policy),
                 "blank": p34.norm_blank(blank), "horizon": p34._pos_int(horizon) or 0}
    if learned:
        doc["learned"] = True
    from . import recon
    ev = recon.evidence_sig(folder) if evidence_mode() != "off" else None
    if ev:
        doc["evidence"] = ev
    if risk:
        from . import risk_cut
        setting = risk_cut.norm(risk)
        if setting:
            doc["risk"] = dict(setting)
            if risk_cut.needs_score(setting):
                from . import recon
                doc["risk"]["scores"] = recon.scores_sig(folder)
    return hashlib.sha1(json.dumps(doc, sort_keys=True, default=str).encode()).hexdigest()


def key_for(b: dict, window: Any, policy: Any, blank: Any, risk: Any) -> str | None:
    from . import p34
    try:
        h = p34.horizon_of(b)
        w = p34.capped(b["folder"], p34.norm_window(window), h)
        from .p34_request import balance_learned
        return request_key(b["folder"], w, p34.norm_policy(policy), p34.norm_blank(blank), p34._risk_arg(b, risk), h,
                           balance_learned(b))
    except Exception:
        return None


def business_key(b: dict) -> str | None:
    from . import p34
    try:
        window = p34.resolve_window(b["folder"], p34.window_of(b), p34.horizon_of(b))
    except Exception:
        return None
    return key_for(b, window, p34.policy_of(b), p34.blank_of(b), None)


def kept(b: dict | None) -> dict | None:
    """The newest balance the app counted for the business (meta.history_check {at, key, source, balance}), or None."""
    hc = ((b or {}).get("meta") or {}).get("history_check")
    return hc if isinstance(hc, dict) and isinstance(hc.get("balance"), dict) else None


def store(b: dict, key: str, bal: dict, source: str) -> None:
    """Keep the balance a build or a count gave (meta.history_check), and tell the member once about a finding that is new (a refusal, a take-all warning)."""
    if not enabled():
        return
    try:
        db.merge_meta(b["id"], history_check={"at": time.time(), "key": key, "source": source,
                                                "balance": {**bal, "request_key": key}})
        _tell(b, bal)
    except Exception as e:
        events.emit("error", f"keeping the history check failed: {e}", business_id=b.get("id"))


def _tell(b: dict, bal: dict) -> None:
    """Notify once per new finding, distinguishing warnings from holds."""
    cur = db.business(b["id"]) or b
    refusing = {f["code"] for f in evidence_refusals(bal, cur)}
    kind = ("unevidenced" if CODE_UNEVIDENCED in refusing else "own_listing" if CODE_OWN_LISTING in refusing
            else "restated" if restating_methods(bal, cur) else "losses" if short_of_losses(bal)
            else "take_all" if take_all_positive(bal) else None)
    last = (cur.get("meta") or {}).get(NOTICE_KEY)
    last = last if isinstance(last, dict) else {}
    if not kind:
        if last:
            db.merge_meta(b["id"], **{NOTICE_KEY: None})
        return
    rows = _n(bal.get("rows"))
    then = _n(last.get("rows"))
    if last.get("kind") == kind and then and rows <= REGROW * then and rows * REGROW >= then:
        return
    db.merge_meta(b["id"], **{NOTICE_KEY: {"kind": kind, "rows": rows, "at": time.time()}})
    view = member_rows(cur, bal)
    check = METHOD_CHECKS.get(kind)
    line = next((f"{r['check']}: {r['detail']}" for r in view if r["state"] in ("fail", "warn")
                 and (check is None or r["check"] == check)), "")
    head = "the app refused its history for P34" if refusing else "a warning on its history for P34"
    db.notify(b["id"], "warn", f"“{cur.get('name') or 'The business'}”: {head}. {line}"[:900])


def precheck(b: dict, key: str) -> None:
    """Before a request is built: the balance kept for exactly this request (the same key) refuses it again at once — no build of a history already refused."""
    hc = kept(db.business(b["id"]) if b.get("id") else b)
    if not hc or hc.get("key") != key or _current(hc.get("balance"), b) is None:
        return
    errs = refusals(db.business(b["id"]) or b, hc["balance"])
    if errs:
        from . import p34
        raise p34.HistoryRefused(errs, hc["balance"])


def after_build(b: dict, sent: Any, key: str | None, *, source: str, record: bool = True, full: bool = False) -> None:
    """Dry-run settings still go through model feasibility."""
    bal = sent.get("balance") if isinstance(sent, dict) else None
    if not isinstance(bal, dict):
        if isinstance(sent, dict) and sent.get("balance_error") and b.get("id"):
            events.emit("error", "the app could not count the outcomes of the request it built (the history check "
                        f"is left out of this one): {sent['balance_error']}", business_id=b["id"])
        return
    cur = (db.business(b["id"]) or b) if b.get("id") else b
    if key:
        bal["request_key"] = key
    if record and b.get("id") and key:
        store(b, key, bal, source)
    errs = refusals(cur, bal) if record or full else []
    if errs:
        from . import p34
        raise p34.HistoryRefused(errs, bal)


def compact(bal: Any) -> dict | None:
    if not isinstance(bal, dict):
        return None
    ta = bal.get("take_all") if isinstance(bal.get("take_all"), dict) else {}
    out = {"version": bal.get("version"), "rows": _n(bal.get("rows")), "negative": _n(bal.get("negative")), "menus": _n(bal.get("menus")),
           "take_all": {k: ta.get(k) for k in ("deals", "min", "max", "menus", "positive_min", "positive_max")}}
    if bal.get("request_key"):
        out["request_key"] = bal["request_key"]
    rs = bal.get("restated")
    if isinstance(rs, dict):
        methods = rs.get("by_method") if isinstance(rs.get("by_method"), dict) else {}
        out["restated"] = {"rows": _n(rs.get("rows")),
                           "by_method": {m: list(v) for m, v in methods.items() if isinstance(v, list)}}
    ev = _evidence(bal)
    if ev is not None:
        methods = ev.get("by_method") if isinstance(ev.get("by_method"), dict) else {}
        out["evidence"] = {**{k: _n(ev.get(k)) for k in ("priced", "unevidenced", "own_listing", "own_unevidenced")},
                           **{k: _n(ev[k]) for k in ("vanished", "missing_ask", "unknown_price") if k in ev},
                           "by_method": {m: list(v) for m, v in methods.items() if isinstance(v, list)}}
    return out


def validated(b: dict, lv: dict) -> bool:
    if not enabled():
        return True
    bal = lv.get("history_balance")
    return _current(bal, b) is not None and not refusals(b, bal)


def is_refusal(errors: Any) -> bool:
    """The errors hold one of this check's findings (a `labels.` code of label_balance)."""
    return any(isinstance(e, dict) and e.get("code") in (CODE_RESTATED, CODE_UNEVIDENCED, CODE_OWN_LISTING,
                                                        CODE_LOSSES, CODE_TAKE_ALL, CODE_UNCHECKED)
               for e in (errors if isinstance(errors, list) else []))


def robot_task(errors: list[dict]) -> tuple[str, str]:
    """The supervisor's task for the robot when the app held a fit on this check: (title, text)."""
    errs = "\n".join(f"- {e.get('code')}: {e.get('detail')}" for e in errors if isinstance(e, dict))
    codes = {e.get("code") for e in errors if isinstance(e, dict)}
    if codes & {CODE_UNEVIDENCED, CODE_OWN_LISTING}:
        return ("Rework the outcomes",
                "The app refused the history's outcomes before anything was sent to P34 (no fit, no context build):\n"
                f"{errs}\nTheir labelling method credits sales its evidence does not show. Rework the method — "
                "evidence of a sale at or above the price each outcome credits (the deal's own purchase listing "
                "disappearing: only at an ask at or below its last price, stated as its `evidence_price`), or the "
                "outcome left blank until there is such evidence (`skills/data-build.md`) — then `hcb recon score "
                "--in <evidence file>`, `hcb p34 validate` until ok, then `hcb done`. When only the member can "
                "change the market, ask them (`hcb ask \"…\" --applicability --option …`) and stop with `hcb blocked "
                "--reason need_user`. No answer lifts the refusal; never raise `evidence_price` or drop evidence to "
                "pass it. `hcb history check` shows the counts.")
    if codes & {CODE_LOSSES, CODE_RESTATED, CODE_TAKE_ALL}:
        return ("Check the outcomes",
                "Run hcb history check and hcb p34 validate against current data. Address any diagnosed data issue. "
                "Never change labels to satisfy a statistical warning.")
    return ("Check the outcomes",
            f"The app could not check the history's outcomes before the fit (nothing was sent to P34):\n{errs}\n"
            "`hcb p34 validate` again, then `hcb done`.")


def validate_note(b: dict) -> str | None:
    hc = kept(b)
    if not hc:
        return None
    bal = hc["balance"]
    notes = []
    if enabled() and evidence_mode() == "warning":
        notes += [f"{f['code']}: {f['detail']}" for f in (unevidenced_finding(bal, b), own_listing_finding(bal, b))
                  if f]
    if enabled():
        price = _own_listing_row(b, bal)
        if price and price["state"] == "warn" and not own_listing_methods(bal, b):
            notes.append(price["detail"])
        notes.extend(f["detail"] for f in (losses_finding(bal, b), restated_finding(bal, b), take_all_finding(bal))
                     if f)
        if take_all_positive(bal) and investigated(b, bal):
            notes.append("The take-all warning has been investigated and remains visible on the Data tab.")
    return " ".join(notes) or None


def ready_refusal(b: dict) -> str | None:
    if not enabled():
        return None
    hc = kept(b)
    if not hc or _current(hc.get("balance"), b) is None:
        return None
    if str(hc.get("key") or "").startswith("context:"):
        errs = refusals(b, hc["balance"])
    else:
        errs = refusals(b, hc["balance"]) if hc.get("key") == business_key(b) else []
    if not errs:
        return None
    return ("the menu cannot be marked ready: the app holds this history — " + " ".join(
        f"{e['code']}: {e['detail']}" for e in errs))



_count_locks: dict[str, threading.Lock] = {}
_count_guard = threading.Lock()


def _count_lock(bid: str) -> threading.Lock:
    with _count_guard:
        return _count_locks.setdefault(bid, threading.Lock())


def count_now(b: dict, learned: bool | None = None) -> dict | None:
    from . import p34, risk, risk_cut
    from .writeoff_horizon import market_type
    folder = str(b["folder"])
    h = p34.horizon_of(b)
    window = p34.capped(folder, p34.resolve_window(folder, p34.window_of(b), h), h)
    blank = p34.blank_of(b)
    from .p34_request import balance_learned
    lb = {"learned": True} if (balance_learned(b) if learned is None else learned) else True
    job = {"op": "count", "folder": folder, "window": window, "label_policy": p34.policy_of(b), "label_balance": lb,
           "settings": [risk_cut.norm(p34._risk_arg(b, None) or {})], "measured": list(risk.measured_methods(b) or []),
           **({"label_blank": blank} if blank else {}), **({"market_type": market_type(h)} if h else {})}
    timeout = float(risk.CALIBRATION["check_timeout_s"])
    deadline = time.time() + timeout
    if not risk._check_lock.acquire(timeout=timeout):
        return None
    try:
        out = risk._count_child(b, job, deadline)
    finally:
        risk._check_lock.release()
    results = out.get("results") if isinstance(out, dict) and out.get("ok") else None
    if not isinstance(results, list) or not results:
        events.emit("system", "counting the outcomes of the history P34's kept context was built from gave no answer: "
                    + str((out or {}).get("message") or (out or {}).get("error") or "no answer")[:300],
                    business_id=b["id"])
        return None
    bal = ((results[0] or {}).get("stats") or {}).get("balance")
    return bal if isinstance(bal, dict) else None


def context_refusals(b: dict, row: dict | None) -> list[dict]:
    if not enabled() or not row or not row.get("id"):
        return []
    from . import p34_context
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    want = _context_stance(b, meta)
    bal = _current(_in_stance(meta.get("balance"), want))
    source = "context"
    if not isinstance(bal, dict):
        with _count_lock(b["id"]):
            fresh = p34_context.get(row["id"]) or row
            fm = fresh.get("meta") if isinstance(fresh.get("meta"), dict) else {}
            bal = _current(_in_stance(fm.get("balance"), want))
            if not isinstance(bal, dict):
                try:
                    bal = count_now(b, learned=want)
                except Exception as e:
                    events.emit("error", f"counting a kept context's outcomes failed: {e}", business_id=b["id"])
                    bal = None
                if not isinstance(bal, dict):
                    return [{"code": CODE_UNCHECKED, "severity": "error",
                             "detail": "the app could not count the outcomes of the history P34's kept context "
                                       f"{row['id']} was built from (the count gave no answer — the Events say why): "
                                       "no reuse of it goes before they are counted. Run `hcb p34 validate` again in "
                                       "a few minutes."}]
                p34_context._set(row["id"], meta={**((fresh.get("meta") or {}) if isinstance(fresh.get("meta"), dict)
                                                     else {}), "balance": bal, "balance_counted_at": time.time()})
                source = "context_count"
    bal = {**bal, "request_key": f"context:{row['id']}"}
    store(b, bal["request_key"], bal, source)
    errs = refusals(db.business(b["id"]) or b, bal)
    codes = {e["code"] for e in errs}
    if codes & {CODE_UNEVIDENCED, CODE_OWN_LISTING} and row.get("status") in p34_context.LIVE:
        why = "its outcomes credit sales their evidence does not show"
        try:
            p34_context.drop(b, row, f"the app refused the outcomes of the history it was built from ({why})",
                             by="the app")
        except Exception as e:
            events.emit("error", f"dropping the refused context {row['id']} failed: {e}", business_id=b["id"])
    return errs


def _context_stance(b: dict, meta: dict) -> bool | None:
    try:
        from . import p34_confirm
        rid = (meta.get("request") or {}).get("id") if isinstance(meta.get("request"), dict) else None
        st = p34_confirm.judged_stamp(b["id"], rid) if rid else None
        if not isinstance(st, dict):
            return None
        return p34_confirm._told(str(st.get("outcome") or ""), p34_confirm._int(st.get("menus_dropped_unsettled")))
    except Exception:
        return None


def _current(bal: Any, b: dict | None = None) -> dict | None:
    """A kept count that carries rule 3's (`restated`) and rules 4 and 5's (`evidence`), else None — counted again."""
    if _evidence(bal) is None or not isinstance(bal.get("restated"), dict):
        return None
    stands = bal.get("version") == 4 and (b is None or not evidence_refusals(bal, b))
    return bal if stands or bal.get("version") == VERSION else None


def _shown(b: dict) -> dict | None:
    """What was kept, as the member's card and `hcb history check` show it."""
    hc = kept(b)
    return hc if hc and (_current(hc["balance"], b) or not refusals(b, hc["balance"])) else None


def _in_stance(bal: Any, learned: bool | None) -> dict | None:
    if not isinstance(bal, dict):
        return None
    return bal if learned is None or bool(bal.get("learned")) == bool(learned) else None



def record_investigation(b: dict, verdict: str, summary: str, *, by: str, run_id: str | None = None) -> dict:
    """Optionally document a review."""
    verdict = str(verdict or "").strip().lower().replace("-", "_").replace(" ", "_")
    if verdict not in VERDICTS:
        raise ValueError("verdict: legitimate | data_issue")
    summary = " ".join(str(summary or "").split())
    if len(summary) < 40:
        raise ValueError("summary: say what you checked and what you found (at least 40 characters) — the member "
                         "reads it beside the warning")
    cur = db.business(b["id"]) or b
    hc = _shown(cur)
    bal = hc["balance"] if hc else None
    if evidence_refusals(bal, cur):
        raise ValueError("the history is refused because its labelling method credits sales its evidence does not "
                         "show (`hcb history check`): rework the method first; an investigation cannot clear that "
                         "refusal")
    if not take_all_positive(bal):
        raise ValueError("there is no take-all warning to investigate: the newest history check (`hcb history "
                         "check`) shows that taking every deal loses money — nothing to record")
    ta = bal["take_all"]
    rec = {"at": time.time(), "verdict": verdict, "summary": summary[:SUMMARY_MAX], "by": by or "the robot",
           **({"run_id": run_id} if run_id else {}),
           "basis": {"rows": _n(bal.get("rows")), "negative": _n(bal.get("negative")), "deals": _n(ta.get("deals")),
                     "min": _f(ta.get("min")), "max": _f(ta.get("max")), "key": hc.get("key"),
                     "settings": settings_of(cur)}}
    db.merge_meta(b["id"], history_investigation=rec)
    words = VERDICT_WORDS[verdict]
    events.emit("supervisor", f"the robot investigated the take-all warning on the history: {words} — {summary[:300]}",
                business_id=b["id"])
    db.notify(b["id"], "warn", f"“{cur.get('name') or 'The business'}”: the robot investigated the warning on its "
                               f"history (taking every deal would have made money) and found {words}: "
                               f"{summary[:500]}" + ("" if verdict == "legitimate" else
                                                     " No menu goes to P34 until the outcomes are rebuilt."))
    events.state(b["id"], "data")
    return rec


VERDICT_WORDS = {"legitimate": "it legitimate (a real signal of the market)",
                 "data_issue": "a problem in the data"}



RESTATED_CHECK = "Outcomes from after the decision"
UNEVIDENCED_CHECK = "Sales the evidence shows"
OWN_LISTING_CHECK = "Simulated ask and inferred demand"
METHOD_CHECKS = {"restated": RESTATED_CHECK, "unevidenced": UNEVIDENCED_CHECK, "own_listing": OWN_LISTING_CHECK}


def member_rows(b: dict, bal: Any) -> list[dict]:
    if not isinstance(bal, dict):
        return []
    rows = [_restated_row(b, bal), _unevidenced_row(b, bal), _own_listing_row(b, bal)]
    return _balance_rows(b, bal) + [r for r in rows if r]


def _method_label(m: str) -> str:
    return f"“{m}”" if m else "the outcomes with no method name"


def _card_tail(lead: str) -> dict:
    if evidence_mode() == "warning":
        return {"state": "warn", "detail": f"{lead} The app would refuse this history — its check of the evidence only "
                                           "warns for now, so nothing is held yet; the robot is told to rework these "
                                           "outcomes."}
    return {"state": "fail", "detail": f"{lead} The app refuses this history until the robot reworks how these "
                                       "outcomes are obtained. No answer, approval or accepted check lifts this."}


def _unevidenced_row(b: dict, bal: dict) -> dict | None:
    ev = _evidence(bal)
    if ev is None or evidence_mode() == "off" or not simple_resale(b):
        return None
    if ev.get("error"):
        return {"check": UNEVIDENCED_CHECK, "state": "warn", "detail": "Could not compare receipts with evidence."}
    found = unevidenced_methods(bal, b)
    if found:
        named = " ".join(
            f"{_method_label(m)} credits {_usd(ex[3])} where its evidence shows a sale at {_usd(ex[4])} ({unev:,} "
            "outcomes)." if ex else f"{_method_label(m)} credits more than its evidence shows ({unev:,} outcomes)."
            for m, _priced, unev, ex in found[:METHODS_MAX])
        return {"check": UNEVIDENCED_CHECK, **_card_tail(f"{UNEVIDENCED_LEAD} {named}")}
    priced, unev = _n(ev.get("priced")), _n(ev.get("unevidenced"))
    if priced <= 0:
        detail = "no evidence states the price of the sale it shows yet: nothing to check"
    elif unev:
        detail = (f"{unev:,} of the {priced:,} outcomes whose evidence states a sale price credit more than it — "
                  "under the app's limit")
    else:
        detail = f"each of the {priced:,} outcomes whose evidence states a sale price credits at most that price, " \
                 "rounding aside"
    return {"check": UNEVIDENCED_CHECK, "state": "pass", "detail": detail}


def _own_listing_row(b: dict, bal: dict) -> dict | None:
    ev = _evidence(bal)
    from . import recon
    if ev is None or evidence_mode() == "off" or base_of(b) != recon.BASE_LONG:
        return None
    if ev.get("error"):
        return {"check": OWN_LISTING_CHECK, "state": "warn", "detail": "Could not compare asks with demand."}
    found = own_listing_methods(bal, b)
    if found:
        named = "; ".join(f"{_method_label(m)}: {bad:,} of {own:,} outcomes" for m, _rows, own, bad, _ex in found)
        return {"check": OWN_LISTING_CHECK, **_card_tail(f"{OWN_LISTING_LEAD} Price conflicts in {named}.")}
    if _ask_policy(b) == "dynamic":
        missing = (_n(ev["missing_ask"]) if "missing_ask" in ev else
                   sum(_n(v[11]) for v in (ev.get("by_method") or {}).values() if len(v) >= 12))
        if missing:
            return {"check": OWN_LISTING_CHECK, "state": "warn",
                    "detail": f"Check the price in effect for {missing:,} inferred sales with no repriced ask."}
    unknown = _n(ev.get("unknown_price"))
    if unknown:
        return {"check": OWN_LISTING_CHECK, "state": "warn",
                "detail": f"{unknown:,} inferred sales lack a last posted price. Check how receipts were estimated."}
    n = _n(ev["vanished"]) if "vanished" in ev else sum(_n(v[6]) for v in (ev.get("by_method") or {}).values()
                                                       if len(v) >= 7)
    return {"check": OWN_LISTING_CHECK, "state": "pass",
            "detail": f"No conflicting prices in {n:,} disappearance outcomes." if n else "No disappearance to check."}


def _restated_row(b: dict, bal: dict) -> dict | None:
    if not isinstance(bal.get("restated"), dict):
        return None
    found = restating_methods(bal, b)
    if not found:
        return {"check": RESTATED_CHECK, "state": "pass",
                "detail": "no way of labelling the outcomes just repeats the prices seen when each deal was chosen"}
    named = "; ".join(f"{('“' + m + '”') if m else 'the outcomes with no method name'}: {hit:,} of {rows:,}"
                      for m, rows, hit in found)
    return {"check": RESTATED_CHECK, "state": "warn",
            "detail": f"Outcomes match the original margin ({named}). This can happen when an order fills at "
                      "the ask. Check the subsequent market evidence."}


def _balance_rows(b: dict, bal: dict) -> list[dict]:
    """Rules 1 and 2's rows of the card (member_rows)."""
    from . import p34
    rows, neg = _n(bal.get("rows")), _n(bal.get("negative"))
    out = []
    if rows <= 0:
        out.append({"check": "Losing outcomes", "state": "pass",
                    "detail": f"no outcome in a {_kind(bal)} menu yet: nothing to check"})
    elif short_of_losses(bal):
        st = bal.get("stored") if isinstance(bal.get("stored"), dict) else {}
        hidden = max(0, _n(st.get("negative")) - neg)
        blank = p34.blank_of(b)
        methods = st.get("by_method") if isinstance(st.get("by_method"), dict) else {}
        named = [m for m, v in methods.items() if m in blank and isinstance(v, list) and len(v) == 2 and _n(v[1])]
        tail = (f" Your outcome choices leave {hidden:,} losing outcomes out"
                + (f" (\"leave blank\": {', '.join(named)})" if named else "") + "." if hidden else "")
        out.append({"check": "Losing outcomes", "state": "warn",
                    "detail": f"{_pct(neg / rows)} of {rows:,} labelled options lose money. Check for missing "
                              "outcomes or selection bias." + tail})
    else:
        out.append({"check": "Losing outcomes", "state": "pass",
                    "detail": f"{_pct(neg / rows)} of {rows:,} labelled options lose money."})
    ta = bal.get("take_all") if isinstance(bal.get("take_all"), dict) else {}
    if _n(ta.get("deals")) <= 0:
        return out
    sums = (f"{_amount(_f(ta.get('min')))} at the smallest quantity, {_amount(_f(ta.get('max')))} at the largest, "
            f"over {_n(ta.get('deals')):,} deals in {_n(ta.get('menus')):,} {_kind(bal)} menus")
    if not take_all_positive(bal):
        out.append({"check": "Taking every deal", "state": "pass", "detail": f"would have lost money ({sums})"})
        return out
    detail = f"made money on the labelled subset ({sums}). Check feasibility and missing outcomes."
    rec = investigation(b)
    if rec and investigated(b, bal):
        detail += f" The robot investigated it ({_utc(rec.get('at'))}) and found {VERDICT_WORDS['legitimate']}: " \
                  f"“{str(rec.get('summary') or '')[:600]}”"
    elif rec and rec.get("verdict") == "data_issue" and any(e["code"] == CODE_TAKE_ALL for e in refusals(b, bal)):
        detail += (f" The robot investigated it ({_utc(rec.get('at'))}) and found {VERDICT_WORDS['data_issue']}: "
                   f"“{str(rec.get('summary') or '')[:600]}” — no menu goes to P34 until the outcomes are rebuilt.")
    out.append({"check": "Taking every deal", "state": "warn", "detail": detail})
    return out


def _utc(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return "?"


VIEW_TITLE = "The app's check of the outcomes P34 is sent"
HELD_WORDS = "no menu goes to P34 until it passes"


def view(b: dict) -> dict | None:
    hc = _shown(b)
    if not hc:
        return None
    bal = hc["balance"]
    rec = investigation(b)
    held = bool(refusals(b, bal))
    return {"at": hc.get("at"), "source": hc.get("source"), "title": VIEW_TITLE, "rows": member_rows(b, bal),
            "held": held, "held_words": HELD_WORDS if held else "",
            "investigation": ({k: rec.get(k) for k in ("at", "verdict", "summary")} if rec else None)}


def robot_view(b: dict) -> dict:
    """`hcb history check`: the newest balance, the rules' findings, the investigation and what to do."""
    cur = db.business(b["id"]) or b
    hc = _shown(cur)
    if not hc:
        return {"checked": False,
                "note": "nothing counted yet: `hcb p34 validate` counts the outcomes the request would send"}
    bal = hc["balance"]
    findings = [f for f in (restated_finding(bal, cur), unevidenced_finding(bal, cur), own_listing_finding(bal, cur),
                            losses_finding(bal, cur), take_all_finding(bal)) if f]
    errs = refusals(cur, bal)
    rec = investigation(cur)
    if errs:
        todo = ("Reconcile the conflicting evidence or diagnosed problem. Rebuild affected labels and Sales, "
                "then run hcb recon score and hcb p34 validate.")
    else:
        todo = "The history passes this check. Review any warnings without changing labels to fit a statistic."
    return {"checked": True, "at": hc.get("at"), "source": hc.get("source"), "balance": bal, "findings": findings,
            "held": bool(errs), "investigation": rec, "what_to_do": todo, "evidence_mode": evidence_mode(),
            "rules": {"loss_share_warning": MIN_LOSS_SHARE, "take_all": "diagnostic on known outcomes",
                      "after_the_decision": "Check subsequent evidence. At-ask margins can repeat.",
                      "evidence_price": UNEVIDENCED_LEAD, "own_listing": OWN_LISTING_LEAD}}



SCORE_WARNING = ("{code} — `hcb p34 validate` will refuse conflicting rows if included after the history window "
                 "and risk filters. {detail}")
SCORE_WARNING_ONLY = "{code} — `hcb p34 validate` will warn if these rows remain after filtering. {detail}"


class _Preview:
    broken = None

    def __init__(self, ev):
        self.ev = ev

    def add(self, frame):
        self.ev.add(frame, *_dated(frame))


def score_warnings(b: dict, facts: Any) -> list[str]:
    if not enabled() or evidence_mode() == "off" or not isinstance(facts, dict) or not len(facts.get("h", ())):
        return []
    try:
        from . import p34, recon
        path = p34.table_path(b["folder"], "menus")
        if path is None:
            return []
        ev = _Evidence(facts)
        wanted = ("key", "menu", "T", "qty", "profit", "unit_cost", "unit_price", "label_method", "label_source")
        for frame in recon._batches(path, wanted):
            frame, _ = p34.label_request(frame, None, p34.policy_of(b), {}, p34.blank_of(b),
                                         balance=_Preview(ev))
        bal = {"evidence": ev.result()}
        words = SCORE_WARNING_ONLY if evidence_mode() == "warning" else SCORE_WARNING
        return [words.format(code=f["code"], detail=f["detail"])
                for f in (unevidenced_finding(bal, b), own_listing_finding(bal, b)) if f]
    except Exception:
        return []
