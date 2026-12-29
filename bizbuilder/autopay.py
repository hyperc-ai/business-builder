from __future__ import annotations

import math
import re
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, member_tasks

router = APIRouter()

ROLE = "cart_pay"
POLICY_MARKETS = ("t5market",)
CONSENT_VERSION = 3
BROWSER_CONSENT_MIN = 2
SCOPE = ("login", "usual_terms", "pay_code", "size", "commit", "follow")
BROWSER_SCOPE = ("login", "usual_terms", "pay_code")
ATTEMPTS_MAX = 2
RETRY_S = 120
SITE_LESS_MAX = 3
HOLD_LEAD_S = 45 * 60
CLOSE_MARGIN_S = 120
TOLERANCE_USD, TOLERANCE_PCT = 1.0, 0.01
CATEGORY = "autopilot_consent"
LOGIN_NAME, CODE_NAME = "{m}-login", "{m}-checkout-code"
ALLOWED = ("browser", "vault_list", "trade_size", "trade_pay_check", "trade_commit", "done", "blocked", "progress",
           "whoami", "answers", "notes", "memory_show", "context")
_FUNDED_RE = re.compile(r"(\d+) order\(s\) funded")
_AMOUNT_RE = re.compile(r"Payment of ([\d,]+(?:\.\d+)?)")
_FEE_RE = re.compile(r"Includes the ([\d,]+(?:\.\d+)?) monthly participation fee")

DEFAULT_POLICIES = {
    "t5market": {"methods": ["code"], "name": "t5market", "login_path": "/login", "account_path": "/account",
                 "cart_path_re": r"^/carts/[^/]+/?$", "pay_path_re": r"^/carts/[^/]+/pay$", "code_param": "promocode",
                 "code_label": "PROMOCODE", "code_selector": "input[name=promocode]",
                 "login_user_selector": "input[name=email]", "login_pass_selector": "input[name=password]",
                 "pay_selector": "form.payform button",
                 "method_selector": "input[name=method][value=stripe]",
                 "success_text": "confirmed by PROMOCODE test payment. No money was charged."}}
MEMBER_PATHS = {"t5market": [r"/carts/[^/?#]+/pay", r"/checkout/[^/?#]+/pay", r"/cart/checkout", r"/cart/grant",
                             r"/exchange/buy", r"/console/(?:coins/buy|fee/pay|topup|payout)",
                             r"/console/agents/[^/?#]+/autonomy", r"/pay/[^/?#]+/complete",
                             r"/account/(?:terms|close|password|cards/remove)", r"/register"]}
_POLICY_KEYS = {"login_path", "account_path", "cart_path_re", "pay_path_re", "code_param", "code_label",
                "code_selector", "login_user_selector", "login_pass_selector", "pay_selector", "method_selector",
                "success_text"}

EXECUTE_LINE = ("THE APP'S PAY ROBOT PAYS (autopilot, the member's consent): propose WITHOUT `--checkout-url`, build "
                "the market's cart through its API with every line of the size in use (`hcb trade size --id N` → `lines`), read what the market sells of each, report both with "
                "`hcb trade cart --id N --size SIG --checkout-url URL --availability FILE`, then stop — never "
                "pay, never commit, never call the market's checkout API, add no pay or grant checklist item; the app "
                "pays it in the business's browser with the member's checkout code.")
AGENTS_LINE = ("- Payments (autopilot, the member's consent): the app's pay robot pays ready {market} carts in the "
               "business's browser with the member's checkout code — you build and report the cart (`hcb trade cart`) "
               "and stop: never pay, commit or call the checkout API, no pay or grant checklist items.")
ROBOT_PAYS = ("the app's pay robot then pays it in its browser with your checkout code (no money is charged) — or "
              "press “I'll pay this one myself”")
_REWORD = (
    (" — you pay the cart once it is ready, then press “I placed this order”.", " — {pays}."),
    (": ask a robot to build the market's cart once they can, then pay it and press “I placed this order”.",
     ": ask a robot to build the market's cart once they can — {pays}."),
    ("— open its checkout on the card.", "— the app's pay robot pays it in its browser with your checkout code (no money "
                                         "is charged); “I'll pay this one myself” on the card makes it yours."),
)
WORDS = {
    "autopilot_title": "Switch autopilot on?",
    "autopilot_ok": "I consent — switch on",
    "autopilot_tip": "Let the robot commit trades through the market's own flow, within this business's limits",
    "autopilot_text": "With autopilot ON the robot may **commit trades on your behalf** — only through the market's own "
                      "checkout/confirmation flow that you authorised on the market (for example t5market's "
                      "autonomous funding + execute grant), within this business's spending limits. It never enters "
                      "card numbers, never bypasses a 2FA/captcha, and never moves money between accounts. You can "
                      "switch it off at any time; every commit appears in the console and on the Portfolios tab.",
    "browser_text": "On {market} the robot may also **pay a portfolio's cart in this business's browser**: it logs in "
                    "on {host}'s own login page with your Vault login, checks the cart against the portfolio, types "
                    "your **checkout code** from the Vault (no money is charged) and presses Pay. Never a card, never "
                    "a new account, never new terms — on any doubt it stops and you pay. The first payment ties this "
                    "workspace's agent to that {market} account for good. Each portfolio's card offers “I'll pay this "
                    "one myself”.",
    "consent_title": "Let the robot pay {market} carts in its browser?",
    "consent_ok": "I consent — let it pay",
    "consent_tip": "The robot pays ready carts in its browser with your checkout code (no money is charged)",
    "said_allow": "Recorded: the robot pays ready {market} carts in its browser with your checkout code.",
    "said_off": "Recorded: the robot no longer pays carts in its browser — you pay them.",
    "settings_on": "The robot pays ready {market} carts in its browser with your checkout code (no money is "
                   "charged){limit} — you agreed {when}.",
    "settings_needs": "It still needs in the Vault: {what}.",
    "member_rung": "this business's browser runs on your own computer (Browser Link): the robot never pays there — it "
                   "prepares the {market} cart and hands you the page, and you pay in your own window",
    "settings_cannot": "You agreed {when} that the robot may pay {market} carts in its browser, but it does not here: "
                       "{why}. You pay them.",
    "settings_allow": "Let the robot pay in its browser…",
    "settings_allow_tip": "Asks for your consent first: the robot pays ready carts with your checkout code",
    "settings_stop": "Stop it paying in its browser",
    "settings_stop_tip": "You pay every cart yourself again (autopilot stays on)",
    "agent_refused": "Only the member lets the robot pay in its browser (Settings → Autopilot): {who} may stop it, "
                     "never start it — it is the member's money and their {market} account.",
    "no_autopilot": "Autopilot is OFF for “{name}”: switch it on first (it asks for this consent too).",
    "no_policy": "This business's market has no checkout the robot may pay with a code.",
    "need_login": "your {market} login (its e-mail as the username)",
    "need_login_site": "your {market} login with {host}'s address (“{name}” is saved without it — “Use it” in the "
                       "autopilot dialog)",
    "need_code": "your {market} checkout code",
    "fresh_event": "the member changed the {market} login or checkout code in the Vault after the pay robot's last "
                   "try: portfolio #{tid} gets {n} fresh tries",
    "one_card": "(the portfolio's own card asks it)",
    "fresh_item": "(the robot tries again: the Vault login or checkout code changed)",
    "item_login": "Add your {market} login to the Vault so the robot can pay (autopilot)",
    "item_code": "Add your {market} checkout code to the Vault so the robot can pay (autopilot)",
    "notify_needs": "“{name}”: portfolio #{tid}'s cart is ready, but the robot cannot pay it in its browser — the Vault "
                    "has no {what}. Add them with “Add them” on its card (the autopilot dialog), or pay it yourself.",
    "item_pay": "Pay portfolio #{tid} yourself — the robot could not pay it in its browser",
    "item_pay_body": "The robot tried {n} time{s} to pay portfolio #{tid} in its browser with your checkout code and "
                     "stopped: {why}. Nothing was paid by it. Pay it at its checkout link before its session closes, "
                     "then press “I placed this order”.",
    "item_terms": "{market} changed its terms — accept them on {host} so the robot can pay",
    "item_terms_body": "{market} shows a terms box on the pay form: new terms are yours to accept. Log in on {host} "
                       "and accept them there; the robot pays the next cart then (it never ticks a terms box).",
    "label_paying": "The robot is paying it now in its browser",
    "text_paying": "Do not pay it yourself: it pays with your checkout code (no money is charged) — watch it in the "
                   "Browser tab.",
    "link_paying": "Open checkout (the robot is paying it) ↗",
    "link_paying_tip": "The robot is paying this cart in its browser now — do not pay it yourself; press “I'll pay this "
                       "one myself” first if you want to.",
    "text_pays": "The app's pay robot pays it in its browser with your checkout code (autopilot) — no money is charged. "
                 "To pay it yourself, press “I'll pay this one myself”.",
    "text_waits": "The app's pay robot pays it as soon as robots may run again (now: {why}). If that takes too long, the "
                  "cart becomes yours to pay in time. To pay it yourself now, press “I'll pay this one myself”.",
    "stands_needs": "The robot cannot pay it: it still needs {what}.",
    "stands_over": "The robot does not pay it: it costs {total}, more than the {limit} you allowed.",
    "stands_risk": "The robot does not pay it: its size comes from your risk rules, and it is over the most a robot pays "
                   "without a budget from you.",
    "stands_unknown": "The robot does not pay it: the total cannot be checked against your budget.",
    "stands_held": "The robot does not pay it: it holds something you already have.",
    "stands_link": "The robot cannot pay it: it has no checkout link at {market}.",
    "stands_cart": "The robot cannot pay it: its cart is not ready, and no robot is working on it.",
    "stands_run": "The robot cannot pay it now: {why}.",
    "stands_member": "The robot does not pay it: this business's browser runs on your own computer, where you pay.",
    "text_stands": "{why} You can pay it yourself. Once you open the cart here, the robot leaves it to you.",
    "need_task": "Add your {market} {what} so autopilot can pay",
    "need_task_what": {"login": "login", "code": "checkout code"},
    "need_task_body": "Autopilot is on for “{name}”, but the robot cannot pay its carts: it still needs {what}.\n\n"
                      "Add them once and the robot pays the next carts by itself. The cart that waits now is paid by "
                      "the robot too, unless you opened it here or chose to pay it yourself. This task closes when they "
                      "are saved.\n\nIf you already paid a cart, press “I placed this order” on it before you add them.",
    "need_task_link": "Add them",
    "need_task_done": "The login or the code is still missing, so the robot cannot pay yet. Add them with the link on "
                      "this task: it closes by itself then. If you do not want to, put the task away.",
    "text_gave_up": "The robot could not pay it in its browser ({why}): pay it yourself at its checkout.",
    "text_mine": "You pay this one yourself (you chose “I'll pay this one myself”).",
    "text_opened": "You opened this cart to pay it, so the robot leaves it to you. If you did not pay it, you can let the "
                   "robot pay it.",
    "next_pays": "The app's pay robot pays it in its browser with your checkout code (no money is charged) — or press "
                 "“I'll pay this one myself”.",
    "next_opened": "Pay it at the market, then press “I placed this order”. You opened this cart here, so the robot leaves "
                   "it to you.",
    "next_paying": "The robot is paying it now in its browser with your checkout code — do not pay it yourself.",
    "pay_myself": {"label": "I'll pay this one myself",
                   "tip": "The robot does not pay this portfolio: you pay it at its checkout and press “I placed this "
                          "order”.",
                   "confirm": "Pay portfolio #{tid} yourself? The robot does not pay it in its browser{stop}."},
    "pay_myself_stop": " — the robot paying it now is stopped (if it already pressed Pay, the card asks you to check "
                       "the market's orders first)",
    "robot_pays": {"label": "Let the robot pay it",
                   "tip": "The app's pay robot pays it in its browser with your checkout code (no money is charged).",
                   "confirm": "Let the robot pay portfolio #{tid} in its browser with your checkout code (no money is "
                              "charged)?"},
    "said_pay_myself": "Recorded: you pay portfolio #{tid} yourself — the robot does not pay it.",
    "said_robot_pays": "Recorded: the robot pays portfolio #{tid} in its browser with your checkout code.",
    "not_robots": "Nothing was changed: portfolio #{tid} stays yours to pay. {why}",
    "not_robots_doubt": "It may be paid already: check your orders at the market first.",
    "not_robots_rules": "The robot does not pay it: your risk rules, its review or your own choice of the cart leave it "
                        "to you.",
    "not_robots_why": "The robot cannot pay it: {why}.",
    "open_paying": "Not opened: the robot is paying portfolio #{tid} now. To pay it yourself, press “I'll pay this one "
                   "myself” on its card.",
    "open_doubt": "Not opened: portfolio #{tid} may be paid already, or it is not waiting for a payment any more. Its "
                  "card says how it stands.",
    "paid": "Paid by the robot in its browser with your checkout code — no money was charged",
    "status_pays": {"proposed": "proposed — the app's pay robot pays it once its cart is ready",
                    "cart_ready": "cart ready — the app's pay robot pays it"},
    "checkout_tip": "Open the market's checkout in a new tab — the app's pay robot pays it in its browser with your "
                    "checkout code (no money is charged): to pay it yourself, press “I'll pay this one myself” first",
    "robot_ready": "{n} cart{s} the app's pay robot pays with your checkout code (no money is charged)",
    "link_pays": "Open checkout (the robot pays it) ↗",
    "commit_tip": "The app's pay robot pays and records this portfolio itself — press it only if you placed the order "
                  "yourself at the market (then press “I'll pay this one myself” first).",
    "commit_confirm": "The app's pay robot pays this portfolio in its browser: mark it placed only if you paid it "
                      "yourself (a pay robot at work on it is then stopped).",
    "notify_both": "“{name}”: you marked portfolio #{tid} placed while the robot's payment form for it had already gone "
                   "out — check the market's orders: it may be paid twice.",
    "notify_gave_up": "“{name}”: the robot could not pay portfolio #{tid} in its browser — pay it yourself (its card "
                      "on the Tasks tab opens it)",
    "notify_paid": "“{name}”: the robot paid portfolio #{tid} in its browser with your checkout code — no money was "
                   "charged (its card has the screenshot of the market's confirmation); its positions confirm later.",
    "paid_shot": "Screenshot of the confirmation",
    "kind_label": "A robot builds this market's cart through its API — under autopilot the robot pays it in its browser "
                  "with your checkout code (no money is charged)",
    "step_pays": "The app's pay robot pays it in its browser with your checkout code (no money is charged) — or press "
                 "“I'll pay this one myself”.",
    "step_paying": "The robot is paying it now in its browser — do not pay it yourself (watch it in the Browser tab).",
    "login_line": "The robot pays with the Vault login “{login}”{user} and the checkout code “{code}”",
    "login_missing": "Add your {market} login to the Vault so the robot can pay — autopilot",
    "code_missing": "Add your {market} checkout code to the Vault so the robot can pay — autopilot",
    "lock": "the app's pay robot is paying a portfolio in this business's browser now (one shared page): browser "
            "commands wait until it ends — do other work, or end with `hcb blocked --reason need_user`.",
}

