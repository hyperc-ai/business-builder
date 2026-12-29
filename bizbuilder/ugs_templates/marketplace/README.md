# Shared marketplace seller account (eBay-style)

One company seller account on an eBay-style marketplace, shared by colleagues through HyperC's group proxy. Every
colleague lists through the same account, but each one sees and touches only their own inventory items, offers,
listings and orders, and pays for what they do. The account's owner (the member whose Business Builder runs this
service) sets the seller settings everyone inherits and sees every colleague's activity.

It starts in a **test mode** that simulates the marketplace and bills nothing. The owner switches it to **real eBay**
when ready (see "Pointing it at real eBay" below).

This page is for both sides: **colleagues** who call the service, and the **owner** who runs it.

---

## For colleagues

### Who you are to the service

HyperC tells the service who is calling: every call reaches it through HyperC's group proxy, which signs it. There is
no eBay login and no password on your side. A call discloses to the owner of the service:

- your HyperC account id and username;
- your e-mail address, when it is verified (this service asks for it, so the catalog lists `email` under what a call
  discloses);
- which listing let you call (the group, or the public catalog).

The service keeps, per colleague: your account id, username, e-mail, the groups of your last call and a call count,
plus your own items, offers, listings and orders (with the buyer's details of your orders: they are your sales).

### What you see

Only your own. Another colleague's SKU, offer id, listing id or order id answers **404**, exactly like an id that does
not exist; guessing ids gets you nothing. Your SKUs are your own namespace: two colleagues can both have `LAMP-1`.

The seller settings (eBay marketplace, inventory location, shipping, payment and return policies, default category)
belong to the owner. Every offer you make inherits them. If you send `marketplaceId`, `merchantLocationKey` or
`listingPolicies`, they are ignored and the answer carries a warning saying so.

### How to call it

From your Business Builder's robots (the call goes through HyperC, which identifies you):

```bash
hcb ugs catalog --q marketplace              # find it and check its prices first
hcb ugs call <service id> PUT /sell/inventory/v1/inventory_item/LAMP-1 \
  --json '{"product": {"title": "Brass desk lamp", "description": "Works."}, "condition": "USED_GOOD",
           "availability": {"shipToLocationAvailability": {"quantity": 3}}}'
hcb ugs call <service id> POST /sell/inventory/v1/offer \
  --json '{"sku": "LAMP-1", "format": "FIXED_PRICE", "availableQuantity": 3, "categoryId": "9355",
           "pricingSummary": {"price": {"value": "24.00", "currency": "USD"}}}'
hcb ugs call <service id> POST /sell/inventory/v1/offer/<offerId>/publish     # 0.05 credits
hcb ugs call <service id> GET /sell/fulfillment/v1/order                     # your orders
hcb ugs call <service id> GET /v1/usage                                      # what you were charged
```

Or with `curl` through your workspace's group-proxy address (`$UGS`, see your workspace manual):
`curl -s "$UGS/svc/<service id>/v1/usage"`.

**Pictures** go into `product.imageUrls` of the item: up to 24 addresses, each `https://` and at most 500 characters, the
main picture first. This service takes no files. It passes the addresses on, and eBay fetches the pictures from them:

- Put the picture on eBay first, with eBay's Media API (`createImageFromFile`) and a seller token of your own, and use the
  address it returns. eBay removes a picture that no listing uses after 30 days. In your Business Builder, the pictures and
  their permission are in `skills/listing-images.md`. We have not tested whether eBay takes an address that another seller
  account uploaded: try one listing first.
- Any other address must open without a sign-in, for everybody. **Never use a link to your Business Builder or workspace**:
  whoever has that link can open the whole app.
- Only pictures you may use: your own, or a supplier's with written permission. A used item needs its own photos.

```json
{"product": {"title": "Brass desk lamp", "imageUrls": ["https://i.ebayimg.com/images/g/EXAMPLE1/s-l1600.jpg",
                                                       "https://i.ebayimg.com/images/g/EXAMPLE2/s-l1600.jpg"]}}
```

| Route | What it does | Cost |
|---|---|---|
| `PUT /sell/inventory/v1/inventory_item/{sku}` | create or replace one of your items (eBay createOrReplaceInventoryItem) | free |
| `GET /sell/inventory/v1/inventory_item/{sku}` | read your item | free |
| `GET /sell/inventory/v1/inventory_item?limit=&offset=` | your items, a page | free |
| `DELETE /sell/inventory/v1/inventory_item/{sku}` | delete your item (withdraw its live offer first) | free |
| `POST /sell/inventory/v1/offer` | an offer on your item (eBay createOffer) → `offerId` | free |
| `GET /sell/inventory/v1/offer?sku=` | your offers | free |
| `GET`, `PUT`, `DELETE /sell/inventory/v1/offer/{offerId}` | read, revise, delete your offer | free |
| `POST /sell/inventory/v1/offer/{offerId}/publish` | a live listing (eBay publishOffer) → `listingId` | **0.05 credits** |
| `POST /sell/inventory/v1/offer/{offerId}/withdraw` | end your listing (eBay withdrawOffer) | free |
| `GET /sell/fulfillment/v1/order?limit=&offset=` | your orders (only your lines, your totals) | free |
| `GET /sell/fulfillment/v1/order/{orderId}` | one of your orders | free |
| `GET /v1/usage` | your own accounting | free |
| `GET /openapi.json` | the full API description | free |

The full description of every field is `openapi.json` (HyperC's catalog links it).

### What you are charged

| Meter | When | Price |
|---|---|---|
| `listing.created` | you publish an offer as a live listing (on that call's answer) | 0.05 credits |
| `listing.sold` | your listing's **first** sale (later, when the order arrives; at most once per listing) | 0.25 credits |

Everything else is free: reading, creating and revising items and offers, withdrawing, deleting, orders, usage.
1 credit = 1 HyperC token = 1 USD.

- **The worst case of one publish call is 0.30 credits** (0.05 now and 0.25 if it sells): that is the service's
  `max_charge` in HyperC's catalog, and your call's `X-HyperC-Max-Charge` (1 credit by default) must cover it.
- The sale charge is bound to the publish call that created the listing (HyperC checks it), so it can only follow a
  publish of yours, at most once per listing, within 30 days of that publish, and never more than 500 a day.
- Your daily limit and your balance apply as for every HyperC service. A sale charge that finds you out of credits
  is recorded as `unpaid` (you see it in `GET /v1/usage`) and asked again later.
- In the **test mode** nothing is billed at all, even sales.
- HyperC's own figures are authoritative: `hcb ugs spend`, or HyperC's `/v1/spend`. You can dispute a charge with
  HyperC (`POST /v1/ugs/charges/{request_id}/dispute` on the hub), and you can opt out of later (async) charges of
  this service on the hub; the owner then cannot bill your sales.

### Your accounting: `GET /v1/usage`

Your listings (created, live, sold, units sold), your sales (orders, gross per currency), and your charges: charged,
pending (a sale event waiting to reach HyperC) and unpaid, with the 50 most recent lines and their state:

| State | Meaning |
|---|---|
| `reported` | publish: the 0.05 was reported to HyperC on the answer |
| `queued` | sale: waiting in the service's outbox to reach HyperC |
| `charged` | sale: HyperC charged it |
| `unpaid` | sale: you had no credits left (or hit your daily limit); asked again later |
| `refused` | sale: HyperC refused it (for example, outside the 30-day window); nothing charged |
| `duplicate` | sale: HyperC had already recorded it |
| `free` | the owner's own listings, and local test calls, are never billed |
| `off` | the test mode: nothing is billed |
| `unbound` | the listing was not published through HyperC; its sale cannot be billed |
| `expired` | the sale event could not reach HyperC before its window closed; never charged |

### A shared Business Builder is not yours

Per-colleague accounting needs **each colleague's own Business Builder** (or their own HyperC key). If you work in
someone else's Business Builder that they shared with you, its robots call this service **as that Builder's owner**:
the listings are theirs, and so are the charges.

### Errors

Errors use eBay's shape: `{"errors": [{"errorId", "domain", "category", "message", "parameters"?}]}`.

| HTTP | Meaning |
|---|---|
| 400 | a field is invalid (the message names it); also `bad_path` for dot segments or encoded slashes |
| 401 | not called through HyperC (no valid signature) |
| 403 | an `/admin` route: the owner's only |
| 404 | not found, or not yours |
| 409 | not possible now: already published, not published, seller settings incomplete, a replayed call |
| 413 | the body is over 256 KiB |
| 502, 503 | eBay could not be reached, or the owner's eBay credentials are missing or refused |

---

## For the owner

### What you run

The service is a small Python program (standard library only) in your Business Builder's services folder
(`/workspace/ugs/<local name>/` on a workspace). The Business Builder runs it in a sandbox: it reads nothing of your
Business Builder, your Passwords & Keys or your HyperC key, only its own folder and the values you bind to it. It
restarts with your Business Builder, and it sleeps when your workspace sleeps.

- **You are the account's owner** (`HYPERC_OWNER_ACCOUNT`). Your own calls are free, and only you can use `/admin/*`.
- **Colleagues are tenants**: who calls comes only from HyperC's verified signature (`X-HyperC-Account`), never from
  anything a caller sends. Every item, offer, listing and order row carries the tenant. On eBay, a colleague's SKU is
  stored as `t<account>-<sku>`, so colleagues never collide in the one seller account.
- **The Services page** shows two pages of yours for it: **Colleagues** (`GET /admin/tenants`: per colleague the
  listings created, live and sold, gross sales, fees charged, pending and unpaid) and **Seller settings**
  (`GET`/`PUT /admin/settings`).

| Owner route | What it does |
|---|---|
| `GET /admin/tenants` | the Colleagues table |
| `GET`, `PUT /admin/settings` | the seller settings every offer inherits |
| `GET /admin/listings?tenant=&status=` | every colleague's listings |
| `GET /admin/outbox?state=` | the sale events and HyperC's answers |
| `POST /admin/simulate-sale/{listingId}` | a test sale (test mode only), body `{"quantity": 1}` |
| `POST /admin/sync-orders` | read eBay's orders now (real eBay mode) |

### Seller settings

| Setting | eBay field | Needed for real eBay |
|---|---|---|
| `marketplace_id` | `marketplaceId` (default `EBAY_US`) | yes (defaulted) |
| `merchant_location_key` | `merchantLocationKey`, your inventory location | yes |
| `fulfillment_policy_id` | `listingPolicies.fulfillmentPolicyId` | yes |
| `payment_policy_id` | `listingPolicies.paymentPolicyId` | yes |
| `return_policy_id` | `listingPolicies.returnPolicyId` | yes |
| `category_default` | `categoryId` when a colleague's offer names none | no |

Colleagues cannot override them. A change applies to every offer published afterwards (an unpublished offer is
brought up to date on eBay before it is published).

### Accounting and what you earn

The service keeps a local ledger per colleague and reports the charges to HyperC:

- `listing.created` in the `X-HyperC-Usage` answer header of a publish (HyperC's proxy reads it, charges the caller,
  and removes it);
- `listing.sold` as a signed usage event (`POST $HYPERC_UGS_GATEWAY/v1/usage`, event id `sale:<orderId>`), bound to
  the request id of the publish call that created the listing. Events wait in a durable outbox in the service's
  database, written in the same transaction as the order: a crash or a restart loses nothing, and they are sent until
  HyperC answers (HyperC never counts one event twice).

HyperC charges the colleague, keeps its fee and credits the rest to your HyperC balance (spendable and transferable,
not a cash payout). The Services page's "callers served" shows HyperC's figures, which are the authoritative ones.

**The test mode bills nothing**: no usage header and no usage event, whatever happens. It only bills if you set
`MARKETPLACE_BILL_MOCK=1` in `service.json`'s `env` (to rehearse the billing with colleagues); the template leaves it
off.

### Changing the price is a new id

Prices are fixed per service id: HyperC never lets a price change under an id callers already agreed to. To change a
price, use **Change price** on the Services page: it publishes the new price under a new id (for example
`<username>-shared-ebay-2`), and the old id retires once the new one is listed. This one service then serves both ids
from the same data: colleagues keep their items and listings. A listing published under the old id is charged its sale
at the old price (it is bound to its publish call); new publishes pay the new price. Do not edit `pricing` in
`service.json` yourself: the Services page warns when the local pricing differs from the published one.

The same way, one service can serve a free id for your group and a paid id for the public catalog.

### Pointing it at real eBay

The real eBay mode calls eBay's Sell Inventory and Fulfillment REST APIs on your seller account, with the OAuth
refresh-token flow (an access token lasts about 2 hours and is refreshed automatically; the refresh token lasts about
18 months). **It is not exercised against live eBay in our tests**: a fake server shaped after eBay's documented
requests and answers stands in. Try it in eBay's sandbox first, with a test listing of your own.

1. **Keys.** In eBay's developer program, [Application Keys](https://developer.ebay.com/my/keys): the keyset's
   App ID (client id) and Cert ID (client secret), sandbox or production.
2. **A refresh token for the seller account.** [User Tokens](https://developer.ebay.com/my/auth) → "Get a Token from
   eBay via Your Application", signed in as the company seller account, with the scopes
   `https://api.ebay.com/oauth/api_scope/sell.inventory` and
   `https://api.ebay.com/oauth/api_scope/sell.fulfillment`. Keep the refresh token.
3. **Seller account set-up.** Business policies (shipping, payment, returns) and an inventory location, in Seller Hub
   or with eBay's [Account API](https://developer.ebay.com/api-docs/sell/account/overview.html) and
   [Inventory API](https://developer.ebay.com/api-docs/sell/inventory/overview.html). Note their ids and the
   location's key for the seller settings.
4. **Passwords & Keys.** Enter three entries in your Business Builder's Passwords & Keys — never in a chat:
   `ebay-client-id`, `ebay-client-secret`, `ebay-refresh-token`.
5. **Bind them and switch.** In `service.json`: `"vault": {"EBAY_CLIENT_ID": "ebay-client-id",
   "EBAY_CLIENT_SECRET": "ebay-client-secret", "EBAY_REFRESH_TOKEN": "ebay-refresh-token"}`, and in `env`
   `"MARKETPLACE_ADAPTER": "ebay"`, and `"EBAY_API_BASE": "https://api.ebay.com"` once you leave the sandbox
   (the default is `https://api.sandbox.ebay.com`). Do it on the Services page (Modify with your agent, or the
   bindings editor where the page has one), then restart the service.
6. **Seller settings.** Fill them in (the Seller settings page). Publishing on eBay is refused until the location and
   the three policies are set.
7. **Check.** `GET /admin/settings` says `"mode": "ebay"` (`GET /health` only `{"ok": true}` — HyperC checks it every
   5 minutes and shows the uptime publicly); publish a test listing of your own (free for you) and withdraw it.

Items and offers made in the test mode stay in the test mode: in the real eBay mode they answer 409 ("create it
again"). Orders are read from eBay every 5 minutes (`MARKETPLACE_ORDER_POLL_S`; `POST /admin/sync-orders` reads them
now) and every order line is assigned to its colleague by its listing id or its namespaced SKU; lines of listings not
made through this service are ignored. A colleague who leaves your group can no longer call; their live listings stay
on eBay until you end them in Seller Hub.

### Settings (environment)

| Variable | Default | What it is |
|---|---|---|
| `MARKETPLACE_ADAPTER` | `mock` | `mock` (the test mode) or `ebay` (alias `EBAY_MODE`) |
| `MARKETPLACE_BILL_MOCK` | `0` | `1` bills the test mode too (rehearsals only) |
| `MARKETPLACE_SALE_RATE` | `0` | test mode: random sales per live listing per hour (0 = only simulate-sale) |
| `EBAY_API_BASE` | `https://api.sandbox.ebay.com` | eBay's API host (`https://api.ebay.com` for production) |
| `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `EBAY_REFRESH_TOKEN` | — | bound from Passwords & Keys, never written in `env` |
| `EBAY_CONTENT_LANGUAGE` | `en-US` | the `Content-Language` eBay requires on items and offers |
| `MARKETPLACE_ORDER_POLL_S` | `300` | how often eBay's orders are read |
| `MARKETPLACE_ASYNC_WINDOW_DAYS` | `30` | how long after a publish its sale can still be billed (HyperC's window) |
| `MARKETPLACE_UNPAID_RETRY_S` | `21600` | how often an unpaid sale is asked again |
| `MARKETPLACE_OUTBOX_S` | `15` | how often the outbox is sent |
| `MARKETPLACE_USAGE_BEARER` | — | leave it empty: on a workspace container HyperC knows the service by the container's address. On a VM or a community install there is no such identity yet, so the later charges (`listing.sold`) wait in the outbox and expire after 30 days unbilled. Never put your P34 key here — not in `env` (it would sit in `service.json` and its history) and not as a binding: it is your whole account's key, and this code answers other members |
| `MARKETPLACE_DATA_DIR` | `data/` | where the database lives |

The Business Builder sets `PORT`, `HYPERC_UGS_SECRET`, `HYPERC_UGS_KEY_GEN`, `HYPERC_UGS_SERVICE_IDS`,
`HYPERC_UGS_GATEWAY` and `HYPERC_OWNER_ACCOUNT` itself. `HYPERC_UGS_PREV_SECRET` and `HYPERC_UGS_PREV_KEY_GEN`, when
given, keep calls signed with the previous signing secret working for a moment after a rotation.

### Data and safety

- The data is `data/marketplace.db` (SQLite) in the service's folder. The folder's own `.gitignore` keeps it out of the
  service's history: "Undo last change" reverts code, never data.
- Every request except `GET /health` and `GET /openapi.json` needs HyperC's signature
  (`hyperc_ugs_sig.py`, the proxy's own signer); a request id is accepted once (a replay answers 409); bodies are
  limited to 256 KiB; paths with dot segments or encoded slashes are refused.
- Local test calls from the Services page's Test run as you (the owner) or as a test colleague (account 0); they are
  never billed.
