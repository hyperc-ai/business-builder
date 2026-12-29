from __future__ import annotations

import bisect
import collections
import hashlib
import json
import math
import re
import textwrap
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, db, events, safety
from . import workflow_schema

router = APIRouter()

db.ensure_column("businesses", "portfolio_budget", "REAL")
db.register_schema("CREATE INDEX IF NOT EXISTS sizing_runs_active ON runs(role) WHERE status IN ('queued','running');")

ALGO = 1
MAX_LINES = 1000
MAX_OPTIONS = 200
WHOLE_MAX = 100_000
LADDER_N = 12
CAPS = {"tiers": 10, "first": 10, "random": 36, "qty": 16, "cladder": 12, "items": 30, "volume": 30, "wladder": 12}
MAX_POINTS = sum(CAPS.values()) + 4
EPS = 1e-9
CACHE_N = 32
TICK_S = 60
SIZE_CART_GRACE_S = 120
SIZE_CART_RETRY_S = 1200
SIZE_CART_TRIES = 2
CART_ROLE = "cart_resize"
CHECKLIST_MARK = "Portfolio size (Portfolios tab):"
BUDGET_MAX = 1_000_000_000

_CURVE = {"full", "tiers", "first", "qty", "ladder", "items", "volume"}
_FEE_RE = re.compile(r"(?i)^\s*(?:USD|EUR|GBP|\$|€|£)?\s*(\d+(?:\.\d+)?)\s*(?:USD|EUR|GBP|\$|€|£)?\s*"
                     r"(?:(?:per|/|a)\s*(?:ordered\s+)?unit)?\.?\s*$")
_BUDGET_RE = (re.compile(r"(?i)(?:US\$|\$|USD)\s?(\d[\d,]*(?:\.\d+)?)\s*(k)?\b"),
              re.compile(r"(?i)(\d[\d,]*(?:\.\d+)?)\s*(k)?\s*(?:USD|\$)"))
_BARE_RE = re.compile(r"^\d[\d,]*(?:\.\d+)?$")



TITLE = "Size this portfolio"
TEXT = ("Each dot is a portfolio built from this one's lines — no new P34 fit. Pick one, check its lines, then use "
        "it.")
FULL_LABEL = "The full portfolio (as proposed)"
ESTIMATE_NOTE = ("Hollow dots: profit is an estimate — P34 predicted profit only at the quantities it chose; a smaller "
                 "quantity's profit is that prediction scaled down, and cannot be checked before the market settles.")
GATED_TEXT = ("This market's P34 results pass through HyperC's sponsor allowance: when it cuts a portfolio it keeps "
              "the picks with the smallest predicted profit and drops the best ones — P34 does not say whether it cut "
              "this one. The sizes below cut it further.")
FEES_UNKNOWN = ("fees not included — the market may charge fees on top (its unit fee, funding, a monthly fee)")
BASIS_TEXT = {"lanes": "P34's confidence steps (its predicted profit at stricter and looser confidence, per item)",
              "roc": "Ranked by predicted return (profit per dollar) — P34 sent no per-item confidence steps for this "
                     "fit."}
BASIS_LABEL = {"lanes": "P34's confidence steps", "roc": "Ranked by predicted return"}
FIRST = {"lanes": "Confidence first", "roc": "Best return first"}
ONE_UNIT = "One line at one unit: there is nothing smaller to build."
ONE_TIER = ("P34's confidence steps put every line in the same step — ranked by predicted return (profit per dollar) "
            "instead.")
AGENT_REFUSED = ("Only the member chooses a portfolio's size (Portfolios tab): it decides how much of their money goes "
                 "to the market. {who} can read the sizes: GET portfolios/{tid}/sizing.")
ROBOT_REFUSED = ("The robot never chooses a portfolio's size: the member does on the Portfolios tab (or the app, under "
                 "autopilot, for the member's budget).")
CART_AGENT_REFUSED = ("Only the member asks for the market's cart to be rebuilt or adjusts it (Portfolios tab). {who} "
                      "can read where it stands: GET portfolios/{tid}/sizing → cart.")
ACTION = {"op": "size", "label": "Use this size",
          "tip": "Record this size: the card, “I placed this order” and the robots use it. The lines stay as proposed.",
          "same_tip": "This size is already in use"}
UNDO_LABEL = "Back to the full portfolio"
UNDO_TIP = ("Drop the size you chose: the card, “I placed this order” and the robots use the full portfolio again.")
BY_APP = "the app (autopilot, your budget)"
BY_RISK = "the app (your order size rule, Risk tab)"
RISK_HEAD = "Your order size rule"
RISK_RULE = {"min_lot": "the smallest lot of each item", "times": "up to {n} × the smallest lot of each item",
             "p34": "P34's quantities"}
SCALED_QTY = "{q} ({lots} lots of P34's {Q})"
SCALED_MAX = "at most {q}, the quantity of the size in use for “{k}”"
RISK_SCALED = "up to {n} lots of each item (one lot is P34's quantity)"
RISK_DEPTH = ", no more than is expected to sell"
RISK_LEGEND = "Square: your order size rule's size (Risk tab)"
RISK_ALSO = "your order size rule"
RISK_RECOMMENDED = "Recommended by your order size rule (Risk tab): {label} — {items}, {total}."
RISK_SMALLER = "it asks for a smaller size than the full portfolio"
RISK_OTHER = "it asks for less of an item than the size in use holds"
RISK_UNREAD = "the rule could not be read just now, so nothing says this size follows it"
RISK_EXECUTE = ("ORDER SIZE RULE: {rule} (the member's; Risk tab). Propose EVERY selected line at P34's quantity as "
                "usual — never lower a quantity for it yourself: the app sizes the proposal. Propose BEFORE you build "
                "the market's cart (no `--checkout-url`), read the reply's `sizing`, build the cart for exactly "
                "`sizing.selection.lines` (the full selection when it is null) and report it with `hcb trade cart --id "
                "N --size <sizing.sig> --checkout-url URL --availability FILE`. Give each line `qty_options` when the market sells it only "
                "in lots, and `expected_units` — how many units of it you expect to sell while you hold it — when the "
                "market's data says: the app caps the size by it.")
RISK_NOTHING = "nothing in this portfolio fits it"
COMMIT_QTY_LABEL = "Quantity placed"
COMMIT_QTY_TIP = "How many you placed (at most the proposed quantity)"
COMMIT_ALL_TIP = "Tick every line at its proposed quantity — you placed the whole order"
REPORT_QTY_TIP = "How many were filled (empty: as placed)"
POINT_HEADERS = {"key": "Key", "title": "Title", "qty": "Quantity", "cost": "Total cost", "profit": "Expected profit"}
SIZED_LABEL = "Left out by the size you chose"
CART_PAY_NOTE = ("You adjust the cart at the market: pay only your size's lines and quantities (the card lists "
                 "them).")
MEMBER_PAYS = "you pay it once its new checkout link appears"
FIRST_PAYS = "you pay it once its checkout link appears"
BROWSER_PAYS = "you pay it once it is ready, in the robot's browser (Browser tab) or at the market"
SELF_PAY = "keep only your size's lines at checkout (the card lists them)"
PREPARE_LABEL = "Prepare the cart"
BROWSER_LABEL = "Prepare the cart in the browser"
BROWSER_TIP = ("A robot puts exactly these lines in the market's cart — through the market's API if it has one, else "
               "on its website in this business's browser (Browser tab) with your Vault login — and stops before "
               "paying.")
BUILD_LABEL = "Ask the robot to build the cart"
NO_CART_YET = "The market's cart is not built yet"
BROWSER_ASKED = ("You asked: a robot prepares it as soon as no other robot uses this business's browser — "
                 f"{BROWSER_PAYS}.")
BUDGET_WORDS = {"title": "Portfolio budget", "label": "Portfolio budget ($)",
                "text": "The most one portfolio should cost. Blank: no budget.", "placeholder": "none",
                "text_required": "The most one portfolio should cost. It is also autopilot's limit, so it cannot be "
                                 "blank while autopilot pays.",
                "save": {"label": "Save", "tip": "Save the budget: portfolios over it show the sizes that fit, and the "
                                                 "robots are told."},
                "clear": {"label": "No budget", "tip": "Remove the budget: no portfolio is marked over it."},
                "invalid": "Type the budget as a plain number of dollars, e.g. 1000 — no $ sign, no commas. Nothing "
                           "was saved; “No budget” removes it.",
                "required": "Autopilot pays with your checkout code, so it needs a budget: turn autopilot off first, "
                            "or set another amount.",
                "pending": ("the autopilot limit you agreed to — not saved as the budget yet: Save makes it the "
                            "budget, and portfolios are sized by it"),
                "pending_rule": ("the autopilot limit the member agreed to (not saved as their portfolio budget yet — "
                                 "the member saves it): never pay a portfolio over it")}


def money(v: Any) -> str:
    from .ledger import money as m
    return m(v)


def cents(v: Any) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    return f"{'-' if f < 0 else ''}${abs(f):,.2f}"


def _units(v: float) -> str:
    return f"{v:g}" if v != int(v) else f"{int(v):,}"


def _n(n: float, word: str) -> str:
    return f"{_units(n)} {word}{'' if n == 1 else 's'}"


def _ago(ts: Any) -> str:
    from .ledger import _ago as ago
    return ago(ts)


def _utc_hm(ts: float) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(float(ts)))


def _num(v: Any) -> float | None:
    """A finite number (never a bool) as float, else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _loose(v: Any) -> float | None:
    if isinstance(v, str):
        try:
            v = float(v.strip())
        except ValueError:
            return None
    return _num(v)



class _Line:
    __slots__ = ("i", "key", "title", "tkey", "Q", "c", "P", "has_P", "f", "u", "O", "mn", "r", "tier", "tau")

    def __init__(self, i: int, key: str, title: str, Q: float, c: float, P: float, has_P: bool):
        self.i, self.key, self.title, self.Q, self.c, self.P, self.has_P = i, key, title, Q, c, P, has_P
        self.tkey = " ".join(title.casefold().split()) or key
        self.f = 0.0
        self.u = c
        self.O: Any = [Q]
        self.mn = Q
        self.r = 0.0
        self.tier = 0
        self.tau: float | None = None


def _thin(seq: list, cap: int) -> list:
    """A series over its cap keeps the items at round(i·(len−1)/(cap−1)), i = 0..cap−1 (first and last kept)."""
    if len(seq) <= cap:
        return list(seq)
    idx = sorted({round(i * (len(seq) - 1) / (cap - 1)) for i in range(cap)})
    return [seq[i] for i in idx]


def _largest(O: Any, ok) -> float | None:
    """The largest o of the ascending O (a list, or range(1, Q+1)) for which the monotone `ok` holds."""
    lo, hi = 0, len(O)
    while lo < hi:
        mid = (lo + hi) // 2
        if ok(O[mid]):
            lo = mid + 1
        else:
            hi = mid
    return float(O[lo - 1]) if lo else None


def _smallest(O: Any, lo: float) -> float | None:
    """The smallest o of the ascending O that is at least `lo` — None when every one is below it."""
    a, hi = 0, len(O)
    while a < hi:
        mid = (a + hi) // 2
        if O[mid] < lo - EPS:
            a = mid + 1
        else:
            hi = mid
    return float(O[a]) if a < len(O) else None


def _whole(Q: float) -> Any:
    if Q <= WHOLE_MAX:
        return range(1, int(Q) + 1)
    step = Q / (MAX_OPTIONS - 1)
    return sorted({1.0, Q, *(float(max(1, round(step * i))) for i in range(1, MAX_OPTIONS - 1))})


def sig_of(comp: dict) -> str:
    items = sorted((str(k), f"{float(q):.10g}") for k, q in comp.items())
    return hashlib.sha256(json.dumps(items, separators=(",", ":")).encode()).hexdigest()[:12]


def _rank(tid: Any, j: int, s: int, key: str) -> str:
    return hashlib.sha256(f"{tid}|{j}|{s}|{key}".encode()).hexdigest()


def fee_basis(lines: list[dict], param: Any) -> tuple[str | None, float | None, list[str]]:
    bad: list[str] = []
    every = bool(lines)
    for ln in lines:
        if "unit_fee" not in ln or ln.get("unit_fee") is None:
            every = False
            continue
        v = _num(ln.get("unit_fee"))
        if v is None or v < 0:
            every = False
            bad.append(str(ln.get("key")))
    if every:
        return "lines", None, bad
    m = _FEE_RE.match(str(param)) if isinstance(param, (str, int, float)) and not isinstance(param, bool) else None
    if m:
        return "parameter", float(m.group(1)), bad
    return None, None, bad


def prepare(t: dict, *, fit_info: dict | None = None, fee: Any = None) -> dict:
    raw =[ln for ln in t.get("lines") or [] if isinstance(ln, dict)]
    caveats: list[str] = []
    why = None
    keys_seen: set[str] = set()
    no_cost = 0
    unpriced: list[str] = []
    dups: list[str] = []
    n_dup = 0
    L: list[_Line] = []
    dup = bad_qty = no_key = None
    for i, ln in enumerate(raw):
        k = "" if ln.get("key") in (None, "") else str(ln.get("key"))
        if not k:
            no_key = no_key or i + 1
            continue
        if k in keys_seen:
            dup = dup or k
            n_dup += 1
            if k not in dups:
                dups.append(k)
            continue
        keys_seen.add(k)
        Q = _loose(ln.get("qty"))
        if Q is None or Q <= 0:
            bad_qty = bad_qty or k
            continue
        c = _loose(ln.get("unit_cost"))
        if c is None or c < 0:
            no_cost += 1
            unpriced.append(k)
            continue
        P = _loose(ln.get("expected_profit"))
        L.append(_Line(len(L), k, str(ln.get("title") or ""), Q, c, P or 0.0, P is not None))
    if len(raw) > MAX_LINES:
        why = f"This portfolio has {len(raw):,} lines: sizes are built for at most {MAX_LINES:,}."
    elif no_key:
        why = f"Line {no_key} has no key: a size could not say which lines it keeps."
    elif dup:
        why = f"Two lines share the key “{dup}”: a size could not say which one it keeps."
    elif bad_qty:
        why = f"Line “{bad_qty}” has no quantity above 0: there is nothing to size."
    elif no_cost:
        why = (f"{no_cost} of its lines {'have' if no_cost != 1 else 'has'} no unit cost: no size can be priced "
               "without it.")
    elif not L:
        why = "This portfolio has no lines."
    src, pfee, badfee = fee_basis(raw, fee)
    by_key = {ln.key: ln for ln in L}
    for k in badfee:
        caveats.append(f"Line “{k}”: its unit_fee is not a number of 0 or more — ignored.")
    for ln in raw:
        k = str(ln.get("key")) if ln.get("key") not in (None, "") else ""
        x = by_key.get(k)
        if x is None:
            continue
        if src == "lines":
            x.f = float(ln["unit_fee"])
        elif src == "parameter":
            x.f = float(pfee or 0)
        x.u = x.c + x.f
        opts = ln.get("qty_options")
        whole = float(x.Q).is_integer()
        if opts is not None:
            if isinstance(opts, list):
                good = sorted({float(o) for o in opts if _num(o) is not None and 0 < float(o) <= x.Q + EPS})
                dropped = len(opts) - sum(1 for o in opts if _num(o) is not None and 0 < float(o) <= x.Q + EPS)
                good = sorted({*(o for o in good if o < x.Q - EPS), x.Q})
                x.O = _thin(good, MAX_OPTIONS)
                if dropped:
                    caveats.append(f"Line “{k}”: some of its orderable quantities were not numbers or above its "
                                   "quantity — ignored.")
            else:
                caveats.append(f"Line “{k}”: its orderable quantities are not a list — ignored.")
                x.O = _whole(x.Q) if whole else [x.Q]
        else:
            x.O = _whole(x.Q) if whole else [x.Q]
        x.mn = float(x.O[0])
    missing_p = [x.key for x in L if not x.has_P]
    if missing_p:
        caveats.append(f"{len(missing_p)} line{'s have' if len(missing_p) != 1 else ' has'} no expected profit "
                       f"(“{missing_p[0]}”{' …' if len(missing_p) > 1 else ''}): counted as 0.")
    for x in L:
        cost = x.Q * x.u
        x.r = x.P / cost if cost > 0 else (math.inf if x.P > 0 else -math.inf)
    n = len(L)
    kind, note = "roc", ""
    lanes = (fit_info or {}).get("lanes") or {}
    have = [x for x in L if x.key in lanes]
    if L and len(have) == n:
        for x in L:
            pos = [c for c, p in lanes[x.key].items() if p > 0]
            x.tau = float(max(pos)) if pos else -math.inf
        steps = sorted({x.tau for x in L}, reverse=True)
        if len(steps) > 1:
            kind = "lanes"
            for x in L:
                x.tier = steps.index(x.tau)
        else:
            note = ONE_TIER
    elif have:
        note = (f"P34's confidence steps cover {len(have)} of these {n} lines — ranked by predicted return (profit "
                "per dollar) instead.")
    if kind == "roc":
        K = 1 if n <= 1 else 2 if n <= 3 else 3 if n <= 8 else 4
        for rank, x in enumerate(sorted(L, key=lambda x: (-x.r, x.key))):
            x.tier = (rank * K) // n
    order = sorted(L, key=lambda x: (x.tier, -x.r, -x.P, x.key))
    tiers: list[list[_Line]] = []
    for x in order:
        if not tiers or tiers[-1][0].tier != x.tier:
            tiers.append([])
        tiers[-1].append(x)
    for j, T in enumerate(tiers):
        for x in T:
            x.tier = j
    if not why and n == 1 and len(L[0].O) == 1:
        why = ONE_UNIT
    return {"tid": t.get("id"), "lines": L, "by_key": by_key, "order": order, "tiers": tiers, "kind": kind,
            "note": note, "why": why, "offered": why is None, "fee_source": src, "fee_param": pfee,
            "caveats": caveats, "raw_n": len(raw), "unpriced": unpriced, "dups": dups, "n_dup": n_dup}


def _ladder(cheapest: float, full_total: float) -> list[float]:
    vals: list[float] = []
    k = 0
    while k < 40:
        for m in (1, 2, 5):
            v = m * 10 ** k
            if v >= full_total - EPS:
                return [float(x) for x in vals[-LADDER_N:]]
            if v >= cheapest - EPS:
                vals.append(v)
        k += 1
    return [float(x) for x in vals[-LADDER_N:]]


def _part(j: int, K: int) -> str:
    return {(1, 2): "half", (1, 3): "third", (2, 3): "two thirds", (1, 4): "quarter", (2, 4): "half",
            (3, 4): "three quarters"}.get((j, K), f"{j} of {K} tiers")


def _step(c: float | None) -> str:
    if c is None or c == -math.inf:
        return "in none of P34's steps"
    v = c / 100
    return f"{'+' if v > 0 else '−' if v < 0 else '±'}{abs(v):.2f}"


def _risk_label(rule: str, n: Any, depth: bool, budget: float | None, scaled: bool = False) -> str:
    words = (RISK_SCALED if scaled else RISK_RULE.get(rule, RISK_RULE["p34"])).format(
        n=_units(float(n)) if _num(n) is not None else "")
    return (f"{RISK_HEAD}: {words}" + (RISK_DEPTH if depth else "")
            + (f", within your {money(budget)} budget" if budget is not None else ""))


def _risk_comp(order: list, budget: float | None, risk: dict) -> tuple[dict, dict]:
    rule = risk.get("rule") if risk.get("rule") in ("min_lot", "times") else "p34"
    n = _num(risk.get("n"))
    if rule == "times" and (n is None or n <= 1):
        rule = "min_lot"
    lots = risk.get("lots") if isinstance(risk.get("lots"), dict) else {}
    depth = risk.get("depth") if isinstance(risk.get("depth"), dict) else {}
    dk = _num(risk.get("depth_k"))
    comp: dict = {}
    tot = 0.0
    below = capped = cut = shaped = scaled = 0
    one = bool(risk.get("one_lot"))
    for x in order:
        if one:
            k = int(n + EPS) if rule == "times" and risk.get("scale") is True else 1
            d = _num(depth.get(x.key))
            if d is not None and d >= 0 and dk is not None and dk > 0:
                fit = int((dk * d + EPS) // x.Q)
                if fit < 1:
                    below += 1
                    k = 1
                elif fit < k:
                    capped += 1
                    k = fit
            if budget is not None:
                fit = int((budget - tot + EPS) // (x.Q * x.u)) if x.Q * x.u > 0 else k
                if fit < 1:
                    cut += 1
                    continue
                if fit < k:
                    cut += 1
                    k = fit
            if k > 1:
                scaled += 1
                shaped += 1
            comp[x.key] = k * x.Q
            tot += k * x.Q * x.u
            continue
        want = _num(lots.get(x.key))
        lot = x.mn
        if want is not None and want > x.mn + EPS:
            v = _smallest(x.O, want)
            lot = x.Q if v is None else v
        if rule == "min_lot":
            q = lot
        elif rule == "times":
            v = _largest(x.O, lambda o: o <= n * lot + EPS)
            q = lot if v is None or v < lot else v
        else:
            q = x.Q
        d = _num(depth.get(x.key))
        if d is not None and d >= 0 and dk is not None and dk > 0:
            cap = _largest(x.O, lambda o: o <= dk * d + EPS)
            if cap is None or cap < lot - EPS:
                below += 1
                q = lot
            elif cap < q - EPS:
                capped += 1
                q = cap
        if q < x.Q - EPS:
            shaped += 1
        if budget is not None:
            v = _largest(x.O, lambda o: o <= q + EPS and tot + o * x.u <= budget + EPS)
            if v is None or v < lot - EPS:
                cut += 1
                continue
            if v < q - EPS:
                cut += 1
            q = v
        comp[x.key] = q
        tot += q * x.u
    return comp, {"rule": rule, "n": n if rule == "times" else None, "below": below, "capped": capped, "cut": cut,
                  "shaped": shaped, "scaled": scaled}


def _build(pr: dict, budget: float | None, risk: dict | None = None, keep: dict | None = None) -> dict:
    L, order, T = pr["lines"], pr["order"], pr["tiers"]
    tid, kind = pr["tid"], pr["kind"]
    known = pr["fee_source"] is not None
    K, N = len(T), len(L)
    by = pr["by_key"]
    F = FIRST[kind]

    def fig(comp: dict) -> dict:
        cost = fees = prof = units = 0.0
        exact = True
        titles: set[str] = set()
        for x in L:
            q = comp.get(x.key)
            if q is None:
                continue
            cost += q * x.c
            fees += q * x.f
            if q == x.Q:
                prof += x.P
            else:
                prof += x.P * q / x.Q
                exact = False
            units += q
            titles.add(x.tkey)
        total = cost + fees if known else cost
        return {"cost": cost, "fees": fees if known else None, "total": total, "expected_profit": prof,
                "exact": exact, "n_lines": len(comp), "n_units": units, "n_titles": len(titles),
                "roc": (prof / total) if total > 0 else None}

    full_comp = {x.key: x.Q for x in L}
    fsig = sig_of(full_comp) if L else ""
    pts: list[dict] = []
    by_sig: dict[tuple, dict] = {}
    carrier: dict[str, dict | None] = {}

    def add(pid: str, strategy: str, series: str, comp: dict, params: dict, label: str) -> None:
        comp = {k: q for k, q in comp.items() if q > 0}
        if not comp:
            carrier[pid] = None
            return
        s = sig_of(comp)
        if s == fsig and pid != "full":
            carrier[pid] = None
            return
        hit = by_sig.get((strategy, s))
        if hit is not None:
            hit["also"].append(pid)
            if series not in hit["in"]:
                hit["in"].append(series)
            carrier[pid] = hit
            return
        p = {"id": pid, "strategy": strategy, "series": series, "in": [series], "also": [], "on_curve": False,
             "params": {"algo": ALGO, "basis": kind, **params}, "sig": s, "comp": comp, "label": label,
             **fig(comp)}
        pts.append(p)
        by_sig[(strategy, s)] = p
        carrier[pid] = p

    def at_q(lines) -> dict:
        return {x.key: x.Q for x in lines}

    def C(j: int) -> dict:
        return {x.key: x.Q for Tj in T[:j] for x in Tj}

    def down(x: _Line, lam: float) -> float:
        v = _largest(x.O, lambda o: o <= lam * x.Q + EPS)
        return v if v is not None else x.mn

    def fill_conf(cap: float) -> dict:
        c: dict = {}
        tot = 0.0
        for x in order:
            q = _largest(x.O, lambda o: tot + o * x.u <= cap + EPS)
            if q is not None:
                c[x.key] = q
                tot += q * x.u
        return c

    def fill_whole(cap: float) -> dict:
        c: dict = {}
        tot = 0.0
        for x in order:
            if tot + x.Q * x.u <= cap + EPS:
                c[x.key] = x.Q
                tot += x.Q * x.u
        return c

    def fill_var(cap: float) -> dict:
        """Variety first, filled to `cap`: one (smallest) unit of as MANY items as fit — among the sets of that many, the most confident one — then quantities raised in the confidence order."""
        c: dict = {}
        tot = 0.0
        rest = sorted(x.mn * x.u for x in order)
        k, run = 0, 0.0
        for v in rest:
            if run + v > cap + EPS:
                break
            run += v
            k += 1
        for x in order:
            if len(c) >= k:
                break
            m = x.mn * x.u
            rest.pop(bisect.bisect_left(rest, m))
            if tot + m + sum(rest[:k - len(c) - 1]) <= cap + EPS:
                c[x.key] = x.mn
                tot += m
        for x in order:
            if x.key in c:
                cur = c[x.key]
                q = _largest(x.O, lambda o: tot - cur * x.u + o * x.u <= cap + EPS)
                if q is not None and q >= cur:
                    tot += (q - cur) * x.u
                    c[x.key] = q
        return c

    def tiers_words(j: int) -> str:
        if kind == "lanes":
            return f"every item P34 still picks at {_step(T[j - 1][0].tau)} or stricter"
        which = f"tier 1 of {K}" if j == 1 else f"tiers 1–{j} of {K}"
        return f"{which} (the best {_part(j, K)} by predicted return)"

    def prefix(j: int) -> str:
        if j <= 1:
            return ""
        if kind == "lanes":
            c = _step(T[j - 2][0].tau)
            return (f"the {c} items" if j == 2 else f"the items at {c} or stricter") + " + "
        return ("tier 1" if j == 2 else f"tiers 1–{j - 1}") + " + "

    def tier_name(j: int) -> str:
        if kind != "lanes":
            return f"tier {j}"
        tau = T[j - 1][0].tau
        return "the items in none of P34's steps" if tau == -math.inf else f"the {_step(tau)} items"

    best = "most confident" if kind == "lanes" else "best"
    add("full", "both", "full", full_comp, {}, FULL_LABEL)
    for pid, j in _thin([(f"t{j}", j) for j in range(1, K + 1)], CAPS["tiers"]):
        add(pid, "confidence", "tiers", C(j), {"tier": j}, f"{F}: {tiers_words(j)}")
    T1 = T[0] if T else []
    for pid, m in _thin([(f"o{m}", m) for m in range(1, len(T1))], CAPS["first"]):
        add(pid, "confidence", "first", at_q(T1[:m]), {"n": m},
            f"{F}: the {best} item" if m == 1 else f"{F}: the {m} {best} items")
    rnd = []
    for j in range(1, K + 1):
        Tj = T[j - 1]
        seen: set[int] = set()
        for f in (1, 2, 3):
            m = math.floor(len(Tj) * f / 4 + 0.5)
            if m in (0, len(Tj)) or m in seen:
                continue
            seen.add(m)
            for s in (1, 2, 3):
                ks = sorted((x.key for x in Tj), key=lambda k: _rank(tid, j, s, k))[:m]
                comp = C(j - 1)
                comp.update({k: by[k].Q for k in ks})
                if kind == "lanes":
                    words = (f"{prefix(j)}{m} of the {len(Tj)} " + ("items " if j == 1 else "")
                             + (f"at {_step(Tj[0].tau)}" if Tj[0].tau != -math.inf else "in none of P34's steps"))
                else:
                    words = f"{prefix(j)}{m} of tier {j}'s {len(Tj)} items"
                rnd.append((f"t{j}r{f}s{s}", j, f, s, comp, f"{F}: {words}, random pick #{s}"))
    rnd = _thin(rnd, CAPS["random"])
    reps: set[str] = set()
    groups: dict[tuple, list] = collections.OrderedDict()
    for pid, j, f, s, comp, _l in rnd:
        groups.setdefault((j, f), []).append((fig({k: q for k, q in comp.items() if q > 0})["expected_profit"], s, pid))
    for g in groups.values():
        g.sort()
        reps.add(g[(len(g) - 1) // 2][2])
    for pid, j, f, s, comp, label in rnd:
        add(pid, "confidence", "random", comp, {"tier": j, "fraction": f / 4, "seed": s}, label)
    qs = []
    pct_words = {75: "three quarters of", 50: "half", 25: "a quarter of"}
    for j in range(1, K + 1):
        for p in (75, 50, 25):
            comp = C(j - 1)
            comp.update({x.key: down(x, p / 100) for x in T[j - 1]})
            its = "their" if kind == "lanes" else "its"
            qs.append((f"t{j}q{p}", j, p, comp, f"{F}: {prefix(j)}{tier_name(j)} at {pct_words[p]} {its} quantities"))
    if T1:
        one = "one unit of each" if all(x.mn == 1 for x in T1) else "the smallest quantity of each"
        what = f"{_step(T1[0].tau)} item" if kind == "lanes" else "tier-1 item"
        qs.append(("t1q0", 1, 0, {x.key: x.mn for x in T1}, f"{F}: {one} {what}"))
    for pid, j, p, comp, label in _thin(qs, CAPS["qty"]):
        add(pid, "confidence", "qty", comp, {"tier": j, "pct": p}, label)
    if budget is not None:
        add("bx", "confidence", "budget", fill_whole(budget), {"budget": budget},
            f"{F}, whole items within your {money(budget)} budget")
        add("bc", "confidence", "budget", fill_conf(budget), {"budget": budget},
            f"{F}, filled to your {money(budget)} budget")
    cheapest = min((x.mn * x.u for x in L), default=0.0)
    full_total = fig(full_comp)["total"] if L else 0.0
    lad = _ladder(cheapest, full_total) if L else []
    for v in lad:
        add(f"c{int(v)}", "confidence", "ladder", fill_conf(v), {"cap": v}, f"{F}, filled to {money(v)}")
    vb = "most confident" if kind == "lanes" else "best"
    items = []
    for m in range(1, N + 1):
        if m == N:
            label = "Variety first: one unit of every item"
        elif m == 1:
            label = f"Variety first: one unit of the {vb} item"
        else:
            label = f"Variety first: one unit each of the {m} {vb} items"
        items.append((f"v{m}", m, {x.key: x.mn for x in order[:m]}, label))
    for pid, m, comp, label in _thin(items, CAPS["items"]):
        add(pid, "variety", "items", comp, {"n": m}, label)
    vol = []
    for k in range(1, N + 1):
        comp = {x.key: x.mn for x in order}
        comp.update({x.key: x.Q for x in order[:k]})
        vol.append((f"v{N}u{k}", k, comp, "Variety first: one unit of every item, "
                    + (f"the {vb} at full quantity" if k == 1 else f"the {k} {vb} at full quantity")))
    for pid, k, comp, label in _thin(vol, CAPS["volume"]):
        add(pid, "variety", "volume", comp, {"n": N, "k": k}, label)
    if budget is not None:
        add("bv", "variety", "budget", fill_var(budget), {"budget": budget},
            f"Variety first, filled to your {money(budget)} budget")
    for v in lad:
        add(f"w{int(v)}", "variety", "ladder", fill_var(v), {"cap": v}, f"Variety first, filled to {money(v)}")
    rk = None
    if risk is not None and L:
        comp, how = _risk_comp(order, budget, risk)
        if not how["shaped"]:
            rk = {"state": "full", "below": how["below"], "capped": 0, "cut": 0}
        else:
            params = {"rule": how["rule"], "n": how["n"], "depth_k": _num(risk.get("depth_k"))}
            if how["below"]:
                params["depth_below_lot"] = how["below"]
            if budget is not None:
                params["budget"] = budget
            if how["scaled"]:
                params["scaled"] = how["scaled"]
            add("rk", "confidence", "risk", comp, params,
                _risk_label(how["rule"], how["n"], bool(how["below"] or how["capped"]),
                            budget if how["cut"] else None, bool(how["scaled"])))
            rk = {"state": "point" if carrier.get("rk") is not None else "full" if comp else "empty",
                  "below": how["below"], "capped": how["capped"], "cut": how["cut"]}
    if keep:
        from . import cart_avail
        add(cart_avail.POINT, "both", cart_avail.SERIES, {k: q for k, q in keep.items() if k in by}, {},
            cart_avail.WORDS["point"])
    for p in pts:
        p["on_curve"] = p["id"] == "full" or bool(_CURVE & set(p["in"]))
    for pid in reps:
        c = carrier.get(pid)
        if c is not None:
            c["on_curve"] = True
    for i, p in enumerate(pts):
        p["order"] = i
    full = next((p for p in pts if p["id"] == "full"), None)
    out = {"points": pts, "full": full, "fsig": fsig, "ladder": lad, "cheapest": cheapest,
           "titles_repeat": bool(full and full["n_titles"] < full["n_lines"])}
    if rk is not None:
        out["risk"] = rk
    return out


def points(t: dict, *, budget: float | None = None, fit_info: dict | None = None, fee: Any = None,
           algo: int = ALGO, risk: dict | None = None) -> dict:
    if algo != ALGO:
        raise ValueError(f"algo {algo}: only {ALGO} is built")
    pr = prepare(t, fit_info=fit_info, fee=fee)
    return {**_points_of(pr, budget, risk), "prep": pr}


def _points_of(pr: dict, budget: float | None, risk: dict | None = None, keep: dict | None = None) -> dict:
    """points()' answer for a prepared portfolio: built when its lines can be priced (one line at one unit still has its full point), never offered when nothing smaller than the full portfolio exists."""
    out = {"offered": pr["offered"], "why": pr["why"], "kind": pr["kind"], "points": [], "full": None, "fsig": "",
           "ladder": [], "cheapest": 0.0, "titles_repeat": False}
    if pr["lines"] and pr["why"] in (None, ONE_UNIT):
        out.update(_build(pr, budget, risk, keep))
    if out["offered"] and len(out["points"]) <= 1:
        out.update(offered=False, why=ONE_UNIT)
    return out



