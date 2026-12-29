---
description: The workflow once a business operates - menus on a schedule, fit attempts, portfolios, the positions ledger and held items - with every hcb command and JSON example. Overrides older skill files where they disagree.
---
# The workflow: menus, fit attempts, portfolios, positions

Setup runs once (Define → Discover → Collect data → First menu → P34 fit → Execute). After that the business
**operates**: at each time on its schedule a new **menu** is assembled, P34 fits it (one or more **fit attempts**),
its selection becomes a **portfolio** the member places, and the **positions** it opens are reported until they
close. Items we already hold never go into a new cart. This file overrides older skill files where they disagree.

## The decision line item
`decision_line_item.md` says what ONE line of a menu is. Keep its bold labels (One line item is / Key / Decision /
Price and cost / Outcome / Constraints / Already held). Never edit the file — the app rewrites it after every run:
```bash
hcb line-item set --file research/line_item.md --why "the key is the offer id; the same id in a later menu is a new offer"
```
During setup it is applied; once the business operates (or after the member edited it) it is a proposal.

## The instrument
The line item, the scheme and every menu implement the business's instrument — one route F.B.S of HyperC's P34
instrument grammar (a policy family, a buy arrangement, a sell arrangement), chosen ONCE with the authoring guide
(`hcb instrument guide`: Discover's step 4b, or the run asked to record it on a business with none) and recorded in
`research/INSTRUMENT.md` (`hcb instrument show`; `skills/instrument.md`). From then on every run follows it: when
the business does not do what it says, `hcb instrument discrepancy` asks the member whether the instrument changes
or the business is rebuilt to follow it. A Rework drops an instrument a robot chose (Discover chooses it again); one
the member chose stays the directive.
Its **line items** section says how the venues' items are grouped into menu lines and how bundling is handled —
decided at Discover before any outcome is reconstructed (`hcb instrument lines`). Every historical menu, the task
menu and the sales tape are then built by that one rule with `tools/hcb_grouping.py`: group first, then write the
three tables (`skills/p34-contract.md`, "Line items"); a business with no such section builds as before.

## Data versions
The app records a version when the tables' columns change. After you add, drop or rename columns:
```bash
hcb data version --note "+reviews_90d, +set_size for the bundles variant"
```

## The schedule
`hcb schedule show` prints the saved schedule (`source: schedule`), the old cadence (`cadence`) or nothing
(`none`), the next menu, the measured phase durations and the format. Propose one only when the source is
`none` or `cadence`, or when the member asks; the member's schedule wins (your change becomes a proposal).
```bash
hcb schedule set --file schedule.json --note "the catalogue updates at 13:00; the market closes at 16:00"
```
```json
{
  "timezone": "America/New_York",
  "runs": [
    {"id": "preclose", "name": "Pre-close menu", "days": "weekdays", "at": "14:30",
     "deadline_event": "close", "expires_event": "close", "enabled": true, "notes": "catalogue updates at 13:00"},
    {"id": "every10h", "name": "Every 10 hours", "every": "10h", "anchor": "06:00", "anchor_date": "2026-10-05",
     "enabled": false}
  ],
  "events": [
    {"id": "close", "name": "Market close", "kind": "close", "days": "weekdays", "at": "16:00"},
    {"id": "catalog", "name": "Supplier catalogue update", "kind": "catalog_update", "days": ["mon"], "at": "09:00",
     "duration_minutes": 30},
    {"id": "holiday", "name": "Exchange holiday", "kind": "closed", "date": "2026-11-26", "at": "00:00",
     "duration_minutes": 1440}
  ],
  "estimates": {"fetch": 600, "match": 300, "assemble": 600, "validate": 180, "fit": 1800, "execute": 900},
  "place_minutes": 15,
  "menu_valid_minutes": 120,
  "notes": "why this schedule"
}
```
A run has `days` + `at`, or `every` (15 min to 24 h) + an optional `anchor`. An `every` run restarts at its
`anchor` each day: "every 10h from 06:00" is 06:00 and 16:00, every day. Add `anchor_date` (YYYY-MM-DD, the day of
one of its times) and it never restarts: "every 10h from 02:00 on 2026-10-05" is 02:00, 12:00, 22:00, then 08:00
and 18:00 the next day — for sessions that do not repeat daily (10-hour sessions). `hcb schedule show` lists the
schedule's `conflicts` (a short gap at the day's end, a missed deadline, more menus than fits allow). Event kinds:
open, close, cutoff, settlement, catalog_update, auction, delivery, closed, custom. Never invent market hours:
find them (discovery) or ask.

