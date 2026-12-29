from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import imaplib
import json
import re
import secrets
import ssl
import threading
import time
from email.message import Message
from typing import Any, Callable

from fastapi import APIRouter, Body, HTTPException, Request

from . import browser, db, mailbox

TEST_S = 600
TEST_POLL_S = 5
TEST_BODIES_MAX = 60
CLOCK_SLACK_S = 5
SCAN_MAX = 20
TEXTS_MAX = 5
MAIL_CHARS_MAX = 20000
NEAR = 80
READER_TTL_S = 900
LOOK_TTL_S = 60
ASK_TTL_S = 86400
TEMPLATE_MAX = 2500
NAMES_MAX = 8
DOT = "•"

LEARNED = ("to", "forwarder", "own", "app", "template", "part", "checked", "delay_s", "tested_at", "box")

WORDS = {
    "labels": {
        "username": "Phone number",
        "secret": "",
        "url": "",
        "number_tip": "With + and the country code, such as +1 555 123 4567",
        "how": "Who reads the texts",
        "manual": "I read the texts myself",
        "manual_tip": "The app saves only the number. When a site texts a code, you are asked for it.",
        "forwarded": "My phone forwards them to a mailbox",
        "forwarded_tip": "The app takes the code out of the forwarded text and types it. The robot never sees it.",
        "mailbox": "Mailbox the texts arrive in",
        "mailbox_none": "No mailbox is saved yet. Save one first (kind “mailbox”), then come back here.",
        "ways": "How to forward your texts",
        "ways_tip": "Set up one of these on your phone. The mail must hold the text in its body, not as an attachment.",
        "save_first": "Save, then press Test: the app learns how your texts arrive.",
        "test": "Test",
        "test_tip": "Send one text to this number from any phone; the app looks for it in the mailbox for 10 minutes",
        "test_again": "Test again",
        "test_stop": "Stop",
        "copy": "Copy",
        "asks": "Texts to check",
        "ask_open": "Look at the text",
        "ask_yes": "Yes, it is from them",
        "ask_no": "No",
        "ask_which": "Which word is their name? The app then knows their next texts.",
        "ask_none": "None of these",
        "ask_close": "Close",
        "ask_subject": "Subject of the mail",
        "names": "Company names you confirmed",
        "name_forget": "Forget",
    },
    "ways": [
        {"label": "Google Voice", "how": "On voice.google.com open Settings → Messages and turn on “Forward messages "
                                         "to email”. Some sites do not accept a Google Voice number."},
        {"label": "iPhone", "how": "Shortcuts app → Automation → + → Message, “Message Contains” the word code → Send "
                                   "Email: put the message in the text of the mail, choose the mailbox's address, and "
                                   "choose “Run Immediately”. A site that writes PIN or password instead of code needs "
                                   "one more automation with that word."},
        {"label": "Android", "how": "Install an app that forwards SMS to e-mail, let it read and forward every text, "
                                    "and give it the mailbox's address."},
        {"label": "Your carrier", "how": "Some carriers forward texts to an e-mail address: look for it in your account "
                                         "with them, or ask their support."},
    ],
    "bad_number": "Enter the phone number with + and the country code, such as +1 555 123 4567",
    "need_way": "Choose who reads the texts: you, or a mailbox your phone forwards them to",
    "no_mailbox": "“{name}” is no mailbox saved here. Choose one, or read the texts yourself",
    "has_secret": "A phone number holds no password",
    "has_url": "A phone number has no site of its own; each sign-in step says which site's texts to use",
    "request_untested": "“{name}” is saved, but not ready: {why}.",
    "state": {
        "manual": "you read the texts yourself",
        "ready": "texts arrive through {host}, tested",
        "untested": "press Test once: the app does not know yet how the texts arrive",
        "testing": "waiting for the test text",
        "no_mailbox": "its mailbox “{mailbox}” is not saved any more: choose another one",
        "changed": "its mailbox “{mailbox}” now reads another account: press Test again",
        "bad": "the number cannot be used: save it again",
    },
    "test_text": "HyperC test code {code}",
    "test_waiting": "Send this text to {number} from any phone. The app looks for it in “{mailbox}” for {left} more.",
    "test_learned": "Arrived in {seconds} s through {host}. Codes texted to this number can be read now.",
    "test_manual": "You read this phone's texts yourself, so there is nothing to test",
    "test_stopped": "The test was stopped",
    "test_changed": "The entry was changed while the test ran. Press Test again",
    "test_nothing": "Nothing arrived in 10 minutes. Check that the phone forwards its texts to {address}, then test "
                    "again",
    "test_nothing_else": "Mail arrived in “{mailbox}”, but not the test text. Check that the phone forwards every "
                         "text, not only some, then test again",
    "test_unchecked": "The text arrived through {host}, but the mailbox's provider says the sender may be forged, so the "
                      "app does not trust it. Forward the texts in another way",
    "test_attachment": "The text arrived as an attachment. Change the forwarding so that the text stands in the mail "
                       "itself, then test again",
    "test_subject": "The text arrived in the mail's subject only. Change the forwarding so that the text stands in the "
                    "mail itself, then test again",
    "test_mailbox": "The mailbox “{mailbox}” could not be read: {why}",
    "ask_title": "Is this text from {site}?",
    "ask_body": "A text with a code arrived from {sender} at {at} while {site} was asked for one. It does not say which "
                "company it is from.",
    "ask_warn": "If this text is from another company, press No: someone may be trying to get into that account.",
    "ask_button": "Look at the text",
    "ask_gone": "This text is not there any more",
    "ask_unread": "The text cannot be read right now: {why}",
    "ask_yes_said": "The code of this text is used for {site}.",
    "ask_named_said": "The code of this text is used for {site}, and texts that say “{name}” are known as theirs.",
    "ask_no_said": "The text is not used.",
    "ask_bad_name": "Choose one of the names shown, or none",
    "sender_unknown": "an unknown number",
    "other_company": "A code from {company} arrived while the agent was signing in to or registering on {site}. It was "
                     "not used.",
    "two_codes": "The text from {site} holds more than one possible code, so none was used",
    "no_code": "The text from {site} holds no code the app could read",
    "purpose": "The text from {site} is about a reset, a payment or a transfer, so its code was not used",
    "sender_check": "A text arrived, but the mailbox's provider says the forwarding mail may be forged, so it was not "
                    "used",
    "waiting": "waiting for the code {site} texts to “{name}” (the app reads it — nothing to do: hcb asks again by "
               "itself)",
    "waiting_ask": "a text arrived that names no company: the member can check it on Passwords & Keys — still waiting",
    "busy": "another sign-in or registration is waiting for a text on this number, or on one whose texts arrive the same "
            "way: this one goes next",
    "bad_site": "The site is not known, so no text can be matched to it",
    "mailbox_failed": "The mailbox the texts arrive in could not be read: {why}",
    "no_text": "No text from {site} with a code arrived in time — press the site's “resend” once and run the same "
               "command once more, then hand this step over (`hcb browser handoff`)",
    "busy_robot": "Another sign-in or registration was using “{name}” all this time, so no text was looked for. Do not "
                  "ask the site to send the code again: run the same command once more, it goes on from here — still "
                  "busy: hand this step over (`hcb browser handoff`)",
    "asked_robot": "A text arrived that does not name the company it is from: the member checks it on Passwords & Keys — "
                   "hand this step over (`hcb browser handoff`)",
    "verify_asked": "A text arrived that does not say which company it is from: check it under “Texts to check” on this "
                    "page, then test again",
    "verify_none": "No text from {site} with a code arrived within {s} s. Check the phone's Test on this page",
    "verify_busy": "Another sign-in or registration was using this phone number for the whole {s} s. Test again in a few "
                   "minutes",
    "manual_robot": "The member reads the texts of “{name}” themself: hand this step over (`hcb browser handoff`)",
    "not_ready": "“{name}” cannot be used yet: {why} — the member fixes it on Passwords & Keys; hand this step over",
    "not_phone": "“{name}” is no phone number this business may use (`hcb vault list`) — `hcb vault request NAME "
                 "--kind phone --why …` asks the member for one",
    "text_flags": "--textcode NAME types the code the app reads from the forwarded text: no TEXT, no --vault and no "
                  "--mailcode with it",
    "no_from": "--from goes with --mailcode: a text code is always the page's own site's",
    "robot_get": "“{name}” is a phone number: the app reads its codes — `hcb browser type SEL --textcode {name}` "
                 "(skills/sign-in.md)",
    "robot_vault_flag": "“{name}” is a phone number — `--textcode {name}` types the code texted to it",
    "not_code_field": "refused: a texted code is typed only into the page's code field (an input for a one-time code), "
                      "and this field is {field} — pick the code field",
    "console_code": "browser {cmd}: typing the code texted to “{name}” (from {site})",
    "console_no_text": "text: no code from {site} reached “{name}” in time.",
    "console_busy": "text: another sign-in was using “{name}”, so the code from {site} was not looked for yet.",
    "review_readers": "The app still held a phone number for a sign-in that is over",
    "review_readers_fix": "let it go",
    "review_tests": "A phone test was still open past its 10 minutes",
    "review_tests_fix": "ended it",
    "review_old": "Notes about phone tests or texts were kept past their day",
    "review_old_fix": "deleted them",
    "review_entry": "The phone “{name}” cannot be used: {why}",
    "review_entry_fix": "reported: the member fixes it on Passwords & Keys",
}

