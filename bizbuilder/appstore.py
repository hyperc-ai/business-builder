from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Response

from . import caller, config, db, events, hub_store, markets, workflow_schema

router = APIRouter()

db.register_schema("""
CREATE TABLE IF NOT EXISTS market_installs (
  business_id TEXT PRIMARY KEY,
  market_id TEXT NOT NULL,
  version INTEGER,
  entry TEXT NOT NULL DEFAULT '{}',
  installed_at REAL NOT NULL,
  pack_version INTEGER,
  pack_sha TEXT,
  source TEXT NOT NULL DEFAULT 'claim',
  kit_source TEXT
);
CREATE INDEX IF NOT EXISTS market_installs_market ON market_installs(market_id, installed_at);
CREATE TABLE IF NOT EXISTS store_claims (
  market_id TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'pending',
  tries INTEGER NOT NULL DEFAULT 0,
  next_at REAL,
  note TEXT,
  purchase_id TEXT,
  created_at REAL NOT NULL,
  updated_at REAL
);
""")
db.ensure_column("market_installs", "kit_source", "TEXT")
db.ensure_column("store_claims", "link_key", "TEXT")
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in ("market_installs",) if t not in workflow_schema.BUSINESS_TABLES))

PASS_S = 600
RETRY_S = (600, 3600, 6 * 3600, 86400)
CLAIM_LATE_S = 86400
KIT_LATE_S = 3600
KIT_REPAIRS_PER_PASS = 5
IMAGE_DIR = config.HOME / "cache" / "market-images"
IMAGE_MAX = 2 * 1024 * 1024
IMAGE_CACHE_MAX = 50 * 1024 * 1024
IMAGE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
                 "Content-Disposition": "inline", "Cache-Control": "private, max-age=86400"}
ENTRY_TEXT_MAX = 60_000
OUTCOMES_ROWS_PER_POST = 100
OUTCOMES_LINES_PER_ROW = 200
OUTCOMES_LINES_PER_POST = 5_000
OUTCOMES_BODY_MAX = 2_000_000
OUTCOMES_ROWS_PER_DAY = 2_000
OUTCOMES_LINES_PER_DAY = 20_000
OUTCOME_LINE_FIELDS = ("key", "qty", "unit_cost", "unit_price", "expected_profit", "realized_pnl")
_CARD_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,119}")
LINK_KEY = re.compile(r"[A-Za-z0-9_-]{8,128}")

_SHA = re.compile(r"[0-9a-f]{12,64}")
_USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

WORDS = {
    "free": "Free",
    "version": "v{n}",
    "updated": "updated {date}",
    "by": "by @{username}",
    "stars": "★{avg} ({count})",
    "bought": "Bought",
    "yours": "Yours",
    "claimed": "Claimed",
    "buy": "Buy — {price}",
    "buy_tip": "Buy this market (its price, what is included and the checkout are in the next step)",
    "claim": "Claim",
    "claim_tip": "Claim this market — a business folder is created and a robot can start working it",
    "claim_again": "Claim again",
    "claim_again_tip": "Claim this market again — a second, separate business with its own robot",
    "buy_at_hub": "Buy it in the Market Store ↗",
    "buy_at_hub_tip": "Open this market's page in the HyperC Market Store (a new tab): buy it there, then press "
                      "“{run}” on it — it opens here again, ready to add",
    "unlisted": "Unlisted by its publisher — you keep it",
    "deleted": "Deleted by its publisher — you keep it",
    "unlisted_own": "Unlisted — not in the store; those who have it keep it",
    "deleted_own": "Deleted — not in the store; those who have it keep it",
    "bought_n": "Bought ×{n}",
    "buy_first": "“{name}” is a paid market ({price}) — buy it first, then claim it.",
    "buy_first_agent": "“{name}” is a paid market ({price}) — only the member can buy it (in the Market Store): ask "
                       "them to, then claim it.",
    "buy_first_fork": "“{name}” is your own card, built on another member's market — running it needs a license of "
                      "that market ({price}): buy one first.",
    "buy_first_fork_agent": "“{name}” is the member's own card, built on another member's market — running it needs a "
                            "license of that market ({price}), which only the member can buy (in the Market Store): "
                            "ask them to.",
    "buy_first_listed": "Your license of “{name}” is up for sale or offered to someone — cancel that on its Market "
                        "Store page to run it here again, or buy another copy.",
    "buy_first_listed_agent": "The member's license of “{name}” is up for sale or offered to someone — only the "
                              "member can cancel that (on its Market Store page) or buy another copy: ask them to.",
    "sign_in": "“{name}” is a paid market ({price}) — log in with a registered P34 account to buy and claim it.",
    "sign_in_agent": "“{name}” is a paid market ({price}) and the app is not logged in with a registered P34 account, "
                     "which buying it needs — ask the member.",
    "not_open": "“{name}” is not open for claiming — choose another market.",
    "unreachable": "“{name}” is a paid market ({price}) and HyperC's Market Store can't be reached to check the "
                   "purchase — try again in a few minutes.",
    "no_image": "This market has no image.",
    "image_down": "The market's image can't be fetched from HyperC right now.",
    "source_live": "Reads its market from the store's catalogue.",
    "source_snapshot": "Reads its market from the copy kept when it was claimed ({date}{version}) — the store does not "
                       "list it now.",
    "source_missing": "Its market is in no catalogue and no copy was kept: the robot works from the folder's kit and "
                      "description.",
    "snapshot_problem": "Its market is read from the copy kept at its claim",
    "snapshot_evidence": "market {mid} is not in the {catalogue} catalogue now; the copy was kept {date}{version}",
    "snapshot_fix": "Nothing to do: the business keeps working from the copy, and the store's card comes back when "
                    "its publisher lists the market again or the hub answers.",
    "claim_problem": "HyperC has not recorded this market's claim yet",
    "claim_evidence": "the claim of {mid} waits since {date} ({tries} tries; last answer: {note})",
    "claim_fix": "The store pass sends it to HyperC again now.",
    "claim_fix_report": "The store pass sends it to HyperC again at its next try.",
    "kit_problem": "Its market's kit has not come from HyperC yet",
    "kit_evidence": "HyperC's hub could not give the kit of {mid}{version} when the business was made ({date}); the "
                    "robot works from the bare README (or the kit files copied from its source) until it does",
    "kit_fix": "The store pass asks HyperC for the kit again now; the robot is told when it arrives.",
    "kit_fix_report": "The store pass asks HyperC for the kit again every 10 minutes; the robot is told when it "
                      "arrives.",
    "license_missing": "No license: your license of “{family}” left this account. This business keeps running as it "
                       "is; new versions, data packs, clones and new businesses of it need a license again (buy one in "
                       "the Market Store).",
    "license_missing_notify": "Your license of “{family}” left this account — “{name}” keeps running as it is, but it "
                              "gets no new versions or data packs and can't be cloned until you hold a license again.",
    "license_problem": "Its market's license left this account",
    "license_evidence": "HyperC's catalogue says this account holds no license of {mid} (a priced market of "
                        "“{family}”){since}",
    "license_since": "; said since {date}",
    "license_fix": "Nothing to do: the business keeps running as it is — a license bought again in the Market Store "
                   "brings back new versions, data packs and clones.",
}

