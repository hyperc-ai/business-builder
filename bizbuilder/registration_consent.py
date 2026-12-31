from __future__ import annotations

import base64
import binascii
import hashlib
import math
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from typing import Any, Callable, Iterable

from fastapi import APIRouter, Body, HTTPException, Request

from . import app_access, browser, caller, checklist_tidy, config, db, events, identity, mailbox, member_tasks, phonebox
from . import psl, secretscan, task_views, vault
from . import registration_records as R

NEED, ASK = "register_need", "register_ask"
VERSION = 1
WAIT_S = 60
BOX_TTL_S, BOX_AGAIN_S = 600.0, 60.0
BOX_TRIES = 3
BOX_WAIT_S = 8.0
LOOK_S, JUST_S = 12.0, 60.0
BOXES_MAX = 200
QUESTIONS_MAX, QUESTION_MAX, OPTIONS_MAX, ANSWER_MAX = 20, 300, 60, 1000
NOTE_MAX, LABEL_MAX, URL_MAX = 300, 120, 2000
SETTLE_S = 0.4

USUAL = ("contact", "company", "terms", "mail")
SENSITIVE = ("tax", "birth", "ssn", "home")
PROTECTED = (*SENSITIVE, "documents")
STANDARD = ("full_name", "legal_name", "full_address")
PLACES = ("auto", "cloud", "member", "local")

WORDS: dict[str, Any] = {
    "offer": "Let the agent do this for me",
    "offer_tip": ("An agent opens the account for you: it fills in the sign-up form, reads the code and saves the login. "
                  "You first see what it will use."),
    "offer_quiet": "No account yet? Let the agent open one",
    "offer_change": "Change where or how the agent works",
    "offer_change_tip": ("Another browser, another address or other details. You see everything again before the agent starts, and "
                         "nothing happens before your yes."),
    "line_payment": "{host} is a payment service. An account there is yours to open: the agent never does it.",
    "line_bank": "A bank or payment account is yours to open: the agent never does it.",
    "line_government": "{host} is a government site. The agent never signs up or files anything there for you.",
    "line_market": "Robots may not sign up on {host}: open that account yourself.",
    "line_identity": ("This is an identity check on an account you have: open it in the browser and do it there."),
    "line_login": "You have a login for {site} already: “{name}” in Passwords & Keys.",
    "have_said": "Saved. If nothing else is left to do for this task, press “{button}”.",
    "have_done": ("This task is done", "Closes this task: you have the account it asks for"),
    "url_none": "Enter the address of the site's sign-up page.",
    "url_bad": "This is not the address of a website. Copy it from the browser's address bar.",
    "url_login": "This address holds a user name or a password. Enter it without them.",
    "url_port": "The agent opens ordinary web addresses only, without a port number.",
    "url_private": "This is the address of a computer, not of a public website.",
    "title": "Let the agent open this account",
    "sub": ("For “{name}”. The agent fills in the sign-up, saves the login and how to sign in, and asks you here for "
            "everything it lacks."),
    "sub_joined": "The agent is registering you at {site} already. This task joins that registration.",
    "ok": "Let the agent do it",
    "ok_joined": "Add this task to it",
    "mine": "I'll do it myself",
    "cancel": "Cancel",
    "have": "I already have an account here",
    "where": "The website",
    "by": {"robot": "Found by the robot on {day}", "member": "Entered by you", "partner": "From the partner's details",
           "vault": "From the request for this login"},
    "change": "Change",
    "change_url": "The address of the sign-up page, as your browser shows it",
    "change_ok": "Use this address",
    "warn_name": "This address does not look like {name}'s own. Check it.",
    "warn_none": "Nothing in this task shows that this is the right address. Check it.",
    "warn_form": "Check that this form is really from the company you want an account with.",
    "warn_letters": "This name uses letters that can look like others. Written plainly it is {ascii}. Check it.",
    "tick": "I checked: this is the right website",
    "form_note": ("This is a form somebody made on {name}. We cannot see who. The agent never enters tax numbers, birth "
                  "dates, ID numbers or documents there."),
    "uses": "What the agent uses and may agree to",
    "profile": "Your details", "mailbox": "Mailbox for the code", "phone": "Phone for text codes",
    "none_yet": "None saved yet", "not_chosen": "Ask me later", "choose": "Choose one",
    "lacks": "Still open: {what}. The agent asks you when the site needs it.",
    "lack": {"profile": "your details", "mailbox": "a mailbox for the code", "phone": "a phone for text codes"},
    "lack_which": {"mailbox": "which mailbox to use", "phone": "which phone to use"},
    "used_by": "{label} (used by {name})",
    "used_by_tip": "“{name}” may use it too once you confirm",
    "gmail": "HyperC Gmail",
    "item": {
        "contact": ("Your name, e-mail and phone", "Almost every site asks for them."),
        "company": ("Company name, address and register number", "Asked when a business signs up."),
        "terms": ("Accept the site's terms and privacy policy",
                  "Only terms of use, a seller or user agreement and a privacy policy. Never a contract with fees, a "
                  "guarantee or a tax form: those stay yours."),
        "mail": ("Read this site's mails and write to its support",
                 "Only mails about this registration. Letters with sensitive details always wait for you."),
        "tax": ("Tax numbers (EIN, VAT ID)", "Marketplaces and suppliers ask for them when a company sells or buys tax "
                                             "free."),
        "birth": ("Date of birth", "Asked where you will be paid, or must be an adult."),
        "ssn": ("Social Security number (US)", "Asked by US sites that pay you or check your identity."),
        "home": ("Home address, nationality and ID number", "Asked when the site checks the owner, not only the company."),
    },
    "doc_tip": {
        "id_front": "Asked when the site checks who you are.",
        "id_back": "Asked together with the front side.",
        "passport": "Asked instead of an ID card.",
        "company_registration": "Asked to show that the company exists.",
        "ein_letter": "Asked by US suppliers and marketplaces as proof of the EIN.",
        "proof_of_address": "A bill or a letter with your address on it.",
        "bank_statement": "Asked to show that the payout account is yours.",
        "other": "Anything else the site asks for. You see what it is first.",
    },
    "intro_sensitive": ("Leave these empty when you are not sure. The agent asks you for each one when the site shows a "
                        "field for it."),
    "intro_form": "On a form like this the agent never enters sensitive details.",
    "place": "Where the agent works",
    "captchas": "If the site shows a check that you are a person (CAPTCHA)",
    "captcha": {0: "Ask me", 1: "Let the cloud browser try first"},
    "fixed_ai": ("Your name, address, phone and e-mail may be read by the agent's AI model when the site shows them."),
    "fixed_close": "Some sites do not allow sign-up by a program and may close the account.",
    "fixed_open": ("On this computer the agent is not closed off: it could read what your user account can read."),
    "already": "You already have a login for {site}: “{name}”.",
    "already_other": "“{biz}” already has a login for {site}: “{name}”.",
    "already_sent": "A sign-up at {site} was already sent on {day}. You may have an account there.",
    "already_use": "Use that login", "already_enter": "Enter its login",
    "already_second": "Open a second account",
    "stop_robots": "Robots are switched off. The agent starts when you switch them on.",
    "stop_robots_link": "Open Settings",
    "stop_paused": "This business is paused. The agent starts when you resume it.",
    "stop_archived": "This business is archived. Unarchive it first.",
    "stop_open": "Open the business",
    "stop_budget": "No robot can start right now: {why}. The agent starts when that is over.",
    "stop_place": "The agent has no browser to work in here.",
    "stop_profile": "You have several sets of company details. Choose whose details this website gets.",
    "stop_at_work": "The agent works on this task already. Close this window and look at the task's card.",
    "stop_address": ("The agent is registering {address} at {site} for “{biz}” right now. Choose another mailbox, or wait "
                     "until that is done."),
    "changed": "Something changed since you opened this. Read it again, then confirm.",
    "need_tick": "Tick that you checked the address first.",
    "gone": "This task is closed. Reload the page.",
    "no_offer": "The agent cannot do this task. Reload the page.",
    "told": "The agent may register “{biz}” at {site}. Allowed: {items}.",
    "told_added": "The agent may now also use this at {site} for “{biz}”: {items}.",
    "told_host": "The agent may enter your details on {host} too, for the registration at {site}.",
    "told_stop": "If this was not you, press Stop the agent.",
    "told_nothing": "nothing of yours yet",
    "stop": "Stop the agent",
    "stop_tip": "Ends this registration and everything you allowed for it",
    "stop_ask": "Stop the agent? What it already sent to the site cannot be taken back.",
    "optional": "Optional: ",
    "at_one": "the registration at {sites}", "at_many": "the registrations at {sites}",
    "need_mailbox": "Add a mailbox for {at}",
    "need_mailbox_body": ("The site sends a code or a link to your e-mail. The app reads it for you when it has the "
                          "mailbox and an app password. The agent never sees the code or the password.\n\nThe agent goes on "
                          "by itself when the mailbox is saved."),
    "need_other": "Give another address for {at}",
    "need_other_body": "{site} has an account for {address} already, so it needs a different address.",
    "need_mailbox_fix": "Fix the mailbox {address} for {at}",
    "need_mailbox_fix_body": "The app cannot read it: {why}.\n\nThe agent goes on by itself when it works.",
    "need_mailbox_sent": ("The sign-up was sent with {address}, so the site's mails go there. Save the mailbox of that "
                          "address."),
    "need_phone": "Add a phone number for {at}",
    "need_phone_body": ("The site sends a code by text message. Add the number, and say whether its texts are forwarded to "
                        "a mailbox or you read them yourself.\n\nThe agent goes on by itself when the number is saved."),
    "need_phone_fix": "Finish the phone number for {at}",
    "need_facts": "Add your company details for {at}",
    "need_facts_body": "Still missing:\n{what}\n\nThe agent goes on by itself when they are saved.",
    "point": "• {text}",
    "need_login": "Enter your login for {site}",
    "need_login_body": ("You said that you have an account at {site}. Save its login here: the business then uses it, and "
                        "the agent stops registering."),
    "need_use": "One you saved can be used: press its button.",
    "waits": "\n\nWaiting for it: {sites}.",
    "agent_says": "\n\nThe agent says: “{note}”",
    "link_mailbox": "Add the mailbox", "link_mailbox_fix": "Open the mailbox", "link_mailbox_more": "Add another mailbox",
    "link_phone": "Add the number", "link_phone_fix": "Open the number", "link_phone_more": "Add another number",
    "link_facts": "Fill in the details", "link_facts_more": "Enter other details",
    "link_login": "Enter the login", "button_answer": "Answer",
    "use": "Use {label}", "use_too": "Use {label} for “{biz}” too",
    "use_tip": "The registration goes on with it",
    "own_mail": "I'll type the codes myself", "own_mail_tip": "Give only the address and read its mails yourself",
    "own_mail_title": "Which address does the site get?",
    "own_mail_intro": ("You read its mails yourself. When the site sends a code, the task asks you for it."),
    "own_mail_field": "E-mail address",
    "own_phone": "I'll type the codes myself", "own_phone_tip": "Give only the number and read its texts yourself",
    "own_phone_title": "Which number does the site get?",
    "own_phone_intro": "You read its texts yourself. When the site sends a code, the task asks you for it.",
    "own_phone_field": "Phone number with its country, for example +1 555 010 4567",
    "own_ok": "Use it", "own_cancel": "Cancel", "own_missing": "Fill in the field first.",
    "own_bad_mail": "This is not an e-mail address. Example: name@example.com",
    "own_taken": ("The agent is registering {address} at {site} for another business right now. Use another address, or wait "
                  "until that is done."),
    "own_sent": "The sign-up was already sent with {address}. It cannot be changed now.",
    "own_gone": "That entry is not there any more. Reload the page.",
    "own_done": "Saved. The agent goes on by itself.",
    "still": "{done} Still needed: {what}.",
    "saved_bad": "Saved, but the app cannot read this mailbox: {why}.",
    "need_done": "This task closes by itself when it is there. Use its button.",
    "use_form": "Fill in the form on this task and press its button. A typed answer is not taken here.",
    "no_dismiss": "The agent waits for this answer, so it cannot be put away. Choose one of the answers, or press “Stop the agent” on "
                  "the card of the registration.",
    "over": member_tasks.WORDS["over"],
    "agree": "{site} asks for: {items}",
    "agree_body": ("The sign-up page has fields for these:\n\n{fields}\n\nThe app types them only on {site}. The agent does "
                   "not see them. Fill in what is missing and allow it, or choose another way."),
    "agree_field": "{label}: the field “{field}” on {page}",
    "agree_intro": ("{site} asks for this. One click saves it and allows it for this site only. The app types it, and the "
                    "agent does not see it."),
    "agree_intro_have": ("{site} asks for this. Your click allows it for this site only. The app types it, and the agent "
                         "does not see it."),
    "agree_warn": "If you did not expect {site} to ask for this, do not allow it.",
    "agree_stored": "What you save here is stored encrypted in this workspace. You can remove it at any time on the page",
    "agree_ok": "Save and allow for {site}", "agree_ok_have": "Allow for {site}",
    "agree_hint": "The site calls it “{field}”.",
    "agree_have": "saved already",
    "agree_own": "the one of this registration",
    "own_key": {"email": "E-mail address", "phone": "Phone number"},
    "once": "Attach it once, do not keep it", "once_tip": "The file is deleted when it was uploaded",
    "hand": "Not this: hand me the page", "hand_tip": "You fill in this part yourself, in the live browser",
    "skip": "Go on without it", "skip_tip": "The agent leaves it empty. The site may then refuse the sign-up",
    "agree_missing": "Still missing: {what}.",
    "agree_kept": "{what}: saved and allowed. {why}",
    "agree_unknown": "This form does not ask for “{key}”. Reload the page.",
    "agree_file": "The file for “{label}” could not be read. Choose it again.",
    "agree_said": "Allowed for {site}. The agent goes on by itself in about a minute.",
    "agree_hand": "The agent will hand you the page for this part.",
    "agree_skip": "The agent goes on without it.",
    "agree_bell": "{site} asks for {items}. Allow it or say no: the agent waits.",
    "form_over": "This is settled already. Reload the page.",
    "form_changed": "The form changed since you opened it. Read it again, then send it.",
    "questions": "{site} asks you {n} questions", "questions_one": "{site} asks you a question",
    "questions_agent": "The agent at {site} asks you {n} questions",
    "questions_agent_one": "The agent at {site} asks you a question",
    "questions_body": "The sign-up form asks this, and only you can answer it:\n\n{list}",
    "questions_body_agent": ("The agent asks this. The app did not find it on the page of {site}, so check that it makes sense before "
                             "you answer. Never answer with a code, a password or a card number.\n\n{list}"),
    "questions_intro": "Your answers go into the form of {site} and nowhere else. The agent sees them.",
    "questions_ok": "Send the answers",
    "questions_unseen": ("The agent asks this. The app did not find it on the page, so check that it makes sense before you answer. "
                         "Never answer with a code, a password or a card number."),
    "questions_some_unseen": ("The app did not find these on the page, only the agent asks them: {list}. Check that they make sense "
                              "before you answer. Never answer with a code, a password or a card number."),
    "question_need": "Answer this first: “{text}”",
    "question_option": "“{text}”: choose one of the site's answers.",
    "question_long": "An answer has at most {n} characters.",
    "question_code": ("This looks like a code, a card or account number, a password or the words of a wallet. The agent must never get "
                      "one of these, so the app did not keep it. If you meant an amount, write it with its currency."),
    "question_secret": ("An answer holds a password, a key or an ID number. Do not enter it here: the app asks for such "
                        "values in a protected field."),
    "questions_said": "Thank you. The agent goes on by itself.",
    "questions_bell": "{site} asks something only you can answer.",
    "host": "May the agent enter your details on {host}?",
    "host_body": ("The sign-up at {site} goes on at {host}. That can be right: some sites use a second address for "
                  "accounts. If you do not know this address, say no."),
    "host_warn": "\n\nIt is not the address you agreed to. {warn}",
    "host_yes": "Yes, enter them there", "host_no": "No",
    "host_said_yes": "The agent may enter your details on {host}.",
    "host_said_no": "The agent enters nothing on {host}.",
    "exists": "{site} already knows {address}. Is that your account?", "this_address": "this address",
    "exists_body": ("The site says that this address has an account, so the agent did not open a new one."),
    "exists_login": "Yes: I'll enter its login", "exists_other": "Use another address", "exists_stop": "Stop the agent",
    "exists_said_login": "Enter the login on the task that just opened.",
    "exists_said_have": "Its login is saved already: the business uses that one.",
    "exists_said_other": "Choose another address on the task that just opened.",
    "exists_said_stop": "The agent stopped.",
    "exists_ended": "You stopped the agent: the site knew the address already",
    "wall": "{site} does not let our browser in. Do it on your computer?",
    "wall_body": ("Some websites turn away the browsers robots use and let an ordinary Chrome in. On your computer the agent works in a "
                  "Chrome window of its own, and your computer asks you once to allow {site}. Leave the computer on until it is "
                  "done. Nothing was sent to {site} yet."),
    "wall_connect": " {why} After your yes, the card shows how to go on.",
    "wall_yes": "Do it on my computer", "wall_no": "No, stop here",
    "wall_said_yes": "The agent goes on on your computer.",
    "wall_said_no": "The agent stopped. Nothing was sent to {site}.",
    "wall_over": "{site} does not let our browser in",
    "files": "{site} asks for a file. Do you want to pick it yourself on your computer?",
    "files_body": ("The site asks for: {what}. The agent uploads no files on your computer. It fills in the rest and hands you the "
                   "page, and you pick the file there. Or the agent goes on in {other}: there the app uploads the file, after your yes."),
    "files_mine": "I pick it. Hand me the page then", "files_other": "Do it in the other browser",
    "files_said_mine": "The agent fills in the rest and hands you the page.",
    "files_said_other": "The agent goes on in {other}.",
    "place_bad": "Choose one of the listed places.",
    "place_off": "The agent cannot work there now: {why}",
    "place_sent": "The form was already sent. The agent finishes where it began.",
    "place_fixed": ("You allowed sensitive details for the place you chose. To use another one, stop the agent and start it "
                    "again."),
    "place_said": "The agent goes on there.",
    "r_ended": "this registration is over: end with hcb done",
    "r_key": "“{key}” is no field name this app knows. Names: {names}. For anything else use hcb register ask",
    "r_doc": "“{kind}” is no document kind this app knows. Kinds: {names}",
    "r_agreed": "“{key}” is not agreed for this site. Ask with hcb register needs {key} while the field is on the page",
    "r_form": ("this is a form anybody can make: tax numbers, birth dates, ID numbers and documents are never entered here. "
               "Leave the field empty, or hand the page to the member"),
    "r_missing": "“{key}” is not saved yet. Ask with hcb register needs {key}",
    "r_password": "there is no password yet. Make one with hcb register password",
    "r_wait": "the member allowed “{key}” a moment ago. It can be used in {n} seconds: try again then",
    "r_no_answer": "question {n} has no answer yet",
    "r_ready": "Everything asked for is there. Fill in the form now.",
    "r_missing_said": "Missing: {what}. The member was asked. End with hcb done: the app starts you again when it is there.",
    "r_look": ("{what}: the app has not seen a field for it. Open the page and run hcb register form, then ask again while "
               "the field shows."),
    "r_no_field": ("{what}: no field on the page asks for it. Leave it out. If a later page asks, run hcb register form "
                   "there and ask again."),
    "r_never": "{what}: never entered on a form anybody can make. Leave it empty.",
    "r_hand": "{what}: the member fills this in. Hand over with hcb register member --kind other when the rest is done.",
    "r_skip": "{what}: the member does not give it. Leave it empty. If the site insists, end with hcb register fail.",
    "r_secret": ("question {n} asks for a protected value, a code, a password, a card or an account: nobody is asked for these. A "
                 "detail of the company or a person: hcb register needs with its field name. A code of this sign-up: hcb register "
                 "code. An ordinary question after all: ask it again in the words of the field's label alone. Anything else: hand the page "
                 "over with hcb register member"),
    "own_name": "{site}: “{text}” is answered with the shop name you gave already",
    "r_question": "each question needs its text: the site's exact words",
    "r_many": "at most {n} questions for one registration",
    "r_answers": "The answers are there. Type them with --answer N: {list}.",
    "r_waiting": "The member was asked. End with hcb done: the app starts you again when the answers are there.",
    "r_host_yes": "the member's details may be entered on {host}",
    "r_host_no": "nothing of the member's is entered on {host}. Go back to {site}, or hand the page over",
    "r_host_asked": "The member was asked whether {host} may get their details. End with hcb done.",
    "r_wall": "The member was asked whether you may go on on their own computer. End with hcb done.",
    "r_mine": ("{what}: this browser is on the member's own computer, where the member picks a file themself. Fill in the rest, then "
               "hand the page over with hcb register member --kind other."),
    "r_many_hosts": "this sign-up went on to too many addresses. Hand the page over to the member",
    "why_ready": "everything the member had to give is there",
    "names": {"mailbox": "mailbox", "address": "another e-mail address", "phone": "phone number", "login": "your login",
              "questions": "your answers", "host": "your answer about {host}", "exists": "your answer about the account at {site}",
              "code": "the code from {site}", "facts": "company details", "wall": "your answer about where the agent works",
              "files": "your answer about the file for {site}", "sender": "your answer about a sender",
              "text": "your answer about a text message", "link": "the link {site} sent you", "letter": "your answer about a letter"},
}
W = WORDS