COMMON_WORDS = frozenset("""
code codes verify verifies verified verifying verification account accounts login logins log logged logging signin signup
sign signed signing secure secured security your yours you app apps application applications support service services
message messages messaging sms mail email emails text texts shop store stores pay payment payments bank banking online
offline web website websites site sites page portal platform program system internet team help info information news alert
alerts notice notices notify notification notifications access accessed accessing auth authenticate authenticated
authentication authenticator authorize authorized authorise authorised authorization authorisation confirm confirmed
confirming confirmation pin pins otp otps mfa tan mtan password passwords passcode passcodes passkey credential
credentials username number numbers digit digits phone phones mobile cell telephone tel user users member members
membership customer customers client clients guest visitor business company market markets trade trading exchange cloud
digital global direct first second third best new old home world the and for from with without this that these those use
used user using enter entered entering type typed submit provide provided valid validate validated validation validity
invalid expire expired expires expiring expiration expiry minute minutes min mins hour hours second seconds sec secs day
days week weeks month months year years never ever always only share shared sharing anyone someone nobody somebody everyone
anybody person people employee employees staff agent agents representative please thanks thank dear sir madam dont not
reply replied respond stop end cancel canceled cancelled unsubscribe optout hello welcome one two three four five six ten
time times once step steps factor factors multi request requested requesting requests ignore disregard call calls called
calling caller contact contacts data rates may apply applied click tap press open opened opening close closed link links
linked linking here there now today tomorrow yesterday tonight soon later next prior previous before after during until
within still again free card cards credit debit money cash wallet balance deposit loan limit limits amount fee bill
billing invoice statement subscription trial offer offers promo promotion coupon discount voucher gift reward rewards
bonus points order orders delivery deliver package parcel shipment shipping courier driver ride trip ticket tickets
travel reservation booking appointment visit games game play music video photo social network media tech group center
centre hub plus pro max official temporary temp identity identification identify id ids device devices browser computer
laptop desktop tablet session sessions connect connected connecting connection activate activated activating activation
active deactivate transaction transactions purchase purchases checkout continue continued continuing complete completed
completing completion register registered registering registration enroll enrolled enrollment create created creating
start started starting begin finish finished final proceed process processing current currently recent recently unknown
unusual suspicious suspected fraud fraudulent scam risk protect protected protecting protection safe safety safely keep
private privacy confidential sensitive important attention warning caution urgent critical reminder remember note
reference ref unique special personal individual reset recover recovery restore backup unlock locked lock change changed
changes update updated updates upgrade remove removed delete deleted add added adding approve approved approval allow
allowed deny denied decline declined accept accepted attempt attempts attempted tried try retry error failed failure
success successful successfully correct incorrect wrong check checked checking review view visit details detail receive
received receiving send sends sent sending get got give given need needed needs want have has been was were will would
could should can cannot if else when where what which who why how all any every each other another more most less least
monday tuesday wednesday thursday friday saturday sunday january february march april june july august september october
november december morning afternoon evening night version install download downloaded
""".split())
_FILLER = frozenset("""
hi hey we our us it its is are was were be to in on at of or if do did don won can will has have had as by an my me all any
only just also then than when who what how why yes no ok am pm est utc gmt expires didn didnt isn wasn re fwd fw dont so
""".split())


def _at(label: str, tlds: str) -> tuple[str, ...]:
    return tuple(f"{label}.{t}" for t in tlds.split())


KNOWN_SENDERS = (
    ("WhatsApp", ("whatsapp",), ("whatsapp.com", "whatsapp.net", "wa.me")),
    ("Google", ("google", "youtube", "gmail"), ("google.com", "youtube.com", "gmail.com", "googlemail.com",
                                                *_at("google", "co.uk de fr it es ca com.au co.jp co.in com.br com.mx"))),
    ("Facebook", ("facebook", "messenger", "*meta"),
     ("facebook.com", "messenger.com", "meta.com", "fb.com", "instagram.com", "threads.net", "threads.com")),
    ("Instagram", ("instagram",), ("instagram.com",)),
    ("Telegram", ("telegram",), ("telegram.org", "telegram.me", "t.me")),
    ("Signal", ("*signal",), ("signal.org",)),
    ("Viber", ("viber",), ("viber.com",)),
    ("WeChat", ("wechat", "weixin"), ("wechat.com", "weixin.com", "qq.com")),
    ("LINE", ("*LINE",), ("line.me", "linecorp.com")),
    ("KakaoTalk", ("kakao", "kakaotalk"), ("kakao.com", "kakaocorp.com")),
    ("Apple", ("*apple", "icloud"), ("apple.com", "icloud.com")),
    ("Microsoft", ("microsoft", "outlook", "hotmail", "xbox", "skype"),
     ("microsoft.com", "live.com", "outlook.com", "hotmail.com", "microsoftonline.com", "office.com", "xbox.com",
      "skype.com", "azure.com", "msn.com", "bing.com")),
    ("Amazon", ("amazon", "aws"),
     _at("amazon", "com co.uk de fr it es ca com.au co.jp in com.mx com.br nl se pl sg ae sa com.tr ie eg co.za")),
    ("PayPal", ("paypal",), ("paypal.com", "paypal.me", "venmo.com")),
    ("Venmo", ("venmo",), ("venmo.com",)),
    ("Cash App", ("cashapp",), ("cash.app", "cash.me")),
    ("Zelle", ("zelle",), ("zellepay.com", "zelle.com")),
    ("Stripe", ("*stripe",), ("stripe.com",)),
    ("Square", ("*square", "squareup"), ("squareup.com", "square.com")),
    ("Klarna", ("klarna",), ("klarna.com",)),
    ("Wise", ("*wise", "transferwise"), ("wise.com", "transferwise.com")),
    ("Revolut", ("revolut",), ("revolut.com",)),
    ("Monzo", ("monzo",), ("monzo.com",)),
    ("Chime", ("*chime",), ("chime.com",)),
    ("Chase", ("*chase",), ("chase.com", "jpmorgan.com", "jpmorganchase.com")),
    ("Bank of America", ("bankofamerica", "bofa"), ("bankofamerica.com", "bofa.com")),
    ("Wells Fargo", ("wellsfargo",), ("wellsfargo.com", "wf.com")),
    ("Citibank", ("citibank", "*citi"), ("citi.com", "citibank.com", "citibankonline.com")),
    ("Capital One", ("capitalone",), _at("capitalone", "com ca co.uk")),
    ("American Express", ("americanexpress", "amex"), ("americanexpress.com", "amex.com")),
    ("Discover", ("*Discover",), ("discover.com", "discovercard.com")),
    ("Schwab", ("schwab",), ("schwab.com",)),
    ("Fidelity", ("*fidelity",), _at("fidelity", "com co.uk")),
    ("HSBC", ("hsbc",), _at("hsbc", "com co.uk com.hk com.sg com.au ca fr ae co.in com.mx")),
    ("Barclays", ("barclays", "barclaycard"),
     ("barclays.com", "barclays.co.uk", "barclaycard.co.uk", "barclaysus.com", "barclaycardus.com")),
    ("Santander", ("santander",), ("santanderbank.com", "bancosantander.es",
                                   *_at("santander", "com co.uk com.br com.mx pl pt cl"))),
    ("Coinbase", ("coinbase",), ("coinbase.com",)),
    ("Binance", ("binance",), _at("binance", "com us")),
    ("Kraken", ("kraken",), ("kraken.com",)),
    ("OKX", ("okx", "okcoin"), ("okx.com", "okcoin.com")),
    ("Bybit", ("bybit",), _at("bybit", "com eu nl")),
    ("KuCoin", ("kucoin",), ("kucoin.com",)),
    ("Crypto.com", ("cryptocom",), ("crypto.com",)),
    ("Gate.io", ("gateio", "^Gate"), ("gate.io", "gate.com")),
    ("MEXC", ("mexc",), ("mexc.com",)),
    ("Bitstamp", ("bitstamp",), ("bitstamp.net",)),
    ("Robinhood", ("robinhood",), ("robinhood.com",)),
    ("Payoneer", ("payoneer",), ("payoneer.com",)),
    ("Skrill", ("skrill",), ("skrill.com",)),
    ("Western Union", ("westernunion",), ("westernunion.com",)),
    ("Current", ("^Current",), ("current.com",)),
    ("Uber", ("uber", "ubereats"), ("uber.com", "ubereats.com")),
    ("Lyft", ("lyft",), ("lyft.com",)),
    ("DoorDash", ("doordash",), ("doordash.com",)),
    ("Airbnb", ("airbnb",),
     _at("airbnb", "com co.uk de fr it es ca com.au at ch nl be ie pl se dk no pt gr jp mx com.br co.in co.nz")),
    ("Booking.com", ("bookingcom",), ("booking.com",)),
    ("eBay", ("ebay",), _at("ebay", "com co.uk de fr it es ca com.au at ch nl be ie pl com.hk com.sg com.my ph in")),
    ("Etsy", ("etsy",), ("etsy.com",)),
    ("Walmart", ("walmart",), _at("walmart", "com ca com.mx")),
    ("Target", ("*Target",), ("target.com",)),
    ("Shopify", ("shopify",), ("shopify.com",)),
    ("AliExpress", ("aliexpress", "alibaba", "alipay", "taobao"),
     ("aliexpress.com", "aliexpress.us", "alibaba.com", "alipay.com", "taobao.com", "tmall.com", "1688.com")),
    ("TikTok", ("tiktok",), ("tiktok.com",)),
    ("Snapchat", ("snapchat",), ("snapchat.com", "snap.com")),
    ("Twitter", ("twitter", "^X"), ("x.com", "twitter.com")),
    ("LinkedIn", ("linkedin",), ("linkedin.com",)),
    ("Discord", ("discord",), ("discord.com", "discord.gg", "discordapp.com")),
    ("Reddit", ("reddit",), ("reddit.com",)),
    ("Tinder", ("tinder",), ("tinder.com",)),
    ("Netflix", ("netflix",), ("netflix.com",)),
    ("Spotify", ("spotify",), ("spotify.com",)),
    ("Steam", ("*steam",), ("steampowered.com", "steamcommunity.com")),
    ("Twitch", ("twitch",), ("twitch.tv",)),
    ("GitHub", ("github",), ("github.com",)),
    ("Yahoo", ("yahoo",), _at("yahoo", "com co.uk co.jp de fr it es ca com.br co.in")),
    ("Dropbox", ("dropbox",), ("dropbox.com",)),
    ("OpenAI", ("openai", "chatgpt"), ("openai.com", "chatgpt.com")),
    ("T-Mobile", ("tmobile",), ("t-mobile.com",)),
    ("Verizon", ("verizon",), ("verizon.com", "verizonwireless.com")),
    ("ID.me", ("idme",), ("id.me",)),
    ("Login.gov", ("logingov",), ("login.gov",)),
)
HOST_FORWARDERS = ("txt.voice.google.com",)
GATEWAYS = frozenset(("vtext.com", "vzwpix.com", "txt.att.net", "mms.att.net", "tmomail.net", "msg.fi.google.com",
                      "email.uscc.net", "mms.uscc.net", "mms.cricketwireless.net"))