## A menu, step by step
Each menu has its folder `menu_runs/<n>-<id>/` (`MENU.md` from the app, your notes in `NOTES.md`).
`menu_runs/RUNBOOK.md` is yours — the steps that worked, so the next menu (maybe a fresh conversation) repeats
them. `menu_runs/INSTRUCTIONS.md` is the member's and wins. `menu_runs/HISTORY.md` shows the last menus.
```bash
hcb menu show                                       # folder, runbook, instructions, history
hcb menu phase fetch --rows 64350 --note "3 sources"   # optional stamps; they feed the schedule's timeline
hcb menu phase match --rows 1050
hcb menu phase assemble --rows 1050
hcb groups show                                     # every flagged price-and-label group reviewed (p34-contract)
hcb p34 validate                                    # stamps the validate phase itself
hcb menu ready --model rc015 --why "attempt #30 picked 300 rows and most lost money"
hcb done --summary "Menu #12 assembled: 1,050 offers, 12 already held"
```
`hcb p34 validate` exiting **75** ("waits for memory on the shared host") is a temporary memory wait, never a P34
outage: nothing was sent — run it again in a few minutes; never block or fail the menu over it (`skills/ram.md`).
`hcb menu ready` with no flags uses P34's defaults; `--valid-until 2026-10-06T16:00:00-04:00` says when the
menu's prices end (else the schedule's expiry event; its `menu_valid_minutes`, ending at the run's next menu when
that is one period of the run; or 24 h). The supervisor submits the fit after `hcb done`.

<!-- hcb:if v3 -->
**P34's context cache (v3).** A menu's fit usually REUSES the context P34 keeps of this business: only the menu's T=0
rows go — minutes, cheap (`hcb p34 context` says what the next fit does and why; while the member's "Always send full
fits" is on every fit sends the whole history — their switch: never change it, at most suggest switching back with
`hcb p34 context suggest-auto --why "…"`). `hcb p34 validate` is then
menu-only: the T=0 rows checked locally. Assemble the menu as always, but never change the P34 description,
`decision_line_item.md` or the data's columns (menus, current menu, the sales tape) as part of a menu: each change P34
is sent drops the kept context (a change waiting in `business_description.md` drops it when it goes), and the fit
uploads the whole history — slower and dearer. After a big backfill or relabelling run `hcb p34 context refresh --why
"…"` right away, hours before the next menu — never at `hcb menu ready` (`skills/p34-contract.md`).

