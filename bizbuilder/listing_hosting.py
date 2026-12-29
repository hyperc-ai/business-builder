from __future__ import annotations

import ipaddress
import json
import time
import urllib.parse
from typing import Any, Iterable

from . import config, content_rights as rights, db, workflow_schema

ASK_MAX, SAVE_MAX = 5000, 500
EARLY_S = 3600.0
EBAY_KEEPS_S = 30 * 86400.0
HOSTS = {"ebay": ("ebayimg.com", "ebaystatic.com", "ebay.com"), "etsy": ("etsystatic.com", "etsy.com"),
         "shopify": ("shopify.com", "shopifycdn.net", "myshopify.com"), "bricklink": ("bricklink.com",)}

WORDS = {
    "venue": "venue: the marketplace's key, as the exit plan's content.venue",
    "account": "account: the name of the Vault entry of the shop's account (at most 120 characters)",
    "images": "images: a list of at most {most} picture ids",
    "save": "save: a list of at most {most} rows {{image, url, venue_id, expires_at}}",
    "row": "save[{i}].image: {got} is no picture of this business",
    "url": "save[{i}].url: an https address of at most 2000 characters that {venue} gave for the picture",
    "url_own": ("save[{i}].url: an address of this app is no address for a listing. Upload the file to {venue} and save "
                "the address it answers with"),
    "expires": "save[{i}].expires_at: epoch seconds, or nothing",
    "refused": "refused: why the marketplace did not take the account's key, in its own words",
    "review": ("{n} addresses of pictures that are gone or past their last day", "deleted"),
}

db.register_schema("""
CREATE TABLE IF NOT EXISTS image_hosted (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  business_id TEXT NOT NULL,
  image_id INTEGER NOT NULL,
  venue TEXT NOT NULL,
  account TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL,
  venue_id TEXT NOT NULL DEFAULT '',
  expires_at REAL,
  saved_at REAL NOT NULL,
  UNIQUE (business_id, image_id, venue, account)
);
""")
TABLES = ("image_hosted",)
workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES,
                                   *(t for t in TABLES if t not in workflow_schema.BUSINESS_TABLES))


def _ids(image_ids: Iterable[Any]) -> list[int]:
    out = []
    for x in image_ids or ():
        if isinstance(x, str) and x.isdigit():
            x = int(x)
        if isinstance(x, int) and not isinstance(x, bool):
            out.append(x)
    return list(dict.fromkeys(out))


def _account(account: Any) -> str:
    return str(account or "").strip()[:120]


def get(b: Any, venue: Any, account: Any, image_ids: Iterable[Any]) -> dict[int, dict]:
    """{picture id: {url, venue_id, expires_at}} of the pictures this account of the marketplace has."""
    ids = _ids(image_ids)
    if not ids:
        return {}
    rows = db.q("SELECT image_id, url, venue_id, expires_at FROM image_hosted WHERE business_id=? AND venue=? AND "
                "account=? AND (expires_at IS NULL OR expires_at>?) AND image_id IN (SELECT value FROM json_each(?))",
                (rights._bid(b), rights.venue(venue), _account(account), time.time() + EARLY_S, json.dumps(ids)))
    return {r["image_id"]: {k: r[k] for k in ("url", "venue_id", "expires_at")} for r in rows}


def all_hosted(b: Any, venue: Any, account: Any, image_ids: Iterable[Any]) -> dict[int, bool]:
    """{picture id: does this account of the marketplace have it now}."""
    ids = _ids(image_ids)
    have = get(b, venue, account, ids)
    return {i: i in have for i in ids}


def _host(url: Any) -> tuple[str, str]:
    if not isinstance(url, str) or len(url) > 2000 or any(c.isspace() or ord(c) < 32 for c in url):
        return "", ""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or u.username or u.password or not u.hostname:
            return "", ""
        return u.hostname.lower().rstrip("."), u.path
    except ValueError:
        return "", ""


def _own(host: str, path: str) -> bool:
    """An address of this app, of the service behind it or of a private network: no marketplace can use it, and it would show the workspace to everyone."""
    ours = {_host(u)[0] for u in (config.PUBLIC_BASE_URL, config.HUB_PUBLIC_URL, config.CONSOLE_URL) if u} - {""}
    if any(host == h or host.endswith("." + h) for h in ours) or path.startswith("/api/images/"):
        return True
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return "." not in host or host.endswith((".local", ".internal", ".localhost", ".lan"))