SWITCH = {
    "title_off": "Switch autopilot on?",
    "title_review": "Let autopilot pay in the robot's browser?",
    "title_review_plain": "Autopilot — allow what the robot may do?",
    "title_on": "Autopilot — what the robot may do",
    "intro": "With autopilot ON the robot works every cycle without asking you again. This is the whole consent, given "
             "once — here. The robot may:",
    "scope": {
        "login": "log in on {host}'s own login page with your Vault login — never a new account, never the cart "
                 "page's register form",
        "usual_terms": "accept {market}'s usual purchase terms when it pays — never new terms: it stops then, and you "
                       "accept them on {host}",
        "pay_code": "pay ready carts in this business's browser with your checkout code from the Vault (no money is "
                    "charged) — never a card, never a balance",
        "size": "size each portfolio to fit the limit below (the app applies the best size within it)",
        "commit": "commit portfolios through the market's own checkout or confirmation flow you authorised on the "
                  "market",
        "follow": "follow the positions it placed and report them (the Positions tab)",
    },
    "scope_commit_pay": "commit the portfolios it paid — the app reads {market}'s confirmation and keeps its screenshot",
    "within": "All of it within the limit below.",
    "never": "It never enters card numbers, never bypasses a 2FA or a captcha and never moves money between accounts. "
             "Every commit appears in the console and on the Portfolios tab; each portfolio's card offers “I'll pay "
             "this one myself”, and you can switch autopilot off at any time.",
    "ties": "The first payment ties this workspace's agent to that {market} account for good.",
    "limit_title": "The limit",
    "limit_before": "At most $",
    "limit_after": "per portfolio",
    "limit_from_budget": "Your portfolio budget — the robot never pays or commits a portfolio over it.",
    "limit_from_consent": "The limit you gave when you switched autopilot on — saved as your portfolio budget.",
    "limit_from_desc": "From your description's budget per cycle (“{text}”) — saved as your portfolio budget.",
    "limit_required": "Required here: the robot pays carts itself — the most one portfolio may cost. Saved as your "
                      "portfolio budget.",
    "limit_optional": "Optional — saved as your portfolio budget (Portfolios tab); left empty, there is no budget.",
    "limit_clear": "Left empty, there is no portfolio budget.",
    "limit_missing": "The limit: say the most one portfolio may cost, in dollars — the robot pays {market} carts "
                     "itself.",
    "limit_invalid": "The limit: a number of dollars above 0 (e.g. 500), at most {max}.",
    "needs_title": "What it needs — checked now",
    "need_login": "Your {market} login (its e-mail as the username)",
    "need_code": "Your {market} checkout code",
    "saved_login": "saved as “{name}” ({user})",
    "saved_code": "saved as “{name}”",
    "incomplete": "“{name}” has no {what} yet — save it again here",
    "missing": "not in the Vault yet — save it here",
    "site_less": "“{name}” ({user}) is saved without {host}'s address, so the robot does not use it yet",
    "use_label": "Use “{name}” for {host}",
    "use_tip": "Saves {site} as the address of your Vault login “{name}” — the robot then logs in with it on {host}'s "
               "own login page. Nothing else about it changes, and no value is shown.",
    "use_or": "Or save another login here:",
    "use_said": "“{name}” now has {host}'s address: the robot logs in with it to pay {market} carts.",
    "use_unknown": "“{name}” is not a {market} login without an address that this business may use — edit it on the "
                   "Vault page (Passwords & Keys).",
    "use_agent_refused": "Only the member gives a Vault login its address (the autopilot dialog or the Vault page): "
                         "{who} never handles credentials.",
    "field_user": "E-mail (the username)",
    "field_pass": "Password",
    "field_code": "Checkout code",
    "save": "Save to the Vault",
    "save_tip": "Saved encrypted on this machine for this business — typed only on {host}; the value is never shown "
                "again (the Vault page lists the entry)",
    "without": "Without them the robot prepares the carts and you pay them until they are added — nothing asks you "
               "about it later (the portfolio's card says what is missing).",
    "all_set": "All set: the robot logs in and pays ready carts itself.",
    "cannot": "This install cannot pay in the browser yet ({why}): you pay the carts — the rest applies.",
    "ok_off": "Switch autopilot on",
    "ok_review": "Allow — autopilot stays on",
    "ok_on": "Save",
    "ok_tip": "Records all of it as your consent, once — nothing asks you again along the way",
    "cancel_tip": "Close this — nothing changes",
    "said_on": "Autopilot is on{limit}: the robot asks you nothing more about paying, sizing or committing.",
    "said_needs": "Autopilot is on{limit}. Until the Vault holds {what}, the robot prepares the carts and you pay them.",
    "said_limit": " — at most {limit} per portfolio",
    "scope_changed": "The autopilot dialog changed since you opened it — open it again and read what it says now.",
    "agent_refused": "Only the member gives autopilot's consent (the dialog on the business's page): {who} may switch "
                     "autopilot off, never consent for them.",
    "settings_review": "Autopilot is on, but the robot may not pay in its browser yet",
    "settings_plain": "Autopilot: the robot sizes, commits and follows portfolios{limit} — you agreed {when}.",
    "review_label": "Review and allow",
    "review_tip": "Shows everything autopilot lets the robot do, the limit and what it needs — one click allows it",
    "change_label": "Review or change…",
    "change_tip": "Shows the consent you gave — change the limit, or save what the Vault still lacks",
    "card_review": "Autopilot is on, but the robot may not pay in its browser yet",
    "card_needs": "Missing in the Vault for the robot to pay it: {what}",
    "add_label": "Add them",
    "add_tip": "Opens the autopilot dialog: save them there — the robot then pays ready carts itself",
    "retired": "(asked in the autopilot dialog now)",
}
ROBOT_SCOPE = {
    "login": "log in on {host}'s own login page with the Vault login (the app's pay robot)",
    "usual_terms": "accept {market}'s usual purchase terms by paying (never new terms: a terms box stops it)",
    "pay_code": "pay ready carts in the business's browser with the member's checkout code (the app's pay robot; no "
                "money is charged)",
    "size": "size portfolios within the limit (the app applies the best size within it)",
    "commit": "commit portfolios through the market's own flow (`hcb trade commit ID --size SIG`)",
    "follow": "follow the placed positions (monitors, `hcb position upsert`)",
}
ROBOT_RULE = ("Never ask the member for permission to pay, size, commit or follow — act within it (`hcb ask` refuses "
              "such a question). Outside it (over the limit, new terms, a card form): stop and report with `hcb "
              "blocked --reason need_user --explain '…'`. A missing Vault login or checkout code is no reason to stop "
              "or ask: build and report the cart — the member pays it until they add them (their card says so).")
ASK_REFUSED = ("Not asked — autopilot is ON for “{name}” and the member already consented ({when}): {scope}, within "
               "{limit}. This question is about {what}: never ask them for permission to pay, size, "
               "commit or follow — act within the consent (`hcb whoami` → autopilot_consent). Outside it (over the "
               "limit, new terms, a card form): stop and report with `hcb blocked --reason need_user --explain '…'` — "
               "never `hcb ask`.")
VAULT_ASK_REFUSED = ("Not requested — autopilot is ON for “{name}” with the member's consent: they add their {market} "
                     "login and checkout code in the autopilot dialog (their portfolio's card says what is missing). "
                     "Never ask or file a request for them: build and report the cart — the member pays it until they "
                     "add them.")



def _entry(b: dict) -> dict:
    from . import shadow
    try:
        return shadow._market_entry(b) or {}
    except Exception:
        return {}


def site(b: dict, entry: dict | None = None) -> str:
    """The market's site: t5market's is `config.T5MARKET_URL` (HCB_T5MARKET_URL — a loopback copy for a test); any other market's the catalogue's `execution.url`."""
    if b.get("market_id") == "t5market":
        return config.T5MARKET_URL.rstrip("/")
    ex = (entry if entry is not None else _entry(b)).get("execution") or {}
    u = str(ex.get("url") or "") if isinstance(ex, dict) else ""
    return u.rstrip("/") if re.match(r"^https?://", u, re.I) else ""


def policy(b: dict) -> dict | None:
    from . import appstore
    mid = str(b.get("market_id") or "")
    if mid not in POLICY_MARKETS or mid.startswith(("community-", "byom-")):
        return None
    entry = _entry(b)
    if not appstore.is_registry(entry) or str(entry.get("id") or mid) != mid:
        return None
    pol = dict(DEFAULT_POLICIES.get(mid) or {})
    ex = entry.get("execution") if isinstance(entry.get("execution"), dict) else {}
    hub = ex.get("browser_pay") if isinstance(ex.get("browser_pay"), dict) else None
    if hub:
        if hub.get("methods") is not None and list(hub.get("methods") or []) != ["code"]:
            return None
        for k in _POLICY_KEYS & set(hub):
            v = hub[k]
            if isinstance(v, str) and v.strip():
                if k.endswith("_re"):
                    try:
                        re.compile(v)
                    except re.error:
                        continue
                pol[k] = v.strip()
    if not pol or "code" not in (pol.get("methods") or []):
        return None
    s = site(b, entry)
    from . import browser
    host = browser.host_of(s)
    if not host:
        return None
    return {**pol, "site": s, "host": host}


def _version(c: Any) -> int:
    try:
        return int((c or {}).get("version") or 0) if isinstance(c, dict) else 0
    except (TypeError, ValueError):
        return 0


KEY, PLAIN_KEY = "autopilot_consent", "autopilot_consent_plain"


def consent_record(b: dict | None) -> dict | None:
    """The member's autopilot consent as recorded (version 2 or 3), whatever it covers — None without one."""
    meta = (b or {}).get("meta") or {}
    for k in (KEY, PLAIN_KEY):
        c = meta.get(k)
        if _version(c) >= BROWSER_CONSENT_MIN:
            return c
    return None


def _store_consent(bid: str, rec: dict | None) -> None:
    """Keep `rec` under its key (KEY when it covers the browser payment, else PLAIN_KEY) and drop the other — None drops both."""
    with db._write_lock:
        b = db.business(bid)
        if not b:
            return
        meta = dict(b.get("meta") or {})
        had = (meta.pop(KEY, None), meta.pop(PLAIN_KEY, None))
        if rec is not None:
            meta[KEY if "pay_code" in scope_of(rec) else PLAIN_KEY] = rec
        elif had == (None, None):
            return
        db.update_business(bid, meta=meta)


def scope_of(c: dict | None) -> list[str]:
    if not c:
        return []
    if _version(c) >= CONSENT_VERSION:
        return [s for s in SCOPE if s in [str(x) for x in c.get("scope") or [] if isinstance(x, str)]]
    return list(SCOPE)


def consent(b: dict | None) -> dict | None:
    """The consent that covers the browser payment (A2): version 2, or version 3 with `pay_code` in its scope."""
    c = consent_record(b)
    return c if c and "pay_code" in scope_of(c) else None


def covered(b: dict | None) -> dict | None:
    """Autopilot ON with the member's consent (any market): its robots act within it and never ask about it."""
    return consent_record(b) if b and b.get("autopilot") else None


def limit_of(b: dict | None) -> float | None:
    from . import sizing
    v = sizing.budget_of(b)
    if v is not None:
        return v
    return _unrepaired(b)


def _unrepaired(b: dict | None) -> float | None:
    """The consent's limit of a business the repair has not reached yet (autopilot ON, no budget, a version-3 consent's limit above 0 — repair_limit's own condition), else None."""
    from . import sizing
    if not b or not b.get("autopilot") or sizing.budget_of(b) is not None:
        return None
    lim = sizing._num((consent_record(b) or {}).get("limit"))
    return lim if lim is not None and lim > 0 else None


REPAIR_BY = "the app"
REPAIR_WHY = "the autopilot limit you agreed to"
REPAIR_WHY_CAP = "the autopilot limit you agreed to, held to your risk strategy's largest portfolio budget ({cap})"
REPAIR_TOLD = ("“{name}”: autopilot pays carts up to {limit} — the limit you agreed to — but no portfolio budget is "
               "saved, and your risk strategy lets the app set none: save it on the Portfolios tab (it shows {limit}) "
               "to make it the budget.")


def budget_required(b: dict | None) -> bool:
    if not (b and b.get("autopilot") and consent(b)):
        return False
    if policy(b):
        return True
    mid = str(b.get("market_id") or "")
    return mid in POLICY_MARKETS and not mid.startswith(("community-", "byom-")) and not _entry(b)


def limit_follows(bid: str, new: float | None) -> None:
    with db._write_lock:
        b = db.business(bid)
        rec = consent_record(b)
        if not rec or _version(rec) < CONSENT_VERSION:
            return
        from . import sizing
        if sizing._num(rec.get("limit")) == new:
            return
        _store_consent(bid, {**rec, "limit": new})


def repair_limit(b: dict, now: float | None = None, apply: bool = True) -> dict | None:
    from . import sizing
    now = time.time() if now is None else now
    lim = _unrepaired(b)
    if lim is None:
        return None
    lim = round(float(lim), 2)
    if lim > sizing.BUDGET_MAX:
        return None
    cap = _repair_cap(b)
    target = lim if cap is None or lim <= cap + 0.005 else round(cap, 2)
    why = REPAIR_WHY if target == lim else REPAIR_WHY_CAP.format(cap=_money(cap))
    applied = False
    if apply and not target > 0:
        told = (b.get("meta") or {}).get("autopilot_limit_told")
        if not (isinstance(told, dict) and told.get("limit") == lim):
            db.merge_meta(b["id"], autopilot_limit_told={"at": now, "limit": lim})
            db.notify(b["id"], "info", REPAIR_TOLD.format(name=b.get("name") or b["id"], limit=_money(lim)))
    if apply and target > 0:
        with db._write_lock:
            cur = db.business(b["id"])
            if not cur or _unrepaired(cur) is None:
                return None
            db.update_business(b["id"], portfolio_budget=target)
            db.merge_meta(b["id"], portfolio_budget_set={"by": REPAIR_BY, "by_kind": "app", "at": now, "prev": None,
                                                         "why": why})
            if target != lim:
                limit_follows(b["id"], target)
        applied = True
        events.emit("supervisor", f"portfolio budget set to {_money(target)} by the app (was none): {why} — the "
                                  "budget and the autopilot limit are one value now", business_id=b["id"])
        try:
            from . import businesses
            businesses.refresh_agent_files(db.business(b["id"]) or b)
        except Exception as e:
            events.emit("error", f"AGENTS.md was not rewritten after the budget repair: {e}", business_id=b["id"])
        events.state(b["id"], "portfolios")
        events.state(b["id"], "business")
    return {"check": "autopilot_limit", "problem": "The autopilot limit and the portfolio budget differ",
            "evidence": f"autopilot ON, no portfolio budget, the consent's limit {_money(lim)}"
                        + (f", the risk strategy's largest portfolio budget {_money(cap)}" if target != lim else ""),
            "fix": f"the portfolio budget is {_money(target)} now ({why}), set by the app" if applied else
                   f"set the portfolio budget to {_money(target)} ({why})" if target > 0 else
                   "the member sets the portfolio budget (the risk strategy allows the app none)", "applied": applied}


def _repair_cap(b: dict) -> float | None:
    try:
        from . import risk_ladder
        return risk_ladder.budget_cap(b, REPAIR_BY)
    except Exception:
        return None


_limits_repaired = False


def repair_limits() -> int:
    global _limits_repaired
    if _limits_repaired:
        return 0
    _limits_repaired = True
    n = 0
    for r in db.q("SELECT id FROM businesses WHERE autopilot=1 AND status!='archived'"):
        try:
            b = db.business(r["id"])
            if b and (f := repair_limit(b)) and f["applied"]:
                n += 1
        except Exception as e:
            events.emit("error", f"the budget and autopilot limit repair failed: {e}", business_id=r["id"])
    return n


def scope_now(b: dict, pol: Any = False) -> list[str]:
    """What the dialog lists for this business now: every SCOPE item — the browser part only with a policy (A8)."""
    pol = policy(b) if pol is False else pol
    return [s for s in SCOPE if pol or s not in BROWSER_SCOPE]


def on(b: dict | None) -> bool:
    """browser_pay_on: autopilot ON, the member's consent (A2), a policy (A8), the workspace's certified identity (A4: a trade cart) and no demo."""
    if not b or not b.get("autopilot") or not consent(b):
        return False
    if not config.CERTIFIED_KEY_FILE.exists():
        return False
    try:
        from . import demo
        if demo.on():
            return False
    except Exception:
        pass
    return policy(b) is not None


def market_name(b: dict, pol: dict | None = None) -> str:
    return str((pol or policy(b) or DEFAULT_POLICIES.get(b.get("market_id") or "") or {}).get("name")
               or b.get("market_id") or "the market")



def _browser_words(b: dict, pol: dict) -> str:
    return WORDS["browser_text"].format(market=market_name(b, pol), host=pol["host"])


def consent_words(b: dict) -> dict:
    pol = policy(b)
    text = WORDS["autopilot_text"]
    if pol:
        text += "\n\n" + _browser_words(b, pol)
    return {"title": WORDS["autopilot_title"], "text": text, "ok": WORDS["autopilot_ok"],
            "tip": WORDS["autopilot_tip"], "version": BROWSER_CONSENT_MIN if pol else 1}