HUB_WORDS = {
    "not_entitled": "This account has not bought that market.",
    "already_entitled": "This account already has that market.",
    "not_for_sale": "Its publisher withdrew that market — it can't be bought any more.",
    "purchase_in_progress": "A checkout for that market is being opened — try again in a few seconds.",
    "too_many_purchases": "Too many checkouts were started in the last hour — try again later.",
    "plan_required": "That market is for paid P34 plans — upgrade your plan to claim it.",
    "payments_unavailable": "HyperC can't take payments right now — nothing was charged; try again later.",
    "sales_not_open": "Paid markets open soon — buying isn't available yet.",
    "unknown_purchase": "HyperC's Market Store doesn't know that purchase.",
    "needs_purchase": "That market has a price now — buy it first to claim it.",
    "insufficient_credits": "Your credits don't cover this market — add pay-as-you-go credits in your HyperC console.",
    "credits_only": "A card payment can't be this small — buy this market with credits.",
    "price_changed": "The market's price changed — check it and buy again.",
    "credit_sales_not_open": "Buying with credits opens soon.",
    "console_not_ready": "Paying with credits isn't available yet — try again later.",
    "confirm_expired": "That purchase request expired before it was confirmed — nothing was spent. Start again.",
    "price_inherited": "A market built from another has no price of its own — it sells at its original's price.",
    "unknown_origin": "The market this one was built from is not in HyperC's Market Store any more.",
    "origin_not_visible": "The market this one was built from is not visible to this account.",
    "copies_on_offer": "Your license of that market is up for sale or offered to someone — cancel that on its "
                       "Market Store page to use it here again, or buy another copy.",
    "insufficient_supply": "That copy was just sold — check the price and buy again.",
    "not_tradable": "Only one license of that market can be held.",
    "copy_cap": "This account already holds the most copies of that market it may.",
    "license_copies_off": "Buying more copies isn't open yet.",
    "idempotency_mismatch": "That purchase was already asked for with other details — start it again.",
    "version_notes_required": "HyperC needs a description of this version — write what it does or changes in the "
                              "publish dialog.",
    "version_notes_secret": "The version's description looks like it contains a secret — remove it.",
    "unknown_market": "HyperC's Market Store doesn't know that market, or it isn't visible to this account.",
    "unknown_version": "That version of the market doesn't exist.",
    "no_image": "This market has no image.",
    "not_owner": "Only the market's publisher can do that.",
    "own_market": "That's your own market — its publisher can't rate it or share its trades.",
    "resale_refused": "A market bought from another member can't be published again.",
    "deleted": "That market was deleted — it can't change any more.",
    "held_by_hyperc": "HyperC unlisted that market — write to support@hyperc.com.",
    "plan_gated": "A market for paid plans only can't also have a price — ask HyperC to make it public first.",
    "not_open": "That can't change any more — start a new one.",
    "unknown_submission": "HyperC's Market Store doesn't know that submission.",
    "too_many_changes": "Too many listing changes in the last hour — try again later.",
    "too_many_submissions": "Too many submissions for now — try again later.",
    "too_many_outcomes": "HyperC has taken today's limit of shared results for that market — the rest go tomorrow.",
    "invalid": "HyperC's Market Store refused it: some details are not valid.",
    "too_large": "That is too large for HyperC's Market Store.",
    "no_pack": "That market (or that version of it) has no data pack.",
    "pack_gone": "That version's data pack is no longer kept — use a newer version.",
    "unknown_pack": "HyperC's Market Store doesn't know that data pack.",
    "quota": "Your storage at HyperC's Market Store is full — remove an older data pack first.",
    "hub_disk_full": "HyperC's Market Store has no room for it right now — try again later.",
    "too_many_uploads": "Too many data pack uploads for now — try again later.",
    "too_many_images": "Too many image uploads for now — try again later.",
    "bad_offset": "The data pack upload got out of step — it resumes from where HyperC has it.",
    "busy": "Another part of that data pack is being received — try again in a moment.",
    "incomplete": "The data pack upload isn't complete yet.",
    "_sign_in": "That needs a registered P34 account — log in with your P34 key.",
    "_down": "HyperC's Market Store can't be reached right now — try again in a few minutes.",
    "_other": "HyperC's Market Store refused it ({code}).",
}



def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def price_of(m: dict | None) -> dict | None:
    p = (m or {}).get("price")
    if not isinstance(p, dict):
        return None
    cents = _int(p.get("cents"))
    if not cents or cents <= 0:
        return None
    cur = str(p.get("currency") or "usd").lower()
    return {"cents": cents, "currency": cur if re.fullmatch(r"[a-z]{3}", cur) else "usd"}


def price_words(price: dict | None) -> str:
    if not price:
        return WORDS["free"]
    c = price["cents"]
    if price["currency"] == "usd":
        return f"${c // 100:,}" if c % 100 == 0 else f"${c / 100:,.2f}"
    return f"{c / 100:,.2f} {price['currency'].upper()}"


def is_community(m: dict | None) -> bool:
    """A market a member published (the hub's `community-*` cards)."""
    m = m or {}
    return str(m.get("id") or "").startswith("community-") or m.get("group") == "community"


def _is_byom(m: dict) -> bool:
    return str(m.get("id") or "").startswith("byom-") or m.get("group") == "byom" or m.get("owner") == "me"


def is_registry(m: dict | None) -> bool:
    return bool(m) and not is_community(m) and not _is_byom(m) and str(m.get("owner") or "") == "hyperc"


def _viewer(m: dict) -> dict:
    v = m.get("viewer")
    return v if isinstance(v, dict) else {}


COPY_COUNTS = ("held", "usable", "listed", "reserved", "offered", "refunding", "personal", "transferable")


def copies_of(m: dict | None) -> dict | None:
    c = _viewer(m or {}).get("copies")
    if not isinstance(c, dict):
        return None
    out: dict[str, Any] = {k: max(0, _int(c.get(k)) or 0) for k in COPY_COUNTS}
    out.update(infinite=c.get("infinite") is True, more=c.get("more") is not False)
    return out


def entitlement(m: dict) -> dict:
    price = price_of(m)
    if _is_byom(m):
        return {"entitled": True, "why": "own", "price": None}
    v = _viewer(m)
    if v.get("owner"):
        if v.get("entitled") is False and price is not None:
            return {"entitled": False, "why": "fork_owner", "price": price}
        return {"entitled": True, "why": "owner", "price": price}
    if price is None:
        return {"entitled": True, "why": "free", "price": None}
    if v.get("purchased"):
        return {"entitled": True, "why": "purchased", "price": price}
    if v.get("entitled"):
        return {"entitled": True, "why": "entitled", "price": price}
    c = copies_of(m)
    if c and c["held"] == 0 and c["listed"] + c["offered"] + c["reserved"] >= 1:
        return {"entitled": False, "why": "listed", "price": price}
    return {"entitled": False, "why": "not_bought" if hub_store.key() else "sign_in", "price": price}



class NotEntitled(ValueError):
    """A claim refused by the Market Store's gate (check_claim)."""

    STATUS = {"buy_first": 402, "sign_in": 402, "not_open": 409, "unreachable": 503}
    WHY_WORDS = {"fork_owner": "fork", "listed": "listed"}

    def __init__(self, code: str, market: dict, why: str | None = None):
        self.code = code
        self.status = self.STATUS.get(code, 402)
        self.market = {"id": market.get("id"), "name": market.get("name") or market.get("id"),
                       "price": price_of(market)}
        if why is None and code == "buy_first":
            why = entitlement(market)["why"]
        self.why = why if why in self.WHY_WORDS else None
        super().__init__(self.words())

    def words(self, agent: bool = False) -> str:
        """The caller's words: the why's own (`buy_first_fork`, `buy_first_listed`) before the code's, each in its agent variant for an agent."""
        stems = ([f"{self.code}_{self.WHY_WORDS[self.why]}"] if self.why else []) + [self.code]
        keys = [k for s in stems for k in ((f"{s}_agent", s) if agent else (s,))]
        w = next(WORDS[k] for k in keys if k in WORDS)
        return w.format(name=self.market["name"], price=price_words(self.market["price"]))


