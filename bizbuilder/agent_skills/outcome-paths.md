---
description: Outcome paths - how to learn what a deal earned, from a signal to our sales; hcb recon score, hcb risk paths
---
# Outcome paths: how this business learns what a deal earned

Reconstruct missing outcomes from market signals under the member's risk strategy (`skills/risk.md`).

## The order of search

1. **A source of realised outcomes first.** A sold-items record, an order export, a settled-trades feed, the
   member's own sales, a partner's record. Search seriously before you say there is none: the venue's API and
   seller tools, price trackers, archives (`hcb web search`, `hcb web fetch`, `hcb datagw GET /v1/sources`), a
   member's service (`hcb ugs catalog --q …`), the member (`hcb ask "…" --outcomes`).
   **Found means it returns outcomes of THIS business's own deals NOW.** Count them and file the number
   (`outcomes_now`, with `counted`: how you counted). The own orders or trades of a NEW account, an export with no
   settled sale yet, a feed that starts later: a FUTURE source, not a present one — `outcomes_now: 0`, and the
   paths below are searched exactly as when no record exists.
2. **Search how practitioners estimate sales on this kind of venue** (`hcb web search`): sellers, trackers and
   researchers have usually worked out which published field follows a sale there, and how far it is off.
3. **If no record exists: every published field a sale moves.** Each is a candidate path. The usual ones:

   | Signal | What moves | Family |
   |---|---|---|
   | a sold counter, a "N sold" badge, a sale event feed | one step per sale | `events` |
   | a sales rank | improves at each sale, decays between | `events` |
   | a stock or quantity-left count | drops by the units sold | `events` |
   | a review or feedback count | rises some time after some sales | `events` |
   | a listing that vanishes | infer demand at its last price unless venue facts contradict it | `vanished` |
   | sellers dropping out of an offer | a seller who sold out leaves; so does one who gave up | `events` |
   | price reactions | the lowest ask steps up after a sale, a seller reprices | `events` |
   | comparable listings that sold | the same item sold elsewhere at a price | `comps` |
   | the venue's own record of a sale | the sale itself | `record` |
   | anything else you can defend | your own probability | `custom` |

   Look for at least three. Fewer exist? Say why in `fewer_why` — the member is told.