_FURNITURE = {"txt.voice.google.com": {
    "drop": re.compile(r"(?i)\W*(?:https?://(?:voice|support|productforums)\.google\.com\S*\W*)+"),
    "cut": re.compile(r"(?i)(?:To respond to this text message\b|(?:YOUR ACCOUNT|HELP CENTER|HELP FORUM)\s*(?:<|$|HELP )|"
                      r"This email was sent to you because you indicated\b|Google LLC\s*$).*")}}

ON_CHANGE: list[Callable[[str, str], None]] = []

db.register_schema("""
CREATE TABLE IF NOT EXISTS phone_readers(number TEXT PRIMARY KEY, owner TEXT NOT NULL, at REAL NOT NULL,
  until REAL NOT NULL, lane TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS phone_tests(name TEXT PRIMARY KEY, code TEXT NOT NULL, mark TEXT NOT NULL DEFAULT '',
  started REAL NOT NULL, until REAL NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', said TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '', ended_at REAL);
CREATE TABLE IF NOT EXISTS phone_asks(id TEXT PRIMARY KEY, key TEXT NOT NULL, entry TEXT NOT NULL, site TEXT NOT NULL,
  sender TEXT NOT NULL DEFAULT '', at REAL NOT NULL, names TEXT NOT NULL DEFAULT '[]', until REAL NOT NULL,
  answer TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '', answered_at REAL, UNIQUE(key, site));
CREATE TABLE IF NOT EXISTS phone_names(site TEXT NOT NULL, name TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY(site, name));
""")


def words(key: str, **kw: Any) -> str:
    w = WORDS.get(key, "")
    return w.format_map(mailbox._Blank(kw)) if isinstance(w, str) else ""


