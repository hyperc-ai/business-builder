"""Credential vault: API keys, logins and passwords the robots may use."""
from __future__ import annotations

import json
import os
import re
import sys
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
db.ensure_column("vault", "spec", "TEXT NOT NULL DEFAULT ''")
db.ensure_column("vault_audit", "detail", "TEXT NOT NULL DEFAULT ''")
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

KINDS = ("login", "api_key", "note", "code", "totp", "mailbox", "signin", "phone", "connection")
APP_KINDS = ("connection",)
SEALED_KINDS = ("totp", "mailbox")
VALUELESS_KINDS = ("signin", "phone")
STEPS_MAX = 12
SPEC_MAX_BYTES = 8192
SSO_HOSTS = {
    "google": {"accounts.google.com": r"^/(v3/signin|signin|ServiceLogin|o/oauth2)(/|$)"},
    "github": {"github.com": r"^/(login|session|sessions/two-factor)(/|$)"},
    "microsoft": {"login.microsoftonline.com": r"^/", "login.live.com": r"^/"},
    "apple": {"appleid.apple.com": r"^/(auth|sign-in)(/|$)", "idmsa.apple.com": r"^/appleauth/"},
}
KIND_WORDS = {"login": "login", "api_key": "API key", "note": "note", "code": "checkout code", "totp": "2FA & Authenticator",
              "mailbox": "mailbox (codes by e-mail)", "signin": "sign-in steps", "phone": "phone number (codes by text)",
              "connection": "access the app renews"}
_LABELS = {"username": "Username / login", "secret": "Password / key / secret", "url": "URL"}


KIND_CHOICES = [
    {"key": "login", "label": "login", "tip": "A username and a password for a site — the robot logs in with it in "
                                              "its browser, never seeing it", "labels": dict(_LABELS)},
    {"key": "api_key", "label": "API key", "tip": "A key or a token for a market's or a data source's API",
     "labels": dict(_LABELS)},
    {"key": "note", "label": "note", "tip": "Something the robot needs that is not a credential (an account id, a "
                                            "region) — or a secret note", "labels": dict(_LABELS)},
    {"key": "totp", "label": "2FA & Authenticator",
     "tip": "An authenticator setup key or QR screenshot; robots retrieve current codes, never the master key",
     "labels": dict(_LABELS)},
    {"key": "code", "label": "checkout code", "tip": "A code a market's checkout takes instead of a payment (no money "
                                                     "moves, e.g. a test code) — needs the site's URL; with autopilot "
                                                     "and your consent the robot types it only on that site",
     "labels": dict(_LABELS)},
    {"key": "mailbox", "label": KIND_WORDS["mailbox"],
     "tip": "A mailbox the app reads sign-in codes from for the robots (an app password, never your main password). "
            "Best: a separate mailbox that only receives sign-in mail (a forwarding filter from your main inbox), "
            "never your main inbox.", "labels": None},
    {"key": "signin", "label": KIND_WORDS["signin"],
     "tip": "How a site's sign-in goes, step by step (Google first, a code by e-mail, an authenticator…) — each step "
            "uses another saved entry; holds no password itself",
     "labels": {"username": "", "secret": "", "url": "Sign-in page"}, "steps": None},
    {"key": "phone", "label": KIND_WORDS["phone"],
     "tip": "A phone number sites text codes to: you read the texts yourself, or the phone forwards them to a mailbox "
            "the app reads — robots never see a text", "labels": None}]


def kind_choices() -> list[dict]:
    from . import mailbox, phonebox, signin
    out = []
    for k in KIND_CHOICES:
        lab = (phonebox if k["key"] == "phone" else mailbox).WORDS["labels"]
        row = {**k, "labels": k["labels"] or {"username": lab["username"], "secret": lab["secret"], "url": lab["url"]}}
        if k["key"] == "signin":
            row["steps"] = [dict(t) for t in signin.STEP_TYPES]
            row["sso_hosts"] = {p: sorted(h) for p, h in SSO_HOSTS.items()}
            row["providers"] = [{"key": p, "label": signin.PROVIDER_NAMES[p], "url": signin.sso_url(p),
                                 "session": signin.words("sso_session", provider=signin.PROVIDER_NAMES[p])}
                                for p in signin.PROVIDERS]
            row["form"] = signin.WORDS["form"]
        out.append(row)
    return out
PAGE_WORDS = {"title": "Passwords & Keys",
              "subtitle": "The vault: logins, API keys, 2FA authenticators, checkout codes, mailboxes and phone "
                          "numbers for sign-in codes and sign-in steps the robots may use for "
                          "registrations, data sources and — with autopilot and your consent — a market's checkout. Encrypted on this "
                          "machine; every read by a robot is logged below. Never store card numbers here — card "
                          "payments stay with you."}
KIND_SWITCH_WORDS = {"totp": "Enter a new secret when changing to or from 2FA & Authenticator.",
                     "mailbox": "Enter a new app password when changing to or from a mailbox (codes by e-mail) — a new "
                                "secret is needed when the kind changes.",
                     "signin": "Sign-in steps are their own entry — save them under a new name.",
                     "connection": "The app keeps this access up to date itself. Disconnect it first to enter a key by hand.",
                     "connection_off": "Enter the new value: the key that is stored here belongs to an access the app does not use now."}
LISTING_ENTRIES = ("ebay-seller", "etsy-seller", "shopify-seller")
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
_ASKS = (r"(?:\b(?:send|share|provide|paste|give|enter|type|tell|post|forward|supply|upload|attach|reply\s+with|"
         r"what(?:'s|’s|\s+is|\s+are))\b[^.?!\n]{0,60}?|"
         r"\b(?:need|require)\s+(?:your|the|an?|my)\s+(?:[\w.-]+\s+){0,3}?)")
_HAVE_IT = r"(?![^.?!\n]{0,30}\byou(?:'ve|’ve|\s+have)?\s+(?:saved|stored|entered|added))"
_IDENTITY_NOUN = (
    r"(?:(?-i:SSN|F?EIN)s?|social[\s-]?security[\s-]?(?:numbers?|no\b\.?|cards?)|employer[\s-]?(?:identification|id)"
    r"[\s-]?(?:numbers?|no\b\.?)|(?:federal[\s-]?|business[\s-]?)?tax(?:payer)?[\s-]?(?:id(?:entification)?[\s-]?)?numbers?|"
    r"(?:federal[\s-]?|business[\s-]?)?tax(?:payer)?[\s-]?ids?|(?-i:I?TIN)s?|(?:national|personal|government(?:[\s-]issued)?)"
    r"[\s-]?id(?:entification|entity)?(?:[\s-]?(?:cards?|numbers?|documents?))?|"
    r"identity[\s-]?(?:cards?|documents?|numbers?)|id[\s-]?cards?)")
_OWN = (r"(?:your|my|our|his|her|their|(?:owner|director|founder|partner|holder|representative|signatory|manager|president|"
        r"ceo|shareholder|spouse|person)(?:['’]s|s['’]))\s+")