def _entry_now(market_id: str, link_key: str | None = None) -> dict | None:
    """The market's entry as the hub answers it now (`GET /v1/markets/{mid}`, `?k=` an unlisted card's link key), the cached catalogue's replaced with it; None when the answer is another market's."""
    entry = hub_store.json_of(hub_store.call("GET", f"/v1/markets/{quote(market_id, safe='')}", timeout=15,
                                             params={"k": link_key} if link_key else None))
    if entry.get("id") != market_id:
        return None
    markets.replace_cached(entry)
    return entry


def fresh_entry(market_id: str, link_key: str | None = None) -> dict | None:
    try:
        return _entry_now(market_id, link_key)
    except hub_store.HubError as e:
        if e.status in (401, 403, 404):
            return None
        raise hub_store.HubDown(str(e)) from None


def _closed(m: dict, clone: bool) -> bool:
    """A fresh claim of an entry not open for claiming (`claimable: false`; a clone or variant is not one)."""
    return m.get("claimable") is False and not clone


def _verdict(m: dict, clone: bool) -> str | None:
    """The gate's code for an entry as it stands (no network) — None: it may be claimed."""
    ent = entitlement(m)
    if not ent["entitled"]:
        return "sign_in" if ent["why"] == "sign_in" else "buy_first"
    return "not_open" if _closed(m, clone) else None


def check_claim(market_id: str, *, clone: bool = False, market: dict | None = None,
                link_key: str | None = None) -> dict | None:
    m = market if market is not None else markets.get(market_id, snapshot=clone)
    if m is None:
        return None
    code = _verdict(m, clone)
    if code is None:
        return m
    if code == "sign_in" or (code == "not_open" and not is_community(m)):
        raise NotEntitled(code, m)
    try:
        fresh = fresh_entry(market_id, link_key)
    except hub_store.HubDown:
        raise NotEntitled("unreachable" if price_of(m) else code, m) from None
    if fresh is None:
        raise NotEntitled(code, m)
    code = _verdict(fresh, clone)
    if code is None:
        return fresh
    raise NotEntitled(code, fresh)


def claim_refusal(market_id: str, request: Any = None, *, clone: bool = False) -> str | None:
    try:
        check_claim(market_id, clone=clone)
    except NotEntitled as e:
        return e.words(agent=caller.of(request)["agent"])
    return None


def refusal(e: NotEntitled, request: Any = None) -> HTTPException:
    return HTTPException(e.status, {"errors": [e.words(agent=caller.of(request)["agent"])], "code": e.code,
                                    "market_id": e.market["id"]})


HUB_SAYS = frozenset({"insufficient_credits", "credits_only", "price_changed", "credit_sales_not_open",
                      "console_not_ready", "confirm_expired", "price_inherited", "unknown_origin", "origin_not_visible",
                      "web_only",
                      "copies_on_offer", "insufficient_supply", "not_tradable", "copy_cap", "license_copies_off",
                      "idempotency_mismatch", "version_notes_required", "version_notes_secret"})


def hub_words(e: Exception) -> str:
    if isinstance(e, hub_store.HubError):
        if e.status == 401:
            return HUB_WORDS["_sign_in"]
        if e.code in HUB_SAYS and hub_store.said(e):
            return hub_store.said(e)
        w = HUB_WORDS.get(e.code) if e.code and not e.code.startswith("_") else None
        return w or HUB_WORDS["_other"].format(code=e.code or e.status)
    return HUB_WORDS["_down"]



def _stars(r: Any) -> str:
    if not isinstance(r, dict):
        return ""
    avg, count = r.get("avg"), _int(r.get("count"))
    if not count or not isinstance(avg, (int, float)) or isinstance(avg, bool):
        return ""
    return WORDS["stars"].format(avg=f"{float(avg):.1f}", count=f"{count:,}")


def _has_store_fields(m: dict) -> bool:
    return "price" in m or isinstance(m.get("viewer"), dict) or "publisher" in m


def _image_sha(m: dict) -> str | None:
    img = m.get("image")
    sha = str(img.get("sha") or "").lower() if isinstance(img, dict) else ""
    return sha if _SHA.fullmatch(sha) else None


def words(m: dict) -> dict:
    """The store card's words for one catalogue entry (the page renders them as they are): {price, version, rating, publisher, badge, listing, line, claim: {ok, code?, refusal?}, image_url}."""
    has = _has_store_fields(m)
    price = price_of(m)
    ver = _int(m.get("version"))
    upd = m.get("updated") if isinstance(m.get("updated"), str) and _DATE.fullmatch(m["updated"]) else None
    version = " · ".join(x for x in (WORDS["version"].format(n=ver) if ver else "",
                                     WORDS["updated"].format(date=upd) if upd else "") if x)
    pub = m.get("publisher") if isinstance(m.get("publisher"), dict) else {}
    uname = str(pub.get("username") or "")
    publisher = (WORDS["by"].format(username=uname) + (f" {_stars(pub.get('rating'))}" if _stars(pub.get("rating"))
                                                       else "")) if _USERNAME.fullmatch(uname) else ""
    rating = _stars(m.get("rating"))
    v = _viewer(m)
    copies = copies_of(m)
    held = copies["held"] if copies else 0
    badge = (WORDS["yours"] if v.get("owner") else WORDS["bought_n"].format(n=held) if held >= 2
             else WORDS["bought"] if v.get("purchased") else WORDS["claimed"] if has and v.get("claimed") else "")
    listing = (WORDS.get(m["listing"] + ("_own" if v.get("owner") else ""), "")
               if m.get("listing") in ("unlisted", "deleted") else "")
    code = _verdict(m, clone=False)
    claim = {"ok": False, "code": code, "refusal": NotEntitled(code, m).words()} if code else {"ok": True}
    page = buy_page(m.get("id")) if code == "buy_first" and not _is_byom(m) else None
    if page:
        claim["buy"] = {"label": WORDS["buy_at_hub"], "tip": buy_at_hub_tip(), "url": page}
    sha = _image_sha(m)
    return {"price": price_words(price) if has else "", "paid": bool(price), "version": version if has else "",
            "rating": rating, "publisher": publisher, "badge": badge, "listing": listing,
            "line": " · ".join(x for x in ((price_words(price) if has else ""), version if has else "", rating,
                                          publisher) if x),
            "claim": claim,
            "image_url": f"api/markets/{quote(str(m['id']), safe='')}/image?v={sha[:12]}" if sha else None,
            **_store_keys(m, price, ver, upd, code)}


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _store_keys(m: dict, price: dict | None, ver: int | None, upd: str | None, code: str | None) -> dict:
    from . import outcomes_share
    r = m.get("rating") if isinstance(m.get("rating"), dict) else {}
    claimed = bool(m.get("claimed_by_me"))
    buy = code == "buy_first" and bool(price)
    if buy:
        action = {"op": "buy", "label": WORDS["buy"].format(price=price_words(price)), "tip": WORDS["buy_tip"],
                  "enabled": True}
    else:
        action = {"op": "claim", "label": WORDS["claim_again" if claimed else "claim"],
                  "tip": WORDS["claim_again_tip" if claimed else "claim_tip"], "enabled": code is None}
    return {"sort": {"rank": _num(m.get("rank")) or 0.0,
                     "rating": (_num(r.get("avg")) or 0.0) if _int(r.get("count")) else 0.0,
                     "newest": int(upd.replace("-", "")) if upd else 0,
                     "price": (price or {}).get("cents", 0)},
            "kind": "paid" if price else "free", "action": action,
            "sharing": outcomes_share.claim_line(m)}


