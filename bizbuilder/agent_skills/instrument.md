---
description: The instrument - the one executable policy the business trades by, one route F.B.S of HyperC's P34 instrument grammar recorded in research/INSTRUMENT.md with its bound terms; every robot FOLLOWS it in every run (the description, the line item, the scheme, the data and the menus implement exactly it), and when the business does not match it the robot reports the discrepancy with hcb instrument discrepancy so the member decides whether the instrument changes or the business is rebuilt to follow it; choosing it happens once, with hcb instrument guide
---
# The instrument: follow it

The business's **instrument** is the one executable policy it trades by: what opens a position, what the operator
does, who pays and how it ends. It is one **route** of HyperC's P34 instrument grammar — one policy family **F**
(the opening base, leg sequence, ordered operations, close rule and cash return), one buy arrangement **B** and one
sell arrangement **S** — with its bound **deployment terms** (`quantity_increment`, `H_days` and the family's own;
never `q`: P34 decides the quantity at every menu), the **market observations**, the robot's **paragraph** in
execution order and the member's commentary. The member sees and edits the same record on the Instrument tab.

- `research/INSTRUMENT.md` — the app's copy of the recorded instrument (never edit it): the route, each part's
  definition, every deployment term with its value or `UNBOUND`, the observations, the brief in execution order, the
  paragraph, the member's commentary, a worked preset and H. AGENTS.md carries one binding line about it.
- `skills/instrument-glossary.md` — every term it uses (`hcb instrument define TERM` prints one).
- `hcb instrument show` (also `hcb whoami` → `instrument`) — what is recorded, who chose it, its terms, H, whether
  THIS run may author it (`authoring`), a discrepancy that is with the member, a rebuild under way, and `fit_hold`
  when the business's fits wait for the instrument.

## It is chosen once — then every run follows it

The instrument is **chosen** with the authoring guide (`hcb instrument guide`) in the runs made for that:

- **Discover, step 4b** of a new business (and while it is still at Discover);
- **a business with none recorded** — one from before instruments, or after a Rework dropped the robot's own: the
  run that is asked records the one the business runs;
- **the member's own instrument change** (they committed another instrument, or asked for a supported route): the
  change's block says what each stage does (`skills/business-change.md`);
- **a variant** still on the copy of its source's instrument that it may re-pick (AGENTS.md says so);
- **the member's "change the instrument to match the business"** — their answer to a discrepancy (below).

In **every other run** — collecting, assembling, a menu, operating, improving, investigating, revising the outcomes,
changing the description, a rebuild — the recorded instrument is a given: `hcb instrument guide`, `routes`, `check`
and `set` do not answer, and you do not choose it again. You build and operate **exactly** what it says.

## The route is the directive

Once recorded, build and rework everything so that it implements exactly this route — its opening commitment,
operations, payer, exit, close rule and cash return, the bound terms, your paragraph and the member's commentary:

- the **description** (`business_description.md`): the Decision unit is the opening unit that P34's `q` counts;
  Costs and fees, the Horizon and write-off and the Labelling policy follow its exit, close rule and residual on
  failure;
- the **decision line item** (`hcb line-item set`): one menu line is one opportunity of this route, with its fixed
  rules (below);
- the **scheme and its timeline** (`skills/scheme.md`): the buy arrangement, the operations, the exit and the close,
  every wait with its reason;
- the **data** (`skills/data-build.md`): the history and the current menu hold the opportunities this route trades,
  and every outcome follows its operations, close rule and cash return;
- the **menus**: assembled as the route defines one line — and as its **line items** (below) group the venues'
  items into lines.

A change of the **description** is never a change of the **instrument**, and the other way round: when you change or
propose to change what the business does (`skills/business-change.md`, a new approach, another exit rule, another
venue role), check it against the instrument first — a change the instrument does not allow is a discrepancy, not a
description edit.

## When the business and its instrument differ: the discrepancy

