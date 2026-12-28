"""What the test_core_p34_* files share: a stand-in for the model that reads its folders as strictly as the real one, made-up tables,
and the P34 of this computer running in the test's own process. No tests in this file."""
from __future__ import annotations

import json
import os
import pathlib
import time

MODEL = "test_core_p34_support:run_folder"
C = (-0.3, -0.2, -0.1, -0.05, 0, 0.05, 0.1, 0.2, 0.3)


class NotEnough(Exception):
    pass


def run_folder(data_dir, eval_dir, out_dir, *, correction=-0.1, budget=None, threads=None):
    """Buys the smallest size of every other key. FAKE_ENGINE makes it slow, or fail."""
    import pandas as pd
    mode = os.environ.get("FAKE_ENGINE", "")
    said = pathlib.Path(os.environ["FAKE_ENGINE_LOG"]) if os.environ.get("FAKE_ENGINE_LOG") else None
    if said:
        with open(said, "a", encoding="utf-8") as f:
            f.write(json.dumps({"pid": os.getpid(), "at": time.time(), "correction": correction, "folder": str(data_dir)}) + "\n")
    if mode == "crash":
        os._exit(9)
    if mode == "slow":
        (pathlib.Path(out_dir) / "copy.parquet").write_bytes(b"the member's history")
        time.sleep(60)
    if mode == "memory":
        raise MemoryError
    if mode == "broken":
        raise FileNotFoundError("weights/x.safetensors")
    if mode == "bug":
        raise ValueError("/a/path/of/this/computer")
    if mode == "few":
        raise NotEnough("Only 3 past offers have a known profit. The model needs 12.")
    parts = {}
    for name in ("labeled", "unlabeled"):
        if (data_dir / f"X_{name}.parquet").exists():
            x = pd.read_parquet(data_dir / f"X_{name}.parquet")
            side = [pd.read_parquet(data_dir / f"x_{name}_{what}.parquet") for what in ("keys", "dates")]
            meta = pd.read_parquet(data_dir / "metadata" / f"{name}_meta.parquet")
            assert {len(x)} == {len(s) for s in (*side, meta)} and list(x.columns[:3]) == ["qty", "lcogs", "price"] and (x["qty"] > 0).all()
            parts[name] = (x, *side, meta)
    assert (data_dir / "metadata" / "metadata.json").exists() and len(pd.read_parquet(data_dir / "y_labeled.parquet")) == len(parts["labeled"][0])
    menu, keys = pd.read_parquet(eval_dir / "X_unlabeled.parquet"), pd.read_parquet(eval_dir / "x_unlabeled_keys.parquet")["key"]
    date = pd.read_parquet(eval_dir / "x_unlabeled_dates.parquet")["date"]
    assert list(menu.columns) == list(parts["labeled"][0].columns) and keys.dtype == parts["labeled"][1]["key"].dtype
    assert set(date) == {max(p[2]["date"].max() for p in parts.values()) + 1}
    rows, spend = [], 0.0
    for i, (k, g) in enumerate(menu.assign(key=keys).groupby("key")):
        r = g.sort_values("qty").iloc[0]
        buy = i % 2 == 0 and mode != "hold"
        q, p = (float(r["qty"]), 7.5) if buy else (0.0, 0.0)
        spend += q * r["lcogs"]
        rows.append({"key": k, "qty": q, "profit": p, **{f"{what}{round(c * 100)}": v for c in C for what, v in (("qty", q), ("profit", p))}})
    n = sum(1 for r in rows if r["qty"])
    return rows, {"n_keys": len(rows), "n_selected": n, "predicted_profit_sum": 7.5 * n, "spend": spend, "usual_spend_per_date": 5.0,
                  "no_trade_reason": "gate_below_threshold" if mode == "hold" else None, "confidence_correction": correction,
                  "confidence_sweep": [{"correction": c, "threshold": None, "applied": c == correction, "n_keys_positive": n, "n_selected": n,
                                        "total_predicted_profit": 7.5 * n} for c in C],
                  "confidence_thresh_calibrated": None, "confidence_thresh_effective": None, "fit": {"rows": 100, "rows_kept": 90, "usual_spend_per_date": 5.0}, "model": "fake"}


# ---------------------------------------------------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------------------------------------------------

def tables(n: int = 120, extra: int = 0, **menu):
    """(the history, today's menu, the sales): `n` offers of the past, one in three with a loss, `extra` columns that do not compress."""
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(7)
    past = pd.DataFrame({"key": [f"k{i % 40}" for i in range(n)], "menu": [1 + i // 40 for i in range(n)], "T": [float(i // 40 - max(40, n // 40 + 2)) for i in range(n)],
                         "qty": 1, "unit_cost": 5.0, "unit_price": 9.0, "historically_chosen": [int(i % 4 == 0) for i in range(n)],
                         "profit": [2.0 - i % 3 * 2 for i in range(n)], "size": [i % 7 for i in range(n)]})
    for i in range(extra):
        past[f"f{i}"] = rng.random(n)
    now = past.head(10).assign(menu=0, T=0.0, profit=None, historically_chosen=None, **menu)
    sales = pd.DataFrame({"key": past["key"], "T": past["T"], "qty": 1, "price": 9.0})
    return past, now, sales


def packed(df) -> str:
    import base64
    import io
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return base64.b64encode(buf.getvalue()).decode()


def request(past, now, sales, **more) -> dict:
    import pandas as pd
    return {"menus": packed(pd.concat([past, now], ignore_index=True)), "sales": packed(sales), "business_description": "Lenses.",
            "grounding_mode": "business_led", "confidence_correction": -0.1, **more}


# ---------------------------------------------------------------------------------------------------------------------
# the P34 of this computer, in this process
# ---------------------------------------------------------------------------------------------------------------------

class Here:
    """Its address and its key, as the app has them."""

    def __init__(self, folder: pathlib.Path):
        import httpx
        from hcb_community import gateway, shared
        self.folder = folder
        self.url = gateway.address("p34")
        self.key = shared.gateway_secrets()["p34"]
        self.http = httpx.Client(base_url=self.url, headers={"Authorization": f"Bearer {self.key}"}, timeout=60, trust_env=False)

    def fit(self, *made, **more):
        return self.http.post("/v2/fit", json=request(*(made or tables()), **more))

    def result(self, sid: str) -> dict:
        return self.http.get(f"/v2/result/{sid}").raise_for_status().json()

    def ended(self, sid: str, seconds: float = 40) -> dict:
        from test_core_support import until
        return until(lambda: (d := self.result(sid))["status"] in ("final", "failed") and d, seconds)

    def left(self) -> list[str]:
        """What lies in its folder."""
        root = self.folder / "community" / "p34"
        return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() and not p.name.startswith("last-"))


def running(monkeypatch, folder: pathlib.Path, start: bool = True):
    """The gateway and the local P34 in this process, with the stand-in for the model. A generator for a fixture."""
    from hcb_community import gateway, shared
    from hcb_community.p34_local import service
    monkeypatch.setattr(service, "MODEL", MODEL)
    monkeypatch.setattr(service, "_missing", lambda: None)
    monkeypatch.setenv("PYTHONPATH", str(pathlib.Path(__file__).parent))
    shared.set_home(folder)
    service._s.update(missing=None, failed=None, queue=[], stopping=False)
    gateway.start(gateway.bind(0))
    try:
        if start:
            service.start()
        yield Here(folder)
    finally:
        service.stop()
        gateway.stop()
        service._s.update(missing=None, failed=None, queue=[], stopping=False)
        shared.set_home(None)