_OWN_ANY = _OWN + r"(?:(?!(?:for|of|on|in|at|the|an?|to|per|and|or|is|are)\s)[\w'’-]+\s+){0,2}?"
_NO_NOUN = (r"(?=\s*(?:$|[^\w\s-])|\s+(?:and|or|so|for|to|here|in|as|with|by|now|please|first|before|after|if|because|is|was|"
            r"from|on|via|through|at|into|when|while|until|then|today|again|too|also|we|it|this)\b)")
_PAPER = r"(?:passports?|driv(?:er(?:['’]?s)?|ing)[\s-]?licen[cs]es?)"
_BORN = r"(?:(?:date|day|month|year)s?[\s-]of[\s-]birth|birth[\s-]?(?:dates?|days?|months?|years?))"
_PERSONAL = "|".join((
    rf"{_OWN_ANY}{_PAPER}(?:[\s-]?(?:numbers?|no\b\.?|scans?|photos?|pictures?|cop(?:y|ies)|details|data|pages?))?{_NO_NOUN}",
    rf"{_PAPER}[\s-]?(?:numbers?|no\b\.?|scans?|cop(?:y|ies)|details|data)(?:{_NO_NOUN}|(?=\s+of\b))",
    rf"(?:{_PAPER}[\s-]?(?:photo|picture)|photo[\s-]ids?|(?:scans?|cop(?:y|ies))\s+of\s+(?:the|an?)\s+{_PAPER}){_NO_NOUN}",
    rf"{_OWN_ANY}{_BORN}{_NO_NOUN}", rf"(?:date[\s-]of[\s-]birth|birth[\s-]?date){_NO_NOUN}",
    rf"{_OWN}id[\s-]?numbers?(?![\w-])",
    rf"(?:photos?|pictures?|images?|scans?|cop(?:y|ies)|front|back|sides)\s+of\s+{_OWN}id{_NO_NOUN}",
    rf"{_OWN}id[\s,:(–-]{{1,3}}(?:front|back|both\s+sides|photos?|pictures?|scans?|cop(?:y|ies))\b"))
_ASKS_OWN = _ASKS.replace(r"(?:your|the|an?|my)\s+(?:[\w.-]+\s+){0,3}?", r"(?:[\w.-]+\s+){0,4}?")
ASKS_FOR_IDENTITY = re.compile("|".join((
    rf"{_ASKS}\b{_IDENTITY_NOUN}(?![\w-]){_HAVE_IT}", rf"{_ASKS_OWN}\b(?:{_PERSONAL}){_HAVE_IT}",
    rf"\b(?:upload|attach|scan|photograph)\s+{_OWN}id{_NO_NOUN}",
    rf"\bwhen(?:['’]s|\s+is|\s+was)\s+{_OWN}{_BORN}{_NO_NOUN}",
    r"\bwhen\s+(?:were|was)\s+(?:you|the\s+(?:owner|director|founder))\s+born\b")), re.I)
ASKS_FOR_SECRET = re.compile(rf"{_ASKS}\b{_SECRET_NOUN}\b(?![\s-]*protected){_HAVE_IT}"
                             rf"|{ASKS_FOR_IDENTITY.pattern}", re.I)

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


SEALED_INFO = b"hcb-vault/mailbox-app-password/v1"
_sealed: list = [None, {}]


def sealer(info: bytes) -> Fernet:
    """The key derived from the vault's for one purpose (`info`: a constant of the module that stores with it — the mailboxes' here, the company details' in identity.py): what one seals, no other opens."""
    base = _f()
    if _sealed[0] is not base:
        _sealed[1] = {}
        _sealed[0] = base
    keys = _sealed[1]
    if info not in keys:
        import base64
        import hashlib
        import hmac
        raw = base64.urlsafe_b64decode(config.VAULT_KEY_FILE.read_bytes().strip())
        keys[info] = Fernet(base64.urlsafe_b64encode(hmac.new(raw, info, hashlib.sha256).digest()))
    return keys[info]


def _fs() -> Fernet:
    return sealer(SEALED_INFO)


CONNECTION_INFO = b"hcb-vault/connection/v1"


def _enc_for(kind: str | None, s: str) -> bytes:
    if kind == "connection":
        return sealer(CONNECTION_INFO).encrypt(s.encode())
    return _fs().encrypt(s.encode()) if kind == "mailbox" else _enc(s)


def _sealed_ok(b: bytes | None) -> bool:
    """Whether a mailbox row's stored value is sealed (readable with the mailbox key only)."""
    if not b:
        return True
    try:
        _fs().decrypt(bytes(b))
        return True
    except InvalidToken:
        return False


def _dec_for(kind: str | None, b: bytes | None) -> str:
    if kind == "connection":
        try:
            return sealer(CONNECTION_INFO).decrypt(bytes(b)).decode() if b else ""
        except InvalidToken:
            return ""
    if kind != "mailbox" or not b:
        return _dec(b)
    try:
        return _fs().decrypt(bytes(b)).decode()
    except InvalidToken:
        return _dec(b)


def _public(row: dict) -> dict:
    out = {k: row[k] for k in ("id", "name", "kind", "username", "url", "notes", "scope",
                               "created_at", "updated_at", "last_used_at")}
    out["has_secret"] = bool(row.get("secret"))
    out["answers_to"] = aliases_of(row)
    out["saved_at"] = saved_at(row)
    out.update(origin=row.get("origin") or "", readonly=bool(row.get("readonly")),
               shared_by=row.get("shared_by") or "", group_name=row.get("group_name") or "")
    out["spec"] = spec_of(row)
    if row.get("kind") == "mailbox":
        from . import mailbox
        out["server"] = mailbox.server_label(out["spec"])
    if row.get("kind") == "phone":
        out["spec"] = {k: v for k, v in out["spec"].items() if k in ("manual", "mailbox")}
    if row.get("kind") == "connection":
        out["spec"] = {k: v for k, v in out["spec"].items() if k in ("site", "account", "expires_at")}
        out["app_kept"] = True
    return out


