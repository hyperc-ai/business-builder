"""Advisory provenance for predictions."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Any

VERSION = 2
MAX_MENUS = 4000
MAX_ROWS = 250_000
_lock = threading.RLock()
_memo_lock = threading.Lock()
_ROT = 29
_profiles: dict[str, tuple] = {}
_notices: dict[str, tuple] = {}
_MEMO_MAX = 2000
EMPTY = "0.-.0.-"


def enabled() -> bool:
    return os.environ.get("HCB_PREDICTIONS", "on").lower().strip() not in ("off", "0", "false", "no")


def _object(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:24]


def history_fingerprints(frame: Any) -> dict | None:
    """Small outcome digests from the profile's ALREADY loaded columns, not another read."""
    try:
        if not enabled() or len(frame) > MAX_ROWS or not {"menu", "key", "qty", "unit_cost", "profit"} <= set(frame.columns):
            return None
        import numpy as np
        import pandas as pd

        menus = frame["menu"].astype("string")
        codes, ids = pd.factorize(menus)
        if len(ids) > MAX_MENUS or (codes < 0).any():
            return None

        def h(col: str) -> Any:
            s = (frame[col].astype("string").fillna("") if col == "key" else
                 pd.to_numeric(frame[col], errors="coerce").astype("float64"))
            return pd.util.hash_pandas_object(s, index=False).to_numpy(dtype="uint64")

        options = np.zeros(len(frame), dtype="uint64")
        for col in ("key", "qty", "unit_cost"):
            options = (options << np.uint64(7)) ^ (options >> np.uint64(57)) ^ h(col)
        outcomes = (options << np.uint64(7)) ^ (options >> np.uint64(57)) ^ h("profit")
        known = np.isfinite(pd.to_numeric(frame["profit"], errors="coerce").astype("float64").to_numpy())

        def digest(values: Any, mask: Any = None) -> tuple:
            c, v = (codes, values) if mask is None else (codes[mask], values[mask])
            sums = np.zeros(len(ids), dtype="uint64")
            xors = np.zeros(len(ids), dtype="uint64")
            np.add.at(sums, c, v)
            np.bitwise_xor.at(xors, c, v)
            rot = (xors << np.uint64(_ROT)) | (xors >> np.uint64(64 - _ROT))
            return np.bincount(c, minlength=len(ids)), sums ^ rot

        n, o = digest(options)
        nl, d = digest(outcomes, known)
        return {"v": VERSION, "menus": {str(mid): f"{int(n[i])}.{int(o[i]):016x}.{int(nl[i])}.{int(d[i]):016x}"
                                        for i, mid in enumerate(ids)}}
    except Exception:
        return None


def _parts(v: Any) -> tuple | None:
    try:
        n, o, nl, d = str(v).split(".")
        return int(n), o, int(nl), d
    except (ValueError, TypeError):
        return None


def _revised(was: Any, now: Any) -> bool:
    """A menu's digests at fit time vs now: revised only when a count DROPPED, or a digest changed at the same count (an option's quantity or cost, or a known outcome, corrected)."""
    a, z = _parts(was), _parts(now)
    if not a or not z:
        return False
    (n0, o0, l0, d0), (n1, o1, l1, d1) = a, z
    return n1 < n0 or (n1 == n0 and o1 != o0) or l1 < l0 or (l1 == l0 and d1 != d0)


def profile_fingerprints(frame: Any, sales_path: Any = None) -> dict | None:
    out = history_fingerprints(frame)
    if out is None:
        return None
    try:
        import pandas as pd
        from .p34_build import batches

        if not {"key", "menu", "T"} <= set(frame.columns):
            return out
        lookup = frame[["key", "menu", "T"]].drop_duplicates().copy()
        lookup["key"] = lookup["key"].astype("string")
        if lookup["key"].duplicated().any():
            return out
        lookup = lookup.rename(columns={"T": "_decision_T"})
        pieces, count = [], 0
        if sales_path is not None:
            for chunk in batches(sales_path, 8192, ("key", "T", "qty", "price", "unit_fee")):
                count += len(chunk)
                if count > MAX_ROWS:
                    return out
                pieces.append(chunk)
        if not pieces:
            out["sales"] = {"v": VERSION, "menus": {}}
            return out
        sales = pd.concat(pieces, ignore_index=True)
        if not {"key", "T", "qty", "price"} <= set(sales.columns):
            return out
        sales["key"] = sales["key"].astype("string")
        sales = sales[pd.to_numeric(sales["T"], errors="coerce") < 0]
        sales = sales.merge(lookup, on="key", how="inner", validate="many_to_one")
        sales["profit"] = pd.to_numeric(sales["price"], errors="coerce")
        sales["unit_cost"] = pd.to_numeric(sales.get("unit_fee", pd.Series(0.0, index=sales.index)), errors="coerce")
        delay = pd.to_numeric(sales["T"], errors="coerce") - pd.to_numeric(sales["_decision_T"], errors="coerce")
        key_hash = pd.util.hash_pandas_object(sales["key"], index=False).astype("uint64")
        delay_hash = pd.util.hash_pandas_object(delay.astype("float64"), index=False).astype("uint64")
        sales["key"] = (key_hash ^ delay_hash).astype("string")
        out["sales"] = history_fingerprints(sales)
    except Exception:
        pass
    return out


