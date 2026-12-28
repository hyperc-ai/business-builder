---
description: The cost structure - every cost of operating the business in research/COST_STRUCTURE.md; describe it once, then follow it
---
# The cost structure: describe it, then follow it

The business's **cost structure** is every cost of operating it, from the purchase to the cash back — one
**component** per row and its **value**: the number (an amount, a rate, 0) with the sentence that explains it — the
basis (per unit, per order, % of the sale, per month), the provider (the carrier and its service, the 3PL, the
payment processor, the data source, the ad channel), where the number comes from, and how it is **carried** in the
data. The member sees and edits the same table on the **Cost structure** tab (between Market and Data).

- `research/COST_STRUCTURE.md` — the app's copy of the recorded table (never edit it). AGENTS.md carries one line
  about it; stage and menu prompts carry the table with the check of that moment ("COST CHECK").
- `hcb costs show` (also `hcb whoami` → `cost_structure`) — the rows with their ids, kinds and writers, whether THIS
  run may record it (`you_may_record`, `why`), a rebuild not done yet, an open question, the last check.

## Every kind of cost

Every row has a **kind**; every kind but `other` is described — a cost the business does not have is a row too:
"0 — none: <why>". `hcb costs schema` lists them with what each covers:

| Kind | What |
|---|---|
| `purchase` | what one unit is bought for and what it takes to bring it in (landed: price, buyer's premium, inbound freight) |
| `venue_fees` | the selling (and buying) venue's fees and commissions, listing fees, subscriptions |
| `payment` | card, PayPal, Stripe or wire fees, currency conversion |
| `shipping` | outbound and return shipping: the carrier and service, its rate |
| `fulfilment` | a 3PL's pick-pack and storage fees, the business's own handling, packaging |
| `holding` | the cost of capital tied up while a position is held, storage over time, insurance |
| `returns` | returns, refunds, items written off at the deadline and what disposal recovers |
| `taxes` | sales tax / VAT, import duties, customs brokerage |
| `data` | the data sources the robots collect from: APIs, scrapers, HyperC services and archives |
| `customer_acquisition` | ads, promotions, marketplace advertising — or none, and why |
| `other` | anything else |

**Each cost is carried ONCE** — in `unit_cost` (landed), in `Sales.unit_fee` / `unit_holding_cost`, in the
realized-profit formula, or as a fixed cost never sent to P34 (a monthly subscription, a 3PL minimum) — and the
value says which (applicability item 11: complete accounting, never double counting). P34's own fee and the robots'
running costs are never in it as a unit cost (the projections subtract them).

## When you record it, and when you follow it

You RECORD it (`hcb costs set`) only when `hcb costs show` says `you_may_record`:
- **Discover's own cost step** ("Discover · Cost structure"): after the rest of Discover, before any data is
  collected, one run thinks the costs through — every kind, today's rates (`hcb web search`, `hcb web fetch`), how
  each is carried — records the table, and brings the description's `## Costs and fees`, its parameters and the
  decision line item's Price and cost in line with it. Discover's exit needs it.
- **None is recorded** (a business from before cost structures): describe what the business pays NOW — recording
  changes nothing else, nothing is rebuilt.
- **The member's instruction** ("Change the cost structure": another carrier, a 3PL, a processor, a data source, an
  ad channel): research it and record the table as they asked — in this run you may change and remove their rows.
  Past Discover the app files a business change that re-assembles the menus with it before the next fit.
- **A correction** the member chose ("Change the cost structure to match the business"): record what the business
  really pays — their rows included where they are wrong (nothing is rebuilt).

Everywhere else you FOLLOW it: every label, menu, cart and exit floor uses exactly these costs. What does not match
is a **discrepancy** — `hcb costs discrepancy --what "…"` (the component, what the business actually pays, the file
or number that shows it): ONE question to the member, it holds nothing — go on by the recorded table. They decide:
the table changes to match the business (a correction robot records it), the business is rebuilt to follow it (the
menus re-assembled before the next fit), or both stay. When you checked it and it is right: `hcb costs checked
--note "what you compared it with"`.

The checks come at defined moments, each prompt says which: Discover's cost step, Collect data's labels, every
menu's assembly, Execute's cart, each Operate pass, a business change at Discover, the member's edit (the rebuild's
own run), the daily data-status run every 14 days, and the member's "Check it now".

**The member's rows** (marked `member` in the file, `by` member or agent in `show`) are theirs: keep them exactly as
they are (same id, component and value) — you may only set their `kind`. Wrong? A discrepancy, never an edit —
except in their own instruction run and the correction they chose, and even there never a row they edited after
your run started (`hcb costs show` again, keep it as it is now).

## A change the member makes

A save on the tab (or their instruction's record) past Discover files a **business change of kind `costs`** that
enters at First menu (`hcb change show` says what this stage lacks): re-assemble the history with the new costs —
every historical menu's unit_cost, the Sales fees and every label's realized profit recomputed through the table
scripts (never by hand), then the current menu — bring the description, its parameters and the line item in line,
`hcb labels report` again, then **`hcb costs rebuilt --note "what you recomputed"`** — the app's only sign that the
history carries the new costs (a routine labels report is not) — `hcb p34 validate` until it passes, `hcb change report
--stage assemble`. The next fit waits for exactly that, whatever path reaches it: while the table is not built, no
fit goes before `hcb costs rebuilt` and a validate after it — also when another business change carries the member's
save (its First menu says so), or when the "NOT REBUILT YET" line reaches a menu's First menu. A fit already sent
finishes first; positions placed before keep their costs.

## Commands

```
hcb costs show                                  the table, who may record it now, a rebuild pending, a question
hcb costs schema                                the format, every kind with what it covers, the rules, an example
hcb costs set --file research/cost_structure.json --why "…"     the WHOLE table (rows you keep with their id)
hcb costs discrepancy --what "…"                the business's costs differ: the member decides (one question)
hcb costs checked --note "…"                    you compared it with the evidence and it is right
hcb costs rebuilt --note "…"                    the history and the menu re-assembled with the current table (First
                                                menu or Collect data, after `hcb labels report`; refused to a run that
                                                started before the table's newest version: end it, the next one does)
```

The file `research/cost_structure.json`:

```json
{"rows": [
  {"id": "c1", "component": "Card purchase", "kind": "purchase",
   "value": "Ask price on the listing + $0.30 buyer fee per order; paid at checkout — unit_cost"},
  {"component": "Marketplace fee", "kind": "venue_fees",
   "value": "13.25% of the sale price + $0.40 per order (eBay trading cards) — Sales.unit_fee"},
  {"component": "Customer acquisition", "kind": "customer_acquisition",
   "value": "0 — none: buyers find listings through the marketplace's search; no promoted listings"}]}
```

`set` refuses — every problem at once — a row without its kind, a value of yours without a number, a kind not
described, a member's row changed or removed (outside their instruction run), a secret, and any run that may not
record it (follow it instead). Rows keep their ids; a row without one is matched by its component's name.
