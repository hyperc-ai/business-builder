from __future__ import annotations

import json
import pathlib
import re
import shutil
import threading
import time
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, HTTPException, Request

from . import caller, config, db, events

SOURCES = ("hub_perf", "datagw")
SET_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
PERF = "perf-"
PERF_MID_MAX = 75
DATAGW = "ref-"
REF_DIR = "_ref"
SLOT_BASE = 100
STATUSES = ("candidate", "queued", "downloading", "needs_purchase", "ready", "failed", "refused")
OPEN = ("queued", "downloading", "needs_purchase", "failed")
VERDICTS = ("likely", "partial", "unlikely")
KIND = "buy"
REF = "buy:"
RETRY_S = (600, 1800, 3600, 3 * 3600, 6 * 3600)
TRIES_MAX = 5
STUCK_S = 3600
RECOVER_S = 3 * 3600
HANDOVER_MAX = 3
CHECK_FRESH_S = 900
DESCRIBE_MAX = 1024 * 1024
LIST_TIMEOUT_S = 15
TITLE_COLS = ("title", "name", "item", "product", "item_name", "product_name", "description")
MENU_BATCHES_MAX = 16
BATCH = 65_536
UNITS = ("tick", "second", "minute", "hour", "day", "week", "month", "quarter", "year", "session")

db.register_schema("""
CREATE TABLE IF NOT EXISTS reference_installs (
  business_id TEXT NOT NULL, source TEXT NOT NULL,
  set_id TEXT NOT NULL, version INTEGER NOT NULL,
  slot INTEGER NOT NULL,
  status TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, next_at REAL, bytes INTEGER, sha256 TEXT,
  error TEXT NOT NULL DEFAULT '',
  merged_at REAL, "check" TEXT NOT NULL DEFAULT '{}', price TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
  PRIMARY KEY (business_id, source, set_id, version));
""")


def _register_table() -> None:
    from . import workflow_schema
    if "reference_installs" not in workflow_schema.BUSINESS_TABLES:
        workflow_schema.BUSINESS_TABLES = (*workflow_schema.BUSINESS_TABLES, "reference_installs")


_register_table()

WORDS = {
    "unknown": "“{set}” is not a reference history HyperC offers",
    "no_version": "the reference history “{set}” has no version {version}",
    "future": ("The reference history “{title}” covers this business's own market up to {to} — later than now. It "
               "would show P34 the future, so it cannot be used."),
    "have": "This business already has the reference history “{title}”.",
    "under_way": "The reference history “{title}” is already on its way.",
    "queued": "The reference history “{title}” is being downloaded. It is used once it is here.",
    "member": "Buying a reference history is the member's own decision. Ask them, or leave them a note.",
    "guest": "Only the owner of this business can buy a reference history.",
    "archived": "This business is archived. Wake it before you add a reference history.",
    "body": "a JSON object {set_id, version}",
    "set_id": "set_id: a reference history's id",
    "version": "version: a whole number",
    "checking": "The reference history “{title}” is being checked. The result shows here in a moment.",
    "checked": "The reference history “{title}” was checked: {verdict}.",
    "ready": "{name}: the reference history “{title}” is here. {next}",
    "ready_use": "Your robot now rebuilds the outcomes with it.",
    "ready_on": "It is now used.",
    "ready_not": "It was not switched on: {why}. You can switch it on on the Risk tab.",
    "ready_unfit": "After a closer look it does not fit this business ({why}), so it was not switched on.",
    "needs_purchase": ("{name}: the reference history “{title}” belongs to a market you do not hold yet. Buy the "
                       "market in the Market Store. The download starts by itself after that."),
    "failed": "{name}: the reference history “{title}” could not be downloaded ({why}). The app tries again later.",
    "broke": "the download broke ({why})",
    "off": ("The risk strategy's automatic part is switched off in this app, so a reference history cannot be bought "
            "or used now."),
    "cost": "cost_usd: the cost shown with the set (a number, or null when it has none)",
    "price_now": ("The price of the reference history “{title}” is now {now}, not {was}. Nothing was bought. Look at "
                  "it again before you buy."),
    "price_asked_again": ("{name}: the price of the reference history “{title}” changed from {was} to {now} since "
                          "you were asked. Nothing was bought.{again}"),
    "price_again": " You are asked again with the new price.",
    "refused_why": ("the reference history “{title}” could not be installed ({why}) — `Check again` on the Risk tab "
                    "offers it once more"),
    "ready_later": "It is switched on. Your robot merges it the next time it rebuilds the outcomes.",
    "refused": "{name}: the reference history “{title}” could not be installed ({why}). Nothing was kept.",
    "gone": "it is no longer offered",
    "down": "HyperC could not be reached",
    "price_changed": ("its price changed since you agreed — press “Check again” on the Risk tab to see the new "
                      "price"),
    "landing": "it would overwrite this business's own market data",
    "no_gateway": "HyperC's reference histories can only be reached from a HyperC workspace",
    "q_title": "Buy the reference history “{title}”?",
    "q_body": ("{why}Other operators' realised trades can give P34 more history to learn from.\n\n“{title}” — "
               "{numbers}.\n\nHow well it fits this business: {verdict}{caps}\n\nPrice: {price}. If you buy it, the "
               "app downloads it and your robot rebuilds the outcomes with it. You can switch it off on the Risk tab "
               "at any time."),
    "q_why_ladder": "P34 selected nothing, and this business has little history of its own. ",
    "q_why_proposal": "Your robot proposes it with the risk strategy. ",
    "q_buy": "Buy it and use it — {price}",
    "q_keep": "Not now",
    "answer_hub": ("{name}: “{title}” comes with a market in the Market Store. Open the Market Store and buy that "
                   "market — the reference history is downloaded by itself after that."),
    "stuck_problem": "a reference history was asked for and is still not here",
    "stuck_evidence": "{set} v{version}: {status} for {ago}, {tries} tries; last: {last}",
    "stuck_fix": "the download is tried again now",
    "stuck_fix_report": "reported (the next try follows the back-off)",
    "merge": ("Merge the reference set “{id}” ({dir}/ — read its manifest.json, LABELS.md and DATA_DICTIONARY.md; the "
              "method is skills/market-merge.md) into data/menus, data/sales and data/catalog with THESE marks: "
              "`label_method` / `sale_method` / `catalog_source` = `{prefix}<the set's method id>`, keys "
              "`rf{slot}-<the set's key>`, menu ids sign × ({slot}000000000 + |the set's menu id|); T re-based by "
              "the manifest's `t` (cannot be re-based → leave the set out and say so); a row's class as the set "
              "states it but never `ours`; feature columns identical in meaning or left empty; on a clash your own "
              "rows win; the T = 0 menu stays yours alone. Declare each `{prefix}…` method in the labels report."),
    "invented": ("reference_sets[{i}]: `{key}` is {got} in your document and {want} by the app's own check (`hcb risk "
                 "reference check --set {set}`) — file the app's numbers"),
    "unknown_set": "reference_sets[{i}]: {why} (`hcb risk reference search` lists what there is)",
    "unverified": ("reference_sets[{i}]: “{set}” could not be checked now ({why}) — it is kept as a candidate, "
                   "unverified"),
    "buy_dropped": "the reference history “{set}” is not offered to the member: {why}",
    "buy_unfit": "the app's own check: {verdict}",
    "buy_declined": "the member said “not now” to it",
    "buy_asked": "the member is asked whether to buy the reference history “{set}” (question #{tid})",
}
WORDS_UI = {
    "tab.none": "No reference history is offered for this business yet.",
    "status.candidate": "not bought",
    "status.queued": "waiting to be downloaded",
    "status.downloading": "being downloaded",
    "status.needs_purchase": "waits for you to buy its market in the Market Store",
    "status.failed": "the download failed — the app tries again",
    "status.refused": "could not be installed",
    "status.ready": "here, not used",
    "status.merged": "used",
    "status.unmerged": "here — your robot still has to merge it",
    "verdict.likely": "it likely fits",
    "verdict.partial": "it fits in part",
    "verdict.unlikely": "it does not fit",
    "verdict.none": "not checked yet",
    "n.trades": "trades",
    "n.period": "period",
    "n.features": "your columns it has",
    "n.neighbours": "your items it has close matches for",
    "n.price": "price",
    "n.status": "state",
    "pending": "not compared yet",
    "check": "Check again",
    "check.tip": "Compare this reference history with your business again. Nothing is bought.",
    "buy": "Buy and use — {price}",
    "buy.tip": "Buy this reference history and have your robot rebuild the outcomes with it.",
    "buy.title": "Buy “{title}”?",
    "buy.text": ("Price: {price}. The app downloads it and your robot rebuilds the outcomes with it. You can switch "
                 "it off at any time."),
    "buy.ok": "Buy and use",
    "use": "Use it",
    "use.tip": "Send P34 this reference history with your own. Your robot rebuilds the outcomes first.",
    "w.family": "It is about another kind of deal ({theirs}) than this business ({ours}).",
    "w.family_unknown": "Its kind of deal is not stated, so the app cannot be sure it matches.",
    "w.time": "Its time step ({theirs}) differs from this business's ({ours}).",
    "w.time_unknown": "Its time step is not stated.",
    "w.features": "It has {shared} of your {ours} data columns.",
    "w.features_none": "This business has no data columns yet to compare.",
    "w.neighbours": "{share} of your current items have a close match in it.",
    "w.trades": "It holds {n} trades — fewer than {need}, so it adds little.",
    "w.future": "It reaches past now on this business's own market: it would show P34 the future.",
    "w.future_unknown": "Its market or its period is not stated, so the app cannot rule out that it holds the future.",
    "free": "free",
    "price": "${usd}",
    "hub_price": "comes with its market",
}


