---
description: The P34 Menus / Sales / current-menu contract, the business description P34 needs, and what results mean.
---
# P34 contract — what to build and why

P34 is a decision model: from a **menu** of offers it picks which to take and in what quantity, using
historical menus (what was on offer, what was taken, what it earned) and a **sales tape** (what sold when).
Refusing to trade is a first-class answer. The supervisor submits each menu's fit with the parameters you chose
(`hcb menu ready --model M --why …`); you submit one yourself with `hcb p34 fit [--model M]` (a diagnosis, a re-fit). Never call the API yourself.

## Why P34 needs the deals nobody took (the whole menu)
P34 learns from the whole menu: every deal on offer at each decision moment, taken or not — so never drop,
rebalance, oversample or zero-fill the declined deals. Label every outcome you know, a declined deal's too; only an
outcome nobody can know stays blank, and a history in which every outcome is known is fine. Where outcomes are known
only for the deals the business or the market took, the history is biased (never a random sample) and P34 corrects
for it: never judge P34 by a model trained on the labelled rows alone. `skills/p34-biased-history.md` has the
details and P34's own docs (https://hyperc.com/docs/how-p34-works.html#declined,
https://github.com/hyperc-ai/P34-API-DOCS).

## Fit options
- `--model M`: leave it off — the fit goes to P34's v2 API, which runs P34's progressive model (below). A single
  model id of `hcb p34 models` (v1) runs on v1: one model, one answer, no updates — only when FIT_ATTEMPTS.md shows
  that model serves this market better. The legacy `rc015` still needs deals without an outcome: it refuses a
  history in which every deal is labelled.
- Model confidence comes from the Risk tab. A sweep is evidence for review. Zero picks is a valid outcome.
- `--mock`: a dry run (only when the member asked for one).

## Files you write (exact names; parquet preferred, csv accepted)
| file | rows | must contain |
|---|---|---|
| `data/menus.*` | one row per (key, quantity option) per historical decision moment | `key, menu, T, qty, unit_cost, unit_price` (+ optional `profit`, `label_source`, `label_method`, `historically_available`, `historically_chosen`, features) |
| `data/current_menu.*` | the deals executable NOW, every quantity option | same columns; `T = 0`, `menu = 0`, no `profit` |
| `data/sales.*` | the money tape | `key, T, qty` (+ `price`, `unit_holding_cost`, `unit_fee`, `sale_source`, `sale_method`) |
| `data/catalog.*` | one row per key | `key` + human-readable columns (title, category, url, …) — for the member, not P34 |

## Line items — group first, then write the tables
When the instrument RECORDS its line items — `research/INSTRUMENT.md` has a "## Line items" section with a rule id
and `data/line_items.config.json` exists (`hcb instrument lines`; `skills/instrument.md`) — one
line of a menu is what it says — a single unit, every item with the same product ID, the items whose features
match within the recorded limits, or the items whose descriptions lie within the recorded cosine distance — and a
line's quantity options are units of that line. The rule is applied by ONE coded kit, `tools/hcb_grouping.py` (it
reads `data/line_items.config.json`: the recorded rule and its rule id) — never by grouping code of your own — and
it is the SAME rule for every historical menu, the task menu and the sales tape. In every build, in this order:
0. An embedding rule (`grouping.method` `embedding`) reads stored vectors and never pays for them: FIRST
   `G.embed(items, cfg, sales=sales_raw)` (`import hcb_grouping as G`) over the raw items of every historical menu
   and the task menu (`sales=` only when `sales_by` is `embedding`), in a script of its own under `hcb ram run`. It
   embeds only the texts the store lacks and resumes; on `G.EmbedUnavailable` that script exits with its
   `.exit_code` (4: refused for now — Robots off, a cap, credits; 75: stopped, run it again), and the build still
   runs (another `G.GroupingError` is a wrong request — the model, the width: fix the rule). A history row, and with
   `sales_by` `embedding` a sale inside a menu's window, without a vector is refused
   (`G.MissingVectors`: run `G.embed` first), and so is a store whose pin (`G.store_pin(cfg)`) is not the rule's
   `embedding.model_version` (a recreated store: the rule is recorded again, everything rebuilt). Today's new
   listings are embedded BEFORE the task menu is grouped; while the gateway is out, an item without a vector is its
   own line, and the task menu's `record` accepts that for up to `unembedded_max` of its items.
1. `cfg = load()`; for a feature or embedding rule `anchors(menus_raw, cfg)` — kept in `data/line_anchors.*`, built
   in the menus' own order: a later menu never regroups an earlier one.