def store_words() -> dict:
    return {"sorts": [{"id": "featured", "label": "Featured", "key": None, "dir": 0},
                      {"id": "rank", "label": "Best ranked", "key": "rank", "dir": -1},
                      {"id": "rating", "label": "Top rated", "key": "rating", "dir": -1},
                      {"id": "newest", "label": "Newest", "key": "newest", "dir": -1},
                      {"id": "price", "label": "Price: low to high", "key": "price", "dir": 1}],
            "sort_tip": "Order the markets: HyperC's order, the store's rank (ratings and installs), the rating, the "
                        "newest version, or the price",
            "filters": [{"id": "", "label": "Free and paid"}, {"id": "free", "label": "Free"},
                        {"id": "paid", "label": "Paid"}],
            "filter_tip": "Show free markets, paid markets, or both",
            "details": "Details", "details_tip": "Open this market's full card: its summary, versions, data pack, "
                                                 "ratings and reviews",
            "open": "Open", "open_tip": "Open your business on this market",
            "hub": {"line": LINK_WORDS["hub_line"], "open": LINK_WORDS["hub_open"],
                    "url": store_url()} if config.HUB_PUBLIC_URL else None,
            "install": {k: LINK_WORDS[f"install_{k}"] for k in ("title", "placeholder", "button", "tip", "hint")}}


BUILD_WORDS = {
    "button": "Build a business",
    "button_tip": "Start a new business: bring your own market, set one up with your agent, or deploy one from the "
                  "HyperC Market Store",
    "title": "Build a business",
    "intro": "A business is a market and the robot that works it. How do you want to start?",
    "byom_title": "Bring your own market",
    "byom_text": "Not in the store? Describe the market — what is offered, what you choose, how you learn whether you "
                 "were right. Run it privately; publish it later for royalties.",
    "byom_button": "Describe a market",
    "byom_tip": "Describe a market that is not in the store and start a business on it",
    "store_title": "Deploy from the Market Store",
    "store_text": "Markets published by HyperC and by members — by category, in collections, shared with you. Press "
                  "“{run}” on one: it opens here, ready to add (paused).",
    "store_button": "Open the Market Store ↗",
    "store_tip": "Open the HyperC Market Store in a new tab",
    "store_none": "The HyperC Market Store is on HyperC's hub, and this app has no hub address (local testing). Paste "
                  "a market's id below to claim it from the catalogue bundled with the app.",
    "link_label": "Or paste a market's link",
    "docs": "How to build your own market ↗",
    "docs_tip": "The Market Store's guide (a new tab): what a market definition carries, its levels, publishing and "
                "sharing it",
    "levels": "Market levels explained ↗",
    "levels_tip": "What each level (named, described, sourced, skilled, data-backed, proven) asks of a market — the "
                  "Market Store's guide, in a new tab",
    "byom_name": "Market name",
    "byom_name_placeholder": "e.g. Regional restaurant-equipment auctions",
    "byom_desc": "Business description",
    "byom_desc_placeholder": "What is repeatedly offered? What do you choose (item × quantity)? What tells you whether "
                             "you were right (sale price, profit)? Where could the history come from?",
    "byom_cancel": "Cancel",
    "byom_cancel_tip": "Close the market form",
    "byom_continue": "Continue",
    "byom_continue_tip": "Create this private market and go on to add its business",
    "byom_add_start_tip": "Create this private market and start its business",
    "byom_kept": "The market is saved in My markets. Its business was not added — start one there when you "
                 "are ready.",
}


STORE_BUTTONS = {"front": "Run market", "today": "Deploy to my app"}


def store_button() -> str:
    try:
        f = hub_store.features(ask=False)
    except Exception:
        f = {}
    return STORE_BUTTONS["front" if ("drafts" in f or "anon_teaser" in f) else "today"]


def buy_at_hub_tip() -> str:
    return WORDS["buy_at_hub_tip"].format(run=store_button())


def build_words() -> dict:
    from . import market_setup
    W, hub = BUILD_WORDS, config.HUB_PUBLIC_URL
    a = market_setup.card_words()
    guide = f"{hub}/docs/build" if hub else None
    return {"button": W["button"], "tip": W["button_tip"], "title": W["title"], "intro": W["intro"],
            "options": [
                {"key": "byom", "title": W["byom_title"], "text": W["byom_text"], "button": W["byom_button"],
                 "tip": W["byom_tip"], "badge": "BYOM"},
                {"key": "agent", "title": a["title"], "text": a["text"], "button": a["button"], "tip": a["tip"],
                 "badge": a["badge"]},
                {"key": "store", "title": W["store_title"], "text": W["store_text"].format(run=store_button()),
                 "button": W["store_button"],
                 "tip": W["store_tip"], "url": store_url(),
                 "none": None if hub else W["store_none"]}],
            "link": {"label": W["link_label"],
                     **{k: LINK_WORDS[f"install_{k}"] for k in ("placeholder", "button", "tip", "hint")}},
            "docs": {"label": W["docs"], "tip": W["docs_tip"], "url": guide} if guide else None,
            "levels": {"label": W["levels"], "tip": W["levels_tip"], "url": guide + "#levels"} if guide else None,
            "byom": {"title": W["byom_title"], "name": W["byom_name"], "name_placeholder": W["byom_name_placeholder"],
                     "desc": W["byom_desc"], "desc_placeholder": W["byom_desc_placeholder"],
                     "cancel": W["byom_cancel"], "cancel_tip": W["byom_cancel_tip"],
                     "continue": W["byom_continue"], "continue_tip": W["byom_continue_tip"],
                     "add_start": CLAIM_WORDS["add_start"], "add_start_tip": W["byom_add_start_tip"],
                     "added_started": CLAIM_WORDS["added_started"], "kept": W["byom_kept"]}}



CLAIM_WORDS = {
    "title": "Claim “{name}”",
    "title_run": "Add “{name}” to Business Builder",
    "intro": "A folder is created for this business on your workspace and the market's kit and the P34 skills are "
             "installed. By default, the robot starts immediately and discovers where the deals and outcomes come "
             "from, and the fastest path to a first trade — you see its "
             "thinking live at the bottom.",
    "intro_run": "“{name}” from the HyperC Market Store becomes a business here: its folder, the market's kit and "
                 "the P34 skills are installed, and its robot starts immediately by default. Switch off Start the "
                 "robot now to add it paused.",
    "name_label": "Business name",
    "steer_placeholder": "Anything the robot should know or focus on (e.g. 'only h10 sessions', 'my budget is "
                         "$500/week')…",
    "start_label": "Start the robot now (DATA and RUN on)",
    "start_tip": "On (the default): DATA and RUN start on — the robot discovers, collects data, then runs menus. "
                 "Off: the business is added paused — press Start on its page when you are ready.",
    "add": "Add (paused)",
    "add_tip": "Add the business paused: nothing runs or spends until you press Start on its page",
    "add_start": "Add and start",
    "add_start_tip": "Add the business with DATA and RUN on: the robot starts discovering now",
    "added": "Added — paused. Press Start on its page when you are ready.",
    "added_started": "Business added and started — its robot's first tasks appear here; its description is on the "
                     "Market tab.",
    "cancel": "Cancel",
    "cancel_tip": "Close without adding the business",
    "spending": "Spending once it runs: robot tokens are capped at {llm} per business per day; P34 fits: {fits} — "
                "change in Settings.",
    "spending_fits_reuse": " (a fit that reuses the kept P34 context is not limited)",
    "spending_fits": " Your plan's P34 fits: {summary}",
    "no_cap": "no cap",
    "buy_first": "Buy it first — then add it.",
}


