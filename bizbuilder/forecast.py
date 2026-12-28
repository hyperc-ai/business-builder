from __future__ import annotations

import threading
import time
from typing import Any

from . import goods_check, ram

LEVELS = [0.1, 0.5, 0.9]
WAIT_S = 240.0
ALL_S = 600.0
READ_WAIT_S, READ_S = 120.0, 240.0
SHOWN = 10
CALL_S = 130.0

WORDS = {
    "none": "P34 does not offer forecasts yet: go on without it",
    "busy": "the models are busy or away: go on without it, or ask again later (nothing waits for a forecast)",
    "one": "a forecast of this business is running: one at a time",
    "memory": "there is no memory to read the table with now: go on without it, or ask again later",
    "part": "only {n} of the {asked} rows were forecast, a random sample: ask for the rest in smaller files",
    "unread": "{n} values of {target} are no number, though nearly all others are: look at these first",
    "fits": "{inside} of the values lie in the range that should hold 80%",
    "note": ("A look at your data: check these rows at their source. A forecast is a guess: never write one into a table "
             "P34 gets (history, today's menu, sales), and take no price, outcome or trade from it. P34 makes its own "
             "predictions from these tables."),
}

_lock = threading.Lock()
_running: set[str] = set()


class Refused(ValueError):
    """What the robot reads: the command cannot be answered, and why."""


class Later(Refused):
    """Not now, and nothing is wrong with the command."""


def _ask(body: dict, end: float) -> dict:
    """One call."""
    import httpx
    from . import outbound, p34
    until = min(time.time() + WAIT_S, end)
    while True:
        try:
            r = outbound.request("POST", f"{p34.base_url(p34.API_V1)}/tabular/forecast", json=body, headers=p34._headers(),
                                 timeout=CALL_S)
        except httpx.TransportError:
            r = None
        try:
            doc = r.json() if r is not None else {}
        except ValueError:
            doc = {}
        detail = doc.get("detail") if isinstance(doc, dict) else None
        code, said = (detail.get("code"), detail.get("message")) if isinstance(detail, dict) else ("", detail)
        if r is not None and r.status_code < 400:
            return doc
        if r is not None and (code == "tabular_off" or r.status_code in (404, 405)):
            raise Later(WORDS["none"])
        if r is not None and r.status_code not in (429, 500, 502, 503, 504):
            raise Refused(f"P34 answered {r.status_code}: {said or 'no detail'}"[:300])
        wait = (r.headers.get("Retry-After") or "") if r is not None else ""
        wait = float(wait) if wait.isdigit() else 15.0
        if time.time() + wait > until:
            raise Later(str(said) if code == "tabular_busy" and r.status_code == 429 else WORDS["busy"])
        time.sleep(wait)