_fit_cache: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()
_pts_cache: "collections.OrderedDict[tuple, dict]" = collections.OrderedDict()
_cache_lock = threading.Lock()
_PER_BAG_KEYS = {"bag_id", "n_keys", "n_selected", "predicted_profit_sum"}


def _lanes(raw: Any) -> dict | None:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    if not isinstance(v, dict) or not v:
        return None
    out: dict[int, float] = {}
    for k, p in v.items():
        try:
            c = int(str(k).strip())
        except ValueError:
            return None
        f = _num(p)
        if f is None or not -100 <= c <= 100:
            return None
        out[c] = f
    return out


def fit_info(fit_id: str | None, bid: str) -> dict:
    if not fit_id:
        return {}
    try:
        with _cache_lock:
            hit = _fit_cache.get((fit_id, bid))
            if hit is not None:
                _fit_cache.move_to_end((fit_id, bid))
                return hit
        head = db.q1("SELECT engine, status, json_valid(result) ok, CASE WHEN json_valid(params) THEN "
                     "json_extract(params, '$.mock') END mock FROM fits WHERE id=? AND business_id=?", (fit_id, bid))
        if not head or head["status"] != "done" or not head["ok"]:
            return {}
        h = db.q1("SELECT json_type(result, '$.menu') mt, json_type(result, '$.result_path') rp, "
                  "json_type(result, '$.confidence_sweep') st, json_extract(result, '$.confidence_sweep') sw, "
                  "json_type(result, '$.summary') sm FROM fits WHERE id=? AND business_id=?", (fit_id, bid)) or {}
        per_bag = None
        if h.get("sm") == "object":
            pb = db.q1("SELECT json_extract(result, '$.summary.per_bag') pb FROM fits WHERE id=?", (fit_id,)) or {}
            try:
                per_bag = json.loads(pb["pb"]) if isinstance(pb.get("pb"), str) else None
            except ValueError:
                per_bag = None
        lanes: dict[str, dict] = {}
        if h.get("mt") == "array":
            for r in db.q("SELECT CASE WHEN j.type='object' THEN json_extract(j.value, '$.key') END k, "
                          "CASE WHEN j.type='object' THEN json_extract(j.value, '$.lanes') END l "
                          "FROM fits f, json_each(f.result, '$.menu') j WHERE f.id=? AND f.business_id=? AND "
                          "j.type='object'", (fit_id, bid)):
                if r["k"] in (None, "") or r["l"] is None:
                    continue
                v = _lanes(r["l"])
                if v is not None:
                    lanes[str(r["k"])] = v
        sweep = []
        if h.get("st") == "array":
            try:
                for e in json.loads(h["sw"]):
                    if isinstance(e, dict) and _num(e.get("correction")) is not None:
                        sweep.append({"correction": float(e["correction"]), "threshold": _num(e.get("threshold")),
                                      "applied": bool(e.get("applied")), "n_keys": _num(e.get("n_keys_positive")),
                                      "predicted": _num(e.get("total_predicted_profit"))})
            except ValueError:
                sweep = []
        mock = bool(head["mock"]) or head["engine"] != "p34"
        gated = (head["engine"] == "p34" and not mock and h.get("rp") is None and h.get("st") is None
                 and isinstance(per_bag, list) and len(per_bag) == 1 and isinstance(per_bag[0], dict)
                 and set(per_bag[0]) == _PER_BAG_KEYS and _num(per_bag[0].get("bag_id")) == 0.0)
        info = {"engine": head["engine"], "mock": mock, "lanes": lanes, "gated": gated, "sweep": sweep}
        with _cache_lock:
            _fit_cache[(fit_id, bid)] = info
            while len(_fit_cache) > CACHE_N:
                _fit_cache.popitem(last=False)
        return info
    except Exception:
        return {}


def sweep_note(info: dict) -> dict | None:
    rows = info.get("sweep") or [] if not info.get("gated") else []
    if not rows:
        return None
    applied = next((r for r in rows if r["applied"]), None)
    base = applied["n_keys"] if applied else None
    diff = [r for r in rows if not r["applied"] and r["n_keys"] is not None and r["n_keys"] != base]
    out = [{"correction": r["correction"], "n_keys": r["n_keys"], "predicted": r["predicted"], "applied": r["applied"]}
           for r in rows]
    if not diff:
        return {"note": None, "rows": out}

    def one(i: int, r: dict) -> str:
        c = f"{'+' if r['correction'] > 0 else '−' if r['correction'] < 0 else '±'}{abs(r['correction']):.2f}"
        p = "" if r["predicted"] is None else (f" ({money(round(r['predicted'], 2))} predicted)" if i == 0 else
                                               f" ({money(round(r['predicted'], 2))})")
        return f"{_units(r['n_keys'])} at {c}{p}"
    shown = ", ".join(one(i, r) for i, r in enumerate(diff[:6]))
    return {"note": f"P34's own confidence sweep counts items per step — {shown} — but not which ones, so it cannot "
                    "be ordered; a fit at another confidence is a separate, paid P34 fit (Menus tab).", "rows": out}



def budget_of(b: dict | None) -> float | None:
    v = _num((b or {}).get("portfolio_budget"))
    return v if v is not None and v > 0 else None


def active(t: dict) -> dict | None:
    """The size chosen for this portfolio (`meta.size`), or None (the full portfolio)."""
    s = (t.get("meta") or {}).get("size")
    return s if isinstance(s, dict) and isinstance(s.get("sig"), str) else None


def full_sig(t: dict) -> str:
    comp: dict = {}
    for ln in t.get("lines") or []:
        if not isinstance(ln, dict) or ln.get("key") in (None, ""):
            continue
        q = _loose(ln.get("qty"))
        if q is not None and q > 0 and str(ln["key"]) not in comp:
            comp[str(ln["key"])] = q
    return sig_of(comp)


def selection_sig(t: dict) -> str:
    s = active(t)
    return s["sig"] if s else full_sig(t)


def selection_keys(t: dict) -> list[str]:
    s = active(t)
    if s:
        return [str(ln.get("key")) for ln in s.get("lines") or [] if isinstance(ln, dict)]
    return [str(ln.get("key")) for ln in t.get("lines") or []
            if isinstance(ln, dict) and ln.get("key") not in (None, "")]


def _risk_key(risk: dict | None, pr: dict | None = None) -> list | None:
    if risk is None:
        return None
    keys = {x.key for x in pr["lines"]} if pr is not None else None

    def part(name: str) -> list:
        d = risk.get(name) if isinstance(risk.get(name), dict) else {}
        return sorted([str(k), _num(v)] for k, v in d.items() if keys is None or str(k) in keys)
    return ["risk", risk.get("rule"), _num(risk.get("n")), bool(risk.get("one_lot")), _num(risk.get("depth_k")),
            part("lots"), part("depth"), *(["scale"] if risk.get("scale") is True else [])]


def _keep_sig(t: dict) -> str | None:
    from . import cart_avail
    keep = cart_avail.keep_of(t)
    return sig_of(keep) if keep else None


def version_of(t: dict, pr: dict, budget: float | None, sel: str, risk: dict | None = None) -> str:
    lines_hash = hashlib.sha256(json.dumps(t.get("lines") or [], sort_keys=True, default=str).encode()).hexdigest()
    tiers = sorted([x.key, x.tier] for x in pr["lines"])
    fees = [x.f for x in pr["lines"]] if pr["fee_source"] == "lines" else pr["fee_param"]
    payload = [ALGO, lines_hash, t.get("fit_id") or "", pr["kind"], tiers, pr["fee_source"], fees, budget, sel]
    if risk is not None:
        payload.append(_risk_key(risk, pr))
    keep = _keep_sig(t)
    if keep:
        payload.append(["av", keep])
    return hashlib.sha256(json.dumps(payload, separators=(",", ":"), default=str).encode()).hexdigest()[:16]


def context(t: dict, b: dict | None = None, *, gate: bool = False) -> dict:
    from . import portfolio
    t = portfolio._parse(t)
    b = b or db.business(t["business_id"]) or {"id": t["business_id"], "params": {}, "autopilot": 0}
    budget = budget_of(b)
    risk = risk_inputs(b, t, gate=gate)
    unread = bool(risk and risk.get("unread"))
    if unread:
        risk = None
    info = fit_info(t.get("fit_id"), t["business_id"])
    pr = prepare(t, fit_info=info, fee=(b.get("params") or {}).get("unit_fee"))
    L = pr["lines"]
    known = pr["fee_source"] is not None
    cost = sum(x.Q * x.c for x in L)
    fees = sum(x.Q * x.f for x in L)
    full = {"cost": cost, "fees": fees if known else None, "total": cost + fees if known else cost,
            "expected_profit": sum(x.P for x in L), "n_lines": len(L), "n_units": sum(x.Q for x in L),
            "n_titles": len({x.tkey for x in L}), "unknown": bool(pr["unpriced"] or pr["dups"]),
            "n_keyed": len({str(ln.get("key")) for ln in t.get("lines") or []
                            if isinstance(ln, dict) and ln.get("key") not in (None, "")})}
    sel = selection_sig(t)
    return {"t": t, "b": b, "budget": budget, "info": info, "pr": pr,
            "version": version_of(t, pr, budget, sel, risk), "sel": sel, "fsig": full_sig(t), "full": full,
            "known": known, "cheapest": min((x.mn * x.u for x in L), default=0.0), "risk": risk,
            "risk_unread": unread}


def risk_inputs(b: dict, t: dict, *, gate: bool = False) -> dict | None:
    try:
        from . import portfolio
        if _is_test(t) or t.get("status") not in (portfolio.COMMIT_FROM if gate else portfolio.READY):
            return None
    except Exception:
        return None
    try:
        from . import risk_size
        return risk_size.size_inputs(b, t, menu=False)
    except Exception:
        return {"unread": True}


def _locked() -> bool:
    """The calling thread holds db._write_lock (a robot's commit checks who pays under it): nothing may read a table there (the contract's R4)."""
    try:
        return bool(db._write_lock._is_owned())
    except Exception:
        return True


def _risk_full(cx: dict) -> dict | None:
    """The context's risk inputs with the menu's lots for the keys whose line states none (risk_size.menu_lots: kept per portfolio; never read cold under db._write_lock) — resolved once per context."""
    risk = cx.get("risk")
    if risk is None:
        return None
    if "_risk_full" not in cx:
        full = risk
        try:
            from . import risk_size
            have = risk.get("lots") if isinstance(risk.get("lots"), dict) else {}
            rest = [x.key for x in cx["pr"]["lines"] if x.key not in have]
            more = risk_size.menu_lots(cx["b"], cx["t"], rest, cold=not _locked()) if rest else {}
            if more:
                full = {**risk, "lots": {**more, **have}}
        except Exception:
            full = risk
        cx["_risk_full"] = full
    return cx["_risk_full"]


def risk_state(cx: dict) -> str:
    if cx.get("risk_unread"):
        return "unread"
    if cx.get("risk") is None:
        return ""
    return (built(cx).get("risk") or {}).get("state") or "unsized"


def _risk_manual(cx: dict) -> bool:
    """The member's own order size rule is in force (not the default rule with a depth alone)."""
    r = cx.get("risk")
    return bool(r) and (r.get("rule") in ("min_lot", "times") or bool(r.get("one_lot")))


def built(cx: dict) -> dict:
    risk = _risk_full(cx)
    rk = _risk_key(risk, cx["pr"])
    from . import cart_avail
    key = (cx["t"]["id"], cx["version"], json.dumps(rk, default=str) if rk is not None else None, _keep_sig(cx["t"]))
    with _cache_lock:
        hit = _pts_cache.get(key)
        if hit is not None:
            _pts_cache.move_to_end(key)
            return hit
    out = _points_of(cx["pr"], cx["budget"], risk, cart_avail.keep_of(cx["t"]))
    with _cache_lock:
        _pts_cache[key] = out
        while len(_pts_cache) > CACHE_N:
            _pts_cache.popitem(last=False)
    return out


def uncounted_words(pr: dict) -> str:
    bits = []
    n = len(pr.get("unpriced") or [])
    if n:
        bits.append(f"{n} of its lines {'has' if n == 1 else 'have'} no unit cost")
    dups = pr.get("dups") or []
    if dups:
        k = int(pr.get("n_dup") or len(dups))
        bits.append(f"two of its lines share the key “{dups[0]}”" if k == 1 else
                    f"{k} of its lines repeat a key (“{dups[0]}”{' …' if len(dups) > 1 else ''})")
    return " and ".join(bits)


def _uncounted_short(pr: dict) -> str:
    bits = []
    if pr.get("unpriced"):
        bits.append(f"{_n(len(pr['unpriced']), 'line')} with no unit cost")
    if pr.get("dups"):
        bits.append(f"{_n(int(pr.get('n_dup') or len(pr['dups'])), 'line')} with a repeated key")
    return " and ".join(bits)


def _repropose(pr: dict) -> str:
    return " and ".join(([("`unit_cost` on every line")] if pr.get("unpriced") else [])
                        + (["one line per key"] if pr.get("dups") else []))


def resolve(bt: dict, pid: Any) -> dict | None:
    """A point by its id or one of its `also` ids (`?size=`, GET point, POST size, meta.size.point)."""
    if not isinstance(pid, str):
        return None
    for p in bt["points"]:
        if p["id"] == pid:
            return p
    for p in bt["points"]:
        if pid in p["also"]:
            return p
    return None


def _held_keys(b: dict, t: dict) -> set[str]:
    """Keys held elsewhere now (the portfolio view's rule): they only change the recommendation and the words."""
    from . import ledger
    if not b.get("market_id"):
        return set()
    try:
        from . import portfolio
        return set(portfolio._held_elsewhere(t, ledger.held(b), b))
    except Exception:
        return set()


HELD_KEYS_MAX = 1000


def held_in(t: dict, b: dict) -> dict:
    from . import ledger
    out = {"keys": [], "n": 0, "where": "", "by_other": False}
    if not b.get("market_id"):
        return out
    try:
        held = ledger.held(b)
    except Exception:
        return out
    try:
        from . import portfolio
        held = portfolio._held_elsewhere(t, held, b)
    except Exception:
        pass
    keys, who = [], collections.Counter()
    for k in dict.fromkeys(selection_keys(t)):
        h = held.get(k)
        if not h or h.get("trade_id") == t["id"]:
            continue
        keys.append(k)
        other = h.get("business_id") not in (None, b["id"])
        name = f" of “{h.get('business_name')}”" if other and h.get("business_name") else ""
        who[(f"placed portfolio #{h['trade_id']}{name}" if h.get("why") == "order" and h.get("trade_id") else
             f"open positions{name}")] += 1
        out["by_other"] = out["by_other"] or other
    if not keys:
        return out
    top = [f"{w} ({c})" if len(who) > 1 else w for w, c in who.most_common(2)]
    where = ", ".join(top) + (f" and {len(who) - 2} more" if len(who) > 2 else "")
    return {**out, "keys": keys, "n": len(keys), "where": where}


HELD_MARK = "Held items (Portfolios tab):"


def held_words(t: dict, held: dict) -> str:
    """The pay checklist item's paragraph (and the card's words) for a cart that leaves held items out."""
    n = int(held.get("n") or 0)
    return (f"{HELD_MARK} {_n(n, 'item')} of portfolio #{t['id']}'s {'size' if active(t) else 'lines'} "
            f"{'is' if n == 1 else 'are'} already held on this market account ({held.get('where') or 'held'}) — the "
            "cart leaves them out: pay only what the cart holds, never them a second time.")



def _also_words(p: dict) -> str:
    out: list[str] = []
    for a in p["also"]:
        if a == "bx":
            w = "whole items within your budget"
        elif a in ("bc", "bv"):
            w = "filled to your budget"
        elif re.match(r"^[cw]\d+$", a):
            w = f"filled to {money(int(a[1:]))}"
        elif re.match(r"^t\d+r\d+s\d+$", a):
            w = "a random pick"
        elif re.match(r"^t\d+q\d+$", a):
            w = "a quantity step"
        elif re.match(r"^t\d+$", a):
            w = "a whole tier"
        elif re.match(r"^o\d+$", a):
            w = "the first items"
        elif a == "rk":
            w = RISK_ALSO
        else:
            w = "another size"
        if w not in out:
            out.append(w)
    return ", ".join(out)


def point_line(p: dict, *, titles: bool = False, held: int = 0) -> str:
    bits = [_n(p["n_lines"], "item"), _n(p["n_units"], "unit"), money(round(p["total"], 2)),
            (money(round(p["expected_profit"], 2)) if p["exact"] else
             f"about {money(round(p['expected_profit'], 2))} (estimate)")]
    if titles:
        bits.append(_n(p["n_titles"], "title"))
    if held:
        bits.append(f"{held} held")
    also = _also_words(p)
    if also:
        bits.append(f"also: {also}")
    return " · ".join(bits)


def _fees_sub(cx: dict) -> str:
    src = cx["pr"]["fee_source"]
    if src == "lines":
        return "fees included (each line's unit_fee per ordered unit)"
    if src == "parameter":
        return f"fees included ({cents(cx['pr']['fee_param'])} per ordered unit, from your unit_fee parameter)"
    return "fees not included"


def _profit_words(v: float, exact: bool) -> str:
    return money(round(v, 2)) if exact else f"about {money(round(v, 2))} (an estimate)"


def point_confirm(cx: dict, p: dict) -> str:
    """The confirm text for exactly this point."""
    t, full = cx["t"], cx["full"]
    tid = t["id"]
    if p["sig"] == cx["fsig"]:
        s = (f"Go back to the full portfolio #{tid}: {_n(full['n_lines'], 'item')}, {money(round(full['total'], 2))}? "
             "The size you chose is dropped; “I placed this order” then records every line.")
    else:
        fees = "" if cx["known"] else " (fees not included)"
        s = (f"Use this size for portfolio #{tid}? {_units(p['n_lines'])} of its {_n(full['n_lines'], 'item')}, "
             f"{_n(p['n_units'], 'unit')}: total cost {money(round(p['total'], 2))} instead of "
             f"{money(round(full['total'], 2))}{fees}; expected profit "
             f"{_profit_words(p['expected_profit'], p['exact'])}. The lines stay as proposed; “I placed this order” "
             "then records this size.")
    if t.get("cart_url") or t.get("checkout_url"):
        holds = _holds_words(cx, _holds(t)[0])
        if p["sig"] != _holds(t)[0]:
            s += f" The market's cart still holds {holds}: a robot rebuilds it at this size — {MEMBER_PAYS}."
        vu = _valid_until(t)
        if vu and vu - time.time() < 900:
            s += f" The cart expires at {_utc_hm(vu)}: the robot may not finish in time."
    return s


def _valid_until(t: dict) -> float | None:
    from .cleanup import parse_ts
    return parse_ts((t.get("meta") or {}).get("valid_until"))



def annotate(bt: dict, b: dict, t: dict, budget: float | None, *, held: set | None = None) -> dict:
    held = _held_keys(b, t) if held is None else held
    sel = selection_sig(t)
    titles = bt.get("titles_repeat", False)
    pts = []
    for p in bt["points"]:
        q = {k: v for k, v in p.items() if k != "comp"}
        q["also"] = list(p["also"])
        q["in"] = list(p["in"])
        q["held"] = sum(1 for k in p["comp"] if k in held)
        q["in_budget"] = budget is None or p["total"] <= budget + EPS
        q["chosen"] = p["sig"] == sel
        q["recommended"] = False
        q["line"] = point_line(p, titles=titles, held=q["held"])
        pts.append(q)
    rec = None
    empty = why = None
    rk = resolve(bt, "rk") if (bt.get("risk") or {}).get("state") == "point" else None
    if rk is not None:
        rec = next(p for p in pts if p["id"] == rk["id"])
        rec["recommended"] = True
    elif budget is not None and pts:
        cand = [p for p in pts if p["in_budget"] and p["expected_profit"] > 0 and p["held"] == 0
                and p["series"] != "available"]
        if cand:
            rec = max(cand, key=lambda p: (p["expected_profit"], p["n_lines"], p["exact"], -p["total"], -p["order"]))
            for p in pts:
                p["recommended"] = p["id"] == rec["id"]
        elif bt.get("cheapest", 0) > budget + EPS:
            why = "cheapest"
            empty = (f"Nothing in this portfolio fits your {money(budget)} budget: its cheapest item costs "
                     f"{money(round(bt['cheapest'], 2))} a unit.")
        elif any(p["in_budget"] and p["expected_profit"] > 0 for p in pts):
            why = "held"
            empty = (f"Every size within your {money(budget)} budget that is predicted to make a profit holds an item "
                     "another portfolio already holds.")
        else:
            why = "profit"
            empty = f"No size within your {money(budget)} budget is predicted to make a profit."
    out = {"points": pts, "recommended": rec["id"] if rec else None, "empty": empty, "empty_why": why}
    if rk is not None:
        out["recommended_by"] = "risk"
    return out


def _round_point(p: dict) -> dict:
    out = dict(p)
    for k in ("cost", "total", "expected_profit"):
        out[k] = round(float(p[k]), 2)
    out["fees"] = None if p["fees"] is None else round(float(p["fees"]), 2)
    out["roc"] = None if p["roc"] is None else round(float(p["roc"]), 3)
    out["n_units"] = p["n_units"] if p["n_units"] != int(p["n_units"]) else int(p["n_units"])
    out.pop("order", None)
    return out


def _full_out(cx: dict) -> dict:
    f = cx["full"]
    return {"sig": cx["fsig"], "cost": round(f["cost"], 2), "fees": None if f["fees"] is None else round(f["fees"], 2),
            "total": round(f["total"], 2), "expected_profit": round(f["expected_profit"], 2), "n_lines": f["n_lines"],
            "n_units": f["n_units"] if f["n_units"] != int(f["n_units"]) else int(f["n_units"]),
            "n_titles": f["n_titles"], "unknown": f["unknown"], "n_keyed": f["n_keyed"]}


def _tier_label(kind: str, j: int, K: int, tau: float | None) -> str:
    if kind == "lanes":
        return (f"Tier {j} — P34 still picks these at {_step(tau)}" if tau not in (None, -math.inf) else
                f"Tier {j} — in none of P34's confidence steps")
    words = {1: ["every item"], 2: ["the better half", "the other half"],
             3: ["the best third", "the middle third", "the last third"],
             4: ["the best quarter", "the second quarter", "the third quarter", "the last quarter"]}.get(K)
    return f"Tier {j} — {words[j - 1] if words and j <= len(words) else f'tier {j} of {K}'} by predicted return"


def _caveats(cx: dict) -> list[str]:
    out = list(cx["pr"]["caveats"])
    fid = cx["t"].get("fit_id")
    if fid:
        try:
            from . import attempts
            sel = attempts._selection(fid) or {}
            p34 = {str(r["key"]): r for r in sel.get("rows") or []}
            off = []
            for x in cx["pr"]["lines"]:
                r = p34.get(x.key)
                q, pp = (_num(r.get("qty")), _num(r.get("profit"))) if r else (None, None)
                if q is not None and pp is not None and abs(q - x.Q) < EPS and \
                        abs(pp - x.P) > max(0.01, abs(pp) * 0.01):
                    off.append(x.key)
            if off:
                whose = "1 line's expected profit differs" if len(off) == 1 else \
                    f"{len(off)} lines' expected profit differ"
                out.append(f"{whose} from P34's at the same quantity (“{off[0]}”{' …' if len(off) > 1 else ''}): "
                           "the robot's figures are used.")
        except Exception:
            pass
    return out


def _plots(kind: str) -> dict:
    F = FIRST[kind]
    vol_tip = ("Most confident items first, at full volume (P34's confidence steps); random picks, smaller quantities "
               "and a cost ladder (dashed) fill in between." if kind == "lanes" else
               "Best predicted return first, at full volume; random picks, smaller quantities and a cost ladder "
               "(dashed) fill in between.")
    var_tip = ("One unit of as many items as possible first (" + ("most confident" if kind == "lanes" else
               "best return") + " first), then volume added back — the dots stacked in the last column all hold every "
               "item, with more volume going up; the dashed line fills a cost ladder.")
    return {"volume": {"strategy": "confidence", "title": f"{F} — profit vs volume", "tip": vol_tip,
                       "x": {"field": "total", "label": "Total cost", "scale": "log"},
                       "y": {"field": "expected_profit", "label": "Expected profit"},
                       "lines": [{"id": "steps", "series": ["tiers", "first", "random", "qty"], "style": "solid"},
                                 {"id": "ladder", "series": ["ladder"], "style": "dashed"}],
                       "cloud": ["random"], "marks": ["budget"]},
            "variety": {"strategy": "variety", "title": "Variety first — profit vs variety", "tip": var_tip,
                        "x": {"field": "n_lines", "label": "Distinct items"},
                        "y": {"field": "expected_profit", "label": "Expected profit"},
                        "sub": {"field": "total", "label": "Total cost", "scale": "log"},
                        "lines": [{"id": "steps", "series": ["items", "volume"], "style": "solid"},
                                  {"id": "ladder", "series": ["ladder"], "style": "dashed"}],
                        "cloud": [], "marks": ["budget"]}}


def _legend(kind: str) -> list[dict]:
    return [{"id": "confidence", "label": FIRST[kind]}, {"id": "variety", "label": "Variety first"},
            {"id": "ladder", "label": "Dashed: filled up to a cost"},
            {"id": "random", "label": "Faint: other random picks (seeded)"},
            {"id": "estimate", "label": "Hollow: profit is an estimate"}, {"id": "full", "label": "As proposed"},
            {"id": "budget", "label": "Square: your budget's size"}, {"id": "recommended", "label": "★ recommended"}]


def _scale(pts: list[dict], field: str = "total") -> str:
    pos = [p[field] for p in pts if p[field] > 0]
    return "log" if pos and max(pos) / min(pos) >= 20 else "linear"


def _can_choose(t: dict, bt: dict | None = None) -> dict:
    from . import portfolio
    if t["status"] not in portfolio.READY:
        return {"ok": False, "why": f"only a portfolio ready to place is sized; this one is {portfolio._short(t)}"}
    if bt is not None and not bt["offered"]:
        return {"ok": False, "why": bt["why"] or ""}
    return {"ok": True, "why": ""}


def _budget_block(cx: dict) -> dict:
    budget, full = cx["budget"], cx["full"]
    if budget is None:
        return {"value": None, "label": "No portfolio budget", "over": False,
                "text": "No budget is set: every size is shown; set one in the Portfolios tab's summary to mark and "
                        "recommend the sizes that fit."}
    if full["unknown"]:
        known = money(round(full["total"], 2))
        text = (f"The full portfolio's total is unknown — {uncounted_words(cx['pr'])}: "
                + (f"the others already cost {known}, {_over_words(full['total'], budget)}." if
                   full["total"] > budget + EPS else
                   f"the others cost {known}, so it cannot be checked against your {money(budget)} budget."))
        return {"value": budget, "label": f"Your budget: {money(budget)}", "over": True, "text": text}
    over = full["total"] > budget + EPS
    ratio = full["total"] / budget
    text = (f"The full portfolio costs {money(round(full['total'], 2))} — "
            + (f"{_over_words(full['total'], budget)}." if over and ratio >= 2 else
               f"over your {money(budget)} budget by {money(round(full['total'] - budget, 2))}." if over else
               f"within your {money(budget)} budget."))
    return {"value": budget, "label": f"Your budget: {money(budget)}", "over": over, "text": text}


