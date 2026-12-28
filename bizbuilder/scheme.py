from __future__ import annotations

import json
import os
import pathlib
import re
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, events, timeline, workflow_schema

router = APIRouter()


SIDES = ("buy", "sell", "both", "none")
ROLES = ("deals", "liquidation", "payment", "data", "decision", "custody", "fees", "logistics", "other")
WHO = ("robot", "member", "market", "app")
STATUSES = ("live", "planned", "needs_login", "blocked", "unknown")
STEP_FIELDS = ("n", "party", "side", "role", "url", "what", "next", "next_n", "who", "status", "vault", "evidence")
STEPS_MIN, STEPS_MAX = 2, 30
SUMMARY_MIN, SUMMARY_MAX = 10, 300
PARTY_MAX, WHAT_MAX, NEXT_MAX, EVIDENCE_MAX, URL_MAX, VAULT_MAX, WHY_MAX = 120, 300, 200, 200, 300, 80, 300
DOC_MAX = 32_768
VERSIONS_KEPT = 20
EXECUTION_SLACK_S = 60.0
AGE_DAYS = 14
STALE_REPORT_S = 3 * 86400.0
MISSING_REPORT_S = 86400.0
TOKEN_SEGMENT = re.compile(r"[A-Za-z0-9_-]{16,}")

SKILL = "skills/scheme.md"
FILE = "research/SCHEME.md"
REPORT_FILE = "research/scheme.json"
ACTION = "scheme"
RUN_TITLE = "Update the scheme"
MARKER = "<!-- hcb:scheme — written by the app — never edit it (the robot records the scheme with `hcb scheme report`) -->"
FILE_MAX = 200_000
SINCE_SETTING = "scheme_since"

SIDE_WORDS = {"buy": "Buy", "sell": "Sell", "both": "Both", "none": "—"}
SIDE_TIPS = {"buy": "Where the business buys — the deals come from here",
             "sell": "Where the business sells or liquidates what it bought",
             "both": "The business buys and sells here", "none": "Neither buys nor sells here"}
ROLE_WORDS = {"deals": "Deals", "liquidation": "Selling", "payment": "Payment", "data": "Data", "decision": "Decision",
              "custody": "Custody", "fees": "Fees", "logistics": "Logistics", "other": "Other"}
WHO_WORDS = {"robot": "by the robot", "member": "by you", "market": "by the market", "app": "by the app"}
WHO_FILE = {**WHO_WORDS, "member": "by the member"}
SIDE_FILE = {"buy": "buys here", "sell": "sells here", "both": "buys and sells here", "none": ""}
STATUS_WORDS = {"live": "Live", "planned": "Planned", "needs_login": "Needs a login", "blocked": "Blocked",
                "unknown": "Not checked yet"}
STATUS_TONES = {"live": "ok", "planned": "muted", "needs_login": "warn", "blocked": "bad", "unknown": "muted"}

WORDS = {
    "script": "only a robot run records the scheme (a script cannot)",
    "doc": "the scheme must be a JSON object {summary, steps} (`hcb scheme schema` prints the format and an example)",
    "cart": "{path}: a cart or checkout link is the member's — never in the scheme (give the site's address)",
    "token": ("{path}: a path part of {size} characters mixing letters and digits looks like a personal token or a "
              "private document's id — use the site's address, not a personal link"),
    "text_token": ("{path}: a link here has a path part of {size} characters mixing letters and digits — it looks like "
                   "a personal token or a private document's id: name the site (its address), never a personal link"),
    "text_tail": ("{path}: a link here has a query string (“?…”) or a fragment (“#…”) — a cart or personal token may "
                  "sit there: name the site (its address without “?…” or “#…”), never a personal link"),
    "query": "{path}: no query string (“?…”) — use the site's address, not a personal link",
    "fragment": "{path}: no fragment (“#…”) — use the site's address",
    "login": "{path}: no user name or password in an address",
    "http": "{path}: the party's site as an http(s) address (https://…) — or leave `url` out when it has none",
    "gate": (f"no scheme recorded yet ({SKILL}): `hcb scheme schema`, then write {REPORT_FILE} and `hcb scheme report "
             f"--file {REPORT_FILE}` — every party in order, its side, its site, what happens there and the next "
             "step"),
    "gate_timeline": (f"the scheme has no timeline yet ({SKILL}, “The timeline”): add `timeline` to {REPORT_FILE} — "
                      "t = 0 (the purchase, or the sale of a short cycle), the auction period if it bids, the lead "
                      "times, when it becomes sellable, how it sells (at once to a market maker, over time, or one sale "
                      "with a probability; buy box, order book, market maker or find a customer), the write-off cutoff "
                      f"and the liquidation after it — then `hcb scheme report --file {REPORT_FILE}` again"),
    "no_buy": ("no buy step (side buy or both): where does the business get its deals? A business that genuinely buys "
               "nothing (a pure data business) says why in `summary`."),
    "no_sell": ("no sell step (side sell or both): where does it sell or liquidate what it bought? A business that "
                "genuinely sells nothing says why in `summary`."),
    "no_url": "{path}: a {side} step without its site — add `url` (the party's address)",
    "no_vault": ("{path}: no Vault entry named “{name}” here yet — `hcb vault request {name} --kind login …` (the "
                 "entry's NAME only, never its value)"),
    "source_missing": "The data source “{name}” ({host}) is not in the scheme.",
    "site_missing": "The market's own site ({host}) is not in the scheme.",
    "file_instrument": ("**The instrument it implements** (research/INSTRUMENT.md — binding): {name}, route `{route}` — "
                        "operations {ops}, close rule “{close}”."),
    "file_instrument_pending": ("NOT REBUILT YET: the member committed “{new}” — business change #{seq}, which "
                                "rebuilds the market for it, waits to start{wait}; until it starts, the business runs "
                                "as built for the route above."),
    "file_instrument_pending_fix": ("NOT REBUILT YET: the member asked the robot to choose a supported instrument in "
                                    "place of “{old}” — business change #{seq}, which re-picks it and rebuilds the "
                                    "market, waits to start{wait}; until it starts, the business runs as built for the "
                                    "route above."),
    "file_instrument_pending_first": ("**The instrument it implements**: NOT REBUILT YET — the member committed "
                                      "“{new}”: business change #{seq}, which rebuilds the market for it, waits to "
                                      "start{wait}; until it starts, the business runs as built now."),
}