def _risk():
    from . import risk
    return risk


def _cal(key: str) -> Any:
    return _risk().CALIBRATION[key]


def _is_member(who: Any) -> bool:
    """Whether a caller's label is the member's own (read in ONE place: risk._kind_of → caller)."""
    return _risk()._kind_of(who) == "member"


def _clip(t: Any, n: int) -> str:
    return " ".join(str(t or "").split())[:n]


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def sid(set_id: str, version: Any) -> str:
    return f"{set_id}@v{int(version)}"


def prefix(set_id: str, version: Any) -> str:
    return f"ref:{sid(set_id, version)}:"


def source_of(set_id: str) -> str | None:
    s = str(set_id or "")
    if not SET_ID.match(s):
        return None
    return "hub_perf" if s.startswith(PERF) and len(s) > len(PERF) else "datagw" if s.startswith(DATAGW) else None


def set_dir(b: dict, set_id: str, version: Any) -> pathlib.Path:
    """`data/packs/_ref/<set>/v<N>/` of business `b`."""
    from . import pack_install
    return pathlib.Path(b["folder"]) / pack_install.PACKS_DIR / REF_DIR / str(set_id) / f"v{int(version)}"



_lock = threading.RLock()


def _row(r: dict | None) -> dict | None:
    if not r:
        return None
    out = dict(r)
    c = db.jload(r.get("check"), {})
    out["check"] = c if isinstance(c, dict) else {}
    return out


def row(bid: str, set_id: str, version: Any) -> dict | None:
    return _row(db.q1("SELECT * FROM reference_installs WHERE business_id=? AND set_id=? AND version=?",
                      (bid, str(set_id), int(version))))


def rows(bid: str) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM reference_installs WHERE business_id=? ORDER BY slot", (bid,))]


def _ensure(b: dict, source: str, set_id: str, version: int) -> dict:
    """The set's row — made as a `candidate` with the business's next free slot when there is none."""
    with _lock, db._write_lock:
        r = row(b["id"], set_id, version)
        if r:
            return r
        top = db.q1("SELECT MAX(slot) m FROM reference_installs WHERE business_id=?", (b["id"],)) or {}
        slot = max(SLOT_BASE, int(top.get("m") or 0) + 1, max(disk_slots(b).values(), default=0) + 1)
        db.x('INSERT INTO reference_installs (business_id, source, set_id, version, slot, status, "check", price, '
             "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
             (b["id"], source, set_id, int(version), slot, "candidate", "{}", "", time.time()))
    return row(b["id"], set_id, version)


def disk_slots(b: dict) -> dict[tuple, int]:
    """The slots of the sets in this business's `data/packs/_ref/` (their `.pack.json`): {(set, version): slot}."""
    from . import pack_install
    out: dict[tuple, int] = {}
    if not b.get("folder"):
        return out
    root = pathlib.Path(b["folder"]) / pack_install.PACKS_DIR / REF_DIR
    try:
        files = sorted(root.glob(f"*/v*/{pack_install.INFO}"))
    except OSError:
        return out
    for f in files:
        try:
            info = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        slot, v = _int((info or {}).get("slot")) if isinstance(info, dict) else None, f.parent.name[1:]
        if slot is not None and slot >= SLOT_BASE and v.isdigit():
            out[(f.parent.parent.name, int(v))] = slot
    return out


def on_cloned(src_bid: str, dst_bid: str) -> list[str]:
    out: list[str] = []
    try:
        dst = db.business(dst_bid)
        if not dst or not dst.get("folder"):
            return out
        for r in rows(src_bid):
            if r["status"] != "ready" or row(dst_bid, r["set_id"], r["version"]) \
                    or not set_dir(dst, r["set_id"], r["version"]).is_dir():
                continue
            c = {k: v for k, v in r["check"].items() if k not in PURCHASE_KEYS}
            db.x('INSERT INTO reference_installs (business_id, source, set_id, version, slot, status, tries, bytes, '
                 'sha256, error, merged_at, "check", price, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                 (dst_bid, r["source"], r["set_id"], int(r["version"]), int(r["slot"]), "ready", 0, r.get("bytes"),
                  r.get("sha256"), "", r.get("merged_at"),
                  json.dumps({**c, "installed_at": time.time(), "copied_from": src_bid}, sort_keys=True, default=str),
                  r.get("price") or "", time.time()))
            out.append(sid(r["set_id"], r["version"]))
    except Exception as e:
        events.emit("error", f"the reference sets were not copied: {type(e).__name__}: {str(e)[:300]}",
                    business_id=dst_bid)
    return out


def _set(r: dict, **kv: Any) -> None:
    if "check" in kv:
        kv["check"] = json.dumps(kv["check"], sort_keys=True, default=str)
    cols = ", ".join(f'"{k}"=?' for k in kv)
    db.x(f"UPDATE reference_installs SET {cols} WHERE business_id=? AND source=? AND set_id=? AND version=?",
         (*kv.values(), r["business_id"], r["source"], r["set_id"], r["version"]))


def _view_row(r: dict) -> dict:
    c = r.get("check") or {}
    return {"id": sid(r["set_id"], r["version"]), "set_id": r["set_id"], "version": int(r["version"]),
            "source": r["source"], "slot": int(r["slot"]), "status": r["status"],
            "title": c.get("title") or r["set_id"], "verdict": c.get("verdict") or "", "check": _public(c),
            "price": r.get("price") or "", "merged": bool(r.get("merged_at")),
            "error": r.get("error") or ""}


def installed(b: dict) -> list[dict]:
    """The reference sets this business HOLDS (on disk, whether used or not): [{id, set_id, version, source, slot, title, verdict, check, merged, dir}]."""
    from . import pack_install
    out = []
    for r in rows(b["id"]):
        if r["status"] == "ready":
            out.append({**_view_row(r), "dir": pack_install.rel(b, set_dir(b, r["set_id"], r["version"]))})
    return out


def candidates(b: dict) -> list[dict]:
    out = [_view_row(r) for r in rows(b["id"])
           if r["status"] == "candidate" and r["check"].get("verdict") and not r["check"].get("declined_at")]
    order = {v: i for i, v in enumerate(VERDICTS)}
    return sorted(out, key=lambda x: (order.get(x["verdict"], 9), x["slot"]))



class Unknown(Exception):
    """No such set or version (str(e): the words)."""


class Down(Exception):
    """A source could not be reached now (str(e): the words)."""


def _datagw_json(path: str, params: dict | None = None) -> tuple[int, Any]:
    """One small GET of the scrapers plane, read whole (≤ DESCRIBE_MAX) → (status, the envelope's `data`)."""
    import httpx
    from . import outbound, tier
    if not config.DATAGW_URL or tier.datagw_refusal():
        raise Down(WORDS["no_gateway"])
    data = bytearray()
    try:
        with outbound.stream("GET", f"{config.DATAGW_URL}{path}", params=params or None,
                             timeout=LIST_TIMEOUT_S) as r:
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > DESCRIBE_MAX:
                    raise Down(WORDS["down"])
            status = r.status_code
    except httpx.TransportError:
        raise Down(WORDS["down"]) from None
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None
    body = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else doc
    return status, body


def _period(v: Any) -> dict | None:
    if not isinstance(v, dict):
        return None
    frm, to = v.get("from"), v.get("to")
    if not isinstance(to, str) or not to.strip():
        return None
    return {"from": _clip(frm, 40) if isinstance(frm, str) else None, "to": _clip(to, 40)}


