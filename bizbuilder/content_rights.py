from __future__ import annotations

import base64
import binascii
import contextlib
import datetime
import email
import email.policy
import email.utils
import functools
import hashlib
import ipaddress
import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Iterable

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from . import caller, db, events, member_tasks, psl, workflow_schema

router = APIRouter()

CATEGORY = "content_rights"
APP = "the app"
REF = "rights:"
SIGNAL = "pictures"
STATUSES = ("draft", "waiting", "active", "expired", "withdrawn", "refused")
OPEN = ("draft", "waiting")
ENDED = ("expired", "withdrawn")
BASIS = ("owns", "may_sublicense")
AFTER_END = ("take_down", "sell_out")
KINDS = ("photos", "texts", "logos")
EDITS = ("crop", "background", "translate", "ai_edit")
USES = ("own_site", "ads")
FLAGS = (*KINDS, "auto_download", "ai_training")
TEXTS = {"grantor_name": 200, "grantor_role": 200, "grantor_org": 200, "grantor_contact": 300, "credit_line": 300,
         "territory": 200, "scope_note": 1000}
FIELDS = ("sites", "asset_hosts", *TEXTS, "basis", *FLAGS, "marketplaces", *USES, *EDITS, "ai_providers", "valid_from",
          "valid_until", "after_end", "partner_id")
ASKS = ("sites", "asset_hosts", "grantor_name", "grantor_role", "grantor_org", "grantor_contact", "marketplaces",
        "partner_id")
SCOPE = ("grantor_name", "grantor_role", "grantor_org", "grantor_contact", "basis", "sites", "asset_hosts", "scope_note",
         *FLAGS, "uses", "edits", "ai_providers", "credit_line", "territory", "valid_from", "valid_until", "after_end")
PROOF_MAX = 10 * 1024 * 1024
PROOFS_MAX = 10
PROOF_TEXT = 40_000
SITES_MAX, HOSTS_MAX, NAMES_MAX = 20, 40, 40
HOSTS_OPEN = 5
RENEW_DAYS = 30
REFUSED_DAYS = 180
REQUESTS_MAX = 20
STALE_SENDING_S = 600
PASS_EVERY_S = 3600
DAY = 86400
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9 ._&+-]{0,59}")
SHARED_HOSTS = ("ebay.com", "etsy.com", "amazon.com", "bricklink.com", "aliexpress.com", "alibaba.com", "walmart.com",
                "facebook.com", "instagram.com", "pinterest.com", "google.com", "cdn.shopify.com", "ebayimg.com",
                "etsystatic.com", "media-amazon.com", "cloudfront.net", "amazonaws.com", "wixstatic.com",
                "squarespace-cdn.com", "alicdn.com", "googleusercontent.com", "imgur.com")

db.register_schema("""
CREATE TABLE IF NOT EXISTS content_grants (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  partner_id INTEGER,
  grantor_name TEXT NOT NULL DEFAULT '',
  grantor_role TEXT NOT NULL DEFAULT '',
  grantor_org TEXT NOT NULL DEFAULT '',
  grantor_contact TEXT NOT NULL DEFAULT '',
  basis TEXT NOT NULL DEFAULT '',
  sites TEXT NOT NULL DEFAULT '[]',
  asset_hosts TEXT NOT NULL DEFAULT '[]',
  scope_note TEXT NOT NULL DEFAULT '',
  photos INTEGER NOT NULL DEFAULT 0,
  texts INTEGER NOT NULL DEFAULT 0,
  logos INTEGER NOT NULL DEFAULT 0,
  auto_download INTEGER NOT NULL DEFAULT 0,
  uses TEXT NOT NULL DEFAULT '{}',
  edits TEXT NOT NULL DEFAULT '{}',
  ai_providers TEXT NOT NULL DEFAULT '[]',
  ai_training INTEGER NOT NULL DEFAULT 0,
  credit_line TEXT NOT NULL DEFAULT '',
  territory TEXT NOT NULL DEFAULT '',
  valid_from TEXT NOT NULL DEFAULT '',
  valid_until TEXT NOT NULL DEFAULT '',
  after_end TEXT NOT NULL DEFAULT 'take_down',
  status TEXT NOT NULL DEFAULT 'draft',
  sha TEXT NOT NULL DEFAULT '',
  confirmed_by TEXT, confirmed_at REAL,
  ended_at REAL, ended_by TEXT, end_why TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT '',
  run_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL DEFAULT 0,
  why TEXT NOT NULL DEFAULT '',
  read_from TEXT NOT NULL DEFAULT '{}',
  wrote TEXT NOT NULL DEFAULT '{}',
  letter TEXT NOT NULL DEFAULT '{}',
  hosts_asked TEXT NOT NULL DEFAULT '{}',
  follows INTEGER
);
CREATE INDEX IF NOT EXISTS content_grants_business ON content_grants(business_id, status);
CREATE TABLE IF NOT EXISTS content_proofs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  grant_id INTEGER NOT NULL,
  business_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  mime TEXT NOT NULL DEFAULT '',
  content BLOB NOT NULL,
  sha256 TEXT NOT NULL,
  sender TEXT NOT NULL DEFAULT '',
  sent_at REAL,
  added_by TEXT NOT NULL DEFAULT '',
  added_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS content_proofs_grant ON content_proofs(grant_id);
""")
TABLES = ("content_grants", "content_proofs")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))

