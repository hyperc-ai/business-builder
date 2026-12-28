"""Credential vault: API keys, logins and passwords the robots may use."""
from __future__ import annotations

import os
import re
import threading
import time
import urllib.parse
from typing import Any, Callable

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from . import config, db, totp
from . import workflow_schema

db.ensure_column("vault", "origin", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault", "readonly", "INTEGER NOT NULL DEFAULT 0")
db.ensure_column("vault", "shared_by", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault", "group_name", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault", "answers_to", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault_audit", "asked", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault", "saved_at", "REAL NOT NULL DEFAULT 0")
GROUP_ORIGIN = "group:"
REVEAL_ACTIONS = ("revealed in UI",)
SHARED_WORDS = {
    "readonly": "“{name}” was shared with you by {who} via {group} — it is read-only here: {who} changes it in their "
                "own Business Builder, and it goes away here when they stop sharing it (or you leave the group).",
    "reveal": "“{name}” was shared with you by {who} via {group}: it is never shown on screen — your robots use it "
              "(`hcb vault get`, `hcb browser type --vault`). Ask {who} if you need it yourself.",
    "local": "An entry of yours is named “{name}” already.",
}


class ReadOnly(HTTPException, ValueError):

    def __init__(self, words: str):
        super().__init__(403, words)

    def __str__(self) -> str:
        return str(self.detail)


def is_shared(row: dict | None) -> bool:
    return bool(row) and str(row.get("origin") or "").startswith(GROUP_ORIGIN)


def _shared_words(key: str, row: dict) -> str:
    who = "@" + str(row.get("shared_by") or "").lstrip("@") if row.get("shared_by") else "another member"
    return SHARED_WORDS[key].format(name=row["name"], who=who, group=f"“{row.get('group_name') or 'a group'}”")


def _refuse_readonly(row: dict | None) -> None:
    if row and (row.get("readonly") or is_shared(row)):
        raise ReadOnly(_shared_words("readonly", row))

KINDS = ("login", "api_key", "note", "code", "totp")
KIND_WORDS = {"login": "login", "api_key": "API key", "note": "note", "code": "checkout code", "totp": "2FA & Authenticator"}
KIND_CHOICES = [
    {"key": "login", "label": "login", "tip": "A username and a password for a site — the robot logs in with it in "
                                              "its browser, never seeing it"},
    {"key": "api_key", "label": "API key", "tip": "A key or a token for a market's or a data source's API"},
    {"key": "note", "label": "note", "tip": "Something the robot needs that is not a credential (an account id, a "
                                            "region) — or a secret note"},
    {"key": "totp", "label": "2FA & Authenticator",
     "tip": "An authenticator setup key or QR screenshot; robots retrieve current codes, never the master key"},
    {"key": "code", "label": "checkout code", "tip": "A code a market's checkout takes instead of a payment (no money "
                                                     "moves, e.g. a test code) — needs the site's URL; with autopilot "
                                                     "and your consent the robot types it only on that site"}]
PAGE_WORDS = {"title": "Passwords & Keys",
              "subtitle": "The vault: logins, API keys, 2FA authenticators and checkout codes the robots may use for "
                          "registrations, data sources and — with autopilot and your consent — a market's checkout. Encrypted on this "
                          "machine; every read by a robot is logged below. Never store card numbers here — card "
                          "payments stay with you."}
SECRET_MIN = 6
CODE_MIN = 4
CODE_DIGITS_MIN = 6
MASK = "••••"
_SECRET_NOUN = (
    r"(?:api[\s_-]?keys?|secret[\s_-]?keys?|access[\s_-]?(?:keys?|tokens?)|auth(?:entication|orization)?"
    r"[\s_-]?tokens?|bearer[\s_-]?tokens?|api[\s_-]?tokens?|passwords?|passphrases?|passcodes?|credentials?|"
    r"log[\s-]?in details|sign[\s-]?in details|client[\s_-]?secrets?|private[\s_-]?keys?|seed[\s-]?phrase|"
    r"recovery[\s-]?phrase|(?:2fa|totp|authenticator)[\s-]*(?:master[\s-]*|setup[\s-]*)?(?:keys?|seeds?|secrets?)|master[\s-]*keys?)")
MENTIONS_SECRET = re.compile(rf"(?i)\b{_SECRET_NOUN}\b")
ASKS_FOR_SECRET = re.compile(
    r"(?i)(?:\b(?:send|share|provide|paste|give|enter|type|tell|post|forward|supply|reply\s+with|"
    r"what(?:'s|’s|\s+is|\s+are))\b[^.?!\n]{0,60}?|\b(?:need|require)\s+(?:your|the|an?|my)\s+(?:[\w.-]+\s+){0,3}?)"
    rf"\b{_SECRET_NOUN}\b(?![\s-]*protected)"
    r"(?![^.?!\n]{0,30}\byou(?:'ve|’ve|\s+have)?\s+(?:saved|stored|entered|added))")

_fernet: Fernet | None = None


def _f() -> Fernet:
    global _fernet
    if _fernet is None:
        path = config.VAULT_KEY_FILE
        if not path.exists():
            key = Fernet.generate_key()
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(key)
        _fernet = Fernet(path.read_bytes().strip())
    return _fernet


def _enc(s: str) -> bytes:
    return _f().encrypt(s.encode())


def _dec(b: bytes | None) -> str:
    if not b:
        return ""
    try:
        return _f().decrypt(bytes(b)).decode()
    except InvalidToken:
        return ""


def _public(row: dict) -> dict:
    out = {k: row[k] for k in ("id", "name", "kind", "username", "url", "notes", "scope",
                               "created_at", "updated_at", "last_used_at")}
    out["has_secret"] = bool(row.get("secret"))
    out["answers_to"] = aliases_of(row)
    out["saved_at"] = saved_at(row)
    out.update(origin=row.get("origin") or "", readonly=bool(row.get("readonly")),
               shared_by=row.get("shared_by") or "", group_name=row.get("group_name") or "")
    return out


def put(name: str, *, kind: str = "login", username: str = "", secret: str | None = None,
        url: str = "", notes: str = "", scope: str | list | None = "*", answers_to: Any = None) -> dict:
    """Save an entry whole (an empty field erases what it had)."""
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    if kind not in KINDS:
        raise ValueError(f"kind: {' | '.join(KINDS)}")
    existing = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    _refuse_readonly(existing)
    if existing and existing["kind"] != kind and "totp" in (existing["kind"], kind) and not secret:
        raise ValueError("Enter a new secret when changing to or from 2FA & Authenticator.")
    if kind == "totp":
        secret = totp.normalize(secret or (_dec(existing["secret"]) if existing else ""))
    if kind == "code":
        why = check_code(secret if secret not in (None, "") else (_dec(existing["secret"]) if existing else ""), url)
        if why:
            raise ValueError(why)
    scope = normalize_scope(scope if scope not in (None, "", []) else "*")
    aliases = aliases_of(existing) if answers_to is None and existing else normalize_aliases(answers_to or [], name)
    if aliases and (name.startswith("__") or kind == "code"):
        if answers_to is None:
            aliases = []
        else:
            raise ValueError(ALIAS_WORDS["code"] if kind == "code" else ALIAS_WORDS["internal"])
    why = alias_conflict(name, aliases, scope)
    if why:
        raise ValueError(why)
    fields: dict[str, Any] = {"kind": kind, "username": username, "url": url, "notes": notes,
                              "scope": scope, "answers_to": ",".join(aliases), "updated_at": db.now(),
                              "saved_at": db.now()}
    if secret is not None and secret != "":
        fields["secret"] = _enc(secret)
    if existing:
        db.update("vault", "name", name, fields)
    else:
        fields.update({"name": name, "created_at": db.now()})
        db.insert("vault", fields)
    _known["at"] = 0.0
    _key_changed(name)
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def _key_changed(name: str) -> None:
    """The cloud browser's key (an internal entry) changed: it reads it again at once (its masks too)."""
    if name == "__browser_use_key":
        from . import cloud_browser
        cloud_browser.key_changed()
    elif name == "__p34_key":
        try:
            from . import browser_link
            browser_link.discovery_changed()
        except Exception:
            pass


def check_code(value: str | None, url: str | None) -> str | None:
    from . import browser
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I) or not browser.host_of(u):
        return ("A checkout code needs the URL of the site whose checkout takes it (https://…): the robot types it "
                "only there.")
    v = str(value or "").strip()
    if not v:
        return "A checkout code needs the code itself (Password / key / secret)."
    if len(v) < CODE_MIN or (v.isdigit() and len(v) < CODE_DIGITS_MIN):
        return (f"That code is too short to keep out of the robots' console: at least {CODE_MIN} characters, or "
                f"{CODE_DIGITS_MIN} digits when it is only digits.")
    return None


