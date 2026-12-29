from __future__ import annotations

import csv
import importlib
import io
import os
import pathlib
import re
import time
import urllib.parse
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from . import db

router = APIRouter()

EXECUTION_FILE = "research/execution.md"
FILE_MAX = 200_000
LINKS_MAX = 6
ASKED_MAX = 8
CSV_COLUMNS = ("key", "title", "qty", "unit_cost", "line_cost", "expected_profit", "url")
ITEM_COLUMNS = ("venue", "venue_item_id", "item_title", "line_qty")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")

WORDS = {
    "title": "How to place it",
    "live_title": "The market",
    "kinds": {
        "cart": "A robot builds this market's cart through its API — you pay at its checkout",
        "checkout": "A robot prepares this market's checkout or order link — you complete it at the market",
        "api": "Orders go through this market's API — a robot builds them, you pay",
        "history": "A robot built this market's carts before — you pay at the checkout",
        "manual": "You place each order yourself at the market, from the lines below",
        "simulated": "No real orders — this market's outcomes are simulated",
        "website": "You place the order on the market's website — or a robot prepares the cart for you",
        "browser": "A robot prepares this market's cart — you pay it in the robot's browser or at its checkout",
        "unknown": "How this market takes orders is not known yet — the robot researches it",
    },
    "where": "Where it is bought",
    "steps": "Steps",
    "asked": "What the robot asked you to do for this portfolio",
    "links_label": "The market",
    "csv": {"label": "Download the lines (CSV)",
            "tip": "The lines to place — at your size when you chose one — with their quantities, costs and links "
                   "(never the checkout link)"},
    "research": {"label": "How the robot found placing works",
                 "tip": "research/execution.md — what the robot found out about accounts, fees, how an order is "
                        "placed and paid on this market"},
    "no_login_api": "No login needed — the robot builds the cart through the market's API; you pay at the checkout "
                    "link",
    "no_login_t5": "No login needed — the robot builds the cart with this workspace's agent identity; you pay at the "
                   "checkout link",
    "file_missing": "research/execution.md is not written yet — the robot writes it when it researches how a trade "
                    "is placed on this market (“Research execution”)",
}


def _money(v: float) -> str:
    from .ledger import money
    return money(v)


def host_of(url: Any) -> str:
    from . import browser
    return browser.host_of(str(url or "")) if re.match(r"^https?://", str(url or ""), re.I) else ""


def _origin(url: Any) -> str:
    h = host_of(url)
    if not h:
        return ""
    scheme = "http" if str(url).lower().startswith("http://") else "https"
    return f"{scheme}://{h}"


def buy_steps(bid: str) -> list[dict]:
    try:
        mod = importlib.import_module(".scheme", __package__)
    except ImportError:
        return []
    fn = getattr(mod, "buy_steps", None)
    if not callable(fn):
        return []
    try:
        steps = fn(bid) or []
    except Exception:
        return []
    return [s for s in steps if isinstance(s, dict)]


def site_for(b: dict, t: dict | None = None, *, execution: dict | None = None,
             steps: list[dict] | None = None) -> tuple[str, str]:
    from . import config, sizing
    if b.get("market_id") == "t5market":
        return config.T5MARKET_URL.rstrip("/"), "the market catalogue"
    for st in (buy_steps(b["id"]) if steps is None else steps):
        u = str(st.get("url") or "")
        if re.match(r"^https?://", u, re.I) and not sizing.is_cart_link(u):
            party = " ".join(str(st.get("party") or "").split())[:80]
            return u, (f"the scheme's buy step “{party}”" if party else "the scheme's buy step")
    ex = sizing.market_execution(b) if execution is None else execution
    u = str((ex or {}).get("url") or "")
    if re.match(r"^https?://", u, re.I):
        return u, "the market catalogue"
    counts: dict[str, int] = {}
    for ln in (t or {}).get("lines") or []:
        o = _origin(ln.get("url")) if isinstance(ln, dict) else ""
        if o:
            counts[o] = counts.get(o, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0], "the lines' links"
    return "", ""


def other_host(e: dict, host: str) -> bool:
    from . import browser
    return browser.host_of(e.get("url")).removeprefix("www.") != host.removeprefix("www.")


