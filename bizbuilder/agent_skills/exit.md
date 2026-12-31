---
description: The exit system - how the business sells what it holds - the repricer contract, the kit, the situations, the gate.
---
# The exit system: selling what the business holds

The business buys by its instrument (`research/INSTRUMENT.md`); it SELLS by the same instrument's exit: the route's
sell arrangement and, when the instrument carries one, its **exit policy** — a profile (`buy_box`, `dealer`,
`comparables`, `deep_book`, `shallow_book`) with its reference (which observations establish a price), its update
(when the ask changes or a quote is reassessed) and its execution (when orders are submitted or accepted and what size
can fill), and their settings (`hcb instrument define pace_gain` defines any of them). The exit system is built FROM
it: `hcb exit show` → instrument. You never change the instrument. A DRAFT exit policy, or a trigger exit whose level
is unbound, is not a discrepancy: the app asks the member to bind it — say so in your summary and stop (never put a
level the instrument leaves unbound in the plan). Neither is a route with NO exit policy — its own terms bind the sale
("A route with no exit policy binds its own terms", below) — nor an amount the instrument leaves unbound per item
(`asking_price`, `quantity_increment`, a limit price): your plan decides it per item. Report a discrepancy only when
the business must sell in a way the route and its terms do not allow (it marks prices down on a fixed-ask route, it
sells to another venue than the route's…): `hcb instrument discrepancy --about terms --what "…"` (the member
decides).

The member sees all of it on the business's **Exit** tab: the instrument's exit, the switch **Enable automatic
execution** ("Autopilot: exit / execution"), the schedule, the gate below, the service's health and the price table.

## Who does what
- **The exit robot** (you, in a "Build the exit" / "Rebuild the exit" run) writes `exit/plan.json` and
  `exit/repricer.py`, tests them and asks the app for the gate. Nothing else: no trade, no fit, no instrument change.
- **The exit service** — a process the app runs for the business while its plan runs — calls your repricer every
  cadence: `decide(state)` → decisions; the APP checks every decision (an open position, a positive price on the tick,
  a quantity within what is still held — `available_qty` —, never below the floor, the reserve or the resting limit
  nor above the cap, the policy's execution — a sale at H only when it sells at H, a scheduled tranche's size and
  interval —, a fixed ask kept, every cut of the ask within `max_step_pct` or `zero_cut_pct` and at most once a
  `review_min`, sells only) and records it (`exit_prices`).
