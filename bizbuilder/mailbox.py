from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import imaplib
import ipaddress
import re
import socket
import ssl
import threading
import time
import urllib.parse
from email.message import EmailMessage, Message
from html.parser import HTMLParser
from typing import Any

from . import browser, db

IMAP_TIMEOUT_S = 20
LOOKBACK_S = 90
SCAN_MAX = 20
BODY_MAX = 1_000_000
WAIT_DEFAULT_S = 120
WAIT_MAX_S = 600
WAIT_MIN_S = 10
POLL_S = 10
CODE_TTL_S = 600
USED_TTL_S = 3600
TYPING_GRACE_S = 180
BODIES_MAX = 3
MASK = "••••"

PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
               "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "mail.com"}
SHARED_SENDERS = {"sendgrid.net", "amazonses.com", "mailgun.org", "mandrillapp.com", "sparkpostmail.com",
                  "auth0user.net"}
OUTLOOK_DOMAINS = {"outlook.com", "hotmail.com", "live.com", "msn.com"}

SOURCES = ("imap", "hyperc_gmail")
SECURITIES = ("tls", "starttls")
FOLDER_MAX = 100
HOST_MAX = 253
ERRORS = ("login_refused", "unreachable", "tls", "private_host", "no_folder", "no_mail", "no_code", "ambiguous",
          "two_mails", "not_signin", "link_unverified", "bad_sender", "gmail_off", "link_elsewhere", "not_named",
          "not_signup")

PURPOSE_RE = re.compile(
    r"(?i)reset|forgot|new password|change (your )?(e-?mail|password|phone|2fa)|withdraw|payout|transfer|"
    r"send (funds|coins)|trade (offer|confirm)|confirm (your )?(order|purchase|payment|trade)|api key|delete|"
    r"close (your )?account|recovery")
MONEY_RE = re.compile(
    r"(?i)withdraw|payout|transfer|send (funds|coins)|trade (offer|confirm)|confirm (your )?(order|purchase|payment|"
    r"trade)|api key|close (your )?account")
_PROTECT_RE = re.compile(
    r"(?i)\b(?:freeze|lock|disable|block|pause|turn off|suspend)\s+(?:all\s+|your\s+|any\s+)?"
    r"(?:withdrawals?|transfers?|payouts?)(?=[\s.,;:!?]|$)")
_ASKED_RE = re.compile(
    r"(?i)\b(?:did ?n[o'’]?t|didn[’']t|do ?n[o'’]?t|don[’']t|ha(?:ve|s) ?n[o'’]?t|haven[’']t|hasn[’']t|never|"
    r"request(?:ed|ing|s)?|ask(?:ed|ing|s)?|tr(?:y|ied|ying|ies)|attempt(?:ed|ing|s)?|initiat(?:e|ed|es|ing)|"
    r"authori[sz](?:e|ed|es|ing))\b([^,;:.!?\n]{0,80})")
_REMEDY_RE = re.compile(
    r"(?i)\s[-–—]\s|[–—]|\b(?:please|immediately|then|simply|kindly)\b|"
    r"\byou (?:can|could|may|might|should|must|will need|need|have to)\b|"
    r"\bwe (?:recommend|suggest|advise|urge|encourage|ask)\b|\band (?:you|we)\b|"
    r"\b(?:contact|ignore|disregard)\b")
ADVICE_RE = re.compile(
    r"(?i)\bif (?:you|this|it)\b.{0,80}?\b(?:did ?n[o'’]?t|do ?n[o'’]?t|have ?n[o'’]?t|haven[’']t|has ?n[o'’]?t|"
    r"were ?n[o'’]?t|was ?n[o'’]?t|wasn[’']t|weren[’']t|never|not)\b"
    r"|\b(?:not you|wasn[’']t you|weren[’']t you)\b"
    r"|\b(?:did ?n[o'’]?t|didn[’']t) (?:request|ask|try|sign|log|make)\b"
    r"|\b(?:ignore|delete|disregard)\b.{0,30}?\bthis (?:e-?mail|message|mail|notification)\b"
    r"|\bsafely ignore\b|\b(?:never|do not|don[’']t) (?:share|give|forward)\b"
    r"|\bto (?:keep|protect|secure) your account\b|\bfor your (?:security|safety|protection)\b")
_SENTENCE_END_RE = re.compile(r"[.!?]+(?=\s|$)|\n")
LIKE_RE = re.compile(r"(?=(?:[ -]?[A9X]){3,16}$)[A9X]+(?:[ -][A9X]+){0,4}")
CODE_WORD_RE = re.compile(r"(?i)(?<!\w)(?:sign-in code|login code|security code|one-time|one time|verification|verify|"
                          r"passcode|confirmation|code|OTP|PIN|код|código)(?!\w)")
SIGNIN_WORD_RE = re.compile(r"(?i)(log[- ]?in|sign[- ]?in|signin|magic|verify|otp|one-time)")
LINK_PREFER_RE = re.compile(r"(?i)sign in|log in|verify|continue")
SIGNUP_SCAN = 60
OTHERS_MAX = 3
SIGNUP_WORD_RE = re.compile(r"(?i)(confirm|activat|verif|validat|complete[-_ +]?(?:your[-_ +]?)?(?:registration|"
                            r"sign[-_ +]?up|account|profile))")
_NOT_SIGNUP_RE = re.compile(r"(?i)unsubscribe|opt[-_ ]?out|preferences")
_SIGNUP_LOOSE_RE = re.compile(r"(?i)payout|transfer|send (funds|coins)|trade (offer|confirm)|confirm (your )?(order|"
                              r"purchase|payment|trade)|api key")
_PW = r"(?:pass(?:word|phrase)s?|passwor[td]\w*|kennwort\w*|contrase[ñn]as?|senhas?|mots?\s+de\s+passe|wachtwoord\w*|has[łl]\w*|парол\w*)"
_ANEW = (r"(?:reset|recover|restor|chang|updat|forg[eo]t|lost|request|zur[üu]ck|[äa]nder|vergess|wiederher|restablec|recuper|cambi|"
         r"olvid|redefin|alter|esquec|r[ée]initialis|modif|oubli|r[ée]cup|reimpost|ripristin|dimentic|opnieuw|herstel|wijzig|vergeten|"
         r"zmie|zmian|odzysk|zresetuj|сброс|восстан|смен|измен|забы|скин|віднов|змін|забу)")
_GONE = (r"(?:delet|deactivat|terminat|eras|remov|clos|cancel|suspend|l[öo]sch|schlie[ßs]|deaktiv|k[üu]ndig|elimin|cerra|desactiv|desativ|"
         r"exclu|encerr|supprim|suppression|ferme|d[ée]sactiv|cl[ôo]tur|chius|chiud|disattiv|verwijder|opzeg|usun|usuw|zamkn|dezaktyw|"
         r"удал|закры|видал|закри|деактив)")
_ACCT = r"(?:account|profile|konto|konta|kontos|cuenta|conta|compte|profil|аккаунт|акаунт|уч[её]тн|обліков|профил|профіл)"
_TWO = (r"(?:(?:two|2|zwei|dos|doi?s|deux|due|twee|dwu)[\s-]?(?:factor|step|faktor|stufen|schritt|pasos|factores|fatores|etapas|[ée]tapes|"
        r"facteurs|fattori|passaggi|staps|sk[łl]adnik)\w*|2fa|mfa|authenticat(?:or|ion\s+app)|двухфактор\w*|двофактор\w*)")
_OFF = r"(?:remov|disabl|deactiv|turn(?:ing|ed)?\s+off|switch(?:ing|ed)?\s+off|reset|deaktiv|entfern|ausschalt|desactiv|desativ|d[ée]sactiv|disattiv|uitschakel|wy[łl][ąa]cz|отключ|вимк)"
_NEW = r"(?:chang|updat|replac|new|neue?|[äa]nder|nuev|cambi|nov[oa]|alter|nouve|modif|nuov|nieuw|wijzig|now[ya]|zmie|zmian|нов|смен|измен|змін)"
_ADDR = r"(?:e-?mail|correo|courriel|адрес|почт|пошт|phone|mobile|telefon|t[ée]l[ée]fono|telefone|t[ée]l[ée]phone|телефон)"
SIGNUP_NEVER_RE = re.compile(
    rf"(?i)\b{_ANEW}\w*\b.{{0,30}}\b{_PW}|\b{_PW}\b.{{0,30}}\b{_ANEW}|\b(?:recover|restor|wiederher|recuper|r[ée]cup|ripristin|herstel|"
    rf"odzysk|восстан|віднов)\w*\b.{{0,30}}\b(?:{_ACCT}|access|zugang|acceso|acesso|acc[èe]s|accesso|toegang|доступ)|"
    rf"\b{_GONE}\w*\b.{{0,25}}\b{_ACCT}|\b{_ACCT}\w*\b.{{0,25}}\b{_GONE}|\b{_OFF}\w*\b.{{0,30}}\b{_TWO}|\b{_TWO}.{{0,20}}\b(?:off|{_OFF})|"
    rf"\b{_NEW}\w*\b.{{0,20}}\b{_ADDR}\w*(?!\s+(?:preferences|settings|subscriptions?|notifications?))")
SIGNUP_OWN_RE = re.compile(
    rf"(?i)\b{_PW}|\bpay(?:ing|ments?)?\b|\bpurchas\w*|\b(?:your|an|the|this|new|confirm\w*|place)\s+order\b(?!\s+to\b)|\bcheck-?out\b|"
    r"\bbank\b|\biban\b|\b(?:credit|debit|new)\s+card\b|\bsend(?:ing)?\b.{0,20}\b(?:money|funds|usd|eur|gbp|btc|eth)\b|[$€£₴₽]\s?\d|"
    r"\d\s?[$€£₴₽]|\badmin(?:s|istrators?)?\b|\b(?:co-?)?owners?\b|\b(?:grant|give|allow|share|request)\w*\b.{0,30}\baccess\b|"
    r"\bzahl(?:ung|en)\w*|\b[üu]berweis\w*|\bbestell\w*|\bbankkonto|\bpago\b|\bpagar\b|\bpagament\w*|\bcompras?\b|\btransfer[eê]nci\w*|"
    r"\bpaiement\w*|\bvirement\w*|\bcommande\b|\bbonifico|\bacquist\w*|\bbetaling\w*|\bbestelling\w*|\bp[łl]atno\w*|\bprzelew\w*|"
    r"\bzam[óo]wieni\w*|\bплат[её]ж\w*|\bплатіж\w*|\bоплат\w*|\bпереказ\w*|\bпокупк\w*|\bадминистратор\w*|\bадміністратор\w*")
