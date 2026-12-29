---
description: Turning a P34 selection into executed trades - checklist, carts, autopilot rules, positions and monitors.
---
# Execution: from selection to positions

## The checklist is the member's to-do list
Every action the member must take is one `hcb checklist add` item, in order, with clickable links:
`--category registration` (KYC, a licence), `execution` (open the cart, pay, confirm),
`data` (exports only they can download). A key or a login the member must give you is never a checklist item:
`hcb vault request NAME --kind …` is that item (its button opens the Passwords & Keys page; `skills/browser-and-vault.md`).
Nor is an account to open: `hcb register request SITE --url SIGNUP --why "…"` files that item. Never create an account
yourself: the member opens it or lets the agent do it. Titles are imperatives ("Open the cart and pay before 14:00 UTC").
An item the member may skip starts with `Optional:` ("Optional: pass the KYC to raise the withdrawal limit"):
registration and execution items blink as blocking while the business needs the member — optional ones never do.
An execution item belongs to the menu it was written for: once a later menu's portfolio waits, an older one (a cart
for a session that closed, a payout with no position, a setup item from before the first menu) reads "From an earlier
menu — may no longer apply" (or "From before the first menu …"), never blinks nor counts, and the app puts your
own away three days after a later menu finished (never a payout or withdrawal: mark those done when they are). So
write each menu's cart item anew after `hcb trade propose`, with any funding step this cart needs — the same title
as an earlier menu's item replaces that one, even when only its numbers differ ("… Menu #13 …" → "… Menu #14 …";
the reply says `replaced`).
A step about one portfolio or the open menu takes `--portfolio N` / `--menu ID` ("After payment, mark portfolio #143
placed" → `--portfolio 143`): it is put away when that portfolio ends or that menu closes. Never for a step after
its end — "request the payout once #310 settles" is added without, once it settled.
Registration items (accounts, KYC) stay needed; one written again in other words ("Step 3: Create the Stripe
account …" after "Create your Stripe account …") replaces the earlier one — `hcb checklist list` first, and keep
one item per step.
Mark items done with `hcb checklist done ID` when you can verify them (e.g. the order appears via the API) — never
the member's price items of the exit system (ref `exit:…`): the member marks those set (Done, or the Execute tab's
"Mark as set"), and the exit service puts one away itself when it no longer applies.

## Never order again what we already hold
An item we already hold (an open position, or a placed portfolio not yet seen at the market — `POSITIONS.md`,
`hcb context` → `excluded`) stays in the menu. Propose P34's quantities anyway: `hcb trade propose` resolves each
line to the line it is on (its key, or the grouping's line — `identity.line`, the kit's `<line>@<menu>`), counts
the units every open position and placed portfolio of that line holds, and stores only the rest — P34's quantity
minus the held units, its expected profit scaled in proportion (an estimate), its `expected_units` lowered by the
held units; a line with nothing left is recorded as left out, already held. The reply lists them (`held_netted`).
So with any held row: propose FIRST (no `--checkout-url`), build the market's cart for the stored quantities
(`hcb trade size --id N` → selection), then `hcb trade cart --id N --size SIG --checkout-url URL --availability FILE`. A proposal that
brings a cart link while a line must be lowered is refused with the quantities (that cart holds units we hold).
Nothing left → `hcb menu no-trade --reason …`.

## Build the cart so the member only clicks "pay"
Prefer, in order: the market's cart/order API with an agent identity → a deep link that pre-fills the order →
an exact order sheet (`trades/<date>.csv`: key, title, qty, unit cost, total, link). Then
`hcb trade propose --fit SESSION --file trades/<date>.json [--checkout-url URL] [--valid-until ISO]` with lines
`[{"key", "title", "qty", "unit_cost", "unit_price", "expected_profit", "url"}]` (plus `unit_fee` — the market's
fee per ORDERED unit, on top of unit_cost — when it charges one, and `qty_options` when not every whole quantity
1..qty can be ordered; `expected_units` — how many units of the line you expect to sell while you hold it — when the
market's data says: the app caps the order size by it, Risk tab) — or a file
`{"lines": [...], "excluded": [{"key", "kind", "reason"}]}` naming the selected rows you left out for another reason
(the app adds the held ones itself) — `kind`: wrong_product | gone | price_moved | cost_unknown | unprofitable |
unverified | other. A listing that is not the item the history matched it to is `wrong_product`, with `item` (the
market's own listing id, the same on every menu), `title` and `matched_as` (what the history valued it as): the app
records it as a data defect your next labels report must correct (`skills/data-build.md`).
Re-check availability, price and identity right before proposing: a stale menu line is worse than none.
A menu has one unplaced portfolio: proposing again for it replaces the earlier one not placed yet — the app discards
it (nothing was bought; the reply's `replaced`) and builds and pays only the new one. Propose again only to replace
the last proposal, never to add a part of the menu.
**A line that groups several venue items** (the instrument's "Line items", `skills/instrument.md`): an order for q
units names the venue items it buys. Add `identity` to the line — `{"venue": "…", "line": "<the line's id>",
"items": [{"venue_item_id": "…", "units": 1, "unit_cost": 12.4, "title": "…", "url": "…"}]}` — the items of the
line ranked cheapest first whose units sum to q (the same rank the menu's option q was priced with:
`data/line_members/<rule id>/current_menu.*`), or the items the order names when the instrument says so. Leave it
out and the app fills it from that file. An item gone or repriced since the menu: take the next ranked item only
when the kit puts it on the same line (`line_of`) and the option's unit cost stays within the rule's tolerance —
otherwise lower the quantity. The app keeps what was placed and what it sold for (`ledger/placed_lines.csv` — the
record of our own orders and sales, never deleted; a line is EXACT once a position report named its items). The
member's order file (the Portfolio tab's CSV) lists one row per venue item to buy, from those items; the app titles a
line from its items' titles (keep `title` and `url` in the frame you `collapse`: `skills/p34-contract.md`).
Pass `--valid-until` with the time the market session ends (t5market: the session's close): the app
marks the cart expired after that, so the member is never sent to pay for a session that has passed.

## The member's portfolio size and budget
The member may choose a smaller SIZE of a portfolio on its Portfolios tab: the app builds sizes from your lines
(best return or confidence first, variety first, filled to the member's budget) — no new fit. The lines stay as you
proposed them; the size lives in the app (`hcb trade size`). The member's **portfolio budget** (`hcb whoami` →
`portfolio_budget`, AGENTS.md) is the most one portfolio should cost and wins over the description's
`budget_per_cycle`.
- Propose P34's whole selection: never drop lines or lower quantities for the budget yourself, never ask the member
  how to size a portfolio or about its capital.
- Autopilot ON, in this order: propose (no `--checkout-url` yet) → read the reply's `sizing` (the app may have sized
  it for the budget; no `sizing` → `hcb trade size --id N`) → build the market's cart for exactly
  `sizing.selection.lines` (the full selection when it is null) → `hcb trade cart --id N --size <sizing.sig>
  --checkout-url URL --availability FILE` → `hcb trade size --id N` says `ready_to_pay` → pay → `hcb trade commit N --size SIG` (the
  `sig` of that check — the member may change the size meanwhile, and a commit for another SIG is refused).
- Who pays: with autopilot ON a robot pays only a portfolio no one sized, or the size the app applied in its OWN
  propose — and only in an Execute run, while that run lasts. A size the member chose (or their "Back to the full
  portfolio"), the app's size applied in the propose of an Operate run, a side robot or a script (the reply's note
  says the member pays it: leave its cart to the cart robot), a size the app applied later, and a portfolio whose cart
  the member asked a robot to build (or a cart robot built — sized or not) are the member's to pay: `ready_to_pay`
  stays false — never pay it; a commit of it is refused and holds the portfolio.
- A script that builds or refreshes a cart (a monitor, a collector — a cart keeper) builds the size in use: it runs
  `hcb trade size --id N` itself (`selection.lines[].key/qty`, `full_sig`, `ready_to_pay` are stable keys).
- The cart robot (`cart_resize:<id>` task): when the member chose a size of a cart already built, a robot changes
  the market's cart to hold exactly it — only this portfolio's lines (another portfolio may share the account's
  cart) — and reports it with `hcb trade cart` (or, when the market cannot change the cart but its checkout lets the
  member pay chosen items only, `--member-picks --note '…'` — taken from any robot that does not pay the portfolio;
  the robot that pays it makes a checkout of exactly the size). It NEVER pays and never commits, autopilot ON or OFF:
  the member pays the cart it rebuilt (its `hcb trade size` says `ready_to_pay` false and tells it to build the
  cart, never to wait for itself; its `hcb trade commit` is refused and holds the portfolio). A report for a size
  the member changed meanwhile is refused: rebuild for `hcb trade size`. Once the member said they adjust the cart
  at checkout themselves (`cart.state` member_picks), a cart reported later stays theirs to pay. Its questions
  (`hcb ask`, `hcb blocked`) are the member's to answer: the cart is their money.
- An item the market does not sell now (sold out, limited, "unavailable" for this account) never stops a cart, and is
  never yours to drop, swap or lower, nor `gone` in a proposal (that is only a listing that no longer exists): propose
  it, put EVERY line of the size in use in the cart and leave such lines in it. A line the market refuses to add: go
  on with the others. Then read back what the market will sell of each line now (on t5market `available_qty` of each
  item of `GET /api/v1/carts/ID`) and report it in the same command as the cart: `hcb trade cart --id N --size SIG
  --checkout-url URL --availability FILE`, FILE written by a script as `[{"key": KEY, "available_qty": N}, …]` with
  every line of `hcb trade size` → `lines` (0: none of it is for sale, or it could not be added). When that is not
  everything, the app asks the member (keep it all, keep only what is for sale, or drop the portfolio), `ready_to_pay`
  stays false and no robot pays, autopilot ON or OFF: ask nothing yourself and end your turn. Keep the lines a script
  reports for a cart it refreshes in the same form.
- A cart robot says how far it is, for the member's card: `hcb progress PCT "…" --step access|items|availability
  [--done N --of M]`, every few lines.
- No cart link yet on a market whose robot builds carts (the propose left it unbuilt — e.g. over the
  description's budget per cycle): once the member sizes it or asks, a cart robot builds its FIRST cart — the
  member's request approves its total, so never refuse it as over the budget per cycle. "Prepare the cart"
  (the member's button, also named "… in the browser") sends the same robot: the market's API first where it
  builds carts; else its site, logged in with ONLY a Vault entry of that site (none → `hcb blocked --reason cant`,
  never a question or a hand-off); it stops at the cart or checkout page and reports `hcb trade cart … --in-browser`.
- With autopilot OFF `ready_to_pay` is always false (the member pays — even when your task, written earlier, says
  autopilot ON): never pay, never commit. A `hcb trade commit` then is refused and holds the portfolio like any
  refused commit — if you already paid, stop with `hcb blocked --reason need_user --explain '…'`.
- A refused `hcb trade commit` means you may have paid what the member no longer wants: never pay it again, stop
  with `hcb blocked --reason need_user --explain '…'`. The portfolio is then held — `ready_to_pay` stays false and no
  cart robot is sent — until the member checks the market and records what was placed (or says nothing was paid).
- A line without `unit_cost`, or two lines with the same key, cannot be checked against the member's budget:
  `ready_to_pay` stays false — propose one line per key, each with `unit_cost`.
- The option a sized placement took is `hcb trade list` → `placed` (key, qty) — use it for `historically_chosen` and
  when matching positions, never the line's proposed qty. A test trade (`test: true` in the list) is the exception:
  its result is an own outcome (`label_source` ours), but its rows are never `historically_chosen` — it was chosen to
  test an assumption, not by the business's policy.

## Autopilot
Only when `hcb whoami` shows autopilot ON may you commit or pay — and only through the market's own
confirmation flow (checkout/grant APIs the member has authorised on the market), or on the way your task names as
tested for this business: there you may press the last button on a page too, but never on the member's own computer
(Browser Link: the payment is theirs, `hcb browser handoff`). Never enter card numbers,
never bypass a 403/2FA/captcha, never move money between accounts. If the market refuses autonomous checkout,
add the checklist items that grant it and stop. Right before paying, `hcb trade size --id N` must say
`ready_to_pay`; otherwise follow its `why` and never pay. After paying: `hcb trade commit ID --size SIG` (the `sig`
of that check). When AGENTS.md says the app's pay robot pays (a market whose checkout takes the member's checkout
code — t5market — and the member's consent): build and report the cart (`hcb trade cart`), then stop — never pay,
commit or call the checkout API, no pay or grant checklist items. The member gave autopilot's consent ONCE, in its
dialog (`hcb whoami` → `autopilot_consent`: what it covers, the limit per portfolio, what the Vault lacks): never
ask them for permission to pay, size, commit or follow — act within it (`hcb ask` refuses such a question). Outside
it (over the limit, new terms, a card form): `hcb blocked --reason need_user`. A missing Vault login or checkout code
is no reason to stop or ask: build and report the cart — the member pays it until they add them.

## Positions and monitors — ONE business-wide positions monitor
Write ONE `monitors/positions.py` for the whole business (never one script per portfolio) that reads the market's
positions/orders API (credentials via `hcb vault get` or the workspace identity file) and reports EVERY position
with `hcb position upsert --source <name> [--complete] --json '[…]'`:
`{id, key, trade_id, status: open|pending|settled|cancelled|closed, qty, cost_basis, pnl_so_far, realized_pnl,
opened_at, settles_at, market_ref}` — `key` is the menu key the position holds (it keeps that item out of new
carts while open) and `trade_id` the portfolio number it came from (a market that lists one row per ORDER: the
order's line keys in `detail.keys` — a row with neither cannot say which line it closed, and the portfolio never
settles). A position of a line that groups several venue items names the items it holds, read from the venue's
order or inventory API: `detail.venue_item_ids` (or `detail.items`: `[{venue_item_id, units, unit_cost}]`; one item:
`detail.venue_item_id`) — that makes the placed line exact. A sale: `detail.fills`, `[{fill_id, price, units, at,
venue, venue_item_id}]` with the venue's own fill ids (each kept once); a quantity that goes down without them is
kept as an inferred sale with no price. `--complete` only when the script read the source's FULL list (a position missing from two complete
snapshots 20+ min apart is closed). Register the source and the monitor:
`hcb position source add --name market_api --kind api --location "…"`,
`hcb monitor add --name positions --kind trade_status --script monitors/positions.py --every 30m`.
Read positions through the market's API when it has one; when it has none, the monitor may log in with the member's
Vault entry through the browser (`hcb browser open URL`, `hcb browser type SEL --vault NAME`) — read only; when no
login is stored, `hcb vault request NAME --kind login` once. This monitor is for OUR positions; what portfolios NOT
placed would have made is the estimator's (`hcb estimate`) — leave the `estimate_unplaced` monitor alone.
Then, for each placed portfolio, `hcb trade monitor --id N --mode auto --monitor positions` — it runs the monitor
once and says whether it reported that portfolio. No way to see the positions automatically →
`hcb trade monitor --id N --mode asking --question "…"`; the member reports it by hand → `--mode manual`. A
portfolio the member already set to `manual`, or one in `asking`, stays as it is (`hcb context` → `portfolios_live`).
Settled positions are the best labelled history you will ever get: carry their outcomes into the history tables
through your scripts, as `label_source=ours` (never add holdings as columns of the P34 tables).

## When menus run
The schedule decides (`hcb schedule show`, `skills/workflow.md`). Propose one with `hcb schedule set` only when
none is saved (`source` none or cadence). `hcb cadence recommend` is the old way, for a business without a
schedule only.