def claim_view(m: dict, buy: dict | None = None) -> dict:
    from . import fit_burst, market_buy, safety
    W = CLAIM_WORDS
    name = m.get("name") or m.get("id") or ""
    llm = float(safety.setting("daily_llm_usd_per_business") or 0)
    terms = safety.allowance_terms()
    spending = W["spending"].format(llm=safety.fmt_cost(llm) if llm > 0 else W["no_cap"],
                                    fits=terms + W["spending_fits_reuse"] if terms else W["no_cap"])
    fw = fit_burst.window() if fit_burst.limited() else None
    if fw and isinstance(fw.get("summary"), str) and fw["summary"].strip():
        spending += W["spending_fits"].format(summary=" ".join(fw["summary"].split())[:300])
    more = {k: v for k, v in (("copies_line", market_buy.copies_line(m)), ("buy_more", market_buy.buy_more(m))) if v}
    return {"title": W["title"].format(name=name), "title_run": W["title_run"].format(name=name),
            "intro": W["intro"], "intro_run": W["intro_run"].format(name=name), "name_label": W["name_label"],
            "steer_placeholder": W["steer_placeholder"], "start": True, "start_label": W["start_label"],
            "start_tip": W["start_tip"], "add": W["add"], "add_tip": W["add_tip"], "add_start": W["add_start"],
            "add_start_tip": W["add_start_tip"], "added": W["added"], "added_started": W["added_started"],
            "cancel": W["cancel"], "cancel_tip": W["cancel_tip"], "spending": spending,
            "buy_first": W["buy_first"], "buy": buy, **more}


_state = hub_store._health
STATE_DOWN_TTL_S = hub_store.HEALTH_DOWN_TTL_S


def store_state(force: bool = False) -> dict:
    return dict(hub_store.health_state(force)["value"])


def decorate(cat: dict) -> dict:
    """GET /api/markets: every entry gets `store` = words(m) (the entries are the catalogue's per-call copies)."""
    for m in cat.get("markets") or []:
        if isinstance(m, dict) and m.get("id"):
            m["store"] = words(m)
    return cat



LINK_WORDS = {
    "hub_line": "Every market — by category, in collections, shared with you, by popularity — is in the HyperC Market "
                "Store. Deploy one from its page, or paste its link below.",
    "hub_open": "Open the HyperC Market Store ↗",
    "install_title": "Install from a link",
    "install_placeholder": "https://api.hyperc.com/hub/m/community-…",
    "install_button": "Install",
    "install_tip": "Open the claim dialog of the market this link names (and of its version, when the link names one)",
    "install_hint": "Paste a market's page from the HyperC Market Store (…/hub/m/<id>, a version's …/v/<n>, an unlisted "
                    "market's link with its ?k=…), or the market's id.",
    "bad_link": "That is not a HyperC Market Store link — paste the address of a market's page (…/hub/m/<id>) or "
                "its id.",
    "unknown": "HyperC's Market Store doesn't know that market, or this link no longer opens it — ask its publisher "
               "for a new link.",
    "unknown_version": "That version of “{name}” doesn't exist — its newest is v{latest}.",
    "down": "HyperC's Market Store can't be reached right now — try again in a few minutes.",
    "byom": "That is a market of your own — start another business on it from My markets.",
    "line_version": "v{v} of “{name}” — the version this link names.",
    "line_latest": "“{name}” — its newest version{v}.",
    "line_v": " (v{v})",
}
_LINK_PATH = re.compile(r"/m/([a-z0-9][a-z0-9-]{0,119})(?:/v/(\d{1,6}))?/?")


def permalink(market_id: str, version: int | None = None) -> str | None:
    """The market's page in the HyperC Market Store (`<hub>/m/<id>[/v/<n>]`) — None without a public hub address (config.HUB_PUBLIC_URL)."""
    if not config.HUB_PUBLIC_URL or not _CARD_ID.fullmatch(str(market_id or "")):
        return None
    return f"{config.HUB_PUBLIC_URL}/m/{market_id}" + (f"/v/{int(version)}" if _int(version) else "")


def store_url() -> str | None:
    return config.hub_signin(f"{config.HUB_PUBLIC_URL}/store") if config.HUB_PUBLIC_URL else None


def buy_page(market_id: str) -> str | None:
    return config.hub_signin(permalink(market_id))


def origin_of(m: dict | None, version: int | None, now: float | None = None) -> dict | None:
    if not isinstance(m, dict) or not m.get("id") or _is_byom(m):
        return None
    pub = m.get("publisher") if isinstance(m.get("publisher"), dict) else {}
    uname = str(pub.get("username") or "").lstrip("@")
    if not _USERNAME.fullmatch(uname):
        own = str(m.get("owner") or "").lstrip("@")
        uname = own if _USERNAME.fullmatch(own) else ""
    return {"market_id": m["id"], "version": _int(version), "publisher": uname or None,
            "permalink": permalink(m["id"], _int(version)), "claimed_at": time.time() if now is None else now}


def parse_link(text: Any) -> dict:
    from urllib.parse import parse_qs, urlsplit
    t = str(text or "").strip()
    if _CARD_ID.fullmatch(t):
        return {"market_id": t, "version": None, "k": None}
    u = urlsplit(t)
    q = parse_qs(u.query)
    frag = urlsplit(u.fragment) if u.fragment else None
    if frag is not None and frag.path.rstrip("/") == "/store":
        q = {**q, **parse_qs(frag.query)}
        mid, ver = (q.get("m") or [""])[0], (q.get("v") or q.get("version") or [""])[0]
    else:
        m = _LINK_PATH.search(u.path or "") if u.scheme in ("http", "https") else None
        if not m or not u.path.endswith(m.group(0)):
            raise ValueError(LINK_WORDS["bad_link"])
        mid, ver = m.group(1), m.group(2) or (q.get("v") or q.get("version") or [""])[0]
    k = (q.get("k") or [""])[0] or None
    if not _CARD_ID.fullmatch(mid or "") or (ver and not str(ver).isdigit()) or (k and not LINK_KEY.fullmatch(k)):
        raise ValueError(LINK_WORDS["bad_link"])
    return {"market_id": mid, "version": int(ver) if ver else None, "k": k}


def resolve(market_id: str, version: int | None = None, link_key: str | None = None) -> dict:
    if market_id.startswith("byom-"):
        raise HTTPException(422, LINK_WORDS["byom"])
    try:
        m = fresh_entry(market_id, link_key) if (link_key or hub_store.key()) else None
    except hub_store.HubDown:
        m = None if link_key else markets.get(market_id, snapshot=False)
        if m is None:
            raise HTTPException(503, LINK_WORDS["down"]) from None
    if m is None and not link_key:
        m = markets.get(market_id, snapshot=False)
    if m is None:
        raise HTTPException(404, LINK_WORDS["unknown"])
    name = m.get("name") or market_id
    latest = _int(m.get("version"))
    if version is not None and (version < 1 or (latest is not None and version > latest)):
        raise HTTPException(422, LINK_WORDS["unknown_version"].format(name=name, latest=latest or 1))
    if version is not None and latest is None:
        version = None
    m = dict(m)
    m["claimed_by_me"] = [r["id"] for r in db.q("SELECT id FROM businesses WHERE market_id=? ORDER BY "
                                                 "status='archived', created_at", (market_id,))]
    m["store"] = words(m)
    from . import market_buy
    m["claim"] = claim_view(m, market_buy.claim_buy(m, link_key))
    line = (LINK_WORDS["line_version"].format(v=version, name=name) if version is not None and version != latest
            else LINK_WORDS["line_latest"].format(name=name, v=LINK_WORDS["line_v"].format(v=latest) if latest else ""))
    return {"market": m, "version": version, "k": link_key, "line": line}



