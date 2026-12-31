from __future__ import annotations

import base64
import functools
import hashlib
import json
import re
import time
import urllib.parse
from typing import Any, Callable, Iterable

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from . import browser, connections, db, events, vault
from . import connect_oauth as O
from . import registration_records as R

TASK_REF = "connection:"
SETTING = "connect_allow"
YES_VERSION = 1
REPAIRS_MAX = 3
REPAIRS_DAYS_S = 3 * 86400.0
REPAIR_WAITS_S = (0, 900, 3600)
TRIES_MAX = 2
DOWN_WAITS_S = (120, 600, 3600)
WRITTEN_S = 60
QUERY_MAX, ADDRESS_MAX = 8192, 4000
ONCE = ("code", "state", "iss", "error")
ID_MAX, SECRET_MAX = 400, 4000
CALLBACK = "/connect/callback"

db.register_schema("""
CREATE TABLE IF NOT EXISTS registration_allows (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL,
  site TEXT NOT NULL DEFAULT '',
  business_id TEXT NOT NULL DEFAULT '',
  answer TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  at REAL NOT NULL,
  who TEXT NOT NULL DEFAULT '',
  rights TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS registration_allows_one ON registration_allows(scope, site, business_id);
CREATE TABLE IF NOT EXISTS registration_wants (
  task_id INTEGER PRIMARY KEY,
  site TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  need TEXT NOT NULL DEFAULT '',
  rights TEXT NOT NULL DEFAULT '[]'
);
""")

WORDS: dict[str, Any] = {
    "l_starting": "The agent starts in a moment",
    "l_looking": "The agent is getting the access at {site}",
    "l_waits_site": "{site} looks at the new app first. The agent looks again every day, for {days} more days",
    "l_review_one": "{site} looks at the new app first. The agent looks again today",
    "l_finishing": "{site} works. The app saves the access",
    "l_done": "The app has access to {site} and keeps it up by itself. Programs read it as “{name}”",
    "l_done_key": "The key for {site} is saved as “{name}”",
    "l_done_again": "The access to {site} works again",
    "l_failed": "The agent could not get the access at {site}",
    "l_stopped": "The agent stopped",
    "l_yours_form": "Two steps at {site} are yours. First: the app's id and secret",
    "l_yours_allow": "One step left: press “Allow at {name}”",
    "l_yours_address": "Open Business Builder once at its own address, then the agent goes on",
    "l_proving": "The app tries the access now",
    "l_down": "{site} does not answer. The app tries again by itself",
    "l_off": "The app does not get access to websites here now",
    "guest": "The owner is getting access at {site}",
    "guest_over": "Access at {site}",
    "joined": "The agent is getting the access at {site} already (#{task}). This task is served by the same one",
    "needs": "For: {need}",
    "review_note": "The agent looks again every day and goes on by itself",
    "joined_steps": "Your steps for #{task} serve this task too",
    "steps_1_link": "Open the page",
    "steps_allow": "{name} asks whether the app may do this. Press Allow there. {name} then brings you back to Business "
                   "Builder",
    "steps_paste": "Did you land on a page that does not open? Copy its whole address from the address bar into the field below",
    "v_intro": "Enter this address at {name}",
    "v_label": "Return address",
    "form_intro": "What {name} shows for your app",
    "form_note": "The app may then: {rights}",
    "form_ok": "Save",
    "f_id": "The app's id",
    "f_secret": "The app's secret",
    "f_back_name": "{name}'s name for the return address",
    "f_missing": "Enter this",
    "f_spaces": "There is a space or a line break in it. Copy it again",
    "f_long": "This is longer than {n} characters",
    "address_intro": "Only if you were not brought back",
    "address_label": "The address of the page you landed on",
    "address_ok": "Use this address",
    "e_address": "This is not the address {name} sent you to. It begins with {back}",
    "e_address_old": "This address is not valid any more. Press “Allow at {name}” again and use the new one",
    "s_form": "Saved. Now press “Allow at {name}”",
    "s_form_done": "Saved. The app tries it now",
    "s_keys": "Enter the id and the secret again",
    "a_stop": ("Stop the agent", "The agent stops at once and does not start again by itself. The task stays open"),
    "a_stop_steps": ("Not now", "The task stays open. Nothing starts again by itself"),
    "a_mine": ("Enter a key myself", "The agent stops. Enter your key then, and the task closes by itself"),
    "a_mine_steps": ("Enter a key myself", "Your steps end here. Enter your key then, and the task closes by itself"),
    "a_mine_again": ("Enter a key myself", "The app does not keep this access up any more. Enter your own key then"),
    "a_again": ("Try again", "The agent goes on from what it did at the site so far"),
    "a_allow": ("Allow at {name}", "Opens {name}'s own page. It asks you whether the app may do this"),
    "a_keys": ("Change the id and secret", "Enter the app's id and secret again"),
    "a_connect": ("Let the agent get it", "The agent signs in at {site} and gets the key. The app keeps it up from then on"),
    "a_connect_steps": ("Do the steps myself", "You do two steps at {name}. The app keeps the access up from then on"),
    "a_connect_again": ("Let the agent get it again", "The agent signs in at {site} and gets a new access"),
    "a_connect_steps_again": ("Do the steps myself", "You do the steps at {name} again"),
    "a_login": ("Enter your login for {site}", "The agent signs in with it to get the key"),
    "a_disconnect": ("Disconnect", "Ends the access. Programs that use it get nothing then"),
    "c_stop": "Stop the agent? It does not start again by itself for {site}. The task stays open.",
    "c_mine": "The agent stops, and you enter a key yourself?",
    "c_mine_steps": "Your steps end here, and you enter a key yourself?",
    "c_mine_again": "The app ends the access to {site} that it kept, and you enter a key yourself.",
    "c_disconnect": "The app ends the access to {site}. Programs that use “{name}” get nothing then.",
    "o_title": "Let the agent get the key for {site}?",
    "o_intro": ("It signs in with “{login}”, creates a key there and accepts the site's terms for programs. {rights}It does this again "
                "when the access breaks. It never pays or signs for you."),
    "o_rights": "It presses Allow for: {rights}. ",
    "o_need": "It presses Allow only for what the business needs: {need}. ",
    "o_title_steps": "Set up the access to {site}?",
    "o_stake_forbids": " {name}'s rules forbid robots on its pages without its permission, and it may restrict your account for it.",
    "o_stake_wide": (" Your login for {site} opens more than this one shop: also what else you keep there, and other websites you sign "
                     "in to with it."),
    "o_intro_steps": ("You do two steps at {name}, and no agent signs in there: this task shows them. The app may then: "
                      "{rights}. It keeps the access up by itself and asks you again only when {name} wants a new yes."),
    "o_field": "This counts",
    "o_all": "from now on, for every website",
    "o_site": "only for {site}",
    "o_intro_replace": " The new key takes the place of “{name}”, {where}.",
    "o_replace_at": "which is saved for {site}",
    "o_replace_none": "which names no website",
    "o_hint": "You can switch off “for every website” in Settings.",
    "o_hint_asks": ("{site} holds mail, money or other logins, so this counts only for what is named here: when more is needed, the "
                    "agent asks you again."),
    "o_hint_steps": "This counts for {site} only.",
    "o_cancel": "Not now",
    "o_missing": "Choose one",
    "o_no_login": "The agent gets the key when there is a login for {site}",
    "o_no_login_ask": "Save a login for {site} first, then you can let the agent get the key",
    "o_soon": "The agent gets this key. It starts in a moment",
    "o_soon_again": "The app gets a new access in a moment",
    "o_after": "The agent is getting access at {site} now. After that it gets what this task asks for",
    "o_after_steps": "Your steps at {site} come first. After that this task closes, or shows what is still missing",
    "o_after_steps_in": ("“{business}” is getting access at {site}, and that waits for {what}: the task in “{business}” shows it. After "
                         "that this task closes, or shows what is still missing"),
    "o_after_site": ("“{business}” is getting access at {site}, and {name} looks at the app there first. That can take some days. After "
                     "that the agent gets what this task asks for"),
    "o_after_you": ("“{business}” is getting access at {site}, and that waits for {what}: the task in “{business}” shows it. After that "
                    "the agent gets what this task asks for"),
    "o_after_step": "a step of yours",
    "o_after_wait": ("“{business}” is getting access at {site}, and its agent did not start yet: {why}. After that the agent gets what "
                     "this task asks for"),
    "o_account": "The agent opens an account at {site} now. The key comes after it",
    "s_begin": "The agent starts now. This card shows what it does",
    "s_begin_wait": "Agreed. {why}",
    "s_begin_steps": "This card shows your steps now",
    "s_joined": "The agent is getting the access at {site} already. This task is served by the same one",
    "s_stopped": "The agent stopped. It does not start again by itself",
    "s_mine": "The agent stopped. Enter your key with “{button}”, then the task closes by itself",
    "s_mine_steps": "Your steps are over. Enter your key with “{button}”, then the task closes by itself",
    "s_own_key": "The access is ended. Now enter your key",
    "s_own_key_link": "Enter the key",
    "s_again": "The agent tries again",
    "e_finishing": "The access is there already. The app is saving it",
    "e_changed": "This changed meanwhile. Read it again",
    "e_nothing": "There is nothing here that the agent can get",
    "e_login": "The agent needs a login for {site} first",
    "e_account": "The agent opens an account at {site} now. The key comes after it",
    "e_scope": "Choose one: for every website, or only for {site}",
    "e_state": "Nothing waits for this now. Load the page again",
    "e_op": "This button is not for this task. Load the page again",
    "e_again": "Use the task's own button: after a stop the agent needs your yes again",
    "e_form_changed": "The form changed meanwhile. Read it again",
    "e_no_back": "Open Business Builder once at its own address first. Then {name} knows where to send you back",
    "e_more": "This task asks for more than the agent tried to get. Load the page again",
    "e_open": "The agent is getting access at {site} now. Try again when it is done",
    "e_open_steps": "Your steps at {site} are open already. Try again when they are done",
    "w_over": "This is over",
    "w_mine": "You enter the key yourself",
    "w_put_off": "You put your steps off",
    "w_vault": "You saved the key yourself, so the agent stopped",
    "w_vault_steps": "You saved the key yourself, so your steps are over",
    "w_task_done_steps": "The task was closed, so your steps are over",
    "w_task_away_steps": "The task was put away, so your steps are over",
    "w_task_gone_steps": "The task is gone, so your steps are over",
    "w_off": "The access was ended",
    "w_switched": "The app does not get access to websites here now",
    "w_moved": "Another business that uses the access goes on with it",
    "w_healed": "The access works again: another business that uses it was first",
    "w_unread": "This business may not use the access to {site} any more, so what it got is not added there",
    "w_review": "{site} did not answer about the new app within {days} days",
    "n_done": "The app has access to {site} now. Programs read it as “{name}”",
    "n_untried": "The key for {site} is saved as “{name}”. Nobody could try it yet: the site names no way to test it",
    "n_again": "The access to {site} works again",
    "n_failed": "The agent could not get the access at {site}. {why}",
    "n_broken": "The access to {site} needs you. {why}",
    "q_title": "The agent that gets the access at {site} does not get further",
    "t_title": "Renew the access to {site}",
    "t_agent": ("{site} does not take the access any more that the app keeps as “{name}”{why}. The agent gets a new one. Programs use "
                "the last key while it lasts, then they wait."),
    "t_beside": ("{site} does not take the access any more that the app keeps as “{name}”{why}. “{business}” uses it too, and a new one is "
                 "being got there. It counts here as well. Programs use the last key while it lasts, then they wait."),
    "t_switched": "The app does not keep the access to {site} now. Enter your own key for the programs that need one.",
    "t_new": "The agent gets a new key at {site}. Programs keep the key of now (“{name}”) until the new one is there.",
    "t_new_steps": "The steps for a new key at {site} are yours. Programs keep the key of now (“{name}”) until the new one is there.",
    "t_ends": "The access to {site} (“{name}”) ends on {day}. A new yes at {site} is needed before that.",
    "t_yours": ("{site} does not take the access any more that the app keeps as “{name}”{why}. Programs use the last key while "
                "it lasts, then they wait. {then}"),
    "t_why": " ({why})",
    "t_no": "You stopped the agent there, so nothing happens by itself.",
    "t_no_steps": "You put your steps there off, so nothing happens by itself.",
    "t_ask": "The agent may get a new one when you say so.",
    "t_tries": "The agent tried {n} times and did not get a new one.",
    "t_often": "The agent got a new one {n} times within a few days, and it did not last. Look at your account at {site} first.",
    "t_account": "The agent opens an account at {site} now, and that comes first. Stop that agent if this one is to go on now.",
    "t_login": "The agent needs your login for {site} to get a new one.",
    "t_steps": "The steps at {site} are yours: this task shows them.",
    "t_last": " The last time: {why}",
    "t_done": "The app has access to {site} now, saved as “{name}”.",
    "t_untried": "The key for {site} is saved as “{name}”. Nobody could try it yet.",
    "t_done_again": "The access to {site} works again.",
    "t_off": "(the access was ended)",
    "t_healed": "(the access works)",
    "t_more": "The program also needs this at {site}: {need}",
    "t_other": ("The key for {site} is saved as “{name}”, and this task asks for “{asked}”. That name is taken: choose “{name}” "
                "for it."),
    "tip_agent": "Accounts an agent opens and keys it gets for you — nothing to do for you: a task comes up when it needs you",
    "need_login": "Enter the right login for {site}",
    "need_login_body": "The agent gets the access at {site} and cannot sign in: {why}.\n\nIt goes on by itself once the login is saved.",
    "need_login_gone": "the login is not saved any more",
    "need_login_bad": "the site does not take the saved login",
    "need_login_label": "your login for {site}",
    "need_login_button": "Enter the login",
    "need_form": "the app's id and secret from {name}",
    "need_allow": "your Allow at {name}",
    "need_address": "Business Builder opened at its own address",
    "by_fulfil": "the agent got the access at {site} and saved",
    "by_fulfil_steps": "your steps at {site} brought the access, and the app saved",
    "tell": "The access to {site} is there. Read the key before each use with `hcb vault get {name}`: the app renews it.",
    "tell_untried": ("The key for {site} is saved, and nobody could try it yet. Read it before each use with `hcb vault get {name}`, and "
                     "look first whether the site takes it."),
    "tell_again": "The access to {site} works again. Read the key before each use with `hcb vault get {name}`.",
    "tell_steer": "Read note #{nid}: a key this business asked for is there now. Go on with what waited for it.",
    "tell_title": "A key is there",
    "general_over": "(the key it waited for is there: the robot goes on)",
    "list_ready": "The member agreed already: an agent gets this access. It starts by itself. Nothing here waits for them.",
    "list_works": "The member agreed already: an agent is getting this access now. Nothing here waits for them.",
    "list_member": "The member agreed already, and the agent that gets this access waits for them: their task says what for. Nothing "
                   "else here waits for them.",
    "list_review": "The member agreed already, the agent asked for the access, and now the site decides. Nothing here waits for them.",
    "list_ready_steps": "The member does the steps for this access themselves: this task shows them. You are told when it is there.",
    "list_works_steps": "The member does the steps for this access themselves: this task shows them. You are told when it is there.",
    "list_member_steps": "The member does the steps for this access themselves: this task shows them. You are told when it is there.",
    "list_review_steps": "The member did the steps for this access, and now the site decides. You are told when it is there.",
    "agent_close": "#{task}: this is about an access the app keeps. The app closes the task; only the member can stop it.",
    "agent_same": "The agent is getting the access at {site} for the member now (#{task}): this step is taken care of.",
    "agent_same_steps": "The member does steps at {site} for this access now (#{task}): this step is taken care of.",
    "agent_joined": " The agent is getting this key at {site} now: you are told when it is there. Go on with other work.",
    "agent_joined_steps": " The member does steps at {site} for this key now: you are told when it is there. Go on with other work.",
    "agent_beside": " The agent is getting an access at {site} for the member now. “{name}” is asked for beside it.",
    "agent_beside_steps": " The member does steps for an access at {site} now. “{name}” is asked for beside it.",
    "q_open": "The agent is getting access at {site} now (#{task}). Nothing was filed: go on with other work, you are told when it is "
              "there.",
    "q_open_steps": "The member does steps for access at {site} now (#{task}). Nothing was filed: go on with other work, you are told "
                    "when it is there.",
    "r_now": " The agent gets this key at {site} by itself: you are told when it is there. Go on with other work.",
    "r_reuse": " The app has access to {site} already and answers this in a moment.",
    "r_login": " The agent gets this key once the member saved a login for {site}. The task tells them.",
    "r_login_ask": (" The agent can get this key once the member saved a login for {site} and said yes to it. The task tells them."),
    "r_ask": " The member can let the agent get this key: the task offers it.",
    "r_no": " The member stopped the agent there. The task lets them start it again or enter a key.",
    "r_no_mine": " The member said they enter a key for {site} themself. The task lets them do it.",
    "r_no_steps": " The member put their steps there off. The task lets them start again or enter a key.",
    "r_after_steps": " The member does steps at {site} first. What this request asks for comes after them.",
    "r_after": " The agent is getting an access at {site} now. What this request asks for comes after it.",
    "r_no_site": (" When a website gives this key, name it: `hcb connect request SITE --vault \"{name}\" --why \"…\"`. Then the "
                 "agent can get it."),
    "p_member": "{site} refuses the saved access: the member has to allow the access to {site} again (#{task})",
    "p_none": "{site} refuses the saved access: the member has to allow the access to {site} again",
    "f_over": "This job does not wait for a finish now",
    "f_nothing": "Nothing is saved yet that the app could try. First the key, or the approval",
    "f_lacks": ("Not finished: the program also needs {rights} at {site}, and the approval did not ask for it. Add it to the description "
                "with `hcb connect describe` ({names}), then `hcb connect approve` again."),
    "f_not_given": ("Not finished: {site} gave the access without {rights} ({names}). Open the approval again with `hcb connect "
                    "approve`. When the site does not offer that right, end with `hcb connect fail --why \"…\"`."),
    "f_not_given_steps": "{name} gave the access without this: {rights}. Press “Allow at {name}” again and allow all of it",
    "f_more": ("Not finished: the business asked for more meanwhile. All of it now: {need}. Look whether the access can do that, get "
               "what is missing, then `hcb connect finish` again."),
    "f_overtaken": ("Not finished: the access got more rights while you worked, and the new one must have them too. All of them now: "
                    "{rights}. The description has them already: run `hcb connect approve` again, then test and finish."),
    "f_overtaken_key": ("Not finished: the access got more rights while you worked: {rights}. Look whether this key may do all of that, "
                        "then `hcb connect finish` again."),
    "f_overtaken_steps": ("The access to {site} may do more now than when you began, and the new one must do all of it. Press “Allow at "
                          "{name}” once more"),
    "f_untried": ("Not finished: nobody has tried this key. Add “test” with `hcb connect describe`: an address of the site that only "
                  "reads something small. When the site has none, say so in --evidence and run `hcb connect finish` again."),
    "f_done_untried": "The key is saved, and nobody could try it. End this run with `hcb done --summary \"…\"`.",
    "why_asked": "the member asked for a new one",
    "why_ends": "the site's yes ends soon",
    "f_done": "The access works and is saved. End this run with `hcb done --summary \"…\"`.",
    "f_soon": "The access works. The app saves it in a moment. End this run with `hcb done --summary \"…\"`.",
    "f_off": "The member ended this access meanwhile. End this run with `hcb done`.",
    "f_stopped": "{why}. End this run with `hcb done`.",
    "set_title": "Access to websites",
    "set_label": "Agents may get access to websites for my businesses",
    "set_tip": ("When a robot needs a key from a website, an agent signs in there with the login you saved, creates the key, accepts the "
                "site's terms for programs and presses Allow. The app keeps the access up from then on."),
    "set_note": ("The agent never pays, signs or shows papers for you. Sites that hold mail, money or other logins ask you each time. "
                 "Switched off, each task asks you, except for a website you said yes to before: stop the agent there or disconnect "
                 "the access to end that. What works already goes on."),
    "set_confirm": "Let agents get access to websites",
    "set_confirm_text": ("Agents may, for all your businesses:\n\n- sign in at a website with the login you saved\n- create an app or a "
                         "key there\n- accept the site's terms for programs\n- press Allow for what the business needs\n- do it again when "
                         "the access breaks\n\nThey never pay, sign or show papers for you."),
    "set_ok": "Allow it",
    "set_ok_tip": "Counts from now on, for every website. You can switch it off here",
    "set_on": "Saved: agents may get access to websites now",
    "set_off": "Saved: each task asks you from now on",
    "set_bool": "connect_allow must be true or false",
    "page_title": "Business Builder",
    "page_text": "Thank you. Go back to Business Builder: the task there says whether the access works.",
    "page_link": "Open Business Builder",
}