def _usd(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and 0 <= x < 1e6 else None


def _price_words(usd: float | None) -> str:
    if usd is None:
        return ""
    return WORDS_UI["free"] if usd <= 0 else WORDS_UI["price"].format(usd=f"{usd:,.2f}".rstrip("0").rstrip("."))


def _desc_datagw(d: dict, version: int | None = None) -> dict | None:
    """A datagw set (a list row or a describe answer) in this module's shape — None when it is not usable."""
    if not isinstance(d, dict) or source_of(d.get("id")) != "datagw":
        return None
    vs = d.get("versions") if isinstance(d.get("versions"), dict) else {}
    latest = _int(d.get("latest")) or max((_int(k) or 0 for k in vs), default=0) or None
    v = version if version is not None else latest
    ve = vs.get(str(v)) if isinstance(vs.get(str(v)), dict) else {}
    feats = d.get("features") if isinstance(d.get("features"), list) else None
    usd = _usd(d.get("price_usd"))
    return {"set_id": d["id"], "source": "datagw", "version": v, "latest": latest,
            "versions": sorted(_int(k) for k in vs if _int(k)), "title": _clip(d.get("title") or d["id"], 120),
            "instrument_family": _clip(d.get("instrument_family"), 80) or None,
            "time_unit": _clip(d.get("time_unit"), 40) or None, "venue": _clip(d.get("venue"), 200) or None,
            "period": _period(d.get("period")), "now": d.get("now") if isinstance(d.get("now"), str) else None,
            "trades": _int(d.get("trades")), "catalog_rows": _int(d.get("catalog_rows")),
            "features": [str(f) for f in feats if isinstance(f, str)] if feats is not None else None,
            "bytes": _int(ve.get("bytes")), "sha256": str(ve.get("sha256") or "").lower() or None,
            "cost_usd": _usd(d.get("cost_usd")), "price_usd": usd, "price": _price_words(usd), "own_market": False}


def _desc_hub(m: dict, b: dict | None = None) -> dict | None:
    """A Market Store card with a performance pack as a set — None without one."""
    perf = m.get("performance") if isinstance(m, dict) else None
    mid = str((m or {}).get("id") or "")
    if not isinstance(perf, dict) or not mid or len(mid) > PERF_MID_MAX or source_of(PERF + mid) != "hub_perf":
        return None
    v = _int(m.get("version")) or 1
    feats = m.get("features") if isinstance(m.get("features"), list) else None
    own = bool(b) and mid == (b or {}).get("market_id")
    return {"set_id": PERF + mid, "source": "hub_perf", "version": v, "latest": v, "versions": [v],
            "title": _clip(m.get("name") or mid, 120), "market_id": mid,
            "instrument_family": _clip(m.get("instrument_family"), 80) or None,
            "time_unit": _clip(m.get("time_unit"), 40) or "day",
            "venue": _clip(m.get("venue"), 200) or None, "period": _period(perf.get("period")), "now": None,
            "trades": _int(perf.get("trades")), "catalog_rows": None,
            "features": [str(f) for f in feats if isinstance(f, str)] if feats is not None else None,
            "bytes": _int(perf.get("bytes")), "sha256": str(perf.get("sha256") or "").lower() or None,
            "cost_usd": None, "price_usd": None, "price": WORDS_UI["free" if own or m.get("claimable") else
                                                                    "hub_price"],
            "own_market": own, "entitled": bool(own or m.get("claimable"))}


def _hub_sets(b: dict | None) -> list[dict]:
    """The Market Store's markets that carry a performance pack ([] from a hub without them, or out of reach)."""
    try:
        from . import hub_store, markets
        if not hub_store.has("performance_packs"):
            return []
        cat = markets.catalog(claims=False)
    except Exception:
        return []
    out = []
    for m in cat.get("markets") or []:
        d = _desc_hub(m, b) if isinstance(m, dict) else None
        if d:
            out.append(d)
    return out


def _datagw_sets() -> list[dict]:
    try:
        status, body = _datagw_json("/v1/reference/list")
    except Down:
        return []
    if status != 200 or not isinstance(body, dict):
        return []
    return [d for d in (_desc_datagw(s) for s in body.get("sets") or [] if isinstance(s, dict)) if d]


def describe(b: dict, set_id: str, version: int | None = None) -> dict:
    """One set as its source describes it now."""
    src = source_of(set_id)
    if src == "hub_perf":
        try:
            from . import hub_store
            if not hub_store.has("performance_packs"):
                raise Unknown(WORDS["unknown"].format(set=set_id))
        except Unknown:
            raise
        except Exception:
            raise Down(WORDS["down"]) from None
        d = next((x for x in _hub_sets(b) if x["set_id"] == set_id), None)
        if not d:
            raise Unknown(WORDS["unknown"].format(set=set_id))
        if version is not None and int(version) != d["version"]:
            raise Unknown(WORDS["no_version"].format(set=set_id, version=version))
        return d
    if src == "datagw":
        status, body = _datagw_json("/v1/reference/describe", {"set": set_id})
        if status == 404:
            raise Unknown(WORDS["unknown"].format(set=set_id))
        d = _desc_datagw(body, version) if status == 200 and isinstance(body, dict) else None
        if not d or d["set_id"] != set_id:
            raise Down(WORDS["down"])
        if d["version"] is None or d["version"] not in d["versions"]:
            raise Unknown(WORDS["no_version"].format(set=set_id, version=version if version is not None else "?"))
        return d
    raise Unknown(WORDS["unknown"].format(set=_clip(set_id, 80)))


def search(b: dict, *, query: str = "") -> list[dict]:
    held = {(r["set_id"], int(r["version"])): r["status"] for r in rows(b["id"])}
    words = [w for w in str(query or "").lower().split() if w]
    out = []
    for d in [*_hub_sets(b), *_datagw_sets()]:
        hay = " ".join(str(d.get(k) or "") for k in ("set_id", "title", "venue", "instrument_family")).lower()
        if any(w not in hay for w in words) or d.get("version") is None:
            continue
        out.append({"id": d["set_id"], "source": d["source"], "version": d["version"], "title": d["title"],
                    "instrument_family": d["instrument_family"], "time_unit": d["time_unit"], "venue": d["venue"],
                    "period": d["period"], "trades": d["trades"], "price": d["price"],
                    "held": held.get((d["set_id"], d["version"]), "")})
    return out



def _norm(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(v or "").lower())


def _unit(v: Any) -> str:
    t = str(v or "").lower()
    for u in UNITS:
        if re.search(rf"\b{u}s?\b", t) or (u == "day" and re.search(r"\bdaily\b", t)) \
                or (u == "week" and "weekly" in t) or (u == "hour" and "hourly" in t) \
                or (u == "month" and "monthly" in t):
            return u
    return ""


def _params(b: dict) -> dict:
    p = b.get("params") or {}
    p = db.jload(p, {}) if isinstance(p, str) else p
    return p if isinstance(p, dict) else {}


def ours(b: dict) -> dict:
    """What this business is, for the check: {family, unit, venues [normalised names], features [column names]}."""
    family = ""
    try:
        from . import instrument
        family = str((instrument.current(b["id"]) or {}).get("family") or "")
    except Exception:
        pass
    venues = {_norm(b.get("market_id"))}
    try:
        from . import scheme
        for s in scheme.buy_steps(b["id"]) or []:
            venues.add(_norm(scheme.host(s.get("url"))))
            venues.add(_norm(str(s.get("party") or "").split("—")[0]))
    except Exception:
        pass
    feats: list[str] = []
    try:
        from . import p34
        p = p34.table_path(b["folder"], "menus") if b.get("folder") else None
        if p:
            feats = sorted(n for n, numeric in p34.table_columns(p) if numeric and n not in p34.NOT_FEATURES)
    except Exception:
        feats = []
    return {"family": family, "unit": _unit(_params(b).get("t_unit")), "venues": sorted(v for v in venues if v),
            "features": feats}


def _same_venue(theirs: Any, mine: list[str]) -> bool:
    t = _norm(theirs)
    if not t:
        return False
    return any(t == m or (len(t) >= 4 and len(m) >= 4 and (t in m or m in t)) for m in mine)


def _now_day(d: dict) -> str:
    n = d.get("now")
    if isinstance(n, str) and re.match(r"^\d{4}-\d{2}-\d{2}", n.strip()):
        return n.strip()[:10]
    return time.strftime("%Y-%m-%d", time.gmtime())


def _future(d: dict, me: dict) -> str:
    """none | unknown | found: `found` when the set is of this business's own venue (or its own market's performance pack) and its period ends later than now."""
    per = d.get("period")
    same = bool(d.get("own_market")) or _same_venue(d.get("venue"), me["venues"])
    to = str((per or {}).get("to") or "")
    dated = bool(re.match(r"^\d{4}-\d{2}-\d{2}", to))
    if same and dated and to[:10] > _now_day(d):
        return "found"
    if not d.get("own_market") and not d.get("venue") or not dated:
        return "unknown"
    return "none"


def _judge(d: dict, me: dict, neighbours: Any) -> dict:
    """The check's numbers and verdict from a description (and the neighbours' result when there is one)."""
    lk, pt = _cal("ref_features"), _cal("ref_neighbours")
    theirs_f, mine_f = _norm(d.get("instrument_family")), _norm(me["family"])
    family_known = bool(theirs_f and mine_f)
    family_ok = bool(d.get("own_market")) or (family_known and theirs_f == mine_f)
    theirs_u = _unit(d.get("time_unit"))
    time_ok = bool(theirs_u and me["unit"] and theirs_u == me["unit"])
    feats = d.get("features")
    have = {str(f).lower() for f in feats} if feats is not None else None
    n_ours = len(me["features"])
    shared = sum(1 for f in me["features"] if have is not None and f.lower() in have)
    share = round(shared / n_ours, 4) if n_ours and have is not None else None
    trades = d.get("trades")
    future = _future(d, me)
    words: list[str] = []
    cap = 0
    if future == "found":
        cap = 2
        words.append(WORDS_UI["w.future"])
    elif future == "unknown":
        cap = max(cap, 1)
        words.append(WORDS_UI["w.future_unknown"])
    if not family_ok:
        if family_known:
            cap = 2
            words.append(WORDS_UI["w.family"].format(theirs=d.get("instrument_family"), ours=me["family"]))
        else:
            cap = max(cap, 1)
            words.append(WORDS_UI["w.family_unknown"])
    if not time_ok:
        cap = max(cap, 1)
        words.append(WORDS_UI["w.time"].format(theirs=d.get("time_unit"), ours=_params_unit(me))
                     if theirs_u and me["unit"] else WORDS_UI["w.time_unknown"])
    if share is None:
        cap = max(cap, 1)
        words.append(WORDS_UI["w.features_none"])
    else:
        words.append(WORDS_UI["w.features"].format(shared=shared, ours=n_ours))
        if share < float(lk["partial"]):
            cap = 2
        elif share < float(lk["likely"]):
            cap = max(cap, 1)
    if isinstance(neighbours, dict):
        ns = float(neighbours.get("share") or 0.0)
        words.append(WORDS_UI["w.neighbours"].format(share=f"{ns:.0%}"))
        if ns < float(pt["partial"]):
            cap = 2
        elif ns < float(pt["likely"]):
            cap = max(cap, 1)
    need = int(_cal("ref_trades_min"))
    if trades is None or trades < need:
        cap = max(cap, 1)
        if trades is not None:
            words.append(WORDS_UI["w.trades"].format(n=trades, need=need))
    return {"family_ok": family_ok, "time_ok": time_ok,
            "features": {"ours": n_ours, "shared": shared, "share": share},
            "neighbours": neighbours if isinstance(neighbours, dict) else "pending",
            "trades": trades if trades is not None else 0, "period": d.get("period") or {"from": None, "to": None},
            "future": future, "verdict": VERDICTS[cap], "words": words}


def _params_unit(me: dict) -> str:
    return me["unit"] or "?"


PURCHASE_KEYS = ("by", "agreed_cost_usd", "asked_at", "started_at", "waits", "installed_at", "handover")
KEPT_KEYS = ("declined_at", "asked_by", *PURCHASE_KEYS)
CHECK_KEYS = ("family_ok", "time_ok", "features", "neighbours", "trades", "period", "future", "verdict", "words")


def _public(c: dict) -> dict:
    """A stored check as it is shown (the contract's shape) — {} for none."""
    return {k: c[k] for k in CHECK_KEYS if k in c}


def check(b: dict, set_id: str, version: int | None = None, *, fresh: bool = True, keep: bool = True) -> dict:
    set_id = str(set_id or "")
    version = _int(version) if version is not None else None
    held = None
    if version is not None:
        held = row(b["id"], set_id, version)
    else:
        held = next((r for r in reversed(rows(b["id"])) if r["set_id"] == set_id), None)
    if held and not fresh and held["check"].get("verdict") \
            and time.time() - float(held["check"].get("at") or 0) < CHECK_FRESH_S:
        return {**_public(held["check"]), **{k: held["check"].get(k) for k in ("set_id", "version", "title", "price")}}
    try:
        d = describe(b, set_id, version)
    except Down:
        if held and held["check"].get("verdict"):
            return {**_public(held["check"]),
                    **{k: held["check"].get(k) for k in ("set_id", "version", "title", "price")}}
        raise
    if held is None or int(held["version"]) != int(d["version"]):
        held = row(b["id"], set_id, d["version"])
    d = _with_manifest(b, d)
    out = _judge(d, ours(b), (held or {}).get("check", {}).get("neighbours")
                 if isinstance(((held or {}).get("check") or {}).get("neighbours"), dict) else None)
    out.update(set_id=set_id, version=int(d["version"]), title=d["title"], price=d["price"])
    if keep:
        r = held or _ensure(b, d["source"], set_id, int(d["version"]))
        r = row(b["id"], set_id, int(d["version"])) or r
        kept = {k: r["check"][k] for k in KEPT_KEYS if k in r["check"]}
        more: dict[str, Any] = {}
        if r["status"] == "refused":
            kept = {k: v for k, v in kept.items() if k not in PURCHASE_KEYS}
            more = {"status": "candidate", "error": "", "tries": 0, "next_at": None}
        _set(r, check={**out, **kept, "at": time.time(), "source": d["source"], "bytes": d.get("bytes"),
                       "sha256": d.get("sha256"), "cost_usd": d.get("cost_usd"), "price_usd": d.get("price_usd"),
                       "market_id": d.get("market_id"), "venue": d.get("venue")}, price=d["price"], **more)
    return out


def _manifest(b: dict, set_id: str, version: int) -> dict | None:
    try:
        m = json.loads((set_dir(b, set_id, version) / "manifest.json").read_text())
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) else None


