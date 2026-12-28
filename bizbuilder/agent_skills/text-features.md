---
description: Text features — news, posts or reviews as a few numeric columns for P34 (the text kit), no future leaking in.
---
# Text features (the text kit)

Texts often move a market before its numbers do: news of a set's retirement, a token's rug, a fee change, a wave of
posts. The text kit turns texts into a few numeric columns per (key, decision time), the same way for the history and
today's menu, and tests whether they separate winners from losers before you keep any. When the source already gives a
number (a tone score, a count of articles, page views), use the number: it needs no embedding.

## The kit
`hcb text kit` writes `text/hcb_text.py` into the business folder (leave it as it is: the app keeps it current). Run
every command under `hcb ram run` — it reads whole tables — e.g.

```
hcb ram run --name text_embed -- python text/hcb_text.py embed --store news --in data/text/news.parquet --text text
```

`python text/hcb_text.py --help` lists the commands; each prints JSON.

## Steps
1. **Collect texts with their publication time** — and the key a text is about, when it is about one — into a table
   of your own, e.g. `data/text/news.parquet` with `text`, `published` (ISO time or epoch), `key`. The time is when the
   text became public: never when you fetched it in a backfill, never a later edit's. A text about several keys: one
   row per key.
2. **Embed**: `embed --store news --in data/text/news.parquet --text text`. Only the texts the store lacks are paid;
   `--max-texts N` / `--max-seconds S` bound a run, which then says `done: false` — run it again, it resumes. A store
   is pinned to its model, width and provider (qwen/qwen3-embedding-0.6b, 64 wide, by default): one store per kind of
   text.
3. **An axis** (optional): `axis --store news --name updown --builtin updown` (prices and demand rising vs falling), or
   your own: `--pairs research/<axis>_pairs.jsonl`, lines `{"pos": "…", "neg": "…"}`, at least 8 pairs, each differing
   in that one way only. Keep an axis only when its `paired` count is (nearly) all of them.
4. **Features**: `features --store news --texts data/text/news.parquet --text text --time published [--key key]
   --rows <rows> --row-time <absolute time> [--row-key key] [--carry menu] --out data/text/news_features.parquet`.
   - `--rows` lists the rows to compute: the history AND today's menu, in one run (one transform for both).
   - `--row-time` is the moment each menu was decided, as an absolute time. `T` of `data/menus.*` is relative and
     cannot be it: take the date from your own build, and for today's menu the time you assemble it.
   - The windows (`--windows 1,7,30` days) end `--lag-hours` (default 1) before that time: set the lag to how late the
     source publishes, or you collect it.
   - Per window: `…_n_7d` (how many texts), each axis's mean score (`…_updown_7d`: + up, − down, 0 between), and the
     means of the first `--dims-k` (8) dimensions; no text in a window: the count 0 and the means empty (`--fill zero`
     writes 0). Without `--key`, every text counts for every row: market-wide columns.
5. **Join and test**: join the features, on the `--carry`, key and time columns, to the past lines (`key`, `menu`, `T`,
   `profit`) in a file of its own, never in `data/` yet, then `test --table research/text_columns.parquet --label profit
   --time T --prefix tx_`. Keep the columns that hold on the later part of the history as on the earlier one; never one
   that flips. Then ask P34 about those: `hcb p34 columns test research/text_columns.parquet --columns a,b`
   (`skills/features.md`; not available: go on without it).
6. **Keep few**: every column makes P34 compile the history anew. Add the kept ones to your build of `data/menus.*` and
   today's menu, write a note for each in `research/column_definitions.json` and list it in the Data dictionary of
   `business_description.md` (the `.json` written beside the features file says what each column is), then
   `hcb p34 validate`.

## Rules
- No future: a text counts for a row only when it was published at least the lag before the row's time. A date
  without a time is its day's start (UTC). A backfill keeps each text's own publication time.
- Engagement counts fetched today (likes, views, scores) are today's: never a feature of an older row.
- Today's menu and the history come from one `features` run on one store; never computed apart.
- A store answered by another provider's model is refused, never mixed. `drift --store <name>` on an old store: when
  the provider's model changed, start a new store and embed everything again.
- A grouping store (`text/stores/grouping`: an embedding rule's vectors, `skills/instrument.md` "Line items") is its
  own store, never shared with a features store of another width: the grouping kit's `G.embed` fills it.
- Money: about $0.01 per million tokens at the provider (a tweet ~30 tokens, a news lede ~300), billed in credits under
  the member's caps. A refusal (Robots off, a cap: exit 4) or a stop (exit 75) keeps what was embedded. A store takes
  ~136 bytes a text on disk at 64 dimensions, and `features` holds it in memory.