OWN_WORDS = {"ebay.com": ("Your auth accepted URL", "RuName")}

router = APIRouter()


def words(key: str, **kw: Any) -> str:
    """The words of an access job; what is the same for every registration is registration.WORDS'."""
    from . import registration
    return (WORDS.get(key) or registration.WORDS[key]).format(**kw)


def words_for(reg: dict) -> Any:
    """`words` of this job: where the steps are the member's, no word speaks of an agent (the key with `_steps`, where there is one)."""
    steps = _mine(reg)
    return lambda key, **kw: words(f"{key}_steps" if steps and f"{key}_steps" in WORDS else key, **kw)


def _sha(x: Any) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]



def _name(site: str) -> str:
    return (O.cards().get(site) or {}).get("name") or site


MAIL_TOO = frozenset((
    "posteo.de", "mailbox.org", "mailfence.com", "runbox.com", "startmail.com", "freenet.de", "libero.it", "virgilio.it", "laposte.net",
    "orange.fr", "free.fr", "sfr.fr", "wp.pl", "o2.pl", "onet.pl", "interia.pl", "seznam.cz", "ukr.net", "rambler.ru", "daum.net",
    "sina.com", "139.com", "rediffmail.com", "comcast.net", "verizon.net", "att.net",
    "cox.net", "btinternet.com", "bluewin.ch", "uol.com.br"))
NO_MAIL = frozenset(("youtube.com", "facebook.com", "facebookmail.com", "github.com", "x.com", "twitter.com", "linkedin.com"))
MAIL_NAMES = frozenset(("yahoo", "ymail", "hotmail", "outlook", "live", "msn", "gmx", "zoho", "yandex", "fastmail", "aol", "icloud",
                        "gmail", "googlemail", "proton", "protonmail"))
_COUNTRY = re.compile(r"(?:(?:com?|net|org)\.)?[a-z]{2}|com|net")
MONEY = ("stripe.com", "stripe.network", "paypal.com", "braintreegateway.com", "braintree-api.com", "braintreepayments.com", "adyen.com",
         "checkout.com", "klarna.com", "afterpay.com", "squareup.com", "coinbase.com", "authorize.net", "2checkout.com", "paddle.com",
         "mollie.com", "worldpay.com", "wise.com", "payoneer.com", "venmo.com", "cash.app", "revolut.com", "skrill.com")
CONSOLES = frozenset(d for hosts in vault.SSO_HOSTS.values() for h in hosts for d in O.family(h))


def known_site(site: str) -> str:
    """The site the app has a card for that a marketplace's country site stands for (ebay.de: ebay.com), else the site itself."""
    from . import market_access
    if not site or site in O.cards():
        return site
    main = f"{market_access.venue_of(site)}.com"
    return main if main in O.cards() else site


def of_site(url: str, site: str) -> bool:
    """An address is of this website (its country sites and the company's other ones too), and not of a customer who runs a page there."""
    host = browser.host_of(url)
    return (known_site(browser.site(host)) == site or O.belongs(url, site)) and not O.shared(host, site)


def _rights(site: str) -> dict:
    """The names of the rights at a site the app ships a card for, each in plain words; {} for any other."""
    return (O.cards().get(site) or {}).get("rights") or {}


def _usual(site: str) -> list[str]:
    """The rights an access gets there when nobody names any."""
    return list(((O.cards().get(site) or {}).get("card") or {}).get("scopes") or [])


def _own_steps(site: str) -> bool:
    """The member may do the steps at this site themself: the app knows them, and shows them on the card."""
    return bool((O.cards().get(site) or {}).get("steps"))


def _by_hand(row: dict) -> bool:
    """The member did the steps for this access themself: doing them again is theirs, and no robot starts."""
    return row["steps"] == "member" and _own_steps(row["site"])


def _stake(site: str) -> str:
    """What the member should know before a robot works at this site, in one sentence; '' where the app knows nothing."""
    if (O.cards().get(site) or {}).get("robots_source"):
        return words("o_stake_forbids", name=_name(site))
    return words("o_stake_wide", site=site) if site in CONSOLES else ""


def _holds_mail(site: str) -> bool:
    """A mail company's site, under its country names too."""
    from . import mailbox
    name, _, end = site.partition(".")
    known = mailbox.PUBLIC_MAIL | mailbox.OUTLOOK_DOMAINS | (mailbox.MAIL_PROVIDERS - NO_MAIL) | MAIL_TOO
    return site in known or name in MAIL_NAMES and bool(_COUNTRY.fullmatch(end))


def _holds_money(site: str) -> bool:
    """A site of a payment company (MONEY)."""
    return any(d in MONEY for d in O.family(site))


def _asks(site: str) -> bool:
    """A site that holds mail, money or other logins, or forbids robots: the standing yes does not cover it."""
    return (O.cards().get(site) or {}).get("robots") == "asks" or _holds_money(site) or site in CONSOLES or _holds_mail(site)


def access(reg: dict | None) -> dict:
    """The job's own facts (`facts.access`): what it is for, its login, whose steps they are, the yes it runs under."""
    return ((reg or {}).get("facts") or {}).get("access") or {}


def _keep(rid: int, **kw: Any) -> dict:
    """Some of the job's own facts changed (None takes one away), read and written in one go: the robot's side writes others."""
    with db._write_lock:
        cur = R.get(rid)
        acc = {k: v for k, v in {**access(cur), **kw}.items() if v is not None}
        R.note(rid, "access", acc)
    if cur:
        events.state(cur["business_id"], "tasks")
    return acc


def over_of(reg: dict | None) -> dict | None:
    """The access whose copy the job works on, or that a finished one took the place of."""
    return connections.get(access(reg).get("over"))


def _work_on(row: dict | None, rows: Iterable[dict] | None = None) -> dict | None:
    return next((r for r in (R.open_rows() if rows is None else rows) if row and R.is_access(r) and
                 row["id"] in (access(r).get("over"), access(r).get("conn"))), None)


def _heals(row: dict, rows: Iterable[dict] | None = None) -> dict | None:
    """The open job that an access waits for: its own business's, else another's that is at work on it."""
    from . import registration
    work = [r for r in (R.open_rows() if rows is None else rows) if _work_on(row, [r])]
    return next((r for r in work if r["business_id"] == row["business_id"]), None) or next(
        (r for r in work if _mine(r) or r["state"] not in ("review", "member", "waiting") or registration._live(r)), None)


def agreed_rights(reg: dict) -> list[str]:
    """The rights this job may ask the site for: those the member agreed to, what the test needs, and what the access had already."""
    names = _rights(reg["site"])
    own, had = O.cards().get(reg["site"]) or {}, over_of(reg)
    if not names:
        return list(had["card"].get("scopes") or []) if had and access(reg).get("repair") and not access(reg).get("need") else []
    got = [*(access(reg).get("rights") or _usual(reg["site"])), *(own.get("test_rights") or []),
           *((had or {}).get("card") or {}).get("scopes", [])]
    return [r for r in dict.fromkeys(got) if r in names]


def _mine(reg: dict) -> bool:
    """The steps of this job are the member's."""
    return access(reg).get("steps") == "member"


class Jobs:
    """The jobs and the accesses there are, each table read once: a page of tasks asks about every row of it."""

    @functools.cached_property
    def _open(self) -> dict:
        return {(r["business_id"], r["site"]): r for r in R.open_rows()}

    @functools.cached_property
    def _all(self) -> list[dict]:
        return R.rows("goal='access'")[::-1]

    @functools.cached_property
    def _conns(self) -> list[tuple[dict, dict]]:
        entries = {e["name"]: e for e in db.q("SELECT * FROM vault WHERE kind='connection'")}
        return [(r, entries[r["name"]]) for r in sorted(connections.rows("state IN ('ok','broken')"), key=lambda r: r["state"] != "ok")
                if r["name"] in entries]

    def open_for(self, bid: str, site: str) -> dict | None:
        """The open registration of a business at a site: a sign-up or an access job."""
        return self._open.get((bid, site))

    def beside(self, conn: dict | None, bid: str) -> dict | None:
        """The open job of another business on an access that this one uses too: this one's request has its turn after it."""
        work = _work_on(conn, self._open.values())
        return work if work and work["business_id"] != bid else None

    def heals(self, row: dict) -> dict | None:
        """The open job that a broken access waits for (_heals)."""
        return _heals(row, self._open.values())

    def served(self, tid: int) -> dict | None:
        """The newest job that served a task, over or not."""
        return next((r for r in self._all if tid in r["tasks"] and not access(r).get("moved")), None)

    def failed_last(self, bid: str, site: str) -> bool:
        """The last thing tried for this business at the site did not work: the next try is the member's click, whoever asks."""
        last = next((r for r in self._all if r["business_id"] == bid and r["site"] == site), None)
        return bool(last) and last["state"] == "failed"

    def accesses(self, bid: str, site: str) -> list[dict]:
        """Every access to a site that this business may use, the working ones first (connections.for_site: the first of them)."""
        return [r for r, e in self._conns if r["site"] == site and vault._in_scope(e, bid)]


def _jobs(ctx: Any = None) -> Jobs:
    """Those of the page being made (`ctx`: its registration_consent.Logins), else as they are now."""
    if ctx is None:
        return Jobs()
    ctx.jobs = ctx.jobs or Jobs()
    return ctx.jobs



def _answers(bid: str, site: str) -> tuple[dict | None, dict | None]:
    got = [r for r in db.q("SELECT * FROM registration_allows ORDER BY id")
           if r["answer"] == "no" or r["version"] >= YES_VERSION]
    own = [r for r in got if r["scope"] == "site" and r["site"] == site and r["business_id"] in (bid, "")]
    return (next((r for r in own if r["business_id"] == bid), None) or next(iter(own), None),
            next((r for r in got if r["scope"] == "all" and r["answer"] == "yes"), None))


def allowed(bid: str, site: str, rights: Iterable[str] = ()) -> str:
    """'yes' | 'no' | 'ask': whether the agent may get access at this site for this business now."""
    if not connections.offered():
        return "no"
    own, every = _answers(bid, site)
    if own and own["answer"] == "yes" and _asks(site) and not set(rights or _usual(site)) <= set(_said_for(own)):
        return "ask"
    if own:
        return own["answer"]
    return "yes" if every and not _asks(site) else "ask"


def _said_for(yes: dict) -> list[str]:
    """What a yes for a site named."""
    return db.jload(yes["rights"], None) or _usual(yes["site"])