def run(b: dict, job: dict) -> dict:
    bid = str(b["id"])
    why = goods_check.available_key()
    if why:
        raise Refused(why)
    with _lock:
        if bid in _running:
            raise Later(WORDS["one"])
        _running.add(bid)
    try:
        t0 = time.time()
        try:
            got = goods_check.child(bid, "forecast_child", "forecast-rows", {**job, "folder": str(b["folder"])},
                                    [{"file": job.get("file")}, {"file": job.get("ask")}], wait=READ_WAIT_S,
                                    timeout=READ_S)
        except (ram.AdmissionFailure, ram.Stopped):
            raise Later(WORDS["memory"]) from None
        except (RuntimeError, ValueError) as e:
            raise Refused(str(e)) from None
        said, model, learned, kinds = [], "", 0, set()
        for c in got["calls"]:
            r = _ask({"learn": got["learns"][c["learn"]], "ask": c["ask"], "target": job["target"], "levels": LEVELS,
                      "draws": 2}, t0 + ALL_S)
            model, learned = r.get("model"), max(learned, int(r.get("learned_from") or 0))
            known, classes = c["actual"] or [None] * len(c["at"]), r.get("classes")
            if classes:
                kinds.update(classes, (v for v in known if v is not None))
                said += [(at, a, dict(zip(classes, map(float, q)))) for at, a, q in zip(c["at"], known, r["probability"])]
            else:
                said += [(at, a, list(map(float, q))) for at, a, q in zip(c["at"], known, r["quantiles"])]
        names = sorted(kinds)
        rows = [[at, a, *([q.get(k, 0.0) for k in names] if names else q)] for at, a, q in sorted(said, key=lambda v: v[0])]
        out = {"target": job["target"], "by": got["by"], **({"left_out": got["left_out"]} if got["left_out"] else {}),
               "model": model, "learned_from": learned, "table_rows": got["total"], "known_rows": got["known"],
               "forecast_rows": len(rows), "columns": ["row", "actual", *(names or ["low", "middle", "high"])], "rows": rows,
               "seconds": round(time.time() - t0, 1)}
        if got["unread_rows"]:
            out.update(unread=[{"row": at, "value": v} for at, v in got["unread"]],
                       unread_note=WORDS["unread"].format(n=f"{got['unread_rows']:,}", target=job["target"]))
        if not job.get("ask"):
            out.update(_surprises(rows, names))
        elif got["asked"] > len(rows):
            out["part"] = WORDS["part"].format(n=f"{len(rows):,}", asked=f"{got['asked']:,}")
        return {**out, "note": WORDS["note"]}
    finally:
        with _lock:
            _running.discard(bid)


def _surprises(rows: list[list], kinds: list[str]) -> dict:
    """The rows that fit the others least: outside the range, by how many times its half width; or a class the model gave the least probability."""
    if kinds:
        far = sorted(rows, key=lambda v: v[2 + kinds.index(v[1])])[:SHOWN]
        right = sum(kinds[max(range(len(kinds)), key=lambda i: v[2 + i])] == v[1] for v in rows)
        return {"right": f"{right / max(1, len(rows)):.0%}", "least_expected": [
            {"row": v[0], "actual": v[1], "probability": round(v[2 + kinds.index(v[1])], 4)} for v in far]}
    def out_by(v: list) -> float:
        _at, a, low, mid, high = v
        edge = high if a > mid else low
        return abs(a - mid) / max(abs(edge - mid), 1e-9 * max(1.0, abs(mid)))
    far = [v for v in sorted(rows, key=out_by, reverse=True) if out_by(v) > 1][:SHOWN]
    inside = sum(v[2] <= v[1] <= v[4] for v in rows) / max(1, len(rows))
    return {"inside": WORDS["fits"].format(inside=f"{inside:.0%}"), "least_expected": [
        {"row": v[0], "actual": v[1], "low": round(v[2], 6), "middle": round(v[3], 6), "high": round(v[4], 6),
         "times_out": round(out_by(v), 1)} for v in far]}


def _cmd_forecast(ctx: dict, body: Any) -> dict:
    from .agent_api import Bad, Temporary, _b, _emit
    body = body if isinstance(body, dict) else {}
    job = {k: body.get(k) for k in ("file", "ask", "target", "by", "where", "rows") if body.get(k)}
    if not isinstance(job.get("file"), str) or not isinstance(job.get("target"), str):
        raise Bad("name the table and --target, the column to forecast")
    try:
        out = run(_b(ctx), job)
    except Later as e:
        raise Temporary(str(e)) from None
    except Refused as e:
        raise Bad(str(e)) from None
    _emit(ctx, "tool", f"forecast: {job['target']} of {job['file']}, {out['forecast_rows']:,} rows in {out['seconds']} s"
          + (f" — {out['inside']}" if out.get("inside") else ""))
    return out


def register_agent_commands() -> None:
    """`hcb forecast` (app.py calls it once)."""
    from .agent_api import handler
    handler("forecast")(_cmd_forecast)