WORDS: dict[str, Any] = {
    "status": {"draft": "Not confirmed", "waiting": "Waiting for the answer", "active": "Confirmed",
               "expired": "Ended", "withdrawn": "Withdrawn", "refused": "Refused"},
    "rows": {
        "sites": "Websites", "asset_hosts": "Addresses that keep the files", "basis": "Rights", "photos": "Photos", "texts": "Texts", "logos": "Logos and brand names",
        "marketplaces": "Marketplaces", "own_site": "Your own website", "ads": "Advertisements",
        "crop": "Cropping", "background": "Changing the background", "translate": "Translating the texts",
        "ai_edit": "Changing photos with AI tools", "ai_providers": "AI companies that may receive them",
        "ai_training": "Training of AI on them", "auto_download": "Automatic download from the site",
        "credit_line": "Credit to show", "territory": "Where", "valid": "Time", "after_end": "At the end",
    },
    "basis": {"owns": "{who} owns them", "may_sublicense": "{who} may pass on the right to use them",
              "": "Not stated"},
    "after_end": {"take_down": "Listings that use them are taken down",
                  "sell_out": "Listings that are online may stay until they are sold"},
    "yes": "Allowed", "no": "Not allowed", "any": "All", "worldwide": "Everywhere", "no_credit": "None asked for",
    "always": "Without an end", "from": "from {day}", "until": "until {day}", "no_hosts": "Only the websites themselves",
    "from_missing": {
        "no_sentence": "No sentence of the letter was given for this. Look for it in the letter.",
        "not_in_letter": "The robot wrote: “{quote}” This sentence is not in your letter.",
        "not_read": "The robot wrote: “{quote}” The app cannot read all of your letter. Look for this sentence there.",
        "no_letter": "The robot wrote: “{quote}” Add the letter yourself, then the app looks for this sentence in it.",
        "as_before": "As in the earlier permission. Check that the new letter says so too.",
        "no_limit": "Nobody wrote anything down for this. Check what the letter says.",
        "not_named": "Your letter does not name {hosts}.",
        "not_named_read": "The app cannot read all of your letter. Check that it names {hosts}.",
    },
    "statement": "I have written permission from {grantor} for this. It is my statement; HyperC does not check it.",
    "also": "Also for my other businesses",
    "by_robot": "added by the robot",
    "not_counted": "It does not count until you add the letter yourself.",
    "warn": {
        "sender": "The letter comes from {sender}, the photos from {site}.",
        "no_sender": "“{name}” does not say who sent it. Check that it is from {grantor}.",
        "shared": "Many sellers use {host}. This permission would cover the pictures of all of them.",
        "other_name": "The letter is from {sender}. The permission names {grantor}.",
        "nothing": "Nothing is allowed yet: no photos, no texts and no logos.",
        "no_company": "Changing the photos is allowed, but no AI company may receive them. AI companies cut out and change the "
                      "photos, so the app could do neither. Look in the letter: does it name companies, or allow any? Write that "
                      "under “AI companies that may receive them”.",
        "not_in_letter": "What the robot quotes for this is not in your letter: {rows}.",
        "not_read": "The app cannot read all of your letter. Compare this with it yourself: {rows}.",
        "no_sentence": "No sentence of the letter was given for this: {rows}. Look for each in the letter.",
        "no_limit": "Nobody wrote anything down for this: {rows}. Check whether the letter sets a limit.",
        "not_named": "Your letter does not name {hosts}. Take it out if it does not belong to {grantor}.",
    },
    "err": {
        "agent": "Only the member decides this, on their own screen: a permission is their own statement.",
        "guest": "Only the owner of this app decides this.",
        "gone": "This permission is not there any more. Reload the page.",
        "proof_gone": "This file is not there any more. Reload the page.",
        "body": "an object with the fields is expected",
        "field": "{field}: not a field of a permission. Known: {known}",
        "ask_field": "{field}: a request names only whom to ask and what for: {known}. What is allowed is read from the "
                     "answer",
        "sites": "sites: name at least one website the permission is for",
        "host": "{field}: “{value}” is not a website’s address (like supplier.com)",
        "wide": "{field}: “{value}” is not one website but a whole group of them",
        "many": "{field}: at most {n}",
        "long": "{field}: at most {n} characters",
        "flag": "{field}: yes or no",
        "basis": "basis: “owns” or “may_sublicense”",
        "after_end": "after_end: “take_down” or “sell_out”",
        "day": "{field}: a day written as YYYY-MM-DD",
        "days": "valid_until: the last day is before the first one",
        "names": "{field}: a list of names, or “any”",
        "secret": "{field}: it contains a password or a key. Save it in the Vault instead",
        "partner": "partner_id: this business has no such partner",
        "state": "This permission is {status}. {what}",
        "closed": "It is not changed any more. Add a new permission instead.",
        "not_active": "Only a confirmed permission can be withdrawn.",
        "sha": "It changed since the page showed it. Read it again, then decide.",
        "no_sha": "sha: the permission as the page showed it. Reload the page and read it again",
        "need_grantor": "Say who gives the permission.",
        "need_basis": "Say whether {who} owns the photos and texts or may pass on the right to use them.",
        "need_kind": "Say what may be used: photos, texts or logos.",
        "need_proof": "Add the letter, the mail or the contract yourself first. Without your own proof the permission "
                      "does not count.",
        "over": "Its last day ({day}) is over.",
        "also": "also: “{bid}” is not a business of yours that can take it",
        "proof_empty": "Add a file, or paste the text of the letter.",
        "proof_both": "Add a file or a text, not both.",
        "proof_type": "Only PDF, PNG and JPEG files, saved mails (.eml) and pasted text can be a proof.",
        "proof_big": "The file is larger than 10 MB.",
        "proof_many": "A permission holds at most {n} proofs.",
        "proof_sender": "sender: who wrote the text",
        "proof_date": "date: the day it was written, as YYYY-MM-DD",
        "proof_path": "proof: a file of this business’s folder, not a link",
        "quote": "{field}: “{quote}” is not in the letter. Copy the sentence as it is written there",
        "no_quote": "{field}: give the sentence of the letter it was read from (--quote {field}=…)",
        "asked": "A permission from {site} is asked for already (#{id}). The member has the letter.",
        "has": "There is a permission from {site} already (#{id}): `hcb rights list --id {id}` says what it allows. If "
               "you need more than that, ask again with --more and say what is missing.",
        "said_no": "{site} said no on {day}. Use other photos, or your own.",
        "why": "why: say in a sentence what the photos or texts are needed for",
        "too_many": "{n} permissions are asked for already. Wait for the answers first.",
        "host_known": "{host} is not asked about here.",
        "letter_none": "There is no letter for this permission.",
        "letter_sent": "The letter was sent on {day}.",
        "letter_unsure": "Nobody knows whether the letter arrived. Look in your mailbox’s Sent folder first. It is not "
                         "sent a second time from here.",
        "letter_busy": "The letter is being sent now.",
        "letter_name": "Put your name and company at the end of the letter first.",
        "letter_to": "to: the e-mail address of the supplier",
        "letter_text": "The letter needs a subject and a text.",
        "letter_mailbox": "The app cannot send mail for you yet. {why} Copy the letter and send it yourself.",
        "archived": "This business is archived. Unarchive it first.",
    },
    "deny": {
        "none": "No permission covers {host}.",
        "ask": "`hcb rights request {host} --why …` asks the member to get one.",
        "none_all": "Nothing says where it is from, so no permission covers it.",
        "early": "The permission of {who} starts on {day}.",
        "late": "The permission of {who} ended on {day}.",
        "kind": "{who} does not allow the use of {kind}.",
        "asset": "{host} keeps the file. The permission of {who} names {named} only.",
        "use": "{who} does not allow {use}.",
        "edit": "{who} does not allow this: {edit}.",
        "provider": "{who} does not allow that {provider} receives them.",
        "trains": "{who} does not allow that an AI is trained on them, and this one may be.",
    },
    "kind": {"photos": "the photos", "texts": "the texts", "logos": "the logos"},
    "edit": {"crop": "cropping", "background": "changing the background", "translate": "translating",
             "ai_edit": "changing them with an AI tool"},
    "use": {"own_site": "the use on a website of yours", "ads": "the use in advertisements",
            "venue": "the use on {name}"},
    "venues": {"ebay": "eBay", "etsy": "Etsy", "amazon": "Amazon", "bricklink": "BrickLink", "shopify": "Shopify"},
    "task": {
        "request": "Get written permission from {who}",
        "request_body": "The robots want to use the photos or texts of {site}. What for: {why}\n\nThey may only do that "
                        "with a written permission.\n\n1. Open the permission. A letter is ready there: send it, or copy "
                        "it.\n2. When the answer comes, add it there: drop the mail’s file, or paste the text.\n3. Read "
                        "what it allows and confirm it.\n\nIf they say no, press “They said no” there.",
        "confirm": "Check and confirm the permission of {who}",
        "confirm_body": "The answer of {who} is there, and what it allows for {site} is written down. Compare it with the "
                        "letter, then confirm it. Until then no photo and no text of {site} is used.",
        "draft_body": "A robot wrote down what {who} allows for {site}. Add the letter or the mail that says so, compare "
                      "the two, then confirm it. Until then no photo and no text of {site} is used.",
        "host": "Are the files on {host} from {who} too?",
        "host_body": "{site} shows pictures that are kept on another address: {host}. The permission of {who} does not "
                     "name that address, so these pictures are not used.\n\nSeen on: {page}\n\nOpen the permission and "
                     "say whether {host} belongs to it.",
        "host_shared": "Many sellers keep their files on {host}. If you say yes, the app uses only files there that it "
                       "has seen on a page of {site}.",
        "renew": "The permission of {who} ends on {day}",
        "renew_body": "After {day} the app puts the pictures from {site} on hold, and listings can no longer use them. "
                      "Ask {who} for a longer permission and add the answer: “Ask again” on the permission prepares the "
                      "letter.",
        "ended": "{who}: the permission ended, {n}",
        "ended_take_down": "The permission of {who} for {site} ended on {day}. Take these listings down, or replace what "
                           "they show:\n\n{list}",
        "ended_sell_out": "The permission of {who} for {site} ended on {day}. These listings may stay online until they "
                          "are sold. Nothing new may use the pictures or texts:\n\n{list}",
        "listed": "{title} ({venue})", "maybe": "{title} ({venue}, it may be listed)", "more": "… and {n} more",
        "listings": ("listing still uses it", "listings still use it"),
        "open": "Open the permission", "over": "Nothing more to do here.",
        "done": "This is done on the permission itself: open it.",
    },
    "bell": {
        "request": "The robots ask for a written permission to use {site}.",
        "confirm": "The permission for {site} is ready for your check.",
        "renew": "The permission for {site} ends on {day}.",
        "ended": "The permission for {site} ended. What stands on it is on hold.",
    },
    "note_answer": "The answer about permission #{id} ({site}) is there. Read it with `hcb rights list --id {id}` and "
                   "write down what it allows with `hcb rights draft {site} --id {id} …`: each yes with the sentence it "
                   "was read from (--quote FIELD=…). What the letter does not say stays a no.",
    "note_active": "The member confirmed permission #{id} ({site}): `hcb rights list --id {id}` says what it allows. "
                   "Fetch the pictures with `hcb image fetch`, texts with `hcb source text`.",
    "note_refused": "Permission #{id} ({site}) was refused. Use other photos and texts, or the member’s own.",
    "note_host": "The member says that the files on {host} belong to permission #{id} ({site}). Pictures that were "
                 "refused because of that address can be fetched now.",
    "event": {
        "asked": "asked for a permission to use {site}: {why}",
        "active": "{by} confirmed permission #{id} for {site}",
        "ended": "permission #{id} for {site} ended: {why}",
        "letter": "the letter for permission #{id} ({site}) was sent",
    },
    "end_why": {"expired": "its last day was {day}", "withdrawn": "withdrawn by {by}", "refused": "they said no"},
    "said": {
        "draft": "Saved.", "proof": "Added.", "proof_gone": "Removed.",
        "active": "Confirmed. The robots may use it as written here.",
        "active_more": "Confirmed here and in {n} more: {names}.",
        "withdrawn": "Withdrawn. What stands on it is on hold.", "refused": "Closed. The robots do not ask again for now.",
        "again": "A new permission is prepared with the same fields. Send the letter, then add the answer.",
        "host_yes": "Added. The robots may use the files on {host} too.", "host_no": "Not added.",
        "letter": "Saved.", "letter_sent": "Sent to {to}.", "letter_marked": "Marked as sent.",
        "letter_failed": "It was not sent: {why}",
        "letter_unsure": "Nobody knows whether it arrived ({why}). Look in your mailbox’s Sent folder.",
    },
    "letter": {
        "subject": "Permission to use your photos and texts of {site}",
        "hello": "Hello,", "hello_name": "Hello {name},",
        "intro": "we would like to sell products that you show on {site}, and to use your photos and texts for them. We "
                 "ask for your written permission first.",
        "how": "Please answer each question with yes or no. We read a question without an answer as a no.",
        "who": "Please also write the name, the position and the company of the person who gives this permission.",
        "end": "Thank you.",
        "sign": "[Your name and company]",
    },
    "questions": [
        ("basis", "Do you own the rights to the product photos and texts on {site}?"),
        ("may_sublicense", "If you do not own them: may you pass on the right to use them?"),
        ("photos", "May we use your product photos?"),
        ("texts", "May we use your product texts?"),
        ("logos", "May we show your logos and brand names?"),
        ("marketplaces", "May we show them in our listings on {venues}? A marketplace takes a licence of its own to "
                         "everything that is uploaded there. Do you agree to that as well?"),
        ("any_marketplace", "May we show them on other marketplaces too, on the same terms?"),
        ("own_site", "May we show them in our own online shop?"),
        ("ads", "May we use them in advertisements for these products?"),
        ("crop", "May we crop the photos?"),
        ("background", "May we replace the background of the photos?"),
        ("translate", "May we translate the texts?"),
        ("ai_edit", "May we put the photos and texts into AI tools that other companies run, for example to show the "
                    "product in another setting?"),
        ("ai_training", "May those companies train their AI on them?"),
        ("auto_download", "May our software download the photos and texts from {site}?"),
        ("territory", "May we use them in every country? If not, please name the countries."),
        ("valid", "May we use them without a time limit? If not, please write the last day."),
        ("after_end", "When the permission ends: may listings that are online stay there until the product is sold?"),
        ("credit_line", "Do you want your name shown with the photos or texts? If yes, please write how."),
    ],
}