def vault_entry(b: dict, site: str, entries: list[dict] | None = None, *,
                kinds: tuple[str, ...] = ("login", "api_key", "note")) -> dict | None:
    from . import browser, vault
    host = host_of(site)
    if not host:
        return None
    rows = vault.list_entries(business_id=b["id"]) if entries is None else entries
    same = [e for e in rows if e.get("url") and e.get("kind") in kinds
            and browser.same_site(browser.host_of(e["url"]), host)]
    same.sort(key=lambda e: (e.get("kind") != "login", other_host(e, host), str(e.get("name") or "")))
    return same[0] if same else None


def vault_code(b: dict, site: str, entries: list[dict] | None = None) -> dict | None:
    """The Vault's checkout code (kind `code`) of that site usable by this business, one with a value first, then one of the site's own host (`other_host`), then by name — None."""
    from . import browser, vault
    host = host_of(site)
    if not host:
        return None
    rows = vault.list_entries(business_id=b["id"]) if entries is None else entries
    same = [e for e in rows if e.get("kind") == "code" and e.get("url")
            and browser.same_site(browser.host_of(e["url"]), host)]
    same.sort(key=lambda e: (not e.get("has_secret"), other_host(e, host), str(e.get("name") or "")))
    return same[0] if same else None


def context(b: dict, rows: list[dict] | None = None) -> dict:
    from . import cleanup, shadow, sizing, vault
    try:
        entry = shadow._market_entry(b) or {}
    except Exception:
        entry = {}
    ex = entry.get("execution") if isinstance(entry.get("execution"), dict) else {}
    runs = sorted({str((r.get("meta") if isinstance(r.get("meta"), dict) else db.jload(r.get("meta"), {}) or {})
                       .get("proposed_by") or "") for r in rows or [] if r.get("status") in ("proposed", "cart_ready")}
                  - {""})
    asked: dict[str, list[dict]] = {}
    if runs:
        marks = ",".join("?" for _ in runs)
        for it in db.q(f"SELECT id, run_id, title, links, category FROM tasks WHERE business_id=? AND run_id IN "
                       f"({marks}) AND list='checklist' AND status='open' AND COALESCE(category,'') IN "
                       "('execution','registration') ORDER BY id", (b["id"], *runs)):
            asked.setdefault(it["run_id"], []).append(it)
    try:
        entries = vault.list_entries(business_id=b["id"])
    except Exception:
        entries = []
    folder = pathlib.Path(b.get("folder") or "")
    p = folder / EXECUTION_FILE
    try:
        has_file = bool(b.get("folder")) and p.is_file() and not p.is_symlink()
    except OSError:
        has_file = False
    try:
        ttl = float(cleanup.setting("cart_ttl_hours"))
    except Exception:
        ttl = 24.0
    return {"entry": entry, "execution": ex, "kind": str(ex.get("kind") or "").strip().lower(),
            "steps": buy_steps(b["id"]), "vault": entries, "asked": asked, "has_file": has_file, "ttl": ttl,
            "builds": sizing.builds_carts(b, execution=ex), "t5": bool(shadow.catalogue(b)) if entry else False}


def _deadline(t: dict, ttl_h: float, *, simulated: bool = False, held: bool = False) -> str:
    from .cleanup import parse_ts
    vu = parse_ts((t.get("meta") or {}).get("valid_until"))
    until = vu if vu is not None else float(t.get("created_at") or time.time()) + ttl_h * 3600
    when = time.strftime("%H:%M UTC", time.gmtime(until))
    if time.strftime("%Y-%m-%d", time.gmtime(until)) != time.strftime("%Y-%m-%d", time.gmtime()):
        when += time.strftime(" on %d %b", time.gmtime(until)).replace(" 0", " ")
    if simulated or held:
        if until < time.time():
            return f"Its time has passed ({when}) — the app marks it expired"
        if held:
            return (f"Check the market's orders before {when} (the market session it was built for closes)"
                    if vu is not None else f"Check the market's orders before {when} (the app marks it expired then)")
        return f"Open until {when} (the app marks it expired then)"
    if until < time.time():
        return f"Its time to pay has passed ({when}) — the app marks it expired"
    if vu is not None:
        return f"Pay before {when} (the market session it was built for closes)"
    return f"Pay before {when} (the app marks it expired {ttl_h:g} h after it was proposed)"