def sizing_view(t: dict, b: dict | None = None) -> dict:
    """GET portfolios/<id>/sizing: the two plots' points (no compositions), the words, what to do."""
    cx = context(t, b)
    t, b = cx["t"], cx["b"]
    bt = built(cx)
    an = annotate(bt, b, t, cx["budget"])
    kind = bt["kind"] if bt["points"] else cx["pr"]["kind"]
    pr = cx["pr"]
    basis_text = pr["note"] or BASIS_TEXT[kind]
    K = len(pr["tiers"])
    tiers = [{"tier": j + 1, "label": _tier_label(kind, j + 1, K, T[0].tau), "n_lines": len(T),
              "total": round(sum(x.Q * x.u for x in T), 2)} for j, T in enumerate(pr["tiers"])]
    sw = sweep_note(cx["info"])
    size = active(t)
    rec = next((p for p in an["points"] if p["recommended"]), None)
    chosen_pt = resolve(bt, size.get("point")) if size else None
    if chosen_pt and chosen_pt["sig"] != size["sig"]:
        chosen_pt = None
    preselect = (chosen_pt["id"] if chosen_pt else
                 next((p["id"] for p in an["points"] if size and p["sig"] == size["sig"]), None) if size else None)
    over = cx["budget"] is not None and cx["full"]["total"] > cx["budget"] + EPS
    rule_rec = an.get("recommended_by") == "risk"
    if not preselect:
        preselect = rec["id"] if (rec and (over or rule_rec)) else "full"
    pts = [_round_point(p) for p in an["points"]]
    plots = _plots(kind)
    conf = [p for p in pts if p["strategy"] in ("confidence", "both")]
    var = [p for p in pts if p["strategy"] in ("variety", "both")]
    plots["volume"]["x"]["scale"] = _scale(conf)
    plots["variety"]["sub"]["scale"] = _scale(var)
    legend = _legend(kind)
    if rule_rec:
        plots["volume"]["marks"] = [*plots["volume"]["marks"], "risk"]
        legend.insert(-1, {"id": "risk", "label": RISK_LEGEND})
    from . import cart_avail
    if any(p["series"] == cart_avail.SERIES for p in pts):
        for name in ("volume", "variety"):
            plots[name]["marks"] = [*plots[name]["marks"], cart_avail.SERIES]
        legend.insert(-1, {"id": cart_avail.SERIES, "label": cart_avail.WORDS["legend"]})
    cart = None
    if t.get("cart_url") or t.get("checkout_url") or size:
        cart = cart_view(t, b, cart_state(t, b))
    full = _full_out(cx)
    undo = None
    if size:
        fp = next((p for p in bt["points"] if p["id"] == "full"), None)
        undo = {"op": "size", "body": {"point": "full"}, "label": UNDO_LABEL, "tip": UNDO_TIP,
                "confirm": point_confirm(cx, fp) if fp else ""}
    gated = {"label": "Sponsor allowance", "text": GATED_TEXT} if cx["info"].get("gated") else None
    fees = {"known": cx["known"], "source": pr["fee_source"],
            "text": _fees_sub(cx) if cx["known"] else FEES_UNKNOWN}
    return {"portfolio_id": t["id"], "status": t["status"], "version": cx["version"], "algo": ALGO,
            "offered": bt["offered"], "why": bt["why"], "title": TITLE, "text": TEXT,
            "basis": {"kind": kind, "label": BASIS_LABEL[kind], "text": basis_text, "tiers": tiers},
            "gated": gated, "sweep": sw, "budget": _budget_block(cx), "fees": fees, "full": full,
            "recommended": an["recommended"],
            "recommended_text": (RISK_RECOMMENDED.format(label=rec["label"], items=_n(rec["n_lines"], "item"),
                                                         total=money(round(rec["total"], 2))) if rec and rule_rec else
                                 f"Recommended within your budget (the most expected profit, then the most items): "
                                 f"{rec['label']} — {_n(rec['n_lines'], 'item')}, {money(round(rec['total'], 2))}."
                                 if rec else None),
            "empty": an["empty"], "preselect": preselect,
            "chosen": _chosen(t, size) if size else None,
            "estimate_note": ESTIMATE_NOTE, "caveats": _caveats(cx), "plots": plots, "legend": legend,
            "table": {"title": "All sizes", "headers": {"size": "Size", "items": "Items", "units": "Units",
                                                       "total": "Total cost", "profit": "Expected profit",
                                                       "budget": "In budget"},
                      "yes": "yes", "no": "no"},
            "points": pts, "can_choose": _can_choose(t, bt), "action": dict(ACTION), "undo": undo, "cart": cart}


def by_risk(size: dict | None) -> bool:
    """The size in use is the app's by the Risk tab's order size rule (`meta.size.cause`) — an app size in every rule (who pays, what replaces it); only its words differ."""
    return bool(size) and size.get("by_kind") == "app" and size.get("cause") == "risk"


def _by_short(size: dict) -> str:
    return ("you" if size.get("by_kind") == "member" else "the app, your order size rule" if by_risk(size) else
            "the app, autopilot")


def _chosen(t: dict, size: dict) -> dict:
    return {"sig": size.get("sig"), "point": size.get("point"), "label": size.get("label") or "",
            "total": size.get("total"), "expected_profit": size.get("expected_profit"), "exact": size.get("exact"),
            "by": size.get("by"), "at_label": f"{_by_short(size)}, {_ago(size.get('at'))}"}


def point_view(t: dict, b: dict | None, pid: str) -> dict:
    """GET portfolios/<id>/sizing/points/<point>: the point's lines and what it leaves out."""
    from . import portfolio
    cx = context(t, b)
    t, b = cx["t"], cx["b"]
    bt = built(cx)
    p = resolve(bt, pid)
    if p is None:
        raise HTTPException(404, f"“{str(pid)[:40]}” is not a size of portfolio #{t['id']} (GET "
                                 f"portfolios/{t['id']}/sizing lists them)")
    an = annotate(bt, b, t, cx["budget"])
    ap = next(q for q in an["points"] if q["id"] == p["id"])
    held = {}
    try:
        from . import ledger
        held = portfolio._held_elsewhere(t, ledger.held(b), b) if b.get("market_id") else {}
    except Exception:
        held = {}
    lines, left = [], []
    raw = {str(ln.get("key")): ln for ln in t["lines"] if ln.get("key") not in (None, "")}
    for x in cx["pr"]["lines"]:
        q = p["comp"].get(x.key)
        if q is None:
            left.append({"key": x.key, "title": x.title, "qty": x.Q if x.Q != int(x.Q) else int(x.Q)})
            continue
        h = held.get(x.key)
        exact = q == x.Q
        lines.append({"key": x.key, "title": x.title, "qty": q if q != int(q) else int(q),
                      "qty_proposed": x.Q if x.Q != int(x.Q) else int(x.Q),
                      "qty_label": (SCALED_QTY.format(q=_units(q), lots=_units(q / x.Q), Q=_units(x.Q))
                                    if q > x.Q + EPS else f"{_units(q)} of {_units(x.Q)}"),
                      **({"scaled": True} if q > x.Q + EPS else {}), "unit_cost": x.c,
                      "unit_fee": x.f if cx["known"] else None, "cost": round(q * x.u, 2),
                      "expected_profit": round(x.P if exact else x.P * q / x.Q, 2), "exact": exact,
                      "profit_label": (money(round(x.P, 2)) if exact else
                                       f"about {money(round(x.P * q / x.Q, 2))} (estimate)"),
                      "held_label": h["label"] if h else "", "url": str((raw.get(x.key) or {}).get("url") or "")})
    full = cx["full"]
    fees = "" if cx["known"] else " (fees not included)"
    summary = (f"{_units(p['n_lines'])} of {_n(full['n_lines'], 'item')} · {_units(p['n_units'])} of "
               f"{_n(full['n_units'], 'unit')} · total cost {money(round(p['total'], 2))}{fees} · expected profit "
               + (money(round(p["expected_profit"], 2)) if p["exact"] else
                  f"about {money(round(p['expected_profit'], 2))} (an estimate)"))
    d_items = p["n_lines"] - full["n_lines"]
    d_units = p["n_units"] - full["n_units"]
    d_cost = p["total"] - full["total"]

    def sgn(v: float, s: str) -> str:
        return f"{'+' if v > 0 else '−' if v < 0 else '±'}{s}"
    compare = (f"{sgn(d_items, _n(abs(d_items), 'item'))}, {sgn(d_units, _n(abs(d_units), 'unit'))}, "
               f"{sgn(d_cost, money(round(abs(d_cost), 2)))} against the full portfolio")
    return {"point": _round_point(ap), "version": cx["version"], "lines": lines[:300],
            "left_out": {"n": len(left), "label": f"Left out at this size ({len(left)})", "lines": left[:300]},
            "summary": summary, "compare": compare, "confirm": point_confirm(cx, p), "can_choose": _can_choose(t, bt),
            "headers": dict(POINT_HEADERS)}



CART_MASK = "[cart link]"
CART_LINKS_TTL_S = 30
_URL_RE = re.compile(r"https?://[^\s\"'<>\\`|^{}\[\]]+", re.I)
_NAMED_RE = re.compile(r"(?i)((?:--(?:checkout|cart)[-_]url)(?:\s*=\s*|\s+)['\"]?|[\"']?(?:checkout|cart)_url[\"']?"
                       r"\s*[:=]\s*['\"]?)(https?://[^\s\"'<>\\`|^{}\[\]]+)")
_TOKEN_SEG = re.compile(r"^(?=[A-Za-z0-9_-]{16,}$)(?=.*[A-Za-z])(?=.*\d).*$")
_cart_links: dict[str, Any] = {"at": 0.0, "exact": frozenset(), "prefixes": (), "roots": frozenset()}
_cart_links_lock = threading.Lock()


def _url_key(url: str) -> tuple[str, list[str]] | None:
    """(scheme://host[:port]/path without a trailing slash, the path's segments) of an http(s) URL — None otherwise."""
    import urllib.parse
    try:
        u = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.netloc:
        return None
    segs = [s for s in u.path.split("/") if s]
    return f"{u.scheme.lower()}://{u.netloc.lower()}/{'/'.join(segs)}".rstrip("/"), segs


def _cart_prefix(url: str) -> str | None:
    k = _url_key(url)
    if not k or not k[1]:
        return None
    key, segs = k
    base = key[:len(key) - len("/".join(segs))].rstrip("/")
    i = next((n for n, s in enumerate(segs) if _TOKEN_SEG.match(s)), None)
    if i is None:
        return f"{base}/{segs[0]}/" if len(segs) > 1 else None
    return f"{base}/{'/'.join(segs[:i])}/" if i > 0 else None


def _has_tail(url: str) -> bool:
    """Whether a link carries a query or a fragment (where a home-page cart link keeps its token)."""
    import urllib.parse
    try:
        u = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    return bool(u.query or u.fragment)


def _cart_link_sets() -> tuple[frozenset, tuple, frozenset]:
    from . import config
    now = time.time()
    with _cart_links_lock:
        if now - _cart_links["at"] < CART_LINKS_TTL_S:
            return _cart_links["exact"], _cart_links["prefixes"], _cart_links["roots"]
    exact: set[str] = set()
    prefixes: set[str] = {f"{config.T5MARKET_URL.lower()}/carts/"}
    roots: set[str] = set()
    try:
        rows = db.q("SELECT cart_url, checkout_url FROM trades WHERE COALESCE(cart_url,'')!='' OR "
                    "COALESCE(checkout_url,'')!=''")
    except Exception:
        rows = []
    for r in rows:
        for u in (r["cart_url"], r["checkout_url"]):
            k = _url_key(str(u or ""))
            if not k:
                continue
            if not k[1]:
                if _has_tail(str(u)):
                    roots.add(k[0])
                continue
            exact.add(k[0])
            p = _cart_prefix(str(u))
            if p:
                prefixes.add(p)
    with _cart_links_lock:
        _cart_links.update(at=now, exact=frozenset(exact), prefixes=tuple(sorted(prefixes)), roots=frozenset(roots))
        return _cart_links["exact"], _cart_links["prefixes"], _cart_links["roots"]


def _matches_cart(url: str, sets: tuple[frozenset, tuple, frozenset]) -> bool:
    k = _url_key(url)
    if not k:
        return False
    exact, prefixes, roots = sets
    if k[1]:
        return k[0] in exact or any(k[0].startswith(p) for p in prefixes)
    return k[0] in roots and _has_tail(url)


def forget_cart_links() -> None:
    """A cart link was stored (hcb trade cart / propose): the next mask reads them again."""
    with _cart_links_lock:
        _cart_links["at"] = 0.0


def is_cart_link(url: Any) -> bool:
    u = str(url or "")
    return bool(_url_key(u)) and _matches_cart(u, _cart_link_sets())


LINE_URL_DROPPED = ("{n} line url{s} {were} this portfolio's cart or checkout link — dropped: a line's url is the "
                    "item's own page on the market (only the card's button carries the cart link)")


def line_cart_link(url: Any, t: dict | None = None) -> bool:
    from . import config
    u = str(url or "").strip()
    k = _url_key(u) if re.match(r"^https?://", u, re.I) else None
    if not k:
        return False
    for own in ((t or {}).get("cart_url"), (t or {}).get("checkout_url")):
        ok = _url_key(str(own or "")) if own else None
        if ok and ok[0] == k[0] and (k[1] or _has_tail(u)):
            return True
    exact, _prefixes, roots = _cart_link_sets()
    if not k[1]:
        return k[0] in roots and _has_tail(u)
    return k[0] in exact or k[0].startswith(f"{config.T5MARKET_URL.lower().rstrip('/')}/carts/")


def line_url(url: Any, t: dict | None = None) -> str:
    u = str(url or "").strip()
    if not re.match(r"^https?://", u, re.I) or not _url_key(u):
        return ""
    return "" if line_cart_link(u, t) else u


def clean_line_urls(lines: Any, t: dict | None = None) -> tuple[Any, int]:
    if not isinstance(lines, list):
        return lines, 0
    out, n = [], 0
    for ln in lines:
        if isinstance(ln, dict) and ln.get("url") not in (None, "") and line_cart_link(ln.get("url"), t):
            ln = {k: v for k, v in ln.items() if k != "url"}
            n += 1
        out.append(ln)
    return out, n


def mask_cart_links(text: Any, bid: str | None = None) -> str:
    s = "" if text is None else str(text)
    if "://" not in s:
        return s
    try:
        s = _NAMED_RE.sub(lambda m: m.group(1) + CART_MASK, s)
        sets = _cart_link_sets()

        def one(m: re.Match) -> str:
            raw = m.group(0)
            url = raw.rstrip(".,;:!?)")
            return CART_MASK + raw[len(url):] if _matches_cart(url, sets) else raw
        return _URL_RE.sub(one, s)
    except Exception:
        return s



ACTIVE = ("queued", "running")


def _holds(t: dict) -> tuple[str | None, dict | None]:
    """(what the market's cart holds by the last report — a selection signature, None unknown —, meta.cart)."""
    meta = t.get("meta") or {}
    cart = meta.get("cart") if isinstance(meta.get("cart"), dict) else None
    if cart is None:
        return (full_sig(t) if (t.get("cart_url") or t.get("checkout_url")) else None), None
    h = cart.get("holds")
    return (h if isinstance(h, str) and h else None), cart


def _holds_words(cx_or_t: dict, holds: str | None) -> str:
    t = cx_or_t["t"] if "t" in cx_or_t and isinstance(cx_or_t.get("t"), dict) else cx_or_t
    if holds is None:
        return "no known size"
    if holds == full_sig(t):
        return "the full portfolio"
    if holds == selection_sig(t):
        return "your size"
    return "an earlier size"


def _active_runs(bid: str) -> list[dict]:
    return db.q("SELECT id, kind, role, stage, status FROM runs WHERE business_id=? AND status IN ('queued','running') "
                "AND kind IN ('main','subtask','publish')", (bid,))


def _may_run(b: dict) -> tuple[bool, str]:
    from . import resources
    ok, why = safety.allow("run", b)
    if ok and (b.get("status") == "resources" or resources.paused()):
        ok, why = False, "machine resources are exhausted"
    return ok, why


def _payer_run(size: dict | None, runs: list[dict]) -> str | None:
    rid = size.get("run_id") if size and size.get("by_kind") == "app" else None
    return rid if rid and any(r["id"] == rid and r["kind"] == "main" and r.get("stage") == "execute"
                              for r in runs) else None


def _busy(runs: list[dict], tid: int, how: str = "robot", bid: str | None = None) -> bool:
    if any(r["kind"] == "main" and r.get("stage") == "execute" for r in runs) or \
            any((r.get("role") or "").startswith(CART_ROLE + ":") and r["role"] != f"{CART_ROLE}:{tid}" for r in runs):
        return True
    if any((r.get("role") or "").startswith("cart_pay:") for r in runs):
        return True
    if how != "browser":
        return False
    if any(r["kind"] == "main" for r in runs):
        return True
    if not bid:
        return False
    from . import browser
    mine = f"{CART_ROLE}:{tid}"
    return browser.robot_used(bid, BROWSER_BUSY_S, skip=lambda rid: _role(rid) == mine)


BUILD_KINDS = ("cart", "checkout", "api")
API_KINDS = ("cart", "api")
BROWSER_BUSY_S = 600


def market_execution(b: dict) -> dict:
    """How the business's market takes orders — `execution {kind, how, url}` of the catalogue or the BYOM market's spec (shadow._market_entry: no hub call for a BYOM market) — {} when unknown."""
    from . import shadow
    try:
        ex = shadow._market_entry(b).get("execution")
    except Exception:
        return {}
    return ex if isinstance(ex, dict) else {}


def builds_carts(b: dict, *, execution: dict | None = None) -> bool:
    ex = market_execution(b) if execution is None else execution
    kind = str(ex.get("kind") or "").strip().lower()
    if kind in BUILD_KINDS:
        return True
    if kind and kind != "none":
        return False
    M = _meta_json()
    return bool(db.q1(f"SELECT 1 FROM trades WHERE business_id=? AND (COALESCE(cart_url,'')!='' OR "
                      f"COALESCE(checkout_url,'')!='') AND COALESCE(json_extract({M}, '$.cart.where'), '')!='browser' "
                      "LIMIT 1", (b["id"],)))


def simulated(b: dict, *, execution: dict | None = None) -> bool:
    ex = market_execution(b) if execution is None else execution
    return str(ex.get("kind") or "").strip().lower() == "simulated"


SIM_LABEL = "No real orders — this market's outcomes are simulated"
SIM_NEXT = ("Nothing to buy or pay — this market takes no real orders (its outcomes are simulated): press “I placed "
            "this order” to follow it as placed.")


def cart_how(t: dict) -> str:
    c = (t.get("meta") or {}).get("cart")
    how = c.get("how") if isinstance(c, dict) else None
    return how if how in ("robot", "browser") else "robot"


def cart_where(t: dict) -> str:
    c = (t.get("meta") or {}).get("cart")
    return "browser" if isinstance(c, dict) and c.get("where") == "browser" else ""


def browser_asked(t: dict, sel: str | None = None) -> bool:
    sc = (t.get("meta") or {}).get("size_cart")
    sc = sc if isinstance(sc, dict) else {}
    return (cart_how(t) == "browser" and bool(sc.get("asked_at"))
            and sc.get("for") == (selection_sig(t) if sel is None else sel))


def _cart_question(bid: str, tid: int) -> dict | None:
    return db.q1("SELECT q.id, q.title FROM tasks q JOIN runs r ON r.id=q.run_id WHERE q.business_id=? AND "
                 "q.list='question' AND q.status='open' AND r.role=? ORDER BY q.id LIMIT 1",
                 (bid, f"{CART_ROLE}:{tid}"))


def _put_away_cart_questions(bid: str, tid: int, why: str) -> int:
    qs = db.q("SELECT q.id FROM tasks q JOIN runs r ON r.id=q.run_id WHERE q.business_id=? AND q.list='question' AND "
              "q.status='open' AND r.role=?", (bid, f"{CART_ROLE}:{tid}"))
    for q in qs:
        db.x("UPDATE tasks SET status='dismissed', answer=COALESCE(answer, ?), updated_at=? WHERE id=? AND "
             "status='open'", (f"({why})", time.time(), q["id"]))
    if qs:
        events.state(bid, "tasks")
        events.state(bid, "checklist")
    return len(qs)


def cart_state(t: dict, b: dict, runs: list[dict] | None = None, *, how: str | None = None) -> dict:
    from . import portfolio
    t = portfolio._parse(t)
    tid = t["id"]
    sel = selection_sig(t)
    holds, cart = _holds(t)
    pay = (cart or {}).get("pay")
    out = {"state": "stale", "holds": holds, "sel": sel, "run": None, "wait": "", "why": "", "exempt": False}
    link = bool(t.get("cart_url") or t.get("checkout_url"))
    runs = _active_runs(b["id"]) if runs is None else runs
    size = active(t)
    mine = any(r.get("role") == f"{CART_ROLE}:{tid}" for r in runs)
    ch = (cart or {}).get("changing")
    if isinstance(ch, dict) and ch.get("run_id"):
        cols = "id, status, created_at, started_at, signal, signal_reason, summary, error"
        run = db.q1(f"SELECT {cols} FROM runs WHERE id=?", (ch["run_id"],))
        if (run and run["status"] in ACTIVE) or mine:
            return {**out, "state": "rebuilding"}
        if not run or not run.get("started_at"):
            prev = ch.get("prev")
            holds = prev if isinstance(prev, str) and prev else None
            out["holds"] = holds
        else:
            last = db.q1(f"SELECT {cols} FROM runs WHERE business_id=? AND role=? AND created_at>? AND "
                         "started_at IS NOT NULL ORDER BY created_at DESC LIMIT 1",
                         (b["id"], f"{CART_ROLE}:{tid}", float(run.get("created_at") or 0)))
            return {**out, "state": "unknown", "run": last or run}
    if not link:
        if mine:
            return {**out, "state": "rebuilding"}
        if _busy(runs, tid, how or cart_how(t), b["id"]):
            return {**out, "state": "none", "wait": "robot"}
        ok, why = _may_run(b)
        return {**out, "state": "none", **({} if ok else {"wait": "blocked", "why": why})}
    picks = isinstance(pay, dict) and pay.get("sig") == sel
    if picks and pay.get("by") == caller.MEMBER:
        return {**out, "state": "member_picks", "pay": pay}
    if holds is not None and holds == sel:
        return {**out, "state": "matches"}
    if picks:
        return {**out, "state": "member_picks", "pay": pay}
    exempt = bool(b.get("autopilot") and _payer_run(size, runs))
    if exempt or mine:
        return {**out, "state": "rebuilding", "exempt": exempt and not mine}
    if _busy(runs, tid, how or cart_how(t), b["id"]):
        return {**out, "wait": "robot"}
    ok, why = _may_run(b)
    if not ok:
        return {**out, "wait": "blocked", "why": why}
    return out


def _unknown_words(run: dict | None, first: bool = False) -> str:
    """How the cart robot ended without a report."""
    if first:
        if run and run.get("signal") == "blocked":
            said = " ".join(str(run.get("summary") or run.get("signal_reason") or "it did not say why").split())[:300]
            return f"The robot could not build the cart: {said.rstrip('.')}. It may have made part of one at the market."
        if run and run.get("status") in ("stopped", "failed", "interrupted") and not run.get("signal"):
            err = " ".join(str(run.get("error") or "no reason recorded").split())[:120]
            return f"The robot building the cart was interrupted ({err}) — it may have made part of one at the market."
        return "The robot ended without reporting a cart."
    if not run:
        return "The robot ended without reporting what the cart holds."
    if run.get("signal") == "blocked":
        said = " ".join(str(run.get("summary") or run.get("signal_reason") or "it did not say why").split())[:300]
        return f"The robot could not rebuild the cart: {said.rstrip('.')}. It may have changed part of it."
    if run.get("status") in ("stopped", "failed", "interrupted") and not run.get("signal"):
        err = " ".join(str(run.get("error") or "no reason recorded").split())[:120]
        return f"The robot rebuilding the cart was interrupted ({err}) — the cart may be half-changed."
    return "The robot ended without reporting what the cart holds."


def prepare_label(builds: Any) -> str:
    return BROWSER_LABEL if builds else PREPARE_LABEL


def first_again(t: dict, cs: dict) -> str:
    builds = bool(cs.get("builds"))
    prepare = prepare_label(builds)
    if cart_how(t) == "browser":
        return f"press “{prepare}” again" + (f", or “{BUILD_LABEL}”" if builds else "")
    if builds:
        return f"ask it again (“Ask the robot again”), or “{prepare}”"
    return f"press “{prepare}”"


def _carry_on(cs: dict) -> str:
    st = cs["state"]
    if st == "none" and cs.get("builds"):
        return (f"there is no cart yet: ask a robot to build the market's cart (“{BUILD_LABEL}”) — {FIRST_PAYS}, then "
                "press “I placed this order”")
    if st in ("stale", "unknown"):
        return f"a robot rebuilds the market's cart for your size — {MEMBER_PAYS}"
    if st == "rebuilding":
        return ("the robot at work finishes the market's cart for your size"
                + (" and pays it (autopilot)" if cs.get("exempt") else f" — {MEMBER_PAYS}"))
    if st == "member_picks":
        return "you pay only your size at checkout, then press “I placed this order”"
    if st == "matches":
        return "the market's cart holds your size: pay it at the market and press “I placed this order”"
    return "there is no cart link: place your size at the market and press “I placed this order”"


def _lines_words(t: dict) -> str:
    size = active(t)
    if size:
        return f"your size's {_n(size.get('n_lines') or 0, 'item')} ({money(round(float(size.get('total') or 0), 2))})"
    keys = {str(ln.get("key")) for ln in t["lines"] if isinstance(ln, dict) and ln.get("key") not in (None, "")}
    cap, _exp = _propose_figures(t)
    return f"the full portfolio's {_n(len(keys), 'item')} ({money(round(cap, 2))})"


def cart_view(t: dict, b: dict, cs: dict) -> dict:
    """The cart's words for the card (`size.cart`) and GET sizing (`cart`)."""
    from . import portfolio
    t = portfolio._parse(t)
    st, size = cs["state"], active(t)
    tid = t["id"]
    link = bool(t.get("cart_url") or t.get("checkout_url"))
    how, where = cart_how(t), cart_where(t)
    builds = cs.get("builds")
    if builds is None and not link:
        builds = builds_carts(b)
    sim = cs.get("simulated")
    if sim is None:
        sim = simulated(b)
    holds_w = _holds_words(t, cs["holds"])
    hold_key = ("unknown" if cs["holds"] is None else "full" if cs["holds"] == full_sig(t) else
                "your size" if cs["holds"] == cs["sel"] else "an earlier size")
    budget = budget_of(b)
    total = (size or {}).get("total")
    what = (f"{_n(size.get('n_lines') or 0, 'item')}, {money(round(float(total), 2))}" if size and total is not None
            else "the full portfolio")
    robot = {"op": "size_cart", "body": {"how": "robot"},
             "label": "Ask the robot again" if st == "unknown" else "Ask the robot to rebuild it",
             "tip": "A robot changes the market's cart through the market's own API to hold exactly the size in use, "
                    "and reports the new checkout link — you pay it.",
             "confirm": f"Ask a robot to rebuild the market's cart of portfolio #{tid} for the size in use "
                        f"({what})? It changes only this portfolio's lines and never pays it — {MEMBER_PAYS}.",
             "danger": False}
    if how == "browser":
        robot = {**robot, "body": {"how": "browser"},
                 "tip": "A robot changes the cart to hold exactly the size in use — through the market's API if it has "
                        "one, else in this business's browser with your Vault login for the market's site — and stops "
                        "before paying — you pay it.",
                 "confirm": f"Ask a robot to change the market's cart of portfolio #{tid} to the size in use ({what})? "
                            "It works through the market's API if it has one, else in this business's browser, "
                            f"changes only this portfolio's lines and stops before paying — {BROWSER_PAYS}."}
    myself = {"op": "size_cart", "body": {"how": "myself"}, "label": "I'll adjust the cart myself",
              "tip": "You keep only your size's lines and quantities at checkout (the card lists them); no robot "
                     "changes the cart.",
              "confirm": f"Adjust the market's cart of portfolio #{tid} yourself, and pay only the size in use "
                         f"({what}) at checkout? No robot changes the cart.", "danger": False}
    lines_w = _lines_words(t)
    build = {"op": "size_cart", "body": {"how": "robot"},
             "label": "Ask the robot again" if st == "unknown" else BUILD_LABEL,
             "tip": "A robot builds the market's cart through the market's own API with exactly these lines and "
                    "reports its checkout link — you pay it.",
             "confirm": f"Ask a robot to build the market's cart of portfolio #{tid} with {lines_w}? It puts in only "
                        f"this portfolio's lines and never pays it — {FIRST_PAYS}.", "danger": False}
    browser = {"op": "size_cart", "body": {"how": "browser"}, "label": prepare_label(builds),
               "tip": BROWSER_TIP,
               "confirm": f"Ask a robot to prepare the market's cart of portfolio #{tid} with {lines_w}? It works "
                          "through the market's API if it has one, else on the market's website in this business's "
                          "browser with your Vault login for it, puts exactly these lines in the cart and stops before "
                          f"paying — {BROWSER_PAYS}.", "danger": False}
    actions: list[dict] = []
    in_browser = browser_asked(t, cs["sel"])
    if st == "none" and builds:
        sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
        asked = sc.get("for") == cs["sel"] and sc.get("asked_at")
        label = NO_CART_YET
        if cs.get("wait") == "blocked":
            text = f"Robots cannot run now ({cs.get('why')}): ask a robot to build it once they can — {FIRST_PAYS}."
        elif in_browser:
            text = BROWSER_ASKED
        elif cs.get("wait") == "robot" and asked:
            text = (f"You asked: a robot builds it once the robot now working on this business finishes — "
                    f"{FIRST_PAYS}.")
        elif cs.get("wait") == "robot":
            text = (f"A robot builds it with exactly {lines_w} once the robot now working on this business finishes "
                    f"— ask for it here; it never pays it: {FIRST_PAYS}.")
            actions = [build, browser]
        else:
            text = (f"A robot builds it with exactly {lines_w} — it never pays it: {FIRST_PAYS}."
                    + (" (A robot could not build it last time: ask again, or prepare it in the browser.)"
                       if sc.get("for") == cs["sel"] and int(sc.get("n") or 0) >= SIZE_CART_TRIES else ""))
            actions = [build, browser]
    elif st == "none" and in_browser and cs.get("wait") != "blocked":
        label = NO_CART_YET
        text = BROWSER_ASKED
    elif st == "none" and sim:
        label = SIM_LABEL if size else ""
        text = "Nothing to buy or pay." if size else ""
    elif st == "none":
        label = "No cart link — place only your size at the market" if size else ""
        text = ("Your checklist item and order sheet list the full portfolio: place only your size's lines and "
                "quantities (this card lists them).") if size else ""
        actions = [browser] if cs.get("wait") != "blocked" else []
    elif st == "rebuilding" and how == "browser" and not cs.get("exempt"):
        label = "A robot is preparing the market's cart"
        text = ("It works through the market's API if it has one, else on the market's website — watch that in the "
                f"Browser tab. The robot never pays it: {BROWSER_PAYS}.")
    elif st == "rebuilding" and not link:
        label = ("A robot is building the market's cart for your size" if size else
                 "A robot is building the market's cart for this portfolio")
        text = f"The robot never pays it: {FIRST_PAYS}."
    elif st == "rebuilding":
        label = "A robot is rebuilding the market's cart for your size"
        text = (f"The robot is building the market's cart for the size the app chose for your "
                f"{money(budget) if budget else ''} budget (autopilot)." if cs.get("exempt") else
                f"The robot never pays it: {MEMBER_PAYS}.")
    elif st == "unknown" and not link:
        label = "The robot did not finish the market's cart"
        text = _unknown_words(cs.get("run"), first=True)
        actions = (([browser] + ([{**build, "label": BUILD_LABEL}] if builds else [])) if how == "browser" else
                   ([build] if builds else []) + [browser])
    elif st == "unknown":
        label = "The market's cart holds no known size"
        text = _unknown_words(cs.get("run"))
        actions = [robot, myself]
    elif st == "matches" and where == "browser":
        label = ("The cart in the robot's browser holds your size" if size else
                 "The cart in the robot's browser holds the full portfolio")
        text = ("Pay it in the robot's browser (“Pay in the robot's browser”): the site may keep this cart only in the "
                "robot's session.")
    elif st == "matches":
        label = "The market's cart holds your size" if size else "The market's cart holds the full portfolio"
        text = ""
    elif st == "member_picks":
        label = "You pay only your size at checkout"
        text = str((cs.get("pay") or {}).get("note") or CART_PAY_NOTE)
    else:
        label = f"The market's cart still holds {holds_w}"
        who = ("the robots now using this business's browser finish" if how == "browser" else
               "the robot now working on this business finishes")
        text = (f"A robot rebuilds it once {who} — {MEMBER_PAYS}." if
                cs["wait"] == "robot" else f"Robots cannot run now ({cs['why']}): {SELF_PAY}, or wait for a robot." if
                cs["wait"] == "blocked" else f"A robot rebuilds it at your size — {MEMBER_PAYS}.")
        actions = [robot, myself]
    if sim:
        actions = [a for a in actions if (a.get("body") or {}).get("how") not in ("robot", "browser")]
    rec = (t["meta"].get("cart") or {}).get("held_out") if isinstance(t["meta"].get("cart"), dict) else None
    if isinstance(rec, dict) and rec.get("n") and st in ("matches", "member_picks"):
        text = (f"{text} " if text else "") + (f"It leaves out {_n(int(rec['n']), 'item')} already held on this "
                                               f"market account ({rec.get('where') or 'held'}) — pay only what it "
                                               "holds.")
    out = {"state": st, "label": label, "text": text, "holds": hold_key,
           "in_sync": st in ("none", "matches", "member_picks"),
           "link_label": "", "link_tip": "", "actions": actions, "held": False, "builds": bool(builds),
           "how": how, "where": where}
    held = robot_refused(t)
    if held:
        first = "Check the market's orders first: a robot may already have paid this portfolio. "
        carry = _carry_on({**cs, "builds": builds})
        not_paid = {**NOT_PAID, "tip": f"You checked the market's orders: nothing of this portfolio was paid. Then "
                                       f"{carry}.",
                    "confirm": f"Nothing of portfolio #{t['id']} was paid at the market — you checked its orders? "
                               f"Then {carry}."}
        mine = [{**myself, "confirm": first + myself["confirm"]}] if st in ("stale", "unknown") and link else []
        out.update(label=REFUSED_LABEL, text=refused_words(t, b, held), in_sync=False, held=True,
                   actions=[not_paid, *mine])
    if not out["in_sync"]:
        out["link_label"] = ("Open checkout (check what was paid first) ↗" if held else
                             "Open checkout (not your size yet) ↗")
        out["link_tip"] = ("A robot may already have paid this portfolio: check the market's orders before you pay "
                           "anything." if held else
                           f"Do not pay it before the cart holds your size: it still holds {holds_w}.")
    from . import autopay, cart_avail
    return cart_avail.cart_words(b, t, cs, autopay.cart_words(b, t, cs, out))


