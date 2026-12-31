from __future__ import annotations

import base64
import binascii
import contextlib
import datetime as dt
import json
import os
import pathlib
import re
import secrets
import sqlite3
import stat
import time
import unicodedata
import urllib.parse
from typing import Any, Callable, Iterable, Iterator, NamedTuple

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Body, HTTPException, Request

from . import app_access, config, db, vault
from .identity_data import (COUNTRIES, COUNTRY_NAMES, DEMONYMS, FIELD_WORDS, IN_CAPITALS, MONTHS, MONTHS_IN_DATE,
                            REGIONS)

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS identity_profiles (
    id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT '',
    made_for TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS identity_facts (
    profile_id TEXT NOT NULL, key TEXT NOT NULL, value BLOB NOT NULL, saved_at REAL NOT NULL,
    PRIMARY KEY (profile_id, key));
CREATE TABLE IF NOT EXISTS identity_files (
    id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, kind TEXT NOT NULL, meta BLOB, mime TEXT NOT NULL,
    size INTEGER NOT NULL, once INTEGER NOT NULL DEFAULT 0, registration_id TEXT, created_at REAL NOT NULL,
    expires_on TEXT);
CREATE INDEX IF NOT EXISTS identity_files_profile ON identity_files(profile_id, kind);
CREATE TABLE IF NOT EXISTS identity_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, profile_id TEXT NOT NULL, item TEXT NOT NULL,
    action TEXT NOT NULL, business_id TEXT, run_id TEXT, registration_id TEXT, host TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS identity_audit_profile ON identity_audit(profile_id, id);
""")

SEALED_INFO = b"hcb-vault/identity/v1"
FOLDER = "identity"
_OWN_FILE = re.compile(r"[0-9a-f]{32}\.bin")
FILE_MAX = 10 * 1024 * 1024
BODY_MAX = FILE_MAX * 4 // 3 + 64 * 1024
FILES_MAX = 40
PROFILES_MAX = 50
VALUE_MAX = 200
LABEL_MAX = 80
USED_SHOWN = 20
ORPHAN_GRACE = 600
ONCE_GRACE = 86_400
SAME_SAVE = 60
RUN_ROLE = "register"
REGISTRATION_KEYS = ("email", "phone", "phone_national", "username", "password")

WORDS: dict[str, Any] = {
    "title": "Company details & documents",
    "sub": ("When an agent registers a business on a website, the app fills in the form with these details. You are "
            "asked before each website gets them."),
    "stored": ("Stored encrypted. Robots are not given these values: the app types them. Other programs that run in "
               "your workspace could in principle read the store."),
    "open_computer": "On this computer robots can read what your user account can read.",
    "empty": "Nothing saved yet. Fill in what you have: the agent asks for the rest when a website needs it.",
    "add_profile": "Add another company or person",
    "new_title": "New company or person",
    "label": "Name for this set of details",
    "label_ph": "e.g. Main company",
    "label_default": "My company",
    "scope": "Who may use it",
    "scope_all": "All businesses",
    "scope_all_hint": "including businesses you add later",
    "scope_save": "Save",
    "scope_none": "Tick at least one business that may use these details.",
    "scope_bad": "One of the ticked businesses no longer exists. Reload the page and tick again.",
    "orphan": "No business uses these details any more: the business was deleted. Tick another one, or delete them.",
    "used_by": "Used by {names}",
    "nobody": "no business",
    "archived": "archived",
    "save": "Save",
    "saved": "Saved.",
    "saved_need": "Saved. An agent that waits for these details goes on once it has everything it asked for.",
    "nothing": "Nothing was entered.",
    "remove": "Remove",
    "remove_ask": "Remove the saved {label}?",
    "removed": "Removed.",
    "is_saved": "saved",
    "keep": "saved: leave empty to keep it",
    "show": "Show",
    "hide": "Hide",
    "count": "{n} of {all} saved",
    "none_saved": "nothing saved",
    "choose": "Choose…",
    "optional": "optional",
    "docs": "Documents",
    "docs_sub": "PDF, JPEG or PNG, up to 10 MB each.",
    "docs_empty": "No documents yet.",
    "doc_add": "Add document",
    "doc_kind": "What is it?",
    "doc_file": "File",
    "doc_expires": "Valid until (if it has a date)",
    "doc_upload": "Save document",
    "doc_none": "Choose a file first.",
    "doc_saved": "Saved: {label}.",
    "doc_replaced": "Saved: {label}. The older one was deleted.",
    "doc_delete": "Delete",
    "doc_delete_ask": "Delete this document ({label})? The file is removed from this workspace.",
    "doc_deleted": "Deleted.",
    "doc_line": "added {at} · {size}",
    "doc_until": "valid until {at}",
    "doc_expired": "expired",
    "doc_unreadable": "cannot be read: add it again",
    "delete": "Delete these details",
    "delete_ask": ("Delete “{label}” with all its details and documents? An agent that needs them for a registration "
                   "will ask you again."),
    "deleted": "Deleted.",
    "used": "Where these were used",
    "used_line": {"typed": "{item} typed on {host}", "uploaded": "{item} uploaded to {host}",
                  "mailed": "{item} sent by e-mail to {host}"},
    "no_host": "a website",
    "need_title": "The agent needs these details",
    "need_docs": "The agent needs these documents",
    "need_done": "Everything the agent asked for is saved.",
    "show_all": "Show all details",
    "back": "Back to the tasks of “{name}”",
    "which": "Whose details does the website get?",
    "gone": "These details were deleted. Enter them again below.",
    "unreadable": "cannot be read: enter it again",
    "e_none": "Those details no longer exist. Reload the page.",
    "e_file_none": "That document no longer exists. Reload the page.",
    "e_key": "“{key}” is not one of the details this page keeps.",
    "e_body": "The page sent something this app cannot read. Reload the page and try again.",
    "e_many": f"At most {PROFILES_MAX} sets of details. Delete one you no longer need.",
    "e_label": f"The name is too long: at most {LABEL_MAX} characters.",
    "e_long": "{label}: too long, at most {n} characters.",
    "e_lines": "{label}: one line only, without special characters.",
    "e_letters": "{label}: enter it in letters.",
    "e_choice": "{label}: choose one from the list.",
    "e_country": "{label}: choose a country from the list.",
    "e_region": "{label}: “{v}” is not a state of the US. Enter its name or its two letters.",
    "e_postal": "{label}: use 2 to 12 letters and digits.",
    "e_zip": "{label}: a US ZIP code has 5 digits, or 5 and 4 (12345-6789).",
    "e_site": "{label}: enter the address of the website, for example https://example.com.",
    "e_regno": "{label}: use letters, digits, spaces and - / . only.",
    "e_vat": "{label}: a VAT ID starts with two letters for the country, for example DE123456789.",
    "e_ein": "{label}: an EIN has 9 digits, for example 12-3456789.",
    "e_ein_ssn": "{label}: this looks like a Social Security number. An EIN has 2 digits, a dash and 7 digits.",
    "e_ein_no": "{label}: this number does not exist. Check the letter from the IRS (CP 575).",
    "e_ssn": "{label}: a Social Security number has 9 digits, for example 123-45-6789.",
    "e_ssn_itin": ("{label}: a Social Security number never starts with 9. This looks like an ITIN, and the app "
                   "does not enter one. If the agent asked for it, press “Not this: hand me the page” there and type it on "
                   "the website yourself."),
    "e_ssn_no": "{label}: this number cannot be a Social Security number. Check it for a typing mistake.",
    "e_id": "{label}: use 6 to 30 letters and digits, as printed on the document.",
    "e_date": "{label}: enter a real date.",
    "e_date_future": "{label}: this date is in the future.",
    "e_date_old": "{label}: this date is too long ago. Check the year.",
    "e_expires_past": "This document has expired: “Valid until” is in the past. Add a valid one.",
    "e_kind": "Choose what the document is.",
    "e_empty": "The file is empty.",
    "e_big": "The file is larger than 10 MB. Save a smaller copy and try again.",
    "e_heic": "This is an iPhone photo (HEIC), which websites do not take. Save it as JPEG or PDF and try again.",
    "e_word": "This is an office document. Save it as PDF and try again.",
    "e_type": "Only PDF, JPEG or PNG files can be saved here.",
    "e_files": f"At most {FILES_MAX} documents. Delete one you no longer need.",
    "e_disk": "The document could not be stored: the disk of this workspace did not take it. Try again later.",
    "e_disk_full": ("The document could not be stored: this workspace has no disk space left. Free some, then try "
                    "again."),
}

GROUPS: dict[str, tuple[str, str]] = {
    "contact": ("Contact person", "Who signs up for the business."),
    "company": ("Company", "As it is registered."),
    "address": ("Company address", ""),
    "tax": ("Tax numbers", "Asked by marketplaces and payment companies."),
    "home": ("Owner's home address", "Some websites check the owner's own address."),
    "person": ("Owner's birth date and ID numbers",
               "Only some websites ask for these, to check who owns the business."),
}

ENTITY_TYPES: dict[str, tuple[str, tuple[str, ...]]] = {
    "llc": ("LLC", ("Limited liability company", "Limited Liability Company (LLC)", "Limited liability company (LLC)",
                    "Single-member LLC", "Multi-member LLC", "limited_liability_company")),
    "corporation": ("Corporation", ("Corporation (Inc.)", "Inc.", "C Corporation", "C-Corporation", "C Corp", "C-Corp",
                                    "S Corporation", "S Corp", "Private corporation", "Incorporated")),
    "ltd": ("Private limited company", ("Limited company", "Private limited company (Ltd)", "Ltd", "Ltd.", "Limited",
                                        "GmbH", "SARL", "SRL", "S.r.l.", "Sp. z o.o.", "ТОВ", "ООО", "Private company",
                                        "Company", "Private limited", "Limited liability company")),
    "plc": ("Public company", ("Public limited company", "PLC", "Public corporation", "AG", "SA", "S.A.", "SpA",
                               "Publicly traded company")),
    "partnership": ("Partnership", ("General partnership", "Limited partnership", "LLP", "LP",
                                    "Limited liability partnership")),
    "sole_prop": ("Sole proprietor", ("Sole proprietorship", "Sole trader", "Self-employed", "Self employed",
                                      "Einzelunternehmen", "Einzelunternehmer", "Entrepreneur individuel", "Autónomo",
                                      "Ditta individuale",
                                      "Jednoosobowa działalność gospodarcza", "ФОП", "ИП", "Individual entrepreneur",
                                      "Individual/Sole proprietor", "Individual / Sole proprietor")),
    "nonprofit": ("Non-profit organization", ("Nonprofit", "Non-profit", "Nonprofit organization", "Charity",
                                              "Non-profit corporation")),
    "individual": ("No company: a private person", ("Individual", "Personal", "Private person", "Private individual",
                                                    "Private", "Person", "Privatperson", "Particulier", "Particular",
                                                    "Privato", "Osoba fizyczna", "Osoba prywatna", "Фізична особа",
                                                    "Физическое лицо")),
}


class Missing(LookupError):
    """A detail or a document that is not there (or cannot be read, or has expired): `keys` are the stored facts, or the document kinds, the member has to enter."""

    def __init__(self, keys: Iterable[str], unreadable: bool = False):
        self.keys, self.unreadable = list(keys), unreadable
        super().__init__(", ".join(label(k) + (f" ({WORDS['doc_unreadable' if k in DOCS else 'unreadable']})"
                                               if unreadable else "") for k in self.keys))


class Unknown(ValueError):
    """A key that is no fact, no derived key and no document kind."""


class Refused(ValueError):
    """What the member entered is not taken: `errors` in words, `fields` {key: words}."""

    def __init__(self, errors: list[str], fields: dict[str, str] | None = None, status: int = 422):
        self.errors, self.fields, self.status = errors, fields or {}, status
        super().__init__("\n".join(errors))



def _digits(v: str) -> str:
    return re.sub(r"\D", "", v)


def _text(v: str, name: str, _facts: dict) -> str:
    if not any(c.isalnum() for c in v):
        raise ValueError(WORDS["e_letters"].format(label=name))
    return v


def _name(v: str, name: str, _facts: dict) -> str:
    if not any(c.isalpha() for c in v):
        raise ValueError(WORDS["e_letters"].format(label=name))
    return v


def _entity(v: str, name: str, _facts: dict) -> str:
    if v not in ENTITY_TYPES:
        raise ValueError(WORDS["e_choice"].format(label=name))
    return v


def _country(v: str, name: str, _facts: dict) -> str:
    code = v.upper()
    if code not in COUNTRIES:
        raise ValueError(WORDS["e_country"].format(label=name))
    return code


def _region(country_key: str) -> Callable:
    def check(v: str, name: str, facts: dict) -> str:
        names = REGIONS.get(facts.get(country_key) or "") or {}
        code = _bare(v).upper()
        full = next((n for n in names.values() if n.casefold() == v.casefold()), "")
        if full or code in names:
            return full or code
        if facts.get(country_key) == "US":
            raise ValueError(WORDS["e_region"].format(label=name, v=v[:40]))
        return v
    return check


def _postal(country_key: str) -> Callable:
    def check(v: str, name: str, facts: dict) -> str:
        if facts.get(country_key) == "US":
            m = re.fullmatch(r"(\d{5})(?:[-\s]?(\d{4}))?", v)
            if not m:
                raise ValueError(WORDS["e_zip"].format(label=name))
            return m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,10}[A-Za-z0-9]", v):
            raise ValueError(WORDS["e_postal"].format(label=name))
        return v.upper()
    return check


def _site(v: str, name: str, _facts: dict) -> str:
    v = v if re.match(r"(?i)https?://", v) else f"https://{v}"
    try:
        u = urllib.parse.urlsplit(v)
        host = u.hostname or ""
        ok = u.scheme.lower() in ("http", "https") and "." in host.strip(".") and not u.username and \
            u.password is None and not re.search(r"\s", v)
        u.port
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(WORDS["e_site"].format(label=name))
    return v


def _regno(v: str, name: str, _facts: dict) -> str:
    if not re.fullmatch(r"[^\W_][\w ./-]{0,59}", v) or not any(c.isalnum() for c in v):
        raise ValueError(WORDS["e_regno"].format(label=name))
    return v


def _vat(v: str, name: str, _facts: dict) -> str:
    s = re.sub(r"[\s.-]", "", v).upper()
    if not re.fullmatch(r"[A-Z]{2,3}[A-Z0-9+*]{2,15}", s) or not any(c.isdigit() for c in s):
        raise ValueError(WORDS["e_vat"].format(label=name))
    return s


def _ein(v: str, name: str, _facts: dict) -> str:
    if re.fullmatch(r"\d{3}[-\s]\d{2}[-\s]\d{4}", v):
        raise ValueError(WORDS["e_ein_ssn"].format(label=name))
    if not re.fullmatch(r"\d{2}[-\s]?\d{7}", v):
        raise ValueError(WORDS["e_ein"].format(label=name))
    d = _digits(v)
    if d.startswith("00") or len(set(d)) == 1:
        raise ValueError(WORDS["e_ein_no"].format(label=name))
    return f"{d[:2]}-{d[2:]}"


_SSN_FAKE = frozenset({"078051120", "219099999", "123456789", "457555462"})


def is_itin(v: Any) -> bool:
    """A taxpayer number for somebody without a Social Security number: written like one, and it starts with 9."""
    d = _digits(str(v or ""))
    return len(d) == 9 and d[0] == "9"


def _ssn(v: str, name: str, _facts: dict) -> str:
    if not re.fullmatch(r"\d{3}[-\s]?\d{2}[-\s]?\d{4}", v):
        raise ValueError(WORDS["e_ssn"].format(label=name))
    d = _digits(v)
    if d[0] == "9":
        raise ValueError(WORDS["e_ssn_itin"].format(label=name))
    if d[:3] in ("000", "666") or d[3:5] == "00" or d[5:] == "0000" or len(set(d)) == 1 or d in _SSN_FAKE:
        raise ValueError(WORDS["e_ssn_no"].format(label=name))
    return f"{d[:3]}-{d[3:5]}-{d[5:]}"


def _id_number(v: str, name: str, _facts: dict) -> str:
    if not re.fullmatch(r"[^\W_][\w ./-]{4,28}[^\W_]", v) or len(_bare(v)) < vault.SECRET_MIN or \
            not any(c.isdigit() for c in v):
        raise ValueError(WORDS["e_id"].format(label=name))
    return v.upper()


def _day(v: str) -> dt.date | None:
    try:
        return dt.date.fromisoformat(v) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else None
    except ValueError:
        return None


def _today() -> dt.date:
    return dt.date.fromtimestamp(time.time())


def _past(oldest: int, ahead: int = -1) -> Callable:
    def check(v: str, name: str, _facts: dict) -> str:
        d = _day(v)
        if d is None:
            raise ValueError(WORDS["e_date"].format(label=name))
        if d > _today() + dt.timedelta(days=ahead):
            raise ValueError(WORDS["e_date_future"].format(label=name))
        if d.year < oldest:
            raise ValueError(WORDS["e_date_old"].format(label=name))
        return v
    return check



def _fact(group: str, name: str, item: str, check: Callable, *, hint: str = "", sensitive: bool = False,
          kind: str = "text", optional: bool = False) -> dict:
    return {"group": group, "label": name, "hint": hint, "sensitive": sensitive, "item": item, "check": check,
            "kind": kind, "optional": optional}


FACTS: dict[str, dict] = {
    "first_name": _fact("contact", "First name", "contact", _name),
    "last_name": _fact("contact", "Last name", "contact", _name),
    "job_title": _fact("contact", "Job title", "contact", _name, hint="e.g. Owner"),
    "legal_name": _fact("company", "Legal name", "company", _text, hint="As in the company register."),
    "trade_name": _fact("company", "Trade name", "company", _text, hint="Only if customers know it by another name.",
                        optional=True),
    "entity_type": _fact("company", "Type of company", "company", _entity, kind="choice"),
    "registration_number": _fact("company", "Registration number", "company", _regno),
    "formation_date": _fact("company", "Founded on", "company", _past(1600, ahead=1), kind="date"),
    "website": _fact("company", "Website", "company", _site, hint="https://…"),
    "country": _fact("address", "Country", "company", _country, kind="country"),
    "address_line1": _fact("address", "Street and number", "company", _text),
    "address_line2": _fact("address", "Suite, floor, unit", "company", _text, optional=True),
    "city": _fact("address", "City", "company", _name),
    "region": _fact("address", "State or region", "company", _region("country")),
    "postal_code": _fact("address", "Postal code", "company", _postal("country")),
    "ein": _fact("tax", "EIN (US tax number)", "tax", _ein, hint="9 digits, from the IRS.", sensitive=True),
    "vat_id": _fact("tax", "VAT ID", "tax", _vat, hint="e.g. DE123456789"),
    "home_country": _fact("home", "Home country", "home", _country, kind="country"),
    "home_line1": _fact("home", "Home street and number", "home", _text),
    "home_line2": _fact("home", "Home apartment, floor", "home", _text, optional=True),
    "home_city": _fact("home", "Home city", "home", _name),
    "home_region": _fact("home", "Home state or region", "home", _region("home_country")),
    "home_postal_code": _fact("home", "Home postal code", "home", _postal("home_country")),
    "nationality": _fact("person", "Nationality", "home", _country, kind="country"),
    "date_of_birth": _fact("person", "Date of birth", "birth", _past(1900), sensitive=True, kind="date"),
    "ssn": _fact("person", "Social Security number (US)", "ssn", _ssn, sensitive=True),
    "id_number": _fact("person", "ID or passport number", "home", _id_number, hint="As printed on the document.",
                       sensitive=True),
}
for _k in FACTS:
    FACTS[_k]["field_words"] = FIELD_WORDS[_k]

DOCS: dict[str, dict] = {k: {"label": v, "sensitive": True, "item": "documents", "field_words": FIELD_WORDS[k]}
                         for k, v in {
    "id_front": "ID, front side",
    "id_back": "ID, back side",
    "passport": "Passport",
    "company_registration": "Company registration",
    "ein_letter": "EIN letter from the IRS",
    "proof_of_address": "Proof of address",
    "bank_statement": "Bank statement",
    "other": "Another document",
}.items()}
MANY = ("other",)

US_ADDRESS = ("region", "postal_code")
COUNTRY_OF = {"country": US_ADDRESS, "home_country": ("home_region", "home_postal_code")}


def _address(get: Callable[[str], str]) -> str:
    country = get("country")
    parts = [get("address_line1"), get("address_line2")]
    city = get("city")
    rest = [_quiet(get, k) if country != "US" else get(k) for k in US_ADDRESS]
    if country == "US":
        parts.append(f"{city}, {_region_code('US', rest[0])} {rest[1]}")
    else:
        parts += [" ".join(x for x in (rest[1], city) if x), rest[0]]
    return ", ".join(x for x in (*parts, COUNTRIES[country][1]) if x)


def _quiet(get: Callable[[str], str], key: str) -> str:
    try:
        return get(key)
    except Missing:
        return ""


def _date_as(key: str, form: str) -> Callable:
    return lambda get: _strf(dt.date.fromisoformat(get(key)), form)


def _strf(d: dt.date, form: str) -> str:
    return form.format(y=f"{d.year:04d}", m=f"{d.month:02d}", d=f"{d.day:02d}")


def _letters(s: str) -> str:
    return re.sub(r"[\W_]+", "", "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)))


def _part(key: str, a: int, b: int) -> Callable:
    return lambda get: _digits(get(key))[a:b]


DERIVED: dict[str, tuple[str, str, Callable[[Callable[[str], str]], str]]] = {
    "full_name": ("Full name", "first_name", lambda get: f"{get('first_name')} {get('last_name')}"),
    "trade_name_plain": ("Trade name, letters and digits only", "trade_name", lambda get: _letters(get("trade_name"))),
    "full_address": ("Company address in one line", "address_line1", _address),
    "country_code": ("Country (two letters)", "country", lambda get: get("country")),
    "region_code": ("State (short)", "region", lambda get: _region_code(_quiet(get, "country"), get("region"))),
    "formation_us": ("Founded on (MM/DD/YYYY)", "formation_date", _date_as("formation_date", "{m}/{d}/{y}")),
    "formation_eu": ("Founded on (DD/MM/YYYY)", "formation_date", _date_as("formation_date", "{d}/{m}/{y}")),
    "ein_digits": ("EIN, digits only", "ein", _part("ein", 0, 9)),
    "dob_year": ("Year of birth", "date_of_birth", _date_as("date_of_birth", "{y}")),
    "dob_month": ("Month of birth", "date_of_birth", _date_as("date_of_birth", "{m}")),
    "dob_day": ("Day of birth", "date_of_birth", _date_as("date_of_birth", "{d}")),
    "dob_us": ("Date of birth (MM/DD/YYYY)", "date_of_birth", _date_as("date_of_birth", "{m}/{d}/{y}")),
    "dob_eu": ("Date of birth (DD/MM/YYYY)", "date_of_birth", _date_as("date_of_birth", "{d}/{m}/{y}")),
    "dob_dots": ("Date of birth (DD.MM.YYYY)", "date_of_birth", _date_as("date_of_birth", "{d}.{m}.{y}")),
    "dob_iso": ("Date of birth (YYYY-MM-DD)", "date_of_birth", lambda get: get("date_of_birth")),
    "ssn_digits": ("SSN, digits only", "ssn", _part("ssn", 0, 9)),
    "ssn_last4": ("SSN, last 4 digits", "ssn", _part("ssn", 5, 9)),
    "ssn_part1": ("SSN, first 3 digits", "ssn", _part("ssn", 0, 3)),
    "ssn_part2": ("SSN, middle 2 digits", "ssn", _part("ssn", 3, 5)),
    "ssn_part3": ("SSN, last 4 digits", "ssn", _part("ssn", 5, 9)),
    "home_country_code": ("Home country (two letters)", "home_country", lambda get: get("home_country")),
    "home_region_code": ("Home state (short)", "home_region",
                         lambda get: _region_code(_quiet(get, "home_country"), get("home_region"))),
}

CONSENT_ITEM: dict[str, str] = {
    **{k: f["item"] for k, f in FACTS.items()},
    **{k: FACTS[base]["item"] for k, (_l, base, _f) in DERIVED.items()},
    **{k: "contact" for k in ("email", "phone", "phone_national", "username")},
    **{k: d["item"] for k, d in DOCS.items()},
}


def label(key: str) -> str:
    if key in FACTS:
        return FACTS[key]["label"]
    return DERIVED[key][0] if key in DERIVED else DOCS[key]["label"] if key in DOCS else key


def base(key: str) -> str:
    """The stored fact a derived key is made from; a fact and a document kind are their own."""
    return DERIVED[key][1] if key in DERIVED else key


def sensitive(key: str) -> bool:
    """Whether a value is typed as dots, masked, logged, and only into a field that asks for it."""
    if key in DOCS:
        return True
    k = base(key)
    if k not in FACTS:
        raise Unknown(key)
    return FACTS[k]["sensitive"]


def field_words(key: str) -> tuple[str, ...]:
    """The words a field must hold before this goes into it (names_field reads them)."""
    if key in DOCS:
        return DOCS[key]["field_words"]
    if key == "full_name":
        return FIELD_WORDS["full_name"]
    k = base(key)
    if k not in FACTS:
        raise Unknown(key)
    return FACTS[k]["field_words"]



def _fold(s: str) -> str:
    """Small letters, no accents, every other sign a space."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    return " ".join(re.sub(r"[\W_]+", " ", s).split())


def _apart(s: str) -> str:
    """`dateOfBirth`, `SSNlast4`, `user_ein` as separate words."""
    s = re.sub(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])", " ", s)
    s = re.sub(r"([a-zа-яіїєґ])([A-ZА-ЯІЇЄҐ])", r"\1 \2", s)
    return re.sub(r"([A-Z]{2,})([A-Z][a-z])", r"\1 \2", s)