def _money(v: Any) -> str:
    from .sizing import money
    return money(v)


def _utc(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return "at an unknown time"


def _int0(v: Any) -> int:
    try:
        return int(v or 0) if not isinstance(v, bool) else 0
    except (TypeError, ValueError):
        return 0


def parse_limit(v: Any) -> tuple[float | None, str | None]:
    from . import sizing
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, None
    f = sizing._num(v)
    if f is None and isinstance(v, str):
        try:
            f = float(v.strip().lstrip("$").replace(",", "").strip())
        except ValueError:
            f = None
        f = f if f is not None and math.isfinite(f) else None
    if f is None or f <= 0 or round(f, 2) < 0.01 or f > sizing.BUDGET_MAX:
        return None, SWITCH["limit_invalid"].format(max=f"${sizing.BUDGET_MAX:,}")
    return round(f, 2), None


def _free_name(b: dict, base: str, entry: dict | None) -> tuple[str, str]:
    from . import vault
    if entry:
        return entry["name"], entry.get("scope") or b["id"]
    names = {e["name"] for e in vault.list_entries(include_internal=True)}
    name, n = base, 1
    while name in names:
        n += 1
        name = f"{base}-{n}"
    return name, b["id"]


def _need_items(b: dict, pol: dict) -> list[dict]:
    login, code = entries(b, pol)
    fmt = {"market": market_name(b, pol), "host": pol["host"]}
    form = {"url": pol["site"], "save": SWITCH["save"], "tip": SWITCH["save_tip"].format(**fmt)}
    out = []
    ok = login_ok(login)
    item: dict[str, Any] = {"key": "login", "label": SWITCH["need_login"].format(**fmt), "ok": ok, "form": None}
    if ok:
        item["state"] = SWITCH["saved_login"].format(name=login["name"], user=str(login.get("username") or "").strip())
    else:
        user = str((login or {}).get("username") or "").strip()
        lacks = [w for w, miss in (("e-mail (the username)", not user), ("password", not (login or {}).get("has_secret")))
                 if miss]
        item["state"] = SWITCH["incomplete"].format(name=login["name"], what=" and ".join(lacks)) if login else \
            SWITCH["missing"]
        cand = site_less(b, pol)
        if cand:
            if not login:
                item["state"] = SWITCH["site_less"].format(name=cand[0]["name"], host=pol["host"],
                                                           user=str(cand[0].get("username") or "").strip())
            item["use"] = [{"name": e["name"], "user": str(e.get("username") or "").strip(),
                            "label": SWITCH["use_label"].format(name=e["name"], host=pol["host"]),
                            "tip": SWITCH["use_tip"].format(name=e["name"], host=pol["host"], site=pol["site"])}
                           for e in cand[:SITE_LESS_MAX]]
            item["use_or"] = SWITCH["use_or"]
        name, scope = _free_name(b, LOGIN_NAME.format(m=b["market_id"]), login)
        item["form"] = {**form, "name": name, "kind": "login", "scope": scope, "notes": (login or {}).get("notes") or "",
                        "fields": [{"key": "username", "label": SWITCH["field_user"], "type": "email",
                                    "autocomplete": "username", "value": user, "required": True},
                                   {"key": "secret", "label": SWITCH["field_pass"], "type": "password",
                                    "autocomplete": "current-password", "value": "",
                                    "required": not (login or {}).get("has_secret")}]}
    out.append(item)
    ok = bool(code and code.get("has_secret"))
    item = {"key": "code", "label": SWITCH["need_code"].format(**fmt), "ok": ok, "form": None,
            "state": SWITCH["saved_code"].format(name=code["name"]) if ok else SWITCH["missing"]}
    if not ok:
        name, scope = _free_name(b, CODE_NAME.format(m=b["market_id"]), code)
        item["form"] = {**form, "name": name, "kind": "code", "scope": scope, "notes": (code or {}).get("notes") or "",
                        "fields": [{"key": "secret", "label": SWITCH["field_code"], "type": "password",
                                    "autocomplete": "off", "value": "", "required": True}]}
    out.append(item)
    return out


def _mode(b: dict, pol: dict | None) -> str:
    """off (autopilot OFF) · on (ON with a consent covering what the dialog lists now) · review (ON without it)."""
    if not b.get("autopilot"):
        return "off"
    rec = consent_record(b)
    return "on" if rec and set(scope_now(b, pol)) <= set(scope_of(rec)) else "review"


def switch_view(b: dict) -> dict:
    from . import sizing
    pol = policy(b)
    name = market_name(b, pol)
    fmt = {"market": name, "host": (pol or {}).get("host") or ""}
    mode = _mode(b, pol)
    scope = scope_now(b, pol)
    items = [{"key": k, "text": (SWITCH["scope_commit_pay"] if k == "commit" and pol else SWITCH["scope"][k]).format(**fmt)}
             for k in scope]
    budget = sizing.budget_of(b)
    given = _unrepaired(b)
    desc = str((b.get("params") or {}).get("budget_per_cycle") or "").strip()
    described = sizing.suggest_budget(desc)
    if budget is not None:
        value, hint = budget, SWITCH["limit_from_budget"]
    elif given is not None:
        value, hint = given, SWITCH["limit_from_consent"]
    elif described is not None:
        value, hint = described, SWITCH["limit_from_desc"].format(text=sizing._clip(desc, 60))
    else:
        value, hint = None, SWITCH["limit_required" if pol else "limit_optional"]
    if not pol and value is not None:
        hint += " " + SWITCH["limit_clear"]
    limit = {"title": SWITCH["limit_title"], "before": SWITCH["limit_before"], "after": SWITCH["limit_after"],
             "value": value, "required": bool(pol), "hint": hint, "max": sizing.BUDGET_MAX,
             "missing": SWITCH["limit_missing"].format(market=name),
             "invalid": SWITCH["limit_invalid"].format(max=f"${sizing.BUDGET_MAX:,}")}
    needs = None
    if pol:
        its = _need_items(b, pol)
        ready = all(i["ok"] for i in its)
        cannot = _cannot(b) if not config.CERTIFIED_KEY_FILE.exists() or _demo() else ""
        needs = {"title": SWITCH["needs_title"], "items": its, "ok": ready,
                 "note": SWITCH["all_set" if ready else "without"],
                 "cannot": SWITCH["cannot"].format(why=cannot) if cannot else ""}
    title = SWITCH["title_off"] if mode == "off" else SWITCH["title_on"] if mode == "on" else \
        SWITCH["title_review" if pol else "title_review_plain"]
    return {"mode": mode, "title": title, "intro": SWITCH["intro"], "items": items, "within": SWITCH["within"],
            "never": SWITCH["never"] + (" " + SWITCH["ties"].format(**fmt) if pol else ""), "limit": limit,
            "needs": needs, "ok": SWITCH[f"ok_{mode}"], "ok_tip": SWITCH["ok_tip"], "cancel_tip": SWITCH["cancel_tip"],
            "version": CONSENT_VERSION, "scope": scope, "policy": bool(pol), "patch": f"businesses/{b['id']}"}


def _demo() -> bool:
    try:
        from . import demo
        return bool(demo.on())
    except Exception:
        return False


def check_patch(b: dict, body: dict, who: str) -> float | None:
    if not body.get("autopilot") or _int0(body.get("autopilot_consent")) < CONSENT_VERSION:
        return None
    if not caller.is_member(who):
        raise HTTPException(403, SWITCH["agent_refused"].format(who=who[:1].upper() + who[1:]))
    pol = policy(b)
    sent = body.get("autopilot_scope")
    if not isinstance(sent, list) or [str(x) for x in sent] != scope_now(b, pol):
        raise HTTPException(409, SWITCH["scope_changed"])
    limit, err = parse_limit(body.get("autopilot_limit"))
    if err:
        raise HTTPException(422, {"errors": [err]})
    if limit is None and pol:
        raise HTTPException(422, {"errors": [SWITCH["limit_missing"].format(market=market_name(b, pol))]})
    return limit


def on_patch(b_old: dict, on_now: bool, body: dict, who: str, limit: float | None) -> str | None:
    bid = b_old["id"]
    changed = bool(on_now) != bool(b_old.get("autopilot"))
    if on_now and _int0(body.get("autopilot_consent")) >= CONSENT_VERSION and caller.is_member(who):
        from . import sizing
        try:
            sizing.set_budget(db.business(bid) or b_old, {"budget": limit}, who, agent=False)
        except HTTPException as e:
            events.emit("supervisor", f"the autopilot dialog's budget was not changed: {e.detail}", business_id=bid)
        b = db.business(bid) or b_old
        pol = policy(b)
        lim = limit_of(b)
        record_consent(b, who, "the autopilot dialog" if changed else "the autopilot dialog (a review)",
                       version=CONSENT_VERSION, limit=lim, scope=scope_now(b, pol))
        b = db.business(bid) or b
        lw = SWITCH["said_limit"].format(limit=_money(lim)) if lim else ""
        need = _needs(b, pol) if pol and on(b) else []
        return SWITCH["said_needs"].format(limit=lw, what=" and ".join(need)) if need else \
            SWITCH["said_on"].format(limit=lw)
    if changed:
        autopilot_changed(b_old, on_now, body.get("autopilot_consent"), who)
    return None


def _drop_consent(bid: str) -> None:
    _store_consent(bid, None)


def record_consent(b: dict, who: str, how: str, *, version: int = BROWSER_CONSENT_MIN, limit: float | None = None,
                   scope: list[str] | None = None) -> None:
    rec: dict[str, Any] = {"version": version, "at": time.time(), "by": who, "how": how}
    if version >= CONSENT_VERSION:
        rec.update(limit=limit, scope=[s for s in SCOPE if s in (scope or [])])
    _store_consent(b["id"], rec)
    if version >= CONSENT_VERSION:
        lw = f" — at most {_money(limit)} per portfolio" if limit else ""
        events.emit("supervisor", f"autopilot consent recorded ({how}, by {who}): the robot may "
                                  f"{', '.join(rec['scope'])}{lw}; it asks the member nothing more about it",
                    business_id=b["id"])
    else:
        events.emit("supervisor", f"the robot may pay {market_name(b)} carts in its browser with the member's checkout "
                                  f"code (autopilot consent, {how})", business_id=b["id"])
    _close_question(b["id"], SWITCH["retired"])
    _after_switch(b["id"])


def autopilot_changed(b_old: dict, on_now: bool, body_version: Any, who: str) -> None:
    bid = b_old["id"]
    ver = _int0(body_version)
    b = db.business(bid) or b_old
    if on_now and ver >= BROWSER_CONSENT_MIN and policy(b) and caller.is_member(who):
        record_consent(b, who, "the autopilot dialog", version=BROWSER_CONSENT_MIN)
        return
    _drop_consent(bid)
    if not on_now:
        stop_all(b, "autopilot was switched off")
        _close_question(bid, "(autopilot was switched off)")
    _after_switch(bid)


def _after_switch(bid: str) -> None:
    from . import businesses
    b = db.business(bid)
    if b:
        try:
            businesses.write_agents_md(b)
        except Exception as e:
            events.emit("error", f"AGENTS.md was not rewritten after the payment consent changed: {e}", business_id=bid)
        try:
            tell_needs(b)
        except Exception as e:
            events.emit("error", f"the task for the pay robot's login was not updated: {e}", business_id=bid)
        events.state(bid, "business")
        events.state(bid, "portfolios")


def vault_changed() -> None:
    from . import businesses, portfolio
    try:
        marks = ",".join("?" for _ in POLICY_MARKETS)
        for r in db.q(f"SELECT id FROM businesses WHERE autopilot=1 AND status!='archived' AND market_id IN ({marks})",
                      POLICY_MARKETS):
            b = db.business(r["id"])
            if not b or not consent(b):
                continue
            try:
                businesses.write_agents_md(b)
            except Exception as e:
                events.emit("error", f"AGENTS.md was not rewritten after a Vault change: {e}", business_id=b["id"])
            try:
                tell_needs(b)
            except Exception as e:
                events.emit("error", f"the task for the pay robot's login was not closed: {e}", business_id=b["id"])
            try:
                for tid in fresh_tries(b):
                    t = portfolio._row(tid)
                    if t:
                        queue(db.business(b["id"]) or b, t)
            except Exception as e:
                events.emit("error", f"the pay robot's fresh tries after a Vault change failed: {e}",
                            business_id=b["id"])
            events.state(b["id"], "portfolios")
            events.state(b["id"], "business")
    except Exception as e:
        events.emit("error", f"the autopilot consent's Vault check failed: {e}")


def fresh_tries(b: dict, pol: dict | None = None) -> list[int]:
    from . import portfolio, sizing
    pol = pol or policy(b)
    if not pol or not on(b):
        return []
    from . import vault
    login, code = entries(b, pol)
    if not login_ok(login) or not code or not code.get("has_secret"):
        return []
    changed = max(vault.saved_at(login), vault.saved_at(code))
    out: list[int] = []
    for r in db.q("SELECT id FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND json_valid(meta) "
                  "AND json_extract(meta, '$.pay_robot.outcome')='not_paid'", (b["id"],)):
        tid = r["id"]
        with db._write_lock:
            t = portfolio._row(tid)
            if not t or t["status"] not in portfolio.READY:
                continue
            rec = robot_record(t)
            n = int(rec.get("n") or 0)
            other = (rec.get("login") or login["name"]) != login["name"] or (rec.get("code") or code["name"]) != code["name"]
            if not n or rec.get("outcome") != "not_paid" or (float(rec.get("at") or 0) >= changed and not other):
                continue
            if pay_by(t) or sizing.robot_refused(t) or active_run(b["id"], tid):
                continue
            new = _tries_again(rec, changed if not other else time.time())
            db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.pay_robot', json(?)), updated_at=? WHERE "
                 "id=?", (db.jdump(new), time.time(), tid))
        db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE business_id=? AND "
             "list='checklist' AND status='open' AND title=?",
             (WORDS["fresh_item"], time.time(), b["id"], WORDS["item_pay"].format(tid=tid)))
        events.emit("supervisor", WORDS["fresh_event"].format(market=market_name(b, pol), tid=tid, n=ATTEMPTS_MAX),
                    business_id=b["id"])
        out.append(tid)
    if out:
        events.state(b["id"], "portfolios")
        events.state(b["id"], "checklist")
    return out


def _tries_again(rec: dict, changed: float) -> dict:
    """The pay robot's record with its tries back at none; the ones it used stay in `fresh`."""
    return {**rec, "n": 0, "fresh": [*list(rec.get("fresh") or [])[-4:],
                                     {"at": time.time(), "tries": int(rec.get("n") or 0), "changed": changed}]}


def _question(bid: str) -> dict | None:
    return db.q1("SELECT * FROM tasks WHERE business_id=? AND list='question' AND category=? AND status='open' "
                 "ORDER BY id DESC LIMIT 1", (bid, CATEGORY))


def _close_question(bid: str, why: str) -> None:
    q = _question(bid)
    if q:
        db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
             "status='open'", (why, time.time(), q["id"]))
        events.state(bid, "tasks")


_retired = False


def retire() -> int:
    global _retired
    if _retired:
        return 0
    _retired = True
    rows = db.q("SELECT id, business_id FROM tasks WHERE status='open' AND ((list='question' AND category=?) OR "
                "(list='checklist' AND created_by='supervisor' AND (title LIKE ? OR title LIKE ?)))",
                (CATEGORY, WORDS["item_login"].format(market="%"), WORDS["item_code"].format(market="%")))
    for r in rows:
        db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
             "status='open'", (SWITCH["retired"], time.time(), r["id"]))
    for bid in {r["business_id"] for r in rows}:
        events.state(bid, "tasks")
        events.state(bid, "checklist")
    if rows:
        events.emit("supervisor", f"{len(rows)} autopilot consent question(s) or Vault item(s) closed: the autopilot "
                                  "dialog asks it all once now")
    return len(rows)


def _answer_hook(task: dict, answer: str) -> bool:
    if (task.get("category") or "") != CATEGORY:
        return False
    events.emit("supervisor", "an autopilot consent question of before was answered: the consent is asked in the "
                              "autopilot dialog now (Settings → Autopilot → “Review and allow”) — nothing recorded",
                business_id=task.get("business_id"))
    return True


