from __future__ import annotations

import math
import time
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException

from . import db, ledger, money, portfolio, shadow, position_accounting as pa
from . import projections as pj
from .autopay import NO_MONEY_LABEL, NO_MONEY_SQL, no_money
from .cleanup import parse_ts

router = APIRouter()

NEAR_SHARE = 0.20
OPEN_SHOWN = 40
CLOSED_SHOWN = 5
GROUPS_PAGE = 20
GROUPS_PAGE_MAX = 100
POS_PAGE = 50
POS_PAGE_MAX = 200
TOP_ITEMS = 3
UNSEEN_KEYS = 20
HOLDS_SHOWN = {"held": 6, "unconfirmed": 10, "old": 10}
HOLDS_PAGE_MAX = 200
EPS = 1e-9
INT64_MAX = 2 ** 63 - 1
LIVE_POS = ("open", "pending", "stale")
SOLD = ("settled", "closed")
NOT_PLACED = ("proposed", "cart_ready", "expired", "cancelled", "reverted")
SECTIONS = ("attention", "open", "closed", "other")

_PLACED_SQL = "(t.status IN ('committed','open','cancel_requested','settled','closed') OR " \
              "(t.status='cancelled' AND t.committed_at IS NOT NULL))"
_LIVE_POS_SQL = "SELECT 1 FROM positions p WHERE p.trade_id=t.id AND p.status IN ('open','pending','stale') " \
                "AND p.gone_at IS NULL"
_CONTRA_SQL = f"(t.status IN {NOT_PLACED} AND NOT (t.status='cancelled' AND t.committed_at IS NOT NULL) AND " \
              "EXISTS (SELECT 1 FROM positions p WHERE p.trade_id=t.id))"
LIVE_SQL = f"(t.status IN ('committed','open','cancel_requested') OR ({_CONTRA_SQL} AND EXISTS ({_LIVE_POS_SQL})))"
ENDED_SQL = f"(t.status IN ('settled','closed') OR (t.status='cancelled' AND t.committed_at IS NOT NULL) OR " \
            f"({_CONTRA_SQL} AND NOT EXISTS ({_LIVE_POS_SQL})))"
END_AT_SQL = "COALESCE(t.closed_at, t.settled_at, t.updated_at)"

WORDS_UI = {
    "title": "Positions",
    "sub": "Your positions by the portfolio they were placed in, on a timeline: what is at or near its maturity first, "
           "then what is still open, then what has closed. Each portfolio's positions open on demand. Held items "
           "stay out of new carts until the market shows them gone or you release them.",
    "sub_business": "This business's positions by the portfolio they were placed in, on a timeline: what is at or near "
                    "its maturity first, then what is still open, then what has closed.",
    "filter_label": "Business", "filter_all": "All businesses", "filter_tip": "Show the book of one business",
    "metrics_aria": "The book in figures",
    "info_aria": "How “{label}” is computed: {tip}",
    "unknown": "unknown",
    "sections": {
        "attention": {"label": "At or nearing maturity",
                      "tip": "Open portfolios past their maturity (the unsold units are written off or liquidated; the "
                             "outcome is not reported yet) — the longest past first — then those within the last "
                             "20 % of the time from placing to maturity, the soonest first."},
        "open": {"label": "Open", "tip": "Open portfolios by the time left until they mature, the soonest first; those "
                                         "whose maturity is unknown come last."},
        "closed": {"label": "Recently closed", "tip": "Portfolios that ended — settled, closed, or cancelled after "
                                                      "placing — the newest first."},
        "other": {"label": "Positions not from a portfolio",
                  "tip": "Positions the market or you reported without a portfolio — one card per business and "
                         "source."},
    },
    "more": "Show {n} more", "more_tip": "Load the next portfolios of this section",
    "status": {
        "liquidation": {"label": "Past maturity", "tone": "bad",
                        "tip": "Its maturity has passed and it is still open: what is unsold is written off or "
                               "liquidated as the business description says, and the market has not reported the "
                               "outcome yet."},
        "nearing": {"label": "Nearing maturity", "tone": "warn",
                    "tip": "Less than 20 % of the time from placing to maturity is left."},
        "open": {"label": "Open", "tone": "ok", "tip": "Open, with more than 20 % of its time left."},
        "unknown": {"label": "Open", "tone": "muted",
                    "tip": "Open; its maturity is unknown — the market reports no settlement date for its positions "
                           "and the business description's horizon could not be read."},
        "closed": {"label": "Closed", "tone": "muted", "tip": "Every position closed: the portfolio has ended."},
        "cancelled": {"label": "Cancelled", "tone": "muted",
                      "tip": "Cancelled after it was placed — nothing was sold."},
    },
    "card": {
        "portfolio": "Portfolio #{id}",
        "open_card": "Open its card", "open_card_tip": "Open this portfolio's card on its business's Portfolios tab",
        "business_tip": "Open this business's Positions tab",
        "placed": "Placed {at}", "opened": "First opened {at}", "matures": "Matures {at}", "matured": "Matured {at}",
        "closed": "Closed {at}",
        "time_of": "{elapsed} of {span}", "time_past": "{over} past its {span}", "time_held": "held {elapsed}",
        "time_unknown": "held {elapsed} — maturity unknown",
        "maturity_unknown": "Maturity unknown", "in": "matures in ", "due": "at maturity now",
        "past": "past maturity — waiting for the market's outcome", "ended_early": "ended before its maturity",
        "time": "Time", "time_tip": "Time elapsed from placing to maturity: (now − placed) ÷ (maturity − placed).",
        "volume": "Volume realized",
        "size": "Size", "content": "Content", "pnl": "P&L",
        "realized": "Realized", "unrealized": "Unrealized", "predicted": "Predicted",
        "realized_tip": "What the market reported as realized: for an ended portfolio its realized result as recorded "
                        "when it settled or closed; for an open one the realized P&L of its positions already closed. "
                        "Each market position counts once.",
        "unrealized_tip": "The P&L so far the market reports for its open positions — a mark, not money yet.",
        "vs_label": "{pct} of predicted", "return_label": "{pct} on cost",
        "vs_tip": "Realized ÷ predicted, and realized ÷ its cost.",
        "volume_tip": "Units realized ÷ units placed. A unit counts as realized once its position is settled, closed "
                      "or cancelled at the market — the ledger does not see what an open position has sold so far.",
        "volume_tip_other": "Units of its positions that are settled, closed or cancelled ÷ all their units.",
        "positions": "Show its positions ({n})", "positions_hide": "Hide its positions",
        "positions_tip": "List this card's positions, {page} at a time",
        "no_positions": "No position reported yet", "no_positions_ended": "No position was reported",
        "no_positions_tip": "The positions monitor has not reported any position of it yet: its lines are not seen at "
                            "the market yet.",
        "more_items": "and {n} more",
    },
    "table": {"key": "Key", "status": "Status", "qty": "Qty", "cost": "Cost basis", "pnl": "P&L", "source": "Source",
              "opened": "Opened", "settles": "Settles", "seen": "Last seen", "business": "Business",
              "details": "details", "details_tip": "Show this position's cost, dates and source"},
    "pager": {"range": "{a}–{b} of {n}", "prev": "Previous", "next": "Next",
              "prev_tip": "The previous page of positions", "next_tip": "The next page of positions",
              "unseen": "Lines not seen at the market yet ({n}):", "unseen_more": "and {n} more",
              "loading": "Loading…", "failed": "The positions could not be read just now — try again."},
    "exit": {"prices": "Prices", "hide": "Hide prices",
             "prices_tip": "This position's prices: the list price as a step line, the target, the reference market "
                           "price, the floor and the fills — the exit system's record",
             "list": "list {price}", "target": "target {price}", "changes": "{n} price changes",
             "one_change": "1 price change", "fill": "last sold {qty} at {price}",
             "recent": "Last price changes", "link": "Price changes",
             "link_tip": "The Execute tab: the exit system of this business and every price change",
             "loading": "Loading…", "failed": "The prices could not be read just now — try again."},
    "holds": {"title": "Items held out of new carts",
              "held": "Items you hold",
              "held_sub": "Left out of every new cart until the market shows them gone or you release them.",
              "unconfirmed": "Holds nobody confirmed lately",
              "unconfirmed_sub": "Nothing reported these items for a while. Ask the robot to look again, or release "
                                 "what you no longer hold.",
              "old": "Old orders — still held?",
              "old_sub": "Placed long ago and never seen at the market. They no longer keep anything out of a cart; "
                         "release them once you know.",
              "more": "Show {n} more", "more_tip": "Load the next held items",
              "release": "Release",
              "release_tip": "Stop keeping this item out of new carts — only when you no longer hold it; asks to "
                             "confirm",
              "release_title": "Release the hold?", "release_ok": "Release",
              "release_ok_tip": "Release it — the robot may put this item in the next cart",
              "since": "since {at}", "qty": "qty {q}"},
    "sources": {"title": "Where positions live", "open": "{n} open", "open_business": "open the business",
                "unconfirmed_tip": "This source was not checked lately", "checked_tip": "When this source last reported"},
    "recheck_done": "Robot instructed — watch it in the thinking console.",
}