def _link(label: str, url: str, tip: str = "") -> dict | None:
    return {"label": label, "url": url, "tip": tip} if re.match(r"^https?://", url or "", re.I) else None


def _links(cx: dict, site: str) -> list[dict]:
    """The market's site and its documents (the catalogue's links), each once, never a cart link."""
    from . import sizing
    out: list[dict] = []
    seen: set[str] = set()
    cand = ([(host_of(site), site)] if site else []) + [
        (str(ln.get("title") or "").strip() or host_of(ln.get("url")), str(ln.get("url") or ""))
        for ln in cx["entry"].get("links") or [] if isinstance(ln, dict)]
    ex_url = str(cx["execution"].get("url") or "")
    if ex_url:
        cand.append((host_of(ex_url), ex_url))
    for label, url in cand:
        key = url.rstrip("/").lower()
        if not label or key in seen or not re.match(r"^https?://", url, re.I) or sizing.is_cart_link(url):
            continue
        seen.add(key)
        out.append({"label": label[:60], "url": url, "tip": f"Open {url} in a new tab"})
        if len(out) >= LINKS_MAX:
            break
    return out


def _kind(cx: dict, site: str, t: dict | None = None, cs: dict | None = None) -> str:
    from . import sizing
    k = cx["kind"]
    if k == "simulated":
        return k
    if t is not None and k not in sizing.API_KINDS and (sizing.cart_where(t) == "browser" or (
            sizing.cart_how(t) == "browser" and (cs or {}).get("state") in ("rebuilding", "unknown")) or
            _browser_waits(t, cs)):
        return "browser"
    if k in ("cart", "checkout", "api", "manual", "simulated"):
        return k
    if cx["builds"]:
        return "history"
    return "website" if site else "unknown"


def _browser_waits(t: dict, cs: dict | None) -> bool:
    from . import sizing
    return bool(cs) and cs.get("state") == "none" and cs.get("wait") != "blocked" and \
        sizing.browser_asked(t, cs.get("sel"))


def _step1(t: dict, cs: dict | None, cart: dict | None, browser_ok: bool, prepare: str) -> str:
    from . import sizing
    st = (cs or {}).get("state") or ("matches" if t.get("cart_url") or t.get("checkout_url") else "none")
    size = sizing.active(t)
    what = "your size" if size else "the full portfolio"
    lines = ("your size's lines and quantities, marked “in your size” below" if size else
             "exactly the lines below")
    how, where = sizing.cart_how(t), sizing.cart_where(t)
    alt = f", or “{prepare}”" if browser_ok and how != "browser" else ""
    if st == "matches" and where == "browser":
        return f"Done — a robot prepared the cart in this business's browser, and it holds {what}."
    if st == "matches":
        return f"Done — the market's cart holds {what}."
    if st == "member_picks":
        return "The market's cart holds more than your size: at checkout keep only your size's lines (listed below)."
    if st == "rebuilding" and how == "browser":
        return ("A robot is preparing the market's cart now — if it works on the market's website, watch it in the "
                "Browser tab.")
    if st == "rebuilding":
        return (f"A robot is building the market's cart now, with {lines}." if not
                (t.get("cart_url") or t.get("checkout_url")) else
                "A robot is rebuilding the market's cart for your size now.")
    if st == "stale":
        return ("The market's cart does not hold your size yet: a robot rebuilds it (“Ask the robot to rebuild it”), "
                f"or keep only your size's lines at checkout (“I'll adjust the cart myself”){alt}.")
    if st == "unknown":
        run = (cs or {}).get("run") or {}
        linked = bool(t.get("cart_url") or t.get("checkout_url"))
        if run.get("signal") == "blocked":
            head = "The robot could not build the cart" if not linked else "The robot could not rebuild the cart"
        else:
            head = "The robot did not finish the cart" if not linked else "The robot did not report the cart"
        if not linked:
            return f"{head}: {sizing.first_again(t, cs or {})}."
        return f"{head}: ask it again (“Ask the robot again”){alt}."
    if _browser_waits(t, cs):
        return ("You asked: a robot prepares the market's cart as soon as no other robot uses this business's browser.")
    if cs and cs.get("wait") == "blocked":
        return (f"A robot builds the market's cart with {lines}{',' if size else ''} once robots can run "
                f"({cs.get('why')}).")
    return (f"A robot builds the market's cart with {lines} (“{sizing.BUILD_LABEL}”"
            + (f", or “{prepare}”" if browser_ok else "") + ").")