def set_url(name: str, url: str) -> dict | None:
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not row:
        return None
    _refuse_readonly(row)
    db.update("vault", "name", name, {"url": url, "updated_at": db.now(), "saved_at": db.now()})
    _known["at"] = 0.0
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def delete(name: str) -> None:
    _refuse_readonly(db.q1("SELECT * FROM vault WHERE name=?", (name,)))
    db.x("DELETE FROM vault WHERE name=?", (name,))
    _known["at"] = 0.0
    _key_changed(name)


def put_shared(name: str, *, kind: str, username: str = "", secret: str = "", url: str = "", notes: str = "",
               origin: str, shared_by: str = "", group_name: str = "") -> dict:
    """The group vault's own writer (group_vault.py — never a route): a read-only entry opened from a group share, usable by every business (scope `*`)."""
    name = name.strip()
    if not name or name.startswith("__") or kind not in KINDS or kind == "code" \
            or not origin.startswith(GROUP_ORIGIN):
        raise ValueError("not a group-shared entry")
    existing = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if existing and not is_shared(existing):
        raise ValueError(SHARED_WORDS["local"].format(name=name))
    if kind == "totp":
        secret = totp.normalize(secret)
    fields: dict[str, Any] = {"kind": kind, "username": username, "url": url, "notes": notes,
                              "secret": _enc(secret) if secret else None, "origin": origin, "readonly": 1,
                              "shared_by": shared_by, "group_name": group_name, "updated_at": db.now(),
                              "saved_at": db.now()}
    if existing:
        db.update("vault", "name", name, fields)
    else:
        fields.update({"name": name, "scope": "*", "created_at": db.now()})
        db.insert("vault", fields)
    _known["at"] = 0.0
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def delete_shared(name: str) -> bool:
    """The group vault's own removal (a share revoked, or gone at the hub): only a group-shared row."""
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not is_shared(row):
        return False
    db.x("DELETE FROM vault WHERE name=?", (name,))
    _known["at"] = 0.0
    return True


def list_entries(include_internal: bool = False, business_id: str | None = None) -> list[dict]:
    rows = db.q("SELECT * FROM vault ORDER BY name")
    hidden = _shadowed(business_id, rows) if business_id else set()
    out = []
    for r in rows:
        if r["name"].startswith("__") and not include_internal:
            continue
        if business_id and (not _in_scope(r, business_id) or r["name"] in hidden):
            continue
        out.append(_public(r))
    return out


def get(name: str, *, business_id: str | None = None, run_id: str | None = None,
        action: str = "read") -> dict | None:
    """The entry with its value (audited), or None."""
    r = resolve(name, business_id)
    row = r["row"]
    if not row:
        return None
    if business_id and not _in_scope(row, business_id):
        return None
    if action in REVEAL_ACTIONS and is_shared(row):
        raise ReadOnly(_shared_words("reveal", row))
    real = row["name"]
    if real.startswith("__") and real != name:
        return None
    db.x("UPDATE vault SET last_used_at=? WHERE name=?", (db.now(), real))
    db.insert("vault_audit", {"ts": db.now(), "name": real, "action": action,
                              "business_id": business_id, "run_id": run_id,
                              **({"asked": name} if real != name else {})})
    out = _public(row)
    if real != name:
        out["asked"] = name
    if row["kind"] == "totp":
        out.update(totp.current(_dec(row["secret"])))
        with _known_lock:
            now = time.time()
            _generated.update({out["secret"]: now + 300})
            for code, until in list(_generated.items()):
                if until < now:
                    del _generated[code]
    else:
        out["secret"] = _dec(row["secret"])
    return out


