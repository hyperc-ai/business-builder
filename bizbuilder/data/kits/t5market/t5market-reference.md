# T5MARKET Games Prop Desk — market reference

**Recorded 2026-09-02/03**, from the platform's own public documentation
(`t5market.com/docs`, `llms.txt`, `openapi.json`) and its public API, plus one
P34 project that collected and fitted the ten-hour market. Everything below is
either a **fact** as of that date, an **assumption** a project made and had to
state, or a **heuristic**. Re-check every number against the platform's current
documentation before it reaches a business description: the site is the
authority, this file is a head start.

Current operating terms, account requirements, funding rules, and risk
disclosures come from the platform's current documentation. Nothing here is a
claim that trading it is profitable.

Free P34 keys support actual fits for this market. Send the actual fit to the
external P34 API with `mock` omitted and handle the returned portfolio through
the normal result workflow. Use a separate `mock: true` request only for input
validation.

## What the business is (fact)

A retail **prop-trading desk**: an account holder gets funded market access to
in-game commodity wholesale deals. Each session a market publishes a menu of
deals; the holder funds orders before the session closes; at close the desk
buys the inventory and opens a position that sells through over the following
sessions, with proceeds credited session by session.

There are **four markets** — `m15`, `m45`, `h2`, `h10` — independent instances
of one engine with different seeds and different session lengths (15 minutes,
45 minutes, 2 hours, 10 hours). Session numbers ("ticks" in the API) derive
from wall-clock time against a configured genesis, so they are stable across
restarts.

## The decision unit (fact)

**One decision moment = one market session.** At open, a menu of a few hundred
deals is published and frozen until close.

**One option = (deal, volume).** A deal is an item bundle — a primary item
family plus optional add-on perks, with a grade and an origin — carrying:

- a **landed unit cost** (what you pay per unit);
- the **list price** (what a unit resells for; fixed per market);
- a **quoted sales velocity** — expected units sold per session, a property of
  the item family, not a promise;
- a **maximum volume per order**.

Volumes are whole units from 1 to that maximum. A 2026-09-03 collection of the
ten-hour market saw a maximum of 39 units per order and menus of roughly
300–1,650 deals per session; both are properties of the menu you are looking
at, so read them from the menu rather than assuming these.

Offer keys are per-session (`<market>-<tick>-<n>` in that collection) and are
**not** a persistent identity. The identity that survives across sessions is
the item **family** (about 30 clusters), plus the bundle's grade, pack and
perks. Decide deliberately which of the two becomes the contract's `key`, and
say which in the description.

## Settlement and economics (fact, dated 2026-09-03 defaults)

At session close the desk buys the inventory of every funded order. Over the
next **8 sessions** the position sells into that deal's realised demand at the
list price; each unit still in stock costs a holding fee per session; after the
horizon, unsold units are written off. Some deals sit in a hidden **downside
event**: demand is cut sharply and a logistics surcharge is charged at
settlement.

| Term | Default published on 2026-09-03 |
| --- | --- |
| List price | 34.0 per unit |
| Landed unit cost | roughly 10 to 38, drifting with market conditions |
| Fulfilment fee | 2.5 per unit, charged at funding (on units **bought**) |
| Holding cost | 0.5 per unit in stock, per session |
| Settlement horizon | 8 sessions |
| Leftover write-off | 100 % of the unit cost of unsold units after the horizon |
| Downside surcharge | 0–55 % of the inventory cost basis, only on deals a downside event hit |

Realised profit of a position, in the platform's own terms:

    revenue − inventory cost − fulfilment fee − holding fees − surcharge

and, written out per unit and per session, with `c` the landed unit cost, `P`
the list price, `sales[k]` the units sold in settlement session `k`, and
`stock_before_k` the units still held before that session's sales:

    profit = P × Σ sales
             − c × qty
             − 2.5 × qty
             − Σ_k 0.5 × stock_before_k
             − surcharge_fraction × (c + 2.5) × qty

Holding is charged on the stock **before** that session's sales. The write-off
is not a separate term: unsold units are inventory cost never recovered, which
`− c × qty` already carries. The surcharge base is the cost basis
`(c + 2.5) × qty`.

### Carrying the surcharge on the tape (fact, 2026-09-14)

P34 has one channel for a per-position charge: the Sales column `unit_fee`,
**one value per key, which the replay charges on every unit ordered**, sold
or not. For a surcharged position that ordered `qty` units, send

    unit_fee = surcharge_fraction × (c + 2.5)        # the surcharge per ORDERED unit

the same value on every tape row of that key — and, for a position that sold
nothing, on one `qty = 0` row of the key (intake reads the fee before it drops
zero-quantity rows). The fulfilment fee has the same shape, `2.5` per unit
bought: either add it into `unit_fee` or state it in the description as a
per-ordered-unit fee — and say which, so it is not charged twice. A fit that
carried the surcharge this way on 2026-09-11 reconciled 393 of 393 positions
exactly.

