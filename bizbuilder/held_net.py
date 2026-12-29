from __future__ import annotations

import math
import time
from typing import Any

from . import db

EPS = 1e-9
BY_MAX = 5
REPLY_MAX = 50
REFUSAL_MAX = 20

WORDS = {
    "by_position": "position {id} ({units})",
    "by_order": "placed portfolio #{tid} ({units})",
    "by_other": " of “{name}”",
    "unknown": "quantity not reported",
    "line_cut": "{held} already held ({by}) — ordering {qty} of {before}; expected profit scaled from {profit}",
    "line_cut_unknown": "already held ({by}) — nothing left to order",
    "line_beside": "{held} already held ({by}) — counted: this quantity is ordered beside them",
    "dropped": "Already held — {held} of this line {are} still held ({by}): nothing left to order of P34's {before}",
    "dropped_unknown": "Already held ({by}), quantity not reported: nothing is ordered while it is held",
    "reply": ("{n} line{s} netted against what we already hold ({units}): the portfolio orders only the rest, its "
              "expected profit scaled in proportion. Build the market's cart for the STORED quantities (`hcb trade "
              "size --id {tid}` → selection), then `hcb trade cart --id {tid} --size SIG "
              "--checkout-url URL --availability FILE`."),
    "refuse_line": ("line {i}: “{key}” — {held} of this line already held ({by}): order {qty} (expected_profit "
                    "{profit}), not {before}"),
    "refuse_drop": "line {i}: “{key}” — already held ({by}): nothing is left to order",
    "refuse_tail": ("The cart you sent holds units we already hold. Propose again WITHOUT --checkout-url/--cart-url "
                    "— the app nets every line itself — then build the market's cart for the stored quantities "
                    "and report it with `hcb trade cart --id N --size SIG --checkout-url URL --availability FILE`."),
    "all_held_line": "line {i}: “{key}” is held ({by}) — nothing is left to order of it",
    "all_held": "every line is already held — nothing is left to order: end with `hcb menu no-trade --reason …`",
    "card": "{n} line{s} ordered fewer units: {units} already held",
    "estimate": "expected profit is an estimate (lowered for the units already held)",
}