METRIC_TIPS = {
    "capital": "Σ over the open portfolios (placed and not ended: waiting to be seen at the market, open, or being "
               "cancelled) of what was placed: each placed line's quantity × its unit cost (the portfolio's capital "
               "where no line has a unit cost). “Still at work” leaves out the lines whose positions all closed.",
    "realized": "Σ of the realized P&L: each ended portfolio's realized result as recorded when it settled or closed, "
                "plus the realized P&L of the positions already closed in the open portfolios, plus the realized "
                "P&L of positions not from a portfolio. Each market position counts once. An ended portfolio "
                "without a realized figure is left out and counted below the figure.",
    "unrealized": "Σ of the P&L so far the market reports for the open positions (open portfolios and positions not "
                  "from a portfolio) — the market's mark, not money yet. Positions that report none are left out.",
    "predicted": "Σ of P34's predicted profit of the open portfolios, as recorded for what was placed (scaled down "
                 "pro rata where less than proposed was placed — an estimate). Only P34 fits count: a practice fit, "
                 "the app's local model and the robot's own figure are left out and counted below the figure.",
    "vs": "Σ realized ÷ Σ predicted over the matured portfolios (settled or closed) that have both a realized result "
          "and a P34 prediction — a ratio of sums, so each portfolio weighs by its size, never an average of each "
          "portfolio's own ratio. Below it, both as a return on the same capital: Σ realized ÷ Σ cost and "
          "Σ predicted ÷ Σ cost.",
    "nearing": "Open portfolios at or near maturity: past it (the unsold units are written off or liquidated, the "
               "outcome not reported yet) or within the last 20 % of the time from placing to maturity. Maturity is "
               "the latest settlement date the market reports for a portfolio's positions, else the time it was "
               "placed + the business description's horizon. Below: the capital placed in them.",
    "volume": "Units realized ÷ units placed, per open portfolio, weighted by its cost: Σ (cost × share) ÷ Σ cost. A "
              "unit counts as realized once its position is settled, closed or cancelled at the market — the ledger "
              "does not see what an open position has sold so far. Below: the time elapsed from placing to "
              "maturity, weighted the same way, over the open portfolios whose maturity is known.",
}
TOTALS_TAIL = (" Added up: dollar businesses only; a portfolio paid with a checkout code (no money moved), a demo "
               "business's, one marked not placed and — on a business's tab — a sibling's are listed on their cards "
               "and left out.")
METRICS = {
    "capital": {"label": "Capital committed", "sub": "in {n} open portfolio{s} · {at_work} still at work",
                "none": "no open portfolio"},
    "realized": {"label": "Realized P&L", "sub": "ended {closed} · open portfolios {open}",
                 "sub_other": " · not from a portfolio {other}", "missing": " · {n} ended without a figure",
                 "none": "nothing realized yet"},
    "unrealized": {"label": "Unrealized P&L", "sub": "the market's mark on {n} open position{s}",
                   "none": "no open position reports one"},
    "predicted": {"label": "Predicted, still open", "sub": "{ret} of the capital committed",
                  "apart": " · {n} not from P34 left out", "none": "no P34 prediction open"},
    "vs": {"label": "Realized vs predicted", "sub": "on {n} matured · realized {r} vs predicted {p} of cost",
           "sub_short": "on {n} matured",
           "none": "nothing matured with both figures yet"},
    "nearing": {"label": "At or nearing maturity", "sub": "{capital} committed in them",
                "past": " · {n} past maturity", "none": "none"},
    "volume": {"label": "Volume realized", "sub": "at {time} of the time elapsed", "sub_unknown": "time unknown",
               "none": "no open portfolio"},
}
GROUP_WORDS = {
    "title_trade": "Portfolio #{id}",
    "title_unlinked": "From {source} — not from a portfolio",
    "title_manual": "Reported by you — not from a portfolio",
    "size": "{units} units · {items} item{s}", "size_lines": "{lines} line{s} · {items} item{s}",
    "volume_units": "{done} of {units} units", "volume_lines": "{done} of {lines} lines",
    "positions_n": "{n} position{s} · {open} open",
    "maturity_market": "the latest settlement date the market reports for its positions ({k} of {n} say one)",
    "maturity_horizon": "placed + {words}",
    "maturity_unknown": "unknown — no position reports a settlement date and the description's horizon could not be "
                        "read",
    "maturity_unlinked": "the latest settlement date the market reports for its open positions",
    "writeoff": "At maturity (your description): {text}",
    "by": {"p34": "P34's prediction", "practice": "a P34 practice fit's prediction (not counted in the totals)",
           "local": "the app's local model, not P34 (not counted in the totals)",
           "robot": "the robot's own figure — no P34 fit (not counted in the totals)"},
    "estimated": "an estimate: placed at a lower quantity than proposed, its prediction scaled down pro rata",
    "flags": {
        "no_money": NO_MONEY_LABEL[:1].upper() + NO_MONEY_LABEL[1:],
        "no_money_tip": "The robot paid it with the market's checkout code: no money moved, so it is never in a total.",
        "contradiction": "Marked not placed — the market shows positions of it",
        "contradiction_tip": "Its card asks whether it is placed after all (“It is placed”) or not from it; until then "
                             "it is left out of the totals.",
        "sibling": "A portfolio of “{name}” (same market account)",
        "sibling_tip": "This business's positions are linked to it; its money is that business's, not added up here.",
        "currency": "In {cur} — not added up with the dollar totals",
        "currency_tip": "Only dollar businesses are added up in the figures at the top.",
        "demo": "Demo business — not added up",
        "demo_tip": "A demo business never pays anything; it is left out of the figures at the top.",
        "cancelling": "Being cancelled at the market",
        "cancelling_tip": "A cancellation you asked for is under way through the market's own flow.",
        "unseen": "{n} line{s} not seen at the market yet",
        "unseen_tip": "The positions monitor has not reported these lines yet; they stay held out of new carts.",
        "missing": "{n} missing from the last report",
        "missing_tip": "A complete report no longer listed them; they close if the next one misses them too.",
        "stale": "{n} with no update lately",
        "stale_tip": "Open positions past their settlement date and silent since (cleanup's stale rule).",
        "archived": "Archived business",
        "archived_tip": "The business is archived; its history stays readable.",
    },
    "label": "{open} open portfolio{s} · {near} at or nearing maturity · {held} held",
    "label_none": "No positions",
    "text_none": "Placed portfolios are tracked here, by when they mature; their items stay out of new carts while "
                 "held.",
}
CYCLE_WORDS = {
    "figure": "Frozen {held} of its {cycle} horizon (H)",
    "figure_past": "frozen {held}, {ratio}× its {cycle} horizon (H)",
    "flag": "{state} — {figure}",
    "states": {
        "within": {"label": "Within its horizon H", "tone": "muted",
                   "tip": "How long its capital has been frozen, against the horizon H this business's instrument "
                          "binds ({cycle} — the capital freeze control on the Instrument tab: from the opening "
                          "commitment to the final closeout)."},
        "past": {"label": "Past its horizon H", "tone": "warn",
                 "tip": "Its capital has been frozen longer than the horizon H this business's instrument binds "
                        "({cycle} — the capital freeze control on the Instrument tab). From {k}× H ({limit}) the app "
                        "recommends writing off or liquidating what is left."},
        "write_off": {"label": "Write-off recommended", "tone": "bad",
                      "tip": "Its capital has been frozen {ratio}× the horizon H this business's instrument binds "
                             "({cycle} — the capital freeze control on the Instrument tab), and the market reports no "
                             "settlement date that would close it. A checklist item asks you whether to write off or "
                             "liquidate what is left; the app moves no money."},
    },
    "settled_by_market": " The market settles it itself (its positions report a settlement date), so no write-off is "
                         "recommended.",
    "before_cycle": " It was placed before H was bound, so no write-off is recommended for it.",
}


