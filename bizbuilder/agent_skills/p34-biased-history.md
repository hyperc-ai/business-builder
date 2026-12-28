---
description: Biased history: the whole menu stays, every known outcome is labelled, a blank only for the unknown - what never to do, and P34's docs.
---
# Biased history: the whole menu, every known outcome

Read this before you judge a history, a backtest or a P34 selection. P34's own docs explain it at length:
- https://hyperc.com/docs/how-p34-works.html#declined — "Why the deals you did not take matter"
- https://github.com/hyperc-ai/P34-API-DOCS — `docs/01-overview.md` ("Why not just a regressor?", "Observed and
  unobserved outcomes") and `docs/03-data-format.md` ("Include the deals you did not take", "Keep the record as it
  is")
- https://hyperc.com/llms.txt — HyperC and P34 in brief
- On a HyperC workspace machine the same docs are on disk, no internet needed: `/workspace/skills/INDEX.md` and
  `/workspace/skills/_api-docs/docs/01-overview.md` (when present).

## What "biased" means here
A business's history is shaped by its past decisions. Outcomes (profit) are often known only for the deals the
business — or the market — took, and those were never a random sample. A model trained on those labelled rows
alone looks excellent in a backtest and then over-buys on the full menu it was never forced to refuse. P34 is
built for exactly this: it fits on the whole menu, taken and untaken, replays every option's economics, and
corrects for the bias that partial observation leaves. A history in which every outcome is known carries no such
bias, and P34 fits it as it is: no deal has to stay without an outcome.

## What that means for the tables
- **The whole menu stays.** Every option that was on offer at each decision moment is in its menu, taken or not —
  never drop declined, rejected or unchosen deals.
- **Label every outcome you know.** Outcomes are labelled wherever the evidence allows — observed, calculated,
  documented speculation or our own trades (`skills/data-build.md`) — for the deals taken and not taken alike: a
  declined deal whose outcome can be worked out gets it. A fully labelled history is fine.
- **Blank only what is genuinely unknown.** An outcome nobody can know keeps a blank `profit`, never 0 — 0 says the
  deal was taken and earned nothing, and the model believes it. A blank is not missing data to fill, and it is no
  quota either: never leave a known outcome blank, never hide one, never invent uncertainty to keep deals without an
  outcome.
- **Keep the record as it is.** No dropping declined rows, no rebalancing, no over- or undersampling, no
  duplicated or oversampled outcomes, no outcome invented to rebalance, no weight or feature column meant to
  offset how often an outcome appears. A documented speculated label (`label_source=speculated`) is not a
  synthetic row: it labels a real deal from evidence, and says so.
  To make a history smaller, drop whole older menus (the most recent consecutive ones stay) — never a selection
  of rows or keys inside a menu — and say in the description what you dropped.
- **The business's own past choices** reach P34 only through `historically_chosen` (optional; at most one per
  menu and key; never invented). Never add holdings or executions as columns.
- **Most of P34's answer is quantity 0.** That refusal is the product, not a failure; "do not trade" is a valid
  answer.
- **Do not overrule P34 with a model trained on the labelled rows**, nor judge its selection by one: where outcomes
  are partly observed, that model has the bias P34 corrects.

Where an older skill copy or a memory note says otherwise (for instance "sample rejected deals" when trimming a
history, or a share of deals to keep without an outcome), this file wins.