WORDS_UI = {
    "title": "How this business makes money",
    "lane_head": "How it makes money",
    "col_step": "Step", "col_party": "Party", "col_side": "Side", "col_website": "Website",
    "col_what": "What happens", "col_next": "Next step",
    "chip_current": "Up to date", "chip_draft": "Draft from what the app knows — the robot confirms it",
    "chip_none": "Not written yet",
    "draft_line": ("The robot has not written the scheme yet: these rows are what the app already knows (the market, "
                   "the robot's data sources). The robot confirms and completes it."),
    "draft_pay": "The member opens the cart's checkout link and pays",
    "draft_pay_robot": ("The app's pay robot pays the cart in its browser with the member's checkout code (no money "
                        "is charged)"),
    "empty_label": "Not written yet",
    "empty_setup": ("The robot writes it at the end of Discover: who the business buys from, who it sells to, and in "
                    "which steps."),
    "empty_later": ("The robot is asked to write it (with its daily data check, or in a run of its own within a day) "
                    "— who the business buys from, who it sells to, and in which steps. “Ask the robot to update it” "
                    "writes it now."),
    "asked_check": ("the robot is asked once to check it (with its daily data check, or in a run of its own within a "
                    "day)."),
    "warnings": "Worth a look",
    "update": "Ask the robot to update it", "write": "Ask the robot to write it",
    "update_tip": ("A robot run now (charged like any robot run): it checks every party, side and site against its "
                   "research and records the scheme again."),
    "update_confirm_title": "Ask the robot to update the scheme?",
    "update_confirm_text": ("A robot run now, charged like any robot run: it checks every party, its side and its site "
                            "against its research, and records the scheme again. Say what to change, if anything."),
    "update_ok": "Ask the robot", "cancel": "Cancel",
    "update_done": f"“{RUN_TITLE}” is queued — watch it in the thinking console.",
    "busy": "A robot is updating the scheme now.",
    "running": "The robot is updating the scheme now — watch it in the thinking console.",
    "open_file": "Open SCHEME.md", "close": "Close",
    "file_tip": f"{FILE}: the app's copy of this table, for the robots and your agent",
    "written": "Written by the robot {ago}",
    "copied": "Copied from “{name}” {ago}",
    "next_step": "Step {n}",
    "the_end": "—",
    "no_site": "—",
    "instrument_label": "Instrument",
    "instrument_tip": ("The instrument the robots build and rework this market by: {name} ({shortname}) — {base}; "
                       "{support}; {owner}. Open the Instrument tab to read it or change it."),
    "instrument_tip_stale": ("The instrument changed to {name} ({shortname}) — {base}; {support} — after this scheme "
                             "was written: the robot records it again for this route. Open the Instrument tab."),
    "instrument_owner": {"member": "chosen by you", "agent": "chosen by your agent",
                         "definition": "chosen in your agent's market definition", "robot": "recorded by the robot"},
    "instrument_violation": "the robot chose it — your question on the Tasks tab decides",
    "instrument_none": "No instrument recorded yet",
    "instrument_none_tip": ("The robot records the instrument this business runs (the Instrument tab) — you can choose "
                            "one yourself there."),
    "stale_instrument_chip": "Out of date — the instrument changed",
    "stale_instrument_text": "the instrument changed after it (to “{name}”: {how})",
    "stale_instrument_line": ("The instrument changed to “{name}” after this was written ({how}): the robot records "
                              "the scheme again for this route — its parties, its steps and its timeline."),
    "stale_instrument_how": {"commit": "{who} committed it{change}",
                             "fix": "the robot's supported route in place of the one HyperC does not support yet, as "
                                    "you agreed"},
    "stale_instrument_how_robot": {"commit": "{who} committed it{change}",
                                   "fix": "a supported route replaced the one HyperC does not support yet, as the "
                                          "member agreed"},
    "stale_instrument_who": {"member": "you", "agent": "your agent"},
    "stale_instrument_who_robot": {"member": "the member", "agent": "the member's agent"},
    "stale_instrument_change": " — business change #{seq}",
    "stale_instrument_copied": "it was written for the instrument “{built}”, not for this business's “{name}”",
    "stale_change_copied": "the source business went back to Discover after it for a business change — this copy "
                           "records it again for its own market",
    "stale_terms_copied": "its timeline was drawn for other time terms than this business's instrument binds ({what})",
    "stale_instrument_copied_first": "it was written before this business's instrument (“{name}”) was chosen",
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS scheme_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  doc TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL DEFAULT 'robot',
  run_id TEXT,
  why TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS scheme_versions_business ON scheme_versions(business_id, id);
""")
SINCE_SQL = (f"INSERT OR IGNORE INTO settings(key, value) VALUES ('{SINCE_SETTING}', "
             "CAST(ROUND((julianday('now') - 2440587.5) * 86400.0, 3) AS TEXT));")
db.register_post_schema(SINCE_SQL)
TIMELINE_SINCE_SQL = SINCE_SQL.replace(f"'{SINCE_SETTING}'", f"'{timeline.SINCE_SETTING}'")
db.register_post_schema(TIMELINE_SINCE_SQL)
REASON_SINCE_SQL = SINCE_SQL.replace(f"'{SINCE_SETTING}'", f"'{timeline.REASON_SINCE_SETTING}'")
db.register_post_schema(REASON_SINCE_SQL)
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("scheme_versions",) if t not in workflow_schema.BUSINESS_TABLES))


class Invalid(ValueError):
    """A document refused: every error at once."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


EXAMPLE = {
    "summary": ("Deals come from t5market.com's h10 session desk through a cart the robot fills; the member pays at "
                "checkout; the units sell back to the desk over 8 sessions, the rest is written off."),
    "steps": [
        {"n": 1, "party": "t5market.com — public history API", "side": "none", "role": "data",
         "url": "https://t5market.com/api/docs",
         "what": "History, deals and the sales tape for the P34 tables (collectors/fetch_history.py, every session)",
         "next": "Step 2 — P34 picks the deals", "next_n": 2, "who": "robot", "status": "live",
         "evidence": "research/discovery.md, Sources table"},
        {"n": 2, "party": "HyperC P34", "side": "none", "role": "decision", "url": "https://hyperc.com",
         "what": "Picks the deals and the quantities from each h10 menu", "next": "Step 3 — the cart",
         "next_n": 3, "who": "app", "status": "live"},
        {"n": 3, "party": "t5market.com — h10 session desk", "side": "buy", "role": "deals",
         "url": "https://t5market.com",
         "what": "The robot fills a trade cart with the picked lines through the market's agent API (the "
                 "workspace's agent identity: no login)",
         "next": "Step 4 — pay the cart", "next_n": 4, "who": "robot", "status": "live",
         "evidence": "research/execution.md"},
        {"n": 4, "party": "t5market.com — checkout", "side": "buy", "role": "payment", "url": "https://t5market.com",
         "what": "The member opens the cart's checkout link and pays before the session closes",
         "next": "Step 5 — the units sell", "next_n": 5, "who": "member", "status": "live"},
        {"n": 5, "party": "t5market.com — desk demand", "side": "sell", "role": "liquidation",
         "url": "https://t5market.com",
         "what": "The units sell back to the desk over 8 sessions; what is unsold at the horizon is written off",
         "next": "", "next_n": None, "who": "market", "status": "live"},
    ],
    "timeline": timeline.EXAMPLE,
}


def schema_rules() -> list[str]:
    return [
        f"summary: the business in one sentence ({SUMMARY_MIN}–{SUMMARY_MAX} characters) — where the deals come from, "
        "where they are sold, who pays",
        f"steps[]: {STEPS_MIN}–{STEPS_MAX} parties in the order the business works, `n` 1..N once each",
        f"each step: party ({PARTY_MAX} characters), side buy | sell | both | none, role "
        f"{' | '.join(ROLES)}, what happens there (`what`, {WHAT_MAX}), the next step in words (`next`, {NEXT_MAX}; "
        "empty for the last) and its number (`next_n`: an existing n, or null), who acts (robot | member | market | "
        f"app), status {' | '.join(STATUSES)}; optional: url, vault, evidence ({EVIDENCE_MAX})",
        "url: the party's SITE — http(s), no query string, no fragment, never a cart or checkout link, never a "
        "personal link (a path part that looks like a token or a private document's id is refused)",
        "a link in any text (summary, party, what, next, vault, evidence, why) follows the same rules: a site's "
        "address only — never a cart or checkout link, no query string, no fragment, no token-like path part",
        "vault: the NAME of the Vault entry used at that party (never its value)",
        "a trading business has at least one buy (or both) step and one sell (or both) step — a business that "
        "genuinely has none says why in `summary` (a warning, never an error)",
        "timeline (skills/scheme.md, “The timeline”): {cycle long | short, clock — what t = 0 is, phases[]} — "
        f"{timeline.PHASES_MIN}–{timeline.PHASES_MAX} phases, each {{kind {' | '.join(timeline.KINDS)}, label, start, "
        "duration (seconds, or \"90s\", \"15min\", \"36h\", \"2d\", \"8w\", \"3mo\"), and by kind: side (an "
        f"auction's: buy | sell), how ({' | '.join(timeline.HOWS)} — required on acquire and sell), venue "
        f"({' | '.join(timeline.VENUES)} — required on acquire and sell), probability (a one_off's, 0–1], share (what "
        "an over_time fill reaches by its end), recovery (a liquidate's or the cutoff's, 0–1), step (a step's n), "
        "note}",
        "every wait says its reason: `lead` — the process cannot be faster (delivery, transfer, a trade lock, the "
        "venue's cadence), at any length; `hold` — it waits ON PURPOSE for a later price or demand. The class follows "
        "the reason: a hold, a way out over_time or one_off, or a wait before the way out that nothing explains is "
        "time-delayed (predicting the future); a quoted immediate way out after lead times only is immediate "
        "arbitrage",
        "t = 0 is the opening leg: a long cycle's first acquire (the purchase), a short cycle's first sell (the sale); "
        "the other leg comes after it; only an auction starts before t = 0; one cutoff at most, a liquidate at or "
        "after it; cutoff is a moment (duration 0), auction, lead, hold, liability, liquidate and settle are periods",
        f"the whole document at most {DOC_MAX // 1024} KB; never a secret (every text is scanned)",
    ]



_URL = re.compile(r"https?://[^\s\"'<>\\)\]]+", re.I)


def _norm(u: str) -> tuple[str, str, str] | None:
    try:
        p = urllib.parse.urlsplit(str(u).strip())
    except ValueError:
        return None
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return None
    return p.scheme.lower(), p.hostname.lower(), p.path.rstrip("/")


def _strip_end(u: str) -> tuple[str, str]:
    """A link found in a text, without the sentence's punctuation after it: (link, punctuation)."""
    end = len(u)
    while end and u[end - 1] in ".,;:!?…":
        end -= 1
    return u[:end], u[end:]


def _mask_cart_links(text: Any, bid: str | None = None) -> str:
    s = str(text or "")
    if "://" not in s:
        return s
    from . import sizing
    return sizing.mask_cart_links(s, bid)


_SLUG_SEP = re.compile(r"[-_]+")
_WORD = re.compile(r"[a-z]+|[A-Z][a-z]+|[A-Z]{1,6}|[a-z]+(?:[A-Z][a-z]+)+|(?:[A-Z][a-z]+){2,3}")
_MODEL = re.compile(r"[A-Za-z]{1,8}\d{1,4}|\d{1,4}[A-Za-z]{1,4}|[A-Za-z]\d[A-Za-z]")
_VOWEL = re.compile(r"[aeiouyAEIOUY]")
_HEX_ID = re.compile(r"[0-9A-Fa-f-]+")


def _word(part: str) -> bool:
    return bool(_WORD.fullmatch(part)) and (len(part) <= 4 or bool(_VOWEL.search(part)))


def _slug(seg: str) -> bool:
    if _HEX_ID.fullmatch(seg):
        return False
    parts = [x for x in _SLUG_SEP.split(seg) if x]
    return sum(1 for x in parts if len(x) >= 2 and _word(x)) >= 2 and \
        all(x.isdigit() or _word(x) or _MODEL.fullmatch(x) for x in parts)


def _tokenish(seg: str) -> bool:
    return bool(TOKEN_SEGMENT.fullmatch(seg)) and bool(re.search(r"[A-Za-z]", seg)) and \
        bool(re.search(r"\d", seg)) and not _slug(seg)


def url_errors(u: Any, path: str) -> list[str]:
    """Why `u` cannot be a step's website — [] when it can."""
    s = str(u or "").strip()
    if not re.match(r"^https?://[^\s\"<>\\]+$", s, re.I) or len(s) > URL_MAX:
        return [WORDS["http"].format(path=path) + (f" — at most {URL_MAX} characters" if len(s) > URL_MAX else "")]
    try:
        p = urllib.parse.urlsplit(s)
    except ValueError:
        return [WORDS["http"].format(path=path)]
    if not p.hostname:
        return [WORDS["http"].format(path=path)]
    errs = []
    if p.username or p.password:
        errs.append(WORDS["login"].format(path=path))
    if "?" in s.split("#", 1)[0]:
        errs.append(WORDS["query"].format(path=path))
    if "#" in s:
        errs.append(WORDS["fragment"].format(path=path))
    if _mask_cart_links(s) != s:
        errs.append(WORDS["cart"].format(path=path))
    else:
        seg = next((x for x in p.path.split("/") if _tokenish(x)), "")
        if seg:
            errs.append(WORDS["token"].format(path=path, size=len(seg)))
    return errs


def text_link_errors(t: Any, path: str) -> list[str]:
    s = str(t or "")
    if "://" not in s:
        return []
    if _mask_cart_links(s) != s:
        return [WORDS["cart"].format(path=path)]
    for m in _URL.finditer(s):
        try:
            p = urllib.parse.urlsplit(_strip_end(m.group(0))[0])
        except ValueError:
            continue
        if p.query or p.fragment:
            return [WORDS["text_tail"].format(path=path)]
        seg = next((x for x in p.path.split("/") if _tokenish(x)), "")
        if seg:
            return [WORDS["text_token"].format(path=path, size=len(seg))]
    return []


def host(u: Any) -> str:
    n = _norm(u) if u else None
    if not n:
        return ""
    h = n[1]
    return h[4:] if h.startswith("www.") else h


def _same_site(a: str, b: str) -> bool:
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))



