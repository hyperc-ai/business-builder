---
description: When P34 finishes its analysis and selects nothing — or its deeper analysis has too little history to look: find why from P34's own evidence (never from the labels' average), choose ONE direction, report it — the app asks the member.
---
# When P34 finds no profitable trade

Read each attempt and its model feedback. A skipped menu has no P34 verdict. A refusal, time or budget cut,
or unavailable step leaves that step unscored. Report that distinction and any earlier selections. Only a
completed empty result supports discussing why P34 selected nothing for that menu. You investigate and report — the app asks the
member and starts what they choose. In this run never change the tables, the description, the menu or the business,
and never ask the member yourself.

## The average deal losing is why P34 is asked — never your finding
P34 exists to pick the few deals that pay out of a menu whose average deal loses. A share of gains (1% is P34's
normal case), a median, an aggregate or "the spread is structurally negative" says what the AVERAGE deal does — it
is never a reason for `pause` or `variant`, and never your finding. Reason from what P34 itself said:
- **Which steps scored the menus** — and which did not look at them: a deeper step that refused the history as too
  small (or was held, or could not be served by its kept context for that) gave no verdict that nothing pays. The
  evidence marks such fits ("did not look at this menu").
- **The confidence sweep** — what the portfolio would have been at other selectivities. Picks at a lower selectivity
  are P34's own evidence that a fit there selects: that is `selectivity`, before anything else.
- **The history against what P34 needs** — menus with outcomes, deals with an outcome a menu, whether the outcomes
  change with the order size — and what arrives when (the evidence projects it).
Count the gains as a NUMBER of deals (hundreds of winners in tens of thousands of rows is a history P34 can work
with); say what share they are only as a description.

## The evidence
`research/INVESTIGATION.md` and `research/OUTCOME_AUDIT.md` (the app's — the audit counts outcomes by deal: per
method sold / written off / winners, where they change kind, its findings) and the folder:
1. **P34's own words** on the empty fits: how each analysis ended, each model's and each step's verdict on the
   history — refused (a predictor's hit rate, realized vs predicted, how many historical trades lose money, "no
   scored trades", too little to learn from, quantity not identified) or abstained (e.g. quantity outcomes the
   history does not identify) — and the models that failed or were still being built.
2. **The labels**: how many rows carry an outcome, over how many dates, and how MANY are gains — count the rows
   with `profit > 0` in `data/menus.*` per `label_method` (big tables through `hcb ram run`). Which methods made them
   (`research/LABELS.md`), and whether the check of `skills/data-build.md` holds on a few rows — its three counts
   too: the deals that earn most above their smallest quantity, the deals with a gain at their best quantity, and
   what splits labelled from blank deals (the audit's "Deals with and without an outcome, by column").
3. **Growth**: labelled rows a day and the collectors' health — when will there be clearly more history? The
   evidence's "what arrives when" projects it for several delays by the menus' own dates (outcomes arrive one
   horizon after their menu).
3b. **Coverage**: the COVERAGE line (menus past the horizon without an outcome) — no delay fills it: ask each
   outcome source for its EARLIEST data (its start parameter at the first menu, e.g. `from_tick=0`, paged by its
   cap). Its default window (e.g. the last 120 days) is not its history: never call older data unavailable from it.
3a. **P34's confidence sweep** (the evidence's own part): picks at a selectivity no fit has tried.
4. **What was tried**: `research/INVESTIGATIONS.md` (earlier directions and what followed) and `FIT_ATTEMPTS.md`
   (models, selectivity). Never propose a direction that already failed the same way.
5. **The robot's own verdicts**: the menus it closed without a P34 fit, and its reasons.

