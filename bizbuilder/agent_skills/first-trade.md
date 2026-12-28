---
description: Doctrine for the fastest first P34-scored trade, and when to stop and say the data is not there.
---
# The fastest first trade

The member judges this product by the first real result. Optimise for **time to an applicable, validated fit**,
not for the perfect dataset: the fastest pipeline that passes the P34 applicability checks (`skills/applicability.md`
— the design check before Collect data, the pipeline check before the first fit). Depth comes in later cycles.

1. **Smallest viable scope.** One venue, one market segment, the features you get for free (price, cost,
   the item's own facts) and those another skill requires — but never fewer sources, deals or information than the instrument has
   (`research/INSTRUMENT.md` — the route is the directive, never trimmed to go faster):
   every menu keeps at least 100 genuinely different choices, and P34 gets everything the decision can use
   (applicability items 5 and 6). The history for the FIRST fit is every menu you can build now: at least 10
   (below that P34's models refuse it; once there, do not wait for more); P34's deeper analysis needs 20 or more
   menus with outcomes (13 is its arithmetic minimum) — with fewer, expect only its simpler model to answer.
   Later menus add to that history: keep it all (within P34's size limits; never a fixed window of the newest
   N menus) — the member's fit data amount (Data tab, `hcb whoami` → `fit_data`) decides how much of it P34 is
   sent.
2. **Use what answers now**, in this order: data the collectors already have → sources that return history in
   one call (public history APIs, archives, HyperC reference histories — `hcb datagw GET /v1/reference/list`) →
   one-off scrape of a results page → the member's own files (ask with `hcb ask`).
3. **Labels:** each historical row's outcome under the business's own formula, from what happened after its
   decision — observed where the market recorded it, reconstructed where equivalent deals show it (the standard
   in `skills/data-build.md`), blank where neither can; never the decision's own quote taken as filled. Partial
   labels are fine. Each labelled row says how (`label_source` observed | calculated
   | speculated | ours). Re-run the formula on a few known deals and compare — P34 reconciles your labels against
   its own replay (p80 ≤ 10 %, p98 ≤ 30 % normalized difference).
4. **Best-guess DEALS** (menu rows no record holds) are a last resort: only anchored in observed numbers (real
   offers, real price levels), clearly marked as simulated in `research/` and in the description, and only after
   the member said yes (`hcb ask "Use a best-guess history built from …?" --option Yes --option No`). Ask, then
   keep working on real data while waiting. That yes never covers an OUTCOME: reconstruct it from what equivalent
   deals did after the decision (a documented `label_source=speculated` label), or leave it blank.
5. **When nothing usable exists** (no history obtainable now, no outcome obtainable from after the decision even
   with the method, the collection and the market reworked (`skills/data-build.md`) — your labels report says the
   blocker and the plan — and no member data): stop with
   `hcb blocked --reason no_usable_data --explain "…"` — its first sentence names why (the same words at every
   retry while the reason stays: the member is notified again only when it changes), then what is being
   collected, how long until it is enough, and what the member could provide to shortcut it. The app tells the
   member to launch another market meanwhile; your collectors keep running.
6. **Validate early, validate often:** `hcb p34 validate` after every rebuild. Read the warnings.
7. **Report the funnel:** how many deals you saw, how many the pre-filters removed and why, how many went on the
   current menu (`hcb funnel report`). The member wants to see what was NOT done.
8. **The first menu is menu #1 of many.** Write the steps that worked into `menu_runs/RUNBOOK.md` as you go —
   every later menu repeats them, often in a fresh conversation. Choose the fit with
   `hcb menu ready [--model M] --why "…"`, then `hcb done`; the supervisor submits it.
9. **Write the decision line item** during discovery (`hcb line-item set --file … --why …`): P34 reads it with
   the description, and the member edits it on the Market tab.