def _with_manifest(b: dict, d: dict) -> dict:
    """The description completed by the landed set's own manifest (what is on disk says more than the card: its features, venue, time unit and period)."""
    m = _manifest(b, d["set_id"], d["version"]) if b.get("folder") else None
    if not m:
        return d
    out = dict(d)
    feats = m.get("features")
    if not isinstance(feats, list):
        cols = ((m.get("tables") or {}).get("menus") or {}).get("columns") if isinstance(m.get("tables"), dict) else None
        feats = cols if isinstance(cols, list) else None
    if isinstance(feats, list) and out.get("features") is None:
        out["features"] = [str(f) for f in feats if isinstance(f, str)]
    if not out.get("venue") and isinstance(m.get("venue"), str):
        out["venue"] = _clip(m["venue"], 200)
    t = m.get("t") if isinstance(m.get("t"), dict) else {}
    if isinstance(t.get("unit"), str) and t["unit"].strip():
        out["time_unit"] = _clip(t["unit"], 40)
    if out.get("period") is None and _period(m.get("period")):
        out["period"] = _period(m.get("period"))
    for k in ("trades",):
        if out.get(k) is None and _int(m.get(k)) is not None:
            out[k] = _int(m.get(k))
    if isinstance(m.get("now"), str):
        out["now"] = m["now"]
    return out



def _title_col(names: list[str]) -> str | None:
    low = {n.lower(): n for n in names}
    return next((low[c] for c in TITLE_COLS if c in low), None)


def _head_titles(paths: list[pathlib.Path], most: int, *, current: bool = False) -> list[str]:
    """Up to `most` distinct titles from the head of parquet files, streamed in BATCH rows and stopped as soon as there are enough (never a whole table: at most MENU_BATCHES_MAX batches)."""
    import pyarrow.parquet as pq
    seen: dict[str, None] = {}
    batches = 0
    for p in paths:
        try:
            pf = pq.ParquetFile(p, pre_buffer=False)
        except Exception:
            continue
        names = list(pf.schema_arrow.names)
        col = _title_col(names)
        if not col:
            continue
        cols = [col, "T"] if current and "T" in names else [col]
        for batch in pf.iter_batches(batch_size=BATCH, columns=cols):
            batches += 1
            d = batch.to_pydict()
            ts = d.get("T") if len(cols) == 2 else None
            for i, t in enumerate(d[col]):
                if t is None or (ts is not None and ts[i] != 0):
                    continue
                s = _clip(t, 300)
                if s:
                    seen.setdefault(s, None)
                    if len(seen) >= most:
                        return list(seen)
            if batches >= MENU_BATCHES_MAX:
                return list(seen)
    return list(seen)


def _parquets(root: pathlib.Path, name: str) -> list[pathlib.Path]:
    one = root / f"{name}.parquet"
    return [one] if one.is_file() else sorted((root / name).glob("part-*.parquet")) if (root / name).is_dir() else []


def neighbours(b: dict, set_id: str, version: int) -> dict | None:
    from . import embeddings
    if embeddings.refusal():
        return None
    data = pathlib.Path(b["folder"]) / "data"
    mine = _head_titles(_parquets(data, "menus"), int(_cal("ref_sample_items")), current=True) \
        or _head_titles(_parquets(data, "catalog"), int(_cal("ref_sample_items")))
    theirs = _head_titles(_parquets(set_dir(b, set_id, version), "catalog"), int(_cal("ref_sample_docs")))
    if not mine or not theirs:
        return None
    dims = int(_cal("ref_dimensions"))
    q = embeddings.embed(b, [embeddings.query_text(t) for t in mine], dimensions=dims, input_type="search_query",
                         purpose=f"reference check {sid(set_id, version)}")
    dvec = embeddings.embed(b, theirs, dimensions=dims, input_type="search_document",
                            purpose=f"reference check {sid(set_id, version)}")
    import numpy as np
    a = np.asarray(q["vectors"], dtype="float32")
    c = np.asarray(dvec["vectors"], dtype="float32")
    a /= np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-12)
    c /= np.maximum(np.linalg.norm(c, axis=1, keepdims=True), 1e-12)
    best = (a @ c.T).max(axis=1)
    return {"n": int(len(mine)), "share": round(float((best >= float(_cal("ref_cosine"))).mean()), 4),
            "median": round(float(np.median(best)), 4)}


_checks: dict[tuple, threading.Thread] = {}