def _names(word: str, text: str) -> bool:
    f = _fold(word)
    if not f:
        return False
    code = not re.search(r"\s", text.strip())
    if f in IN_CAPITALS and not code:
        shouted = text.upper() == text and len(text.split()) > 2
        return not shouted and re.search(rf"(?<!\w){re.escape(word.upper())}(?!\w)", text) is not None
    end = "" if len(f.split()[-1]) > 5 else r"(?!\w)"
    rx = re.compile(rf"(?<!\w){re.escape(f)}{end}")
    if rx.search(_fold(text)) or rx.search(_fold(_apart(text))):
        return True
    tight = f.replace(" ", "")
    return code and len(tight) >= 8 and tight in _fold(text).replace(" ", "")


def names_field(words: Iterable[str], texts: Iterable[str | None]) -> bool:
    """Whether one of a field's own texts (label, name, id, autocomplete, placeholder, nearest text) holds one of `words` (field_words): the app types a sensitive value only where the site asks for it."""
    seen = [t for t in (str(x or "").strip()[:400] for x in texts) if t]
    return any(_names(w, t) for t in seen for w in words)



ON_CHANGE: list[Callable[[str], Any]] = []
_births: dict[str, Any] = {"at": 0.0, "gen": -1, "values": [], "re": None}
_opened: dict[str, tuple] = {}
OPENED_MAX = 2000
_UNREADABLE = object()


