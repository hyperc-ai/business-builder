from __future__ import annotations

import json
import pathlib
import time
import uuid
from typing import Any

from . import db, events, p34

DISCLAIMER = ("Local naive model (XGBoost regressor over labelled trades, no menu usage). "
              "Not P34: no refusal calibration, no portfolio sizing, no grounding. Register to use P34.")


def _features(df: pd.DataFrame, feats: list[str]) -> np.ndarray:
    import pandas as pd
    x = pd.DataFrame(index=df.index)
    for c in feats:
        x[c] = pd.to_numeric(df.get(c), errors="coerce")
    if {"unit_price", "unit_cost"} <= set(df.columns):
        x["_margin"] = pd.to_numeric(df["unit_price"], errors="coerce") - pd.to_numeric(df["unit_cost"], errors="coerce")
        if "qty" in df.columns:
            x["_qty_margin"] = x["_margin"] * pd.to_numeric(df["qty"], errors="coerce")
    return x.to_numpy(dtype=float)


def _model():
    try:
        from xgboost import XGBRegressor
        return XGBRegressor(n_estimators=300, max_depth=5, learning_rate=0.05, subsample=0.9,
                            colsample_bytree=0.9, n_jobs=2), "xgboost"
    except ImportError:
        pass
    try:
        from sklearn.ensemble import HistGradientBoostingRegressor
        return HistGradientBoostingRegressor(max_iter=300, learning_rate=0.05), "sklearn-hgb"
    except ImportError:
        return None, "least-squares"


def fit_predict(folder: str | pathlib.Path, window: dict | None = None, policy: str | None = None,
                blank: Any = None, risk: Any = None) -> dict:
    import numpy as np
    import pandas as pd
    for name in ("menus", "current_menu"):
        why = p34.eager_refusal(p34.table_path(folder, name))
        if why:
            raise p34.TableTooBig(f"the local model trains in the app process — {why}")
    menus = p34.load(folder, "menus")
    cut = None
    if risk:
        from . import risk_cut
        cut = risk_cut.Cut(risk, folder)
        if cut.active and cut.refs and menus is not None:
            cut.ref_menus(menus)
        cut = cut if cut.active else None
    menus = p34.window_history(menus, window)
    cur = p34.load(folder, "current_menu")
    if menus is None:
        raise ValueError("data/menus is missing")
    if cur is None:
        task = (menus.get("T") == 0) & (menus.get("menu") == 0)
        cur, menus = menus[task], menus[~task]
    blank = p34.norm_blank(blank)
    menus, _ = p34.label_request(menus, None, policy, None, blank, **({"risk": cut} if cut is not None else {}))
    cur = cur.drop(columns=[c for c in p34.LABEL_COLS if c in cur.columns])
    hist = menus[menus["profit"].notna()] if "profit" in menus.columns else menus.iloc[0:0]
    if len(hist) < 20:
        raise ValueError(f"only {len(hist)} labelled historical rows; the local model needs at least 20"
                         + (" (the member's outcome policy sends observed, calculated and our own outcomes only)"
                            if p34.norm_policy(policy) != "all" else "")
                         + (f" (the member leaves the outcomes of {', '.join(blank)} blank)" if blank else "")
                         + (f" (the member's risk settings leave outcomes out: {cut.stats['words']})"
                            if cut is not None else ""))
    base = ["qty", "unit_cost", "unit_price"]
    feats = [c for c in hist.columns if c not in p34.NOT_FEATURES
             and pd.api.types.is_numeric_dtype(hist[c]) and c in cur.columns]
    cols = [c for c in base if c in hist.columns] + feats
    X, y = _features(hist, cols), pd.to_numeric(hist["profit"], errors="coerce").to_numpy(dtype=float)
    Xc = _features(cur, cols)
    model, kind = _model()
    if model is not None:
        model.fit(np.nan_to_num(X) if kind == "least-squares" else X, y)
        pred = model.predict(Xc)
    else:
        A = np.c_[np.nan_to_num(X), np.ones(len(X))]
        w, *_ = np.linalg.lstsq(A, y, rcond=None)
        pred = np.c_[np.nan_to_num(Xc), np.ones(len(Xc))] @ w
    cur = cur.assign(_pred=pred)
    rows = []
    for key, g in cur.groupby("key", sort=False):
        best = g.loc[g["_pred"].idxmax()]
        qty = float(best["qty"]) if best["_pred"] > 0 else 0.0
        rows.append({"key": key, "menu": 0, "T": 0, "qty": qty, "profit": float(best["_pred"]) if qty else 0.0})
    sel = [r for r in rows if r["qty"] > 0]
    return {"status": "done", "menu": rows, "n_selected": len(sel),
            "predicted_profit_sum": float(sum(r["profit"] for r in sel)),
            "summary": f"{DISCLAIMER} Trained {kind} on {len(hist)} labelled rows with {len(cols)} columns.",
            "engine": "local", "model": kind}


def run_local_fit(b: dict, run_id: str | None = None, *, created_by: str = "supervisor",
                  window: dict | None = None, policy: str | None = None, blank: Any = None,
                  risk: Any = None) -> dict:
    fid = f"local-{uuid.uuid4().hex[:10]}"
    t = time.time()
    window = p34.resolve_window(b["folder"], p34.window_of(b) if window is None else p34.norm_window(window),
                                p34.horizon_of(b))
    policy = p34.policy_of(b) if policy is None else p34.norm_policy(policy)
    blank = p34.blank_of(b) if blank is None else p34.norm_blank(blank)
    risk = p34._risk_arg(b, risk)
    db.insert("fits", {"id": fid, "business_id": b["id"], "engine": "local", "model": "local-naive",
                       "status": "processing", "submitted_at": t, "updated_at": t, "run_id": run_id,
                       "request": db.jdump({"window": window, **({"label_policy": policy} if policy != "all" else {}),
                                            **({"label_blank": blank} if blank else {}),
                                            **({"risk": risk} if risk else {})})})
    from . import attempts
    attempts.on_fit_submitted(b, fid, params={"engine": "local", "model": "local-naive", "confidence_correction": None,
                                              "mock": False, "window": window, "label_policy": policy,
                                              **({"label_blank": blank} if blank else {}),
                                              **({"risk": risk} if risk else {})},
                              created_by=created_by, run_id=run_id)
    events.state(b["id"], "fits")
    try:
        res = fit_predict(b["folder"], window, policy, blank, **({"risk": risk} if risk else {}))
    except Exception as e:
        db.update("fits", "id", fid, {"status": "failed", "feedback": str(e), "error_code": "local_model_failed",
                                      "updated_at": time.time()})
        events.state(b["id"], "fits")
        return {"session_id": fid, "status": "failed", "feedback": str(e)}
    db.update("fits", "id", fid, {"status": "done", "result": json.dumps(res, default=str), "updated_at": time.time()})
    fdir = pathlib.Path(b["folder"]) / "fits" / fid
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "result.json").write_text(json.dumps(res, indent=1, default=str))
    events.emit("system", f"Local model scored the current menu: {res['n_selected']} selected. {DISCLAIMER}",
                business_id=b["id"], run_id=run_id)
    events.state(b["id"], "fits")
    return {"session_id": fid, "status": "done", **{k: res[k] for k in ("n_selected", "predicted_profit_sum")}}
