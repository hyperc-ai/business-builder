---
description: Memory (RAM) on this machine - how much there is, how to run heavy work in turn with hcb ram run, how to fit in a budget (chunks, columns, dtypes, sampling), and what to do when the app stops a command.
---
# Memory (RAM): run heavy work in turn, and make it fit

Every business on this machine shares ONE memory limit with the app itself, every robot and every browser
(`hcb ram status`: the limit, what is in use, what is free for heavy work, what runs and waits). Over the limit the
kernel throttles everything and swaps: the app, the other robots and the member's page all slow down. So the app
runs memory-heavy work **in turn**, measures it, and stops what goes over its limit.

## The rules
1. **Know before you start.** The end of your instructions says how much is free now and what your heavy
   operations used last time (peak, how long, how it ended, your note). `hcb ram status` has the live numbers.
2. **Anything that may use more than ~300 MB runs through `hcb ram run`** — pandas on big tables, building the
   P34 tables, joins, feature builds, model fits. Never two heavy commands at once, never in the background.
3. **Fit in your budget.** The command gets `HCB_RAM_MB` (what it may use now) and `HCB_RAM_CAP_MB` (it is stopped
   above it). Write it to read in chunks, and when the budget is short use smaller chunks or key ranges — a
   sample only for exploration and analysis, never to build the P34 tables (a sampled menu loses deals) —
   patterns below.
4. **Collectors stay light.** They run unattended on their schedule, in turn with everything else; one stopped
   over its limit (`--mem`, default: what one operation may use here) is **held** until you make it lighter.
5. **Stopped? Do not retry unchanged.** It will be stopped again. Make it need less, then run it again. (One
   that *gave its memory back to the shared host* is the exception: `--retry` it — below.)
6. **`/tmp` is memory, not disk.** Write scratch files to `$TMPDIR` (below), never to `/tmp` or `/dev/shm`.
7. **Your own commands share the robots' cap.** Outside `hcb ram run`, every robot's commands together may use
   only what the app leaves them (`hcb ram status`); the app keeps the rest for itself. A command over it is
   killed by the kernel at once (`Killed`, exit 137) — run it through `hcb ram run`, lighter.
8. **Search what you need, not the whole disk.** `rg` never reads a file over 64 MB here (`RIPGREP_CONFIG_PATH`):
   a huge one-line JSON would be read whole into memory. Search your business's folder and `skills/` — never all
   of `/workspace` — and read a big file in chunks; `--max-filesize 2G` only for a file you know you need.

## hcb ram run
```bash
hcb ram run --name build_tables --note "rows=5.2M cols=188 chunks=200k" -- python collectors/build_tables.py
hcb ram run --name features --expect 1.2G --min 400M -- "$HCB_PYTHON" research/features.py --out data/f.parquet
hcb ram run --name join_history --max 1.5G -- "python a.py && python b.py"    # one string: a shell command line
```
- `--name`: the same name every time you run the same work — its history (peaks) is kept under it.
- `--expect SIZE`: what it needs (default: what it used last time; never run before: it runs alone, then it is known).
- `--min SIZE`: a smaller budget now is fine, down to this — instead of waiting, it starts with `HCB_RAM_MB` < what
  it asked for; your script must then fit in it: smaller chunks or key ranges (an analysis may sample down; the
  P34 tables never — every deal of every menu stays).