<!-- hcb:end v3 -->
**When P34 is still fitting at the menu's expiry.** By default the app cancels the fit at the expiry (its result
could no longer be used) and the next menu starts on time — you never cancel a fit yourself (should P34 refuse the
cancel, the app tries again every 10 minutes and the scheduled menu waits for the fit's end). The member can keep
such fits running instead (the Menus tab's two switches, or their choice for one menu; `hcb whoami` shows
`keep_fits_past_expiry` and `keep_fits_mode` — FIRST: until its first portfolio, 10 minutes past the expiry at most,
then cancelled; FULL: until P34 has nothing more to add, each further update charged — and the `expiry_note` of
`hcb menu show` / `hcb menu ready` says what happens to THIS menu's fit). Before the expiry, a portfolio P34 has
already served is taken a fifth of the menu's validity before it (P34's calculation budget: `skills/p34-contract.md`),
so only a fit with no portfolio yet reaches the expiry. A kept fit runs on and no new menu starts while it runs (one fit at a time): a scheduled menu that
comes due meanwhile waits for the fit's end and starts then (`hcb schedule show`: the next menu says so). When its
result lands with a selection, the menu gets a fresh validity and goes to Execute with a **late note**: before the
cart, re-check every selected key on the live market, leave out the ones that are gone or no longer profitable at
today's price, and give the cart a fresh `--valid-until` (the live session's close) — or
`hcb menu no-trade --reason …` if nothing is left. Only the keys P34 selected go into that cart: never put a live
offer in place of a gone key (P34 never saw it — `hcb trade propose` refuses it). A key of a market session that
has closed never comes back (t5market's offer keys belong to one tick): a selection from a closed session is a
`no-trade`. A kept fit that fails or selects nothing ends like any late fit: recorded, and the next menu tries
again.
FIT_ATTEMPTS.md says who cancelled a fit: "cancelled by the member", "cancelled at the menu's expiry" (the app)
or "cancelled on P34's side" (only that one is a P34-side failure).

**Build the menu as it is.** Items we already hold stay IN `data/current_menu.*`; they are left out of the cart.
What you remember about an earlier menu's rows, prices and held items is stale — rebuild from fresh data.

### When a menu goes wrong — it fails alone, the business goes on
```bash
hcb menu no-trade --reason "every selected item is already held"        # at P34 fit or Execute
hcb menu no-trade --reason "same rows, history and selectivity as fit #71, which selected nothing"  # operating, First menu: no fit worth it
hcb menu fail --reason "the supplier's catalogue page is down since 09:00"  # cannot be assembled or used this time
hcb menu fail --reason "the supplier's site answered HTTP 429: blocked until 08:00 UTC" --retry-at 2026-01-15T08:00Z  # temporary
hcb menu reassemble --reason "P34: t0_quote_range_incomplete — qty tiers 4-6 missing in current_menu"
```
`reassemble` steps back to re-assemble THIS menu (refused while its fit runs; a few times at most).
`--retry-at` (within 24 h) says the failure is temporary and when it ends — a site's HTTP 429 with Retry-After (the
browser then refuses that site until the time and says so: exit 75), a feed that refreshes at a set time. The first
menu then retries by itself at that time instead of asking the member (a few times in a row at most, then the member
decides); once operating, the business's menus wait until then. Leave it out when you do not know when it ends.
Once the business operates, a menu you assembled and checked in full on which no P34 fit is worth sending —
everything on it is already held, or the app verifies an exact repeat of a completed empty fit — ends with `hcb menu no-trade --reason …` at First menu (instead of `hcb menu ready`), then
`hcb done`: a clean outcome — the business goes back to Operate and the member is told only after several such
menus in a row. A previous zero, unchanged columns or a saved rule cannot establish an exact repeat.
The app compares the menu, history, description, settings and context. If it refuses a skip, check the inputs
and mark a valid menu ready. The labels' average (a share of gains, a median, an aggregate) is never that reason: the average
deal losing is why P34 is asked — it picks the few that pay. Risk controls confidence. Sweep results are informational. Never `hcb menu fail` for that: `fail` is for a menu that cannot be assembled or used (the member
gets a warning each time). The first menu is never ended that way: it fails, and the member decides (or, with
`--retry-at`, it retries by itself first).