def _box() -> Fernet:
    return vault.sealer(SEALED_INFO)


def _seal(s: str) -> bytes:
    return _box().encrypt(s.encode())


def _open(b: Any) -> Any:
    """The stored value, or _UNREADABLE — never an empty one for a value that is there."""
    try:
        return _box().decrypt(bytes(b)).decode()
    except (InvalidToken, TypeError, ValueError):
        return _UNREADABLE


@contextlib.contextmanager
def _tx() -> Iterator[sqlite3.Connection]:
    """One transaction under the app's write lock: all of it is stored, or nothing."""
    try:
        with db._write_lock:
            conn = db.connect()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
    finally:
        vault.forget_known()


def _changed(pid: str) -> None:
    """After every save and delete: the masks read the values again, and whoever waits for a detail hears of it."""
    vault.forget_known()
    for fn in tuple(ON_CHANGE):
        try:
            fn(pid)
        except Exception as e:
            print(f"[identity] a listener failed after a save: {type(e).__name__}: {e}", flush=True)


def profile(pid: str | None) -> dict | None:
    return db.q1("SELECT * FROM identity_profiles WHERE id=?", (pid,)) if pid else None


def _profile(pid: str | None) -> dict:
    p = profile(pid)
    if not p:
        raise Refused([WORDS["e_none"]], status=404)
    return p


