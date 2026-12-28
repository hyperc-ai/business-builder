"""What a fit made here answers, in the form of P34's second version: one update, then final. It costs nothing."""
from __future__ import annotations

FREE = {"tokens_charged": 0, "tokens_charged_units": 0, "pricing_mode": "local"}
API = "v2"
LIVE = {"queued": "Waiting on this computer", "processing": "Calculating on this computer"}
ERRORS = {
    "insufficient_historical_data": "The history does not hold enough known outcomes for this model.",
    "historical_data_too_large": "This computer does not have enough free memory for a history of this size. Close other programs, or send "
                                 "less history, then try again.",
    "model_fit_failed": "The model on this computer stopped before it had an answer.",
    "fit_canceled": "This fit was stopped before it had an answer.",
}
ALWAYS = (
    "Calculated on this computer by Kintsugi 7. Nothing was sent anywhere.",
    "This model is new. It was tested on simulated markets, never on the real outcomes of its own orders. Its forecasts can be wrong.",
    "It knows only the outcomes in the tables. It does not work out what other sizes would have earned, and it does not read the sales table.",
    "It has no spending limit of its own. The amounts are what it would buy if the money were there.",
)


def ack(s: dict) -> dict:
    n = s["counts"]
    return {"api_version": API, "session_id": s["id"], "request_id": s["id"], "task_id": s["id"], "status": "queued", "model": s["model"],
            "more_expected": True, "poll": f"/v2/result/{s['id']}", "grounding_mode": "business_led", "parse_report": s["report"],
            "labeled_rows": n["labeled_rows"], "unlabeled_rows": n["unlabeled_rows"], "task_menu_rows": n["t0_rows"], "billing": FREE,
            **({"mock": True} if s["mock"] else {})}


def live(s: dict) -> dict:
    return {**_head(s), "status": s["status"], "more_expected": True, "update": 0, "detail": LIVE[s["status"]],
            "steps": [{"step": 1, "state": s["status"]}]}


def failed(s: dict) -> dict:
    code, words = s["error_code"], s.get("error") or ERRORS[s["error_code"]]
    return {**_head(s), "status": "failed", "more_expected": False, "update": 0, "final_reason": "stopped" if code == "fit_canceled" else "failed",
            "error_code": code, "error": words, "steps": [{"step": 1, "state": "failed", "error_code": code, "error": words}]}


def final(s: dict, rows: list[dict], bag: dict) -> dict:
    """`rows` and `bag` as the model gave them, the keys being the member's again."""
    c, why, at = s["correction"], bag.get("no_trade_reason"), s["updated_at"]
    menu = [{**r, "menu": 0, "T": 0, "added_in_update": 1 if r["qty"] else None} for r in rows]
    n, profit = sum(1 for r in rows if r["qty"]), bag.get("predicted_profit_sum")
    profit = float(sum(r["profit"] for r in rows if r["qty"])) if profit is None else profit
    steps = [{"step": 1, "state": "done", "update": 1, **({"no_trade_reason": why} if why else {})}]
    return {**_head(s), "status": "final", "more_expected": False, "update": 1, "updated_at": at, "finalized_at": at, "final_reason": "complete",
            "menu": menu, "n_selected": n, "predicted_profit_sum": profit, "summary": _summary(s, bag, n, profit),
            "updates": [{"update": 1, "at": at, "new_trades": n, "new_predicted_profit": profit, "confidence_correction_applied": True}],
            "confidence_correction": c, "confidence_sweep": bag.get("confidence_sweep") or [],
            "confidence_adjustment": {"requested": c, "effective": c, "effective_in_updates": [{"update": 1, "correction": c}],
                                      "applied_in_updates": [1], "not_applied_in_updates": [], "note": None},
            "steps": steps, "parse_report": s["report"],
            **({"mock": True, "mock_note": "Made-up numbers for a practice fit. No model looked at the menu."} if s["mock"] else {})}


def _head(s: dict) -> dict:
    return {"api_version": API, "session_id": s["id"], "model": s["model"], "billing": FREE}


def _summary(s: dict, bag: dict, n: int, profit: float) -> dict:
    report, fit = s["report"], bag.get("fit") or {}
    notes = [] if s["mock"] else list(ALWAYS)
    left = [(report.get("menus_rows_dropped_incomplete"), "had no key, menu, T, qty above 0 or unit_cost"),
            (report.get("menus_rows_dropped_unsettled"), "belong to menus that are not settled yet"),
            ((fit.get("rows") or 0) - (fit.get("rows_kept", fit.get("rows")) or 0), "were more than the model reads on this computer")]
    notes += [f"{int(k)} rows were left out: they {why}." for k, why in left if k]
    # (where a choice of the member's is not known its size is a guess of ours, and this sum counts the guesses too)
    usual = bag.get("usual_spend_per_date") if report.get("historically_chosen_rows") and not report.get("choices_added") else None
    return {"n_selected": n, "predicted_profit_sum": profit, "spend": bag.get("spend"), "usual_spend_per_date": usual,
            "no_trade_reason": bag.get("no_trade_reason"), "notes": notes, "inputs": bag.get("inputs"),
            "fit": {k: v for k, v in fit.items() if k != "usual_spend_per_date"} or None, "model": bag.get("model"), "weights": bag.get("weights"), "seconds": bag.get("seconds")}
