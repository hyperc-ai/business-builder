from __future__ import annotations

import itertools
import re

GATES = ("v3",)
_BLOCK = re.compile(rb"^<!-- hcb:if (\w+) -->\n(.*?)^<!-- hcb:end \1 -->\n", re.S | re.M)


def render(data: bytes, on=()) -> bytes:
    """The skill as a business's copy carries it: the blocks of the gates in `on` kept (without their markers), the others left out."""
    on = set(on)
    return _BLOCK.sub(lambda m: m.group(2) if m.group(1).decode() in on else b"", data)


def variants(data: bytes) -> list[bytes]:
    """Every rendering of a skill — each gate on or off — without repeats (a skill with no block: one)."""
    out = [render(data, {g for g, use in zip(GATES, flags) if use})
           for flags in itertools.product((False, True), repeat=len(GATES))]
    return list(dict.fromkeys(out))