def allow(answer: str, *, scope: str = "site", site: str = "", bid: str = "", who: str = "the member",
          rights: Iterable[str] = ()) -> None:
    """The member's yes or no, written down."""
    if answer not in ("yes", "no") or scope not in ("all", "site") or scope == "site" and not site:
        raise ValueError("allow: yes or no, for a site or for all")
    site, bid = (site, bid) if scope == "site" else ("", "")
    named = json.dumps(list(dict.fromkeys(rights)), ensure_ascii=False) if scope == "site" and answer == "yes" and rights else ""
    with connections._tx() as conn:
        conn.execute("DELETE FROM registration_allows WHERE scope=? AND site=? AND business_id=?", (scope, site, bid))
        if scope == "site" or answer == "yes":
            _put_answer(conn, (scope, site, bid, answer, YES_VERSION, time.time(), str(who)[:120], named))
    if bid:
        events.state(bid, "tasks")
    if answer == "yes":
        kick(bid)


def _put_answer(conn: Any, row: tuple) -> None:
    conn.execute("INSERT OR REPLACE INTO registration_allows (scope, site, business_id, answer, version, at, who, rights) "
                 "VALUES (?,?,?,?,?,?,?,?)", row)


def write_no(conn: Any, site: str, bids: Iterable[str]) -> None:
    """The member's no for these businesses, in the write that ends their access (connections._end): a stop of the app leaves both or neither."""
    for bid in bids:
        _put_answer(conn, ("site", site, bid, "no", YES_VERSION, time.time(), "the member", ""))


def _say_yes(bid: str, site: str, scope: str, who: str, rights: Iterable[str] = ()) -> None:
    if scope == "all":
        allow("yes", scope="all", who=who)
    if allowed(bid, site, rights) != "yes":
        had = _answers(bid, site)[0]
        before = _said_for(had) if had and had["answer"] == "yes" else []
        allow("yes", scope="site", site=site, bid=bid, who=who, rights=[*before, *(rights or _usual(site))])


def _say_mine(bid: str, site: str) -> None:
    """The member does the steps at this site themself: that is no yes for a robot, and a yes or a no of before is over."""
    with connections._tx() as conn:
        conn.execute("DELETE FROM registration_allows WHERE scope='site' AND site=? AND business_id=?", (site, bid))
    events.state(bid, "tasks")


def _yes(bid: str, site: str) -> dict:
    """The yes a job runs under, for its facts."""
    own, every = _answers(bid, site)
    row, how = (own, "site") if own and own["answer"] == "yes" else (every, "all")
    return {"at": row["at"], "how": how, "who": row["who"]} if row else {}


def agreed(reg: dict) -> bool:
    """The job's robot may still accept the site's terms for programs."""
    return bool(access(reg).get("yes")) and allowed(reg["business_id"], reg["site"]) != "no"


def setting(request: Any = None) -> dict | None:
    """The second entry of the settings' `attestations`, or None when not offered."""
    if not connections.offered():
        return None
    every = _answers("", "")[1]
    return {"key": SETTING, "title": WORDS["set_title"], "label": WORDS["set_label"], "on": bool(every),
            "at": every["at"] if every else None, "since_label": "Switched on" if every else "",
            "tip": WORDS["set_tip"], "note": WORDS["set_note"],
            "confirm": {"title": WORDS["set_confirm"], "text": WORDS["set_confirm_text"], "ok": WORDS["set_ok"],
                        "ok_tip": WORDS["set_ok_tip"]},
            "saved": WORDS["set_on" if every else "set_off"]}


def take_setting(body: dict, request: Any) -> bool | None:
    """The switch, taken out of what the Settings page sent (app.post_settings) and checked: true, false, or None when it is not in it."""
    if not connections.offered() or SETTING not in body:
        return None
    on = body.pop(SETTING)
    if not isinstance(on, bool):
        raise HTTPException(422, WORDS["set_bool"])
    _owner(request)
    return on


def save_setting(on: bool, who: str) -> None:
    allow("yes" if on else "no", scope="all", who=who)
    events.emit("user", WORDS["set_on" if on else "set_off"])



def wanted(tid: int, site: str, *, url: str = "", need: str = "", rights: list[str] | None = None) -> None:
    had = _want(int(tid))
    if had and had["site"] == site:
        url = had["url"] or url
        need = need if not had["need"] else had["need"] if need in had["need"] else f"{had['need']}; {need}"
        rights = list(dict.fromkeys([*had["rights"], *(rights or [])]))
    db.x("INSERT OR REPLACE INTO registration_wants (task_id, site, url, need, rights) VALUES (?,?,?,?,?)",
         (int(tid), site, url, need, json.dumps(list(rights or []), ensure_ascii=False)))
    kick()


def _want(tid: int) -> dict:
    row = next((r for r in db.q("SELECT * FROM registration_wants") if r["task_id"] == tid), None)
    return {**row, "rights": db.jload(row["rights"], []) or []} if row else {}


def asked_already(bid: str, site: str, need: str, rights: Iterable[str]) -> dict | None:
    """The open request of this business that asks this site for the same thing, whatever name its entry gets."""
    from . import registration
    need, rights = registration.plain(need, 600), set(rights)
    for t in db.q("SELECT * FROM tasks WHERE business_id=? AND status='open' AND vault_name!='' ORDER BY id", (bid,)):
        want = _want(t["id"])
        if want and known_site(want["site"]) == site and (
                rights <= set(want["rights"]) if rights else need and need in registration.plain(want["need"], 600).split("; ")):
            return t
    return None


def _logins(ctx: Any = None) -> Any:
    from .registration_consent import Logins
    return ctx if ctx is not None else Logins()


def _login_at(b: dict, site: str, ctx: Any = None) -> dict | None:
    """The login the business has for a site."""
    from . import signin
    logins, fits = _logins(ctx), lambda e: signin.same_account(e["url"], site)
    return next((e for d in dict.fromkeys((site, *(O.family(site) if site in CONSOLES else ())))
                 if (e := logins.at(b, f"https://{d}/", fits))), None)


def _login_url(site: str) -> str:
    """The address a new login for a site is saved with: such a company's own sign-in page, else the site."""
    from . import signin
    return signin.sso_url(signin.sso_provider_company(f"https://{site}/")) or f"https://{site}/"


def _is_key(t: dict) -> bool:
    """A request for a key: one that names its kind so, or a marketplace's entry (it has a kind of its own)."""
    from . import market_access
    kind = vault._task_kind(t) if t.get("vault_name") else "login"
    return kind == "api_key" or not kind and market_access.holds_key(t["vault_name"], t.get("business_id"))


def _why(t: dict) -> str:
    """The robot's reason in a request's text: what stands before the app's own words about saving it (vault.request_body), and for a marketplace's entry what stands behind the steps for a key made by hand."""
    from . import market_access
    ours = vault.request_body(t["vault_name"], "api_key", replace=vault.is_replace(t))[:30]
    text, mark = str(t.get("body") or "").partition(ours)[0].strip(), market_access.WORDS["task"]["vault_robot"].partition("{why}")[0]
    v = next((k for k, x in market_access.VENUES.items() if x.get("entry") == t["vault_name"]), "")
    if v and (steps := market_access.WORDS["venue"][v].get("steps")) and steps[0] in text:
        return text.partition(mark)[2].strip()
    return text


def reason(t: dict) -> str:
    """The text of a request's card while the agent gets the key, or may: the robot's reason alone."""
    from . import market_access
    if not t.get("vault_name") or not _is_key(t):
        return t.get("body") or ""
    v = next((k for k, x in market_access.VENUES.items() if x.get("entry") == t["vault_name"]), "")
    return _why(t) or (market_access.WORDS["venue"].get(v) or {}).get("why") or ""


def _place(b: dict, t: dict, want: dict) -> dict | None:
    from . import market_access, registration_consent
    if want:
        return {"url": want["url"], "site": want["site"]}
    if at := registration_consent.site_of(b, t):
        return at
    link = next((v["link"] for v in market_access.VENUES.values() if v.get("entry") == t["vault_name"]), "")
    if not link and vault.is_replace(t):
        link = str((vault.resolve(t["vault_name"], b["id"])["row"] or {}).get("url") or "")
    host = browser.host_of(link)
    return {"url": link, "site": browser.site(host)} if host else None


def _about(b: dict, t: dict, logins: Any = None) -> dict | None:
    """What an open request asks for, as far as an access can answer it: {site, url, name, need, rights, replace, steps, login}."""
    from . import registration, registration_consent
    if t.get("status") != "open" or not t.get("vault_name") or t.get("list") not in ("question", "checklist") or not _is_key(t) or \
            vault.request_state(t) == "saved":
        return None
    want = _want(t["id"])
    at = _place(b, t, want)
    if not at or not O.one_site(at["site"]) or registration_consent.never(at["site"]) == "government" or \
            O.shared(browser.host_of(at["url"]), at["site"]):
        return None
    site = known_site(at["site"])
    own = O.cards().get(site) or {}
    rights = [r for r in want.get("rights") or [] if r in _rights(site)]
    if rights:
        rights = list(dict.fromkeys([*rights, *(own.get("test_rights") or [])]))
    login = _login_at(b, site, logins)
    need = registration.plain(want.get("need") or _why(t) or _rights_text(site, rights) or t.get("title"), 600)
    return {"site": site, "url": own.get("portal") or at["url"] or f"https://{site}/", "name": t["vault_name"], "need": need,
            "asked": bool(want.get("need")), "rights": rights, "replace": vault.is_replace(t), "steps": "robot", "login": login}


def _rights_text(site: str, rights: Iterable[str]) -> str:
    """What the app may do then, in plain words; '' for a site nobody described before."""
    own = O.cards().get(site) or {}
    names = own.get("rights") or {}
    return ", ".join(names[r] for r in (list(rights) or _usual(site)) if r in names)


def _named(a: dict) -> list[str]:
    return a["rights"] if _rights(a["site"]) else [a["need"]] if _asks(a["site"]) and a["need"] else []


def _scopes(row: dict) -> list[str]:
    """The rights of an access, as far as the app knows their names: what a repair's yes must cover."""
    return [s for s in row["card"].get("scopes") or [] if s in _rights(row["site"])]


def _stand(bid: str, a: dict, jobs: Jobs) -> tuple[dict | None, dict | None]:
    """(an access that answers this request as it is, the one a job for it would work on)."""
    conns = jobs.accesses(bid, a["site"])
    good = next((c for c in conns if _enough(c, a)), None)
    login = (a["login"] or {}).get("name") or ""
    conn = None if a["replace"] else next((c for c in conns if c["business_id"] == bid or c["login"] == login), None)
    if conn:
        a["rights"] = list(dict.fromkeys([*_scopes(conn), *a["rights"]]))
    return good, conn


def _at_own_site(bid: str, a: dict) -> bool:
    """A request for a new value of an entry goes on by itself only when that entry is the site's: else the member looks first."""
    if not a["replace"]:
        return True
    url = str((vault.resolve(a["name"], bid)["row"] or {}).get("url") or "")
    return bool(url) and of_site(url, a["site"])


def _enough(conn: dict | None, a: dict) -> bool:
    """The access that is there answers this request too: it works and has the rights that were named."""
    if not conn or conn["state"] != "ok" or a["replace"]:
        return False
    return set(a["rights"]) <= set(conn["card"].get("scopes") or []) if a["rights"] else not a["asked"]


def _codes(bid: str, site: str, login: dict | None) -> dict:
    from . import registration_consent, signin
    out: dict[str, str] = {}
    for rec in signin.recipes_for(bid, site):
        for s in rec["steps"]:
            k = {"email_code": "mail", "email_link": "mail", "sms_code": "text"}.get(s["type"])
            if k and (name := s.get("uses") or s.get("entry")):
                out.setdefault(k, name)
    done = next((r for r in reversed(R.rows("business_id=? AND site=? AND goal='account' AND state='done'", (bid, site)))), None) or {}
    for k, col in (("mail", "mailbox"), ("text", "phone")):
        if done.get(col):
            out.setdefault(k, done[col])
    user = str((login or {}).get("username") or "").lower()
    if "mail" not in out and "@" in user:
        for o in registration_consent._entries("mailbox", bid):
            if o["mine"] and registration_consent._address_of(o["row"]).lower() == user:
                out["mail"] = o["value"]
                break
    return out



def kick(bid: str | None = None) -> None:
    """Something changed that may let a job start (a request, a login, a yes): the next pass looks at once."""
    if connections.offered():
        from . import registration
        registration.soon()


def _drop_copies(row: dict) -> None:
    """The copies of an access that jobs before left and no open job holds: gone, before a new job makes its own, or with the access."""
    held = {access(r).get("conn") for r in R.open_rows() if R.is_access(r)}
    for c in connections.rows("state='new' AND over=?", (row["id"],)):
        if c["id"] not in held:
            connections.wipe(c["id"])


def _carry(row: dict, rights: Iterable[str]) -> list[str]:
    has = row["card"].get("scopes") or []
    more = [r for r in rights if r in _rights(row["site"]) and r not in has]
    if more and row["keys"] and row["way"] != "key":
        _unapproved(row, [*has, *more])
    elif more:
        connections.put(row["id"], card={**row["card"], "scopes": [*has, *more]})
    return more


def _unapproved(row: dict, scopes: list[str]) -> None:
    if keys := connections.keys_of(row):
        for v in (keys.access, keys.refresh):
            vault.remember_generated(v or "", connections.PREV_S)
    connections.put(row["id"], card={**row["card"], "scopes": scopes}, keys=None, expires_at=None, ends_at=None, renew_at=None,
                    given_at=None, tested_at=None)


def _past(row: dict) -> int:
    """The number of the last approval there was (`facts.access.past`): it and those before it do not count any more."""
    return (db.q1("SELECT max(id) AS n FROM registration_grants WHERE connection_id=?", (row["id"],)) or {}).get("n") or 0


def _job(bid: str, a: dict, tasks: list[int], *, title: str, by: str, over: dict | None = None, own: dict | None = None,
         repair: dict | None = None, old: dict | None = None) -> dict:
    """The row of a job, made or (`old`: one that failed) opened again."""
    from . import registration
    login, steps, made, tried = a.get("login") or {}, a["steps"], None, {}
    if over and not own:
        _drop_copies(over)
        own = made = connections.copy(over["id"], business_id=bid, login=login.get("name") or "", rights=a["rights"])
        if not own:
            raise R.Refused(words("e_over"))
    elif own:
        grown = _carry(own, a["rights"])
        if own["way"] != "key" and (grown or not own["keys"]):
            tried = {"past": _past(own)}
        elif own["keys"] and not _rights(a["site"]) and a["need"] not in access(old).get("need", ""):
            tried = {"more": True}
    acc = {"need": a["need"], "rights": a["rights"], "login": login.get("name") or "", "codes": _codes(bid, a["site"], login),
           "steps": steps, "yes": _yes(bid, a["site"]), "replace": a["replace"], "tries_max": TRIES_MAX, **tried,
           **({"conn": own["id"]} if own else {}), **({"over": over["id"]} if over else {}), **({"repair": repair} if repair else {})}
    row = {"url": a["url"], "title": title[:300], "vault_name": a["name"], "username": login.get("username") or "", "tasks": tasks,
           "task_id": tasks[0], "by": by or "the app"}
    try:
        if old:
            reg = R.reopen(old["id"], "the agent tries again", **row, words="", next_at=None, review_until=None, check_at=None,
                           rejects=0, facts={**old["facts"], "access": acc})
            if not reg:
                raise R.Refused(words("e_over"))
            registration._fresh(reg)
        else:
            reg = R.create({**row, "business_id": bid, "site": a["site"], "goal": "access", "want_kind": "api_key", "place": "auto",
                            "state": "waiting" if steps == "member" else "ready", "facts": {"access": acc}})
    except (R.Taken, R.Refused):
        connections.wipe(made["id"] if made else None)
        raise
    if own:
        connections.put(own["id"], reg_id=reg["id"], steps=steps, login=login.get("name") or ("" if steps == "member" else own["login"]))
    events.emit("user" if by else "supervisor", f"the agent gets access at {a['site']}", business_id=bid, data={"task_id": tasks[0]})
    return R.get(reg["id"])


