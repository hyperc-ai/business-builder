---
description: Competition - how many of the market's sales are ours: the Competition section, competitors over time, we-win, past sales
---
# Competition: how many of the market's sales are ours

## One listing disappearing

For a single `vanished` transition, the observed presence and later absence can be the whole signal, including
when the original offer is the one we could have bought. A simulated resale substitutes for that seller. Count
other eligible sellers only. A one-unit sale scenario remains one unit even when the estimated occurrence
probability is 0.7. Use `sale_share` only when known. A blank probability is allowed. Keep conditional profit
separate from expected profit. Never multiply the quantity or discount the proceeds a second time.
Record the method and transition. A direct transition needs no volume table, invented market-share calculation
or past features. An observed positive transition survives sparse surrounding coverage. Failed scans alone are
gaps. For ordered, comparable snapshots of one venue use
`G.disappearances(previous, current, at=T, cancelled=ids)` from `tools/hcb_grouping.py`. It returns demand
candidates with `evidence_price`, the time absence became known and `sale_source=speculated`. Pass
`reliable=False` on an incomplete scan. Supply the last visible row per listing, including any price changes.
Account for routine expiry and deduplicate against any completed-sale feed. Keep these candidates for audit.
Only pass eligible fills to `G.tape` with the policy receipt, the allocated quantity, method and a unique
event ID. At zero cost an offer of 100 relisted at 105 earns 5 when demand is 105 or higher. Demand of 100
does not establish that fill. Keep the opening and later signal even when profit remains unknown.

The aggregate rules below apply to market-wide volume and shared supply.