def register_hooks(hooks: list | None = None) -> None:
    if hooks is None:
        from . import app as _app
        hooks = _app.ANSWER_HOOKS
    if _answer_hook not in hooks:
        hooks.append(_answer_hook)



def _robot_scope(b: dict, c: dict, pol: dict | None) -> list[str]:
    fmt = {"market": market_name(b, pol), "host": (pol or {}).get("host") or "the market's site"}
    return [ROBOT_SCOPE[k].format(**fmt) for k in scope_of(c) if pol or k not in BROWSER_SCOPE]


def robot_view(b: dict) -> dict:
    """`hcb whoami` / `hcb context` → autopilot_consent: on/off, when, the scope, the limit, what is missing, the rule."""
    if not b.get("autopilot"):
        return {"on": False, "autopilot": "OFF", "rule": "Autopilot is OFF: never pay or commit — the member does."}
    c = consent_record(b)
    pol = policy(b)
    if not c:
        return {"on": False, "autopilot": "ON",
                "rule": "Autopilot is ON without the member's consent of the autopilot dialog: AGENTS.md hard rule 4 — "
                        + ("they pay the carts in the browser themselves; never ask them about it (their cards offer "
                           "“Review and allow”)." if pol else "commit only through the market's own flow.")}
    lim = limit_of(b)
    pays = on(b)
    return {"on": True, "autopilot": "ON", "given": f"{_utc(c.get('at'))} by {c.get('by') or caller.MEMBER}, "
                                                   f"{c.get('how') or 'the autopilot dialog'}",
            "version": _version(c), "scope": _robot_scope(b, c, pol),
            "limit": {"value": lim, "label": f"{_money(lim)} per portfolio" if lim is not None else
                      "none — the portfolios as P34 sizes them, within the business's spending limits"},
            "browser_pay": ("yes — the app's pay robot pays ready carts in the business's browser" if pays else
                            "no — " + (_cannot(b) if consent(b) else "the consent does not cover it") if pol else "no"),
            "missing": _needs(b, pol) if pol and pays else [], "rule": ROBOT_RULE}


def agents_line(b: dict) -> str:
    import textwrap
    c = covered(b)
    if not c:
        return ""
    pol = policy(b)
    lim = limit_of(b)
    pays = on(b)
    need = _needs(b, pol) if pol and pays else []
    within = f"{_money(lim)} per portfolio" if lim is not None else "the business's spending limits"
    text = (f"- Autopilot consent (the member's, {_utc(c.get('at'))}, given once in the autopilot dialog): you may "
            f"{'; '.join(_robot_scope(b, c, pol))} — within {within}. {ROBOT_RULE}"
            + (f" Missing in the Vault now: {' and '.join(need)}." if need else ""))
    out = "\n" + textwrap.fill(text, width=115, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False)
    if pays:
        out += "\n" + textwrap.fill(AGENTS_LINE.format(market=market_name(b, pol)), width=115, subsequent_indent="  ",
                                    break_long_words=False, break_on_hyphens=False)
    return out


_PAY_RE = re.compile(r"\b(?:pay|pays|paying|paid|payments?|checkouts?|check\s+out|promo\s?codes?)\b", re.I)
_SIZE_RE = re.compile(r"\b(?:sizes?|sizing|resiz\w*|capital|budgets?|quantit(?:y|ies)|smaller|over\s+the\s+limit|"
                      r"how\s+much\s+(?:capital|money|cash|to\s+(?:spend|pay|invest|buy|commit|put))|"
                      r"scale\s+(?:it\s+|them\s+)?(?:down|up))\b", re.I)
_COMMIT_RE = re.compile(r"\b(?:commit\w*|plac(?:e|es|ed|ing)|execut\w*|approv\w*|go\s+ahead|proceed|buy|buying|"
                        r"purchas\w*)\b", re.I)
_FOLLOW_RE = re.compile(r"\b(?:monitor|follow|track|watch)\w*\b[^.?!]{0,40}?\b(?:positions?|fills?|orders?)\b", re.I)
_STRONG_RE = re.compile(r"\b(?:pay|pays|paying|commit\w*|checkouts?)\b|\b(?:place|buy)\s+(?:it|them|the\s+orders?)\b",
                        re.I)
_TRADE_EXTRA_RE = re.compile(r"\b(?:checkouts?|positions?)\b", re.I)


def ask_topic(b: dict, q: str, opts: list, ref: str, holds: str, role: str, *, named: bool) -> str | None:
    from . import watch
    if holds == "trade":
        return "a trade (its answer holds one)"
    said = " ".join([str(q or ""), *(str(o) for o in opts or [])])
    act = next((m.group(0) for rx in (_PAY_RE, _SIZE_RE, _COMMIT_RE, _FOLLOW_RE, watch.AMOUNT_RE)
                if (m := rx.search(said))), None)
    if not act:
        return None
    act = " ".join(act.split())[:40]
    if (m := watch.TRADE_ACTION_RE.search(said)):
        return f"a portfolio (“{' '.join(m.group(0).split())[:60]}”)"
    if ref.startswith("portfolio:") and (named or _STRONG_RE.search(said)):
        return f"portfolio #{ref.split(':', 1)[1]} (“{act}”)"
    if role.split(":", 1)[0] in ("cart_resize", ROLE) or role.startswith("portfolio_"):
        return f"its portfolio (“{act}”)"
    if (m := watch.TRADE_NOUN_RE.search(said) or _TRADE_EXTRA_RE.search(said)):
        return f"a portfolio's {m.group(0).lower()} (“{act}”)"
    return None


EXEMPT_ASK_CATEGORIES = ("ugs_trust",)


def ask_refusal(b: dict, body: dict, ref: str, role: str, *, category: str = "") -> str | None:
    if category and category in EXEMPT_ASK_CATEGORIES:
        return None
    c = covered(b)
    if not c:
        return None
    opts = body.get("options") if isinstance(body.get("options"), list) else []
    what = ask_topic(b, str(body.get("question") or ""), opts, ref or "", str(body.get("holds") or ""), role or "",
                     named=body.get("portfolio") not in (None, ""))
    if not what:
        return None
    pol = policy(b)
    lim = limit_of(b)
    return ASK_REFUSED.format(name=b["name"], when=_utc(c.get("at")), scope="; ".join(_robot_scope(b, c, pol)),
                              limit=f"{_money(lim)} per portfolio" if lim is not None else
                              "the business's spending limits", what=what)


def vault_ask_refusal(b: dict, name: str, kind: str, url: str) -> str | None:
    if not covered(b) or not consent(b):
        return None
    pol = policy(b)
    if not pol:
        return None
    from . import browser
    host = browser.host_of(str(url or "")) if url else ""
    mine = kind == "code" or name in (LOGIN_NAME.format(m=b["market_id"]), CODE_NAME.format(m=b["market_id"])) or \
        (kind in ("login", "") and host and browser.same_site(host, pol["host"]))
    return VAULT_ASK_REFUSED.format(name=b["name"], market=market_name(b, pol)) if mine else None



def _meta(t: dict) -> dict:
    m = t.get("meta")
    return m if isinstance(m, dict) else (db.jload(m, {}) or {})


def pay_by(t: dict) -> str:
    c = _meta(t).get("cart")
    return "member" if isinstance(c, dict) and c.get("pay_by") == "member" else ""


def robot_record(t: dict) -> dict:
    r = _meta(t).get("pay_robot")
    return r if isinstance(r, dict) else {}


def active_run(bid: str, tid: int | None = None) -> dict | None:
    """The business's pay robot at work (of portfolio `tid` when given)."""
    if tid is None:
        return db.q1("SELECT id, role, status, created_at FROM runs WHERE business_id=? AND role LIKE ? AND status IN "
                     "('queued','running') ORDER BY created_at LIMIT 1", (bid, ROLE + ":%"))
    return db.q1("SELECT id, role, status, created_at FROM runs WHERE business_id=? AND role=? AND status IN "
                 "('queued','running') LIMIT 1", (bid, f"{ROLE}:{int(tid)}"))


def working(b: dict, t: dict) -> bool:
    """A pay robot of this portfolio is at work, or ended and its end is not recorded yet: it may have paid."""
    rec = robot_record(t)
    run = active_run(b["id"], t["id"])
    if run and run["status"] == "queued" and _held(b, t):
        return False
    return bool(run or
                rec.get("outcome") == "running" and rec.get("run_id") not in (rec.get("ended") or []))


def gave_up(t: dict) -> bool:
    rec = robot_record(t)
    return int(rec.get("n") or 0) >= ATTEMPTS_MAX and rec.get("outcome") not in (None, "", "paid", "running")


def who_pays(b: dict, t: dict, cs: dict | None = None) -> str:
    who = may_pay(b, t, cs)
    return "member" if who == "robot_browser" and stands(b, t, cs) else who


def stands(b: dict, t: dict, cs: dict | None = None) -> str:
    from . import portfolio, sizing
    try:
        if working(b, t):
            return ""
        cs = sizing.cart_state(t, b) if cs is None else cs
        if cs.get("state") == "rebuilding" or cs.get("wait") == "robot":
            return ""
        pol = policy(b)
        if not pol:
            return ""
        name = market_name(b, pol)
        no_cart = cs.get("state") in ("none", "stale", "unknown")
        if no_cart and _cart_comes(b, t, cs):
            return ""
        need = _needs(b, pol)
        if need:
            return WORDS["stands_needs"].format(what=" and ".join(need))
        if no_cart:
            return WORDS["stands_cart"]
        if not _own_link(t, pol):
            return WORDS["stands_link"].format(market=name)
        if _at_their_computer(b, t):
            return WORDS["stands_member"]
        if why := _held(b, t):
            return WORDS["stands_run"].format(why=why.rstrip("."))
        return _too_much(b, portfolio._parse(t))
    except Exception:
        return ""


def _held(b: dict, t: dict) -> str:
    from . import cleanup, pacing, safety, sizing
    ok, why = sizing._may_run(b)
    if ok or safety.member_hold(b):
        return "" if ok else why
    ends = cleanup.cart_until(t.get("created_at"), _meta(t))[0] - CLOSE_MARGIN_S
    known = pacing.held_until() if pacing.is_reason(why) else None
    return why if ends < (known or time.time() + HOLD_LEAD_S) else ""


def _at_their_computer(b: dict, t: dict) -> bool:
    """The pay robot refuses this cart for where the browser runs (readiness, on_member_computer) until it is over: its checkout opens on the member's own computer."""
    from . import browser, cleanup, cloud_browser
    if cloud_browser.rung_for(b["id"], _link(t))[0] == cloud_browser.MEMBER:
        return True
    return browser.on_member(b["id"]) and \
        cleanup.cart_until(t.get("created_at"), _meta(t))[0] - CLOSE_MARGIN_S < time.time() + HOLD_LEAD_S


def _pays_words(b: dict, key: str) -> str:
    """The card's words for a cart the robot pays next — or as soon as robots may run again."""
    from . import sizing
    ok, why = sizing._may_run(b)
    return WORDS[key] if ok else WORDS["text_waits"].format(why=why.rstrip("."))


def _cart_comes(b: dict, t: dict, cs: dict) -> bool:
    """The app itself sends a robot for this cart soon (sizing.tick, the state review): it is not the member's yet."""
    from . import safety, sizing
    meta = _meta(t)
    sc = meta.get("size_cart") if isinstance(meta.get("size_cart"), dict) else {}
    same = sc.get("for") == cs.get("sel")
    if safety.member_hold(b) or sizing._cart_question(b["id"], t["id"]) or (same and sc.get("by_hand")):
        return False
    if same and sc.get("asked_at"):
        return True
    if cs["state"] == "none" and not (sizing.active(t) and sizing.builds_carts(b)):
        return False
    return not same or int(sc.get("n") or 0) < sizing.SIZE_CART_TRIES


def _own_link(t: dict, pol: dict) -> bool:
    from . import browser
    link = _link(t)
    return bool(link and browser.same_site(browser.host_of(link), pol["host"])
                and re.search(pol["cart_path_re"], urllib.parse.urlsplit(link).path))


def _too_much(b: dict, t: dict) -> str:
    from . import sizing
    budget = sizing.budget_of(b)
    size = sizing.active(t)
    cx = sizing.context(t, b)
    total = float(size["total"]) if size else float(cx["full"]["total"])
    if budget is not None:
        if cx["pr"]["unpriced"] or cx["pr"]["dups"]:
            return WORDS["stands_unknown"]
        if total > budget + sizing.EPS:
            return WORDS["stands_over"].format(total=_money(total), limit=_money(budget))
    if sizing._risk_cap_refusal(b, t):
        return WORDS["stands_risk"]
    cap, _what = _cap(b, t)
    if cap is not None and (cost := _cost_of(t, _lines_wanted(t, b))) > cap + sizing.EPS:
        return WORDS["stands_over"].format(total=_money(cost), limit=_money(cap))
    cart = _meta(t).get("cart")
    left = (cart or {}).get("held_out") if isinstance(cart, dict) else None
    left = set((left or {}).get("keys") or []) if isinstance(left, dict) else set()
    if set(sizing.held_in(t, b)["keys"]) - left:
        return WORDS["stands_held"]
    return ""


def stands_words(b: dict, t: dict) -> str:
    return stands(b, t) if may_pay(b, t) == "robot_browser" else ""


def left_words(b: dict, t: dict) -> str:
    if on(b) and (why := _gave_up_words(t)) and not active_run(b["id"], t["id"]):
        return why
    return stands_words(b, t)


def _gave_up_words(t: dict) -> str:
    rec = robot_record(t)
    if not gave_up(t) or pay_by(t) and not (_meta(t).get("cart_opened") and rec.get("outcome") == "not_paid"):
        return ""
    return WORDS["text_gave_up"].format(why=str(rec.get("why") or "it did not say why")[:200])


def may_pay(b: dict, t: dict, cs: dict | None = None) -> str:
    from . import cart_avail, portfolio, sizing, test_trades
    if not on(b) or t.get("status") not in portfolio.READY or sizing.robot_refused(t) or pay_by(t) or \
            test_trades.is_test(t) or cart_avail.held(t):
        return "member"
    if cs is not None and cs.get("state") == "member_picks":
        return "member"
    c = _meta(t).get("cart")
    pay = c.get("pay") if isinstance(c, dict) else None
    if isinstance(pay, dict) and pay.get("by") == caller.MEMBER and pay.get("sig") == sizing.selection_sig(t):
        return "member"
    if gave_up(t) and not active_run(b["id"], t["id"]):
        return "member"
    if _risk_members(b, t):
        return "member"
    return "robot_browser"


def _risk_members(b: dict, t: dict) -> bool:
    try:
        from . import portfolio_confidence, risk_ladder
        if portfolio_confidence.review(t) or risk_ladder.held(t):
            return True
    except Exception:
        pass
    try:
        from . import portfolio_review
        if portfolio_review.pay_refusal(t):
            return True
    except Exception:
        pass
    try:
        from . import sizing
        return bool(sizing.risk_owed(b, t))
    except Exception:
        return False


def robot_ready(b: dict) -> int:
    return len(robot_ready_ids(b))


def robot_ready_ids(b: dict) -> set[int]:
    try:
        if not b or not on(b):
            return set()
        from . import portfolio
        rows = db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready')", (b["id"],))
        return {int(r["id"]) for r in rows if who_pays(b, portfolio._parse(r)) == "robot_browser"}
    except Exception:
        return set()


def robot_ready_words(n: int) -> str:
    return WORDS["robot_ready"].format(n=n, s="" if n == 1 else "s") if n > 0 else ""


def reword(b: dict, t: dict, text: Any, cs: dict | None = None) -> Any:
    if not isinstance(text, str) or not text:
        return text
    try:
        if may_pay(b, t, cs) != "robot_browser" or stands(b, t, cs) not in ("", WORDS["stands_cart"]):
            return text
    except Exception:
        return text
    from . import sizing
    for w in (sizing.BROWSER_PAYS, sizing.MEMBER_PAYS, sizing.FIRST_PAYS):
        text = text.replace(f"{w}, then press “I placed this order”", ROBOT_PAYS).replace(w, ROBOT_PAYS)
    for old, new in _REWORD:
        text = text.replace(old, new.format(pays=ROBOT_PAYS))
    return (text.replace("reports its checkout link — you pay it.", "reports its checkout link — the app's pay robot "
                         "pays it with your checkout code (autopilot).")
            .replace("reports the new checkout link — you pay it.", "reports the new checkout link — the app's pay "
                     "robot pays it with your checkout code (autopilot).")
            .replace("a robot then builds the market's cart at exactly that size — you pay it.",
                     f"a robot then builds the market's cart at exactly that size — {ROBOT_PAYS}."))