def _go(reg: dict) -> dict:
    from . import registration
    registration._started(reg)
    return R.get(reg["id"])


def begin(b: dict, t: dict, *, by: str = "", steps: str = "robot") -> dict:
    """The job for one request, made and started (or found): its registration."""
    from . import registration
    if (db.business(b["id"]) or b).get("status") == "archived":
        raise R.Refused(words("e_archived"))
    a = _about(b, t)
    if not a:
        raise R.Refused(words("e_nothing"))
    if steps == "member":
        a |= {"steps": steps, "login": None}
    site, bid = a["site"], b["id"]
    conn = _stand(bid, a, _jobs())[1]
    if conn and conn["state"] == "broken":
        conn = connections.put(conn["id"], repairs=0) if by else conn
        if conn["business_id"] == bid:
            return _repair(conn, by=by, also=t, a=a)
    with registration._lock:
        had, reg = R.open_for(bid, site), None
        if not had:
            if a["steps"] == "robot" and not a["login"]:
                raise R.Refused(words("e_login", site=site))
            if conn and _work_on(conn):
                raise R.Refused(words("e_open", site=site))
            old = _jobs().served(t["id"])
            old = old if old and old["state"] == "failed" and old["site"] == site else None
            was = connections.of_job(old) if old else None
            if was and (was["state"] != "new" or was["over"] != (conn["id"] if conn else None)):
                was = None
            try:
                reg = _job(bid, a, [t["id"]], title=t["title"], by=by, over=conn, own=was, old=old)
            except R.Taken as e:
                had = e.row
    if had and not R.is_access(had):
        raise R.Refused(words("e_account", site=site))
    if had and not takes(had, t):
        raise R.Refused(words_for(had)("e_open", site=site))
    if had:
        registration.join(had, t["id"])
    return _go(reg) if reg else R.get(had["id"])


def _lacks(reg: dict, t: dict, rights: Iterable[str]) -> bool:
    """What a request asks for goes beyond this job, whose access has (or will have) these `rights`: a right the site gives by name, or a need in words that the job never heard of."""
    from . import registration
    want = _want(t["id"])
    named = [r for r in want.get("rights") or [] if r in _rights(reg["site"])]
    if named:
        return not set(named) <= set(rights)
    return bool(want.get("need")) and registration.plain(want["need"], 600) not in access(reg)["need"]


def takes(reg: dict, t: dict) -> bool:
    """Whether an open job serves a request too."""
    from . import registration
    b = db.business(reg["business_id"])
    a = _about(b, t) if b else None
    if not a or a["site"] != reg["site"]:
        return True
    if a["replace"] and not access(reg).get("replace"):
        return False
    with registration._lock:
        cur = R.get(reg["id"])
        if not cur or cur["ended_at"] or cur["state"] == "finishing":
            return False
        acc, row = access(cur), connections.of_job(cur)
        rights = acc.get("rights") or _usual(cur["site"])
        if not _lacks(cur, t, rights):
            return True
        asked = db.q1("SELECT 1 FROM registration_grants WHERE reg_id=? AND (answer='ok' OR used_at IS NULL AND expires_at>?)",
                      (cur["id"], time.time()))
        joined = list(dict.fromkeys([*rights, *a["rights"]]))
        if asked or row and row["keys"] or allowed(b["id"], cur["site"], joined if a["rights"] else _named(a)) != "yes":
            return False
        need = acc["need"] if a["need"] in acc["need"] else "; ".join(x for x in (acc["need"], a["need"]) if x)
        _keep(cur["id"], need=need, rights=joined if a["rights"] else acc.get("rights") or [],
              more=True if cur["state"] == "running" else None)
        if row:
            _carry(row, a["rights"])
    return True



def of_ref(t: dict | None) -> dict | None:
    """The access that a task of the app's own is about."""
    ref = str((t or {}).get("ref") or "")
    return connections.get(ref[len(TASK_REF):]) if ref.startswith(TASK_REF) else None


def _own_task(cid: int) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE ref=? AND status='open' ORDER BY id LIMIT 1", (f"{TASK_REF}{cid}",))


def _task_of(row: dict) -> dict:
    """The one open task about this access, found or made."""
    with db._write_lock:
        t, now = _own_task(row["id"]), time.time()
        if t and t["business_id"] != row["business_id"]:
            db.x("UPDATE tasks SET business_id=?, updated_at=? WHERE id=?", (row["business_id"], now, t["id"]))
            events.state(t["business_id"], "checklist")
        if t:
            return {**t, "business_id": row["business_id"]}
        tid = db.insert("tasks", {
            "business_id": row["business_id"], "list": "checklist", "title": words("t_title", site=row["site"]), "body": "",
            "category": "registration", "owner": "user", "created_by": "supervisor", "status": "open", "vault_name": "",
            "ref": f"{TASK_REF}{row['id']}", "created_at": now, "updated_at": now})
    _tell_task(row)
    events.state(row["business_id"], "checklist")
    return db.q1("SELECT * FROM tasks WHERE id=?", (tid,))


def _login_of(row: dict, logins: Any = None) -> dict | None:
    """The login a repair signs in with: the one it was made with while it is there, else the business's own of the site."""
    b = db.business(row["business_id"])
    had = db.q1("SELECT * FROM vault WHERE name=? AND kind='login'", (row["login"],)) if row["login"] else None
    if had and vault._in_scope(had, row["business_id"]) and vault._has_value(had):
        return had
    return _login_at(b, row["site"], logins) if b else None


def _stuck(row: dict, logins: Any = None) -> str:
    """Why no repair starts by itself: '' (one does) | no | ask | tries | login."""
    said = allowed(row["business_id"], row["site"], _scopes(row))
    if _by_hand(row):
        return "no" if said == "no" else ""
    if said != "yes":
        return said
    if int(row["repairs"] or 0) >= REPAIRS_MAX:
        return "tries"
    return "" if _login_of(row, logins) else "login"


def _last_repair(row: dict) -> dict | None:
    return next((r for r in reversed(R.rows("goal='access'")) if (access(r).get("repair") or {}).get("id") == row["id"]), None)


def _calm(row: dict) -> dict:
    """The access with its count of repairs begun anew when it worked for some days after the last one, whatever healed it."""
    last = _last_repair(row) if row["repairs"] else None
    ended_ = float((last or {}).get("ended_at") or 0)
    worked = ended_ and (last["state"] == "done" or max(float(row["renewed_at"] or 0), float(row["given_at"] or 0)) > ended_)
    if worked and time.time() - ended_ >= REPAIRS_DAYS_S:
        return connections.put(row["id"], repairs=0)
    return row


def _due(row: dict) -> bool:
    """The access needs a new approval: it is broken, or the one it has ends soon."""
    return row["state"] == "broken" or row["state"] == "ok" and any(r["id"] == row["id"] for r in connections.ending())


_CODE = re.compile(rf"\b(?:{'|'.join(O.KNOWN_NO)}|[a-z]+(?:_[a-z]+)+)\b")


def _readable(text: str) -> str:
    """A site's words for the member, without the words that are meant for programs (invalid_grant)."""
    out = re.sub(r"(?:\s*·\s*)+", " · ", _CODE.sub("", text or ""))
    return re.sub(r"\(\s*\)", "", re.sub(r"(^|:)\s*·\s*", r"\1 ", out)).strip(" .:·")


def _put_off(bid: str, site: str) -> bool:
    """The member's no here ended steps of their own: there was no agent to stop."""
    last = _last_job(bid, site)
    return bool(last) and last["state"] == "stopped" and _mine(last)


def _last_job(bid: str, site: str) -> dict | None:
    return next((r for r in reversed(R.rows("goal='access' AND business_id=? AND site=?", (bid, site)))), None)


def _tell_task(row: dict, logins: Any = None) -> None:
    """The text of the task about an access, as things stand; the member hears of it once, when it becomes theirs."""
    t = _own_task(row["id"])
    if not t:
        return
    site, stuck, last, mine = row["site"], _stuck(row, logins), None, _by_hand(row)
    kw = {"site": site, "name": row["name"]}
    off, work = not connections.offered(), _heals(row)
    beside = work if work and work["business_id"] != row["business_id"] else None
    if work:
        mine, stuck = _mine(work), "" if _mine(work) else stuck
    if off or beside:
        stuck = ""
    elif _due(row) and not stuck and (had := R.open_for(row["business_id"], site)) and not R.is_access(had):
        stuck = "account"
    if stuck == "tries":
        last = _last_repair(row)
    no = "no_steps" if stuck == "no" and _put_off(row["business_id"], site) else stuck
    then = words("t_often" if last and last["state"] == "done" else f"t_{no}", site=site, n=row["repairs"] or REPAIRS_MAX) \
        if stuck else ""
    why = words("t_why", why=said) if (said := _readable(row["words"])) else ""
    if off:
        text = words("t_switched", **kw)
    elif beside and row["state"] == "broken":
        text = words("t_beside", why=why, business=(db.business(beside["business_id"]) or {}).get("name") or "", **kw)
    elif not _due(row):
        text = words("t_new_steps" if mine else "t_new", **kw)
    elif row["state"] == "ok":
        text = " ".join(x for x in (words("t_ends", day=time.strftime("%Y-%m-%d", time.gmtime(row["ends_at"])), **kw), then) if x)
    elif stuck or mine:
        text = words("t_yours", why=why, then=then or words("t_steps", site=site), **kw)
    else:
        text = words("t_agent", why=why, **kw)
    if last and last["state"] != "done" and last["words"]:
        text += words("t_last", why=last["words"])
    if text == t["body"]:
        return
    db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=? AND status='open'", (text, time.time(), t["id"]))
    events.state(t["business_id"], "tasks")
    if stuck and stuck != "no" and _due(row):
        db.notify(t["business_id"], "warning", words("n_broken", site=site, why=then), task_id=t["id"])


def _home(row: dict) -> dict | None:
    """The access with a business its repair can run in: its own; when that is paused or archived, another one at work that reads the key; else the paused one, whose repair goes on with it."""
    def status(bid: str) -> str:
        return (db.business(bid) or {"status": "archived"})["status"]
    own = status(row["business_id"])
    if own not in ("paused", "archived"):
        return row
    entry = db.q1("SELECT * FROM vault WHERE name=?", (row["name"],))
    others = [x for x in connections._readers(entry) if status(x) != "archived"]
    other = next((x for x in others if status(x) != "paused"), None) or (next(iter(others), None) if own == "archived" else None)
    if not other:
        return None if own == "archived" else row
    login = db.q1("SELECT * FROM vault WHERE name=? AND kind='login'", (row["login"],)) if row["login"] else None
    return connections.put(row["id"], business_id=other, login=row["login"] if login and vault._in_scope(login, other) else "")


def _repair(row: dict, *, by: str = "", also: dict | None = None, a: dict | None = None, steps: str = "") -> dict:
    """The job that gets an access again, on a copy of it and for its one task."""
    from . import registration
    row, site = connections.get(row["id"]), row["site"]
    steps = steps or (a or {}).get("steps") or ("member" if _by_hand(row) else "robot")
    task, own = _task_of(row), O.cards().get(row["site"]) or {}
    a = {"site": site, "url": own.get("portal") or f"https://{site}/", "name": row["name"], "need": a["need"] if a and a["asked"] else "",
         "rights": list(dict.fromkeys([*_scopes(row), *(a["rights"] if a else ())])), "replace": False,
         "steps": steps, "login": _login_of(row) if steps == "robot" else None}
    if a["steps"] == "robot" and not a["login"]:
        raise R.Refused(words("e_login", site=site))
    with registration._lock:
        had, reg = _heals(row) or R.open_for(row["business_id"], site), None
        if not had:
            why = row["words"] if row["state"] == "broken" else WORDS["why_ends" if _due(row) else "why_asked"]
            try:
                reg = _job(row["business_id"], a, [task["id"], *([also["id"]] if also else [])], title=task["title"], by=by, over=row,
                           repair={"id": row["id"], "why": why})
            except R.Taken as e:
                had = e.row
    if had and not R.is_access(had):
        raise R.Refused(words("e_account", site=site))
    if had and (had["business_id"] != row["business_id"] or access(had).get("over") != row["id"] or also and not takes(had, also)):
        raise R.Refused(words_for(had)("e_open", site=site))
    for tid in (task["id"], *([also["id"]] if also else [])) if had else ():
        registration.join(had, tid)
    _tell_task(row)
    return _go(reg) if reg else R.get(had["id"])


def _mend(row: dict, logins: Any) -> None:
    """One look of the pass at an access that is broken, or whose yes at the site ends soon."""
    from . import registration
    if not (row := _home(row)):
        return
    row = _calm(row)
    if work := _heals(row):
        if work["business_id"] == row["business_id"]:
            return
        if (db.business(work["business_id"]) or {"status": "archived"})["status"] not in ("paused", "archived") or \
                work["state"] == "finishing" or registration._live(work):
            _tell_task(row, logins)
            return
        _keep(work["id"], moved=True)
        registration.end(work, "stopped", WORDS["w_moved"], "closed")
    if had := R.open_for(row["business_id"], row["site"]):
        if not R.is_access(had):
            _task_of(row)
            _tell_task(row, logins)
        return
    if not (stuck := _stuck(row, logins)):
        n, last = int(row["repairs"] or 0), _last_repair(row)
        if not n or not last or time.time() - float(last["ended_at"] or 0) >= REPAIR_WAITS_S[min(n, len(REPAIR_WAITS_S) - 1)]:
            reg = _repair(row)
            if _mine(reg):
                db.notify(reg["business_id"], "warning", words("n_broken", site=row["site"], why=words("t_steps", site=row["site"])),
                          task_id=reg["task_id"])
        return
    if stuck != "no":
        _task_of(row)
    _tell_task(row, logins)


def broke(row: dict) -> None:
    """The site refuses a connection: its one task is made, a repair starts when the yes allows it (the next pass)."""
    if (row := _home(row)):
        _task_of(_calm(row))
    kick()


def get_again(row: dict, who: str, scope: str = "site", steps: str = "robot") -> dict:
    """The member's click on a broken access (its task, or the list on Passwords & Keys): the failed repairs do not count any more."""
    row = _home(row)
    if not row or row["state"] not in ("ok", "broken"):
        raise R.Refused(words("e_over"))
    if steps == "member":
        _say_mine(row["business_id"], row["site"])
    else:
        _say_yes(row["business_id"], row["site"], scope, who, _scopes(row))
    reg = _repair(connections.put(row["id"], repairs=0), by=who, steps=steps)
    return _begun(reg, reg["task_id"])


def own_key(row: dict) -> dict:
    name, site, bid = row["name"], row["site"], row["business_id"]
    connections.disconnect(row["id"])
    link = vault.link(name, "api_key", bid, url=f"https://{site}/")
    return {"said": WORDS["s_own_key"], "link": {"href": link, "label": WORDS["s_own_key_link"]}}


def disconnected(row: dict, bids: list[str]) -> None:
    """An access ended: its task closed, its job over."""
    from . import registration
    for bid in bids:
        events.state(bid, "tasks")
    for reg in R.rows("ended_at IS NULL AND goal='access'"):
        if row["id"] in (access(reg).get("conn"), access(reg).get("over")):
            registration._quietly(reg, "the end with its access", registration.end, reg, "stopped", WORDS["w_off"], "closed")
    _drop_copies(row)
    _close_own(row["id"], "dismissed", WORDS["t_off"])


