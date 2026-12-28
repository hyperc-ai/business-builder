---
description: How to find and build more aligned features when P34 needs a stronger signal.
---
# More features, aligned

P34 selects nothing when the history is thin or the features cannot separate winners from losers. Grow both.

## Who builds what
- **You build what needs data P34 never sees**: outside sources joined to each line as of its date, the item's own
  facts (size, set, condition, texts), figures of the outside market, and the estimated past sales of route 4.
  Sales and prices in none of your tables never reach P34: the item's past figures from your raw records of those are
  yours to build; never shorten the tape for this. When the key does not name the item, also send its code as a number.
- **P34 builds what follows from the tables you send** (the menus and the sales tape). Do not add new lags, averages or
  indicators of columns already in the tables, and keep those P34 has.
- **P34 makes its own predictions**, such as the chance of a sale and the sale price. Never write a forecast into a table
  P34 gets: a model that saw the whole history has seen the outcomes. (The text kit's scores never saw one.)
- No model training and no GPU work in the workspace: send the columns and wait for P34's answer.

## Propose several routes first (write them in research/features.md)
1. **Unrelated sources connected by TIME** — market-wide indices, seasonality (week of year, holidays),
   weather, macro series, competitor activity, platform-wide volume — joined on T. Same value for every key
   in a menu, different across menus.
2. **CATEGORY figures of the OUTSIDE market** — per category/family over PAST periods only: velocity, sell-through,
   price dispersion, downside-event rate, number of competing offers, from sources P34 is not sent.
3. **More data joined to the KEY** — item attributes (brand, size, condition, age), reviews/ratings, supplier
   reliability, the item's price and sales history on a market outside your tables or from before them.
4. **The item's estimated past sales** — REQUIRED wherever outcomes are reconstructed from a signal: the market's
   units over trailing windows before the decision, the same shifted back, our units under the instrument's
   competition mode, the competitors over the window (`skills/competition.md`, "The estimated past sales"). Several
   windows and detection ends, each its own column.
5. **TEXTS about the key or its market** — news, posts, reviews, filings, public notices, each with the time it
   became public. The text kit turns them into a few numeric columns per (key, decision time): how many texts, and
   an axis's mean score, over past windows. It tests them on the history before you keep any: `hcb text kit`,
   `skills/text-features.md`. When the source already gives a number (a tone score, an article count), use the number.

## Write a note for every column you make
In `research/column_definitions.json`, in the same run. P34 gets the notes with the table:
```json
{"reviews_90d": {"function": "collectors/build_tables.py:reviews_before", "known": "at_decision",
  "meaning": "reviews the item got in the 90 days before T", "source": "marketplace item page", "family": "reviews"}}
```
- `known`: `at_decision` (the value existed, as written, at the line's date T), `fixed` (it never changes: size, set,
  year), `later` (known only after the date: never a feature) or `unsure`. Check it: a page fetched today shows today's
  value, not the one of a past date.
- `family`: one short name for columns that belong together; they are judged together.
- No key, password or person's name in it. `hcb p34 validate` names new columns without a note. The Data dictionary of
  `business_description.md` still lists every column.

## Test before you add
1. Build the new columns (at most 40) for PAST lines only, into a file of their own: `key`, `menu`, `qty` too when a
   value differs by quantity, and the columns. Write their notes first: the test reads them. A menu keeps the id it had
   in your last fit: never number the menus anew.
2. `hcb p34 columns test research/new_columns.parquet [--columns a,b]`: P34 ranks the lines of past menus with and
   without them. Free, and your history stays as it is. It waits up to 10 minutes: give the shell that timeout. The same
   command again goes on waiting.
3. Add what helps. `hcb p34 columns` shows the last test, and what P34's last build says of the columns it has: which
   help, and which it left out and why.

- "helps": add it. "hurts": do not add it. For a column P34 already has it is a hint to look at how it is built, never by
  itself a reason to remove it; one that `skills/competition.md` requires always stays.
- "not proven": keep what P34 already has; add a new one only when you can argue for it from the data.
- "too little history": decide as you would without the test, and do not test again before there are more settled menus.
- "left out": P34 does not use it. Leave it, unless the reason names a fault.
- "so strong that it may contain the outcome": check when its value was known before you use it.
- Tested, no effect, nothing added: a good result.
- No answer (busy, not offered, no finished build) is no reason to add nothing: go on without the test.

## Rules
- Numeric columns only (encode categories as codes or target-free frequencies).
- Present for history AND T=0 rows, computed the same way: ONE function with a decision time builds the column for
  every historical menu and for today's menu. The same holds for `unit_price` and `unit_cost` (p34-contract).
  A quantity that cannot be had for past decision times (a past live ask, when the history comes from completed
  sales) is not a column. Present on the SETTLED history P34 learns from, not only on menus still selling: a column
  null there and filled today teaches P34 nothing (`column_unlearned`).
- Knowable at decision time: no outcome of the row itself, no future values. Lags only look back. A text counts
  from the time it became public, never the time you fetched it.
- Prefer several "grounded" versions of an ambiguous signal (reviews over 1, 4, 12 periods) to one guess.
- A past-sales feature sums only periods before the decision (`[T − shift − window, T − shift)`), each period by
  the share of it inside the window; no reading in the window → blank, never 0. The app recomputes a sample of them
  from research/competition.parquet.
- After rebuilding: `hcb p34 validate`, and report the new feature count + time frame in `hcb status data`.
