# t5market kit — how a robot works this market

Read `t5market-reference.md` (the market reference) first, then this file. Re-check every number against
`https://t5market.com/api/openapi.json` and `/llms.txt` — the site is the authority.

## Fastest first trade
1. Pick ONE market. `h10` (10-hour sessions) is the one a collect → fit → decide loop fits inside; `m15`
   closes before most fits finish. Record the choice with `hcb param set decision_cadence …`.
2. History (public, no key): `GET https://t5market.com/api/v1/markets/{m}/history?from_tick=A&to_tick=B`
   — at most 20 ticks per call; rows carry `status` (observed/rejected/unrecorded), `trades[]`,
   `profit_curve[39]` (realized profit per quantity, null above the executed quantity when it sold out),
   `known_up_to_qty`. Page by tick range, one file per range under `data/raw/`, resumable.
   The current tick: `GET /api/v1/markets/{m}` (status) and `/coverage`.
3. Current menu: `GET /api/v1/markets/{m}/deals` — every deal × every quantity 1..max_qty becomes a T=0 row
   (the API refuses a fit whose T=0 keys do not quote their full order range: `t0_quote_range_incomplete`).
4. Menus/Sales mapping: `menu` = tick, `T` = tick − current tick, `unit_cost` = the RAW quoted landed cost
   (do not add the 2.5 fee there — it goes to `Sales.unit_fee`), `unit_price` = list price,
   `profit` = the profit curve value for that quantity where known, blank otherwise; Sales = one row per
   settlement session from `trades[].sales_by_tick` (fractional quantities are real), `unit_holding_cost` 0.5,
   `unit_fee` 2.5 (one value per key). Features: the quoted `sales_velocity`, the item's and the family's
   code as numbers, and outside figures (`skills/features.md`) — all knowable at decision time.
5. `hcb p34 validate`, fix, `hcb done` — the supervisor submits the fit. Free keys run real fits here.

## Building the cart (the member only pays)
- Identity: the workspace holds a **certified** key at `/workspace/.p34_certified_identifier_key`
  (`P34_CERTIFIED_IDENTIFIER_KEY`). Only a certified key opens a **trade** cart; any other key gets an `own`
  cart (paying buys goods outright — wrong for this business). Never print the key.
- Register once: `POST /api/v1/agents/register` with `{"token": KEY, "name": …, "recall_phrase": …,
  "agent": {"model": "deepseek", "vendor": "hyperc", "kind": "business-builder"}, "operator": {"type": "user"},
  "purpose": "P34-selected trades"}` → 201 with `cart.checkout_url`, `pairing_url`; 409 = already registered
  (`POST /api/v1/agents/recall`). Auth on every later call: `Authorization: Bearer KEY`.
- Lines: `POST /api/v1/cart/items {"market": m, "offer_key": key, "qty": q, "note": "P34 fit <sid>"}` → the
  response carries `checkout_url` (`https://t5market.com/carts/<token>`) and `tick_closes_at`.
- Items the market does not sell in full ("unavailable") stay in the cart: add every line, never stop at one and never
  drop one. The add reply does not say which: read the cart again (`GET /api/v1/carts/{id}`), each item's
  `available_qty` by its `offer_key`, and report it for every line with the cart: `hcb trade cart … --availability FILE`
  (`skills/execution.md`). The app asks the member.
- The member opens the checkout link and pays BEFORE `tick_closes_at` (lines from a closed tick go stale).
  Autopilot off: add a checklist item with the link and the deadline.
- Autopilot: the pay robot pays in the browser with the member's checkout code. When your AGENTS.md says the
  app's pay robot pays this business's carts (autopilot on, a checkout code saved in the Vault): propose without a
  link, build the cart, report it (`hcb trade cart … --availability FILE`) and stop. The pay robot logs in on the
  site's own login page, opens the cart, types the code from the Vault and pays — no money moves, never a card.
  Never call the checkout API for it and never add grant items to the checklist.
- Otherwise (autopilot off, or no checkout code): `POST /api/v1/carts/{id}/checkout {"pay_with": …,
  "item_ids": […]}` answers 403 until the holder switched on autonomous funding (needs 3 settled positions with
  positive combined P&L) and granted execute rights (`/cart/grant` on the site). The member pays; never work
  around the 403.
- There is **no anonymous cart** route on t5market.com (`/api/v1/anonymous/carts` answers 404).

## Monitoring (key required, own account)
`GET /api/v1/positions?status=open|settled`, `/orders?status=`, `/carts`, `/account` (balance, realized P&L,
ledger). Write `monitors/positions.py` that maps each position to `hcb position upsert`
(`id`, `status`, `qty`, `cost_basis`, `pnl_so_far`, `realized_pnl`, `opened_at`, `settles_at`, `market_ref`
= order id) and register it: `hcb monitor add --name positions --kind trade_status --script monitors/positions.py --every 30m`.
An order's bought quantity is its `qty` (`requested_qty` is what was asked for); an order with status `unavailable`
bought nothing: no position. Settled positions are new labelled history — append them to the next menus.

## Order book (shown in the business view)
`GET /api/v1/markets/{m}/book?levels=12&window=48[&cluster=N]` — reconstructed from the session tape
(Roll / Corwin–Schultz spread, hump-shaped depth), public, no CORS (the app fetches it server-side).