def entries(b: dict, pol: dict | None = None) -> tuple[dict | None, dict | None]:
    """(the Vault login, the Vault checkout code) of the market's site usable by this business — never a value."""
    from . import browser, placing, vault
    pol = pol or policy(b)
    if not pol:
        return None, None
    rows = vault.list_entries(business_id=b["id"])
    logins = [e for e in rows if e.get("kind") == "login" and e.get("url")
              and browser.same_site(browser.host_of(e["url"]), pol["host"])]
    logins.sort(key=lambda e: (not login_ok(e), placing.other_host(e, pol["host"]), str(e.get("name") or "")))
    return (logins[0] if logins else None), placing.vault_code(b, pol["site"], rows)


def login_ok(login: dict | None) -> bool:
    """The Vault login the pay robot may use: its password and its username (the account's e-mail)."""
    return bool(login and login.get("has_secret") and str(login.get("username") or "").strip())


def _market_words(b: dict, pol: dict) -> list[str]:
    host = str(pol.get("host") or "").lower()
    words = {str(b.get("market_id") or "").lower(), host, host.split(".")[0]}
    return sorted(w for w in words if len(w) >= 3 and not w.replace(".", "").isdigit())


def site_less(b: dict, pol: dict | None = None, rows: list[dict] | None = None) -> list[dict]:
    from . import vault
    pol = pol or policy(b)
    if not pol:
        return []
    words = _market_words(b, pol)
    if not words:
        return []
    rx = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in words) + r")(?![a-z0-9])")
    rows = vault.list_entries(business_id=b["id"]) if rows is None else rows
    out = [e for e in rows if e.get("kind") == "login" and not str(e.get("url") or "").strip() and login_ok(e)
           and rx.search(str(e.get("name") or "").lower())]
    out.sort(key=lambda e: (-float(e.get("updated_at") or 0), str(e.get("name") or "")))
    return out


def _needs(b: dict, pol: dict) -> list[str]:
    login, code = entries(b, pol)
    name = market_name(b, pol)
    need = []
    if not login_ok(login):
        cand = site_less(b, pol)
        need.append(WORDS["need_login_site"].format(market=name, host=pol["host"], name=cand[0]["name"]) if cand
                    else WORDS["need_login"].format(market=name))
    if not code or not code.get("has_secret"):
        need.append(WORDS["need_code"].format(market=name))
    return need


def use_login(b: dict, name: str, who: str) -> dict:
    from . import vault
    pol = policy(b)
    if not pol:
        raise HTTPException(409, WORDS["no_policy"])
    market = market_name(b, pol)
    if not any(e["name"] == name for e in site_less(b, pol)):
        raise HTTPException(409, SWITCH["use_unknown"].format(name=name, market=market))
    vault.set_url(name, pol["site"])
    events.emit("supervisor", f"{who} gave the Vault login “{name}” {pol['host']}'s address: the pay robot logs in "
                              f"with it", business_id=b["id"])
    vault_changed()
    return {"said": SWITCH["use_said"].format(name=name, host=pol["host"], market=market),
            "switch": switch_view(db.business(b["id"]) or b)}


def cart_words(b: dict, t: dict, cs: dict, out: dict) -> dict:
    from . import cart_avail, portfolio, sizing
    try:
        if not on(b) or t.get("status") not in portfolio.READY or out.get("held"):
            return out
        tid = t["id"]
        out = {**out, "text": reword(b, t, out.get("text"), cs),
               "actions": [{**a, "confirm": reword(b, t, a.get("confirm"), cs), "tip": reword(b, t, a.get("tip"), cs)}
                           for a in out.get("actions") or []]}
        if pay_by(t):
            if cs.get("state") in ("matches", "none", "stale", "unknown"):
                out["text"] = " ".join(x for x in (out.get("text"), _gave_up_words(t), WORDS[
                    "text_opened" if _meta(t).get("cart_opened") else "text_mine"]) if x)
                if not cart_avail.held(t):
                    out["actions"] = [*out["actions"], _robot_pays_action(tid)]
            return out
        robot = may_pay(b, t, cs) == "robot_browser"
        if robot and (why := stands(b, t, cs)) and why != WORDS["stands_cart"]:
            if cs.get("state") == "matches":
                out["text"] = WORDS["text_stands"].format(why=why)
            out["actions"] = [*out["actions"], _pay_myself_action(tid, False)]
            return out
        if not robot:
            if cs.get("state") == "matches":
                out["text"] = _gave_up_words(t) or out["text"]
            return out
        run = active_run(b["id"], tid)
        mine = _pay_myself_action(tid, bool(run))
        if run:
            out.update(label=WORDS["label_paying"], text=WORDS["text_paying"], in_sync=False,
                       link_label=WORDS["link_paying"], link_tip=WORDS["link_paying_tip"], actions=[mine])
            return out
        if cs.get("state") == "matches":
            out["text"] = _pays_words(b, "text_pays")
            out["actions"] = [*out["actions"], mine]
        elif cs.get("state") in ("none", "rebuilding", "stale", "unknown"):
            out["actions"] = [*out["actions"], mine]
        return out
    except Exception as e:
        events.emit("error", f"portfolio #{t.get('id')}: the payment words could not be shown ({type(e).__name__}: "
                             f"{str(e)[:160]})", business_id=b.get("id"))
        return out


def _pay_myself_action(tid: int, running: bool) -> dict:
    w = WORDS["pay_myself"]
    return {"op": "size_cart", "body": {"how": "pay_myself"}, "label": w["label"], "tip": w["tip"],
            "confirm": w["confirm"].format(tid=tid, stop=WORDS["pay_myself_stop"] if running else ""), "danger": False}


def _robot_pays_action(tid: int) -> dict:
    w = WORDS["robot_pays"]
    return {"op": "size_cart", "body": {"how": "robot_pays"}, "label": w["label"], "tip": w["tip"],
            "confirm": w["confirm"].format(tid=tid), "danger": False}


def next_step(t: dict, b: dict, cs: dict | None) -> str | None:
    """The card's next step while the pay robot pays (or is to pay) a cart that holds the size — None otherwise (sizing.next_step's own words, reworded)."""
    try:
        if cs is not None and cs.get("state") == "matches" and on(b) and pay_by(t) and _meta(t).get("cart_opened"):
            return WORDS["next_opened"]
        if cs is None or may_pay(b, t, cs) != "robot_browser":
            return None
        if active_run(b["id"], t["id"]) and working(b, t):
            return WORDS["next_paying"]
        if cs.get("state") == "matches":
            why = stands(b, t, cs)
            return WORDS["text_stands"].format(why=why) if why else _pays_words(b, "next_pays")
    except Exception:
        return None
    return None


def open_href(b: dict | None, t: dict) -> str:
    from . import portfolio
    try:
        if not b or t.get("status") not in portfolio.READY or not _link(t) or not policy(b):
            return ""
        return f"api/portfolios/{int(t['id'])}/cart" + ("" if who_pays(b, t) == "robot_browser" else "?as=member")
    except Exception:
        return ""


def open_cart(b: dict, t: dict, *, as_member: bool, who: str) -> str:
    """Somebody opens this portfolio's cart from the app."""
    from . import portfolio, sizing, test_trades
    if as_member and working(b, t):
        return ""
    if _link(t) and t["status"] in portfolio.READY and not pay_by(t) and not sizing.robot_refused(t) and \
            not test_trades.is_test(t) and policy(b) and (as_member or who_pays(b, t) == "member"):
        try:
            op_pay_by(b, t, "opened", who=who)
        except HTTPException:
            return ""
        t = portfolio._row(t["id"]) or t
        if working(b, t):
            return ""
    return "" if t["status"] not in portfolio.READY or sizing.robot_refused(t) else _link(t)


def op_pay_by(b: dict, t: dict, how: str, *, who: str = caller.MEMBER) -> dict:
    from . import cart_avail, portfolio, sizing
    tid = t["id"]
    if how == "robot_pays" and not on(b):
        raise HTTPException(409, f"The robot does not pay carts in its browser for “{b['name']}”: autopilot and your "
                                 "consent come first (Settings → Autopilot).")
    with db._write_lock:
        fresh = portfolio._row(tid)
        if not fresh or fresh["status"] not in portfolio.READY:
            portfolio._lost(tid)
        if how == "robot_pays" and sizing.robot_refused(fresh):
            raise HTTPException(409, WORDS["not_robots"].format(tid=tid, why=WORDS["not_robots_doubt"]))
        if how == "robot_pays" and cart_avail.held(fresh):
            raise HTTPException(409, cart_avail.WORDS["first"])
        holds, cart = sizing._holds(fresh)
        cart = dict(cart or {"holds": holds, "pay": None, "changing": None, "by": "robot", "run_id": None, "at": None})
        if how in ("pay_myself", "opened"):
            cart["pay_by"] = "member"
        else:
            cart.pop("pay_by", None)
        opened = db.jdump({"at": time.time(), "by": who}) if how == "opened" else None
        db.x(f"UPDATE trades SET meta=json_set(json_remove({sizing._meta_json()}, '$.cart_opened'), '$.cart', json(?)"
             + (", '$.cart_opened', json(?)" if opened else "") + "), updated_at=? WHERE id=?",
             (db.jdump(cart), *([opened] if opened else []), time.time(), tid))
        if how == "robot_pays" and gave_up(fresh):
            _put_record(tid, _tries_again(robot_record(fresh), time.time()))
    if how == "opened":
        stop(b, tid, "the member opened the cart to pay it")
        events.emit("supervisor", f"{who} opened the cart of portfolio #{tid} to pay it — no pay robot for it",
                    business_id=b["id"])
        said = ""
    elif how == "pay_myself":
        stop(b, tid, "the member pays it themselves")
        events.emit("supervisor", f"the member pays portfolio #{tid} themselves — no pay robot for it",
                    business_id=b["id"])
        said = WORDS["said_pay_myself"].format(tid=tid)
    else:
        no = _robot_takes(b, tid)
        if no:
            _take_back(b, fresh)
            raise HTTPException(409, WORDS["not_robots"].format(tid=tid, why=no))
        events.emit("supervisor", f"the member lets the robot pay portfolio #{tid} in its browser", business_id=b["id"])
        said = WORDS["said_robot_pays"].format(tid=tid)
    events.state(b["id"], "portfolios")
    return {"said": said}


def _robot_takes(b: dict, tid: int) -> str:
    from . import portfolio, sizing
    try:
        b = db.business(b["id"]) or b
        out, why = queue(b, portfolio._row(tid) or {"id": tid})
        if out in ("queued", "running", "waiting"):
            return ""
        t = portfolio._row(tid)
        cs = sizing.cart_state(t, b)
        if may_pay(b, t, cs) != "robot_browser":
            return WORDS["not_robots_rules"]
        if no := stands(b, t, cs):
            return no
        if out == "blocked" or out == "not_needed" and cs.get("state") != "matches":
            return ""
    except Exception as e:
        events.emit("error", f"portfolio #{tid}: the pay robot was not queued ({e})", business_id=b["id"])
        why = f"it could not be started ({type(e).__name__})"
    return WORDS["not_robots_why"].format(why=(why or "it did not start").rstrip("."))


def _take_back(b: dict, was: dict) -> None:
    from . import portfolio, sizing
    tid = was["id"]
    with db._write_lock:
        t = portfolio._row(tid)
        if not t:
            return
        if pay_by(was):
            cart = {**(_meta(t).get("cart") or {}), "pay_by": "member"}
            opened = _meta(was).get("cart_opened")
            db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.cart', json(?)"
                 + (", '$.cart_opened', json(?)" if opened else "") + "), updated_at=? WHERE id=?",
                 (db.jdump(cart), *([db.jdump(opened)] if opened else []), time.time(), tid))
        if gave_up(was) and robot_record(t).get("run_id") == robot_record(was).get("run_id"):
            _put_record(tid, robot_record(was))
    stop(b, tid, "the robot could not take it")


def _put_record(tid: int, rec: dict) -> None:
    from . import sizing
    db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.pay_robot', json(?)), updated_at=? WHERE id=?",
         (db.jdump(rec), time.time(), tid))



def _link(t: dict) -> str:
    return str(t.get("checkout_url") or t.get("cart_url") or "")


LIMIT_WHAT = "the limit you gave in the autopilot dialog"


def _cap(b: dict, t: dict) -> tuple[float | None, str]:
    from . import answer_router, sizing
    if sizing.budget_of(b) is not None:
        return None, ""
    lim = limit_of(b)
    if lim is not None:
        return float(lim), LIMIT_WHAT
    if sizing.active(t):
        return None, ""
    described = sizing.suggest_budget(str((b.get("params") or {}).get("budget_per_cycle") or ""))
    if described is not None:
        return float(described), "the budget per cycle your description gives"
    return float(answer_router.UNSIZED_FULL_MAX), "the most the app pays without a portfolio budget"


def _lines_wanted(t: dict, b: dict) -> dict[str, float]:
    from . import sizing
    size = sizing.active(t)
    if size:
        want = {str(r.get("key")): float(r.get("qty") or 0) for r in size.get("lines") or [] if isinstance(r, dict)}
    else:
        want = {k: float(q) for k, q in sizing.key_qty(t).items()}
    c = _meta(t).get("cart")
    out_rec = c.get("held_out") if isinstance(c, dict) else None
    left = set((out_rec or {}).get("keys") or []) if isinstance(out_rec, dict) else set()
    return {k: q for k, q in want.items() if k not in left and q > 0}


def _cost_of(t: dict, want: dict[str, float]) -> float:
    from . import sizing
    unit: dict[str, float] = {}
    for ln in t["lines"]:
        k = str(ln.get("key")) if ln.get("key") not in (None, "") else ""
        c = sizing._loose(ln.get("unit_cost"))
        if k and c is not None and k not in unit:
            unit[k] = float(c)
    return sum(q * unit.get(k, 0.0) for k, q in want.items())


def readiness(b: dict, t: dict, *, run_id: str | None = None) -> str | None:
    """Why the pay robot may not pay this portfolio now (words), or None — the app's checks before it queues one and before its pay check reads the page (never the page itself)."""
    from . import portfolio, sizing
    from .cleanup import parse_ts
    if not on(b):
        return "the robot does not pay in its browser here (autopilot, your consent and the market's checkout code)"
    t = portfolio._parse(t)
    if t["status"] not in portfolio.READY:
        return f"portfolio #{t['id']} is {portfolio._short(t)}"
    if portfolio.replaced_by(t):
        return f"portfolio #{t['id']} was replaced by portfolio #{portfolio.replaced_by(t)}, a newer proposal of its menu"
    if pay_by(t):
        return "the member pays this one themselves"
    from . import test_trades
    if test_trades.is_test(t):
        return "it is a test trade the member said yes to: the member pays it"
    pol = policy(b)
    if not _own_link(t, pol):
        return f"portfolio #{t['id']} has no {market_name(b, pol)} checkout link"
    if on_member_computer(b, _link(t)):
        return WORDS["member_rung"].format(market=market_name(b, pol))
    vu = parse_ts(_meta(t).get("valid_until"))
    if vu is not None and vu < time.time() + CLOSE_MARGIN_S:
        return "its session closes too soon (or closed) to pay it"
    rep = sizing.size_reply(t, b, run_id, pay_robot=True)
    if not rep["ready_to_pay"]:
        return rep.get("why") or "`hcb trade size` does not say ready_to_pay"
    cap, what = _cap(b, t)
    if cap is not None:
        total = _cost_of(t, _lines_wanted(t, b))
        if total > cap + sizing.EPS:
            if what == LIMIT_WHAT:
                return (f"its total {sizing.money(round(total, 2))} is over {sizing.money(cap)} ({what}) — outside "
                        "the member's consent: the member pays it or raises the limit")
            return (f"its total {sizing.money(round(total, 2))} is over {sizing.money(cap)} ({what}) and nobody sized "
                    "it — the member chooses a size or pays it")
    return None


