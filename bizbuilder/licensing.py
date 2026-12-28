from __future__ import annotations

import contextlib
import datetime
import json
import re
import threading
import time
from typing import Any

from . import config, db, events, hub_store

db.register_schema("""
CREATE TABLE IF NOT EXISTS license_checks (
  check_id     TEXT PRIMARY KEY,
  nonce        TEXT NOT NULL,
  root_market_id TEXT NOT NULL,
  family_ids   TEXT NOT NULL,
  covered_ids  TEXT,
  command_id   TEXT,
  expires_at   REAL NOT NULL,
  answered_at  REAL,
  via          TEXT,
  businesses   INTEGER NOT NULL DEFAULT 0,
  blocking     TEXT NOT NULL DEFAULT '[]',
  told         TEXT,
  hub_status   TEXT,
  closed_at    REAL,
  created_at   REAL NOT NULL,
  updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS license_checks_open ON license_checks(expires_at) WHERE closed_at IS NULL;
""")

FRESH_S = 120
INVENTORY_MAX = 2000
RESULT_MAX_DEFAULT = 30_000
RESULT_MAX_RANGE = (10_000, 1_000_000)
ENVELOPE_S = 700
DEFAULT_TTL_S = 86400
ANSWER_BY_RANGE = (60, 48 * 3600)
KEEP_S = 7 * 86400
PUSH_TIMEOUT_S = 20
PUSH_RETRY_S = 2.0
FAMILY_MAX = 1000
NAMES_SHOWN = 5
_CHECK_ID = re.compile(r"chk_[0-9a-f]{16}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_OFF = ("", "off", "0", "false", "no", "none")

WORDS = {
    "kind": "License check",
    "who": "HyperC, for your license",
    "what": "check which businesses use your license of “{family}”",
    "lc_bad_body": "The license check is not valid: {errors}.",
    "lc_too_many": "This Business Builder has {n} businesses on this market — more than one answer can carry ({max}).",
    "lc_too_big": "The answer is too large for HyperC's command channel, and this hub takes no separate inventory.",
    "lc_push_failed": "HyperC did not take the inventory ({why}) — check again on HyperC.",
    "lc_done_blocking": "This Business Builder has {n} business{es} on this market (archived and paused ones count) — "
                        "the member deletes {them} in Business Builder.",
    "lc_done_clear": "This Business Builder has no business on this market.",
    "lc_told_blocking": "You asked HyperC to sell or give away your last license of “{family}”. This Business Builder "
                        "still has {n} business{es} on it: {names}{more}. Delete {them} (Settings tab → Delete; "
                        "archived and paused ones count, the trash does not), then check again on HyperC.",
    "lc_told_clear": "You asked HyperC to sell or give away your last license of “{family}”: no business in this "
                     "Business Builder uses it — HyperC was told.",
    "lc_told_cleared": "No business here uses your license of “{family}” any more — HyperC was told. Finish selling or "
                       "giving it away on HyperC.",
    "lc_more": " and {n} more",
    "delete_note": "Your license of “{family}” stays yours. Once no Business Builder you use has a business on it — "
                   "archived and paused ones count, the trash does not — you can put the license up for sale or "
                   "give it to another member on its Market Store page.",
    "delete_note_others": "Your license of “{family}” stays yours and still covers {n} other business{es} here: "
                          "{names}{more}. To put it up for sale or give it away, delete {those} too (archived and "
                          "paused ones count), in every Business Builder you use.",
    "delete_note_extra": " You hold {copies} copies of it: the extra ones can be put up for sale or given away now, "
                         "without deleting anything.",
    "delete_note_personal": " (A license bought at a group price or received free is personal: it stays usable but "
                            "can't be sold or given away.)",
    "delete_note_link": "Its Market Store page",
    "after_delete": "No business here uses your license of “{family}” now — if your other Business Builders have none "
                    "either, you can put it up for sale or give it away on its Market Store page.",
    "archive_hint": "An archived business still uses its market's license — to sell or give the license away, delete "
                    "the business instead.",
    "open_problem": "A license check from HyperC is open and businesses here still use that license",
    "open_evidence": "{check_id} for “{family}”: {names}{more} — open until {when}",
    "open_fix": "None — the member deletes those businesses (then checks again on HyperC) or keeps the license.",
}


def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip().lower() not in _OFF
    return bool(v)


def _cached(name: str) -> Any:
    """One hub feature from hub_store's /health cache — never the network (a loop, a page, a delete)."""
    return hub_store.features(ask=False).get(name)


def enabled() -> bool:
    """The hub runs the licenses engine for everyone (`/health.features.licenses`, cached answer only)."""
    return _truthy(_cached("licenses"))


def can_push() -> bool:
    return hub_store.has("license_check_push")


def result_max() -> int:
    v = hub_store.feature("license_check_result_max")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return RESULT_MAX_DEFAULT
    return int(min(max(v, RESULT_MAX_RANGE[0]), RESULT_MAX_RANGE[1]))


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts)))
    except (TypeError, ValueError):
        return "—"


