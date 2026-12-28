from __future__ import annotations

import re
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events, hub_store

router = APIRouter()

CHECKOUT_HOST = "checkout.stripe.com"
REVIEW_MAX = 1000
REVIEWS_SHOWN = 50
PURCHASES_SHOWN = 6
STUCK_S = 2 * 3600
SCHEME_FILES = ("scheme.json", "research/scheme.json")
SCHEME_TTL = 600
POLL_AFTER_S = (2, 3, 5, 8, 13, 20, 30)
_PID = re.compile(r"[A-Za-z0-9_-]{1,80}")
APP_COPIES_MAX = 10
CLIENT_KEY = re.compile(r"[A-Za-z0-9._:-]{8,80}")

db.register_schema("""
CREATE TABLE IF NOT EXISTS store_purchases (
  id TEXT PRIMARY KEY,
  market_id TEXT NOT NULL,
  status TEXT NOT NULL,
  price_cents INTEGER,
  expires_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL,
  checked_at REAL
);
CREATE TABLE IF NOT EXISTS store_ratings (
  market_id TEXT PRIMARY KEY,
  stars INTEGER NOT NULL,
  review TEXT NOT NULL DEFAULT '',
  show_name INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL
);
""")

WORDS = {
    "agent_buy": ("Buying a market is the member's — it spends their money: only they buy it, in the Market Store. "
                  "Tell them what you found; never buy for them."),
    "agent_poll": "A purchase is the member's — its checkout is theirs to follow, in the Market Store.",
    "agent_rate": "Rating a market is the member's — their name may go on it: ask them to rate it in the Market Store.",
    "unknown": "unknown market",
    "free": "“{name}” is free — claim it.",
    "bought": "“{name}” is yours — claim it now.",
    "pending": "Finish paying in the Stripe tab — this dialog follows the payment and opens the claim when it is paid.",
    "pending_reused": ("Your checkout for “{name}” is still open — finish paying in the Stripe tab; this dialog opens "
                       "the claim when it is paid."),
    "paid": "Payment received — “{name}” is yours. Claim it now.",
    "failed": "The payment did not go through — nothing was charged. You can start again.",
    "expired": "The checkout expired before it was paid — nothing was charged. You can start again.",
    "refunded": "This purchase was refunded.",
    "bad_checkout": "HyperC sent a checkout address the app does not open — nothing was charged; write to "
                    "support@hyperc.com.",
    "started_event": "the member started buying “{name}” ({price}) — the checkout opens in their browser",
    "paid_event": "the member's purchase of “{name}” is paid — it can be claimed",
    "rated": "Thanks — your rating of “{name}” is saved.",
    "unrated": "Your rating of “{name}” is removed.",
    "stars": "Choose 1 to 5 stars.",
    "review_long": "A review is at most 1,000 characters.",
    "show_name": "show_name must be true or false.",
    "stuck_problem": "A market purchase is still pending at HyperC after its checkout closed",
    "stuck_evidence": "purchase {pid} of {mid} started {ago} ago; its checkout closed {closed} ago; HyperC's last answer: "
                      "{status}",
    "stuck_fix": "The app asked HyperC again: {status}.",
    "stuck_fix_report": "The app asks HyperC again at the next review.",
    "guest_buy": "Buying a market is this app's owner's — ask them.",
    "confirm": "Confirm the purchase on HyperC's page (a new tab) — nothing is spent until you do. This dialog follows "
               "it and lets you add “{name}” once it is yours.",
    "confirm_wait": "Waiting for you to confirm the purchase on HyperC's page — nothing is spent until you do.",
    "confirm_expired": "The purchase request expired before it was confirmed — nothing was spent. You can start again.",
    "credits_failed": "The purchase did not go through — nothing was spent. You can start again.",
    "credits_unavailable": "Buying with credits isn't open on HyperC's Market Store yet — pay by card, or buy it on its "
                           "page in the Market Store.",
    "bad_pay": "pay: credits or card",
    "group_price": "Group price (via {group})",
    "group_price_unnamed": "Group price (via one of your groups)",
    "group_lapsed": "It was free for you in “{group}” — {why}, so it has a price now.",
    "group_lapsed_why": "you are no longer a member there, or its price in the group changed",
    "group_lapsed_plain": "It was free for you in one of your groups — {why}, so it has a price now.",
    "credits_event": "the member asked to buy “{name}” for {credits} credits — they confirm it on HyperC's page",
    "copies_unavailable": "Buying more copies of a market isn't open in HyperC's Market Store yet — nothing was sent.",
    "bad_copies": f"copies: a whole number from 1 to {APP_COPIES_MAX}",
    "bad_client_key": "client_key: 8 to 80 letters, digits or . _ : - (the page makes one per order)",
    "copies_credits": "More copies are bought with credits.",
    "copies_confirm": "Confirm on HyperC's page — you'll hold {n} copies.",
    "copies_event": "the member asked to buy {n} more {copies} of “{name}” — they confirm it on HyperC's page",
}