def end_jobs() -> int:
    """Every open access job ends (before an older release, which would run them as sign-ups; connections.end_all): one that is finishing is completed, the others are over without a no."""
    from . import registration
    for reg in R.rows("goal='access' AND state='failed'"):
        row = connections.of_job(reg)
        db.x("UPDATE registrations SET state='stopped', outcome='closed', updated_at=? WHERE id=? AND state='failed'",
             (time.time(), reg["id"]))
        db.journal_record("registration", reg["id"], "failed", "stopped", business_id=reg["business_id"], why=WORDS["w_off"])
        if row and row["state"] == "new":
            connections.wipe(row["id"])
    jobs = [r for r in R.open_rows() if R.is_access(r)]
    for reg in jobs:
        if reg["state"] == "finishing":
            registration._quietly(reg, "the finish", registration.complete, reg)
            R.move(reg["id"], "finishing", "stopped", WORDS["w_off"], words=WORDS["w_off"], outcome="closed", next_at=None)
        registration._quietly(reg, "its end", registration.end, reg, "stopped", WORDS["w_off"], "closed")
    return len(jobs)


def _close_own(cid: Any, status: str, text: str) -> None:
    for t in db.q("SELECT id, business_id FROM tasks WHERE ref=? AND status='open'", (f"{TASK_REF}{cid}",)):
        db.x("UPDATE tasks SET status=?, answer=?, answered_by=NULL, answer_seen=1, updated_at=? WHERE id=? AND status='open'",
             (status, text, time.time(), t["id"]))
        events.state(t["business_id"], "tasks")
        events.state(t["business_id"], "checklist")


def broken_words(row: dict) -> str:
    """What a program hears about a broken connection: it is being repaired, or whom it waits for."""
    work, had = _heals(row), R.open_for(row["business_id"], row["site"])
    if work and not _mine(work) or not work and not had and not _stuck(row) and not _by_hand(row):
        return connections.words("broken", site=row["site"])
    t = _own_task(row["id"])
    return words("p_member", site=row["site"], task=t["id"]) if t else words("p_none", site=row["site"])



def sweep() -> None:
    """The pass (registration.tick, after registration_consent.sync): jobs to start, repairs, approvals that end."""
    if not connections.offered():
        for t in db.q("SELECT * FROM tasks WHERE status='open' AND ref LIKE ?", (f"{TASK_REF}%",)):
            if row := of_ref(t):
                _tell_task(row)
        return
    from . import registration
    for c in connections.rows("state='new' AND over IS NOT NULL"):
        if (connections.get(c["over"]) or {"id": c["over"], "state": "off"})["state"] == "off":
            _drop_copies({"id": c["over"]})
    logins, who = _logins(), {b["id"]: b for b in db.businesses() if b["status"] != "archived"}
    for t in db.q("SELECT * FROM tasks WHERE status='open' AND vault_name!='' AND list IN ('question','checklist') ORDER BY id"):
        if t["business_id"] in who:
            try:
                _look(who[t["business_id"]], t, logins)
            except R.Refused:
                pass
            except Exception as e:
                registration._log(t["business_id"], f"the key request #{t['id']}", e)
    for row in [*connections.rows("state='broken'"), *connections.ending()]:
        try:
            _mend(row, logins)
        except R.Refused:
            pass
        except Exception as e:
            registration._log(row["business_id"], f"the repair of an access at {row['site']}", e)


def _look(b: dict, t: dict, logins: Any) -> None:
    """One open request: answered by an access that is there, put on the job of its site, or a job of its own."""
    from . import registration
    if db.jload(t["links"], []) == [] and time.time() - float(t["created_at"] or 0) < WRITTEN_S:
        return
    t = apart(t)
    a = _about(b, t, logins)
    if not a:
        return
    if had := R.of_task(t["id"]):
        if R.is_access(had):
            takes(had, t)
        return
    jobs = _jobs()
    good, conn = _stand(b["id"], a, jobs)
    said = allowed(b["id"], a["site"], _named(a))
    if said != "no" and good:
        _reuse(b, t, good)
        return
    if said != "yes" or not _at_own_site(b["id"], a):
        return
    if had := R.open_for(b["id"], a["site"]):
        if R.is_access(had) and takes(had, t):
            registration.join(had, t["id"])
        return
    if jobs.served(t["id"]) or jobs.failed_last(b["id"], a["site"]) or jobs.beside(conn, b["id"]):
        return
    if conn and conn["state"] == "broken" and (conn["business_id"] != b["id"] or _stuck(conn, logins)):
        return
    if a["login"]:
        begin(b, t)


def _reuse(b: dict, t: dict, conn: dict) -> None:
    """The entry of a working access answers to the name of one more request; when another entry has that name, the task says where the key is."""
    from . import registration
    try:
        answers_to(conn, t["vault_name"], t["id"])
    except ValueError:
        registration._append(t, words("t_other", site=conn["site"], name=conn["name"], asked=t["vault_name"]))
        return
    registration._fulfil({"business_id": b["id"], "site": conn["site"], "goal": "access"}, conn["name"])


def answers_to(conn: dict, name: str, tid: int = 0) -> None:
    others = [o for o in _asking([name], connections._readers(db.q1("SELECT * FROM vault WHERE name=?", (conn["name"],)))) if o["id"] != tid]
    scopes = conn["card"].get("scopes") or []
    if any(_elsewhere(o, conn["site"]) for o in others):
        raise ValueError(name)
    for o in others:
        if _lacks(_as_job(conn), o, scopes):
            _rename(o, _missing(_as_job(conn), o, scopes))
    vault.extend(conn["name"], alias=name)


def after_account(reg: dict) -> None:
    """A sign-up at a site ended: requests of the site for a key may start their own job now."""
    kick(reg["business_id"])


def filed(bid: str, tid: int, said: str = "") -> str:
    kick(bid)
    return "" if said else note_for(bid, tid)


def note_for(bid: str, tid: int | None) -> str:
    b, t = db.business(bid), db.q1("SELECT * FROM tasks WHERE id=?", (tid,)) if tid else None
    if not connections.offered() or not b or not t or t["status"] != "open" or not _is_key(t):
        return ""
    if had := R.of_task(t["id"]):
        return words_for(had)("agent_joined", site=had["site"]) if R.is_access(had) else ""
    a = _about(b, t)
    if not a:
        return "" if _place(b, t, _want(t["id"])) else words("r_no_site", name=t["vault_name"])
    site, jobs = a["site"], _jobs()
    good, conn = _stand(bid, a, jobs)
    said = allowed(bid, site, _named(a))
    if said == "no":
        if (last := _last_job(bid, site)) and last["outcome"] == "mine":
            return words("r_no_mine", site=site)
        return WORDS["r_no_steps" if _put_off(bid, site) else "r_no"]
    if good:
        return words("r_reuse", site=site)
    had = jobs.open_for(bid, site)
    if work := had if R.is_access(had) else jobs.beside(conn, bid):
        return words("r_after_steps" if _mine(work) else "r_after", site=site)
    if not a["login"]:
        return words("r_login" if said == "yes" else "r_login_ask", site=site)
    goes = said == "yes" and _at_own_site(bid, a) and not jobs.served(t["id"]) and not jobs.failed_last(bid, site)
    return words("r_now", site=site) if goes else WORDS["r_ask"]



def _button(op: str, key: str, path: str = "", **more: Any) -> dict:
    kw = more.pop("kw", {})
    label, tip = (x.format(**kw) for x in WORDS[key])
    return {"op": op, "label": label, "tip": tip, **({"path": path, "body": {}} if path else {}), **more}


def _question(a: dict, bid: str) -> dict:
    """What the member reads before the yes, and how far it goes."""
    site, name, asks, steps = a["site"], _name(a["site"]), _asks(a["site"]), a["steps"] == "member"
    rights = _rights_text(site, a["rights"])
    if steps:
        title, intro = "o_title_steps", words("o_intro_steps", name=name, rights=rights)
    else:
        need = words("o_rights", rights=rights) if rights else words("o_need", need=a["need"].rstrip(". ")) if a["need"] else ""
        title, intro = "o_title", words("o_intro", login=(a["login"] or {}).get("name") or "", rights=need) + _stake(site)
    if a.get("replace"):
        at = browser.host_of(str((vault.resolve(a["name"], bid)["row"] or {}).get("url") or ""))
        intro += words("o_intro_replace", name=a["name"], where=words("o_replace_at", site=at) if at else WORDS["o_replace_none"])
    return {"title": words(title, site=site), "intro": intro, "ok": WORDS["a_connect_steps" if steps else "a_connect"][0],
            "cancel": WORDS["o_cancel"], "missing": WORDS["o_missing"],
            "hint": words("o_hint_steps" if steps else "o_hint_asks", site=site) if asks or steps else WORDS["o_hint"],
            "fields": [] if asks or steps else [{"name": "scope", "label": WORDS["o_field"], "type": "choice", "value": "all",
                                                 "options": [["all", WORDS["o_all"]], ["site", words("o_site", site=site)]]}]}


def _steps_button(a: dict, bid: str, path: str, key: str, seen: Any) -> list[dict]:
    """The member's own way beside the agent's, where the app can show them the steps: its question, and the same flow as ever after it."""
    if not _own_steps(a["site"]):
        return []
    ask = _question({**a, "steps": "member"}, bid)
    return [_button("own_steps", key, path, quiet=True, kw={"name": _name(a["site"])}, ask=ask) | {
        "body": {"how": "steps", "sha": _sha([seen, ask])}}]


def _login_button(site: str, bid: str) -> dict:
    return _button("login", "a_login", main=True, kw={"site": site},
                   href=vault.link(f"{re.sub(r'[^a-z0-9]+', '-', site)}-login", "login", bid, url=_login_url(site)))


def offer(b: dict, t: dict, ctx: Any = None) -> dict | None:
    if not connections.offered() or b.get("status") == "archived":
        return None
    if str(t.get("ref") or "").startswith(TASK_REF):
        return _offer_again(t, ctx)
    a = _about(b, t, ctx)
    if not a:
        return None
    site, bid, jobs = a["site"], b["id"], _jobs(ctx)
    (good, conn), last = _stand(bid, a, jobs), jobs.served(t["id"])
    said = allowed(bid, site, _named(a))
    if had := jobs.open_for(bid, site):
        if not R.is_access(had):
            return {"actions": [], "line": words("o_account", site=site)}
        after = _lacks(had, t, access(had).get("rights") or _usual(site))
        return {"actions": [], "line": words("o_after_steps" if _mine(had) else "o_after" if after else "o_soon", site=site), "agent": True}
    if said != "no" and good:
        return None
    if work := jobs.beside(conn, bid):
        return {"actions": [], "line": _first(work), "agent": True}
    path = f"tasks/{t['id']}/connect"
    own = _steps_button(a, bid, path, "a_connect_steps", t["id"])
    if _tries_again(last, a):
        return {"actions": own, "line": "", "agent": True} if own else None
    if conn and conn["state"] == "broken" and not _stuck(conn, ctx) and said == "yes":
        return {"actions": [], "line": WORDS["o_soon_again"], "agent": True}
    if not a["login"]:
        return {"actions": [_login_button(site, bid), *own], "line": words("o_no_login" if said == "yes" else "o_no_login_ask", site=site),
                **({"agent": True} if own else {})}
    if said == "yes" and _at_own_site(bid, a) and not last and not jobs.failed_last(bid, site) and \
            not (conn and conn["state"] == "broken"):
        return {"actions": [], "line": WORDS["o_soon"], "agent": True}
    ask = _question(a, bid)
    return {"actions": [_button("connect", "a_connect", path, main=True, kw={"site": site}, ask=ask) | {
                "body": {"sha": _sha([t["id"], ask])}}, *own], "line": "", "agent": True}


def _first(work: dict) -> str:
    """What a request waits for whose turn comes after another business's job, and where."""
    from . import registration
    kw = {"site": work["site"], "name": _name(work["site"]), "business": (db.business(work["business_id"]) or {}).get("name") or ""}
    if work["state"] == "review":
        return words("o_after_site", **kw)
    why = str((work["facts"].get("wait") or {}).get("words") or "").rstrip(". ")
    if work["state"] == "ready" and why and not registration._live(work):
        return words("o_after_wait", why=why, **kw)
    left = [w["label"] for w in wants(work)] if work["state"] == "waiting" else [WORDS["o_after_step"]] if work["state"] == "member" else []
    if _mine(work):
        return words("o_after_steps_in" if left else "o_after_steps", what=", ".join(left), **kw)
    return words("o_after_you", what=", ".join(left), **kw) if left else words("o_after", **kw)


def _tries_again(last: dict | None, a: dict) -> bool:
    if not last or last["state"] != "failed" or access(last).get("repair"):
        return False
    if _asks(a["site"]) and allowed(last["business_id"], a["site"], _named(a)) != "yes":
        return False
    if _asks(a["site"]) and not _rights(a["site"]) and a["need"] not in access(last)["need"]:
        return False
    return set(a["rights"]) <= set(access(last).get("rights") or _usual(a["site"]))


def _retries(reg: dict, tid: int | None = None) -> dict | None:
    from . import registration
    b, jobs = db.business(reg["business_id"]), _jobs()
    tasks = [t for t in registration._tasks(reg) if t["status"] == "open" and _is_key(t)] if b else []
    for t in [t for t in tasks if t["id"] == tid] or tasks:
        if a := _about(b, t):
            _stand(b["id"], a, jobs)
            if _tries_again(reg, a):
                return t
    return None


def _offer_again(t: dict, ctx: Any) -> dict | None:
    """The buttons on the task about an access that nobody repairs."""
    row = of_ref(t)
    if not row or row["state"] not in ("ok", "broken"):
        return None
    site, bid, path = row["site"], row["business_id"], f"tasks/{t['id']}/connect"
    if had := _jobs(ctx).open_for(bid, site):
        return None if R.is_access(had) else {"actions": [], "line": words("o_account", site=site)}
    if _jobs(ctx).heals(row):
        return {"actions": [], "line": WORDS["o_soon_again"]}
    stuck = _stuck(row, ctx)
    if not stuck:
        return {"actions": [], "line": WORDS["o_soon_again"]}
    a = {"site": site, "steps": "robot", "need": "", "rights": _scopes(row), "login": _login_of(row, ctx)}
    if not a["login"]:
        first = _login_button(site, bid)
    else:
        first = _button("connect", "a_connect_again", path, main=True, kw={"site": site})
        ask = {**_question(a, bid), "ok": first["label"]} if stuck != "tries" else None
        first |= {"body": {"sha": _sha([t["id"], stuck, ask])}, **({"ask": ask} if ask else {})}
    mine = _button("own_key", "a_mine_again", path, quiet=True)
    off = _button("disconnect", "a_disconnect", f"connections/{row['id']}/disconnect", quiet=True)
    sure = lambda key, act: {"title": act["label"], "text": words(key, site=site, name=row["name"]),
                             "ok": act["label"], "danger": True}
    own = _steps_button(a, bid, path, "a_connect_steps_again", [t["id"], stuck])
    return {"actions": [first, *own, mine | {"body": {"how": "mine", "sha": _sha([t["id"], stuck])}, "confirm": sure("c_mine_again", mine)},
                        off | {"confirm": sure("c_disconnect", off)}], "line": ""}



def login_refused(reg: dict, why: str = "") -> None:
    from . import registration
    _keep(reg["id"], login_bad={"at": time.time(), "why": connections.shown(registration.plain(why, 200))})


def wants(reg: dict) -> list[dict]:
    """What the job waits for the member to give, in registration_consent's shape (a login, the form and the Allow of their own steps)."""
    if reg["ended_at"] or reg["state"] == "finishing":
        return []
    rid, site, acc = reg["id"], reg["site"], access(reg)
    if not _mine(reg):
        return _login_want(reg, acc)
    if step := _step(reg):
        return [{"kind": f"access_{step}", "ref": f"access:{step}:{rid}", "category": "",
                 "label": words(f"need_{step}", site=site, name=_name(site))}]
    return []