def secret(name: str) -> str:
    row = db.q1("SELECT secret FROM vault WHERE name=?", (name,))
    return _dec(row["secret"]) if row else ""


def audit(limit: int = 100) -> list[dict]:
    return db.q("SELECT * FROM vault_audit ORDER BY id DESC LIMIT ?", (limit,))


BOT_SCOPE = "bot"
BOT_LABEL = "HyperC Bot"


def _in_scope(row: dict, business_id: str | None) -> bool:
    """Whether `business_id`'s robots may read the entry (no id: the member's own reads — every entry)."""
    if not business_id:
        return True
    scope = row.get("scope") if isinstance(row, dict) else row["scope"]
    if scope in ("*", "", None):
        return True
    return str(business_id) in [x.strip() for x in str(scope).split(",")]



SCOPE_ALL = "*"
_SCOPE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
SCOPE_WORDS = {
    "none": "Tick at least one business under “Usable by”, or “All businesses”.",
    "bad": "“Usable by” takes the businesses' ids (or * for all businesses).",
}
ALIAS_MAX = 8
ALIAS_LEN = 80
ALIAS_WORDS = {
    "internal": "The app's own entries answer to no other name.",
    "code": "A checkout code answers to no other name: only the pay robot types it, on its own site.",
    "app": "“{a}”: names starting with __ are the app's own.",
    "long": f"“{{a}}”: a name the robots ask for is at most {ALIAS_LEN} characters.",
    "many": f"At most {ALIAS_MAX} other names per entry.",
    "twin": ("“{other}” answers to “{a}” too, and both are usable by {who} — a robot there could not tell which one "
             "to read. Untick {who} on one of them (its “Usable by”), or give one of them another name."),
    "chain": ("“{other}” answers to “{a}”, and “{a}” is an entry that answers to other names itself — a robot would "
              "be sent from one entry to another. Use the entry's own name, or remove its other names first."),
    "chained": ("“{other}” answers to “{name}” for {who}: an entry the robots there reach by another name cannot "
                "answer to names itself. Add these names to “{other}” instead, or remove “{name}” from it first."),
    "shadow": ("“{a}” is an entry ticked for {who} — “{name}” answering to “{a}” would replace it there. Untick {who} "
               "on one of them first (its “Usable by”)."),
    "shadowed": ("“{other}” answers to “{name}” for {who} — its robots there read that one, never this. Untick {who} on "
                 "one of them first (its “Usable by”)."),
    "comma": "“{a}”: a name the robots ask for has no commas or line breaks.",
}


def is_all(scope: str | None) -> bool:
    return (scope or "").strip() in ("*", "")


def scope_ids(scope: str | None) -> list[str]:
    return [] if is_all(scope) else [x.strip() for x in (scope or "").split(",") if x.strip()]


def normalize_scope(value: Any) -> str:
    if value is None:
        raise ValueError(SCOPE_WORDS["none"])
    items = list(value) if isinstance(value, (list, tuple, set)) else str(value).split(",")
    ids: list[str] = []
    for x in items:
        if not isinstance(x, str):
            raise ValueError(SCOPE_WORDS["bad"])
        s = x.strip()
        if not s:
            continue
        if s == SCOPE_ALL:
            return SCOPE_ALL
        if not _SCOPE_ID.match(s):
            raise ValueError(SCOPE_WORDS["bad"])
        if s not in ids:
            ids.append(s)
    if not ids:
        raise ValueError(SCOPE_WORDS["none"])
    return ",".join(ids)


def aliases_of(row: dict | None) -> list[str]:
    return [x.strip() for x in str((row or {}).get("answers_to") or "").split(",") if x.strip()]


def normalize_aliases(value: Any, name: str) -> list[str]:
    """The names an entry is to answer to, from a list or a comma (or line) separated string: trimmed, repeats and its own name dropped."""
    items = list(value) if isinstance(value, (list, tuple, set)) else re.split(r"[,\n]", str(value or ""))
    out: list[str] = []
    for x in items:
        a = str(x).strip()
        if not a or a == name:
            continue
        if "," in a or "\n" in a or "\r" in a:
            raise ValueError(ALIAS_WORDS["comma"].format(a=a[:40]))
        if a.startswith("__"):
            raise ValueError(ALIAS_WORDS["app"].format(a=a))
        if len(a) > ALIAS_LEN:
            raise ValueError(ALIAS_WORDS["long"].format(a=a[:40] + "…"))
        if a not in out:
            out.append(a)
    if len(out) > ALIAS_MAX:
        raise ValueError(ALIAS_WORDS["many"])
    return out


def _overlap(a: str | None, b: str | None) -> list[str] | None:
    if is_all(a) and is_all(b):
        return []
    if is_all(a) or is_all(b):
        return scope_ids(b if is_all(a) else a) or None
    both = [x for x in scope_ids(a) if x in set(scope_ids(b))]
    return both or None


def _who(ids: list[str]) -> str:
    if not ids:
        return "every business"
    names = [f"“{(db.business(x) or {}).get('name') or x}”" for x in ids[:3]]
    return ", ".join(names) + (f" and {len(ids) - 3} more" if len(ids) > 3 else "")


def alias_conflict(name: str, aliases: list[str], scope: str, rows: list[dict] | None = None) -> str | None:
    rows = rows if rows is not None else db.q("SELECT name, kind, scope, answers_to FROM vault")
    others = [r for r in rows if r["name"] != name and not r["name"].startswith("__")]
    by = {r["name"]: r for r in others}
    for a in aliases:
        if a in by:
            both = _overlap(scope, by[a]["scope"])
            if both is not None and aliases_of(by[a]):
                return ALIAS_WORDS["chain"].format(other=name, a=a)
            if both is not None and not is_all(by[a]["scope"]):
                return ALIAS_WORDS["shadow"].format(name=name, a=a, who=_who(both))
        for r in others:
            if a in aliases_of(r):
                both = _overlap(scope, r["scope"])
                if both is not None:
                    return ALIAS_WORDS["twin"].format(other=r["name"], a=a, who=_who(both))
    for r in others:
        if name in aliases_of(r):
            both = _overlap(scope, r["scope"])
            if both is None:
                continue
            if aliases:
                return ALIAS_WORDS["chained"].format(other=r["name"], name=name, who=_who(both))
            if not is_all(scope):
                return ALIAS_WORDS["shadowed"].format(other=r["name"], name=name, who=_who(both))
    return None


