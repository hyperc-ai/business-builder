---
description: The risk strategy - which outcomes P34 is sent and how much is bought; what a robot may propose and how
---
# The risk strategy: what P34 is sent, how much is bought

Read the member's `research/RISK.md` and `hcb risk show` before proposing changes.

Match measures similarity. One disappearance needs no probability estimate. Observed-only keeps every
opening, blanks inferred and unclassified outcomes and drops inferred Sales rows.

| Lever | What it does | Looser means |
|---|---|---|
| model confidence (`confidence`) | how sure P34 must be before it picks a deal; empty = P34's own | lower |
| reconstruction on/off (`recon.on`) | whether reconstructed outcomes are sent at all | on |
| admitted signals (`recon.signals`) | which signal families a reconstruction may rest on: `record`, `vanished`, `comps` are standard; `events` and `custom` are admitted by the member | one more family |
| minimum match (`match.min`) | outcomes whose evidence is about a merely similar deal are left blank | lower |
| reference sets (`refs`) | bought or shared history, switched on or off per set | on |
| size rule (`size`) | `min_lot` one lot per line, `times` N lots, `p34` P34's own quantity | larger |

"Leave a method blank" stays on the Data tab (the member's list). The match comes from the score table
(`data/label_scores`, `skills/outcome-paths.md`): you write evidence, the app scores it.

**No lever keeps or drops an outcome by what it says.** There is no strength minimum or range: the strength comes
from each row's verdict, so cutting by it chose rows by their outcome, which P34 forbids. Weak evidence widens your
rule's stated range; it never blanks rows.

P34 refuses a history that is too thin: at least 100 outcomes that share one quantity, on at least 10 menus. Every
change of a lever is **counted first**: what P34 would be sent under it. A change whose count misses those floors is
never applied for a robot and never offered. Only the member can confirm past them.

Counts are of what P34 learns: an unsettled menu (its write-off ahead) is sent, but counted only once
`hcb risk show` → `preview.unsettled.counted` is true.

## Who decides: the mode

- **ask** (the default): what makes the strategy more careful is applied; what loosens it becomes ONE question to
  the member, with your recommendation first. Nothing loosens before their answer.
- **low risk**: nothing is ever loosened and nothing looser is offered. Say what you would have proposed in your
  summary; it is dropped.
- **the app decides** (inside limits the member set): the app applies steps itself, never past the limits and never
  on a lever the member set by hand.

The mode, the limits, the reconstruction switch and the "leave blank" list are the member's alone. A proposal that
names them is refused.

## What a robot may do

- **Read**: `hcb risk show`, `hcb risk schema`, `hcb whoami` (`risk`). Any run.
- **File outcome paths**: `hcb risk paths` at Discover or Collect data (`skills/outcome-paths.md`).
- **Propose**: `hcb risk propose` — only the run “Collect data · Risk strategy” (the supervisor starts it once the
  rest of Collect data is done, when a signal the stage's robot built from was refused as not admitted, or when
  the member asks for an assessment). Every other run says what it would change in its summary; the investigation
  robot names a direction in its report. In that run, a signal that waits for admission is yours to propose: its
  prompt names the family, the paths document and the scored sample.
- **Rebuild**: when the strategy admits a signal that no outcome is built from yet, the app files a business
  change. Its Collect data run builds and scores the outcomes, reports the labels, then says `hcb risk rebuilt
  --note "…"`. **No fit goes out before that word.** A run that began before the strategy changed is refused it:
  end the run, the next one reads the strategy afresh.
- **Never**: change a lever any other way; send a fit to get around a hold; put evidence or scores into
  `data/menus`; buy or install a reference set.

## The proposal: `research/risk.json`

Evidence first, then levers. Name only the levers you would change, each with its reason.

```json
{"summary": "No sold record is published. Rank drops are the one usable signal; they are weak for slow sellers.",
 "evidence": {"realised": "none found", "reconstruction": "rank drops, median match 0.9",
              "reference": "none", "liquidity": "unknown"},
 "levers": {"recon": {"signals": ["comps", "events", "record", "vanished"]},
            "match": {"min": 0.7}, "size": {"rule": "min_lot", "n": null}},
 "reasons": {"recon.signals": "rank drops are the only signal every listing carries",
             "match.min": "a similar listing of another condition is not this deal",
             "size.rule": "nothing is known about how much sells: one lot per line"},
 "alternatives": [{"label": "Without rank drops", "levers": {"recon": {"signals": ["comps", "record", "vanished"]}},
                   "why": "fewer outcomes, none from rank drops"}],
 "transitions": [{"when": "after 20 settled lots", "then": "raise the size rule one step"}],
 "sample": {"file": "research/samples/rank.parquet", "rows": 240, "drawn": "random"},
 "observations": {"sell_liquidity": "unknown"}}
```

- `recon.signals` is the WHOLE list you want admitted (the standard three plus what you add).
- **A signal whose outcomes are not built yet** needs `sample`: scored evidence rows (`menu`, `key`, `qty` of real
  history deals that have no outcome). The app projects from it what P34 would be sent once they are built; the
  arithmetic is kept with the proposal. `drawn`: `random` (a sample of those deals) or `all`.
- **Size**: with the sale liquidity unknown and reconstructed outcomes, the rule is `min_lot`. A larger rule needs
  `reasons["size.rule"]` of 40 characters or more saying why it is safe; else it is dropped.
- **`one_lot: true`** (top level of the document) only where the evidence cannot tell quantities apart: every
  outcome you can reconstruct is of ONE lot, so a history with more quantity options would always show the smallest
  as the best and P34 refuses it (`quantity_not_identified`). The member is asked. Once it is in force (`hcb risk
  show` → `size.one_lot`), build the history AND every current menu with one lot per line (one quantity option:
  the lot). P34 then chooses the lines; the size rule decides the units. Leave it out (or `false`) otherwise.
- `alternatives` (at most 2): a more careful or a looser option the member might prefer.
- `transitions`: when the strategy should move later ("after 20 settled lots"). The app keeps them; it decides.
- `observations`: what you learned about how the market trades (`sell_liquidity`, `market_liquidity`,
  `market_impact`). They are recorded on the instrument; the member's own observations win.

The reply says what happened: `applied` (what made the strategy more careful), `asked` (the question's number —
never wait for the answer), `dropped` (each part not taken, with why: low risk, P34 would refuse it, the size
mapping). `status: "checking"` means the count is still running: end the run, the app finishes by itself.

## The ladder: when P34 selects nothing

The app tries the cheapest step first and one at a time: a lower model confidence (no new history needed), then a
lower minimum match, then a reference set. By the mode it applies the step, asks the member, or does nothing. Each
step is then **followed**: the next menus show whether it helped. A step that did not help after three empty answers
is undone. The ladder never moves how the outcomes are labelled: that moves on evidence only.

Your part is to report honestly. In an investigation, name the direction (`match`, `reference`) only when the evidence
says outcomes are too few, not to make P34 trade.

## The grouping of items into lines

How the venues' items become menu lines is the instrument's (`skills/instrument.md`, "Line items"), but relaxing it
is a loosening the risk strategy governs — `research/RISK.md` and the Risk tab's "Line items" block list it:
- **When**: the history is adequate, yet every deal offers one unit (or none has two labelled quantities) and P34
  cannot learn order sizes — before any fit when an exact product ID or a single-unit rule gives one option a line.
- **What one step is**, in this order: a coarser exact product ID the record already lists (the asset id, then the
  title); a wider limit of a feature rule, up to the record's own "may be widened to"; another rule altogether — a
  robot proposes that one in an investigation (`regroup`, `skills/no-trade.md`) and the member always decides it.
- **The preview decides**, never "P34 trades now": a step that leaves no deal with two quantities is not offered;
  one that leaves fewer than 100 lines a menu, moves most lines to their largest option, or raises the gains
  without more separate sales is never applied by the app — the member is asked with the number.
- **By mode**: the app decides → a coded step that passes the preview is applied, and the first portfolio after it
  waits for the member; ask → ONE question ("Group the items differently" / "Keep the grouping" / "Look into it
  first"); low risk → nothing is applied or asked: the investigation may propose it.
- It costs a rebuild: the three tables are regrouped with `tools/hcb_grouping.py`, every per-item label is discarded
  and recomputed, and the fit is sent again. A step that did not help is undone only on the member's yes, never
  after a portfolio was selected under it, and is never taken again the same way.
- It is tried BEFORE `one_lot` (above): one lot per line gives up order sizes for good, grouping may restore them.
- "How sure the item match" sees a grouping: an exact product ID counts as the same listing, the same product in
  that condition, or the same product (by the kind of id); a feature rule as `group_features`, an embedding rule as
  `group_embedding` (alike texts: weaker) — the less alike a line's items, the lower the match. The kit writes that
  evidence (`data/line_evidence.*`). Your own orders and sales are exact (`own`): the placed items are on file
  (`ledger/placed_lines.csv`).
You never loosen the grouping yourself: `hcb instrument lines set` with a looser rule outside a run that authors
the instrument becomes a proposal for the member.

## The journal rule

`research/RISK.md` lists every change: who, which lever, from what to what, on what evidence, what followed and the
verdict. `hcb risk show` → `failed` names the steps that did not help, were undone, declined or refused.

**Never propose a step that failed the same way.** A step that failed may come back only with new evidence: more
history, a new signal, a reference set, a contradicted method removed. Say that evidence in the reason.

## Commands

```
hcb risk show                                    the strategy, what P34 would be sent, the journal, `failed`, a hold
hcb risk schema                                  the outcome paths document and the proposal: formats and rules
hcb risk paths --file research/outcome_paths.json    file the outcome paths (skills/outcome-paths.md)
hcb risk propose --file research/risk.json       the risk strategy step's proposal (that run only)
hcb risk rebuilt --note "…"                      the outcomes are built again for the strategy (the change's main
                                                 run, Collect data or First menu, after `hcb labels report`)
hcb risk reference search [--query Q]            reference sets on offer
hcb risk reference check --set ID [--version N]  how well a set fits this business (numbers, a verdict)
hcb recon schema                                 an example evidence row per family, the rules
hcb recon score --in F [--out F] [--sample]      score an evidence file: data/label_scores, or a sample
```