def _clean_entry(m: dict) -> dict:
    """A catalogue entry as kept: without this install's decorations, its long texts clipped."""
    out = {k: v for k, v in m.items() if k not in ("claimed_by_me", "snapshot", "store")}
    for k in ("long", "description_template"):
        if isinstance(out.get(k), str) and len(out[k]) > ENTRY_TEXT_MAX:
            out[k] = out[k][:ENTRY_TEXT_MAX]
    return out


def _bid(b: Any) -> str | None:
    return b.get("id") if isinstance(b, dict) else b


def snapshot(b: Any) -> dict | None:
    """The business's market_installs row (`b`: the business or its id), its `entry` decoded — None without one."""
    bid = _bid(b)
    row = db.q1("SELECT * FROM market_installs WHERE business_id=?", (bid,)) if bid else None
    if row:
        row["entry"] = db.jload(row["entry"], {}) or {}
    return row


def installed_version(b: Any) -> int | None:
    """The market version the business installed (None: unversioned — a registry market, an older hub)."""
    row = snapshot(b)
    return _int(row["version"]) if row else None


def snapshot_of_market(market_id: str) -> dict | None:
    """The newest business's copy of `market_id` as a catalogue entry, marked `snapshot: {installed_at, version, business_id}` (markets.get's fallback) — None when no business kept one."""
    row = db.q1("SELECT * FROM market_installs WHERE market_id=? ORDER BY installed_at DESC LIMIT 1", (market_id,))
    if not row:
        return None
    entry = db.jload(row["entry"], {}) or {}
    if not isinstance(entry, dict) or entry.get("id") != market_id:
        return None
    entry["snapshot"] = {"installed_at": row["installed_at"], "version": row["version"],
                         "business_id": row["business_id"]}
    return entry


def record_install(b: Any, market: dict | None, version: int | None, *, pack_version: int | None = None,
                   pack_sha: str | None = None, copy_from: str | None = None, source: str = "claim",
                   kit_source: str | None = None, only_if_missing: bool = False,
                   link_key: str | None = None) -> dict | None:
    bid = _bid(b)
    if not bid or not isinstance(market, dict) or not market.get("id"):
        return None
    entry, ver = _clean_entry(market), _int(version)
    src = snapshot(copy_from) if copy_from else None
    if src and src["market_id"] == market["id"] and src["entry"]:
        entry, ver = src["entry"], ver if ver is not None else _int(src["version"])
        pack_version = pack_version if pack_version is not None else src["pack_version"]
        pack_sha = pack_sha or src["pack_sha"]
        source = "clone" if source == "claim" else source
    now = time.time()
    with db._write_lock:
        old = db.q1("SELECT pack_version, pack_sha, kit_source FROM market_installs WHERE business_id=?", (bid,))
        if old and only_if_missing:
            return None
        row = {"market_id": market["id"], "version": ver, "entry": db.jdump(entry), "installed_at": now,
               "pack_version": pack_version if pack_version is not None else (old or {}).get("pack_version"),
               "pack_sha": pack_sha or (old or {}).get("pack_sha"), "source": source,
               "kit_source": kit_source or (old or {}).get("kit_source")}
        if old:
            db.update("market_installs", "business_id", bid, row)
        else:
            db.insert("market_installs", {"business_id": bid, **row})
    queue_claim(entry, link_key)
    if source == "claim" and ver is not None and is_community(entry) and isinstance(entry.get("pack"), dict) \
            and not row["pack_version"]:
        from . import pack_install
        pack_install.queue(bid, entry["id"], ver, "claim")
    return snapshot(bid)


def forget_pack(b: Any) -> None:
    """The business holds no data pack (a clone made without its data: data/ was not copied) — the pack its source had is downloaded again for it (wave 2: pack_install, purpose clone)."""
    bid = _bid(b)
    if bid:
        row = snapshot(bid)
        db.x("UPDATE market_installs SET pack_version=NULL, pack_sha=NULL WHERE business_id=?", (bid,))
        if row and _int(row.get("pack_version")) is not None and is_community(row.get("entry") or
                                                                          {"id": row["market_id"]}):
            from . import pack_install
            pack_install.queue(bid, row["market_id"], _int(row["pack_version"]), "clone")


def kit_awaited(row: dict | None, m: dict | None) -> bool:
    return bool(row and row.get("kit_source") == "unreachable" and is_community(m or {"id": row.get("market_id")}))


def kit_installed(b: Any, version: int | None, kit_source: str) -> None:
    """The awaited kit came (`hub`: the version /kit answered is recorded) or will not come (`refused`)."""
    bid = _bid(b)
    if not bid:
        return
    fields: dict[str, Any] = {"kit_source": kit_source}
    if _int(version) is not None:
        fields["version"] = _int(version)
    db.update("market_installs", "business_id", bid, fields)


def _presumed_version(row: dict | None, m: dict | None) -> int | None:
    if not row:
        return None
    v = _int(row.get("version"))
    if v is not None:
        return v
    if row.get("kit_source") != "unreachable" and is_community(m) and _int((m or {}).get("version")):
        return 1
    return None


def clone_version(src: Any, market: dict | None) -> int | None:
    """The market version a clone of `src` installs (its source's: `?version=` on /kit) — None: the latest."""
    return _presumed_version(snapshot(src), market)


def record_card_ids(rows: Any) -> int:
    by_sub = {r["id"]: r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("id"), str)
              and isinstance(r.get("card_id"), str) and _CARD_ID.fullmatch(r["card_id"])} if isinstance(rows, list) \
        else {}
    n = 0
    if not by_sub:
        return 0
    for b in db.businesses(include_archived=True):
        pub = b["meta"].get("publication")
        row = by_sub.get(pub.get("id")) if isinstance(pub, dict) else None
        if not row:
            continue
        new = {**pub, "card_id": row["card_id"],
               **({"status": row["status"]} if isinstance(row.get("status"), str) else {}),
               **({"version": row["version"]} if _int(row.get("version")) else {})}
        if new != pub:
            db.merge_meta(b["id"], publication=new)
            n += 1
    return n


def kit_refresh_silent(m: dict | None) -> bool:
    return is_registry(m)



def _needs_claim(m: dict) -> bool:
    return is_community(m) and not _is_byom(m)


def queue_claim(m: dict | None, link_key: str | None = None) -> None:
    if not m or not _needs_claim(m):
        return
    now = time.time()
    db.x("INSERT OR IGNORE INTO store_claims(market_id, status, tries, next_at, created_at, updated_at) "
         "VALUES (?, 'pending', 0, ?, ?, ?)", (m["id"], now, now, now))
    if link_key and LINK_KEY.fullmatch(link_key):
        db.x("UPDATE store_claims SET link_key=? WHERE market_id=? AND status='pending'", (link_key, m["id"]))
    wake()


def pending_link_key(market_id: str) -> str | None:
    row = db.q1("SELECT link_key FROM store_claims WHERE market_id=? AND status='pending'", (market_id,))
    k = (row or {}).get("link_key")
    return k if isinstance(k, str) and LINK_KEY.fullmatch(k) else None


def _retry(row: dict, note: str, now: float) -> None:
    tries = int(row.get("tries") or 0) + 1
    db.update("store_claims", "market_id", row["market_id"],
              {"tries": tries, "note": note[:120], "next_at": now + RETRY_S[min(tries, len(RETRY_S)) - 1],
               "updated_at": now})


def _settle(row: dict, status: str, note: str, now: float, purchase_id: str | None = None) -> None:
    db.update("store_claims", "market_id", row["market_id"],
              {"status": status, "tries": int(row.get("tries") or 0) + 1, "note": note[:120], "next_at": None,
               "updated_at": now, "link_key": None, **({"purchase_id": purchase_id[:80]} if purchase_id else {})})