def _answering(name: str, business_id: str, rows: list[dict]) -> list[dict]:
    """The entries this business may use that answer to NAME (never an internal entry or a checkout code)."""
    return [r for r in rows if r["name"] != name and not r["name"].startswith("__") and r.get("kind") != "code"
            and name in aliases_of(r) and _in_scope(r, business_id)]


def resolve(name: str, business_id: str | None, rows: list[dict] | None = None) -> dict:
    name = name or ""
    if not business_id or not name or name.startswith("__"):
        row = db.q1("SELECT * FROM vault WHERE name=?", (name,)) if name else None
        return {"name": name, "row": row, "via": "", "candidates": []}
    rows = rows if rows is not None else db.q("SELECT * FROM vault")
    cands = _answering(name, business_id, rows)
    if len(cands) == 1:
        return {"name": cands[0]["name"], "row": cands[0], "via": "alias", "candidates": [cands[0]["name"]]}
    if cands:
        return {"name": name, "row": None, "via": "ambiguous", "candidates": sorted(r["name"] for r in cands)}
    row = next((r for r in rows if r["name"] == name), None)
    return {"name": name, "row": row, "via": "", "candidates": []}


def _shadowed(business_id: str, rows: list[dict]) -> set[str]:
    """Names hidden from this business's robots: the entry of a name another entry it may use answers to (it reads that one instead), and every entry of a name two of them answer to (fail closed)."""
    by: dict[str, list[str]] = {}
    for r in rows:
        if not r["name"].startswith("__") and r.get("kind") != "code" and _in_scope(r, business_id):
            for a in aliases_of(r):
                if a != r["name"]:
                    by.setdefault(a, []).append(r["name"])
    out: set[str] = set()
    for a, names in by.items():
        out.add(a)
        if len(names) > 1:
            out.update(names)
    return out


def robot_entries(business_id: str) -> list[dict]:
    ents = list_entries(business_id=business_id)
    keep = ("name", "kind", "username", "url", "notes", "has_secret")
    out = [{k: e[k] for k in keep} for e in ents]
    have = {e["name"] for e in ents}
    for e in ents:
        for a in e.get("answers_to") or []:
            if a not in have:
                have.add(a)
                out.append({**{k: e[k] for k in keep}, "name": a, "uses": e["name"]})
    return out


def usable_names(business_id: str) -> list[str]:
    """Every name a robot of this business can read (robot_entries' names: entries and the names they answer to)."""
    return [e["name"] for e in robot_entries(business_id)]


def saved_at(row: dict | None) -> float:
    """When the entry's value was last saved (its `saved_at`; a row from before that column: its `updated_at`)."""
    r = row or {}
    return float(r.get("saved_at") or r.get("updated_at") or 0)


def set_scope(name: str, scope: Any) -> dict | None:
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not row:
        return None
    if name.startswith("__"):
        raise ValueError(ALIAS_WORDS["internal"])
    new = normalize_scope(scope)
    why = alias_conflict(name, aliases_of(row), new)
    if why:
        raise ValueError(why)
    db.update("vault", "name", name, {"scope": new, "updated_at": db.now(), "saved_at": saved_at(row)})
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def extend(name: str, *, business_id: str | None = None, alias: str | None = None) -> dict | None:
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not row:
        return None
    if name.startswith("__"):
        raise ValueError(ALIAS_WORDS["internal"])
    scope = row["scope"]
    if business_id and not is_all(scope) and business_id not in scope_ids(scope):
        scope = normalize_scope([*scope_ids(scope), business_id])
    names = aliases_of(row)
    if alias:
        if row["kind"] == "code":
            raise ValueError(ALIAS_WORDS["code"])
        if is_shared(row):
            _refuse_readonly(row)
        names = normalize_aliases([*names, alias], name)
    why = alias_conflict(name, names, scope)
    if why:
        raise ValueError(why)
    db.update("vault", "name", name, {"scope": scope, "answers_to": ",".join(names), "updated_at": db.now(),
                                      "saved_at": saved_at(row)})
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def copy_scope(src: str, dst: str) -> list[str]:
    out = []
    for r in db.q("SELECT name, scope FROM vault"):
        ids = scope_ids(r["scope"])
        if src in ids and dst not in ids:
            db.update("vault", "name", r["name"], {"scope": ",".join([*ids, dst])})
            out.append(r["name"])
    return out


def forget_business(bid: str) -> None:
    for r in db.q("SELECT name, scope FROM vault"):
        ids = scope_ids(r["scope"])
        if bid in ids and len(ids) > 1:
            db.update("vault", "name", r["name"], {"scope": ",".join(x for x in ids if x != bid)})



KNOWN_TTL = 300
_known: dict[str, Any] = {"at": 0.0, "values": []}
_known_lock = threading.Lock()
_generated: dict[str, float] = {}


def known_values() -> list[str]:
    with _known_lock:
        if _known["at"] and time.time() - _known["at"] < KNOWN_TTL:
            return sorted(set(_known["values"]) | {v for v, until in _generated.items() if until > time.time()}, key=len, reverse=True)
    try:
        rows = db.q("SELECT name, kind, secret FROM vault")
        vals = sorted({v.strip() for v, k in ((_dec(r["secret"]), r["kind"]) for r in rows
                                             if not r["name"].startswith("__")
                                             or r["name"].startswith("__ugs_secret_"))
                       if v and (len(v.strip()) >= SECRET_MIN or (k == "code" and v.strip()))}, key=len, reverse=True)
        seeds = set()
        for r in rows:
            if r["kind"] == "totp":
                try:
                    seeds.add(totp.parse(_dec(r["secret"]))["seed"])
                except ValueError:
                    pass
        vals = sorted(set(vals) | seeds, key=len, reverse=True)
        codes = sorted({_dec(r["secret"]).strip() for r in rows if r["kind"] == "code" and not r["name"].startswith("__")}
                       - {""}, key=len, reverse=True)
    except Exception:
        return []
    with _known_lock:
        _known.update(at=time.time(), values=vals, codes=codes)
        return sorted(set(vals) | {v for v, until in _generated.items() if until > time.time()}, key=len, reverse=True)