- **Automatic execution ON** (the member's switch, with its consent, and the gate passed): the service calls your
  `act(decision)` for each decision the app accepted, and records its result.
- **OFF** (or the gate allows the checklist only): each decision becomes the member's checklist item — one per
  position, rewritten when the target moves, its price table in the body; Done records the price as set.
- Never list, reprice, sell or accept a bid on the venue by hand: the service does it, through your `act()`. Listings in
  your browser, on a site where the member said yes to that: `skills/seller-work.md`.

## The contract (`exit/repricer.py`)
```python
from hcb_exit import bound, pace_step, buy_box_step, comparable_estimate, keyword_scan   # the kit: exit/hcb_exit.py

def decide(state):                 # required — every open position gets a decision or a hold with its reason
    out = []
    for p in state["positions"]:
        ...
        out.append({"position": p["id"], "action": "reprice", "price": 97.5, "qty": p["qty"],
                    "reason": "behind pace: cut 2.5%", "reference": 100.0, "venue": "ebay",
                    "memo": {"prev_e": 0.2}})          # kept, handed back as p["memo"] next cycle
    return out

def act(decision):                 # automatic execution only: change the venue, then say what it shows
    # decision: your decide() decision — position, action, price, qty, reason, reference, venue and data as the app
    # checked them; every other field you set in it (the venue's SKU, a listing id, an account) comes back as you gave
    # it — plus event, idem and position_row (the position's id, key, title, qty, market_ref, url, detail, trade_id).
    # decision["idem"]: pass it as the venue's idempotency key / client order id where it has one — a re-send of an
    # act whose outcome was unknown (and that verify() showed never happened) carries the first attempt's; after the
    # venue's own answer (a refusal, a sale taken with nothing filled or filled in part) the next attempt is a new one
    # with its own key.
    # ok: False ONLY for the venue's own refusal. When you do not know what the venue did (a timeout reading its
    # answer, a lost answer) RAISE, or return ok: None — the act is then unknown and nothing is sent again until
    # verify() says what happened. qty_filled: what a sale or an order sold (0: nothing — decided again, a new order);
    # None: a sale's whole qty.
    return {"ok": True, "venue_ref": "listing-123", "price_seen": 97.5, "qty_filled": None, "error": None}

def verify(state):                 # every verify cadence (automatic execution needs it): the venue against the record
    return [{"position": p["id"], "ok": True, "price_seen": 97.5, "qty_seen": 3,
             "fills": [{"id": "order-9", "qty": 1, "price": 97.5, "ts": 1790000000}]}
            for p in state["positions"] + state.get("closed_positions", [])]   # (closed lately: their last sales)
    # fills[].ts (the venue's time of the sale) is required — a fill without it is held off what may be sold as sold
    # at the position's opening quantity until you report it again with its ts (one with the act's `idem` is placed
    # at that act's — give a resting order's fills their ts all the same: they come hours later): the app places it
    # against the ledger by its time. A position the venue could not be read for: leave it out (an item says what
    # the venue shows — no fill there means none, once the venue's history has caught up). A listing not on the
    # venue (expired, ended, sold out): price_seen None, qty_seen 0 — the state's price is then None and a list goes
    # again, once the venue's fills or the ledger account for the units it offered
```
Actions: `list` · `reprice` · `order` (a sell order on a book — a new one REPLACES the position's resting order: act()
cancel-replaces it, the next scheduled tranche too: one tranche rests at a time) · `accept` (a dealer's or a buyer's bid — act() leaves no live
ask for the units it sold: it takes the listing down or lowers its quantity where the venue does not) · `cancel` ·
`hold` (a reason is required) · `closeout` (the terminal sale at the horizon — the only one that may go below the
floor, the reserve or the limit, and not when the final sale is `residual_only`: then only at the `net_salvage` price or more;
with no horizon known a close-out is held like any sale). A decision equal to the position's last one is not recorded again (a `list` and a `reprice` to the ask already
listed are the same; a sale or an order of another size, or another quote — give `data.quote`, the quote's id and
version, as `QuoteLedger` / `ArrivalTracker` keep them — is a new one, and so is a sale of the rest after one that
sold in part, its size given or not, and a sale naming no quote decided again after the same one was confirmed (what
is left); an order at what is left of the resting one after a partial fill is the same
order; so is the next scheduled tranche once its interval passed): deciding the same price every cycle is fine. It IS sent again when the venue does not show it —
act() failed, a mismatch, a verify() reading that differs, or an act the stopped service never got to. A cut of the ask
(any action that sets it lower — a relist after a take-down too, against the ask set before it) is refused below the
step's price rounded down onto the tick (`max_step_pct`; one tick at least) — a Buy Box pulse to `pulse_below_pct`
under the `reference` you give, the rival, and its restore to `restore_above_pct` above it excepted — and sooner than
`review_min` after the last cut or the listing — keep the time of your last cut in the memo and hold until then
(a Buy Box pulse on its schedule may land up to `pulse_minutes` early: a pulse lands anywhere in its window). The policy's own terms bind too (`limits` says them): the
`reserve` (a dealer's reserve trigger, `patient_block`'s `reserve_price`; `accept_reserve` for an accepted bid —
`incoming_offers`' entry reserve, held until H: no reserve step is bound) and
the resting `limit` — nothing sells under them before H; `execution` `at_horizon` (or a route whose `close_rule` is
`at_h`): hold until H; `scheduled`: at most `tranche_pct` of `original_qty` within any `tranche_min` (from any number
of orders or bids — a fresh quote at the same price is no exception); a
`fixed_ask` keeps its opening ask — the first ask set since the fixed ask began: an ask set under an earlier
policy (a markdown's) does not bind, so keep the venue's ask or set your own first one (cancel and relist do not
change it); a `zero_order_markdown` cuts at most
`zero_cut_pct` (`zero_order_step`), once a `review_min`, and only after a review without an order (a fill, or a sale
the ledger booked). A route with no exit policy binds its own terms (with one, the policy's govern and the route keeps
only its levels — floor, cap, reserve): a fixed-ask family (`sales_labor` and `calendar_release` too) its opening ask
or `asking_price`, `markdown` its ladder (`markdown_fraction` of the opening ask a `review_days`, one cut a review),
`staged_sale` and `dealer_tranches` their tranches (`tranche_fraction` within any `tranche_interval_days`;
`staged_sale`'s first one interval after entry), `benchmark_reprice` and `lowest_competing_ask` one cut a
`review_days` (and the ask kept `min_hold_days` since it was first set at its price — a relist at the same price is
no new ask), `profit_target` no sale before H under entry × (1 + `target_fraction`) on the tick, rounded up (each
position's `target_level`), `calendar_release`, `delivery_window` and `seasonal_service_kit` their window (no sale
before `window_start_days` after entry, none after `window_end_days` but the close-out), `fee_date_clearance` its
clearance ask (`markdown_fraction` under the opening ask at most, and only from `lead_days` before H — each position's
`clear_at`, H itself when no lead is bound; the opening ask is kept until then — an `accept` is held to the same date
and depth), `two_channel_fallback` its switch day (retail
until `window_end_days` after entry — tag a buyer's bid taken on the retail venue `data.channel: "retail"` — then
only the dealer takes the balance), `block_sale` and `patient_block` the whole block or nothing (`min_block_qty` at
least: a smaller bid leaves it to the residual at H), `reserve_auction` its relists (1 + `relist_count` auction
listings before H, then the fallback at H); a tranche is on the route's `quantity_increment` (one increment at
least); `bracket_sale`'s and `trailing_exit`'s stops are yours to hold. A Buy Box plan's `cadence` is at most the pulse's `pulse_minutes`: a pulse lasts until the next
look.

**The state** `decide` gets: `now`, `mode` (auto | checklist | dry), `plan` (your plan.json), `policy` (the instrument's
exit: route, sell arrangement, `policy` with its settings, `binding_status`), `settings`, `policy_revision` (recorded
with every decision), `limits` {floor, cap, tick, max_step_pct, reserve, accept_reserve, limit, zero_cut_pct,
review_min, tranche_pct, tranche_min, execution, update, terminal, residual, salvage, close_rule, asking_price,
ladder_pct, route_review_min, min_hold_min, target_fraction, restore_above_pct, clear_lead_min}, `cadence_s`,
`data.tables`, and `positions` — each
{id, key, title, status, qty, original_qty, cost_basis, unit_cost, opened_at, h_deadline (opened + the instrument's
H), predicted_profit (P34's opening `menu[].profit` for the key and size), predicted_unit_price, url, price (the price
on the venue as the record knows it: a newer verify() reading included; None when not listed), listed_price (the ask
last set), last_decision, filled_qty (every fill verify() found), available_qty (the quantity less the fills the
ledger has not counted yet — never sell more), events (its last events, newest first), memo; `target_level` and
`clear_at` under the routes that bind them}. In a dry run with no
open position, `positions` is a sample from the newest portfolio's lines (`sample: true`).
**A grouped line** (the instrument's line items group venue items into lines — `research/INSTRUMENT.md`, "## Line
items"): its position also carries `items` [{venue_item_id, units, unit_cost, title, url}] — the venue items the
portfolio bought for it (`items_identity`: `exact` when the venue confirmed them, else `planned`: the line's cheapest
items as placed), `line` (the line id) and `venue`. Such a position is several items: list, reprice and sell each item
on its venue by its own id (a `detail.venue_item_ids` / `detail.fills` report names which one sold), never as one
listing of the line's key; `qty` and `available_qty` stay the line's total units.

The service runs while the business holds open positions — also while the member has paused it (DATA off): the
collectors stop then, so the data your reference reads ages (the policy's `missing_reference` decides; below).

Your code runs with a collector's trust and identity (`HCB_SCRIPT exit:<business>`): from it you may call the app's
`vault_get` (`hcb_exit.vault(NAME)` — a venue's key, never printed), `position_list`, `embed`, `datagw` — nothing
else. It must never block: a decide() that does not return stops the heartbeat and the app restarts the service. A
long list of acts is fine (the service says it is alive before each act(), and asks the app's leave for it: once
automatic execution is switched off or the plan goes stale, the acts not started yet are not started), one act() that
hangs is not. On a stop the act() in flight gets 5 s (2 s when the app stops), then it is killed; the others are not
sent. An act() that raised (or said ok: None) is UNKNOWN at once; a `sent` act with no result (its service ended, or a
cycle that ended without it) is UNKNOWN when the service ends, else after 10 minutes — its position gets no new venue
act meanwhile (a take-down aside, and a sale of what is certainly held beside an unknown sale; `listed_price` shows its
ask) until verify() shows what the venue holds (the listing at its price: done; not there: sent again under the same
`decision["idem"]`; a sale or an order: ITS fill — report it in `fills[]` with `idem` = that act's
`decision["idem"]`, or under its `venue_ref` — and NOT done only by a check 10 minutes after it, the venue's history
caught up; a fill no act claims, sold since, is no answer: then the member is asked whether it went through, and
whether it was that sale). The service runs verify() first thing at its next look while such an act waits. An act()
that failed but that verify() then shows done is settled, not sent again; one that failed is sent again after a wait
that doubles with each failure in a row (an hour at most), as a new one with its own `decision["idem"]` (the first
key only after an unknown outcome) — a SALE that failed only once a venue check after it shows it did not happen. A
sale (`accept`, `closeout`) act() confirmed is a fill at once — its `qty_filled` (else its qty; 0: nothing sold —
failed, decided again) under its `venue_ref`; what an `order` filled at once, or a sale filled in part (`ok` true or
false), is its `qty_filled`: report the same fill from verify() under that id, or under the venue's own id with the
act's `idem` — a sale is counted once however the app learns of it; until the ledger takes it off, and while a sale or an
order is on its way, it is off `available_qty`. A venue showing more on offer (`qty_seen`) than may still be sold is a
mismatch: a listing left up for units sold elsewhere.

## The kit (`exit/hcb_exit.py`, reference implementations — import them)
- `bound(price, tick=, floor=, cap=)` — tick first, then floor and cap. Every price you return goes through it.
- `buy_box_step(now, memo, rival, undercut_pct=, restore_pct=, pulse_minutes=, cycle_minutes=, …)` — rival 100,
  undercut 2 %, restore 1 %, 5 min under every 60 min → 98, then 101. `aggressiveness(…)` = drop × time-under share ×
  pulses a day.
- `pace_step(ask, q0, target, sold, prev_e, gain=, acceleration=, max_step_pct=)` — e = max(0, (C(t) − sold)/q0); a
  positive e cuts min(max_step, gain·e + acceleration·max(0, e − e_prev)) %: q0 100, target 50, sold 30, e_prev 0.1,
  gains 10 and 5 → 2.5 % → 97.50 (rounded down onto the tick, one tick at least: 0.10 → 0.09). Hold when on pace;
  keep e in the memo. `pace_target(…)` for C(t) (linear or a custom curve). `zero_order_step(ask, zero_cut_pct=,
  tick=)` — the zero-order cut the same way.
- `comparable_estimate(comps, now=, lookback_days=, min_comps=, estimator=median|weighted_median|quantile)` — the
  estimate with its provenance, sample count and observation time; never reads a sale after `now`. A sale's time may
  be epoch seconds, ms or µs, ISO text or a datetime (`to_epoch`, the app's own reading) — the rows whose time cannot
  be read are counted in `why`.
- `forecast_gap_decision(opening_profit, projected_profit, gap_amount, hold_net=, cut_net=)` — hold or cut by
  expected net (a tie holds).
- `dealer_marginal_fill`, `dealer_block_choice`, `QuoteLedger` (an unchanged quote read again gives no new
  capacity), `ladder_rung` (from the top price down, liquidated by H).
- `book_sweep(bids, balance, tolerance_pct=)`, `ArrivalTracker` (position 7; a bid for 2 seen twice, then a fresh 3 →
  executed 5, balance 2), `horizon_closeout(…)` (cancel what is outstanding, the final sale on what is accessible,
  costs once, then write-off or net salvage).
- `tokens`, `keyword_scan(rows, keywords, fields)`, `cosine`, `rank` — the similar-item search.

## The situations (hints — decide from the instrument and what you know of the market)
- **Buy Box** (Amazon-style featured offer): the price follows a reference competitor, or our previous price. A rival
  present → jump under it for a short time, then restore just above it; the drop × the time under × how often is the
  aggressiveness the policy sets. No rival → reduce the price gradually toward liquidation: on track to the
  write-off date → no change; lagging → cut, with acceleration (the pace controller). Our own offer is never a rival.
  How aggressive the policy may be is the instrument's competition mode (research/INSTRUMENT.md, "Competition";
  `skills/competition.md`): `dump` ↔ a continuous undercut down to the floor (never below cost); `equalize` ↔
  pulse-and-pace with a time-under share of about 1 ÷ (competitors + 1); `preserve` ↔ no pulses, rare updates. A plan
  that cannot follow the mode is a discrepancy (`hcb instrument discrepancy --about terms`), never a quiet change.
- **Dealer / market maker**: only one party sets prices. Sell by the horizon or on a trigger (a reserve: a firm bid at
  or above it is accepted). A dealer that takes a ladder of prices: start from the maximum, walk down, liquidate what
  is left by H. Marginal tiers add up (2 @ 100 + 3 @ 95 selling 4 → 390); alternative block quotes: ONE qualifying.
- **Free market** (comparables): scan the market for similar items, price with the best estimate, then mark down until
  it sells through. Keep P34's predicted profit in view: while sales track the prediction, keep the price; when the
  projection falls behind by more than the policy's `forecast_gap_amount`, compare holding and cutting by expected net.
- **Deep order book**: close the whole position at the spot price, or rest a limit order.
- **Shallow order book**: sell as fresh bids arrive, never counting a bid twice, until H.
- **More cases**: an auction that did not sell → relist with the reserve, a lower start next time · consignment → no
  price control: track the remittance · best offer / negotiated → auto-accept above one threshold, decline below
  another · several venues → retail first, the dealer at the route's switch day, else by H (a cascade) · perishable or expiring items → a steeper pace
  near expiry · our size moves the price → tranches (TWAP) · seasonal demand → a custom pace curve · the reference is
  stale or missing → wait, the previous valid price within its age, or the fallback source (the policy's
  `missing_reference`; under `wait`, or with no policy, the app itself holds every priced decision but the close-out
  at H while its data check finds the reference too old) · lots and bundles → split or whole, whichever nets more (never under `block_sale` / `patient_block`: whole) · venue rate limits → a cadence no
  faster than the venue allows · fees and currency → decide on the price net of fees, in the venue's currency ·
  cancel-replace races and late fills → verify() reconciles, the remaining quantity only goes to the close-out.

## Data and the similar-item search
**The labels decide the reference.** P34 learns from the history's outcomes, reconstructed by the methods of
`research/LABELS.md`; the exit must sell by the same rule, or P34's predictions describe a sale the business never
makes. Take the reference those methods use — the one that credits a fill and the one that prices the close at H: the
same item identity (the exact item, or similar ones), the same window from the buy (never longer than H) — and name
them in `plan.json` → `labels` (gate item 13). Search for similar items only where those methods do, or where the
instrument's exit policy or the member says so (for example: the labels credit sales of the exact card,
grade and grader inside the position's 21 days; then a repricer may not close out at any comparable sale of 42 days, nor
fall back to keyword and embedding matches).

The reference must come from data the collectors keep collecting (`plan.json` → `reference.tables`: each table, its
fields, how old it may be). What the policy's reference needs and the data does not have → add or fix a collector
(`hcb collector add`), or ask the member. **Keywords first** (where similar items are searched for at all): an item's own title words, plus terms you add, `-word`
excluding one — `hcb exit discover --table data/raw/listings.parquet --keywords "{title}, -foil"`. Only when keywords
find too little: embeddings — `hcb exit discover … --method embeddings`, or your own files through `hcb embed --in
titles.txt --out vectors.jsonl` (cached: a text is paid once). From the repricer: `hcb_exit.embed(titles)` for
listings, `hcb_exit.embed(titles, query=True)` for the items you look for (the model's instruction goes in the text —
leave input_type out: any provider then serves it); it raises `hcb_exit.EmbedUnavailable` when embeddings cannot be
had now (Robots off, a spending cap, no gateway, the gateway busy) — use keywords then. A blank title is never
embedded (the kit refuses it). `comparable_estimate` reads a row by field name: dicts, sqlite3.Row, pandas rows.

## Commands
```
hcb exit show                            the exit system: the instrument's exit, the plans, the gate, the service,
                                         the mode and "Autopilot: exit / execution"
hcb exit discover --table PATH --keywords "{title}, -foil" [--field F] [--price-field F] [--method keywords|embeddings]
                  [--sample N] [--time-field F] [--min-comps N] [--min-score S]
                                         price discovery on the collected data for a sample of the items (gate item 3)
hcb exit retro --file exit/retro.json    your retro test of the initial price on past data (gate items 4 and 5)
hcb exit plan --file exit/plan.json      record the exit plan (the exit robot; its gate runs next)
hcb exit test                            the app runs exit/repricer.py once, dry, as the exit service: its decisions,
                                         errors and heartbeat (gate items 10 and 12)
hcb exit gate                            the app judges the exit gate ("## The checklist" below)
hcb exit record --position ID --price P --kind list|reprice|fill|… [--status confirmed|planned] [--note "..."]
                                         a price you set or saw yourself (a test of act() — only with "Autopilot:
                                         exit / execution" ON)
hcb exit state|decisions|result|heartbeat   the exit service's own calls (state: a dry view for you)
hcb embed --in FILE --out FILE [--model M] [--input-type search_query|search_document]   vectors for the texts (one
                                         per line, or JSON lines {id, text}) through HyperC's data gateway — cached,
                                         billed per new text; keywords first, embeddings when they fail
```

## The plan (`exit/plan.json`)
```json
{"reference": {"source": "comparable sales in the collected eBay sold listings",
               "tables": [{"path": "data/raw/sold.parquet", "fields": ["title", "price", "sold_at"],
                           "time_field": "sold_at", "max_age_min": 120}],
               "similarity": {"method": "keywords", "terms": "{title}, -foil", "fields": ["title"], "min_comps": 3}},
 "price_formula": "median of the comparable sales of 42 days, then the pace markdown",
 "floor": 2.0, "cap": 40.0, "tick": 0.01,
 "cadence": "30m", "cadence_why": "listings change a few times a day; the venue allows 5,000 calls a day (a Buy Box: at most its pulse)",
 "verify": "6h", "data_needs": ["sold listings with title, price and sale time, every day"],
 "venue": "ebay", "terminal": {"final_sale": "take_available", "residual": "write_off"},
 "labels": {"fill": "next_similar_sale", "close": "similar_sales_liquidation", "identity": "similar", "window_days": 30}}
```
Optional sections: `labels` {fill, close, identity: exact|similar, window_days} — the label methods the sale follows
(gate item 13, "The labels decide the reference" below), `pid` {gain, acceleration, max_step_pct, curve}, `buy_box`
{undercut_pct, restore_pct, time_under_min, cycle_min}, `dealer` {tier_basis, walk, step_min, liquidate_by_h,
reserve}, `book` {tolerance_pct, depth_terms, limit, tranche_pct}, `memory_mb` (the most the service may use — it is stopped above it; it reserves
what its runs measured, 64 MB at least), `task_tolerance_pct`, `notes`. The cadence: 5 s to 30 days — as fast as
the market moves, no faster than the venue allows. The policy's floor, cap, reserve, limit and a table's
`max_age_min` bind; the plan may only tighten them (a looser figure in the plan is ignored). A table's `max_age_min`
is how old its data may get between two collects: its collector's cadence and the time a collect takes, never the
cadence alone (the app allows a quarter more, 60 min at most, for a late collector — then the exit waits).

**Pictures and texts of the listings**: `skills/listing-images.md`. When the listings need their own, add `"content":
{"required": true, "venue": "ebay", "account": "<the venue's Vault entry>"}` to the plan: a new listing then waits until its
content is ready, and the app hands it to `act()` with the act that makes the listing (`list`, or a `reprice` of goods that
have none yet) and with `revise`; the answer's `content_sha` says that it is on the listing, and the gate refuses a repricer
that never answers it. A new price carries none: change the price alone, of the listing `decision["listed_ref"]`. The kit
`exit/hcb_images.py` puts the pictures on the venue before that; `act()` never uploads, and never takes a picture or a text
from anywhere else.

## Before execution: discovery, the retro test, the dry run
1. `hcb exit discover …` — price discovery on the collected data, for a sample of the items (`--time-field` names
   the column of each sale's time when the plan's `time_field` does not).
2. The retro test: run your pricing on past items — the initial price it finds against what they sold for, the
   sell-through, and for a pace markdown whether the controller converges — into `exit/retro.json`
   ({method, items: [{key, initial_price, comparables, realized_price, predicted_profit, sold_qty, days_to_sell}],
   summary: {median_error_pct, sell_through, converged, notes}}), then `hcb exit retro --file exit/retro.json`.
3. `hcb exit plan --file exit/plan.json`, then `hcb exit test`: the app runs your repricer once, dry, exactly as the
   service will — every position must get a decision or a stated hold, without an error, and its heartbeat must reach
   the app. It exits 75 when the memory for it is not free on the shared host: that is never `hcb blocked` — the app
   runs the dry run and the gate again by itself; end with `hcb done`, saying the dry run waits for memory.
4. `hcb exit gate`. Fix what fails and run it again. It exits 75, too, when a table it reads has no memory free on
   the shared host: the app then runs the gate again by itself — try it once more after a minute if you like, then
   end with `hcb done`, saying the gate waits for memory (never `hcb blocked`, never a rebuild for that).

## The checklist

The app judges each item from what it holds (PASS, FAIL, UNVERIFIED, N/A, with its evidence); `hcb exit gate` says
where it stands. Automatic execution needs every must item and every applicable item to pass (the member may accept a
failing item that is not a must, on the Execute tab) and your `verify(state)`; the checklist mode runs once items 1, 2,
3, 4, 9 and 10 pass — no price, not even the member's checklist, before price discovery and the retro test. A warning
(item 13) holds neither: fix what it says all the same. The gate goes out of date when the plan, the repricer, the
instrument version or its exit policy changes.

1. **Must — The instrument's exit is bound.** A bound exit policy (no missing setting, no error, no conflict with the
   route), or the route's own sale with its terms in the plan (the floor, the final sale); a trigger exit whose level
   is unbound fails until the member binds it.
2. **Must — The data collected covers the reference.** Every table the plan names exists, holds its fields and at
   least one row, and is no older than the reference may be (`max_age_min`: the stricter of the policy's and the
   table's, and a quarter of it more, 60 min at most, while its collector is late) — by its newest row's `time_field`
   when the plan names one; a reference read live from the venue shows in the dry run.
3. **If required — Price discovery tested.** At least `min_comps` matches (the policy's at least) for 80 % of the
   sampled items, among the sales within the policy's `lookback_days` (`hcb exit discover`; the table needs its time
   field: the plan's `time_field`, `--time-field`, or a column named ts, sold_at, completed_at …); not applicable when
   the reference is a dealer's quote or the book itself. When the price comes from similar items (the comparables
   reference, the plan's keyword or embedding similarity) it is a must: never accepted.
4. **Must — The initial price is retro-tested.** The retro test on past data: three items or more with the price they
   sold for (`realized_price`), the initial price within 50 % of it (the median error, computed by the app).
5. **If required — PID-like regulation configured.** For a pace markdown or pulse-and-pace update: the gain, the
   acceleration and the maximum step bound, and the retro shows the controller converging.
6. **If required — Buy Box jump-under configured.** For the Buy Box profile's pulse-and-pace update: the undercut %,
   the restore %, the time under shorter than the cycle — its aggressiveness shown.
7. **If required — Dealer ladder configured.** For a dealer exit: the tier basis, the walk from the top (`walk`:
   top_down — none for whole-block quotes), the liquidation by H — unless the final sale is residual only (then the
   plan does not liquidate).
8. **If required — Book depth handling configured.** For a deep or shallow book: the depth terms and the tolerance, a
   limit or a tranche (the plan's or the policy's own), or selling on arrival.
9. **Must — Floor, horizon, final sale and residual bound.** The floor, H, the final sale rule and the residual
   (write-off or net salvage).
10. **Must — Dry run.** `hcb exit test`: a decision or a stated hold for every position, no error. With no position
    and no portfolio yet it stays unverified — no rebuild needed: the app runs it again itself once one is open.
11. **If required — Venue action tested.** With automatic execution on: act() changed a price on a test listing (`hcb
    exit record … --status confirmed`), or the member marked one price as set. Automatic execution needs
    `verify(state)` too: while the dry run has not shown one (an older dry run did not look: `hcb exit test` again)
    the item fails as a must — never accepted. The checklist mode needs none.
12. **Must — Health.** The dry run's heartbeat reached the app.
13. **Warning — The sale follows the history's labels.** The plan's `labels` name the label methods its sale follows
   (the fill's and the close's at H — methods of the labels report, `research/LABELS.md`), a window no longer than H,
   and an exact item identity is never searched for by keywords or embeddings. A warning: shown on the Execute tab, it
   holds neither the checklist nor automatic execution.

## Never
- Never below the floor, the reserve or the limit (but the policy's close-out at the horizon), never above the cap,
  never a quantity the business does not hold, never a buy.
- Never a manipulative pattern (support.json `not_allowed`): no shill bids, no wash trades, no pushing a reference price
  down to buy back, no spoofed depth.
- Never a secret in the plan, the repricer's output or the log: keys come from the Vault inside `act()`.
