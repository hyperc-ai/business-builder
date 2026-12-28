---
description: The scheme - every party of the business in order, its side and site; its timeline (the trade clock); the market summary.
---
# The scheme: how this business makes money

The member reads the scheme at the top of the Market tab: one table that says where
the business gets its deals, where it sells or liquidates what it bought, who pays, and in which general steps. Their
own agent reads it too (`GET …/scheme`, `research/SCHEME.md`). It is the result of your discovery, kept current.
Beside the table the member sees its **timeline** — a plot of the trade's clock (below): when the business buys, how
long until it can sell, how it sells, when what is left is written off.

## When

- **Discover, step 4** — after `research/discovery.md`: the first scheme, with its timeline. Discover's exit check
  needs both.
- **After the execution research** (`research/execution.md` changed): the buy, sell and payment steps again.
- **After a Rework**: the old scheme is out of date — record it again.
- **When the member asks** ("Ask the robot to update it" — that run does only this) or the app tells you it is
  missing or out of date (`hcb whoami` shows `scheme`; the daily data-status run may carry the line).
- **Whenever a party, a site or a step changes** — a new source of deals, another place to sell, a new payment step.

## How to record

`hcb scheme schema` prints the format and an example. Write `research/scheme.json`, then
`hcb scheme report --file research/scheme.json --why "what changed"`. Every error comes back at once: fix them all
and resend. The app writes `research/SCHEME.md` from it (never edit that file).

```json
{"summary": "Deals come from the dealer auction's weekly catalogue; we resell on the dealer platform within 8 weeks; the member pays the auction invoice.",
 "steps": [
  {"n": 1, "party": "Midwest dealer auction — weekly catalogue", "side": "buy", "role": "deals",
   "url": "https://auctions.example.com", "what": "The catalogue is published 48 h before the sale; the robot reads it",
   "next": "Step 2 — P34 picks the lots", "next_n": 2, "who": "robot", "status": "live"},
  {"n": 2, "party": "HyperC P34", "side": "none", "role": "decision", "url": "https://hyperc.com",
   "what": "Picks the lots and quantities from each catalogue", "next": "Step 3 — the bids", "next_n": 3,
   "who": "app", "status": "live"},
  {"n": 3, "party": "Midwest dealer auction — bidding", "side": "buy", "role": "payment",
   "url": "https://auctions.example.com", "what": "The member places the bids and pays the invoice (hammer + 12 % fee)",
   "next": "Step 4 — transport", "next_n": 4, "who": "member", "status": "needs_login", "vault": "auction login"},
  {"n": 4, "party": "Freight broker", "side": "none", "role": "logistics", "url": "https://freight.example.com",
   "what": "Moves the machine to the dealer's yard", "next": "Step 5 — the resale", "next_n": 5, "who": "member",
   "status": "planned"},
  {"n": 5, "party": "Dealer resale platform", "side": "sell", "role": "liquidation", "url": "https://dealers.example.com",
   "what": "Listed within a week; unsold after 8 weeks it goes to a dealer at 60 % of the price guide", "next": "",
   "next_n": null, "who": "market", "status": "planned"}],
 "timeline": {"cycle": "long", "clock": "the hammer falls on a lot we won",
  "phases": [
   {"kind": "auction", "side": "buy", "label": "Weekly catalogue: bidding", "start": "-2d", "duration": "2d",
    "venue": "auction", "probability": 0.3, "step": 3},
   {"kind": "acquire", "label": "Lots won at the hammer, invoice paid", "start": "0", "how": "immediate",
    "venue": "auction", "step": 3},
   {"kind": "lead", "label": "Pickup and freight to the dealer's yard", "start": "1d", "duration": "6d", "step": 4},
   {"kind": "sellable", "label": "Listed on the dealer platform", "start": "7d"},
   {"kind": "sell", "label": "One dealer buys the machine", "start": "7d", "duration": "7w", "how": "one_off",
    "venue": "find_customer", "probability": 0.65, "step": 5},
   {"kind": "settle", "label": "The platform pays out", "start": "7d", "duration": "8w"},
   {"kind": "cutoff", "label": "Unsold at 8 weeks", "start": "8w"},
   {"kind": "liquidate", "label": "Sold to dealers at 60 % of the guide", "start": "8w", "duration": "2w",
    "how": "over_time", "venue": "direct", "recovery": 0.6, "step": 5}]}}
```

For a market like t5market the chain is short: the public history API (data), P34 (decision), the session desk's
agent cart (buy — the robot fills it through the API), the checkout (buy, payment — the member pays), the desk's demand
over the horizon (sell, liquidation). `hcb scheme schema` shows it.

## What a good scheme is

- **Every party, in the order the business works** — where the data comes from, who decides, where it buys, how it
  pays, how the goods move, where it sells, what happens to what does not sell. 3 to 10 steps for most businesses.
- **A side for each**: `buy` (deals come from here), `sell` (sold or liquidated here), `both`, or `none` (data,
  decision, logistics, fees). A trading business has at least one buy and one sell step; a business that genuinely
  has none says why in `summary` (the app warns, it never refuses it).