def browser_action(t: dict, b: dict, cx: dict, site: str, cs: dict | None) -> dict | None:
    from . import portfolio, sizing
    if t["status"] not in portfolio.READY or sizing.robot_refused(t) or cx["kind"] == "simulated":
        return None
    st = (cs or {}).get("state")
    if st in ("rebuilding", "matches"):
        return None
    if cs and cs.get("wait") == "blocked":
        return None
    if _browser_waits(t, cs):
        return None
    host = host_of(site)
    lines_w = sizing._lines_words(t)
    tid = t["id"]
    from . import autopay
    pays = autopay.reword(b, t, f"It stops before paying: {sizing.BROWSER_PAYS}.", cs)
    if cx["kind"] in sizing.API_KINDS:
        confirm = (f"A robot builds portfolio #{tid}'s cart through {host or 'the market'}'s API with {lines_w} — no "
                   "login needed — and may open its checkout in this business's browser so you can watch. " + pays)
    elif host:
        e = vault_entry(b, site, cx["vault"])
        if e:
            confirm = (f"A robot puts exactly {lines_w} in the cart at {host} — through the market's API if it has "
                       f"one, else in this business's browser with your Vault entry “{e['name']}”. " + pays)
        else:
            confirm = (f"A robot puts exactly {lines_w} in the cart at {host} — through the market's API if it has "
                       "one, else in this business's browser. " + pays + f" There is no login for {host} in the Vault "
                       "yet: add one first (with the site's address), or the robot stops and says so if it needs one.")
    else:
        confirm = (f"A robot puts exactly {lines_w} in the market's cart — through the market's API if it has one, "
                   "else on its website in this business's browser with your Vault login for it. " + pays)
    return {"op": "size_cart", "how": "browser", "body": {"how": "browser"},
            "label": sizing.prepare_label(cx["builds"]), "tip": sizing.BROWSER_TIP, "confirm": confirm, "danger": False}


