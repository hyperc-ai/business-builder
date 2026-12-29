from __future__ import annotations

import collections
import math
import pathlib
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import db, events, p34, unsettled
from . import workflow_schema

router = APIRouter()

READ_COLS = ("key", "T", "qty", "unit_cost", "unit_price", "profit", "label_source", "label_method",
             "historically_chosen", "historically_available")
SALES_COLS = ("key", "T", "qty", "price", "sale_source", "sale_method")
SIDE_COLS = ("label_source", "label_method", "p34", "blank", "p34_open")
SALE_SIDE_COLS = ("sale_source", "sale_method", "p34")
MENU_ROWS_MAX = 200_000
LIST_MAX = 200
PAGE_DEFAULT = 50
PAGE_MAX = 200
DEAL_ROWS_MAX = 500
CACHE_KEPT = 32
CACHE_ROWS_KEPT = 200_000
SUMMARIES_KEPT = 4
CANDIDATES = 4
LINE_CANDIDATES = 400
MENUS_KEPT = 4
DEALS_KEPT = 100_000
BATCH = 65536
SORTS = ("profit", "key", "cost", "sold")
CLASS_ORDER = ("ours", "observed", "calculated", "speculated", "unstated")
TRUE = {"1", "1.0", "true", "yes", "y", "t"}
VIEWS = ("in_use", "next")
SHAPED = {"learned": {}, "as_sent": {}, "left_out": {}, "blank": {"method": {}}, "deal_parts": {},
          "if_learned": {"learned": {}}, "label_signs": {}, "label_signs_if_unsettled_learned": {}}
FITS_LISTED = 20

P34_INCOMPLETE, P34_UNSETTLED, P34_COMPUTED = 1, 2, 3
BLANK_POLICY, BLANK_METHOD, BLANK_RISK = 1, 2, 3
SALE_NOT_COUNTED, SALE_UNKNOWN_KEY = 1, 2

PARTS = (
    {"id": "profit", "label": "Learned: profit", "var": "--green",
     "tip": "Deals whose outcome P34 learns is profitable (> 0)"},
    {"id": "even", "label": "Learned: break-even", "var": "--blue", "tip": "Deals whose outcome P34 learns is exactly 0"},
    {"id": "loss", "label": "Learned: loss", "var": "--red", "tip": "Deals whose outcome P34 learns is a loss (< 0)"},
    {"id": "computed", "label": "P34 computes", "var": "--violet",
     "tip": "Deals whose outcomes are all on options P34 computes itself from the sales tape (an option the business "
            "did not take, when it took another): sent, and ignored"},
    {"id": "blank", "label": "Left blank", "var": "--gold",
     "tip": "Deals whose outcomes this request left blank: your outcome policy, your leave-blank list or your risk "
            "setting"},
    {"id": "dropped", "label": "Dropped", "var": "--ink2",
     "tip": "Deals whose rows P34 drops first: no T or quantity"},
    {"id": "none", "label": "No outcome", "var": "--ink3", "tip": "Deals sent without an outcome at any quantity"},
)

WORDS = {
    "title": "History sent to P34",
    "text": ("Every historical menu of this request, newest first, {how} — unsettled menus included: they are sent, "
             "and P34 leaves them out until they are written off. Open a menu to see its deals: what P34 learns from "
             "each one, and why it learns nothing from the others."),
    "text_learned": ("Every historical menu of this request, newest first, {how} — unsettled menus included: they are "
                     "sent, and P34 learns them as open outcomes until they are written off. Open a menu to see its "
                     "deals: what P34 learns from each one, and why it learns nothing from the others."),
    "text_plain": ("Every historical menu of this request, newest first, {how}. Open a menu to see its deals: what "
                   "P34 learns from each one, and why it learns nothing from the others."),
    "how": {"in_use": "as it was sent to P34", "fit": "as it was sent to P34", "next": "as the next build sends it "
            "to P34", "rid": "as the app kept it to send to P34"},
    "outcomes": ("{n} outcome", "{n} outcomes"),
    "losses": ("{n} loss", "{n} losses"),
    "view_ours": "Our menus",
    "view_ours_tip": "This business's own menus: their steps, offers and P34 fit attempts",
    "view_history": "History P34 learns from",
    "view_history_tip": ("The historical menus of the request sent to P34, as the app kept it: what P34 learns from "
                         "each, with their deals and outcomes"),
    "view_analyst": "Advanced Analytics",
    "view_analyst_tip": ("Explore this business's data as an analyst: every feature and what it means, statistics, "
                         "plots, sales lanes, item history and the raw files — read only, with a prompt for your agent"),
    "what_context": "What the model in use learned: the request built {built} for context {ctx}",
    "what_fit_in_use": "What the model in use learned: the request built {built} for {fit}",
    "what_next": "What the next build sends P34: the request prepared {built}",
    "what_fit": "What {fit} was sent: the request built {built}",
    "what_fit_context": "What {fit} learned from: the request built {built} for the context it reused",
    "what_rid": "The request built {built}",
    "portfolio": "; Portfolio #{tid} came from it",
    "switch": {"in_use": "Model in use", "next": "Next build"},
    "switch_tip": {"in_use": "The request the model the next fit uses learned from",
                   "next": "The request the business would send P34 now"},
    "fits_label": "Or the request of",
    "fits_pick": "a past fit…",
    "fit_not_kept": " (not kept)",
    "prepare": "Prepare now",
    "prepare_tip": "Build the next request (no P34 cost) and ask P34's free /validate to confirm it",
    "confirm_now": "Ask P34 to confirm",
    "confirm_now_tip": "Send this prepared request to P34's free /validate: its parse report confirms this page",
    "preparing": "preparing since {at}",
    "prepare_failed": "The last preparation did not finish: {why}",
    "prepare_refused": "P34's check of the prepared request found: {why}",
    "prepare_held": "The app's check of the outcomes holds the prepared request — nothing was sent to P34: {why}",
    "prepare_busy": "A preparation is already running (since {at})",
    "menus_n": ("{n} menu", "{n} menus"),
    "settled_n": ("{n} settled menu", "{n} settled menus"),
    "dates_n": ("{n} date", "{n} dates"),
    "totals": "P34 learns {labelled} ({losses}) from {settled}",
    "totals_plain": "P34 learns {labelled} ({losses}) from {menus}",
    "totals_late": (" · {u} unsettled menu sent, left out {until}", " · {u} unsettled menus sent, left out, the oldest "
                    "{until}"),
    "totals_learned": ("P34 learns {labelled} ({losses}) from {menus}, the unsettled one as an open outcome "
                       "(unsettled {until})", "P34 learns {labelled} ({losses}) from {menus}, the {u} unsettled ones "
                       "as open outcomes (the oldest unsettled {until})"),
    "left_out": "Not learned: {parts}",
    "left_out_parts": {"computed": ("{n} outcome on an option P34 computes from the sales tape",
                                    "{n} outcomes on options P34 computes from the sales tape"),
                       "blank": ("{n} outcome left blank ({why})", "{n} outcomes left blank ({why})"),
                       "incomplete": ("{n} incomplete row P34 drops", "{n} incomplete rows P34 drops"),
                       "none": ("{n} option row without an outcome", "{n} option rows without an outcome")},
    "blank_why": {"policy": "your outcome policy: {n}", "method": "{method}: {n}", "risk": "your risk setting: {n}"},
    "before_sent": "Left out before it was sent: {parts}",
    "before_parts": {"window": ("{n} older settled menu ({dates}) — your fit data amount",
                                "{n} older settled menus ({dates}) — your fit data amount"),
                     "refs": ("{n} menu of reference sets your risk setting switches off",
                              "{n} menus of reference sets your risk setting switches off")},
    "menu": "Menu {id}",
    "menu_blank": "Menu without an id",
    "sub": "{T} · {rows} option rows · {keys} deals",
    "profit_share": "{share}% profitable",
    "profit_empty": "no outcome learned",
    "profit_tip": ("{profitable} of the {labelled} outcomes P34 learns from this menu are profitable (> 0). Zero "
                   "outcomes count in the denominator."),
    "menu_total": "total {sum}",
    "outcome_label": ("P34 learns the outcome of {ldeals} of {deals} deals — {labelled} of {rows} option rows "
                      "({profits} profitable, {losses}, {even} break-even)"),
    "outcome_more": " · {parts}",
    "outcome_sent": "{labelled} of {rows} option rows ({profits} profitable, {losses}, {even} break-even)",
    "histogram_note": ("Distributions count this menu's deals, once each, before search or pagination — a deal's "
                       "cost and price are those of the quantity its outcome comes from. Green: a profitable outcome "
                       "P34 learns; red: a loss; blue: zero; grey: no outcome P34 learns at any quantity. Zero is marked "
                       "only when it occurs inside the displayed range. Extreme tails stay counted in the marked end "
                       "bins. Hover for the population, range and values."),
    "empty": {"label": "No historical menus in this request",
              "text": "The request holds the current menu only: the robot builds data/menus — the history P34 learns "
                      "from."},
    "empty_states": {
        "before": {"label": "Built before this page kept its requests",
                   "text": "built before this page kept its requests; the next build shows here — or switch to the "
                           "next build and prepare it now"},
        "none": {"label": "No P34 model yet",
                 "text": "No P34 fit of this business has completed and no context of it is ready yet: the request "
                         "its first model learns from shows here then — or switch to the next build and prepare it "
                         "now"},
        "unreadable": {"label": "This request's summary cannot be read",
                       "text": "The request is kept, but its summary.json cannot be read, so this page cannot list its "
                               "menus; what is sent to P34 is the request's own files, checked against the hashes "
                               "its build recorded"},
        "not_kept": {"label": "Not kept",
                     "text": "This request is no longer kept: a newer build of the same settings replaces one "
                             "that is not in use and was not used for an hour; housekeeping keeps the requests in "
                             "use, each business's newest and the recently used ones (when space runs low, only "
                             "those in use and those used in the last hour); and a request whose files changed on "
                             "disk is deleted before anything is sent"},
        "not_prepared": {"label": "The next build is not prepared yet",
                         "text": "Prepare now builds it (no P34 cost) and asks P34's free /validate to confirm it"},
        "counting": {"label": "Naming the next build",
                     "text": "The history's menus are being counted to name the request the business would send "
                             "now — this page asks again in a moment"},
        "no_request": {"label": "No request can be made",
                       "text": "The business has no history tables to send yet: the robot builds data/menus"},
    },
    "empty_unreadable": {"label": "The history cannot be read just now",
                         "text": "data/menus may be being rewritten — try again in a moment."},
    "not_kept": "That request is no longer kept",
    "damaged": "This request's files are damaged — it is rebuilt before anything is sent",
    "unreadable_files": "This request's files cannot be read here; their bytes are still those its build recorded",
    "gone": "Menu {id} is no longer in data/menus — the robot rebuilt the history since",
    "gone_request": "Menu {id} is not in this request",
    "elsewhere": "Menu {id} is not in the model in use's request: shown from {what}",
    "elsewhere_unread": {
        "unreadable": "The model in use's request cannot be read (its summary.json): menu {id} is shown from {what}",
        "not_kept": "The model in use's request is no longer kept: menu {id} is shown from {what}",
        "before": "The model in use was built before this page kept its requests: menu {id} is shown from {what}",
        "none": "No P34 model of this business yet: menu {id} is shown from {what}"},
    "elsewhere_next": "the next build",
    "elsewhere_rid": "the request built {built}",
    "policy": {"all": "Outcomes sent to P34: all of them",
               "observed": ("Outcomes sent to P34: observed, calculated and ours only — speculated and not-classified "
                            "outcomes were left blank in what P34 is sent (each such option says so below), and "
                            "speculated sales rows were left out of it")},
    "policy_blank": {"all": ("Outcomes sent to P34: all but those labelled by {methods} — the member leaves those "
                             "methods blank: their outcomes were left blank in what P34 is sent (each such option "
                             "says so below), and the reconstructed (speculated) sales rows naming them were left out "
                             "of it (recorded sales stay on the tape)"),
                     "observed": (" — and the outcomes labelled by {methods} too (left blank by the member)")},
    "policy_risk": (". Your risk settings leave more out ({settings}): each outcome they left blank says so below — "
                    "the Risk tab counts what they cut"),
    "header": "T unit: {t_unit} · horizon: {horizon} · {currency} · {file}",
    "header_tip": "T unit: {t_unit} · horizon: {horizon}",
    "header_bare": "{currency} · {file}",
    "header_file": "request {rid}",
    "deals": "{n} deals · {rows} option rows",
    "menu_learned": "P34 learns {labelled} from this menu ({profits} profitable, {losses}, {even} break-even)",
    "found": "{total} of {n} deals match “{q}”",
    "capped": "The first {n} option rows of this menu are shown",
    "prev": "‹ Older", "next": "Newer ›",
    "prev_tip": "The menu before this one (← key)", "next_tip": "The menu after this one (→ key)",
    "list_prev": "‹ Newer menus", "list_next": "Older menus ›",
    "list_range": "{a}–{b} of {n}",
    "pick": "Choose a historical menu",
    "fit_label": "attempt #{seq} of menu #{menu}",
    "fit_label_bare": "fit {id}",
    "columns": {"deal": "Deal", "link": "Link", "options": "Options", "cost": "Unit cost", "price": "Unit price",
                "chosen": "Chosen", "outcome": "Outcome", "sold": "Sold", "predicted": "Predicted", "ours": "Ours"},
    "column_tips": {
        "deal": ("The deal's title (from the unit catalogue as it is now, else a grouped business's line title from "
                 "data/line_members as it is now: not part of the request) over its key"),
        "link": "The deal on the market, when the catalogue has a link",
        "options": "Its quantity options (rows of the menu) and their range",
        "cost": "Unit cost (its lowest–highest when the options differ)",
        "price": "Unit price (its lowest–highest when the options differ)",
        "chosen": "The quantity the business took then (historically_chosen) — “not recorded” when the request has no "
                  "such column",
        "outcome": "The outcome P34 learns from the deal — the chosen option's, else the best-sourced one — with how it "
                   "was obtained; else what P34 does with its options. Never computed here",
        "sold": "What the sales tape sent with this request records for this key: units sold and revenue",
        "predicted": "P34's prediction for this key in one of this business's fits (quantity, profit)",
        "ours": "One of this business's own portfolios had this deal"},
    "not_recorded": "not recorded",
    "none": "—",
    "no_outcome": "no outcome",
    "code": {"learned": "P34 learns it",
             "incomplete": "P34 drops this row: no {what}",
             "unsettled": "Unsettled: P34 leaves this menu out {until}",
             "unsettled_learned": "Unsettled {until}: P34 learns it as an open outcome",
             "unsettled_learned_past": "Unsettled when this history was written ({until}); P34 learns it as an "
                                       "open outcome",
             "computed": "P34 computes this option from the sales tape",
             "policy": "left blank: your outcome policy",
             "method": "left blank: {method} is on your leave-blank list",
             "risk": "left blank: your risk setting",
             "none": ""},
    "sale_code": {"counted": "P34 counts it",
                  "not_counted": "not counted: its key is only in unsettled menus",
                  "counted_open": "P34 counts it (its key's unsettled menus are learned as open outcomes)",
                  "unknown": "P34 drops it: its key is in no menu sent"},
    "sold_late": ("{n} of {rows} row not counted (its key is only in unsettled menus)",
                  "{n} of {rows} rows not counted (their key is only in unsettled menus)"),
    "class": {"observed": "observed", "calculated": "calculated", "speculated": "speculated", "ours": "ours",
              "unstated": "not classified", "none": "no outcome"},
    "at_qty": "{profit} at {qty}",
    "per_unit": "{v} a unit",
    "best": "best {profit} at {qty}",
    "worst": "worst {profit} at {qty}",
    "sold": "{units} sold · {revenue}",
    "sold_units": "{units} sold",
    "sold_tip": "{rows} sales-tape rows for this key ({source}) — the tape has no menu: every sale of the key",
    "predicted": "{qty} · {profit}",
    "predicted_tip": "P34's prediction in {fit}",
    "ours": "#{tid} · {status}",
    "ours_tip": "Portfolio #{tid} ({status}) had this deal",
    "other_menu": " · same key, a later menu",
    "predicted_other_tip": ("P34's prediction in {fit} — for a later menu that reused this key: this menu was already "
                            "in the history that fit was sent"),
    "ours_other_tip": ("Portfolio #{tid} ({status}) had this key — for a later menu that reused it: this menu was "
                       "already in the history its fit was sent"),
    "sorts": [{"id": "profit", "label": "Outcome"}, {"id": "key", "label": "Key"}, {"id": "cost", "label": "Unit cost"},
              {"id": "sold", "label": "Sold"}],
    "sort_label": "Sort by",
    "search": {"placeholder": "Search a key or a title…", "tip": "Show only the deals whose key or title contains it"},
    "pager": {"prev": "‹ Prev", "next": "Next ›", "prev_tip": "The previous page of deals",
              "next_tip": "The next page of deals", "range": "{a}–{b} of {n}"},
    "link": "↗", "link_tip": "Open this deal on the market (a new tab)",
    "deal_tip": "Its quantity options and its sales rows",
    "no_deals": {"label": "No deal matches", "text": "Try another part of a key or a title."},
    "deal_title": "Deal {key}",
    "deal_options": "Its options in menu {menu}",
    "deal_sales": "Its sales-tape rows (every sale of this key sent with this request)",
    "deal_sales_data": "Its sales-tape rows (every sale of this key)",
    "deal_no_sales": "No sales-tape row for this key",
    "title_now": "Title and link from the unit catalogue as it is now",
    "line_title_now": "Title of the line from data/line_members as it is now",
    "line_now": "This line's items and the sales the grouping kit counted for it are as in data/line_members now",
    "deal_cols": {"qty": "Qty", "cost": "Unit cost", "price": "Unit price", "profit": "Outcome", "class": "Source",
                  "method": "Method", "chosen": "Chosen", "available": "Available", "p34": "What P34 does"},
    "sale_cols": {"T": "T", "qty": "Qty", "price": "Price", "revenue": "Revenue", "source": "Source",
                  "method": "Method", "p34": "What P34 does"},
    "yes": "yes", "no": "no",
    "close": "Close", "close_tip": "Close this deal (Esc)",
    "deal_capped": "The first {n} rows are shown",
    "unsettled_left_out": "P34 leaves it out {until}",
    "unsettled_learns": "P34 learns it as an open outcome (unsettled {until})",
    "unsettled_learns_past": "P34 learns it as an open outcome: unsettled when this history was written ({until})",
    "unsettled_outcomes": "{label} · {as_sent}",
    "unsettled_split_learned": ("{s} settled, {u} unsettled (P34 learns it as an open outcome; it stays unsettled "
                                "{until})", "{s} settled, {u} unsettled (P34 learns them as open outcomes; the "
                                "oldest stays unsettled {until})"),
    "unsettled_split_learned_past": ("{s} settled, {u} unsettled when this history was written ({until}); P34 "
                                     "learns it as an open outcome", "{s} settled, {u} unsettled when this history "
                                     "was written (the oldest {until}); P34 learns them as open outcomes"),
    "as_in_data": "as in data/menus, not learned",
    "as_in_data_source": ("Options and sales as in data/menus and data/sales now, not read from a kept request: what "
                          "P34 does with each row is unknown"),
    "unsettled_banner_data": ("Unsettled: P34 leaves this menu out {until}. Its outcomes below are as in data/menus; "
                              "none is counted."),
    "histogram_note_unsettled": ("Distributions count this menu's deals, once each, before search or pagination — a "
                                 "deal's cost and price are those of the quantity its outcome comes from. This menu "
                                 "is unsettled, so none of its outcomes is learned: they are drawn in greys — "
                                 "darkest a profitable outcome, then negative, then zero, lightest no outcome at any "
                                 "quantity. Zero is marked only when it occurs inside the displayed range. Extreme "
                                 "tails stay counted in the marked end bins. Hover for the population, range and "
                                 "values."),
}