def _profile(b: dict) -> dict:
    """The profile's totals for the files as they are now — {} when it is stale, failed or absent."""
    from . import db
    from .profile_child import file_sigs
    r = db.q1("SELECT sig, at, error FROM data_profile WHERE business_id=?", (b["id"],)) or {}
    sig = db.jload(r.get("sig"), None)
    if r.get("error") or not r.get("at") or sig != file_sigs(b["folder"]):
        return {}
    key = (r.get("at"), r.get("sig"))
    with _memo_lock:
        hit = _profiles.get(b["id"])
    if hit and hit[0] == key:
        return hit[1]
    t = db.q1("SELECT totals FROM data_profile WHERE business_id=? AND at=?", (b["id"], r.get("at"))) or {}
    out = {**_object(t.get("totals")), "_source_sig": sig, "_at": r.get("at")}
    with _memo_lock:
        if len(_profiles) > _MEMO_MAX:
            _profiles.clear()
        _profiles[b["id"]] = (key, out)
    return out


def capture(b: dict) -> dict | None:
    """Taken BEFORE a paid submission and kept in its existing recovery journal."""
    try:
        if not enabled():
            return None
        from . import labelling_basis
        p = _profile(b)
        return {"v": VERSION, "at": time.time(), "labelling": labelling_basis.fp(labelling_basis.cached(b)),
                "history": p.get("prediction_history"),
                "source_sig": p.get("_source_sig"),
                "counts": {k: p.get(k) for k in ("rows", "menus", "labelled")}}
    except Exception:
        return None


def for_submission(b: dict, context: dict, request: dict) -> dict | None:
    try:
        if not enabled():
            return None
        from . import db
        c = _object(request.get("context"))
        if c.get("role") == "reuse" or c.get("fallback"):
            cid = c.get("replaced") if c.get("fallback") else c.get("id")
            origin = db.q1("SELECT f.request FROM p34_contexts c JOIN fits f ON f.id=c.fit_id "
                           "WHERE c.id=? AND c.business_id=?", (cid, b["id"]))
            return _object((origin or {}).get("request")).get("prediction_basis")
        basis = _object(context.get("prediction_basis"))
        if basis.get("v") != VERSION:
            return None
        basis = {**basis}
        sent = _object(request.get("sent"))
        counts = _object(basis.get("counts"))
        if (request.get("window") or request.get("label_policy", "all") != "all" or request.get("label_blank")
                or request.get("risk")
                or sent.get("history_rows") != counts.get("rows")
                or sent.get("labeled_rows") != counts.get("labelled")
                or sent.get("prediction_source_sig") != basis.get("source_sig")):
            basis["history"] = None
        if request.get("label_policy", "all") != "all" or request.get("label_blank") or request.get("risk"):
            basis["labelling"] = None
        return basis
    except Exception:
        return None


def _evaluate(b: dict, f: dict) -> dict | None:
    from . import db, labelling_basis
    req = _object(f.get("request"))
    kept = _object(req.get("prediction_notice"))
    if kept.get("status") == "superseded" and isinstance(kept.get("text"), str) and kept.get("revision"):
        return kept
    if f.get("engine") in ("p34-mock", "local"):
        return None
    basis = _object(req.get("prediction_basis"))
    reasons, changes = [], {}
    old = basis.get("labelling")
    if old:
        new = labelling_basis.fp(labelling_basis.cached(b))
        if new and old != new:
            reasons.append("The rules used to reconstruct historical outcomes changed after this prediction.")
            changes["rules"] = new
    p = _profile(b)
    before = _object(basis.get("history"))
    after = _object(p.get("prediction_history"))
    if before.get("v") == after.get("v") == VERSION:
        a, z = _object(before.get("menus")), _object(after.get("menus"))
        changed = {k: z[k] for k in a.keys() & z.keys() if _revised(a[k], z[k])}
        if changed:
            reasons.append(f"Historical outcomes or costs were revised in {len(changed):,} "
                           f"menu{'s' if len(changed) != 1 else ''} used by this prediction.")
            changes["history"] = changed
        a, z = _object(before.get("sales")), _object(after.get("sales"))
        if a.get("v") == z.get("v") == VERSION:
            a, z = _object(a.get("menus")), _object(z.get("menus"))
            overlap = _object(before.get("menus")).keys() & _object(after.get("menus")).keys()
            changed = {k: z.get(k) for k in overlap if _revised(a.get(k) or EMPTY, z.get(k) or EMPTY)}
            if changed:
                reasons.append("The historical sales, exit timing or fees used by this prediction were revised.")
                changes["sales"] = changed
    if not basis and p and not req.get("window") and req.get("label_policy", "all") == "all" \
            and not req.get("label_blank") and not req.get("risk") \
            and _object(req.get("context")).get("role") != "reuse":
        sent = _object(req.get("sent"))
        was, now = sent.get("labeled_rows"), p.get("labelled")
        if (isinstance(was, int) and not isinstance(was, bool) and isinstance(now, int) and was > now >= 0
                and sent.get("history_rows") == p.get("rows") and sent.get("history_menus") == p.get("menus")):
            reasons.append(f"Supported historical outcome rows were corrected from {was:,} to {now:,} "
                           "after this prediction was calculated.")
            changes["labels"] = [was, now]
    if not reasons:
        return None
    return {"status": "superseded", "label": "Prediction uses earlier data", "revision": _digest(changes),
            "text": " ".join(reasons) + " This estimate has not been recalculated. You can keep using the existing "
                    "controls; recalculation is optional.", "at": time.time()}