2. `line_of(df, cfg, anchors)` for the raw items of the historical menus and of the task menu, then
   `collapse(df, cfg)` → the rows of each line and its members. The options of a line are its cheapest items first
   (every one a row; `key = key_of(line, menu)`); `unit_cost` of option q is the cost of those q units ÷ q;
   `unit_price`, `unit_fee` and every feature are ONE decision-time value per key, the same on every q row. A
   line's features are ONLY the rule's own columns and the decision-time columns you NAME (`collapse(df, cfg,
   features=[…])`): no other column of the raw frame is carried — a per-item outcome never becomes a feature.
   Keep each item's `title`, `url` and `venue` columns in the frame you pass to `collapse`: they go into the members
   (never into a request table), and every view of the app — the History tab, the Menus tab, the Analyst, the
   portfolio's order file, the exit robot — names a line's items and titles the line from them. A grouped business
   needs no `data/catalog.*` row per `<line>@<menu>` key.
3. `tape(sales_raw, lines, cfg, horizon=…, delivery=…, drop_ids=…)` → the sales tape: each raw sale inside a
   menu's window goes to at most ONE line of that menu, once. `lines` is the WHOLE members frame `collapse` returned
   (history and task menu together), with the columns the rule reads. A feature rule gives a sale to the line of the
   nearest of that menu's OWN offers, a text rule to the nearest line with an offer on that menu, both within the
   recorded limit: a group with no offer there takes no sale (`drop_ids`: the venue's fill ids of our own sales
   that its public record shows too — `own_fill_ids` of each portfolio in `hcb trade list`). It writes
   `data/line_evidence.*` (`menu, key, match_kind, similarity` — how far a line's sales are from the offers they were
   given to): join it into the evidence rows `hcb recon score` reads — never into a request table.
4. Write the three tables from those results, then `record("menus", …)`, `record("current_menu", …)` and LAST
   `record("sales", tape, None, cfg)` — the tape as `tape()` returned it (columns may be added, never a row
   added, dropped, repeated or re-keyed). `record` refuses an output that is not the rule's (a key that is no line,
   an item on another line than the rule gives, a quantity above a line's units, a sale on a key no menu has, a
   sales table that is not the tape, a tape or anchors made under another rule id) and writes
   `data/line_items.manifest.json` (the rule id each table was built with) and
   `data/line_members/<rule id>/<table>.*` (the venue items each line holds: an order names them).

For a large history, replace the menus call in step 4 with `G.record_menus(pairs, cfg)`. Each yielded
pair holds all options and members of exactly one menu. `G.menu_batches(options_path, members_path)`
pairs two Parquet files in the same menu order. See the complete example in `skills/ram.md`.
Keep all sales, all grouping checks and the same recorded rule.

**Labels after a (re)grouping:** every per-item label is DISCARDED. The outcome of option q of a line is recomputed
from that line's own tape by the business's one chronological exit rule (`skills/data-build.md`: each later sale
counts once, for at most the units the market sold). Never sum or copy the labels of a line's items: that counts
one sale once per item. `hcb labels report` then carries `grouping` = the rule id the outcomes were built with.