def block(t: dict, b: dict, cx: dict | None = None, sz: dict | None = None) -> dict | None:
    from . import cart_avail, portfolio, sizing
    st = t["status"]
    if st not in portfolio.READY and st not in portfolio.LIVE:
        return None
    cx = cx if cx is not None else context(b, [t])
    site, _src = site_for(b, t, execution=cx["execution"], steps=cx["steps"])
    host = host_of(site)
    links = _links(cx, site)
    if st in portfolio.LIVE:
        if not links:
            return None
        return {"title": WORDS["live_title"], "kind_label": "", "deadline_label": "", "where": None, "steps": [],
                "links": links, "login": None, "files": [], "research": None, "build": None, "browser": None,
                "asked": None}
    cs = (sz or {}).get("cart_state")
    cart = ((sz or {}).get("size") or {}).get("cart")
    kind = _kind(cx, site, t, cs)
    from . import autopay
    try:
        robot_pays = autopay.who_pays(b, t, cs) == "robot_browser"
    except Exception:
        robot_pays = False
    held = bool(sizing.robot_refused(t))
    sim = kind == "simulated"
    browser = browser_action(t, b, cx, site, cs)
    acts = (cart or {}).get("actions") or []
    banner = any((a.get("body") or {}).get("how") == "browser" for a in acts)
    browser_ok = bool(browser) or banner
    build = next(({**a, "how": "robot"} for a in acts if (a.get("body") or {}).get("how") == "robot"
                  and (cs or {}).get("state") == "none"), None) if not (held or sim) else None
    deadline = _deadline(t, cx["ttl"], simulated=sim, held=held)
    pay_by = deadline[len("Pay before "):].split(" (")[0] if deadline.startswith("Pay before ") else ""
    site_link = _link(f"{host} ↗", site, f"Open {host} in a new tab") if host else None
    steps: list[dict] = []
    linked = bool(t.get("checkout_url") or t.get("cart_url"))
    if held:
        steps.append({"text": "A robot may already have paid this portfolio: check the market's orders"
                              + (f" at {host}" if host else "") + " before you do anything else.", "link": site_link})
        steps.append({"text": "If it was paid, press “I placed this order” with what was placed.", "link": None})
        steps.append({"text": f"If nothing was paid, press “{sizing.NOT_PAID['label']}” in the question on this card — "
                              "then the steps to place it come back.", "link": None})
    elif sim:
        steps.append({"text": "Nothing to buy or pay — this market takes no real orders: its outcomes are simulated "
                              "(a test of the loop).", "link": None})
        steps.append({"text": "Press “I placed this order” to follow it as placed — no money moves.", "link": None})
    elif kind in ("cart", "checkout", "api", "history") or linked or _browser_waits(t, cs) or (
            (cs or {}).get("state") in ("rebuilding", "unknown") and sizing.cart_how(t) == "browser"):
        steps.append({"text": _step1(t, cs, cart, browser_ok, sizing.prepare_label(cx["builds"])),
                      "link": None})
        if (first := cart_avail.step(t, cs)) and not robot_pays:
            steps.append({"text": first, "link": None})
        if robot_pays:
            steps.append({"text": autopay.WORDS["step_paying" if autopay.active_run(b["id"], t["id"]) else
                                                "step_pays"], "link": None})
        elif sizing.cart_where(t) == "browser":
            steps.append({"text": "Pay it in the robot's browser (“Pay in the robot's browser” above)"
                                  + (f" before {pay_by}" if pay_by else "") + ".", "link": None})
        elif kind == "browser" and not linked:
            steps.append({"text": "Once it is ready, pay it" + (f" before {pay_by}" if pay_by else "")
                                  + " — in the robot's browser (“Pay in the robot's browser”) or at its checkout link.",
                          "link": None})
        else:
            steps.append({"text": ("Open the checkout link (“Open checkout ↗” above) and pay" if linked else
                                   "Once the cart is built, open its checkout link (“Open checkout ↗”) and pay")
                                  + (f" at {host}" if host else " at the market")
                                  + (f" before {pay_by}" if pay_by else "") + ".", "link": site_link})
    else:
        alt = f" (or press “{sizing.prepare_label(cx['builds'])}”)" if browser_ok else ""
        steps.append({"text": (f"Open {host} and log in{alt}." if host else
                               f"Open the market's website and log in{alt}."), "link": site_link})
        steps.append({"text": ("Add each line of your size below at its quantity — the CSV lists them with their "
                               "links." if sizing.active(t) else
                               "Add each line below at its quantity — the CSV lists them with their links."),
                      "link": None})
        steps.append({"text": f"Pay before {pay_by}." if pay_by else "Pay at the market.", "link": None})
    if not (held or sim or robot_pays):
        steps.append({"text": "Press “I placed this order”.", "link": None})
    for i, s in enumerate(steps, 1):
        s["n"] = i
    where = None
    rows = []
    for s in cx["steps"][:6]:
        u = str(s.get("url") or "")
        h = host_of(u)
        rows.append({"party": " ".join(str(s.get("party") or "").split())[:120],
                     "what": sizing.mask_cart_links(" ".join(str(s.get("what") or "").split())[:300]),
                     "link": _link(f"{h} ↗", u, f"Open {u} in a new tab") if h and not sizing.is_cart_link(u)
                     else None})
    if rows:
        where = {"label": WORDS["where"], "steps": rows}
    if sim:
        login = None
    elif robot_pays or autopay.stands_words(b, t):
        login = _pay_login(b, cx)
    elif kind in ("cart", "api", "history"):
        login = {"label": WORDS["no_login_t5"] if cx["t5"] else WORDS["no_login_api"], "add": None, "ok": True}
    elif host:
        e = vault_entry(b, site, cx["vault"])
        if e:
            login = {"label": (f"Logs in as “{e['username']}” — Vault entry “{e['name']}”" if e.get("username") else
                               f"Logs in with the Vault entry “{e['name']}”"), "add": None, "ok": True}
        else:
            from . import browser as br, vault
            name = f"{br.site(host).split('.')[0] or host}-login"
            login = {"label": f"No login for {host} in the Vault", "ok": False,
                     "add": {"label": "Add one →",
                             "href": vault.link(name, "login", b["id"]) + "&url=" + urllib.parse.quote(site, safe=""),
                             "tip": f"Open the Vault page with a login for {host} filled in — the robot logs in with it "
                                    "in the browser"}}
    else:
        login = None
    asked = None
    rid = str((t.get("meta") or {}).get("proposed_by") or "")
    items = []
    for it in (cx["asked"].get(rid) or [])[:ASKED_MAX]:
        ls = []
        for ln in db.jload(it.get("links"), []) or []:
            if isinstance(ln, dict) and isinstance(ln.get("url"), str):
                u = ln["url"]
                label = sizing.mask_cart_links(str(ln.get("title") or "").strip()) or ("Open the cart"
                                                                                        if sizing.is_cart_link(u)
                                                                                        else host_of(u) or "Open")
                ls.append({"label": label[:80], "url": u})
        items.append({"title": sizing.mask_cart_links(" ".join(str(it.get("title") or "").split()))[:300],
                      "links": ls[:4]})
    if items:
        asked = {"label": WORDS["asked"], "items": items}
    kind_label = autopay.WORDS["kind_label"] if robot_pays and kind in ("cart", "api", "history") else \
        WORDS["kinds"][kind]
    return {"title": WORDS["title"], "kind_label": kind_label, "deadline_label": deadline, "where": where,
            "steps_label": WORDS["steps"] if where or asked else "", "steps": steps, "links": links, "login": login,
            "files": [{"label": WORDS["csv"]["label"], "url": f"api/portfolios/{t['id']}/order.csv",
                       "tip": WORDS["csv"]["tip"]}],
            "research": ({"label": WORDS["research"]["label"], "tip": WORDS["research"]["tip"],
                          "url": f"api/businesses/{b['id']}/execution/file",
                          "route": f"businesses/{b['id']}/execution/file"} if cx["has_file"] else None),
            "build": build, "browser": browser, "asked": asked}