SIGNUP_SAYS_RE = re.compile(
    r"(?i)\bsign(?:ing|ed)?[\s-]?up\b|\bregist(?:er|rat|rier|r[ai]\w)\w*|\breg[ií]str\w*|\bwelcome\b|\bthank(?:s|\s+you)\s+for\s+(?:join|sign|"
    r"regist|creat)\w*|\b(?:new|creat|open|activat|finish|complet|set(?:ting)?\s+up)\w*\b.{0,30}\b(?:account|profile|shop|store|application)\b|"
    r"\b(?:confirm|verif|validat|activat)\w*\b.{0,30}\b(?:e-?mail|address|account|identity|phone|number)\b|\be-?mail\s+(?:address\s+)?"
    r"(?:confirmation|verification)\b|\bwillkommen\b|\bkonto\b.{0,25}(?:erstell|er[öo]ffn|aktivier|best[äa]tig)|(?:erstell|er[öo]ffn|"
    r"aktivier|best[äa]tig)\w*.{0,30}(?:konto|e-?mail|adresse)|\bcadastr\w*|\bbienvenid\w*|\bbem-?vind\w*|(?:crea|criar|activ|ativ|confirm|"
    r"verific)\w*.{0,30}(?:cuenta|conta|correo|e-?mail)|\binscri\w*|\bbienvenue\b|(?:cr[ée]|activ|confirm|v[ée]rifi)\w*.{0,30}(?:compte|"
    r"e-?mail|adresse)|\biscri\w*|\bbenvenut\w*|(?:crea|attiv|conferm|verific)\w*.{0,30}(?:account|e-?mail|indirizzo)|\bwelkom\b|"
    r"(?:bevestig|activeer|verifieer)\w*.{0,30}(?:account|e-?mail)|\brejestr\w*|\bwitamy\b|(?:potwierd|aktyw)\w*.{0,30}(?:kont|e-?mail|adres)|"
    r"\b(?:за)?регистр\w*|\b(?:за)?реєстр\w*|добро пожаловать|ласкаво просимо|(?:подтверд|активир|підтверд|активу)\w*.{0,30}(?:почт|пошт|"
    r"адрес|e-?mail|аккаунт|акаунт|запис|номер)")
_LOGIN_SAYS_RE = re.compile(r"(?i)\blog(?:ging|ged)?[\s-]?in(?:to)?\b|\bsign(?:ing|ed)?[\s-]?in(?:to)?\b|\bnew device\b|\banmeld\w*|\beinlogg\w*|"
                            r"\biniciar?\w*\s+sesi\w*|\binicio de sesi\w*|\bconnexion\b|\baccesso\b|\binlogg\w*|\blogowani\w*|\bвход\w*|\bвхід\b|\bвойти\b")
MAIL_PROVIDERS = {"google.com", "youtube.com", "yahooinc.com", "yahoo.co.jp", "ymail.com", "apple.com", "microsoft.com",
                  "microsoftonline.com", "office.com", "msn.com", "fastmail.com", "fastmail.fm", "messagingengine.com",
                  "zoho.com", "zohomail.com", "yandex.com", "yandex.ru", "mail.ru", "gmx.net", "gmx.de", "web.de",
                  "t-online.de", "tutanota.com", "tuta.com", "hey.com", "qq.com", "163.com", "126.com", "naver.com",
                  "facebook.com", "facebookmail.com", "github.com", "x.com", "twitter.com", "linkedin.com"}

WORDS = {
    "no_mail": "No mail from {site} with a sign-in code arrived in time — run the same command once more with --wait 300 "
               "(a new code makes the one under way worthless); still none: press the site's “resend” once and run the "
               "same command once more, then hand this step over (`hcb browser handoff`)",
    "no_mail_link": "No mail from {site} with a sign-in link arrived in time — run the same command once more WITHOUT "
                    "pressing the site's “resend” (a second link is never opened), then hand this step over "
                    "(`hcb browser handoff`)",
    "mail_other_sender": "A mail that looks like a code arrived in that time from another address — if {site} sends "
                         "its codes from another site, set 'From' on this step in Passwords & Keys",
    "mail_unverified": "A mail from {site} arrived but failed its sender check, so it was not used",
    "no_code": "The mail from {site} holds no sign-in code or link the app could read. When the page says or shows what the code "
               "looks like, name its shape: the same command with --like AAAA-9999 (A a letter, 9 a digit, X either) — else "
               "hand this step over",
    "ambiguous": "The mail from {site} holds more than one possible code or link, so none was used. When the page says what "
                 "the code looks like, name its shape: the same command with --like 999999 (A a letter, 9 a digit, X either) "
                 "— else hand this step over",
    "bad_like": "--like is the shape of the code, 3 to 16 characters: A for a letter, 9 for a digit, X for either, with the "
                "dashes or blanks it has (AAAA-9999). Never the code itself",
    "two_mails": "Two sign-in mails from {site} with different links arrived, so none was opened (one may be someone "
                 "else's sign-in) — hand this step over: the member confirms the sign-in themselves",
    "not_code_field": "refused: an e-mailed code is typed only into the page's code field (an input for a one-time "
                      "code), and this field is {field} — pick the code field",
    "review_used": "The record of e-mailed codes already typed holds entries past their hour",
    "review_used_fix": "deleted them",
    "review_bad_settings": "The mailbox “{name}” has server settings the app cannot read mail with",
    "review_bad_settings_fix": "reported: the member saves it again in Passwords & Keys",
    "review_gmail_held": "The HyperC Gmail mailbox “{name}” still held an address or a password it never uses",
    "review_gmail_held_evidence": "source hyperc_gmail with a stored {what}",
    "review_gmail_held_address": "address",
    "review_gmail_held_password": "password",
    "review_gmail_held_both": "address and password",
    "review_gmail_held_fix": "dropped them",
    "review_unsealed": "The mailbox “{name}” held its app password where an older release would read it",
    "review_unsealed_plain": "the stored app password opens with the plain vault key",
    "review_unsealed_nokey": "the stored app password opens with no key",
    "review_unsealed_fix": "sealed it under the mailbox key",
    "review_unsealed_report": "reported: the member saves the app password again in Passwords & Keys",
    "no_code_target": "refused: a code is typed only into a field (an input or a text box), and this is {field} — "
                      "pick the code field (`hcb browser type SELECTOR …`), or click it first",
    "no_focus": "refused: the page moved the focus off its code boxes while the code was typed, so the rest was not "
                "typed — run the same command once more, else hand this step over",
    "not_signin": "The mail from {site} is about a password reset, a payment or an account change, not a sign-in — "
                  "it is never used",
    "link_unverified": "A sign-in link is opened only from a mail whose sender the mailbox's provider confirmed — use "
                       "the site's e-mailed code instead",
    "bad_sender": "{site} is a public or shared mail service that anyone can send from — a code is read only from the "
                  "site's own address, and a link never from a shared sender",
    "link_elsewhere": "The confirmation link from {site} leads through another address, so the app does not open it — "
                      "the member clicks it in the mail",
    "not_signup": "A mail from {site} arrived, but it does not say that it is about signing up, so the app used nothing from "
                  "it",
    "not_named": "A mail arrived from the sender the member confirmed, but it does not name {site}, so its code was not "
                 "used",
    "gmail_off": "HyperC Gmail is not connected with permission to read mail — connect it (menu → Gmail) or save "
                 "this mailbox with an app password",
    "login_refused": "The mail server refused the mailbox address or its app password — create a new app password "
                     "and save it in Passwords & Keys",
    "unreachable": "The mail server {server} did not answer — check the server and port in Passwords & Keys",
    "tls": "{server} offers no secure connection (TLS) the app can verify — a mailbox is read only over TLS or "
           "STARTTLS",
    "private_host": "{server} is an address of this machine or a private network — a mailbox must be a public mail "
                    "server",
    "no_folder": "The folder “{folder}” does not exist in this mailbox — check the folder in Passwords & Keys",
    "link_first": "A link is opened after the saved login's address was typed there (`hcb browser type SELECTOR --vault LOGIN "
                  "--field username`) and the button that mails the link was pressed: then run this again, on whatever page follows.",
    "wrong_site": "The page is on {page}, not on {site}'s sign-in: a code e-mailed by {site} is typed only there.",
    "no_login_for_site": "No saved login or sign-in steps for {site} — a code is read only for a site this business "
                         "signs in to.",
    "who_refused": "E-mailed codes are typed only by a business's main robot or by `hcb login run`.",
    "not_mailbox": "“{name}” is no mailbox this business may use (`hcb vault list`) — `hcb vault request NAME --kind "
                   "mailbox --why …` asks the member for one",
    "mail_flags": "--mailcode NAME types the code the app reads from the mailbox: no TEXT and no --vault with it",
    "link_flags": "open --maillink NAME opens the link the app reads from the mailbox: no URL and no --portfolio with "
                  "it",
    "no_page": "No page is open in this business's browser — open the site's sign-in page, press its “send code”, "
               "then run this once",
    "from_needs_steps": "A code from {sender} for a page on {site} is read only through a sign-in step the member saved "
                        "with that “From” — without one, the code must come from {site} itself",
    "no_recipient": "No address to read a code for: {site}'s saved login has no e-mail address and neither has the "
                    "mailbox — `hcb vault request NAME --kind login` asks the member for the login's e-mail",
    "link_off_site": "The link in the mail is not on {site} — it is never opened",
    "waiting": "waiting for the mail {site} sends to “{name}” (the app reads it — nothing to do: hcb asks again by "
               "itself)",
    "fix_asked": "The member is asked to fix “{name}” (one request on their checklist): do other work or hand this step "
                 "over — never run it again in a loop.",
    "console_code": "browser {cmd}: typing the code e-mailed to “{name}” (from {site})",
    "console_link": "browser open: the sign-in link e-mailed to “{name}” (not shown)",
    "console_no_mail": "mail: no sign-in mail from {site} reached “{name}” in time.",
    "outlook": "Outlook.com mail cannot be read with a password — forward the site's sign-in mails to a Gmail or "
               "Fastmail box and use that.",
    "no_reveal": "An app password is never shown again — create a new one at your provider if you need it.",
    "scope_all_warn": "Every business's robots could then get codes from this mailbox typed into their pages.",
    "test_ok": "Signed in to {server} and opened “{folder}” read-only — the mailbox works.",
    "test_failed": "The mailbox test failed: {why}",
    "robot_get": "“{name}” is a mailbox: the app reads its codes — `hcb browser type SEL --mailcode {name}` "
                 "(skills/sign-in.md)",
    "robot_vault_flag": "“{name}” is a mailbox — `--mailcode {name}` types the code it receives",
    "bad_source": "A mailbox's source is IMAP (an app password) or HyperC Gmail",
    "plaintext": "A mailbox is read only over TLS or STARTTLS — a plaintext connection is refused",
    "bad_host": "The server must be a bare host name such as imap.gmail.com (no https://, path, user or port)",
    "bad_port": "The port must be a number from 1 to 65535 (993 for TLS)",
    "bad_folder": "The folder must be at most 100 plain characters (letters, digits, spaces, / . - _ [ ]), no quotes",
    "need_authserv": "Enter your provider's id (the first word of its Authentication-Results mail header, such as "
                     "mx.google.com) — it tells the app which sender checks to trust",
    "bad_authserv": "The provider id must be a host name such as mx.google.com",
    "bad_smtp": "The server for sending must be a host name with its port, such as smtp.example.com:587",
    "need_user": "Enter the mailbox's address",
    "bad_user": "The mailbox address must be an e-mail address",
    "need_secret": "Enter the mailbox's app password",
    "has_url": "A mailbox has no site; each sign-in step says which site's mail to use",
    "server_gmail": "HyperC Gmail",
    "labels": {
        "username": "Mailbox address",
        "secret": "App password",
        "url": "",
        "source": "Source",
        "source_imap": "IMAP (an app password)",
        "source_gmail": "HyperC Gmail (connected in the bot)",
        "preset": "Provider",
        "server": "Server",
        "port": "Port",
        "security": "Security",
        "security_tls": "TLS",
        "security_starttls": "STARTTLS",
        "folder": "Folder",
        "authserv_id": "Provider id",
        "authserv_tip": "The first word of the Authentication-Results header your provider writes on every mail it "
                        "receives (mx.google.com for Gmail) — only that header's sender checks are trusted",
        "smtp": "Server for sending (optional)",
        "smtp_tip": "Such as smtp.example.com:587. Used only for a letter to a website that an agent registers you at. "
                    "Without it you send such a letter yourself.",
        "test": "Test",
        "test_tip": "Sign in to the mailbox once (read-only) to check the address and app password",
    },
}

