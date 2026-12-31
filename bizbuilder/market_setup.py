"""Markets set up by the member's own agent (Claude Code, Codex, ChatGPT…) from a conversation."""
from __future__ import annotations

import decimal
import hashlib
import json
import math
import pathlib
import re
import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import (account, businesses, caller, config, connect, db, events, exit_policy, instrument, markets, ops, prompts,
               schemas, secretscan, vault)

router = APIRouter()

VERSION = 1
DEFINITION_MAX = 200_000
BODY_MAX = 4 * DEFINITION_MAX
DAILY_LIMIT = 5
STUCK_S = 600
LONG_WARN = 600
EXCERPT = 1500
OUTCOMES_MAX = 2000
OUTCOMES_LINE = 300
DEFINITION_FILE = prompts.MARKET_DEFINITION_FILE
DOOR = "agent"
EXECUTION_KINDS = {
    "cart": "the robot fills the market's cart; the member pays at its checkout",
    "checkout": "the robot prepares a checkout or order link; the member completes it",
    "api": "orders are placed through the market's API (by the robot only with autopilot on)",
    "manual": "the member places every order by hand, from the robot's order sheet",
    "simulated": "no real orders: outcomes are simulated (a test of the loop)",
    "none": "not known yet — the robot researches how a trade is placed",
}
CREDENTIAL_KINDS = ("api_key", "login", "note")
ONE_LINE = r"^[^\r\n]*$"
URL_PATTERN = r"^https?://[^\s\"<>\\\x00-\x1f\x7f-\x9f]+$"
KEY_PATTERN = r"^[A-Za-z0-9._-]{8,64}$"
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/\-\[\]]{0,79}$"
VAULT_NAME_PATTERN = r"^(?!__)[^\x00-\x1f\x7f-\x9f\u2028\u2029]{1,60}$"
URL_RE = re.compile(URL_PATTERN, re.I)
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
LINE_BREAKS = re.compile(r"\r\n|[\r\u2028\u2029\u0085]")
TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
URL_MAX = 2000

db.register_schema("""
CREATE TABLE IF NOT EXISTS market_setups (
  key TEXT PRIMARY KEY,
  definition_hash TEXT NOT NULL,
  definition TEXT NOT NULL DEFAULT '{}',
  market_id TEXT,
  business_id TEXT,
  by TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'creating',
  error TEXT,
  boot TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS market_setups_created ON market_setups(created_at);
""")
db.ensure_column("market_setups", "boot", "TEXT NOT NULL DEFAULT ''")
BOOT_ID = uuid.uuid4().hex[:12]


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "an unknown time"



CARD = {
    "title": "Set up a market with your agent",
    "badge": "AGENT",
    "text": ("Designed a market in a conversation with Claude, ChatGPT or Codex? Paste one prompt into that "
             "conversation: your agent sets the market up here, starts its robot and watches the discovery with "
             "you."),
    "button": "Get the prompt",
    "tip": ("Open the prompt for your own agent — and a box for a market definition it wrote. Nothing is created "
            "until you agree to the summary it shows you."),
}
NOT_LOGGED_IN = "log in or choose local testing first"
AGENT_BADGE = "Set up by your own agent (Claude, ChatGPT, Codex…) from a market definition."
ARCHIVE_HINT = ("Or archive a market you are not pursuing (Resources → Archive): it stops using the machine, and "
                "nothing of it is deleted.")
KEY_REUSED = ("This setup_key was used for a different definition — use a new setup_key for this one (a retry of "
              "the same setup sends the same definition with the same key).")
KEY_REUSED_DONE = ("This setup_key already set up “{name}” ({bid}) from a different definition. To change that "
                   "business, open its page — an agent uses its own guide: GET api/businesses/{bid}/agent-guide "
                   "(its description, parameters, a steer); a second market is not the way. To set up another "
                   "market from this definition, give it a new setup_key (or leave setup_key out).")
IN_FLIGHT = ("This setup is being created right now (since {ago}) — wait a minute and send it again: the answer is "
             "then its result.")
LEFT_BEHIND = ("An earlier attempt of this setup stopped half-way and left the business “{name}” ({bid}), whose "
               "setup may be incomplete — check it on its page and delete it if it is not wanted; to set the market "
               "up again, send the definition with a new setup_key.")
GONE = ("The business this setup made, “{name}” ({bid}), was deleted since — to set the market up again, send the "
        "definition with a new setup_key.")
FAILED = ("Setting the market up failed: {error}. Nothing was kept — sending the same definition again is safe.")
HEAL_FAILED = ("This setup stopped half-way when the app stopped, and closing it failed now: {error}. Nothing new "
               "was made — sending the same definition again tries again.")
STOPPED = ("an earlier attempt of this setup stopped half-way when the app stopped — nothing of it is kept; Create "
           "sets it up afresh")
FAILED_BEFORE = "an earlier attempt with this setup_key failed ({error}) and was undone — Create tries again"
MEMBER, AN_AGENT = caller.MEMBER, caller.UNNAMED


def card_words() -> dict:
    return dict(CARD)


def badge_words() -> dict:
    """The store's badge legend gains AGENT (the /api/markets answer's `badges`)."""
    return {"AGENT": AGENT_BADGE}


def dialog_words(u: dict) -> dict:
    """Every word of the card's dialog besides the prompt itself (`u`: connect.links)."""
    local = u["mode"] == "local"
    return {
        "title": CARD["title"], "badge": CARD["badge"],
        "intro": ("You talked a market through with your own agent — Claude, ChatGPT, Codex or another. Give it the "
                  "prompt below in that same conversation: it connects to this app, writes the market definition "
                  "from what you discussed — where the deals come from, and how their outcomes can be learned —, "
                  "shows you a summary, and creates the market and its business once you agree. Then it watches the "
                  "robot discover the market and helps it."),
        "tabs": [{"key": "prompt", "label": "Prompt for your agent",
                  "tip": "The prompt to paste into the conversation where you designed the market"},
                 {"key": "paste", "label": "Paste a definition",
                  "tip": "Paste a market definition your agent wrote, check it and create it here"}],
        "prompt_text": ("Paste it into your agent as one message. The tabs give it per agent: a terminal agent "
                        "started fresh interviews you about the market first."),
        "variants_label": "Your agent", "prompt_label": "The prompt for your agent",
        "copy": "Copy", "copy_tip": "Copy this to your clipboard, then paste it into your agent",
        "copied": "Copied — paste it into your agent.",
        "copy_failed": ("The browser did not allow copying — the text is selected: press Ctrl+C (⌘C), or long-press "
                        "to copy."),
        "close": "Close", "close_tip": "Close this window — nothing is created",
        "does_title": "What your agent does",
        "does": [
            "Creates the market and its business from your conversation — after showing you a summary and getting "
            "your OK.",
            "Starts the robot — or leaves DATA and RUN off, if you say so.",
            "Watches the robot on a schedule as it discovers the market, builds its data in three steps — every "
            "deal first, then the outcomes that can be learned (only some is fine), revised as history grows — and "
            "passes P34's applicability checks before collecting data and before the first fit; helps it with notes "
            "and steers it when it drifts.",
            "Asks you about money, passwords and every new decision — it never answers those for you.",
            "May send HyperC proposals to improve the product; you see every one under Support.",
        ],
        "security": (
            "This app listens only on this computer: your agent has to run here to reach it — and anything running "
            "on this computer can." if local else
            "The prompt contains your workspace link — it is a password that opens your whole workspace. Paste it "
            "only into your own agents; if it leaks, revoke it in the HyperC console."),
        "console_url": u.get("console_url"),
        "links_title": "For your agent",
        "paste": {
            "title": "Paste a market definition",
            "text": (("Your agent cannot reach this app — a chat in the cloud, or one that only reads web pages? It "
                      "cannot open the setup guide here either: “Copy the format” copies the definition's format "
                      "(the guide as a skill — no address in it). Paste it into the chat with the prompt, ask for the "
                      "market definition as JSON and paste that here. Check shows what would be made; Create makes "
                      "exactly that.") if local else
                     ("Your agent cannot reach this app — a chat in the cloud, or one that only reads web pages? Ask "
                      "it for the market definition as JSON (the setup guide tells it the format) and paste it here. "
                      "Check shows what would be made; Create makes exactly that.")),
            "placeholder": '{"version": 1, "market": {…}, "business": {…}}',
            "label": "The market definition (JSON)",
            "check": "Check", "check_tip": "Check the definition and show what would be made — nothing is created",
            "create": "Create",
            "create_tip": "Create the market and its business exactly as the check shows",
            "create_first": "Check the definition first: Create makes exactly what the check shows",
            "errors": "Fix these first", "warnings": "Worth a look", "preview": "What will be made",
            "excerpt": "The business description (beginning)",
            "ready": "Ready — Create makes this.",
            "ready_already": "Set up already — Create opens it.",
            "not_now": "Not now — Create waits until this is solved; then press Check again.",
            **({"copy_format": "Copy the format",
                "copy_format_tip": ("Copy the definition's format — the setup guide as a skill, no address in it — "
                                    "to paste into a chat that cannot open this app"),
                "format_copied": "Copied — paste it into the chat with the prompt.",
                "format_label": "The definition's format (the setup guide as a skill)"} if local else {}),
        },
    }


def links_for(u: dict) -> list[dict]:
    """The dialog's links for the member's agent: absolute (`url`, the caller's own address) and relative to the page (`path`: a link the browser keeps on its own origin)."""
    a = u["app_url"]
    rows = [("The setup guide", "setup.md", "The guide your agent follows to set a market up and watch it — opens "
                                            "in a new tab"),
            ("The guide as a skill", "setup.md?as=skill", "The same guide as a SKILL.md your agent can keep (no "
                                                           "address in it)"),
            ("The command-line helper", "hcb-agent.py", "hcb-agent.py — Python, for agents that run commands"),
            ("The agent API guide", "agent.md", "Every business here and the app's HTTP API, for your agent")]
    return [{"title": t, "url": a + p, "path": p, "tip": tip} for t, p, tip in rows]


def _whom(by: Any, *, you: str = "you") -> str:
    by = str(by or MEMBER)
    if by == MEMBER:
        return you
    if by == AN_AGENT or (by.startswith("your agent (") and by.endswith(")")):
        return by
    return f"your agent ({by})"


def created_words(who: str, decisions: int, credentials: int, start: bool, *, resumed: bool = False) -> str:
    """The console line of a business set up from a definition (`who`: who_of()'s words)."""
    return (f"Set up by {who} from a market definition — {_plural(decisions, 'decision')}, "
            f"{_plural(credentials, 'credential')} requested"
            + ("; the robot starts discovering" if start else "; DATA and RUN stay off until the member switches "
                                                             "them on")
            + (" — completed after the app restarted in the middle of it" if resumed else ""))


def notify_words(name: str, who: str, decisions: int, credentials: int, start: bool) -> str:
    return (f"“{name}” was set up by {_whom(who)} from a market definition — {_plural(decisions, 'decision')} of "
            f"yours in its description, {_plural(credentials, 'credential')} to enter in the Vault. "
            + ("The robot starts discovering." if start else "DATA and RUN are off until you switch them on."))


def said_words(name: str, created: bool, start: bool, archived: bool = False) -> str:
    if not created:
        return (f"This definition was set up already: “{name}” — nothing new was made"
                + (" (it is archived)." if archived else "."))
    return (f"“{name}” is set up — the robot starts discovering." if start else
            f"“{name}” is set up — switch DATA and RUN on when you are ready.")


def failed_words(name: str, who: str, error: str) -> str:
    whom = _whom(who, you="You")
    return (f"{whom[0].upper() + whom[1:]} tried to set up “{name}” from a market definition, but it failed and "
            f"nothing was kept: {error}")


def notice_words(setup: dict) -> str:
    """The description editor's one line (Market tab) about a business set up from a definition (GET /api/businesses/{bid} `setup_notice`, GET …/setup `notice`)."""
    n = len(setup.get("decisions") or [])
    dec = (f"your {_plural(n, 'decision')} {'is' if n == 1 else 'are'} in the description below (“"
           f"{prompts.DECISIONS_HEAD.lstrip('# ')}”)" if n else "it lists no decisions of yours")
    return (f"Set up by {_whom(setup.get('by'))} on {_utc(setup.get('at'))} from a market definition: {dec}; the "
            f"definition itself is {setup.get('definition_file') or DEFINITION_FILE} in the business folder.")