class Invalid(ValueError):
    """What was sent cannot be taken: every reason at once."""

    def __init__(self, errors: Iterable[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("; ".join(self.errors))


class Refused(RuntimeError):
    """It may not be done now, in words."""

    def __init__(self, words: str):
        self.words = words
        super().__init__(words)



def _line(v: Any, cap: int = 0) -> str:
    s = " ".join(str("" if v is None else v).split())
    return s if not cap or len(s) <= cap else s[:cap - 1].rstrip() + "…"


def today(at: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() if at is None else at))


def _day_words(day: str) -> str:
    try:
        d = datetime.date.fromisoformat(day)
    except ValueError:
        return day
    return f"{d.day} {d:%B %Y}"


def _and(items: Iterable[str]) -> str:
    items = [x for x in items if x]
    return ", ".join(items[:-1]) + (" and " if len(items) > 1 else "") + items[-1] if items else ""


def venue(name: Any) -> str:
    s = _line(name, 80).lower().removeprefix("https://").removeprefix("http://").split("/", 1)[0].removeprefix("www.")
    return s.split(".", 1)[0] if re.fullmatch(r"[a-z0-9-]+(\.[a-z]{2,6}){1,2}", s) else s


def venue_name(key: str) -> str:
    return WORDS["venues"].get(key) or key


def _name_key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def host_of(url: Any) -> str:
    return psl.url_host(str(url or "").strip())


def covers(named: str, host: str) -> bool:
    """`host` is the named one, or lies under it."""
    return bool(named and host) and (host == named or host.endswith("." + named))


def shared(host: str) -> bool:
    """A host with the goods or the files of many sellers."""
    return any(covers(s, host) for s in SHARED_HOSTS)


def _site(value: Any, field: str, errs: list[str]) -> str:
    raw = _line(value, 300)
    h = host_of(raw)
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(h)
        h = ""
    if not h or not HOST_RE.fullmatch(h):
        errs.append(WORDS["err"]["host"].format(field=field, value=_line(raw, 80)))
        return ""
    bare = h.removeprefix("www.")
    h = bare if "." in bare and not psl.is_public_suffix(bare) else h
    if psl.is_public_suffix(h):
        errs.append(WORDS["err"]["wide"].format(field=field, value=h))
        return ""
    return h



_JSON: dict[str, Any] = {"sites": [], "asset_hosts": [], "uses": {}, "edits": {}, "ai_providers": [], "read_from": {},
                         "wrote": {}, "letter": {}, "hosts_asked": {}}


def _row(r: dict | None) -> dict | None:
    return {**r, **{k: db.jload(r.get(k), v) or v for k, v in _JSON.items()}} if r else None


def _bid(b: Any) -> str:
    return b["id"] if isinstance(b, dict) else str(b)


def rows(b: Any, statuses: Iterable[str] = ()) -> list[dict]:
    """The business's grants, oldest first."""
    st = tuple(statuses)
    return [_row(r) for r in db.q("SELECT * FROM content_grants WHERE business_id=?" + (
        f" AND status IN ({','.join('?' * len(st))})" if st else "") + " ORDER BY id", (_bid(b), *st))]


def get(b: Any, grant_id: Any) -> dict | None:
    ok = isinstance(grant_id, int) and not isinstance(grant_id, bool) or isinstance(grant_id, str) and grant_id.isdigit()
    return _row(db.q1("SELECT * FROM content_grants WHERE id=? AND business_id=?", (int(grant_id), _bid(b)))) \
        if ok else None


def _need(b: Any, grant_id: Any) -> dict:
    g = get(b, grant_id)
    if not g:
        raise Refused(WORDS["err"]["gone"])
    return g


def _set(gid: int, **fields: Any) -> None:
    db.update("content_grants", "id", gid, {**{k: db.jdump(v) if isinstance(v, (dict, list)) or k in _JSON else v
                                               for k, v in fields.items()}, "updated_at": time.time()})


def proofs(g: dict) -> list[dict]:
    """A grant's proofs without their content."""
    return db.q("SELECT id, grant_id, business_id, kind, name, mime, sha256, sender, sent_at, added_by, added_at, "
                "LENGTH(content) size FROM content_proofs WHERE grant_id=? ORDER BY id", (g["id"],))


def _counts(p: dict) -> bool:
    """A proof the member added themselves."""
    return caller.is_member(p.get("added_by"))


def _sha(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def scope_sha(g: dict, prf: list[dict] | None = None) -> str:
    """What the member sees and confirms: every field of the scope, the sentences it was read from and every proof."""
    prf = proofs(g) if prf is None else prf
    doc = {**{k: g.get(k) for k in SCOPE}, "read_from": g.get("read_from") or {}}
    doc["proofs"] = sorted([p["sha256"], int(_counts(p))] for p in prf)
    return _sha(doc)


def who(g: dict) -> str:
    """The grantor in a sentence: the company, else the person, else the first site."""
    return g.get("grantor_org") or g.get("grantor_name") or (g.get("sites") or ["?"])[0]


def _sites(g: dict) -> str:
    return _and(g.get("sites") or [])


def _changed(bid: str) -> None:
    events.state(bid, SIGNAL)



def _flag(v: Any) -> int | None:
    if v is None or v is False or v == 0 or isinstance(v, str) and v.strip().lower() in ("", "0", "no", "false"):
        return 0
    if v is True or v == 1 or isinstance(v, str) and v.strip().lower() in ("1", "yes", "true"):
        return 1
    return None


def _day(v: Any, field: str, errs: list[str]) -> str:
    s = _line(v)
    if not s:
        return ""
    if re.fullmatch(r"\d{4}-\d\d-\d\d", s):
        with contextlib.suppress(ValueError):
            return datetime.date.fromisoformat(s).isoformat()
    errs.append(WORDS["err"]["day"].format(field=field))
    return ""


def _names(v: Any, field: str, errs: list[str], fold: Callable[[Any], str]) -> Any:
    if isinstance(v, str):
        v = [x for x in re.split(r"[,;\n]", v) if x.strip()]
    if not isinstance(v, (list, tuple)):
        if v is not None:
            errs.append(WORDS["err"]["names"].format(field=field))
        return []
    out = [n for n in dict.fromkeys(fold(x) for x in v) if n]
    if "any" in out or "all" in out:
        return "any"
    if len(out) > NAMES_MAX:
        errs.append(WORDS["err"]["many"].format(field=field, n=NAMES_MAX))
    bad = [n for n in out if not NAME_RE.fullmatch(n.lower())]
    if bad:
        errs.append(WORDS["err"]["names"].format(field=field))
    return out[:NAMES_MAX]


def _hosts(v: Any, field: str, most: int, errs: list[str]) -> list[str]:
    if isinstance(v, str):
        v = [x for x in re.split(r"[\s,;]+", v) if x]
    if not isinstance(v, (list, tuple)):
        if v is not None:
            errs.append(WORDS["err"]["host"].format(field=field, value=_line(v, 80)))
        return []
    if len(v) > most:
        errs.append(WORDS["err"]["many"].format(field=field, n=most))
    return [h for h in dict.fromkeys(_site(x, field, errs) for x in v[:most]) if h]


def clean(b: Any, doc: Any, was: dict | None = None) -> dict:
    """The columns for the fields sent (only those), or Invalid with every reason."""
    from . import secretscan
    if not isinstance(doc, dict):
        raise Invalid(WORDS["err"]["body"])
    errs = [WORDS["err"]["field"].format(field=_line(k, 40), known=", ".join(FIELDS)) for k in doc if k not in FIELDS]
    out: dict[str, Any] = {}
    was = was or {}
    if "sites" in doc:
        out["sites"] = _hosts(doc["sites"], "sites", SITES_MAX, errs)
        if not out["sites"] and not any(e.startswith("sites:") for e in errs):
            errs.append(WORDS["err"]["sites"])
    if "asset_hosts" in doc:
        out["asset_hosts"] = _hosts(doc["asset_hosts"], "asset_hosts", HOSTS_MAX, errs)
    for k, cap in TEXTS.items():
        if k in doc:
            s = str(doc[k] or "").strip() if k == "scope_note" else _line(doc[k])
            if len(s) > cap:
                errs.append(WORDS["err"]["long"].format(field=k, n=cap))
            elif s and secretscan.find(s):
                errs.append(WORDS["err"]["secret"].format(field=k))
            out[k] = s[:cap]
    if out.get("territory", "").lower().strip(".") in ("worldwide", "everywhere", "world", "all countries"):
        out["territory"] = ""
    for k in FLAGS:
        if k in doc:
            f = _flag(doc[k])
            if f is None:
                errs.append(WORDS["err"]["flag"].format(field=k))
            out[k] = f or 0
    for col, flags in (("uses", USES), ("edits", EDITS)):
        new = dict(was.get(col) or {})
        for k in flags:
            if k in doc:
                f = _flag(doc[k])
                if f is None:
                    errs.append(WORDS["err"]["flag"].format(field=k))
                new[k] = f or 0
        if col == "uses" and "marketplaces" in doc:
            new["marketplaces"] = _names(doc["marketplaces"], "marketplaces", errs, venue)
        if new != (was.get(col) or {}):
            out[col] = new
    if "ai_providers" in doc:
        v = _names(doc["ai_providers"], "ai_providers", errs, lambda x: _line(x, 80))
        out["ai_providers"] = "any" if isinstance(v, list) and any(x.lower() in ("any", "all") for x in v) else v
    for k, known in (("basis", BASIS), ("after_end", AFTER_END)):
        if k in doc:
            v = _line(doc[k]).lower().replace(" ", "_").replace("-", "_")
            if v and v not in known:
                errs.append(WORDS["err"][k])
            out[k] = v if v in known else ("take_down" if k == "after_end" else "")
    for k in ("valid_from", "valid_until"):
        if k in doc:
            out[k] = _day(doc[k], k, errs)
    a, z = (out.get(k, was.get(k) or "") for k in ("valid_from", "valid_until"))
    if a and z and z < a:
        errs.append(WORDS["err"]["days"])
    if "partner_id" in doc:
        pid = doc["partner_id"]
        if pid in (None, "", 0):
            out["partner_id"] = None
        elif not str(pid).isdigit() or not db.q1("SELECT 1 FROM bizproc_partners WHERE id=? AND business_id=?",
                                                 (int(pid), _bid(b))):
            errs.append(WORDS["err"]["partner"])
        else:
            out["partner_id"] = int(pid)
    if errs:
        raise Invalid(errs)
    return out


def _says_yes(g: dict) -> list[str]:
    """The flat fields of a grant that allow something."""
    out = [k for k in FLAGS if g.get(k)]
    out += [k for k in USES if (g.get("uses") or {}).get(k)] + [k for k in EDITS if (g.get("edits") or {}).get(k)]
    return out + (["marketplaces"] if (g.get("uses") or {}).get("marketplaces") else []) + (
        ["ai_providers"] if g.get("ai_providers") else [])


def _squash(s: str) -> str:
    return re.sub(r"[\s\"'“”‘’„*_>]+", " ", s).strip().lower()


def _moved(g: dict | None, doc: dict, cols: dict) -> list[str]:
    """The fields sent that say something new (a form sends back what it showed as well)."""
    if not g:
        return [k for k in doc if k in FIELDS]
    was, now = fields(g), fields({**g, **cols})
    return [k for k in doc if k in was and was[k] != now[k]]


def _quotes(b: dict, g: dict, doc: dict, quotes: Any, by_robot: bool, moved: list[str]) -> dict:
    """The sentences a robot read the fields from, kept beside the older ones."""
    said = {str(k): _line(v, 600) for k, v in quotes.items() if _line(v)} if isinstance(quotes, dict) else {}
    old = {k: v for k, v in (g.get("read_from") or {}).items() if k not in moved}
    if not by_robot:
        return old
    prf = db.q("SELECT * FROM content_proofs WHERE grant_id=? AND kind IN ('text','eml')", (g.get("id") or 0,))
    letter = _squash("\n".join(text_of(p) for p in [p for p in prf if _counts(p)] or prf))
    errs = []
    for k, v in said.items():
        if letter and _squash(v) not in letter:
            errs.append(WORDS["err"]["quote"].format(field=k, quote=_line(v, 120)))
    if letter:
        after = {**g, **clean(b, doc, g)}
        errs += [WORDS["err"]["no_quote"].format(field=k) for k in _says_yes(after)
                 if k in doc and not said.get(k) and not (g.get("read_from") or {}).get(k)]
    if errs:
        raise Invalid(errs)
    return {**old, **said}


def _writer(by: str) -> str:
    """Who set a field: the member on their own screen, or a robot (an agent of theirs reads a letter as one does)."""
    return "member" if caller.is_member(by) else "robot"


def open_for(b: Any, sites: Iterable[str]) -> dict | None:
    """The grant of one of these sites that is not decided yet."""
    want = set(sites)
    return next((g for g in rows(b, OPEN) if want & set(g["sites"])), None)


def draft(b: dict, doc: dict, *, by: str, robot: bool = False, run_id: str | None = None, grant_id: Any = None,
          quotes: Any = None) -> dict:
    """Write the fields down: into `grant_id`, into the open grant of the same site when a robot asks, else a new one."""
    with db._write_lock:
        g = _need(b, grant_id) if grant_id not in (None, "") else None
        if g is None and robot and isinstance(doc, dict):
            errs: list[str] = []
            g = open_for(b, _hosts(doc.get("sites"), "sites", SITES_MAX, errs))
        if g and g["status"] not in OPEN:
            raise Refused(WORDS["err"]["state"].format(status=WORDS["status"][g["status"]].lower(),
                                                       what=WORDS["err"]["closed"]))
        cols = clean(b, doc, g)
        if not g and not cols.get("sites"):
            raise Invalid(WORDS["err"]["sites"])
        moved = _moved(g, doc, cols)
        read = _quotes(b, g or {}, doc, quotes, robot, moved)
        wrote = {**((g or {}).get("wrote") or {}), **dict.fromkeys(moved, _writer(by))}
        now = time.time()
        if g:
            if g["status"] in OPEN and (cols or read != g["read_from"]):
                _set(g["id"], **cols, read_from=read, wrote=wrote)
            gid = g["id"]
        else:
            gid = db.insert("content_grants", {
                **{k: db.jdump(v) if k in _JSON else v for k, v in cols.items()}, "read_from": db.jdump(read),
                "wrote": db.jdump(wrote),
                "business_id": b["id"], "status": "draft", "created_by": by, "run_id": run_id, "created_at": now,
                "updated_at": now})
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, gid)



def _mail(raw: bytes, most: int = PROOF_TEXT) -> tuple[str, float | None, str]:
    try:
        m = email.message_from_bytes(raw, policy=email.policy.default)
        sender = email.utils.parseaddr(str(m.get("From") or ""))[1].strip().lower()
        if not sender or "@" not in sender:
            return "", None, ""
        when = None
        with contextlib.suppress(TypeError, ValueError, IndexError, OverflowError):
            when = email.utils.parsedate_to_datetime(str(m.get("Date") or "")).timestamp()
        head = "\n".join(f"{k}: {_line(m.get(k))}" for k in ("From", "To", "Date", "Subject") if m.get(k))
        part = m.get_body(preferencelist=("plain", "html"))
        text = part.get_content() if part is not None else ""
        if part is not None and part.get_content_type() == "text/html":
            from .websearch import html_to_text
            text = html_to_text(text, most)[0]
        return sender, when, f"{head}\n\n{text}".strip()
    except Exception:
        return "", None, ""


def text_of(p: dict, most: int = PROOF_TEXT) -> str:
    raw = bytes(p.get("content") or b"")
    if p["kind"] == "text":
        return raw.decode("utf-8", "replace")[:most]
    return _mail(raw, most)[2][:most] if p["kind"] == "eml" else ""


def _has_files(raw: bytes) -> bool:
    """A mail that carries files: the permission may be in one of them."""
    try:
        return any(True for _ in email.message_from_bytes(raw, policy=email.policy.default).iter_attachments())
    except Exception:
        return True


def letter_of(g: dict) -> tuple[str, str]:
    own = [p for p in db.q("SELECT kind, added_by, CASE WHEN kind IN ('text','eml') THEN content END content FROM "
                           "content_proofs WHERE grant_id=? ORDER BY id", (g.get("id") or 0,)) if _counts(p)]
    texts = [text_of(p, PROOF_MAX) for p in own]
    whole = all(t.strip() and not (p["kind"] == "eml" and _has_files(bytes(p["content"]))) for t, p in zip(texts, own))
    return _squash("\n".join(texts)), "none" if not own else "all" if whole else "part"


def _proof_kind(raw: bytes, name: str) -> tuple[str, str] | None:
    """(kind, media type) by the file's own bytes: its name decides nothing but whether it may be a mail."""
    if raw[:1024].lstrip()[:5] == b"%PDF-":
        return "pdf", "application/pdf"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "jpeg", "image/jpeg"
    if name.lower().endswith((".eml", ".txt")) or re.match(rb"(?i)[a-z][a-z0-9-]*:[ \t]", raw):
        return ("eml", "message/rfc822") if _mail(raw)[0] else None
    return None


def add_proof(b: dict, grant_id: Any, *, by: str, name: str = "", data: bytes | None = None, text: str = "",
              sender: str = "", date: str = "") -> dict:
    """A proof for a grant that is not decided yet: a file, or a pasted text with who wrote it and when."""
    errs: list[str] = []
    text = str(text or "").strip()
    if data and text:
        raise Invalid(WORDS["err"]["proof_both"])
    if not data and not text:
        raise Invalid(WORDS["err"]["proof_empty"])
    day, sender = _day(date, "date", errs), _line(sender, 200)
    at = datetime.datetime.fromisoformat(day).replace(tzinfo=datetime.timezone.utc).timestamp() if day else None
    raw = data if data else text.encode()
    if len(raw) > PROOF_MAX:
        raise Invalid(WORDS["err"]["proof_big"])
    if data:
        found = _proof_kind(raw, str(name or ""))
        if not found:
            raise Invalid(WORDS["err"]["proof_type"])
        kind, mime = found
        if kind == "eml":
            sender, at, _t = _mail(raw)
    else:
        kind, mime = "text", "text/plain"
        if not sender:
            errs.append(WORDS["err"]["proof_sender"])
        if not at:
            errs.append(WORDS["err"]["proof_date"])
    if errs:
        raise Invalid(errs)
    name = re.sub(r"[^\w .()-]+", "_", _line(name).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]).strip(". ")[:120] or \
        {"text": "letter.txt", "eml": "mail.eml"}.get(kind, f"proof.{kind}")
    sha = hashlib.sha256(raw).hexdigest()
    with db._write_lock:
        g = _need(b, grant_id)
        if g["status"] not in OPEN:
            raise Refused(WORDS["err"]["state"].format(status=WORDS["status"][g["status"]].lower(),
                                                       what=WORDS["err"]["closed"]))
        have = proofs(g)
        same = next((p for p in have if p["sha256"] == sha), None)
        if same:
            if caller.is_member(by) and not _counts(same):
                db.update("content_proofs", "id", same["id"], {
                    "added_by": by, "added_at": time.time(), "name": name, "sender": sender or same["sender"],
                    "sent_at": at or same["sent_at"]})
            pid = same["id"]
        elif len(have) >= PROOFS_MAX:
            raise Refused(WORDS["err"]["proof_many"].format(n=PROOFS_MAX))
        else:
            pid = db.insert("content_proofs", {
                "grant_id": g["id"], "business_id": b["id"], "kind": kind, "name": name, "mime": mime, "content": raw,
                "sha256": sha, "sender": sender, "sent_at": at, "added_by": by, "added_at": time.time()})
        _set(g["id"], status=g["status"])
    if caller.is_member(by) and kind in ("text", "eml") and (g["run_id"] or g["status"] == "waiting"):
        _tell_robot(b, g, "note_answer")
    sync_tasks(b)
    _changed(b["id"])
    return next(p for p in proofs(g) if p["id"] == pid)


