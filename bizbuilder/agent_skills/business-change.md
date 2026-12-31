---
description: A business change the member or their agent made - new venues, a new payment or delivery step, a new data source - carried through every stage it touches; what each stage does and how to report it.
---
# A business change: carry it through, do not restart

The member, or the agent they connected (ChatGPT, Claude Code, Codex…), can change what this business does: trade
on more venues, sell somewhere else, pay or ship another way, use another data source, assemble a different menu.
The app records it as **business change #N**, saves the description that comes with it, and sends the business back
to the earliest stage the change touches. Then every stage carries it until the business operates again.

| Kind | The business goes back to | What is redone |
|---|---|---|
| `logistics` | Discover | each venue researched, the scheme recorded again; then the data and the menu |
| `data` | Collect data | collectors, tables, labels; then the menu |
| `menu` | First menu | the menu assembled again and validated |
| `description` | — | nothing: the text is saved; P34 reads it from the next fit |
| `instrument` | Discover (another route) · First menu (other terms) | the market rebuilt for the instrument the member committed (`research/INSTRUMENT.md`): another route — the description, the line item, the scheme, then the data and the menu; other deployment terms on the same route — the line item, the labels and the menu |

Every main run carries "## The business changed — change #N" with what THIS stage must do. `hcb change show` prints
the change again with what the stage still lacks.

## The rule: keep what still holds

A change is not a Rework. Keep every source, collector, table, method and step that still holds; add, remove or
adjust only what the change needs. A venue added later than the others has a shorter history: never back-fill it
with invented rows, and never pad a menu with deals nobody could take there. The history stays biased by design
(`skills/p34-biased-history.md`).

A decision line item or a description you proposed before the member's change started (`logistics`, `data`, `menu`,
`description`) is not applied any more, not even by the member's "Apply" (your answers say so): it could undo the
change. Propose again only what still holds, written for the business as it is now. An `instrument` change leaves
your older proposal open: the text you propose for the new instrument replaces it.

## What each stage does for it

- **Discover** (logistics): research each venue as Discover's steps 2–3 do: deals, outcomes, costs, features,
  history, access, fees, hours and cut-offs. Add it to `research/discovery.md` under `## Change #N`. Research how a
  trade is placed there (`research/execution.md`): accounts, KYC, the order or cart, payment, delivery, payout. Then
  **ask the member** only for what you cannot supply or complete yourself (see below). Then record the scheme again with the new parties (`hcb scheme report --why "change #N: …"`),
  keep the market summary current (`hcb market summary`), and run the applicability design check when the app
  requires it.
- **Collect data**: collectors for each new venue (`hcb collector add`, or extend yours), every venue's rows in the
  SAME tables built the same way (a venue column where it matters; one eligibility rule for all). Give the new
  deals' outcomes by the standard of `skills/data-build.md` (`hcb labels report`), then report the data status
  (`hcb status data`). A removed venue: pause or remove its collectors and keep its history.
- **First menu**: the current menu with every venue's open deals, `hcb p34 validate` until it passes, and the
  pipeline check when the app requires it.
- **Execute**: a pick from a new venue is placed on that venue, through its own cart or checklist steps.
- **Every change stays inside the instrument**: a change of the description, the menu, the data or the venues
  never changes what the business's instrument says (`research/INSTRUMENT.md`, `skills/instrument.md`). When the
  change you carry out — or one you would propose — makes the business do something else (another exit rule,
  another payer, a hold the route does not have), do not reword the description around it: report the discrepancy
  (`hcb instrument discrepancy --about route|terms --what "…"`) and the member decides whether the instrument
  changes or the business follows it.