def _text(v: Any) -> str:
    return " ".join(v.split()) if isinstance(v, str) else ""


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _bounded(errs: list[str], path: str, v: Any, most: int, *, least: int = 1, required: bool = True,
             what: str = "") -> None:
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs.append(f"{path} is required" + (f": {what}" if what else "") + f" (at most {most} characters)")
        return
    if not isinstance(v, str):
        errs.append(f"{path}: text")
        return
    t = _text(v)
    if len(t) < least:
        errs.append(f"{path}: at least {least} characters" + (f" — {what}" if what else ""))
    elif len(t) > most:
        errs.append(f"{path}: at most {most} characters ({len(t):,})")


def validate(doc: Any) -> list[str]:
    """Every error of a scheme document at once (paths like `steps[2].url`)."""
    from . import secretscan
    if not isinstance(doc, dict):
        return [WORDS["doc"]]
    errs: list[str] = []
    allowed = {"summary", "steps", "timeline"}
    for k in sorted(set(doc) - allowed):
        errs.append(f"{k}: unknown field (allowed: {', '.join(sorted(allowed))})")
    try:
        size = len(json.dumps(doc, ensure_ascii=False).encode())
    except (TypeError, ValueError):
        size = 0
        errs.append("the scheme holds a value that is not JSON")
    if size > DOC_MAX:
        errs.append(f"the scheme is {size:,} bytes — at most {DOC_MAX:,}: the details belong in research/ files the "
                    "evidence names")
    _bounded(errs, "summary", doc.get("summary"), SUMMARY_MAX, least=SUMMARY_MIN,
             what="the business in one sentence — where the deals come from, where they are sold, who pays")
    steps = doc.get("steps")
    if not isinstance(steps, list):
        errs.append(f"steps is required: a list of {STEPS_MIN}–{STEPS_MAX} parties in order")
        steps = []
    elif not STEPS_MIN <= len(steps) <= STEPS_MAX:
        errs.append(f"steps: {len(steps)} — {STEPS_MIN} to {STEPS_MAX} parties")
    seen: dict[int, int] = {}
    ns_ok = True
    for i, st in enumerate(steps):
        p = f"steps[{i}]"
        if not isinstance(st, dict):
            errs.append(f"{p}: an object {{n, party, side, role, url, what, next, next_n, who, status}}")
            ns_ok = False
            continue
        for k in sorted(set(st) - set(STEP_FIELDS)):
            errs.append(f"{p}.{k}: unknown field (allowed: {', '.join(STEP_FIELDS)})")
        n = _int(st.get("n"))
        if n is None or n < 1:
            errs.append(f"{p}.n: a whole number from 1 (the step's place in the chain)")
            ns_ok = False
        elif n in seen:
            errs.append(f"{p}.n: step {n} is also steps[{seen[n]}] — each number once")
            ns_ok = False
        else:
            seen[n] = i
        _bounded(errs, f"{p}.party", st.get("party"), PARTY_MAX, what="who this party is")
        if st.get("side") not in SIDES:
            errs.append(f"{p}.side: {' | '.join(SIDES)}")
        if st.get("role") not in ROLES:
            errs.append(f"{p}.role: {' | '.join(ROLES)}")
        u = st.get("url")
        if u is not None and not (isinstance(u, str) and not u.strip()):
            errs += url_errors(u, f"{p}.url") if isinstance(u, str) else [WORDS["http"].format(path=f"{p}.url")]
        _bounded(errs, f"{p}.what", st.get("what"), WHAT_MAX, least=5, what="what happens at this step")
        _bounded(errs, f"{p}.next", st.get("next"), NEXT_MAX, required=False)
        nn = st.get("next_n")
        if nn is not None and _int(nn) is None:
            errs.append(f"{p}.next_n: the next step's number, or null")
        if st.get("who") not in WHO:
            errs.append(f"{p}.who: {' | '.join(WHO)} — who acts at this step")
        if st.get("status") not in STATUSES:
            errs.append(f"{p}.status: {' | '.join(STATUSES)}")
        _bounded(errs, f"{p}.vault", st.get("vault"), VAULT_MAX, required=False)
        _bounded(errs, f"{p}.evidence", st.get("evidence"), EVIDENCE_MAX, required=False)
    if steps and ns_ok and set(seen) != set(range(1, len(steps) + 1)):
        want = sorted(set(range(1, len(steps) + 1)) - set(seen))
        errs.append(f"steps: n runs 1..{len(steps)} once each" + (f" — missing {', '.join(map(str, want))}"
                                                                    if want else ""))
    if doc.get("timeline") is not None:
        errs += timeline.validate(doc["timeline"], set(seen) if ns_ok and steps else None)
    for i, st in enumerate(steps):
        if isinstance(st, dict) and _int(st.get("next_n")) is not None:
            nn = st["next_n"]
            if nn not in seen:
                errs.append(f"steps[{i}].next_n: {nn} is not a step of this scheme")
            elif nn == st.get("n"):
                errs.append(f"steps[{i}].next_n: a step cannot lead to itself")
    values = None
    texts: list[tuple[str, Any]] = [("summary", doc.get("summary"))]
    for i, st in enumerate(steps):
        if isinstance(st, dict):
            texts += [(f"steps[{i}].{k}", st.get(k)) for k in ("party", "url", "what", "next", "vault", "evidence")]
    texts += timeline.texts(doc.get("timeline"))
    for path, t in texts:
        if isinstance(t, str) and t.strip():
            if not path.endswith(".url"):
                errs += text_link_errors(t, path)
            try:
                values = secretscan.own_values() if values is None else values
                why = secretscan.refusal(t, path, values=values)
            except Exception:
                why = None
            if why:
                errs.append(why)
    return errs


def _clean(doc: dict) -> dict:
    """The stored form of a validated document: texts on one line, the steps in order."""
    steps = []
    for st in sorted(doc["steps"], key=lambda s: s["n"]):
        out = {"n": st["n"], "party": _text(st["party"]), "side": st["side"], "role": st["role"],
               "url": str(st.get("url") or "").strip(), "what": _text(st["what"]), "next": _text(st.get("next")),
               "next_n": st.get("next_n"), "who": st["who"], "status": st["status"]}
        for k in ("vault", "evidence"):
            if _text(st.get(k)):
                out[k] = _text(st[k])
        steps.append(out)
    out = {"summary": _text(doc["summary"]), "steps": steps}
    if isinstance(doc.get("timeline"), dict):
        out["timeline"] = timeline.clean(doc["timeline"])
    return out


def doc_warnings(b: dict, doc: dict) -> list[str]:
    """What the robot should look at in a valid document (never refused for it)."""
    out: list[str] = []
    steps = doc.get("steps") or []
    if not any(s.get("side") in ("buy", "both") for s in steps):
        out.append(WORDS["no_buy"])
    if not any(s.get("side") in ("sell", "both") for s in steps):
        out.append(WORDS["no_sell"])
    for i, s in enumerate(steps):
        if s.get("side") in ("buy", "sell", "both") and not s.get("url"):
            out.append(WORDS["no_url"].format(path=f"steps[{i}] ({s.get('party')})", side=s["side"]))
    names = _vault_names(b)
    for i, s in enumerate(steps):
        if s.get("vault") and s["vault"] not in names:
            out.append(WORDS["no_vault"].format(path=f"steps[{i}].vault", name=s["vault"]))
    return out + timeline.warnings(doc.get("timeline"), steps)



def _market(b: dict) -> dict:
    from . import shadow
    try:
        return shadow._market_entry(b) or {}
    except Exception:
        return {}


def _sources(bid: str) -> list[dict]:
    r = db.q1("SELECT reported FROM data_status WHERE business_id=?", (bid,)) or {}
    rep = db.jload(r.get("reported"), {}) or {}
    return [s for s in rep.get("sources") or [] if isinstance(s, dict)]


def _vault(b: dict) -> list[dict]:
    from . import vault
    try:
        return vault.list_entries(business_id=b["id"])
    except Exception:
        return []


def _vault_names(b: dict) -> set[str]:
    from . import vault
    try:
        return set(vault.usable_names(b["id"]))
    except Exception:
        return set()


def coverage(b: dict, doc: dict | None) -> list[str]:
    if not doc:
        return []
    hosts = [host(s.get("url")) for s in doc.get("steps") or []]
    out, said = [], set()
    for s in _sources(b["id"]):
        h = host(s.get("url"))
        if h and h not in said and not any(_same_site(h, x) for x in hosts):
            said.add(h)
            name = _mask_cart_links(_text(str(s.get("name") or h)))[:80]
            out.append(WORDS["source_missing"].format(name=name, host=h))
    ex = (_market(b).get("execution") or {})
    h = host(ex.get("url")) if isinstance(ex, dict) else ""
    if h and h not in said and not any(_same_site(h, x) for x in hosts):
        out.append(WORDS["site_missing"].format(host=h))
    tw = timeline.timing_warning(b, doc.get("timeline"))
    if tw:
        out.append(tw)
    out += timeline.instrument_warnings(b, doc.get("timeline"))
    return out


_SOURCE_HOW = {"api": "through its API", "scrape": "from its web pages", "file": "from files", "manual": "by hand",
               "datagw": "from HyperC's data archive", "simulated": "simulated", "browser": "in the robot's browser",
               "partner": "from a partner"}
_SOURCE_STATUS = {"ok": "live", "planned": "planned", "pending": "planned", "needs_credentials": "needs_login",
                  "failed": "blocked", "disabled": "blocked"}


def _site_url(u: Any) -> str:
    n = _norm(u) if u else None
    if not n:
        return ""
    s = f"{n[0]}://{urllib.parse.urlsplit(str(u).strip()).netloc}{n[2]}"
    return "" if url_errors(s, "url") else s


def _builds_carts(b: dict, ex: dict) -> bool:
    """Whether a robot builds this market's cart and the member pays at its checkout (sizing.builds_carts)."""
    from . import sizing
    try:
        return sizing.builds_carts(b, execution=ex)
    except Exception:
        return str(ex.get("kind") or "").strip().lower() in sizing.BUILD_KINDS