GOVERNMENT = (
    ("europa.eu", "the European Union's own sites"),
    ("canada.ca", "Canada"), ("gc.ca", "Canada's federal departments"),
    ("admin.ch", "Switzerland's federal offices"), ("bund.de", "Germany's federal offices"),
    ("elster.de", "Germany's tax filing"), ("handelsregister.de", "Germany's company register"),
    ("unternehmensregister.de", "Germany's company register"), ("service-public.fr", "France"),
    ("overheid.nl", "the Netherlands"), ("belastingdienst.nl", "the Netherlands' tax office"),
    ("kvk.nl", "the Netherlands' company register"), ("fgov.be", "Belgium"), ("belgium.be", "Belgium"),
    ("skatteverket.se", "Sweden's tax office"), ("bolagsverket.se", "Sweden's company register"),
    ("skat.dk", "Denmark's tax office"), ("virk.dk", "Denmark's company register"), ("altinn.no", "Norway"),
    ("brreg.no", "Norway's company register"), ("vero.fi", "Finland's tax office"), ("suomi.fi", "Finland"),
    ("registroimprese.it", "Italy's company register"), ("sunbiz.org", "Florida's company register"),
)
GOVERNMENT_SECOND = ("gov", "gob", "gouv", "govt", "gub", "gv", "mil")
GOVERNMENT_GO = ("jp", "kr", "th", "id", "ke", "tz", "ug", "cr")