4. **Reference sets**: history another party already holds for this kind of deal (`hcb risk reference search`, a
   dataset, buyers' shared trades). Name them as candidates, each with the verdict `hcb risk reference check --set
   ID` printed (the app checks again: a guessed verdict is refused). Never buy or install one: the member decides.

## For each path, write down

- the **field** and **where it is published** (the page, the API, how often it can be read);
- the **mechanism**: why a sale moves it, in one or two sentences;
- **which way it errs**: `over` (it reports sales that did not happen — a withdrawn listing read as sold), `under`
  (it misses sales — two sales inside one reading), or `both`, and how;
- **what would prove it wrong**: a check against something known (our own settled orders must show up);
- a **scored sample** where the field can be read now, and your **verdict**: `build`, `hold` or `reject`.

A field that cannot be read at all (behind a login nobody has, removed by the venue): verdict `reject`,
`"unreadable": true`, and `why` in 40 characters or more. It still counts as searched.

## From a signal to our sales

A single disappearance can support substitution at the last price even for the original listing.
No second listing, measured `sale_share` or aggregate table is required. See `skills/data-build.md`.

An aggregate reconstruction (`events`, pooled `vanished`, `comps`, `custom`) rests on three steps you state in the labels
report's `signal_model`, each with a low, a high and its source — the app keeps no number of its own:
1. **Detection** — what one event is (a venue-counted event needs no threshold). **Count events, not days.**
2. **Units** — the market's units one event stands for (`units_per_event`).
3. **Ours** — the competition mode over the competitors counted over time (`skills/competition.md`).

No strong line: weak evidence is a wider range, never a cut or a share of rows kept. The details, and the past-sales
features the same steps give every menu row: `skills/competition.md`.

## Scoring: evidence in its own file, then `hcb recon score`

Every reconstructed outcome gets a **match** (how exactly the evidence is about THIS deal, 0 to 1 — the same
whatever the verdict) and, for aggregate estimates, its **competition numbers**. You write the **evidence**; the app checks it.

1. Write one evidence row per reconstructed outcome into a file of your own (`research/…` or `data/raw/…`,
   `.parquet`, `.csv` or `.jsonl`): `menu`, `key`, `qty` exactly as in `data/menus`, the `family`, that family's
   fields and the competition columns (`skills/competition.md`, "The evidence row"). `hcb recon schema` prints an
   example row per family and every rule.
   On a business whose instrument groups items into lines (`skills/instrument.md`, "Line items"), the kit's `tape`
   writes `data/line_evidence.*` — `menu`, `key`, `match_kind`, `similarity` for every (menu, line) it taped: join
   those two columns into your evidence rows, never grade the match yourself. An exact product ID gives
   `same_listing`, `same_product_condition` or `same_product_variant` by the kind of id; a feature rule
   `group_features` with `similarity` = 1 − the largest difference between a sale and the nearest of the menu's own
   offers, an embedding rule `group_embedding` with 1 − the largest distance ÷ the limit. An outcome of our own
   placed order is `own` (exact) — only where the placed items are on file (`ledger/placed_lines.csv`). No column
   starting `li_` ever goes into an evidence file or a table.
2. A sample first: `hcb recon score --in research/evidence.parquet --sample` writes nothing; it answers with the
   rows, the median match and our share of the market's units — the numbers you file with the path (30 rows or
   more).
3. The real table: `hcb recon score --in research/evidence.parquet` writes `data/label_scores.parquet` and the app's
   sums (`data/label_scores.meta.json`). A row of a family the risk strategy does not admit is refused there (score
   it with `--sample` only) — see "A family that is not admitted" below.
4. **Re-score after every rebuild of the history.** The command REPLACES the score table with the rows of the
   file it is given, so the evidence file holds EVERY reconstructed row: a labels monitor that adds rows
   appends their evidence to that file and scores the whole file (a script may run `hcb recon score`), never a
   file of the new rows alone. A file that would leave outcomes still in `data/menus` without their score is
   refused (`--replace` when that is meant).

**Evidence and scores never go into `data/menus`, `data/sales` or `data/current_menu`:** every column there is a
P34 feature, and `sold`, `units_ours` or `market_units` (a window after the decision) tells P34 the answer — refused
once the business scores its reconstructions. Past-sales features look only before the decision: they belong there.
For aggregate estimates `sold` = min(units_ours, units_cap) ≥ qty. A binary scenario carries its own verdict.

## The labels report

- A reconstructed row is labelled `label_source=speculated` with its `label_method`, as `skills/data-build.md` says.
- A method built from `events` or `custom` evidence declares `"family": "events"` (or `"custom"`) in the report's
  `methods[]`. Its rows are accepted only when the risk strategy admits that family (`hcb risk show`).
- An aggregate method declares `signal_model`, `competition`, `wins` and `past_features`
  (`hcb labels schema`): warned until the competition section is recorded, refused after.
- **A family that is not admitted** (`hcb recon score` or `hcb labels report` refuses it): never ask the member,
  never run `hcb risk propose` — that command is the risk strategy run's. Score a `--sample`, file the paths
  document with it, then do what the refusal says. At Collect data before the risk strategy was assessed, or when its
  assessment never judged this family: report the labels without those rows when other outcomes are left, then end
  the run with `hcb done` and say which family you built — the risk strategy run proposes it; the member answers its
  one question. Once the family was judged and stays out: report the labels without those rows (zero labels with a
  plan is a valid report), or `hcb blocked --reason waiting_data`.
- **A `source` blocker** ("no outcome source exists") is accepted only with an outcome paths document on file that
  says so: no realised source found, three or more paths (or `fewer_why`), each with a scored sample or marked
  unreadable. File it first.

## The document: `research/outcome_paths.json`

`hcb risk schema` prints the format and every rule. Then `hcb risk paths --file research/outcome_paths.json`: fix
every error it prints and send it again.

```json
{"searched": "The venue's seller pages, its public API and three price trackers: what each publishes per listing",
 "realised_source": {"found": false, "what": "", "why_not": "No sold-items record is published; orders are private"},
 "paths": [{"id": "rank-drops", "field": "sales rank", "source": "the product page, every 6 hours",
            "family": "events", "mechanism": "each sale moves the rank up; a drop of N places in a tick is a sale",
            "errs": "under", "errs_how": "two sales inside one tick read as one",
            "falsify": "our own settled orders: each must show as a drop",
            "sample": {"file": "research/samples/rank.parquet", "rows": 240, "median_match": 0.9, "share": 0.18},
            "unreadable": false, "verdict": "build", "why": "the only field every listing carries"}],
 "fewer_why": "",
 "reference_sets": [{"id": "ref-x", "source": "datagw", "title": "", "check": {}, "verdict": "partial",
                     "price": ""}]}
```

- `realised_source` with `"found": true` also carries `"outcomes_now": N` (outcomes of this business's own deals the
  source returns now) and `"counted": "how"`. With N above zero the paths may be empty; with 0 or no number the
  document needs its paths (three, or `fewer_why`) as with `"found": false`.
- The app scores each sample file again. Your median match (and the share, when you file one) must be within 0.05
  of its own: file the numbers `hcb recon score --sample` printed, never an estimate.
- At Discover no data exists yet: a sample is optional there and a path without one is a warning. File the document
  again at Collect data once the samples can be read.
- `reference_sets[].source`: `hub_perf` (buyers' shared trades of a market), `datagw` (HyperC's reference history)
  or `web` (a dataset you found: a candidate only). For `hub_perf` and `datagw`, `verdict` (and any number you
  put in `check`) is what `hcb risk reference check --set ID` printed, never your own estimate.

## Commands

```
hcb recon schema
hcb recon score --in F [--out F] [--sample] [--replace]
hcb risk schema
hcb risk paths --file research/outcome_paths.json
hcb risk show
hcb instrument competition
hcb risk reference search [--query Q]
hcb risk reference check --set ID [--version N]
```