def plain(text: Any, limit: int = 120) -> str:
    """A stranger's words as one line the member may read: no control characters, no links, cut to `limit`."""
    s = "".join(c if c.isprintable() else " " for c in str(text or ""))
    s = re.sub(r"(?i)\b(?:https?://|www\.)\S+", " ", s)
    s = " ".join(s.split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"



def normalize_number(v: Any) -> str:
    s = re.sub(r"[\s().\-/ ]+", "", str(v or ""))
    if s.startswith("00"):
        s = "+" + s[2:]
    if not re.fullmatch(r"\+[1-9]\d{6,14}", s):
        raise ValueError(WORDS["bad_number"])
    return s


def masked(number: Any) -> str:
    s = str(number or "")
    return f"{s[:2]} {DOT * 3} {s[-4:]}" if len(s) > 7 else DOT * 3


def mailbox_row(name: Any) -> dict | None:
    """The saved mailbox NAME (by its own name: the member picked it from the list), or None."""
    n = str(name or "").strip()
    row = db.q1("SELECT * FROM vault WHERE name=? AND kind='mailbox'", (n,)) if n and not n.startswith("__") else None
    return row


def _spec(row: dict | None) -> dict:
    from . import vault
    return vault.spec_of(row)


def _box_mark(box: dict) -> str:
    """The mailbox ACCOUNT the Test read, as a hash: another account under the same entry name needs a new Test."""
    return hashlib.sha256(mailbox.box_id(_spec(box), box.get("username")).encode("utf-8", "replace")).hexdigest()[:16]


def clean(number: Any, spec: Any, held: dict | None = None) -> tuple[str, dict]:
    n = normalize_number(number)
    old = _spec(held) if held and held.get("kind") == "phone" else {}
    sp = spec if isinstance(spec, dict) else old
    if sp.get("manual") is True:
        return n, {"manual": True}
    name = str(sp.get("mailbox") or "").strip()
    if not name:
        raise ValueError(WORDS["need_way"])
    row = mailbox_row(name)
    if not row:
        raise ValueError(words("no_mailbox", name=name))
    out: dict[str, Any] = {"manual": False, "mailbox": row["name"]}
    if old.get("mailbox") == row["name"] and (held or {}).get("username") == n:
        out.update({k: old[k] for k in LEARNED if k in old})
    return n, out


def learned(sp: dict) -> bool:
    """Whether a spec holds everything a Test learns."""
    fw = sp.get("forwarder")
    return isinstance(fw, dict) and fw.get("match") in ("address", "host") and bool(fw.get("value")) and \
        bool(sp.get("to")) and bool(sp.get("tested_at"))


def _host_of(sp: dict) -> str:
    fw = sp.get("forwarder") if isinstance(sp.get("forwarder"), dict) else {}
    return mailbox._domain(fw.get("value")) if fw.get("match") == "address" else str(fw.get("value") or "")


def _row(entry: Any) -> dict | None:
    """The phone entry a caller means — its row, a page's copy of it, or its name — as it is saved now (a Test may have changed it since the caller read it)."""
    name = entry.get("name") if isinstance(entry, dict) else entry
    return db.q1("SELECT * FROM vault WHERE name=? AND kind='phone'", (str(name or ""),))


def state(entry: Any) -> dict:
    """{state, ok, how, words}: state = manual | ready | untested | testing | no_mailbox | changed | bad."""
    row = _row(entry)
    sp = _spec(row)
    out = lambda s, how="forwarded", **kw: {"state": s, "ok": s in ("manual", "ready"), "how": how,
                                            "words": WORDS["state"][s].format_map(mailbox._Blank(kw))}
    try:
        normalize_number((row or {}).get("username"))
    except ValueError:
        return out("bad")
    if sp.get("manual") is True:
        return out("manual", "manual")
    box = mailbox_row(sp.get("mailbox"))
    if not box:
        return out("no_mailbox", mailbox=sp.get("mailbox") or "")
    t = db.q1("SELECT state, until FROM phone_tests WHERE name=?", (row["name"],))
    if t and t["state"] == "waiting" and t["until"] > time.time():
        return out("testing")
    if not learned(sp):
        return out("untested")
    if sp.get("box") != _box_mark(box):
        return out("changed", mailbox=box["name"])
    return out("ready", host=_host_of(sp))



def _number_key(number: Any) -> str:
    """phone_readers' key: a hash (no number is kept outside the Vault)."""
    try:
        n = normalize_number(number)
    except ValueError:
        n = str(number or "")
    return hashlib.sha256(f"phone\n{n}".encode("utf-8", "replace")).hexdigest()


def claim_reader(number: Any, owner: str, *, ttl: float = READER_TTL_S, now: float | None = None,
                 lane: str = "") -> bool:
    now = time.time() if now is None else now
    key = _number_key(number)
    if not owner:
        return False
    with db._write_lock:
        held = db.q1("SELECT * FROM phone_readers WHERE number=?", (key,))
        if held and held["owner"] != owner and held["until"] > now:
            return False
        if lane and db.q1("SELECT 1 FROM phone_readers WHERE lane=? AND number!=? AND owner!=? AND until>?",
                          (lane, key, owner, now)):
            return False
        mine = held if held and held["owner"] == owner else {}
        db.x("INSERT OR REPLACE INTO phone_readers(number, owner, at, until, lane) VALUES (?, ?, ?, ?, ?)",
             (key, owner, mine.get("at") or now, max(now + ttl, float(mine.get("until") or 0)),
              lane or mine.get("lane") or ""))
    return True


def release_reader(number: Any, owner: str) -> None:
    db.x("DELETE FROM phone_readers WHERE number=? AND owner=?", (_number_key(number), owner or ""))


def readers() -> list[dict]:
    return db.q("SELECT owner, at, until FROM phone_readers ORDER BY at")



class BoxError(Exception):
    """The mailbox could not be read: `code` is one of mailbox.ERRORS."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _Imap:
    """The mails of an IMAP mailbox: headers of the newest (list), then one body (body)."""

    def __init__(self, box: dict):
        from . import vault
        try:
            self.sp = mailbox.normalize(_spec(box))
        except ValueError:
            raise BoxError("unreachable") from None
        self.conn, err = mailbox._connect(self.sp, box.get("username") or "", vault.secret(box["name"]))
        if self.conn is None:
            raise BoxError(err)

    def list(self, since: float, frm: str = "", text: str = "") -> list[dict]:
        """The newest SCAN_MAX mails since `since` (from `frm`), and any older one the server finds `text` in (`hit`)."""
        crit = ["SINCE", mailbox._since_date(since)] + (["FROM", mailbox._quote(frm)] if frm else [])
        hits: list[int] = []
        try:
            typ, data = self.conn.uid("SEARCH", None, *crit)
            uids = (mailbox._uids(data) if typ == "OK" else [])[-SCAN_MAX:]
            if text:
                try:
                    typ, data = self.conn.uid("SEARCH", None, *crit, "TEXT", mailbox._quote(text))
                    hits = (mailbox._uids(data) if typ == "OK" else [])[-SCAN_MAX:]
                except imaplib.IMAP4.abort:
                    raise
                except imaplib.IMAP4.error:
                    pass
                uids = sorted({*uids, *hits})
            if not uids:
                return []
            typ, data = self.conn.uid("FETCH", ",".join(str(u) for u in uids),
                                      f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({mailbox._HEADER_FIELDS})])")
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as e:
            raise BoxError(mailbox._conn_error(e)) from None
        out = []
        for meta, lit in mailbox._records(data if typ == "OK" else []):
            uid, at = mailbox._meta_uid(meta), mailbox._meta_time(meta)
            if uid is None or at is None or at < since or mailbox._meta_size(meta) > mailbox.BODY_MAX:
                continue
            msg = mailbox._headers(lit)
            name, addr = email.utils.parseaddr(mailbox._hget(msg, "From"))
            dom = mailbox._domain(addr)
            to = [a.strip().lower() for _n, a in email.utils.getaddresses(
                mailbox._hall(msg, "To") + mailbox._hall(msg, "Delivered-To") + mailbox._hall(msg, "X-Original-To"))]
            out.append({"ref": uid, "at": at, "name": name, "addr": addr.strip().lower(), "dom": dom,
                        "id": mailbox._hget(msg, "Message-ID") or f"<uid-{uid}@{self.sp['host']}/{self.sp['folder']}>",
                        "subject": mailbox._hget(msg, "Subject"), "to": [a for a in to if a], "hit": uid in hits,
                        "ok": mailbox.verdict(mailbox._auth_results(msg), self.sp, browser.site(dom), dom) if dom
                        else None})
        return sorted(out, key=lambda m: -m["ref"])

    def body(self, item: dict) -> Message | None:
        try:
            typ, data = self.conn.uid("FETCH", str(item["ref"]), "(BODY.PEEK[])")
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as e:
            raise BoxError(mailbox._conn_error(e)) from None
        recs = mailbox._records(data if typ == "OK" else [])
        return email.message_from_bytes(recs[0][1], policy=email.policy.default) if recs else None

    def close(self) -> None:
        mailbox._logout(self.conn)


class _Gmail:
    """The same through the hub's Gmail connector: no headers, so its sender check is never known (`ok` False)."""

    def __init__(self, box: dict):
        from .bot import google
        self.g = google
        if not google.can_read():
            raise BoxError("gmail_off")

    def list(self, since: float, frm: str = "", text: str = "") -> list[dict]:
        r = self.g.search(" ".join(x for x in (f"from:{frm}" if frm else "", text, f"after:{int(since)}") if x), 10)
        if r.get("error"):
            raise BoxError(mailbox.GMAIL_ERRORS.get(str(r["error"]), "unreachable"))
        out = []
        for m in r.get("messages") or []:
            at = mailbox._mail_time(m.get("date"))
            if at is None or at < since:
                continue
            name, addr = email.utils.parseaddr(str(m.get("from") or ""))
            out.append({"ref": str(m.get("id") or ""), "at": at, "name": name, "addr": addr.strip().lower(),
                        "dom": mailbox._domain(addr), "id": f"gmail:{m.get('id')}",
                        "subject": str(m.get("subject") or ""), "hit": bool(text),
                        "to": [a.strip().lower() for _n, a in email.utils.getaddresses([str(m.get("to") or "")]) if a],
                        "ok": False})
        return sorted(out, key=lambda m: -m["at"])

    def body(self, item: dict) -> Message | None:
        got = self.g.read(item["ref"])
        if got.get("error"):
            raise BoxError(mailbox.GMAIL_ERRORS.get(str(got["error"]), "unreachable"))
        msg = mailbox._gmail_message(got.get("message") or {})
        for n in (got.get("message") or {}).get("attachments") or []:
            msg.add_attachment(b"", maintype="application", subtype="octet-stream", filename=str(n))
        return msg

    def close(self) -> None:
        pass


def _open_box(box: dict) -> Any:
    return _Gmail(box) if _spec(box).get("source") == "hyperc_gmail" else _Imap(box)


def _why(code: str, box: dict) -> str:
    """mailbox.WORDS for a mailbox that could not be read."""
    sp = _spec(box)
    return mailbox.words(code, server=mailbox.server_label(sp), folder=sp.get("folder") or "INBOX")


def _parts(msg: Message) -> tuple[dict[str, str], list[str]]:
    body = {"plain": "", "html": ""}
    att: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        attached = (part.get_content_disposition() or "") == "attachment"
        if not ctype.startswith("text/"):
            if attached or part.get_filename():
                att.append("")
            continue
        try:
            text = part.get_content()
        except Exception:
            raw = part.get_payload(decode=True) or b""
            text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        text = str(text or "")[:mailbox.BODY_MAX]
        if attached or ctype not in ("text/plain", "text/html"):
            att.append(text)
        elif ctype == "text/plain":
            body["plain"] += text + "\n"
        else:
            h = mailbox._HtmlText()
            try:
                h.feed(text)
                h.close()
            except Exception:
                pass
            body["html"] += h.text() + "\n"
    return body, att



_NUM = (r"(?:\+?(?:\d{1,3}[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]\d{4}|\+\d{1,3}(?:[\s.\-]?\(?\d{2,5}\)?){2,4}|"
        r"\+?\d{3,15})(?!\d)")
_NUM_RE = re.compile(r"(?<!\d)" + _NUM)
_NUMBERISH = re.compile(r"[+(]?\d(?:[\d\s().:/,+\-]*\d)?")
_WHEN_RE = re.compile(r"(?i)\b(?:[ap]\\?\.?m\b|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b|jan(?:uary)?\b|"
                      r"feb(?:ruary)?\b|mar(?:ch)?\b|apr(?:il)?\b|may\b|june?\b|july?\b|aug(?:ust)?\b|sep(?:t|tember)?\b|"
                      r"oct(?:ober)?\b|nov(?:ember)?\b|dec(?:ember)?\b)")
_FROM_LINE_RE = re.compile(r"(?i)^\s*((?:[\w .\-]{0,40}?\s)?(?:from|sender|von|de|da|van|por))\s*:?\s+(\S.*)$")
_LABEL_LINE_RE = re.compile(r"^\s*([^\W\d_][\w .\-]{0,24}?)\s*:\s*(\S.*)$")


def _pattern(line: str) -> str:
    """A wrapping line as a regular expression: its numbers, dates and times may be others the next time."""
    def run(r: str) -> str:
        parts: list[str] = []
        for p in r.split():
            when = bool(re.search(r"[/:]|\d[.\-]\d{1,2}[.\-]\d", p))
            if when or not parts or parts[-1] == "":
                parts += ["" if when else p]
            else:
                parts[-1] += " " + p
        return r"\s*".join(r"\d[\d/.:,\-]*" if not p else _NUM if len(re.sub(r"\D", "", p)) >= 3 else r"\d+(?:\.\d+)*"
                           for p in parts)
    out, i = [], 0
    s = " ".join(line.split())
    for m in _NUMBERISH.finditer(s):
        out += [_WHEN_RE.sub("[a-z.]+", re.escape(s[i:m.start()])), run(m.group(0))]
        i = m.end()
    out.append(_WHEN_RE.sub("[a-z.]+", re.escape(s[i:])))
    return "".join(out).replace(r"\ ", r"\s*")


def _open_pattern(part: str) -> str:
    s = " ".join(part.split())
    m = re.search(r"(?i)\b(?:from|sender|von|de|da|van|por)\b\s*:?\s+(.+?)(?=\s*(?:[:|(\[<>\])]|[\-–—]\s|"
                  r"(?:message|text|sms|msg|body|content|to|at|on|date|time|received)\b\s*:)|$)", s)
    if not m:
        return _pattern(s)
    rest = s[m.end(1):]
    return _pattern(s[:m.start(1)]) + (r"\s*(?P<who>.{1,60}?)\s*" + _pattern(rest) if rest.strip() else
                                       rf"\s*(?P<who>{_NUM}|{re.escape(m.group(1))})")


def _labelled(line: str) -> tuple[str, str]:
    m = _FROM_LINE_RE.match(line) or _LABEL_LINE_RE.match(line)
    return (" ".join(m.group(1).split()).lower(), m.group(2).strip()) if m else ("", "")


def _cut(lines: list[str], wrap: list[str]) -> tuple[list[str], list[str]]:
    for k in range(len(wrap) - 1, -1, -1):
        lab = _labelled(wrap[k])[0]
        at = [i for i in range(min(len(lines), len(wrap) + 1)) if
              re.fullmatch(_pattern(wrap[k]), " ".join(lines[i].split()), re.I) or
              (lab and _labelled(lines[i])[0] == lab)]
        if at:
            i = min(at, key=lambda i: (abs(i - k), i)) + 1
            return lines[:i], lines[i:]
    return [], lines


def _template_lines(template: Any) -> list[str]:
    t = template if isinstance(template, dict) else {}
    return [x.strip() for x in f"{t.get('before') or ''}\n{t.get('after') or ''}".splitlines() if x.strip()]


def _take_off(text: str, template: Any) -> tuple[str, list[str]]:
    """(the text without what the forwarder puts around every text, the lines taken off it) — by what the Test learned: the mail before and after its text."""
    t = template if isinstance(template, dict) else {}
    before, after = str(t.get("before") or ""), str(t.get("after") or "")
    lines = [x.strip() for x in str(text or "").splitlines()]
    lines = [x for x in lines if x]
    pre, post = before.splitlines(), after.splitlines()
    lead = pre.pop().strip() if pre and not before.endswith(("\n", "\r")) else ""
    tail = post.pop(0).strip() if post and not after.startswith(("\n", "\r")) else ""
    head, lines = _cut(lines, [x.strip() for x in pre if x.strip()])
    foot, lines = _cut(lines[::-1], [x.strip() for x in reversed(post) if x.strip()])
    lines, off = lines[::-1], head + foot[::-1]
    worded = [x.strip() for x in (*pre, *post) if len(re.sub(r"[\W\d_]", "", x)) >= 8]
    lines = [x for x in lines if not any(re.fullmatch(_pattern(p), " ".join(x.split()), re.I) for p in worded)]
    if lead and lines:
        one = " ".join(lines[0].split())
        a, sign = re.fullmatch(r"([\[(<{*\"'\s]*).*?([^\w\s]*)", lead).groups()
        m = (sign and re.match(rf"\s*{re.escape(a.strip())}\s*(?P<who>{_NUM})\s*{re.escape(sign)}\s*", one)) or \
            re.match(r"\s*" + _open_pattern(lead) + r"\s*", one, re.I)
        if m:
            lines[0] = one[m.end():]
            off += [f"From: {m.groupdict()['who']}"] if m.groupdict().get("who") else []
    if tail and lines:
        one = " ".join(lines[-1].split())
        m = re.search(r"\s*" + _open_pattern(tail) + r"\s*$", one, re.I)
        if m:
            lines[-1] = one[:m.start()]
            off += [f"From: {m.groupdict()['who']}"] if m.groupdict().get("who") else []
    return "\n".join(x for x in lines if x), off


def unwrap(text: str, template: Any) -> str:
    """The text without what the forwarder puts around every text (_take_off)."""
    return _take_off(text, template)[0]


def _furniture(text: str, host: str) -> str:
    """A known forwarder's mail without its own lines (_FURNITURE): its footer may be another than the Test's."""
    f = _FURNITURE.get(host)
    if not f:
        return text
    out = []
    for line in str(text or "").splitlines():
        if f["cut"].match(line.strip()):
            break
        if not f["drop"].fullmatch(line.strip()):
            out.append(line)
    return "\n".join(out)


def _digits_re(d: str) -> str:
    return r"[\s().\-]*".join(d)


def without_numbers(text: str, own: Any, senders: Any = ()) -> str:
    """The text without the member's own number (as people write it: with or without the country) and the sender's."""
    own_d = re.sub(r"\D", "", str(own or ""))
    if len(own_d) >= 7:
        tail = own_d[-min(10, len(own_d) - 1):]
        text = re.sub(rf"(?<!\d)(?:\+?\d{{1,3}}[\s().\-]*)?0?{_digits_re(tail)}(?!\d)", " ", text)
    for s in senders:
        d = re.sub(r"\D", "", str(s or ""))
        if len(d) >= 4:
            text = re.sub(rf"(?<!\d)\+?{_digits_re(d)}(?!\d)", " ", text)
    return text


def _is_own(num: Any, own: Any) -> bool:
    """Whether a number a mail shows is the number OWN (both 7 digits or more), with or without its country."""
    a, b = re.sub(r"\D", "", str(num or "")), re.sub(r"\D", "", str(own or ""))
    return min(len(a), len(b)) >= 7 and (b.endswith(a) or a.endswith(b[-min(10, len(b) - 1):]))


def _who(said: str) -> str:
    said = " ".join(str(said or "").split())[:200]
    num = re.match(_NUM, said)
    return num.group(0) if num else \
        re.split(r"\s*(?:[:|(\[<]|\s[\-–—]\s|\s+(?:to|at|on)\s+\S|\d{3})", said, maxsplit=1)[0].strip()


def _subject_from(subject: str) -> str:
    m = re.search(r"(?i)\bfrom\b\s*:?\s+(\S.*)$", " ".join(str(subject or "")[:1000].split()))
    return _who(m.group(1)) if m else ""


def _senders(off: list[str], template: Any) -> list[str]:
    own, out = _template_lines(template), []
    for x in off:
        lab, val = _labelled(x)
        if lab:
            if re.search(r"\b(?:from|sender|von|de|da|van|por|number|phone|contact|name)$", lab) and not _TO_RE.match(lab):
                out.append(val)
        elif re.fullmatch(_NUM, x) or not any(re.fullmatch(_pattern(p), " ".join(x.split()), re.I) for p in own):
            out.append(x)
    return out


_TO_RE = re.compile(r"(?i)(?:to|recipient|receiver|receiving|received (?:on|by)|sim|an|para)\b")


def _to_numbers(lines: list[str]) -> list[str]:
    return [n for x in lines for lab, val in [_labelled(x)] if _TO_RE.match(lab) for n in _NUM_RE.findall(val)
            if len(re.sub(r"\D", "", n)) >= 7]


def _tells_number(sp: dict, number: Any) -> bool:
    return bool(sp.get("own")) or any(_is_own(n, number) for n in _to_numbers(_template_lines(sp.get("template"))))


def _to_another(item: dict, off: list[str], sp: dict, number: Any) -> bool:
    if sp.get("own"):
        m = re.match(r"\+?(\d{7,15})\b", item["addr"])
        return not (m and _is_own(m.group(1), number))
    now = _to_numbers(off)
    return bool(now) and _tells_number(sp, number) and not any(_is_own(n, number) for n in now)


def _sender_numbers(item: dict, senders: Any = ()) -> list[str]:
    out = re.findall(r"\d{4,}", item["addr"].rpartition("@")[0])
    for x in (item["name"], _subject_from(item["subject"]), *senders):
        out += _NUM_RE.findall(str(x))
    return [x for x in out if len(re.sub(r"\D", "", x)) >= 4]


def _sender_label(item: dict, senders: list[str], fw: dict, code: str = "") -> str:
    hosted = fw.get("match") == "host"
    name = item["name"] if hosted and not item["name"].lower().startswith("google voice") else ""
    local = re.findall(r"\d{4,}", item["addr"].rpartition("@")[0])[:2][-1:] if hosted else []
    for s in (_subject_from(item["subject"]), *senders, name, *local):
        s = plain(_who(s), 40)
        if code and code in re.sub(r"\D", "", s):
            s = re.split(r"\d", s, maxsplit=1)[0].strip()
        if re.search(r"[^\W\d_]|\d{3}", s):
            return s
    return WORDS["sender_unknown"]



_BOUND_RE = re.compile(r"^\s*@([A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?)\s+#([A-Za-z0-9\-]+)(?:\s+[%@]\S+)?\s*$", re.M)
_TOKEN_RE = re.compile(r"[^\W_]+")


def _bare(s: Any) -> str:
    return re.sub(r"[\W_]+", "", str(s or "")).lower()


def label_of(site: Any) -> str:
    """A site's own name: the first part of its registrable domain, as people write it (best-buy.com → bestbuy)."""
    lab = browser.site(str(site or "")).split(".")[0]
    if lab.startswith("xn--"):
        try:
            lab = lab.encode("ascii").decode("idna")
        except UnicodeError:
            pass
    return _bare(lab)


def countable(label: str) -> bool:
    """Whether a label in a text says whose text it is: 3 or more characters, a letter among them, no common word."""
    return len(label) >= 3 and any(c.isalpha() for c in label) and label not in COMMON_WORDS


_SMALL = frozenset(("of", "and", "the", "de", "del", "la", "le", "di", "da", "do", "der", "und", "et", "y", "e", "s"))


def _spots(text: str, name: str) -> list[tuple[int, int]]:
    want = _bare(name)
    out: list[tuple[int, int]] = []
    if not want:
        return out
    toks = list(_TOKEN_RE.finditer(text))
    for i, m in enumerate(toks):
        w = m.group(0)
        if w.lower() == want:
            out.append(m.span())
            continue
        if not want.startswith(w.lower()) or not (w[0].isupper() or w[0].isdigit()):
            continue
        run = w
        for a, b in zip(toks[i:i + 5], toks[i + 1:i + 6]):
            gap, nxt = text[a.end():b.start()], b.group(0)
            small = nxt.lower() in _SMALL
            if not re.fullmatch(r"[ .&'’\-]{1,2}", gap) or \
                    not (nxt[0].isupper() or nxt[0].isdigit() or small or "-" in gap or "." in gap):
                break
            run += nxt
            if run.lower() == want and (not small or nxt[0].isupper() or gap in ("'", "’")):
                out.append((m.start(), b.end()))
                break
    return out


def _line_start(text: str, s: int) -> bool:
    """Whether nothing but signs stands before text[s] on its line."""
    return not re.search(r"\w", text[text.rfind("\n", 0, s) + 1:s])


def _headed(text: str, s: int, e: int) -> bool:
    """Whether text[s:e] stands as a text's head: first on its line, a colon, a bracket or a dash after it."""
    return _line_start(text, s) and bool(re.match(r"\s*[:\]】)>|]|\s+[\-–—]\s", text[e:]))


def _signed(text: str, s: int, e: int) -> bool:
    return _headed(text, s, e) or \
        bool(re.search(r"\b(?:[Yy]our|[Tt]he)\s+$", text[:s]) and
             re.match(r"\s+(?:[^\W\d_]+[\s\-]+){0,3}?(?:code|pin|otp|passcode|password)\b", text[e:], re.I)) or \
        bool(re.search(r"(?:\s[\-–—]|\n)\s*$", text[:s]) and not text[e:].strip(" .\t\r\n"))


def _says(text: str, name: str, how: str = "") -> bool:
    """Whether NAME stands in the text as a name (_spots)."""
    for s, e in _spots(text, name):
        w = text[s:e]
        if not how or (w.isupper() if name.isupper() else any(c.isupper() for c in w)):
            if how != "^" or _signed(text, s, e):
                return True
    return False


def _says_own(text: str, label: str) -> bool:
    return any(any(c.isupper() or c.isdigit() for c in text[s:e]) or _headed(text, s, e) for s, e in _spots(text, label))


def _address(text: str, site_: str) -> bool:
    if "." not in site_ or site_ not in text.lower():
        return False
    for m in re.finditer(rf"(?i)(?<![\w@.\-])(?:[\w\-]+\.)*{re.escape(site_)}(?![\w\-]|\.\w)", text):
        end = m.group(0).rpartition(".")[2]
        if countable(label_of(site_)) or _headed(text, *m.span()) or \
                (end.lower() not in _FILLER and (end.islower() or m.group(0).isupper())):
            return True
    return False


def other_sites(site_: str) -> set[str]:
    """The sites of the member's other saved entries (every business's: the phone and the mailbox are the member's)."""
    out = set()
    for r in db.q("SELECT name, url FROM vault WHERE url!=''"):
        if r["name"].startswith("__"):
            continue
        s = browser.site(browser.host_of(r["url"]))
        if s and s != site_:
            out.add(s)
    return out


def known_company(name: str, site_: str = "") -> bool:
    """Whether NAME — a company's name, or a site — is a company of KNOWN_SENDERS that is not SITE_'s own: by its name on whatever address (okx.xyz), or by one of its sites (microsoftonline.com)."""
    s = browser.site(str(name)) if "." in str(name) else ""
    want, mine = {_bare(name), label_of(s) if s else ""} - {""}, browser.site(str(site_ or ""))
    return any((s in sites or want & {_bare(a) for a in aliases}) and mine not in sites
               for _n, aliases, sites in KNOWN_SENDERS)


def who_named(text: Any, site_: str, names: Any = (), *, skip: Any = ()) -> tuple[str, str]:
    t = str(text or "")
    site_ = browser.site(browser.host_of(site_) or str(site_ or ""))
    hosts = [m.group(1).lower() for m in _BOUND_RE.finditer(t)]
    if hosts:
        off = next((h for h in hosts if not browser.same_site(h, site_)), "")
        return ("other", off) if off else ("site", hosts[-1])
    out, flat = {_bare(s) for s in skip}, _bare(t)
    mine, own = False, set()
    for name, aliases, sites in KNOWN_SENDERS:
        al = {_bare(a) for a in aliases}
        if site_ in sites:
            own |= al | set(sites)
        if out & al:
            continue
        if any(_bare(a) in flat and _says(t, a.lstrip("*^"), a[0] if a[0] in "*^" else "") for a in aliases) or \
                any(_address(t, s) for s in sites):
            if site_ not in sites:
                return "other", name
            mine = True
    for s in sorted(other_sites(site_) - own):
        lab = label_of(s)
        if lab not in out and ((countable(lab) and lab not in own and _says(t, lab)) or _address(t, s)):
            return "other", s
    lab = label_of(site_)
    if mine or _address(t, site_) or (countable(lab) and _says_own(t, lab)):
        return "site", lab
    for n in names or ():
        if len(_bare(n)) >= 2 and _bare(n) not in COMMON_WORDS and _says(t, n):
            return "site", str(n)
    return "", ""


def name_choices(text: str, site_: str = "") -> list[str]:
    out: list[str] = []
    toks = list(_TOKEN_RE.finditer(text))

    def good(w: str) -> bool:
        return len(w) >= 2 and w[0].isupper() and not any(c.isdigit() for c in w) and w.lower() not in COMMON_WORDS and \
            w.lower() not in _FILLER
    lab = label_of(site_) if site_ else ""
    if countable(lab) and not any(c.isdigit() for c in lab):
        out += [text[s:e] for s, e in _spots(text, lab)]
    for a, b in zip(toks, toks[1:]):
        if good(a.group(0)) and good(b.group(0)) and re.fullmatch(r"[ &\-]", text[a.end():b.start()]):
            out.append(text[a.start():b.end()])
    out += [m.group(0) for m in toks if good(m.group(0)) and len(m.group(0)) >= 3]
    return [n for n in dict.fromkeys(out) if not known_company(n)][:NAMES_MAX]


def names_for(site: Any) -> list[str]:
    """The names the member picked for this site's texts."""
    return [r["name"] for r in db.q("SELECT name FROM phone_names WHERE site=? ORDER BY at", (browser.site(str(site or "")),))]


def remember_name(site: Any, name: Any) -> None:
    """What stays of the member's yes: the site with the name they picked from the text — never the sender's number."""
    s, n = browser.site(str(site or "")), plain(name, 60)
    if s and len(_bare(n)) >= 2:
        db.x("INSERT OR IGNORE INTO phone_names(site, name, at) VALUES (?, ?, ?)", (s, n, time.time()))


def forget_name(site: Any, name: Any) -> None:
    db.x("DELETE FROM phone_names WHERE site=? AND name=?", (browser.site(str(site or "")), str(name or "")))



_CODES_RE = re.compile(r"(?i)(?<!\w)codes(?!\w)")


def read_code(text: str, *, signup: bool = False) -> dict:
    bound = {m.group(2): m.span(2) for m in _BOUND_RE.finditer(text) if re.fullmatch(r"\d{4,8}", m.group(2))}
    if bound:
        found = {v: [at] for v, at in bound.items()}
    else:
        kws = [(m.start(), m.end()) for r in (mailbox.CODE_WORD_RE, _CODES_RE) for m in r.finditer(text)]
        found = {}
        for s, e, v in mailbox._candidates(text):
            if v.isdigit() and 4 <= len(v) <= 8 and any(0 <= s - ke <= NEAR or 0 <= ks - e <= NEAR for ks, ke in kws):
                found.setdefault(v, []).append((s, e))
    if not found:
        return {"error": "no_code"}
    if len(found) > 1:
        return {"error": "two_codes"}
    v, spots = next(iter(found.items()))
    if any(mailbox._near_purpose(text, s, e, mode="signup" if signup else "signin") for s, e in spots) or \
            signup and mailbox.SIGNUP_OWN_RE.search(text) and not mailbox.SIGNUP_SAYS_RE.search(text):
        return {"error": "purpose"}
    return {"code": v}



_TEST_TEXT_RE = re.compile(r"(?i)\bHyperC\s+test\s+(?:code\s+)?\d{8}\b")


def _from_forwarder(item: dict, fw: dict) -> bool:
    want = str(fw.get("value") or "").lower()
    return bool(want) and (item["addr"] == want if fw.get("match") == "address" else item["dom"] == want)


def _text_of(item: dict, msg: Message, sp: dict, number: str) -> tuple[str, list[str], list[str]]:
    """(the text itself: the learned part of the mail, unwrapped, both numbers taken away; who its wrapping says it came from; the wrapping's lines)."""
    body, _att = _parts(msg)
    raw = body.get(str(sp.get("part") or "plain")) or body["plain"].strip() and body["plain"] or body["html"]
    text, off = _take_off(_furniture(raw[:MAIL_CHARS_MAX], item["dom"]), sp.get("template"))
    who = _senders(off, sp.get("template"))
    return without_numbers(text, number, _sender_numbers(item, who)).strip(), who, off


def _forwarder_names(sp: dict) -> list[str]:
    """What the forwarder itself is called: its host's name in a From line or a subject says nothing about the text."""
    return [p for p in _host_of(sp).split(".")[:-1] if p]


def fetch_text(entry: Any, site: str, *, since: float, names: Any = (), used_ok: bool = False, business_id: str = "",
               owner: str = "", signup: bool = False) -> dict:
    row = _row(entry)
    st = state(row)
    if st["state"] != "ready":
        return {"refused": st["words"], "why": st["state"], "go_on": False}
    sp, number = _spec(row), row["username"]
    site_ = browser.site(mailbox._hostname(browser.host_of(site) or site))
    if not site_:
        return {"refused": WORDS["bad_site"], "why": "bad_site", "go_on": False}
    box = mailbox_row(sp["mailbox"])
    box_id = mailbox.box_id(_spec(box), box.get("username"))
    fw, to = sp["forwarder"], str(sp["to"]).lower()
    lane = "" if _tells_number(sp, number) else \
        hashlib.sha256(f"lane\n{box_id}\n{fw['value']}".encode("utf-8", "replace")).hexdigest()[:32]
    if owner and not claim_reader(number, owner, ttl=LOOK_TTL_S, lane=lane):
        return {"wait": WORDS["busy"], "busy": True}
    picked = list(dict.fromkeys([*(str(n) for n in names or ()), *names_for(site_)]))
    refused: list[tuple[str, dict]] = []
    ask: dict | None = None
    try:
        src = _open_box(box)
    except BoxError as e:
        return _box_refused(e, box)
    try:
        reads = 0
        for item in src.list(float(since) - CLOCK_SLACK_S, frm=str(fw["value"])):
            if reads >= TEXTS_MAX:
                break
            if not _from_forwarder(item, fw) or to not in item["to"]:
                continue
            if item["ok"] is None or (sp.get("checked") and item["ok"] is not True):
                refused.append(("sender_check", {}))
                continue
            if not used_ok and mailbox.used(box_id, item["id"]):
                continue
            reads += 1
            msg = src.body(item)
            if msg is None:
                continue
            text, senders, off = _text_of(item, msg, sp, number)
            if _to_another(item, off, sp, number) or _TEST_TEXT_RE.search(text):
                continue
            who, label = who_named(text, site_, picked)
            if not who:
                beside = [item["subject"], *senders] + ([item["name"]] if item["name"] != sp.get("app") else [])
                other = who_named("\n".join(beside), site_, picked, skip=_forwarder_names(sp))
                who, label = other if other[0] == "other" else ("", "")
            got = read_code(text, signup=signup)
            if who == "other":
                if got.get("code") or got.get("error") != "no_code":
                    refused.append(("other_company", {"company": label}))
                continue
            if not who:
                if not got.get("code"):
                    continue
                a = _ask(row, site_, box_id, item, text, _sender_label(item, senders, fw, got["code"]))
                if a["answer"] == "yes":
                    return _found(got["code"], item, box_id, business_id)
                if not a["answer"]:
                    ask = ask or a
                continue
            if got.get("code"):
                return _found(got["code"], item, box_id, business_id)
            refused.append((got["error"], {}))
    except BoxError as e:
        return _box_refused(e, box)
    finally:
        src.close()
    if ask:
        return {"ask": _ask_data(ask)}
    if refused:
        why, kw = refused[0]
        return {"refused": words(why, site=site_, **kw), "why": why, "go_on": True}
    return {"wait": words("waiting", site=site_, name=row["name"])}


def _found(code: str, item: dict, box_id: str, business_id: str) -> dict:
    """The answer with a code, masked everywhere from now on (as vault.mailbox_read masks a mailed one)."""
    from . import vault
    if len(code) < vault.SECRET_MIN:
        vault.remember_business_code(business_id, code, mailbox.CODE_TTL_S)
    else:
        vault.remember_generated(code, mailbox.CODE_TTL_S)
    return {"code": code, "message_id": item["id"], "box": box_id, "received_at": item["at"], "verified": item["ok"] is True}


def _box_refused(e: BoxError, box: dict) -> dict:
    return {"refused": words("mailbox_failed", why=_why(e.code, box)), "why": e.code, "go_on": e.code == "unreachable",
            "mailbox": box["name"]}



def _ask(row: dict, site_: str, box_id: str, item: dict, text: str, sender: str) -> dict:
    """The question about this one text for this site: made once."""
    key = mailbox._used_key(box_id, item["id"])
    db.x("INSERT OR IGNORE INTO phone_asks(id, key, entry, site, sender, at, names, until) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
         (secrets.token_hex(8), key, row["name"], site_, sender, item["at"],
          json.dumps(name_choices(text, site_), ensure_ascii=False), time.time() + ASK_TTL_S))
    return db.q1("SELECT * FROM phone_asks WHERE key=? AND site=?", (key, site_))


def _ask_data(a: dict) -> dict:
    """What a question to the member holds: sender and time, never a word of the text (ask_view shows it, digits hidden)."""
    at = time.strftime("%H:%M UTC", time.gmtime(a["at"]))
    return {"id": a["id"], "site": a["site"], "sender": a["sender"], "at": a["at"], "entry": a["entry"],
            "title": words("ask_title", site=a["site"]),
            "body": words("ask_body", site=a["site"], sender=a["sender"], at=at), "warn": WORDS["ask_warn"],
            "button": WORDS["ask_button"], "url": f"#/vault?text={a['id']}"}


def open_asks(entry: str = "") -> list[dict]:
    """The questions still open, newest first (the Vault page shows them on their phone)."""
    return [_ask_data(a) for a in db.q("SELECT * FROM phone_asks WHERE answer='' ORDER BY at DESC")
            if a["until"] > time.time() and (not entry or a["entry"] == entry)]


def ask_view(ask_id: str) -> dict | None:
    """The member's look at one text: {…_ask_data, answer, text, subject (the mail's; every digit of both as •), names, error}."""
    a = db.q1("SELECT * FROM phone_asks WHERE id=?", (str(ask_id or ""),))
    if not a:
        return None
    out = {**_ask_data(a), "answer": a["answer"], "names": json.loads(a["names"] or "[]"), "text": "", "subject": "",
           "error": ""}
    row = _row(a["entry"])
    sp = _spec(row)
    box = mailbox_row(sp.get("mailbox")) if row else None
    if not box or not learned(sp):
        return {**out, "error": WORDS["ask_gone"]}
    box_id = mailbox.box_id(_spec(box), box.get("username"))
    try:
        src = _open_box(box)
        try:
            for item in src.list(a["at"] - CLOCK_SLACK_S, frm=str(sp["forwarder"]["value"])):
                if mailbox._used_key(box_id, item["id"]) == a["key"]:
                    msg = src.body(item)
                    if msg is not None:
                        text = _text_of(item, msg, sp, row["username"])[0]
                        return {**out, "text": re.sub(r"\d", DOT, text)[:1000],
                                "subject": re.sub(r"\d", DOT, plain(item["subject"]))}
        finally:
            src.close()
    except BoxError as e:
        return {**out, "error": words("ask_unread", why=_why(e.code, box))}
    return {**out, "error": WORDS["ask_gone"]}


def ask_answer(ask_id: str, yes: bool, name: str = "") -> dict:
    a = db.q1("SELECT * FROM phone_asks WHERE id=?", (str(ask_id or ""),))
    if not a or a["until"] <= time.time():
        raise ValueError(WORDS["ask_gone"])
    pick = str(name or "").strip() if yes else ""
    if pick and pick not in json.loads(a["names"] or "[]"):
        raise ValueError(WORDS["ask_bad_name"])
    db.update("phone_asks", "id", a["id"], {"answer": "yes" if yes else "no", "name": pick, "answered_at": time.time()})
    if pick:
        remember_name(a["site"], pick)
    _changed("ask", a["id"])
    key = "ask_named_said" if pick else "ask_yes_said" if yes else "ask_no_said"
    return {"ok": True, "said": words(key, site=a["site"], name=pick)}


def _changed(what: str, ident: str) -> None:
    for fn in list(ON_CHANGE):
        try:
            fn(what, ident)
        except Exception as e:
            print(f"[phone] {what} hook: {type(e).__name__}", flush=True)



_test_lock = threading.Lock()
_testers: dict[str, threading.Thread] = {}


def _mark(row: dict, box: dict) -> str:
    """What a running Test is about: another number or mailbox account saved meanwhile ends it."""
    return hashlib.sha256(f"{row.get('username')}\n{box['name']}\n{_box_mark(box)}".encode()).hexdigest()[:16]


def _still_about(t: dict, row: dict) -> bool:
    """Whether an ended Test is about the entry as it is saved now: the same number and mailbox account, the entry not made anew since — and, for one that passed, what it learned still there."""
    if t["why"] == "changed":
        return float(row.get("saved_at") or 0) <= float(t["ended_at"] or 0)
    box = mailbox_row(_spec(row).get("mailbox")) if row else None
    return bool(box) and _mark(row, box) == t["mark"] and float(row.get("created_at") or 0) <= t["started"] and \
        (t["state"] != "learned" or learned(_spec(row)))


def test_start(name: str) -> dict:
    """Start the Test of phone NAME (a running one starts again with a new text) → test_view."""
    row = _row(name)
    sp = _spec(row)
    if not row:
        raise ValueError(words("not_phone", name=name))
    if sp.get("manual") is True:
        raise ValueError(WORDS["test_manual"])
    box = mailbox_row(sp.get("mailbox"))
    if not box:
        raise ValueError(words("no_mailbox", name=sp.get("mailbox") or ""))
    now = time.time()
    db.x("INSERT OR REPLACE INTO phone_tests(name, code, mark, started, until, state) VALUES (?, ?, ?, ?, ?, 'waiting')",
         (row["name"], str(10_000_000 + secrets.randbelow(90_000_000)), _mark(row, box), now, now + TEST_S))
    _tester(row["name"])
    return test_view(row["name"])


def test_stop(name: str) -> dict:
    db.x("UPDATE phone_tests SET state='stopped', said=?, ended_at=? WHERE name=? AND state='waiting'",
         (WORDS["test_stopped"], time.time(), str(name or "")))
    return test_view(name)


def test_view(name: str) -> dict:
    """The Test as the Vault page draws it: {state: none | waiting | learned | failed | stopped, text, words, left_s}."""
    t = db.q1("SELECT * FROM phone_tests WHERE name=?", (str(name or ""),))
    row = _row(name) or {}
    if not t or (t["state"] != "waiting" and not _still_about(t, row)):
        return {"state": "none", "text": "", "words": "", "left_s": 0}
    left = max(0, int(t["until"] - time.time()))
    if t["state"] != "waiting":
        return {"state": t["state"], "text": "", "words": t["said"], "left_s": 0}
    _tester(t["name"])
    return {"state": "waiting", "text": words("test_text", code=t["code"]), "left_s": left,
            "words": words("test_waiting", number=row.get("username") or "", mailbox=_spec(row).get("mailbox") or "",
                           left=f"{left // 60} min" if left >= 60 else f"{left} s")}


def _tester(name: str) -> None:
    """The thread that looks for the test's text: one per entry, started when none runs."""
    with _test_lock:
        t = _testers.get(name)
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_test_run, args=(name,), daemon=True, name="phone-test")
        _testers[name] = t
    t.start()