def _jlist(s: Any) -> list:
    v = db.jload(s, None) if isinstance(s, str) else s
    return v if isinstance(v, list) else []


def _plural(n: int) -> dict:
    return {"es": "" if n == 1 else "es", "them": "it" if n == 1 else "them", "those": "it" if n == 1 else "those"}


def _names(names: list[str]) -> tuple[str, str]:
    shown = ", ".join(f"“{n}”" for n in names[:NAMES_SHOWN])
    rest = len(names) - NAMES_SHOWN
    return shown, (WORDS["lc_more"].format(n=rest) if rest > 0 else "")



def _card_id(v: Any) -> bool:
    from . import appstore
    return isinstance(v, str) and bool(appstore._CARD_ID.fullmatch(v))


def _ts(v: Any) -> float | None:
    if not isinstance(v, str) or not v.strip() or len(v) > 64:
        return None
    s = v.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        d = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    return d.timestamp()


def parse_command(body: Any, now: float | None = None) -> tuple[dict | None, list[str]]:
    now = time.time() if now is None else now
    b = body if isinstance(body, dict) else {}
    errs: list[str] = []
    cid, nonce, root = b.get("check_id"), b.get("nonce"), b.get("root_market_id")
    if not (isinstance(cid, str) and _CHECK_ID.fullmatch(cid)):
        errs.append("check_id")
    if not (isinstance(nonce, str) and _NONCE.fullmatch(nonce)):
        errs.append("nonce")
    if not _card_id(root):
        errs.append("root_market_id")
    fam = b.get("family_ids")
    if not (isinstance(fam, list) and 1 <= len(fam) <= FAMILY_MAX and all(_card_id(x) for x in fam)):
        errs.append("family_ids")
    cov = b.get("covered_ids")
    if cov is not None and not (isinstance(cov, list) and all(_card_id(x) for x in cov)):
        errs.append("covered_ids")
    by = b.get("answer_by")
    at = _ts(by) if by is not None else None
    if by is not None and at is None:
        errs.append("answer_by")
    if errs:
        return None, errs
    family = list(dict.fromkeys([*fam, root]))
    lo, hi = now + ANSWER_BY_RANGE[0], now + ANSWER_BY_RANGE[1]
    return {"check_id": cid, "nonce": nonce, "root_market_id": root, "family_ids": family,
            "covered_ids": list(dict.fromkeys(cov)) if cov is not None else None,
            "expires_at": min(max(at, lo), hi) if at is not None else now + DEFAULT_TTL_S,
            "answer_by": at is not None}, []


def _row(check_id: str) -> dict | None:
    return db.q1("SELECT * FROM license_checks WHERE check_id=?", (check_id,))


def _upsert(cmd: dict, command_id: str | None, now: float) -> None:
    with db._write_lock:
        old = _row(cmd["check_id"])
        fields = {"nonce": cmd["nonce"], "root_market_id": cmd["root_market_id"],
                  "family_ids": db.jdump(cmd["family_ids"]),
                  "covered_ids": db.jdump(cmd["covered_ids"]) if cmd["covered_ids"] is not None else None,
                  "updated_at": now}
        if command_id:
            fields["command_id"] = command_id
        if old is None:
            db.insert("license_checks", {"check_id": cmd["check_id"], **fields, "command_id": command_id,
                                         "expires_at": cmd["expires_at"], "created_at": now})
            return
        if cmd["answer_by"]:
            fields["expires_at"] = cmd["expires_at"]
        db.update("license_checks", "check_id", cmd["check_id"], fields)


def _cmd_of(row: dict) -> dict:
    """A recorded check as parse_command gives it (a push after a delete builds from the local row)."""
    cov = db.jload(row.get("covered_ids"), None) if row.get("covered_ids") else None
    return {"check_id": row["check_id"], "nonce": row["nonce"], "root_market_id": row["root_market_id"],
            "family_ids": _jlist(row.get("family_ids")), "covered_ids": cov if isinstance(cov, list) else None,
            "expires_at": float(row["expires_at"]), "answer_by": True}