def _may(scope: str | None, bid: str | None) -> bool:
    """Whether a business may use a profile of this scope — an empty one is nobody's (vault.is_all reads it as all)."""
    s = (scope or "").strip()
    return bool(bid) and bool(s) and (s == vault.SCOPE_ALL or bid in vault.scope_ids(s))


def usable(pid: str | None, bid: str | None) -> bool:
    p = profile(pid)
    return bool(p) and _may(p["scope"], bid)


def profiles(bid: str | None = None) -> list[dict]:
    """The profiles (those business `bid` may use), oldest first: id, label, scope, created_at, updated_at, `facts` (the keys that are saved and can be read) and `docs` (the kinds that are there and valid)."""
    out = []
    for p in db.q("SELECT * FROM identity_profiles ORDER BY created_at, id"):
        if bid is not None and not _may(p["scope"], bid):
            continue
        have = _stored(p["id"])
        docs = {r["kind"] for r in _file_rows(p["id"]) if not _expired(r) and _readable(r)}
        out.append({**p, "facts": [k for k in FACTS if isinstance(have.get(k), str)],
                    "docs": [k for k in DOCS if k in docs]})
    return out


def _stored(pid: str) -> dict[str, Any]:
    """{key: the stored value, or _UNREADABLE}."""
    return {r["key"]: _open(r["value"]) for r in
            db.q("SELECT key, value FROM identity_facts WHERE profile_id=?", (pid,)) if r["key"] in FACTS}


def saved(pid: str | None, key: str) -> bool:
    """Whether the member entered this very detail (`missing` counts one that another stands in for)."""
    return bool(pid) and isinstance(_stored(pid).get(key), str)


def _getter(have: dict[str, Any]) -> Callable[[str], str]:
    def get(key: str) -> str:
        v = have.get(key)
        if v is _UNREADABLE:
            raise Missing([key], unreadable=True)
        if v:
            return v
        if key == "trade_name":
            return get("legal_name")
        if key == "legal_name" and have.get("entity_type") in ("individual", "sole_prop"):
            return f"{get('first_name')} {get('last_name')}"
        if FACTS[key]["optional"]:
            return ""
        raise Missing([key])
    return get


def _raw(have: dict[str, Any], key: str) -> str:
    """`key` in its stored form, or made from the stored ones; raises Missing with every stored key that lacks."""
    get = _getter(have)
    if key in FACTS:
        return get(key)
    if key not in DERIVED:
        raise Unknown(key)
    gaps: set[str] = set()
    unreadable = False
    for _ in range(len(FACTS)):
        try:
            v = DERIVED[key][2](get)
        except Missing as e:
            gaps.update(e.keys)
            unreadable = unreadable or e.unreadable
            get = _getter({**have, **{k: _STAND_IN.get(k, "1") for k in gaps}})
            continue
        if not gaps:
            return v
        break
    raise Missing([k for k in FACTS if k in gaps], unreadable=unreadable)


_STAND_IN = {"country": "US", "home_country": "US", "date_of_birth": "2000-01-01", "formation_date": "2000-01-01"}


def value(pid: str, key: str) -> str:
    """A fact or derived key as it is typed into a form (a country by its name)."""
    v = _raw(_stored(pid), key)
    if key in ("country", "home_country"):
        return COUNTRIES[v][1]
    if key == "nationality":
        return DEMONYMS.get(v) or COUNTRIES[v][1]
    if key == "entity_type":
        return ENTITY_TYPES[v][1][0] if v == "individual" else ENTITY_TYPES[v][0]
    return v


def missing(pid: str | None, keys: Iterable[str] = (), docs: Iterable[str] = (),
            registration_id: str | None = None) -> dict[str, list[str]]:
    have = _stored(pid) if pid else {}
    gaps: set[str] = set()
    for k in keys:
        if k in REGISTRATION_KEYS:
            continue
        try:
            _raw(have, k)
        except Missing as e:
            gaps.update(e.keys)
    lack = []
    for k in docs:
        if k not in DOCS:
            raise Unknown(k)
        if not pid or _file_of(pid, k, registration_id) is None:
            lack.append(k)
    return {"facts": [k for k in FACTS if k in gaps], "docs": [k for k in DOCS if k in lack]}


def _bare(v: str) -> str:
    return re.sub(r"[\W_]+", "", v)


def _region_code(country: str, v: str) -> str:
    names = REGIONS.get(country) or {}
    if v.upper() in names:
        return v.upper()
    return next((c for c, n in names.items() if n.casefold() == v.casefold()), v)


def _country_forms(code: str) -> list[str]:
    return [COUNTRIES[code][1], code, COUNTRIES[code][0], *COUNTRY_NAMES.get(code, ())]


def _birth_forms(iso: str) -> list[str]:
    """Every way a page or a robot may write the date: numbers in the three orders, and the month by name."""
    d = dt.date.fromisoformat(iso)
    y, yy = f"{d.year:04d}", f"{d.year % 100:02d}"
    out = [iso]
    for sep in ("/", ".", "-", " "):
        for dd, mm in ((f"{d.day:02d}", f"{d.month:02d}"), (str(d.day), str(d.month))):
            out += [sep.join((mm, dd, y)), sep.join((dd, mm, y)), sep.join((y, mm, dd))]
            if sep != " ":
                out += [sep.join((mm, dd, yy)), sep.join((dd, mm, yy))]
    out += [f"{d.month:02d}{d.day:02d}{y}", f"{d.day:02d}{d.month:02d}{y}", f"{y}{d.month:02d}{d.day:02d}"]
    for lang, names in MONTHS_IN_DATE.items():
        for name in {names[d.month - 1], *((names[d.month - 1][:3],) if lang == "en" else ())}:
            for dd in {str(d.day), f"{d.day:02d}"}:
                if lang == "en":
                    end = "th" if 11 <= d.day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(d.day % 10, "th")
                    out += [f"{name} {dd}, {y}", f"{name} {dd} {y}", f"{dd} {name} {y}", f"{dd} {name}, {y}",
                            f"{dd}-{name}-{y}", f"{name} {d.day}{end}, {y}", f"{d.day}{end} {name} {y}"]
                elif lang == "de":
                    out += [f"{dd}. {name} {y}", f"{dd} {name} {y}"]
                elif lang == "es":
                    out += [f"{dd} de {name} de {y}", f"{dd} de {name} del {y}", f"{dd} {name} {y}"]
                else:
                    out.append(f"{dd} {name} {y}")
    return _once(out)


_GAP = r"(?:\s|\+|%(?:25)?20|%C2%A0|\\u00a0|&nbsp;)"
_SIGN = r"(?:\\?/|[.\-\u2010-\u2015\u2212]|%(?:25)?2[DEF]|%E2%80%9[0-5]|\\u201[0-5]|&#(?:47|x2F);)"
_SIGNED = rf"{_GAP}{{0,3}}{_SIGN}{_GAP}{{0,3}}"
_CUT = rf"(?:{_SIGNED}|{_GAP}{{1,3}})"
_LOOSE = rf"(?:{_GAP}|{_SIGN}|,|%2C)"
_WORD = rf"(?:(?:de|del|of|the){_LOOSE}{{1,3}})?"
_APO = r"(?:['’]|%27|&#39;)"


def _birth_re(iso: str) -> str:
    """The date in any writing of _birth_forms and with any of those cuts."""
    d = dt.date.fromisoformat(iso)
    y, yy = f"{d.year:04d}", f"{d.year % 100:02d}"
    dd, mm = (f"0?{n}" if n < 10 else str(n) for n in (d.day, d.month))
    names = {n[d.month - 1] for n in (*MONTHS.values(), *MONTHS_IN_DATE.values())}
    name = f"(?:{'|'.join(sorted({x[:3] for n in names for x in (n.casefold(), _fold(n))}))})[^\\W\\d_]{{0,9}}\\.?"
    nth = "(?:st|nd|rd|th|er|º|°|ª)?"
    number = "|".join((
        *(_CUT.join(x) for x in ((mm, dd, y), (dd, mm, y), (y, mm, dd))),
        *(_SIGNED.join(x) for x in ((mm, dd, yy), (dd, mm, yy), (yy, mm, dd))),
        f"{d.month:02d}{d.day:02d}{y}", f"{d.day:02d}{d.month:02d}{y}", f"{y}{d.month:02d}{d.day:02d}",
        rf"{dd}{nth}{_LOOSE}{{0,3}}{_WORD}{name}{_LOOSE}{{0,3}}{_WORD}(?:{y}|{_APO}{yy})",
        rf"{dd}{_SIGNED}{name}{_SIGNED}{yy}", rf"{y}{_LOOSE}{{0,3}}{name}{_LOOSE}{{0,3}}{dd}{nth}"))
    named = "|".join((
        rf"{name}{_LOOSE}{{0,3}}{_WORD}{dd}{nth}{_LOOSE}{{1,3}}{_WORD}(?:{y}|{_APO}{yy})",
        rf"{name}{_SIGNED}{dd}{_SIGNED}{yy}"))
    return rf"(?:(?:(?<!\d)|(?<=%20))(?:{number})|(?<![^\W\d_])(?:{named}))(?!\d)"


