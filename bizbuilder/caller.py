"""Who is calling — THE rule, for every route that names its caller or decides by it."""
from __future__ import annotations

import re
from typing import Any

MEMBER = "the member"
UNNAMED = "an unnamed agent"
HUB_ROBOT = "your Market Store robot"
NAME_MAX = 40
_NOT_IN_NAME = re.compile(r"[^\w .@()+-]")


def _named(request: Any) -> tuple[str, bool]:
    return _clean(request.headers.get("x-hcb-agent") or "")


def _clean(raw: Any) -> tuple[str, bool]:
    """_named's rule for any name given from outside: (cleaned, holds a credential)."""
    raw = str(raw or "")
    n = _NOT_IN_NAME.sub("", raw).strip()[:NAME_MAX].strip()
    if not n:
        return "", False
    from . import secretscan
    try:
        values = secretscan.own_values()
        return n, bool(secretscan.find(raw, values=values) or secretscan.find(n, values=values))
    except Exception:
        return n, True


def name(request: Any) -> str | None:
    if request is None:
        return None
    n, secret = _named(request)
    return n if n and not secret else None


def says_agent(request: Any) -> bool:
    """Whether the request carries an agent's header at all, whatever stands in it (connections.owner_refusal)."""
    return bool(request.headers.get("x-hcb-agent"))


def clean_name(raw: Any) -> str | None:
    n, secret = _clean(raw)
    return n if n and not secret else None


def hub_robot(name: str | None) -> str:
    return f"{HUB_ROBOT} ({name})" if name else HUB_ROBOT


def _screen(request: Any) -> bool:
    """The member's own page: core.js api()'s marker, or — a tab loaded before the marker — the browser's own `Sec-Fetch-Site: same-origin`."""
    h = request.headers
    return ((h.get("x-hcb-client") or "").strip().lower() == "app"
            or (h.get("sec-fetch-site") or "").strip().lower() == "same-origin")


def of(request: Any) -> dict:
    """Who is calling: {agent, name, label}."""
    if request is None:
        return {"agent": False, "name": None, "label": MEMBER}
    state = getattr(request, "state", None)
    kept = getattr(state, "hcb_caller", None) if state is not None else None
    if kept:
        return dict(kept)
    n, secret = _named(request)
    if n and not secret:
        out = {"agent": True, "name": n, "label": f"your agent ({n})"}
    elif not n and _screen(request):
        out = {"agent": False, "name": None, "label": MEMBER}
    else:
        out = {"agent": True, "name": None, "label": UNNAMED}
    try:
        state.hcb_caller = dict(out)
    except Exception:
        pass
    return out


def label(request: Any) -> str:
    return of(request)["label"]


def is_member(who: str | None) -> bool:
    """Whether a label (`label()`, or one a record kept) is the member's."""
    return who == MEMBER


def acts_for_member(who: str | None) -> bool:
    if not who or who == MEMBER or who == UNNAMED:
        return True
    return (who.startswith("your agent (") and who.endswith(")")) or who.startswith(HUB_ROBOT)


def third_person(who: str | None) -> str:
    if not who or who == MEMBER:
        return MEMBER
    if (who.startswith("your agent (") and who.endswith(")")) or who.startswith(HUB_ROBOT):
        return "the member's " + who[len("your "):]
    if who == UNNAMED:
        return "an agent that did not name itself"
    return who


def role(who: str | None) -> str:
    t = third_person(who)
    return t[4:] if t.startswith("the ") else t[3:] if t.startswith("an ") else t