- `--max SIZE`: stopped above this (default and ceiling: what one operation may use on this machine).
- Sizes need their unit (`800M`, `1.5G`; a bare number is MB) and are at least 64 MB.
- `--note "…"`: the conditions — rows, columns, sample fraction, date range. Recorded with its peak, so the next run
  (yours or another robot's) knows what that peak was for.
- It waits its turn (`hcb ram: … waits for memory (#2 in line) — …`) for at most `--max-wait` (15m), then exits
  **75** without running (the line before says so). Give the shell command a long enough timeout. Otherwise it exits
  with the command's code. Those ahead of it keep their share, but it does not wait for them to start first: as soon
  as what is free covers their needs and its own, it starts at its next try.
- When what it needs will not come free even with no other heavy work running, it waits without holding anyone up
  (the line says so) — give `--min`: it then starts with what there is as soon as at least that much is free
  (after 10 minutes the other heavy work drains for it), and `HCB_RAM_MB` is less than it asked for: smaller
  chunks (an analysis may sample down; never the P34 tables).
- On exit it prints the peak (`… finished in 4 min; memory peak 1.4 GB (RAM 1.2 GB + swap 0.2 GB)`) and, when
  the app stopped it, why and what to do.
- `--retry N` (on a shared container host): when the host asks for its memory back, run it again after the host's
  wait, up to N times (below).

## On a shared container host
When `hcb ram status` has a "Shared host: …" line, this workspace is a container on a machine shared with other
workspaces: your plan **guarantees** some memory (2 GB, 1 GB …), and what is above it is shared. Heavy work that fits
in what is left of the guarantee runs as above. For the part above it the app asks the shared host first:
- No room on the host: the command waits its turn (`… waits for memory — it waits for the shared host: …`).
  After the host's tries (a few minutes) it gives up and exits **75** with the reason. A command that fits in
  `$HCB_RAM_MB` — or in your plan's guarantee — never waits for the host.
- The host may ask for borrowed memory back while the command runs (outcome **yielded**: "gave its memory back to the
  shared host"). The command gets SIGTERM, then SIGKILL `$HCB_RAM_YIELD_GRACE_S` seconds later: save what you have.
  Without `--retry` it exits 75; with `--retry N` it runs again after the host's wait, up to N times, and
  `$HCB_RAM_ATTEMPT` says which try it is (1, 2, …).
- `hcb p34 validate` and `hcb p34 fit` are heavy too: the app builds their P34 request in turn, and on a shared host
  its build may wait for room the same way. Then `hcb` says so (`hcb: P34 /validate waits for memory on the shared
  host (not a P34 outage; nothing was sent) — …; next try in 30 s`) and asks again by itself for up to 15 minutes
  (never past the menu's expiry) — give the shell command that long a timeout. Still no room: it exits **75**. That
  is a TEMPORARY wait for memory: nothing was sent to P34, P34 is not down and your tables are not the cause. Run it
  again in a few minutes (it waits by itself again); should the menu expire first, the app says so and the next menu
  is assembled afresh. Never block the menu or the business over it (`hcb blocked`, `hcb menu fail`), never write
  that P34 is unavailable, never trim the tables for it.
- So make long commands **resumable** and give them `--retry 3`: write the output as you go, one part at a time, and
  on `HCB_RAM_ATTEMPT` > 1 skip the parts that are done.
```bash
hcb ram run --name build_tables --retry 3 -- python collectors/build_tables.py
```
```python
import os, pathlib, signal, sys
done = pathlib.Path("data/build_tables.done")
done.touch()
finished = set(done.read_text().split()) if int(os.environ.get("HCB_RAM_ATTEMPT", "1")) > 1 else set()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))        # stop at once: what is written stays written
for part in parts:                                              # e.g. one key range or one month each
    if part in finished:
        continue
    build(part)                                                 # writes its own output file
    with done.open("a") as f:
        f.write(part + "\n")
```
- A collector or monitor that gave its memory back runs again within seconds (not a failure, never held); one the
  host refused all its tries skips that run and runs again on its schedule (the member is told, once a day).
- The P34 request never gives its memory back.

## Fitting in HCB_RAM_MB
```python
import os, pyarrow.parquet as pq, pyarrow as pa
budget_mb = int(os.environ.get("HCB_RAM_MB") or 1000)
pf = pq.ParquetFile("data/menus.parquet")
writer = None
for batch in pf.iter_batches(batch_size=200_000, columns=["key", "T", "qty", "price", "profit"]):  # only what you use
    df = batch.to_pandas()
    df["price"] = df["price"].astype("float32")                     # compact dtypes: float32, int32, category
    out = df.groupby(["key", "T"], as_index=False).agg(price=("price", "mean"))   # reduce each chunk
    t = pa.Table.from_pandas(out, preserve_index=False)
    writer = writer or pq.ParquetWriter("data/menus_daily.parquet", t.schema)
    writer.write_table(t)                                           # write as you go: nothing whole in memory
if writer:
    writer.close()
```
- CSV: `pd.read_csv(path, usecols=[...], dtype={...}, chunksize=200_000)`; never `read_csv` a multi-GB file whole.
- Sample down deterministically when the budget is short — for exploration and analysis only, never to build the
  P34 tables (a sampled menu loses deals: `skills/applicability.md` items 3, 5, 6 and 7) — by key, so a key keeps
  all its rows:
  `frac = min(1.0, budget_mb / last_peak_mb)`; keep rows where `hash(key) % 1000 < frac * 1000`
  (`pd.util.hash_pandas_object(df["key"], index=False) % 1000`). Say the fraction in `--note`.
- Never build a whole cross product (every key × every quantity × every day) in memory: build it per key range or
  per day and append to the output.
- Out-of-core SQL: `pip install duckdb` in the venv, then `duckdb.connect()` with
  `SET memory_limit='{budget_mb}MB'` — it spills to disk instead of growing.
- Free memory between steps: `del df; import gc; gc.collect()`; better, run each big step as its own
  `hcb ram run` command — the memory goes back when the process ends.

## Collectors
- A collector fetches and appends; it does not rebuild the whole history every run. A heavy rebuild belongs in its
  own, less frequent collector — or in your run, through `hcb ram run`, when the menu is assembled.
- A collector's command needs no `hcb ram run` inside it: the app already runs it in turn (a `hcb ram run` inside a
  collector, or inside another `hcb ram run`, draws on that one's memory and starts at once).
- `hcb collector add --name N --cmd "…" --every 60m --mem 800M`: stopped above 800 MB. Measure first —
  `hcb collector run N` runs it now, in turn, and reports its memory peak — then give `--mem` that peak + 30%; never
  less than it used, or it is stopped again. Registering it again (after you made it lighter) ends a hold.
- A collector that needs more than there is even with nothing else running waits 10 minutes, then runs alone with
  what there is — and is still stopped at its `--mem`. Make it lighter instead of relying on that.
- `hcb collector list` shows each collector's memory: its peak, "too short to measure", "waiting for memory", or
  "held — too much memory"; the detail says its last run, then its last measured peak and when. A peak counts
  from the app's own measurements (a short run is measured from 20 ms after it starts, with each process's own
  high-water mark); one recorded earlier for a run of a few seconds was the app's own peak, not your collector's
  — it shows as not measured yet (its next run reserves 160 MB and is measured). A run that ends before the
  first measurement sees its command is "too short to measure" — no figure, not 0; it reserves 64 MB next time.

## Scratch files: `$TMPDIR`, never `/tmp`
On this machine `/tmp` (and `/dev/shm`) is a **tmpfs — memory**: every file there takes RAM, or swap once the
system moves it out, from every business, for as long as it exists — the robot that wrote it may have finished
long ago. (Large downloads left there fill the swap and stall every collector of
the machine.)
- Your runs, your `hcb ram run` commands, your collectors and monitors get **`$TMPDIR`** (also `$TMP`, `$TEMP`):
  your business's own scratch folder, on disk. Python's `tempfile`, `mktemp`, pip, curl to a temp file and most
  tools use it by themselves. Name it explicitly when a tool does not: `curl -o "$TMPDIR/dump.zip" …`,
  `unzip -d "$TMPDIR/archive" …`, `tempfile.mkdtemp(dir=os.environ["TMPDIR"])`.
- Files there not changed for 2 days are deleted by the app; anything you keep goes in the business folder
  (`data/`, `research/`).
- Never pass a `/tmp/...` path to a download, an unpack or a dump. Delete what you wrote to `/tmp` before (the app
  never deletes files under `/tmp`; the state review tells the member how much is there).
- `hcb ram status` says how much of the machine's memory such files hold now.

## When the app stops something
- **over its limit**: it used more than its `--max` / `--mem` (or what one operation may use here). Make it lighter.
  Stopped by the kernel right at its own `--mem` / `--max`, it is held too: every run gets that same limit, so make
  it lighter — or measure it (`hcb collector run NAME` with a higher `--mem`) and register it again with room.
- **the machine ran out of memory**: the service went over its limit and this was furthest over what it reserved;
  its next run waits for what it used. Make it lighter, or declare what it needs (`--expect`).
- **a command outside `hcb ram run`** (300 MB or more) when the service ran short of memory: run it again through
  `hcb ram run`. You are told about such a command while it runs, at your next `hcb` call.
- **gave its memory back to the shared host**: the host needed what it lent above your plan's guarantee — not your
  command's fault. `--retry N` runs it again (make it resumable), or make it fit in the guarantee. A command run
  outside `hcb ram run` may also be stopped when the host needs memory back.
- Your next `hcb` reply carries `ram_notice` (printed as "Memory (RAM): …" on stderr) with what happened; read it.

## Bounded history rebuilds

For a grouped history, budget for the last stage too. A loop that collects every frame in a list and
concatenates them at the end still holds the whole history. Keep the active menu together, including every
quantity and all members of each line. Write completed menus to disk, keep small aggregates for cross-menu
work, and read only the needed columns. Avoid a second full history read for member checks.

Use the installed grouping kit. For two Parquet files with complete menus in matching contiguous order,
this reads through row-group boundaries and records all menus. Write the history table first.

```python
from pathlib import Path
import sys
sys.path.insert(0, "tools")
import hcb_grouping as G

root = Path.cwd()
cfg = G.load(root)
pairs = G.menu_batches(root / "data/menus.parquet", members_path, batch_size=65_536)
entry = G.record_menus(pairs, cfg, folder=root)
```

If each menu already has two files, feed a lazy iterator of (finished options, collapse members) pairs to
`G.record_menus` directly. Use `G.iter_menus(path, columns=[...])` for other scans, including the menu
column. Every menu must fit by itself. If it cannot, partition upstream work by entire lines and spill
intermediates to `$TMPDIR`. Preserve the rule, complete rows, time basis, all validation and exact global
statistics. For custom aggregation pass the build script. Record current_menu and then sales as usual.
Keep a recoverable last complete build. Check the entire result, including grouping and sales, before
reporting it usable. Never hand-write the manifest or patch the shared kit.

After a memory kill, measure where memory rises. Check your current script and its dependencies, especially
the final write, joins and grouping. Rewrite the expensive stage. Use a full-sized input with the same
memory budget. Report counts, elapsed time, peak, and validation. A killed peak is a lower bound. A short
sample or a higher grant alone cannot verify a repair. On an assigned data or labels monitor repair use
`hcb monitor verify NAME` after the rewrite. It exercises the registered script with the scheduler and
measures the actual run. Other monitors must prove success on their normal schedule. If running is unsafe
or blocked, explain why and leave the repair open.