_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


@contextlib.contextmanager
def _check_lock(check_id: str):
    with _locks_guard:
        lk = _locks.setdefault(check_id, threading.RLock())
    with lk:
        yield


def report_lock(r: dict):
    cid = (db.jload(r.get("body"), {}) or {}).get("check_id")
    return _check_lock(cid) if isinstance(cid, str) and _CHECK_ID.fullmatch(cid) else contextlib.nullcontext()



_ROWS_SQL = """
SELECT b.id, b.name, b.market_id, b.status, b.started, b.meta, i.market_id AS i_market, i.version AS i_version,
       json_extract(CASE WHEN json_valid(i.entry) THEN i.entry END, '$.family.root_id')  AS i_root,
       json_extract(CASE WHEN json_valid(i.entry) THEN i.entry END, '$.origin.market_id') AS i_origin
  FROM businesses b LEFT JOIN market_installs i ON i.business_id = b.id
"""


def _rows(bid: str | None = None) -> list[dict]:
    from . import appstore
    if bid is not None:
        return db.q(_ROWS_SQL + " WHERE b.id=?", (bid,))
    return db.q(_ROWS_SQL + " ORDER BY b.created_at")


def state_of(b: dict) -> str:
    st = str(b.get("status") or "")
    if st == "archived":
        return "archived"
    if not b.get("started"):
        return "draft"
    if st in ("paused", "budget", "resources", "limited"):
        return "paused"
    if st in ("needs_user", "escalated"):
        return "stopped"
    return "active"


def _entry(r: dict) -> dict:
    """One INVENTORY entry of a _rows() row: ids, version and state only — never a name or a folder."""
    from . import publishing
    meta = db.jload(r.get("meta"), {}) if isinstance(r.get("meta"), str) else (r.get("meta") or {})
    meta = meta if isinstance(meta, dict) else {}
    origin = meta.get("origin") if isinstance(meta.get("origin"), dict) else {}
    mid = r.get("market_id")
    cand = {origin.get("market_id"), r.get("i_market"), r.get("i_root"), r.get("i_origin")}
    v = r.get("i_version")
    return {"id": r["id"], "market_id": mid,
            "origin_ids": sorted(x for x in cand if _card_id(x) and x != mid),
            "published_card_ids": publishing._card_ids({"meta": meta}),
            "version": v if isinstance(v, int) and not isinstance(v, bool) else None, "state": state_of(r)}


def _ids(e: dict) -> set[str]:
    return {e["market_id"], *e["origin_ids"], *e["published_card_ids"]}


def card_ids_of(b: Any) -> set[str]:
    """Every card id business `b` (or its id) is on: its market, its origins, the cards it published — read BEFORE a delete removes its market install (businesses.delete)."""
    bid = b.get("id") if isinstance(b, dict) else b
    rows = _rows(bid) if bid else []
    return _ids(_entry(rows[0])) if rows else set()


def _scan(family: set[str], check: dict, now: float) -> dict:
    from . import robot_models
    covered = set(check.get("covered_ids") or [])
    live = set(family) - covered
    out, blocking, names = [], [], {}
    for r in _rows():
        e = _entry(r)
        ids = _ids(e)
        if not ids & family:
            continue
        out.append(e)
        names[e["id"]] = r.get("name") or e["id"]
        if ids & live:
            blocking.append(e["id"])
    inv = {"version": 1, "check_id": check["check_id"], "nonce": check["nonce"], "install_id": robot_models.install(),
           "generated_at": _iso(now), "app_version": config.app_version(), "businesses": out}
    return {"inventory": inv, "blocking": blocking, "names": names}


def inventory(family: set[str], *, check: dict, now: float) -> dict:
    return _scan(set(family), check, now)["inventory"]



def _headers() -> dict:
    from . import robot_models
    return {"X-HCB-Install": robot_models.install(), "X-HCB-Version": config.app_version()}