PRESETS = [
    {"key": "gmail", "label": "Gmail", "host": "imap.gmail.com", "port": 993, "security": "tls",
     "authserv_id": "mx.google.com", "authserv_site": False,
     "how": "Turn on 2-Step Verification, then create an app password at myaccount.google.com/apppasswords (a work "
            "account's admin may have turned this off)",
     "link": "https://myaccount.google.com/apppasswords", "smtp": "smtp.gmail.com:465"},
    {"key": "yahoo", "label": "Yahoo Mail", "host": "imap.mail.yahoo.com", "port": 993, "security": "tls",
     "authserv_id": "yahoo.com", "authserv_site": True,
     "how": "Create an app password at login.yahoo.com/account/security/app-passwords",
     "link": "https://login.yahoo.com/account/security/app-passwords", "smtp": "smtp.mail.yahoo.com:465"},
    {"key": "icloud", "label": "iCloud Mail", "host": "imap.mail.me.com", "port": 993, "security": "tls",
     "authserv_id": "icloud.com", "authserv_site": True,
     "how": "account.apple.com → Sign-In and Security → App-Specific Passwords",
     "link": "https://account.apple.com/", "smtp": "smtp.mail.me.com:587"},
    {"key": "fastmail", "label": "Fastmail", "host": "imap.fastmail.com", "port": 993, "security": "tls",
     "authserv_id": "messagingengine.com", "authserv_site": True,
     "how": "Settings → Privacy & Security → app passwords",
     "link": "https://app.fastmail.com/settings/", "smtp": "smtp.fastmail.com:465"},
    {"key": "other", "label": "Other (your provider's IMAP server)", "host": "", "port": 993, "security": "tls",
     "authserv_id": "", "authserv_site": False,
     "how": "Your provider's help names its IMAP server; create an app password there if it offers one",
     "link": "", "smtp": ""},
]

GMAIL_ERRORS = {"reconnect": "gmail_off", "not_connected": "gmail_off", "scope_missing": "gmail_off",
                "no_account": "gmail_off", "hub_down": "unreachable", "google_failed": "unreachable",
                "bad_id": "no_mail", "unreadable": "no_mail"}