- **The party's site** in `url` — its home page or its documentation, the address the member would open. Never a
  personal link: no query string, no `#…`, no token or private document id in the path.
- **Never a cart or checkout link** — not in `url`, not in any text (`what`, `summary`, `evidence`…): they carry the
  member's token; the app refuses them, and a personal link in a text too (a query string, a `#…` or a token-like
  path part — even a probe cart no trade holds yet). Say "the cart's checkout link" in words.
  Never a secret anywhere: a login is named by its Vault entry (`vault`: the entry's NAME — `hcb vault list`), never
  its value.
- **`what`**: what happens there, in the member's words, with the numbers that matter (fees, horizon, cut-off).
  **`next`**: the next step in words ("Step 4 — pay the cart"), `next_n` its number (null for the last).
- **`who`** acts there (robot, member, market, app) and its **`status`**: `live`, `planned`, `needs_login`,
  `blocked`, `unknown` — honest: a step you have not tried is `planned` or `unknown`.
- `evidence` (optional): where you found it — `research/discovery.md`, `research/execution.md`, a page.

The app warns when a data source of your status report, or the market's own site, is in no step: add it, or say in
`what` of the step that covers it why it is the same party.

## The timeline: the trade's clock

`timeline` in the same document: `{cycle, clock, phases[]}`. The member sees it as a plot under the summary — one row
per lane (buy, lead time, sellable, sell, write-off, cash), the X axis in seconds, minutes, hours, days or months as
the span needs. It answers the questions every menu depends on, so **every menu is assembled by it** (the menu
prompt carries it as THE TRADE'S CLOCK).

- **`cycle`**: `long` — the business buys, holds, then sells; `short` — it SELLS FIRST (a pre-sale, a short, a
  dropship order), owes the goods (a liability), then buys and delivers them.
- **`clock`**: what t = 0 is, in words — the opening leg: the purchase of a long cycle ("the cart is paid", "the
  hammer falls"), the sale of a short one ("the customer's order is accepted").
- **`phases`**: 2 to 16, each `{kind, label, start, duration}` — times after t = 0 as seconds or `"90s"`,
  `"15min"`, `"36h"`, `"2d"`, `"8w"`, `"3mo"`, `"1y"` (`"1d 12h"`; `m` is minutes, `mo` months; a moment has
  `duration` 0 or none). Kinds:
  - `auction` — a bidding period (`side` buy: we bid to buy; sell: we auction what we sell); the only phase that may
    start before t = 0 (the bidding that ends at the hammer). `probability`: the chance we win.
  - `acquire` — the buy: a long cycle's first one opens at t = 0; a short cycle's buys come after the sale (the
    cover).
  - `lead` — a wait the PROCESS imposes and cannot shorten: delivery, transfer, settlement of the buy, inspection,
    grading, listing, a trade lock, the venue's cadence — one phase each, at its real length, however long (a short
    cycle: the delivery to the customer).
  - `hold` — a wait ON PURPOSE: the business could sell (or cover) sooner but keeps the position for a later price or
    demand ("hold each card seven days, then sell to the buy bot"). That is predicting the future — say it as a
    `hold`, never as a lead.
  - `sellable` — when it can be sold: a moment (at once), or a period when it becomes sellable bit by bit (a lot
    that arrives in parts). A short cycle: delivered — the liability is closed.
  - `sell` — the sales period. A short cycle's first sale opens at t = 0.
  - `liability` — a short cycle only: from the sale until it is bought and delivered.
  - `cutoff` — the write-off point (a moment): what is still unsold is written off — a short cycle's delivery
    deadline. `recovery`: 0 when it is written off to zero.
  - `liquidate` — after the cutoff: what is left is sold off (`recovery`: the share of the purchase cost it returns)
    — a short cycle's forced cover.
  - `settle` — the money moving: a marketplace's payout days after the sale, a settlement.
- **How a buy or a sale fills** — `how` (required on `acquire` and `sell`):
  - `immediate` — at once, at the quoted price: a sale to a market maker, the buy box, the order book's top.
  - `over_time` — units fill through the window (a sales rate; `share`: what is filled by the window's end).
  - `one_off` — ONE fill somewhere in the window, with a `probability` (a unique item finds its buyer; a bid wins).
- **Where it fills** — `venue` (required on `acquire` and `sell`): `market_maker` (a dealer that always quotes),
  `order_book` (bids and asks on an exchange), `buy_box` (a marketplace's featured offer), `auction`,
  `find_customer` (a listing waits for a buyer), `direct` (a fixed-price deal: a supplier's order, a listing bought
  outright).
- `step`: the scheme step the phase happens at (its `n`); `note`: the number that matters.

**Immediate or time-delayed — by the REASON of the wait, never its length.** Every wait before the way out (the
first sale of a long cycle, the cover of a short one) says why it is there:
- the way out is a quoted, immediate fill (`how`: immediate) and every wait before it is a `lead` — the process cannot
  be faster — → **immediate arbitrage**, however long the lead (high-frequency when it is all done within 5 minutes;
  else "after a 15 min process lead");
- a `hold` anywhere, a way out that fills `over_time` or `one_off`, or a wait before the way out that no `lead` or
  `sellable` point explains → **time-delayed arbitrage** (P34 predicts the future: what sells, when, at what price).
  An unexplained wait is warned about — say what it is.

Ask of each wait: could the business sell (or cover) earlier if it wanted to? No — a `lead`. Yes, it waits for a
better price or for demand — a `hold`. Say the real lengths: a market maker 3 s after the buy is immediate even with a
2-day payout after it (`settle`); a bot trade that takes 15 minutes to open is a lead, and the sale to the buy bot
right after it is still immediate.

```json
{"cycle": "long", "clock": "both orders are sent", "phases": [
  {"kind": "acquire", "label": "Bought on exchange A's book", "start": "0", "how": "immediate", "venue": "order_book"},
  {"kind": "sell", "label": "Sold to exchange B's market maker", "start": "2s", "how": "immediate", "venue": "market_maker"},
  {"kind": "cutoff", "label": "A leg not filled in 30 s is closed at market", "start": "30s", "recovery": 0.98},
  {"kind": "settle", "label": "Both exchanges settle", "start": "0", "duration": "1d"}]}
```

A wait on purpose — bought, deliverable within the half hour, but held seven days for the buy bot's later price:

```json
{"cycle": "long", "clock": "the member pays the dealer's order", "phases": [
  {"kind": "acquire", "label": "The dealer's cards at their ask", "start": "0", "how": "immediate", "venue": "direct"},
  {"kind": "lead", "label": "The order bot delivers", "start": "0", "duration": "30min"},
  {"kind": "sellable", "label": "The cards are in the collection", "start": "30min"},
  {"kind": "hold", "label": "Held for the D+7 buy-bot price", "start": "30min", "duration": "7d"},
  {"kind": "sell", "label": "Sold to the buy bot", "start": "7d 30min", "how": "immediate", "venue": "market_maker"},
  {"kind": "cutoff", "label": "Unsold at D+14", "start": "14d", "recovery": 0}]}
```

A short cycle, in reverse — the sale, the liability, the buy, the delivery, the deadline, the forced cover:

```json
{"cycle": "short", "clock": "the customer's order is accepted at our listed price", "phases": [
  {"kind": "sell", "label": "Customer order on our storefront", "start": "0", "how": "immediate", "venue": "buy_box"},
  {"kind": "liability", "label": "We owe the item", "start": "0", "duration": "5d"},
  {"kind": "acquire", "label": "Bought from the cheapest supplier", "start": "1h", "duration": "2d", "how": "over_time",
   "venue": "direct", "share": 0.95},
  {"kind": "lead", "label": "Supplier ships to the customer", "start": "2d", "duration": "3d"},
  {"kind": "sellable", "label": "Delivered", "start": "5d"},
  {"kind": "cutoff", "label": "Promised delivery date", "start": "5d"},
  {"kind": "liquidate", "label": "Not delivered: refund and the marketplace's penalty", "start": "5d", "duration": "1d"}]}
```

**Assembling a menu by it.** Today's deals are those executable at t = 0 by this clock; a historical deal's outcome
is what it sold between its sellable point and the cutoff, then the liquidation's recovery — no sale counts after the
cutoff, and a deal younger than its cash-back time is not settled yet (its profit stays blank). The description's
`## Horizon and write-off` and the pipeline check's `timing` (`skills/applicability.md`) state the same delays — the
app warns when the timing and the timeline disagree. When a menu's data shows the clock changed (a longer lead time,
a new cutoff), assemble by the market's facts, say so in `hcb menu ready --why`, and record the corrected timeline
after the menu is ready — never before it.

**It is the instrument's clock.** The steps and the timeline implement the business's instrument
(`research/INSTRUMENT.md`, `skills/instrument.md`): its buy arrangement, its operations, its exit, its horizon H and
its close rule. A long horizon has a long cycle, a short one a short cycle; a short (`short.cover`) runs reversed —
the sale first, then the cover. The cash back should be near H, the instrument's capital freeze control (unbound, the
app estimates it from this timeline) — say why when it is not.

## Beside it: the market summary (for people)

`market_summary.md` (the business folder's root) says what this market is, for people: the Market tab's first card
and, when the member publishes the market, the Market Store card. It is never sent to P34 — P34's text is
`business_description.md` (the economics, the data dictionary); keep the two apart.
- **When**: with the scheme at the end of Discover, after a Rework, after the execution research, before a publish
  run (publishing waits while it is a draft), and once when the daily data-status run asks for it.
- **Format** (markdown): an optional `# ` heading, then ONE paragraph of at most 200 characters — the store card's
  line — then the long text: what is traded, who it suits, where the deals come from and where they are sold, how
  outcomes are learned, what it takes to operate. At most 8,000 characters.
- **Never**: the member's private numbers (budget, capital per cycle, accounts, P&L), credentials, cart links, this
  session's facts (today's menu, ids, counts). It becomes public when published.
- **Record it**: write `research/market_summary.md`, then `hcb market summary --file research/market_summary.md
  --why "…"`. When the member wrote the current one, your text waits for them as a proposal — that is by design.
  Never write `market_summary.md` itself: the app checks it after your run (the member's text is put back).
