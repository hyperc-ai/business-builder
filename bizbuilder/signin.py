from __future__ import annotations

import json
import re
import shlex
import threading
import time
import urllib.parse
from typing import Any, Iterable

from . import browser, db, signin_record, vault, workflow_schema

db.register_schema("""
CREATE TABLE IF NOT EXISTS signin_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  site TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  steps TEXT NOT NULL DEFAULT '[]',
  source TEXT NOT NULL DEFAULT 'robot',
  replaces TEXT NOT NULL DEFAULT '',
  task_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS signin_drafts_open ON signin_drafts(business_id, site, status);
""")
db.register_schema("""
CREATE TABLE IF NOT EXISTS signin_recordings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  site TEXT NOT NULL DEFAULT '',
  started_at REAL NOT NULL,
  ended_at REAL,
  task_id INTEGER,
  login_name TEXT NOT NULL DEFAULT '',
  events TEXT NOT NULL DEFAULT '[]',
  steps TEXT NOT NULL DEFAULT '[]',
  draft_id INTEGER,
  status TEXT NOT NULL DEFAULT 'open',
  stop TEXT NOT NULL DEFAULT '',
  unsupported INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS signin_recordings_biz ON signin_recordings(business_id, status);
""")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("signin_drafts", "signin_recordings")
                                     if t not in workflow_schema.BUSINESS_TABLES))
RECORDING_KEEP_S = 7 * 86400
RECORDING_DONE_S = 86400

TYPES = ("credentials", "sso", "email_code", "email_link", "sms_code", "totp", "member_step")
PROVIDERS = ("google", "apple", "github", "microsoft")
PROVIDER_NAMES = {"google": "Google", "apple": "Apple", "github": "GitHub", "microsoft": "Microsoft"}
ACCEPTS = {"credentials": "login", "sso": "login", "email_code": "mailbox", "email_link": "mailbox", "sms_code": "phone",
           "totp": "totp", "member_step": ""}
STEP_KEYS = {"type", "entry", "provider", "site", "from", "to", "why", "fields", "check"}
FIELD_KEYS = ("identifier", "password", "code", "submit", "start")
CHECK_KEYS = ("host", "path", "selector", "text")
SELECTOR_MAX = 300
CHECK_TEXT_MAX = 120
WHY_MAX = 200
ENTRY_MAX = 120
OK_STATES = ("ok", "session")
SCOPE_OK_STATES = ("ok", "session", "gate", "not ready")
STATES = ("ok", "session", "gate", "ambiguous", "missing", "other scope", "bot only", "wrong kind", "no site",
          "not ready")

PASSKEY_RE = re.compile(r"(?i)passkey|security key|webauthn|yubikey|touch id|face id|windows hello")
WALLET_EXT_RE = re.compile(r"(?i)metamask|phantom|extension")
WALLET_QR_RE = re.compile(r"(?i)\bqr\b|walletconnect|wallet connect")
SEGMENT_RE = signin_record.SEGMENT_RE