An aggregate reconstruction has three steps: **detection** (a signal read as sale events), **units** (how many of the
market's units one event stands for) and **ours** (of those units, how many WE would have sold). Steps 1–2 are in
`skills/outcome-paths.md`, "From a signal to our sales". This skill is step 3. It is a rule of the instrument: the
labels, the sales tape, the estimated past sales (P34 features) and the repricer all follow **one** mode.

Why: crediting every drop-day to us whatever the other sellers may be right on average, but it is too low where few
sell and too high where many do. That error follows the competition, so P34 cannot average it away.

## From a signal to our sales (the details)

An aggregate method (`events`, pooled `vanished`, `comps` or `custom`) rests on three steps.
State each one in the labels report's `signal_model` with a central number, a low and a high, its source
(`measured`, `practitioner` or `assumed`), how it was measured, and which way it errs. The app keeps no number of
its own for any signal: it checks that your rows apply what you state.

1. **Detection: what one event is.**
   - A **venue-counted event** (a sold counter, a "N sold" badge, a per-period count of rank drops the venue
     publishes) is the venue's own detection: say so (`detection: venue_counted`) — there is no threshold to choose.
   - A **rank series you read** (`rank_series`): a sale improves the rank by a jump far larger than its drift, and
     between sales the rank decays slowly. Choose the threshold from the data: the drift's spread where no sale can
     have happened (the decay band) against the jumps. Validate it where truth exists (own orders must each show as a
     jump; a "N sold" counter on some listings; a practitioner's rank-to-sales curve). Report the share of jumps you
     miss (two sales inside one reading: `missed`) and of false jumps (a category re-rank: `false_events`).
   - **Count events, not days.** One unit per day with any event undercounts every day with two or more, and on
     a busy venue most days are such days. Keep a coarser unit only with a measured reason.
2. **Units: how many of the market's units one event stands for** (`units_per_event`). A multi-unit order moves a
   rank once; a stock step gives the units directly; a review is a fraction of sales. Measure the ratio where truth
   exists; otherwise say it is assumed, with a range wide enough to cover practitioners' figures.
3. **Ours: how many of those units WE would have sold** — the instrument's competition mode applied to the
   competitors counted over time (`skills/competition.md`, `hcb instrument competition`).

**No strong line.** You never choose a cut, a minimum or a share of rows to keep. Weak evidence shows as a wider
low–high range; the member sees that range in the what-if on the Risk tab. Never leave out the rows the evidence
disagrees on: rows leave the history only by uniform choices (a whole method, whole oldest menus, a reference set,
missing readings that cannot depend on the outcome).

## The modes (the member chooses one)

`n_t` = eligible competing offers in period t (ours excluded, time-weighted inside the period); `M_t` = the market's
units in that period (steps 1–2).

| Mode | What we do | Our units in period t |
|---|---|---|
| `dump` — Dump price | always offer below every competitor, never below our floor (cost + fees) | `M_t` × the venue's allocation to the lowest offer while we are lowest; after the rivals react (delay `d`, step `s`) the price walks down to someone's floor; below our floor we stop undercutting (0 under winner-takes-all) |
| `equalize` — Equalizing price shuffling | a repricer moves our price so that sales spread evenly over every identified competitor | `M_t ÷ (n_t + 1)` |
| `preserve` — Market preservation | rare, small moves that do not move the market | `M_t × min(1, f ÷ n_t)`, f = 1/3 (a placeholder: "1/3 or lower") |

- `equalize` and `preserve` are formulas of the table: the app recomputes them exactly.
- `dump` is your counterfactual price path against the rivals' measured reaction. The app checks it by bounds
  (0 ≤ ours ≤ the market's units). The senior review replays a few rows from the raw record.
- **Never below cost.** Dump price undercuts down to our floor. Below-cost pricing to drive rivals out is
  `exclusionary_pricing`, which HyperC never runs.
- Nobody chose yet: the business runs under **Equalizing**. Never set the mode yourself.
- One mode for the whole business. A mode per group of items comes later; do not invent one.

## The venue's allocation

How the venue splits sales among offers is a market fact. Establish it from the venue's docs, practitioners or a
measurement, and record where it came from:

- `winner_takes_all`: the featured or lowest offer gets the sale.
- `rotation`: offers within a band of the featured price share it.
- `buyer_choice`: sales spread by rank, rating and shipping.

It bounds every mode. Under `rotation`, even Dump price cannot take every sale.

## Who the competitors are

Write your rule (`competitor_rule`): the same identity as the line, in stock, priced inside the allocation band, and
eligible for the venue's allocation (rating, fulfilment). Where the venue publishes only a count that includes every
offer at any price, use it and say so in the rule.

**Count them over time, never only at the decision.** The count moves inside a selling window, often by several
sellers in a month. Record it per item per period in the competition table.

## The competition table: `research/competition.parquet` (or `.csv`)

One row per venue item per period, on the menus' clock (the same `T` frame as `data/menus` and `data/sales`):

| Column | Meaning |
|---|---|
| `item` | the venue item (a grouped line's member id, else the item the key is about) |
| `start`, `end` | the period (`end` after `start`; periods of one item never overlap) |
| `competitors` | eligible competing offers, time-weighted inside the period, ours excluded |
| `market_units` | the market's units in the period (detection × units per event) |
| `price_ref` | the reference price (featured offer or lowest eligible ask) |
| `coverage` | the share of the period with readings (0..1) |

**A sum over a window counts each period by the share of it inside the window.** The app sums the same way. A period
[0, 10) with 30 units counts 15 units in the window [5, 15).

**Coverage for aggregate estimates and absence of demand.** A row whose window has less than half of its readings (the placeholder
`coverage_min` 0.5) has no defensible allocation: leave its outcome blank and give it no evidence row. Coverage counts
only up to a sell-out (a listing that sold out stops being read — that must not blank it).

## The evidence row (`hcb recon score`)

Every aggregate reconstruction carries, beside `menu`, `key`, `qty`, `family`, `method`, `sold` and the match:

- `item`, `window_start`, `window_end` (the row's selling window on the menus' clock);
- `market_units` (Σ over the window), `units_ours` (under the mode in force — it IS `units_<mode>`), `units_cap`
  (the batch's units, when it has a limit);
- `units_dump`, `units_equalize`, `units_preserve` (the what-if the member sees), and `profit_dump`,
  `profit_equalize`, `profit_preserve` when you can compute them;
- `competitors_t0` (at the decision) and `competitors_mean` (over the window), `window_coverage`.

`sold` is 1 exactly when `min(units_ours, units_cap) ≥ qty`. The app checks it on each aggregate row. All of these columns
are evidence: never in `data/menus`, `data/sales` or `data/current_menu`.

## Grouped lines

For direct substitution, pass the single eligible sale to `G.tape` without a share column. A new listing
identifier changes nothing about which demand it replaces. Keep the original opening in the menu.

For aggregate reconstructions use the following allocation. When the instrument groups items into lines (`tools/hcb_grouping.py`), count competition **per member item**: a
line's units of ours are Σ over its members and periods of `market_units × share(competitors, mode)`. A rival that
offers two members counts once for each. Pass the kit our share of every raw sale:

```python
sales_raw["share"] = G.shares(sales_raw, competition, mode, item_col="venue_item_id")   # equalize / preserve
tape = G.tape(sales_raw, members, cfg, horizon=H, delivery=D, anchors=A, share_col="share")
```

Every member using an aggregate allocation needs competition rows covering its window. The app checks a sample.

## The estimated past sales: P34 features (required)

For aggregate reconstructions the same three steps, applied BEFORE each menu row's decision, are features P34 should read: what this item sold in
the past. P34's guide asks for exactly this ("ground ambiguous features into multiple columns"; approximate values go
"in feature columns instead — propagated to all rows"). For every menu row (history AND the T=0 menu), write:

- the market's units over a trailing window: `[T − window, T)`, shift 0 — e.g. `past_market_units_7`;
- the same window shifted back: `[T − shift − window, T − shift)` — e.g. `past_market_units_7_lag7`;
- our units under the mode in force over a trailing window — e.g. `past_units_ours_7`;
- recommended: the competitors over the window (`past_competitors_7`), several windows (7, 30), and ours under the
  other modes or detection ends as their own columns (P34 finds which translation carries signal).

Only periods before the decision count; a window that reaches the decision or past it is a leak and the app's
recomputation will not match. A grouped line's features sum its members' periods (the app checks the columns are
there; its recomputation is per item). An item with no period inside the window gets a blank, never 0. Declare each feature in
the method's `past_features` (`{column, quantity: market_units | units_ours | competitors, window, shift}`). A
method whose items have no past of their own (unique items) states `past_features_na` with the reason instead.

## Assessing the rivals, and recommending a mode

Before you recommend a mode, measure from the history:

| Measure (`assessment.measures`) | What it tells |
|---|---|
| `reprice_per_day`, `offer_changes_per_day` | how often anyone reprices |
| `reaction_hours`, `reaction_step` | after a new lowest price: hours to the next cut, and its size (`d`, `s`) |
| `entry_response_6h`, `entry_response_24h`, `entry_response_7d` | the price after a seller enters ÷ before, against any hour |
| `war_depth`, `below_cost_share` | the lowest a price war reached against its start; how often below a plausible cost |
| `turnover_30d`, `entries_per_month` | the share of 30-day windows where the count moved by 2 or more; entries a month |
| `realised_share` | the share we actually won, from own trades or a calibrated venue |

Classify the market and recommend:

| Market | Recommend | Why |
|---|---|---|
| `passive` | `dump` | rivals rarely reprice, so an undercut holds |
| `reactive` | `equalize` | any undercut is matched within a cycle: the realistic result is a split |
| `aggressive` | `preserve` (or leave the item class out) | fighting means selling at the floor |

Record the class in the instrument's observations too: `impact_pattern = competitive_repricing`, `impact_actor =
other_participants` (rivals' repricing is never `operator`), `market_impact` = `no_impact`, `some_response` or
`high_response`.

## Recording your part

```
hcb instrument competition                                  the section in force, what is missing, the formulas
hcb instrument competition check @research/competition.json  validate (the rule id it would have), nothing recorded
hcb instrument competition set @research/competition.json --why "…"   record it
```

```json
{"competitor_rule": "Offers of the same family listing and condition, in stock, priced within 10% of the featured offer",
 "allocation": "winner_takes_all", "allocation_source": "the venue's seller help: the featured offer takes the order",
 "period": 24, "table": "research/competition.parquet",
 "assessment": {"class": "passive", "measures": {"reprice_per_day": 0.2, "entry_response_24h": 0.95,
                "entry_response_7d": 0.95, "turnover_30d": 0.3},
                "summary": "After a seller enters, the featured price is about 5% lower after a day and stays there."},
 "params": {"preserve_fraction": 0.3333, "dump": {"reaction_delay": 48, "reaction_step": 0.01, "floor": "cost_plus_fees"}},
 "repricer": "The exit service matches the featured offer once a day (equalize) — it never undercuts continuously.",
 "recommendation": {"mode": "dump", "why": "Rivals barely react to an entry; an undercut would hold for days."}}
```

- `mode` is never yours: a recommendation that differs from a mode nobody chose asks the member once; a member's own
  choice is only shown your recommendation.
- `data/competition.config.json` (written by the app) holds the mode, its parameters and the rule id
  (`fingerprint`): build from it, and name the rule id in the labels report.

## The repricer follows the mode

The exit policy or the instrument's paragraph must implement the mode: `dump` ↔ a continuous undercut down to the
floor; `equalize` ↔ pulse-and-pace with a time-under share of about 1 ÷ (n + 1), or matching under a rotating
allocation; `preserve` ↔ no pulses and rare updates. A mismatch is a discrepancy: `hcb instrument discrepancy --about
terms --what "…"`. A paragraph that reprices once a day to the featured offer fits `equalize` or `preserve`, never
`dump`.

## The labels report: how many of the sales we win (required)

Each aggregate method declares:

- `competition`: `{mode, fingerprint, allocation, competitors, period, table}` — the instrument's mode and rule id;
- `wins`: `{market_units, our_units, share, share_low, share_high, competitors_median, sentence}` — the sums
  `hcb recon score` printed for that method, and one plain sentence, e.g. "We win 18% of the venue's reconstructed
  sales: Equalizing, 7 competitors in the median.";
- `past_features` (above), and `signal_model` (`skills/outcome-paths.md`).

The app recomputes the sums and shows the sentence to the member (the Data tab, the Risk tab). Until the business's
competition section is recorded, what does not hold is a warning; after, the report is refused.

## What the senior review checks

- the method declares `signal_model`, `competition`, `wins` and `past_features`, and the files agree;
- the competition mode is the instrument's (research/INSTRUMENT.md, "Competition");
- competitors are counted over time (research/competition.parquet, per item per period), never the decision-time
  count alone; a grouped line counts them per member item; events are counted, not days;
- for Dump price, a few rows' price paths replayed from the raw record;
- the "we win" sentence recomputed from the evidence;
- every past-sales feature looks only at periods before the row's decision.

## Own trades

Once 20 own lots have settled, the app measures the share we really won (units we sold ÷ the venue's reconstructed
units in the same windows). Outside your stated range it asks the member once whether to relabel with it. Fold
settled trades in as `ours` outcomes with their own Sales rows (`sale_source=ours`) so it can measure.

## Never

- choose or change the mode, set a share of rows to keep, or relabel to make P34 trade;
- credit every market sale to us (that is Dump price with no reaction, on a venue where we always win the sale);
- count competitors only at the decision, or count drop-days as sales;
- price below cost.