def _birth_hidden(iso: str) -> list[str]:
    """_birth_forms and those of the other cuts that a list of strings can say (`mask_strings`: the browser compares without case)."""
    d = dt.date.fromisoformat(iso)
    y, yy = f"{d.year:04d}", f"{d.year % 100:02d}"
    out = _birth_forms(iso)
    for dd, mm in ((f"{d.day:02d}", f"{d.month:02d}"), (str(d.day), str(d.month))):
        for sep in ("%2F", "%2E", "%2D", "%20", "+", "\\/", " / ", " - ", " . ", "\u00a0", "\u2010", "\u2011", "\u2013",
                    "\u2212"):
            out += [sep.join((mm, dd, y)), sep.join((dd, mm, y)), sep.join((y, mm, dd))]
            if sep in ("%2F", "\\/", " / "):
                out += [sep.join((mm, dd, yy)), sep.join((dd, mm, yy))]
        for name in (MONTHS["en"][d.month - 1], MONTHS["en"][d.month - 1][:3]):
            for sep in ("-", "/", ".", "\u00a0"):
                out += [sep.join((name, dd, y)), sep.join((dd, name, y))]
                if sep in "-/":
                    out += [sep.join((name, dd, yy)), sep.join((dd, name, yy))]
            out += [f"{y} {name} {dd}", f"{y}-{name}-{dd}"]
    return _once(out)


def _once(vals: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for v in vals if v))


def _number_forms(key: str, v: str) -> list[str]:
    d = _bare(v)
    if key in ("ssn", "ein"):
        cut = (d[:3], d[3:5], d[5:]) if key == "ssn" else (d[:2], d[2:])
        return _once([v, *(x.join(cut) for x in (" ", ".", "-", "\u00a0", "\u2011", "\u2013", " - ")), d])
    out = [v, re.sub(r"[\W_]+", " ", v), re.sub(r"[\W_]+", "-", v), d]
    at = range(1, len(d)) if len(d) >= 8 else [i for i in range(1, len(d)) if d[i - 1].isdigit() != d[i].isdigit()]
    cuts = [(d[:i], d[i:]) for i in at]
    if len(d) >= 8:
        cuts += [tuple(d[i:i + n] for i in range(0, len(d), n)) for n in (2, 3, 4)]
    out += [x.join(c) for c in cuts for x in (" ", "-")]
    return _once([*out, *(x.lower() for x in out)])


def spellings(pid: str, key: str) -> list[str]:
    """Every form the app can make of a fact, the likeliest first: what a drop-down list is searched for, and — for a sensitive one — what is masked."""
    have = _stored(pid)
    v = _raw(have, key)
    if key in ("country", "home_country", "country_code", "home_country_code"):
        return _once(_country_forms(v))
    if key == "nationality":
        return _once([DEMONYMS.get(v, ""), *_country_forms(v)])
    if key in ("region", "home_region", "region_code", "home_region_code"):
        c = have.get("home_country" if key.startswith("home_") else "country")
        code = _region_code(c if isinstance(c, str) else "", v)
        name = (REGIONS.get(c if isinstance(c, str) else "") or {}).get(code, "")
        return _once([code, name, v] if key.endswith("_code") else [v, name, code])
    if key == "entity_type":
        names = [ENTITY_TYPES[v][0], *ENTITY_TYPES[v][1]]
        return _once([*names[1:], names[0]] if v == "individual" else names)
    if key in ("ssn", "ein", "id_number", "ssn_digits", "ein_digits"):
        return _once([v, *_number_forms(base(key), v)])
    if key == "dob_month":
        m = int(v)
        return _once([v, str(m), MONTHS["en"][m - 1], MONTHS["en"][m - 1][:3], *(n[m - 1] for n in MONTHS.values()),
                      *(n[m - 1] for n in MONTHS_IN_DATE.values())])
    if key == "dob_day":
        return _once([v, str(int(v))])
    if key == "date_of_birth" or key in ("dob_us", "dob_eu", "dob_dots", "dob_iso"):
        return _once([v, *_birth_forms(have["date_of_birth"])])
    if key in ("formation_date", "formation_us", "formation_eu"):
        return _once([v, *_birth_forms(have["formation_date"])])
    if key in ("full_name",):
        a, z = have["first_name"], have["last_name"]
        return _once([v, f"{z} {a}", f"{z}, {a}"])
    if key == "website":
        short = re.sub(r"(?i)^https?://", "", v).rstrip("/")
        return _once([v, v.rstrip("/"), short, re.sub(r"(?i)^www\.", "", short)])
    if key in ("postal_code", "home_postal_code"):
        return _once([v, _bare(v), v[:5] if re.fullmatch(r"\d{5}-\d{4}", v) else ""])
    if key == "vat_id":
        return _once([v, re.sub(r"^[A-Z]+", "", v)])
    return [v]



def _sealed_values(keys: tuple[str, ...], pid: str | None = None) -> list[tuple[str, str]]:
    marks = ",".join("?" * len(keys))
    try:
        rows = db.q(f"SELECT key, value FROM identity_facts WHERE key IN ({marks})" + (" AND profile_id=?" if pid else ""),
                    (*keys, *((pid,) if pid else ())))
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []
        raise
    return [(r["key"], v) for r in rows if isinstance(v := _open(r["value"]), str)]


def secret_values(pid: str | None = None) -> list[str]:
    """Every saved SSN, EIN and ID number, with and without separators: masked wherever a Vault value is (vault.known_values takes them in, and through it the support, contract and robots' texts)."""
    out = [f for k, v in _sealed_values(("ssn", "ein", "id_number"), pid) for f in _number_forms(k, v)]
    return sorted({v for v in out if len(v) >= vault.SECRET_MIN}, key=len, reverse=True)


def _births_now() -> tuple[list[str], re.Pattern | None]:
    """(every saved birth date in its spellings, the pattern that finds them); kept as vault.known_values keeps its own."""
    for _ in range(vault.KNOWN_READS):
        now, gen, kept = time.time(), vault.known_gen(), dict(_births)
        if kept["at"] and kept.get("gen") == gen and now - kept["at"] < vault.KNOWN_TTL:
            return kept["values"], kept["re"]
        saved = _once(v for _k, v in _sealed_values(("date_of_birth",)))
        vals = sorted({f for v in saved for f in _birth_hidden(v)}, key=len, reverse=True)
        rx = re.compile("|".join(_birth_re(v) for v in saved), re.I) if saved else None
        if vault.known_gen() == gen:
            _births.update(at=now, gen=gen, values=vals, re=rx)
            break
    return vals, rx


def birth_values() -> list[str]:
    """Every saved birth date in all its spellings, the longest first — for the exports and a registration's own texts only (redact_run)."""
    return list(_births_now()[0])


def mask_birth(text: str, mask: str | Callable[[str], str] = vault.MASK) -> str:
    """`text` without any saved birth date, however it is written there (_birth_re)."""
    rx = _births_now()[1] if text else None
    return rx.sub((lambda m: mask(m[0])) if callable(mask) else (lambda _m: mask), text) if rx else text


def mask_birth_deep(v: Any, mask: str = vault.MASK) -> Any:
    """`mask_birth` through a JSON-like value."""
    rx = _births_now()[1]
    return _mask_deep(v, rx, mask) if rx else v


def _mask_deep(v: Any, rx: re.Pattern, mask: str) -> Any:
    if isinstance(v, str):
        return rx.sub(lambda _m: mask, v)
    if isinstance(v, (list, tuple)):
        return [_mask_deep(x, rx, mask) for x in v]
    if isinstance(v, dict):
        return {k: _mask_deep(x, rx, mask) for k, x in v.items()}
    return v


def mask_strings(pid: str) -> list[str]:
    """What a picture or a text of a registration's page may not show (the browser's `mask`): this profile's SSN, EIN, ID number and birth date in every spelling."""
    births = [f for _k, v in _sealed_values(("date_of_birth",), pid) for f in _birth_hidden(v)]
    return _once([*secret_values(pid), *sorted(births, key=len, reverse=True)])


def is_register(role: str | None) -> bool:
    return (role or "").partition(":")[0] == RUN_ROLE


def redact_run(v: Any, run_id: str | None, *, own: bool = False) -> Any:
    """A value a robot reads, or an event of its run: the saved birth dates masked when it is a registration's (role `register:<id>`) — in no other run: that day is an ordinary day in every business's data."""
    try:
        if not run_id or not birth_values():
            return v
        r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,))
        if not r or not is_register(r["role"]):
            return v
        from . import registration_records
        reg = registration_records.of_role(r["role"]) if own else None
        if not reg:
            return mask_birth_deep(v)
        saved = [d for _k, d in _sealed_values(("date_of_birth",), reg["profile_id"])] if reg["profile_id"] else []
        return _mask_deep(v, re.compile("|".join(map(_birth_re, saved)), re.I), vault.MASK) if saved else v
    except Exception:
        return v



def _scope(want: Any, had: str = "") -> str:
    try:
        s = vault.normalize_scope(want)
    except ValueError as e:
        raise Refused([WORDS["scope_none" if str(e) == vault.SCOPE_WORDS["none"] else "scope_bad"]]) from None
    if s == vault.SCOPE_ALL:
        return s
    ids = vault.scope_ids(s)
    if any(not db.business(x) for x in ids if x not in vault.scope_ids(had) or not had):
        raise Refused([WORDS["scope_bad"]])
    ids = [x for x in ids if db.business(x)]
    if not ids:
        raise Refused([WORDS["scope_none"]])
    return ",".join(ids)


def _label(v: Any) -> str:
    s = " ".join(str(v or "").split())
    if len(s) > LABEL_MAX:
        raise Refused([WORDS["e_label"]])
    return s


class _New(NamedTuple):
    scope: str
    label: str = ""
    made_for: str = ""