A fit P34 keeps failing on its side goes to the HyperC team (the supervisor escalates at the third P34-side
failure in a row — a P34 fit that succeeds (a selection, or P34's finished verdict of none) starts the count
again; one that failed, that P34 could not finish or that was stopped first does not — or
`hcb escalate`). A fit that fails after its menu ended gets no diagnosis, but a failure P34 reports as its own side
(`grounding_service_failed`, `model_fit_failed`) counts in that row all the same. It stops the business ("escalated": no new menu) only while the failed fit's menu is still open
and nothing fitted it again: a fit you resubmitted for the same menu — before or after the escalation — keeps the
business going while it runs or once it finished (one that failed too does not), and a stopped business goes on by
itself once that menu ends. One case per run of P34-side failures: while the team has it open, a later P34-side
failure joins it — nothing is sent again, so never `hcb escalate` it again — and do not resubmit: the business waits
on the case, and the supervisor fits the menu again unchanged by itself once P34 works again (another P34 fit
finishes, or after 30 min, 1 h, then every 2 h while the menu has time left). The team's answer reaches you in
`HYPERC_ANSWERS.md` either way.

## Fit attempts
`FIT_ATTEMPTS.md` lists the attempts you remember (the newest 5 from the last 7 days): model, selectivity, data
version, outcome, selected rows, P34's feedback. Read it before you choose a fit. The Risk tab sets confidence for every fit.
```bash
hcb p34 fit --model rc015      # diagnosis or a re-fit of a fitted menu at Execute
```
`hcb p34 fit` is refused at Operate (a fit belongs to the next menu), at Execute once a portfolio is proposed, and
for a menu past its expiry (its result could no longer be used; the supervisor does not send one either).
`hcb p34 fit` — and the supervisor's own fit — is also held by the member's P34 fit allowance (Settings → Full P34
fits / business / day; 10 unless they changed it): a business may send 3 days' worth of full fits at once (30 at 10
a day), then the allowance refills continuously at the daily rate — there is no reset at midnight or at any fixed
hour. Fits P34 failed with `grounding_service_failed` or `model_fit_failed` are not counted — any other failure is,
even one diagnosed on P34's side; a guard still holds every full fit once 3 × that burst went in 24 hours. A refusal
names the UTC time the next full fit may go: do not retry before it, do not plan around midnight or trim the tables
for it, and end the step with `hcb done` — where the refusal says so, the supervisor sends the menu's fit by itself
then. Only the member fits at once (“Fit now”, which uses the allowance too) or raises the allowance.
<!-- hcb:if v3 -->
A fit that reuses the business's kept P34 context is never limited by the allowance, nor counted: only the context's
builds and full fits use it.
<!-- hcb:end v3 -->
Before the business's FIRST P34 fit a senior reviewer (a bigger model) checks your procedure: the supervisor
submits that fit after the review and after you worked through `research/SENIOR_REVIEW.md` (`hcb p34 fit` is
refused meanwhile — end with `hcb done`). Take the review with a grain of salt: fix what is obviously right,
keep what the member decided (say why in `research/SENIOR_REVIEW_RESPONSE.md`), ask the member its important
questions with `hcb ask`. An important or blocking finding about the outcomes stays open (`hcb labels schema` →
`open`) until your `hcb labels report` answers it `fixed` under `issues` (with the change made), or the member
accepts it by name (`disputed` with why asks them); that file and earlier answers never close it. Act on a review
only when your run's instructions give it to you; `research/reviews/` is history (the member reads some reviews
first and decides).