def _meta_json() -> str:
    return "CASE WHEN json_valid(meta) THEN meta ELSE '{}' END"


def queue_cart_robot(b: dict, t: dict, *, asked: bool = False, clear_pay: bool = False,
                     how: str | None = None, supersede: bool = False) -> tuple[str, str]:
    out, words = _queue_cart_robot(b, t, asked=asked, clear_pay=clear_pay, how=how, supersede=supersede)
    if words:
        from . import autopay, portfolio
        words = autopay.reword(db.business(b["id"]) or b, portfolio._row(t["id"]) or t, words)
    return out, words


def _queue_cart_robot(b: dict, t: dict, *, asked: bool = False, clear_pay: bool = False,
                      how: str | None = None, supersede: bool = False) -> tuple[str, str]:
    from . import orchestrator, portfolio
    b = db.business(b["id"]) or b
    t = portfolio._row(t["id"])
    if not t or t["status"] not in portfolio.READY:
        return "not_needed", ""
    if portfolio.replaced_by(t):
        return "not_needed", ""
    if robot_refused(t):
        return "held", "a robot may already have paid this portfolio: the member checks the market first"
    if simulated(b):
        return "not_needed", ""
    tid = t["id"]
    how = how if how in ("robot", "browser") else cart_how(t)
    view = t
    if clear_pay and isinstance(t["meta"].get("cart"), dict):
        view = {**t, "meta": {**t["meta"], "cart": {**t["meta"]["cart"], "pay": None}}}
    runs = _active_runs(b["id"])
    cs = cart_state(view, b, runs, how=how)
    link = bool(t.get("cart_url") or t.get("checkout_url"))
    if cs["state"] not in ("none", "stale", "unknown"):
        return "not_needed", ""
    if not link and how != "browser" and not builds_carts(b):
        return "not_needed", ""
    first = not link
    sel = cs["sel"]
    sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
    same = sc.get("for") == sel
    n = int(sc.get("n") or 0) if same else 0
    q = _cart_question(b["id"], tid)
    if q and not supersede:
        return "waiting", f"waiting for your answer to “{str(q['title'])[:120]}”"
    again = "the member asked a robot again"
    ok, why = _may_run(b)
    if not ok:
        return "blocked", why
    now = time.time()
    if _busy(runs, tid, how, b["id"]):
        if asked:
            with db._write_lock:
                fresh = portfolio._row(tid) or t
                sc2 = fresh["meta"].get("size_cart") if isinstance(fresh["meta"].get("size_cart"), dict) else {}
                keep = sc2.get("for") == sel
                rec = {"for": sel, "run_id": sc2.get("run_id") if keep else None, "at": sc2.get("at") if keep else None,
                       "n": int(sc2.get("n") or 0) if keep else 0, "told_at": sc2.get("told_at") if keep else None,
                       "asked_at": now}
                holds0, cart0 = _holds(fresh)
                cart = dict(cart0 or {"holds": holds0, "pay": None, "changing": None, "by": "robot", "run_id": None,
                                      "at": None})
                cart["how"] = how
                if clear_pay:
                    cart["pay"] = None
                db.x(f"UPDATE trades SET meta=json_set(json_set({_meta_json()}, '$.size_cart', json(?)), '$.cart', "
                     "json(?)), updated_at=? WHERE id=?", (db.jdump(rec), db.jdump(cart), now, tid))
            if q:
                _put_away_cart_questions(b["id"], tid, again)
            if how == "browser":
                return "deferred", ("A robot prepares the cart once the robots now using this business's browser "
                                    f"finish — {BROWSER_PAYS}.")
            if first:
                return "deferred", (f"A robot builds the cart once the robot now working on this business finishes — "
                                    f"{FIRST_PAYS}.")
            return "deferred", (f"A robot rebuilds the cart once the robot now working on this business finishes — "
                                f"{MEMBER_PAYS}.")
        return "waiting", ("once the robots now using this business's browser finish" if how == "browser" else
                           "once the robot now working on this business finishes")
    if (n >= SIZE_CART_TRIES or (same and isinstance(sc.get("by_hand"), dict))) and not asked:
        return "tried", ""
    title = (f"Prepare the cart of portfolio #{tid}" if how == "browser" else
             f"Build the cart of portfolio #{tid}" if first else f"Rebuild the cart of portfolio #{tid}")
    told = held_in(view, b)["keys"][:HELD_KEYS_MAX]
    rid = orchestrator.queue_subtask(b, f"{CART_ROLE}:{tid}", title, cart_prompt(b, view, how),
                                     meta={"cart_how": how, **({"held_seen": told} if told else {})})
    if not rid:
        return "waiting", "a robot is already rebuilding this cart"
    from . import autopay
    autopay.cart_changed(b, f"a cart robot was queued for portfolio #{tid}")
    if q:
        _put_away_cart_questions(b["id"], tid, again)
    with db._write_lock:
        fresh = portfolio._row(tid) or t
        sc2 = fresh["meta"].get("size_cart") if isinstance(fresh["meta"].get("size_cart"), dict) else {}
        keep = sc2.get("for") == sel
        rec = {"for": sel, "run_id": rid, "at": now, "n": (int(sc2.get("n") or 0) if keep else 0) + 1,
               "told_at": sc2.get("told_at") if keep else None, "asked_at": None}
        holds_now = None if cs["state"] == "unknown" else cs["holds"]
        old = fresh["meta"].get("cart") if isinstance(fresh["meta"].get("cart"), dict) else {}
        cart = {"holds": holds_now, "pay": None if clear_pay else old.get("pay"),
                "changing": {"run_id": rid, "at": now, "prev": holds_now}, "by": old.get("by") or "robot",
                "run_id": old.get("run_id"), "at": old.get("at"), "how": how,
                **({"where": old["where"]} if old.get("where") else {}),
                **({"pay_by": old["pay_by"]} if old.get("pay_by") else {})}
        db.x(f"UPDATE trades SET meta=json_set(json_set({_meta_json()}, '$.size_cart', json(?)), '$.cart', json(?)), "
             "updated_at=? WHERE id=?", (db.jdump(rec), db.jdump(cart), now, tid))
    what = "the size in use" if active(t) else "the full portfolio"
    events.emit("supervisor", (f"a robot was asked to prepare the market's cart of portfolio #{tid} ({what})" if
                               how == "browser" else
                               f"a robot was asked to build the market's cart of portfolio #{tid} ({what})" if first else
                               f"a robot was asked to rebuild the market's cart of portfolio #{tid} for the size in use"),
                business_id=b["id"], run_id=rid)
    events.state(b["id"], "portfolios")
    if how == "browser":
        return "queued", ("A robot is preparing the market's cart — if it works on the market's website, watch it in "
                          f"the Browser tab; it stops before paying: {BROWSER_PAYS}.")
    if first:
        return "queued", (f"A robot is building the market's cart {'at your size' if active(t) else 'for this portfolio'}"
                          f" — {FIRST_PAYS}.")
    return "queued", f"A robot is rebuilding the market's cart at your size — {MEMBER_PAYS}."


def stop_cart_robot(b: dict, tid: int, why: str, *, keep: str | None = None) -> int:
    """A portfolio left the ready states (placed, discarded, expired): its cart robot is stopped and the open questions of its cart robots are put away."""
    from . import codex_runner
    role = f"{CART_ROLE}:{tid}"
    n = 0
    for r in db.q("SELECT id FROM runs WHERE business_id=? AND role=? AND status IN ('queued','running')",
                  (b["id"], role)):
        codex_runner.stop(r["id"], why)
        n += 1
    nq = _put_away_cart_questions(b["id"], tid, why)
    if n:
        events.emit("supervisor", f"the robot rebuilding the cart of portfolio #{tid} was stopped: {why}",
                    business_id=b["id"])
    from . import autopay
    return n + nq + autopay.stop(b, tid, why, keep=keep)


def cart_question_of(t: dict) -> int | None:
    if (t.get("category") or "") != "subtask" or not t.get("run_id"):
        return None
    r = db.q1("SELECT role FROM runs WHERE id=?", (t["run_id"],))
    m = re.match(rf"^{CART_ROLE}:(\d+)$", (r or {}).get("role") or "")
    return int(m.group(1)) if m else None


SHORT_CART = ("An item the market does not sell (sold out, limited, “unavailable”) never stops you: put EVERY line of "
              "`lines` (the size in use) in the cart at its quantity there and leave it in even when the market does not "
              "sell it: never drop, swap or lower one of those, ask nothing. (Any other line of this portfolio still in "
              "the cart is not part of the size: take it out.) Then read what the market will "
              "sell of each line NOW (its cart, read again after adding; on t5market `available_qty` of each item of "
              "`GET /api/v1/carts/ID`) and add `--availability FILE` to the report: a "
              "script writes FILE as `[{\"key\": KEY, \"available_qty\": N}, …]` with every line of `lines` — 0 for one "
              "the market sells none of or refused to add. The app then asks the member itself. Only a market that "
              "shows nothing about it: report without the option.")
CART_PROGRESS = ("Say how far you are — the member watches it on the card: `hcb progress 10 'Checking the account' --step "
                 "access`, then `hcb progress PCT 'Adding items' --step items --done N --of M` every few lines (from your "
                 "script too), then `hcb progress 90 'Checking what can be bought' --step availability`.")


def cart_prompt(b: dict, t: dict, how: str | None = None) -> str:
    from . import portfolio, prompts
    t = portfolio._parse(t)
    how = how if how in ("robot", "browser") else cart_how(t)
    tid = t["id"]
    size = active(t)
    sel = selection_sig(t)
    first = not (t.get("cart_url") or t.get("checkout_url"))
    proposed = {str(ln.get("key")): ln for ln in t["lines"] if ln.get("key") not in (None, "")}
    rows = size["lines"] if size else [{"key": k, "qty": _loose(ln.get("qty")), "qty_proposed": _loose(ln.get("qty"))}
                                       for k, ln in proposed.items()]
    held = held_in(t, b)
    hk = set(held["keys"])
    rows = [r for r in rows if str(r.get("key")) not in hk]
    shown = []
    for r in rows[:60]:
        ln = proposed.get(str(r.get("key"))) or {}
        q, qp = r.get("qty"), r.get("qty_proposed")
        shown.append(f"- `{r.get('key')}` qty {_units(float(q or 0))}"
                     + (f" (of {_units(float(qp))})" if qp is not None and q != qp else "")
                     + (f" — {ln.get('title')}" if ln.get("title") else "")
                     + (f" — {line_url(ln.get('url'), t)}" if line_url(ln.get("url"), t) else ""))
    more = f"\n- … {len(rows) - 60} more: `hcb trade size --id {tid}` lists the rest" if len(rows) > 60 else ""
    links = "".join(f"\n{k.replace('_', ' ')}: {t[k]}" for k in ("cart_url", "checkout_url") if t.get(k))
    vu = (t["meta"] or {}).get("valid_until")
    label = size.get("label") if size else "the full portfolio"
    n = len(rows)
    held_tail = f"; {held['n']} held left out" if held["n"] else ""
    item_title = (f"Pay portfolio #{tid} at your size ({_n(n, 'item')}{held_tail})" if size else
                  f"Pay portfolio #{tid} — the full portfolio ({_n(n, 'item')}{held_tail})")
    held_para = ""
    if held["n"]:
        listed = ", ".join(f"`{k}`" for k in held["keys"][:30]) + (f", … {held['n'] - 30} more" if held["n"] > 30
                                                                     else "")
        held_para = (f"Held now — leave these {_n(held['n'], 'item')} OUT of the cart: this market account already holds "
                     f"them ({held['where']}), so the member would pay them twice: {listed}. `hcb trade size --id "
                     f"{tid}` lists them under `held` — check it again right before you build and before you report; "
                     "leave out every item it lists there and report with `--held-out`.")
        if not rows:
            held_para = (f"Every item of this selection is held now on this market account ({held['where']}): build no "
                         f"cart — end with `hcb blocked --reason cant --explain 'every item of portfolio #{tid} is "
                         "already held on this market account'`.")

    def wrap(x: str) -> str:
        return textwrap.fill(x, width=115, subsequent_indent="   ", break_long_words=False, break_on_hyphens=False)

    def para(x: str) -> str:
        return wrap(x).replace("\n   ", "\n")
    if size:
        tot = float(size.get("total") or 0)
    else:
        tot, _exp = _propose_figures(t)
    uncounted = any(_loose(ln.get("unit_cost")) is None for ln in t["lines"] if ln.get("key") not in (None, ""))
    tot_w = money(round(tot, 2)) + (" + the lines without a unit cost" if uncounted and not size else "") + \
        (f", less the {_n(held['n'], 'held item')} you leave out" if held["n"] else "")
    if by_risk(size):
        budget = para(f"The app sized this portfolio by the member's order size rule (Risk tab) — total {tot_w}: "
                      "build exactly it even when it is above the description's budget per cycle; a script of yours "
                      "that refuses the amount as over budget is overridden — never pay.")
    elif size and size.get("by_kind") == "app":
        budget = para(f"The app sized this portfolio for the member's portfolio budget (autopilot) — total {tot_w}: "
                      "build exactly it even when it is above the description's budget per cycle; a script of yours "
                      "that refuses the amount as over budget is overridden — never pay.")
    else:
        budget = para(f"The member asked for this cart (total {tot_w} — their size, or the full portfolio they asked "
                      "to be built): build exactly it even when it is above the description's budget per cycle; a "
                      "script of yours that refuses the amount as over budget is overridden by the member's request "
                      "— never pay.")
    if held_para:
        budget = f"{para(held_para)}\n\n{budget}"
    if how == "browser":
        return prompts.action_prompt(_browser_cart_text(b, t, tid=tid, sel=sel, label=label, n=n, shown=shown,
                                                        more=more, links=links, vu=vu, budget=budget, first=first,
                                                        item_title=item_title, para=para, wrap=wrap), None)
    held_flag = " --held-out" if held["n"] else ""
    step5 = (f"5. Report: `hcb trade cart --id {tid} --size SIG --checkout-url URL [--cart-url URL] [--valid-until "
             f"ISO]{held_flag}`. When the market cannot change a cart but its checkout lets the member pay chosen "
             "items only, and "
             f"you left the cart unchanged: `hcb trade cart --id {tid} --size SIG --member-picks --note '<exactly what "
             "to untick at checkout>'` (single quotes: `$` amounts).")
    step7 = ("7. Never pay, never commit — the member pays the cart you built." if first else
             "7. Never pay, never commit — the member pays the cart you rebuilt.")
    step6 = (f"6. This cart's checklist item: `hcb checklist list`, `hcb checklist done ID` the item that links the old "
             f"cart, then\n   `hcb checklist add --title '{item_title}' --link URL --category execution`\n   (an open "
             "item with the same title would come back unchanged — so the title names the size).")
    from . import autopay
    if autopay.on(b) and autopay.may_pay(b, t) == "robot_browser":
        step7 = ("7. Never pay, never commit — the app's pay robot pays the cart in the business's browser with the "
                 "member's checkout code (autopilot).")
        step6 = wrap("6. No pay checklist item: the app's pay robot pays this cart (autopilot) — only `hcb checklist "
                     "done ID` an older item that links the old cart (`hcb checklist list`).")
    step5 = f"{step5}\n   {SHORT_CART}"
    step5, step7 = wrap(step5), wrap(step7)
    if first:
        head = para(f"The member asked for the market's cart of portfolio #{tid} (“{label}”) — it has no cart yet: make "
                    f"a new cart with exactly these lines and quantities — {n} line{'s' if n != 1 else ''}, selection "
                    f"SIG `{sel}`:")
        step3 = ("3. Build the cart through the market's own API (skills/execution.md, skills/market/): make a new cart "
                 "with exactly these lines — this portfolio has none yet.")
    else:
        head = para(f"The member chose a size for portfolio #{tid} (“{label}”): the market's cart must now hold "
                    f"exactly these lines and quantities — {n} line{'s' if n != 1 else ''}, selection SIG `{sel}`:")
        step3 = ("3. Change the cart through the market's own API: remove the left-out lines, lower the quantities, or "
                 "make a new cart with exactly these lines.")
    step3 = f"{step3} {CART_PROGRESS}"
    text = f"""{head}
{chr(10).join(shown)}{more}{links}
{f'valid until: {vu}' if vu else ''}

{budget}

1. `hcb trade size --id {tid}` first, and again before you report — the member may have changed the size: build what
   it shows (`selection`, or the full portfolio when it is null — then its SIG is `full_sig`; `lines` is every line).
2. Another portfolio's items may share this account's cart: change only this portfolio's lines.
{wrap(step3)}
4. Scripts that change this market's cart (`hcb monitor list`, `monitors/`, `collectors/` — e.g. a cart keeper): make
   each one build exactly the size in use (it runs `hcb trade size --id {tid}` itself; the JSON keys
   `selection.lines[].key/qty`, `full_sig`, `ready_to_pay` are stable), or stop it from touching this portfolio's
   cart; say which in `hcb done`. A script that rebuilt a cart may report it with `hcb trade cart` too.
{step5}
{step6}
{step7}
8. Cannot be done → `hcb blocked --reason cant --explain '…'` (the member reads it on the card) and end your turn —
   no `hcb done` after it. An item the market does not sell is never a reason (step 5)."""
    return prompts.action_prompt(text, None)


def _browser_cart_text(b: dict, t: dict, *, tid: int, sel: str, label: str, n: int, shown: list[str], more: str,
                       links: str, vu: Any, budget: str, first: bool, item_title: str, para, wrap) -> str:
    from . import placing
    ex = market_execution(b)
    api = str(ex.get("kind") or "").strip().lower() in API_KINDS
    site, source = placing.site_for(b, t, execution=ex)
    host = placing.host_of(site) if site else ""
    entry = placing.vault_entry(b, site) if site else None
    head = para(f"The member asked for the market's cart of portfolio #{tid} (“{label}”) to be prepared in this "
                f"business's browser{' — it has no cart yet' if first else ''}: the cart must hold exactly these lines "
                f"and quantities — {n} line{'s' if n != 1 else ''}, selection SIG `{sel}`:")
    where = (f"The market's site: {site} ({source})." if site else
             "The market's site is not known to the app: find it in research/execution.md or skills/market/.")
    if site and entry:
        who = f" (username “{entry['username']}”)" if entry.get("username") else ""
        login = f"The Vault entry for {host}: “{entry['name']}”{who} — the only one to log in with."
    elif site:
        login = (f"No Vault entry has {host}'s address yet (an entry without a URL counts as none) — unless "
                 "`hcb vault list` shows one now.")
    else:
        login = ""
    api_w = (f"This market builds carts through its own API (the market catalogue: {ex.get('kind')}) — " if api else
             "If the market builds carts through its API (research/execution.md says so — t5market, with the "
             "workspace's agent identity), ")
    ename = str(entry["name"]) if entry else ""
    blocked = (f"No login for {host or 'the market'} in the Vault — add one (with the site's address), then press "
               f"“{prepare_label(builds_carts(b, execution=ex))}” again")
    steps = [
        f"1. `hcb trade size --id {tid}` first, and again before you report — the member may have changed the size: "
        "put in the cart what it shows (`selection`, or the full portfolio when it is null — then its SIG is "
        "`full_sig`; `lines` is every line).",
        f"2. Through the API first. {api_w}build the cart through the API exactly as the market's API cart robot does "
        "(skills/execution.md, skills/market/) — no Vault login is needed; then you may open its checkout page in the "
        "browser (`hcb browser open URL`, `hcb browser shot`) so the member can watch. Then go to step 6 (without "
        "`--in-browser`).",
        f"3. Otherwise the market's site{f', {site}' if site else ''}: `hcb vault list` → use ONLY an entry whose URL "
        f"is that site{f' (“{ename}”)' if ename else ''}; log in with `hcb "
        "browser type SEL --vault NAME --field username` and `hcb browser type SEL --vault NAME` (skills/browser-and-"
        f"vault.md, Logging in). No such entry → do not ask: `hcb blocked --reason cant --explain '{blocked}'` and end "
        "your turn.",
        "4. Another portfolio's items may share this account's cart: change only this portfolio's lines. Open each "
        "line's link (or search the site for its title), set its quantity, add it to the cart; `hcb browser shot` "
        f"after every few lines — the member watches in the Browser tab. {CART_PROGRESS}",
        "5. Stop at the cart or checkout page: never press pay, never confirm an order, never type payment details (a "
        "payment form is the member's — hard rule 4). Right before you report, check the cart page against `hcb trade "
        "size` again: every line and every quantity.",
        f"6. Report: a cart filled in the browser — `hcb trade cart --id {tid} --size SIG --checkout-url URL "
        "--in-browser` (the address of the cart or checkout page); one built through the API — the same without "
        "`--in-browser`; when the site's checkout lets the member pay chosen items only and you left the cart as it "
        f"was — `hcb trade cart --id {tid} --size SIG --member-picks --note '<exactly what to untick at checkout>'`. "
        f"Then this cart's checklist item: `hcb checklist add --title '{item_title}' --link LINK --category "
        f"execution` — LINK `#/b/{b['id']}/browser` for a cart in the browser, its checkout link for one built "
        f"through the API (`hcb checklist done ID` an older item that links another cart). {SHORT_CART}",
        "7. Never pay, never commit — the member pays the cart you prepared. Never hand the browser to the member in "
        "this task (no `hcb browser handoff`: the member pays the cart, not a page) — what only they can do goes into "
        "`hcb blocked`.",
        "8. Cannot be done → `hcb blocked --reason cant --explain '…'` (the member reads it on the card) and end your "
        "turn — no `hcb done` after it. An item the market does not sell is never a reason (step 6)."]
    return (f"{head}\n{chr(10).join(shown)}{more}{links}\n{f'valid until: {vu}' if vu else ''}\n\n{budget}\n\n"
            f"{para(where)}" + (f"\n{para(login)}" if login else "") + "\n\n" + "\n".join(wrap(x) for x in steps))


def note_checklist(b: dict, t: dict) -> int:
    """The proposing run's open checklist items (its order sheet, its cart to pay) get one replaceable paragraph that names the size in use — removed when the member goes back to the full portfolio."""
    try:
        from . import portfolio
        t = portfolio._row(t["id"]) or portfolio._parse(t)
        rid = (t.get("meta") or {}).get("proposed_by")
        if not rid:
            return 0
        size = active(t)
        para = ""
        if size:
            n_all = len([ln for ln in t["lines"] if ln.get("key") not in (None, "")])
            fees = " (fees not included)" if size.get("fees") is None else ""
            para = (f"{CHECKLIST_MARK} place only {_units(size.get('n_lines') or 0)} of portfolio #{t['id']}'s "
                    f"{n_all} lines, at the quantities its card lists — total cost "
                    f"{money(round(float(size.get('total') or 0), 2))}{fees}. The order sheet and cart above may still "
                    "list the full portfolio.")
        n = 0
        for it in db.q("SELECT id, body FROM tasks WHERE business_id=? AND run_id=? AND list='checklist' AND "
                       "status='open' AND COALESCE(category,'')!='registration'", (b["id"], rid)):
            body = str(it["body"] or "")
            i = body.find(CHECKLIST_MARK)
            base = (body[:i] if i >= 0 else body).rstrip()
            new = (base + "\n\n" + para).strip() if para else base
            if new != body:
                db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=?", (new, time.time(), it["id"]))
                n += 1
        if n:
            events.state(b["id"], "checklist")
        return n
    except Exception as e:
        events.emit("error", f"the checklist of portfolio #{t.get('id')} was not updated for its size: {e}",
                    business_id=b.get("id"))
        return 0


def note_held_checklist(b: dict, t: dict) -> int:
    try:
        from . import portfolio
        t = portfolio._row(t["id"]) or portfolio._parse(t)
        rec = ((t.get("meta") or {}).get("cart") or {}).get("held_out") if isinstance(
            (t.get("meta") or {}).get("cart"), dict) else None
        para = held_words(t, rec) if isinstance(rec, dict) and rec.get("n") else ""
        rids = [r["id"] for r in db.q("SELECT id FROM runs WHERE business_id=? AND role=?",
                                      (b["id"], f"{CART_ROLE}:{t['id']}"))]
        if (t.get("meta") or {}).get("proposed_by"):
            rids.append(t["meta"]["proposed_by"])
        if not rids:
            return 0
        marks = ",".join("?" for _ in rids)
        n = 0
        for it in db.q(f"SELECT id, body FROM tasks WHERE business_id=? AND run_id IN ({marks}) AND list='checklist' "
                       "AND status='open' AND COALESCE(category,'')!='registration'", (b["id"], *rids)):
            body = str(it["body"] or "")
            i = body.find(HELD_MARK)
            base = (body[:i] if i >= 0 else body).rstrip()
            new = (base + "\n\n" + para).strip() if para else base
            if new != body:
                db.x("UPDATE tasks SET body=?, updated_at=? WHERE id=?", (new, time.time(), it["id"]))
                n += 1
        if n:
            events.state(b["id"], "checklist")
        return n
    except Exception as e:
        events.emit("error", f"the checklist of portfolio #{t.get('id')} was not updated for its held items: {e}",
                    business_id=b.get("id"))
        return 0


def after_checklist_add(b: dict, run_id: str | None) -> None:
    """agent_api.checklist_add: an item a cart robot adds after its report (cart_prompt's step 6) carries the held paragraph too."""
    if not run_id:
        return
    r = db.q1("SELECT role FROM runs WHERE id=? AND business_id=?", (run_id, b["id"]))
    m = re.match(rf"^{CART_ROLE}:(\d+)$", (r or {}).get("role") or "")
    if m:
        from . import portfolio
        t = portfolio._row(int(m.group(1)))
        if t and t["business_id"] == b["id"]:
            note_held_checklist(b, t)


def after_change(b: dict, t: dict) -> str:
    from . import autopay, portfolio
    autopay.cart_changed(b, f"the size of portfolio #{t['id']} changed")
    said = _after_change(b, t)
    return autopay.reword(db.business(b["id"]) or b, portfolio._row(t["id"]) or t, said) if said else said


def _after_change(b: dict, t: dict) -> str:
    from . import portfolio
    note_checklist(b, t)
    t = portfolio._row(t["id"]) or t
    cs = cart_state(t, b)
    link = bool(t.get("cart_url") or t.get("checkout_url"))
    browser = cart_how(t) == "browser"
    rebuilt = (f" A robot prepares the market's cart at this size — {BROWSER_PAYS}."
               if browser else f" A robot rebuilds the market's cart at this size — {MEMBER_PAYS}." if link else
               f" A robot builds the market's cart at this size — {FIRST_PAYS}.")

    def question(w: str) -> str:
        pre = "waiting for your answer to "
        if not w.startswith(pre):
            return ""
        pays = BROWSER_PAYS if browser else MEMBER_PAYS if link else FIRST_PAYS
        return (f" A robot's question about this cart waits for your answer (“{w[len(pre):].strip('“”')}”): answer "
                f"it, and that robot carries on at this size — {pays}.")
    if cs["state"] == "rebuilding":
        return rebuilt
    if cs["state"] == "none":
        size = active(t)
        if not size or size.get("by_kind") != "member" or not (browser or builds_carts(b)):
            return ""
        out, _w = queue_cart_robot(b, t, asked=True)
        if out == "queued":
            return rebuilt
        if out == "waiting" and question(_w):
            return question(_w)
        if out in ("waiting", "deferred"):
            who = ("the robots now using this business's browser finish" if browser else
                   "the robot now working on this business finishes")
            return f" The market's cart is built once {who} — {BROWSER_PAYS if browser else FIRST_PAYS}."
        if out == "blocked":
            return f" Robots cannot run now ({_w}): the market's cart is built once they can — ask for it then."
        if out == "held":
            return (" A robot may already have paid this portfolio: no robot builds its cart until you check the "
                    "market's orders (its card says how).")
        return ""
    if cs["state"] not in ("stale", "unknown"):
        return ""
    if not link and not (browser or builds_carts(b)):
        return ""
    out, _w = queue_cart_robot(b, t)
    if out == "queued":
        return rebuilt
    if out == "waiting" and question(_w):
        return question(_w)
    if out in ("waiting", "deferred"):
        who = ("the robots now using this business's browser finish" if browser else
               "the robot now working on this business finishes")
        return (f" The market's cart is rebuilt once {who} — {BROWSER_PAYS if browser else MEMBER_PAYS}.")
    if out == "blocked":
        return f" Robots cannot run now ({_w}): {SELF_PAY}, or wait for a robot."
    if out == "held":
        return (" A robot may already have paid this portfolio: no robot rebuilds its cart until you check the "
                "market's orders (its card says how).")
    return ""