def draft(b: dict) -> dict | None:
    m = _market(b)
    steps: list[dict] = []
    for s in _sources(b["id"])[:8]:
        name = _text(str(s.get("name") or ""))[:PARTY_MAX]
        if not name:
            continue
        how = _SOURCE_HOW.get(str(s.get("kind") or ""), "")
        steps.append({"party": name, "side": "none", "role": "data", "url": _site_url(s.get("url")),
                      "what": "The robot reads it for the P34 tables" + (f" — {how}" if how else ""), "who": "robot",
                      "status": _SOURCE_STATUS.get(str(s.get("status") or ""), "unknown")})
    has_fit = bool(db.q1("SELECT 1 FROM fits WHERE business_id=? LIMIT 1", (b["id"],)))
    steps.append({"party": "HyperC P34", "side": "none", "role": "decision", "url": "https://hyperc.com",
                  "what": "Picks the deals and the quantities from each menu", "who": "app",
                  "status": "live" if has_fit else "planned"})
    ex = m.get("execution") if isinstance(m.get("execution"), dict) else {}
    links = [x for x in m.get("links") or [] if isinstance(x, dict)]
    site = _site_url(ex.get("url")) or next((u for x in links if (u := _site_url(x.get("url")))), "")
    market_name = str(m.get("name") or "").split(" — ")[0].strip()
    if ex or site:
        how = _text(str(ex.get("how") or ""))
        party = (market_name or host(site) or "The market")[:PARTY_MAX]
        kind = str(ex.get("kind") or "").strip().lower()
        builds = _builds_carts(b, ex)
        steps.append({"party": party, "side": "buy", "role": "deals", "url": site,
                      "what": (how[:WHAT_MAX - 1] + "…" if len(how) > WHAT_MAX else how)
                      or "Where the business buys its deals", "who": "member" if kind == "manual" else "robot",
                      "status": "unknown"})
        if builds:
            from . import autopay
            try:
                robot_pays = autopay.on(b)
            except Exception:
                robot_pays = False
            steps.append({"party": f"{party} — checkout"[:PARTY_MAX], "side": "buy", "role": "payment", "url": site,
                          "what": WORDS_UI["draft_pay_robot" if robot_pays else "draft_pay"],
                          "who": "app" if robot_pays else "member", "status": "unknown"})
    if len(steps) < 2 or not any(s["role"] != "decision" for s in steps):
        return None
    sites = {}
    for v in sorted((v for v in _vault(b) if v.get("kind") != "code"),
                    key=lambda v: (v.get("kind") != "login", str(v.get("name") or ""))):
        h = host(v.get("url"))
        if h:
            sites.setdefault(h, v["name"])
    for i, s in enumerate(steps, 1):
        s["n"] = i
        s["next_n"] = i + 1 if i < len(steps) else None
        s["next"] = f"Step {i + 1} — {steps[i]['party']}"[:NEXT_MAX] if i < len(steps) else ""
        h = host(s.get("url"))
        name = next((n for x, n in sites.items() if _same_site(h, x)), None) if h else None
        if name:
            s["vault"] = name
    from . import businesses
    try:
        summ = businesses.summary(b, SUMMARY_MAX)
    except Exception:
        summ = ""
    return {"summary": _mask_cart_links(summ), "steps": steps}



def _version(r: dict | None) -> dict | None:
    if not r:
        return None
    return {"id": r["id"], "doc": db.jload(r.get("doc"), {}) or {}, "at": float(r["created_at"]),
            "source": r.get("source") or "robot", "run_id": r.get("run_id"), "why": r.get("why") or ""}


def latest(bid: str) -> dict | None:
    """The newest recorded scheme {doc {summary, steps}, at, source (robot | copied), run_id, why, id} — or None."""
    return _version(db.q1("SELECT * FROM scheme_versions WHERE business_id=? ORDER BY id DESC LIMIT 1", (bid,)))


def buy_steps(bid: str) -> list[dict]:
    """The newest scheme's buy (and both) steps in order — each {n, party, side, role, url, what, next, next_n, who, status, vault?, evidence?}; [] when none is recorded."""
    v = latest(bid)
    steps = (v or {}).get("doc", {}).get("steps") or []
    return [dict(s) for s in sorted(steps, key=lambda s: s.get("n") or 0) if s.get("side") in ("buy", "both")]


def versions(bid: str, limit: int = VERSIONS_KEPT) -> list[dict]:
    return [_version(r) for r in db.q("SELECT * FROM scheme_versions WHERE business_id=? ORDER BY id DESC LIMIT ?",
                                      (bid, limit))]


def store(b: dict, doc: dict, *, source: str = "robot", run_id: str | None = None, why: str = "",
          now: float | None = None) -> int:
    """Insert a version (the newest VERSIONS_KEPT per business are kept)."""
    bid = b["id"]
    vid = db.x("INSERT INTO scheme_versions (business_id, doc, source, run_id, why, created_at) VALUES (?,?,?,?,?,?)",
               (bid, db.jdump(doc), source, run_id, why or "", now or time.time()))
    old = db.q("SELECT id FROM scheme_versions WHERE business_id=? ORDER BY id DESC LIMIT -1 OFFSET ?",
               (bid, VERSIONS_KEPT))
    if old:
        db.x(f"DELETE FROM scheme_versions WHERE id IN ({','.join('?' * len(old))})", [r["id"] for r in old])
    return vid


def record(b: dict, doc: Any, *, why: Any = "", run_id: str | None = None, now: float | None = None) -> dict:
    from . import secretscan
    errs = validate(doc)
    w = _text(why) if isinstance(why, str) else ""
    if why not in (None, "") and not isinstance(why, str):
        errs.append("why: text")
    elif len(w) > WHY_MAX:
        errs.append(f"why: at most {WHY_MAX} characters ({len(w):,})")
    elif w:
        errs += text_link_errors(w, "why")
        try:
            bad = secretscan.refusal(w, "why", values=secretscan.own_values())
        except Exception:
            bad = None
        if bad:
            errs.append(bad)
    if errs:
        raise Invalid(errs)
    clean = _clean(doc)
    prev = latest(b["id"])
    vid = store(b, clean, source="robot", run_id=run_id, why=w, now=now)
    try:
        write_file(db.business(b["id"]) or b)
    except Exception as e:
        events.emit("error", f"{FILE} could not be written: {e}", business_id=b["id"])
    events.state(b["id"], "market")
    cur = db.business(b["id"]) or b
    warns = doc_warnings(cur, clean) + coverage(cur, clean)
    sides = {k: sum(1 for s in clean["steps"] if s["side"] in (k, "both")) for k in ("buy", "sell")}
    changed = not prev or prev["doc"] != clean
    nxt = ("The member sees it at the top of the Market tab; the app wrote " + FILE + ". Record it again whenever a "
           "party, a site or a step changes (`hcb scheme report --file " + REPORT_FILE + "`)"
           + (" — and look at the warnings: record it again when one shows a mistake." if warns else "."))
    tl = clean.get("timeline")
    head = (f"Scheme recorded: {len(clean['steps'])} steps ({sides['buy']} buy, {sides['sell']} sell)"
            + (f"; timeline {timeline.summary_line(tl)}" if tl else "; no timeline yet — add it (skills/scheme.md)")
            + ("" if changed else " — unchanged since the last version (recorded as reviewed now)"))
    return {"ok": True, "stored": True, "id": vid, "steps": len(clean["steps"]), "changed": changed,
            "warnings": warns, "next": nxt, "note": f"{head}. {nxt}", "file": FILE,
            "timeline": timeline.facts(tl)["klass"] if tl else None}


COPIED_WHY = "copied from “{name}”"
COPIED_STALE = " — out of date there: "
COPIED_HERE = " — out of date for this copy: "


def copy_from(src: dict, dst: dict) -> None:
    try:
        v = latest(src["id"])
        if v:
            why = COPIED_WHY.format(name=src.get("name") or src["id"])
            try:
                st = stale_reason(db.business(src["id"]) or src, v)
                kind = (st or {}).get("kind")
                if kind in ("instrument", "change"):
                    text = _copied_instrument_stale(src, dst, v) or _copied_route_stale(src, dst, v)
                    if not text and kind == "change":
                        text = WORDS_UI["stale_change_copied"]
                elif kind:
                    text = (st or {}).get("text")
                else:
                    text = _copied_route_stale(src, dst, v)
                text = text or _copied_terms_stale(src, dst, v)
            except Exception:
                text, kind = None, None
            if text:
                why += (COPIED_STALE if kind else COPIED_HERE) + text
            store(dst, v["doc"], source="copied", why=why, now=v["at"])
        folder = pathlib.Path(dst.get("folder") or "")
        if v or (dst.get("folder") and ((folder / FILE).exists() or (folder / FILE).is_symlink())):
            write_file(db.business(dst["id"]) or dst)
    except Exception as e:
        events.emit("error", f"the scheme could not be copied: {e}", business_id=dst["id"])



def _reworked_at(b: dict) -> float:
    """When the business last went back to Discover (Rework) — 0 when it never did (Define → Discover is not one)."""
    meta = b.get("meta") or {}
    at = [float(s.get("at") or 0) for s in meta.get("stage_history") or []
          if isinstance(s, dict) and s.get("to") == "discover" and s.get("from") not in (None, "", "define")]
    return max([*at, float(meta.get("reworked_at") or 0)])


def _change_back(b: dict, at: float) -> str | None:
    from .business_change import WHY_PREFIX
    for s in reversed((b.get("meta") or {}).get("stage_history") or []):
        if isinstance(s, dict) and s.get("to") == "discover" and abs(float(s.get("at") or 0) - at) < 1e-6:
            why = str(s.get("why") or "")
            return why.split(":", 1)[0] if why.startswith(WHY_PREFIX) else None
    return None


def _execution_mtime(b: dict) -> float:
    if not b.get("folder"):
        return 0.0
    p = pathlib.Path(b["folder"]) / "research" / "execution.md"
    try:
        return p.stat().st_mtime if p.is_file() and not p.is_symlink() else 0.0
    except OSError:
        return 0.0


def _operating(b: dict) -> bool:
    from . import menus
    try:
        return menus.operating(b)
    except Exception:
        return False


