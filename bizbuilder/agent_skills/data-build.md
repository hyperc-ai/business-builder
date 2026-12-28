---
description: Build the market's data in three steps: every deal first, outcomes aside; label what can be labelled (partial is fine) by one standard; revise as it grows.
---
# Build the market's data in three steps

The stages: Discover finds the deal sources AND the outcome sources — and tries the outcome source on a sample:
one deal labelled by the standard below, or the blocker named. Collect data does steps 1–2, ending with a labels
report; a side robot's revision pass does 3.

## What the market's record allows
- **Same economic class.** Use the properties buyers value. Identical or sufficiently close items are
  interchangeable even when listing IDs differ. An exact identity (a serial, a float, a seed) is extra
  evidence where it exists, never a requirement. Document the actual key (`hcb groups show`).
- **Keep opportunities separate from exits.** Every eligible trade, including a same-venue sale, can open a
  decision without a prior buy and also support an earlier exit. Count an offer and its completion once.
  Preserve later trades. Keep distinct observations, order and exclusion reasons. When available, match
  `opening_event_id` to `sale_id` so a print cannot fill its own opening. Use the same eligibility rule today.
- **Simulate both roles.** Require no own purchase, no counterparty, no proof that one owner did both legs.
  The archive stays intact. A later disappearance of the original offer on a working feed can itself show
  demand at the last reliable price. No second listing, serial or corroboration needed. Consider routine
  withdrawal or expiry. A cancelled listing or failed scan proves neither sale nor loss.
- **Zero-cost example.** Buy at 100, immediately relist at 105. The original disappears later at 105.
  Replace its seller. Record one speculated sale at 105 and profit +5. Demand at 120 also supports 105.
  Demand at 100 alone leaves this exit open. Respect delivery and relisting delays.
  Distinguish collection gaps (failed request, truncated page, changed search) from absence on a working
  feed. A known cancellation defeats that inference. Preserve the signal when the price is unknown.
  Keep an inferred unit separate from its probability. Never split demand with the seller you replace.
  See `skills/competition.md` for additional stock and pooled signals.

## Step 1 — Deals: collect every deal, outcomes aside
- Every deal that was available or possible at each decision moment goes into the history: the whole menu,
  taken or not, every quantity option, every observed trade that fits the instrument (above;
  INSTRUMENT.md; `skills/p34-contract.md`: rules), its lines grouped first: `tools/hcb_grouping.py`. `profit` stays
  blank for now — never wait for outcomes to build the deals.
- Document where each deal comes from (`research/discovery.md`, `hcb status data`), the deals nobody took too.

## Step 2 — Outcomes: label what can be labelled
Label the deals afterwards: by matching, joining, calculating, reconstructing or collecting more data — every
outcome you can, a declined deal's too. **Only some is fine** where the rest cannot be known: those keep a blank
`profit` (`skills/p34-biased-history.md`) — never 0, never dropped.

**An outcome comes from after the decision.** A quote alone cannot show its own fill. A later signal
can support the exact margin. `hcb history check` flags patterns for review.

Every labelled history row says how its outcome was obtained, in two text columns of `data/menus.*`:

| `label_source` | when |
|---|---|
| `observed` | the market's own record of THIS deal's outcome: its settled P&L, its own sale record |
| `calculated` | a fixed formula over the SAME deal's observed outcome: the venue's profit curve at another quantity; its own sale minus its known costs |
| `speculated` | reconstructed from EQUIVALENT deals by the standard below: a similar item's sale; a disappearance as inferred demand at the last posted price, a policy write-off on supported unsold inventory, scored signals: `skills/outcome-paths.md` |
| `ours` | the realized outcome of our own trade (settled positions) |

`label_method` (≤ 40 characters, a-z 0-9 . _ -) is the method's id in `research/LABELS.md` (a data pack's rows:
`pack:<market>@v<N>:<method>` — `skills/market-merge.md`). A row with a `profit` and no `label_source` counts as
"not classified yet". The Sales tape may carry `sale_source` (same four words) and `sale_method`. The app strips
these four columns before P34 (they are never features) — keep them as text.

### The standard for a reconstructed outcome (`speculated`)
What THIS deal would have earned if taken (declined or not), under the business's exit policy, from what the
market showed of equivalent deals after its decision. Five things, stated in `research/LABELS.md` — and nothing more:
1. **Equivalence** — the parameters that make two items the same asset (above), named by the business.
2. **The purchase** — the deal as captured (ask, quantity, time) is evidence enough that it could have been
   bought (above).
3. **The exit** — ONE chronological rule, the policy's own, fixed before any profit is looked at (the next
   equivalent sale at or above the ask of that age; the first equivalent sale; the bid at the horizon), inside
   the horizon, seen after the decision. What it sets at the decision comes from the record as known at
   THAT deal's decision time; its price is the gross — an ask that fills earns the ask, the sale above it only
   shows that it filled. Compare `active_ask` at exit with `evidence_price` (last posted price for a
   disappearance). Never choose the policy from later prices. For missing prices document estimates or
   leave profit open. Allocate each later sale once per menu up to available units, replaying alternative
   quantities separately. State unit assumptions. Use chronological fills, never the best later price,
   never a pair kept because it profits.
