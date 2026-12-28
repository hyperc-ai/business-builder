from __future__ import annotations

import json
import math
import pathlib
import re
import shutil
from typing import Any

REF_PREFIX = re.compile(r"^ref:[a-z0-9][a-z0-9-]{0,79}@v\d{1,5}:$")
REF_MARK = "ref:"
LEVER_KEYS = ("match_min", "fam_off", "refs_off")
SCORE_KEYS = ("match_min", "fam_off")
KEYS = (*LEVER_KEYS, "scored")
REMOVED = ("recon_min", "bands_off", "fallback")
REASONS = ("match", "family")
SPECULATED, UNSTATED = 2, 4
REALISED = (0, 1, 3)
TIERS = ("realised", "measured", "assumed", "reference")
REFS_MAX = 50
COMPACT = 64

WORDS = {
    "match_min": "match ≥ {v:g}",
    "fam_off": "no {families} signals",
    "refs_off": "{n} reference set{s} off",
    "closed": "score table missing — reconstruction left out",
    "sent": " — the risk settings{words} left {n} reconstructed outcome{s} out",
    "sent_none": " — the risk settings{words} left no outcome out",
    "sent_sales": " and dropped {n} of their sales row{s}",
    "sent_refs": "; {menus} reference menu{ms} ({rows} row{rs}) left out — their set is switched off",
    "sent_closed": (" (the reconstruction score table is {state}, so every reconstructed outcome these settings "
                    "judge was left out)"),
    "sent_short": "; {n} left out by the risk settings",
    "state": {"missing": "missing", "unreadable": "unreadable"},
    "validate": ("The member's risk settings{words} left all {n} outcomes out of this request{also}, so P34 was "
                 "sent no labelled row{refs}. It is the member's setting (Risk tab), never a reason to relabel or to "
                 "change the outcomes: tell them with `hcb ask`{advice}."),
    "validate_also": " (with their outcome policy and the methods they left blank)",
    "validate_refs": " — {n} of them left with the menus of a reference set that is switched off",
    "validate_refs_all": " — they left with the menus of a reference set that is switched off",
    "validate_advice": ", and score the reconstructed rows (`hcb recon score`)",
    "validate_closed": (" — the reconstruction score table (data/label_scores) is {state}, so every reconstructed "
                        "outcome was left out: write it again with `hcb recon score`"),
}



def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _show(x: Any) -> str:
    """A bad entry as an error names it — never raising for it (an integer too long to print, a nested list)."""
    try:
        return repr(x)[:80]
    except Exception:
        return f"<{type(x).__name__}>"


def _list(v: Any) -> list | None:
    return list(v) if isinstance(v, (list, tuple, set, frozenset)) else None


def norm(v: Any, errors: list | None = None) -> dict:
    errs = errors if isinstance(errors, list) else []
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", "replace")
    if isinstance(v, str):
        if not v.strip():
            return {}
        try:
            v = json.loads(v)
        except (ValueError, RecursionError):
            errs.append("the risk setting is not JSON")
            return {}
    if v is None:
        return {}
    if not isinstance(v, dict):
        errs.append("the risk setting is not an object")
        return {}
    out: dict[str, Any] = {}
    for k in v:
        if k not in KEYS and k not in REMOVED:
            errs.append(f"{k}: not a key of the risk setting")
    if v.get("match_min") is not None:
        f = _num(v["match_min"])
        if f is None or f < 0:
            errs.append("match_min: a number from 0 to 1")
        else:
            if f > 1:
                errs.append("match_min: at most 1 (read as 1)")
                f = 1.0
            f = round(f, 2)
            if f > 0:
                out["match_min"] = f
    if v.get("fam_off") is not None:
        from .recon import FAMILIES
        got = _list(v["fam_off"])
        if got is None:
            errs.append("fam_off: a list of signal families")
        else:
            fams = set()
            for x in got:
                w = x.strip().lower() if isinstance(x, str) else None
                if w in FAMILIES:
                    fams.add(w)
                else:
                    errs.append(f"fam_off: {_show(x)} is not a signal family ({', '.join(FAMILIES)})")
            if fams:
                out["fam_off"] = sorted(fams)
    if v.get("refs_off") is not None:
        got = _list(v["refs_off"])
        if got is None:
            errs.append("refs_off: a list of reference sets' method prefixes")
        else:
            refs = set()
            for x in got:
                w = x.strip() if isinstance(x, str) else ""
                if REF_PREFIX.match(w):
                    refs.add(w)
                else:
                    errs.append(f"refs_off: {_show(x)} is not a reference set's prefix (ref:<set>@v<N>:)")
            if len(refs) > REFS_MAX:
                errs.append(f"refs_off: at most {REFS_MAX} sets")
            if refs:
                out["refs_off"] = sorted(refs)[:REFS_MAX]
    if not any(k in out for k in SCORE_KEYS):
        return out
    if v.get("scored") is True:
        out["scored"] = True
    elif v.get("scored") not in (None, False):
        errs.append("scored: true or absent")
    return out