def capacity_words(refusal: str) -> str:
    """ops.capacity_refusal's words, and — for the MACHINE's refusal — that archiving a market frees it."""
    from . import data_quota
    if refusal == data_quota.new_business_refusal():
        return refusal
    return f"{refusal.rstrip()} {ARCHIVE_HINT}"


def daily_limit() -> int:
    try:
        n = int(db.get_setting("setup_daily_limit", DAILY_LIMIT))
    except (TypeError, ValueError):
        n = DAILY_LIMIT
    return max(0, n)


def _daily_used(now: float) -> list[dict]:
    return db.q("SELECT created_at FROM market_setups WHERE status IN ('creating','done') AND created_at>? "
                "ORDER BY created_at", (now - 86400,))


def daily_words(now: float) -> str | None:
    """Why no setup is possible now: the daily limit (None = it is)."""
    limit, used = daily_limit(), _daily_used(now)
    if limit == 0:
        return ("Setting markets up from market definitions is switched off here (setting setup_daily_limit is 0); a "
                "market can still be brought in by hand (+ Build a business → Bring your own market).")
    if len(used) < limit:
        return None
    nxt = used[len(used) - limit]["created_at"] + 86400
    return (f"{_plural(len(used), 'market was', 'markets were')} set up from market definitions in the last 24 "
            f"hours — at most {limit} a day (setting setup_daily_limit). The next one can be set up after "
            f"{_utc(nxt)}; meanwhile a market can still be brought in by hand (+ Build a business → Bring "
            "your own market).")


def can_create(now: float | None = None) -> dict:
    """Whether a market can be set up now — {ok, why}: logged in, the machine, the daily limit."""
    now = now or time.time()
    if not account.logged_in():
        return {"ok": False, "why": NOT_LOGGED_IN}
    full = ops.capacity_refusal()
    if full:
        return {"ok": False, "why": capacity_words(full)}
    over = daily_words(now)
    return {"ok": not over, "why": over}



def _text(lo: int, hi: int, about: str, *, line: bool = False) -> dict:
    d: dict[str, Any] = {"type": "string", "maxLength": hi, "description": about}
    if lo:
        d["minLength"] = lo
    if line:
        d["pattern"] = ONE_LINE
    return d


def _url(about: str) -> dict:
    return {"type": "string", "format": "uri", "pattern": URL_PATTERN, "maxLength": URL_MAX, "description": about}


def _params(about: str) -> dict:
    return {"type": "object", "additionalProperties": False, "x-params": True, "description": about,
            "properties": {k: {**_text(0, 1000, f"{label} — {hint}", line=True), "x-numbers": True}
                           for k, label, hint in schemas.PARAMS}}


def _exit_policy_schema() -> dict[str, Any]:
    reg = exit_policy.registry()
    num = {"number": "number", "integer": "integer", "enum": "string", "text": "string"}
    settings: dict[str, Any] = {}
    for f in reg.get("fields") or []:
        node: dict[str, Any] = {"type": num.get(f["type"], "string"), "description": f["help"]
                                + (f" Active when {exit_policy.when_words(f)}." if f.get("when") else "")
                                + (" Optional." if f.get("optional") else "")}
        if f.get("options"):
            node["enum"] = [o["id"] for o in f["options"]]
        if "min" in f:
            node["minimum"] = f["min"]
        if "max" in f:
            node["maximum"] = f["max"]
        settings[f["id"]] = node
    return {"type": "object", "x-exit-policy": True, "additionalProperties": False,
            "required": ["profile"],
            "description": ("How the instrument's sale is priced and executed (optional; catalogue 2.1 — "
                            "`GET $APP/api/instruments/exit` lists the profiles, their choices and every setting): "
                            "{version: 1, profile, reference, update, execution, settings}. The settings its choices "
                            "make active; what the member has not fixed stays out (a draft policy — the executor does "
                            "not start on it). The route's sell arrangement must be the one the behaviour needs "
                            "(`POST $APP/api/instruments/check` says when it is not, with the compatible route); a "
                            "configured_exit route needs one."),
            "properties": {
                "version": {"const": exit_policy.VERSION, "description": "The exit policy schema's version."},
                "profile": {"enum": [p["id"] for p in reg.get("profiles") or []], "description": "The profile."},
                **{k: {"enum": [x["id"] for x in reg.get(k) or []],
                       "description": f"The {k} choice (one of the profile's own; left out: the profile's default)."}
                   for k in exit_policy.SELECTORS},
                "settings": {"type": "object", "additionalProperties": False, "properties": settings,
                             "description": "The active settings → values (percent in percent: 2 = 2%)."}}}


def _line_items_schema() -> dict[str, Any]:
    """business.instrument.line_items (line_items.py — HyperC's own section of the instrument): how units are grouped into lines and how bundling is handled."""
    return {"type": "object", "x-line-items": True,
            "description": ("How the instrument's units are grouped into lines and how bundling is handled (optional "
                            "here; a new business needs it before Discover ends — `GET $APP/api/instruments/lines` "
                            "lists the choices and what HyperC supports): {version: 1, grouping: {method: single_unit "
                            "| product_id | features | embedding, …}, bundling: {mode: none | bundle | unbundle}, "
                            "venues: [{venue, side, id_column, item_id, maps, order}], identifiable: yes | "
                            "some_venues | no}. What the member has not fixed stays out (a draft section).")}


INSTRUMENT_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["route"],
    "description": ("The member's INSTRUMENT, chosen with them (optional): one route of HyperC's P34 instrument "
                    "grammar — one policy family F, one buy arrangement B and one sell arrangement S, chosen from the "
                    "market brief with the authoring guide (`GET $APP/api/instruments/guide`; the routes and their "
                    "support: `GET $APP/api/instruments/routes`; `POST $APP/api/instruments/check` checks one — never a "
                    "route whose support is `unsupported`). Recorded as the member's choice: the robots build the "
                    "market by it and never change it themselves. Left out, the robot chooses one in Discover."),
    "properties": {
        "route": {**_text(3, 200, "The route: F.B.S by literal ids, or its instrument_shortname.", line=True),
                  "pattern": r"^[a-z0-9_.-]{3,200}$",
                  "x-rule": "F.B.S by literal ids (e.g. timed_sale.market_spot-spot-one.market_spot-spot-same_as_buy) "
                            "or its instrument_shortname (e.g. timed_sale-spot-spot-0)"},
        "shortname": {**_text(3, 120, "The route's instrument_shortname as you computed it (checked against the "
                                      "route).", line=True),
                      "pattern": r"^[a-z0-9_]+-[a-z0-9_]+-[a-z0-9_]+-(?:[0-9a-z]+|x[0-9]+_[0-9]+_[0-9]+)$",
                      "x-rule": "family-buyrole-sellrole-n (e.g. timed_sale-spot-spot-0), or -x<F>_<B>_<S> for a route "
                                "with a catalogue 2.1 entry (e.g. configured_exit-supplier-retail-x106_1_9)"},
        "preset": {**_text(3, 120, "A named preset — its exact terms: given with no params and no observations it "
                                   "records the preset's own (`GET $APP/api/instruments/routes?presets=1` lists them); "
                                   "kept only while the params and observations are exactly its own.", line=True),
                   "pattern": r"^[a-z][a-z0-9_.]*/[a-z0-9_.]+$",
                   "x-rule": "a named preset's key, base/variant (e.g. long.asset/timed_spot) — its own route only"},
        "params": {"type": "object", "x-map": True, "maxProperties": 30, "additionalProperties": {"type": "number"},
                   "description": ("The bound deployment terms → numbers: quantity_increment > 0, H_days (the "
                                   "horizon in calendar days — also the capital freeze control: 1 hour to 24 months) "
                                   "and the family's own terms (`GET $APP/api/instruments/routes?family=F`: its "
                                   "`terms`). Leave out what the member has not fixed: it stays unbound.")},
        "observations": {"type": "object", "additionalProperties": False,
                         "description": ("Market observations (each optional, one value): what the market shows. An "
                                         "impact pattern of market abuse is never the operator's or a related "
                                         "party's — only what other participants do."),
                         "properties": {k: {"enum": list(instrument.grammar().obs_values[k]),
                                            "description": f"The market observation `{k}`."}
                                        for k in instrument.OBSERVATIONS}},
        "paragraph": _text(0, instrument.TEXT_MAX, "The instrument in one paragraph in execution order: the unit, the "
                                                   "opening commitment, the operations, the payer, the exit, the "
                                                   "deadline, the costs and the residual on failure."),
        "comment": _text(0, instrument.TEXT_MAX, "The member's commentary: how the robots should implement it."),
        "why": _text(0, 1000, "Why this route: the member's reasons, the evidence for F, B and S."),
        "exit_policy": _exit_policy_schema(),
        "line_items": _line_items_schema(),
    }}


SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "HyperC Business Builder — market definition, version 1",
    "type": "object", "additionalProperties": False, "required": ["version", "market"],
    "properties": {
        "version": {"const": VERSION, "description": "The format's version."},
        "setup_key": {"type": "string", "minLength": 8, "maxLength": 64, "pattern": KEY_PATTERN,
                      "x-rule": "8–64 characters of A–Z a–z 0–9 . _ -",
                      "description": ("Your idempotency key: sending the same key and definition again returns the "
                                      "first result; another definition needs another key. Without it the app "
                                      "derives one from the definition.")},
        "market": {
            "type": "object", "additionalProperties": False,
            "anyOf": [{"required": ["id"]}, {"required": ["name", "short", "long"]}],
            "description": ("The market: a new private one (name, short, long and the rest), or an existing market "
                            "of the store (id alone)."),
            "properties": {
                "id": {"type": "string", "maxLength": 80, "x-required": "to use a market of the store",
                       "description": ("A market of the store to set the business up on — HyperC's (e.g. "
                                       "t5market) or one the member brought in; then leave out every other market "
                                       "field. `GET $APP/api/markets` lists them.")},
                "name": {**_text(3, 80, "The market's name, as the store shows it.", line=True),
                         "x-required": "for a new market"},
                "short": {**_text(20, 300, "One or two sentences: what the market is.", line=True),
                          "x-required": "for a new market"},
                "long": {**_text(300, 20_000, "Markdown: what is offered again and again, what you choose (item × "
                                              "quantity), how you learn whether you were right (the outcome), "
                                              "who the counterparties are."),
                         "x-required": "for a new market"},
                "menu": _text(0, 300, "What one line of a menu is — the decision line item (recommended).",
                              line=True),
                "data_sources": _text(0, 2000, (
                    "Where the deals come from, the ones nobody took included: the history and the current menus "
                    "(recommended). The robot's first data step collects every deal, its outcome left aside.")),
                "outcomes": _text(0, OUTCOMES_MAX, (
                    "How each deal's outcome can be learned, and which cannot (recommended): the market's own "
                    "record (a settlement, the sale of this exact item), a calculation from it, or an inference — "
                    "sales of very similar items, a unique item that vanished from the market (inferred demand at its last "
                    "price), terminal inventory valued by the declared policy. The robot's second data step labels the deals with it; "
                    "only some is fine.")),
                "cadence": _text(0, 300, "How often a new menu appears and a decision is made.", line=True),
                "execution": {
                    "type": "object", "additionalProperties": False, "required": ["kind"],
                    "description": "How a trade is placed (recommended).",
                    "properties": {
                        "kind": {"enum": list(EXECUTION_KINDS), "description": "The kind of execution (below)."},
                        "how": _text(0, 2000, "How it works, step by step, and who does what."),
                        "url": _url("Where it happens: the market's site or order page."),
                    }},
                "links": {"type": "array", "maxItems": 20, "description": "Pages about the market.",
                          "items": {"type": "object", "additionalProperties": False, "required": ["url"],
                                    "properties": {"title": _text(0, 120, "What the page is.", line=True),
                                                   "url": _url("The page.")}}},
                "default_params": _params("Parameters every business on this market starts with (the keys below)."),
                "calc_budget": {
                    "type": "object", "additionalProperties": False, "required": ["mode"],
                    "description": ("An OPTIMIZED P34 calculation budget, when you measured one for this market "
                                    "(optional): P34 serves a fit's portfolio in updates — a fast first one, deeper "
                                    "ones later, each slower and charged. Its businesses start with it and skip the "
                                    "budget experiment. Leave it out otherwise: the robot sets one at Discover."),
                    "properties": {
                        "mode": {"enum": ["progress", "time"],
                                 "description": "progress: take the portfolio at `updates`; time: stop after `minutes`"},
                        "updates": {"type": "string", "x-numbers": True, "maxLength": 3, "pattern": r"^(?:[3-5]|max)$",
                                    "x-rule": "3-5, or max",
                                    "description": "progress: 3 (default), 4, 5 or max (until P34 has "
                                                   "nothing more to add)"},
                        "minutes": {"type": "string", "x-numbers": True, "maxLength": 8,
                                    "pattern": r"^[0-9]{1,5}(?:\.[0-9]{1,2})?$", "x-rule": "minutes, 1 to 10080",
                                    "description": "time: the calculation is stopped this long after the fit is sent"},
                        "why": _text(0, 600, "How it was optimized (what was measured).")}},
                "default_model": {"type": "string", "maxLength": 80, "pattern": MODEL_PATTERN,
                                  "x-rule": "a robot model id (letters, digits and . _ - : / [ ], at most 80)",
                                  "description": (
                                      "The robot model the member's claim dialog pre-selects for this market (one "
                                      "of `GET $APP/api/robot-models/choices`'s values; optional). The member "
                                      "chooses; this business keeps the member's Settings model.")},
            }},
        "business": {
            "type": "object", "additionalProperties": False,
            "description": "The business on the market (every field optional).",
            "properties": {
                "name": _text(1, 80, "The business's name (default: the market's).", line=True),
                "description": _text(100, 60_000, (
                    "The full business_description.md when you wrote one (markdown). Default: the app's template "
                    "filled from business.intro and market.long. The app adds the Parameters block and the "
                    "member's decisions when they are missing.")),
                "intro": _text(0, 6000, "The member's goal and context, in their own words."),
                "params": _params("The business's parameters (the keys below) — only the ones you know."),
                "decisions": {"type": "array", "maxItems": 30,
                              "items": _text(1, 500, "One decision.", line=True),
                              "description": ("Decisions the member made in your conversation that the robot must "
                                              "respect, one per entry — e.g. “Speculated outcomes are fine for "
                                              "this first test, documented as such”.")},
                "steer": _text(0, 4000, "The first instruction for the robot: its first step reads it."),
                "instrument": INSTRUMENT_SCHEMA,
                "credentials": {
                    "type": "array", "maxItems": 10,
                    "description": ("Credentials the robot will need, by name only — the member enters each in the "
                                    "Vault (one checklist item each)."),
                    "items": {"type": "object", "additionalProperties": False, "required": ["name"],
                              "properties": {
                                  "name": {**_text(1, 60, "The Vault entry's name, e.g. ebay_api.", line=True),
                                           "pattern": VAULT_NAME_PATTERN,
                                           "x-rule": "1–60 characters on one line, not starting with __"},
                                  "kind": {"enum": list(CREDENTIAL_KINDS),
                                           "description": "An API key, a login, or a note (default: guessed)."},
                                  "why": _text(0, 500, "What it is for, and where the member gets it."),
                                  "url": _url("Where the member signs up or creates it."),
                              }}},
                "start": {"type": "boolean", "default": True,
                          "description": "Start the robot at once (DATA and RUN on); false: nothing runs yet."},
            }},
    },
}

