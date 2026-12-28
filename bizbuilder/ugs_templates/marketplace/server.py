#!/usr/bin/env python3
"""Shared marketplace seller account — a HyperC user-generated service (UGS) template."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import random
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import hyperc_ugs_sig as ugs_sig

VERSION = "1.0.0"
UNITS_PER_CREDIT = 8000
MAX_BODY = 256 << 10
MAX_TARGET = 4096
DEFAULT_PRICES = {"listing.created": "0.05", "listing.sold": "0.25"}
EVENTS_PER_POST = 500

SKU_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}")
ACCOUNT_RE = re.compile(r"0|[1-9][0-9]{0,18}")
TEST_ACCOUNT = "0"
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
SERVICE_ID_RE = re.compile(r"[a-z][a-z0-9-]{2,47}")
EVENT_ID_BAD = re.compile(r"[^A-Za-z0-9:_.-]")
UPSTREAM_SKU_RE = re.compile(r"t([1-9][0-9]{0,18})-(.+)")
CURRENCY_RE = re.compile(r"[A-Z]{3}")
BAD_RAW = ("%2f", "%5c", "\\", "%00", "\x00", "\r", "\n", "%0d", "%0a")

CONDITIONS = frozenset((
    "NEW", "LIKE_NEW", "NEW_OTHER", "NEW_WITH_DEFECTS", "CERTIFIED_REFURBISHED", "EXCELLENT_REFURBISHED",
    "VERY_GOOD_REFURBISHED", "GOOD_REFURBISHED", "SELLER_REFURBISHED", "USED_EXCELLENT", "USED_VERY_GOOD",
    "USED_GOOD", "USED_ACCEPTABLE", "FOR_PARTS_OR_NOT_WORKING", "PRE_OWNED_EXCELLENT", "PRE_OWNED_FAIR"))

SETTINGS = (
    ("marketplace_id", "eBay marketplace", "EBAY_US", r"EBAY_[A-Z_]{2,10}", False,
     "The eBay site every offer is listed on, e.g. EBAY_US, EBAY_GB, EBAY_DE."),
    ("merchant_location_key", "Inventory location key", "", r"[A-Za-z0-9_-]{1,36}", True,
     "The key of the seller account's inventory location (eBay: createInventoryLocation) items ship from."),
    ("fulfillment_policy_id", "Shipping (fulfillment) policy id", "", r"[A-Za-z0-9_-]{1,64}", True,
     "The id of the seller account's fulfillment business policy."),
    ("payment_policy_id", "Payment policy id", "", r"[A-Za-z0-9_-]{1,64}", True,
     "The id of the seller account's payment business policy."),
    ("return_policy_id", "Return policy id", "", r"[A-Za-z0-9_-]{1,64}", True,
     "The id of the seller account's return business policy."),
    ("category_default", "Default category id", "", r"[0-9]{1,10}", False,
     "The eBay category used when a colleague's offer names none."),
)
SETTING_KEYS = tuple(s[0] for s in SETTINGS)

WORDS = {
    "unsigned": "This service answers only requests that HyperC's group proxy signed. Call it through the HyperC "
                "gateway (`hcb ugs call <service id> …` or `$UGS/svc/<service id>/…`).",
    "not_configured": "This service has no signing secret yet (HYPERC_UGS_SECRET): start it from the Business "
                      "Builder's Services page.",
    "stale_key": "The request was signed with another key generation than this service holds: the signing secret "
                 "was rotated — the service must be restarted with the new one.",
    "wrong_service": "The request names a service id this process does not serve (HYPERC_UGS_SERVICE_IDS).",
    "owner_only": "Only the owner of this shared seller account may use the /admin routes.",
    "replay": "This request was already received (same X-HyperC-Request-Id): it is not applied twice.",
    "billing_off": "Test (mock) mode: nothing is billed — no listing or sale costs credits.",
    "billing_on": "Publishing a listing costs {created} credits; a listing's first sale costs {sold} credits. Reading, "
                  "editing items and offers, withdrawing and orders are free.",
    "owner_free": "your own listings are free",
    "test_free": "a local test call (account 0, the Business Builder's Test as a colleague) is never billed",
    "sold_once": "listing.sold is charged once per listing (its first sale)",
    "unbound": "the listing was not published through HyperC's gateway (no request id to bind the charge to)",
    "mock_only": "simulate-sale exists only in the test (mock) mode — real sales come from eBay's orders.",
    "ebay_only": "Orders are read from eBay only in the ebay mode.",
    "ebay_creds": "The real eBay mode needs EBAY_CLIENT_ID, EBAY_CLIENT_SECRET and EBAY_REFRESH_TOKEN, bound from "
                  "the owner's Passwords & Keys (entries ebay-client-id, ebay-client-secret, ebay-refresh-token) on "
                  "the Services page.",
    "ebay_token": "eBay refused the seller account's refresh token — the owner must renew it (the "
                  "ebay-refresh-token entry in Passwords & Keys; a refresh token lasts about 18 months) and restart "
                  "the service.",
    "ebay_down": "eBay could not be reached; try again in a minute.",
    "settings_incomplete": "The account owner has not finished the seller settings ({missing}): ask them to fill "
                           "them in (Business Builder → Services → the service → Seller settings).",
    "other_mode": "This {what} was created in the {mode} mode and cannot be used in the {now} mode: create it again.",
    "inherited": "{field} is set by the seller account's owner for everyone; the value you sent was ignored.",
    "accounting_note": "Charges are what this service reported to HyperC; HyperC's own figures (Business Builder → "
                       "Services → callers served) are authoritative.",
    "expired": "not delivered to HyperC before the listing's window for later charges closed: never charged",
    "settings_note": "Colleagues inherit these on every offer and cannot override them. To change them, edit "
                     "`values` and save (only the keys of `values` are read).",
}



def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _env_float(name: str, default: float, lo: float = 0.0) -> float:
    raw = _env(name)
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        raise SystemExit(f"marketplace: {name}={raw!r} is not a number")
    if v < lo:
        raise SystemExit(f"marketplace: {name} must be ≥ {lo}")
    return v


def parse_service_ids(raw: str) -> tuple[str, ...]:
    """HYPERC_UGS_SERVICE_IDS: a JSON list or comma/space separated ids."""
    raw = (raw or "").strip()
    items: list = []
    if raw.startswith("["):
        try:
            items = json.loads(raw)
        except ValueError:
            items = []
    else:
        items = re.split(r"[\s,]+", raw)
    return tuple(i for i in (str(x).strip() for x in items if x) if SERVICE_ID_RE.fullmatch(i))


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8790
    data_dir: Path = HERE / "data"
    service_json: Path = HERE / "service.json"
    secret: str = ""
    key_gen: str = "1"
    prev_secret: str = ""
    prev_key_gen: str = ""
    service_ids: tuple = ()
    gateway: str = ""
    owner: str = ""
    adapter: str = "mock"
    bill_mock: bool = False
    sale_rate: float = 0.0
    tick_s: float = 60.0
    outbox_s: float = 15.0
    outbox_max_backoff_s: float = 900.0
    unpaid_retry_s: float = 21600.0
    usage_min_gap_s: float = 6.0
    async_window_days: float = 30.0
    order_poll_s: float = 300.0
    usage_bearer: str = ""
    ebay_api_base: str = "https://api.sandbox.ebay.com"
    ebay_client_id: str = ""
    ebay_client_secret: str = ""
    ebay_refresh_token: str = ""
    ebay_scopes: str = ("https://api.ebay.com/oauth/api_scope/sell.inventory "
                        "https://api.ebay.com/oauth/api_scope/sell.fulfillment")
    ebay_content_language: str = "en-US"
    max_threads: int = 32

    @classmethod
    def from_env(cls) -> "Config":
        c = cls()
        c.host = _env("MARKETPLACE_HOST", "127.0.0.1")
        try:
            c.port = int(_env("PORT", "8790"))
        except ValueError:
            raise SystemExit("marketplace: PORT is not a number")
        c.data_dir = Path(_env("MARKETPLACE_DATA_DIR") or HERE / "data")
        c.service_json = Path(_env("MARKETPLACE_SERVICE_JSON") or HERE / "service.json")
        c.secret = _env("HYPERC_UGS_SECRET")
        c.key_gen = _env("HYPERC_UGS_KEY_GEN", "1")
        c.prev_secret = _env("HYPERC_UGS_PREV_SECRET")
        c.prev_key_gen = _env("HYPERC_UGS_PREV_KEY_GEN")
        c.service_ids = parse_service_ids(_env("HYPERC_UGS_SERVICE_IDS"))
        c.gateway = _env("HYPERC_UGS_GATEWAY").rstrip("/")
        c.owner = _env("HYPERC_OWNER_ACCOUNT")
        c.adapter = (_env("MARKETPLACE_ADAPTER") or _env("EBAY_MODE") or "mock").lower()
        if c.adapter not in ("mock", "ebay"):
            raise SystemExit(f"marketplace: MARKETPLACE_ADAPTER must be mock or ebay, not {c.adapter!r}")
        c.bill_mock = _env("MARKETPLACE_BILL_MOCK") == "1"
        c.sale_rate = _env_float("MARKETPLACE_SALE_RATE", 0.0)
        c.tick_s = _env_float("MARKETPLACE_TICK_S", 60.0, 0.05)
        c.outbox_s = _env_float("MARKETPLACE_OUTBOX_S", 15.0, 0.05)
        c.outbox_max_backoff_s = _env_float("MARKETPLACE_OUTBOX_MAX_BACKOFF_S", 900.0, 0.05)
        c.unpaid_retry_s = _env_float("MARKETPLACE_UNPAID_RETRY_S", 21600.0, 0.05)
        c.usage_min_gap_s = _env_float("MARKETPLACE_USAGE_MIN_GAP_S", 6.0, 0.0)
        c.async_window_days = _env_float("MARKETPLACE_ASYNC_WINDOW_DAYS", 30.0, 0.0)
        c.order_poll_s = _env_float("MARKETPLACE_ORDER_POLL_S", 300.0, 1.0)
        c.usage_bearer = _env("MARKETPLACE_USAGE_BEARER")
        c.ebay_api_base = (_env("EBAY_API_BASE") or c.ebay_api_base).rstrip("/")
        c.ebay_client_id = _env("EBAY_CLIENT_ID")
        c.ebay_client_secret = _env("EBAY_CLIENT_SECRET")
        c.ebay_refresh_token = _env("EBAY_REFRESH_TOKEN")
        c.ebay_scopes = _env("EBAY_SCOPES") or c.ebay_scopes
        c.ebay_content_language = _env("EBAY_CONTENT_LANGUAGE") or c.ebay_content_language
        return c

    def secret_for(self, gen: str) -> str | None:
        if gen == self.key_gen:
            return self.secret
        if self.prev_secret and gen and gen == self.prev_key_gen:
            return self.prev_secret
        return None



class ApiError(Exception):

    def __init__(self, status: int, error_id: int, message: str, *, domain: str = "API_MARKETPLACE",
                 category: str = "REQUEST", parameters: dict | None = None, headers: dict | None = None,
                 errors: list | None = None):
        super().__init__(message)
        self.status, self.error_id, self.message = status, error_id, message
        self.domain, self.category, self.parameters = domain, category, parameters
        self.headers = headers or {}
        self.errors = errors

    def body(self) -> dict:
        if self.errors:
            return {"errors": self.errors}
        e: dict[str, Any] = {"errorId": self.error_id, "domain": self.domain, "category": self.category,
                             "message": self.message}
        if self.parameters:
            e["parameters"] = [{"name": k, "value": str(v)} for k, v in self.parameters.items()]
        return {"errors": [e]}


def bad_request(message: str, **params) -> ApiError:
    return ApiError(400, 2004, message, parameters=params or None)


def invalid_field(name: str, message: str) -> ApiError:
    return ApiError(400, 25709, message, domain="API_INVENTORY", parameters={"field": name})


def not_found(what: str, domain: str = "API_INVENTORY") -> ApiError:
    return ApiError(404, 25710, f"We didn't find the {what} you are requesting.", domain=domain)


def conflict(message: str, domain: str = "API_INVENTORY", error_id: int = 25713) -> ApiError:
    return ApiError(409, error_id, message, domain=domain, category="BUSINESS")


def unauthorized(reason: str, message: str) -> ApiError:
    return ApiError(401, 1001, message, domain="ACCESS", parameters={"reason": reason})


def forbidden(message: str) -> ApiError:
    return ApiError(403, 1100, message, domain="ACCESS")


def bad_path() -> ApiError:
    return ApiError(400, 2004, "The request path is not valid (dot segments, encoded slashes or control "
                               "characters are refused).", parameters={"reason": "bad_path"})



def units_of(price: Any) -> int:
    try:
        d = Decimal(str(price))
    except InvalidOperation:
        raise ValueError(f"not a number: {price!r}")
    u = d * UNITS_PER_CREDIT
    if not d.is_finite() or d < 0 or u != u.to_integral_value():
        raise ValueError(f"not a whole number of units: {price!r}")
    return int(u)


def credits(units: int) -> str:
    return format((Decimal(int(units or 0)) / UNITS_PER_CREDIT).normalize(), "f")


def money(v: Any, name: str) -> Decimal:
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, AttributeError):
        raise invalid_field(name, f"{name} must be a decimal amount such as \"12.50\".")
    if not d.is_finite() or d <= 0 or d > Decimal("10000000") or d.as_tuple().exponent < -2:
        raise invalid_field(name, f"{name} must be more than 0, at most 10000000, with at most two decimals.")
    return d.quantize(Decimal("0.01"))


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
        f"{int((ts % 1) * 1000):03d}Z"


def parse_iso(s: Any) -> float | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _digits(n: int) -> str:
    return str(secrets.randbelow(9) + 1) + "".join(str(secrets.randbelow(10)) for _ in range(n - 1))


def upstream_sku(account: str, sku: str) -> str:
    """The marketplace-side SKU: colleagues' SKUs never collide in the shared seller account."""
    return f"t{account}-{sku}"