def _into(conn: sqlite3.Connection, to: str | _New) -> tuple[str, bool]:
    """(the profile a Save goes to, whether it was made for it) — inside the Save's own transaction: refused, it is not made."""
    if isinstance(to, str):
        if not conn.execute("SELECT 1 FROM identity_profiles WHERE id=?", (to,)).fetchone():
            raise Refused([WORDS["e_none"]], status=404)
        return to, False
    now = db.now()
    rows = conn.execute("SELECT id, label, scope, made_for, created_at FROM identity_profiles ORDER BY created_at DESC, id"
                        ).fetchall()
    for r in rows:
        if to.made_for and r["made_for"] == to.made_for and \
                all(_may(r["scope"], x) for x in vault.scope_ids(to.scope) or [vault.SCOPE_ALL]) and \
                (not to.made_for.startswith("save:") or now - r["created_at"] < SAME_SAVE):
            return r["id"], False
    if len(rows) >= PROFILES_MAX:
        raise Refused([WORDS["e_many"]])
    name, n, had = to.label or WORDS["label_default"], 1, {r["label"] for r in rows}
    while not to.label and name in had:
        n += 1
        name = f"{WORDS['label_default']} {n}"
    pid = db.new_id("idn")
    conn.execute("INSERT INTO identity_profiles (id, label, scope, made_for, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                 (pid, name, to.scope, to.made_for, now, now))
    return pid, True


def create_profile(scope: Any, name: str = "") -> str:
    to = _New(_scope(scope), _label(name))
    with _tx() as conn:
        return _into(conn, to)[0]


def save_profile(pid: str, scope: Any = None, name: Any = None) -> None:
    with db._write_lock:
        p = _profile(pid)
        new: dict[str, Any] = {"updated_at": db.now()}
        if scope is not None:
            new["scope"] = _scope(scope, p["scope"])
        if name is not None and _label(name):
            new["label"] = _label(name)
        db.update("identity_profiles", "id", pid, new)
    _changed(pid)


def extend(pid: str, bid: str) -> None:
    with db._write_lock:
        p = _profile(pid)
        if _may(p["scope"], bid):
            return
        db.update("identity_profiles", "id", pid, {"updated_at": db.now(), "scope": _scope(
            [*vault.scope_ids(p["scope"]), bid], p["scope"])})
    _changed(pid)


def delete_profile(pid: str) -> None:
    """The profile with its facts and documents."""
    with _tx() as conn:
        _into(conn, pid)
        gone = [r["id"] for r in conn.execute("SELECT id FROM identity_files WHERE profile_id=?", (pid,))]
        for table, key in (("identity_files", "profile_id"), ("identity_facts", "profile_id"), ("identity_profiles", "id")):
            conn.execute(f"DELETE FROM {table} WHERE {key}=?", (pid,))
    for x in gone:
        _unlink(x)
    _changed(pid)


def check_facts(pid: str | None, values: Any) -> dict[str, str]:
    if not isinstance(values, dict):
        raise Refused([WORDS["e_body"]])
    clean: dict[str, str] = {}
    bad: dict[str, str] = {}
    for k, v in values.items():
        if k not in FACTS:
            raise Refused([WORDS["e_key"].format(key=str(k)[:40])])
        if v is not None and not isinstance(v, (str, int)):
            bad[k] = WORDS["e_lines"].format(label=label(k))
            continue
        raw = str(v if v is not None else "").strip()
        if any(unicodedata.category(c) in ("Cc", "Cs", "Co", "Cn") for c in raw):
            bad[k] = WORDS["e_lines"].format(label=label(k))
        elif len(raw) > VALUE_MAX:
            bad[k] = WORDS["e_long"].format(label=label(k), n=VALUE_MAX)
        elif raw or not FACTS[k]["sensitive"]:
            clean[k] = " ".join(raw.split())
    facts = {k: v for k, v in (_stored(pid) if pid else {}).items() if isinstance(v, str)}
    had = {}
    for k, own in COUNTRY_OF.items():
        if k in clean:
            if clean[k].upper() != facts.get(k, ""):
                had.update({x: facts[x] for x in own if facts.get(x) and x not in clean and x not in bad})
            facts[k] = clean[k].upper()
    out = {}
    for k in FACTS:
        if k not in clean and (k not in had or any(k in own and c in bad for c, own in COUNTRY_OF.items())):
            continue
        v = clean[k] if k in clean else had[k]
        if not v:
            out[k] = ""
            continue
        try:
            new = FACTS[k]["check"](v, label(k), facts)
        except ValueError as e:
            bad[k] = str(e)
            continue
        if k in clean or new != v:
            out[k] = new
    if bad:
        raise Refused([bad[k] for k in FACTS if k in bad], bad)
    return out


def _save(to: str | _New, values: Any) -> tuple[str, list[str]]:
    """One Save: (the profile, the keys that were saved or removed) — every value checked and sealed, then all of them stored with the profile they make, or nothing at all."""
    with _tx() as conn:
        pid, made = _into(conn, to)
        new = check_facts(pid, values)
        if made and not any(new.values()):
            raise Refused([WORDS["nothing"]])
        now = db.now()
        for k, v in [(k, _seal(v) if v else None) for k, v in new.items()]:
            if v:
                conn.execute("INSERT INTO identity_facts (profile_id, key, value, saved_at) VALUES (?,?,?,?) ON "
                             "CONFLICT(profile_id, key) DO UPDATE SET value=excluded.value, saved_at=excluded.saved_at",
                             (pid, k, v, now))
            else:
                conn.execute("DELETE FROM identity_facts WHERE profile_id=? AND key=?", (pid, k))
        conn.execute("UPDATE identity_profiles SET updated_at=? WHERE id=?", (now, pid))
    _changed(pid)
    return pid, list(new)


def save_facts(pid: str, values: Any) -> list[str]:
    """One Save: every value checked first, then all of them stored (or none)."""
    return _save(pid, values)[1]


def delete_fact(pid: str, key: str) -> None:
    _profile(pid)
    if key not in FACTS:
        raise Refused([WORDS["e_key"].format(key=key[:40])])
    db.x("DELETE FROM identity_facts WHERE profile_id=? AND key=?", (pid, key))
    _changed(pid)



_MIMES = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}
ACCEPT = "application/pdf,image/jpeg,image/png,.pdf,.jpg,.jpeg,.png"