def drop_proof(b: dict, grant_id: Any, proof_id: int) -> dict:
    with db._write_lock:
        g = _need(b, grant_id)
        if g["status"] not in OPEN:
            raise Refused(WORDS["err"]["state"].format(status=WORDS["status"][g["status"]].lower(),
                                                       what=WORDS["err"]["closed"]))
        db.x("DELETE FROM content_proofs WHERE id=? AND grant_id=?", (proof_id, g["id"]))
        _set(g["id"], status=g["status"])
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, grant_id)


def _tell_robot(b: dict, g: dict, note: str, **words: str) -> None:
    from . import watch
    with contextlib.suppress(HTTPException):
        watch.add_note(b, {"text": WORDS[note].format(id=g["id"], site=g["sites"][0], **words)}, APP)



def _member(by: str) -> None:
    if not caller.is_member(by):
        raise Refused(WORDS["err"]["agent"])


def lacks(g: dict, prf: list[dict], at: float | None = None) -> list[str]:
    """What is missing before the grant can be confirmed, in words."""
    err, out = WORDS["err"], []
    if not (g["grantor_name"] or g["grantor_org"]):
        out.append(err["need_grantor"])
    if g["basis"] not in BASIS:
        out.append(err["need_basis"].format(who=who(g)))
    if not any(g[k] for k in KINDS):
        out.append(err["need_kind"])
    if not any(_counts(p) for p in prf):
        out.append(err["need_proof"])
    if g["valid_until"] and g["valid_until"] < today(at):
        out.append(err["over"].format(day=_day_words(g["valid_until"])))
    return out


def _sender_host(p: dict) -> str:
    return p["sender"].rsplit("@", 1)[-1].strip("> ").lower() if "@" in p["sender"] else ""


def _of_sender(site: str, host: str) -> bool:
    """A letter from an address at `host` speaks for `site`."""
    return bool(host) and (covers(site, host) or covers(host, site) or psl.etld1(site) == psl.etld1(host))


def no_company(g: dict) -> bool:
    """Its photos may be changed, and nobody who could do it may receive them (_no: `provider`)."""
    return bool(g["photos"] and (g["edits"].get("background") or g["edits"].get("ai_edit")) and not g["ai_providers"])


def warnings(g: dict, prf: list[dict]) -> list[str]:
    """What the member should look at twice before they confirm."""
    W, out = WORDS["warn"], []
    senders = [_sender_host(p) for p in [p for p in prf if _counts(p)] or prf]
    left = [s for s in g["sites"] if not any(_of_sender(s, h) for h in senders)]
    for p in prf:
        host = _sender_host(p)
        if host:
            sites = left if any(_of_sender(s, host) for s in g["sites"]) else left or g["sites"]
            if sites:
                out.append(W["sender"].format(sender=host, site=_and(sites)))
        elif not p["sender"]:
            out.append(W["no_sender"].format(name=p["name"], grantor=who(g)))
        elif _name_key(p["sender"]) not in (_name_key(g["grantor_name"]), _name_key(g["grantor_org"])):
            out.append(W["other_name"].format(sender=p["sender"], grantor=who(g)))
    out += [W["shared"].format(host=h) for h in (*g["sites"], *g["asset_hosts"]) if shared(h)]
    if not any(g[k] for k in KINDS):
        out.append(W["nothing"])
    if no_company(g):
        out.append(W["no_company"])
    lines = table(g)
    for state in ("not_in_letter", "not_read", "no_sentence", "no_limit"):
        if labels := [x["label"] for x in lines if x.get("from_state") == state]:
            out.append(W[state].format(rows=", ".join(labels)))
    if hosts := [h for x in lines for h in x.get("not_named") or ()]:
        out.append(W["not_named"].format(hosts=_and(hosts), grantor=who(g)))
    return list(dict.fromkeys(out))


def confirm(b: dict, grant_id: Any, by: str, *, sha: str, also: Iterable[str] = ()) -> dict:
    """The member's: this is the permission I have."""
    _member(by)
    if not sha:
        raise Invalid(WORDS["err"]["no_sha"])
    more: list[dict] = []
    for bid in dict.fromkeys(str(x) for x in also or ()):
        o = db.business(bid)
        if not o or o["status"] == "archived" or o["id"] == b["id"]:
            raise Invalid(WORDS["err"]["also"].format(bid=_line(bid, 60)))
        more.append(o)
    with db._write_lock:
        g = _need(b, grant_id)
        prf = proofs(g)
        if g["status"] not in OPEN:
            raise Refused(WORDS["err"]["state"].format(status=WORDS["status"][g["status"]].lower(),
                                                       what=WORDS["err"]["closed"]))
        if sha != scope_sha(g, prf):
            raise Refused(WORDS["err"]["sha"])
        if errs := lacks(g, prf):
            raise Invalid(errs)
        now = time.time()
        _set(g["id"], status="active", sha=sha, confirmed_by=by, confirmed_at=now)
        for o in more:
            if any(x["sha"] == sha for x in rows(o, ("active",))):
                continue
            gid = db.insert("content_grants", {
                **{k: db.jdump(g[k]) if k in _JSON else g[k] for k in (*SCOPE, "read_from", "wrote")},
                "business_id": o["id"], "status": "active", "sha": sha, "confirmed_by": by, "confirmed_at": now,
                "created_by": by, "created_at": now, "updated_at": now})
            db.x("INSERT INTO content_proofs(grant_id, business_id, kind, name, mime, content, sha256, sender, sent_at, "
                 "added_by, added_at) SELECT ?, ?, kind, name, mime, content, sha256, sender, sent_at, added_by, added_at "
                 "FROM content_proofs WHERE grant_id=? ORDER BY id", (gid, o["id"], g["id"]))
    for x in (b, *more):
        events.emit("user", WORDS["event"]["active"].format(by=by, id=g["id"], site=_sites(g)), business_id=x["id"])
        _after(x)
    if g["run_id"]:
        _tell_robot(b, g, "note_active")
    return {"grant": _need(b, grant_id), "more": [o["name"] for o in more]}