def code_values() -> list[str]:
    """The stored checkout codes (kind `code`), longest first — masked everywhere whatever their length (support._secret_values, contract._secrets take them too)."""
    known_values()
    with _known_lock:
        return list(_known.get("codes") or [])


def _known_re(s: str) -> re.Pattern:
    if len(s) < SECRET_MIN:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])")
    if len(s) >= 16 or not (s.isalpha() or s.isdigit()):
        return re.compile(re.escape(s))
    edge = r"\d" if s.isdigit() else r"\w"
    return re.compile(rf"(?<!{edge}){re.escape(s)}(?!{edge})")


def _cloud_values() -> list[str]:
    try:
        from . import cloud_browser
        return [v for v in cloud_browser.secret_values() if len(v) >= SECRET_MIN]
    except Exception:
        return []


_ENC_CACHE: dict[str, tuple[re.Pattern, str] | None] = {}


def _encoded_re(s: str) -> tuple[re.Pattern, str] | None:
    if s in _ENC_CACHE:
        return _ENC_CACHE[s]
    if all(c.isascii() and c.isalnum() for c in s):
        pat = None
    else:
        parts = []
        for ch in s:
            if ch.isascii() and ch.isalnum():
                parts.append(ch)
                continue
            alts = [re.escape(ch), "(?i:" + "".join(f"%{b:02X}" for b in ch.encode("utf-8")) + ")"]
            if ch == " ":
                alts.append(r"\+")
            parts.append("(?:" + "|".join(alts) + ")")
        body = "".join(parts)
        probe = max(re.findall(r"[A-Za-z0-9]+", s) or [""], key=len)
        pat = (re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])" if len(s) < SECRET_MIN else body), probe)
    if len(_ENC_CACHE) > 512:
        _ENC_CACHE.clear()
    _ENC_CACHE[s] = pat
    return pat


def _redact(text: str, mask: str, cloud: list[str]) -> str:
    for s in cloud:
        if s and s in text:
            text = text.replace(s, mask)
    for s in known_values():
        if s in text:
            text = _known_re(s).sub(mask, text)
        if "%" in text or "+" in text:
            enc = _encoded_re(s)
            if enc is not None and enc[1] in text:
                text = enc[0].sub(mask, text)
    return text


def redact(text: str, mask: str = MASK) -> str:
    if not text or not isinstance(text, str):
        return text
    return _redact(text, mask, _cloud_values())


def redact_deep(v: Any, mask: str = MASK, _cloud: list[str] | None = None) -> Any:
    """`redact` through a JSON-like value (a browser `eval` result, a page's text, a tab's URL)."""
    cloud = _cloud_values() if _cloud is None else _cloud
    if isinstance(v, str):
        return _redact(v, mask, cloud) if v else v
    if isinstance(v, list):
        return [redact_deep(x, mask, cloud) for x in v]
    if isinstance(v, dict):
        return {k: redact_deep(x, mask, cloud) for k, x in v.items()}
    return v


def contains_known(text: str) -> bool:
    """Whether `text` holds a stored value (a robot typing or evaluating a password it read)."""
    return bool(text) and isinstance(text, str) and any(s in text and _known_re(s).search(text)
                                                        for s in known_values())


def looks_like_key(text: str) -> bool:
    from .terminal import SECRET_RE
    return bool(text) and bool(SECRET_RE.search(text))


def scrub(text: str) -> str:
    """What the console may show of a robot's command, output or message: keys and tokens by their shape (terminal.scrub_text) and every value stored in the vault."""
    from .terminal import scrub_text
    return redact(scrub_text(text))



ACTION_LABEL = "Enter it in the Vault"
LEGACY_TITLE = "Add credentials “{}” to the vault"
_PRESS = "Press **Enter it in the Vault**"


def _pct(s: str) -> str:
    """Percent-encode all but [A-Za-z0-9_.-]: the link passes both agent_api._TASK_URL and core.js safeUrl."""
    return urllib.parse.quote(str(s), safe="").replace("~", "%7E")


def link(name: str, kind: str, business_id: str | None, task_id: int | None = None, replace: bool = False,
         url: str = "") -> str:
    """The Vault page with the entry's name, kind and business filled in (app.js renderVault)."""
    out = f"#/vault?add={_pct(name)}&kind={_pct(kind if kind in KINDS else 'api_key')}"
    if business_id:
        out += f"&for={_pct(business_id)}"
    if task_id:
        out += f"&task={int(task_id)}"
    if replace:
        out += "&replace=1"
    if url and re.match(r"^https?://\S+$", str(url), re.I):
        out += f"&url={_pct(url)}"
    return out


def guess_kind(name: str, why: str = "") -> str:
    """A request that does not say its kind: a login when its words speak of one, else an API key."""
    if re.search(r"(?i)\b(?:2fa|totp|authenticator)\b", f"{name} {why}"):
        return "totp"
    return "login" if re.search(r"(?i)log[\s-]?in|sign[\s-]?in|password|account|username|e-?mail",
                                f"{name} {why}") else "api_key"


def _fill(kind: str) -> str:
    return {"totp": "paste the authenticator setup key or setup link into **Password / key / secret**, or choose **Import QR image**",
            "login": "fill **Username / login** and **Password / key / secret**",
            "code": "put the code into **Password / key / secret** and the site's address into **URL**",
            "note": "write it into **Password / key / secret** (or **Notes for the robot** when it is not secret)"
            }.get(kind, "paste the key into **Password / key / secret**")


def request_title(name: str, kind: str, replace: bool = False) -> str:
    return f"Enter {'a new' if replace else 'the'} {KIND_WORDS.get(kind, 'credential')} “{name}” in the Vault"