def push(inv: dict) -> tuple[bool, str]:
    cid = inv.get("check_id")
    why = "unreachable"
    for attempt in range(2):
        if attempt:
            time.sleep(PUSH_RETRY_S)
        try:
            d = hub_store.json_of(hub_store.call("POST", "/v1/app/inventory", json=inv, timeout=PUSH_TIMEOUT_S,
                                                 headers=_headers()))
        except hub_store.HubDown as e:
            if e.missing:
                return False, "missing"
            continue
        except hub_store.HubError as e:
            if e.status == 404 or (e.status == 409 and e.code in ("check_closed", "unknown_check")):
                now = time.time()
                db.x("UPDATE license_checks SET closed_at=COALESCE(closed_at, ?), updated_at=? WHERE check_id=?",
                     (now, now, cid))
                return False, "closed"
            if e.status in (408, 429) or e.status >= 500:
                continue
            why = e.code or f"hub_{e.status}"
            events.emit("error", f"HyperC did not take this install's inventory for license check {cid}: {why}")
            return False, why
        checks = d.get("checks") if isinstance(d.get("checks"), list) else []
        st = next((c.get("status") for c in checks if isinstance(c, dict) and c.get("check_id") == cid), None)
        if isinstance(st, str) and st:
            db.update("license_checks", "check_id", cid, {"hub_status": st[:40], "updated_at": time.time()})
        return True, ""
    return False, why


def _answered(check_id: str, via: str, n: int, blocking: list[str], now: float) -> None:
    db.update("license_checks", "check_id", check_id, {"answered_at": now, "via": via, "businesses": n,
                                                       "blocking": db.jdump(blocking), "updated_at": now})


def _tell(check: dict, scan: dict) -> None:
    row = _row(check["check_id"]) or {}
    told = db.jload(row.get("told"), None) if row.get("told") is not None else None
    blocking = list(scan["blocking"])
    if told is not None and sorted(told) == sorted(blocking):
        return
    family = family_name(check["root_market_id"])
    if blocking:
        names, more = _names([scan["names"].get(b) or b for b in blocking])
        db.notify(None, "warn", WORDS["lc_told_blocking"].format(family=family, n=len(blocking), names=names,
                                                                 more=more, **_plural(len(blocking))))
    elif told is None:
        db.notify(None, "info", WORDS["lc_told_clear"].format(family=family))
    else:
        db.notify(None, "success", WORDS["lc_told_cleared"].format(family=family))
    db.update("license_checks", "check_id", check["check_id"], {"told": db.jdump(blocking)})


def _done_words(scan: dict) -> str:
    n = len(scan["blocking"])
    return WORDS["lc_done_blocking"].format(n=n, **_plural(n)) if n else WORDS["lc_done_clear"]


def _failed(words: str) -> dict:
    return {"status": "failed", "message": words, "result": {}, "via": None}