WORDS_UI = {
    "summary": "About this market", "scheme": "How this business makes money", "versions": "Versions",
    "model": "Robot model", "pack": "Data pack", "outcomes": "Buyers' realized results", "ratings": "Ratings",
    "reviews": "Reviews", "purchases": "Your purchases", "businesses": "Your businesses on it",
    "close": "Close", "details": "Details", "details_tip": "Open this market's full card: its versions, data pack, "
    "ratings and reviews",
    "col_step": "Step", "col_party": "Party", "col_side": "Side", "col_what": "What happens",
    "depth": "Its level", "depth_line": "L{level} · {name}", "depth_met": "has it", "depth_missing": "not yet",
    "no_versions": "No versions are published at HyperC for this market.",
    "version_line": "v{v}{day}",
    "version_yours": "your businesses run it",
    "version_newest": "the newest",
    "no_notes": "(no notes)",
    "notes_card": "The card's description (no notes for this version): {text}",
    "copies_line": "You hold {held} copies ({listed} for sale)",
    "buy_more": "Buy another copy in the Market Store ↗",
    "buy_more_tip": "Its page in the HyperC Market Store (a new tab): more copies, copies for sale and the order book",
    "more_order": "Buy more here",
    "more_order_tip": "Buy more copies of it with credits: HyperC's page (a new tab) shows the price of each and asks "
                      "you to confirm — nothing is spent until you do",
    "more_count": "Copies",
    "more_price": "{price} each at most",
    "model_line": "Published with {label}.",
    "model_not_offered": "Published with {label} — not offered on your plan: your Settings robot model is used.",
    "model_none": "The publisher named no robot model: your Settings robot model is used.",
    "pack_line": "{size} — {tables}. Installed with the market; every update's pack too.",
    "pack_none": "No data pack — the robot collects the history itself.",
    "outcomes_line": "{trades} trades: {realized} realized against {predicted} predicted by P34 (from several buyers; "
                     "anonymized).",
    "outcomes_none": "Not enough shared results yet (at least 3 buyers and 10 trades are needed).",
    "rating_market": "This market: {stars}",
    "rating_publisher": "Its publisher @{user}: {stars} over {markets} market{s}",
    "rating_none": "no ratings yet",
    "review_by": "@{user}",
    "review_anon": "a buyer",
    "no_reviews": "No reviews yet.",
    "purchase_paid": "Bought on {day} ({price})",
    "purchase_free": "Claimed on {day} (free)",
    "purchase_pending": "Checkout started {day} — not paid yet",
    "purchase_failed": "Checkout of {day}: not completed — nothing was charged",
    "purchase_expired": "Checkout of {day}: expired — nothing was charged",
    "purchase_refunded": "Refunded (bought {day})",
    "no_purchases": "",
    "business_line": "runs v{v}",
    "business_unversioned": "runs the market as claimed",
    "business_asked": "v{to} is offered — question #{tid}",
    "business_merging": "merging v{to} now",
    "hub_down": "HyperC's Market Store can't be reached right now — these parts show when it answers.",
    "store_down": "HyperC's Market Store can't be reached right now — try again in a minute.",
    "hub_none": "This HyperC hub has no Market Store yet: versions, reviews and purchases are not available.",
    "hub_sign_in": "Log in with a registered P34 account to see the versions, the reviews and your purchases.",
    "buy_title": "Buy “{name}”",
    "buy": "Buy — {price}",
    "buy_tip": "Pay {price} once with Stripe (a new tab opens); the market is then yours to claim",
    "continue": "Continue paying",
    "continue_tip": "Your checkout is still open: finish paying in the Stripe tab",
    "check_now": "I've paid — check now",
    "check_tip": "Ask HyperC whether the payment arrived",
    "start_again": "Start again",
    "open_checkout": "Open the Stripe checkout",
    "cancel": "Cancel",
    "price_line": "{price}, paid once with your card through Stripe (HyperC's checkout, the card details you use for "
                  "your HyperC plan).",
    "includes_head": "What you get",
    "includes_kit": "The robot kit: the publisher's skills, collectors and P34 starting text{version}.",
    "includes_pack": "Its data pack ({size}): the publisher's history, added to your tables as an extra history.",
    "includes_updates": "Every later version: you are asked before each update is merged.",
    "includes_all": "Every business of yours on this market — clones and variants too.",
    "sales_not_open": "Paid markets open soon — buying isn't available yet. You can look at everything else meanwhile.",
    "payments_unavailable": "HyperC can't take payments right now — try again later.",
    "store_none": "This HyperC hub has no Market Store yet — paid markets can't be bought here.",
    "deleted": "Its publisher withdrew this market — it can't be bought any more.",
    "waiting": "Waiting for Stripe to confirm the payment…",
    "popup_blocked": "Your browser blocked the new tab — open the checkout with the link below.",
    "pay_card": "Pay {price} by card",
    "after": "It is yours from then on — add it to Business Builder here: it starts paused until you press Start.",
    "open_confirm": "Open HyperC's confirm page ↗",
    "confirm_tip": "Confirm the purchase on HyperC's page, signed in to your HyperC account (a new tab)",
    "topup": "Add credits ↗",
    "topup_tip": "Your HyperC console's Tokens panel (a new tab): add pay-as-you-go credits",
    "rate_head": "Your rating",
    "rate_help": "1 to 5 stars and, if you like, a short review (at most 1,000 characters). Anonymous unless you show "
                 "your name.",
    "rate_show": "Show my name with the review",
    "rate_save": "Save my rating",
    "rate_remove": "Remove my rating",
    "rate_yours": "You rated it ★{n}.",
    "rate_replaces": "Saving replaces the rating and review you saved before (from another device — not shown here).",
    "rate_own": "You published this market — publishers don't rate their own.",
    "rate_hold": "Rate it once you have claimed or bought it.",
    "rate_placeholder": "What worked, what didn't (no keys, no private numbers)…",
    "star": "{n} star{s}",
}



def member_only(request: Request | None, what: str) -> str:
    c = caller.of(request)
    if c["agent"]:
        raise HTTPException(403, WORDS[f"agent_{what}"])
    if what in ("buy", "poll") and request is not None:
        from . import app_access
        if app_access.viewer(request)["guest"]:
            raise HTTPException(403, WORDS["guest_buy"])
    return c["label"]


def _hub_refusal(e: Exception) -> HTTPException:
    from . import appstore
    if isinstance(e, hub_store.HubError):
        status = e.status if e.status in (401, 402, 403, 404, 409, 410, 413, 422, 429, 503) else 502
        out = {"errors": [appstore.hub_words(e)], "code": e.code or str(e.status)}
        d = e.data.get("detail") if isinstance(e.data, dict) else None
        if e.code == "insufficient_credits" and isinstance(d, dict) and _topup_ok(d.get("topup_url")):
            out["topup"] = {"label": WORDS_UI["topup"], "tip": WORDS_UI["topup_tip"], "url": d["topup_url"]}
        return HTTPException(status, out)
    return HTTPException(503, {"errors": [appstore.hub_words(e)], "code": "unreachable"})


def _plain_https(url: Any) -> Any:
    """urlsplit of an https address without credentials, spaces or quotes (None otherwise)."""
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000 or re.search(r"[\s\"<>\\]", url):
        return None
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError:
        return None
    return None if parts.username or parts.password else parts


def hub_confirm_ok(url: Any) -> bool:
    parts, base = _plain_https(url), _plain_https(config.HUB_PUBLIC_URL)
    if parts is None or base is None or parts.query or parts.fragment:
        return False
    if (parts.hostname or "").lower() != (base.hostname or "").lower() or parts.port != base.port:
        return False
    prefix = base.path.rstrip("/") + "/buy/"
    return parts.path.startswith(prefix) and bool(_PID.fullmatch(parts.path[len(prefix):]))