def request_body(name: str, kind: str, why: str = "", signup: str = "", replace: bool = False) -> str:
    """A request's text for the member: the robot's reason, then where to enter it (never in an answer)."""
    where = (f"{_PRESS}: the Vault page opens with the name “{name}” filled in — {_fill(kind)}, then **Save**. "
             "The robot reads it from there and continues by itself; the value is never shown in its console.")
    if replace:
        where = (f"The robot says the saved {KIND_WORDS.get(kind, 'credential')} “{name}” does not work (refused or "
                 f"expired). {where.replace(_fill(kind), 'enter the new one: ' + _fill(kind), 1)}")
    if signup:
        where += f"\n\nNo {KIND_WORDS.get(kind, 'credential')} yet? The link below opens the site where you create it."
    return f"{why.strip()}\n\n{where}" if why and why.strip() else where


def signup_link(url: str) -> dict:
    return {"title": "Sign up / get the key", "url": url}


def _task_kind(t: dict) -> str:
    k = _vault_query(t).get("kind", "")
    return k if k in KINDS else ""


def _vault_query(t: dict) -> dict:
    """The query of a request's Vault link (its kind, whether it asks for a new value)."""
    for l in db.jload(t.get("links"), []) if isinstance(t.get("links"), str) else (t.get("links") or []):
        u = str((l or {}).get("url") or "") if isinstance(l, dict) else ""
        if u.startswith("#/vault?"):
            return {k: v[0] for k, v in urllib.parse.parse_qs(u.split("?", 1)[1]).items() if v}
    return {}


def is_replace(t: dict) -> bool:
    """A request for a NEW value of an entry the robot says does not work (`--replace`; in its Vault link)."""
    return bool(t.get("replace")) or _vault_query(t).get("replace") == "1"


def _signup(t: dict) -> str:
    links = db.jload(t.get("links"), []) if isinstance(t.get("links"), str) else (t.get("links") or [])
    for l in links:
        u = str((l or {}).get("url") or "") if isinstance(l, dict) else ""
        if re.match(r"^https?://\S+$", u, re.I):
            return u
    u = str(t.get("url") or "").strip()
    if re.match(r"^https?://\S+$", u, re.I):
        return u
    u = _site_of(t)
    return u


def _site_of(t: dict) -> str:
    u = str(_vault_query(t).get("url") or "").strip()
    return u if re.match(r"^https?://\S+$", u, re.I) else ""


def _has_value(row: dict) -> bool:
    return bool(row.get("secret")) or (row.get("kind") == "note" and bool(row.get("notes")))


def _has_any(row: dict) -> bool:
    return bool(row.get("secret") or row.get("username") or row.get("notes"))


def _state_of(r: dict, business_id: str | None) -> str:
    """entry_state of a resolve() result."""
    if r["via"] == "ambiguous":
        return "ambiguous"
    row = r["row"]
    if not row:
        return "missing"
    if not _in_scope(row, business_id):
        return "other scope"
    return "saved" if _has_value(row) else "empty"


def entry_state(name: str, business_id: str | None) -> str:
    return _state_of(resolve(name, business_id), business_id) if name else "missing"


def _stale(row: dict | None, t: dict) -> bool:
    """A request for a new value (`--replace`) whose entry's value was not saved since it was made (saved_at: a tick on who may use it is no new value)."""
    return bool(row) and is_replace(t) and saved_at(row) <= float(t.get("created_at") or 0)


def request_state(t: dict) -> str:
    name = str(t.get("vault_name") or "")
    r = resolve(name, t.get("business_id")) if name else {"via": "", "row": None}
    state = _state_of(r, t.get("business_id")) if name else "missing"
    if state == "saved" and _stale(r["row"], t):
        return "to replace"
    return state


def met(name: str, business_id: str | None) -> dict | None:
    if not name or name.startswith("__"):
        return None
    row = resolve(name, business_id)["row"]
    if not row or row["name"].startswith("__") or not _in_scope(row, business_id) or not _has_value(row):
        return None
    return _public(row)


def _stored(row: dict) -> str:
    parts = [w for k, w in (("username", "username"), ("secret", "secret"), ("url", "url"), ("notes", "notes"))
             if row.get(k) or (k == "secret" and row.get("has_secret"))]
    return ", ".join(parts) or "nothing"


def _how(name: str, row: dict) -> str:
    has_secret = bool(row.get("secret") or row.get("has_secret"))
    if not has_secret and row.get("notes") and row.get("kind") != "login":
        return f"Read it with `hcb vault get \"{name}\" --field notes`."
    if row.get("kind") == "login" and not has_secret:
        return (f"It has no password: `hcb browser open` the site and check whether you are logged in already; if "
                f"not, type the username with `hcb browser type SELECTOR --vault \"{name}\" --field username` and hand "
                "the rest to the member (`hcb browser handoff`).")
    if row.get("kind") == "login":
        return (f"Log in with `hcb browser type SELECTOR --vault \"{name}\" --field username` and `hcb browser type "
                f"SELECTOR --vault \"{name}\"` — never `vault get` and paste it.")
    if row.get("kind") == "totp":
        return (f"Get current authenticator digits with `hcb vault get \"{name}\" --field secret` just before use, "
                f"or type them with `hcb browser type SELECTOR --vault \"{name}\"`. The master key is never returned. "
                "Codes expire; retrieve a fresh code instead of requesting a replacement key.")
    if row.get("kind") == "code":
        return (f"A checkout code: only the app's pay robot types it, on its own site (`hcb browser type SELECTOR "
                f"--vault \"{name}\"`) — `hcb vault get` never returns it.")
    return f"Read it with `hcb vault get \"{name}\" --field secret` inside the process that needs it — never print it."


def answer_text(name: str, row: dict) -> str:
    """The answer a vault question gets when the member saves the entry: where to read it — never the value."""
    real = str(row.get("name") or name)
    where = f"“{name}”" if real == name else f"“{real}” — your business reads it as “{name}”"
    return f"Stored in the vault as {where} (stored: {_stored(row)}). {_how(name, row)}"


def robot_note_exists(name: str, row: dict) -> str:
    return (f"“{name}” is already in the vault (stored: {_stored(row)}) — nothing was added for the member. "
            + _how(name, row) + f" Refused or expired (\"invalid credentials\", a 401)? Ask for a new value: `hcb ask "
            f"\"…\" --vault \"{name}\" --replace` (then `hcb blocked --reason need_user`), or `hcb vault request "
            f"\"{name}\" --replace --why \"…\"` when you can work on meanwhile.")