def answer(body: Any, *, command_id: str | None = None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    try:
        cmd, errs = parse_command(body, now)
        if errs:
            return _failed(WORDS["lc_bad_body"].format(errors=", ".join(errs)))
        _upsert(cmd, command_id, now)
        with _check_lock(cmd["check_id"]):
            scan = _scan(set(cmd["family_ids"]), cmd, now)
            inv = scan["inventory"]
            n = len(inv["businesses"])
            if n > INVENTORY_MAX:
                return _failed(WORDS["lc_too_many"].format(n=n, max=INVENTORY_MAX))
            size = len(json.dumps({"inventory": inv}, separators=(",", ":")).encode()) + ENVELOPE_S
            if size <= result_max():
                result, via = {"inventory": inv}, "result"
            elif can_push():
                ok, why = push(inv)
                if not ok:
                    return _failed(WORDS["lc_too_big"] if why == "missing" else
                                   WORDS["lc_push_failed"].format(why=why))
                result, via = {"pushed": True, "businesses": n, "blocking": len(scan["blocking"])}, "push"
            else:
                return _failed(WORDS["lc_too_big"])
            _answered(cmd["check_id"], via, n, scan["blocking"], now)
            _tell(cmd, scan)
        return {"status": "done", "message": _done_words(scan), "result": result, "via": via}
    except Exception as e:
        events.emit("error", f"answering a license check failed: {type(e).__name__}: {str(e)[:300]}")
        from . import hub_commands
        return _failed(hub_commands.WORDS["error"])


def _overtaken(r: dict) -> bool:
    res = db.jload(r.get("result"), {}) or {}
    inv = res.get("inventory") if isinstance(res, dict) else None
    if not isinstance(inv, dict):
        return False
    lc = _row(str(inv.get("check_id") or ""))
    return not lc or lc.get("via") != "result" or lc.get("command_id") != r.get("id") or \
        lc.get("answered_at") is None or _iso(float(lc["answered_at"])) != inv.get("generated_at")


def fresh_for_report(r: dict, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    if r.get("kind") != "license_check" or r.get("status") != "done" or \
            (now - float(r.get("updated_at") or 0) <= FRESH_S and not _overtaken(r)):
        return r
    from . import hub_commands
    out = answer(hub_commands._body(r), command_id=r["id"], now=now)
    hub_commands._set(r["id"], status=out["status"], message=hub_commands._clip(out["message"]),
                      result=out["result"] or {})
    return hub_commands._row(r["id"]) or r



_pushing: dict[str, dict] = {}
_pushing_lock = threading.Lock()


def _refresh(check_id: str) -> None:
    row = _row(check_id)
    now = time.time()
    if not row or row.get("closed_at") or float(row["expires_at"]) <= now:
        return
    cmd = _cmd_of(row)
    with _check_lock(check_id):
        scan = _scan(set(cmd["family_ids"]), cmd, now)
        n = len(scan["inventory"]["businesses"])
        if n > INVENTORY_MAX:
            events.emit("error", f"license check {check_id}: {n} businesses — more than one answer can carry")
            return
        ok, why = push(scan["inventory"])
        if not ok:
            if why != "closed":
                events.emit("error", f"license check {check_id}: the fresh inventory was not pushed ({why})")
            return
        _answered(check_id, "push", n, scan["blocking"], now)
        _tell(cmd, scan)


def _push_loop(check_id: str, st: dict) -> None:
    """The push thread of one check: once, then once more for each `again` a change set meanwhile."""
    try:
        while True:
            try:
                _refresh(check_id)
            except Exception as e:
                events.emit("error", f"license check {check_id}: {type(e).__name__}: {str(e)[:300]}")
            with _pushing_lock:
                if not st["again"]:
                    if _pushing.get(check_id) is st:
                        _pushing.pop(check_id, None)
                    return
                st["again"] = False
    finally:
        with _pushing_lock:
            if _pushing.get(check_id) is st:
                _pushing.pop(check_id, None)


def changed(ids: set[str], why: str) -> None:
    try:
        if not ids or not _truthy(_cached("license_check_push")) or not hub_store.key():
            return
        now = time.time()
        for row in db.q("SELECT check_id, family_ids FROM license_checks WHERE closed_at IS NULL AND expires_at>?",
                        (now,)):
            if not set(ids) & set(_jlist(row["family_ids"])):
                continue
            cid = row["check_id"]
            with _pushing_lock:
                cur = _pushing.get(cid)
                if cur is not None:
                    cur["again"] = True
                    continue
                st: dict[str, Any] = {"again": False, "why": why}
                st["thread"] = threading.Thread(target=_push_loop, args=(cid, st), daemon=True,
                                                name="license-check-push")
                _pushing[cid] = st
            st["thread"].start()
    except Exception as e:
        events.emit("error", f"license checks after a business was {why}: {type(e).__name__}: {str(e)[:300]}")


def _join(timeout: float = 10.0) -> None:
    """Tests: wait for the push threads changed() started."""
    end = time.time() + timeout
    while time.time() < end:
        with _pushing_lock:
            ts = [s["thread"] for s in _pushing.values()]
        if not ts:
            return
        for t in ts:
            t.join(max(0.0, end - time.time()))



def _catalogue_rows() -> list[dict]:
    from . import markets
    hit = markets._cache.get("catalog")
    rows = (hit[1] or {}).get("markets") if hit else None
    return [m for m in rows if isinstance(m, dict)] if isinstance(rows, list) else []


def _family(m: dict | None) -> dict:
    f = (m or {}).get("family")
    return f if isinstance(f, dict) else {}


def family_name(root: str) -> str:
    from . import appstore, markets
    for m in (markets.cached(root), appstore.snapshot_of_market(root)):
        if m and isinstance(m.get("name"), str) and m["name"].strip():
            return m["name"]
    for m in _catalogue_rows():
        f = _family(m)
        name = (f.get("root") or {}).get("name") if isinstance(f.get("root"), dict) else None
        if f.get("root_id") == root and isinstance(name, str) and name.strip():
            return name
    r = db.q1("SELECT n FROM (SELECT json_extract(CASE WHEN json_valid(entry) THEN entry END, '$.family.root_id') AS "
              "rid, json_extract(CASE WHEN json_valid(entry) THEN entry END, '$.family.root.name') AS n FROM "
              "market_installs) WHERE rid=? AND n IS NOT NULL LIMIT 1", (root,))
    return str(r["n"]) if r and isinstance(r.get("n"), str) and r["n"].strip() else root


def _roots_of(r: dict) -> set[str]:
    """The family roots business row `r` (_rows()) is on: its market entry's, its kept install entry's and each published card's `family.root_id`, plus its own market id."""
    from . import markets, publishing
    meta = db.jload(r.get("meta"), {}) if isinstance(r.get("meta"), str) else (r.get("meta") or {})
    out = {r.get("market_id"), r.get("i_root"), _family(markets.cached(r.get("market_id") or "")).get("root_id")}
    for card in publishing._card_ids({"meta": meta if isinstance(meta, dict) else {}}):
        out.add(_family(markets.cached(card)).get("root_id"))
    return {x for x in out if isinstance(x, str) and x}


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _entry_of(b: dict) -> dict | None:
    from . import appstore, markets
    mid = str(b.get("market_id") or "")
    return markets.cached(mid) or appstore.snapshot_of_market(mid)


def root_of(b: dict) -> str:
    """The family root of business `b`'s market (its entry's `family.root_id`, else its own market id) — the `{family}` of the delete dialogs' words is family_name(root_of(b))."""
    root = _family(_entry_of(b)).get("root_id")
    return root if _card_id(root) else str(b.get("market_id") or "")


def delete_note(b: dict) -> dict | None:
    from . import appstore
    f = hub_store.features(ask=False)
    if not (_truthy(f.get("operating_check")) and (_truthy(f.get("order_book")) or _truthy(f.get("direct_offers")))):
        return None
    m = _entry_of(b)
    if not m or not appstore.is_community(m) or not appstore.price_of(m):
        return None
    v = m.get("viewer") if isinstance(m.get("viewer"), dict) else {}
    fam = _family(m)
    if v.get("owner") and fam.get("is_root"):
        return None
    copies = v.get("copies") if isinstance(v.get("copies"), dict) else None
    held = _int((copies or {}).get("held"))
    if copies is not None:
        listed, offered = _int(copies.get("listed")), _int(copies.get("offered"))
        if held + listed + offered < 1:
            return None
        tr = copies.get("transferable")
        if isinstance(tr, int) and not isinstance(tr, bool) and tr == 0 and not listed + offered:
            return None
    elif not (v.get("purchased") is True or (v.get("entitled") is True and v.get("claimed"))):
        return None
    root = root_of(b)
    family = family_name(root)
    others = [r.get("name") or r["id"] for r in _rows() if r["id"] != b.get("id") and root in _roots_of(r)]
    if others:
        names, more = _names(others)
        text = WORDS["delete_note_others"].format(family=family, n=len(others), names=names, more=more,
                                                  **_plural(len(others)))
    else:
        text = WORDS["delete_note"].format(family=family)
    if copies is not None and held >= 2:
        text += WORDS["delete_note_extra"].format(copies=held)
    if copies is None:
        text += WORDS["delete_note_personal"]
    url = appstore.buy_page(root)
    return {"text": text, "others": others, "copies": held if copies is not None else None,
            "link": {"label": WORDS["delete_note_link"], "url": url} if url else None}



def review(now: float, apply: bool) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM license_checks WHERE closed_at IS NULL AND expires_at>? AND blocking!='[]' "
                  "ORDER BY created_at LIMIT 50", (now,)):
        ids = [x for x in _jlist(r["blocking"]) if isinstance(x, str)]
        got = {x["id"]: x["name"] for x in db.q(f"SELECT id, name FROM businesses WHERE id IN "
                                                 f"({','.join('?' * len(ids))})", ids)} if ids else {}
        alive = [got[x] for x in ids if x in got]
        if not alive:
            continue
        names, more = _names(alive)
        out.append({"check": "license_check_open_blocking", "problem": WORDS["open_problem"],
                    "evidence": WORDS["open_evidence"].format(check_id=r["check_id"],
                                                              family=family_name(r["root_market_id"]), names=names,
                                                              more=more, when=_when(r["expires_at"])),
                    "fix": WORDS["open_fix"], "applied": False})
    if apply:
        old = [x["check_id"] for x in db.q("SELECT check_id FROM license_checks WHERE expires_at<?", (now - KEEP_S,))]
        if old:
            db.x(f"DELETE FROM license_checks WHERE check_id IN ({','.join('?' * len(old))})", old)
            with _locks_guard:
                for c in old:
                    _locks.pop(c, None)
    return out
