---
description: Business data storage - what counts against the plan's data limit, what the app clears by itself near it, what you may delete (hcb cleanup delete) and what must stay, how to keep data small and how to write files safely in the business folder.
---
# Business data storage: keep it small, clean what is yours

On some plans the account's **business data** has a limit: every business folder of this workspace together —
collected raw data (`data/raw/`), the P34 tables, fit requests (`fits/`), menu folders, scripts, research. It does
not count the app itself, its logs, browser profiles, or your scratch folder `$TMPDIR`. The end of your instructions
("Data storage and plan allowances now") and `hcb whoami` → `plan.data_storage` say the limit, what is used, and
how much THIS business holds. `hcb data storage` lists this business's biggest folders and the rules below.

Beside it the whole workspace has its disk: `hcb whoami` → `disk` says what is free, where the warning starts and
where every robot stops (`stop_below_bytes`). In a workspace container that is the workspace's own storage, its
plan's figure as the host measures it — `df` there shows the shared host's volume, which is not yours: never decide
from it.

## What happens near the limit
- **At 80 %** the app clears LEFTOVERS by itself (no click needed) and may start a short clean-up robot for the
  businesses that hold most of the data.
- **At 100 %** data collection stops for every business (your collectors are not run; `hcb collector run` is
  refused), and new businesses and data packs wait. You keep running — so you can clean up. Collection starts
  again by itself under 95 %.
- The workspace also enforces the limit itself, a little above it: a write past that fails with "Disk quota
  exceeded". Collection stops before that, so collectors are not cut off half-way through a file.

## What the app deletes by itself (leftovers)
- **Scratch**: entries of the folder's own `tmp/`, `temp/` and `scratch/`, of every `.cache/` and `__pycache__/`,
  and files ending `.tmp` or `.part` — untouched for a day.
- **Backups**: files ending `.bak` or `.old` — untouched for a day.
- **CSV copies of Parquet tables**: `X.csv` / `X.csv.gz` beside a newer, readable `X.parquet` holding the same rows
  and columns (in `data/raw/` only when both are older than 7 days). A same-named Parquet you derived (a resample, a
  subset, the latest snapshot) is no copy: the CSV stays. Never a P34 table.
- **Old fit folders**: `fits/<session>/` of fits that ended over 14 days ago, beyond the newest 10, never the fit
  of a placed portfolio. The app's record of each fit stays.
- **Old menu folders**: beyond the newest 10, `menu_runs/<n>-<id>/` keep only `MENU.md` and `NOTES.md`.
- **The business's own `.trash/`**: entries untouched for a day.

## What must stay (refused to everyone, the app included)
`trades/` and `ledger/` (money records), the P34 tables (`data/menus`, `data/sales`, `data/current_menu`,
`data/catalog`), `data/raw/` (its newest file in each folder and everything younger than 7 days — raw data is the
member's decision), `data/packs/`, `memory/`, `skills/`, `collectors/`, `monitors/`, `publish/`, the `.md` and
`.json` records at the folder's top, `research/*.md` and `research/*.json`, `menu_runs/*.md`.

## What you may delete: `hcb cleanup delete`
```bash
hcb data storage                                         # what this business holds, the rules
hcb cleanup delete research/tmp_join.parquet data/derived/old_features --why "intermediate files of the feature build, rebuilt by research/features.py"
```
- Only while business data is near its limit (a clean-up robot's run too), only inside this business's folder,
  relative paths, at most 200 at once, `--why` required. Each path is refused on its own (protected, a link,
  changed in the last day, raw data); the rest are deleted and recorded.
- Never delete with the shell (`rm`): the record is how the member sees what went.
- Delete what you can REBUILD: intermediate and derived files, duplicates, superseded exports. Read your
  collectors' and scripts' code first — a file a collector reads again (its state, its resume point) must stay.
- Anything bigger — compacting raw archives, archiving or deleting a market — is the member's: say it in your
  `hcb done` summary.

## Keep data small from the start
- **Parquet, not CSV** for tables (zstd compression, row groups of ~1M rows); never keep a CSV copy beside it.
- **Append partitions** (one file per day or range) instead of rewriting one growing file.
- **Delete your scratch** when a step is done; big temporary files go to `$TMPDIR` (outside the business data).
- **One copy of each table.** No `*_backup`, `*_v2`, `*_old` copies left behind.

## Writing files in the business folder
Write a file's temporary version **in the same folder** as the file, then replace it there:
```python
tmp = path.with_name(f".{path.name}.tmp")
df.to_parquet(tmp, compression="zstd")
os.replace(tmp, path)          # atomic: a reader never sees half a file
```
Where the plan limits business data, the business folder is a storage area of its own: `os.replace` / `os.rename`
from `$TMPDIR` (or `/tmp`) into it fails with `Invalid cross-device link` (EXDEV). Copy instead (`shutil.copy2`,
`mv` copies by itself), or — better — write the temporary file in the same folder.