WORDS = {
    "probe_or_with": "`suggest` is the site's own sign-in. `or_with`: “Continue with {provider}” in its place, when the member asked for "
                     "that: `hcb login propose SITE --steps '<the or_with JSON>'`. Steps are saved already: with `--update NAME --whole`.",
    "step_labels": {
        "credentials": "Username and password",
        "sso": "Sign in with Google / Apple / GitHub / Microsoft",
        "email_code": "Code by e-mail",
        "email_link": "Link by e-mail",
        "sms_code": "Code by text message (SMS)",
        "totp": "Authenticator code",
        "member_step": "You do this step (SMS, phone approval, CAPTCHA, phone-wallet QR)",
    },
    "sso_with": "Sign in with {provider}",
    "step_tips": {
        "credentials": "A saved login of this site — the robot types its username and password on the site's own page",
        "sso": "Use a Google (or other) account kept for sign-ins, not the one with your mail — the robot's browser "
               "stays signed in to it.",
        "email_code": "A saved mailbox the app reads the site's sign-in code from — the app types the code itself, the "
                      "robot never sees it",
        "email_link": "A saved mailbox the app reads the site's sign-in link from — the app opens it itself",
        "sms_code": "A saved phone number the site texts its code to — the app reads the forwarded text and types the "
                    "code itself; a number you read yourself: the robot asks you at this step",
        "totp": "A saved 2FA & Authenticator entry of this site — the robot types its current code",
        "member_step": "Something only you can do (a text message, a phone approval, a CAPTCHA, a phone wallet's QR) — "
                       "the robot hands the browser to you for this step",
    },
    "step_short": {"member_step": "you", "sso_session": "{provider} session"},
    "sso_session": "Already signed in to {provider} in this business's browser",
    "form": {
        "legend": "Sign-in steps",
        "hint": "In the order the site asks for them. Each step uses another saved entry — its value is typed only on "
                "that step's own site.",
        "step_n": "Step {n}",
        "type": "Step",
        "entry": "Saved entry",
        "choose": "Choose…",
        "other_sites": "── other sites ──",
        "new": "+ new",
        "new_tip": "Add a new {kind} for this step — the sign-in steps you are editing stay as they are",
        "new_missing": "This step's entry is not saved yet — choose one, or add it with “+ new”",
        "provider": "Provider",
        "from": "Mail from (site)",
        "from_ph": "the step's site",
        "to": "Mail to",
        "to_ph": "the login's own address",
        "why": "What you do",
        "why_ph": "approve on your phone",
        "site": "On (host)",
        "site_ph": "the sign-in page's site",
        "advanced": "Advanced",
        "fields": {"identifier": "Username field", "password": "Password field", "code": "Code field",
                   "submit": "Submit button", "start": "Start button"},
        "sel_ph": "a CSS selector (#email)",
        "check": "Done when",
        "checks": {"": "(not checked)", "host": "the page's host is", "path": "the page's path is",
                   "selector": "this element shows", "text": "the page shows the text"},
        "up": "Move this step up",
        "down": "Move this step down",
        "remove": "Remove this step",
        "add": "+ Add step",
        "empty": "No steps yet — “+ Add step” adds the first.",
        "draft": "The robot proposed these steps — choose (or add with “+ new”) each step's entry, then press Save.",
        "draft_replace": "The robot proposed new steps for “{name}” — they replace its saved steps when you press Save.",
        "modal_title": "New {kind} for step {n}",
        "modal_hint": "Saved on its own — the sign-in steps you are editing stay open behind this.",
        "name": "Name",
        "usable": "Usable by",
        "save": "Save entry",
        "cancel": "Cancel",
    },
    "state_ok": "ready",
    "state_session": "uses the {provider} sign-in already in this business's browser",
    "state_gate": "Google refuses this business's browser (it runs on our server)",
    "state_ambiguous": "two entries answer to “{entry}” for “{biz}” — neither is used",
    "state_missing": "“{entry}” is not in Passwords & Keys",
    "state_other_scope": "“{entry}” is not usable by “{biz}”",
    "state_bot_only": "“{entry}” is HyperC Bot's own entry",
    "state_wrong_kind": "“{entry}” is not a {kind}",
    "state_no_site": "“{entry}” has no address on {site}",
    "state_not_ready": "“{entry}”: {why}",
    "steps_label": "{n} steps: {names}",
    "steps_label_one": "1 step: {names}",
    "steps_warn": "Step {n} “{entry}” for “{biz}”: {why}",
    "steps_warn_more": "and {n} more",
    "scope_refused": "{label} sign-in: step {n} “{entry}” is not usable by “{biz}”{why} — tick “{biz}” on “{entry}” "
                     "first (or choose another entry), or untick “{biz}” here.",
    "scope_bot_only": "{label} sign-in: step {n} “{entry}” is HyperC Bot's own entry (your login it keeps for its own "
                      "browser) — no business's robots use it: choose another entry (or save that login again under "
                      "another name for “{biz}”).",
    "has_secret": "Sign-in steps hold no password: each step uses another saved entry.",
    "kind_switch": "Sign-in steps are their own entry — save them under a new name.",
    "bad_url": "Sign-in steps need the address of the site's sign-in page (https://…).",
    "bad_spec": "Sign-in steps are a list of steps.",
    "steps_count": "Sign-in steps have 1 to {max} steps.",
    "too_big": "These sign-in steps are too long to save (at most {max} bytes).",
    "bad_step": "Step {n}: not a step.",
    "bad_type": "Step {n}: choose what the step is (username and password, sign in with …, a code or link by e-mail, an "
                "authenticator code, or a step you do).",
    "unknown_key": "Step {n}: “{key}” is not part of a step.",
    "need_entry": "Step {n}: choose its saved {kind} (or add a new one).",
    "member_entry": "Step {n}: a step you do uses no saved entry.",
    "entry_internal": "Step {n}: “{entry}” is one of the app's own entries.",
    "entry_self": "Step {n}: sign-in steps cannot use themselves.",
    "entry_missing": "Step {n}: “{entry}” is not in Passwords & Keys — add it first (+ new).",
    "entry_kind": "Step {n}: “{entry}” is a {got}, not a {kind}.",
    "no_site": "“{entry}” needs its site's address (Passwords & Keys → edit) — a step's value is typed only on its own "
               "site.",
    "other_site": "Step {n}: “{entry}” is for {host}, not {site} — a step's value is typed only on its own site.",
    "sso_exact": "A {provider} sign-in entry's address must be {url} — it is typed only on {provider}'s sign-in page.",
    "need_provider": "Step {n}: choose the provider (Google, Apple, GitHub or Microsoft).",
    "sso_site": "Step {n}: a {provider} sign-in happens on {provider}'s own sign-in page — leave its site empty.",
    "bad_site": "Step {n}: the site is a host name (shop.example.com).",
    "bad_from": "Step {n}: “From” is the site that sends the mail (example.com).",
    "public_from": "Step {n}: anyone can send mail from {site} — “From” is the site's own mail domain.",
    "shared_link": "Step {n}: a link from {site} (a mail service anyone can send through) is never opened — use a code "
                   "by e-mail instead.",
    "bad_to": "Step {n}: “To” is the e-mail address the site mails (or empty: the login's own address).",
    "need_why": "Step {n}: say what you do in this step (“approve on your phone”, “SMS code”, “scan the QR”).",
    "why_long": f"Step {{n}}: at most {WHY_MAX} characters for what you do.",
    "unsupported": "A passkey, security key or wallet extension can't be used in the robot's browser (it runs on a "
                   "server) — choose the site's password or e-mailed-code sign-in, or add one in the site's account "
                   "settings.",
    "two_sso": "At most one “Sign in with …” step per sign-in.",
    "two_member": "At most one step you do per sign-in.",
    "bad_fields": "Step {n}: a field's selector (identifier, password, code, submit, start) is text of at most "
                  f"{SELECTOR_MAX} characters.",
    "selector_secret": "Step {n}: a selector or a check holds what looks like a password or a key — never put a value "
                       "there.",
    "bad_check": "Step {n}: “done when” is one of: the host, a path, a selector, or a text on the page.",
    "check_long": f"Step {{n}}: the text that says it is done is at most {CHECK_TEXT_MAX} characters.",
    "path_segment": "Step {n}: a path to check holds only plain words (/account, /dashboard) — never a token or an id.",
    "google_gate": "Google does not let this business's browser sign in (it is an automated browser on our server), so "
                   "robots cannot use 'Sign in with Google' here. If the site allows it, add a password to your account "
                   "(the site's 'Forgot password' with your Google address) or use its 'e-mail me a code' option, and "
                   "save that in Passwords & Keys. Google sometimes accepts a cloud browser (Settings → Browser).",
    "robot_google_gate": "Google refuses this browser — do not hand a Google sign-in over (the member is refused too); "
                         "use the site's password or e-mailed-code route, else hcb blocked --reason need_user",
    "google_gate_member": "Google does not let a robot sign in, not even in Chrome on your computer. Sign in there "
                          "yourself: press “Open without the robot” in this business's window on your computer, sign in "
                          "to Google, then press “Give back to the robot” — the robot goes on from there.",
    "robot_google_gate_member": "Google refuses a window a robot controls, on the member's computer too — hand this "
                                "sign-in over without you: `hcb browser handoff --signin --reason \"sign in to "
                                "Google\"` opens the window again without the robot, and Google accepts the member "
                                "there; then hcb blocked --reason need_user",
    "robot_vault_flag": "“{name}” is sign-in steps — `hcb login run {name}` signs in with them; `hcb login show "
                        "{name}` lists them: run each step's `do` in order",
    "robot_vault_flag_show": "“{name}” is sign-in steps — `hcb login show {name}` lists them: run each step's `do` "
                             "in order",
    "robot_vault_flag_none": "“{name}” is sign-in steps: they hold no value to type — the member signs in, or hand "
                             "the browser over",
    "robot_signin_how": "“{name}” is sign-in steps — `hcb login show {name}` lists them; this business's main robot "
                        "(or its collector or monitor script) signs in with them by `hcb login run {name}`",
    "robot_sso_secret": "“{name}” is a {provider} sign-in: its password is never read out — it is typed only with "
                        "`hcb browser type SEL --vault {name}` on {provider}'s sign-in page",
    "robot_field": "“{name}” is sign-in steps: it holds no password — `hcb vault get {name}` lists its steps",
    "robot_no_business": "sign-in steps are read only for a business",
    "draft_title": "Set up how the robot signs in to {site}",
    "draft_update_title": "Update how the robot signs in to {site}",
    "draft_body": "The robot found how {site} signs in: {steps}.",
    "draft_rec_title": "Save how you signed in to {site}",
    "draft_rec_body": "You signed in to {site} in the robot's browser. The app noted the steps — which sites and kinds "
                      "of fields you went through, never what you typed: {steps}.",
    "request_rec": "Save the steps you went through on {site} as the sign-in steps “{name}”: check each step's saved "
                   "entry below (or add it with + new), then press Save — the name is filled in. The steps hold no "
                   "password themselves.",
    "request_robot": "{who} proposes how it signs in: the sign-in steps “{name}”. Check each step's saved entry below "
                     "(or add it with + new), then press Save — the name is filled in. The robot signs in with them "
                     "by itself; the steps hold no password themselves.",
    "draft_from": " — e-mailed by {sender}",
    "draft_to": " — to {to}",
    "draft_missing": " Steps marked “+ new” need an entry you add on the form.",
    "draft_gone": "This proposal was saved or put away already.",
    "review_draft_task": "A sign-in steps proposal whose checklist item is closed was still open",
    "review_draft_gone": "A saved sign-in steps proposal whose sign-in steps were deleted",
    "review_recordings": "Notes of the member's sign-ins past their keeping time (7 days; 1 day once saved or put "
                         "away)",
    "review_recording_closed": "A note of the member's sign-in whose proposal was saved or put away was still open",
    "review_update_gone": "An open proposal to update sign-in steps the business can no longer use (deleted, not "
                          "usable by it, or moved to another site)",
    "review_update_gone_answer": "(put away by the app: the sign-in steps “{name}” it updated are gone for this "
                                 "business — the robot proposes the site's steps anew)",
    "review_step": "Sign-in steps “{name}” cannot be used by this business: step {n} — {why}",
    "review_draft_fix": "the draft was put away",
    "review_update_gone_fix": "the draft and its checklist item were put away",
    "review_recording_closed_fix": "marked {status}",
    "review_recordings_fix": "deleted",
    "review_step_fix": "none — reported: the member picks another entry for the step, or makes it usable by this "
                       "business, in Passwords & Keys",
    "login_no_business": "`hcb login …` is a business's: sign-in steps are read only for a business",
    "probe_no_page": "No page is open in this business's browser — `hcb login probe URL` opens the site's sign-in page "
                     "first",
    "probe_failed": "login probe failed: {why}",
    "probe_next_identifier": "submit the identifier first (`hcb browser type {sel} --vault {entry} --field username`, "
                             "then `{submit}`), then `hcb login probe` again — a password or a code step often appears "
                             "only then (identifier first, then the password, alone is NOT multi-step)",
    "probe_ways": ("Other buttons of this sign-in, in the page's own words (→ its selector). One may be the code or link by e-mail: "
                   "press it, then probe again. The app has no step for a way it does not know: `hcb browser handoff --reason "
                   "\"sign in with …\"`, or propose a member step: --steps '[{\"type\": \"member_step\", \"why\": \"…\"}]'"),
    "open_saved_steps": "this is a sign-in page, and the sign-in steps of its site are saved: `hcb login run {name}` signs in with "
                        "all of them (login, codes and links from the mailbox)",
    "probe_provider": "This is {provider}'s own sign-in page. When another site's \"Continue with …\" button led here, that site's "
                      "steps need no step for it: one step {{\"type\": \"sso\", \"provider\": \"{key}\", \"entry\": NAME}} covers "
                      "the button and this page, and the app types the login here.",
    "probe_next_none": "no sign-in on this page — open the site's sign-in page (`hcb login probe URL`), or click its "
                       "sign-in button (`hcb browser click SEL`) and `hcb login probe` again",
    "probe_next_button": "click the sign-in button (`hcb browser click {sel}`), then `hcb login probe` again",
    "probe_next_links": "more than one sign-in link on this page — open the right one: `hcb login probe URL`",
    "probe_next_after": "after each submit, `hcb login probe` again: a code or a new-device step often appears only "
                        "after the password or the e-mail address — its probe suggests the whole sign-in (the login "
                        "typed before it first): propose THAT suggest, once",
    "member_captcha": "solve the CAPTCHA",
    "member_sms": "type the code sent by text message (SMS)",
    "member_wallet_qr": "scan the QR with your phone wallet",
    "member_and": " and ",
    "propose_who": "only a business's main robot proposes sign-in steps",
    "propose_whole": "--whole goes with --update RECIPE: it replaces that recipe's list of steps",
    "propose_bad_steps": "--steps is a JSON list of steps (`hcb login probe` → suggest)",
    "propose_bad_site": "SITE: the site's host name or its sign-in page's address (https://…)",
    "propose_bad_name": "--name: 1-80 letters, digits, spaces and . _ : - (never starting with __)",
    "propose_exists": "“{name}” is saved sign-in steps already — `hcb login propose {site} --update {name} --steps …` "
                      "changes its steps",
    "propose_taken": "“{name}” is another kind of entry in Passwords & Keys — choose another name (--name)",
    "propose_other": "“{name}” is sign-in steps another business uses — choose another name (--name)",
    "propose_other_site": "“{name}” is the sign-in steps for {rsite}, not {site} — choose another name (--name) for "
                          "{site}'s steps",
    "propose_cross_site": "Step {n}: an e-mailed code or link is proposed for {site} only (from {site}, on {site}) — a "
                          "mail from another site ({other}) is the member's to add on the form: leave “from” and "
                          "“site” out",
    "propose_cross_site_text": "Step {n}: a texted code is proposed for {site} only — one typed on another site ({other}) "
                               "is the member's to add on the form: leave “site” out",
    "propose_no_recipe": "--update {name}: no sign-in steps “{name}” this business may use (`hcb login show`)",
    "propose_update_site": "--update {name}: “{name}” signs in to {rsite}, not {site} — SITE is the recipe's own site",
    "propose_open_update": "the open proposal for {site} updates “{name}” — a later proposal for {site} adds to it "
                           "(`--update {name}`, or no --update); another recipe waits until the member saved or put "
                           "that one away",
    "propose_name_open": "“{name}” is this business's open proposal for {other} — choose another name (--name)",
    "propose_note": "The member sees Checklist #{tid}: its button opens Passwords & Keys with these steps filled in — "
                    "they choose (or add) each step's entry and save. Do not add another item or request for it; a "
                    "later proposal for {site} adds to this one. Go on with other work; end with `hcb blocked "
                    "--reason need_user` only when nothing else can go on.",
    "propose_dup_note": "Checklist #{tid} for {site}'s sign-in is still open: it now holds these steps too. ",
    "show_none": "No sign-in steps for {site} this business may use — `hcb login probe` reads its sign-in page, "
                 "`hcb login propose` proposes the steps",
    "show_none_all": "No sign-in steps this business may use — `hcb login probe URL` reads a site's sign-in page",
    "show_not_ready": "A step that is not ok: stop there and say which step it is (`hcb blocked --reason need_user` "
                      "when nothing else can go on) — the member fixes it in Passwords & Keys.",
    "do_then": " ; then ",
    "do_credentials_user": "hcb browser type {sel} --vault {entry} --field username",
    "do_credentials_pw": "hcb browser type {sel} --vault {entry}",
    "do_credentials_pw_next": "hcb browser type {sel} --vault {entry} (on this page — if it is not there yet, the site "
                              "asks for the username first: press this page's Next or sign-in button (hcb browser "
                              "click SEL), then type it on the page that opens)",
    "do_credentials_pw_any": "hcb browser type SEL --vault {entry} (its password field — on this page, or on the page "
                             "its button opens)",
    "do_credentials_pw_if": "only if the page then asks for a password (a site that mails a code or a link next asks "
                            "none — go on to the next step): hcb browser type SEL --vault {entry}, then its button "
                            "(hcb browser click SEL)",
    "do_submit": "hcb browser click {sel}",
    "do_submit_any": "press its sign-in button (hcb browser click SEL)",
    "do_sso_start": "hcb browser click {sel} (the “{provider}” button)",
    "do_sso_entry": "on {host}: hcb browser type SEL --vault {entry} --field username, then the password page: hcb "
                    "browser type SEL --vault {entry} (typed only on {host})",
    "do_sso_session": "pick the account on {provider}'s chooser (nothing is typed) — a password page, a consent "
                      "screen or “Couldn't sign you in” is the member's: stop",
    "do_email_code": "hcb browser type {sel} --mailcode {entry} --recipe {recipe} --step {n}",
    "do_sms_code": "hcb browser type {sel} --textcode {entry} --recipe {recipe} --step {n}",
    "do_email_link": "hcb browser open --maillink {entry} --recipe {recipe} --step {n}",
    "do_totp": "hcb browser type {sel} --vault {entry}",
    "do_member": "hcb browser handoff --reason {why} --vault {recipe}",
    "recipe_flag": "--recipe R goes with --mailcode NAME or --maillink NAME (its e-mail step)",
    "recipe_unusable": "“{name}” is no sign-in steps this business may use (`hcb login show`)",
    "recipe_no_mail_step": "“{recipe}” has no {what} step with the mailbox “{name}” (`hcb login show {recipe}`)",
    "step_flag": "--step N goes with --recipe R (the number of R's e-mail step: its `do` line has it)",
    "step_bad": "--step N: the number of a step of the sign-in steps (`hcb login show`)",
    "recipe_which_step": "“{recipe}” has several {what} steps with the mailbox “{name}” (steps {steps}) — add the "
                         "step's number: --step N (each step's `do` line in `hcb login show {recipe}` has it)",
    "recipe_step_state": "step {n} of “{recipe}” cannot be used now ({state}) — stop and say which step it is",
}

STEP_TYPES = [{"key": k, "label": WORDS["step_labels"][k], "accepts": [ACCEPTS[k]] if ACCEPTS[k] else [],
               "accepts_label": vault.KIND_WORDS.get(ACCEPTS[k], "") if ACCEPTS[k] else "",
               "needs": {"credentials": "entry", "sso": "provider", "email_code": "entry", "email_link": "entry",
                         "sms_code": "entry", "totp": "entry", "member_step": "why"}[k],
               "tip": WORDS["step_tips"][k]} for k in TYPES]


def words(word: str, /, **kw: Any) -> str:
    """WORDS[word] with its {fields} filled in (a word without them as it is)."""
    w = WORDS.get(word, word)
    try:
        return w.format(**kw) if kw and isinstance(w, str) else w
    except (KeyError, IndexError, ValueError):
        return w



def recipe_site(url: str | None) -> str:
    """The recipe's site: the registrable site of its sign-in page."""
    return browser.site(browser.host_of(url)) if url else ""


def _hostname(v: Any) -> str:
    from . import mailbox
    return mailbox._hostname(v)


def step_site(step: dict, rsite: str) -> str:
    """Where a step happens: its `site` (a host), else the recipe's site; an sso step: its provider's first exact host."""
    if step.get("type") == "sso":
        hosts = list(vault.SSO_HOSTS.get(step.get("provider") or "", {}))
        return hosts[0] if hosts else ""
    return str(step.get("site") or "").strip().lower() or rsite


def sso_url(provider: str) -> str:
    hosts = list(vault.SSO_HOSTS.get(provider or "", {}))
    return f"https://{hosts[0]}/" if hosts else ""


def sso_host_ok(provider: str, url: str | None) -> bool:
    """A provider entry's URL: its host EXACTLY one of SSO_HOSTS[provider], its path that host's sign-in path (or /)."""
    u = str(url or "").strip()
    if not re.match(r"^https://", u, re.I):
        return False
    host = browser.host_of(u)
    hosts = vault.SSO_HOSTS.get(provider or "") or {}
    if host not in hosts:
        return False
    try:
        path = urllib.parse.urlsplit(u).path or "/"
    except ValueError:
        return False
    return path == "/" or bool(re.match(hosts[host], path))


def sso_provider_of(url: str | None) -> str:
    host = browser.host_of(url)
    for p, hosts in vault.SSO_HOSTS.items():
        if host in hosts:
            return p
    return ""


def sso_provider_site(url: str | None) -> str:
    host = browser.host_of(url)
    if not host:
        return ""
    s = browser.site(host)
    for p, hosts in vault.SSO_HOSTS.items():
        if s and any(browser.site(h) == s for h in hosts):
            return p
    return ""


