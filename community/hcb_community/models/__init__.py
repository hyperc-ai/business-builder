"""The member's own models beside HyperC's (community/DESIGN.md, section 6).

The app speaks to one address, the model router (router.py), whichever model a robot uses. A model of HyperC's goes to
the hub byte for byte. A model of the member's own (`own/<provider id>/<model>`) goes to that provider only, in the
provider's own format (wires/), and nothing of HyperC's goes with it.

  presets.py   the kinds of provider and what each one is known to take
  registry.py  the providers and models the member added (models.json; keys in the vault)
  netguard.py  which addresses may be called, checked again at every connection
  ledger.py    what the member's own models cost, and the daily limit
  gate.py      how many calls run at once at one provider
  wires/       one adapter per wire format: responses, chat, messages
  engine.py    one call to an own model: limit, gate, request, waits and retries, bookkeeping
  troubles.py  what is wrong at a provider now
  render.py    the answer as Responses or Chat Completions, streamed or whole
  chatfront.py a Chat Completions request in the form the engine takes
  router.py    the endpoints the app and Codex call
  discover.py  which models a provider has, and what it says about them
  probe.py     "Test this model"
  api.py       the page's calls"""
from __future__ import annotations


def has_own() -> bool:
    """The member added at least one model of their own."""
    from . import registry
    return bool(registry.entries())


def trouble(model: str) -> dict | None:
    """What keeps the provider behind this own model from answering now: {provider, kind: limit | refused | quota | busy |
    unreachable, words, resume_at: epoch or None}; None when nothing is known to be wrong."""
    from . import registry, troubles
    t = registry.find(model)
    return troubles.of(t) if t else None


def small_model() -> str | None:
    """The member's own model for the in-app robots: the chosen one, else one that may stand in; None without one."""
    from . import registry
    return registry.stand_in()
