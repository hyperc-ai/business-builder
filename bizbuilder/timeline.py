from __future__ import annotations

import math
import re
from typing import Any, Callable


CYCLES = ("long", "short")
KINDS = ("auction", "acquire", "lead", "hold", "sellable", "sell", "liability", "cutoff", "liquidate", "settle")
HOWS = ("immediate", "over_time", "one_off")
VENUES = ("market_maker", "order_book", "buy_box", "auction", "find_customer", "direct")
FIELDS = ("cycle", "clock", "phases")
PHASE_FIELDS = ("kind", "label", "start", "duration", "side", "how", "venue", "probability", "share", "recovery",
                "step", "note")
PHASES_MIN, PHASES_MAX = 2, 16
LABEL_MAX, NOTE_MAX, CLOCK_MIN, CLOCK_MAX = 80, 160, 5, 120

SECOND, MINUTE, HOUR, DAY, WEEK = 1, 60, 3600, 86400, 7 * 86400
MONTH, YEAR = 30 * DAY, 365 * DAY
SPAN_MAX = 5 * YEAR
GAP_S = 300
SINCE_SETTING = "timeline_since"
REASON_SINCE_SETTING = "timeline_reason_since"

HOW_KINDS = ("acquire", "sell", "liquidate")
VENUE_KINDS = ("acquire", "sell", "liquidate", "auction")
PROBABILITY_KINDS = ("acquire", "sell", "liquidate", "auction")
RECOVERY_KINDS = ("liquidate", "cutoff")
PERIOD_KINDS = ("auction", "lead", "hold", "liability", "liquidate", "settle")
POINT_KINDS = ("cutoff",)
LEAD_TERMS = ("lead_days", "transit_days", "transfer_days", "test_days")
DELIVERY_TERMS = ("delivery_days", "transfer_days", "transit_days", "lead_days")
TIME_TERMS = (*dict.fromkeys((*LEAD_TERMS, *DELIVERY_TERMS)), "window_start_days", "window_end_days", "auction_days",
              "quote_ttl_seconds", "H_days")
TERM_UNITS = {"calendar days": DAY, "hours": HOUR, "seconds": SECOND}
WRITE_OFF_K_DEFAULT = 1.1
FREEZE_LOG_RATIO = 10

_UNITS = {"s": SECOND, "sec": SECOND, "secs": SECOND, "second": SECOND, "seconds": SECOND,
          "m": MINUTE, "min": MINUTE, "mins": MINUTE, "minute": MINUTE, "minutes": MINUTE,
          "h": HOUR, "hr": HOUR, "hrs": HOUR, "hour": HOUR, "hours": HOUR,
          "d": DAY, "day": DAY, "days": DAY, "w": WEEK, "wk": WEEK, "week": WEEK, "weeks": WEEK,
          "mo": MONTH, "mon": MONTH, "month": MONTH, "months": MONTH,
          "y": YEAR, "yr": YEAR, "year": YEAR, "years": YEAR}
_UNIT_NAMES = (("y", YEAR), ("mo", MONTH), ("w", WEEK), ("d", DAY), ("h", HOUR), ("min", MINUTE), ("s", SECOND))
_DURATION = re.compile(r"(?:\d+(?:\.\d+)?\s*[a-z]*\s*)+")
_PART = re.compile(r"(\d+(?:\.\d+)?)\s*([a-z]*)")

WORDS = {
    "doc": ("timeline: an object {cycle, clock, phases} — when the business buys, how long until it can sell, how it "
            "sells, when it writes off (`hcb scheme schema` prints the format and an example)"),
    "cycle": "timeline.cycle: long (it buys, then sells) | short (it sells first, then buys what it delivers)",
    "phases": f"timeline.phases is required: a list of {PHASES_MIN}–{PHASES_MAX} phases",
    "phases_n": f"timeline.phases: {{n}} — {PHASES_MIN} to {PHASES_MAX} phases",
    "phase": "{p}: an object {{kind, label, start, duration, …}}",
    "kind": "{p}.kind: " + " | ".join(KINDS),
    "start": ("{p}.start is required: when it begins after t = 0 — seconds, or \"0\", \"90s\", \"15min\", \"36h\", "
              "\"2d\", \"8w\", \"3mo\" (an auction before t = 0: \"-2d\")"),
    "duration_word": ("{p}.{k}: a duration — seconds, or \"90s\", \"15min\", \"36h\", \"2d\", \"8w\", \"3mo\", \"1y\" "
                      "(\"1d 12h\" too; \"m\" is minutes, \"mo\" months)"),
    "negative": "{p}.duration: how long it lasts — never below 0",
    "far": f"{{p}}.{{k}}: at most {SPAN_MAX // YEAR} years from t = 0",
    "period": "{p}.duration: a {kind} is a period — how long it lasts (more than 0)",
    "point": "{p}.duration: a cutoff is a moment — 0 (what follows it is a `liquidate` phase of its own)",
    "window": ("{p}.duration: {how} needs its window — over_time: how long the fills take; one_off: the window the one "
               "fill may come in (more than 0)"),
    "side": "{p}.side: buy (it bids to buy) | sell (it auctions what it sells)",
    "side_only": "{p}.side: only an auction says its side (every other kind has its own)",
    "how": "{p}.how: immediate | over_time | one_off — how this leg fills",
    "how_only": "{p}.how: only a buy, a sale or a liquidation says how it fills",
    "venue": ("{p}.venue: market_maker | order_book | buy_box | auction | find_customer | direct — where this leg "
              "fills"),
    "venue_only": "{p}.venue: only a buy, a sale, a liquidation or an auction says where it fills",
    "probability": "{p}.probability: a number above 0 and at most 1 — the chance the fill happens in its window",
    "probability_need": "{p}.probability is required for a one-off fill: the chance it happens in its window (0–1]",
    "probability_only": "{p}.probability: only a buy, a sale, a liquidation or an auction has a chance to fill",
    "share": "{p}.share: a number above 0 and at most 1 — what the over-time fill reaches by the window's end",
    "share_only": "{p}.share: only an over-time fill says what it reaches by its end",
    "recovery": "{p}.recovery: a number from 0 to 1 — the share of the purchase cost it returns",
    "recovery_only": "{p}.recovery: only a liquidation or a cutoff (its write-off value) recovers something",
    "step": "{p}.step: the number of a step of this scheme (`steps[].n`)",
    "step_missing": "{p}.step: {n} is not a step of this scheme",
    "open_none": ("timeline.phases: a {cycle} cycle opens with a{n} {kind} at t = 0 ({what}) — there is none"),
    "open_zero": ("timeline.phases[{i}].start: the first {kind} opens the cycle at t = 0 (`clock` says what that moment "
                  "is) — here it starts at {at}"),
    "close_none": "timeline.phases: a {cycle} cycle {what} — add at least one `{kind}` phase",
    "close_early": ("timeline.phases[{i}].start: a {cycle} cycle {what} after t = 0 — a {kind} before it is a "
                    "{other} cycle (`cycle`: {other})"),
    "before_zero": ("timeline.phases[{i}].start: only an auction starts before t = 0 (the bidding that ends at the "
                    "opening leg)"),
    "liability_long": ("timeline.phases[{i}].kind: a liability is a short cycle's (sold before it is bought) — a long "
                       "cycle holds stock, not a liability"),
    "cutoffs": "timeline.phases: one cutoff at most — here {n}",
    "liquidate_alone": ("timeline.phases[{i}]: a liquidation follows the write-off cutoff — add the `cutoff` it "
                        "follows"),
    "liquidate_early": "timeline.phases[{i}].start: the liquidation starts at or after the cutoff ({at})",
    "w_missing": ("No timeline yet: when the business buys (t = 0), the lead times, when it can sell, how it sells "
                  "(at once to a market maker, over time, or one sale with a probability; buy box, order book, market "
                  "maker or find a customer), the write-off cutoff and the liquidation after it — `timeline` in the "
                  "scheme (skills/scheme.md)."),
    "w_cutoff": ("timeline: no write-off cutoff — when is what is still {left} given up? Add a `cutoff` (an immediate "
                 "sale to a market maker: its cutoff is that moment)."),
    "w_after": ("timeline: what happens after the cutoff — a `liquidate` phase (how long, its `recovery`), or "
                "`recovery`: 0 on the cutoff when what is left is written off to zero."),
    "w_sellable": "timeline: lead times but no `sellable` point — when can what was bought be sold?",
    "w_sell_early": "timeline.phases[{i}]: it sells from {at}, before it is sellable ({ready})",
    "w_mm": "timeline.phases[{i}]: a market maker fills at once — `how`: immediate",
    "w_slow": "timeline.phases[{i}]: immediate over {dur} — `over_time` or `one_off`?",
    "w_step_side": "timeline.phases[{i}].step: step {n} is a {side} step — this phase is a {what}",
    "w_gap": ("timeline: the first {close} is at {first}, {gap} after what the process explains ({ready}) — why does "
              "it wait? A `lead` when the process cannot be faster (delivery, transfer, a trade lock, the venue's "
              "cadence), a `hold` when it waits on purpose for a later price or demand (that is predicting the "
              "future)."),
    "timing": ("The pipeline check's timing says a unit sells from {e} to {l} after the decision; the timeline's first "
               "sale is at {first} and its cutoff at {cut} — one of them is wrong."),
    "w_base_short": ("The instrument “{name}” is a short (base short.cover: it takes the proceeds first, then covers), "
                     "but the timeline is a long cycle (it buys first) — one of them is wrong."),
    "w_base_long": ("The instrument “{name}” puts money out first (base {base}: {what}), but the timeline is a short "
                    "cycle (it sells first) — one of them is wrong."),
    "w_close_immediate": ("The instrument “{name}” closes at once (close rule immediate: the linked leg within the "
                          "current validity window), but the timeline is {klass} — one of them is wrong."),
    "w_close_at_h": ("The instrument “{name}” holds to its horizon (close rule at_h: the exit comes at H), but the "
                     "timeline is {klass} — one of them is wrong."),
    "w_close_policy_time": ("The instrument “{name}” sells under its exit policy until H (execution {execution}: the "
                            "sale takes time), but the timeline is {klass} — one of them is wrong."),
    "w_close_policy_now": ("The instrument “{name}” sells under its exit policy across the depth at once (execution "
                           "{execution}), but the timeline is {klass} — one of them is wrong."),
    "w_h_back": ("The instrument binds H = {h} (from the opening commitment to the final closeout), but the timeline's "
                 "money is back only at {back}{past} — bring the closeout inside H, or bind a longer H on the Instrument "
                 "tab."),
    "w_h_past": (", past H + {pct} ({limit}): a position still open then gets a write-off recommendation before its "
                 "money is back"),
    "instrument_line": ("THE INSTRUMENT (research/INSTRUMENT.md — binding): {name}, route `{route}` — base {base} "
                        "({base_words}); operations {ops}; close rule {close}: {close_text} {h} Every deal on this menu "
                        "follows this route — its opening commitment, its operations and its exit — and what is still "
                        "open at H follows the close rule."),
    "instrument_exit": ("Its sale follows the exit policy {summary} (binding status {status}): research/INSTRUMENT.md's "
                        "Exit policy gives its reference, update, execution and settings — every deal's exit and "
                        "outcome follow it."),
    "instrument_h": "H = {h}: a deal still open past {limit} (H + {pct}) gets a write-off recommendation.",
    "instrument_h_none": "H is unbound: the description's horizon stands in for it.",
    "instrument_pending": ("NOT REBUILT YET: the member committed “{new}” — business change #{seq}, which rebuilds the "
                           "market for it, waits to start{wait}. Until it starts, the route above stays binding for "
                           "this menu: never assemble it for the new route on your own."),
    "instrument_pending_terms": ("NOT REBUILT YET: the member committed other terms for this route — business change "
                                 "#{seq}, which rebuilds the line item, the labels and the menus for them, waits to "
                                 "start{wait}. Until it starts, the terms above stay binding for this menu: never "
                                 "assemble it by the new ones on your own."),
    "instrument_pending_fix": ("NOT REBUILT YET: the member asked the robot to choose a supported instrument in place "
                               "of “{old}” — business change #{seq}, which re-picks the route and rebuilds the market "
                               "for it, waits to start{wait}. Until it starts, the route above stays binding for this "
                               "menu: never re-pick or rebuild it on your own."),
    "instrument_pending_conform": ("NOT REBUILT YET: the member decided that the business is rebuilt to FOLLOW this "
                                   "instrument — business change #{seq}, which does that, waits to start{wait}. Until "
                                   "it starts, assemble this menu as the business is built now: never rebuild it on "
                                   "your own."),
    "instrument_pending_first": ("THE INSTRUMENT, NOT REBUILT YET: the member committed “{new}” — business change "
                                 "#{seq}, which rebuilds the market for it, waits to start{wait}. Until it starts, "
                                 "assemble this menu as the business is built now: never for the new route on your "
                                 "own."),
}