`hcb p34 validate` checks it ("Same grouping on menus and sales"); a refusal names what to fix:
`menus.grouping_not_applied` (no build record: build with the kit), `menus.grouping_mismatch` (a table built by
another rule than the instrument's: rebuild all three), `menus.grouping_stale` (a table rewritten after `record`),
`menus.grouping_not_followed` (the tables are not the rule's output), `sales.grouping_conservation` (more units
taped than sold), `menus.grouping_unsupported` (a method the kit does not apply yet). A line's quantity is units
a buyer treats as interchangeable — never a row count, padding or a mutex. `preview(menus_raw, sales_raw,
another_rule, horizon=…)` shows what another rule would give and writes nothing (`skills/no-trade.md`, regroup);
with `save=True` it keeps the raw items in `data/line_preview/`, where the app checks a rule it has no build of.
An instrument whose line items are NOT recorded (no rule id, no `data/line_items.config.json`): build the tables
as before — there is no kit to use, and an ordinary run never records a grouping.

## Menus — the rules that cause 422s
- **Task vs history:** task rows have `T = 0` AND `menu = 0`; history has `T < 0` and `menu ≠ 0`. Both
  markings must agree.
- `T` is relative (weeks, days, sessions — one consistent unit; say which in the description).
- **Menus still selling leave the fit.** The app tells P34 the business's write-off horizon in T —
  `floor(latest_exit_T) + 1` of its reference timing (`hcb applicability`) — and P34 leaves out every historical menu
  whose write-off is still ahead (`T + horizon > 0`): none of its outcomes is final yet. Keep building such menus as
  they are, their outcomes blank until the window has elapsed (`unlabeled.blocker: immature`); `hcb p34 validate`
  says how many P34 left out. Without a reference timing nothing is declared and P34 keeps every menu.
- A key may sit in historical menus at several T: each (key, T) is a line item of its own, with its own window of
  the key's ONE Sales tape — so an item offered in several menus keeps its one key in each (per-moment keys such as
  `<market>-<session>-<n>`, each carrying the item's whole tape, still work: P34 then sees different items). On one T
  a key is one order: the menus of that T offering it are pooled into it, and a `historically_chosen` row for it in
  two of them → 422. A T=0 key may reuse a historical id.
- `unit_cost` = landed cost per unit; `unit_price` = sale price per unit: the price the business expects to sell
  at. A posted ask alone does not establish a fill. A reliable disappearance can evidence demand there. Never name a feature `price`/`lcogs`.
- **One meaning per column.** `unit_price`, `unit_cost` and every feature have ONE definition, computed by one
  function with a decision time, for every historical menu and for today's menu. The names must match for P34 to
  read the tables; the meaning must match for it to learn anything. A history from another source derives its
  prices and features the way today's menu does, or today's menu the way the history does. The app compares each
  column of today's menu with the settled history (`column_shift`, applicability item 8).
- **Column integrity (`column_shift`, item 8).** At the pipeline check the app compares every column P34 receives
  (`unit_price`, `unit_cost`, `unit_price / unit_cost`, every feature) on today's menu with the history P34 learns
  from (the settled menus it is sent; all it is sent once P34 learns unsettled menus). A PSI of 0.25 or higher is advisory.
  Inspect `GET {base}/tool/skew` with `ref=learned` and `ratio=1`. Check the sources, units and cutoffs.
  Correct actual inconsistencies such as using sold prices in history and live asking prices today.
  A shared definition may be recorded in `research/column_definitions.json` (the file of the column notes, below) as
  `{"unit_price": "collectors/build_tables.py:price_at"}`. A function name alone cannot
  explain a shift. Preserve genuine market changes. `column_unlearned` (warning): a column filled today and blank in ≥ 99% of the
  learned rows teaches P34 nothing — fill it in the settled history the same way, or drop it.
- **Price-and-label groups (`hcb groups show`).** The key that prices an item and matches its later sales (e.g.
  brand|class|model|condition) is recorded with the grouping kit in two passes. First record menu members and
  pricing references before deriving prices. After labelling record those members again together with the
  outcome rows, before validation. Reconcile the keys, receipts and coverage with the outputs (`hcb groups show` writes `tools/hcb_grouping.py` when missing):
  `G.record_reference(frame, key="comparable_key", item="item_id", role="role", price="price",
  identified="identified", title="title", won="won", settled="settled", credited_item="credited_item",
  credited_price="credited_price", name="comparable_key", rule="brand|class|model|condition",
  rule_files=["collectors/market_rules.py"])`. One row per member: today's menu rows (role `menu`), the sold
  references that price a key (role `sale`, `price` = the sold price), the labelled history rows (role `label`: `won`,
  `settled`, the member whose sale credited the outcome and that sale's price). `identified` is true when the key
  itself names what the buyer of the item pays for (brand, model, condition, the whole machine or only a part of it).
  It is false when that is not known, and when a wider group than the item's own kind prices it (all cameras,
  because its own model has too few sales), whatever its title says. `rule_files` names the scripts that build the
  key. Look again at a kept group when a new signal appears or its price basis changes.
  Never edit `data/reference_groups.*` by hand. The app flags a group whose sold prices span more than 10× from p10
  to p90, and every key holding unidentified menu rows once more than 5% of the menu is unidentified. Among items not
  stated as identified it also flags a key holding more than 10% of the menu rows or of the settled winning labels,
  and a winner credited with another member's sale above 2× its own price. A cheap buy of an identified class holds
  nothing: `hcb groups show` counts such items and names the widest, so look there for a part booked at the whole
  item's sale. A flagged group not reviewed holds `hcb menu ready`, /validate and the fit (readiness row
  "Price-and-label groups reviewed", `menus.reference_unreviewed`; pipeline item 7). Decide every one: `hcb groups
  review --key K --decision split|exclude_unidentified|keep --why "…"` (repeat `--key` for one decision on several
  keys; `--file` for a JSON list of `{keys, decision, why}`). `split` / `exclude_unidentified`: change the key's
  code, record the key again, rebuild the prices and labels — the menu stays held until the new record no longer
  holds the group as it was. `keep`: only with a reason of 40+ characters saying why one price and one sales match
  fit every member; read the sample titles first (another class's words — case, charger, strap under "camera" —
  are mixed kinds). The senior review reads every kept group. The member may accept flagged groups instead.
- **Portfolio review P6: outside what P34 learned from.** Before Execute, the app compares every line P34 selects
  with the labelled rows of the history that fit learned from (the settled menus of its kept request; the unsettled
  ones too once P34 learns them): `unit_price ÷ unit_cost`, `unit_price`, and the forecast profit per unit against
  rows of similar cost. When half the lines, or half the forecast dollars, are above that history's 99th percentile
  on any measure, the review holds the portfolio; 10% above the 95th is a concern. P6 measures concentration in a thin tail. A rare price can have genuine support. When a hold names P6: check that `unit_price` and `unit_cost` are made
  by one function with one meaning for the history and today's menu (a live asking price beside a sold median under
  one name is the classic case); check the key that sets the price (a catch-all key gives every member the group's
  price); if both hold and the market itself moved, show the evidence and ask the member (`hcb ask … --holds
  robot`). Keep legitimate inferred outcomes. Never add artificial rows or rescale prices to clear a hold. Afterwards rebuild, `hcb p34 validate`, `hcb menu reassemble`.
