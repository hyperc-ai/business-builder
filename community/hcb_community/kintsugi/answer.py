"""The networks applied to one request: scenarios of every size of every task offer, and orders.

    a = answer(rows, networks)     # rows: frame.Rows
    lines(a, rows)                 # at each of the nine corrections: which size of which offer to order

A task menu may be far wider than anything seen in training. It is read in pieces of the trained size, each beside the same
history; the pieces share the common shocks, so the scenarios of the whole menu still belong together.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import torch
from torch import Tensor

from . import batch, decide
from .frame import Rows
from .model import Kintsugi, scenarios
from .sheet import DAYS, NEVER, Sheet, build

PIECE = 160
DENSE = 100_000  # offers times sizes. A larger menu is answered ``SLICE`` sizes at a time and kept without its holes: some offers may have
                 # thousands of sizes
SLICE = 128
TOGETHER = 8  # pieces in one batch
RARE = 0.03  # a size reported this much more rarely than offers like this one were reported at their usual size is not ordered


def pieces(s: Sheet, limit: int = PIECE, seed: int = 0) -> tuple[list[dict], list[Tensor]]:
    """The sheet cut into packed sheets of at most ``limit`` task offers each, and which task offers each one holds."""
    p = batch.pack(s)
    past = int((s.kind != 2).sum())
    t = len(s.kind) - past
    n = max(1, -(-t // limit))
    order = torch.randperm(t, generator=torch.Generator().manual_seed(seed)) if n > 1 else torch.arange(t)
    parts = [order[i::n].sort().values for i in range(n)]
    out = []
    for part in parts:
        at = torch.cat([torch.arange(past), past + part])
        d = dict(p)
        for k in ("kind", "z", "where", "bin", "day", "exists", "feat", "seen", "origin"):
            d[k] = p[k][at]
        for k in ("ask_exists", "ask_feat"):
            d[k] = p[k][part]
        out.append(d)
    return out, parts


@dataclass
class Answer:
    draws: Tensor     # (S, T, A) money; (S, M) where ``slot`` says which column is which option
    exists: Tensor    # (T, A) sizes that may be ordered
    row: Tensor       # (T, A) row of the request, -1 = none
    capital: Tensor   # (T, A)
    slot: Tensor | None = None  # (T, A) column of ``draws``, -1 = no such size

    def mean(self) -> Tensor:
        """(T, A) expected money."""
        m = self.draws.mean(0)
        return m if self.slot is None else torch.where(self.slot >= 0, m[self.slot.clamp(min=0)], 0.0)

    def orders(self, charges=decide.CHARGES) -> Tensor:
        """(charges, T) size index per offer, -1 = no order."""
        return decide.levels(self.draws, self.exists, charges, slot=self.slot)


def allowed(s: Sheet) -> Tensor:
    """(T, A) sizes that may be ordered. A size that no past offer of the request lists is not judged."""
    return s.ask_exists & (s.ask_feat[..., 14] >= 2 * math.log(RARE) / -math.log(NEVER))  # the scale of ``sheet.rare``


@torch.no_grad()
def answer_sheet(s: Sheet, models: list[Kintsugi], *, draws: int = 400, seed: int = 0) -> Answer:
    parts, where = pieces(s, seed=seed)
    t, a = s.ask_exists.shape
    each, wide, slot = max(1, draws // len(models)), t * a > DENSE, None
    together = 1 if wide else TOGETHER
    if wide:
        slot = torch.full((t, a), -1)
        slot[s.ask_exists] = torch.arange(int(s.ask_exists.sum()))
    out = torch.zeros(each * len(models), *((int(s.ask_exists.sum()),) if wide else (t, a)))
    gen = torch.Generator().manual_seed(seed + 1)
    capital = s.ask_capital.float()
    # every shock is a shuffled set of evenly spaced normal quantiles: 400 of them place an expected loss as well as 1,600 independent draws do
    even = torch.special.ndtri((torch.arange(each, dtype=torch.float64) + 0.5) / each).float()
    rn = lambda one, n, *k: even[torch.rand(one, n, *k, generator=gen).argsort(1)]  # noqa: E731
    for i, m in enumerate(models):
        luck = dict(level=rn(1, each), date=rn(1, each, DAYS), common=rn(1, each, m.c.common))  # the whole menu lives through the same ones. (`date` is drawn only to keep the draws after it)
        own = rn(1, each, t)
        for j in range(0, len(parts), together):
            x = batch.collate(parts[j: j + together], seed=seed)
            x["code"] = x["code"][:1].expand_as(x["code"])  # the same request, the same names for its columns
            o = m(x, slices=SLICE if wide else 0)
            if wide:
                at = where[j]
                for lo, who, one in o["ask"]:
                    of = at[who]
                    g = scenarios(one, o["level"], each, luck | dict(own=own[:, :, of]))[0]
                    to = slot[of, lo: lo + g.shape[2]]
                    out[i * each: (i + 1) * each, to[to >= 0]] = (torch.sinh(g) * s.scale * capital[of, lo: lo + g.shape[2]][None])[:, to >= 0]
                continue
            for b, at in enumerate(where[j: j + together]):
                n = len(at)
                one = {k: v[b: b + 1, :n] for k, v in o["ask"].items()}
                g = scenarios(one, o["level"][b: b + 1], each,
                              luck | dict(own=own[:, :, at]))[0]
                w = g.shape[2]
                out[i * each: (i + 1) * each, at, :w] = torch.sinh(g) * s.scale * capital[at, :w][None]
    return Answer(out, allowed(s), s.ask_row, capital, slot)


def answer(r: Rows, models: list[Kintsugi], *, draws: int = 400, seed: int = 0) -> Answer | None:
    """None when too little is known at the date of the menu."""
    s = build(r, seed=seed)
    return None if s is None else answer_sheet(s, models, draws=draws, seed=seed)


def lines(a: Answer, r: Rows, charges=decide.CHARGES) -> dict[str, Tensor]:
    """Per level and task offer: size, stated profit, and the key."""
    pick = a.orders(charges)
    row = torch.where(pick >= 0, a.row.gather(1, pick.clamp(min=0).T).T, -1)
    mean = a.mean().double()
    profit = torch.where(pick >= 0, mean.gather(1, pick.clamp(min=0).T).T, 0.0)
    qty = torch.where(row >= 0, r.qty[row.clamp(min=0)], 0.0)
    return dict(key=r.key[r.task], qty=qty, profit=profit)