def _login(reg: dict) -> tuple[dict | None, bool]:
    """(the login the job signs in with now, whether the one it had is still there)."""
    from . import signin
    acc, bid = access(reg), reg["business_id"]
    bad = acc.get("login_bad")
    rows = [r for r in db.q("SELECT * FROM vault WHERE kind='login' ORDER BY name") if vault._in_scope(r, bid) and vault._has_value(r)
            and (r["name"] == acc["login"] or r["url"] and signin.same_account(r["url"], reg["site"]))]
    good = [r for r in rows if not bad or vault.saved_at(r) >= float(bad["at"])]
    return (next((r for r in good if r["name"] == acc["login"]), None) or next(iter(good), None),
            any(r["name"] == acc["login"] for r in rows))


def _login_want(reg: dict, acc: dict) -> list[dict]:
    from .registration_consent import NEED
    if not acc.get("login"):
        return []
    login, there = _login(reg)
    if login:
        return []
    bad = acc.get("login_bad")
    why = (bad or {}).get("why") or WORDS["need_login_bad" if there else "need_login_gone"]
    return [{"kind": "login", "ref": f"need:login:{reg['id']}", "category": NEED, "label": words("need_login_label", site=reg["site"]),
             "button": WORDS["need_login_button"], "why": why, "at": (bad or {}).get("at"),
             "href": vault.link(acc["login"], "login", reg["business_id"], replace=there, url=_login_url(reg["site"]))}]


def need_row(reg: dict, w: dict) -> dict:
    """The member's task for a login the site does not take (member_tasks.put's arguments)."""
    return {"title": words("need_login", site=reg["site"]), "body": words("need_login_body", site=reg["site"], why=w["why"]),
            "checklist": True, "links": [{"title": w["button"], "url": w["href"]}], "about": f"login:{w.get('at')}"}


def _no_back(conn: dict | None) -> bool:
    from . import own_address
    return not (conn or {}).get("back") and not own_address.back()


def _step(reg: dict) -> str:
    """The step that is due in a job whose steps are the member's: address (this app's own is not known yet) | form | allow | ''."""
    acc, conn = access(reg), connections.of_job(reg)
    way = (conn or {}).get("way") or (O.cards().get(reg["site"]) or {}).get("card", {}).get("way") or "code"
    if way == "code" and _no_back(conn):
        return "address"
    if not conn or not conn["client_id"] or acc.get("form"):
        return "form"
    if way == "code" and not db.q1("SELECT 1 FROM registration_grants WHERE connection_id=? AND reg_id=? AND answer='ok' AND id>?",
                                   (conn["id"], reg["id"], int(acc.get("past") or 0))):
        return "allow"
    return ""


def no_robot(reg: dict) -> dict | None:
    if not connections.offered():
        return {"wait": "off", "words": WORDS["l_off"]}
    if _mine(reg):
        R.move(reg["id"], "ready", "waiting", "its steps are the member's", next_at=None)
        return {"wait": "member", "words": WORDS["s_begin_steps"]}
    acc, (login, _), conn = access(reg), _login(reg), connections.of_job(reg)
    if login and (login["name"] != acc.get("login") or acc.get("login_bad")):
        _keep(reg["id"], login=login["name"], login_bad=None, codes=_codes(reg["business_id"], reg["site"], login))
        R.put(reg["id"], username=login["username"] or "")
        if conn:
            connections.put(conn["id"], login=login["name"])
    way = (conn or {}).get("way") or (O.cards().get(reg["site"]) or {}).get("card", {}).get("way")
    return {"wait": "address", "words": WORDS["l_yours_address"]} if way == "code" and _no_back(conn) else None


def goes_on(reg: dict) -> dict | None:
    """registration.go_on of a job whose steps are the member's: proved, then finished by the app."""
    cur = R.get(reg["id"])
    if not cur or cur["state"] != "waiting" or not _mine(cur) or not connections.offered() or _step(cur):
        return None
    acc, now = access(cur), time.time()
    if now < float(acc.get("again_at") or 0):
        return None
    got = finish(cur)
    if got["ok"]:
        return R.get(cur["id"])
    row = connections.of_job(cur)
    if not row or _step(R.get(cur["id"])):
        return None
    t = connections.test(row["id"])
    if row["fails"] or t["ok"] is False and (t["status"] in (0, 408, 429) or t["status"] >= 500):
        n = int(acc.get("downs") or 0)
        _keep(cur["id"], downs=n + 1, again_at=now + DOWN_WAITS_S[min(n, len(DOWN_WAITS_S) - 1)], said=got["words"])
    elif row["way"] == "code":
        last = db.q1("SELECT max(id) AS n FROM registration_grants WHERE connection_id=?", (row["id"],))
        _keep(cur["id"], past=(last or {}).get("n") or 0, said=got["words"], downs=None, again_at=None)
    else:
        _keep(cur["id"], form=True, said=got["words"], downs=None, again_at=None)
    return None


def received(out: dict) -> None:
    """connections.receive took an approval's answer: a job whose steps are the member's goes on."""
    from . import registration
    reg = R.get(out.get("reg_id"))
    if not R.is_access(reg) or reg["ended_at"] or not _mine(reg):
        return
    _keep(reg["id"], said=None if out["ok"] else out["words"], again_at=None, downs=None)
    if out["ok"]:
        registration.go_on(reg, "the site gave access")



def finish(reg: dict, evidence: str = "") -> dict:
    """The robot (or the app itself) says it is done: proved first, then `finishing` and complete()."""
    from . import registration
    cur = R.get(reg["id"]) or reg
    if cur["state"] in ("finishing", "done"):
        return {"ok": True, "words": WORDS["f_done" if cur["state"] == "done" else "f_soon"]}
    row, at = connections.of_job(cur), "waiting" if _mine(cur) else "running"
    if cur["state"] != at:
        return {"ok": False, "words": WORDS["f_over"]}
    if not row or not row["keys"] and row["way"] != "client":
        return {"ok": False, "words": WORDS["f_nothing"]}
    if why := _short_of(cur, row):
        return {"ok": False, "words": why}
    got = connections.prove(row["id"])
    if not got["ok"]:
        return {"ok": False, "words": got["words"]}
    if why := _not_given(cur):
        return {"ok": False, "words": why}
    if bool(got.get("unproven")) != bool(access(cur).get("untried")):
        _keep(cur["id"], untried=True if got.get("unproven") else None)
        if got.get("unproven"):
            return {"ok": False, "words": WORDS["f_untried"]}
    text = connections.shown(registration.plain(evidence)) or got["words"]
    with registration._lock:
        over = access(cur).get("over")
        if any((connections.get(i) or {"state": "off"})["state"] == "off" for i in (row["id"], *([over] if over else []))):
            return {"ok": False, "words": WORDS["f_off"]}
        if access(R.get(cur["id"])).get("more"):
            _keep(cur["id"], more=None)
            return {"ok": False, "words": words("f_more", need=access(R.get(cur["id"]))["need"])}
        if R.get(cur["id"])["state"] != at:
            return finish(cur) if R.get(cur["id"])["state"] in ("finishing", "done") else {"ok": False, "words": WORDS["f_over"]}
        R.note(cur["id"], "finish", {"name": "", "evidence": text, "username": "", "left": [], "done": {}, "at": time.time()})
        R.move(cur["id"], at, "finishing", text, evidence=text, next_at=None)
    done = registration._quietly(cur, "the finish", registration.complete, R.get(cur["id"]))
    if not (now := R.get(cur["id"]))["ended_at"] and now["state"] != "finishing":
        return {"ok": False, "words": access(now).get("said") or WORDS["f_over"]}
    if now["state"] == "stopped":
        return {"ok": False, "words": words("f_stopped", why=now["words"])}
    return {"ok": True, "words": WORDS["f_soon" if not done else "f_done_untried" if access(cur).get("untried") or got.get("unproven")
                                       else "f_done"]}


def _short_of(reg: dict, row: dict) -> str:
    site, names = reg["site"], _rights(reg["site"])
    lack = [r for r in access(reg).get("rights") or [] if r in names and r not in (row["card"].get("scopes") or [])]
    return words("f_lacks", site=site, rights=_rights_text(site, lack), names=", ".join(lack)) if lack else ""


def _not_given(reg: dict) -> str:
    """The same for a right that the site left out, when its answer says what it gave."""
    row, site, names = connections.of_job(reg), reg["site"], _rights(reg["site"])
    keys = connections.keys_of(row) if row else None
    gave = {x for x in re.split(r"[\s,\[\]'\"]+", str(keys.scope if keys else "")) if x}
    lack = [r for r in access(reg).get("rights") or [] if r in names and r not in gave] if gave else []
    if not lack:
        return ""
    return words("f_not_given_steps" if _mine(reg) else "f_not_given", site=site, name=_name(site), rights=_rights_text(site, lack),
                 names=", ".join(lack))


def steps(reg: dict) -> list:
    """complete()'s own step table for an access row: nothing in it can fail over the site."""
    return [("publish", _f_publish), ("requests", _f_requests), ("tasks", _f_tasks), ("tell", _f_tell)]


def _f_publish(reg: dict, b: dict, fin: dict) -> None:
    from . import registration
    row, over, taken = connections.of_job(reg), over_of(reg), set()
    if row and not row["keys"] and over and over["state"] != "off":
        _overtaken(reg, row, over)
        return
    if row and over and not access(reg).get("repair") and not _reads(over, reg["business_id"]):
        _keep(reg["id"], moved=True)
        why = words("w_unread", site=reg["site"])
        R.move(reg["id"], "finishing", "stopped", why, words=why, outcome="closed")
        return
    if row and row["state"] != "off":
        taken = _set_aside(reg, row, over)
        reg = R.get(reg["id"])
    tasks = [t for t in registration._tasks(reg) if t["status"] == "open" and t.get("vault_name")]
    asked = [t["vault_name"] for t in tasks if _is_key(t) and t["vault_name"] not in taken]
    if row and row["state"] != "off":
        try:
            name = connections.publish(row["id"], {**reg, "vault_name": ""} if reg["vault_name"] in taken else reg, asked=asked,
                                       replace=bool(access(reg).get("replace")))
        except connections.Overtaken:
            _overtaken(reg, row, over)
            return
    elif row or over and over["state"] == "off":
        name = ""
    elif over:
        name = over["name"]
    else:
        name = next((e["name"] for n in (reg["vault_name"], *asked) if n and (e := vault.met(n, reg["business_id"]))), "")
    if not name:
        R.move(reg["id"], "finishing", "stopped", WORDS["w_off"], words=WORDS["w_off"], outcome="closed")
    registration._mark(reg["id"], name=name, key=bool(row and row["way"] == "key"))


def _reads(row: dict, bid: str) -> bool:
    """Whether a business may use an access."""
    entry = db.q1("SELECT * FROM vault WHERE name=?", (row["name"],))
    return not entry or vault._in_scope(entry, bid)


def _overtaken(reg: dict, row: dict, over: dict) -> None:
    from . import registration
    site, key, over = reg["site"], row["way"] == "key", connections.get(over["id"]) or over
    scopes = list(dict.fromkeys([*(row["card"].get("scopes") or []), *(over["card"].get("scopes") or [])]))
    if not key:
        _unapproved(row, scopes)
    mine, rights = _mine(reg), [r for r in scopes if r in _rights(site)]
    said = words("f_overtaken_steps", site=site, name=_name(site)) if mine else \
        words("f_overtaken_key" if key else "f_overtaken", rights=", ".join(scopes))
    _keep(reg["id"], said=said, rights=rights or access(reg).get("rights") or [], **({} if key else {"past": _past(row)}))
    to = "waiting" if mine else "running" if registration._live(reg) else "ready"
    R.move(reg["id"], "finishing", to, said, evidence="", next_at=None)
    if key:
        connections.put(row["id"], card={**row["card"], "scopes": scopes})


def _asking(names: Iterable[str], bids: Iterable[str]) -> list[dict]:
    """The open requests of these businesses under one of these names."""
    names, bids = set(names), set(bids)
    return [t for t in db.q("SELECT * FROM tasks WHERE status='open' AND vault_name!='' AND list IN ('question','checklist') ORDER BY id")
            if t["business_id"] in bids and t["vault_name"] in names and _is_key(t)]


def _elsewhere(t: dict, site: str) -> bool:
    """A request names another website than `site`: a key of this one is no answer to it, whatever its name."""
    b = db.business(t["business_id"])
    at = _place(b, t, _want(t["id"])) if b else None
    return bool(at) and (known_site(at["site"]) != site and not O.belongs(at["url"], site) or O.shared(browser.host_of(at["url"]), site))


def _as_job(row: dict) -> dict:
    """An access, for _lacks and _missing, when no job stands for it: nothing was heard of any need in words."""
    return {"site": row["site"], "facts": {"access": {"need": ""}}}


def apart(t: dict, chosen: bool = False, broken: bool = False) -> dict:
    """The request as it stands now."""
    find = vault.kept if broken else vault.met
    entry = find(t["vault_name"], t["business_id"]) if t["status"] == "open" and t.get("vault_name") and _is_key(t) else None
    row = connections.of_name(entry["name"]) if entry else None
    if not row or vault.request_state(t) == "to replace" or (R.of_task(t["id"]) or {}).get("state") == "finishing":
        return t
    scopes, other = row["card"].get("scopes") or [], _elsewhere(t, row["site"])
    lack = [r for r in _want(t["id"]).get("rights") or [] if r in _rights(row["site"]) and r not in scopes]
    if other and chosen or not other and not lack:
        return t
    _rename(t, "" if other else _missing(_as_job(row), t, scopes))
    return db.q1("SELECT * FROM tasks WHERE id=?", (t["id"],)) or t


def short(entry: str, bid: str, name: str) -> str:
    """What an open request of a business for NAME asks for that the access under the Vault's ENTRY has not, in words; '' when it has all of it, or when the entry is no access."""
    row = connections.of_name(entry) if connections.offered() else None
    scopes = (row or {}).get("card", {}).get("scopes") or []
    for t in _asking([name], [bid]) if row else ():
        if lack := [r for r in _want(t["id"]).get("rights") or [] if r in _rights(row["site"]) and r not in scopes]:
            return _rights_text(row["site"], lack)
    return ""


def _set_aside(reg: dict, row: dict, over: dict | None) -> set[str]:
    """A request that asks for a right this access did not get is not answered by it: it leaves the job, under a name of its own when the entry will have its name, and the next pass looks at it alone."""
    from . import registration
    scopes, served = row["card"].get("scopes") or [], registration._tasks(reg)
    entry = db.q1("SELECT * FROM vault WHERE name=?", (over["name"],)) if over else None
    has = {over["name"], *vault.aliases_of(entry)} if over else set()
    ours = {reg["vault_name"], *has}
    names, readers = ours | {t["vault_name"] for t in served}, {reg["business_id"], *connections._readers(entry)}
    others = [t for t in _asking(names, readers) if t["id"] not in reg["tasks"]]
    away = {t["id"] for t in others if over and _elsewhere(t, reg["site"])}
    taken = {t["vault_name"] for t in others if t["id"] in away} - has
    rows = {t["id"]: t for t in [*served, *others]}
    short = {i: t for i, t in rows.items() if t["status"] == "open" and t["vault_name"] and _is_key(t) and
             (i in away or _lacks(reg, t, scopes))}
    ours |= {t["vault_name"] for t in served if t["status"] == "open" and t["vault_name"] and t["id"] not in short}
    for t in short.values():
        if t["vault_name"] in ours - taken:
            _rename(t, "" if t["id"] in away else _missing(reg, t, scopes))
    if short:
        R.put(reg["id"], tasks=[i for i in reg["tasks"] if i not in short])
    return taken


def _missing(reg: dict, t: dict, scopes: Iterable[str]) -> str:
    """What a request asks for beyond what its job got, in words for the member."""
    want = _want(t["id"])
    if lack := [r for r in want.get("rights") or [] if r in _rights(reg["site"]) and r not in scopes]:
        return _rights_text(reg["site"], lack)
    need = access(reg)["need"]
    return "; ".join(x for x in str(want.get("need") or "").split("; ") if x not in need) or str(want.get("need") or "")


