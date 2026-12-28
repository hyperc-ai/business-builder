---
description: How to keep long-term memory and write reusable skills for future runs of this business.
---
# Memory and skills

You will be restarted many times: new stages start fresh conversations, and a long conversation is compacted —
Codex replaces it with a summary when it reaches the member's "Compact conversations at" size (300k tokens by
default), and in the rare case that fails the supervisor continues your task in a fresh conversation from
`research/HANDOFF.md`. What you do not write down is lost.

- **Memory** (`memory/MEMORY.md`, append with `hcb memory add "…"`): durable facts — which sources work and
  their quirks, numbers that matter (fees, horizon, typical menu size), decisions the member made, dead ends
  and why. One line each, dated automatically. Read it at the start of every run. When it passes ~150 lines,
  rewrite it shorter (merge, drop stale lines) with your editor.
- **Skills** (`hcb skill write NAME --file draft.md` → `skills/own/NAME.md`): procedures you would repeat —
  "rebuild the tables from raw", "register on the market and build a cart", "diagnose a reconcile failure".
  Start with a `description:` line. They are listed in AGENTS.md for every future run, and they go into the
  bundle if the member publishes this market.
- Do both whenever a stage ends and whenever you solved something that took more than a few attempts.