REQUEST_WORDS = {
    "alias": "“{biz}”'s robots read “{name}” from “{real}” (it answers to “{name}” for this business). ",
    "ambiguous": ("Two entries answer to “{name}” for “{biz}”: {cands} — its robots read neither. Untick “{biz}” on "
                  "one of them (its “Usable by”), and they read the other."),
    "other": ("“{name}” is saved, but only for {others}. The same account for “{biz}”? Press “{same}” — its “Usable "
              "by” adds “{biz}” (the others keep it). Another account? Save “{biz}”'s own below: its robots asking "
              "for “{name}” then get that one."),
    "other_code": ("“{name}” is saved, but only for {others}. The same code for “{biz}”? Press “{same}” — its “Usable "
                   "by” adds “{biz}” (the others keep it)."),
    "same": "Let “{biz}” use it too",
    "same_tip": "The same account: “{biz}” is added to the entry's “Usable by” — the businesses that use it keep it",
    "own": "Fill in “{biz}”'s own instead",
    "own_tip": ("Another account: a new entry only “{biz}” may use, answering to “{name}” — its robots read that "
                "one when they ask for “{name}”"),
    "use": "Or use an entry you saved already:",
    "use_button": "Use it for “{biz}”",
    "use_tip": ("That entry answers to “{name}” from now on (for every business it is usable by) and “{biz}” may use "
                "it — the robot reads it by “{name}”"),
}
USE_OPTIONS_MAX = 40


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-")[:30] or "own"


def own_name(name: str, biz: str) -> str:
    base = f"{name}-{_slug(biz)}"
    taken = {r["name"] for r in db.q("SELECT name FROM vault")}
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


def _use_options(name: str, kind: str, bid: str, site: str, rows: list[dict]) -> list[dict]:
    from . import browser
    host = browser.host_of(site)
    used_as = {a for r in rows for a in aliases_of(r)}
    out = [r for r in rows if r["name"] != name and not r["name"].startswith("__") and r.get("kind") == kind
           and kind != "code" and not is_shared(r) and r["name"] not in used_as
           and alias_conflict(r["name"], [*aliases_of(r), name],
                              r["scope"] if is_all(r["scope"]) or bid in scope_ids(r["scope"])
                              else ",".join([*scope_ids(r["scope"]), bid]), rows) is None]
    out.sort(key=lambda r: (not (host and browser.same_site(browser.host_of(r.get("url")), host)), r["name"]))
    return [{"name": r["name"], "label": r["name"] + "".join(f" · {x}" for x in (r.get("username"),
                                                                                    browser.host_of(r.get("url"))) if x)}
            for r in out[:USE_OPTIONS_MAX]]


def request_view(t: dict) -> dict:
    """The ONE source of the member-visible words of a credential request: the task's button (`action`), the Vault page's banner, the field to focus, the link back."""
    asked = str(t.get("vault_name") or "").strip()
    bid = t.get("business_id") or ""
    kind = t.get("kind") if t.get("kind") in KINDS else (_task_kind(t) or "api_key")
    b = db.business(bid) if bid else None
    biz = b["name"] if b else ""
    rows = db.q("SELECT * FROM vault") if asked and not asked.startswith("__") else []
    r = resolve(asked, bid or None, rows) if rows else {"name": asked, "row": None, "via": "", "candidates": []}
    row = r["row"]
    name = r["name"]
    state = _state_of(r, bid or None)
    if state == "saved" and _stale(row, t):
        state = "to replace"
    kw = KIND_WORDS.get(kind, "credential")
    fill = _fill(kind).replace("**", "")
    what = {"login": "password", "api_key": "key", "code": "code"}.get(kind, "value")
    is_task = bool(t.get("id"))
    who = f"The robot of “{biz}”" if biz else "A robot"
    scope = None
    same = own = use = None
    if state == "saved":
        banner = (f"“{name}” is saved" + (f" for “{biz}”" if biz else "") + ". "
                  + ("The robot was told and continues by itself." if is_task and t.get("status") != "open"
                     else "The robot reads it from here."))
    elif state == "to replace":
        banner = (f"{who} says the saved {kw} “{name}” does not work (refused or expired). Enter the new {what} — "
                  f"{fill}, then press Save; the robot continues by itself.")
    elif state == "ambiguous":
        banner = REQUEST_WORDS["ambiguous"].format(name=asked, biz=biz or "this business",
                                                   cands=", ".join(f"“{c}”" for c in r["candidates"]))
    elif state == "other scope" and b:
        ids = scope_ids(row["scope"])
        others = ", ".join(f"“{(db.business(x) or {}).get('name') or x}”" for x in ids) or "other businesses"
        scope = ",".join(ids + [bid])
        same = {"label": REQUEST_WORDS["same"].format(biz=biz), "tip": REQUEST_WORDS["same_tip"].format(biz=biz),
                "name": name}
        own = None if (row.get("kind") or kind) == "code" else {
            "label": REQUEST_WORDS["own"].format(biz=biz), "tip": REQUEST_WORDS["own_tip"].format(biz=biz, name=asked),
            "name": own_name(asked, biz), "scope": bid, "answers_to": [asked], "kind": row.get("kind") or kind,
            "url": row.get("url") or ""}
        banner = REQUEST_WORDS["other" if own else "other_code"].format(name=name, others=others, biz=biz,
                                                                       same=same["label"])
    elif state == "other scope":
        banner = (f"An entry “{name}” is saved, but only for other businesses — add this business to “Usable by” "
                  "(or tick “All businesses”) and press Save.")
    elif state == "empty":
        banner = f"“{name}” is saved without its {what} — {fill}, then press Save."
    elif is_task:
        banner = (f"{who} asks for the {kw} “{name}”. {fill[0].upper()}{fill[1:]} below, then press Save — the "
                  "name is filled in. The robot reads it from here and continues by itself; the value is never "
                  "shown in its console.")
    else:
        banner = f"Enter the {kw} “{name}” below — {fill}, then press Save."
    if r["via"] == "alias" and state != "ambiguous":
        banner = REQUEST_WORDS["alias"].format(biz=biz, name=asked, real=name) + banner
    signup = _signup(t)
    if b and state in ("missing", "other scope"):
        opts = _use_options(asked, kind if state == "missing" else (row.get("kind") or kind), bid, signup, rows)
        if opts:
            use = {"label": REQUEST_WORDS["use"], "button": REQUEST_WORDS["use_button"].format(biz=biz),
                   "tip": REQUEST_WORDS["use_tip"].format(biz=biz, name=asked), "options": opts}
    why = ""
    if is_task:
        why = t.get("title") or "" if t.get("list") == "question" else \
            str(t.get("body") or "").split(_PRESS, 1)[0].strip()
    return {
        "name": name, "asked": asked, "kind": kind, "business_id": bid, "task_id": t.get("id"), "state": state,
        "action": {"label": ACTION_LABEL, "url": link(asked, kind, bid, t.get("id"), is_replace(t), url=_site_of(t)),
                   "tip": f"Open the Vault page with “{name}” filled in — enter the {kw} there; the robot continues by "
                          "itself once it is saved"},
        "banner": banner, "why": why[:600],
        "focus": "username" if kind == "login" and not (row and row.get("username")) else "secret",
        "scope": scope, "same": same, "own": own, "use": use,
        "edit": state not in ("other scope", "ambiguous") or not b,
        "url": signup, "signup": signup_link(signup) if signup else None,
        "entry": _public(row) if row and state != "other scope" else (_public(row) if row and not b else None),
        "back": {"label": f"Back to the tasks of “{biz}”",
                 "url": f"#/b/{bid}/tasks" + (f"?q={int(t['id'])}" if is_task else "")} if b else None,
        "browser": {"label": "Or log in yourself in the robot's browser",
                    "tip": "Opens the robot's browser on the site — log in there, then press “Give back to the robot”",
                    "url": f"#/b/{bid}/browser?open={_pct(signup)}"
                           + (f"&task={int(t['id'])}" if is_task and t.get("list") == "question" else "")}
        if b and kind == "login" and signup and state not in ("saved", "other scope", "ambiguous") else None,
    }