## Portfolios
The trade proposal is a portfolio. Held keys are refused (every one listed); rows you leave out for another
reason go in `excluded`, each with its `kind` (wrong_product | gone | price_moved | cost_unknown | unprofitable |
unverified | other):
```json
{"lines": [{"key": "B07X1", "title": "Bundle 7", "qty": 3, "unit_cost": 8.0, "unit_price": 12.0,
            "expected_profit": 7.5, "url": "https://market.example/offer/B07X1"}],
 "excluded": [{"key": "B09Q2", "kind": "gone", "reason": "its page answers 404"},
              {"key": "B11Z5", "kind": "wrong_product", "item": "88412", "title": "Bundle 9 (refurbished)",
               "matched_as": "Bundle 9 (new)", "reason": "a refurbished unit, not the new one the history matched"}],
 "valid_until": "2026-10-06T16:00:00-04:00"}
```
A `wrong_product` (with `item`: the market's own listing id) becomes a data defect: the history still values that
listing as the other product — fix the matcher and answer it in your next `hcb labels report` (`issues`).
```bash
hcb trade propose --fit sess_ab12 --file trades/menu12.json --checkout-url https://market.example/cart/77
```
Nothing worth proposing → `hcb menu no-trade --reason "…"`.

### Sizing
The member may choose a smaller size of a ready portfolio (Portfolios tab; the app applies the best size within the
member's portfolio budget under autopilot): it is recorded in the app (`meta.size`: keys and quantities) — its lines
never change. `hcb trade size [--id N]` reads the size in use, the budget and whether the market's cart holds it
(`ready_to_pay`); a cart rebuilt for it is reported with `hcb trade cart --id N --size SIG --checkout-url URL
--availability FILE`, and
a portfolio paid under autopilot with `hcb trade commit N --size SIG` (the SIG that check gave) — a robot pays only
a portfolio no one sized or the size the app applied in its own propose, in an Execute run while it lasts; a size the
member chose (and the app's size proposed from an Operate run, a side robot or a script), and a cart the member asked
a robot to build, are theirs to pay.
When the cart must change, a `cart_resize:<id>` task does it — it never pays or commits: the member pays the cart it
rebuilt. "I placed this order" records what was placed, line by line:
`hcb trade list` → `placed` (key, qty) is the option taken — P34's `historically_chosen`, and what positions match
(never `historically_chosen` for a test trade, `test: true`: chosen to test an assumption, not by the business).
Once its positions settle, their realized outcome labels those history rows as `label_source=ours`
(`skills/data-build.md`).

### Monitoring: ONE business-wide positions monitor
Never one script per portfolio. `monitors/positions.py` reads every position at the market and reports each one
WITH its menu `key` and its portfolio number `trade_id`:
```bash
hcb position source add --name market_api --kind api --location "https://market.example/api/v1/positions"
hcb monitor add --name positions --kind trade_status --script monitors/positions.py --every 30m
hcb trade monitor --id 7 --mode auto --monitor positions   # runs it once: did it report portfolio #7?
hcb trade monitor --id 7 --mode asking --question "Where can I see the orders of portfolio #7? The market has no API."
```
`--mode manual` when the member reports it by hand. A portfolio already in `manual` (the member chose to report it)
or `asking` (a question waits for the member) stays as it is — `hcb context` → `portfolios_live` shows each one's
`monitor_mode`. `hcb trade status --id 7 --status cancelled` (autopilot only) reports the outcome of a cancellation
the member asked for — with autopilot OFF the member records it; live portfolios move from the positions you report.

### Estimating unplaced portfolios (the estimator)
Portfolios the member did NOT place (expired, discarded, not placed after all) are tracked for what they would have
made — an estimate for the member, never a position and never P34 history. The app reads a t5market-style public
record itself; for any other market a side robot with role `estimator` writes ONE `monitors/estimate_unplaced.py`
and the app runs it on its schedule without AI. The estimator robot and its script may only estimate: the app
refuses them fits, menus, the schedule, parameters, trades, positions, other monitors, the browser hand-off, `hcb ask`
and `hcb answers` (read, estimate, the vault and the browser are theirs). The script's contract:
1. Each run, use `hcb estimate due --all`. For large lists you can instead start with `hcb estimate due` and
   follow each `next_cursor` with `hcb estimate due --cursor TOKEN` until `more` is zero. Never infer IDs.
   Report EVERY item in batches of at most 500 through `hcb estimate report` (stdin, or
   `--file "$TMPDIR/estimates.json"` — never a file in the business folder) — basis `exact` (the market recorded
   this very deal's outcome; final), `band` (low/high, net of every fee, from price and sales data; final only once
   the deal's horizon passed, before that `"final": false` with `knowable_at`), `bound` (a floor and/or a ceiling),
   `pending` (nothing to say yet: a note) or `unknowable` (why). Every entry but `pending` carries caveats
   (liquidity, competition for the same buyers, whether the member could have paid in time, fees, trade locks); a
   figure carries its `source`. Once a deal's `knowable_at` has passed, report it final (or `unknowable`): a deal
   left interim or pending more than 2 days past it gets the script repaired. A deal that left the due list
   between `hcb estimate due` and the report (final meanwhile, its portfolio stopped or placed) is stored or skipped
   with a warning — never an error. Exit 0 only when the report was accepted; when `hcb estimate due` lists
   nothing, exit 0 (an empty report, `{"lines": []}`, is accepted too). Finish within 10 minutes.
2. The market's public API or this business's own data first; only without them the member's Vault entry
   (`hcb vault get NAME`, or the browser with `--vault NAME`), read only — no login stored: `hcb vault request NAME
   --kind login` once, report the items `pending`, say so in your summary.
3. `hcb estimate script --path monitors/estimate_unplaced.py --every 6h` registers it and runs it once: fix it until
   every due item is reported (`ok: false` also for a run that never called `hcb estimate due` while deals were due).
4. A market that serves `/api/v1/markets/{m}/history` rows with `profit_curve`: `hcb estimate engine --record
   https://<host>` instead — the app reads it itself.
```bash
hcb estimate due --all
python3 monitors/estimate_unplaced.py      # its run ends with: … | hcb estimate report
```
```json
{"lines": [{"id": 41, "basis": "band", "final": false, "low": -38.5, "high": 12.0, "value": -9.0,
            "knowable_at": "2026-10-22T06:00:00Z", "source": "the market's public price chart, 30 days",
            "caveats": ["Liquidity: 1-2 sales a day at this price", "Fees included: 5% sale fee"]},
           {"id": 42, "basis": "pending", "final": false, "note": "no sale of this title in the last 7 days yet"},
           {"id": 43, "basis": "unknowable", "final": true, "note": "the market publishes no price for it any more",
            "caveats": ["No public price or sales data for this title since 2026-10-09"]}]}
```
Errors list every problem at once (`lines[i].field`). A final estimate never changes. End the robot's run with
`hcb done --summary` saying what the estimator would need — the member reads it on the Portfolios tab.

## Positions and holds
```bash
hcb position upsert --source market_api --complete --file research/positions.json
```
```json
[{"id": "P-17", "key": "B07X1", "trade_id": 7, "status": "open", "qty": 3, "cost_basis": 24.0,
  "pnl_so_far": 1.2, "opened_at": "2026-10-02T14:40:00Z", "market_ref": "order-5521"},
 {"id": "P-18", "key": "B07X4", "trade_id": 7, "status": "cancelled", "qty": 0}]
```
Statuses: open, pending, settled, cancelled, closed. `--complete` = this is the source's FULL list right now: a
position missing from two complete snapshots 20+ minutes apart is closed. An empty or mostly-empty snapshot is
refused unless you confirm it (`--allow-empty` / `--allow-mass-close` with `--note "why"`) — a broken scraper must
not release every hold. A line the market never filled: report it once as `cancelled` with its `key` and
`trade_id`. A market that lists one row per ORDER (not per line): put the order's line keys in `detail.keys` —
`{"id": "ORD-1", "trade_id": 7, "status": "closed", "detail": {"keys": ["B07X1", "B07X4"]}}`; a row with neither
`key` nor `detail.keys` cannot say which line it was, so the portfolio stays live and its items stay held. Read
the warnings the command prints (positions it could not link) and fix the script.

An item is **held** while its position is open or pending, or while a placed portfolio holding it is not yet
seen at the market. `POSITIONS.md` lists every source, open position and held item with why. Never order again
what we hold: propose P34's quantities — `hcb trade propose` orders only the units of each line we do not hold
(`skills/execution.md`) — and build the market's cart for the stored quantities.

## Questions
A question about one menu or one portfolio never stops the whole business. Without `--menu`/`--portfolio` it
belongs to your run's object: the open menu while you assemble, fit or execute it — at Execute, once you proposed,
the menu's one portfolio waiting to be placed; at Operate, the one portfolio waiting to be placed (it is put away
when that portfolio ends or expires unplaced). The member sees whether a question holds you or a
trade up. On a question about the open menu ALWAYS say which with `--holds`: `trade` (the menu's trade waits for the
answer: it blinks for the member and is theirs to answer), `robot` (you cannot go on without it: then end your run
with `hcb blocked --reason need_user --explain "…"`) or `nothing` (you go on and no trade waits: the member's agent
may then answer it, unless it names money — an amount, a payment, the cart). A question about what a later menu,
the model or the data should do: `--holds nothing` (you go on) — never leave `--holds` off on an open menu's
question. Without `--holds` the question is the
member's to answer, and it blinks only when its words clearly name the cart, a portfolio or an amount, or act on the
trade (place, skip, approve, size or execute the trade, the cart or P34's picks).
A question of the business's own (no menu or portfolio) that your run asks after it proposed a portfolio holds
every portfolio waiting to be placed, a later menu's too — its card names the portfolio it was asked about once that
one ended ("asked about portfolio #5, which expired"); any other question of the business holds only the portfolios
already waiting when it was asked. When the new portfolio needs a different decision of its own (never its size or
capital: the member sets the portfolio budget and size in the app), ask about it with `--portfolio N` rather than
pointing at the old question.
```bash
hcb ask "Use the weekend catalogue for this menu?" --option Yes --option No            # this run's menu by default
hcb ask "If this fit selects nothing again, which lever should the next menu use?" --option "Keep as-is" \
  --option "Shrink the history" --holds nothing                       # a later menu's choice: you go on
hcb ask "Was portfolio #7 delivered?" --portfolio 7 --option Yes --option "Not yet"
hcb ask 'Highest bid for the Mondo poster lot?' --option '$1,000' --option '$1,500'   # SINGLE quotes: "$1,000" is ",000"
```

## Your plan for the week
The member's **Tasks** page (and each business's Tasks tab) is a timeline: what needs them now, what runs now, then
Today, Tomorrow, This week, Later. Two kinds of entries there are yours to keep current — before every `hcb done`:
- **Your plan** (`hcb plan …`, small and pastel on the page, nothing for the member to do): what YOU will do over
  the next 7 days and when — research a source tomorrow morning, rebuild the features after Tuesday's catalogue
  update, re-check a supplier's prices on Friday. A reasonable plan, not a log: a few items with an estimated start
  (`--when`) and, where you can tell, a duration. Mark one `running` when you start it, `done` or `skipped` when it
  is; move one that slipped (`--when`); remove one that no longer applies.
- **The member's upcoming tasks** (`hcb task upcoming …`, shaded "upcoming"): what the MEMBER will probably have
  to do but that is not required yet — pay a cart after Tuesday's menu, renew an API key before it expires, approve
  a bigger budget once the data shows it — with when you expect it (`--when`) and what will make it needed (`--why`).
  When it becomes required, raise the real task with `--upcoming N` on `hcb checklist add` or `hcb ask`: the
  upcoming one closes, pointing at the task. One that went moot: `hcb task upcoming remove N --why "…"`.

Never repeat what the app plans by itself — the scheduled menus (and, with autopilot off, the portfolio the member
places after each), the collectors' and monitors' turns, the data-status refresh, a retry with new data: `hcb plan
list` shows them under `app`. An upcoming task about a menu or a portfolio (`--menu ID`, `--portfolio N`) closes by
itself only when that menu or portfolio changes after you wrote it: the menu's portfolio waits for the member or the
portfolio is placed (it became that), the menu ends without one or the portfolio is discarded or expires (moot). One
about a portfolio already placed (a delivery to confirm, a payout to collect) stays until you remove it. `--upcoming
N` always writes the real task — also for one that closed meanwhile: it is linked. A time that passed shows the member
"Past due", your next run's instructions list it ("ITS TIME PASSED"), and after two days it is put away: keep the
times honest.
```bash
hcb plan add --title "Research the auction archive as a second history source" --when +1d --duration 2h \
  --why "More labelled outcomes for the slow-moving keys"
hcb plan update 12 --state running                     # started it
hcb plan update 12 --state done                        # finished
hcb task upcoming add --title 'Pay the cart of the Tuesday 06:00 menu (about $1,200)' --when 2026-10-21T07:30Z \
  --why "P34 picked trades on the last three Tuesday menus; the cart is ready about 07:10" --menu 33
hcb checklist add --title 'Open the cart and pay before 08:00 UTC' --link https://example.com/cart --upcoming 7
hcb task upcoming remove 7 --why "The menu was skipped: no cart this week"
hcb plan list                                          # yours, the member's upcoming ones, and the app's own plan
```

## Archived
The member may **archive** the business to give the machine to their other markets (the list's bottom, greyed
out). Nothing runs for it then — no robot, collector, monitor or P34 fit; a fit still running was cancelled, its
open menu and the portfolios not placed expired — and every `hcb` command answers `409 the business is archived`:
stop, there is nothing to finish. Nothing is deleted. When the member unarchives it, your next run's instructions
end with "While you were away: the business was archived" — from when to when, what expired, and the gap in the
data (the collectors did not run meanwhile). Read it first: check the data is current (`hcb context`, `data/`), run
a due collector once if needed, and build the next menu on fresh data, never on the expired one.

## Never
- Add holdings or executions as columns of the P34 tables: the business's own past choices reach P34 only through
  `historically_chosen` (skills/p34-contract.md). `ledger/positions.csv` is kept for a future replay — never
  submitted.
- Loop, sleep or wait inside an Operate pass: one pass, then `hcb done`. A scheduled menu that comes due
  while your pass runs waits for it to end and starts then — a pass that runs on delays the menu, or costs it
  when the next one is due (or nearer than a menu takes to assemble) by then.
- Report an estimate of an unplaced portfolio as a position, or write it into the P34 tables — estimates go only
  through `hcb estimate report` (the history's outcomes come from the labelling methods of `skills/data-build.md`).