def _instrument_changed(b: dict, at: float) -> dict | None:
    moved = _route_moved(b, at)
    if not moved:
        return None
    cur, hit, src, how = moved["cur"], moved["hit"], moved["src"], moved["how"]
    try:
        from . import business_change
        name = _route_name(cur["route"], cur)
        seq = (business_change.get(src["change_id"]) or {}).get("seq") if how == "commit" else None
    except Exception:
        name, seq = cur.get("shortname") or cur.get("route") or "", None
    u = WORDS_UI
    change = u["stale_instrument_change"].format(seq=seq) if seq else ""
    who = src.get("chosen_by")
    line_how = u["stale_instrument_how"][how].format(who=u["stale_instrument_who"].get(who, who), change=change)
    text_how = u["stale_instrument_how_robot"][how].format(who=u["stale_instrument_who_robot"].get(who, who),
                                                           change=change)
    return {"kind": "instrument", "ref": cur["route"], "at": float(hit["created_at"]),
            "text": u["stale_instrument_text"].format(name=name, how=text_how),
            "chip": u["stale_instrument_chip"], "line": u["stale_instrument_line"].format(name=name, how=line_how)}


def _route_name(route: str | None, row: dict | None = None) -> str:
    """A route's name for people (instrument.title_of: its family's title and its shortname) — else the row's shortname, else the route itself."""
    try:
        from . import instrument
        name = instrument.title_of(instrument.resolve(route)) if route else ""
    except Exception:
        name = ""
    return name or (row or {}).get("shortname") or route or ""


def _route_moved(b: dict, at: float) -> dict | None:
    try:
        from . import business_change
        live = "(v.change_id IS NULL OR c.id IS NULL OR c.status!='cancelled')"
        rows = db.q("SELECT v.* FROM instrument_versions v LEFT JOIN business_changes c ON c.id=v.change_id "
                    f"WHERE v.business_id=? AND v.created_at>? AND {live} ORDER BY v.id", (b["id"], float(at)))
        if not rows:
            return None
        built = db.q1("SELECT v.route FROM instrument_versions v LEFT JOIN business_changes c ON c.id=v.change_id "
                      f"WHERE v.business_id=? AND v.created_at<=? AND {live} ORDER BY v.id DESC LIMIT 1",
                      (b["id"], float(at)))
    except Exception:
        return None
    route = (built or {}).get("route") or None
    kinds: dict[Any, str | None] = {}

    def kind_of(r: dict) -> str | None:
        """commit | fix | None (a robot's record, a definition, a copy, a fix inside its own change)."""
        if r["id"] not in kinds:
            kinds[r["id"]] = ("commit" if r.get("chosen_by") in ("member", "agent") and r.get("change_id") else
                              "fix" if _fixed(b["id"], r) and not _fixed_inside_change(b["id"], r, at) else None)
        return kinds[r["id"]]
    hit, how = None, None
    for r in rows:
        kind = kind_of(r)
        if kind and r.get("route") != route:
            hit, how = r, kind
            break
        if not kind and route is None:
            route = r.get("route")
    cur = rows[-1]
    if not hit or cur.get("route") == route:
        return None
    src, src_how = hit, how
    for r in reversed(rows):
        if r.get("route") != cur.get("route") or r["id"] < hit["id"]:
            break
        if kind_of(r):
            src, src_how = r, kind_of(r)
    return {"built": route, "hit": hit, "cur": cur, "src": src, "how": src_how}


def _copied_instrument_stale(src: dict, dst: dict, v: dict) -> str | None:
    moved = _route_moved(db.business(src["id"]) or src, float(v["at"]))
    if not moved:
        return None
    from . import instrument
    cur = instrument.current(dst["id"]) or instrument.current(src["id"])
    mine = (cur or {}).get("route")
    if not mine or not instrument.resolve(mine) or mine == moved["built"]:
        return None
    name = _route_name(mine, cur)
    if not moved["built"]:
        return WORDS_UI["stale_instrument_copied_first"].format(name=name)
    return WORDS_UI["stale_instrument_copied"].format(name=name, built=_route_name(moved["built"]))


def _in_force_at(bid: str, at: float) -> dict | None:
    try:
        from . import instrument
        return instrument._row(db.q1(
            "SELECT v.* FROM instrument_versions v LEFT JOIN business_changes c ON c.id=v.change_id WHERE "
            "v.business_id=? AND v.created_at<=? AND (v.change_id IS NULL OR c.id IS NULL OR (c.status!='cancelled' "
            "AND c.started_at IS NOT NULL AND c.started_at<=?)) ORDER BY v.id DESC LIMIT 1",
            (bid, float(at), float(at))))
    except Exception:
        return None


def _copied_route_stale(src: dict, dst: dict, v: dict) -> str | None:
    try:
        from . import instrument
        cur = instrument.current(dst["id"]) or instrument.current(src["id"])
        then = _in_force_at(src["id"], float(v["at"]))
        mine = (cur or {}).get("route")
        if not then or not mine or mine == then.get("route") or not instrument.resolve(mine):
            return None
        return WORDS_UI["stale_instrument_copied"].format(name=_route_name(mine, cur), built=_route_name(then["route"]))
    except Exception:
        return None


def _copied_terms_stale(src: dict, dst: dict, v: dict) -> str | None:
    if not isinstance((v.get("doc") or {}).get("timeline"), dict):
        return None
    from . import business_change, instrument
    cur = instrument.current(dst["id"]) or instrument.current(src["id"])
    srccur = instrument.current(src["id"])
    ch = business_change.get(srccur["change_id"]) if srccur and srccur.get("change_id") else None
    if not ch or ch.get("kind") != "instrument" or ch.get("status") not in business_change.ACTIVE:
        return None
    if ch["status"] != "waiting" and float(v["at"]) >= float(ch.get("started_at") or 0):
        return None
    built = _in_force_at(src["id"], float(v["at"]))
    if not cur or not built or built.get("route") != cur.get("route"):
        return None
    keys = instrument.time_terms_changed(built.get("params"), cur.get("params"))
    if not keys:
        return None
    what = "; ".join(f"{k} {instrument.js_num(built['params'][k]) if k in built['params'] else 'unbound'} → "
                     f"{instrument.js_num(cur['params'][k]) if k in cur['params'] else 'unbound'}" for k in keys)
    return WORDS_UI["stale_terms_copied"].format(what=what)


def _fixed(bid: str, r: dict) -> bool:
    if r.get("source") != "robot" or r.get("violation"):
        return False
    try:
        from . import instrument
        prev = db.q1("SELECT * FROM instrument_versions WHERE business_id=? AND id<? ORDER BY id DESC LIMIT 1",
                     (bid, r["id"]))
        if not prev or not prev.get("violation") or prev.get("accepted_by"):
            return False
        keep = instrument.KEEP_OPTION.split(" (")[0]
        ans = db.q1("SELECT answer FROM tasks WHERE business_id=? AND ref=? AND status='answered' ORDER BY id DESC "
                    "LIMIT 1", (bid, f"instrument:{prev['id']}"))
        if ans and not str(ans.get("answer") or "").strip().startswith(keep):
            return True
        return bool(db.q1("SELECT 1 FROM business_changes WHERE business_id=? AND kind='instrument' AND created_at>=? "
                          "AND created_at<=? LIMIT 1", (bid, float(prev["created_at"]), float(r["created_at"]))))
    except Exception:
        return False


def _fixed_inside_change(bid: str, r: dict, at: float) -> bool:
    try:
        created = float(r["created_at"])
        return bool(db.q1("SELECT 1 FROM business_changes WHERE business_id=? AND kind='instrument' AND "
                          "started_at IS NOT NULL AND started_at<=? AND started_at<=? AND "
                          "(ended_at IS NULL OR ended_at>=?) LIMIT 1", (bid, created, float(at), created)))
    except Exception:
        return False