- `qty` options: every executable quantity is its own row (all tiers, never pruned). Ints or floats, never mixed.
  Every row's `qty` is > 0 — P34 refuses a missing, zero or negative one; "do not buy" is no row, never `qty = 0`.
- `profit`: the row's outcome under the description's policy, had the business taken it (a declined deal's too),
  from what happened after the decision — observed, or reconstructed by the standard of `skills/data-build.md`; **blank (null) when unknown, never 0**;
  never on T=0 rows. Partial labels are fine where the rest cannot be known (an unlabelled row stays), and so is a
  fully labelled history. Each labelled row names how its outcome was obtained:
  `label_source` = observed | calculated | speculated | ours, `label_method` = its method's id in
  `research/LABELS.md` (`skills/data-build.md`). These two text columns (and the sales tape's `sale_source`,
  `sale_method`) are stripped by the app before P34 — never features. What P34 is told is each `profit`'s class, in
  its own optional column `profit_source`: `observed`, `own` (`ours`), `calculated`, `estimated` (speculated), blank when
  not classified. The app writes it from `label_source` into the request, for a P34 that knows the column. Never
  write `profit_source` yourself: a column of that name in your tables is left out.
- `historically_chosen` (optional): the option the business actually took (≤1 per (menu,key), and ≤1 per (key,T)
  over the menus of that T; a sized placement:
  the quantity in `hcb trade list` → `placed`). Never a test trade's (`test: true`: chosen to test an assumption).
  Omit the column when there was no previous business. `historically_available = 0` marks a row you generated
  (never chosen).
- Features: numeric only, present on history AND T=0 rows (the settled ones too), computed the same way, knowable
  at decision time (no leakage). Build what needs data P34 never sees: outside sources as of T, the item's own facts,
  figures of the outside market, the item's past figures from raw records that are not in the tables. P34 computes lags,
  averages and indicators of the menus and the sales tape itself (`skills/features.md`).
- **For aggregate demand methods, estimated past sales are required features**: for every row, the
  market's units of its item over trailing windows before the decision (also shifted back) and our units under the
  instrument's competition mode — declared in the labels report's `past_features` and recomputed by the app
  (`skills/competition.md`). P34's own guide: approximate values go into feature columns, on all rows.

## Sales tape
- `key, T (≤ 0), qty (> 0)`; fractional quantities are fine; `T` is the absolute period of the sale.
- Keep inferred sales distinct from settlements (`sale_source=speculated`): observed-only requests drop them.
  Legacy tape rows without `sale_source` stay unclassified. Preserve source classifications when rebuilding.
  Use `opening_event_id` on trade-derived members when available. Exclude the exact
  opening event as its own fill. A later disappearance of the same listing remains eligible.
- **The tape is the whole record.** For every key in the menus it carries every recorded sale of that key, from the
  oldest recorded to the most recent (`T ≤ 0`), whatever quantity was ordered — the market's record of that key's
  sales, or your reconstruction of them (`skills/data-build.md`): several rows per key, or `qty` above one. Never cut
  it to the horizon, a window, a size limit, a label policy or the options offered: shortening a history drops whole
  older menus (below) and never removes rows from the tape of a key still sent. P34's docs: the tape is "the entire
  known cashflow history for that item, not a subset corresponding to a smaller quantity".
- **A label counts only its own line item's window.** P34 replays EACH quantity option of a key against that one
  tape, period by period (its reference grounding): the lot of q units arrives at its menu's T plus its delivery
  (lead) time, the taped units sell from it in time order until q have sold or the horizon ends, and what is still
  held then follows the description's write-off — so an option of q units sells at most the units taped between its
  arrival and the horizon (a unit beyond the largest option changes nothing). Sales before the menu's T, after the lot
  sold out or after the horizon stay on the tape and never count. A line item whose window is still open now (not
  sold out, horizon not reached) is unsettled: its `profit` is blank. A `profit` you record follows the same rule.
  Never shorten the tape to fit the smallest option (one sale a key because a key is one offer): every larger option
  then sells nothing more, every deal earns most at its smallest quantity, and P34's deeper analysis has nothing to
  calibrate quantity on — expect it to refuse the history.
- **Every menu stands alone.** Each menu is replayed as if it were the only lot ever bought: no stock on hand, no
  outstanding order, no earlier batch still selling. Two menus that offer the same item — under its one key, or
  per-moment keys each carrying that item's whole tape — each replay the tape from their own T, so a sale inside
  both windows counts for both; a recorded `profit` is never a FIFO share of a ledger.
- P34 replays a sale at `T − T(menu of its key)` and counts it only inside its line item's window (delivery,
  inspection, listing — then the horizon). The pipeline check's `timing` declares that window and the app times every
  row against it (`skills/applicability.md`): recorded rows outside it stay on the tape and are counted for
  information only; a RECONSTRUCTED (or unclassified) sale outside its deal's window is the problem — that label
  counts a sale its line item could not make.