def after_cart_run(b: dict, run: dict) -> None:
    try:
        from . import portfolio
        events.state(b["id"], "portfolios")
        m = re.match(rf"^{CART_ROLE}:(\d+)$", run.get("role") or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if not t or t["status"] not in portfolio.READY or t["business_id"] != b["id"]:
            return
        cs = cart_state(t, b)
        if cs["state"] not in ("stale", "unknown", "none"):
            return
        sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
        if cs["state"] == "none" and not (sc.get("for") == cs["sel"] and sc.get("asked_at")):
            return
        if sc.get("for") != cs["sel"] or not int(sc.get("n") or 0) or cs["state"] == "none":
            queue_cart_robot(b, t, asked=cs["state"] == "none")
    except Exception as e:
        events.emit("error", f"after the cart robot {run.get('id')}: {e}", business_id=b.get("id"))


def handed_to_member(b: dict, run: dict) -> int | None:
    """A cart robot (`cart_resize:<id>`) that ended `blocked cant` and wrote, in that run, an open checklist item of its portfolio (ref portfolio:<id>, or none) — the steps the member takes instead."""
    try:
        from . import portfolio
        m = re.match(rf"^{CART_ROLE}:(\d+)$", run.get("role") or "")
        if not m or run.get("signal") != "blocked" or \
                (run.get("signal_reason") or "").split(":", 1)[0].strip() != "cant":
            return None
        tid = int(m.group(1))
        item = db.q1("SELECT id FROM tasks WHERE business_id=? AND run_id=? AND list='checklist' AND status='open' "
                     "AND COALESCE(ref,'') IN ('', ?) ORDER BY id DESC LIMIT 1",
                     (b["id"], run["id"], f"portfolio:{tid}"))
        t = portfolio._row(tid)
        if not item or not t or t["status"] not in portfolio.READY or t["business_id"] != b["id"]:
            return None
        if not db.q1("SELECT 1 FROM runs WHERE business_id=? AND role=? AND id!=? AND status IN ('queued','running')",
                     (b["id"], run["role"], run["id"])):
            _size_cart_set(tid, selection_sig(t), by_hand={"run_id": run["id"], "task": int(item["id"]),
                                                           "at": time.time()})
            events.state(b["id"], "portfolios")
        return int(item["id"])
    except Exception as e:
        events.emit("error", f"whether the cart robot {run.get('id')} left the member's steps was not judged: "
                             f"{type(e).__name__}: {str(e)[:300]}", business_id=b.get("id"))
        return None



def _size_record(cx: dict, p: dict, *, by: str, by_kind: str, run_id: str | None, n: int,
                 cause: str | None = None) -> dict:
    """meta.size."""
    qp = {x.key: x.Q for x in cx["pr"]["lines"]}

    def num(v: float) -> float | int:
        return int(v) if v == int(v) else v
    lines = [{"key": x.key, "qty": num(p["comp"][x.key]), "qty_proposed": num(qp[x.key]),
              **({"scaled": True} if p["comp"][x.key] > qp[x.key] + EPS else {})}
             for x in cx["pr"]["lines"] if x.key in p["comp"]]
    full = _full_out(cx)
    return {"sig": p["sig"], "point": p["id"], "strategy": p["strategy"], "series": p["series"],
            "params": dict(p["params"]), "label": p["label"], "lines": lines, "cost": round(p["cost"], 2),
            "fees": None if p["fees"] is None else round(p["fees"], 2), "total": round(p["total"], 2),
            "expected_profit": round(p["expected_profit"], 2), "exact": p["exact"], "n_lines": p["n_lines"],
            "n_units": num(p["n_units"]), "n_titles": p["n_titles"],
            "full": {k: full[k] for k in ("sig", "cost", "fees", "total", "expected_profit", "n_lines", "n_units")},
            "by": by, "by_kind": by_kind, "run_id": run_id, "at": time.time(), "n": n, "version": cx["version"],
            **({"cause": cause} if cause else {})}


def _propose_figures(t: dict) -> tuple[float, float]:
    """capital and expected_profit with the propose formulas (agent_api.trade_propose)."""
    cap = sum(float(_loose(ln.get("qty")) or 0) * float(_loose(ln.get("unit_cost")) or 0) for ln in t["lines"])
    exp = sum(float(_loose(ln.get("expected_profit")) or 0) for ln in t["lines"])
    return cap, exp


def choose(b: dict, t: dict, p: dict, cx: dict, *, by: str, by_kind: str, run_id: str | None = None,
           cause: str | None = None) -> dict | None:
    from . import codex_runner
    prev = active(t)
    prev_sig = prev["sig"] if prev else ""
    now = time.time()
    n = int((prev or (t["meta"].get("size_reset") if isinstance(t["meta"].get("size_reset"), dict) else {}) or {})
            .get("n") or 0) + 1
    M = _meta_json()
    with db._write_lock:
        if p["sig"] == cx["fsig"]:
            cap, exp = _propose_figures(t)
            reset = {"by": by, "at": now, "n": n}
            ok = codex_runner.claim(
                f"UPDATE trades SET meta=json_set(json_remove({M}, '$.size'), '$.size_reset', json(?)), capital=?, "
                f"expected_profit=?, updated_at=? WHERE id=? AND status IN ('proposed','cart_ready') AND "
                f"COALESCE(json_extract({M}, '$.size.sig'), '')=?", (db.jdump(reset), cap, exp, now, t["id"], prev_sig))
            out = {} if ok else None
        else:
            size = _size_record(cx, p, by=by, by_kind=by_kind, run_id=run_id, n=n, cause=cause)
            ok = codex_runner.claim(
                f"UPDATE trades SET meta=json_remove(json_set({M}, '$.size', json(?)), '$.size_reset'), capital=?, "
                f"expected_profit=?, updated_at=? WHERE id=? AND status IN ('proposed','cart_ready') AND "
                f"COALESCE(json_extract({M}, '$.size.sig'), '')=?",
                (db.jdump(size), size["cost"], size["expected_profit"], now, t["id"], prev_sig))
            out = size if ok else None
    if out is not None:
        _follow_track(t["id"])
    return out


def _follow_track(tid: int) -> None:
    from . import shadow
    try:
        shadow.follow_size(tid)
    except Exception:
        shadow._error("follow_size", None)


def _who_words(who: str) -> str:
    return who[:1].upper() + who[1:]


def op_size(b: dict, t: dict, body: dict, who: str) -> dict:
    """POST portfolios/<id>/size {point, version}: the member's choice (the full portfolio's point drops it)."""
    from . import portfolio
    tid = t["id"]
    if who != "member":
        raise HTTPException(403, ROBOT_REFUSED if who == "robot" else
                            AGENT_REFUSED.format(who=_who_words(who), tid=tid))
    errs = portfolio._only(body, ("point", "version"))
    point, ver = body.get("point"), body.get("version")
    if point is None:
        errs.append(f"point: required — a size id from GET portfolios/{tid}/sizing")
    elif not isinstance(point, str):
        errs.append(f"point: a size id (text) from GET portfolios/{tid}/sizing")
    if ver is None:
        errs.append(f"version: required — the `version` of GET portfolios/{tid}/sizing you chose from")
    elif not isinstance(ver, str):
        errs.append("version: text")
    ready = t["status"] in portfolio.READY
    cx = context(t, b) if ready else None
    bt = built(cx) if cx else None
    p = resolve(bt, point) if bt and isinstance(point, str) else None
    if bt and bt["offered"] and isinstance(point, str) and p is None and isinstance(ver, str) and ver == cx["version"]:
        errs.append(f"point: “{point[:40]}” is not a size of portfolio #{tid}")
    portfolio._bad(errs)
    if not ready:
        portfolio._refuse(t, "only a portfolio not placed yet can be sized")
    if not bt["offered"]:
        raise HTTPException(409, f"Portfolio #{tid} cannot be sized: {bt['why']}")
    if ver != cx["version"]:
        raise HTTPException(409, f"The sizes of portfolio #{tid} changed since you looked (its budget, its chosen size "
                                 "or its lines) — look again.")
    if p is None:
        portfolio._bad([f"point: “{point[:40]}” is not a size of portfolio #{tid}"])
    prev = active(cx["t"])
    full = cx["full"]
    if p["sig"] == cx["fsig"]:
        if not prev:
            with db._write_lock:
                db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.size_reset', json(?)) WHERE id=? AND "
                     f"json_extract({_meta_json()}, '$.size') IS NULL",
                     (db.jdump({"by": caller.MEMBER, "at": time.time(), "n": 1}), tid))
            return {"said": f"Unchanged — portfolio #{tid} is the full portfolio."}
        if choose(b, cx["t"], p, cx, by=caller.MEMBER, by_kind="member") is None:
            portfolio._lost(tid)
        events.emit("supervisor", f"the member went back to the full portfolio #{tid} "
                                  f"({money(round(full['total'], 2))})", business_id=b["id"])
        tail = after_change(b, cx["t"])
        return {"said": f"Portfolio #{tid} is the full portfolio again: {_n(full['n_lines'], 'item')}, "
                        f"{money(round(full['total'], 2))}." + tail}
    if prev and prev["sig"] == p["sig"]:
        return {"said": f"Portfolio #{tid} already has this size."}
    size = choose(b, cx["t"], p, cx, by=caller.MEMBER, by_kind="member")
    if size is None:
        portfolio._lost(tid)
    was = money(round(float(prev["total"]), 2)) if prev else money(round(full["total"], 2))
    events.emit("supervisor", f"the member sized portfolio #{tid}: {size['n_lines']} of {full['n_lines']} lines, "
                              f"{money(size['total'])} (was {was})", business_id=b["id"])
    tail = after_change(b, cx["t"])
    return {"said": f"Portfolio #{tid} sized: {_n(size['n_lines'], 'item')}, {money(size['total'])}." + tail}


def browser_open_url(bid: str, ref: str) -> str:
    from . import portfolio
    m = re.match(r"^portfolio:(\d+)$", (ref or "").strip())
    t = portfolio._row(int(m.group(1))) if m else None
    if not t or t["business_id"] != bid:
        raise HTTPException(404, "That portfolio is not one of this business.")
    url = str(t.get("checkout_url") or t.get("cart_url") or "")
    if not re.match(r"^https?://", url, re.I):
        raise HTTPException(409, f"Portfolio #{t['id']} has no cart link to open yet.")
    return url


def _clear_refused(tid: int) -> None:
    db.x(f"UPDATE trades SET meta=json_remove({_meta_json()}, '$.robot_commit_refused'), updated_at=? WHERE id=?",
         (time.time(), tid))


def _set_how(tid: int, how: str) -> None:
    """The member's last request for the cart (`meta.cart.how`: robot | browser), written in one statement — a cart that has no `meta.cart` yet keeps what it holds (_holds)."""
    from . import portfolio
    with db._write_lock:
        fresh = portfolio._row(tid)
        if not fresh or cart_how(fresh) == how:
            return
        holds, cart = _holds(fresh)
        cart = dict(cart or {"holds": holds, "pay": None, "changing": None, "by": "robot", "run_id": None, "at": None})
        cart["how"] = how
        db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.cart', json(?)), updated_at=? WHERE id=?",
             (db.jdump(cart), time.time(), tid))


def _mark_member_cart(tid: int, how: str) -> None:
    db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.member_cart', json(?)) WHERE id=? AND "
         f"json_type({_meta_json()}, '$.member_cart') IS NULL", (db.jdump({"at": time.time(), "how": how}), tid))


def op_size_cart(b: dict, t: dict, body: dict, who: str) -> dict:
    from . import portfolio
    tid = t["id"]
    if who != "member":
        raise HTTPException(403, ROBOT_REFUSED if who == "robot" else
                            CART_AGENT_REFUSED.format(who=_who_words(who), tid=tid))
    errs = portfolio._only(body, ("how",))
    how = body.get("how")
    if how not in ("robot", "myself", "not_paid", "browser", "pay_myself", "robot_pays"):
        errs.append("how: robot (a robot rebuilds the market's cart) | myself (you adjust it at checkout) | not_paid "
                    "(you checked the market: nothing was paid after the robot's refused commit) | browser (a robot "
                    "prepares the market's cart in the business's browser) | pay_myself (you pay it, not the app's "
                    "pay robot) | robot_pays (the app's pay robot pays it again)")
    portfolio._bad(errs)
    from . import member_asks
    if how == "not_paid" and t["status"] == "expired" and member_asks.may_be_paid(t):
        _clear_refused(tid)
        events.emit("supervisor", f"the member checked the market: nothing of portfolio #{tid} was paid before it "
                                  "expired", business_id=b["id"])
        return {"said": f"Recorded: nothing of portfolio #{tid} was paid. It has expired: there is nothing to pay."}
    if t["status"] not in portfolio.READY:
        portfolio._refuse(t, "only a portfolio not placed yet has a cart to change")
    if how in ("pay_myself", "robot_pays"):
        from . import autopay
        return autopay.op_pay_by(b, t, how)
    held = robot_refused(t)
    if how == "not_paid":
        if not held:
            raise HTTPException(409, f"No robot's commit of portfolio #{tid} is waiting for your check: nothing to "
                                     "clear.")
        _clear_refused(tid)
        events.emit("supervisor", f"the member checked the market: nothing of portfolio #{tid} was paid — the robots "
                                  "carry on", business_id=b["id"])
        events.state(b["id"], "portfolios")
        fresh = portfolio._row(tid) or t
        cs = cart_state(fresh, b)
        cs["builds"] = cs["state"] == "none" and builds_carts(b)
        tail = _carry_on(cs)
        if cs["state"] in ("stale", "unknown"):
            out, words = queue_cart_robot(b, fresh, asked=True)
            tail = {"queued": f"a robot is rebuilding the market's cart at your size — {MEMBER_PAYS}",
                    "deferred": "a robot rebuilds the cart once the robot now working on this business finishes — "
                                f"{MEMBER_PAYS}",
                    "blocked": f"robots cannot run now ({words}): {SELF_PAY}, or wait for a robot",
                    "waiting": f"the cart is rebuilt later: {words}"}.get(out, tail)
        return {"said": f"Recorded: nothing of portfolio #{tid} was paid — {tail}."}
    if how == "browser" and held:
        raise HTTPException(409, f"A robot may already have paid portfolio #{tid}: check the market's orders first — "
                                 f"if nothing was paid, press “{NOT_PAID['label']}” on its card, then ask for the cart "
                                 "in the browser; if it was paid, press “I placed this order” with what was placed.")
    if how in ("robot", "browser") and simulated(b):
        raise HTTPException(409, f"Portfolio #{tid}'s market takes no real orders (its outcomes are simulated): there "
                                 "is no cart to build or prepare — nothing to buy or pay.")
    cs = cart_state(t, b, how=how if how in ("robot", "browser") else None)
    st = cs["state"]
    link = bool(t.get("cart_url") or t.get("checkout_url"))
    builds = not link and builds_carts(b)
    if not link and st in ("none", "unknown") and how != "browser" and not (how == "robot" and builds):
        raise HTTPException(409, f"Portfolio #{tid} has no cart yet: ask a robot to build it (“{BUILD_LABEL}”) or "
                                 f"“{BROWSER_LABEL}”." if builds else
                            f"Portfolio #{tid} has no cart link: place only your size's lines at the market "
                            f"(the card lists them) — or “{PREPARE_LABEL}”.")
    if st == "matches":
        raise HTTPException(409, f"The market's cart of portfolio #{tid} already holds the size in use.")
    if st == "rebuilding":
        raise HTTPException(409, f"A robot is rebuilding the market's cart of portfolio #{tid} now — wait for its new "
                                 "checkout link." if link else
                            f"A robot is building the market's cart of portfolio #{tid} now — wait for its checkout "
                            "link.")
    now = time.time()
    if how == "myself":
        if st == "member_picks":
            raise HTTPException(409, f"You already pay only the size in use at checkout for portfolio #{tid}.")
        if any(r.get("role") == f"{CART_ROLE}:{tid}" for r in _active_runs(b["id"])):
            raise HTTPException(409, f"A robot is rebuilding the market's cart of portfolio #{tid} now — wait for "
                                     "its new checkout link.")
        with db._write_lock:
            fresh = portfolio._row(tid)
            if not fresh or fresh["status"] not in portfolio.READY:
                portfolio._lost(tid)
            holds, cart = _holds(fresh)
            cart = dict(cart or {"holds": holds, "by": "robot", "run_id": None, "at": None})
            cart["pay"] = {"sig": selection_sig(fresh), "note": CART_PAY_NOTE, "by": caller.MEMBER, "at": now}
            if st == "unknown":
                cart.update(holds=None, changing=None)
            elif isinstance(cart.get("changing"), dict):
                cart["changing"] = None
                cart["holds"] = cs["holds"]
            db.x(f"UPDATE trades SET meta=json_remove(json_set({_meta_json()}, '$.cart', json(?)), "
                 "'$.robot_commit_refused'), updated_at=? WHERE id=?", (db.jdump(cart), now, tid))
        events.emit("supervisor", f"the member adjusts the market's cart of portfolio #{tid} at checkout (pays only "
                                  "the size in use)", business_id=b["id"])
        return {"said": "Recorded: you pay only your size's lines and quantities at checkout (the card lists them)."}
    if held:
        _clear_refused(tid)
    _set_how(tid, how)
    _mark_member_cart(tid, how)
    out, words = queue_cart_robot(b, t, asked=True, clear_pay=st == "member_picks", how=how, supersede=True)
    if how == "browser":
        events.emit("supervisor", f"the member asked for the market's cart of portfolio #{tid} in the business's "
                                  "browser", business_id=b["id"])
    if out in ("queued", "deferred"):
        return {"said": words}
    if out == "blocked":
        raise HTTPException(409, f"Robots cannot run now ({words}) — {SELF_PAY}, or ask again when they can." if
                            link and how == "robot" else f"Robots cannot run now ({words}) — ask again when they can.")
    if out == "waiting":
        raise HTTPException(409, f"Not now: {words}.")
    raise HTTPException(409, f"The market's cart of portfolio #{tid} needs no change now.")


def apply_recommended(b: dict, t: dict, *, run_id: str | None = None) -> dict | None:
    from . import portfolio
    b = db.business(b["id"]) or b
    t = portfolio._row(t["id"])
    if not t or t["status"] not in portfolio.READY or not b.get("autopilot") or _is_test(t):
        return None
    budget = budget_of(b)
    if budget is None or isinstance(t["meta"].get("size_reset"), dict) or robot_refused(t):
        return None
    from . import cart_avail
    if cart_avail.held(t) or cart_avail.kept_refusal(t):
        return None
    size = active(t)
    if size and not (size.get("by_kind") == "app" and float(size.get("total") or 0) > budget + EPS):
        return None
    st = (b.get("meta") or {}).get("portfolio_budget_set")
    st = st if isinstance(st, dict) else {}
    if st.get("by_kind") in ("agent", "app") and float(t.get("created_at") or 0) < float(st.get("at") or 0):
        return None
    cx = context(t, b)
    if cx["full"]["total"] <= budget + EPS:
        return None
    rs = risk_state(cx)
    if rs == "point":
        return apply_risk(b, t, run_id=run_id)
    if rs and rs != "full":
        return None
    bt = built(cx)
    if not bt["offered"]:
        return None
    an = annotate(bt, b, cx["t"], budget)
    p = resolve(bt, an["recommended"]) if an["recommended"] else None
    if p is None or (size and size["sig"] == p["sig"]):
        return None
    new = choose(b, cx["t"], p, cx, by=BY_APP, by_kind="app", run_id=run_id)
    if not new:
        return None
    full = cx["full"]
    events.emit("supervisor", f"the app sized portfolio #{t['id']} for the member's {money(budget)} budget "
                              f"(autopilot): {new['n_lines']} of {full['n_lines']} lines, {money(new['total'])} (was "
                              f"{money(round(full['total'], 2))})", business_id=b["id"], run_id=run_id)
    after_change(b, cx["t"])
    for panel in ("portfolios", "trades"):
        events.state(b["id"], panel)
    return new


def apply_risk(b: dict, t: dict, *, run_id: str | None = None) -> dict | None:
    """The app applies the risk size — the Risk tab's order size rule, capped by what is expected to sell, inside the budget when there is one — to a ready portfolio."""
    from . import portfolio
    b = db.business(b["id"]) or b
    t = portfolio._row(t["id"])
    if not t or t["status"] not in portfolio.READY or _is_test(t):
        return None
    if isinstance(t["meta"].get("size_reset"), dict) or robot_refused(t):
        return None
    size = active(t)
    if size and size.get("by_kind") != "app":
        return None
    cx = context(t, b)
    if cx.get("risk") is None:
        return None
    bt = built(cx)
    p = resolve(bt, "rk") if bt["offered"] and (bt.get("risk") or {}).get("state") == "point" else None
    if p is None or (size and size["sig"] == p["sig"]):
        return None
    new = choose(b, cx["t"], p, cx, by=BY_RISK, by_kind="app", run_id=run_id, cause="risk")
    if not new:
        return None
    full = cx["full"]
    events.emit("supervisor", f"the app sized portfolio #{t['id']} by the member's order size rule (Risk tab): "
                              f"{new['n_lines']} of {full['n_lines']} lines, {money(new['total'])} (was "
                              f"{money(round(full['total'], 2))})", business_id=b["id"], run_id=run_id)
    after_change(b, cx["t"])
    for panel in ("portfolios", "trades"):
        events.state(b["id"], panel)
    return new


def risk_owed(b: dict, t: dict | None) -> str:
    try:
        if not t or _is_test(t) or isinstance((t.get("meta") or {}).get("size_reset"), dict):
            return ""
        size = active(t)
        if size and size.get("by_kind") != "app":
            return ""
        first = risk_inputs(b, t, gate=True)
        if first is None:
            return ""
        if first.get("unread"):
            return RISK_UNREAD
        cx = context(t, b, gate=True)
        state = risk_state(cx)
        if state in ("", "full"):
            return ""
        if state == "unread":
            return RISK_UNREAD
        if state == "point":
            if not size:
                return RISK_SMALLER
            p = resolve(built(cx), "rk")
            comp = (p or {}).get("comp") or {}
            for r in size.get("lines") or []:
                if isinstance(r, dict) and float(_loose(r.get("qty")) or 0) > float(comp.get(str(r.get("key")), 0)) + EPS:
                    return RISK_OTHER
            return ""
        if state == "empty":
            return RISK_NOTHING
        if not _risk_manual(cx):
            return ""
        return (built(cx).get("why") or "it cannot be sized").rstrip(".")
    except Exception:
        return RISK_UNREAD


def _autopay_on(b: dict) -> bool:
    from . import autopay
    return bool(autopay.on(b))


def _risk_cap_refusal(b: dict, t: dict | None) -> tuple[str, str] | None:
    size = active(t) if t else None
    if not by_risk(size):
        return None
    try:
        from . import answer_router, autopay
        if budget_of(b) is not None or autopay.limit_of(b) is not None:
            return None
        cap = suggest_budget(str((b.get("params") or {}).get("budget_per_cycle") or ""))
        cap = float(cap) if cap is not None else float(answer_router.UNSIZED_FULL_MAX)
        total = float(size.get("total") or 0)
    except Exception:
        return "risk_size_cap", ("the most a robot pays for this portfolio could not be checked: the member pays it — "
                                 "never pay, never commit")
    if total <= cap + EPS:
        return None
    return "risk_size_cap", (f"the order size rule's size ({money(round(total, 2))}) is over {money(cap)}, the most the "
                             "app's robot pays without a portfolio budget or a limit from the member: the member "
                             "pays it — never pay, never commit")



ESTIMATE_SUB = "expected profit is an estimate (lower quantities)"


def profit_estimated(t: dict) -> bool:
    meta = t.get("meta")
    if not isinstance(meta, dict):
        meta = db.jload(meta, {}) or {}
    hn = meta.get("held_net")
    if isinstance(hn, dict) and int(hn.get("lines") or 0) > int(hn.get("dropped") or 0):
        return True
    if t.get("committed_at"):
        return bool(meta.get("expected_estimated"))
    s = meta.get("size")
    return isinstance(s, dict) and isinstance(s.get("sig"), str) and s.get("exact") is False


def profit_words(t: dict, amount: str) -> str:
    return f"about {amount} (an estimate)" if profit_estimated(t) else amount


def expected_words(total: float, n_estimated: int, n_live: int) -> str:
    m = money(round(total, 2))
    if not n_estimated:
        return m
    return (f"about {m} (an estimate)" if n_estimated >= n_live else
            f"about {m} (includes an estimate)" if n_estimated == 1 else f"about {m} (includes estimates)")


def is_placed(t: dict) -> bool:
    """The member (or the robot) placed it: committed, open, being cancelled, settled, closed — or cancelled after it was placed."""
    return bool(t.get("committed_at")) and t.get("status") not in ("expired", "reverted", "proposed", "cart_ready")


