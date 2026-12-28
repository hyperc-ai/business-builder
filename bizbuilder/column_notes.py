"""Column notes: what each column the robot made is, and whether its value was known at the decision date."""
from __future__ import annotations

import json
import os
import pathlib
import re
from typing import Any

FILE = "research/column_definitions.json"
MAX_BYTES = 1_048_576
KNOWN = ("at_decision", "fixed", "later", "unsure")
KEYS = ("known", "meaning", "source", "family")
COLUMNS_MAX = 2_000
TEXT_MAX, FAMILY_MAX = 200, 40
TOTAL_MAX = 256 * 1024
SHORTER = (TEXT_MAX, 100, 50, 0)
RAW_MAX = 2_000
SHOWN = 40

WORDS = {
    "new": ("These columns have no note yet. Write one for each in " + FILE + ": `meaning` (one sentence), `known` "
            "(at_decision or fixed only when you checked it, later, else unsure), `source`, `family` "
            "(skills/features.md)."),
    "later": ("These columns are marked `later`: their value is known only after the decision date, so they must not be "
              "features. Take them out with your next change of the columns, not as part of a menu. Change the note only "
              "when you checked that the value was known at the date."),
    "unread": "No note was sent: {why}. Correct the file.",
}
_LOST = re.compile("[\x00\ud800-\udfff]")


def enabled() -> bool:
    """The switch of the feature columns: the notes, the column test and the words about them."""
    return os.environ.get("HCB_FEATURE_COLUMNS", "on").strip().lower() not in ("off", "0", "false", "no")


def read(folder: str | pathlib.Path) -> tuple[dict[str, Any], str]:
    p = pathlib.Path(folder) / FILE
    try:
        if not p.is_file():
            return {}, ""
        with open(p, "rb") as fh:
            return parse(fh.read(MAX_BYTES + 1))
    except OSError as e:
        return {}, f"{FILE} cannot be read ({type(e).__name__})"


def parse(raw: bytes) -> tuple[dict[str, Any], str]:
    """read() of the file's bytes."""
    if len(raw) > MAX_BYTES:
        return {}, f"{FILE} is over {MAX_BYTES // 1024 // 1024} MB"
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as e:
        return {}, f"{FILE} cannot be read ({type(e).__name__})"
    if isinstance(doc, dict) and isinstance(doc.get("columns"), dict):
        doc = doc["columns"]
    if not isinstance(doc, dict):
        return {}, f"{FILE} is not a JSON object of column → \"<file>:<function>\""
    return {str(k): v for k, v in doc.items()}, ""


def _text(v: Any) -> str:
    return " ".join(_LOST.sub("", v[:RAW_MAX]).split()) if isinstance(v, str) else ""


def _note(entry: Any) -> dict[str, str]:
    """One entry's note, {} without one: a text entry names only its function."""
    if not isinstance(entry, dict):
        return {}
    out = {}
    known = entry.get("known")
    if known not in (None, ""):
        word = re.sub(r"[\s-]+", "_", _text(known).lower())
        out["known"] = word if word in KNOWN else "unsure"
    for k in ("meaning", "source", "family"):
        text = _text(entry.get(k))
        if text:
            out[k] = text
    return out


def of(entries: dict[str, Any]) -> dict[str, dict[str, str]]:
    """{column: {known, meaning, source, family — those it has}} of every entry (read, parse) with a note."""
    return {c: n for c, n in ((c, _note(v)) for c, v in entries.items()) if n}


def notes(folder: str | pathlib.Path) -> dict[str, dict[str, str]]:
    """The notes of a business folder."""
    return of(read(folder)[0])


def _names(columns: Any) -> list[str]:
    """Column names from a list of them, or of [name, type] pairs (a kept request's manifest)."""
    return [str(c[0] if isinstance(c, (list, tuple)) else c) for c in columns or [] if c]


def _scrubbed(texts: list[str]) -> list[str]:
    from . import vault
    out = vault.scrub("\n\n".join(texts)).split("\n\n") if texts else []
    return out if len(out) == len(texts) else [vault.scrub(t) for t in texts]


def _cut(note: dict[str, str], most: int) -> dict[str, str]:
    """A note in KEYS' order with its meaning and source cut to `most` characters each; an empty text goes."""
    limit = {"known": None, "meaning": most, "source": most, "family": FAMILY_MAX}
    return {k: t for k, t in ((k, note.get(k, "")[:limit[k]].strip()) for k in KEYS) if t}


def _size(doc: dict) -> int:
    return len(json.dumps(doc))


def payload(b: dict, columns: Any) -> dict[str, dict[str, str]]:
    if not enabled():
        return {}
    try:
        every = notes(b["folder"])
        found = {c: dict(every[c]) for c in [c for c in _names(columns) if c in every][:COLUMNS_MAX]}
        slots = [(n, k) for n in found.values() for k in KEYS[1:] if k in n]
        for (n, k), text in zip(slots, _scrubbed([n[k] for n, k in slots])):
            n[k] = text
        out: dict[str, dict[str, str]] = {}
        for most in SHORTER:
            out = {c: n for c, n in ((c, _cut(n, most)) for c, n in found.items()) if n}
            if _size(out) <= TOTAL_MAX:
                return out
        while out and _size(out) > TOTAL_MAX:
            out = dict(list(out.items())[:len(out) // 2])
        return out
    except Exception:
        return {}


def for_kept(b: dict, kept_at: str | pathlib.Path) -> dict[str, dict[str, str]]:
    try:
        return payload(b, json.loads((pathlib.Path(kept_at) / "manifest.json").read_text()).get("columns"))
    except (OSError, ValueError, AttributeError):
        return {}



def own_columns(b: dict) -> list[str]:
    from . import p34
    out: dict[str, None] = {}
    for table in ("menus", "current_menu"):
        path = p34.table_path(b["folder"], table)
        for name, numeric in (p34.table_columns(path) if path else []):
            if numeric and name not in p34.NOT_FEATURES and not name.startswith("_"):
                out[name] = None
    return list(out)


def built_columns(b: dict) -> set[str] | None:
    from . import db, p34_context, p34_request
    names = _names(p34_context.context_columns(p34_context.ready(b["id"])))
    if names:
        return set(names)
    used = p34_request.in_use(b)
    if used:
        man = p34_request.manifest(b["id"], used.get("rid")) if used.get("rid") else None
        return set(_names((man or {}).get("columns"))) or None
    done = db.q1("SELECT 1 FROM fits WHERE business_id=? AND engine='p34' AND status='done' LIMIT 1", (b["id"],))
    return None if done else set()


def new_without_notes(b: dict) -> list[str]:
    built = built_columns(b)
    if built is None:
        return []
    noted = notes(b["folder"])
    return [c for c in own_columns(b) if c not in built and "known" not in noted.get(c, {})]


def after_validate(b: dict) -> dict | None:
    if not enabled():
        return None
    try:
        out: dict[str, Any] = {}
        entries, why = read(b["folder"])
        if why:
            out["unread"] = WORDS["unread"].format(why=why)
        noted = of(entries)
        for key, cols, word in (("new_without_note", [] if why else new_without_notes(b), "new"),
                                ("marked_later", [c for c in own_columns(b) if noted.get(c, {}).get("known") == "later"],
                                 "later")):
            if cols:
                out[key] = {"columns": cols[:SHOWN], "n": len(cols), "what": WORDS[word]}
        return out or None
    except Exception:
        return None