**What does not work (four failed fits, 2026-09-12 to 14).** Spreading the
surcharge over the units that *sold* (`unit_fee = surcharge / units sold`)
reconciles on the sold-out positions and over-charges every partially sold one
by exactly `unit_fee × (ordered − sold)`; a position that sold nothing has no
sales row to carry it and loses the surcharge entirely, so the replay shows a
smaller loss than the platform did. Carrying it in a feature column
(`f_realized_surcharge_total` or any other name) does nothing: the replay
never reads feature columns. In both cases the fit fails reconciliation with
most rows exact and every surcharged, partially sold position wrong, and no
wording in the description repairs it. The contract page:
[per-position charges](https://github.com/hyperc-ai/P34-API-DOCS/blob/main/docs/03-data-format.md#per-position-charges-unit_fee-is-charged-on-ordered-units).

**Verification, dated:** on 2026-09-03 this formula reproduced every one of
1,056 settled desk trades on the ten-hour market to within 0.01. That is a
check you can re-run on your own collection — and should, before labelling
anything with it — not a guarantee about today's platform.

Observed on that collection, as **heuristics** rather than inputs: a downside
event hit roughly 13 % of executed trades, with surcharge fractions from 0 up
to about 0.42 and a mean near 0.18.

## The record: what is observed and what is not (fact)

The platform stores what happened on its menus, not the engine behind them.

- A menu row is **executed/observed** — somebody bought it, and its
  session-by-session sell-through and realised result are on record — or
  **rejected**: nobody bought it and **no outcome exists**. Rejected rows are
  the unlabeled side of a P34 history: nobody bought them, so their outcome is
  genuinely unknown, and P34 corrects for the bias that leaves.
- **Sales are observed; demand is not.** A position reveals what it sold each
  session, capped by the stock it had. Once it sells out, demand above that
  stock is unknown, so the realised profit of a deal is knowable at every
  volume only if it never sold out — otherwise only up to the executed volume.
- The desk's own legacy policy executes part of every menu and its bids are
  published per row. Its history predates the platform going live and is
  loaded into the record. **Everything observed is therefore selected by that
  policy**; estimates built from the record inherit its selection.
- The platform's own on-screen projections are naive by construction (a
  least-squares line or a plain average through the visible points, extended
  over the settlement sessions). They are not a forecast to import as truth.
- A research-only oracle that would reveal outcomes of rejected deals exists
  but is off by default. Do not plan around it.

## Sources and collection (fact, plus recipe)

Market data comes from the platform's **public JSON API** under
`https://t5market.com/api/v1` and needs no key. The documentation pages
(`/docs/markets`, `/docs/market`, `/docs/developers`, `/docs/agents`,
`/docs/api`, `/docs/faq`) and `openapi.json` are the contract; read them rather
than trusting this list, which is what one project used on 2026-09-03:

| What you need | Where it came from |
| --- | --- |
| Current session, last settled session, close time | the market's status endpoint |
| How far back the record goes | the market's coverage endpoint |
| The live menu (the T=0 option set) | the market's deals endpoint |
| Full historical menus with executed and rejected rows, trades and profit curves | the market's history endpoint, paged by session range |
| Labeled/unlabeled dataset extracts, per-session statistics, the trade tape | the market's dataset, stats and tape endpoints, paged by session range |
| Item families and the desk's book | the families and book endpoints |

Collection discipline that worked, and the reasons:

- Follow the collection skill your catalog lists.
- **Page by session range and make it restartable** — one file per range,
  skip a range whose file already exists and is non-empty. A collection that
  cannot resume will be restarted from zero at the first timeout.
- **Pause between requests** and back off on failure; the API is somebody
  else's service.
- **Record `retrieved_at` beside every file**, plus the market, the session
  range and the endpoint. The platform's own `observed_at` is not your fetch
  time.
- **Watch the clock.** A 15-minute or 45-minute session cannot be caught by a
  fit that takes tens of minutes; the long markets are the ones a full
  collect-fit-decide loop fits inside. Which market to trade is the user's
  call — record it rather than deciding it silently.

## Mapping to the contract (fact where marked, otherwise a decision to state)

The column contract is
`skills/p34-contract.md` and the public docs it
links; this is only the market's side of the mapping.

- **`menu`** — one market session. **`T`** — the session axis, the task menu
  at `T = 0` and history at negative offsets.
- **`qty`** — the order volume. Every whole volume from 1 to the menu row's
  maximum is executable right now, so the T=0 menu carries all of them at that
  row's landed cost. Do not thin them to a "grid" of round numbers: a volume
  missing from the task menu is one the fit can never return.
- **`unit_cost`** — the landed unit cost. **`unit_price`** — the list price.
- **Sales tape** — one row per settlement session, including sessions with
  zero sales, with the quantity as the platform recorded it. Sales are
  **fractional** on this platform; fractional quantities are what the tape
  says and what the labels were computed from.