def _test_run(name: str) -> None:
    seen: dict[str, str] = {}
    code = ""
    try:
        while True:
            t = db.q1("SELECT * FROM phone_tests WHERE name=?", (name,))
            if not t or t["state"] != "waiting":
                return
            if t["code"] != code:
                code, seen = t["code"], {}
            if test_look(t, seen):
                return
            time.sleep(TEST_POLL_S)
    except Exception as e:
        print(f"[phone] test: {type(e).__name__}", flush=True)
    finally:
        with _test_lock:
            if _testers.get(name) is threading.current_thread():
                _testers.pop(name, None)


def _test_end(t: dict, state_: str, why: str, said: str) -> bool:
    """The test's end, once: only while this very test still waits."""
    db.x("UPDATE phone_tests SET state=?, why=?, said=?, ended_at=? WHERE name=? AND code=? AND state='waiting'",
         (state_, why, said, time.time(), t["name"], t["code"]))
    from . import vault
    vault.audit_row(t["name"], "phone test", detail={"outcome": why})
    return True


def test_look(t: dict, seen: dict[str, str], now: float | None = None) -> bool:
    """One look for the test's text → whether the test is over."""
    now = time.time() if now is None else now
    row = _row(t["name"])
    sp = _spec(row)
    box = mailbox_row(sp.get("mailbox"))
    if not row or not box or _mark(row, box) != t["mark"]:
        return _test_end(t, "failed", "changed", WORDS["test_changed"])
    late = now >= t["until"]
    try:
        src = _open_box(box)
        try:
            for item in src.list(t["started"] - CLOCK_SLACK_S, text=t["code"]):
                if item["id"] in seen or (len(seen) >= TEST_BODIES_MAX and not item["hit"]):
                    continue
                msg = src.body(item)
                got = learn(item, msg, t, box) if msg is not None else {"error": "other"}
                seen[item["id"]] = got.get("error") or "learned"
                if "spec" in got:
                    return _learned(t, row, box, got["spec"])
                if got["error"] != "other":
                    host = item["dom"] or "?"
                    return _test_end(t, "failed", got["error"], words(f"test_{got['error']}", host=host))
        finally:
            src.close()
    except BoxError as e:
        if e.code == "unreachable" and not late:
            return False
        return _test_end(t, "failed", e.code, words("test_mailbox", mailbox=box["name"], why=_why(e.code, box)))
    if not late:
        return False
    key = "test_nothing_else" if seen else "test_nothing"
    return _test_end(t, "failed", "nothing", words(key, mailbox=box["name"], address=box.get("username") or box["name"]))


