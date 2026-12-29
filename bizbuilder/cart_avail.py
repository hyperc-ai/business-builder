"""What the market will really sell of a portfolio's cart — and the member's choice when that is not everything."""
from __future__ import annotations

import math
import time
import urllib.parse
from typing import Any

from . import caller, config, db, events

KEY = "market_avail"
POINT, SERIES = "av", "available"
ROW_ERRORS = 20
WORDS = {
    "point": "Only the items the market sells now",
    "legend": "Square: what the market sells now",
    "title_some": "{market} will sell you only {m} of the {n} items in portfolio #{id}: what do you want to do?",
    "title_none": "{market} will sell you none of the {n} items in portfolio #{id} now: what do you want to do?",
    "title_one": "{market} will not sell you all of portfolio #{id}: what do you want to do?",
    "title_less": "{market} will sell you less than portfolio #{id} asks for: what do you want to do?",
    "lead_some": "**{market} will sell you only {m} of these {n} items{money}.**{part}",
    "lead_none": "**{market} will sell you none of these {n} items{money}.**",
    "lead_less": "**{market} will sell you all {n} items{money}, but {p} of them only in a smaller quantity.**",
    "lead_one_none": "**{market} will not sell you this item{money}.**",
    "lead_one_less": "**{market} will sell you this item{money} only in a smaller quantity.**",
    "for_money": " for real money",
    "now": " now",
    "part": " {p} of the {m} only in a smaller quantity.",
    "part_one": " And that one only in a smaller quantity.",
    "part_all": " All of them only in a smaller quantity.",
    "lots": " Only {k} of them can be ordered in the quantity it sells.",
    "figures": " The smaller cart costs {cost}. Expected profit for it: {profit} (the whole portfolio: {full}).",
    "worse": "\n\nBe careful: the items still for sale may be the worse ones. The forecast was made for the whole "
             "portfolio and does not hold for a part of it.",
    "why_all_code": "\n* **{all}**: the cart stays as it is. Enter your test code before you press Pay: the market then "
                    "orders all of it and charges no money. Without the code you pay real money and get only what is "
                    "for sale.",
    "why_all": "\n* **{all}**: the cart stays as it is and you decide at the checkout. If you pay now, you get only what "
               "is for sale.",
    "why_keep": "\n* **{keep}**: a robot takes the others out of the cart.{pays}",
    "why_keep_both": "\n* **{keep}**: a robot takes the others out of the cart and lowers the quantities.{pays}",
    "why_keep_less": "\n* **{keep}**: a robot lowers the quantities in the cart.{pays}",
    "keep_you": " Then you pay it.",
    "keep_usual": " Then the smaller cart is paid as usual: by you, or by the app's pay robot when autopilot pays your "
                  "carts.",
    "why_drop": "\n* **{drop}**: the portfolio is closed and nothing is bought.",
    "why_list": "\n\nNo robot pays this cart until you choose.",
    "all_code": "Keep all {n}, I'll pay with a test code",
    "all": "Keep all {n}, I'll decide at the checkout",
    "all_one_code": "Keep the whole cart, I'll pay with a test code",
    "all_one": "Keep the whole cart, I'll decide at the checkout",
    "keep_whole": "Keep only the {m} available items",
    "keep_one": "Keep only the 1 available item",
    "keep_less": "Keep only the quantities it sells",
    "keep_lots": "Keep only the {m} items that can be ordered",
    "keep_lots_one": "Keep only the 1 item that can be ordered",
    "drop": "Don't place this portfolio",
    "bell": "“{name}”: the market will not sell all of portfolio #{id}. Choose what happens to it.",
    "dismiss": "This question stays until you choose: the cart is not ready to be paid as it is. If you want none of "
               "it, choose “{drop}”.",
    "said_all_code": "Kept: the whole cart of portfolio #{id} stays. Enter your test code before you press Pay.",
    "said_all": "Kept: the whole cart of portfolio #{id} stays. You pay it at the market.",
    "said_drop": "Portfolio #{id} is closed. Nothing was bought.",
    "changed": "the cart or its size changed meanwhile. The page shows how it stands now",
    "first": "Answer the question on this portfolio's card first: the market will not sell all of its cart.",
    "no_keep": "that smaller size cannot be built any more. Choose one of the other answers",
    "label_ask": "The market will not sell all of this cart",
    "text_ask": "It sells {what}. Answer the question on this card before you pay.",
    "link": "Open checkout (not everything is for sale) ↗",
    "link_tip": "Answer the question on this card first: if you pay now, you get {what}.",
    "text_kept": "It sells {what} now; you chose to keep all of it in the cart.",
    "note_ask": "Not everything in this cart is for sale",
    "note_ask_text": "The market sells {what}. Choose above what you want before you pay.",
    "note_code": "Enter your test code before you press Pay",
    "note_code_text": "Without it, you pay real money and get {what}.",
    "note_all": "Not everything in this cart is for sale",
    "note_all_text": "If you pay now, you get {what}.",
    "next_code": "Open the checkout and enter your test code before you press Pay: without it you pay real money "
                 "and get {what}. Then press “I placed this order”.",
    "next_all": "The market sells {what} now. Pay at the market what you want, then press “I placed this order” with "
                "what you got.",
    "step_choose": "Answer the question on this card: the market will not sell all of this cart.",
    "step_code": "Have your test code ready: enter it on the checkout page before you press Pay.",
    "commit": " The market did not sell all of this cart for real money: record only what you really got (with a test "
              "code, that is all of it).",
    "commit_plain": " The market did not sell all of this cart: record only what you really got.",
    "what_none": "none of the {n} items{money}",
    "what_some": "{m} of the {n} items{money}",
    "what_part": "{m} of the {n} items{money} ({p} of them in a smaller quantity)",
    "what_less": "all {n} items{money}, but {p} of them in a smaller quantity",
    "what_one_none": "nothing of it{money}",
    "what_one_less": "the item{money}, but in a smaller quantity",
}
ROBOT_KEPT = ("the market will not sell everything in this cart, and the member keeps all of it to pay it themselves: never "
              "pay, never commit, never drop or swap an item")