SAME_ACCOUNT = {
    "google": frozenset(("youtube.com", "www.youtube.com", "m.youtube.com", "studio.youtube.com", "music.youtube.com",
                         "accounts.youtube.com", "tv.youtube.com", "googleapis.com", "www.googleapis.com", "withgoogle.com")),
    "microsoft": frozenset((
        "microsoft.com", "www.microsoft.com", "login.microsoft.com", "account.microsoft.com", "myaccount.microsoft.com",
        "mysignins.microsoft.com", "myapps.microsoft.com", "admin.microsoft.com", "entra.microsoft.com", "azure.microsoft.com",
        "partner.microsoft.com", "developer.microsoft.com", "learn.microsoft.com", "teams.microsoft.com", "ads.microsoft.com",
        "ui.ads.microsoft.com", "bingads.microsoft.com", "intune.microsoft.com", "security.microsoft.com", "purview.microsoft.com",
        "appsource.microsoft.com",
        "azure.com", "www.azure.com", "portal.azure.com", "dev.azure.com", "ai.azure.com", "ml.azure.com",
        "office.com", "www.office.com", "portal.office.com", "outlook.office.com")),
}


def sso_provider_company(url: str | None) -> str:
    host = browser.host_of(url)
    return sso_provider_site(url) or next((p for p, hosts in SAME_ACCOUNT.items() if host in hosts), "")


def typed_at(prov: str, url: str | None) -> dict[str, str]:
    hosts = dict(vault.SSO_HOSTS.get(prov) or {})
    if prov == "microsoft" and browser.site(browser.host_of(url)) == "microsoft.com":
        hosts["login.microsoft.com"] = r"^/"
    return hosts


def same_account(url: str | None, site: str) -> bool:
    from . import connect_oauth
    host = browser.host_of(url)
    if prov := sso_provider_company(f"https://{site}/"):
        return sso_provider_company(url) == prov
    return browser.same_site(host, site) and not connect_oauth.shared(host, site)


def segment_ok(seg: str) -> bool:
    return signin_record.segment_ok(seg)


def filter_path(path: str) -> str:
    """A path with every segment that fails `segment_ok` as `*` (the recorder keeps structure only)."""
    return signin_record.filter_path(path)


def _secretish(text: str) -> bool:
    return bool(text) and (vault.contains_known(text) or vault.looks_like_key(text))



def _rows() -> list[dict]:
    return db.q("SELECT * FROM vault")


def _candidates(entry: str, rows: list[dict]) -> list[dict]:
    out = [r for r in rows if r["name"] == entry]
    out += [r for r in rows if r["name"] != entry and entry in vault.aliases_of(r) and not r["name"].startswith("__")
            and r.get("kind") != "code"]
    return out


def _check_entry_row(n: int, st: dict, r: dict, rsite: str) -> str | None:
    """Why row `r` cannot be the entry of step `st` (kind, site), or None."""
    typ = st["type"]
    want = ACCEPTS[typ]
    name = r["name"]
    if r.get("kind") != want:
        return words("entry_kind", n=n, entry=name, got=vault.KIND_WORDS.get(r.get("kind"), r.get("kind")),
                     kind=vault.KIND_WORDS.get(want, want))
    url = str(r.get("url") or "").strip()
    if typ == "credentials":
        if not url or not browser.host_of(url):
            return words("no_site", entry=name)
        site = step_site(st, rsite)
        if not browser.same_site(browser.host_of(url), site):
            return words("other_site", n=n, entry=name, host=browser.host_of(url), site=site)
    elif typ == "sso":
        p = st.get("provider") or ""
        if not sso_host_ok(p, url):
            return words("sso_exact", provider=PROVIDER_NAMES.get(p, p), url=sso_url(p))
    elif typ == "totp":
        if url:
            site = step_site(st, rsite)
            if not browser.same_site(browser.host_of(url), site):
                return words("other_site", n=n, entry=name, host=browser.host_of(url), site=site)
    return None


def _check_step(n: int, st: Any, name: str, rsite: str, rows: list[dict], draft: bool) -> tuple[str | None, dict]:
    """(why step n is refused or None, the step as stored: its keys trimmed, empty ones dropped)."""
    if not isinstance(st, dict):
        return words("bad_step", n=n), {}
    for k in st:
        if k not in STEP_KEYS:
            return words("unknown_key", n=n, key=str(k)[:40]), {}
    typ = st.get("type")
    if typ not in TYPES:
        return words("bad_type", n=n), {}
    out: dict[str, Any] = {"type": typ}
    for k in ("entry", "provider", "site", "from", "to", "why"):
        v = st.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            return words("bad_step", n=n), {}
        v = v.strip()
        if v:
            out[k] = v
    entry = out.get("entry", "")
    if typ == "member_step":
        if entry:
            return words("member_entry", n=n), {}
        why = out.get("why", "")
        if not why:
            return words("need_why", n=n), {}
        if len(why) > WHY_MAX:
            return words("why_long", n=n), {}
        if PASSKEY_RE.search(why) or (WALLET_EXT_RE.search(why) and not WALLET_QR_RE.search(why)):
            return WORDS["unsupported"], {}
        if _secretish(why):
            return words("selector_secret", n=n), {}
    elif "why" in out:
        return words("unknown_key", n=n, key="why"), {}
    if typ == "sso":
        p = out.get("provider", "")
        if p not in PROVIDERS:
            return words("need_provider", n=n), {}
        if "site" in out and out["site"].lower() not in (vault.SSO_HOSTS.get(p) or {}):
            return words("sso_site", n=n, provider=PROVIDER_NAMES[p]), {}
        out.pop("site", None)
    elif "provider" in out:
        return words("unknown_key", n=n, key="provider"), {}
    if "site" in out:
        h = _hostname(out["site"])
        if not h:
            return words("bad_site", n=n), {}
        out["site"] = h
    if typ in ("email_code", "email_link"):
        from . import mailbox
        if "from" in out:
            h = _hostname(out["from"])
            if not h or browser.site(h) != h:
                return words("bad_from", n=n), {}
            out["from"] = h
        sender = out.get("from") or browser.site(step_site(out, rsite))
        if sender in mailbox.PUBLIC_MAIL:
            return words("public_from", n=n, site=sender), {}
        if sender in mailbox.SHARED_SENDERS and typ == "email_link":
            return words("shared_link", n=n, site=sender), {}
        if "to" in out:
            to = out["to"].lower()
            if len(to) > 254 or not mailbox._ADDR_RE.match(to):
                return words("bad_to", n=n), {}
            out["to"] = to
    else:
        for k in ("from", "to"):
            if k in out:
                return words("unknown_key", n=n, key=k), {}
    fields = st.get("fields")
    if fields not in (None, {}):
        if not isinstance(fields, dict) or any(k not in FIELD_KEYS for k in fields):
            return words("bad_fields", n=n), {}
        clean = {}
        for k, v in fields.items():
            if v in (None, ""):
                continue
            if not isinstance(v, str) or len(v) > SELECTOR_MAX:
                return words("bad_fields", n=n), {}
            if _secretish(v):
                return words("selector_secret", n=n), {}
            clean[k] = v.strip()
        if clean:
            out["fields"] = clean
    check = st.get("check")
    if check not in (None, {}):
        if not isinstance(check, dict) or len(check) != 1 or next(iter(check)) not in CHECK_KEYS \
                or not isinstance(next(iter(check.values())), str) or not next(iter(check.values())).strip():
            return words("bad_check", n=n), {}
        (ck, cv), = check.items()
        cv = cv.strip()
        if ck == "host":
            h = _hostname(cv)
            if not h:
                return words("bad_check", n=n), {}
            cv = h
        elif ck == "path":
            if not cv.startswith("/") or "?" in cv or "#" in cv or len(cv) > SELECTOR_MAX:
                return words("bad_check", n=n), {}
            if any(not segment_ok(s) for s in cv.split("/") if s):
                return words("path_segment", n=n), {}
        elif ck == "selector":
            if len(cv) > SELECTOR_MAX:
                return words("bad_fields", n=n), {}
        elif ck == "text":
            if len(cv) > CHECK_TEXT_MAX:
                return words("check_long", n=n), {}
        if _secretish(cv):
            return words("selector_secret", n=n), {}
        out["check"] = {ck: cv}
    want = ACCEPTS[typ]
    if want:
        if len(entry) > ENTRY_MAX:
            return words("entry_missing", n=n, entry=entry[:40] + "…"), {}
        if entry.startswith("__"):
            return words("entry_internal", n=n, entry=entry), {}
        if entry and entry == name:
            return words("entry_self", n=n), {}
        if not entry:
            if typ != "sso" and not draft:
                return words("need_entry", n=n, kind=vault.KIND_WORDS.get(want, want)), {}
        else:
            cands = _candidates(entry, rows)
            if not cands and not draft:
                return words("entry_missing", n=n, entry=entry), {}
            for r in cands:
                why = _check_entry_row(n, out, r, rsite)
                if why:
                    return why, {}
    return None, out


