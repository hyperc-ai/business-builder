"""Market catalogue: the hub's catalogue for logged-in installs, the bundled public snapshot otherwise, plus the member's own BYOM markets."""
from __future__ import annotations

import json
import pathlib
import queue
import threading
import time
import traceback
from typing import Any

import httpx

from . import account, config, db, hub_store, outbound

DATA_DIR = pathlib.Path(__file__).parent / "data"
BUNDLED = DATA_DIR / "markets.public.json"
BUNDLED_KITS = DATA_DIR / "kits"

LEVELS = [
    {"level": 0, "title": "Named", "meaning": "market.json with a name and a one-line summary."},
    {"level": 1, "title": "Described",
     "meaning": "A summary for people (the listing's long text, MARKET_SUMMARY.md or a README of 200+ characters) "
                "and a P34 business description (business_description.md, 200+ characters)."},
    {"level": 2, "title": "Sourced",
     "meaning": "Where deals and data come from: market.json data_sources, and a scheme (scheme.json or SCHEME.md) "
                "or an execution / links section naming the sell side."},
    {"level": 3, "title": "Skilled",
     "meaning": "A robot kit: at least one skill (a .md under skills/, or a SKILL.md) or a collector (collectors/…)."},
    {"level": 4, "title": "Data-backed", "meaning": "A data pack with menus and sales rows."},
    {"level": 5, "title": "Proven",
     "meaning": "Buyers' realized results past the public threshold (3+ buyers, 10+ trades)."},
]

_cache: dict[str, tuple[float, Any]] = {}

db.ensure_column("byom_markets", "spec", "TEXT")
SPEC_FIELDS = ("menu", "data_sources", "outcomes", "cadence", "execution", "links", "default_params",
               "default_model",
               "calc_budget")
SPEC_TEXT = ("menu", "data_sources", "outcomes", "cadence")


def _bundled() -> dict:
    try:
        return json.loads(BUNDLED.read_text())
    except (OSError, ValueError):
        return {"markets": [], "levels": LEVELS, "groups": [], "badges": {}}


def catalog(force: bool = False, *, claims: bool = True) -> dict:
    """The store's markets (the hub's, else the bundled ones) and the member's own (BYOM); `claims`: each with the businesses claimed on it (`claimed_by_me` — the store's Open / Claim again)."""
    hit = _cache.get("catalog")
    if hit and not force and time.time() - hit[0] < 600:
        cat = hit[1]
    else:
        cat = None
        key = account.p34_key()
        if key:
            try:
                r = hub_store.call("GET", "/v1/markets", timeout=20, key=key)
                if r.status_code == 200:
                    cat = r.json()
                    cat["source"] = "hub"
            except (hub_store.HubDown, hub_store.HubError, ValueError, TypeError):
                cat = None
        if cat is None:
            cat = _bundled()
            cat["source"] = "bundled"
            cat["levels"] = LEVELS
        if not isinstance(cat.get("levels"), list) or not cat["levels"]:
            cat["levels"] = LEVELS
        _cache["catalog"] = (time.time(), cat)
    out = dict(cat)
    if not claims:
        out["markets"] = list(cat.get("markets", [])) + byom_markets()
        return out
    out["markets"] = [dict(m) for m in cat.get("markets", [])] + byom_markets()
    claimed: dict[str, list[str]] = {}
    for r in db.q("SELECT id, market_id FROM businesses ORDER BY status='archived', created_at"):
        claimed.setdefault(r["market_id"], []).append(r["id"])
    for m in out["markets"]:
        m["claimed_by_me"] = claimed.get(m["id"], [])
    return out


def byom_markets() -> list[dict]:
    return [byom_market(r) for r in db.q("SELECT * FROM byom_markets ORDER BY created_at")]


def _spec_field(k: str, v: Any) -> Any:
    if k in SPEC_TEXT:
        return v if isinstance(v, str) and v.strip() else None
    if k == "default_model":
        from .robot_models import MODEL_RE
        return v if isinstance(v, str) and MODEL_RE.match(v) else None
    if k == "execution" and isinstance(v, dict):
        out = {x: v[x] for x in ("kind", "how", "url") if isinstance(v.get(x), str) and v[x].strip()}
        return out or None
    if k == "default_params" and isinstance(v, dict):
        out = {str(x): y for x, y in v.items() if isinstance(y, str) and y.strip()}
        return out or None
    if k == "calc_budget" and isinstance(v, dict):
        from .calc_budget import norm
        bud, errs = norm(v)
        return ({**bud, **({"why": v["why"][:600]} if isinstance(v.get("why"), str) and v["why"].strip() else {})}
                if not errs else None)
    if k == "links" and isinstance(v, list):
        out = [{"url": x["url"], **({"title": x["title"]} if isinstance(x.get("title"), str) and x["title"].strip()
                                    else {})}
               for x in v if isinstance(x, dict) and isinstance(x.get("url"), str) and x["url"].strip()]
        return out or None
    return None


def byom_market(r: dict) -> dict:
    """One BYOM row as a catalogue market."""
    m = {
        "id": r["id"], "name": r["name"], "group": "byom", "segment": "your market",
        "state": "byom", "state_label": "Your market", "level": 1, "visibility": "private",
        "badges": ["BYOM"], "short": r["short"], "long": r["long"], "menu": "", "data_sources": "",
        "submission_status": r.get("submission_status"), "owner": "me",
    }
    spec = db.jload(r.get("spec"), None)
    if isinstance(spec, dict):
        m.update({k: v for k, v in ((k, _spec_field(k, spec.get(k))) for k in SPEC_FIELDS) if v is not None})
        if spec.get("created_by") == "agent":
            m["badges"] = ["BYOM", "AGENT"]
            m["created_by"] = "agent"
    return m