EXAMPLE: dict[str, Any] = {
    "version": 1,
    "setup_key": "midwest-equipment-auctions-1",
    "market": {
        "name": "Midwest farm-equipment consignment auctions",
        "short": ("Weekly online consignment auctions of used tractors and skid steers in the US Midwest: buy lots "
                  "below what dealers ask for the same machine, resell them within eight weeks."),
        "long": (
            "## What is offered\n"
            "Three regional auction houses each run one online consignment auction a week. Every auction lists "
            "150–400 lots of used farm and construction equipment — mostly tractors, skid steers, balers and "
            "trucks — consigned by farmers, dealers and rental fleets. Each lot page gives the make, model, year, "
            "engine hours, location, photos and an inspection note.\n\n"
            "## What we choose\n"
            "For every lot: whether to bid, and the maximum bid. One lot is one machine, so the quantity is 0 or 1; "
            "at most four machines a week can be stored and resold.\n\n"
            "## How we learn whether we were right\n"
            "A won lot is picked up, listed on regional classified sites and sold to a farmer or a dealer. Its "
            "realized profit is the resale price minus the hammer price, the buyer's premium, transport, storage "
            "and the listing fee. A lot we did not win, or did not bid on, has no outcome of ours — but its hammer "
            "price is public, and what the machine would have resold for can often be inferred: from a resale of "
            "the same machine, or from the price guide (marked as such).\n\n"
            "## Counterparties\n"
            "The auction houses (the sellers' agents), the other bidders (dealers and farmers), and the buyers of "
            "our resales."),
        "menu": ("One auction lot (make, model, year, engine hours, location) × a maximum bid in USD, or no bid, per "
                 "weekly auction"),
        "data_sources": ("The auction houses publish each catalogue a week before the close and every result "
                         "(hammer price, buyer's premium) after it; about three years of catalogues and results can "
                         "be browsed on their sites — every lot, bid on or not. Resale prices: dealer listings on "
                         "regional classified sites, and a paid price guide the member subscribes to."),
        "outcomes": ("Every lot of every catalogue is a deal, its outcome left aside at first. Outcomes after, where "
                     "they can be learned: a lot whose machine reappears on a classified site (same serial number) "
                     "and sells — calculated: that sale price minus the hammer price, the premium and the usual "
                     "transport, storage and listing costs; any other lot — speculated: the price guide's dealer "
                     "value for the same model, year and hours (85% of it when unsold after eight weeks), minus the "
                     "same costs; our own resales — ours, once the member bids. Lots withdrawn before the close, and "
                     "machines with no comparable value, have no outcome: they stay blank. Our own resales and the "
                     "matched listings replace the speculated values as they accumulate."),
        "cadence": "weekly — the catalogues close on Tuesdays at 18:00 US Central",
        "execution": {"kind": "manual",
                      "how": ("The member places absentee bids on the auction house's own site from the robot's "
                              "bid sheet, then arranges pickup and transport; the robot never bids."),
                      "url": "https://auctions.example.com"},
        "links": [{"title": "Auction terms (example)", "url": "https://auctions.example.com/terms"},
                  {"title": "Price guide (example)", "url": "https://price-guide.example.com"}],
        "default_params": {"decision_cadence": "weekly, before the catalogues close (Tuesday 18:00 US Central)",
                           "t_unit": "one week", "currency": "USD"},
    },
    "business": {
        "name": "Midwest equipment flips",
        "intro": ("I want to test whether buying two to four machines a week below dealer resale and reselling them "
                  "within eight weeks pays after the buyer's premium, transport and storage. I can store ten "
                  "machines at a time."),
        "params": {"horizon": "8 weeks from pickup",
                   "writeoff": "unsold after 8 weeks: sold to a dealer at 85% of the dealer asking price",
                   "salvage_value": "85% of the dealer asking price for the same machine",
                   "unit_fee": "buyer's premium: 10% of the hammer price on every lot won",
                   "sales_commission": "classified listing fee: USD 45 per machine sold",
                   "holding_cost": "USD 15 per machine per week (yard rent)",
                   "order_limits": "at most 4 lots a week; one bid per lot",
                   "budget_per_cycle": "USD 60,000 a week",
                   "profit_formula": ("resale price − hammer price − buyer's premium − transport − storage − "
                                      "listing fee")},
        "decisions": ["Only tractors and skid steers — no combines, no trucks.",
                      "Never bid on lots more than 300 miles from Des Moines, Iowa.",
                      "Speculated resale outcomes (the price guide's value for the same machine) are fine for a "
                      "first test, documented as such, while our own resales accumulate and replace them.",
                      "The member places every bid; the robot prepares the bid sheet."],
        "steer": "Start with the auction houses' result archives: they give the hammer-price history for free.",
        "credentials": [{"name": "price_guide_login", "kind": "login",
                         "why": ("The resale price guide the member subscribes to: the robot reads the dealer "
                                 "resale value of each lot there."),
                         "url": "https://price-guide.example.com/login"}],
        "start": True,
    },
}


def _rule(s: dict, required: str) -> str:
    """A schema node's rule, in words (the guide's field table)."""
    t, parts = s.get("type"), [required]
    if "const" in s:
        parts.append(f"exactly {json.dumps(s['const'])}")
    elif "enum" in s:
        parts.append(" | ".join(f"`{x}`" for x in s["enum"]))
    elif t == "string" and s.get("format") == "uri":
        parts.append(f"an http(s) URL, up to {s['maxLength']:,} characters")
    elif t == "string":
        lo, hi = s.get("minLength"), s["maxLength"]
        parts.append(f"text, {lo:,}–{hi:,} characters" if lo else f"text, up to {hi:,} characters")
        if s.get("x-rule"):
            parts[-1] = s["x-rule"]
        elif s.get("pattern") == ONE_LINE:
            parts.append("one line")
    elif t == "boolean":
        parts.append("true or false" + (f", default {json.dumps(s['default'])}" if "default" in s else ""))
    elif t == "array":
        item = s.get("items") or {}
        parts.append(f"a list of up to {s['maxItems']}"
                     + (f", each {_rule(item, '').lstrip('; ')}" if item.get("type") == "string" else ""))
    elif s.get("x-params"):
        parts.append("an object: parameter key → text of up to 1,000 characters (the keys below)")
    elif s.get("x-map") and (s.get("additionalProperties") or {}).get("type") == "number":
        parts.append(f"an object of up to {s['maxProperties']}: name → a finite number")
    elif s.get("x-map"):
        parts.append(f"an object of up to {s['maxProperties']}: name → text of up to "
                     f"{s['additionalProperties']['maxLength']:,} characters")
    elif s.get("x-exit-policy"):
        parts.append("an object {version: 1, profile, reference, update, execution, settings} — "
                     "`GET $APP/api/instruments/exit` lists them")
    elif s.get("x-line-items"):
        parts.append("an object {version: 1, grouping, bundling, venues, identifiable} — "
                     "`GET $APP/api/instruments/lines` lists the choices")
    elif t == "object":
        parts.append("an object")
    return "; ".join(p for p in parts if p)


def field_rows(schema: dict | None = None) -> list[tuple[str, str, str]]:
    """(path, rule, meaning) of every field of the definition, in order — the setup guide's reference table."""
    rows: list[tuple[str, str, str]] = []

    def walk(node: dict, prefix: str) -> None:
        req = set(node.get("required") or [])
        for k, s in (node.get("properties") or {}).items():
            path = f"{prefix}{k}"
            need = "required" if k in req else (f"required {s['x-required']}" if s.get("x-required") else "optional")
            rows.append((path, _rule(s, need), s.get("description", "")))
            if s.get("type") == "object" and not s.get("x-params") and not s.get("x-map") \
                    and not s.get("x-exit-policy") and not s.get("x-line-items"):
                walk(s, path + ".")
            elif s.get("type") == "array" and (s.get("items") or {}).get("type") == "object":
                walk(s["items"], path + "[].")
    walk(schema or SCHEMA, "")
    return rows



SECRET_FIX = "remove the secret: the member enters it in the Vault (business.credentials names what is needed)"


def num_text(v: Any) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if not math.isfinite(v):
        return str(v)
    t = format(decimal.Decimal(repr(v)), "f")
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t if t not in ("", "-0") else "0"


def _strings(v: Any, values: list[str], path: str = ""):
    if isinstance(v, str):
        yield path, v
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        yield path, num_text(v)
    elif isinstance(v, dict):
        for k, x in v.items():
            name = "(a field whose name looks like a secret)" if secretscan.find(str(k), values=values) else str(k)
            yield (path or "the definition") + " (a field name)", str(k)
            yield from _strings(x, values, f"{path}.{name}" if path else name)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _strings(x, values, f"{path}[{i}]")


def secret_errors(definition: Any, values: list[str] | None = None) -> list[str]:
    """One error per text that holds a credential: secretscan's words (the kind, the field, the position or the trigger word — never the value) and what to do."""
    values = secretscan.own_values() if values is None else values
    out = []
    for path, text in _strings(definition, values):
        hits = secretscan.find(text, values=values)
        if hits:
            more = f" (and {len(hits) - 1} more there)" if len(hits) > 1 else ""
            out.append(f"{secretscan.words(hits[0], path)}{more} — {SECRET_FIX}")
    return out



_BAD = object()