def withdraw(b: dict, grant_id: Any, by: str, *, why: str = "", after_end: str = "") -> dict:
    """The member's: the permission does not hold any more (the supplier took it back, or it was a mistake)."""
    _member(by)
    g = _need(b, grant_id)
    if g["status"] != "active":
        raise Refused(WORDS["err"]["not_active"])
    if after_end and after_end not in AFTER_END:
        raise Invalid(WORDS["err"]["after_end"])
    if after_end:
        _set(g["id"], after_end=after_end)
    return _end(b, g["id"], "withdrawn", by, _line(why, 500) or WORDS["end_why"]["withdrawn"].format(by=by))


def refuse(b: dict, grant_id: Any, by: str, *, why: str = "") -> dict:
    _member(by)
    with db._write_lock:
        g = _need(b, grant_id)
        if g["status"] not in OPEN:
            raise Refused(WORDS["err"]["state"].format(status=WORDS["status"][g["status"]].lower(),
                                                       what=WORDS["err"]["closed"]))
        _set(g["id"], status="refused", ended_at=time.time(), ended_by=by,
             end_why=_line(why, 500) or WORDS["end_why"]["refused"])
    if g["run_id"]:
        _tell_robot(b, g, "note_refused")
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, grant_id)


def again(b: dict, grant_id: Any, by: str, run_id: str | None = None, why: str = "") -> dict:
    old = _need(b, grant_id)
    now = time.time()
    if g := next((x for x in rows(b, OPEN) if x["follows"] == old["id"]), None):
        return g
    gid = db.insert("content_grants", {
        **{k: db.jdump(old[k]) if k in _JSON else old[k] for k in SCOPE if k not in ("valid_from", "valid_until")},
        "partner_id": old["partner_id"], "business_id": b["id"], "status": "waiting", "created_by": by, "run_id": run_id,
        "why": _line(why, 500) or old["why"], "follows": old["id"], "created_at": now, "updated_at": now})
    _set(gid, letter=compose(b, _need(b, gid)))
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, gid)


def answer_host(b: dict, grant_id: Any, by: str, host: str, yes: bool) -> dict:
    """The member's: the files on `host`, seen on a page of this grant's sites, belong to it — or they do not."""
    _member(by)
    with db._write_lock:
        g = _need(b, grant_id)
        asked = dict(g["hosts_asked"])
        if host not in asked or g["status"] != "active" or not file_host(host):
            raise Refused(WORDS["err"]["host_known"].format(host=_line(host, 80)))
        asked[host] = {**asked[host], "no": 0 if yes else 1, "answered_at": time.time()}
        fields: dict[str, Any] = {"hosts_asked": asked}
        if yes:
            fields["asset_hosts"] = list(dict.fromkeys([*g["asset_hosts"], host]))[:HOSTS_MAX]
            fields["wrote"] = {**g["wrote"], "asset_hosts": "member"}
            fields["sha"] = scope_sha({**g, **fields})
        _set(g["id"], **fields)
    if yes:
        _after(b)
        _tell_robot(b, g, "note_host", host=host)
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, grant_id)


def file_host(host: str) -> bool:
    """A host that a permission can name: no IP address and no whole group of sites."""
    return bool(_site(host, "", []))


def hosts_open(g: dict) -> list[str]:
    """The file hosts of a confirmed permission the member has not answered yet."""
    return [h for h, x in g["hosts_asked"].items() if not x.get("no") and h not in g["asset_hosts"]] \
        if g["status"] == "active" else []


def ask_host(b: dict, grant_id: int, host: str, *, page_url: str = "", url: str = "") -> bool:
    from . import vault
    with db._write_lock:
        g = get(b, grant_id)
        if not g or g["status"] != "active" or not file_host(host) or host in g["hosts_asked"] or \
                len(g["hosts_asked"]) >= HOSTS_MAX or len(hosts_open(g)) >= HOSTS_OPEN:
            return False
        _set(g["id"], hosts_asked={**g["hosts_asked"], host: {
            "at": time.time(), "page": _line(vault.redact(page_url), 300), "url": _line(vault.redact(url), 300), "no": 0}})
    sync_tasks(b)
    _changed(b["id"])
    return True



_ORDER = ("site", "late", "early", "kind", "asset", "use", "edit", "provider", "trains")


def edit_list(edit: Any) -> list[str]:
    named = {edit} if isinstance(edit, str) else set(edit or ())
    return [k for k in EDITS if k in named] + sorted(x for x in named if x and x not in EDITS)


def judge(g: dict, *, page: str, asset: str, kind: str, use: str = "", edit: str | Iterable[str] = "",
          provider: str = "", trains: bool = False, day: str = "") -> tuple[str, str]:
    W, name = WORDS["deny"], who(g)
    sites, files = g["sites"], (*g["sites"], *g["asset_hosts"])
    if not (page or asset) or page and not any(covers(s, page) for s in sites) or \
            not page and not any(covers(s, asset) for s in files):
        return "site", W["none"].format(host=page or asset) if page or asset else W["none_all"]
    if g["valid_until"] and day > g["valid_until"]:
        return "late", W["late"].format(who=name, day=_day_words(g["valid_until"]))
    if g["valid_from"] and day < g["valid_from"]:
        return "early", W["early"].format(who=name, day=_day_words(g["valid_from"]))
    if kind not in KINDS or not g[kind]:
        return "kind", W["kind"].format(who=name, kind=WORDS["kind"].get(kind, kind))
    if asset and not any(covers(s, asset) for s in files):
        return "asset", W["asset"].format(who=name, host=asset, named=_and(files))
    if use:
        key, uses = venue(use), g["uses"]
        ok = uses.get(use) if use in USES else uses.get("marketplaces") == "any" or key in (uses.get("marketplaces") or [])
        if not ok:
            return "use", W["use"].format(who=name, use=WORDS["use"].get(use) or
                                          WORDS["use"]["venue"].format(name=venue_name(key)))
    for x in edit_list(edit):
        if not g["edits"].get(x):
            return "edit", W["edit"].format(who=name, edit=WORDS["edit"].get(x, x))
    if provider and g["ai_providers"] != "any" and _name_key(provider) not in {_name_key(x) for x in g["ai_providers"]}:
        return "provider", W["provider"].format(who=name, provider=provider)
    if trains and not g["ai_training"]:
        return "trains", W["trains"].format(who=name)
    return "", ""


def allows(b: Any, *, page_url: str = "", asset_url: str = "", kind: str, use: str = "",
           edit: str | Iterable[str] = "", provider: str = "", trains: bool = False, at: float | None = None,
           grants: list[dict] | None = None) -> tuple[bool, str, list[int]]:
    """May this be used, now (or `at`)?"""
    page, asset, day = host_of(page_url) if page_url else "", host_of(asset_url) if asset_url else "", today(at)
    ids: list[int] = []
    miss = ("", WORDS["deny"]["none"].format(host=page or asset) if page or asset else WORDS["deny"]["none_all"])
    for g in rows(b, ("active",)) if grants is None else grants:
        code, why = judge(g, page=page, asset=asset, kind=kind, use=use, edit=edit, provider=provider, trains=trains,
                          day=day)
        if not code:
            ids.append(g["id"])
        elif not miss[0] or _ORDER.index(code) > _ORDER.index(miss[0]):
            miss = (code, why)
    return (True, "", ids) if ids else (False, miss[1], [])


def host_gap(b: Any, *, page_url: str, asset_url: str, kind: str) -> tuple[int, str] | None:
    """(grant, file host) when the file's address is the only thing a grant does not cover: for `ask_host`."""
    page, asset, day = host_of(page_url), host_of(asset_url), today()
    for g in rows(b, ("active",)):
        if page and asset and judge(g, page=page, asset=asset, kind=kind, day=day)[0] == "asset":
            return g["id"], asset
    return None


def auto_download(b: Any, page_url: str) -> bool:
    """A grant of the page's site says in writing that software may download from it (robots.txt is then the grantor's own word against it, and the written one counts)."""
    page, day = host_of(page_url), today()
    return any(g["auto_download"] and any(covers(s, page) for s in g["sites"]) and
               (not g["valid_until"] or day <= g["valid_until"]) and (not g["valid_from"] or day >= g["valid_from"])
               for g in rows(b, ("active",)))



def _letter_sha(x: dict) -> str:
    return _sha([x.get("to") or "", x.get("subject") or "", x.get("body") or ""])


def questions(g: dict) -> list[dict]:
    """The letter's questions, numbered as they are sent: [{n, field, text}]."""
    named = g["letter"].get("venues") or g["uses"].get("marketplaces")
    venues = _and(venue_name(v) for v in (named if isinstance(named, list) and named else WORDS["venues"]))
    return [{"n": n, "field": field, "text": q.format(site=_sites(g), venues=venues)}
            for n, (field, q) in enumerate(WORDS["questions"], 1)]


def compose(b: dict, g: dict) -> dict:
    """The letter that asks for the permission: {to, subject, body}."""
    from . import mailplug
    L = WORDS["letter"]
    name = g["grantor_name"]
    body = "\n\n".join([L["hello_name"].format(name=name) if name else L["hello"], L["intro"].format(site=_sites(g)),
                        L["how"], "\n".join(f"{q['n']}. {q['text']}" for q in questions(g)), L["who"], L["end"],
                        L["sign"]])
    return {"venues": g["letter"].get("venues") or [], "to": mailplug.address(g["grantor_contact"]),
            "subject": L["subject"].format(site=_sites(g)), "body": body}


def request(b: dict, doc: dict, *, why: str, by: str, run_id: str | None = None, more: bool = False) -> dict:
    """A robot needs a source's permission: one open request a site, with the letter ready — the member gets it."""
    err = WORDS["err"]
    why = _line(why, 500)
    cols = clean(b, doc)
    if other := [k for k in doc if k not in ASKS]:
        raise Invalid([err["ask_field"].format(field=k, known=", ".join(ASKS)) for k in other])
    named = (cols.pop("uses", None) or {}).get("marketplaces")
    if not cols.get("sites"):
        raise Invalid(err["sites"])
    if len(why) < 10:
        raise Invalid(err["why"])
    site = cols["sites"][0]
    with db._write_lock:
        g = open_for(b, cols["sites"])
        if g and g["status"] == "waiting":
            raise Refused(err["asked"].format(site=site, id=g["id"]))
        day = today()
        for x in rows(b, ("active", "refused")):
            if not set(x["sites"]) & set(cols["sites"]):
                continue
            if x["status"] == "refused" and time.time() - (x["ended_at"] or 0) < REFUSED_DAYS * DAY:
                raise Refused(err["said_no"].format(site=site, day=_day_words(today(x["ended_at"]))))
            if x["status"] == "active" and not more and not (x["valid_until"] and x["valid_until"] <= _later(
                    RENEW_DAYS)) and (not x["valid_until"] or day <= x["valid_until"]):
                raise Refused(err["has"].format(site=site, id=x["id"]))
        if len(rows(b, ("waiting",))) >= REQUESTS_MAX:
            raise Refused(err["too_many"].format(n=REQUESTS_MAX))
        now = time.time()
        if g:
            new = {k: v for k, v in cols.items() if v and g["wrote"].get(k) != "member"}
            _set(g["id"], **new, status="waiting", why=why, run_id=run_id or g["run_id"],
                 wrote={**g["wrote"], **dict.fromkeys(_moved(g, new, new), _writer(by))})
            gid = g["id"]
        else:
            gid = db.insert("content_grants", {
                **{k: db.jdump(v) if k in _JSON else v for k, v in cols.items()}, "business_id": b["id"],
                "wrote": db.jdump(dict.fromkeys(cols, _writer(by))), "status": "waiting", "why": why, "created_by": by,
                "run_id": run_id, "created_at": now, "updated_at": now})
        _set(gid, letter={"venues": named if isinstance(named, list) else []})
        _set(gid, letter=compose(b, _need(b, gid)))
    g = _need(b, gid)
    events.emit("tool", WORDS["event"]["asked"].format(site=_sites(g), why=why), business_id=b["id"], run_id=run_id)
    sync_tasks(b)
    _changed(b["id"])
    return g