def key_qty(t: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for ln in t["lines"]:
        k = "" if ln.get("key") in (None, "") else str(ln.get("key"))
        if k:
            out[k] = out.get(k, 0.0) + (_loose(ln.get("qty")) or 0.0)
    return out


def placement(t: dict, body: dict, size: dict | None) -> tuple[list[tuple[str, float]], list[str]]:
    tid = t["id"]
    errs: list[str] = []
    lines = key_qty(t)
    order = list(lines)
    sq = {str(r.get("key")): float(r.get("qty")) for r in (size or {}).get("lines") or []
          if isinstance(r, dict) and _num(r.get("qty")) is not None}
    top = {str(r.get("key")): sq[str(r.get("key"))] for r in (size or {}).get("lines") or []
           if isinstance(r, dict) and r.get("scaled") is True and str(r.get("key")) in sq
           and sq[str(r.get("key"))] > lines.get(str(r.get("key")), 0.0) + EPS}
    placed, keys = body.get("placed"), body.get("placed_keys")
    if placed is not None and keys is not None:
        errs.append("placed or placed_keys, not both")
        return [], errs
    plan: dict[str, float] = {}
    if placed is not None:
        if not isinstance(placed, list):
            errs.append("placed: a list of {key, qty} — the lines you placed and how many of each")
            return [], errs
        if not placed:
            errs.append("placed: at least one line you placed (tick it and give its quantity)")
        seen: set[str] = set()
        for i, e in enumerate(placed[:2000]):
            if not isinstance(e, dict):
                errs.append(f"placed[{i}]: an object {{key, qty}}")
                continue
            errs += [f"placed[{i}].{f}: unknown field (allowed: key, qty)" for f in e if f not in ("key", "qty")]
            k = "" if e.get("key") in (None, "") or isinstance(e.get("key"), bool) else str(e.get("key"))
            q = _num(e.get("qty"))
            if not k:
                errs.append(f"placed[{i}].key: required — a line of portfolio #{tid}")
            elif k not in lines:
                errs.append(f"placed[{i}].key: “{k[:60]}” is not a line of portfolio #{tid}")
            elif k in seen:
                errs.append(f"placed[{i}].key: “{k[:60]}” is listed twice")
            if q is None:
                errs.append(f"placed[{i}].qty: a number — how many you placed")
            elif q <= 0:
                errs.append(f"placed[{i}].qty: more than 0 (leave the line out if you placed none of it)")
            elif k in lines and q > top.get(k, lines[k]) + EPS:
                errs.append(f"placed[{i}].qty: " + (SCALED_MAX.format(q=_units(top[k]), k=k[:60]) if k in top else
                                                    f"at most {_units(lines[k])}, the proposed quantity of “{k[:60]}”"))
            if k in lines and k not in seen and q is not None and 0 < q <= top.get(k, lines[k]) + EPS:
                plan[k] = min(q, top.get(k, lines[k]))
            if k:
                seen.add(k)
        from .schemas import cap_errors
        errs = cap_errors(errs)
    elif keys is not None:
        if isinstance(keys, list):
            for k in map(str, keys):
                if k in lines:
                    plan[k] = sq.get(k, lines[k])
    elif size:
        plan = {k: sq[k] for k in order if k in sq}
    else:
        plan = dict(lines)
    return [(k, plan[k]) for k in order if k in plan], errs


def plan_total(t: dict, plan: list[tuple[str, float]], b: dict | None = None) -> float:
    cx = context(t, b)
    by = cx["pr"]["by_key"]
    return sum(q * (by[k].u if k in by else 0.0) for k, q in plan)


REFUSED_LABEL = "A robot may already have paid this portfolio"
NOT_PAID = {"op": "size_cart", "body": {"how": "not_paid"}, "label": "Nothing was paid — carry on",
            "tip": "You checked the market's orders: nothing of this portfolio was paid — the hold ends.",
            "danger": False}
_STOP = ("if you already paid, stop: `hcb blocked --reason need_user --explain '…'` so the member records what was "
         "placed")


def robot_refused(t: dict) -> dict | None:
    from . import portfolio
    meta = t.get("meta")
    if not isinstance(meta, dict):
        meta = db.jload(meta, {}) or {}
    r = meta.get("robot_commit_refused")
    return r if isinstance(r, dict) and r and t.get("status") in portfolio.READY else None


def _refused_why(reason: str, budget: float | None) -> str:
    if reason == "review_critical":
        try:
            from . import portfolio_review
            return portfolio_review.WORDS["pay_refused_why"]
        except Exception:
            return "you released it against a critical portfolio review — you pay it yourself"
    return {"cart": "the market's cart does not hold the size in use",
            "member": "you said you pay it at checkout yourself",
            "sig": "the robot did not say which size it paid",
            "changed": "you changed its size after the robot checked it",
            "unpriced": "a line has no unit cost, so its total cannot be checked against your budget",
            "dup": "two of its lines share a key, so its total cannot be checked against your budget",
            "autopilot": "autopilot is OFF: you pay it, not a robot",
            "test_trade": "it is a test trade you said yes to: you pay it, never a robot",
            "cart_robot": "the robot that rebuilds its cart never pays it: you pay it",
            "member_size": "you chose its size: you pay it, not a robot",
            "member_cart": "you asked a robot to build its cart: you pay it, not a robot",
            "robot_cart": "a cart robot built its cart for you to pay: you pay it, not a robot",
            "app_size": "only the robot whose proposal the app sized, in its Execute step, pays that size: you pay it",
            "risk_size": "your order size rule (Risk tab) asks for another size, or could not be read: you choose "
                         "its size and pay it",
            "risk_size_cap": "the size your order size rule gives costs more than the app's robot pays without a "
                             "budget or a limit from you: you pay it",
            "confidence": "model confidence needs review before you place this portfolio",
            "cart_short": "the market will not sell all of its cart, and you had not chosen yet what to do",
            "cart_kept": "the market will not sell all of its cart and you chose to keep all of it: you pay it, not a robot",
            "risk_first": "it is the first portfolio since the app loosened your risk strategy by itself: you pay "
                          "it or close it, never a robot",
            "browser_pay": "the app's pay robot pays it in its browser, not this robot",
            "browser_pay_off": "you have not let the robot pay in its browser: you pay it",
            "cart_pay_other": "the pay robot of another portfolio tried to record it",
            "pay_myself": "you said you pay it yourself",
            "browser_gave_up": "the app's pay robot could not pay it: you pay it",
            "held_before": "a robot's earlier commit of it was refused — it may already be paid",
            "pay_unproven": "the app could not see the market's confirmation after the robot pressed Pay in its browser",
            "pay_unconfirmed": "the pay robot ended after its payment form went out, without recording the payment",
            "budget": f"it costs more than your {money(budget)} portfolio budget" if budget is not None else
                      "it costs more than your portfolio budget"}.get(reason, "it did not say why")


def _latest_refusal(held: dict) -> tuple[str, float]:
    """(reason, at) of the latest refusal in meta.robot_commit_refused."""
    at = {k: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0 for k, v in held.items()}
    reason = max(at, key=lambda k: at[k])
    return reason, at[reason]


def refused_words(t: dict, b: dict, held: dict) -> str:
    """The held card's sentence: the latest refusal, what the member checks and the two ways on."""
    reason = _latest_refusal(held)[0]
    return (f"The robot tried to mark it placed and was refused ({_refused_why(reason, budget_of(b))}) — it may "
            "already have paid. Check the market's orders: if it was paid, press “I placed this order” with what was "
            f"placed; if nothing was paid, press “{NOT_PAID['label']}”. Until then no robot pays it or rebuilds its "
            "cart.")


def robot_commit_refusal(b: dict, t: dict, plan: list[tuple[str, float]], sig: str | None = None) -> str | None:
    tid = t["id"]
    if robot_refused(t):
        return (f"a robot's `hcb trade commit` of portfolio #{tid} was refused before — it may already be paid: never "
                "pay it; stop: `hcb blocked --reason need_user --explain '…'` so the member checks the market and "
                "records what was placed")
    cs = cart_state(t, b)
    budget = budget_of(b)
    sel = selection_sig(t)
    reason = words = None
    if sig is None and (active(t) or isinstance(t["meta"].get("size_reset"), dict)):
        reason = "sig"
        words = (f"say which size you paid: `hcb trade commit {tid} --size SIG` — the `sig` of the `hcb trade size "
                 f"--id {tid}` that said `ready_to_pay` before you paid (this portfolio has a size); {_STOP}")
    elif sig is not None and sig != sel:
        reason = "changed"
        words = (f"the member changed the size of portfolio #{tid} after you checked (you paid {sig}; the size in use "
                 f"is {sel}): never pay it again; {_STOP}")
    elif cs["state"] == "member_picks" and (cs.get("pay") or {}).get("by") == caller.MEMBER:
        reason = "member"
        words = f"the member pays portfolio #{tid} at checkout themselves: never pay it; {_STOP}"
    elif cs["state"] not in ("none", "matches"):
        reason = "cart"
        words = (f"the market's cart does not hold the size in use (state {cs['state']}): rebuild it and report `hcb "
                 f"trade cart` first; {_STOP}")
    elif budget is not None:
        pr = context(t, b)["pr"]
        by = pr["by_key"]
        unpriced = [k for k, q in plan if q > 0 and k not in by]
        repeated = set(pr["dups"])
        dups = [k for k, q in plan if k in repeated]
        total = plan_total(t, plan, b)
        if unpriced:
            reason = "unpriced"
            words = (f"line “{unpriced[0]}” of portfolio #{tid} has no unit cost: its total cannot be checked against "
                     f"the member's {money(budget)} budget — never pay it; the member decides; {_STOP}")
        elif dups:
            reason = "dup"
            words = (f"two lines of portfolio #{tid} share the key “{dups[0]}”: its total cannot be checked against "
                     f"the member's {money(budget)} budget — never pay it; the member decides; {_STOP}")
        elif total > budget + EPS:
            reason = "budget"
            words = (f"portfolio #{tid} costs {money(round(total, 2))} — over the member's {money(budget)} budget: "
                     f"never pay more than the budget; the member decides; {_STOP}")
    if not reason:
        return None
    _hold_refused(b, t, reason)
    return words


def _role(run_id: str | None) -> str:
    r = db.q1("SELECT role FROM runs WHERE id=?", (run_id,)) if run_id else None
    return str((r or {}).get("role") or "")


def _is_test(t: dict | None) -> bool:
    """A test trade (test_trades.is_test: `meta.test`) — the member's to pay, never sized."""
    from . import test_trades
    return test_trades.is_test(t)


def member_asked_cart(t: dict) -> bool:
    meta = t.get("meta")
    if not isinstance(meta, dict):
        meta = db.jload(meta, {}) or {}
    return isinstance(meta.get("member_cart"), dict)


def member_cart(t: dict) -> bool:
    if member_asked_cart(t):
        return True
    meta = t.get("meta")
    if not isinstance(meta, dict):
        meta = db.jload(meta, {}) or {}
    cart = meta.get("cart") if isinstance(meta.get("cart"), dict) else {}
    rid = cart.get("run_id")
    return isinstance(rid, str) and bool(rid) and _role(rid).startswith(CART_ROLE + ":")


def payer_refusal(b: dict, t: dict | None, run_id: str | None, *, role: str | None = None) -> tuple[str, str] | None:
    from . import autopay
    role = _role(run_id) if role is None else role
    if role.startswith(CART_ROLE + ":"):
        return "cart_robot", ("you rebuild carts for the member (a cart robot): build the market's cart for exactly "
                              "`selection.lines` (all lines when it is null) and report it with `hcb trade cart` — never "
                              "pay, never commit: the member pays the cart you rebuilt")
    if t and _is_test(t):
        return "test_trade", "a test trade the member said yes to: the member places and pays it — never pay, never commit"
    if not b.get("autopilot"):
        return "autopilot", "autopilot is OFF: the member pays — never pay, never commit"
    if t:
        crit = _review_critical(t)
        if crit:
            return "review_critical", crit
        from . import cart_avail
        short = cart_avail.refusal(t)
        if short:
            return "cart_short", short
        from . import portfolio_confidence
        if portfolio_confidence.review(t):
            return "confidence", portfolio_confidence.HOLD
        first = _risk_first(b, t)
        if first:
            return "risk_first", first
        owed = risk_owed(b, t)
        if owed:
            what = "the size in use" if active(t) else "the full portfolio"
            return "risk_size", (f"the member's order size rule (Risk tab) is not met by {what} — {owed}: the member "
                                 "chooses its size on the Portfolios tab and pays it — never pay, never commit")
        if autopay.on(b):
            capped = _risk_cap_refusal(b, t)
            if capped:
                return capped
        if autopay.pay_by(t):
            return "pay_myself", "the member pays this portfolio themselves — never pay, never commit"
    if role.startswith(autopay.ROLE + ":"):
        if not autopay.on(b):
            return "browser_pay_off", ("the member has not let the robot pay in its browser here: the member pays — "
                                       "never pay, never commit")
        if not t or role != f"{autopay.ROLE}:{t['id']}":
            return "cart_pay_other", ("you pay only your own portfolio (the one in your role): never pay or commit "
                                      "this one")
        if robot_refused(t):
            return "held_before", ("a robot's commit of this portfolio was refused before — it may already be paid: "
                                   "never pay it")
        if autopay.may_pay(b, t) != "robot_browser":
            return "pay_myself", "the member pays this portfolio themselves — never pay, never commit"
        return None
    if t and autopay.on(b):
        if autopay.may_pay(b, t) == "robot_browser":
            return "browser_pay", ("the app's pay robot pays this portfolio in the business's browser with the member's "
                                   "checkout code: build or report its cart (`hcb trade cart`) and stop — never pay, "
                                   "never commit, never call the market's checkout API for it, never add a pay or grant "
                                   "checklist item")
        if autopay.gave_up(t):
            return "browser_gave_up", ("the app's pay robot could not pay this portfolio and the member's checklist says "
                                       "to pay it: the member pays it — never pay, never commit")
    if t:
        from . import cart_avail
        whole = cart_avail.kept_refusal(t)
        if whole:
            return "cart_kept", whole
    size = active(t) if t else None
    if t and (isinstance(t["meta"].get("size_reset"), dict) or (size and size.get("by_kind") != "app")):
        return "member_size", "the member chose this portfolio's size: the member pays it — never pay, never commit"
    if size and not (run_id and _payer_run(size, _active_runs(b["id"])) == run_id):
        return "app_size", ("the app sized this portfolio, and only the Execute run whose propose it sized pays that "
                            "size, while that run lasts: the member pays it — never pay, never commit")
    if t and member_cart(t):
        if member_asked_cart(t):
            return "member_cart", ("the member asked a robot to build this portfolio's cart for them to pay: the "
                                   "member pays it — never pay, never commit")
        return "robot_cart", ("a cart robot built this portfolio's cart for the member to pay: the member pays it — "
                              "never pay, never commit")
    return None


def _their_browser(b: dict, t: dict) -> tuple[str, str] | None:
    """Payer_refusal's words when the robot that buys would pay on a page of the member's own computer (Browser Link: their Chrome, their sign-in, a method they saved) — a payment there is theirs."""
    from . import autopay, bizproc_auto, placing
    if not bizproc_auto.execute_line(b) or not autopay.on_member_computer(
            b, t.get("checkout_url") or t.get("cart_url") or placing.site_for(b, t)[0] or None):
        return None
    return "member_computer", ("this purchase's page opens on the member's own computer (Browser Link), and a payment "
                               "there is theirs: go up to the last button, hand the page over (`hcb browser handoff "
                               "--reason \"…\"`) and stop — never press it, never commit")


def _risk_first(b: dict, t: dict | None) -> str:
    try:
        if not t or not isinstance((t.get("meta") or {}), dict) or not (t.get("meta") or {}).get("risk_hold"):
            return ""
        from . import risk_ladder
        return risk_ladder.payer_refusal(b, t)
    except Exception:
        return ""


def _review_critical(t: dict | None) -> str:
    try:
        if not t:
            return ""
        from . import portfolio_review
        return portfolio_review.pay_refusal(t) or ""
    except Exception:
        return ""


def commit_refusal(b: dict, tid: Any, run_id: str | None, sig: Any = None) -> str | None:
    from . import portfolio
    t = portfolio._row(tid) if isinstance(tid, int) else None
    t = t if t and t["business_id"] == b["id"] else None
    r = payer_refusal(b, t, run_id)
    if r and r[0] == "cart_short":
        from . import autopay, cart_avail
        check = t["meta"].get("pay_check")
        if isinstance(check, dict) and run_id and check.get("run_id") == run_id and \
                check.get("sig") == selection_sig(t) and _role(run_id) == f"{autopay.ROLE}:{t['id']}":
            r = payer_refusal(b, {**t, "meta": {k: v for k, v in t["meta"].items() if k != cart_avail.KEY}}, run_id)
    sig = sig.strip() if isinstance(sig, str) else None
    if not r or (r[0] in ("member_size", "app_size") and sig and re.fullmatch(r"[0-9a-f]{12}", sig)
                 and sig != selection_sig(t)):
        return None
    if t and portfolio.can_commit(t):
        _hold_refused(b, t, r[0])
    return f"{r[1]}; {_STOP}"


def _hold_refused(b: dict, t: dict, reason: str) -> None:
    from . import portfolio
    tid = t["id"]
    budget = budget_of(b)
    ready = t["status"] in portfolio.READY
    seen = t["meta"].get("robot_commit_refused") if isinstance(t["meta"].get("robot_commit_refused"), dict) else {}
    if reason not in seen:
        db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.robot_commit_refused', json(?)) WHERE id=?",
             (db.jdump({**seen, reason: time.time()}), tid))
        from . import member_asks
        member_asks._guard("a portfolio", member_asks.portfolios, b, bell=False, bid=b["id"])
        asked = member_asks._guard("a portfolio", member_asks.paid_question, t, bid=b["id"])
        then = (f"with what was placed; if nothing was paid, press “{NOT_PAID['label']}” on its card — until then no "
                "robot pays it." if ready else "on its card with what was placed.")
        db.notify(b["id"], "warn", f"“{b['name']}”: the robot tried to mark portfolio #{tid} placed and was refused — "
                                   f"{_refused_why(reason, budget)}. Check the market: if it was paid, press “I placed "
                                   f"this order” {then}", task_id=asked)
        events.emit("supervisor", f"the robot's commit of portfolio #{tid} was refused ({reason}): " +
                    ("no robot pays it or rebuilds its cart until the member checks the market" if ready else
                     "the member checks the market (no longer ready: nothing to hold)"), business_id=b["id"])
        events.state(b["id"], "portfolios")


def commit_extras(t: dict, b: dict | None = None) -> dict:
    size = active(t)
    out: dict[str, Any] = {"body": {"sig": selection_sig(t)}}
    if not size:
        return out
    sq = {str(r.get("key")): r.get("qty") for r in size.get("lines") or [] if isinstance(r, dict)}
    scaled = {str(r.get("key")) for r in size.get("lines") or [] if isinstance(r, dict) and r.get("scaled") is True}
    lines, rest = [], []
    for ln in t["lines"]:
        k = "" if ln.get("key") in (None, "") else str(ln.get("key"))
        if not k:
            continue
        q = _loose(ln.get("qty"))
        if k in scaled and _num(sq.get(k)) is not None and (q is None or sq[k] > q):
            q = float(sq[k])
        row = {"key": k, "title": ln.get("title") or "", "qty": sq.get(k, ln.get("qty")),
               "size_qty": sq.get(k, 0), "max": int(q) if q is not None and q == int(q) else q, "ticked": k in sq}
        (lines if k in sq else rest).append(row)
    out.update(sized=True, lines=lines + rest, qty_label=COMMIT_QTY_LABEL, qty_tip=COMMIT_QTY_TIP,
               all_tip=COMMIT_ALL_TIP)
    return out


def commit_confirm(t: dict, b: dict) -> str | None:
    """The commit's confirm with a size (portfolio._commit_confirm adds its late / discarded / held sentences)."""
    size = active(t)
    if not size:
        return None
    n_all = len([ln for ln in t["lines"] if ln.get("key") not in (None, "")])
    s = (f"Mark portfolio #{t['id']} as placed? Your size is ticked ({_units(size.get('n_lines') or 0)} of its {n_all} "
         f"items, {_n(float(size.get('n_units') or 0), 'unit')}, {money(size.get('total'))}): tick what else you "
         "placed, untick what you did not, and set the quantities you paid for.")
    from . import portfolio
    if t["status"] in portfolio.READY and cart_state(t, b)["state"] in ("stale", "rebuilding", "unknown"):
        s += " The market's cart may not hold your size — record what you actually paid."
    return s


def mark_open_words(t: dict) -> str:
    from . import portfolio
    size = active(t)
    if not size or portfolio._placement_recorded(t):
        return ""
    n_all = len({str(ln.get("key")) for ln in t["lines"] if ln.get("key") not in (None, "")})
    return (f" It records the size you chose as what was placed: {_units(size.get('n_lines') or 0)} of its {n_all} "
            f"items, {_n(float(size.get('n_units') or 0), 'unit')}, {money(size.get('total'))} — if you placed other "
            "lines or quantities, say so line by line with “Report what happened”.")


def placed_words(t: dict, plan: list[tuple[str, float]], size: dict | None) -> tuple[str, dict | None]:
    qmap = key_qty(t)
    n, N = len(plan), len(qmap)
    whole = n == N and all(q == qmap.get(k) for k, q in plan)
    if not size:
        tail = "" if whole else f" — {n} of {N} lines" if n != N else f" — {N} of {N} lines, at lower quantities"
        return tail, None
    sq = {str(r.get("key")): float(r.get("qty")) for r in size.get("lines") or [] if isinstance(r, dict)}
    follows = dict(plan) == sq
    rec = {"sig": size.get("sig"), "point": size.get("point"), "label": size.get("label"), "follows": follows}
    if follows:
        return f" — {n} of {N} lines, at the size you chose", rec
    if whole:
        return " — the full portfolio, not the size you chose", rec
    return f" — {n} of {N} lines (not the size you chose)", rec



def _over_words(total: float, budget: float) -> str:
    ratio = total / budget
    return (f"{ratio:.0f}× your {money(budget)} budget" if ratio >= 10 else
            f"{ratio:.1f}× your {money(budget)} budget" if ratio >= 2 else
            f"over your {money(budget)} budget by {money(round(total - budget, 2))}")


def card(t: dict, b: dict, *, runs: list[dict] | None = None, builds: bool | None = None,
         kind: str | None = None) -> dict:
    """What a portfolio's card adds for sizing — cheap: never builds points."""
    from . import portfolio
    st = t["status"]
    ready = st in portfolio.READY
    size = active(t)
    sp = t["meta"].get("size_placed") if isinstance(t["meta"].get("size_placed"), dict) else None
    placed = is_placed(t)
    budget = budget_of(b)
    cx = context(t, b) if (ready or size or sp) else None
    keys = [str(ln.get("key")) for ln in t["lines"] if ln.get("key") not in (None, "")]
    N = len(dict.fromkeys(keys))
    cs = None
    if ready:
        full = cx["full"]
        total = float(size["total"]) if size else full["total"]
        fees = _fees_sub(cx)
        unknown = full["unknown"] and not size
        short = _uncounted_short(cx["pr"]) if unknown else ""
        over = budget is not None and (total > budget + EPS or unknown)
        if unknown:
            warn = (f"{_over_words(total, budget)} — and {short} not counted" if over and total > budget + EPS else
                    f"total unknown: {short} not counted"
                    + (f" — it cannot be checked against your {money(budget)} budget" if budget is not None else ""))
        else:
            warn = ("your size is over your " + money(budget) + " budget" if size and over else
                    _over_words(total, budget) if over else "")
        cost = {"label": "Total cost", "text": cents(round(total, 2)), "value": round(total, 2),
                "sub": (f"sized from {cents(round(full['total'], 2))} · " if size else "")
                + (f"{short} not counted · " if unknown else "") + fees
                + (f" · {ESTIMATE_SUB}" if profit_estimated(t) else ""), "warn": warn,
                "over_budget": over, "sized": bool(size), "unknown": unknown}
        link = bool(t.get("cart_url") or t.get("checkout_url"))
        if not link and builds is None:
            builds = builds_carts(b)
        builds = bool(builds) and st == "proposed"
        sim = (kind == "simulated") if kind is not None else simulated(b)
        if link or size or robot_refused(t) or builds or cart_how(t) == "browser" or sim:
            cs = cart_state(t, b, runs)
            cs["simulated"] = sim
            if not link:
                cs["builds"] = builds
    else:
        total = float(t.get("capital") or 0)
        if placed and sp:
            k = len(portfolio._placed_keys(t))
            sub = (f"placed at the size you chose ({k} of {N} lines)" if sp.get("follows") else
                   f"placed: {k} of {N} lines, not the size you chose")
        elif size and cx:
            sub = f"sized from {cents(round(cx['full']['total'], 2))} · fees not included"
        else:
            sub = "fees not included"
        if profit_estimated(t):
            sub += f" · {ESTIMATE_SUB}"
        cost = {"label": "Total cost", "text": cents(round(total, 2)), "value": round(total, 2), "sub": sub,
                "warn": "", "over_budget": False, "sized": bool(size or sp), "unknown": False}
    out: dict[str, Any] = {"cost": cost, "size": None, "lines": {}, "lines_words": {"size_col": "", "total": ""},
                           "cart_state": cs, "cx": cx, "builds": bool(builds)}
    fees_word = "fees included" if cx and cx["known"] and ready else "fees not included"
    plus = f" + {_uncounted_short(cx['pr'])}" if ready and cost["unknown"] else ""
    out["lines_words"]["total"] = f"Total cost {money(round(total, 2))}{plus} ({fees_word})"
    sq = {str(r.get("key")): r.get("qty") for r in (size or {}).get("lines") or [] if isinstance(r, dict)}
    pq = t["meta"].get("placed_qty") if isinstance(t["meta"].get("placed_qty"), dict) else {}
    pk = set(portfolio._placed_keys(t)) if placed else set()
    proposed = key_qty(t)
    for ln in t["lines"]:
        k = "" if ln.get("key") in (None, "") else str(ln.get("key"))
        if not k:
            continue
        Q = proposed[k]
        f = {"size_qty": None, "placed_qty": None, "qty_label": ""}
        if ready and size:
            q = sq.get(k)
            f["size_qty"] = q if q is not None else 0
            f["qty_label"] = f"{_units(float(q))} of {_units(Q)} in your size" if q is not None else "not in your size"
        elif placed:
            if k in pk:
                q = _loose(pq.get(k)) if k in pq else Q
                f["placed_qty"] = q if q != int(q) else int(q)
                f["qty_label"] = f"{_units(float(q))} of {_units(Q)} placed"
        out["lines"][k] = f
    if ready and size:
        out["lines_words"]["size_col"] = "At this size"
    elif placed:
        out["lines_words"]["size_col"] = "Placed"
    if not (ready or size or sp):
        return out
    full = cx["full"]
    if ready:
        over_full = budget is not None and (full["total"] > budget + EPS or full["unknown"])
        if size:
            summary = (f"Size in use: {size.get('label')} — {_n(size.get('n_lines') or 0, 'item')}, "
                       f"{money(size.get('total'))} ({_by_short(size)}, {_ago(size.get('at'))})")
        elif full["unknown"]:
            summary = (f"Size: the full portfolio — {money(round(full['total'], 2))} + {_uncounted_short(cx['pr'])}, "
                       f"{_n(full['n_keyed'], 'item')}"
                       + (f" — over your {money(budget)} budget" if budget is not None and full["total"] > budget + EPS
                          else f" — its total cannot be checked against your {money(budget)} budget"
                          if budget is not None else ""))
        else:
            summary = (f"Size: the full portfolio — {money(round(full['total'], 2))}, {_n(full['n_lines'], 'item')}"
                       + (f" — over your {money(budget)} budget" if over_full else ""))
        owed = (risk_owed(b, t) if (cx.get("risk") is not None or cx.get("risk_unread"))
                and (not size or size.get("by_kind") == "app") else "")
        if owed:
            summary += f" — your order size rule (Risk tab) is not met: {owed}"
        cart = cart_view(t, b, cs) if cs is not None else None
        out["size"] = {"title": "Size", "offered": cx["pr"]["offered"], "why": cx["pr"]["why"], "editable": True,
                       "version": cx["version"],
                       "open": bool((over_full and not size) or (cs and cs["state"] in ("stale", "unknown"))
                                    or (cart and cart["held"]) or owed),
                       "summary": summary, "chosen": _chosen(t, size) if size else None,
                       "cart": cart if cart and (cart["label"] or cart["actions"]) else None,
                       "url": f"portfolios/{t['id']}/sizing"}
    else:
        if placed and sp:
            k = len(portfolio._placed_keys(t))
            summary = (f"Placed at the size you chose: {k} of {N} items, {money(round(total, 2))} (the full portfolio "
                       f"was {money(round(full['total'], 2))})" if sp.get("follows") else
                       f"Placed: {k} of {N} items, {money(round(total, 2))} — not the size you chose "
                       f"({sp.get('label') or 'a smaller size'})")
        else:
            summary = (f"You had chosen: {size.get('label')} — {_n(size.get('n_lines') or 0, 'item')}, "
                       f"{money(size.get('total'))}") if size else ""
        out["size"] = {"title": "Size", "offered": cx["pr"]["offered"], "why": cx["pr"]["why"], "editable": False,
                       "version": None, "open": False, "summary": summary,
                       "chosen": _chosen(t, size) if size else None, "cart": None,
                       "url": f"portfolios/{t['id']}/sizing"}
    return out


OLD_VIEW_PLACE = {"label": "Record it on the Portfolios tab",
                  "tip": "This portfolio has a size: record what you placed — line by line and quantity — on its card "
                         "in the Portfolios tab (this old view would record only the size)."}


def old_view(t: dict, b: dict) -> dict | None:
    from . import portfolio
    t = portfolio._parse(t)
    ready = t["status"] in portfolio.READY
    size = active(t)
    sp = t["meta"].get("size_placed") if isinstance(t["meta"].get("size_placed"), dict) else None
    sz = card(t, b)
    cv = (sz["size"] or {}).get("cart") if ready else None
    unknown = bool(sz["cost"].get("unknown"))
    if not (size or sp or profit_estimated(t) or unknown or (cv and not cv["in_sync"])):
        return None
    out = {"line": portfolio._text(t, time.time(), sz["cost"]["value"]),
           "summary": (sz["size"] or {}).get("summary") or "", "warn": sz["cost"].get("warn") or "",
           "cart": "", "in_sync": True, "link_label": "", "link_tip": "", "place": None}
    if cv:
        out.update(cart=cv["label"] + (f" — {cv['text']}" if cv["text"] else ""), in_sync=cv["in_sync"],
                   link_label=cv["link_label"], link_tip=cv["link_tip"])
    if ready and size:
        out["place"] = dict(OLD_VIEW_PLACE)
    return out


_card_failed: set = set()


def card_fallback(t: dict, b: dict, err: Exception) -> dict:
    """card()'s answer when sizing fails on a row (portfolio.view): the stored capital and no Size block — one broken portfolio never fails the whole Portfolios tab."""
    key = (t.get("id"), f"{type(err).__name__}: {err}"[:300])
    if key not in _card_failed:
        _card_failed.add(key)
        events.emit("error", f"portfolio #{t.get('id')}: its size could not be shown ({key[1]})",
                    business_id=b.get("id"))
    total = float(_loose(t.get("capital")) or 0)
    return {"cost": {"label": "Total cost", "text": cents(round(total, 2)), "value": round(total, 2),
                     "sub": "fees not included", "warn": "", "over_budget": False, "sized": False, "unknown": False},
            "size": None, "lines": {}, "lines_words": {"size_col": "", "total": ""}, "cart_state": None, "cx": None,
            "failed": True}


def text_clause(t: dict) -> str:
    from . import portfolio
    N = len({str(ln.get("key")) for ln in t["lines"] if ln.get("key") not in (None, "")})
    size = active(t)
    sp = t["meta"].get("size_placed") if isinstance(t["meta"].get("size_placed"), dict) else None
    if t["status"] in portfolio.READY and size:
        return f"sized to {size.get('n_lines')} of {N} lines"
    if is_placed(t) and sp and sp.get("follows"):
        return f"placed {len(portfolio._placed_keys(t))} of {N} lines at the size you chose"
    return ""


def next_step(t: dict, b: dict, cs: dict | None, cx: dict | None = None) -> str | None:
    from . import autopay
    if not robot_refused(t):
        w = autopay.next_step(t, b, cs)
        if w:
            return w
    return autopay.reword(b, t, _next_step(t, b, cs, cx), cs)


def _next_step(t: dict, b: dict, cs: dict | None, cx: dict | None = None) -> str | None:
    size = active(t)
    budget = budget_of(b)
    held = robot_refused(t)
    if held:
        return (f"{refused_words(t, b, held)} (“{NOT_PAID['label']}” is in the question on this card.)")
    if cs is not None and cs.get("simulated"):
        return SIM_NEXT
    if cs is not None:
        st = cs["state"]
        link = bool(t.get("cart_url") or t.get("checkout_url"))
        from . import cart_avail
        if short := cart_avail.next_step(t, cs):
            return short
        if st == "rebuilding":
            if cs.get("exempt"):
                return (f"The robot is building the market's cart for the size the app chose for your "
                        f"{money(budget) if budget else ''} budget (autopilot).")
            if cart_how(t) == "browser":
                return ("A robot is preparing the market's cart (if it works on the market's website, watch it in the "
                        f"Browser tab) — {BROWSER_PAYS}, then press “I placed this order”.")
            if not link:
                return (f"A robot is building the market's cart for {'your size' if size else 'this portfolio'} — "
                        f"{FIRST_PAYS}, then press “I placed this order”.")
            return (f"A robot is rebuilding the market's cart for your size — {MEMBER_PAYS}, then press “I placed "
                    "this order”.")
        if st == "matches" and cart_where(t) == "browser":
            return (f"The cart a robot prepared in this business's browser holds {'your size' if size else 'the full '
                    'portfolio'}: pay it there (“Pay in the robot's browser”), then press “I placed this order”.")
        if st == "unknown" and not link:
            again = first_again(t, cs)
            return (f"{_unknown_words(cs.get('run'), first=True)} {again[:1].upper()}{again[1:]} — you pay the cart "
                    "once it is ready, then press “I placed this order”.")
        if st == "none" and browser_asked(t, cs["sel"]) and cs.get("wait") != "blocked":
            return ("You asked: a robot prepares the market's cart as soon as no other robot uses this business's "
                    f"browser — {BROWSER_PAYS}, then press “I placed this order”.")
        over = False
        if st == "none" and cs.get("builds") and not size and budget is not None:
            cx = cx or context(t, b)
            over = bool(cx["full"]["unknown"] or cx["full"]["total"] > budget + EPS)
        if st == "none" and cs.get("builds") and not over:
            if cs.get("wait") == "blocked":
                return (f"There is no cart yet, and robots cannot run now ({cs.get('why')}): ask a robot to build the "
                        "market's cart once they can, then pay it and press “I placed this order”.")
            sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
            if cs.get("wait") == "robot" and sc.get("for") == cs["sel"] and sc.get("asked_at"):
                return (f"There is no cart yet: a robot builds the market's cart once the robot now working on this "
                        f"business finishes — {FIRST_PAYS}, then press “I placed this order”.")
            return (f"There is no cart yet: a robot builds the market's cart with exactly "
                    f"{'your size' if size else 'these lines'} — press “{BUILD_LABEL}” (or “{BROWSER_LABEL}”); "
                    f"{FIRST_PAYS}, then press “I placed this order”.")
        holds = _holds_words(t, cs["holds"])
        if st == "stale":
            if cs["wait"] == "robot":
                return (f"The market's cart still holds {holds}: a robot rebuilds it once the robot now working on "
                        f"this business finishes — or {SELF_PAY}.")
            if cs["wait"] == "blocked":
                return (f"The market's cart still holds {holds}, not your size: {SELF_PAY}, or wait for a robot "
                        f"({cs['why']}).")
            return f"The market's cart still holds {holds}: a robot rebuilds it at your size — {MEMBER_PAYS}."
        if st == "unknown":
            return (f"{_unknown_words(cs.get('run'))} — do not pay the cart as it is: ask the robot again, adjust it at "
                    "checkout yourself (the card lists your size's lines), or go back to the full portfolio.")
        if st == "member_picks":
            note = str((cs.get("pay") or {}).get("note") or CART_PAY_NOTE).rstrip(".")
            return f"At checkout, pay only your size: {note}. Then press “I placed this order”."
        if st == "none" and size:
            return ("There is no cart link: your checklist item and order sheet list the full portfolio — place only "
                    "your size's lines and quantities (this card lists them), then press “I placed this order”.")
    if budget is None:
        return None
    cx = cx or context(t, b)
    total = float(size["total"]) if size else cx["full"]["total"]
    if not size and cx["full"]["unknown"]:
        why = uncounted_words(cx["pr"])
        head = (f"This portfolio costs more than {money(round(total, 2))} ({why}) — over your {money(budget)} budget, "
                "and no size can be built without those lines' cost" if total > budget + EPS else
                f"This portfolio's total is unknown ({why}), so it cannot be checked against your {money(budget)} "
                "budget")
        return head + (": the robot will not pay it — check the prices at the market, then place it yourself or "
                       "discard it." if b.get("autopilot") else
                       ": check the prices at the market, then place it or discard it.")
    if not size and total > budget + EPS:
        if cx["cheapest"] > budget + EPS:
            return (f"Nothing in this portfolio fits your {money(budget)} budget: raise the budget, place a size above "
                    "it, or discard the portfolio.")
        return (f"This portfolio costs {money(round(total, 2))} — over your {money(budget)} budget: pick a size below "
                "(the best one within it is selected), or place it as it is.")
    if size and b.get("autopilot") and total > budget + EPS:
        return (f"Your size costs {money(round(total, 2))} — over your {money(budget)} budget: the robot will not pay "
                "it. Place it yourself, raise the budget, or pick a size within it." if size.get("by_kind") == "app"
                else f"Your size costs {money(round(total, 2))} — over your {money(budget)} budget: you pay it — "
                     "place it as it is, or pick a size within it.")
    return None



def _selection_out(t: dict, size: dict | None) -> dict | None:
    if not size:
        return None
    return {"sig": size.get("sig"), "point": size.get("point"), "label": size.get("label"),
            "lines": [{"key": r.get("key"), "qty": r.get("qty"), "qty_proposed": r.get("qty_proposed")}
                      for r in size.get("lines") or [] if isinstance(r, dict)],
            "total": size.get("total"), "expected_profit": size.get("expected_profit"), "exact": size.get("exact"),
            "by": size.get("by")}


OVERLAP_MAX = 20
SESSION_SLACK_S = 60


def _menu_expiry(t: dict) -> float | None:
    if not t.get("menu_id"):
        return None
    r = db.q1("SELECT expires_at FROM menus WHERE id=?", (t["menu_id"],))
    return float(r["expires_at"]) if r and r.get("expires_at") else None


def note_overlap(b: dict, tid: int) -> list[dict]:
    from . import ledger, portfolio
    try:
        if not b.get("market_id"):
            return []
        cond, args = ledger.scope(b, "t.business_id")
        if not cond.startswith("t.business_id IN"):
            return []
        t = portfolio._row(tid)
        if not t or t["status"] not in portfolio.READY:
            return []
        keys = {str(ln.get("key")) for ln in t["lines"] if isinstance(ln, dict) and ln.get("key") not in (None, "")}
        exp = _menu_expiry(t)
        rows = db.q(f"SELECT t.id, t.business_id, t.lines, t.menu_id, b.name FROM trades t JOIN businesses b ON "
                    f"b.id=t.business_id WHERE {cond} AND t.business_id!=? AND t.status IN ('proposed','cart_ready') AND "
                    f"b.status!='archived' ORDER BY t.id DESC LIMIT {OVERLAP_MAX}", (*args, b["id"]))
        out, now = [], time.time()
        for r in rows:
            other = {str(ln.get("key")) for ln in db.jload(r["lines"], []) or []
                     if isinstance(ln, dict) and ln.get("key") not in (None, "")}
            n = len(keys & other)
            oexp = _menu_expiry(r)
            if not n or (exp and oexp and abs(exp - oexp) > SESSION_SLACK_S):
                continue
            out.append({"trade_id": r["id"], "business_id": r["business_id"], "name": r["name"], "n": n})
            for mine, rec in ((tid, {"business_id": r["business_id"], "name": r["name"], "n": n, "at": now}),
                              (r["id"], {"business_id": b["id"], "name": b["name"], "n": n, "at": now})):
                theirs = r["id"] if mine == tid else tid
                db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, ?, json(?)) WHERE id=?",
                     (f'$.overlap."{theirs}"', db.jdump(rec), mine))
            events.emit("supervisor", f"portfolio #{tid} shares {_n(n, 'item')} with “{r['name']}”'s ready portfolio "
                                      f"#{r['id']} on the same market account — noted on both cards",
                        business_id=b["id"])
            events.state(r["business_id"], "portfolios")
        if out:
            events.state(b["id"], "portfolios")
        return out
    except Exception as e:
        events.emit("error", f"the overlap of portfolio #{tid} with other businesses was not checked: {e}",
                    business_id=b.get("id"))
        return []


