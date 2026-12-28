from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from . import autopay, cleanup, db, markets, portfolio, predictions, task_views

router = APIRouter()

WORDS = {
    "title": "Portfolio #{id} is ready — place it",
    "title_cart": "Portfolio #{id}: its cart is ready — pay it",
    "title_check": "Portfolio #{id} may be paid already — check your orders first",
    "why_check": "Do not pay it now. Look at your orders at the market, then answer the question about it.",
    "button_check": "Check first",
    "title_held": "Portfolio #{id} is ready — answer {q} first",
    "badge": "Ready to place",
    "badge_check": "Check first",
    "button": "Place it",
    "button_cart": "Pay the cart",
    "button_held": "Answer and place",
    "tip": "Open portfolio #{id} on the Portfolios tab of “{name}”: its lines, its total cost and how to place it",
    "until": "closes in",
    "until_tip": {"valid_until": "When its menu's prices stop being valid — unplaced, it expires then",
                  "ttl": "When it expires unplaced (Settings → cart lifetime)"},
    "expired": "closing now",
}
LIMIT = 100


def _rows(bid: str | None = None) -> list[dict]:
    """The ready portfolios (proposed, cart ready) of the businesses that are not archived — of one business with `bid` — newest first, at most LIMIT."""
    sql = ("SELECT t.* FROM trades t JOIN businesses b ON b.id=t.business_id WHERE t.status IN ('proposed','cart_ready') "
           "AND COALESCE(b.status, '')!='archived'")
    args: list = []
    if bid:
        sql += " AND t.business_id=?"
        args.append(bid)
    return db.q(sql + " ORDER BY t.id DESC LIMIT ?", [*args, LIMIT])


def _mine(rows: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    from . import member_asks
    asked = member_asks.asked_ids() if rows else set()
    known: dict[str, dict] = {}
    robot: dict[str, set[int]] = {}
    out = []
    for r in rows:
        bid = r["business_id"]
        if bid not in known:
            known[bid] = db.business(bid) or {"id": bid, "name": "", "status": ""}
            robot[bid] = autopay.robot_ready_ids(known[bid])
        if int(r["id"]) not in robot[bid] and int(r["id"]) not in asked:
            out.append(r)
    return out, known


def ready_ids(bid: str | None = None) -> list[int]:
    """The ids of the portfolios ready for the member, ascending (GET /api/portfolios/ready)."""
    return sorted(int(r["id"]) for r in _mine(_rows(bid))[0])


def cards(bid: str | None = None) -> list[dict]:
    rows, known = _mine(_rows(bid))
    if not rows:
        return []
    from . import orchestrator, sizing
    now = time.time()
    ttl = float(cleanup.setting("cart_ttl_hours")) * 3600
    holds = {b: orchestrator.portfolio_holds(known[b]) for b in {r["business_id"] for r in rows}}
    out = []
    for r in rows:
        try:
            out.append(_card(r, known[r["business_id"]], holds[r["business_id"]], now, ttl, sizing))
        except Exception as e:
            from . import events
            events.emit("error", f"portfolio #{r['id']} could not be listed in Tasks: {type(e).__name__}: {str(e)[:200]}",
                        business_id=r["business_id"])
    out.sort(key=lambda c: (bool(c["held_by"]), c["until"] if c["until"] is not None else float("inf"), -c["id"]))
    return out


def _card(r: dict, b: dict, holds: dict[int, list[dict]], now: float, ttl: float, sizing: Any) -> dict:
    from . import portfolio_confidence
    t = portfolio._parse(r)
    tid, bid = int(t["id"]), t["business_id"]
    held_by = [int(q["id"]) for q in holds.get(tid) or []]
    cart = bool(t["status"] == "cart_ready" or t.get("cart_url") or t.get("checkout_url"))
    until, by = cleanup.cart_until(t["created_at"], t.get("meta"), now, ttl)
    try:
        builds = bool(not cart and sizing.builds_carts(b))
    except Exception:
        builds = False
    name = b.get("name") or ""
    m = markets.get(b.get("market_id")) or {} if b.get("market_id") else {}
    src = task_views.source({"business_id": bid, "ref": f"portfolio:{tid}", "list": "", "business_name": name}, b,
                            market_name=m.get("name", ""))
    check = bool(sizing.robot_refused(t))
    why = _sentence(portfolio.ready_words(1, 1 if cart else 0, 1 if held_by else 0, builds=builds))
    left = "" if check or held_by else autopay.left_words(b, t)
    if check:
        title, button, why = WORDS["title_check"].format(id=tid), WORDS["button_check"], WORDS["why_check"]
    elif held_by:
        qs = ", ".join(f"question #{q}" for q in held_by[:3]) + (" …" if len(held_by) > 3 else "")
        title, button = WORDS["title_held"].format(id=tid, q=qs), WORDS["button_held"]
    elif cart:
        title, button = WORDS["title_cart"].format(id=tid), WORDS["button_cart"]
    else:
        title, button = WORDS["title"].format(id=tid), WORDS["button"]
    return {"kind": "portfolio", "id": tid, "key": f"pf:{tid}", "business_id": bid, "business_name": name,
            "title": title, "badge": WORDS["badge_check" if check else "badge"],
            "why": f"{left} {why}".strip(),
            "number_label": f"Portfolio #{tid}", "status": t["status"],
            "status_label": portfolio.status_label(t, bool(held_by)),
            "text": portfolio._text(t, now), "capital": t.get("capital"), "expected_profit": t.get("expected_profit"),
            **portfolio_confidence.compact(t),
            "prediction_notice": predictions.safe_notice(t.get("fit_id")),
            "until": until, "until_by": by, "until_label": WORDS["until"], "until_tip": WORDS["until_tip"][by],
            "until_done": WORDS["expired"], "held_by": held_by,
            "href": f"#/b/{bid}/portfolios?p={tid}", "button": button,
            "tip": WORDS["tip"].format(id=tid, name=name), "source": src}


def _sentence(words: str) -> str:
    w = (words or "").split(" — ", 1)[-1].strip()
    return (w[:1].upper() + w[1:] + ("" if w.endswith(".") else ".")) if w else ""


@router.get("/api/portfolios/ready")
def get_ready(bid: str = "") -> dict:
    """The ids of the portfolios ready for the member (every business, or `bid`'s) — what a hidden page asks every minute to hear a new one (it gets no stream while hidden)."""
    return {"ids": ready_ids(bid or None)}