def spec_of(row: dict | None) -> dict:
    """The entry's `spec` (a kind's own settings, JSON in the column) as a dict — {} when none or unreadable."""
    raw = (row or {}).get("spec")
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        v = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def put(name: str, *, kind: str = "login", username: str = "", secret: str | None = None,
        url: str = "", notes: str = "", scope: str | list | None = "*", answers_to: Any = None,
        spec: dict | None = None) -> dict:
    """Save an entry whole (an empty field erases what it had)."""
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    existing = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    app_kept = (existing or {}).get("kind") in APP_KINDS
    if kind not in KINDS or kind in APP_KINDS and not app_kept:
        raise ValueError(f"kind: {' | '.join(k for k in KINDS if k not in APP_KINDS)}")
    _refuse_readonly(existing)
    if app_kept:
        from . import connections
        if connections.offered():
            raise ValueError(KIND_SWITCH_WORDS["connection"])
        if kind in ("login", "api_key", "code", "totp") and not str(secret or "").strip():
            raise ValueError(KIND_SWITCH_WORDS["connection_off"])
    new_spec = ""
    drop_secret = app_kept
    if existing and existing["kind"] != kind and "signin" in (existing["kind"], kind):
        raise ValueError(KIND_SWITCH_WORDS["signin"])
    if kind == "mailbox":
        sp = spec if spec is not None else (spec_of(existing) if existing and existing["kind"] == "mailbox" else {})
        why = check_mailbox(sp, username, secret, existing, url=url)
        if why:
            raise ValueError(why)
        from . import mailbox
        sp = mailbox.normalize(sp)
        if sp["source"] == "hyperc_gmail":
            username, secret, drop_secret = "", None, True
        new_spec = json.dumps(sp, sort_keys=True)
    if kind == "signin":
        from . import signin
        if secret not in (None, "") and str(secret).strip():
            raise ValueError(signin.WORDS["has_secret"])
        sp = spec if spec is not None else (spec_of(existing) if existing else {})
        why, sp = signin.clean_recipe(name, sp, url)
        if why:
            raise ValueError(why)
        username, secret, drop_secret = "", None, True
        new_spec = json.dumps(sp, sort_keys=True, ensure_ascii=False)
    if kind == "phone":
        from . import phonebox
        if secret not in (None, "") and str(secret).strip():
            raise ValueError(phonebox.WORDS["has_secret"])
        if str(url or "").strip():
            raise ValueError(phonebox.WORDS["has_url"])
        username, sp = phonebox.clean(username, spec, existing)
        secret, drop_secret = None, True
        new_spec = json.dumps(sp, sort_keys=True, ensure_ascii=False)
    if existing and existing["kind"] != kind and not secret and not drop_secret:
        sealed = {existing["kind"], kind} & set(SEALED_KINDS)
        if sealed:
            raise ValueError(KIND_SWITCH_WORDS["mailbox" if "mailbox" in sealed else "totp"])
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
                              "saved_at": db.now(), "spec": new_spec}
    if secret is not None and secret != "":
        fields["secret"] = _enc_for(kind, secret)
    elif drop_secret:
        fields["secret"] = None
    if existing:
        db.update("vault", "name", name, fields)
    else:
        fields.update({"name": name, "created_at": db.now()})
        db.insert("vault", fields)
    if app_kept:
        connections.saved_over(name)
    forget_known()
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
    elif name == "__openrouter_key":
        from . import image_make
        image_make.key_changed()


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


def check_mailbox(spec: Any, username: str | None, secret: str | None, existing: dict | None, *,
                  url: str | None = "") -> str | None:
    from . import mailbox
    if str(url or "").strip():
        return mailbox.WORDS["has_url"]
    try:
        sp = mailbox.normalize(spec if spec is not None else {})
    except ValueError as e:
        return str(e)
    if sp["source"] == "hyperc_gmail":
        try:
            from .bot import google
            ok = google.can_read()
        except Exception:
            ok = False
        return None if ok else mailbox.WORDS["gmail_off"]
    user = str(username or "").strip()
    if not user:
        return mailbox.WORDS["need_user"]
    if not mailbox._ADDR_RE.match(user.lower()):
        return mailbox.WORDS["bad_user"]
    why = mailbox.address_refusal(user)
    if why:
        return why
    from . import websearch
    if websearch.private_address(f"https://{sp['host']}/"):
        return mailbox.words("private_host", server=sp["host"])
    if sp.get("smtp") and websearch.private_address(f"https://{sp['smtp'].partition(':')[0]}/"):
        return mailbox.words("private_host", server=sp["smtp"].partition(":")[0])
    has_old = bool(existing) and existing.get("kind") == "mailbox" and bool(existing.get("secret"))
    if not (str(secret or "").strip() or has_old):
        return mailbox.WORDS["need_secret"]
    return None