def overlap_words(t: dict) -> str | None:
    """The card's warning for a ready portfolio that shares items with another business's ready portfolio on the same market account (note_overlap) — while that one is still ready; None otherwise."""
    from . import portfolio
    rec = (t.get("meta") or {}).get("overlap")
    if t.get("status") not in portfolio.READY or not isinstance(rec, dict) or not rec:
        return None
    ids = [int(k) for k in rec if str(k).isdigit()][:OVERLAP_MAX]
    if not ids:
        return None
    marks = ",".join("?" for _ in ids)
    live = {r["id"] for r in db.q(f"SELECT id FROM trades WHERE id IN ({marks}) AND status IN ('proposed','cart_ready')",
                                  ids)}
    bits = [f"{_n(int(rec[str(i)].get('n') or 0), 'item')} with “{rec[str(i)].get('name') or 'another business'}”'s "
            f"portfolio #{i}" for i in ids if i in live and isinstance(rec.get(str(i)), dict)]
    if not bits:
        return None
    return ("Shares " + "; ".join(bits) + ", ready on the same market account for the same session: place each item "
            "in one portfolio only — once one is placed, the other's cart leaves its items out.")


def on_proposed(b: dict, tid: int, *, run_id: str | None = None, applied: bool = True) -> dict:
    from . import portfolio
    b = db.business(b["id"]) or b
    if applied and run_id:
        db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.proposed_by', ?) WHERE id=?", (run_id, tid))
    if applied and b.get("risk_brief"):
        from . import risk_ladder
        risk_ladder.stamp_hold(b, tid)
    t = portfolio._row(tid)
    if not t:
        return {"reply": {}, "notify": None}
    if t.get("cart_url") or t.get("checkout_url"):
        forget_cart_links()
    budget = budget_of(b)
    cx = context(t, b)
    full = cx["full"]
    unknown = budget is not None and full["unknown"]
    over = budget is not None and (full["total"] > budget + EPS or unknown)
    test = _is_test(t)
    rs = "" if test else risk_state(cx)
    ruled = rs in ("point", "empty", "unread") or (bool(rs) and _risk_manual(cx))
    new = apply_risk(b, t, run_id=run_id) if applied and rs == "point" else None
    if not new:
        new = apply_recommended(b, t, run_id=run_id) if applied and over and b.get("autopilot") and not test else None
    if new:
        t = portfolio._row(tid) or t
        cx = context(t, b)
    an = rec = None
    if over:
        bt = built(cx)
        an = annotate(bt, b, cx["t"], budget)
        rec = next((p for p in an["points"] if p["recommended"]), None)
    size = active(cx["t"])
    sel = selection_sig(cx["t"])
    sized = new or (size if size and size.get("by_kind") == "app" and run_id and size.get("run_id") == run_id
                    else None)
    pays = bool(sized) and _payer_run(sized, _active_runs(b["id"])) == run_id
    builds = pays and by_risk(sized) and not b.get("autopilot")
    capped = bool(pays and not builds and by_risk(sized) and _autopay_on(b) and _risk_cap_refusal(b, cx["t"]))
    pays = pays and not builds and not capped
    from . import portfolio_confidence
    held = "" if test else _risk_first(b, cx["t"])
    crit = "" if test else _review_critical(cx["t"])
    pays = pays and not held and not portfolio_confidence.review(cx["t"]) and not crit
    cart = bool(t.get("cart_url") or t.get("checkout_url"))
    owed = risk_owed(b, cx["t"]) if ruled else ""

    def sized_note(head: str) -> str:
        from . import autopay
        browser_pays = autopay.on(b) and autopay.may_pay(b, cx["t"]) == "robot_browser"
        if builds or capped:
            why_member = ("Autopilot is OFF" if builds else "It costs more than the app's robot pays without a portfolio "
                          "budget or a limit from the member")
            return (f"{head} {why_member}: the member pays it. Build the market's cart for exactly these lines and "
                    f"quantities and report it with `hcb trade cart --id {tid} --size {sel} --checkout-url URL "
                    "--availability FILE` — "
                    "never pay, never commit." + lines_txt)
        return (f"{head} Build the market's cart for exactly these lines and quantities and report it with `hcb trade "
                f"cart --id {tid} --size {sel} --checkout-url URL --availability FILE` — then stop: the "
                "app's pay robot pays it in the "
                "business's browser with the member's checkout code (never pay, never commit)." if pays and
                browser_pays else
                f"{head} Build the market's cart for exactly these lines and quantities, report it with `hcb trade "
                f"cart --id {tid} --size {sel} --checkout-url URL --availability FILE`, check "
                f"`hcb trade size --id {tid}` → ready_to_pay, "
                f"then pay and `hcb trade commit {tid} --size {sel}`." if pays else
                f"{head} Only an Execute run pays the size the app applied in its own propose: the member pays this "
                "one — never pay, never commit" + ("; a cart robot rebuilds the market's cart for it, so leave the "
                                                   "cart alone." if cart else ".")) + lines_txt
    lines_txt = ""
    if size:
        lines_txt = "\n" + "\n".join(f"- `{r.get('key')}` qty {r.get('qty')}" for r in (size.get("lines") or [])[:60])
    if test:
        note = ("A test trade the member said yes to: the member places and pays it — never pay it, never commit it, "
                "never size it.")
    elif crit:
        note = f"Portfolio #{tid}: {crit}. The member places it from its card."
    elif portfolio_confidence.review(cx["t"]):
        note = portfolio_confidence.HOLD + " Never pay or commit it."
    elif held:
        from . import risk_ladder
        note = risk_ladder.WORDS["hold_note"].format(tid=tid) + (
            f" The app sized it to {_n(size['n_lines'], 'item')} ({money(size['total'])}): build the market's cart "
            f"for exactly these lines and quantities and report it with `hcb trade cart --id {tid} --size {sel} "
            "--checkout-url URL --availability FILE`." + lines_txt if size else
            " Build the market's cart for the full selection and report it with `hcb trade cart … --availability FILE`.")
    elif by_risk(sized):
        note = sized_note(f"The member's order size rule (Risk tab): the app sized portfolio #{tid} to "
                          f"{_n(sized['n_lines'], 'item')} ({money(sized['total'])}).")
    elif owed:
        note = (f"The member's order size rule (Risk tab) is not met by "
                f"{'the size in use of' if size else 'the full'} portfolio #{tid} — {owed}: never pay it and build no "
                f"cart for {'it' if size else 'the full selection'}; the member chooses its size on the Portfolios "
                "tab.")
    elif not over:
        note = "Within the member's budget (or none set): build the cart for the full selection."
    elif unknown and not sized:
        note = (f"The total of portfolio #{tid} cannot be checked against the member's {money(budget)} budget — "
                f"{uncounted_words(cx['pr'])}: never pay it; propose it again with {_repropose(cx['pr'])}, or the "
                "member decides on the Portfolios tab.")
    elif sized:
        note = sized_note(f"Over the member's {money(budget)} budget: the app sized portfolio #{tid} to "
                          f"{_n(sized['n_lines'], 'item')} ({money(sized['total'])}).")
    elif b.get("autopilot") and an and an["empty_why"] == "held":
        note = (f"Every size of portfolio #{tid} within the member's {money(budget)} budget holds an item another "
                "portfolio already holds: do not pay it — the member decides on the Portfolios tab.")
    elif b.get("autopilot") and an and an["empty"]:
        note = (f"Nothing in portfolio #{tid} fits the member's {money(budget)} budget: do not pay it — the member "
                "decides on the Portfolios tab.")
    elif b.get("autopilot"):
        note = (f"Over the member's {money(budget)} budget: the member decides on the Portfolios tab — do not pay it "
                "until `hcb trade size` says `ready_to_pay`.")
    else:
        recw = f" (the app recommends “{rec['label']}”, {money(round(rec['total'], 2))})" if rec else ""
        note = (f"Over the member's {money(budget)} budget: the member chooses a size on the Portfolios tab{recw}; a "
                "robot then rebuilds the cart. Do not cut lines yourself and do not ask the member about the capital.")
    reply = {"sizing": {"budget": budget, "total": round(full["total"], 2), "total_unknown": full["unknown"],
                        "over_budget": over, "applied": bool(sized),
                        "sig": sel, "selection": _selection_out(cx["t"], size),
                        "recommended": ({"point": rec["id"], "label": rec["label"], "total": round(rec["total"], 2),
                                         "expected_profit": round(rec["expected_profit"], 2)} if rec else None),
                        "empty": an["empty"] if an else None, "note": note}}
    if ruled:
        reply["sizing"]["risk"] = {"rule": (cx.get("risk") or {}).get("rule"), "applied": by_risk(size),
                                   "owed": owed or None}
    notify = None
    if applied and (by_risk(new) or owed):
        n = full["n_keyed"]
        head = (f"“{b['name']}”: a trade is ready for you ({n} line{'s' if n != 1 else ''}, "
                f"{money(round(full['total'], 2))}"
                + (f" + {_uncounted_short(cx['pr'])}" if full["unknown"] else "") + ")")
        if by_risk(new):
            notify = ("success", f"{head} — your order size rule (Risk tab) sized it to {money(new['total'])} "
                                 f"({new['n_lines']} of {n} lines)"
                      + (" for the robot." if pays else f". A robot rebuilds the market's cart at this size — "
                                                        f"{MEMBER_PAYS}." if cart else
                         " — you place it (its card lists the lines)."))
        else:
            notify = ("warn", f"{head} — your order size rule (Risk tab) is not met by "
                              f"{'the size in use' if size else 'the full portfolio'} ({owed}): no robot pays it. "
                              "Choose its size on its card.")
    elif applied and over:
        n = full["n_keyed"]
        head = (f"“{b['name']}”: a trade is ready for you ({n} line{'s' if n != 1 else ''}, "
                f"{money(round(full['total'], 2))}"
                + (f" + {_uncounted_short(cx['pr'])}" if full["unknown"] else "") + ")")
        if unknown and not new:
            text = (f"{head} — its total cannot be checked against your {money(budget)} portfolio budget ("
                    f"{uncounted_words(cx['pr'])})" + ("; the robot will not pay it." if b.get("autopilot") else
                                                       ": check the prices at the market before you place it."))
        elif new:
            text = (f"{head} — over your {money(budget)} portfolio budget: the app sized it to {money(new['total'])} "
                    f"({new['n_lines']} of {n} lines)" + (" for the robot." if pays else
                                                         f". A robot rebuilds the market's cart at this size — "
                                                         f"{MEMBER_PAYS}." if cart else
                                                         " — you place it (its card lists the lines)."))
        elif an and an["empty_why"] == "held":
            text = (f"{head} — every size within your {money(budget)} budget holds an item another portfolio already "
                    "holds" + ("; the robot will not pay it." if b.get("autopilot") else
                               ": place it as it is, raise the budget, or discard it."))
        elif an and an["empty"]:
            text = (f"{head} — nothing in it fits your {money(budget)} budget; the robot will not pay it." if
                    b.get("autopilot") else f"{head} — over your {money(budget)} portfolio budget, and nothing in it "
                                            "fits: raise the budget, place it as it is, or discard it.")
        else:
            text = (f"{head} — over your {money(budget)} portfolio budget: choose a size on its card (the best one "
                    "within the budget is selected).")
        notify = ("warn", text)
    return {"reply": reply, "notify": notify}


def size_reply(t: dict, b: dict, run_id: str | None = None, *, pay_robot: bool = False) -> dict:
    from . import portfolio
    t = portfolio._parse(t)
    tid = t["id"]
    budget = budget_of(b)
    ready = t["status"] in portfolio.READY
    cx = context(t, b)
    full = cx["full"]
    size = active(t)
    total = float(size["total"]) if size else full["total"]
    over_full = budget is not None and (full["total"] > budget + EPS or full["unknown"])
    rec = empty = None
    if ready and budget is not None and over_full:
        bt = built(cx)
        an = annotate(bt, b, t, budget)
        r = next((p for p in an["points"] if p["recommended"]), None)
        rec = ({"point": r["id"], "label": r["label"], "total": round(r["total"], 2),
                "expected_profit": round(r["expected_profit"], 2)} if r else None)
        empty = an["empty"]
    cs = cart_state(t, b)
    cv = cart_view(t, b, cs)
    held = robot_refused(t)
    unpriced = cx["pr"]["unpriced"] if budget is not None else []
    dups = cx["pr"]["dups"] if budget is not None else []
    within = budget is None or (total <= budget + EPS and not unpriced and not dups)
    from . import autopay, cart_avail
    payer = payer_refusal(b, t, run_id, role=f"{autopay.ROLE}:{tid}" if pay_robot else None) or \
        (None if pay_robot or not ready else _their_browser(b, t))
    hin = held_in(t, b) if ready else {"keys": [], "n": 0, "where": ""}
    out_rec = ((t.get("meta") or {}).get("cart") or {}).get("held_out") if isinstance((t.get("meta") or {})
                                                                                        .get("cart"), dict) else None
    left_out = set((out_rec or {}).get("keys") or []) if isinstance(out_rec, dict) else set()
    held_in_cart = [k for k in hin["keys"] if k not in left_out]
    ready_to_pay = (ready and not held and cs["state"] in ("none", "matches") and within and not payer
                    and not held_in_cart)
    if run_id and hin["n"]:
        _saw_held(run_id, hin["keys"])
    builder = cs["state"] == "rebuilding" and (_role(run_id) == f"{CART_ROLE}:{tid}" or bool(
        cs.get("exempt") and run_id and run_id == (size or {}).get("run_id")))
    cart_text = ("You are building it: report it with `hcb trade cart` once it holds exactly the selection." if
                 builder else cv["text"] or cv["label"])
    why = ""
    if not ready:
        why = f"portfolio #{tid} is {portfolio._short(t)}"
    elif held:
        why = (f"a robot's `hcb trade commit` of portfolio #{tid} was refused — it may already have been paid: never "
               "pay it; stop: the member checks the market and records what was placed")
    elif payer and payer[0] == "cart_robot":
        why = payer[1]
    elif cs["state"] == "stale":
        why = (f"the cart holds {_holds_words(t, cs['holds'])}, not the size in use: rebuild the market's cart for "
               "exactly `selection.lines` (all lines when it is null), report it with `hcb trade cart --id "
               f"{tid} --size SIG --checkout-url URL --availability FILE`, then check again — never pay it as it is")
    elif cs["state"] == "unknown":
        why = "a robot changed the cart without saying what it holds: rebuild it for the selection and report it"
    elif builder:
        why = ("you build this cart: the app sized this portfolio in your propose — build the market's cart for "
               f"exactly `selection.lines`, report it with `hcb trade cart --id {tid} --size SIG --checkout-url URL "
               "--availability FILE`, "
               "then check again — never pay it before")
    elif cs["state"] == "rebuilding":
        why = "a robot is rebuilding the cart: wait for it — never pay meanwhile"
    elif cs["state"] == "member_picks":
        why = "the member pays this one at checkout"
    elif unpriced:
        why = (f"line “{unpriced[0]}” has no unit cost: its total cannot be checked against the member's "
               f"{money(budget)} budget — never pay it; propose it again with `unit_cost` on every line, or the member "
               "decides")
    elif dups:
        why = (f"two of its lines share the key “{dups[0]}”: its total cannot be checked against the member's "
               f"{money(budget)} budget — never pay it; propose it again with one line per key, or the member decides")
    elif not within:
        why = (f"its total {money(round(total, 2))} is over the member's {money(budget)} budget: never pay it; the "
               "member decides")
    elif held_in_cart:
        why = (f"{_n(len(held_in_cart), 'item')} of the selection {'is' if len(held_in_cart) == 1 else 'are'} held now "
               f"on this market account ({hin['where']}): the cart must leave them out (`held.keys`) — rebuild it "
               f"without them and report it with `hcb trade cart --id {tid} --size SIG … --held-out --availability FILE`; "
               "never pay them twice")
    elif payer:
        why = payer[1]
    placed = None
    if is_placed(t):
        from .portfolio import placement_lines
        placed = [{"key": str(ln.get("key")), "qty": ln.get("qty")} for ln in placement_lines(t)]
    return {"ok": True, "id": tid, "status": t["status"], "budget": budget, "over_budget": over_full,
            "total_full": round(full["total"], 2), "selection": _selection_out(t, size), "full_sig": cx["fsig"],
            "sig": selection_sig(t), "recommended": rec, "empty": empty,
            "cart": {"state": cs["state"], "holds": cv["holds"], "text": cart_text},
            "held": {"n": hin["n"], "keys": hin["keys"][:200], "where": hin["where"],
                     "left_out": sorted(left_out & set(hin["keys"]))[:200],
                     "text": (f"leave these {_n(hin['n'], 'item')} out of the cart: this market account already holds "
                              f"them ({hin['where']}); report the cart with --held-out") if hin["n"] else ""},
            **({"lines": [{"key": k, "qty": int(q) if q == int(q) else q}
                          for k, q in cart_avail.wanted(t, set(hin["keys"])).items()]} if ready else {}),
            "ready_to_pay": ready_to_pay, "why": why, "placed": placed}


def _saw_held(run_id: str, keys: list[str]) -> None:
    """runs.meta.held_seen: the held keys a run was shown (its cart prompt, its `hcb trade size` replies)."""
    r = db.q1("SELECT meta FROM runs WHERE id=?", (run_id,))
    if not r:
        return
    seen = (db.jload(r["meta"], {}) or {}).get("held_seen")
    seen = list(seen) if isinstance(seen, list) else []
    new = [k for k in keys if k not in set(seen)]
    if new:
        db.x(f"UPDATE runs SET meta=json_set({_meta_json()}, '$.held_seen', json(?)) WHERE id=?",
             (db.jdump((seen + new)[-2 * HELD_KEYS_MAX:]), run_id))


def _held_unseen(run_id: str | None, keys: list[str]) -> list[str]:
    """The held keys a run reporting `--held-out` was never shown (they became held after its last look) — [] for a script (no run: it read `hcb trade size` itself)."""
    if not run_id:
        return []
    r = db.q1("SELECT meta FROM runs WHERE id=?", (run_id,))
    seen = (db.jload((r or {}).get("meta"), {}) or {}).get("held_seen")
    seen = set(seen) if isinstance(seen, list) else set()
    return [k for k in keys if k not in seen]


def _robot_portfolio(ctx: dict, b: dict, body: dict, errs: list[str], *, one_ready: bool = False) -> dict | None:
    """The portfolio of `hcb trade size|cart`: --id; else the run's role cart_resize:<id>; else (size) the business's one ready portfolio."""
    from . import portfolio
    raw = body.get("id")
    tid = portfolio._int(raw) if raw not in (None, "") else None
    if raw not in (None, "") and tid is None:
        errs.append("id: a portfolio number, e.g. 7")
        return None
    if tid is None and ctx.get("run_id"):
        r = db.q1("SELECT role FROM runs WHERE id=? AND business_id=?", (ctx["run_id"], b["id"]))
        m = re.match(rf"^{CART_ROLE}:(\d+)$", (r or {}).get("role") or "")
        tid = int(m.group(1)) if m else None
    if tid is None and one_ready:
        rows = db.q("SELECT id FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') ORDER BY id",
                    (b["id"],))
        tid = rows[0]["id"] if len(rows) == 1 else None
    if tid is None:
        errs.append("id: required (the portfolio number, --id N)")
        return None
    t = portfolio._row(tid)
    if not t or t["business_id"] != b["id"]:
        errs.append(f"id: portfolio #{tid} is not a portfolio of this business (`hcb trade list`)")
        return None
    return t


def _cmd_trade_size(ctx: dict, body: dict) -> dict:
    """`hcb trade size [--id N]` (read only; from a monitor or collector script too, with --id)."""
    from .agent_api import Bad, _b
    b = _b(ctx)
    errs: list[str] = []
    t = _robot_portfolio(ctx, b, body, errs, one_ready=True)
    if errs:
        raise Bad(errs)
    return size_reply(t, b, ctx.get("run_id"))


CART_FIELDS = ("id", "size", "checkout_url", "cart_url", "member_picks", "note", "valid_until", "in_browser",
               "held_out", "availability")


def _cmd_trade_cart(ctx: dict, body: dict) -> dict:
    from . import cart_avail, portfolio, secretscan
    from .agent_api import Bad, _b, _emit, _http_url
    from .cleanup import parse_ts
    b = _b(ctx)
    errs: list[str] = [f"{k}: unknown field (allowed: {', '.join(CART_FIELDS)})" for k in body if k not in CART_FIELDS]
    t = _robot_portfolio(ctx, b, body, errs)
    sig = body.get("size")
    if not isinstance(sig, str) or not sig.strip():
        errs.append("size: required (the SIG in your task, or hcb trade size)")
    co, cu = body.get("checkout_url") or None, body.get("cart_url") or None
    _http_url(co, "checkout_url", errs)
    _http_url(cu, "cart_url", errs)
    picks = bool(body.get("member_picks"))
    in_browser = body.get("in_browser")
    if in_browser not in (None, True, False):
        errs.append("in_browser: true or false (--in-browser: you filled this cart in the business's browser)")
    in_browser = in_browser is True
    if in_browser and not co:
        errs.append("in_browser: only with --checkout-url (the address of the cart or checkout page in the browser)")
    note = body.get("note")
    if picks and co:
        errs.append("checkout_url or --member-picks, not both")
    elif not picks and not co:
        errs.append("checkout_url: required — the link of the cart that now holds the size (or --member-picks --note "
                    "'…' when the member pays only the size at checkout)")
    if picks:
        if not isinstance(note, str) or len(note.strip()) < 10:
            errs.append("note: exactly what the member unticks or keeps at checkout (≥10 characters)")
        else:
            r = secretscan.refusal(note, "note")
            if r:
                errs.append(r)
    elif note not in (None, ""):
        errs.append("note: only with --member-picks")
    vu = body.get("valid_until")
    if vu not in (None, "") and parse_ts(vu) is None:
        errs.append("valid_until: unix seconds or an ISO 8601 time (when the market session this cart is for ends)")
    held_out = body.get("held_out")
    if held_out not in (None, True, False):
        errs.append("held_out: true or false (--held-out: the cart leaves out every item `hcb trade size` lists under "
                    "`held`)")
    got = None
    if "availability" in body:
        if picks:
            errs.append("availability: not with --member-picks (it says what the market sells of a cart you built)")
        got = cart_avail.rows_of(body["availability"], errs)
    if errs:
        raise Bad(errs)
    tid = t["id"]
    now = time.time()
    b = db.business(b["id"]) or b
    hin = held_in(portfolio._row(tid) or t, b)
    unseen = _held_unseen(ctx.get("run_id"), hin["keys"]) if held_out is True else hin["keys"]
    if hin["n"] and unseen:
        listed = ", ".join(unseen[:10]) + (" …" if len(unseen) > 10 else "")
        lead = (f"{_n(len(unseen), 'item')} of portfolio #{tid}'s selection became held after you last looked "
                f"({hin['where']}): {listed}" if held_out is True else
                f"{_n(hin['n'], 'item')} of portfolio #{tid}'s selection {'is' if hin['n'] == 1 else 'are'} held now "
                f"on this market account ({hin['where']}): {listed}")
        raise HTTPException(409, f"{lead}. The cart must leave them out — `hcb trade size --id {tid}` lists them "
                                 "under `held`; rebuild the cart without them, then report it again with --held-out")
    with db._write_lock:
        fresh = portfolio._row(tid)
        if not fresh or fresh["status"] not in portfolio.READY:
            raise HTTPException(409, f"portfolio #{tid} is {portfolio._short(fresh or t)} — leave its cart")
        sel = selection_sig(fresh)
        if sig.strip() != sel:
            raise HTTPException(409, f"the member chose another size meanwhile (now {sel}) — rebuild the cart for "
                                     f"`hcb trade size --id {tid}`")
        if picks and payer_refusal(b, fresh, ctx.get("run_id")) is None:
            raise HTTPException(409, "you pay this one: make a checkout that holds exactly the size and report its "
                                     "link, or `hcb blocked --reason need_user`")
        holds, cart = _holds(fresh)
        cart = dict(cart or {})
        if picks:
            ch = cart.get("changing")
            if isinstance(ch, dict):
                holds = ch.get("prev") if isinstance(ch.get("prev"), str) else None
            cart.update(holds=holds, pay={"sig": sel, "note": note.strip()[:1000], "by": "robot", "at": now},
                        changing=None)
        else:
            pay = cart.get("pay")
            keep = pay if isinstance(pay, dict) and pay.get("by") == caller.MEMBER and pay.get("sig") == sel else None
            cart = {"holds": sel, "pay": keep, "changing": None, "by": "robot", "run_id": ctx.get("run_id"), "at": now,
                    **({"how": cart["how"]} if cart.get("how") in ("robot", "browser") else {}),
                    **({"where": "browser"} if in_browser else {}),
                    **({"pay_by": cart["pay_by"]} if cart.get("pay_by") else {})}
        if hin["n"]:
            cart["held_out"] = {"keys": hin["keys"][:HELD_KEYS_MAX], "n": hin["n"], "where": hin["where"], "at": now}
        else:
            cart.pop("held_out", None)
        sets = f"json_set({_meta_json()}, '$.cart', json(?))"
        args: list = [db.jdump(cart)]
        if got is not None:
            avail, bad = cart_avail.build(fresh, b, got, set(hin["keys"]), ctx.get("run_id"), now)
            if bad:
                raise Bad(bad)
            sets = f"json_set({sets}, '$.{cart_avail.KEY}', json(?))"
            args.append(db.jdump(avail))
        if vu not in (None, ""):
            sets = f"json_set({sets}, '$.valid_until', ?)"
            args.append(vu)
        db.x(f"UPDATE trades SET meta={sets}, checkout_url=COALESCE(?, checkout_url), cart_url=COALESCE(?, cart_url), "
             "updated_at=? WHERE id=?", (*args, co, cu, now, tid))
    if co or cu:
        forget_cart_links()
    if co and fresh["status"] == "proposed":
        portfolio.move(tid, ("proposed",), "cart_ready")
    n = len(selection_keys(fresh))
    events.emit("supervisor", (f"the robot {'filled' if in_browser else 'built'} the cart of portfolio #{tid} for the "
                               f"size in use ({n} line{'s' if n != 1 else ''}"
                               + (", in the business's browser)" if in_browser else ")") if not picks else
                               f"the robot says the member keeps only the size at checkout (portfolio #{tid})"),
                business_id=b["id"], run_id=ctx.get("run_id"))
    _emit(ctx, "tool", f"portfolio #{tid}: the cart holds the size in use" + (" (member picks)" if picks else "")
          + (f" — {hin['n']} held item(s) left out" if hin["n"] else ""))
    note_held_checklist(b, portfolio._row(tid) or fresh)
    for panel in ("portfolios", "trades"):
        events.state(b["id"], panel)
    from . import autopay
    autopay.cart_changed(b, f"a cart was reported for portfolio #{tid}")
    t2 = portfolio._row(tid)
    if cart_avail.held(t2):
        autopay.unqueue(b, tid, "the market will not sell all of its cart: the member chooses first")
    from . import member_asks
    member_asks._guard("a portfolio", member_asks.portfolios, b, bid=b["id"])
    cs = cart_state(t2, b)
    cv = cart_view(t2, b, cs)
    reply = {"ok": True, "id": tid, "cart": {"state": cs["state"], "text": cv["text"] or cv["label"]},
             "ready_to_pay": size_reply(t2, b, ctx.get("run_id"))["ready_to_pay"]}
    from . import autopay
    if autopay.on(b) and autopay.may_pay(b, t2, cs) == "robot_browser":
        reply["note"] = ("The app's pay robot pays this cart in the business's browser with the member's checkout code "
                         "(autopilot): never pay it, never commit, never call the market's checkout API, add no pay "
                         "or grant checklist item — end your turn.")
        autopay.on_cart(b, t2)
    short = cart_avail.reply_note(t2)
    if short:
        reply["note"] = short
    return reply


