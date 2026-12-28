---
description: Merge a market's new version (kit; data pack as namespaced extra history, your rows win) or another business's kit.
---
# Merging a market's data pack and new versions

A community market can come with a **data pack**: its publisher's sanitized history (`menus`, `sales`, `catalog`
as parquet, plus `manifest.json`, `LABELS.md`, `DATA_DICTIONARY.md`). The app downloads it, checks it and unpacks
it into `data/packs/<market>/v<N>/` — you never download, unzip or edit a pack. `data/packs/<market>/current.json`
(`{"version": N, "dir": "vN"}`) names the pack your tables are built with; the app writes it. When the publisher
releases a new version, the member is asked whether to merge it; a merge is a side robot (you, in a merge run) with
the facts listed in its instructions.

The pack is an EXTRA history source — like another collector's archive. It never replaces your own data, and the
app never writes your P34 tables: your table-building script does (`skills/p34-contract.md`).

## Including a pack in your tables
In `collectors/build_tables.py` (or the script that builds `data/menus.*`, `data/sales.*`, `data/catalog.*`):
1. **Find the pack**: read `data/packs/<market>/current.json`, unless the environment variable `PACK_DIR` names a
   folder (a merge run rebuilds with the new version that way). No pack folder → build as before: the script must
   work without one (a clone made without its data has none until the app downloads it again).