def edit_letter(b: dict, grant_id: Any, by: str, *, to: Any, subject: Any, body: Any) -> dict:
    """The member's own words for the letter."""
    from . import mailplug, secretscan
    err = WORDS["err"]
    subject, text = _line(subject, 300), str(body or "").strip()
    if not subject or not text or len(text) > 20_000:
        raise Invalid(err["letter_text"])
    addr = mailplug.address(to)
    if str(to or "").strip() and not addr:
        raise Invalid(err["letter_to"])
    if secretscan.find(f"{subject}\n{text}"):
        raise Invalid(err["secret"].format(field="body"))
    with db._write_lock:
        g = _need(b, grant_id)
        _letter_open(g)
        _set(g["id"], letter={"venues": g["letter"].get("venues") or [], "to": addr, "subject": subject, "body": text})
    _changed(b["id"])
    return _need(b, grant_id)


def _letter_open(g: dict) -> dict:
    """The letter, when it was not sent and may be."""
    err, L = WORDS["err"], g["letter"]
    if not L.get("body") or g["status"] not in OPEN:
        raise Refused(err["letter_none"])
    if L.get("state") == "sent":
        raise Refused(err["letter_sent"].format(day=_day_words(today(L.get("sent_at")))))
    if L.get("state") == "unconfirmed":
        raise Refused(err["letter_unsure"])
    if L.get("state") == "sending":
        raise Refused(err["letter_busy"] if time.time() - (L.get("sent_at") or 0) < STALE_SENDING_S
                      else err["letter_unsure"])
    return L


def send_letter(b: dict, grant_id: Any, by: str, *, sha: str) -> dict:
    """The member's click: this very text, from their own mailbox (mailplug.py), once."""
    from . import mailplug, vault
    _member(by)
    err = WORDS["err"]
    plug = mailplug.active(b)
    with db._write_lock:
        g = _need(b, grant_id)
        L = _letter_open(g)
        if sha != _letter_sha(L):
            raise Refused(err["sha"])
        if WORDS["letter"]["sign"] in L["body"]:
            raise Refused(err["letter_name"])
        if not mailplug.address(L.get("to")):
            raise Invalid(err["letter_to"])
        if plug["name"] == "manual":
            raise Refused(err["letter_mailbox"].format(why=plug["words"]))
        _set(g["id"], letter={**L, "state": "sending", "sent_at": time.time(), "by": by})
    res = mailplug.hand_over(b, plug, to=L["to"], subject=L["subject"], body=L["body"])
    state, why = res["state"], _line(vault.redact(res.get("why") or ""), 300)
    kept = {"sent": "sent", "unconfirmed": "unconfirmed"}.get(state, "failed")
    with db._write_lock:
        now_ = _need(b, grant_id)
        if now_["letter"].get("state") != "sent":
            _set(g["id"], letter={**L, "state": kept, "why": why, "sent_at": time.time(), "by": by,
                                  "message_id": res.get("message_id") or ""},
                 **({"status": "waiting"} if now_["status"] in OPEN else {}))
    if kept == "sent":
        events.emit("user", WORDS["event"]["letter"].format(id=g["id"], site=_sites(g)), business_id=b["id"])
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, grant_id)


def letter_sent(b: dict, grant_id: Any, by: str) -> dict:
    """The member's: I sent it myself (or it is in the Sent folder after all)."""
    _member(by)
    with db._write_lock:
        g = _need(b, grant_id)
        if g["status"] not in OPEN or not g["letter"].get("body"):
            raise Refused(WORDS["err"]["letter_none"])
        _set(g["id"], letter={**g["letter"], "state": "sent", "sent_at": time.time(), "by": by}, status="waiting")
    sync_tasks(b)
    _changed(b["id"])
    return _need(b, grant_id)



_at_end: list[Callable[[dict, dict], list[dict]]] = []


def on_end(fn: Callable[[dict, dict], list[dict]]) -> None:
    if fn not in _at_end:
        _at_end.append(fn)


def listings_of(b: dict, g: dict) -> list[dict]:
    out = []
    for fn in list(_at_end):
        try:
            out += fn(b, g) or []
        except Exception as e:
            events.emit("error", f"the listings of an ended permission could not be read: {type(e).__name__}: "
                                 f"{str(e)[:200]}", business_id=b["id"])
    return out


def _after(b: dict) -> None:
    """The rights changed: every picture's state follows, then the tasks."""
    from . import images
    images.refresh(b)
    sync_tasks(b)
    _changed(b["id"])


def _end(b: dict, gid: int, status: str, by: str, why: str) -> dict:
    with db._write_lock:
        g = _need(b, gid)
        if g["status"] != "active":
            return g
        _set(gid, status=status, ended_at=time.time(), ended_by=by, end_why=why)
    events.emit("supervisor", WORDS["event"]["ended"].format(id=g["id"], site=_sites(g), why=why), business_id=b["id"])
    if status == "expired":
        db.notify(b["id"], "warn", WORDS["bell"]["ended"].format(site=_sites(g)))
    _after(b)
    return _need(b, gid)


def _later(days: int, at: float | None = None) -> str:
    return today((time.time() if at is None else at) + days * DAY)


def _renewed(g: dict, active: list[dict]) -> bool:
    """Another confirmed grant of the same sites goes on for longer."""
    return any(x["id"] != g["id"] and set(g["sites"]) <= set(x["sites"]) and
               (not x["valid_until"] or x["valid_until"] > g["valid_until"]) for x in active)


def end_over(b: dict, now: float | None = None) -> int:
    """The permissions of this business whose last day is past end."""
    n, day = 0, today(now)
    for g in rows(b, ("active",)):
        if g["valid_until"] and g["valid_until"] < day:
            _end(b, g["id"], "expired", APP, WORDS["end_why"]["expired"].format(day=_day_words(g["valid_until"])))
            n += 1
    return n


def run_pass(now: float | None = None) -> int:
    from . import images
    now, n = time.time() if now is None else now, 0
    for r in db.q("SELECT DISTINCT business_id FROM content_grants"):
        b = db.business(r["business_id"])
        if not b or b["status"] == "archived":
            continue
        try:
            n += end_over(b, now)
            if any(g["valid_from"] and g["valid_from"] <= today(now) for g in rows(b, ("active",))):
                images.refresh(b)
            sync_tasks(b, now)
        except Exception as e:
            events.emit("error", f"the permissions' daily pass failed: {type(e).__name__}: {str(e)[:200]}",
                        business_id=b["id"])
    return n


_bg: dict[str, Any] = {"thread": None, "last": 0.0}


def tick() -> None:
    """The app's clock (ops.tick): the pass in its own thread, hourly."""
    t = _bg["thread"]
    if t is not None and t.is_alive() or time.time() - _bg["last"] < PASS_EVERY_S:
        return
    _bg["last"] = time.time()
    _bg["thread"] = threading.Thread(target=run_pass, daemon=True, name="content-rights")
    _bg["thread"].start()



def _link(bid: str, g: dict) -> list[dict]:
    return [{"title": WORDS["task"]["open"], "url": f"#/b/{bid}/pictures?permission={g['id']}"}]


def _wanted(b: dict, now: float) -> dict[str, dict]:
    T, B, out = WORDS["task"], WORDS["bell"], {}
    all_, bid = rows(b), b["id"]
    active = [g for g in all_ if g["status"] == "active"]
    for g in all_:
        w, site, ref = who(g), _sites(g), f"{REF}{g['id']}"
        base = {"checklist": True, "links": _link(bid, g)}
        if g["status"] in OPEN:
            mine = any(_counts(p) for p in proofs(g))
            robots = bool(g["run_id"] or g["read_from"])
            if g["status"] == "waiting" and not mine:
                out[ref] = {**base, "title": T["request"].format(who=w), "about": "request",
                            "body": T["request_body"].format(site=site, why=g["why"] or "—"),
                            "bell": B["request"].format(site=site)}
            elif mine or robots:
                out[ref] = {**base, "title": T["confirm"].format(who=w), "about": f"confirm:{scope_sha(g)}",
                            "body": T["confirm_body" if mine else "draft_body"].format(who=w, site=site),
                            "bell": B["confirm"].format(site=site)}
        elif g["status"] == "active":
            for host in hosts_open(g):
                body = T["host_body"].format(site=site, host=host, who=w, page=g["hosts_asked"][host].get("page") or "—")
                out[f"{ref}:host:{host}"] = {
                    **base, "title": T["host"].format(host=host, who=w), "about": "host",
                    "body": body + (f"\n\n{T['host_shared'].format(host=host, site=site)}" if shared(host) else "")}
            if g["valid_until"] and today(now) <= g["valid_until"] <= _later(RENEW_DAYS, now) and \
                    not _renewed(g, active):
                day = _day_words(g["valid_until"])
                out[f"{ref}:renew"] = {**base, "title": T["renew"].format(who=w, day=day), "about": g["valid_until"],
                                       "body": T["renew_body"].format(who=w, day=day, site=site),
                                       "bell": B["renew"].format(site=site, day=day)}
        elif g["status"] in ENDED and (left := listings_of(b, g)):
            lines = [T["maybe" if x.get("maybe") else "listed"].format(
                title=_line(x.get("title"), 120) or "?", venue=venue_name(venue(x.get("venue")))) for x in left[:50]]
            if len(left) > 50:
                lines.append(T["more"].format(n=f"{len(left) - 50:,}"))
            out[f"{ref}:ended"] = {
                **base, "title": T["ended"].format(who=w, n=f"{len(left):,} {T['listings'][len(left) != 1]}"),
                "about": db.jdump(sorted(lines)), "body": T["ended_" + g["after_end"]].format(
                    who=w, site=site, day=_day_words(today(g["ended_at"])), list="\n".join(f"- {x}" for x in lines))}
    return out


def sync_tasks(b: dict, now: float | None = None) -> None:
    """The member's rows of this business as they should be now."""
    b = db.business(b["id"])
    if b and b["status"] != "archived":
        member_tasks.sync(CATEGORY, b["id"], _wanted(b, time.time() if now is None else now), note=WORDS["task"]["over"],
                          done=True)


def _task_refuse(t: dict, op: str, answer: str) -> str | None:
    """A click on one of these rows: they are decided on the permission itself; put away they stay until it changes."""
    b = db.business(t["business_id"])
    if b and t["ref"] in _wanted(b, time.time()):
        return WORDS["task"]["done"] if op == "done" else None
    if b:
        sync_tasks(b)
    return None if op == "dismiss" else member_tasks.WORDS["over"]