def browser_login_answer(name: str) -> str:
    """The answer to a credential question when the member logged in in the robot's browser instead."""
    return (f"The member logged in in the browser themselves instead of saving “{name}” in the vault — the session "
            "is in this business's browser profile: `hcb browser open` the site and check with `hcb browser text` "
            "that you are logged in (no password to type).")


def saved_words(done: list[dict]) -> str:
    """The toast after the member saves an entry on the Vault page."""
    if any(d["list"] == "question" for d in done):
        return "Saved — the robot that waited for it continues"
    if done:
        return "Saved — its checklist item is done; the robot uses it from its next step"
    return "Saved"


def answer_refusal(t: dict) -> str:
    name = str(t.get("vault_name") or "").strip()
    if name and t.get("list") == "question":
        opts = [str(o) for o in (db.jload(t.get("options"), []) if isinstance(t.get("options"), str)
                                 else (t.get("options") or []))]
        return (f"This question is answered on the Vault page: press “{ACTION_LABEL}” and save “{name}” there"
                + (" — or pick " + " / ".join(f"“{o}”" for o in opts) if opts else "")
                + ". A typed answer is stored as plain text and shown to the robot.")
    where = (f"press “{ACTION_LABEL}” on this question" if name else
             "open Vault in the main menu, give it a name, paste it into “Password / key / secret” and Save")
    return ("That looks like a key or a token. Answers are stored as plain text and shown to the robot — put it in "
            f"the Vault instead: {where}" + ("" if name else ", then answer with the entry's name") + ".")


def fulfil(name: str, *, business_id: str | None = None,
           answer_fn: Callable[[int, str], None] | None = None) -> list[dict]:
    from . import events
    name = (name or "").strip()
    if not name or name.startswith("__"):
        return []
    rows = db.q("SELECT * FROM vault")
    saved = next((r for r in rows if r["name"] == name), None)
    names = [name, *(aliases_of(saved) if saved else [])]
    marks = ",".join("?" for _ in names)
    sql, args = (f"SELECT * FROM tasks WHERE status='open' AND (vault_name IN ({marks}) AND list IN ('question',"
                 "'checklist') OR vault_name='' AND list='checklist' AND created_by='agent' AND title=?)",
                 [*names, LEGACY_TITLE.format(name)])
    if business_id:
        sql, args = sql + " AND business_id=?", [*args, business_id]
    out: list[dict] = []
    for t in db.q(sql + " ORDER BY id", args):
        bid = t["business_id"]
        asked = t.get("vault_name") or name
        row = resolve(asked, bid, rows)["row"]
        if not row or row["name"].startswith("__") or not _in_scope(row, bid) or not _has_any(row) or _stale(row, t):
            continue
        if t["list"] == "checklist":
            with db._write_lock:
                cur = db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],))
                if not cur or cur["status"] != "open":
                    continue
                db.x("UPDATE tasks SET status='done', updated_at=? WHERE id=?", (time.time(), t["id"]))
            events.emit("user", f"the member saved “{row['name']}” in the vault — checklist item #{t['id']} is "
                        "done", business_id=bid)
            events.state(bid, "checklist")
            events.state(bid, "tasks")
            out.append({"id": t["id"], "list": "checklist", "business_id": bid, "title": t["title"], "answer": ""})
            continue
        ans = answer_text(asked, row)
        if answer_fn is not None:
            cur = db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],))
            if not cur or cur["status"] != "open":
                continue
            answer_fn(t["id"], ans)
        else:
            with db._write_lock:
                cur = db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],))
                if not cur or cur["status"] != "open":
                    continue
                db.x("UPDATE tasks SET status='answered', answer=?, answer_seen=0, updated_at=? WHERE id=?",
                     (ans, time.time(), t["id"]))
            events.emit("user", f"answer to “{t['title']}”: {ans}", business_id=bid)
            events.state(bid, "tasks")
        out.append({"id": t["id"], "list": "question", "business_id": bid, "title": t["title"], "answer": ans})
    return out