def _f(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _n(v: float) -> Any:
    return int(v) if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53 else v


def _units_words(u: float | None) -> str:
    if u is None or not math.isfinite(u):
        return WORDS["unknown"]
    v = _n(round(float(u), 6))
    return f"{v} unit" if v == 1 else f"{v} units"


def _money(v: Any) -> str:
    f = _f(v)
    return "—" if f is None else (f"${f:,.2f}" if f >= 0 else f"−${-f:,.2f}")


def _rule_fp(b: dict) -> str:
    """The rule id the market is built with ('' = none, or line items off)."""
    try:
        from . import own_lines
        return str(own_lines.built(b).get("fp") or "")
    except Exception:
        return ""



def _kit_line(key: str) -> str:
    from . import own_lines
    return own_lines._line_of_key(key)


def lines_of(ln: dict, fp: str) -> list[str]:
    out: list[str] = []
    ident = ln.get("identity") if isinstance(ln.get("identity"), dict) else None
    if ident and isinstance(ident.get("line"), str) and ident["line"].strip():
        rid = str(ident.get("rule_id") or "")
        if not fp or rid in ("", fp):
            out.append(ident["line"].strip())
    key = str(ln.get("key") if ln.get("key") is not None else "")
    kit = _kit_line(key) if fp and key else ""
    if kit and kit not in out:
        out.append(kit)
    return out


def line_of(ln: dict, fp: str) -> str:
    """The line a proposed line is on, first of `lines_of` ('' = its key alone)."""
    got = lines_of(ln, fp)
    return got[0] if got else ""


def _resolve_holds(b: dict, holds: list[dict], fp: str) -> list[dict]:
    from . import own_lines
    rows: dict[tuple, list[dict]] = {}
    tids = sorted({int(h["trade_id"]) for h in holds if h.get("trade_id") not in (None, "")})
    if tids and own_lines.enabled():
        for i in range(0, len(tids), 500):
            part = tids[i:i + 500]
            marks = ",".join("?" * len(part))
            try:
                got = db.q(f"SELECT id, trade_id, key, trade_keys, line, grouping_fp, qty, items FROM placed_lines "
                           f"WHERE trade_id IN ({marks}) AND withdrawn_at IS NULL", tuple(part))
            except Exception:
                got = []
            for r in got:
                if str(r.get("grouping_fp") or "") != fp or not r.get("line"):
                    continue
                ent = {"line": str(r["line"]), "qty": _f(r.get("qty")),
                       "items": {str(i.get("venue_item_id")) for i in (db.jload(r.get("items"), []) or [])
                                 if isinstance(i, dict) and i.get("venue_item_id") not in (None, "")}}
                for k in {str(r["key"]), *[str(x) for x in (db.jload(r.get("trade_keys"), []) or [])]}:
                    rows.setdefault((int(r["trade_id"]), k), []).append(ent)
    out: list[dict] = []
    unresolved: list[dict] = []
    for h in holds:
        k = str(h.get("key") or "")
        tid = h.get("trade_id")
        ents = rows.get((int(tid), k), []) if tid not in (None, "") else []
        lines = {e["line"] for e in ents}
        if len(lines) > 1 and h.get("why") == "order" and h.get("units") is not None \
                and all(e["qty"] for e in ents):
            tot = sum(e["qty"] for e in ents)
            for e in ents:
                out.append({**h, "lines": {e["line"]}, "units": float(h["units"]) * e["qty"] / tot})
            continue
        if len(lines) > 1 and h.get("item_ids"):
            hit = {e["line"] for e in ents if e["items"] & set(h["item_ids"])}
            lines = hit or lines
        if not lines and fp and _kit_line(k):
            lines = {_kit_line(k)}
        h = {**h, "lines": lines}
        out.append(h)
        if not lines and fp and h.get("item_ids"):
            unresolved.append(h)
    if unresolved:
        path = own_lines._members_file(b.get("folder"), fp, "current_menu")
        ids = {i for h in unresolved for i in h["item_ids"]}
        by = {m["venue_item_id"]: m["line"] for m in own_lines.read_members(path, item_ids=ids) if m.get("line")} \
            if path else {}
        for h in unresolved:
            h["lines"] = {by[i] for i in h["item_ids"] if i in by}
    return out



def _by_words(h: dict, b: dict) -> str:
    s = (WORDS["by_order"].format(tid=h.get("trade_id"), units=_units_words(h.get("units"))) if h.get("why") == "order"
         else WORDS["by_position"].format(id=h.get("display_id") or h.get("position_id"),
                                          units=_units_words(h.get("units"))))
    if h.get("business_id") not in (None, b.get("id")) and h.get("business_name"):
        s += WORDS["by_other"].format(name=h["business_name"])
    return s


def counts(b: dict, lines: list, *, exclude_trade: int | None = None, holds: list[dict] | None = None,
           fp: str | None = None) -> list[dict]:
    from . import ledger
    fp = _rule_fp(b) if fp is None else fp
    holds = ledger.all_holds(b, exclude_trade=exclude_trade) if holds is None else holds
    holds = _resolve_holds(b, holds, fp)
    by_key: dict[str, list[int]] = {}
    by_line: dict[str, list[int]] = {}
    for j, h in enumerate(holds):
        by_key.setdefault(str(h.get("key") or ""), []).append(j)
        for line in h.get("lines") or ():
            by_line.setdefault(str(line), []).append(j)
    groups: dict[tuple, int] = {}
    gdata: list[dict] = []
    out: list[dict] = []
    for ln in lines:
        ln = ln if isinstance(ln, dict) else {}
        key = str(ln.get("key") if ln.get("key") is not None else "")
        mine = lines_of(ln, fp) if key else []
        gid = ("line", mine[0]) if mine else ("key", key)
        if gid not in groups:
            groups[gid] = len(gdata)
            gdata.append({"line": mine[0] if mine else "", "keys": set(), "holds": set()})
        g = gdata[groups[gid]]
        if key:
            g["keys"].add(key)
            g["holds"] |= set(by_key.get(key, ()))
        for line in mine:
            g["holds"] |= set(by_line.get(line, ()))
        out.append({"group": groups[gid], "line": mine[0] if mine else "", "key": key})
    for g in gdata:
        hs = [holds[j] for j in sorted(g["holds"])]
        units = 0.0
        for h in hs:
            u = h.get("units")
            units = math.inf if u is None else units + float(u)
        g["units"] = units
        g["why"] = hs[0].get("why") if hs else ""
        g["by"] = ", ".join(_by_words(h, b) for h in hs[:BY_MAX]) + (f" and {len(hs) - BY_MAX} more"
                                                                    if len(hs) > BY_MAX else "")
    for c in out:
        g = gdata[c["group"]]
        c.update(units=g["units"], by=g["by"], why=g["why"])
    return out



def _selected_qty(fit: Any) -> dict[str, float]:
    if not fit or not isinstance(fit, str):
        return {}
    try:
        from . import attempts
        sel = attempts._selection(fit) or {}
    except Exception:
        return {}
    out: dict[str, float] = {}
    for r in sel.get("rows") or []:
        q = _f(r.get("qty"))
        if r.get("key") not in (None, "") and q is not None and q > 0:
            out[str(r["key"])] = out.get(str(r["key"]), 0.0) + q
    return out


def _orderable(ln: dict, q: float, before: float) -> float:
    """The largest quantity ≤ q the line can order: its `qty_options` (and its own quantity), else q itself."""
    opts = ln.get("qty_options")
    if not isinstance(opts, list):
        return q
    allowed = sorted({o for o in (_f(x) for x in opts) if o is not None and 0 < o <= before + EPS} | {before})
    best = 0.0
    for o in allowed:
        if o <= q + EPS:
            best = o
    return best


def net(b: dict, lines: list, *, fit: Any = None, exclude_trade: int | None = None,
        holds: list[dict] | None = None) -> dict:
    if not isinstance(lines, list) or not lines:
        return {"lines": lines, "cuts": [], "dropped": [], "units": 0.0}
    fp = _rule_fp(b)
    cs = counts(b, lines, exclude_trade=exclude_trade, holds=holds, fp=fp)
    if not any(c["units"] > EPS for c in cs):
        return {"lines": lines, "cuts": [], "dropped": [], "units": 0.0}
    sel = _selected_qty(fit)
    left: dict[int, float] = {}
    for gi in {c["group"] for c in cs}:
        idx = [i for i, c in enumerate(cs) if c["group"] == gi]
        rs = [_f(lines[i].get("qty")) or 0.0 for i in idx]
        held = cs[idx[0]]["units"]
        keys = {cs[i]["key"] for i in idx}
        q34 = sum(sel[k] for k in keys) if keys and all(k in sel for k in keys) else sum(rs)
        target = 0.0 if not math.isfinite(held) else max(0.0, min(sum(rs), q34 - held))
        if all(float(r).is_integer() for r in rs):
            target = math.floor(target + EPS)
        left[gi] = target
    from . import own_lines
    out_lines: list = []
    cuts: list[dict] = []
    dropped: list[dict] = []
    took = 0.0
    for i, ln in enumerate(lines):
        c = cs[i]
        before = _f(ln.get("qty")) if isinstance(ln, dict) else None
        if not isinstance(ln, dict) or before is None or before <= 0 or c["units"] <= EPS:
            out_lines.append(ln)
            continue
        q = _orderable(ln, min(before, left[c["group"]]), before)
        left[c["group"]] = max(0.0, left[c["group"]] - q)
        p = _f(ln.get("expected_profit"))
        held = c["units"] if math.isfinite(c["units"]) else None
        mark = {"units": _n(held) if held is not None else None, "qty_before": _n(before),
                "expected_profit_before": p, "line": c["line"], "by": c["by"], "fp": fp}
        eu = _f(ln.get("expected_units"))
        if q >= before - EPS:
            new = {**ln, "held": mark}
            if eu is not None and held is not None:
                new["expected_units"] = _n(max(0.0, round(eu - held, 6)))
            out_lines.append(new)
            continue
        p2 = round(p * q / before, 6) if p is not None else None
        took += before - q
        cut = {"i": i + 1, "key": c["key"], "line": c["line"], "held": held, "by": c["by"], "qty_before": _n(before),
               "qty": _n(q), "expected_profit_before": p, "expected_profit": p2}
        cuts.append(cut)
        if q <= EPS:
            label = (WORDS["dropped"].format(held=_units_words(held), are="is" if held == 1 else "are", by=c["by"],
                                             before=_units_words(before)) if held is not None else
                     WORDS["dropped_unknown"].format(by=c["by"]))
            dropped.append({"key": c["key"], "why": "held", "reason": "already held", "qty": held,
                            "qty_before": _n(before), "label": label})
            continue
        new = {**ln, "qty": _n(q)}
        if p is not None:
            new["expected_profit"] = p2
        if eu is not None and held is not None:
            new["expected_units"] = _n(max(0.0, round(eu - held, 6)))
        if isinstance(ln.get("qty_options"), list):
            new["qty_options"] = [o for o in ln["qty_options"] if (_f(o) or 0.0) <= q + EPS]
        ident = ln.get("identity")
        if isinstance(ident, dict) and isinstance(ident.get("items"), list) and ident["items"]:
            new["identity"] = {**ident, "items": own_lines.take(own_lines._items(ident["items"]), q)}
        new["held"] = mark
        out_lines.append(new)
    return {"lines": out_lines, "cuts": cuts, "dropped": dropped, "units": _n(round(took, 6))}



def refusal(res: dict) -> list[str]:
    """A proposal that brought a cart link while lines had to be cut: one sentence per cut line, then what to do."""
    out = []
    for c in res["cuts"][:REFUSAL_MAX]:
        if c["qty"] in (0, 0.0):
            out.append(WORDS["refuse_drop"].format(i=c["i"], key=c["key"], by=c["by"]))
        else:
            out.append(WORDS["refuse_line"].format(i=c["i"], key=c["key"], held=_units_words(c["held"]), by=c["by"],
                                                   qty=c["qty"], profit=_profit_text(c["expected_profit"]),
                                                   before=c["qty_before"]))
    if len(res["cuts"]) > REFUSAL_MAX:
        out.append(f"… and {len(res['cuts']) - REFUSAL_MAX} more lines")
    out.append(WORDS["refuse_tail"])
    return out


def _profit_text(v: Any) -> str:
    f = _f(v)
    return "none" if f is None else f"{f:.6g}"


def all_held(res: dict) -> list[str]:
    """Every line had nothing left: one sentence per line, then the way out."""
    out = [WORDS["all_held_line"].format(i=c["i"], key=c["key"], by=c["by"] or "held")
           for c in res["cuts"][:REFUSAL_MAX]]
    if len(res["cuts"]) > REFUSAL_MAX:
        out.append(f"… and {len(res['cuts']) - REFUSAL_MAX} more lines")
    return out + [WORDS["all_held"]]


def reply(res: dict, tid: int) -> dict:
    """The propose reply's part: `held_netted` (the cut lines) and its warning."""
    if not res["cuts"]:
        return {}
    n = len(res["cuts"])
    rows = [{k: c[k] for k in ("key", "held", "qty_before", "qty", "expected_profit_before", "expected_profit")}
            for c in res["cuts"][:REPLY_MAX]]
    return {"held_netted": rows,
            "held_warning": WORDS["reply"].format(n=n, s="s" if n != 1 else "", units=_units_words(res["units"]),
                                                  tid=tid)}


def meta(res: dict) -> dict | None:
    """The portfolio's `meta.held_net` (None when nothing was cut)."""
    if not res["cuts"]:
        return None
    return {"lines": len(res["cuts"]), "dropped": len(res["dropped"]), "units": res["units"], "at": time.time()}



def _lines(t: dict) -> list[dict]:
    v = t.get("lines")
    v = db.jload(v, []) if isinstance(v, str) else v
    return [ln for ln in (v or []) if isinstance(ln, dict)]


def netted(t: dict) -> dict[str, dict]:
    """{key: the line's `held` record} of a portfolio's lines netted at its proposal."""
    return {str(ln["key"]): ln["held"] for ln in _lines(t)
            if ln.get("key") not in (None, "") and isinstance(ln.get("held"), dict)}


def beyond(t: dict, elsewhere: dict, b: dict | None = None, *, ready: bool = True) -> dict:
    marks = netted(t)
    keys = [k for k in elsewhere if k in marks]
    if not keys:
        return elsewhere
    if not ready:
        return {k: h for k, h in elsewhere.items() if k not in marks}
    try:
        b = b or db.business(t["business_id"])
        if not b:
            return elsewhere
        fp = _rule_fp(b)
        lines = [ln for ln in _lines(t) if str(ln.get("key")) in keys]
        cs = counts(b, lines, exclude_trade=int(t["id"]), fp=fp)
    except Exception:
        return elsewhere
    out = dict(elsewhere)
    for ln, c in zip(lines, cs):
        k = str(ln.get("key"))
        was = _f(marks[k].get("units"))
        if str(marks[k].get("fp") or "") != fp:
            continue
        if was is not None and math.isfinite(c["units"]) and c["units"] <= was + EPS:
            out.pop(k, None)
    return out


def line_words(ln: dict) -> str:
    """The card's words for a netted line ('' for any other)."""
    h = ln.get("held") if isinstance(ln, dict) else None
    if not isinstance(h, dict):
        return ""
    if h.get("units") is None:
        return WORDS["line_cut_unknown"].format(by=h.get("by") or "held")
    if (_f(ln.get("qty")) or 0.0) >= (_f(h.get("qty_before")) or 0.0) - EPS:
        return WORDS["line_beside"].format(held=_units_words(_f(h.get("units"))), by=h.get("by") or "held")
    return WORDS["line_cut"].format(held=_units_words(_f(h.get("units"))), by=h.get("by") or "held",
                                    qty=_n(_f(ln.get("qty")) or 0.0), before=h.get("qty_before"),
                                    profit=_money(h.get("expected_profit_before")))


def card_words(t: dict) -> str:
    """One line for the card: how many lines ordered fewer units for what we hold ('' when none)."""
    m = t.get("meta")
    m = db.jload(m, {}) if isinstance(m, str) else (m or {})
    hn = m.get("held_net") if isinstance(m, dict) else None
    if not isinstance(hn, dict) or not hn.get("lines"):
        return ""
    n = int(hn["lines"])
    return WORDS["card"].format(n=n, s="s" if n != 1 else "", units=_units_words(_f(hn.get("units"))))


def preview(b: dict, rows: list[dict]) -> list[dict]:
    lines = [{"key": r.get("key"), "qty": r.get("qty")} for r in rows if isinstance(r, dict)]
    if not lines:
        return []
    cs = counts(b, lines)
    out = []
    for r, ln, c in zip([r for r in rows if isinstance(r, dict)], lines, cs):
        if c["units"] <= EPS:
            continue
        q = _f(ln.get("qty")) or 0.0
        held = c["units"] if math.isfinite(c["units"]) else None
        to = 0.0 if held is None else max(0.0, q - held)
        if float(q).is_integer():
            to = math.floor(to + EPS)
        out.append({**r, "held_units": _n(held) if held is not None else None, "to_order": _n(to), "by": c["by"],
                    "why": c["why"]})
    return out