def _view(b: dict, f: dict, notice: dict) -> dict:
    out = {k: notice[k] for k in ("status", "label", "text", "revision")}
    try:
        from . import db, prediction_recalculation
        ref = prediction_recalculation._ref(f["id"], notice)
        q = db.q1("SELECT id, status FROM tasks WHERE business_id=? AND ref=? AND category=? ORDER BY id DESC LIMIT 1",
                  (b["id"], ref, "prediction_recalculation"))
        if q and q["status"] == "open" and prediction_recalculation.enabled() \
                and prediction_recalculation.binding_current(b, f):
            out.update(question_id=q["id"], question_label="Review recalculation")
    except Exception:
        pass
    return out


def notice_for_fit(fid: Any, row: dict | None = None) -> dict | None:
    """Read-only UI enrichment."""
    try:
        if not enabled() or not isinstance(fid, str) or not fid:
            return None
        from . import db, labelling_basis
        if row is not None and row.get("id") == fid and isinstance(row.get("request"), (str, type(None))):
            head = {"business_id": row.get("business_id"), "n": len(row.get("request") or "")}
        else:
            row = None
            head = db.q1("SELECT business_id, length(request) AS n FROM fits WHERE id=?", (fid,))
        b = db.business(head["business_id"]) if head else None
        if not b:
            return None
        p = _profile(b)
        key = (head["n"], p.get("_at"), labelling_basis.fp(labelling_basis.cached(b)))
        with _memo_lock:
            hit = _notices.get(fid)
        if hit and hit[0] == key:
            n = hit[1]
        else:
            f = row or db.q1("SELECT id,business_id,engine,request FROM fits WHERE id=?", (fid,))
            if not f:
                return None
            n = _evaluate(b, f)
            with _memo_lock:
                if len(_notices) > _MEMO_MAX:
                    _notices.clear()
                _notices[fid] = (key, n)
        return _view(b, {"id": fid, "business_id": b["id"]}, n) if n else None
    except Exception:
        return None


def public_request(req: Any) -> Any:
    """A fit's request as the API returns it: without the per-menu baseline (`prediction_basis` — thousands of digests the page never reads; the notice is `prediction_notice`)."""
    if isinstance(req, dict) and "prediction_basis" in req:
        return {k: v for k, v in req.items() if k != "prediction_basis"}
    return req


def safe_notice(fid: Any, row: dict | None = None) -> dict | None:
    """Call-site boundary too: even an unexpected detector regression cannot hide a card."""
    try:
        return notice_for_fit(fid, row)
    except Exception:
        return None


def sync(b: dict) -> None:
    """Existing profile/label/tick hand-off."""
    try:
        if not enabled():
            return
        from . import db, menus
        with _lock:
            try:
                from . import prediction_recalculation
                prediction_recalculation.retire_stale(b)
            except Exception:
                pass
            m = menus.current(b["id"])
            fs = db.q("SELECT id,business_id,engine,request,menu_id,status FROM fits WHERE business_id=? "
                      "AND (menu_id=? OR id=(SELECT id FROM fits WHERE business_id=? AND status='done' "
                      "ORDER BY submitted_at DESC LIMIT 1)) ORDER BY submitted_at DESC LIMIT 50",
                      (b["id"], (m or {}).get("id"), b["id"]))
            for f in fs:
                try:
                    n = _evaluate(b, f)
                    if not n:
                        continue
                    if not _object(_object(f.get("request")).get("prediction_notice")):
                        db.x("UPDATE fits SET request=json_set(request,'$.prediction_notice',json(?)) "
                             "WHERE id=? AND json_valid(request) AND json_type(request)='object'",
                             (db.jdump(n), f["id"]))
                        try:
                            from . import events
                            for name in ("fits", "portfolios", "menus", "attempts", "tasks"):
                                events.state(b["id"], name)
                        except Exception:
                            pass
                    if f.get("status") == "done":
                        from . import prediction_recalculation
                        prediction_recalculation.offer(b, f, n)
                except Exception:
                    continue
    except Exception:
        pass