def active(setting: Any) -> bool:
    """The setting cuts something (a lever key in its normal form) — anything `norm` reads."""
    return bool(norm(setting))


def needs_score(setting: Any) -> bool:
    """The setting judges rows by their match or family: it reads the score table."""
    s = norm(setting)
    return any(k in s for k in SCORE_KEYS)


def dumps(setting: Any) -> str:
    s = norm(setting)
    return json.dumps(s, sort_keys=True) if s else ""


def words(setting: Any) -> str:
    s = norm(setting)
    parts = [WORDS["match_min"].format(v=s["match_min"])] if "match_min" in s else []
    if s.get("fam_off"):
        parts.append(WORDS["fam_off"].format(families=", ".join(s["fam_off"])))
    n = len(s.get("refs_off") or ())
    if n:
        parts.append(WORDS["refs_off"].format(n=n, s="" if n == 1 else "s"))
    return " · ".join(parts)


def closed(stats: Any) -> str:
    st = stats.get("risk") if isinstance(stats, dict) and isinstance(stats.get("risk"), dict) else stats
    code = st.get("scores") if isinstance(st, dict) else None
    return code if code in ("missing", "unreadable") else ""


def sent_words(sent: Any, short: Any = None) -> tuple[str, str]:
    st = sent.get("risk") if isinstance(sent, dict) else None
    if not isinstance(st, dict):
        return "", ""
    fmt = short or (lambda n: f"{int(n):,}")
    bl = sent.get("blanked") if isinstance(sent.get("blanked"), dict) else {}
    n, ns = int(bl.get("risk") or 0), int(st.get("sales") or 0)
    said = f" ({st['words']})" if st.get("words") else ""
    label = WORDS["sent" if n else "sent_none"].format(words=said, n=fmt(n), s="" if n == 1 else "s")
    if ns:
        label += WORDS["sent_sales"].format(n=fmt(ns), s="" if ns == 1 else "s")
    if closed(st):
        label += WORDS["sent_closed"].format(state=WORDS["state"][closed(st)])
    rm, rr = int(st.get("ref_menus") or 0), int(st.get("ref_rows") or 0)
    if rm or rr:
        label += WORDS["sent_refs"].format(menus=fmt(rm), ms="" if rm == 1 else "s", rows=fmt(rr),
                                           rs="" if rr == 1 else "s")
    return label, (WORDS["sent_short"].format(n=fmt(n)) if n else "")


def ref_outcomes(sent: Any) -> int:
    """The labelled rows a request lost with the menus of a reference set that is off (its `sent.risk`) — 0 without."""
    st = sent.get("risk") if isinstance(sent, dict) else None
    try:
        return max(0, int(st.get("ref_outcomes") or 0)) if isinstance(st, dict) else 0
    except (TypeError, ValueError):
        return 0


def validate_words(sent: Any, n: int, also: bool, short: Any = None) -> str:
    st = sent.get("risk") if isinstance(sent, dict) and isinstance(sent.get("risk"), dict) else {}
    fmt = short or (lambda x: f"{int(x):,}")
    ref = ref_outcomes(sent)
    judged = int(((sent.get("blanked") if isinstance(sent, dict) else None) or {}).get("risk") or 0)
    out = WORDS["validate"].format(
        words=f" ({st['words']})" if st.get("words") else "", n=fmt(n), also=WORDS["validate_also"] if also else "",
        refs="" if not ref else WORDS["validate_refs_all"] if ref >= n else WORDS["validate_refs"].format(n=fmt(ref)),
        advice=WORDS["validate_advice"] if judged or closed(st) else "")
    if closed(st):
        out += WORDS["validate_closed"].format(state=WORDS["state"][closed(st)])
    return out



def prefix_rows(col: Any, prefixes: Any) -> Any:
    """Each value of a method column (label_method / sale_method) starts with one of `prefixes` — spaces before it ignored; one factorize: only the distinct values are looked at."""
    import numpy as np
    import pandas as pd
    pre = tuple(prefixes or ())
    codes, uniques = pd.factorize(col if isinstance(col, pd.Series) else pd.Series(col), use_na_sentinel=True)
    lut = np.zeros(len(uniques) + 1, dtype=bool)
    if pre:
        for i, u in enumerate(uniques):
            lut[i] = isinstance(u, str) and u.strip().startswith(pre)
    return lut[codes]


