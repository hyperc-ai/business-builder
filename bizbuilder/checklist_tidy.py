"""Keeping the member's checklist to what still applies."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from . import db

ROBOT_WRITERS = ("agent",)
SAME_STEP_RATIO = 0.75

_NUMBER = re.compile(r"[#$€£]?\s?\d[\d.,:/]*")
_DASH = re.compile(r"\s*[-–—]+\s*")
_SPACE = re.compile(r"\s+")


def title_key(title: str | None) -> str:
    t = _NUMBER.sub("#", str(title or "").lower())
    t = _DASH.sub(" - ", t)
    return _SPACE.sub(" ", t).strip(" .;:")


_OPTIONAL = re.compile(r"^\s*(?:optional\s*:\s*|\(optional\)\s*|\[optional\]\s*)", re.I)
_STEP = re.compile(r"^\s*(?:step\s*(\d{1,3})\s*[:.)\-–—]|(\d{1,3})\s*[.):]\s|[^:\n]{0,40}?\b(\d{1,3})\s*/\s*\d{1,3}\s*:)",
                   re.I)
_STOP = frozenset({"your", "the", "a", "an", "and", "or", "to", "of", "for", "in", "on", "with", "it", "its", "this",
                   "that", "these", "own", "any"})
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")


def step_number(title: str | None) -> int | None:
    m = _STEP.match(_OPTIONAL.sub("", str(title or "")))
    return int(next(g for g in m.groups() if g)) if m else None


def _body(title: str | None) -> str:
    t = _OPTIONAL.sub("", str(title or ""))
    m = _STEP.match(t)
    return t[m.end():] if m else t


def step_key(title: str | None) -> str:
    t = _NUMBER.sub(" # ", _body(title).lower().replace("’", "'"))
    t = re.sub(r"'s\b", "", t)
    return " ".join(w for w in re.sub(r"[^a-z0-9#]+", " ", t).split() if w not in _STOP)


def names(title: str | None) -> frozenset[str]:
    out, start = set(), True
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9]*|[:.;!?]", _body(title)):
        w = m.group(0)
        if w in ":.;!?":
            start = True
            continue
        if not start and any(ch.isupper() for ch in w):
            out.add(w.lower())
        start = False
    return frozenset(out)


def same_step(a: str | None, b: str | None) -> bool:
    """Two registration titles that state the same step — one written again in new words (see the module's text)."""
    if not a or not b:
        return False
    na, nb = step_number(a), step_number(b)
    if na is not None and nb is not None and na != nb:
        return False
    if names(a) != names(b):
        return False
    ka, kb = step_key(a), step_key(b)
    return bool(ka and kb) and (ka == kb or SequenceMatcher(None, ka, kb).ratio() >= SAME_STEP_RATIO)


_MONEY_BACK = re.compile(r"\b(?:pay-?outs?|withdraw\w*|redeem\w*|redemptions?|refund\w*|cash(?:\s|-)?out)\b", re.I)


def money_back(title: str | None) -> bool:
    """A step that collects the member's money (a payout, a withdrawal, a redemption, a refund)."""
    return bool(_MONEY_BACK.search(str(title or "")))


_PORTFOLIOS = re.compile(r"\bportfolios?\s+((?:#\s?\d+(?:\s*(?:,|and|&|or)\s*)?)+)", re.I)


def named_portfolios(title: str | None) -> list[int]:
    out: list[int] = []
    for m in _PORTFOLIOS.finditer(str(title or "")):
        for n in re.findall(r"#\s?(\d+)", m.group(1)):
            if int(n) not in out:
                out.append(int(n))
    return out


def unplaced_end(t: dict[str, Any]) -> float | None:
    st = t.get("status")
    if st == "expired":
        meta = t.get("meta")
        meta = meta if isinstance(meta, dict) else (db.jload(meta, {}) or {})
        exp = meta.get("expired") if isinstance(meta, dict) else None
        at = exp.get("at") if isinstance(exp, dict) else None
        return float(at or t.get("updated_at") or 0) or None
    if st == "reverted":
        return float(t.get("reverted_at") or t.get("updated_at") or 0) or None
    if st == "cancelled" and not t.get("committed_at"):
        return float(t.get("closed_at") or t.get("updated_at") or 0) or None
    return None