def set_url(name: str, url: str) -> dict | None:
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not row:
        return None
    _refuse_readonly(row)
    if row["kind"] == "connection":
        raise ValueError(KIND_SWITCH_WORDS["connection"])
    if row["kind"] == "mailbox" and str(url or "").strip():
        from . import mailbox
        raise ValueError(mailbox.WORDS["has_url"])
    if row["kind"] == "phone" and str(url or "").strip():
        from . import phonebox
        raise ValueError(phonebox.WORDS["has_url"])
    if row["kind"] == "signin":
        from . import signin
        why = signin.check_recipe(name, spec_of(row), url)
        if why:
            raise ValueError(why)
    db.update("vault", "name", name, {"url": url, "updated_at": db.now(), "saved_at": db.now()})
    forget_known()
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def put_connection(conn: Any, name: str, *, username: str, url: str, secret: str, spec: dict, scope: str, notes: str,
                   answers_to: list[str] | tuple[str, ...] = (), kind: str = "connection") -> None:
    """The entry of a website's access that the app keeps (connections.publish, its only caller), written in the caller's own transaction together with what the key is renewed with."""
    now = db.now()
    cols = {"kind": kind, "username": username, "url": url, "notes": notes, "secret": _enc_for(kind, secret),
            "spec": json.dumps(spec, sort_keys=True, ensure_ascii=False) if spec else "", "scope": normalize_scope(scope),
            "updated_at": now, "saved_at": now, "answers_to": ",".join(answers_to)}
    if conn.execute(f"UPDATE vault SET {','.join(f'{k}=?' for k in cols)} WHERE name=?", (*cols.values(), name)).rowcount == 0:
        cols |= {"name": name, "created_at": now}
        conn.execute(f"INSERT INTO vault ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))


def set_connection_key(conn: Any, name: str, secret: str, spec: dict) -> None:
    """The next short key of a connection (connections._save)."""
    conn.execute("UPDATE vault SET secret=?, spec=?, updated_at=? WHERE name=? AND kind='connection'",
                 (_enc_for("connection", secret), json.dumps(spec, sort_keys=True, ensure_ascii=False), db.now(), name))


def set_phone_spec(name: str, spec: dict) -> None:
    """What a phone's Test learned about its forwarding (phonebox._learned, its only caller): the entry's `spec` — its number, notes and who may use it stay."""
    db.x("UPDATE vault SET spec=?, updated_at=?, saved_at=? WHERE name=? AND kind='phone'",
         (json.dumps(spec, sort_keys=True, ensure_ascii=False), db.now(), db.now(), name))


def delete(name: str) -> None:
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    _refuse_readonly(row)
    if row and row["kind"] == "connection":
        from . import connections
        if not connections.offered() and (conn := connections.of_name(name)):
            connections.disconnect(conn["id"])
            return
        connections.removed(name)
    db.x("DELETE FROM vault WHERE name=?", (name,))
    forget_known()
    _key_changed(name)


def put_shared(name: str, *, kind: str, username: str = "", secret: str = "", url: str = "", notes: str = "",
               origin: str, shared_by: str = "", group_name: str = "") -> dict:
    """The group vault's own writer (group_vault.py — never a route): a read-only entry opened from a group share, usable by every business (scope `*`)."""
    name = name.strip()
    if not name or name.startswith("__") or kind not in KINDS or kind in ("code", "mailbox", "signin", "phone", *APP_KINDS) \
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
    forget_known()
    return _public(db.q1("SELECT * FROM vault WHERE name=?", (name,)))


def delete_shared(name: str) -> bool:
    """The group vault's own removal (a share revoked, or gone at the hub): only a group-shared row."""
    row = db.q1("SELECT * FROM vault WHERE name=?", (name,))
    if not is_shared(row):
        return False
    db.x("DELETE FROM vault WHERE name=?", (name,))
    forget_known()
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
    elif row["kind"] in ("mailbox", *VALUELESS_KINDS):
        out["secret"] = ""
    elif row["kind"] == "connection":
        out["secret"] = _dec_for("connection", row["secret"]) if action == "read" else ""
    else:
        out["secret"] = _dec(row["secret"])
    return out


TOKEN_PART_MIN = 12


def _token_part(x: Any) -> bool:
    s = str(x or "").strip()
    if len(s) < TOKEN_PART_MIN or "/" in s or ":" in s or "@" in s or any(c.isspace() for c in s):
        return False
    if any(c.isdigit() for c in s):
        return True
    return len(s) >= 16 and sum(c.isupper() for c in s) >= 2 and sum(c.islower() for c in s) >= 2


_TOKEN_KEY_RE = re.compile(r"(?i)^(?:t|tk|s|k|h|c)$|token|secret|sig|nonce|otp|magic|auth|hash|ticket|jwt|code|key|"
                           r"state|session|login")
_ID_KEY_RE = re.compile(r"(?i)^(?:u|id|uid|user|username|login_?id|email|account|acct|customer|member|profile|org|"
                        r"team|shop|store|seller|client|tenant|workspace|ref)(?:[_-]?id)?$")
_ID_PATH_RE = re.compile(r"(?i)^(?:u|id|user|users|account|accounts|member|members|profile|profiles|customer|"
                         r"customers|org|orgs|team|teams|shop|shops|store|stores|seller|sellers|workspace|workspaces)$")


_TRACKING_KEY_RE = re.compile(r"(?i)^(?:utm_\w*|mc_[ce]id|_hs(?:enc|mi)|__hs\w*|gclid|gbraid|wbraid|dclid|fbclid|"
                              r"msclkid|yclid|twclid|ttclid|li_fat_id|igshid|_ga|_gl|mkt_tok|vero_id|ck_subscriber_id|"
                              r"oly_(?:enc|anon)_id|_ke|trk|trkid|cmpid|campaign\w*|ref_?src|source|medium)$")
_BARE_ID_KEY_RE = re.compile(r"(?i)^(?:id|ref)$")


def _worded_slug(s: str) -> bool:
    pieces = [p for p in re.split(r"[-_.]+", s) if p]
    return len(pieces) >= 2 and all(re.fullmatch(r"[a-z]+|\d+", p) for p in pieces)


def token_parts(url: str) -> set[str]:
    v = str(url or "").strip()
    if not re.match(r"(?i)^https?://", v):
        return set()
    try:
        parts = urllib.parse.urlsplit(v)
    except ValueError:
        return set()
    keyed: set[str] = set()
    other: set[str] = set()
    bare: set[str] = set()
    ids: set[str] = set()
    qs = urllib.parse.parse_qsl(parts.query, keep_blank_values=False) + urllib.parse.parse_qsl(parts.fragment)
    for k, x in qs:
        x, k = x.strip(), k.strip()
        if _TRACKING_KEY_RE.match(k) or not _token_part(x):
            continue
        if _BARE_ID_KEY_RE.match(k):
            bare.add(x)
        elif _ID_KEY_RE.match(k):
            ids.add(x)
        elif _TOKEN_KEY_RE.search(k):
            keyed.add(x)
        elif not _worded_slug(x):
            other.add(x)
    segs = [urllib.parse.unquote(s).strip() for s in parts.path.split("/")]
    for i, x in enumerate(segs):
        if _token_part(x):
            if i and _ID_PATH_RE.match(segs[i - 1]):
                ids.add(x)
            elif not _worded_slug(x):
                other.add(x)
    if parts.fragment and "=" not in parts.fragment and _token_part(parts.fragment.strip()) \
            and not _worded_slug(parts.fragment.strip()):
        other.add(parts.fragment.strip())
    out = keyed | other
    if not keyed:
        out |= bare
    if not out:
        out |= ids
    if out:
        try:
            users = {str(r["username"] or "").strip() for r in db.q("SELECT username FROM vault WHERE kind='login'")}
        except Exception:
            users = set()
        out -= users
    return out


def remember_generated(value: str, ttl: float) -> None:
    v = str(value or "").strip()
    if len(v) < SECRET_MIN:
        return
    vals = {v} | token_parts(v)
    now = time.time()
    with _known_lock:
        for k, until in list(_generated.items()):
            if until < now:
                del _generated[k]
        for x in vals:
            _generated[x] = max(_generated.get(x, 0.0), now + float(ttl))


_business_codes: dict[str, dict[str, float]] = {}


def remember_business_code(business_id: str | None, value: str, ttl: float) -> None:
    v = str(value or "").strip()
    if not v or not business_id:
        return
    now = time.time()
    with _known_lock:
        for b, codes in list(_business_codes.items()):
            for k, until in list(codes.items()):
                if until < now:
                    del codes[k]
            if not codes:
                del _business_codes[b]
        box = _business_codes.setdefault(business_id, {})
        box[v] = max(box.get(v, 0.0), now + float(ttl))


def business_codes(business_id: str | None) -> list[str]:
    """This business's short mailed codes still masked (remember_business_code)."""
    now = time.time()
    with _known_lock:
        return sorted((v for v, until in (_business_codes.get(business_id or "") or {}).items() if until > now),
                      key=len, reverse=True)


def all_business_codes() -> list[str]:
    """Every business's short mailed codes still masked — for the install-level dumps (support bundles, contracts), where masking a code that lives CODE_TTL_S is harmless."""
    now = time.time()
    with _known_lock:
        return sorted({v for codes in _business_codes.values() for v, until in codes.items() if until > now},
                      key=len, reverse=True)


def redact_business(v: Any, business_id: str | None, mask: str = MASK) -> Any:
    """`v` (a JSON-like value: a browser result) with this business's short mailed codes masked, each as a whole token of letters and digits (`_known_re`)."""
    codes = business_codes(business_id)
    if not codes:
        return v

    def one(x: Any) -> Any:
        if isinstance(x, str):
            for c in codes:
                if c in x:
                    x = _known_re(c).sub(mask, x)
            return _spaced_sub(x, codes, mask)
        if isinstance(x, list):
            return [one(y) for y in x]
        if isinstance(x, dict):
            return {k: one(y) for k, y in x.items()}
        return x
    return one(v)


def contains_business_code(text: str, business_id: str | None) -> bool:
    """Whether `text` holds one of this business's short mailed codes (a robot typing the code it was never shown)."""
    codes = business_codes(business_id)
    return bool(text) and isinstance(text, str) and (any(c in text and _known_re(c).search(text) for c in codes)
                                                     or _spaced_has(text, codes))


AUDIT_DETAIL_KEYS = ("sender_site", "page_host", "verified", "outcome", "server", "boxes",
                     "via")


def audit_row(name: str, action: str, *, business_id: str | None = None, run_id: str | None = None,
              detail: dict | None = None) -> None:
    d = {}
    for k, v in (detail or {}).items():
        if k not in AUDIT_DETAIL_KEYS:
            continue
        if isinstance(v, (bool, int, float)) or v is None:
            d[k] = v
        else:
            d[k] = redact(str(v))[:80]
    db.insert("vault_audit", {"ts": db.now(), "name": name, "action": action, "business_id": business_id,
                              "run_id": run_id, "detail": json.dumps(d, sort_keys=True) if d else ""})


def mailbox_read(name: str, *, business_id: str | None, run_id: str | None = None, sender_site: str,
                 to: str | list[str], since: float, want: str = "code", site: str | None = None, final: bool = False,
                 started: float | None = None, mode: str = "signin", senders: Any = None, names: Any = None,
                 asked: bool = False, like: str = "") -> dict | None:
    if not business_id:
        raise ValueError("a mailbox is read only for a business")
    r = resolve(name, business_id)
    row = r["row"]
    if r["via"] == "ambiguous" or not row or row["kind"] != "mailbox" or row["name"].startswith("__") \
            or not _in_scope(row, business_id):
        return None
    from . import mailbox
    sp = spec_of(row)
    box = mailbox.box_id(sp, row.get("username"))
    shaped = {"like": like} if like else {}
    if mode != "signin":
        got = mailbox.fetch(sp, row.get("username") or "", secret(row["name"]), sender_site=sender_site, to=to,
                            since=since, want=want, name=box, site=site, final=final, started=started, mode=mode,
                            senders=senders, names=names, asked=asked, **shaped)
    elif sp.get("source") == "hyperc_gmail":
        got = mailbox.fetch_gmail(sender_site, to, since, want, name=box, site=site, started=started, **shaped)
    else:
        got = mailbox.fetch(sp, row.get("username") or "", secret(row["name"]), sender_site=sender_site, to=to,
                            since=since, want=want, name=box, site=site, final=final, started=started, **shaped)
    value = got.get(want)
    if value and len(str(value)) < SECRET_MIN:
        remember_business_code(business_id, value, mailbox.CODE_TTL_S)
    elif value:
        remember_generated(value, mailbox.CODE_TTL_S)
    return {**got, "name": row["name"], "box": box}


def secret(name: str) -> str:
    row = db.q1("SELECT kind, secret FROM vault WHERE name=?", (name,))
    return _dec_for(row["kind"], row["secret"]) if row else ""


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
    rows = db.q("SELECT * FROM vault") if any(e.get("kind") == "signin" for e in ents) else None
    out = [robot_row(e, business_id, rows) for e in ents]
    have = {e["name"] for e in ents}
    for e in ents:
        for a in e.get("answers_to") or []:
            if a not in have:
                have.add(a)
                out.append({**robot_row(e, business_id, rows), "name": a, "uses": e["name"]})
    return out


def review_mailboxes(apply: bool) -> list[dict]:
    from . import mailbox
    out = []
    for r in db.q("SELECT name, username, secret, spec FROM vault WHERE kind='mailbox'"):
        sp = spec_of(r)
        try:
            sp = mailbox.normalize(sp)
        except ValueError as e:
            out.append({"name": r["name"], "problem": mailbox.words("review_bad_settings", name=r["name"]),
                        "evidence": str(e)[:200], "fix": mailbox.WORDS["review_bad_settings_fix"],
                        "applied": False})
            continue
        if sp["source"] == "hyperc_gmail" and (r.get("secret") or r.get("username")):
            if apply:
                db.update("vault", "name", r["name"], {"secret": None, "username": ""})
                forget_known()
            what = "both" if r.get("secret") and r.get("username") else "address" if r.get("username") else "password"
            out.append({"name": r["name"], "problem": mailbox.words("review_gmail_held", name=r["name"]),
                        "evidence": mailbox.words("review_gmail_held_evidence",
                                                  what=mailbox.WORDS[f"review_gmail_held_{what}"]),
                        "fix": mailbox.WORDS["review_gmail_held_fix"], "applied": apply})
            continue
        if r.get("secret") and not _sealed_ok(r["secret"]):
            plain = _dec(r["secret"])
            if apply and plain:
                db.update("vault", "name", r["name"], {"secret": _enc_for("mailbox", plain)})
                forget_known()
            out.append({"name": r["name"], "problem": mailbox.words("review_unsealed", name=r["name"]),
                        "evidence": mailbox.WORDS["review_unsealed_plain" if plain else "review_unsealed_nokey"],
                        "fix": mailbox.WORDS["review_unsealed_fix" if plain else "review_unsealed_report"],
                        "applied": bool(apply and plain)})
    return out


ROBOT_KEYS = ("name", "kind", "username", "url", "notes", "has_secret")


def robot_row(e: dict, business_id: str | None = None, rows: list[dict] | None = None) -> dict:
    out = {k: e.get(k) for k in ROBOT_KEYS}
    if e.get("kind") == "mailbox":
        from . import mailbox
        out["spec"] = {"server": mailbox.server_label(spec_of(e))}
    elif e.get("kind") == "signin":
        from . import signin
        out["spec"] = signin.steps_for(e, business_id, rows) if business_id else {"steps": [], "ready": False}
    elif e.get("kind") == "phone":
        from . import phonebox
        st = phonebox.state(e)
        out.update(username="", spec={"state": st["state"], "ready": st["ok"], "words": st["words"]})
    elif e.get("kind") == "connection":
        ok = _has_value(e)
        out.update(has_secret=ok, spec={"site": spec_of(e).get("site") or "", "ready": ok,
                                        "words": CONNECTION_WORDS["ready" if ok else _off("waits", "off")].format(name=e["name"])})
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


def copy_scope(src: str, dst: str, *, accesses: bool = True) -> list[str]:
    out = []
    for r in db.q("SELECT name, kind, scope FROM vault"):
        ids = scope_ids(r["scope"])
        if r["kind"] in APP_KINDS and not accesses:
            continue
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
KNOWN_READS = 3
_known: dict[str, Any] = {"at": 0.0, "values": [], "gen": 0}
_known_lock = threading.Lock()
_generated: dict[str, float] = {}
KNOWN_SOURCES = ("identity", "registration_records", "connections")


def forget_known() -> None:
    with _known_lock:
        _known["at"] = 0.0
        _known["gen"] = known_gen() + 1


def known_gen() -> int:
    return int(_known.get("gen") or 0)


def _more_known() -> set[str]:
    """The values of KNOWN_SOURCES (an SSN, an EIN …)."""
    out: set[str] = set()
    for name in KNOWN_SOURCES:
        try:
            import importlib
            out |= set(importlib.import_module(f".{name}", __package__).secret_values())
        except Exception as e:
            print(f"[vault] {name}'s values are not masked: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
    return {v for v in out if len(v) >= SECRET_MIN}


def known_values() -> list[str]:
    for _ in range(KNOWN_READS):
        with _known_lock:
            if _known["at"] and time.time() - _known["at"] < KNOWN_TTL:
                return sorted(set(_known["values"]) | {v for v, until in _generated.items() if until > time.time()}, key=len, reverse=True)
            gen = known_gen()
        read = _read_known()
        if read is None:
            return []
        with _known_lock:
            if known_gen() == gen:
                _known.update(at=time.time(), values=read[0], codes=read[1])
                break
    with _known_lock:
        return sorted(set(read[0]) | {v for v, until in _generated.items() if until > time.time()}, key=len, reverse=True)


def _read_known() -> tuple[list[str], list[str]] | None:
    """(the values, the checkout codes) as they are stored now; None when they cannot be read."""
    try:
        rows = db.q("SELECT name, kind, secret FROM vault")
        vals = sorted({v.strip() for v, k in ((_dec_for(r["kind"], r["secret"]), r["kind"]) for r in rows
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
        spaced = {re.sub(r"\s+", "", _dec_for(r["kind"], r["secret"])) for r in rows
                  if r["kind"] == "mailbox" and not r["name"].startswith("__")}
        parts = {v for r in rows if r["name"] in LISTING_ENTRIES
                 for v in _dec_for(r["kind"], r["secret"]).split() if len(v) >= 16 or len(v) >= 8 and re.search(r"\d", v)}
        vals = sorted(set(vals) | seeds | {v for v in spaced if len(v) >= SECRET_MIN} | parts | _more_known(), key=len,
                      reverse=True)
        codes = sorted({_dec(r["secret"]).strip() for r in rows if r["kind"] == "code" and not r["name"].startswith("__")}
                       - {""}, key=len, reverse=True)
    except Exception:
        return None
    return vals, codes


def code_values() -> list[str]:
    """The stored checkout codes (kind `code`), longest first — masked everywhere whatever their length (support._secret_values, contract._secrets take them too)."""
    known_values()
    with _known_lock:
        return sorted(set(_known.get("codes") or []), key=len, reverse=True)


def _known_re(s: str) -> re.Pattern:
    if len(s) < SECRET_MIN:
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(s)}(?![A-Za-z0-9])")
    if len(s) >= 16 or not (s.isalpha() or s.isdigit()):
        return re.compile(re.escape(s))
    edge = r"\d" if s.isdigit() else r"\w"
    return re.compile(rf"(?<!{edge}){re.escape(s)}(?!{edge})")


def _cloud_values() -> list[str]:
    out: list[str] = []
    try:
        from . import image_make
        out += image_make.secret_values()
    except Exception:
        pass
    try:
        from . import cloud_browser
        return out + [v for v in cloud_browser.secret_values() if len(v) >= SECRET_MIN]
    except Exception:
        return out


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
    if len(_ENC_CACHE) > 4096:
        _ENC_CACHE.clear()
    _ENC_CACHE[s] = pat
    return pat


_SPACED_SEP = r"[\s\-·•|/.]"
SPACED_SEP_MAX = 3
_SPACED_CACHE: dict[str, re.Pattern | None] = {}


def _spaced_re(s: str) -> re.Pattern | None:
    if s in _SPACED_CACHE:
        return _SPACED_CACHE[s]
    pat = None
    if 4 <= len(s) <= 8 and s.isascii() and s.isalnum():
        sep = f"{_SPACED_SEP}{{0,{SPACED_SEP_MAX}}}"
        body = sep.join(re.escape(c) for c in s)
        behind = "".join(f"(?<!\\d{_SPACED_SEP}{{{n}}})" for n in range(1, SPACED_SEP_MAX + 1))
        pat = re.compile(rf"(?<![A-Za-z0-9]){behind}{body}(?![A-Za-z0-9])(?!{_SPACED_SEP}{{1,{SPACED_SEP_MAX}}}\d)")
    if len(_SPACED_CACHE) > 512:
        _SPACED_CACHE.clear()
    _SPACED_CACHE[s] = pat
    return pat


def _live_codes() -> list[str]:
    now = time.time()
    with _known_lock:
        return [v for v, until in _generated.items() if until > now and len(v) <= 8 and v.isascii() and v.isalnum()]


def _spaced_sub(text: str, codes: list[str], mask: str) -> str:
    for c in codes:
        if c[0] in text and c[-1] in text:
            pat = _spaced_re(c)
            if pat is not None:
                text = pat.sub(mask, text)
    return text


def _spaced_has(text: str, codes: list[str]) -> bool:
    return any(c[0] in text and c[-1] in text and (pat := _spaced_re(c)) is not None and pat.search(text)
               for c in codes)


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
    return _spaced_sub(text, _live_codes(), mask) if _generated else text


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
    return bool(text) and isinstance(text, str) and (any(s in text and _known_re(s).search(text)
                                                         for s in known_values()) or _spaced_has(text, _live_codes()))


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
    if _phone_words(name, why):
        return "phone"
    text = f"{name} {why}"
    if not re.search(r"(?i)\bsmtp\b", text) and (
            re.search(r"(?i)\b(imap|mailbox)\b", text) or
            (re.search(r"(?i)\b(inbox|app password)\b", text) and
             re.search(r"(?i)\b(codes?|verification|verify|otp|one[\s-]?time|magic link|sign[\s-]?in link)\b", text))):
        return "mailbox"
    return "login" if re.search(r"(?i)log[\s-]?in|sign[\s-]?in|password|account|username|e-?mail",
                                f"{name} {why}") else "api_key"


def _phone_words(name: str, why: str) -> bool:
    text = re.sub(r"[_\-]+", " ", f"{name} {why}")

    def has(words_: str) -> bool:
        return bool(re.search(rf"(?i)\b(?:{words_})\b", text))
    return has(r"(?:tele|cell|mobile )?phones?|(?:mobile|cell|sms) number") and \
        has(r"codes?|sms|texts|texted|text messages?|verification|verify|otp|one time") and \
        not has(r"api|key|token|secret|sid|twilio|webhook|smtp|imap|mailbox|inbox|app password|username|bot|"
                r"(?<!one time )passwords?|log ?in(?! (?:codes?|texts?|sms))")


def _fill(kind: str) -> str:
    if kind == "mailbox":
        from . import mailbox
        lab = mailbox.WORDS["labels"]
        return (f"choose the **{lab['preset']}**, fill **{lab['username']}** and **{lab['secret']}** (an app password "
                "your provider creates — never your main password)")
    if kind == "signin":
        return ("add each step with **+ Add step** and choose its saved entry (or **+ new**; the steps hold no "
                "password themselves)")
    if kind == "phone":
        from . import phonebox
        lab = phonebox.WORDS["labels"]
        return f"fill **{lab['username']}** and choose who reads its texts"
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
    if replace and kind == "signin":
        where = f"This changes the saved sign-in steps “{name}”: they stay as they are until you save. {where}"
    elif replace:
        where = (f"The robot says the saved {KIND_WORDS.get(kind, 'credential')} “{name}” does not work (refused or "
                 f"expired). {where.replace(_fill(kind), 'enter the new one: ' + _fill(kind), 1)}")
    if signup:
        where += f"\n\nNo {KIND_WORDS.get(kind, 'credential')} yet? The link below opens the site where you create it."
    return f"{why.strip()}\n\n{where}" if why and why.strip() else where


def signup_link(url: str) -> dict:
    return {"title": "Sign up / get the key", "url": url}


def _task_kind(t: dict) -> str:
    from . import market_access
    if market_access.holds_key(t.get("vault_name"), t.get("business_id")):
        return ""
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
    if row.get("kind") == "mailbox":
        sp = spec_of(row)
        return sp.get("source") == "hyperc_gmail" or (bool(row.get("secret") or row.get("has_secret"))
                                                       and bool(sp.get("host")))
    if row.get("kind") == "signin":
        return bool(spec_of(row).get("steps"))
    if row.get("kind") == "phone":
        from . import phonebox
        return phonebox.state(row)["ok"]
    if row.get("kind") == "connection":
        from . import connections
        return connections.offered() and connections.holds_key(row["name"])
    return bool(row.get("secret")) or (row.get("kind") == "note" and bool(row.get("notes")))


def _has_any(row: dict) -> bool:
    if row.get("kind") == "phone":
        return _has_value(row)
    return bool(row.get("secret") or row.get("username") or row.get("notes") or spec_of(row))


def kept(name: str, business_id: str | None) -> dict | None:
    """The entry this business reads by NAME, when it is an access the app keeps (connections.py), working or not (`met` knows only one that works)."""
    from . import connections
    if not name or name.startswith("__") or not connections.offered():
        return None
    row = resolve(name, business_id)["row"]
    return _public(row) if row and row["kind"] == "connection" and _in_scope(row, business_id) else None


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
    if row.get("kind") == "mailbox":
        sp = spec_of(row)
        if sp.get("source") == "hyperc_gmail":
            return "the HyperC Gmail connector"
        parts = [w for k, w in (("username", "address"), ("secret", "app password"), ("server", "server"),
                                ("notes", "notes"))
                 if (sp.get("host") if k == "server" else row.get(k)) or (k == "secret" and row.get("has_secret"))]
        return ", ".join(parts) or "nothing"
    if row.get("kind") == "signin":
        n = len(spec_of(row).get("steps") or [])
        return (f"{n} step{'s' if n != 1 else ''}" if n else "no steps") + (", url" if row.get("url") else "")
    if row.get("kind") == "phone":
        from . import phonebox
        return "the number; " + phonebox.state(row)["words"]
    if row.get("kind") == "connection":
        return CONNECTION_WORDS[_off("stored", "stored_off")].format(site=spec_of(row).get("site") or row.get("url") or "the site")
    parts = [w for k, w in (("username", "username"), ("secret", "secret"), ("url", "url"), ("notes", "notes"))
             if row.get(k) or (k == "secret" and row.get("has_secret"))]
    return ", ".join(parts) or "nothing"


def _off(on: str, off: str) -> str:
    """The key of the words about an access the app keeps, or of those while the feature is switched off: nothing gets it again then."""
    from . import connections
    return on if connections.offered() else off


def _how(name: str, row: dict) -> str:
    if row.get("kind") == "mailbox":
        from . import mailbox
        return mailbox.words("robot_get", name=name) + "."
    if row.get("kind") == "signin":
        from . import signin
        return signin.words("robot_signin_how", name=name) + "."
    if row.get("kind") == "phone":
        from . import phonebox
        return phonebox.words("manual_robot" if phonebox.state(row)["how"] == "manual" else "robot_get", name=name) + "."
    if row.get("kind") == "connection":
        return CONNECTION_WORDS["how" if _has_value(row) else _off("how_waits", "how_off")].format(name=name)
    has_secret =bool(row.get("secret") or row.get("has_secret"))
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
    if row.get("kind") == "connection":
        return CONNECTION_WORDS["exists"].format(name=name, stored=_stored(row), how=_how(name, row))
    return (f"“{name}” is already in the vault (stored: {_stored(row)}) — nothing was added for the member. "
            + _how(name, row) + f" Refused or expired (\"invalid credentials\", a 401)? Ask for a new value: `hcb ask "
            f"\"…\" --vault \"{name}\" --replace` (then `hcb blocked --reason need_user`), or `hcb vault request "
            f"\"{name}\" --replace --why \"…\"` when you can work on meanwhile.")


CONNECTION_WORDS = {
    "stored": "the access to {site}, which the app renews",
    "ready": "works; read it before every use (skills/connections.md)",
    "off": "no key: `hcb vault request \"{name}\" --why \"…\"` asks the member for one",
    "how_off": ("There is no key in it: the app does not keep this access any more. `hcb vault request \"{name}\" --why \"…\"` asks the "
                "member for one."),
    "stored_off": "an access to {site} that the app does not keep any more",
    "waits": "no key now: `hcb vault get \"{name}\"` says why. Nothing to ask the member for",
    "how": ("Read it before every use, for its key changes: `hcb vault get \"{name}\" --field headers` (what to send with a "
            "request) or `--field secret` (the key alone), inside the process that needs it. Never store or print it "
            "(skills/connections.md)."),
    "how_waits": ("The site does not take its key now, and the app gets it again: `hcb vault get \"{name}\"` says what it waits "
                  "for. Go on with other work, ask the member for nothing (skills/connections.md)."),
    "exists": ("“{name}” is already in the vault (stored: {stored}) — nothing was added for the member. {how} Refused (a 401)? "
               "`hcb connect refused \"{name}\" --why \"…\"`: the app gets a new key, never the member."),
    "request_ready": "The app keeps “{name}” and renews it by itself. There is nothing to enter.",
    "typed": ("“{name}” is a key for programs and is never typed on a page: `hcb vault get \"{name}\" --field headers` gives a "
              "program what to send (skills/connections.md). A login for the page: `hcb vault request NAME --kind login --why \"…\"`"),
    "request_waits": "The app keeps “{name}”, and it does not work at the moment. The app gets it again. There is nothing to enter.",
}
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
    "test_refused": ("The test of the sign-in steps says the site did not accept the saved {kw} “{name}”. Check it, "
                     "enter the new {what} — {fill} — and press Save, then test the steps again."),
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

    def fits(r: dict) -> bool:
        if r.get("kind") == "connection" and kind == "api_key" and _has_value(r):
            from . import connection_ask
            return not connection_ask.short(r["name"], bid, name)
        return r.get("kind") == kind
    used_as = {a for r in rows for a in aliases_of(r)}
    out = [r for r in rows if r["name"] != name and not r["name"].startswith("__") and fits(r)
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
    what = {"login": "password", "api_key": "key", "code": "code", "mailbox": "app password",
            "signin": "steps", "phone": "number"}.get(kind, "value")
    is_task = bool(t.get("id"))
    who = f"The robot of “{biz}”" if biz else "A robot"
    scope = None
    held = bool(row) and row["kind"] == "connection"
    app_keeps = held and bool(_off("on", ""))
    enters = "api_key" if held else (row or {}).get("kind") or kind
    same = own = use = None
    if app_keeps and state not in ("other scope", "ambiguous"):
        banner = CONNECTION_WORDS["request_ready" if _has_value(row) else "request_waits"].format(name=name)
    elif state == "saved":
        banner = (f"“{name}” is saved" + (f" for “{biz}”" if biz else "") + ". "
                  + ("The robot was told and continues by itself." if is_task and t.get("status") != "open"
                     else "The robot reads it from here."))
    elif state == "to replace" and not is_task:
        banner = REQUEST_WORDS["test_refused"].format(kw=kw, name=name, what=what, fill=fill)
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
            "name": own_name(asked, biz), "scope": bid, "answers_to": [asked], "kind": enters,
            "url": row.get("url") or ""}
        banner = REQUEST_WORDS["other" if own else "other_code"].format(name=name, others=others, biz=biz,
                                                                       same=same["label"])
    elif state == "other scope":
        banner = (f"An entry “{name}” is saved, but only for other businesses — add this business to “Usable by” "
                  "(or tick “All businesses”) and press Save.")
    elif state == "empty" and row.get("kind") == "phone":
        from . import phonebox
        banner = phonebox.words("request_untested", name=name, why=phonebox.state(row)["words"])
    elif state == "empty":
        banner = f"“{name}” is saved without its {what} — {fill}, then press Save."
    elif is_task and kind == "signin":
        from . import signin
        dq = _vault_query(t).get("draft", "")
        d = signin.draft(int(dq)) if dq.isdigit() else None
        banner = (signin.words("request_rec", site=d.get("site") or "", name=name)
                  if d and d.get("source") == "recording" and d.get("site")
                  else signin.words("request_robot", who=who, name=name))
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
        opts = _use_options(asked, kind if state == "missing" else enters, bid, signup, rows)
        if opts:
            use = {"label": REQUEST_WORDS["use"], "button": REQUEST_WORDS["use_button"].format(biz=biz),
                   "tip": REQUEST_WORDS["use_tip"].format(biz=biz, name=asked), "options": opts}
    why = ""
    if is_task:
        why = t.get("title") or "" if t.get("list") == "question" else \
            str(t.get("body") or "").split(_PRESS, 1)[0].strip()
    focus = "username" if kind == "login" and not (row and row.get("username")) else "secret"
    if kind == "signin":
        focus = "steps"
    if kind == "phone":
        focus = "username"
    how = None
    if kind == "mailbox":
        from . import mailbox
        sp = spec_of(row) if row and state != "other scope" else {}
        if not sp.get("host") and sp.get("source") != "hyperc_gmail":
            focus = "server"
        p = mailbox.preset_for(sp.get("host"))
        if p and p.get("how"):
            how = {"text": p["how"], "link": p.get("link") or ""}
    return {
        "name": name, "asked": asked, "kind": kind, "business_id": bid, "task_id": t.get("id"), "state": state,
        "action": {"label": ACTION_LABEL, "url": link(asked, kind, bid, t.get("id"), is_replace(t), url=_site_of(t))
                   + (f"&draft={int(dq)}" if kind == "signin" and (dq := _vault_query(t).get("draft", "")).isdigit()
                      else ""),
                   "tip": f"Open the Vault page with “{name}” filled in — enter the {kw} there; the robot continues by "
                          "itself once it is saved"},
        "banner": banner, "why": why[:600],
        "focus": focus, "how": how,
        "scope": scope, "same": same, "own": own, "use": use,
        "edit": (state not in ("other scope", "ambiguous") or not b) and not app_keeps,
        "url": signup, "signup": signup_link(signup) if signup and kind not in ("signin", "mailbox", "phone") else None,
        "entry": _public(row) if row and state != "other scope" else (_public(row) if row and not b else None),
        "back": {"label": f"Back to the tasks of “{biz}”",
                 "url": f"#/b/{bid}/tasks" + (f"?q={int(t.get('id') or t['from_task'])}"
                                              if is_task or t.get("from_task") else "")} if b else None,
        "browser": {"label": "Or log in yourself in the robot's browser",
                    "tip": "Opens the robot's browser on the site — log in there, then press “Give back to the robot”",
                    "url": f"#/b/{bid}/browser?open={_pct(signup)}"
                           + (f"&task={int(t['id'])}" if is_task and t.get("list") == "question" else "")}
        if b and kind == "login" and signup and state not in ("saved", "other scope", "ambiguous") else None,
    }


def credential_task(bid: str, tid: Any) -> dict | None:
    try:
        t_id = int(tid)
    except (TypeError, ValueError, OverflowError):
        return None
    if not bid or not 0 < t_id < 2 ** 63:
        return None
    return db.q1("SELECT id, vault_name FROM tasks WHERE id=? AND business_id=? AND list='question' AND status='open' "
                 "AND vault_name!=''", (t_id, bid))


def browser_login_answer(name: str, recorded: bool = False) -> str:
    out = (f"The member logged in in the browser themselves instead of saving “{name}” in the vault — the session "
           "is in this business's browser profile: `hcb browser open` the site and check with `hcb browser text` "
           "that you are logged in (no password to type).")
    if recorded:
        from . import browser_session
        out += " " + browser_session.WORDS["recorded"]
    return out


def saved_words(done: list[dict]) -> str:
    """The toast after the member saves an entry on the Vault page."""
    if any(d["list"] == "question" or d.get("resumed") for d in done):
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
           answer_fn: Callable[[int, str], None] | None = None, by: str = "the member saved",
           chosen: str = "") -> list[dict]:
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
        if row["kind"] in APP_KINDS:
            from . import connection_ask, connections
            if connections.offered() and connection_ask.apart(t, asked == chosen, broken=True)["vault_name"] != asked:
                continue
        if t["list"] == "checklist":
            if row.get("kind") == "signin":
                from . import signin
                if signin.draft_open_for_task(t["id"]):
                    continue
            with db._write_lock:
                cur = db.q1("SELECT status FROM tasks WHERE id=?", (t["id"],))
                if not cur or cur["status"] != "open":
                    continue
                db.x("UPDATE tasks SET status='done', updated_at=? WHERE id=?", (time.time(), t["id"]))
            events.emit("user", f"{by} “{row['name']}” in the vault — checklist item #{t['id']} is "
                        "done", business_id=bid)
            events.state(bid, "checklist")
            events.state(bid, "tasks")
            if asked in LISTING_ENTRIES:
                events.state(bid, "pictures")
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
    from . import vault_waits
    went = vault_waits.after_save({d["business_id"] for d in out}, business_id)
    return [{**d, "resumed": True} if d["business_id"] in went else d for d in out]
