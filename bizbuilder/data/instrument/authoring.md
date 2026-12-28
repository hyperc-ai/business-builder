# Choosing and recording the instrument — the authoring guide

You read this because this run may AUTHOR the business's instrument: none is recorded yet, the business is still at
Discover, the member's own instrument change (or their fix of an unsupported route) asks for it, a variant re-picks
its copy, or the member answered a discrepancy with "change the instrument to match the business". In every other
run the recorded instrument is FOLLOWED (`skills/instrument.md`) — `hcb instrument guide`, `routes`, `check` and `set`
answer only here.

The **instrument** is the one executable policy the business trades by: what opens a position, what the operator
does, who pays and how it ends. It is one **route** of HyperC's P34 instrument grammar — one policy family **F**
(the opening base, leg sequence, ordered operations, close rule and cash return), one buy arrangement **B** (how the
input is obtained or funded, or a short's later cover) and one sell arrangement **S** (the payer, the pricing rule and
the venue, or a short's opening sale) that the family's side filters and the venue rules allow. Its id is `F.B.S` by
literal ids (e.g. `timed_sale.market_spot-spot-one.market_spot-spot-same_as_buy`) and its `instrument_shortname` is
`family-buyrole-sellrole-n` (`timed_sale-spot-spot-0`). With it go the bound **deployment terms**
(`quantity_increment`, `H_days` and the family's own — never `q`: P34 decides the quantity at every menu), the
**market observations**, an optional **named preset** (kept only while the terms are exactly its own) and **your
paragraph** in execution order. The grammar — word for word as HyperC writes it — follows HyperC's own steps below;
every term is defined in `skills/instrument-glossary.md` (`hcb instrument define TERM` prints one).

## How to choose

**Simplest first.** Try the simplest applicable instrument first: production support before testing; the fewest
operations; an ordinary purchase and a posted or spot sale before a limit, auction, negotiated or price-discovery
mechanism; no exit policy (F106 `configured_exit`) unless the business's sale is really repriced by a rule or executed
against a dealer or a book. Choose a more complex route only when the simpler one cannot express what the business
does — and say why in the paragraph. `hcb instrument routes` lists families and routes in this order, each with its
`simplicity` (rank and words).

The guide's first line is the task: **From the market brief, choose one policy family F, one buy arrangement B and one
sell arrangement S. Return the shortname and one paragraph in execution order.** The **market brief** is this
business's evidence: `research/discovery.md`, the market kit (`skills/market/`), the history, the venues and what the
member decided (`business_description.md`, `market_definition.json`, the answered questions).

1. **The opening base and the family F.** What opens a position here — buying an asset or right (`long.asset`),
   committing the cost of an attempt (`long.attempt`), funding one reusable balance (`long.account`), or selling first
   and covering later (`short.cover`)? Then the ONE family whose operations, close rule and cash return are what the
   business really does: `hcb instrument routes --base long.asset` lists the families with their operations, close
   rule, route count and HyperC's support; the guide's F tables (below) give each one's filters and terms.
2. **The arrangements B and S.** The buy side (role-price-scope: who sells to you, at what price rule, on which
   venues) and the sell side (who pays, how the price is set, where — and how that venue relates to the buy venues).
   `hcb instrument routes --family F [--buy WORDS] [--sell WORDS]` lists exactly the routes the family's filters and
   the venue rules allow, each with its shortname and support.
3. **Check the filters and the venue rules** as the guide states them (O, U, `+` AND, `/` OR, a numeric filter is a
   B or S index; `one_of_buy_venues` needs buy scope `multiple`, `same_as_buy` excludes buy scope `internal`, the
   families with a routing rule of their own). An arrangement the market does not offer is not this business's route,
   however good it looks.
4. **Compute the shortname** — `family-buyrole-sellrole-n`, roles shortened (retail_marketplace→retail,
   auction_market→auction, market_spot→spot, service_provider→provider), n = (F index × 28 + B index) × 41 + S index
   in lowercase base 36 — and verify it: `hcb instrument check --route F.B.S --shortname …` answers with the route's
   own shortname, its support, the brief in execution order and the terms still unbound.
5. **Bind only what the brief supports.** `--param` for a deployment term the evidence fixes (a positive
   `quantity_increment`, `H_days`, the family's own terms; whole numbers where the guide says integer); `--obs` for a
   market observation the evidence shows (one value per field). **Leave unsupported amounts unbound** — an unbound
   term is said as such, never guessed. One exception: a family whose close rule is `trigger_or_h` exits at a
   LEVEL (`target_fraction`, `stop_fraction`, `reserve_price`, `limit_price`) — bind it from what the business does,
   `0` when it has no such level (it accepts any positive bid, say); `check` and `set` warn while it is unbound.
   Choose such a family only when the business really exits on a trigger: one that sells in a fixed window at
   whatever is bid has another close rule (`at_h`, `through_h`, `event_window`). **Never bind `q`**: P34 decides the quantity for every key at every menu (the
   line item offers every executable quantity — `skills/p34-contract.md`); `quantity_increment` sets the step between
   quantity options. The app refuses `--param q=…` (the guide's "every family accepts `q` > 0" is the grammar's; here
   q is P34's). A **named preset** means its exact terms: `hcb instrument routes --presets` (`--preset WORDS` to
   filter) lists each with its route, `params` and `observations`. `--preset KEY` alone — no `--param`, no `--obs` —
   records exactly those; any term or observation that differs drops the preset (the brief then reads your own terms),
   and so does `--preset ""`. Name one only when its route is yours and the evidence supports every one of its
   amounts. A preset that is never allowed (`never_allowed` in the listing) is refused by its key.
5b. **Line items: decide how line-item volume grouping is established and how bundling is handled, BEFORE any
   outcome is reconstructed.** A LINE is what the business orders several units of; its items are what a buyer
   treats as the same thing. Answer from the evidence, never from what later sold:
   - **the id each venue uses** for an item, and the column that holds it — on every venue the business buys or
     sells on (`venues`); say whether every venue, and the member, can tell which item a line is (`identifiable`);
   - **the grouping** (`hcb instrument lines` lists the choices and what HyperC supports): `product_id` — an exact
     identifier (ticker, UPC, ASIN, a title…); where one venue item is ONE unit of a wider demand (a unique asset
     of a title; a painting of a sea wave, within one author when the author matters — `within`), record the
     coarser exact id as a second `id.levels` entry, fine first; `features` — no exact id: the features that make
     two items the same line, each with its tolerance, weight and your reason, the form (`weighted_mean` or `max`),
     the largest score that is still one line (`threshold`) and how far it may be widened later (`widen_to`) — the
     app prints the formula from them; `single_unit` — every item is its own line (recordable; P34 cannot choose
     among items that can only be bought one at a time yet); `embedding` (in testing) — no exact id, and a buyer
     reads near-identical descriptions as the same thing (free-text unique listings: lots, used parts, books,
     equipment, handsets): the `text` (and `sales_text`) columns, the model and width (`qwen/qwen3-embedding-0.6b`,
     256), the `store` (`grouping`), `within` for what text blurs but the price depends on (condition, grade, size,
     edition, language, platform, a decision-time price band column) and `sales_by` (`member` or `embedding`); then
     `G.embed` the items (the only call that pays, under `hcb ram run`), `model_version` = `G.store_pin(cfg)`, the
     `threshold` and `widen_to` you judged from `G.pairs` in `research/GROUPING.md`, and `G.preview(…, save=True)`
     so the app can check it (`skills/instrument.md`, "Line items");
   - **how one line's options are built** (`aggregate`: the cheapest items first, one sale price per line);
   - **bundling** (`bundling.mode`): `none`, or what is joined or split and how many per line (recordable, not
     supported yet).
   Never group by a column that says what happened afterwards (`profit`, `T`, `qty`, an outcome or evidence
   column): the app refuses it. Check it first — `hcb instrument lines check JSON|@file` prints the generated
   formula and the **rule id**, records nothing — then record it WITH the instrument (`--line-items JSON|@file`
   below), or alone on the recorded instrument: `hcb instrument lines set JSON|@file --why "…"`. From then on every
   historical menu, the task menu and the sales tape are built with that one rule, through `tools/hcb_grouping.py`.
   A business that enters Discover now needs it: the first `hcb instrument set` without `--line-items` is refused,
   and Discover's exit waits for a complete section.
6. **Write ONE paragraph in execution order** — name the **unit**, the **opening commitment**, the **operations**, the
   **payer**, the **exit**, the **deadline**, the **costs** and the **residual on failure** (80–4,000 characters).
   It is the robots' and the member's reading of the route for this market: its own venues, products and numbers.
7. **Record it**: `hcb instrument set --route F.B.S --shortname … --paragraph "…" --why "…"` with the `--param` and
   `--obs` you bound. The commentary is the member's own (the Instrument tab, their agent, the market definition): you
   never write it — what the robots should know goes in your paragraph, and your evidence in `--why`. `hcb instrument
   check … --why "…"` checks the same why first. Every error comes back at once (a shortname that is not the route's,
   a term the family does not take, a value outside its field): fix them all and resend.

## HyperC's support — and what is never allowed

Each family has a support level by HyperC's models (`routes` and `check` show it, lowered by an arrangement's cap):

- **production** (Supported) — the default production chain evaluates it: choose it;
- **testing** (In testing) — HyperC has not proven its P34 models on this policy yet: the business's models still
  decide it, and results may be less reliable. You may choose it, and tell the member in your summary. A `short.cover`
  family is at most in testing, and the app does not send short menus to P34 yet: a short's fits wait until it does
  (`hcb instrument show` → `fit_hold`) — tell the member;
- **unsupported** (Not supported yet — work in progress) — never choose it. Recording one is a **violation**: the
  robot is STOPPED and the member is asked whether you choose a supported route instead (a business change), keep it,
  or pause the business. When the business really runs such a policy, choose the simplest supported or in-testing
  route it can run, and say in `--why` what differs. A horizon shorter than 1 hour (`H_days` < 1/24) is unsupported
  too.

**Never allowed**: an `impact_pattern` of market abuse (`supply_corner`, `exclusionary_pricing`,
`reference_depression`, `wash_volume`, `shill_bidding`, `phantom_depth`, `bid_suppression`, `false_scarcity`,
`delivery_squeeze`) with `impact_actor` `operator` or `related_parties`. HyperC never runs it and the app refuses it
everywhere. Such a pattern may only be observed as what OTHER participants do (`other_participants`,
`external_event`, `unknown`): it contaminates the evidence — say so in the description and the labels. A named
preset that frames the operator or a related party as its actor is refused by its key too.

## Record what the business does

- **A new business (Discover, step 4b)**: the route the evidence supports — the description, the line item, the
  scheme and the data are then built for exactly it.
- **A business that already runs, or is already built** (none recorded: it started before instruments; or the
  member's "change the instrument to match the business"): record the route it **already runs** — read its
  description, line item, scheme and history and choose the F, B and S that describe them, with `--why` saying so.
  Never change the business to fit a route, and never choose a family for a rule the business does not have: the
  description, the line item and what P34 is sent stay exactly as they are. A recorded unsupported route is still a
  violation the member decides.
- **On the member's own route** (their choice on the Instrument tab, their agent's, a market definition's) you only
  **add**: your paragraph, the terms they left unbound, the observations they did not set — their bound terms,
  observations, commentary and preset win (the answer's `warnings` name what was kept). Another route is a
  **proposal**: the member is asked whether the instrument changes to it.
- **The member chooses, you fill the details.** On the Instrument tab the member chooses the line items' grouping
  method and bundling mode and the exit policy's profile, price updates, execution, final sale at H and residual;
  the reference source, its age, a missing reference, the fallback source and the lookback are the Data tab's (fill
  one only while it is empty); the exit policy's `policy_revision` is the app's (never send it). Every other part —
  the venues, `identifiable`, the method's details, every other exit setting — is yours: fill what is missing
  (`hcb instrument show` → `details_to_fill`) with only those parts, merged over the record (`hcb instrument lines
  set '{…}'`, `hcb instrument set … --exit-policy '{"settings": {…}}'`). Another of the member's choices is a
  **proposal** of your whole record.
- **The paragraph names only what the terms bind**: a level, a window or a rule it mentions is one the record carries.

## Commands

```bash
hcb instrument routes                                      # the families, simplest first: base, operations, support
hcb instrument routes --base long.asset                    # the families of one opening base
hcb instrument routes --family timed_sale --buy dealer     # a family's routes (B × S its filters allow), paged
hcb instrument routes --presets                            # the named presets (base/variant) and their routes
hcb instrument define at_h                                 # a term of the glossary (skills/instrument-glossary.md)
hcb instrument check --route timed_sale.market_spot-spot-one.market_spot-spot-same_as_buy \
    --shortname timed_sale-spot-spot-0 --param H_days=30   # shortname, support, brief, unbound terms — nothing recorded
hcb instrument lines                                       # the line items' choices, levels and an example
hcb instrument lines check @research/line_items.json       # the report, the generated formula, the rule id — nothing recorded
hcb instrument lines set @research/line_items.json --why "…"   # the section alone, on the recorded instrument
hcb instrument set --route timed_sale.market_spot-spot-one.market_spot-spot-same_as_buy \
    --shortname timed_sale-spot-spot-0 --param quantity_increment=1 --param H_days=30 \
    --obs lot_size=single --obs order_book=tight --line-items @research/line_items.json \
    --paragraph "The unit is one item, bought whole (q counts items). Opening commitment: buy at the executable spot ask on the exchange; the fill starts the clock. Operations: hold. Payer: spot buyers on the same exchange. Exit: at H, 30 days after the buy, sell every item still held at the executable spot bid there. Deadline: H. Costs: the ask and the exchange fee on both legs. Residual on failure: an item with no bid at H is written off at zero." \
    --why "discovery.md: three years of fills; the desk buys at the ask and sells back on the same exchange within a month"
```

The answer's `status`: `applied` (recorded — `research/INSTRUMENT.md` is rewritten), `proposal` (the member decides),
`unchanged`; its `unbound` lists the family's terms you left unbound (never `q` — P34's); its `preset` names the preset
while the terms are exactly its own; its `warnings` say when the route is in testing or not supported yet, or which of
the member's own values were kept; its `line_items` gives the section's summary, rule id, status (`complete` or
`draft` with what is missing) and its own support level — line items that are not supported yet hold nothing: the
member is asked whether to keep them.