def register_agent_commands() -> None:
    """`hcb trade size` and `hcb trade cart` (app.py calls it once, after every module is imported)."""
    from .agent_api import handler
    handler("trade_size")(_cmd_trade_size)
    handler("trade_cart")(_cmd_trade_cart)



def agents_line(b: dict) -> str:
    budget = budget_of(b)
    if budget is not None:
        text = (f"- Portfolio budget (the member's setting, Portfolios tab): **{money(budget)}** — the most one "
                "portfolio should cost; it wins over the description's budget_per_cycle. Propose P34's selection as it "
                "is: the app builds smaller sizes from your lines and the member chooses one (with autopilot ON the "
                "app applies the best size within the budget). Never drop lines or lower quantities for the budget "
                "yourself, and never ask the member how to size a portfolio or about its capital. Put `unit_cost` (and "
                "`unit_fee` when the market charges one per ordered unit) on every line. A cart — and any script that "
                "builds or refreshes one — holds exactly the size in use (`hcb trade size`); with autopilot ON never "
                "pay before `hcb trade size --id N` says `ready_to_pay` — a size the member chose, the app's size "
                "from a propose outside an Execute run, and any cart the member asked a robot to build or a cart robot "
                "rebuilt, the member pays.")
    else:
        text = ("- Portfolio size (the member's, Portfolios tab): the member may choose a smaller size of a portfolio, "
                "built by the app from your lines — never drop lines or lower quantities for its size yourself, never "
                "ask the member how to size one; a cart — and any script that builds or refreshes one — holds exactly "
                "the size in use (`hcb trade size`); with autopilot ON never pay before `hcb trade size --id N` says "
                "`ready_to_pay` — a size the member chose, and any cart the member asked a robot to build or a cart "
                "robot rebuilt, the member pays.")
    return textwrap.fill(text, width=115, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False)


def execute_lines(b: dict) -> str:
    """The Execute prompt's sizing lines (prompts._sizing_lines, right after the held block)."""
    budget = budget_of(b)
    if budget is not None:
        head = (f"PORTFOLIO BUDGET: {money(budget)} (the member's; Portfolios tab — it wins over the description's "
                "budget_per_cycle). Propose EVERY selected line as usual — never drop lines or lower quantities for "
                "it, never ask the member how to size a portfolio. With autopilot ON: propose BEFORE you build the "
                "market's cart (no `--checkout-url`), read the reply's `sizing` (no `sizing` in the reply → `hcb trade "
                "size --id N`), build the cart for exactly `sizing.selection.lines` (the full selection when it is "
                "null), report it with `hcb trade cart --id N --size <sizing.sig> --checkout-url URL --availability "
                "FILE`. With autopilot "
                "OFF: build the cart as usual; the member chooses a size and a robot then rebuilds the cart.")
    else:
        head = ("The member may size the portfolio in the app (Portfolios tab); never drop lines for its size "
                "yourself.")
    out = [head, "Give each line `unit_fee` when the market charges a fee per ordered unit, and `qty_options` when not "
                 "every whole quantity 1..qty can be ordered. A script that builds or refreshes a cart (a monitor, a "
                 "collector) builds the size in use: it reads `hcb trade size --id N`. An item the market marks sold "
                 "out, limited or unavailable is not `gone`: propose it, leave it in the cart and report `hcb trade "
                 "cart … --availability FILE` (skills/execution.md) — the app asks the member. `gone` is only a listing "
                 "that no longer exists."]
    try:
        from . import risk, risk_size
        rule = risk_size.rule_of(b)
        if rule["rule"] != "p34":
            out.insert(1, RISK_EXECUTE.format(rule=risk.value_words("size.rule", rule)))
    except Exception:
        pass
    from . import autopay
    if autopay.on(b):
        out.append(autopay.EXECUTE_LINE)
    elif b.get("autopilot"):
        out.append("RIGHT BEFORE PAYING: `hcb trade size --id N` must say `ready_to_pay: true` — only for a portfolio "
                   "no one sized or the size the app applied in YOUR propose (a size the member chose, and a cart the "
                   "member asked a robot to build, are the member's to pay); otherwise do what its `why` says "
                   "(rebuild the cart for its `selection` and report `hcb trade cart`, or stop) — never "
                   "pay. After paying: `hcb trade commit N --size SIG` with the `sig` of that check (the member may "
                   "have changed the size since: a refused commit means stop, `hcb blocked --reason need_user`).")
    return "\n" + "\n".join(textwrap.fill(x, width=115, break_long_words=False, break_on_hyphens=False)
                            for x in out) + "\n"


def robot_view(b: dict) -> dict:
    """`hcb whoami` → portfolio_budget (the autopilot limit in force while no budget is saved: _pending_limit)."""
    budget = budget_of(b)
    pending = _pending_limit(b) if budget is None else None
    if pending is not None:
        return {"value": pending, "label": money(pending), "rule": BUDGET_WORDS["pending_rule"], "pending": True,
                "over_ready": []}
    over = []
    if budget is not None:
        for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') ORDER BY id",
                      (b["id"],)):
            try:
                cx = context(r, b)
                size = active(cx["t"])
                total = float(size["total"]) if size else cx["full"]["total"]
                unknown = not size and cx["full"]["unknown"]
                if total > budget + EPS or unknown:
                    over.append({"id": r["id"], "total": round(total, 2), "total_unknown": unknown})
            except Exception:
                continue
    return {"value": budget, "label": money(budget) if budget is not None else "none",
            "rule": ("the most one portfolio should cost (the member's; it wins over budget_per_cycle): propose P34's "
                     "whole selection — the app sizes it; never pay a portfolio over it" if budget is not None else
                     "no budget: propose P34's whole selection; the member may size it in the app"),
            "over_ready": over}



def suggest_budget(text: Any) -> float | None:
    if not isinstance(text, str) or not text.strip():
        return None
    hits = [(m.start(), m) for rx in _BUDGET_RE for m in [rx.search(text)] if m]
    v = None
    if hits:
        m = min(hits, key=lambda h: h[0])[1]
        v = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
    elif _BARE_RE.match(text.strip()):
        v = float(text.strip().replace(",", ""))
    return v if v is not None and 0 < v <= BUDGET_MAX else None


def _clip(s: str, n: int = 90) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1].rstrip(" ,;:(") + "…"


def budget_view(b: dict) -> dict:
    """The Portfolios tab's budget control (the Risk tab draws the same one): the value, who set it, the description's suggestion, and that the budget here wins over the description's budget_per_cycle."""
    value = budget_of(b)
    required = _budget_required(b)
    meta = (b.get("meta") or {}).get("portfolio_budget_set")
    meta = meta if isinstance(meta, dict) else {}
    set_label = ""
    pending = _pending_limit(b) if value is None else None
    if pending is not None:
        value, set_label = pending, BUDGET_WORDS["pending"]
    elif value is not None and meta:
        who = "you" if meta.get("by_kind") == "member" else str(meta.get("by") or "an agent")
        set_label = f"set by {who} {_ago(meta.get('at'))}"
        if meta.get("why"):
            set_label += f" — {meta['why']}"
        if meta.get("copied_from"):
            src = db.q1("SELECT name FROM businesses WHERE id=?", (meta["copied_from"],))
            set_label += f" (copied from “{src['name']}”)" if src else " (copied with the clone)"
    desc = str((b.get("params") or {}).get("budget_per_cycle") or "").strip()
    sv = suggest_budget(desc)
    suggest = None
    if sv is not None and (value is None or abs(sv - value) > 0.005):
        suggest = {"value": sv, "text": f"Your description says “{_clip(desc, 60)}”", "button": f"Use {money(sv)}",
                   "tip": f"Fill the field with {money(sv)} (then press Save)."}
    described = None
    if value is not None and desc and (sv is None or abs(sv - value) > 0.005):
        described = f"Your description says “{_clip(desc)}” — the robots and the app use the budget here."
    return {"value": value, **{k: BUDGET_WORDS[k] for k in ("title", "label", "text", "placeholder", "invalid")},
            **({"text": BUDGET_WORDS["text_required"]} if required else {}),
            "set_label": set_label, "suggest": suggest, "described": described, "save": dict(BUDGET_WORDS["save"]),
            "clear": ({**BUDGET_WORDS["clear"], "tip": BUDGET_WORDS["required"]} if required else
                      dict(BUDGET_WORDS["clear"])) if value is not None else None,
            "required": required, "pending": pending is not None,
            "url": f"businesses/{b['id']}/portfolio-budget"}


def _pending_limit(b: dict) -> float | None:
    """The autopilot limit in force where no budget is saved yet (autopay._unrepaired: autopilot ON, a consent's limit the repair could not make the budget) — None otherwise."""
    try:
        from . import autopay
        return autopay._unrepaired(b)
    except Exception:
        return None


def _limit_follows(bid: str, new: float | None) -> None:
    """autopay.limit_follows: the consent's copy of the autopilot limit follows the budget."""
    try:
        from . import autopay
        autopay.limit_follows(bid, new)
    except Exception as e:
        events.emit("error", f"the autopilot limit did not follow the portfolio budget: {e}", business_id=bid)


def _budget_required(b: dict) -> bool:
    try:
        from . import autopay
        return autopay.budget_required(b)
    except Exception:
        return bool(b.get("autopilot"))


def set_budget(b: dict, body: Any, who: str, *, agent: bool) -> dict:
    """POST businesses/<id>/portfolio-budget {budget: number | null}."""
    from . import businesses, portfolio
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": ['the body must be a JSON object: {"budget": 500} or {"budget": null}']})
    errs = [f"{k}: unknown field (allowed: budget)" for k in body if k != "budget"]
    if "budget" not in body:
        errs.append("budget: required — a number above 0, or null for no budget")
    v = body.get("budget")
    new: float | None = None
    if v is not None:
        f = _num(v)
        if f is None:
            errs.append("budget: a number above 0, or null for no budget")
        elif f <= 0:
            errs.append("budget: a number above 0, or null for no budget")
        elif round(f, 2) < 0.01:
            errs.append("budget: at least $0.01, or null for no budget")
        elif f > BUDGET_MAX:
            errs.append(f"budget: at most {BUDGET_MAX:,}")
        else:
            new = round(f, 2)
    if errs:
        raise HTTPException(422, {"errors": errs})
    b = db.business(b["id"]) or b
    old = budget_of(b)
    if agent and ((old is not None and (new is None or new > old + 0.005))):
        name = b["name"]
        raise HTTPException(403, f"Only the member raises or removes the portfolio budget of “{name}” (Portfolios "
                                 f"tab): {_who_words(who)} may lower it, or set one where there is none.")
    if agent and b.get("risk_brief"):
        from . import risk_ladder
        capped = risk_ladder.budget_refusal(b, new, who)
        if capped:
            raise HTTPException(403, capped)
    if new is None and _budget_required(b):
        raise HTTPException(422, {"errors": [BUDGET_WORDS["required"]]})
    if (old is None and new is None) or (old is not None and new is not None and abs(old - new) < 0.005):
        _limit_follows(b["id"], new)
        return {"ok": True, "stored": "unchanged", "said": _budget_said(new, agent), "budget": budget_view(b),
                "applied": []}
    now = time.time()
    with db._write_lock:
        db.update_business(b["id"], portfolio_budget=new)
        db.merge_meta(b["id"], portfolio_budget_set={"by": who, "by_kind": "agent" if agent else "member", "at": now,
                                                     "prev": old})
        _limit_follows(b["id"], new)
    events.emit("supervisor", f"portfolio budget set to {money(new) if new is not None else 'none'} by {who} (was "
                              f"{money(old) if old is not None else 'none'})", business_id=b["id"])
    b = db.business(b["id"]) or b
    businesses.refresh_agent_files(b)
    applied: list[int] = []
    if not agent and b.get("autopilot") and new is not None:
        for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') ORDER BY id",
                      (b["id"],)):
            try:
                if apply_recommended(b, portfolio._parse(r)):
                    applied.append(r["id"])
            except HTTPException:
                continue
    for panel in ("portfolios", "business"):
        events.state(b["id"], panel)
    return {"ok": True, "stored": "applied", "said": _budget_said(new, agent), "budget": budget_view(b),
            "applied": applied}


def _budget_said(v: float | None, agent: bool) -> str:
    if v is None:
        return "No portfolio budget."
    if agent:
        return (f"Portfolio budget {money(v)} (set by your agent): portfolios proposed from now on are sized for it "
                "under autopilot; the ones already proposed keep their size — the member decides those.")
    return f"Portfolio budget {money(v)}: portfolios over it show the sizes that fit, and the robots are told."


def copy_budget(src: dict, nid: str) -> None:
    """businesses.clone: the clone keeps the source's budget (the stricter choice) and says where it came from."""
    v = budget_of(src)
    if v is None:
        return
    meta = (src.get("meta") or {}).get("portfolio_budget_set")
    db.update_business(nid, portfolio_budget=v)
    db.merge_meta(nid, portfolio_budget_set={**(meta if isinstance(meta, dict) else {"by": caller.MEMBER,
                                                                                      "by_kind": "member"}),
                                             "at": (meta or {}).get("at") if isinstance(meta, dict) else time.time(),
                                             "copied_from": src["id"]})



def screen(t: dict, b: dict) -> dict | None:
    from . import portfolio
    t = portfolio._parse(t)
    if t["status"] not in portfolio.READY:
        return None
    size = active(t)
    budget = budget_of(b)
    cx = context(t, b)
    unknown = not size and cx["full"]["unknown"]
    over = budget is not None and ((float(size["total"]) if size else cx["full"]["total"]) > budget + EPS or unknown)
    held = robot_refused(t)
    how, where = cart_how(t), cart_where(t)
    browser = how == "browser" or where == "browser"
    cs = cart_state(t, b) if (t.get("cart_url") or t.get("checkout_url") or size or held or browser) else None
    if not size and not over and not held and not browser and (cs is None or cs["state"] in ("none", "matches")):
        return None
    cv = cart_view(t, b, cs) if cs else None
    bline = None
    if cs and where == "browser" and cs["state"] in ("matches", "member_picks"):
        bline = ("filled in the business's browser by a cart robot (never paid by it): the member pays it there — "
                 "“Pay in the robot's browser”")
    elif cs and how == "browser" and cs["state"] == "rebuilding":
        bline = "a cart robot is filling it in the business's browser at the member's request (it stops before paying)"
    elif cs and how == "browser":
        bline = f"the member asked for it in the business's browser (cart {cs['state']})"
    return {"chosen": size.get("label") if size else None, "by": size.get("by") if size else None,
            "cart": cs["state"] if cs else "none", "cart_label": cv["label"] if cv else "",
            "cart_why": cv["text"] if cs and (cs["state"] in ("unknown", "stale") or held) else None,
            "over_budget": over, "total_unknown": uncounted_words(cx["pr"]) if unknown else None,
            "robot_refused": sorted(held) if held else None, "browser_cart": bline}


_FIRST_CART_SQL = ("(COALESCE(cart_url,'')='' AND COALESCE(checkout_url,'')='' AND (json_type({M}, '$.size') = 'object' "
                   "OR json_extract({M}, '$.size_cart.asked_at') IS NOT NULL OR json_type({M}, '$.cart.changing') = "
                   "'object'))")
NO_LOGIN_RE = re.compile(r"(?i)\bno login\b")


def _no_login_run(r: dict, t: dict) -> bool:
    how = (db.jload(r.get("meta"), {}) or {}).get("cart_how")
    return (r.get("signal") == "blocked" and str(r.get("signal_reason") or "").startswith("cant")
            and bool(NO_LOGIN_RE.search(str(r.get("summary") or "")))
            and (how == "browser" or (how is None and cart_how(t) == "browser")))


def _review_browser_logins(b: dict, runs: list[dict] | None = None) -> list[dict]:
    from . import placing, portfolio
    out = []
    runs = _active_runs(b["id"]) if runs is None else runs
    roles = db.q("SELECT DISTINCT role FROM runs WHERE business_id=? AND role LIKE ? AND signal='blocked' AND "
                 "signal_reason LIKE 'cant%'", (b["id"], CART_ROLE + ":%"))
    for row in roles:
        m = re.match(rf"^{CART_ROLE}:(\d+)$", row["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if not t or t["status"] not in portfolio.READY or t["business_id"] != b["id"]:
            continue
        if any(r.get("role") == row["role"] for r in runs):
            continue
        last = db.q("SELECT id, status, signal, signal_reason, summary, meta FROM runs WHERE business_id=? AND role=? "
                    "ORDER BY created_at DESC LIMIT 2", (b["id"], row["role"]))
        if len(last) < 2 or not all(_no_login_run(r, t) for r in last):
            continue
        if cart_state(t, b, runs)["state"] in ("matches", "rebuilding", "member_picks"):
            continue
        site, _src = placing.site_for(b, t)
        if site and placing.vault_entry(b, site):
            continue
        said = " ".join(str(last[0]["summary"]).split())[:200]
        out.append({"check": "portfolio_browser_cart_login", "problem": "The browser cart robot found no login for "
                    "the market's site", "evidence": f"portfolio #{t['id']}: the last 2 browser cart robots ended "
                    f"blocked — “{said}”",
                    "fix": f"none — add the site's login to the Vault (with the site's address), then press "
                           f"“{prepare_label(builds_carts(b))}” again on portfolio #{t['id']}'s card",
                    "applied": False})
    return out


def review_carts(b: dict, now: float, apply: bool, may_run: tuple[bool, str]) -> list[dict]:
    from . import portfolio
    out: list[dict] = []
    problem = "A cart does not hold the size you chose"
    first_problem = "A portfolio's cart is not built yet"
    M = _meta_json()
    rows = db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND "
                "((COALESCE(cart_url,'')!='' OR COALESCE(checkout_url,'')!='') OR " + _FIRST_CART_SQL.format(M=M)
                + ") ORDER BY id", (b["id"],))
    runs = _active_runs(b["id"]) if rows else []
    builds = None
    for r in rows:
        t = portfolio._parse(r)
        if robot_refused(t):
            continue
        link = bool(t.get("cart_url") or t.get("checkout_url"))
        how = cart_how(t)
        if not link and how != "browser":
            builds = builds_carts(b) if builds is None else builds
            if not builds:
                continue
        cs = cart_state(t, b, runs)
        if cs["state"] not in ("stale", "unknown", "none"):
            continue
        tid = t["id"]
        meta = t["meta"]
        sc = meta.get("size_cart") if isinstance(meta.get("size_cart"), dict) else {}
        same = sc.get("for") == cs["sel"]
        n = int(sc.get("n") or 0) if same else 0
        if cs["state"] == "none" and not (active(t) or (same and (sc.get("asked_at") or n))):
            continue
        last = max([float((meta.get(k) or {}).get("at") or 0) for k in ("size", "size_reset", "cart")
                    if isinstance(meta.get(k), dict)] or [0.0])
        if now - last < SIZE_CART_GRACE_S:
            continue
        holds = _holds_words(t, cs["holds"])
        what = "your size" if active(t) else "the full portfolio"
        if not link:
            prob = first_problem
            ev = (f"portfolio #{tid}: no cart link — the market's cart for {what} is not built yet"
                  if cs["state"] == "none" else f"portfolio #{tid}: {_unknown_words(cs.get('run'), first=True)}")
        else:
            prob = problem
            ev = (f"portfolio #{tid}: the market's cart still holds {holds}, not the size in use"
                  if cs["state"] == "stale" else f"portfolio #{tid}: {_unknown_words(cs.get('run'))}")
        hand = sc.get("by_hand") if same and isinstance(sc.get("by_hand"), dict) else None
        if hand:
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev,
                        "fix": f"none — the robot could not build it: checklist item #{hand.get('task')} says what to "
                               "do instead (no robot is sent again unless you ask)", "applied": False})
            continue
        q = _cart_question(b["id"], tid)
        if q:
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev,
                        "fix": f"none — waiting for your answer to “{str(q['title'])[:120]}”", "applied": False})
            continue
        if _busy(runs, tid, how, b["id"]):
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev,
                        "fix": ("none — a robot builds this cart once the robot now working on this business finishes"
                                if not link else "none — a robot rebuilds this cart once the robot now working on this "
                                                 "business finishes"), "applied": False})
            continue
        ok, why = may_run
        if not ok:
            told = same and sc.get("told_at")
            if apply and not told:
                db.notify(b["id"], "warn", (f"“{b['name']}”: the market's cart of portfolio #{tid} is not built yet — "
                                            f"robots cannot run now ({why}); ask for it again once they can") if not link
                          else f"“{b['name']}”: the cart of portfolio #{tid} still holds {holds}, not the size you "
                               f"chose — {SELF_PAY}, or wait for a robot ({why})")
                _size_cart_set(tid, cs["sel"], told_at=now)
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev + f"; robots cannot run now "
                        f"({why})", "fix": "none — told you" if told or not apply else "told you", "applied": False})
            continue
        if n < SIZE_CART_TRIES and now - float((sc.get("at") or 0) if same else 0) >= SIZE_CART_RETRY_S:
            res = queue_cart_robot(b, t)[0] if apply else "queued"
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev + f"; robots tried {n} time"
                        f"{'s' if n != 1 else ''}", "fix": ((f"asked a robot to build the cart of portfolio #{tid} "
                                                             f"({what})") if not link else
                                                            ("asked a robot again to rebuild the cart of portfolio "
                                                             f"#{tid} at the size you chose")) if res == "queued" else
                        f"none — {res}", "applied": apply and res == "queued"})
            continue
        if n < SIZE_CART_TRIES:
            out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev + "; a robot was asked "
                        f"{_ago(sc.get('at'))}", "fix": "none — asked again later", "applied": False})
            continue
        told = sc.get("told_at")
        if apply and not told:
            db.notify(b["id"], "warn", (f"“{b['name']}”: the robot could not build the cart of portfolio #{tid} — ask "
                                        f"the robot again, or “{prepare_label(builds_carts(b))}” on its card") if not
                      link else
                      f"“{b['name']}”: the robot could not rebuild the cart of portfolio #{tid} at your size — adjust "
                      "it at checkout yourself (the card lists your size's lines), ask the robot again, or go back to "
                      "the full portfolio")
            _size_cart_set(tid, cs["sel"], told_at=now)
        out.append({"check": "portfolio_cart_size", "problem": prob, "evidence": ev + f"; robots tried {n} times",
                    "fix": "told you" if not told else "none — you were told", "applied": False})
    out += _review_browser_logins(b, runs if rows else None)
    for r in db.q("SELECT id, role FROM runs WHERE business_id=? AND role LIKE ? AND status IN ('queued','running')",
                  (b["id"], CART_ROLE + ":%")):
        m = re.match(rf"^{CART_ROLE}:(\d+)$", r["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if t and t["status"] not in portfolio.READY:
            if apply:
                stop_cart_robot(b, t["id"], f"portfolio #{t['id']} is {portfolio._short(t)}")
            out.append({"check": "portfolio_cart_size", "problem": "A robot rebuilds the cart of a portfolio that is "
                        "no longer ready", "evidence": f"portfolio #{t['id']} is {portfolio._short(t)}",
                        "fix": "stopped that robot", "applied": apply})
    for q in db.q("SELECT q.id, r.role FROM tasks q JOIN runs r ON r.id=q.run_id WHERE q.business_id=? AND "
                  "q.list='question' AND q.status='open' AND r.role LIKE ?", (b["id"], CART_ROLE + ":%")):
        m = re.match(rf"^{CART_ROLE}:(\d+)$", q["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if t and t["status"] not in portfolio.READY:
            if apply:
                stop_cart_robot(b, t["id"], f"portfolio #{t['id']} {portfolio._short(t)}")
            out.append({"check": "portfolio_cart_size", "problem": "A cart robot's question outlived its portfolio",
                        "evidence": f"question #{q['id']}; portfolio #{t['id']} is {portfolio._short(t)}",
                        "fix": "put it away", "applied": apply})
    return out


def _size_cart_set(tid: int, sel: str, **kv: Any) -> None:
    """One key of meta.size_cart, for this selection (a new one starts at n = 0), in one statement."""
    from . import portfolio
    with db._write_lock:
        t = portfolio._row(tid)
        if not t:
            return
        sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
        if sc.get("for") != sel:
            sc = {"for": sel, "run_id": None, "at": None, "n": 0, "told_at": None, "asked_at": None}
        sc = {**sc, **kv}
        db.x(f"UPDATE trades SET meta=json_set({_meta_json()}, '$.size_cart', json(?)) WHERE id=?", (db.jdump(sc), tid))


def review_budget(b: dict, now: float, apply: bool) -> list[dict]:
    from . import portfolio
    budget = budget_of(b)
    if budget is None or not b.get("autopilot"):
        return []
    out = []
    problem = "A portfolio costs more than your budget"
    for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') ORDER BY id",
                  (b["id"],)):
        t = portfolio._parse(r)
        size = active(t)
        if (size and size.get("by_kind") == "member") or robot_refused(t):
            continue
        cx = context(t, b)
        total = float(size["total"]) if size else cx["full"]["total"]
        if not size and cx["full"]["unknown"]:
            out.append({"check": "portfolio_over_budget", "problem": problem,
                        "evidence": f"portfolio #{t['id']}'s total cannot be checked against your {money(budget)} "
                                    f"budget: {uncounted_words(cx['pr'])}",
                        "fix": "none — the robot will not pay it (its total is unknown); the member decides on its "
                               "card", "applied": False})
            continue
        if total <= budget + EPS:
            continue
        ev = f"portfolio #{t['id']} costs {money(round(total, 2))}, over your {money(budget)} budget"
        new = apply_recommended(b, t) if apply else None
        if new:
            out.append({"check": "portfolio_over_budget", "problem": problem, "evidence": ev,
                        "fix": f"applied the best size within your {money(budget)} budget: {new['label']} — "
                               f"{_n(new['n_lines'], 'item')}, {money(new['total'])}", "applied": True})
        else:
            out.append({"check": "portfolio_over_budget", "problem": problem, "evidence": ev,
                        "fix": "none — the robot will not pay it (over the budget); the member decides on its card",
                        "applied": False})
    return out


def review_refused(b: dict, now: float, apply: bool) -> list[dict]:
    from . import portfolio
    out = []
    for r in db.q("SELECT * FROM trades WHERE business_id=? AND status IN ('proposed','cart_ready') AND "
                  f"json_type({_meta_json()}, '$.robot_commit_refused') = 'object' ORDER BY id", (b["id"],)):
        t = portfolio._parse(r)
        held = robot_refused(t)
        if not held:
            continue
        reason, at = _latest_refusal(held)
        out.append({"check": "portfolio_robot_refused", "problem": "A robot may already have paid a portfolio",
                    "evidence": f"portfolio #{t['id']}: the robot's commit was refused {_ago(at)} — "
                                f"{_refused_why(reason, budget_of(b))}",
                    "fix": "none — no robot pays it or rebuilds its cart until you check the market's orders: “I "
                           f"placed this order” with what was paid, or “{NOT_PAID['label']}” on its card",
                    "applied": False})
    return out


_tick_at = 0.0


def tick(now: float | None = None) -> None:
    global _tick_at
    from . import portfolio
    now = time.time() if now is None else now
    if now - _tick_at < TICK_S:
        return
    _tick_at = now
    try:
        portfolio.retire_pending(now)
    except Exception as e:
        events.emit("error", f"the replaced portfolios were not retired: {e}")
    for r in db.q("SELECT r.id, r.business_id, r.role FROM runs r WHERE r.status IN ('queued','running') AND "
                  "r.role LIKE ?", (CART_ROLE + ":%",)):
        m = re.match(rf"^{CART_ROLE}:(\d+)$", r["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if t and t["status"] not in portfolio.READY:
            b = db.business(r["business_id"])
            if b:
                stop_cart_robot(b, t["id"], f"portfolio #{t['id']} is {portfolio._short(t)}")
    for q in db.q("SELECT q.business_id, r.role FROM tasks q JOIN runs r ON r.id=q.run_id WHERE q.list='question' AND "
                  "q.status='open' AND r.role LIKE ?", (CART_ROLE + ":%",)):
        m = re.match(rf"^{CART_ROLE}:(\d+)$", q["role"] or "")
        t = portfolio._row(int(m.group(1))) if m else None
        if t and t["status"] not in portfolio.READY:
            b = db.business(q["business_id"])
            if b:
                stop_cart_robot(b, t["id"], f"portfolio #{t['id']} {portfolio._short(t)}")
    M = _meta_json()
    builds: dict[str, bool] = {}
    for r in db.q(f"SELECT * FROM trades WHERE status IN ('proposed','cart_ready') AND (((COALESCE(cart_url,'')!='' OR "
                  f"COALESCE(checkout_url,'')!='') AND (json_type({M}, '$.size') IS NOT NULL OR "
                  f"json_type({M}, '$.size_reset') IS NOT NULL OR json_type({M}, '$.cart') IS NOT NULL)) OR "
                  + _FIRST_CART_SQL.format(M=M) + ")"):
        b = db.business(r["business_id"])
        if not b or b["status"] == "archived":
            continue
        t = portfolio._parse(r)
        link = bool(t.get("cart_url") or t.get("checkout_url"))
        if not link and cart_how(t) != "browser":
            if b["id"] not in builds:
                builds[b["id"]] = builds_carts(b)
            if not builds[b["id"]]:
                continue
        cs = cart_state(t, b)
        if cs["state"] not in ("stale", "unknown", "none"):
            continue
        sc = t["meta"].get("size_cart") if isinstance(t["meta"].get("size_cart"), dict) else {}
        same = sc.get("for") == cs["sel"]
        asked = bool(same and sc.get("asked_at"))
        if cs["state"] == "none" and not (asked or active(t)):
            continue
        if asked or not (same and int(sc.get("n") or 0)):
            queue_cart_robot(b, t, asked=asked)
    try:
        from . import autopay
        autopay.tick(now)
    except Exception as e:
        events.emit("error", f"the pay robots' tick failed: {e}")



def _trade(tid: int) -> dict:
    from . import portfolio
    t = portfolio._row(tid)
    if not t:
        raise HTTPException(404, f"no portfolio #{tid}")
    return t


@router.get("/api/portfolios/{tid}/sizing")
def get_sizing(tid: int):
    t = _trade(tid)
    return sizing_view(t, db.business(t["business_id"]))


@router.get("/api/portfolios/{tid}/sizing/points/{pid}")
def get_sizing_point(tid: int, pid: str):
    t = _trade(tid)
    return point_view(t, db.business(t["business_id"]), pid)


@router.get("/api/businesses/{bid}/portfolio-budget")
def get_budget(bid: str):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return {"budget": budget_view(b)}


@router.post("/api/businesses/{bid}/portfolio-budget")
def post_budget(bid: str, request: Request, body: Any = Body(default=None)):
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    c = caller.of(request)
    return set_budget(b, {} if body is None else body, c["label"], agent=c["agent"])