def _pay_login(b: dict, cx: dict) -> dict:
    from . import autopay, vault
    pol = autopay.policy(b) or {}
    s, name = pol.get("site") or "", autopay.market_name(b, pol)
    login, code = autopay.entries(b, pol) if s else (None, None)
    if login and login.get("has_secret") and code and code.get("has_secret"):
        user = f" (“{login['username']}”)" if login.get("username") else ""
        return {"label": autopay.WORDS["login_line"].format(login=login["name"], user=user, code=code["name"]),
                "add": None, "ok": True}
    kind, key = ("login", "login_missing") if not (login and login.get("has_secret")) else ("code", "code_missing")
    entry = (autopay.LOGIN_NAME if kind == "login" else autopay.CODE_NAME).format(m=b["market_id"])
    return {"label": autopay.WORDS[key].format(market=name), "ok": False,
            "add": {"label": "Add one →", "href": vault.link(entry, kind, b["id"]) + "&url=" +
                    urllib.parse.quote(s, safe=""),
                    "tip": f"Open the Vault page with the {vault.KIND_WORDS[kind]} for {pol.get('host') or name} filled "
                           "in — the robot pays with it in its browser"}}


def browser_pay(t: dict, b: dict) -> dict | None:
    from . import cart_avail, portfolio, sizing
    if t["status"] not in portfolio.READY or sizing.cart_where(t) != "browser" or \
            not (t.get("checkout_url") or t.get("cart_url")):
        return None
    if cart_avail.held(t):
        return None
    return {"label": "Pay in the robot's browser",
            "href": f"#/b/{b['id']}/browser?open=portfolio%3A{int(t['id'])}",
            "tip": "Open the cart the robot prepared in this business's browser — you drive it there: pay, then press "
                   "“I placed this order”",
            "ext_label": "Open checkout ↗",
            "ext_tip": "Opens the checkout in your own browser — it may be empty there if the site keeps the cart in the "
                       "robot's session"}



def _cell(v: Any) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(_FORMULA) else s


def _num(v: Any) -> str:
    from .sizing import _loose
    f = _loose(v)
    if f is None:
        return ""
    return f"{f:.10g}" if f != int(f) else str(int(f))