def _method_in(col: Any, ids: Any) -> Any:
    """Each value of a method column (label_method) is one of `ids` — spaces around it ignored; one factorize: only the distinct values are looked at."""
    import numpy as np
    import pandas as pd
    want = frozenset(ids or ())
    codes, uniques = pd.factorize(col if isinstance(col, pd.Series) else pd.Series(col), use_na_sentinel=True)
    lut = np.zeros(len(uniques) + 1, dtype=bool)
    if want:
        for i, u in enumerate(uniques):
            lut[i] = isinstance(u, str) and u.strip() in want
    return lut[codes]


def _history(frame: Any) -> Any:
    """The frame's historical rows (not T = 0 of menu 0) — every row of a frame without T / menu."""
    import numpy as np
    if {"T", "menu"} <= set(frame.columns):
        return (~((frame["T"] == 0) & (frame["menu"] == 0))).to_numpy()
    return np.ones(len(frame), dtype=bool)


class Cut:

    def __init__(self, setting: Any, folder: Any = None, *, scores: dict | None = None, measured: Any = None,
                 late: Any = None):
        from . import recon
        self.setting = norm(setting)
        self.active = active(self.setting)
        self.judges = needs_score(self.setting)
        self.match_min = float(self.setting.get("match_min") or 0.0)
        self.fam_off = tuple(recon.FAMILIES.index(f) for f in self.setting.get("fam_off") or ())
        self.refs = tuple(self.setting.get("refs_off") or ())
        self.measured = None if measured is None else frozenset(
            str(m).strip() for m in (measured if isinstance(measured, (list, tuple, set, frozenset)) else ())
            if isinstance(m, str) and str(m).strip())
        self.counting = self.measured is not None
        self.closed = False
        self._scores: dict | None = None
        self._ref_menus: set[str] = set()
        self._ref_gone: set[str] = set()
        self._cut: list = []
        self._kept: list = []
        self._lost = None
        self._keys_lost = False
        self.stats: dict[str, Any] = {**{r: 0 for r in REASONS}, "unstated": 0, "closed": 0, "sales": 0,
                                      "ref_rows": 0, "ref_outcomes": 0, "ref_sales": 0, "ref_menus": 0,
                                      "unscored": 0, "scores": "none", "words": words(self.setting)}
        if self.counting:
            self.stats.update({**{t: 0 for t in TIERS}, "unstated_kept": 0})
        self._late = late if self.counting and callable(late) else None
        if self._late is not None:
            self.stats["unsettled"] = {**{t: 0 for t in TIERS}, "unstated_kept": 0}
        if self.judges:
            sc = scores if isinstance(scores, dict) else (
                recon.load_scores(recon.scores_path(folder)) if folder is not None and scores is None else None)
            state = "none"
            if isinstance(sc, dict) and not sc.get("error") and sc.get("h") is not None:
                state, self._scores = "ok", sc
            elif isinstance(sc, dict) and sc.get("code") not in (None, "missing"):
                state = "unreadable"
            if state == "ok":
                self.stats["scores"] = "ok"
            elif self.setting.get("scored"):
                self.closed = True
                self.stats["scores"] = "missing" if state == "none" else "unreadable"
        f = _num((recon.CALIBRATION.get("fallback_match") or {}).get("table" if self._scores is not None
                                                                      else "no_table"))
        self._fb_match = 0.0 if f is None else min(1.0, max(0.0, f))

    def ref_rows(self, method_col: Any) -> Any:
        """Rows of a switched-off reference set: the method starts with one of its prefixes (bool per row)."""
        return prefix_rows(method_col, self.refs)

    def ref_menus(self, frame: Any) -> set:
        if not self.refs or frame is None or not len(frame) or not {"menu", "label_method"} <= set(frame.columns):
            return set()
        from . import recon
        hit = self.ref_rows(frame["label_method"]) & _history(frame)
        if not hit.any():
            return set()
        ids = set(frame["menu"][hit].dropna().unique().tolist())
        self._ref_menus.update(recon.menu_text(x) for x in ids)
        return ids

    def _menu_hit(self, col: Any) -> Any:
        import numpy as np
        import pandas as pd
        from . import recon
        codes, uniques = pd.factorize(col if isinstance(col, pd.Series) else pd.Series(col), use_na_sentinel=True)
        lut = np.zeros(len(uniques) + 1, dtype=bool)
        for i, u in enumerate(uniques):
            lut[i] = recon.menu_text(u) in self._ref_menus
        return lut[codes]

    def gone_rows(self, frame: Any) -> Any:
        import numpy as np
        n = len(frame)
        if not self.refs or not n:
            return np.zeros(n, dtype=bool)
        self.ref_menus(frame)
        out = np.zeros(n, dtype=bool)
        if "label_method" in frame.columns:
            out |= self.ref_rows(frame["label_method"])
        if self._ref_menus and "menu" in frame.columns:
            out |= self._menu_hit(frame["menu"])
        out &= _history(frame)
        return out

    def gone(self, frame: Any) -> Any:
        out = self.gone_rows(frame)
        if out.any():
            self.stats["ref_rows"] += int(out.sum())
            if "profit" in frame.columns:
                self.stats["ref_outcomes"] += int((out & frame["profit"].notna().to_numpy()).sum())
            if "menu" in frame.columns:
                from . import recon
                self._ref_gone.update(recon.menu_text(x) for x in frame["menu"][out].dropna().unique().tolist())
                self.stats["ref_menus"] = len(self._ref_gone)
        return out

    def sales_gone(self, frame: Any) -> Any:
        """Sales rows to remove: their `sale_method` is a switched-off set's — or, on a tape that names each row's menu, their menu is one of its menus."""
        import numpy as np
        n = len(frame)
        out = np.zeros(n, dtype=bool)
        if not self.refs or not n:
            return out
        if "sale_method" in frame.columns:
            out |= self.ref_rows(frame["sale_method"])
        if self._ref_menus and "menu" in frame.columns:
            out |= self._menu_hit(frame["menu"])
        self.stats["ref_sales"] += int(out.sum())
        return out

    def _judge(self, frame: Any, rows: Any, unstated: Any) -> tuple:
        import numpy as np
        import pandas as pd
        from . import recon
        n = len(rows)
        hit = np.zeros(n, dtype=bool)
        idx = np.zeros(n, dtype=np.intp)
        if self._scores is not None and n and {"key", "menu", "qty"} <= set(frame.columns):
            idx, hit = recon.lookup(self._scores, recon.row_hash(frame["key"].iloc[rows], frame["menu"].iloc[rows],
                                                                 frame["qty"].iloc[rows]))
            hit = hit & ~unstated
        fam = np.full(n, -1, dtype="int16")
        known = recon.method_families(self._scores) if self._scores is not None else {}
        if known and "label_method" in frame.columns and n:
            codes, uniques = pd.factorize(frame["label_method"].iloc[rows], use_na_sentinel=True)
            lutf = np.full(len(uniques) + 1, -1, dtype="int16")
            for i, u in enumerate(uniques):
                got = known.get(str(u).strip())
                code = got[0] if isinstance(got, (tuple, list)) and got else got
                if isinstance(code, (int, np.integer)) and not isinstance(code, bool):
                    lutf[i] = int(code)
            fam = np.where(unstated, -1, lutf[codes]).astype("int16")
        match = np.full(n, self._fb_match, dtype="float64")
        if hit.any():
            sc = self._scores
            match = np.where(hit, np.round(sc["match"][idx].astype("float64"), 4), match)
            fam = np.where(hit, sc["family"][idx].astype("int16"), fam)
        return match, fam, hit

    def _keys(self, frame: Any, mask: Any) -> Any:
        import numpy as np
        from . import recon
        if "key" not in frame.columns or not mask.any():
            return np.empty(0, dtype=np.uint64)
        return np.unique(recon.row_hash(frame["key"][mask], 0, 0))

    def _note(self, store: list, h: Any) -> None:
        import numpy as np
        if len(h):
            store.append(h)
            self._lost = None
            if len(store) > COMPACT:
                store[:] = [np.unique(np.concatenate(store))]

    def blank(self, frame: Any, lab: Any, codes: Any) -> Any:
        try:
            return self._blank(frame, lab, codes)
        except Exception:
            self.closed = True
            self.stats["scores"] = "unreadable"
            return self._blank(frame, lab, codes)

    def _blank(self, frame: Any, lab: Any, codes: Any) -> Any:
        """The history rows whose outcome this request leaves blank (bool per row of `frame`)."""
        import numpy as np
        n = len(frame)
        drop = np.zeros(n, dtype=bool)
        if not n or not (self.judges or self.counting):
            return drop
        lab = np.asarray(lab, dtype=bool)
        codes = np.asarray(codes)
        spec = lab & (codes == SPECULATED)
        unst = lab & (codes == UNSTATED)
        judged = (spec | (unst if self.match_min > 0 else False)) if self.judges else drop
        rows = np.flatnonzero(judged)
        if judged.any():
            if self.closed:
                why = np.full(len(rows), len(REASONS), dtype="int16")
                self.stats["closed"] += int(len(rows))
            else:
                match, fam, hit = self._judge(frame, rows, unst[rows])
                self.stats["unscored"] += int((~hit).sum())
                why = np.full(len(rows), -1, dtype="int16")
                tests = [match < self.match_min if self.match_min > 0 else None,
                         np.isin(fam, self.fam_off) if self.fam_off else None]
                for i, t in enumerate(tests):
                    if t is not None:
                        why = np.where((why < 0) & t, i, why)
                un = unst[rows] & (why >= 0)
                self.stats["unstated"] += int(un.sum())
                for i, r in enumerate(REASONS):
                    self.stats[r] += int(((why == i) & ~un).sum())
            drop[rows[why >= 0]] = True
        kept = lab & ~drop
        if self.judges:
            try:
                self._note(self._cut, self._keys(frame, drop))
                self._note(self._kept, self._keys(frame, kept))
            except Exception:
                self._keys_lost = True
        if self.counting:
            ref = prefix_rows(frame["label_method"], (REF_MARK,)) if "label_method" in frame.columns else \
                np.zeros(n, dtype=bool)
            mine = kept & ~ref
            self.stats["reference"] += int((kept & ref).sum())
            self.stats["realised"] += int((mine & np.isin(codes, REALISED)).sum())
            self.stats["unstated_kept"] += int((mine & unst).sum())
            meas = np.zeros(n, dtype=bool)
            if self.measured and "label_method" in frame.columns and (mine & spec).any():
                meas = mine & spec & _method_in(frame["label_method"], self.measured)
            self.stats["measured"] += int(meas.sum())
            self.stats["assumed"] += int((mine & (spec | unst) & ~meas).sum())
            if self._late is not None and "T" in frame.columns and kept.any():
                try:
                    late = np.asarray(self._late(frame["T"]), dtype=bool) & kept
                    u = self.stats["unsettled"]
                    u["reference"] += int((late & ref).sum())
                    u["realised"] += int((late & mine & np.isin(codes, REALISED)).sum())
                    u["unstated_kept"] += int((late & mine & unst).sum())
                    u["measured"] += int((late & meas).sum())
                    u["assumed"] += int((late & mine & (spec | unst) & ~meas).sum())
                except Exception:
                    self.stats["unsettled"]["error"] = True
        return drop

    def lost_keys(self) -> Any:
        import numpy as np
        if self._lost is None:
            cut = np.unique(np.concatenate(self._cut)) if self._cut else np.empty(0, dtype=np.uint64)
            kept = np.unique(np.concatenate(self._kept)) if self._kept else np.empty(0, dtype=np.uint64)
            self._lost = np.setdiff1d(cut, kept, assume_unique=True)
        return self._lost

    def sales_drop(self, frame: Any, codes: Any) -> Any:
        """The speculated sales rows whose key is lost (`lost_keys`): a reconstructed sale is sent only while a labelled row of its key is."""
        import numpy as np
        n = len(frame)
        drop = np.zeros(n, dtype=bool)
        if not n or not self.judges:
            return drop
        spec = np.asarray(codes) == SPECULATED
        if not spec.any():
            return drop
        try:
            if self._keys_lost:
                raise ValueError("the cut's keys could not be compared")
            lost = self.lost_keys()
            if len(lost) and "key" in frame.columns:
                from . import recon
                rows = np.flatnonzero(spec)
                drop[rows] = np.isin(recon.row_hash(frame["key"].iloc[rows], 0, 0), lost)
        except Exception:
            drop = spec.copy()
        self.stats["sales"] += int(drop.sum())
        return drop

    def sent(self) -> dict:
        """The counts as a request records them (`sent.risk`) — a copy."""
        return dict(self.stats)


def _stamp(path: pathlib.Path) -> tuple:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def snapshot_scores(folder: Any, dest_dir: Any) -> pathlib.Path | None:
    """A copy of the business's score table in `dest_dir` (the disk build's snapshot folder, beside the request's tables) — None without one."""
    from . import recon
    from .p34_build import SnapshotChanged
    src = recon.scores_path(folder)
    before = _stamp(src) if src is not None else None
    dest = None
    if src is not None:
        dest = pathlib.Path(dest_dir) / src.name
        with src.open("rb") as source, dest.open("wb") as target:
            shutil.copyfileobj(source, target, length=1 << 20)
    after_path = recon.scores_path(folder)
    try:
        after = _stamp(after_path) if after_path is not None else None
    except OSError:
        after = ()
    if after_path != src or after != before:
        raise SnapshotChanged("the reconstruction score table changed while its snapshot was copied; retry the build")
    return dest