def send_claims(limit: int = 10, now: float | None = None) -> int:
    now = time.time() if now is None else now
    rows = db.q("SELECT * FROM store_claims WHERE status='pending' AND (next_at IS NULL OR next_at<=?) "
                "ORDER BY created_at LIMIT ?", (now, limit))
    if not rows or not hub_store.key() or not hub_store.store_available():
        return 0
    sent = 0
    for row in rows:
        mid = row["market_id"]
        k = row.get("link_key") or None
        try:
            m = _entry_now(mid, k) if k else _entry_now(mid)
            if m is None:
                _retry(row, "another market answered", now)
                continue
            if price_of(m) and not entitlement(m)["entitled"]:
                _settle(row, "needs_purchase", "priced, not bought", now)
                continue
            sent += 1
            r = hub_store.call("POST", f"/v1/markets/{quote(mid, safe='')}/purchase",
                               json={"claim_only": True, **({"k": k} if k else {})},
                               params={"k": k} if k else None, timeout=20)
            p = hub_store.json_of(r).get("purchase") or {}
            st = str(p.get("status") or "")
            if st in ("free", "paid"):
                _settle(row, "recorded", st, now, purchase_id=str(p.get("id") or "") or None)
            else:
                _settle(row, "needs_purchase", st or "no status", now, purchase_id=str(p.get("id") or "") or None)
        except hub_store.HubError as e:
            if e.code == "already_entitled":
                _settle(row, "recorded", "already_entitled", now)
            elif e.code == "needs_purchase":
                det = (e.data or {}).get("detail") if isinstance(e.data, dict) else None
                price = price_of({"price": det.get("price")}) if isinstance(det, dict) else None
                _settle(row, "needs_purchase", f"priced now ({price_words(price)}), not bought" if price else
                        "priced now, not bought", now)
            elif e.code in ("sales_not_open", "payments_unavailable"):
                _settle(row, "needs_purchase", e.code, now)
            elif e.code in ("purchase_in_progress", "too_many_purchases") or e.status in (401, 408, 429):
                _retry(row, e.code or str(e.status), now)
            elif e.status in (403, 404, 409, 410, 422):
                _settle(row, "refused", e.code or str(e.status), now)
            else:
                _retry(row, e.code or str(e.status), now)
        except hub_store.HubDown as e:
            _retry(row, f"down: {str(e)[:80]}", now)
    return sent


def backfill() -> int:
    n = 0
    for r in db.q("SELECT b.id, b.market_id FROM businesses b LEFT JOIN market_installs i ON i.business_id=b.id "
                  "WHERE i.business_id IS NULL"):
        m = markets.get(r["market_id"], snapshot=False)
        if m is not None and record_install(r["id"], m, _int(m.get("version")), source="backfill",
                                            only_if_missing=True):
            n += 1
    return n


def pin_unversioned() -> int:
    n = 0
    for r in db.q("SELECT * FROM market_installs WHERE version IS NULL AND COALESCE(kit_source, '')!='unreachable' "
                  "AND market_id LIKE 'community-%'"):
        m = markets.get(r["market_id"], snapshot=False)
        if m is not None and _presumed_version(r, m) == 1:
            db.x("UPDATE market_installs SET version=1 WHERE business_id=? AND version IS NULL", (r["business_id"],))
            n += 1
    return n


def repair_kits(limit: int = KIT_REPAIRS_PER_PASS) -> int:
    from . import orchestrator
    n = 0
    for r in db.q("SELECT i.business_id FROM market_installs i JOIN businesses b ON b.id=i.business_id "
                  "WHERE i.kit_source='unreachable' AND b.status!='archived' AND (i.market_id LIKE 'community-%' "
                  "OR json_extract(CASE WHEN json_valid(i.entry) THEN i.entry END, '$.group')='community') "
                  "ORDER BY i.installed_at LIMIT ?", (limit,)):
        b = db.business(r["business_id"])
        if not b:
            continue
        orchestrator.refresh_kit(b)
        if not kit_awaited(snapshot(b), markets.get(b["market_id"])):
            n += 1
    return n


_pass_lock = threading.Lock()
_bg: dict[str, Any] = {"thread": None, "last": 0.0, "woken": False}


def wake() -> None:
    """A claim was queued: the next tick starts a pass (when the store pass is on)."""
    _bg["woken"] = True


def _enabled() -> bool:
    return os.environ.get("HCB_STORE", "on").strip().lower() != "off"


def run_pass() -> dict:
    """One store pass: the back-fill, then the claims due; then wave 2's part — the update check every 6 hours, the merges' next steps and the data packs due (market_updates.run_pass)."""
    from . import market_updates
    with _pass_lock:
        out = {"backfilled": backfill(), "pinned": pin_unversioned(), "kits": repair_kits(), "sent": send_claims()}
        try:
            out["updates"] = market_updates.run_pass()
        except Exception as e:
            events.emit("error", f"store pass (updates) failed: {type(e).__name__}: {str(e)[:300]}")
        return out


def _pass_guarded() -> None:
    try:
        run_pass()
    except Exception as e:
        events.emit("error", f"store pass failed: {type(e).__name__}: {str(e)[:300]}")


def tick() -> None:
    """ops.tick: a store pass in a background thread at most every PASS_S (sooner after a claim) — never in the supervisor's own thread (the hub may be slow)."""
    if not _enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    now = time.time()
    if not _bg["woken"] and now - _bg["last"] < PASS_S:
        return
    _bg.update(last=now, woken=False)
    _bg["thread"] = threading.Thread(target=_pass_guarded, daemon=True, name="store-pass")
    _bg["thread"].start()



class ImageUnavailable(Exception):
    """The hub could not give a usable image now (down, too big, not the image the catalogue names)."""