- P34 keeps the rows outside a window and never counts them (its parse report: `sales_rows_received`,
  `sales_rows_not_counted_before_menu`, and `sales_rows_not_counted_after_horizon` when the horizon is declared;
  `sales_rows_dropped_blank_key` counts rows without a key, `sales_rows_dropped_blank_t` rows without a T;
  `menus_keys_in_several_menus` counts the keys in menus at several T, `sales_rows_counted_in_several_windows` the
  sales inside two windows or more). Sales dated after now (`T > 0`) → 422.
- `unit_fee`: charged on every unit **ordered**, once, at order time — one value per key (same on every row of
  the key). Per-SOLD-unit commissions are NOT unit_fee; state them in the description.
- `unit_holding_cost`: per unit in stock per T step.

## Size limits (menu rows = history + current menu combined)
- **Free and sponsored-demo fits: 100,000 rows max** (hard — P34 refuses more; a free key's mock fits stop at
  50,000 rows and its request body at 25 MB). Without a P34 key the local scorer uses the same 100,000 bound.
- **Paid fits: 5,000,000 rows max** (P34's grounding refuses more in one fit; `hcb p34 validate` warns above
  2,000,000 rows: slow to upload and ground) — trim to what the decision needs only when a limit forces it: whole
  older menus, never information P34 could use (`skills/applicability.md`, item 6). This limit never forces it: a
  history over 4,900,000 rows is sent as its newest whole menus up to that by the APP itself (the full history
  stays on disk) — never ask the member to set the fit data amount for it; the member's amount below can send less.
- **The member's fit data amount** (Data tab → "Data used for the fit"; `hcb whoami` → `fit_data`; the line
  under the P34 tables in AGENTS.md): when it is set, the APP sends P34 only the newest N historical menus, the
  newest whole menus up to K rows, or the newest whole menus holding at most P% of the history's rows (never
  fewer than 10; a share's menus are counted again at each validate and fit) — of `data/menus.*` with every
  `hcb p34 validate` and fit (menus ranked by their latest T; the T=0 menu and the sales tape always whole). Keep
  building the FULL history: never trim it to that amount or below — the app trims the request, and the member
  may raise it again. The bounds above count what is sent. The app also tells P34 the amount in the description
  it sends ("## History sent with this request"), so never write it into business_description.md. A check or
  error that the request is still too big is the member's to fix (less data on the Data tab): tell them with
  `hcb ask` instead of trimming. Never change the amount yourself — not through the app's HTTP API either
  (CONNECT_AGENT.md's routes are for the member's own agents).

When P34's limits force you to trim (only then — never to save time, and never information: applicability item
6): keep the T=0 menu complete (every executable quantity — P34 refuses an incomplete quote
range, `t0_quote_range_incomplete`) and fit the history into what is left: fewer, more recent sessions
first — drop whole older menus, never a selection of rows or keys inside a menu, so the rejected deals stay
with their menu (P34 needs the whole menu), and never rows of the sales tape of a key still sent; in
business-led mode history rows may carry only the quantities that were actually offered and observed (the
grounding stage adds the alternatives). Say in the description what you dropped.

## Volume floors (warnings on business-led fits, but they decide quality)
≥ 10 historical menus — below that P34's models refuse the history; its deeper analysis needs 20 or more menus
with outcomes (13 is its arithmetic minimum: it sets some menus aside to check itself), and below that expect
only P34's simpler model to answer. ≥ 100 labelled rows (a `profit`, whatever their `label_source`) sharing one
quantity; ≥ 20 labelled deals per menu recommended; hundreds of T=0 deals. No share of the deals has to stay
without an outcome: a history in which every deal is labelled is fitted as it is. (P34's docs on the floors say
"observed" for any labelled row; in `label_source` and `profit_source` it is one class — never relabel to meet a floor.)
A history with no completed deals is refused ("this history cannot be fitted"); expect the deeper
analysis to refuse one where every labelled deal earns most at its smallest quantity (Sales tape, above).
For business-led fits, `labels.one_sided` warns about a history with at least 30 labels and no losses at
intake. Replay can produce different outcomes for other quantities. P34 applies its refusal policy to the
actual training labels after replay (`one_sided_outcomes`). Check for missing genuine losses or selection bias.
Keep an accurate one-sided sample intact. Unplaced proposals and expired offers alone have no realized P&L.

Keep every matured menu: a fixed window (a constant "newest 12 menus") stops the history at that size — a
defect, whatever the size. A history that grows many times over in one rebuild (a backfill: 12 menus → 200)
takes longer to ground and fit: before it, compare the fit times in `FIT_ATTEMPTS.md` with the menu's validity,
and when the whole history could not be fitted in time, tell the member (`hcb ask`). After it the app times a
full fit by the fits and context builds it measured on a history of about the same size (within 2×), not by
older fits on a smaller one: the first full fit on the larger history is the measurement. When full fits on it
cannot answer within a menu, the app builds P34's context ahead of the menus (cached fits) or stops sending fits
that cannot finish, and tells the member, whose remedy is the fit data amount above ("Data used for the fit") —
do not ask them again. Never trim the history yourself for fit time.

