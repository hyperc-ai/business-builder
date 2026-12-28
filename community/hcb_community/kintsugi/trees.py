"""Batched gradient boosting of symmetric trees.

One call fits ``M`` models at once on the same rows. The models differ only in their row weights and their column
masks, so a held-out fold or a time window is one more row of a weight matrix.

Columns are cut at quantiles of the history and compared by order only. A column may be rescaled, shifted or passed through any increasing
function without changing one split. A missing value has a bin of its own, below every number.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import torch
from torch import Tensor

LOGISTIC, HUBER = 1, 2


@dataclass(frozen=True)
class Bins:
    """Cut points of each column, taken from reference rows."""

    edges: Tensor  # (F, B - 2) ascending, padded with +inf

    @property
    def count(self) -> int:
        return self.edges.shape[1] + 2

    def code(self, x: Tensor) -> Tensor:
        """Bin of every cell: 0 is missing, 1.. are the intervals."""
        out = torch.searchsorted(self.edges, x.T.contiguous(), right=False) + 1
        return torch.where(torch.isfinite(x.T), out, torch.zeros_like(out)).T.to(torch.uint8)


def make_bins(x: Tensor, count: int = 32, max_rows: int = 100_000) -> Bins:
    """Quantile cut points that are themselves data values, so any increasing map keeps the coding."""
    if len(x) > max_rows:
        x = x[torch.linspace(0, len(x) - 1, max_rows).long()]
    n, f = x.shape
    k = count - 2
    order = torch.where(torch.isfinite(x), x, torch.full_like(x, float("inf"))).sort(0).values
    have = torch.isfinite(order).sum(0)
    q = (torch.arange(1, k + 1)[:, None] * have[None, :]) // (k + 1)
    edges = order.gather(0, q.clamp(max=max(n - 1, 0)))
    distinct = torch.cat([torch.ones(1, f, dtype=torch.bool), edges[1:] > edges[:-1]])
    # the largest value never separates anything: "x <= max" holds for every row
    top = torch.where(have > 0, order.gather(0, (have - 1).clamp(min=0)[None, :]), torch.full_like(order[:1], float("inf")))
    distinct &= edges < top
    edges = torch.where(distinct, edges, torch.full_like(edges, float("inf"))).sort(0).values
    # a column that is almost always at its maximum still gets the one cut that sets the rare lower values apart
    below = torch.where(torch.isfinite(order) & (order < top), order, torch.full_like(order, -float("inf"))).max(0).values
    edges[0] = torch.where(torch.isinf(edges[0]) & torch.isfinite(below), below, edges[0])
    return Bins(edges.T.contiguous())


@dataclass
class Forest:
    """Splits and leaf values of M boosted models over R rounds."""

    base: Tensor  # (M,)
    feature: Tensor  # (R, D, M)
    cut: Tensor  # (R, D, M): goes right when the code is above it
    value: Tensor  # (R, M, 2**D)
    loss: int  # LOGISTIC or HUBER

    def part(self, models: Tensor) -> "Forest":
        return Forest(self.base[models], self.feature[:, :, models], self.cut[:, :, models], self.value[:, models], self.loss)

    def raw(self, code: Tensor) -> Tensor:
        """Additive score of every row under every model, (M, N)."""
        rounds, depth, m = self.feature.shape
        chunk = max(1024, 20_000_000 // m)
        out = []
        for part in code.split(chunk):
            score = self.base[:, None].expand(m, len(part)).clone()
            part = part.to(torch.int16)
            for r in range(rounds):
                leaf = torch.zeros(m, len(part), dtype=torch.long)
                for d in range(depth):
                    leaf = leaf * 2 + (part[:, self.feature[r, d]] > self.cut[r, d]).T
                score += self.value[r].gather(1, leaf)
            out.append(score)
        return torch.cat(out, 1)

    def predict(self, code: Tensor) -> Tensor:
        s = self.raw(code)
        return torch.sigmoid(s) if self.loss == LOGISTIC else s


def add_up(sub: np.ndarray, leaf: np.ndarray, g: np.ndarray, h: np.ndarray, leaves: int, bins: int, out: np.ndarray) -> None:
    """Per model, first child of every leaf, column and cut: the sums of g and h over the rows that go left.
    ``out``: (2, M, leaves / 2, C * (bins - 1)). The sums are made in double precision, row by row: a sum in another order can
    end in another split."""
    c, half = sub.shape[1], max(1, leaves // 2)
    columns = np.ascontiguousarray(sub.T)
    sums = np.empty((2, c, half * bins))
    for m in range(len(g)):
        at = np.flatnonzero((h[m] >= 1e-9) & (leaf[m] & 1 == 0))  # not the rows of another fold, and no second children
        first, gm, hm = (leaf[m][at] >> 1) * bins, g[m][at].astype(np.float64), h[m][at].astype(np.float64)
        for j in range(c):
            cell = first + columns[j][at]
            sums[0, j], sums[1, j] = np.bincount(cell, gm, half * bins), np.bincount(cell, hm, half * bins)
        left = np.cumsum(sums.reshape(2, c, half, bins), 3)[..., :-1]
        out[:, m] = left.transpose(0, 2, 1, 3).reshape(2, half, -1)


def tally(code: np.ndarray, w: np.ndarray, v: np.ndarray, bins: int, out: np.ndarray) -> None:
    """Per set of rows, column and bin: the sums of w and of v. ``out``: (2, S, C, bins)."""
    columns = np.ascontiguousarray(code.T)
    for s in range(len(w)):
        at = np.flatnonzero(w[s] > 0)
        for j in range(len(columns)):
            cell = columns[j][at]
            for k, x in enumerate((w, v)):
                out[k, s, j] = np.bincount(cell, x[s][at], bins)


@torch.no_grad()
def boost(
    code: Tensor,
    target: Tensor,
    weight: Tensor,
    *,
    bins: int,
    loss: int,
    rounds: int,
    depth: int,
    rate: float,
    l2: float,
    min_weight: float,
    colsample: float,
    max_columns: int,
    always: tuple[int, ...],
    allowed: Tensor,
    support: Tensor,
    huber: float = 1.0,
    seed: int = 0,
) -> Forest:
    """Fit M boosted models. ``target`` is (N,), ``weight`` is (M, N).

    ``always`` columns enter every round (the quantity must always be available to a split).
    ``allowed`` (M, F) switches columns off per model. ``support`` (M,) is the number of independent
    observations behind the weights (offers, not sizes of offers); ``min_weight`` and ``l2`` count those.
    """
    m, n = weight.shape
    f = code.shape[1]
    w = weight.to(torch.float32)
    # weights are relative: the effective number of rows stays what min_weight and l2 refer to
    total = w.sum(1).clamp(min=1e-12)
    eff = support.to(w)
    w = w * (eff / total)[:, None]
    y = target.to(torch.float32).expand(m, n)
    mean = (w * y).sum(1) / w.sum(1).clamp(min=1e-12)
    p0 = mean.clamp(1e-4, 1 - 1e-4)
    base = torch.log(p0 / (1 - p0)) if loss == LOGISTIC else mean
    score = base[:, None].expand(m, n).clone()

    gen = torch.Generator().manual_seed(seed)
    free = torch.tensor([i for i in range(f) if i not in always], dtype=torch.long)
    take = min(max(1, int(round(colsample * len(free)))), max(1, max_columns - len(always)))
    cuts = bins - 1
    model_chunk = max(1, 400_000_000 // max(1, n * 4 * 2**depth))

    feats, cutps, values = [], [], []
    fixed = torch.tensor(always, dtype=torch.long)
    draws = torch.stack([torch.cat([fixed, free[torch.randperm(len(free), generator=gen)[:take]]]) for _ in range(rounds)])
    for cols in draws.unbind(0):
        if loss == LOGISTIC:
            prob = torch.sigmoid(score)
            g, h = (y - prob) * w, (prob * (1 - prob)).clamp(min=1e-6) * w
        else:
            g, h = (y - score).clamp(-huber, huber) * w, w
        sub = code[:, cols]  # (N, C)
        mask = allowed[:, cols].repeat_interleave(cuts, 1)
        leaf = torch.zeros(m, n, dtype=torch.long)
        r_feat, r_cut = [], []
        above: list = []  # sums of the parent leaves, per chunk of models
        for d in range(depth):
            leaves = 2**d
            best = torch.empty(m, dtype=torch.long)
            here = []
            for i, a in enumerate(range(0, m, model_chunk)):
                b = min(m, a + model_chunk)
                # only the first child of every leaf is summed, the second is what remains of its parent
                sums = torch.empty(2, b - a, max(1, leaves // 2), sub.shape[1] * cuts)
                add_up(sub.numpy(), leaf[a:b].numpy(), g[a:b].numpy(), h[a:b].numpy(), leaves, bins, sums.numpy())
                first = torch.where(leaf[a:b] % 2 == 0, leaf[a:b] // 2, sums.shape[2])  # second children go to a place of their own
                whole = [torch.zeros(b - a, sums.shape[2] + 1).scatter_add_(1, first, v[a:b])[:, :-1] for v in (g, h)]
                parts = [whole[0], sums[0], whole[1], sums[1]]
                if d:
                    parts = [torch.stack([one, up - one], 2).flatten(1, 2) for one, up in zip(parts, above[i])]
                here.append(parts)
                gsum, left_g, hsum, left_h = parts
                right_g, right_h = gsum[:, :, None] - left_g, hsum[:, :, None] - left_h
                parent = gsum.square() / (hsum + l2)
                gain = left_g.square() / (left_h + l2) + right_g.square() / (right_h + l2)
                ok = (left_h >= min_weight) & (right_h >= min_weight)
                gain = torch.where(ok, gain - parent[:, :, None], 0.0).sum(1)
                gain = torch.where(mask[a:b], gain, torch.full_like(gain, -1.0))
                # a relative tie goes to the first column and the lowest cut, on any processor
                top = gain.max(1, keepdim=True).values
                best[a:b] = (gain >= top - 1e-5 * top.abs() - 1e-12).to(torch.uint8).argmax(1)
            above = here
            leaf = leaf * 2 + (sub[:, best // cuts] > (best % cuts).to(torch.uint8)).T
            r_feat.append(cols[best // cuts])
            r_cut.append((best % cuts).to(torch.int16))
        leaf_g, leaf_h = [], []
        for a in range(0, m, model_chunk):
            at = leaf[a: a + model_chunk]
            leaf_g.append(torch.zeros(len(at), 2**depth).scatter_add_(1, at, g[a: a + model_chunk]))
            leaf_h.append(torch.zeros(len(at), 2**depth).scatter_add_(1, at, h[a: a + model_chunk]))
        val = rate * torch.cat(leaf_g) / (torch.cat(leaf_h) + l2)
        score += val.gather(1, leaf)
        feats.append(torch.stack(r_feat))
        cutps.append(torch.stack(r_cut))
        values.append(val)
    return Forest(base, torch.stack(feats), torch.stack(cutps), torch.stack(values), loss)