def _mime(data: bytes) -> str:
    """The file's type by what it holds, never by its name."""
    if not data:
        raise Refused([WORDS["e_empty"]])
    if len(data) > FILE_MAX:
        raise Refused([WORDS["e_big"]], status=413)
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if b"%PDF-" in data[:1024]:
        return "application/pdf"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1", b"heim", b"heis"):
        raise Refused([WORDS["e_heic"]])
    if data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0", b"{\\rtf")):
        raise Refused([WORDS["e_word"]])
    raise Refused([WORDS["e_type"]])


def _file_name(name: Any, kind: str, mime: str) -> str:
    """The name the website sees: the member's own file name without folders and odd signs, ending as its type does."""
    s = re.split(r"[\\/]", str(name or ""))[-1]
    s = "".join(c if c.isalnum() or c in " ._-()" else "_" for c in unicodedata.normalize("NFC", s))
    stem = re.sub(r"(?i)\.(pdf|jpe?g|png)$", "", " ".join(s.split())).strip(" .")[:80] or kind.replace("_", "-")
    return stem + _MIMES[mime]


def folder(create: bool = False) -> pathlib.Path:
    p = config.HOME / FOLDER
    if create:
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(p)
        if not stat.S_ISDIR(st.st_mode):
            raise NotADirectoryError(str(p))
        if st.st_mode & 0o077:
            os.chmod(p, 0o700)
    return p


def _path(fid: str) -> pathlib.Path:
    return folder() / f"{fid}.bin"


def add_file(pid: str, kind: str, name: Any, data: bytes, *, expires_on: str | None = None, once: bool = False,
             registration_id: str | None = None) -> dict:
    _profile(pid)
    return _add(pid, kind, name, data, expires_on=expires_on, once=once, registration_id=registration_id)[1]


def _add(to: str | _New, kind: str, name: Any, data: bytes, *, expires_on: str | None = None, once: bool = False,
         registration_id: str | None = None) -> tuple[str, dict]:
    """(the profile, add_file's answer): the document stored, the older ones gone and the profile it makes, in one."""
    if kind not in DOCS:
        raise Refused([WORDS["e_kind"]])
    mime = _mime(data)
    until = str(expires_on or "").strip() or None
    if until:
        d = _day(until)
        if d is None:
            raise Refused([WORDS["e_date"].format(label=WORDS["doc_expires"])])
        if d < _today():
            raise Refused([WORDS["e_expires_past"]])
    fid = secrets.token_hex(16)
    meta = _seal(json.dumps({"name": _file_name(name, kind, mime)}))
    try:
        folder(create=True)
        fd = os.open(_path(fid), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(_box().encrypt(data))
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as e:
        _unlink(fid)
        from . import data_quota
        raise Refused([WORDS["e_disk_full" if data_quota.room_failure(e) else "e_disk"]], status=507) from None
    try:
        with _tx() as conn:
            pid, _made = _into(conn, to)
            old = [] if kind in MANY else [r["id"] for r in conn.execute(
                "SELECT id FROM identity_files WHERE profile_id=? AND kind=? AND once=? AND registration_id IS ?",
                (pid, kind, int(once), registration_id))]
            if conn.execute("SELECT COUNT(*) n FROM identity_files WHERE profile_id=?", (pid,)).fetchone()["n"] - \
                    len(old) >= FILES_MAX:
                raise Refused([WORDS["e_files"]])
            conn.execute("INSERT INTO identity_files (id, profile_id, kind, meta, mime, size, once, registration_id, "
                         "created_at, expires_on) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (fid, pid, kind, meta, mime, len(data), int(once), registration_id, db.now(), until))
            for x in old:
                conn.execute("DELETE FROM identity_files WHERE id=?", (x,))
    except BaseException:
        _unlink(fid)
        raise
    for x in old:
        _unlink(x)
    _changed(pid)
    return pid, {"id": fid, "replaced": len(old)}


def _unlink(fid: str) -> None:
    try:
        os.unlink(_path(fid))
    except OSError:
        pass


def _drop_file(fid: str) -> None:
    """The file, then its row (a crash between leaves a row without a file: the state review takes it out)."""
    _unlink(fid)
    db.x("DELETE FROM identity_files WHERE id=?", (fid,))


def delete_file(fid: str) -> str:
    """One document gone; its profile's id."""
    r = db.q1("SELECT profile_id FROM identity_files WHERE id=?", (fid,))
    if not r:
        raise Refused([WORDS["e_file_none"]], status=404)
    _drop_file(fid)
    _changed(r["profile_id"])
    return r["profile_id"]


def drop_once(registration_id: str, kind: str | None = None) -> int:
    """The documents attached for this registration only (of one kind: it was uploaded), deleted."""
    rows = db.q("SELECT id FROM identity_files WHERE once=1 AND registration_id=?" + (" AND kind=?" if kind else ""),
                (registration_id, *((kind,) if kind else ())))
    for r in rows:
        _drop_file(r["id"])
    return len(rows)


def _expired(r: dict) -> bool:
    d = _day(r.get("expires_on") or "")
    return d is not None and d < _today()


def _file_rows(pid: str, registration_id: str | None = None) -> list[dict]:
    """The profile's documents, the newest first — those of one registration only for that registration."""
    rows = db.q("SELECT id, profile_id, kind, meta, mime, size, once, registration_id, created_at, expires_on FROM "
                "identity_files WHERE profile_id=? ORDER BY once DESC, created_at DESC, id", (pid,))
    return [r for r in rows if not r["once"] or
            registration_id is not None and r["registration_id"] is not None and str(r["registration_id"]) == str(registration_id)]


def _name_of(r: dict) -> str | None:
    """A document's file name; None when it cannot be opened."""
    try:
        return str(json.loads(_open(r["meta"]))["name"])
    except (ValueError, KeyError, TypeError):
        return None


def _content(r: dict) -> bytes | None:
    try:
        fd = os.open(_path(r["id"]), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            return _box().decrypt(fh.read())
    except (OSError, InvalidToken):
        return None


def _readable(r: dict) -> bool:
    """Whether this document could be uploaded: its name and its content can be opened."""
    if _name_of(r) is None:
        return False
    try:
        st = os.lstat(_path(r["id"]))
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    state = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if _opened.get(r["id"]) == state:
        return True
    if _content(r) is None:
        return False
    if len(_opened) >= OPENED_MAX:
        _opened.clear()
    _opened[r["id"]] = state
    return True


def _file_of(pid: str, kind: str, registration_id: str | None = None) -> dict | None:
    """The document of a kind that would be uploaded: this registration's own first, then the newest valid one."""
    return next((r for r in _file_rows(pid, registration_id) if r["kind"] == kind and not _expired(r)
                 and _readable(r)), None)


def files(pid: str, registration_id: str | None = None) -> list[dict]:
    """The documents without their content: id, kind, label, mime, size, once, created_at, expires_on, expired, unreadable (its file is gone or cannot be opened: `missing` asks for it again)."""
    return [{**{k: r[k] for k in ("id", "kind", "mime", "size", "once", "created_at", "expires_on")},
             "label": label(r["kind"]), "expired": _expired(r), "unreadable": not _readable(r)}
            for r in _file_rows(pid, registration_id) if r["kind"] in DOCS]


def doc(pid: str, kind: str, registration_id: str | None = None) -> tuple[str, str, bytes]:
    """(file name, type, content) of a document, for the app's own upload."""
    if kind not in DOCS:
        raise Unknown(kind)
    r = _file_of(pid, kind, registration_id)
    if r is None:
        raise Missing([kind], unreadable=any(x["kind"] == kind and not _expired(x)
                                             for x in _file_rows(pid, registration_id)))
    name, data = _name_of(r), _content(r)
    if name is None or data is None:
        raise Missing([kind], unreadable=True)
    return name, r["mime"], data



def note_used(pid: str, item: str, action: str = "typed", *, business_id: str | None = None, run_id: str | None = None,
              registration_id: str | None = None, host: str = "") -> None:
    """One row for one typing (`typed`) or upload (`uploaded`): the key's or the document kind's name, never a value."""
    db.insert("identity_audit", {
        "ts": db.now(), "profile_id": pid, "item": item if item in CONSENT_ITEM else "unknown",
        "action": action if action in WORDS["used_line"] else "typed", "business_id": business_id, "run_id": run_id,
        "registration_id": registration_id, "host": str(host or "")[:200]})


def forget_business(bid: str) -> None:
    left = []
    with db._write_lock:
        for p in db.q("SELECT id, scope FROM identity_profiles"):
            ids = vault.scope_ids(p["scope"])
            if bid in ids:
                db.update("identity_profiles", "id", p["id"], {"scope": ",".join(x for x in ids if x != bid)})
                left.append(p["id"])
    for pid in left:
        _changed(pid)


def link(pid: str | None, need: Iterable[str] = (), business_id: str | None = None, task_id: int | None = None) -> str:
    """The Passwords & Keys page with only these fields (facts and document kinds) and one Save."""
    out = f"#/vault?details={vault._pct(pid or 'new')}"
    want = [k for k in (*FACTS, *DOCS) if k in set(need)]
    if want:
        out += f"&need={vault._pct(','.join(want))}"
    if business_id:
        out += f"&for={vault._pct(business_id)}"
    if task_id:
        out += f"&task={int(task_id)}"
    return out



def closed_space() -> bool:
    """Whether what `stored` says is all there is to say: a registration's robot runs closed off from this app's files (its jail on a hosted workspace)."""
    return config.EDITION != "community"


def notices() -> list[str]:
    """What the card says before an SSN, an ID number or a document is entered."""
    return [WORDS["stored"], *([] if closed_space() else [WORDS["open_computer"]])]


def _shown(key: str, v: str) -> str:
    """A saved sensitive value on the page: its last digits, or only that it is there."""
    if key == "date_of_birth":
        return WORDS["is_saved"]
    s = _bare(v)
    return vault.MASK + s[-4:] if len(s) >= 8 else vault.MASK + s[-2:]


def _size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(1, round(n / 1e3))} KB"


def _used_rows(pid: str, names: dict[str, str]) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM identity_audit WHERE profile_id=? ORDER BY id DESC LIMIT ?", (pid, USED_SHOWN)):
        words = WORDS["used_line"].get(r["action"]) or WORDS["used_line"]["typed"]
        out.append({"at": r["ts"], "business": names.get(r["business_id"] or "", ""),
                    "text": words.format(item=label(r["item"]), host=r["host"] or WORDS["no_host"])})
    return out


def _fields() -> list[dict]:
    out = []
    for g, (name, hint) in GROUPS.items():
        out.append({"key": g, "label": name, "hint": hint, "facts": [
            {"key": k, "label": f["label"], "hint": f["hint"], "sensitive": f["sensitive"], "kind": f["kind"],
             "optional": f["optional"],
             **({"options": [[x, n] for x, (n, _o) in ENTITY_TYPES.items()]} if f["kind"] == "choice" else {})}
            for k, f in FACTS.items() if f["group"] == g]})
    return out


def view(business_id: str | None = None, task_id: int | None = None) -> dict:
    from . import vault_business
    bs = vault_business._businesses()
    names = vault_business._names(bs)
    alive = {b["id"] for b in bs}
    rows = db.q("SELECT * FROM identity_profiles ORDER BY created_at, id")
    listed = {x for p in rows for x in vault.scope_ids(p["scope"])}
    out = []
    for p in rows:
        have = _stored(p["id"])
        saved = {r["key"]: r["saved_at"] for r in
                 db.q("SELECT key, saved_at FROM identity_facts WHERE profile_id=?", (p["id"],))}
        ids = [x for x in vault.scope_ids(p["scope"]) if x in alive]
        every = p["scope"].strip() == vault.SCOPE_ALL
        vals = {}
        for k, v in have.items():
            if v is _UNREADABLE:
                vals[k] = {"state": "unreadable", "words": WORDS["unreadable"]}
            elif FACTS[k]["sensitive"]:
                vals[k] = {"state": "saved", "words": _shown(k, v)}
            else:
                vals[k] = {"state": "saved", "value": v}
            vals[k]["saved_at"] = saved.get(k)
        out.append({
            "id": p["id"], "label": p["label"], "all": every, "scope_ids": ids,
            "used_by": WORDS["used_by"].format(names=WORDS["scope_all"] if every else
                                               vault_business.scope_label(",".join(ids), bs, names) if ids
                                               else WORDS["nobody"]),
            "orphan": "" if every or ids else WORDS["orphan"], "values": vals,
            "files": [{**{k: f[k] for k in ("id", "kind", "label", "created_at", "expires_on", "expired", "unreadable")},
                       "size": _size(f["size"])} for f in files(p["id"])],
            "used": _used_rows(p["id"], names)})
    b = next((x for x in bs if x["id"] == business_id), None)
    return {
        "words": {k: v for k, v in WORDS.items() if not k.startswith("e_") and k not in ("stored", "open_computer")},
        "notices": notices(), "groups": _fields(), "docs": [{"key": k, "label": d["label"]} for k, d in DOCS.items()],
        "accept": ACCEPT, "file_max": FILE_MAX,
        "too_big": WORDS["e_big"],
        "countries": sorted(([c, n] for c, (_a, n) in COUNTRIES.items()), key=lambda x: _fold(x[1])),
        "businesses": [{"id": x["id"], "label": names[x["id"]],
                        "note": WORDS["archived"] if x["status"] == "archived" else ""}
                       for x in bs if x["status"] != "archived" or x["id"] in listed],
        "profiles": out,
        "back": {"label": WORDS["back"].format(name=names[b["id"]]),
                 "url": f"#/b/{vault._pct(b['id'])}/tasks" + (f"?q={int(task_id)}" if task_id else "")} if b else None}


def _http(e: Refused) -> HTTPException:
    return HTTPException(e.status, {"errors": e.errors, **({"fields": e.fields} if e.fields else {})})


def _target(body: dict) -> str | _New:
    """The profile a save goes to: the named one, or — none named — a new one for the businesses the page sent (`scope`, or the `business` the member came from)."""
    pid = body.get("profile")
    if pid and pid != "new":
        _profile(str(pid))
        return str(pid)
    scope = body.get("scope")
    scope = _scope([str(body.get("business") or "")] if scope is None else scope)
    name, page, task = _label(body.get("label")), str(body.get("page") or "")[:40], str(body.get("task") or "")
    return _New(scope, name, f"page:{page}" if page else f"task:{int(task)}|{scope}" if re.fullmatch(r"\d{1,12}", task) else
                f"save:{scope}|{name}")


def _answer(body: dict, said: str, pid: str | None) -> dict:
    task = body.get("task")
    return {"ok": True, "said": said, "profile": pid, "view": view(
        str(body.get("business") or "") or None, int(task) if str(task or "").isdigit() else None)}


@router.get("/api/vault-identity")
def identity_get(request: Request, business: str = "", task: int | None = None):
    app_access._member_only(request)
    return view(business or None, task)


@router.post("/api/vault-identity/profile")
def identity_profile(request: Request, body: dict = Body(...)):
    """A new profile (`profile` left out), or an existing one's name and businesses."""
    app_access._member_only(request)
    try:
        to = _target(body)
        if isinstance(to, _New):
            with _tx() as conn:
                to = _into(conn, to)[0]
        save_profile(to, body.get("scope"), body.get("label"))
        return _answer(body, WORDS["saved"], to)
    except Refused as e:
        raise _http(e) from None


@router.post("/api/vault-identity/facts")
def identity_facts(request: Request, body: dict = Body(...)):
    app_access._member_only(request)
    try:
        values = body.get("values")
        if body.get("profile") in (None, "", "new"):
            check_facts(None, values)
        pid, _keys = _save(_target(body), values)
        return _answer(body, WORDS["saved"], pid)
    except Refused as e:
        raise _http(e) from None


@router.delete("/api/vault-identity/facts/{key}")
def identity_fact_delete(request: Request, key: str, profile: str = "", business: str = "", task: int | None = None):
    app_access._member_only(request)
    try:
        delete_fact(profile, key)
        return _answer({"business": business, "task": task}, WORDS["removed"], profile)
    except Refused as e:
        raise _http(e) from None


async def _document(request: Request) -> dict:
    n = request.headers.get("content-length") or ""
    if n.isdigit() and int(n) > BODY_MAX:
        raise _http(Refused([WORDS["e_big"]], status=413))
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > BODY_MAX:
            raise _http(Refused([WORDS["e_big"]], status=413))
    try:
        body = json.loads(bytes(raw) or b"null")
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("data"), str):
        raise _http(Refused([WORDS["e_body"]]))
    return body


@router.post("/api/vault-identity/file")
async def identity_file(request: Request):
    app_access._member_only(request)
    body = await _document(request)

    def save() -> dict:
        try:
            try:
                data = base64.b64decode(re.sub(r"^data:[^,]{0,100},", "", body["data"]), validate=True)
            except (binascii.Error, ValueError):
                raise Refused([WORDS["e_body"]]) from None
            kind = str(body.get("kind") or "")
            if kind not in DOCS:
                raise Refused([WORDS["e_kind"]])
            _mime(data)
            pid, got = _add(_target(body), kind, body.get("name"), data, expires_on=body.get("expires_on"))
            said = WORDS["doc_replaced" if got["replaced"] else "doc_saved"].format(label=label(kind))
            return _answer(body, said, pid)
        except Refused as e:
            raise _http(e) from None
    import anyio
    return await anyio.to_thread.run_sync(save)


@router.delete("/api/vault-identity/file/{fid}")
def identity_file_delete(request: Request, fid: str, business: str = "", task: int | None = None):
    app_access._member_only(request)
    try:
        pid = delete_file(fid)
        return _answer({"business": business, "task": task}, WORDS["doc_deleted"], pid)
    except Refused as e:
        raise _http(e) from None


@router.delete("/api/vault-identity/profile/{pid}")
def identity_profile_delete(request: Request, pid: str, business: str = "", task: int | None = None):
    app_access._member_only(request)
    try:
        delete_profile(pid)
        return _answer({"business": business, "task": task}, WORDS["deleted"], None)
    except Refused as e:
        raise _http(e) from None



def review(now: float, fix: bool = True) -> list[dict]:
    out: list[dict] = []

    def found(check: str, problem: str, evidence: str, how: str, act: Callable | None = None) -> None:
        done = False
        if fix and act:
            act()
            done = True
        out.append({"check": check, "problem": problem, "evidence": evidence, "fix": how, "applied": done})

    rows = {r["id"]: r for r in
            db.q("SELECT id, profile_id, kind, meta, once, registration_id, created_at FROM identity_files")}
    root = folder()
    entries: list[os.DirEntry] = []
    try:
        st = os.lstat(root)
        if not stat.S_ISDIR(st.st_mode):
            found("identity_folder", "the documents' folder is not a folder of its own",
                  "a link" if stat.S_ISLNK(st.st_mode) else "a file",
                  "nothing was changed in it: put a real folder in its place")
            rows, readable = {}, False
        else:
            if st.st_mode & 0o077:
                found("identity_folder", "the documents' folder could be read by other users", oct(st.st_mode & 0o777),
                      "closed", lambda: os.chmod(root, 0o700))
            entries, readable = list(os.scandir(root)), True
    except FileNotFoundError:
        readable = True
    except OSError:
        readable = False
    there: set[str] = set()
    for e in entries:
        fid = e.name.removesuffix(".bin")
        if not _OWN_FILE.fullmatch(e.name):
            continue
        there.add(fid)
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        age = now - st.st_mtime
        if fid not in rows and age > ORPHAN_GRACE and stat.S_ISREG(st.st_mode):
            found("identity_file", "a document's file belongs to no saved document", f"{age / 3600:.1f} h old",
                  "the file is deleted", lambda p=e.path: os.unlink(p))
    known = {r["id"] for r in db.q("SELECT id FROM identity_profiles")}
    regs = _registrations()
    stay: dict[str, list[dict]] = {}
    for r in rows.values():
        if r["profile_id"] not in known:
            found("identity_file", "a document of deleted details was left", label(r["kind"]), "deleted",
                  lambda x=r["id"]: _drop_file(x))
        elif readable and r["id"] not in there:
            if not db.q1("SELECT 1 FROM identity_files WHERE id=?", (r["id"],)):
                continue

            def gone(r=r):
                _drop_file(r["id"])
                _changed(r["profile_id"])
            found("identity_file", "a saved document's file is gone", label(r["kind"]),
                  "its entry is taken out: the member is asked for it again when a website needs it", gone)
        elif r["once"] and (now - r["created_at"] > ONCE_GRACE if not r["registration_id"] else
                            regs is not None and r["registration_id"] not in regs):
            found("identity_once", "a document attached for one registration was left after it", label(r["kind"]),
                  "deleted", lambda x=r["id"]: _drop_file(x))
        elif readable:
            stay.setdefault(r["profile_id"], []).append(r)
    left = [r["profile_id"] for r in db.q("SELECT DISTINCT profile_id FROM identity_facts")
            if r["profile_id"] not in known]
    if left:
        found("identity_facts", "details of a deleted entry were left", f"{len(left)}", "deleted", lambda: [
            db.x("DELETE FROM identity_facts WHERE profile_id=?", (x,)) for x in left])
    for p in db.q("SELECT id, label, scope FROM identity_profiles"):
        ids = vault.scope_ids(p["scope"])
        dead = [x for x in ids if not db.business(x)]
        if dead:
            found("identity_scope", f"“{p['label']}” names businesses that no longer exist", f"{len(dead)}",
                  "taken out of “Who may use it”", lambda dead=dead: [forget_business(x) for x in dead])
        bad = [label(k) for k, v in _stored(p["id"]).items() if v is _UNREADABLE]
        if bad:
            found("identity_value", f"details of “{p['label']}” cannot be read", ", ".join(bad),
                  "the member enters them again on Passwords & Keys")
        bad = [label(r["kind"]) for r in stay.get(p["id"], ()) if not _readable(r)]
        if bad:
            found("identity_file", f"documents of “{p['label']}” cannot be read", ", ".join(bad),
                  "the member adds them again on Passwords & Keys")
    return out


def _registrations() -> set[str] | None:
    """The registrations still going on; None when this release keeps none (then nothing is judged by them)."""
    try:
        return {str(r["id"]) for r in db.q("SELECT id FROM registrations WHERE ended_at IS NULL")}
    except Exception:
        return None