def _f(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _s(n: float) -> str:
    return "" if int(n) == 1 else "s"


def _utc(ts: float | None) -> str:
    if not ts:
        return ""
    t = time.gmtime(float(ts))
    return f"{t.tm_mday} {time.strftime('%b %H:%M', t)} UTC"


def _num_words(v: float) -> str:
    return f"{int(v):,}" if float(v).is_integer() else f"{v:,.2f}".rstrip("0").rstrip(".")


def _cur(b: dict) -> str:
    """'USD' for a dollar business (projections._usd), else its own currency as the member wrote it."""
    if pj._usd(b):
        return "USD"
    return str((b.get("params") or {}).get("currency") or "").strip()[:12] or "?"


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _in(sql: str, ids: list, extra: tuple = ()) -> list[dict]:
    out: list[dict] = []
    ids = sorted(set(ids), key=str)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        out += db.q(sql.format(marks=",".join("?" * len(part))), (*part, *extra))
    return out


def _window(offset: int, limit: int, most: int) -> tuple[int, int]:
    return max(0, min(INT64_MAX, int(offset))), max(1, min(most, int(limit)))


def _scope_sql(bid: str | None) -> tuple[str, tuple]:
    """A business's book: its portfolios and those its positions are linked to (a sibling's on one market account)."""
    if bid is None:
        return "", ()
    return (" AND (t.business_id=? OR t.id IN (SELECT trade_id FROM positions WHERE business_id=? AND trade_id IS "
            "NOT NULL))"), (bid, bid)


def _prefix(keys: list[str]) -> str | None:
    c = Counter(m.group(1) for k in keys if (m := shadow.T5_KEY.match(str(k))))
    return c.most_common(1)[0][0] if c else None


def _horizon(b: dict, keys: list[str], cache: dict) -> tuple[float | None, str]:
    prefix = _prefix(keys)
    ck = (b["id"], prefix)
    if ck not in cache:
        try:
            h, words, src = pj.horizon(b, None, layer="p34", prefix=prefix)
        except Exception:
            h, words, src = None, "", ""
        cache[ck] = (h if src and h else None, words)
    return cache[ck]


def _maturity(b: dict, keys: list[str], rows: list[dict], placed_at: float | None,
              cache: dict) -> tuple[float | None, str, str]:
    """(maturity ts | None, source market | horizon | '', words for its tip)."""
    known = [x for x in (parse_ts(p.get("settles_at")) for p in rows) if x]
    if known:
        return max(known), "market", GROUP_WORDS["maturity_market"].format(k=len(known), n=len(rows))
    h, words = _horizon(b, keys, cache)
    if h and placed_at:
        return placed_at + h * 3600, "horizon", GROUP_WORDS["maturity_horizon"].format(words=words)
    return None, "", GROUP_WORDS["maturity_unknown"]


def status_of(ended: bool, placed_at: float | None, maturity: float | None, now: float) -> str:
    """closed | liquidation | nearing | open | unknown (open, maturity unknown) — the module's rule."""
    if ended:
        return "closed"
    if maturity is None:
        return "unknown"
    if now >= maturity:
        return "liquidation"
    span = maturity - (placed_at or maturity)
    if span > 0 and maturity - now <= NEAR_SHARE * span:
        return "nearing"
    return "open"


def _time_share(placed_at: float | None, maturity: float | None, at: float) -> float | None:
    if not placed_at or maturity is None or maturity - placed_at <= 0:
        return None
    return min(1.0, max(0.0, (at - placed_at) / (maturity - placed_at)))


def _dur(s: float) -> str:
    s = max(0.0, float(s))
    if s < 3600:
        return f"{max(1, round(s / 60))} min"
    if s < 100 * 3600:
        h = s / 3600
        return f"{h:.1f}".removesuffix(".0") + " h" if h < 10 else f"{round(h)} h"
    d = s / 86400
    return (f"{d:.1f}".removesuffix(".0") if d < 10 else f"{round(d):,}") + " days"


def _time_label(status: str, placed_at: float | None, maturity: float | None, at: float) -> str:
    W = WORDS_UI["card"]
    if not placed_at:
        return ""
    if status == "closed":
        return W["time_held"].format(elapsed=_dur(at - placed_at))
    if maturity is None or maturity <= placed_at:
        return W["time_unknown"].format(elapsed=_dur(at - placed_at))
    span = _dur(maturity - placed_at)
    if at >= maturity:
        return W["time_past"].format(over=_dur(at - maturity), span=span)
    return W["time_of"].format(elapsed=_dur(at - placed_at), span=span)


def _timeline(status: str, placed_at: float | None, maturity: float | None, end_at: float | None, src: str,
              words: str, now: float, b: dict, *, opened: bool = False) -> dict:
    """The card's strip: placed → now → maturity, its words and its tip (`opened`: positions not from a portfolio — the strip starts when the first of them opened)."""
    W = WORDS_UI["card"]
    ended = status == "closed"
    at = end_at if ended else now
    share = _time_share(placed_at, maturity, at)
    if ended:
        right = W["closed"].format(at=_utc(end_at))
    elif maturity is None:
        right = W["maturity_unknown"]
    elif status == "liquidation":
        right = W["matured"].format(at=_utc(maturity))
    else:
        right = W["matures"].format(at=_utc(maturity))
    tip = f"{W['time_tip']} Maturity: {words}."
    wo = " ".join(str((b.get("params") or {}).get("writeoff") or "").split())
    if wo and status in ("liquidation", "nearing"):
        tip += " " + GROUP_WORDS["writeoff"].format(text=wo[:300])
    return {"start": placed_at, "end": maturity, "now": now, "ended_at": end_at if ended else None,
            "share": share, "source": src,
            "left": W["opened" if opened else "placed"].format(at=_utc(placed_at)) if placed_at else "",
            "right": right, "tip": tip, "time_label": _time_label(status, placed_at, maturity, at or now),
            "countdown": maturity if status in ("open", "nearing") and maturity else None,
            "countdown_prefix": W["in"], "countdown_done": W["due"],
            "note": W["past"] if status == "liquidation" else
            (W["ended_early"] if ended and maturity and end_at and end_at < maturity - 3600 else "")}


def cycle_since(bid: str, upto: int | None = None) -> float | None:
    from . import business_change
    at = None
    for r in db.q("SELECT v.h_days, v.created_at FROM instrument_versions v LEFT JOIN business_changes c ON "
                  "c.id=v.change_id WHERE v.business_id=? AND v.id<=? AND (v.change_id IS NULL OR c.id IS NULL OR "
                  "c.status!='cancelled') ORDER BY v.id DESC", (bid, upto if upto is not None else 2 ** 62)):
        if not r["h_days"] or float(r["h_days"]) <= 0:
            break
        at = float(r["created_at"])
    return at


def set_cycle(b: dict) -> dict | None:
    from . import instrument
    try:
        cur = instrument.sensed_version(b["id"])
        h = float(cur.get("h_days") or 0) if cur else 0.0
        if h <= 0:
            return None
        since = cycle_since(b["id"], upto=cur["id"])
        k = float(instrument.WRITE_OFF_K)
    except Exception:
        return None
    if since is None:
        return None
    s = h * 86400.0
    return {"seconds": s, "words": instrument.human(s), "since": since, "k": k, "limit_s": s * k}


def cycle_sense(cyc: dict | None, placed_at: float | None, now: float, *, settles: bool) -> dict | None:
    from . import instrument
    if not cyc or not placed_at:
        return None
    held = max(0.0, float(now) - float(placed_at))
    s = float(cyc["seconds"])
    ratio = held / s
    past = held > s
    due = held > cyc["limit_s"]
    eligible = not settles and float(placed_at) > float(cyc["since"])
    state = "write_off" if due and eligible else "past" if past else "within"
    W = CYCLE_WORDS
    S = W["states"][state]
    r = f"{ratio:.1f}"
    figure = (W["figure_past"] if past else W["figure"]).format(held=instrument.human(held), cycle=cyc["words"],
                                                                 ratio=r)
    tip = S["tip"].format(cycle=cyc["words"], k=_num_words(cyc["k"]), limit=instrument.human(cyc["limit_s"]), ratio=r)
    if due and not eligible:
        tip += W["settled_by_market"] if settles else W["before_cycle"]
    return {"state": state, "write_off": state == "write_off", "held_s": held, "cycle_s": s, "ratio": ratio,
            "label": S["label"], "tone": S["tone"], "figure": figure, "tip": tip,
            "flag": W["flag"].format(state=S["label"], figure=figure) if past else figure}


def _cycle(b: dict, cache: dict) -> dict | None:
    ck = ("cycle", b["id"])
    if ck not in cache:
        cache[ck] = set_cycle(b)
    return cache[ck]


def _fits(fit_ids: list) -> dict[str, dict]:
    ids = [f for f in fit_ids if f]
    if not ids:
        return {}
    return {r["id"]: {"engine": r["engine"] or "", "practice": r["engine"] == shadow.MOCK_ENGINE
                      or r["pmock"] in (1, True, "true")}
            for r in _in("SELECT id, engine, CASE WHEN json_valid(params) THEN json_extract(params, '$.mock') END pmock "
                         "FROM fits WHERE id IN ({marks})", ids)}


def _by(t: dict, fits: dict) -> str:
    if not t.get("fit_id"):
        return "robot"
    f = fits.get(t["fit_id"]) or {}
    if f.get("engine") == shadow.LOCAL_ENGINE:
        return "local"
    return "practice" if f.get("practice") else "p34"


def _units(f: dict) -> dict:
    """Units placed and realized (a line closed: all its units; a line still open: its done positions' quantity, at most the line's), by lines when a line has no quantity."""
    lines = f["lines"]
    qty: dict[str, float] = {}
    state: dict[str, str] = {}
    whole = True
    for ln in lines:
        q = _f(ln.get("qty"))
        if q is None or q < 0:
            whole = False
            q = 0.0
        qty[ln["key"]] = qty.get(ln["key"], 0.0) + q
        state[ln["key"]] = ln["state"]
    if not whole or not lines:
        n = len(lines)
        return {"basis": "lines", "units": float(n), "done": float(f["closed"]), "lines": n, "closed": f["closed"],
                "share": (f["closed"] / n) if n else None}
    done = 0.0
    for k, q in qty.items():
        if state[k] == "closed":
            done += q
        elif state[k] == "open":
            d = sum(_f(p.get("qty")) or 0.0 for p in f["by_key"].get(k, []) if money._done_pos(p))
            done += min(q, max(0.0, d))
    units = sum(qty.values())
    return {"basis": "units", "units": units, "done": done, "lines": len(lines), "closed": f["closed"],
            "share": done / units if units > EPS else None}


def _content(lines: list[dict], f_lines: list[dict]) -> dict:
    """The distinct items and the TOP_ITEMS largest lines by cost."""
    rows = [{"key": str(fl["key"]), "title": str(ln.get("title") or "").strip()[:80] or str(fl["key"]),
             "qty": _f(fl.get("qty")), "cost": fl["cost"]} for ln, fl in zip(lines, f_lines)]
    keys = list(dict.fromkeys(r["key"] for r in rows))
    top = sorted(rows, key=lambda r: -(r["cost"] or 0.0))[:TOP_ITEMS]
    more = max(0, len(keys) - len({r["key"] for r in top}))
    return {"items": len(keys), "top": top,
            "more": WORDS_UI["card"]["more_items"].format(n=f"{more:,}") if more else ""}


def _flags(t: dict, b: dict, f: dict, *, scope_bid: str | None, contradiction: bool, nomoney: bool) -> list[dict]:
    G = GROUP_WORDS["flags"]
    out = []
    if nomoney:
        out.append({"id": "no_money", "label": G["no_money"], "tip": G["no_money_tip"], "tone": "muted"})
    if contradiction:
        out.append({"id": "contradiction", "label": G["contradiction"], "tip": G["contradiction_tip"], "tone": "warn"})
    if scope_bid and t["business_id"] != scope_bid:
        out.append({"id": "sibling", "label": G["sibling"].format(name=b["name"]), "tip": G["sibling_tip"],
                    "tone": "muted"})
    if _cur(b) != "USD":
        out.append({"id": "currency", "label": G["currency"].format(cur=_cur(b)), "tip": G["currency_tip"],
                    "tone": "muted"})
    if (b.get("meta") or {}).get("demo"):
        out.append({"id": "demo", "label": G["demo"], "tip": G["demo_tip"], "tone": "muted"})
    if b.get("status") == "archived":
        out.append({"id": "archived", "label": G["archived"], "tip": G["archived_tip"], "tone": "muted"})
    if t["status"] == "cancel_requested":
        out.append({"id": "cancelling", "label": G["cancelling"], "tip": G["cancelling_tip"], "tone": "warn"})
    if not f["ended"] and f["unseen"] and f["rows"]:
        out.append({"id": "unseen", "label": G["unseen"].format(n=f"{f['unseen']:,}", s=_s(f["unseen"])),
                    "tip": G["unseen_tip"], "tone": "muted"})
    live = f["live_rows"]
    missing = sum(1 for p in live if money._detail(p).get("missing_since"))
    if missing:
        out.append({"id": "missing", "label": G["missing"].format(n=f"{missing:,}"), "tip": G["missing_tip"],
                    "tone": "warn"})
    stale = sum(1 for p in live if p.get("status") == "stale")
    if stale:
        out.append({"id": "stale", "label": G["stale"].format(n=f"{stale:,}"), "tip": G["stale_tip"], "tone": "warn"})
    return out


def trade_group(t: dict, b: dict, pos: list[dict], now: float, fits: dict, *, scope_bid: str | None = None,
                cache: dict | None = None) -> dict:
    """One portfolio's card: its size, content, volume, time, maturity, status, P&L and flags (the module's rules)."""
    cache = {} if cache is None else cache
    t = portfolio._parse(t)
    f = money.figures(t, pos)
    placed = shadow.trade_placed(t)
    contradiction = not placed
    ended = (t["status"] not in portfolio.LIVE) if placed else not f["live_rows"]
    if contradiction:
        f["ended"] = ended
        f["realized"] = portfolio._realized([p for p in pos if money._done_pos(p)])
        pn = [_f(p.get("pnl_so_far")) for p in f["live_rows"]]
        f["pnl_so_far"] = sum(x for x in pn if x is not None) if any(x is not None for x in pn) else None
    lines = portfolio.placement_lines(t)
    keys = [ln["key"] for ln in f["lines"]]
    placed_at = _f(t.get("committed_at")) or _f(t.get("created_at"))
    end_at = (_f(t.get("closed_at")) or _f(t.get("settled_at")) or _f(t.get("updated_at"))) if ended else None
    if contradiction and ended:
        end_at = max((_f(p.get("updated_at")) or 0.0 for p in pos), default=None) or end_at
    mat, src, mwords = _maturity(b, keys, f["rows"], placed_at, cache)
    status = status_of(ended, placed_at, mat, now)
    status_key = "cancelled" if status == "closed" and t["status"] == "cancelled" else status
    u = _units(f)
    nomoney = no_money(t)
    cyc = cycle_sense(_cycle(b, cache), placed_at, now, settles=src == "market") \
        if placed and not ended and not nomoney else None
    by = _by(t, fits)
    predicted = _f(t.get("expected_profit"))
    realized, unrealized = f["realized"], (None if ended else f["pnl_so_far"])
    cost = f["cost"] if f["lines"] else _f(t.get("capital"))
    sold = t["status"] in SOLD
    vs = realized / predicted if ended and sold and realized is not None and predicted and predicted > EPS else None
    ret = realized / cost if ended and sold and realized is not None and cost and cost > EPS else None
    n_all = len(f["rows"])
    n_live = sum(1 for p in f["rows"] if money._live_pos(p))
    S = WORDS_UI["status"][status_key]
    G = GROUP_WORDS
    by_words = G["by"][by] + ("; " + G["estimated"] if t["meta"].get("expected_estimated") else "")
    counted = (not t.get("duplicate_positions") and not nomoney and not contradiction and _cur(b) == "USD" and not (b.get("meta") or {}).get("demo")
               and not (scope_bid and t["business_id"] != scope_bid))
    flags = _flags(t, b, f, scope_bid=scope_bid, contradiction=contradiction, nomoney=nomoney)
    if t.get("duplicate_positions"):
        flags.append({"id": "duplicate_positions", "label": "Positions counted under another portfolio",
                      "tip": "These market positions were also reported under another portfolio; counted once in the account totals.",
                      "tone": "muted"})
    return {
        "id": f"t:{t['id']}", "kind": "portfolio", "trade_id": t["id"], "business_id": t["business_id"],
        "business_name": b["name"], "business_href": f"#/b/{t['business_id']}/positions",
        "title": G["title_trade"].format(id=t["id"]), "subtitle": str(t.get("title") or "")[:120],
        "href": f"#/b/{t['business_id']}/portfolios?p={t['id']}",
        "portfolio_status": t["status"], "portfolio_status_label": portfolio.status_label(t),
        "status": status, "status_key": status_key, "status_label": S["label"], "status_tip": S["tip"],
        "tone": S["tone"], "ended": ended,
        "placed_at": placed_at, "maturity_at": mat, "maturity_source": src, "maturity_words": mwords,
        "ended_at": end_at, "time_left_s": (mat - now) if mat is not None and not ended else None,
        "time_share": _time_share(placed_at, mat, end_at if ended else now),
        "timeline": _timeline(status, placed_at, mat, end_at, src, mwords, now, b),
        "currency": _cur(b), "cost": cost, "at_work": max(0.0, (cost or 0.0) - f["closed_cost"]) if not ended else 0.0,
        "size": {"units": u["units"] if u["basis"] == "units" else None, "lines": u["lines"],
                 "items": len(set(keys)), "cost": cost,
                 "label": (G["size"].format(units=_num_words(u["units"]), items=f"{len(set(keys)):,}",
                                            s=_s(len(set(keys))))
                           if u["basis"] == "units" else
                           G["size_lines"].format(lines=f"{u['lines']:,}", s=_s(u["lines"]), items=f"{len(set(keys)):,}"))},
        "content": _content(lines, f["lines"]),
        "volume": {"basis": u["basis"], "share": u["share"], "done": u["done"], "units": u["units"],
                   "label": (G["volume_units"].format(done=_num_words(u["done"]), units=_num_words(u["units"]))
                             if u["basis"] == "units" else
                             G["volume_lines"].format(done=f"{int(u['done']):,}", lines=f"{u['lines']:,}")),
                   "tip": WORDS_UI["card"]["volume_tip"]},
        "pnl": {"realized": realized, "unrealized": unrealized, "predicted": predicted, "by": by,
                "by_words": by_words, "estimated": bool(t["meta"].get("expected_estimated")),
                "vs": vs, "return": ret,
                "realized_known": realized is not None},
        "positions": {"n": n_all, "open": n_live,
                      "label": G["positions_n"].format(n=f"{n_all:,}", s=_s(n_all), open=f"{n_live:,}") if n_all
                      else "",
                      "none": WORDS_UI["card"]["no_positions_ended" if ended else "no_positions"]},
        "flags": flags + ([{"id": "cycle", "label": cyc["flag"], "tip": cyc["tip"], "tone": cyc["tone"],
                            "state": cyc["state"]}] if cyc else []),
        "cycle": cyc,
        "counted": counted, "sold": sold,
    }


def _unlinked_group(bid: str, b: dict, source: str, rows: list[dict], now: float, scope_bid: str | None) -> dict:
    """Positions with no portfolio, of one business and source."""
    G = GROUP_WORDS
    rows = money._dedupe(rows, bid)
    n_all = len(rows)
    n_open = sum(1 for p in rows if money._live_pos(p))
    live = [p for p in rows if money._live_pos(p)]
    done = [p for p in rows if money._done_pos(p)]
    ended = not live
    starts = [x for x in (money._since(p) for p in (live or rows)) if x]
    placed_at = min(starts) if starts else None
    sets = [x for x in (parse_ts(p.get("settles_at")) for p in (live or rows)) if x]
    mat = max(sets) if sets else None
    end_at = max((_f(p.get("updated_at")) or 0.0 for p in rows), default=None) if ended else None
    status = status_of(ended, placed_at, mat, now)
    qs = [_f(p.get("qty")) for p in rows]
    whole = all(q is not None and q >= 0 for q in qs) and bool(rows)
    units = sum(q for q in qs if q) if whole else float(len(rows))
    dn = sum(_f(p.get("qty")) or 0.0 for p in done) if whole else float(len(done))
    costs = [_f(p.get("cost_basis")) for p in rows]
    cost = sum(x for x in costs if x is not None) if any(x is not None for x in costs) else None
    at_work = sum(_f(p.get("cost_basis")) or 0.0 for p in live)
    realized = portfolio._realized(done)
    pnls = [_f(p.get("pnl_so_far")) for p in live]
    unrealized = sum(x for x in pnls if x is not None) if any(x is not None for x in pnls) else None
    S = WORDS_UI["status"][status]
    mwords = G["maturity_unlinked"] if mat else G["maturity_unknown"]
    keys = {str(p.get("key")) for p in rows if p.get("key")}
    flags = []
    F = G["flags"]
    if _cur(b) != "USD":
        flags.append({"id": "currency", "label": F["currency"].format(cur=_cur(b)), "tip": F["currency_tip"],
                      "tone": "muted"})
    missing = sum(1 for p in live if money._detail(p).get("missing_since"))
    if missing:
        flags.append({"id": "missing", "label": F["missing"].format(n=f"{missing:,}"), "tip": F["missing_tip"],
                      "tone": "warn"})
    stale = sum(1 for p in live if p.get("status") == "stale")
    if stale:
        flags.append({"id": "stale", "label": F["stale"].format(n=f"{stale:,}"), "tip": F["stale_tip"],
                      "tone": "warn"})
    title = G["title_manual"] if source == "manual" else G["title_unlinked"].format(source=source or "hcb")
    return {
        "id": f"u:{bid}:{source}", "kind": "unlinked", "trade_id": None, "business_id": bid, "business_name": b["name"],
        "business_href": f"#/b/{bid}/positions", "title": title, "subtitle": "", "href": None, "source": source,
        "portfolio_status": "", "portfolio_status_label": "",
        "status": status, "status_key": status, "status_label": S["label"], "status_tip": S["tip"], "tone": S["tone"],
        "ended": ended, "placed_at": placed_at, "maturity_at": mat, "maturity_source": "market" if mat else "",
        "maturity_words": mwords, "ended_at": end_at, "time_left_s": (mat - now) if mat and not ended else None,
        "time_share": _time_share(placed_at, mat, end_at if ended else now),
        "timeline": _timeline(status, placed_at, mat, end_at, "market" if mat else "", mwords, now, b, opened=True),
        "currency": _cur(b), "cost": cost, "at_work": at_work,
        "size": {"units": units if whole else None, "lines": len(rows), "items": len(keys), "cost": cost,
                 "label": G["size"].format(units=_num_words(units), items=f"{len(keys):,}", s=_s(len(keys)))
                 if whole else G["size_lines"].format(lines=f"{len(rows):,}", s=_s(len(rows)),
                                                     items=f"{len(keys):,}", )},
        "content": {"items": len(keys), "top": [], "more": ""},
        "volume": {"basis": "units" if whole else "lines", "share": dn / units if units > EPS else None, "done": dn,
                   "units": units,
                   "label": G["volume_units"].format(done=_num_words(dn), units=_num_words(units)) if whole else
                   G["volume_lines"].format(done=f"{int(dn):,}", lines=f"{len(rows):,}"),
                   "tip": WORDS_UI["card"]["volume_tip_other"]},
        "pnl": {"realized": realized, "unrealized": unrealized, "predicted": None, "by": "", "by_words": "",
                "estimated": False, "vs": None, "return": None, "realized_known": realized is not None},
        "positions": {"n": n_all, "open": n_open,
                      "label": G["positions_n"].format(n=f"{n_all:,}", s=_s(n_all), open=f"{n_open:,}"),
                      "none": WORDS_UI["card"]["no_positions"]},
        "flags": flags, "cycle": None,
        "counted": _cur(b) == "USD" and not (b.get("meta") or {}).get("demo") and not (scope_bid and bid != scope_bid),
        "sold": False,
    }


def _public(g: dict) -> dict:
    return {k: v for k, v in g.items() if not k.startswith("_")}


def _names(include_archived: bool = True) -> dict[str, dict]:
    return {b["id"]: b for b in db.businesses(include_archived=include_archived)}


def _positions_of(tids: list, positions: list[dict] | None = None) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    wanted = set(tids)
    for p in pa.snapshot() if positions is None else positions:
        if p.get("trade_id") in wanted:
            out.setdefault(p["trade_id"], []).append(p)
    return out


def _live_groups(bid: str | None, bs: dict, now: float, cache: dict, positions: list[dict] | None = None) -> list[dict]:
    cond, args = _scope_sql(bid)
    ts = db.q(f"SELECT t.* FROM trades t WHERE {LIVE_SQL}{cond} ORDER BY t.id", args)
    if not ts:
        return []
    pos = _positions_of([t["id"] for t in ts], positions)
    duplicates = pa.duplicate_trade_ids(pa.snapshot() if positions is None else positions)
    fits = _fits([t.get("fit_id") for t in ts])
    out = []
    for t in ts:
        t["duplicate_positions"] = t["id"] in duplicates
        b = bs.get(t["business_id"])
        if b:
            out.append(trade_group(t, b, pos.get(t["id"], []), now, fits, scope_bid=bid, cache=cache))
    return out


def _ended_rows(bid: str | None, positions: list[dict] | None = None) -> list[dict]:
    """The ended portfolios without their lines: what the totals and the closed section's count read."""
    cond, args = _scope_sql(bid)
    rows = db.q(f"SELECT t.id, t.business_id, t.status, t.capital, t.expected_profit, t.realized_pnl, t.fit_id, "
                f"t.committed_at, {END_AT_SQL} end_at, {NO_MONEY_SQL} nomoney, "
                f"CASE WHEN {_CONTRA_SQL} THEN 1 ELSE 0 END contra "
                f"FROM trades t WHERE {ENDED_SQL}{cond} ORDER BY {END_AT_SQL} DESC, t.id DESC", args)
    reconciled = pa.settled_results(rows, pa.snapshot() if positions is None else positions)
    duplicates = pa.duplicate_trade_ids(pa.snapshot() if positions is None else positions)
    return [{**t, "realized_pnl": reconciled.get(t["id"], t["realized_pnl"]),
             "duplicate_positions": t["id"] in duplicates} for t in rows]


def _ended_groups(bid: str | None, bs: dict, now: float, offset: int, limit: int, cache: dict,
                  positions: list[dict] | None = None) -> list[dict]:
    cond, args = _scope_sql(bid)
    ts = db.q(f"SELECT t.* FROM trades t WHERE {ENDED_SQL}{cond} ORDER BY {END_AT_SQL} DESC, t.id DESC LIMIT ? "
              "OFFSET ?", (*args, int(limit), int(offset)))
    if not ts:
        return []
    positions = pa.snapshot() if positions is None else positions
    reconciled = pa.settled_results(ts, positions)
    duplicates = pa.duplicate_trade_ids(positions)
    ts = [{**t, "realized_pnl": reconciled.get(t["id"], t["realized_pnl"]),
           "duplicate_positions": t["id"] in duplicates} for t in ts]
    pos = _positions_of([t["id"] for t in ts], positions)
    fits = _fits([t.get("fit_id") for t in ts])
    return [trade_group(t, bs[t["business_id"]], pos.get(t["id"], []), now, fits, scope_bid=bid, cache=cache)
            for t in ts if t["business_id"] in bs]


def _unlinked_rows(bid: str | None, positions: list[dict] | None = None) -> list[dict]:
    return [p for p in (pa.snapshot() if positions is None else positions)
            if p.get("trade_id") is None and (not bid or p["business_id"] == bid)]


def _unlinked_groups(bid: str | None, bs: dict, now: float, positions: list[dict] | None = None) -> list[dict]:
    by: dict[tuple[str, str], list[dict]] = {}
    for p in _unlinked_rows(bid, positions):
        by.setdefault((p["business_id"], str(p.get("source") or "")), []).append(p)
    return [_unlinked_group(k[0], bs[k[0]], k[1], rows, now, bid) for k, rows in sorted(by.items()) if k[0] in bs]


def _order(groups: list[dict]) -> dict[str, list[dict]]:
    def key(g: dict) -> tuple:
        st = g["status"]
        rank = {"liquidation": 0, "nearing": 1, "open": 2, "unknown": 3}.get(st, 4)
        return (rank, g["maturity_at"] if g["maturity_at"] is not None else (g["placed_at"] or 0), str(g["id"]))
    out = {"attention": [], "open": [], "other": []}
    for g in sorted(groups, key=key):
        if g["kind"] == "unlinked":
            out["other"].append(g)
        elif g["status"] in ("liquidation", "nearing"):
            out["attention"].append(g)
        else:
            out["open"].append(g)
    return out


def _metric(id_: str, value: Any, kind: str, sub: str, values: dict | None = None, *, known: bool = True) -> dict:
    M = METRICS[id_]
    return {"id": id_, "label": M["label"], "value": value if known else None, "kind": kind,
            "sub": sub, "values": values or {}, "tip": METRIC_TIPS[id_] + TOTALS_TAIL,
            "unknown": WORDS_UI["unknown"]}


def metrics(live: list[dict], ended: list[dict], other: list[dict], fits: dict, bs: dict,
            scope_bid: str | None) -> list[dict]:
    M = METRICS
    open_ = [g for g in live if g["counted"]]
    cap = sum(g["cost"] or 0.0 for g in open_)
    at_work = sum(g["at_work"] or 0.0 for g in open_)
    tiles = [_metric("capital", cap, "money",
                     M["capital"]["sub"] if open_ else M["capital"]["none"],
                     {"n": len(open_), "s": _s(len(open_)), "at_work": {"usd": at_work}})]

    def counted_row(r: dict) -> bool:
        b = bs.get(r["business_id"])
        return bool(b) and not r.get("duplicate_positions") and not r["nomoney"] and not r["contra"] and _cur(b) == "USD" \
            and not (b.get("meta") or {}).get("demo") and not (scope_bid and r["business_id"] != scope_bid)
    ended_c = [r for r in ended if counted_row(r)]
    with_fig = [r for r in ended_c if _f(r["realized_pnl"]) is not None]
    missing = len(ended_c) - len(with_fig)
    r_closed = sum(_f(r["realized_pnl"]) for r in with_fig)
    r_open = [g["pnl"]["realized"] for g in open_ if g["pnl"]["realized"] is not None]
    other_c = [g for g in other if g["counted"]]
    r_other = [g["pnl"]["realized"] for g in other_c if g["pnl"]["realized"] is not None]
    known = bool(with_fig or r_open or r_other)
    realized = r_closed + sum(r_open) + sum(r_other)
    sub = (M["realized"]["sub"] + (M["realized"]["sub_other"] if r_other else "") if known else
           M["realized"]["none"]) + (M["realized"]["missing"] if missing else "")
    tiles.append(_metric("realized", realized, "signed", sub,
                         {"closed": {"signed": r_closed}, "open": {"signed": sum(r_open)},
                          "other": {"signed": sum(r_other)}, "n": missing}, known=known))
    un = [g["pnl"]["unrealized"] for g in open_ + other_c if not g["ended"] and g["pnl"]["unrealized"] is not None]
    n_live = sum(g["positions"]["open"] for g in open_ + other_c if not g["ended"])
    tiles.append(_metric("unrealized", sum(un), "signed",
                         M["unrealized"]["sub"] if un else M["unrealized"]["none"],
                         {"n": n_live, "s": _s(n_live)}, known=bool(un)))
    p34 = [g for g in open_ if g["pnl"]["by"] == "p34" and g["pnl"]["predicted"] is not None]
    apart = len([g for g in open_ if g["pnl"]["by"] != "p34" and g["pnl"]["predicted"] is not None])
    pred = sum(g["pnl"]["predicted"] for g in p34)
    pcap = sum(g["cost"] or 0.0 for g in p34)
    tiles.append(_metric("predicted", pred, "signed",
                         (M["predicted"]["sub"] if pcap > EPS else "") + (M["predicted"]["apart"] if apart else "")
                         if p34 else M["predicted"]["none"] + (M["predicted"]["apart"] if apart else ""),
                         {"ret": {"pct": pred / pcap if pcap > EPS else None}, "n": apart}, known=bool(p34)))
    mat = [r for r in with_fig if r["status"] in SOLD and _by(r, fits) == "p34" and _f(r["expected_profit"]) is not None]
    sr = sum(_f(r["realized_pnl"]) for r in mat)
    sp = sum(_f(r["expected_profit"]) for r in mat)
    sc = sum(_f(r["capital"]) or 0.0 for r in mat)
    ok = bool(mat) and sp > EPS
    tiles.append(_metric("vs", sr / sp if ok else None, "pct",
                         M["vs"]["sub"] if ok and sc > EPS else (M["vs"]["sub_short"] if ok else M["vs"]["none"]),
                         {"n": len(mat), "r": {"pct": sr / sc if sc > EPS else None},
                          "p": {"pct": sp / sc if sc > EPS else None}}, known=ok))
    near = [g for g in open_ if g["status"] in ("liquidation", "nearing")]
    past = sum(1 for g in near if g["status"] == "liquidation")
    tiles.append(_metric("nearing", len(near), "count",
                         (M["nearing"]["sub"] + (M["nearing"]["past"] if past else "")) if near else M["nearing"]["none"],
                         {"capital": {"usd": sum(g["cost"] or 0.0 for g in near)}, "n": past}))
    vol = [g for g in open_ if g["volume"]["share"] is not None and (g["cost"] or 0.0) > EPS]
    vc = sum(g["cost"] for g in vol)
    tm = [g for g in vol if g["time_share"] is not None]
    tc = sum(g["cost"] for g in tm)
    vshare = sum(g["cost"] * g["volume"]["share"] for g in vol) / vc if vc > EPS else None
    tshare = sum(g["cost"] * g["time_share"] for g in tm) / tc if tc > EPS else None
    tiles.append(_metric("volume", vshare, "pct",
                         (M["volume"]["sub"] if tshare is not None else M["volume"]["sub_unknown"]) if vol else
                         M["volume"]["none"], {"time": {"pct": tshare}}, known=vshare is not None))
    return tiles


def _holds(bid: str | None) -> tuple[list[dict], list[dict], list[dict]]:
    """(held, unconfirmed, old orders) — ledger.view's lists: a business's scope, or every scope install-wide."""
    if bid:
        gated, old = ledger.holds(_biz(bid))
        hold_list = list(gated.values())
    else:
        hold_list, old = [], []
        for g in ledger._groups():
            gh, go = ledger.holds(g)
            hold_list += list(gh.values())
            old += go
    unconfirmed = [x for x in hold_list if x["unconfirmed"]]
    held = [x for x in hold_list if not x["unconfirmed"]]
    return held, unconfirmed, old


def _holds_view(bid: str | None) -> dict:
    held, unc, old = _holds(bid)
    H = WORDS_UI["holds"]
    lists = []
    for lid, rows in (("held", held), ("unconfirmed", unc), ("old", old)):
        if rows:
            lists.append({"id": lid, "label": H[lid], "sub": H[f"{lid}_sub"], "count": len(rows),
                          "items": rows[:HOLDS_SHOWN[lid]], "more": max(0, len(rows) - HOLDS_SHOWN[lid])})
    return {"count": len(held) + len(unc), "old": len(old), "lists": lists, "label": H["title"]}


def book(bid: str | None = None, now: float | None = None) -> dict:
    """The Positions page (bid None) or a business's Positions tab."""
    now = time.time() if now is None else float(now)
    if bid:
        _biz(bid)
    bs = _names()
    positions = pa.snapshot()
    cache: dict = {}
    live = _live_groups(bid, bs, now, cache, positions)
    ended = _ended_rows(bid, positions)
    other = _unlinked_groups(bid, bs, now, positions)
    fits = _fits([r.get("fit_id") for r in ended])
    order = _order(live + other)
    closed = _ended_groups(bid, bs, now, 0, CLOSED_SHOWN, cache, positions)
    S = WORDS_UI["sections"]
    sections = []
    for sid in SECTIONS:
        gs = closed if sid == "closed" else order[sid]
        total = len(ended) if sid == "closed" else len(gs)
        shown = gs[:CLOSED_SHOWN if sid == "closed" else OPEN_SHOWN]
        sections.append({"id": sid, "label": S[sid]["label"], "tip": S[sid]["tip"], "count": total,
                         "groups": [_public(g) for g in shown], "more": max(0, total - len(shown)),
                         "collapsed": sid == "closed"})
    holds = _holds_view(bid)
    from . import shadow as _shadow
    n_open = len(live)
    n_near = len(order["attention"])
    has = bool(live or ended or other or holds["lists"])
    W = GROUP_WORDS
    label = W["label"].format(open=f"{n_open:,}", s=_s(n_open), near=f"{n_near:,}", held=f"{holds['count']:,}") \
        if has else W["label_none"]
    srcs = db.q("SELECT * FROM position_sources" + (" WHERE business_id=?" if bid else "")
                + " ORDER BY business_id, name", (bid,) if bid else ())
    _, stale_days = ledger._rules()
    actions = []
    if bid:
        actions.append({"op": "recheck", "label": "Ask the robot to re-check every source",
                        "tip": "A robot reads every place where positions live and reports them; nothing is bought or "
                               "sold.", "refusal": ledger.recheck_refusal(bs[bid])})
    scoped = pa.for_business(bid, positions) if bid else positions
    reports = len({rid for p in scoped for rid in p.get("report_ids", [str(p["id"])])})
    duplicate_reports = reports - len(scoped)
    account_note = (f"{len(scoped):,} distinct positions from {reports:,} source reports; "
                    f"{duplicate_reports:,} duplicate reports counted once.") if duplicate_reports else ""
    out = {"business_id": bid, "now": now, "label": label,
           "text": account_note if has else W["text_none"],
           "accounting": {"positions": len(scoped), "reports": reports, "duplicates_suppressed": duplicate_reports},
           "metrics": metrics(live, ended, other, fits, bs, bid) if has else [],
           "sections": sections, "holds": holds,
           "sources": [ledger._source_item(s, stale_days, now) for s in srcs],
           "actions": actions, "unplaced": _shadow.positions_view(bid),
           "empty": None if has else {"label": W["label_none"], "text": W["text_none"]},
           "words": WORDS_UI}
    out["businesses"] = filter_choices(bs)
    return out


def filter_choices(bs: dict) -> list[dict]:
    ids = {r["business_id"] for r in db.q(f"SELECT DISTINCT t.business_id FROM trades t WHERE {_PLACED_SQL} UNION "
                                          "SELECT DISTINCT business_id FROM positions")}
    return [{"id": i, "name": bs[i]["name"]} for i in sorted((i for i in ids if i in bs),
                                                               key=lambda x: (bs[x]["name"].lower(), x))]


def groups_page(bid: str | None, section: str, offset: int, limit: int, now: float | None = None) -> dict:
    """A further page of one section's cards."""
    now = time.time() if now is None else float(now)
    if section not in SECTIONS:
        raise HTTPException(422, f"section: one of {', '.join(SECTIONS)}")
    if bid:
        _biz(bid)
    offset, limit = _window(offset, limit, GROUPS_PAGE_MAX)
    bs = _names()
    cache: dict = {}
    if section == "closed":
        total = len(_ended_rows(bid))
        gs = _ended_groups(bid, bs, now, offset, limit, cache)
    else:
        order = _order(_live_groups(bid, bs, now, cache) + _unlinked_groups(bid, bs, now))
        total = len(order[section])
        gs = order[section][offset:offset + limit]
    return {"section": section, "offset": offset, "total": total, "groups": [_public(g) for g in gs],
            "more": max(0, total - offset - len(gs))}


def _group_rows(group: str, bid: str | None) -> tuple[list[dict], dict, dict | None]:
    """(positions of a card, its business, the portfolio row or None) — by the card's id."""
    kind, _, rest = str(group or "").partition(":")
    if kind == "t":
        tid = portfolio._int(rest)
        if tid is not None and not 0 < tid <= INT64_MAX:
            raise HTTPException(422, "group: t:<portfolio> — a portfolio number")
        t = db.q1("SELECT * FROM trades WHERE id=?", (tid,)) if tid is not None else None
        if not t:
            raise HTTPException(404, "unknown portfolio")
        if bid and t["business_id"] != bid and not db.q1(
                "SELECT 1 FROM positions WHERE trade_id=? AND business_id=? LIMIT 1", (tid, bid)):
            raise HTTPException(404, "not a portfolio of this business")
        positions = pa.snapshot()
        reconciled = pa.settled_results([t], positions)
        t = {**t, "realized_pnl": reconciled.get(t["id"], t["realized_pnl"])}
        return [p for p in positions if p.get("trade_id") == tid], _biz(t["business_id"]), t
    if kind == "u":
        pbid, _, source = rest.partition(":")
        if not pbid or (bid and pbid != bid):
            raise HTTPException(404, "unknown group")
        b = _biz(pbid)
        rows = [p for p in _unlinked_rows(pbid) if p.get("source") == source]
        return rows, b, None
    raise HTTPException(422, "group: t:<portfolio> or u:<business>:<source>")


def positions_page(group: str, bid: str | None = None, offset: int = 0, limit: int = POS_PAGE,
                   now: float | None = None) -> dict:
    now = time.time() if now is None else float(now)
    offset, limit = _window(offset, limit, POS_PAGE_MAX)
    rows, b, t = _group_rows(group, bid)
    rows.sort(key=lambda p: (0 if p["status"] in LIVE_POS and not p.get("gone_at") else 1,
                             -(float(p.get("updated_at") or 0)), str(p["id"])))
    page = rows[offset:offset + limit]
    gated = ledger.holds(b, now)[0] if page else {}
    from . import execution
    try:
        px = execution.summaries(sorted({str(p.get("business_id") or "") for p in page} - {""}) or bid,
                                 [p["id"] for p in page])
    except Exception:
        px = {}
    out = {"group": group, "offset": offset, "limit": limit, "total": len(rows),
           "positions": [{**ledger.position_item(p, gated, now), "exit": px.get(p["id"])} for p in page],
           "next": offset + limit if offset + limit < len(rows) else None,
           "prev": max(0, offset - limit) if offset > 0 else None, "unseen": None}
    if t is not None and offset == 0:
        f = money.figures(t, rows)
        unseen = list(dict.fromkeys(ln["key"] for ln in f["lines"] if ln["state"] == "unseen"))
        if unseen and not f["ended"]:
            out["unseen"] = {"count": len(unseen), "keys": unseen[:UNSEEN_KEYS],
                             "more": max(0, len(unseen) - UNSEEN_KEYS)}
    return out


def holds_page(bid: str | None, list_id: str, offset: int, limit: int) -> dict:
    if list_id not in ("held", "unconfirmed", "old"):
        raise HTTPException(422, "list: held, unconfirmed or old")
    if bid:
        _biz(bid)
    offset, limit = _window(offset, limit, HOLDS_PAGE_MAX)
    held, unc, old = _holds(bid)
    rows = {"held": held, "unconfirmed": unc, "old": old}[list_id]
    return {"list": list_id, "offset": offset, "total": len(rows), "items": rows[offset:offset + limit],
            "more": max(0, len(rows) - offset - limit)}


@router.get("/api/positions/book")
def get_book(business: str | None = None):
    return book(business or None)


@router.get("/api/positions/book/groups")
def get_book_groups(section: str, business: str | None = None, offset: int = 0, limit: int = GROUPS_PAGE):
    return groups_page(business or None, section, offset, limit)


@router.get("/api/positions/book/positions")
def get_book_positions(group: str, business: str | None = None, offset: int = 0, limit: int = POS_PAGE):
    return positions_page(group, business or None, offset, limit)


@router.get("/api/positions/book/holds")
def get_book_holds(list: str, business: str | None = None, offset: int = 0, limit: int = 50):
    return holds_page(business or None, list, offset, limit)