member_tasks.register(CATEGORY, refuse=_task_refuse, page=True, away=True)



def _behind(g: dict, letter: str, readable: str, keys: tuple[str, ...], says: bool, limit: bool) -> dict:
    def missing(state: str, **words: str) -> dict:
        return {"from": "", "from_state": state, "from_missing": WORDS["from_missing"][state].format(**words)}

    read, by = g["read_from"], {g["wrote"][k] for k in keys if g["wrote"].get(k)}
    quote = next((read[k] for k in keys if read.get(k)), "")
    if quote and readable != "none" and _squash(quote) in letter:
        return {"from": quote}
    if quote:
        return missing({"all": "not_in_letter", "part": "not_read"}.get(readable, "no_letter"), quote=quote)
    if by == {"member"}:
        return {"from": ""}
    if says and ("robot" in by or g["follows"]):
        return missing("no_sentence" if by else "as_before")
    robots = bool(read or any(w == "robot" and k not in ASKS for k, w in g["wrote"].items()) or
                  g["wrote"].get("marketplaces") == "robot")
    return missing("no_limit") if limit and (robots or g["follows"]) else {"from": ""}


def _named(host: str, letter: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9-]){re.escape(host)}(?![a-z0-9-]|\.[a-z0-9])", letter))


def table(g: dict, *, private: bool = True) -> list[dict]:
    R, yes, no = WORDS["rows"], WORDS["yes"], WORDS["no"]
    uses, edits, says_yes = g["uses"], g["edits"], _says_yes(g)
    letter, readable = letter_of(g) if private and (g["read_from"] or "robot" in g["wrote"].values()) else ("", "none")
    out = []

    def line(field: str, ok: Any, words: str = "", *names: str, says: bool | None = None, limit: bool = False) -> None:
        out.append({"field": field, "label": R[field], "yes": bool(ok), "words": words or (yes if ok else no), "from": "",
                    **(_behind(g, letter, readable, (field, *names), field in says_yes if says is None else says, limit)
                       if private else {})})

    def names_(v: Any, shown: Callable[[str], str]) -> str:
        return WORDS["any"] if v == "any" else _and(shown(x) for x in v or []) or no

    senders = [_sender_host(p) for p in proofs(g) if _counts(p)] if private and g.get("id") else []
    for k, named in (("sites", g["sites"]), ("asset_hosts", g["asset_hosts"])):
        line(k, named, _and(named) or WORDS["no_hosts"], says=False)
        gone = [h for h in named if not _named(h, letter) and (shared(h) or not any(_of_sender(h, s) for s in senders))] \
            if g["wrote"].get(k) == "robot" and readable != "none" else []
        if gone:
            state = "not_named" if readable == "all" else "not_named_read"
            out[-1].update(from_state=state, not_named=gone,
                           from_missing=WORDS["from_missing"][state].format(hosts=_and(gone)))
    line("basis", g["basis"], WORDS["basis"][g["basis"]].format(who=who(g)), "may_sublicense", says=bool(g["basis"]))
    for k in KINDS:
        line(k, g[k])
    m = uses.get("marketplaces")
    line("marketplaces", m, names_(m, venue_name))
    for k in USES:
        line(k, uses.get(k))
    for k in EDITS:
        line(k, edits.get(k))
    line("ai_providers", g["ai_providers"], names_(g["ai_providers"], str))
    line("ai_training", g["ai_training"])
    line("auto_download", g["auto_download"])
    line("territory", True, g["territory"] or WORDS["worldwide"], says=bool(g["territory"]), limit=not g["territory"])
    a, z = g["valid_from"], g["valid_until"]
    when = " ".join(x for x in (WORDS["from"].format(day=_day_words(a)) if a else "",
                                WORDS["until"].format(day=_day_words(z)) if z else "") if x)
    line("valid", True, when[:1].upper() + when[1:] if when else WORDS["always"], "valid_from", "valid_until",
         says=bool(when), limit=not when)
    line("after_end", True, WORDS["after_end"][g["after_end"]], says=g["after_end"] == "sell_out")
    line("credit_line", True, g["credit_line"] or WORDS["no_credit"], says=bool(g["credit_line"]),
         limit=not g["credit_line"])
    return out


def fields(g: dict) -> dict:
    """The flat fields as FIELDS names them: what the page's form shows and sends back."""
    return {**{k: g[k] for k in ("sites", "asset_hosts", *TEXTS, "basis", *FLAGS, "ai_providers", "valid_from",
                                 "valid_until", "after_end", "partner_id")},
            "marketplaces": g["uses"].get("marketplaces") or [], **{k: int(bool(g["uses"].get(k))) for k in USES},
            **{k: int(bool(g["edits"].get(k))) for k in EDITS}}


def proof_view(p: dict, *, text: str = "") -> dict:
    robot = not _counts(p)
    return {"id": p["id"], "kind": p["kind"], "name": p["name"], "size": p.get("size"), "sender": p["sender"],
            "sent_on": today(p["sent_at"]) if p["sent_at"] else "", "added_by": p["added_by"], "by_robot": robot,
            "counts": not robot, "note": f"{WORDS['by_robot'].capitalize()}. {WORDS['not_counted']}" if robot else "",
            "url": f"api/rights/proofs/{p['id']}", **({"text": text} if text else {})}


def card(b: dict, g: dict, *, private: bool = False, member: bool = False) -> dict:
    """One grant for the page."""
    prf = proofs(g) if private else []
    out = {"id": g["id"], "status": g["status"], "status_label": WORDS["status"][g["status"]], "who": who(g),
           "sites": g["sites"], "asset_hosts": g["asset_hosts"], "table": table(g, private=private),
           "scope_note": g["scope_note"],
           "valid_until": g["valid_until"], "follows": g["follows"], "end_why": g["end_why"],
           "ended_on": today(g["ended_at"]) if g["ended_at"] else "",
           "confirmed_on": today(g["confirmed_at"]) if g["confirmed_at"] else "", "can": []}
    if not private:
        return out
    L = g["letter"]
    out.update(
        fields=fields(g), why=g["why"], created_by=g["created_by"], confirmed_by=g["confirmed_by"],
        proofs=[proof_view(p) for p in prf], warnings=warnings(g, prf) if g["status"] in OPEN else [],
        lacks=lacks(g, prf) if g["status"] in OPEN else [], sha=scope_sha(g, prf),
        statement=WORDS["statement"].format(grantor=who(g)),
        hosts=[{"host": h, "page": g["hosts_asked"][h].get("page") or "", **({"note": WORDS["task"]["host_shared"].format(
            host=h, site=_sites(g))} if shared(h) else {})} for h in hosts_open(g)],
        letter={**{k: L.get(k) or "" for k in ("to", "subject", "body", "state", "why")}, "sha": _letter_sha(L),
                "sent_on": today(L["sent_at"]) if L.get("state") == "sent" and L.get("sent_at") else "",
                "questions": questions(g)} if L.get("body") else None)
    if member:
        out["can"] = {"draft": ["edit", "proof", "confirm", "refuse"], "waiting": ["edit", "proof", "confirm", "refuse"],
                      "active": ["withdraw", "again"], "expired": ["again"], "withdrawn": ["again"]}.get(g["status"], [])
        out["can"] = [*out["can"], *(["letter"] if L.get("body") and g["status"] in OPEN and
                                     L.get("state") in (None, "", "failed") else [])]
    return out


def view(b: dict, *, private: bool = False, member: bool = False) -> dict:
    """GET …/rights: every permission, the open ones first, then the confirmed, then the ended."""
    from . import mailplug
    order = {s: n for n, s in enumerate(("waiting", "draft", "active", "expired", "withdrawn", "refused"))}
    out = {"grants": [card(b, g, private=private, member=member) for g in
                      sorted(rows(b), key=lambda g: (order[g["status"]], -g["id"]))],
           "words": {k: WORDS[k] for k in ("rows", "statement", "also", "status", "after_end", "yes", "no")},
           "venues": [{"key": k, "name": v} for k, v in WORDS["venues"].items()], "member": member}
    if private:
        plug = mailplug.active(b)
        out["mailbox"] = {"ok": plug["name"] != "manual", "address": plug["address"],
                          "words": "" if plug["name"] != "manual" else plug["words"]}
    if member:
        out["others"] = [{"id": o["id"], "name": o["name"]} for o in db.businesses() if o["id"] != b["id"]]
    return out


def robot_view(b: dict, g: dict, *, whole: bool = False) -> dict:
    """A grant as a robot reads it: what it allows in the fields' own names, and with `whole` the letter's text."""
    f = fields(g)
    out = {"id": g["id"], "status": g["status"], "sites": g["sites"], "asset_hosts": g["asset_hosts"], "who": who(g),
           "allowed": {k: f[k] for k in _says_yes(g)}, "credit_line": g["credit_line"], "territory": g["territory"],
           "valid_from": g["valid_from"], "valid_until": g["valid_until"], "after_end": g["after_end"]}
    if g["status"] != "active":
        out["note"] = WORDS["status"][g["status"]] + (f": {g['end_why']}" if g["end_why"] else "")
    if whole:
        out.update(basis=g["basis"], scope_note=g["scope_note"], read_from=g["read_from"],
                   proofs=[{"id": p["id"], "kind": p["kind"], "name": p["name"], "sender": p["sender"],
                            "sent_on": today(p["sent_at"]) if p["sent_at"] else "", "by_member": _counts(p),
                            "text": text_of(p)} for p in
                           db.q("SELECT * FROM content_proofs WHERE grant_id=? ORDER BY id", (g["id"],))])
    return out



def review(b: dict, now: float, apply: bool) -> list[dict]:
    """What a crash, a restore or a hand in the database left: [{check, problem, evidence, fix, applied}]."""
    out: list[dict] = []

    def found(check: str, problem: str, evidence: str, fix: str, do: Callable[[], Any]) -> None:
        if apply:
            do()
        out.append({"check": check, "problem": problem, "evidence": evidence, "fix": fix, "applied": bool(apply)})

    for g in rows(b):
        gid, name = g["id"], who(g)
        if g["status"] == "active":
            prf = proofs(g)
            if g["valid_until"] and g["valid_until"] < _later(-1, now):
                found("rights_over", f"the permission of {name} is past its last day and still counts as confirmed",
                      f"grant {gid}: last day {g['valid_until']}", "end it",
                      lambda gid=gid, d=g["valid_until"]: _end(b, gid, "expired", APP, WORDS["end_why"][
                          "expired"].format(day=_day_words(d))))
            elif g["sha"] != scope_sha(g, prf) or not any(_counts(p) for p in prf):
                found("rights_unconfirmed", f"the permission of {name} is not what the member confirmed",
                      f"grant {gid}: its fields or its proofs changed after {today(g['confirmed_at'] or 0)}",
                      "ask the member to confirm it again", lambda gid=gid: (_set(gid, status="waiting", sha=""), _after(b)))
        elif g["status"] in OPEN and g["letter"].get("state") == "sending" and \
                now - (g["letter"].get("sent_at") or 0) > STALE_SENDING_S:
            found("rights_letter", f"a letter to {name} was being sent when the app stopped",
                  f"grant {gid}: since {today(g['letter'].get('sent_at'))}",
                  "say that nobody knows whether it arrived; never send it again by itself",
                  lambda gid=gid, x=g["letter"]: (_set(gid, letter={**x, "state": "unconfirmed"}), sync_tasks(b)))
    lost = db.q1("SELECT COUNT(*) n FROM content_proofs p WHERE p.business_id=? AND NOT EXISTS (SELECT 1 FROM "
                 "content_grants g WHERE g.id=p.grant_id)", (b["id"],))["n"]
    if lost:
        found("rights_proofs", f"{lost} proofs belong to no permission", "content_proofs without their grant", "delete them",
              lambda: db.x("DELETE FROM content_proofs WHERE business_id=? AND grant_id NOT IN (SELECT id FROM "
                           "content_grants)", (b["id"],)))
    return out