class _Check:
    def __init__(self, values: list[str]):
        self.errs: list[str] = []
        self.values = values

    def echo(self, v: Any) -> str:
        return ("a value that looks like a secret (not repeated here)" if secretscan.find(str(v), values=self.values)
                else schemas.short(v))

    def node(self, s: dict, v: Any, path: str) -> Any:
        """v checked against the schema node s: its clean value (strings trimmed, empty optional fields dropped), or _BAD."""
        if "const" in s:
            if isinstance(v, bool) or v != s["const"]:
                self.errs.append(f"{path}: must be {json.dumps(s['const'])}, got {self.echo(v)}")
                return _BAD
            return v
        if "enum" in s:
            if v not in s["enum"]:
                self.errs.append(f"{path}: one of {' | '.join(s['enum'])}, got {self.echo(v)}")
                return _BAD
            return v
        t = s.get("type")
        if t == "string":
            return self.text(s, v, path)
        if t == "boolean":
            if not isinstance(v, bool):
                self.errs.append(f"{path}: true or false, got {self.echo(v)}")
                return _BAD
            return v
        if t == "array":
            return self.array(s, v, path)
        if s.get("x-map"):
            return self.map(s, v, path)
        if s.get("x-exit-policy"):
            if not isinstance(v, dict):
                self.errs.append(f"{path}: an object {{version, profile, reference, update, execution, settings}} "
                                 f"expected, got {type(v).__name__ if v is not None else 'null'}")
                return _BAD
            return v
        if s.get("x-line-items"):
            if not isinstance(v, dict):
                self.errs.append(f"{path}: an object {{version, grouping, bundling, venues, identifiable}} "
                                 f"expected, got {type(v).__name__ if v is not None else 'null'}")
                return _BAD
            return v
        return self.obj(s, v, path)

    MAP_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,59}$")

    def map(self, s: dict, v: Any, path: str) -> Any:
        """An object of free names → one text each, or one number each (business.instrument.params: the route's deployment terms)."""
        if not isinstance(v, dict):
            self.errs.append(f"{path}: an object {{name: text}} expected, got "
                             f"{type(v).__name__ if v is not None else 'null'}")
            return _BAD
        if len(v) > s["maxProperties"]:
            self.errs.append(f"{path}: at most {s['maxProperties']} entries, got {len(v):,}")
        numbers = s["additionalProperties"].get("type") == "number"
        item = {**s["additionalProperties"], "x-numbers": True}
        out: dict[str, Any] = {}
        for k, x in list(v.items())[:s["maxProperties"]]:
            if not self.MAP_KEY.fullmatch(str(k)):
                name = ("a field whose name looks like a secret" if secretscan.find(str(k), values=self.values)
                        else schemas.clip(str(k), 60))
                self.errs.append(f"{path}.{name}: a name of letters, digits and . _ - (at most 60 characters)")
                continue
            c = self.number(x, f"{path}.{k}") if numbers else self.text(item, x, f"{path}.{k}")
            if c is not _BAD and c != "":
                out[k] = c
        return out

    def number(self, v: Any, path: str) -> Any:
        """A finite number (a number given as text is read as one)."""
        if isinstance(v, str) and v.strip():
            try:
                f = float(v.strip())
            except ValueError:
                f = None
            v = (int(f) if f is not None and math.isfinite(f) and f == int(f) and abs(f) < 1e15 else f) \
                if f is not None else v
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            self.errs.append(f"{path}: a finite number, got {self.echo(v)}")
            return _BAD
        return v

    def text(self, s: dict, v: Any, path: str) -> Any:
        if s.get("x-numbers") and isinstance(v, (int, float)) and not isinstance(v, bool):
            if not math.isfinite(v):
                self.errs.append(f"{path}: a finite number, or text")
                return _BAD
            v = num_text(v)
        if not isinstance(v, str):
            self.errs.append(f"{path}: text expected, got {type(v).__name__ if v is not None else 'null'}")
            return _BAD
        multi = s.get("pattern") is None and s.get("format") != "uri"
        if multi:
            v = LINE_BREAKS.sub("\n", v)
        v = v.strip()
        lo, hi = s.get("minLength", 0), s["maxLength"]
        if s.get("format") == "uri":
            if len(v) > hi:
                self.errs.append(f"{path}: an http(s) address of at most {hi:,} characters, got {len(v):,}")
            elif not URL_RE.fullmatch(v):
                self.errs.append(f"{path}: an http(s) address (https://…), got {self.echo(v)}")
            return v
        long_short = bool(lo and len(v) < lo or len(v) > hi)
        if s.get("x-rule"):
            if long_short or not re.fullmatch(s["pattern"], v):
                self.errs.append(f"{path}: {s['x-rule']}, got {self.echo(v)}")
            return v
        if long_short:
            self.errs.append(f"{path}: {lo:,}–{hi:,} characters, got {len(v):,}" if lo else
                             f"{path}: at most {hi:,} characters, got {len(v):,}")
        if s.get("pattern") == ONE_LINE and CONTROL_CHARS.search(v):
            self.errs.append(f"{path}: one line — no line breaks, tabs or other control characters")
        elif multi and TEXT_CONTROL.search(v):
            self.errs.append(f"{path}: no control characters other than line breaks and tabs")
        return v

    def array(self, s: dict, v: Any, path: str) -> Any:
        if not isinstance(v, list):
            self.errs.append(f"{path}: a list expected, got {type(v).__name__ if v is not None else 'null'}")
            return _BAD
        if len(v) > s["maxItems"]:
            self.errs.append(f"{path}: at most {s['maxItems']} entries, got {len(v):,}")
        out = []
        for i, x in enumerate(v[:s["maxItems"]]):
            c = self.node(s["items"], x, f"{path}[{i}]")
            if c is not _BAD and c not in ("", {}):
                out.append(c)
        return out

    def obj(self, s: dict, v: Any, path: str) -> Any:
        if not isinstance(v, dict):
            self.errs.append(f"{path or 'the definition'}: an object {{…}} expected, got "
                             f"{type(v).__name__ if v is not None else 'null'}")
            return _BAD
        props = s.get("properties") or {}
        where = f"{path}." if path else ""
        for k in v:
            if k not in props:
                name = "a field whose name looks like a secret" if secretscan.find(str(k), values=self.values) \
                    else schemas.clip(str(k), 60)
                if s.get("x-params"):
                    allowed = ", ".join(f"{p} — {schemas.PARAM_LABELS[p]}" for p in props)
                    self.errs.append(f"{where}{name}: unknown parameter (allowed: {allowed})")
                else:
                    self.errs.append(f"{where}{name}: unknown field (allowed: {', '.join(props)})")
        out: dict[str, Any] = {}
        for k, ps in props.items():
            if k not in v or v[k] is None or (isinstance(v[k], str) and not v[k].strip()):
                if k in (s.get("required") or []):
                    self.errs.append(f"{where}{k}: required" + (f" — {_rule(ps, '').lstrip('; ')}"
                                                                 if ps.get("type") or "const" in ps else ""))
                continue
            c = self.node(ps, v[k], f"{where}{k}")
            if c is not _BAD and c not in ([], {}):
                out[k] = c
        return out


DEPTH_MAX = 8


def _too_deep(v: Any, most: int = DEPTH_MAX) -> bool:
    stack = [(v, 0)]
    while stack:
        x, d = stack.pop()
        if d > most:
            return True
        if isinstance(x, dict):
            stack.extend((y, d + 1) for y in x.values())
        elif isinstance(x, list):
            stack.extend((y, d + 1) for y in x)
    return False


TOO_DEEP = f"the definition nests deeper than {DEPTH_MAX} levels — it is one object of the shape the guide shows"
_UNREAD = object()
_SURROGATE = re.compile(r"[\ud800-\udfff]")
NOT_UNICODE = ("holds text that is not valid Unicode (a lone surrogate, \\ud800–\\udfff, at character {at:,}) — "
               "send the definition as UTF-8 text")
FENCES_MAX = 20


def _not_unicode(v: Any, path: str = "") -> list[str]:
    if isinstance(v, str):
        m = _SURROGATE.search(v)
        return [f"{path or 'the definition'}: {NOT_UNICODE.format(at=m.start() + 1)}"] if m else []
    out: list[str] = []
    if isinstance(v, dict):
        for k, x in v.items():
            k = str(k)
            m = _SURROGATE.search(k)
            if m:
                out.append(f"{path or 'the definition'} (a field name): {NOT_UNICODE.format(at=m.start() + 1)}")
                k = "(a field whose name is not valid Unicode)"
            out += _not_unicode(x, f"{path}.{k}" if path else k)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            out += _not_unicode(x, f"{path}[{i}]")
    return out


def fenced_blocks(text: str, most: int = FENCES_MAX) -> list[str]:
    """The contents of the ``` blocks of a pasted reply, line by line in linear time — an opener (``` and an optional language) ends its line, a closer starts one."""
    out: list[str] = []
    body: list[str] | None = None
    for line in text.split("\n"):
        if body is None:
            i = line.find("```")
            if i >= 0 and re.fullmatch(r"[A-Za-z]*[ \t\r]*", line[i + 3:]):
                body = []
        elif line.lstrip(" \t").startswith("```"):
            out.append("\n".join(body))
            body = None
            if len(out) >= most:
                break
        else:
            body.append(line)
    return out


def parse(raw: Any) -> tuple[Any, list[str], list[str]]:
    if not isinstance(raw, str):
        if _too_deep(raw):
            return None, [TOO_DEEP], []
        bad = _not_unicode(raw)
        if bad:
            return None, schemas.cap_errors(bad), []
        try:
            size = len(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode())
        except (TypeError, ValueError):
            return None, ["the definition must be a JSON object"], []
        if size > DEFINITION_MAX:
            return None, [_too_big(size)], []
        return raw, [], []
    text = raw.strip().lstrip("\ufeff").strip()
    m = _SURROGATE.search(text)
    if m:
        return None, [f"the definition {NOT_UNICODE.format(at=m.start() + 1)}"], []
    if len(text.encode()) > DEFINITION_MAX:
        return None, [_too_big(len(text.encode()))], []
    if not text:
        return None, ["the definition is empty — paste the JSON object {\"version\": 1, \"market\": {…}, …}"], []
    found, warn = _UNREAD, []
    try:
        found = json.loads(text)
    except RecursionError:
        return None, [TOO_DEEP], []
    except ValueError as e:
        first = e
    if found is _UNREAD:
        blocks = []
        for b in fenced_blocks(text):
            try:
                blocks.append(json.loads(b))
            except (ValueError, RecursionError):
                pass
        blocks = [b for b in blocks if isinstance(b, dict)]
        if len(blocks) == 1:
            found, warn = blocks[0], ["read the JSON inside the ```json block; the text around it was left out"]
    if found is _UNREAD and text.find("{") >= 0:
        try:
            obj = json.JSONDecoder().raw_decode(text[text.find("{"):])[0]
        except (ValueError, RecursionError):
            obj = None
        if isinstance(obj, dict) and "market" in obj:
            found, warn = obj, ["read the JSON object in the text; the words around it were left out"]
    if found is _UNREAD:
        msg = getattr(first, "msg", str(first))
        return None, [f"the definition is not valid JSON: {msg} at line {getattr(first, 'lineno', '?')}, column "
                      f"{getattr(first, 'colno', '?')} — send the JSON object itself"], []
    if _too_deep(found):
        return None, [TOO_DEEP], []
    bad = _not_unicode(found)
    return (None, schemas.cap_errors(bad), []) if bad else (found, [], warn)


def _too_big(n: int) -> str:
    return (f"the definition is {n / 1000:,.0f} KB — at most {DEFINITION_MAX // 1000} KB: shorten market.long or "
            "business.description")


def _market_names(free: str | None = None) -> dict[str, str]:
    """casefold(name) → id of every market of the store (HyperC's and the member's) — but `free`, a market create removes first."""
    return {str(m.get("name") or "").casefold(): m["id"] for m in markets.catalog(claims=False)["markets"]
            if m["id"] != free}


def _business_names() -> set[str]:
    return {r["name"].casefold() for r in db.q("SELECT name FROM businesses")}


def unique_name(name: str, taken: set[str] | dict, limit: int = 80) -> str:
    """`name`, or `name (2)`, `name (3)`… — the first not taken (case-insensitive), within `limit` characters."""
    if name.casefold() not in taken:
        return name
    n = 2
    while True:
        tail = f" ({n})"
        cand = name[:limit - len(tail)].rstrip() + tail
        if cand.casefold() not in taken:
            return cand
        n += 1


def check(raw: Any, *, values: list[str] | None = None,
          agent: bool = True) -> tuple[dict | None, list[str], list[str]]:
    """(the clean definition or None, every error, the warnings that need no context)."""
    clean, errs, warns, _code = _check(raw, values, agent)
    return clean, errs, warns