def clean_recipe(name: str, spec: Any, url: str | None, rows: list[dict] | None = None, *,
                 draft: bool = False) -> tuple[str | None, dict]:
    """(why the recipe cannot be saved or None, its spec as stored)."""
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I) or not browser.host_of(u):
        return WORDS["bad_url"], {}
    if not isinstance(spec, dict) or set(spec) - {"steps"} or not isinstance(spec.get("steps"), list):
        return WORDS["bad_spec"], {}
    steps = spec["steps"]
    if not 1 <= len(steps) <= vault.STEPS_MAX:
        return words("steps_count", max=vault.STEPS_MAX), {}
    try:
        size = len(json.dumps(spec, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return WORDS["bad_spec"], {}
    if size > vault.SPEC_MAX_BYTES:
        return words("too_big", max=vault.SPEC_MAX_BYTES), {}
    rows = _rows() if rows is None else rows
    rsite = recipe_site(u)
    out = []
    for n, st in enumerate(steps, 1):
        why, clean = _check_step(n, st, name, rsite, rows, draft)
        if why:
            return why, {}
        out.append(clean)
    if sum(1 for s in out if s["type"] == "sso") > 1:
        return WORDS["two_sso"], {}
    if sum(1 for s in out if s["type"] == "member_step") > 1:
        return WORDS["two_member"], {}
    return None, {"steps": out}


def check_recipe(name: str, spec: Any, url: str | None, rows: list[dict] | None = None, *,
                 draft: bool = False) -> str | None:
    return clean_recipe(name, spec, url, rows, draft=draft)[0]



def _bot_only(row: dict | None) -> bool:
    from . import agent_api
    return agent_api._bot_only(row)


def _gate_for(bid: str, cache: dict, url: str | None = None) -> bool:
    key = ("local", url or "")
    if key not in cache:
        try:
            from . import cloud_browser
            cache[key] = cloud_browser.backend_for(bid, url=url or None)[0] == "local" and not (
                browser.on_member(bid) and browser.stays_on_member(bid, url))
        except Exception:
            cache[key] = True
    return cache[key]


def gate_words(bid: str | None, robot: bool = False) -> str:
    here = bool(bid) and (browser.on_member(bid) or bool(browser.member_handoff(bid)))
    return WORDS[("robot_" if robot else "") + "google_gate" + ("_member" if here else "")]


def _state(st: dict, bid: str, rows: list[dict], rsite: str, cache: dict, url: str = "") -> tuple[str, str]:
    typ = st.get("type")
    entry = str(st.get("entry") or "")
    if typ == "member_step":
        return "ok", ""
    if typ == "sso" and not entry:
        return ("gate" if st.get("provider") == "google" and _gate_for(bid, cache, url) else "session"), ""
    if not entry or entry.startswith("__"):
        return "missing", ""
    r = vault.resolve(entry, bid, rows)
    row = r["row"]
    if r["via"] == "ambiguous":
        return "ambiguous", ""
    if not row or row["name"].startswith("__"):
        return "missing", ""
    if _bot_only(row):
        return "bot only", row["name"]
    if not vault._in_scope(row, bid):
        return "other scope", row["name"]
    if row.get("kind") != ACCEPTS.get(typ):
        return "wrong kind", row["name"]
    if _check_entry_row(0, st, row, rsite):
        return "no site", row["name"]
    if typ == "sso" and st.get("provider") == "google" and _gate_for(bid, cache, url):
        return "gate", row["name"]
    if typ == "sms_code":
        from . import phonebox
        if not phonebox.state(row)["ok"]:
            return "not ready", row["name"]
    return "ok", row["name"]


def steps_for(row: dict, bid: str | None, rows: list[dict] | None = None) -> dict:
    if not bid:
        raise ValueError("sign-in steps are resolved only for a business")
    rows = _rows() if rows is None else rows
    rsite = recipe_site(row.get("url"))
    cache: dict = {}
    out = []
    for n, st in enumerate(vault.spec_of(row).get("steps") or [], 1):
        if not isinstance(st, dict):
            continue
        state, real = _state(st, bid, rows, rsite, cache, str(row.get("url") or ""))
        s = {"n": n, "type": st.get("type"), "entry": str(st.get("entry") or ""), "site": step_site(st, rsite),
             "state": state}
        if st.get("type") in ("email_code", "email_link"):
            s["from"] = st.get("from") or browser.site(s["site"])
            if st.get("to"):
                s["to"] = st["to"]
        if st.get("type") == "sso":
            s["provider"] = st.get("provider") or ""
        if st.get("type") == "member_step":
            s["why"] = st.get("why") or ""
        if real and real != s["entry"]:
            s["uses"] = real
        out.append(s)
    return {"steps": out, "ready": bool(out) and all(s["state"] in OK_STATES for s in out)}


def state_words(s: dict, biz: str = "") -> str:
    st = s.get("state") or ""
    key = "state_" + st.replace(" ", "_")
    kind = vault.KIND_WORDS.get(ACCEPTS.get(s.get("type") or "", ""), "entry")
    if st == "gate":
        return WORDS["google_gate"]
    if st == "not ready":
        from . import phonebox
        return words(key, entry=s.get("entry") or "", why=phonebox.state(s.get("uses") or s.get("entry") or "")["words"])
    return words(key, entry=s.get("entry") or "", biz=biz, kind=kind, site=s.get("site") or "",
                 provider=PROVIDER_NAMES.get(s.get("provider") or "", s.get("provider") or ""))


def step_name(st: dict) -> str:
    if st.get("type") == "member_step":
        return WORDS["step_short"]["member_step"]
    if st.get("type") == "sso" and not st.get("entry"):
        p = st.get("provider") or ""
        return WORDS["step_short"]["sso_session"].format(provider=PROVIDER_NAMES.get(p, p))
    return str(st.get("entry") or "?")


def steps_label(row: dict) -> str:
    steps = [s for s in vault.spec_of(row).get("steps") or [] if isinstance(s, dict)]
    if not steps:
        return ""
    names = " → ".join(step_name(s) for s in steps)
    return words("steps_label_one" if len(steps) == 1 else "steps_label", n=len(steps), names=names)


def uses_entry(row: dict, entry: str) -> bool:
    """Whether recipe `row` names `entry` in a step (by that name)."""
    return any(isinstance(s, dict) and s.get("entry") == entry for s in vault.spec_of(row).get("steps") or [])


def _usable(bid: str, rows: list[dict]) -> list[dict]:
    names = {e["name"] for e in vault.list_entries(business_id=bid)}
    return [r for r in rows if r.get("kind") == "signin" and r["name"] in names]


def _on_site(row: dict, site: str, rsite: str) -> bool:
    if rsite == site:
        return True
    return any(isinstance(s, dict) and s.get("type") != "sso" and browser.site(step_site(s, rsite)) == site
               for s in vault.spec_of(row).get("steps") or [])


def recipes_for(bid: str, site: str | None = None, rows: list[dict] | None = None) -> list[dict]:
    """Every recipe business `bid` may use (for `site`: its sign-in page's site, or a step's), with its steps for it: [{name, url, site, ready, steps}] — names and states only, never a value."""
    if not bid:
        raise ValueError("sign-in steps are resolved only for a business")
    rows = _rows() if rows is None else rows
    want = browser.site(browser.host_of(site) or site) if site else ""
    out = []
    for r in sorted(_usable(bid, rows), key=lambda x: x["name"]):
        rsite = recipe_site(r.get("url"))
        if want and not _on_site(r, want, rsite):
            continue
        got = steps_for(r, bid, rows)
        out.append({"name": r["name"], "url": r.get("url") or "", "site": rsite, "ready": got["ready"],
                    "steps": got["steps"]})
    return out


def ready_for(bid: str, site: str | None) -> list[dict]:
    """The recipes business `bid` may use for `site` that are ready (every step ok or session) — the mailed-code gate (agent_api `--mailcode` without a login for the site) and the hand-off refusal ask it."""
    if not bid or not site:
        return []
    return [r for r in recipes_for(bid, site) if r["ready"]]


def mail_step(row: dict, mailbox_name: str, bid: str, rows: list[dict] | None = None) -> dict | None:
    """Recipe `row`'s first email_* step naming mailbox NAME (by its name or the entry it reads) for business `bid`, as steps_for shows it — `--mailcode … --recipe R` takes its site, `from` and `to` from it."""
    for s in steps_for(row, bid, rows)["steps"]:
        if s["type"] in ("email_code", "email_link") and mailbox_name in (s["entry"], s.get("uses")):
            return s
    return None



TRIES_WINDOW_S = 6 * 3600
TRIES_MEMO_S = 60
_tries_lock = threading.Lock()
_tries_memo: dict[tuple[str, str], tuple[int, float, tuple[str, float]]] = {}
_vault_gen = [0]


def vault_changed() -> None:
    with _tries_lock:
        _vault_gen[0] += 1
        _tries_memo.clear()
    from . import registration_consent
    registration_consent.needs_changed()


def entries_mark(bid: str, row: dict, rows: list[dict] | None = None) -> tuple[str, float]:
    rows = _rows() if rows is None else rows
    by = {r["name"]: r for r in rows}
    got = steps_for(row, bid, rows)
    parts = [row["name"]]
    changed = vault.saved_at(row)
    for s in got["steps"]:
        real = s.get("uses") or s.get("entry") or ""
        parts.append(f"{s['n']}:{s['type']}:{real}")
        if real and real in by:
            changed = max(changed, vault.saved_at(by[real]))
    return "|".join(parts), changed


def tries(bid: str, recipe: str, *, fresh: bool = False) -> dict:
    from . import signin_runner
    now = time.time()
    key = (bid, recipe)
    mark = None
    with _tries_lock:
        m = _tries_memo.get(key)
        if not fresh and m and m[0] == _vault_gen[0] and now - m[1] < TRIES_MEMO_S:
            mark = m[2]
        gen = _vault_gen[0]
    if mark is None:
        row = db.q1("SELECT * FROM vault WHERE name=? AND kind='signin'", (recipe,))
        mark = entries_mark(bid, row) if row else ("", 0.0)
        with _tries_lock:
            if _vault_gen[0] == gen:
                _tries_memo[key] = (gen, now, mark)
    fp, changed = mark
    since = max(now - TRIES_WINDOW_S, changed)
    rows = db.q(f"SELECT target, actor FROM {signin_runner.TABLE} WHERE business_id=? AND recipe=? AND started_at>? "
                "AND counted=1 AND fp=? AND (status IN ('failed', 'new_step', 'running') OR "
                "(status='blocked' AND target='own'))", (bid, recipe, since, fp))
    member = db.q1(f"SELECT COUNT(*) AS c FROM {signin_runner.TABLE} WHERE business_id=? AND recipe=? "
                   "AND started_at>? AND counted=1 AND fp=? AND status='member' AND target='own'",
                   (bid, recipe, since, fp))
    robot = db.q1(f"SELECT COUNT(*) AS c FROM {signin_runner.TABLE} WHERE business_id=? AND recipe=? AND started_at>? "
                  "AND counted=1 AND fp=? AND actor='robot' AND target='verify'", (bid, recipe, changed, fp))
    return {"n": len(rows), "member": int((member or {}).get("c") or 0), "robot": int((robot or {}).get("c") or 0),
            "changed": changed, "fp": fp}



def _draft_row(d: dict | None) -> dict | None:
    if not d:
        return None
    return {**d, "steps": db.jload(d.get("steps"), []) or []}


def draft(draft_id: int) -> dict | None:
    return _draft_row(db.q1("SELECT * FROM signin_drafts WHERE id=?", (int(draft_id),)))


def open_draft(bid: str, site: str) -> dict | None:
    return _draft_row(db.q1("SELECT * FROM signin_drafts WHERE business_id=? AND site=? AND status='open' "
                            "ORDER BY id DESC LIMIT 1", (bid, site)))


def _merge(old: list[dict], new: list[dict], *, keep: bool = False) -> list[dict]:
    """A new proposal's steps onto an open draft's: a step of the same type and entry replaced in place, others added."""
    out = [dict(s) for s in old]
    for s in new:
        i = next((j for j, o in enumerate(out) if o.get("type") == s.get("type")
                  and str(o.get("entry") or "") == str(s.get("entry") or "")), None)
        if i is None:
            out.append(dict(s))
        else:
            out[i] = _merged_step(out[i], s, whole_fields=True) if keep else dict(s)
    return out


CODE_STEP_TYPES = ("email_code", "email_link", "sms_code", "totp")
_CODE_WHY_RE = re.compile(r"(?i)\bcodes?\b|\bsms\b|text message|\btexted\b|\bone-time\b")


def _code_step(s: dict) -> bool:
    t = s.get("type")
    return t in CODE_STEP_TYPES or (t == "member_step" and bool(_CODE_WHY_RE.search(str(s.get("why") or ""))))


def _key(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _merged_step(old: dict, new: dict, *, whole_fields: bool = False) -> dict:
    t = new.get("type")
    same_type = old.get("type") == t
    same_entry = same_type and str(old.get("entry") or "") == str(new.get("entry") or "")
    if t == "sso" and old.get("provider") != new.get("provider"):
        return dict(new)
    keep = {k: v for k, v in old.items() if k in ("site", "check")}
    if same_type and "from" in old:
        keep["from"] = old["from"]
    if same_entry and "to" in old:
        keep["to"] = old["to"]
    out = {**keep, **new}
    if whole_fields and isinstance(new.get("fields"), dict) and new["fields"]:
        f = dict(new["fields"])
    elif isinstance(old.get("fields"), dict):
        f = {**old["fields"], **(new.get("fields") or {})}
    else:
        f = new.get("fields")
    if f:
        out["fields"] = f
    return out


def merge_update(saved: list[dict], new: list[dict], *, fill: bool = False) -> list[dict]:
    old = [dict(s) for s in saved if isinstance(s, dict)]
    rec = [dict(s) for s in new if isinstance(s, dict)]
    if not rec:
        return old
    used: set[int] = set()
    match: list[int | None] = [None] * len(rec)

    def sels(s: dict) -> set:
        f = s.get("fields")
        return {(k, v) for k, v in f.items() if isinstance(v, str)} if isinstance(f, dict) else set()

    def code_same(o: dict, s: dict) -> bool:
        return s.get("type") != "member_step" or _code_step(o) == _code_step(s)

    passes = (
        lambda o, s: o.get("type") == s.get("type") and str(o.get("entry") or "") == str(s.get("entry") or "")
        and code_same(o, s),
        lambda o, s: o.get("type") == s.get("type") and code_same(o, s),
        lambda o, s: s.get("type") == "member_step" and o.get("type") == "member_step",
        lambda o, s: _code_step(s) and _code_step(o),
    )
    for ok in passes:
        for n, s in enumerate(rec):
            if match[n] is not None:
                continue
            cands = [j for j, o in enumerate(old) if j not in used and ok(o, s)]
            if not cands:
                continue
            mine = sels(s)
            j = next((c for c in cands if mine and mine & sels(old[c])), cands[0])
            used.add(j)
            match[n] = j
    if fill:
        for n, (s, i) in enumerate(zip(rec, match)):
            if i is not None and not s.get("entry") and old[i].get("entry") and old[i].get("type") == s.get("type") \
                    and (s.get("type") != "sso" or old[i].get("provider") == s.get("provider")):
                rec[n] = {**s, "entry": old[i]["entry"]}
    merged = [_merged_step(old[i], s) if i is not None else s for s, i in zip(rec, match)]
    first = rec[0].get("type")
    if match[0] in (None, 0) and (first in ("credentials", "sso") or (old and first == old[0].get("type"))):
        same_way = match[0] == 0 and all(str(rec[0].get(k) or "") in ("", str(old[0].get(k) or "")) for k in ("entry", "provider"))
        nothing_new = all(i is not None and old[i].get("type") == s.get("type") and (
            s.get("type") != "member_step" or _key(old[i].get("why")) == _key(s.get("why"))) for s, i in zip(rec, match))
        for j, o in enumerate(old) if same_way and nothing_new else ():
            if j not in used and _code_step(o):
                at = max(n for n, i in enumerate(match) if i is not None and i < j)
                merged.insert(at + 1, o)
                match.insert(at + 1, j)
        return merged
    pos: list[float] = []
    for n, i in enumerate(match):
        if i is not None:
            pos.append(float(i))
            continue
        prev = next((pos[m] for m in range(n - 1, -1, -1)), None)
        if prev is not None:
            pos.append(prev + 0.001)
            continue
        nxt = next((float(match[m]) for m in range(n + 1, len(match)) if match[m] is not None), None)
        pos.append(nxt - 0.5 + n * 0.001 if nxt is not None else len(old) + n * 0.001)
    slots = [(float(j), 0, o) for j, o in enumerate(old) if j not in used]
    slots += [(p, 1, s) for p, s in zip(pos, merged)]
    return [s for _, _, s in sorted(slots, key=lambda x: (x[0], x[1]))]


def propose_draft(bid: str, site: str, steps: Any, *, name: str = "", url: str = "", source: str = "robot",
                  replaces: str = "", whole: bool = False, lead: str = "",
                  lead_guess: bool = True) -> dict:
    if not bid:
        raise ValueError("a sign-in proposal is a business's")
    site = browser.site(browser.host_of(site) or site)
    if not site:
        raise ValueError(WORDS["bad_url"])
    if source not in ("robot", "recording"):
        raise ValueError("source: robot | recording")
    url = str(url or "").strip() or f"https://{site}/"
    new = list(steps) if isinstance(steps, list) else []
    old = open_draft(bid, site)
    if old and old.get("replaces") and replaces and old["replaces"] != replaces:
        raise ValueError(words("propose_open_update", site=site, name=old["replaces"]))
    upd = replaces or (old or {}).get("replaces") or ""
    if source == "robot":
        own = [x for x in {site, recipe_site(url), recipe_site((old or {}).get("url"))} if x]
        for n, st in enumerate(new, 1):
            if not isinstance(st, dict) or st.get("type") not in ("email_code", "email_link", "sms_code"):
                continue
            on = _hostname(st.get("site")) if isinstance(st.get("site"), str) and st.get("site").strip() else ""
            frm = _hostname(st.get("from")) if isinstance(st.get("from"), str) and st.get("from").strip() else ""
            for other in (on, frm):
                if other and not all(browser.same_site(other, x) for x in own):
                    raise ValueError(words("propose_cross_site_text" if st["type"] == "sms_code" else "propose_cross_site",
                                           n=n, site=site, other=other))
    base = old["steps"] if old else []
    if whole:
        base = []
    elif replaces and not (old or {}).get("replaces"):
        rep_row = db.q1("SELECT * FROM vault WHERE name=? AND kind='signin'", (replaces,))
        saved = [dict(x) for x in (vault.spec_of(rep_row).get("steps") or []) if isinstance(x, dict)] if rep_row else []
        base = _merge(saved, base, keep=True)
    merged = new if whole else _merge(base, new, keep=bool(upd))
    merged = lead_steps(bid, site, merged, prefer=lead, guess=lead_guess)
    nm = upd or str(name or (old or {}).get("name") or "").strip()
    why, clean = clean_recipe(nm, {"steps": merged}, url, draft=True)
    if why:
        raise ValueError(why)
    now = db.now()
    if old:
        fields = {"steps": json.dumps(clean["steps"]), "updated_at": now}
        if source == "robot" and old.get("source") == "recording":
            fields["source"] = "robot"
        if nm:
            fields["name"] = nm
        if replaces and not old.get("replaces"):
            fields["replaces"] = replaces
            fields["url"] = url
        elif url and not old.get("url"):
            fields["url"] = url
        db.update("signin_drafts", "id", old["id"], fields)
        return {"draft": draft(old["id"]), "appended": True}
    did = db.insert("signin_drafts", {"business_id": bid, "site": site, "name": nm, "url": url,
                                      "steps": json.dumps(clean["steps"]), "source": source, "replaces": replaces,
                                      "status": "open", "created_at": now, "updated_at": now})
    return {"draft": draft(did), "appended": False}


def set_draft_task(draft_id: int, task_id: int | None) -> None:
    db.update("signin_drafts", "id", int(draft_id), {"task_id": task_id, "updated_at": db.now()})


def draft_title(site: str, update: bool = False) -> str:
    return words("draft_update_title" if update else "draft_title", site=site)


def step_label(s: dict) -> str:
    pv = PROVIDER_NAMES.get(s.get("provider") or "") if s.get("type") == "sso" else ""
    return words("sso_with", provider=pv) if pv else str(WORDS["step_labels"].get(s.get("type"), s.get("type")))


def draft_body(d: dict, key: str = "draft_body") -> str:
    own = [x for x in {d.get("site") or "", recipe_site(d.get("url"))} if x]
    names = " → ".join(f"{step_label(s)}"
                       + (f" (“{s['entry']}”)" if s.get("entry") else "")
                       + (words("draft_from", sender=s["from"]) if s.get("from") and
                          not (own and all(browser.same_site(str(s["from"]), x) for x in own)) else "")
                       + (words("draft_to", to=s["to"]) if s.get("to") else "") for s in d.get("steps") or [])
    missing = any(ACCEPTS.get(s.get("type") or "") and not s.get("entry") and s.get("type") != "sso"
                  for s in d.get("steps") or [])
    return words(key, site=d.get("site") or "", steps=names) + (WORDS["draft_missing"] if missing else "")


def draft_view(d: dict) -> dict:
    bid = d["business_id"]
    rows = _rows()
    row = {"name": d.get("name") or "", "kind": "signin", "url": d.get("url") or "", "spec": {"steps": d["steps"]}}
    got = steps_for(row, bid, rows) if db.business(bid) else {"steps": [], "ready": False}
    states = {s["n"]: s for s in got["steps"]}
    steps = []
    for n, st in enumerate(d["steps"], 1):
        s = {**st, "n": n}
        g = states.get(n)
        if g:
            s["state"] = g["state"]
            s["state_words"] = "" if g["state"] in OK_STATES else state_words(g, (db.business(bid) or {}).get("name", ""))
        steps.append(s)
    rep = next((r for r in rows if r["name"] == d.get("replaces") and r.get("kind") == "signin"), None) \
        if d.get("replaces") else None
    return {"id": d["id"], "business_id": bid, "site": d["site"], "name": d.get("name") or d.get("replaces") or "",
            "url": d.get("url") or (rep or {}).get("url") or "", "steps": steps, "source": d.get("source") or "robot",
            "replaces": d.get("replaces") or "", "status": d["status"], "task_id": d.get("task_id"),
            "recipe": vault._public(rep) if rep else None,
            "words": {"gone": WORDS["draft_gone"]} if d["status"] != "open" else {}}


def drafts_saved(name: str, draft_id: Any = None) -> list[int]:
    ids: list[int] = []
    try:
        did = int(draft_id) if draft_id not in (None, "") else None
    except (TypeError, ValueError):
        did = None
    saved = db.q1("SELECT * FROM vault WHERE name=? AND kind='signin'", (name,))
    if did is not None:
        rows = []
        for r in db.q("SELECT id, business_id, name, replaces FROM signin_drafts WHERE status='open' AND id=?", (did,)):
            own = {r["name"] or "", r["replaces"] or ""} - {""}
            if (not own or name in own) and saved and vault._in_scope(saved, r["business_id"]):
                rows.append(r)
    else:
        held = [x for x in (vault.spec_of(saved).get("steps") or []) if isinstance(x, dict)] if saved else []
        ssite = recipe_site(saved.get("url")) if saved else ""
        rows = [r for r in db.q("SELECT id, business_id, site, steps FROM signin_drafts WHERE status='open' AND name=? "
                                "AND COALESCE(replaces, '')=''", (name,))
                if saved and vault._in_scope(saved, r["business_id"]) and ssite and r["site"] == ssite
                and _holds(held, db.jload(r["steps"], []) or [])]
    now = db.now()
    for r in rows:
        db.update("signin_drafts", "id", r["id"], {"status": "saved", "name": name, "updated_at": now})
        db.x("UPDATE signin_recordings SET status='saved', updated_at=? WHERE draft_id=? AND status='open'",
             (now, r["id"]))
        ids.append(r["id"])
    return ids


def update_gone(d: dict, rows: list[dict] | None = None) -> bool:
    """An open draft's `replaces` recipe is no longer one its business may update for the draft's site: deleted, not usable by it (Usable by unticked, HyperC Bot's own), or its address moved to another site."""
    if not d.get("replaces"):
        return False
    rows = _rows() if rows is None else rows
    rep = next((r for r in rows if r["name"] == d["replaces"] and r.get("kind") == "signin"), None)
    return (not rep or rep["name"] not in _usable_names(d["business_id"]) or _bot_only(rep)
            or recipe_site(rep.get("url")) != d.get("site"))


def _holds(saved: list[dict], proposed: list) -> bool:
    def held(x: dict, s: dict) -> bool:
        if x.get("type") != s.get("type"):
            return False
        if s.get("entry") and str(x.get("entry") or "") != str(s["entry"]):
            return False
        if s.get("type") == "sso" and str(x.get("provider") or "") != str(s.get("provider") or ""):
            return False
        if s.get("type") in ("email_code", "email_link") and s.get("from") and \
                str(x.get("from") or "").strip().lower() != str(s["from"]).strip().lower():
            return False
        return True
    return all(any(held(x, s) for x in saved if isinstance(x, dict)) for s in proposed if isinstance(s, dict))


def draft_open_for_task(task_id: Any) -> bool:
    """Whether checklist item `task_id` carries a robot's proposal still open (vault.fulfil leaves it open: the member saved the name, but not these steps)."""
    try:
        return bool(db.q1("SELECT 1 FROM signin_drafts WHERE task_id=? AND status='open' LIMIT 1", (int(task_id),)))
    except (TypeError, ValueError):
        return False


def draft_item(bid: str, d: dict, name: str, *, run_id: str | None = None, title: str = "", why: str = "",
               created_by: str = "agent") -> tuple[int, bool, str]:
    upd = bool(d.get("replaces"))
    title = title or draft_title(d["site"], upd)
    text = vault.request_body(name, "signin", why=why or draft_body(d), replace=upd)
    now = time.time()
    same = db.q1("SELECT id FROM tasks WHERE id=? AND status='open'", (d["task_id"],)) if d.get("task_id") else None
    same = same or db.q1("SELECT id FROM tasks WHERE business_id=? AND status='open' AND list='checklist' AND "
                         "vault_name=? AND id NOT IN (SELECT task_id FROM signin_drafts WHERE status='open' AND "
                         "task_id IS NOT NULL AND id!=?) ORDER BY id DESC LIMIT 1", (bid, name, d["id"]))
    if same:
        tid = same["id"]
        db.x("UPDATE tasks SET title=?, body=?, category='registration', updated_at=? WHERE id=?",
             (title, text, now, tid))
    else:
        tid = db.insert("tasks", {"business_id": bid, "list": "checklist", "title": title, "body": text,
                                  "links": "[]", "owner": "user", "category": "registration", "status": "open",
                                  "created_by": created_by, "run_id": run_id, "vault_name": name,
                                  "created_at": now, "updated_at": now})
    link = vault.link(name, "signin", bid, tid, replace=upd, url=_page(d.get("url") or "")) + f"&draft={int(d['id'])}"
    db.x("UPDATE tasks SET links=?, vault_name=?, updated_at=? WHERE id=?",
         (db.jdump([{"title": vault.ACTION_LABEL, "url": link}]), name, now, tid))
    set_draft_task(d["id"], tid)
    return tid, bool(same), title



def prefer_login(m: dict, login_name: str, bid: str, rows: list[dict], steps: Iterable[dict] = ()) -> dict:
    want = {str(s["entry"]) for s in steps if isinstance(s, dict) and s.get("entry")}
    if login_name:
        want.add(login_name)
        try:
            want.add(vault.resolve(login_name, bid, rows)["name"])
        except Exception:
            pass
        saved = next((vault.spec_of(r).get("steps") for r in rows if r["name"] == login_name and r.get("kind") == "signin"), None)
        want |= {str(s["entry"]) for s in saved or [] if isinstance(s, dict) and s.get("entry")}
    if not want:
        return m

    def first(names: list[str]) -> list[str]:
        return [x for x in names if x in want] + [x for x in names if x not in want]
    return {**m, "credentials": first(list(m.get("credentials") or [])),
            "sso": {p: first(list(v)) for p, v in (m.get("sso") or {}).items()}}


def _recording_name(bid: str, site: str, rows: list[dict], login_name: str = "") -> tuple[str, str]:
    from . import browser_logins
    b = db.business(bid) or {}
    usable = _usable_names(bid)
    if login_name:
        ex = next((r for r in rows if r["name"] == login_name), None)
        if ex and ex.get("kind") == "signin" and login_name in usable and not _bot_only(ex) and \
                recipe_site(ex.get("url")) == site:
            return login_name, login_name
    name = f"{browser_logins.label_of(site) or site}-signin"
    if not NAME_RE.match(name):
        name = f"{re.sub(r'[^a-z0-9]+', '-', site.lower()).strip('-') or 'site'}-signin"
    for known in (name, f"{name.removesuffix('-signin')}_signin"):
        ex = next((r for r in rows if r["name"] == known), None)
        if ex and ex.get("kind") == "signin" and known in usable and not _bot_only(ex) and \
                recipe_site(ex.get("url")) == site:
            return known, known
    others = {r["name"] for r in db.q("SELECT name FROM signin_drafts WHERE status='open' AND name!='' AND "
                                      "(business_id!=? OR site!=?)", (bid, site))}
    taken = {r["name"] for r in rows}
    if name in taken or name in others:
        base, n = f"{name}-{vault._slug(b.get('name') or bid)}", 2
        name = base
        while name in taken or name in others:
            name, n = f"{base}-{n}", n + 1
    return name, ""


def _step_core(s: dict) -> tuple:
    """What a sign-in step is, without the selectors and checks that only help to follow it."""
    return tuple(str(s.get(k) or "").lower() for k in ("type", "provider", "entry", "site"))


def recording_draft(bid: str, site: str, steps: list[dict], url: str, rows: list[dict] | None = None,
                    login_name: str = "", typed: bool = True) -> dict | None:
    """A recording's inferred steps as a draft (source 'recording': signin.propose_draft — added to the site's open proposal if there is one) and ONE checklist item (draft_item)."""
    rows = _rows() if rows is None else rows
    host = browser.host_of(url) or site
    mine = open_draft(bid, site)
    m = probe_matches(bid, site, host, rows)
    if login_name or not mine:
        m = prefer_login(m, login_name or _recording_name(bid, site, rows)[1], bid, rows)
    else:
        m = prefer_login(prefer_login(m, mine["replaces"] or "", bid, rows), "", bid, rows, mine["steps"])
    rsteps = signin_record.recipe_steps(steps, credentials=m["credentials"], sso=m["sso"],
                                        taken={r["name"] for r in rows})
    if not rsteps:
        return None
    if mine and not update_gone(mine, rows):
        name, replaces = str(mine.get("name") or mine.get("replaces") or ""), ""
    else:
        name, replaces = _recording_name(bid, site, rows, login_name)
        if mine:
            db.update("signin_drafts", "id", mine["id"], {"replaces": "", "name": name, "updated_at": db.now()})
    base: list[dict] = []
    if replaces and not (mine and mine.get("replaces")):
        rep_row = next((r for r in rows if r["name"] == replaces and r.get("kind") == "signin"), None)
        base = [dict(x) for x in (vault.spec_of(rep_row).get("steps") or []) if isinstance(x, dict)] if rep_row else []
    if mine:
        base = _merge(base, mine["steps"]) if base else list(mine["steps"])
    whole_steps = merge_update(base, rsteps, fill=True) if base else rsteps
    if base and not mine and not typed and [_step_core(x) for x in whole_steps] == [_step_core(x) for x in base]:
        return None
    got = propose_draft(bid, site, whole_steps, name=name, url=url, source="recording", replaces=replaces, whole=True,
                        lead=login_name, lead_guess=False)
    d = got["draft"]
    name = d.get("name") or d.get("replaces") or name
    if d.get("source") == "recording":
        tid, _same, _title = draft_item(bid, d, name, title=words("draft_rec_title", site=site),
                                        why=draft_body(d, "draft_rec_body"), created_by="supervisor")
    else:
        tid, _same, _title = draft_item(bid, d, name, created_by="supervisor")
    try:
        from . import events
        events.state(bid, "checklist")
        events.state(bid, "tasks")
    except Exception:
        pass
    return {"draft": d["id"], "task": tid, "name": name}


def _mailboxes(bid: str, rows: list[dict]) -> list[dict]:
    usable = _usable_names(bid)
    out = []
    for r in rows:
        if r.get("kind") == "mailbox" and r["name"] in usable and not _bot_only(r) and not r["name"].startswith("__"):
            sp = vault.spec_of(r)
            out.append({"name": r["name"], "host": str(sp.get("host") or ""), "source": str(sp.get("source") or "")})
    return out


def _recording_url(origin: str, host: str, path: str) -> str:
    o = origin.rstrip("/")
    if not host:
        return o + path
    try:
        p = urllib.parse.urlsplit(o)
        port = f":{p.port}" if p.port else ""
    except ValueError:
        return f"https://{host}{path}"
    scheme = (p.scheme or "https").lower()
    if (p.hostname or "").lower() == host:
        return f"{scheme}://{p.netloc.rsplit('@', 1)[-1].lower()}{path}"
    return f"{scheme}://{host}{port}{path}"


def recording_write(bid: str, rec: dict, stop: str = "release") -> dict | None:
    evs = [e for e in (rec.get("events") or []) if isinstance(e, dict)]
    if not bid or not evs or not signin_record.is_signin(evs) or not db.business(bid):
        return None
    site = str(rec.get("site") or "")
    if not site:
        site = next((browser.site(e["host"]) for e in evs if e.get("kind") == "field" and e.get("host")
                     and not signin_record.sso_provider(e["host"]) and not signin_record.webmail_preset(e["host"])),
                    "")
    if not site:
        return None
    rows = _rows()
    inf = signin_record.infer(evs, site, mailboxes=_mailboxes(bid, rows))
    now = db.now()
    rid = db.insert("signin_recordings", {
        "business_id": bid, "site": site, "started_at": float(rec.get("started") or now), "ended_at": now,
        "task_id": rec.get("task_id"), "login_name": str(rec.get("login_name") or ""),
        "events": json.dumps(evs), "steps": json.dumps(inf["steps"]), "status": "open", "stop": stop,
        "unsupported": 1 if inf["unsupported"] else 0, "created_at": now, "updated_at": now})
    out = {"id": rid, "site": site, "draft": None, "task": None}
    origin = str(rec.get("origin") or "") or f"https://{site}"
    url = _recording_url(origin, *signin_record.first_login_path(evs, site))
    try:
        got = recording_draft(bid, site, inf["steps"], url, rows, str(rec.get("login_name") or ""),
                              typed=any(e.get("kind") == "field" for e in evs))
    except ValueError as e:
        print(f"[signin] recording #{rid}: no draft ({vault.redact(str(e))[:200]})", flush=True)
        got = None
    if got:
        db.update("signin_recordings", "id", rid, {"draft_id": got["draft"], "updated_at": db.now()})
        out.update(draft=got["draft"], task=got["task"])
    elif not inf["unsupported"]:
        db.update("signin_recordings", "id", rid, {"status": "dismissed", "updated_at": db.now()})
        out["status"] = "dismissed"
    return out


def recording_open(bid: str, task_id: int | None = None) -> dict | None:
    if task_id is not None:
        r = db.q1("SELECT id, site, steps, draft_id, task_id, login_name, unsupported, created_at FROM "
                  "signin_recordings WHERE business_id=? AND task_id=? AND status='open' AND "
                  "(draft_id IS NOT NULL OR unsupported=1) ORDER BY id DESC LIMIT 1", (bid, int(task_id)))
        return {**r, "steps": db.jload(r.get("steps"), []) or []} if r else None
    r = db.q1("SELECT id, site, steps, draft_id, task_id, login_name, unsupported, created_at FROM signin_recordings "
              "WHERE business_id=? AND status='open' AND (draft_id IS NOT NULL OR unsupported=1) "
              "ORDER BY id DESC LIMIT 1", (bid,))
    if not r:
        return None
    return {**r, "steps": db.jload(r.get("steps"), []) or []}


def _review_recordings(bid: str, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    for r in db.q("SELECT r.id, d.status AS ds FROM signin_recordings r JOIN signin_drafts d ON d.id=r.draft_id "
                  "WHERE r.business_id=? AND r.status='open' AND d.status IN ('saved','dismissed')", (bid,)):
        if apply:
            db.x("UPDATE signin_recordings SET status=?, updated_at=? WHERE id=? AND status='open'",
                 (r["ds"], now, r["id"]))
        out.append({"check": "signin_recording_closed", "problem": WORDS["review_recording_closed"],
                    "evidence": f"recording #{r['id']}: its proposal is {r['ds']}",
                    "fix": words("review_recording_closed_fix", status=r["ds"]),
                    "applied": apply})
    old = db.q("SELECT id FROM signin_recordings WHERE business_id=? AND (created_at<? OR "
               "(status IN ('saved','dismissed') AND updated_at<?))",
               (bid, now - RECORDING_KEEP_S, now - RECORDING_DONE_S))
    if old:
        if apply:
            db.x("DELETE FROM signin_recordings WHERE business_id=? AND id IN (%s)" % ",".join("?" * len(old)),
                 (bid, *[r["id"] for r in old]))
        out.append({"check": "signin_recordings_expired", "problem": WORDS["review_recordings"],
                    "evidence": f"{len(old)} recording(s): #" + ", #".join(str(r["id"]) for r in old[:10]),
                    "fix": WORDS["review_recordings_fix"], "applied": apply})
    return out



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    bid = b["id"]
    rows_ = None
    for d in db.q("SELECT id, business_id, site, name, replaces, task_id, status FROM signin_drafts WHERE "
                  "business_id=? AND status IN ('open','saved')", (bid,)):
        if d["status"] == "open":
            if d["replaces"]:
                rows_ = _rows() if rows_ is None else rows_
                if update_gone(d, rows_):
                    if apply:
                        db.update("signin_drafts", "id", d["id"], {"status": "dismissed", "updated_at": now})
                        if d["task_id"] is not None:
                            db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? "
                                 "WHERE id=? AND status='open' AND list='checklist'",
                                 (words("review_update_gone_answer", name=d["replaces"]), now, d["task_id"]))
                            from . import events
                            events.state(bid, "checklist")
                    out.append({"check": "signin_update_gone", "problem": WORDS["review_update_gone"],
                                "evidence": f"draft #{d['id']} for {d['site']} updates “{d['replaces']}”"
                                            + (f"; checklist item #{d['task_id']}" if d["task_id"] is not None else ""),
                                "fix": WORDS["review_update_gone_fix"], "applied": apply})
                    continue
            if d["task_id"] is None:
                continue
            t = db.q1("SELECT status FROM tasks WHERE id=?", (d["task_id"],))
            if t and t["status"] == "open":
                continue
            if apply:
                db.update("signin_drafts", "id", d["id"], {"status": "dismissed", "updated_at": now})
            out.append({"check": "signin_draft_closed", "problem": WORDS["review_draft_task"],
                        "evidence": f"draft #{d['id']} for {d['site']}: checklist item #{d['task_id']} is "
                                    + (t["status"] if t else "deleted"),
                        "fix": WORDS["review_draft_fix"], "applied": apply})
        else:
            name = d["name"] or d["replaces"]
            if name and db.q1("SELECT 1 FROM vault WHERE name=? AND kind='signin'", (name,)):
                continue
            if apply:
                db.update("signin_drafts", "id", d["id"], {"status": "dismissed", "updated_at": now})
            out.append({"check": "signin_draft_gone", "problem": WORDS["review_draft_gone"],
                        "evidence": f"draft #{d['id']} for {d['site']}: no sign-in steps “{name}”",
                        "fix": WORDS["review_draft_fix"], "applied": apply})
    out += _review_recordings(bid, now, apply)
    rows = _rows()
    for r in _usable(bid, rows):
        for s in steps_for(r, bid, rows)["steps"]:
            if s["state"] in OK_STATES:
                continue
            out.append({"check": "signin_step_unusable",
                        "problem": words("review_step", name=r["name"], n=s["n"], why=s["state"]),
                        "evidence": f"step {s['n']} ({s['type']}) “{s['entry'] or step_name(s)}”: "
                                    + state_words(s, b.get("name") or bid)[:200],
                        "fix": WORDS["review_step_fix"],
                        "applied": False, "key": f"{r['name']}|{s['n']}|{s['state']}"})
    return out



PROBE_WAY_MAX = 380
LOGIN_COMMANDS = ("login_probe", "login_show", "login_propose", "login_verify", "login_run")
DISPLAY_KEYS = ("n", "state", "uses", "do", "state_words")
NAME_RE = re.compile(r"^(?!__)[A-Za-z0-9][\w .:\-]{0,79}$")
_FOUND_KEYS = ("password", "identifier", "code", "sso", "email_code", "email_link", "passkey", "wallet", "wallet_qr",
               "captcha", "sms")


def _bad(msg: Any):
    from .agent_api import Bad
    return Bad(msg)


def _ctx_bid(ctx: dict) -> str:
    bid = ctx.get("business_id")
    if not bid:
        raise _bad(WORDS["login_no_business"])
    return bid


def _q(v: Any) -> str:
    return shlex.quote(str(v))


def _usable_names(bid: str) -> set[str]:
    return {e["name"] for e in vault.list_entries(business_id=bid)}


def _sel_ok(v: Any) -> bool:
    return isinstance(v, str) and 0 < len(v) <= SELECTOR_MAX and not _secretish(v)


def _origin(url: str) -> str:
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    return f"{u.scheme.lower()}://{u.netloc}/" if u.scheme.lower() in ("http", "https") and u.netloc else ""


def _page(url: str) -> str:
    """A page's address as the robot may keep it: its origin and its path's plain words (filter_path) — never a query, a fragment or a token-like segment."""
    o = _origin(url)
    if not o:
        return ""
    return o.rstrip("/") + filter_path(urllib.parse.urlsplit(url).path)


def do_line(s: dict, raw: dict, recipe: str, *, pw: bool = True, nxt: str = "") -> str:
    """A step's command line for `hcb login show` (a step that is not ok/session: none — the robot stops there)."""
    if s.get("state") not in OK_STATES:
        return ""
    f = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    sel = lambda k: _q(f[k]) if f.get(k) else "SEL"
    e = _q(s.get("entry") or "")
    W = WORDS
    typ = s.get("type")
    if typ == "credentials":
        parts = [*([W["do_submit"].format(sel=sel("start"))] if f.get("start") else []),
                 W["do_credentials_user"].format(sel=sel("identifier"), entry=e)]
        if pw and f.get("password") and f.get("identifier"):
            parts.append(W["do_credentials_pw_next"].format(sel=sel("password"), entry=e))
        elif pw and (f.get("password") or not f):
            parts.append(W["do_credentials_pw"].format(sel=sel("password"), entry=e))
        elif pw and nxt in CODE_STEP_TYPES:
            parts.append(W["do_submit"].format(sel=_q(f["submit"])) if f.get("submit") else W["do_submit_any"])
            parts.append(W["do_credentials_pw_if"].format(entry=e))
            return W["do_then"].join(parts)
        elif pw:
            parts.append(W["do_credentials_pw_any"].format(entry=e))
        parts.append(W["do_submit"].format(sel=_q(f["submit"])) if f.get("submit") else W["do_submit_any"])
        return W["do_then"].join(parts)
    if typ == "sso":
        p = PROVIDER_NAMES.get(s.get("provider") or "", s.get("provider") or "")
        rest = W["do_sso_entry"].format(host=s.get("site") or "", entry=e) if s.get("entry") else \
            W["do_sso_session"].format(provider=p)
        return W["do_then"].join([W["do_sso_start"].format(sel=sel("start"), provider=p), rest])
    if typ == "email_code":
        return W["do_email_code"].format(sel=sel("code"), entry=e, recipe=_q(recipe), n=s.get("n"))
    if typ == "sms_code":
        from . import phonebox
        if phonebox.state(s.get("uses") or s.get("entry") or "")["how"] == "manual":
            return W["do_member"].format(why=_q(W["member_sms"]), recipe=_q(recipe))
        return W["do_sms_code"].format(sel=sel("code"), entry=e, recipe=_q(recipe), n=s.get("n"))
    if typ == "email_link":
        return W["do_email_link"].format(entry=e, recipe=_q(recipe), n=s.get("n"))
    if typ == "totp":
        return W["do_totp"].format(sel=sel("code"), entry=e)
    if typ == "member_step":
        return W["do_member"].format(why=_q(s.get("why") or ""), recipe=_q(recipe))
    return ""


def recipe_view(row: dict, bid: str, rows: list[dict] | None = None) -> dict:
    """One recipe as `hcb login show` gives it: each step's state for this business and its command line (`do`)."""
    rows = _rows() if rows is None else rows
    got = steps_for(row, bid, rows)
    raws = list(vault.spec_of(row).get("steps") or [])
    biz = (db.business(bid) or {}).get("name") or bid
    by = {r["name"]: r for r in rows}
    steps = []
    for s in got["steps"]:
        raw = raws[s["n"] - 1] if 0 < s["n"] <= len(raws) and isinstance(raws[s["n"] - 1], dict) else {}
        login = by.get(s.get("uses") or s.get("entry") or "") or {}
        nraw = raws[s["n"]] if s["n"] < len(raws) and isinstance(raws[s["n"]], dict) else {}
        one = {**s, "do": do_line(s, raw, row["name"], pw=bool(login.get("secret")) if login else True,
                                  nxt=str(nraw.get("type") or ""))}
        if isinstance(raw.get("fields"), dict) and raw["fields"]:
            one["fields"] = dict(raw["fields"])
        if s["state"] not in OK_STATES:
            one["state_words"] = state_words(s, biz)
        steps.append(one)
    return {"name": row["name"], "url": row.get("url") or "", "site": recipe_site(row.get("url")),
            "ready": got["ready"], "steps": steps}


def _page_url(ctx: dict, bid: str) -> str:
    """The business's open page (the worker's read-only page_url: never a browser launched) — '' with none, and while a registration has the browser."""
    from . import registration_run
    if not browser.backend_of(bid) or registration_run.browser_lock(bid, ctx.get("run_id")):
        return ""
    try:
        got = browser.call("page_url", business_id=bid, run_id=ctx.get("run_id"), actor="robot",
                           _robot_cmd="login_show", timeout=30)
    except Exception:
        return ""
    u = str((got or {}).get("url") or "")
    return u if re.match(r"^https?://", u, re.I) else ""


def _cmd_show(ctx: dict, body: dict) -> dict:
    """`hcb login show [SITE|NAME]`: the recipes this business may use for SITE (default: the open page's site; with no page, all of them) — or the recipe NAME — each step with its state and its `do`."""
    bid = _ctx_bid(ctx)
    arg = str(body.get("site") or "").strip()
    rows = _rows()
    usable = _usable_names(bid)
    site = ""
    recipes: list[dict] = []
    if arg:
        r = vault.resolve(arg, bid, rows)
        row = r.get("row")
        if r.get("via") != "ambiguous" and row and row.get("kind") == "signin" and row["name"] in usable \
                and not _bot_only(row):
            recipes = [recipe_view(row, bid, rows)]
            site = recipes[0]["site"]
        else:
            site = browser.site(browser.host_of(arg) or arg.lower())
    else:
        u = _page_url(ctx, bid)
        site = browser.site(browser.host_of(u)) if u else ""
    if not recipes:
        recipes = [recipe_view(r, bid, rows) for r in sorted(_usable(bid, rows), key=lambda x: x["name"])
                   if not site or _on_site(r, site, recipe_site(r.get("url")))]
    out: dict = {"site": site, "recipes": recipes}
    if not recipes:
        out["note"] = words("show_none", site=site) if site else WORDS["show_none_all"]
    elif not all(r["ready"] for r in recipes):
        out["note"] = WORDS["show_not_ready"]
    return out


def _open(ctx: dict, url: str) -> None:
    """A page opened the normal way (`hcb browser open`: every guard of agent_api.browser_cmd applies)."""
    from .agent_api import HANDLERS
    HANDLERS["browser"](ctx, {"cmd": "open", "args": {"url": url}})


def _worker_probe(ctx: dict, bid: str) -> dict:
    from . import agent_api, autopay, cloud_browser, registration_run
    ok, why = browser.robot_may("signin_probe", bid)
    if not ok:
        raise agent_api.Locked(why, browser.control(bid))
    lock = autopay.browser_lock(bid, ctx.get("run_id")) or registration_run.browser_lock(bid, ctx.get("run_id"))
    if lock:
        raise agent_api.Locked(lock, browser.control(bid))
    agent_api._browser_read(ctx, bid, "signin_probe")
    agent_api._browser_lease(ctx, bid, "signin_probe", None, False)
    cls = cloud_browser.lease_class(bid, "robot", pay=False, script=bool(ctx.get("script")))
    try:
        res = browser.call("signin_probe", business_id=bid, run_id=ctx.get("run_id"), actor="robot",
                           _robot_cmd="signin_probe", _lease_class=cls, timeout=60)
    except browser.HumanInControl as e:
        raise agent_api.Locked(agent_api._browser_words(e), browser.control(bid)) from None
    except browser.Temporary as e:
        raise agent_api._worker_wait(e, bid) from None
    except agent_api.HTTPException:
        raise
    except Exception as e:
        raise _bad(words("probe_failed", why=agent_api._browser_words(str(e) or type(e).__name__))) from None
    return res if isinstance(res, dict) else {}


def probe_matches(bid: str, site: str, host: str, rows: list[dict]) -> dict:
    usable = _usable_names(bid)
    mine = [r for r in rows if r["name"] in usable and not r["name"].startswith("__") and not _bot_only(r)]

    def on_site(r: dict) -> bool:
        return browser.same_site(browser.host_of(r.get("url")), site)

    creds = sorted((r for r in mine if r.get("kind") == "login" and on_site(r)),
                   key=lambda r: (browser.host_of(r.get("url")) != host, r["name"]))
    sso = {p: [r["name"] for r in mine if r.get("kind") == "login" and sso_host_ok(p, r.get("url"))]
           for p in PROVIDERS}
    phones = [r["name"] for r in mine if r.get("kind") == "phone"]
    return {"credentials": [r["name"] for r in creds], "sso": {p: v for p, v in sso.items() if v},
            "mailbox": [r["name"] for r in mine if r.get("kind") == "mailbox"],
            "totp": [r["name"] for r in mine if r.get("kind") == "totp" and on_site(r)],
            **({"phone": phones} if phones else {})}


SIGNIN_PAGE_TTL_S = 3600
_signin_pages: dict[tuple[str, str], dict] = {}
_signin_pages_lock = threading.Lock()


def note_signin_page(bid: str, site: str, page: str, fields: dict) -> None:
    if not (bid and site and page):
        return
    f = {k: v for k, v in (fields or {}).items() if k in ("identifier", "password", "submit") and _sel_ok(v)}
    now = time.time()
    with _signin_pages_lock:
        old = _signin_pages.get((bid, site))
        if old and now - old["at"] <= SIGNIN_PAGE_TTL_S and old["fields"].get("identifier") and \
                not old["fields"].get("password") and f.get("password") and not f.get("identifier"):
            page, f = old["url"], {**old["fields"], **f}
        _signin_pages[(bid, site)] = {"url": page, "fields": f, "at": now}


def signin_page(bid: str, site: str) -> dict | None:
    """The sign-in page a probe found lately for (business, site): {url, fields} — None for none."""
    with _signin_pages_lock:
        got = _signin_pages.get((bid or "", site or ""))
    if got and time.time() - got["at"] <= SIGNIN_PAGE_TTL_S:
        return {"url": got["url"], "fields": dict(got["fields"])}
    return None


def forget_signin_pages(bid: str | None = None) -> None:
    """Tests: no sign-in page remembered (one business's, or every one)."""
    with _signin_pages_lock:
        for k in [k for k in _signin_pages if bid is None or k[0] == bid]:
            _signin_pages.pop(k, None)


def lead_login(bid: str, site: str, creds: list[str], prefer: str = "", rows: list[dict] | None = None, *,
               guess: bool = True, only: bool = True) -> str:
    from . import browser_logins
    typed = browser_logins.typed_login(bid, site)
    if typed and typed in creds:
        return typed
    if prefer:
        want = {prefer}
        try:
            want.add(vault.resolve(prefer, bid, _rows() if rows is None else rows)["name"])
        except Exception:
            pass
        got = next((c for c in creds if c in want), "")
        if got:
            return got
    if not only:
        return ""
    if len(creds) == 1 or (guess and creds):
        return creds[0]
    return ""


def lead_steps(bid: str, site: str, steps: list, m: dict | None = None, rows: list[dict] | None = None, *,
               prefer: str = "", guess: bool = True) -> list:
    lst = [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []
    if not lst or not _code_step(lst[0]) or any(s.get("type") in ("credentials", "sso") for s in lst):
        return steps
    if m is None:
        rows = _rows() if rows is None else rows
        m = probe_matches(bid, site, site, rows)
    creds = list(m.get("credentials") or [])
    entry = lead_login(bid, site, creds, prefer, rows, guess=guess)
    page = signin_page(bid, site) or {}
    lead: dict = {"type": "credentials", "entry": entry}
    if page.get("fields"):
        lead["fields"] = dict(page["fields"])
    return [lead, *steps]


def _suggest(found: dict, sels: dict, sso_sel: dict, m: dict, local: bool, p: dict, bid: str = "") -> dict:
    steps: list[dict] = []
    out: dict = {}
    cred = (m["credentials"] or [""])[0]
    mbox = m["mailbox"][0] if len(m["mailbox"]) == 1 else ""

    def fields(**kw: Any) -> dict:
        f = {k: v for k, v in kw.items() if v}
        return {"fields": f} if f else {}

    code_step = {"type": "email_code", "entry": mbox, **fields(code=sels.get("code"))}
    phones = m.get("phone") or []
    texted = bool(found["sms"] and found["code_field"] and not found["email_code"] and phones)
    if texted:
        code_step = {**code_step, "type": "sms_code", "entry": phones[0] if len(phones) == 1 else ""}
    email_path = found["email_code"] or found["email_link"] or found["code_field"]
    providers = [x for x in found["sso"] if not (x == "google" and local)]
    if found["password"]:
        steps.append({"type": "credentials", "entry": cred,
                      **fields(identifier=sels.get("identifier"), password=sels.get("password"),
                               submit=sels.get("submit"))})
        if found["code_field"]:
            steps.append(code_step)
    elif email_path:
        if found["identifier"] and not found["code_field"]:
            steps.append({"type": "credentials", "entry": cred,
                          **fields(identifier=sels.get("identifier"), submit=sels.get("submit"))})
        if found["code_field"] or found["email_code"]:
            steps.append(code_step)
        else:
            steps.append({"type": "email_link", "entry": mbox})
    else:
        if "google" in found["sso"] and local:
            out["multi_blocked"] = "google_gate"
            out["multi_blocked_words"] = WORDS["google_gate"]
        if providers:
            pv = "google" if "google" in providers else providers[0]
            steps.append({"type": "sso", "provider": pv, "entry": (m["sso"].get(pv) or [""])[0],
                          **fields(start=sso_sel.get(pv))})
        elif found["identifier"]:
            steps.append({"type": "credentials", "entry": cred,
                          **fields(identifier=sels.get("identifier"), submit=sels.get("submit"))})
            out["multi"] = "unknown"
            sub = sels.get("submit")
            out["next"] = words("probe_next_identifier", sel=_q(sels["identifier"]) if sels.get("identifier") else "SEL",
                                entry=_q(cred) if cred else "ENTRY",
                                submit=f"hcb browser click {_q(sub)}" if sub else "hcb browser press Enter")
    pv = next((x for x in providers if m["sso"].get(x)), "")
    if pv and steps and steps[0]["type"] != "sso":
        out["or_with"] = [{"type": "sso", "provider": pv, "entry": m["sso"][pv][0], **fields(start=sso_sel.get(pv))}]
        out["or_with_note"] = words("probe_or_with", provider=PROVIDER_NAMES.get(pv, pv))
    why = [WORDS[k] for k, on in (("member_captcha", found["captcha"]), ("member_sms", found["sms"] and not texted),
                                  ("member_wallet_qr", found["wallet_qr"])) if on]
    if why:
        steps.append({"type": "member_step", "why": WORDS["member_and"].join(why)[:WHY_MAX]})
    if found["passkey"] or found["wallet"]:
        out["unsupported"] = WORDS["unsupported"]
    if "multi" not in out:
        if not steps:
            out["multi"] = "unknown"
        else:
            out["multi"] = len(steps) > 1 or steps[0]["type"] != "credentials"
    if not out.get("next"):
        if found["gate"]:
            out["next"] = gate_words(bid, robot=True)
        elif not steps:
            links = p.get("links") or []
            buttons = [b for b in p.get("buttons") or [] if _sel_ok(b)]
            out["next"] = words("probe_next_links") if links else \
                words("probe_next_button", sel=_q(buttons[0])) if buttons else WORDS["probe_next_none"]
        else:
            out["next"] = WORDS["probe_next_after"]
    out["steps"] = steps
    return out


def probe_view(bid: str, res: dict, followed: bool = False) -> dict:
    p = res.get("probe") if isinstance(res.get("probe"), dict) else {}
    url = str(res.get("url") or "")
    host = browser.host_of(url)
    site = browser.site(host)
    rows = _rows()
    local = _gate_for(bid, {}, url)
    sso = [x for x in (p.get("sso") or []) if x in PROVIDERS]
    found = {"password": bool(p.get("password")), "identifier": bool(p.get("identifier")),
             "identifier_only": bool(p.get("identifier")) and not p.get("password") and not p.get("code"),
             "code_field": ("split" if p.get("split") else True) if p.get("code") else False,
             "sso": sso, "email_code": bool(p.get("email_code")), "email_link": bool(p.get("email_link")),
             "passkey": bool(p.get("passkey")), "wallet": bool(p.get("wallet")), "wallet_qr": bool(p.get("wallet_qr")),
             "captcha": bool(p.get("captcha")), "sms": bool(p.get("sms")), "gate": bool(res.get("gate"))}
    sels = {k: p[k] for k in ("identifier", "password", "code", "submit") if _sel_ok(p.get(k))}
    sso_sel = {k: v for k, v in (p.get("sso_start") or {}).items() if k in sso and _sel_ok(v)}
    m = probe_matches(bid, site, host, rows)
    for pv in sso:
        m["sso"].setdefault(pv, [])
    sug = _suggest(found, sels, sso_sel, m, local, p, bid)
    steps = sug.pop("steps")
    if steps and not found["password"] and not found["identifier"]:
        led = lead_steps(bid, site, steps, m, rows)
        if led is not steps:
            steps = led
            sug["multi"] = True
    if steps:
        got = steps_for({"name": "", "kind": "signin", "url": url, "spec": {"steps": steps}}, bid, rows)["steps"]
        for s, g in zip(steps, got):
            s["state"] = g["state"]
    out = {"site": site, "page": _page(url), "found": found,
           "selectors": {**sels, **({"sso": sso_sel} if sso_sel else {})}, "matches": m, "suggest": steps, **sug}
    if p.get("ways"):
        out["other_ways"] = [str(x)[:PROBE_WAY_MAX] for x in p["ways"]]
        out["other_ways_note"] = WORDS["probe_ways"]
    pv = next((k for k in PROVIDERS if steps and host in (vault.SSO_HOSTS.get(k) or {})), "")
    if pv:
        out["note"] = WORDS["probe_provider"].format(provider=PROVIDER_NAMES.get(pv, pv), key=pv)
    if p.get("frame"):
        out["in_frame"] = True
    if followed:
        out["followed"] = True
    return out


def _cmd_probe(ctx: dict, body: dict) -> dict:
    bid = _ctx_bid(ctx)
    url = str(body.get("url") or "").strip()
    if url:
        _open(ctx, url)
    res = _worker_probe(ctx, bid)
    if not res.get("url"):
        raise _bad(WORDS["probe_no_page"])
    p = res.get("probe") if isinstance(res.get("probe"), dict) else {}
    followed = False
    links = [x for x in (p.get("links") or []) if isinstance(x, str) and re.match(r"^https?://", x, re.I)]
    if not any(p.get(k) for k in _FOUND_KEYS) and not res.get("gate") and len(links) == 1 \
            and len(p.get("links") or []) == 1:
        _open(ctx, links[0])
        followed = True
        res = _worker_probe(ctx, bid)
        if not res.get("url"):
            raise _bad(WORDS["probe_no_page"])
    out = probe_view(bid, res, followed)
    if out["found"]["password"] or out["found"]["identifier"]:
        note_signin_page(bid, out["site"], out["page"], out["selectors"])
    return vault.redact_business(vault.redact_deep(out), bid)


def _cmd_propose(ctx: dict, body: dict) -> dict:
    from . import agent_api, browser_logins, events
    bid = _ctx_bid(ctx)
    if ctx.get("script"):
        raise _bad(WORDS["propose_who"])
    run = db.q1("SELECT kind FROM runs WHERE id=? AND business_id=?", (ctx.get("run_id"), bid)) \
        if ctx.get("run_id") else None
    if not run or run["kind"] != "main":
        raise _bad(WORDS["propose_who"])
    b = agent_api._b(ctx)
    raw_site = str(body.get("site") or "").strip()
    host = _hostname(browser.host_of(raw_site)) if raw_site else ""
    if not host:
        raise _bad(WORDS["propose_bad_site"])
    site = browser.site(host)
    url = _page(raw_site) if re.match(r"^https?://", raw_site, re.I) else ""
    seen = signin_page(bid, site)
    if seen and (not url or urllib.parse.urlsplit(url).path in ("", "/")):
        url = seen["url"]
    steps = body.get("steps")
    if isinstance(steps, dict):
        steps = steps.get("suggest") if isinstance(steps.get("suggest"), list) else steps.get("steps")
    if not isinstance(steps, list) or not steps:
        raise _bad(WORDS["propose_bad_steps"])
    if body.get("whole") and not body.get("update"):
        raise _bad(WORDS["propose_whole"])
    steps = [{k: v for k, v in s.items() if k not in DISPLAY_KEYS} if isinstance(s, dict) else s for s in steps]
    rows = _rows()
    update = str(body.get("update") or "").strip()
    name = str(body.get("name") or "").strip()
    mine = open_draft(bid, site)
    unpinned = None
    if mine and update_gone(mine, rows):
        unpinned = {"id": mine["id"], "replaces": mine["replaces"], "name": mine.get("name") or ""}
        mine = {**mine, "replaces": "", "name": ""}
    if not update and mine and mine.get("replaces"):
        update = mine["replaces"]
    rep = None
    if update:
        r = vault.resolve(update, bid, rows)
        rep = r.get("row")
        if r.get("via") == "ambiguous" or not rep or rep.get("kind") != "signin" or \
                rep["name"] not in _usable_names(bid) or _bot_only(rep):
            raise _bad(words("propose_no_recipe", name=update))
        rsite = recipe_site(rep.get("url"))
        if rsite != site:
            raise _bad(words("propose_update_site", name=rep["name"], rsite=rsite or "?", site=site))
        name = rep["name"]
        url = url or str(rep.get("url") or "")
    else:
        if not name and mine and mine.get("name"):
            name = mine["name"]
        own_open = {r["name"]: r["site"] for r in db.q("SELECT name, site FROM signin_drafts WHERE status='open' AND "
                                                      "business_id=? AND site!=? AND name!=''", (bid, site))}

        def elsewhere(nm: str) -> bool:
            r_ = next((r for r in rows if r["name"] == nm), None)
            return bool(r_) and r_.get("kind") == "signin" and recipe_site(r_.get("url")) != site

        if not name:
            name = f"{browser_logins.label_of(site) or site}-signin"
            if name in own_open or elsewhere(name):
                name = f"{re.sub(r'[^a-z0-9]+', '-', site.lower()).strip('-') or 'site'}-signin"
            usable = _usable_names(bid)
            others = {r["name"] for r in db.q("SELECT name FROM signin_drafts WHERE status='open' AND business_id!=?",
                                              (bid,))} | set(own_open)
            taken = {r["name"] for r in rows}
            ex0 = next((r for r in rows if r["name"] == name), None)
            if (ex0 and ex0.get("kind") == "signin" and (name not in usable or elsewhere(name))) or \
                    (not ex0 and name in others):
                base, n = f"{name}-{vault._slug(b.get('name') or bid)}", 2
                name = base
                while name in taken or name in others:
                    name, n = f"{base}-{n}", n + 1
        if not NAME_RE.match(name):
            raise _bad(WORDS["propose_bad_name"])
        ex = next((r for r in rows if r["name"] == name), None)
        if ex and ex.get("kind") == "signin":
            if name not in _usable_names(bid) or _bot_only(ex):
                raise _bad(words("propose_other", name=name))
            if elsewhere(name):
                raise _bad(words("propose_other_site", name=name, rsite=recipe_site(ex.get("url")) or "?", site=site))
            raise _bad(words("propose_exists", name=name, site=site))
        if ex:
            raise _bad(words("propose_taken", name=name))
        if name in own_open:
            raise _bad(words("propose_name_open", name=name, other=own_open[name]))
    if unpinned:
        db.update("signin_drafts", "id", unpinned["id"], {"replaces": "", "name": "", "updated_at": db.now()})
    whole = bool(rep and body.get("whole"))
    if whole:
        kept = [s for s in vault.spec_of(rep).get("steps") or [] if isinstance(s, dict)]
        steps = [_merge([o for o in kept if (o.get("type"), str(o.get("entry") or "")) == (s.get("type"), str(s.get("entry") or ""))][:1],
                        [s], keep=True)[0] if isinstance(s, dict) else s for s in steps]
    try:
        got = propose_draft(bid, site, steps, name=name, url=url, source="robot", replaces=rep["name"] if rep else "", whole=whole)
    except ValueError as e:
        if unpinned:
            db.update("signin_drafts", "id", unpinned["id"], {"replaces": unpinned["replaces"],
                                                              "name": unpinned["name"]})
        raise _bad(str(e)) from None
    d = got["draft"]
    tid, same, title = draft_item(bid, d, name, run_id=ctx.get("run_id"))
    if not same:
        agent_api._emit(ctx, "tool", f"checklist +{tid}: {title}")
    events.state(bid, "checklist")
    view = draft_view(draft(d["id"]))
    return {"ok": True, "draft": d["id"], "task": tid, "duplicate": bool(same), "appended": got["appended"],
            "name": name, "site": site,
            "steps": [{"entry": "", **{k: s[k] for k in ("n", "type", "entry", "provider", "state") if k in s}}
                      for s in view["steps"]],
            "note": (words("propose_dup_note", tid=tid, site=site) if same else "")
            + words("propose_note", tid=tid, site=site)}


COMMANDS = {"login_show": _cmd_show, "login_probe": _cmd_probe, "login_propose": _cmd_propose}


def register_agent_commands() -> None:
    from .agent_api import handler
    from .execution import _wrap
    from .signin_runner import cmd_run, cmd_verify
    for name, fn in {**COMMANDS, "login_verify": cmd_verify, "login_run": cmd_run}.items():
        handler(name)(_wrap(fn))