def _public_mail(site_: str) -> bool:
    """Whether anyone can have an address at this site: a mail provider this app knows, or its site in another country (yahoo.co.uk, web.de)."""
    known = mailbox.PUBLIC_MAIL | mailbox.OUTLOOK_DOMAINS | mailbox.MAIL_PROVIDERS
    return site_ in known or label_of(site_) in {label_of(s) for s in known}


def _by_host(item: dict, wrapping: list[str], number: Any) -> bool:
    if item["dom"] in HOST_FORWARDERS:
        return True
    local = item["addr"].rpartition("@")[0]
    if item["dom"] in GATEWAYS:
        return bool(re.fullmatch(r"\+?\d{3,15}", local))
    if _public_mail(browser.site(item["dom"])):
        return False
    nums = re.findall(r"\d{7,}", local)
    others = [n for n in nums if not _is_own(n, number)]
    shown = [n for x in (item["name"], _subject_from(item["subject"]), *_senders(wrapping, None)) for n in
             _NUM_RE.findall(x)]
    return bool(others) and (len(others) < len(nums) or any(_is_own(n, x) for n in others for x in shown))


def learn(item: dict, msg: Message, t: dict, box: dict) -> dict:
    hit = re.compile(rf"(?:HyperC\s+test\s+(?:code\s+)?)?(?<!\d){re.escape(t['code'])}(?!\d)", re.I)
    body, att = _parts(msg)
    part = next((k for k in ("plain", "html") if hit.search(body[k])), "")
    if not part:
        if any(hit.search(a) for a in att):
            return {"error": "attachment"}
        return {"error": "subject" if hit.search(item["subject"]) else "other"}
    if item["ok"] is None or not item["dom"]:
        return {"error": "unchecked"}
    text = body[part]
    m = hit.search(text)
    row = _row(t["name"]) or {}
    template = {"before": text[:m.start()][-TEMPLATE_MAX:], "after": text[m.end():][:TEMPLATE_MAX].rstrip()}
    by_host = _by_host(item, _template_lines(template), row.get("username"))
    head = re.match(r"\+?(\d{7,15})\b", item["addr"])
    own = bool(by_host and head and _is_own(head.group(1), row.get("username")))
    user = str(box.get("username") or "").strip().lower()
    base = lambda a: re.sub(r"\+[^@]*@", "@", a)
    to = next((a for a in item["to"] if a == user), "") or next((a for a in item["to"] if base(a) == base(user) and user), "") \
        or (item["to"][-1] if item["to"] else "")
    if not to:
        return {"error": "other"}
    return {"spec": {"to": to, "forwarder": {"match": "host", "value": item["dom"]} if by_host else
                     {"match": "address", "value": item["addr"]},
                     **({"own": True} if own else {}), **({} if by_host else {"app": item["name"]}),
                     "template": template,
                     "part": part, "checked": item["ok"] is True, "delay_s": max(1, int(item["at"] - t["started"])),
                     "tested_at": time.time(), "box": _box_mark(box)}}