def _rename(t: dict, need: str) -> None:
    """A request asks for an entry of another name from now on, and for the `need` that is left (its title, its text and its link to the Vault say so)."""
    from . import registration
    old, n = t["vault_name"], 1
    new = registration._free(f"{old}-more")
    while db.q1("SELECT 1 FROM tasks WHERE vault_name=? AND status='open'", (new,)):
        n += 1
        new = registration._free(f"{old}-more-{n}")
    links = [{**x, "url": vault.link(new, vault._task_kind(t) or "api_key", t["business_id"], t["id"], vault.is_replace(t))}
             if str(x.get("url") or "").startswith("#/vault?") else x for x in db.jload(t["links"], []) or []]
    say = lambda text: str(text or "").replace(f"“{old}”", f"“{new}”")
    why, body = _why(t), str(t["body"] or "")
    if need:
        site = known_site((_want(t["id"]) or {}).get("site") or "")
        body = f"{words('t_more', site=site, need=need)}\n\n{body.replace(why, '', 1).strip() if why else body}".strip()
    db.x("UPDATE tasks SET vault_name=?, title=?, body=?, links=?, updated_at=? WHERE id=? AND status='open'",
         (new, say(t["title"]), say(body), db.jdump(links), time.time(), t["id"]))
    if (work := R.of_task(t["id"], ended=False)) and work["vault_name"] == old and work["state"] != "finishing":
        R.put(work["id"], vault_name=new)
    events.state(t["business_id"], "tasks")


def _f_requests(reg: dict, b: dict, fin: dict) -> None:
    from . import registration
    met = registration._fulfil(reg, fin["name"]) if fin["name"] else []
    registration._mark(reg["id"], answered=any(m["list"] == "question" for m in met) or
                       any(t["status"] == "answered" for t in registration._tasks(reg)))


def _f_tasks(reg: dict, b: dict, fin: dict) -> None:
    """The app's own task is done."""
    from . import registration
    if not fin["name"]:
        return
    if cid := access(reg).get("over"):
        _close_own(cid, "done", closing(reg, fin["name"]))
    for t in registration._tasks(reg):
        if t["status"] == "open" and t.get("vault_name") and _is_key(t):
            registration._append(t, words("t_other", site=reg["site"], name=fin["name"], asked=t["vault_name"]))
    events.state(reg["business_id"], "tasks")
    events.state(reg["business_id"], "checklist")


def _f_tell(reg: dict, b: dict, fin: dict) -> None:
    from . import registration
    if not fin["name"] or fin.get("answered") or b.get("status") == "archived":
        return
    again = bool(access(reg).get("repair"))
    text = words("tell_untried" if access(reg).get("untried") else "tell_again" if again else "tell", site=reg["site"], name=fin["name"])
    if registration._resume(reg, text) or again:
        return
    registration.wake(reg, b, text)


def closing(reg: dict, name: str) -> str:
    """What a task closed by the job says."""
    return words("t_untried" if access(reg).get("untried") else "t_done_again" if access(reg).get("repair") else "t_done",
                 site=reg["site"], name=name)


def done_words(reg: dict, name: str) -> str:
    """The bell's line of a finished job."""
    return words("n_untried" if access(reg).get("untried") else "n_again" if access(reg).get("repair") else "n_done",
                 site=reg["site"], name=name)


def ended(reg: dict) -> None:
    """The job is over (registration.end, complete): the member's no, a repair counted once, its task's text."""
    reg = R.get(reg["id"])
    if not R.is_access(reg) or not reg["ended_at"] or access(reg).get("counted"):
        return
    acc, bid, site = access(reg), reg["business_id"], reg["site"]
    row, over, repair = connections.of_job(reg), over_of(reg), acc.get("repair")
    if reg["state"] == "stopped" and reg["outcome"] in ("stopped", "mine") and db.business(bid):
        said = _answers(bid, site)[0]
        if not said or said["at"] <= reg["ended_at"]:
            allow("no", site=site, bid=bid)
    for g in db.q("SELECT id FROM registration_grants WHERE reg_id=? AND used_at IS NULL", (reg["id"],)):
        connections.end_grant(g["id"])
    count = ""
    if repair and not _mine(reg) and reg["state"] in ("done", "failed"):
        near = [r for r in R.rows("goal='access' AND state IN ('done','failed') AND id!=? AND ended_at>? AND ended_at<=?",
                                  (reg["id"], reg["ended_at"] - REPAIRS_DAYS_S, reg["ended_at"]))
                if (access(r).get("repair") or {}).get("id") == repair["id"]]
        count = "repairs+1" if reg["state"] == "failed" or near else "0"
    with connections._tx() as conn:
        facts = db.jload(conn.execute("SELECT facts FROM registrations WHERE id=?", (reg["id"],)).fetchone()[0], {}) or {}
        if (facts.get("access") or {}).get("counted"):
            return
        facts["access"] = {**(facts.get("access") or {}), "counted": True}
        conn.execute("UPDATE registrations SET facts=? WHERE id=?", (json.dumps(facts, ensure_ascii=False), reg["id"]))
        if count:
            conn.execute(f"UPDATE registration_connections SET repairs={count}, updated_at=? WHERE id=?", (time.time(), repair["id"]))
    if row and row["state"] == "new" and reg["state"] == "stopped":
        connections.wipe(row["id"])
    over = connections.get(over["id"]) if over else None
    if repair and over and over["state"] in ("ok", "broken") and reg["state"] != "done":
        if _due(over):
            _tell_task(over)
        else:
            _close_own(over["id"], "dismissed", WORDS["t_healed"])
            if reg["state"] == "failed":
                db.notify(bid, "warning", words("n_failed", site=site, why=reg["words"]), task_id=reg["task_id"])
    elif reg["state"] == "failed":
        db.notify(bid, "warning", words("n_failed", site=site, why=reg["words"]), task_id=reg["task_id"])
    kick(bid)


def _access_gone(reg: dict) -> bool:
    """An open job on a copy whose access is over ends (True)."""
    from . import registration
    acc = access(reg)
    if not acc.get("over") or reg["ended_at"] or reg["state"] == "finishing":
        return False
    over = over_of(reg)
    if over and over["state"] != "off":
        return False
    if over:
        disconnected(over, [])
    else:
        _keep(reg["id"], moved=True)
        registration.end(reg, "stopped", WORDS["w_off"], "closed")
    return True


def reread(reg: dict) -> bool:
    """registration._reread of an access job: the request it is for, or its own task, closed by somebody else ends it."""
    from . import registration
    if _access_gone(reg):
        return True
    bid, rows = reg["business_id"], {t["id"]: t for t in registration._tasks(reg)}
    for t in rows.values():
        t.update(apart(t))
        if t["status"] == "open" and t.get("vault_name") and vault.met(t["vault_name"], bid) and registration._meets(reg, t["vault_name"]):
            t.update(db.q1("SELECT * FROM tasks WHERE id=?", (t["id"],)) or {})
    reg = R.get(reg["id"])
    opened = [i for i in reg["tasks"] if (rows.get(i) or {}).get("status") == "open"]
    shut = [i for i in reg["tasks"] if i not in opened]
    if not shut:
        return False
    mine = [i for i in opened if asks_this(reg, rows[i])]
    own = next((rows[i] for i in shut if i in rows and str(rows[i].get("ref") or "").startswith(TASK_REF)), None)
    if own and not _by_member(own):
        _keep(reg["id"], moved=True)
        over = over_of(reg)
        registration.end(reg, "stopped", WORDS["w_healed"] if over and over["state"] == "ok" else registration.WORDS["w_over"], "closed")
        return True
    if own:
        registration.end(reg, "stopped", words_for(reg)("w_task_done" if own["status"] == "done" else "w_task_away"), "stopped")
        return True
    beside = [i for i in opened if _is_key(rows[i])]
    if not mine and beside:
        R.put(reg["id"], vault_name=rows[beside[0]]["vault_name"], task_id=beside[0], tasks=opened)
        return False
    if not mine:
        saved = any(vault.met((rows.get(i) or {}).get("vault_name") or "", bid) for i in shut if asks_this(reg, rows.get(i) or {}))
        done = any((rows.get(i) or {}).get("status") == "done" for i in shut)
        why = words_for(reg)("w_vault" if saved else "w_task_done" if done else "w_task_away" if any(i in rows for i in shut)
                             else "w_task_gone")
        registration.end(reg, "stopped", why, "closed")
        return True
    with registration._lock:
        R.put(reg["id"], tasks=opened, task_id=reg["task_id"] if reg["task_id"] in opened else mine[0])
    return False


def _by_member(own: dict) -> bool:
    """Whether it was the member who closed the app's own task."""
    return own["status"] == "answered" or not own["answer"] and not own["answered_by"]


def asks_this(reg: dict, t: dict, kind: str = "") -> bool:
    """Whether a task asks for what this job brings: the request it was started for, or the app's own task about the access."""
    if str(t.get("ref") or "").startswith(TASK_REF):
        return True
    if not t.get("vault_name") or t["vault_name"] != reg["vault_name"]:
        return False
    return (kind or vault._task_kind(t)) in ("", "api_key")


def forget_business(b: dict) -> None:
    db.x("DELETE FROM registration_allows WHERE business_id=?", (b["id"],))
    db.x("DELETE FROM registration_wants WHERE task_id IN (SELECT id FROM tasks WHERE business_id=?)", (b["id"],))


def review(now: float, apply: bool = True) -> list[dict]:
    """[{check, problem, evidence, fix, applied}]: a task about an access that works or is gone (reconcile)."""
    out = []
    for t in db.q("SELECT * FROM tasks WHERE status='open' AND ref LIKE ?", (f"{TASK_REF}%",)):
        row = of_ref(t)
        if row and _due(row) or R.of_task(t["id"]):
            continue
        if apply:
            _close_own(t["ref"][len(TASK_REF):], "dismissed", WORDS["t_healed" if row and row["state"] == "ok" else "t_off"])
        out.append({"check": "connection_task", "problem": "A task about an access that needs nothing", "evidence": f"task #{t['id']}",
                    "fix": "closed", "applied": apply})
    if apply:
        db.x("DELETE FROM registration_wants WHERE task_id NOT IN (SELECT id FROM tasks)")
    return out



def _line(reg: dict, standing: list[dict], q: dict | None, held: dict | None) -> tuple[str, str]:
    """(tone, the one line) of its state."""
    from . import registration
    site, state, facts, acc = reg["site"], reg["state"], reg["facts"], access(reg)
    w = lambda k, **kw: words(k, site=site, name=_name(site), **kw)
    if state == "ready":
        if held:
            return "wait", held["words"]
        wait = facts.get("wait") or {}
        if wait.get("words") and not registration._live(reg):
            return "wait", wait["words"]
        return ("wait", w("l_again")) if not registration._live(reg) and (reg["next_at"] or 0) > time.time() else ("run", w("l_starting"))
    if state == "waiting" and _mine(reg):
        if step := _step(reg):
            return "you", w("e_no_back" if step == "address" else f"l_yours_{step}")
        return ("wait", w("l_down")) if time.time() < float(acc.get("again_at") or 0) else ("run", w("l_proving"))
    if state in ("running", "waiting") and standing:
        return "you", w("l_needs", what=", ".join(dict.fromkeys(s["label"] for s in standing)))
    if state in ("running", "waiting"):
        return "run", w("l_looking" if state == "running" else "l_goes_on")
    if state == "member":
        if not q:
            return "run", w("l_back")
        kind = (facts.get("member") or {}).get("kind") or "other"
        key = {"browser_session": "l_session", "browser_handoff": f"l_{kind}"}.get(q["category"], "l_question")
        return "you", w(key if key in WORDS or key in registration.WORDS else "l_other")
    if state == "review":
        days = max(1, round((float(reg["review_until"] or 0) - time.time()) / 86400))
        return "wait", w("l_waits_site", days=days) if days > 1 else w("l_review_one")
    if state == "finishing":
        return "run", w("l_finishing")
    if state == "done":
        fin = facts.get("finish") or {}
        key = "l_done_again" if acc.get("repair") else "l_done_key" if fin.get("key") else "l_done"
        return "ok", words(key, site=site, name=fin.get("name") or "")
    if state == "failed":
        return "bad", f"{w('l_failed')}. {reg['words']}".rstrip(". ")
    return "wait", reg["words"] or w("l_stopped")


def view(reg: dict, *, member: bool, task: dict | None = None) -> dict:
    """The job's card (registration.view's keys)."""
    from . import registration as G
    from . import browser_session, registration_mail
    site, name, acc, is_open = reg["site"], _name(reg["site"]), access(reg), not reg["ended_at"]
    base = {"id": reg["id"], "site": site, "goal": "access", "state": reg["state"]}
    if not member:
        return {**base, "tone": "run" if is_open else "wait", "line": words("guest" if is_open else "guest_over", site=site)}
    standing = (G._standing(reg) or []) if reg["state"] in ("waiting", "running") else []
    code = G._quietly(reg, "the code box", registration_mail.code_box, reg) if is_open and not _mine(reg) else None
    q = G._asked(reg) if reg["state"] == "member" else None
    held = G._quietly(reg, "why its robot waits", G._held, reg) if reg["state"] == "ready" else None
    tone, line = _line(reg, standing, q, held)
    notes, acts = [], []
    out = {**base, "tone": tone, "line": line, "notes": notes, "actions": acts, "code": code, "questions": None, "agree": None,
           "values": None, "letters": [], "words": G._page_words()}
    live = f"#/b/{reg['business_id']}/browser"
    own = lambda op, key, **more: _button(op, key, f"registrations/{reg['id']}/{op}", **more)
    if is_open and _mine(reg):
        _member_steps(reg, out)
    elif standing:
        first = standing[0]
        if first.get("href") and not (code and code.get("ready")):
            acts.append({"op": "need", "label": first["button"], "tip": first.get("tip") or first["label"], "main": True,
                         "href": first["href"]})
    elif q:
        if q["category"] == "browser_session":
            a = browser_session.action(q)
            acts += [{"op": "session", "label": a["label"], "tip": a["tip"], "main": True, "href": a["url"]}, *G._could_not(q)]
        elif q["category"] == "browser_handoff":
            acts += [G._act(reg, "live", href=live, main=True), *G._could_not(q)]
        else:
            acts.append(G._act(reg, "answer", href=f"#/b/{reg['business_id']}/tasks?q={q['id']}", main=True))
        if why := (reg["facts"].get("member") or {}).get("why"):
            notes.append(G._note(G.words("says", text=why)))
    elif reg["state"] == "review":
        notes.append(G._note(WORDS["review_note"]))
        if reg["evidence"]:
            notes.append(G._note(G.words("says", text=reg["evidence"])))
    if reg["state"] == "running":
        acts.append(G._act(reg, "watch", href=live, quiet=True))
    wait = reg["facts"].get("wait") or {}
    if reg["state"] == "ready" and not G._live(reg):
        if wait.get("href"):
            acts.append({"op": "wait", "label": wait.get("button") or wait["words"], "tip": wait["words"], "main": True,
                         "href": wait["href"]})
        if wait.get("key") in G.START_HELPS:
            acts.append(G._act(reg, "start", quiet=True))
    elif held and held.get("href"):
        acts.append({"op": "wait", "label": held["button"], "tip": held["words"], "main": True, "href": held["href"]})
    if is_open and reg["state"] != "finishing":
        mine, again = _mine(reg), bool(acc.get("repair"))
        acts.append(own("stop", "a_stop_steps", quiet=True) if mine else own("stop", "a_stop", confirm=words("c_stop", site=site)))
        end = "mine_again" if again else "mine_steps" if mine else "mine"
        acts.append(own("mine", f"a_{end}", quiet=True, confirm=words(f"c_{end}", site=site)))
    if reg["state"] == "failed" and connections.offered() and _retries(reg, (task or {}).get("id")):
        acts.append(own("again", "a_again", main=True))
    if is_open and acc.get("need") and not _mine(reg):
        notes.append(G._note(words("needs", need=acc["need"])))
    if is_open and task and task["id"] != reg["task_id"]:
        notes.insert(0, G._note(words("joined_steps" if _mine(reg) else "joined", site=site, task=reg["task_id"])))
    for a in reg["accepted"]:
        notes.append(G._note(G.words("agreed", what=a.get("label") or ""), a.get("links") or []))
    return out