_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_FOLDER_RE = re.compile(r"^[A-Za-z0-9 /._\-\[\]&()+,:;#!'=@]{1,100}$")
_ADDR_RE = re.compile(r"^[^@\s<>\",;()\[\]\\]{1,64}@[a-z0-9.-]{1,253}$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_HEADER_FIELDS = "FROM TO DELIVERED-TO X-ORIGINAL-TO MESSAGE-ID DATE AUTHENTICATION-RESULTS RECEIVED SUBJECT"
RECEIVED_MARK = "\x00received"


def words(key: str, **kw: Any) -> str:
    w = WORDS.get(key, "")
    if not isinstance(w, str):
        return ""
    try:
        return w.format_map(_Blank(kw))
    except (ValueError, IndexError):
        return w


class _Blank(dict):
    def __missing__(self, k: str) -> str:
        return ""


def mask(text: Any, password: str | None) -> str:
    """`text` with the password (and the password without its spaces: Gmail shows `abcd efgh ijkl mnop`) masked."""
    s = str(text or "")
    pw = password or ""
    for v in sorted({pw, re.sub(r"\s+", "", pw)}, key=len, reverse=True):
        if len(v) >= 4:
            s = s.replace(v, MASK)
    return s


def preset(key: str | None) -> dict | None:
    return next((p for p in PRESETS if p["key"] == key), None)


def preset_for(host: str | None) -> dict | None:
    h = (host or "").strip().lower()
    return next((p for p in PRESETS if p["host"] and p["host"] == h), None)


def server_label(spec: dict | None) -> str:
    sp = spec if isinstance(spec, dict) else {}
    if sp.get("source") == "hyperc_gmail":
        return WORDS["server_gmail"]
    host = str(sp.get("host") or "")
    return f"{host}:{sp.get('port') or 993}" if host else ""


def smtp_target(v: Any) -> tuple[str, int] | None:
    host, _, port = str(v or "").strip().partition(":")
    host = _hostname(host)
    if not host or (port and not re.fullmatch(r"[0-9]{1,5}", port)):
        return None
    n = int(port or 465)
    return (host, n) if 1 <= n <= 65535 else None


def smtp_for(spec: Any) -> tuple[str, int] | None:
    sp = spec if isinstance(spec, dict) else {}
    if sp.get("source") == "hyperc_gmail":
        return None
    return smtp_target((preset_for(sp.get("host")) or {}).get("smtp") or sp.get("smtp"))


def _hostname(v: Any) -> str:
    h = str(v or "").strip().lower().rstrip(".")
    if not h or len(h) > HOST_MAX or any(c in h for c in "/:@?#\\ \t\r\n"):
        return ""
    if not h.isascii():
        try:
            h = h.encode("idna").decode("ascii")
        except UnicodeError:
            return ""
    if not _HOST_RE.match(h) or h.rsplit(".", 1)[-1].isdigit():
        return ""
    return h


def normalize(spec: Any) -> dict:
    """A mailbox's spec, checked and filled with its defaults; ValueError(words) for one the app cannot read safely."""
    if not isinstance(spec, dict):
        raise ValueError(WORDS["bad_source"])
    src = str(spec.get("source") or "imap").strip().lower()
    if src not in SOURCES:
        raise ValueError(WORDS["bad_source"])
    if src == "hyperc_gmail":
        return {"source": "hyperc_gmail"}
    sec = spec.get("security")
    sec = "tls" if sec in (None, "") else str(sec).strip().lower()
    if sec not in SECURITIES:
        raise ValueError(WORDS["plaintext"])
    host = _hostname(spec.get("host"))
    if not host:
        raise ValueError(WORDS["bad_host"])
    port = spec.get("port")
    if port in (None, ""):
        port = 993
    if isinstance(port, bool):
        raise ValueError(WORDS["bad_port"])
    try:
        port = int(str(port).strip())
    except ValueError:
        raise ValueError(WORDS["bad_port"]) from None
    if not 1 <= port <= 65535:
        raise ValueError(WORDS["bad_port"])
    folder = spec.get("folder")
    folder = "INBOX" if folder in (None, "") else str(folder).strip()
    if not _FOLDER_RE.match(folder) or len(folder) > FOLDER_MAX:
        raise ValueError(WORDS["bad_folder"])
    if folder.upper() == "INBOX":
        folder = "INBOX"
    auth = spec.get("authserv_id")
    if auth in (None, ""):
        p = preset_for(host)
        if not p:
            raise ValueError(WORDS["need_authserv"])
        auth = p["authserv_id"]
    auth = _hostname(auth)
    if not auth:
        raise ValueError(WORDS["bad_authserv"])
    out = {"source": "imap", "host": host, "port": port, "security": sec, "folder": folder, "authserv_id": auth}
    if str(spec.get("smtp") or "").strip() and not preset_for(host):
        to = smtp_target(spec["smtp"])
        if not to:
            raise ValueError(WORDS["bad_smtp"])
        out["smtp"] = f"{to[0]}:{to[1]}"
    return out


def address_refusal(username: Any) -> str | None:
    """Why this mailbox address cannot be read with a password (Outlook.com …), or None."""
    addr = str(username or "").strip().lower()
    dom = addr.rpartition("@")[2]
    if dom in OUTLOOK_DOMAINS:
        return WORDS["outlook"]
    return None


def _recipient(to: Any) -> str:
    a = str(to or "").strip().lower()
    if not _ADDR_RE.match(a):
        raise ValueError("a mail code needs the address it must be sent to")
    return a


def _recipients(to: Any) -> list[str]:
    out: list[str] = []
    for a in (to if isinstance(to, (list, tuple, set, frozenset)) else [to]):
        r = _recipient(a)
        if r not in out:
            out.append(r)
    if not out:
        raise ValueError("a mail code needs the address it must be sent to")
    return out


def box_id(spec: Any, user: Any) -> str:
    try:
        sp = normalize(spec)
    except ValueError:
        sp = spec if isinstance(spec, dict) else {}
    if sp.get("source") == "hyperc_gmail":
        return "hyperc_gmail"
    return f"imap:{str(sp.get('host') or '').lower()}/{str(user or '').strip().lower()}"


def _sender(sender_site: Any, want: str) -> tuple[str, str]:
    h = _hostname(sender_site)
    if not h:
        return "", "bad_sender"
    s = browser.site(h)
    if s in PUBLIC_MAIL or (s in SHARED_SENDERS and want != "code"):
        return "", "bad_sender"
    return s, ""


def _domain(addr: Any) -> str:
    a = str(addr or "").strip().strip("<>").lower()
    return a.rpartition("@")[2].strip().rstrip(".") if "@" in a else a.rstrip(".")


def _on(dom: Any, site_: str) -> bool:
    d = _domain(dom)
    return bool(d) and browser.same_site(d, site_)



_lock = threading.Lock()
_used: dict[str, dict[str, float]] = {}
_waits: dict[tuple, dict] = {}

db.register_schema("""
CREATE TABLE IF NOT EXISTS mailbox_used(key TEXT PRIMARY KEY, until REAL NOT NULL);
CREATE INDEX IF NOT EXISTS mailbox_used_until ON mailbox_used(until);
""")


def _used_key(name: str, message_id: str) -> str:
    return hashlib.sha256(f"{name or ''}\n{message_id or ''}".encode("utf-8", "replace")).hexdigest()


_saved: dict[str, float] | None = None


def _saved_before(now: float) -> dict[str, float]:
    """The used set the app saved before this process started — read once, at the first look (what this process types is in `_used`, and saved for the next one)."""
    global _saved
    with _lock:
        if _saved is None:
            try:
                _saved = {r["key"]: float(r["until"]) for r in
                          db.q("SELECT key, until FROM mailbox_used WHERE until>?", (now,))}
            except Exception as e:
                print(f"[mailbox] saved used set not read ({type(e).__name__})", flush=True)
                _saved = {}
        return _saved


def used(name: str, message_id: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    saved = _saved_before(now)
    with _lock:
        until = _used.get(name or "", {}).get(message_id or "")
        if until is None and message_id and saved:
            until = saved.get(_used_key(name, message_id))
        return until is not None and until > now


def mark_used(name: str, message_id: str, now: float | None = None) -> None:
    """The message's code was typed (or its link opened): no business reads it from this mailbox again — after a restart of the app too."""
    if not message_id:
        return
    now = time.time() if now is None else now
    _saved_before(now)
    with _lock:
        box = _used.setdefault(name or "", {})
        for k in [k for k, t in box.items() if t <= now]:
            box.pop(k, None)
        box[message_id] = now + USED_TTL_S
    try:
        db.x("INSERT OR REPLACE INTO mailbox_used(key, until) VALUES (?, ?)",
             (_used_key(name, message_id), now + USED_TTL_S))
    except Exception as e:
        print(f"[mailbox] used set not saved ({type(e).__name__})", flush=True)


def review_used(now: float, apply: bool) -> list[dict]:
    """The state review's check of the saved used set (reconcile.check_mailbox_used): rows past their time are deleted (applied) — one finding."""
    n = (db.q1("SELECT COUNT(*) AS n FROM mailbox_used WHERE until<=?", (now,)) or {}).get("n") or 0
    if not n:
        return []
    if apply:
        db.x("DELETE FROM mailbox_used WHERE until<=?", (now,))
    return [{"problem": WORDS["review_used"], "evidence": f"{n} row(s) past their {USED_TTL_S // 60} minutes",
             "fix": WORDS["review_used_fix"], "applied": apply}]


def clamp_wait(wait_s: Any) -> int:
    try:
        w = int(float(wait_s)) if wait_s not in (None, "") else WAIT_DEFAULT_S
    except (TypeError, ValueError):
        w = WAIT_DEFAULT_S
    return max(WAIT_MIN_S, min(WAIT_MAX_S, w))


def wait_state(bid: str, run: str, name: str, selector: str, wait_s: Any = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    key = (bid or "", run or "", name or "", selector or "")
    with _lock:
        w = _waits.get(key)
        if w is None:
            w = {"started": now, "since": now - LOOKBACK_S, "deadline": now + clamp_wait(wait_s), "code": "",
                 "code_at": 0.0, "message_id": "", "verified": False, "read": False}
            _waits[key] = w
        return w


def open_wait(bid: str, run: str, name: str, selector: str) -> dict | None:
    """The wait `wait_state` keeps for this (business, run, mailbox, selector), or None — none is started."""
    with _lock:
        return _waits.get((bid or "", run or "", name or "", selector or ""))


def abandoned(w: dict, now: float) -> bool:
    if now - float(w.get("typing_at") or 0) < TYPING_GRACE_S:
        return False
    if w.get("code"):
        return now - w.get("code_at", 0) >= CODE_TTL_S
    return now > w["deadline"] + WAIT_MAX_S


def sweep_waits(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    with _lock:
        gone = [k for k, w in _waits.items() if abandoned(w, now)]
        return [_waits.pop(k) for k in gone]


def cached_code(w: dict, now: float | None = None) -> str:
    now = time.time() if now is None else now
    return w.get("code", "") if w.get("code") and now - w.get("code_at", 0) < CODE_TTL_S else ""


def drop_wait(bid: str, run: str, name: str, selector: str) -> None:
    with _lock:
        _waits.pop((bid or "", run or "", name or "", selector or ""), None)



class NoTLS(Exception):
    """The server offers no STARTTLS (or refused it): never read without TLS."""


def _context() -> ssl.SSLContext:
    """The certificate check both modes use (imaplib's own default context does NOT verify)."""
    return ssl.create_default_context()


class _PinnedTLS(imaplib.IMAP4_SSL):
    """Implicit TLS to `ip`, the certificate checked against `host` (self.host stays the name)."""

    def __init__(self, host: str, ip: str, port: int, timeout: float, ctx: ssl.SSLContext):
        self._pin_ip = ip
        super().__init__(host, port, ssl_context=ctx, timeout=timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._pin_ip, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


class _PinnedPlain(imaplib.IMAP4):
    """A connection to `ip` that STARTTLS turns into TLS checked against `host` (IMAP4.starttls uses self.host)."""

    def __init__(self, host: str, ip: str, port: int, timeout: float):
        self._pin_ip = ip
        super().__init__(host, port, timeout)

    def _create_socket(self, timeout):
        return socket.create_connection((self._pin_ip, self.port), timeout)


def _open(host: str, ip: str, port: int, security: str, timeout: float) -> imaplib.IMAP4:
    """The one network seam (tests replace it): an IMAP connection to `ip` (the address checked) with TLS verified against `host`."""
    if security == "tls":
        return _PinnedTLS(host, ip, port, timeout, _context())
    if security != "starttls":
        raise NoTLS("plaintext")
    conn = _PinnedPlain(host, ip, port, timeout)
    try:
        if "STARTTLS" not in conn.capabilities:
            raise NoTLS("no STARTTLS")
        try:
            conn.starttls(_context())
        except imaplib.IMAP4.error as e:
            raise NoTLS("STARTTLS refused") from e
    except BaseException:
        try:
            conn.shutdown()
        except OSError:
            pass
        raise
    return conn


def _conn_error(e: BaseException) -> str:
    if isinstance(e, (NoTLS, ssl.SSLError, ssl.CertificateError)):
        return "tls"
    return "unreachable"


def _pin(host: str) -> tuple[str, str]:
    from . import websearch
    if host == "localhost" or host.endswith(".localhost"):
        return "", "private_host"
    try:
        addrs = [ipaddress.ip_address(a) for a in websearch._addresses(host)]
    except (OSError, ValueError, UnicodeError):
        return "", "unreachable"
    if not addrs:
        return "", "unreachable"
    if any(websearch._private_ip(a) for a in addrs):
        return "", "private_host"
    return str(addrs[0]), ""


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _connect(sp: dict, user: str, password: str) -> tuple[imaplib.IMAP4 | None, str]:
    if any(c in (user or "") + (password or "") for c in "\r\n\0") or not user or not password:
        return None, "login_refused"
    ip, err = _pin(sp["host"])
    if err:
        return None, err
    try:
        conn = _open(sp["host"], ip, sp["port"], sp["security"], IMAP_TIMEOUT_S)
    except Exception as e:
        return None, _conn_error(e)
    try:
        try:
            conn.login(_quote(user), password)
        except (imaplib.IMAP4.abort, OSError) as e:
            raise _Gone(_conn_error(e)) from None
        except (imaplib.IMAP4.error, UnicodeError):
            raise _Gone("login_refused") from None
        try:
            typ, _ = conn.select(_quote(sp["folder"]), readonly=True)
        except (imaplib.IMAP4.abort, OSError) as e:
            raise _Gone(_conn_error(e)) from None
        except imaplib.IMAP4.error:
            raise _Gone("no_folder") from None
        if typ != "OK":
            raise _Gone("no_folder")
        return conn, ""
    except _Gone as g:
        _logout(conn)
        return None, g.code


class _Gone(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _logout(conn: Any) -> None:
    try:
        conn.logout()
    except Exception:
        try:
            conn.shutdown()
        except Exception:
            pass


def try_login(spec: Any, user: str, password: str) -> dict:
    """The Vault's Test: one LOGIN + EXAMINE, no search → {ok: True} or {error}."""
    try:
        sp = normalize(spec)
    except ValueError:
        return {"error": "unreachable"}
    if sp["source"] != "imap":
        from .bot import google
        return {"ok": True} if google.can_read() else {"error": "gmail_off"}
    conn, err = _connect(sp, user, password)
    if conn is None:
        return {"error": err}
    _logout(conn)
    return {"ok": True}



def _since_date(t: float) -> str:
    """IMAP's SINCE date (a day earlier: SINCE has no time and the server's zone is unknown; the time is checked locally)."""
    g = time.gmtime(max(0.0, t - 86400))
    return f"{g.tm_mday}-{_MONTHS[g.tm_mon - 1]}-{g.tm_year}"


def _uids(data: Any) -> list[int]:
    out: list[int] = []
    for chunk in data or []:
        if isinstance(chunk, bytes):
            out += [int(x) for x in chunk.split() if x.isdigit()]
    return sorted(set(out))


def _records(data: Any) -> list[tuple[bytes, bytes]]:
    """A FETCH answer → [(its non-literal text, its literal)] (a UID may follow the literal: both joined)."""
    recs: list[list[bytes]] = []
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            recs.append([bytes(item[0] or b""), bytes(item[1] or b"")])
        elif isinstance(item, bytes) and recs:
            recs[-1][0] += b" " + item
    return [(m, lit) for m, lit in recs]


def _meta_uid(meta: bytes) -> int | None:
    m = re.search(rb"\bUID (\d+)", meta)
    return int(m.group(1)) if m else None


def _meta_time(meta: bytes) -> float | None:
    try:
        t = imaplib.Internaldate2tuple(meta)
    except (ValueError, OverflowError):
        return None
    return time.mktime(t) if t else None


def _meta_size(meta: bytes) -> int:
    m = re.search(rb"\bRFC822\.SIZE (\d+)", meta)
    return int(m.group(1)) if m else 0


def _headers(raw: bytes) -> Message:
    return email.message_from_bytes(raw, policy=email.policy.default)


def _hget(msg: Message, name: str) -> str:
    try:
        v = msg.get(name)
        return " ".join(str(v).split()) if v is not None else ""
    except Exception:
        return ""


def _hall(msg: Message, name: str) -> list[str]:
    try:
        return [" ".join(str(v).split()) for v in (msg.get_all(name) or [])]
    except Exception:
        return []


def _auth_results(msg: Message) -> list[str] | None:
    out: list[str] = []
    try:
        for k, v in msg.raw_items():
            n = str(k).strip().lower()
            if n == "authentication-results":
                out.append(" ".join(str(v).split()))
            elif n == "received":
                out.append(RECEIVED_MARK)
    except Exception:
        return None
    return out


def _addressed_to(msg: Message, rcpts: list[str]) -> bool:
    vals = _hall(msg, "To") + _hall(msg, "Delivered-To") + _hall(msg, "X-Original-To")
    return any(a.strip().lower() in rcpts for _n, a in email.utils.getaddresses(vals))


def _from_domain(msg: Message) -> str:
    return _domain(email.utils.parseaddr(_hget(msg, "From"))[1])


_QMARK = "\x01{}\x02"


def _ar_quoted(s: str, i: int) -> tuple[int, str] | None:
    j, n, buf = i + 1, len(s), []
    while j < n and s[j] != '"':
        if s[j] == "\\" and j + 1 < n:
            j += 1
        buf.append(s[j])
        j += 1
    if j >= n:
        return None
    return j + 1, "".join(buf)


def _ar_tokens(s: str) -> tuple[str, list[str]] | None:
    out: list[str] = []
    quoted: list[str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            q = _ar_quoted(s, i)
            if q is None:
                return None
            out.append(_QMARK.format(len(quoted)))
            quoted.append(q[1])
            i = q[0]
        elif c == "(":
            depth, j = 1, i + 1
            while j < n and depth:
                if s[j] == '"':
                    q = _ar_quoted(s, j)
                    if q is None:
                        return None
                    j = q[0]
                    continue
                if s[j] == "\\":
                    j += 1
                elif s[j] == "(":
                    depth += 1
                elif s[j] == ")":
                    depth -= 1
                j += 1
            if depth:
                return None
            out.append(" ")
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out), quoted


def _ar_value(v: str, quoted: list[str]) -> str:
    m = re.fullmatch(r"\x01(\d+)\x02", v)
    if m:
        return quoted[int(m.group(1))]
    return re.sub(r"\x01\d+\x02", "q", v)


def _site_mode(sp: dict) -> bool:
    want = (sp.get("authserv_id") or "").lower()
    p = preset_for(sp.get("host"))
    return bool(want and p and p.get("authserv_site") and p["authserv_id"] == want)


def _authserv_ok(ident: str, sp: dict) -> bool:
    want = (sp.get("authserv_id") or "").lower()
    if not ident or not want:
        return False
    if ident == want:
        return True
    return _site_mode(sp) and browser.same_site(ident, want)


_CHECKED = ("dmarc", "dkim", "spf")
SPLIT_IDS = {"icloud.com": {"bimi.icloud.com": "", "arc.icloud.com": "", "dmarc.icloud.com": "dmarc",
                            "dkim-verifier.icloud.com": "dkim", "spf.icloud.com": "spf"}}
_DMARC_FAILED = ("fail", "quarantine", "reject")


def verdict(results: list[str] | None, sp: dict, site_: str, from_dom: str, *, link: bool = False) -> bool | None:
    if results is None:
        return None
    site_mode = _site_mode(sp)
    split = SPLIT_IDS.get((sp.get("authserv_id") or "").lower()) if site_mode else None
    block: list[tuple[str, tuple[str, list[str]] | None]] = []
    seen: set[str] = set()
    order = list(split or ())
    last = -1
    more_dkim: list[tuple[str, tuple[str, list[str]] | None]] = []
    for h in results:
        if h == RECEIVED_MARK:
            if block:
                break
            continue
        tok = _ar_tokens(h)
        head, _, rest = (tok[0] if tok else h).partition(";")
        ident = (head.split() or [""])[0].strip().lower().rstrip(".")
        parsed = (rest, tok[1]) if tok else None
        if split is not None and _authserv_ok(ident, sp):
            if ident in split and ident in seen and split[ident] == "dkim" and order.index(ident) == last:
                more_dkim.append(("dkim", parsed))
                continue
            if ident not in split or ident in seen or order.index(ident) <= last:
                if block:
                    break
                continue
            seen.add(ident)
            last = order.index(ident)
            block.append((split[ident], parsed))
            if last == len(order) - 1:
                block.extend(more_dkim)
                break
        elif split is None and _authserv_ok(ident, sp):
            block.append(("*", parsed))
            break
        elif block:
            break
    if not block:
        return False
    if any(parsed is None for _allowed, parsed in block):
        return None
    decided: dict[str, list[tuple[str, dict]]] = {}
    for allowed, (rest, quoted) in block:
        here: dict[str, list[tuple[str, dict]]] = {}
        for res in rest.split(";"):
            m = re.match(r"\s*([a-z0-9_-]+)\s*=\s*([a-z0-9_-]+)", res, re.I)
            meth = m.group(1).lower() if m else ""
            if meth not in _CHECKED or (meth in decided and not allowed == meth == "dkim"):
                continue
            if allowed != "*" and meth != allowed:
                continue
            props = {k.lower(): _ar_value(v, quoted) for k, v in
                     re.findall(r"([a-z]+\.[a-z0-9_-]+)\s*=\s*([^\s;]+)", res[m.end():], re.I)}
            here.setdefault(meth, []).append((m.group(2).lower(), props))
        for meth, found in here.items():
            decided.setdefault(meth, []).extend(found)
    if any(result in _DMARC_FAILED and _on(props.get("header.from"), site_)
           for result, props in decided.get("dmarc", [])):
        return None
    spf_only = False
    for method, found in decided.items():
        for result, props in found:
            if result != "pass":
                continue
            if method == "dmarc" and _on(props.get("header.from"), site_):
                return True
            if method == "dkim" and (_on(props.get("header.d"), site_) or
                                     ("@" in props.get("header.i", "") and _on(props.get("header.i"), site_))):
                return True
            if method == "spf" and _on(props.get("smtp.mailfrom"), site_) and _on(from_dom, site_):
                if not link:
                    return True
                spf_only = True
    return False if spf_only else None


def _result(counts: dict, **kw: Any) -> dict:
    return {**kw, "skipped_sender": counts["skipped_sender"], "skipped_auth": counts["skipped_auth"]}


def _worst(errors: list[str]) -> str:
    for e in ("two_mails", "ambiguous", "not_signin", "not_signup", "link_unverified", "link_elsewhere", "no_code"):
        if e in errors:
            return e
    return "no_mail"


def fetch(spec: Any, user: str, password: str, *, sender_site: str, to: str | list[str], since: float,
          want: str = "code", name: str = "", site: str | None = None, final: bool = False,
          started: float | None = None, mode: str = "signin", senders: list | tuple | set | None = None,
          names: list | tuple | None = None, asked: bool = False, like: str = "") -> dict:
    if want not in ("code", "link"):
        raise ValueError("want is code or link")
    if mode not in ("signin", "signup"):
        raise ValueError("mode is signin or signup")
    sp = normalize(spec)
    if sp["source"] == "hyperc_gmail":
        got = fetch_gmail(sender_site, to, since, want, name=name, site=site, started=started, mode=mode, asked=asked, like=like)
        return {**got, "others": []} if mode == "signup" and got.get("error") else got
    counts = {"skipped_sender": 0, "skipped_auth": 0}
    site_, err = _sender(sender_site, want)
    if err:
        return _result(counts, error=err)
    rcpt = _recipients(to)
    link_site = browser.site(_hostname(site) or site_) if site else site_
    if mode == "signup":
        since = int(since)
    box = name or box_id(sp, user)
    conn, err = _connect(sp, user, password)
    if conn is None:
        return _result(counts, error=err)
    try:
        got = _fetch(conn, sp, counts, site_=site_, rcpt=rcpt, since=float(since), want=want, box=box,
                     link_site=link_site, final=final, started=started, mode=mode, asked=asked, like=like)
        if mode == "signup" and got.get("error") in ("no_mail", "no_code"):
            got = _fetch_others(conn, sp, got, site_=site_, rcpt=rcpt, since=float(since), want=want, box=box,
                                user=user, senders=senders, names=names, asked=asked, like=like)
        return got
    except (imaplib.IMAP4.error, OSError, ssl.SSLError) as e:
        return _result(counts, error=_conn_error(e))
    finally:
        _logout(conn)


def _fetch(conn: imaplib.IMAP4, sp: dict, counts: dict, *, site_: str, rcpt: list[str], since: float, want: str, box: str,
           link_site: str, final: bool, started: float | None = None, mode: str = "signin", asked: bool = False, like: str = "") -> dict:
    typ, data = conn.uid("SEARCH", None, "SINCE", _since_date(since), "FROM", _quote(site_))
    hits = _uids(data) if typ == "OK" else []
    newest = hits[-SCAN_MAX:]
    errors: list[str] = []
    other_coded = 0
    kept: list[dict] = []
    if newest:
        typ, data = conn.uid("FETCH", ",".join(str(u) for u in newest),
                             f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])")
        recs = []
        for meta, lit in _records(data if typ == "OK" else []):
            uid = _meta_uid(meta)
            if uid is not None:
                recs.append((uid, meta, lit))
        for uid, meta, lit in sorted(recs, key=lambda r: -r[0]):
            at = _meta_time(meta)
            if at is None or at < since or _meta_size(meta) > BODY_MAX:
                continue
            msg = _headers(lit)
            from_dom = _from_domain(msg)
            if not _on(from_dom, site_):
                if CODE_WORD_RE.search(_hget(msg, "Subject")):
                    other_coded += 1
                continue
            if not _addressed_to(msg, rcpt):
                continue
            mid = _hget(msg, "Message-ID") or f"<uid-{uid}@{sp['host']}/{sp['folder']}>"
            if used(box, mid):
                continue
            if PURPOSE_RE.search(_hget(msg, "Subject")):
                errors.append("not_signin")
                continue
            ok = verdict(_auth_results(msg), sp, site_, from_dom, link=want == "link")
            if ok is None:
                counts["skipped_auth"] += 1
                continue
            if not ok and want == "link":
                errors.append("link_unverified")
                continue
            kept.append({"uid": uid, "message_id": mid, "at": at, "verified": bool(ok)})
    links: dict[str, dict] = {}
    unclear = False
    for k in kept[:BODIES_MAX]:
        typ, data = conn.uid("FETCH", str(k["uid"]), "(BODY.PEEK[])")
        recs = _records(data if typ == "OK" else [])
        if not recs:
            errors.append("no_code")
            continue
        msg = email.message_from_bytes(recs[0][1], policy=email.policy.default)
        got = extract_code(msg, mode=mode, asked=asked, like=like) if want == "code" else \
            extract_link(msg, link_site, mode=mode, asked=asked)
        value = got.get(want)
        if value and want == "code":
            return _result(counts, code=value, message_id=k["message_id"], received_at=k["at"],
                           verified=k["verified"])
        if value:
            links.setdefault(value, k)
            continue
        errors.append(got.get("error") or "no_code")
        if got.get("error") == "ambiguous" and want == "link":
            unclear = True
        if got.get("error") == "ambiguous" and (started is None or k["at"] >= started):
            break
    if links and (unclear or len(links) > 1):
        return _result(counts, error="two_mails")
    if links:
        value, k = next(iter(links.items()))
        return _result(counts, link=value, message_id=k["message_id"], received_at=k["at"], verified=k["verified"])
    if final:
        counts["skipped_sender"] = other_coded + _count_other_senders(conn, site_=site_, since=since, seen=set(hits))
    if kept and not errors:
        errors.append("no_code")
    return _result(counts, error=_worst(errors))


def _count_other_senders(conn: imaplib.IMAP4, *, site_: str, since: float, seen: set[int]) -> int:
    """At the deadline only: how many code-like mails came from another site since `since` (no header kept)."""
    typ, data = conn.uid("SEARCH", None, "SINCE", _since_date(since))
    rest = [u for u in (_uids(data) if typ == "OK" else []) if u not in seen][-SCAN_MAX:]
    if not rest:
        return 0
    typ, data = conn.uid("FETCH", ",".join(str(u) for u in rest),
                         "(UID INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
    n = 0
    for meta, lit in _records(data if typ == "OK" else []):
        at = _meta_time(meta)
        if at is None or at < since:
            continue
        msg = _headers(lit)
        if CODE_WORD_RE.search(_hget(msg, "Subject")) and not _on(_from_domain(msg), site_):
            n += 1
    return n


def never_offered(dom: Any, site_: str, own: Any = ()) -> bool:
    from . import phonebox
    s = browser.site(_domain(dom))
    if not s or s in PUBLIC_MAIL or s in SHARED_SENDERS or s in OUTLOOK_DOMAINS or s in MAIL_PROVIDERS or \
            browser.payment_host(_domain(dom)) or browser.payment_host(s):
        return True
    if s in {browser.site(_domain(a)) for a in own if a}:
        return True
    return s in phonebox.other_sites(site_) or phonebox.known_company(s, site_)


def _names_site(msg: Message, name: str, code: str, site_: str, names: Any) -> bool:
    """Whether a confirmed sender's code mail is about the site (phonebox.who_named): its From name, its Subject and what stands at the code — its sentence and the two before it — say so."""
    from . import phonebox
    srcs = _sources(msg)
    near = [f"{name}:" if name else "", srcs[0]["text"]]
    for src in srcs[1:]:
        text = src["text"]
        for s, _e, v in _candidates(text):
            if v != code:
                continue
            lo, hi = max(0, s - PURPOSE_WINDOW), min(len(text), s + PURPOSE_WINDOW)
            cuts = [lo, *(m.end() for m in _SENTENCE_END_RE.finditer(text, lo, hi)), hi]
            told = [(a, text[a:b]) for a, b in zip(cuts, cuts[1:]) if text[a:b].strip()]
            at = max((i for i, (a, _x) in enumerate(told) if a <= s), default=0)
            near += [x.strip() for _a, x in told[max(0, at - 2):at + 1]]
    who = phonebox.who_named("\n".join(near), site_, names or ())[0]
    return (who or phonebox.who_named("\n".join(x["text"][:phonebox.MAIL_CHARS_MAX] for x in srcs), site_,
                                      names or ())[0]) == "site"


def _fetch_others(conn: imaplib.IMAP4, sp: dict, out: dict, *, site_: str, rcpt: list[str], since: float, want: str,
                  box: str, user: str, senders: Any, names: Any, asked: bool = False, like: str = "") -> dict:
    from . import phonebox
    yes = {browser.site(_domain(s)) for s in (senders or []) if s}
    typ, data = conn.uid("SEARCH", None, "SINCE", _since_date(since))
    rest = (_uids(data) if typ == "OK" else [])[-SIGNUP_SCAN:]
    recs = []
    if rest:
        typ, data = conn.uid("FETCH", ",".join(str(u) for u in rest),
                             f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])")
        for meta, lit in _records(data if typ == "OK" else []):
            uid = _meta_uid(meta)
            if uid is not None:
                recs.append((uid, meta, lit))
    others: dict[str, dict] = {}
    kept: list[dict] = []
    for uid, meta, lit in sorted(recs, key=lambda r: -r[0]):
        at = _meta_time(meta)
        if at is None or at < since or _meta_size(meta) > BODY_MAX:
            continue
        msg = _headers(lit)
        dom = _from_domain(msg)
        s = browser.site(dom)
        subject = _hget(msg, "Subject")
        if not s or _on(dom, site_) or not _addressed_to(msg, rcpt) or PURPOSE_RE.search(subject):
            continue
        mid = _hget(msg, "Message-ID") or f"<uid-{uid}@{sp['host']}/{sp['folder']}>"
        if used(box, mid) or never_offered(s, site_, [user, *rcpt]) or \
                verdict(_auth_results(msg), sp, s, dom) is not True:
            continue
        name = email.utils.parseaddr(_hget(msg, "From"))[0]
        if s in yes:
            kept.append({"uid": uid, "message_id": mid, "at": at, "site": s, "name": name})
        elif CODE_WORD_RE.search(subject) or SIGNUP_WORD_RE.search(subject) or \
                phonebox.who_named(f"{name}:\n{subject}", site_, names or ())[0] == "site":
            others.setdefault(s, {"site": s, "name": phonebox.plain(name, 60), "at": at})
    if want == "code":
        for k in kept[:BODIES_MAX]:
            typ, data = conn.uid("FETCH", str(k["uid"]), "(BODY.PEEK[])")
            recs_ = _records(data if typ == "OK" else [])
            if not recs_:
                continue
            msg = email.message_from_bytes(recs_[0][1], policy=email.policy.default)
            got = extract_code(msg, mode="signup", asked=asked, like=like)
            if got.get("code") and not _names_site(msg, k["name"], got["code"], site_, names):
                out = {**out, "error": "not_named"}
                continue
            if got.get("code"):
                return {**{x: out.get(x, 0) for x in ("skipped_sender", "skipped_auth")}, "code": got["code"],
                        "message_id": k["message_id"], "received_at": k["at"], "verified": True, "sender": k["site"]}
            out = {**out, "error": _worst([got.get("error") or "no_code"])}
    return {**out, "others": list(others.values())[:OTHERS_MAX]}



def _mail_time(v: Any) -> float | None:
    try:
        d = email.utils.parsedate_to_datetime(str(v or ""))
    except (TypeError, ValueError, IndexError):
        return None
    if d is None:
        return None
    if d.tzinfo is None:
        return None
    return d.timestamp()


def _gmail_message(m: dict) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = " ".join(str(m.get("subject") or "").split())
    msg.set_content(str(m.get("text") or ""))
    return msg


def fetch_gmail(sender_site: str, to: str | list[str], since: float, want: str = "code", *, name: str = "",
                site: str | None = None, started: float | None = None, mode: str = "signin", asked: bool = False,
                like: str = "") -> dict:
    """The `hyperc_gmail` source: the hub's Gmail connector (bot.google search/read: no headers, no HTML)."""
    counts = {"skipped_sender": 0, "skipped_auth": 0}
    site_, err = _sender(sender_site, want)
    if err:
        return _result(counts, error=err)
    rcpt = _recipients(to)
    if want == "link":
        return _result(counts, error="link_unverified")
    from .bot import google
    if not google.can_read():
        return _result(counts, error="gmail_off")
    since = float(since)
    to_q = f"to:{rcpt[0]}" if len(rcpt) == 1 else "{" + " ".join(f"to:{a}" for a in rcpt) + "}"
    r = google.search(f"from:{site_} {to_q} after:{int(since)}", 5)
    if r.get("error"):
        return _result(counts, error=GMAIL_ERRORS.get(str(r["error"]), "unreachable"))
    rows = []
    for m in r.get("messages") or []:
        t = _mail_time(m.get("date"))
        if t is not None and t >= since:
            rows.append((t, m))
    rows.sort(key=lambda x: -x[0])
    box = name or "hyperc_gmail"
    errors: list[str] = []
    reads = 0
    for t, m in rows:
        if reads >= BODIES_MAX:
            break
        if not _on(email.utils.parseaddr(str(m.get("from") or ""))[1], site_):
            continue
        if not set(rcpt) & {a.strip().lower() for _n, a in email.utils.getaddresses([str(m.get("to") or "")])}:
            continue
        mid = f"gmail:{m.get('id')}"
        if used(box, mid):
            continue
        if PURPOSE_RE.search(str(m.get("subject") or "")):
            errors.append("not_signin")
            continue
        reads += 1
        got = google.read(str(m.get("id") or ""))
        if got.get("error"):
            return _result(counts, error=GMAIL_ERRORS.get(str(got["error"]), "unreachable"))
        full = got.get("message") or {}
        if not _on(email.utils.parseaddr(str(full.get("from") or ""))[1], site_) or \
                PURPOSE_RE.search(str(full.get("subject") or "")):
            errors.append("not_signin")
            continue
        res = extract_code(_gmail_message(full), mode=mode, asked=asked, like=like)
        if res.get("code"):
            return _result(counts, code=res["code"], message_id=mid, received_at=t, verified=False)
        errors.append(res.get("error") or "no_code")
        if res.get("error") == "ambiguous" and (started is None or t >= started):
            break
    return _result(counts, error=_worst(errors))



_BLOCK = {"p", "div", "br", "tr", "td", "th", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4", "h5", "h6",
          "section", "header", "footer", "center", "blockquote", "hr"}


class _HtmlText(HTMLParser):
    """HTML → text without <style>/<script>; each <a href> kept as (href, anchor text, its offset in the text)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.n = 0
        self.skip = 0
        self.links: list[tuple[str, str, int]] = []
        self._a: list | None = None

    def _put(self, s: str) -> None:
        self.parts.append(s)
        self.n += len(s)

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.skip += 1
            return
        if tag in _BLOCK:
            self._put("\n")
        if tag == "a":
            self._a = [dict(attrs).get("href") or "", self.n, []]

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.skip = max(0, self.skip - 1)
            return
        if tag == "a" and self._a is not None:
            href, at, txt = self._a
            self.links.append((href.strip(), " ".join("".join(txt).split()), at))
            self._a = None
        if tag in _BLOCK:
            self._put("\n")

    def handle_data(self, data):
        if self.skip:
            return
        self._put(data)
        if self._a is not None:
            self._a[2].append(data)

    def text(self) -> str:
        return "".join(self.parts)


_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.I)
_URLISH_RE = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"']+|[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")


def _plain_links(text: str) -> list[tuple[str, str, int]]:
    return [(m.group(0).rstrip(".,;:!?"), "", m.start()) for m in _URL_RE.finditer(text)]


def _sources(msg: Message) -> list[dict]:
    """The Subject, then text/plain parts, then text/html parts as text: [{text, links: [(url, anchor, pos)]}]."""
    subj = _hget(msg, "Subject")
    out = [{"text": subj, "links": _plain_links(subj)}]
    plain: list[dict] = []
    html: list[dict] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        if (part.get_content_disposition() or "") == "attachment":
            continue
        try:
            body = part.get_content()
        except Exception:
            raw = part.get_payload(decode=True) or b""
            body = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if not isinstance(body, str):
            continue
        body = body[:BODY_MAX]
        if ctype == "text/plain":
            plain.append({"text": body, "links": _plain_links(body)})
        else:
            p = _HtmlText()
            try:
                p.feed(body)
                p.close()
            except Exception:
                pass
            text = p.text()
            hrefs = list(p.links)
            known = {h for h, _a, _p in hrefs}
            hrefs += [x for x in _plain_links(text) if x[0] not in known]
            html.append({"text": text, "links": hrefs})
    return out + plain + html


def _candidates(text: str) -> list[tuple[int, int, str]]:
    """Code candidates (start, end, value) in `text`, after the drop rules."""
    found: list[tuple[int, int, str]] = []
    for m in re.finditer(r"(?<![A-Za-z0-9-])G-(\d{6})(?!\d)", text):
        found.append((m.start(), m.end(), m.group(1)))
    for m in re.finditer(r"(?<![\d])(\d{3})[ -](\d{3})(?![\d])", text):
        if re.search(r"\d[ -]$", text[max(0, m.start() - 2):m.start()]) or re.match(r"[ -]\d", text[m.end():]):
            continue
        found.append((m.start(), m.end(), m.group(1) + m.group(2)))
    for m in re.finditer(r"(?<![A-Za-z0-9])\d{4,8}(?![A-Za-z0-9])", text):
        found.append((m.start(), m.end(), m.group(0)))
    for m in re.finditer(r"(?<![A-Za-z0-9])(?=[A-Z0-9]{0,7}\d)(?=[A-Z0-9]{0,7}[A-Z])[A-Z0-9]{6,8}(?![A-Za-z0-9])",
                         text):
        found.append((m.start(), m.end(), m.group(0)))
    urlish = [(m.start(), m.end()) for m in _URLISH_RE.finditer(text)]
    keep: list[tuple[int, int, str]] = []
    for s, e, v in sorted(found, key=lambda c: (c[0], -(c[1] - c[0]))):
        if any(s < ke and ks < e for ks, ke, _v in keep):
            continue
        if any(us <= s and e <= ue for us, ue in urlish):
            continue
        if re.fullmatch(r"(19|20)\d\d", text[s:e]):
            continue
        before = text[max(0, s - 2):s]
        after = text[e:e + 2]
        if re.search(r"[$€£%]\s?$", before) or re.match(r"\s?[$€£%]", after):
            continue
        if re.search(r"\d[/:.,]$", before) or re.match(r"[/:.,]\d", after) or \
                re.search(r"\d-$", before) or re.match(r"-\d", after):
            continue
        keep.append((s, e, v))
    return keep


def shape(text: Any) -> str:
    s = " ".join(str(text or "").split()).upper()
    if s and not LIKE_RE.fullmatch(s):
        raise ValueError(words("bad_like"))
    return s


def _shaped(text: str, like: str) -> list[tuple[int, int, str]]:
    """What in `text` has the shape `like` (LIKE_RE), as whole words and as it is written: small letters only in a code that has digits as well, so that a shape of letters alone never takes an ordinary word."""
    letter = "A-Za-z" if "9" in like or "X" in like else "A-Z"
    rx = "".join({"A": f"[{letter}]", "9": r"\d", "X": f"[{letter}0-9]", " ": r"[ \u00a0]", "-": r"[-\u2010-\u2013]"}[c]
                 for c in like)
    urlish = [(m.start(), m.end()) for m in _URLISH_RE.finditer(text)]
    return [(m.start(), m.end(), re.sub(r"[\u2010-\u2013]", "-", m[0]).replace("\u00a0", " "))
            for m in re.finditer(rf"(?<![A-Za-z0-9$€£/.,:-]){rx}(?![A-Za-z0-9%€$£/:-])(?![.,]\d)", text)
            if not any(us <= m.start() and m.end() <= ue for us, ue in urlish) and
            ("X" not in like or re.search(r"\d", m[0]) or m[0].isupper())]


PURPOSE_WINDOW = 300


def _advice_purpose(seg: str) -> bool:
    if MONEY_RE.search(_PROTECT_RE.sub(" ", seg)):
        return True
    r = _REMEDY_RE.search(seg)
    stop = r.start() if r else len(seg)
    return any(PURPOSE_RE.search(m.group(1)) or MONEY_RE.search(m.group(1)) for m in _ASKED_RE.finditer(seg, 0, stop))


def _near_purpose(text: str, s: int, e: int, intro: int | None = None, mode: str = "signin") -> bool:
    lo, hi = max(0, s - PURPOSE_WINDOW), min(len(text), e + PURPOSE_WINDOW)
    first = s if intro is None else min(s, intro)
    start = lo
    asked = False
    cuts = [m.end() for m in _SENTENCE_END_RE.finditer(text, lo, hi)]
    for end in cuts + ([hi] if not cuts or cuts[-1] < hi else []):
        seg = text[start:end]
        if not seg.strip():
            start = end
            continue
        advice = asked or bool(ADVICE_RE.search(seg))
        own = start < e and end > first
        said = _SIGNUP_LOOSE_RE.sub(" ", seg) if mode == "signup" and not own else seg
        hit = PURPOSE_RE.search(said) or \
            mode == "signup" and (SIGNUP_NEVER_RE.search(said) or own and SIGNUP_OWN_RE.search(said))
        if hit and (own or not advice or _advice_purpose(said)):
            return True
        asked = bool(ADVICE_RE.search(seg)) and seg.rstrip().endswith("?")
        start = end
    return False


def _signup_use(srcs: list[dict], spots: list[tuple[int, int, int]], asked: bool) -> str:
    subject = srcs[0]["text"]
    if SIGNUP_NEVER_RE.search(subject) or SIGNUP_OWN_RE.search(subject):
        return "not_signin"
    at = {i for i, _s, _e in spots}
    near = [srcs[i]["text"][max(0, s - PURPOSE_WINDOW):e + PURPOSE_WINDOW] for i, s, e in spots if i]
    near += [src["text"].lstrip()[:PURPOSE_WINDOW] for i, src in enumerate(srcs) if i and i not in at]
    if SIGNUP_SAYS_RE.search(subject) or any(SIGNUP_SAYS_RE.search(" ".join(t.split())) for t in near):
        return ""
    if any(SIGNUP_OWN_RE.search(seg) for t in near for seg in _SENTENCE_END_RE.split(t) if not ADVICE_RE.search(seg)):
        return "not_signin"
    return "" if asked and not any(_LOGIN_SAYS_RE.search(t) for t in (subject, *near)) else "not_signup"


def extract_code(msg: Message, *, mode: str = "signin", asked: bool = False, like: str = "") -> dict:
    srcs = _sources(msg)
    if PURPOSE_RE.search(srcs[0]["text"]):
        return {"error": "not_signin"}
    per = [(src["text"], _shaped(src["text"], like) if like else _candidates(src["text"])) for src in srcs]
    chosen: tuple[int, int, int, str] | None = None
    intro: int | None = None
    for i, (text, cands) in enumerate(per):
        if not cands:
            continue
        for kw in CODE_WORD_RE.finditer(text):
            c = next((c for c in cands if kw.end() <= c[0] <= kw.end() + 80), None)
            if c:
                chosen = (i, c[0], c[1], c[2])
                intro = kw.start()
                break
        if chosen:
            break
    if chosen is None:
        six = {}
        for i, (text, cands) in enumerate(per):
            for s, e, v in cands:
                if (like or len(v) == 6 and v.isdigit()) and v not in six:
                    six[v] = (i, s, e, v)
        if len(six) == 1:
            chosen = next(iter(six.values()))
        elif any(cands for _t, cands in per):
            return {"error": "ambiguous"}
        else:
            return {"error": "no_code"}
    ci, s, e, v = chosen
    if _near_purpose(per[ci][0], s, e, intro, mode if mode == "signup" and ci else "signin"):
        return {"error": "not_signin"}
    if _body_purpose([p for i, p in enumerate(per) if i and i != ci], v, mode):
        return {"error": "not_signin"}
    if mode == "signup":
        why = _signup_use(srcs, [(i, a, b) for i, (_t, cands) in enumerate(per) for a, b, x in cands if x == v], asked)
        if why:
            return {"error": why}
    return {"code": v}


def _body_purpose(bodies: list[tuple[str, list]], v: str, mode: str = "signin") -> bool:
    for text, cands in bodies:
        at = [(s, e) for s, e, x in cands if x == v]
        if at:
            if any(_near_purpose(text, s, e, mode=mode) for s, e in at):
                return True
            continue
        head = text.lstrip()[:PURPOSE_WINDOW]
        if head and _near_purpose(head, 0, 0, mode=mode):
            return True
    return False


def _link_ok(url: str, site_: str) -> str:
    u = (url or "").strip()
    if "\\" in u or re.search(r"[\x00-\x20\x7f]", u):
        return ""
    try:
        p = urllib.parse.urlsplit(u)
        host = (p.hostname or "").lower()
    except ValueError:
        return ""
    if p.scheme.lower() != "https" or not host or p.username or p.password or _hostname(host) != host:
        return ""
    if not browser.same_site(host, site_) or browser.payment_host(host):
        return ""
    return u


def extract_link(msg: Message, site: str, *, mode: str = "signin", asked: bool = False) -> dict:
    signup = mode == "signup"
    site_ = browser.site(_hostname(site) or str(site or ""))
    srcs = _sources(msg)
    if PURPOSE_RE.search(srcs[0]["text"]):
        return {"error": "not_signin"}
    elsewhere = False
    qual: list[tuple[str, str, str, int]] = []
    seen: list[tuple[int, str, str, str, int]] = []
    for i, src in enumerate(srcs):
        for url, anchor, pos in src["links"]:
            u = _link_ok(url, site_)
            if not u:
                elsewhere = elsewhere or (signup and _confirms_elsewhere(url, anchor, src["text"], pos))
                continue
            seen.append((i, u, anchor, src["text"], pos))
            p = urllib.parse.urlsplit(u)
            if not (SIGNIN_WORD_RE.search(urllib.parse.unquote(p.path + "?" + p.query)) or
                    SIGNIN_WORD_RE.search(anchor) or (signup and _signup_link(u, anchor))):
                continue
            qual.append((u, anchor, src["text"], pos))
    if elsewhere and not any(_signup_link(u, anchor) for u, anchor, _t, _p in qual):
        return {"error": "link_elsewhere"}
    if not qual and _lets_in(msg, srcs):
        qual = _only_token([(u, anchor, text, pos) for _i, u, anchor, text, pos in seen])
        if not any(_says_in(srcs[0]["text"], text, pos, anchor, signup) for _u, anchor, text, pos in qual):
            qual = []
    if not qual:
        return {"error": "no_code"}
    bad = set()
    for _i, u, anchor, text, pos in seen:
        path = urllib.parse.unquote(urllib.parse.urlsplit(u).path)
        words_ = f"{re.sub(r'[-_/.]+', ' ', path)} {anchor}"
        if PURPOSE_RE.search(path) or PURPOSE_RE.search(anchor) or \
                signup and (SIGNUP_NEVER_RE.search(words_) or SIGNUP_OWN_RE.search(anchor)) or \
                _near_purpose(text, pos, pos + len(anchor), mode=mode):
            bad.add(u)
    usable = [q for q in qual if q[0] not in bad]
    if not usable:
        return {"error": "not_signin"}
    preferred = {u for u, anchor, text, pos in usable
                 if LINK_PREFER_RE.search(anchor) or LINK_PREFER_RE.search(text[max(0, pos - 80):pos])}
    if signup:
        preferred = {u for u, anchor, _t, _p in usable if _signup_link(u, anchor)} or preferred
    pool = preferred or {u for u, _a, _t, _p in usable}
    if len(pool) != 1:
        return {"error": "ambiguous"}
    link = next(iter(pool))
    has = {i for i, u, _a, _t, _p in seen if u == link}
    if _body_purpose([(src["text"], []) for i, src in enumerate(srcs) if i and i not in has], "", mode):
        return {"error": "not_signin"}
    if signup:
        why = _signup_use(srcs, [(i, pos, pos + len(anchor)) for i, u, anchor, _t, pos in seen if u == link], asked)
        if why:
            return {"error": why}
    return {"link": link}


_SHORT_RE = re.compile(r"(?i)\b\d{1,3}\s*(?:min(?:ute|uta|uut|uten|uter|utes|utos|uti|ut|uty)?s?\b|мин|分|분)|"
                       r"\b(?:works|valid|can be used|good)\s+(?:only\s+)?(?:once|one time)\b|\bone[- ]time\b|\bsingle[- ]use\b")


_WAY_IN_RE = re.compile(
    r"(?i)\b(?:way|let|lets|get|gets|come|key|walk|go|step)\b(?:\s+(?:you|your|me|back|straight|right))*\s+in(?:to|side)?\b|\bentrance\b|"
    r"\beingang\b|\beinlass\b|\bzugang\b|\brein(?:kommen)?\b|\bhinein|\bentr[ée]e?\b|\bacc[èe]s\b|\bentrada\b|\bacceso\b|\bacesso\b|\bingresso\b|"
    r"\baccesso\b|\btoegang\b|\bdost[ęe]p\b|\bwej[śs]cie\b")
_CHANGE_RE = re.compile(
    r"(?i)\b(?:mov(?:e|es|ed|ing)|chang\w*|switch\w*|replac\w*|updat\w*|merg\w*|link(?:ed|ing)|approv\w*|authori[sz]\w*|agree\w*|terms|"
    r"consent\w*|invit\w*|members?|owners?|partners?|team|staff|role|rights?|permission\w*|add(?:ed|ing)?|remov\w*|refund\w*|bid|offer)\b|"
    r"\bnew\s+(?:\w+\s+){0,2}(?:e-?mail|address|phone|number|owner|device)|\b(?:[äa]nder\w*|umzieh\w*|wechsel\w*|zustimm\w*|genehmig\w*|"
    r"einlad\w*|eingeladen|mitglied\w*|inhaber\w*|cambi\w*|modifi\w*|aprob\w*|invit\w*|miembro\w*|membre\w*|propi[eé]tari\w*|zmie[nń]\w*)\b|"
    r"\bneue[ns]?\s+(?:e-?mail|adresse|mailadresse|telefon\w*)")
_GIVES_RE = re.compile(
    r"(?i)[$€£₴₽¥]\s?\d|\d\s?(?:[$€£₴₽¥]|(?:usd|eur|gbp|chf|pln|cad|aud|btc|eth|usdt|euros?|dollars?)\b)|"
    r"\b(?:pay\w*|payouts?|withdraw\w*|transfer\w*|charg\w*|fees?|plans?|subscri\w*|upgrad\w*|trials?|buy\w*|purchas\w*|invoic\w*|bill(?:s|ing)?|"
    r"sell|contracts?|sign(?:ed|ature)|delet\w*|clos(?:e|ing)|grant\w*|allow\w*|authenticat\w*|connect\w*|integrat\w*|apps?|api|shar(?:e|ed|ing)|"
    r"wants?\s+to|would\s+like\s+to|asks?\s+(?:to|for)|access\s+(?:for|to\s+your)|on\s+your\s+behalf|in\s+your\s+name)\b|"
    r"\b(?:\w*zahl(?:en|t|ung\w*)|freigeb\w*|freigabe\w*|\w*[üu]berweis\w*|geb[üu]hr\w*|abo|abonn\w*|tarif\w*|kauf\w*|bestell\w*|rechnung\w*|verkauf\w*|darf|"
    r"d[üu]rfen|m[öo]chte|erlaub\w*|berechtig\w*|vollmacht\w*|vertrag\w*|k[üu]ndig\w*|l[öo]sch\w*|verkn[üu]pf\w*|verbind\w*|in\s+(?:ihrem|deinem)\s+namen|"
    r"zugang\s+f[üu]r\s+(?!(?:sie|dich|ihr\w*|dein\w*)\b))\b|"
    r"\b(?:pa[iy]e\w*|virement\w*|frais|achat\w*|achet\w*|command\w*|factur\w*|autori[sz]\w*|permet\w*|permit\w*|vend\w*|supprim\w*|contrat\w*|"
    r"en\s+votre\s+nom|souhaite|veut|pag[aou]\w*|transferenc\w*|retir\w*|cobr\w*|tarifa\w*|suscri\w*|assinatura\w*|compr[aoe]\w*|pedido\w*|elimin\w*|en\s+su\s+"
    r"nombre|em\s+seu\s+nome|quiere|quer|bonific\w*|addebit\w*|commission\w*|abbonam\w*|acquist\w*|ordin[ei]|fattur\w*|permett\w*|a\s+(?:suo|tuo)\s+nome|vuole|"
    r"\w*betal\w*|overmak\w*|overschrijv\w*|kosten|\w*ko(?:op|pen)|factu\w*|machtig\w*|toestem\w*|namens|wil|p[łl]a[tc]\w*|wyp[łl]a\w*|przelew\w*|op[łl]at\w*|"
    r"subskryp\w*|zakup\w*|zam[óo]wi\w*|faktur\w*|upowa[żz]n\w*|zezw\w*|sprzeda\w*|usu[nw]\w*|umow\w*|chce)\b")
_ELSE_RE = re.compile(
    r"(?i)\b(?:somebody|someone|anybody|anyone|another\s+person|jemand\w*|quelqu.un|alguien|algu[ée]m|qualcuno|iemand|kto[śs])\b|"
    r"\blet(?:s|ting)?\s+(?!(?:you|us|me)\b)\w+|\blass\w*\s+(?!(?:dich|uns|mich)\b)\w+|\blaiss\w*[\s-](?:l[ea]s?|entrer)\b|\bd[ée]jal[aeo]s?\b")
_IF_RE = re.compile(r"(?i)(?:^|(?<=[.!?\n]))\s*(?:if|when|wenn|falls|si|se|als|je[śs]li)\b[^.!?\n]*")


def _lets_in(msg: Message, srcs: list[dict]) -> bool:
    text = "\n".join(src["text"] for src in srcs)
    said = " ".join(re.sub(r"\w{1,20}://\S+", " ", text).split())
    own = {a.lower() for h in ("To", "Delivered-To", "X-Original-To") for a in _ANY_ADDR_RE.findall(_hget(msg, h))}
    froms = {browser.site(a.rsplit("@", 1)[1].lower()) for a in _ANY_ADDR_RE.findall(_hget(msg, "From"))}
    if any(a.lower() not in own and browser.site(a.rsplit("@", 1)[1].lower()) not in froms for a in _ANY_ADDR_RE.findall(said)):
        return False
    if any(c.isalpha() and ord(c) > 0x24F for c in said) or _ELSE_RE.search(_IF_RE.sub(" ", text)):
        return False
    return not (_CHANGE_RE.search(said) or _GIVES_RE.search(said) or PURPOSE_RE.search(said) or SIGNUP_NEVER_RE.search(said) or
                SIGNUP_OWN_RE.search(said))


def _says_in(subject: str, text: str, pos: int, anchor: str, signup: bool) -> bool:
    """The link's own sentence (the one before it, where the link stands alone), or the mail's subject, says that it lets the reader in; for a sign-up also that it confirms the new account or its address."""
    cuts = [0, *(m.end() for m in _SENTENCE_END_RE.finditer(text, 0, pos)), pos]
    before = [x for a, b in zip(cuts, cuts[1:]) if re.search(r"[^\W\d_]", x := text[a:b])]
    alone = not re.search(r"[^\W\d_]", text[cuts[-2]:pos])
    end = _SENTENCE_END_RE.search(text, pos + len(anchor))
    own = " ".join([*(before[-1:] if alone else [text[cuts[-2]:pos]]), text[pos:end.start() if end else len(text)]])
    own = " ".join(re.sub(r"\w{1,20}://\S+", " ", own).split())
    return bool(_WAY_IN_RE.search(own) or _WAY_IN_RE.search(subject) or signup and SIGNUP_SAYS_RE.search(own))


_ANY_ADDR_RE = re.compile(r"[\w.+%-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")


def _only_token(links: list[tuple[str, str, str, int]]) -> list[tuple[str, str, str, int]]:
    def token(u: str) -> bool:
        p = urllib.parse.urlsplit(u)
        parts = [*urllib.parse.unquote(p.path).split("/"), *(v for _k, v in urllib.parse.parse_qsl(p.query))]
        return any(re.fullmatch(r"[A-Za-z0-9_.~=-]{16,}", x) and re.search(r"\d", x) and re.search(r"[A-Za-z]", x) and
                   not re.search(r"[a-z]{3,}-[a-z]{3,}", x) for x in parts)
    if any(_NOT_SIGNUP_RE.search(f"{urllib.parse.urlsplit(u).path} {anchor}") for u, anchor, _t, _p in links):
        links = [x for x in links if not _NOT_SIGNUP_RE.search(f"{urllib.parse.urlsplit(x[0]).path} {x[1]}")]
    own = [x for x in links if token(x[0]) and _SHORT_RE.search(x[2])]
    return own if len({x[0] for x in own}) == 1 else []


def _signup_link(url: str, anchor: str) -> bool:
    """Whether a sign-up's link says it confirms the address (its path, query or words) — never an unsubscribe one."""
    p = urllib.parse.urlsplit(url)
    said = urllib.parse.unquote(p.path + "?" + p.query) + " " + anchor
    return bool(SIGNUP_WORD_RE.search(said)) and not _NOT_SIGNUP_RE.search(said)


def _confirms_elsewhere(url: str, anchor: str, text: str, pos: int) -> bool:
    said = anchor or text[max(0, pos - 80):pos]
    return bool(re.match(r"(?i)https?://", url or "")) and bool(SIGNUP_WORD_RE.search(said)) and \
        not _NOT_SIGNUP_RE.search(said) and not PURPOSE_RE.search(said) and not SIGNUP_NEVER_RE.search(said) and \
        not _near_purpose(text, pos, pos + len(anchor), mode="signup")