def _learned(t: dict, row: dict, box: dict, got: dict) -> bool:
    """The Test worked: what it learned goes into the entry, and the robots' requests for it are met (vault.fulfil)."""
    from . import vault
    spec = {"manual": False, "mailbox": box["name"], **got}
    vault.set_phone_spec(row["name"], spec)
    _test_end(t, "learned", "ok", words("test_learned", seconds=got["delay_s"], host=_host_of(spec)))
    try:
        from . import app as _app
        vault.fulfil(row["name"], answer_fn=_app._answer_task)
        from . import signin
        signin.vault_changed()
    except Exception as e:
        print(f"[phone] requests after the test: {type(e).__name__}", flush=True)
    _changed("test", row["name"])
    return True



def page_view(entries: list[dict]) -> dict:
    """The Vault page's phone part (GET /api/vault `phone`): words, the ways to forward, the saved mailboxes to pick from, the texts to check, the names the member confirmed."""
    for e in entries:
        if e.get("kind") == "phone":
            st = state(e)
            e["phone"] = st
            e["server"] = st["words"]
    return {"labels": WORDS["labels"], "ways": WORDS["ways"],
            "mailboxes": [r["name"] for r in db.q("SELECT name FROM vault WHERE kind='mailbox' ORDER BY name")
                          if not r["name"].startswith("__")],
            "asks": open_asks(), "names": db.q("SELECT site, name FROM phone_names ORDER BY site, name")}