def load_prices(path: Path) -> dict[str, int]:
    """Meter prices in units, from service.json's pricing (what HyperC charges per the published pricing) — the template's defaults when the file or a price is missing/invalid."""
    try:
        meters = ((json.loads(path.read_text()).get("pricing") or {}).get("meters") or {})
    except (OSError, ValueError, AttributeError):
        meters = {}
    out = {}
    for name, default in DEFAULT_PRICES.items():
        try:
            out[name] = units_of((meters.get(name) or {}).get("price", default))
        except (ValueError, AttributeError):
            out[name] = units_of(default)
    return out


def _str(v: Any, name: str, max_len: int, *, required: bool = False, pattern: str | None = None,
         multiline: bool = False) -> str | None:
    if v is None or v == "":
        if required:
            raise invalid_field(name, f"{name} is required.")
        return None
    if not isinstance(v, str):
        raise invalid_field(name, f"{name} must be a string.")
    v = v.strip()
    if not v and required:
        raise invalid_field(name, f"{name} is required.")
    if len(v) > max_len:
        raise invalid_field(name, f"{name} is longer than {max_len} characters.")
    if any(ord(ch) < 32 and not (multiline and ch in "\n\t") for ch in v) or "\x7f" in v:
        raise invalid_field(name, f"{name} contains control characters.")
    if pattern and v and not re.fullmatch(pattern, v):
        raise invalid_field(name, f"{name} has an invalid value.")
    return v or None


def _int(v: Any, name: str, lo: int, hi: int, *, default: int | None = None) -> int | None:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        raise invalid_field(name, f"{name} must be a whole number.")
    if isinstance(v, str) and re.fullmatch(r"-?[0-9]{1,12}", v.strip()):
        v = int(v.strip())
    if not isinstance(v, int):
        raise invalid_field(name, f"{name} must be a whole number.")
    if not lo <= v <= hi:
        raise invalid_field(name, f"{name} must be between {lo} and {hi}.")
    return v


def clean_item(body: dict) -> dict:
    """An inventory item as eBay's createOrReplaceInventoryItem takes it (the fields this service keeps)."""
    avail = body.get("availability") or {}
    if not isinstance(avail, dict):
        raise invalid_field("availability", "availability must be an object.")
    ship = avail.get("shipToLocationAvailability") or {}
    if not isinstance(ship, dict):
        raise invalid_field("availability.shipToLocationAvailability", "shipToLocationAvailability must be an "
                                                                       "object.")
    qty = _int(ship.get("quantity"), "availability.shipToLocationAvailability.quantity", 0, 1_000_000, default=0)
    condition = (_str(body.get("condition"), "condition", 40) or "NEW").upper()
    if condition not in CONDITIONS:
        raise invalid_field("condition", "condition must be one of eBay's conditions "
                                         f"({', '.join(sorted(CONDITIONS))}).")
    p = body.get("product")
    if not isinstance(p, dict):
        raise invalid_field("product", "product is required: {\"title\": …, \"description\": …}.")
    product: dict[str, Any] = {"title": _str(p.get("title"), "product.title", 80, required=True)}
    for key, n in (("description", 4000), ("brand", 65), ("mpn", 65), ("subtitle", 55)):
        v = _str(p.get(key), f"product.{key}", n, multiline=key == "description")
        if v:
            product[key] = v
    aspects = p.get("aspects")
    if aspects not in (None, {}):
        if not isinstance(aspects, dict) or len(aspects) > 60:
            raise invalid_field("product.aspects", "product.aspects must be an object of at most 60 names.")
        clean_aspects = {}
        for k, vals in aspects.items():
            k = _str(k, "product.aspects name", 65, required=True)
            if not isinstance(vals, list) or not 1 <= len(vals) <= 30:
                raise invalid_field("product.aspects", f"product.aspects.{k} must be a list of 1 to 30 values.")
            clean_aspects[k] = [_str(x, f"product.aspects.{k}", 65, required=True) for x in vals]
        product["aspects"] = clean_aspects
    for key, n in (("imageUrls", 24), ("upc", 10), ("ean", 10), ("isbn", 10)):
        vals = p.get(key)
        if vals in (None, []):
            continue
        if not isinstance(vals, list) or len(vals) > n:
            raise invalid_field(f"product.{key}", f"product.{key} must be a list of at most {n} values.")
        if key == "imageUrls":
            vals = [_str(u, "product.imageUrls", 500, required=True, pattern=r"https://[^\s]+") for u in vals]
        else:
            vals = [_str(str(u) if isinstance(u, int) else u, f"product.{key}", 20, required=True,
                         pattern=r"[0-9X-]+") for u in vals]
        product[key] = vals
    out: dict[str, Any] = {"availability": {"shipToLocationAvailability": {"quantity": qty}},
                           "condition": condition, "product": product}
    cd = _str(body.get("conditionDescription"), "conditionDescription", 1000, multiline=True)
    if cd:
        out["conditionDescription"] = cd
    return out


def clean_offer(body: dict) -> tuple[dict, list]:
    spec: dict[str, Any] = {"sku": _str(body.get("sku"), "sku", 40, required=True, pattern=SKU_RE.pattern)}
    fmt = body.get("format") or "FIXED_PRICE"
    if fmt != "FIXED_PRICE":
        raise invalid_field("format", "Only FIXED_PRICE offers are supported.")
    spec["format"] = "FIXED_PRICE"
    q = _int(body.get("availableQuantity"), "availableQuantity", 0, 1_000_000)
    if q is not None:
        spec["availableQuantity"] = q
    cat = _str(body.get("categoryId"), "categoryId", 10, pattern=r"[0-9]{1,10}")
    if cat:
        spec["categoryId"] = cat
    desc = _str(body.get("listingDescription"), "listingDescription", 50000, multiline=True)
    if desc:
        spec["listingDescription"] = desc
    lim = _int(body.get("quantityLimitPerBuyer"), "quantityLimitPerBuyer", 1, 10000)
    if lim is not None:
        spec["quantityLimitPerBuyer"] = lim
    ps = body.get("pricingSummary")
    if ps not in (None, {}):
        price = ps.get("price") if isinstance(ps, dict) else None
        if not isinstance(price, dict):
            raise invalid_field("pricingSummary.price", "pricingSummary.price must be {\"value\": \"12.50\", "
                                                        "\"currency\": \"USD\"}.")
        value = money(price.get("value"), "pricingSummary.price.value")
        cur = _str(price.get("currency"), "pricingSummary.price.currency", 3, pattern=CURRENCY_RE.pattern) or "USD"
        spec["pricingSummary"] = {"price": {"value": str(value), "currency": cur}}
    warnings = [{"errorId": 25025, "domain": "API_INVENTORY", "category": "WARNING",
                 "message": WORDS["inherited"].format(field=k)}
                for k in ("marketplaceId", "merchantLocationKey", "listingPolicies") if k in body]
    return spec, warnings


def apply_settings(spec: dict, s: dict) -> dict:
    o = dict(spec)
    o["marketplaceId"] = s.get("marketplace_id") or "EBAY_US"
    if s.get("merchant_location_key"):
        o["merchantLocationKey"] = s["merchant_location_key"]
    pol = {k: s[f] for k, f in (("fulfillmentPolicyId", "fulfillment_policy_id"),
                                 ("paymentPolicyId", "payment_policy_id"),
                                 ("returnPolicyId", "return_policy_id")) if s.get(f)}
    if pol:
        o["listingPolicies"] = pol
    if not o.get("categoryId") and s.get("category_default"):
        o["categoryId"] = s["category_default"]
    return o


def settings_missing(s: dict) -> list[str]:
    return [k for k, _l, _d, _p, needed, _h in SETTINGS if needed and not s.get(k)]



SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS tenants(account TEXT PRIMARY KEY, username TEXT, email TEXT, groups TEXT, via TEXT,
    first_seen REAL, last_seen REAL, calls INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS items(tenant TEXT NOT NULL, sku TEXT NOT NULL, upstream_sku TEXT NOT NULL,
    body TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 0, adapter TEXT NOT NULL, created_at REAL, updated_at REAL,
    PRIMARY KEY(tenant, sku));
CREATE TABLE IF NOT EXISTS offers(offer_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, sku TEXT NOT NULL,
    spec TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL, listing_id TEXT, adapter TEXT NOT NULL,
    created_at REAL, updated_at REAL);
CREATE INDEX IF NOT EXISTS offers_tenant ON offers(tenant, sku);
CREATE TABLE IF NOT EXISTS listings(listing_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, offer_id TEXT NOT NULL,
    sku TEXT NOT NULL, title TEXT, price TEXT, currency TEXT, quantity INTEGER NOT NULL DEFAULT 0,
    sold INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, end_reason TEXT, request_id TEXT, service_id TEXT,
    adapter TEXT NOT NULL, created_at REAL, ended_at REAL, sold_units INTEGER);
CREATE INDEX IF NOT EXISTS listings_tenant ON listings(tenant, status);
CREATE TABLE IF NOT EXISTS orders(order_id TEXT NOT NULL, line_item_id TEXT NOT NULL, tenant TEXT NOT NULL,
    listing_id TEXT, sku TEXT, quantity INTEGER NOT NULL DEFAULT 1, total TEXT, currency TEXT, order_json TEXT,
    adapter TEXT NOT NULL, created_at REAL, PRIMARY KEY(order_id, line_item_id));
CREATE INDEX IF NOT EXISTS orders_tenant ON orders(tenant, created_at);
CREATE TABLE IF NOT EXISTS charges(id INTEGER PRIMARY KEY AUTOINCREMENT, tenant TEXT NOT NULL, meter TEXT NOT NULL,
    ref TEXT, order_id TEXT, request_id TEXT, service_id TEXT, quantity INTEGER NOT NULL DEFAULT 1,
    units INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, reason TEXT, event_id TEXT UNIQUE, created_at REAL,
    updated_at REAL);
CREATE INDEX IF NOT EXISTS charges_tenant ON charges(tenant, meter, state);
CREATE TABLE IF NOT EXISTS outbox(event_id TEXT PRIMARY KEY, service_id TEXT NOT NULL, account_id TEXT NOT NULL,
    meter TEXT NOT NULL, quantity INTEGER NOT NULL, request_id TEXT NOT NULL, state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL, give_up_at REAL, last_attempt_at REAL,
    last_error TEXT, result TEXT, units INTEGER, reason TEXT, created_at REAL, answered_at REAL);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(state, next_at);
CREATE TABLE IF NOT EXISTS seen_requests(request_id TEXT PRIMARY KEY, ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""
MIGRATIONS = (("listings", "sold_units", "INTEGER"),)


class DB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        gi = path.parent / ".gitignore"
        if not gi.exists():
            gi.write_text("# the marketplace's data (tenants, ledger, outbox): never committed\n*\n")
        c = self.connect()
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            for table, col, decl in MIGRATIONS:
                if col not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        finally:
            c.close()

    def connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA synchronous=FULL")
        return c


@contextlib.contextmanager
def tx(c: sqlite3.Connection):
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.execute("ROLLBACK")
        raise
    else:
        c.execute("COMMIT")



class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def http_request(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
                 timeout: float = 30.0, max_bytes: int = 10 << 20) -> tuple[int, bytes]:
    """(status, body) of one request; a network failure raises OSError/URLError to the caller."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read(max_bytes + 1)[:max_bytes]
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(max_bytes + 1)[:max_bytes]
        except Exception:
            raw = b""
        finally:
            e.close()
        return e.code, raw


def _json_or_none(raw: bytes) -> Any:
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None



class MockAdapter:
    """The marketplace simulated locally: ids are made up, nothing leaves this machine."""
    name = "mock"

    def put_item(self, up_sku: str, item: dict) -> None:
        pass

    def delete_item(self, up_sku: str) -> None:
        pass

    def create_offer(self, body: dict) -> str:
        return _digits(11)

    def update_offer(self, offer_id: str, body: dict) -> None:
        pass

    def delete_offer(self, offer_id: str) -> None:
        pass

    def publish(self, offer_id: str) -> str:
        return "1" + _digits(11)

    def withdraw(self, offer_id: str) -> None:
        pass

    def orders(self, since_iso: str) -> list[dict]:
        return []


class EbayAdapter:
    """eBay's Sell Inventory + Fulfillment REST APIs on the shared seller account's OAuth user token, refreshed from the long-lived refresh token (user access tokens last about 2 hours)."""
    name = "ebay"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires = 0.0

    def token(self, *, force: bool = False) -> str:
        cfg = self.cfg
        with self._lock:
            if not force and self._token and time.time() < self._expires - 120:
                return self._token
            if not (cfg.ebay_client_id and cfg.ebay_client_secret and cfg.ebay_refresh_token):
                raise ApiError(503, 25001, WORDS["ebay_creds"], domain="ACCESS", category="APPLICATION")
            basic = base64.b64encode(f"{cfg.ebay_client_id}:{cfg.ebay_client_secret}".encode()).decode()
            form = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": cfg.ebay_refresh_token,
                                           "scope": cfg.ebay_scopes}).encode()
            try:
                status, raw = http_request("POST", cfg.ebay_api_base + "/identity/v1/oauth2/token", data=form,
                                           headers={"Content-Type": "application/x-www-form-urlencoded",
                                                    "Authorization": f"Basic {basic}",
                                                    "Accept": "application/json"})
            except (OSError, urllib.error.URLError):
                raise ApiError(502, 25001, WORDS["ebay_down"], category="APPLICATION")
            obj = _json_or_none(raw)
            tok = obj.get("access_token") if isinstance(obj, dict) else None
            if status != 200 or not isinstance(tok, str) or not tok:
                raise ApiError(502, 25001, WORDS["ebay_token"], domain="ACCESS", category="APPLICATION")
            try:
                life = max(60, int(obj.get("expires_in") or 7200))
            except (TypeError, ValueError):
                life = 7200
            self._token, self._expires = tok, time.time() + life
            return tok

    def call(self, method: str, path: str, *, body: dict | None = None, query: dict | None = None,
             ok: tuple = (200, 201, 204)) -> dict:
        url = self.cfg.ebay_api_base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (0, 1):
            headers = {"Authorization": f"Bearer {self.token(force=attempt == 1)}", "Accept": "application/json",
                       "Content-Language": self.cfg.ebay_content_language,
                       "Accept-Language": self.cfg.ebay_content_language}
            if data is not None:
                headers["Content-Type"] = "application/json"
            try:
                status, raw = http_request(method, url, data=data, headers=headers)
            except (OSError, urllib.error.URLError):
                raise ApiError(502, 25001, WORDS["ebay_down"], category="APPLICATION")
            if status == 401 and attempt == 0:
                continue
            obj = _json_or_none(raw)
            if status in ok:
                return obj if isinstance(obj, dict) else {}
            raise self._failure(status, obj)
        raise ApiError(502, 25001, WORDS["ebay_token"], domain="ACCESS", category="APPLICATION")

    @staticmethod
    def _failure(status: int, obj: Any) -> ApiError:
        errs = obj.get("errors") if isinstance(obj, dict) else None
        clean = []
        for e in (errs if isinstance(errs, list) else [])[:10]:
            if not isinstance(e, dict):
                continue
            try:
                eid = int(e.get("errorId"))
            except (TypeError, ValueError):
                eid = 25001
            clean.append({"errorId": eid, "domain": str(e.get("domain") or "API_INVENTORY")[:64],
                          "category": str(e.get("category") or "REQUEST")[:32],
                          "message": "eBay: " + str(e.get("message") or "")[:1000]})
        out = status if 400 <= status < 500 and status not in (401, 403) else 502
        if not clean:
            clean = [{"errorId": 25001, "domain": "API_INVENTORY", "category": "APPLICATION",
                      "message": f"eBay answered HTTP {status}."}]
        return ApiError(out, clean[0]["errorId"], clean[0]["message"], errors=clean)

    @staticmethod
    def _q(v: str) -> str:
        return urllib.parse.quote(v, safe="")

    def put_item(self, up_sku: str, item: dict) -> None:
        self.call("PUT", f"/sell/inventory/v1/inventory_item/{self._q(up_sku)}", body=item)

    def delete_item(self, up_sku: str) -> None:
        self.call("DELETE", f"/sell/inventory/v1/inventory_item/{self._q(up_sku)}", ok=(200, 204, 404))

    def create_offer(self, body: dict) -> str:
        r = self.call("POST", "/sell/inventory/v1/offer", body=body, ok=(200, 201))
        oid = str(r.get("offerId") or "")
        if not ID_RE.fullmatch(oid):
            raise ApiError(502, 25001, "eBay's createOffer answer carried no offerId.", category="APPLICATION")
        return oid

    def update_offer(self, offer_id: str, body: dict) -> None:
        self.call("PUT", f"/sell/inventory/v1/offer/{self._q(offer_id)}", body=body)

    def delete_offer(self, offer_id: str) -> None:
        self.call("DELETE", f"/sell/inventory/v1/offer/{self._q(offer_id)}", ok=(200, 204, 404))

    def publish(self, offer_id: str) -> str:
        r = self.call("POST", f"/sell/inventory/v1/offer/{self._q(offer_id)}/publish", body={})
        lid = str(r.get("listingId") or "")
        if not ID_RE.fullmatch(lid):
            raise ApiError(502, 25001, "eBay's publishOffer answer carried no listingId.", category="APPLICATION")
        return lid

    def withdraw(self, offer_id: str) -> None:
        self.call("POST", f"/sell/inventory/v1/offer/{self._q(offer_id)}/withdraw", body={})

    def orders(self, since_iso: str, *, limit: int = 200, max_pages: int = 50) -> list[dict]:
        """getOrders since `since_iso` (creationdate filter), every page."""
        out: list[dict] = []
        for page in range(max_pages):
            r = self.call("GET", "/sell/fulfillment/v1/order",
                          query={"filter": f"creationdate:[{since_iso}..]", "limit": limit, "offset": page * limit})
            got = [o for o in (r.get("orders") or []) if isinstance(o, dict)]
            out += got
            if len(got) < limit:
                break
        return out



@dataclass
class Ctx:
    """Who is calling — every field from the verified, signed headers."""
    account: str
    username: str
    email: str
    email_verified: bool
    owner: bool
    service_id: str
    request_id: str
    groups: str
    via: str


@dataclass
class Req:
    c: sqlite3.Connection | None
    params: dict
    query: dict
    body: bytes
    headers: Any = None
    method: str = "GET"

    def q(self, name: str) -> str | None:
        v = self.query.get(name)
        return v[0] if v else None

    def qint(self, name: str, default: int, lo: int, hi: int) -> int:
        raw = self.q(name)
        if raw in (None, ""):
            return default
        if not re.fullmatch(r"[0-9]{1,9}", raw) or not lo <= int(raw) <= hi:
            raise bad_request(f"{name} must be a whole number between {lo} and {hi}.", **{name: raw})
        return int(raw)

    def json(self, *, required: bool = True) -> dict:
        if not self.body:
            if required:
                raise bad_request("A JSON object is required as the request body.")
            return {}
        try:
            v = json.loads(self.body)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise bad_request("The request body is not valid JSON.")
        if not isinstance(v, dict):
            raise bad_request("The request body must be a JSON object.")
        return v


class Marketplace:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.db = DB(cfg.data_dir / "marketplace.db")
        self.prices = load_prices(cfg.service_json)
        self.adapter: MockAdapter | EbayAdapter = EbayAdapter(cfg) if cfg.adapter == "ebay" else MockAdapter()
        self.kick = threading.Event()
        self.stop = threading.Event()
        self._locks = [threading.Lock() for _ in range(64)]
        self._sync_lock = threading.Lock()
        self._last_post: dict[str, float] = {}
        try:
            self._openapi = (HERE / "openapi.json").read_bytes()
        except OSError:
            self._openapi = b""

    @property
    def billing(self) -> bool:
        """Real eBay bills; the test (mock) mode bills only with MARKETPLACE_BILL_MOCK=1."""
        return self.cfg.adapter == "ebay" or self.cfg.bill_mock

    def lock(self, key: str) -> threading.Lock:
        return self._locks[hash(key) % len(self._locks)]

    def authenticate(self, method: str, raw_target: str, headers: Any, body: bytes) -> Ctx:
        cfg = self.cfg

        def one(name: str) -> str:
            vals = headers.get_all(name) or []
            if len(vals) > 1:
                raise bad_request(f"The header {name} appears more than once.")
            return vals[0] if vals else ""

        h = {n: one(n) for n in ugs_sig.SIGNED}
        h["x-hyperc-signature"] = one("x-hyperc-signature")
        if not h["x-hyperc-signature"]:
            raise unauthorized("missing", WORDS["unsigned"])
        if not cfg.secret:
            raise unauthorized("not_configured", WORDS["not_configured"])
        secret = cfg.secret_for(h["x-hyperc-key-gen"])
        if secret is None:
            raise unauthorized("stale_key", WORDS["stale_key"])
        why = ugs_sig.verify_request(secret, method, raw_target, h, one("content-type"), body)
        if why:
            raise unauthorized(why, WORDS["unsigned"] + f" ({why})")
        sid = h["x-hyperc-service"]
        if sid not in cfg.service_ids:
            raise unauthorized("wrong_service", WORDS["wrong_service"])
        acct, rid = h["x-hyperc-account"], h["x-hyperc-request-id"]
        if not ACCOUNT_RE.fullmatch(acct):
            raise unauthorized("bad_account", "X-HyperC-Account is not an account id.")
        if not REQUEST_ID_RE.fullmatch(rid):
            raise unauthorized("bad_request_id", "X-HyperC-Request-Id is not valid.")
        return Ctx(account=acct, username=urllib.parse.unquote(h["x-hyperc-user"])[:64],
                   email=urllib.parse.unquote(h["x-hyperc-email"])[:254],
                   email_verified=h["x-hyperc-email-verified"] == "1", owner=bool(cfg.owner) and acct == cfg.owner,
                   service_id=sid, request_id=rid, groups=h["x-hyperc-groups"][:500], via=h["x-hyperc-via"][:20])

    def admit(self, c: sqlite3.Connection, ctx: Ctx) -> None:
        """Refuse a replayed request id; remember the tenant (username, e-mail when HyperC disclosed it)."""
        now = time.time()
        with tx(c):
            try:
                c.execute("INSERT INTO seen_requests(request_id, ts) VALUES(?,?)", (ctx.request_id, now))
            except sqlite3.IntegrityError:
                raise ApiError(409, 2004, WORDS["replay"], domain="ACCESS", parameters={"reason": "replay"})
            c.execute("""INSERT INTO tenants(account, username, email, groups, via, first_seen, last_seen, calls)
                         VALUES(?,?,?,?,?,?,?,1)
                         ON CONFLICT(account) DO UPDATE SET username=excluded.username,
                           email=CASE WHEN excluded.email<>'' THEN excluded.email ELSE tenants.email END,
                           groups=excluded.groups, via=excluded.via, last_seen=excluded.last_seen,
                           calls=tenants.calls+1""",
                      (ctx.account, ctx.username, ctx.email, ctx.groups, ctx.via, now, now))
            if random.random() < 0.02:
                c.execute("DELETE FROM seen_requests WHERE ts < ?", (now - 4 * ugs_sig.WINDOW_S,))

    def settings(self, c: sqlite3.Connection) -> dict:
        s = {k: d for k, _l, d, _p, _n, _h in SETTINGS}
        for r in c.execute("SELECT key, value FROM settings"):
            if r["key"] in s:
                s[r["key"]] = r["value"]
        if not s["marketplace_id"]:
            s["marketplace_id"] = "EBAY_US"
        return s

    def settings_view(self, c: sqlite3.Connection) -> dict:
        s = self.settings(c)
        missing = settings_missing(s)
        return {"title": "Seller settings",
                "fields": [{"key": k, "label": label, "type": "text", "value": s[k], "help": help_,
                            "pattern": pat, "needed_for_ebay": needed}
                           for k, label, _d, pat, needed, help_ in SETTINGS],
                "values": s, "mode": self.adapter.name, "complete": not missing, "missing": missing,
                "note": WORDS["settings_note"],
                "service": "marketplace", "version": VERSION, "billing": self.billing,
                "configured": bool(self.cfg.secret and self.cfg.service_ids)}

    def put_settings(self, c: sqlite3.Connection, ctx: Ctx, body: dict) -> dict:
        values = body.get("values") if isinstance(body.get("values"), dict) else body
        unknown = sorted(set(values) - set(SETTING_KEYS))
        if unknown:
            raise bad_request(f"Unknown setting(s): {', '.join(unknown)}. Settings: {', '.join(SETTING_KEYS)}.")
        pats = {k: p for k, _l, _d, p, _n, _h in SETTINGS}
        clean = {k: _str(str(v) if isinstance(v, int) and not isinstance(v, bool) else ("" if v is None else v),
                         k, 64, pattern=pats[k]) or "" for k, v in values.items()}
        now = time.time()
        with tx(c):
            for k, v in clean.items():
                c.execute("""INSERT INTO settings(key, value, updated_at, updated_by) VALUES(?,?,?,?)
                             ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at,
                               updated_by=excluded.updated_by""", (k, v, now, ctx.account))
        return self.settings_view(c)

    def _item(self, c: sqlite3.Connection, tenant: str, sku: str) -> sqlite3.Row:
        r = c.execute("SELECT * FROM items WHERE tenant=? AND sku=?", (tenant, sku)).fetchone()
        if r is None:
            raise not_found("inventory item")
        return r

    @staticmethod
    def item_view(r: sqlite3.Row) -> dict:
        return {"sku": r["sku"], **json.loads(r["body"])}

    def put_item(self, c: sqlite3.Connection, ctx: Ctx, sku: str, body: dict) -> tuple[int, dict]:
        item = clean_item(body)
        up = upstream_sku(ctx.account, sku)
        with self.lock(f"item:{up}"):
            old = c.execute("SELECT adapter FROM items WHERE tenant=? AND sku=?", (ctx.account, sku)).fetchone()
            if old is not None:
                self._same_mode(old, "item")
            self.adapter.put_item(up, item)
            now = time.time()
            qty = item["availability"]["shipToLocationAvailability"]["quantity"]
            with tx(c):
                c.execute("""INSERT INTO items(tenant, sku, upstream_sku, body, quantity, adapter, created_at,
                               updated_at)
                             VALUES(?,?,?,?,?,?,?,?)
                             ON CONFLICT(tenant, sku) DO UPDATE SET body=excluded.body, quantity=excluded.quantity,
                               updated_at=excluded.updated_at""",
                          (ctx.account, sku, up, json.dumps(item), qty, self.adapter.name, now, now))
        return (200 if old else 201), {"sku": sku, "warnings": []}

    def list_items(self, c: sqlite3.Connection, ctx: Ctx, limit: int, offset: int) -> dict:
        total = c.execute("SELECT COUNT(*) FROM items WHERE tenant=?", (ctx.account,)).fetchone()[0]
        rows = c.execute("SELECT * FROM items WHERE tenant=? ORDER BY created_at, sku LIMIT ? OFFSET ?",
                         (ctx.account, limit, offset)).fetchall()
        return _page("/sell/inventory/v1/inventory_item", total, limit, offset,
                     inventoryItems=[self.item_view(r) for r in rows])

    def delete_item(self, c: sqlite3.Connection, ctx: Ctx, sku: str) -> None:
        r = self._item(c, ctx.account, sku)
        with self.lock(f"item:{r['upstream_sku']}"):
            live = c.execute("SELECT offer_id FROM offers WHERE tenant=? AND sku=? AND status='PUBLISHED'",
                             (ctx.account, sku)).fetchone()
            if live is not None:
                raise conflict(f"Offer {live['offer_id']} of this SKU is published: withdraw it first.")
            if r["adapter"] == self.adapter.name:
                self.adapter.delete_item(r["upstream_sku"])
            with tx(c):
                c.execute("DELETE FROM offers WHERE tenant=? AND sku=? AND status<>'PUBLISHED'", (ctx.account, sku))
                c.execute("DELETE FROM items WHERE tenant=? AND sku=?", (ctx.account, sku))

    def _offer(self, c: sqlite3.Connection, tenant: str, offer_id: str) -> sqlite3.Row:
        r = c.execute("SELECT * FROM offers WHERE offer_id=? AND tenant=?", (offer_id, tenant)).fetchone()
        if r is None:
            raise not_found("offer")
        return r

    def offer_view(self, c: sqlite3.Connection, r: sqlite3.Row) -> dict:
        o = json.loads(r["body"])
        o.update({"offerId": r["offer_id"], "sku": r["sku"], "status": r["status"]})
        if r["listing_id"]:
            lst = c.execute("SELECT status FROM listings WHERE listing_id=?", (r["listing_id"],)).fetchone()
            o["listing"] = {"listingId": r["listing_id"], "listingStatus": lst["status"] if lst else "ENDED"}
        return o

    def _upstream_offer(self, tenant: str, body: dict) -> dict:
        return dict(body, sku=upstream_sku(tenant, body["sku"]))

    def create_offer(self, c: sqlite3.Connection, ctx: Ctx, body: dict) -> tuple[int, dict]:
        spec, warnings = clean_offer(body)
        item = c.execute("SELECT * FROM items WHERE tenant=? AND sku=?", (ctx.account, spec["sku"])).fetchone()
        if item is None:
            raise ApiError(400, 25702, f"No inventory item has the SKU {spec['sku']}: create it first "
                                       f"(PUT /sell/inventory/v1/inventory_item/{spec['sku']}).",
                           domain="API_INVENTORY", parameters={"sku": spec["sku"]})
        if item["adapter"] != self.adapter.name:
            raise conflict(WORDS["other_mode"].format(what="item", mode=item["adapter"], now=self.adapter.name))
        applied = apply_settings(spec, self.settings(c))
        offer_id = self.adapter.create_offer(self._upstream_offer(ctx.account, applied))
        now = time.time()
        with tx(c):
            while self.adapter.name == "mock" and c.execute("SELECT 1 FROM offers WHERE offer_id=?",
                                                            (offer_id,)).fetchone():
                offer_id = self.adapter.create_offer(applied)
            c.execute("""INSERT INTO offers(offer_id, tenant, sku, spec, body, status, listing_id, adapter, created_at,
                         updated_at) VALUES(?,?,?,?,?,'UNPUBLISHED',NULL,?,?,?)""",
                      (offer_id, ctx.account, spec["sku"], json.dumps(spec), json.dumps(applied), self.adapter.name,
                       now, now))
        return 201, {"offerId": offer_id, "warnings": warnings}

    def list_offers(self, c: sqlite3.Connection, ctx: Ctx, sku: str | None, limit: int, offset: int) -> dict:
        where, args = "tenant=?", [ctx.account]
        if sku is not None:
            if not SKU_RE.fullmatch(sku):
                raise invalid_field("sku", "sku is not valid.")
            where += " AND sku=?"
            args.append(sku)
        total = c.execute(f"SELECT COUNT(*) FROM offers WHERE {where}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM offers WHERE {where} ORDER BY created_at LIMIT ? OFFSET ?",
                         args + [limit, offset]).fetchall()
        return _page("/sell/inventory/v1/offer", total, limit, offset, offers=[self.offer_view(c, r) for r in rows])

    def update_offer(self, c: sqlite3.Connection, ctx: Ctx, offer_id: str, body: dict) -> dict:
        with self.lock(f"offer:{offer_id}"):
            r = self._offer(c, ctx.account, offer_id)
            self._same_mode(r, "offer")
            spec, warnings = clean_offer(dict(body, sku=body.get("sku") or r["sku"]))
            if spec["sku"] != r["sku"]:
                raise invalid_field("sku", "An offer's SKU cannot change: create a new offer.")
            applied = apply_settings(spec, self.settings(c))
            listing = (c.execute("SELECT * FROM listings WHERE listing_id=?", (r["listing_id"],)).fetchone()
                       if r["status"] == "PUBLISHED" and r["listing_id"] else None)
            if listing is not None and listing["status"] == "ACTIVE" and "pricingSummary" not in spec:
                raise invalid_field("pricingSummary", "A published offer needs its price.")
            self.adapter.update_offer(offer_id, self._upstream_offer(ctx.account, applied))
            now = time.time()
            with tx(c):
                c.execute("UPDATE offers SET spec=?, body=?, updated_at=? WHERE offer_id=?",
                          (json.dumps(spec), json.dumps(applied), now, offer_id))
                if listing is not None and listing["status"] == "ACTIVE":
                    item = c.execute("SELECT quantity FROM items WHERE tenant=? AND sku=?",
                                     (ctx.account, r["sku"])).fetchone()
                    qty = spec.get("availableQuantity", item["quantity"] if item else listing["quantity"])
                    price = spec["pricingSummary"]["price"]
                    c.execute("UPDATE listings SET price=?, currency=?, quantity=MAX(?, sold) WHERE listing_id=?",
                              (price["value"], price["currency"], qty, listing["listing_id"]))
        return {"offerId": offer_id, "warnings": warnings}

    def delete_offer(self, c: sqlite3.Connection, ctx: Ctx, offer_id: str) -> None:
        with self.lock(f"offer:{offer_id}"):
            r = self._offer(c, ctx.account, offer_id)
            if r["status"] == "PUBLISHED":
                raise conflict("This offer is published: withdraw it first.")
            if r["adapter"] == self.adapter.name:
                self.adapter.delete_offer(offer_id)
            with tx(c):
                c.execute("DELETE FROM offers WHERE offer_id=? AND tenant=?", (offer_id, ctx.account))

    def _same_mode(self, r: sqlite3.Row, what: str) -> None:
        if r["adapter"] != self.adapter.name:
            raise conflict(WORDS["other_mode"].format(what=what, mode=r["adapter"], now=self.adapter.name))

    def publish(self, c: sqlite3.Connection, ctx: Ctx, offer_id: str) -> tuple[dict, dict]:
        with self.lock(f"offer:{offer_id}"):
            r = self._offer(c, ctx.account, offer_id)
            self._same_mode(r, "offer")
            if r["status"] == "PUBLISHED":
                raise conflict(f"This offer is already published as listing {r['listing_id']}.")
            item = c.execute("SELECT * FROM items WHERE tenant=? AND sku=?", (ctx.account, r["sku"])).fetchone()
            if item is None:
                raise ApiError(400, 25702, f"The inventory item {r['sku']} of this offer no longer exists.",
                               domain="API_INVENTORY")
            spec = json.loads(r["spec"])
            if "pricingSummary" not in spec:
                raise invalid_field("pricingSummary", "Set the offer's price (pricingSummary.price) before "
                                                      "publishing it.")
            qty = min(spec.get("availableQuantity", item["quantity"]), item["quantity"])
            if qty < 1:
                raise invalid_field("availableQuantity", "There is nothing to sell: the inventory item's quantity "
                                                         "(availability.shipToLocationAvailability.quantity) is 0.")
            s = self.settings(c)
            applied = apply_settings(spec, s)
            if self.adapter.name == "ebay":
                missing = settings_missing(s) + ([] if applied.get("categoryId") else ["category"])
                if missing:
                    raise conflict(WORDS["settings_incomplete"].format(missing=", ".join(missing)),
                                   domain="API_INVENTORY", error_id=25002)
                if applied != json.loads(r["body"]):
                    self.adapter.update_offer(offer_id, self._upstream_offer(ctx.account, applied))
            listing_id = self.adapter.publish(offer_id)
            price = spec["pricingSummary"]["price"]
            now = time.time()
            with tx(c):
                while self.adapter.name == "mock" and c.execute("SELECT 1 FROM listings WHERE listing_id=?",
                                                                (listing_id,)).fetchone():
                    listing_id = self.adapter.publish(offer_id)
                c.execute("""INSERT INTO listings(listing_id, tenant, offer_id, sku, title, price, currency, quantity,
                             sold, status, request_id, service_id, adapter, created_at, sold_units)
                             VALUES(?,?,?,?,?,?,?,?,0,'ACTIVE',?,?,?,?,?)""",
                          (listing_id, ctx.account, offer_id, r["sku"],
                           json.loads(item["body"])["product"]["title"], price["value"], price["currency"], qty,
                           ctx.request_id, ctx.service_id, self.adapter.name, now, self.prices["listing.sold"]))
                c.execute("UPDATE offers SET status='PUBLISHED', listing_id=?, body=?, updated_at=? WHERE offer_id=?",
                          (listing_id, json.dumps(applied), now, offer_id))
                if not self.billing:
                    state, reason, units = "off", WORDS["billing_off"], 0
                elif ctx.owner or ctx.account == TEST_ACCOUNT:
                    state, reason, units = "free", WORDS["owner_free" if ctx.owner else "test_free"], 0
                else:
                    state, reason, units = "reported", "", self.prices["listing.created"]
                c.execute("""INSERT INTO charges(tenant, meter, ref, request_id, service_id, quantity, units, state,
                             reason, created_at, updated_at) VALUES(?,'listing.created',?,?,?,1,?,?,?,?,?)""",
                          (ctx.account, listing_id, ctx.request_id, ctx.service_id, units, state, reason, now, now))
        headers = {"X-HyperC-Usage": "listing.created=1"} if self.billing else {}
        return {"listingId": listing_id, "warnings": []}, headers

    def withdraw(self, c: sqlite3.Connection, ctx: Ctx, offer_id: str) -> dict:
        with self.lock(f"offer:{offer_id}"):
            r = self._offer(c, ctx.account, offer_id)
            self._same_mode(r, "offer")
            if r["status"] != "PUBLISHED":
                raise conflict("This offer is not published.")
            self.adapter.withdraw(offer_id)
            now = time.time()
            with tx(c):
                c.execute("""UPDATE listings SET status='ENDED', end_reason=COALESCE(end_reason, 'withdrawn'),
                             ended_at=COALESCE(ended_at, ?) WHERE listing_id=?""", (now, r["listing_id"]))
                c.execute("UPDATE offers SET status='UNPUBLISHED', updated_at=? WHERE offer_id=?", (now, offer_id))
        return {"listingId": r["listing_id"], "warnings": []}

    def record_sale(self, c: sqlite3.Connection, listing: sqlite3.Row | None, *, tenant: str, order_id: str,
                    line_item_id: str, sku: str, quantity: int, total: Decimal, currency: str, order_json: dict,
                    created_at: float, multi: bool = False, adjust_stock: bool = False) -> dict | None:
        """One order line, inside the caller's transaction: the order row, the listing's sold count and — for the listing's FIRST sale, when billing — the `listing.sold` event in the outbox."""
        ins = c.execute("""INSERT OR IGNORE INTO orders(order_id, line_item_id, tenant, listing_id, sku, quantity,
                           total, currency, order_json, adapter, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (order_id, line_item_id, tenant, listing["listing_id"] if listing else None, sku, quantity,
                         str(total), currency, json.dumps(order_json), self.adapter.name, created_at))
        if ins.rowcount == 0:
            return None
        if listing is None:
            return {"state": "none"}
        lid = listing["listing_id"]
        cur = c.execute("SELECT * FROM listings WHERE listing_id=?", (lid,)).fetchone()
        first = cur["sold"] == 0
        c.execute("UPDATE listings SET sold=sold+? WHERE listing_id=?", (quantity, lid))
        now = time.time()
        if adjust_stock:
            c.execute("UPDATE items SET quantity=MAX(0, quantity-?), updated_at=? WHERE tenant=? AND sku=?",
                      (quantity, now, tenant, cur["sku"]))
            item = c.execute("SELECT body, quantity FROM items WHERE tenant=? AND sku=?",
                             (tenant, cur["sku"])).fetchone()
            if item is not None:
                body = json.loads(item["body"])
                body["availability"]["shipToLocationAvailability"]["quantity"] = item["quantity"]
                c.execute("UPDATE items SET body=? WHERE tenant=? AND sku=?", (json.dumps(body), tenant, cur["sku"]))
            if cur["sold"] + quantity >= cur["quantity"]:
                c.execute("UPDATE listings SET status='ENDED', end_reason='sold_out', ended_at=? WHERE listing_id=?",
                          (now, lid))
                c.execute("UPDATE offers SET status='UNPUBLISHED', updated_at=? WHERE offer_id=?",
                          (now, cur["offer_id"]))
        if not first:
            return {"state": "once", "reason": WORDS["sold_once"]}
        event_id = None
        if not self.billing:
            state, reason, units = "off", WORDS["billing_off"], 0
        elif tenant == self.cfg.owner or tenant == TEST_ACCOUNT:
            state, reason, units = "free", WORDS["owner_free" if tenant == self.cfg.owner else "test_free"], 0
        elif not cur["request_id"] or not cur["service_id"]:
            state, reason, units = "unbound", WORDS["unbound"], 0
        else:
            sold_units = cur["sold_units"] if cur["sold_units"] is not None else self.prices["listing.sold"]
            state, reason, units = "queued", "", sold_units
            base = EVENT_ID_BAD.sub("_", f"sale:{order_id}")[:64]
            alt = EVENT_ID_BAD.sub("_", f"sale:{order_id}:{line_item_id}")[:64]
            give_up = (cur["created_at"] or now) + self.cfg.async_window_days * 86400 + 86400
            for eid in ((alt,) if multi else (base, alt)):
                ok = c.execute("""INSERT OR IGNORE INTO outbox(event_id, service_id, account_id, meter, quantity,
                                  request_id, state, next_at, give_up_at, created_at)
                                  VALUES(?,?,?,'listing.sold',1,?,'queued',?,?,?)""",
                               (eid, cur["service_id"], tenant, cur["request_id"], now, give_up, now)).rowcount
                if ok:
                    event_id = eid
                    break
            if event_id is None:
                state, reason, units = "duplicate", "the sale event was already queued", 0
        c.execute("""INSERT INTO charges(tenant, meter, ref, order_id, request_id, service_id, quantity, units, state,
                     reason, event_id, created_at, updated_at) VALUES(?,'listing.sold',?,?,?,?,1,?,?,?,?,?,?)""",
                  (tenant, lid, order_id, cur["request_id"], cur["service_id"], units, state, reason, event_id, now,
                   now))
        return {"state": state, "eventId": event_id, "reason": reason or None}

    def mock_sale(self, c: sqlite3.Connection, listing_id: str, quantity: int = 1, buyer: str | None = None) -> dict:
        if self.adapter.name != "mock":
            raise conflict(WORDS["mock_only"], domain="API_MARKETPLACE", error_id=2004)
        with self.lock(f"listing:{listing_id}"):
            with tx(c):
                lst = c.execute("SELECT * FROM listings WHERE listing_id=?", (listing_id,)).fetchone()
                if lst is None or lst["adapter"] != "mock":
                    raise not_found("listing", "API_MARKETPLACE")
                if lst["status"] != "ACTIVE":
                    raise conflict("This listing is not live.", domain="API_MARKETPLACE")
                left = lst["quantity"] - lst["sold"]
                if quantity > left:
                    raise conflict(f"Only {left} left on this listing.", domain="API_MARKETPLACE")
                order_id = f"{_digits(2)}-{_digits(5)}-{_digits(5)}"
                line_id = _digits(11)
                total = (Decimal(lst["price"]) * quantity).quantize(Decimal("0.01"))
                now = time.time()
                amount = {"value": str(total), "currency": lst["currency"]}
                order = {"orderId": order_id, "creationDate": iso(now), "lastModifiedDate": iso(now),
                         "orderFulfillmentStatus": "NOT_STARTED", "orderPaymentStatus": "PAID",
                         "buyer": {"username": buyer or f"test_buyer_{secrets.token_hex(3)}"},
                         "pricingSummary": {"total": amount},
                         "lineItems": [{"lineItemId": line_id, "legacyItemId": listing_id, "sku": lst["sku"],
                                        "title": lst["title"], "quantity": quantity, "total": amount,
                                        "lineItemCost": {"value": lst["price"], "currency": lst["currency"]},
                                        "lineItemFulfillmentStatus": "NOT_STARTED"}],
                         "testMode": True}
                res = self.record_sale(c, lst, tenant=lst["tenant"], order_id=order_id, line_item_id=line_id,
                                       sku=lst["sku"], quantity=quantity, total=total, currency=lst["currency"],
                                       order_json=order, created_at=now, adjust_stock=True)
        self.kick.set()
        return {"orderId": order_id, "lineItemId": line_id, "listingId": listing_id, "sku": lst["sku"],
                "account_id": int(lst["tenant"]), "quantity": quantity, "total": amount, "charge": res}

    def tick_sales(self) -> int:
        p = min(1.0, self.cfg.sale_rate * self.cfg.tick_s / 3600.0)
        if p <= 0:
            return 0
        n = 0
        c = self.db.connect()
        try:
            for r in c.execute("SELECT listing_id FROM listings WHERE status='ACTIVE' AND adapter='mock'").fetchall():
                if random.random() < p:
                    with contextlib.suppress(ApiError):
                        self.mock_sale(c, r["listing_id"], 1)
                        n += 1
        finally:
            c.close()
        return n

    def sync_orders(self) -> dict:
        if self.adapter.name != "ebay":
            raise conflict(WORDS["ebay_only"], domain="API_FULFILLMENT", error_id=2004)
        with self._sync_lock:
            c = self.db.connect()
            try:
                row = c.execute("SELECT value FROM meta WHERE key='order_cursor'").fetchone()
                first = c.execute("SELECT MIN(created_at) FROM listings WHERE adapter='ebay'").fetchone()[0]
                since = float(row["value"]) if row else (first or time.time()) - 86400
                orders = self.adapter.orders(iso(since))
                newest, n = since, 0
                for o in orders:
                    n += self._ingest_ebay_order(c, o)
                    newest = max(newest, parse_iso(o.get("creationDate")) or since)
                with tx(c):
                    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('order_cursor', ?)",
                              (str(max(since, newest - 600)),))
            finally:
                c.close()
        self.kick.set()
        return {"orders_seen": len(orders), "sales_recorded": n, "since": iso(since)}

    @staticmethod
    def _line_total(li: dict) -> tuple[Decimal, str]:
        for key in ("total", "lineItemCost"):
            amt = li.get(key)
            if isinstance(amt, dict):
                try:
                    v = Decimal(str(amt.get("value")))
                except InvalidOperation:
                    continue
                cur = str(amt.get("currency") or "USD")[:3]
                if key == "lineItemCost":
                    v *= int(li.get("quantity") or 1)
                return v.quantize(Decimal("0.01")), cur
        return Decimal("0.00"), "USD"

    def _ingest_ebay_order(self, c: sqlite3.Connection, o: dict) -> int:
        oid = str(o.get("orderId") or "")
        if not ID_RE.fullmatch(oid):
            return 0
        lines = []
        for li in o.get("lineItems") or []:
            if not isinstance(li, dict):
                continue
            lid = str(li.get("legacyItemId") or "")
            listing = (c.execute("SELECT * FROM listings WHERE listing_id=? AND adapter='ebay'", (lid,)).fetchone()
                       if ID_RE.fullmatch(lid) else None)
            if listing is not None:
                tenant, sku = listing["tenant"], listing["sku"]
            else:
                m = UPSTREAM_SKU_RE.fullmatch(str(li.get("sku") or ""))
                if not m or c.execute("SELECT 1 FROM items WHERE tenant=? AND sku=?", m.groups()).fetchone() is None:
                    continue
                tenant, sku = m.groups()
            lines.append((li, tenant, sku, listing))
        if not lines:
            return 0
        created = parse_iso(o.get("creationDate")) or time.time()
        n = 0
        with tx(c):
            for li, tenant, sku, listing in lines:
                mine = [(x, s) for x, t, s, _l in lines if t == tenant]
                total, cur = self._line_total(li)
                line_id = str(li.get("lineItemId") or "")
                if not ID_RE.fullmatch(line_id):
                    line_id = "0"
                q = li.get("quantity")
                res = self.record_sale(c, listing, tenant=tenant, order_id=oid, line_item_id=line_id, sku=sku,
                                       quantity=q if isinstance(q, int) and q > 0 else 1, total=total, currency=cur,
                                       order_json=self._tenant_order(o, mine), created_at=created,
                                       multi=len(lines) > 1)
                n += res is not None
        return n

    def _tenant_order(self, o: dict, mine: list) -> dict:
        """The order as one tenant may see it: only their lines, their own SKUs, their own total."""
        keep = {k: o[k] for k in ("orderId", "creationDate", "lastModifiedDate", "orderFulfillmentStatus",
                                  "orderPaymentStatus", "cancelStatus", "buyer", "fulfillmentStartInstructions",
                                  "salesRecordReference") if k in o}
        items, total, cur = [], Decimal("0.00"), None
        for li, sku in mine:
            d = {k: li[k] for k in ("lineItemId", "legacyItemId", "title", "quantity", "lineItemCost", "total",
                                    "deliveryCost", "lineItemFulfillmentStatus") if k in li}
            d["sku"] = sku
            items.append(d)
            v, c = self._line_total(li)
            total, cur = total + v, cur or c
        keep["lineItems"] = items
        keep["pricingSummary"] = {"total": {"value": str(total), "currency": cur or "USD"}}
        return keep

    def list_orders(self, c: sqlite3.Connection, ctx: Ctx, limit: int, offset: int) -> dict:
        total = c.execute("SELECT COUNT(DISTINCT order_id) FROM orders WHERE tenant=?", (ctx.account,)).fetchone()[0]
        ids = c.execute("""SELECT order_id, MAX(created_at) AS t FROM orders WHERE tenant=? GROUP BY order_id
                           ORDER BY t DESC, order_id LIMIT ? OFFSET ?""", (ctx.account, limit, offset)).fetchall()
        orders = [self._order_json(c, ctx.account, r["order_id"]) for r in ids]
        return _page("/sell/fulfillment/v1/order", total, limit, offset, orders=orders)

    @staticmethod
    def _order_json(c: sqlite3.Connection, tenant: str, order_id: str) -> dict | None:
        r = c.execute("SELECT order_json FROM orders WHERE tenant=? AND order_id=? LIMIT 1",
                      (tenant, order_id)).fetchone()
        return json.loads(r["order_json"]) if r else None

    def get_order(self, c: sqlite3.Connection, ctx: Ctx, order_id: str) -> dict:
        o = self._order_json(c, ctx.account, order_id)
        if o is None:
            raise not_found("order", "API_FULFILLMENT")
        return o

    def _summary(self, c: sqlite3.Connection, tenant: str) -> dict:
        L = c.execute("""SELECT COUNT(*) AS created, COALESCE(SUM(status='ACTIVE'),0) AS live,
                         COALESCE(SUM(sold>0),0) AS sold, COALESCE(SUM(sold),0) AS units
                         FROM listings WHERE tenant=?""", (tenant,)).fetchone()
        gross: dict[str, Decimal] = {}
        n_orders = 0
        for r in c.execute("SELECT order_id, total, currency FROM orders WHERE tenant=?", (tenant,)):
            gross[r["currency"]] = gross.get(r["currency"], Decimal("0.00")) + Decimal(r["total"] or "0")
        n_orders = c.execute("SELECT COUNT(DISTINCT order_id) FROM orders WHERE tenant=?", (tenant,)).fetchone()[0]
        by: dict[str, dict] = {}
        for r in c.execute("""SELECT meter, state, COUNT(*) AS n, COALESCE(SUM(units),0) AS u FROM charges
                              WHERE tenant=? GROUP BY meter, state""", (tenant,)):
            by.setdefault(r["meter"], {})[r["state"]] = {"count": r["n"], "units": r["u"]}

        def units(meter: str, *states: str) -> int:
            return sum(by.get(meter, {}).get(s, {}).get("units", 0) for s in states)

        def count(meter: str, *states: str) -> int:
            return sum(by.get(meter, {}).get(s, {}).get("count", 0) for s in states)

        charged = units("listing.created", "reported") + units("listing.sold", "charged", "duplicate")
        pending = units("listing.sold", "queued")
        unpaid = units("listing.sold", "unpaid")
        return {"listings": {"created": L["created"], "live": L["live"], "sold": L["sold"], "units_sold": L["units"]},
                "sales": {"orders": n_orders, "gross": {k: str(v) for k, v in sorted(gross.items())}},
                "charges": {"charged_credits": credits(charged), "pending_credits": credits(pending),
                            "unpaid_credits": credits(unpaid), "charged_units": charged, "pending_units": pending,
                            "unpaid_units": unpaid,
                            "listing_created": {"reported": count("listing.created", "reported"),
                                                "free": count("listing.created", "free"),
                                                "not_billed": count("listing.created", "off")},
                            "listing_sold": {s: count("listing.sold", s)
                                             for s in ("queued", "charged", "unpaid", "refused", "free", "duplicate",
                                                       "unbound", "expired", "off")}}}

    def billing_view(self) -> dict:
        p = {k: credits(v) for k, v in self.prices.items()}
        return {"on": self.billing, "mode": self.adapter.name,
                "why": (WORDS["billing_on"].format(created=p["listing.created"], sold=p["listing.sold"])
                        if self.billing else WORDS["billing_off"]),
                "prices": p}

    def usage(self, c: sqlite3.Connection, ctx: Ctx) -> dict:
        recent = [{"meter": r["meter"], "listingId": r["ref"], "orderId": r["order_id"], "state": r["state"],
                   "credits": credits(r["units"]), "reason": r["reason"] or None, "eventId": r["event_id"],
                   "at": iso(r["created_at"])}
                  for r in c.execute("SELECT * FROM charges WHERE tenant=? ORDER BY id DESC LIMIT 50", (ctx.account,))]
        return {"account_id": int(ctx.account), "username": ctx.username, "owner": ctx.owner,
                "service_id": ctx.service_id, "billing": self.billing_view(), **self._summary(c, ctx.account),
                "recent": recent, "note": WORDS["accounting_note"]}

    def admin_tenants(self, c: sqlite3.Connection) -> dict:
        accounts = [r[0] for r in c.execute("""SELECT account FROM tenants UNION SELECT tenant FROM listings
                                               UNION SELECT tenant FROM items ORDER BY 1""")]
        info = {r["account"]: r for r in c.execute("SELECT * FROM tenants")}
        rows, tot = [], {"created": 0, "live": 0, "sold": 0, "charged": 0, "pending": 0, "unpaid": 0}
        gross_all: dict[str, Decimal] = {}
        for a in accounts:
            t = info.get(a)
            s = self._summary(c, a)
            ch = s["charges"]
            for k, v in s["sales"]["gross"].items():
                gross_all[k] = gross_all.get(k, Decimal("0.00")) + Decimal(v)
            tot["created"] += s["listings"]["created"]
            tot["live"] += s["listings"]["live"]
            tot["sold"] += s["listings"]["sold"]
            tot["charged"] += ch["charged_units"]
            tot["pending"] += ch["pending_units"]
            tot["unpaid"] += ch["unpaid_units"]
            rows.append({"username": (t["username"] if t else "") or f"account {a}",
                         "email": (t["email"] if t else "") or None,
                         "listings_created": s["listings"]["created"], "listings_live": s["listings"]["live"],
                         "listings_sold": s["listings"]["sold"],
                         "gross_sales": ", ".join(f"{k} {v}" for k, v in s["sales"]["gross"].items()) or "0",
                         "fees_charged": ch["charged_credits"], "fees_pending": ch["pending_credits"],
                         "unpaid": ch["unpaid_credits"], "last_seen": iso(t["last_seen"]) if t else None,
                         "account_id": int(a), "owner": a == self.cfg.owner,
                         "groups": (t["groups"] if t else "") or None, "units_sold": s["listings"]["units_sold"],
                         "orders": s["sales"]["orders"], "gross": s["sales"]["gross"],
                         "unpaid_events": ch["listing_sold"]["unpaid"], "calls": t["calls"] if t else 0,
                         "first_seen": iso(t["first_seen"]) if t else None})
        columns = [("username", "Colleague"), ("email", "E-mail"), ("listings_created", "Listings created"),
                   ("listings_live", "Live"), ("listings_sold", "Sold"), ("gross_sales", "Gross sales"),
                   ("fees_charged", "Fees charged (credits)"), ("fees_pending", "Pending (credits)"),
                   ("unpaid", "Unpaid (credits)"), ("last_seen", "Last seen")]
        return {"title": "Colleagues", "columns": [{"key": k, "label": label} for k, label in columns], "rows": rows,
                "totals": {"tenants": len(rows), "listings_created": tot["created"], "listings_live": tot["live"],
                           "listings_sold": tot["sold"],
                           "gross": {k: str(v) for k, v in sorted(gross_all.items())},
                           "fees_charged": credits(tot["charged"]), "fees_pending": credits(tot["pending"]),
                           "unpaid": credits(tot["unpaid"])},
                "billing": self.billing_view(), "note": WORDS["accounting_note"]}

    def admin_listings(self, c: sqlite3.Connection, req: Req) -> dict:
        limit, offset = req.qint("limit", 50, 1, 200), req.qint("offset", 0, 0, 1_000_000)
        where, args = ["1=1"], []
        tenant, status = req.q("tenant"), req.q("status")
        if tenant:
            if not ACCOUNT_RE.fullmatch(tenant):
                raise bad_request("tenant must be an account id.")
            where.append("l.tenant=?")
            args.append(tenant)
        if status:
            if status not in ("ACTIVE", "ENDED"):
                raise bad_request("status must be ACTIVE or ENDED.")
            where.append("l.status=?")
            args.append(status)
        w = " AND ".join(where)
        total = c.execute(f"SELECT COUNT(*) FROM listings l WHERE {w}", args).fetchone()[0]
        rows = c.execute(f"""SELECT l.*, t.username FROM listings l LEFT JOIN tenants t ON t.account=l.tenant
                             WHERE {w} ORDER BY l.created_at DESC LIMIT ? OFFSET ?""", args + [limit, offset])
        return _page("/admin/listings", total, limit, offset, listings=[
            {"listingId": r["listing_id"], "offerId": r["offer_id"], "account_id": int(r["tenant"]),
             "username": r["username"], "sku": r["sku"], "upstreamSku": upstream_sku(r["tenant"], r["sku"]),
             "title": r["title"], "price": {"value": r["price"], "currency": r["currency"]},
             "quantity": r["quantity"], "sold": r["sold"], "status": r["status"], "endReason": r["end_reason"],
             "serviceId": r["service_id"], "mode": r["adapter"], "createdAt": iso(r["created_at"]),
             "endedAt": iso(r["ended_at"])} for r in rows])

    def admin_outbox(self, c: sqlite3.Connection, req: Req) -> dict:
        state = req.q("state")
        if state and state not in ("queued", "unpaid", "done"):
            raise bad_request("state must be queued, unpaid or done.")
        limit, offset = req.qint("limit", 50, 1, 500), req.qint("offset", 0, 0, 1_000_000)
        w, args = ("WHERE o.state=?", [state]) if state else ("", [])
        total = c.execute(f"SELECT COUNT(*) FROM outbox o {w}", args).fetchone()[0]
        counts = {r["state"]: r["n"] for r in c.execute("SELECT state, COUNT(*) AS n FROM outbox GROUP BY state")}
        rows = c.execute(f"""SELECT o.*, t.username FROM outbox o LEFT JOIN tenants t ON t.account=o.account_id {w}
                             ORDER BY o.created_at DESC LIMIT ? OFFSET ?""", args + [limit, offset])
        return _page("/admin/outbox", total, limit, offset, counts=counts, gateway=bool(self.cfg.gateway), events=[
            {"eventId": r["event_id"], "serviceId": r["service_id"], "account_id": int(r["account_id"]),
             "username": r["username"], "meter": r["meter"], "quantity": r["quantity"], "requestId": r["request_id"],
             "state": r["state"], "result": r["result"], "credits": credits(r["units"] or 0), "reason": r["reason"],
             "attempts": r["attempts"], "lastError": r["last_error"], "nextAt": iso(r["next_at"]),
             "createdAt": iso(r["created_at"]), "answeredAt": iso(r["answered_at"])} for r in rows])

    def _post_usage(self, service_id: str, events: list[dict]) -> tuple[int, bytes]:
        cfg = self.cfg
        body = json.dumps({"service_id": service_id, "events": events}, separators=(",", ":")).encode()
        ts = str(int(time.time()))
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": f"hyperc-marketplace/{VERSION}", "X-HyperC-Timestamp": ts,
                   "X-HyperC-Key-Gen": cfg.key_gen,
                   "X-HyperC-Signature": ugs_sig.sign_usage(cfg.secret, ts, service_id, cfg.key_gen, body)}
        if cfg.usage_bearer:
            headers["Authorization"] = f"Bearer {cfg.usage_bearer}"
        return http_request("POST", cfg.gateway + "/v1/usage", data=body, headers=headers, timeout=30)

    def deliver_outbox(self) -> int:
        cfg = self.cfg
        now = time.time()
        c = self.db.connect()
        answered = 0
        try:
            with tx(c):
                c.execute("""UPDATE outbox SET state='done', answered_at=COALESCE(answered_at, ?)
                             WHERE state='unpaid' AND give_up_at IS NOT NULL AND give_up_at<=?""", (now, now))
                late = [r["event_id"] for r in c.execute("""SELECT event_id FROM outbox WHERE state='queued'
                                                            AND give_up_at IS NOT NULL AND give_up_at<=?""", (now,))]
                for eid in late:
                    c.execute("""UPDATE outbox SET state='done', result='expired', reason=?, answered_at=?
                                 WHERE event_id=?""", (WORDS["expired"], now, eid))
                    c.execute("""UPDATE charges SET state='expired', units=0, reason=?, updated_at=?
                                 WHERE event_id=? AND state='queued'""", (WORDS["expired"], now, eid))
                if late:
                    log(f"outbox: {len(late)} event(s) expired undelivered")
            rows = c.execute("""SELECT * FROM outbox WHERE state IN ('queued','unpaid') AND next_at<=?
                                ORDER BY created_at LIMIT 5000""", (now,)).fetchall()
            if not rows:
                return 0
            if not cfg.gateway or not cfg.secret:
                why = "HYPERC_UGS_GATEWAY is not set" if not cfg.gateway else "HYPERC_UGS_SECRET is not set"
                with tx(c):
                    c.executemany("UPDATE outbox SET last_error=?, next_at=? WHERE event_id=?",
                                  [(why, now + cfg.outbox_max_backoff_s, r["event_id"]) for r in rows])
                return 0
            by_sid: dict[str, list] = {}
            for r in rows:
                by_sid.setdefault(r["service_id"], []).append(r)
            for sid, evs in by_sid.items():
                for i in range(0, len(evs), EVENTS_PER_POST):
                    if time.monotonic() - self._last_post.get(sid, -1e9) < cfg.usage_min_gap_s:
                        break
                    self._last_post[sid] = time.monotonic()
                    answered += self._post_chunk(c, sid, evs[i:i + EVENTS_PER_POST])
        finally:
            c.close()
        return answered

    def _post_chunk(self, c: sqlite3.Connection, sid: str, chunk: list) -> int:
        cfg = self.cfg
        now = time.time()
        ids = [r["event_id"] for r in chunk]
        with tx(c):
            c.executemany("UPDATE outbox SET attempts=attempts+1, next_at=?, last_attempt_at=? WHERE event_id=?",
                          [(now + min(cfg.outbox_max_backoff_s, cfg.outbox_s * 2 ** min(r["attempts"], 20)), now,
                            r["event_id"]) for r in chunk])
        payload = [{"event_id": r["event_id"], "account_id": int(r["account_id"]), "meter": r["meter"],
                    "quantity": r["quantity"], "request_id": r["request_id"]} for r in chunk]
        try:
            status, raw = self._post_usage(sid, payload)
        except (OSError, urllib.error.URLError, ValueError) as e:
            return self._note_error(c, ids, f"gateway unreachable: {e}"[:300])
        obj = _json_or_none(raw)
        if not 200 <= status < 300 or not isinstance(obj, dict) or not isinstance(obj.get("events"), list):
            detail = raw[:200].decode("utf-8", "replace") if raw else ""
            return self._note_error(c, ids, f"gateway answered HTTP {status} {detail}".strip()[:300])
        n = 0
        now = time.time()
        wanted = set(ids)
        with tx(c):
            for e in obj["events"]:
                if not isinstance(e, dict) or e.get("event_id") not in wanted:
                    continue
                st = e.get("state")
                try:
                    units = max(0, int(e.get("units") or 0))
                except (TypeError, ValueError):
                    units = 0
                reason = str(e.get("reason") or "")[:300] or None
                if st == "unpaid":
                    c.execute("""UPDATE outbox SET state='unpaid', result='unpaid', units=?, reason=?, next_at=?,
                                 answered_at=?, last_error=NULL WHERE event_id=?""",
                              (units, reason, now + cfg.unpaid_retry_s, now, e["event_id"]))
                elif st in ("charged", "free", "refused", "duplicate"):
                    c.execute("""UPDATE outbox SET state='done', result=?, units=?, reason=?, answered_at=?,
                                 last_error=NULL WHERE event_id=?""", (st, units, reason, now, e["event_id"]))
                else:
                    continue
                if st == "duplicate":
                    reason = reason or "already recorded by HyperC (an earlier answer was lost)"
                c.execute("""UPDATE charges SET state=?, units=CASE WHEN ?='unpaid' THEN MAX(units, ?) ELSE ? END,
                             reason=?, updated_at=? WHERE event_id=?""",
                          (st, st, units, units, reason, now, e["event_id"]))
                n += 1
        return n

    def _note_error(self, c: sqlite3.Connection, ids: list, why: str) -> int:
        with tx(c):
            c.executemany("UPDATE outbox SET last_error=? WHERE event_id=?", [(why, i) for i in ids])
        log(f"outbox: {len(ids)} event(s) not delivered: {why}")
        return 0

    def start(self) -> list[threading.Thread]:
        loops: list[tuple[str, Callable[[], Any], float]] = [("outbox", self.deliver_outbox, self.cfg.outbox_s)]
        if self.adapter.name == "mock" and self.cfg.sale_rate > 0:
            loops.append(("ticker", self.tick_sales, self.cfg.tick_s))
        if self.adapter.name == "ebay":
            loops.append(("orders", self.sync_orders, self.cfg.order_poll_s))
        threads = []
        for name, fn, every in loops:
            t = threading.Thread(target=self._loop, args=(name, fn, every), name=f"marketplace-{name}", daemon=True)
            t.start()
            threads.append(t)
        self.kick.set()
        return threads

    def _loop(self, name: str, fn: Callable[[], Any], every: float) -> None:
        kicked = name == "outbox"
        while not self.stop.is_set():
            if kicked:
                self.kick.wait(every)
                self.kick.clear()
            elif self.stop.wait(every):
                break
            if self.stop.is_set():
                break
            try:
                fn()
            except ApiError as e:
                log(f"{name}: {e.message}")
            except Exception:
                log(f"{name}: failed\n{traceback.format_exc()}")


def _page(href: str, total: int, limit: int, offset: int, **items) -> dict:
    out: dict[str, Any] = {"href": f"{href}?limit={limit}&offset={offset}", "total": total, "limit": limit,
                           "offset": offset}
    for k, v in items.items():
        out[k] = v
        if isinstance(v, list):
            out["size"] = len(v)
    if offset + limit < total:
        out["next"] = f"{href}?limit={limit}&offset={offset + limit}"
    if offset > 0:
        out["prev"] = f"{href}?limit={limit}&offset={max(0, offset - limit)}"
    return out


def log(msg: str) -> None:
    sys.stderr.write(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} marketplace {msg}\n")
    sys.stderr.flush()



def _sku(req: Req) -> str:
    sku = req.params["sku"]
    if not SKU_RE.fullmatch(sku):
        raise not_found("inventory item")
    return sku


def _id(req: Req, name: str, what: str, domain: str = "API_INVENTORY") -> str:
    v = req.params[name]
    if not ID_RE.fullmatch(v):
        raise not_found(what, domain)
    return v


def h_health(app: Marketplace, ctx: Ctx | None, req: Req):
    if not (app.cfg.secret and app.cfg.service_ids):
        return 503, {"ok": False, "why": "not configured"}, {}
    return 200, {"ok": True}, {}


def h_openapi(app: Marketplace, ctx: Ctx | None, req: Req):
    if not app._openapi:
        raise not_found("OpenAPI document", "API_MARKETPLACE")
    return 200, app._openapi, {}


def h_items_list(app, ctx, req):
    return 200, app.list_items(req.c, ctx, req.qint("limit", 25, 1, 200), req.qint("offset", 0, 0, 1_000_000)), {}


def h_item_put(app, ctx, req):
    status, out = app.put_item(req.c, ctx, _sku(req), req.json())
    return status, out, {}


def h_item_get(app, ctx, req):
    return 200, app.item_view(app._item(req.c, ctx.account, _sku(req))), {}


def h_item_delete(app, ctx, req):
    app.delete_item(req.c, ctx, _sku(req))
    return 204, None, {}


def h_offer_create(app, ctx, req):
    status, out = app.create_offer(req.c, ctx, req.json())
    return status, out, {}


def h_offers_list(app, ctx, req):
    return 200, app.list_offers(req.c, ctx, req.q("sku"), req.qint("limit", 25, 1, 200),
                                req.qint("offset", 0, 0, 1_000_000)), {}


def h_offer_get(app, ctx, req):
    return 200, app.offer_view(req.c, app._offer(req.c, ctx.account, _id(req, "offerId", "offer"))), {}


def h_offer_update(app, ctx, req):
    return 200, app.update_offer(req.c, ctx, _id(req, "offerId", "offer"), req.json()), {}


def h_offer_delete(app, ctx, req):
    app.delete_offer(req.c, ctx, _id(req, "offerId", "offer"))
    return 204, None, {}


def h_offer_publish(app, ctx, req):
    out, headers = app.publish(req.c, ctx, _id(req, "offerId", "offer"))
    return 200, out, headers


def h_offer_withdraw(app, ctx, req):
    return 200, app.withdraw(req.c, ctx, _id(req, "offerId", "offer")), {}


def h_orders_list(app, ctx, req):
    return 200, app.list_orders(req.c, ctx, req.qint("limit", 50, 1, 200), req.qint("offset", 0, 0, 1_000_000)), {}


def h_order_get(app, ctx, req):
    return 200, app.get_order(req.c, ctx, _id(req, "orderId", "order", "API_FULFILLMENT")), {}


def h_usage(app, ctx, req):
    return 200, app.usage(req.c, ctx), {}


def h_admin_tenants(app, ctx, req):
    return 200, app.admin_tenants(req.c), {}


def h_settings_get(app, ctx, req):
    return 200, app.settings_view(req.c), {}


def h_settings_put(app, ctx, req):
    return 200, app.put_settings(req.c, ctx, req.json()), {}


def h_admin_listings(app, ctx, req):
    return 200, app.admin_listings(req.c, req), {}


def h_admin_outbox(app, ctx, req):
    return 200, app.admin_outbox(req.c, req), {}


def h_simulate_sale(app, ctx, req):
    body = req.json(required=False)
    q = _int(body.get("quantity"), "quantity", 1, 10000, default=1)
    buyer = _str(body.get("buyer"), "buyer", 64, pattern=r"[A-Za-z0-9._-]{1,64}")
    return 201, app.mock_sale(req.c, _id(req, "listingId", "listing", "API_MARKETPLACE"), q, buyer), {}


def h_sync_orders(app, ctx, req):
    return 200, app.sync_orders(), {}


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    fn: Callable = field(compare=False)
    access: str = "tenant"

    def match(self, segs: list[str]) -> dict | None:
        parts = self.path.split("/")[1:]
        if len(parts) != len(segs):
            return None
        params = {}
        for p, s in zip(parts, segs):
            if p.startswith("{"):
                if not s:
                    return None
                params[p[1:-1]] = s
            elif p != s:
                return None
        return params


INV = "/sell/inventory/v1"
ROUTES = (
    Route("GET", "/health", h_health, "public"),
    Route("HEAD", "/health", h_health, "public"),
    Route("GET", "/openapi.json", h_openapi, "public"),
    Route("GET", f"{INV}/inventory_item", h_items_list),
    Route("PUT", f"{INV}/inventory_item/{{sku}}", h_item_put),
    Route("GET", f"{INV}/inventory_item/{{sku}}", h_item_get),
    Route("DELETE", f"{INV}/inventory_item/{{sku}}", h_item_delete),
    Route("POST", f"{INV}/offer", h_offer_create),
    Route("GET", f"{INV}/offer", h_offers_list),
    Route("GET", f"{INV}/offer/{{offerId}}", h_offer_get),
    Route("PUT", f"{INV}/offer/{{offerId}}", h_offer_update),
    Route("DELETE", f"{INV}/offer/{{offerId}}", h_offer_delete),
    Route("POST", f"{INV}/offer/{{offerId}}/publish", h_offer_publish),
    Route("POST", f"{INV}/offer/{{offerId}}/withdraw", h_offer_withdraw),
    Route("GET", "/sell/fulfillment/v1/order", h_orders_list),
    Route("GET", "/sell/fulfillment/v1/order/{orderId}", h_order_get),
    Route("GET", "/v1/usage", h_usage),
    Route("GET", "/admin/tenants", h_admin_tenants, "owner"),
    Route("GET", "/admin/settings", h_settings_get, "owner"),
    Route("PUT", "/admin/settings", h_settings_put, "owner"),
    Route("POST", "/admin/settings", h_settings_put, "owner"),
    Route("GET", "/admin/listings", h_admin_listings, "owner"),
    Route("GET", "/admin/outbox", h_admin_outbox, "owner"),
    Route("POST", "/admin/simulate-sale/{listingId}", h_simulate_sale, "owner"),
    Route("POST", "/admin/sync-orders", h_sync_orders, "owner"),
)


def split_path(path: str) -> list[str]:
    low = path.lower()
    if any(b in low for b in BAD_RAW):
        raise bad_path()
    out = []
    for s in path.split("/")[1:]:
        try:
            d = urllib.parse.unquote(s, errors="strict")
        except UnicodeDecodeError:
            raise bad_path()
        if s in (".", "..") or d in (".", "..") or any(ord(ch) < 32 for ch in d):
            raise bad_path()
        out.append(d)
    return out


def match_route(method: str, segs: list[str]) -> tuple[Route, dict]:
    allowed = []
    for r in ROUTES:
        params = r.match(segs)
        if params is None:
            continue
        if r.method == method:
            return r, params
        allowed.append(r.method)
    if allowed:
        raise ApiError(405, 2004, f"{method} is not allowed here (allowed: {', '.join(sorted(set(allowed)))}).",
                       headers={"Allow": ", ".join(sorted(set(allowed)))})
    raise not_found("resource", "API_MARKETPLACE")



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"hyperc-marketplace/{VERSION}"
    sys_version = ""
    timeout = 30

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")

    def log_request(self, code="-", size="-"):
        pass

    def log_message(self, format, *args):
        log(format % args)

    def send_error(self, code, message=None, explain=None):
        """The base class's refusals (bad request line, unknown method, headers too large) in the JSON shape."""
        self.close_connection = True
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "Error"
        err = ApiError(code, 2004 if code < 500 else 2003, message or phrase)
        self._send(code, err.body(), head=getattr(self, "command", "") == "HEAD")

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ApiError(411, 2004, "Send a Content-Length: chunked request bodies are not accepted.")
        cl = self.headers.get_all("Content-Length") or []
        if len(cl) > 1:
            self.close_connection = True
            raise bad_request("Content-Length appears more than once.")
        if not cl:
            return b""
        if not re.fullmatch(r"[0-9]{1,12}", cl[0].strip()):
            self.close_connection = True
            raise bad_request("Content-Length is not a number.")
        n = int(cl[0])
        if n > MAX_BODY:
            self.close_connection = True
            raise ApiError(413, 2004, f"The request body is larger than {MAX_BODY} bytes.")
        try:
            data = self.rfile.read(n)
        except (OSError, TimeoutError):
            self.close_connection = True
            raise ApiError(408, 2004, "The request body did not arrive in time.")
        if len(data) != n:
            self.close_connection = True
            raise bad_request("The request body is shorter than its Content-Length.")
        return data

    def _dispatch(self, method: str) -> None:
        app: Marketplace = self.server.app
        t0 = time.monotonic()
        account, headers, c = "-", {}, None
        raw = self.path
        try:
            if not raw.startswith("/") or len(raw) > MAX_TARGET:
                self.close_connection = True
                raise bad_path()
            body = self._read_body()
            path, _, query = raw.partition("?")
            segs = split_path(path)
            route, params = match_route(method, segs)
            try:
                qs = urllib.parse.parse_qs(query, keep_blank_values=True, max_num_fields=50, errors="strict")
            except (ValueError, UnicodeDecodeError):
                raise bad_request("The query string is not valid.")
            req = Req(None, params, qs, body, self.headers, method)
            if route.access == "public":
                status, out, headers = route.fn(app, None, req)
            else:
                ctx = app.authenticate(method, raw, self.headers, body)
                account = ctx.account
                c = req.c = app.db.connect()
                app.admit(c, ctx)
                if route.access == "owner" and not ctx.owner:
                    raise forbidden(WORDS["owner_only"])
                status, out, headers = route.fn(app, ctx, req)
        except ApiError as e:
            status, out, headers = e.status, e.body(), e.headers
        except Exception:
            log(f"{method} {raw[:200]} failed\n{traceback.format_exc()}")
            status, out, headers = 500, ApiError(500, 2003, "Internal error in the marketplace service.",
                                                 category="APPLICATION").body(), {}
        finally:
            if c is not None:
                c.close()
        if isinstance(out, (bytes, bytearray)):
            self._send(status, None, headers, head=method == "HEAD", raw=bytes(out))
        else:
            self._send(status, out, headers, head=method == "HEAD")
        log(f"{method} {raw.partition('?')[0][:200]} {status} {int((time.monotonic() - t0) * 1000)}ms "
            f"account={account}")

    def _send(self, status: int, obj: Any, headers: dict | None = None, *, head: bool = False,
              raw: bytes | None = None) -> None:
        data = b"" if status == 204 else (raw if raw is not None else
                                          json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())
        try:
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if data and not head:
                self.wfile.write(data)
        except OSError:
            self.close_connection = True


class Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, addr: tuple, app: Marketplace):
        super().__init__(addr, Handler)
        self.app = app
        self._slots = threading.BoundedSemaphore(app.cfg.max_threads)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            body = json.dumps(ApiError(503, 2001, "Too many requests at once; try again shortly.",
                                       category="APPLICATION").body()).encode()
            with contextlib.suppress(OSError):
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Retry-After: 1\r\nConnection: close\r\nContent-Length: "
                                + str(len(body)).encode() + b"\r\n\r\n" + body)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def main() -> None:
    os.umask(0o077)
    cfg = Config.from_env()
    app = Marketplace(cfg)
    srv = Server((cfg.host, cfg.port), app)
    app.start()

    def _stop(*_a):
        app.stop.set()
        app.kick.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if not cfg.secret:
        log("HYPERC_UGS_SECRET is not set: every signed route answers 401 until the manager provides it")
    log(f"listening on http://{cfg.host}:{srv.server_address[1]} mode={app.adapter.name} billing={app.billing} "
        f"ids={','.join(cfg.service_ids) or '-'} owner={cfg.owner or '-'}")
    try:
        srv.serve_forever(poll_interval=0.5)
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