def on_member_computer(b: dict, url: str | None = None) -> bool:
    from . import browser, cloud_browser
    if browser.on_member(b["id"]):
        return True
    try:
        return cloud_browser.rung_for(b["id"], url)[0] == cloud_browser.MEMBER if url else False
    except Exception:
        return True


def _close_items(b: dict, pol: dict) -> None:
    name = market_name(b, pol)
    titles = (WORDS["item_login"].format(market=name), WORDS["item_code"].format(market=name))
    where = ("business_id=? AND list='checklist' AND status='open' AND created_by='supervisor' AND title IN (?, ?)",
             (b["id"], *titles))
    if db.q1(f"SELECT id FROM tasks WHERE {where[0]} LIMIT 1", where[1]):
        db.x(f"UPDATE tasks SET status='done', updated_at=? WHERE {where[0]}", (time.time(), *where[1]))
        events.state(b["id"], "checklist")


NEEDS = "autopay_needs"


def needs_ref(b: dict) -> str:
    return f"autopay-needs:{b['market_id']}"


def tell_needs(b: dict, t: dict | None = None) -> None:
    """The one task for a login or a checkout code the pay robot lacks (member_tasks.py; one per business and market)."""
    b = db.business(b["id"])
    pol = policy(b) if b else None
    if not pol:
        return
    need = _needs(b, pol) if on(b) else []
    if not need:
        member_tasks.sync(NEEDS, b["id"], {}, done=on(b))
        return
    if t is None and not member_tasks.find(NEEDS, needs_ref(b), b["id"]):
        t = _waiting_cart(b)
        if t is None:
            return
    login, code = entries(b, pol)
    has = {"login": login_ok(login), "code": bool(code and code.get("has_secret"))}
    lacks = [k for k, there in has.items() if not there]
    what, words = " and ".join(need), WORDS["need_task_what"]
    member_tasks.put(
        NEEDS, needs_ref(b), WORDS["need_task"].format(market=market_name(b, pol),
                                                       what=" and ".join(words[k] for k in lacks)),
        WORDS["need_task_body"].format(name=b["name"], what=what), bid=b["id"], checklist=True,
        links=[{"title": WORDS["need_task_link"], "url": f"#/b/{b['id']}/settings?autopilot=1"}],
        about=db.jdump([need, (consent(b) or {}).get("at")]),
        bell=WORDS["notify_needs"].format(name=b["name"], tid=t["id"], what=what) if t else "")


def _waiting_cart(b: dict) -> dict | None:
    """A ready cart the pay robot would pay if it had the login and the code."""
    from . import portfolio, sizing
    for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') ORDER BY id",
                  (b["id"],)):
        t = portfolio._parse(r)
        if may_pay(b, t) == "robot_browser" and sizing.cart_state(t, b)["state"] == "matches":
            return t
    return None


def _needs_refuse(task: dict, op: str, answer: str) -> str | None:
    b = db.business(task["business_id"])
    if b and on(b) and _needs(b, policy(b)):
        return WORDS["need_task_done"] if op == "done" else None
    if b:
        tell_needs(b)
    return None if op == "dismiss" else member_tasks.WORDS["over"]


member_tasks.register(NEEDS, refuse=_needs_refuse, page=True, away=True)


def _browser_busy(b: dict) -> str | None:
    from . import browser, registration_run, sizing
    if browser.control(b["id"])["who"] == "human":
        return "the member drives the business's browser"
    if registration_run.browser_lock(b["id"], None):
        return "a registration is using the business's browser"
    if browser.robot_used(b["id"], sizing.BROWSER_BUSY_S, skip=lambda rid: sizing._role(rid).startswith(ROLE + ":")):
        return "another robot used the business's browser lately"
    runs = sizing._active_runs(b["id"])
    if any((r.get("role") or "").startswith(sizing.CART_ROLE + ":") for r in runs):
        return "a cart robot works on this business"
    return None


def queue(b: dict, t: dict) -> tuple[str, str]:
    """A pay robot for this portfolio when everything allows one (see the module's docstring)."""
    from . import orchestrator, portfolio, sizing
    b = db.business(b["id"]) or b
    if not on(b):
        return "not_needed", ""
    t = portfolio._row(t["id"]) or portfolio._parse(t)
    tid = t["id"]
    if active_run(b["id"], tid):
        return "running", ""
    rec = robot_record(t)
    n = int(rec.get("n") or 0)
    if n >= ATTEMPTS_MAX:
        return "tried", ""
    why = readiness(b, t)
    if why:
        return "not_needed", why
    if n and time.time() - float(rec.get("at") or 0) < RETRY_S:
        return "waiting", "the robot tries again in a moment"
    other = active_run(b["id"])
    if other:
        return "waiting", "another pay robot works on this business"
    pol = policy(b)
    need = _needs(b, pol)
    if need:
        tell_needs(b, t)
        return "needs", " and ".join(need)
    _close_items(b, pol)
    tell_needs(b)
    busy = _browser_busy(b)
    if busy:
        return "waiting", busy
    ok, why = sizing._may_run(b)
    if not ok:
        return "blocked", why
    login, code = entries(b, pol)
    sig = sizing.selection_sig(t)
    rid = orchestrator.queue_subtask(b, f"{ROLE}:{tid}", f"Pay portfolio #{tid} in the browser (checkout code)",
                                     pay_prompt(b, t, pol, login, code), meta={"pay_for": sig})
    if not rid:
        return "waiting", "a pay robot is already queued"
    with db._write_lock:
        fresh = portfolio._row(tid) or t
        r0 = robot_record(fresh)
        rec = {"n": int(r0.get("n") or 0) + 1, "at": time.time(), "run_id": rid, "for": sig, "outcome": "running",
               "runs": [*list(r0.get("runs") or [])[-4:], rid],
               "login": (login or {}).get("name") or "", "code": (code or {}).get("name") or "",
               **({"fresh": r0["fresh"]} if r0.get("fresh") else {})}
        db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.pay_robot', json(?)), updated_at=? WHERE "
             "id=?", (db.jdump(rec), time.time(), tid))
    events.emit("supervisor", f"the app's pay robot was asked to pay portfolio #{tid} in the business's browser with "
                              f"the member's checkout code (autopilot; attempt {rec['n']} of {ATTEMPTS_MAX})",
                business_id=b["id"], run_id=rid)
    events.state(b["id"], "portfolios")
    return "queued", ""


def pay_prompt(b: dict, t: dict, pol: dict, login: dict, code: dict) -> str:
    """The pay robot's task (never a link, a value or the code: names of Vault entries and selectors only)."""
    from . import prompts, sizing
    tid = t["id"]
    size = sizing.active(t)
    what = (f"the size in use ({sizing._n(size.get('n_lines') or 0, 'item')}, {sizing.money(size.get('total'))})"
            if size else "the full portfolio")
    host, s = pol["host"], pol["site"]
    user = f" (username “{login['username']}”)" if login.get("username") else ""
    text = f"""You are the app's PAY ROBOT for portfolio #{tid} on {market_name(b, pol)} ({what}). Autopilot is ON and the member
consented: pay its cart in this business's browser with the member's CHECKOUT CODE from the Vault — no money is
charged. Nothing else: never change the cart, never another portfolio, never the market's checkout API, never
`hcb browser eval`, never `hcb vault get`, never curl the site. On ANY doubt: `hcb blocked --reason cant --explain
'…'` (or `--reason need_user`) and end — the member then pays.

1. `hcb trade size --id {tid}` — `ready_to_pay` must be true; its `sig` is SIG. Not ready → `hcb blocked --reason cant
   --explain '<its why>'` and end.
2. Log in on the site's OWN login page: `hcb browser open {s}{pol['login_path']}`. Already logged in (the page shows
   an account and "log out" — `hcb browser text` or `hcb browser elements` read it; no image is needed)? Go on.
   Else `hcb browser type '{pol['login_user_selector']}' --vault "{login['name']}" --field username`,
   `hcb browser type '{pol['login_pass_selector']}' --vault "{login['name']}"`, `hcb browser press Enter`. The Vault
   login{user} is the only one. Never the cart page's register-or-log-in form, never a new account, never log
   anyone out.
3. `hcb browser open --portfolio {tid}` — the app checks that the browser is logged in to exactly the Vault login's
   account, then opens this portfolio's checkout link (never type or print a link). Refused (another account, not
   logged in) → `hcb blocked --reason need_user --explain '<its words>'` and end.
4. `hcb trade pay-check {tid}` — the app reads the page: the lines, the total, the sessions, the account. It must answer
   `ok`. A refusal → `hcb blocked --reason cant --explain '<its words>'` (a terms box: `--reason need_user`) and end.
5. Type the code: `hcb browser type '{pol['code_selector']}' --vault "{code['name']}"` (the {pol['code_label']} field). The
   code overrides the payment method: when the form shows card fields (a card method is selected), click
   `{pol['method_selector']}` first — never type card data, never tick a terms box.
6. Press Pay: `hcb browser click '{pol['pay_selector']}'` (“Pay … & place orders”).
7. AT ONCE (the confirmation shows once): `hcb trade commit {tid} --size SIG --paid-in-browser` — the app reads the
   confirmation and takes the screenshot itself. Refused → `hcb blocked --reason need_user --explain '<its words>'`.
8. `hcb done --summary 'Paid portfolio #{tid} with the checkout code — no money was charged'`.

The member may take the browser over at any time (a 423 reply): then stop — `hcb blocked --reason need_user
--explain 'the member took the browser'` — never wait in a loop. Site: {host}."""
    return prompts.action_prompt(text, None)


def stop(b: dict, tid: int, why: str, *, keep: str | None = None) -> int:
    n = 0
    for r in db.q("SELECT id FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running')",
                  (b["id"], f"{ROLE}:{int(tid)}")):
        if keep and r["id"] == keep:
            continue
        _stop_run(b, r["id"], why)
        n += 1
    if n:
        events.emit("supervisor", f"the pay robot of portfolio #{tid} was stopped: {why}", business_id=b["id"])
    return n


def stop_all(b: dict, why: str) -> int:
    n = 0
    for r in db.q("SELECT id FROM runs WHERE business_id=? AND role LIKE ? AND status IN ('queued','running')",
                  (b["id"], ROLE + ":%")):
        _stop_run(b, r["id"], why)
        n += 1
    if n:
        events.emit("supervisor", f"the pay robot was stopped: {why}", business_id=b["id"])
    return n


def _stop_run(b: dict, rid: str, why: str) -> None:
    from . import codex_runner
    codex_runner.stop(rid, why)
    run = db.q1("SELECT * FROM runs WHERE id=?", (rid,))
    if run and run["status"] not in ("queued", "running"):
        after_run(db.business(b["id"]) or b, run)


def _set_record(tid: int, **kv: Any) -> None:
    from . import portfolio, sizing
    with db._write_lock:
        t = portfolio._row(tid)
        if not t:
            return
        rec = {**robot_record(t), **kv}
        db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.pay_robot', json(?)) WHERE id=?",
             (db.jdump(rec), tid))


def after_run(b: dict, run: dict) -> None:
    try:
        from . import browser, portfolio, sizing
        m = re.match(rf"^{ROLE}:(\d+)$", run.get("role") or "")
        if not m:
            return
        tid = int(m.group(1))
        run = db.q1("SELECT * FROM runs WHERE id=?", (run["id"],)) or run
        with db._write_lock:
            t = portfolio._row(tid)
            rec = robot_record(t) if t else {}
            if run["id"] in (rec.get("ended") or []):
                browser.end_pay_mode(b["id"], run["id"])
                return
            end = browser.end_pay_mode(b["id"], run["id"])
            if t:
                _set_record(tid, ended=[*list(rec.get("ended") or [])[-5:], run["id"]])
        mine = end is not None
        posted = bool(end and end.get("posted"))
        maybe = bool(end and isinstance(end.get("posted"), dict) and end["posted"].get("maybe"))
        if not t or t["business_id"] != b["id"]:
            return
        t = portfolio._row(tid) or t
        meta = t["meta"]
        paid = meta.get("paid") if isinstance(meta.get("paid"), dict) else None
        if paid and paid.get("run_id") == run["id"]:
            _set_record(tid, outcome="paid")
            return
        why = " ".join(str(run.get("summary") or run.get("signal_reason") or run.get("error") or
                           "it did not say why").split())[:300]
        check = meta.get("pay_check") if isinstance(meta.get("pay_check"), dict) else {}
        checked = check.get("run_id") == run["id"]
        sent = robot_record(t).get("posted")
        posted = posted or (isinstance(sent, dict) and sent.get("run_id") == run["id"])
        if t["status"] not in portfolio.READY:
            _set_record(tid, outcome="moot", why=why)
            if (maybe or (checked and posted)) and t["status"] in ("committed", "open"):
                db.notify(b["id"], "warn", WORDS["notify_both"].format(name=b["name"], tid=tid))
            return
        if maybe or (checked and (posted or not mine)):
            sizing._hold_refused(db.business(b["id"]) or b, t, "pay_unconfirmed")
            _set_record(tid, outcome="unconfirmed", why=why)
            events.state(b["id"], "portfolios")
            return
        fresh = db.business(b["id"]) or b
        if pay_by(t) or not on(fresh) or fresh.get("status") == "archived":
            _set_record(tid, outcome="member", why=why)
            events.state(b["id"], "portfolios")
            return
        rec = robot_record(t)
        _set_record(tid, outcome="not_paid", why=why)
        if int(rec.get("n") or 0) >= ATTEMPTS_MAX and t["status"] in portfolio.READY and not portfolio.replaced_by(t):
            db.notify(b["id"], "warn", WORDS["notify_gave_up"].format(name=b["name"], tid=tid))
        events.state(b["id"], "portfolios")
    except Exception as e:
        events.emit("error", f"after the pay robot {run.get('id')}: {e}", business_id=b.get("id"))


_ITEM_PAY_RE = re.compile("^" + re.escape(WORDS["item_pay"]).replace(re.escape("{tid}"), r"(\d+)") + "$")