def byom_id(name: str, *, free: str | None = None) -> str:
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "market"
    mid = f"byom-{slug}"
    n = 2
    while mid != free and db.q1("SELECT id FROM byom_markets WHERE id=?", (mid,)):
        mid = f"byom-{slug}-{n}"
        n += 1
    return mid


def get(market_id: str, *, claims: bool = False, snapshot: bool = True) -> dict | None:
    for m in catalog(claims=claims)["markets"]:
        if m["id"] == market_id:
            return m
    if snapshot:
        from . import appstore
        m = appstore.snapshot_of_market(market_id)
        if m is not None and claims:
            m["claimed_by_me"] = [r["id"] for r in db.q("SELECT id FROM businesses WHERE market_id=? ORDER BY "
                                                         "status='archived', created_at", (market_id,))]
        return m
    return None


def cached(market_id: str) -> dict | None:
    hit = _cache.get("catalog")
    return next((dict(m) for m in (hit[1].get("markets") or []) if isinstance(m, dict) and m.get("id") == market_id),
                None) if hit else None


def replace_cached(entry: dict) -> None:
    hit = _cache.get("catalog")
    if not hit or not isinstance(entry, dict) or not entry.get("id"):
        return
    cat = dict(hit[1])
    rows = list(cat.get("markets", []))
    for i, m in enumerate(rows):
        if m.get("id") == entry["id"]:
            rows[i] = entry
            break
    else:
        rows.append(entry)
    cat["markets"] = rows
    _cache["catalog"] = (hit[0], cat)


def kit(market_id: str, version: int | None = None, link_key: str | None = None) -> dict:
    key = account.p34_key()
    source = "bundled"
    if key:
        params = {**({"version": int(version)} if version is not None else {}), **({"k": link_key} if link_key else {})}
        try:
            r = hub_store.call("GET", f"/v1/markets/{market_id}/kit", timeout=30, key=key, params=params or None)
            data = hub_store.json_of(r)
            ver = data.get("version")
            files = data.get("files") if isinstance(data.get("files"), dict) else {}
            return {"files": {k: v for k, v in files.items() if isinstance(k, str) and isinstance(v, str)},
                    "version": ver if isinstance(ver, int) and not isinstance(ver, bool) else None,
                    "source": "hub"}
        except hub_store.HubDown:
            source = "unreachable"
        except (hub_store.HubError, ValueError, TypeError, AttributeError):
            source = "refused"
    d = BUNDLED_KITS / market_id
    out: dict[str, str] = {}
    if d.is_dir():
        for p in sorted(d.rglob("*")):
            if p.is_file() and p.suffix in (".md", ".txt", ".json", ".py"):
                out[str(p.relative_to(d))] = p.read_text()
    return {"files": out, "version": None, "source": source}


def kit_files(market_id: str, version: int | None = None) -> dict[str, str]:
    """{relative path: text} of the market's kit (kit()), or {} when none is available to this account."""
    return kit(market_id, version)["files"]


def add_byom(name: str, short: str, long: str, spec: dict | None = None) -> dict:
    """A private market of the member's."""
    with db._write_lock:
        mid = byom_id(name)
        db.insert("byom_markets", {"id": mid, "name": name, "short": short, "long": long, "created_at": db.now(),
                                   **({"spec": db.jdump(spec)} if spec else {})})
    _cache.pop("catalog", None)
    return {"id": mid, "name": name}


TELEMETRY_EVENTS = ("claimed", "active", "paused", "deleted", "published", "stage_collect", "stage_execute")
TELEMETRY_QUEUE = 200
_tq: queue.Queue = queue.Queue(TELEMETRY_QUEUE)
_tw: dict[str, threading.Thread | None] = {"thread": None}
_tw_lock = threading.Lock()


def _telemetry_sender() -> None:
    while True:
        event = _tq.get()
        try:
            if db.get_setting("telemetry", True):
                _post(*event)
        except Exception:
            traceback.print_exc()


def telemetry(market_id: str, event: str, business_id: str | None = None, *, background: bool = False,
              market_version: int | None = None) -> None:
    if not db.get_setting("telemetry", True) or event not in TELEMETRY_EVENTS:
        return
    if background:
        with _tw_lock:
            if _tw["thread"] is None or not _tw["thread"].is_alive():
                _tw["thread"] = threading.Thread(target=_telemetry_sender, daemon=True, name="telemetry")
                _tw["thread"].start()
        try:
            _tq.put_nowait((market_id, event, business_id, market_version))
        except queue.Full:
            pass
        return
    _post(market_id, event, business_id, market_version)


def _post(market_id: str, event: str, business_id: str | None, market_version: int | None) -> None:
    key = account.p34_key()
    payload = {"install_id": install_id(), "market_id": market_id, "event": event,
               "instance_id": business_id, "edition": config.EDITION, "version": config.VERSION}
    if isinstance(market_version, int) and not isinstance(market_version, bool):
        payload["market_version"] = market_version
    try:
        outbound.post(f"{config.HUB_URL}/v1/telemetry", json=payload, timeout=8,
                      headers={"User-Agent": config.USER_AGENT,
                               **({"Authorization": f"Bearer {key}"} if key else {})})
    except httpx.HTTPError:
        pass


def install_id() -> str:
    p = config.INSTALL_ID_FILE
    if p.exists():
        return p.read_text().strip()
    import uuid
    iid = uuid.uuid4().hex
    p.write_text(iid)
    return iid