2. **What is in it** — `manifest.json`, written by the publisher's app: each table is a folder of parquet parts,
   `menus/part-00000.parquet`, `menus/part-00001.parquet`, … — `tables.<table>.files` lists them in order (a pack
   may instead hold one `<table>.parquet`); read EVERY part. `tables.<table>` also has `rows`, `columns` and
   `dropped_columns` (what the publisher's app left out, and why: P34's past choices `historically_chosen`, links, a
   column a secret scan flagged); `features` names the menus' numeric feature columns, `label_classes` counts the
   menus' `label_source` classes. Its `market_id` / `version` are the publisher's guess at build time (null for a
   first version): use the market and N your instructions name. `.pack.json` in the same folder is the app's: the
   download's sha256, bytes, and each table's files, bytes and rows. Read it like any big table: by row group or in
   chunks (`pyarrow.dataset` over the table's folder), only the columns you need, through
   `hcb ram run --name build_tables -- …` (`skills/ram.md`).
3. **Re-base T.** The manifest's `t` says the T unit (`t.unit`: the publisher's own words for one T step, e.g. "1
   day"; null when its business never said — then its `DATA_DICTIONARY.md` may) and the moment its `T = 0` stood for
   (`t.zero_at`, an ISO time in UTC: when the publisher's tables were built; `t.note` explains). Shift every pack
   row's `T` so it counts from YOUR `T = 0` in YOUR unit: `T_yours = T_pack − (now − zero_at) / unit`, rounded to
   whole units. A pack row whose re-based `T` is not below 0 is dropped (history is always `T < 0`). A unit that
   cannot be converted (the pack's "sessions" against your "days"), no unit at all, or no `zero_at` → keep the pack
   out and say why in your summary.
4. **Namespace the keys and the menu ids** so a pack row can never collide with one of yours:
   - `key` → `pk<N>-<pack key>` (N = the pack's version) — in `menus`, `sales` and `catalog` alike, so a pack deal
     and its sales stay joined; the prefix `pk<digits>-` is the packs' alone — none of your own keys starts with it;
   - `menu` → an id range yours never reaches, e.g. `sign(menu) × (1_000_000_000 × N + |pack menu|)`, kept apart
     from your own menus. A pack key in several of the pack's menus stays one key (P34 reads each (key, T) as a line
     item of its own); two of its menus re-based onto one T offer it as one order — a key chosen in both is refused
     (422): keep the newer of the two.
   Write the mapping (prefix, offset) in `research/PACK_MERGE.md`.
5. **EVERY pack row carries its origin** — a data pack this business publishes later leaves out exactly the rows
   marked so (another member's data is never re-published, nor sold):
   - `menus`: `label_method` = `pack:<market>@v<N>:<method>` on every pack row — the publisher's method id, or
     `unlabelled` for a row without an outcome (`pack:<market>@v<N>:unlabelled`, its `label_source` blank);
   - `sales`: `sale_method` = `pack:<market>@v<N>:<the pack's sale_method, or sale>` on every pack row
     (`sale_source` stays the publisher's);
   - `catalog`: a column `catalog_source` = `pack:<market>@v<N>` on every pack row (blank on yours).
   `label_source` stays the publisher's class (observed, calculated, speculated); the app's labels report accepts the
   `pack:` form. A pack row is never `ours` — `ours` is YOUR settled trades only (the publisher's were removed from
   the pack). Unknown outcomes stay blank, never 0. In `research/LABELS.md`, one section per pack method
   (`## pack:<market>@v<N>:<method>`; none for `unlabelled`), from the pack's own `LABELS.md`: class, how, evidence
   — and say that it is the publisher's method, not yours. No counts there: its rows go in the labels report
   (`methods[].rows`, `counts`). Then `hcb labels report`.
6. **Your own rows win.** The same real deal in both (the same underlying item and moment — compare the pack key
   before its prefix, the item ids the data dictionary names, T after re-basing): keep YOUR row; drop the pack's
   (or only its label when yours has none and the pack's is observed — say which in `PACK_MERGE.md`). Your
   `observed` and `ours` rows always win over a pack's label.
7. **Features**: the pack's feature columns must be the same features as yours, computed the same way, or left
   out — never a column that exists only for pack rows (P34 would learn "pack or not"). A feature yours has and the
   pack lacks: compute it from the pack's columns when it is knowable at decision time, else blank for pack rows.
   `historically_chosen` stays blank on every pack row (a pack never has it: those were the publisher's choices).
   The T = 0 menu (`data/current_menu.*`) is ALWAYS yours alone — a pack never adds to it.
8. Rebuild, then `hcb p34 validate`, then `hcb data version --note "merged pack v<N> of <market>"`.

## Merging a new version's kit
The merge run's instructions list the new kit, staged by the app in `market_update/v<N>/kit/`:
- **replaced by the app** — files nobody here edited: the app writes them when you end with `hcb done`; read the
  staged copy to know what changed, do nothing else.
- **new** — written by the app when you end done.
- **edited here** — the business (you or the member) changed its copy: merge the staged file into
  `skills/market/<file>` by hand — keep this business's own changes, take the publisher's fixes and additions. A
  conflict you cannot settle → keep yours and say so in the summary.
- **no longer in the kit** — left in place; remove only what is clearly dead (a collector the new kit replaced).
- A changed collector in the kit is the publisher's: adapt YOUR collectors from it — never point a registered
  collector at a file in `skills/market/` or `market_update/`.

## Merging from another business
The member can merge ANOTHER business of this app into this one (its Settings tab) — the way to bring a newer version
of the market in (they deploy the new version from its page in the HyperC Market Store as a new business, then merge
it into this one), or to take what a sibling business learnt. Your instructions name the other business; the app
staged:
- **their kit** — that business's `skills/market/` files, in `market_update/from-<its id>/kit/`. Read them; never edit
  them, and never read or write the other business's own folder.
- **the base** (when the two share an origin: the same market at known versions) — the kit of the version both come
  from, in `market_update/from-<its id>/base/`. It makes the merge three-way: base → theirs is what the other business
  (or the newer version) changed; base → yours is this business's own work. Take theirs, keep yours; on a real
  conflict keep yours and say so in the summary. Without a base, compare the two copies and keep this business's own
  choices (its fees, its parameters, its collectors' targets) unless theirs is plainly a fix.
- The lists are the same as for a new version: files the app writes when you end done (nobody here edited them), new
  files, and the ones DIFFERENT HERE you merge by hand into `skills/market/<file>`. A file theirs did not change from
  the base is left alone.
- **No data moves**: each business keeps its own tables (skip the data-pack steps). If their collectors gather
  something this business lacks, adapt YOUR collectors from theirs (never point a registered collector at a staged
  file) and say which in the summary.
- Their `business_description.md` (the P34 starting text) differs from yours → the same as below: propose a merged
  description, never edit `business_description.md`.
When it ends done and the other business runs a NEWER version of the same market, the app records that version as
this business's (its next new-version question starts from there).

## The P34 starting text
When the version's `business_description.md` (the P34 starting text) changed: compare it with the version you were
claimed on (the staged `kit/` copy vs `skills/market/business_description.md`) and carry what changed — a new rule,
a corrected fee, a new parameter — into THIS business's description, keeping its own decisions and parameters.
Write the result to `research/description_merge.md` and `hcb description propose --file
research/description_merge.md --why "merged v<N> of <market>: …"`. Never edit `business_description.md` directly
(the member applies the proposal; P34 then gets it — `skills/p34-contract.md`).

## What a merge run never does
`hcb ask` (no answer reaches a merge job), publish a market, send the description to P34, drive the browser
(`hcb browser`: the member's logins and the pay robot's payments are there), change a menu, a portfolio, the
schedule, the line item or the instrument (`hcb instrument set` is refused: a new version or the other business
on another route — compare it with `research/INSTRUMENT.md` — is said in the summary; the member decides), spend (`hcb p34 fit`, `hcb subtask spawn`, a trade — the app refuses them: the main
robot fits the merged tables after the merge), edit `data/packs/` or the staged kit. It ends with ONE `hcb done --summary "…"` (the rows
the pack added to each table, the files you merged, what changed for P34) — the app then records the new version as
installed — or `hcb blocked --reason cant --explain "…"` when the merge is wrong or unsafe; the member is asked
again later.