def _check(raw: Any, values: list[str] | None,
           agent: bool = True) -> tuple[dict | None, list[str], list[str], str | None]:
    values = secretscan.own_values() if values is None else values
    store_code = None
    d, errs, warns = parse(raw)
    if errs:
        return None, errs, warns, None
    c = _Check(values)
    clean = c.obj(SCHEMA, d, "") if isinstance(d, dict) else c.node(SCHEMA, d, "")
    errs = c.errs
    if isinstance(d, dict):
        errs += secret_errors(d, values)
    if clean is _BAD or not isinstance(clean, dict):
        return None, schemas.cap_errors(errs), warns, None
    m = clean.get("market") or {}
    raw_m = d.get("market")
    if isinstance(raw_m, dict):
        given = [k for k, v in raw_m.items() if v not in (None, "") and not (isinstance(v, str) and not v.strip())]
        if "id" in given:
            for k in given:
                if k != "id" and k in SCHEMA["properties"]["market"]["properties"]:
                    errs.append(f"market.{k}: leave it out — market.id names an existing market, whose own "
                                "description is used")
            found = markets.get(m["id"], snapshot=False) if m.get("id") else None
            if m.get("id") and not found:
                errs.append(f"market.id: {c.echo(m['id'])} is not a market of the store — leave market.id out to "
                            "create a new market, or use an id from GET $APP/api/markets")
            elif found:
                buy = _store_refusal(found, agent)
                if buy and buy[1] == "not_open":
                    errs.append(f"market.id: “{found.get('name')}” is not open for claiming — choose another market, "
                                "or describe a new one")
                elif buy:
                    store_code = buy[1]
                    errs.append(f"market.id: {buy[0]}")
        else:
            for k in ("name", "short", "long"):
                if k not in given:
                    rule = _rule(SCHEMA["properties"]["market"]["properties"][k], "").lstrip("; ")
                    errs.append(f"market.{k}: required for a new market — {rule}")
    b = clean.setdefault("business", {})
    seen: dict[str, int] = {}
    for i, cred in enumerate(b.get("credentials") or []):
        name = cred.get("name") or ""
        j = seen.setdefault(name.casefold(), i)
        if j != i:
            errs.append(f"business.credentials[{i}].name: “{name}” is listed twice (also business.credentials[{j}])")
    if b.get("decisions"):
        kept: list[str] = []
        for i, x in enumerate(b["decisions"]):
            if _norm(x) in {_norm(k) for k in kept}:
                warns.append(f"business.decisions[{i}] repeats an earlier decision — it is listed once")
            else:
                kept.append(x)
        b["decisions"] = kept
    if b.get("instrument") and not any(e.startswith("business.instrument") for e in errs):
        e, w, cfg = instrument_errors(b["instrument"])
        errs += e
        warns += w
        if not e:
            b["instrument"] = {**{k: v for k, v in cfg.items() if v not in ("", {}, None)},
                               **({"why": b["instrument"]["why"]} if b["instrument"].get("why") else {})}
    b.setdefault("start", True)
    return (None if errs else clean), schemas.cap_errors(errs), warns, store_code


INSTRUMENT_WORDS = {
    "shortname": ("business.instrument.shortname: {given!r} is not the instrument_shortname of {route} — it is "
                  "{want} (n = (F index × 28 + B index) × 41 + S index in lowercase base 36)"),
    "testing": ("business.instrument: “{name}” is in testing ({note}): HyperC has not proven its P34 models on this "
                "policy yet — the business's models still decide it, and results may be less reliable; tell the member "
                "before you create it"),
    "short": ("business.instrument: “{name}” is a short (collect first, then cover), in testing: the app does not send "
              "short menus to P34 yet — the business's fits wait until it does; tell the member before you create it"),
    "line": "{title} — route {route} ({shortname}) — {support}",
    "label": "Instrument",
    "applied": "its instrument",
    "failed": "the market definition's instrument could not be recorded: {errors} — the robot chooses one in Discover",
}
_INSTRUMENT_PATH = re.compile(r"^business\.instrument\.(route|shortname|preset|params|observations|paragraph|comment|why"
                              r"|exit_policy|line_items)\b")


def _instrument_path(e: str) -> str:
    if _INSTRUMENT_PATH.match(e):
        return e
    rest = e[len("business.instrument."):] if e.startswith("business.instrument.") else e
    field = "observations" if rest.startswith("never allowed") else \
        "exit_policy" if exit_policy.conflict_re().match(rest) else "route"
    return f"business.instrument.{field}: {rest}"


def instrument_errors(doc: Any) -> tuple[list[str], list[str], dict]:
    body = dict(doc or {})
    given = str(body.pop("shortname", "") or "").strip()
    cfg, errs = instrument.check_definition(body)
    errs = [_instrument_path(e) for e in errs]
    warns: list[str] = []
    g = instrument.grammar()
    row = g.resolve(cfg.get("route"))[0] if cfg.get("route") else None
    if row and given and given != row["shortname"]:
        errs.append(INSTRUMENT_WORDS["shortname"].format(given=given, route=row["id"], want=row["shortname"]))
    if row and not errs:
        h = (cfg.get("params") or {}).get("H_days")
        sup = g.support_of(row, cfg.get("observations"), float(h) if h is not None else None, cfg.get("exit_policy"))
        if row["base"] == "short.cover":
            warns.append(INSTRUMENT_WORDS["short"].format(name=instrument.title_of(row)))
        elif sup["level"] == "testing":
            warns.append(INSTRUMENT_WORDS["testing"].format(name=instrument.title_of(row), note=sup["note"]))
    return errs, warns, cfg


def instrument_line(doc: Any) -> str | None:
    """The preview's line for business.instrument: its family's title, the route, its shortname and support — None when it names none (or no route of the grammar)."""
    if not doc or not doc.get("route"):
        return None
    g = instrument.grammar()
    row = g.resolve(doc["route"])[0]
    if not row:
        return None
    params = doc.get("params") or {}
    h = params.get("H_days") if isinstance(params, dict) else None
    try:
        h = float(h) if h is not None else None
    except (TypeError, ValueError):
        h = None
    sup = g.support_of(row, doc.get("observations") if isinstance(doc.get("observations"), dict) else None, h,
                       doc.get("exit_policy") if isinstance(doc.get("exit_policy"), dict) else None)
    return INSTRUMENT_WORDS["line"].format(title=(g.family(row["family"]) or {}).get("title") or row["family"],
                                           route=row["id"], shortname=row["shortname"], support=sup["label"])


def _store_refusal(market: dict, agent: bool) -> tuple[str, str] | None:
    """(the store gate's words for claiming `market` — an agent's say buying is the member's —, its code), or None when it may be claimed (appstore.check_claim)."""
    from . import appstore
    try:
        appstore.check_claim(market["id"], market=market)
    except appstore.NotEntitled as e:
        return e.words(agent=agent), e.code
    return None


def definition_hash(clean: dict) -> str:
    """The definition's identity: its canonical JSON without the setup_key."""
    body = {k: v for k, v in clean.items() if k != "setup_key"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                          .encode()).hexdigest()


def setup_key(clean: dict) -> str:
    return clean.get("setup_key") or "auto-" + definition_hash(clean)[:20]



def _spec(m: dict, key: str | None = None) -> dict:
    """The BYOM row's spec: the catalogue fields of the definition, who made it — and the setup's key, so the state review finds a market the app made and stopped before recording (_made_market)."""
    return {**{k: m[k] for k in markets.SPEC_FIELDS if m.get(k)}, "created_by": "agent",
            **({"setup_key": key} if key else {})}


def plan(clean: dict, *, free: str | None = None) -> dict:
    """What creating `clean` would make, now: the market (a new one: its final name, the id it would get and its catalogue view; or the store's), the business's final name, its parameters and description."""
    m, b = clean["market"], clean.get("business") or {}
    if m.get("id"):
        market = markets.get(m["id"], snapshot=False) or {"id": m["id"], "name": m["id"]}
        new, renamed = False, None
    else:
        names = _market_names(free)
        mname = unique_name(m["name"], names)
        mid = markets.byom_id(mname, free=free)
        market = markets.byom_market({"id": mid, "name": mname, "short": m["short"], "long": m["long"],
                                      "spec": db.jdump(_spec(m))})
        new, renamed = True, (m["name"] if mname != m["name"] else None)
    want = b.get("name") or market["name"]
    bname = unique_name(want, _business_names())
    text, params, sources = description(clean, market, bname)
    return {"new": new, "market": market, "market_renamed_from": renamed, "name": bname,
            "name_renamed_from": want if bname != want else None, "description": text, "params": params,
            "param_sources": sources}


def _norm(s: str) -> str:
    return " ".join(s.split()).casefold()


def with_decisions(text: str, decisions: list[str]) -> str:
    if not decisions:
        return text
    head = re.search(rf"(?im)^#{{1,3}}\s+{re.escape(prompts.DECISIONS_HEAD.lstrip('# '))}\s*$", text)
    if not head:
        return (text.rstrip() + f"\n\n{prompts.DECISIONS_HEAD}\n{prompts.DECISIONS_NOTE}\n\n"
                + "\n".join(f"- {x}" for x in decisions) + "\n")
    nxt = re.search(r"(?m)^#{1,2}\s", text[head.end():])
    end = head.end() + nxt.start() if nxt else len(text)
    section = text[head.end():end]
    missing = [x for x in decisions if _norm(x) not in _norm(section)]
    if not missing:
        return text
    return (text[:head.end()] + section.rstrip() + "\n" + "\n".join(f"- {x}" for x in missing) + "\n\n"
            + text[end:].lstrip("\n"))


def description(clean: dict, market: dict, name: str) -> tuple[str, dict, dict]:
    b = clean.get("business") or {}
    dp = market.get("default_params") if isinstance(market.get("default_params"), dict) else {}
    defaults = {k: str(v) for k, v in dp.items() if k in schemas.PARAM_KEYS and str(v or "").strip()}
    given = dict(b.get("params") or {})
    sources = {k: "market" for k in defaults}
    if b.get("description"):
        own = {k: v for k, v in businesses.sync_params_from_text(b["description"]).items() if v.strip()}
        sources.update({k: "description" for k in own})
        params = {**defaults, **own, **given}
        text = businesses.replace_params_block(b["description"], params)
    else:
        params = {**defaults, **given}
        intro = (b.get("intro") or "").strip()
        long = (market.get("long") or market.get("short") or "").strip()
        body = f"{intro}\n\n{long}" if intro and long and _norm(long) not in _norm(intro) else (intro or long)
        text = prompts.description_template({"name": name, "params": params}, market, body)
        if intro and _norm(intro) not in _norm(text):
            text = text.replace(prompts.PARAMS_END, f"{prompts.PARAMS_END}\n\n## The member's goal\n{intro}", 1)
    sources.update({k: "definition" for k in given})
    return with_decisions(text, b.get("decisions") or []), params, sources


def _excerpt(text: str, n: int = EXCERPT) -> str:
    """The beginning of a description for the preview — without its Parameters block (the preview lists them)."""
    text = re.sub(r"## Parameters\s*\n" + re.escape(prompts.PARAMS_START) + r".*?" + re.escape(prompts.PARAMS_END)
                  + r"\s*", "", text, count=1, flags=re.S)
    if len(text) <= n:
        return text
    cut = text[:n]
    return cut[:cut.rfind("\n")].rstrip() + "\n…" if "\n" in cut else cut + "…"