def checkout_ok(url: Any) -> bool:
    """An address the app opens for a purchase: https on Stripe's own hosts (a card checkout), or the hub's own confirm page of a credits purchase (hub_confirm_ok) — no credentials, nothing else."""
    parts = _plain_https(url)
    if parts is None:
        return False
    host = (parts.hostname or "").lower()
    return host == CHECKOUT_HOST or host.endswith(".stripe.com") or hub_confirm_ok(url)


def _topup_ok(url: Any) -> bool:
    return _plain_https(url) is not None



def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _day(ts: Any) -> str:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 0:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))
    return str(ts) if isinstance(ts, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", ts) else "?"


def _usd(v: Any) -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return "—"
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _stars(r: Any) -> str:
    from . import appstore
    return appstore._stars(r) or WORDS_UI["rating_none"]


def purchase_line(p: dict) -> str | None:
    from . import appstore
    st = p.get("status")
    key = f"purchase_{st}" if f"purchase_{st}" in WORDS_UI else None
    if not key:
        return None
    day = _day(p.get("paid_at") or p.get("created_at"))
    price = appstore.price_words(appstore.price_of({"price": p.get("price")}))
    return WORDS_UI[key].format(day=day, price=price)


def store_state(force: bool = False) -> dict:
    from . import appstore
    return appstore.store_state(force)


def buy_view(m: dict, purchases: list[dict] | None = None, state: dict | None = None) -> dict | None:
    """What Buy does for this viewer (None: nothing to buy — free, or entitled already): {title, price, price_line, includes, sharing, label, tip, enabled, refusal, pending: {id}|None, poll_after}."""
    from . import appstore, outcomes_share, resources
    price = appstore.price_of(m)
    ent = appstore.entitlement(m)
    if not price or ent["entitled"]:
        return None
    state = state if state is not None else store_state()
    name = m.get("name") or m.get("id")
    pw = appstore.price_words(price)
    v = (m.get("viewer") or {}) if isinstance(m.get("viewer"), dict) else {}
    pend = None
    for p in purchases or []:
        if p.get("status") == "pending" and (p.get("expires_at") or 0) > time.time() + 60:
            pend = {"id": p["id"]}
            break
    if pend is None and isinstance(v.get("purchase"), dict) and v["purchase"].get("status") == "pending" \
            and v["purchase"].get("id"):
        pend = {"id": str(v["purchase"]["id"])}
    refusal = None
    if ent["why"] == "sign_in":
        refusal = appstore.NotEntitled("sign_in", m).words()
    elif not state.get("store"):
        refusal = WORDS_UI["store_down"] if state.get("unreachable") else WORDS_UI["store_none"]
    elif m.get("listing") == "deleted":
        refusal = WORDS_UI["deleted"]
    elif not state.get("sales"):
        refusal = WORDS_UI["sales_not_open"]
    elif not state.get("payments"):
        refusal = WORDS_UI["payments_unavailable"]
    pack = m.get("pack") if isinstance(m.get("pack"), dict) else None
    ver = _int(m.get("version"))
    includes = [WORDS_UI["includes_kit"].format(version=f" (version {ver})" if ver else "")]
    if pack and _int(pack.get("bytes")):
        includes.append(WORDS_UI["includes_pack"].format(size=resources.fmt_bytes(pack["bytes"])))
    includes += [WORDS_UI["includes_updates"], WORDS_UI["includes_all"]]
    return {"title": WORDS_UI["buy_title"].format(name=name), "price": pw,
            "price_line": WORDS_UI["price_line"].format(price=pw), "includes_head": WORDS_UI["includes_head"],
            "includes": includes, "sharing": outcomes_share.claim_line(m),
            "label": WORDS_UI["continue"] if pend else WORDS_UI["buy"].format(price=pw),
            "tip": WORDS_UI["continue_tip"] if pend else WORDS_UI["buy_tip"].format(price=pw),
            "enabled": refusal is None, "refusal": refusal, "pending": pend, "poll_after": list(POLL_AFTER_S),
            **group_price_lines(m.get("price"), v),
            "words": {k: WORDS_UI[k] for k in ("check_now", "check_tip", "start_again", "open_checkout", "cancel",
                                               "waiting", "popup_blocked", "continue")}}


_BUY_TEXT = ("title", "price", "credits", "price_line", "note", "includes_head", "after", "wallet", "refusal",
             "waiting", "confirming")


def _group_name(v: Any) -> str | None:
    """A group's name from the hub's `group` ({id, name} or the name) — never an id (`grp_…`) shown as a name."""
    if isinstance(v, dict):
        v = v.get("name")
    if not isinstance(v, str) or _GROUP_ID.fullmatch(v.strip()):
        return None
    return _text(v, 80)


_GROUP_ID = re.compile(r"grp_[A-Za-z0-9]{1,40}")


def _group_name_of(gid: Any) -> str | None:
    if not isinstance(gid, str) or not _GROUP_ID.fullmatch(gid):
        return None
    from . import group_vault
    try:
        gs = group_vault.groups()
    except Exception:
        return None
    return next((g["name"] for g in gs or [] if g.get("id") == gid), None)


def group_price_lines(*blocks: Any) -> dict:
    out: dict[str, str | None] = {"group_line": None, "lapsed_line": None}
    for b in blocks:
        if not isinstance(b, dict):
            continue
        if out["group_line"] is None and "group" in (b.get("price_source"), b.get("source")):
            grp = b.get("group")
            gid = b.get("group_id") or b.get("price_group_id") or (grp.get("id") if isinstance(grp, dict) else grp)
            g = _group_name(grp) or _group_name(b.get("group_name")) or _group_name(b.get("price_group")) or \
                _group_name_of(gid)
            out["group_line"] = WORDS["group_price"].format(group=g) if g else WORDS["group_price_unnamed"]
        lapsed = b.get("group_lapsed")
        if out["lapsed_line"] is None and lapsed:
            if isinstance(lapsed, str) and _text(lapsed, 300):
                out["lapsed_line"] = _text(lapsed, 300)
            else:
                d = lapsed if isinstance(lapsed, dict) else {}
                why = _text(d.get("why"), 200) or WORDS["group_lapsed_why"]
                lg = d.get("group")
                g = _group_name(lg) or _group_name(d.get("group_name")) or \
                    _group_name_of(d.get("group_id") or (lg.get("id") if isinstance(lg, dict) else lg))
                out["lapsed_line"] = WORDS["group_lapsed"].format(group=g, why=why) if g else \
                    WORDS["group_lapsed_plain"].format(why=why)
    return out


def _text(v: Any, n: int = 600) -> str | None:
    return " ".join(v.split())[:n] if isinstance(v, str) and v.strip() else None


def _hub_buy_block(b: Any) -> dict | None:
    if not isinstance(b, dict) or not isinstance(b.get("methods"), list):
        return None
    out: dict[str, Any] = {k: _text(b.get(k)) for k in _BUY_TEXT}
    out["cents"] = _int(b.get("cents"))
    out.update(group_price_lines(b, b.get("price")))
    out["includes"] = [x for x in (_text(i, 300) for i in (b.get("includes") or [])[:8]
                                   if isinstance(b.get("includes"), list)) if x]
    methods = []
    for x in b["methods"][:4]:
        if not isinstance(x, dict) or x.get("kind") not in ("credits", "card") or not _text(x.get("label"), 80):
            continue
        methods.append({"kind": x["kind"], "label": _text(x["label"], 80), "enabled": x.get("enabled") is True,
                        "refusal": _text(x.get("refusal"))})
    if not methods or not out["title"]:
        return None
    out["methods"] = methods
    out["enabled"] = any(x["enabled"] for x in methods)
    pend = b.get("pending") if isinstance(b.get("pending"), dict) else None
    out["pending"] = ({"id": pend["id"], "pay": "credits" if pend.get("pay") == "credits" else "stripe",
                       "confirm_url": pend.get("confirm_url") if hub_confirm_ok(pend.get("confirm_url")) else None}
                      if pend and isinstance(pend.get("id"), str) and _PID.fullmatch(pend["id"]) else None)
    url = b.get("topup_url")
    out["topup"] = {"label": _text(b.get("topup"), 80) or WORDS_UI["topup"], "tip": WORDS_UI["topup_tip"],
                    "url": url} if _topup_ok(url) else None
    return out


def _hub_buy(mid: str, link_key: str | None) -> dict | None:
    """The hub's buy view of `mid` for this account (None: none — free or held, the hub without it, or unreachable)."""
    try:
        data = hub_store.json_of(hub_store.call("GET", f"/v1/lib/markets/{quote(mid, safe='')}", timeout=10,
                                                params={"k": link_key} if link_key else None))
    except (hub_store.HubDown, hub_store.HubError):
        return None
    return _hub_buy_block(data.get("buy"))


def claim_buy(m: dict, link_key: str | None = None) -> dict | None:
    """What the claim dialog offers to buy (appstore.claim_view's `buy`; build.js) — None when there is nothing to buy (a free market, the member's own, one this account holds)."""
    from . import appstore
    if appstore._is_byom(m) or not appstore.price_of(m) or appstore.entitlement(m)["entitled"]:
        return None
    page = appstore.buy_page(m.get("id"))
    link = {"label": appstore.WORDS["buy_at_hub"], "tip": appstore.buy_at_hub_tip(), "url": page} if page \
        else None
    words = {k: WORDS_UI[k] for k in ("waiting", "check_now", "check_tip", "start_again", "open_checkout",
                                      "open_confirm", "confirm_tip", "popup_blocked", "cancel")}
    words["confirm_wait"] = WORDS["confirm_wait"]
    out = _hub_buy(m["id"], link_key) if hub_store.key() and hub_store.has("pricing") else None
    if out is not None:
        lines = group_price_lines(m.get("price"), m.get("viewer"))
        for k, x in lines.items():
            out[k] = out.get(k) or x
        return {**out, "source": "hub", "link": link, "words": words, "poll_after": list(POLL_AFTER_S)}
    v = buy_view(m)
    if v is None:
        return None
    return {"source": "app", "title": v["title"], "price": v["price"], "credits": None, "cents": appstore.price_of(m)[
        "cents"], "price_line": v["price_line"], "note": None, "includes_head": v["includes_head"],
            "includes": v["includes"], "after": WORDS_UI["after"], "wallet": None,
            "methods": [{"kind": "card", "label": WORDS_UI["pay_card"].format(price=v["price"]),
                         "enabled": v["enabled"], "refusal": v["refusal"]}],
            "enabled": v["enabled"], "refusal": v["refusal"],
            "pending": {"id": v["pending"]["id"], "pay": "stripe", "confirm_url": None} if v["pending"] else None,
            "group_line": v.get("group_line"), "lapsed_line": v.get("lapsed_line"),
            "topup": None, "link": link, "words": words, "poll_after": list(POLL_AFTER_S)}


def copies_line(m: dict) -> str | None:
    from . import appstore
    c = appstore.copies_of(m)
    if not c or c["infinite"]:
        return None
    return WORDS_UI["copies_line"].format(held=c["held"], listed=c["listed"])


def unit_cents(m: dict) -> int | None:
    from . import appstore
    p = m.get("price") if isinstance(m.get("price"), dict) else {}
    best = p.get("best") if isinstance(p.get("best"), dict) else {}
    cents = _int(best.get("cents"))
    if cents is not None and cents > 0:
        return cents
    price = appstore.price_of(m)
    return price["cents"] if price else None


def buy_more(m: dict) -> dict | None:
    from . import appstore
    if not appstore.is_community(m) or appstore._is_byom(m) or not appstore.price_of(m):
        return None
    ent = appstore.entitlement(m)
    fam = m.get("family") if isinstance(m.get("family"), dict) else {}
    if not ent["entitled"] or (ent["why"] == "owner" and fam.get("is_root") is not False):
        return None
    c = appstore.copies_of(m)
    if (c and (c["infinite"] or not c["more"])) or not hub_store.has("license_copies"):
        return None
    url = appstore.buy_page(m.get("id"))
    if not url:
        return None
    out: dict[str, Any] = {"label": WORDS_UI["buy_more"], "tip": WORDS_UI["buy_more_tip"], "url": url}
    cents = unit_cents(m)
    if cents and hub_store.has("pricing") and hub_store.has("credit_sales"):
        out["order"] = {"max": APP_COPIES_MAX, "cents": cents,
                        "price": WORDS_UI["more_price"].format(price=appstore.price_words(
                            {"cents": cents, "currency": appstore.price_of(m)["currency"]})),
                        "label": WORDS_UI["more_order"], "tip": WORDS_UI["more_order_tip"],
                        "count": WORDS_UI["more_count"], "open_confirm": WORDS_UI["open_confirm"]}
    return out


def _version_notes(v: dict) -> str:
    d = v.get("description") if isinstance(v.get("description"), dict) else None
    text = str(d.get("text") or "").strip() if d else ""
    if text:
        return WORDS_UI["notes_card"].format(text=text) if d.get("source") == "card_short" else text
    return str(v.get("notes") or "").strip() or WORDS_UI["no_notes"]


def rate_view(m: dict) -> dict | None:
    """Whether this viewer may rate it: {allowed, line, current, …words} — None for a market nobody rates here (not a community market, or an older hub)."""
    from . import appstore
    v = m.get("viewer") if isinstance(m.get("viewer"), dict) else None
    if not v or not appstore.is_community(m):
        return None
    words = {k: WORDS_UI[k] for k in ("rate_head", "rate_help", "rate_show", "rate_save", "rate_remove",
                                      "rate_placeholder")}
    words["stars"] = [WORDS_UI["star"].format(n=n, s="" if n == 1 else "s") for n in range(1, 6)]
    if v.get("owner"):
        return {"allowed": False, "line": WORDS_UI["rate_own"], **words}
    if not (v.get("claimed") or v.get("purchased")):
        return {"allowed": False, "line": WORDS_UI["rate_hold"], **words}
    cur = _int(v.get("rated"))
    mine = db.q1("SELECT * FROM store_ratings WHERE market_id=?", (m["id"],)) if cur else None
    return {"allowed": True, "current": cur, "line": WORDS_UI["rate_yours"].format(n=cur) if cur else "",
            "max": REVIEW_MAX, "review": mine["review"] if mine else "", "show_name": bool(mine and mine["show_name"]),
            "replaces": WORDS_UI["rate_replaces"] if cur and not mine else "", **words}


_scheme_cache: dict[tuple[str, Any], tuple[float, list | None]] = {}
_scheme_lock = threading.Lock()


def scheme_rows(m: dict) -> list[dict] | None:
    """The scheme an entitled viewer's kit carries (validated), as table rows — None when there is none."""
    from . import appstore, markets, scheme
    kit = m.get("kit") if isinstance(m.get("kit"), dict) else {}
    files = [f for f in (kit.get("files") or []) if isinstance(f, str)]
    name = next((f for f in SCHEME_FILES if f in files), None)
    if not name or not appstore.entitlement(m)["entitled"]:
        return None
    key = (m["id"], m.get("version"))
    with _scheme_lock:
        hit = _scheme_cache.get(key)
        if hit and time.time() - hit[0] < SCHEME_TTL:
            return hit[1]
    rows = None
    try:
        import json
        text = markets.kit(m["id"]).get("files", {}).get(name)
        doc = json.loads(text) if isinstance(text, str) else None
        if isinstance(doc, dict) and not scheme.validate(doc):
            rows = []
            for s in doc.get("steps") or []:
                url = s.get("url") if isinstance(s.get("url"), str) and not scheme.url_errors(s["url"], "url") else None
                rows.append({"n": s.get("n"), "party": str(s.get("party") or ""),
                             "side": scheme.SIDE_WORDS.get(s.get("side"), ""), "url": url,
                             "what": str(s.get("what") or "")})
            rows = rows[:30] or None
    except Exception:
        rows = None
    with _scheme_lock:
        _scheme_cache[key] = (time.time(), rows)
    return rows


def _entry(mid: str, *, claims: bool = False, snapshot: bool = True, link_key: str | None = None) -> dict | None:
    from . import appstore, markets
    m = None if link_key else markets.get(mid, claims=claims, snapshot=False)
    if m is None and (hub_store.key() or link_key):
        try:
            if appstore.fresh_entry(mid, link_key) is not None:
                m = markets.get(mid, claims=claims, snapshot=False)
        except hub_store.HubDown:
            m = None
    if m is None and snapshot:
        m = markets.get(mid, claims=claims)
    return m


def _hub_get(path: str) -> Any:
    """GET a store route of the hub — its JSON, or raises HubDown / HubError."""
    r = hub_store.call("GET", path, timeout=12)
    try:
        return r.json()
    except ValueError:
        raise hub_store.HubDown("unreadable answer", maybe_received=True) from None


def depth_view(m: dict) -> dict | None:
    d = m.get("depth")
    if isinstance(d, str):
        try:
            import json
            d = json.loads(d)
        except ValueError:
            d = None
    if not isinstance(d, dict) or not isinstance(d.get("checks"), list):
        return None
    checks = []
    for c in d["checks"][:12]:
        if not isinstance(c, dict) or _int(c.get("level")) is None:
            continue
        checks.append({"level": c["level"], "name": str(c.get("name") or "")[:40], "met": c.get("met") is True,
                       "what": str(c.get("what") or "")[:300],
                       "mark": WORDS_UI["depth_met"] if c.get("met") is True else WORDS_UI["depth_missing"]})
    if not checks:
        return None
    lvl = _int(d.get("level"))
    name = next((c["name"] for c in checks if c["level"] == lvl), "") if lvl is not None else ""
    return {"line": WORDS_UI["depth_line"].format(level=lvl, name=name) if lvl is not None and name else None,
            "checks": sorted(checks, key=lambda c: c["level"])}


def details(mid: str, link_key: str | None = None) -> dict:
    from . import appstore, market_updates, resources, robot_models
    m = _entry(mid, claims=True, link_key=link_key)
    if not m:
        raise HTTPException(404, WORDS["unknown"])
    w = appstore.words(m)
    state = store_state()
    has = appstore._has_store_fields(m)
    hub = {"ok": True, "line": ""}
    vers: list[dict] = []
    reviews: list[dict] = []
    purchases: list[dict] = []
    if has and state.get("store") and hub_store.key():
        try:
            got = _hub_get(f"/v1/markets/{quote(mid, safe='')}/versions")
            vers = [v for v in got if isinstance(v, dict) and _int(v.get("version"))] if isinstance(got, list) else []
            got = _hub_get(f"/v1/markets/{quote(mid, safe='')}/reviews?limit={REVIEWS_SHOWN}")
            reviews = [r for r in (got.get("reviews") if isinstance(got, dict) else None) or [] if isinstance(r, dict)]
            got = _hub_get("/v1/purchases")
            purchases = [p for p in (got.get("purchases") if isinstance(got, dict) else None) or []
                         if isinstance(p, dict) and p.get("market_id") == mid]
        except hub_store.HubDown:
            hub = {"ok": False, "line": WORDS_UI["hub_down"]}
        except hub_store.HubError:
            hub = {"ok": False, "line": WORDS_UI["hub_down"]}
    elif has:
        hub = {"ok": False, "line": WORDS_UI["hub_sign_in"] if not hub_store.key()
               else WORDS_UI["hub_none"] if not state.get("store") and not state.get("unreachable")
               else WORDS_UI["hub_down"]}
    if not hub["ok"]:
        vers, reviews, purchases = [], [], []
    for p in purchases:
        _remember(p)
    mine = market_updates.business_lines(mid)
    yours = {b["version"] for b in mine if b["version"]}
    newest = max((v["version"] for v in vers), default=None)
    version_rows = [{"label": WORDS_UI["version_line"].format(v=v["version"],
                                                              day=f" · {v['approved_at']}" if isinstance(
                                                                  v.get("approved_at"), str) else ""),
                     "notes": _version_notes(v),
                     "tags": [t for t in (WORDS_UI["version_newest"] if v["version"] == newest else None,
                                          WORDS_UI["version_yours"] if v["version"] in yours else None) if t],
                     "model": robot_models.label(v["default_model"]) if isinstance(v.get("default_model"), str)
                     and v["default_model"] else None}
                    for v in sorted(vers, key=lambda x: x["version"], reverse=True)]
    want = str(m.get("default_model") or "")
    if want:
        model = {"line": WORDS_UI["model_line" if robot_models.is_offered(want) else "model_not_offered"].format(
            label=robot_models.label(want)), "offered": robot_models.is_offered(want), "id": want}
    else:
        model = {"line": WORDS_UI["model_none"], "offered": None, "id": None}
    pack = m.get("pack") if isinstance(m.get("pack"), dict) else None
    if pack and _int(pack.get("bytes")):
        rows = pack.get("rows") if isinstance(pack.get("rows"), dict) else {}
        tables = ", ".join(f"{t} ({int(rows[t]):,} rows)" if isinstance(rows.get(t), int) else str(t)
                           for t in (pack.get("tables") or []) if isinstance(t, str)) or "menus, sales, catalog"
        pack_v = {"line": WORDS_UI["pack_line"].format(size=resources.fmt_bytes(pack["bytes"]), tables=tables)}
    else:
        pack_v = {"line": WORDS_UI["pack_none"]} if has else None
    oc = m.get("outcomes") if isinstance(m.get("outcomes"), dict) else None
    if oc and _int(oc.get("trades")):
        outcomes = {"line": WORDS_UI["outcomes_line"].format(trades=f"{oc['trades']:,}",
                                                             realized=_usd(oc.get("realized_usd")),
                                                             predicted=_usd(oc.get("predicted_usd")))}
    else:
        outcomes = {"line": WORDS_UI["outcomes_none"]} if has and appstore.is_community(m) else None
    pub = m.get("publisher") if isinstance(m.get("publisher"), dict) else {}
    uname = pub.get("username") if isinstance(pub.get("username"), str) and appstore._USERNAME.fullmatch(
        pub["username"]) else None
    ratings = {"market": WORDS_UI["rating_market"].format(stars=_stars(m.get("rating"))) if has else None,
               "publisher": WORDS_UI["rating_publisher"].format(
                   user=uname, stars=_stars(pub.get("rating")), markets=_int(pub.get("markets")) or 0,
                   s="" if (_int(pub.get("markets")) or 0) == 1 else "s") if uname else None,
               "reviews": [{"stars": max(1, min(5, _int(r.get("stars")) or 1)), "text": str(r.get("review") or ""),
                            "at": _day(r.get("at")),
                            "by": WORDS_UI["review_by"].format(user=r["by"].lstrip("@"))
                            if isinstance(r.get("by"), str) and appstore._USERNAME.fullmatch(r["by"].lstrip("@"))
                            else WORDS_UI["review_anon"]} for r in reviews[:REVIEWS_SHOWN]] if hub["ok"] else None,
               "none": WORDS_UI["no_reviews"]}
    biz = []
    for b in mine:
        if b["merging"]:
            st = WORDS_UI["business_merging"].format(to=b["merging"])
        elif b["asked"]:
            st = WORDS_UI["business_asked"].format(to=b["asked"]["version"], tid=b["asked"]["task_id"])
        else:
            st = ""
        line = WORDS_UI["business_line"].format(v=b["version"]) if b["version"] else WORDS_UI["business_unversioned"]
        biz.append({"id": b["id"], "name": b["name"], "line": line + (f" · {st}" if st else ""),
                    "href": f"#/b/{b['id']}"})
    return {"id": m["id"], "name": m.get("name") or m["id"], "level": m.get("level") or 0, "badges": m.get("badges")
            or [], "state": " · ".join(x for x in (m.get("state_label") or m.get("state"), m.get("segment")) if x),
            "short": m.get("short") or "", "long": m.get("long") or m.get("short") or "", "store": w,
            "image_url": w.get("image_url"), "claimed_by_me": m.get("claimed_by_me") or [],
            "claimable": m.get("claimable") is not False and w["claim"]["ok"],
            "scheme": scheme_rows(m), "versions": version_rows if has and hub["ok"] else None, "model": model,
            "pack": pack_v, "outcomes": outcomes, "ratings": ratings,
            "purchases": [x for x in (purchase_line(p) for p in purchases[:PURCHASES_SHOWN]) if x],
            "businesses": biz, "buy": buy_view(m, purchases, state), "rate": rate_view(m), "hub": hub,
            "depth": depth_view(m), "buy_more": buy_more(m), "copies_line": copies_line(m),
            "ui": {k: WORDS_UI[k] for k in ("summary", "scheme", "versions", "model", "pack", "outcomes", "ratings",
                                            "reviews", "purchases", "businesses", "close", "col_step", "col_party",
                                            "col_side", "col_what", "no_versions", "depth")}}



def _remember(p: dict) -> None:
    pid = p.get("id")
    if not isinstance(pid, str) or not pid or not isinstance(p.get("market_id"), str):
        return
    now = time.time()
    exp = p.get("expires_at") if isinstance(p.get("expires_at"), (int, float)) else None
    cents = _int((p.get("price") or {}).get("cents")) if isinstance(p.get("price"), dict) else None
    db.x("INSERT INTO store_purchases(id, market_id, status, price_cents, expires_at, created_at, updated_at, checked_at)"
         " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, expires_at=COALESCE("
         "excluded.expires_at, store_purchases.expires_at), price_cents=COALESCE(excluded.price_cents, "
         "store_purchases.price_cents), updated_at=excluded.updated_at, checked_at=excluded.checked_at",
         (pid[:80], p["market_id"][:120], str(p.get("status") or "pending")[:20], cents, exp,
          float(p["created_at"]) if isinstance(p.get("created_at"), (int, float)) else now, now, now))


def review(now: float, apply: bool) -> list[dict]:
    """[{check, problem, evidence, fix, applied}] install-wide: a purchase still pending STUCK_S after its checkout closed (store_purchase_pending) — the fix asks the hub again and records its answer."""
    out = []
    for r in db.q("SELECT * FROM store_purchases WHERE status='pending' AND created_at<? AND COALESCE(expires_at, "
                  "created_at + 3600)<?", (now - STUCK_S, now - 900)):
        status = r["status"]
        applied = False
        if apply and hub_store.key():
            try:
                p = hub_store.json_of(hub_store.call("GET", f"/v1/purchases/{quote(r['id'], safe='')}", timeout=12))
                _remember({**p, "market_id": p.get("market_id") or r["market_id"]})
                status, applied = str(p.get("status") or status), True
            except (hub_store.HubDown, hub_store.HubError) as e:
                status = f"not answered ({type(e).__name__})"
        closed = now - float(r["expires_at"] or (float(r["created_at"]) + 3600))
        out.append({"check": "store_purchase_pending", "problem": WORDS["stuck_problem"],
                    "evidence": WORDS["stuck_evidence"].format(pid=r["id"], mid=r["market_id"],
                                                               ago=_ago(now - float(r["created_at"])),
                                                               closed=_ago(closed), status=r["status"]),
                    "fix": WORDS["stuck_fix"].format(status=status) if applied else WORDS["stuck_fix_report"],
                    "applied": applied})
    return out


def _ago(s: float) -> str:
    s = max(0.0, s)
    return f"{int(s // 3600)} h {int(s % 3600 // 60)} min" if s >= 3600 else f"{int(s // 60)} min"



def register_agent_commands() -> None:
    """No robot commands of its own (buying is the member's)."""


def _link_key(k: str | None) -> str | None:
    from . import appstore
    return k if isinstance(k, str) and appstore.LINK_KEY.fullmatch(k) else None


@router.get("/api/markets/{mid}/details")
def get_details(mid: str, k: str | None = None):
    return details(mid, _link_key(k))


def _purchase_view(p: dict) -> dict:
    """A purchase as the page reads it (never its checkout URL: that goes beside it, only while pending)."""
    return {"id": p.get("id"), "market_id": p.get("market_id"), "status": str(p.get("status") or ""),
            "line": purchase_line(p), "expires_at": p.get("expires_at")}


@router.post("/api/markets/{mid}/purchase")
def post_purchase(mid: str, request: Request, k: str | None = None, body: Any = Body(default=None)):
    """Buy (the member's): the hub's purchase."""
    from . import appstore
    member_only(request, "buy")
    body = body if isinstance(body, dict) else {}
    pay = body.get("pay")
    if pay not in (None, "credits", "card"):
        raise HTTPException(422, {"errors": [WORDS["bad_pay"]]})
    order = _order_of(body, pay)
    k = _link_key(k)
    m = _entry(mid, snapshot=False, link_key=k)
    if not m:
        raise HTTPException(404, WORDS["unknown"])
    name = m.get("name") or mid
    if not hub_store.key():
        raise HTTPException(402, {"errors": [appstore.NotEntitled("sign_in", m).words()], "code": "sign_in"})
    req: dict[str, Any] = {"k": k} if k else {}
    price = appstore.price_of(m)
    shown = body.get("expect_cents")
    shown = shown if isinstance(shown, int) and not isinstance(shown, bool) and shown > 0 else None
    cents = shown if shown is not None else (price["cents"] if price else None)
    priced = hub_store.has("pricing")
    if order:
        unit = shown if shown is not None else unit_cents(m)
        req.update(pay="credits", copies=order["copies"], client_key=order["client_key"],
                   **({"max_unit_cents": unit} if unit else {}))
    elif pay == "credits":
        if not (priced and hub_store.has("credit_sales")):
            raise HTTPException(503, {"errors": [WORDS["credits_unavailable"]], "code": "credits_unavailable"})
        req.update(pay="credits", **({"expect_cents": cents} if cents else {}))
    elif pay == "card" and priced:
        req.update(pay="stripe", **({"expect_cents": cents} if cents else {}))
    try:
        r = hub_store.call("POST", f"/v1/markets/{quote(mid, safe='')}/purchase", json=req,
                           params={"k": k} if k else None, timeout=30)
        p = hub_store.json_of(r).get("purchase") or {}
    except hub_store.HubError as e:
        if e.code == "already_entitled" and not order:
            _fresh(mid)
            return {"ok": True, "status": "entitled", "claim": True, "said": WORDS["bought"].format(name=name)}
        if e.code in ("price_changed", "insufficient_supply"):
            _fresh(mid)
        err = _hub_refusal(e)
        page = appstore.buy_page(mid) if e.code == "copies_on_offer" else None
        if page:
            err.detail["link"] = {"label": appstore.WORDS["buy_at_hub"], "url": page}
        raise err from None
    except hub_store.HubDown as e:
        raise _hub_refusal(e) from None
    if not isinstance(p, dict):
        p = {}
    st = str(p.get("status") or "")
    p = {**p, "market_id": p.get("market_id") or mid}
    _remember(p)
    if st in ("free", "paid"):
        _fresh(mid)
        return {"ok": True, "status": st, "claim": True, "purchase": _purchase_view(p),
                "said": WORDS["free" if st == "free" else "bought"].format(name=name)}
    if st == "confirm":
        url = p.get("confirm_url")
        if not hub_confirm_ok(url):
            events.emit("error", f"the hub sent a confirm address the app does not open for purchase {p.get('id')} "
                                 f"({urlsplit(str(url or '')).hostname or 'none'})")
            raise HTTPException(502, {"errors": [WORDS["bad_checkout"]], "code": "bad_checkout"})
        credits = (p.get("price") or {}).get("credits") if isinstance(p.get("price"), dict) else p.get("credits")
        if not isinstance(credits, (int, float)) or isinstance(credits, bool):
            credits = (cents / 100) if cents else 0
        if order:
            n = order["copies"]
            events.emit("user", WORDS["copies_event"].format(n=n, copies="copy" if n == 1 else "copies", name=name))
            after = _int(_copies_after(p).get("held"))
            return {"ok": True, "status": "confirm", "claim": False, "purchase": _purchase_view(p),
                    "confirm_url": url, "pay": "credits", "copies": n,
                    "said": WORDS["copies_confirm"].format(n=after) if after else WORDS["confirm"].format(name=name)}
        events.emit("user", WORDS["credits_event"].format(name=name, credits=f"{float(credits):,.2f}"))
        return {"ok": True, "status": "confirm", "claim": False, "purchase": _purchase_view(p), "confirm_url": url,
                "pay": "credits", "said": WORDS["confirm"].format(name=name)}
    if st != "pending":
        raise HTTPException(502, {"errors": [appstore.HUB_WORDS["_down"]], "code": st or "no_status"})
    url = p.get("checkout_url")
    if not checkout_ok(url) or hub_confirm_ok(url):
        events.emit("error", f"the hub sent a checkout address the app does not open for purchase {p.get('id')} "
                             f"({urlsplit(str(url or '')).hostname or 'none'})")
        raise HTTPException(502, {"errors": [WORDS["bad_checkout"]], "code": "bad_checkout"})
    events.emit("user", WORDS["started_event"].format(
        name=name, price=appstore.price_words(appstore.price_of(m) or appstore.price_of({"price": p.get("price")}))))
    return {"ok": True, "status": "pending", "claim": False, "purchase": _purchase_view(p),
            "checkout_url": url, "reused": bool(p.get("reused")), "pay": "card",
            "said": WORDS["pending_reused" if p.get("reused") else "pending"].format(name=name)}


def _order_of(body: dict, pay: Any) -> dict | None:
    n, key = body.get("copies"), body.get("client_key")
    if n is None and key is None:
        return None
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= APP_COPIES_MAX:
        raise HTTPException(422, {"errors": [WORDS["bad_copies"]]})
    if not isinstance(key, str) or not CLIENT_KEY.fullmatch(key):
        raise HTTPException(422, {"errors": [WORDS["bad_client_key"]]})
    if pay not in (None, "credits"):
        raise HTTPException(422, {"errors": [WORDS["copies_credits"]]})
    if not hub_store.has("license_copies"):
        raise HTTPException(409, {"code": "copies_unavailable", "errors": [WORDS["copies_unavailable"]]})
    return {"copies": n, "client_key": key}


def _copies_after(p: dict) -> dict:
    o = p.get("order") if isinstance(p.get("order"), dict) else {}
    return o.get("copies_after") if isinstance(o.get("copies_after"), dict) else {}


def _fresh(mid: str) -> None:
    from . import appstore
    try:
        appstore.fresh_entry(mid)
    except hub_store.HubDown:
        pass


@router.get("/api/purchases/{pid}")
def get_purchase(pid: str, request: Request):
    """The purchase's state (the member's page polls it): the hub asks Stripe first."""
    from . import markets
    member_only(request, "poll")
    try:
        p = hub_store.json_of(hub_store.call("GET", f"/v1/purchases/{quote(pid, safe='')}", timeout=20))
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise _hub_refusal(e) from None
    mid = str(p.get("market_id") or "")
    _remember({**p, "market_id": mid})
    m = markets.get(mid) if mid else None
    name = (m or {}).get("name") or mid
    st = str(p.get("status") or "")
    credits = p.get("pay") == "credits"
    out = {"ok": True, "purchase": _purchase_view({**p, "market_id": mid}), "status": st,
           "market_id": mid, "done": st not in ("pending", "confirm"), "entitled": st in ("paid", "free"),
           "pay": "credits" if credits or st == "confirm" else "card"}
    if st in ("paid", "free"):
        _fresh(mid)
        events.emit("user", WORDS["paid_event"].format(name=name))
        out["said"] = WORDS["paid"].format(name=name)
    elif st == "confirm":
        out["said"] = WORDS["confirm_wait"]
        if hub_confirm_ok(p.get("confirm_url")):
            out["confirm_url"] = p["confirm_url"]
    elif st in ("failed", "expired", "refunded"):
        out["said"] = (WORDS["confirm_expired"] if st == "expired" else WORDS["credits_failed"]) \
            if credits and st != "refunded" else WORDS[st]
    else:
        out["said"] = WORDS["pending"]
        if checkout_ok(p.get("checkout_url")) and not hub_confirm_ok(p.get("checkout_url")):
            out["checkout_url"] = p["checkout_url"]
    return out


@router.put("/api/markets/{mid}/rating")
def put_rating(mid: str, request: Request, body: dict = Body(default={})):
    """The member's rating of a market they hold (stars, an optional review, whether their name shows)."""
    from . import markets, secretscan
    member_only(request, "rate")
    body = body if isinstance(body, dict) else {}
    stars, review_text, show = body.get("stars"), body.get("review", ""), body.get("show_name", False)
    errs = []
    if not isinstance(stars, int) or isinstance(stars, bool) or not 1 <= stars <= 5:
        errs.append(WORDS["stars"])
    if review_text is None:
        review_text = ""
    if not isinstance(review_text, str) or len(review_text.strip()) > REVIEW_MAX:
        errs.append(WORDS["review_long"])
    if not isinstance(show, bool):
        errs.append(WORDS["show_name"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    if review_text.strip():
        why = secretscan.refusal(review_text, "review", values=secretscan.own_values())
        if why:
            raise HTTPException(422, {"errors": [why]})
    m = markets.get(mid)
    name = (m or {}).get("name") or mid
    try:
        hub_store.call("PUT", f"/v1/markets/{quote(mid, safe='')}/rating", timeout=15,
                       json={"stars": stars, "review": review_text.strip(), "show_name": show})
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise _hub_refusal(e) from None
    db.x("INSERT INTO store_ratings(market_id, stars, review, show_name, updated_at) VALUES (?,?,?,?,?) ON CONFLICT("
         "market_id) DO UPDATE SET stars=excluded.stars, review=excluded.review, show_name=excluded.show_name, "
         "updated_at=excluded.updated_at", (mid[:120], stars, review_text.strip(), int(show), time.time()))
    _fresh(mid)
    return {"ok": True, "said": WORDS["rated"].format(name=name)}


@router.delete("/api/markets/{mid}/rating")
def delete_rating(mid: str, request: Request):
    from . import markets
    member_only(request, "rate")
    m = markets.get(mid)
    try:
        hub_store.call("DELETE", f"/v1/markets/{quote(mid, safe='')}/rating", timeout=15)
    except (hub_store.HubError, hub_store.HubDown) as e:
        raise _hub_refusal(e) from None
    db.x("DELETE FROM store_ratings WHERE market_id=?", (mid,))
    _fresh(mid)
    return {"ok": True, "said": WORDS["unrated"].format(name=(m or {}).get("name") or mid)}