def plan_words(ui: dict) -> dict:
    if not connections.offered():
        return ui
    return {**ui, "section_tips": {**ui["section_tips"], "agent": WORDS["tip_agent"]}}


def card_wait(reg: dict) -> str:
    """What the job's own task waits for when that is a step of the member on its card ('' : the agent; registration.card_waits)."""
    return "account_access" if reg["state"] == "waiting" and _mine(reg) and _step(reg) else ""


def _member_steps(reg: dict, out: dict) -> None:
    """The step that is due for the member who does them: what to do there in the site's own words, the form, the button."""
    from . import registration as G
    from . import own_address
    site, acc, own = reg["site"], access(reg), O.cards().get(reg["site"]) or {}
    name, step, conn, notes = _name(site), _step(reg), connections.of_job(reg), out["notes"]
    if said := _readable(acc.get("said") or ""):
        notes.append(G._note(said))
    if step == "form":
        field, back_name = OWN_WORDS.get(site, (WORDS["v_label"], words("f_back_name", name=name)))
        page = own.get("portal") or f"https://{site}/"
        hints, at = own.get("hints") or {}, {"portal": page, "apps": own.get("apps") or page}
        for x in own.get("steps") or ():
            notes.append(G._note(x["text"], [{"title": WORDS["steps_1_link"], "url": at[x["page"]]}] if x.get("page") else []))
        out["values"] = {"first": True, "intro": words("v_intro", name=name),
                         "items": [{"label": field, "value": (conn or {}).get("back") or own_address.back()}]}
        items = [{"key": "client_id", "label": own.get("app_id") or WORDS["f_id"], "kind": "text", "secret": False, "required": True,
                  "max": ID_MAX},
                 {"key": "client_secret", "label": own.get("app_secret") or WORDS["f_secret"], "kind": "text", "secret": True,
                  "required": True, "max": SECRET_MAX}]
        if own.get("redirect_name"):
            items.append({"key": "redirect_name", "label": back_name, "kind": "text", "secret": False, "required": True, "max": ID_MAX})
        for i in items:
            if hints.get(i["key"]):
                i["hint"] = hints[i["key"]]
        rights = _rights_text(site, acc.get("rights") or [])
        out["agree"] = {"path": f"registrations/{reg['id']}/app_keys", "stamp": _stamp(reg, "form"),
                        "intro": words("form_intro", name=name), "note": words("form_note", rights=rights) if rights else "",
                        "items": items, "ok": WORDS["form_ok"]}
    elif step == "allow":
        notes.append(G._note(words("steps_allow", name=name)))
        notes.append(G._note(WORDS["steps_paste"]))
        out["actions"].append(_button("allow", "a_allow", f"registrations/{reg['id']}/allow", main=True, opens=True, kw={"name": name}))
        out["actions"].append(_button("keys", "a_keys", f"registrations/{reg['id']}/app_keys", quiet=True) | {"body": {"again": True}})
        out["agree"] = {"path": f"registrations/{reg['id']}/answered", "stamp": _stamp(reg, "allow"), "intro": WORDS["address_intro"],
                        "note": "", "ok": WORDS["address_ok"],
                        "items": [{"key": "address", "label": WORDS["address_label"], "kind": "text", "secret": False, "required": True,
                                   "max": ADDRESS_MAX}]}


def _stamp(reg: dict, step: str) -> str:
    return _sha([reg["id"], step, access(reg).get("rights") or []])



OPS = ("stop", "mine", "start", "again", "code", "ready_for_code")


def _begun(reg: dict, tid: int) -> dict:
    """What the page says about the job that a click on task `tid` began or found."""
    if _mine(reg):
        said = WORDS["s_begin_steps"]
    elif reg["task_id"] != tid:
        said = words("s_joined", site=reg["site"])
    elif why := (reg["facts"].get("wait") or {}).get("words"):
        said = words("s_begin_wait", why=why)
    else:
        said = WORDS["s_begin"]
    return {"said": said, "registration": view(reg, member=True)}


def stop(reg: dict, *, mine: bool = False) -> dict:
    """The member ends the job."""
    from . import registration
    if reg["state"] == "finishing":
        raise R.Refused(WORDS["e_finishing"])
    row = over_of(reg)
    if mine and access(reg).get("repair") and row and row["state"] in ("ok", "broken") and not reg["ended_at"]:
        return own_key(row)
    steps = _mine(reg)
    why = WORDS["w_mine"] if mine else WORDS["w_put_off"] if steps else registration.WORDS["w_stopped"]
    if not registration.end(reg, "stopped", why, "mine" if mine else "stopped"):
        raise R.Refused(words("e_over"))
    return {"said": words_for(reg)("s_mine", button=vault.ACTION_LABEL) if mine else WORDS["a_stop_steps"][1] if steps else WORDS["s_stopped"]}


def again(reg: dict, who: str) -> dict:
    from . import registration
    if reg["state"] == "stopped":
        raise R.Refused(WORDS["e_again"])
    if reg["state"] != "failed" or access(reg).get("repair"):
        raise R.Refused(words("e_state"))
    b = db.business(reg["business_id"])
    t = _retries(reg) or next((t for t in registration._tasks(reg) if t["status"] == "open" and _is_key(t)), None)
    if not b or not t:
        raise R.Refused(words("e_task"))
    a = _about(b, t)
    if a:
        _stand(b["id"], a, _jobs())
        if not _tries_again(reg, a):
            raise R.Refused(WORDS["e_more" if allowed(b["id"], reg["site"]) == "yes" else "e_changed"])
        _say_yes(b["id"], reg["site"], "site", who, _named(a))
    row = begin(b, t, by=who)
    return {"said": (row["facts"].get("wait") or {}).get("words") or WORDS["s_begin_steps" if _mine(row) else "s_again"]}


def guards(t: dict) -> bool:
    if not connections.offered():
        return False
    return str(t.get("ref") or "").startswith(TASK_REF) or R.is_access(R.of_task(t["id"]))


def task_closed(t: dict, op: str) -> None:
    """The app's own task closed by the member while no job was open: their no, as a Stop is."""
    if op == "reopen" and of_ref(t):
        db.x("UPDATE tasks SET answer=NULL, answered_by=NULL WHERE id=?", (t["id"],))
    if op in ("done", "dismiss") and connections.offered() and (row := of_ref(t)) and row["state"] in ("ok", "broken") and \
            not R.of_task(t["id"], ended=False) and _by_member(db.q1("SELECT * FROM tasks WHERE id=?", (t["id"],)) or t):
        allow("no", site=row["site"], bid=row["business_id"])



def _owner(request: Any) -> str:
    from . import caller
    if why := connections.owner_refusal(request):
        raise HTTPException(403, why)
    return caller.of(request)["label"]


def _click(fn: Callable[[], dict]) -> JSONResponse:
    try:
        got = fn()
    except R.Refused as e:
        if e.fields:
            raise HTTPException(422, {"errors": [str(e)], "fields": e.fields}) from None
        raise HTTPException(409, str(e)) from None
    return JSONResponse({"ok": True, "said": "", **got}, headers={"Cache-Control": "no-store"})


@router.post("/api/tasks/{tid}/connect", include_in_schema=False)
def connect_task(tid: int, request: Request, body: dict = Body(default={})):
    """The button of `offer`: the member's yes, and the job."""
    if not connections.offered():
        from . import app as _app
        return _app.task_op(tid, "connect", body, request)
    who = _owner(request)
    t = db.q1("SELECT * FROM tasks WHERE id=?", (tid,))
    b = db.business(t["business_id"]) if t and t["business_id"] else None
    if not b:
        raise HTTPException(404)

    def click() -> dict:
        got, op = offer(b, t) or {"actions": []}, {"mine": "own_key", "steps": "own_steps"}.get(str(body.get("how")), "connect")
        act = next((a for a in got["actions"] if a["op"] == op), None)
        if not act or body.get("sha") != act["body"]["sha"]:
            raise R.Refused(WORDS["e_changed"])
        row = of_ref(t)
        if op == "own_key":
            return own_key(row)
        steps = "member" if op == "own_steps" else "robot"
        scope = body.get("scope") if (act.get("ask") or {}).get("fields") else "site"
        a = None if row else _about(b, t)
        site = (row or a)["site"]
        if scope not in ("all", "site"):
            raise R.Refused(words("e_scope", site=site), {"scope": words("e_scope", site=site)})
        if row:
            return get_again(row, who, scope, steps)
        _stand(b["id"], a, _jobs())
        if steps == "member":
            _say_mine(b["id"], site)
        else:
            _say_yes(b["id"], site, scope, who, _named(a))
        return _begun(begin(b, t, by=who, steps=steps), tid)
    return _click(click)


def _reg(rid: int, step: str) -> dict:
    """The open job that waits for this step of the member's."""
    reg = R.get(rid)
    if not R.is_access(reg):
        from . import registration
        raise HTTPException(404, registration.WORDS["e_gone"])
    if reg["ended_at"] or reg["state"] != "waiting" or not _mine(reg) or _step(reg) != step:
        raise R.Refused(WORDS["e_state"])
    return reg


def _values(body: dict, items: list[dict]) -> dict[str, str]:
    """What a form of the card sent, each field checked; R.Refused names every one that is wrong."""
    raw, out, bad = body.get("values") if isinstance(body.get("values"), dict) else {}, {}, {}
    for i in items:
        v = str(raw.get(i["key"]) or "").strip()
        if not v:
            bad[i["key"]] = WORDS["f_missing"]
        elif len(v) > i["max"]:
            bad[i["key"]] = words("f_long", n=i["max"])
        elif re.search(r"\s", v) or not v.isprintable():
            bad[i["key"]] = WORDS["f_spaces"]
        out[i["key"]] = v
    if bad:
        raise R.Refused(next(iter(bad.values())), bad)
    return out


def _shown(rid: int) -> dict:
    return {"registration": view(R.get(rid), member=True)}


def _old(rid: int, op: str, request: Request, body: dict) -> Any:
    from . import registration
    return registration.registration_op(rid, op, request, body)


@router.post("/api/registrations/{rid}/app_keys", include_in_schema=False)
def app_keys(rid: int, request: Request, body: dict = Body(default={})):
    if not connections.offered():
        return _old(rid, "app_keys", request, body)
    _owner(request)

    def click() -> dict:
        from . import registration
        if body.get("again"):
            _reg(rid, "allow")
            _keep(rid, form=True)
            return {"said": WORDS["s_keys"], **_shown(rid)}
        reg = _reg(rid, "form")
        form = view(reg, member=True)["agree"]
        if body.get("stamp") != form["stamp"]:
            raise R.Refused(WORDS["e_form_changed"])
        got, own, acc = _values(body, form["items"]), O.cards().get(reg["site"]) or {}, access(reg)
        had = connections.of_job(reg)
        card = {**((had or {}).get("card") or own["card"]), **({"scopes": acc["rights"]} if acc.get("rights") else {}),
                **({"redirect_name": got["redirect_name"]} if got.get("redirect_name") else {})}
        row = connections.create(reg, card)
        connections.set_app(row["id"], got["client_id"], got["client_secret"])
        _keep(rid, form=None, said=None, again_at=None, downs=None)
        if _step(R.get(rid)):
            return {"said": words("s_form", name=_name(reg["site"])), **_shown(rid)}
        registration.go_on(R.get(rid), "the member entered the keys")
        return {"said": WORDS["s_form_done"], **_shown(rid)}
    return _click(click)


@router.post("/api/registrations/{rid}/allow", include_in_schema=False)
def allow_link(rid: int, request: Request, body: dict = Body(default={})):
    """The site's approval page for this very click: its address stands in this one answer and nowhere else."""
    if not connections.offered():
        return _old(rid, "allow", request, body)
    _owner(request)
    try:
        reg = _reg(rid, "allow")
        got = connections.grant(connections.of_job(reg)["id"], "member", reg_id=reg["id"])
    except R.Refused as e:
        raise HTTPException(409, str(e)) from None
    except O.Refused as e:
        raise HTTPException(409, words("e_no_back", name=_name(reg["site"])) if e.said == "no_back" else e.words) from None
    return JSONResponse({"ok": True, "open": got["url"]}, headers={"Cache-Control": "no-store"})


@router.post("/api/registrations/{rid}/answered", include_in_schema=False)
def answered(rid: int, request: Request, body: dict = Body(default={})):
    """The address of the page the member landed on, pasted: for a return page that did not open."""
    if not connections.offered():
        return _old(rid, "answered", request, body)
    _owner(request)

    def click() -> dict:
        reg = _reg(rid, "allow")
        name, row = _name(reg["site"]), connections.of_job(reg)
        form = view(reg, member=True)["agree"]
        if body.get("stamp") != form["stamp"]:
            raise R.Refused(WORDS["e_form_changed"])
        address = _values(body, form["items"])["address"]
        at, _, query = address.partition("#")[0].partition("?")
        if at != connections.back_of(row) or not (q := _query(query)):
            raise R.Refused(w := words("e_address", name=name, back=connections.back_of(row)), {"address": w})
        g = db.q1("SELECT id FROM registration_grants WHERE connection_id=? AND by='member' AND used_at IS NULL ORDER BY id DESC",
                  (row["id"],))
        got = connections.receive(q, "page", gid=g["id"]) if g else {"answer": "unknown"}
        if got["answer"] == "unknown":
            raise R.Refused(w := words("e_address_old", name=name), {"address": w})
        return {"said": got["words"], **_shown(rid)}
    return _click(click)


def _query(raw: str) -> dict | None:
    """An approval's answer as a site sends it; None when it is none (too long, or a value that may stand there once twice)."""
    if not raw or len(raw) > QUERY_MAX:
        return None
    try:
        got = urllib.parse.parse_qsl(raw, keep_blank_values=True, max_num_fields=60)
    except ValueError:
        return None
    if any(sum(k == n for k, _ in got) > 1 for n in ONCE):
        return None
    return dict(got) if any(k == "state" for k, _ in got) else None


_SCRIPT = "history.replaceState(null, '', location.pathname)"
_STYLE = "body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 24px;color:#222;background:#fff}"
_PAGE = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         f'<title>{WORDS["page_title"]}</title><script>{_SCRIPT}</script><style>{_STYLE}</style></head><body><p>{WORDS["page_text"]}</p>'
         f'<p><a href="../">{WORDS["page_link"]}</a></p></body></html>')
_SUM = lambda text: base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "Content-Security-Policy": f"default-src 'none'; script-src 'sha256-{_SUM(_SCRIPT)}'; style-src 'sha256-{_SUM(_STYLE)}'; "
                                       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"}


@router.api_route(CALLBACK, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
def callback(request: Request):
    """Where a site sends the member's browser after their Allow."""
    if not connections.offered() or request.method != "GET":
        raise HTTPException(404)
    ahead = " ".join(request.headers.get(h) or "" for h in ("sec-purpose", "purpose", "x-moz")).lower()
    if "prefetch" not in ahead and connections.owner_refusal(request, marked=False) is None and \
            (q := _query(request.scope.get("query_string", b"").decode("latin-1"))):
        connections.receive(q, "page")
    return HTMLResponse(_PAGE, headers=_HEADERS)