def warnings(clean: dict, p: dict) -> list[str]:
    """What does not block but is worth a look (needs the plan: names taken, parameters missing)."""
    m, b = clean["market"], clean.get("business") or {}
    out = []
    if p["new"]:
        if not m.get("menu"):
            out.append("market.menu is missing — the decision line item starts from a placeholder until the robot "
                       "writes it during discovery")
        if not m.get("data_sources"):
            out.append("market.data_sources is missing — discovery starts from nothing: name the sites, APIs or files "
                       "you discussed")
        if not m.get("outcomes"):
            out.append(OUTCOMES_MISSING)
        if not m.get("execution"):
            out.append("market.execution is missing — the robot will research how a trade is placed")
        if m.get("default_model"):
            from . import robot_models
            if not robot_models.is_offered(m["default_model"]):
                out.append(f"market.default_model {m['default_model']} is not a robot model HyperC offers this "
                           "install — the claim dialog pre-selects the member's Settings model instead")
        if len(m.get("long") or "") < LONG_WARN:
            out.append(f"market.long has {len(m.get('long') or '')} characters — the robot and P34 work better with "
                       "more: what is offered, what you choose, how you learn whether you were right, who the "
                       "counterparties are")
        if p["market_renamed_from"]:
            out.append(f"a market named “{p['market_renamed_from']}” exists already — the new one will be "
                       f"“{p['market']['name']}”")
    else:
        mine = db.q("SELECT name FROM businesses WHERE market_id=? ORDER BY created_at", (p["market"]["id"],))
        if mine:
            out.append(f"the member already runs {_plural(len(mine), 'business', 'businesses')} on this market ("
                       + ", ".join(f"“{r['name']}”" for r in mine[:3]) + (" …" if len(mine) > 3 else "")
                       + ") — this adds another")
    if p["name_renamed_from"]:
        out.append(f"a business named “{p['name_renamed_from']}” exists already — the new one will be “{p['name']}”")
    missing = [schemas.PARAM_LABELS[k] for k in schemas.PARAM_KEYS if not str(p["params"].get(k) or "").strip()]
    if missing:
        out.append("the robot will have to find or ask the member about: " + ", ".join(missing))
    if not b.get("decisions"):
        out.append("business.decisions is empty — the member's decisions from your conversation are the robot's most "
                   "useful input: list them")
    if b.get("description"):
        if not businesses.sync_params_from_text(b["description"]):
            out.append("business.description has no “## Parameters” block — the app adds one with the parameters")
        own = businesses.sync_params_from_text(b["description"])
        for k, v in (b.get("params") or {}).items():
            if own.get(k, "").strip() and _norm(own[k]) != _norm(v):
                out.append(f"business.params.{k} differs from the description's Parameters block — business.params "
                           "is used")
        if b.get("intro") and _norm(b["intro"]) not in _norm(b["description"]):
            out.append("business.intro is not in business.description — the robot reads it in market_definition.json "
                       "only; put it into the description if it matters for the economics")
    if b.get("steer") and not b.get("start", True):
        out.append("business.steer is kept, but the robot does not start (business.start is false) — send it with "
                   "the start: POST $APP/api/businesses/<id>/start {\"steer\": \"…\"}")
    return out


OUTCOMES_MISSING = ("market.outcomes is missing — the robot works out from nothing how each deal's outcome can be "
                    "learned: say which outcomes the market records, which can be calculated or inferred (sales of "
                    "very similar items, an item that vanished from the market, unsold at the horizon) and which "
                    "cannot")
OUTCOMES_PLAN_LABEL = "Outcomes plan"
OUTCOMES_NOT_GIVEN = ("not given — the robot works out during discovery which outcomes can be learned, and how; it "
                      "collects every deal first and labels only what it can")
OUTCOMES_STORE = "the market's own — its kit and the robot's discovery say how outcomes are learned"


def outcomes_plan(clean: dict, p: dict) -> str:
    m = clean["market"]
    text = " ".join(str((m if p["new"] else p["market"]).get("outcomes") or "").split())
    if not text:
        return OUTCOMES_NOT_GIVEN if p["new"] else OUTCOMES_STORE
    return text if len(text) <= OUTCOMES_LINE else text[:OUTCOMES_LINE - 1].rstrip() + "…"


def _usable_by_any(name: str) -> bool:
    if name.startswith("__"):
        return False
    rows = [r for r in db.q("SELECT * FROM vault") if vault.is_all(r["scope"])]
    row = vault.resolve(name, "\x00a business created now", rows)["row"]
    return bool(row) and (vault._has_value(row) or bool(vault.kept(row["name"], None)))


def _cred_view(c: dict) -> dict:
    kind = c.get("kind") or vault.guess_kind(c["name"], c.get("why", ""))
    return {"name": c["name"], "kind": kind, "why": c.get("why", ""), "url": c.get("url", ""),
            "state": "already in the Vault" if _usable_by_any(c["name"]) else "to be entered in the Vault"}


def who_of(request: Request | None) -> dict:
    c = caller.of(request)
    return {"who": c["label"], "agent": c["name"] or "", "member": not c["agent"]}


def _caller_of(by: str) -> dict:
    """who_of() again from a record's `by` (a setup the app completes after a restart)."""
    m = re.fullmatch(r"your agent \((.*)\)", by or "")
    if m:
        return {"who": by, "agent": m.group(1), "member": False}
    return {"who": MEMBER, "agent": "", "member": True} if (by or MEMBER) == MEMBER else \
        {"who": by, "agent": "", "member": False}


def _create_tip(start: bool) -> str:
    return ("Create the market and its business exactly as the check shows, and start its robot" if start else
            "Create the market and its business exactly as the check shows — the robot does not start: DATA and RUN "
            "stay off")


def preview(clean: dict, p: dict, warns: list[str], who: dict | None = None) -> dict:
    b = clean.get("business") or {}
    member = bool((who or {}).get("member"))
    market, start = p["market"], bool(b.get("start", True))
    given = [k for k in schemas.PARAM_KEYS if str(p["params"].get(k) or "").strip()]
    missing = [schemas.PARAM_LABELS[k] for k in schemas.PARAM_KEYS if k not in given]
    creds = [_cred_view(c) for c in b.get("credentials") or []]
    asked = [c for c in creds if c["state"] != "already in the Vault"]
    decisions = b.get("decisions") or []
    cc = can_create()
    what_market = (f"a new private market, “{market['name']}”," if p["new"] else
                   f"the store's market “{market.get('name')}”")
    steer = (b.get("steer") or "").strip()
    summary = (("With Create you set up " if member else "Your agent will set up ")
               + f"{what_market} and the business “{p['name']}” on it. Its description carries "
               + ("your goal, " if b.get("intro") and _norm(b["intro"]) in _norm(p["description"]) else "")
               + f"{len(given)} of the {len(schemas.PARAM_KEYS)} parameters and "
               + (f"your {_plural(len(decisions), 'decision')}" if decisions else "no decision of yours yet")
               + (f"; the robot finds or asks you about the rest ({', '.join(missing)})." if missing else ".")
               + (" You will be asked to enter " + _plural(len(asked), "credential") + " in the Vault: "
                  + ", ".join(f"“{c['name']}” ({vault.KIND_WORDS.get(c['kind'], c['kind'])})" for c in asked) + "."
                  if asked else "")
               + (" The robot starts discovering right away" + (
                   f", with this first instruction: “{steer}”" + ("" if steer[-1] in ".!?…" else ".") if steer
                   else ".") if start else " Nothing runs until you switch DATA and RUN on.")
               + ("" if cc["ok"] else f" It cannot be created right now: {cc['why']}"))
    lines = [
        {"label": "Market", "text": (f"New private market “{market['name']}”" if p["new"] else
                                     f"“{market.get('name')}” from the store") + f" — {market['id']}"},
        {"label": "Business", "text": f"“{p['name']}”"},
        {"label": "Parameters", "text": f"{len(given)} of {len(schemas.PARAM_KEYS)} given"
                                        + (f"; the robot finds or asks about: {', '.join(missing)}" if missing else "")},
        {"label": OUTCOMES_PLAN_LABEL, "text": outcomes_plan(clean, p)},
        {"label": "Your decisions", "text": "; ".join(decisions) if decisions else "none listed"},
        *([{"label": INSTRUMENT_WORDS["label"], "text": instrument_line(b.get("instrument"))}]
          if instrument_line(b.get("instrument")) else []),
        {"label": "Credentials", "text": ", ".join(f"{c['name']} ({vault.KIND_WORDS.get(c['kind'], c['kind'])}) — "
                                                   f"{c['state']}" for c in creds) if creds else "none needed"},
        {"label": "Robot", "text": ("starts discovering right away" if start else "not started: DATA and RUN off")},
        {"label": "This machine", "text": "ready" if cc["ok"] else cc["why"]},
    ]
    return {
        "already": None,
        "market": {"new": p["new"], "id": market["id"], "name": market.get("name"),
                   "renamed_from": p["market_renamed_from"], "level": market.get("level"),
                   "short": market.get("short")},
        "business": {"name": p["name"], "renamed_from": p["name_renamed_from"], "door": DOOR},
        "params": [{"key": k, "label": schemas.PARAM_LABELS[k], "value": str(p["params"].get(k) or ""),
                    "from": p["param_sources"].get(k) if str(p["params"].get(k) or "").strip() else None}
                   for k in schemas.PARAM_KEYS],
        "params_missing": missing,
        "outcomes": (clean["market"].get("outcomes") if p["new"] else p["market"].get("outcomes")) or None,
        "decisions": decisions,
        "credentials": creds,
        "start": start, "steer": b.get("steer"),
        "can_create": cc, "create_tip": _create_tip(start),
        "description_excerpt": _excerpt(p["description"]), "description_chars": len(p["description"]),
        "summary": summary, "lines": lines, "warnings": len(warns),
    }


def already_preview(b: dict, row: dict, who: dict | None = None, *, completes: bool = False) -> dict:
    """The preview of a definition this setup_key set up already: create makes nothing and answers with its business (`completes`: a setup the app stopped in the middle of — create completes it first)."""
    member = bool((who or {}).get("member"))
    m = markets.get(b["market_id"]) or {"id": b["market_id"], "name": b["market_id"]}
    ok = account.logged_in()
    robot = ("archived — nothing of it runs" if b["status"] == "archived" else
             "running" if b["started"] else "not started: DATA and RUN off")
    summary = (f"This definition was set up already: “{b['name']}” on “{m.get('name')}”, on "
               f"{_utc(row['created_at'])} by {_whom(row['by'])}"
               + (" — the app stopped in the middle of it; Create completes it" if completes else "")
               + (". Create opens it; nothing new is made." if member else
                  ". Creating it again answers with it (created: false); nothing new is made."))
    return {
        "already": {"business_id": b["id"], "name": b["name"], "market_id": b["market_id"], "status": b["status"],
                    "started": bool(b["started"]), "page": f"#/b/{b['id']}", "set_up_at": row["created_at"],
                    "completes": completes},
        "market": {"new": False, "id": m["id"], "name": m.get("name"), "renamed_from": None,
                   "level": m.get("level"), "short": m.get("short")},
        "business": {"id": b["id"], "name": b["name"], "renamed_from": None, "door": b.get("door") or DOOR},
        "can_create": {"ok": ok, "why": None if ok else NOT_LOGGED_IN},
        "create_tip": f"Open “{b['name']}” — nothing new is made",
        "summary": summary,
        "lines": [{"label": "Business", "text": f"“{b['name']}” — {b['id']}"},
                  {"label": "Market", "text": f"“{m.get('name')}” — {m['id']}"},
                  {"label": "Set up", "text": f"{_utc(row['created_at'])} by {_whom(row['by'])}"},
                  {"label": "Robot", "text": robot}],
        "warnings": 0,
    }


def _business_name(row: dict) -> str:
    d = db.jload(row["definition"], {}) or {}
    return ((d.get("business") or {}).get("name") or (d.get("market") or {}).get("name")
            or (d.get("market") or {}).get("id") or row["business_id"] or row["key"])


def history(key: str, h: str, now: float, *, healing: bool = False) -> tuple[str, Any, int]:
    row = _row(key)
    if not row:
        return "new", None, 0
    b = db.business(row["business_id"]) if row["business_id"] else None
    reused = (KEY_REUSED_DONE.format(name=b["name"], bid=b["id"]) if b else KEY_REUSED)
    if row["status"] == "creating" and _stale(row, now) and not healing:
        if b:
            return ("done", b, 0) if row["definition_hash"] == h else ("error", reused, 409)
        return "new", STOPPED, 0
    if row["status"] == "creating":
        if row["definition_hash"] != h:
            return "error", KEY_REUSED, 409
        return "error", IN_FLIGHT.format(ago=_utc(row["created_at"])), 409
    if row["status"] == "done":
        if row["definition_hash"] != h:
            return "error", reused, 409
        if not b:
            return "error", GONE.format(name=_business_name(row), bid=row["business_id"]), 410
        return "done", b, 0
    if b:
        return "error", LEFT_BEHIND.format(name=b["name"], bid=b["id"]), 409
    return "new", FAILED_BEFORE.format(error=row["error"] or "an error"), 0


def validate(raw: Any, who: dict | None = None) -> dict:
    """POST /api/setup/validate: {ok, errors, warnings, preview} — no side effects."""
    clean, errs, warns = check(raw, agent=not (who or {}).get("member", False))
    if clean is None:
        return {"ok": False, "errors": errs, "warnings": warns, "preview": None}
    key, now = setup_key(clean), time.time()
    kind, what, _status = history(key, definition_hash(clean), now)
    if kind == "error":
        return {"ok": False, "errors": [what], "warnings": warns, "preview": None}
    if kind == "done":
        row = _row(key)
        return {"ok": True, "errors": [], "warnings": warns,
                "preview": already_preview(what, row, who, completes=row["status"] == "creating")}
    free = None
    if what == STOPPED and not clean["market"].get("id"):
        mid = _made_market(_row(key))
        if mid and not db.q1("SELECT id FROM businesses WHERE market_id=? LIMIT 1", (mid,)):
            free = mid
    p = plan(clean, free=free)
    warns = warns + ([what] if what else []) + warnings(clean, p)
    return {"ok": True, "errors": [], "warnings": warns, "preview": preview(clean, p, warns, who)}