def order_rows(t: dict) -> tuple[list[dict], bool]:
    from . import portfolio, sizing
    meta = t.get("meta") or {}
    size = sizing.active(t)
    if sizing.is_placed(t):
        keys = [str(k) for k in meta["placed_keys"]] if isinstance(meta.get("placed_keys"), list) else portfolio._keys(t)
        pq = meta.get("placed_qty") if isinstance(meta.get("placed_qty"), dict) else {}
        pairs = portfolio._spread(t, set(keys), pq)
    elif size:
        qty = {str(r.get("key")): r.get("qty") for r in size.get("lines") or [] if isinstance(r, dict)}
        pairs = portfolio._spread(t, set(qty), qty)
    else:
        pairs = [(ln, None) for ln in t["lines"] if ln.get("key") not in (None, "")]
    rows = [(ln, ln.get("qty") if q is None else q, ln.get("qty")) for ln, q in pairs]
    sized = bool(size and not sizing.is_placed(t)) or any(_num(q) != _num(qp) for _ln, q, qp in rows)
    out = []
    for ln, q, qp in rows:
        qf, cf = sizing._loose(q), sizing._loose(ln.get("unit_cost"))
        pf, qpf = sizing._loose(ln.get("expected_profit")), sizing._loose(ln.get("qty"))
        exp = pf * (qf / qpf) if pf is not None and qf is not None and qpf else pf
        url = str(ln.get("url") or "")
        if not re.match(r"^https?://", url, re.I) or sizing.is_cart_link(url):
            url = ""
        out.append({"key": str(ln.get("key")), "title": str(ln.get("title") or ""), "qty": q,
                    "qty_proposed": qp if sized else None, "unit_cost": ln.get("unit_cost"),
                    "line_cost": round(qf * cf, 2) if qf is not None and cf is not None else None,
                    "expected_profit": round(exp, 2) if exp is not None else None, "url": url})
    return out, sized


def item_rows(t: dict, rows: list[dict]) -> tuple[list[dict], bool]:
    """order_rows' lines, each grouped line as the venue items its quantity buys — and whether any line was expanded."""
    try:
        from . import own_lines
        from .sizing import _loose as _f
        b = db.business(t["business_id"]) if t.get("business_id") else None
        if not b or not own_lines.enabled():
            return rows, False
        rule = own_lines.built(b)
        placed = _placed(b["id"], int(t["id"])) if t.get("committed_at") and t.get("id") else {}
        named = {str(ln.get("key")) for ln in t.get("lines") or [] if isinstance(ln, dict)
                 and isinstance(ln.get("identity"), dict)}
        total: dict[str, float] = {}
        for r in rows:
            total[r["key"]] = total.get(r["key"], 0.0) + (_f(r.get("qty")) or 0.0)
        lists: dict[str, tuple[list[dict], str]] = {}
        for key, q in total.items():
            kept = placed.get(key)
            if kept and kept.get("items") and kept.get("rule_id"):
                lists[key] = (own_lines.take(kept["items"], q), kept.get("venue") or "")
            elif (rule.get("fp") or key in named) and q > 0 and not (kept and not kept.get("rule_id")):
                got = own_lines.order_items(b, t, key, float(q), rule=rule)
                lists[key] = (own_lines.take(got.get("items") or [], q), got.get("venue") or "")
        if not any(v[0] for v in lists.values()):
            return rows, False
        used: dict[str, float] = {}
        out = []
        for r in rows:
            key, q = r["key"], _f(r.get("qty")) or 0.0
            items, venue = lists.get(key, ([], ""))
            base = {**r, "venue": "", "venue_item_id": "", "item_title": "", "line_qty": r.get("qty")}
            mine = _slice(items, used.get(key, 0.0), q, _f)
            used[key] = used.get(key, 0.0) + q
            if not mine:
                out.append(base)
                continue
            exp = _f(r.get("expected_profit"))
            done = 0.0
            for it in mine:
                u = _f(it.get("units")) or 1.0
                c = _f(it.get("unit_cost"))
                url = str(it.get("url") or "")
                if not re.match(r"^https?://", url, re.I) or _cart(url):
                    url = ""
                out.append({**base, "qty": u, "unit_cost": c, "line_cost": round(u * c, 2) if c is not None else None,
                            "expected_profit": round(exp * u / q, 2) if exp is not None and q else None,
                            "url": url, "venue": str(it.get("venue") or venue),
                            "item_title": str(it.get("title") or ""),
                            "venue_item_id": str(it.get("venue_item_id") or ""), "qty_proposed": None})
                done += u
            if q - done > 1e-9:
                rest = q - done
                out.append({**base, "qty": rest, "unit_cost": None, "line_cost": None, "url": "", "qty_proposed": None,
                            "expected_profit": round(exp * rest / q, 2) if exp is not None else None})
        return out, True
    except Exception:
        return rows, False