## The app's check of the outcomes (before every validate, fit and context build)
`hcb history check` distinguishes warnings from conflicting evidence. It uses the member's settings and the
outcomes in this request. Settlement follows the model's treatment of open menus. Prices are checked even on
unsettled labelled rows.

- **Signals for review** include fewer than 20% losses (`labels.too_few_losses`), positive take-all returns on the
  labelled subset (`labels.take_all_positive`) and at least 99% of 30 or more outcomes matching a method's opening
  margin (`labels.restated`). These are warnings. Check coverage, selection and actual later evidence. Never
  add losses, noise, exclusions or fees to meet a quota. A genuine at-ask fill can equal the opening margin.
- **Price contradictions** can hold even a single row. For a simple resale with no other receipts, `(profit + qty × unit_cost) / qty`
  cannot exceed `evidence_price` by more than rounding: a cent, or 0.1% of it when that is more, up to a tenth of
  `unit_price − unit_cost` (`labels.unevidenced_price`). Never infer disposal proceeds from profit
  that includes rent or other income. For a long-asset disappearance, compare the actual ask in force to inferred demand, whether the original listing or a
  buyer-equivalent one disappeared (`labels.own_listing_unevidenced`). For a changing ask put `active_ask`
  in the evidence, derived by the rule chosen at decision time. Keep evidence columns out of P34 tables.
  A missing price leaves the sale signal intact. Document any pricing model and leave unsupported receipts open.
- **Review** using `hcb history investigate --verdict legitimate|data_issue --summary "…"` is optional.
  A diagnosed data issue holds the affected request until resolved. The member still sees the warning.

A single public trade can open a same-venue opportunity and support a separate earlier decision. Preserve each
opportunity through grouping, even with an unknown outcome. Independent menus can reuse evidence. Never count
one unit twice within one menu or use a trade as its own future fill. See `skills/data-build.md`.

## Are the things you treat as the same the same? (`hcb goods`, after a validate)
After `hcb p34 validate` a sample of your tables is checked in the background, in a few minutes. The findings are
warnings: they hold nothing, and they stay on the Data tab until a check no longer finds them. After a rebuild they are
still those of the old tables: check again.
- `own`: gains booked at another item's sale. A part "sold" at the price of the whole machine.
- `today`: today's menu priced by another rule than history. A fallback price, another source, other units. Or only some
  kinds of lines ever get an outcome (the finding says which of the two).
- `mix`: today offers other kinds of items than history, and no column says so. History mostly working machines, today
  mostly "for parts": P34 would expect of them what the working ones brought. Send what tells them apart as a feature
  (condition, size, the kind of item) in history and today alike, or collect history for the new kind.