class Refused(Exception):
    """The setup is refused: (status, detail) — the route's HTTPException."""

    def __init__(self, status: int, detail: Any):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def _first_line(e: BaseException) -> str:
    return (str(e) or type(e).__name__).splitlines()[0][:300]


def _row(key: str) -> dict | None:
    return db.q1("SELECT * FROM market_setups WHERE key=?", (key,))


def _stale(row: dict, now: float) -> bool:
    """A `creating` setup nobody works on: one of an earlier run of the app (another BOOT_ID — at once: a restart ends every request), or one with no step for STUCK_S."""
    return (row["status"] == "creating"
            and ((row.get("boot") or "") != BOOT_ID or now - float(row["updated_at"] or 0) > STUCK_S))


def _decide(key: str, h: str, now: float) -> dict | None:
    """What the record of `key` means for this request (after _heal): the business to answer with (a replay), None (go on), or a refusal — history()'s words and status."""
    kind, what, status = history(key, h, now, healing=True)
    if kind == "error":
        raise Refused(status, what)
    return what if kind == "done" else None


def _take_stale(key: str, now: float) -> dict | None:
    """The record of `key` when it is stale, taken over by this request (this run's boot id, a fresh clock: a second request then waits — IN_FLIGHT — instead of healing it too); else None."""
    with db._write_lock:
        row = _row(key)
        if not row or not _stale(row, now):
            return None
        db.update("market_setups", "key", key, {"boot": BOOT_ID, "updated_at": now})
    return row


def _heal(key: str, now: float) -> None:
    """A retry of a setup the app stopped in the middle of closes it now, as the state review would (_repair_row): completed when its business exists, else failed."""
    row = _take_stale(key, now)
    if row is None:
        return
    try:
        _repair_row(row, now, apply=True)
    except Exception as e:
        db.update("market_setups", "key", key, {"boot": "", "updated_at": time.time()})
        raise Refused(500, HEAL_FAILED.format(error=_first_line(e))) from e


def _claim(key: str, h: str, clean: dict, who: dict, now: float) -> tuple[dict | None, str | None]:
    """Record the setup as `creating`, with the id its business will get and this run's boot id — the check and the write in one step under the write lock (two requests with one key never both create)."""
    with db._write_lock:
        b = _decide(key, h, now)
        if b:
            return b, None
        over = daily_words(now)
        if over:
            raise Refused(429, over)
        bid = db.new_id("biz")
        row = {"definition_hash": h, "definition": db.jdump(clean), "market_id": None, "business_id": bid,
               "by": who["who"], "status": "creating", "error": None, "boot": BOOT_ID, "created_at": now,
               "updated_at": now}
        if _row(key):
            db.update("market_setups", "key", key, row)
        else:
            db.insert("market_setups", {"key": key, **row})
    return None, bid


def _mark(key: str, **fields: Any) -> None:
    db.update("market_setups", "key", key, {**fields, "updated_at": time.time()})


def _summary(b: dict) -> dict:
    """The business, compactly (the create answer's `business`)."""
    m = markets.get(b["market_id"]) or {}
    return {"id": b["id"], "name": b["name"], "market_id": b["market_id"], "market_name": m.get("name", ""),
            "stage": b["stage"], "stage_title": prompts.STAGE_TITLES.get(b["stage"], b["stage"]),
            "status": b["status"], "started": bool(b["started"]), "folder": b["folder"],
            "created_at": b["created_at"]}


def _links(app: str, bid: str) -> dict:
    return {"business_page": f"{app}#/b/{bid}", "agent_guide": f"{app}api/businesses/{bid}/agent-guide",
            "digest": f"{app}api/businesses/{bid}/digest", "notes": f"{app}api/businesses/{bid}/notes",
            "setup": f"{app}api/businesses/{bid}/setup"}


def _next(app: str, b: dict, creds: list[dict], start: bool, steer: str | None) -> list[str]:
    """The plain-English next steps of the create answer."""
    bid = b["id"]
    out = [f"Give the member the business page: {app}#/b/{bid} — its description holds their decisions; they may "
           "adjust it."]
    for c in creds:
        kw = vault.KIND_WORDS.get(c["kind"], "credential")
        if c["state"] == "saved":
            out.append(f"The {kw} “{c['name']}” is in the Vault already — nothing to do.")
            continue
        out.append(f"Ask the member to enter the {kw} “{c['name']}” in the Vault: {app}{c['vault_link']} opens the "
                   f"Passwords & Keys page (the vault) with the name filled in (also on the business's Tasks tab). Never ask for the "
                   "value in the chat.")
    if b.get("status") == "archived":
        out.append("The business is archived: nothing of it runs and nothing of it is deleted — the member unarchives "
                   "it on its page when they want it to run again.")
    elif start:
        out.append(f"The robot starts discovering now. Check its digest ({app}api/businesses/{bid}/digest) as often "
                   "as each answer's next_check_s says — schedule that check now (setup guide, step 8).")
    else:
        out.append("Nothing runs yet: the member switches DATA and RUN on at the top of the business page — or, when "
                   f"they ask you to, POST {app}api/businesses/{bid}/start"
                   + (" — its first step then reads the definition's first instruction by itself." if steer else "."))
    out.append(f"From now on this business's own guide is your reference: {app}api/businesses/{bid}/agent-guide.")
    return out


def _request_credentials(b: dict, creds: list[dict], created_by: str) -> list[dict]:
    from . import agent_api
    out, bid = [], b["id"]
    for c in creds:
        name = c["name"]
        kind = c.get("kind") or vault.guess_kind(name, c.get("why", ""))
        if vault.met(name, bid) or vault.kept(name, bid):
            out.append({"name": name, "kind": kind, "state": "saved", "task_id": None, "vault_link": None})
            continue
        same = db.q1("SELECT id FROM tasks WHERE business_id=? AND status='open' AND vault_name=? ORDER BY id DESC "
                     "LIMIT 1", (bid, name))
        if same:
            tid = same["id"]
        else:
            signup, now = c.get("url") or "", time.time()
            tid = db.insert("tasks", {"business_id": bid, "list": "checklist", "title": vault.request_title(name, kind),
                                      "body": vault.request_body(name, kind, c.get("why") or "", signup), "links": "[]",
                                      "owner": "user", "category": "registration", "status": "open",
                                      "created_by": created_by, "vault_name": name, "created_at": now,
                                      "updated_at": now})
            agent_api._vault_link_task(tid, name, kind, bid, signup)
        out.append({"name": name, "kind": kind, "state": "requested", "task_id": tid,
                    "vault_link": vault.link(name, kind, bid, tid)})
    if creds:
        events.state(bid, "checklist")
        events.state(bid, "tasks")
    return out


def _cred_states(b: dict, creds: list[dict]) -> list[dict]:
    """Where each credential of a finished setup stands now (a replay's `next`): stored, or its open request."""
    out = []
    for c in creds:
        name = c["name"]
        kind = c.get("kind") or vault.guess_kind(name, c.get("why", ""))
        if vault.met(name, b["id"]) or vault.kept(name, b["id"]):
            out.append({"name": name, "kind": kind, "state": "saved", "task_id": None, "vault_link": None})
            continue
        t = db.q1("SELECT id FROM tasks WHERE business_id=? AND status='open' AND vault_name=? ORDER BY id DESC "
                  "LIMIT 1", (b["id"], name))
        out.append({"name": name, "kind": kind, "state": "requested", "task_id": t["id"] if t else None,
                    "vault_link": vault.link(name, kind, b["id"], t["id"] if t else None)})
    return out


def _trash_folder(mid: str | None, bid: str | None) -> str | None:
    """The folder businesses.create made for `bid` before it stopped, with no business row: moved to the trash."""
    if not (mid and bid) or db.business(bid):
        return None
    folder = businesses.folder_for(mid, bid)
    if not folder.exists() or db.q1("SELECT id FROM businesses WHERE folder=? LIMIT 1", (str(folder),)):
        return None
    businesses.to_trash(folder, config.TRASH_DIR / f"{folder.name}-{int(time.time())}")
    return str(folder)


def _made_market(row: dict) -> str | None:
    """The new market a setup made: its record's — or, when the app stopped between making it and recording it, the BYOM market whose spec carries this setup's key."""
    if row["market_id"]:
        return row["market_id"]
    for r in db.q("SELECT id, spec FROM byom_markets WHERE spec LIKE ?", (f"%{row['key']}%",)):
        if (db.jload(r["spec"], {}) or {}).get("setup_key") == row["key"]:
            return r["id"]
    return None


def _drop_market(mid: str | None) -> bool:
    """Remove a BYOM market a setup made, when no business (archived ones included) uses it."""
    if not mid or db.q1("SELECT id FROM businesses WHERE market_id=? LIMIT 1", (mid,)):
        return False
    if not db.q1("SELECT id FROM byom_markets WHERE id=?", (mid,)):
        return False
    db.x("DELETE FROM byom_markets WHERE id=?", (mid,))
    markets._cache.pop("catalog", None)
    return True


def _undo(bid: str | None, mid: str | None, new_market: bool) -> None:
    from . import codex_runner, ram
    if bid and db.business(bid):
        try:
            codex_runner.stop_business(bid, "its setup failed")
            ram.stop_business(bid, "its setup failed")
        except Exception:
            pass
        businesses.delete(bid)
    else:
        _trash_folder(mid, bid)
    if new_market:
        _drop_market(mid)


def _whole(b: dict, market: dict) -> list[str]:
    """What businesses.create writes after the business row, for a business it did not finish (the app stopped in the middle of it): the line item, the skills, the manuals — each only when missing."""
    from . import contract
    steps, folder = [], pathlib.Path(b["folder"])
    if not (b.get("line_item") or "").strip():
        contract.set_line_item(b["id"], contract.default_line_item(b, market), who="template")
        steps.append("its decision line item")
    if not (folder / "skills" / "market").is_dir():
        businesses.install_skills(db.business(b["id"]), market)
        steps.append("its skills")
    if not (folder / "AGENTS.md").exists():
        businesses.write_agents_md(db.business(b["id"]))
        steps.append("its manuals")
    return steps


def _doc_by(who: dict) -> str:
    """market_definition.json's `created_by`."""
    return MEMBER if who["member"] else (f"the member's agent ({who['agent']})" if who["agent"] else AN_AGENT)