def stale_reason(b: dict, row: dict | None, now: float | None = None) -> dict | None:
    if not row:
        return None
    now = now or time.time()
    at = float(row["at"])
    rw = _reworked_at(b)
    change = _change_back(b, rw) if rw > at else None
    if change:
        return {"kind": "change", "text": f"the business went back to Discover after it ({change})", "at": rw,
                "chip": "Out of date — the business changed",
                "line": f"The business went back to Discover after this was written ({change}): the robot records it "
                        "again with the change's parties."}
    if rw > at:
        return {"kind": "rework", "text": "the business went back to Discover after it (Rework)", "at": rw,
                "chip": "Out of date — reworked",
                "line": "The business went back to Discover after this was written (Rework): the robot records it "
                        "again."}
    inst = _instrument_changed(b, at)
    if inst:
        return inst
    ex = _execution_mtime(b)
    if ex > at + EXECUTION_SLACK_S:
        return {"kind": "execution", "text": "the robot's execution research (research/execution.md) changed after it",
                "at": ex, "chip": "Out of date — the execution research changed",
                "line": "The robot's research on how trades are placed changed after this was written: the robot "
                        "checks the buy, sell and payment steps again."}
    why = str(row.get("why") or "") if row.get("source") == "copied" else ""
    if COPIED_STALE in why:
        name, there = _copied_name(row), why.split(COPIED_STALE, 1)[1].strip().rstrip(".")
        return {"kind": "copied_stale", "at": at,
                "text": f"it was copied from “{name}”, where it was already out of date: {there}",
                "chip": "Out of date — copied out of date",
                "line": f"It was copied from “{name}”, where it was already out of date: {there}. The robot records "
                        "it again."}
    if COPIED_HERE in why:
        name, there = _copied_name(row), why.split(COPIED_HERE, 1)[1].strip().rstrip(".")
        return {"kind": "copied_stale", "at": at,
                "text": f"it was copied from “{name}”, and {there}",
                "chip": "Out of date — copied for another instrument",
                "line": f"It was copied from “{name}”, and {there}. The robot records it again."}
    if not isinstance((row.get("doc") or {}).get("timeline"), dict):
        return {"kind": "timeline", "text": "it has no timeline yet (when it buys, sells and writes off)",
                "at": max(at, _timeline_since(now)), "chip": "No timeline yet",
                "line": "Written before the timeline: the robot adds when the business buys, the lead times, how and "
                        "when it sells, the write-off and the liquidation."}
    unsaid = _reason_unsaid(row, now)
    if unsaid:
        return {"kind": "timeline_reason", "at": unsaid[1],
                "text": f"its timeline does not say why it waits {unsaid[0]} before the way out (a lead time the "
                        "process cannot shorten, or a hold on purpose)",
                "chip": "Timeline: why does it wait?",
                "line": f"Written before a wait had to say its reason: the robot marks the {unsaid[0]} before the way "
                        "out as the process's lead time or as a hold on purpose — only a hold is predicting the "
                        "future."}
    if _operating(b) and now - at > AGE_DAYS * 86400:
        days = int((now - at) // 86400)
        return {"kind": "age", "text": f"not reviewed for {days} days", "at": at + AGE_DAYS * 86400,
                "chip": f"Not reviewed for {days} days",
                "line": f"Nobody reviewed it for {days} days: {WORDS_UI['asked_check']}"}
    return None


def _reason_unsaid(row: dict, now: float) -> tuple[str, float] | None:
    tl = (row.get("doc") or {}).get("timeline")
    try:
        since = float(db.get_setting(timeline.REASON_SINCE_SETTING, None))
    except (TypeError, ValueError):
        return None
    if not isinstance(tl, dict) or float(row["at"]) >= since:
        return None
    try:
        f = timeline.facts(tl)
    except Exception:
        return None
    if f["klass"] != "immediate" or f["reason"] != "lead":
        return None
    return timeline.human(f["wait"]), max(float(row["at"]), since)


def _timeline_since(now: float) -> float:
    """When this version (the timeline's) first started here — TIMELINE_SINCE_SQL, at the database's start; only read (not recorded yet counts as `now`)."""
    try:
        return float(db.get_setting(timeline.SINCE_SETTING, None))
    except (TypeError, ValueError):
        return now


def state(b: dict, now: float | None = None) -> dict:
    row = latest(b["id"])
    if not row:
        return {"state": "none", "row": None, "stale": None}
    st = stale_reason(b, row, now)
    return {"state": "stale" if st else "current", "row": row, "stale": st}


def gate(b: dict) -> tuple[bool, str]:
    row = latest(b["id"])
    if not row:
        return False, WORDS["gate"]
    if not isinstance((row.get("doc") or {}).get("timeline"), dict):
        return False, WORDS["gate_timeline"]
    return True, ""


def why_line(s: dict) -> str:
    return ("this business has no scheme yet" if s["state"] == "none"
            else f"the scheme is out of date — {s['stale']['text']}")


def refresh_line(b: dict, now: float | None = None) -> str:
    s = state(b, now)
    if s["state"] == "current":
        return ""
    if (s["stale"] or {}).get("kind") == "instrument" and _instrument_change_on(b):
        return ""
    return (f"Also: {why_line(s)} — record the scheme (`hcb scheme schema`, then `hcb scheme report --file "
            f"{REPORT_FILE}`; {SKILL}): every party in order, its side, its site, what happens there and the next "
            "step — and its timeline: when it buys, every wait and its reason (a lead time the process cannot "
            "shorten, or a hold on purpose), how and when it sells, the write-off cutoff and the liquidation.")


ASKED_META = "scheme_asked"
BACKFILL_TURN_S = 6 * 3600.0
BACKFILL_FIX = ("by its daily data-status run while that run comes, else once per version in an “Update the scheme” "
                "run of its own")


def version_key(s: dict) -> str:
    return str(s["row"]["id"]) if s.get("row") else "none"


def stale_since(b: dict, s: dict, now: float) -> float:
    """Since when the scheme (`state`'s, not current) has been missing — since the business left Discover, or since this version first started here — or out of date (its stale_reason's `at`)."""
    if s["state"] == "none":
        return max(_since_installed(now), _left_discover_at(b))
    return float(s["stale"]["at"])


def asked(b: dict, s: dict) -> bool:
    a = (b.get("meta") or {}).get(ASKED_META)
    if not isinstance(a, dict) or str(a.get("version")) != version_key(s):
        return False
    kind = (s.get("stale") or {}).get("kind") or "none"
    if a.get("kind") not in (None, "", kind):
        return False
    ref = (s.get("stale") or {}).get("ref")
    return not (ref and a.get("ref") and a["ref"] != ref)


def mark_asked(b: dict, by: str, *, run_id: str | None = None, s: dict | None = None,
               now: float | None = None) -> None:
    try:
        now = now or time.time()
        s = s or state(b, now)
        if s["state"] == "current":
            return
        db.merge_meta(b["id"], **{ASKED_META: {"version": version_key(s),
                                               "kind": (s["stale"] or {}).get("kind") or "none",
                                               "ref": (s["stale"] or {}).get("ref"),
                                               "at": now, "by": by, "run_id": run_id}})
    except Exception:
        pass


def backfill_turn_taken(now: float) -> bool:
    return bool(db.q1("SELECT 1 FROM runs WHERE role IN (?, 'instrument', 'costs') AND status IN ('queued','running') AND "
                      "created_at>? AND json_extract(CASE WHEN json_valid(meta) THEN meta ELSE '{}' END, '$.backfill') "
                      "IS NOT NULL LIMIT 1", (ACTION, now - BACKFILL_TURN_S)))


def backfill_line(s: dict) -> str:
    return (f"Why this run: {why_line(s)}. The app asks once for this version of the scheme (no daily data-status run "
            "came to ask): record it with its timeline as above.")


def backfill_due(b: dict, interval_s: float, now: float | None = None) -> dict | None:
    from . import prompts
    now = now or time.time()
    if b.get("status") == "archived" or not b.get("started") or _stage_i(b) < prompts.STAGES.index("collect"):
        return None
    s = state(b, now)
    if s["state"] == "current" or asked(b, s):
        return None
    if (s["stale"] or {}).get("kind") == "instrument" and _instrument_change_on(b):
        return None
    since = stale_since(b, s, now)
    if now - max(since, float(b.get("last_status_at") or 0)) < interval_s:
        return None
    if backfill_turn_taken(now):
        return None
    return {"version": version_key(s), "kind": (s["stale"] or {}).get("kind") or "none", "since": since,
            "state": s, "line": backfill_line(s)}


def _instrument_change_on(b: dict) -> bool:
    """An instrument business change waits or runs for this business (it records the scheme itself)."""
    try:
        from . import business_change
        c = business_change.active(b["id"])
        return bool(c and c.get("kind") == "instrument")
    except Exception:
        return False


def _ago(ts: float | None, now: float | None = None) -> str:
    from .datastream import _ago as ago
    return ago(ts, now) if ts else ""


def robot_line(b: dict, now: float | None = None) -> str:
    now = now or time.time()
    s = state(b, now)
    if s["state"] == "none":
        return f"not recorded yet — `hcb scheme schema`, then `hcb scheme report --file {REPORT_FILE}` ({SKILL})"
    row = s["row"]
    tl = row["doc"].get("timeline")
    clock = ""
    if isinstance(tl, dict):
        try:
            clock = f"; timeline {timeline.summary_line(tl)}"
        except Exception:
            clock = ""
    head = f"recorded {_ago(row['at'], now)} ({len(row['doc'].get('steps') or [])} steps{clock})"
    if s["state"] == "stale":
        return f"{head} · out of date — {s['stale']['text']}: record it again (`hcb scheme report --file {REPORT_FILE}`)"
    return head



def _cell(t: Any) -> str:
    return " ".join(str(t or "").split()).replace("|", "\\|")


def _full(t: str) -> str:
    """A text as a sentence: its own full stop, or one added."""
    return t if not t or t[-1] in ".!?…" else t + "."


def _utc(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if ts else "never"


def _md_link(u: str, label: str) -> str:
    href = "".join(urllib.parse.quote(c, safe="") if c in "()|<>[] " else c for c in u)
    return "[" + _cell(label.replace("[", "").replace("]", "")) + "](" + href + ")"


def file_text(b: dict) -> str:
    s = state(b)
    row = s["row"]
    out = [MARKER, f"# How this business makes money — {b.get('name') or b['id']}", ""]
    if not row:
        out += ["Not recorded yet: the robot records the scheme with `hcb scheme report --file "
                f"{REPORT_FILE}` ({SKILL}).", ""]
        return "\n".join(out)
    doc = row["doc"]

    def cell(t: Any) -> str:
        return _cell(_mask_cart_links(t))

    def site_of(st: dict) -> str:
        u = str(st.get("url") or "").strip()
        return "" if not u or _mask_cart_links(u) != u else u
    out += [cell(doc.get("summary")), "", "| Step | Party | Side | Website |", "|---|---|---|---|"]
    for st in doc.get("steps") or []:
        u = site_of(st)
        site = _md_link(u, host(u)) if u else "—"
        out.append(f"| {st.get('n')} | {cell(st.get('party'))} | {SIDE_WORDS.get(st.get('side'), '—')} | {site} |")
    out += ["", "## The steps", ""]
    for st in doc.get("steps") or []:
        how = ", ".join(x for x in (SIDE_FILE.get(st.get("side"), ""), ROLE_WORDS.get(st.get("role"), "").lower(),
                                    WHO_FILE.get(st.get("who"), "")) if x)
        u = site_of(st)
        out.append(f"{st.get('n')}. **{cell(st.get('party'))}** — {how}; {STATUS_WORDS.get(st.get('status'), '').lower()}. "
                   f"{_full(cell(st.get('what')))}"
                   + (f" Site: {_md_link(u, host(u) + (_norm(u) or ('', '', ''))[2])}." if u else "")
                   + (f" Login: the Vault entry “{cell(st['vault'])}”." if st.get("vault") else "")
                   + (f" Evidence: {cell(st['evidence'])}." if st.get("evidence") else "")
                   + (f" Next: {cell(st['next'])}." if st.get("next") else ""))
    inst = timeline.instrument_of(b, built=True)
    pend = timeline.pending_of(b)
    if inst:
        out += ["", WORDS["file_instrument"].format(name=inst["name"], route=inst["route"], ops=inst["ops_label"] or "—",
                                                    close=inst["close_label"])
                + (" " + WORDS["file_instrument_pending_fix" if pend["kind"] == "fix" else "file_instrument_pending"]
                   .format(**pend) if pend else "")]
    elif pend:
        out += ["", WORDS["file_instrument_pending_first"].format(**pend)]
    out += [""] + timeline.file_lines(doc.get("timeline") if isinstance(doc.get("timeline"), dict) else None,
                                      cell)[:-1]
    by = ("by the robot" + (f" (run `{row['run_id']}`)" if row.get("run_id") else "") if row["source"] == "robot"
          else cell(row.get("why")) or "copied")
    out += ["", f"Recorded {_utc(row['at'])} {by}." + (f" Why: {cell(row['why'])}." if row.get("why")
                                                       and row["source"] == "robot" else "")]
    if s["stale"]:
        out.append(f"**Out of date:** {s['stale']['text']} — the robot records it again.")
    warns = coverage(b, doc)
    if warns:
        out += ["", "Worth a look:", ""] + [f"- {w}" for w in warns]
    out += ["", f"The robot's own file: `{REPORT_FILE}` · the format: `hcb scheme schema` · the skill: `{SKILL}`.", ""]
    return "\n".join(out)


def write_file(b: dict) -> None:
    folder = pathlib.Path(b.get("folder") or "")
    if not b.get("folder") or not folder.is_dir():
        return
    p = folder / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        p.unlink()
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    tmp.write_text(file_text(b))
    os.replace(tmp, p)



def _scheme_run(bid: str) -> dict | None:
    r = db.q1("SELECT id, status FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running') "
              "ORDER BY created_at DESC LIMIT 1", (bid, ACTION))
    return r


def _row_view(st: dict, vault_names: set[str]) -> dict:
    """One step as the card draws it — every text through the cart-link mask (a version stored before a cart existed, or one that was never validated, never shows a cart link: its site is then left out)."""
    def mask(t: Any) -> str:
        return _mask_cart_links(t) if t else ""
    u = str(st.get("url") or "")
    if u and mask(u) != u:
        u = ""
    nxt = mask(st.get("next")) or (WORDS_UI["next_step"].format(n=st["next_n"]) if st.get("next_n")
                                   else WORDS_UI["the_end"])
    v = mask(st.get("vault")) or None
    vault_label = None
    if v:
        vault_label = (f"Login: Vault entry “{v}”" if v in vault_names else f"Login needed: no Vault entry “{v}” yet")
    status = st.get("status") or "unknown"
    return {"n": st.get("n"), "party": mask(st.get("party")), "side": st.get("side") or "none",
            "side_label": SIDE_WORDS.get(st.get("side"), "—"), "side_tip": SIDE_TIPS.get(st.get("side"), ""),
            "role": st.get("role") or "other",
            "meta_label": " · ".join(x for x in (ROLE_WORDS.get(st.get("role"), ""), WHO_WORDS.get(st.get("who"), ""))
                                     if x),
            "url": u, "host": host(u), "what": mask(st.get("what")), "next": nxt, "next_n": st.get("next_n"),
            "end": not (st.get("next") or st.get("next_n")),
            "status": status, "status_label": STATUS_WORDS.get(status, ""), "status_tone": STATUS_TONES.get(status, "muted"),
            "live": status == "live", "vault": v, "vault_label": vault_label, "vault_ok": bool(v and v in vault_names)}


def _copied_name(row: dict) -> str:
    """The business a copied version came from (its `why`: COPIED_WHY, maybe + COPIED_STALE …)."""
    why = str(row.get("why") or "").split(COPIED_STALE, 1)[0].split(COPIED_HERE, 1)[0]
    return re.sub(r"^copied from ", "", why).strip("“”\" ") or "another business"


def _source_label(row: dict, now: float) -> str:
    if row["source"] == "copied":
        return WORDS_UI["copied"].format(name=_copied_name(row), ago=_ago(row["at"], now))
    return WORDS_UI["written"].format(ago=_ago(row["at"], now))


def view(b: dict, now: float | None = None) -> dict:
    now = now or time.time()
    bid = b["id"]
    s = state(b, now)
    row = s["row"]
    doc = row["doc"] if row else draft(b)
    st = s["state"] if row else ("draft" if doc else "none")
    names = _vault_names(b)
    rows = [_row_view(x, names) for x in sorted((doc or {}).get("steps") or [], key=lambda x: x.get("n") or 0)]
    chip, tone = {"current": (WORDS_UI["chip_current"], "ok"), "draft": (WORDS_UI["chip_draft"], "muted"),
                  "none": (WORDS_UI["chip_none"], "muted")}.get(st, ((s["stale"] or {}).get("chip", ""), "warn"))
    folder = pathlib.Path(b.get("folder") or ".")
    exists = bool(row) and bool(b.get("folder")) and (folder / FILE).is_file()
    run = _scheme_run(bid)
    actions: list[dict] = []
    if b.get("started") and b.get("status") != "archived":
        actions.append({"action": ACTION, "label": WORDS_UI["update" if row else "write"], "tip": WORDS_UI["update_tip"],
                        "route": f"businesses/{bid}/action", "body": {"action": ACTION}, "steer": True,
                        "confirm": {"title": WORDS_UI["update_confirm_title"], "text": WORDS_UI["update_confirm_text"],
                                    "ok": WORDS_UI["update_ok"], "cancel": WORDS_UI["cancel"]},
                        "done": WORDS_UI["update_done"], "disabled": bool(run),
                        "why": WORDS_UI["busy"] if run else None})
    file = {"label": FILE, "url": f"businesses/{bid}/scheme/file", "action": WORDS_UI["open_file"],
            "tip": WORDS_UI["file_tip"], "close": WORDS_UI["close"]} if exists else None
    age = _source_label(row, now) if row else ""
    stage_i = _stage_i(b)
    empty = None
    if st == "none":
        empty = {"label": WORDS_UI["empty_label"],
                 "text": WORDS_UI["empty_setup"] if stage_i <= 1 else WORDS_UI["empty_later"]}
    return {
        "title": WORDS_UI["title"], "summary": _mask_cart_links((doc or {}).get("summary") or ""),
        "columns": {"step": WORDS_UI["col_step"], "party": WORDS_UI["col_party"], "side": WORDS_UI["col_side"],
                    "website": WORDS_UI["col_website"], "what": WORDS_UI["col_what"], "next": WORDS_UI["col_next"]},
        "rows": rows, "state": st, "chip": chip, "tone": tone, "age_label": age,
        "stale_line": (s["stale"] or {}).get("line") if st == "stale" and not run else None,
        "draft_line": WORDS_UI["draft_line"] if st == "draft" else None,
        "warnings": coverage(b, doc) if row else [], "warnings_label": WORDS_UI["warnings"],
        "actions": actions, "file": file,
        "footer": f"{age} · {FILE}" if row else "",
        "running": {"run_id": run["id"], "label": WORDS_UI["running"]} if run else None,
        "empty": empty, "no_site": WORDS_UI["no_site"],
        "instrument": instrument_view(b, s),
        "timeline": timeline_view(b, doc),
        "lane": lane(b, now, s=s, run=run),
    }


def instrument_view(b: dict, s: dict | None = None) -> dict | None:
    url = f"#/b/{b['id']}/instrument"
    try:
        from . import instrument
        cur = instrument.current(b["id"])
        if not cur:
            return {"none": True, "label": WORDS_UI["instrument_none"], "url": url,
                    "tip": WORDS_UI["instrument_none_tip"]}
        g = instrument.grammar()
        row = g.resolve(cur["route"])[0]
        sup = (g.support_of(row, cur.get("observations"), cur.get("h_days"), cur.get("exit_policy"))["level"] if row
               else cur.get("support") or "unsupported")
        title = (g.family(cur["family"]) or {}).get("title") or cur["family"]
        info = (g.words.get("baseInfo") or {}).get(cur["base"]) or {}
        support = instrument.LEVEL_WORDS.get(sup, sup)
        stale = ((s or {}).get("stale") or {}).get("kind") == "instrument"
        violation = bool(cur.get("violation") and not cur.get("accepted_by"))
        owner = (WORDS_UI["instrument_violation"] if violation else
                 WORDS_UI["instrument_owner"].get(cur.get("chosen_by"), WORDS_UI["instrument_owner"]["robot"]))
        base_title = info.get("title") or cur["base"]
        tip = (WORDS_UI["instrument_tip_stale"] if stale else WORDS_UI["instrument_tip"]).format(
            name=title, shortname=cur["shortname"], base=base_title, support=support, owner=owner)
        return {"none": False, "label": WORDS_UI["instrument_label"], "route": cur["route"],
                "shortname": cur["shortname"], "family": cur["family"], "title": title, "base": cur["base"],
                "base_key": info.get("slug") or cur["base"].rsplit(".", 1)[-1], "base_label": info.get("short") or "",
                "base_title": base_title, "support": sup, "support_label": support,
                "support_tip": instrument.LEVEL_TIPS.get(sup, ""), "violation": violation, "version": cur.get("seq"),
                "url": url, "tip": tip, "stale": stale}
    except Exception as e:
        events.emit("error", f"the scheme card could not read the instrument: {e}", business_id=b["id"])
        return None


def freeze_limit(b: dict) -> float | None:
    try:
        from . import instrument
        cyc = instrument.cycle_of(b)
    except Exception:
        return None
    if cyc.get("source") != "set" or not cyc.get("seconds"):
        return None
    return float(cyc["seconds"])


def timeline_view(b: dict, doc: dict | None) -> dict:
    tl = (doc or {}).get("timeline")
    limit = freeze_limit(b)
    try:
        inst = timeline.instrument_of(b, built=True)
        route = timeline.route_view({**inst, "h": limit} if inst else None)
    except Exception as e:
        events.emit("error", f"the scheme's timeline could not read the instrument's route: {e}", business_id=b["id"])
        route = None
    if isinstance(tl, dict) and tl.get("phases"):
        try:
            return timeline.view(tl, mask=_mask_cart_links, freeze_limit=limit, route=route)
        except Exception as e:
            events.emit("error", f"the scheme's timeline could not be drawn: {e}", business_id=b["id"])
            return timeline.view(None, route=route)
    d = timeline.draft(b)
    if d:
        return timeline.view(d[0], state="draft", draft_words=d[1], freeze_limit=limit, route=route)
    return timeline.view(None, route=route)


def _stage_i(b: dict) -> int:
    from . import prompts
    return prompts.STAGES.index(b["stage"]) if b.get("stage") in prompts.STAGES else 0


_ASK = object()


def lane(b: dict, now: float | None = None, *, s: dict | None = None, run: Any = _ASK) -> dict | None:
    """The Overview's line on the Market lane (merged client-side, like the applicability line): {state ok | attention | todo | working, head, line, label, text, tip} — None before the business started."""
    if not b.get("started"):
        return None
    now = now or time.time()
    s = s or state(b, now)
    head = WORDS_UI["lane_head"]
    if s["state"] != "current" and (_scheme_run(b["id"]) if run is _ASK else run):
        st, tip = "working", WORDS_UI["running"]
        line = "not written yet" if s["state"] == "none" else s["stale"]["chip"][:1].lower() + s["stale"]["chip"][1:]
    elif s["state"] == "none":
        st, line = ("todo" if _stage_i(b) > 1 else "working"), "not written yet"
        tip = WORDS_UI["empty_setup"] if _stage_i(b) <= 1 else WORDS_UI["empty_later"]
    elif s["state"] == "stale":
        chip = s["stale"]["chip"]
        st, line, tip = "attention", chip[:1].lower() + chip[1:], s["stale"]["line"]
    else:
        n = len(s["row"]["doc"].get("steps") or [])
        st, line, tip = "ok", f"{n} steps · {_ago(s['row']['at'], now)}", _source_label(s["row"], now)
    label = f"{head}: {line}"
    return {"state": st, "head": head, "line": line, "label": label, "text": label, "tip": tip}


def _clip(t: Any, n: int) -> str:
    from . import secretscan
    s = " ".join(str(t or "").split())
    try:
        s = secretscan.mask(_mask_cart_links(s))
    except Exception:
        pass
    return s if len(s) <= n else s[:n - 1] + "…"


def digest(b: dict, now: float | None = None, *, since: float | None = None, first: bool = True) -> dict:
    now = now or time.time()
    s = state(b, now)
    row = s["row"]
    out: dict[str, Any] = {"state": s["state"], "at": row["at"] if row else None,
                           "source": row["source"] if row else None,
                           "line": (lane(b, now, s=s) or {}).get("label"),
                           "stale": (s["stale"] or {}).get("text"), "warnings": [], "changed": False,
                           "summary": None, "steps": None, "timeline": None}
    if not row:
        return out
    out["warnings"] = [_clip(w, 300) for w in coverage(b, row["doc"])]
    changed = first or since is None or row["at"] >= since
    out["changed"] = bool(changed)
    if changed:
        out["summary"] = _clip(row["doc"].get("summary"), SUMMARY_MAX)
        out["steps"] = [{"n": x.get("n"), "party": _clip(x.get("party"), PARTY_MAX), "side": x.get("side"),
                         "url": _clip(x.get("url"), URL_MAX) or None, "what": _clip(x.get("what"), 200),
                         "next": _clip(x.get("next"), 120) or None, "next_n": x.get("next_n"),
                         "who": x.get("who"), "status": x.get("status")}
                        for x in row["doc"].get("steps") or []]
        tl = row["doc"].get("timeline")
        if isinstance(tl, dict):
            try:
                tf = timeline.facts(tl)
                out["timeline"] = {"cycle": tl.get("cycle"), "class": tf["klass"], "reason": tf["reason"],
                                   "line": _clip(timeline.summary_line(tl), 400),
                                   "phases": [_clip(x, 300) for x in timeline.phase_lines(tl)]}
            except Exception:
                out["timeline"] = None
    return out


def screen(b: dict, now: float | None = None) -> dict | None:
    """reconcile.screen's `scheme`: the card's state and line, why it is out of date, the app's warnings — None before the business started."""
    if not b.get("started"):
        return None
    now = now or time.time()
    s = state(b, now)
    row = s["row"]
    return {"state": s["state"], "line": (lane(b, now, s=s) or {}).get("label"),
            "stale": (s["stale"] or {}).get("text"), "steps": len(row["doc"].get("steps") or []) if row else 0,
            "at": _utc(row["at"]) if row else None, "warnings": coverage(b, row["doc"]) if row else []}


def _since_installed(now: float) -> float:
    try:
        return float(db.get_setting(SINCE_SETTING, None))
    except (TypeError, ValueError):
        return now


def _left_discover_at(b: dict) -> float:
    meta = b.get("meta") or {}
    return max([0.0, *(float(s.get("at") or 0) for s in meta.get("stage_history") or []
                       if isinstance(s, dict) and s.get("from") == "discover")])


def _asked_words(b: dict, s: dict, now: float) -> str:
    if not asked(b, s):
        return ""
    a = (b.get("meta") or {}).get(ASKED_META) or {}
    how = {"backfill": "a back-fill run", "member": "the member's job", "agent": "the agent's job"}.get(a.get("by"), "")
    return f"; its robot was asked {_ago(a.get('at'), now) or 'before'}" + (f" ({how})" if how else "")


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    if b.get("status") == "archived" or not b.get("started"):
        return out
    s = state(b, now)
    if s["state"] == "none":
        if _stage_i(b) <= 1:
            return out
        since = stale_since(b, s, now)
        if now - since <= MISSING_REPORT_S:
            return out
        out.append({"check": "scheme_missing",
                    "problem": "The business is past Discover without a scheme (who it buys from, who it sells to, in "
                               "which steps)",
                    "evidence": f"no scheme version; past Discover since {_ago(since, now) or 'long ago'}"
                                + _asked_words(b, s, now),
                    "fix": f"none — reported: the robot is asked to record it ({BACKFILL_FIX}); “Ask the robot to "
                           "update it” on the Market tab records it now",
                    "applied": False})
    elif s["state"] == "stale" and now - float(s["stale"]["at"]) > STALE_REPORT_S:
        out.append({"check": "scheme_stale",
                    "problem": "The business's scheme has been out of date for over 3 days",
                    "evidence": f"out of date — {s['stale']['text']} (since {_ago(s['stale']['at'], now)})"
                                + _asked_words(b, s, now),
                    "fix": f"none — reported: the robot is asked to record it again ({BACKFILL_FIX}); “Ask the "
                           "robot to update it” on the Market tab does it now",
                    "applied": False})
    return out



def schema() -> dict:
    return {"ok": True, "sides": dict(SIDE_TIPS), "roles": list(ROLES), "who": list(WHO), "statuses": list(STATUSES),
            "shape": {"summary": f"{SUMMARY_MIN}-{SUMMARY_MAX} characters",
                      "steps": [{"n": "1..N", "party": f"<= {PARTY_MAX} characters", "side": " | ".join(SIDES),
                                 "role": " | ".join(ROLES), "url": "https://… the party's site (optional)",
                                 "what": f"<= {WHAT_MAX} characters", "next": f"<= {NEXT_MAX} characters",
                                 "next_n": "the next step's n, or null", "who": " | ".join(WHO),
                                 "status": " | ".join(STATUSES), "vault": "a Vault entry's NAME (optional)",
                                 "evidence": f"<= {EVIDENCE_MAX} characters (optional)"}],
                      "timeline": {"cycle": " | ".join(timeline.CYCLES), "clock": f"{timeline.CLOCK_MIN}-"
                                   f"{timeline.CLOCK_MAX} characters: what t = 0 is",
                                   "phases": [{"kind": " | ".join(timeline.KINDS),
                                               "label": f"<= {timeline.LABEL_MAX} characters",
                                               "start": "seconds or \"0\", \"90s\", \"15min\", \"36h\", \"2d\", "
                                                        "\"8w\", \"3mo\" after t = 0 (\"-2d\": an auction before it)",
                                               "duration": "the same units; 0 (or left out) for a moment",
                                               "side": "buy | sell (an auction only)",
                                               "how": " | ".join(timeline.HOWS) + " (acquire, sell; liquidate optional)",
                                               "venue": " | ".join(timeline.VENUES)
                                               + " (acquire, sell; liquidate and auction optional)",
                                               "probability": "0-1] (one_off required; auction optional)",
                                               "share": "0-1] (over_time, optional)",
                                               "recovery": "0-1 (liquidate, cutoff; optional)",
                                               "step": "a step's n (optional)",
                                               "note": f"<= {timeline.NOTE_MAX} characters (optional)"}]}},
            "timeline_words": {"kinds": dict(timeline.WORDS_UI["kinds"]["long"]),
                               "kinds_short": dict(timeline.WORDS_UI["kinds"]["short"]),
                               "how": dict(timeline.WORDS_UI["how"]), "venue": dict(timeline.WORDS_UI["venue"]),
                               "gap_s": timeline.GAP_S},
            "rules": schema_rules(), "example": EXAMPLE, "file": REPORT_FILE, "record": FILE, "skill": SKILL,
            "command": f"hcb scheme report --file {REPORT_FILE} --why \"…\""}


def _cmd_schema(ctx, body):
    return schema()


def _cmd_report(ctx, body):
    from .agent_api import Bad, _b, _emit
    b = _b(ctx)
    if not ctx.get("run_id"):
        raise Bad(WORDS["script"])
    body = body or {}
    try:
        out = record(b, body.get("doc"), why=body.get("why") or "", run_id=ctx.get("run_id"))
    except Invalid as e:
        _emit(ctx, "error", _mask_cart_links("scheme rejected:\n" + "\n".join(e.errors[:20])))
        raise Bad(e.errors) from None
    _emit(ctx, "tool", f"scheme recorded: {out['steps']} steps" + ("" if out["changed"] else " (unchanged)"))
    return out


def register_agent_commands() -> None:
    """`hcb scheme schema | report` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    for name, fn in (("scheme_schema", _cmd_schema), ("scheme_report", _cmd_report)):
        handler(name)(fn)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/businesses/{bid}/scheme")
def get_scheme(bid: str, only: str = ""):
    b = _biz(bid)
    if only == "lane":
        return {"lane": lane(b)}
    return view(b)


@router.get("/api/businesses/{bid}/scheme/file")
def get_scheme_file(bid: str):
    b = _biz(bid)
    folder = pathlib.Path(b["folder"]).resolve()
    p = folder / FILE
    if p.is_symlink() or not p.is_file() or p.resolve().parent != (folder / "research").resolve() \
            or not latest(bid):
        raise HTTPException(404, f"{FILE} is not written yet — the app writes it with the first scheme")
    try:
        st = p.stat()
        if st.st_size > FILE_MAX:
            raise HTTPException(422, {"errors": [f"{FILE} is larger than {FILE_MAX // 1000} KB — open it in the "
                                                 "business folder"]})
        with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except OSError:
        raise HTTPException(404, f"{FILE} is not readable now") from None
    if len(data) > FILE_MAX or b"\x00" in data:
        raise HTTPException(422, {"errors": [f"{FILE} is not a text file of at most {FILE_MAX // 1000} KB"]})
    raw = data.decode("utf-8", errors="replace")
    text = _mask_cart_links(raw, bid)
    if text != raw:
        try:
            text = _mask_cart_links(file_text(b), bid)
        except Exception as e:
            events.emit("error", f"{FILE} could not be built for the file viewer: {e}", business_id=bid)
    return {"name": FILE, "text": text, "bytes": len(data), "modified": st.st_mtime}