ROBOT = ("the market will not sell everything in this cart, and the member has not chosen yet what to do (the app asked "
         "them): never pay, never commit, never drop or swap an item")
REPLY = ("The market will not sell everything in this cart ({what}). The app has asked the member what to do: leave the "
         "cart as it is, never pay or commit it, add no pay item to the checklist, ask nothing yourself, and end your "
         "turn.")
REPLY_KEPT = ("The market will not sell everything in this cart ({what}); the member knows and keeps all of it. Leave "
              "the cart as it is and never pay it.")



def _meta(t: dict) -> dict:
    m = t.get("meta")
    if not isinstance(m, dict):
        m = db.jload(m, {})
    return m if isinstance(m, dict) else {}


def _qty(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def record(t: dict) -> dict | None:
    """The record when it is about the selection in use and can be read; None otherwise."""
    from . import sizing
    r = _meta(t).get(KEY)
    return r if isinstance(r, dict) and _readable(r) and r["sig"] == sizing.selection_sig(t) else None


def _readable(r: dict) -> bool:
    return (isinstance(r.get("sig"), str) and isinstance(r.get("short"), dict)
            and isinstance(r.get("n"), int) and all(_qty(q) is not None for q in r["short"].values()))


def held(t: dict | None) -> bool:
    """The market will not sell all of this cart and the member has not chosen: no robot pays it."""
    if not t:
        return False
    r = _meta(t).get(KEY)
    if r is None:
        return False
    if not isinstance(r, dict) or not _readable(r):
        return True
    from . import sizing
    return r["sig"] == sizing.selection_sig(t) and bool(r["short"]) and not _chosen(r)


def _chosen(r: dict) -> dict | None:
    c = r.get("choice")
    return c if isinstance(c, dict) and c.get("kind") == "all" else None


def asks(t: dict | None) -> dict | None:
    """The record while its question waits for the member: the portfolio is ready, the cart holds the size in use, and no robot may have paid it already (that question comes first: sizing.robot_refused)."""
    from . import portfolio, sizing
    if not t or t.get("status") not in portfolio.READY or not held(t) or sizing.robot_refused(t):
        return None
    r = record(t)
    return r if r and sizing._holds(t)[0] == r["sig"] else None


def _keeps(t: dict) -> dict | None:
    r = record(t)
    return r if r and r["short"] and _chosen(r) else None


def kept(t: dict) -> dict | None:
    from . import sizing
    return None if sizing.robot_refused(t) else _keeps(t)


def keep_of(t: dict) -> dict[str, float] | None:
    from . import sizing
    r = _meta(t).get(KEY)
    k = r.get("keep") if isinstance(r, dict) else None
    if not (isinstance(k, dict) and k):
        s = sizing.active(t)
        if not s or s.get("series") != SERIES:
            return None
        k = {str(x.get("key")): x.get("qty") for x in s.get("lines") or [] if isinstance(x, dict)}
    out = {str(key): q for key, v in k.items() if (q := _qty(v)) is not None and q > 0}
    return out or None



def rows_of(raw: Any, errs: list[str]) -> dict[str, float]:
    from . import sizing
    if isinstance(raw, dict):
        extra = [k for k in raw if k != "lines"]
        if extra or "lines" not in raw:
            errs.append('availability: {"lines": [{"key": …, "available_qty": …}, …]} or that list alone')
            return {}
        raw = raw["lines"]
    if not isinstance(raw, list) or not raw:
        errs.append("availability: a list with one {key, available_qty} for EVERY line of the cart (0 for a line the "
                    "market does not sell)")
        return {}
    if len(raw) > sizing.MAX_LINES:
        errs.append(f"availability: at most {sizing.MAX_LINES:,} lines")
        return {}
    out: dict[str, float] = {}
    bad: list[str] = []
    for i, r in enumerate(raw):
        at = f"availability[{i}]"
        if not isinstance(r, dict):
            bad.append(f"{at}: an object {{key, available_qty}}")
            continue
        bad += [f"{at}.{f}: unknown field (allowed: key, available_qty, unavailable_qty)" for f in r
                if f not in ("key", "available_qty", "unavailable_qty")]
        k = r.get("key")
        q, u = _qty(r.get("available_qty")), r.get("unavailable_qty")
        if k in (None, "") or isinstance(k, (bool, list, dict)):
            bad.append(f"{at}.key: required — the line's key in `hcb trade size`")
            continue
        k = str(k)
        if k in out:
            bad.append(f"{at}.key: “{k[:60]}” is listed twice")
        if q is None or q < 0:
            bad.append(f"{at}.available_qty: a number, 0 or more — how many the market sells of “{k[:60]}” now")
        if u is not None and (_qty(u) is None or u < 0):
            bad.append(f"{at}.unavailable_qty: a number, 0 or more (or leave it out)")
        out.setdefault(k, q if q is not None and q >= 0 else 0.0)
    if bad:
        errs += bad[:ROW_ERRORS] + ([f"availability: … and {len(bad) - ROW_ERRORS} more problems"]
                                    if len(bad) > ROW_ERRORS else [])
    return out


def wanted(t: dict, left_out: set[str] | None = None) -> dict[str, float]:
    """{key: qty} the cart holds: the size in use, or every line, less the held items it leaves out."""
    from . import sizing
    s = sizing.active(t)
    want = ({str(r.get("key")): sizing._loose(r.get("qty")) or 0.0 for r in s.get("lines") or [] if isinstance(r, dict)}
            if s else sizing.key_qty(t))
    return {k: q for k, q in want.items() if q > 0 and k not in (left_out or set())}


def build(t: dict, b: dict, got: dict[str, float], left_out: set[str], run_id: str | None,
          now: float) -> tuple[dict | None, list[str]]:
    from . import sizing
    want = wanted(t, left_out)
    errs = []
    gone = [k for k in want if k not in got]
    if gone:
        errs.append(f"availability: {len(gone)} of the cart's {sizing._n(len(want), 'line')} "
                    f"{'is' if len(gone) == 1 else 'are'} missing: {_some(gone)} — give every line (0 when the market "
                    "sells none of it)")
    odd = [k for k in got if k not in want]
    if odd:
        errs.append(f"availability: not a line of this cart: {_some(odd)} (`hcb trade size --id {t['id']}` → `lines`)")
    if errs:
        return None, errs
    short = {k: _tidy(min(got[k], q)) for k, q in want.items() if got[k] < q - sizing.EPS}
    sig = sizing.selection_sig(t)
    old = record(t)
    choice = _chosen(old) if old and old["short"] == short and short else None
    return {"sig": sig, "at": now, "run_id": run_id, "n": len(want), "short": short,
            "keep": _keep(t, b, want, got) if short else {}, "choice": choice}, []


def _some(keys: list[str]) -> str:
    return ", ".join(k[:60] for k in keys[:10]) + (f", … {len(keys) - 10} more" if len(keys) > 10 else "")


def _tidy(v: float) -> float | int:
    return int(v) if v == int(v) else v


def _keep(t: dict, b: dict, want: dict[str, float], got: dict[str, float]) -> dict[str, float]:
    from . import sizing
    cx = sizing.context(t, b)
    lots = bool((cx.get("risk") or {}).get("one_lot"))
    out: dict[str, float] = {}
    for k, w in want.items():
        x = cx["pr"]["by_key"].get(k)
        top = min(w, got[k])
        if x is None or top <= 0:
            continue
        if top >= w - sizing.EPS:
            q = w
        elif lots or w > x.Q + sizing.EPS:
            q = math.floor(top / x.Q + sizing.EPS) * x.Q
        else:
            q = sizing._largest(x.O, lambda o: o <= top + sizing.EPS) or 0.0
        if q > 0:
            out[k] = _tidy(q)
    return out


def kept_refusal(t: dict | None) -> str | None:
    return ROBOT_KEPT if t and _keeps(t) else None


def refusal(t: dict | None) -> str | None:
    """sizing.payer_refusal: why no robot pays this portfolio now (None: this module does not hold it)."""
    return ROBOT if held(t) else None


def reply_note(t: dict) -> str:
    r = record(t)
    if not r or not r["short"]:
        return ""
    return (REPLY_KEPT if _chosen(r) else REPLY).format(what="it sells " + what(r))



def counts(r: dict) -> tuple[int, int, int]:
    """(lines, lines the market sells any of, of those the ones in a smaller quantity)."""
    none = sum(1 for q in r["short"].values() if not q)
    return r["n"], r["n"] - none, len(r["short"]) - none


def what(r: dict, money: str = "") -> str:
    n, m, p = counts(r)
    if n == 1:
        return WORDS["what_one_less" if m else "what_one_none"].format(money=money)
    key = "what_none" if not m else "what_less" if m == n else "what_part" if p else "what_some"
    return WORDS[key].format(n=n, m=m, p=p, money=money)


def got(r: dict) -> str:
    n, m, _ = counts(r)
    return ("only " if 0 < m < n else "") + what(r)


def market(b: dict, t: dict | None = None) -> str:
    from . import autopay
    pol = _code_policy(b, t)
    if pol:
        return autopay.market_name(b, pol)
    try:
        from . import markets
        name = str((markets.get(b.get("market_id")) or {}).get("name") or "").strip()
    except Exception:
        name = ""
    return name or "The market"


def _code_policy(b: dict, t: dict | None) -> dict | None:
    from . import autopay, browser
    pol = autopay.policy(b)
    if pol or not t:
        return pol
    link = str(t.get("checkout_url") or t.get("cart_url") or "")
    host = browser.host_of(link) if link else ""
    home = browser.host_of(config.T5MARKET_URL)
    known = autopay.DEFAULT_POLICIES["t5market"]
    if host and home and browser.same_site(host, home) and urllib.parse.urlsplit(link).scheme in ("http", "https"):
        return known
    return None


def takes_code(b: dict, t: dict) -> bool:
    try:
        return _code_policy(b, t) is not None
    except Exception:
        return False


def _point(b: dict, t: dict) -> tuple[dict | None, dict]:
    from . import sizing
    cx = sizing.context(t, b)
    bt = sizing.built(cx)
    p = sizing.resolve(bt, POINT) if bt["offered"] else None
    return (p if p and p["sig"] != cx["sel"] else None), cx


def options(b: dict, t: dict, r: dict, p: dict | None) -> dict[str, str]:
    """{all | keep | drop: the answer's words}, in the order shown."""
    n, m, part = counts(r)
    out = {"all": WORDS[("all_one" if n == 1 else "all") + ("_code" if takes_code(b, t) else "")].format(n=n)}
    if p:
        k = int(p["n_lines"])
        if k == n:
            out["keep"] = WORDS["keep_less"]
        else:
            out["keep"] = WORDS[("keep_lots" + ("_one" if k == 1 else "")) if k < m else
                                "keep_one" if k == 1 else "keep_whole"].format(m=k)
    out["drop"] = WORDS["drop"]
    return out


def question(b: dict, t: dict, r: dict) -> dict:
    """The question's words (member_asks adds its links): {title, body, options, about}."""
    from . import sizing
    n, m, part = counts(r)
    p, cx = _point(b, t)
    opts = options(b, t, r, p)
    code = takes_code(b, t)
    kind = "none" if not m else "less" if m == n else "some"
    name = market(b, t)
    lead = "lead_" + (("one_less" if m else "one_none") if n == 1 else kind)
    body = WORDS[lead].format(market=name, n=n, m=m, p=part, money=WORDS["for_money" if code else "now"],
                                        part=WORDS["part_one" if m == 1 else "part_all" if part == m else "part"].format(
                                            p=part, m=m) if part else "")
    if p:
        if p["n_lines"] < m:
            body += WORDS["lots"].format(k=p["n_lines"])
        size = sizing.active(t)
        full = float((size or {}).get("expected_profit") or 0) if size else cx["full"]["expected_profit"]
        body += WORDS["figures"].format(cost=sizing.money(round(p["total"], 2)),
                                        profit=sizing._profit_words(p["expected_profit"], p["exact"]),
                                        full=sizing.money(round(full, 2)))
    if m and n > 1:
        body += WORDS["worse"]
    body += "\n" + WORDS["why_all_code" if code else "why_all"].format(all=opts["all"])
    if "keep" in opts:
        from . import autopay
        body += WORDS["why_keep_less" if p["n_lines"] == n else
                      "why_keep_both" if any(k in r["short"] for k in r["keep"]) else "why_keep"].format(
            keep=opts["keep"], pays=WORDS["keep_usual" if autopay.policy(b) else "keep_you"])
    body += WORDS["why_drop"].format(drop=opts["drop"]) + WORDS["why_list"]
    return {"title": WORDS["title_" + ("one" if n == 1 else kind)].format(market=name, n=n, m=m, id=t["id"]), "body": body,
            "options": list(opts.values()), "about": about(r)}


def about(r: dict) -> str:
    return db.jdump([r["sig"], sorted([k, float(q)] for k, q in r["short"].items())])


def cart_words(b: dict, t: dict, cs: dict, out: dict) -> dict:
    """sizing.cart_view's words for a cart that holds the size in use while the market does not sell all of it."""
    if cs.get("state") not in ("matches", "member_picks") or out.get("held"):
        return out
    if r := asks(t):
        w = what(r)
        return {**out, "label": WORDS["label_ask"], "text": WORDS["text_ask"].format(what=w), "in_sync": False,
                "link_label": WORDS["link"], "link_tip": WORDS["link_tip"].format(what=got(r))}
    if r := kept(t):
        said = WORDS["text_kept"].format(what=what(r))
        return {**out, "text": f"{out.get('text')} {said}".strip()}
    return out


def note(b: dict, t: dict, cs: dict | None) -> dict | None:
    """The card's banner right above the checkout buttons (`cart_choice`): what to know before paying."""
    from . import autopay, portfolio
    try:
        if t.get("status") not in portfolio.READY:
            return None
        if r := asks(t):
            return {"level": "warn", "label": WORDS["note_ask"], "text": WORDS["note_ask_text"].format(
                what=what(r, WORDS["for_money"] if takes_code(b, t) else ""))}
        if (r := kept(t)) and _there(cs) and autopay.who_pays(b, t, cs) != "robot_browser":
            key = "note_code" if _chosen(r).get("code") else "note_all"
            return {"level": "warn", "label": WORDS[key], "text": WORDS[key + "_text"].format(what=got(r))}
    except Exception as e:
        events.emit("error", f"portfolio #{t.get('id')}: what the market sells of its cart could not be shown "
                             f"({type(e).__name__}: {str(e)[:160]})", business_id=b.get("id"))
    return None


def _there(cs: dict | None) -> bool:
    """The market's cart holds the size in use, and no robot is changing it."""
    return bool(cs) and cs.get("state") == "matches"


def next_step(t: dict, cs: dict | None) -> str | None:
    """The card's next step for a cart the member keeps whole (None: the usual words)."""
    r = kept(t) if _there(cs) else None
    if not r:
        return None
    return WORDS["next_code"].format(what=got(r)) if _chosen(r).get("code") else WORDS["next_all"].format(what=what(r))


def step(t: dict, cs: dict | None) -> str:
    if asks(t):
        return WORDS["step_choose"]
    return WORDS["step_code"] if _there(cs) and (_chosen(kept(t) or {}) or {}).get("code") else ""


def commit_words(t: dict) -> str:
    r = record(t)
    if not r or not r["short"]:
        return ""
    return WORDS["commit" if (_chosen(r) or {}).get("code") else "commit_plain"]



def keep_all(b: dict, t: dict, seen: str) -> str:
    from fastapi import HTTPException

    from . import autopay, member_asks, member_tasks, portfolio, sizing
    code = takes_code(b, t)
    autopay.op_pay_by(b, t, "pay_myself")
    with db._write_lock:
        fresh = portfolio._row(t["id"])
        r = asks(fresh)
        if not r or member_tasks.about_of(about(r)) != seen:
            raise HTTPException(409, WORDS["changed"])
        r = {**r, "choice": {"kind": "all", "code": code, "by": caller.MEMBER, "at": time.time()}}
        db.x(f"UPDATE trades SET meta=json_set({sizing._meta_json()}, '$.{KEY}', json(?)), updated_at=? WHERE id=?",
             (db.jdump(r), time.time(), t["id"]))
    member_asks._guard("a portfolio", member_asks.portfolios, b, bell=False, bid=b["id"])
    events.emit("supervisor", f"the member keeps the whole cart of portfolio #{t['id']} although the market sells only "
                              f"{what(r)}" + (" (they pay it with a test code)" if code else ""), business_id=b["id"])
    events.state(b["id"], "portfolios")
    return WORDS["said_all_code" if code else "said_all"].format(id=t["id"])


def keep_available(b: dict, t: dict) -> str:
    from fastapi import HTTPException

    from . import portfolio
    p, cx = _point(b, t)
    if not p:
        raise HTTPException(409, WORDS["no_keep"])
    r = portfolio.apply_op(t["id"], "size", {"point": POINT, "version": cx["version"]}, who="member",
                           bid=t["business_id"])
    return str(r.get("said") or "")