def _placed(bid: str, tid: int) -> dict[str, dict]:
    from . import own_lines
    out: dict[str, dict] = {}
    for r in own_lines.lines(bid, trade_id=tid):
        if r.get("withdrawn_at"):
            continue
        items = sorted((i for i in r.get("items") or [] if isinstance(i, dict)),
                       key=lambda i: 0 if i.get("confirmed") else 1)
        view = {"items": [{k: i[k] for k in own_lines.ITEM_FIELDS if k in i} for i in items],
                "rule_id": r.get("grouping_fp") or "", "venue": r.get("venue") or ""}
        for k in r.get("trade_keys") or [r["key"]]:
            k = str(k)
            out[k] = {**view, "items": out[k]["items"] + view["items"]} if k in out else view
    return out


def _slice(items: list[dict], start: float, q: float, _f: Any) -> list[dict]:
    out: list[dict] = []
    at, end = 0.0, start + q
    for it in items:
        u = _f(it.get("units")) or 1.0
        lo, hi = max(at, start), min(at + u, end)
        if hi - lo > 1e-9:
            out.append({**it, "units": hi - lo if abs(hi - lo - u) > 1e-9 else u})
        at += u
        if at >= end - 1e-9:
            break
    return out


def _cart(url: str) -> bool:
    from . import sizing
    return sizing.is_cart_link(url)


def order_csv(t: dict) -> str:
    rows, sized = order_rows(t)
    rows, items = item_rows(t, rows)
    cols = list(CSV_COLUMNS) + (list(ITEM_COLUMNS) if items else []) + (["qty_proposed"] if sized else [])
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(cols)
    for r in rows:
        if items:
            w.writerow([_cell(r["key"]), _cell(r["title"]), _num(r["qty"]), _num(r["unit_cost"]),
                        _num(r["line_cost"]), _num(r["expected_profit"]), _cell(r["url"]), _cell(r["venue"]),
                        _cell(r["venue_item_id"]), _cell(r["item_title"]), _num(r["line_qty"])]
                       + ([_num(r.get("qty_proposed"))] if sized else []))
            continue
        w.writerow([_cell(r["key"]), _cell(r["title"]), _num(r["qty"]), _num(r["unit_cost"]), _num(r["line_cost"]),
                    _num(r["expected_profit"]), _cell(r["url"])] + ([_num(r["qty_proposed"])] if sized else []))
    return buf.getvalue()



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


@router.get("/api/portfolios/{tid}/order.csv")
def get_order_csv(tid: int):
    """The lines to place as a CSV attachment `<business>-portfolio-<id>.csv` (order_rows): never a cart or checkout link, every text cell formula-guarded."""
    from . import businesses, portfolio
    t = portfolio._row(tid)
    if not t:
        raise HTTPException(404, f"no portfolio #{tid}")
    b = db.business(t["business_id"]) or {"name": "business"}
    name = f"{businesses._slug(b['name'])}-portfolio-{int(t['id'])}.csv"
    return Response(order_csv(t), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/api/businesses/{bid}/execution/file")
def get_execution_file(bid: str):
    from . import secretscan, sizing
    b = _biz(bid)
    folder = pathlib.Path(b["folder"]).resolve()
    p = folder / EXECUTION_FILE
    if p.is_symlink() or not p.is_file() or p.resolve().parent != (folder / "research").resolve():
        raise HTTPException(404, WORDS["file_missing"])
    try:
        st = p.stat()
        if st.st_size > FILE_MAX:
            raise HTTPException(422, {"errors": [f"{EXECUTION_FILE} is larger than {FILE_MAX // 1000} KB — open it in "
                                                 "the business folder"]})
        with os.fdopen(os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as fh:
            data = fh.read(FILE_MAX + 1)
    except OSError:
        raise HTTPException(404, f"{EXECUTION_FILE} is not readable now") from None
    if len(data) > FILE_MAX or b"\x00" in data:
        raise HTTPException(422, {"errors": [f"{EXECUTION_FILE} is not a text file of at most {FILE_MAX // 1000} KB"]})
    text = data.decode("utf-8", errors="replace")
    text = sizing.mask_cart_links(secretscan.mask(text, values=secretscan.own_values()))
    return {"name": EXECUTION_FILE, "text": text, "bytes": len(data), "modified": st.st_mtime}