def _check_go(bid: str, set_id: str, version: int | None) -> None:
    try:
        b = db.business(bid)
        if not b:
            return
        out = check(b, set_id, version)
        r = row(bid, set_id, out["version"])
        if r and r["status"] == "ready" and not isinstance(r["check"].get("neighbours"), dict):
            try:
                n = neighbours(b, set_id, out["version"])
            except Exception as e:
                n = None
                events.emit("error", f"reference set {sid(set_id, out['version'])}: its catalogue could not be "
                                     f"compared: {type(e).__name__}: {str(e)[:200]}", business_id=bid)
            if n:
                r = row(bid, set_id, out["version"]) or r
                _set(r, check={**r["check"], "neighbours": n})
                check(db.business(bid) or b, set_id, out["version"])
    except (Unknown, Down) as e:
        events.emit("system", f"reference set {set_id}: not checked ({e})", business_id=bid)
    except Exception as e:
        events.emit("error", f"reference set {set_id}: the check failed: {type(e).__name__}: {str(e)[:300]}",
                    business_id=bid)
    finally:
        events.state(bid, "risk")


def start_check(b: dict, set_id: str, version: int | None = None, *, wait: bool = False) -> dict:
    """The check in a background thread (it asks the set's source, and compares the catalogue of a set that is on disk) → {started}."""
    key = (b["id"], str(set_id), version)
    if wait:
        _check_go(*key)
        return {"started": True}
    with _lock:
        t = _checks.get(key)
        if t is not None and t.is_alive():
            return {"started": False}
        t = threading.Thread(target=_check_go, args=key, daemon=True, name=f"risk-refcheck-{b['id']}")
        _checks[key] = t
        t.start()
    return {"started": True}



FILED_KEYS = ("verdict", "future", "family_ok", "time_ok", "trades")


def verify_filed(b: dict, i: int, entry: dict) -> tuple[list[str], list[str], dict | None]:
    """An outcome paths document's `reference_sets[i]` (source hub_perf | datagw) against the app's OWN check, made now → (errors, warnings, the app's check)."""
    set_id = str(entry.get("id") or "").strip()
    if source_of(set_id) != entry.get("source"):
        return [WORDS["unknown_set"].format(i=i, why=WORDS["unknown"].format(set=_clip(set_id, 80)))], [], None
    try:
        c = check(b, set_id)
    except Unknown as e:
        return [WORDS["unknown_set"].format(i=i, why=str(e))], [], None
    except Down as e:
        return [], [WORDS["unverified"].format(i=i, set=set_id, why=str(e))], None
    errs = []
    filed = entry.get("check") if isinstance(entry.get("check"), dict) else {}
    pairs = [("verdict", entry.get("verdict"), c["verdict"])]
    pairs += [(f"check.{k}", filed[k], c[k]) for k in FILED_KEYS if k in filed]
    for key, got, want in pairs:
        if got != want:
            errs.append(WORDS["invented"].format(i=i, key=key, got=json.dumps(got), want=json.dumps(want),
                                                 set=set_id))
    fs = filed.get("features") if isinstance(filed.get("features"), dict) else None
    if fs is not None:
        got, want = fs.get("share"), c["features"]["share"]
        same = got == want or (isinstance(got, (int, float)) and not isinstance(got, bool)
                               and isinstance(want, (int, float)) and abs(float(got) - float(want)) <= 0.01)
        if not same:
            errs.append(WORDS["invented"].format(i=i, key="check.features.share", got=json.dumps(got),
                                                 want=json.dumps(want), set=set_id))
    return errs, [], _public(c)


def _numbers(c: dict) -> list[dict]:
    """A check's numbers as the tab's and the question's {label, value} pairs."""
    out = []
    if c.get("trades"):
        out.append({"label": WORDS_UI["n.trades"], "value": f"{int(c['trades']):,}"})
    per = c.get("period") if isinstance(c.get("period"), dict) else {}
    if per.get("to"):
        out.append({"label": WORDS_UI["n.period"], "value": f"{per.get('from') or '…'} to {per['to']}"})
    f = c.get("features") if isinstance(c.get("features"), dict) else {}
    if f.get("ours"):
        out.append({"label": WORDS_UI["n.features"], "value": f"{int(f.get('shared') or 0)} of {int(f['ours'])}"})
    n = c.get("neighbours")
    if isinstance(n, dict):
        out.append({"label": WORDS_UI["n.neighbours"], "value": f"{float(n.get('share') or 0):.0%}"})
    return out


def _verdict_words(c: dict) -> str:
    return WORDS_UI.get(f"verdict.{c.get('verdict')}", WORDS_UI["verdict.none"])


def ask_buy(b: dict, set_id: str, version: Any, *, by: str) -> int | None:
    """ONE question to the member: buy this reference set?"""
    return ask_buy_why(b, set_id, version, by=by)[0]


def ask_buy_why(b: dict, set_id: str, version: Any, *, by: str) -> tuple[int | None, str]:
    try:
        version = _int(version)
        if version is None or source_of(set_id) is None:
            return None, WORDS["unknown"].format(set=_clip(set_id, 80))
        if not _risk().enabled():
            return None, WORDS["off"]
        c = check(b, set_id, version)
        r = row(b["id"], set_id, version)
        title = c.get("title") or set_id
        if not r or r["status"] == "ready":
            return None, WORDS["have"].format(title=title)
        if r["status"] == "refused":
            return None, WORDS["refused_why"].format(title=title, why=r.get("error") or WORDS["down"])
        if r["status"] != "candidate":
            return None, WORDS["under_way"].format(title=title)
        if c["verdict"] not in ("likely", "partial"):
            return None, WORDS["buy_unfit"].format(verdict=" ".join([_verdict_words(c) + ".", *(c.get("words") or [])]))
        if r["check"].get("declined_at"):
            return None, WORDS["buy_declined"]
        title, price = c.get("title") or set_id, r.get("price") or c.get("price") or ""
        caps = [w for w in c.get("words") or [] if w]
        body = WORDS["q_body"].format(
            why=WORDS.get(f"q_why_{by}", ""), title=title,
            numbers=", ".join(f"{n['label']}: {n['value']}" for n in _numbers(c)) or WORDS_UI["verdict.none"],
            verdict=_verdict_words(c), caps=(". " + " ".join(caps)) if caps else ".", price=price or "?")
        risk = _risk()
        buy = WORDS["q_buy"].format(price=price or "?") + (risk.RECOMMENDED if c["verdict"] == "likely" else "")
        cost = _usd(r["check"].get("cost_usd"))
        tid = risk.offer(b, kind=KIND, ref=f"{REF}{sid(set_id, version)}", title=WORDS["q_title"].format(title=title),
                         body=body, options=[{"label": buy, "action": "buy", "set_id": set_id, "version": version,
                                              "cost_usd": cost, "price": price},
                                             {"label": WORDS["q_keep"], "action": "keep", "set_id": set_id,
                                              "version": version}],
                         doc={"why": WORDS.get(f"q_why_{by}", "").strip(), "check": _public(c), "price": price,
                              "cost_usd": cost, "by": by})
        r = row(b["id"], set_id, version) or r
        _set(r, check={**r["check"], "asked_by": by})
        return int(tid), ""
    except (Unknown, Down) as e:
        return None, str(e)
    except Exception as e:
        events.emit("error", f"reference set {set_id}: the purchase question failed: {type(e).__name__}: "
                             f"{str(e)[:300]}", business_id=b.get("id"))
        return None, "the question could not be asked"


def acquire(b: dict, set_id: str, version: Any, *, by: str, agreed_cost: Any = ...) -> dict:
    risk = _risk()
    if not risk.enabled():
        raise risk.Invalid([WORDS["off"]])
    version = _int(version)
    if not isinstance(set_id, str) or source_of(set_id) is None:
        raise risk.Invalid([WORDS["unknown"].format(set=_clip(set_id, 80))])
    if version is None or version < 1:
        raise risk.Invalid([WORDS["version"]])
    try:
        c = check(b, set_id, version)
    except (Unknown, Down) as e:
        raise risk.Invalid([str(e)]) from None
    title = c.get("title") or set_id
    if c["future"] == "found":
        raise risk.Invalid([WORDS["future"].format(title=title, to=(c.get("period") or {}).get("to") or "?")])
    from . import pack_install
    final = set_dir(b, set_id, version)
    own = b.get("market_id") or ""
    if own and final == pack_install.pack_dir(b, own, version):
        raise risk.Invalid([WORDS["landing"]])
    r = row(b["id"], set_id, version)
    if r["status"] == "ready":
        return {"status": "ready", "said": WORDS["have"].format(title=title)}
    if r["status"] in ("queued", "downloading"):
        return {"status": "under_way", "said": WORDS["under_way"].format(title=title)}
    cost = _usd(r["check"].get("cost_usd"))
    agreed = cost if agreed_cost is ... else _usd(agreed_cost)
    if (cost or 0.0) > (agreed or 0.0) + 1e-9:
        e = risk.Invalid([WORDS["price_now"].format(title=title, now=r.get("price") or _price_words(cost) or "?",
                                                    was=_agreed_words(r, agreed))])
        e.price_changed = True
        events.state(b["id"], "risk")
        raise e
    kept = {k: v for k, v in r["check"].items() if k != "declined_at" and k not in PURCHASE_KEYS}
    _set(r, status="queued", tries=0, next_at=time.time(), error="",
         check={**kept, "by": by, "agreed_cost_usd": agreed, "asked_at": time.time()})
    events.emit("system", f"{by} asked for the reference set {sid(set_id, version)}: its download is queued",
                business_id=b["id"])
    _wake()
    events.state(b["id"], "risk")
    return {"status": "queued", "said": WORDS["queued"].format(title=title)}