def one_card() -> int:
    from . import portfolio
    n = 0
    for r in db.q("SELECT id, business_id, title FROM tasks WHERE list='checklist' AND status='open' AND "
                  "created_by='supervisor' AND title LIKE 'Pay portfolio #% yourself%'"):
        m = _ITEM_PAY_RE.match(r["title"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if t and t["business_id"] == r["business_id"] and t["status"] in portfolio.READY:
            db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
                 "status='open'", (WORDS["one_card"], time.time(), r["id"]))
            events.state(r["business_id"], "checklist")
            n += 1
    return n


def put_away_pay_items(bid: str, tid: int) -> int:
    try:
        from . import codex_runner, portfolio
        t = portfolio._row(tid)
        if not t or t["business_id"] != bid or t["status"] in portfolio.READY:
            return 0
        title = WORDS["item_pay"].format(tid=int(tid))
        rows = db.q("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND "
                    "created_by='supervisor' AND title=?", (bid, title))
        if not rows:
            return 0
        placed = bool(t.get("committed_at"))
        said = f"(portfolio #{tid} {'placed' if placed else portfolio._short(t)})"
        n = 0
        for r in rows:
            n += codex_runner.claim("UPDATE tasks SET status=?, answer=COALESCE(answer, ?), updated_at=? WHERE id=? "
                                    "AND status='open'", ("done" if placed else "dismissed", said, time.time(), r["id"]))
        if n:
            events.state(bid, "checklist")
            events.state(bid, "tasks")
        return n
    except Exception as e:
        events.emit("error", f"portfolio #{tid}: its “pay it yourself” item was not put away: {e}", business_id=bid)
        return 0


def sweep() -> int:
    from . import browser
    n = 0
    for r in db.q("SELECT id, business_id, meta FROM trades WHERE status IN ('proposed','cart_ready','committed','open',"
                  "'expired','cancelled') AND json_valid(meta) AND json_extract(meta, '$.pay_robot.outcome')='running'"):
        rec = robot_record({"meta": db.jload(r["meta"], {})})
        rid = rec.get("run_id")
        run = db.q1("SELECT * FROM runs WHERE id=?", (rid,)) if rid else None
        b = db.business(r["business_id"])
        if not b or (run and run["status"] in ("queued", "running")):
            continue
        if not run:
            _set_record(r["id"], outcome="lost")
            continue
        if run["id"] not in (rec.get("ended") or []):
            after_run(b, run)
            n += 1
    for bid in list(browser._pay_mode):
        pm = browser.pay_state(bid) or {}
        run = db.q1("SELECT id, status FROM runs WHERE id=?", (pm.get("run_id"),)) if pm.get("run_id") else None
        if not run or run["status"] not in ("queued", "running"):
            b = db.business(bid)
            if b and run:
                after_run(b, db.q1("SELECT * FROM runs WHERE id=?", (run["id"],)) or run)
            browser.end_pay_mode(bid, pm.get("run_id"))
    return n


def cart_changed(b: dict, why: str) -> None:
    from . import browser
    try:
        if not browser._pay_mode:
            return
        pol = policy(b)
        browser.pay_invalidate(why, bid=b["id"], host=pol["host"] if pol else None)
    except Exception as e:
        events.emit("error", f"the pay checks were not invalidated ({e})", business_id=b.get("id"))


def on_cart(b: dict, t: dict) -> None:
    """A cart was just reported for this portfolio (`hcb trade cart`): its pay robot at once, when one may go."""
    try:
        if on(db.business(b["id"]) or b):
            queue(b, t)
    except Exception as e:
        events.emit("error", f"portfolio #{t.get('id')}: the pay robot was not queued ({e})", business_id=b.get("id"))


_tick_at = 0.0


def _unqueue_held(b: dict, t: dict) -> None:
    """A pay robot still queued whose cart is the member's by now (_held): it goes, so the two never pay the same cart when the hold ends."""
    from . import portfolio
    run = active_run(b["id"], t["id"])
    if not run or run["status"] != "queued":
        return
    t = portfolio._row(t["id"])
    if t and (why := _held(b, t)):
        unqueue(b, t["id"], why)


def unqueue(b: dict, tid: int, why: str) -> None:
    """The pay robot of portfolio `tid` goes while it is still queued."""
    from . import portfolio
    run = active_run(b["id"], tid)
    t = portfolio._row(tid)
    if not t or not run or run["status"] != "queued":
        return
    rec = robot_record(t)
    if rec.get("run_id") == run["id"]:
        _set_record(tid, n=max(0, int(rec.get("n") or 0) - 1))
    stop(b, tid, why)


def tick(now: float | None = None) -> None:
    global _tick_at
    now = time.time() if now is None else now
    _tick_at = now
    try:
        retire()
    except Exception as e:
        events.emit("error", f"the autopilot consent questions of before were not closed: {e}")
    try:
        one_card()
    except Exception as e:
        events.emit("error", f"the “pay it yourself” items of before were not closed: {e}")
    try:
        repair_limits()
    except Exception as e:
        events.emit("error", f"the budget and autopilot limit repair failed: {e}")
    try:
        sweep()
    except Exception as e:
        events.emit("error", f"the pay robots' sweep failed: {e}")
    marks = ",".join("?" for _ in POLICY_MARKETS)
    for b in db.q(f"SELECT * FROM businesses WHERE autopilot=1 AND status!='archived' AND market_id IN ({marks})",
                  POLICY_MARKETS):
        b = db.business(b["id"])
        if not b:
            continue
        try:
            tell_needs(b)
            if not on(b):
                continue
            fresh_tries(b)
            for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND "
                          "(COALESCE(cart_url,'')!='' OR COALESCE(checkout_url,'')!='') ORDER BY id", (b["id"],)):
                _unqueue_held(b, r)
                queue(b, r)
        except Exception as e:
            events.emit("error", f"the pay robot's tick failed: {e}", business_id=b["id"])
    from . import codex_runner, portfolio
    for r in db.q("SELECT id, business_id, role FROM runs WHERE role LIKE ? AND status IN ('queued','running')",
                  (ROLE + ":%",)):
        b = db.business(r["business_id"])
        if b and not on(b):
            stop_all(b, "the business no longer lets the robot pay in its browser")
            continue
        m = re.match(rf"^{ROLE}:(\d+)$", r["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        paid = (t or {}).get("meta", {}).get("paid") if t else None
        if b and t and t["status"] not in portfolio.READY and not (isinstance(paid, dict) and
                                                                  paid.get("run_id") == r["id"]):
            codex_runner.stop(r["id"], f"portfolio #{t['id']} is {portfolio._short(t)}")
            events.emit("supervisor", f"the pay robot of portfolio #{t['id']} was stopped: it is "
                                      f"{portfolio._short(t)}", business_id=b["id"])



def _role_of(run_id: str | None) -> str:
    r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,)) if run_id else None
    return str((r or {}).get("role") or "")


def command_refusal(cmd: str, body: Any, ctx: dict) -> str | None:
    if not ctx.get("run_id"):
        return None
    r = db.q1("SELECT role, status FROM runs WHERE id=?", (ctx["run_id"],))
    if not r or not str(r.get("role") or "").startswith(ROLE + ":"):
        return None
    if r["status"] not in ("queued", "running"):
        return f"this pay robot's run has ended ({r['status']}): do nothing more — end your turn"
    if cmd in ALLOWED:
        return None
    return (f"the pay robot only pays its portfolio in the browser: `hcb {cmd.replace('_', ' ')}` is not its — "
            "end with `hcb blocked --reason cant --explain '…'` if something else is needed")


def browser_lock(bid: str | None, run_id: str | None) -> str | None:
    if not bid:
        return None
    run = active_run(bid)
    if not run or (run_id and run["id"] == run_id):
        return None
    if run["status"] == "queued":
        return None
    return WORDS["lock"]


def pay_robot_of(ctx: dict) -> int | None:
    """The portfolio whose pay robot is the caller's run, else None."""
    m = re.match(rf"^{ROLE}:(\d+)$", _role_of(ctx.get("run_id")))
    return int(m.group(1)) if m else None


def guard_on(ctx: dict, b: dict) -> None:
    """A pay robot's browser command: its business's browser is in pay mode (browser.pay_mode) — the code from the Vault (in this process only) for the pay form's check."""
    from . import browser, vault
    tid = pay_robot_of(ctx)
    if tid is None:
        return
    pol = policy(b)
    if not pol:
        return
    login, code = entries(b, pol)
    value = vault.secret(code["name"]) if code else ""
    site_guard(b, pol)
    browser.pay_mode(b["id"], {"run_id": ctx["run_id"], "tid": tid, "host": pol["host"], "pay_re": pol["pay_path_re"],
                               "code_param": pol["code_param"], "code": value, "login_path": pol["login_path"],
                               "user": str((login or {}).get("username") or "").strip().lower()})


def site_guard(b: dict | None, pol: dict | None = None) -> None:
    from . import browser
    if not b:
        return
    paths = MEMBER_PATHS.get(str(b.get("market_id") or ""))
    if not paths:
        browser.site_guard(b["id"], None)
        return
    try:
        pol = pol or policy(b)
    except Exception:
        pol = None
    browser.site_guard(b["id"], {"host": pol["host"], "paths": paths} if pol and paths else None)


def account_refusal(b: dict, tid: int, pid: int | None) -> str | None:
    from . import browser
    if pid != tid:
        return f"the pay robot opens only portfolio #{tid}'s checkout (`hcb browser open --portfolio {tid}`)"
    from . import cart_avail
    if short := cart_avail.refusal(_row(tid)):
        return f"{short} — never open the cart: `hcb blocked --reason cant --explain 'the member chooses first'`"
    pol = policy(b)
    if not pol:
        return "this business's market has no checkout the robot may pay with a code"
    login, _code = entries(b, pol)
    want = str((login or {}).get("username") or "").strip().lower()
    if not login_ok(login):
        return (f"the Vault has no complete {market_name(b, pol)} login (its e-mail as the username and its password): "
                "never open the cart — `hcb blocked --reason need_user --explain 'the Vault login is incomplete'`")
    try:
        got = browser.call("account_email", business_id=b["id"], url=pol["site"] + pol["account_path"],
                           timeout=40).get("email")
    except Exception as e:
        return f"the app could not read which account is logged in on {pol['host']} ({type(e).__name__}) — never open the cart"
    got = str(got or "").strip().lower()
    if not got:
        return (f"the browser is not logged in on {pol['host']}: log in first on {pol['site']}{pol['login_path']} with the "
                "Vault login (step 2) — never the cart page's register-or-log-in form")
    if got != want:
        return (f"the browser is logged in to another {market_name(b, pol)} account than the Vault login's — opening "
                "this cart link would tie this workspace's agent to that account for good: never open it, never log "
                "anyone out — `hcb blocked --reason need_user --explain 'another account is logged in'`")
    return None


def record_guard(ctx: dict, b: dict) -> list[str]:
    from . import browser
    tid = pay_robot_of(ctx)
    if tid is None:
        return []
    aborted = browser.take_pay_aborts(b["id"])
    for why in aborted:
        events.emit("supervisor", f"the pay guard stopped a request of the pay robot (portfolio #{tid}): {why}",
                    business_id=b["id"], run_id=ctx.get("run_id"))
    pm = browser.pay_state(b["id"]) or {}
    if pm.get("posted") and pm.get("run_id") == ctx.get("run_id"):
        rec = robot_record(_row(tid) or {})
        sent = rec.get("posted")
        if not (isinstance(sent, dict) and sent.get("run_id") == ctx.get("run_id")):
            _set_record(tid, posted={"run_id": ctx.get("run_id"), "at": pm["posted"]["at"]})
    return aborted


def _row(tid: int) -> dict | None:
    from . import portfolio
    return portfolio._row(tid)


def _refuse(words: str) -> None:
    raise HTTPException(409, words)


def check_page(b: dict, t: dict, pol: dict, facts: dict, login: dict | None) -> tuple[str | None, dict]:
    """(why the page may not be paid — None when it may, the figures {lines, cost, fees, deadline}) — pure: the facts `browser.pay_read` returned for the business's current page."""
    from . import browser, sizing
    url = str(facts.get("url") or "")
    link = _link(t)
    if not (browser.same_site(browser.host_of(url), pol["host"])
            and urllib.parse.urlsplit(url).path.rstrip("/") == urllib.parse.urlsplit(link).path.rstrip("/")):
        return (f"the page is not portfolio #{t['id']}'s checkout link — open it with `hcb browser open --portfolio "
                f"{t['id']}`"), {}
    if facts.get("not_your_cart"):
        return ("the market says this cart belongs to another account holder (“Not your cart”): the member pays it or "
                "checks which account the workspace's agent belongs to"), {}
    if facts.get("guest_form") or facts.get("logged_out"):
        return (f"the browser is not logged in: log in on {pol['host']}{pol['login_path']} with the Vault login first "
                "(never the cart page's register-or-log-in form)"), {}
    want_user = str((login or {}).get("username") or "").strip().lower()
    email = str(facts.get("account_email") or "").strip().lower()
    if not want_user:
        return "the Vault login has no username (the account's e-mail): the app cannot tell which account pays", {}
    if not email:
        return f"the app could not read which account is logged in on {pol['host']} (its account page)", {}
    if email != want_user:
        return ("the browser is logged in to another account than the Vault login's — never pay from it, never log "
                "it out: the member checks"), {}
    if facts.get("purchase") or not facts.get("trade_cart"):
        return ("this is not a trade cart (the market shows a purchase cart or “Not a trade.”): paying would buy goods "
                "outright — the member decides"), {}
    if facts.get("terms_box"):
        return (f"{market_name(b, pol)} asks to accept new terms on the pay form: they are the member's to accept — "
                "never tick the box"), {"terms": True}
    if not facts.get("code_field"):
        return f"the pay form has no {pol['code_label']} field", {}
    lines = [ln for ln in facts.get("lines") or [] if isinstance(ln, dict)]
    stale = [ln.get("key") for ln in lines if ln.get("stale")]
    if stale:
        return (f"{sizing._n(len(stale), 'line')} of the cart {'is' if len(stale) == 1 else 'are'} stale (their session "
                "closed): the cart must be rebuilt first"), {}
    want = _lines_wanted(t, b)
    got: dict[str, float] = {}
    for ln in lines:
        k = str(ln.get("key") or "")
        got[k] = got.get(k, 0.0) + float(ln.get("qty") or 0)
    if set(got) != set(want) or any(abs(got[k] - want[k]) > 1e-6 for k in want):
        extra = sorted(set(got) - set(want))
        missing = sorted(set(want) - set(got))
        diff = [k for k in want if k in got and abs(got[k] - want[k]) > 1e-6]
        parts = ([f"{len(extra)} line(s) not of this portfolio's size (another portfolio's items share the cart?)"]
                 if extra else []) + ([f"{len(missing)} line(s) missing"] if missing else []) + \
            ([f"{len(diff)} line(s) at another quantity"] if diff else [])
        return "the cart on the page does not hold exactly the size in use: " + "; ".join(parts), {}
    cost = round(sum(float(ln.get("qty") or 0) * float(ln.get("unit_cost") or 0) for ln in lines), 2)
    ours = round(_cost_of(t, want), 2)
    if abs(cost - ours) > max(TOLERANCE_USD, TOLERANCE_PCT * ours):
        return (f"the cart's lines cost {sizing.money(cost)} on the page, the size {sizing.money(ours)}: the prices "
                "changed — the member decides"), {}
    closes = facts.get("closes") or {}
    soon = []
    deadline = None
    for ln in lines:
        at = closes.get(str(ln.get("market") or ""))
        if at is None:
            soon.append(str(ln.get("market") or "?"))
            continue
        deadline = at if deadline is None else min(deadline, at)
        if float(at) < time.time() + CLOSE_MARGIN_S:
            soon.append(str(ln.get("market")))
    if soon:
        return (f"the session of {', '.join(sorted(set(soon)))} closes in less than {CLOSE_MARGIN_S // 60} minutes (or "
                "the page does not say when): too late to pay it safely"), {}
    return None, {"lines": [{"key": k, "qty": want[k]} for k in sorted(want)], "n": len(want), "cost": cost,
                  "deadline": deadline, "button": str(facts.get("pay_button") or "")[:80]}


def pay_check(ctx: dict, body: dict) -> dict:
    """`hcb trade pay-check ID` — the pay robot of THIS portfolio only."""
    from . import browser, portfolio, sizing
    from .agent_api import Bad, Locked, _b, _emit
    b = _b(ctx)
    tid = portfolio._int(body.get("id"))
    if tid is None:
        raise Bad("id: the portfolio number (hcb trade pay-check ID)")
    if pay_robot_of(ctx) != tid:
        raise Bad(f"only the app's pay robot of portfolio #{tid} checks its checkout page")
    t = portfolio._row(tid)
    if not t or t["business_id"] != b["id"]:
        raise Bad(f"id: portfolio #{tid} is not a portfolio of this business")
    if browser.control(b["id"])["who"] == "human":
        ok, why = browser.robot_may("pay_check", b["id"])
        raise Locked(why, browser.control(b["id"]))
    why = readiness(b, t, run_id=ctx.get("run_id"))
    if why:
        _emit(ctx, "tool", f"pay check of portfolio #{tid}: refused — {why}")
        _refuse(f"do not pay portfolio #{tid}: {why}")
    pol = policy(b)
    login, code = entries(b, pol)
    if not login_ok(login) or not code or not code.get("has_secret"):
        _refuse(f"do not pay portfolio #{tid}: the Vault has no complete {market_name(b, pol)} login (its e-mail as the "
                "username) or no checkout code")
    guard_on(ctx, b)
    try:
        facts = browser.call("pay_read", business_id=b["id"], timeout=60,
                             account_url=pol["site"] + pol["account_path"])
    except browser.HumanInControl as e:
        raise Locked(str(e), browser.control(b["id"]))
    except Exception as e:
        _refuse(f"do not pay portfolio #{tid}: the app could not read the page ({type(e).__name__})")
    why, fig = check_page(b, t, pol, facts, login)
    if why:
        if fig.get("terms"):
            name = market_name(b, pol)
            title = WORDS["item_terms"].format(market=name, host=pol["host"])
            if not db.q1("SELECT id FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND title=?",
                         (b["id"], title)):
                db.insert("tasks", {"business_id": b["id"], "list": "checklist", "title": title,
                                    "body": WORDS["item_terms_body"].format(market=name, host=pol["host"]),
                                    "links": db.jdump([{"title": pol["host"], "url": pol["site"]}]), "owner": "user",
                                    "category": "registration", "status": "open", "created_by": "supervisor",
                                    "created_at": time.time(), "updated_at": time.time()})
                events.state(b["id"], "checklist")
        _emit(ctx, "tool", sizing.mask_cart_links(f"pay check of portfolio #{tid}: refused — {why}"))
        _refuse(f"do not pay portfolio #{tid}: {why}")
    sig = sizing.selection_sig(t)
    page_path = urllib.parse.urlsplit(str(facts.get("url") or "")).path
    rec = {"at": time.time(), "run_id": ctx.get("run_id"), "sig": sig, "n": fig["n"], "cost": fig["cost"],
           "deadline": fig["deadline"]}
    db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.pay_check', json(?)) WHERE id=?",
         (db.jdump(rec), tid))
    browser.pay_checked(b["id"], ctx["run_id"], page_path, sig)
    _emit(ctx, "tool", f"pay check of portfolio #{tid}: ok — {sizing._n(fig['n'], 'line')}, {sizing.money(fig['cost'])}")
    return {"ok": True, "id": tid, "sig": sig, "lines": fig["lines"], "cost": fig["cost"],
            "fees": "the market adds its fulfilment fee per unit and, once a month, its participation fee — counted "
                    "by the code, not charged", "deadline": fig["deadline"],
            "note": (f"Now type the code (`hcb browser type '{pol['code_selector']}' --vault \"{code['name']}\"`), "
                     f"click `{pol['method_selector']}` when card fields show, press Pay (`hcb browser click "
                     f"'{pol['pay_selector']}'`) within "
                     f"{browser.PAY_CHECK_TTL_S} s, then at once `hcb trade commit {tid} --size {sig} "
                     "--paid-in-browser`.")}