- **An `instrument` change** (the app files it: the member committed another instrument on the Instrument
  tab, or asked you to replace a route HyperC does not support yet): its own instructions say what each stage
  does — the authoring guide (`hcb instrument guide`) is the procedure, the route in `research/INSTRUMENT.md` the
  directive. Another route enters at Discover; other terms on the same route at First menu — re-record your
  paragraph for them with `hcb instrument set` (the same route), and when H or another time term changed, record
  the scheme's timeline again before you assemble the menu (the exit check needs it). A change that rebuilds the
  business to FOLLOW its recorded instrument (the member's answer to a discrepancy) carries no new instrument: you
  rework what does not implement it, and `hcb instrument set` is refused in it. The member's commentary is
  read as it is now (`hcb change show`, `research/INSTRUMENT.md`), never as it was when the change was filed. A
  member's Rework while such a change waits starts it: the Rework is the rebuild.

## Ask the member for each venue's access

Ask only for a login, key, account or identity detail that you cannot supply or complete yourself, while you go on
with the rest. The exit check of Discover and Collect data waits until each `needs_member` venue is asked about and
each login or key is saved or requested:

- **a login or an API key**: `hcb ask "…" --vault NAME --kind login|api_key --url <its sign-up page>`. The member
  saves it on the Passwords & Keys page, and that answers you. Never ask for a password or a key in the question's
  text. An entry already saved and usable here needs no question (`hcb vault list`).
- **an account to open** (a seller account, a buyer's registration): `hcb register request SITE --url <its sign-up
  page> --why "…" --title "Open a seller account on …"` (`--vault NAME` when you need its login) is one way. Complete
  the sign-up in the browser when you can (then the venue is `added` and needs no question), or the member opens it or
  lets the agent do it. Name the venue in the title.
- **KYC or a licence** (an exchange's verification, a dealer's licence) you cannot complete: a question with options (`hcb ask "…"
  --option …`) or a registration checklist item (`hcb checklist add --category registration --title "Verify your
  account on …" --link <its page>`). Name the venue in it.
- **anything else the member must do there**: the same. The venue is `needs_member` until it is done.

Never collect around a missing login, and never use another venue's account for it.

## How to report each stage

Write `research/change.json`, then `hcb change report --stage <stage> --file research/change.json`:

```json
{"summary": "Researched both venues: Cardmarket has a seller API with 2 years of sold listings; eBay's sold items come from its Browse API (90 days). Scheme step 2 and 5 added.",
 "venues": [
  {"name": "Cardmarket", "status": "added", "access": "api_key", "vault": "cardmarket-api"},
  {"name": "eBay", "status": "needs_member", "access": "account", "asked": [412],
   "why": "selling needs the member's seller account: checklist item #412 asks them to open it"}]}
```

- `venues`: every venue of the change, once each, by its name in the change.
- `status`: one of
  - `added` (it is in the business now; at Discover the scheme must name it, by its site or its name);
  - `removed` (the scheme no longer names it);
  - `changed`;
  - `dropped` (it cannot work: say why);
  - `needs_member` (it waits for the member: say what they must do, and ask them with `hcb ask` or a checklist
    item);
  - `not_applicable` (nothing of this stage concerns it: say why).
- `access` (required at Discover and Collect data for an `added`, `changed` or `needs_member` venue): `public`
  (nothing to open), `api_key`, `login` (both with `vault`: the Vault entry's NAME, never its value) or `account`
  (an account to open, a registration, KYC or a licence). `asked`: the numbers of the questions and checklist items
  you created for it.
- At **Collect data**, an `added` or `changed` venue names its `collectors` (`hcb collector list`), or says `why`
  none is needed (a sell-only venue, another collector covers it).
- Reported, the stage can end. What the exit check of Discover, Collect data and First menu still needs is in the
  reply (`missing`) and in `hcb change show`. A login or key must be requested through the Vault (or
  already saved there), and a `needs_member` venue needs a question or a checklist item about it. An account you
  opened yourself needs neither. Discover also needs the scheme recorded again (for a change with
  venues), Collect data the data status, and First menu a passing `hcb p34 validate`, all since the change began.

The change ends by itself when the business reaches Operate again; the member and their agent see each stage's
report on the Market tab and in the digest. Never put a secret, a cart link or the member's private numbers in a
report.