def review(now: float, apply: bool) -> list[dict]:
    """The state review's check of this module's rows (reconcile.check_phone): a number held past its time, a test open past its ten minutes, notes older than a day."""
    out = []

    def rule(key: str, count: str, args: tuple, change: str, change_args: tuple) -> None:
        n = (db.q1(f"SELECT COUNT(*) AS n FROM {count}", args) or {}).get("n") or 0
        if not n:
            return
        if apply:
            db.x(change, change_args)
        out.append({"problem": WORDS[f"review_{key}"], "evidence": f"{n} row(s)", "fix": WORDS[f"review_{key}_fix"],
                    "applied": apply})
    rule("readers", "phone_readers WHERE until<=?", (now,), "DELETE FROM phone_readers WHERE until<=?", (now,))
    rule("tests", "phone_tests WHERE state='waiting' AND until<=?", (now - 60,),
         "UPDATE phone_tests SET state='failed', why='nothing', said=?, ended_at=? WHERE state='waiting' AND until<=?",
         (WORDS["test_stopped"], now, now - 60))
    gone = "NOT IN (SELECT name FROM vault WHERE kind='phone')"
    n = sum((db.q1(f"SELECT COUNT(*) AS n FROM {q}", a) or {}).get("n") or 0 for q, a in
            ((f"phone_tests WHERE (state!='waiting' AND ended_at<=?) OR name {gone}", (now - ASK_TTL_S,)),
             (f"phone_asks WHERE until<=? OR entry {gone}", (now,))))
    if n:
        if apply:
            db.x(f"DELETE FROM phone_tests WHERE (state!='waiting' AND ended_at<=?) OR name {gone}", (now - ASK_TTL_S,))
            db.x(f"DELETE FROM phone_asks WHERE until<=? OR entry {gone}", (now,))
        out.append({"problem": WORDS["review_old"], "evidence": f"{n} row(s)", "fix": WORDS["review_old_fix"],
                    "applied": apply})
    return out


def review_entries() -> list[dict]:
    """The phones no code can be read for although a Test once passed, or whose settings cannot be read: reported to the member (a number never tested is theirs to finish, and its page says so)."""
    out = []
    for r in db.q("SELECT * FROM vault WHERE kind='phone'"):
        st = state(r)
        if st["state"] in ("bad", "no_mailbox", "changed"):
            out.append({"problem": words("review_entry", name=r["name"], why=st["words"]), "evidence": st["state"],
                        "fix": WORDS["review_entry_fix"], "applied": False})
    return out



router = APIRouter()


def _member(request: Request | None) -> None:
    """The member's own screen: no agent, no robot, and no guest of a shared app — these routes show and answer for the member's private texts."""
    from . import app as _app, app_access
    _app._refuse_agent_credentials(request)
    app_access._member_only(request)


def _phone(name: str) -> str:
    row = _row(name) if not name.startswith("__") else None
    if not row:
        raise HTTPException(404)
    return row["name"]


@router.post("/api/vault-phone/{name}/test")
def post_test(name: str, request: Request = None) -> dict:
    _member(request)
    try:
        return test_start(_phone(name))
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/api/vault-phone/{name}/test")
def get_test(name: str, request: Request = None) -> dict:
    _member(request)
    return test_view(_phone(name))


@router.delete("/api/vault-phone/{name}/test")
def delete_test(name: str, request: Request = None) -> dict:
    _member(request)
    return test_stop(_phone(name))


@router.get("/api/vault-phone-asks/{ask_id}")
def get_ask(ask_id: str, request: Request = None) -> dict:
    _member(request)
    v = ask_view(ask_id)
    if not v:
        raise HTTPException(404, WORDS["ask_gone"])
    return v


@router.post("/api/vault-phone-asks/{ask_id}")
def post_ask(ask_id: str, body: dict = Body(...), request: Request = None) -> dict:
    _member(request)
    if not isinstance(body.get("yes"), bool) or not isinstance(body.get("name", ""), str):
        raise HTTPException(422, "yes: true | false; name: one of the names shown, or none")
    try:
        return ask_answer(ask_id, body["yes"], body.get("name") or "")
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.post("/api/vault-phone-names/forget")
def post_forget(body: dict = Body(...), request: Request = None) -> dict:
    _member(request)
    forget_name(body.get("site"), body.get("name"))
    return {"ok": True}