def _kind(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _sha_ok(data: bytes, sha: str) -> bool:
    digest = hashlib.sha256(data).hexdigest()
    return digest == sha if len(sha) == 64 else digest.startswith(sha)


def _trim(keep: str) -> None:
    """The cache stays under IMAGE_CACHE_MAX: the least recently served images go first (never `keep`)."""
    try:
        files = [(p.stat().st_mtime, p.stat().st_size, p) for p in IMAGE_DIR.iterdir()
                 if p.is_file() and not p.name.startswith(".")]
    except OSError:
        return
    total = sum(s for _, s, _ in files)
    for _, size, p in sorted(files):
        if total <= IMAGE_CACHE_MAX:
            break
        if p.name == keep:
            continue
        try:
            p.unlink()
            total -= size
        except OSError:
            pass


def image(market_id: str) -> tuple[bytes, str]:
    m = markets.get(market_id)
    sha = _image_sha(m) if m else None
    if not sha:
        raise LookupError(market_id)
    path = IMAGE_DIR / sha
    try:
        data = path.read_bytes()
        kind = _kind(data)
        if kind and len(data) <= IMAGE_MAX:
            os.utime(path)
            return data, kind
    except OSError:
        pass
    try:
        r = hub_store.call("GET", f"/v1/markets/{quote(market_id, safe='')}/image", timeout=20, stream=True)
    except (hub_store.HubDown, hub_store.HubError) as e:
        raise ImageUnavailable(str(e)) from None
    buf = bytearray()
    try:
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > IMAGE_MAX:
                raise ImageUnavailable("over 2 MiB")
    except Exception as e:
        raise ImageUnavailable(type(e).__name__) from None
    finally:
        r.close()
    data = bytes(buf)
    kind = _kind(data)
    if not kind or not _sha_ok(data, sha):
        raise ImageUnavailable("not the image the catalogue names")
    try:
        IMAGE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = IMAGE_DIR / f".{sha}.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, path)
        _trim(sha)
    except OSError:
        pass
    return data, kind



def _day(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts else "?"


def _source(b: dict) -> tuple[str, dict | None]:
    row = snapshot(b)
    if markets.get(b["market_id"], snapshot=False) is not None:
        return "live", row
    return ("snapshot" if row and row["entry"] else "missing"), row


def cached_entry(market_id: str) -> dict | None:
    reader = getattr(markets, "cached", None)
    if callable(reader):
        return reader(market_id)
    hit = markets._cache.get("catalog")
    rows = (hit[1] or {}).get("markets") if hit and isinstance(hit[1], dict) else None
    return next((m for m in rows or [] if isinstance(m, dict) and m.get("id") == market_id), None)


def licenses_on() -> bool:
    v = hub_store.features(ask=False).get("licenses")
    return v.strip().lower() not in ("", "off", "0", "false", "no", "none") if isinstance(v, str) else bool(v)


def family_label(m: dict | None, market_id: str) -> str:
    m = m if isinstance(m, dict) else {}
    fam = m.get("family") if isinstance(m.get("family"), dict) else {}
    rid = fam.get("root_id")
    root = rid if isinstance(rid, str) and _CARD_ID.fullmatch(rid) else market_id
    for e in (cached_entry(root), snapshot_of_market(root)):
        if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"].strip():
            return e["name"].strip()
    rv = fam.get("root") if isinstance(fam.get("root"), dict) else {}
    if isinstance(rv.get("name"), str) and rv["name"].strip():
        return rv["name"].strip()
    return str(m.get("name") or market_id) if root == market_id else root


def _license_of(b: dict) -> tuple[str | None, dict | None]:
    if not licenses_on():
        return None, None
    m = cached_entry(b["market_id"])
    return license_of_entry(m), m


def license_of_entry(m: dict | None) -> str | None:
    if not licenses_on() or not m or not is_community(m) or not price_of(m):
        return None
    ent = entitlement(m)
    if ent["entitled"]:
        return "held"
    return None if ent["why"] in ("own", "owner", "sign_in") else "missing"


def license_state(b: dict) -> dict | None:
    st, m = _license_of(b)
    if st != "missing":
        return None
    return {"state": "missing", "line": WORDS["license_missing"].format(family=family_label(m, b["market_id"]))}


def license_view(b: dict) -> dict | None:
    from . import market_buy
    st = license_state(b)
    m = cached_entry(b["market_id"])
    out = {"line": st["line"] if st else None,
           "copies_line": market_buy.copies_line(m) if m else None,
           "buy_more": market_buy.buy_more(m) if m and not st else None}
    return out if any(out.values()) else None


def screen(b: dict) -> dict:
    src, row = _source(b)
    ver = _int(row["version"]) if row else None
    if src == "snapshot":
        line = WORDS["source_snapshot"].format(date=_day(row["installed_at"]), version=f", v{ver}" if ver else "")
    else:
        line = WORDS[f"source_{src}"]
    claim = db.q1("SELECT status FROM store_claims WHERE market_id=?", (b["market_id"],))
    return {"source": src, "line": line, "version": ver, "claim": claim["status"] if claim else None,
            "kit_awaited": kit_awaited(row, markets.get(b["market_id"])), "license": license_state(b)}


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out: list[dict] = []
    lic, lost = _license_of(b)
    since = (b.get("meta") or {}).get("license_missing_at")
    if lic == "missing":
        family = family_label(lost, b["market_id"])
        if apply and not since:
            since = now
            db.merge_meta(b["id"], license_missing_at=now)
            db.notify(b["id"], "info", WORDS["license_missing_notify"].format(family=family, name=b.get("name") or
                                                                              b["id"]))
        out.append({"check": "market_license_missing", "problem": WORDS["license_problem"],
                    "evidence": WORDS["license_evidence"].format(
                        mid=b["market_id"], family=family,
                        since=WORDS["license_since"].format(date=_day(float(since))) if since else ""),
                    "fix": WORDS["license_fix"], "applied": False})
    elif lic == "held" and since and apply:
        db.merge_meta(b["id"], license_missing_at=None)
    src, row = _source(b)
    if src == "snapshot":
        cat = markets.catalog(claims=False).get("source") or "store's"
        ver = _int(row["version"])
        out.append({"check": "market_snapshot", "problem": WORDS["snapshot_problem"],
                    "evidence": WORDS["snapshot_evidence"].format(mid=b["market_id"], catalogue=cat,
                                                                  date=_day(row["installed_at"]),
                                                                  version=f" (v{ver})" if ver else ""),
                    "fix": WORDS["snapshot_fix"], "applied": False})
    if kit_awaited(row, markets.get(b["market_id"])) and now - float(row["installed_at"]) > KIT_LATE_S:
        if apply:
            wake()
        ver = _int(row["version"])
        out.append({"check": "market_kit_missing", "problem": WORDS["kit_problem"],
                    "evidence": WORDS["kit_evidence"].format(mid=b["market_id"], date=_day(row["installed_at"]),
                                                             version=f" (v{ver})" if ver else ""),
                    "fix": WORDS["kit_fix"] if apply else WORDS["kit_fix_report"], "applied": apply})
    claim = db.q1("SELECT * FROM store_claims WHERE market_id=?", (b["market_id"],))
    if claim and claim["status"] == "pending" and now - float(claim["created_at"]) > CLAIM_LATE_S:
        first = db.q1("SELECT id FROM businesses WHERE market_id=? AND status!='archived' ORDER BY created_at "
                      "LIMIT 1", (b["market_id"],))
        if first and first["id"] == b["id"] and hub_store.key() and hub_store.store_available():
            if apply:
                db.update("store_claims", "market_id", claim["market_id"], {"next_at": now, "updated_at": now})
                wake()
            out.append({"check": "market_claim_unrecorded", "problem": WORDS["claim_problem"],
                        "evidence": WORDS["claim_evidence"].format(mid=b["market_id"], date=_day(claim["created_at"]),
                                                                   tries=claim["tries"], note=claim["note"] or "none"),
                        "fix": WORDS["claim_fix"] if apply else WORDS["claim_fix_report"], "applied": apply})
    return out



def register_agent_commands() -> None:
    """No robot commands of its own."""


@router.post("/api/store/link")
def store_link(body: dict = Body(default={})):
    body = body if isinstance(body, dict) else {}
    if body.get("link") is not None:
        try:
            got = parse_link(body.get("link"))
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
    else:
        mid, ver, k = str(body.get("market_id") or ""), body.get("version"), body.get("k") or None
        if isinstance(ver, str) and ver.strip().isdigit():
            ver = int(ver.strip())
        if not _CARD_ID.fullmatch(mid) or (ver is not None and _int(ver) is None) or \
                (k is not None and not (isinstance(k, str) and LINK_KEY.fullmatch(k))):
            raise HTTPException(422, LINK_WORDS["bad_link"])
        got = {"market_id": mid, "version": _int(ver), "k": k}
    return resolve(got["market_id"], got["version"], got["k"])


@router.get("/api/businesses/{bid}/license")
def business_license(bid: str):
    """The business's Market tab: its market's license (license_view — the server's words; `license` None when there is nothing to say)."""
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return {"license": license_view(b)}


@router.get("/api/markets/{mid}/image")
def market_image(mid: str):
    try:
        data, kind = image(mid)
    except LookupError:
        raise HTTPException(404, WORDS["no_image"]) from None
    except ImageUnavailable:
        raise HTTPException(502, WORDS["image_down"]) from None
    return Response(data, media_type=kind, headers=dict(IMAGE_HEADERS))