- `g…` (a price group's id): the group holds different goods. Half of its sales at $288, the other half at $160.

`today` needs nothing. `mix` needs a title for each line: from data/catalog, or from `lines` ({"file", "key", "name"}).
For the other two, name your tables once, where prices or outcomes come from price groups
(comparables, a class key, a fallback):
```bash
hcb goods tables '{"sold": {"file": "data/exit_sales.parquet", "group": "class_key", "price": "price",
  "paid": "prior_price", "name": "title", "at": "sold_at"}, "outcomes": {"file": "data/outcomes.parquet",
  "group": "class_key", "own": "asked", "booked": "resold_at", "name": "title"}}'
hcb goods check                       # the tables as they are now; waits for the answer
```
`sold`: the real sales behind the prices; rows alike in every column you name count as one sale. `paid` is what that
same item had cost before: it tells far more than a title, so keep it where the market shows it. `outcomes`: each past
item's own price, and the sale its outcome was booked at (empty: it did not sell). An item still for sale has no outcome
yet: leave it out (`"where": {"settled": true}`). P34 reads the titles of `sold`: name no column with people in
it. Fix the cause, rebuild, check again. When a finding is right for this business, say what you checked:
`hcb goods explain ID --why "…"`.

**Which rows of a table do not fit the others?** (`hcb forecast`, seconds)
```bash
hcb forecast data/exit_sales.parquet --target price --by class_key,year,condition,sold_at
```
Each half of the rows is forecast from the other half. A value far outside its range is a typing error, another unit or
another product: open that row at its source. With `--by`, name columns without people in them (no buyer, e-mail or
phone) and none that is calculated from the target (profit, margin): those hide the mistakes. `--ask FILE` says what a
missing value probably is: a hint what to look up. A forecast is a guess. Never write one into a table P34 gets (history,
today's menu, sales), not as a feature either, and take no price, outcome or choice of trades from it. When it is away, go
on without it.

## Your columns: a note, a test, and what P34 says of them
- **A note for every column you make**, in `research/column_definitions.json`: `{"reviews_90d": {"function": "<file>:<function>",
  "known": "at_decision", "meaning": "…", "source": "…", "family": "…"}}`. `known` is `at_decision`, `fixed`, `later` (known
  only after the date: must not be a feature) or `unsure`. The app sends the notes with the whole history; they change
  no result of a validate and drop no kept build. `hcb p34 validate` names new columns without a note.
- **Test new columns before they enter the history**: `hcb p34 columns test FILE [--columns a,b]`, FILE with `key`,
  `menu` (its id in your last fit), `qty` when a value differs by quantity, and the new columns for past lines. Free;
  waits up to 10 minutes.
- **`hcb p34 columns`**: the last test, and what P34's last build says of your columns: "helps", "not proven", "hurts" or
  "too little history" (none of them alone is a reason to remove one); and the columns it left out, with the reason.
- **P34 makes its own predictions** (the chance of a sale, the sale price) from the tables you send. You never write one
  into them.

## The business description (business_description.md) — P34 compiles it into code
It must state, as formulas: the business and venue; the decision cadence and the T unit; the decision unit and
limits; costs (landed cost, `unit_fee` per ordered unit, commissions per sold unit, holding); the horizon
(length in T, start event, half-open window) and the write-off (full / % with its base / liquidation and the
residual value); the realized-profit formula mapped to columns; the labelling policy (which rows carry
profit, how it was computed — observed, calculated or speculated, the methods of `research/LABELS.md` in
brief — whether sales were stock-limited); a data dictionary for every column; sources,
dates, unknowns. Keep the `## Parameters` block filled (`hcb param set`).
The decision unit, the costs, the horizon and the write-off are those of the business's instrument
(`research/INSTRUMENT.md`, `skills/instrument.md`): P34 decides only the quantity `q` — prices, triggers and venues
are the route's fixed rules (its arrangements, operations and close rule), stated here and in the line item. The app
sends P34 nothing else about the instrument.
Example formula (t5market): `profit = P·Σsales − c·qty − 2.5·qty − Σ 0.5·stock_before_k − s·(c+2.5)·qty`.

## Progressive results (P34's v2 API) and the calculation budget
P34 answers a fit in UPDATES: a fast first portfolio with the obvious trades, then deeper statistical analysis adds
less obvious trades, update after update, until it has nothing more to add — each further update slower than the one
before, and each charged for its compute. A trade once served is never withdrawn or resized; a row says in which
update it was added (`added_in_update`). The app — never you — takes the portfolio and stops P34 at the business's
CALCULATION BUDGET (`hcb p34 budget`): 3–5 updates with a trade selected (3 by default), max (until P34 has
nothing more to add), or a time limit (stopped that long after the fit is sent, whatever it has). If the time limit
passes without an answer the app cancels the fit and the menu ends without a trade. Whatever the budget, a
portfolio already served is taken a fifth of the menu's validity (1–15 minutes) before its expiry, in time for the
cart. Then the result is handed on like any fit's: `hcb p34 result SESSION` is the portfolio as taken.
- At Discover set `hcb p34 budget set --updates 3 --why "third update from the first menu"` for every cadence,
  including sessions and ticks. The first and second update budgets are disabled. If the market's description
  states an optimized budget of 3–5 updates, max or a time limit, use it with `--from-description` (no experiment).
- The EXPERIMENT (recommended otherwise): the next fits are taken at the budget as usual — the menu is traded — while
  P34 calculates on to its end; the app measures when each update lands and what it adds, then recommends (and
  applies, unless the member or their agent chose the budget). `hcb p34 budget show` has the evidence.
- The member's or their agent's choice stands: never change it — propose another with `hcb ask … --holds nothing`
  and the evidence.
- `hcb p34 status SESSION` shows a live fit's update ("update 2 · 14 trades so far — more expected").
- A HyperC PARTNER market (t5market): where P34 runs its fits on a progressive model, it serves NO portfolio while it
  calculates and issues ONE when the calculation ends — the status then reads "2 analysis steps ready — P34 issues
  this market's portfolio when the calculation ends", and the same budget and use-by END the calculation instead of
  taking an update. Where P34 does not, the app sends the fit to v1 with v1's own model by itself. Either way leave
  `--model` off: never pin a model to get round a refusal of the workspace's model on such a market.

<!-- hcb:if v3 -->
## Context cache (P34's v3)
P34 KEEPS this business's grounded history and fitted models as a CONTEXT: a fit that builds one sends the whole
history as always (a "create"); later fits name the context and send only the current menu's T=0 rows (a "reuse") —
P34 grounds the menu alone and scores it with the kept models: minutes instead of hours, billed much cheaper. The app
decides per menu and names the context itself; `hcb p34 context` says what the next fit does and why.
- A reuse scores the menu against the history and sales AS OF THE CONTEXT'S BUILD: new sales and labels reach P34
  only with a new build. The app refreshes the context once its history would grow by a tenth (a tenth of its menus,
  at least one, came after the menu it was built for — so every context serves the next menu too; on every market,
  however long its menus stay valid) — and at once on a hard reason.
- The member's switch "Always send full fits" (`hcb p34 context` says when it is on): every menu's fit sends the whole
  history and P34 rebuilds the context — slower and billed as a full fit each time. It is the member's alone: never
  change it. When cached fits would serve the business (fits that come late or cost too much, data that change
  little between menus), suggest switching back once: `hcb p34 context suggest-auto --why "…"` — one question, the
  member answers (refused while full fits are off, while a suggestion is open, and for 24 hours after the member
  chose to keep full fits or switched them on). Where a full fit answers after its menu expired (a fast market),
  full fits leave every menu unfitted — `hcb p34 context` says so: say it in the suggestion.
- Hard reasons — each DROPS the context, and the next fit uploads the whole history and P34 grounds and fits it again
  (slower and dearer): a change of the text P34 is SENT (the P34 description — a change waiting in
  `business_description.md` drops it once it is sent —, `decision_line_item.md`, the fit data amount's note), of the
  data's COLUMNS (their names in `data/menus`, `data/current_menu` or the sales tape `data/sales`), of the fit data
  amount, of the outcome policy or of the model; a rebuilt history (a backfill, a resize). Change them only when the
  economics or the data really change — never casually, never to "refresh" a fit.
- A reuse sends the T=0 rows with EXACTLY the context's Menus columns: keep every history column on the T=0 rows
  (P34 refuses another set, and the fit then sends the whole history — slower). `hcb p34 validate` checks those rows
  locally when the fit reuses (nothing is uploaded).
- New data that matters (a big backfill, relabelled outcomes): `hcb p34 context refresh --why "…"` right after it,
  hours before a menu, so the fresh context is ready in time — never at `hcb menu ready` (asked while a menu is
  open, it serves only the menus after it). At most once in 12 hours; refused in setup and while a context is being
  built.
- `hcb p34 context drop --why "…"` only for a WRONG context (P34 grounded something you have fixed since).
- P34 drops a context unused for 3 days (or 7 days old); the next fit builds a fresh one.

<!-- hcb:end v3 -->
## Results
`hcb p34 result SESSION`: rows with `qty > 0` are the portfolio; `qty = 0` or an absent key = do not trade;
an all-zero menu = no trade (often: too little labelled history or weak features — add data/features).
Rows of the selection we already hold are dropped before the cart (`skills/workflow.md`); never add holdings or
executions as table columns — the business's own past choices reach P34 only through `historically_chosen`.
Once HyperC switches it on, a non-sponsored fit's stored result (`fits/<id>/result.json`) also gives each selected
row `lanes` = `{"-30": p, …, "30": p}`: P34's predicted profit for that item at looser (−) and stricter (+)
selectivity, with no quantity. The app's portfolio sizing reads it; `hcb p34 result` leaves it out. Never edit it,
copy it into tables or treat a lane as an order. Results of a sponsored fit never carry it.
A failed fit carries `error_code` and `feedback` (markdown diagnosis): read it fully before changing anything.
Failure codes: `grounding_input_needs_review`, `insufficient_historical_data` (too little to learn from: too few
menus with outcomes, or outcomes whose best order size is always the smallest or the largest — read its
`feedback`), `quantity_not_identified` (a larger order never earned more than the smallest in the history: check
how the outcomes count units sold — more history will not help), `one_sided_outcomes` (no outcome P34 would learn
from is a loss — read its `feedback` and check for missing supported losses. Never infer a loss from expiry alone), `model_orders_nothing` (a loss predicted at the smallest quantity in
every historical decision), `historical_data_too_large`, `grounding_service_failed` (P34 side),
`model_fit_failed` (P34 side), `fit_canceled`, `result_outside_quoted_options` (T=0 quantities incomplete).
A refusal of the history on data — too little to learn from, quantity not identified, too large, it would order
nothing, no losing deal — is evidence about YOUR history, whichever model or step said it and whatever a smaller
model selected; only a crash, a timeout, a lost task or an infrastructure failure is P34's side. "Too large" can be
either: P34 says it too when its model "ran out of memory" — P34's side on a history no larger than one it fitted
before. In `FIT_ATTEMPTS.md` a step that "was not run (held)" is the app's hold of a step that refused this same
history on data 3 or more times in a row — its earlier refusals are the evidence; the member can lift it — or of a
step that did not finish within a menu's time 5 menus in a row (no verdict about the history; the note says which) —
and one that "did not finish" was cut short (the menu's use-by, the budget): no verdict, never evidence about the
history. The same failing input 3× is refused — change it.

## Free keys
A `free-` key validates, runs mock fits, and runs REAL fits only on supported playground markets (t5market),
with the market named in the business description. Anything else is refused with `free_key_limit` ("not
available on a free key"): that is not a defect in your tables — do not rebuild them to get around it; tell
the member (registering lifts it). A free key has no HyperC LLM access: robots run on the member's own
DeepSeek key.