def read_proof(b: dict, t: dict, run_id: str | None) -> dict:
    """What the page says right after the pay robot pressed Pay — read by the app BEFORE the commit's lock (the browser worker writes the screenshot row) — and the app's own screenshot."""
    from . import browser
    if browser.control(b["id"])["who"] == "human":
        return {"human": True}
    try:
        facts = browser.call("pay_read", business_id=b["id"], timeout=60)
        shot = browser.call("shot", business_id=b["id"], run_id=run_id, timeout=60)
        return {"facts": facts, "shot": shot.get("screenshot_id"), "at": time.time()}
    except Exception as e:
        return {"error": f"{type(e).__name__}"}


def proof_refusal(b: dict, t: dict, run_id: str | None, proof: dict | None, flagged: bool) -> str | None:
    """Under the commit's lock: why the pay robot's commit is not recorded (the words — the caller holds it, `pay_unproven`), or None."""
    from . import browser
    tid = t["id"]
    if not flagged:
        return ("say how you paid: `hcb trade commit ID --size SIG --paid-in-browser` — the app reads the confirmation "
                "itself; never pay again")
    if not proof or proof.get("human"):
        return "the member drives the browser: the app cannot read the confirmation — never pay again"
    if proof.get("error") or not isinstance(proof.get("facts"), dict):
        return f"the app could not read the page after Pay ({proof.get('error') or 'nothing read'}) — never pay again"
    pol = policy(b) or DEFAULT_POLICIES.get(b.get("market_id") or "") or {}
    f = proof["facts"]
    url = str(f.get("url") or "")
    if not (browser.same_site(browser.host_of(url), pol.get("host") or browser.host_of(pol.get("site")))
            and urllib.parse.urlsplit(url).path.rstrip("/") == urllib.parse.urlsplit(_link(t)).path.rstrip("/")):
        return (f"the page is not portfolio #{tid}'s checkout link after Pay: the app cannot see the market's "
                "confirmation — never pay again")
    oks = [str(x) for x in f.get("flash_ok") or []]
    good = next((x for x in oks if pol.get("success_text") and pol["success_text"] in x), None)
    if not good:
        err = "; ".join(str(x) for x in f.get("flash_error") or [])[:200]
        return ("the page shows no confirmation that the checkout code paid it" + (f" (it says: {err})" if err else "")
                + " — never pay again")
    if "credited" in good or "back in the cart" in good:
        return "the market credited part of it back (a session closed meanwhile) — the member checks what was placed"
    m = _FUNDED_RE.search(good)
    check = _meta(t).get("pay_check") if isinstance(_meta(t).get("pay_check"), dict) else {}
    n = int(check.get("n") or 0)
    if not m or (n and int(m.group(1)) != n):
        return (f"the market funded {m.group(1) if m else 'an unknown number of'} order(s), the pay check counted "
                f"{n} line(s) — the member checks what was placed")
    return None


def paid_record(t: dict, run_id: str | None, proof: dict) -> dict:
    good = next((str(x) for x in (proof.get("facts") or {}).get("flash_ok") or [] if "No money was charged" in str(x)),
                "")
    m, a, fee = _FUNDED_RE.search(good), _AMOUNT_RE.search(good), _FEE_RE.search(good)

    def num(x):
        try:
            return float(x.group(1).replace(",", "")) if x else None
        except ValueError:
            return None
    return {"by": "robot", "in": "browser", "via": "code", "no_money": True,
            "funded": int(m.group(1)) if m else None, "amount": num(a), "fee_counted": num(fee),
            "shot": proof.get("shot"), "at": time.time(), "run_id": run_id}


NO_MONEY_SQL = "COALESCE(json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.paid.no_money'), 0)"
NO_MONEY_LABEL = "paid with a checkout code — no money"


def no_money(t: dict) -> bool:
    """Whether the portfolio was paid with a checkout code (no money moved): NO_MONEY_SQL's rule in Python."""
    p = _meta(t).get("paid")
    return isinstance(p, dict) and bool(p.get("no_money"))


def paid_view(t: dict) -> dict | None:
    """The card's line for a portfolio the robot paid in its browser (portfolios.js), else None."""
    p = _meta(t).get("paid")
    if not isinstance(p, dict) or p.get("in") != "browser":
        return None
    shot = p.get("shot")
    return {"label": WORDS["paid"], "at": p.get("at"),
            "shot": {"label": WORDS["paid_shot"], "url": f"api/screenshots/{int(shot)}"} if shot else None}



def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    from . import portfolio
    try:
        f = repair_limit(b, now, apply)
        if f:
            out.append(f)
            if f["applied"]:
                b = db.business(b["id"]) or b
    except Exception as e:
        events.emit("error", f"the budget and autopilot limit repair failed: {e}", business_id=b["id"])
    live = on(b)
    for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready','committed','open') "
                  f"AND (json_type(CASE WHEN json_valid(meta) THEN meta ELSE '{{}}' END, '$.pay_robot') = 'object' OR "
                  "json_type(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.paid') = 'object') ORDER BY id",
                  (b["id"],)):
        t = portfolio._parse(r)
        rec = robot_record(t)
        paid = t["meta"].get("paid") if isinstance(t["meta"].get("paid"), dict) else None
        if paid and paid.get("in") == "browser" and not paid.get("shot"):
            out.append({"check": "browser_pay", "problem": "A portfolio recorded as paid in the browser has no "
                        "screenshot", "evidence": f"portfolio #{t['id']}: meta.paid without a screenshot",
                        "fix": "none — check the market's orders for it", "applied": False})
        if live and not pay_by(t) and t["status"] in portfolio.READY and rec.get("outcome") in ("not_paid",) and \
                not active_run(b["id"], t["id"]):
            n = int(rec.get("n") or 0)
            out.append({"check": "browser_pay", "problem": "The pay robot ended without paying a portfolio",
                        "evidence": f"portfolio #{t['id']}: {n} attempt(s) — “{str(rec.get('why') or '')[:160]}”",
                        "fix": ("none — the member pays it (its card says so)" if n >= ATTEMPTS_MAX else
                                "none — the app tries once more"), "applied": False})
    items = [(r, int(m.group(1))) for r in db.q(
        "SELECT id, title FROM tasks WHERE business_id=? AND list='checklist' AND status='open' AND created_by='supervisor' "
        "AND title LIKE 'Pay portfolio #% yourself%' ORDER BY id", (b["id"],)) if (m := _ITEM_PAY_RE.match(r["title"] or ""))]
    for r, tid in items:
        t = portfolio._row(tid)
        if t and t["status"] in portfolio.READY:
            continue
        what = (f"portfolio #{tid} is {portfolio._short(t)}" if t else f"portfolio #{tid} is gone")
        done = bool(apply and t and put_away_pay_items(b["id"], tid))
        out.append({"check": "browser_pay", "problem": "A “pay it yourself” item is still open for a portfolio that is "
                    "no longer ready", "evidence": f"checklist #{r['id']} “{r['title'][:120]}” — {what}",
                    "fix": ("put it away (done: it was placed)" if t and t.get("committed_at") else
                            "put it away (nothing is left to pay)") if t else "none — the member removes it",
                    "applied": done})
    run = active_run(b["id"])
    if run and not live:
        if apply:
            stop_all(b, "the business no longer lets the robot pay in its browser")
        out.append({"check": "browser_pay", "problem": "A pay robot runs for a business that no longer lets it pay",
                    "evidence": f"run {run['id'][:8]} ({run['role']})", "fix": "stopped it", "applied": apply})
    if needs_review(b):
        ready = db.q1("SELECT id FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND "
                      "(COALESCE(cart_url,'')!='' OR COALESCE(checkout_url,'')!='') ORDER BY id LIMIT 1", (b["id"],))
        if ready:
            out.append({"check": "browser_pay", "problem": f"{SWITCH['card_review']} — {SWITCH['review_label']}",
                        "evidence": f"autopilot ON, no consent of the autopilot dialog; portfolio #{ready['id']}'s cart "
                                    "is ready (the member pays it)",
                        "fix": f"none — the Settings card and the portfolio's card say “{SWITCH['review_label']}” (no "
                               "task, no question, no notification)", "applied": False})
    return out


def needs_review(b: dict | None) -> bool:
    if not b or not b.get("autopilot") or consent(b) or b.get("status") == "archived":
        return False
    if not config.CERTIFIED_KEY_FILE.exists() or _demo():
        return False
    return policy(b) is not None


def card_line(b: dict | None, t: dict) -> dict | None:
    from . import portfolio
    try:
        if not b or not b.get("autopilot") or t.get("status") not in portfolio.READY or pay_by(t):
            return None
        if needs_review(b):
            return {"kind": "review", "text": SWITCH["card_review"],
                    "button": {"label": SWITCH["review_label"], "tip": SWITCH["review_tip"]}}
        if not on(b) or may_pay(b, t) != "robot_browser":
            return None
        need = _needs(b, policy(b))
        if need:
            return {"kind": "needs", "text": SWITCH["card_needs"].format(what=" and ".join(need)),
                    "button": {"label": SWITCH["add_label"], "tip": SWITCH["add_tip"]}}
    except Exception:
        return None
    return None


def screen(b: dict) -> dict | None:
    pol = policy(b)
    if not pol:
        return None
    c = consent(b)
    rec = consent_record(b)
    run = active_run(b["id"])
    need = _needs(b, pol) if c and b.get("autopilot") else []
    lim = limit_of(b)
    return {"on": on(b), "autopilot": bool(b.get("autopilot")), "consent": bool(c),
            "version": _version(rec) or None, "scope": scope_of(rec), "limit": lim,
            "line": settings_view(b, switch=False)["line"], "review": needs_review(b),
            "needs": need, "paying": run["role"] if run else None}


def _cannot(b: dict) -> str:
    """Why `on(b)` is false although the member consented (autopilot is ON, a policy): the words."""
    if not config.CERTIFIED_KEY_FILE.exists():
        return ("this workspace has no certified agent identity — its carts would be purchases, which the robot never "
                "pays")
    try:
        from . import demo
        if demo.on():
            return "the app runs as a demo"
    except Exception:
        pass
    return "the market's checkout cannot be paid with a code here"


def settings_view(b: dict, *, switch: bool = True) -> dict:
    pol = policy(b)
    out: dict[str, Any] = {"policy": bool(pol), "on": on(b), "line": "", "button": None, "dialog": None}
    if switch:
        out.update(consent=consent_words(b), switch=switch_view(b))
    if not b.get("autopilot"):
        return out
    rec = consent_record(b)
    lim = limit_of(b)
    lw = f", at most {_money(lim)} per portfolio" if lim is not None else ""
    change = {"label": SWITCH["change_label"], "tip": SWITCH["change_tip"]}
    if not pol:
        if rec:
            from .sizing import _ago
            out["line"] = SWITCH["settings_plain"].format(limit=lw, when=_ago(rec.get("at")))
            out["dialog"] = change
        return out
    name = market_name(b, pol)
    c = consent(b)
    if c:
        from .sizing import _ago
        if out["on"]:
            need = _needs(b, pol)
            out["line"] = WORDS["settings_on"].format(market=name, when=_ago(c.get("at")), limit=lw) + \
                (" " + WORDS["settings_needs"].format(what=" and ".join(need)) if need else "")
        else:
            out["line"] = WORDS["settings_cannot"].format(market=name, when=_ago(c.get("at")), why=_cannot(b))
        out["button"] = {"label": WORDS["settings_stop"], "tip": WORDS["settings_stop_tip"], "consent": False}
        out["dialog"] = change
    else:
        out["line"] = SWITCH["settings_review"]
        out["dialog"] = {"label": SWITCH["review_label"], "tip": SWITCH["review_tip"]}
        out["button"] = {"label": WORDS["settings_allow"], "tip": WORDS["settings_allow_tip"], "consent": True,
                         "confirm": {"title": WORDS["consent_title"].format(market=name),
                                     "text": _browser_words(b, pol), "ok": WORDS["consent_ok"],
                                     "tip": WORDS["consent_tip"]}}
    return out



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/autopay")
def get_autopay(bid: str):
    return settings_view(_biz(bid))


@router.post("/api/businesses/{bid}/autopay")
def post_autopay(bid: str, request: Request, body: dict = Body(default={})):
    b = _biz(bid)
    c = caller.of(request)
    want = body.get("consent")
    if want not in (True, False):
        raise HTTPException(422, {"errors": ["consent: true (the robot pays in its browser) | false (you pay)"]})
    pol = policy(b)
    if want:
        if c["agent"]:
            raise HTTPException(403, WORDS["agent_refused"].format(who=c["label"][:1].upper() + c["label"][1:],
                                                                   market=market_name(b, pol)))
        if not b.get("autopilot"):
            raise HTTPException(409, WORDS["no_autopilot"].format(name=b["name"]))
        if not pol:
            raise HTTPException(409, WORDS["no_policy"])
        record_consent(b, c["label"], "the Settings card")
        said = WORDS["said_allow"].format(market=market_name(b, pol))
    else:
        rec = consent_record(b)
        if rec and _version(rec) >= CONSENT_VERSION:
            _store_consent(bid, {**rec, "scope": [s for s in scope_of(rec) if s not in BROWSER_SCOPE],
                                 "browser_stopped": {"at": time.time(), "by": c["label"]}})
        else:
            _drop_consent(bid)
        _close_question(bid, f"(answered elsewhere: {c['label']} stopped it)")
        stop_all(b, f"{c['label']} stopped the robot paying in its browser")
        events.emit("supervisor", f"the robot no longer pays carts in its browser (by {c['label']})", business_id=bid)
        _after_switch(bid)
        said = WORDS["said_off"]
    return {"ok": True, "said": said, **settings_view(db.business(bid) or b)}


@router.post("/api/businesses/{bid}/autopay/use_login")
def post_use_login(bid: str, request: Request, body: dict = Body(default={})):
    b = _biz(bid)
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, SWITCH["use_agent_refused"].format(who=c["label"][:1].upper() + c["label"][1:]))
    name = str(body.get("name") or "").strip()
    if not name or name.startswith("__"):
        raise HTTPException(422, {"errors": ["name: the Vault login to use"]})
    return {"ok": True, **use_login(b, name, c["label"])}


def register_agent_commands() -> None:
    """`hcb trade pay-check ID` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    handler("trade_pay_check")(pay_check)