FORM_SITES = (
    ("Google Forms", ("docs.google.com", "forms.google.com", "forms.gle"), ()),
    ("Microsoft Forms", ("forms.office.com", "forms.microsoft.com", "forms.cloud.microsoft", "forms.osi.office365.us"), ()),
    ("Jotform", ("jotform.com", "jotformeu.com", "jotform.me", "jotform.co", "jotform.net"), ("jotform.com",)),
    ("Typeform", ("typeform.com",), ("typeform.com", "admin.typeform.com")),
    ("Airtable", ("airtable.com",), ("airtable.com",)),
    ("SurveyMonkey", ("surveymonkey.com",), ("surveymonkey.com",)),
    ("Tally", ("tally.so",), ("tally.so",)),
    ("Zoho Forms", ("forms.zoho.com", "forms.zoho.eu", "zohopublic.com", "zfrmz.com"), ()),
    ("Cognito Forms", ("cognitoforms.com",), ("cognitoforms.com",)),
    ("Formstack", ("formstack.com",), ("formstack.com",)),
    ("Wufoo", ("wufoo.com",), ("wufoo.com",)),
    ("Paperform", ("paperform.co",), ("paperform.co",)),
    ("Fillout", ("fillout.com",), ("fillout.com",)),
    ("Smartsheet", ("smartsheet.com",), ("smartsheet.com",)),
    ("forms.app", ("forms.app",), ("forms.app",)),
    ("HubSpot Forms", ("hsforms.com", "hubspotpagebuilder.com"), ()),
    ("Notion", ("notion.site",), ()),
)
_OWN_SIGNUP = re.compile(r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?(?:signup|sign-up|sign_up|register)/?$", re.I)

SITE_NOTES: tuple[tuple, ...] = ()

GENERIC = frozenset("""
account accounts seller sellers buyer buying selling business shop shops store stores profile create open register sign up set
your the a an and or login website site marketplace market online company api key keys step optional new first on at with for
to in confirm complete verify merchant partner supplier wholesale central international personal free official web app my our
""".split())

OFFERS: dict[str, tuple[bool, str]] = {
    "login": (False, "offer_quiet"),
    "api_key": (False, "offer_quiet"),
    "account": (True, "offer"),
    "request": (True, "offer"),
    "partner": (False, "offer"),
}
ONCE_REF, REQUEST_REF, PARTNER_REF = "process-once:", "register-on:", "partner:"

_GET = re.compile(r"^(?:make|get|apply\s+for)\s+(?=(?:yourself\s+)?an?\s)(?:yourself\s+)?", re.I)
_COMPLETE = re.compile(
    r"^(?i:complete|finish|do|start)\s+(?P<of>(?:(?i:the|your|our|an?|seller|buyer|member|account|user|free|online|business|shop|store|"
    r"vendor|supplier|partner|customer|wholesale|dealer)\s+|(?![A-Z]{2,4}\s)[A-Z][\w.&'’-]*\s+){0,5})(?i:sign[\s-]?up|registration)"
    r"(?:\s+(?i:form|process|steps?|page))?(?=\s+(?i:on|at|with|for)\s|\s*$|\s*[.(])")
_COMPLETE_NOT = re.compile(r"\b(?:domain|event|product|vehicle|warranty|copyright|conference|class|house)\b", re.I)
_VERB = re.compile(r"^(create|open|register|sign[\s-]?up|set[\s-]?up)\b(?P<rest>.*)$", re.I | re.S)
_OR = re.compile(r"^\s+or\s+(?:(?:sign|log)\s?in\s+to|confirm|open|create|set\s?up)\b", re.I)
_NOUN = re.compile(r"\s(?:accounts?|profiles?|shops?|stores?)(?![\w'’-])", re.I)
_AFTER = re.compile(r"^(?:\s*$|\s*[.,;:!)]+(?:\s|$)|\s*\(|\s+[-–—]\s|\s+(?:on|at|with|for|in|and|or|to|used|by|so|before|if|"
                    r"via|through|as|that|which|where|here|under|from|using|first|now|then)\b)", re.I)
_BETWEEN_NOT = frozenset("for to in on of at with from by into under about per via through settings".split())
_AND_NOT = frozenset("""the your a an my link connect add fund verify confirm pay open close check delete update review list
change get send request withdraw""".split())
_ON = re.compile(r"^\s+(?:(?:your|the|our)\s+(?:company|business|shop|store)\s+|(?:as|for)\s+(?:an?|the|your)\s+(?:[\w'’-]+\s+)"
                 r"{1,4}?)?(?:on|at|with|to)\s+(?P<whom>\S.*)$|^\s+for\s+(?P<name>[A-Z0-9]\S*.*)$|"
                 r"^\s+for\s+(?:an?\s+)?(?:[\w'’-]+\s+){0,3}(?:account|profile|shop|store)\b(?P<rest>.*)$", re.S)
_BANK = re.compile(r"\b(?:bank(?:ing)?|merchant|payments?|payouts?|brokerage|margin|escrow|loan|credit|checking|savings|"
                   r"custody|wallet)\b", re.I)
_OFFICIAL = re.compile(r"\b(?:tax(?:es)?|vat|gst|eori|irs|hmrc|customs|licen[cs]es?|permits?|llc|trademarks?|patents?|courts?|"
                       r"government|ministry|authority|chamber\s+of\s+commerce|(?:trade|commercial|company)\s+register|"
                       r"registrar|notary|newsletters?|webinars?|courses?|trials?|2fa|two[- ]factor)\b", re.I)
_OPEN_NOT = re.compile(r"\b(?:withdraw|pay|paying|payout|fund|deposit|transfer|refund|cancel|close|delete|top[\s-]?up|check|see|"
                       r"download|copy|change|switch|turn|settings|page|at\s+\d)\b", re.I)
_IDENTITY = re.compile(r"^(?:verify|complete|finish|pass|do|submit|start|upload)\b", re.I)
_IDENTITY_WHAT = re.compile(r"\b(?:kyc|kyb|identity|liveness|selfie|passport|id\s+(?:check|verification|document|card)|proof\s+of\s+"
                            r"address|source[\s-]of[\s-]funds)\b", re.I)
_IDENTITY_OF = re.compile(r"^verify\b.*\b(?:account|yourself|business|seller|profile)\b", re.I)
_BY_MAIL = re.compile(r"\b(?:e-?mail|phone|sms|domain|number)\b", re.I)

_MAIL = re.compile(r"^[^\s@<>\"',;:()\\]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$")
_NUMBERS = re.compile(r"(?<!\d)(?:\d{3}-\d{2}-\d{4}|\d{2}-\d{7})(?!\d)")
_KEEPS = re.compile(
    r"(?i:\bpass[\s-]?(?:words?|codes?|phrases?)\b|\bpasswor[td]\w*|\bkennwort|\bcontrase[ñn]a|\bmots?\s+de\s+passe|\bsenhas?\b|\bwachtwoord|"
    r"\bпарол\w*|\bpin\s+(?:codes?|numbers?|of|for)\b|\b(?:your|the)\s+pin\b|\b(?:card|iban|routing|sort[\s-]code)\s*(?:numbers?|no\b)|\bcv[cv]2?\b|"
    r"\bsort[\s-]code\b|\biban\b|\b(?:seed|recovery|mnemonic|secret)\s+(?:phrases?|words?|keys?|codes?|questions?)\b|\bbackup\s+codes?\b|"
    r"\bprivate\s+keys?\b|\bauthenticator\b|\b(?:verification|security|one[\s-]?time|log[\s-]?in|sign[\s-]?in|sms|confirmation|access)\s+codes?\b|"
    r"\b(?:api|access)[\s-](?:keys?|secrets?|tokens?)\b|\bmaiden\s+name\b|\b2fa\b)|\bPINs?\b|\bOTP\b")
_KEEPS_WIDE = re.compile(
    r"(?i)\bcodes?\b|\bc[oó]digos?\b|\bкод\w{0,2}\b|\bpins?\b|\bcards?\b|\bbanks?\b|\baccount\s+(?:numbers?|no\b|details)|\bwallets?\b|\bsecrets?\b|"
    r"\btokens?\b|\bsms\b|\btext(?:ed|s)?\s+(?:messages?|you|to)\b|\bswift\b|\bbic\b|\bseed\b|\bdigits?\b|\blog[\s-]?ins?\b|\bcredentials?\b")
_CODES_THAT_ARE_NONE = re.compile(
    r"(?i)\b(?:zip|post(?:al)?|country|area|dial(?:l?ing)?|referral|promo(?:tion(?:al)?)?|coupon|discount|voucher|invit(?:e|ation)|sic|naics|hs|"
    r"tariff|industry|product|item|bar|qr|store|branch|currency|dress|affiliate|partner|source)[\s-]?codes?\b")
_NAME_RULE = re.compile(
    r"(?i)(\bname\b\s*[(:,.–—-]*\s*(?:(?:only|use|must|has|have|be|at|least|most|between|from|to|and|up|max|min|may|contain|with|long|of|characters?|\d+)"
    r"\b[\s:,–—-]*)*)letters?\s*(?:,|and|or|&|/)\s*digits?\b(?!\s*(?:we|you|that|which|sent|from|in|on|of|your|the)\b)")
_LINKED = re.compile(r"(?i)\b(?:https?|ftp|javascript|data)\s*:\S*|\bwww\.\S+")
_MARKS = str.maketrans({c: " " for c in "[]<>`*_#|\\"})
_CODES2 = frozenset("""20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 66 81 82
84 86 90 91 92 93 94 95 98""".split())



def _fresh(reg: Any) -> dict | None:
    """The registration as it is now; None when it is gone."""
    return R.get(reg["id"] if isinstance(reg, dict) else reg)


def _open(reg: Any, words: str = "r_ended") -> dict:
    got = _fresh(reg)
    if not got or got["ended_at"]:
        raise R.Refused(W[words])
    return got


def _biz(bid: str | None) -> str:
    return (db.business(bid) or {}).get("name") or "" if bid else ""


def _plain(text: Any, n: int = NOTE_MAX) -> str:
    """A robot's or a site's words for a task: one line, no link, no mark-up, at most `n` characters."""
    s = " ".join(_LINKED.sub(" ", str(text or "")).translate(_MARKS).split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _day(ts: Any) -> str:
    return time.strftime("%m-%d", time.localtime(float(ts or time.time())))


def _and(parts: Iterable[str]) -> str:
    p = list(parts)
    return p[0] if len(p) == 1 else ", ".join(p[:-1]) + " and " + p[-1] if p else ""


def _sha(v: Any) -> str:
    return hashlib.sha256(db.jdump(v).encode()).hexdigest()[:32]


def _once(items: Iterable[Any]) -> list:
    return list(dict.fromkeys(x for x in items if x))


def _task(tid: Any) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE id=?", (int(tid),)) if tid else None


def _links(t: dict) -> list[dict]:
    v = t.get("links")
    got = db.jload(v, []) if v is None or isinstance(v, str) else v
    return [x for x in got or [] if isinstance(x, dict)]



def read_address(text: Any) -> tuple[str, str]:
    """(the address as the browser opens it, its host) of what a robot or the member gave."""
    u = psl.clean_url(str(text or ""))
    if not u:
        raise R.Refused(W["url_none"])
    if len(u) > URL_MAX or "\\" in u or any(c.isspace() or not c.isprintable() for c in u):
        raise R.Refused(W["url_bad"])
    if "://" not in u.split("?")[0].split("#")[0]:
        if re.match(r"(?i)(?:javascript|data|file|blob|about|mailto|tel|ftp|view-source):", u):
            raise R.Refused(W["url_bad"])
        u = "https://" + u
    try:
        p = urllib.parse.urlsplit(u)
        port = p.port
    except ValueError:
        raise R.Refused(W["url_bad"]) from None
    if p.scheme.lower() not in ("http", "https"):
        raise R.Refused(W["url_bad"])
    if "@" in p.netloc:
        raise R.Refused(W["url_login"])
    host = browser.host_of(u)
    if not host or not p.hostname:
        raise R.Refused(W["url_bad"])
    if port not in (None, 443, *((80,) if p.scheme.lower() == "http" else ())):
        raise R.Refused(W["url_port"])
    if ":" in host or re.fullmatch(r"[\d.]+", host) or "." not in host or \
            host.rpartition(".")[2] in ("local", "localhost", "internal", "lan", "home", "corp", "onion"):
        raise R.Refused(W["url_private"])
    if psl.is_public_suffix(host):
        raise R.Refused(W["url_bad"])
    return f"https://{host}{urllib.parse.urlunsplit(('', '', p.path, p.query, p.fragment))}", host


def _shown(site: str) -> str:
    """An international name in its own letters (the plain form stands beside it in the dialog)."""
    if "xn--" not in site:
        return site
    try:
        return ".".join(x.encode("ascii").decode("idna") if x.startswith("xn--") else x for x in site.split("."))
    except UnicodeError:
        return site


def _government(host: str) -> bool:
    p = host.split(".")
    if p[-1] in ("gov", "mil"):
        return True
    if len(p) >= 2 and len(p[-1]) == 2 and (p[-2] in GOVERNMENT_SECOND or p[-2] == "go" and p[-1] in GOVERNMENT_GO):
        return True
    if len(p) >= 4 and p[-1] == "us" and p[-3] in ("state", "co", "ci"):
        return True
    return any(host == h or host.endswith("." + h) for h, _what in GOVERNMENT)


def _member_sites() -> set[str]:
    """The markets with pages the app keeps from every robot's form (autopay.MEMBER_PATHS)."""
    from . import autopay
    out: set[str] = set()
    for mid, paths in autopay.MEMBER_PATHS.items():
        if paths:
            out.add(browser.site(browser.host_of(config.T5MARKET_URL if mid == "t5market" else "")))
    return out - {""}


def never(host: str) -> str:
    h = (host or "").strip().lower().rstrip(".")
    if not h:
        return ""
    if browser.payment_host(h) or browser.payment_host(browser.site(h)):
        return "payment"
    if _government(h):
        return "government"
    return "market" if browser.site(h) in _member_sites() else ""


def form_site(url: str | None) -> str:
    host = browser.host_of(url)
    if not host:
        return ""
    for name, hosts, own in FORM_SITES:
        if any(host == h or host.endswith("." + h) for h in hosts):
            try:
                path = urllib.parse.urlsplit(str(url)).path
            except ValueError:
                return name
            return "" if host.removeprefix("www.") in own and _OWN_SIGNUP.match(path) else name
    return ""


def site_note(site: str) -> dict | None:
    for sites, text, source, since in SITE_NOTES:
        if site in sites:
            return {"text": text, "source": f"{source}, {since}"}
    return None


def _companies(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """The known companies a title names, with their own sites."""
    return [(name, sites) for name, aliases, sites in phonebox.KNOWN_SENDERS
            if any(phonebox._says(text, a.lstrip("*^"), "*" if a[0] in "*^" else "") for a in aliases)]


def _poses(site: str) -> str:
    lab = browser.site(site).split(".")[0]
    plain = lab.translate(str.maketrans("0135", "oles"))
    parts = set(plain.split("-")) | set(lab.split("-"))
    bare = plain.replace("-", "")
    for name, aliases, sites in phonebox.KNOWN_SENDERS:
        if site in sites:
            return ""
    for name, aliases, sites in phonebox.KNOWN_SENDERS:
        for a in aliases:
            w = phonebox._bare(a)
            if w in parts or len(w) >= 5 and (bare.startswith(w) or bare.endswith(w)) or \
                    len(w) >= 4 and a[0] not in "*^" and bare.startswith(w):
                return name
    return ""


def _runs(text: str) -> set[str]:
    t = re.sub(r"['’]s\b", "", text)
    out = set()
    for piece in re.split(r"[.:;!?()\n]+(?:\s|$)", t):
        toks = [x.lower() for x in re.findall(r"[^\W_]+", piece)]
        for i in range(len(toks)):
            for j in range(i + 1, min(len(toks), i + 4) + 1):
                if any(w not in GENERIC and not w.isdigit() for w in toks[i:j]):
                    out.add("".join(toks[i:j]))
    return out


def _named(text: str) -> str:
    toks = [re.sub(r"['’]s$", "", x) for x in re.findall(r"[^\s,;:()“”\"]+", checklist_tidy._body(text))]
    out: list[str] = []
    for w in toks[1:]:
        if any(c.isupper() for c in w) and w.lower().strip(".") not in GENERIC:
            out.append(w.strip("."))
        elif out:
            break
    return " ".join(out)[:60]


def looks_wrong(site: str, texts: Iterable[str], partner: str = "") -> dict | None:
    texts = [str(t) for t in (partner, *texts) if t]
    for t in texts:
        known = _companies(t)
        if known:
            return None if any(site in sites for _n, sites in known) else {"name": known[0][0]}
    if posed := _poses(site):
        return {"name": posed}
    lab, runs = phonebox.label_of(site), set().union(*(_runs(t) for t in texts)) if texts else set()
    if {lab, phonebox._bare(site)} & runs or any(re.search(rf"(?i)(?<![\w.-]){re.escape(site)}(?![\w-]|\.\w)", t) for t in texts):
        return None
    return {"name": partner[:60] or next((n for n in (_named(t) for t in texts) if n), "")}



def _partner(b: dict, t: dict) -> dict | None:
    ref = str(t.get("ref") or "")
    if not ref.startswith(PARTNER_REF) or not ref[len(PARTNER_REF):].isdigit():
        return None
    from . import bizproc
    return bizproc.partner_rows(b["id"]).get(int(ref[len(PARTNER_REF):]))


def site_of(b: dict, t: dict) -> dict | None:
    member = t.get("created_by") == "member"
    first = next((l["url"] for l in _links(t) if re.match(r"(?i)https?://", str(l.get("url") or "").strip())), "")
    tries = [(first, "member" if member else "robot")]
    p = _partner(b, t)
    if p and p.get("site"):
        tries.append((p["site"], "partner"))
    if t.get("vault_name"):
        tries.append((vault._signup(t), "vault"))
    for u, by in tries:
        if not u:
            continue
        try:
            url, host = read_address(u)
        except R.Refused:
            return None
        return {"url": url, "by": by, "site": browser.site(host)}
    return None


def _opens_account(title: str) -> bool:
    t = _step(title)
    m = _VERB.match(t)
    if not m or checklist_tidy.money_back(t) and m.group(1).lower() == "open":
        return False
    verb, rest = m.group(1).lower(), m.group("rest")
    if verb == "open" and _OPEN_NOT.search(rest):
        return False
    if verb.startswith(("register", "sign")) and (on := _ON.match(rest)):
        whom = on.group("whom") or on.group("name") or on.group("rest") or ""
        near = " ".join((rest[:len(rest) - len(whom)] + " " + " ".join(whom.split()[:6])).split())
        return not (_BANK.search(near) or _OFFICIAL.search(near))
    what = _what(_OR.sub("", rest, count=1))
    return bool(what is not None and not _BANK.search(what) and not _OFFICIAL.search(what))


def _step(title: str) -> str:
    t = re.sub(r"^please\s+", "", " ".join(checklist_tidy._body(title).split()), flags=re.I)
    if m := _GET.match(t):
        return f"Create {t[m.end():]}"
    if (m := _COMPLETE.match(t)) and not _OFFICIAL.search(m["of"]) and not _COMPLETE_NOT.search(m["of"]):
        return f"Register{t[m.end():]}" if re.match(r"\s+\w", t[m.end():]) else "Create the account"
    return t


def _what(rest: str) -> str | None:
    for n in _NOUN.finditer(rest):
        what = rest[:n.start()]
        words = [w.strip("“”\"'()").lower() for w in what.split()]
        if len(words) > 8 or any(w[-1:] in tuple(",;:.") or w in _BETWEEN_NOT for w in words):
            return None
        if any(a == "and" and b in _AND_NOT for a, b in zip(words, [*words[1:], "your"])):
            return None
        if _AFTER.match(rest[n.end():]):
            return what
    return None


def _bank_step(title: str) -> bool:
    m = _VERB.match(_step(title))
    return bool(m and _BANK.search(_what(m.group("rest")) or ""))


def _identity_step(title: str) -> bool:
    t = " ".join(checklist_tidy._body(title).split())
    if not _IDENTITY.match(t):
        return False
    return bool(_IDENTITY_WHAT.search(t)) or bool(_IDENTITY_OF.match(t)) and not _BY_MAIL.search(t)


def _payment_name(*texts: Any) -> bool:
    names = {phonebox.label_of(h) for h in browser.PAYMENT_HOSTS} - {"checkout", "coinbase"}
    words = set(re.findall(r"[a-z0-9]+", " ".join(str(x or "") for x in texts).lower()))
    return bool(names & words)


class Logins:

    def __init__(self) -> None:
        self._by: dict[str, dict[str, list[dict]]] = {}
        self._sites: dict[str, str] = {}
        self.jobs: Any = None

    def at(self, b: dict, url: str, fits: Callable[[dict], bool] | None = None) -> dict | None:
        """The login this business uses on that site, when it holds a password (placing.vault_entry's rule: the first by name)."""
        if b["id"] not in self._by:
            by = self._by[b["id"]] = {}
            for e in vault.list_entries(business_id=b["id"]):
                if e["kind"] == "login" and e["has_secret"] and e["url"] and (at := self._site(e["url"])):
                    by.setdefault(at, []).append(e)
        return next((e for e in self._by[b["id"]].get(self._site(url), ()) if not fits or fits(e)), None)

    def _site(self, url: str) -> str:
        if url not in self._sites:
            self._sites[url] = browser.site(browser.host_of(url))
        return self._sites[url]


Seen = tuple[str, str, bool]


def look(b: dict | None, t: dict | None, logins: Logins | None = None) -> Seen:
    """(what kind of task this is, the card's quiet line, whether the business has a login for the site already)."""
    if not b or not t or t.get("status") != "open" or member_tasks.kind(t):
        return "", "", False
    title, ref = str(t.get("title") or ""), str(t.get("ref") or "")
    lst = t.get("list") or ""
    asked = vault._task_kind(t) if t.get("vault_name") else ""
    kind = ""
    if t.get("vault_name"):
        if asked in ("login", "api_key") and not vault.is_replace(t):
            kind = asked
    elif lst == "question":
        return "", "", False
    elif ref.startswith(PARTNER_REF):
        kind = "partner" if (_partner(b, t) or {}).get("site") else ""
    elif ref.startswith(REQUEST_REF):
        kind = "request"
    elif not ref or ref.startswith(ONCE_REF):
        if _opens_account(title):
            kind = "account"
        elif _bank_step(title):
            return "", W["line_bank"], False
        elif _identity_step(title):
            return "", W["line_identity"], False
    if not kind:
        return "", "", False
    at = site_of(b, t)
    if not at and kind in ("account", "request"):
        return "", "", False
    host = browser.host_of(at["url"]) if at else ""
    why = never(host) or ("payment" if not host and _payment_name(t.get("vault_name"), title) else "")
    if why:
        return "", W["line_bank" if why == "payment" and not host else f"line_{why}"].format(host=host), False
    if at and (e := (logins or Logins()).at(b, at["url"])):
        return kind, W["line_login"].format(site=at["site"], name=e["name"]), True
    if kind == "partner" and (_partner(b, t) or {}).get("vault"):
        return "", "", False
    return kind, "", False


def _second(seen: Seen) -> bool:
    """A plain step (nothing the app closes by itself) at a site the business has a login for: it may be done with that one, or ask for an account beside it (a buyer's and a seller's)."""
    kind, _words, had = seen
    return had and kind in ("account", "request")


def done_action(b: dict | None, t: dict | None, seen: Seen | None = None) -> dict | None:
    """The button that closes such a step: nothing else says that it is done."""
    if not _second(seen or look(b, t)):
        return None
    label, tip = W["have_done"]
    return {"op": "done", "label": label, "tip": tip, "main": True, "path": f"tasks/{t['id']}/done", "body": {"shown": t["title"]}}


def offer(b: dict | None, t: dict | None, *, free: bool = False, seen: Seen | None = None) -> dict | None:
    kind, _line, had = seen = seen or look(b, t)
    second = _second(seen)
    if not kind or had and not second or not free and R.of_task(t["id"]):
        return None
    main, words = (False, "already_second") if second else OFFERS[kind]
    return {"label": W[words], "tip": W["offer_tip"], "main": main, "path": f"tasks/{t['id']}/register"}


def change(b: dict | None, t: dict | None, logins: Logins | None = None) -> dict | None:
    got = offer(b, t, free=True, seen=look(b, t, logins))
    return {**got, "label": W["offer_change"], "tip": W["offer_change_tip"], "main": False} if got else None


def line(b: dict | None, t: dict | None, seen: Seen | None = None) -> str:
    return (seen or look(b, t))[1]



ENTRY = {k: f"SELECT * FROM vault WHERE name=? AND kind='{k}'" for k in ("mailbox", "phone")}


def _entry(name: Any, kind: str, bid: str) -> dict | None:
    """The saved entry of that name this business may use, whole and with a value; None else."""
    row = db.q1(ENTRY[kind], (str(name or ""),)) if name else None
    if not row or row["name"].startswith("__") or not vault._in_scope(row, bid) or not _whole(row):
        return None
    return row


def _whole(row: dict) -> bool:
    return vault._has_value(row) if row["kind"] != "phone" else bool(row.get("username"))


def _address_of(row: dict) -> str:
    if vault.spec_of(row).get("source") == "hyperc_gmail":
        try:
            from .bot import google
            return str(google.public_status().get("email") or "").strip()
        except Exception:
            return ""
    u = str(row.get("username") or "").strip()
    return u if _MAIL.match(u) else ""


def _label_of(row: dict) -> str:
    if row["kind"] == "mailbox":
        return _address_of(row) or (W["gmail"] if vault.spec_of(row).get("source") == "hyperc_gmail" else row["name"])
    return str(row.get("username") or row["name"])


def _user_of(scope: str, bid: str) -> str:
    """The first other business that uses an entry or a set of details."""
    return next((n for n in (_biz(x) for x in vault.scope_ids(scope) if x != bid) if n), "")


def _entries(kind: str, bid: str) -> list[dict]:
    """Every saved mailbox or phone of the install, this business's own first: {value, label, tip, mine, row}."""
    out = []
    for row in db.q("SELECT * FROM vault WHERE kind=? ORDER BY name", (kind,)):
        if row["name"].startswith("__") or not _whole(row):
            continue
        mine = vault._in_scope(row, bid)
        if not mine and vault.is_shared(row):
            continue
        label, tip = _label_of(row), ""
        if kind == "phone" and not phonebox.state(row)["ok"]:
            tip = phonebox.state(row)["words"]
        if not mine:
            label = W["used_by"].format(label=label, name=_user_of(row["scope"], bid) or row["name"])
            tip = tip or W["used_by_tip"].format(name=_biz(bid))
        out.append({"value": row["name"], "label": label, "tip": tip, "mine": mine, "row": row})
    return sorted(out, key=lambda o: not o["mine"])


def _profiles(bid: str) -> list[dict]:
    out = []
    for p in identity.profiles(None):
        mine = identity.usable(p["id"], bid)
        out.append({"value": p["id"], "mine": mine, "row": p, "tip": "" if mine else W["used_by_tip"].format(name=_biz(bid)),
                    "label": p["label"] if mine else
                    W["used_by"].format(label=p["label"], name=_user_of(p["scope"], bid) or identity.WORDS["nobody"])})
    return sorted(out, key=lambda o: not o["mine"])


def _last(bid: str) -> dict:
    """The ordinary choices of the business's newest consent: the next dialog's defaults."""
    got = R.rows("business_id=? AND consent!='{}' AND goal='account'", (bid,))
    c = got[-1]["consent"] if got else {}
    return {k: c.get(k) for k in ("profile", "mailbox", "phone", "place", "captchas")} | \
        {"items": [k for k in USUAL if k in (c.get("items") or []) or c.get(k)] if c else None}


def _choose(kind: str, options: list[dict], asked: Any, last: Any) -> dict:
    mine = [o["value"] for o in options if o["mine"]]
    every = [o["value"] for o in options]
    value = (str(asked) if str(asked) in every else "") if asked is not None else last if last in mine else \
        mine[0] if len(mine) == 1 else ""
    none = "none_yet" if len(mine) < 2 else "choose" if kind == "profile" else "not_chosen"
    return {"label": W[kind], "value": value, "must": none == "choose" and not value,
            "options": [{"value": "", "label": W[none], "tip": ""},
                        *({k: o[k] for k in ("value", "label", "tip")} for o in options)]}



def _yes(v: Any) -> bool:
    return v is True or str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _choices(raw: Any) -> dict:
    """The dialog's choices as they were sent: a key that is not there was not chosen yet."""
    c = raw if isinstance(raw, dict) else {}
    return {k: c[k] for k in ("url", "profile", "mailbox", "phone", "place", "captchas", "second") if c.get(k) is not None}


def _where(b: dict, t: dict, choices: dict) -> tuple[dict, str, str]:
    given = site_of(b, t)
    typed = str(choices.get("url") or "").strip()
    out = {"label": W["where"], "domain": "", "ascii": "", "url": typed, "by": "", "warn": "", "tick": "", "note": None,
           "form_note": "", "change": {"label": W["change"], "hint": W["change_url"], "ok": W["change_ok"]}}
    try:
        url, host = read_address(typed or (given or {}).get("url") or "")
    except R.Refused as e:
        return out, "", str(e)
    site = browser.site(host)
    by = given["by"] if given and url == given["url"] else "member"
    out.update(domain=_shown(site), ascii=site if _shown(site) != site else "", url=url, note=site_note(site),
               by=W["by"][by].format(day=_day(t.get("created_at"))))
    if why := never(host):
        return out, site, W[f"line_{why}"].format(host=host)
    form = form_site(url)
    texts = [str(t.get("title") or ""), re.sub(r"[_-]+", " ", str(t.get("vault_name") or ""))]
    wrong = looks_wrong(site, texts, str((_partner(b, t) or {}).get("name") or ""))
    warn = [W["warn_letters"].format(ascii=site)] if out["ascii"] else []
    if form:
        out["form_note"] = W["form_note"].format(name=form)
        warn.append(W["warn_form"])
    elif wrong:
        warn.append(W["warn_name"].format(name=wrong["name"]) if wrong["name"] else W["warn_none"])
    out["warn"] = " ".join(warn)
    out["tick"] = W["tick"] if warn else ""
    return out, site, ""


def _blocked(text: str, href: str = "", label: str = "", stops: bool = False) -> dict:
    return {"text": text, "label": label, "href": href, "stops": stops}


def _preflight(b: dict, place: dict | None) -> list[dict]:
    """What keeps a robot from starting now, each with its button."""
    from . import safety
    home = f"#/b/{b['id']}"
    if b.get("status") == "archived":
        return [_blocked(W["stop_archived"], home, W["stop_open"], stops=True)]
    out = []
    if not safety.setting("robots_enabled"):
        out.append(_blocked(W["stop_robots"], "#/settings", W["stop_robots_link"]))
    elif b.get("status") == "paused":
        out.append(_blocked(W["stop_paused"], home, W["stop_open"]))
    elif b.get("started"):
        ok, why = safety.allow("run", b, member=True)
        if not ok:
            out.append(_blocked(W["stop_budget"].format(why=str(why).rstrip(". "))))
    if place is None:
        out.append(_blocked(W["stop_place"]))
    elif not place.get("ready"):
        out.append(_blocked(str(place.get("why") or W["stop_place"]), str(place.get("href") or ""),
                            str(place.get("button") or "")))
    return out


def _had(b: dict, t: dict, site: str, url: str) -> dict | None:
    """The dialog's `already`: a login of any business for this site, or a sign-up that was sent to it."""
    rows = [e for e in vault.list_entries() if e["kind"] == "login" and e["has_secret"] and e.get("url")
            and browser.same_site(browser.host_of(e["url"]), site)]
    rows.sort(key=lambda e: not vault._in_scope(e, b["id"]))
    second = {"label": W["already_second"]}
    if rows:
        e, mine = rows[0], vault._in_scope(rows[0], b["id"])
        biz = "" if mine else _user_of(e["scope"], b["id"])
        return {"text": W["already_other" if biz else "already"].format(site=site, name=e["name"], biz=biz),
                "use": {"label": W["already_use"], "href": _login_link(b, t, url, e["name"])}, "second": second}
    sent = R.rows("site=? AND submitted_at IS NOT NULL AND ended_at IS NOT NULL", (site,))
    sent = [r for r in sent if not (r["state"] == "failed" and t["id"] in r["tasks"])]
    if sent:
        return {"text": W["already_sent"].format(site=site, day=_day(sent[-1]["submitted_at"])),
                "use": {"label": W["already_enter"], "href": _login_link(b, t, url)}, "second": second}
    return None


def _login_link(b: dict, t: dict, url: str = "", name: str = "") -> str:
    """The Vault's form for this site's login: the request's own when the task is one."""
    if t.get("vault_name") and vault._task_kind(t) == "login":
        return vault.request_view(t)["action"]["url"]
    return vault.link(name or _free_name(b["id"], browser.site(browser.host_of(url)) or "website", "login"), "login", b["id"],
                      t["id"], url=url)


def their_link(reg: dict) -> str:
    b, t = db.business(reg["business_id"]), _task(reg["task_id"])
    return "" if not b or not t or _site_login(reg) else _login_link(b, t, reg["url"])


def _free_name(bid: str, what: str, tail: str = "") -> str:
    base = "_".join(x for x in (re.sub(r"[^a-z0-9]+", "_", _label(what)).strip("_"), tail) if x)
    taken = {x.lower() for r in db.q("SELECT * FROM vault") for x in (r["name"], *vault.aliases_of(r))}
    return base if base.lower() not in taken else vault.own_name(base, _biz(bid))


def _label(site: str) -> str:
    return phonebox.label_of(site) if "." in site else site.lower()


def dialog(b: dict, t: dict, choices: dict | None = None) -> dict:
    from . import registration_run
    c, bid = _choices(choices), b["id"]
    where, site, bad = _where(b, t, c)
    last, form = _last(bid), bool(where["form_note"])
    joined = R.open_for(bid, site) if site else None
    people, boxes, phones = _profiles(bid), _entries("mailbox", bid), _entries("phone", bid)
    uses = {k: _choose(k, o, c.get(k), last[k]) for k, o in (("profile", people), ("mailbox", boxes), ("phone", phones))}
    before = last["items"]
    items = [] if joined else [{"key": k, "label": W["item"][k][0], "tip": W["item"][k][1],
                                "on": before is None or k in before, "group": "usual"} for k in USUAL]
    if not form and not joined:
        items += [{"key": k, "label": W["item"][k][0], "tip": W["item"][k][1], "on": False, "group": "sensitive"}
                  for k in SENSITIVE]
        items += [{"key": k, "label": d["label"], "tip": W["doc_tip"][k], "on": False, "group": "sensitive"}
                  for k, d in identity.DOCS.items()]
    places = [dict(p) for p in registration_run.places(b)]
    known = {p["value"]: p for p in places}
    asked = c.get("place", last["place"])
    place = asked if asked in known else "auto" if "auto" in known else next(iter(known), "auto")
    cloud = place == "cloud" or place == "auto" and bool((known.get("cloud") or {}).get("ready"))
    tries = c.get("captchas", last["captchas"])
    if tries is None:
        tries = db.get_setting("cloud_browser_captchas", False)

    stops = [_blocked(bad, stops=True)] if bad else []
    at_work = bool(joined) and t["id"] in joined["tasks"]
    if at_work:
        stops.append(_blocked(W["stop_at_work"], stops=True))
    already = None
    if site and not bad and not joined:
        already = _had(b, t, site, where["url"])
        if not uses["profile"]["value"] and len([o for o in people if o["mine"]]) > 1:
            stops.append(_blocked(W["stop_profile"], stops=True))
        if taken := _taken(site, uses["mailbox"]["value"], boxes, bid):
            stops.append(_blocked(taken, stops=True))
    blocked = [*stops, *_preflight(b, known.get(place))]
    note = where["note"]
    second = _yes(c.get("second"))
    hold = already is not None and not second
    out = {
        "title": W["title"],
        "sub": W["sub_joined"].format(site=site) if joined and not at_work else W["sub"].format(name=b["name"]),
        "ok": {"label": W["ok_joined" if joined and not at_work else "ok"], "primary": not note and not hold,
               "disabled": any(x["stops"] for x in blocked) or hold},
        "mine": {"label": W["mine"], "primary": bool(note) and not hold}, "cancel": W["cancel"],
        "have": {"label": W["have"], "href": _login_link(b, t, where["url"] if site else "")},
        "blocked": blocked, "where": where,
        "uses": {"label": W["uses"], **_summary(uses, bool(joined)), **uses, "items": items,
                 "intro_sensitive": "" if joined else W["intro_form" if form else "intro_sensitive"]},
        "place": {"label": W["place"], "summary": str((known.get(place) or {}).get("label") or ""),
                  "about": str((known.get(place) or {}).get("tip") or ""), "value": place, "options": places,
                  "captchas": {"label": W["captchas"], "value": int(_yes(tries)),
                               "options": [{"value": k, "label": v} for k, v in W["captcha"].items()]} if cloud else None},
        "already": already,
        "fixed": [W["fixed_ai"], W["fixed_close"], *([] if registration_run.closed_space() else [W["fixed_open"]])],
    }
    return {"sha": _seen(out, site, second), **out}


def _summary(uses: dict, joined: bool) -> dict:
    """{summary: what was chosen, lacks: what was not, in one sentence}."""
    got, lack = [], []
    for k in ("profile", "mailbox", "phone"):
        first = uses[k]["options"][0]["label"]
        if chosen := next((o["label"] for o in uses[k]["options"] if o["value"] == uses[k]["value"] and o["value"]), ""):
            got.append(chosen)
        elif first != W["choose"]:
            lack.append(W["lack" if first == W["none_yet"] else "lack_which"][k])
    return {"summary": " · ".join(got), "lacks": W["lacks"].format(what=_and(lack)) if lack and not joined else ""}


def _taken(site: str, mailbox_name: str, boxes: list[dict], bid: str) -> str:
    """Another business's agent is signing this very address up there now."""
    row = next((o["row"] for o in boxes if o["value"] == mailbox_name), None) if mailbox_name else None
    address = _address_of(row) if row else ""
    had = _signing(site, address) if address else None
    return W["stop_address"].format(address=address, site=site, biz=_biz(had["business_id"])) if had else ""


def _signing(site: str, address: str, but: int = 0) -> dict | None:
    return next((r for r in R.rows("ended_at IS NULL AND site=? AND id!=? AND lower(address)=?",
                                   (site, but, address.lower())) if address), None)


def _seen(view: dict, site: str, second: bool) -> str:
    """The dialog's sha: what the member read and agrees to."""
    chosen = {k: next((o for o in view["uses"][k]["options"] if o["value"] == view["uses"][k]["value"]), None)
              for k in ("profile", "mailbox", "phone")}
    at = view["place"]["value"]
    place = next(({k: o.get(k) for k in ("value", "label", "tip")} for o in view["place"]["options"] if o["value"] == at), at)
    return _sha([VERSION, site, view["sub"], view["where"], chosen, place, second, view["already"], view["fixed"],
                 [{k: i[k] for k in ("key", "label", "tip", "group")} for i in view["uses"]["items"]],
                 [x["text"] for x in view["blocked"] if x["stops"]]])



router = APIRouter()


def _member(request: Any) -> str:
    if request is None:
        raise HTTPException(403, app_access.WORDS["agent"])
    return app_access._member_only(request)["label"]


def _of_task(tid: int) -> tuple[dict, dict]:
    t = _task(tid)
    b = db.business(t["business_id"]) if t and t.get("business_id") else None
    if not t or not b:
        raise HTTPException(404)
    if t["status"] != "open":
        raise HTTPException(409, W["gone"])
    if not _may_offer(b, t):
        raise HTTPException(409, line(b, t) or W["no_offer"])
    return b, t


def _may_offer(b: dict, t: dict) -> bool:
    """Whether the dialog may be about this task at all."""
    if offer(b, t, free=True):
        return True
    return bool(t.get("vault_name")) and not member_tasks.kind(t) and vault._task_kind(t) in ("login", "api_key") and \
        not vault.is_replace(t)


@router.get("/api/tasks/{tid}/register")
def register_get(tid: int, request: Request = None):
    """The dialog."""
    _member(request)
    b, t = _of_task(tid)
    return dialog(b, t, dict(request.query_params))


@router.post("/api/tasks/{tid}/register")
def register_post(tid: int, body: dict = Body(default={}), request: Request = None):
    who = _member(request)
    b, t = _of_task(tid)
    body = body if isinstance(body, dict) else {}
    choices = _choices(body.get("choices"))
    try:
        out = _confirm(b, t, str(body.get("sha") or ""), choices, body.get("agreed"), who)
    except R.Refused as e:
        raise HTTPException(409, {"said": str(e), "dialog": dialog(b, t, choices)}) from None
    except R.Taken as e:
        words = W["changed"] if e.row["business_id"] == b["id"] else W["stop_address"].format(
            address=e.row.get("address") or "", site=e.row["site"], biz=_biz(e.row["business_id"]))
        raise HTTPException(409, {"said": words, "dialog": dialog(b, t, choices)}) from None
    sync(b["id"])
    return out


@router.post("/api/tasks/{tid}/register/saved")
def register_saved(tid: int, body: dict = Body(default={}), request: Request = None):
    _member(request)
    kind = str((body if isinstance(body, dict) else {}).get("kind") or "")
    reg = R.of_task(tid) or R.of_task(tid, ended=True)
    if not reg and kind == "login":
        t = _task(tid)
        b = db.business(t["business_id"]) if t and t.get("business_id") else None
        return {"go": f"#/b/{b['id']}/tasks?q={tid}", "said": W["have_said"].format(button=W["have_done"][0])} if _second(look(b, t)) else {}
    if kind not in ("mailbox", "phone", "login", "facts") or not reg or \
            reg["ended_at"] and (kind != "login" or time.time() - reg["ended_at"] > JUST_S):
        return {}
    go = {"go": f"#/b/{reg['business_id']}/tasks?q={tid}"}
    if reg["ended_at"]:
        from . import registration
        return {**go, "said": registration.view(reg, True, tid)["line"]}
    sync(reg["business_id"])
    reg = _fresh(reg) or reg
    if kind == "mailbox" and (row := _entry(reg.get("mailbox"), "mailbox", reg["business_id"])):
        _look_first(row, LOOK_S)
    left = next((w for w in _wants(reg) if w["kind"] == kind), None)
    if not left:
        return {**go, "said": _so_far(reg, W["own_done"])}
    if kind == "mailbox" and left.get("entry"):
        return {"said": W["saved_bad"].format(why=left["why"]), "bad": True}
    return {}


def _confirm(b: dict, t: dict, sha: str, choices: dict, agreed_: Any, who: str) -> dict:
    from . import registration
    view = dialog(b, t, choices)
    stop = next((x for x in view["blocked"] if x["stops"]), None)
    if sha != view["sha"]:
        raise R.Refused(W["changed"])
    if stop:
        raise R.Refused(stop["text"])
    if view["ok"]["disabled"]:
        raise R.Refused(view["already"]["text"])
    given = agreed_ if isinstance(agreed_, dict) else {}
    if view["where"]["tick"] and "address" not in (given.get("ticks") or []):
        raise R.Refused(W["need_tick"])
    shown = [i["key"] for i in view["uses"]["items"]]
    keys = [k for k in shown if k in (given.get("items") or [])]
    bid, use = b["id"], {k: view["uses"][k]["value"] or None for k in ("profile", "mailbox", "phone")}
    url, host = read_address(view["where"]["url"])
    site = browser.site(host)
    joined = R.open_for(bid, site)
    if not joined:
        _share(bid, use)
    box = _entry(use["mailbox"], "mailbox", bid) if use["mailbox"] else None
    now = time.time()
    captchas = int(_yes(choices.get("captchas", (view["place"]["captchas"] or {}).get("value")))) if view["place"]["captchas"] \
        else 0
    consent = {"version": VERSION, "at": now, "by": who, "how": f"dialog of task #{t['id']}", "sha": sha,
               "items": [k for k in keys if k in (*USUAL, *SENSITIVE) and k not in ("terms", "mail")],
               "docs": [k for k in keys if k in identity.DOCS], "terms": "terms" in keys, "mail": "mail" in keys,
               "place": view["place"]["value"], "captchas": captchas, **use, "site": site, "added": []}
    given_by = site_of(b, t)
    fields = {"title": str(t.get("title") or "")[:300], "site": site, "url": url,
              "url_by": given_by["by"] if given_by and given_by["url"] == url else "member",
              "place": consent["place"], "captchas": captchas, "profile_id": use["profile"], "mailbox": use["mailbox"],
              "address": _address_of(box) if box else "", "phone": use["phone"], "manual": {},
              "want_kind": vault._task_kind(t) if t.get("vault_name") else "account", "vault_name": t.get("vault_name") or ""}
    out = registration.begin(b, t, fields, consent, who)
    if not joined:
        _tell(bid, t["id"], "told", site, [i["label"] for i in view["uses"]["items"] if i["key"] in keys])
    if box:
        _box_error(box)
    return out


def _share(bid: str, use: dict) -> None:
    """What another business uses is this one's too from now on: the member chose it in the dialog that says so."""
    for kind in ("mailbox", "phone"):
        if use[kind] and not _entry(use[kind], kind, bid):
            try:
                vault.extend(use[kind], business_id=bid)
            except ValueError as e:
                raise R.Refused(str(e)) from None
            if not _entry(use[kind], kind, bid):
                raise R.Refused(W["own_gone"])
    if use["profile"] and not identity.usable(use["profile"], bid):
        try:
            identity.extend(use["profile"], bid)
        except identity.Refused as e:
            raise R.Refused(" ".join(e.errors)) from None


def _tell(bid: str, tid: int | None, words: str, site: str, items: list[str], **kw: Any) -> None:
    text = W[words].format(biz=_biz(bid), site=site, items="; ".join(items) or W["told_nothing"], **kw)
    db.notify(bid, "info", f"{text} {W['told_stop']}", task_id=tid)
    events.emit("user", text, business_id=bid, data={"task_id": tid, "category": ASK})


def notice_actions(task_id: int | None) -> list[dict]:
    """The buttons of a notification about a task whose registration is open: Stop the agent (app.notifications)."""
    reg = R.of_task(task_id) if task_id else None
    return [] if not reg else [{"op": "stop", "label": W["stop"], "tip": W["stop_tip"], "quiet": True,
                                "confirm": W["stop_ask"], "path": f"registrations/{reg['id']}/stop", "body": {}}]



def _unit(item: str) -> str:
    """What a yes is about: a stored fact, a document kind, the registration's address or number, or an item of the dialog."""
    k = identity.base(str(item or ""))
    return {"username": "email", "phone_national": "phone"}.get(k, k)


def _name(key: str) -> str:
    """A field's name for the member."""
    return W["own_key"].get(key) or identity.label(key)


def _given(reg: dict, item: str) -> float:
    c = reg.get("consent") or {}
    if not c or c.get("ended") or reg.get("ended_at"):
        return 0.0
    u = _unit(item)
    whole = identity.CONSENT_ITEM.get(u, u)
    if u in ("terms", "mail"):
        ok = bool(c.get(u))
    elif u == "documents":
        ok = bool(c.get("docs"))
    else:
        ok = u in (c.get("docs") or []) if u in identity.DOCS else whole in (c.get("items") or [])
    at = float(c.get("at") or 0) if ok else 0.0
    for a in c.get("added") or []:
        keys = a.get("keys") or [a.get("item")]
        if u in keys or any(identity.CONSENT_ITEM.get(k) == u for k in keys):
            at = max(at, float(a.get("at") or 0))
    return at


def agreed(reg: dict, item: str) -> bool:
    """Whether the member allowed this for the registration: an item of the dialog, a field's name, a document kind, `terms` or `mail`."""
    got = _fresh(reg)
    return bool(got) and (item == "password" or _given(got, item) > 0)


def _wait_s(reg: dict, item: str) -> int:
    """Seconds until a sensitive item may be used: WAIT_S from its yes, or from the yes to another host, whichever came last."""
    if identity.CONSENT_ITEM.get(_unit(item)) not in PROTECTED:
        return 0
    at = max(_given(reg, item), float(reg["facts"].get("host_at") or 0))
    return max(0, math.ceil(at + WAIT_S - time.time()))


def _add(reg: dict, item: str, how: str, keys: list[str] | None = None) -> dict:
    """The consent with one more entry (what was adopted or allowed later, when and how)."""
    c = dict(reg["consent"])
    c["added"] = [*(c.get("added") or []), {"item": item, "at": time.time(), "how": how, **({"keys": keys} if keys else {})}]
    return c


def _pid(reg: dict) -> str | None:
    return reg["profile_id"] if identity.usable(reg.get("profile_id"), reg["business_id"]) else None


def _fixed(reg: dict) -> bool:
    return any(_given(reg, k) for k in (*SENSITIVE, "documents", *identity.FACTS) if identity.CONSENT_ITEM.get(k, k) in PROTECTED)


def _on_form(reg: dict) -> bool:
    return bool(form_site(reg["url"]))



_boxes: dict[tuple[str, float], dict] = {}
_boxes_lock = threading.Lock()


def _off() -> bool:
    """HCB_REGISTRATION_SYNC=off: nothing runs in the background (the tests call sync and look_at themselves)."""
    return os.environ.get("HCB_REGISTRATION_SYNC", "on") == "off"


def look_at(row: dict) -> str:
    key = (row["name"], vault.saved_at(row))
    try:
        got = mailbox.try_login(vault.spec_of(row), row.get("username") or "", vault.secret(row["name"]))
        err = "" if got.get("ok") else str(got.get("error") or "unreachable")
    except Exception:
        err = "unreachable"
    with _boxes_lock:
        was = _boxes.get(key) or {}
        now = {"at": time.time(), "error": err, "n": (was.get("n") or 0) + 1 if err == "unreachable" else 0}
        while len(_boxes) >= BOXES_MAX and key not in _boxes:
            _boxes.pop(next(iter(_boxes)))
        _boxes[key] = now
    if _told_error(was) != _told_error(now):
        needs_changed()
    return err


def _told_error(got: dict) -> str:
    err = got.get("error") or ""
    return "" if err == "unreachable" and (got.get("n") or 0) < BOX_TRIES else err


def _box_error(row: dict, wait: float = 0.0) -> str:
    key = (row["name"], vault.saved_at(row))
    now = time.time()
    with _boxes_lock:
        got = _boxes.get(key) or {}
        good = BOX_AGAIN_S if got.get("error") == "unreachable" else BOX_TTL_S
        look = not _off() and not (got.get("at") and now - got["at"] < good) and now - (got.get("busy") or 0) > BOX_AGAIN_S
        if look:
            _boxes[key] = {**got, "busy": now}
    if look:
        t = threading.Thread(target=look_at, args=(dict(row),), daemon=True, name="registration-mailbox")
        try:
            t.start()
            if wait and not got.get("at"):
                t.join(wait)
        except RuntimeError:
            pass
        with _boxes_lock:
            got = _boxes.get(key) or got
    return _told_error(got)


def _look_first(row: dict, wait: float) -> None:
    """Waits until a mailbox that was just saved was tried once, whoever does it."""
    key, end = (row["name"], vault.saved_at(row)), time.time() + wait
    while not _off() and time.time() < end:
        _box_error(row)
        with _boxes_lock:
            if (_boxes.get(key) or {}).get("at"):
                return
        time.sleep(0.2)


def _box_words(row: dict, err: str) -> str:
    sp = vault.spec_of(row)
    why = mailbox.words(err, server=mailbox.server_label(sp), folder=sp.get("folder") or "INBOX") or err
    p = mailbox.preset_for(sp.get("host"))
    if err == "login_refused" and p and p.get("how"):
        why += f". {p['how']}"
    return why.rstrip(". ")


def _address(reg: dict) -> str:
    return "" if reg["address"].lower() in (reg["facts"].get("not_address") or []) else reg["address"]


def _box(reg: dict, wait: float = 0.0) -> dict:
    """The registration's mailbox: {ok, entry, why}."""
    if reg["manual"].get("mail") and _address(reg):
        return {"ok": True, "entry": None, "why": ""}
    row = _entry(reg.get("mailbox"), "mailbox", reg["business_id"])
    if not row or not _address(reg):
        return {"ok": False, "entry": None, "why": ""}
    err = _box_error(row, wait)
    return {"ok": not err, "entry": row, "why": _box_words(row, err) if err else ""}


def _phone(reg: dict) -> dict:
    if reg["manual"].get("phone"):
        return {"ok": True, "entry": None, "why": ""}
    row = _entry(reg.get("phone"), "phone", reg["business_id"])
    st = phonebox.state(row) if row else {"ok": False, "words": ""}
    return {"ok": st["ok"], "entry": row, "why": "" if st["ok"] else str(st["words"]).rstrip(". ")}


def _wanted_facts(reg: dict) -> tuple[list[str], list[str], dict]:
    """(every stored fact the site's fields need, the document kinds, what of both is missing)."""
    n = reg["needs"]
    keys = [k for k in n.get("facts") or [] if k in identity.CONSENT_ITEM and k not in identity.REGISTRATION_KEYS]
    up = reg["facts"].get("uploaded") or {}
    docs = [k for k in n.get("docs") or [] if k in identity.DOCS and float(up.get(k) or 0) < float(n.get("at") or 0)]
    if docs and _by_hand(reg):
        docs = []
    lack = identity.missing(_pid(reg), keys, docs, str(reg["id"]))
    want = set(identity.base(k) for k in keys) | set(lack["facts"])
    return [k for k in identity.FACTS if k in want], [k for k in identity.DOCS if k in docs], lack


def _agree_units(reg: dict) -> list[dict]:
    """What waits for the member's own yes, or is allowed and not saved yet: [{key, have, agreed, seen}]."""
    facts, docs, lack = _wanted_facts(reg)
    n = reg["needs"]
    seen, no = n.get("seen") or {}, n.get("off") or {}
    home = next((s for k, s in seen.items() if k.startswith("home_")), None)
    out = [{"key": k, "have": True, "agreed": False, "seen": seen.get(k)} for k in ("email", "phone")
           if n.get({"email": "mailbox"}.get(k, k)) and not _given(reg, k) and k not in no]
    for k in (*facts, *docs):
        item, ok = identity.CONSENT_ITEM[k], _given(reg, k) > 0
        have = k not in lack["facts"] and k not in lack["docs"]
        if k in no or ok and (have or item not in PROTECTED):
            continue
        at = seen.get(k) or (home if k.startswith("home_") else None)
        if item in PROTECTED and (not at or _on_form(reg)):
            continue
        out.append({"key": k, "have": have, "agreed": ok, "seen": at})
    return out


def _wants(reg: dict) -> list[dict]:
    """Everything this registration waits for from the member, first one first: [{kind, ref, category, label, …}]."""
    if reg["ended_at"] or reg["state"] == "finishing":
        return []
    if R.is_access(reg):
        from . import connection_ask
        return connection_ask.wants(reg)
    rid, out, names = reg["id"], [], W["names"]

    def add(kind: str, ref: str, category: str, label: str, **kw: Any) -> None:
        out.append({"kind": kind, "ref": ref, "category": category, "label": label, **kw})
    ex = reg["facts"].get("exists") or {}
    if ex and not ex.get("answer"):
        add("exists", f"exists:{rid}", ASK, names["exists"].format(site=reg["site"]))
        return out
    if ex.get("answer") == "login":
        if not _site_login(reg):
            add("login", f"need:login:{rid}", NEED, names["login"])
        return out
    if (wall := reg["facts"].get("wall")) and not wall.get("answer"):
        add("wall", f"wall:{rid}", ASK, names["wall"])
        return out
    box = _box(reg)
    if not box["ok"]:
        add("mailbox", "need:mailbox", NEED, names["address" if _known_address(reg) and not box["entry"] else "mailbox"], **{k: box[k] for k in ("entry", "why")})
    if reg["needs"].get("phone") and not (ph := _phone(reg))["ok"]:
        add("phone", "need:phone", NEED, names["phone"], **{k: ph[k] for k in ("entry", "why")})
    _f, _d, lack = _wanted_facts(reg)
    keys = [k for k in lack["facts"] if identity.CONSENT_ITEM[k] not in PROTECTED and _given(reg, k)]
    if keys:
        pid = _pid(reg)
        more = pid and len([p for p in identity.profiles(reg["business_id"])]) > 1
        add("facts", f"need:facts:{pid}" if more else "need:facts", NEED, names["facts"], keys=keys)
    if units := _agree_units(reg):
        add("agree", f"agree:{rid}", ASK, ", ".join(_name(u["key"]) for u in units), units=units)
    if qs := _unanswered(reg):
        add("questions", f"questions:{rid}", ASK, names["questions"], questions=qs)
    if h := next((h for h, v in reg["hosts"].items() if v == "asked"), ""):
        add("host", f"host:{rid}", ASK, names["host"].format(host=h), host=h)
    if docs := _files_open(reg):
        add("files", f"files:{rid}", ASK, names["files"].format(site=reg["site"]), docs=docs)
    return out


def _files_open(reg: dict) -> list[str]:
    docs = [k for k in reg["needs"].get("docs") or [] if k in identity.DOCS and k not in (reg["needs"].get("off") or {})]
    if not docs or reg["submitted_at"] or reg["facts"].get("files") or not _by_hand(reg) or _fixed(reg):
        return []
    return docs


def _other(bid: str) -> tuple[str, str]:
    """(the place, its name) the agent goes on in when it leaves the member's own computer."""
    from . import registration_run
    where = registration_run._auto(bid)
    label = next((p["label"] for p in registration_run.places(db.business(bid) or {"id": bid}) if p["value"] == where), "")
    return where, label[:1].lower() + label[1:] if label[:4] == "This" else label


def _unanswered(reg: dict) -> list[dict]:
    return [q for q in reg["asked"] if str(q.get("n")) not in reg["answers"]]


def _code_box(reg: dict) -> dict | None:
    from . import registration_mail
    box = registration_mail.code_box(reg)
    return box if box and not box["ready"] else None


def _mail_rows(reg: dict) -> dict[str, dict]:
    """The rows the mail part keeps for this registration (whose sender, whose text, a letter)."""
    from . import registration_mail
    return dict(registration_mail.rows(reg) or {})


def standing(reg: dict) -> list[dict]:
    """What the registration still waits for from the member, first one first: [{kind, ref, label, button, tip, href, task_id}]."""
    got = _fresh(reg)
    if not got:
        return []
    out = []
    bid = got["business_id"]
    tasks = {(t["category"], t["ref"]): t for t in db.q(
        "SELECT * FROM tasks WHERE business_id=? AND category IN (?,?) AND created_by=? AND status='open' ORDER BY id",
        (bid, NEED, ASK, member_tasks.BY))}
    for w in _wants(got):
        t = tasks.get((w["category"], w["ref"]))
        href = _need_link(got, w) if w["category"] == NEED else ""
        out.append({"kind": w["kind"], "ref": w["ref"], "label": w["label"], "button": _need_button(w),
                    "tip": t["title"] if t else w["label"], "task_id": t["id"] if t else None,
                    "href": href or task_views.question_href(t["id"] if t else got["task_id"] or 0)})
    if not got["ended_at"] and got["state"] != "finishing":
        if box := _code_box(got):
            out.append({"kind": "code", "ref": f"code:{got['id']}", "label": W["names"]["code"].format(site=got["site"]),
                        "button": box["button"], "tip": box["hint"], "task_id": got["task_id"],
                        "href": task_views.question_href(got["task_id"] or 0)})
        for ref, row in _mail_rows(got).items():
            t = tasks.get((ASK, ref))
            kind = ref.partition(":")[0]
            out.append({"kind": kind, "ref": ref, "label": W["names"][kind].format(site=got["site"]), "button": W["button_answer"],
                        "tip": row["title"], "task_id": t["id"] if t else None,
                        "href": task_views.question_href(t["id"] if t else got["task_id"] or 0)})
    return out



def _need_button(w: dict) -> str:
    if w.get("button"):
        return w["button"]
    return W["button_answer"] if w["category"] != NEED else W[f"link_{w['kind']}{'_fix' if w.get('entry') else ''}"]


def _need_link(reg: dict, w: dict) -> str:
    """The page on which a need is met."""
    if w.get("href"):
        return w["href"]
    bid = reg["business_id"]
    if w["kind"] in ("mailbox", "phone"):
        name = w["entry"]["name"] if w.get("entry") else _need_name(reg, w["kind"])
        return vault.link(name, w["kind"], bid, reg["task_id"])
    if w["kind"] == "facts":
        return identity.link(_pid(reg), w["keys"], bid, reg["task_id"])
    if w["kind"] == "login":
        t = _task(reg["task_id"])
        if t and t["status"] == "open" and t.get("vault_name") and vault._task_kind(t) == "login":
            return vault.request_view(t)["action"]["url"]
        return vault.link(_need_name(reg, "login"), "login", bid, reg["task_id"], url=reg["url"])
    return ""


def _need_name(reg: dict, kind: str, name: str = "") -> str:
    """The name the form is opened with: a free one, the same as long as the need stands (what is saved under it is this registration's: _adopt), or the `name` another one that waits for the same has."""
    names = reg["facts"].get("need_name") or {}
    if names.get(kind) and (not name or names[kind] == name):
        return names[kind]
    name = name or _free_name(reg["business_id"], reg["site"] if kind == "login" else kind, "login" if kind == "login" else "")
    reg["facts"]["need_name"] = {**names, kind: name}
    R.note(reg["id"], "need_name", reg["facts"]["need_name"])
    return name


def _saved(reg: dict, kind: str) -> list[dict]:
    """The entries or sets of details that would meet a need, this business's first: the member uses one with a click."""
    bid = reg["business_id"]
    if kind == "facts":
        keys = [k for k in reg["needs"].get("facts") or [] if identity.CONSENT_ITEM.get(k) not in PROTECTED]
        return [o for o in _profiles(bid) if o["value"] != reg.get("profile_id")
                and not identity.missing(o["value"], keys)["facts"]] if keys else []
    out = _entries(kind, bid)
    if kind == "phone":
        return [o for o in out if phonebox.state(o["row"])["ok"] and o["value"] != reg.get("phone")]
    return [o for o in out if o["value"] != reg.get("mailbox") and _fits(reg, _address_of(o["row"]))]


def _sent(reg: dict) -> bool:
    """Whether the form may have gone out with the registration's address: then it keeps it."""
    return bool(reg["submitted_at"] and reg["address"]) and (reg["facts"].get("exists") or {}).get("answer") != "other"


def _known_address(reg: dict) -> str:
    """The address the site has an account for, while the registration waits for another one."""
    ex = reg["facts"].get("exists") or {}
    return _plain(ex.get("address"), 200) if ex.get("answer") == "other" else ""


def _fits(reg: dict, address: str) -> bool:
    """Whether an address may be this registration's: not one the site knows already, and none but the one it was sent with; nor one another registration is signing up there."""
    a = address.strip().lower()
    if not a or a in (reg["facts"].get("not_address") or []):
        return False
    if _sent(reg):
        return a == reg["address"].lower()
    return not _signing(reg["site"], a, reg["id"])


def _rows(bid: str, regs: list[dict]) -> tuple[dict[str, dict], dict[str, dict], dict[int, list[str]]]:
    """(the need rows, the question rows — each as member_tasks.sync wants them —, what each registration waits for)."""
    needs: dict[str, dict] = {}
    asks: dict[str, dict] = {}
    left: dict[int, list[str]] = {}
    waits: dict[str, list[tuple[dict, dict]]] = {}
    for reg in regs:
        left[reg["id"]] = []
        for w in _wants(reg):
            left[reg["id"]].append(w["ref"])
            if w["category"] == NEED:
                waits.setdefault(w["ref"], []).append((reg, w))
            elif w["category"] == ASK:
                asks[w["ref"]] = _ask_row(reg, w)
        if reg["state"] != "finishing":
            if _code_box(reg):
                left[reg["id"]].append(f"code:{reg['id']}")
            for ref, row in _mail_rows(reg).items():
                left[reg["id"]].append(ref)
                asks[ref] = row
    for ref, pairs in waits.items():
        needs[ref] = _need_row(ref, pairs)
    return needs, asks, left


def _optional(regs: list[dict]) -> str:
    from .orchestrator import optional_item
    return W["optional"] if regs and all(optional_item(r["title"]) for r in regs) else ""


def _need_row(ref: str, pairs: list[tuple[dict, dict]]) -> dict:
    reg, w = pairs[0]
    if R.is_access(reg):
        from . import connection_ask
        return connection_ask.need_row(reg, w)
    regs = [r for r, _w in pairs]
    for r in regs[1:]:
        if w["kind"] in ("mailbox", "phone") and not w.get("entry"):
            _need_name(r, w["kind"], _need_name(reg, w["kind"]))
    sites = _and(_once(r["site"] for r in regs))
    at = W["at_one" if len(regs) == 1 else "at_many"].format(sites=sites)
    kind, href = w["kind"], _need_link(reg, w)
    link = {"title": _need_button(w), "url": href}
    if kind == "login":
        return {"title": _optional(regs) + W["need_login"].format(site=reg["site"]),
                "body": W["need_login_body"].format(site=reg["site"]), "checklist": True, "links": [link],
                "about": f"login:{(reg['facts'].get('exists') or {}).get('at')}"}
    entry, why = w.get("entry"), w.get("why") or ""
    use = [] if entry else _saved(reg, kind)
    known = [(r["site"], a) for r in regs if (a := _known_address(r))] if kind == "mailbox" and not entry else []
    if kind == "mailbox" and entry:
        title = W["need_mailbox_fix"].format(address=reg["address"], at=at)
        body = W["need_mailbox_fix_body"].format(why=why)
    elif kind == "phone" and entry:
        title, body = W["need_phone_fix"].format(at=at), why + "." + W["need_phone_body"].partition("\n")[2]
    elif kind == "facts":
        keys = _once(k for _r, x in pairs for k in x["keys"])
        title = W["need_facts"].format(at=at)
        body = W["need_facts_body"].format(what=_points(identity.label(k) for k in keys))
    else:
        title, body = W[f"need_{kind}"].format(at=at), W[f"need_{kind}_body"]
        if kind == "mailbox" and _sent(reg):
            body = W["need_mailbox_sent"].format(address=_plain(reg["address"])) + "\n\n" + body
        if known:
            title = W["need_other"].format(at=at)
            body = "\n".join(W["need_other_body"].format(site=s, address=a) for s, a in known) + "\n\n" + body
    if use:
        body += "\n\n" + W["need_use"]
    note = _plain(reg["needs"].get("note")) if kind == "facts" else ""
    body += (W["waits"].format(sites=sites) if len(regs) > 1 else "") + (W["agent_says"].format(note=note) if note else "")
    ids = sorted(r["id"] for r in regs)
    return {"title": _optional(regs) + title, "body": body, "checklist": True,
            "links": [] if use else [link],
            "about": db.jdump([ref, ids, entry["name"] if entry else "", why, sorted(w.get("keys") or []), *([known] if known else [])]),
            "bell": title + "."}


def _ask_row(reg: dict, w: dict) -> dict:
    site, kind = reg["site"], w["kind"]
    if kind == "exists":
        ex = reg["facts"].get("exists") or {}
        at, said = ex.get("at"), _robot_words(ex.get("evidence"))
        title = W["exists"].format(site=site, address=_plain(ex.get("address") or reg["address"], 200) or W["this_address"])
        return {"title": title, "body": W["exists_body"] + (W["agent_says"].format(note=said) if said else ""),
                "options": [W["exists_login"], W["exists_other"], W["exists_stop"]], "about": f"exists:{at}", "bell": title}
    if kind == "agree":
        what = ", ".join(_name(u["key"]) for u in w["units"])
        title = W["agree"].format(site=site, items=what)
        note = _plain(reg["needs"].get("note"))
        return {"title": title[:300], "body": W["agree_body"].format(site=site, fields=_agree_fields(w["units"])) +
                (W["agent_says"].format(note=note) if note else ""),
                "about": db.jdump([[u["key"], u["have"], u["agreed"]] for u in w["units"]]),
                "bell": W["agree_bell"].format(site=site, items=what)}
    if kind == "questions":
        qs = w["questions"]
        own = [q for q in qs if not q.get("seen")]
        title = W[("questions_agent" if own else "questions") + ("_one" if len(qs) == 1 else "")].format(site=site, n=len(qs))
        body = [W[k].format(site=site, list=_points(_plain(q["text"]) for q in part)) for k, part in (
            ("questions_body_agent", own), ("questions_body", [q for q in qs if q.get("seen")])) if part]
        return {"title": title, "body": "\n\n".join(body),
                "about": db.jdump([[q["n"], q["text"]] for q in qs]), "bell": title if own else W["questions_bell"].format(site=site)}
    if kind == "wall":
        from . import registration_run
        title, why = W["wall"].format(site=site), registration_run._place_why(reg["business_id"], "member")
        return {"title": title, "body": W["wall_body"].format(site=site) + (W["wall_connect"].format(why=why) if why else ""),
                "options": [W["wall_yes"], W["wall_no"]], "about": f"wall:{reg['facts']['wall'].get('at')}", "bell": title}
    if kind == "files":
        title, what = W["files"].format(site=site), _and(_name(k) for k in w["docs"])
        return {"title": title, "body": W["files_body"].format(what=what, other=_other(reg["business_id"])[1]),
                "options": [W["files_mine"], W["files_other"]], "about": f"files:{','.join(w['docs'])}", "bell": title}
    host = w["host"]
    wrong = looks_wrong(browser.site(host), [reg["site"], reg["title"]])
    warn = "" if not wrong else W["host_warn"].format(
        warn=W["warn_name"].format(name=wrong["name"]) if wrong["name"] and _poses(browser.site(host)) else "")
    return {"title": W["host"].format(host=host), "body": W["host_body"].format(site=site, host=host) + warn.rstrip(),
            "options": [W["host_yes"], W["host_no"]], "about": f"host:{host}", "bell": W["host"].format(host=host)}


def _agree_fields(units: list[dict]) -> str:
    out = []
    for u in units:
        s = u.get("seen") or {}
        label = _name(u["key"])
        page = browser.host_of(s.get("url")) or ""
        out.append(W["agree_field"].format(label=label, field=_plain(s["label"], LABEL_MAX), page=page)
                   if s.get("label") and page else label)
    return _points(out)


def _points(lines: Iterable[str]) -> str:
    """One line for each: a card draws these rows as plain text, never as mark-up (register.js isAsk)."""
    return "\n".join(W["point"].format(text=x) for x in lines)


def _unseen(qs: list[dict]) -> str:
    own = [q for q in qs if not q.get("seen")]
    return "" if not own else W["questions_unseen"] if len(own) == len(qs) else \
        W["questions_some_unseen"].format(list=", ".join(f"“{_plain(q['text'])[:80]}”" for q in own))


def need_actions(reg: dict, kind: str) -> list[dict]:
    path = f"registrations/{reg['id']}/own_address"
    what = {"mailbox": "mail", "phone": "phone", "facts": "details"}.get(kind)
    if not what:
        return []
    out = []
    fixing = kind != "facts" and reg.get(kind) and _entry(reg.get(kind), kind, reg["business_id"])
    saved = [] if fixing else _saved(reg, kind)
    for i, o in enumerate(saved[:6]):
        label = f"“{o['row']['label']}”" if kind == "facts" else _label_of(o["row"])
        words = W["use" if o["mine"] else "use_too"].format(label=label, biz=_biz(reg["business_id"]))
        out.append({"op": "use", "label": words, "tip": W["use_tip"], "main": i == 0, "path": path,
                    "body": {"kind": what, "entry": o["value"], "all": True}})
    if saved:
        w = {"kind": kind, "entry": None, "keys": [k for k in _wanted_facts(reg)[2]["facts"]
                                                  if identity.CONSENT_ITEM[k] not in PROTECTED]}
        more = identity.link("new", w["keys"], reg["business_id"], reg["task_id"]) if kind == "facts" else _need_link(reg, w)
        out.append({"op": "more", "label": W[f"link_{kind}_more"], "tip": W[f"link_{kind}_more"], "quiet": True, "href": more})
    if kind != "facts":
        k = f"own_{what}"
        out.append({"op": "own_address", "label": W[k], "tip": W[f"{k}_tip"], "quiet": True, "path": path,
                    "body": {"kind": what, "all": True},
                    "ask": {"title": W[f"{k}_title"], "intro": W[f"{k}_intro"], "hint": "", "ok": W["own_ok"],
                            "cancel": W["own_cancel"], "missing": W["own_missing"],
                            "fields": [{"name": "value", "label": W[f"{k}_field"], "type": "line", "value": "", "need": True,
                                        "inputmode": "email" if what == "mail" else "tel"}]}})
    return out


def _row_need(t: dict) -> tuple[dict, dict] | None:
    """The first registration that waits for this row, and its need."""
    for reg in R.open_rows(t.get("business_id")):
        for w in _wants(reg):
            if w["ref"] == t.get("ref"):
                return reg, w
    return None


def _need_actions(t: dict) -> list[dict]:
    got = _row_need(t)
    return need_actions(got[0], got[1]["kind"]) if got else []



_lock = threading.RLock()


def sync(bid: str | None = None) -> None:
    """The rows of both categories as they should be now, for one business or all of them; and each registration that has nothing left to wait for goes on."""
    regs: dict[str, list[dict]] = {}
    for r in R.open_rows(bid):
        regs.setdefault(r["business_id"], []).append(r)
    had = db.q("SELECT DISTINCT business_id FROM tasks WHERE category IN (?,?) AND created_by=? AND (status='open' OR about!='')"
               + (" AND business_id=?" if bid else ""), (NEED, ASK, member_tasks.BY, *((bid,) if bid else ())))
    go: list[dict] = []
    for b in _once([*regs, *(r["business_id"] for r in had)]):
        try:
            with _lock:
                go += _sync_one(b, [r for r in (_fresh(x) for x in regs.get(b, [])) if r and not r["ended_at"]])
        except Exception as e:
            events.emit("error", f"what a registration waits for was not looked at: {type(e).__name__}: {e}"[:400],
                        business_id=b)
    for reg in go:
        from . import registration
        try:
            registration.go_on(reg, W["why_ready"])
        except Exception as e:
            events.emit("error", f"a registration did not go on: {type(e).__name__}: {e}"[:400], business_id=reg["business_id"])


def _sync_one(bid: str, regs: list[dict]) -> list[dict]:
    """The tasks of one business; the registrations that have nothing left to wait for."""
    go: list[dict] = []
    regs = [_adopt(r) for r in regs]
    needs, asks, left = _rows(bid, regs)
    _ask_again(bid, [ref for ref, row in asks.items() if row.get("options")])
    member_tasks.sync(NEED, bid, needs, done=bool(regs))
    member_tasks.sync(ASK, bid, asks)
    for reg in regs:
        stood = reg["facts"].get("stood")
        if left[reg["id"]]:
            if not stood:
                R.note(reg["id"], "stood", True)
            continue
        if stood:
            R.note(reg["id"], "stood", None)
        if reg["state"] == "waiting" or stood and (reg["state"] == "running" or
                                                   reg["state"] == "member" and not _handed(reg)):
            go.append(reg)
    return go


def _ask_again(bid: str, refs: list[str]) -> None:
    gone = [r["id"] for r in db.q("SELECT id, ref FROM tasks WHERE business_id=? AND category=? AND created_by=? AND status='dismissed' "
                                  "AND about!=''", (bid, ASK, member_tasks.BY)) if r["ref"] in refs] if refs else []
    for tid in gone:
        db.x("UPDATE tasks SET about='' WHERE id=?", (tid,))


def _handed(reg: dict) -> bool:
    """A page of this registration is in the member's hands: the give-back goes on by itself."""
    runs = _once([*reg["runs"], reg.get("run_id")])
    return bool(runs) and bool(db.q1(
        "SELECT 1 FROM tasks WHERE business_id=? AND status='open' AND category IN ('browser_handoff','browser_session') AND "
        f"run_id IN ({','.join('?' for _ in runs)})", (reg["business_id"], *runs)))


def steps_in(reg: dict) -> list[dict]:
    rows = [r for r in db.q("SELECT * FROM vault WHERE kind='signin' AND url!=''") if vault._in_scope(r, reg["business_id"])
            and browser.same_site(browser.host_of(r["url"]), reg["site"])]
    return [r for r in rows if (vault.spec_of(r).get("steps") or [{}])[0].get("type") == "sso"]


def _site_login(reg: dict) -> dict | None:
    ex = reg["facts"].get("exists") or {}
    rows = [r for r in db.q("SELECT * FROM vault WHERE kind='login' AND url!=''") if vault._in_scope(r, reg["business_id"])
            and vault._has_value(r) and browser.same_site(browser.host_of(r["url"]), reg["site"])]
    same = [r for r in rows if str(r.get("username") or "").strip().lower() == str(ex.get("address") or "").lower() != ""]
    return next(iter(same or [r for r in rows if vault.saved_at(r) >= float(ex.get("at") or 0)] or steps_in(reg)), None)


def _since(reg: dict) -> float:
    return max(float(reg["created_at"] or 0), float((reg["facts"].get("exists") or {}).get("answered_at") or 0))


def _adopt(reg: dict) -> dict:
    if R.is_access(reg):
        return reg
    ex = reg["facts"].get("exists") or {}
    if ex.get("answer") == "login" and (e := _site_login(reg)) and vault.saved_at(e) < float(ex.get("at") or 0):
        R.note(reg["id"], "exists", {**ex, "at": vault.saved_at(e)})
        reg = _fresh(reg) or reg
    if reg["state"] == "finishing" or ex and ex.get("answer") in (None, "", "login"):
        return reg
    bid, names = reg["business_id"], reg["facts"].get("need_name") or {}
    for kind in ("mailbox", "phone"):
        had = _entry(reg.get(kind), kind, bid)
        if reg["manual"].get("mail" if kind == "mailbox" else "phone") or had and (kind == "phone" or _address(reg)) or \
                kind == "phone" and not reg["needs"].get("phone"):
            continue
        mine = [o["row"] for o in _entries(kind, bid) if o["mine"]]
        met = vault.met(names.get(kind) or "", bid)
        row = had or next((r for r in mine if met and r["name"] == met["name"]), None) or \
            (mine[0] if len(mine) == 1 and float(mine[0]["updated_at"] or 0) >= _since(reg) else None)
        if row and (kind == "phone" or _fits(reg, _address_of(row))):
            reg = _take(reg, kind, row, "saved for this registration") or reg
    if not _pid(reg) and reg["needs"].get("facts"):
        mine = [p for p in identity.profiles(bid)]
        made = [p for p in mine if str(p.get("made_for") or "").startswith(f"task:{reg['task_id']}|")]
        one = made[-1] if made else mine[0] if len(mine) == 1 and float(mine[0]["updated_at"] or 0) >= _since(reg) else None
        if one:
            reg = R.put(reg["id"], profile_id=one["id"], consent=_add(reg, "profile", "saved for this registration")) or reg
    return reg


def _take(reg: dict, kind: str, row: dict, how: str) -> dict | None:
    """A saved mailbox or phone becomes the registration's."""
    manual = {k: v for k, v in reg["manual"].items() if k != ("mail" if kind == "mailbox" else "phone")}
    fields: dict[str, Any] = {kind: row["name"], "manual": manual, "consent": _add(reg, f"{kind}:{row['name']}", how)}
    if kind == "mailbox":
        fields["address"] = _address_of(row)
    if not (got := _put(reg, **fields)):
        return None
    names = {k: v for k, v in (got["facts"].get("need_name") or {}).items() if k != kind}
    if names != (got["facts"].get("need_name") or {}):
        R.note(reg["id"], "need_name", names or None)
    return _fresh(reg)


def _put(reg: dict, **fields: Any) -> dict | None:
    """R.put for an address: one that is being signed up on the site already is no fault but an answer (None)."""
    try:
        return R.put(reg["id"], **fields)
    except sqlite3.IntegrityError:
        db.connect().rollback()
        return None


_due: set[str] = set()
_due_lock = threading.Lock()


def needs_changed(bid: str | None = None) -> None:
    """`sync` in a moment, on a thread of its own: something a registration may wait for was saved, tested or answered."""
    if _off():
        return
    with _due_lock:
        first = not _due
        _due.add(bid or "")
        if not first:
            return
    try:
        threading.Thread(target=_later, daemon=True, name="registration-needs").start()
    except RuntimeError:
        with _due_lock:
            _due.clear()


def _later() -> None:
    time.sleep(SETTLE_S)
    with _due_lock:
        got = sorted(_due)
        _due.clear()
    try:
        for bid in [None] if "" in got else got:
            sync(bid)
    except Exception as e:
        events.emit("error", f"what the registrations wait for was not looked at: {type(e).__name__}")


def _on_registration(reg: dict) -> None:
    c = reg.get("consent") or {}
    if reg["state"] == "stopped" and c and not c.get("ended"):
        R.put(reg["id"], consent={**c, "ended": time.time()})
        return
    needs_changed(reg["business_id"])


def _on_details(_pid_: str) -> None:
    needs_changed()


def _on_phone(_what: str, _id: str) -> None:
    needs_changed()


for _hooks, _fn in ((R.ON_CHANGE, _on_registration), (identity.ON_CHANGE, _on_details), (phonebox.ON_CHANGE, _on_phone)):
    if _fn not in _hooks:
        _hooks.append(_fn)



def _names(keys: Iterable[str]) -> list[str]:
    return [str(k).strip().lower() for k in keys or [] if str(k).strip()]


def _checked(keys: Iterable[str], docs: Iterable[str]) -> tuple[list[str], list[str]]:
    keys, docs = _once(_names(keys)), _once(_names(docs))
    known = (*identity.FACTS, *identity.DERIVED, *identity.REGISTRATION_KEYS)
    for k in keys:
        if k not in known:
            raise R.Refused(W["r_key"].format(key=_plain(k, 40), names=", ".join(known)))
    for k in docs:
        if k not in identity.DOCS:
            raise R.Refused(W["r_doc"].format(kind=_plain(k, 40), names=", ".join(identity.DOCS)))
    return keys, docs


def _own_page(reg: dict, page: Any) -> dict:
    """The last `form_probe` answer when it is of this registration's site ({}: none was read, or another site's)."""
    p = page if isinstance(page, dict) else {}
    h = browser.host_of(p.get("url"))
    return p if h and (browser.same_site(h, reg["site"]) or reg["hosts"].get(h) == "yes") else {}


def _field_for(page: dict, key: str) -> dict | None:
    """The field on the page that asks for this: {label, url}; None when no visible one does."""
    words, doc = identity.field_words(key), key in identity.DOCS
    for f in page.get("files" if doc else "fields") or []:
        if not isinstance(f, dict) or f.get("disabled"):
            continue
        texts = [f.get(k) for k in (("label", "name") if doc else ("label", "name", "autocomplete", "hint", "near"))]
        if identity.names_field(words, texts):
            return {"label": _plain(next((x for x in (f.get("label"), f.get("near"), f.get("hint"), f.get("name")) if x), ""),
                                    LABEL_MAX), "url": str(page.get("url") or "")[:URL_MAX]}
    return None


_DATE_PART = re.compile(r"\b(?:day|month|year)\b", re.I)


def _robot_words(text: Any) -> str:
    s = _plain(text)
    return "" if vault.ASKS_FOR_SECRET.search(s) else s


def needs(reg: dict, keys: Iterable[str] = (), docs: Iterable[str] = (), *, phone: bool = False, standard: bool = False,
          note: str = "", page: dict | None = None) -> dict:
    """`hcb register needs`: what the site asks for."""
    reg = _open(reg)
    keys, docs = _checked(keys, docs)
    if standard:
        keys = _once([*keys, *STANDARD])
    phone = phone or any(k in ("phone", "phone_national") for k in keys)
    p, now = _own_page(reg, page), time.time()
    facts = [k for k in keys if k not in identity.REGISTRATION_KEYS]
    was = reg["needs"]
    seen = {k: v for k, v in (was.get("seen") or {}).items() if _given(reg, k)}
    no = dict(was.get("off") or {})
    for k in (*facts, *docs):
        u = _unit(k)
        if (field := _field_for(p, k)) or (field := _field_for(p, u)):
            seen[u] = {**field, "label": ""} if k != u and _DATE_PART.search(field["label"]) else field
    row = {"facts": facts, "docs": docs, "phone": phone, "mailbox": True, "standard": bool(standard),
           "note": _robot_words(note), "at": now, "seen": seen, "off": no}
    _box(reg, BOX_WAIT_S)
    reg = R.put(reg["id"], needs=row) or reg
    sync(reg["business_id"])
    return _answer_needs(_open(reg), facts, docs, bool(p), phone)


def _answer_needs(reg: dict, facts: list[str], docs: list[str], read: bool, phone: bool) -> dict:
    n = reg["needs"]
    wants = _wants(reg)
    asked = {u["key"] for w in wants for u in w.get("units") or []}
    ready, missing, off = [], [], {"look": [], "no_field": [], "never": [], "hand": [], "skip": [], "mine": []}
    own = bool(docs) and _by_hand(reg)
    for k, there in (("email", _box(reg)["ok"]), *((("phone", _phone(reg)["ok"]),) if phone else ())):
        (off[n["off"][k]] if n["off"].get(k) else ready if there and _given(reg, k) else missing).append(k)
    for k in (*facts, *docs):
        u = _unit(k)
        if own and k in docs and not n["off"].get(u):
            off["mine"].append(k)
            continue
        gaps = identity.missing(_pid(reg), *(((), (k,)) if k in docs else ((k,), ())), str(reg["id"]))
        gone = gaps["facts"] + gaps["docs"]
        sensitive = identity.CONSENT_ITEM[u] in PROTECTED
        if n["off"].get(u):
            off[n["off"][u]].append(k)
        elif sensitive and _on_form(reg):
            off["never"].append(k)
        elif _given(reg, u) and not gone:
            ready.append(k)
        elif u in asked or any(g in asked for g in gone) or not sensitive and _given(reg, u):
            missing.append(k)
        elif sensitive and not n["seen"].get(u):
            off["no_field" if read else "look"].append(k)
        else:
            missing.append(k)
    others = [w["label"] for w in wants if w["kind"] in ("questions", "host", "exists", "login", "wall", "files")]
    said = [W["r_missing_said"].format(what=", ".join([*missing, *others]))] if missing or others else [W["r_ready"]]
    said += [W[f"r_{why}"].format(what=", ".join(ks)) for why, ks in off.items() if ks]
    return {"answer": "missing" if missing or others or off["look"] else "ready", "said": " ".join(said), "ready": ready,
            "missing": missing, "not_agreed": [k for ks in off.values() for k in ks]}


_SHOWN_NAME = re.compile(r"(?i)\b(?:shop|store|seller|display|public|trade|brand)(?:['’]?s)?\s+name\b|\bcall you\b")
_IS = r"(?:\s+(?:is|will be|should be|as))?\s*[:=,]?\s*[\"“”'‘«]?"
_NAMED = re.compile(rf"(?i)\b(?:name|named|called|call (?:it|us|the shop|our shop))\b{_IS}(?=\w)")
_SHOP_NAMED = re.compile(
    r"(?i)\b(?:(?:shop|store|seller|display|public|trade)(?:['’]?s)?\s+name|(?:open|start|create|set\s+up|register|make)\s+(?:us\s+)?"
    r"(?:(?:a|an|the|our|my|new|online|web|seller)\s+)*(?:shop|store)(?:\s+(?:for\s+(?:us|me)|there|here|(?:at|on)\s+\S+))*,?\s+(?:called|named|under\s+the\s+name|"
    r"with\s+the\s+name|and\s+(?:call|name)\s+it)|(?:our|my)\s+(?:new\s+)?(?:shop|store)(?:\s+(?:is|will\s+be|should\s+be|is\s+to\s+be))?\s+"
    rf"(?:called|named)|the\s+(?:shop|store)\s+(?:will\s+be|should\s+be|is\s+to\s+be)\s+(?:called|named)|(?:call|name)\s+(?:us|(?:the|our|my)\s+(?:shop|store)))\b{_IS}")
_NOT_OURS = re.compile(
    r"(?i)\b(?:not|never|no longer|instead of|don['’]?t|their|his|her|its|competitors?|rivals?|manufacturers?|suppliers?|makers?|wholesalers?|brand|(?<!would )(?<!['’]d )like|"
    r"similar|same|another|other)\b[^.!?\n]*$|\w['’]s?\s+$")


def _own_name(reg: dict, q: dict) -> bool:
    name, text = (q.get("options") or [""])[0], q["text"]

    def shown(t: str) -> bool:
        return bool(identity.names_field(identity.field_words("trade_name"), [t]) or _SHOWN_NAME.search(t)) and \
            not identity.names_field(identity.field_words("legal_name"), [t])
    if len(q.get("options") or []) != 1 or not q.get("seen") or not shown(text) or not re.fullmatch(r"\w[\w .&'’-]{1,58}\w", name):
        return False
    from . import orchestrator, watch
    this = re.compile(rf"{re.escape(name)}(?![\w-])(?!\s+[A-Z])")
    for r in db.q("SELECT prompt, meta FROM runs WHERE business_id=? AND kind='main' AND title=? ORDER BY created_at DESC LIMIT 20",
                  (reg["business_id"], orchestrator.STEER_TITLE)):
        got = watch.steer_text(r["prompt"])
        if (db.jload(r["meta"], {}) or {}).get("member") and got and got[0] == "steer" and (
                _NAMED.search(got[1]) or _SHOP_NAMED.search(got[1])):
            said = [m for m in _SHOP_NAMED.finditer(got[1]) if not re.match(r"[a-z]", got[1][m.end():]) or this.match(got[1], m.end())]
            return bool(said) and all(this.match(got[1], m.end()) and not _NOT_OURS.search(got[1][:m.start()]) for m in said)
    return any(shown(x["text"]) and name == r["answers"].get(str(x["n"])) for r in R.rows("business_id=?", (reg["business_id"],))
               if r["id"] != reg["id"] for x in r["asked"])


def ask(reg: dict, questions: Iterable[dict], page: dict | None = None) -> dict:
    """`hcb register ask`: the site's own questions that no saved detail answers."""
    reg = _open(reg)
    have, p = list(reg["asked"]), _own_page(reg, page)
    on_page = " ".join(str(f.get(k) or "") for f in [*(p.get("fields") or []), *(p.get("files") or [])] if isinstance(f, dict)
                       for k in ("label", "near", "hint")).casefold()
    now: list[dict] = []
    for i, q in enumerate(questions or [], 1):
        text = _plain((q or {}).get("text") if isinstance(q, dict) else q, QUESTION_MAX)
        if not text:
            raise R.Refused(W["r_question"])
        opts = _once(_plain(o, 200) for o in (q.get("options") or [] if isinstance(q, dict) else []))[:OPTIONS_MAX]
        seen, plain_ = bool(on_page) and _key(text) in _key(on_page), _CODES_THAT_ARE_NONE.sub(" ", text)
        plain_ = _NAME_RULE.sub(r"\1 ", plain_)
        if vault.ASKS_FOR_SECRET.search(text) or vault.looks_like_key(text) or not opts and (
                _KEEPS.search(plain_) or not seen and _KEEPS_WIDE.search(plain_) or any(
                    identity.names_field(identity.field_words(k), [text]) for k in identity.FACTS if identity.sensitive(k))):
            raise R.Refused(W["r_secret"].format(n=i))
        need = _yes(q.get("required")) if isinstance(q, dict) else False
        old = next((x for x in have if _key(x["text"]) == _key(text)), None)
        if old:
            if (opts and opts != old.get("options")) or need != old.get("required"):
                old.update(options=opts or old.get("options") or [], required=need)
            old["seen"] = seen or bool(old.get("seen"))
        else:
            old = {"n": max([int(x["n"]) for x in have], default=0) + 1, "text": text, "options": opts, "required": need,
                   "seen": seen}
            have.append(old)
        if p.get("url"):
            old["at"] = re.sub(r"[?#].*$", "", str(p["url"]))[:300]
        now.append(old)
    if not now:
        raise R.Refused(W["r_question"])
    if len(have) > QUESTIONS_MAX:
        raise R.Refused(W["r_many"].format(n=QUESTIONS_MAX))
    answers = {n: a for n, a in reg["answers"].items() if not a or not (
        o := next((x.get("options") for x in have if str(x["n"]) == n), None)) or a in o}
    for q in now:
        if str(q["n"]) not in answers and _own_name(reg, q):
            answers[str(q["n"])] = q["options"][0]
            events.emit("tool", W["own_name"].format(site=reg["site"], text=q["text"]), business_id=reg["business_id"], run_id=reg["run_id"])
    reg = R.put(reg["id"], asked=have, answers=answers) or reg
    sync(reg["business_id"])
    reg = _open(reg)
    open_ = {q["n"] for q in _unanswered(reg)}
    listed = [{"n": q["n"], "text": q["text"]} for q in now if q["n"] not in open_ and reg["answers"].get(str(q["n"]))]
    if open_:
        return {"answer": "waiting", "said": W["r_waiting"], "answers": listed}
    return {"answer": "ready", "said": W["r_answers"].format(list=", ".join(str(q["n"]) for q in listed) or "-"),
            "answers": listed}


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", " ", str(text)).strip().casefold()


def host(reg: dict, name: str) -> dict:
    from . import signin_record
    reg = _open(reg)
    h = browser.host_of(name) or ""
    site = reg["site"]
    if h and browser.same_site(h, site):
        return {"answer": "yes", "said": W["r_host_yes"].format(host=h)}
    no = {"answer": "no", "said": W["r_host_no"].format(host=h or _plain(name, 200), site=site)}
    try:
        read_address(h)
    except R.Refused:
        return no
    if never(h) or form_site(f"https://{h}/") or signin_record.webmail_preset(h) or browser.site(h) in mailbox.PUBLIC_MAIL:
        return no
    got = reg["hosts"].get(h)
    if got in ("yes", "no"):
        return no if got == "no" else {"answer": "yes", "said": W["r_host_yes"].format(host=h)}
    if not got:
        if len(reg["hosts"]) >= R.HOSTS_MAX:
            return {"answer": "no", "said": W["r_many_hosts"]}
        R.put(reg["id"], hosts={**reg["hosts"], h: "asked"})
        sync(reg["business_id"])
    return {"answer": "asked", "said": W["r_host_asked"].format(host=h)}


def wall(reg: dict, where: str) -> dict:
    from . import browser_link
    reg = _open(reg)
    try:
        offered = browser_link.offered()
    except Exception:
        offered = False
    if where == "member" or not offered or reg["submitted_at"] or _fixed(reg):
        return {"answer": "no", "said": ""}
    if (reg["facts"].get("wall") or {"answer": "-"}).get("answer"):
        R.note(reg["id"], "wall", {"at": time.time(), "where": where, "answer": ""})
        sync(reg["business_id"])
    return {"answer": "asked", "said": W["r_wall"]}



class TooSoon(R.Refused):

    def __init__(self, key: str, wait_s: int):
        super().__init__(W["r_wait"].format(key=key, n=wait_s))
        self.wait_s = wait_s


def national(number: str) -> list[str]:
    """A +… number without its country code, as local forms want it: plain, then with a leading zero."""
    d = re.sub(r"\D", "", number)
    n = 1 if d[:1] in ("1", "7") else 2 if d[:2] in _CODES2 else 3
    return [d[n:], *([] if d[:1] == "1" else ["0" + d[n:]])]


def _number(reg: dict) -> str:
    if reg["manual"].get("phone"):
        return str(reg["manual"]["phone"])
    row = _entry(reg.get("phone"), "phone", reg["business_id"])
    return phonebox.normalize_number(row["username"]) if row else ""


def value(reg: dict, key: str) -> dict:
    reg, k = _open(reg), str(key or "").strip().lower()
    if k == "password":
        pw = R.password(reg)
        if not pw:
            raise R.Refused(W["r_password"])
        return {"values": [pw], "secret": "secret", "words": [], "wait_s": 0}
    if k not in identity.CONSENT_ITEM or k in identity.DOCS:
        _checked([k], [])
    if not _given(reg, k):
        raise R.Refused(W["r_agreed"].format(key=k))
    if k in identity.REGISTRATION_KEYS:
        got = {"email": lambda: [_address(reg)], "username": lambda: [reg["username"] or _address(reg)],
               "phone": lambda: [_number(reg)], "phone_national": lambda: national(_number(reg)) if _number(reg) else []}[k]()
        if not any(got):
            raise R.Refused(W["r_missing"].format(key=k))
        return {"values": got, "secret": "", "words": [], "wait_s": 0}
    protected = identity.CONSENT_ITEM[k] in PROTECTED
    if protected and _on_form(reg):
        raise R.Refused(W["r_form"])
    out = {"values": [], "secret": "fact" if identity.sensitive(k) else "", "words": list(identity.field_words(k)),
           "wait_s": _wait_s(reg, k)}
    pid = _pid(reg)
    try:
        if not pid:
            raise identity.Missing([k])
        if not out["wait_s"]:
            out["values"] = _once([identity.value(pid, k), *identity.spellings(pid, k)])
            if not out["values"]:
                raise identity.Missing([k])
    except identity.Missing:
        raise R.Refused(W["r_missing"].format(key=k)) from None
    return out


def document(reg: dict, kind: str) -> tuple[str, str, bytes]:
    """(file name, type, content) for the app's own upload."""
    reg, k = _open(reg), str(kind or "").strip().lower()
    _checked([], [k] if k else ["?"])
    if _on_form(reg):
        raise R.Refused(W["r_form"])
    if not _given(reg, k):
        raise R.Refused(W["r_agreed"].format(key=k))
    if wait := _wait_s(reg, k):
        raise TooSoon(k, wait)
    pid = _pid(reg)
    try:
        if not pid:
            raise identity.Missing([k])
        return identity.doc(pid, k, str(reg["id"]))
    except identity.Missing:
        raise R.Refused(W["r_missing"].format(key=k)) from None


def used(reg: dict, item: str, action: str = "typed", host: str = "", run_id: str | None = None) -> None:
    got = _fresh(reg)
    if not got:
        return
    pid, k = _pid(got), str(item or "")
    if pid and k in identity.CONSENT_ITEM and k not in identity.REGISTRATION_KEYS:
        identity.note_used(pid, k, action, business_id=got["business_id"], run_id=run_id, registration_id=str(got["id"]),
                           host=browser.host_of(host) or str(host or ""))
    if action == "uploaded" and k in identity.DOCS:
        R.note(got["id"], "uploaded", {**(got["facts"].get("uploaded") or {}), k: time.time()})
        identity.drop_once(str(got["id"]), k)


def answer(reg: dict, n: Any) -> str:
    """The member's answer to question `n` (`--answer N`)."""
    reg = _open(reg)
    got = reg["answers"].get(str(n).strip())
    if not got:
        raise R.Refused(W["r_no_answer"].format(n=_plain(n, 10)))
    return got


def masks(reg: dict) -> list[str]:
    """What no picture and no text of this registration's pages may show: the new password, and the protected details of the set it uses in every spelling."""
    got = _fresh(reg)
    if not got:
        return []
    pid = got.get("profile_id")
    return _once([R.password(got), *(identity.mask_strings(pid) if pid else [])])



def _by_hand(reg: dict) -> bool:
    """Whether the member attaches a file themself: only in the browser on their own computer."""
    from . import registration_run
    return registration_run.place(reg) == "member"


def _agree_form(reg: dict, units: list[dict]) -> dict:
    site, path = reg["site"], f"registrations/{reg['id']}/agree"
    items = []
    for u in units:
        k = u["key"]
        f = identity.FACTS.get(k)
        field = _plain((u.get("seen") or {}).get("label"), LABEL_MAX)
        if u["have"]:
            hint = W["agree_own" if k in W["own_key"] else "agree_have"]
        else:
            hint = " ".join(x for x in ((f or {}).get("hint"), W["agree_hint"].format(field=field) if field else "") if x)
        kind = "text" if k in W["own_key"] else "doc" if not f else \
            {"date": "date", "choice": "choice", "country": "choice"}.get(f["kind"], "text")
        items.append({"key": k, "label": _name(k), "hint": hint, "kind": kind, "have": u["have"],
                      "required": not (f or {}).get("optional"), "secret": bool(f and f["sensitive"]),
                      **({"options": _options(f["kind"])} if kind == "choice" else {})})
    st = _sha([[i["key"], i["have"], i["hint"]] for i in items])[:16]
    docs = [i for i in items if i["kind"] == "doc"]
    act = lambda op, main=False: {"op": op, "label": W[op], "tip": W[f"{op}_tip"], "quiet": not main, "path": path,
                                  "body": {"stamp": st, "choice": op}}
    other = [{**act("once"), "form": True}] if any(not d["have"] for d in docs) else []
    other.append(act("skip") if docs else act("hand"))
    there = "_have" if all(i["have"] for i in items) else ""
    note = _plain(reg["needs"].get("note"))
    return {"path": path, "stamp": st, "intro": W[f"agree_intro{there}"].format(site=site),
            "warn": W["agree_warn"].format(site=site), "note": W["agent_says"].format(note=note).strip() if note else "",
            "stored": {"text": W["agree_stored"], "title": identity.WORDS["title"], "url": identity.link(_pid(reg), (), reg["business_id"])}
            if any(i["secret"] or i["kind"] == "doc" for i in items) else None,
            "items": items, "ok": W[f"agree_ok{there}"].format(site=site),
            "other": other, "accept": identity.ACCEPT, "file_max": identity.FILE_MAX}


def _options(kind: str) -> list[dict]:
    if kind == "choice":
        return [{"value": k, "label": n} for k, (n, _o) in identity.ENTITY_TYPES.items()]
    return [{"value": c, "label": n} for c, n in sorted(((c, n) for c, (_a, n) in identity.COUNTRIES.items()),
                                                       key=lambda x: x[1])]


def card(reg: dict) -> dict:
    got = _fresh(reg)
    out: dict[str, Any] = {"questions": None, "agree": None}
    for w in _wants(got) if got else []:
        if w["kind"] == "agree":
            out["agree"] = _agree_form(got, w["units"])
        elif w["kind"] == "questions":
            items = [{**{k: q.get(k) for k in ("n", "text", "options", "required", "seen")}, "answer": ""} for q in w["questions"]]
            out["questions"] = {"path": f"registrations/{got['id']}/answers", "stamp": _sha(items)[:16], "items": items,
                                "intro": W["questions_intro"].format(site=got["site"]), "warn": _unseen(w["questions"]),
                                "ok": W["questions_ok"]}
    return out


def op(reg: dict, name: str, body: dict | None, who: str) -> dict:
    """The member's click on a registration (registration.py's route hands it here): `answers`, `agree`, `own_address`, `place`."""
    fns = {"answers": _answers, "agree": _agree, "own_address": _own_address, "place": _place}
    if name not in fns:
        raise KeyError(name)
    if not caller.is_member(who):
        raise R.Refused(app_access.WORDS["agent"])
    with _lock:
        got = _open(reg, "form_over")
        said = fns[name](got, body if isinstance(body, dict) else {}, who)
    sync(got["business_id"])
    return {"ok": True, "said": said if name == "place" else _so_far(got, said)}


def _so_far(reg: dict, said: str) -> str:
    left = _once(s["label"] for s in standing(reg))
    return W["still"].format(done=said.split(". ")[0].rstrip(".") + ".", what=_and(left)) if left else said


def _same(form: dict | None, body: dict) -> dict:
    if not form:
        raise R.Refused(W["form_over"])
    if str(body.get("stamp") or "") != form["stamp"]:
        raise R.Refused(W["form_changed"])
    return form


def _luhn(digits: str) -> bool:
    return sum(sum(divmod(int(d) * (2 if i % 2 else 1), 10)) for i, d in enumerate(reversed(digits))) % 10 == 0


def _never_told(a: str, seen: bool) -> bool:
    """An answer that no question of a sign-up is meant to get: a code (`seen`: the page itself asks this, and an amount may look like one), a card or account number, a password, the words of a wallet."""
    d = re.sub(r"[\s.-]", "", a)
    if d.isdigit() and (6 <= len(d) <= 8 or 12 <= len(d) <= 19) and (not seen or len(d) > 8 and _luhn(d)):
        return True
    if any(_luhn(re.sub(r"\D", "", m[0])) for m in re.finditer(r"(?<![\d.,])\d(?:[ -]?\d){12,18}(?![\d.,]?\d)", a)):
        return True
    for m in re.finditer(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){11,30}\b", a.upper()):
        iban = re.sub(r"\s", "", m[0])
        if any(int("".join(str(int(c, 36)) for c in iban[4:n] + iban[:4])) % 97 == 1 for n in range(15, len(iban) + 1)):
            return True
    said = a.split()
    if len(said) in (12, 15, 18, 21, 24) and all(re.fullmatch(r"[a-z]{3,8}", x) for x in said):
        return True
    return len(said) == 1 and 8 <= len(a) <= 64 and "@" not in a[1:-1] and "/" not in a and bool(
        re.search(r"[A-Za-z]", a) and re.search(r"\d", a) and re.search(r"[!#$%^&*?@=~|<>]", a))


def _answers(reg: dict, body: dict, who: str) -> str:
    form = _same(card(reg)["questions"], body)
    given = body.get("answers") if isinstance(body.get("answers"), dict) else {}
    out = dict(reg["answers"])
    for q in form["items"]:
        a, why = " ".join(str(given.get(str(q["n"])) or "").split()), ""
        if not a and q["required"]:
            why = W["question_need"].format(text=q["text"])
        elif a and q["options"] and a not in q["options"]:
            why = W["question_option"].format(text=q["text"])
        elif len(a) > ANSWER_MAX:
            why = W["question_long"].format(n=ANSWER_MAX)
        elif a and a not in q["options"] and (secretscan.refusal(a, "answer") or vault.looks_like_key(a) or
                                              vault.redact(a) != a or _NUMBERS.search(a)):
            why = W["question_secret"]
        elif a and a not in q["options"] and _never_told(a, bool(q.get("seen"))):
            why = W["question_code"]
        if why:
            raise R.Refused(why, {str(q["n"]): why})
        out[str(q["n"])] = a
    R.put(reg["id"], answers=out)
    return W["questions_said"]


def _agree(reg: dict, body: dict, who: str) -> str:
    """The form of the sensitive items: everything is checked first, then stored, then allowed."""
    form = _same(card(reg)["agree"], body)
    choice = str(body.get("choice") or "allow")
    items = {i["key"]: i for i in form["items"]}
    site, n = reg["site"], reg["needs"]
    if choice in ("hand", "skip"):
        if choice not in [a["op"] for a in form["other"]]:
            raise R.Refused(W["form_changed"])
        R.put(reg["id"], needs={**n, "off": {**(n.get("off") or {}), **{k: choice for k in items}}})
        return W[f"agree_{choice}"]
    if choice not in ("allow", "once") or choice == "once" and not any(a["op"] == "once" for a in form["other"]):
        raise R.Refused(W["form_changed"])
    values = body.get("values") if isinstance(body.get("values"), dict) else {}
    sent = body.get("files") or []
    sent = [{**f, "kind": k} for k, f in sent.items() if isinstance(f, dict)] if isinstance(sent, dict) else sent
    files = {str(f.get("kind") or "?"): f for f in sent if isinstance(f, dict)} if isinstance(sent, list) else {}
    for k in (*values, *files):
        if k not in items or (items[k]["kind"] == "doc") != (k in files) or k in W["own_key"]:
            raise R.Refused(W["agree_unknown"].format(key=_plain(k, 40)))
    values = {k: v for k, v in values.items() if str(v or "").strip()}
    files = {k: v for k, v in files.items() if v.get("data")}
    lack = {k: i["label"] for k, i in items.items() if i["required"] and not i["have"] and k not in values and k not in files}
    if lack:
        raise R.Refused(W["agree_missing"].format(what=_and(lack.values())),
                        {k: W["agree_missing"].format(what=x) for k, x in lack.items()})
    pid, bid, once = _pid(reg), reg["business_id"], choice == "once"
    try:
        if values:
            identity.check_facts(pid, values)
    except identity.Refused as e:
        good = {k: v for k, v in values.items() if k not in e.fields}
        if [*e.fields] != ["ssn"] or not identity.is_itin(values["ssn"]) or not good or not _keep_good(reg, good, who):
            raise R.Refused(" ".join(e.errors), e.fields) from None
        raise R.Refused(W["agree_kept"].format(what=_and(items[k]["label"] for k in good), why=" ".join(e.errors))) from None
    try:
        ready = {k: _file(k, items[k]["label"], v) for k, v in files.items()}
        if (values or ready) and not pid:
            pid = identity.create_profile(bid, _biz(bid)[:40])
            reg = R.put(reg["id"], profile_id=pid) or reg
        if values:
            identity.save_facts(pid, values)
        for k, data in ready.items():
            identity.add_file(pid, k, str(files[k].get("name") or k), data, expires_on=files[k].get("expires_on") or None,
                              once=once, registration_id=str(reg["id"]) if once else None)
    except identity.Refused as e:
        raise R.Refused(" ".join(e.errors), e.fields) from None
    keys = list(items)
    R.put(reg["id"], consent=_add(reg, "agreed", f"form of the registration, by {who}", keys))
    _tell(bid, reg["task_id"], "told_added", site, [i["label"] for i in form["items"]])
    return W["agree_said"].format(site=site)


def _keep_good(reg: dict, values: dict, who: str) -> bool:
    pid, bid = _pid(reg), reg["business_id"]
    try:
        identity.check_facts(pid, values)
        if not pid:
            pid = identity.create_profile(bid, _biz(bid)[:40])
            reg = R.put(reg["id"], profile_id=pid) or reg
        identity.save_facts(pid, values)
    except identity.Refused:
        return False
    R.put(reg["id"], consent=_add(reg, "agreed", f"form of the registration, by {who}", list(values)))
    _tell(bid, reg["task_id"], "told_added", reg["site"], [_name(k) for k in values])
    return True


def _file(kind: str, label: str, f: dict) -> bytes:
    try:
        data = base64.b64decode(re.sub(r"^data:[^,]{0,100},", "", str(f.get("data") or "")), validate=True)
    except (binascii.Error, ValueError):
        why = W["agree_file"].format(label=label)
        raise R.Refused(why, {kind: why}) from None
    try:
        identity._mime(data)
        until = str(f.get("expires_on") or "").strip()
        day = identity._day(until) if until else None
        if until and (day is None or day < identity._today()):
            raise identity.Refused([identity.WORDS["e_expires_past"] if day else
                                    identity.WORDS["e_date"].format(label=identity.WORDS["doc_expires"])])
    except identity.Refused as e:
        raise R.Refused(" ".join(e.errors), {kind: " ".join(e.errors)}) from None
    return data


def _own_address(reg: dict, body: dict, who: str) -> str:
    """How a need is met without its form: {kind: mail|phone|details, value} — the member reads the codes themself — or {…, entry}: something saved already."""
    kind = str(body.get("kind") or "")
    need = {"mail": "mailbox", "phone": "phone", "details": "facts"}.get(kind)
    if not need:
        raise R.Refused(W["own_missing"])
    regs = [reg]
    if _yes(body.get("all")):
        regs += [r for r in R.open_rows(reg["business_id"]) if r["id"] != reg["id"]
                 and any(w["kind"] == need for w in _wants(r))]
    entry, text = str(body.get("entry") or ""), str(body.get("value") or "").strip()
    if entry:
        return _use(regs, need, entry)
    if need == "facts" or not text:
        raise R.Refused(W["own_missing"])
    if need == "phone":
        try:
            text = phonebox.normalize_number(text)
        except ValueError as e:
            raise R.Refused(str(e)) from None
        for r in regs:
            R.put(r["id"], phone=None, manual={**r["manual"], "phone": text}, consent=_add(r, "own phone", f"by {who}"))
        return W["own_done"]
    if not _MAIL.match(text):
        raise R.Refused(W["own_bad_mail"])
    for r in regs:
        _address_ok(r, text)
    for r in regs:
        if not _put(r, mailbox=None, address=text, manual={**r["manual"], "mail": text},
                    consent=_add(r, "own address", f"by {who}")):
            raise R.Refused(W["own_taken"].format(address=text, site=r["site"]))
    return W["own_done"]


def _address_ok(reg: dict, address: str) -> None:
    if _fits(reg, address):
        return
    if _sent(reg) and address.lower() != reg["address"].lower():
        raise R.Refused(W["own_sent"].format(address=reg["address"]))
    if address.lower() in (reg["facts"].get("not_address") or []):
        raise R.Refused(W["exists"].format(site=reg["site"], address=address))
    raise R.Refused(W["own_taken"].format(address=address, site=reg["site"]))


def _use(regs: list[dict], need: str, entry: str) -> str:
    """Something saved already, this business's or another one's: it may use it from now on."""
    bid = regs[0]["business_id"]
    if need == "facts":
        if entry not in [o["value"] for o in _profiles(bid)]:
            raise R.Refused(W["own_gone"])
        _share(bid, {"mailbox": None, "phone": None, "profile": entry})
        for r in regs:
            R.put(r["id"], profile_id=entry, consent=_add(r, "profile", "chosen on its task"))
        return W["own_done"]
    row = next((o["row"] for o in _entries(need, bid) if o["value"] == entry), None)
    if not row:
        raise R.Refused(W["own_gone"])
    if need == "mailbox":
        for r in regs:
            _address_ok(r, _address_of(row))
    _share(bid, {"mailbox": None, "phone": None, "profile": None, need: entry})
    for r in regs:
        if not _take(r, need, row, "chosen on its task"):
            raise R.Refused(W["own_taken"].format(address=_address_of(row), site=r["site"]))
    return W["own_done"]


def _place(reg: dict, body: dict, who: str) -> str:
    """Another place to work in: {place, captchas}."""
    from . import registration_run
    want = str(body.get("place") or "")
    b = db.business(reg["business_id"])
    p = next((x for x in registration_run.places(b) if x["value"] == want), None)
    if not p or want not in PLACES:
        raise R.Refused(W["place_bad"])
    if reg["submitted_at"]:
        raise R.Refused(W["place_sent"])
    if want != reg["place"] and _fixed(reg):
        raise R.Refused(W["place_fixed"])
    if not p.get("ready"):
        raise R.Refused(W["place_off"].format(why=p.get("why") or W["stop_place"]))
    captchas = int(_yes(body["captchas"])) if body.get("captchas") is not None else reg["captchas"]
    moved = want != reg["place"]
    if moved:
        R.note(reg["id"], "wall", None)
    R.put(reg["id"], place=want, captchas=captchas,
          consent={**_add(reg, f"place:{want}", f"by {who}"), "place": want, "captchas": captchas})
    if moved and reg["state"] == "running":
        registration_run.stop(_fresh(reg), "the member chose another place for the browser")
    return W["place_said"]



def _wanted_now(t: dict) -> bool:
    regs = R.open_rows(t.get("business_id"))
    if any(w["ref"] == t.get("ref") for r in regs for w in _wants(r)):
        return True
    return t.get("category") == ASK and any(t.get("ref") in _mail_rows(r) for r in regs if r["state"] != "finishing")


def _refuse(t: dict, op_: str, answer_: str) -> str | None:
    if op_ == "dismiss":
        return W["no_dismiss"] if member_tasks.options(t) and _wanted_now(t) else None
    if not _wanted_now(t):
        needs_changed(t.get("business_id"))
        return member_tasks.WORDS["over"]
    if op_ == "reopen" or member_tasks.options(t) and op_ == "answer":
        return None
    return W["need_done"] if t.get("category") == NEED else member_tasks.pick_words(t) if member_tasks.options(t) \
        else W["use_form"]


def _answered(t: dict, text: str) -> str:
    """An option clicked on a question of a registration."""
    kind, _, rid = str(t.get("ref") or "").partition(":")
    if kind not in ("host", "exists", "wall", "files"):
        from . import registration_mail
        said = str(registration_mail.answer_row(t, text) or "")
        needs_changed(t.get("business_id"))
        return said
    reg, pick = R.get(rid), member_tasks.pick(t, text)
    if not reg or reg["ended_at"]:
        return member_tasks.WORDS["over"]
    said = {"host": _host_said, "exists": _exists_said, "wall": _wall_said, "files": _files_said}[kind](reg, t, pick)
    sync(reg["business_id"])
    return said


def _host_said(reg: dict, t: dict, pick: str) -> str:
    h = str(t.get("about") or "").partition(":")[2]
    if reg["hosts"].get(h) != "asked":
        return member_tasks.WORDS["over"]
    yes = pick == W["host_yes"]
    if yes:
        R.note(reg["id"], "host_at", time.time())
    R.put(reg["id"], hosts={**reg["hosts"], h: "yes" if yes else "no"},
          **({"consent": _add(reg, f"host:{h}", f"task #{t['id']}")} if yes else {}))
    if yes:
        _tell(reg["business_id"], reg["task_id"], "told_host", reg["site"], [], host=h)
    return W["host_said_yes" if yes else "host_said_no"].format(host=h)


def _wall_said(reg: dict, t: dict, pick: str) -> str:
    at = reg["facts"].get("wall") or {}
    if not at or at.get("answer"):
        return member_tasks.WORDS["over"]
    yes = pick == W["wall_yes"]
    R.note(reg["id"], "wall", {**at, "answer": "yes" if yes else "no"})
    if not yes:
        from . import registration
        registration.end(reg, "failed", W["wall_over"].format(site=reg["site"]), "failed")
        return W["wall_said_no"].format(site=reg["site"])
    _put_place(reg, "member", t)
    return W["wall_said_yes"]


def _files_said(reg: dict, t: dict, pick: str) -> str:
    if not _files_open(reg):
        return member_tasks.WORDS["over"]
    mine = pick == W["files_mine"]
    R.note(reg["id"], "files", "mine" if mine else "other")
    if mine:
        return W["files_said_mine"]
    where, name = _other(reg["business_id"])
    _put_place(reg, where, t)
    return W["files_said_other"].format(other=name)


def _put_place(reg: dict, where: str, t: dict) -> None:
    R.put(reg["id"], place=where, consent={**_add(reg, f"place:{where}", f"task #{t['id']}"), "place": where})
    if reg["state"] == "running":
        from . import registration_run
        registration_run.stop(_fresh(reg), "the member chose another place for the browser")


def _exists_said(reg: dict, t: dict, pick: str) -> str:
    ex = dict(reg["facts"].get("exists") or {})
    if not ex or ex.get("answer"):
        return member_tasks.WORDS["over"]
    if pick == W["exists_stop"]:
        from . import registration
        registration.end(reg, "stopped", W["exists_ended"], "stopped")
        return W["exists_said_stop"]
    if pick == W["exists_login"]:
        R.note(reg["id"], "exists", {**ex, "answer": "login", "answered_at": time.time()})
        return W["exists_said_have" if _site_login(reg) else "exists_said_login"]
    old = str(ex.get("address") or reg["address"]).lower()
    R.note(reg["id"], "not_address", _once([*(reg["facts"].get("not_address") or []), old]))
    R.note(reg["id"], "need_name", None)
    R.note(reg["id"], "exists", {**ex, "answer": "other", "answered_at": time.time()})
    R.put(reg["id"], mailbox=None, manual={k: v for k, v in reg["manual"].items() if k != "mail"})
    return W["exists_said_other"]


member_tasks.register(NEED, refuse=_refuse, page=True, away=True, actions=_need_actions)
member_tasks.register(ASK, refuse=_refuse, answer=_answered, stays=True)



def review(now: float, apply: bool = True) -> list[dict]:
    out: list[dict] = []

    def found(check: str, problem: str, evidence: str, fix: str, applied: bool) -> None:
        out.append({"check": check, "problem": problem, "evidence": evidence, "fix": fix, "applied": applied})
    regs = R.open_rows()
    stale = [t for t in db.q("SELECT * FROM tasks WHERE category IN (?,?) AND created_by=? AND status='open'",
                             (NEED, ASK, member_tasks.BY)) if not _wanted_now(t)]
    if apply and stale:
        sync()
    for t in stale:
        found("registration_task", "A task for a registration that no longer needs it", f"task #{t['id']} ({t['ref']})",
              "closed", apply)
    for r in regs:
        if not r["consent"].get("at") and not R.is_access(r):
            found("registration_consent", "An open registration has no recorded consent",
                  f"registration #{r['id']} ({r['site']})", "its robot may use nothing: stop it and start it again", False)
    return out