You find one when — reading the files or the data, building a stage, operating, reviewing — the business **does not
do** what the instrument says (it sells at any bid and the instrument has a reserve; it holds seven days and the
instrument closes at once; another payer; a bound term the line item or the labels ignore; a level the instrument
needs and leaves `UNBOUND`), or the instrument **cannot be built** on this market (the venue does not offer its exit,
the history cannot show its outcomes).

1. **Never settle it yourself**: do not drift from the instrument, do not rewrite the description to match another
   policy, do not invent an unbound level, do not record another instrument.
2. **Report it**: `hcb instrument discrepancy --about route|terms --what "…"` — `route` when the opening, the
   operations, the payer, the exit, the close rule or the cash return differ; `terms` when the route fits and a
   deployment term differs or is missing. `--what` says what the business does that the instrument does not say,
   with the file, the line or the number that shows it.
3. **The member decides**, in one question: **the instrument changes to match the business** (a robot records the
   instrument the business actually runs, or the senior review's proposed correction is recorded — nothing is
   rebuilt), or **the business is rebuilt to follow the instrument** (a business change: from Discover when the
   route differs, from First menu when only its terms do).
4. **Until they answer, build and operate by the recorded instrument** and go on with your task. One question at a
   time: a second report while it is open, or soon after the member decided, asks nothing again. **Fixed since?**
   When your own work made the business do what the recorded instrument says again — what was found is fixed (a
   senior review's finding your feedback run fixed, say) —, close the question: `hcb instrument discrepancy withdraw
   --why "…what you changed"` (the member reads it; nothing else changes). Never when the record is what is wrong:
   that is the member's to decide. Left open, the member still answers it later — about a business that no longer
   matches it.
5. **When you propose another instrument** (in `--what`, or in a run that may author it), try the simplest applicable
   one first: production support before testing; the fewest operations; an ordinary purchase and a posted or spot
   sale before a limit, auction, negotiated or price-discovery mechanism; no exit policy (F106 `configured_exit`)
   unless the business's sale is really repriced by a rule or executed against a dealer or a book — a more complex
   route only when the simpler one cannot express what the business does, saying why.
6. **A proposal recorded by mistake** — `hcb instrument set` or `lines set` answered `"status": "proposal"` for a test,
   an experiment or a wrong value — or one your newer evidence shows wrong: withdraw it AT ONCE, `hcb instrument
   proposal withdraw --why "…"` (what was wrong with it: the member reads it). Its question closes, the member is told,
   nothing else changes. Recording the instrument in force again does NOT withdraw it — the question stays and the
   member may approve it. One the member already answered is theirs: it stays (they are told you withdrew it); their
   own proposal is never yours to withdraw.

The app asks the member itself about a gap it knows in the recorded instrument — a trigger exit with its level
unbound, a draft exit policy from Fit on (where its exit system is built): a robot sets it from how the business sells, or the member
sets it on the tab. An answer the member gives you carries an **INSTRUMENT CHECK**: decide whether it changes the
instrument, and record it (a run that may author it) or report the discrepancy — or say in one line that it does not.

The **senior review** checks the same and proposes the corrected instrument itself; its finding reaches the member
as the same question — never act on a review's instrument finding yourself.

## A Rework starts from scratch

A Rework restarts the business from Discover. The instrument a **robot** chose before is dropped with it: none is
recorded, and Discover's step 4b chooses it again for the new approach. An instrument the **member** chose (the
Instrument tab, their agent, a market definition) stays: it is the directive the new approach implements.

## Clones and variants

A clone or a variant starts with the COPY of its source's instrument. A variant made to **try another instrument**,
or a copy a robot chose, is re-picked by the variant's robot first (AGENTS.md says so; past Discover another route
sends the variant back to Discover to rebuild its market). A copy the member chose is binding on a plain variant.

## What P34 decides — and what it does not

- P34 picks, at each menu, which opportunities to take and **how many units** of each (`q`). That is all it decides.
- It never sets a price, a trigger level, a venue, an effort level or a negotiation move: those are **fixed rules**
  of the route, written in the decision line item, applied the same way to the history and to today's menu.
- It learns from outcomes over a **fixed horizon** H with a declared **residual on failure**: an open-ended wait needs
  both — the sale, write-off or liquidation of whatever is left at H.
- The app sends P34 nothing about the instrument itself: it reaches P34 only through the description and the line
  item you write for it.

## HyperC's support

Each route has a support level by HyperC's models (`hcb instrument show`): **production** (Supported), **testing**
(In testing: results may be less reliable — a `short.cover` route's fits wait until the app sends short menus,
`fit_hold`) and **unsupported** (Not supported yet: a violation — the robot is stopped until the member decides:
choose a supported route, keep it, or pause the business; a support HyperC lowers after an upgrade counts too). **Never allowed**: market abuse by the operator or a related party (wash volume, shill
bids, a corner or squeeze, spoofed depth, false scarcity…) — such a pattern is only ever an observation of what
OTHER participants do.

## H — the capital freeze control and the write-off recommendation

`H_days` (the horizon from the opening commitment to the final closeout, in calendar days) is also the business's
**capital freeze control**: how long money may stay in one position — 1 hour to 24 months (seconds and minutes are not
supported yet). The member may set it on the Instrument tab; the run that chooses the instrument binds it (`--param
H_days=…`) when the evidence fixes it. Unbound, the app estimates it from the scheme's timeline (cash back), else from the description's horizon.
Keep the description's horizon, the write-off and the timeline consistent with it. A position held past H + 10% gets
a **write-off recommendation** for the member: follow the route's close rule and residual on failure — never hold on
in the hope of a better price.

## The exit policy: how the sale is priced and executed

An instrument may carry an **exit policy** (catalogue 2.1): a profile (`buy_box`, `dealer`, `comparables`,
`deep_book`, `shallow_book`) with its reference, update and execution, and the settings those make active —
research/INSTRUMENT.md's "Exit policy" section. It is part of the instrument: build the line item, the labels and
the sale exactly by it, and a business that sells otherwise is a discrepancy like any other (`--about terms`). The
route `configured_exit` sells only under one. Settings left UNBOUND make a **draft** policy: the executor does not
start on it — never invent them. In a run that authors the instrument, `hcb instrument exit` lists the registry and
`hcb instrument check | set … --exit-policy '{…}'` (or `--exit-policy-file PATH`) checks and records it; a route
that cannot carry it is refused with the compatible route named. `configured_exit` with a pace or zero-order
markdown (comparables, then mark down until it sells) is **in testing** with its policy, though the route list shows
its retail price-discovery sale capped (listed without a policy); on every other family that sale stays unsupported.

**Who sets what.** The member CHOOSES on the Instrument tab: the profile (its reference with it), the price updates,
the execution, the final sale at H and the residual. The reference source, its maximum age, what a missing reference
does, the fallback source and the comparables' lookback are the Data tab's — fill one only while it is empty; a value
the member saved there stays. The policy's revision (`policy_revision`) is the app's: never send it (the app numbers
every change). Every other setting is YOURS: fill the missing ones from evidence — in the change the member's commit
filed, at Discover, or as the "Correct the instrument" robot the app starts for a draft policy from Fit on — sending
only those settings with the SAME route (`--exit-policy '{"settings": {…only those…}}'`: merged over the recorded
policy; `hcb instrument show` → `details_to_fill` names them). Another choice of the member's is never yours: it is
recorded as a PROPOSAL they decide.

## Line items: how units are grouped — follow them exactly

The instrument also says, in its own section (research/INSTRUMENT.md "## Line items"; the Instrument tab's "Line
items"), **how line-item volume grouping is established** and **how bundling is handled** — decided at Discover,
BEFORE any outcome is reconstructed, and then followed precisely:

- **Grouping** — one of: *single unit bought and sold* (every venue item is its own line: P34 cannot yet choose
  among items that can only be bought one at a time — not supported yet); *product ID exact match* (a ticker, UPC,
  ASIN, the venue's own item id, a title…: every item with that id is one line; a coarser exact id may be recorded
  as a second level, e.g. the asset id, then the title); *selected features match + thresholds* (the features you
  name, each with its tolerance, weight and reason, combined by a weighted mean or the largest difference, the
  same line up to the limit — the formula shown is GENERATED from them, there is no second text); *embedding
  distance + threshold* (in testing: the items whose descriptions a buyer reads as the same thing — below). "Only
  within the same …" names columns a line never crosses (the painter of a sea view). No grouping column is ever an
  outcome or a later fact.
- **Bundling** — none, or bundling / unbundling (recorded only — not supported yet).
- **Venues** — per venue the id it uses for an item and the column that holds it, how a line maps to it and which
  items an order of q units buys (the cheapest items of the line first, or the items the order names); and whether
  every venue and the member can tell which item a line is (applicability item 18).
- Its **rule id** names the rule: every historical menu, the task menu and the sales tape are built with the rule
  of that id, by `tools/hcb_grouping.py` — group first, then write the three tables (`skills/p34-contract.md`,
  "Line items"). A table built another way is refused at `hcb p34 validate`.

A section that is `NOT RECORDED`, a `DRAFT` or `NOT SUPPORTED YET` says so in INSTRUMENT.md. An operating business
from before line items reads ONE line there — "Line items: not recorded" — and keeps building its tables as they are
built now: its runs never record a grouping (`hcb instrument lines set` is refused to them; the app asks the member). A line-items level never
stops a robot and never holds a fit; a new business cannot leave setup while its section is missing or a draft (or,
when it is not supported yet, until the member answered "Keep it"). Changing the rule on a built business is a
change of terms: the three tables are regrouped from First menu and every per-item label is discarded and
recomputed from each line's own sales (`skills/p34-contract.md`). You never loosen the grouping yourself outside a
run that authors the instrument: a looser rule is a proposal the member decides (`skills/no-trade.md`, regroup;
`skills/risk.md`).

**Who sets what.** The member CHOOSES the grouping method and the bundling mode on the Instrument tab; every other
part is YOURS — the venues (each one's id and column, how a line maps, which items an order buys), the method's own
details (the id levels, the features with their tolerances and reasons, an embedding's text columns, model, width,
store and pin, the threshold, the aggregation), `within`,
`why`, the bundling's units and ratio, and whether every venue and the member can tell which item a line is. When the
member chose and left the details to you (`hcb instrument show` → `details_to_fill`, the run's FILL THE DETAILS line),
record the missing parts FIRST — `hcb instrument lines set '{…only the missing parts…}' --why "…"` lays them over the
member's section, their two choices stay — then build by it. Filling details the record lacks is never a loosening.
Another method or bundling mode is never yours on the member's section: it is recorded as a PROPOSAL they decide.

```bash
hcb instrument lines                                       # the choices: methods, id kinds, the two coded forms, an example
hcb instrument lines check @research/line_items.json       # validates; prints the generated formula and the rule id; records nothing
hcb instrument lines set @research/line_items.json --why "…"   # the section alone: route, shortname, terms, paragraph stay
hcb instrument set|check … --line-items @research/line_items.json   # with the whole instrument (Discover's step 4b)
```

### Embedding distance + threshold: items whose descriptions a buyer reads as the same thing

Use it when there is no exact id and buyers treat near-identical descriptions as the same thing: free-text unique
listings — lots, used parts, used books, equipment, handsets. Where an id or numbers say what an item is,
`product_id` or `features` stay better (exact, and nothing to pay). A line is the items whose description vectors lie
within a cosine distance of the line's first item (its anchor: chronological, as a feature rule's — a later menu
never regroups an earlier one). The method is **in testing**: HyperC has not proven it on P34 yet — choose it where
it fits, and tell the member in your summary.

```json
"grouping": {"method": "embedding", "within": ["condition"],
  "embedding": {"model": "qwen/qwen3-embedding-0.6b", "dimensions": 256, "store": "grouping",
                "model_version": "<what G.store_pin(cfg) prints>", "text": ["title"], "sales_text": ["title"],
                "distance": "cosine", "threshold": 0.12, "widen_to": 0.18},
  "sales_by": "embedding", "aggregate": {"rule": "cheapest_first", "price": "median", "max_options": 10},
  "why": "…"}
```

- `text` — the menu items' columns that describe an item (a title, a description), joined in that order;
  `sales_text` — the sales table's (blank: the same names). Never an outcome or a later fact.
- `model`, `dimensions` (32 up to the model's own width — 1024 for qwen3-embedding-0.6b; 256 keeps near-duplicate
  titles apart) and `store` (`grouping`, kept in
  `text/stores/grouping`): a store holds one model at one width (`skills/text-features.md`). `model_version` — the
  store's pin, exactly as `G.store_pin(cfg)` prints it: a build on a store with another pin is refused, so a lost or
  recreated store is a new rule and a full rebuild.
- `within` — what text blurs but the price depends on: condition, grade, size, edition, language, platform, or a
  price band column known at decision time. A line never crosses them.
- `threshold` — the largest cosine distance (above 0, at most 1) to a line's anchor that is still the same line;
  `widen_to` — how far the app may widen it later (from `threshold` to 1; blank: never).
- `sales_by` — `member` (a sale names a menu item: exact, nothing more to embed) or `embedding` (the market's sales
  are other people's listings, as in resale: on each menu whose window holds the sale, its text goes to the nearest
  line with an offer on THAT menu within the threshold).

The order of work, in your build scripts (`sys.path.insert(0, "tools"); import hcb_grouping as G`; `cfg` is the
section as `{"grouping": …}` until it is recorded, then `G.load()`):
1. **Embed** — `G.embed(items, cfg, sales=sales)` over ALL the items (every historical menu and the task menu: a
   frame or a list of frames; `sales=` only when `sales_by` is `embedding`), in a script of its own run under `hcb ram
   run --name grouping_embed -- …` (no `text/hcb_text.py` yet: `hcb text kit` writes it first). It is the ONLY call that pays (credits, under the member's caps): it embeds exactly
   the texts the rule reads (`G.text_of(items, cfg)`) that the store lacks, and a stopped run resumes. On
   `G.EmbedUnavailable` exit with its `.exit_code` — 4: refused for now (Robots off, a cap, credits); 75: stopped,
   run it again. Any other `G.GroupingError` is a request the app refuses as wrong (a model it does not serve, a
   width above the model's own): fix the rule, waiting does not help. No other call of the kit embeds: a history row without a vector raises `G.MissingVectors` (`.n`
   texts) — run `G.embed` first.
2. **Pin** — `G.store_pin(cfg)` → `embedding.model_version`.
3. **Pairs** — `G.pairs(items, cfg)` prints real item pairs per distance band (0.05, 0.08, 0.12, 0.16, 0.2, 0.25).
   Judge each band — are its pairs the same thing to a buyer? — and write the pairs with your verdicts into
   `research/GROUPING.md`: `threshold` = the widest band whose pairs are the same thing, `widen_to` = the next band
   that mostly still holds. The member and the senior review read that file.
4. **Preview and record** — `G.preview(menus_raw, sales_raw, cfg, horizon=…, save=True)` gives the rule's numbers and
   keeps the raw items in `data/line_preview/` (`G.save_preview(menus_raw, sales_raw)` keeps them alone), so the app
   can check the rule on the history — it reads the stored vectors and never pays. Then `hcb instrument lines check`
   and `set` (or `--line-items` with the instrument).
5. **Build** — as for every rule: `anchors`, `line_of`, `collapse`, `tape`, `record` (`skills/p34-contract.md`).

Every cycle the task menu's new listings are embedded (`G.embed`) BEFORE they are grouped. While the gateway is out
(the embed script exits 4 or 75), run the build anyway: an item of the task menu without a vector becomes its own
line, and `record("current_menu", …)` accepts that for up to `unembedded_max` of its items; a historical menu without
vectors is refused, and waits for the next embed. With `sales_by` `embedding` a sale inside a menu's window needs its
vector too: a new sale not embedded yet stops `tape` (`G.MissingVectors`) and the build waits for the next embed —
only a `member` rule (or a cycle with no new sale) delivers the task menu through an outage.

## Competition: how many of the market's sales are ours — follow it exactly

research/INSTRUMENT.md's "Competition" section says how the business deals with competition: Dump price, Equalizing
price shuffling or Market preservation. The **member** chooses the mode (Equalizing until they do); you record the
rest — who the competitors are, how the venue splits sales, how aggressive the rivals are, the mode's parameters, how
the repricer follows it, and your recommendation (`skills/competition.md`). Every reconstructed outcome, the sales
tape, the estimated past sales (P34 features) and the repricer follow the one mode. Never set the mode yourself.

```bash
hcb instrument competition                                  # the section in force, what is missing, the formulas
hcb instrument competition check @research/competition.json  # validates; prints the rule id; records nothing
hcb instrument competition set @research/competition.json --why "…"
```

## Outcome bounds: what P34 checks your labels against

P34 checks every label and forecast it is given: a label more than 10× its row's own value and beyond the history's
spread, and — where the request says what bounds the outcomes — a label or forecast above the most its row can make.
The app declares those bounds from the instrument; there is nothing to do for them:

- an instrument that posts a fixed ask (its family's catalogue sell price is `posted_fixed`, and its exit policy, if
  any, never raises the opening ask) gets `{"max_unit_proceeds": "unit_price"}`: each row's `unit_price` is the ask its
  units are offered at, and no sale brings more. No fee is assumed;
- any other instrument gets none.

Override them ONLY for an exception, with the why:
- memecoins and other outcomes far beyond the usual return that really happen: `{"outcome_tail": "heavy"}`;
- a contract that pays at most $1: `{"max_unit_proceeds": 1, "outcome_tail": "heavy"}`;
- a fixed-ask business whose `unit_price` is not the ask its units are offered at (an expected realization, a
  reference below the ask): `{}` switches the ceiling off — or make `unit_price` the ask;
- selling fees (`sell_fee_rate`, `sell_fee_per_unit`) only when your labels deduct them: a fee they do not deduct
  flags every full-price sale. A fee that varies: its LOWEST; a fee per order, per month or on payout is not per unit.

```bash
hcb instrument bounds                                         # in force, where they come from, P34's last findings
hcb instrument bounds check '{"outcome_tail": "heavy"}'      # the ceiling it gives; records nothing
hcb instrument bounds set '{"outcome_tail": "heavy"}' --why "memecoins: a 50× move in a day is a real sale (sales tape)"
```

Setting what the instrument gives removes your override. The member's choice on the Instrument tab wins: yours is
then not recorded. When P34 flags labels (FIT_ATTEMPTS.md, "P34's plausibility check"), check them first — P34 does
not know the business: fix an outcome rule that made them (a liquidation, a sale far above the row's own price) at its
source and rebuild the labels; override only for outcomes that really happen. Never trim the history or drop rows to
quiet a flag.

## Commands

```bash
hcb instrument show                                        # what is recorded, its terms, whether this run may author it
hcb instrument define at_h                                 # a term of the glossary (skills/instrument-glossary.md)
hcb instrument discrepancy --about terms \
    --what "decision_line_item.md sells at any dealer bid after two weeks; the instrument's exit needs a reserve price and reserve_price is UNBOUND — the business has no reserve"
hcb instrument guide                                       # the authoring guide — only in a run that chooses the instrument
```