def _finish(b: dict, clean: dict, key: str, who: dict, *, at: float, new: bool,
            resumed: bool = False) -> tuple[dict, list[dict], list[str]]:
    bid = b["id"]
    b_def = clean.get("business") or {}
    start, steer = bool(b_def.get("start", True)), b_def.get("steer")
    steps: list[str] = []
    if resumed:
        steps += _whole(b, markets.get(b["market_id"]) or {})
    path = pathlib.Path(b["folder"]) / DEFINITION_FILE
    if not path.exists():
        doc = {"about": prompts.MARKET_DEFINITION_ABOUT, "created_by": _doc_by(who),
               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)), **clean, "setup_key": key}
        businesses._put(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
        steps.append(DEFINITION_FILE)
    inst_said = None
    if b_def.get("instrument") and not instrument.current(bid):
        try:
            errs = instrument.apply_definition(db.business(bid) or b, b_def["instrument"])
        except Exception as e:
            errs = [f"{type(e).__name__}: {e}"]
        if errs:
            inst_said = INSTRUMENT_WORDS["failed"].format(errors="; ".join(str(x) for x in errs[:5]))
            events.emit("error", inst_said, business_id=bid)
            db.notify(bid, "warn", inst_said)
        else:
            inst_said = "recorded"
            steps.append(INSTRUMENT_WORDS["applied"])
    creds = _request_credentials(b, b_def.get("credentials") or [], "member" if who["member"] else who["who"])
    old = (db.business(bid) or b)["meta"].get("setup")
    setup = dict(old) if isinstance(old, dict) and old.get("key") == key else {}
    if not setup:
        steps.append("its setup record")
    setup.update({"by": who["who"], "agent": who["agent"] or None, "at": at, "key": key,
                  "decisions": list(b_def.get("decisions") or []), "steer": steer or None,
                  "definition_file": DEFINITION_FILE, "credentials": [c["name"] for c in creds], "market_new": new})
    if inst_said:
        setup["instrument"] = inst_said
    db.merge_meta(bid, setup=setup)
    asked = sum(1 for c in creds if c["state"] == "requested")
    n_dec = len(b_def.get("decisions") or [])
    if not setup.get("announced"):
        events.system(bid, created_words(who["who"], n_dec, asked, start, resumed=resumed))
        db.notify(bid, "success", notify_words(b["name"], who["who"], n_dec, asked, start))
        setup["announced"] = True
        db.merge_meta(bid, setup=setup)
    if start and not setup.get("started"):
        now_b = db.business(bid)
        if not now_b["started"] and now_b["status"] != "archived":
            from . import orchestrator
            orchestrator.start_robot(bid, steer, who=who["who"])
            steps.append("the robot's start")
        setup = {**((db.business(bid) or {}).get("meta", {}).get("setup") or setup), "started": True}
        db.merge_meta(bid, setup=setup)
    return db.business(bid), creds, steps


def _replay(b: dict, clean: dict, key: str, app: str) -> dict:
    """The answer to a setup sent again: its business as it is now."""
    b_def = clean.get("business") or {}
    creds = _cred_states(b, b_def.get("credentials") or [])
    return {"created": False, "business_id": b["id"], "market_id": b["market_id"], "setup_key": key,
            "business": _summary(b), "links": _links(app, b["id"]),
            "next": _next(app, b, creds, bool(b["started"]), b_def.get("steer")),
            "said": said_words(b["name"], False, bool(b["started"]), b["status"] == "archived"),
            "created_at": (_row(key) or {}).get("created_at")}


def create(raw: Any, *, who: dict, app: str) -> dict:
    """POST /api/setup/markets."""
    if not account.logged_in():
        raise Refused(401, NOT_LOGGED_IN)
    clean, errs, _warns, code = _check(raw, None, not who["member"])
    if clean is None:
        if code:
            from . import appstore
            raise Refused(appstore.NotEntitled.STATUS.get(code, 402), {"errors": errs, "code": code})
        raise Refused(422, {"errors": errs})
    key, h = setup_key(clean), definition_hash(clean)
    _heal(key, time.time())
    replay, bid = _decide(key, h, time.time()), None
    if replay is None:
        full = ops.capacity_refusal()
        if full:
            raise Refused(409, capacity_words(full))
        replay, bid = _claim(key, h, clean, who, time.time())
    if replay is not None:
        return _replay(replay, clean, key, app)
    b_def = clean.get("business") or {}
    start, steer = bool(b_def.get("start", True)), b_def.get("steer")
    at = float((_row(key) or {}).get("created_at") or time.time())
    mid, new = None, False
    try:
        p = plan(clean)
        new = p["new"]
        if new:
            m = clean["market"]
            mid = markets.add_byom(p["market"]["name"], m["short"], m["long"], spec=_spec(m, key))["id"]
        else:
            mid = p["market"]["id"]
        _mark(key, market_id=mid)
        market = markets.get(mid, snapshot=False) or p["market"]
        text, params, _src = description(clean, market, p["name"])
        b = businesses.create(mid, name=p["name"], door=DOOR, intro=b_def.get("intro") or "", params=params,
                              description=text, bid=bid)
        b, creds, _steps = _finish(b, clean, key, who, at=at, new=new)
        _mark(key, status="done", error=None)
    except Exception as e:
        error = _first_line(e)
        try:
            _undo(bid, mid, new)
        finally:
            left_b = bid if bid and db.business(bid) else None
            left_m = mid if mid and (not new or db.q1("SELECT id FROM byom_markets WHERE id=?", (mid,))) else None
            _mark(key, status="failed", error=error, business_id=left_b, market_id=left_m)
            db.notify(None, "error", failed_words(b_def.get("name") or clean["market"].get("name")
                                                  or clean["market"].get("id") or "", who["who"], error))
            events.state(None, "businesses")
        from . import appstore
        if isinstance(e, appstore.NotEntitled):
            raise Refused(e.status, {"errors": [e.words(agent=not who["member"])], "code": e.code}) from e
        if isinstance(e, ValueError):
            raise Refused(422, {"errors": [FAILED.format(error=error)]}) from e
        raise Refused(500, FAILED.format(error=error)) from e
    events.state(None, "businesses")
    out = {"created": True, "business_id": b["id"], "market_id": mid, "setup_key": key, "business": _summary(b),
           "links": _links(app, b["id"]), "next": _next(app, b, creds, start, steer),
           "said": said_words(b["name"], True, start)}
    inst = ((b.get("meta") or {}).get("setup") or {}).get("instrument")
    if inst and inst != "recorded":
        out["warnings"] = [inst]
    return out



PROBLEM = "A market setup stopped half-way"


def repair_stuck(now: float, apply: bool) -> list[dict]:
    """Setups still `creating` that nobody works on (_stale): the app stopped in the middle of `create`."""
    out = []
    for row in db.q("SELECT * FROM market_setups WHERE status='creating' AND (boot!=? OR updated_at<?) "
                    "ORDER BY created_at", (BOOT_ID, now - STUCK_S)):
        if not apply:
            out.append(_repair_row(row, now, apply=False))
            continue
        row = _take_stale(row["key"], now)
        if row is None:
            continue
        try:
            out.append(_repair_row(row, now, apply=True))
        except Exception as e:
            db.update("market_setups", "key", row["key"], {"boot": "", "updated_at": time.time()})
            out.append({"business": db.business(row["business_id"]) if row["business_id"] else None,
                        "problem": PROBLEM, "evidence": _evidence(row),
                        "fix": f"completing it failed: {_first_line(e)} — the next review tries again",
                        "applied": False})
    return out


def _evidence(row: dict) -> str:
    return (f"the setup of “{_business_name(row)}” ({row['key']}) by {row['by'] or MEMBER} has been “creating” since "
            f"{_utc(row['created_at'])}, its last step {_utc(row['updated_at'])}"
            + ("" if (row.get("boot") or "") == BOOT_ID else "; the app restarted since"))


def _repair_row(row: dict, now: float, apply: bool) -> dict:
    """repair_stuck for one record (also a retry's, _heal): what it found and what it did."""
    d = db.jload(row["definition"], {}) or {}
    new = not (d.get("market") or {}).get("id")
    b = db.business(row["business_id"]) if row["business_id"] else None
    ev = _evidence(row)
    if b:
        fix = "none"
        if apply:
            b, _creds, steps = _finish(b, d, row["key"], _caller_of(row["by"]), at=float(row["created_at"]),
                                       new=new, resumed=True)
            db.update("market_setups", "key", row["key"], {"status": "done", "error": None, "updated_at": now})
            fix = (f"completed it — “{b['name']}” is set up"
                   + (f" ({', '.join(steps)} added)" if steps else " (only the record was left open)"))
        return {"business": b, "problem": PROBLEM, "evidence": ev, "fix": fix, "applied": apply}
    if not apply:
        return {"business": None, "problem": PROBLEM, "evidence": ev, "fix": "none", "applied": False}
    fixes = []
    folder = _trash_folder(row["market_id"], row["business_id"])
    if folder:
        fixes.append(f"moved the half-made folder {folder} to the trash")
    mid = _made_market(row) if new else None
    if _drop_market(mid):
        fixes.append(f"removed the market {mid} it had made (no business uses it)")
    left = mid if mid and db.q1("SELECT id FROM byom_markets WHERE id=?", (mid,)) else None
    db.update("market_setups", "key", row["key"], {
        "status": "failed", "updated_at": now, "business_id": None, "market_id": left if new else row["market_id"],
        "error": "the app stopped in the middle of setting it up"})
    fix = ("marked it failed — nothing of it was kept, so the same definition may be sent again"
           + ("; " + "; ".join(fixes) if fixes else ""))
    return {"business": None, "problem": PROBLEM, "evidence": ev, "fix": fix, "applied": True}



def _markdown(text: str) -> Response:
    return Response(text, media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-store"})


async def _definition(request: Request) -> Any:
    n = request.headers.get("content-length") or ""
    if n.isdigit() and int(n) > BODY_MAX:
        raise HTTPException(413, f"the request is {int(n) / 1000:,.0f} KB — a definition is at most "
                                 f"{DEFINITION_MAX // 1000} KB")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > BODY_MAX:
            raise HTTPException(413, f"the request is over {BODY_MAX // 1000} KB — a definition is at most "
                                     f"{DEFINITION_MAX // 1000} KB")
    try:
        body = json.loads(bytes(raw) or b"null")
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict) or "definition" not in body:
        raise HTTPException(422, {"errors": ['send {"definition": {…}} — the market definition as a JSON object '
                                             '(or the pasted text as a string)']})
    return body["definition"]


def guide(request: Request, *, skill: bool) -> str:
    app = None if skill else connect.links(request)["app_url"].rstrip("/")
    return prompts.setup_guide_md(app, port=config.PORT, public_base=config.PUBLIC_BASE_URL, fields=field_rows(),
                                  execution_kinds=EXECUTION_KINDS, example=EXAMPLE,
                                  limits={"definition_kb": DEFINITION_MAX // 1000, "daily": daily_limit()},
                                  skill=skill)


@router.get("/setup.md")
def setup_md(request: Request, as_: str = Query("", alias="as")):
    return _markdown(guide(request, skill=as_ == "skill"))


CLI_FILE = pathlib.Path(__file__).parent / "data" / "hcb_agent.py"


@router.get("/hcb-agent.py")
def cli():
    """The command-line helper, with this app's build stamped in (config.app_version; no address, no token)."""
    text = CLI_FILE.read_text()
    text = re.sub(r'^APP_VERSION = "[^"]*"', f'APP_VERSION = "{config.app_version()}"', text, count=1, flags=re.M)
    return Response(text, media_type="text/x-python; charset=utf-8",
                    headers={"Cache-Control": "no-store", "Content-Disposition": 'inline; filename="hcb-agent.py"'})


@router.get("/api/setup")
def setup_info(request: Request):
    a = connect.links(request)["app_url"]
    now = time.time()
    return {"version": VERSION, "app_version": config.app_version(), "guide_url": a + "setup.md",
            "skill_url": a + "setup.md?as=skill", "cli_url": a + "hcb-agent.py", "schema": SCHEMA,
            "params": [{"key": k, "label": label, "help": hint} for k, label, hint in schemas.PARAMS],
            "execution_kinds": list(EXECUTION_KINDS), "execution_kinds_help": dict(EXECUTION_KINDS),
            "limits": {"definition_kb": DEFINITION_MAX // 1000, "daily": daily_limit(),
                       "used_24h": len(_daily_used(now)), "decisions": 30, "credentials": 10, "links": 20},
            "can_create": can_create(now), "example": EXAMPLE}


@router.get("/api/setup/prompt")
def setup_prompt(request: Request):
    u = connect.links(request)
    prompt = prompts.setup_prompt(workspace_url=u["workspace_url"], app_url=u["app_url"],
                                  study=prompts.p34_study(prompts.p34_local_docs()))
    w = dialog_words(u)
    return {"title": w["title"], "intro": w["intro"], "prompt": prompt,
            "variants": prompts.setup_variants(prompt, local=u["mode"] == "local"), "does": w["does"],
            "security": w["security"], "links": links_for(u), "mode": u["mode"], "workspace_url": u["workspace_url"],
            "words": w}


@router.post("/api/setup/validate")
async def setup_validate(request: Request):
    raw = await _definition(request)
    return await run_in_threadpool(validate, raw, who_of(request))


@router.post("/api/setup/markets")
async def setup_create(request: Request):
    raw = await _definition(request)
    who, app = who_of(request), connect.links(request)["app_url"]
    try:
        return await run_in_threadpool(create, raw, who=who, app=app)
    except Refused as e:
        return JSONResponse({"detail": e.detail}, status_code=e.status)


@router.get("/api/businesses/{bid}/setup")
def business_setup(bid: str):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    setup = b["meta"].get("setup") if isinstance(b["meta"].get("setup"), dict) else None
    row = _row(setup["key"]) if setup and setup.get("key") else None
    definition = db.jload(row["definition"], None) if row else None
    if setup and definition is None:
        try:
            doc = json.loads((pathlib.Path(b["folder"]) / (setup.get("definition_file") or DEFINITION_FILE))
                             .read_text())
            definition = {k: v for k, v in doc.items() if k not in ("about", "created_by", "at")}
        except (OSError, ValueError, AttributeError):
            definition = None
    return {"setup": setup, "definition": definition, "notice": notice_words(setup) if setup else None}