WORDS_UI = {
    "title": "Timeline",
    "aria": "The trade's timeline: {cycle}, {klass}; {n} phases from {lo} to {hi}",
    "cycle": {"long": "Long: buy first, then sell", "short": "Short: sell first, then buy to deliver"},
    "cycle_tip": {"long": "t = 0 is the purchase: what is bought waits for its lead times, then sells — or is written "
                          "off at the cutoff and liquidated.",
                  "short": "t = 0 is the sale: the business owes what it sold (a liability) until it buys and delivers "
                           "it — by the deadline, or it is covered at any price."},
    "class": {"immediate": "Immediate arbitrage (high-frequency)", "delayed": "Time-delayed arbitrage (predicting the future)"},
    "class_lead": "Immediate arbitrage (after a {wait} process lead)",
    "class_tip": {"immediate": "The way out is a quoted fill as soon as the process allows — any wait before it is the "
                               "process's own (a lead time: delivery, transfer, a trade lock), not a bet on a later "
                               "price.",
                  "delayed": "The position is kept open on purpose (a hold), or it sells into demand that has to be "
                             "predicted (over time, or once with a probability) — P34 predicts what sells, when, and "
                             "at what price."},
    "class_line": {
        "immediate": "Both legs within {close}: the way out's price is known when the way in is taken — speed and "
                     "fees decide, not a forecast.",
        "immediate_lead_long": "The way out is a quoted, immediate sale at {first}, as soon as the process allows — "
                               "the {wait} before it is the process's own lead time, not a bet. The quote and fees "
                               "then decide, not a forecast.",
        "immediate_lead_short": "The cover is a quoted, immediate buy at {first}, as soon as the process allows — the "
                                "{wait} before it is the process's own lead time, not a bet. The quote and fees then "
                                "decide, not a forecast.",
        "delayed_long": "{why} — it can sell from {first} until the cutoff at {cut}; P34 predicts what sells, when, "
                        "and at what price.",
        "delayed_long_nocut": "{why} — it can sell from {first}; P34 predicts what sells, when, and at what price.",
        "delayed_short": "{why} — the cover is bought from {first} until the deadline at {cut}; P34 predicts the "
                         "price it can be bought back at.",
        "delayed_short_nocut": "{why} — the cover is bought from {first}; P34 predicts the price it can be bought "
                               "back at."},
    "why": {"long": {"hold": "Held on purpose ({label}, {when})", "over_time": "It sells over time{venue}",
                     "one_off": "One sale with a probability{venue}",
                     "gap": "It waits {gap} before the first sale and nothing says why",
                     None: "The position stays open"},
            "short": {"hold": "It waits on purpose to cover ({label}, {when})", "over_time": "It covers over time{venue}",
                      "one_off": "One cover with a probability{venue}",
                      "gap": "It waits {gap} before the cover and nothing says why", None: "Sold first"}},
    "why_robot": {"long": {"hold": "held on purpose {a}–{b}", "over_time": "sells over time",
                           "one_off": "one sale with a probability", "gap": "waits {gap} with no reason given"},
                  "short": {"hold": "waits on purpose to cover {a}–{b}", "over_time": "covers over time",
                            "one_off": "one cover with a probability", "gap": "waits {gap} with no reason given"}},
    "lanes": {"long": {"buy": "Buy", "lead": "Lead time", "sellable": "Sellable", "hold": "Hold", "sell": "Sell",
                       "writeoff": "Write-off", "cash": "Cash"},
              "short": {"sell": "Sell", "liability": "Liability", "hold": "Hold", "buy": "Buy (cover)",
                        "lead": "Delivery", "sellable": "Delivered", "writeoff": "Deadline", "cash": "Cash"}},
    "kinds": {"long": {"auction": "Auction", "acquire": "Buy", "lead": "Lead time", "hold": "Held on purpose",
                       "sellable": "Sellable", "sell": "Sale", "liability": "Liability", "cutoff": "Write-off cutoff",
                       "liquidate": "Liquidation", "settle": "Cash settles"},
              "short": {"auction": "Auction", "acquire": "Buy (cover)", "lead": "Delivery",
                        "hold": "Waiting to cover (on purpose)", "sellable": "Delivered", "sell": "Sale",
                        "liability": "Liability", "cutoff": "Delivery deadline", "liquidate": "Forced cover",
                        "settle": "Cash settles"}},
    "how": {"immediate": "at once", "over_time": "over time", "one_off": "one-off, with a probability"},
    "venue": {"market_maker": "market maker", "order_book": "order book", "buy_box": "buy box", "auction": "auction",
              "find_customer": "find a customer", "direct": "direct deal"},
    "side": {"buy": "to buy", "sell": "to sell"},
    "badge_p": "p {pct}", "badge_share": "{pct} by the end", "badge_recovery": "{pct} recovered",
    "badge_zero": "written off to 0",
    "at": "at {t}", "from_to": "from {a} to {b} ({d})",
    "step": "step {n}",
    "legend": {
        "auction": ("Auction", "Bidding until the close: the highest bid wins"),
        "immediate": ("At once", "Fills at once, at the quoted price (a market maker's, a buy box's, the book's top)"),
        "over_time": ("Over time", "Fills through the window: the shape shows the stock (or the order) going down or "
                                   "up"),
        "one_off": ("One-off", "A single fill somewhere in the window, with a probability (the dashed bar)"),
        "lead": ("Lead time", "The process's own wait — delivery, transfer, inspection, a trade lock, listing: it "
                              "cannot be faster, and it is not a bet"),
        "hold": ("Hold (on purpose)", "Kept on purpose for a later price or demand — the bet P34 predicts"),
        "ramp": ("Becoming sellable", "Sellable bit by bit over the window"),
        "sellable": ("Sellable", "From here it can be sold"),
        "delivered": ("Delivered", "The liability is settled here"),
        "liability": ("Liability", "Sold, not yet bought and delivered"),
        "cutoff": ("Cutoff", "The write-off point (a short cycle: the delivery deadline)"),
        "liquidate": ("Liquidation", "After the cutoff: what is left is sold off (a short cycle: covered at any price)"),
        "settle": ("Cash", "The money moves: the payout after a sale, a settlement"),
        "freeze": ("Capital freeze control (H)", "The instrument's horizon H (the Instrument tab): the longest money may "
                                                 "stay in one position, from the opening commitment to the final "
                                                 "closeout"),
    },
    "figures": {"lead": "Lead time", "hold": "Held on purpose", "first_long": "First sale", "first_short": "Cover from", "cutoff_long": "Write-off",
                "cutoff_short": "Deadline", "liquidation": "Liquidation", "forced": "Forced cover", "cash": "Cash back",
                "closed": "Liability closed",
                "auction": "Auction", "freeze": "Capital frozen"},
    "freeze_none": "none (immediate)",
    "freeze_label": "Capital freeze H · {t}",
    "freeze_tip": ("Capital freeze control: H = {t}, bound by the business's instrument (the Instrument tab) — from the "
                   "opening commitment to the final closeout. A position held past {limit} (H + {pct}) gets a write-off "
                   "recommendation."),
    "liquidation_value": "{d} · {pct} recovered",
    "zero": "0 · {clock}", "zero_short": "0",
    "cutoff_label": {"long": "Write-off · {t}", "short": "Deadline · {t}"},
    "scale": "Time scale", "linear": "Linear", "log": "Every scale",
    "linear_tip": "Even time: the axis switches between seconds, minutes, hours, days and months as you zoom",
    "log_tip": "Compressed time: seconds, minutes, hours, days and months on one axis — immediate legs stay visible "
               "beside months-long ones",
    "reset": "Whole timeline", "reset_tip": "Zoom out to the whole timeline",
    "hint": "Point at a phase for its details; click it (or drag across the plot) to zoom in.",
    "axis": "Time from t = 0 · {unit}", "axis_log": "Time from t = 0 · compressed: seconds to months",
    "units": {"s": "s", "min": "min", "h": "h", "d": "d", "w": "w", "mo": "mo", "y": "y"},
    "unit_names": {"s": "seconds", "min": "minutes", "h": "hours", "d": "days", "mo": "months", "y": "years"},
    "draft_line": ("Draft from {words} — the robot records the real timeline: the lead times, how it sells, the "
                   "write-off and the liquidation."),
    "draft_from_horizon": "the description's horizon ({t})",
    "draft_from_route": "the instrument “{name}” (close rule “{close}”) and the description's horizon ({t})",
    "draft_from_route_h": "the instrument “{name}” (close rule “{close}”) and its horizon H ({t})",
    "draft_from_route_now": "the instrument “{name}” (close rule “{close}”): both legs in one validity window",
    "draft_route_now_h": ", its horizon H ({t})",
    "draft_clock": "the menu's deals are bought",
    "draft_buy": "The menu's deals are bought", "draft_sell": "They sell over the horizon",
    "draft_cut": "The horizon ends: what is unsold follows the write-off",
    "draft_clock_base": {"long.asset": "the opening purchase is paid",
                         "long.attempt": "the attempt is funded (its bid, premium or budget)",
                         "long.account": "the trading balance is funded",
                         "short.cover": "the opening sale — the proceeds come first"},
    "draft_open": {"long.asset": "The opening purchase", "long.attempt": "The attempt is funded",
                   "long.account": "The trading balance is funded", "short.cover": "Sold first: the proceeds come in"},
    "draft_term": "{name} ({t})",
    "draft_auction": "The auction ({t})",
    "draft_ready": "Ready to sell",
    "draft_window_wait": "Held for the event window",
    "draft_hold": "Held to H",
    "draft_hold_ops": "Held to H: {ops}",
    "draft_exit_at_h": "Sold at H",
    "draft_exit": "{ops} — {close}",
    "draft_cut_long": "H: what is still open follows the close rule",
    "draft_owe": "Owed until covered and delivered",
    "draft_hold_short": "Waiting to cover at H",
    "draft_cover_at_h": "Covered at H: {ops}",
    "draft_cover": "Covered: {ops} — {close}",
    "draft_delivery": "Delivery ({t})",
    "draft_deadline": "H: what is not covered is bought at any price",
    "draft_match": "Matched in the quote's window: {ops}",
    "draft_cover_now": "Covered in the same window: {ops}",
    "draft_cut_now": "H: a leg not filled is unwound",
    "route": {
        "label": "Instrument",
        "tip": ("The business's instrument (the Instrument tab): {name}. Its opening, its operations in order and its "
                "close rule — the timeline is its clock."),
        "open": {"long.asset": "Buy", "long.attempt": "Fund the attempt", "long.account": "Fund the balance",
                 "short.cover": "Sell first"},
        "close": "Close: {close}",
        "h": "H {t}",
        "h_tip": ("Capital freeze control: H = {t} — from the opening commitment to the final closeout. A position "
                  "held past {limit} (H + {pct}) gets a write-off recommendation."),
        "h_none": "H unbound",
        "h_none_tip": ("The instrument binds no horizon H: the description's horizon stands in for it, and no write-off "
                       "recommendation follows from it. Bind H on the Instrument tab."),
    },
    "empty": ("Not recorded yet — the robot records when the business buys, the lead times, how and when it sells, "
              "the write-off cutoff and the liquidation."),
}