def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return f if math.isfinite(f) else None


def _t(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return None if math.isnan(f) else f


def _q(v: Any) -> Any:
    f = _num(v)
    if f is None:
        return None
    return int(f) if f == int(f) else round(f, 6)


def _int0(v: Any) -> int:
    f = _num(v)
    return int(f) if f is not None else 0


def _count(n: Any) -> str:
    from .profile import count
    return count(n)


def _exact(n: Any) -> str:
    return f"{_int0(n):,}"


def _many(n: Any, key: str | tuple, **kw: Any) -> str:
    return (WORDS[key] if isinstance(key, str) else key)[0 if _int0(n) == 1 else 1].format(n=_exact(n), **kw)


def _money(v: Any, b: dict) -> str:
    from . import money
    return money._money(v, money._cur(b or {})) if _num(v) is not None else WORDS["none"]


def _signed_money(v: Any, b: dict) -> str:
    from . import money
    return money._money(v, money._cur(b or {}), signed=True) if _num(v) is not None else WORDS["none"]


def menu_text(v: Any) -> str:
    if hasattr(v, "item"):
        try:
            v = v.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _t_text(T: Any) -> str:
    t = _t(T)
    return f"T {t:g}" if t is not None else "T ?"


def _at(ts: Any) -> str:
    t = _num(ts)
    try:
        return time.strftime("%-d %b %Y %H:%M UTC", time.gmtime(t)) if t is not None else ""
    except (OverflowError, OSError, ValueError):
        return ""


def _truthy(v: Any) -> bool:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return False
    if isinstance(v, (bool, int, float)):
        return bool(v)
    return str(v).strip().lower() in TRUE


def _available(v: Any) -> bool:
    """historically_available: blank is available (the contract marks a generated row with 0)."""
    if v is None or (isinstance(v, float) and math.isnan(v)) or (isinstance(v, str) and not v.strip()):
        return True
    return _truthy(v)


def _class_of(source: Any, profit: Any) -> str:
    if _num(profit) is None:
        return "none"
    w = str(source).strip().lower() if source is not None and source == source else ""
    return w if w in p34.LABEL_CLASSES else "unstated"


def _text(v: Any, n: int = 60) -> str | None:
    """A stored text cell (a method, a source) cut to `n` characters — None when blank."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    s = str(v).strip()
    return s[:n] if s and s.lower() != "nan" else None


def _policy_label(b: dict, policy: str) -> str:
    ids = p34.blank_of(b)
    if not ids:
        return WORDS["policy"][policy] + _risk_label(b)
    m = ", ".join(ids)
    if policy == "observed":
        return WORDS["policy"]["observed"] + WORDS["policy_blank"]["observed"].format(methods=m) + _risk_label(b)
    return WORDS["policy_blank"]["all"].format(methods=m) + _risk_label(b)


def _risk_label(b: dict) -> str:
    try:
        if not str(b.get("label_risk") or "").strip():
            return ""
        from . import risk_cut
        said = risk_cut.words(b.get("label_risk"))
        return WORDS["policy_risk"].format(settings=said) if said else ""
    except Exception:
        return ""


def _built_with(man: dict | None) -> tuple[dict, str]:
    import json
    sig = (man or {}).get("sig") if isinstance((man or {}).get("sig"), dict) else {}
    risk = {k: v for k, v in (sig.get("risk") or {}).items() if k != "scores"} \
        if isinstance(sig.get("risk"), dict) else {}
    return ({"label_blank": json.dumps(sig.get("blank") or []), "label_risk": json.dumps(risk) if risk else ""},
            p34.norm_policy(sig.get("policy")))


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


_lock = threading.Lock()
_read_lock = threading.Lock()
_cache: "collections.OrderedDict[tuple, Any]" = collections.OrderedDict()
_menus: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()
_sums: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()


def _get(key: tuple, cache: "collections.OrderedDict | None" = None) -> Any:
    c = _cache if cache is None else cache
    with _lock:
        hit = c.get(key)
        if hit is not None:
            c.move_to_end(key)
        return hit


def _rows(v: Any) -> int:
    return len(v) if isinstance(v, (list, dict, tuple)) else 1


def _put(key: tuple, value: Any) -> Any:
    """A small read into the LRU: CACHE_KEPT entries and CACHE_ROWS_KEPT rows between them (the newest is kept)."""
    with _lock:
        _cache[key] = value
        _cache.move_to_end(key)
        while len(_cache) > 1 and (len(_cache) > CACHE_KEPT
                                   or sum(_rows(v) for v in _cache.values()) > CACHE_ROWS_KEPT):
            _cache.popitem(last=False)
    return value


def _put_menu(key: tuple, value: dict) -> dict:
    with _lock:
        _menus[key] = value
        _menus.move_to_end(key)
        while len(_menus) > 1 and (len(_menus) > MENUS_KEPT
                                   or sum(len(v["deals"]) for v in _menus.values()) > DEALS_KEPT):
            _menus.popitem(last=False)
    return value


def cache_clear() -> None:
    """Forget every cached read (tests)."""
    with _lock:
        _cache.clear()
        _menus.clear()
        _sums.clear()


def views() -> list[dict]:
    """Navigation labels retained for older clients."""
    return [{"id": "ours", "label": WORDS["view_ours"], "tip": WORDS["view_ours_tip"]},
            {"id": "history", "label": WORDS["view_history"], "tip": WORDS["view_history_tip"]},
            {"id": "analyst", "label": WORDS["view_analyst"], "tip": WORDS["view_analyst_tip"]}]


def _fit_words(fid: str) -> str:
    f = db.q1("SELECT f.id, a.seq, m.seq mseq FROM fits f LEFT JOIN fit_attempts a ON a.id=f.attempt_id "
              "LEFT JOIN menus m ON m.id=f.menu_id WHERE f.id=?", (fid,))
    if f and f.get("seq") is not None and f.get("mseq") is not None:
        return WORDS["fit_label"].format(seq=f["seq"], menu=f["mseq"])
    return WORDS["fit_label_bare"].format(id=fid[:14])


def _fits(bid: str) -> list[dict]:
    from . import p34_request
    return [{"id": r["id"], "label": _fit_words(r["id"]) + ("" if r["kept"] else WORDS["fit_not_kept"]),
             "kept": bool(r["kept"])} for r in p34_request.fits_with_requests(bid, FITS_LISTED)]



def _summary(bid: str, rid: str) -> dict | None:
    from . import p34_request
    key = ("sum", bid, rid)
    with _lock:
        hit = _sums.get(key)
        if hit is not None:
            _sums.move_to_end(key)
            return hit
    sm = p34_request.summary(bid, rid)
    if not isinstance(sm, dict) or not all(isinstance(sm.get(k, t()), t) for k, t in
                                           (("totals", dict), ("expected", dict), ("menus", list))):
        return None
    man = p34_request.manifest(bid, rid) or {}
    value = {**sm, "totals": _shaped(sm.get("totals") or {}), "expected": _shaped(sm.get("expected") or {}),
             "menus": [_shaped(e) if isinstance(e, dict) else e for e in sm.get("menus") or []],
             "_manifest": {k: man.get(k) for k in ("sig", "built_at", "horizon", "request_id", "anchor")}}
    _index(value)
    with _lock:
        _sums[key] = value
        _sums.move_to_end(key)
        while len(_sums) > SUMMARIES_KEPT:
            _sums.popitem(last=False)
    return value


def _shaped(d: dict, keys: dict = SHAPED) -> dict:
    return {k: (_shaped(v, keys[k]) if isinstance(v, dict) else {}) if k in keys else v for k, v in d.items()}


def _index(sm: dict) -> dict:
    idx = sm.get("_idx")
    if idx is None:
        at: dict = {}
        late, ifc = None, 0
        for i, e in enumerate(sm.get("menus") or []):
            if not isinstance(e, dict):
                continue
            if e.get("menu") is not None:
                at.setdefault(menu_text(e["menu"]), []).append(i)
            t = _t(e.get("T"))
            if e.get("settled") is False:
                late = t if late is None or (t is not None and t < late) else late
                ifc += _int0((e.get("if_learned") or {}).get("computed"))
        idx = sm["_idx"] = {"at": at, "rank": {k: i for i, k in enumerate(at)}, "oldest_late": late,
                            "if_computed": ifc}
    return idx


def _pair(sm: dict, mid: str, T: Any = None) -> int | None:
    at = _index(sm)["at"].get(mid) or []
    t = _t(T)
    if t is None:
        return at[0] if at else None
    return next((i for i in at if _t(sm["menus"][i].get("T")) == t), None)


def _pick_T(sm: dict, e: dict) -> float | str | None:
    t = _t(e.get("T"))
    if t is None or e.get("menu") is None or len(_index(sm)["at"].get(menu_text(e["menu"])) or []) < 2:
        return None
    return t if math.isfinite(t) else ("inf" if t > 0 else "-inf")


def _any_model(bid: str) -> bool:
    try:
        if db.q1("SELECT 1 x FROM fits WHERE business_id=? AND engine='p34' AND status='done' LIMIT 1", (bid,)):
            return True
        return bool(db.q1("SELECT 1 x FROM p34_contexts WHERE business_id=? AND status='ready' LIMIT 1", (bid,)))
    except Exception:
        return False


def _choose(b: dict, *, view: str | None = None, fit: str | None = None, rid: str | None = None) -> dict:
    from . import p34_request
    bid = b["id"]
    sel: dict = {"view": "in_use", "rid": None, "path": None, "state": "none", "use": None, "fit": None, "next": None}
    if rid:
        path = p34_request.kept(bid, rid)
        return {**sel, "view": "rid", "rid": rid, "path": path, "state": "kept" if path else "not_kept"}
    if fit:
        got = p34_request.for_fit(bid, fit)
        if got is None:
            if not db.q1("SELECT 1 x FROM fits WHERE id=? AND business_id=?", (fit, bid)):
                raise HTTPException(404, f"no fit {fit} of this business")
            return {**sel, "view": "fit", "fit": fit, "state": "before"}
        path = p34_request.kept(bid, got["rid"])
        return {**sel, "view": "fit", "fit": fit, "rid": got["rid"], "path": path,
                "state": "kept" if path else "not_kept",
                "use": {"source": "fit", "id": fit, "at": got.get("at"), "via": got.get("via")}}
    if view == "next":
        return {**sel, **_next_sel(b), "view": "next"}
    try:
        use = p34_request.in_use(b)
    except Exception:
        use = None
    if use and use.get("rid"):
        path = p34_request.kept(bid, use["rid"])
        return {**sel, "rid": use["rid"], "path": path, "state": "kept" if path else "not_kept", "use": use}
    return {**sel, "use": use, "state": "before" if (use or _any_model(bid)) else "none"}


def _next_sel(b: dict) -> dict:
    from . import p34_request
    if not _named_cheaply(b) and not _name_soon(b, NAME_WAIT_S):
        return {"rid": None, "path": None, "state": "counting", "next": None}
    try:
        nxt = p34_request.next_(b)
    except Exception:
        nxt = None
    if not nxt or not nxt.get("rid"):
        return {"rid": None, "path": None, "state": "no_request", "next": None}
    path = p34_request.kept(b["id"], nxt["rid"])
    return {"rid": nxt["rid"], "path": path, "state": "kept" if path else "not_prepared", "next": nxt}


def _read(bid: str, sel: dict) -> dict | None:
    if sel["state"] != "kept":
        return None
    sm = _summary(bid, sel["rid"])
    if sm is None:
        from . import p34_request
        sel["state"] = "unreadable" if p34_request.kept(bid, sel["rid"]) else \
            "not_prepared" if sel["view"] == "next" else "not_kept"
    return sm


def _block(b: dict, sm: dict, rid: str) -> dict:
    try:
        from . import p34_confirm
        man = sm.get("_manifest") or {}
        h = sm.get("horizon") if sm.get("horizon") is not None else man.get("horizon")
        h = int(h) if _num(h) and _num(h) > 0 else None
        if not h:
            return dict(_NO_BLOCK)
        anchor = next((v for v in (_num(x) for x in (sm.get("anchor"), man.get("anchor"), sm.get("built_at"),
                                                       man.get("built_at"))) if v is not None), None)
        return {"horizon": h, "t_hours": unsettled.t_hours(b), "anchor": anchor,
                "learned": bool(p34_confirm.request_learned(b, rid)), "words": unsettled.WORDS}
    except Exception:
        return dict(_NO_BLOCK)


def _portfolio(bid: str, sel: dict) -> int | None:
    """The newest portfolio made from the model the request built: from the context's fits (the create fit and those that reused it) or from the fit itself — None when unknown."""
    use = sel.get("use") or {}
    try:
        if use.get("source") == "context" and use.get("id"):
            ctx = db.q1("SELECT fit_id FROM p34_contexts WHERE id=?", (use["id"],)) or {}
            r = db.q1("SELECT t.id FROM trades t LEFT JOIN menus m ON m.id=t.menu_id LEFT JOIN fits f "
                      "ON f.id=COALESCE(t.fit_id, m.fit_id) WHERE t.business_id=? AND (f.context_id=? OR f.id=?) "
                      "ORDER BY t.id DESC LIMIT 1", (bid, use["id"], ctx.get("fit_id") or ""))
        elif use.get("source") == "fit" and use.get("id"):
            r = db.q1("SELECT t.id FROM trades t LEFT JOIN menus m ON m.id=t.menu_id WHERE t.business_id=? AND "
                      "COALESCE(t.fit_id, m.fit_id)=? ORDER BY t.id DESC LIMIT 1", (bid, use["id"]))
        else:
            return None
        return int(r["id"]) if r else None
    except Exception:
        return None


def _what(b: dict, sel: dict, sm: dict | None) -> str:
    man = (sm or {}).get("_manifest") or {}
    built = _at((sm or {}).get("built_at") or man.get("built_at"))
    use = sel.get("use") or {}
    if sel["view"] == "next":
        text = WORDS["what_next"].format(built=built)
    elif sel["view"] == "fit":
        text = WORDS["what_fit_context" if use.get("via") == "context" else "what_fit"].format(
            fit=_fit_words(sel["fit"]), built=built)
    elif sel["view"] == "rid" or not use:
        text = WORDS["what_rid"].format(built=built)
    elif use.get("source") == "context":
        text = WORDS["what_context"].format(built=built, ctx=use.get("id"))
    else:
        text = WORDS["what_fit_in_use"].format(built=built, fit=_fit_words(use.get("id") or ""))
    tid = _portfolio(b["id"], sel) if sel["view"] in ("in_use", "fit") else None
    return text + (WORDS["portfolio"].format(tid=tid) if tid is not None else "")


def _oldest(sm: dict, block: dict) -> dict:
    t = _index(sm)["oldest_late"]
    return unsettled.mark(t, block) if t is not None and block.get("horizon") else dict(_NO_MARK)


def _intro(sm: dict | None, block: dict, view: str) -> str:
    how = WORDS["how"].get(view) or WORDS["how"]["rid"]
    if not block.get("horizon") or not _int0(((sm or {}).get("totals") or {}).get("unsettled_menus")):
        return WORDS["text_plain"].format(how=how)
    return WORDS["text_learned" if block.get("learned") else "text"].format(how=how)


def _totals_label(sm: dict, block: dict) -> str:
    tot = sm.get("totals") or {}
    exp = sm.get("expected") or {}
    u, s = _int0(tot.get("unsettled_menus")), _int0(tot.get("settled_menus"))
    if u and block.get("learned"):
        sg = exp.get("label_signs_if_unsettled_learned") or tot.get("as_sent") or {}
        return _many(u, "totals_learned", labelled=_many(sg.get("labelled"), "outcomes"),
                     losses=_many(sg.get("losses"), "losses"), menus=_many(s + u, "menus_n"), u=_exact(u),
                     until=_until(_oldest(sm, block)))
    lr = tot.get("learned") or {}
    n = dict(labelled=_many(lr.get("labelled"), "outcomes"), losses=_many(lr.get("losses"), "losses"))
    if not block.get("horizon"):
        return WORDS["totals_plain"].format(**n, menus=_many(s, "menus_n"))
    text = WORDS["totals"].format(**n, settled=_many(s, "settled_n"))
    if u:
        text += _many(u, "totals_late", u=_exact(u), until=_until(_oldest(sm, block)))
    return text


def _blank_n(bl: dict | None) -> int:
    bl = bl or {}
    return _int0(bl.get("policy")) + sum(_int0(v) for v in (bl.get("method") or {}).values()) + _int0(bl.get("risk"))


def _left_out_label(sm: dict, block: dict) -> str:
    tot = sm.get("totals") or {}
    return _menu_left_out(tot, _index(sm)["if_computed"] if block.get("learned") else 0)


def _before_label(sm: dict) -> str:
    tot = sm.get("totals") or {}
    parts = []
    lo = tot.get("settled_left_out")
    if isinstance(lo, dict) and _int0(lo.get("menus")):
        parts.append(_many(lo["menus"], WORDS["before_parts"]["window"], dates=_many(lo.get("dates"), "dates_n")))
    if _int0(tot.get("refs_off")):
        parts.append(_many(tot["refs_off"], WORDS["before_parts"]["refs"]))
    return WORDS["before_sent"].format(parts=" · ".join(parts)) if parts else ""



NAME_WAIT_S = 2.0
_naming: dict[str, dict] = {}
_naming_lock = threading.Lock()


def _menus_stamp(folder: Any) -> tuple | None:
    p = p34.table_path(folder, "menus")
    return (str(pathlib.Path(folder)), p34.file_sig(p)) if p else None


def _ranked(b: dict) -> bool:
    try:
        if p34.history_ranked(b["folder"]):
            return True
        stamp = _menus_stamp(b["folder"])
        if stamp is None or stamp[1] is None:
            return False
        with _naming_lock:
            st = _naming.get(b["id"])
        return bool(st and st["done"].is_set() and st["stamp"] == stamp)
    except Exception:
        return False


def _named_cheaply(b: dict) -> bool:
    try:
        return _ranked(b) and p34.profit_source_known()
    except Exception:
        return False


def _named_in_time(b: dict) -> bool:
    return _named_cheaply(b) or (_ranked(b) and _name_soon(b, NAME_WAIT_S) and _named_cheaply(b))


def _name_run(bid: str, st: dict) -> None:
    try:
        from . import p34_request
        b = db.business(bid)
        if b:
            st["stamp"] = _menus_stamp(b["folder"])
            p34_request.next_(b)
    except Exception:
        pass
    finally:
        st["done"].set()


def _name_soon(b: dict, wait: float) -> bool:
    """Start the business's background naming unless one runs, and wait for it `wait` seconds at most: whether it ended."""
    bid = b["id"]
    with _naming_lock:
        st = _naming.get(bid)
        start = st is None or st["done"].is_set()
        if start:
            st = _naming[bid] = {"done": threading.Event(), "stamp": None}
    if start:
        threading.Thread(target=_name_run, args=(bid, st), name=f"history-name-{bid}", daemon=True).start()
    return st["done"].wait(wait)



_preparing: dict[str, dict] = {}
_prep_lock = threading.Lock()


def _prepare_run(bid: str) -> None:
    why, refused, held, rid = None, False, False, None
    try:
        b = db.business(bid)
        if not b:
            why = "unknown business"
        else:
            res = p34.validate(b, record=False, held_check=True)
            if isinstance(res, dict):
                rid = ((res.get("sent") or {}).get("request") or {}).get("id")
            if isinstance(res, dict) and not res.get("ok"):
                errs = res.get("errors") or []
                first = errs[0] if errs else res.get("message") or res.get("error")
                if isinstance(first, dict):
                    first = first.get("detail") or first.get("message") or first.get("code")
                held = bool(errs) and res.get("history_check") is True
                why, refused = str(first or "") or None, bool(errs) and not res.get("local_check") and not held
    except Exception as e:
        why = f"{type(e).__name__}: {e}"[:300]
    with _prep_lock:
        st = _preparing.get(bid) or {}
        _preparing[bid] = {**st, "running": False, "done": time.time(), "error": why, "refused": refused,
                           "held": held, "rid": rid}
    try:
        cache_clear()
    except Exception:
        pass


def prepare_start(b: dict) -> dict:
    """Start preparing the next build in a background thread unless one is running for the business: {started, since}."""
    bid = b["id"]
    with _prep_lock:
        st = _preparing.get(bid) or {}
        if st.get("running"):
            return {"started": False, "since": st.get("since")}
        now = time.time()
        _preparing[bid] = {"running": True, "since": now, "done": None, "error": None}
    threading.Thread(target=_prepare_run, args=(bid,), name=f"history-prepare-{bid}", daemon=True).start()
    return {"started": True, "since": now}


def _prepare_view(bid: str, sel: dict, stamp: dict | None) -> dict | None:
    with _prep_lock:
        st = dict(_preparing.get(bid) or {})
    busy = bool(st.get("running"))
    judged = st.get("refused") or st.get("held")
    if judged and (sel["view"] != "next" or st.get("rid") not in (None, sel.get("rid"))):
        st["error"] = None
    if st.get("error") and sel["view"] == "next" and sel["state"] == "kept" and not judged:
        st["error"] = None
    if sel["view"] == "next" and sel["state"] == "kept":
        if stamp and not busy:
            return None
        label, tip = WORDS["confirm_now"], WORDS["confirm_now_tip"]
    elif sel["view"] == "next" and sel["state"] == "not_prepared" or sel["state"] in ("before", "none"):
        label, tip = WORDS["prepare"], WORDS["prepare_tip"]
    elif busy:
        label, tip = WORDS["prepare"], WORDS["prepare_tip"]
    else:
        return None
    return {"label": label, "tip": tip, "busy": busy, "view": "next",
            "since_label": WORDS["preparing"].format(at=_at(st.get("since"))) if busy else "",
            "error": WORDS["prepare_refused" if st.get("refused") else "prepare_held" if st.get("held")
                           else "prepare_failed"].format(why=st["error"])
            if st.get("error") and not busy else None}



_NO_MARK = {"unsettled": False, "settles_at": None, "until": "", "counted": True, "past": False}
_NO_BLOCK = {"horizon": None, "t_hours": None, "anchor": None, "learned": False, "words": unsettled.WORDS}


def _unsettled_block(b: dict) -> dict:
    """The robot's dossier's `unsettled` block (the data tables, not a kept request): unsettled.info with T = 0 at data/menus' own time (unsettled.anchor_of)."""
    try:
        return unsettled.info(b, unsettled.anchor_of(b.get("folder")))
    except Exception:
        return dict(_NO_BLOCK)


def _entry_mark(e: dict, block: dict) -> dict:
    if e.get("settled") is True or e.get("incomplete"):
        return dict(_NO_MARK)
    mk = unsettled.mark(_t(e.get("T")), block)
    if e.get("settled") is False and not mk.get("unsettled"):
        mk = {**_NO_MARK, "unsettled": True, "counted": bool(block.get("learned"))}
    return mk


def _late(mk: dict) -> bool:
    return bool(mk.get("unsettled")) and not mk.get("counted")


def _until(mk: dict) -> str:
    return mk.get("until") or unsettled.WORDS["until_one"]


def _left_out(mk: dict) -> str:
    if not mk.get("unsettled"):
        return ""
    key = ("unsettled_learns_past" if mk.get("past") else "unsettled_learns") if mk.get("counted") \
        else "unsettled_left_out"
    return WORDS[key].format(until=_until(mk))


def _as_sent(mk: dict, data: bool = False) -> str | None:
    if not _late(mk):
        return None
    return WORDS["as_in_data"] if data else unsettled.WORDS["as_sent"]


def _banner(mk: dict, data: bool = False) -> str | None:
    if not _late(mk):
        return None
    return (WORDS["unsettled_banner_data"] if data else unsettled.WORDS["banner"]).replace("{until}", _until(mk))


def _split(sm: dict, block: dict) -> str:
    try:
        tot = sm.get("totals") or {}
        u, s = _int0(tot.get("unsettled_menus")), _int0(tot.get("settled_menus"))
        if not block.get("horizon") or not u:
            return ""
        mk = _oldest(sm, block)
        if block.get("learned"):
            return _many(u, "unsettled_split_learned_past" if mk.get("past") else "unsettled_split_learned",
                         s=f"{s:,}", u=f"{u:,}", until=_until(mk))
        return unsettled.split_words(s, u, mk["until"])
    except Exception:
        return ""



def _share_words(n: int, of: int) -> tuple[str, str]:
    if not of:
        return WORDS["profit_empty"], ""
    share = 100.0 * n / of
    return (WORDS["profit_share"].format(share=f"{share:.1f}".rstrip("0").rstrip(".")),
            WORDS["profit_tip"].format(profitable=_exact(n), labelled=_exact(of)))


def _entry(e: dict, rank: int, block: dict, b: dict, sm: dict) -> dict:
    mid = menu_text(e["menu"]) if e.get("menu") is not None else None
    T = _t(e.get("T"))
    mk = _entry_mark(e, block)
    late = _late(mk)
    rows, deals = _int0(e.get("rows")), _int0(e.get("deals"))
    dp = e.get("deal_parts") if isinstance(e.get("deal_parts"), dict) else None
    parts = {p["id"]: _int0(dp.get(p["id"])) for p in PARTS} if dp else None
    lr, sent = e.get("learned") or {}, e.get("as_sent") or {}
    lo, bl = e.get("left_out") or {}, e.get("blank") or {}
    blank, incomplete = _blank_n(bl), _int0(lo.get("incomplete"))
    computed = _int0(lo.get("computed"))
    if mk.get("unsettled"):
        ifl = e.get("if_learned") if isinstance(e.get("if_learned"), dict) else None
        if late or ifl is None:
            c = sent
            label = WORDS["outcome_sent"].format(labelled=_many(c.get("labelled"), "outcomes"), rows=_exact(rows),
                                                 profits=_exact(c.get("profits")),
                                                 losses=_many(c.get("losses"), "losses"),
                                                 even=_exact(c.get("break_even")))
            if late:
                label = WORDS["unsettled_outcomes"].format(label=label, as_sent=unsettled.WORDS["as_sent"])
            return _entry_out(e, mid, T, rank, rows, deals, parts, label, mk, None, "", "", None, sm)
        lr, computed = ifl.get("learned") or {}, _int0(ifl.get("computed"))
    label = WORDS["outcome_label"].format(
        ldeals=_exact(sum((parts or {}).get(k, 0) for k in ("profit", "even", "loss"))), deals=_exact(deals),
        labelled=_many(lr.get("labelled"), "outcomes"), rows=_exact(rows), profits=_exact(lr.get("profits")),
        losses=_many(lr.get("losses"), "losses"), even=_exact(lr.get("break_even")))
    P = WORDS["left_out_parts"]
    more = [p for p in (_many(computed, P["computed"]) if computed else "",
                        _many(blank, P["blank"], why=_blank_why(bl)) if blank else "",
                        _many(incomplete, P["incomplete"]) if incomplete else "")
            if p]
    if more:
        label += WORDS["outcome_more"].format(parts=" · ".join(more))
    profit_label, profit_tip = _share_words(_int0(lr.get("profits")), _int0(lr.get("labelled")))
    share = {"profitable": _int0(lr.get("profits")), "labelled": _int0(lr.get("labelled"))}
    total = WORDS["menu_total"].format(sum=_signed_money(lr.get("sum"), b)) if _int0(lr.get("labelled")) else None
    return _entry_out(e, mid, T, rank, rows, deals, parts, label, mk, share, profit_label, profit_tip, total, sm)


def _entry_out(e: dict, mid: str | None, T: float | None, rank: int, rows: int, deals: int, parts: dict | None,
               label: str, mk: dict, share: dict | None, profit_label: str, profit_tip: str,
               total: str | None, sm: dict) -> dict:
    return {"menu": mid, "T": _num(T), "pick_T": _pick_T(sm, e), "rank": rank, "rows": rows, "keys": deals,
            "label": WORDS["menu"].format(id=mid) if mid is not None else WORDS["menu_blank"],
            "sub": WORDS["sub"].format(T=_t_text(T), rows=_count(rows), keys=_count(deals)),
            "parts": parts if parts and any(parts.values()) else None, "outcome_label": label,
            "profitability": share, "profit_label": profit_label, "profit_tip": profit_tip, "value_text": total,
            "settled": None if e.get("incomplete") else bool(e.get("settled", not mk.get("unsettled"))),
            "openable": mid is not None,
            **mk, "unsettled_label": _left_out(mk), "xlab": [f"menu {mid}", _t_text(T)]}


def _blank_why(bl: dict | None) -> str:
    bl = bl or {}
    why = []
    if _int0(bl.get("policy")):
        why.append(WORDS["blank_why"]["policy"].format(n=_exact(bl["policy"])))
    for m, n in sorted((bl.get("method") or {}).items()):
        if _int0(n):
            why.append(WORDS["blank_why"]["method"].format(method=m, n=_exact(n)))
    if _int0(bl.get("risk")):
        why.append(WORDS["blank_why"]["risk"].format(n=_exact(bl["risk"])))
    return "; ".join(why)


def _switch(sel: dict) -> list[dict]:
    return [{"id": v, "label": WORDS["switch"][v], "tip": WORDS["switch_tip"][v], "on": sel["view"] == v}
            for v in VIEWS]


def _column_order(path: pathlib.Path) -> list[dict] | None:
    """[{menu, T, rows}] newest first from the history's menu and T columns (cached per file signature)."""
    sig = p34.file_sig(path)
    key = ("order", str(path), sig)
    hit = _get(key)
    if hit is not None:
        return hit
    with _read_lock:
        hit = _get(key)
        if hit is not None:
            return hit
        try:
            order = p34._menu_scan(path)
        except Exception:
            order = None
        if order is None:
            return None
        out = [{"menu": menu_text(r.menu), "T": _num(r.T), "rows": int(r.rows)} for r in order.itertuples()]
        out = [m for m in out if not (m["menu"] == "0" and m["T"] == 0)]
        return _put(key, out)


def listing(b: dict, *, offset: int = 0, limit: int = PAGE_DEFAULT, fit: str | None = None, view: str | None = None,
            rid: str | None = None) -> dict:
    from . import history_cleanup, p34_confirm
    bid = b["id"]
    offset, limit = max(0, int(offset)), max(1, min(int(limit), LIST_MAX))
    sel = _choose(b, view=view if view in VIEWS else None, fit=fit or None, rid=rid or None)
    sm = _read(bid, sel)
    stamp = p34_confirm.judged_stamp(bid, sel["rid"]) if sm is not None else None
    block = _block(b, sm, sel["rid"]) if sm is not None else dict(_NO_BLOCK)
    man = (sm or {}).get("_manifest") or {}
    settings, policy = _built_with(man) if sm is not None else (b, p34.policy_of(b))
    prep = _prepare_view(bid, sel, stamp)
    base = {"title": _what(b, sel, sm) if sm is not None else WORDS["title"], "text": _intro(sm, block, sel["view"]),
            "offset": offset, "limit": limit, "views": views(), "view": sel["view"], "switch": _switch(sel),
            "fits": _fits(bid), "fit": sel.get("fit"), "rid": sel["rid"] if sm is not None else None,
            "folder": {"rid": sel["rid"], "built_at": _num((sm or {}).get("built_at")), "anchor": block.get("anchor"),
                       "horizon": block.get("horizon")} if sm is not None else None,
            "prepare": prep, "cleanup": history_cleanup.selection(b),
            "poll": bool(prep and prep["busy"]) or sel["state"] == "counting",
            "confirm": p34_confirm.line(b, stamp, sm) if sm is not None else None,
            "totals_label": _totals_label(sm, block) if sm is not None else "",
            "left_out_label": _left_out_label(sm, block) if sm is not None else "",
            "before_label": _before_label(sm) if sm is not None else "",
            "policy": policy, "policy_label": _policy_label(settings, policy),
            "parts": [dict(p) for p in PARTS], "unsettled": block,
            "unsettled_split": _split(sm, block) if sm is not None else "",
            "words": {x: WORDS[x] for x in ("view_ours", "view_ours_tip", "view_history", "view_history_tip",
                                            "list_prev", "list_next", "list_range", "pick", "fits_label",
                                            "fits_pick")}}
    if sm is None:
        return {**base, "total": 0, "menus": [], "source": "none", "source_label": "",
                "empty": WORDS["empty_states"][sel["state"]]}
    ms = [e for e in sm.get("menus") or [] if isinstance(e, dict)]
    total = len(ms)
    if offset >= total and total:
        offset = max(0, (total - 1) // limit * limit)
    out = [_entry(e, offset + i, block, b, sm) for i, e in enumerate(ms[offset:offset + limit])]
    return {**base, "offset": offset, "total": total, "menus": out, "source": "request",
            "source_label": WORDS["header_file"].format(rid=sel["rid"]), "empty": None if out else WORDS["empty"]}



def _kind(ftype: Any) -> str:
    import pyarrow as pa
    t = ftype.value_type if pa.types.is_dictionary(ftype) else ftype
    if pa.types.is_integer(t):
        return "int"
    if pa.types.is_floating(t) or pa.types.is_decimal(t):
        return "number"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "text"
    return "other"


def _int_id(mid: str) -> int | None:
    t = str(mid).strip()
    try:
        return int(t)
    except ValueError:
        x = _num(t)
        return int(x) if x is not None and x.is_integer() else None


def _match(values: Any, mid: str, kind: str):
    import numpy as np
    import pandas as pd
    if kind == "int":
        import pyarrow as pa
        import pyarrow.compute as pc
        x = _int_id(mid)
        n = len(values)
        if x is None:
            return np.zeros(n, dtype=bool)
        col = values if isinstance(values, (pa.Array, pa.ChunkedArray)) else pa.array(pd.Series(values))
        if isinstance(col, pa.ChunkedArray):
            col = col.combine_chunks()
        if pa.types.is_dictionary(col.type):
            col = col.dictionary_decode()
        try:
            eq = pc.equal(col, pa.scalar(x, type=col.type))
        except (pa.ArrowInvalid, OverflowError, TypeError):
            return np.zeros(n, dtype=bool)
        return eq.fill_null(False).to_numpy(zero_copy_only=False).astype(bool)
    s = pd.Series(values)
    if kind == "number":
        x = _num(mid)
        if x is None:
            return np.zeros(len(s), dtype=bool)
        return (pd.to_numeric(s, errors="coerce").astype("float64") == x).to_numpy()
    if kind == "text":
        return (s.notna() & (s.astype("object") == mid)).to_numpy(dtype=bool)
    return np.fromiter((v is not None and v == v and menu_text(v) == mid for v in s), dtype=bool, count=len(s))


def _csv_match(col: Any, mid: str):
    import numpy as np
    import pandas as pd
    notna = col.notna()
    raw = (notna & (col.astype("object") == mid)).to_numpy(dtype=bool)
    num = pd.to_numeric(col, errors="coerce")
    numeric = not bool((notna & num.isna()).any())
    xi = _int_id(mid)
    if pd.api.types.is_integer_dtype(num.dtype) and xi is not None:
        return raw, (num.to_numpy() == xi), numeric
    x = _num(mid)
    nm = (num.astype("float64") == x).to_numpy() if x is not None else np.zeros(len(col), dtype=bool)
    return raw, nm, numeric


def _skip_group(stats: Any, mid: str, kind: str) -> bool:
    """A row group whose min/max statistics of `menu` exclude the id (unknown, or ids of another kind: read it)."""
    try:
        if stats is None or not stats.has_min_max or kind not in ("int", "number", "text"):
            return False
        lo, hi = stats.min, stats.max
        if kind == "int":
            xi = _int_id(mid)
            return xi is not None and (xi < int(lo) or xi > int(hi))
        if kind == "number":
            x = _num(mid)
            return x is not None and (x < float(lo) or x > float(hi))
        lo, hi = (v.decode() if isinstance(v, bytes) else str(v) for v in (lo, hi))
        return mid < lo or mid > hi
    except (TypeError, ValueError, ArithmeticError):
        return False


def menu_rows(path: pathlib.Path, mid: str, *, key: str | None = None, most: int = MENU_ROWS_MAX,
              columns: list[str] | tuple[str, ...] | None = None, source: Any = None,
              where: list | None = None) -> dict:
    import numpy as np
    import pandas as pd
    if path.suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.parquet as pq
        pf = pq.ParquetFile(source if source is not None else path, pre_buffer=False)
        names = pf.schema_arrow.names
        if "menu" not in names:
            return {"frame": pd.DataFrame(), "capped": False, "found": False}
        cols = [c for c in dict.fromkeys(READ_COLS if columns is None else columns) if c in names]
        kind = _kind(pf.schema_arrow.field("menu").type)
        ci = next((i for i in range(pf.metadata.num_columns)
                   if pf.metadata.row_group(0).column(i).path_in_schema == "menu"), None) \
            if pf.metadata.num_row_groups else None
        frames, n, found = [], 0, False
        for g in range(pf.num_row_groups):
            if ci is not None and _skip_group(pf.metadata.row_group(g).column(ci).statistics, mid, kind):
                continue
            col = pf.read_row_group(g, columns=["menu"]).column(0)
            idx = np.flatnonzero(_match(col if kind == "int" else col.to_pandas(), mid, kind))
            del col
            if not len(idx):
                continue
            found = True
            if key is not None:
                if "key" not in names:
                    continue
                kc = pf.read_row_group(g, columns=["key"]).column(0).take(pa.array(idx)).to_pandas()
                idx = idx[np.asarray(kc.map(menu_text), dtype=object) == key]
                del kc
                if not len(idx):
                    continue
            idx = idx[:max(0, most - n)]
            if columns is None:
                take = pa.array(idx)
                frames.append(pd.DataFrame({c: pf.read_row_group(g, columns=[c]).column(0).take(take).to_pandas()
                                            for c in cols}))
                if where is not None and len(idx):
                    where.append((g, idx.copy()))
            elif len(idx):
                base = 0
                for batch in pf.iter_batches(batch_size=256, row_groups=[g], columns=cols):
                    wanted = idx[(idx >= base) & (idx < base + batch.num_rows)] - base
                    if len(wanted):
                        frames.append(batch.take(pa.array(wanted)).to_pandas())
                    base += batch.num_rows
                    if base > idx[-1]:
                        break
            n += len(idx)
            if n >= most:
                break
        frame = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=cols)
        return {"frame": frame, "capped": n >= most, "found": found}
    if path.suffix == ".csv":
        reader = source if source is not None else path
        header = list(pd.read_csv(reader, nrows=0).columns)
        if "menu" not in header:
            return {"frame": pd.DataFrame(), "capped": False, "found": False}
        cols = [c for c in dict.fromkeys(READ_COLS if columns is None else columns) if c in header]
        bins: dict = {"raw": {"frames": [], "n": 0, "found": False}, "num": {"frames": [], "n": 0, "found": False}}
        if source is not None:
            source.seek(0)
        scan_cols = list(dict.fromkeys(["menu", *(["key"] if "key" in header else []), *cols]))
        for chunk in pd.read_csv(reader, usecols=scan_cols,
                                 dtype=str, chunksize=BATCH):
            raw, nm, numeric = _csv_match(chunk["menu"], mid)
            if not numeric:
                bins.pop("num", None)
            for name, mask in (("raw", raw), ("num", nm)):
                bn = bins.get(name)
                if bn is None or not mask.any():
                    continue
                bn["found"] = True
                hit = chunk.loc[mask]
                if key is not None:
                    hit = hit[hit["key"].map(menu_text) == key] if "key" in hit.columns else hit.iloc[0:0]
                hit = hit[cols]
                if len(hit) and bn["n"] < most:
                    bn["frames"].append(hit.iloc[:most - bn["n"]])
                    bn["n"] += len(bn["frames"][-1])
            if all(bn["n"] >= most for bn in bins.values()):
                break
        bn = bins.get("num") or bins["raw"]
        frame = pd.concat(bn["frames"], ignore_index=True) if bn["frames"] else pd.DataFrame(columns=cols)
        return {"frame": frame, "capped": bn["n"] >= most, "found": bn["found"]}
    raise ValueError("not a parquet or CSV history")


def _same_groups(side: pathlib.Path, sent: pathlib.Path) -> bool:
    import pyarrow.parquet as pq
    a, b = pq.read_metadata(side), pq.read_metadata(sent)
    return a.num_row_groups == b.num_row_groups and all(
        a.row_group(i).num_rows == b.row_group(i).num_rows for i in range(a.num_row_groups))


def _side_rows(path: pathlib.Path, where: list, cols: tuple, sent: pathlib.Path) -> Any:
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    if not _same_groups(path, sent):
        return None
    pf = pq.ParquetFile(path, pre_buffer=False)
    have = [c for c in cols if c in pf.schema_arrow.names]
    frames = []
    for g, idx in where:
        if g >= pf.num_row_groups or (len(idx) and int(idx[-1]) >= pf.metadata.row_group(g).num_rows):
            return None
        take = pa.array(idx)
        frames.append(pd.DataFrame({c: pf.read_row_group(g, columns=[c]).column(0).take(take).to_pandas()
                                    for c in have}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=have)


def _with_codes(f: Any, side: pathlib.Path, where: list, sent: pathlib.Path) -> Any:
    import numpy as np
    try:
        codes = _side_rows(side, where, SIDE_COLS, sent)
    except Exception as e:
        events.emit("error", f"a kept request's codes could not be read ({side.parent.name}): {type(e).__name__}: "
                             f"{e}"[:600])
        codes = None
    if codes is None or len(codes) != len(f):
        f["p34"], f["blank"], f["p34_open"] = np.int8(-1), np.int8(0), np.int8(-1)
        return f
    for c in codes.columns:
        f[c] = codes[c].to_numpy()
    if "p34_open" not in f.columns:
        f["p34_open"] = np.int8(-1)
    return f


def _sales(path: pathlib.Path | None, keys: list[str], *, rows_of: str | None = None,
           side: pathlib.Path | None = None) -> dict:
    import pandas as pd
    out: dict = {"by_key": {}, "rows": []}
    if path is None or path.suffix not in (".parquet", ".csv") or not keys:
        return out
    want = set(keys)
    parts: dict = {"agg": [], "sources": [], "codes": []}

    def fold(df: Any) -> None:
        df = df[df["key"].astype(str).isin(want)]
        if not len(df):
            return
        k = df["key"].astype(str)
        q = pd.to_numeric(df["qty"], errors="coerce") if "qty" in df.columns else pd.Series(float("nan"), index=df.index)
        rv = q * pd.to_numeric(df["price"], errors="coerce") if "price" in df.columns else q * float("nan")
        parts["agg"].append(pd.DataFrame({"key": k, "units": q.fillna(0.0), "revenue": rv, "rows": 1,
                                          "priced": rv.notna().astype("int64")})
                            .groupby("key", sort=False).agg({"units": "sum", "revenue": "sum", "rows": "sum",
                                                             "priced": "sum"}))
        if "sale_source" in df.columns:
            src = df["sale_source"].fillna("").astype(str).str.strip().str.lower().replace("", "unstated")
            parts["sources"].append(pd.DataFrame({"key": k, "s": src}).value_counts())
        if "p34" in df.columns:
            parts["codes"].append(pd.DataFrame({"key": k, "s": df["p34"].astype("int64")}).value_counts())
        if rows_of is not None:
            mine = df[k == rows_of]
            room = DEAL_ROWS_MAX - len(out["rows"])
            if room > 0 and len(mine):
                out["rows"].extend(mine.iloc[:room].assign(key=rows_of).to_dict("records"))

    def done() -> dict:
        if parts["agg"]:
            for k, r in pd.concat(parts["agg"]).groupby(level=0, sort=False).sum().iterrows():
                out["by_key"][k] = {"units": float(r["units"]), "revenue": float(r["revenue"]),
                                    "priced": int(r["priced"]), "rows": int(r["rows"]), "sources": {}, "codes": {}}
        for name, conv in (("sources", str), ("codes", int)):
            if parts[name]:
                for (k, v), n in pd.concat(parts[name]).groupby(level=[0, 1], sort=False).sum().items():
                    out["by_key"][k][name][conv(v)] = int(n)
        return out
    if path.suffix == ".parquet":
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        from .menu_items import _text_col
        pf = pq.ParquetFile(path, pre_buffer=False)
        names = pf.schema_arrow.names
        if "key" not in names:
            return out
        cols = [c for c in SALES_COLS if c in names]
        values = pa.array(sorted(want), type=pa.string())
        if side is not None:
            try:
                if not _same_groups(side, path):
                    return _sales(path, keys, rows_of=rows_of)
                sp = pq.ParquetFile(side, pre_buffer=False)
                scols = ["key", *(c for c in SALE_SIDE_COLS if c in sp.schema_arrow.names)]
                sent = [c for c in cols if c not in SALE_SIDE_COLS and c != "key"]
                for a, s_ in zip(pf.iter_batches(batch_size=BATCH, columns=sent or ["key"]),
                                 sp.iter_batches(batch_size=BATCH, columns=scols)):
                    if a.num_rows != s_.num_rows:
                        return _sales(path, keys, rows_of=rows_of)
                    mask = pc.is_in(s_.column(0), value_set=values).fill_null(False)
                    if not pc.any(mask).as_py():
                        continue
                    sub = s_.filter(mask)
                    df = a.filter(mask).select(sent).to_pandas() if sent else pd.DataFrame(index=range(sub.num_rows))
                    for i, c in enumerate(scols):
                        df[c] = sub.column(i).to_pandas().to_numpy()
                    fold(df)
            except Exception as e:
                if not isinstance(e, FileNotFoundError):
                    events.emit("error", f"a kept request's sales codes could not be read ({side.parent.name}): "
                                         f"{type(e).__name__}: {e}"[:600])
                return _sales(path, keys, rows_of=rows_of)
            return done()
        for batch in pf.iter_batches(columns=cols, batch_size=BATCH):
            k = _text_col(batch.column(batch.schema.get_field_index("key")))
            mask = pc.is_in(k, value_set=values)
            if not pc.any(mask).as_py():
                continue
            sub = batch.filter(mask)
            df = sub.to_pandas()
            df["key"] = _text_col(sub.column(sub.schema.get_field_index("key"))).to_pandas()
            fold(df)
        return done()
    header = list(pd.read_csv(path, nrows=0).columns)
    if "key" not in header:
        return out
    cols = [c for c in SALES_COLS if c in header]
    for chunk in pd.read_csv(path, usecols=cols, dtype=str, chunksize=BATCH):
        fold(chunk)
    return done()


def _span(first: Any, last: Any) -> tuple[str, str] | None:
    return (menu_text(first), menu_text(last)) if first is not None and last is not None else None


def _sent_this(span: tuple[str, str] | None, at: dict, mid: str) -> bool:
    if not span or mid not in at or span[0] not in at:
        return False
    return at[mid] >= at[span[0]]


def _pick(cands: list[dict] | None, at: dict, mid: str) -> dict | None:
    """Of a key's fits (portfolios), newest first: the newest one from when this menu was the menu (not _sent_this — or not known), else the newest, marked `other` (a later menu that reused the key)."""
    if not cands:
        return None
    for c in cands:
        if not _sent_this(c.get("span"), at, mid):
            return {**c, "other": False}
    return {**cands[0], "other": True}


def _pick_line(cands: list[dict] | None, at: dict, mid: str) -> dict | None:
    if not cands or mid not in at:
        return None
    for c in cands:
        sp = c.get("span")
        if sp and at.get(sp[0]) == at[mid] + 1:
            return {**c, "other": False}
    return None


def _ours(bid: str, *, lines: bool = False) -> dict:
    from . import portfolio
    mark = db.q1("SELECT COUNT(*) n, MAX(updated_at) u FROM trades WHERE business_id=?", (bid,))
    key = ("ours", bid, mark["n"], mark["u"], lines)
    hit = _get(key)
    if hit is not None:
        return hit
    out: dict = {}
    sent = "CASE WHEN json_valid(f.request) THEN json_extract(f.request, '$.sent.{}') END"
    for t in db.q("SELECT t.id, t.status, t.lines, " + sent.format("history_first") + " hf, "
                  + sent.format("history_last") + " hl FROM trades t LEFT JOIN menus m ON m.id=t.menu_id "
                  "LEFT JOIN fits f ON f.id=COALESCE(t.fit_id, m.fit_id) WHERE t.business_id=? ORDER BY t.id DESC",
                  (bid,)):
        span = _span(t["hf"], t["hl"])
        seen = set()
        for ln in db.jload(t["lines"], []) or []:
            if isinstance(ln, dict) and ln.get("key") not in (None, ""):
                k = str(ln["key"])
                c = out.setdefault(k, [])
                if k not in seen and len(c) < (LINE_CANDIDATES if lines and k.endswith("@0") else CANDIDATES):
                    seen.add(k)
                    c.append({"tid": t["id"], "status": portfolio.SHORT.get(t["status"], t["status"]), "span": span})
    return _put(key, out)


def _predictions(bid: str, keys: list[str], cap: int = CANDIDATES) -> dict:
    if not keys:
        return {}
    mark = db.q1("SELECT COUNT(*) n, MAX(updated_at) u FROM fits WHERE business_id=? AND status='done'", (bid,))
    ck = ("preds", bid, mark["n"], mark["u"], tuple(keys), cap)
    hit = _get(ck)
    if hit is not None:
        return hit
    fits = [r["id"] for r in db.q("SELECT id FROM fits WHERE business_id=? AND status='done' AND result IS NOT NULL "
                                  "AND json_valid(result) AND json_type(result, '$.menu')='array' "
                                  "ORDER BY submitted_at DESC", (bid,))]
    if not fits:
        return _put(ck, {})
    out: dict = {}
    obj = "CASE WHEN j.type='object' THEN json_extract(j.value, '$.{}') END"
    for i in range(0, len(fits), 200):
        part = fits[i:i + 200]
        rows = db.q(f"SELECT f.id fid, {obj.format('key')} k, {obj.format('qty')} q, {obj.format('profit')} p "
                    f"FROM fits f, json_each(f.result, '$.menu') j WHERE f.id IN ({','.join('?' * len(part))}) "
                    f"AND j.type='object' AND CAST({obj.format('key')} AS TEXT) IN ({','.join('?' * len(keys))})",
                    (*part, *keys))
        order = {f: n for n, f in enumerate(part)}
        for r in sorted(rows, key=lambda r: order.get(r["fid"], 0)):
            c = out.setdefault(menu_text(r["k"]), [])
            if len(c) < cap and all(x["fit"] != r["fid"] for x in c):
                c.append({"fit": r["fid"], "qty": _q(r["q"]), "profit": _num(r["p"])})
    used = sorted({x["fit"] for c in out.values() for x in c})
    spans: dict = {}
    for i in range(0, len(used), 200):
        part = used[i:i + 200]
        for r in db.q("SELECT id, CASE WHEN json_valid(request) THEN json_extract(request, '$.sent.history_first') END "
                      "hf, CASE WHEN json_valid(request) THEN json_extract(request, '$.sent.history_last') END hl "
                      f"FROM fits WHERE id IN ({','.join('?' * len(part))})", part):
            spans[r["id"]] = _span(r["hf"], r["hl"])
    labels = {f: _fit_words(f) for f in used}
    for c in out.values():
        for x in c:
            x["fit_label"], x["span"] = labels[x["fit"]], spans.get(x["fit"])
    return _put(ck, out)


def _prepare(f: Any) -> Any:
    """Option rows as read (menu_rows) → keys as text, numbers as numbers, each row's outcome class (`cls`)."""
    import pandas as pd
    f["key"] = f["key"].map(menu_text) if "key" in f.columns else ""
    for c in ("T", "qty", "unit_cost", "unit_price", "profit"):
        if c in f.columns:
            f[c] = pd.to_numeric(f[c], errors="coerce")
    f["cls"] = [_class_of(s, p) for s, p in zip(f["label_source"] if "label_source" in f.columns
                                                else [None] * len(f), f["profit"] if "profit" in f.columns
                                                else [None] * len(f))]
    return f


def _histogram(values: Any, profits: Any, label: str, population: str) -> dict:
    """An adaptive, equal-width histogram of a bounded menu, split by outcome sign."""
    import numpy as np
    import pandas as pd
    values = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype="float64")
    profits = pd.to_numeric(pd.Series(profits), errors="coerce").to_numpy(dtype="float64")
    finite = np.isfinite(values)
    v, p = values[finite].astype(np.longdouble), profits[finite]
    base = {"label": label, "population": population, "of": len(values), "n": len(v),
            "omitted": int((~finite).sum()), "bins": [], "below": 0, "above": 0,
            "range_clipped": False, "bin_count": 0, "occupied_bins": 0,
            "zero_count": int((v == 0).sum()), "zero_outside_range": False}
    if not len(v):
        return {**base, "zero": None, "lo": None, "hi": None, "full_lo": None, "full_hi": None,
                "tip": f"{label}: no finite values in {len(values):,} {population}."}
    ordered = np.sort(v)
    full_lo, full_hi = ordered[0], ordered[-1]
    lo, hi = full_lo, full_hi
    unique = np.unique(ordered)
    if len(v) >= 20 and len(unique) > 1:
        q1, q3 = np.quantile(ordered, [.25, .75])
        spread = q3 - q1
        if spread > 0:
            core = ordered[(ordered >= q1 - 3 * spread) & (ordered <= q3 + 3 * spread)]
            if len(core) >= .9 * len(v) and len(core) and core[-1] > core[0] \
                    and full_hi - full_lo > 2 * (core[-1] - core[0]):
                lo, hi = core[0], core[-1]
        if lo == full_lo and hi == full_hi and len(v) >= 100:
            tail = max(1, int(len(v) * .01))
            core = ordered[tail:-tail]
            if len(core) and core[-1] > core[0] and full_hi - full_lo > 4 * (core[-1] - core[0]):
                lo, hi = core[0], core[-1]
    if lo == hi:
        pad = abs(lo) * np.longdouble(.05) if lo else np.longdouble(.5)
        limit = np.longdouble(np.finfo(np.float64).max)
        lo, hi = (np.longdouble(0), pad) if lo == 0 else (max(-limit, lo - pad), min(limit, hi + pad))
        if float(lo) == float(hi):
            if full_lo > 0:
                lo, hi = full_lo, np.longdouble(np.nextafter(float(full_hi), np.inf))
            else:
                lo, hi = np.longdouble(np.nextafter(float(full_lo), -np.inf)), full_hi
    tail_width = max((hi - lo) / 10, np.longdouble(np.nextafter(0., 1.)))
    if full_lo < 0 <= lo:
        lo = -tail_width
    if full_hi > 0 >= hi:
        hi = tail_width
    crosses_zero = lo < 0 < hi
    distinct = len(unique)

    def candidate(nbins: int) -> tuple[Any, Any, int] | None:
        if crosses_zero:
            choices = []
            for negative_bins in range(1, nbins):
                step = max(-lo / negative_bins, hi / (nbins - negative_bins))
                grid = np.arange(-negative_bins, nbins - negative_bins + 1, dtype=np.longdouble) * step
                with np.errstate(over="ignore", invalid="ignore"):
                    displayed = grid.astype("float64")
                if np.isfinite(displayed).all() and np.all(displayed[1:] > displayed[:-1]):
                    choices.append((step, grid))
            if not choices:
                return None
            edges = min(choices, key=lambda choice: choice[0])[1]
        else:
            edges = np.linspace(lo, hi, nbins + 1, dtype=np.longdouble)
        ids = np.clip(np.searchsorted(edges, v, side="right") - 1, 0, nbins - 1)
        occupied = int(np.count_nonzero(np.bincount(ids, minlength=nbins)))
        return edges, ids, occupied

    minimum_bins = 2 if crosses_zero else 1
    target = max(minimum_bins, min(10, distinct))
    if len(v) >= 200 and distinct >= 20:
        twenty = candidate(20)
        if twenty is not None and twenty[2] >= 16:
            target = 20
    for nbins in range(target, minimum_bins - 1, -1):
        result = candidate(nbins)
        if result is None:
            continue
        edges, ids, occupied = result
        displayed = edges.astype("float64")
        if occupied >= .8 * nbins and np.all(displayed[1:] > displayed[:-1]):
            break
    lo, hi = edges[0], edges[-1]
    below, above = int((v < lo).sum()), int((v > hi).sum())
    masks = {"profitable": np.isfinite(p) & (p > 0), "negative": np.isfinite(p) & (p < 0),
             "zero": np.isfinite(p) & (p == 0), "missing": ~np.isfinite(p)}
    counts = {k: np.bincount(ids[m], minlength=nbins) for k, m in masks.items()}
    bins = [{"lo": float(edges[i]), "hi": float(edges[i + 1]),
             "below": below if i == 0 else 0, "above": above if i == nbins - 1 else 0,
             **{k: int(c[i]) for k, c in counts.items()}} for i in range(nbins)]
    zero_edges = np.flatnonzero(edges == 0)
    zero = int(zero_edges[0]) / nbins if base["zero_count"] and len(zero_edges) else None
    tail_tip = (f" Display range {float(lo):g} to {float(hi):g}; {below:,} values below and {above:,} above "
                "are included in the first and last bins.") if below or above else ""
    zero_tip = (f" Zero observations outside this display range: {base['zero_count']:,}; included in an end bin."
                if base["zero_count"] and zero is None else "")
    return {**base, "lo": float(lo), "hi": float(hi), "full_lo": float(full_lo), "full_hi": float(full_hi),
            "zero": zero, "zero_outside_range": bool(base["zero_count"] and zero is None),
            "below": below, "above": above, "range_clipped": bool(below or above),
            "bin_count": nbins, "occupied_bins": occupied, "bins": bins,
            "tip": (f"{label}: {len(v):,} finite values of {len(values):,} {population}; "
                    f"{int((~finite).sum()):,} missing/infinite column values omitted. "
                    f"{nbins} equal-width bins ({occupied} nonempty); zero is a bin boundary when the range crosses it."
                    + tail_tip + zero_tip +
                    " Colours show the historical outcome sign, including calculated and speculated labels. "
                    "Thin baseline marks identify nonempty bins too small to render as bars.")}



def _incomplete_what(f: Any) -> Any:
    import numpy as np
    import pandas as pd
    n = len(f)
    parts = []
    for c in ("key", "T", "qty"):
        if c not in f.columns:
            miss = np.ones(n, dtype=bool)
        elif c == "key":
            miss = f["key"].isin(("None", "nan", "")).to_numpy() if n else np.zeros(0, dtype=bool)
        else:
            miss = pd.to_numeric(f[c], errors="coerce").isna().to_numpy()
        parts.append(np.where(miss, c, ""))
    return [" / ".join(x for x in row if x) for row in zip(*parts)] if n else []


def _unread(bid: str, rid: str, fold: pathlib.Path) -> HTTPException:
    from . import p34_request
    if p34_request.discard(fold):
        cache_clear()
        return HTTPException(409, WORDS["damaged"])
    if p34_request.kept(bid, rid) is None:
        return HTTPException(404, WORDS["not_kept"])
    return HTTPException(409, WORDS["unreadable_files"])


def _menu(b: dict, mid: str, rid: str, fold: pathlib.Path, T: float | None, late: bool) -> dict:
    import numpy as np
    key = ("menu", b["id"], rid, mid, T, late)
    hit = _get(key, _menus)
    if hit is not None:
        return hit
    with _read_lock:
        hit = _get(key, _menus)
        if hit is not None:
            return hit
        where: list = []
        try:
            r = menu_rows(fold / "menus.parquet", mid, where=where)
        except Exception:
            raise _unread(b["id"], rid, fold) from None
        if not r["found"]:
            raise HTTPException(404, WORDS["gone_request"].format(id=mid))
        f = _prepare(_with_codes(r.pop("frame"), fold / "menus.labels.parquet", where, fold / "menus.parquet"))
        if T is not None and "T" in f.columns:
            f = f[(f["T"] == T).to_numpy()].reset_index(drop=True)
        if not len(f):
            raise HTTPException(404, WORDS["gone_request"].format(id=mid))
        n_rows, has_chosen = len(f), "historically_chosen" in f.columns
        code = f["p34"].to_numpy(dtype="int64")
        blank = f["blank"].to_numpy(dtype="int64")
        opened = f["p34_open"].to_numpy(dtype="int64")
        profit = f["profit"].to_numpy(dtype="float64") if "profit" in f.columns else np.full(n_rows, np.nan)
        learnable = ((code == 0) | ((code == P34_UNSETTLED) & np.isin(opened, (0, -1)))) & (blank == 0) & \
            np.isfinite(profit)
        f["_learn"] = (~learnable).astype("int8")
        f["_what"] = _incomplete_what(f)
        deals = _deal_table(f, rank_first="_learn", carry=("p34", "blank", "p34_open", "_what", "_learn"))
        bl = f.loc[blank > 0, ["key", "blank", "label_method"] if "label_method" in f.columns else ["key", "blank"]] \
            .drop_duplicates("key").set_index("key")
        deals["x_blank"] = deals["key"].map(bl["blank"]).fillna(0).astype("int64").to_numpy() if len(bl) else 0
        deals["x_method"] = (deals["key"].map(bl["label_method"]).to_numpy(dtype=object)
                             if len(bl) and "label_method" in bl.columns else None)
        inc = (f["p34"] == P34_INCOMPLETE).groupby(f["key"], sort=False).all()
        deals["x_dropped"] = deals["key"].map(inc).fillna(False).astype(bool).to_numpy()
        deals["x_what"] = deals["key"].map(f.drop_duplicates("key").set_index("key")["_what"]).to_numpy(dtype=object)
        have = set(f.columns)
        del f
    hp = deals["o_profit"].to_numpy(dtype="float64")
    if late:
        hp = np.where(np.isin(deals["o_p34"].fillna(-1).to_numpy(), (P34_UNSETTLED, -1)), hp, np.nan)
    else:
        hp = np.where(deals["o__learn"].fillna(1).to_numpy() == 0, hp, np.nan)
    histograms = {cid: _histogram(deals[dcol] if cid != "outcome" else hp, hp, label, DEAL_POPULATION)
                  for cid, column, dcol, label in (("cost", "unit_cost", "o_cost", "Unit cost"),
                                                   ("price", "unit_price", "o_price", "Unit price"),
                                                   ("outcome", "profit", "o_profit", "Profit outcome"))
                  if column in have}
    try:
        sales = _sales(fold / "sales.parquet", deals["key"].tolist(), side=fold / "sales.labels.parquet")["by_key"]
    except Exception:
        raise _unread(b["id"], rid, fold) from None
    deals["sold"] = [(sales.get(k) or {}).get("units") for k in deals["key"]]
    deals["sold"] = deals["sold"].astype("float64")
    for cid, column, label in (("options", "options", "Number of options"),
                               ("chosen", "chosen", "Chosen quantity"),
                               ("sold", "sold", "Sales-tape units for each key (across all menus)")):
        histograms[cid] = _histogram(deals[column], hp, label, DEAL_POPULATION)
    return _put_menu(key, {"deals": deals, "sales": sales, "capped": r["capped"], "has_chosen": has_chosen,
                           "n_rows": n_rows, "histograms": histograms})


DEAL_COLS = ("key", "options", "qmin", "qmax", "cmin", "cmax", "pmin", "pmax", "chosen", "o_qty", "o_profit", "o_class",
             "o_method", "best_p", "best_q", "worst_p", "worst_q", "o_cost", "o_price")
DEAL_POPULATION = "deals (coloured by their displayed outcome)"


def _deal_table(f: Any, rank_first: str | None = None, carry: tuple = ()) -> Any:
    import numpy as np
    import pandas as pd
    n = len(f)
    extra = [f"o_{c}" for c in carry]
    if not n:
        return pd.DataFrame({c: pd.Series(dtype="object" if c in ("key", "o_class", "o_method") else "float64")
                             for c in (*DEAL_COLS, *extra)})
    g = f.groupby("key", sort=False)
    t = pd.DataFrame({"options": g.size()})
    for c, lo, hi in (("qty", "qmin", "qmax"), ("unit_cost", "cmin", "cmax"), ("unit_price", "pmin", "pmax")):
        t[lo] = g[c].min() if c in f.columns else np.nan
        t[hi] = g[c].max() if c in f.columns else np.nan
    has_ch = "historically_chosen" in f.columns
    chosen = f["historically_chosen"].map(_truthy).to_numpy(dtype=bool) if has_ch else np.zeros(n, dtype=bool)
    qty = f["qty"].to_numpy(dtype="float64") if "qty" in f.columns else np.full(n, np.nan)
    t["chosen"] = np.nan
    if has_ch and "qty" in f.columns and chosen.any():
        t["chosen"] = f.loc[chosen, ["key", "qty"]].drop_duplicates("key", keep="first").set_index("key")["qty"]
    for c in ("o_qty", "o_profit", "best_p", "best_q", "worst_p", "worst_q", *extra):
        t[c] = np.nan
    rep = pd.DataFrame({"key": f["key"].to_numpy(), "_q": np.where(np.isnan(qty), np.inf, qty), "_i": np.arange(n)}) \
        .sort_values("_q", kind="mergesort").drop_duplicates("key", keep="first").set_index("key")["_i"]
    t["o_class"] = None
    t["o_method"] = None
    lab = (f["cls"] != "none").to_numpy()
    if lab.any():
        rank = f["cls"].map({c: i for i, c in enumerate(CLASS_ORDER)}).to_numpy(dtype="float64")
        ch = chosen[lab]
        at = np.flatnonzero(lab)
        order = pd.DataFrame({"key": f["key"].to_numpy()[lab], "_c": (~ch).astype("int8"),
                              "_r": np.where(ch, 0.0, rank[lab]), "_q": np.where(ch, 0.0, qty[lab]), "_i": at})
        by = ["_c", "_r", "_q"]
        if rank_first is not None:
            order["_f"] = f[rank_first].to_numpy()[lab]
            by = ["_f", *by]
        pick = order.sort_values(by, kind="mergesort").drop_duplicates("key", keep="first").set_index("key")["_i"]
        ii = pick.to_numpy()
        profit = f["profit"].to_numpy(dtype="float64")
        cls = f["cls"].to_numpy(dtype=object)
        meth = f["label_method"].to_numpy(dtype=object) if "label_method" in f.columns else np.full(n, None, dtype=object)
        rep.loc[pick.index] = ii
        t["o_qty"] = pd.Series(qty[ii], index=pick.index)
        t["o_profit"] = pd.Series(profit[ii], index=pick.index)
        t["o_class"] = pd.Series(cls[ii], index=pick.index, dtype=object)
        t["o_method"] = pd.Series([str(v)[:60] if v is not None and v == v and v != "" else None for v in meth[ii]],
                                  index=pick.index, dtype=object)
        for c in carry:
            vals = f[c].to_numpy()[ii]
            t[f"o_{c}"] = pd.Series(vals, index=pick.index, dtype=object if vals.dtype == object else "float64")
        lf = pd.DataFrame({"key": f["key"].to_numpy()[lab], "p": profit[lab], "i": at})
        cnt = lf.groupby("key", sort=False)["p"].transform("size").to_numpy()
        lf = lf[cnt >= 2]
        if len(lf):
            for name, asc in (("best", False), ("worst", True)):
                one = lf.sort_values("p", ascending=asc, kind="mergesort").drop_duplicates("key", keep="first") \
                    .set_index("key")["i"].to_numpy()
                idx = pd.Index(f["key"].to_numpy()[one])
                t[f"{name}_p"] = pd.Series(profit[one], index=idx)
                t[f"{name}_q"] = pd.Series(qty[one], index=idx)
    ri = rep.reindex(t.index).to_numpy()
    for c, col in (("o_cost", "unit_cost"), ("o_price", "unit_price")):
        t[c] = f[col].to_numpy(dtype="float64")[ri] if col in f.columns else np.nan
    t["o_class"] = t["o_class"].astype("category")
    t["o_method"] = t["o_method"].astype("category")
    t.index.name = "key"
    return t.reset_index()[list(DEAL_COLS) + extra]


def _record(r: Any) -> dict:
    """A deal of the table (a row of _deal_table, as itertuples gives it) as the page's rows are built from."""
    has_o = isinstance(r.o_class, str)
    best = (_num(r.best_p), _q(r.best_q)) if _num(r.best_p) is not None else None
    worst = (_num(r.worst_p), _q(r.worst_q)) if _num(r.worst_p) is not None else None
    code = lambda v: int(v) if _num(v) is not None else None
    return {"key": r.key, "options": int(r.options), "qmin": _q(r.qmin), "qmax": _q(r.qmax), "cmin": _num(r.cmin),
            "cmax": _num(r.cmax), "pmin": _num(r.pmin), "pmax": _num(r.pmax), "chosen": _q(r.chosen),
            "outcome": {"qty": _q(r.o_qty), "profit": _num(r.o_profit), "class": r.o_class,
                        "method": r.o_method if isinstance(r.o_method, str) else None,
                        "p34": code(getattr(r, "o_p34", None)), "blank": code(getattr(r, "o_blank", None)),
                        "p34_open": code(getattr(r, "o_p34_open", None)),
                        "what": getattr(r, "o__what", None)} if has_o else None,
            "best": best, "worst": worst, "sold_units": _num(r.sold),
            "x_blank": code(getattr(r, "x_blank", None)) or 0, "x_method": _text(getattr(r, "x_method", None)),
            "x_dropped": bool(getattr(r, "x_dropped", False)), "x_what": getattr(r, "x_what", None)}


def _code_words(p34c: Any, blank: Any, method: Any, profit: Any, mk: dict, what: Any = None,
                p34o: Any = None) -> str:
    W = WORDS["code"]
    c = _q(p34c)
    if c is None or c < 0:
        return ""
    if c == P34_INCOMPLETE:
        return W["incomplete"].format(what=what or "key / T / qty")
    learns = W["learned"]
    if c == P34_UNSETTLED:
        if not mk.get("counted"):
            return W["unsettled"].format(until=_until(mk))
        c = _q(p34o)
        learns = W["unsettled_learned_past" if mk.get("past") else "unsettled_learned"].format(until=_until(mk))
    if c == P34_COMPUTED:
        return W["computed"]
    bk = _q(blank) or 0
    if bk == BLANK_POLICY:
        return W["policy"]
    if bk == BLANK_METHOD:
        return W["method"].format(method=_text(method) or "its method")
    if bk == BLANK_RISK:
        return W["risk"]
    return learns if _num(profit) is not None else W["none"]


def _learned(p34c: Any, blank: Any, profit: Any, mk: dict, p34o: Any = None) -> bool:
    c, bk = _q(p34c), _q(blank) or 0
    return _num(profit) is not None and bk == 0 and (c == 0 or (c == P34_UNSETTLED and bool(mk.get("counted"))
                                                                and _q(p34o) in (None, -1, 0)))


def _sale_words(code: Any, mk_learned: bool) -> str:
    W = WORDS["sale_code"]
    c = _q(code)
    if c is None or c < 0:
        return ""
    if c == SALE_NOT_COUNTED:
        return W["counted_open"] if mk_learned else W["not_counted"]
    if c == SALE_UNKNOWN_KEY:
        return W["unknown"]
    return W["counted"]


def _sold(s: dict | None, b: dict, learned: bool = False) -> dict | None:
    if not s:
        return None
    units = _q(s["units"])
    src = ", ".join(f"{_exact(n)} {WORDS['class'].get(k, k)}" for k, n in sorted(s["sources"].items(),
                                                                                  key=lambda x: -x[1])) \
        if s["sources"] else WORDS["class"]["unstated"]
    revenue = _money(s["revenue"], b) if s["priced"] else None
    label = WORDS["sold"].format(units=units, revenue=revenue) if revenue else WORDS["sold_units"].format(units=units)
    late = 0 if learned else int((s.get("codes") or {}).get(SALE_NOT_COUNTED, 0))
    tip = WORDS["sold_tip"].format(rows=_exact(s["rows"]), source=src)
    return {"units": units, "revenue_text": revenue, "rows": s["rows"], "label": label,
            "units_label": WORDS["sold_units"].format(units=units), "source_label": tip, "late_rows": late,
            "late_label": WORDS["sold_late"][_int0(s["rows"]) != 1].format(n=_exact(late), rows=_exact(s["rows"]))
            if late else ""}


def _near(sm: dict, pos: int, step: int) -> tuple[str | None, float | None]:
    ms = sm.get("menus") or []
    i = pos + step
    while 0 <= i < len(ms):
        e = ms[i]
        if isinstance(e, dict) and e.get("menu") is not None:
            return menu_text(e["menu"]), _pick_T(sm, e)
        i += step
    return None, None


def _clip(text: str, n: int) -> str:
    t = " ".join(str(text or "").split())
    for stop in (" (", "; ", ". "):
        if stop in t:
            t = t.split(stop, 1)[0]
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _header(b: dict, file: str) -> dict:
    p = b.get("params") or {}
    if isinstance(p, str):
        p = db.jload(p, {}) or {}
    t_unit, horizon = _clip(p.get("t_unit") or "", 60), _clip(p.get("horizon") or "", 100)
    from . import money
    cur = money._cur(b)
    label = (WORDS["header"].format(t_unit=t_unit, horizon=horizon, currency=cur, file=file) if t_unit and horizon
             else WORDS["header_bare"].format(currency=cur, file=file))
    full = [" ".join(str(p.get(k) or "").split())[:500] for k in ("t_unit", "horizon")]
    return {"t_unit": t_unit or None, "horizon": horizon or None, "currency": cur, "file": file, "label": label,
            "tip": WORDS["header_tip"].format(t_unit=full[0], horizon=full[1]) if t_unit and horizon else None}


def _locate(b: dict, mid: str, T: Any, *, view: str | None, fit: str | None,
            rid: str | None) -> tuple[dict, dict, int, str | None]:
    sel = _choose(b, view=view if view in VIEWS else None, fit=fit or None, rid=rid or None)
    sm = _read(b["id"], sel)
    pos = _pair(sm, mid, T) if sm is not None else None
    moved = None
    if pos is None and sel["view"] == "in_use":
        alt = _elsewhere(b, mid, T, sel["rid"], sel["state"])
        if alt is not None:
            sel, sm, pos, moved = alt
    if sm is None:
        raise HTTPException(404, WORDS["empty_states"][sel["state"]]["label"])
    if pos is None:
        raise HTTPException(404, WORDS["gone_request"].format(id=mid))
    return sel, sm, pos, moved


def _elsewhere(b: dict, mid: str, T: Any, skip: str | None, state: str) -> tuple[dict, dict, int, str] | None:
    from . import p34_request
    bid = b["id"]
    cands = []
    if _named_in_time(b):
        try:
            nxt = p34_request.next_(b)
        except Exception:
            nxt = None
        if nxt and nxt.get("rid") and nxt.get("kept"):
            cands.append(("next", nxt["rid"]))
    try:
        d = p34_request.root() / bid
        got = sorted(((p.stat().st_mtime, p.name) for p in d.iterdir() if not p.name.startswith(".")), reverse=True)
    except OSError:
        got = []
    cands += [("rid", r) for _at_, r in got[:SUMMARIES_KEPT]]
    for view, r in cands:
        sm = _summary(bid, r) if r != skip else None
        pos = _pair(sm, mid, T) if sm is not None else None
        if pos is not None:
            sel = {"view": view, "rid": r, "path": p34_request.kept(bid, r), "state": "kept", "use": None,
                   "fit": None, "next": None}
            what = WORDS["elsewhere_next"] if view == "next" else WORDS["elsewhere_rid"].format(
                built=_at(sm.get("built_at")))
            words = WORDS["elsewhere"] if state == "kept" else WORDS["elsewhere_unread"][state]
            return sel, sm, pos, words.format(id=mid, what=what)
    return None


def _page(b: dict, mid: str, sel: dict, sm: dict, pos: int) -> dict:
    entry = sm["menus"][pos]
    T = _t(entry.get("T"))
    block = _block(b, sm, sel["rid"])
    mk = _entry_mark(entry, block)
    as_sent = _as_sent(mk)
    pair = T if _int0(sm.get("version")) >= 3 else None
    return {"entry": entry, "T": T, "pair": pair, "block": block, "mark": mk, "as_sent": as_sent,
            "M": _menu(b, mid, sel["rid"], sel["path"], pair, as_sent is not None)}


def _grey(as_sent: str | None, code: Any, profit: Any) -> bool:
    return as_sent is not None and _num(profit) is not None and _q(code) in (P34_UNSETTLED, -1, None)


def detail(b: dict, mid: str, *, offset: int = 0, limit: int = PAGE_DEFAULT, q: str = "", sort: str = "profit",
           view: str | None = None, fit: str | None = None, rid: str | None = None, T: Any = None) -> dict:
    from .menu_items import catalog_lookup, catalog_search
    mid = str(mid)
    q = (q or "").strip()[:100]
    sort = sort if sort in SORTS else "profit"
    offset, limit = max(0, int(offset)), max(1, min(int(limit), PAGE_MAX))
    import numpy as np
    import pandas as pd
    from . import line_view
    sel, sm, pos, moved = _locate(b, mid, T, view=view, fit=fit, rid=rid)
    rid = sel["rid"]
    pg = _page(b, mid, sel, sm, pos)
    M, entry, block, mk, as_sent = pg["M"], pg["entry"], pg["block"], pg["mark"], pg["as_sent"]
    deals = M["deals"]
    tr = line_view.trace(b)
    grouped = tr["format"] != "legacy"
    if q:
        ql = q.lower()
        by_title = catalog_search(b["folder"], deals["key"], ql)
        tl = pd.Series(by_title if by_title is not None else False, index=deals.index, dtype=bool)
        if grouped:
            hits = {h["key"] for h in line_view.search(b, "menus", q, most=line_view.KEYS_MAX, menu=mid)}
            tl = tl | deals["key"].isin(hits)
        deals = deals[(deals["key"].str.lower().str.contains(ql, regex=False) | tl).to_numpy(dtype=bool)]
    names = deals["key"].astype(str).to_numpy(dtype=object)
    if sort == "key":
        o = np.argsort(names, kind="stable")
    else:
        v = deals[{"cost": "cmin", "sold": "sold"}.get(sort, "o_profit")].to_numpy(dtype="float64")
        has = ~np.isnan(v)
        o = np.lexsort((names, np.where(has, v if sort == "cost" else -v, 0.0), ~has))
    total = len(deals)
    if offset >= total:
        offset = max(0, (total - 1) // limit * limit)
    page = [_record(r) for r in deals.iloc[o[offset:offset + limit]].itertuples(index=False)]
    keys = [d["key"] for d in page]
    titles = catalog_lookup(b["folder"], keys) if page else {}
    lines = line_view.resolve(b, "menus", keys) if grouped and page else {}
    alt = {k: line_view.key_on(line_view.line_of(k), "0") for k in keys
           if grouped and line_view.line_of(k) and line_view.menu_of(k) == mid}
    preds = _predictions(b["id"], keys)
    if alt:
        preds = {**preds, **_predictions(b["id"], sorted(set(alt.values())), cap=LINE_CANDIDATES)}
    ours = _ours(b["id"], lines=bool(alt))
    at = _index(sm)["rank"]
    (prev, prev_T), (nxt, next_T) = _near(sm, pos, 1), _near(sm, pos, -1)
    rows = []
    for d in page:
        cat = titles.get(d["key"]) or {}
        o = d["outcome"]
        if o is not None:
            qty = o["qty"]
            per = (o["profit"] / qty) if o["profit"] is not None and qty else None
            learned = _learned(o["p34"], o["blank"], o["profit"], mk, o.get("p34_open"))
            grey = _grey(as_sent, o["p34"], o["profit"])
            outcome = {"qty": qty, "profit": o["profit"], "profit_text": _signed_money(o["profit"], b),
                       "per_unit_text": WORDS["per_unit"].format(v=_signed_money(per, b)) if per is not None else None,
                       "class": o["class"], "class_label": WORDS["class"][o["class"]],
                       "class_tip": _class_tip(o["class"]), "method": o["method"], "p34": o["p34"],
                       "blank": o["blank"], "learned": learned,
                       "code_label": "" if learned or grey else _code_words(o["p34"], o["blank"], o["method"],
                                                                            o["profit"], mk, o.get("what"),
                                                                            o.get("p34_open")),
                       "as_sent": grey,
                       "label": WORDS["at_qty"].format(profit=_signed_money(o["profit"], b), qty=qty)
                       if qty is not None else _signed_money(o["profit"], b)}
        else:
            why = ""
            if d["x_blank"]:
                why = _code_words(0, d["x_blank"], d["x_method"], None, mk)
            elif d["x_dropped"]:
                why = _code_words(P34_INCOMPLETE, 0, None, None, mk, d["x_what"])
            outcome = {"qty": None, "profit": None, "profit_text": WORDS["no_outcome"], "per_unit_text": None,
                       "class": "none", "class_label": WORDS["class"]["none"], "class_tip": _class_tip("none"),
                       "method": None, "p34": None, "blank": d["x_blank"] or None, "learned": False,
                       "code_label": why, "as_sent": False, "label": WORDS["no_outcome"]}
        pr = _pick(preds.get(d["key"]), at, mid)
        ow = _pick(ours.get(d["key"]), at, mid)
        if d["key"] in alt:
            pr = pr or _pick_line(preds.get(alt[d["key"]]), at, mid)
            ow = ow or _pick_line(ours.get(alt[d["key"]]), at, mid)
        ln = lines.get(d["key"])
        rows.append({
            "key": d["key"], "title": cat.get("title") or ((ln or {}).get("title") if grouped else None),
            "url": cat.get("url"), "options": d["options"],
            "qty_range": _range(d["qmin"], d["qmax"]), "unit_cost": d["cmin"],
            "unit_cost_max": d["cmax"] if d["cmax"] != d["cmin"] else None, "unit_price": d["pmin"],
            "unit_price_max": d["pmax"] if d["pmax"] != d["pmin"] else None,
            "chosen_qty": d["chosen"], "chosen_label": (str(d["chosen"]) if d["chosen"] is not None else
                                                        WORDS["none"] if M["has_chosen"] else WORDS["not_recorded"]),
            "outcome": outcome,
            "best_text": WORDS["best"].format(profit=_signed_money(d["best"][0], b), qty=d["best"][1])
            if d["best"] else None,
            "worst_text": WORDS["worst"].format(profit=_signed_money(d["worst"][0], b), qty=d["worst"][1])
            if d["worst"] else None,
            "sold": _sold(M["sales"].get(d["key"]), b, bool(block.get("learned"))),
            "prediction": {"fit": pr["fit"], "qty": pr["qty"], "profit": pr["profit"], "other": pr["other"],
                           "label": WORDS["predicted"].format(qty=pr["qty"] if pr["qty"] is not None else "?",
                                                              profit=_signed_money(pr["profit"], b))
                           + (WORDS["other_menu"] if pr["other"] else ""),
                           "tip": (WORDS["predicted_other_tip"] if pr["other"] else WORDS["predicted_tip"])
                           .format(fit=pr["fit_label"])} if pr else None,
            "ours": {"tid": ow["tid"], "status_label": ow["status"], "other": ow["other"],
                     "label": WORDS["ours"].format(tid=ow["tid"], status=ow["status"])
                     + (WORDS["other_menu"] if ow["other"] else ""),
                     "tip": (WORDS["ours_other_tip"] if ow["other"] else WORDS["ours_tip"])
                     .format(tid=ow["tid"], status=ow["status"])} if ow else None,
            **({"line": {k: ln.get(k) for k in ("line", "items_n", "items_label", "note", "cost_min", "cost_max")}}
               if grouped and ln else {})})
    n_rows = M["n_rows"]
    lr, computed = entry.get("learned") or {}, 0
    if mk.get("unsettled"):
        ifl = entry.get("if_learned") if mk.get("counted") and isinstance(entry.get("if_learned"), dict) else {}
        lr, computed = ifl.get("learned") or {}, _int0(ifl.get("computed"))
    learned_label = WORDS["menu_learned"].format(
        labelled=_many(lr.get("labelled"), "outcomes"), profits=_exact(lr.get("profits")),
        losses=_many(lr.get("losses"), "losses"),
        even=_exact(lr.get("break_even"))) if lr else None
    note = WORDS["histogram_note_unsettled"] if as_sent else WORDS["histogram_note"]
    settings, policy = _built_with(sm.get("_manifest"))
    return {"menu": mid, "label": WORDS["menu"].format(id=mid), "T": _num(pg["T"]), "pick_T": _pick_T(sm, entry),
            "rank": pos, "prev": prev, "prev_T": prev_T, "next": nxt, "next_T": next_T,
            "rid": rid, "view": sel["view"], "moved_label": moved,
            "header": _header(b, WORDS["header_file"].format(rid=rid)),
            "sub": WORDS["deals"].format(n=_exact(len(M["deals"])), rows=_exact(n_rows)),
            "total_deals": len(M["deals"]), "option_rows": n_rows, "total": total, "offset": offset, "limit": limit,
            "found_label": WORDS["found"].format(total=_exact(total), n=_exact(len(M["deals"])), q=q) if q else None,
            "note": WORDS["capped"].format(n=_exact(n_rows)) if M["capped"] else None,
            "learned_label": learned_label, "left_out_label": _menu_left_out(entry, computed),
            "policy": policy, "policy_label": _policy_label(settings, policy), "q": q, "sort": sort,
            "unsettled": block, "mark": mk, "as_sent": as_sent, "unsettled_label": _left_out(mk),
            "unsettled_banner": _banner(mk),
            "deals": rows, "words": _detail_words(), "unit": _unit(b),
            "histograms": M["histograms"], "histograms_capped": M["capped"],
            "histogram_note": note if not M["capped"] else
                f"Distributions cover only the first {_exact(n_rows)} option rows read from this menu. " + note,
            "empty": WORDS["no_deals"] if not rows else None,
            **({"lines": {**(line_view.trace_view(b) or {}), "words": line_view.view_words()}} if grouped else {})}


def _menu_left_out(entry: dict, computed: int = 0) -> str:
    if not entry:
        return ""
    lo, bl = entry.get("left_out") or {}, entry.get("blank") or {}
    P = WORDS["left_out_parts"]
    parts = []
    n = _int0(lo.get("computed")) + _int0(computed)
    if n:
        parts.append(_many(n, P["computed"]))
    if _blank_n(bl):
        parts.append(_many(_blank_n(bl), P["blank"], why=_blank_why(bl)))
    if _int0(lo.get("incomplete")):
        parts.append(_many(lo["incomplete"], P["incomplete"]))
    if _int0(entry.get("no_label")):
        parts.append(_many(entry["no_label"], P["none"]))
    return WORDS["left_out"].format(parts=" · ".join(parts)) if parts else ""


def _unit(b: dict) -> dict:
    from .profile import _unit as u
    return u(b)


def _class_tip(cls: str) -> str:
    from .labels import CLASS_WORDS
    return CLASS_WORDS.get(cls, "")


def _range(a: Any, b: Any) -> str | None:
    if a is None and b is None:
        return None
    if a is None or b is None or a == b:
        v = a if a is not None else b
        return f"{v:,}" if isinstance(v, int) else str(v)
    return f"{a:,}–{b:,}" if isinstance(a, int) and isinstance(b, int) else f"{a}–{b}"


def _detail_words() -> dict:
    return {x: WORDS[x] for x in ("columns", "column_tips", "none", "prev", "next", "prev_tip", "next_tip", "sorts",
                                  "sort_label", "search", "pager", "link", "link_tip", "deal_tip")}



def _option(r: Any, b: dict, g: Any, mk: dict, as_sent: str | None, *, codes: bool) -> dict:
    """One option row of a deal as the dialog shows it — with its codes and their words (`codes`: a kept request's)."""
    profit = _num(r.get("profit"))
    method = _text(r.get("label_method"))
    p34c = _q(r.get("p34")) if codes else None
    blank = _q(r.get("blank")) if codes else None
    p34o = _q(r.get("p34_open")) if codes else None
    learned = bool(_learned(p34c, blank, profit, mk, p34o)) if codes else None
    return {"qty": _q(r.get("qty")), "unit_cost": _num(r.get("unit_cost")), "unit_price": _num(r.get("unit_price")),
            "profit": profit, "profit_text": _signed_money(profit, b) if profit is not None else WORDS["no_outcome"],
            "as_sent": _grey(as_sent, p34c if codes else None, profit),
            "class": r["cls"], "class_label": WORDS["class"][r["cls"]], "class_tip": _class_tip(r["cls"]),
            "method": method,
            "chosen": (WORDS["yes"] if _truthy(r.get("historically_chosen")) else WORDS["no"])
            if "historically_chosen" in g.columns else WORDS["not_recorded"],
            "available": (WORDS["yes"] if _available(r.get("historically_available")) else WORDS["no"])
            if "historically_available" in g.columns else WORDS["not_recorded"],
            "p34": p34c, "blank": blank, "learned": learned,
            "code_label": _code_words(p34c, blank, method, profit, mk, r.get("_what"), p34o) if codes else ""}


def _sale(r: dict, b: dict, *, learned: bool, codes: bool) -> dict:
    qv, pv = _num(r.get("qty")), _num(r.get("price"))
    src = str(r.get("sale_source") or "").strip().lower()
    if src == "nan":
        src = ""
    code = _q(r.get("p34")) if codes else None
    return {"T": _num(r.get("T")), "qty": _q(qv), "price": pv,
            "revenue_text": _money(qv * pv, b) if qv is not None and pv is not None else WORDS["none"],
            "source": WORDS["class"].get(src, src or WORDS["class"]["unstated"]),
            "method": _text(r.get("sale_method")), "p34": code,
            "code_label": _sale_words(code, learned) if codes else ""}


def deal(b: dict, mid: str, key: str, *, rid: str | None = None, view: str | None = None,
         fit: str | None = None, T: Any = None) -> dict:
    from .menu_items import catalog_lookup
    mid, key = str(mid), str(key)
    dossier = rid is None and view is None and fit is None
    if dossier:
        got = _dossier(b, mid, key, T)
        if got is None:
            return _data_deal(b, mid, key)
        sel, sm, pos, pg = got
    else:
        sel, sm, pos, _moved = _locate(b, mid, T, view=view, fit=fit, rid=rid)
        pg = _page(b, mid, sel, sm, pos)
    rid, fold = sel["rid"], sel["path"]
    M, block, mk, as_sent = pg["M"], pg["block"], pg["mark"], pg["as_sent"]
    if not (M["deals"]["key"] == key).any():
        raise HTTPException(404, f"no deal {key} in menu {mid}")
    unread = None
    with _read_lock:
        where: list = []
        try:
            r = menu_rows(fold / "menus.parquet", mid, key=key, most=DEAL_ROWS_MAX + 1, where=where)
            g = _prepare(_with_codes(r["frame"], fold / "menus.labels.parquet", where, fold / "menus.parquet"))
        except Exception:
            unread = _unread(b["id"], rid, fold)
    try:
        s = _sales(fold / "sales.parquet", [key], rows_of=key, side=fold / "sales.labels.parquet") \
            if unread is None else None
    except Exception:
        unread = _unread(b["id"], rid, fold)
    if unread is not None:
        if dossier:
            return _data_deal(b, mid, key)
        raise unread
    if pg["pair"] is not None and "T" in g.columns:
        g = g[(g["T"] == pg["pair"]).to_numpy()].reset_index(drop=True)
    if not len(g):
        raise HTTPException(404, f"no deal {key} in menu {mid}")
    g["_what"] = _incomplete_what(g)
    opts = [_option(r, b, g, mk, as_sent, codes=True) for _i, r in g.iloc[:DEAL_ROWS_MAX].iterrows()]
    learned = bool(block.get("learned"))
    sales = [_sale(x, b, learned=learned, codes=True) for x in s["rows"]]
    extra = _deal_extra(b, key)
    return {**extra, "key": key, "menu": mid, "T": _num(pg["T"]), "rid": rid,
            **_deal_title(b, key, catalog_lookup, extra),
            "label": WORDS["deal_title"].format(key=key), "options_label": WORDS["deal_options"].format(menu=mid),
            "sales_label": WORDS["deal_sales"] if sales else WORDS["deal_no_sales"], "options": opts,
            "sales": sales, "note": WORDS["deal_capped"].format(n=DEAL_ROWS_MAX) if len(g) > DEAL_ROWS_MAX else None,
            "columns": dict(WORDS["deal_cols"]), "sale_columns": dict(WORDS["sale_cols"]), "unit": _unit(b),
            "link": WORDS["link"], "link_tip": WORDS["link_tip"], "close": WORDS["close"],
            "close_tip": WORDS["close_tip"], "unsettled": block, "mark": mk, "as_sent": as_sent,
            "unsettled_label": _left_out(mk), "unsettled_banner": _banner(mk)}


def _dossier(b: dict, mid: str, key: str, T: Any) -> tuple[dict, dict, int, dict] | None:
    p = _menus_path(b)
    now = p34.file_sig(p)
    if now is None:
        return None
    for view in ("in_use", "next"):
        if view == "next" and not _named_in_time(b):
            break
        try:
            sel = _choose(b, view=view)
            sm = _read(b["id"], sel)
            sig = ((sm or {}).get("_manifest") or {}).get("sig") or {}
            if sm is None or (sig.get("tables") or {}).get("menus") != [p.name, now[1], now[2]]:
                continue
            for pos in [_pair(sm, mid, T)] if T is not None else _index(sm)["at"].get(mid) or []:
                pg = _page(b, mid, sel, sm, pos) if pos is not None else None
                if pg is not None and (pg["M"]["deals"]["key"] == key).any():
                    return sel, sm, pos, pg
        except Exception:
            continue
    return None


def _deal_title(b: dict, key: str, lookup: Any, extra: dict) -> dict:
    cat = lookup(b["folder"], [key]).get(key) or {}
    title, url = cat.get("title") or extra.get("line_title"), cat.get("url")
    tip = WORDS["title_now"] if cat.get("title") or (url and not title) else WORDS["line_title_now"] if title else None
    return {"title": title, "url": url, "title_tip": tip}


def _deal_extra(b: dict, key: str) -> dict:
    from . import line_view
    if not line_view.grouped(b):
        return {}
    ln = line_view.resolve(b, "menus", [key], items_max=DEAL_ROWS_MAX).get(key) or {}
    return {"line": ln, "line_sales": line_view.sales_of(b, key), "line_title": ln.get("title"),
            "line_source": WORDS["line_now"],
            "lines": {**(line_view.trace_view(b) or {}), "words": line_view.view_words()}}


def _menus_path(b: dict) -> pathlib.Path | None:
    return p34.table_path(b["folder"], "menus") if b.get("folder") else None


def _data_deal(b: dict, mid: str, key: str) -> dict:
    from .menu_items import catalog_lookup
    path = _menus_path(b)
    if path is None or path.suffix not in (".parquet", ".csv"):
        raise HTTPException(404, WORDS["gone"].format(id=mid))
    with _read_lock:
        try:
            r = menu_rows(path, mid, key=key, most=DEAL_ROWS_MAX + 1)
        except Exception:
            raise HTTPException(409, WORDS["empty_unreadable"]["label"]) from None
    if not r["found"]:
        raise HTTPException(404, WORDS["gone"].format(id=mid))
    g = _prepare(r["frame"])
    if not len(g):
        raise HTTPException(404, f"no deal {key} in menu {mid}")
    T = _t(g["T"].max()) if "T" in g.columns else None
    block = _unsettled_block(b)
    mk = unsettled.mark(T, block)
    as_sent = _as_sent(mk, data=True)
    opts = [_option(x, b, g, mk, as_sent, codes=False) for _i, x in g.iloc[:DEAL_ROWS_MAX].iterrows()]
    spath = p34.table_path(b["folder"], "sales") if b.get("folder") else None
    s = _sales(spath, [key], rows_of=key)
    sales = [_sale(x, b, learned=False, codes=False) for x in s["rows"]]
    extra = _deal_extra(b, key)
    title = _deal_title(b, key, catalog_lookup, extra)
    return {**extra, "key": key, "menu": mid, "T": _num(T), "rid": None, **title,
            "source_label": WORDS["as_in_data_source"],
            "label": WORDS["deal_title"].format(key=key), "options_label": WORDS["deal_options"].format(menu=mid),
            "sales_label": WORDS["deal_sales_data"] if sales else WORDS["deal_no_sales"], "options": opts,
            "sales": sales, "note": WORDS["deal_capped"].format(n=DEAL_ROWS_MAX) if len(g) > DEAL_ROWS_MAX else None,
            "columns": dict(WORDS["deal_cols"]), "sale_columns": dict(WORDS["sale_cols"]), "unit": _unit(b),
            "link": WORDS["link"], "link_tip": WORDS["link_tip"], "close": WORDS["close"],
            "close_tip": WORDS["close_tip"], "unsettled": block, "mark": mk, "as_sent": as_sent,
            "unsettled_label": _left_out(mk), "unsettled_banner": _banner(mk, data=True)}



def _int(v: Any, default: int) -> int:
    try:
        return max(0, int(float(v)))
    except (TypeError, ValueError, OverflowError):
        return default


def _sel_args(view: str, fit: str, rid: str, T: str = "") -> dict:
    return {"view": view or ("in_use" if not (rid or fit) else None), "fit": fit or None, "rid": rid or None,
            "T": _t(T) if T not in (None, "") else None}


@router.get("/api/businesses/{bid}/history/menus")
def history_menus(bid: str, offset: str = "0", limit: str = str(PAGE_DEFAULT), fit: str = "", view: str = "",
                  rid: str = ""):
    """The historical menus of a kept request, newest first: the model in use's (default), the next build's (`view=next`), a fit's (`fit`) or a named request's (`rid`)."""
    return listing(_biz(bid), offset=_int(offset, 0), limit=_int(limit, PAGE_DEFAULT) or PAGE_DEFAULT,
                   fit=fit or None, view=view or None, rid=rid or None)


@router.get("/api/businesses/{bid}/history/menus/{menu}")
def history_menu(bid: str, menu: str, offset: str = "0", limit: str = str(PAGE_DEFAULT), q: str = "",
                 sort: str = "profit", rid: str = "", view: str = "", fit: str = "", T: str = ""):
    return detail(_biz(bid), menu, offset=_int(offset, 0), limit=_int(limit, PAGE_DEFAULT) or PAGE_DEFAULT, q=q,
                  sort=sort, **_sel_args(view, fit, rid, T))


@router.get("/api/businesses/{bid}/history/menus/{menu}/deal")
def history_menu_deal(bid: str, menu: str, key: str = "", rid: str = "", view: str = "", fit: str = "",
                      T: str = ""):
    if not key:
        raise HTTPException(422, {"errors": ["key: the deal's key"]})
    return deal(_biz(bid), menu, key, **_sel_args(view, fit, rid, T))



@router.get("/api/businesses/{bid}/history/menu")
def history_menu_by_id(bid: str, menu: str = "", offset: str = "0", limit: str = str(PAGE_DEFAULT), q: str = "",
                       sort: str = "profit", rid: str = "", view: str = "", fit: str = "", T: str = ""):
    """One historical menu's deals (`menu`: its id as the list shows it; `rid`: the request the list shows; `T`: its pick_T)."""
    if not menu:
        raise HTTPException(422, {"errors": ["menu: the historical menu's id"]})
    return history_menu(bid, menu, offset=offset, limit=limit, q=q, sort=sort, rid=rid, view=view, fit=fit, T=T)


@router.get("/api/businesses/{bid}/history/deal")
def history_deal_by_id(bid: str, menu: str = "", key: str = "", rid: str = "", view: str = "", fit: str = "",
                       T: str = ""):
    """One deal of a historical menu (`menu`: its id as the list shows it; `key`: the deal's; `T`: its pick_T)."""
    if not menu:
        raise HTTPException(422, {"errors": ["menu: the historical menu's id"]})
    return history_menu_deal(bid, menu, key, rid=rid, view=view, fit=fit, T=T)


@router.post("/api/businesses/{bid}/history/prepare")
def history_prepare(bid: str, request: Request = None):
    from . import archive
    b = _biz(bid)
    archive.refuse_if_archived(b)
    got = prepare_start(b)
    return {**got, "label": (WORDS["preparing"] if got["started"] else WORDS["prepare_busy"]).format(
        at=_at(got.get("since")))}