def _agreed_words(r: dict, agreed: float | None) -> str:
    """The price the member was shown, from the cost they agreed to (the price is the cost × the source's margin)."""
    cost, price = _usd(r["check"].get("cost_usd")), _usd(r["check"].get("price_usd"))
    if agreed is None:
        return WORDS_UI["free"]
    if cost and price is not None:
        return _price_words(round(agreed * price / cost, 2))
    return _price_words(agreed)


_bg: dict[str, Any] = {"thread": None}
_run_lock = threading.Lock()


def _wake() -> None:
    try:
        from . import appstore
        appstore.wake()
    except Exception:
        pass


def due(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [_row(r) for r in db.q(
        "SELECT r.* FROM reference_installs r JOIN businesses b ON b.id=r.business_id WHERE r.status IN ('queued',"
        "'failed','needs_purchase') AND (r.next_at IS NULL OR r.next_at<=?) AND COALESCE(b.status,'')!='archived' "
        "ORDER BY r.created_at", (now,))]


def pending() -> list[dict]:
    """The sets on disk whose hand-over (`on_installed`: the closer look, the lever, the notice) never finished — an app that stopped in it."""
    return [r for r in (_row(x) for x in db.q(
        "SELECT r.* FROM reference_installs r JOIN businesses b ON b.id=r.business_id WHERE r.status='ready' AND "
        "COALESCE(b.status,'')!='archived' ORDER BY r.created_at"))
        if not r["check"].get("installed_at") and int(r["check"].get("handover") or 0) < HANDOVER_MAX]


class _Refused(Exception):
    def __init__(self, status: str, why: str, retry: bool):
        super().__init__(why)
        self.status, self.retry = status, retry


def _fetch(b: dict, r: dict, zpath: pathlib.Path, title: str) -> tuple[str, int]:
    from . import pack_install
    c = r["check"]
    want_sha, want_size = c.get("sha256") or None, _int(c.get("bytes"))
    if r["source"] == "hub_perf":
        from . import hub_store
        mid = c.get("market_id") or r["set_id"][len(PERF):]
        try:
            resp = hub_store.call("GET", f"/v1/markets/{quote(mid, safe='')}/performance-pack",
                                  params={"version": int(r["version"])}, timeout=60, stream=True)
        except hub_store.HubDown:
            raise _Refused("failed", WORDS["down"], True) from None
        except hub_store.HubError as e:
            if e.status == 403 or e.code in ("not_entitled", "needs_purchase"):
                raise _Refused("needs_purchase", "", True) from None
            if e.status == 404 and e.code == "no_performance_pack":
                raise _Refused("failed", WORDS["down"], True) from None
            if e.status in (404, 410):
                raise _Refused("refused", WORDS["gone"], False) from None
            raise _Refused("failed", WORDS["down"], True) from None
        return pack_install.receive(resp, zpath, name=title, version=r["version"], want_sha=want_sha,
                                    want_size=want_size)
    import httpx
    from . import embeddings, outbound, tier
    if not config.DATAGW_URL or tier.datagw_refusal():
        raise _Refused("failed", WORDS["no_gateway"], True)
    why = embeddings._spend_refusal(b)
    if why is not None:
        raise _Refused("failed", why.words, True)
    params: dict[str, Any] = {"set": r["set_id"], "version": int(r["version"])}
    if "agreed_cost_usd" in c:
        params["cost_usd"] = _usd(c["agreed_cost_usd"]) or 0.0
    elif c.get("cost_usd") is not None:
        params["cost_usd"] = c["cost_usd"]
    try:
        with outbound.stream("GET", f"{config.DATAGW_URL}/v1/reference/pack", params=params, timeout=120) as resp:
            if resp.status_code == 409:
                raise _Refused("refused", WORDS["price_changed"], False)
            if resp.status_code == 404:
                raise _Refused("refused", WORDS["gone"], False)
            if resp.status_code != 200:
                raise _Refused("failed", WORDS["down"], True)
            _bill(b, r, _usd(resp.headers.get("x-p34-upstream-cost-usd")) or 0.0)
            sha, n = pack_install.receive(resp, zpath, name=title, version=r["version"], want_sha=want_sha,
                                          want_size=want_size)
    except httpx.TransportError:
        raise _Refused("failed", WORDS["down"], True) from None
    return sha, n


def _bill(b: dict, r: dict, cost: float) -> None:
    """What the gateway charged for a set's zip, recorded as the member's usage (credits, as an embedding is)."""
    if cost <= 0:
        return
    try:
        from . import embeddings, llm
        llm.record_usage(embeddings.SOURCE, f"reference:{sid(r['set_id'], r['version'])}", 0, 0, 0, b["id"],
                         None, charge=cost * embeddings.DATAGW_MARGIN, unit=embeddings.UNIT)
    except Exception as e:
        events.emit("error", f"reference set usage not recorded: {type(e).__name__}: {e}", business_id=b["id"])


def download(b: dict, r: dict) -> dict:
    from . import pack_install
    title = r["check"].get("title") or r["set_id"]
    final = set_dir(b, r["set_id"], r["version"])
    own = b.get("market_id") or ""
    if own and final == pack_install.pack_dir(b, own, r["version"]):
        raise _Refused("refused", WORDS["landing"], False)
    why = pack_install.disk_refusal(b, r["set_id"], r["version"], _int(r["check"].get("bytes")) or 0, name=title)
    if why:
        raise pack_install.PackError("disk", why, True)
    part = final.parent / f".v{int(r['version'])}.part"
    shutil.rmtree(part, ignore_errors=True)
    (part / "files").mkdir(parents=True)
    zpath = part / "pack.zip"
    try:
        sha, n = _fetch(b, r, zpath, title)
        return pack_install._land(b, final, part, zpath, name=title, version=r["version"], sha=sha, n=n,
                                  info={"set_id": r["set_id"], "source": r["source"], "reference": True,
                                        "slot": int(r["slot"])})
    finally:
        shutil.rmtree(part, ignore_errors=True)


_RETRY_WORDS = re.compile(r"\s*[—;,(-]?\s*the app (tries|downloads it) again( later)?\.?\)?\s*$", re.I)


def _plain(e: Any) -> str:
    return _clip(_RETRY_WORDS.sub("", " ".join(str(e).split())).rstrip(" .—;,-"), 300)


def install(r: dict) -> dict | None:
    """One due row: downloaded, checked against its own manifest (the venue's future once more — what is on disk is what counts) and handed on (`on_installed`)."""
    from . import pack_install
    now = time.time()
    b = db.business(r["business_id"])
    if not b or not b.get("folder") or b.get("status") == "archived":
        _set(r, next_at=now + RETRY_S[0])
        return None
    name, title = b.get("name") or b["id"], r["check"].get("title") or r["set_id"]
    tries = int(r.get("tries") or 0) + 1
    r = row(b["id"], r["set_id"], r["version"]) or r
    _set(r, status="downloading", tries=tries, next_at=None, check={**r["check"], "started_at": now})
    try:
        if r["source"] == "hub_perf":
            try:
                check(b, r["set_id"], r["version"])
                r = row(b["id"], r["set_id"], r["version"]) or r
            except Exception:
                r = row(b["id"], r["set_id"], r["version"]) or r
                r = {**r, "check": {**r["check"], "sha256": None, "bytes": None}}
        else:
            r = row(b["id"], r["set_id"], r["version"]) or r
        got = download(b, r)
    except Exception as e:
        known = isinstance(e, (_Refused, pack_install.PackError))
        status = getattr(e, "status", "failed") if known else "failed"
        why = _plain(e) if known else WORDS["broke"].format(why=_clip(f"{type(e).__name__}: {e}", 200))
        if not known:
            events.emit("error", f"reference set {sid(r['set_id'], r['version'])}: its download broke: "
                                 f"{type(e).__name__}: {str(e)[:300]}", business_id=b["id"])
        r = row(b["id"], r["set_id"], r["version"]) or r
        if status == "needs_purchase":
            waits = int(r["check"].get("waits") or 0) + 1
            _set(r, status="needs_purchase", tries=tries - 1, error="",
                 next_at=now + RETRY_S[min(waits, len(RETRY_S)) - 1], check={**r["check"], "waits": waits})
            if waits == 1:
                db.notify(b["id"], "info", WORDS["needs_purchase"].format(name=name, title=title))
        elif (bool(e.retry) if known else True) and tries < TRIES_MAX:
            _set(r, status="failed", next_at=now + RETRY_S[min(tries, len(RETRY_S)) - 1], error=_clip(why, 400))
            if tries == 1:
                db.notify(b["id"], "warn", WORDS["failed"].format(name=name, title=title, why=why))
        else:
            _set(r, status="refused", next_at=None, error=_clip(why, 400))
            db.notify(b["id"], "warn", WORDS["refused"].format(name=name, title=title, why=why))
        events.state(b["id"], "risk")
        return None
    r = row(b["id"], r["set_id"], r["version"]) or r
    try:
        c = check(b, r["set_id"], r["version"])
    except Exception:
        c = _judge(_with_manifest(b, {**r["check"], "set_id": r["set_id"], "version": r["version"],
                                      "features": None, "instrument_family": None, "time_unit": None,
                                      "own_market": False}), ours(b), None)
    r = row(b["id"], r["set_id"], r["version"]) or r
    if c["future"] == "found":
        shutil.rmtree(set_dir(b, r["set_id"], r["version"]), ignore_errors=True)
        why = WORDS_UI["w.future"]
        _set(r, status="refused", next_at=None, error=why)
        db.notify(b["id"], "warn", WORDS["refused"].format(name=name, title=title, why=why))
        events.state(b["id"], "risk")
        return None
    _set(r, status="ready", next_at=None, error="", bytes=got["bytes"], sha256=got["sha256"])
    events.emit("system", f"the reference set {sid(r['set_id'], r['version'])} is installed ({got['dir']}, "
                          f"{pack_install.rows_words(got['tables'])})", business_id=b["id"])
    on_installed(row(b["id"], r["set_id"], r["version"]) or r)
    return got


def on_installed(r: dict) -> None:
    bid = r["business_id"]
    try:
        b = db.business(bid)
        if not b:
            return
        name, title = b.get("name") or bid, r["check"].get("title") or r["set_id"]
        r = row(bid, r["set_id"], r["version"]) or r
        if r["status"] != "ready" or r["check"].get("installed_at"):
            return
        _set(r, check={**r["check"], "handover": int(r["check"].get("handover") or 0) + 1})
        start_check(b, r["set_id"], r["version"], wait=True)
        r = row(bid, r["set_id"], r["version"]) or r
        c = r["check"]
        k = sid(r["set_id"], r["version"])
        risk = _risk()
        by = c.get("by") or caller.MEMBER
        if c.get("verdict") == "unlikely":
            nxt = WORDS["ready_unfit"].format(why=" ".join(c.get("words") or []) or _verdict_words(c))
        elif not risk.enabled():
            nxt = WORDS["ready_not"].format(why=WORDS["off"].rstrip("."))
        elif not _is_member(by):
            nxt = WORDS["ready_not"].format(why=WORDS["member"])
        else:
            b = db.business(bid) or b
            new, errs = risk.norm_levers({"refs": {k: True}}, base=risk.levers(b))
            try:
                if errs:
                    raise risk.Invalid(errs)
                out = risk.store(b, {"refs": {k: True}}, source="member", by=by, cause="manual", confirm=True,
                                 check=risk._counted(b, new),
                                 evidence=_clip(f"reference history {title}: {_verdict_words(c)}", 400))
                ok = out.get("status") in ("ok", "unchanged")
                why = out.get("warning") or out.get("said") or out.get("why") or ""
            except Exception as e:
                ok = False
                why = "; ".join(e.errors) if isinstance(e, risk.Invalid) else getattr(e, "words", "") or str(e)
            if ok:
                filed = False
                try:
                    step = risk._part("risk_step")
                    cur_b = db.business(bid) or b
                    filed = bool(risk.fit_hold(cur_b)) or bool(step is not None and step.unbuilt(cur_b))
                except Exception:
                    pass
                nxt = WORDS["ready_use" if filed else "ready_on" if r.get("merged_at") else "ready_later"]
            else:
                nxt = WORDS["ready_not"].format(why=_clip(why, 300) or "?")
        db.notify(bid, "info", WORDS["ready"].format(name=name, title=title, next=nxt))
        r = row(bid, r["set_id"], r["version"]) or r
        _set(r, check={**r["check"], "installed_at": time.time()})
    except Exception as e:
        events.emit("error", f"reference set {r.get('set_id')}: after its install: {type(e).__name__}: "
                             f"{str(e)[:300]}", business_id=bid)
    finally:
        events.state(bid, "risk")


def _guarded() -> None:
    try:
        with _run_lock:
            for r in due():
                try:
                    install(r)
                except Exception as e:
                    events.emit("error", f"reference set {r.get('set_id')}: its download failed: "
                                         f"{type(e).__name__}: {str(e)[:300]}", business_id=r.get("business_id"))
            for r in pending():
                on_installed(r)
    except Exception as e:
        events.emit("error", f"reference set downloads failed: {type(e).__name__}: {str(e)[:300]}")


def recover(*, force: bool = False) -> int:
    """Rows left `downloading` by a stopped app: queued again → how many."""
    now, n = time.time(), 0
    for r in rows_where("downloading"):
        since = float(r["check"].get("started_at") or r["check"].get("asked_at") or r["created_at"] or 0)
        if force or since < now - RECOVER_S:
            db.x("UPDATE reference_installs SET status='queued', next_at=? WHERE business_id=? AND source=? AND "
                 "set_id=? AND version=? AND status='downloading'",
                 (now, r["business_id"], r["source"], r["set_id"], r["version"]))
            n += 1
    return n


def rows_where(status: str) -> list[dict]:
    return [_row(r) for r in db.q("SELECT * FROM reference_installs WHERE status=? ORDER BY created_at", (status,))]


def tick() -> None:
    """The store pass's part (market_updates.run_pass): the due downloads in a thread of their own, one at a time."""
    if not _risk().enabled():
        return
    t = _bg["thread"]
    if t is not None and t.is_alive():
        return
    with _run_lock:
        recover(force=True)
    if not due() and not pending():
        return
    _bg["thread"] = threading.Thread(target=_guarded, daemon=True, name="reference-download")
    _bg["thread"].start()



def on_answer(b: dict, proposal: dict, option: dict, task: dict) -> bool:
    set_id, version = option.get("set_id"), _int(option.get("version"))
    if not isinstance(set_id, str) or version is None:
        return False
    if option.get("action") == "buy":
        who = task.get("answered_by") or caller.MEMBER
        risk = _risk()
        name = b.get("name") or b["id"]
        try:
            out = acquire(b, set_id, version, by=who if _is_member(who) else caller.MEMBER,
                          agreed_cost=option.get("cost_usd"))
        except risk.Invalid as e:
            if not getattr(e, "price_changed", False):
                raise
            r = row(b["id"], set_id, version) or {"check": {}}
            by = (proposal.get("doc") or {}).get("by") or r["check"].get("asked_by") or "proposal"
            tid, _why = ask_buy_why(db.business(b["id"]) or b, set_id, version, by=str(by))
            db.notify(b["id"], "warn", WORDS["price_asked_again"].format(
                name=name, title=r["check"].get("title") or set_id, was=option.get("price") or _agreed_words(
                    r, _usd(option.get("cost_usd"))), now=r.get("price") or "?",
                again=WORDS["price_again"] if tid else ""), task_id=tid or task.get("id"))
            return True
        db.notify(b["id"], "info", f"{name}: {out['said']}", task_id=task.get("id"))
    elif option.get("action") == "keep":
        _decline(b, set_id, version)
    return True


def _decline(b: dict, set_id: str, version: int) -> None:
    r = row(b["id"], set_id, version)
    if r and r["status"] == "candidate" and not r["check"].get("declined_at"):
        _set(r, check={**r["check"], "declined_at": time.time()})


def task_closed(b: dict, proposal: dict, op: str, task: dict) -> None:
    opt = next((o for o in (proposal.get("doc") or {}).get("options") or [] if o.get("action") == "buy"), None)
    if not opt or _int(opt.get("version")) is None:
        return
    r = row(b["id"], str(opt.get("set_id")), _int(opt.get("version")))
    if not r or r["status"] != "candidate":
        return
    if op in ("done", "dismiss"):
        _decline(b, r["set_id"], r["version"])
    elif op == "reopen" and r["check"].get("declined_at"):
        _set(r, check={k: v for k, v in r["check"].items() if k != "declined_at"})


def unmerged(b: dict, levers: dict | None = None) -> list[dict]:
    """The sets this business holds, uses (the record's `refs`) and has not merged yet."""
    lv = levers if levers is not None else _risk().levers(b)
    on = lv.get("refs") if isinstance(lv.get("refs"), dict) else {}
    return [r for r in rows(b["id"]) if r["status"] == "ready" and not r.get("merged_at")
            and on.get(sid(r["set_id"], r["version"])) is True]


def is_merged(b: dict, key: str) -> bool | None:
    set_id, _, v = str(key).partition("@v")
    r = row(b["id"], set_id, int(v)) if v.isdigit() else None
    return None if not r or r["status"] != "ready" else bool(r.get("merged_at"))


def merge_lines(b: dict) -> list[str]:
    from . import pack_install
    return [WORDS["merge"].format(id=sid(r["set_id"], r["version"]), slot=int(r["slot"]),
                                  dir=pack_install.rel(b, set_dir(b, r["set_id"], r["version"])),
                                  prefix=prefix(r["set_id"], r["version"])) for r in unmerged(b)]


def on_rebuilt(b: dict) -> int:
    """`hcb risk rebuilt` was accepted: the sets in use are merged by the robot's word (the labels report since has declared their methods) → how many."""
    todo = unmerged(b)
    for r in todo:
        _set(r, merged_at=time.time())
    return len(todo)



def _status_words(r: dict, on: Any) -> str:
    if r["status"] == "ready":
        if on is True:
            return WORDS_UI["status.merged" if r.get("merged_at") else "status.unmerged"]
        return WORDS_UI["status.ready"]
    return WORDS_UI.get(f"status.{r['status']}", r["status"])


def view_refs(b: dict, refs: list[dict], lv: dict, seq: int, *, agent: bool = False, ro: bool = False) -> list[dict]:
    risk = _risk()
    path = f"businesses/{b['id']}/risk"
    known = {sid(r["set_id"], r["version"]): r for r in rows(b["id"])}
    on = lv.get("refs") if isinstance(lv.get("refs"), dict) else {}

    def numbers(r: dict, k: str) -> list[dict]:
        out = _numbers(r["check"])
        out.append({"label": WORDS_UI["n.status"], "value": _status_words(r, on.get(k))})
        if r["status"] != "ready" and r.get("price"):
            out.append({"label": WORDS_UI["n.price"], "value": r["price"]})
        return out

    def verdict(r: dict) -> str:
        c = r["check"]
        return " ".join([_verdict_words(c) + ".", *(c.get("words") or [])]) if c.get("verdict") else ""

    out = []
    for x in refs:
        r = known.pop(x.get("id"), None)
        if r:
            x = {**x, "title": r["check"].get("title") or x.get("title"), "installed": r["status"] == "ready",
                 "numbers": [*(x.get("numbers") or []), *numbers(r, x["id"])], "verdict": verdict(r)}
        out.append(x)
    for k, r in known.items():
        title = r["check"].get("title") or r["set_id"]
        acts = []
        body = {"set_id": r["set_id"], "version": int(r["version"])}
        if r["status"] == "ready":
            acts.append(risk._action(f"ref:{k}", WORDS_UI["use"], WORDS_UI["use.tip"], "PUT", path,
                                     {"levers": {"refs": {k: True}}, "base": seq}, disabled=ro or agent,
                                     why=risk.WORDS["agent_looser"] if agent else ""))
        elif r["status"] in ("candidate", "refused"):
            acts.append(risk._action(f"refcheck:{k}", WORDS_UI["check"], WORDS_UI["check.tip"], "POST",
                                     f"{path}/reference/check", body, disabled=ro))
            if r["status"] == "candidate" and r["check"].get("verdict") in ("likely", "partial"):
                price = r.get("price") or "?"
                acts.append(risk._action(
                    f"refbuy:{k}", WORDS_UI["buy"].format(price=price), WORDS_UI["buy.tip"], "POST",
                    f"{path}/reference/acquire", {**body, "cost_usd": _usd(r["check"].get("cost_usd"))},
                    primary=True, disabled=ro or agent,
                    why=WORDS["member"] if agent else "",
                    confirm={"title": WORDS_UI["buy.title"].format(title=title),
                             "text": WORDS_UI["buy.text"].format(price=price), "ok": WORDS_UI["buy.ok"],
                             "danger": False}))
        out.append({"id": k, "title": title, "on": False, "installed": r["status"] == "ready",
                    "numbers": numbers(r, k), "verdict": verdict(r),
                    "set": risk._set_words(lv, f"refs.{k}"), "help": "refs", "actions": acts})
    return out


def reference_view(b: dict) -> dict:
    """GET …/risk/reference: {candidates, installed, words}."""
    return {"candidates": candidates(b), "installed": installed(b),
            "open": [_view_row(r) for r in rows(b["id"]) if r["status"] in OPEN],
            "words": dict(WORDS_UI)}


def _cmd_reference(ctx: dict, body: Any) -> dict:
    """`hcb risk reference search [--query Q]` → {sets}; `… check --set ID [--version N]` → {check, verdict}."""
    from .agent_api import Bad, Temporary, _b
    b = _b(ctx)
    body = body if isinstance(body, dict) else {}
    action = body.get("action")
    if action == "search":
        q = body.get("query")
        return {"sets": search(b, query=q if isinstance(q, str) else "")}
    if action == "check":
        set_id, version = body.get("set_id"), body.get("version")
        if not isinstance(set_id, str) or source_of(set_id) is None:
            raise Bad(WORDS["unknown"].format(set=_clip(set_id, 80)) + " — `hcb risk reference search` lists the ids")
        if version is not None and _int(version) is None:
            raise Bad(WORDS["version"])
        try:
            c = check(b, set_id, _int(version))
        except Unknown as e:
            raise Bad(str(e)) from None
        except Down as e:
            raise Temporary(f"{e} — run the command again in a minute or two if it is still needed") from None
        return {"check": c, "verdict": c["verdict"]}
    raise Bad("action: search | check")


def register_agent_commands() -> None:
    from .agent_api import HANDLERS, handler
    if "risk_reference" not in HANDLERS:
        handler("risk_reference")(_cmd_reference)


def review(b: dict, now: float, apply: bool) -> list[dict]:
    out = []
    if (b or {}).get("status") == "archived":
        return out
    for r in rows(b["id"]):
        asked = float(r["check"].get("asked_at") or r["created_at"] or 0)
        if r["status"] not in ("queued", "downloading", "failed") or asked > now - STUCK_S:
            continue
        due_now = r["status"] != "downloading" and (r.get("next_at") is None or float(r["next_at"]) <= now)
        if apply and due_now:
            _wake()
        ago = now - asked
        out.append({"check": "risk_reference_stuck", "problem": WORDS["stuck_problem"],
                    "evidence": WORDS["stuck_evidence"].format(
                        set=r["set_id"], version=r["version"], status=r["status"], tries=r["tries"],
                        ago=f"{int(ago // 3600)} h" if ago >= 3600 else f"{int(ago // 60)} min",
                        last=r.get("error") or "—"),
                    "fix": WORDS["stuck_fix" if apply and due_now else "stuck_fix_report"],
                    "applied": bool(apply and due_now)})
    return out


router = APIRouter()


def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _set_arg(body: Any, *, need_version: bool) -> tuple[str, int | None]:
    if not isinstance(body, dict):
        raise HTTPException(422, {"errors": [WORDS["body"]]})
    set_id, version = body.get("set_id"), body.get("version")
    errs = []
    if not isinstance(set_id, str) or source_of(set_id) is None:
        errs.append(WORDS["set_id"])
    if (version is None and need_version) or (version is not None and (_int(version) is None or _int(version) < 1)):
        errs.append(WORDS["version"])
    if errs:
        raise HTTPException(422, {"errors": errs})
    return set_id, _int(version)


@router.get("/api/businesses/{bid}/risk/reference")
def get_reference(bid: str):
    return reference_view(_biz(bid))


@router.post("/api/businesses/{bid}/risk/reference/check")
def post_check(bid: str, body: Any = Body(default=None), request: Request = None):
    """Check a set against this business again, in the background (the member or their agent; nothing is bought)."""
    from . import archive
    risk = _risk()
    b = _biz(bid)
    if risk.is_guest(request):
        raise HTTPException(403, WORDS["guest"])
    archive.refuse_if_archived(b, WORDS["archived"])
    set_id, version = _set_arg(body, need_version=False)
    start_check(b, set_id, version)
    r = next((x for x in rows(bid) if x["set_id"] == set_id and (version is None or int(x["version"]) == version)),
             None)
    title = ((r or {}).get("check") or {}).get("title") or set_id
    return {"said": WORDS["checking"].format(title=title),
            "view": risk.view(db.business(bid) or b, agent=risk._who(request)[2])}


@router.post("/api/businesses/{bid}/risk/reference/acquire")
def post_acquire(bid: str, body: Any = Body(default=None), request: Request = None):
    """The member's own click: buy the set and use it."""
    from . import archive
    risk = _risk()
    b = _biz(bid)
    who, _source, is_agent = risk._who(request)
    if is_agent:
        raise HTTPException(403, WORDS["member"])
    if risk.is_guest(request):
        raise HTTPException(403, WORDS["guest"])
    archive.refuse_if_archived(b, WORDS["archived"])
    set_id, version = _set_arg(body, need_version=True)
    cost = body.get("cost_usd", ...)
    if cost is ... or isinstance(cost, bool) or (cost is not None and (
            not isinstance(cost, (int, float)) or _usd(cost) is None)):
        raise HTTPException(422, {"errors": [WORDS["cost"]]})
    try:
        out = acquire(b, set_id, version, by=who, agreed_cost=cost)
    except risk.Invalid as e:
        if getattr(e, "price_changed", False):
            raise HTTPException(422, {"errors": e.errors, "price_changed": True,
                                      "view": risk.view(db.business(bid) or b)}) from None
        raise HTTPException(422, {"errors": e.errors}) from None
    return {"said": out["said"], "status": out["status"], "view": risk.view(db.business(bid) or b)}