TONES = {"buy": "buy", "sell": "sell"}



def seconds(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if not isinstance(v, str):
        return None
    s = v.strip().lower()
    sign = 1.0
    if s[:1] in ("+", "-", "−"):
        sign = -1.0 if s[0] != "+" else 1.0
        s = s[1:].strip()
    if not s or not _DURATION.fullmatch(s):
        return None
    parts = _PART.findall(s)
    if not parts or (len(parts) > 1 and any(not u for _, u in parts)):
        return None
    total = 0.0
    for n, u in parts:
        mult = _UNITS.get(u or "s")
        if mult is None:
            return None
        total += float(n) * mult
    return sign * total


def _num(x: float) -> float | int:
    return int(round(x)) if abs(x - round(x)) < 1e-9 else round(x, 3)


def human(sec: float | None, *, signed: bool = False) -> str:
    if sec is None:
        return "—"
    a = abs(float(sec))
    sign = "−" if sec < 0 else ("+" if signed and sec > 0 else "")
    if a < 1e-9:
        return "0"
    top = next((i for i, (_, u) in enumerate(_UNIT_NAMES) if a >= u), None)
    if top is None:
        return f"{sign}{a:.3g} s"
    for name, u in _UNIT_NAMES[top:top + 3]:
        v = a / u
        if abs(v - round(v)) < 1e-6 and round(v) <= 999:
            return f"{sign}{int(round(v))} {name}"
    for name, u in _UNIT_NAMES[top:]:
        if name in ("w", "mo"):
            continue
        v = f"{a / u:.1f}".rstrip("0").rstrip(".")
        return f"{sign}{v} {name}"
    return f"{sign}{a:.3g} s"


def _pct(x: float) -> str:
    v = round(float(x) * 100, 1)
    return f"{v:g}%"



def _text(v: Any) -> str:
    return " ".join(v.split()) if isinstance(v, str) else ""


def _real(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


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


def validate(tl: Any, step_ns: set[int] | None = None) -> list[str]:
    """Every error of a timeline at once (paths like `timeline.phases[2].start`)."""
    if not isinstance(tl, dict):
        return [WORDS["doc"]]
    errs: list[str] = []
    for k in sorted(set(tl) - set(FIELDS)):
        errs.append(f"timeline.{k}: unknown field (allowed: {', '.join(FIELDS)})")
    cyc = tl.get("cycle")
    if cyc not in CYCLES:
        errs.append(WORDS["cycle"])
    _bounded(errs, "timeline.clock", tl.get("clock"), CLOCK_MAX, least=CLOCK_MIN,
             what="what t = 0 is — the purchase of a long cycle (\"the cart is paid\"), the sale of a short one")
    phases = tl.get("phases")
    if not isinstance(phases, list):
        errs.append(WORDS["phases"])
        phases = []
    elif not PHASES_MIN <= len(phases) <= PHASES_MAX:
        errs.append(WORDS["phases_n"].format(n=len(phases)))
    parsed: list[tuple[int, str, float, float]] = []
    whole = True
    for i, ph in enumerate(phases):
        p = f"timeline.phases[{i}]"
        if not isinstance(ph, dict):
            errs.append(WORDS["phase"].format(p=p))
            whole = False
            continue
        for k in sorted(set(ph) - set(PHASE_FIELDS)):
            errs.append(f"{p}.{k}: unknown field (allowed: {', '.join(PHASE_FIELDS)})")
        kind = ph.get("kind")
        if kind not in KINDS:
            errs.append(WORDS["kind"].format(p=p))
            kind = None
        _bounded(errs, f"{p}.label", ph.get("label"), LABEL_MAX, least=2, what="what happens in this phase")
        _bounded(errs, f"{p}.note", ph.get("note"), NOTE_MAX, required=False)
        start = None
        if ph.get("start") is None or (isinstance(ph.get("start"), str) and not ph["start"].strip()):
            errs.append(WORDS["start"].format(p=p))
        else:
            start = seconds(ph["start"])
            if start is None:
                errs.append(WORDS["duration_word"].format(p=p, k="start"))
            elif abs(start) > SPAN_MAX:
                errs.append(WORDS["far"].format(p=p, k="start"))
                start = None
        raw = ph.get("duration")
        dur = 0.0 if raw is None or (isinstance(raw, str) and not raw.strip()) else seconds(raw)
        if dur is None:
            errs.append(WORDS["duration_word"].format(p=p, k="duration"))
        elif dur < 0:
            errs.append(WORDS["negative"].format(p=p))
            dur = None
        elif dur > SPAN_MAX or (start is not None and abs(start + dur) > SPAN_MAX):
            errs.append(WORDS["far"].format(p=p, k="duration"))
            dur = None
        how = ph.get("how")
        if kind and dur is not None:
            if kind in PERIOD_KINDS and dur == 0:
                errs.append(WORDS["period"].format(p=p, kind=kind))
            if kind in POINT_KINDS and dur > 0:
                errs.append(WORDS["point"].format(p=p))
            if how in ("over_time", "one_off") and kind in HOW_KINDS and dur == 0:
                errs.append(WORDS["window"].format(p=p, how=how))
        side = ph.get("side")
        if kind == "auction":
            if side not in ("buy", "sell"):
                errs.append(WORDS["side"].format(p=p))
        elif side is not None and kind:
            errs.append(WORDS["side_only"].format(p=p))
        if kind in ("acquire", "sell"):
            if how not in HOWS:
                errs.append(WORDS["how"].format(p=p))
        elif kind == "liquidate":
            if how is not None and how not in HOWS:
                errs.append(WORDS["how"].format(p=p))
        elif how is not None and kind:
            errs.append(WORDS["how_only"].format(p=p))
        venue = ph.get("venue")
        if kind in ("acquire", "sell"):
            if venue not in VENUES:
                errs.append(WORDS["venue"].format(p=p))
        elif kind in VENUE_KINDS:
            if venue is not None and venue not in VENUES:
                errs.append(WORDS["venue"].format(p=p))
        elif venue is not None and kind:
            errs.append(WORDS["venue_only"].format(p=p))
        prob = ph.get("probability")
        if prob is not None:
            if kind and kind not in PROBABILITY_KINDS:
                errs.append(WORDS["probability_only"].format(p=p))
            elif _real(prob) is None or not 0 < prob <= 1:
                errs.append(WORDS["probability"].format(p=p))
        elif how == "one_off" and kind in ("acquire", "sell", "liquidate"):
            errs.append(WORDS["probability_need"].format(p=p))
        share = ph.get("share")
        if share is not None:
            if how != "over_time":
                errs.append(WORDS["share_only"].format(p=p))
            elif _real(share) is None or not 0 < share <= 1:
                errs.append(WORDS["share"].format(p=p))
        rec = ph.get("recovery")
        if rec is not None:
            if kind and kind not in RECOVERY_KINDS:
                errs.append(WORDS["recovery_only"].format(p=p))
            elif _real(rec) is None or not 0 <= rec <= 1:
                errs.append(WORDS["recovery"].format(p=p))
        st = ph.get("step")
        if st is not None:
            if not isinstance(st, int) or isinstance(st, bool) or st < 1:
                errs.append(WORDS["step"].format(p=p))
            elif step_ns is not None and st not in step_ns:
                errs.append(WORDS["step_missing"].format(p=p, n=st))
        if kind and start is not None and dur is not None:
            parsed.append((i, kind, start, dur))
        else:
            whole = False
    if cyc in CYCLES and whole and parsed:
        errs += _order_errors(cyc, parsed)
    return errs


def _order_errors(cyc: str, parsed: list[tuple[int, str, float, float]]) -> list[str]:
    """The cycle's shape: it opens at t = 0 with a buy (long) or a sale (short), closes with the other leg after it, only an auction starts before t = 0, one cutoff at most, the liquidation after it."""
    errs: list[str] = []
    opening, closing = ("acquire", "sell") if cyc == "long" else ("sell", "acquire")
    other = "short" if cyc == "long" else "long"
    opens = [x for x in parsed if x[1] == opening]
    if not opens:
        errs.append(WORDS["open_none"].format(cycle=cyc, n="n" if opening == "acquire" else "", kind=opening,
                                              what="the purchase" if cyc == "long" else "the sale"))
    else:
        first = min(opens, key=lambda x: x[2])
        if abs(first[2]) > 1e-9:
            errs.append(WORDS["open_zero"].format(i=first[0], kind=opening, at=human(first[2])))
    closes = [x for x in parsed if x[1] == closing]
    if not closes:
        errs.append(WORDS["close_none"].format(cycle=cyc, kind=closing, what="sells what it bought" if cyc == "long"
                                               else "buys what it sold"))
    for i, kind, start, _ in parsed:
        if kind == closing and start < 0:
            errs.append(WORDS["close_early"].format(i=i, cycle=cyc, kind=closing, other=other,
                                                    what="sells" if cyc == "long" else "buys"))
        elif start < 0 and kind != "auction" and kind != closing:
            errs.append(WORDS["before_zero"].format(i=i))
        if kind == "liability" and cyc == "long":
            errs.append(WORDS["liability_long"].format(i=i))
    cuts = [x for x in parsed if x[1] == "cutoff"]
    if len(cuts) > 1:
        errs.append(WORDS["cutoffs"].format(n=len(cuts)))
    for i, kind, start, _ in parsed:
        if kind != "liquidate":
            continue
        if not cuts:
            errs.append(WORDS["liquidate_alone"].format(i=i))
        elif start < cuts[0][2] - 1e-9:
            errs.append(WORDS["liquidate_early"].format(i=i, at=human(cuts[0][2])))
    return errs


def texts(tl: Any) -> list[tuple[str, Any]]:
    """The timeline's free texts with their paths — scheme.validate scans them for links and secrets."""
    if not isinstance(tl, dict):
        return []
    out: list[tuple[str, Any]] = [("timeline.clock", tl.get("clock"))]
    for i, ph in enumerate(tl.get("phases") or []):
        if isinstance(ph, dict):
            out += [(f"timeline.phases[{i}].{k}", ph.get(k)) for k in ("label", "note")]
    return out


def clean(tl: dict) -> dict:
    """The stored form of a validated timeline: durations in seconds, texts on one line, the phases by their start (stable: the robot's order among equal starts)."""
    phases = []
    for ph in tl["phases"]:
        start = seconds(ph["start"]) or 0.0
        raw = ph.get("duration")
        dur = 0.0 if raw is None or (isinstance(raw, str) and not raw.strip()) else (seconds(raw) or 0.0)
        out: dict[str, Any] = {"kind": ph["kind"], "label": _text(ph["label"]), "start": _num(start),
                               "duration": _num(dur)}
        for k in ("side", "how", "venue"):
            if ph.get(k) is not None:
                out[k] = ph[k]
        for k in ("probability", "share", "recovery"):
            if ph.get(k) is not None:
                out[k] = _num(float(ph[k])) if float(ph[k]) in (0.0, 1.0) else round(float(ph[k]), 4)
        if ph.get("step") is not None:
            out["step"] = ph["step"]
        if _text(ph.get("note")):
            out["note"] = _text(ph["note"])
        phases.append(out)
    phases.sort(key=lambda x: x["start"])
    return {"cycle": tl["cycle"], "clock": _text(tl["clock"]), "phases": phases}


def warnings(tl: dict | None, steps: list[dict] | None = None) -> list[str]:
    if not tl:
        return [WORDS["w_missing"]]
    out: list[str] = []
    phases = tl.get("phases") or []
    long = tl.get("cycle") == "long"
    cut = next((p for p in phases if p.get("kind") == "cutoff"), None)
    f = facts(tl)
    if f["reason"] == "gap":
        out.append(WORDS["w_gap"].format(close="sale" if long else "cover", first=human(f["first_close"]),
                                         gap=human(f["gap"]), ready=human(f["ready"])))
    if not cut and f["klass"] == "delayed":
        out.append(WORDS["w_cutoff"].format(left="unsold" if long else "not delivered"))
    elif cut and cut.get("recovery") is None and not any(p.get("kind") == "liquidate" for p in phases):
        out.append(WORDS["w_after"])
    ready = [_start(p) for p in phases if p.get("kind") == "sellable"]
    if long and not ready and any(p.get("kind") == "lead" for p in phases):
        out.append(WORDS["w_sellable"])
    for i, p in enumerate(phases):
        if long and ready and p.get("kind") == "sell" and _start(p) < min(ready) - 1e-9:
            out.append(WORDS["w_sell_early"].format(i=i, at=human(_start(p)), ready=human(min(ready))))
        if p.get("venue") == "market_maker" and p.get("how") in ("over_time", "one_off"):
            out.append(WORDS["w_mm"].format(i=i))
        if p.get("how") == "immediate" and _dur(p) > HOUR:
            out.append(WORDS["w_slow"].format(i=i, dur=human(_dur(p))))
    sides = {s.get("n"): s.get("side") for s in steps or [] if isinstance(s, dict)}
    for i, p in enumerate(phases):
        n, k = p.get("step"), p.get("kind")
        want = {"acquire": "buy", "sell": "sell"}.get(k)
        if want and n in sides and sides[n] not in (want, "both"):
            out.append(WORDS["w_step_side"].format(i=i, n=n, side=sides[n],
                                                   what="purchase" if want == "buy" else "sale"))
    return out



def _t(v: Any) -> float:
    x = seconds(v) if v not in (None, "") else 0.0
    return float(x) if x is not None else 0.0


def _start(p: dict) -> float:
    return _t(p.get("start"))


def _dur(p: dict) -> float:
    return _t(p.get("duration"))


def _end(p: dict) -> float:
    return _start(p) + _dur(p)


def _ready(phases: list[dict], long: bool, first: dict) -> float:
    at = _start(first)
    opening = "acquire" if long else "sell"
    upto = max([0.0, *(_end(p) for p in phases if p.get("kind") in (opening, "auction") and _start(p) <= 1e-9)])
    for p in sorted((p for p in phases if p.get("kind") == "lead" and _start(p) < at), key=_start):
        if _start(p) <= upto + GAP_S:
            upto = max(upto, _end(p))
    if long:
        upto = max([upto, *(_start(p) for p in phases if p.get("kind") == "sellable" and _start(p) <= at + 1e-9)])
    return upto


def facts(tl: dict) -> dict:
    phases = [p for p in tl.get("phases") or [] if isinstance(p, dict)]
    long = tl.get("cycle") != "short"
    closing = "sell" if long else "acquire"
    closes = sorted((p for p in phases if p.get("kind") == closing), key=_start)
    first = closes[0] if closes else None
    close_end = _end(first) if first else None
    holds = sorted((p for p in phases if p.get("kind") == "hold"), key=_start)
    odd = next((p for p in closes if p.get("how") in ("over_time", "one_off")), None)
    explained = _ready(phases, long, first) if first else None
    gap = max(0.0, _start(first) - explained) if first else None
    if not first:
        klass, reason = "delayed", None
    elif holds:
        klass, reason = "delayed", "hold"
    elif odd:
        klass, reason = "delayed", odd["how"]
    elif gap > GAP_S:
        klass, reason = "delayed", "gap"
    else:
        klass, reason = "immediate", ("now" if close_end <= GAP_S else "lead")
    ready = [_start(p) for p in phases if p.get("kind") == "sellable"]
    cut = next((_start(p) for p in phases if p.get("kind") == "cutoff"), None)
    liq = [p for p in phases if p.get("kind") == "liquidate"]
    auc = [p for p in phases if p.get("kind") == "auction"]
    settle = [p for p in phases if p.get("kind") == "settle"]
    if long:
        done = max((_end(p) for p in [*settle, *(p for p in phases if p.get("kind") in ("sell", "liquidate"))]),
                   default=None)
    else:
        done = max((_end(p) for p in phases if p.get("kind") in ("lead", "liability", "sellable", "acquire",
                                                                 "liquidate")), default=None)
    leads = [_end(p) for p in phases if p.get("kind") == "lead"]
    lead = min(ready) if ready else (max(leads) if leads else None)
    lo = min([0.0, *(_start(p) for p in phases)])
    hi = max([0.0, *(_end(p) for p in phases)])
    cash_out = 0.0 if long else (_start(closes[0]) if closes else None)
    back = max([done, *(_end(p) for p in settle)]) if done is not None else None
    if back is None or cash_out is None:
        freeze = None
    elif klass == "immediate" and reason == "now" and back - cash_out <= GAP_S:
        freeze = 0.0
    else:
        freeze = max(0.0, back - cash_out)
    return {"cycle": "long" if long else "short", "klass": klass, "reason": reason,
            "close_end": close_end, "first_close": _start(first) if first else None,
            "wait": _start(first) if first else None, "ready": explained, "gap": gap,
            "hold": ({"start": _start(holds[0]), "end": _end(holds[0]), "label": holds[0].get("label") or ""}
                     if holds else None),
            "venue": (odd or {}).get("venue"),
            "sellable": min(ready) if ready else None, "lead": lead, "cutoff": cut,
            "liquidation": ({"start": min(_start(p) for p in liq), "end": max(_end(p) for p in liq),
                             "recovery": next((p.get("recovery") for p in liq if p.get("recovery") is not None), None)}
                            if liq else None),
            "auction": {"start": min(_start(p) for p in auc), "end": max(_end(p) for p in auc)} if auc else None,
            "done": done, "cash_out": cash_out, "back": back, "freeze": freeze, "span": [lo, hi]}


def summary_line(tl: dict) -> str:
    f = facts(tl)
    long = f["cycle"] == "long"
    parts = [f"{'buy' if long else 'sell'} at t = 0 ({tl.get('clock') or ''})"]
    klass = class_words(f)
    if f["auction"]:
        parts.insert(0, f"auction {human(f['auction']['start'])}–{human(f['auction']['end'])}")
    if f["lead"] and long:
        parts.append(f"lead {human(f['lead'])}")
    if f["first_close"] is not None:
        parts.append(f"{'first sale' if long else 'cover from'} {human(f['first_close'])}"
                     + (f" (done by {human(f['close_end'])})" if f["klass"] == "immediate" else ""))
    if f["cutoff"] is not None:
        parts.append(f"{'write-off' if long else 'delivery deadline'} {human(f['cutoff'])}")
    if f["liquidation"]:
        lq = f["liquidation"]
        parts.append(f"{'liquidation' if long else 'forced cover'} {human(lq['start'])}–{human(lq['end'])}"
                     + (f" ({_pct(lq['recovery'])} recovered)" if lq.get("recovery") is not None and long else ""))
    if f["done"] is not None:
        parts.append(f"{'cash back by' if long else 'liability closed by'} {human(f['done'])}")
    return f"{f['cycle']}, {klass}: " + " · ".join(parts)


def class_words(f: dict) -> str:
    if f["klass"] == "immediate":
        return ("immediate arbitrage" if f["reason"] == "now"
                else f"immediate arbitrage after a {human(f['wait'])} process lead")
    why = WORDS_UI["why_robot"][f["cycle"]].get(f["reason"])
    if not why:
        return "time-delayed"
    h = f["hold"] or {}
    return f"time-delayed ({why.format(a=human(h.get('start')), b=human(h.get('end')), gap=human(f['gap']))})"


def phase_lines(tl: dict) -> list[str]:
    out = []
    for p in tl.get("phases") or []:
        when = human(_start(p)) if not _dur(p) else f"{human(_start(p))} → {human(_end(p))}"
        bits = [p["kind"] + (f" ({p['side']})" if p.get("side") else "")]
        if p.get("how"):
            bits.append(p["how"])
        if p.get("venue"):
            bits.append(p["venue"])
        if p.get("probability") is not None:
            bits.append(f"p {_pct(p['probability'])}")
        if p.get("share") is not None:
            bits.append(f"{_pct(p['share'])} by the end")
        if p.get("recovery") is not None:
            bits.append(f"recovery {_pct(p['recovery'])}")
        out.append(f"{when}: {', '.join(bits)} — {p.get('label')}" + (f" (step {p['step']})" if p.get("step") else "")
                   + (f"; {p['note']}" if p.get("note") else ""))
    return out



LANES = {"long": ("buy", "lead", "sellable", "hold", "sell", "writeoff", "cash"),
         "short": ("sell", "liability", "hold", "buy", "lead", "sellable", "writeoff", "cash")}


def _lane(p: dict) -> str:
    k = p.get("kind")
    if k == "auction":
        return "buy" if p.get("side") == "buy" else "sell"
    return {"acquire": "buy", "sell": "sell", "lead": "lead", "hold": "hold", "sellable": "sellable",
            "liability": "liability", "cutoff": "writeoff", "liquidate": "writeoff", "settle": "cash"}.get(k, "lead")


def _style(p: dict, long: bool) -> tuple[str, str, str]:
    """(style — the legend's key, shape bar | down | up | point | line, tone) of a phase."""
    k, how, dur = p.get("kind"), p.get("how"), _dur(p)
    lane = _lane(p)
    tone = {"buy": "buy", "sell": "sell", "lead": "lead", "hold": "hold", "sellable": "ready", "liability": "risk",
            "writeoff": "risk", "cash": "cash"}[lane]
    if k == "hold":
        return "hold", "bar", tone
    if k == "auction":
        return "auction", "bar", tone
    if k == "liquidate":
        return "liquidate", ("down" if how == "over_time" else "bar"), "liq"
    if k == "cutoff":
        return "cutoff", "line", "risk"
    if k == "sellable":
        name = "sellable" if long else "delivered"
        return (name, "point", tone) if dur == 0 else ("ramp", "up", tone)
    if k in ("acquire", "sell"):
        if how == "over_time":
            down = (k == "sell") == long
            return "over_time", ("down" if down else "up"), tone
        if how == "one_off":
            return "one_off", ("point" if dur == 0 else "bar"), tone
        return "immediate", ("point" if dur == 0 else "bar"), tone
    if k == "liability":
        return "liability", "bar", tone
    if k == "settle":
        return "settle", "bar", tone
    return "lead", ("point" if dur == 0 else "bar"), tone


def _badge(p: dict) -> str:
    u = WORDS_UI
    if p.get("kind") == "cutoff" and p.get("recovery") is not None:
        return u["badge_zero"] if not p["recovery"] else u["badge_recovery"].format(pct=_pct(p["recovery"]))
    if p.get("recovery") is not None:
        return u["badge_recovery"].format(pct=_pct(p["recovery"]))
    if p.get("probability") is not None:
        return u["badge_p"].format(pct=_pct(p["probability"]))
    if p.get("share") is not None:
        return u["badge_share"].format(pct=_pct(p["share"]))
    return ""


def _why(f: dict, cyc: str, mask: Callable[[Any], str]) -> str:
    w = WORDS_UI["why"][cyc].get(f["reason"]) or WORDS_UI["why"][cyc][None]
    h = f["hold"] or {}
    venue = WORDS_UI["venue"].get(f["venue"] or "")
    return w.format(label=f"“{mask(h.get('label'))}”", when=f"{human(h.get('start'))} → {human(h.get('end'))}",
                    venue=f" ({venue})" if venue else "", gap=human(f["gap"]))


def _write_off_k() -> float:
    try:
        from . import instrument
        return float(instrument.WRITE_OFF_K)
    except Exception:
        return WRITE_OFF_K_DEFAULT


def _grace() -> str:
    return _pct(max(0.0, _write_off_k() - 1.0))


def freeze_marker(limit: Any) -> dict | None:
    """The plot's capital-freeze marker {at, label, tip} from the business's capital freeze control H (seconds, or {at | seconds, label?, tip?}) — None without one."""
    if isinstance(limit, dict):
        at = _real(limit.get("at") if limit.get("at") is not None else limit.get("seconds"))
        given = limit
    else:
        at, given = _real(limit), {}
    if at is None or at <= 0:
        return None
    k = _write_off_k()
    u = WORDS_UI
    return {"at": at, "label": given.get("label") or u["freeze_label"].format(t=human(at)),
            "tip": given.get("tip") or u["freeze_tip"].format(t=human(at), limit=human(at * k), pct=_grace())}


def view(tl: dict | None, *, mask: Callable[[Any], str] = lambda t: str(t or ""), draft_words: str | None = None,
         state: str = "recorded", freeze_limit: Any = None, route: dict | None = None) -> dict:
    u = WORDS_UI
    words = {k: u[k] for k in ("scale", "linear", "log", "linear_tip", "log_tip", "reset", "reset_tip", "hint", "axis",
                               "axis_log", "units", "unit_names")}
    if not tl:
        return {"state": "none", "title": u["title"], "empty": u["empty"], "phases": [], "words": words, "route": route}
    cyc = "short" if tl.get("cycle") == "short" else "long"
    long = cyc == "long"
    f = facts(tl)
    kinds, lanes_w = u["kinds"][cyc], u["lanes"][cyc]
    phases = []
    for i, p in enumerate(sorted(tl.get("phases") or [], key=lambda x: _start(x))):
        style, shape, tone = _style(p, long)
        start, end = _start(p), _end(p)
        when = (u["at"].format(t=human(start)) if end == start
                else u["from_to"].format(a=human(start), b=human(end), d=human(end - start)))
        kind_label = kinds.get(p.get("kind"), p.get("kind") or "")
        if p.get("kind") == "auction" and p.get("side"):
            kind_label = f"{kind_label} ({u['side'][p['side']]})"
        how = " · ".join(x for x in (u["how"].get(p.get("how"), ""), u["venue"].get(p.get("venue"), "")) if x)
        badge = _badge(p)
        label = mask(p.get("label"))
        note = mask(p.get("note"))
        step = p.get("step")
        tip = f"{kind_label}: {label} — {when}" + "".join(f" · {x}" for x in (how, badge) if x) \
            + (f" · {u['step'].format(n=step)}" if step else "") + (f". {note}" if note else "")
        phases.append({"i": i, "kind": p.get("kind"), "lane": _lane(p), "style": style, "shape": shape, "tone": tone,
                       "start": start, "end": end, "point": end == start, "label": label, "badge": badge,
                       "kind_label": kind_label, "how": how, "when": when, "step": step, "note": note, "tip": tip,
                       "share": p.get("share")})
    present = {p["lane"] for p in phases if p["shape"] != "line"} | ({"writeoff"} if f["liquidation"] else set())
    lanes = [{"key": k, "label": lanes_w[k]} for k in LANES[cyc] if k in present]
    if not lanes:
        lanes = [{"key": "writeoff", "label": lanes_w["writeoff"]}]
    seen, legend = set(), []
    for p in phases:
        if p["style"] in seen:
            continue
        seen.add(p["style"])
        word, tip = u["legend"][p["style"]]
        legend.append({"key": p["style"], "label": word, "tip": tip, "shape": p["shape"], "tone": p["tone"],
                       "dashed": p["style"] == "one_off", "hatch": p["style"] == "auction"})
    fl = freeze_marker(freeze_limit)
    if fl:
        word, tip = u["legend"]["freeze"]
        legend.append({"key": "freeze", "label": word, "tip": tip, "shape": "line", "tone": "freeze",
                       "dashed": False, "hatch": False})
    figs = u["figures"]
    figures = []
    if f["auction"]:
        figures.append({"key": "auction", "label": figs["auction"],
                        "value": f"{human(f['auction']['start'])} → {human(f['auction']['end'])}"})
    if long and f["lead"]:
        figures.append({"key": "lead", "label": figs["lead"], "value": human(f["lead"])})
    if f["hold"]:
        figures.append({"key": "hold", "label": figs["hold"],
                        "value": f"{human(f['hold']['start'])} → {human(f['hold']['end'])}"})
    if f["first_close"] is not None:
        figures.append({"key": "first", "label": figs["first_long" if long else "first_short"],
                        "value": human(f["first_close"])})
    if f["cutoff"] is not None:
        figures.append({"key": "cutoff", "label": figs["cutoff_long" if long else "cutoff_short"],
                        "value": human(f["cutoff"])})
    if f["liquidation"]:
        lq = f["liquidation"]
        d = human(lq["end"] - lq["start"])
        figures.append({"key": "liquidation", "label": figs["liquidation" if long else "forced"],
                        "value": u["liquidation_value"].format(d=d, pct=_pct(lq["recovery"]))
                        if lq.get("recovery") is not None and long else d})
    if f["done"] is not None:
        figures.append({"key": "done", "label": figs["cash" if long else "closed"], "value": human(f["done"])})
    if f["freeze"] is not None:
        figures.append({"key": "freeze", "label": figs["freeze"],
                        "value": human(f["freeze"]) if f["freeze"] > 0 else u["freeze_none"]})
    klass = f["klass"]
    class_label = u["class"][klass]
    if klass == "immediate" and f["reason"] == "now":
        line = u["class_line"]["immediate"].format(close=human(f["close_end"]) if f["close_end"] else "0")
    elif klass == "immediate":
        class_label = u["class_lead"].format(wait=human(f["wait"]))
        line = u["class_line"][f"immediate_lead_{cyc}"].format(first=human(f["first_close"]), wait=human(f["wait"]))
    else:
        key = f"delayed_{cyc}" + ("" if f["cutoff"] is not None else "_nocut")
        line = u["class_line"][key].format(why=_why(f, cyc, mask), first=human(f["first_close"]),
                                           cut=human(f["cutoff"]))
    lo, hi = f["span"]
    log = klass == "immediate" and (hi - lo) > 100 * max(f["close_end"] or 0, 1)
    span = [lo, max(hi, fl["at"]) if fl else hi]
    if fl and span[1] - lo > FREEZE_LOG_RATIO * max(hi - lo, 1):
        log = True
    clock = mask(tl.get("clock"))
    return {
        "state": state, "title": u["title"], "empty": None,
        "cycle": cyc, "cycle_label": u["cycle"][cyc], "cycle_tip": u["cycle_tip"][cyc],
        "klass": klass, "reason": f["reason"], "class_label": class_label, "class_tip": u["class_tip"][klass],
        "class_line": line,
        "draft_line": u["draft_line"].format(words=draft_words) if state == "draft" and draft_words else None,
        "clock": clock, "figures": figures, "lanes": lanes, "phases": phases,
        "cutoff": ({"at": f["cutoff"], "label": u["cutoff_label"][cyc].format(t=human(f["cutoff"]))}
                   if f["cutoff"] is not None else None),
        "freeze_limit": fl,
        "zero": {"at": 0, "label": u["zero"].format(clock=clock) if clock else u["zero_short"]},
        "span": span, "scale_default": "log" if log else "linear", "legend": legend, "words": words,
        "aria": u["aria"].format(cycle=u["cycle"][cyc], klass=class_label, n=len(phases), lo=human(lo),
                                 hi=human(hi)),
        "route": route,
    }



def _word(v: Any) -> str:
    s = str(v or "").replace("_", " ")
    return s[:1].upper() + s[1:]


def _version(b: dict, built: bool) -> dict | None:
    from . import instrument
    if built and instrument._pending_change(b["id"]):
        return instrument._built_version(b["id"])
    return instrument.current(b["id"])


def instrument_of(b: dict, *, built: bool = False) -> dict | None:
    try:
        from . import instrument
        cur = _version(b, built)
        if not cur:
            return None
        g = instrument.grammar()
        row = g.resolve(cur["route"])[0]
        if not row:
            return None
        fam = g.family(row["family"]) or {}
        fields = g.catalog.get("fields") or {}
        labels = g.words.get("valueLabels") or {}
        info = (g.words.get("baseInfo") or {}).get(row["base"]) or {}
        params = cur.get("params") if isinstance(cur.get("params"), dict) else {}
        terms: dict[str, float] = {}
        for k in TIME_TERMS:
            x = _real(params.get(k))
            unit = TERM_UNITS.get(str((g.params.get(k) or {}).get("unit") or ""))
            if x is not None and x > 0 and unit:
                terms[k] = min(x * unit, float(SPAN_MAX))
        ops = [x.strip() for x in str(row.get("operations") or "").split(">") if x.strip()]
        op_text = (fields.get("operations") or {}).get("values") or {}
        close = row.get("close_rule") or ""
        exit_ = _exit_of(cur.get("exit_policy"), row)
        return {"route": row["id"], "shortname": row["shortname"], "family": row["family"],
                "title": fam.get("title") or row["family"], "name": instrument.title_of(row), "base": row["base"],
                "base_title": info.get("title") or row["base"], "base_blurb": info.get("blurb") or "",
                "short": row["base"] == "short.cover", "ops": ops,
                "ops_label": " → ".join(_word(x) for x in ops), "op_tips": {x: op_text.get(x) or "" for x in ops},
                "close_rule": close, "close_label": (labels.get("close_rule") or {}).get(close) or _word(close),
                "close_text": ((fields.get("close_rule") or {}).get("values") or {}).get(close) or "",
                "cash_text": ((fields.get("cash_return") or {}).get("values") or {}).get(row.get("cash_return")) or "",
                "params": params, "h": terms.get("H_days"), "terms": terms, "exit": exit_}
    except Exception:
        return None


EXIT_AT_ONCE = ("immediate",)


def _exit_of(pol: Any, row: dict) -> dict | None:
    """The version's exit policy in brief (instrument_of's `exit`): its profile and choices, its binding status and a summary — None without one."""
    try:
        if not isinstance(pol, dict) or not pol.get("profile"):
            return None
        from . import exit_policy, instrument
        g = instrument.grammar()
        rep = exit_policy.report(pol, family=g.family(row["family"]), sell=g.sells[g.si[row["sell_bundle"]]],
                                 stored=True)
        ex = str(pol.get("execution") or "")
        return {"profile": pol.get("profile"), "reference": pol.get("reference"), "update": pol.get("update"),
                "execution": ex, "binding_status": rep["binding_status"] if not rep["validation_errors"] and
                not rep["conflict"] else "invalid", "summary": exit_policy.summary(pol),
                "at_once": ex in EXIT_AT_ONCE, "over_time": bool(ex) and ex not in EXIT_AT_ONCE}
    except Exception:
        return None


def route_view(inst: dict | None) -> dict | None:
    if not inst:
        return None
    u = WORDS_UI["route"]
    steps = [{"key": "open", "label": u["open"].get(inst["base"], inst["base_title"]), "tip": inst["base_blurb"]}]
    steps += [{"key": op, "label": _word(op), "tip": inst["op_tips"].get(op) or ""} for op in inst["ops"]]
    h = inst["h"]
    if h:
        hv = {"label": u["h"].format(t=human(h)), "none": False,
              "tip": u["h_tip"].format(t=human(h), limit=human(h * _write_off_k()), pct=_grace())}
    else:
        hv = {"label": u["h_none"], "none": True, "tip": u["h_none_tip"]}
    return {"label": u["label"], "tip": u["tip"].format(name=inst["name"]), "route": inst["route"],
            "shortname": inst["shortname"], "base": inst["base"], "steps": steps,
            "close": {"label": u["close"].format(close=inst["close_label"]),
                      "tip": " ".join(x for x in (inst["close_text"], inst["cash_text"]) if x)},
            "h": hv}


def _ph(kind: str, label: str, start: float, duration: float = 0.0, **kw: Any) -> dict:
    """A draft phase (stored form: seconds)."""
    out: dict[str, Any] = {"kind": kind, "label": label, "start": _num(start), "duration": _num(duration)}
    out.update({k: v for k, v in kw.items() if v is not None})
    return out


def _term_name(k: str) -> str:
    return _word(re.sub(r"_(days|hours|seconds)$", "", k))


def _ops_rest(inst: dict) -> str:
    return " → ".join(_word(x) for x in inst["ops"] if x != "hold")


def _draft_now(inst: dict) -> dict:
    u = WORDS_UI
    terms, h, ops = inst["terms"], inst["h"], inst["ops_label"]
    ttl = terms.get("quote_ttl_seconds") or 0.0
    if inst["short"]:
        phases = [_ph("sell", u["draft_open"]["short.cover"], 0, how="immediate"),
                  _ph("acquire", u["draft_cover_now"].format(ops=ops), 0, ttl, how="immediate")]
        d = next((terms[k] for k in DELIVERY_TERMS if terms.get(k) and (not h or ttl + terms[k] < h)), None)
        if d:
            phases += [_ph("liability", u["draft_owe"], 0, ttl + d),
                       _ph("lead", u["draft_delivery"].format(t=human(d)), ttl, d)]
    else:
        phases = [_ph("acquire", u["draft_open"].get(inst["base"], u["draft_buy"]), 0, how="immediate"),
                  _ph("sell", u["draft_match"].format(ops=ops), 0, ttl, how="immediate")]
    if h:
        phases.append(_ph("cutoff", u["draft_cut_now"], h))
    return {"cycle": "short" if inst["short"] else "long",
            "clock": u["draft_clock_base"].get(inst["base"], u["draft_clock"]), "phases": phases}


def _draft_long(inst: dict, end: float) -> dict:
    u = WORDS_UI
    terms, close = inst["terms"], inst["close_rule"]
    phases = [_ph("acquire", u["draft_open"].get(inst["base"], u["draft_buy"]), 0, how="immediate")]
    t = 0.0
    a = terms.get("auction_days")
    if a and a < end:
        phases.append(_ph("auction", u["draft_auction"].format(t=human(a)), 0, a, side="buy"))
        t = a
    for k in LEAD_TERMS:
        d = terms.get(k)
        if d and t + d < end:
            phases.append(_ph("lead", u["draft_term"].format(name=_term_name(k), t=human(d)), t, d))
            t += d
    if t > 0:
        phases.append(_ph("sellable", u["draft_ready"], t))
    ws, we = terms.get("window_start_days"), terms.get("window_end_days")
    s0 = t
    if ws and t < ws < end:
        phases.append(_ph("hold", u["draft_window_wait"], t, ws - t))
        s0 = ws
    s1 = we if we and s0 < we < end else end
    if close == "at_h":
        rest = _ops_rest(inst)
        if end > s0:
            phases.append(_ph("hold", u["draft_hold_ops"].format(ops=rest) if rest else u["draft_hold"], s0, end - s0))
        phases.append(_ph("sell", u["draft_exit_at_h"], end, how="immediate"))
    else:
        phases.append(_ph("sell", u["draft_exit"].format(ops=inst["ops_label"], close=inst["close_label"]), s0, s1 - s0,
                          how="one_off" if close == "trigger_or_h" else "over_time"))
    phases.append(_ph("cutoff", u["draft_cut_long"], end))
    return {"cycle": "long", "clock": u["draft_clock_base"].get(inst["base"], u["draft_clock"]), "phases": phases}


def _draft_short(inst: dict, end: float) -> dict:
    u = WORDS_UI
    terms, close = inst["terms"], inst["close_rule"]
    phases = [_ph("sell", u["draft_open"]["short.cover"], 0, how="immediate"), _ph("liability", u["draft_owe"], 0, end)]
    d = next((terms[k] for k in DELIVERY_TERMS if terms.get(k) and terms[k] < end), None)
    cover_end = end - d if d else end
    if close == "at_h":
        phases += [_ph("hold", u["draft_hold_short"], 0, cover_end),
                   _ph("acquire", u["draft_cover_at_h"].format(ops=inst["ops_label"]), cover_end, how="immediate")]
    else:
        phases.append(_ph("acquire", u["draft_cover"].format(ops=inst["ops_label"], close=inst["close_label"]), 0,
                          cover_end, how="one_off" if close == "trigger_or_h" else "over_time"))
    if d:
        phases.append(_ph("lead", u["draft_delivery"].format(t=human(d)), cover_end, d))
    phases.append(_ph("cutoff", u["draft_deadline"], end))
    return {"cycle": "short", "clock": u["draft_clock_base"]["short.cover"], "phases": phases}


def draft(b: dict) -> tuple[dict, str] | None:
    from . import projections
    try:
        params = b.get("params") or {}
        m = projections.CADENCE_RE.search(" ".join(str(v) for v in params.values()))
        hours, _words, _src = projections.horizon(b, None, layer="p34", prefix=m.group(1) if m else None)
    except Exception:
        hours = None
    horizon = float(hours) * HOUR if hours and hours > 0 else None
    inst = instrument_of(b, built=True)
    u = WORDS_UI
    if not inst:
        if not horizon:
            return None
        end = _num(horizon)
        tl = {"cycle": "long", "clock": u["draft_clock"], "phases": [
            {"kind": "acquire", "label": u["draft_buy"], "start": 0, "duration": 0, "how": "immediate"},
            {"kind": "sell", "label": u["draft_sell"], "start": 0, "duration": end, "how": "over_time"},
            {"kind": "cutoff", "label": u["draft_cut"], "start": end, "duration": 0}]}
        return tl, u["draft_from_horizon"].format(t=human(end))
    h = inst["h"]
    if inst["close_rule"] == "immediate":
        return _draft_now(inst), (u["draft_from_route_now"].format(name=inst["title"], close=inst["close_label"])
                                  + (u["draft_route_now_h"].format(t=human(h)) if h else ""))
    end = h or horizon
    if not end:
        return None
    words = (u["draft_from_route_h"] if h else u["draft_from_route"]).format(name=inst["title"],
                                                                           close=inst["close_label"], t=human(end))
    return (_draft_short(inst, end) if inst["short"] else _draft_long(inst, end)), words


def file_lines(tl: dict | None, cell: Callable[[Any], str]) -> list[str]:
    out = ["## The timeline", ""]
    if not tl:
        return out + [WORDS["w_missing"], ""]
    v = view(tl, mask=cell)
    out += [f"**{v['cycle_label']} — {v['class_label']}.** t = 0: {cell(tl.get('clock'))}. {v['class_line']}", ""]
    if v["figures"]:
        out += [" · ".join(f"{x['label']}: {x['value']}" for x in v["figures"]), ""]
    out += ["| When | Phase | What | How |", "|---|---|---|---|"]
    for p in v["phases"]:
        how = " · ".join(x for x in (p["how"], p["badge"], WORDS_UI["step"].format(n=p["step"]) if p["step"] else "")
                         if x)
        out.append(f"| {cell(p['when'])} | {cell(p['kind_label'])} | {cell(p['label'])}"
                   + (f" — {cell(p['note'])}" if p["note"] else "") + f" | {cell(how) or '—'} |")
    return out + [""]


def pending_of(b: dict) -> dict | None:
    from . import instrument
    try:
        c = instrument._pending_change(b["id"])
        if not c:
            return None
        cur = instrument.current(b["id"]) or {}
        new = instrument.title_of(instrument.resolve(cur.get("route"))) or cur.get("shortname") or ""
        meta = b.get("meta") or {}
        note = meta.get("instrument_change") if isinstance(meta.get("instrument_change"), dict) else {}
        mine = note.get("id") == c["id"]
        fix = (mine and not note.get("new")) or ((meta.get("instrument_fix") or {}).get("change_id") == c["id"])
        kind = ("conform" if mine and note.get("conform") else "fix" if fix else
                "terms" if mine and note.get("terms") else "route")
        old = (instrument.title_of(instrument.resolve(note.get("old"))) if mine and note.get("old") else "") or new
    except Exception:
        return None
    return {"seq": c["seq"], "new": new, "route": cur.get("route"), "kind": kind, "old": old,
            "wait": f" ({c['wait']})" if c.get("wait") else ""}


def pending_line(b: dict, inst: dict | None) -> str:
    p = pending_of(b)
    if not p:
        return ""
    if p["kind"] == "conform":
        return WORDS["instrument_pending_conform"].format(**p)
    if p["kind"] == "fix":
        return WORDS["instrument_pending_fix"].format(**p)
    if not inst:
        return WORDS["instrument_pending_first"].format(**p)
    return WORDS["instrument_pending_terms" if p["kind"] == "terms" else "instrument_pending"].format(**p)


def instrument_line(b: dict) -> str:
    inst = instrument_of(b, built=True)
    pend = pending_line(b, inst)
    if not inst:
        return pend
    close = " ".join(str(inst["close_text"] or "").split())
    close = close if len(close) <= 240 else close[:239].rstrip() + "…"
    h = inst["h"]
    hw = (WORDS["instrument_h"].format(h=human(h), limit=human(h * _write_off_k()), pct=_grace()) if h
          else WORDS["instrument_h_none"])
    line = WORDS["instrument_line"].format(name=inst["name"], route=inst["route"], base=inst["base"],
                                           base_words=inst["base_title"][:1].lower() + inst["base_title"][1:],
                                           ops=inst["ops_label"] or "—", close=inst["close_rule"],
                                           close_text=close or "—", h=hw)
    if inst.get("exit"):
        line += " " + WORDS["instrument_exit"].format(summary=inst["exit"]["summary"],
                                                      status=inst["exit"]["binding_status"])
    return f"{line} {pend}" if pend else line


def prompt_line(b: dict) -> str:
    from . import scheme
    try:
        inst = instrument_line(b)
    except Exception:
        inst = ""
    tail = f" {inst}" if inst else ""
    try:
        row = scheme.latest(b["id"])
    except Exception:
        return inst
    if not row:
        return inst
    tl = (row.get("doc") or {}).get("timeline")
    if not isinstance(tl, dict) or not tl.get("phases"):
        return ("THE TRADE'S CLOCK: the scheme has no timeline yet (another run records it — not this one): assemble "
                "this menu by business_description.md's ## Horizon and write-off." + tail)
    try:
        f = facts(tl)
        line = summary_line(tl)
    except Exception:
        return inst
    long = f["cycle"] == "long"
    if f["klass"] == "immediate" and f["reason"] == "now":
        how = ("Immediate arbitrage: both legs within " + human(f["close_end"] or 0) + " — a deal is on this menu only "
               "while both quotes stand now; its outcome is the locked spread net of fees, never a forecast.")
    elif f["klass"] == "immediate":
        how = (f"Immediate arbitrage after the process's own lead time ({human(f['wait'])}): the way out is a quoted "
               f"{'sale' if long else 'cover'} as soon as the process allows — a deal is on this menu only while both "
               "quotes stand now; its outcome is the way out's quote at that moment, net of fees — never a forecast, "
               "and nothing is held for a better price.")
    elif long:
        how = (f"Time-delayed ({class_words(f)[len('time-delayed ('):-1] if f['reason'] else 'the position stays open'}"
               "): today's deals are executable at t = 0 by this clock; a historical deal's outcome is what it sold "
               "between its sellable point and the cutoff, then the liquidation's recovery — no sale counts after the "
               "cutoff, and a deal younger than its cash-back time is not settled yet (its profit stays blank).")
    else:
        how = ("Short cycle: the sale is t = 0; a deal's outcome is the sale minus the cover bought and delivered by "
               "the deadline (after it, the forced cover) — a deal younger than its deadline is not settled yet.")
    if f["reason"] == "gap":
        how += (f" The timeline does not say why it waits {human(f['gap'])} before the "
                f"{'first sale' if long else 'cover'} (a lead time, or a hold on purpose).")
    return (f"THE TRADE'S CLOCK (the scheme's timeline — research/SCHEME.md; assemble this menu by it): {line}. {how} "
            "business_description.md's ## Horizon and write-off and the pipeline check's timing say the same delays. "
            "This menu's data says otherwise (a lead time, a cutoff the market changed)? Follow the market's facts, say "
            "so in `hcb menu ready --why`, and record the corrected timeline AFTER `hcb menu ready` (`hcb scheme "
            "report`, skills/scheme.md) — the menu comes first." + tail)


def instrument_warnings(b: dict, tl: dict | None) -> list[str]:
    if not isinstance(tl, dict) or not tl.get("phases"):
        return []
    try:
        f = facts(tl)
    except Exception:
        return []
    inst = instrument_of(b, built=True)
    if not inst:
        return []
    out: list[str] = []
    name = inst["name"]
    if inst["short"] and f["cycle"] == "long":
        out.append(WORDS["w_base_short"].format(name=name))
    elif not inst["short"] and f["cycle"] == "short":
        out.append(WORDS["w_base_long"].format(name=name, base=inst["base"],
                                               what=inst["base_title"][:1].lower() + inst["base_title"][1:]))
    if inst["close_rule"] == "immediate" and f["klass"] == "delayed":
        out.append(WORDS["w_close_immediate"].format(name=name, klass=class_words(f)))
    elif inst["close_rule"] == "at_h" and f["klass"] == "immediate":
        out.append(WORDS["w_close_at_h"].format(name=name, klass=class_words(f)))
    elif inst["close_rule"] == "exit_policy_h" and inst.get("exit"):
        x = inst["exit"]
        if x["over_time"] and f["klass"] == "immediate":
            out.append(WORDS["w_close_policy_time"].format(name=name, execution=x["execution"],
                                                           klass=class_words(f)))
        elif x["at_once"] and f["klass"] == "delayed":
            out.append(WORDS["w_close_policy_now"].format(name=name, execution=x["execution"],
                                                          klass=class_words(f)))
    h = inst["h"]
    back = f["back"] if f["back"] is not None else f["cutoff"]
    if h and back is not None and back > h + 1e-6:
        k = _write_off_k()
        past = WORDS["w_h_past"].format(pct=_grace(), limit=human(h * k)) if back > h * k + 1e-6 else ""
        out.append(WORDS["w_h_back"].format(h=human(h), back=human(back), past=past))
    return out


def timing_warning(b: dict, tl: dict | None) -> str | None:
    if not tl or tl.get("cycle") != "long":
        return None
    from . import applicability
    try:
        ref = applicability.timing_ref(b)
    except Exception:
        return None
    hours = _real((ref or {}).get("t_unit_hours"))
    if not ref or not hours or hours <= 0:
        return None
    t = hours * HOUR
    e, l_ = float(ref["earliest_exit_T"]) * t, float(ref["latest_exit_T"]) * t
    f = facts(tl)
    first, cut = f["first_close"], f["cutoff"]

    def off(a: float, b_: float) -> bool:
        return abs(a - b_) > max(t, 0.25 * max(abs(a), abs(b_)))
    if first is None or not (off(first, e) or (cut is not None and off(cut, l_))):
        return None
    return WORDS["timing"].format(e=human(e), l=human(l_), first=human(first),
                                  cut=human(cut) if cut is not None else "—")


EXAMPLE = {
    "cycle": "long",
    "clock": "the member pays the cart during the h10 session",
    "phases": [
        {"kind": "acquire", "label": "The cart is paid at the desk's ask", "start": "0", "duration": "0",
         "how": "immediate", "venue": "market_maker", "step": 4},
        {"kind": "lead", "label": "The order is filled at the session close", "start": "0", "duration": "10h"},
        {"kind": "sellable", "label": "The units are in the inventory", "start": "10h"},
        {"kind": "sell", "label": "The desk's demand buys units each session", "start": "10h", "duration": "80h",
         "how": "over_time", "venue": "find_customer", "share": 0.7, "step": 5},
        {"kind": "cutoff", "label": "The 8-session horizon ends", "start": "90h", "recovery": 0,
         "note": "what is unsold is written off to zero"},
    ],
}