def say(fn: Callable[[], Any]) -> Any:
    """Do it, with this module's two errors as the app's own answers."""
    try:
        return fn()
    except Invalid as e:
        raise HTTPException(422, {"errors": e.errors}) from None
    except Refused as e:
        raise HTTPException(409, e.words) from None


def guest(request: Request) -> bool:
    from . import app_access
    return bool(app_access.viewer(request)["guest"])


def member_of(request: Request) -> str:
    label = caller.label(request)
    if not caller.is_member(label):
        raise HTTPException(403, WORDS["err"]["agent"])
    if guest(request):
        raise HTTPException(403, WORDS["err"]["guest"])
    return label


def writer_of(request: Request) -> str:
    """The member's or their agent's label (never a guest's): who may write a draft down."""
    if guest(request):
        raise HTTPException(403, WORDS["err"]["guest"])
    return caller.label(request)


def business_of(bid: str, *, write: bool = False) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    if write and b["status"] == "archived":
        raise HTTPException(409, WORDS["err"]["archived"])
    return b


def decoded(data: Any, most: int, big: str, bad: str) -> bytes:
    if not isinstance(data, str) or not data:
        return b""
    if len(data) > (most * 4) // 3 + 8:
        raise HTTPException(413, {"errors": [big]})
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, {"errors": [bad]}) from None


def _done(b: dict, gid: Any, said: str, request: Request, **more: Any) -> dict:
    return {"ok": True, "said": said, "grant": card(b, _need(b, gid), private=True, member=caller.is_member(
        caller.label(request))), **more}


@router.get("/api/businesses/{bid}/rights")
def get_rights(bid: str, request: Request):
    private = not guest(request)
    return view(business_of(bid), private=private, member=private and caller.is_member(caller.label(request)))


@router.post("/api/businesses/{bid}/rights")
def post_rights(bid: str, request: Request, body: dict = Body(default={})):
    by, b = writer_of(request), business_of(bid, write=True)
    g = say(lambda: draft(b, body.get("fields") if "fields" in body else body, by=by))
    return _done(b, g["id"], WORDS["said"]["draft"], request)


@router.put("/api/businesses/{bid}/rights/{gid}")
def put_rights(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = writer_of(request), business_of(bid, write=True)
    say(lambda: draft(b, body.get("fields") if "fields" in body else body, by=by, grant_id=gid))
    return _done(b, gid, WORDS["said"]["draft"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/proofs")
def post_proof(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = writer_of(request), business_of(bid, write=True)
    raw = decoded(body.get("data"), PROOF_MAX, WORDS["err"]["proof_big"], WORDS["err"]["proof_type"])
    say(lambda: add_proof(b, gid, by=by, name=str(body.get("name") or ""), data=raw or None, text=body.get("text") or "",
                          sender=body.get("sender") or "", date=body.get("date") or ""))
    return _done(b, gid, WORDS["said"]["proof"], request)


@router.delete("/api/businesses/{bid}/rights/{gid}/proofs/{pid}")
def delete_proof(bid: str, gid: int, pid: int, request: Request):
    member_of(request)
    b = business_of(bid, write=True)
    say(lambda: drop_proof(b, gid, pid))
    return _done(b, gid, WORDS["said"]["proof_gone"], request)


@router.get("/api/rights/proofs/{pid}")
def get_proof(pid: int, request: Request):
    """A proof, as a download only and to the member only: somebody else made this file."""
    member_of(request)
    p = db.q1("SELECT * FROM content_proofs WHERE id=?", (pid,))
    if not p:
        raise HTTPException(404, WORDS["err"]["proof_gone"])
    text = p["kind"] in ("text", "eml")
    name = p["name"] + (".txt" if p["kind"] == "eml" else "")
    ascii_ = re.sub(r"[^A-Za-z0-9 ._()-]+", "_", name)
    return Response(bytes(p["content"]), media_type="text/plain; charset=utf-8" if text else p["mime"], headers={
        "Content-Disposition": f"attachment; filename=\"{ascii_}\"; filename*=UTF-8''{urllib.parse.quote(name)}",
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-store"})


@router.post("/api/businesses/{bid}/rights/{gid}/confirm")
def post_confirm(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    also = body.get("also") if isinstance(body.get("also"), list) else []
    got = say(lambda: confirm(b, gid, by, sha=str(body.get("sha") or ""), also=also))
    S = WORDS["said"]
    return _done(b, gid, S["active_more"].format(n=len(got["more"]), names=_and(got["more"])) if got["more"]
                 else S["active"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/withdraw")
def post_withdraw(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    say(lambda: withdraw(b, gid, by, why=body.get("why") or "", after_end=str(body.get("after_end") or "")))
    return _done(b, gid, WORDS["said"]["withdrawn"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/refuse")
def post_refuse(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    say(lambda: refuse(b, gid, by, why=body.get("why") or ""))
    return _done(b, gid, WORDS["said"]["refused"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/again")
def post_again(bid: str, gid: int, request: Request):
    by, b = member_of(request), business_of(bid, write=True)
    g = say(lambda: again(b, gid, by))
    return _done(b, g["id"], WORDS["said"]["again"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/host")
def post_host(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    host, yes = _line(body.get("host"), 300).lower(), body.get("yes") is True
    say(lambda: answer_host(b, gid, by, host, yes))
    return _done(b, gid, WORDS["said"]["host_yes" if yes else "host_no"].format(host=host), request)


@router.put("/api/businesses/{bid}/rights/{gid}/letter")
def put_letter(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    say(lambda: edit_letter(b, gid, by, to=body.get("to"), subject=body.get("subject"), body=body.get("body")))
    return _done(b, gid, WORDS["said"]["letter"], request)


@router.post("/api/businesses/{bid}/rights/{gid}/letter/send")
def post_letter(bid: str, gid: int, request: Request, body: dict = Body(default={})):
    by, b = member_of(request), business_of(bid, write=True)
    g = say(lambda: send_letter(b, gid, by, sha=str(body.get("sha") or "")))
    L, S = g["letter"], WORDS["said"]
    said = {"sent": S["letter_sent"].format(to=L["to"]), "unconfirmed": S["letter_unsure"].format(why=L.get("why") or "—")
            }.get(L["state"], S["letter_failed"].format(why=L.get("why") or "—"))
    return {**_done(b, gid, said, request), "ok": L["state"] == "sent"}


@router.post("/api/businesses/{bid}/rights/{gid}/letter/sent")
def post_letter_sent(bid: str, gid: int, request: Request):
    by, b = member_of(request), business_of(bid, write=True)
    say(lambda: letter_sent(b, gid, by))
    return _done(b, gid, WORDS["said"]["letter_marked"], request)



def _robot(ctx: dict) -> str:
    return "the robot" if not ctx.get("script") else f"the script {str(ctx['script']).split(':', 1)[-1]}"


def robot_say(fn: Callable[[], Any]) -> Any:
    from .agent_api import Bad
    try:
        return fn()
    except Invalid as e:
        raise Bad(e.errors) from None
    except Refused as e:
        raise Bad(e.words) from None


_NONE = re.compile(re.escape(WORDS["deny"]["none"].partition("{host}")[0]) + r"(\S+)\.(?=\s|$)")


def _next_step(v: Any) -> Any:
    if isinstance(v, str):
        m = _NONE.search(v)
        return f"{v} {WORDS['deny']['ask'].format(host=m[1])}" if m else v
    if isinstance(v, dict):
        return {k: _next_step(x) for k, x in v.items()}
    return [_next_step(x) for x in v] if isinstance(v, list) else v


def robots_words(handler: Callable[[str], Callable]) -> Callable[[str], Callable]:
    from .agent_api import Bad

    def named(name: str) -> Callable:
        def deco(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def run(ctx, body):
                try:
                    return _next_step(fn(ctx, body))
                except Bad as e:
                    raise Bad(_next_step(e.detail["errors"])) from None
            return handler(name)(run)
        return deco
    return named


def register_agent_commands() -> None:
    """`hcb rights draft | list | request`."""
    from .agent_api import Bad, _b, _emit, handler

    @handler("rights_list")
    def rights_list(ctx, body):
        b = _b(ctx)
        if body.get("id") not in (None, ""):
            g = get(b, body["id"])
            if not g:
                raise Bad(WORDS["err"]["gone"])
            return {"grant": robot_view(b, g, whole=True)}
        got = [robot_view(b, g) for g in rows(b)]
        site = host_of(body.get("site")) if body.get("site") else ""
        if site:
            got = [g for g in got if any(covers(s, site) for s in g["sites"])]
        return {"grants": got}

    @handler("rights_draft")
    def rights_draft(ctx, body):
        b = _b(ctx)
        fields_ = body.get("fields") if isinstance(body.get("fields"), dict) else {}
        fresh = bool(body.get("id") in (None, "") and not open_for(b, _hosts(fields_.get("sites"), "", SITES_MAX, [])))
        g = robot_say(lambda: draft(b, fields_, by=_robot(ctx), robot=True, run_id=ctx.get("run_id") or "",
                                    grant_id=body.get("id"), quotes=body.get("quotes")))
        p = body.get("proof") if isinstance(body.get("proof"), dict) else None
        if p:
            raw = _proof_file(b, p.get("path")) if p.get("path") else None
            robot_say(lambda: add_proof(b, g["id"], by=_robot(ctx), name=str(p.get("name") or p.get("path") or ""),
                                        data=raw, text=p.get("text") or "", sender=p.get("sender") or "",
                                        date=p.get("date") or ""))
        _emit(ctx, "tool", f"hcb rights draft: #{g['id']} ({_sites(g)})")
        g = _need(b, g["id"])
        return {"ok": True, "new": fresh, "grant": robot_view(b, g),
                "note": "Nothing is allowed by it yet: the member compares it with the letter and confirms it." + (
                    " It allows changes, but names no AI company: every cut-out and every edit would be refused, also after the "
                    "member confirmed it. When the letter allows AI tools, name the companies it names, or any: `hcb rights draft "
                    f"--id {g['id']} --ai-providers any`." if no_company(g) else "")}

    @handler("rights_request")
    def rights_request(ctx, body):
        b = _b(ctx)
        fields_ = body.get("fields") if isinstance(body.get("fields"), dict) else {}
        g = robot_say(lambda: request(b, fields_, why=body.get("why") or "", by=_robot(ctx),
                                      run_id=ctx.get("run_id") or "", more=bool(body.get("more"))))
        return {"ok": True, "id": g["id"], "task": WORDS["task"]["request"].format(who=who(g)),
                "note": "The member has the letter. Go on with other work: a note tells you when the answer is there."}


def _proof_file(b: dict, path: Any) -> bytes:
    """A file of the business's folder, read as it is there: no link is followed."""
    from . import images
    try:
        return images.read_inside(b, path, PROOF_MAX)
    except images.Invalid as e:
        from .agent_api import Bad
        raise Bad([WORDS["err"]["proof_path"], *e.errors]) from None