4. **No sale by the horizon** — with adequate evidence apply the terminal policy, including residual value. **A write-off is not a
   sale:** label it by the write-off policy with NO Sales row. Insufficient evidence leaves profit open.
5. **Costs** — the formula's terms as the market states them, or a documented estimate (a fee schedule,
   0 for own capital). An unknown cost is estimated and named — never a reason for a blank
   `profit`.

A reconstructed sale is a Sales row marked `sale_source=speculated`, for every unit it sold (P34 replays each
quantity option from that tape; a labelled deal without one replays as a write-off).
A loss is a label too; a low-confidence reconstruction from evidence after the decision beats a blank, and
equivalent deals' later record is enough: no own trade is needed (`skills/execution.md`). The member's answers
and the description's `## Labelling policy` fix the five things for this business, within this standard.

**Check it before you report**: re-derive a few labelled AND a few blank deals one at a time from the raw
record, outside the bulk run (no shared cache, any order) — the same outcome, the same reason for each blank,
the net from that row's own gross and fees, the profit from exactly those figures. A difference is a bug: fix
it and rerun. A rerun replaces its method's rows — one it no longer labels goes blank. Check how often larger quantities win,
how often any quantity profits and what predicts missing labels. Investigate unusual patterns and
document the explanation in `assumptions`.

Never: relabel to rebalance the history or to make P34 trade; fill the gap with 0; upgrade a class without
evidence; invent a DEAL (a menu row that never existed) — that needs the member's approval via `hcb ask`
(AGENTS.md hard rule 3). A documented speculated label is not an invented deal and needs no approval.

### Document every method — research/LABELS.md
One section per method, `## <id>`: its class; how exactly (the rule or formula — for a reconstruction, the five
things); where: every script that matches, joins or labels (the matcher too), and the source files; the evidence
(why it holds: the check above); the confidence (high | medium | low); what would
replace it. No counts here — how many rows, from how many distinct sales, go in the labels report
(`methods[].rows`, `counts`; the sales in the method's `evidence`): any LABELS.md edit puts the pipeline check out
of date, so change it only when a method's rule, scripts or evidence change. The description's `## Labelling
policy` states it for P34.

### Report it — hcb labels report
`hcb labels schema` prints the format and an example. After every labelling change:
```bash
hcb labels report --file research/labels.json
```
Every class with rows needs its method; a speculated method needs `how`, `where` and `evidence`;
`unlabeled.reason` and `plan` always, and below P34's floor (100 labelled rows)
`unlabeled.blocker`: `immature` (the windows have not elapsed) | `coverage` (a partial
record) | `source` (a record nobody has yet) | `method` (your rule rejects evidence the
standard accepts: fix it in this run). A report of zero labels with its blocker and plan
is valid. Declare per method `exit_evidence` and `no_rule` (or `always_sells`), and the report's `sources` and
`assumptions`; where deals of one method have better exit evidence (or an own trade), write what each other method
says of them to `data/label_checks.*`, named in `cross_check` — `hcb labels schema` says how.
Open items (`hcb labels schema` → `open`) are answered under `issues`. A report leaving one unanswered is refused.

### Ask, or think deeper
- The member may know where outcomes are:
  `hcb ask "…" --outcomes --option …` — it holds nothing; the answer reaches the next labelling pass.
- A hard case (several plausible inferences): `hcb labels deeper --why "…"` asks the member: a deeper pass, a
  senior review of the labels, or not now (it costs credits); go on meanwhile.
- A senior finding the app tracks closes only by your `fixed` (the change made) or the member's acceptance by
  name (`disputed` asks them) — not SENIOR_REVIEW_RESPONSE.md, not an earlier answer.

### No outcome obtainable yet
A `method` blocker is not a wait: Collect data does not end on it. Try indirect signals and improve
collection. Ask the member about changing the exit, market or horizon. For a genuine wait report the
blocker and plan, then `hcb blocked --reason waiting_data --explain "Waiting for outcomes: …"`.
Use `no_usable_data` only after alternatives fail (`skills/applicability.md`).

## Step 3 — Revision: revise as history grows
- Deterministic labelling (a join, the write-off at the horizon) is a SCRIPT, registered:
  `hcb monitor add --name labels --kind labels --script monitors/labels.py --every 6h` — it rebuilds the labels
  from new evidence under DATA, without a robot.
- The revision pass runs on the business's schedule (weekly by default): it
  classifies what is not classified yet, upgrades speculated → calculated or observed when evidence arrived,
  folds our settled positions in as `ours`, retires a method that proved wrong — never a class upgraded without
  evidence — and records every change in the report's `changes`.