- **Horizon** — the replay window is half-open: with a horizon of 8, a menu
  at `T` covers offsets 0..7 (a project hit a 422 on a row at `T+8`). State
  the mapping from settlement session to period in the description.
- **Horizon** — state in the description that the horizon is the 8
  settlement sessions, in the unit your `T` axis uses; there is no separate
  market configuration to send.

## Pitfalls (learned the hard way, 2026-09-03)

- **Stock-limited sales are the headline risk.** A sold-out position bounds
  demand from below only. Labelling a group at some other volume the tape
  "could" value, or at the volume that would have earned most, invents an
  outcome nobody observed. The label is the volume actually bought and the
  profit actually realised.
- **The surcharge is not visible in the sales.** It is a per-position charge,
  so a tape that carries only sales cannot reproduce a surcharged position's
  profit. Carry it as `unit_fee` per **ordered** unit on the Sales rows of
  that key ([above](#carrying-the-surcharge-on-the-tape-fact-2026-09-14)); do
  **not** spread it over the units that sold, do not put it in a feature
  column, and do **not** move surcharged positions to the unlabeled side to
  make the remaining labels reproducible — that deletes the worst outcomes
  from the record.
- **A position that sold nothing has only zero-quantity tape rows**, and
  intake drops those — **after** reading `unit_fee` from them. That row is
  exactly where such a position's surcharge goes; a charge that is on no row
  of the key disappears.
- **Never fold the surcharge into `unit_cost`.** The Menus `unit_cost` is read
  as the cost quoted when the deal was offered, on history and the live menu
  alike, so a realized surcharge inside it is information from after the
  decision. On 2026-10-02 two fits that folded it into the `unit_cost` of
  positions that sold nothing went wrong: one failed in feature building, the
  other published a model input that gave away the outcome of 32 deals. The
  `qty = 0` row above is the place for it.
- **Fractional sales meet whole-unit modes.** Some service modes require whole
  units. Rounding the tape and recomputing labels on the rounded path changes
  the record; the granularity of the record is data. Run a `mock: true`
  input test first, and if a mode genuinely cannot take the tape, that is an `ERROR.md`
  entry, not a rounding step.
- **Keeping a percentage of rejected rows to fit a payload budget** breaks the
  menu. The only size lever is how many whole, consecutive, most-recent
  sessions go in; record the window.
- **Volumes the history never labels have no calibrated support.** In the
  2026-09-03 fit the volumes returned never exceeded the largest volume the
  desk had executed, although the task menu ran to the row maximum. Those
  volumes still belong on the task menu — report the support gap separately
  and do not fix it by deleting options or by manufacturing history.
- **Do not override the returned quantity with your own.** If your own sizing
  disagrees, that goes beside the result — see
  `skills/p34-contract.md` (results section).

## Assumptions previous projects had to state (not facts)

Carried here so you can re-decide them, not inherit them:

- that "make money on t5market" means the user's own prop-desk account on the
  platform, with the decision moment being one session and profit being the
  platform's realised P&L;
- which market to fit first when the user names none;
- how the settlement sessions map onto periods (how the surcharge is carried
  is no longer an assumption — see above);
- how deep a history to send, given that a fit is billed per input cell.

Each of those was a `DISAMBIGUATION.md` entry with its impact stated. If you
keep one, it is yours to restate — the funding budget in particular is the
user's and is not in any of this data.

## Request-description checklist

Use `skills/p34-contract.md` (business description section) to fix
the cutoff before calculating profit: the starting event, duration in `T`
units and exact boundary, full or percentage write-off and its base, residual
valuation, costs, late recoveries and incomplete-window treatment. Implement
and retain the deterministic calculation for supported recorded outcomes.
Send this policy and a dictionary of **every submitted column** (meaning,
units, encoding, formula/source, timing and blank/zero semantics) in
`business_description`; a playbook's example is not the user's policy.


Before submitting, the description must stand on its own and match the tables:

- [ ] the market and session length actually being traded, and the session the
      task menu came from;
- [ ] the decision: one funded order per deal per session, in whole units,
      bounded by the row's maximum volume;
- [ ] list price, landed cost source, fulfilment fee, holding cost per session,
      write-off rule, and the surcharge — carried as `unit_fee` per ordered
      unit, with the description saying so — as numbers read from the platform
      today, not from this file;
- [ ] the 8-session horizon and the period mapping used;
- [ ] that revenue is realised sales at list price, that sales are fractional,
      and **whether the recorded sales were stock-limited**;
- [ ] which rows are labelled, how their profit was obtained, and that rejected
      rows carry no outcome by construction;
- [ ] the selection in the record — everything observed was chosen by the
      desk's own policy;
- [ ] the sources and dates of the collection, and the material unknowns
      (funding budget, current fee changes, anything the platform did not
      publish);
- [ ] that the description states this horizon in the `T` unit the tables use.