def _url_refusal(url: Any, venue: str) -> str:
    host, path = _host(url)
    if not host:
        return "url"
    if _own(host, path):
        return "url_own"
    known = HOSTS.get(venue)
    return "" if not known or any(host == h or host.endswith("." + h) for h in known) else "url"


def save(b: Any, venue: Any, account: Any, rows: Any) -> int:
    """Keep the addresses a marketplace gave: [{image, url, venue_id, expires_at}]."""
    from . import images
    key, bid = rights.venue(venue), rights._bid(b)
    if not isinstance(rows, list) or not rows or len(rows) > SAVE_MAX:
        raise rights.Invalid(WORDS["save"].format(most=SAVE_MAX))
    errs, out, now = [], [], time.time()
    for i, r in enumerate(rows):
        r = r if isinstance(r, dict) else {}
        iid = (_ids([r.get("image")]) or [None])[0]
        if iid is None or not images.row(iid, bid):
            errs.append(WORDS["row"].format(i=i, got=repr(r.get("image"))[:60]))
        if bad := _url_refusal(r.get("url"), key):
            errs.append(WORDS[bad].format(i=i, venue=rights.venue_name(key)))
        exp = r.get("expires_at")
        if exp is not None and (isinstance(exp, bool) or not isinstance(exp, (int, float)) or not 0 < exp < 1e11):
            errs.append(WORDS["expires"].format(i=i))
            exp = None
        if exp is None and key == "ebay":
            exp = now + EBAY_KEEPS_S
        out.append((bid, iid, key, _account(account), r.get("url"), str(r.get("venue_id") or "")[:200], exp, now))
    if errs:
        raise rights.Invalid(errs[:20])
    with db._write_lock:
        for row in out:
            db.x("INSERT INTO image_hosted (business_id, image_id, venue, account, url, venue_id, expires_at, saved_at) "
                 "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (business_id, image_id, venue, account) DO UPDATE SET "
                 "url=excluded.url, venue_id=excluded.venue_id, expires_at=excluded.expires_at, "
                 "saved_at=excluded.saved_at", row)
    from . import market_access
    market_access.works(bid, account)
    return len(out)


def command(b: dict, body: dict) -> dict:
    def go() -> dict:
        errs, v, a = [], body.get("venue"), body.get("account")
        if not isinstance(v, str) or not v.strip() or len(v) > 80:
            errs.append(WORDS["venue"])
        if a is not None and (not isinstance(a, str) or len(a.strip()) > 120):
            errs.append(WORDS["account"])
        ids, rows, no = body.get("images"), body.get("save"), body.get("refused")
        if no is not None and not errs:
            if not isinstance(no, str) or not no.strip():
                raise rights.Invalid([WORDS["refused"]])
            from . import market_access
            market_access.refused(b, a, no)
            return {"ok": True}
        if rows is None and ids is None or ids is not None and (not isinstance(ids, list) or len(ids) > ASK_MAX):
            errs.append(WORDS["images"].format(most=ASK_MAX))
        if errs:
            raise rights.Invalid(errs)
        out: dict[str, Any] = {} if rows is None else {"saved": save(b, v, a, rows)}
        return {**out, "hosted": {str(k): x for k, x in get(b, v, a, ids or []).items()}}
    return rights.robot_say(go)


def review(b: dict, now: float, apply: bool) -> list[dict]:
    """reconcile.check_image_hosted: an address whose picture is gone, or whose day is past, is deleted."""
    sql = ("FROM image_hosted WHERE business_id=? AND ((expires_at IS NOT NULL AND expires_at<?) OR image_id NOT IN "
           "(SELECT id FROM image_files WHERE business_id=?))")
    args = (b["id"], now, b["id"])
    n = int((db.q1("SELECT COUNT(*) n " + sql, args) or {}).get("n") or 0)
    if not n:
        return []
    if apply:
        db.x("DELETE " + sql, args)
    return [{"check": "image_hosted_over", "problem": WORDS["review"][0].format(n=n), "evidence": f"{n}",
             "fix": WORDS["review"][1], "applied": bool(apply)}]