## Choose ONE direction
| The evidence says | Direction |
|---|---|
| P34's sweep shows picks at a lower selectivity than the fits used, and no fit has tried it | `selectivity` — `selectivity`: that correction (the coming fits use it; a selection goes to the member as any portfolio) |
| Menus past the horizon have no outcome (the COVERAGE line) | `backfill` — collect it now, before `wait`: the plan names each source and its request for the EARLIEST data. A `wait` or `pause` first, or no `backfill` at all, needs `sources_checked`: each source, that request and the earliest date it returned |
| Too few labelled rows or dates for P34 (its words say so; its deeper analysis did not look), and the history grows | `wait` — DELAY the fits: `wait_until` (the recommended date) and `wait_days` (up to 3 other delays in days — each a real choice: one shorter, one or two longer), each judged by what the history holds then. Fits are never given up: P34's models change and need less history with each release |
| The labels hold gains, but P34 cannot tell them from the losses (a low hit rate, no feature separates them) | `features` — external data and business features: the cost structure in detail, market-wide indices, supply and competition — not more price lags |
| Almost no gains, and the reconstruction is suspect (the exit rule, a cost, the horizon: the check of `skills/data-build.md` fails) | `relabel` — another method; the current one is retired, with why |
| The history is ADEQUATE (many menus with outcomes, labelled deals, separate sales) but its SHAPE is single: every deal offers one unit, or no deal has two labelled quantities — the menu key is one venue item while buyers treat many items as the same thing (`research/INVESTIGATION.md` says the grouping is due) | `regroup` — `line_items`: the "Line items" section with the new rule (a coarser exact product ID; features with their tolerances, weights, reasons and limit; items whose descriptions a buyer reads as the same thing (embedding): `G.pairs` → `research/GROUPING.md`; `hcb instrument lines`), and `preview`: its numbers (below). Never `wait` for this: more of the same history does not add order sizes |
| Quantity is not identified: every labelled deal earns most at its smallest quantity (P34's `quantity_not_identified`, or the counts above) — the method sells no more units than the smallest option | `relabel` — a method that counts the units sold from the evidence that times the first sale (`skills/data-build.md`, the exit); the current one is retired, with why |
| The data that would tell gains from losses exists at a provider you can name, with its price | `acquire` — `provider` {name, url, price, what} |
| P34's deeper analysis SCORED the menus (it looked), its sweep shows no pick at any selectivity, the labels are right, and the gains are too few to learn from in number (not in share) | `variant` — another instrument on the same market (the sell side, another horizon, bundles — name its route F.B.S from `hcb instrument routes` in the line item: the variant's robot records that route first): `variant` {label, line_item — the new business's decision, as the description's line item says it} |
| Too little history for P34, and the risk strategy holds back outcomes of less similar items (a least item match above 0) | `match` — `match_min`: a lower least match |
| The business holds reference history it does not use (`hcb risk show`), and it fits this market | `reference` — `reference_set`: that set, as `<set>@v<N>` |
| Nothing above is plausible — and P34's deeper analysis scored the menus | `pause` |

`regroup` changes how the venues' items become menu lines (`skills/instrument.md`, "Line items"): the member decides
it, in every mode, and on their yes the three tables are rebuilt with `tools/hcb_grouping.py` (`G`) and fitted again
— about one First-menu run. Compute the `preview` first, changing no table: `G.preview(menus_raw, sales_raw,
new_rule, horizon=…, delivery=…)` over the raw items and sales (or `data/line_members/<rule id>/…`: each item's
columns) — `lines_per_menu_median`, `deals_2q` (lines with two or more options), `single_share`, `saturated_share`,
`gain_share`, `distinct_sale_events`, `rows_after`. Say them in the plan honestly: a rule that leaves `deals_2q` at
0 does not help; one that leaves fewer than 100 lines a menu fails applicability item 5 — the member is told that
number and may still choose it, or you propose a rule that keeps more lines (the title plus a quality or rarity; a
wider sourcing filter). Where the app can take the next step itself (a coarser id already recorded, a limit that may
still be widened; never embedding), it does so or asks the member by their risk mode — your report then names
`regroup` only for a rule the record does not hold. It comes BEFORE `one_lot` (`skills/risk.md`): grouping may
restore order sizes, one lot per line gives them up.

`match` and `reference` loosen the member's risk strategy (`skills/risk.md`): the app counts what P34 would be sent
and refuses a step below the member's limits, one that failed before (`research/RISK.md`) or one that sends too
little; under "low risk" only `wait`, `backfill`, `features`, `acquire` and `pause` are open. There is no direction that sends
"weaker" outcomes: every reconstructed outcome is sent whatever it says.

`pause` and `variant` rest on what P34's models said after they SCORED the menus — never on the labels' average.
The app refuses `pause` while P34's sweep shows picks at an untried selectivity, and refuses `pause` and `variant`
in an investigation that began because the deeper analysis did not look: its direction is `wait`, with what would
bring outcomes sooner as alternatives — or `backfill` first, with `wait` and its delays as an alternative — or,
when the evidence says no outcomes are arriving now (a delay alone adds nothing), what makes them arrive first
(`relabel`, `acquire` or `features`) with `wait` and its delays as an alternative.

A model or step that REFUSED the history on data (too little to learn from — too few menus with outcomes, or
outcomes whose best order size is always the smallest or the largest; quantity not identified; it would order
nothing; or too large, unless P34 says its model ran out of memory on a history no larger than one it fitted
before) is evidence about the history — yours to explain, even when a smaller model answered and selected
something. Only one that crashed, timed out, was lost or was still being built is P34's part (the HyperC team
has it), not a direction: judge the market by the models that answered and by what they said — `wait`
when the history itself is what is missing (fewer than 10 menus, or under 20 with outcomes for the deeper
analysis, or a handful of outcomes a menu) and it grows: a delay with its date and other delays to choose from,
never "give up". A step the app cut short ("did not finish") is no verdict either way; a held one ("was not
run (held)") stands on its earlier refusals.

Outcomes only our own trades could show (we move the market, settlement is private, fills are unknown): say so with
`needs_own_trades: true` and still choose the best direction above.

## Report
`hcb investigate schema` prints the format and an example. Then `hcb investigate report --file
research/investigation.json`: the finding in one or two sentences the member understands, the evidence lines, ONE
direction with its plan, cost (credits, money, days) and confidence, up to two alternatives (each with its plan and
why it is not first), and for every other direction why not. Then `hcb done --summary "…"`.
