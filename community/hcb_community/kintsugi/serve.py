"""From two folders to one answer.

**Corrections.** Every request carries a confidence correction, -0.1 when nobody chose one. 0 is the level the model was judged at, and every
step of the grid is one charge on scenario losses (``decide.CHARGES``), so -0.1 trades somewhat more than the judged level. A correction
between two steps gets a charge between theirs. The nine portfolios are nested: more caution only drops orders or makes them smaller.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import torch

from . import decide, frame, kept
from .answer import answer, lines

LEVELS = dict(zip(decide.CORRECTIONS, decide.CHARGES))
DARING = decide.CORRECTIONS[0]                      # every order with a positive expectation, whatever the risk
DRAWS = 400


def suffix(correction: float) -> str:
    return str(int(round(100 * correction)))


def charge_of(correction: float) -> float:
    """The charge of any correction: LEVELS on the grid, in between a straight line, beyond it the outermost level."""
    c = sorted(LEVELS)
    return float(np.interp(correction, c, [LEVELS[k] for k in c]))


def fit(data_path, work, *, budget: int, seed: int = 0) -> dict:
    """Put the history into the folder ``work``, thinned where it is over the budget. Returns what was read."""
    return kept.pack(data_path, work, budget=budget, seed=seed)


def inputs(work, r: frame.Rows) -> dict:
    """What a reader of the result should know about the menu before trusting it."""
    import pyarrow.parquet as pq

    menu = set(pq.ParquetFile(Path(work) / "eval" / "X_unlabeled.parquet").schema_arrow.names)
    task = r.task[r.offer]
    blank = [n for n, col in zip(r.names, r.x[task].T) if n in menu and len(col) and not bool(torch.isfinite(col).any())]
    was = r.x[~task]
    blank = [n for n in blank if bool(torch.isfinite(was[:, r.names.index(n)]).any())]
    return dict(columns_missing_in_menu=sorted(set(r.names) - menu), columns_blank_in_menu=blank,
                menu_without_price=bool(int(task.sum()) and not bool(torch.isfinite(r.price[task]).any())),
                offers_without_a_valid_size=int(len(r.meta["unanswerable"])))


def spend(r: frame.Rows, asked: torch.Tensor, qty: torch.Tensor) -> float:
    """The money that the orders tie up: size times unit cost."""
    row = r.task[r.offer]
    want = qty[torch.searchsorted(asked, r.key[r.offer][row])]
    hit = (want > 0) & (r.qty[row] == want)
    cost = torch.full((len(asked),), torch.inf, dtype=torch.float64)
    cost.scatter_reduce_(0, torch.searchsorted(asked, r.key[r.offer][row][hit]), r.cost[row][hit].abs(), "amin")
    return float((torch.where(torch.isfinite(cost), cost, 0.0) * qty).sum())


def run(work, eval_path, networks: list, report: dict, *, correction: float, seed: int = 0) -> tuple[dict, dict]:
    """Answer the menu ``eval_path`` from the history in ``work``: the columns of the answer, one place per key, and what to say about it."""
    kept.menu(eval_path, work)
    r = frame.read_grounded(work, seed=seed)
    facts = inputs(work, r)
    a = answer(r, networks, draws=DRAWS, seed=seed)
    asked = torch.unique(torch.cat([r.key[r.task], r.meta["unanswerable"].long()]))
    none = torch.zeros(len(asked), dtype=torch.float64)
    grid, applied = {c: (none, none) for c in LEVELS}, (none, none)
    on = next((c for c in LEVELS if abs(c - correction) < 1e-9), None)
    if a is not None:
        chosen = lines(a, r)

        def level(chosen: dict, i: int) -> tuple[torch.Tensor, torch.Tensor]:
            place = torch.searchsorted(asked, chosen["key"])
            return tuple(torch.zeros(len(asked), dtype=torch.float64).index_add_(0, place, chosen[k][i]) for k in ("qty", "profit"))

        grid = {c: level(chosen, i) for i, c in enumerate(LEVELS)}
        if on is None:  # between two levels: chosen among the orders of the less careful one
            charge = charge_of(correction)
            below = tuple(c for c in decide.CHARGES if c < charge)
            applied = level(lines(a, r, below + (charge,)), len(below))
    if on is not None:
        applied = grid[on]
    out = dict(key=np.asarray(r.meta["keys"])[asked.numpy()], qty=applied[0].numpy(), profit=applied[1].numpy())
    for c in LEVELS:
        out[f"qty{suffix(c)}"], out[f"profit{suffix(c)}"] = grid[c][0].numpy(), grid[c][1].numpy()
    sweep = [dict(correction=c, applied=c == on, n_keys_positive=int(((q > 0) & (p > 0)).sum()), n_selected=int((q > 0).sum()),
                  total_predicted_profit=float(p.sum()), charge=LEVELS[c]) for c, (q, p) in grid.items()]
    n = int((applied[0] > 0).sum())
    if n:
        reason = None
    elif a is None and len(r.key[r.task]):
        reason = "abstained"  # too little is known at the date of this menu
    else:
        reason = "gate_below_threshold" if bool((grid[DARING][0] > 0).any()) else "no_active_candidate"
    return out, dict(n_keys=len(asked), n_selected=n, predicted_profit_sum=float(applied[1].sum()), no_trade_reason=reason,
                     confidence_correction=correction,
                     confidence_sweep=sweep, charge=charge_of(correction), spend=spend(r, asked, applied[0]),
                     usual_spend_per_date=report.get("usual_spend_per_date"), inputs=facts)
