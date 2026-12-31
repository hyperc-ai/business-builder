---
description: P34's 18 applicability requirements: the design check before Collect data, the pipeline check before the first P34 fit.
---
# The P34 applicability checks

P34 fits a business only when its construction suits P34: the 18 requirements of "The checklist" below (the
member's text). You check the business against them TWICE, record each check with one command, and the app judges
it: it computes the result from your verdicts and its own counts.

## When
- **The design check** — at the end of Discover, before any data is collected: after `research/discovery.md` and
  the decision line item, before `hcb done`. The exit to Collect data needs it. A variant that copied its data
  skips Discover: record it first at Collect data. Items that need data may be UNVERIFIED here, the remedy saying
  how and when they will be verified (usually: at the pipeline check). A FAIL of a must-hold item fails it.
- **The pipeline check** — at the end of First menu: after `hcb p34 validate` passes, before `hcb menu ready` and
  `hcb done`. Every must-hold requirement is PASS here (the conditional ones PASS or N/A), verified against the
  built files. The first P34 fit waits for it (`hcb p34 fit` is refused meanwhile); the senior review that follows
  checks your PASS verdicts against the files — a PASS the files contradict is a blocking finding.
- **Again** whenever a check goes out of date: the business went back to Discover (Rework), the decision line item
  changed, or — the pipeline check — the tables' columns changed (a new data version) or the labelling changed
  (`research/LABELS.md`, the scripts the methods' `where` names and what they import, the methods), or the Sales
  tape counted again breaks the declared `timing` (a check without one is out of date once the app times a sale).
  Once the business operates, a menu's exit needs the pipeline check again only when it is out of date or fails:
  that menu's instructions say so. The member's "Assess now" (Market tab) runs both checks.

## How to record
1. `hcb applicability schema` — the 18 requirements (number, level, title), the format and a full example.
2. Write `research/applicability.json` — every item 1..18 once:
```json
{"items": [{"n": 1, "verdict": "PASS", "evidence": "decision_line_item.md: one line = one lot at the hammer price + 12 % fee, resold within 8 weeks; the cash returns with the payout"},
           {"n": 5, "verdict": "UNVERIFIED", "evidence": "catalogues hold 300-1,200 lots a week (6 sampled, research/discovery.md)",
            "remedy": "count the distinct lots of every historical menu and of today's menu at First menu"}],
 "summary": {"source_completeness": "…", "bias_evidence": "…", "choice_counts": "…", "outcomes": "…", "sizing": "…",
             "size_uncertainty": "…", "horizon": "…", "terminal_policy": "…"},
 "conclusions": {"applicable": false, "api_acceptance": "not validated yet: no table is built",
                 "profitability": "not demonstrated: no trade yet"}}
```
3. `hcb applicability report --check design --file research/applicability.json` (at First menu `--check
   pipeline`). A rejected report lists every error — fix them all and resend. The reply says the result (PASSES /
   FAILS items …), the app's problems and warnings, and what to do next. The app keeps its record of both checks
   in `research/APPLICABILITY.md` — read it, never edit it. A pipeline report the app cannot judge yet only
   because it is still counting the rebuilt history (item 5's deals per historical menu) is KEPT: the reply says
   `"kept": true` and what that count waits for. Never send it again — the app records it itself once the count
   lands; go on with the stage (`hcb menu ready …`, `hcb done`): the supervisor waits for the check and goes on to
   the fit once it lets the fit go, and a check that fails comes back to you with what to fix.
4. Record the pipeline check after your last labelling change: a change to `research/LABELS.md`, the labelling or
   matching scripts or the methods puts it out of date.
5. The pipeline report also declares `timing` (required there): `{"earliest_exit_T": 72, "latest_exit_T": 1680,
   "t_unit_hours": 1, "evidence": "…"}` — the delays after the decision (the menu row's T, in the menus' T unit)
   between which a sale can happen under the business's policy: earliest = clock start + delivery + inspection +
   listing, latest = the horizon (the write-off point); the evidence says where the description states them. The
   app times every Sales row (`Sales.T` − its key's menu T, as P34 replays it). The tape is the key's whole record:
   a RECORDED sale outside that window (observed, calculated, ours) stays on it — P34 never counts it for that line
   item — and is counted for information only; never cut the tape to the window. A RECONSTRUCTED or unclassified
   sale P34 is sent outside it fails item 12 whatever your verdict: it is its deal's own evidence, so that label
   counts a sale the line item could not make — reconstruct it inside the window (a recorded one: say so in its
   `sale_source`), never move the bounds.

## Verdicts
- PASS, FAIL or UNVERIFIED; N/A only for items 4, 14, 15 and 16, with the evidence why this construction does not
  need it.
- Evidence (20–1,500 characters) is files, counts and formulas — "data/menus.parquet: 1,050 menus, 77–157 deals
  each", "business_description.md ## Horizon and write-off" — never "looks fine".
- A remedy (required for FAIL and UNVERIFIED) is concrete: what changes, where, and when it is verified. Waiting
  for evidence only a trade can produce (a settled sale, a charge on the account) is not a remedy: estimate it,
  document the estimate, and the item passes — execution verifies it (`skills/execution.md`).
- The summary reports the eight things item 17 names; applicability, API acceptance (`hcb p34 validate`) and
  profitability (realized trades) stay three separate conclusions. `applicable: true` only when every applicable
  requirement passes — at the design check an item not verified yet is not a pass.
- Item 18 (items identifiable across all venues) is the newest. Its evidence is the instrument's own record —
  `research/INSTRUMENT.md`, "## Line items" (`hcb instrument lines`): per venue the id that venue uses and the
  column that holds it, the grouping rule and its rule id — and, at the pipeline check, that every historical menu,
  the task menu and the sales tape were built with that one rule by `tools/hcb_grouping.py`
  (`data/line_items.manifest.json` names the rule id of each table). It gates a business whose instrument must
  record its line items (a new one, in setup); for an older business it is a warning only and a check recorded
  before it reads "not assessed yet" on it until the next check.
- Item 10 has two sides: the cost side (what each quantity commits) AND the sale side — at the pipeline check
  with numbers from the built files: the most units the Sales tape sells of any labelled deal, and the share of
  the labelled deals with a sale and a larger quantity on offer whose tape sells more than their smallest quantity
  (or that no key has a larger one). None is no PASS unless the market's own record shows it (one unit per buyer,
  say) — a cap in the outcome method is not one. Which quantity EARNS most is the outcomes' shape, not this item:
  costs may honestly make larger orders earn less (`skills/data-build.md`, the check).
- Item 5 is judged on the current menu and the MEDIAN historical menu, counted as the item says (your own count of
  economically distinct feasible configurations where it is stricter than the app's distinct deals). PASS when the
  median historical menu has at least 100 and the current menu has at least 100 — or 90–99 while the app warns
  `choices_current_near` (the newest 24 historical menus have a median of at least 100). Historical menus built by
  the same eligibility rule that hold fewer are a departure to report (how many, the fewest, when — in the evidence
  and `summary.choice_counts`, as item 3 asks), never a FAIL of item 5 on their own and never a question to the
  member: a faithful past menu cannot be fixed (never drop or pad it; waiting never removes it). FAIL item 5 when
  the median historical menu has fewer than 100, or the current menu fewer than 90 (or 90–99 without that warning).
  Newest menus thinning toward the floor are worth saying in the evidence: widen the sourcing or the filters before
  the median fails.
- The app compares its own counts: fewer than 100 distinct deals in the median historical menu or on the current
  menu (90–99 there is the warning `choices_current_near` while the newest 24 historical menus have a median of at
  least 100) fails item 5, no historical menu fails item 3, and reconstructed or unclassified Sales rows selling
  before the declared earliest exit or past the latest fail item 12 — whatever the verdict says (recorded sales
  outside the window are counted, never judged). Item 18 by the app's own findings:
  `identity_not_recorded` (the instrument has no line items — for a business from before them a note only: nothing
  to record in the run, the member is asked or sets it on the Instrument tab), `identity_not_identifiable` (it says the items are
  not identifiable; how many lines have a Sales row is never counted — a line with none is a write-off, a blank
  outcome or still unsettled, not an item a venue cannot tell), `identity_mismatch` (the tables
  were not built with the instrument's rule — the intake check of `hcb p34 validate` fails) and
  `identity_unstable` (many lines of the task menu the history never had; always a warning). A highly recommended item
  (2) that fails is a warning; the note (4) never gates. The app's outcome audit adds its findings as warnings on
  their items (item 10 when every labelled deal earns most at its smallest quantity, or the tape never sells more
  of a deal than its smallest).

## When a check fails
Reconsider what you are doing, fix it, and record the check again:
- Item 5 (too few genuine choices): widen the sourcing or the filters, or enhance the instrument (more venues,
  categories, sizes as real choices) — windowing past opportunities only by item 14's rule.
- Items 3 and 7 (history unlike today's menu): ONE eligibility rule for every historical menu and today's menu;
  each historical menu as it stood then, unattractive and unchosen deals included.
- Item 6: give P34 every source and feature you have; trim only whole older menus, and only when a limit forces it.
- Items 9 and 10: quantity in executable units (lots, shares, units of stock) with real increments and limits —
  never a row count, a confidence multiplier or a mutex. Item 10's sale side: the outcome method sells as many
  units as its evidence says (`skills/data-build.md`, the exit) and the Sales tape holds them all
  (`skills/p34-contract.md`).
- Items 12 and 13: one fixed horizon from a stated clock-start, and a write-off or liquidation policy at expiry —
  both in the description, applied to history and today's menu alike. A write-off is not a sale: no Sales row for it
  (recorded sales after the horizon still stay on the tape, never counted).
- Item 18: record the line items first (`hcb instrument lines`, then `hcb instrument lines set … --why "…"`), then
  build all three tables with `tools/hcb_grouping.py` — the same calls for the historical menus, the task menu and
  the sales. A venue that cannot tell which item a line is, or a grouping rule that differs between the menus and
  the sales, is fixed in the build or decided by the member — never worded around in the evidence.
- Item 2: known outcomes stay known, those of offers not taken included; unknown ones come from the operation
  itself (an offer not taken whose result cannot be valued). A fully observed history passes item 2.
- Item 1: the instrument is the route recorded in `research/INSTRUMENT.md` (`skills/instrument.md`) — its opening
  unit, operations, exit, horizon H and residual on failure are what the menus, the quantities and the sales
  describe; cite it and its paragraph as evidence. A route this business cannot run — or does not run — is a
  discrepancy the member decides (`hcb instrument discrepancy`; at Discover the robot records a better one), never
  reworded around.
- Items 1 and 11: complete accounting is the formula with every term named and its basis stated — the market's
  figure, or a documented estimate where the account has not been charged yet (a fee band, funding, settlement
  rounding). Never FAIL them, and never hold the fit, for a figure only a trade can show.
When only the member can decide, ask and stop: `hcb ask "…" --applicability --option …`, then `hcb blocked
--reason need_user --explain "…"` (at a gate — Discover, Collect data, First menu — the question holds you; past
every gate, e.g. "Assess now" on an operating business, the app's reply says it holds nothing: go on). The app adds
the option "Go ahead anyway — accept the failing check": only the member may take it (their agent cannot; a robot
never can — never word an option like it).
An option of yours that keeps the design as it is accepts nothing and only makes the member answer twice: offer what could change.
Record the failing check first with its honest FAIL verdicts and `conclusions.applicable=false`: a rejected
report was not stored, so it cannot be accepted. Never offer your own "Accept the timing" or "Approve the failing
check" option. The app adds its acceptance action bound to the recorded check; without it, your question only
chooses what to change and its answer accepts no check.

**Never game it.** Never mask known outcomes, invent uncertainty, drop deals, relabel, or pad menus with
duplicates, expired deals or quantity variants to make a check pass. Whether an outcome comes from after its
decision is no question to the member: one that cannot is reworked (`skills/data-build.md`, "No outcome obtainable
yet"), and no answer or accepted check lets a decision-time price stand as an outcome without subsequent evidence. A disappearance can supply that evidence even when the ask is unchanged. Any other check that cannot pass honestly is a question to the member.

## What the member may change
The business description, the decision line item, the business type (a variant with another line item) or the
market itself. Offer each change as an `--option` of your question; once they agree, `hcb description propose`
and `hcb line-item set` carry it out. A proposal you made is applied only by the member: to ask for that, ask
`hcb ask "…" --proposal description` (or `--proposal line-item`) — the app adds the Apply / Keep options and its
answer applies it. Never ask a plain or `--applicability` question to apply your proposal: its answer applies
nothing (the app refuses it).

## The checklist

# P34 Applicability Assessment

Assess the constructed P34 business pipeline, and the business description provided to P34, to satisfy the terms below. If something is off - you need to fix this before submitting to P34. Additionally, you may ask the user to change initial business description or business type to better fit the requirements, or have a better chance of having operational profitable business on a selected market.

1. **Must hold — Executable business instrument.** Define what each option (in the business menu) commits the business to do, its feasible size, costs, predetermined investment horizon (e.g. 4 weeks of sales or liquidation), closing policy (replayed write-off and write-off policy after time limit), and cash-return mechanism. Menus, quantities, and sales must describe the same operation. A constructed instrument must be operationally feasible and economically meaningful.

2. **Highly recommended — Natural observation of outcomes.** Establish from source records which feasible alternatives have known realized outcomes and, where some do not, why. Preserve every known outcome, for alternatives taken and not taken alike. Where outcomes are unknown, the missingness must arise from the operation or constructed instrument: an offer not taken whose result cannot be valued, an unexecuted contingent process, unavailable counterfactual fills, or another genuine observation limit. Masking records or inventing uncertainty never establishes applicability. A fully observed history — every feasible alternative's outcome known — is equally valid: current P34 models fit it as fully observed, so no observation limit has to be constructed.

3. **Must hold — Historical menus covering the deployment distribution.** Where outcomes are only partly observed, the unobserved ones produce biased observation. This is normal, and P34 is designed for these situations; a fully observed history carries no such bias. Either way, P34 must receive the full options menu historically and at task time. Historical menus can have unknown outcomes, but their selection of options must cover the deployment distribution: each menu should represent what the task menu would have been at that past decision time. Occasional incomplete menus are acceptable only when history still contains menus of varying completeness approaching deployment menu sizes. Report those departures. It is highly recommended that every historical menu cover the deployment distribution exactly.

4. **Note — Extrapolation without compulsory exploration.** Applicability does not require an unbiased sample, paid random trades, or deliberately loss-making trades to obtain missing labels, or otherwise before the P34 fit any specific exploratory trade.

5. **Must hold — Substantial genuine choice.** Count economically distinct feasible configurations separately from quantity variants and duplicates. Require a median of at least 100 in history and at least 100 in the current menu. The current menu may have 90–99 when the newest 24 historical menus have a median of at least 100 (`choices_current_near`). Review smaller historical menus for coverage. Target 1,000 where feasible. Widen sourcing when needed. Item 14 governs expired opportunities used as scoring context.

6. **Must hold — Complete source coverage.** You must supply P34 fit with all information available. Withholding data from P34 leads to deteriorated performance.

7. **Must hold — Faithful opportunity sets.** Reconstruct alternatives actually available at each decision time using explicit eligibility rules. Preserve feasible unattractive and unchosen alternatives. Apply clustering and eligibility without outcome hindsight. Eligibility rules must stay same across historical menus and task menu. The key that prices items and matches their later sales groups only items a buyer treats as the same thing; the app flags suspicious groups (`reference_unreviewed`, `hcb groups show`) until they are reviewed.

8. **Must hold — Decision-time integrity.** Restrict menu inputs/features to information available at the decision cutoff. Keep later execution and settlement information in the outcome record / profit column. Apply identical definitions to every column P34 receives — `unit_price`, `unit_cost` and every feature, not only the features — for historical and task menus, with explicit timestamps, time zones, availability delays, and settlement horizons. A distribution shift against settled history is a warning. Inspect the pricing logic, units and decision cutoffs. The shift and any declared function name alone cannot establish the cause.

9. **Must hold — Natural quantity.** Define quantity in executable units of exposure, inventory, capacity, or deal size, with valid increments and limits. Establish how each quantity changes the underlying action and its resource use. Quantity must represent a business choice rather than a row count or an arbitrary confidence multiplier. Provide this a business description input to P34.

10. **Must hold — Coherent volume response.** Define how quantity changes committed exposure, available inventory/capacity, and the volume eligible for execution or sale. Verify that reductions constrain the corresponding volume under the declared allocation rule. Preserve valid proportional scaling and state assumptions behind monotonicity. Distinguish these known constraints from uncertain realized fills, sales, and profit; preserve original observations and label resized reconstructions explicitly. Use of qty/volume to implement mutexes and other non-scalable concepts is prohibited.

11. **Must hold — Complete economic accounting.** Define net profit, currency, and accounting basis consistently across menus and sales. Include acquisition, transport, holding/storage, financing, insurance, fees, slippage, returns, and exit/disposal costs as applicable, including costs accrued over the holding and closeout periods. Reconcile proceeds, terminal value, and costs without double-counting acquisition losses or write-offs. Identify estimates and unsettled obligations explicitly.

12. **Must hold — Predetermined investment horizon.** Fix the clock-start event, holding duration, and permitted early exits before observing outcomes; apply the same rules to historical and task options. Apply write-off/liquidation rules. Record all observed profits over this defined investment period and its declared terminal treatment. For quick Amazon resale from a US supplier, 6–8 weeks is an illustrative range; choose a specific duration for the instrument. Faster assets may require shorter periods.

13. **Must hold — Terminal liquidation or write-off.** Predetermine and apply a liquidation or write-off mechanism to remaining inventory or exposure at expiry, with a bounded closeout/settlement interval, costs, residual-value rule, and failed-liquidation fallback. Distinguish realized proceeds from policy-defined accounting values; a write-off is not a sale. Preserve and separately reconcile later recoveries, refunds, or charges; never extend the holding period retrospectively to improve profit.

14. **Must hold — If required by construction — Explicit streaming context.** When a live window is too small, define a reproducible rule for including past opportunities as scoring context. Score the intended combined volume, then identify genuinely new, currently executable candidates using persistent event identity and a recorded cutoff. Historical context must remain distinguishable from present choices and cannot inflate their reported count.

15. **Must hold — If required by construction — External business mutexes.** Keep business-level exclusivity and shared-resource constraints outside unsupported API semantics, separate from documented quantity grouping. Fit on the faithful history. Resolve conflicts after prediction using a declared rule; random resolution must use a recorded seed and draw policy.

16. **Must hold — If required by construction — Coherent alternative universes.** If conflicts are handled through separate menu/sales sets, define each universe by an operationally meaningful rule fixed before outcomes are inspected. Apply that rule consistently to history and task data, preserve relevant alternatives across the universes, and document overlaps. Compare predictions on a common economic basis and resolve cross-universe conflicts externally.

17. **Must hold — Evidence-based applicability decision.** Record each requirement (items 1–16 and 18) as PASS, FAIL, or UNVERIFIED with supporting evidence and a concrete remedy for gaps. Declare applicability only when all applicable requirements pass; an untested later stage remains unverified. Report source completeness, evidence of selection and observation bias, genuine choice counts, observed and unknown outcomes, sizing behavior, the extent and causes of unobserved-size uncertainty, investment horizon, and terminal policy. Keep applicability, API acceptance, and demonstrated profitability as separate conclusions.

18. **Must hold — Items identifiable across all venues.** (a) Every venue the business buys or sells on, and the member, can tell exactly which item a menu line is: per venue, the id the venue uses and the column that holds it; an order for q units of a line names the venue items bought. Matching historical demand to that class never requires proving the same physical unit changed hands twice or identifying an owner. (b) One grouping rule and one way of building a line's options, fixed in the instrument before any outcome is inspected, on every historical menu, the task menu and the sales tape.
